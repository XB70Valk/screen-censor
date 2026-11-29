"""See what the detector finds on your screen right now, and compare detection modes.

Leave the thing you want to test (e.g. a harmless beach photo) open, then run:

    .venv\\Scripts\\python tools\\debug_screen.py              (every monitor)
    .venv\\Scripts\\python tools\\debug_screen.py --monitor 3
    .venv\\Scripts\\python tools\\debug_screen.py --save       (also write output\\screen_<n>.png with boxes)

Prints labels, scores and timings only. Nothing leaves your PC.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from censor import config  # noqa: E402
from censor.capture import Grabber, list_monitors  # noqa: E402
from censor.decide import select  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--monitor", type=int, help="monitor number (default: all)")
    ap.add_argument("--save", action="store_true", help="save annotated screenshots to output\\")
    args = ap.parse_args()

    cfg = config.load()
    n = cfg["nsfw"]
    model = n["model_path"]
    current = NsfwDetector(model, n["resolution"], n["use_gpu"], n["threads"], n["gpu_device"])
    det320 = NsfwDetector("", 320, n["use_gpu"], n["threads"], n["gpu_device"])
    modes = [
        (f"YOUR SETTINGS (scan {n['scan']})", current,
         n["tile_rows"] + ([n["fine_rows"]] if n["fine_rows"] else [])),
        ("320n whole screen", det320, 0),
        ("320n tiles, 1 row", det320, 1),
        ("320n tiles, 2 rows", det320, 2),
    ]
    m640 = config.resolve_path("models/640m.onnx")
    if Path(m640).exists():
        det640 = NsfwDetector(m640, 640, n["use_gpu"], n["threads"], n["gpu_device"])
        modes += [("640m whole screen", det640, 0), ("640m tiles, 1 row", det640, 1)]
    print(f"Detector device: {current.device}")
    labels = config.active_labels(cfg, True)
    print(f"Counting as 'censor' (test mode on): label in test-mode list and score >= "
          f"{n['min_score']} (whole screen) / {n['tile_min_score']} (tiles) / "
          f"{n['fine_min_score']} (small-content tiles)\n")

    mons = list(enumerate(list_monitors()))[1:]
    if args.monitor:
        mons = [m for m in mons if m[0] == args.monitor]
    for index, mon in mons:
        g = Grabber(mon)
        frame = g.grab()
        g.close()
        tag = " (primary)" if mon.get("is_primary") else ""
        print(f"=== monitor {index}{tag}: {mon['width']}x{mon['height']}")
        for name, det, rows in modes:
            det.detect(frame, rows)  # warm-up
            t = time.perf_counter()
            dets = det.detect(frame, rows)
            ms = (time.perf_counter() - t) * 1000
            if det is current:  # exactly the app's decision, including the cross-scale check
                h_, w_ = frame.shape[:2]
                dets = det.detect(frame, rows, merge=False)
                hits = select(dets, labels, n, w_, h_, rows)
            else:
                hits = [d for d in dets if d.label in labels and d.score >= config.threshold_for(n, d.rows, d.label)]
            print(f"  {name:36} {ms:5.0f} ms  censor {len(hits)}  | "
                  + (", ".join(f"{d.label} {d.score:.2f}" for d in sorted(dets, key=lambda d: -d.score))
                     or "nothing found"))
            if args.save and det is current:
                out = frame.copy()
                for d in dets:
                    x, y, w, h = d.rect
                    color = (0, 0, 255) if d in hits else (160, 160, 160)
                    cv2.rectangle(out, (x, y), (x + w, y + h), color, 2)
                    cv2.putText(out, f"{d.label} {d.score:.2f}", (x, max(12, y - 4)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
                (ROOT / "output").mkdir(exist_ok=True)
                cv2.imencode(".png", out)[1].tofile(str(ROOT / "output" / f"screen_{index}.png"))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
