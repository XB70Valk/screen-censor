"""Score a folder of test images the way the app would see them on screen.

    .venv\\Scripts\\python tools\\eval_folder.py test_images\\clothed_butts [--label BUTTOCKS_COVERED]

Each image is placed on a 2560x1440 screen at three sizes (full height, half, quarter) and run
through the same scans as the app (whole screen + tiles + small tiles, from config.toml's
`scan`). For one label it prints the best score each scan found, per image and size, so you can
see where a threshold would fall, then CENSOR / - : what the app would decide (strictness from
config.toml, "clothed butts" switched on, cross-scale check included). File names say what's
expected:
  butt_*  / files in a "clothed_butt" folder   -> should be found
  no_*                                          -> should not
  anything else                                 -> unknown (scores shown, not counted)
Only numbers are printed: images are never shown or saved.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from censor import config  # noqa: E402
from censor.decide import select  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402

SCREEN_W, SCREEN_H = 2560, 1440
SIZES = {"full": 1.0, "half": 0.5, "quarter": 0.25}


def expected(path: Path) -> str:
    name = path.stem.lower()
    if name.startswith("butt_") or path.parent.name.lower() == "clothed_butt":
        return "yes"
    if name.startswith("no_"):
        return "no"
    return "?"


def on_screen(img: np.ndarray, share: float) -> tuple[np.ndarray, tuple]:
    """The image placed on a grey screen, `share` of the screen's height tall."""
    h = max(16, int(SCREEN_H * share))
    w = int(img.shape[1] * h / img.shape[0])
    if w > SCREEN_W:
        w, h = SCREEN_W, int(img.shape[0] * SCREEN_W / img.shape[1])
    small = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
    screen = np.full((SCREEN_H, SCREEN_W, 3), 40, np.uint8)
    x, y = (SCREEN_W - w) // 3, (SCREEN_H - h) // 2
    screen[y:y + h, x:x + w] = small
    return screen, (x, y, w, h)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--label", default=config.CLOTHED_BUTT)
    ap.add_argument("--model", help="model file to try instead of config.toml's, e.g. models/640m.onnx")
    ap.add_argument("--resolution", type=int, help="its input size (640 for 640m)")
    args = ap.parse_args()

    cfg = config.load()
    n = cfg["nsfw"]
    n["clothed_butts"] = True
    labels = config.active_labels(cfg, False)
    scans = n["tile_rows"] + ([n["fine_rows"]] if n["fine_rows"] else [])
    det = NsfwDetector(config.resolve_path(args.model) if args.model else n["model_path"],
                       args.resolution or n["resolution"], n["use_gpu"], n["threads"], n["gpu_device"],
                       wide=n["wide_active"] and not args.model)
    n["resolution"], n["wide_active"] = det.resolution, det.wide
    names = {0: "whole"} | {r: f"{r}-row" for r in scans if r}
    files = sorted(p for p in Path(args.folder).rglob("*")
                   if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
    print(f"{args.label}: best score per scan ({', '.join(names[r] for r in scans)}), "
          f"image at {' / '.join(SIZES)} screen height; '-' = not found\n")
    print(f"{'image':44} exp  " + "   ".join(f"{s:^{6 * len(scans) + 7}}" for s in SIZES))
    tally = {"yes": [0, 0], "no": [0, 0]}
    for p in files:
        img = cv2.imdecode(np.fromfile(str(p), np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            continue
        cells = []
        for share in SIZES.values():
            screen, (x, y, w, h) = on_screen(img, share)
            best = {r: 0.0 for r in scans}
            dets = det.detect(screen, scans, merge=False)
            inside = lambda d: x <= d.rect[0] + d.rect[2] / 2 <= x + w and y <= d.rect[1] + d.rect[3] / 2 <= y + h
            for d in dets:
                if d.label == args.label and inside(d):
                    best[d.rows] = max(best[d.rows], d.score)
            hit = any(d.label == args.label and inside(d)
                      for d in select(dets, labels, n, SCREEN_W, SCREEN_H, scans))
            if expected(p) in tally:
                tally[expected(p)][0] += hit
                tally[expected(p)][1] += 1
            cells.append(" ".join(f"{best[r]:.2f}" if best[r] else "  - " for r in scans)
                         + (" CENSOR" if hit else "      -"))
        print(f"{p.name[:44]:44} {expected(p):3}  " + "   ".join(cells))
    y, nn = tally["yes"], tally["no"]
    print(f"\nshould be censored: {y[0]}/{y[1]} image-sizes censored;  "
          f"should not: {nn[0]}/{nn[1]} censored (false alarms)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
