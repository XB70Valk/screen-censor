"""Follow censored areas between detections, so boxes move with the picture at screen rate.

A video is scanned about 15 times a second, so a box drawn from the last detection would trail
behind what it should hide. Between detections we estimate
how the picture inside each box moved from one captured frame to the next (sparse optical flow:
Lucas-Kanade on a few dozen corner points, checked forwards and backwards, median motion and
zoom) and move the box with it. Fresh detections are also moved forward from the frame they were
made on to the newest frame before they are used. The next detection then corrects any drift.

A jump further than that search reaches (a wheel notch, a dragged window) has no answer there; then
the same patch is looked for on the whole screen (find). If it's nowhere, the scene has changed.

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
    """A frame as grey images at full, 1/2, 1/4 and 1/8 size (made once per frame, and only when
    something first measures motion on it: ~1.2 ms a 1080p frame that a scan's result drawn on
    its own frame, or a still screen, never needs)."""

    def __init__(self, frame: np.ndarray):
        self._frame = frame
        self._levels: list | None = None
        self.at = 0.0  # when the frame was taken (set by the loop)
        self.height, self.width = frame.shape[:2]

    @property
    def levels(self) -> list:
        frame = self._frame  # (first: another thread may be making them as well)
        if self._levels is None:
            g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            levels = [g]
            for _ in range(_LEVELS - 1):
                g = cv2.pyrDown(g)
                levels.append(g)
            self._levels, self._frame = levels, None
        return self._levels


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


_FOUND = 0.80       # how alike (-1..1) a patch must be to count as the same one found again
_CLEARLY = 0.05     # and how much better than the next best place


def find(prev: Pyramid, cur: Pyramid, rect: Rect) -> tuple[float, float, float] | None:
    """Where the picture inside `rect` on frame `prev` is on frame `cur`, however far it jumped:
    (dx, dy, 1.0), or None if it's nowhere to be seen (or could be in several places). Looked for on
    a coarse copy of the whole screen, then placed to the pixel. If all of it isn't there (partly
    scrolled off the screen), its halves are tried. ~1 ms."""
    x, y, w, h = rect
    halves = [(x, y, w, h // 2), (x, y + h - h // 2, w, h // 2), (x, y, w // 2, h), (x + w - w // 2, y, w // 2, h)]
    for part in [rect] + (halves if min(w, h) >= 32 else []):
        found = _find(prev, cur, part)
        if found is not None:
            return found
    return None


def _find(prev: Pyramid, cur: Pyramid, rect: Rect) -> tuple[float, float, float] | None:
    x0, y0 = max(0, rect[0]), max(0, rect[1])
    x1, y1 = min(prev.width, rect[0] + rect[2]), min(prev.height, rect[1] + rect[3])
    k = _LEVELS - 1
    while k > 0 and min(x1 - x0, y1 - y0) >> k < 10:
        k -= 1
    old, new = prev.levels[k], cur.levels[k]
    patch = old[y0 >> k:y1 >> k, x0 >> k:x1 >> k]
    if old.shape != new.shape or min(patch.shape, default=0) < 6 or patch.std() < 4:
        return None  # too small or too plain to recognise
    like = cv2.matchTemplate(new, patch, cv2.TM_CCOEFF_NORMED)
    _, best, _, (bx, by) = cv2.minMaxLoc(like)
    if best < _FOUND:
        return None
    ph, pw = patch.shape
    like[max(0, by - ph // 3):by + ph // 3 + 1, max(0, bx - pw // 3):bx + pw // 3 + 1] = -1
    if best - cv2.minMaxLoc(like)[1] < _CLEARLY:
        return None  # looks the same in several places (a pattern, rows of one thumbnail)
    # to the pixel: the full-size middle of the patch, around where the coarse copy put it
    dx, dy, room = (bx << k) - ((x0 >> k) << k), (by << k) - ((y0 >> k) << k), 2 << k
    cw, ch = min(x1 - x0, 160), min(y1 - y0, 160)
    cx, cy = (x0 + x1 - cw) // 2, (y0 + y1 - ch) // 2
    sx0, sy0 = max(0, cx + dx - room), max(0, cy + dy - room)
    area = cur.levels[0][sy0:cy + dy + ch + room, sx0:cx + dx + cw + room]
    patch = prev.levels[0][cy:cy + ch, cx:cx + cw]
    if area.shape[0] < ch or area.shape[1] < cw:
        return float(dx), float(dy), 1.0  # its middle is off the screen: the coarse place will do
    _, best, _, (bx, by) = cv2.minMaxLoc(cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED))
    if best < _FOUND - 0.1:
        return None
    return float(sx0 + bx - cx), float(sy0 + by - cy), 1.0


def nearby(prev: Pyramid, cur: Pyramid, rect: Rect) -> tuple[float, float] | None:
    """Where within reach (_room) the picture inside `rect` on frame `prev` fits best on frame `cur`:
    (dx, dy), to about a pixel. None: nothing to compare."""
    x0, y0 = max(0, rect[0]), max(0, rect[1])
    x1, y1 = min(prev.width, rect[0] + rect[2]), min(prev.height, rect[1] + rect[3])
    k = _LEVELS - 1
    while k > 0 and min(x1 - x0, y1 - y0) >> k < 12:
        k -= 1
    dx = dy = 0
    reach = _room(rect)
    while True:
        old, new = prev.levels[k], cur.levels[k]
        px, py = x0 >> k, y0 >> k
        patch = old[py:y1 >> k, px:x1 >> k]
        ax, ay = max(0, (x0 + dx - reach) >> k), max(0, (y0 + dy - reach) >> k)
        area = new[ay:((y1 + dy + reach) >> k) + 1, ax:((x1 + dx + reach) >> k) + 1]
        if min(patch.shape, default=0) < 4 or area.shape[0] < patch.shape[0] or area.shape[1] < patch.shape[1]:
            return None if reach == _room(rect) else (dx, dy)
        _, _, _, (bx, by) = cv2.minMaxLoc(cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED))
        dx, dy = (ax + bx - px) << k, (ay + by - py) << k
        if k == 0 or (x1 - x0) * (y1 - y0) >> 2 * k > 40000:  # (fine enough for something that big)
            return float(dx), float(dy)
        reach, k = 2 << k, k - 1


def replaced(prev: Pyramid, cur: Pyramid, rect: Rect) -> bool:
    """Whether `rect` shows a different picture now (not just a moved, blurred or dimmed one)."""
    return alike(prev, cur, rect) < 0.5


def alike(prev: Pyramid, cur: Pyramid, rect: Rect, dx: float = 0, dy: float = 0, least: float = 12) -> float:
    """How much `rect` on frame `prev` looks like itself on frame `cur`, if it moved by (dx, dy):
    -1 to 1, whatever its brightness. 1 too if there's nothing to compare or hardly a difference (under
    `least` grey levels on average)."""
    x, y, w, h = rect
    k = min(2, max(0, int(np.log2(max(1, min(w, h) / 8)))))
    if dx or dy:  # only what's on the screen on both
        dx, dy = round(dx), round(dy)
        x, y, w, h = (max(0, x, -dx), max(0, y, -dy), min(x + w, prev.width, prev.width - dx),
                      min(y + h, prev.height, prev.height - dy))
        w, h = w - x, h - y
        if min(w, h) < 8:
            return 1.0
    cut = np.s_[max(0, y) >> k:(y + h) >> k, max(0, x) >> k:(x + w) >> k]
    a, b = prev.levels[k][cut], cur.levels[k][cut]
    if dx or dy:
        t, l = (y + dy) >> k, (x + dx) >> k
        b = cur.levels[k][t:t + a.shape[0], l:l + a.shape[1]]
        a = a[:b.shape[0], :b.shape[1]]
    a, b = a.astype(np.float32), b.astype(np.float32)
    if a.shape != b.shape or min(a.shape, default=0) < 2 or float(np.abs(a - b).mean()) < least:
        return 1.0
    a, b = a - a.mean(), b - b.mean()
    return float((a * b).sum()) / float(np.sqrt((a * a).sum() * (b * b).sum()) + 1e-6)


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
