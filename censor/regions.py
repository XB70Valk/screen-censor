"""Turn raw detections into stable censor boxes: pad them, clip them, hold them briefly,
and (optionally) merge boxes that touch into one solid block."""
from __future__ import annotations

import math
import time

import numpy as np

Rect = tuple[int, int, int, int]  # x, y, w, h


def pad_and_clip(rect: Rect, padding: int, width: int, height: int,
                 ratio: float = 0.0, shrink: float = 1.0) -> Rect | None:
    """Grow a box by `padding` pixels plus `ratio` of its own size on each side, then clip.
    shrink < 1 first scales the box down around its centre (the smaller box sizes)."""
    x, y, w, h = rect
    if shrink != 1.0:
        x, y = x + w * (1 - shrink) / 2, y + h * (1 - shrink) / 2
        w, h = max(1.0, w * shrink), max(1.0, h * shrink)
    px, py = padding + ratio * w, padding + ratio * h
    x0, y0 = max(0, int(x - px)), max(0, int(y - py))
    x1, y1 = min(width, int(x + w + px)), min(height, int(y + h + py))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def _iou(a, b) -> float:
    ax1, ay1, bx1, by1 = a[0] + a[2], a[1] + a[3], b[0] + b[2], b[1] + b[3]
    iw = max(0, min(ax1, bx1) - max(a[0], b[0]))
    ih = max(0, min(ay1, by1) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union else 0.0


def _touch(a: Rect, b: Rect) -> bool:
    return (a[0] <= b[0] + b[2] and b[0] <= a[0] + a[2]
            and a[1] <= b[1] + b[3] and b[1] <= a[1] + a[3])


def merge_touching(rects: list[Rect]) -> list[Rect]:
    """Replace every group of overlapping/touching boxes with their bounding box, repeatedly,
    so a body with several detections becomes one block instead of a patchwork."""
    boxes = [list(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out: list[list[int]] = []
        for b in boxes:
            for o in out:
                if _touch(o, b):
                    x0, y0 = min(o[0], b[0]), min(o[1], b[1])
                    x1, y1 = max(o[0] + o[2], b[0] + b[2]), max(o[1] + o[3], b[1] + b[3])
                    o[:] = [x0, y0, x1 - x0, y1 - y0]
                    changed = True
                    break
            else:
                out.append(b)
        boxes = out
    return [tuple(b) for b in boxes]


# An older box goes as soon as new ones of the same part cover this share of it. Less, and it may be
# showing something the new scan missed (one of two breasts): it stays for hold_ms.
REPLACED = 0.6
UNSURE_S = 0.12  # RegionHold.unsure: a scan of a busy screen comes every 67 ms
UNSEEN_S = 0.25  # unseen: and not sooner than this after the first empty scan (strict mode does 60 a second)
_AT = (np.arange(8) + 0.5) / 8


def _covered(box, by: list) -> float:
    """How much of box the boxes in by cover together (on 8 x 8 points of it)."""
    if not by:
        return 0.0
    b = np.array(by, float)
    x, y = box[0] + _AT * box[2], box[1] + _AT * box[3]
    across = (x >= b[:, :1]) & (x < b[:, :1] + b[:, 2:3])
    down = (y >= b[:, 1:2]) & (y < b[:, 1:2] + b[:, 3:4])
    return float((down[:, :, None] & across[:, None, :]).any(0).mean())


class RegionHold:
    """Keeps each box alive for hold_ms after it was last seen.

    The detector sometimes misses a frame; without this, the censor would blink
    on and off and briefly show what it is hiding.
    """

    def __init__(self, padding: int, hold_ms: int, pad_ratio: float = 0.0, merge: bool = False,
                 shrink: float = 1.0, smooth_s: float = 0.0):
        self.padding = padding
        self.pad_ratio = pad_ratio
        self.shrink = shrink
        self.merge = merge
        self.hold = hold_ms / 1000
        # Smoothing (view): each box's edges as drawn. An edge that must move out to cover more
        # moves at once; one that would move in (the box shrinking, or the detector's box
        # jittering a little smaller) glides there with this time constant. So what's drawn is
        # never smaller than the box, and doesn't hop or wobble when scans correct it.
        self.smooth_s = smooth_s
        # A box that isn't certain right now is drawn with this padding (px, share of its size) on top: the picture
        # under it was replaced, or no scan has found it again for UNSURE_S. The small box sizes use it: tight on what
        # was just found, roomy for the moment around a cut or a missed scan.
        self.unsure = (0, 0.0)
        # [x, y, w, h, expires_at, vx, vy, drawn edges [x0, y0, x1, y1, t] or None,
        #  [gx, gy] where the censor's mosaic grid starts: moved with the picture,
        #  when what it covered was replaced by another picture, or None, what was found there or None,
        #  how many complete scans in a row saw nothing there, when the first of them did]  (v in px/s)
        self._items: list[list] = []

    def update(self, rects: list[Rect], now: float, width: int, height: int,
               velocities: list[tuple[float, float]] | None = None, add_only: bool = False,
               kinds: list[str] | None = None) -> list[Rect]:
        """rects: this detection's boxes (unpadded); velocities: how fast each is moving, if
        known. A box that matches a held one replaces it (keeping its speed if none is given).
        add_only: a quick first result (the zoom check's sure finds, before their boxes are
        fitted): new boxes are added, but a held box it matches only stays alive - its place is
        left to the full result, so it doesn't hop between the quick box and the fitted one.
        kinds: what each box is, for a full result: then an older box of the same kind these cover
        most of (REPLACED) goes at once. Without that, every differently sized box of a part that
        moves stayed up for hold_ms: 16 boxes on video where a fresh look finds 3."""
        met, new = set(), []
        for k, raw in enumerate(rects):
            r = pad_and_clip(raw, self.padding, width, height, self.pad_ratio, self.shrink)
            if r is None:
                continue
            v = velocities[k] if velocities else None
            kind = kinds[k] if kinds else None
            new.append((r, kind))
            for item in self._items:
                if _iou(item, r) > 0.3:
                    if add_only:
                        item[4], item[9] = max(item[4], now + self.hold), None
                        break
                    item[:4] = r
                    item[4], item[9] = now + self.hold, None
                    item[10], item[11] = kind or item[10], 0
                    met.add(id(item))
                    if v is not None:
                        item[5:7] = v
                    break
            else:
                self._items.append([*r, now + self.hold, *(v or (0.0, 0.0)), None, [0.0, 0.0], None, kind, 0, 0.0])
                met.add(id(self._items[-1]))
        self._items = [i for i in self._items if i[4] > now]
        if kinds and not add_only:
            self._items = [i for i in self._items if id(i) in met or i[10] is None
                           or _covered(i, [r for r, kind in new if kind == i[10]]) < REPLACED]
        regions = [tuple(i[:4]) for i in self._items]
        return merge_touching(regions) if self.merge else regions

    def let_go(self, unchecked) -> None:
        """Drop the boxes whose picture was replaced by another one (move's gone), now that a scan
        of the new picture found nothing there. unchecked(rect, since): not fully scanned yet."""
        self._items = [i for i in self._items if i[9] is None or unchecked(tuple(i[:4]), i[9])]

    def unseen(self, scans: int, at: float, seen, unchecked) -> None:
        """A complete scan of the picture taken at `at` is in. A box goes once `scans` of them in a row had nothing
        there: seen(rect) counts anything, also what's too unsure to censor. unchecked(rect, since): not
        fully scanned since then (small content)."""
        for item in self._items:
            if seen(tuple(item[:4])):
                item[11] = 0
            else:
                item[11] += 1
                if item[11] == 1:
                    item[12] = at
        self._items = [i for i in self._items if i[11] < scans or at - i[12] < UNSEEN_S or unchecked(tuple(i[:4]), i[12])]

    def mark(self, rects: list[Rect], since: float) -> None:
        """These were found on a frame whose picture there has been replaced since (see let_go)."""
        for item in self._items:
            if any(_iou(item, r) > 0.3 for r in rects):
                item[9] = since

    def move(self, motion_of, dt: float, width: int, height: int, gone=None, now: float = 0.0) -> None:
        """Move every held box along with the picture. motion_of(rect) -> (dx, dy, zoom) or None
        (unknown: the box stays put and its remembered speed fades). gone(rect): whether there's
        another picture there now; the box stays all the same, until let_go."""
        from .tracking import move
        for item in self._items:
            m = motion_of(tuple(item[:4]))
            if m is None:
                if gone is not None and item[9] is None and gone(tuple(item[:4])):
                    item[9] = now
                item[5], item[6] = item[5] * 0.5, item[6] * 0.5
                continue
            moved = move(tuple(item[:4]), *m, width, height)
            still = moved == tuple(item[:4])  # below the noise threshold: not really moving
            if moved and not still:
                item[8][0] += m[0]
                item[8][1] += m[1]
            if moved:
                d = item[7]
                if d is not None:  # what's drawn moves with the picture too
                    d[0] += moved[0] - item[0]
                    d[1] += moved[1] - item[1]
                    d[2] += moved[0] + moved[2] - item[0] - item[2]
                    d[3] += moved[1] + moved[3] - item[1] - item[3]
                item[:4] = moved
            if dt > 0:  # smoothed speed, for drawing slightly ahead
                item[5] = 0.5 * item[5] + (0.0 if still else 0.5 * m[0] / dt)
                item[6] = 0.5 * item[6] + (0.0 if still else 0.5 * m[1] / dt)
                if abs(item[5]) < 5 and abs(item[6]) < 5:  # < 5 px/s: call it stopped
                    item[5] = item[6] = 0.0

    def view(self, lead: float, width: int, height: int) -> tuple[list[Rect], list[Rect]]:
        """(regions, boxes) to draw. A moving box is stretched to cover both where its picture
        was captured and where it will be `lead` seconds later, when the drawing reaches the
        screen, so fast motion can't slip out of it."""
        boxes = []
        now = time.perf_counter()
        px, share = self.unsure
        for item in self._items:
            x, y, w, h, until, vx, vy = item[:7]
            if share and (item[9] is not None or now - (until - self.hold) > UNSURE_S):
                gx, gy = px + w * share, px + h * share
                x, y, w, h = x - gx, y - gy, w + 2 * gx, h + 2 * gy
            ox, oy = vx * lead, vy * lead
            x0, y0 = max(0, int(x + min(0.0, ox))), max(0, int(y + min(0.0, oy)))
            x1 = min(width, int(x + w + max(0.0, ox) + 0.999))
            y1 = min(height, int(y + h + max(0.0, oy) + 0.999))
            if self.smooth_s > 0:
                d = item[7]
                if d is None:
                    d = item[7] = [float(x0), float(y0), float(x1), float(y1), now]
                else:
                    k = 1.0 - math.exp(-max(0.0, now - d[4]) / self.smooth_s)
                    # out at once, in gradually: never inside the box itself
                    d[0] = x0 if x0 <= d[0] else d[0] + (x0 - d[0]) * k
                    d[1] = y0 if y0 <= d[1] else d[1] + (y0 - d[1]) * k
                    d[2] = x1 if x1 >= d[2] else d[2] + (x1 - d[2]) * k
                    d[3] = y1 if y1 >= d[3] else d[3] + (y1 - d[3]) * k
                    d[4] = now
                x0, y0 = max(0, math.floor(d[0])), max(0, math.floor(d[1]))
                x1, y1 = min(width, math.ceil(d[2])), min(height, math.ceil(d[3]))
            if x1 > x0 and y1 > y0:
                boxes.append((x0, y0, x1 - x0, y1 - y0))
        return (merge_touching(boxes) if self.merge else boxes), boxes

    def _over(self, rect: Rect):
        """The held box overlapping rect most, or None."""
        best, most = None, 0
        for item in self._items:
            iw = min(rect[0] + rect[2], item[0] + item[2]) - max(rect[0], item[0])
            ih = min(rect[1] + rect[3], item[1] + item[3]) - max(rect[1], item[1])
            if iw > 0 and ih > 0 and iw * ih > most:
                best, most = item, iw * ih
        return best

    def kind(self, rect: Rect) -> str | None:
        """What was found in the held box most like rect."""
        best = max(self._items, key=lambda i: _iou(i, rect), default=None)
        return best[10] if best else None

    def kinds(self) -> set:
        """What was found in all the held boxes."""
        return {i[10] for i in self._items if i[10] is not None}

    def ahead(self, rect: Rect, lead: float) -> tuple[float, float]:
        """How far the held box overlapping rect most moves in lead seconds (0, 0 if none)."""
        best = self._over(rect)
        return (best[5] * lead, best[6] * lead) if best else (0.0, 0.0)

    def grid(self, rect: Rect) -> tuple[float, float]:
        """Where the mosaic grid of the censor over rect starts (effects._grid): that of the held
        box overlapping it most, which moves with the picture, so the mosaic slides with what it
        hides instead of shimmering over it."""
        best = self._over(rect)
        return tuple(best[8]) if best else (0.0, 0.0)

    def active(self) -> bool:
        return bool(self._items)

    def boxes(self) -> list[Rect]:
        """The individual padded boxes currently held (before merging) - for curved shapes."""
        return [tuple(i[:4]) for i in self._items]

    def keep(self, now: float) -> None:
        """Nothing expires for now (the overlay is visible to screen capture, so the scans can't
        see under it: what's censored stays censored)."""
        for item in self._items:
            item[4] = max(item[4], now + self.hold)

    def clear(self) -> None:
        self._items.clear()
