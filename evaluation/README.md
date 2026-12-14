# Değerlendirme çıktıları

```
evaluation/
├── v1/   Ara rapor hattı (eski sistem, 4 nesneli sahne, 75 senaryo) ve 4–8 Aralık geliştirme koşumları
└── v2/   Final sistem (11 nesneli sahne): dev, held-out, ablasyonlar, canlı Unity ve sesli testler, semantik puanlama
```

**v1 ile v2 sonuçları birbirine karıştırılmamalıdır.** Sahne, sistem mimarisi ve veri seti farklıdır (bkz. `v1/README.md`).

## v2 içeriği

| Dosya / klasör | Ne |
|---|---|
| `results_dev_none_20261210_232424.json`, `report_dev_none_…md` | Geliştirme (dev) kümesi, 62 senaryo, tam koşum |
| `results_dev_none_20261211_002758.json`, `…_003554.json` (+ rapor) | Dev kümesinden kısmi (`--only`) koşumlar, 3'er senaryo |
| `results_heldout_none_1.json`, `report_heldout_none_1.md` | Held-out, ablasyon yok, **3 tekrar** (114 senaryo, 131 adım) |
| `results_heldout_keyword_1.json` | Anahtar sözcük baseline'ı (LLM yok) |
| `results_heldout_no_guard_1.json` | Ablasyon: doğrulama/güvenlik katmanı kapalı |
| `results_heldout_no_memory_20261211_135803.json` | Ablasyon: diyalog belleği kapalı |
| `results_heldout_no_scene_20261211_142353.json` | Ablasyon: sahne bilgisi prompt'ta yok |
| `unity_canli/` | Unity'de elle yapılan canlı komut testleri (A–M) ve ekran görüntüleri |
| `semantik/` | İki değerlendiricili semantik tutarlılık (n=40), κ hesabı |
| `sesli/` | Sesli komut pilot testi |

Kısa sonuç özeti (held-out, ayrıntı ilgili `report_*.md` dosyalarında):

| Koşum | Tam doğruluk (%95 Wilson GA) | Güvensiz eylem | Yanlış engelleme |
|---|---|---|---|
| LLM + tüm katmanlar (3 tekrar) | %99,1 [95,2–99,8] | 1/55 | 0/76 |
| `no_guard` | %93,9 [87,9–97,0] | 7/55 | – |
| `no_memory` | %95,6 [90,1–98,1] | 1/55 | %3,9 |
| `no_scene` | %77,2 [68,7–83,9] | 3/55 | %26,3 |
| Anahtar sözcük baseline | %66,7 [57,6–74,7] | 17/55 | %17,1 |

Ablasyonlar tek koşumdur; eşleştirilmiş McNemar sonuçları `compare_runs.py` çıktısındadır. Dev sonucu (%100) bağımsız kanıt sayılmaz; asıl kanıt held-out kümesidir.

## Yeniden üretme

```bash
set GEMINI_API_KEY=...            # Windows (PowerShell: $env:GEMINI_API_KEY="...")
python test_offline.py                                  # 87 çevrimdışı test, API gerekmez
python validate_dataset.py heldout_dataset.json         # etiket tutarlılığı, API gerekmez
python freeze_manifest.py --check                       # dondurma durumu
python test_runner.py --dataset heldout_dataset.json --repeats 3
python test_runner.py --dataset heldout_dataset.json --ablation no_guard
python test_runner.py --dataset heldout_dataset.json --ablation no_memory
python test_runner.py --dataset heldout_dataset.json --ablation no_scene
python test_runner.py --dataset heldout_dataset.json --ablation keyword
python compare_runs.py evaluation/v2/results_heldout_none_1.json evaluation/v2/results_heldout_no_guard_1.json
```

`test_runner.py` yeni sonuçları `evaluation/` köküne yazar; v2 klasörüne elle taşıyın.

## Dondurma ve sonradan değişiklikler

Held-out kümesi, komut istemi ve `output_guard.py`/`scene_engine.py` dondurulduktan sonra (2026-12-11 00:41, commit `30120ef`) çalıştırılmıştır. Sonradan `stt_adapter.py` (sessizlik ve düşük güven koruması), `test_runner.py` (gecikme ve yanıt metni kaydı), `compare_runs.py` ve `test_offline.py` değişmiştir; bunların hiçbiri held-out metin sonuçlarını etkilemez. `freeze_manifest.py --check` bu nedenle yalnızca `stt_adapter.py` için fark bildirir. Ayrıntı: `docs/DONDURMA_SONRASI_DEGISIKLIKLER.md`.

## Ortam ve maliyet

Python 3.12.4, google-genai 3.6.1, model `gemini-3.8-flash` (sıcaklık 0), Windows 11. Held-out 3 tekrar yaklaşık 98 TL, ablasyonlar yaklaşık 100 TL; geliştirme, deneme ve canlı testler dahil toplam API harcaması yaklaşık 410–450 TL'dir (Aralık 2026 fiyatları).
