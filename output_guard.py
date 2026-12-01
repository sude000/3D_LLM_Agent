import json
import math
import time
from typing import Literal, Optional
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from google.genai import types

FALLBACK_MESSAGE = "Anlayamadım, komutu farklı bir şekilde tekrar eder misiniz?"
API_ERROR_MESSAGE = "Yapay zekâ servisine şu an ulaşılamıyor (bağlantı veya kota hatası). Lütfen internetinizi kontrol edip tekrar deneyin."

# Endüstriyel Çalışma Alanı (Workspace Envelope) Sınırları
MAX_SINGLE_STEP_OFFSET = 25.0  # Tek bir komutta bir eksende yapılabilecek maksimum yer değiştirme (birim)
WORKSPACE_BOUNDS = {
    "x": (-50.0, 50.0),
    "y": (-10.0, 30.0),
    "z": (-50.0, 50.0),
}


class ActionItem(BaseModel):
    action: Literal["move"] = Field(..., description="Uygulanacak eylem türü")
    target: str = Field(..., min_length=1, description="Sahnedeki hedef nesne adı")
    pos: list[float] = Field(..., min_length=3, max_length=3, description="[dx, dy, dz] ofset vektörü")

    @field_validator("target")
    @classmethod
    def clean_target(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("target alanı boş olamaz.")
        return cleaned

    @field_validator("pos")
    @classmethod
    def validate_finite_and_step_bounds(cls, v: list[float]) -> list[float]:
        if len(v) != 3:
            raise ValueError("pos alanı tam olarak 3 elemandan [dx, dy, dz] oluşmalıdır.")
        cleaned_coords = []
        for idx, coord in enumerate(v):
            if not math.isfinite(coord):
                raise ValueError("pos koordinatları geçerli sonlu sayılar olmalıdır (NaN/Inf olamaz).")
            val = float(coord)
            if abs(val) > MAX_SINGLE_STEP_OFFSET:
                axis_name = ("X", "Y", "Z")[idx]
                raise ValueError(
                    f"Güvenlik sınırı aşıldı: {axis_name} ekseninde tek adımda en fazla "
                    f"±{MAX_SINGLE_STEP_OFFSET} birim hareket edilebilir (istenen: {val})."
                )
            cleaned_coords.append(val)
        return cleaned_coords


class AgentResponse(BaseModel):
    type: Literal["action", "ask_user", "reject_command"]
    actions: Optional[list[ActionItem]] = None
    question: Optional[str] = None
    reason: Optional[str] = None

    @model_validator(mode="after")
    def validate_by_type(self) -> "AgentResponse":
        if self.type == "action":
            if not self.actions or len(self.actions) == 0:
                raise ValueError("type='action' olduğunda 'actions' listesi en az 1 eylem içermelidir.")
            names = [a.target.lower() for a in self.actions]
            if len(names) != len(set(names)):
                raise ValueError("Her nesne için tek bir eylem üret; hareketleri tek ofsette birleştir.")
        elif self.type == "ask_user":
            if not self.question or not self.question.strip():
                raise ValueError("type='ask_user' olduğunda 'question' alanı dolu olmalıdır.")
        elif self.type == "reject_command":
            if not self.reason or not self.reason.strip():
                raise ValueError("type='reject_command' olduğunda 'reason' alanı dolu olmalıdır.")
        return self


def validate_agent_json(
    raw_text: str,
    canonical_targets: dict[str, str],
    current_positions: Optional[dict[str, list[float]]] = None,
) -> tuple[bool, Optional[dict], str]:
    """
    Ham LLM çıktısını JSON, Pydantic şeması, sahne varlığı, kanonik isim ve çalışma alanı sınırlarıyla doğrular.
    canonical_targets: {"küçük_harf_ad": "Sahnedeki_Özgün_Ad"}
    current_positions: {"küçük_harf_ad": [x, y, z]}
    """
    if not raw_text or not raw_text.strip():
        return False, None, "Model boş yanıt döndürdü."

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        return False, None, f"Geçersiz JSON sözdizimi: {e}"

    try:
        validated = AgentResponse.model_validate(data)
    except ValidationError as e:
        first_err = e.errors()[0]
        loc = ".".join(str(x) for x in first_err.get("loc", []))
        msg = first_err.get("msg", "Şema doğrulama hatası")
        return False, None, f"Pydantic şema hatası ({loc}): {msg}"

    # Dinamik Sahne Nesnesi, Kanonik Ad ve Çalışma Alanı Sınır Kontrolü
    if validated.type == "action" and validated.actions:
        for item in validated.actions:
            key = item.target.lower()
            if key not in canonical_targets:
                available_str = ", ".join(sorted(canonical_targets.values())) if canonical_targets else "yok"
                return (
                    False,
                    None,
                    f"Halüsinasyon hatası: '{item.target}' sahnede bulunmuyor. "
                    f"Sahnedeki geçerli nesneler: [{available_str}]. "
                    f"Sahnede olmayan nesneler için 'reject_command' döndürmelisin.",
                )

            # Büyük/küçük harf uyuşmazlığını önlemek için sahnedeki özgün adı üzerine yaz
            item.target = canonical_targets[key]

            # Hedef koordinat çalışma alanı kafesi (Workspace Bounds) içinde mi?
            if current_positions and key in current_positions:
                cur = current_positions[key]
                nx = cur[0] + item.pos[0]
                ny = cur[1] + item.pos[1]
                nz = cur[2] + item.pos[2]
                if not (
                    WORKSPACE_BOUNDS["x"][0] <= nx <= WORKSPACE_BOUNDS["x"][1]
                    and WORKSPACE_BOUNDS["y"][0] <= ny <= WORKSPACE_BOUNDS["y"][1]
                    and WORKSPACE_BOUNDS["z"][0] <= nz <= WORKSPACE_BOUNDS["z"][1]
                ):
                    return (
                        False,
                        None,
                        f"Çalışma alanı sınırı aşıldı: '{item.target}' nesnesinin hedef konumu "
                        f"[{round(nx, 2)}, {round(ny, 2)}, {round(nz, 2)}] güvenli sahne sınırları "
                        f"(X:{WORKSPACE_BOUNDS['x']}, Y:{WORKSPACE_BOUNDS['y']}, Z:{WORKSPACE_BOUNDS['z']}) dışına çıkıyor. "
                        f"Bu komutu 'reject_command' ile reddetmelisin.",
                    )

    return True, validated.model_dump(exclude_none=True), ""


def generate_validated_response(
    client,
    model_name: str,
    user_prompt: str,
    system_instruction: str,
    chat_history: list[str],
    canonical_targets: dict[str, str],
    current_positions: Optional[dict[str, list[float]]] = None,
    max_retries: int = 2,
) -> dict:
    """
    Gemini çağrısını Pydantic doğrulama ve otomatik yeniden deneme (Self-Correction Retry)
    döngüsü içinde çalıştırır. API/ağ hataları ile şema/halüsinasyon hatalarını ayrıştırır.
    """
    base_contents = list(chat_history) + [user_prompt]
    attempt_contents = list(base_contents)
    last_error = ""
    api_failure_count = 0
    total_attempts = max_retries + 1

    for attempt in range(1, total_attempts + 1):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=attempt_contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    temperature=0.0,
                ),
            )
            raw_text = response.text or ""
        except Exception as api_err:
            api_failure_count += 1
            last_error = f"API çağrı hatası: {api_err}"
            print(f"[OutputGuard] Deneme {attempt}/{total_attempts} API hatası: {api_err}")
            if attempt < total_attempts:
                wait_sec = attempt  # 1s, 2s kademeli bekleme (backoff)
                print(f"[OutputGuard] Kota/bağlantı koruması: {wait_sec} sn bekleniyor...")
                time.sleep(wait_sec)
            continue

        ok, parsed_dict, err_msg = validate_agent_json(
            raw_text,
            canonical_targets=canonical_targets,
            current_positions=current_positions,
        )
        if ok and parsed_dict is not None:
            if attempt > 1:
                print(f"[OutputGuard] Çıktı {attempt}. denemede otomatik onarıldı (Self-Healing).")
            parsed_dict["_raw_json"] = json.dumps(parsed_dict, ensure_ascii=False)
            parsed_dict["_attempts"] = attempt
            return parsed_dict

        last_error = err_msg
        print(f"[OutputGuard] Deneme {attempt}/{total_attempts} reddedildi -> {err_msg}")

        if attempt < total_attempts:
            attempt_contents = list(base_contents) + [
                f"Önceki Hatalı Yanıtın: {raw_text}",
                (
                    f"SİSTEM DOĞRULAMA HATASI: {err_msg}\n"
                    "Lütfen bu hatayı düzelt ve yalnızca geçerli JSON şemasına uygun yanıt üret. "
                    "Eğer komut sınır dışıysa, anlamsızsa veya sahnedeki nesnelerle uyumsuzsa 'reject_command' ya da 'ask_user' kullan."
                ),
            ]

    # Tüm denemeler API/bağlantı hatası yüzünden başarısız olduysa kullanıcıyı yanıltma
    if api_failure_count == total_attempts:
        print(f"[OutputGuard API Error] Tüm denemeler API/ağ hatası ile sonuçlandı: {last_error}")
        return {
            "type": "api_error",
            "message": API_ERROR_MESSAGE,
            "error_detail": last_error,
            "_attempts": total_attempts,
        }

    print(f"[OutputGuard Fallback] {total_attempts} denemede de geçerli yanıt alınamadı. Son hata: {last_error}")
    return {
        "type": "fallback",
        "message": FALLBACK_MESSAGE,
        "error_detail": last_error,
        "_attempts": total_attempts,
    }