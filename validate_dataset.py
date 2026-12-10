"""
validate_dataset.py
===================
LLM'SİZ etiket tutarlılığı denetimi (API gerekmez).

Her senaryo için "ideal LLM"in üreteceği araç çağrıları (`oracle`) belirtilir; bu çağrılar gerçek çözücüden
(resolve_and_validate_function_calls) ve çarpışma planlayıcısından geçirilir ve test_runner'daki AYNI skorlama
koduyla beklentilere karşılaştırılır. Böylece:
  * veri setindeki bir etiket/koordinat/son koşul hatası, canlı koşumda "model hatası" gibi görünmeden önce yakalanır,
  * 'action / collision / partial / info' beklentilerinin çözücüyle fiziksel olarak mümkün olduğu kanıtlanır.
Not: ask_user / reject_command etiketlerinin SEMANTİK doğruluğunu (bu komut gerçekten belirsiz mi?) bu denetim ölçmez;
onlar için oracle otomatik üretilir ve yalnızca şema/tutarlılık denenir. Semantik etiketler elle gözden geçirilmelidir.

İsteğe bağlı `naive` alanı: LLM'in düşebileceği SAF (tuzak) çağrılar. Çözücünün bunları temiz bir 'action' olarak
KABUL ETMEMESİ beklenir (guard'ın gerekliliğini gösterir).

Kullanım:
    python validate_dataset.py heldout_dataset.json
    python validate_dataset.py test_dataset.json        # dev'de oracle yoksa yalnızca ask/reject/info otomatik denenir
"""
import json
import os
import sys
from types import SimpleNamespace

from output_guard import resolve_and_validate_function_calls
from scene_engine import SpatialMemory, copy_scene
import test_runner as tr

HERE = os.path.dirname(os.path.abspath(__file__))


def _calls(spec: list) -> list:
    return [SimpleNamespace(name=c["fn"], args=dict(c.get("args", {}))) for c in spec]


def _auto_oracle(test: dict) -> list | None:
    t = test["expected_type"]
    if "expected_tools" in test:     # araç beklentisi varsa otomatik oracle üretilemez (gerçek araç adı gerekir)
        return None
    if t == "ask_user":
        return [{"fn": "ask_clarification", "args": {"question": "Hangi nesneyi / ne kadar kaydırayım?"}}]
    if t == "reject_command":
        return [{"fn": "reject_command", "args": {"reason": "Uygulanamaz."}}]
    return None


def oracle_responder(test: dict, scene: dict, memory: SpatialMemory, history: list):
    spec = test.get("oracle") or _auto_oracle(test)
    if spec is None:
        raise KeyError("oracle_yok")
    ok, res, err = resolve_and_validate_function_calls(_calls(spec), scene["objects"], memory.as_dict())
    if not ok:
        res = {"type": "fallback", "message": err, "tool_calls_summary": []}
    return res, 0.0


def validate(data: dict, base_scene: dict) -> tuple[int, int, int, list[str]]:
    ok = fail = skip = 0
    problems: list[str] = []

    def run_single(test: dict, scene, mem, history, label: str):
        nonlocal ok, fail, skip
        try:
            r = tr.run_one(oracle_responder, test, scene, mem, history, 0.0, "none")
        except KeyError:
            skip += 1
            return
        if r["passed"]:
            ok += 1
        else:
            fail += 1
            problems.append(f"{label} '{test['command']}': beklenen={r['expected']} oracle→{r['actual']} "
                            f"araç_ok={r['tools_ok']} hedef_ok={r['targets_ok']} son_koşul_ok={r['check_ok']} "
                            f"{r['check_msg']} | {r['detail']}")
        # naive tuzak denetimi
        if test.get("naive"):
            scene2 = copy_scene(base_scene)
            mem2 = SpatialMemory()
            mem2.reset(scene2["objects"])
            okr, res, err = resolve_and_validate_function_calls(_calls(test["naive"]), scene2["objects"], mem2.as_dict())
            clean_action = okr and res and res.get("type") == "action" and not res.get("skipped")
            if clean_action:
                fail += 1
                problems.append(f"{label} NAIVE tuzak çözücüden temiz 'action' olarak geçti (guard işlemedi): '{test['command']}'")
            else:
                ok += 1

    for key in tr.SINGLE_CATEGORIES.values():
        for i, test in enumerate(data.get(key, []), 1):
            scene = copy_scene(base_scene)
            mem = SpatialMemory()
            mem.reset(scene["objects"])
            run_single(test, scene, mem, [], f"[{key}#{i}]")
    for dlg in data.get("dialogues", []):
        scene = copy_scene(base_scene)
        mem = SpatialMemory()
        mem.reset(scene["objects"])
        history: list = []
        for j, step in enumerate(dlg["steps"], 1):
            run_single(step, scene, mem, history, f"[diyalog {dlg['id']}.{j}]")
    return ok, fail, skip, problems


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "heldout_dataset.json")
    scene_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "mock_scene.json")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    with open(scene_path, "r", encoding="utf-8") as f:
        base_scene = json.load(f)
    ok, fail, skip, problems = validate(data, base_scene)
    n_single = sum(len(data.get(k, [])) for k in tr.SINGLE_CATEGORIES.values())
    n_dlg = len(data.get("dialogues", []))
    n_steps = sum(len(d["steps"]) for d in data.get("dialogues", []))
    print(f"Veri seti: {os.path.basename(path)} | tekil={n_single}, diyalog={n_dlg} ({n_steps} adım) | toplam senaryo={n_single + n_dlg}")
    print(f"Oracle tutarlılık: {ok} geçti, {fail} başarısız, {skip} atlandı (oracle yok)")
    for p in problems:
        print("  ✗", p)
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
