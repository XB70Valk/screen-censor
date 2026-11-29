"""Turn raw detections into stable censor boxes: pad them, clip them, hold them briefly,
and (optionally) merge boxes that touch into one solid block."""
from __future__ import annotations

import math
import time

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
        # [x, y, w, h, expires_at, vx, vy, drawn edges [x0, y0, x1, y1, t] or None]  (v in px/s)
        self._items: list[list] = []

    def update(self, rects: list[Rect], now: float, width: int, height: int,
               velocities: list[tuple[float, float]] | None = None) -> list[Rect]:
        """rects: this detection's boxes (unpadded); velocities: how fast each is moving, if
        known. A box that matches a held one replaces it (keeping its speed if none is given)."""
        for k, raw in enumerate(rects):
            r = pad_and_clip(raw, self.padding, width, height, self.pad_ratio, self.shrink)
            if r is None:
                continue
            v = velocities[k] if velocities else None
            for item in self._items:
                if _iou(item, r) > 0.3:
                    item[:4] = r
                    item[4] = now + self.hold
                    if v is not None:
                        item[5:7] = v
                    break
            else:
                self._items.append([*r, now + self.hold, *(v or (0.0, 0.0)), None])
        self._items = [i for i in self._items if i[4] > now]
        regions = [tuple(i[:4]) for i in self._items]
        return merge_touching(regions) if self.merge else regions

    def move(self, motion_of, dt: float, width: int, height: int) -> None:
        """Move every held box along with the picture. motion_of(rect) -> (dx, dy, zoom) or None
        (unknown: the box stays put and its remembered speed fades)."""
        from .tracking import move
        for item in self._items:
            m = motion_of(tuple(item[:4]))
            if m is None:
                item[5], item[6] = item[5] * 0.5, item[6] * 0.5
                continue
            moved = move(tuple(item[:4]), *m, width, height)
            still = moved == tuple(item[:4])  # below the noise threshold: not really moving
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
        for item in self._items:
            x, y, w, h, _, vx, vy = item[:7]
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
