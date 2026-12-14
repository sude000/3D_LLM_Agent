"""Semantik tutarlılık: iki değerlendiricinin 0/1/2 puanlarından uyum ve kappa hesabı.
Kullanım: python semantik_kappa.py   (bu klasörde, openpyxl gerekir)"""
import math
from collections import Counter
import openpyxl

def puanlar(dosya):
    ws = openpyxl.load_workbook(dosya, data_only=True)["Puanlama"]
    return [int(r[3]) for r in list(ws.iter_rows(values_only=True))[1:]]

def wilson(k, n, z=1.96):
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h

a, b = puanlar("Puanlama_Degerlendirici_A.xlsx"), puanlar("Puanlama_Degerlendirici_B.xlsx")
n = len(a)
uyum = sum(x == y for x, y in zip(a, b))
po = uyum / n
ca, cb = Counter(a), Counter(b)
pe = sum(ca[k] * cb[k] for k in (0, 1, 2)) / n**2
kappa = (po - pe) / (1 - pe)

def agirlikli(w):
    pay = sum(w(x, y) for x, y in zip(a, b)) / n
    payda = sum(w(i, j) * ca[i] * cb[j] for i in (0, 1, 2) for j in (0, 1, 2)) / n**2
    return 1 - pay / payda

# Gwet AC1 (3 kategori)
pi = {k: (ca[k] + cb[k]) / (2 * n) for k in (0, 1, 2)}
pe_ac1 = sum(pi[k] * (1 - pi[k]) for k in pi) / 2
ac1 = (po - pe_ac1) / (1 - pe_ac1)
pabak = (3 * po - 1) / 2   # k kategori: (k*po - 1)/(k-1)

lo, hi = wilson(uyum, n)
print(f"n={n}  tam uyum={uyum}/{n} (%{po*100:.1f})  Wilson %95 GA [{lo*100:.1f}, {hi*100:.1f}]")
print(f"A dağılımı={dict(ca)}  B dağılımı={dict(cb)}")
print(f"Cohen kappa={kappa:.2f}  doğrusal ağırlıklı={agirlikli(lambda i,j: abs(i-j)/2):.2f}  "
      f"karesel ağırlıklı={agirlikli(lambda i,j: ((i-j)/2)**2):.2f}  Gwet AC1={ac1:.2f}  PABAK={pabak:.2f}")
