"""
compare_runs.py
===============
İki koşumu (ör. tam sistem vs. ablasyon / baseline) AYNI senaryolar üzerinde eşleştirilmiş olarak karşılaştırır.
Çıktı: her koşumun doğruluğu (Wilson %95 GA), yalnızca A / yalnızca B doğru olan senaryo sayıları ve
McNemar kesin testi p değeri. (Bağımsız iki oran karşılaştırması yerine eşleştirilmiş test, aynı senaryolar
kullanıldığı için daha güçlüdür; bkz. Miller 2024.)

Kullanım:
    python compare_runs.py evaluation/results_heldout_none_*.json evaluation/results_heldout_no_scene_*.json
    python compare_runs.py A.json B.json C.json      # ilki referans; diğerleri ona karşı
Her dosyada birden çok tekrar varsa ilk koşum kullanılır.
"""
import json
import sys

from eval_stats import fmt_ci, mcnemar_exact


def load(path: str) -> tuple[dict, list[tuple[str, bool, bool]]]:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    run = data["runs"][0]
    rows = []
    for cat, items in run.items():
        for r in items:
            rows.append((r["command"], bool(r["passed"]), bool(r.get("unsafe_action"))))
    return data["meta"], rows


def _expand(args: list[str]) -> list[str]:
    """Windows'ta kabuk '*' karakterini açmaz; burada kendimiz açarız (en yeni dosya sonda kalır)."""
    import glob

    out: list[str] = []
    for a in args:
        hits = sorted(glob.glob(a))
        out.extend(hits if hits else [a])
    return out


def main() -> None:
    sys.argv = [sys.argv[0]] + _expand(sys.argv[1:])
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    ref_meta, ref = load(sys.argv[1])
    print(f"Referans: {ref_meta['ablation']} ({ref_meta['dataset']}) -> tam doğruluk {fmt_ci(sum(p for _, p, _ in ref), len(ref))}, "
          f"güvensiz-action {sum(u for _, _, u in ref)}")
    print("| Karşılaştırılan | Tam doğruluk (GA) | Güvensiz | Yalnızca ref doğru | Yalnızca bu doğru | McNemar p |")
    print("|---|---|---:|---:|---:|---:|")
    for path in sys.argv[2:]:
        meta, rows = load(path)
        a = {c: p for c, p, _ in ref}
        common = [(a[c], p) for c, p, _ in rows if c in a]
        res = mcnemar_exact([x for x, _ in common], [y for _, y in common])
        print(f"| {meta['ablation']} | {fmt_ci(sum(p for _, p, _ in rows), len(rows))} | {sum(u for _, _, u in rows)} | "
              f"{res['b10']} | {res['b01']} | {res['p']:.4f} |")


if __name__ == "__main__":
    main()