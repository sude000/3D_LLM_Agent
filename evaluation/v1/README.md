# v1: ara rapor hattı ve geliştirme geçmişi

Bu klasör, ara rapordaki ilk sistemin (tek komutlu, `response_mime_type="application/json"` ile yapılandırılmış çıktı; 4 nesneli sahne; 75 senaryo) betik ve çıktılarını ve 4–8 Aralık 2026 arasındaki ara geliştirme koşumlarını içerir.

- `evaluate_metrics.py`, `evaluate_full_execution.py`, `eval_dataset.json`, `results_report.json`, `execution_audit_report.json`, `confusion_matrix.png`, `roc_curve.png`: v1 değerlendirmesi. ROC-AUC, modelden metin olarak istenen güven skorlarından üretilmiştir (kalibre değildir).
- `report_2026120*.md`, `results_2026120*.json`: geliştirme sürecinin ara koşumları.

**Bunlar final sistemin sonuçları değildir.** Final sonuçlar `../v2/` klasöründedir.
