"""Spotlight tease: while something on a monitor is censored, the whole monitor is hidden behind a
blur, except one round window that keeps moving over the safe parts of the picture.

Where the window goes depends on `motion` ([overlay] spotlight_motion):
"track" (default) - it's only ever on a body part the detector found that isn't censored (a face,
  feet, armpits, ... - one clear of the censored shapes, as far as its size allows), and stays on
  it, moving with the picture (video, scrolling). After 2-4 s it switches: it jumps quickly to
  another one (or stays, if that's the only one). With no such body part on the monitor, the
  window is closed and the whole monitor stays blurred.
"orbit":
  * Around what's censored, just missing it: it glides along the line where the window's
    see-through part comes within ~10 px of the censored shapes (from a distance map of them;
    its soft edge lies over them, where they're opaque anyway), changing speed, and turning back
    every few seconds.
  * To a face every 5-9 s, if the detector found one that's clear of the censored shapes (as far as
    its size allows), resting there 1.5-2.5 s before going back to circling.
Slips: every 3-6 s, while circling (orbit) or resting on a body part (track: it leans from the
part toward the nearest censored shape, see _lean), the window slips a little into what's censored (by up to
`slip` of its radius, [overlay] spotlight_slip, default 15%) for 1-1.8 s and back out, showing a
sliver of it. Only that far: the censored shapes, shrunk by the slip's depth right now, are always
drawn over everything, strongly blurred, so the window can never show more of them, even if it
lags behind a fast-moving picture. With slip 0 it never shows any of them. The rest of the screen is blurred by intensity
(BLUR); the censored shapes are always blurred far more (HIDDEN_BLUR), so even at "lightest" they
stay unrecognisable.

Speed: it all works at a quarter of the monitor's size (a blur doesn't need more) and is scaled up
once at the end, premultiplied, ~6-10 ms per redraw for a 2560x1440 monitor.
"""
from __future__ import annotations

import math
import random

import cv2
import numpy as np

F = 4  # works at 1/F of the monitor's size
# blur of the rest of the screen (Gaussian sigma, share of the monitor's short side) by intensity
BLUR = {"lightest": 0.004, "light": 0.007, "medium": 0.012, "heavy": 0.02, "max": 0.035}
# what's censored: always blurred this strongly (and at least 2.5x the rest), whatever the intensity
HIDDEN_BLUR = 0.06
FACES = ("FACE_FEMALE", "FACE_MALE")
# detector labels that aren't a body part to rest on (EYE: inside the face, which is one)
NOT_PARTS = ("EYE",)
# between slips the window's clear part stops this many px (plus the shapes' 8 px margin) short
# of what's censored
NEAR = 2.0
# track: how long it stays on a body part before switching (s), and how long it holds still on
# one the detector missed for a moment
HOLD_PART, LOST_S = (2.0, 4.0), 0.5


def _blur(img: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur; a strong one is done on a smaller copy (the same look, ~8x faster)."""
    if sigma <= 3:
        return cv2.GaussianBlur(img, (0, 0), max(0.8, sigma))
    k = max(2, int(sigma / 2))
    h, w = img.shape[:2]
    small = cv2.resize(img, (max(1, w // k), max(1, h // k)), interpolation=cv2.INTER_AREA)
    big = cv2.resize(cv2.GaussianBlur(small, (0, 0), sigma / k), (w, h), interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(big, (0, 0), k * 0.6)  # smooths the scaling's straight-line facets


def _runs(contour: np.ndarray, keep: np.ndarray) -> list[np.ndarray]:
    """Consecutive stretches of a closed contour's points where keep is true (wrapping around)."""
    if keep.all():
        return [contour]  # a closed loop
    start = int(np.argmin(keep))  # begin at a gap, so no stretch is split by the wrap
    c, k = np.roll(contour, -start, axis=0), np.roll(keep, -start).astype(np.int8)
    edges = np.flatnonzero(np.diff(np.concatenate([[0], k, [0]])))
    return [c[a:b] for a, b in zip(edges[::2], edges[1::2]) if b - a >= 3]


class Spotlight:
    """One per monitor. render() is called for every redraw while something is censored."""

    def __init__(self, seed: int | None = None):
        self._rng = random.Random(seed)
        self.reset()

    def reset(self) -> None:
        self.p = None          # window centre now (full px)
        self.q = None          # where it's heading on the path (full px)
        self.radius = 0.0      # window radius now (full px)
        self.mode = "orbit"    # "orbit" or "face"
        self.until = 0.0       # face: when to go back to circling
        self.face = None       # face: its centre (followed as it moves)
        self.next_face = 0.0
        self.next_flip = 0.0
        self.dir = 1
        self.last_t = None
        self.where = "none"    # for tests / logs: "orbit", "face" or "none"
        self.next_slip = 0.0   # slips into what's censored: when the next one starts,
        self.slip_from = self.slip_len = 0.0  # when this one started, how long it lasts
        self.depth = 0.0       # how far (full px) the window may reach into what's censored now
        self.motion = None     # "track" or "orbit" (what the state below is for)
        self.anchor = None     # track: the body part it's on - {"part": centre}
        self.moving = False    # track: on its way to a new spot

    # --- planning ---------------------------------------------------------------------------

    def _path(self, dist: np.ndarray, d0: float, margin: float) -> list[np.ndarray]:
        """Stretches of points (low-res x, y) where a window of radius d0 just touches the
        censored shapes, at least margin from the monitor's edges."""
        safe = (dist >= d0).astype(np.uint8)
        m = int(math.ceil(margin))
        if m:
            safe[:m], safe[-m:], safe[:, :m], safe[:, -m:] = 0, 0, 0, 0
        contours, _ = cv2.findContours(safe, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
        runs = []
        for c in contours:
            c = c[:, 0, :]
            # only the part that runs along the censored shapes, not along the screen's edges
            keep = dist[c[:, 1], c[:, 0]] <= d0 + 1.5
            runs += _runs(c, keep)
        return runs

    @staticmethod
    def _nearest(runs: list[np.ndarray], pt: np.ndarray) -> tuple[int, float]:
        best, bk, bi = None, 0, 0
        for k, r in enumerate(runs):
            d = ((r - pt) ** 2).sum(1)
            i = int(np.argmin(d))
            if best is None or d[i] < best:
                best, bk, bi = d[i], k, i
        return bk, float(bi)

    def _plan(self, dist, runs, faces, short, r, gap, t, dt) -> tuple[np.ndarray | None, float]:
        """(where the window should be now (full px), its radius) or (None, 0) to close it."""
        def low(pt):  # full px -> low-res px
            return (pt + 0.5) / F - 0.5

        def full(pt):
            return (pt + 0.5) * F - 0.5

        def room(pt):  # radius a window at pt can have without touching the censored shapes
            x, y = np.clip(np.round(low(pt)).astype(int), 0, [dist.shape[1] - 1, dist.shape[0] - 1])
            return float(dist[y, x]) * F - gap

        safe_faces = []
        for fx, fy, fw, fh in faces:
            c = np.array([fx + fw / 2, fy + fh / 2], np.float32)
            if room(c) >= 0.4 * r:  # a smaller window on a face that's close to what's censored
                safe_faces.append(c)

        # visit a face now and then
        if self.mode == "orbit" and safe_faces and t >= self.next_face:
            self.mode, self.until = "face", t + self._rng.uniform(1.5, 2.5)
            self.face = safe_faces[self._rng.randrange(len(safe_faces))]
        if self.mode == "face":
            near = min(safe_faces, key=lambda c: float(((c - self.face) ** 2).sum()), default=None)
            if near is None or float(((near - self.face) ** 2).sum()) > (2 * r) ** 2 or t >= self.until:
                self.mode = "orbit"  # done, or the face is gone / no longer clear
                self.next_face = t + self._rng.uniform(5, 9)
                self.q = None        # rejoin the path where the window is
            else:
                self.face = near
                self.where = "face"
                return near, min(r, room(near))

        if not runs:
            self.where = "none"
            return None, 0.0
        # circle: follow the path from where the window was heading
        if t >= self.next_flip:
            self.dir = -self.dir
            self.next_flip = t + self._rng.uniform(2.5, 6.0)
        k, i = self._nearest(runs, low(self.q if self.q is not None else self.p))
        run = runs[k]
        speed = short * 0.2 * (0.6 + 0.4 * math.sin(t * 0.9))  # full px / s, varies smoothly
        i += self.dir * speed * dt / F  # path points are ~1 low-res px apart
        closed = len(run) > 8 and float(((run[0] - run[-1]) ** 2).sum()) <= 2.5
        if closed:
            i %= len(run)
        elif not 0 <= i <= len(run) - 1:
            self.dir = -self.dir  # end of a stretch (the screen's edge): turn back
            i = min(max(i, 0.0), len(run) - 1.0)
        a, b = run[int(i)], run[min(len(run) - 1, int(i) + 1)]
        self.q = full(a + (b - a) * (i - int(i))).astype(np.float32)
        self.where = "orbit"
        return self.q, r

    def _track(self, parts, r, room, t):
        """Track mode: (where the window should be now (full px), its radius) or (None, 0) when
        there's no body part to be on (then the whole monitor stays blurred)."""
        if self.anchor is not None and t < self.until:
            got = self._follow(parts, r, room, t)
            if got[0] is not None:
                return got
        old = self.anchor  # time to switch, or the part it was on is gone
        self.anchor = self._pick(parts, r, room, old)
        if self.anchor is None:
            self.where = self.mode = "none"
            return None, 0.0
        self.until = t + self._rng.uniform(*HOLD_PART)
        self.moving = old is None or float(np.hypot(*(self.anchor["part"] - old["part"]))) > 1
        return self._follow(parts, r, room, t)

    def _follow(self, parts, r, room, t):
        """Where the part the window is on is now (it moves with the picture). A part the detector
        missed for a moment is held where it was for up to LOST_S."""
        a = self.anchor
        near = min(parts, key=lambda c: float(((c - a["part"]) ** 2).sum()), default=None)
        if near is None or float(((near - a["part"]) ** 2).sum()) > r * r or room(near) < 0.4 * r:
            a.setdefault("lost", t)
            if t - a["lost"] > LOST_S or room(a["part"]) < 0.4 * r:
                return None, 0.0  # gone, or no longer clear of what's censored
            near = a["part"]
        else:
            a.pop("lost", None)
        a["part"] = near
        self.where = self.mode = "part"
        return near, min(r, room(near))

    def _lean(self, centre, rad, cens, dist, gap, slip, s):
        """Track mode, mid-slip: the window leans from the body part toward the nearest censored
        shape, so its clear part reaches `slip` of its radius past their real edge (s: how far
        into the slip, 0..1), but never so far that it leaves the part's centre."""
        self.depth = slip * rad * s  # how far it may show into them (the opaque core is shrunk by this)
        lc = np.round((centre + 0.5) / F - 0.5).astype(int)
        span = int(dist[min(lc[1], dist.shape[0] - 1), min(lc[0], dist.shape[1] - 1)]) + 2
        x0, y0 = max(0, lc[0] - span), max(0, lc[1] - span)
        ys, xs = np.nonzero(cens[y0:lc[1] + span + 1, x0:lc[0] + span + 1])
        if not len(xs):
            return centre
        k = int(np.argmin((xs + x0 - lc[0]) ** 2 + (ys + y0 - lc[1]) ** 2))
        d = (np.array([xs[k] + x0, ys[k] + y0], np.float32) - lc) * F
        n = float(np.hypot(*d))
        if n < 1:
            return centre
        feather = max(1.5 * F, 0.25 * rad)
        # from just clear of them (soft edge outside, gap) to the clear part `depth` + 8 px inside
        # the margin they're drawn with
        shift = min(gap + feather + 8 + self.depth, 0.8 * rad) * s
        return centre + d / n * shift

    def _pick(self, parts, r, room, old):
        """A body part to be on: another one than now, if there's one."""
        clear = [c for c in parts if room(c) >= 0.4 * r]
        if old is not None:
            clear = [c for c in clear if float(np.hypot(*(c - old["part"]))) > r] or clear
        return {"part": clear[self._rng.randrange(len(clear))]} if clear else None

    # --- drawing ------------------------------------------------------------------------------

    def _slip(self, t: float) -> float:
        """0..1: how far into a slip the window is now (0 between slips), rising and falling
        smoothly."""
        if t >= self.slip_from + self.slip_len and t >= self.next_slip:
            self.slip_from, self.slip_len = t, self._rng.uniform(1.0, 1.8)
            self.next_slip = t + self.slip_len + self._rng.uniform(3.0, 6.0)
        u = (t - self.slip_from) / self.slip_len if self.slip_len else 1.0
        # in over the first ~15%, held, out over the last ~15%
        return min(1.0, 2.5 * math.sin(math.pi * u)) if 0 <= u < 1 else 0.0

    def render(self, frame: np.ndarray, built: list, faces: list, intensity: str,
               t: float, slip: float = 0.0, motion: str = "track") -> np.ndarray | None:
        """frame: the monitor (BGR); built: the censored shapes [(rect, mask)]; faces: boxes of
        body parts that aren't censored (faces and others); slip: how far the window slips into
        what's censored now and then (share of its radius, 0 = never); motion: "track" or "orbit".
        Returns the whole monitor as premultiplied BGRA (for a QImage), or None
        (nothing censored)."""
        if not built or motion != self.motion:
            self.reset()
            self.motion = motion
        if not built:
            return None
        H, W = frame.shape[:2]
        sw, sh = -(-W // F), -(-H // F)
        short = min(W, H)
        dt = 0.0 if self.last_t is None else min(0.1, max(0.0, t - self.last_t))
        self.last_t = t

        # censored shapes at low res: anything a shape touches counts, plus 2 px (8 full px)
        cens = np.zeros((sh, sw), np.uint8)
        sizes = []
        for (x, y, w, h), m in built:
            sizes.append(min(w, h))
            lx0, ly0 = x // F, y // F
            lx1, ly1 = min(sw, -(-(x + w) // F)), min(sh, -(-(y + h) // F))
            if lx1 > lx0 and ly1 > ly0:
                small = cv2.resize(m, (lx1 - lx0, ly1 - ly0), interpolation=cv2.INTER_AREA)
                np.maximum(cens[ly0:ly1, lx0:lx1], small, out=cens[ly0:ly1, lx0:lx1])
        cens = cv2.dilate((cens > 0).astype(np.uint8) * 255, np.ones((5, 5), np.uint8))

        # window size from the censored areas' size; where it can go
        # (a big window: 45% of the largest censored area, 12-25% of the monitor's short side; if
        # there's no room for it beside what's censored, a smaller one)
        dist = cv2.distanceTransform(255 - cens, cv2.DIST_L2, 5)
        full_r = min(max(0.45 * max(sizes), 0.12 * short), 0.25 * short)
        if self.p is None:
            self.next_slip = t + self._rng.uniform(2.0, 4.0)
        s = self._slip(t) if slip > 0 and self.mode in ("orbit", "part") and not self.moving else 0.0
        for share in (1.0, 0.75, 0.55):
            r = full_r * share
            gap = max(6.0, min(14.0, 0.05 * r))  # room a face visit keeps from them
            # Between slips the window's clear part (inside its soft edge, which fades over the
            # outer quarter) stops NEAR px short of the censored shapes' margin here (which is
            # 8 px past their real edge); its soft edge lies over them, where they're opaque
            # anyway. Mid-slip the clear part reaches `depth` past their real edge.
            self.depth = slip * r * s
            touch = r - max(1.5 * F, 0.25 * r) + NEAR
            reach = touch - NEAR - 8 - self.depth
            runs = self._path(dist, max(1.0, (touch + (reach - touch) * s) / F), 0.25 * r / F)
            if runs:
                break
        if self.p is None:
            self.next_face = t + self._rng.uniform(1.0, 3.0)
            self.next_flip = t + self._rng.uniform(2.5, 6.0)
            if runs:
                run = runs[self._rng.randrange(len(runs))]
                self.p = ((run[self._rng.randrange(len(run))] + 0.5) * F - 0.5).astype(np.float32)
            else:
                self.p = np.array([W / 2, H / 2], np.float32)
        if motion == "track":
            def room(pt):  # radius a window at pt can have without touching what's censored
                x, y = np.clip(np.round((pt + 0.5) / F - 0.5).astype(int), 0, [sw - 1, sh - 1])
                return float(dist[y, x]) * F - gap
            parts = [np.array([fx + fw / 2, fy + fh / 2], np.float32) for fx, fy, fw, fh in faces]
            target, want = self._track(parts, r, room, t)
            self.depth = 0.0  # nothing of what's censored shows unless it leans
            if target is not None and s > 0 and not self.moving:
                target = self._lean(target, want, cens, dist, gap, slip, s)
            if target is not None:
                step = target - self.p
                far = float(np.hypot(*step))
                if dt == 0.0:
                    self.p = target.astype(np.float32)
                    self.moving = False
                elif self.moving:  # switching: a quick jump (~0.2-0.4 s across a monitor)
                    limit = short * 4.0 * dt
                    if far > limit:
                        self.p = self.p + step * (limit / far)
                    else:
                        self.p = self.p + step * min(1.0, dt * 20)
                    if far < 0.02 * short:
                        self.moving = False
                else:  # on it: move with it, smoothing out only the detector's jitter
                    self.p = self.p + step * min(1.0, dt * 25)
        else:
            target, want = self._plan(dist, runs, faces, short, r, gap, t, dt)
        if target is not None and motion != "track":
            # glide there: close behind the path, faster (but not instantly) to a face and back
            step = target - self.p
            far = float(np.hypot(*step))
            limit = short * 1.2 * dt
            if far > limit > 0:
                step *= limit / far
            self.p = self.p + step * min(1.0, dt * 14 if far <= limit else 1.0)
        # open / close / resize smoothly (straight away on the first frame)
        if dt == 0.0:
            self.radius = want
        else:
            self.radius += (want - self.radius) * min(1.0, dt * 6)

        # the picture: blurred by intensity; the censored shapes strongly blurred
        small = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA)
        sigma = BLUR.get(intensity, BLUR["medium"]) * short / F
        back = _blur(small, sigma)
        hidden = _blur(small, max(HIDDEN_BLUR * short / F, 2.5 * sigma))
        # blended over a soft edge (a hard one shows quarter-size steps); the shapes' real edge is
        # 2 px inside cens, where it's already ~90% the strong blur
        wgt = cv2.GaussianBlur(cens, (0, 0), 1.5).astype(np.float32) * (1 / 255)
        back = cv2.blendLinear(hidden, back, wgt, 1.0 - wgt)

        # opaque everywhere but the window (soft edge); the censored shapes always opaque, except
        # (mid-slip) their outer edge, as deep as the slip goes now
        alpha = np.full((sh, sw), 255, np.uint8)
        rl = self.radius / F
        if rl >= 1.0:
            cx, cy = (self.p + 0.5) / F - 0.5
            feather = max(1.5, 0.25 * rl)
            x0, x1 = max(0, int(cx - rl) - 1), min(sw, int(cx + rl) + 2)
            y0, y1 = max(0, int(cy - rl) - 1), min(sh, int(cy + rl) + 2)
            if x1 > x0 and y1 > y0:
                yy, xx = np.mgrid[y0:y1, x0:x1].astype(np.float32)
                d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
                a = np.clip((d - (rl - feather)) * (255 / feather), 0, 255).astype(np.uint8)
                np.minimum(alpha[y0:y1, x0:x1], a, out=alpha[y0:y1, x0:x1])
        core = cens
        if self.depth >= F:  # reach only this far in from the shapes' real edge (8 px inside cens)
            k = 2 * int(round((self.depth + 8) / F)) + 1
            core = cv2.erode(cens, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
            core = cv2.GaussianBlur(core, (0, 0), 1.0)  # a smooth edge where the window crosses it
        np.maximum(alpha, core, out=alpha)

        # premultiplied BGRA, scaled up once (premultiplied colour scales correctly)
        bgr = cv2.multiply(back, cv2.merge([alpha, alpha, alpha]), scale=1 / 255)
        bgra = cv2.merge([bgr, alpha])
        return cv2.resize(bgra, (W, H), interpolation=cv2.INTER_LINEAR)
