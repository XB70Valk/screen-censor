"""Check our fast detector gives exactly the same results as stock NudeNet, and time both.

    .venv\\Scripts\\python tools\\verify_detector.py path\\to\\photo.jpg [more images...]

Runs on the CPU for both, for each model that is present (320n bundled, models/640m.onnx).
Prints labels/scores/timings only.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nudenet import NudeDetector  # noqa: E402
from censor import config  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402


def load_images(paths):
    images = {}
    for p in paths:
        img = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR)
        images[Path(p).name] = img
        # The same photo small on a 1920x1080 'screen', like a thumbnail.
        for ph in (540, 240):
            pw = int(img.shape[1] * ph / img.shape[0])
            canvas = np.full((1080, 1920, 3), 90, np.uint8)
            canvas[0:ph, 200:200 + pw] = cv2.resize(img, (pw, ph), interpolation=cv2.INTER_AREA)
            images[f"{Path(p).name} @{ph}px"] = canvas
    images["random noise"] = (np.random.default_rng(0).random((1080, 1920, 3)) * 255).astype(np.uint8)
    return images


def timed(fn, img, n=5):
    fn(img)
    t = time.perf_counter()
    for _ in range(n):
        fn(img)
    return (time.perf_counter() - t) / n * 1000


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    images = load_images(sys.argv[1:])
    models = [("320n", "", 320)]
    m640 = config.resolve_path("models/640m.onnx")
    if Path(m640).exists():
        models.append(("640m", m640, 640))

    all_ok = True
    for name, path, res in models:
        stock = NudeDetector(model_path=path or None, inference_resolution=res)
        ours = NsfwDetector(path, res, use_gpu=False, threads=0)  # same threads as stock
        print(f"=== {name}")
        for label, img in images.items():
            a = sorted((d["class"], round(d["score"], 5), tuple(d["box"])) for d in stock.detect(img))
            b = sorted((d.label, round(d.score, 5), d.rect) for d in ours.detect(img))
            same = a == b
            all_ok &= same
            t_stock, t_ours = timed(stock.detect, img), timed(ours.detect, img)
            print(f"  {label:26} {'SAME' if same else 'DIFFERENT'}  {len(a):2} boxes   "
                  f"stock {t_stock:6.1f} ms -> ours {t_ours:6.1f} ms")
            if not same:
                print("    stock:", a, "\n    ours: ", b)
    print("\nALL IDENTICAL" if all_ok else "\nMISMATCH FOUND")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
