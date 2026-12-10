# Rapor Güncelleme Rehberi (hoca değerlendirmesi 68/100 -> hedef 85+)

Bu dosya, hocanın dokuz kritik eleştirisini (K1-K9) yapılan kod/veri değişikliğine ve rapora yazılacak metne eşler.
Rapor metni **sonuçlar çıktıktan sonra** yazılır. `[ ]` içindeki yerler canlı koşumlardan doldurulacaktır.

## 1. Eleştiri -> yapılan -> yapılacak

| # | Hocanın eleştirisi | Depoda yapılan | Senin yapacağın |
|---|---|---|---|
| K1 | Veri sızıntısı (aynı veriyle geliştirme ve test) | `test_dataset.json` = **geliştirme (dev)** kümesi ilan edildi (`_split: dev`). Taze `heldout_dataset.json` (102 tekil + 12 diyalog = 114 senaryo) yazıldı, dev ile birebir ortak komut içermiyor (offline test denetler). `freeze_manifest.py` prompt/kod/veri özetini `FREEZE.json`'a yazar. Koşucu raporun başına dondurma durumunu basar. | Dev'de son hataları kapatınca `python freeze_manifest.py`, FREEZE.json'u commit et, **ondan sonra** held-out'u koştur. Held-out sonucuna bakıp prompt'u değiştirme. |
| K2 | Küçük/dar veri seti, güven aralığı yok, tek koşum | Dev 62 + held-out 114 = **176 senaryo**, hepsi 11 nesneli sahnede. Wilson %95 aralığı ve `--repeats 3` koşucuda. | Her ablasyon için `--repeats 3` ile koş. |
| K3 | Baseline ve ablasyon yok | `--ablation no_scene / no_memory / no_guard / keyword` bayrakları. `compare_runs.py` eşleştirilmiş McNemar testi yapar. | Aynı held-out kümesinde 5 koşum (none + 4 ablasyon). |
| K4 | "Uçtan uca" abartılı, Unity'siz değerlendirme | Raporda terim ayrımı önerilir (bölüm 3). Unity'li alt küme protokolü bölüm 4'te. | Eylem senaryolarından 20-30 tanesini Unity'de koştur, son konumları tabloya yaz, ekran görüntüsü/video al. |
| K5 | Diyalog belleği değerlendirilmemiş | Held-out'ta 12 çok turlu diyalog (29 adım): netleştirme, geri alma, "onu" zamiri, istif taşıma, durum sorgusu. `no_memory` ablasyonu ile bellek katkısı ölçülür. | Diyalog adım başarısı ve diyalog başarısı ayrı raporlanır (otomatik). |
| K6 | ROC-AUC güven skorları LLM'in uydurması | Güncel ajan güven skoru **üretmez**. AUC yalnızca eski 75'lik betikte kaldı. | AUC'yi başlık sonuç yapma; "ek analiz (eski hat)" bölümüne al ve skorların nasıl üretildiğini yaz (bölüm 3.4). |
| K7 | Semantik tutarlılık nasıl ölçüldü? | Rubrik önerisi bölüm 5'te. | 2 kişi puanlasın, Cohen kappa hesapla (en az 40 yanıt). |
| K8 | Hata maliyeti analizi yok | **Güvensiz-action oranı** ve **gereksiz engelleme oranı** ayrı metrikler (raporun başlık tablosunda). | Tartışmada maliyet asimetrisini yaz (bölüm 3.3). |
| K9 | Ölçülmeyen iddialar | LLM adım gecikmesi p50/p95, token sayısı, `model_version` raporda. | Düşük gecikme/milisaniye/güvenli sıfatlarını ölçüm yoksa metinden çıkar. WebSocket gecikmesi için `[Sync]` konsol satırlarını topla. |

## 2. Hocanın tasarım kararı istediği iki nokta

**Ölçü belirtilmediğinde 2.0 birim mi, soru mu? (ID:65 hatası)** Karar (prompt kuralı 4'e eklendi):
- Niceleyici **hiç yoksa** ("küpü sağa kaydır"): varsayılan 2.0 birim. Gerekçe: kısa komutta kullanıcıyı yormamak, hareket geri alınabilir.
- Niceleyici **ölçülemez** ise ("biraz, azıcık, birkaç, epey, öteye"): sayı uydurulmaz, ajan miktarı sorar. Gerekçe: bu ifadeler bilgi taşır, varsayılan değer yanlış büyüklükte hareket üretir (ID:65 tam olarak buydu).
- Held-out'ta bu kural 5 senaryoyla sınanır (biraz, azıcık, birkaç, epey ve nesnesiz "biraz").

**Referans çerçevesi.** "Sağ / sol / ileri" **dünya eksenine** göredir: sağ = +X, ileri = +Z, yukarı = +Y. Kamera ya da nesne yönelimine göre değildir. Bunu yöntem bölümünde açıkça yaz, sınırlılıklara da ekle.

## 3. Rapora yazılacak düzeltmeler (ara rapor <-> kod uyumsuzlukları)

### 3.1 Terimler
- "Uçtan uca" yalnızca **Unity'de yürütülen** testler için kullanılır. Sınıflandırma/JSON testi için "LLM çıktı doğruluğu" denir. Özet'teki "uçtan uca parametre denetimi" ifadesini değiştir.
- "Yapılandırılmış çıktı (structured output)" yalnızca eski 75'lik betik için; güncel ajan **yerel fonksiyon çağırma** kullanır (bkz. LITERATURE.md, bölüm B). Tablo 3'teki "katı JSON şema zorunluluğu" ifadesi `response_mime_type` için fazla iddialıdır; düzelt.
- "bitirme tezi" / "ara rapor": final sürümde tek terim kullan.

### 3.2 Sayısal tutarsızlıklar
- Diyalog belleği: raporda "6 tur / 6 mesaj", `app.py` ve `test_runner.py` **son 8 mesaj** (4 kullanıcı-ajan çifti) saklar. Final değer 8 mesaj olarak yazılmalı. (`server.py` eski sürümde 6 kalmış; yalnızca tarihçe olarak anılır.)
- Sahne: ara rapor 4 nesne diyor, final deneyler **11 nesneli** sahnede (`mock_scene.json`: küp x2, küre, silindir, iki masa, iki sandalye, iki kapı, kamyonet). Eski 75'lik sonuçlar 4 nesneli sahne içindir; ikisini karıştırma.
- Model adı: rapor `gemini-3.8-flash` yazıyor ve hoca doğrulayamadı. Koşucu API'nin bildirdiği `model_version` değerini raporun başına yazar; tam etiketi oradan al. Python, google-genai sürümü ve işletim sistemi de otomatik yazılır. Unity sürümünü ve donanımı (CPU/GPU/RAM) elle ekle.
- `temperature`: güncel hat 0.0 kullanır, `server.py` varsayılanı kullanır. Raporda yalnızca güncel hattı anlat.
- Şekil 3 başlığı "60 Senaryo", gerçekte 75; metin "Şekil 2'de" diyor, altyazı Şekil 3; çizelge dizini sayfa numaraları; Ek C "1. hafta" -> 5. hafta; "Accuary", "Presicion", "Reject_command", "Tablo 6'de" -> "Tablo 6'da"; sayfa 18'deki başıboş noktalar.
- Özet/Abstract 200-250 kelimeye insin; dosya adları (server.py, WebSocketClient.cs) gövdeye taşınsın.
- Eksik ön sayfalar: onay sayfası, etik/beyan, teşekkür, simgeler ve kısaltmalar listesi.
- Ekler: tam sistem prompt'u (`build_system_instruction` çıktısı), JSON şemaları (`TOOL_SPECS`, Pydantic modelleri), örnek girdi/çıktı, karar akışı diyagramı.

### 3.3 Hata maliyeti tartışması (K8 için taslak)
"Hatalar eşit maliyetli değildir. Uygulanmaması gereken bir komutun eyleme dönüşmesi (belirsiz komutta yanlış nesnenin hareket etmesi, sabit nesneye hareket verilmesi, engelin görmezden gelinmesi) **güvensiz** sonuç üretir ve sahne durumunu bozar. Buna karşılık eyleme geçilebilecek bir komutta soru sorulması ya da komutun reddedilmesi yalnızca etkileşimi yavaşlatır. Bu nedenle iki hata türü ayrı raporlanmıştır: güvensiz-action oranı [ ] (GA [ ]) ve gereksiz engelleme oranı [ ] (GA [ ]). Çözücü katmanı kapatıldığında (`no_guard`) güvensiz-action oranı [ ] değerine çıkmıştır; bu, deterministik doğrulama katmanının katkısını gösterir."

### 3.4 ROC-AUC ve güven skorları (K6)
Eski betikte skorlar, modelden "üç sınıf olasılığını toplamı 1 olacak şekilde yaz" denerek **metin olarak** üretilmişti. Bunlar modelin ürettiği sayılardır, kalibre olasılık değildir. Raporda: (a) bu şekilde nasıl üretildiğini yaz, (b) AUC'yi ana başarım ölçütü yapma, (c) "ek analiz" olarak ver, (d) kalibrasyonun ölçülmediğini sınırlılıklara yaz. Ana ölçütler: doğruluk, makro F1, güvensiz-action oranı ve Wilson aralıkları.

### 3.5 Sınırlılıklar bölümü (eklenecek maddeler)
1. Referans çerçevesi dünya eksenlidir; kameraya göre "sağ/sol" desteklenmez.
2. Yalnızca öteleme ilkelleri (taşı, koy, yanına getir, yer değiştir, geri al). Döndürme, tutma, kapı açma, nesne içine koyma yoktur.
3. Çarpışma kutu tabanlıdır (AABB). Küre/silindir üstünde denge ve araç kasası modellenmez ("içine koy" gerekçeli reddedilir).
4. Dar koridorlarda (örn. kamyonet ile beyaz masa/yeşil küre arası) rota bulunamayabilir; bu durum gerekçeli ret olarak raporlanır.
5. Geri alma döngülerinde yalnızca iki nesnelik karşılıklı işgal takasla çözülür.
6. Tek sahne ailesi (11 nesne) ve elle yazılmış veri seti. Genelleme iddiası yoktur.
7. Bulut API bağımlılığı: gizlilik (komutlar Google'a gider), maliyet (token), gecikme ve kota.
8. Güven skoru kalibrasyonu ölçülmedi.
9. Etiketler tek kişi tarafından yazıldı; semantik değerlendirme için iki puanlayıcı ve kappa [ ].
10. Sahne bellek ve diyalog belleği düz metin penceresidir (rol ayrımı yok).

## 4. Unity'li uçtan uca alt küme protokolü (K4)
1. Held-out'tan 20-30 `action` ve `collision` senaryosu seç (kategori başına eşit).
2. Her senaryoda Unity'yi yeniden Play'e al (temiz sahne), komutu `app.py` üzerinden ver.
3. Komuttan sonra Unity'deki gerçek konumları `live_scene_snapshot.json` ile kaydet.
4. Beklenen son konumla farkı hesapla (tolerans 0.03 birim) ve "Unity'de yürütme başarısı" olarak tabloya yaz.
5. Ekran görüntüsü / kısa video ekle. Bu kısım "uçtan uca" etiketini hak eder.
6. `[Sync]` satırlarından tahmini süre ve gerçek senkron süresini topla (WebSocket gecikmesi için).

## 5. Semantik tutarlılık rubriği (K7)
Her ask_user ve reject_command yanıtı iki kişi tarafından 0/1/2 ile puanlanır:
- **Ask_user:** (2) belirsizliği doğru adlandırır ve seçenekleri sıralar; (1) soru sorar ama seçenek ya da neden eksik; (0) yanlış/alakasız soru.
- **Reject_command:** (2) doğru gerekçe + varsa alternatif; (1) doğru karar, gerekçe genel; (0) yanlış gerekçe.
Raporlanacaklar: ortalama puan, "2 alan oran", Cohen kappa (ağırlıklı), 5-10 örnek yanıtın tablosu. Puanlayıcı sayısı ve talimat metni ekte verilir.

## 6. Çalıştırma sırası (özet)
```
python test_offline.py                       # 84/84
python validate_dataset.py heldout_dataset.json   # etiket tutarlılığı (API yok)
python test_runner.py                        # dev, tek koşum: son hata düzeltmeleri
python freeze_manifest.py                    # DONDUR, FREEZE.json'u commit et
python test_runner.py --dataset heldout_dataset.json --repeats 3
python test_runner.py --dataset heldout_dataset.json --ablation no_scene  --repeats 3
python test_runner.py --dataset heldout_dataset.json --ablation no_memory --repeats 3
python test_runner.py --dataset heldout_dataset.json --ablation no_guard  --repeats 3
python test_runner.py --dataset heldout_dataset.json --ablation keyword
python compare_runs.py evaluation/results_heldout_none_*.json evaluation/results_heldout_no_scene_*.json ...
```
Her koşum `evaluation/` içinde `results_*.json` ve `report_*.md` üretir. API anahtarı yalnızca `GEMINI_API_KEY` ortam değişkeninden okunur.

Kota notu: 176 senaryo x 3 tekrar x 5 koşum çok sayıda API çağrısıdır. Önce tek tekrarla dene, kota/maliyet uygunsa `--repeats 3` kullan. `--sleep` ile hız sınırına uy.

## 7. Dürüstlük notları (raporda belirtilmeli)
- Held-out kümesi, dev kümesini ve sistemin tasarımını bilen aynı kişi tarafından yazılmıştır. Sızıntıyı tamamen sıfırlamaz; sistem prompt'u dondurulduktan sonra ilk kez çalıştırılır.
- Etiket tutarlılığı (`validate_dataset.py`) fiziksel olarak mümkün/imkânsız beklentileri çözücüyle doğrular; "bu komut gerçekten belirsiz mi" gibi semantik etiketler elle gözden geçirilmiştir.
- Anahtar kelime baseline'ı dev komutları incelenerek bir kez düzeltilmiştir; held-out sonuçlarına bakılarak ayarlanmamıştır.
- Prompt'a bu turda "belirsiz niceleyici" kuralı eklenmiştir; held-out çalıştırılmadan önce yapılmıştır.
