# Dondurma sonrası değişiklikler (şeffaflık kaydı)

Prompt, çözücü ve veri setleri 2026-12-11 00:41'de donduruldu (`FREEZE.json`). Held-out sonuçları bu sürümle alındı.
Aşağıdaki değişiklikler dondurmadan SONRA yapıldı. Hiçbiri held-out (yazılı) sonuçlarını etkilemez:

| Dosya | Değişiklik | Neden | Held-out sonuçlarını etkiler mi? |
|---|---|---|---|
| `stt_adapter.py` | Sessizlik denetimi (RMS) ve düşük güvenli Whisper segmentlerini reddetme eklendi | Canlı test L9: tamamen sessiz kayıt, Whisper'ın domain ipucu metnini "hayal etmesiyle" komut olarak yorumlandı | Hayır: held-out metin komutlarıyla koşuldu, STT kullanılmadı |
| `test_runner.py` | Sonuç JSON'una `response_text` alanı eklendi; `plan_s` ölçümü düzeltildi | Anlamsal tutarlılık örneklemesi ve gecikme raporu | Hayır: yalnızca raporlama |
| `compare_runs.py` | Joker karakter (`*`) desteği | Windows'ta kabuk joker karakteri açmıyor | Hayır |
| `test_offline.py` | STT koruması için test eklendi (87 test) | — | Hayır |

`python freeze_manifest.py --check` şimdi `stt_adapter.py` için fark bildirir; bu beklenen durumdur ve yukarıdaki tabloda açıklanmıştır.
`output_guard.py`, `scene_engine.py`, `mock_scene.json` ve iki veri seti donmuş sürümle aynıdır.

## Bilinen sınırlılıklar (dondurulmuş sürümde değiştirilmedi)

1. Aynı komut içinde "eski yerine al", komuttan ÖNCEKİ geçmiş konuma gider (komut içi ara adımlar sayılmaz).
2. Takas ile toplu geri alma tek komutta birleşince çarpışma planlayıcısı işlemi iptal edebilir; iki ayrı komut çalışır.
3. `Sarı olanı yukarı kaldır` ve `Onu 2 birim daha sağa çek` komutlarında model tekrarlar arasında tutarsız (bazen soru yerine eyleme geçer).
4. Whisper dil kilidi Türkçe: İngilizce konuşma yanlış Türkçe metne dönüşebilir (L11); sonuçta çözücü güvenli reddeder ama dil doğrulaması yoktur.
5. Gecikme API yoğunluğuna bağlıdır (held-out p95 15,6 sn; canlıda bir kez 308 sn).
