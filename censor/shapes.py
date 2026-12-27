"""Curved censor shapes that always cover the whole detected area.

Each censored box gets an ellipse that passes through the box's four corners (semi-axes =
half-width x sqrt 2 and half-height x sqrt 2). Such an ellipse contains every point of the box, so
the curve can never leave part of the area uncovered; it only bulges past the box's sides. Boxes
that were merged into one region, or whose shapes overlap or touch, are drawn together and their
ellipses are joined with smooth curves into a single blob (one patch, one effect: no seams). As a last guarantee every pixel of every box is set fully opaque.

The result per region is (rect, mask): the bounding rectangle on screen and a 0..255 alpha mask
(255 = censored, 0 = transparent, so the screen shows through outside the curve).

The "body" and "exact" shapes are cut from that rounded shape by an outline: body keeps an oval
inside each box (refine), exact follows only the part's own outline (_exact), an oval only where
the outline model missed.
"""
from __future__ import annotations

import math
import threading
from typing import NamedTuple

import cv2
import numpy as np

from .segment import Known, extent, spans

Rect = tuple[int, int, int, int]
_K = math.sqrt(2.0)
_MARGIN = 2  # px of extra ellipse so anti-aliased edges never fall inside the box


def ellipse_bounds(box: Rect) -> tuple[float, float, float, float]:
    """Centre and semi-axes of the ellipse through the box's corners (plus a small margin)."""
    x, y, w, h = box
    return x + w / 2, y + h / 2, w / 2 * _K + _MARGIN, h / 2 * _K + _MARGIN


def _smaller(ells: list, reach: float) -> list:
    """The ellipses with semi-axes of reach x half the box, instead of the ones through its corners (reach _K)."""
    return [(cx, cy, a * reach / _K, b * reach / _K) for cx, cy, a, b in ells] if reach < _K else ells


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
    the outline model is given (worker._outline)."""
    out = []
    for region in regions:
        members, _, rect = _outer(region, boxes, width, height)
        if rect:
            out.append((rect, members))
    return out


class _Drawn(threading.local):
    """_draw's last masks, by the boxes' places relative to the shape (the same boxes moved
    together with the picture give the same mask). Kept read-only: shared, never written to."""
    KEEP = 96

    def __init__(self):
        self.masks: dict = {}


_drawn = _Drawn()


def _draw(rect: Rect, members: list[Rect], ells: list) -> np.ndarray:
    """The rounded shape's mask in rect: an ellipse per member box, melted together. Read-only
    (copy it to change it)."""
    x0, y0, w, h = rect
    key = (w, h, tuple((bx - x0, by - y0, bw, bh) for bx, by, bw, bh in members))
    got = _drawn.masks.get(key)
    if got is None:
        got = _draw_now(rect, members, ells)
        got.flags.writeable = False
        if len(_drawn.masks) >= _drawn.KEEP:
            _drawn.masks.pop(next(iter(_drawn.masks)))
        _drawn.masks[key] = got
    return got


def _draw_now(rect: Rect, members: list[Rect], ells: list) -> np.ndarray:
    x0, y0, w, h = rect
    mask = np.zeros((h, w), np.uint8)
    for cx, cy, a, b in ells:
        # cv2 draws with fixed-point coordinates: shift=4 gives 1/16 px precision
        cv2.ellipse(mask, (round((cx - x0) * 16), round((cy - y0) * 16)),
                    (round(a * 16), round(b * 16)), 0, 0, 360, 255, -1, cv2.LINE_AA, 4)
    if len(members) > 1:
        # Melt neighbouring ellipses into one smooth blob ("metaballs"): blur the union and
        # take a low threshold, so the notches between lobes fill with rounded curves rather
        # than straight bridges. Combined with max(), so it only ever adds area.
        blob, f = _blob(rect, ells)
        blob = cv2.resize(blob, (blob.shape[1] * f, blob.shape[0] * f), interpolation=cv2.INTER_LINEAR)[:h, :w]
        mask = np.maximum(mask, blob)
    return mask


def _blob(rect: Rect, ells: list) -> tuple[np.ndarray, int]:
    """(the melted blob of several ellipses at 1/f of its size, f). Done on a small copy (short side
    ~100 px; the ellipses are drawn straight onto it) for speed: ~1 ms even for a shape filling
    half the screen."""
    soft, f = _melted(rect, ells)
    # threshold at 30% with a short ramp above it (an anti-aliased edge once enlarged)
    return np.clip((soft - 255 * 0.30) * (1 / 0.12), 0, 255).astype(np.uint8), f


def _melted(rect: Rect, ells: list) -> tuple[np.ndarray, int]:
    """(several ellipses blurred into each other at 1/f of their size, f)."""
    x0, y0, w, h = rect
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
    return cv2.GaussianBlur(small.astype(np.float32), (0, 0), sigma)[pad:pad + sh, pad:pad + sw], f


class Blob(NamedTuple):
    """_melted for the graphics card (gpu_draw._MELT), which works it out itself from the ellipses among
    the `back` layers before this one, at 1/f of the size: w x h, blurred by sigma. It cuts the blob
    off at full size, so a coarser copy than the processor's gives as clean an edge."""
    w: int
    h: int
    f: int
    sigma: float
    grow: float  # px added to the ellipses: cv2's smooth-edged ones come out bigger (measured)
    back: int


def _blob_of(w: int, h: int, back: int) -> Blob:
    f = max(4, min(w, h) // 48)
    sw, sh = max(1, -(-w // f)), max(1, -(-h // f))
    return Blob(sw, sh, f, max(1.5, min(sw, sh) * 0.07), 0.65 * max(4, min(w, h) // 100), back)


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


def _groups(items: list, touch=None) -> list[list[int]]:
    """Indices of items ((rect, mask, ...)) grouped where their masks overlap or touch (or
    touch(i, j) says so)."""
    touch = touch or (lambda i, j: _overlap(items[i][0], items[i][1], items[j][0], items[j][1]))
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if root(i) != root(j) and touch(i, j):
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
          clear: list[Rect] = (), exact: bool = False,
          text: list[Rect] = (), first: float = _K) -> list[tuple[Rect, np.ndarray]]:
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
    (carve), except where a censored box is.
    exact: the "exact" shape - each area follows its outline from outlines (exact()); the rounded
    shape until there is one, and for areas with a box from text (OCR words have no outline).
    clear isn't needed: an exact shape doesn't reach the belly.
    first: how far that rounded shape reaches while there's no outline (config.first_oval)."""
    items = []
    for region in regions:
        members, ells, rect = _outer(region, boxes, width, height)
        if rect is not None:
            items.append((rect, _draw(rect, members, ells), members, ells))
    out = []
    missed = [] if exact and isinstance(outlines, Outlines) else None
    for g in _groups(items):
        if frame is None and not exact:
            if len(g) == 1:
                rect, mask, members, _ = items[g[0]]
            else:  # redrawn as one blob, so the joins melt like a merged region's
                rect = _union([items[i][0] for i in g])
                members = [m for i in g for m in items[i][2]]
                mask = np.maximum(_draw(rect, members, [e for i in g for e in items[i][3]]),
                                  _place(rect, [items[i][:2] for i in g]))
            if not mask.flags.writeable:
                mask = mask.copy()
            _fill_boxes(mask, rect, members)
            out.append((rect, carve(mask, rect, clear, members) if clear else mask))
            continue
        parts = []
        for i in g:
            rect, mask, members, ells = items[i]
            x0, y0, w, h = rect
            prob = (outlines(rect, members, _exact_prep if exact else None)
                    if outlines is not None else None)
            if exact:
                words = any(b in text for b in members)
                _misses.state = (outlines.missed if missed is not None else (), missed)
                parts.append((rect, _exact(prob, mask, members if missed is None else
                                           [b for b in members if not outlines.knows(b)], x0, y0)
                              if prob is not None and not words else mask if words or first >= _K
                              else _draw_now(rect, members, _smaller(ells, first))))
                _misses.state = ((), None)
            else:
                parts.append((rect, refine(prob, mask, members, x0, y0) if prob is not None
                              else _body(mask, frame[y0:y0 + h, x0:x0 + w], members, x0, y0)))
        if len(parts) == 1:
            rect, mask = parts[0]
        else:
            rect = _union([r for r, _ in parts])
            mask = _place(rect, parts)
        if clear and not exact:
            members = [m for i in g for m in items[i][2]]
            mask = carve(mask, rect, clear, [])
            mask = np.maximum(mask, _core(members, rect[0], rect[1], rect[2], rect[3]))
        out.append((rect, mask))
    if missed is not None:
        outlines.missed = missed
    return out


# --- the same shapes for the graphics card (gpu_draw.py)
#
# Instead of a mask of every pixel, each shape is a short list of layers (what, (4 numbers), picture
# or None) the card works out per pixel. Two running values, outer (the rounded shape) and inner
# (the outline within it), are built up and added to the shape by PART or CUT:
ELLIPSE = 0  # outer: an ellipse with a smooth edge (centre x, y, semi-axes)
BLOB = 1     # outer: ellipses melted together (_melted) stretched over (x, y, w, h), cut off at 30%
OUTLINE = 2  # inner: a small mask stretched over (x, y, w, h)
OVAL = 3     # inner: an ellipse with a hard edge
PART = 4     # the shape gets outer
CUT = 5      # the shape gets inner, never past outer
CLEAR = 6    # an oval to leave open, with a soft edge (+ its softness)
CARVE = 7    # take the ovals to leave open away
BOX = 8      # the shape gets a rectangle
CORE = 9     # the shape gets an ellipse with a hard edge
MASK = 10    # the shape gets a mask of (x, y, w, h)


def _oval_of(b: Rect) -> tuple[float, float, float, float]:
    """_core's ellipse for a box: centre and semi-axes."""
    return b[0] + b[2] / 2, b[1] + b[3] / 2, max(1.0, b[2] / 2 + 1), max(1.0, b[3] / 2 + 1)


def _clears(rect: Rect, clear: list[Rect]) -> list:
    """carve()'s cut as layers (without the boxes put back after it)."""
    x0, y0, w, h = rect
    near = [c for c in clear if c[0] < x0 + w and c[1] < y0 + h and c[0] + c[2] > x0 and c[1] + c[3] > y0]
    if not near:
        return []
    soft = max(1.0, 0.04 * min(max(c[2], c[3]) for c in clear))
    return ([(CLEAR, (c[0] + c[2] / 2, c[1] + c[3] / 2, c[2] / 2, c[3] / 2), soft) for c in near]
            + [(CARVE, (0, 0, 0, 0), None)])


_WAYS = np.stack([np.cos(np.arange(16) * np.pi / 16), np.sin(np.arange(16) * np.pi / 16)], 1)


def _meeting(items: list, gap: float = 2.0) -> np.ndarray:
    """Which rounded shapes ((rect, members, ellipses), ...) overlap or come within gap px of each other:
    [i, j]. Two ovals are apart if, looked at from some side, there's space between them. Melted
    ones reach about half their blur's width further."""
    e, own = [], []
    for i, (rect, _, ells) in enumerate(items):
        more = gap / 2 + (0.52 * 0.07 * min(rect[2:]) if len(ells) > 1 else 0.0)
        e += [(cx, cy, a + more, b + more) for cx, cy, a, b in ells]
        own += [i] * len(ells)
    e = np.array(e)
    at = e[:, :2] @ _WAYS.T                                     # each middle, along each way
    reach = np.hypot(e[:, 2:3] * _WAYS[:, 0], e[:, 3:4] * _WAYS[:, 1])
    lo, hi = at - reach, at + reach
    apart = (lo[:, None] > hi[None]).any(2)
    a, b = np.nonzero(~(apart | apart.T))
    out = np.zeros((len(items), len(items)), bool)
    own = np.array(own)
    out[own[a], own[b]] = True
    return out


_POINTS, _GRID = 32, 64
_MID = (np.arange(_POINTS) + 0.5) / _POINTS
_IN_OVAL = (np.square(_MID * 2 - 1) + np.square(_MID * 2 - 1)[:, None]) <= 1.0
_OVAL_POINTS = np.count_nonzero(_IN_OVAL)


def _exact_ready(prob: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """An outline as the graphics card needs it: (finished, at working size; what it covers, on
    _GRID x _GRID points, for _shares_found)."""
    soft = _exact_small(prob)
    h, w = soft.shape
    y, x = ((np.arange(_GRID) + 0.5) * n / _GRID for n in (h, w))
    points = np.zeros((_GRID + 1, _GRID + 1), bool)  # one more row and column: nothing past the edge
    points[:-1, :-1] = soft[y.astype(int)][:, x.astype(int)] > 127
    return soft, points


def _shares_found(boxes: list, pieces: list, enough: list) -> np.ndarray:
    """For each box, how much of its oval its outlines cover (counting stops at `enough`): _exact's question, asked for all of them at
    once on 32 x 32 points of each. pieces: for each box, [(rect, _exact_ready's points)]."""
    out = np.zeros(len(boxes))
    n = [k for k, ps in enumerate(pieces) for _ in ps]
    if not n:
        return out
    r = np.array([p[0] for ps in pieces for p in ps], float)
    b = np.array(boxes, float)[n]
    # which row and column of the outline's points each of the box's is on (_GRID: past its edge)
    at = np.floor((b[:, :2, None] + _MID * b[:, 2:, None] - r[:, :2, None]) / r[:, 2:, None] * _GRID)
    at = np.where((at >= 0) & (at < _GRID), at, _GRID).astype(np.intp)
    both = (np.minimum(b[:, :2] + b[:, 2:], r[:, :2] + r[:, 2:]) - np.maximum(b[:, :2], r[:, :2])).prod(1).tolist()
    first = 0
    for i, ps in enumerate(pieces):
        seen = None
        # the outline over most of the box first: it's usually enough
        for k in sorted(range(len(ps)), key=lambda k: -both[first + k]) if len(ps) > 1 else range(len(ps)):
            row = at[first + k]
            got = ps[k][1].take(row[1], axis=0).take(row[0], axis=1)
            seen = got if seen is None else seen | got
            out[i] = np.count_nonzero(seen & _IN_OVAL) / _OVAL_POINTS
            if out[i] >= enough[i]:
                break
        first += len(ps)
    return out


def layers(regions: list[Rect], boxes: list[Rect], width: int, height: int,
           frame: np.ndarray | None = None, outlines=None, clear: list[Rect] = (), exact: bool = False,
           text: list[Rect] = (), first: float = _K) -> list[tuple[Rect, list]]:
    """build() for the graphics card: [(rect, layers), ...], the same shapes from the same
    arguments."""
    items = []
    for region in regions:
        members, ells, rect = _outer(region, boxes, width, height)
        if rect is not None:
            items.append((rect, members, ells))

    def rounded(rect, ells) -> list:
        out = [(ELLIPSE, e, None) for e in ells]
        return out + [melted(rect, len(ells))] if len(ells) > 1 else out

    def melted(rect, back) -> tuple:
        b = _blob_of(rect[2], rect[3], back)
        return BLOB, (rect[0], rect[1], b.w * b.f, b.h * b.f), b

    end, cut, out = (PART, (0, 0, 0, 0), None), (CUT, (0, 0, 0, 0), None), []
    missed = [] if exact and isinstance(outlines, Outlines) else None
    if len(items) > 1:
        meet = _meeting(items).tolist()
        groups = _groups(items, lambda i, j: meet[i][j])
    else:
        groups = [[0]] * len(items)
    found = None
    if exact and outlines is not None:
        mine = [[] if any(b in text for b in members) else outlines.pieces(rect, members) for rect, members, _ in items]
        todo = [(b, ps) for (_, members, _), ps in zip(items, mine) if ps for b in members]
        # an oval stays an oval, and an outline an outline, a little past the limit: no flicker between them
        needs = [EXACT_MIN_FOUND + (EXACT_MIN_STICK if missed is not None and any(_same_box(b, m) for m in outlines.missed)
                                    else -EXACT_MIN_STICK) for b, _ in todo]
        shares = _shares_found([b for b, _ in todo], [[(r, points) for r, _, points in ps] for _, ps in todo], needs)
        found = iter([share >= need or outlines.knows(b) for share, need, (b, _) in zip(shares.tolist(), needs, todo)])
        found = {i: [next(found) for _ in items[i][1]] if ps else [] for i, ps in enumerate(mine)}
    for g in groups:
        rect = _union([items[i][0] for i in g])
        members = [m for i in g for m in items[i][1]]
        todo = []
        if frame is None and not exact:
            for i in g:
                todo += rounded(items[i][0], items[i][2]) + ([end] if len(g) > 1 else [])
            if len(g) > 1:  # melted into one blob, like a merged region's
                todo.append(melted(rect, len(todo)))
            todo.append(end)
            todo += _clears(rect, clear) + [(BOX, b, None) for b in members]
            out.append((rect, todo))
            continue
        for i in g:
            r, own, ells = items[i]
            x0, y0, w, h = r
            if exact and (found is None or not mine[i]):
                todo += rounded(r, ells if any(b in text for b in own) else _smaller(ells, first)) + [end]
                continue
            todo += rounded(r, ells)
            if exact:
                todo += [(OUTLINE, p, soft) for p, soft, _ in mine[i]]
                for b, good in zip(own, found[i]):
                    if not good:
                        todo.append((OVAL, _oval_of(b), None))
                        if missed is not None:
                            missed.append(b)
            else:
                prob = outlines(r, own) if outlines is not None else None
                soft = (_refined(prob, w, h, own, x0, y0) if prob is not None
                        else _skin(frame[y0:y0 + h, x0:x0 + w], own, x0, y0))
                todo += [(OUTLINE, r, soft)] + [(OVAL, _oval_of(b), None) for b in own]
            todo.append(cut)
        if clear and not exact:
            todo += _clears(rect, clear) + [(CORE, _oval_of(b), None) for b in members]
        out.append((rect, todo))
    if missed is not None:
        outlines.missed = missed
    return out


# Skin colour in YCrCb (the usual Cr 135-180, Cb 85-135 range; Y > 40 drops near-black).
_SKIN_LO, _SKIN_HI = np.array([40, 135, 85], np.uint8), np.array([255, 180, 135], np.uint8)


_WORK = 192  # short side (px) the body shapes are worked out at: the same cost for any size


def _scale(w: int, h: int) -> tuple[float, int, int]:
    f = max(1.0, min(w, h) / _WORK)
    return f, max(1, round(w / f)), max(1, round(h / f))


def _body(outer: np.ndarray, crop: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """The skin-colour "body" shape at full size (_skin), never reaching past the rounded shape."""
    return _full(_skin(crop, members, x0, y0), outer, members, x0, y0)


def _skin(crop: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """The skin-colour "body" shape (no outline model, or before its first result): skin-coloured
    parts of the crop that connect to an oval inside each box, widened a little and smoothed, plus
    those ovals themselves (so clothing and anything not skin-coloured inside a detection stays
    covered) and any holes enclosed by them; at working size. Used at box sizes normal / smaller,
    where each box carries padding around the detection; the oval inside a padded box still covers
    the detection."""
    h, w = crop.shape[:2]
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
    return _finish(skin, core, kernel, short)


def refine(prob: np.ndarray, outer: np.ndarray, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """The "body" shape from an outline model's result (prob: 0..255, any size - it's stretched
    over the shape): the outline (> 50%) that connects to an oval inside each box, plus those
    ovals, widened a little, smoothed and with holes filled, never past the rounded shape. The
    model only decides how much of the padding around each detection stays visible; it can't
    uncover a detection."""
    h, w = outer.shape
    return _full(_refined(prob, w, h, members, x0, y0), outer, members, x0, y0)


def _refined(prob: np.ndarray, w: int, h: int, members: list[Rect], x0: int, y0: int) -> np.ndarray:
    """refine() at working size."""
    f, sw, sh = _scale(w, h)
    small = cv2.resize(prob, (sw, sh), interpolation=cv2.INTER_AREA) if prob.shape != (sh, sw) else prob
    m = (small > 127).astype(np.uint8) * 255
    core = _core(members, x0, y0, sw, sh, f)
    # only outline pieces that touch an oval: another person beside the censored one isn't covered
    m = _touching(m, core)
    short = min(sw, sh)
    k = max(3, int(short * 0.03)) | 1
    return _finish(m, core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)), short)


# An outline covering less of a box's oval than this is a miss: the box gets its oval. At 0.4 a
# close-up's outline could take in a third of the part and still count; at 0.75 the worst-covered
# butt went from 71% to 80%, for 14 of 85 boxes drawn as ovals.
EXACT_MIN_FOUND = 0.75
# ... give or take this, by whether the box was a miss in the last drawing (no on/off flicker
# for a box whose outline covers about that much)
EXACT_MIN_STICK = 0.08


def _exact_prep(prob: np.ndarray) -> np.ndarray:
    """An outline (0..255) finished for the exact shape, in its own frame: the outline itself with
    a thin margin (~2% of its short side, so its edge never shows a sliver of what's under it), a
    smooth edge and its holes filled. Worked out once per outline (Outlines caches it) and only
    placed after, so it doesn't change shape when the area's box changes size."""
    h, w = prob.shape
    soft = _exact_small(prob)
    return cv2.resize(soft, (w, h), interpolation=cv2.INTER_LINEAR) if soft.shape != (h, w) else soft


def _exact_small(prob: np.ndarray) -> np.ndarray:
    """_exact_prep at working size (the graphics card stretches it)."""
    h, w = prob.shape
    f, sw, sh = _scale(w, h)
    small = cv2.resize(prob, (sw, sh), interpolation=cv2.INTER_AREA) if (sw, sh) != (w, h) else prob
    m = (small > 127).astype(np.uint8) * 255
    short = min(sw, sh)
    k = max(3, int(short * 0.02)) | 1
    return _finish(m, np.zeros_like(m), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)), short)


class _Misses(threading.local):
    """build()'s miss bookkeeping for _exact while it runs: (the last drawing's misses, this
    drawing's list) - handed over this way so _exact keeps its five-argument form."""
    state: tuple = ((), None)


_misses = _Misses()


def _exact(prob: np.ndarray, outer: np.ndarray, members: list[Rect], x0: int, y0: int,
           was: list | None = None, now: list | None = None) -> np.ndarray:
    """The "exact" shape from a finished outline (_exact_prep, placed over the area by Outlines),
    never past the rounded shape. No oval is added - except where the outline covers too little
    of a box (less than EXACT_MIN_FOUND of the oval inside it): that box gets its oval, since a
    miss must never uncover a detection. was: the boxes that were misses in the last drawing
    (they need EXACT_MIN_STICK more to stop being one, the others as much less to become one);
    now: this drawing's misses are added to it. (Both default to build()'s, _Misses.)"""
    if was is None:
        was, now = _misses.state
    h, w = outer.shape
    full = cv2.resize(prob, (w, h), interpolation=cv2.INTER_LINEAR) if prob.shape != (h, w) else prob
    # How much of each box's oval the outline covers, on every s-th pixel across and down of the
    # box alone (as many points as the working size has; no resize of the whole area).
    s = max(1, round(_scale(w, h)[0]))
    missed = []
    for b in members:
        bx0, by0 = max(0, b[0] - x0) // s * s, max(0, b[1] - y0) // s * s
        bx1, by1 = min(w, b[0] - x0 + b[2] + 2), min(h, b[1] - y0 + b[3] + 2)
        seen = full[by0:by1:s, bx0:bx1:s]
        oval = _core([b], x0 + bx0, y0 + by0, seen.shape[1], seen.shape[0], s) > 0 if seen.size else seen
        need = EXACT_MIN_FOUND + (EXACT_MIN_STICK if any(_same_box(b, m) for m in was) else -EXACT_MIN_STICK)
        if not oval.any() or (seen[oval] > 127).mean() < need:
            missed.append(b)
    if now is not None:
        now += missed
    if full is prob and prob.base is None and prob.flags.writeable:
        out = full  # Outlines hands over a fresh array: worked on in place
    else:
        out = full.copy()
    if missed:
        np.maximum(out, _core(missed, x0, y0, w, h), out=out)
    return np.minimum(out, outer, out=out)


def _same_box(a: Rect, b: Rect) -> bool:
    """Roughly the same box (centres within a third of its size, sizes alike)."""
    return (abs(a[0] + a[2] / 2 - b[0] - b[2] / 2) < max(a[2], b[2]) / 3
            and abs(a[1] + a[3] / 2 - b[1] - b[3] / 2) < max(a[3], b[3]) / 3
            and 0.6 <= (a[2] * a[3]) / max(1, b[2] * b[3]) <= 1.67)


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
    """The outline model's latest results, [(rect, prob)], for build(). Each sits where its
    picture is: the worker moves it along with the picture (move()), like the censored areas, and
    a result made on an older frame is moved to the current one when it comes in. An area gets
    the outline that best matches it, placed where that outline is on the picture - never
    stretched over the area, so when the area's box grows, shrinks or wobbles (smoothing, drawing
    ahead of motion, a new scan's box) the outline holds still with the picture. A moving one is
    also drawn where its picture will be when the drawing reaches the screen (ahead). An area
    that's grown or shrunk a lot since (another box joined it) gets None: skin colour until the
    next result."""

    def __init__(self):
        self.items: list = []
        self.kind = None  # the outline model they came from
        # rect -> (dx, dy): how far the picture under an outline will have moved by the time the
        # drawing shows (the worker: the held box's speed x LEAD_S); None = not moving
        self.ahead = None
        self.both_ways = 0.0  # how far back a moving outline is drawn too, as a share of how far ahead
        self._prepped: dict = {}  # (id(prob), prep) -> (prob, prep(prob))
        # the exact shape: boxes that got their oval in the last drawing (_exact), moved with the
        # picture - they keep it until the outline clearly covers them
        self.missed: list = []

    def clear(self) -> None:
        self.items = []

    def has(self, rect: Rect, members: list = ()) -> bool:
        """Whether this area has its outline: one made for it, or (the exact shape's outlines are
        one per box) one over every box in it."""
        if members and all(any(r[0] <= b[0] + b[2] / 2 <= r[0] + r[2] and r[1] <= b[1] + b[3] / 2 <= r[1] + r[3]
                               for r, _ in self.items) for b in members):
            return True
        return self._match(rect) is not None

    def pieces_in(self, rect: Rect) -> list:
        """The outlines reaching into rect, [(rect, prob)]."""
        x, y, w, h = rect
        return [(r, p) for r, p in self.items
                if r[0] < x + w and r[0] + r[2] > x and r[1] < y + h and r[1] + r[3] > y]

    @staticmethod
    def unique(items: list, besides: list = ()) -> list:
        """[(rect, prob)] with each outline once (the same array at the same place), leaving out
        those in besides."""
        seen = {(tuple(r), id(p)) for r, p in besides}
        out = []
        for r, p in items:
            key = (tuple(r), id(p))
            if key not in seen:
                seen.add(key)
                out.append((r, p))
        return out

    @staticmethod
    def moved(items: list, motion_of) -> list:
        """[(rect, prob)] shifted along with the picture (motion_of(rect) -> (dx, dy, zoom) or
        None). Only shifted: an outline keeps its size (and its array, so its cached finishing
        stays valid), and may reach off the screen."""
        out = []
        for r, prob in items:
            m = motion_of(r)
            out.append(((round(r[0] + m[0]), round(r[1] + m[1]), r[2], r[3]) if m else r, prob))
        return out

    def move(self, motion_of, width: int, height: int) -> None:
        """Move every outline along with the picture: motion_of(rect) -> (dx, dy, zoom) or None
        (as RegionHold.move)."""
        from .tracking import move
        self.items = self.moved(self.items, motion_of)
        out = []
        for r in self.missed:
            m = motion_of(r)
            out.append((move(r, *m, width, height) or r) if m else r)
        self.missed = out

    def __call__(self, rect: Rect, members: list, prep=None):
        """The outlines over this area (uint8, the area's size): its own - one made for it, or
        (the exact shape's, one per box) those of its boxes - each placed where it is on the
        picture (they hold still with it, so an area whose box wobbles never loses its outline for
        a frame). None if it has none yet.
        prep(prob): finishing worked out once per outline in its own frame (cached)."""
        x, y, w, h = rect
        out = None
        for r, prob in self._own(rect, members):
            if prep is not None:
                prob = self.prepared(prob, prep)
            if prob.shape != (r[3], r[2]):
                prob = cv2.resize(prob, (r[2], r[3]), interpolation=cv2.INTER_LINEAR)
            if out is None:
                out = np.zeros((h, w), np.uint8)
            _paste(out, prob, r[0] - x, r[1] - y)
            dx, dy = self.ahead(r) if self.ahead is not None else (0.0, 0.0)
            if abs(dx) >= 1 or abs(dy) >= 1:  # and where it will be: the drawing covers both
                _paste(out, prob, round(r[0] + dx) - x, round(r[1] + dy) - y)
        return out

    def knows(self, box: Rect) -> bool:
        """Whether this box has an outline by a model that recognised the part in it (segment.Known): then it needs
        no oval, however little of the box that outline fills."""
        return any(isinstance(prob, Known) and spans(self.prepared(prob, extent), r[0], r[1], box)
                   for r, prob in self.items)

    def _own(self, rect: Rect, members: list) -> list:
        """The outlines [(rect, prob)] that belong to this area."""
        x, y, w, h = rect
        centres = [(bx + bw / 2, by + bh / 2) for bx, by, bw, bh in members]
        # only this area's own outlines (one made for it, or its boxes'), as before they came
        # one per box: a neighbour's reaching in isn't needed there
        return [(r, prob) for r, prob in self.items
                if r[0] < x + w and r[0] + r[2] > x and r[1] < y + h and r[1] + r[3] > y
                and (not centres or any(r[0] <= cx <= r[0] + r[2] and r[1] <= cy <= r[1] + r[3] for cx, cy in centres))]

    def prepared(self, prob: np.ndarray, prep) -> np.ndarray:
        """prep(prob), worked out once per outline. The outline thread asks for it before handing an
        outline over (worker._outline), so the drawing never waits for it."""
        hit = self._prepped.get((id(prob), prep))
        if hit is None or hit[0] is not prob:
            if len(self._prepped) > 2 * len(self.items) + 64:
                self._prepped = {}
            hit = self._prepped[(id(prob), prep)] = (prob, prep(prob))
        return hit[1]

    def pieces(self, rect: Rect, members: list) -> list:
        """__call__ for the graphics card: [(where, *_exact_ready)] of this area's outlines, a moving one
        also where it's going, and as far back (both_ways): what swings to and fro is by then as likely there."""
        out = []
        for r, prob in self._own(rect, members):
            ready = self.prepared(prob, _exact_ready)
            out.append((r, *ready))
            dx, dy = self.ahead(r) if self.ahead is not None else (0.0, 0.0)
            if abs(dx) >= 1 or abs(dy) >= 1:
                for way in (1, -self.both_ways) if self.both_ways else (1,):
                    out.append(((round(r[0] + way * dx), round(r[1] + way * dy), r[2], r[3]), *ready))
        return out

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
                best, best_iou = (r, prob), iou
        return best


def _paste(out: np.ndarray, src: np.ndarray, ox: int, oy: int) -> None:
    """src laid over out (keeping the larger value) with its top-left at (ox, oy), clipped."""
    H, W = out.shape
    h, w = src.shape
    x0, y0, x1, y1 = max(0, ox), max(0, oy), min(W, ox + w), min(H, oy + h)
    if x1 > x0 and y1 > y0:
        np.maximum(out[y0:y1, x0:x1], src[y0 - oy:y1 - oy, x0 - ox:x1 - ox], out=out[y0:y1, x0:x1])


def composite(image: np.ndarray, rect: Rect, patch: np.ndarray, mask: np.ndarray) -> None:
    """Draw a censor patch onto an image through its mask (for the test/preview tools)."""
    x, y, w, h = rect
    area = image[y:y + h, x:x + w].astype(np.float32)
    alpha = (mask.astype(np.float32) / 255.0)[:, :, None]
    image[y:y + h, x:x + w] = (patch.astype(np.float32) * alpha + area * (1 - alpha)).astype(np.uint8)
