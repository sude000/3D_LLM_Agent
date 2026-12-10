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

import copy
import json
import math
import os
import time
from types import SimpleNamespace
from typing import Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from scene_engine import FLOOR_EPS, apply_actions_to_scene, copy_scene, get_obj_geom, overlapping_objects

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
FIT_TOL = 0.05            # place_on: nesne tabanı yüzeyden en fazla bu kadar taşabilir
LIFT_CLEARANCE = 0.6       # place_on sırasında yüzey üstünden güvenli kaldırma payı
APPROACH_CLEARANCE = 0.5   # move_to / move_next_to hedef nesneye yaklaşma güvenlik payı
SURFACE_MARGIN = 0.05      # yüzeyde nesneler arası boşluk
FLOOR_Y = float(os.environ.get("FLOOR_Y", "0.0"))   # zemin yüksekliği (Unity zemininiz y=0 değilse FLOOR_Y ortam değişkeniyle ayarlayın)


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
        "name": "swap_positions",
        "description": (
            "İki hareketli nesnenin yerini birbiriyle değiştirir ('X ile Y'nin yerini değiştir', 'yer değiştir'). "
            "Yörüngeyi (kaldır-geçir-indir) Python hesaplar."
        ),
        "parameters": _obj(
            {
                "object_a": {"type": "STRING", "description": "Birinci nesnenin tam adı."},
                "object_b": {"type": "STRING", "description": "İkinci nesnenin tam adı."},
            },
            ["object_a", "object_b"],
        ),
    },
    {
        "name": "place_under",
        "description": (
            "Bir nesneyi (target) başka bir nesnenin (reference) ALTINA yerleştirir ('altına koy', 'altına yerleştir'). "
            "Yalnızca referans nesnenin altında yeterli boşluk varsa mümkündür; aksi halde Python gerekçeyle reddeder."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Taşınacak nesnenin tam adı."},
                "reference": {"type": "STRING", "description": "Altına konulacak referans nesnenin tam adı."},
            },
            ["target", "reference"],
        ),
    },
    {
        "name": "place_between",
        "description": (
            "Bir nesneyi (target) iki referansın TAM ORTASINA yerleştirir ('X ile Y'nin ortasına / arasına koy'). "
            "Referans olarak nesne adı verilir; bir nesnenin BAŞLANGIÇ konumu için 'ad:initial' yazılır "
            "(ör. 'kürenin dönüş yolunun ortası' -> reference_a='sphere', reference_b='sphere:initial')."
        ),
        "parameters": _obj(
            {
                "target": {"type": "STRING", "description": "Taşınacak nesnenin tam adı."},
                "reference_a": {"type": "STRING", "description": "Birinci referans: nesne adı veya 'ad:initial'."},
                "reference_b": {"type": "STRING", "description": "İkinci referans: nesne adı veya 'ad:initial'."},
            },
            ["target", "reference_a", "reference_b"],
        ),
    },
    {
        "name": "get_status",
        "description": (
            "Sahne durumu soruları ('tüm nesneler başlangıç konumunda mı?', 'küp nerede?'). Cevabı Python gerçek "
            "konumlardan üretir; durumu kendin tahmin etme."
        ),
        "parameters": _obj(
            {
                "topic": {"type": "STRING", "enum": ["initial", "positions", "on_top"],
                          "description": "initial=başlangıç konumunda mı, positions=konumları listele, "
                                         "on_top=target nesnesinin/masanın ÜSTÜNDE ne var (target zorunlu)."},
                "target": {"type": "STRING", "description": "Tek bir nesne sorulduysa adı (on_top için üstü sorulan nesne/masa)."},
            },
            ["topic"],
        ),
    },
    {
        "name": "ask_clarification",
        "description": (
            "Komut belirsizse (aynı türden birden fazla nesne varken hangisi belirtilmemişse, hiç nesne "
            "belirtilmemişse, miktar/hedef eksikse) kullanıcıya kısa bir Türkçe netleştirme sorusu sorar."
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
    locked: bool = Field(default=False, description="True ise koreografisi sabittir; alternatif rota planlayıcı değiştirmez")
    # Not: Pydantic varsayılan olarak tanımsız alanları SESSİZCE atar; planlayıcının okuduğu her bayrak burada tanımlı olmalı.
    no_lift: bool = Field(default=False, description="True ise alternatif rota planlayıcı bu nesneyi havaya kaldırmaz (yalnızca dolanma)")
    group: int = Field(default=0, ge=0, description="0 değilse: aynı gruptaki ardışık adımlar Unity'de EŞZAMANLI uygulanır (taşıyıcı + üstündekiler)")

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
    type: Literal["action", "ask_user", "reject_command", "info"]
    actions: Optional[list[ActionItem]] = None
    question: Optional[str] = None
    reason: Optional[str] = None
    tool_calls_summary: Optional[list[str]] = None
    skipped: Optional[list[str]] = None   # kısmi uygulamada atlanan komutların gerekçeleri
    message: Optional[str] = None         # type='info' için Python'un ürettiği durum bilgisi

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
        elif self.type == "info":
            if not self.message or not self.message.strip():
                raise ValueError("type='info' olduğunda 'message' alanı dolu olmalıdır.")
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


def _lock(steps: list[dict]) -> list[dict]:
    for st in steps:
        st["locked"] = True
    return steps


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


def _support_y(x: float, z: float, ceiling: float, exclude: set[str], scene_map: dict[str, dict]) -> float:
    """(x, z) noktasının altındaki destek yüzeyi: üst yüzeyi 'ceiling'i aşmayan ve ayak izi noktayı kapsayan en yüksek nesne; yoksa zemin."""
    best = FLOOR_Y
    for o in scene_map.values():
        if o["name"] in exclude:
            continue
        oc, osz = get_obj_geom(o)
        top = oc[1] + osz[1] / 2.0
        if top <= ceiling and abs(x - oc[0]) < osz[0] / 2.0 and abs(z - oc[2]) < osz[2] / 2.0:
            best = max(best, top)
    return best


def _ref_geom(scene_map: dict[str, dict], memory: dict, spec) -> Optional[tuple[str, list[float], list[float]]]:
    """'ad' -> nesnenin şimdiki kutusu; 'ad:initial' -> aynı nesnenin BAŞLANGIÇ konumundaki kutusu."""
    raw = str(spec or "").strip()
    want_initial = raw.lower().endswith(":initial")
    obj = _find_obj(scene_map, raw[: -len(":initial")] if want_initial else raw)
    if obj is None:
        return None
    c, sz = get_obj_geom(obj)
    if want_initial:
        init = (memory.get("initial") or {}).get(obj["name"].lower())
        if init is None:
            return None
        cur = [float(v) for v in obj.get("position", [0.0, 0.0, 0.0])]
        c = [c[i] + float(init[i]) - cur[i] for i in range(3)]
        return f"{obj['name']} (başlangıç konumu)", c, sz
    return obj["name"], c, sz


def _order_restores(function_calls: list, scene_map: dict[str, dict], memory: dict) -> list:
    """
    Birden çok restore_position(initial) çağrısını bağımlılığa göre sıralar: bir nesnenin başlangıç noktası
    başka bir (henüz dönmemiş) nesne tarafından işgal ediliyorsa, işgal eden önce gider. Döngü varsa özgün sıra korunur.
    """
    idx = [i for i, c in enumerate(function_calls)
           if getattr(c, "name", "") == "restore_position"
           and _norm((getattr(c, "args", {}) or {}).get("mode", "initial")) != "previous"]
    if len(idx) < 2:
        return function_calls
    boxes = {}
    for i in idx:
        obj = _find_obj(scene_map, (function_calls[i].args or {}).get("target"))
        init = (memory.get("initial") or {}).get(obj["name"].lower()) if obj else None
        if obj is None or init is None:
            return function_calls
        c, sz = get_obj_geom(obj)
        cur = [float(v) for v in obj.get("position", [0, 0, 0])]
        boxes[i] = (c, [c[k] + float(init[k]) - cur[k] for k in range(3)], sz)

    def overlaps(a, sa, b, sb):
        return all(abs(a[k] - b[k]) < (sa[k] + sb[k]) / 2.0 - 0.02 for k in range(3))

    before = {j: set() for j in idx}    # j'den önce gitmesi gerekenler
    for i in idx:
        for j in idx:
            if i == j:
                continue
            if overlaps(boxes[i][0], boxes[i][2], boxes[j][1], boxes[j][2]):
                before[j].add(i)        # i, j'nin hedefini işgal ediyor -> i önce
            ci, si, cj, sj = boxes[i][0], boxes[i][2], boxes[j][0], boxes[j][2]
            if (abs((cj[1] - sj[1] / 2.0) - (ci[1] + si[1] / 2.0)) <= RIDER_CONTACT_TOL
                    and abs(cj[0] - ci[0]) < si[0] / 2.0 and abs(cj[2] - ci[2]) < si[2] / 2.0):
                before[i].add(j)        # j, i'nin üstünde duruyor -> üstteki önce (yük taşıyıcıyla sürüklenmesin)
    done, order = set(), []          # order: çağrı indeksi veya ("swap", i, j) kaydı
    while len(done) < len(idx):
        ready = [j for j in idx if j not in done and before[j] <= done]
        if not ready:
            # Döngü. En yaygın olanı ikili döngüdür: iki nesne birbirinin başlangıç yerinde duruyor (ör. daha önce
            # yer değiştirilmişler). Hiçbiri ötekinden önce gidemez; bu yüzden ikisi yer değiştirme olarak çözülür.
            remaining = [j for j in idx if j not in done]
            pair = next(((i, j) for i in remaining for j in remaining
                         if i < j and i in before[j] and j in before[i]), None)
            if pair is not None:
                a = _find_obj(scene_map, (function_calls[pair[0]].args or {}).get("target"))
                b = _find_obj(scene_map, (function_calls[pair[1]].args or {}).get("target"))
                if a is not None and b is not None:
                    st, _, _ = _resolve_single_call(
                        "swap_positions", {"object_a": a["name"], "object_b": b["name"]},
                        copy.deepcopy(scene_map), memory,
                    )
                    if st == "action":
                        done.update(pair)
                        order.append(("swap", pair[0], pair[1]))
                        continue
            ready = remaining[:1]    # çözülemeyen döngü: özgün sıra (planlayıcı çarpışmayı bildirir)
        done.add(ready[0])
        order.append(ready[0])

    seq: list = []
    for item in order:
        if isinstance(item, tuple):
            _, i, j = item
            ta = function_calls[i].args.get("target")
            tb = function_calls[j].args.get("target")
            # Önce yer değiştir, ardından (kalan küçük sapmayı gidermek için) ikisini de başlangıca döndür
            seq += [SimpleNamespace(name="swap_positions", args={"object_a": ta, "object_b": tb}),
                    function_calls[i], function_calls[j]]
        else:
            seq.append(function_calls[item])
    out = list(function_calls)
    if len(seq) == len(idx):
        for slot, call_ in zip(idx, seq):
            out[slot] = call_
        return out
    # Çağrı sayısı arttı: tüm geri dönüş çağrıları ilk geri dönüş çağrısının yerine sırayla yerleştirilir
    idx_set = set(idx)
    result: list = []
    for k, call_ in enumerate(function_calls):
        if k == idx[0]:
            result.extend(seq)
        elif k not in idx_set:
            result.append(call_)
    return result


RIDER_CONTACT_TOL = 0.03   # üstteki nesnenin tabanı ile taşıyıcının üst yüzeyi arasındaki temas payı


def _riders_of(carrier_key: str, scene_map: dict[str, dict], exclude: set[str]) -> list[str]:
    """
    Taşıyıcının üstünde duran (tabanı üst yüzeye temas eden ve ağırlık merkezi taşıyıcının ayak izi içinde
    kalan) hareketli nesneleri, üst üste yığınlar dahil (özyinelemeli), alttan üste sırayla döndürür.
    """
    out: list[str] = []
    frontier = [carrier_key]
    seen = set(exclude) | {carrier_key}
    while frontier:
        base_key = frontier.pop(0)
        bc, bs = get_obj_geom(scene_map[base_key])
        b_top = bc[1] + bs[1] / 2.0
        for k, o in scene_map.items():
            if k in seen or not o.get("movable", True) or o.get("kind") == "vehicle":
                continue
            oc, osz = get_obj_geom(o)
            if (
                abs((oc[1] - osz[1] / 2.0) - b_top) <= RIDER_CONTACT_TOL
                and abs(oc[0] - bc[0]) < bs[0] / 2.0
                and abs(oc[2] - bc[2]) < bs[2] / 2.0
            ):
                seen.add(k)
                out.append(k)
                frontier.append(k)
    return out


def _attach_riders(steps: list[dict], scene_map: dict[str, dict], working_scene: list[dict], next_group) -> list[dict]:
    """
    Her adımı, taşıyıcının üstündeki nesnelerle birlikte katı bir grup olarak genişletir ve çalışma sahnesine uygular.
    Sıra (sıralı simülasyonda iç içe geçme olmasın diye): yükselirken üstten alta, diğer durumlarda alttan üste.
    Planlayıcı grubu tek birim (birleşik kutu) olarak rotalar; yığını bölerek yalnızca birini yeniden rotalayamaz.
    Unity, aynı 'group' değerli ardışık adımları eşzamanlı oynatır; böylece yığın tek parça hareket eder.
    """
    out: list[dict] = []
    for st in steps:
        carrier = str(st["target"]).lower()
        riders = _riders_of(carrier, scene_map, exclude=set())
        if not riders:
            out.append(st)
            apply_actions_to_scene(working_scene, [st])
            continue
        gid = next_group()
        members = [carrier] + riders
        if st["pos"][1] > 1e-6:
            members.reverse()
        group_steps = []
        for k in members:
            item = dict(st, target=scene_map[k]["name"], group=gid)
            if k != carrier:
                item.pop("undo", None)   # taşınan nesne için bu hareket yeni bir konum kaydıdır
                item["step_label"] = f"{st['target']} üstünde taşınıyor"
            group_steps.append(item)
        out += group_steps
        apply_actions_to_scene(working_scene, group_steps)
    return out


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
        c_geo, s_geo = get_obj_geom(obj)
        bottom = c_geo[1] - s_geo[1] / 2.0
        if dy < 0 and bottom + dy < min(FLOOR_Y, bottom) - FLOOR_EPS:
            max_drop = max(bottom - FLOOR_Y, 0.0)
            if bottom < FLOOR_Y - 0.05:
                why = (f"'{name}' zaten zeminin altında gömülü (tabanı y={round(bottom, 2)}, zemin y={FLOOR_Y}); "
                       f"sahnede Y konumunu yükseltin.")
            elif max_drop < 0.005:
                why = f"'{name}' zaten zeminde (taban y={round(bottom, 2)}); daha aşağı indirilemez."
            else:
                why = (f"'{name}' zeminin altına indirilemez (tabanı şu an y={round(bottom, 2)}, zemin y={FLOOR_Y}); "
                       f"en fazla {round(max_drop, 2)} birim indirilebilir.")
            return "reject_command", [], why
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
        if s_name.lower() in _riders_of(t_name.lower(), scene_map, exclude=set()):
            return "reject_command", [], f"'{s_name}' zaten '{t_name}' nesnesinin üstünde duruyor; '{t_name}' kendi üstündekinin üstüne konulamaz."

        t_center, t_size = get_obj_geom(t_obj)
        s_center, s_size = get_obj_geom(s_obj)

        t_min_y = t_center[1] - t_size[1] / 2.0
        t_max_y = t_center[1] + t_size[1] / 2.0
        s_max_y = s_center[1] + s_size[1] / 2.0

        # Nesne yüzeyden büyükse (ör. 1×1 küp, 0.7×0.8 sandalye oturağına) üstüne oturamaz; devrilirdi.
        if t_size[0] > s_size[0] + FIT_TOL or t_size[2] > s_size[2] + FIT_TOL:
            return "reject_command", [], (
                f"'{t_name}' (taban {round(t_size[0], 2)}×{round(t_size[2], 2)} birim) '{s_name}' yüzeyinden "
                f"({round(s_size[0], 2)}×{round(s_size[2], 2)} birim) büyük olduğu için üstüne sığmaz."
            )

        spot = _find_free_spot_on_surface(t_obj, s_obj, s_max_y, scene_map)
        if spot is None:
            return "reject_command", [], f"'{s_name}' üzerinde '{t_name}' için boş yer kalmadı."

        dx = round(spot[0] - t_center[0], 3)
        dz = round(spot[1] - t_center[2], 3)
        final_dy = round(s_max_y - t_min_y, 3)

        # Zaten yüzeyin üstünde duruyorsa (taban teması ~2 cm içinde ve merkez yüzeyin ayak izi içinde) tekrar
        # kaldırıp indirmenin anlamı yok; Unity yerleşiminde ~1 mm sapma olması normaldir.
        on_footprint = (abs(t_center[0] - s_center[0]) < s_size[0] / 2.0
                        and abs(t_center[2] - s_center[2]) < s_size[2] / 2.0)
        if abs(final_dy) < 0.02 and (on_footprint or (abs(dx) < 1e-2 and abs(dz) < 1e-2)):
            return "noop", [], f"'{t_name}' zaten '{s_name}' nesnesinin üstünde bulunuyor."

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
            return "noop", [], f"'{t_name}' zaten '{l_name}' ile aynı yatay konumda."

        ux, uz = vx / dist_xz, vz / dist_xz
        # Yön boyunca iki kutunun yarı-genişlik izdüşümleri + güvenlik payı (AABB'ler için temastan hep önce durur)
        proj_t = abs(ux) * (t_size[0] / 2.0) + abs(uz) * (t_size[2] / 2.0)
        proj_l = abs(ux) * (l_size[0] / 2.0) + abs(uz) * (l_size[2] / 2.0)
        travel = dist_xz - (proj_t + proj_l + stop_dist)
        if travel <= 0.05:
            return "noop", [], f"'{t_name}' zaten '{l_name}' önüne güvenli mesafede yaklaşmış durumda."

        # İdeal durma noktası başka bir nesne tarafından doluysa (ör. yolda duran küp), landmark'ın önünde boş bir
        # nokta ara: önce yanlara, sonra biraz geriye kaydır. (Hedef dolu olursa rota planlayıcı hiç rota arayamaz.)
        scene_list = list(scene_map.values())
        stop_x, stop_z = t_center[0] + ux * travel, t_center[2] + uz * travel
        px, pz = -uz, ux   # yaklaşma yönüne dik
        best = None
        for back in (0.0, 0.5, 1.0, 1.5, 2.0, 3.0):
            for lat in (0.0, 0.5, -0.5, 1.0, -1.0, 1.5, -1.5, 2.0, -2.0, 3.0, -3.0, 4.0, -4.0):
                cx, cz = stop_x - ux * back + px * lat, stop_z - uz * back + pz * lat
                if overlapping_objects([cx, t_center[1], cz], t_size, scene_list, exclude={t_name}):
                    continue
                cost = back * back + lat * lat
                if best is None or cost < best[0]:
                    best = (cost, cx, cz, back, lat)
            if best is not None and best[3] == back:
                break
        if best is None:
            return "reject_command", [], f"'{l_name}' önünde '{t_name}' için boş yer bulunamadı."
        _, cx, cz, back, lat = best
        label = f"{l_name} önüne ilerle" + (" (yol dolu: yana/geriye kaydırıldı)" if back or lat else "")
        return "action", _move(t_name, [round(cx - t_center[0], 3), 0.0, round(cz - t_center[2], 3)], label), ""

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
        t_bottom = t_center[1] - t_size[1] / 2.0
        r_bottom = r_center[1] - r_size[1] / 2.0
        scene_list = list(scene_map.values())

        def spot(side_name: str, extra: float):
            g = gap + extra
            if side_name == "right":
                return r_center[0] + (r_size[0] + t_size[0]) / 2.0 + g, r_center[2]
            if side_name == "left":
                return r_center[0] - (r_size[0] + t_size[0]) / 2.0 - g, r_center[2]
            if side_name == "front":
                return r_center[0], r_center[2] + (r_size[2] + t_size[2]) / 2.0 + g
            return r_center[0], r_center[2] - (r_size[2] + t_size[2]) / 2.0 - g

        def place_at(side_name: str):
            """Yan için, çakışmayan en yakın noktayı (gerekirse boşluğu 0.1'lik adımlarla artırarak) bulur.
            Hedef, varış noktasının altındaki destek yüzeyine (masa/zemin) oturur; böylece masa kenarına
            yarı gömülü ya da havada asılı yerleşim üretilmez."""
            for k in range(0, 31):
                x, z = spot(side_name, 0.1 * k)
                support = _support_y(x, z, r_bottom + 0.05, {t_name, r_name}, scene_map)
                dy_ = 0.0 if t_obj.get("kind") == "vehicle" else support - t_bottom
                center = [x, t_center[1] + dy_, z]
                if not overlapping_objects(center, t_size, scene_list, exclude={t_name}):
                    return x, z, dy_, 0.1 * k
            return None

        if side in ("right", "left", "front", "back"):
            sides = [side]
        else:
            sides = sorted(("right", "left", "front", "back"),
                           key=lambda sd: math.hypot(spot(sd, 0)[0] - t_center[0], spot(sd, 0)[1] - t_center[2]))
        found = None
        for sd in sides:
            found = place_at(sd)
            if found:
                break
        if not found:
            return "reject_command", [], f"'{r_name}' çevresinde '{t_name}' için boş yer bulunamadı."
        dest_x, dest_z, dy, extra = found

        dx = round(dest_x - t_center[0], 3)
        dz = round(dest_z - t_center[2], 3)
        dy = round(dy, 3)
        if abs(dy) < 0.02:
            dy = 0.0

        label = f"{r_name} yanına" + (f" (engel nedeniyle {round(extra, 1)} birim uzağa)" if extra > 1e-6 else "")
        steps = _two_phase(t_name, dx, dy, dz, label)
        if not steps:
            return "noop", [], f"'{t_name}' zaten '{r_name}' nesnesinin yanında."
        return "action", steps, ""

    # ---------------- place_between ----------------
    if fn_name == "place_between":
        t_obj = _find_obj(scene_map, args.get("target"))
        if t_obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        ga, gb = _ref_geom(scene_map, memory, args.get("reference_a")), _ref_geom(scene_map, memory, args.get("reference_b"))
        if ga is None:
            return "error", [], f"'{args.get('reference_a')}' sahnede bulunmuyor (ya da başlangıç kaydı yok). reject_command çağır."
        if gb is None:
            return "error", [], f"'{args.get('reference_b')}' sahnede bulunmuyor (ya da başlangıç kaydı yok). reject_command çağır."
        tn = t_obj["name"]
        if not t_obj.get("movable", True):
            return "reject_command", [], f"'{tn}' sabit bir nesnedir ve hareket ettirilemez."
        if tn in (ga[0], gb[0]) or tn.lower() in (_norm(args.get("reference_a")), _norm(args.get("reference_b"))):
            return "reject_command", [], f"'{tn}' kendisine göre ortalanamaz."
        if math.dist(ga[1], gb[1]) < 0.05:
            return "reject_command", [], (
                f"{ga[0]} ile {gb[0]} aynı konumda; aralarında bir yol/orta nokta yok "
                f"(nesne zaten başlangıç konumunda olabilir)."
            )
        t_center, t_size = get_obj_geom(t_obj)
        mx, mz = (ga[1][0] + gb[1][0]) / 2.0, (ga[1][2] + gb[1][2]) / 2.0
        ceiling = min(ga[1][1] - ga[2][1] / 2.0, gb[1][1] - gb[2][1] / 2.0) + 0.05
        support = _support_y(mx, mz, ceiling, {tn}, scene_map)
        t_bottom = t_center[1] - t_size[1] / 2.0
        dy = 0.0 if t_obj.get("kind") == "vehicle" else round(support - t_bottom, 3)
        if abs(dy) < 0.02:
            dy = 0.0
        final = [mx, t_center[1] + dy, mz]
        blockers = overlapping_objects(final, t_size, scene_map.values(), exclude={tn})
        if blockers:
            return "reject_command", [], (
                f"{ga[0]} ile {gb[0]} arasındaki orta nokta '{blockers[0]}' tarafından dolu / yer yetersiz; "
                f"'{tn}' oraya yerleştirilemez."
            )
        dx, dz = round(mx - t_center[0], 3), round(mz - t_center[2], 3)
        steps = _two_phase(tn, dx, dy, dz, f"{ga[0]} ile {gb[0]} arasına")
        if not steps:
            return "noop", [], f"'{tn}' zaten bu iki nesnenin tam ortasında."
        return "action", steps, ""

    # ---------------- get_status ----------------
    if fn_name == "get_status":
        topic = _norm(args.get("topic", "initial"))
        init = memory.get("initial", {})
        one = _find_obj(scene_map, args.get("target")) if args.get("target") else None
        objs = [one] if one else [o for o in scene_map.values() if o.get("movable", True)]
        if topic in ("on_top", "ontop", "on"):
            if one is None:
                return "error", [], "get_status(topic='on_top') için target (üstü sorulan yüzey/nesne) gerekli; belirsizse ask_clarification çağır."
            ok_ = _riders_of(one["name"].lower(), scene_map, exclude=set())
            if not ok_:
                return "info", [], f"'{one['name']}' üzerinde şu an hiçbir hareketli nesne yok."
            names = [scene_map[k]["name"] for k in ok_]
            return "info", [], f"'{one['name']}' üzerinde şu nesneler duruyor: " + ", ".join(names) + "."
        if topic == "positions":
            lines = [f"{o['name']}: {[round(float(v), 2) for v in o.get('position', [])]}" for o in objs]
            return "info", [], "Güncel konumlar -> " + "; ".join(lines)
        away = []
        for o in objs:
            ip = init.get(o["name"].lower())
            cur = [float(v) for v in o.get("position", [0, 0, 0])]
            if ip is not None:
                d = math.dist(cur, ip)
                if d > 0.03:
                    away.append(f"{o['name']} ({round(d, 2)} birim uzakta)")
        if not away:
            return "info", [], "Evet, " + ("bu nesne" if one else "tüm hareketli nesneler") + " başlangıç konumunda."
        return "info", [], "Hayır, başlangıç konumunda olmayanlar: " + ", ".join(away) + "."

    # ---------------- swap_positions ----------------
    if fn_name == "swap_positions":
        a = _find_obj(scene_map, args.get("object_a"))
        b = _find_obj(scene_map, args.get("object_b"))
        if a is None:
            return "error", [], f"'{args.get('object_a')}' sahnede bulunmuyor. reject_command çağır."
        if b is None:
            return "error", [], f"'{args.get('object_b')}' sahnede bulunmuyor. reject_command çağır."
        if a["name"] == b["name"]:
            return "reject_command", [], "Bir nesne kendisiyle yer değiştiremez."
        for o in (a, b):
            if not o.get("movable", True):
                return "reject_command", [], f"'{o['name']}' sabit bir nesnedir; yer değiştirme için hareket ettirilemez."
        ak, bk = a["name"].lower(), b["name"].lower()
        if bk in _riders_of(ak, scene_map, set()) or ak in _riders_of(bk, scene_map, set()):
            return "reject_command", [], f"'{a['name']}' ile '{b['name']}' üst üste duruyor; yer değiştirmek yerine üstteki nesneyi taşıyın."
        if a.get("kind") == "vehicle" and b.get("kind") == "vehicle":
            return "reject_command", [], "İki araç havaya kaldırılamadığı için birbirinin yerine geçemez (yalnızca zeminde ilerleyebilirler)."
        if a.get("kind") == "vehicle":
            a, b = b, a  # havaya kaldırılacak olan araç olmasın
        an, bn = a["name"], b["name"]
        ac, asz = get_obj_geom(a)
        bc, bsz = get_obj_geom(b)
        a_bot, b_bot = ac[1] - asz[1] / 2.0, bc[1] - bsz[1] / 2.0
        dyB = round(a_bot - b_bot, 3)
        if b.get("kind") == "vehicle" and abs(dyB) > 0.02:
            return "reject_command", [], f"'{bn}' bir araçtır; '{an}' farklı bir yükseklikte olduğu için yerine geçemez."
        # A, B'nin üstünden geçecek kadar yükselir; B altından A'nın yerine kayar
        hA = max(bsz[1] + 0.3, max(a_bot, b_bot) + bsz[1] + 0.3 - a_bot)
        # A'nın yatay yolu (A'dan B'ye) üzerindeki diğer nesnelerin üstünden de geçebilmesi için yüksekliği artır
        xmin, xmax = min(ac[0], bc[0]) - asz[0] / 2.0, max(ac[0], bc[0]) + asz[0] / 2.0
        zmin, zmax = min(ac[2], bc[2]) - asz[2] / 2.0, max(ac[2], bc[2]) + asz[2] / 2.0
        for other in scene_map.values():
            if other["name"] in (an, bn):
                continue
            oc, osz = get_obj_geom(other)
            if oc[0] + osz[0] / 2 > xmin and oc[0] - osz[0] / 2 < xmax and oc[2] + osz[2] / 2 > zmin and oc[2] - osz[2] / 2 < zmax:
                hA = max(hA, oc[1] + osz[1] / 2.0 + 0.15 - a_bot)
        hA = round(hA, 3)
        final_dyA = round(b_bot - (a_bot + hA), 3)
        steps = []
        steps += _lock(_move(an, [0.0, hA, 0.0], "yukarı kaldır"))
        # B'nin yolu gerekirse yeniden planlanabilir, ANCAK yalnızca zeminde dolanarak: havaya kaldırılırsa
        # yukarıda bekleyen A ile çarpışabilir.
        for st in _two_phase(bn, ac[0] - bc[0], dyB, ac[2] - bc[2], f"{an} yerine geç"):
            st["no_lift"] = True
            steps.append(st)
        steps += _lock(_move(an, [round(bc[0] - ac[0], 3), 0.0, round(bc[2] - ac[2], 3)], f"{bn} yerine taşı"))
        steps += _lock(_move(an, [0.0, final_dyA, 0.0], "yerine indir"))
        return "action", steps, ""

    # ---------------- place_under ----------------
    if fn_name == "place_under":
        t_obj = _find_obj(scene_map, args.get("target"))
        r_obj = _find_obj(scene_map, args.get("reference"))
        if t_obj is None:
            return "error", [], f"'{args.get('target')}' sahnede bulunmuyor. reject_command çağır."
        if r_obj is None:
            return "error", [], f"'{args.get('reference')}' sahnede bulunmuyor. reject_command çağır."
        tn, rn = t_obj["name"], r_obj["name"]
        if tn == rn:
            return "reject_command", [], "Bir nesne kendisinin altına yerleştirilemez."
        if not t_obj.get("movable", True):
            return "reject_command", [], f"'{tn}' sabit bir nesnedir ve hareket ettirilemez."
        tc, ts = get_obj_geom(t_obj)
        rc, rs = get_obj_geom(r_obj)
        r_bot = rc[1] - rs[1] / 2.0
        gap = r_bot - FLOOR_Y
        if gap < ts[1] + 0.05:
            return "reject_command", [], (
                f"'{rn}' nesnesinin altında '{tn}' için yeterli boşluk yok (alttaki boşluk {round(max(gap, 0.0), 2)} birim, "
                f"'{tn}' yüksekliği {round(ts[1], 2)} birim). Zemine oturan nesnelerin (masa, sandalye, küp...) altı, "
                f"tek bir sınır kutusu (bounds) ile modellendiği için boşluk sayılmaz; 'altına' yerleştirme yalnızca havada duran nesneler için mümkündür."
            )
        t_bot = tc[1] - ts[1] / 2.0
        dy = round(FLOOR_Y - t_bot, 3)
        if t_obj.get("kind") == "vehicle" and abs(dy) > 0.02:
            return "reject_command", [], f"'{tn}' bir araçtır; zeminden ayrılamaz."
        dx, dz = round(rc[0] - tc[0], 3), round(rc[2] - tc[2], 3)
        final = [rc[0], tc[1] + dy, rc[2]]
        blockers = overlapping_objects(final, ts, scene_map.values(), exclude={tn})
        if blockers:
            return "reject_command", [], f"'{rn}' altındaki nokta '{blockers[0]}' tarafından dolu; '{tn}' oraya yerleştirilemez."
        steps = []
        if abs(dy) > 1e-3:
            steps += _move(tn, [0.0, dy, 0.0], "zemine in")
        if abs(dx) > 1e-3 or abs(dz) > 1e-3:
            steps += _move(tn, [dx, 0.0, dz], f"{rn} altına kaydır")
        if not steps:
            return "noop", [], f"'{tn}' zaten '{rn}' nesnesinin altında."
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
            return "noop", [], f"'{name}' zaten {where}."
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
      - Çoklu çağrıda bazıları uygulanamıyorsa (red/belirsiz), uygulanabilir olanlar 'skipped' listesiyle birlikte
        döner; arayüz kullanıcıdan "mümkün olanla devam / iptal" onayı ister. Hiçbiri uygulanamıyorsa red/soru döner.
      - Aynı turdaki ardışık çağrılar, önceki çağrıların sonucunu görür (çalışma kopyası güncellenir).
    """
    if not function_calls:
        return False, None, "Model hiçbir fonksiyon çağrısı (function_call) üretmedi."

    memory = memory or {"initial": {}, "previous": {}}

    original_map = {str(o.get("name", "")).strip().lower(): o for o in scene_objects if str(o.get("name", "")).strip()}
    working_scene = copy_scene({"objects": scene_objects})["objects"]
    scene_map = {str(o.get("name", "")).strip().lower(): o for o in working_scene if str(o.get("name", "")).strip()}

    # Toplu "başlangıca döndür" komutlarında bağımlılığa göre sırala (işgal edilmiş hedefler için)
    function_calls = _order_restores(list(function_calls), scene_map, memory)

    merged_actions: list[dict] = []
    info_messages: list[str] = []
    noop_messages: list[str] = []
    call_summaries: list[str] = []
    ask_messages: list[str] = []
    reject_reasons: list[str] = []
    skipped: list[str] = []
    group_counter = iter(range(1, 1_000_000))

    for call in function_calls:
        fn_name = getattr(call, "name", "") or ""
        fn_args = dict(getattr(call, "args", {}) or {})
        call_summaries.append(f"{fn_name}({json.dumps(fn_args, ensure_ascii=False)})")

        status, resolved, msg = _resolve_single_call(fn_name, fn_args, scene_map, memory)
        if status == "error":
            return False, None, msg
        if status == "reject_command":
            reject_reasons.append(msg)
            skipped.append(f"🚫 {msg}")
        elif status == "ask_user":
            ask_messages.append(msg)
            skipped.append(f"🤔 {msg}")
        elif status == "info":
            info_messages.append(msg)
        elif status == "noop":
            noop_messages.append(msg)   # zaten istenen durumda: toplu komutta kullanıcıdan onay istemeye değmez
        elif status == "action":
            # Üstteki nesneleri taşıyıcıyla birlikte götür; çalışma sahnesi de burada güncellenir
            # (sonraki çağrılar güncel konumu görsün)
            merged_actions.extend(_attach_riders(resolved, scene_map, working_scene, lambda: next(group_counter)))

    if noop_messages and not (merged_actions or reject_reasons or ask_messages or info_messages):
        # Hiçbir iş yapılmadı: tek çağrıda özgün mesaj, çoklu çağrıda tek özet
        reject_reasons.append(noop_messages[0] if len(noop_messages) == 1
                              else "Belirtilen nesnelerin hepsi zaten istenen konumda; yapılacak bir şey yok.")
    if ask_messages and not merged_actions and not info_messages:
        # Soru + red birlikte: reddedilen kısmı da kullanıcıya bildir ama soruyu kaybetme
        q = " ".join(ask_messages)
        if reject_reasons:
            q += " (Not: " + " ".join(reject_reasons) + ")"
        candidate = {"type": "ask_user", "question": q, "tool_calls_summary": call_summaries}
    elif info_messages and not merged_actions and not reject_reasons and not ask_messages:
        candidate = {"type": "info", "message": " ".join(info_messages), "tool_calls_summary": call_summaries}
    elif merged_actions and (reject_reasons or ask_messages):
        # KISMİ UYGULAMA: uygulanabilir eylemler korunur, uygulanamayanlar 'skipped' olarak bildirilir
        candidate = {"type": "action", "actions": merged_actions, "tool_calls_summary": call_summaries, "skipped": skipped}
    elif reject_reasons:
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

BİRİMLER: 1 birim = 1 metre. "santim/cm" -> /100 (5 santim = 0.05), "metre" -> aynen.
SESLİ KOMUT GÜRÜLTÜSÜ: Komutlar Whisper çıktısı olabilir; bozuk sözcükleri en yakın sahne nesnesine göre yorumla
(ör. "kamünat/kameranet" = kamyonet, "köpen" = küpün, "kahve dengi" = kahverengi, "sandalyaya 2" = sandalye 2). Virgülle bölünmüş
cümleleri ("yeşil küre, 4 birim ileri götür") tek komut say.

ÇALIŞMA ALANI SINIRLARI:
- Tek adımda en fazla ±{MAX_SINGLE_STEP_OFFSET} birim hareket. Sahne sınırları: X {WORKSPACE_BOUNDS['x']}, Y {WORKSPACE_BOUNDS['y']}, Z {WORKSPACE_BOUNDS['z']}.

NESNE EŞLEŞTİRME:
- Araç tam adı olarak sahnedeki "name" değerini kullan (ör. "cube", "white_table").
- Renk belirtilmişse sahnedeki "color" alanıyla eşleştir ("kırmızı küp" -> color=kırmızı olan küp). Renk, belirsizliği ortadan kaldırır.
- Eş anlamlılar: küp/kutu/blok -> küp; küre/top -> sphere; silindir -> cylinder; araç/araba/kamyonet/kamyon -> kind=vehicle;
  masa -> table; kapı -> door; sandalye -> chair.

ARAÇ SEÇİM KURALLARI:
1. "X'i Y'nin üstüne koy / yerleştir"                      -> place_on(target, surface)
2. "X'i Y'ye kadar ilerlet / sür / götür", "Y'nin önüne"   -> move_to(target, landmark)
3. "X'i Y'nin yanına / sağına / soluna / önüne / arkasına" -> move_next_to(target, reference, side)
   (sağ=right, sol=left, ön=front, arka=back, yön yoksa nearest)
4. "N birim sağa/sola/ileri/geri/yukarı/aşağı"            -> move_object(target, dx, dy, dz)
   Yönler: sağa +dx, sola -dx, yukarı +dy, aşağı -dy, ileri +dz, geri -dz. Miktar HİÇ belirtilmemişse (ör. "küpü sağa kaydır") 2.0 birim al.
   Araçlar için dy=0 olmalıdır.
   MİKTAR BELİRSİZSE SOR: "biraz, azıcık, birkaç, epey, uzağa, öteye, şöyle" gibi ölçülemeyen niceleyiciler varsa sayı UYDURMA;
   ask_clarification ile kaç birim istendiğini sor. (Hiç niceleyici yoksa 2.0 varsayılanı geçerlidir.)
4b. "X ile Y'nin yerini değiştir / yer değiştir"             -> swap_positions(object_a, object_b)
4c. "X'i Y'nin altına koy / yerleştir"                     -> place_under(target, reference)
    ("üstüne" -> place_on; "altına" -> place_under; ikisini karıştırma.)
4d. "X'i Y ile Z'nin ortasına / arasına koy"                -> place_between(target, reference_a, reference_b)
    "2 küpün arasına" = cube ile cube_2. "Y'nin dönüş yolunun ortası" = Y'nin şimdiki konumu ile başlangıç konumu
    arası -> reference_a="Y", reference_b="Y:initial". ASLA "desteklenmiyor" diye reddetme; bu araç vardır.
4e. "X'i Y'nin N birim ilerisine / gerisine / sağına / soluna koy|götür" -> move_next_to(target, reference, side, gap=N)
    (ilerisine=front, gerisine=back, sağına=right, soluna=left; N nesne yüzeyleri arası boşluktur.)
4f. DURUM SORULARI ("tüm nesneler başlangıç konumunda mı?", "küp nerede?") -> get_status(topic). Cevabı kendin UYDURMA.
    "Hangi nesneler X'in (masanın / kamyonetin) üstünde?" -> get_status(topic="on_top", target="X"). Birden çok
    masa varsa ve hangisi belirsizse önce ask_clarification; cevap gelince on_top çağır. ASLA masanın kendi konumunu
    "üstündeki nesne" diye verme.
4g. "X'i Y'nin İÇİNE koy" (kamyonetin içine, masanın içine, sandalyenin içine): sahnede nesnelerin iç hacmi/kasası
    modellenmez, yalnızca dış sınır kutusu vardır. place_on ÇAĞIRMA; reject_command ile gerekçeyi söyle ve
    ("üstüne koyabilirim" diye) alternatif öner.
5. "başlangıç konumuna / ilk konumuna / ilk yerine döndür"  -> restore_position(target, mode="initial")
   "eski yerine / önceki konumuna / önceki yerine al, geri al" -> restore_position(target, mode="previous")
   ("eski yer" = bir ÖNCEKİ konum; yalnızca "başlangıç / ilk / en baştaki" denirse initial.)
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
   Biri uygulanamasa bile diğerleri için araç çağırmaya devam et; uygulanabilir olanlar yine yürütülür.
   ASLA yalnızca reddetme: "masayı ve sandalyeyi oynat" -> masa için reject_command(sabit) VE sandalye için de bir çağrı yap
   (yön/miktar yoksa ask_clarification). Her parça için ayrı bir araç çağrısı olmalı.
   "Tüm nesneleri başlangıç konumuna getir" gibi komutlarda her nesne için ayrı restore_position çağır.
9. ZEMİN: Nesneler zeminin altına indirilemez (zemin y={FLOOR_Y}). Çarpışma ve rota sorunlarını (dolanma, üstten aşırma) sen çözme; Python çözer.
""".strip()


def history_turns(user_prompt: str, result: dict) -> list[dict]:
    """Bir komut/sonuç çiftini diyalog belleği girdilerine çevirir (app.py ve test_runner.py ortak kullanır)."""
    rtype = result.get("type")
    if rtype == "ask_user":
        model_text = f"Netleştirme sorusu sordum: {result.get('question')}"
    elif rtype == "reject_command":
        model_text = f"Komutu reddettim: {result.get('reason')}"
    elif rtype == "info":
        model_text = f"Durum bilgisi verdim: {result.get('message')}"
    else:
        model_text = "Çağırdığım araçlar: " + "; ".join(result.get("tool_calls_summary", []))
        if result.get("skipped"):
            model_text += " | Atlanan: " + " ".join(result["skipped"])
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


def _accumulate_usage(usage: dict, response) -> None:
    """Gemini usage_metadata alanlarını (varsa) toplar; model_version'ı kaydeder. Ölçüm başarısız olsa bile çağrıyı bozmaz."""
    usage["calls"] += 1
    try:
        um = getattr(response, "usage_metadata", None)
        if um is not None:
            usage["prompt_tokens"] += int(getattr(um, "prompt_token_count", 0) or 0)
            usage["output_tokens"] += int(getattr(um, "candidates_token_count", 0) or 0)
            usage["total_tokens"] += int(getattr(um, "total_token_count", 0) or 0)
        mv = getattr(response, "model_version", None)
        if mv:
            usage["model_version"] = str(mv)
    except Exception:
        pass


def classify_raw_calls(calls: list) -> dict:
    """
    Çözücüsüz (ham LLM) sınıflandırma — yalnızca 'output_guard kapalı' ablasyonu içindir.
    Tüm çağrılar ask_clarification ise ask_user, tümü reject_command ise reject_command, tümü get_status ise info;
    aksi halde (en az bir eylem aracı varsa) action sayılır. Fizibilite denetimi (sınır, sabit nesne, sığma,
    çarpışma) YAPILMAZ.
    """
    names = [getattr(c, "name", "") or "" for c in calls]
    summaries = [f"{getattr(c, 'name', '')}({json.dumps(dict(getattr(c, 'args', {}) or {}), ensure_ascii=False)})" for c in calls]
    if not names:
        return {"type": "fallback", "message": FALLBACK_MESSAGE, "tool_calls_summary": []}
    if all(n == "ask_clarification" for n in names):
        q = " ".join(str(dict(getattr(c, "args", {}) or {}).get("question", "")) for c in calls)
        return {"type": "ask_user", "question": q, "tool_calls_summary": summaries}
    if all(n == "reject_command" for n in names):
        r = " ".join(str(dict(getattr(c, "args", {}) or {}).get("reason", "")) for c in calls)
        return {"type": "reject_command", "reason": r, "tool_calls_summary": summaries}
    if all(n == "get_status" for n in names):
        return {"type": "info", "message": "(ham get_status)", "tool_calls_summary": summaries}
    return {"type": "action", "actions": [], "tool_calls_summary": summaries}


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
    guard: bool = True,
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
    usage: dict = {"prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0, "calls": 0, "model_version": ""}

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
            _accumulate_usage(usage, response)
        except Exception as api_err:  # ağ, kota, anahtar, model adı hatası...
            api_failure_count += 1
            last_error = f"API çağrı hatası: {api_err}"
            print(f"[OutputGuard] Deneme {attempt}/{total_attempts} API hatası: {api_err}")
            if attempt < total_attempts:
                wait = retry_wait_base * attempt
                print(f"[OutputGuard] Kota/bağlantı koruması: {wait} sn bekleniyor...")
                time.sleep(wait)
            continue

        if not guard:
            # ABLASYON: çözücü/doğrulama kapalı. Ham model çağrısı yalnızca sınıflandırılır (retry/onarım yok).
            raw = classify_raw_calls(calls)
            raw["_attempts"] = attempt
            raw["_usage"] = usage
            return raw

        ok, parsed, err_msg = resolve_and_validate_function_calls(calls, scene_objects, memory)
        if ok and parsed is not None:
            if attempt > 1:
                print(f"[OutputGuard] Çıktı {attempt}. denemede otomatik onarıldı (Self-Healing).")
            parsed["_raw_json"] = json.dumps(parsed, ensure_ascii=False)
            parsed["_attempts"] = attempt
            parsed["_usage"] = usage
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
        return {"type": "api_error", "message": API_ERROR_MESSAGE, "error_detail": last_error, "_attempts": total_attempts, "_usage": usage}

    print(f"[OutputGuard Fallback] {total_attempts} denemede de geçerli yanıt alınamadı. Son hata: {last_error}")
    return {"type": "fallback", "message": FALLBACK_MESSAGE, "error_detail": last_error, "_attempts": total_attempts, "_usage": usage}
