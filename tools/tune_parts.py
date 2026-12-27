"""Suggest per-body-part scores ([nsfw] part_scores, exposed parts) from your own test images. Numbers only:
nothing is shown or saved, and nothing is uploaded.

    .venv\\Scripts\\python tools\\tune_parts.py [folder ...]

Default folders: test_images (all of it, subfolders included). Each image is placed on a dark
1920x1080 screen at four sizes and scanned the way the censor scans (whole screen, small-content
tiles). What counts as really there: what the detector finds on the image itself at full size,
straight AND mirrored (both score >= 0.45). Then, per body part and scan, every score that lands
on a real part is a hit and every other score is a mistake, and the tool picks the highest score
that still catches 95% of the hits a low score of 0.20 would catch - fewer mistakes, almost no
misses. Parts with fewer than MIN_EXAMPLES hits are left alone (one score for them, as now).

Prints a `part_scores = {...}` line for config.toml, and how many hits and mistakes each
suggestion keeps.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from censor import config, zoom  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402

KEEP = 0.95
MIN_EXAMPLES = 10
FLOOR = 0.20
SIZES = (140, 240, 420, 760)
W, H = 1920, 1080


def main() -> None:
    folders = [Path(a) for a in sys.argv[1:]] or [ROOT / "test_images"]
    files = [p for f in folders for p in sorted(f.rglob("*")) if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
    if not files:
        sys.exit(f"no images in {', '.join(map(str, folders))}")
    cfg = config.load()
    n = cfg["nsfw"]
    path = config.resolve_path(n["model_path"]) if n.get("model_path") else ""
    det = NsfwDetector(str(path), n["resolution"], n["use_gpu"], n["threads"], n["gpu_device"],
                       wide=n.get("wide_scan", True))
    # exposed parts only: clothed butts have their own scores (clothed_butt_scores), chosen on
    # photos a person labelled, which beats this tool's model-judged "really there"
    labels = set(config.EXPOSED)
    fine = int(n["fine_rows"])
    scans = {0: list(n["tile_rows"]), 2: [fine]} if fine > 0 else {0: list(n["tile_rows"])}
    hits: dict = {}   # (label, k) -> scores on real parts
    wrong: dict = {}  # (label, k) -> scores elsewhere
    print(f"{len(files)} images, model {Path(det.model_path).name}")
    for p in files:
        img = cv2.imread(str(p))
        if img is None:
            continue
        real = _real_parts(det, img, labels)
        for size in SIZES:
            s = size / max(img.shape[:2])
            small = cv2.resize(img, (max(1, int(img.shape[1] * s)), max(1, int(img.shape[0] * s))),
                               interpolation=cv2.INTER_AREA)
            screen = np.full((H, W, 3), 32, np.uint8)
            x0, y0 = 150, 120
            screen[y0:y0 + small.shape[0], x0:x0 + small.shape[1]] = small
            placed = [(lab, (int(r[0] * s + x0), int(r[1] * s + y0), max(1, int(r[2] * s)), max(1, int(r[3] * s))))
                      for lab, r in real]
            for k, rows in scans.items():
                for d in det.detect(screen, rows, merge=False):
                    if d.label not in labels or d.score < FLOOR:
                        continue
                    on_real = any(lab == d.label and zoom._same(d.rect, r) for lab, r in placed)
                    (hits if on_real else wrong).setdefault((d.label, k), []).append(d.score)
    suggestion = {}
    print(f"\n{'part':28s} scan   hits  mistakes   score now -> suggested   (hits kept, mistakes kept)")
    for (label, k) in sorted(set(hits) | set(wrong)):
        h = np.array(hits.get((label, k), []))
        w_ = np.array(wrong.get((label, k), []))
        now = config.threshold_for(n, 0 if k == 0 else fine, label)
        if len(h) < MIN_EXAMPLES:
            print(f"{label:28s} {'whole' if k == 0 else 'small'}  {len(h):5d}  {len(w_):8d}   {now:.2f}  (too few examples)")
            continue
        best = FLOOR
        for t in np.arange(FLOOR, 0.91, 0.01):
            if (h >= t).sum() >= KEEP * len(h):
                best = round(float(t), 2)
        suggestion.setdefault(label, [None, None, None])[0 if k == 0 else 2] = best
        print(f"{label:28s} {'whole' if k == 0 else 'small'}  {len(h):5d}  {len(w_):8d}   {now:.2f} -> {best:.2f}"
              f"   ({(h >= best).sum()}/{len(h)}, {(w_ >= best).sum()}/{len(w_)})")
    if not suggestion:
        print("\nNot enough examples to suggest anything. Add more test images (see test_images\\yours\\README.txt).")
        return
    parts = []
    for label, (whole, _, small) in suggestion.items():
        whole = whole if whole is not None else config.threshold_for(n, 0, label)
        small = small if small is not None else config.threshold_for(n, fine, label)
        tiles = round((whole + small) / 2, 2)
        parts.append(f"{label} = [{whole:.2f}, {tiles:.2f}, {small:.2f}]")
    print("\nFor config.toml, [nsfw] section:\npart_scores = { " + ", ".join(parts) + " }")


def _real_parts(det, img, labels):
    """Parts the model finds on the image itself, straight and mirrored (both >= 0.45)."""
    a = det.detect_images([img])[0]
    b = det.detect_images([np.ascontiguousarray(img[:, ::-1])])[0]
    w = img.shape[1]
    out = []
    for d in a:
        if d.label in labels and d.score >= 0.45 and any(
                e.label == d.label and e.score >= 0.45
                and zoom._same(d.rect, (w - e.rect[0] - e.rect[2], e.rect[1], e.rect[2], e.rect[3])) for e in b):
            out.append((d.label, d.rect))
    return out


if __name__ == "__main__":
    main()
