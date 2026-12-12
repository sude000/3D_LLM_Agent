"""
test_offline.py
===============
API anahtarı / internet GEREKTİRMEYEN deterministik birim testleri.
LLM'in ürettiği function_call'ları taklit ederek semantik çözücüyü, çalışma alanı sınırlarını,
swept-AABB çarpışma motorunu ve uzamsal belleği doğrular.

Çalıştırma:   python test_offline.py
"""
import json
import math
import os
import sys
from types import SimpleNamespace

from output_guard import resolve_and_validate_function_calls
from scene_engine import (
    SpatialMemory, apply_actions_to_scene, check_action_collisions, copy_scene, get_obj_geom, plan_safe_actions,
)
from output_guard import WORKSPACE_BOUNDS, FLOOR_Y

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "test_scene.json"), "r", encoding="utf-8") as f:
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


def test_multi_call_all_rejected_is_rejection():
    scene, mem = fresh()
    ok, res, _ = resolve(
        scene, mem,
        call("move_object", target="white_table", dx=1, dy=0, dz=0),
        call("move_object", target="door_brown", dx=1, dy=0, dz=0),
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


# ------------------------------------------------------------ v2 testleri
def test_floor_blocks_downward_move():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="cylinder", dx=0, dy=-2, dz=0))
    assert ok and res["type"] == "reject_command" and "zemin" in res["reason"], res


def test_swap_two_cubes_is_collision_free_and_swaps():
    scene, mem = fresh()
    pa = list(obj(scene, "cube")["position"]); pb = list(obj(scene, "cube_2")["position"])
    ok, res, err = resolve(scene, mem, call("swap_positions", object_a="cube", object_b="cube_2"))
    assert ok and res["type"] == "action", err
    assert not check_action_collisions(res["actions"], scene["objects"], mem.initial)["has_collision"]
    apply_actions_to_scene(scene["objects"], res["actions"])
    assert obj(scene, "cube")["position"] == pb and obj(scene, "cube_2")["position"] == pa


def test_swap_fixed_and_two_vehicles_rejected():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("swap_positions", object_a="cube", object_b="white_table"))
    assert ok and res["type"] == "reject_command"


def test_swap_cube_and_truck_on_ground():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("swap_positions", object_a="electric_truck", object_b="cube"))
    assert ok and res["type"] == "action", (res, err)
    assert all(a["target"] != "electric_truck" or abs(a["pos"][1]) < 1e-6 for a in res["actions"])  # araç havalanmaz


def test_place_under_rejected_for_grounded_reference():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_under", target="sphere", reference="cube_2"))
    assert ok and res["type"] == "reject_command" and "boşluk" in res["reason"], res


def test_place_under_elevated_reference_works():
    scene, mem = fresh()
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube_2", "pos": [0, 3, 0]}])
    ok, res, err = resolve(scene, mem, call("place_under", target="sphere", reference="cube_2"))
    assert ok and res["type"] == "action", (res, err)
    apply_actions_to_scene(scene["objects"], res["actions"])
    sc, ss = get_obj_geom(obj(scene, "sphere"))
    assert abs((sc[1] - ss[1] / 2) - FLOOR_Y) < 0.01


def test_partial_execution_keeps_feasible_actions():
    scene, mem = fresh()
    ok, res, _ = resolve(
        scene, mem,
        call("move_object", target="white_table", dx=3, dy=0, dz=0),
        call("move_object", target="cylinder", dx=0, dy=2, dz=0),
    )
    assert ok and res["type"] == "action" and res.get("skipped"), res
    assert {a["target"] for a in res["actions"]} == {"cylinder"}


def test_reroute_around_or_over_obstacle():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="sphere", dx=4, dy=0, dz=0))
    rep0 = check_action_collisions(res["actions"], scene["objects"], mem.initial)
    assert rep0["has_collision"]
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["notes"] and not plan["failed"] and not plan["report"]["has_collision"], plan["notes"]
    apply_actions_to_scene(scene["objects"], plan["actions"])
    sc, _ = get_obj_geom(obj(scene, "sphere"))
    assert abs(sc[0] - (-1.0)) < 0.01 and abs(sc[2] - 2.0) < 0.01 and abs(sc[1] - 0.5) < 0.01  # net öteleme korunur


def test_vehicle_reroutes_without_lifting():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_to", target="electric_truck", landmark="door_yellow"))
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["notes"] and not plan["failed"], plan
    assert all(abs(a["pos"][1]) < 1e-6 for a in plan["actions"])  # araç yalnızca zeminde


def test_unreachable_goal_reports_failure():
    scene, mem = fresh()
    # küpü doğrudan silindirin içine sokan hedef: hedef dolu, rota bulunamamalı
    acts = [{"action": "move", "target": "cube_2", "pos": [1.0, 0.0, 2.5]}]
    plan = plan_safe_actions(acts, scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["failed"] == ["cube_2"], plan["failed"]


def test_initial_overlap_tolerance_allows_return_to_start():
    scene = copy_scene(BASE_SCENE)
    # sandalye başlangıçta masanın sınır kutusuyla iç içe
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "chair_2", "pos": [-0.9, 0.0, 0.0]}])
    mem = SpatialMemory(); mem.reset(scene["objects"])
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "chair_2", "pos": [0.0, 0.0, 4.0]}])
    ok, res, err = resolve_and_validate_function_calls(
        [call("restore_position", target="chair_2", mode="initial")], scene["objects"], mem.as_dict())
    assert ok and res["type"] == "action", err
    assert check_action_collisions(res["actions"], scene["objects"], mem.initial)["has_collision"] is False
    assert check_action_collisions(res["actions"], scene["objects"])["has_collision"] is True  # toleranssız sahte çarpışma


# ------------------------------------------------------------ v3 testleri
def test_astar_exits_early_when_goal_occupied():
    from scene_engine import _astar_xz, build_obj_info, compute_pair_tolerances
    scene, mem = fresh()
    info = build_obj_info(scene["objects"])
    tol = compute_pair_tolerances(info, mem.initial)
    import time
    t0 = time.perf_counter()
    # küre (-5, 2) -> kırmızı küpün tam merkezi (-2, 2): hedef dolu
    pts = _astar_xz("sphere", 0.5, (-5.0, 2.0), (-2.0, 2.0), info, tol, WORKSPACE_BOUNDS)
    assert pts is None and time.perf_counter() - t0 < 0.01


def test_astar_goal_adjacent_to_obstacle_still_reachable():
    # Hedef bir nesneye PATH_MARGIN'den daha yakın ama temas etmiyor: "dolu" sayılmamalı
    from scene_engine import _astar_xz, build_obj_info
    scene, _ = fresh()
    info = build_obj_info(scene["objects"])
    goal_x = -2.0 - 1.0 - 0.05   # kırmızı küpün soluna 0.05 boşlukla
    pts = _astar_xz("sphere", 0.5, (-5.0, 2.0), (goal_x, 2.0), info, None, WORKSPACE_BOUNDS)
    assert pts is not None and abs(pts[-1][0] - goal_x) < 1e-9


def test_lift_route_goes_straight_to_target_height():
    from scene_engine import build_obj_info, plan_route
    scene, mem = fresh()
    info = build_obj_info(scene["objects"])
    # küreyi küpün üstünden geçirip 5 birim yukarıda bırak: tek kaldırma + yatay, ikinci kaldırma yok
    route = plan_route("sphere", [4.0, 5.0, 0.0], info, None, WORKSPACE_BOUNDS, FLOOR_Y)
    assert route is not None
    steps, _ = route
    ups = [s for s in steps if s[1] > 1e-6]
    assert len(ups) <= 1, steps


def test_swap_b_steps_marked_no_lift_and_survive_validation():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("swap_positions", object_a="cube", object_b="cube_2"))
    assert ok, err
    b_steps = [a for a in res["actions"] if a["target"] == "cube_2"]
    assert b_steps and all(a.get("no_lift") for a in b_steps), b_steps  # Pydantic bayrağı atmamalı


def test_no_lift_actions_are_never_lifted_by_planner():
    scene, mem = fresh()
    # küre küpün içinden geçecek; normalde "üstten aşırma" da bir aday olurdu
    acts = [{"action": "move", "target": "sphere", "pos": [4.0, 0.0, 0.0], "no_lift": True}]
    plan = plan_safe_actions(acts, scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["failed"], plan
    assert all(abs(a["pos"][1]) < 1e-6 for a in plan["actions"]), plan["actions"]
    assert all(a.get("no_lift") for a in plan["actions"])


def test_reroute_preserves_undo_flag():
    scene, mem = fresh()
    acts = [{"action": "move", "target": "sphere", "pos": [4.0, 0.0, 0.0], "undo": True}]
    plan = plan_safe_actions(acts, scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["notes"] and all(a.get("undo") for a in plan["actions"]), plan["actions"]


def test_small_downward_move_below_floor_rejected():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("move_object", target="sphere", dx=0, dy=-0.02, dz=0))
    assert ok and res["type"] == "reject_command" and "zemin" in res["reason"], res


def test_move_next_to_elevated_reference_off_surface_lands_on_floor():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    apply_actions_to_scene(scene["objects"], res["actions"])
    # beyaz masa x:[2.8, 5.2]; küpün (masa merkezinde) solu x≈2.5 -> masanın dışı
    ok, res, err = resolve(scene, mem, call("move_next_to", target="sphere", reference="cube", side="left"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    bottom, _ = bottom_top(scene, "sphere")
    assert abs(bottom - FLOOR_Y) < 0.01, bottom


def test_move_next_to_elevated_reference_on_same_surface():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    apply_actions_to_scene(scene["objects"], res["actions"])
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube", "pos": [-0.6, 0.0, 0.0]}])
    # küp masanın sol yarısında; sağı (x≈4.9) hâlâ masa üstü -> masa yüzeyine oturmalı
    ok, res, err = resolve(scene, mem, call("move_next_to", target="sphere", reference="cube", side="right", gap=0.1))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    bottom, _ = bottom_top(scene, "sphere")
    _, table_top = bottom_top(scene, "white_table")
    assert abs(bottom - table_top) < 0.01, (bottom, table_top)


# ------------------------------------------------------------ v4: taşıma ilişkisi
def _stack_cube_on_cube2():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="cube_2"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    return scene, mem


def _assert_on_top(scene, top, base):
    tc, ts = get_obj_geom(obj(scene, top))
    bc, bs = get_obj_geom(obj(scene, base))
    assert abs((tc[1] - ts[1] / 2) - (bc[1] + bs[1] / 2)) < 0.01, (tc, bc)
    assert abs(tc[0] - bc[0]) < bs[0] / 2 and abs(tc[2] - bc[2]) < bs[2] / 2, (tc, bc)


def test_rider_moves_with_carrier():
    scene, mem = _stack_cube_on_cube2()
    ok, res, err = resolve(scene, mem, call("move_object", target="cube_2", dx=-3, dy=0, dz=0))
    assert ok and res["type"] == "action", err
    acts = res["actions"]
    assert {a["target"] for a in acts} == {"cube", "cube_2"}
    assert len({a["group"] for a in acts}) == 1 and acts[0]["group"] > 0 and not any(a.get("locked") for a in acts)
    plan = plan_safe_actions(acts, scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["report"]["has_collision"], plan["report"]["collisions"]
    apply_actions_to_scene(scene["objects"], plan["actions"])
    _assert_on_top(scene, "cube", "cube_2")


def test_rider_lifted_top_first_without_false_collision():
    scene, mem = _stack_cube_on_cube2()
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube_2", dx=0, dy=1, dz=0))
    assert [a["target"] for a in res["actions"]] == ["cube", "cube_2"]  # yükselirken üstteki önce
    assert not check_action_collisions(res["actions"], scene["objects"], mem.initial)["has_collision"]


def test_rider_rides_on_vehicle():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="electric_truck"))
    assert ok and res["type"] == "action", err
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    apply_actions_to_scene(scene["objects"], plan["actions"])
    ok, res, err = resolve(scene, mem, call("move_to", target="electric_truck", landmark="door_brown"))
    assert ok and res["type"] == "action", err
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["report"]["has_collision"], plan["report"]["collisions"]
    apply_actions_to_scene(scene["objects"], plan["actions"])
    _assert_on_top(scene, "cube", "electric_truck")


def test_unsafe_rider_makes_whole_stack_unsafe():
    scene, mem = _stack_cube_on_cube2()
    # bir engeli yalnızca ÜSTTEKİ küpün yüksekliğine koy: taban geçer, üstteki çarpar
    scene["objects"].append({"name": "beam", "kind": "object", "movable": False, "color": "gri",
                             "position": [-1.5, 1.5, 0.5], "bounds_center": [-1.5, 1.5, 0.5], "size": [0.4, 0.6, 3.0]})
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube_2", dx=-3, dy=0, dz=0))
    rep = check_action_collisions(res["actions"], scene["objects"])
    assert rep["has_collision"] and rep["safe_actions"] == [], rep  # taban tek başına kaçırılmaz


def test_place_carrier_on_its_own_rider_rejected():
    scene, mem = _stack_cube_on_cube2()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube_2", surface="cube"))
    assert ok and res["type"] == "reject_command", res


def test_swap_stacked_pair_rejected():
    scene, mem = _stack_cube_on_cube2()
    ok, res, _ = resolve(scene, mem, call("swap_positions", object_a="cube", object_b="cube_2"))
    assert ok and res["type"] == "reject_command", res


def test_moving_the_rider_alone_does_not_drag_carrier():
    scene, mem = _stack_cube_on_cube2()
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube", dx=0, dy=1, dz=0))
    assert {a["target"] for a in res["actions"]} == {"cube"} and not res["actions"][0].get("group")


# ------------------------------------------------------------ v5: gerçek diyalog loglarından çıkan hatalar
USER_POS = {"cube": (0, 0, 0), "sphere": (3, 0, 0), "cube_2": (0, 0, 3), "cylinder": (-3, 0, 0),
            "round_table": (4.985, -0.002, 6.583), "white_table": (-5.18, 0.027, 8.26), "chair_1": (8.26, 0.0076, 3.62),
            "chair_2": (4.256, 0.0076, 9.24), "door_yellow": (-8.152, 0, 1.585), "door_brown": (2.12, 0, 13.03),
            "electric_truck": (-9.8, 0, 11.42)}


def user_scene():
    """Kullanıcının Unity sahnesi: primitifler Y=0'a konmuş (yarı gömülü), diğerlerinin pivotu tabanda."""
    scene = copy_scene(BASE_SCENE)
    for o in scene["objects"]:
        p = USER_POS[o["name"]]
        off = [0, 0, 0] if o["kind"] == "object" else [o["bounds_center"][i] - o["position"][i] for i in range(3)]
        if o["name"] == "white_table":
            o["size"] = [2.4, 0.94, 1.2]
            off = [0, 0.47, 0]
        o["position"] = list(p)
        o["bounds_center"] = [p[i] + off[i] for i in range(3)]
    mem = SpatialMemory()
    mem.reset(scene["objects"])
    return scene, mem


def _put(scene, name, pos):
    o = obj(scene, name)
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": name, "pos": [pos[i] - o["position"][i] for i in range(3)]}])


def _log_state():
    """Log'daki durum: küp masada, küre küpün üstünde, silindir masa yanında, mavi küp masa kenarına gömülü."""
    scene, mem = user_scene()
    _put(scene, "cube", (-5.18, 1.438, 8.26))
    _put(scene, "sphere", (-5.18, 2.438, 8.26))
    _put(scene, "cylinder", (-5.0, 0, 7.0))
    _put(scene, "cube_2", (-6.68, 0.5, 8.26))
    return scene, mem


def _apply_plan(scene, mem, calls):
    ok, res, err = resolve(scene, mem, *calls)
    assert ok, err
    assert res["type"] == "action", res
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["report"]["has_collision"], (plan["report"]["collisions"], plan["failed"])
    snap = mem.snapshot(plan["actions"], scene["objects"])
    apply_actions_to_scene(scene["objects"], plan["actions"])
    mem.commit(snap, {a["target"].lower() for a in plan["actions"] if a.get("undo")})
    return res, plan


def test_log_restore_all_with_stack_sunken_homes_and_embedded_cube():
    scene, mem = _log_state()
    names = ["cube", "sphere", "cylinder", "cube_2", "chair_1", "chair_2", "electric_truck"]
    res, plan = _apply_plan(scene, mem, [call("restore_position", target=n, mode="initial") for n in names])
    for n in ("cube", "sphere", "cylinder", "cube_2"):
        assert all(abs(a - b) < 0.02 for a, b in zip(obj(scene, n)["position"], mem.initial[n])), n


def test_restore_order_rider_goes_first_and_is_not_dragged():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="cube_2"))
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube_2", dx=3, dy=0, dz=0))
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, err = resolve(scene, mem, call("restore_position", target="cube_2", mode="initial"),
                           call("restore_position", target="cube", mode="initial"))
    assert ok, err
    assert res["actions"][0]["target"] == "cube" and not any(a.get("group") for a in res["actions"]), res["actions"]


def test_restore_order_blocker_on_anothers_home_goes_first():
    scene, mem = fresh()
    _put(scene, "cube_2", (4.0, 0.5, 0.5))        # mavi küp evinden çıktı
    _put(scene, "cube", (0.5, 0.5, 0.5))          # kırmızı küp mavi küpün evine girdi
    ok, res, err = resolve(scene, mem, call("restore_position", target="cube_2", mode="initial"),
                           call("restore_position", target="cube", mode="initial"))
    assert ok, err
    assert res["actions"][0]["target"] == "cube", res["actions"]  # işgalci önce çıkmalı


def test_stack_is_rerouted_as_one_unit():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="cube_2"))
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, err = resolve(scene, mem, call("move_object", target="cube_2", dx=1.0, dy=0, dz=5.0))  # silindirin içinden geçer
    assert ok and res["type"] == "action", err
    assert check_action_collisions(res["actions"], scene["objects"], mem.initial)["has_collision"]
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["notes"] and not plan["failed"] and not plan["report"]["has_collision"], plan
    assert all(a.get("group") for a in plan["actions"])
    before = {n: list(obj(scene, n)["position"]) for n in ("cube", "cube_2")}
    apply_actions_to_scene(scene["objects"], plan["actions"])
    for n in ("cube", "cube_2"):
        moved = [round(obj(scene, n)["position"][i] - before[n][i], 2) for i in range(3)]
        assert moved == [1.0, 0.0, 5.0], (n, moved)
    _assert_on_top(scene, "cube", "cube_2")


def test_route_out_of_embedded_start():
    scene, mem = user_scene()
    _put(scene, "cube_2", (-6.68, 0.5, 8.26))   # masaya 20 cm gömülü
    ok, res, _ = resolve(scene, mem, call("move_object", target="cube_2", dx=7, dy=0, dz=0))
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert plan["notes"] and not plan["failed"] and not plan["report"]["has_collision"], plan


def test_swept_aabb_detects_pass_through_from_overlapping_start():
    from scene_engine import swept_aabb
    one = [1.0, 1.0, 1.0]
    assert swept_aabb([0, 0, 0], one, [5, 0, 0], [0.8, 0, 0], one, [0, 0, 0]) is not None   # ortasından geçiyor
    assert swept_aabb([0, 0, 0], one, [-5, 0, 0], [0.8, 0, 0], one, [0, 0, 0]) is None      # uzaklaşıyor


def test_place_between_midpoint_on_floor():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_between", target="sphere", reference_a="cube", reference_b="cube_2"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    sc, _ = get_obj_geom(obj(scene, "sphere"))
    assert abs(sc[0] - (-2.0 + 0.5) / 2) < 0.01 and abs(sc[2] - (2.0 + 0.5) / 2) < 0.01
    assert abs(bottom_top(scene, "sphere")[0] - FLOOR_Y) < 0.01


def test_place_between_current_and_initial_position():
    scene, mem = fresh()
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "sphere", "pos": [0.0, 0.0, 4.0]}])
    ok, res, err = resolve(scene, mem, call("place_between", target="cylinder", reference_a="sphere", reference_b="sphere:initial"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    cc, _ = get_obj_geom(obj(scene, "cylinder"))
    assert abs(cc[0] - (-5.0)) < 0.01 and abs(cc[2] - 4.0) < 0.01, cc  # küre (-5,2)->(-5,6); başlangıç (-5,2) ve şimdiki (-5,6) arası


def test_place_between_rejects_occupied_midpoint_and_self_reference():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_between", target="sphere", reference_a="cube", reference_b="cube"))
    assert ok and res["type"] == "reject_command", res
    ok, res, _ = resolve(scene, mem, call("place_between", target="cube", reference_a="cube", reference_b="cube_2"))
    assert ok and res["type"] == "reject_command", res


def test_move_next_to_nudges_past_blocker():
    scene, mem = fresh()
    _put(scene, "cylinder", (-3.5, 1.0, 2.0))    # küpün sol yanındaki boşluğu kapat
    ok, res, err = resolve(scene, mem, call("move_next_to", target="cube_2", reference="cube", side="left"))
    assert ok and res["type"] == "action", err
    assert any("engel" in a.get("step_label", "") for a in res["actions"]), res["actions"]
    apply_actions_to_scene(scene["objects"], res["actions"])
    from scene_engine import overlapping_objects
    c, sz = get_obj_geom(obj(scene, "cube_2"))
    assert not overlapping_objects(c, sz, scene["objects"], exclude={"cube_2"})


def test_move_next_to_never_overlaps_table_edge():
    scene, mem = user_scene()
    res, _ = _apply_plan(scene, mem, [call("place_on", target="cube", surface="white_table")])
    _put(scene, "cube_2", (0.0, 0.5, 3.0))
    ok, res, err = resolve(scene, mem, call("move_next_to", target="sphere", reference="cube", side="left"))
    assert ok and res["type"] == "action", err
    apply_actions_to_scene(scene["objects"], res["actions"])
    from scene_engine import overlapping_objects
    c, sz = get_obj_geom(obj(scene, "sphere"))
    assert not overlapping_objects(c, sz, scene["objects"], exclude={"sphere"})


def test_place_under_rejects_occupied_spot():
    scene, mem = fresh()
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube_2", "pos": [0, 3, 0]}])
    _put(scene, "cube", (0.5, 0.5, 0.5))          # küp tam mavi küpün altında
    ok, res, _ = resolve(scene, mem, call("place_under", target="sphere", reference="cube_2"))
    assert ok and res["type"] == "reject_command" and "dolu" in res["reason"], res


def test_get_status_is_computed_not_guessed():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("get_status", topic="initial"))
    assert ok and res["type"] == "info" and res["message"].startswith("Evet"), res
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube", "pos": [1.0, 0.0, 0.0]}])
    ok, res, _ = resolve(scene, mem, call("get_status", topic="initial"))
    assert res["type"] == "info" and res["message"].startswith("Hayır") and "cube" in res["message"], res
    ok, res, _ = resolve(scene, mem, call("get_status", topic="positions", target="cube"))
    assert res["type"] == "info" and "cube" in res["message"]


def test_scene_warnings_detect_half_buried_primitives():
    from scene_engine import scene_warnings
    scene, _ = user_scene()
    w = scene_warnings(scene["objects"], FLOOR_Y)
    assert any("'cube'" in m and "0.5" in m for m in w) and any("'cylinder'" in m for m in w), w
    assert scene_warnings(fresh()[0]["objects"], FLOOR_Y) == []


def test_move_to_finds_free_stop_when_ideal_spot_is_occupied():
    scene, mem = user_scene()
    _put(scene, "cube_2", (-9.4, 0.5, 6.3))   # kamyonetin ideal durma noktasının tam üstünde
    ok, res, err = resolve(scene, mem, call("move_to", target="electric_truck", landmark="door_yellow"))
    assert ok and res["type"] == "action", err
    assert "kaydırıldı" in res["actions"][0]["step_label"], res["actions"]
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["report"]["has_collision"] and not plan["failed"], plan
    assert all(abs(a["pos"][1]) < 1e-6 for a in plan["actions"])   # araç havalanmaz


# ------------------------------------------------------------ v6: ikinci log turu
def test_batch_restore_ignores_already_home_objects():
    scene, mem = fresh()
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube", "pos": [1.0, 0.0, 0.0]}])
    names = ["cube", "sphere", "cylinder", "cube_2", "chair_1"]
    ok, res, err = resolve(scene, mem, *[call("restore_position", target=n, mode="initial") for n in names])
    assert ok and res["type"] == "action" and not res.get("skipped"), res   # "mümkün olanla devam" onayı gerekmez
    assert {a["target"] for a in res["actions"]} == {"cube"}


def test_batch_restore_all_home_is_single_rejection():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, *[call("restore_position", target=n, mode="initial") for n in ("cube", "sphere")])
    assert ok and res["type"] == "reject_command" and "hepsi zaten" in res["reason"], res


def test_real_rejection_still_triggers_partial_even_with_noops():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem,
                         call("move_object", target="white_table", dx=3, dy=0, dz=0),
                         call("restore_position", target="cube", mode="initial"),
                         call("move_object", target="cylinder", dx=0, dy=2, dz=0))
    assert ok and res["type"] == "action" and len(res["skipped"]) == 1, res   # yalnızca gerçek red listelenir


def test_question_plus_rejection_keeps_the_question():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem,
                         call("reject_command", reason="Yuvarlak masa sabit."),
                         call("ask_clarification", question="Sandalyeyi nasıl oynatayım?"))
    assert ok and res["type"] == "ask_user" and "Sandalyeyi" in res["question"] and "Yuvarlak masa" in res["question"], res


def test_place_between_same_position_refs_explained():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_between", target="cylinder", reference_a="sphere", reference_b="sphere:initial"))
    assert res["type"] == "reject_command" and "aynı konumda" in res["reason"], res


def test_planner_failed_list_only_contains_still_unsafe():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("swap_positions", object_a="electric_truck", object_b="cube"))
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, WORKSPACE_BOUNDS, FLOOR_Y)
    assert not plan["report"]["has_collision"] and plan["failed"] == [], plan["failed"]


def test_stt_normalizes_unit_heard_as_suffix():
    from stt_adapter import normalize_turkish_text as n
    assert n("kırmızı küpü 21'in sağa kaydır") == "kırmızı küpü 21 birim sağa kaydır"
    assert n("kırmızı küpü bir önceki konumuna geri al") == "kırmızı küpü bir önceki konumuna geri al"
    assert n("chair_1'i 2 birim geri çek") == "chair_1'i 2 birim geri çek"


# ------------------------------------------------- canlı test turunda bulunan sorunlar (2. tur)
def test_restore_all_resolves_two_object_cycle_after_swap():
    """Kamyonet ile küre yer değiştirmiş; 'hepsini başlangıca döndür' birbirinin yerinde duran ikiliyi çözmeli."""
    from scene_engine import overlapping_pairs  # noqa: F401  (içe aktarma sağlığı)
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("swap_positions", object_a="electric_truck", object_b="sphere"))
    assert ok and res["type"] == "action", (res, err)
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, bounds=WORKSPACE_BOUNDS, floor_y=FLOOR_Y, max_step=25.0)
    assert not plan["report"]["has_collision"]
    snap = mem.snapshot(plan["actions"], scene["objects"])
    apply_actions_to_scene(scene["objects"], plan["actions"])
    mem.commit(snap, set())
    calls = [call("restore_position", target=o["name"], mode="initial") for o in scene["objects"] if o.get("movable", True)]
    ok, res, err = resolve(scene, mem, *calls)
    assert ok and res["type"] == "action", (res, err)
    plan = plan_safe_actions(res["actions"], scene["objects"], mem.initial, bounds=WORKSPACE_BOUNDS, floor_y=FLOOR_Y, max_step=25.0)
    assert not plan["report"]["has_collision"], plan["report"]["collisions"]
    apply_actions_to_scene(scene["objects"], plan["actions"])
    for o in scene["objects"]:
        init = mem.initial.get(o["name"].lower())
        if init is not None:
            assert math.dist([float(v) for v in o["position"]], init) < 0.05, (o["name"], o["position"], init)


def test_get_status_on_top_lists_objects_on_surface():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("get_status", topic="on_top", target="white_table"))
    assert ok and res["type"] == "info" and "hiçbir" in res["message"], res
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="white_table"))
    assert ok, err
    apply_actions_to_scene(scene["objects"], res["actions"])
    ok, res, _ = resolve(scene, mem, call("get_status", topic="on_top", target="white_table"))
    assert res["type"] == "info" and "cube" in res["message"], res
    assert "white_table:" not in res["message"]      # masanın kendi konumunu 'üstündeki nesne' diye vermemeli


def test_place_on_is_noop_when_already_resting_on_surface():
    scene, mem = fresh()
    ok, res, err = resolve(scene, mem, call("place_on", target="cube", surface="round_table"))
    assert ok, err
    apply_actions_to_scene(scene["objects"], res["actions"])
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "cube", "pos": [0, -0.001, 0]}])  # Unity ~1 mm sapması
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="round_table"))
    assert res["type"] == "reject_command" and "zaten" in res["reason"], res    # tek çağrıda 'zaten' mesajı


def test_overlapping_pairs_detects_hand_embedded_object():
    from scene_engine import overlapping_pairs
    scene, _ = fresh()
    assert not overlapping_pairs(scene["objects"])
    rt = obj(scene, "round_table")["position"]
    ch = obj(scene, "chair_2")["position"]
    apply_actions_to_scene(scene["objects"], [{"action": "move", "target": "chair_2",
                                               "pos": [rt[0] - ch[0], 0, rt[2] - ch[2]]}])
    assert frozenset(("chair_2", "round_table")) in overlapping_pairs(scene["objects"])


def test_system_prompt_distinguishes_previous_initial_inside_and_on_top():
    from output_guard import build_system_instruction
    scene, mem = fresh()
    txt = build_system_instruction(scene["objects"], mem.as_dict())
    assert 'eski yerine / önceki konumuna' in txt and 'mode="previous"' in txt
    assert "İÇİNE" in txt and "on_top" in txt


def test_place_on_rejects_object_larger_than_surface():
    scene, mem = fresh()
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="chair_1"))
    assert res["type"] == "reject_command" and "sığmaz" in res["reason"], res
    ok, res, _ = resolve(scene, mem, call("place_on", target="cube", surface="door_yellow"))
    assert res["type"] == "reject_command" and "sığmaz" in res["reason"], res
    ok, res, err = resolve(scene, mem, call("place_on", target="cylinder", surface="sphere"))   # eşit boyut sığar
    assert ok and res["type"] == "action", (res, err)


def test_stt_compound_numbers_and_halves():
    from stt_adapter import normalize_turkish_text as n
    assert "21 birim" in n("yeşil küreyi yirmi bir birim sağa kaydır")
    assert "12 birim" in n("on iki birim ileri")
    assert "20 birim" in n("kırmızı küpü yirmi birim sola")
    assert "1.5 birim" in n("kırmızı küpü bir buçuk birim sağa kaydır")
    assert "0.5 birim" in n("yarım birim sağa")
    assert "bir önceki" in n("küpü bir önceki konumuna al")


# ----------------------------------------------------------------- değerlendirme altyapısı testleri
def test_wilson_ci_known_values():
    from eval_stats import wilson_ci
    lo, hi = wilson_ci(72, 75)            # 72/75 = %96
    assert 0.887 < lo < 0.890 and 0.985 < hi < 0.988, (lo, hi)
    lo, hi = wilson_ci(0, 10)
    assert lo == 0.0 and 0.27 < hi < 0.29
    assert wilson_ci(0, 0) == (0.0, 0.0)


def test_percentile_and_mean_sd():
    from eval_stats import mean_sd, percentile
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert abs(percentile([1, 2, 3, 4, 5], 95) - 4.8) < 1e-9
    m, sd = mean_sd([1.0, 2.0, 3.0])
    assert m == 2.0 and abs(sd - 1.0) < 1e-9


def test_mcnemar_exact_matches_hand_computation():
    from eval_stats import mcnemar_exact
    a = [True] * 8 + [False] * 2          # A: 8 doğru
    b = [True] * 5 + [False] * 3 + [True] * 2   # uyuşmayan: A doğru/B yanlış = 3, A yanlış/B doğru = 2
    r = mcnemar_exact(a, b)
    assert r["b10"] == 3 and r["b01"] == 2
    assert abs(r["p"] - 1.0) < 1e-9       # n=5, k=2: 2*P(X<=2)=2*0.5=1.0 -> sınırlandırılır
    r2 = mcnemar_exact([True] * 10, [False] * 10)
    assert r2["b10"] == 10 and r2["p"] < 0.003


def test_class_metrics_confusion():
    from eval_stats import class_metrics
    pairs = [("action", "action"), ("action", "ask_user"), ("ask_user", "ask_user"), ("reject_command", "action")]
    m = class_metrics(pairs, ["action", "ask_user", "reject_command", "info"])
    assert m["accuracy"] == 0.5
    assert m["classes"]["action"]["fp"] == 1 and m["classes"]["action"]["fn"] == 1
    assert m["confusion"]["reject_command"]["action"] == 1


def test_classify_raw_calls_for_no_guard_ablation():
    from output_guard import classify_raw_calls
    ask = classify_raw_calls([call("ask_clarification", question="Hangi küp?")])
    assert ask["type"] == "ask_user" and "Hangi" in ask["question"]
    rej = classify_raw_calls([call("reject_command", reason="sabit")])
    assert rej["type"] == "reject_command"
    inf = classify_raw_calls([call("get_status", topic="positions")])
    assert inf["type"] == "info"
    act_ = classify_raw_calls([call("move_object", target="cube", dx=999, dy=0, dz=0)])
    assert act_["type"] == "action"        # çözücüsüz: sınır aşımı yakalanmaz (guard'ın katkısı)
    assert classify_raw_calls([])["type"] == "fallback"


def test_guard_blocks_what_raw_llm_would_execute():
    scene, mem = fresh()
    naive = [call("move_object", target="cube", dx=30, dy=0, dz=0)]
    from output_guard import classify_raw_calls
    assert classify_raw_calls(naive)["type"] == "action"
    ok, res, err = resolve(scene, mem, *naive)
    assert (not ok) or res["type"] != "action", (ok, res, err)


def test_system_prompt_asks_for_vague_quantifiers():
    from output_guard import build_system_instruction
    scene, mem = fresh()
    p = build_system_instruction(scene["objects"], mem.as_dict())
    assert "MİKTAR BELİRSİZSE SOR" in p and "azıcık" in p and "2.0 birim" in p


def test_keyword_baseline_basic_classes():
    from baseline_keyword import classify
    assert classify("Kırmızı küpü 3 birim sağa kaydır") == "action"
    assert classify("Küpü sağa kaydır") == "ask_user"
    assert classify("Kırmızı küpü patlat") == "reject_command"
    assert classify("Kırmızı küp nerede?") == "info"


def test_heldout_dataset_is_consistent_with_resolver():
    """Etiketler çözücüyle tutarlı mı (oracle çağrıları); tuzak çağrılar temiz 'action' olarak geçmemeli."""
    path = os.path.join(HERE, "heldout_dataset.json")
    if not os.path.exists(path):
        return
    import validate_dataset as vd
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    with open(os.path.join(HERE, "mock_scene.json"), "r", encoding="utf-8") as f:
        scene = json.load(f)
    ok, fail, skip, problems = vd.validate(data, scene)
    assert fail == 0, problems[:3]
    assert skip == 0
    n = sum(len(data.get(k, [])) for k in vd.tr.SINGLE_CATEGORIES.values()) + len(data["dialogues"])
    assert n >= 100, n


def test_dev_and_heldout_do_not_share_commands():
    """Veri sızıntısı kontrolü: held-out komutları dev kümesinde birebir bulunmamalı."""
    hp = os.path.join(HERE, "heldout_dataset.json")
    if not os.path.exists(hp):
        return

    def cmds(d):
        out = set()
        for k, v in d.items():
            if k == "dialogues":
                for dlg in v:
                    out |= {s["command"].strip().lower() for s in dlg["steps"]}
            elif isinstance(v, list):
                out |= {c["command"].strip().lower() for c in v}
        return out
    with open(hp, "r", encoding="utf-8") as f:
        held = cmds(json.load(f))
    with open(os.path.join(HERE, "test_dataset.json"), "r", encoding="utf-8") as f:
        dev = cmds(json.load(f))
    shared = held & dev
    assert not shared, sorted(shared)


def test_wer_basic():
    from eval_stats import wer
    assert wer("kırmızı küpü sağa kaydır", "kırmızı küpü sağa kaydır") == 0.0
    assert abs(wer("kırmızı küpü sağa kaydır", "kırmızı köpü sağa kaydır") - 0.25) < 1e-9
    assert wer("bir iki", "") == 1.0


def test_runner_report_has_coverage_and_plan_latency():
    import test_runner as tr
    data = {"action_commands": [{"command": "Kırmızı küpü 3 birim sağa kaydır", "expected_type": "action"}]}
    resp = tr.make_keyword_responder()
    scene = copy_scene(BASE_SCENE)
    res = tr.run_dataset(data, scene, resp, None, 0.0, "keyword", verbose=False)
    meta = {"date": "x", "model": "m", "model_version": "", "dataset": "d", "dataset_sha256": "h", "split": "dev", "scene": "s",
            "ablation": "keyword", "prompt_sha256": "p", "guard_sha256": "g", "freeze_status": "f", "python": "3", "genai": "-", "platform": "t"}
    rep = tr.build_report([res], meta)
    assert "Kontrol kapsamı" in rep and "Planlama + çarpışma" in rep and "Unity'siz" in rep



def test_stt_silence_and_low_confidence_guards():
    import numpy as np
    import stt_adapter as st
    assert st.audio_is_silent(np.zeros(16000, dtype=np.float32))
    assert st.audio_is_silent(np.array([], dtype=np.float32))
    rng = np.random.default_rng(0)
    assert st.audio_is_silent((rng.standard_normal(16000) * 0.001).astype(np.float32))      # ortam gürültüsü
    assert not st.audio_is_silent((rng.standard_normal(16000) * 0.05).astype(np.float32))   # konuşma düzeyi
    halluc = {"segments": [{"no_speech_prob": 0.9, "avg_logprob": -1.8}]}
    real = {"segments": [{"no_speech_prob": 0.05, "avg_logprob": -0.3}]}
    mixed = {"segments": [{"no_speech_prob": 0.9, "avg_logprob": -1.8}, {"no_speech_prob": 0.1, "avg_logprob": -0.4}]}
    assert st.segments_unreliable(halluc)
    assert not st.segments_unreliable(real)
    assert not st.segments_unreliable(mixed)
    assert not st.segments_unreliable({})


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