"""
app.py
======
3B Sanal Ortam LLM Ajanı: Gradio arayüzü + Unity WebSocket sunucusu + ajan hattı.

Çalıştırma:
    set GEMINI_API_KEY=...        (Windows)   |   export GEMINI_API_KEY=...   (Linux/Mac)
    python app.py
"""
import asyncio
import json
import os
import threading
import time

import gradio as gr
import websockets
from google import genai

try:  # websockets >= 14
    from websockets.asyncio.server import serve as ws_serve
except ImportError:  # websockets < 14
    from websockets import serve as ws_serve

from output_guard import (
    API_ERROR_MESSAGE,
    FALLBACK_MESSAGE,
    FLOOR_Y,
    MAX_SINGLE_STEP_OFFSET,
    WORKSPACE_BOUNDS,
    build_system_instruction,
    generate_validated_response,
    history_turns,
)
from scene_engine import (
    SpatialMemory, apply_actions_to_scene, check_action_collisions, overlapping_pairs, plan_safe_actions, scene_warnings,
)
import stt_adapter  # WHISPER_AVAILABLE çalışma anında değişebilir: değeri kopyalamak yerine modülden okunur
from stt_adapter import normalize_turkish_text, transcribe_audio

# ---------------------------------------------------------
# KONFİGÜRASYON
# ---------------------------------------------------------
# API anahtarını KODA YAZMAYIN (repo herkese açık). Ortam değişkeni kullanın.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

HOST = "localhost"
PORT = 8080
UNITY_ACK_TIMEOUT = 5.0        # Unity'nin "komutu aldım" (action_ack) cevabı için bekleme (sn)
UNITY_DEFAULT_ESTIMATE = 15.0  # ack gelmezse varsayılan hareket süresi tahmini (sn)
MOCK_SCENE_PATH = "mock_scene.json"
LIVE_SNAPSHOT_PATH = "live_scene_snapshot.json"

# ---------------------------------------------------------
# GLOBAL DURUM
# ---------------------------------------------------------
CURRENT_SCENE_STATE: dict = {"objects": []}
MEMORY = SpatialMemory()
CHAT_HISTORY: list[dict] = []         # [{'role': 'user'|'model', 'text': str}]
ACTIVE_WEBSOCKET = None
WS_LOOP = None
PENDING_DECISION = None               # Bekleyen onay paketi ("mock" veya "collision")

PIPELINE_LOCK = threading.RLock()     # Gradio işleyicileri ayrı thread'lerde çalışabilir
SCENE_SYNC = threading.Event()        # Unity yeni scene_state gönderdiğinde set edilir
ACK_EVENT = threading.Event()         # Unity action_ack gönderdiğinde set edilir
LAST_ACK: dict | None = None
LAST_UNITY_RESULT: dict | None = None  # Unity'nin son action_result geri bildirimi
SCENE_WARNINGS: list[str] = []         # sahne kurulum uyarıları (ör. zemine gömülü nesneler)
BASELINE_OVERLAPS: set = set()         # sahne ilk yüklendiğinde zaten iç içe olan çiftler (uyarılmaz)
WARNED_OVERLAPS: set = set()           # kullanıcıya bildirilmiş ve hâlâ süren iç içe geçmeler


def overlap_note() -> str:
    """Kullanıcı Unity'de elle nesneleri iç içe geçirdiyse (ör. sandalyeyi masaya sokmak) bir kez uyarır."""
    global WARNED_OVERLAPS
    current = overlapping_pairs(CURRENT_SCENE_STATE.get("objects", [])) - BASELINE_OVERLAPS
    new = current - WARNED_OVERLAPS
    WARNED_OVERLAPS = current
    if not new:
        return ""
    pairs = ", ".join(" ↔ ".join(sorted(p)) for p in sorted(new, key=lambda x: sorted(x)))
    return (f"⚠️ **Sahnede iç içe geçmiş nesneler var:** {pairs}. Bunlar için başlangıçtaki çakışma tolerans edilir, "
            f"ama hedef konum başka bir nesneyle çakışıyorsa komut reddedilebilir; gerekirse Unity'de ayırın.")


def refresh_scene_warnings(objects: list) -> None:
    """Sahne ilk yüklendiğinde fiziksel tutarsızlıkları (zemine gömülü primitifler vb.) tespit eder."""
    global SCENE_WARNINGS
    SCENE_WARNINGS = scene_warnings(objects, FLOOR_Y)
    for w in SCENE_WARNINGS:
        print(f"[Sahne Uyarısı] {w}")


SCENE_REFRESH_TIMEOUT = 3.0    # Unity'den güncel sahne beklenirken en fazla bekleme (sn)


def refresh_scene_from_unity() -> bool:
    """
    Komut işlenmeden ÖNCE Unity'den güncel sahne durumunu ister. Kullanıcı nesneleri Unity editöründe elle
    oynatmış olabilir; Python eski konumlarla plan yaparsa çarpışma/rota hesabı gerçeği yansıtmaz.
    """
    if not is_unity_connected():
        return False
    SCENE_SYNC.clear()
    try:
        fut = asyncio.run_coroutine_threadsafe(
            ACTIVE_WEBSOCKET.send(json.dumps({"type": "request_scene_state"})), WS_LOOP
        )
        fut.result(timeout=2.0)
    except Exception as e:  # noqa: BLE001
        print(f"[WebSocket] Sahne isteği gönderilemedi: {e}")
        return False
    got = SCENE_SYNC.wait(timeout=SCENE_REFRESH_TIMEOUT)
    if not got:
        print("[WebSocket] UYARI: Unity güncel sahne durumunu zamanında göndermedi; son bilinen sahne kullanılıyor.")
    return got


def is_unity_connected() -> bool:
    return ACTIVE_WEBSOCKET is not None and WS_LOOP is not None


def get_status_markdown() -> str:
    stt_badge = "🟢 **Whisper STT Aktif**" if stt_adapter.WHISPER_AVAILABLE else "🟡 **Whisper Devre Dışı (Yalnızca Yazılı)**"
    unity_badge = (
        "🟢 **Unity Bağlı (Canlı Sahne Aktif)**"
        if is_unity_connected()
        else "🔴 **Unity Bağlı Değil (Play Modu Kapalı / Mock Beklemede)**"
    )
    key_badge = "🟢 **API Anahtarı Tanımlı**" if client else "🔴 **GEMINI_API_KEY Tanımsız**"
    warn = ("\n\n⚠️ **Sahne uyarısı:** " + " · ".join(SCENE_WARNINGS)) if SCENE_WARNINGS else ""
    return (
        "# 🤖 3B Sanal Ortam Yapay Zekâ Ajanı (Function Calling & Bounds)\n"
        f"**Ses:** {stt_badge}  |  **Simülasyon:** {unity_badge}  |  **LLM:** {key_badge} (`{GEMINI_MODEL}`)  |  "
        f"**Port:** `ws://{HOST}:{PORT}`" + warn
    )


def load_mock_scene():
    """Unity henüz bağlı değilse yedek mock_scene.json dosyasını yükler."""
    global CURRENT_SCENE_STATE
    if os.path.exists(MOCK_SCENE_PATH):
        with open(MOCK_SCENE_PATH, "r", encoding="utf-8") as f:
            CURRENT_SCENE_STATE = json.load(f)
        MEMORY.reset(CURRENT_SCENE_STATE.get("objects", []))
        refresh_scene_warnings(CURRENT_SCENE_STATE.get("objects", []))
        BASELINE_OVERLAPS.clear(); BASELINE_OVERLAPS.update(overlapping_pairs(CURRENT_SCENE_STATE.get("objects", [])))
        WARNED_OVERLAPS.clear()
        print(f"[Mock Engine] {MOCK_SCENE_PATH} yüklendi ({len(CURRENT_SCENE_STATE.get('objects', []))} nesne).")
    else:
        print(f"[Mock Engine] UYARI: {MOCK_SCENE_PATH} bulunamadı; Unity bağlanana kadar sahne boş.")


# ---------------------------------------------------------
# ETİKETLER
# ---------------------------------------------------------
TR_NAMES = {
    "cube": "küp", "cube_2": "küp", "sphere": "küre", "cylinder": "silindir",
    "round_table": "yuvarlak masa", "white_table": "beyaz masa",
    "chair_1": "sandalye", "chair_2": "sandalye",
    "door_yellow": "sarı kapı", "door_brown": "kahverengi kapı",
    "electric_truck": "elektrikli kamyonet",
}


def _format_obj_label(name: str, obj_info: dict) -> str:
    info = obj_info.get(name, {})
    color = info.get("color", "").strip()
    display_name = info.get("name") or name
    base = TR_NAMES.get(name, display_name)
    if color and color not in base:
        return f"{color} {base} (`{display_name}`)"
    return f"{base} (`{display_name}`)"


# ---------------------------------------------------------
# GEMINI
# ---------------------------------------------------------
def ask_gemini(user_prompt: str) -> dict:
    """Komutu Gemini Function Calling + Semantik Çözücü ile işler ve diyalog belleğini günceller."""
    global CHAT_HISTORY
    if client is None:
        return {
            "type": "api_error",
            "message": "GEMINI_API_KEY ortam değişkeni tanımlı değil. Anahtarı tanımlayıp uygulamayı yeniden başlatın.",
            "error_detail": "missing api key",
            "_attempts": 0,
        }

    scene_objects = CURRENT_SCENE_STATE.get("objects", [])
    memory = MEMORY.as_dict()
    result = generate_validated_response(
        client=client,
        model_name=GEMINI_MODEL,
        user_prompt=user_prompt,
        system_instruction=build_system_instruction(scene_objects, memory),
        chat_history=CHAT_HISTORY,
        scene_objects=scene_objects,
        memory=memory,
        max_retries=2,
    )

    if result.get("type") in ("action", "ask_user", "reject_command", "info"):
        CHAT_HISTORY.extend(history_turns(user_prompt, result))
        CHAT_HISTORY = CHAT_HISTORY[-8:]
    return result


# ---------------------------------------------------------
# WEBSOCKET SUNUCUSU (UNITY)
# ---------------------------------------------------------
async def ws_handler(websocket):
    global ACTIVE_WEBSOCKET, CURRENT_SCENE_STATE, LAST_UNITY_RESULT, LAST_ACK
    ACTIVE_WEBSOCKET = websocket
    first_state_received = False
    print(f"[WebSocket] Unity istemcisi bağlandı: {websocket.remote_address}")

    try:
        async for message in websocket:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                print(f"[WebSocket] Unity mesajı: {message}")
                continue

            mtype = data.get("type") if isinstance(data, dict) else None
            if mtype == "scene_state":
                CURRENT_SCENE_STATE = data
                if not first_state_received:
                    MEMORY.reset(data.get("objects", []))  # yeni Play oturumu: başlangıç konumları + boş geçmiş
                    refresh_scene_warnings(data.get("objects", []))
                    BASELINE_OVERLAPS.clear(); BASELINE_OVERLAPS.update(overlapping_pairs(data.get("objects", [])))
                    WARNED_OVERLAPS.clear()
                    first_state_received = True
                    try:  # Gerçek sahneden mock_scene.json üretmek için anlık görüntü
                        with open(LIVE_SNAPSHOT_PATH, "w", encoding="utf-8") as f:
                            json.dump(data, f, ensure_ascii=False, indent=2)
                    except OSError:
                        pass
                print(f"[WebSocket] Canlı sahne durumu güncellendi: {len(data.get('objects', []))} nesne.")
                SCENE_SYNC.set()
            elif mtype == "action_ack":
                LAST_ACK = data
                ACK_EVENT.set()
            elif mtype == "action_result":
                LAST_UNITY_RESULT = data
                print(f"[WebSocket] Unity eylem sonucu: {data}")
            else:
                print(f"[WebSocket] Unity geri bildirimi: {message}")
    except websockets.exceptions.ConnectionClosed:
        print("[WebSocket] Unity bağlantısı kesildi.")
    finally:
        if ACTIVE_WEBSOCKET is websocket:
            ACTIVE_WEBSOCKET = None


def start_ws_server_in_thread():
    """WebSocket sunucusunu Gradio'yu bloklamadan ayrı bir thread'de çalıştırır."""
    global WS_LOOP
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    WS_LOOP = loop

    async def run_server():
        print(f"[WebSocket] Sunucu başlatılıyor: ws://{HOST}:{PORT}")
        async with ws_serve(ws_handler, HOST, PORT):
            await asyncio.Future()

    loop.run_until_complete(run_server())


def send_actions_to_unity(actions: list) -> tuple[bool, str]:
    if not is_unity_connected():
        return False, "Unity bağlı değil."
    # Unity'ye yalnızca yürütme alanları gider; 'group' aynı gruptaki adımların eşzamanlı oynatılması içindir
    clean = [{"action": a["action"], "target": a["target"], "pos": a["pos"], "group": int(a.get("group", 0) or 0)}
             for a in actions]
    payload = json.dumps({"type": "action", "actions": clean}, ensure_ascii=False)
    try:
        future = asyncio.run_coroutine_threadsafe(ACTIVE_WEBSOCKET.send(payload), WS_LOOP)
        future.result(timeout=3.0)
        return True, "✅ Komut Unity sahnesine iletildi."
    except Exception as e:  # noqa: BLE001
        return False, f"⚠️ Unity'ye gönderim hatası: {e}"


# ---------------------------------------------------------
# EYLEM UYGULAMA
# ---------------------------------------------------------
def dispatch_actions(actions: list, source_label: str, tool_calls: list[str] | None = None, force_mock: bool = False) -> str:
    """
    Eylemleri Unity'ye (veya mock sahneye) uygular. Konum geçmişi YALNIZCA başarılı uygulamadan sonra güncellenir.
    Unity modunda hareketin bitip yeni sahne durumunun gelmesi beklenir; böylece sonraki komut güncel konumları görür.
    """
    global LAST_UNITY_RESULT, LAST_ACK
    scene_objs = CURRENT_SCENE_STATE.get("objects", [])
    snapshot = MEMORY.snapshot(actions, scene_objs)  # hareketten ÖNCEKİ konumlar
    undo_targets = {str(a["target"]).lower() for a in actions if a.get("undo")}

    sync_note = ""
    if is_unity_connected() and not force_mock:
        SCENE_SYNC.clear()
        ACK_EVENT.clear()
        LAST_UNITY_RESULT = None
        LAST_ACK = None
        ok, status_text = send_actions_to_unity(actions)
        if not ok:
            return f"❌ **Eylem Uygulanamadı ({source_label}):** {status_text}"

        # Unity hareketi animasyonla uyguladığı için bekleme süresi, Unity'nin bildirdiği tahmine göre ayarlanır
        t_start = time.time()
        estimate = UNITY_DEFAULT_ESTIMATE
        if ACK_EVENT.wait(timeout=UNITY_ACK_TIMEOUT) and LAST_ACK:
            estimate = float(LAST_ACK.get("estimated_seconds", UNITY_DEFAULT_ESTIMATE))
        synced = SCENE_SYNC.wait(timeout=estimate * 2.0 + 10.0)
        if not synced:
            # Hareket tahminden uzun sürmüş olabilir (ör. Unity arka planda yavaş çalışıyor). Hareket sonu bildirimi
            # (action_result) gelene kadar biraz daha bekle, sonra güncel sahneyi kendimiz isteyelim.
            deadline = time.time() + 20.0
            while LAST_UNITY_RESULT is None and time.time() < deadline:
                time.sleep(0.1)
            if LAST_UNITY_RESULT is not None:
                synced = SCENE_SYNC.is_set() or refresh_scene_from_unity()
        print(f"[Sync] tahmini={estimate:.1f}s, geçen={time.time() - t_start:.1f}s, senkron={'evet' if synced else 'HAYIR'}")
        res = LAST_UNITY_RESULT
        if res is not None and not res.get("ok", True):
            return (
                f"❌ **Unity eylemi tam uygulayamadı ({source_label}):** {res.get('message', 'bilinmeyen hata')} "
                f"({res.get('executed', 0)}/{res.get('total', len(actions))} adım)."
            )
        if not synced:
            sync_note = ("\n⚠️ *Unity'den güncel sahne durumu zamanında gelmedi; hareket sürüyor olabilir. "
                         "Sonraki komutta sahne yeniden istenecek.*")
    else:
        apply_actions_to_scene(scene_objs, actions)
        status_text = "✅ Onay verildi: Komut `mock_scene` simülasyonu üzerinde işlendi."

    MEMORY.commit(snapshot, undo_targets)

    lines = []
    for act in actions:
        lbl = f" *({act['step_label']})*" if act.get("step_label") else ""
        lines.append(f"• **{act.get('target')}** nesnesi `{act.get('pos')}` vektörü kadar hareket ettirildi.{lbl}")

    tool_badge = f"\n🛠️ **Çağrılan Araç(lar):** `{', '.join(tool_calls)}`" if tool_calls else ""
    return f"**[Eylem Onaylandı]** ({source_label})" + tool_badge + "\n" + "\n".join(lines) + f"\n\n*{status_text}*{sync_note}"


# ---------------------------------------------------------
# ORTAK KOMUT İŞLEME HATTI
# ---------------------------------------------------------
YES_DEFAULT = "✅ Evet, devam et"
NO_DEFAULT = "❌ Hayır, iptal et"


def execute_agent_pipeline(normalized_command: str, raw_source_label: str) -> tuple[str, bool, str, str]:
    """Dönüş: (sohbet_mesajı, onay_bekleniyor_mu, evet_etiketi, hayır_etiketi)"""
    refresh_scene_from_unity()   # elle yapılan Unity değişiklikleri planlamadan önce Python'a yansısın
    note = overlap_note()        # elle iç içe geçirilen nesneler için tek seferlik uyarı
    msg, pending, yes_lbl, no_lbl = _execute_agent_pipeline(normalized_command, raw_source_label)
    return (note + "\n\n" + msg if note else msg), pending, yes_lbl, no_lbl


def _execute_agent_pipeline(normalized_command: str, raw_source_label: str) -> tuple[str, bool, str, str]:
    global PENDING_DECISION
    parsed = ask_gemini(normalized_command)
    res_type = parsed.get("type")
    tool_calls = parsed.get("tool_calls_summary", [])

    if res_type == "api_error":
        return f"🔌 **Bağlantı / API Hatası:** {parsed.get('message', API_ERROR_MESSAGE)}", False, YES_DEFAULT, NO_DEFAULT

    if res_type == "fallback":
        return f"🛡️ **Güvenlik Kalkanı (Fallback):** {parsed.get('message', FALLBACK_MESSAGE)}", False, YES_DEFAULT, NO_DEFAULT

    if res_type == "ask_user":
        return f"🤔 **Netleştirme Sorusu:** {parsed.get('question', 'Lütfen hangi nesneyi kastettiğinizi netleştirin.')}", False, YES_DEFAULT, NO_DEFAULT

    if res_type == "info":
        return f"ℹ️ **Durum:** {parsed.get('message', '')}", False, YES_DEFAULT, NO_DEFAULT

    if res_type == "reject_command":
        return f"🚫 **Komut Reddedildi:** {parsed.get('reason', 'Bu komut mevcut sahne koşullarında uygulanamaz.')}", False, YES_DEFAULT, NO_DEFAULT

    if res_type != "action":
        return f"🛡️ **Güvenlik Kalkanı (Fallback):** {FALLBACK_MESSAGE}", False, YES_DEFAULT, NO_DEFAULT

    actions = parsed.get("actions", [])
    skipped = parsed.get("skipped") or []

    # KISMİ UYGULAMA: bazı komutlar uygulanamıyor, diğerleri uygulanabilir -> kullanıcıdan onay iste
    if skipped:
        PENDING_DECISION = {
            "kind": "partial",
            "all_actions": actions,
            "safe_actions": actions,
            "tool_calls": tool_calls,
            "source_label": raw_source_label,
        }
        preview = [
            f"• **{a.get('target')}** → `{a.get('pos')}`" + (f" *({a['step_label']})*" if a.get("step_label") else "")
            for a in actions
        ]
        msg = (
            "⚠️ **Komutun bir kısmı uygulanamıyor:**\n"
            + "\n".join(f"- {x}" for x in skipped)
            + "\n\n**Uygulanabilir kısım:**\n"
            + "\n".join(preview)
            + "\n\n**Mümkün olanla devam edelim mi?**\n"
            "*(Seçim yapılana kadar yeni komut girişi kilitlenmiştir.)*"
        )
        return msg, True, "✅ Mümkün olanla devam et", "❌ İptal et"

    return process_actions(actions, tool_calls, raw_source_label)


def process_actions(actions: list, tool_calls: list, source_label: str) -> tuple[str, bool, str, str]:
    """
    Eylem planını çarpışma + alternatif rota açısından işler ve uygular (veya onay ister).
    Dönüş: (mesaj, onay_bekleniyor_mu, evet_etiketi, hayır_etiketi)
    """
    global PENDING_DECISION
    scene_objs = CURRENT_SCENE_STATE.get("objects", [])

    # 1. ÇARPIŞMA KONTROLÜ + ALTERNATİF ROTA (dolanma / üstten aşırma)
    plan = plan_safe_actions(
        actions, scene_objs, MEMORY.initial,
        bounds=WORKSPACE_BOUNDS, floor_y=FLOOR_Y, max_step=MAX_SINGLE_STEP_OFFSET,
    )
    actions = plan["actions"]
    col = plan["report"]
    note_text = ("\n".join(plan["notes"]) + "\n\n") if plan["notes"] else ""

    if col["has_collision"]:
        obj_info = col["obj_info"]
        safe_actions = col["safe_actions"]
        conflict_lines = [
            f"• {_format_obj_label(src, obj_info)} ile {_format_obj_label(dst, obj_info)} `{pos}` noktasında çarpışıyor."
            for src, dst, pos in col["collisions"]
        ]
        failed_lines = ""
        if plan["failed"]:
            failed_lines = (
                "\n🧭 *Alternatif rota (dolanma / üstten aşırma) denendi ancak güvenli yol bulunamadı: "
                + ", ".join(f"`{t}`" for t in plan["failed"])
                + " (hedef konum dolu veya her yön kapalı olabilir).*"
            )

        if not safe_actions:
            msg = (
                note_text
                + "🚨 **Çarpışma Riski: İşlem Güvenlik Nedeniyle Engellendi!**\n"
                + "\n".join(conflict_lines)
                + failed_lines
                + "\n\n*Güvenli bir alternatif hareket bulunamadığı için hiçbir nesne oynatılmadı.*"
            )
            return msg, False, YES_DEFAULT, NO_DEFAULT

        safe_target_names = list(dict.fromkeys(str(a.get("target", "")) for a in safe_actions))
        safe_labels = ", ".join(_format_obj_label(t.lower(), obj_info) for t in safe_target_names)
        PENDING_DECISION = {
            "kind": "collision",
            "all_actions": actions,
            "safe_actions": safe_actions,
            "tool_calls": tool_calls,
            "source_label": source_label,
            "unity_at_plan": is_unity_connected(),
        }
        warn = (
            note_text
            + "🚨 **Çarpışma Riski Tespit Edildi!**\n"
            + "\n".join(conflict_lines)
            + failed_lines
            + f"\n\n**Yalnızca {safe_labels} nesnesini hareket ettirelim mi, yoksa işlemi iptal mi edelim?**\n"
            "*(Seçim yapılana kadar yeni komut girişi kilitlenmiştir.)*"
        )
        return warn, True, f"✅ Yalnızca güvenli olanı uygula ({', '.join(safe_target_names)})", "❌ İşlemi iptal et"

    # 2. ÇARPIŞMA YOK + UNITY BAĞLI -> DOĞRUDAN UYGULA
    if is_unity_connected():
        return note_text + dispatch_actions(actions, source_label, tool_calls=tool_calls), False, YES_DEFAULT, NO_DEFAULT

    # 3. ÇARPIŞMA YOK + UNITY BAĞLI DEĞİL -> MOCK ONAYI
    PENDING_DECISION = {
        "kind": "mock",
        "all_actions": actions,
        "safe_actions": actions,
        "tool_calls": tool_calls,
        "source_label": source_label,
    }
    preview = [
        f"• **{a.get('target')}** → `{a.get('pos')}`" + (f" *({a['step_label']})*" if a.get("step_label") else "")
        for a in actions
    ]
    tool_badge = f"\n🛠️ **Çağrılan Araç(lar):** `{', '.join(tool_calls)}`" if tool_calls else ""
    prompt = (
        note_text + "⚠️ **Unity Bağlı Değil!**" + tool_badge
        + "\nUnity editöründe Play modu aktif görünmüyor. Aşağıdaki eylem planı hazırlandı:\n"
        + "\n".join(preview)
        + "\n\n**Unity aktif değil, `mock_scene` üzerinden işleme devam edilsin mi?**\n"
        "*(Seçim yapılana kadar yeni komut girişi kilitlenmiştir.)*"
    )
    return prompt, True, YES_DEFAULT, NO_DEFAULT


# ---------------------------------------------------------
# UI YARDIMCILARI
# Çıktı sırası (UI_OUTPUTS ile birebir): chatbot, text_input, audio_input, confirm_row, yes_btn, no_btn,
#                                         send_audio_btn, send_text_btn
# Not: Bir bileşen outputs listesinde yalnızca BİR kez geçmelidir; bu yüzden değer ve kilit durumu tek update'te.
# ---------------------------------------------------------
def _ui(history, lock: bool, yes: str = YES_DEFAULT, no: str = NO_DEFAULT, clear_text: bool = True, clear_audio: bool = False):
    text_update = gr.update(value="", interactive=not lock) if clear_text else gr.update(interactive=not lock)
    audio_update = gr.update(value=None, interactive=not lock) if clear_audio else gr.update(interactive=not lock)
    return (
        history,
        text_update,
        audio_update,
        gr.update(visible=lock),
        gr.update(value=yes),
        gr.update(value=no),
        gr.update(interactive=not lock),
        gr.update(interactive=not lock),
    )


# ---------------------------------------------------------
# GRADIO OLAY İŞLEYİCİLERİ
# ---------------------------------------------------------
def handle_text_submit(user_text: str, history: list):
    with PIPELINE_LOCK:
        if PENDING_DECISION is not None:
            return _ui(history, True, clear_text=False)
        if not user_text or not user_text.strip():
            return _ui(history, False, clear_text=True)

        normalized = normalize_turkish_text(user_text)
        if not normalized:
            history.append({"role": "user", "content": user_text})
            history.append({"role": "assistant", "content": "⚠️ Geçerli bir komut algılanamadı."})
            return _ui(history, False)

        reply, needs_confirm, yes_lbl, no_lbl = execute_agent_pipeline(normalized, "Yazılı Girdi")
        history.append({"role": "user", "content": f"⌨️ {user_text}\n*(Normalize: `{normalized}`)*"})
        history.append({"role": "assistant", "content": reply})
        return _ui(history, needs_confirm, yes_lbl, no_lbl)


def handle_audio_submit(audio_path: str, history: list):
    with PIPELINE_LOCK:
        if PENDING_DECISION is not None:
            return _ui(history, True, clear_text=False)
        if not audio_path:
            history.append({"role": "assistant", "content": "⚠️ Ses kaydı bulunamadı. Mikrofona konuşup tekrar gönderin."})
            return _ui(history, False, clear_text=False, clear_audio=True)

        success, result_text = transcribe_audio(audio_path)
        if not success:
            history.append({"role": "assistant", "content": f"🎙️ **Ses Modülü Bilgisi:** {result_text}"})
            return _ui(history, False, clear_text=False, clear_audio=True)

        reply, needs_confirm, yes_lbl, no_lbl = execute_agent_pipeline(result_text, "Sesli Girdi")
        raw = (stt_adapter.LAST_RAW_TRANSCRIPT or "").strip()
        raw_note = f"\n*(Whisper ham çıktısı: `{raw}`)*" if raw and stt_adapter.turkish_lower(raw).strip(' .,!?') != result_text.lower() else ""
        history.append({"role": "user", "content": f"🎙️ *(Sesli Komut - Whisper)*: **`{result_text}`**{raw_note}"})
        history.append({"role": "assistant", "content": reply})
        return _ui(history, needs_confirm, yes_lbl, no_lbl, clear_text=False, clear_audio=True)


def handle_decision_confirm(history: list):
    """Onay butonu: çarpışma-güvenli filtre veya mock onayı."""
    global PENDING_DECISION
    with PIPELINE_LOCK:
        if PENDING_DECISION is None:
            return _ui(history, False, clear_text=False)

        pending, PENDING_DECISION = PENDING_DECISION, None
        kind, source_label = pending["kind"], pending["source_label"]
        tool_calls = pending.get("tool_calls", [])

        def say(text, lock=False, yes=YES_DEFAULT, no=NO_DEFAULT):
            history.append({"role": "assistant", "content": text})
            return _ui(history, lock, yes, no, clear_text=False)

        if kind == "collision":
            chosen = pending["safe_actions"]
            if not chosen:
                return say("🚨 **İşlem Engellendi:** Uygulanabilecek güvenli bir eylem bulunamadı.")
            if pending["unity_at_plan"] != is_unity_connected():
                return say("⚠️ Unity bağlantı durumu bu arada değişti. Komutu tekrar verin.")
            if check_action_collisions(chosen, CURRENT_SCENE_STATE.get("objects", []), MEMORY.initial)["has_collision"]:
                return say("🚨 Sahne değişmiş, plan artık güvenli değil. Komutu tekrar verin.")

            if not is_unity_connected():
                PENDING_DECISION = {
                    "kind": "mock", "all_actions": chosen, "safe_actions": chosen,
                    "tool_calls": tool_calls, "source_label": source_label,
                }
                preview = [f"• **{a.get('target')}** → `{a.get('pos')}`" for a in chosen]
                return say(
                    "⚠️ **Unity Bağlı Değil!**\nSeçilen güvenli eylem planı hazır:\n" + "\n".join(preview)
                    + "\n\n**`mock_scene` üzerinde uygulansın mı?**",
                    lock=True,
                )
            return say(dispatch_actions(chosen, source_label, tool_calls=tool_calls))

        if kind == "partial":
            msg, needs_confirm, yes_lbl, no_lbl = process_actions(pending["all_actions"], tool_calls, source_label)
            return say(msg, lock=needs_confirm, yes=yes_lbl, no=no_lbl)

        # kind == "mock"
        if is_unity_connected():
            return say("⚠️ Unity bu arada bağlandı. Plan mock sahnesine göre hazırlanmıştı; komutu tekrar verin.")
        return say(dispatch_actions(pending["all_actions"], f"{source_label} - Mock", tool_calls=tool_calls, force_mock=True))


def handle_decision_cancel(history: list):
    """İptal: bekleyen eylemi atar, diyalog belleğindeki hayalet bağlamı temizler, kilidi açar."""
    global PENDING_DECISION, CHAT_HISTORY
    with PIPELINE_LOCK:
        pending, PENDING_DECISION = PENDING_DECISION, None

        if len(CHAT_HISTORY) >= 2:
            CHAT_HISTORY = CHAT_HISTORY[:-2]
        CHAT_HISTORY.append({
            "role": "user",
            "text": "Sistem Notu: Önceki eylem kullanıcı tarafından iptal edildi; yeni komutta nesne belirtilmezse mutlaka sor.",
        })
        CHAT_HISTORY.append({"role": "model", "text": "Anlaşıldı, iptal edilen eylemi yok sayıyorum."})

        reason = (
            "Çarpışma riski nedeniyle işlem iptal edildi; hiçbir nesne hareket ettirilmedi."
            if pending and pending.get("kind") == "collision"
            else "`mock_scene` üzerinde değişiklik yapılmadı." if pending and pending.get("kind") == "mock"
            else "Hiçbir nesne hareket ettirilmedi."
        )
        history.append({"role": "assistant", "content": f"🛑 **İşlem İptal Edildi:** {reason}"})
        return _ui(history, False, clear_text=False)


def reset_dialogue_memory():
    """Sohbet geçmişini ve bekleyen onayı sıfırlar. (Konum belleği — başlangıç/önceki — korunur.)"""
    global CHAT_HISTORY, PENDING_DECISION
    with PIPELINE_LOCK:
        CHAT_HISTORY = []
        PENDING_DECISION = None
        return _ui([], False, clear_text=True, clear_audio=True)


# ---------------------------------------------------------
# GRADIO ARAYÜZ
# ---------------------------------------------------------
def _make_chatbot():
    try:  # Gradio 4/5: 'messages' biçimi açıkça istenmeli; Gradio 6'da parametre kaldırıldı
        return gr.Chatbot(label="Ajan Etkileşim Ekranı", height=400, type="messages")
    except TypeError:
        return gr.Chatbot(label="Ajan Etkileşim Ekranı", height=400)


def create_ui():
    with gr.Blocks(title="3D LLM Ajanı - Function Calling & Kontrol Paneli") as demo:
        status_banner = gr.Markdown(value=get_status_markdown())
        status_timer = gr.Timer(value=2.0)
        status_timer.tick(fn=get_status_markdown, inputs=[], outputs=[status_banner])

        chatbot = _make_chatbot()

        with gr.Row(visible=False) as confirm_row:
            confirm_yes_btn = gr.Button(YES_DEFAULT, variant="primary")
            confirm_no_btn = gr.Button(NO_DEFAULT, variant="stop")

        with gr.Row():
            with gr.Column(scale=1):
                audio_input = gr.Audio(sources=["microphone"], type="filepath", label="🎙️ Sesli Komut Kaydet")
                send_audio_btn = gr.Button("🎤 Sesi Çözümle ve Gönder", variant="primary")
            with gr.Column(scale=2):
                text_input = gr.Textbox(
                    label="⌨️ Yazılı Komut (Yedek / Doğrudan Girdi)",
                    placeholder="Örn: Kırmızı küpü beyaz masanın üstüne koy veya aracı kahverengi kapıya ilerlet...",
                    lines=2,
                )
                with gr.Row():
                    send_text_btn = gr.Button("📤 Yazılı Gönder", variant="secondary")
                    clear_btn = gr.Button("🗑️ Sohbeti Temizle")

        ui_outputs = [chatbot, text_input, audio_input, confirm_row, confirm_yes_btn, confirm_no_btn, send_audio_btn, send_text_btn]

        send_text_btn.click(handle_text_submit, [text_input, chatbot], ui_outputs)
        text_input.submit(handle_text_submit, [text_input, chatbot], ui_outputs)
        send_audio_btn.click(handle_audio_submit, [audio_input, chatbot], ui_outputs)
        confirm_yes_btn.click(handle_decision_confirm, [chatbot], ui_outputs)
        confirm_no_btn.click(handle_decision_cancel, [chatbot], ui_outputs)
        clear_btn.click(reset_dialogue_memory, [], ui_outputs)

    return demo


if __name__ == "__main__":
    load_mock_scene()
    threading.Thread(target=start_ws_server_in_thread, daemon=True).start()
    create_ui().launch(server_name="127.0.0.1", server_port=7860, inbrowser=True)
