"""Make a picture showing every censor style (and intensity) on a photo, to choose from.

    .venv\\Scripts\\python tools\\preview_styles.py "C:\\path\\to\\photo.jpg" [--color pink]

Uses test mode (harmless labels), so a swimsuit/beach photo works. Writes
output\\styles_preview.png (each style at medium intensity), output\\intensity_preview.png
(pixelate and blur at each intensity), output\\tease_preview.png and output\\size_preview.png
(every box size, rounded and box, with what the detector found outlined in green).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from censor import config, effects, shapes, spotlight  # noqa: E402
from censor.decide import select  # noqa: E402
from censor.detector import NsfwDetector  # noqa: E402
from censor.regions import merge_touching, pad_and_clip  # noqa: E402


def censor(img, regions, overlay, boxes=None):
    """Censor like the app: boxes, or curved shapes around them (overlay['shape'])."""
    out = img.copy()
    t = effects.PULSE_PERIOD_S * 0.33  # pulse shown two-thirds of the way to its most see-through
    if overlay.get("style") == "spotlight":
        # the whole picture hidden but a window, which a moment in has moved to the edge
        ih, iw = img.shape[:2]
        built = shapes.build(regions, boxes or regions, iw, ih)
        spot = spotlight.Spotlight(seed=3)
        for k in range(12):
            bgra = spot.render(img, built, [], overlay.get("intensity", "medium"), k * 0.1)
        if bgra is not None:
            a = bgra[:, :, 3:4].astype(np.float32) / 255
            out = (bgra[:, :, :3] + img * (1 - a)).clip(0, 255).astype(np.uint8)
        return out
    if overlay.get("shape", "rounded") == "box":
        for r in regions:
            x, y, w, h = r
            out[y:y + h, x:x + w] = effects.apply(img, r, overlay, t=t)
    else:
        ih, iw = img.shape[:2]
        for rect, mask in shapes.build(regions, boxes or regions, iw, ih,
                                       img if overlay.get("shape") == "body" else None):
            shapes.composite(out, rect, effects.apply(img, rect, overlay, t=t), mask)
    return out


def tile(img, title, width=360):
    h = int(img.shape[0] * width / img.shape[1])
    small = cv2.resize(img, (width, h), interpolation=cv2.INTER_AREA)
    bar = np.full((34, width, 3), 30, np.uint8)
    cv2.putText(bar, title, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([bar, small])


def grid(tiles, cols):
    rows = [tiles[i:i + cols] for i in range(0, len(tiles), cols)]
    blank = np.zeros_like(tiles[0])
    return np.vstack([np.hstack(r + [blank] * (cols - len(r))) for r in rows])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--color", default=None, help="colour for solid/label/stripes/checker")
    args = ap.parse_args()

    cfg = config.load()
    n, o = cfg["nsfw"], dict(cfg["overlay"])
    if args.color:
        config.set_look(cfg, "color", args.color)
        o["color"] = cfg["overlay"]["color"]
    img = cv2.imdecode(np.fromfile(args.image, np.uint8), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    det = NsfwDetector(n["model_path"], n["resolution"], n["use_gpu"], n["threads"], wide=n["wide_active"])
    scales = n["tile_rows"] + ([n["fine_rows"]] if n["fine_rows"] else [])
    hits = select(det.detect(img, scales, merge=False), config.active_labels(cfg, True), n, w, h, scales)
    geo = config.box_geometry(o)
    padded = [r for r in (pad_and_clip(d.rect, geo["padding"], w, h, geo["pad_ratio"], geo["shrink"])
                          for d in hits) if r]
    regions = merge_touching(padded) if geo["merge"] else padded
    print(f"{len(hits)} detection(s) -> {len(regions)} block(s) (strictness {n['strictness']}, test mode)")

    tiles = [tile(img, "original")]
    for style, name in config.STYLES.items():
        tiles.append(tile(censor(img, regions, dict(o, style=style, intensity="medium"), padded), name))
    out_dir = ROOT / "output"
    out_dir.mkdir(exist_ok=True)
    cv2.imencode(".png", grid(tiles, 4))[1].tofile(str(out_dir / "styles_preview.png"))

    tiles = []
    for style in ("pixelate", "blur"):
        for level in config.INTENSITY:
            tiles.append(tile(censor(img, regions, dict(o, style=style, intensity=level), padded),
                              f"{style} - {level}"))
    cv2.imencode(".png", grid(tiles, 4))[1].tofile(str(out_dir / "intensity_preview.png"))

    tiles = []
    for style in ("veil", "blinds", "mesh", "lace", "spotlight"):
        for level in config.INTENSITY:
            tiles.append(tile(censor(img, regions, dict(o, style=style, intensity=level), padded),
                              f"{style} - {level}"))
    cv2.imencode(".png", grid(tiles, 4))[1].tofile(str(out_dir / "tease_preview.png"))

    # Box sizes, each in both shapes, with what the detector found outlined in green.
    def outlined(image):
        for d in hits:
            x, y, bw, bh = d.rect
            cv2.rectangle(image, (x, y), (x + bw, y + bh), (0, 220, 0), max(2, w // 300))
        return image

    tiles = [tile(outlined(img.copy()), "detected (green)")]
    for size, name in config.BOX_SIZES.items():
        for shape in ("rounded", "box", "body"):
            os_ = dict(o, box_size=size, shape=shape, style="black")
            if shape == "body" and size not in ("normal", "smaller"):
                os_["shape"] = "rounded"  # as the app does: nothing left to trim
            g = config.box_geometry(os_)
            pad = [r for r in (pad_and_clip(d.rect, g["padding"], w, h, g["pad_ratio"], g["shrink"])
                               for d in hits) if r]
            reg = merge_touching(pad) if g["merge"] else pad
            tiles.append(tile(outlined(censor(img, reg, os_, pad)), f"{size} - {shape}"))
    cv2.imencode(".png", grid(tiles, 4))[1].tofile(str(out_dir / "size_preview.png"))
    print(f"wrote {out_dir / 'styles_preview.png'}, intensity_preview.png, tease_preview.png "
          "and size_preview.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
