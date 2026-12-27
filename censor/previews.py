"""Little pictures of the censor styles, for the control panel (panel.py).

The styles effects.py can draw are drawn by it. The ones only the graphics card's shaders draw (gpu_draw.py) are
worked out here again, simply, from the same numbers: the panel must never need the card, which is busy censoring.
Everything is drawn on a made-up picture (a sunset), never on what's on the screen.
"""
from __future__ import annotations

import functools
import math

import cv2
import numpy as np

from . import effects, gpu_draw, shapes
from .config import STYLES, TEASE_VISIBLE


@functools.lru_cache(maxsize=8)
def scene(w: int, h: int) -> np.ndarray:
    """A sunset over the sea (h, w, 3) BGR: colours, edges and small details, so every style has something to hide."""
    k = 2  # drawn larger, for smooth edges
    W, H = w * k, h * k
    y = np.linspace(0, 1, H)[:, None]
    stops = [0, .30, .52, .62, 1]
    sky = np.array([(96, 38, 52), (142, 66, 168), (110, 130, 246), (150, 206, 255), (150, 206, 255)], np.float32)
    img = np.stack([np.interp(y, stops, sky[:, c]) for c in range(3)], -1).repeat(W, 1).astype(np.uint8)
    sea, sun = int(.62 * H), (int(.62 * W), int(.50 * H))
    cv2.circle(img, sun, int(.17 * H), (190, 238, 255), -1, cv2.LINE_AA)
    rng = np.random.default_rng(4)
    for depth, (base, tall, color) in enumerate((((.56), .20, (128, 62, 104)), ((.63), .15, (92, 40, 66)))):
        x = np.arange(W)
        hill = sum(np.sin(x / W * f * math.pi + p) * a for f, p, a in ((2.3, 1.1 + depth * 2, .5), (5.1, .4 + depth, .3), (13, depth, .1)))
        top = ((base - tall * (.45 + .5 * hill)) * H).astype(int)
        cv2.fillPoly(img, [np.vstack([np.c_[x, top], [[W, sea + 2], [0, sea + 2]]]).astype(np.int32)], color, cv2.LINE_AA)
    water = np.linspace(0, 1, H - sea)[:, None, None]
    img[sea:] = ((1 - water) * (150, 128, 214) + water * (84, 34, 48)).astype(np.uint8)
    for n in range(46):  # the sun on the water, and small waves
        yy = int(sea + (H - sea) * rng.random() ** 1.3)
        near = (yy - sea) / (H - sea)
        long = int(W * (.02 + .10 * near) * (.5 + rng.random()))
        shine = n < 28
        xx = int(sun[0] + (rng.normal() * (.05 + .07 * near) if shine else rng.random() - .62) * W)
        cv2.line(img, (xx - long, yy), (xx + long, yy), (196, 224, 255) if shine else (150, 84, 116), max(1, int(H * (.004 + .008 * near))), cv2.LINE_AA)
    bx, by, b = int(.24 * W), int(.80 * H), .11 * H  # a sailing boat, in front
    cv2.fillPoly(img, [np.array([(bx - 1.3 * b, by), (bx + 1.3 * b, by), (bx + .9 * b, by + .45 * b), (bx - .9 * b, by + .45 * b)], np.int32)], (40, 22, 30), cv2.LINE_AA)
    cv2.fillPoly(img, [np.array([(bx, by - 3 * b), (bx, by - .2 * b), (bx + 1.4 * b, by - .2 * b)], np.int32)], (232, 240, 250), cv2.LINE_AA)
    cv2.fillPoly(img, [np.array([(bx - .15 * b, by - 2.5 * b), (bx - .15 * b, by - .2 * b), (bx - 1.1 * b, by - .2 * b)], np.int32)], (120, 130, 240), cv2.LINE_AA)
    for bird in ((.38, .17), (.44, .12), (.50, .20)):
        cx, cy, r = int(bird[0] * W), int(bird[1] * H), int(.03 * H)
        for side in (-1, 1):
            cv2.ellipse(img, (cx + side * r, cy), (r, int(.7 * r)), 0, 200, 340, (60, 24, 40), max(1, H // 160), cv2.LINE_AA)
    return cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)


class Preview:
    """One style on a picture. mouse: where it is on the picture, or None."""

    def __init__(self):
        self.peek, self.steam, self.shy = gpu_draw._Peek(), gpu_draw._Steam(), gpu_draw._Shy()

    def draw(self, frame: np.ndarray, rect, look: dict, t: float, mouse=None) -> np.ndarray:
        """The censor for rect as (h, w, 3) BGR."""
        style = look.get("style", "pixelate")
        if style == "label":
            return frame[rect[1]:rect[1] + rect[3], rect[0]:rect[0] + rect[2]] * 0 + effects._fill(1, 1, effects.color_bgr(look.get("color", "black")))
        if style not in CARD_ONLY:
            return effects.apply(frame, rect, look, t)
        x, y, w, h = rect
        crop, short = frame[y:y + h, x:x + w], min(w, h)
        see = TEASE_VISIBLE.get(look.get("intensity", "medium"), 0.45)
        block = effects._block(w, h, look.get("intensity", "medium"), look.get("strength", 16))
        cells = lambda size: effects._pixelated(frame, rect, effects._step(size))  # noqa: E731
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        at = None if mouse is None else (mouse[0] - x, mouse[1] - y)
        on = at is not None and 0 <= at[0] < w and 0 <= at[1] < h
        away = np.full((h, w), 1e6, np.float32) if at is None else np.hypot(xx - at[0], yy - at[1])
        smooth = lambda a, b, v: (lambda k: k * k * (3 - 2 * k))(np.clip((v - a) / (b - a), 0, 1))  # noqa: E731
        if style in ("almost", "shy"):
            haze = effects._blurred_at(frame, rect, effects._step(max(4, int(short * .09))))
        if style == "almost":
            return _through(crop, haze, effects.almost_visibility(look, see, t))
        if style == "shy":
            far = 1e6 if at is None else math.hypot(max(-at[0], at[0] - w, 0), max(-at[1], at[1] - h, 0))
            shut = self.shy.update(t, max(0.0, min(1.0, 1 - far / (.7 * short + 40))))
            return _through(crop, haze, see * (1 - shut))
        if style in ("peek", "spotlight"):
            wide, clear = max(12, short * (.12 + .3 * see)), min(.95, see + .25)
            if style == "peek":
                return _through(crop, cells(block), clear * self.peek.update(t, on) * (1 - smooth(.7, 1, away / wide)))
            cx, cy = w * (.5 + .34 * math.sin(t * .9)), h * (.5 + .26 * math.sin(t * 1.4))
            dim = (cells(max(4, block)) * .55).astype(np.uint8)
            return _through(crop, dim, 1 - smooth(.8, 1, np.hypot(xx - cx, yy - cy) / (.34 * short)))
        if style in ("steam", "smoke"):
            wide = max(9, short * (.03 + .17 * see))
            whole, clear = gpu_draw.Item((0, 0, w, h), [(shapes.BOX, (0, 0, w, h), None)], look), min(.95, see + .25)
            trail = np.frombuffer(self.steam.update(t, at or (-1e4, -1e4), wide, on, [whole], see / clear), np.float32).reshape(-1, 4)
            wiped = np.zeros((h, w), np.float32)
            for k in np.flatnonzero(trail[:, 3] > 0):  # (as the shader: each place, and the way there from the one before)
                to = trail[k]
                before = trail[k - 1] if to[2] > 0 else to
                lo = np.maximum(np.minimum(to[:2], before[:2]) - abs(to[2]), 0).astype(int)
                hi = np.maximum(np.maximum(to[:2], before[:2]) + abs(to[2]) + 1, 0).astype(int)
                part = np.s_[lo[1]:hi[1], lo[0]:hi[0]]
                way, ax, ay = to[:2] - before[:2], xx[part] + .5 - before[0], yy[part] + .5 - before[1]
                u = np.clip((ax * way[0] + ay * way[1]) / max(float(way @ way), 1e-3), 0, 1)
                wiped[part] = np.maximum(wiped[part], (before[3] + (to[3] - before[3]) * u)
                                         * (1 - smooth(.55, 1, np.hypot(ax - u * way[0], ay - u * way[1]) / abs(to[2]))))
            if style == "smoke":
                puff, soft = max(12.0, short * .22), effects._blurred_at(frame, rect, effects._step(max(3, int(short * .05))))
                n = cv2.addWeighted(_puffs(xx / puff + .3 * t, yy / puff - .3 * t), .6, _puffs(xx / puff * 2.1 - .2 * t, yy / puff * 2.1 - .5 * t), .4, 0)
                grey = 51 + 168 * smooth(.3, .7, n)[:, :, None]
                return _through(crop, (soft * .22 + .78 * grey).astype(np.uint8), clear * wiped * np.clip(.45 + 1.5 * wiped - .9 * n, 0, 1))
            fog = cv2.convertScaleAbs(effects._blurred_at(frame, rect, effects._step(max(3, int(short * .05)))), alpha=.4, beta=.6 * 232)
            return _through(crop, fog, min(.95, see + .25) * wiped)
        if style == "hologram":
            fine, line = effects._step(max(3, int(short * .04))), max(4, int(short * .03))
            light = cv2.transform(cells(fine), effects._LUMA).reshape(h, w).astype(np.float32) / 255
            lines = .5 + .5 * np.sin((yy + t * 16) * 2 * math.pi / line)
            beam = np.clip(1 - np.abs((yy / h * .8 - t * .22) % 1 - .5) * 9, 0, 1)[:, :, None]
            c = (light * (1 - .45 * lines) + .1)[:, :, None] * np.array((255, 209, 41), np.float32) + beam * np.array((107, 89, 26), np.float32)
            return _through(crop, np.clip(c, 0, 255).astype(np.uint8), min(.95, 1.6 * see) * lines * (1 - .6 * beam[:, :, 0]))
        if style == "shatter":
            size, rng = max(12, int(short * .24)), np.random.default_rng(5)
            gx, gy = (xx // size).astype(int), (yy // size).astype(int)
            lot = rng.random((6, h // size + 3, w // size + 3)).astype(np.float32)
            best, second, mine = np.full((h, w), 9e9, np.float32), np.full((h, w), 9e9, np.float32), np.zeros((2, h, w), int)
            for dy in (0, 1, 2):
                for dx in (0, 1, 2):
                    ix, iy = gx + dx, gy + dy  # (the lots begin one before the picture)
                    away2 = np.hypot(xx - (ix - .5 + (lot[0][iy, ix] - .5) * .86) * size, yy - (iy - .5 + (lot[1][iy, ix] - .5) * .86) * size)
                    near = away2 < best
                    second = np.where(near, best, np.minimum(second, away2))
                    mine[0][near], mine[1][near] = iy[near], ix[near]
                    best = np.where(near, away2, best)
            turn, far = lot[2][mine[0], mine[1]] * 2 * math.pi, size * (.62 + .4 * lot[3][mine[0], mine[1]])
            ox, oy = np.cos(turn) * far, np.sin(turn) * far
            fx, fy = np.where((xx + ox < 0) | (xx + ox >= w), xx - ox, xx + ox), np.where((yy + oy < 0) | (yy + oy >= h), yy - oy, yy + oy)
            shards = cv2.remap(cells(max(2, int(short * (.06 - .06 * see)))), fx.astype(np.float32), fy.astype(np.float32), cv2.INTER_NEAREST, borderValue=(64, 64, 64))
            shards = np.clip(shards * (.78 + .34 * lot[4][mine[0], mine[1]])[:, :, None], 0, 255).astype(np.uint8)
            return _lit(shards, .85 * np.clip(1.7 - (second - best) * .6, 0, 1))
        if style == "searchlight":
            wide = max(6, short * (.05 + .2 * see))
            along = effects.sweep(t / gpu_draw.SWEEP_S) * (.906 * w + .423 * h + 2 * wide) - wide
            k = np.abs(.906 * xx + .423 * yy - along) / wide
            return _through(crop, _lit(cells(block), .5 * np.clip(1 - np.abs(k - 1) * 4, 0, 1)), min(.95, see + .3) * (1 - smooth(.75, 1, k)))
        if style == "tide":
            out = max(0.0, 1 - see * effects.tide(t / gpu_draw.TIDE_S)) ** .5
            ux, uy = (xx + .5) / w * 2 - 1, (yy + .5) / h * 2 - 1
            r, g = (ux ** 8 + uy ** 8) ** .125, np.arctan2(uy, ux)
            shore = out + (1 - out) * .35 * (.6 * np.sin(5 * g + t * 1.7) + .4 * np.sin(9 * g - t * 1.1))
            if out > .995:
                return cells(block)
            return _through(crop, _lit(cells(block), .45 * np.clip(1 - np.abs(r - shore) / .05, 0, 1)), smooth(0, .04, r - shore))
        fine = max(2, int(short * (.045 - .04 * see)))  # the puzzle's: its pieces are a whole number of these
        size = max(8, int(short * .09)) if style == "tiles" else max(4, round(short / 6 / fine)) * fine
        gx, gy = (xx // size).astype(int), (yy // size).astype(int)
        ids = np.random.default_rng(3).random((8, h // size + 1, w // size + 1))
        if style == "tiles":
            u = t / gpu_draw.TILE_S + ids[0]
            n, part = u.astype(int), u % 1
            lot = np.take_along_axis(ids[1:], (n % 7)[None], 0)[0]
            gap = np.where(lot < .8 * see, np.sin(np.pi * part), 0)[gy, gx]
            dx = np.abs((xx % size + .5) / size - .5) * 2
            turned = np.where(gap > 0, .55 + .45 * np.clip((dx - gap) / np.maximum(1 - gap, .05), 0, 1), 1)  # darker as it turns
            return _through(crop, _lit(cells(size), 1 - turned, 0), (dx < gap).astype(np.float32))
        # puzzle: pieces that show one near them, in a new order every SHUFFLE_S
        n = (t / gpu_draw.SHUFFLE_S + ids[0]).astype(int) % 3
        ox, oy = (np.take_along_axis(ids[1 + 3 * a:4 + 3 * a], n[None], 0)[0] * 4.99 - 2 for a in range(2))
        ox, oy = ox.astype(int), oy.astype(int)
        ox[(ox == 0) & (oy == 0)] = 1
        fx, fy = xx + ox[gy, gx] * size, yy + oy[gy, gx] * size
        fx, fy = np.where((fx < 0) | (fx >= w), 2 * xx - fx, fx), np.where((fy < 0) | (fy >= h), 2 * yy - fy, fy)  # beside it: the other way
        pieces = cv2.remap(effects._pixelated(frame, rect, fine), fx.astype(np.float32), fy.astype(np.float32), cv2.INTER_NEAREST, borderValue=(64, 64, 64))
        in_x, in_y = xx % size, yy % size
        rim = np.minimum(np.minimum(in_x, in_y), size - 1 - np.maximum(in_x, in_y)) < fine
        return _lit(pieces, .45 * rim, 0)


CARD_ONLY = frozenset({"peek", "spotlight", "almost", "tiles", "searchlight", "tide", "steam", "shy", "puzzle", "smoke", "shatter", "hologram"})
MOVES = CARD_ONLY - {"shatter"} | {"pulse", "heartbeat", "static", "glitch", "curtain"}  # (the shards hardly do)
MOUSE = frozenset({"peek", "steam", "shy", "smoke"})  # they answer to the mouse
assert MOVES <= STYLES.keys()


@functools.lru_cache(maxsize=1)
def _noise() -> np.ndarray:
    """Soft noise that repeats, 0..1: 16 bumps across."""
    n = np.random.default_rng(6).random((16, 16)).astype(np.float32)
    big = cv2.resize(np.tile(n, (3, 3)), None, fx=8, fy=8, interpolation=cv2.INTER_CUBIC)
    return np.clip(big[128:256, 128:256], 0, 1)


def _puffs(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    return cv2.remap(_noise(), (u * 8 % 128).astype(np.float32), (v * 8 % 128).astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)


def _through(crop: np.ndarray, cover: np.ndarray, clear) -> np.ndarray:
    """cover, with `clear` (0..1, one number or one per pixel) of the picture showing through."""
    if np.isscalar(clear):
        return effects._mix(crop, cover, min(1.0, max(0.0, float(clear))))
    k = np.ascontiguousarray(clear, np.float32)
    return cv2.blendLinear(np.ascontiguousarray(crop), np.ascontiguousarray(cover), k, 1 - k)


def _lit(cover: np.ndarray, white: np.ndarray, to: int = 255) -> np.ndarray:
    return cv2.blendLinear(np.full_like(cover, to), np.ascontiguousarray(cover), white.astype(np.float32), (1 - white).astype(np.float32))


def shape(kind: str, w: int, h: int) -> np.ndarray:
    """The censor's outline as a mask (0..255), and what "body" and "exact" come to on a made-up blob."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    ux, uy = (x + .5) / w * 2 - 1, (y + .5) / h * 2 - 1
    if kind == "box":
        return np.full((h, w), 255, np.uint8)
    if kind in ("rounded", "oval", "ellipse"):
        r = (np.abs(ux) ** 2.6 + np.abs(uy) ** 2.6) ** (1 / 2.6)
    else:
        g = np.arctan2(uy, ux)
        r = np.hypot(ux, uy) / (.86 + .07 * np.sin(3 * g + 1) + .05 * np.sin(5 * g) - (.06 if kind == "exact" else 0))
    return (np.clip((1 - r) * min(w, h) / 2 + .5, 0, 1) * 255).astype(np.uint8)
