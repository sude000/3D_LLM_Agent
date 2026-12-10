# Literatür Taraması ve Hoca Eleştirilerine Eşleme

Bu dosya, ara rapora eklenecek "İlgili Çalışmalar" bölümünün kaynak listesidir. Her kaynağın yanında
(1) bu projede neyi desteklediği, (2) hocanın hangi eleştirisini kapattığı ve (3) künyenin doğrulama durumu yazılıdır.

**Doğrulama durumu açıklaması**
- **Doğrulandı:** Başlık, yazarlar ve yayın yeri bu oturumda arXiv / PMLR / ACL Anthology sayfasından okundu.
- **Künye teyidi gerekli:** Başlığın ve yayın yerinin varlığı arama sonuçlarında görüldü; yazar listesi ya da cilt/sayfa
  bilgisi sayfadan okunmadı. Rapora yazmadan önce yayıncı sayfasından teyit edin (özellikle yazar sırası ve sayfa numaraları).

## A. Dil modeliyle robot / ajan eylemi (kilit çalışmalar)

| # | Kaynak | Durum | Bu projede nerede kullanılır |
|---|---|---|---|
| 1 | Ichter, B., Brohan, A., Chebotar, Y., Finn, C., Hausman, K., vd. (2023). *Do As I Can, Not As I Say: Grounding Language in Robotic Affordances* (SayCan). CoRL 2022, PMLR 205:287-318. | Doğrulandı | **Yalnızca** "dil modelinin önerisi, ortamın yapabilirliği (affordance) ile zemine oturtulur" fikri için. Bizde karşılığı: sabit nesne, sığma, sınır ve çarpışma denetimleri. Reddetme mekanizmasının dayanağı olarak **gösterilmez** (hocanın eleştirisi). |
| 2 | Huang, W., Xia, F., Xiao, T., Chan, H., Liang, J., vd. (2023). *Inner Monologue: Embodied Reasoning through Planning with Language Models*. CoRL 2022, PMLR 205:1769-1782. | Doğrulandı | Ortam geri bildirimi ile döngü: sahne durumu senkronu, çarpışma/rota geri bildirimi, çözücü hatasının modele geri verilmesi (self-healing). |
| 3 | Liang, J., Huang, W., Xia, F., Xu, P., Hausman, K., Ichter, B., Florence, P., Zeng, A. *Code as Policies: Language Model Programs for Embodied Control*. arXiv:2209.07753 (ICRA 2023 olarak yayımlandı; yayıncı kaydından teyit edin). | Yazarlar ve arXiv kaydı doğrulandı | "Model sembolik karar üretir, hesabı kod yapar" ilkesi: LLM koordinat hesaplamaz, deterministik çözücü hesaplar. |
| 4 | Huang, W., Wang, C., Zhang, R., Li, Y., Wu, J., Fei-Fei, L. (2023). *VoxPoser: Composable 3D Value Maps for Robotic Manipulation with Language Models*. CoRL 2023, PMLR 229:540-562. | Doğrulandı | Dilden 3B uzamsal kısıt çıkarımı; bizde yön/yüzey/ara konum ilkelleri (move_next_to, place_between). |
| 5 | Ren, A. Z., Dixit, A., Bodrova, A., Singh, S., Tu, S., Brown, N., Xu, P., Takayama, L., Xia, F., Varley, J., Xu, Z., Sadigh, D., Zeng, A., Majumdar, A. (2023). *Robots That Ask For Help: Uncertainty Alignment for Large Language Model Planners* (KnowNo). CoRL 2023, PMLR 229. | Doğrulandı | **ask_user mekanizmasının asıl dayanağı:** model belirsizken yardım ister. Hocanın "güven skorları uydurma" ve "soru sorma vs. eyleme geçme maliyeti" eleştirilerine cevap için: KnowNo güveni model olasılıklarıyla ve konformal tahminle kalibre eder; bizim metnin içinden sorulan skorlar kalibre değildir (bkz. rapor güncelleme dosyası). |
| 6 | Yao, S. vd. (2023). *ReAct: Synergizing Reasoning and Acting in Language Models*. ICLR 2023. | Künye teyidi gerekli | Akıl yürütme + eylem birleşimi, araç çağırma bağlamı. |
| 7 | Wang, G. vd. *Voyager: An Open-Ended Embodied Agent with Large Language Models*. arXiv:2305.16291 (TMLR 2024 listesi gözlendi). | Künye teyidi gerekli | Ortam geri bildirimiyle yinelemeli düzeltme; ancak bizim sistem açık uçlu beceri öğrenmez (sınırlılık). |
| 8 | Singh, I. vd. (2023). *ProgPrompt: Generating Situated Robot Task Plans using Large Language Models*. ICRA 2023 / Autonomous Robots, doi:10.1007/s10514-023-10135-3. | Künye teyidi gerekli | Sahne nesnelerini prompt'a koyarak durumlu planlama; bizim sahne→prompt enjeksiyonunun öncülü. |
| 9 | Wu, J. vd. (2023). *TidyBot: Personalized Robot Assistance with Large Language Models*. Autonomous Robots, doi:10.1007/s10514-023-10139-z (arXiv:2305.05658). | Künye teyidi gerekli | **Yalnızca** kullanıcı tercihlerinin genellenmesi (kişiselleştirme). Belirsizlik giderme, renk algılama ve diyalog belleği için dayanak olarak **gösterilmez** (hocanın eleştirisi). |
| 10 | Yang, J. vd. (2023). *LLM-Grounder: Open-Vocabulary 3D Visual Grounding with Large Language Model as an Agent*. arXiv:2309.12311. | Başlık doğrulandı, yazar/venue teyidi gerekli | Metinden 3B sahnede nesne bulma (grounding); bizde renk/tür ile hedef nesne eşleştirme. |

## B. Araç / fonksiyon çağırma

| # | Kaynak | Durum | Kullanım |
|---|---|---|---|
| 11 | Schick, T. vd. (2023). *Toolformer: Language Models Can Teach Themselves to Use Tools*. NeurIPS 2023. | Künye teyidi gerekli | Araç çağırma kavramının temeli. |
| 12 | Patil, S. G. vd. (2024). *Gorilla: Large Language Model Connected with Massive APIs*. NeurIPS 2024 (arXiv:2305.15334). | Künye teyidi gerekli | API/fonksiyon çağrısı doğruluğu ve halüsinasyon (var olmayan fonksiyon/argüman) sorunu. |

**Kavram düzeltmesi (hoca: "structured output ≠ function calling").** İki ayrı hat vardır:
- *Eski değerlendirme betikleri (`evaluation/evaluate_*.py`)* `response_mime_type="application/json"` ile serbest JSON üretir. Bu **yapılandırılmış çıktı**dır, araç çağırma değildir.
- *Güncel ajan (`app.py` + `output_guard.py`)* Gemini'nin **yerel fonksiyon çağırma** özelliğini kullanır (`FunctionDeclaration` şemaları, `mode=ANY`, otomatik çağırma kapalı). Fonksiyon argümanları sonradan Pydantic ile doğrulanır. Raporda yalnızca bu hat için "araç çağırma" denir; 75 senaryolu eski sonuçlar için "yapılandırılmış JSON çıktı" denir.

## C. Konuşma tanıma ve Türkçe

| # | Kaynak | Durum | Kullanım |
|---|---|---|---|
| 13 | Radford, A., Kim, J. W., Xu, T., Brockman, G., McLeavey, C., Sutskever, I. (2023). *Robust Speech Recognition via Large-Scale Weak Supervision*. ICML 2023, PMLR 202:28492-28518. | Doğrulandı | Whisper STT modülünün orijinal makalesi (hocanın istediği). |
| 14 | Yüksel, A., Köksal, A., Şenel, L. K., Korhonen, A., Schütze, H. (2024). *TurkishMMLU: Measuring Massive Multitask Language Understanding in Turkish*. Findings of EMNLP 2024, s. 7035-7055. | Doğrulandı (ACL Anthology sayfasında soyadlar ASCII yazılmış; makale PDF'inden teyit edin) | Türkçe LLM değerlendirmesinin genel bağlamı. **İddia sınırı:** Bu çalışma gömülü ajan komutlarını değil genel bilgi/anlayışı ölçer. "Türkçe gömülü ajan komut kıyası yoktur" gibi kesin bir ifade yerine "taradığımız kaynaklarda Türkçe doğal dil ile 3B ortam komutu için hazır bir kıyas bulamadık" yazın. |

## D. Değerlendirme yöntemi

| # | Kaynak | Durum | Kullanım |
|---|---|---|---|
| 15 | Miller, E. (2024). *Adding Error Bars to Evals: A Statistical Approach to Language Model Evaluations*. arXiv:2411.00640. | Doğrulandı | Küçük kıyaslarda güven aralığı, eşleştirilmiş karşılaştırma ve tekrarlı koşum gerekçesi (hocanın "72/75 ile 69/75 ayırt edilemez" eleştirisi). |
| 16 | Wilson, E. B. (1927). Probable inference, the law of succession, and statistical inference. *Journal of the American Statistical Association*, 22(158), 209-212. | Klasik; künye teyidi gerekli | Oranlar için Wilson aralığı (`eval_stats.py`). |
| 17 | Guo, C., Pleiss, G., Sun, Y., Weinberger, K. Q. (2017). *On Calibration of Modern Neural Networks*. ICML 2017. | Teyit edilmedi (hafızadan) | Olasılık kalibrasyonu kavramı: ROC-AUC kalibrasyonu ölçmez. |
| 18 | Kadavath, S. vd. (2022). *Language Models (Mostly) Know What They Know*. arXiv:2207.05221. | Teyit edilmedi (hafızadan) | Dil modelinin kendi güvenini bildirmesinin sınırları. |

## E. Atıf düzeltme listesi (ara rapordan)

1. **[3] TidyBot** yalnızca kişiselleştirme cümlesinde kalsın. Belirsizlik giderme için KnowNo (#5), diyalog belleği için doğrudan sistem tasarımı (kaynak gerekmez), renk algılama için kendi yöntem anlatımı kullanılsın.
2. **[1] SayCan** reddetme için dayanak olmasın. Affordance/zemine oturtma cümlesinde kalsın. Reddetme için gerekçe: sistem tasarımı + KnowNo'nun "yardım iste / eyleme geçme" ayrımı.
3. **4.1'deki "50-100 senaryo standart ölçüttür" cümlesi silinsin.** Bu makalelerde böyle bir iddia yoktur. Yerine: "Senaryo sayısı, güven aralığının genişliğini belirler (Wilson). Bu çalışmada geliştirme + held-out birlikte N senaryo, %95 aralık yarı genişliği yaklaşık ±X puan" yazın (N ve X sonuçlardan hesaplanır).
4. **Kendi veri setiniz için atıf verilmesin.** "Veri seti bu çalışma kapsamında yazılmıştır" denir.
5. Dokümantasyon kaynaklarını (Gemini API, Unity) ayrı bir "Yazılım ve belgeler" altbaşlığına alın; literatür sayısını bunlarla şişirmeyin.

## F. Önerilen "İlgili Çalışmalar" bölüm iskeleti (taslak)

1. *Dil modelleriyle gömülü eylem planlama:* SayCan, Inner Monologue, Code as Policies, ProgPrompt, VoxPoser. Ortak nokta: dil modeli üst düzey karar verir, ortam zemin bilgisi ve geri bildirim sağlar. Bu çalışma: karar + deterministik fizik çözücüsü ayrımı.
2. *Belirsizlik ve yardım isteme:* KnowNo. Bu çalışma: kural tabanlı çok sınıflı (action / ask_user / reject) karar, güven skorsuz; kalibrasyon sınırlılık olarak belirtilir.
3. *Araç çağırma:* Toolformer, Gorilla, ReAct. Bu çalışma: Gemini yerel fonksiyon çağırma + Pydantic doğrulama + retry.
4. *3B sahne dayandırma:* LLM-Grounder, VoxPoser. Bu çalışma: sınırlı nesne kümesi, AABB çarpışma, A* rota.
5. *Konuşma ve Türkçe:* Whisper, TurkishMMLU. Bu çalışma: Whisper + Türkçe normalizasyon hattı.
6. *Değerlendirme metodolojisi:* Miller (2024), Wilson aralığı.
