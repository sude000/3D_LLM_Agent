"""
output_guard.py
===============
LLM çıktısını güvenli, doğrulanmış sahne eylemlerine çeviren katman.

Akış:
  Gemini (yerel Function Calling, mode=ANY)  ->  semantik çözücü (deterministik geometri)
  ->  Pydantic doğrulama  ->  çalışma alanı sınırı kontrolü  ->  retry / fallback

Önemli tasarım kararı: LLM KOORDİNAT HESAPLAMAZ. Yükseklik, yan yana yerleşim, yaklaşma mesafesi ve
başlangıç/önceki konuma dönüş gibi tüm aritmetik Python'da (burada) yapılır.
"""
from __future__ import annotations

import json
import math
import time
from typing import Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from scene_engine import apply_actions_to_scene, copy_scene, get_obj_geom

FALLBACK_MESSAGE = "Anlayamadım, komutu farklı bir şekilde tekrar eder misiniz?"
API_ERROR_MESSAGE = (
    "Yapay zekâ servisine şu an ulaşılamıyor (bağlantı, kota veya API anahtarı hatası). "
    "Lütfen internetinizi ve GEMINI_API_KEY değerini kontrol edip tekrar deneyin."
)

# Endüstriyel Çalışma Alanı (Workspace Envelope) Sınırları
MAX_SINGLE_STEP_OFFSET = 25.0
WORKSPACE_BOUNDS = {
    "x": (-50.0, 50.0),
    "y": (-10.0, 30.0),
    "z": (-50.0, 50.0),
}
LIFT_CLEARANCE = 0.6       # place_on sırasında yüzey üstünden güvenli kaldırma payı
APPROACH_CLEARANCE = 0.5   # move_to / move_next_to hedef nesneye yaklaşma güvenlik payı
SURFACE_MARGIN = 0.05      # yüzeyde nesneler arası boşluk


# ---------------------------------------------------------
# GEMINI FUNCTION CALLING ŞEMALARI
# Python fonksiyonu yerine açık şema kullanılır: varsayılan değer / Literal desteği SDK sürümüne
# bağlı hatalara yol açabildiği için en güvenli yol budur. (Otomatik çağırma zaten kapalıdır.)
# ---------------------------------------------------------
def _obj(props: dict, required: list[str]) -> dict:
    return {"type": "OBJECT", "properties": props, "required": required}


TOOL_SPECS: list[dict] = [
    {
        "name": "move_object",
        "description": (
            "Hareketli bir nesneyi mevcut konumuna göre göreli [dx, dy, dz] vektörü kadar kaydırır. "
            "SADECE açık mesafe/yön verilen komutlarda kullanılır (ör. '3 birim sağa', 'yukarı kaldır'). "
            "Araçlar (kind=vehicle) yalnızca zeminde hareket eder: dy her zaman 0 olmalıdır. "
            "Sabit nesneler (movable=false) için kullanılmaz."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Sahnedeki hedef nesnenin tam adı (name)."},
                "dx": {"type": "NUMBER", "description": "X ofseti (+ sağa, - sola)."},
                "dy": {"type": "NUMBER", "description": "Y ofseti (+ yukarı, - aşağı)."},
                "dz": {"type": "NUMBER", "description": "Z ofseti (+ ileri, - geri)."},
            },
            ["target", "dx", "dy", "dz"],
        ),
    },
    {
        "name": "place_on",
        "description": (
            "Bir nesneyi (target) başka bir nesnenin (surface, ör. masa veya küp) üst yüzeyine yerleştirir. "
            "Yükseklik, hizalama ve güvenli yörünge otomatik hesaplanır; koordinat tahmini yapılmaz."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Taşınacak nesnenin tam adı."},
                "surface": {"type": "STRING", "description": "Üstüne konulacak yüzey nesnesinin tam adı."},
            },
            ["target", "surface"],
        ),
    },
    {
        "name": "move_to",
        "description": (
            "Bir nesneyi veya aracı (target), hedef nesneye (landmark, ör. kapı veya masa) çarpmadan "
            "hemen önüne kadar ilerletir."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "İlerletilecek nesne/aracın tam adı."},
                "landmark": {"type": "STRING", "description": "Hedef işaret nesnesinin tam adı."},
                "stop_distance": {
                    "type": "NUMBER",
                    "description": f"Durulacak güvenlik mesafesi (varsayılan {APPROACH_CLEARANCE}).",
                },
            },
            ["target", "landmark"],
        ),
    },
    {
        "name": "move_next_to",
        "description": "Bir nesneyi (target), başka bir nesnenin (reference) yanına yerleştirir.",
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Taşınacak nesnenin tam adı."},
                "reference": {"type": "STRING", "description": "Yanına gidilecek referans nesnenin tam adı."},
                "side": {
                    "type": "STRING",
                    "enum": ["left", "right", "front", "back", "nearest"],
                    "description": "Hangi tarafa: left=sol, right=sağ, front=ön(+z), back=arka(-z), nearest=en yakın.",
                },
                "gap": {"type": "NUMBER", "description": f"Nesneler arası boşluk (varsayılan {APPROACH_CLEARANCE})."},
            },
            ["target", "reference"],
        ),
    },
    {
        "name": "restore_position",
        "description": (
            "Bir nesneyi başlangıç konumuna (mode=initial) veya bir önceki konumuna (mode=previous) geri götürür. "
            "'Başlangıç konumuna döndür', 'eski yerine koy' -> initial; 'geri al', 'önceki konumuna getir' -> previous. "
            "Farkı Python hesaplar; sen koordinat hesaplama."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Geri götürülecek nesnenin tam adı."},
                "mode": {"type": "STRING", "enum": ["initial", "previous"], "description": "initial veya previous."},
            },
            ["target", "mode"],
        ),
    },
    {
        "name": "ask_clarification",
        "description": (
            "Komut belirsizse (aynı türden birden fazla nesne varken hangisi belirtilmemişse, hiç nesne "
            "belirtilmemişse, yön veya hedef eksikse) kullanıcıya kısa bir Türkçe netleştirme sorusu sorar."
        ),
        "parameters": _obj(
            {"question": {"type": "STRING", "description": "Kullanıcıya sorulacak açık ve kısa Türkçe soru."}},
            ["question"],
        ),
    },
    {
        "name": "reject_command",
        "description": (
            "Komut uygulanamazsa reddeder: sabit nesne taşıma, araç havaya kaldırma/üstüne koyma, sahnede olmayan "
            "nesne, desteklenmeyen eylem (aç, kır, yak...), çalışma alanı sınırı aşımı, sahneyle ilgisiz istek."
        ),
        "parameters": _obj(
            {"reason": {"type": "STRING", "description": "Reddetme gerekçesini açıklayan kısa Türkçe mesaj."}},
            ["reason"],
        ),
    },
]

TOOL_NAMES = [t["name"] for t in TOOL_SPECS]


def build_gemini_tools(types):
    """google.genai.types modülünü alıp Tool nesnesi üretir (SDK yalnızca gerektiğinde içe aktarılır)."""
    decls = [
        types.FunctionDeclaration(name=s["name"], description=s["description"], parameters=s["parameters"])
        for s in TOOL_SPECS
    ]
    return [types.Tool(function_declarations=decls)]


# ---------------------------------------------------------
# PYDANTIC DOĞRULAMA MODELLERİ
# ---------------------------------------------------------
class ActionItem(BaseModel):
    action: Literal["move"] = Field(..., description="Uygulanacak eylem türü")
    target: str = Field(..., min_length=1, description="Sahnedeki hedef nesne adı")
    pos: list[float] = Field(..., min_length=3, max_length=3, description="[dx, dy, dz] ofset vektörü")
    step_label: Optional[str] = Field(default=None, description="Ara nokta açıklaması (örn. 'yukarı kaldır')")
    undo: bool = Field(default=False, description="True ise bu hareket 'geri al' işlemidir (geçmiş yığınından çıkarılır)")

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
        cleaned = []
        for idx, coord in enumerate(v):
            if not math.isfinite(coord):
                raise ValueError("pos koordinatları geçerli sonlu sayılar olmalıdır.")
            val = round(float(coord), 3)
            if abs(val) > MAX_SINGLE_STEP_OFFSET:
                axis = ("X", "Y", "Z")[idx]
                raise ValueError(
                    f"Güvenlik sınırı aşıldı: {axis} ekseninde tek adımda en fazla "
                    f"±{MAX_SINGLE_STEP_OFFSET} birim hareket edilebilir (istenen: {val})."
                )
            cleaned.append(val)
        return cleaned


class AgentResponse(BaseModel):
    type: Literal["action", "ask_user", "reject_command"]
    actions: Optional[list[ActionItem]] = None
    question: Optional[str] = None
    reason: Optional[str] = None
    tool_calls_summary: Optional[list[str]] = None

    @model_validator(mode="after")
    def validate_by_type(self) -> "AgentResponse":
        if self.type == "action":
            if not self.actions:
                raise ValueError("type='action' olduğunda 'actions' listesi en az 1 eylem içermelidir.")
        elif self.type == "ask_user":
            if not self.question or not self.question.strip():
                raise ValueError("type='ask_user' olduğunda 'question' alanı dolu olmalıdır.")
        elif self.type == "reject_command":
            if not self.reason or not self.reason.strip():
                raise ValueError("type='reject_command' olduğunda 'reason' alanı dolu olmalıdır.")
        return self


# ---------------------------------------------------------
# YARDIMCILAR
# ---------------------------------------------------------
def _norm(s) -> str:
    return str(s or "").strip().lower()


def _find_obj(scene_map: dict[str, dict], raw) -> Optional[dict]:
    """Ad eşleştirme: tam eşleşme, sonra boşluk->alt çizgi toleransı."""
    key = _norm(raw)
    if key in scene_map:
        return scene_map[key]
    alt = key.replace(" ", "_")
    return scene_map.get(alt)


def _move(target: str, pos: list[float], label: Optional[str] = None, undo: bool = False) -> list[dict]:
    """
    Tek bir hareketi, tek adım sınırını (MAX_SINGLE_STEP_OFFSET) aşmayacak şekilde eşit parçalara böler.
    (Planlayıcının ürettiği uzun yaklaşmalar böylece geçersiz sayılmaz.)
    """
    biggest = max(abs(c) for c in pos)
    n = max(1, math.ceil(biggest / MAX_SINGLE_STEP_OFFSET))
    out = []
    for i in range(n):
        item = {
            "action": "move",
            "target": target,
            "pos": [round(c / n, 3) for c in pos],
        }
        if label:
            item["step_label"] = label if n == 1 else f"{label} ({i + 1}/{n})"
        if undo:
            item["undo"] = True
        out.append(item)
    return out


def _two_phase(target: str, dx: float, dy: float, dz: float, label: str, undo: bool = False) -> list[dict]:
    """
    Yatay + dikey hareketi güvenli sırayla üretir:
      yükseliyorsa  : önce dikey, sonra yatay
      alçalıyorsa   : önce yatay, sonra dikey
    """
    horiz = abs(dx) > 1e-3 or abs(dz) > 1e-3
    vert = abs(dy) > 1e-3
    steps: list[dict] = []
    if vert and horiz:
        if dy > 0:
            steps += _move(target, [0.0, dy, 0.0], f"{label}: yukarı", undo)
            steps += _move(target, [dx, 0.0, dz], f"{label}: yatay", undo)
        else:
            steps += _move(target, [dx, 0.0, dz], f"{label}: yatay", undo)
            steps += _move(target, [0.0, dy, 0.0], f"{label}: aşağı", undo)
    elif horiz:
        steps += _move(target, [dx, 0.0, dz], label, undo)
    elif vert:
        steps += _move(target, [0.0, dy, 0.0], label, undo)
    return steps


def _find_free_spot_on_surface(
    t_obj: dict, s_obj: dict, s_top_y: float, scene_map: dict[str, dict]
) -> Optional[tuple[float, float]]:
    """
    Yüzeyin üstünde (varsa) zaten duran nesnelerle çakışmayan, merkeze en yakın boş (x, z) noktasını bulur.
    Boş yer yoksa None döner.
    """
    t_c, t_s = get_obj_geom(t_obj)
    s_c, s_s = get_obj_geom(s_obj)

    occupants = []
    for o in scene_map.values():
        if o["name"] in (t_obj["name"], s_obj["name"]):
            continue
        oc, osz = get_obj_geom(o)
        o_bottom = oc[1] - osz[1] / 2.0
        on_surface = (
            abs(o_bottom - s_top_y) <= 0.15
            and abs(oc[0] - s_c[0]) < s_s[0] / 2.0
            and abs(oc[2] - s_c[2]) < s_s[2] / 2.0
        )
        if on_surface:
            occupants.append((oc, osz))

    if not occupants:
        return s_c[0], s_c[2]

    max_dx = max((s_s[0] - t_s[0]) / 2.0, 0.0)
    max_dz = max((s_s[2] - t_s[2]) / 2.0, 0.0)
    steps = 8
    candidates = []
    for ix in range(-steps, steps + 1):
        for iz in range(-steps, steps + 1):
            ox = max_dx * ix / steps if max_dx > 0 else 0.0
            oz = max_dz * iz / steps if max_dz > 0 else 0.0
            candidates.append((ox, oz))
    candidates = sorted(set(candidates), key=lambda p: math.hypot(*p))

    for ox, oz in candidates:
        cx, cz = s_c[0] + ox, s_c[2] + oz
        free = True
        for oc, osz in occupants:
            if (
                abs(cx - oc[0]) < (t_s[0] + osz[0]) / 2.0 + SURFACE_MARGIN
                and abs(cz - oc[2]) < (t_s[2] + osz[2]) / 2.0 + SURFACE_MARGIN
            ):
                free = False
                break
        if free:
            return cx, cz
    return None


# ---------------------------------------------------------
# DETERMİNİSTİK SEMANTİK ÇÖZÜCÜ (FUNCTION CALLS -> WAYPOINTS)
# ---------------------------------------------------------
def _resolve_single_call(
    fn_name: str,
    args: dict,
    scene_map: dict[str, dict],
    memory: dict,
) -> tuple[str, list[dict], str]:
    """
    Tek bir fonksiyon çağrısını çözer.
    Dönüş: (durum: 'action'|'ask_user'|'reject_command'|'error', action_listesi, mesaj)
    'error' = modelin düzeltmesi gereken hata (retry tetikler).
    """
    if fn_name == "ask_clarification":
        q = str(args.get("question", "")).strip()
        if not q:
            return "error", [], "ask_clarification çağrısında 'question' boş olamaz."
        return "ask_user", [], q

    if fn_name == "reject_command":
        r = str(args.get("reason", "")).strip()
        if not r:
            return "error", [], "reject_command çağrısında 'reason' boş olamaz."
        return "reject_command", [], r

    # ---------------- move_object ----------------
    if fn_name == "move_object":
        obj = _find_obj(scene_map, args.get("target"))
        if obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. Sahnede olmayan nesneler için reject_command çağır."
        name = obj["name"]
        if not obj.get("movable", True):
            return "reject_command", [], f"'{name}' sabit bir nesnedir ve hareket ettirilemez."
        try:
            dx = float(args.get("dx", 0.0))
            dy = float(args.get("dy", 0.0))
            dz = float(args.get("dz", 0.0))
        except (TypeError, ValueError):
            return "error", [], "move_object için dx, dy, dz sayısal olmalıdır."
        if not all(math.isfinite(v) for v in (dx, dy, dz)):
            return "error", [], "move_object için dx, dy, dz sonlu sayılar olmalıdır."
        if max(abs(dx), abs(dy), abs(dz)) < 1e-6:
            return "error", [], "Hareket miktarı sıfır; miktar belirtilmemişse varsayılan 2.0 birim kullan ya da ask_clarification çağır."
        if obj.get("kind") == "vehicle" and abs(dy) > 1e-4:
            return "reject_command", [], f"'{name}' bir kara aracıdır; dikey (Y ekseni) hareket edemez, yalnızca zeminde ilerleyebilir."
        biggest = max(abs(dx), abs(dy), abs(dz))
        if biggest > MAX_SINGLE_STEP_OFFSET:
            return "reject_command", [], (
                f"İstenen hareket ({round(biggest, 2)} birim) tek adım güvenlik sınırını "
                f"(±{MAX_SINGLE_STEP_OFFSET} birim) aşıyor."
            )
        return "action", _move(name, [round(dx, 3), round(dy, 3), round(dz, 3)]), ""

    # ---------------- place_on ----------------
    if fn_name == "place_on":
        t_obj = _find_obj(scene_map, args.get("target"))
        s_obj = _find_obj(scene_map, args.get("surface"))
        if t_obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        if s_obj is None:
            return "error", [], f"'{args.get('surface')}' sahnede bulunmuyor. reject_command çağır."
        t_name, s_name = t_obj["name"], s_obj["name"]
        if t_name == s_name:
            return "reject_command", [], "Bir nesne kendisinin üstüne yerleştirilemez."
        if not t_obj.get("movable", True):
            return "reject_command", [], f"'{t_name}' sabit bir nesne olduğu için taşınamaz."
        if t_obj.get("kind") == "vehicle":
            return "reject_command", [], f"'{t_name}' bir araçtır; başka bir nesnenin üstüne yerleştirilemez."

        t_center, t_size = get_obj_geom(t_obj)
        s_center, s_size = get_obj_geom(s_obj)

        t_min_y = t_center[1] - t_size[1] / 2.0
        t_max_y = t_center[1] + t_size[1] / 2.0
        s_max_y = s_center[1] + s_size[1] / 2.0

        spot = _find_free_spot_on_surface(t_obj, s_obj, s_max_y, scene_map)
        if spot is None:
            return "reject_command", [], f"'{s_name}' üzerinde '{t_name}' için boş yer kalmadı."

        dx = round(spot[0] - t_center[0], 3)
        dz = round(spot[1] - t_center[2], 3)
        final_dy = round(s_max_y - t_min_y, 3)

        if abs(dx) < 1e-3 and abs(dz) < 1e-3 and abs(final_dy) < 1e-3:
            return "reject_command", [], f"'{t_name}' zaten '{s_name}' nesnesinin üstünde bulunuyor."

        # 3 aşamalı güvenli yörünge: kaldır -> yüzey hizasına taşı -> indir
        safe_top_y = max(t_max_y, s_max_y + t_size[1]) + LIFT_CLEARANCE
        lift_dy = round(max(safe_top_y - t_max_y, 0.0), 3)
        drop_dy = round(final_dy - lift_dy, 3)

        waypoints: list[dict] = []
        if lift_dy > 1e-3:
            waypoints += _move(t_name, [0.0, lift_dy, 0.0], "yukarı kaldır")
        if abs(dx) > 1e-3 or abs(dz) > 1e-3:
            waypoints += _move(t_name, [dx, 0.0, dz], f"{s_name} hizasına taşı")
        if abs(drop_dy) > 1e-3:
            waypoints += _move(t_name, [0.0, drop_dy, 0.0], f"{s_name} üstüne indir")
        return "action", waypoints, ""

    # ---------------- move_to ----------------
    if fn_name == "move_to":
        t_obj = _find_obj(scene_map, args.get("target"))
        l_obj = _find_obj(scene_map, args.get("landmark"))
        if t_obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        if l_obj is None:
            return "error", [], f"'{args.get('landmark')}' sahnede bulunmuyor. reject_command çağır."
        t_name, l_name = t_obj["name"], l_obj["name"]
        if t_name == l_name:
            return "reject_command", [], "Bir nesne kendisinin konumuna ilerletilemez."
        if not t_obj.get("movable", True):
            return "reject_command", [], f"'{t_name}' sabit bir nesnedir ve hareket ettirilemez."

        try:
            stop_dist = max(float(args.get("stop_distance", APPROACH_CLEARANCE)), 0.1)
        except (TypeError, ValueError):
            stop_dist = APPROACH_CLEARANCE

        t_center, t_size = get_obj_geom(t_obj)
        l_center, l_size = get_obj_geom(l_obj)

        vx, vz = l_center[0] - t_center[0], l_center[2] - t_center[2]
        dist_xz = math.hypot(vx, vz)
        if dist_xz < 1e-4:
            return "reject_command", [], f"'{t_name}' zaten '{l_name}' ile aynı yatay konumda."

        ux, uz = vx / dist_xz, vz / dist_xz
        # Yön boyunca iki kutunun yarı-genişlik izdüşümleri + güvenlik payı (AABB'ler için temastan hep önce durur)
        proj_t = abs(ux) * (t_size[0] / 2.0) + abs(uz) * (t_size[2] / 2.0)
        proj_l = abs(ux) * (l_size[0] / 2.0) + abs(uz) * (l_size[2] / 2.0)
        travel = dist_xz - (proj_t + proj_l + stop_dist)
        if travel <= 0.05:
            return "reject_command", [], f"'{t_name}' zaten '{l_name}' önüne güvenli mesafede yaklaşmış durumda."

        return "action", _move(t_name, [round(ux * travel, 3), 0.0, round(uz * travel, 3)], f"{l_name} önüne ilerle"), ""

    # ---------------- move_next_to ----------------
    if fn_name == "move_next_to":
        t_obj = _find_obj(scene_map, args.get("target"))
        r_obj = _find_obj(scene_map, args.get("reference"))
        if t_obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        if r_obj is None:
            return "error", [], f"'{args.get('reference')}' sahnede bulunmuyor. reject_command çağır."
        t_name, r_name = t_obj["name"], r_obj["name"]
        if t_name == r_name:
            return "reject_command", [], "Bir nesne kendisinin yanına konulamaz."
        if not t_obj.get("movable", True):
            return "reject_command", [], f"'{t_name}' sabit bir nesnedir ve hareket ettirilemez."

        side = _norm(args.get("side", "nearest"))
        try:
            gap = max(float(args.get("gap", APPROACH_CLEARANCE)), 0.1)
        except (TypeError, ValueError):
            gap = APPROACH_CLEARANCE

        t_center, t_size = get_obj_geom(t_obj)
        r_center, r_size = get_obj_geom(r_obj)

        candidates = {
            "right": [r_center[0] + (r_size[0] + t_size[0]) / 2.0 + gap, r_center[2]],
            "left": [r_center[0] - (r_size[0] + t_size[0]) / 2.0 - gap, r_center[2]],
            "front": [r_center[0], r_center[2] + (r_size[2] + t_size[2]) / 2.0 + gap],
            "back": [r_center[0], r_center[2] - (r_size[2] + t_size[2]) / 2.0 - gap],
        }
        if side in candidates:
            dest_x, dest_z = candidates[side]
        else:
            dest_x, dest_z = min(
                candidates.values(),
                key=lambda pt: math.hypot(pt[0] - t_center[0], pt[1] - t_center[2]),
            )

        dx = round(dest_x - t_center[0], 3)
        dz = round(dest_z - t_center[2], 3)

        # Dikey hizalama: hedefin tabanı, referansın tabanıyla aynı seviyeye gelsin (havada asılı kalmasın)
        t_bottom = t_center[1] - t_size[1] / 2.0
        r_bottom = r_center[1] - r_size[1] / 2.0
        dy = round(r_bottom - t_bottom, 3)
        if abs(dy) < 0.02:
            dy = 0.0
        if t_obj.get("kind") == "vehicle":
            dy = 0.0  # araçlar yalnızca zeminde hareket eder

        steps = _two_phase(t_name, dx, dy, dz, f"{r_name} yanına")
        if not steps:
            return "reject_command", [], f"'{t_name}' zaten '{r_name}' nesnesinin yanında."
        return "action", steps, ""

    # ---------------- restore_position ----------------
    if fn_name == "restore_position":
        obj = _find_obj(scene_map, args.get("target"))
        if obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        name = obj["name"]
        if not obj.get("movable", True):
            return "reject_command", [], f"'{name}' sabit bir nesnedir ve hareket ettirilemez."

        mode = _norm(args.get("mode", "initial"))
        key = name.lower()
        if mode == "previous":
            dest = memory.get("previous", {}).get(key)
            if dest is None:
                return "reject_command", [], f"'{name}' için kayıtlı bir önceki konum yok (nesne henüz hareket ettirilmemiş)."
        else:
            mode = "initial"
            dest = memory.get("initial", {}).get(key)
            if dest is None:
                return "reject_command", [], f"'{name}' için başlangıç konumu kaydı bulunamadı."

        cur = [float(c) for c in obj.get("position", [0.0, 0.0, 0.0])]
        dx, dy, dz = (round(dest[i] - cur[i], 3) for i in range(3))
        if max(abs(dx), abs(dy), abs(dz)) < 1e-3:
            where = "başlangıç konumunda" if mode == "initial" else "önceki konumunda"
            return "reject_command", [], f"'{name}' zaten {where}."
        if obj.get("kind") == "vehicle":
            dy = 0.0

        label = "başlangıç konumuna dön" if mode == "initial" else "önceki konuma dön"
        steps = _two_phase(name, dx, dy, dz, label, undo=(mode == "previous"))
        return "action", steps, ""

    return "error", [], f"Bilinmeyen araç çağrısı: '{fn_name}'."


def _validate_candidate(candidate: dict) -> tuple[Optional[dict], str]:
    """Pydantic doğrulaması. (model_dump sözlüğü, hata_mesajı) döner."""
    try:
        validated = AgentResponse.model_validate(candidate)
    except ValidationError as e:
        first = e.errors()[0]
        loc = ".".join(str(x) for x in first.get("loc", []))
        return None, f"Pydantic doğrulama hatası ({loc}): {first.get('msg', 'Şema doğrulama hatası')}"
    return validated.model_dump(exclude_none=True), ""


def resolve_and_validate_function_calls(
    function_calls: list,
    scene_objects: list[dict],
    memory: Optional[dict] = None,
) -> tuple[bool, Optional[dict], str]:
    """
    Gemini'den dönen function_calls listesini çözer, birleştirir ve Pydantic + çalışma alanı sınırlarıyla doğrular.
    Politikalar:
      - Çoklu çağrıda bir çağrı dahi reddedilirse tümü atomik olarak reddedilir.
      - Aynı turdaki ardışık çağrılar, önceki çağrıların sonucunu görür (çalışma kopyası güncellenir).
    """
    if not function_calls:
        return False, None, "Model hiçbir fonksiyon çağrısı (function_call) üretmedi."

    memory = memory or {"initial": {}, "previous": {}}

    original_map = {str(o.get("name", "")).strip().lower(): o for o in scene_objects if str(o.get("name", "")).strip()}
    working_scene = copy_scene({"objects": scene_objects})["objects"]
    scene_map = {str(o.get("name", "")).strip().lower(): o for o in working_scene if str(o.get("name", "")).strip()}

    merged_actions: list[dict] = []
    call_summaries: list[str] = []
    ask_messages: list[str] = []
    reject_reasons: list[str] = []

    for call in function_calls:
        fn_name = getattr(call, "name", "") or ""
        fn_args = dict(getattr(call, "args", {}) or {})
        call_summaries.append(f"{fn_name}({json.dumps(fn_args, ensure_ascii=False)})")

        status, resolved, msg = _resolve_single_call(fn_name, fn_args, scene_map, memory)
        if status == "error":
            return False, None, msg
        if status == "reject_command":
            reject_reasons.append(msg)
        elif status == "ask_user":
            ask_messages.append(msg)
        elif status == "action":
            merged_actions.extend(resolved)
            apply_actions_to_scene(working_scene, resolved)  # sonraki çağrılar güncel konumu görsün

    if reject_reasons:
        candidate = {"type": "reject_command", "reason": " ".join(reject_reasons), "tool_calls_summary": call_summaries}
    elif ask_messages:
        candidate = {"type": "ask_user", "question": " ".join(ask_messages), "tool_calls_summary": call_summaries}
    else:
        candidate = {"type": "action", "actions": merged_actions, "tool_calls_summary": call_summaries}

    dumped, err = _validate_candidate(candidate)
    if dumped is None:
        return False, None, err

    # Kümülatif çalışma alanı kafesi kontrolü (orijinal konumlardan başlayarak)
    if dumped.get("type") == "action":
        sim_pos = {k: list(o.get("position", [0.0, 0.0, 0.0])) for k, o in original_map.items()}
        for item in dumped.get("actions", []):
            key = str(item["target"]).lower()
            cur = sim_pos[key]
            nx, ny, nz = (cur[i] + item["pos"][i] for i in range(3))
            if not (
                WORKSPACE_BOUNDS["x"][0] <= nx <= WORKSPACE_BOUNDS["x"][1]
                and WORKSPACE_BOUNDS["y"][0] <= ny <= WORKSPACE_BOUNDS["y"][1]
                and WORKSPACE_BOUNDS["z"][0] <= nz <= WORKSPACE_BOUNDS["z"][1]
            ):
                return (
                    False,
                    None,
                    f"Çalışma alanı sınırı aşıldı: '{item['target']}' nesnesinin hedef konumu "
                    f"[{round(nx, 2)}, {round(ny, 2)}, {round(nz, 2)}] güvenli sahne sınırları "
                    f"(X:{WORKSPACE_BOUNDS['x']}, Y:{WORKSPACE_BOUNDS['y']}, Z:{WORKSPACE_BOUNDS['z']}) dışına çıkıyor. "
                    f"Bu komutu 'reject_command' ile reddetmelisin.",
                )
            sim_pos[key] = [nx, ny, nz]

    return True, dumped, ""


# ---------------------------------------------------------
# SİSTEM YÖNERGESİ
# ---------------------------------------------------------
def build_memory_summary(memory: dict) -> str:
    return (
        f"Başlangıç konumları: {json.dumps(memory.get('initial', {}), ensure_ascii=False)}\n"
        f"Bir önceki konumlar (kayıt varsa): {json.dumps(memory.get('previous', {}), ensure_ascii=False)}"
    )


def build_system_instruction(scene_objects: list[dict], memory: dict) -> str:
    """Canlı sahneye, boyutlara, taşınabilirliğe ve konum geçmişine göre sistem yönergesi üretir."""
    objects_summary = json.dumps(scene_objects, ensure_ascii=False)
    names = ", ".join(str(o.get("name")) for o in scene_objects)

    return f"""
Sen 3B bir sanal ortamda nesneleri ve araçları yöneten bir yapay zeka ajanısın.
Kullanıcının Türkçe komutunu analiz et ve HER ZAMAN sana verilen araçlardan (function) en uygun olanını/olanlarını çağır.
Düz metin cevap verme; sadece araç çağır. KOORDİNAT HESAPLAMA: konum, yükseklik ve fark hesabını Python yapar.

SAHNE NESNELERİ (name, color, kind, movable, position, bounds_center, size):
{objects_summary}
Geçerli nesne adları: {names}

KONUM BELLEĞİ:
{build_memory_summary(memory)}

ÇALIŞMA ALANI SINIRLARI:
- Tek adımda en fazla ±{MAX_SINGLE_STEP_OFFSET} birim hareket. Sahne sınırları: X {WORKSPACE_BOUNDS['x']}, Y {WORKSPACE_BOUNDS['y']}, Z {WORKSPACE_BOUNDS['z']}.

NESNE EŞLEŞTİRME:
- Araç tam adı olarak sahnedeki "name" değerini kullan (ör. "cube", "white_table").
- Renk belirtilmişse sahnedeki "color" alanıyla eşleştir ("kırmızı küp" -> color=kırmızı olan küp). Renk, belirsizliği ortadan kaldırır.
- Eş anlamlılar: küp/kutu/blok -> küp; küre/top -> sphere; silindir -> cylinder; araç/araba/kamyonet/kamyon -> kind=vehicle;
  masa -> table; kapı -> door; sandalye -> chair.
- Aynı tür ve renkte birden fazla nesne varsa (ör. iki kahverengi sandalye) soruda nesnelerin teknik adlarını (chair_1, chair_2) veya konum ipuçlarını belirt.

ARAÇ SEÇİM KURALLARI:
1. "X'i Y'nin üstüne koy / yerleştir"                      -> place_on(target, surface)
2. "X'i Y'ye kadar ilerlet / sür / götür", "Y'nin önüne"   -> move_to(target, landmark)
3. "X'i Y'nin yanına / sağına / soluna / önüne / arkasına" -> move_next_to(target, reference, side)
   (sağ=right, sol=left, ön=front, arka=back, yön yoksa nearest)
4. "N birim sağa/sola/ileri/geri/yukarı/aşağı"            -> move_object(target, dx, dy, dz)
   Yönler: sağa +dx, sola -dx, yukarı +dy, aşağı -dy, ileri +dz, geri -dz. Miktar yoksa 2.0 birim al.
   Araçlar için dy=0 olmalıdır.
5. "başlangıç konumuna / eski yerine döndür"               -> restore_position(target, mode="initial")
   "önceki konumuna getir / geri al"                       -> restore_position(target, mode="previous")
6. BELİRSİZLİK -> ask_clarification(question):
   - Aynı türden birden fazla nesne var ve kullanıcı hangisi olduğunu ayırt edemiyorsa (ör. iki masa, iki kapı,
     iki sandalye, iki küp). Seçenekleri sorunda say.
   - Hiç nesne belirtilmemişse ("sağa kaydır", "şunu kaldır", "nesneyi oynat"); önceki TAMAMLANMIŞ komuttaki nesneyi VARSAYMA.
   - İSTİSNA: Önceki ajan mesajı bir netleştirme sorusuysa ve kullanıcı o soruya kısa cevap veriyorsa
     (ör. "beyaz masa"), asıl komutu bu cevapla birleştirip uygun aracı çağır.
7. REDDETME -> reject_command(reason):
   - Sabit nesne (movable=false: masalar, kapılar) hareket ettirilmek isteniyorsa.
   - Araç havaya kaldırılmak veya bir nesnenin üstüne konulmak isteniyorsa.
   - Sahnede olmayan nesne isteniyorsa.
   - Desteklenmeyen eylem (aç, kapat, kır, yak, uçur, göm, boya...) isteniyorsa.
   - Sahneyle ilgisiz istekler (hava durumu, sohbet vb.).
   - Sınır aşan miktarlar (tek adımda ±{MAX_SINGLE_STEP_OFFSET} birimden fazla).
8. ÇOKLU KOMUT: Aynı cümlede birden fazla bağımsız eylem varsa ilgili araçları AYNI turda birlikte çağır.
""".strip()


def history_turns(user_prompt: str, result: dict) -> list[dict]:
    """Bir komut/sonuç çiftini diyalog belleği girdilerine çevirir (app.py ve test_runner.py ortak kullanır)."""
    rtype = result.get("type")
    if rtype == "ask_user":
        model_text = f"Netleştirme sorusu sordum: {result.get('question')}"
    elif rtype == "reject_command":
        model_text = f"Komutu reddettim: {result.get('reason')}"
    else:
        model_text = "Çağırdığım araçlar: " + "; ".join(result.get("tool_calls_summary", []))
    return [{"role": "user", "text": user_prompt}, {"role": "model", "text": model_text}]


# ---------------------------------------------------------
# GEMINI ÇAĞRISI + RETRY / FALLBACK
# ---------------------------------------------------------
def _build_contents(types, history: list[dict], user_prompt: str, extra: list[tuple[str, str]]):
    """chat_history: [{'role': 'user'|'model', 'text': str}] -> types.Content listesi."""
    items = list(history)
    # Konuşma 'model' ile başlamasın
    while items and items[0].get("role") == "model":
        items.pop(0)
    items.append({"role": "user", "text": user_prompt})
    for role, text in extra:
        items.append({"role": role, "text": text})
    return [
        types.Content(role="model" if it["role"] == "model" else "user", parts=[types.Part(text=it["text"])])
        for it in items
    ]


def generate_validated_response(
    client,
    model_name: str,
    user_prompt: str,
    system_instruction: str,
    chat_history: list[dict],
    scene_objects: list[dict],
    memory: Optional[dict] = None,
    max_retries: int = 2,
    retry_wait_base: float = 1.0,
) -> dict:
    """
    Gemini yerel Function Calling (mode='ANY', otomatik çağırma kapalı) çağrısını
    Semantik Çözücü + Pydantic doğrulama + Retry/Fallback kalkanı içinde çalıştırır.
    """
    from google.genai import types  # SDK yalnızca burada gerekli (offline testler SDK'sız çalışsın)

    total_attempts = max_retries + 1
    last_error = ""
    api_failure_count = 0
    extra_turns: list[tuple[str, str]] = []

    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        tools=build_gemini_tools(types),
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode="ANY")
        ),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        temperature=0.0,
    )

    for attempt in range(1, total_attempts + 1):
        contents = _build_contents(types, chat_history, user_prompt, extra_turns)
        try:
            response = client.models.generate_content(model=model_name, contents=contents, config=config)
            calls = list(response.function_calls or [])
        except Exception as api_err:  # ağ, kota, anahtar, model adı hatası...
            api_failure_count += 1
            last_error = f"API çağrı hatası: {api_err}"
            print(f"[OutputGuard] Deneme {attempt}/{total_attempts} API hatası: {api_err}")
            if attempt < total_attempts:
                wait = retry_wait_base * attempt
                print(f"[OutputGuard] Kota/bağlantı koruması: {wait} sn bekleniyor...")
                time.sleep(wait)
            continue

        ok, parsed, err_msg = resolve_and_validate_function_calls(calls, scene_objects, memory)
        if ok and parsed is not None:
            if attempt > 1:
                print(f"[OutputGuard] Çıktı {attempt}. denemede otomatik onarıldı (Self-Healing).")
            parsed["_raw_json"] = json.dumps(parsed, ensure_ascii=False)
            parsed["_attempts"] = attempt
            return parsed

        last_error = err_msg
        called_str = ", ".join(
            f"{getattr(c, 'name', '')}({dict(getattr(c, 'args', {}) or {})})" for c in calls
        ) or "yok"
        print(f"[OutputGuard] Deneme {attempt}/{total_attempts} reddedildi ({called_str}) -> {err_msg}")

        extra_turns = [
            ("model", f"Çağırdığım fonksiyon(lar): {called_str}"),
            (
                "user",
                f"SİSTEM DOĞRULAMA HATASI: {err_msg}\n"
                "Bu hatayı düzelt ve uygun aracı çağır. Komut sınır dışıysa, sabit nesneye yönelikse, "
                "sahnede olmayan bir nesneyi içeriyorsa 'reject_command'; belirsizse 'ask_clarification' çağır.",
            ),
        ]

    if api_failure_count == total_attempts:
        print(f"[OutputGuard API Error] Tüm denemeler API/ağ hatası ile sonuçlandı: {last_error}")
        return {"type": "api_error", "message": API_ERROR_MESSAGE, "error_detail": last_error, "_attempts": total_attempts}

    print(f"[OutputGuard Fallback] {total_attempts} denemede de geçerli yanıt alınamadı. Son hata: {last_error}")
    return {"type": "fallback", "message": FALLBACK_MESSAGE, "error_detail": last_error, "_attempts": total_attempts}