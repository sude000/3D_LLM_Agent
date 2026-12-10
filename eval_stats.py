"""
eval_stats.py
=============
Değerlendirme için istatistik yardımcıları (harici bağımlılık yok):
  - Wilson %95 güven aralığı (oran için)
  - yüzdelik dilim (p50 / p95)
  - sınıf bazlı precision / recall / F1 ve makro ortalamalar
  - McNemar kesin (iki yanlı binom) testi: aynı senaryolar üzerinde iki koşumu eşleştirilmiş karşılaştırma

Kaynak notu: Wilson aralığı Wilson (1927), JASA 22(158); eşleştirilmiş karşılaştırma ve hata çubuğu
gerekçesi Miller (2024), arXiv:2411.00640.
"""
import math

Z95 = 1.959963984540054


def wilson_ci(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """k başarı / n deneme için Wilson skor aralığı. n=0 ise (0, 0)."""
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def fmt_ci(k: int, n: int) -> str:
    lo, hi = wilson_ci(k, n)
    return f"%{100 * k / n:.1f} [%{100 * lo:.1f}-%{100 * hi:.1f}]" if n else "-"


def percentile(values: list[float], q: float) -> float:
    """Doğrusal enterpolasyonlu yüzdelik dilim (q: 0-100)."""
    if not values:
        return 0.0
    xs = sorted(values)
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def mean_sd(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    m = sum(values) / len(values)
    if len(values) < 2:
        return m, 0.0
    return m, math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def class_metrics(pairs: list[tuple[str, str]], classes: list[str]) -> dict:
    """pairs = [(gerçek, tahmin)]. Sınıf bazlı P/R/F1/destek, makro ortalamalar ve doğruluk."""
    out: dict = {"classes": {}}
    for c in classes:
        tp = sum(1 for t, p in pairs if t == c and p == c)
        fp = sum(1 for t, p in pairs if t != c and p == c)
        fn = sum(1 for t, p in pairs if t == c and p != c)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        out["classes"][c] = {"precision": prec, "recall": rec, "f1": f1, "support": tp + fn, "tp": tp, "fp": fp, "fn": fn}
    present = [c for c in classes if out["classes"][c]["support"] > 0]
    for key in ("precision", "recall", "f1"):
        out[f"macro_{key}"] = sum(out["classes"][c][key] for c in present) / len(present) if present else 0.0
    n = len(pairs)
    out["accuracy"] = sum(1 for t, p in pairs if t == p) / n if n else 0.0
    out["n"] = n
    out["confusion"] = {t: {p: sum(1 for a, b in pairs if a == t and b == p) for p in classes + ["diğer"]} for t in classes}
    # sınıf listesi dışındaki tahminleri 'diğer' sütununa yaz
    for t in classes:
        known = sum(out["confusion"][t][p] for p in classes)
        total = sum(1 for a, _ in pairs if a == t)
        out["confusion"][t]["diğer"] = total - known
    return out


def mcnemar_exact(a_ok: list[bool], b_ok: list[bool]) -> dict:
    """
    Eşleştirilmiş karşılaştırma. b01: A yanlış, B doğru; b10: A doğru, B yanlış.
    H0: iki koşumun başarı olasılığı eşit -> uyuşmayan çiftlerde Binom(n=b01+b10, p=0.5). İki yanlı kesin p.
    """
    assert len(a_ok) == len(b_ok)
    b10 = sum(1 for x, y in zip(a_ok, b_ok) if x and not y)
    b01 = sum(1 for x, y in zip(a_ok, b_ok) if (not x) and y)
    n = b10 + b01
    if n == 0:
        return {"b10": 0, "b01": 0, "p": 1.0}
    k = min(b10, b01)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return {"b10": b10, "b01": b01, "p": min(1.0, 2 * tail)}


def wer(reference: str, hypothesis: str) -> float:
    """Kelime hata oranı: (yerine koyma + silme + ekleme) / referans kelime sayısı. Küçük harfe indirger, noktalamayı atar."""
    import re

    def toks(t: str) -> list[str]:
        return re.findall(r"[a-zçğıöşü0-9_']+", t.replace("I", "ı").replace("İ", "i").lower())

    r, h = toks(reference), toks(hypothesis)
    if not r:
        return 0.0 if not h else 1.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, hw in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw))
        prev = cur
    return prev[-1] / len(r)
