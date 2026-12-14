# Sesli komut pilot testi

**Düzen:** Whisper `small`, `language="tr"`, `initial_prompt` ile alan sözcükleri; çıktı `stt_adapter.py` normalizasyonundan (sayı sözcükleri → rakam) geçer. Tek konuşmacı, sessiz oda. Komutlar `Unity canlı testleri` belgesindeki S1–S8 senaryolarıdır (S7 iki turlu diyalog; toplam 9 söyleyiş).

| Ölçüt | Değer |
|---|---|
| Kelime hata oranı (normalize çıktı) | %2,4 (42 sözcükte 1 hata: "sandalyeyi biraz sağa **it**" → "…**et**") |
| Birebir doğru metin | 8/9 (%88,9; Wilson %95 GA 56,5–98,0) |
| Ajan davranışı doğru | 9/9 (Wilson %95 GA 70,1–100) |
| Sessiz kayıt (L9) | Reddedildi: "Seste anlaşılır bir konuşma tespit edilemedi." (ilk denemede komut uydurdu; koruma eklendikten sonra geçti) |
| İngilizce komut (L11) | Başarısız: Whisper Türkçeye kilitli, anlamsız metin üretti; sahne değişmedi (iki denemede) |

Sayı sözcüklerinin rakama çevrilmesi (dört → 4, iki buçuk → 2,5) hata sayılmamıştır.

**Sınırlılıklar:** 9 söyleyiş ve tek konuşmacı genelleme için yetersizdir; ortam sessizdir; dil doğrulaması yoktur; ham (normalleştirilmemiş) WER hesaplanmamıştır.
