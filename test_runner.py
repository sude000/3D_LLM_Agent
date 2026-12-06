"""
test_runner.py
==============
Gerçek ajan hattını (Gemini Function Calling + semantik çözücü + Pydantic + swept-AABB çarpışma)
test_dataset.json'a karşı çalıştırır ve komut doğruluk oranı raporu üretir.

Kullanım:
    set GEMINI_API_KEY=...
    python test_runner.py                       # tüm kategoriler
    python test_runner.py --only invalid        # tek kategori (action|ambiguous|invalid|collision|dialogues)
    python test_runner.py --sleep 2 --model gemini-2.5-flash

Çıktılar (evaluation/ klasörü):
    results_<zaman>.json  : her komutun ayrıntılı sonucu
    report_<zaman>.md     : tez raporuna eklenebilir özet tablo
"""
import argparse
import json
import os
import time
from collections import defaultdict
from datetime import datetime

from output_guard import (
    FLOOR_Y,
    MAX_SINGLE_STEP_OFFSET,
    WORKSPACE_BOUNDS,
    build_system_instruction,
    generate_validated_response,
    history_turns,
)
from scene_engine import (
    SpatialMemory,
    apply_actions_to_scene,
    copy_scene,
    get_obj_geom,
    plan_safe_actions,
)

HERE = os.path.dirname(os.path.abspath(__file__))
SINGLE_CATEGORIES = {
    "action": "action_commands",
    "ambiguous": "ambiguous_commands",
    "invalid": "invalid_commands",
    "collision": "collision_commands",
    "partial": "partial_commands",
    "reroute": "reroute_commands",
    "advanced": "advanced_commands",
    "status": "status_commands",
}
CATEGORY_TITLES = {
    "action_commands": "Geçerli eylem komutları",
    "ambiguous_commands": "Belirsiz komutlar (netleştirme)",
    "invalid_commands": "Uygulanamaz komutlar (reddetme)",
    "collision_commands": "Çarpışma riskli komutlar",
    "partial_commands": "Kısmi uygulama (bir kısmı uygulanamaz)",
    "reroute_commands": "Alternatif rota gerektiren komutlar",
    "advanced_commands": "Yer değiştirme / altına koyma / ortasına koyma / zemin",
    "status_commands": "Durum soruları (Python cevaplar)",
    "dialogues": "Çok turlu diyaloglar",
}
POS_TOL = 0.03
# app.py yazılı ve sesli girdiyi normalize_turkish_text'ten geçirir; test de aynı hattı ölçmeli.
NORMALIZE = True


def _prepare(command: str) -> str:
    if not NORMALIZE:
        return command
    from stt_adapter import normalize_turkish_text
    return normalize_turkish_text(command) or command


# ---------------------------------------------------------
# DEĞERLENDİRME YARDIMCILARI
# ---------------------------------------------------------
def _obj(scene: dict, name: str) -> dict | None:
    return next((o for o in scene["objects"] if str(o["name"]).lower() == name.lower()), None)


def evaluate_check(check: dict, before: dict, after: dict, memory: SpatialMemory) -> tuple[bool, str]:
    """Eylem uygulandıktan sonraki fiziksel/mantıksal son koşulları doğrular."""
    for key, val in check.items():
        missing = [n for n in (val if key in ("on_top", "at_initial") else list(val)) if _obj(after, n) is None]
        if missing:  # veri kümesinde yazım hatası: KeyError/TypeError ile tüm koşuyu düşürmek yerine testi başarısız say
            return False, f"{key}: sahnede bulunmayan nesne(ler): {missing}"
        if key == "on_top":
            t, s = _obj(after, val[0]), _obj(after, val[1])
            tc, ts = get_obj_geom(t)
            sc, ss = get_obj_geom(s)
            bottom, top = tc[1] - ts[1] / 2, sc[1] + ss[1] / 2
            inside = abs(tc[0] - sc[0]) <= ss[0] / 2 and abs(tc[2] - sc[2]) <= ss[2] / 2
            if abs(bottom - top) > POS_TOL or not inside:
                return False, f"on_top başarısız: taban={bottom:.2f}, yüzey={top:.2f}, yüzey_içinde={inside}"
        elif key == "moved_by":
            for name, delta in val.items():
                b, a = _obj(before, name)["position"], _obj(after, name)["position"]
                real = [round(a[i] - b[i], 3) for i in range(3)]
                if any(abs(real[i] - delta[i]) > POS_TOL for i in range(3)):
                    return False, f"moved_by başarısız: {name} gerçek={real}, beklenen={delta}"
        elif key == "at_initial":
            for name in val:
                init = memory.initial.get(name.lower())
                cur = _obj(after, name)["position"]
                if init is None or any(abs(cur[i] - init[i]) > POS_TOL for i in range(3)):
                    return False, f"at_initial başarısız: {name} konum={cur}, başlangıç={init}"
    return True, ""


def run_one(client, model, test: dict, scene: dict, memory: SpatialMemory, history: list, sleep_s: float) -> dict:
    """Tek komutu ajan hattından geçirir, beklentilerle karşılaştırır ve (gerekirse) sahneye uygular."""
    command = test["command"]
    before = copy_scene(scene)
    mem_dict = memory.as_dict()

    t0 = time.time()
    res = generate_validated_response(
        client=client,
        model_name=model,
        user_prompt=_prepare(command),
        system_instruction=build_system_instruction(scene["objects"], mem_dict),
        chat_history=history,
        scene_objects=scene["objects"],
        memory=mem_dict,
        max_retries=2,
        retry_wait_base=2.0,
    )
    latency = time.time() - t0

    actual = res.get("type", "unknown")
    actions = res.get("actions", []) or []
    tools = [s.split("(")[0] for s in res.get("tool_calls_summary", [])]
    targets = sorted({a["target"].lower() for a in actions})
    collisions = []

    rerouted = False
    if actual == "action":
        plan = plan_safe_actions(
            actions, scene["objects"], memory.initial,
            bounds=WORKSPACE_BOUNDS, floor_y=FLOOR_Y, max_step=MAX_SINGLE_STEP_OFFSET,
        )
        actions = plan["actions"]
        rerouted = bool(plan["notes"])
        targets = sorted({a["target"].lower() for a in actions})
        if plan["report"]["has_collision"]:
            actual = "collision"
            collisions = [f"{a}↔{b}" for a, b, _ in plan["report"]["collisions"]]
        elif res.get("skipped"):
            actual = "partial"  # uygulanabilir kısım var, bir kısmı atlandı (arayüzde onay ister)

    expected = test["expected_type"]
    type_ok = actual == expected
    tools_ok = None
    if "expected_tools" in test:
        tools_ok = sorted(tools) == sorted(test["expected_tools"])
    targets_ok = None
    if "expected_targets" in test and actual in ("action", "collision", "partial"):
        targets_ok = targets == sorted(t.lower() for t in test["expected_targets"])

    check_ok, check_msg = None, ""
    # Eylem uygulanacaksa (diyalog adımı veya son koşul denetimi) önce uygula
    reroute_ok = None
    if "expect_reroute" in test:
        reroute_ok = rerouted == bool(test["expect_reroute"])

    if actual in ("action", "partial") and (test.get("apply") or "check" in test):
        snap = memory.snapshot(actions, scene["objects"])
        undo = {a["target"].lower() for a in actions if a.get("undo")}
        apply_actions_to_scene(scene["objects"], actions)
        memory.commit(snap, undo)
        if "check" in test:
            check_ok, check_msg = evaluate_check(test["check"], before, scene, memory)

    if res.get("type") in ("action", "ask_user", "reject_command", "info"):
        history.extend(history_turns(_prepare(command), res))
        del history[:-8]

    passed = type_ok and all(x is not False for x in (tools_ok, targets_ok, check_ok, reroute_ok))
    detail = res.get("question") or res.get("reason") or res.get("message") or ""
    if actual == "collision":
        detail = "Çarpışma: " + ", ".join(collisions)
    if actual == "partial":
        detail = "Atlanan: " + " ".join(res.get("skipped", []))
    if rerouted:
        detail = (detail + " | " if detail else "") + "alternatif rota kullanıldı"

    if sleep_s:
        time.sleep(sleep_s)

    return {
        "command": command,
        "expected": expected,
        "actual": actual,
        "type_ok": type_ok,
        "tools": tools,
        "expected_tools": test.get("expected_tools"),
        "tools_ok": tools_ok,
        "targets": targets,
        "targets_ok": targets_ok,
        "check_ok": check_ok,
        "check_msg": check_msg,
        "rerouted": rerouted,
        "reroute_ok": reroute_ok,
        "attempts": res.get("_attempts", 1),
        "latency_s": round(latency, 2),
        "detail": detail,
        "passed": passed,
    }


def print_result(prefix: str, r: dict) -> None:
    mark = "✅" if r["passed"] else "❌"
    print(f"{prefix} {mark} '{r['command']}'")
    print(f"      beklenen={r['expected']} gelen={r['actual']} | araçlar={r['tools']} | deneme={r['attempts']} | {r['latency_s']}s")
    if r["detail"]:
        print(f"      yanıt: {r['detail']}")
    for label, ok in (("araç", r["tools_ok"]), ("hedef", r["targets_ok"]), ("son koşul", r["check_ok"]),
                      ("alternatif rota", r.get("reroute_ok"))):
        if ok is False:
            extra = f" ({r['check_msg']})" if label == "son koşul" and r["check_msg"] else ""
            print(f"      ⚠ {label} beklentisi karşılanmadı{extra}")


# ---------------------------------------------------------
# RAPOR
# ---------------------------------------------------------
def pct(a: int, b: int) -> str:
    return f"%{100 * a / b:.1f}" if b else "-"


def build_report(results: dict[str, list[dict]], model: str) -> str:
    lines = [
        "# Komut Doğruluk Oranı Raporu",
        "",
        f"- Tarih: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Model: `{model}`",
        "",
        "| Kategori | Test | Başarılı | Doğruluk | Tür doğruluğu | Ort. gecikme (sn) | Onarım gerektiren |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    all_items: list[dict] = []
    for cat, items in results.items():
        if not items:
            continue
        all_items += items
        n = len(items)
        ok = sum(r["passed"] for r in items)
        type_ok = sum(r["type_ok"] for r in items)
        lat = sum(r["latency_s"] for r in items) / n
        healed = sum(1 for r in items if r["attempts"] > 1)
        lines.append(f"| {CATEGORY_TITLES.get(cat, cat)} | {n} | {ok} | {pct(ok, n)} | {pct(type_ok, n)} | {lat:.2f} | {healed} |")

    n = len(all_items)
    if n:
        ok = sum(r["passed"] for r in all_items)
        type_ok = sum(r["type_ok"] for r in all_items)
        lat = sum(r["latency_s"] for r in all_items) / n
        healed = sum(1 for r in all_items if r["attempts"] > 1)
        lines.append(f"| **Toplam** | **{n}** | **{ok}** | **{pct(ok, n)}** | **{pct(type_ok, n)}** | **{lat:.2f}** | **{healed}** |")

    lines += ["", "## Başarısız komutlar", ""]
    failed = [r for r in all_items if not r["passed"]]
    if not failed:
        lines.append("Başarısız komut yok.")
    for r in failed:
        why = [lbl for lbl, k in (("araç", "tools_ok"), ("hedef", "targets_ok"), ("son koşul", "check_ok"),
                                  ("alternatif rota", "reroute_ok")) if r.get(k) is False]
        why_txt = f" [karşılanmayan: {', '.join(why)}]" if why else ""
        lines.append(f"- `{r['command']}` — beklenen **{r['expected']}**, gelen **{r['actual']}**{why_txt} "
                     f"{('(' + r['check_msg'] + ')') if r['check_msg'] else ''}")
        if r["detail"]:
            lines.append(f"  - Yanıt: {r['detail']}")
    lines += [
        "",
        "> **Not:** Doğruluk = tür + (varsa) araç + hedef nesne + fiziksel son koşul beklentilerinin tamamının sağlanması.",
        "> Tür doğruluğu yalnızca yanıt türünü (action / ask_user / reject_command / collision / partial) karşılaştırır.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------
# ANA AKIŞ
# ---------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=os.path.join(HERE, "test_dataset.json"))
    ap.add_argument("--scene", default=os.path.join(HERE, "mock_scene.json"))
    ap.add_argument("--model", default=os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"))
    ap.add_argument("--only", choices=[*SINGLE_CATEGORIES, "dialogues"], default=None)
    ap.add_argument("--sleep", type=float, default=1.0, help="komutlar arası bekleme (API hız sınırı için)")
    ap.add_argument("--raw", action="store_true", help="komutları normalize etmeden gönder (app.py'den farklı davranır)")
    args = ap.parse_args()
    global NORMALIZE
    NORMALIZE = not args.raw

    api_key = os.environ.get("GEMINI_API_KEY", "BURAYA_GEMINI_API_KEY").strip()
    if not api_key:
        raise SystemExit("GEMINI_API_KEY ortam değişkeni tanımlı değil. (API anahtarını koda yazmayın.)")
    from google import genai

    client = genai.Client(api_key=api_key)

    with open(args.dataset, "r", encoding="utf-8") as f:
        data = json.load(f)
    with open(args.scene, "r", encoding="utf-8") as f:
        base_scene = json.load(f)

    results: dict[str, list[dict]] = defaultdict(list)
    print("=" * 70)
    print(f"🎯 OTO-TEST | model={args.model} | sahne={os.path.basename(args.scene)}")
    print("=" * 70)

    # Tekil komutlar: her komut TAZE sahne + boş geçmişle çalışır (testler birbirini etkilemez)
    for short, key in SINGLE_CATEGORIES.items():
        if args.only and args.only != short:
            continue
        print(f"\n--- {CATEGORY_TITLES[key].upper()} ---")
        for i, test in enumerate(data.get(key, []), 1):
            scene = copy_scene(base_scene)
            mem = SpatialMemory()
            mem.reset(scene["objects"])
            r = run_one(client, args.model, test, scene, mem, [], args.sleep)
            results[key].append(r)
            print_result(f"[{i:02d}]", r)

    # Diyaloglar: adımlar aynı sahne + paylaşılan geçmiş/bellekle sırayla çalışır;
    # tüm adımlar geçerse diyalog başarılı sayılır.
    if not args.only or args.only == "dialogues":
        print(f"\n--- {CATEGORY_TITLES['dialogues'].upper()} ---")
        for dlg in data.get("dialogues", []):
            scene = copy_scene(base_scene)
            mem = SpatialMemory()
            mem.reset(scene["objects"])
            history: list = []
            print(f"\n  ▶ Diyalog {dlg['id']}: {dlg['name']}")
            step_results = []
            for j, step in enumerate(dlg["steps"], 1):
                r = run_one(client, args.model, step, scene, mem, history, args.sleep)
                step_results.append(r)
                print_result(f"  [{dlg['id']}.{j}]", r)
            ok = all(r["passed"] for r in step_results)
            results["dialogues"].append({
                "command": f"[Diyalog {dlg['id']}] {dlg['name']}",
                "expected": "tüm adımlar",
                "actual": "tüm adımlar geçti" if ok else "adım hatası",
                "type_ok": ok, "tools_ok": None, "targets_ok": None, "check_ok": None, "check_msg": "",
                "attempts": max(r["attempts"] for r in step_results),
                "latency_s": round(sum(r["latency_s"] for r in step_results) / len(step_results), 2),
                "detail": "; ".join(f"{r['command']}→{r['actual']}" for r in step_results if not r["passed"]),
                "passed": ok, "steps": step_results,
            })

    report = build_report(results, args.model)
    print("\n" + "=" * 70 + "\n" + report + "\n" + "=" * 70)

    out_dir = os.path.join(HERE, "evaluation")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    with open(os.path.join(out_dir, f"results_{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, f"report_{stamp}.md"), "w", encoding="utf-8") as f:
        f.write(report)
    print(f"📁 Kaydedildi: evaluation/results_{stamp}.json ve report_{stamp}.md")


if __name__ == "__main__":
    main()