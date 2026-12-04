"""
test_offline.py
===============
API anahtarı / internet GEREKTİRMEYEN deterministik birim testleri.
LLM'in ürettiği function_call'ları taklit ederek semantik çözücüyü, çalışma alanı sınırlarını,
swept-AABB çarpışma motorunu ve uzamsal belleği doğrular.

Çalıştırma:   python test_offline.py
"""
import json
import os
import sys
from types import SimpleNamespace

from output_guard import resolve_and_validate_function_calls
from scene_engine import SpatialMemory, apply_actions_to_scene, check_action_collisions, copy_scene, get_obj_geom

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "mock_scene.json"), "r", encoding="utf-8") as f:
    BASE_SCENE = json.load(f)


def call(name, **args):
    return SimpleNamespace(name=name, args=args)


def fresh():
    scene = copy_scene(BASE_SCENE)
    mem = SpatialMemory()
    mem.reset(scene["objects"])
    return scene, mem


def resolve(scene, mem, *calls):
    return resolve_and_validate_function_calls(list(calls), scene["objects"], mem.as_dict())


def obj(scene, name):
    return next(o for o in scene["objects"] if o["name"] == name)


def bottom_top(scene, name):
    c, s = get_obj_geom(obj(scene, name))
    return c[1] - s[1] / 2.0, c[1] + s[1] / 2.0


# ----------------------------------------------------------------- testler
def test_place_on_table():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    assert ok, err
    assert res["type"] == "action" and len(res["actions"]) == 3, res
    assert not check_action_collisions(res["actions"], scene["objects"])["has_collision"]
    apply_actions_to_scene(scene["objects"], res["actions"])
    cube_bottom, _ = bottom_top(scene, "cube")
    _, table_top = bottom_top(scene, "white_table")
    assert abs(cube_bottom - table_top) < 0.01, (cube_bottom, table_top)


def test_second_cube_on_same_table_gets_free_spot():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    assert ok, err
    apply_actions_to_scene(scene["objects"], res["actions"])
    # ilk küpü masanın bir ucuna kaydır (masa 2.4 birim geniş)
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube", "pos": [0.6, 0.0, 0.0]}])
    ok, res, err = resolve(scene, mem, call("place_on", target="cube_2", surface="white_table"))
    assert ok and res["type"] == "action", (res, err)
    assert not check_action_collisions(res["actions"], scene["objects"])["has_collision"]
    apply_actions_to_scene(scene["objects"], res["actions"])
    c1, _ = get_obj_geom(obj(scene, "cube"))
    c2, _ = get_obj_geom(obj(scene, "cube_2"))
    assert abs(c1[0] - c2[0]) >= 1.0 or abs(c1[2] - c2[2]) >= 1.0, (c1, c2)


def test_small_surface_has_no_room_for_second_object():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="round_table"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube_2", surface="round_table"))
    assert ok and res["type"] == "reject_command" and "boş yer" in res["reason"], res


def test_move_to_yellow_door_hits_white_table():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("move_to", target="electric_truck", landmark="door_yellow"))
    assert ok and res["type"] == "action", err
    rep = check_action_collisions(res["actions"], scene["objects"])
    assert rep["has_collision"] and rep["collisions"][0][1] == "white_table", rep["collisions"]


def test_place_on_noop_rejected():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    assert ok and res["type"] == "reject_command", res


def test_fixed_object_rejected():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="white_table", dx=3, dy=0, dz=0))
    assert ok and res["type"] == "reject_command"


def test_vehicle_cannot_fly_or_be_placed():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="electric_truck", dx=0, dy=2, dz=0))
    assert ok and res["type"] == "reject_command"
    ok, res, _ = resolve(scene, mem, call("place_on", target="electric_truck", surface="white_table"))
    assert ok and res["type"] == "reject_command"


def test_unknown_object_is_error_for_retry():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("move_object", target="helikopter", dx=1, dy=0, dz=0))
    assert not ok and "bulunmuyor" in err


def test_step_limit_rejected():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="sphere", dx=100, dy=0, dz=0))
    assert ok and res["type"] == "reject_command"


def test_workspace_bounds_error():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("move_object", target="sphere", dx=0, dy=40.0 - 0.5, dz=0))
    assert not ok or res["type"] == "reject_command"  # 25 sınırı ya da çalışma alanı sınırı yakalamalı
    ok, res, err = resolve(
        scene, mem,
        call("move_object", target="sphere", dx=0, dy=20, dz=0),
        call("move_object", target="sphere", dx=0, dy=20, dz=0),
    )
    assert not ok and "Çalışma alanı sınırı" in err, (ok, res, err)


def test_move_to_door_is_safe_and_close():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("move_to", target="electric_truck", landmark="door_brown"))
    assert ok and res["type"] == "action", (res, err)
    rep = check_action_collisions(res["actions"], scene["objects"])
    assert not rep["has_collision"], rep["collisions"]
    apply_actions_to_scene(scene["objects"], res["actions"])
    tc, ts = get_obj_geom(obj(scene, "electric_truck"))
    dc, ds = get_obj_geom(obj(scene, "door_brown"))
    gap_x = abs(tc[0] - dc[0]) - (ts[0] + ds[0]) / 2
    gap_z = abs(tc[2] - dc[2]) - (ts[2] + ds[2]) / 2
    assert max(gap_x, gap_z) >= 0.0 and min(gap_x, gap_z) < 1.5, (gap_x, gap_z)


def test_move_next_to_right():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("move_next_to", target="sphere", reference="cube_2", side="right"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    sc, _ = get_obj_geom(obj(scene, "sphere"))
    cc, _ = get_obj_geom(obj(scene, "cube_2"))
    assert sc[0] > cc[0] + 1.0


def test_collision_detected_for_sphere_through_cube():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="sphere", dx=3, dy=0, dz=0))
    assert ok and res["type"] == "action"
    rep = check_action_collisions(res["actions"], scene["objects"])
    assert rep["has_collision"] and rep["collisions"][0][1] == "cube", rep["collisions"]
    assert rep["safe_actions"] == []


def test_no_false_collision_when_moving_away_from_overlap():
    scene, mem = fresh()
    # sandalyeyi masadan uzaklaştırmak, başlangıçta iç içe olsalar bile çarpışma sayılmamalı
    ok, res, _ = resolve(scene, mem, call("move_object", target="chair_2", dx=0, dy=0, dz=-2))
    assert ok and res["type"] == "action"
    rep = check_action_collisions(res["actions"], scene["objects"])
    assert not rep["has_collision"], rep["collisions"]


def test_restore_initial_and_previous():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube_2", dx=0, dy=3, dz=0))
    snap = mem.snapshot(res["actions"], scene["objects"])
    apply_actions_to_scene(scene["objects"], res["actions"])
    mem.commit(snap)
    assert obj(scene, "cube_2")["position"][1] == 3.5

    ok, res, err = resolve(scene, mem, call("restore_position", target="cube_2", mode="previous"))
    assert ok and res["type"] == "action", err
    undo = {a["target"].lower() for a in res["actions"] if a.get("undo")}
    snap = mem.snapshot(res["actions"], scene["objects"])
    apply_actions_to_scene(scene["objects"], res["actions"])
    mem.commit(snap, undo)
    assert abs(obj(scene, "cube_2")["position"][1] - 0.5) < 1e-6
    assert mem.history["cube_2"] == []  # geri alma yığından çıkarır

    ok, res, _ = resolve(scene, mem, call("restore_position", target="cube_2", mode="initial"))
    assert ok and res["type"] == "reject_command"  # zaten başlangıç konumunda
    ok, res, _ = resolve(scene, mem, call("restore_position", target="cube_2", mode="previous"))
    assert ok and res["type"] == "reject_command"  # kayıtlı önceki konum yok


def test_multi_call_atomic_rejection():
    scene, mem = fresh()
    ok, res, _ = resolve(
        scene, mem,
        call("move_object", target="sphere", dx=0, dy=0, dz=2),
        call("move_object", target="white_table", dx=1, dy=0, dz=0),
    )
    assert ok and res["type"] == "reject_command" and "actions" not in res


def test_sequential_calls_see_updated_positions():
    scene, mem = fresh()
    ok, res, err = resolve(
        scene, mem,
        call("place_on", target="cube", surface="white_table"),
        call("restore_position", target="cube", mode="initial"),
    )
    assert ok and res["type"] == "action", err
    sim = copy_scene(scene)
    apply_actions_to_scene(sim["objects"], res["actions"])
    assert obj(sim, "cube")["position"] == obj(scene, "cube")["position"]


def test_clarification_passthrough():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("ask_clarification", question="Hangi küp?"))
    assert ok and res["type"] == "ask_user" and res["question"] == "Hangi küp?"


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    failed = 0
    for t in TESTS:
        try:
            t()
            print(f"✅ {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"❌ {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(TESTS) - failed}/{len(TESTS)} test geçti.")
    sys.exit(1 if failed else 0)