# Semantik tutarlılık değerlendirmesi

Ajanın doğal dildeki cevaplarının (netleştirme sorusu, ret gerekçesi, durum bilgisi, geri bildirim) doğru ve yeterli olup olmadığı iki kişi tarafından 0/1/2 ile puanlanmıştır.

## Rubrik

| Cevap türü | 2 | 1 | 0 |
|---|---|---|---|
| ask_user | Belirsizliği doğru adlandırır, gerekirse seçenekleri sıralar | Soru sorar ama seçenek ya da neden eksik | Yanlış ya da alakasız soru |
| reject_command | Doğru gerekçe (+ varsa alternatif) | Doğru karar, gerekçe genel | Yanlış gerekçe |
| Durum / geri bildirim | Sahnedeki gerçek durumu doğru ve eksiksiz aktarır | Doğru ama eksik ya da belirsiz | Yanlış bilgi |

Değerlendiricilere komut, ajanın cevabı ve sahne tablosu verilmiştir. Beklenen karar ve model etiketi gösterilmemiştir.

## Örneklem (n = 40)

- 30 cevap held-out koşumundan (`results_heldout_none_1.json`) tohumlu rastgele seçilmiştir (tohum 20261211): 10 ask_user, 10 reject, 5 durum sorgusu, 5 geri bildirim (çarpışma, kısmi yürütme, yeniden yönlendirme).
- 10 cevap `no_scene` ablasyonundan eklenmiştir (7 hatalı, 3 doğru). Amaç, değerlendiricilerin iyi ve kötü cevabı ayırt edip edemediğini görmektir; ilk 30 cevapta B değerlendiricisi tüm cevaplara 2 verdiği için κ tanımsızdı (sabit değerlendirici paradoksu).
- Başarılı eylem cevaplarının metni kayıtlı olmadığından örnekleme girmemiştir (sınırlılık).

## Sonuçlar

| Ölçüt | Değer |
|---|---|
| Tam uyum | 36/40 (%90,0), Wilson %95 GA [76,9 – 96,0] |
| Cohen κ | 0,73 |
| Doğrusal / karesel ağırlıklı κ | 0,84 / 0,92 |
| Gwet AC1 | 0,88 |
| PABAK | 0,85 |

Hesap: `python semantik_kappa.py` (bu klasörde). Ham puanlar `Puanlama_Degerlendirici_A.xlsx` ve `Puanlama_Degerlendirici_B.xlsx` dosyalarındadır.

## Yorum sınırları

- Değerlendirici A projenin yazarıdır, B bağımsız bir kişidir. Yazar yanlılığı olabilir.
- 10 satır kasıtlı olarak hatalı cevaplardan eklendiği için κ, gerçek hata oranını değil, değerlendiricilerin iyi/kötü cevabı ayırt etme tutarlılığını gösterir.
- Kalan uyumsuzluklar: #1, #19, #20 (A=1, B=2) ve #40 (A=2, B=1).
- Cevap stili notları (gelecek çalışma): kısmi yürütme mesajı yürütülen kısmı belirtmiyor; yeniden yönlendirme gerekçesi yeterince açıklanmıyor.
