"""
scene_engine.py  (v2)
=====================
UI, Gradio, WebSocket ve LLM'den bağımsız, saf sahne mantığı.

İçerik:
  - Nesne geometrisi (bounds_center / size / kind / movable)
  - Swept AABB çarpışma kontrolü (waypoint'ler dahil)
  - BAŞLANGIÇ TOLERANSI: sahne ilk yüklendiğinde zaten iç içe/temas halindeki nesne çiftleri (ör. masaya
    yaslı sandalye) için o başlangıç nüfuzu kadar "yasal" kabul edilir; böylece nesne başlangıç konumuna
    dönerken sahte çarpışma üretilmez.
  - ALTERNATİF ROTA PLANLAYICI: doğrudan yol çarpışıyorsa (1) yatay düzlemde A* ile dolanma,
    (2) havaya kaldırıp üstten aşırma (araçlar hariç) denenir; en kısa geçerli rota seçilir.
  - SpatialMemory: başlangıç konumu + önceki konum (geri al) belleği
"""
from __future__ import annotations

import copy
import heapq
import math
from itertools import combinations
from typing import Optional

# Yüzey temasını çarpışma saymamak için temel tolerans (birim)
SURFACE_CONTACT_EPS = 0.02
INITIAL_OVERLAP_SLACK = 0.05   # başlangıç nüfuzuna eklenen ek pay
PATH_MARGIN = 0.08             # A* ızgarasında engel çevresi güvenlik payı
LIFT_CLEARANCE_OVER = 0.15     # üstten aşırırken engelin üstünde bırakılacak boşluk


# ---------------------------------------------------------
# GEOMETRİ
# ---------------------------------------------------------
def get_obj_geom(obj: dict) -> tuple[list[float], list[float]]:
    """Nesnenin dünya koordinatındaki (bounds_center, size) bilgisini döner."""
    pos = [float(c) for c in obj.get("position", [0.0, 0.0, 0.0])]
    center = [float(c) for c in obj.get("bounds_center", pos)]
    size = [max(float(s), 0.05) for s in obj.get("size", [1.0, 1.0, 1.0])]
    return center, size


def build_obj_info(scene_objects: list[dict]) -> dict[str, dict]:
    """{küçük_harf_ad: {name, pos, center, size, color, kind, movable}}"""
    info = {}
    for o in scene_objects:
        raw = str(o.get("name", ""))
        if not raw:
            continue
        center, size = get_obj_geom(o)
        info[raw.lower()] = {
            "name": raw,
            "pos": [float(c) for c in o.get("position", [0.0, 0.0, 0.0])],
            "center": center,
            "size": size,
            "color": str(o.get("color", "")),
            "kind": str(o.get("kind", "object")),
            "movable": bool(o.get("movable", True)),
        }
    return info


# ---------------------------------------------------------
# SWEPT AABB
# ---------------------------------------------------------
def _overlap_depth(ca, sa, cb, sb, eps: float) -> float:
    """Pozitifse kutular (eps toleransıyla) üç eksende iç içedir; değer = en sığ eksendeki nüfuz derinliği."""
    depth = float("inf")
    for i in range(3):
        limit = (sa[i] + sb[i]) / 2.0 - eps
        depth = min(depth, limit - abs(ca[i] - cb[i]))
    return depth


def swept_aabb(center_a, size_a, off_a, center_b, size_b, off_b, eps: float = SURFACE_CONTACT_EPS) -> Optional[float]:
    """
    [0, 1] hareket aralığında A ve B arasında YENİ bir hacimsel çakışma varsa ilk temas anını, yoksa None döndürür.
    Başlangıçta zaten iç içe olan kutularda hareket sonunda nüfuz artmıyorsa çarpışma sayılmaz.
    """
    start_depth = _overlap_depth(center_a, size_a, center_b, size_b, eps)
    if start_depth > 0.0:
        end_a = [c + o for c, o in zip(center_a, off_a)]
        end_b = [c + o for c, o in zip(center_b, off_b)]
        end_depth = _overlap_depth(end_a, size_a, end_b, size_b, eps)
        return 0.0 if end_depth > start_depth + 1e-6 else None

    t_in, t_out = 0.0, 1.0
    for i in range(3):
        limit = max((size_a[i] + size_b[i]) / 2.0 - eps, 1e-4)
        d = center_a[i] - center_b[i]
        v = off_a[i] - off_b[i]
        if abs(v) < 1e-9:
            if abs(d) >= limit:
                return None
            continue
        t1, t2 = (-limit - d) / v, (limit - d) / v
        t_in = max(t_in, min(t1, t2))
        t_out = min(t_out, max(t1, t2))
        if t_in >= t_out:
            return None
    return t_in


def compute_pair_tolerances(obj_info: dict[str, dict], initial_positions: Optional[dict]) -> dict[frozenset, float]:
    """
    Başlangıç konumlarında zaten iç içe/temas halinde olan çiftler için çift-özel eps üretir.
    Başlangıç merkezi = şimdiki merkez + (başlangıç konumu - şimdiki konum)  (katı öteleme).
    """
    if not initial_positions:
        return {}
    init_c = {}
    for k, v in obj_info.items():
        ip = initial_positions.get(k)
        init_c[k] = list(v["center"]) if ip is None else [v["center"][i] + ip[i] - v["pos"][i] for i in range(3)]

    tol: dict[frozenset, float] = {}
    for a, b in combinations(obj_info.keys(), 2):
        depth = min(
            (obj_info[a]["size"][i] + obj_info[b]["size"][i]) / 2.0 - abs(init_c[a][i] - init_c[b][i])
            for i in range(3)
        )
        if depth > -SURFACE_CONTACT_EPS:  # başlangıçta iç içe veya temas
            tol[frozenset((a, b))] = SURFACE_CONTACT_EPS + max(depth, 0.0) + INITIAL_OVERLAP_SLACK
    return tol


def _pair_eps(tol: Optional[dict], a: str, b: str) -> float:
    if not tol:
        return SURFACE_CONTACT_EPS
    return tol.get(frozenset((a, b)), SURFACE_CONTACT_EPS)


def simulate_trajectory_hits(actions, obj_info, tol: Optional[dict] = None):
    """Her hareket adımını sırayla simüle eder. Dönüş: [(hareket_eden, çarpılan, temas_noktası)]."""
    sim_centers = {name: list(info["center"]) for name, info in obj_info.items()}
    sim_sizes = {name: list(info["size"]) for name, info in obj_info.items()}
    zero = [0.0, 0.0, 0.0]

    hits = []
    for act in actions:
        if act.get("action") != "move":
            continue
        t = str(act.get("target", "")).lower()
        p = act.get("pos", [0.0, 0.0, 0.0])
        if t not in sim_centers or len(p) != 3:
            continue

        off = [float(p[0]), float(p[1]), float(p[2])]
        for other, other_center in sim_centers.items():
            if other == t:
                continue
            when = swept_aabb(sim_centers[t], sim_sizes[t], off, other_center, sim_sizes[other], zero, _pair_eps(tol, t, other))
            if when is not None:
                hits.append((t, other, [round(s + o * when, 2) for s, o in zip(sim_centers[t], off)]))

        sim_centers[t] = [c + o for c, o in zip(sim_centers[t], off)]
    return hits


def check_action_collisions(actions: list[dict], scene_objects: list[dict], initial_positions: Optional[dict] = None) -> dict:
    """
    Tüm eylem adımlarını Swept AABB ile denetler. Aynı nesnenin waypoint'leri atomik birimdir.
    initial_positions verilirse başlangıçtan iç içe olan çiftlere tolerans uygulanır.
    """
    obj_info = build_obj_info(scene_objects)
    tol = compute_pair_tolerances(obj_info, initial_positions)

    collisions, seen_pairs, unsafe_targets = [], set(), set()
    for t, other, pos in simulate_trajectory_hits(actions, obj_info, tol):
        unsafe_targets.add(t)
        pair = tuple(sorted((t, other)))
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            collisions.append((t, other, pos))

    safe_actions = list(actions)
    while True:
        safe_actions = [a for a in actions if str(a.get("target", "")).lower() not in unsafe_targets]
        newly_unsafe = {h[0] for h in simulate_trajectory_hits(safe_actions, obj_info, tol)}
        if not newly_unsafe:
            break
        unsafe_targets |= newly_unsafe

    return {
        "has_collision": len(collisions) > 0,
        "collisions": collisions,
        "safe_actions": safe_actions,
        "unsafe_actions": [a for a in actions if str(a.get("target", "")).lower() in unsafe_targets],
        "unsafe_targets": sorted(unsafe_targets),
        "obj_info": obj_info,
        "tolerances": tol,
    }


# ---------------------------------------------------------
# ALTERNATİF ROTA PLANLAYICI
# ---------------------------------------------------------
def _norm3(v) -> float:
    return math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)


def _within_limits(center, size, bounds, floor_y, init_bottom) -> bool:
    if bounds:
        if not (bounds["x"][0] <= center[0] <= bounds["x"][1] and bounds["z"][0] <= center[2] <= bounds["z"][1]):
            return False
        if center[1] > bounds["y"][1]:
            return False
    if floor_y is not None and center[1] - size[1] / 2.0 < min(floor_y, init_bottom) - 0.03:
        return False
    return True


def _route_valid(t_key, steps, obj_info, tol, bounds, floor_y) -> bool:
    t = obj_info[t_key]
    cur, size = list(t["center"]), t["size"]
    init_bottom = cur[1] - size[1] / 2.0
    acts = []
    for s in steps:
        cur = [cur[i] + s[i] for i in range(3)]
        if not _within_limits(cur, size, bounds, floor_y, init_bottom):
            return False
        acts.append({"action": "move", "target": t_key, "pos": s})
    return not simulate_trajectory_hits(acts, obj_info, tol)


def _astar_xz(t_key, level_y, start, goal, obj_info, tol, bounds, res=0.25):
    """Hedef nesnenin yatay düzlemde (sabit yükseklikte) engelleri dolanarak izleyeceği (x,z) noktaları."""
    t = obj_info[t_key]
    size = t["size"]
    sx, sz = start
    gx, gz = goal
    pad = 6.0
    xmin, xmax = min(sx, gx) - pad, max(sx, gx) + pad
    zmin, zmax = min(sz, gz) - pad, max(sz, gz) + pad
    if bounds:
        xmin, xmax = max(xmin, bounds["x"][0]), min(xmax, bounds["x"][1])
        zmin, zmax = max(zmin, bounds["z"][0]), min(zmax, bounds["z"][1])
    span = max(xmax - xmin, zmax - zmin)
    if span / res > 320:
        res = span / 320.0

    obstacles = []
    for k, o in obj_info.items():
        if k == t_key:
            continue
        eps = _pair_eps(tol, t_key, k)
        if abs(level_y - o["center"][1]) >= (size[1] + o["size"][1]) / 2.0 - eps:
            continue  # bu yükseklikte engel değil
        lx = (size[0] + o["size"][0]) / 2.0 - eps + PATH_MARGIN
        lz = (size[2] + o["size"][2]) / 2.0 - eps + PATH_MARGIN
        obstacles.append((o["center"][0], o["center"][2], lx, lz))

    def blocked(i, j):
        x, z = sx + i * res, sz + j * res
        for ox, oz, lx, lz in obstacles:
            if abs(x - ox) < lx and abs(z - oz) < lz:
                return True
        return False

    imin, imax = math.ceil((xmin - sx) / res), math.floor((xmax - sx) / res)
    jmin, jmax = math.ceil((zmin - sz) / res), math.floor((zmax - sz) / res)
    gi, gj = round((gx - sx) / res), round((gz - sz) / res)
    if not (imin <= gi <= imax and jmin <= gj <= jmax):
        return None

    start_n, goal_n = (0, 0), (gi, gj)
    open_heap = [(0.0, 0.0, start_n)]
    came: dict = {}
    gscore = {start_n: 0.0}
    cache: dict = {}
    nbrs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    expanded = 0

    def is_blocked(n):
        if n == start_n or n == goal_n:
            return False
        if n not in cache:
            cache[n] = blocked(*n)
        return cache[n]

    while open_heap and expanded < 250000:
        _, g, cur = heapq.heappop(open_heap)
        if g > gscore.get(cur, 1e18) + 1e-9:
            continue
        expanded += 1
        if cur == goal_n:
            path = [cur]
            while cur in came:
                cur = came[cur]
                path.append(cur)
            path.reverse()
            pts = [(sx + i * res, sz + j * res) for i, j in path]
            pts[0], pts[-1] = (sx, sz), (gx, gz)
            return pts
        for di, dj in nbrs:
            n = (cur[0] + di, cur[1] + dj)
            if not (imin <= n[0] <= imax and jmin <= n[1] <= jmax) or is_blocked(n):
                continue
            ng = g + (res * (1.4142 if di and dj else 1.0))
            if ng < gscore.get(n, 1e18):
                gscore[n] = ng
                came[n] = cur
                h = math.hypot(goal_n[0] - n[0], goal_n[1] - n[1]) * res
                heapq.heappush(open_heap, (ng + h, ng, n))
    return None


def _smooth_path(t_key, level_y, pts, obj_info, tol):
    """Görüş hattı kontrolüyle gereksiz ara noktaları atar."""
    t = obj_info[t_key]
    size = t["size"]
    zero = [0.0, 0.0, 0.0]

    def visible(p, q):
        off = [q[0] - p[0], 0.0, q[1] - p[1]]
        c = [p[0], level_y, p[1]]
        for k, o in obj_info.items():
            if k == t_key:
                continue
            if swept_aabb(c, size, off, o["center"], o["size"], zero, _pair_eps(tol, t_key, k)) is not None:
                return False
        return True

    out, i, last = [pts[0]], 0, len(pts) - 1
    while i < last:
        j = last
        while j > i + 1 and not visible(pts[i], pts[j]):
            j -= 1
        out.append(pts[j])
        i = j
    return out


def plan_route(t_key, disp, obj_info, tol, bounds=None, floor_y=None, allow_lift=True):
    """
    t_key nesnesini disp=[Dx,Dy,Dz] net ötelemesiyle hedefe götürecek, diğer nesnelere çarpmayan EN KISA rotayı arar.
    Dönüş: (adımlar [[dx,dy,dz],...], etiket) veya None.
    """
    t = obj_info[t_key]
    c0, size = t["center"], t["size"]
    Dx, Dy, Dz = disp
    horizontal = math.hypot(Dx, Dz) > 1e-3
    if not horizontal:
        return None  # saf dikey hareket: dolanılacak yatay yol yok

    candidates: list[tuple[list, str]] = []

    # 1) Yatay düzlemde dolanma (dikey bileşen başta veya sonda)
    for order in ("end", "start"):
        level_y = c0[1] if order == "end" else c0[1] + Dy
        pts = _astar_xz(t_key, level_y, (c0[0], c0[2]), (c0[0] + Dx, c0[2] + Dz), obj_info, tol, bounds)
        if not pts:
            continue
        pts = _smooth_path(t_key, level_y, pts, obj_info, tol)
        horiz = [[pts[i + 1][0] - pts[i][0], 0.0, pts[i + 1][1] - pts[i][1]] for i in range(len(pts) - 1)]
        vert = [[0.0, Dy, 0.0]] if abs(Dy) > 1e-3 else []
        steps = horiz + vert if order == "end" else vert + horiz
        if _route_valid(t_key, steps, obj_info, tol, bounds, floor_y):
            candidates.append((steps, "dolanarak"))

    # 2) Havaya kaldırıp üstten aşırma (araçlar kaldırılamaz)
    if allow_lift and t["kind"] != "vehicle":
        gx, gz = c0[0] + Dx, c0[2] + Dz
        xmin, xmax = min(c0[0], gx) - size[0] / 2.0, max(c0[0], gx) + size[0] / 2.0
        zmin, zmax = min(c0[2], gz) - size[2] / 2.0, max(c0[2], gz) + size[2] / 2.0
        top = None
        for k, o in obj_info.items():
            if k == t_key:
                continue
            oc, os_ = o["center"], o["size"]
            if oc[0] + os_[0] / 2 > xmin and oc[0] - os_[0] / 2 < xmax and oc[2] + os_[2] / 2 > zmin and oc[2] - os_[2] / 2 < zmax:
                otop = oc[1] + os_[1] / 2
                top = otop if top is None else max(top, otop)
        bottom = c0[1] - size[1] / 2.0
        base = max(((top if top is not None else bottom) + LIFT_CLEARANCE_OVER) - bottom, 0.4)
        for h in (base, base + 0.5, base + 1.5, base + 3.0, base + 6.0):
            steps = [[0.0, h, 0.0], [Dx, 0.0, Dz], [0.0, Dy - h, 0.0]]
            steps = [s for s in steps if _norm3(s) > 1e-3]
            if _route_valid(t_key, steps, obj_info, tol, bounds, floor_y):
                candidates.append((steps, "havaya kaldırıp üstten aşırarak"))
                break

    if not candidates:
        return None
    return min(candidates, key=lambda c: sum(_norm3(s) for s in c[0]))


def split_offset(off, max_step: float) -> list[list[float]]:
    """Tek adım sınırını aşan bir ötelemeyi eşit parçalara böler."""
    biggest = max(abs(c) for c in off)
    n = max(1, math.ceil(biggest / max_step))
    return [[round(c / n, 3) for c in off] for _ in range(n)]


def plan_safe_actions(
    actions: list[dict],
    scene_objects: list[dict],
    initial_positions: Optional[dict] = None,
    bounds: Optional[dict] = None,
    floor_y: Optional[float] = None,
    max_step: float = 25.0,
) -> dict:
    """
    Çarpışan hedefler için alternatif rota üretir ve eylem listesini günceller.
    Dönüş: {actions, report (son çarpışma raporu), notes, failed}
    'locked' işaretli (koreografisi sabit) eylemler yeniden planlanmaz.
    """
    report = check_action_collisions(actions, scene_objects, initial_positions)
    if not report["has_collision"]:
        return {"actions": actions, "report": report, "notes": [], "failed": []}

    obj_info, tol = report["obj_info"], report["tolerances"]
    new_actions = list(actions)
    notes: list[str] = []
    failed: list[str] = []

    for t in report["unsafe_targets"]:
        mine = [a for a in actions if str(a.get("target", "")).lower() == t]
        if not mine:
            continue
        if any(a.get("locked") for a in mine) or t not in obj_info:
            failed.append(t)
            continue
        disp = [sum(a["pos"][i] for a in mine) for i in range(3)]
        route = plan_route(t, disp, obj_info, tol, bounds, floor_y, allow_lift=True)
        if route is None:
            failed.append(t)
            continue
        steps, label = route
        name = obj_info[t]["name"]
        routed = []
        for s in steps:
            for part in split_offset(s, max_step):
                routed.append({"action": "move", "target": name, "pos": part, "step_label": f"alternatif rota ({label})"})
        first = next(i for i, a in enumerate(new_actions) if str(a.get("target", "")).lower() == t)
        new_actions = [a for a in new_actions if str(a.get("target", "")).lower() != t]
        new_actions[first:first] = routed
        notes.append(f"↪ **{name}**: doğrudan yol engelli; alternatif rota bulundu ({label}).")

    report2 = check_action_collisions(new_actions, scene_objects, initial_positions)
    still = set(report2["unsafe_targets"])
    failed = sorted(set(failed) | still)
    return {"actions": new_actions, "report": report2, "notes": notes, "failed": failed}


# ---------------------------------------------------------
# MOCK SAHNE GÜNCELLEME
# ---------------------------------------------------------
def apply_actions_to_scene(scene_objects: list[dict], actions: list[dict]) -> None:
    """Eylemleri (yerinde) nesnelerin position ve bounds_center değerlerine uygular."""
    by_name = {str(o.get("name", "")).lower(): o for o in scene_objects}
    for act in actions:
        if act.get("action") != "move":
            continue
        obj = by_name.get(str(act.get("target", "")).lower())
        pos = act.get("pos", [0.0, 0.0, 0.0])
        if obj is None or len(pos) != 3:
            continue
        cur = obj.get("position", [0.0, 0.0, 0.0])
        obj["position"] = [round(cur[i] + pos[i], 3) for i in range(3)]
        if "bounds_center" in obj:
            cc = obj["bounds_center"]
            obj["bounds_center"] = [round(cc[i] + pos[i], 3) for i in range(3)]


def copy_scene(scene: dict) -> dict:
    return copy.deepcopy(scene)


# ---------------------------------------------------------
# UZAMSAL BELLEK
# ---------------------------------------------------------
class SpatialMemory:
    """initial: ilk konumlar | history: nesne başına önceki konum yığını (geri alma yığından çıkarır)."""

    def __init__(self) -> None:
        self.initial: dict[str, list[float]] = {}
        self.history: dict[str, list[list[float]]] = {}

    def reset(self, scene_objects: list[dict], keep_initial: bool = False) -> None:
        self.history = {}
        if not keep_initial:
            self.initial = {
                str(o.get("name", "")).lower(): [float(c) for c in o.get("position", [0, 0, 0])]
                for o in scene_objects
            }

    def as_dict(self) -> dict:
        return {
            "initial": {k: list(v) for k, v in self.initial.items()},
            "previous": {k: list(stack[-1]) for k, stack in self.history.items() if stack},
        }

    @staticmethod
    def snapshot(actions: list[dict], scene_objects: list[dict]) -> dict[str, list[float]]:
        current = {
            str(o.get("name", "")).lower(): [float(c) for c in o.get("position", [0, 0, 0])]
            for o in scene_objects
        }
        snap: dict[str, list[float]] = {}
        for act in actions:
            if act.get("action") == "move":
                t = str(act.get("target", "")).lower()
                if t in current and t not in snap:
                    snap[t] = current[t]
        return snap

    def commit(self, snap: dict[str, list[float]], undo_targets: set[str] | None = None) -> None:
        undo_targets = undo_targets or set()
        for t, pos in snap.items():
            if t in undo_targets:
                stack = self.history.get(t)
                if stack:
                    stack.pop()
            else:
                self.history.setdefault(t, []).append(pos)