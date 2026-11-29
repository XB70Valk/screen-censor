"""Curved censor shapes that always cover the whole detected area.

Each censored box gets an ellipse that passes through the box's four corners (semi-axes =
half-width x sqrt 2 and half-height x sqrt 2). Such an ellipse contains every point of the box, so
the curve can never leave part of the area uncovered; it only bulges past the box's sides. Boxes
that were merged into one region, or whose shapes overlap or touch, are drawn together and their
ellipses are joined with smooth curves into a single blob (one patch, one effect: no seams). As a last guarantee every pixel of every box is set fully opaque.

The result per region is (rect, mask): the bounding rectangle on screen and a 0..255 alpha mask
(255 = censored, 0 = transparent, so the screen shows through outside the curve).
"""
from __future__ import annotations

import math

import cv2
import numpy as np

Rect = tuple[int, int, int, int]
_K = math.sqrt(2.0)
_MARGIN = 2  # px of extra ellipse so anti-aliased edges never fall inside the box


def ellipse_bounds(box: Rect) -> tuple[float, float, float, float]:
    """Centre and semi-axes of the ellipse through the box's corners (plus a small margin)."""
    x, y, w, h = box
    return x + w / 2, y + h / 2, w / 2 * _K + _MARGIN, h / 2 * _K + _MARGIN


def _inside(box: Rect, region: Rect) -> bool:
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    return region[0] <= cx <= region[0] + region[2] and region[1] <= cy <= region[1] + region[3]


def _outer(region: Rect, boxes: list[Rect], width: int, height: int):
    """(members, ellipses, rect of the rounded shape clipped to the screen or None)."""
    members = [b for b in boxes if _inside(b, region)] or [region]
    ells = [ellipse_bounds(b) for b in members]
    x0 = max(0, math.floor(min(cx - a for cx, cy, a, b in ells)))
    y0 = max(0, math.floor(min(cy - b for cx, cy, a, b in ells)))
    x1 = min(width, math.ceil(max(cx + a for cx, cy, a, b in ells)))
    y1 = min(height, math.ceil(max(cy + b for cx, cy, a, b in ells)))
    return members, ells, ((x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None)


def layout(regions: list[Rect], boxes: list[Rect], width: int, height: int) -> list[tuple[Rect, list]]:
    """[(rect the shape will be drawn in, its member boxes), ...] without drawing anything: what
    the outline model is given (worker._Shaper)."""
    out = []
    for region in regions:
        members, _, rect = _outer(region, boxes, width, height)
        if rect:
            out.append((rect, members))
    return out


def _draw(rect: Rect, members: list[Rect], ells: list) -> np.ndarray:
    """The rounded shape's mask in rect: an ellipse per member box, melted together."""
    x0, y0, w, h = rect
    mask = np.zeros((h, w), np.uint8)
    for cx, cy, a, b in ells:
        # cv2 draws with fixed-point coordinates: shift=4 gives 1/16 px precision
        cv2.ellipse(mask, (round((cx - x0) * 16), round((cy - y0) * 16)),
                    (round(a * 16), round(b * 16)), 0, 0, 360, 255, -1, cv2.LINE_AA, 4)
    if len(members) > 1:
        # Melt neighbouring ellipses into one smooth blob ("metaballs"): blur the union and
        # take a low threshold, so the notches between lobes fill with rounded curves rather
        # than straight bridges. Done on a small copy (short side ~100 px; the ellipses are
        # drawn straight onto it) for speed: ~1 ms even for a shape filling half the screen.
        # Combined with max(), so it only ever adds area.
        f = max(4, min(w, h) // 100)
        sw, sh = max(1, -(-w // f)), max(1, -(-h // f))
        # Surround with empty space: blurring otherwise mirrors the shape at the rectangle's
        # edges, which flattens the outline against them.
        sigma = max(1.5, min(sw, sh) * 0.07)
        pad = int(sigma * 3) + 2
        small = np.zeros((sh + 2 * pad, sw + 2 * pad), np.uint8)
        for cx, cy, a, b in ells:
            # small pixel j is enlarged to be centred on full pixel (j + 0.5) * f - 0.5
            sx = (cx - x0 + 0.5) / f - 0.5 + pad
            sy = (cy - y0 + 0.5) / f - 0.5 + pad
            cv2.ellipse(small, (round(sx * 16), round(sy * 16)), (round(a / f * 16), round(b / f * 16)),
                        0, 0, 360, 255, -1, cv2.LINE_AA, 4)
        soft = cv2.GaussianBlur(small.astype(np.float32), (0, 0), sigma)[pad:pad + sh, pad:pad + sw]
        # threshold at 30% with a short ramp above it (an anti-aliased edge once enlarged)
        blob = np.clip((soft - 255 * 0.30) * (1 / 0.12), 0, 255).astype(np.uint8)
        blob = cv2.resize(blob, (sw * f, sh * f), interpolation=cv2.INTER_LINEAR)[:h, :w]
        mask = np.maximum(mask, blob)
    return mask


def _fill_boxes(mask: np.ndarray, rect: Rect, members: list[Rect]) -> None:
    """Last guarantee: every pixel of every box fully covered, whatever the drawing did."""
    x0, y0, w, h = rect
    for bx, by, bw, bh in members:
        mx0, my0 = max(0, bx - x0), max(0, by - y0)
        mx1, my1 = min(w, bx + bw - x0), min(h, by + bh - y0)
        if mx1 > mx0 and my1 > my0:
            mask[my0:my1, mx0:mx1] = 255


def _union(rects: list[Rect]) -> Rect:
    x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
    x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
    return x0, y0, x1 - x0, y1 - y0


def _overlap(ra: Rect, ma: np.ndarray, rb: Rect, mb: np.ndarray, gap: int = 2) -> bool:
    """Whether two masks overlap or come within gap px of each other."""
    x0, y0 = max(ra[0], rb[0]) - gap, max(ra[1], rb[1]) - gap
    x1, y1 = min(ra[0] + ra[2], rb[0] + rb[2]) + gap, min(ra[1] + ra[3], rb[1] + rb[3]) + gap
    if x1 <= x0 or y1 <= y0:
        return False

    def cut(r, m):
        out = np.zeros((y1 - y0, x1 - x0), np.uint8)
        sx0, sy0 = max(x0, r[0]), max(y0, r[1])
        sx1, sy1 = min(x1, r[0] + r[2]), min(y1, r[1] + r[3])
        if sx1 > sx0 and sy1 > sy0:
            out[sy0 - y0:sy1 - y0, sx0 - x0:sx1 - x0] = m[sy0 - r[1]:sy1 - r[1], sx0 - r[0]:sx1 - r[0]]
        return out
    a = cut(ra, ma)
    if not a.any():
        return False
    a = cv2.dilate(a, np.ones((2 * gap + 1, 2 * gap + 1), np.uint8))
    return bool(((a > 0) & (cut(rb, mb) > 0)).any())


def _groups(items: list) -> list[list[int]]:
    """Indices of items ((rect, mask, ...)) grouped where their masks overlap or touch."""
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if root(i) != root(j) and _overlap(items[i][0], items[i][1], items[j][0], items[j][1]):
                parent[root(j)] = root(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(items)):
        groups.setdefault(root(i), []).append(i)
    return list(groups.values())


def _place(rect: Rect, parts: list) -> np.ndarray:
    """The masks [(rect, mask)] combined (max) into one mask covering rect."""
    x0, y0, w, h = rect
    out = np.zeros((h, w), np.uint8)
    for (x, y, pw, ph), m in parts:
        np.maximum(out[y - y0:y - y0 + ph, x - x0:x - x0 + pw], m, out=out[y - y0:y - y0 + ph, x - x0:x - x0 + pw])
    return out


def carve(mask: np.ndarray, rect: Rect, clear: list[Rect], members: list[Rect]) -> np.ndarray:
    """Cut areas that must stay visible (clear: belly boxes) out of a censor mask in rect: an oval
    filling each clear box, with a soft edge, taken away; then every member (censored) box is
    put back fully, so nothing detected is ever uncovered. Returns the mask (a copy if changed)."""
    x0, y0, w, h = rect
    cut = None
    for cx, cy, cw, ch in clear:
        if cx >= x0 + w or cy >= y0 + h or cx + cw <= x0 or cy + ch <= y0:
            continue
        if cut is None:
            cut = np.zeros((h, w), np.uint8)
        cv2.ellipse(cut, (round((cx - x0 + cw / 2) * 16), round((cy - y0 + ch / 2) * 16)),
                    (round(cw / 2 * 16), round(ch / 2 * 16)), 0, 0, 360, 255, -1, cv2.LINE_AA, 4)
    if cut is None:
        return mask
    soft = max(1.0, 0.04 * min(max(c[2], c[3]) for c in clear))
    cut = cv2.GaussianBlur(cut, (0, 0), soft)
    mask = cv2.multiply(mask, 255 - cut, scale=1 / 255)
    _fill_boxes(mask, rect, members)
    return mask


def join_boxes(rects: list[Rect], clear: list[Rect] = ()) -> list[tuple[Rect, np.ndarray | None]]:
    """The "box" shape: overlapping / touching rectangles drawn as one patch (their union as its
    mask), so the effect runs once over them - one pixel grid, no seam. [(rect, mask or None)].
    clear is ignored: a box is all detection (plus the box size's padding), so nothing in it may
    be cut away."""
    items = [(r, np.full((r[3], r[2]), 255, np.uint8)) for r in rects if r[2] > 0 and r[3] > 0]
    out = []
    for g in _groups(items):
        if len(g) == 1:
            out.append((items[g[0]][0], None))
        else:
            rect = _union([items[i][0] for i in g])
            out.append((rect, _place(rect, [items[i] for i in g])))
    return out


def build(regions: list[Rect], boxes: list[Rect], width: int, height: int,
          frame: np.ndarray | None = None, outlines=None,
          clear: list[Rect] = ()) -> list[tuple[Rect, np.ndarray]]:
    """regions: the censored (possibly merged) rectangles; boxes: the individual padded boxes
    they're made of. Returns [(rect, mask), ...] clipped to the screen.
    frame given: the "body" shape - within the rounded shape, only the body (and an oval inside
    each box) is covered, so the censor follows it and the background stays visible. The body's
    outline comes from outlines(rect, members) (an Outlines cache of model results) when it has
    one for this area, else from skin colour.
    Shapes that overlap or touch are drawn as one: rounded ones melted into a single smooth blob,
    body ones combined, so each group gets the effect once (one pixel grid, one blur) and no
    seam or double edge where they meet.
    clear: areas to keep visible (the belly, with [nsfw] show_belly) - cut out of the shapes
    (carve), except where a censored box is."""
    items = []
    for region in regions:
        members, ells, rect = _outer(region, boxes, width, height)
        if rect is not None:
            items.append((rect, _draw(rect, members, ells), members, ells))
    out = []
    for g in _groups(items):
        if frame is None:
            if len(g) == 1:
                rect, mask, members, _ = items[g[0]]
            else:  # redrawn as one blob, so the joins melt like a merged region's
                rect = _union([items[i][0] for i in g])
                members = [m for i in g for m in items[i][2]]
                mask = np.maximum(_draw(rect, members, [e for i in g for e in items[i][3]]),
                                  _place(rect, [items[i][:2] for i in g]))
            _fill_boxes(mask, rect, members)
            out.append((rect, carve(mask, rect, clear, members) if clear else mask))
            continue
        parts = []
        for i in g:
            rect, mask, members, _ = items[i]
            x0, y0, w, h = rect
            prob = outlines(rect, members) if outlines is not None else None
            parts.append((rect, refine(prob, mask, members, x0, y0) if prob is not None
                          else _body(mask, frame[y0:y0 + h, x0:x0 + w], members, x0, y0)))
        if len(parts) == 1:
            rect, mask = parts[0]
        else:
            rect = _union([r for r, _ in parts])
            mask = _place(rect, parts)
        if clear:
            members = [m for i in g for m in items[i][2]]
            mask = carve(mask, rect, clear, [])
            mask = np.maximum(mask, _core(members, rect[0], rect[1], rect[2], rect[3]))
        out.append((rect, mask))
    return out


# Skin colour in YCrCb (the usual Cr 135-180, Cb 85-135 range; Y > 40 drops near-black).
_SKIN_LO, _SKIN_HI = np.array([40, 135, 85], np.uint8), np.array([255, 180, 135], np.uint8)


_WORK = 192  # short side (px) the body shapes are worked out at: the same cost for any size


def _scale(w: int, h: int) -> tuple[float, int, int]:
    f = max(1.0, min(w, h) / _WORK)
    return f, max(1, round(w / f)), max(1, round(h / f))


def _body(outer: np.ndarray, crop: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """The skin-colour "body" shape (no outline model, or before its first result): skin-coloured
    parts of the crop that connect to an oval inside each box, widened a little and smoothed, plus
    those ovals themselves (so clothing and anything not skin-coloured inside a detection stays
    covered) and any holes enclosed by them, never reaching past the rounded shape. Used at box
    sizes normal / smaller, where each box carries padding around the detection; the oval inside
    a padded box still covers the detection."""
    h, w = outer.shape
    f, sw, sh = _scale(w, h)
    small = cv2.resize(crop, (sw, sh), interpolation=cv2.INTER_AREA) if (sw, sh) != (w, h) else crop
    skin = cv2.inRange(cv2.cvtColor(small, cv2.COLOR_BGR2YCrCb), _SKIN_LO, _SKIN_HI)
    short = min(sw, sh)
    k = max(3, int(short * 0.04)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    skin = cv2.morphologyEx(skin, cv2.MORPH_CLOSE, kernel)
    core = _core(members, x0, y0, sw, sh, f)
    # keep only skin that touches an oval: skin-coloured background elsewhere (sand, wood) is not
    # part of the person
    skin = _touching(skin, core)
    return _full(_finish(skin, core, kernel, short), outer, members, x0, y0)


def refine(prob: np.ndarray, outer: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """The "body" shape from an outline model's result (prob: 0..255, any size - it's stretched
    over the shape): the outline (> 50%) that connects to an oval inside each box, plus those
    ovals, widened a little, smoothed and with holes filled, never past the rounded shape. The
    model only decides how much of the padding around each detection stays visible; it can't
    uncover a detection."""
    h, w = outer.shape
    f, sw, sh = _scale(w, h)
    small = cv2.resize(prob, (sw, sh), interpolation=cv2.INTER_AREA) if prob.shape != (sh, sw) else prob
    m = (small > 127).astype(np.uint8) * 255
    core = _core(members, x0, y0, sw, sh, f)
    # only outline pieces that touch an oval: another person beside the censored one isn't covered
    m = _touching(m, core)
    short = min(sw, sh)
    k = max(3, int(short * 0.03)) | 1
    soft = _finish(m, core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)), short)
    return _full(soft, outer, members, x0, y0)


def _touching(m: np.ndarray, core: np.ndarray) -> np.ndarray:
    """The parts of m connected to the core ovals, and the ovals."""
    n, lab = cv2.connectedComponents(cv2.bitwise_or(m, core), connectivity=8)
    if n > 2:
        return np.where(np.isin(lab, np.unique(lab[core > 0])), 255, 0).astype(np.uint8)
    return cv2.bitwise_or(m, core)


def _finish(m: np.ndarray, core: np.ndarray, kernel, short: int) -> np.ndarray:
    """Shared ending of the body shapes (at working size): a margin around the outline, a smooth
    edge, the core ovals, and no holes - anything enclosed by the shape (a nipple, fabric, a
    shadow) is covered too, soft rim included, so there's never a see-through ring."""
    m = cv2.dilate(m, kernel)
    soft = cv2.GaussianBlur(m, (0, 0), max(1.0, short * 0.025))
    soft = np.clip((soft.astype(np.float32) - 255 * 0.35) * (1 / 0.15), 0, 255).astype(np.uint8)
    soft = np.maximum(soft, core)
    sh, sw = soft.shape
    solid = (soft >= 128).astype(np.uint8) * 255  # the shape's body, edges included
    flood = cv2.copyMakeBorder(solid, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
    cv2.floodFill(flood, np.zeros((sh + 4, sw + 4), np.uint8), (0, 0), 128)
    soft[flood[1:-1, 1:-1] != 128] = 255  # not reached from outside = a hole
    return soft


def _full(soft: np.ndarray, outer: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """A body shape worked out at working size, at full size: the ovals drawn again sharp at full
    size (whatever the scaling did, they're always covered), never past the rounded shape."""
    h, w = outer.shape
    full = cv2.resize(soft, (w, h), interpolation=cv2.INTER_LINEAR) if soft.shape != (h, w) else soft
    return np.minimum(np.maximum(full, _core(members, x0, y0, w, h)), outer)


def _core(members: list[Rect], x0: int, y0: int, sw: int, sh: int, f: float = 1.0) -> np.ndarray:
    """An oval inside each (padded) box, at a size scaled down by f: always covered."""
    core = np.zeros((sh, sw), np.uint8)
    for bx, by, bw, bh in members:
        # 1/16 px precision (shift=4); a pixel more than the box's half-size so it's never short
        cv2.ellipse(core, (round((bx - x0 + bw / 2) / f * 16), round((by - y0 + bh / 2) / f * 16)),
                    (max(16, round((bw / 2 / f + 1) * 16)), max(16, round((bh / 2 / f + 1) * 16))),
                    0, 0, 360, 255, -1, cv2.LINE_8, 4)
    return core


class Outlines:
    """The outline model's latest results, [(rect, prob)], for build(): each is used for the
    current area it best matches, stretched from the rect it was made for to the area's rect now
    (the areas follow the moving picture between results, so their outlines move with them). An
    area that's grown or shrunk a lot since (another box joined it) gets None: skin colour until
    the next result."""

    def __init__(self):
        self.items: list = []
        self.kind = None  # the outline model they came from

    def clear(self) -> None:
        self.items = []

    def has(self, rect: Rect) -> bool:
        return self._match(rect) is not None

    def __call__(self, rect: Rect, members: list):
        best = self._match(rect)
        return best  # refine() stretches it over the area

    def _match(self, rect: Rect):
        best, best_iou = None, 0.3
        for r, prob in self.items:
            if not 0.67 <= (rect[2] * rect[3]) / max(1, r[2] * r[3]) <= 1.5:
                continue
            # the same area if their centres are within a size of each other (it may have moved);
            # the best match is the one most alike in size and shape
            near = (abs((r[0] + r[2] / 2) - (rect[0] + rect[2] / 2)) < max(r[2], rect[2])
                    and abs((r[1] + r[3] / 2) - (rect[1] + rect[3] / 2)) < max(r[3], rect[3]))
            iw, ih = min(r[2], rect[2]), min(r[3], rect[3])
            iou = iw * ih / (r[2] * r[3] + rect[2] * rect[3] - iw * ih)
            if near and iou > best_iou:
                best, best_iou = prob, iou
        return best


def composite(image: np.ndarray, rect: Rect, patch: np.ndarray, mask: np.ndarray) -> None:
    """Draw a censor patch onto an image through its mask (for the test/preview tools)."""
    x, y, w, h = rect
    area = image[y:y + h, x:x + w].astype(np.float32)
    alpha = (mask.astype(np.float32) / 255.0)[:, :, None]
    image[y:y + h, x:x + w] = (patch.astype(np.float32) * alpha + area * (1 - alpha)).astype(np.uint8)
