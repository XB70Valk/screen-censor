"""Follow censored areas between detections, so boxes move with the picture at screen rate.

Detection takes ~30 ms per frame (plus capture and drawing), so on a moving video a box drawn
from the last detection would trail behind what it should hide. Between detections we estimate
how the picture inside each box moved from one captured frame to the next (sparse optical flow:
Lucas-Kanade on a few dozen corner points, checked forwards and backwards, median motion and
zoom) and move the box with it. Fresh detections are also moved forward from the frame they were
made on to the newest frame before they are used. The next detection then corrects any drift.

Each frame is turned into a small grey image pyramid once (full, 1/2, 1/4, 1/8 size); each box
is followed on the level where the area around it is at most ~200 px across, so following a box
costs a fraction of a millisecond whatever its size.
"""
from __future__ import annotations

import cv2
import numpy as np

Rect = tuple[int, int, int, int]
_SIDE = 200          # the area around a box is followed at the pyramid level where it's this small
_LEVELS = 4
_MIN_POINTS = 5      # fewer trackable points than this: try whole-patch correlation instead
_FB_ERROR = 0.8      # px (small scale): points that don't flow back to where they started are dropped
_LK = dict(winSize=(15, 15), maxLevel=3,
           criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03))


def _room(rect: Rect) -> int:
    """How far the box may have moved and still be followed: 60% of its size, at least 72 px."""
    return int(max(72, 0.6 * max(rect[2], rect[3])))


def _search_area(rect: Rect, width: int, height: int) -> tuple[int, int, int, int]:
    """The box plus room for it to move on every side."""
    x, y, w, h = rect
    m = _room(rect)
    return max(0, x - m), max(0, y - m), min(width, x + w + m), min(height, y + h + m)


class Pyramid:
    """A frame as grey images at full, 1/2, 1/4 and 1/8 size (made once per frame)."""

    def __init__(self, frame: np.ndarray):
        g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        self.levels = [g]
        for _ in range(_LEVELS - 1):
            g = cv2.pyrDown(g)
            self.levels.append(g)
        self.height, self.width = frame.shape[:2]


def motion(prev: Pyramid, cur: Pyramid, rect: Rect, ring: bool = False) -> tuple[float, float, float] | None:
    """How the picture inside `rect` moved from frame `prev` to frame `cur`:
    (dx, dy, zoom) in full-size pixels, or None when it can't be told (flat colour, cut to a
    new scene, ...).
    ring=True: from the picture AROUND rect instead (not within a quarter of its size of it) - for
    when the inside can't be seen because the censor itself shows in the captures (shield.py)."""
    width, height = cur.width, cur.height
    x0, y0, x1, y1 = _search_area(rect, width, height)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    k = 0
    while k < _LEVELS - 1 and max(x1 - x0, y1 - y0) >> k > _SIDE:
        k += 1
    f = 1.0 / (1 << k)
    sx0, sy0, sx1, sy1 = x0 >> k, y0 >> k, max((x0 >> k) + 1, x1 >> k), max((y0 >> k) + 1, y1 >> k)
    g0 = prev.levels[k][sy0:sy1, sx0:sx1]
    g1 = cur.levels[k][sy0:sy1, sx0:sx1]
    if g0.shape != g1.shape or min(g0.shape) < 4:
        return None
    x0, y0 = sx0 << k, sy0 << k  # where the crop really starts, in full-size pixels

    # Track points from the middle of the box: its edges are padding and usually background.
    x, y, w, h = rect
    mask = np.zeros(g0.shape, np.uint8)
    if ring:
        mask[:] = 255
        mx0, my0 = int((x - 0.25 * w - x0) * f), int((y - 0.25 * h - y0) * f)
        mx1, my1 = int((x + 1.25 * w - x0) * f) + 1, int((y + 1.25 * h - y0) * f) + 1
        mask[max(0, my0):max(0, my1), max(0, mx0):max(0, mx1)] = 0
    else:
        mx0, my0 = int((x + 0.15 * w - x0) * f), int((y + 0.15 * h - y0) * f)
        mx1, my1 = int((x + 0.85 * w - x0) * f) + 1, int((y + 0.85 * h - y0) * f) + 1
        mask[max(0, my0):my1, max(0, mx0):mx1] = 255
    p0 = cv2.goodFeaturesToTrack(g0, maxCorners=60, qualityLevel=0.01, minDistance=3, mask=mask,
                                 blockSize=5)
    if p0 is not None and len(p0) >= _MIN_POINTS:
        p1, st1, _ = cv2.calcOpticalFlowPyrLK(g0, g1, p0, None, **_LK)
        back, st2, _ = cv2.calcOpticalFlowPyrLK(g1, g0, p1, None, **_LK)
        ok = (st1[:, 0] == 1) & (st2[:, 0] == 1) & (np.linalg.norm(back - p0, axis=2)[:, 0] < _FB_ERROR)
        if ok.sum() >= _MIN_POINTS:
            a, b = p0[ok, 0], p1[ok, 0]
            d = b - a
            dx, dy = np.median(d[:, 0]), np.median(d[:, 1])
            zoom = 1.0
            if len(a) >= 8:  # zoom = how distances between points changed (median of pairs)
                i = np.arange(len(a))
                j = (i + len(a) // 2) % len(a)
                da = np.linalg.norm(a[i] - a[j], axis=1)
                db = np.linalg.norm(b[i] - b[j], axis=1)
                good = da > 4
                if good.sum() >= 4:
                    zoom = float(np.clip(np.median(db[good] / da[good]), 0.85, 1.18))
            dx, dy = float(dx / f), float(dy / f)
            if max(abs(dx), abs(dy)) > 0.85 * _room(rect):
                return None  # further than it searched: can't be trusted
            return dx, dy, zoom
    # Few corners (smooth skin, blur): correlate the whole box area instead.
    if ring or min(g0.shape) < 16:  # (not for the ring: the censor itself is in the middle)
        return None
    win = cv2.createHanningWindow(g0.shape[::-1], cv2.CV_32F)
    (sx, sy), response = cv2.phaseCorrelate(g0.astype(np.float32), g1.astype(np.float32), win)
    # Correlation is only unambiguous for moves well inside the search area.
    if response < 0.15 or max(abs(sx), abs(sy)) / f > 0.5 * _room(rect):
        return None
    return sx / f, sy / f, 1.0


def move(rect: Rect, dx: float, dy: float, zoom: float, width: int, height: int) -> Rect | None:
    """The box shifted by (dx, dy) and scaled by zoom around its centre, clipped to the screen.
    Movements under half a pixel (and zooms under 0.5%) are measurement noise on a still
    picture and are ignored, so still boxes don't jitter (and don't make the overlay redraw)."""
    if abs(dx) < 0.5 and abs(dy) < 0.5 and abs(zoom - 1) < 0.005:
        return rect
    x, y, w, h = rect
    cx, cy = x + w / 2 + dx, y + h / 2 + dy
    nw, nh = w * zoom, h * zoom
    x0, y0 = max(0, int(round(cx - nw / 2))), max(0, int(round(cy - nh / 2)))
    x1, y1 = min(width, int(round(cx + nw / 2))), min(height, int(round(cy + nh / 2)))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return x0, y0, x1 - x0, y1 - y0


def follow(prev: Pyramid, cur: Pyramid, rect: Rect) -> Rect:
    """`rect` moved along with the picture from `prev` to `cur` (unchanged if unknown)."""
    m = motion(prev, cur, rect)
    if m is None:
        return rect
    return move(rect, *m, cur.width, cur.height) or rect
