"""Run the censor on one image file, so you can test without anything on screen.

Use harmless photos (swimsuits, beach, gym) with --test-mode: they trigger the
*_COVERED / BELLY_EXPOSED labels, which test mode adds to the censor list.

    .venv\\Scripts\\python tools\\test_image.py path\\to\\photo.jpg --test-mode
    .venv\\Scripts\\python tools\\test_image.py screenshot.png --ocr --words "hello,world"

Writes output\\<name>_annotated.png (every box, labelled) and output\\<name>_censored.png.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from censor import config, effects, shapes  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402
from censor.decide import select  # noqa: E402
from censor.regions import merge_touching, pad_and_clip  # noqa: E402


def _same_place(a, b) -> bool:
    """b's centre lies inside a (a duplicate from another scan, merged away)."""
    cx, cy = b.rect[0] + b.rect[2] / 2, b.rect[1] + b.rect[3] / 2
    return a.label == b.label and a.rect[0] <= cx <= a.rect[0] + a.rect[2] and a.rect[1] <= cy <= a.rect[1] + a.rect[3]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--test-mode", action="store_true", help="also censor harmless test labels")
    ap.add_argument("--ocr", action="store_true", help="also run OCR")
    ap.add_argument("--words", help="comma-separated blocked words (overrides config)")
    args = ap.parse_args()

    cfg = config.load()
    n, o = cfg["nsfw"], cfg["overlay"]
    labels = config.active_labels(cfg, args.test_mode or None)

    img = cv2.imdecode(np.fromfile(args.image, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        print(f"Could not read image: {args.image}")
        return 1
    h, w = img.shape[:2]
    annotated, censored = img.copy(), img.copy()
    to_censor = []

    det = NsfwDetector(n["model_path"], n["resolution"], n["use_gpu"], n["threads"],
                       n["gpu_device"], wide=n["wide_active"])
    scales = n["tile_rows"] + ([n["fine_rows"]] if n["fine_rows"] else [])  # main + small-content
    print(f"Image {w}x{h}, model {Path(det.model_path).name} @{n['resolution']}, "
          f"strictness {n['strictness']}, scan {n['scan']} (scales {scales}), on {det.device}")
    print(f"Censoring labels: {', '.join(sorted(labels))}")
    print(f"Score needed: whole screen {n['min_score']}, tiles {n['tile_min_score']}, "
          f"small-content tiles {n['fine_min_score']}\n")
    raw = det.detect(img, scales, merge=False)
    chosen = select(raw, labels, n, w, h, scales)  # the same decision the app makes
    dets = sorted(raw, key=lambda d: -d.score)
    print(f"{'label':28} {'score':>5} {'scan':>6}  {'box (x,y,w,h)':22} action")
    for d in dets:
        need = config.threshold_for(n, d.rows, d.label)
        if d.label not in labels:
            action, color = "ignore (label not in list)", (160, 160, 160)
        elif d.score < need:
            action, color = f"ignore (needs {need})", (0, 200, 255)
        elif any(c.rect == d.rect and c.label == d.label for c in chosen):
            action, color = "CENSOR", (0, 0, 255)
            to_censor.append(d.rect)
        elif not any(_same_place(c, d) for c in chosen):
            action, color = "ignore (coarser scan disagrees)", (0, 160, 255)
        else:
            action, color = "CENSOR (same spot as another box)", (0, 0, 255)
        scan = "whole" if d.rows == 0 else f"{d.rows}rows"
        print(f"{d.label:28} {d.score:5.2f} {scan:>6}  {str(d.rect):22} {action}")
        x, y, bw, bh = d.rect
        cv2.rectangle(annotated, (x, y), (x + bw, y + bh), color, 2)
        cv2.putText(annotated, f"{d.label} {d.score:.2f}", (x, max(12, y - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)
    if not dets:
        print("(no detections)")

    if args.ocr:
        from censor.ocr import TextFinder
        words = args.words.split(",") if args.words else cfg["ocr"]["words"]
        finder = TextFinder(words, cfg["ocr"]["threads"])
        print(f"\nOCR, blocked words: {finder.words}")
        for text, score, rect in finder.read_all(img):
            hit = finder.is_blocked(text)
            print(f"  {'CENSOR' if hit else '      '} {score:.2f} {rect}  {text!r}")
            x, y, bw, bh = rect
            cv2.rectangle(annotated, (x, y), (x + bw, y + bh), (255, 0, 0) if hit else (200, 160, 0), 2)
            if hit:
                to_censor.append(rect)

    geo = config.box_geometry(o)
    padded = [r for r in (pad_and_clip(raw, geo["padding"], w, h, geo["pad_ratio"], geo["shrink"])
                          for raw in to_censor) if r]
    regions = merge_touching(padded) if geo["merge"] else padded
    if o["shape"] == "box":
        for r in regions:
            x, y, bw, bh = r
            censored[y:y + bh, x:x + bw] = effects.apply(img, r, o)
    else:  # curved shapes, exactly as the app draws them
        for rect, mask in shapes.build(regions, padded, w, h, img if o["shape"] == "body" else None):
            shapes.composite(censored, rect, effects.apply(img, rect, o), mask)

    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    stem = Path(args.image).stem
    for suffix, image in (("annotated", annotated), ("censored", censored)):
        path = out_dir / f"{stem}_{suffix}.png"
        cv2.imencode(".png", image)[1].tofile(str(path))
        print(f"\nwrote {path}" if suffix == "annotated" else f"wrote {path}")
    print(f"{len(to_censor)} detection(s) -> {len(regions)} censored block(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
