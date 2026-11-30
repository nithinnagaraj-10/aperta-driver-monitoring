"""
Download the two pretrained MediaPipe models into models/.

    python scripts/download_models.py

* face_landmarker.task  - MediaPipe Face Landmarker bundle (BlazeFace detector +
  Face Mesh V2 478-point landmarks + blendshapes). Published by Google; see the
  model cards linked in docs/MODELS.md.
* efficientdet_lite0.tflite - MediaPipe Object Detector, EfficientDet-Lite0
  trained on COCO (80 classes, includes "cell phone"). Optional: the app runs
  without it and reports phone detection as unavailable.

URLs verified against https://ai.google.dev/edge/mediapipe/solutions/vision/
in October 2026. If Google moves them, download manually from those pages and
place the files in models/ with the same names.
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"

MODELS = {
    "face_landmarker.task":
        "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task",
    "efficientdet_lite0.tflite":
        "https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float16/latest/efficientdet_lite0.tflite",
}


def download(name: str, url: str, force: bool = False) -> bool:
    dest = MODELS_DIR / name
    if dest.exists() and dest.stat().st_size > 100_000 and not force:
        print(f"[skip] {name} already present ({dest.stat().st_size / 1e6:.1f} MB)")
        return True
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"[get ] {name}\n       {url}")
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, open(tmp, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while chunk := resp.read(1 << 16):
                out.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r       {done / 1e6:5.1f} / {total / 1e6:.1f} MB", end="", flush=True)
        print()
        if tmp.stat().st_size < 100_000:
            raise IOError("downloaded file is suspiciously small")
        tmp.replace(dest)
        print(f"[ ok ] saved to {dest}")
        return True
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        print(f"[FAIL] {name}: {exc}")
        return False


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    force = "--force" in sys.argv
    results = [download(n, u, force) for n, u in MODELS.items()]
    if not results[0]:
        print("\nThe face model is required. Download it manually from\n"
              "https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker\n"
              f"and save it as {MODELS_DIR / 'face_landmarker.task'}")
        return 1
    if not results[1]:
        print("\nPhone model missing: the app will run with phone detection disabled.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
