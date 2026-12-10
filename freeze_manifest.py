"""
freeze_manifest.py
==================
Prompt / çözücü / veri seti dondurma kaydı (veri sızıntısı eleştirisine karşı).

Akış:
  1. Geliştirme (dev) kümesi üzerinde prompt ve kod son haline getirilir.
  2. `python freeze_manifest.py`  ->  FREEZE.json yazılır (output_guard.py, stt_adapter.py, scene_engine.py,
     mock_scene.json, her iki veri setinin sha256 özeti + tarih). FREEZE.json'u ve ilgili commit'i raporda belirtin.
  3. Bundan sonra heldout_dataset.json koşulur. Koşucu, dosyalar donmuş sürümden farklıysa raporun başına uyarı yazar.
  4. Held-out sonuçlarına bakıp prompt'u DEĞİŞTİRMEYİN. Değişirse yeni bir held-out kümesi gerekir; bunu raporda
     "ikinci tur" olarak açıkça belirtin.

Kullanım:
    python freeze_manifest.py            # dondur (FREEZE.json yaz)
    python freeze_manifest.py --check    # şu anki dosyalar donmuş sürümle aynı mı?
"""
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
CODE_FILES = ["output_guard.py", "scene_engine.py", "stt_adapter.py", "mock_scene.json"]
DATASETS = ["test_dataset.json", "heldout_dataset.json"]


def sha12(path: str) -> str:
    try:
        with open(os.path.join(HERE, path), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return "yok"


def git_commit() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "git yok"
    except Exception:
        return "git yok"


def current() -> dict:
    return {
        "frozen_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "git_commit": git_commit(),
        "output_guard_sha256_12": sha12("output_guard.py"),
        "files": {f: sha12(f) for f in CODE_FILES},
        "datasets": {d: sha12(d) for d in DATASETS},
        "not": "Bu kayıttan sonra heldout_dataset.json sonuçlarına bakılarak prompt değiştirilmemelidir.",
    }


def main() -> None:
    path = os.path.join(HERE, "FREEZE.json")
    if "--check" in sys.argv:
        if not os.path.exists(path):
            print("FREEZE.json yok.")
            sys.exit(1)
        with open(path, "r", encoding="utf-8") as f:
            frozen = json.load(f)
        cur = current()
        diffs = [f"{k}: {frozen['files'].get(k)} -> {v}" for k, v in cur["files"].items() if frozen["files"].get(k) != v]
        diffs += [f"{k}: {frozen['datasets'].get(k)} -> {v}" for k, v in cur["datasets"].items() if frozen["datasets"].get(k) != v]
        if diffs:
            print("⚠ Donmuş sürümden farklı:\n  " + "\n  ".join(diffs))
            sys.exit(1)
        print(f"✓ Donmuş sürümle aynı ({frozen['frozen_at']}, commit {frozen['git_commit']}).")
        return
    data = current()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("FREEZE.json yazıldı:")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
