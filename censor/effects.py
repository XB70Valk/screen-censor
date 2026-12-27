"""Censor styles. Each takes the captured frame and a box and returns the replacement pixels (BGR).

    style     - see config.STYLES: pixelate, blur, frosted, black, white, solid, label,
                static, stripes, checker, hexagons, dots, thermal, glitch, hearts, ascii, oil, curtain, and the
                tease styles veil, blinds, mesh, pulse, heartbeat, lace, peek (peek's window is only
                drawn by the graphics card, gpu_draw.py; here it's pixelate)
                (spotlight, which hides the whole screen, is in spotlight.py)
    intensity - see config.INTENSITY: how coarse/heavy, relative to the box size; for the
                tease styles, how much of the real picture shows through (TEASE_VISIBLE)
    color     - see config.COLORS (or #RRGGBB): for solid, label, stripes, checker, blinds, mesh

The overlay is left out of screen capture, so `frame` is the real picture under the box;
the tease styles blend some of it back in.

Speed: every style is redrawn up to 60 times a second while censored video moves, so patterns
are made from a small tile repeated (not computed per pixel), see-through styles copy whole
rows/columns of the picture, and frosted glass reuses one noise texture at a random offset.
A large area (900x1100) takes 1-3 ms in any style.
Pixelate, blur, frosted, veil and pulse work on a grid of blocks fixed to the picture (_grid), in
block sizes that come in steps (_step), so the mosaic doesn't shimmer when a censor's box moves or
changes size a little.
"""
from __future__ import annotations

import functools
import math
import time

import cv2
import numpy as np

from .config import INTENSITY, TEASE_VISIBLE, color_bgr

_rng = np.random.default_rng()
# styles that change over time, and how often (per second) they're redrawn while shown
GLITCH_FPS = 8
ANIMATED = {"pulse": 20, "spotlight": 40, "glitch": GLITCH_FPS, "heartbeat": 30, "curtain": 15}
PULSE_PERIOD_S = 3.0


def _block(w: int, h: int, intensity: str, strength: int) -> int:
    share = INTENSITY.get(intensity, 0.10)
    # strength is the smallest block (16 px); "lightest" lowers that too, or on boxes under
    # ~600 px it would look the same as "light"
    floor = int(strength) * min(1.0, share / INTENSITY["light"])
    return _step(max(2, int(floor), int(min(w, h) * share)))


# Block sizes of the coarse styles: a size between two steps rounds down to one, so a censor
# that grows or shrinks a few pixels (smoothing, a new scan's box) keeps its block size.
_STEPS = (2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 20, 24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128,
          160, 192, 224, 256, 320, 384, 448, 512)


def _step(block: int) -> int:
    if block >= _STEPS[-1]:
        return block // 64 * 64
    return max([s for s in _STEPS if s <= block] or [2])


def _grid(frame: np.ndarray, rect, block: int, grid=None):
    """The picture under rect averaged over blocks of a grid fixed to the picture, not to the
    box: (small, ox, oy), small[i, j] being the block i rows and j columns from the first one
    rect touches, and (ox, oy) where rect starts inside that first block. grid: where the grid
    starts (the worker moves it along with the picture; None = the screen's corner). A censor
    that moves or changes size keeps the same blocks where it was (no shimmer of the mosaic)."""
    x, y, w, h = rect
    fh, fw = frame.shape[:2]
    gx, gy = (int(round(grid[0])) % block, int(round(grid[1])) % block) if grid else (0, 0)
    gx0, gy0 = (x - gx) // block * block + gx, (y - gy) // block * block + gy
    gx1, gy1 = -(-(x + w - gx) // block) * block + gx, -(-(y + h - gy) // block) * block + gy
    sx0, sy0, sx1, sy1 = max(0, gx0), max(0, gy0), min(fw, gx1), min(fh, gy1)
    crop = frame[sy0:sy1, sx0:sx1]
    if (sx0, sy0, sx1, sy1) != (gx0, gy0, gx1, gy1):  # the grid runs off the screen: edge repeated
        crop = cv2.copyMakeBorder(crop, sy0 - gy0, gy1 - sy1, sx0 - gx0, gx1 - sx1, cv2.BORDER_REPLICATE)
    gw, gh = (gx1 - gx0) // block, (gy1 - gy0) // block
    # averaged across, then down: the same block averages (within 1 level), ~20% faster than both
    # at once
    small = cv2.resize(cv2.resize(crop, (gw, crop.shape[0]), interpolation=cv2.INTER_AREA), (gw, gh),
                       interpolation=cv2.INTER_AREA)
    return small, x - gx0, y - gy0


@functools.lru_cache(maxsize=256)
def _spread(n: int, offset: int, block: int) -> np.ndarray:
    """For n pixels starting offset px into a grid of blocks: the block each one is in."""
    return np.arange(offset, offset + n) // block


def _enlarge(small: np.ndarray, block: int, ox: int, oy: int, out: np.ndarray) -> None:
    """small's blocks (block px each, rect starting (ox, oy) px into the first) written over out
    at full size: the columns picked once on the small image, then whole rows copied."""
    h, w = out.shape[:2]
    np.take(small[:, _spread(w, ox, block)], _spread(h, oy, block), axis=0, out=out, mode="clip")


def _grown(small: np.ndarray, block: int, ox: int, oy: int, w: int, h: int, how) -> np.ndarray:
    big = cv2.resize(small, (small.shape[1] * block, small.shape[0] * block), interpolation=how)
    return np.ascontiguousarray(big[oy:oy + h, ox:ox + w])


def _pixelated(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    small, ox, oy = _grid(frame, rect, block, grid)
    return _grown(small, block, ox, oy, rect[2], rect[3], cv2.INTER_NEAREST)


def _blurred_at(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    """A very strong blur that stays fast on big boxes (shrink, blur, grow back), on the
    picture-fixed grid (_grid)."""
    small, ox, oy = _grid(frame, rect, block, grid)
    return _grown(cv2.GaussianBlur(small, (0, 0), 1.5), block, ox, oy, rect[2], rect[3], cv2.INTER_LINEAR)


def _fill(h: int, w: int, color) -> np.ndarray:
    """A w x h box of one colour (5x faster than np.full for a 3-channel colour)."""
    return cv2.repeat(np.array([[color]], np.uint8), h, w)


def _tiled(tile: np.ndarray, w: int, h: int) -> np.ndarray:
    """A small repeating tile spread over w x h (much faster than computing every pixel)."""
    th, tw = tile.shape[:2]
    big = cv2.repeat(tile, -(-h // th), -(-w // tw))
    return np.ascontiguousarray(big[:h, :w])


def _pattern(style: str, size: int, color, other) -> np.ndarray:
    """One period of the stripes / checker pattern (2*size square), in two colours."""
    yy, xx = np.mgrid[0:2 * size, 0:2 * size]
    if style == "stripes":
        mask = ((xx + yy) // size) % 2 == 0
    else:
        mask = ((xx // size) + (yy // size)) % 2 == 0
    tile = np.empty((2 * size, 2 * size, 3), np.uint8)
    tile[mask] = color
    tile[~mask] = other
    return tile


_GRAIN_SIDE = 1024
_grain: np.ndarray | None = None


def _grain_for(w: int, h: int) -> np.ndarray:
    """Film grain for frosted glass: a random part of one cached noise texture (values 0..24,
    i.e. +-12 around 12, normal with sd 6), so it still flickers like fresh noise each frame."""
    global _grain
    if _grain is None:
        g = np.clip(_rng.normal(12, 6, (_GRAIN_SIDE, _GRAIN_SIDE)), 0, 24).astype(np.uint8)
        _grain = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)  # same grain on all channels, as before
    src = _grain if (w <= _GRAIN_SIDE and h <= _GRAIN_SIDE) else _tiled(_grain, w + 64, h + 64)
    gy = int(_rng.integers(0, src.shape[0] - h + 1))
    gx = int(_rng.integers(0, src.shape[1] - w + 1))
    return src[gy:gy + h, gx:gx + w]


# --- styles made of the mosaic's blocks: they show what pixelate shows at most
def hex_size(block: int) -> tuple[int, int]:
    """Honeycomb with hexagons as big as a block x block square: (px from one to the next, px from
    one row to the next); every other row is half a hexagon along. Both whole, the first even."""
    s = 2 * max(1, round(block * 0.5373))
    return s, max(1, round(s * 0.866))


@functools.lru_cache(maxsize=32)
def _hex_tile(s: int, r: int) -> tuple[np.ndarray, np.ndarray]:
    """For each pixel of one repeat (s x 2r), how far its hexagon's middle is, right and down."""
    y, x = np.mgrid[0:2 * r, 0:s].astype(np.int32)
    ax, ay = (x + s // 2) // s * s - x, (y + r) // (2 * r) * 2 * r - y
    bx, by = s // 2 - x, r - y
    near = ax * ax + ay * ay <= bx * bx + by * by
    return np.where(near, ax, bx).astype(np.float32), np.where(near, ay, by).astype(np.float32)


def _hexagons(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    x, y, w, h = rect
    small, ox, oy = _grid(frame, rect, block, grid)
    s, r = hex_size(block)
    px, py = ((x - int(round(grid[0]))) % s, (y - int(round(grid[1]))) % (2 * r)) if grid else (x % s, y % (2 * r))
    dx, dy = (_tiled(d, w + px, h + py)[py:, px:] for d in _hex_tile(s, r))
    mx = (dx + np.arange(w, dtype=np.float32) + ox + 0.5) / block - 0.5
    my = (dy + np.arange(h, dtype=np.float32)[:, None] + oy + 0.5) / block - 0.5
    return cv2.remap(small, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


_LUMA = np.array([[0.114, 0.587, 0.299]], np.float32)


def _dots(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    """A round dot per block in its colour, bigger where it's brighter, on a dark shade of it."""
    w, h = rect[2:]
    small, ox, oy = _grid(frame, rect, block, grid)
    reach = block * (0.25 + 0.28 * cv2.transform(small, _LUMA).astype(np.float32) / 255) + 0.5
    c = np.arange(block, dtype=np.float32) + 0.5 - block / 2
    away = _tiled(np.hypot(c, c[:, None]).astype(np.float32), w + ox, h + oy)[oy:, ox:]
    dot = np.clip(_grown(reach.reshape(small.shape[:2]), block, ox, oy, w, h, cv2.INTER_NEAREST) - away, 0, 1)
    big = _grown(small, block, ox, oy, w, h, cv2.INTER_NEAREST)
    return cv2.convertScaleAbs(big * (0.25 + 0.75 * dot)[:, :, None])


# dark to bright, evenly spaced (R, G, B)
HEAT = ((0, 0, 40), (60, 0, 140), (180, 0, 120), (255, 80, 0), (255, 200, 0), (255, 255, 220))
_HEAT_LUT = np.stack([np.interp(np.arange(256) / 255 * (len(HEAT) - 1), range(len(HEAT)), [c[k] for c in HEAT])
                      for k in (2, 1, 0)], axis=1).round().astype(np.uint8).reshape(256, 1, 3)


def _thermal(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    grey = cv2.transform(_blurred_at(frame, rect, block, grid), _LUMA)
    return cv2.LUT(cv2.merge([grey, grey, grey]), _HEAT_LUT)


def _noise(x: np.ndarray, y: int, seed: int) -> np.ndarray:
    """0..1, the same as the graphics card's noise() for the same numbers."""
    with np.errstate(over="ignore"):
        n = x.astype(np.uint32) * np.uint32(1973) + np.uint32(y * 9277 + seed * 26699 & 0xFFFFFFFF)
        n ^= n >> np.uint32(15)
        n *= np.uint32(0x2C1B3C6D)
        n ^= n >> np.uint32(12)
        n *= np.uint32(0x297A2D39)
        n ^= n >> np.uint32(15)
    return (n & np.uint32(255)) / 255.0


def _glitch(frame: np.ndarray, rect, block: int, t: float, grid=None) -> np.ndarray:
    """The mosaic in thin bands, about a third of them jumped aside with their colours pulled
    apart; others every GLITCH_FPS'th of a second."""
    w, h = rect[2:]
    small, ox, oy = _grid(frame, rect, block, grid)
    band, tick = max(3, block // 2), int(t * GLITCH_FPS) & 0xFFFF
    bands = np.arange(-(-h // band))
    off = _noise(bands, 1, tick) < 0.35
    jump = np.where(off, np.rint((_noise(bands, 2, tick) - 0.5) * 6), 0).astype(int)
    which = np.arange(h) // band
    rows, cols, last = (np.arange(h) + oy) // block, (np.arange(w) + ox) // block, small.shape[1] - 1
    out = np.empty((h, w, 3), np.uint8)
    for k, pull in ((0, 1), (1, 0), (2, -1)):  # blue one way, red the other
        at = np.clip(cols[None] + (jump + pull * off)[:, None], 0, last)  # per band
        out[:, :, k] = small[:, :, k][rows[:, None], at[which]]
    out[::4] = cv2.convertScaleAbs(out[::4], alpha=0.8)
    return out


# The ascii style's letters, 5 x 5, dark to bright: two for each brightness, so it looks like text
_LETTERS = (("..... ..... ..... ..... .....", "..... ..... ..... ..... ..#.."), ("..... ..... ..... ..... ..#..", "..#.. ..... ..... ..... ....."),
            ("..... ..#.. ..... ..#.. .....", "..... ..... .###. ..... ....."), ("..... ..#.. .###. ..#.. .....", "..#.. ..#.. ..#.. ..... ..#.."),
            (".###. ...#. ..#.. ..... ..#..", "..... .#.#. ..#.. .#.#. ....."), (".###. #.... #.... #.... .###.", "#...# .#.#. ..#.. .#.#. #...#"),
            (".#### #.... .###. ....# ####.", "#...# #...# #...# #...# .###."), ("####. #...# ####. #.#.. #..#.", "#...# #..#. ###.. #..#. #...#"),
            (".###. #...# ##### #...# #...#", "##### #.... ####. #.... #####"), ("####. #...# ####. #...# ####.", "#...# ##.## #.#.# #...# #...#"),
            (".###. #.### #.#.# #.### .##..", ".#.#. ##### .#.#. ##### .#.#."))
LETTERS = tuple(tuple(sum(1 << k for k, dot in enumerate(one.replace(" ", "")) if dot == "#") for one in pair) for pair in _LETTERS)


@functools.lru_cache(maxsize=32)
def _letters(block: int) -> np.ndarray:
    """Every letter at this size: (brightness * 2 + which one, block, block), 1 where there's ink."""
    at = (np.arange(block) * 6) // block  # a sixth of it is the space between them
    ink = np.array([[(bits >> k) & 1 for k in range(25)] for pair in LETTERS for bits in pair], np.uint8).reshape(-1, 5, 5)
    return np.pad(ink, ((0, 0), (0, 1), (0, 1)))[:, at][:, :, at]


def ascii_size(block: int) -> int:
    return max(8, block)  # smaller letters can't be told from dots


def _ascii(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    """A letter for every block of the mosaic, in its colour, on a dark shade of it."""
    x, y, w, h = rect
    small, ox, oy = _grid(frame, rect, block, grid)
    gh, gw = small.shape[:2]
    light = np.rint(cv2.transform(small, _LUMA).reshape(gh, gw) / 255 * (len(LETTERS) - 1)).astype(int)
    gx, gy = (int(round(v)) for v in (grid or (0, 0)))
    col, row = (x - ox - gx) // block + np.arange(gw), (y - oy - gy) // block + np.arange(gh)  # numbered by place in the picture
    two = np.stack([_noise(col + 4096, int(r) + 4096, 13) < 0.5 for r in row])
    ink = _letters(block)[light * 2 + two].transpose(0, 2, 1, 3).reshape(gh * block, gw * block)[oy:oy + h, ox:ox + w]
    big = _grown(small, block, ox, oy, w, h, cv2.INTER_NEAREST)
    return np.where(ink[:, :, None] > 0, cv2.convertScaleAbs(big, alpha=1.3, beta=22), cv2.convertScaleAbs(big, alpha=0.2))


def oil_size(block: int) -> int:
    return max(6, block)


def _oil(frame: np.ndarray, rect, block: int, grid=None) -> np.ndarray:
    """A brush stroke for every block of the mosaic, in its colour, along the edges of what's there."""
    x, y, w, h = rect
    small, ox, oy = _grid(frame, rect, block, grid)
    gh, gw = small.shape[:2]
    out = _grown(small, block, ox, oy, w, h, cv2.INTER_NEAREST)
    grey = cv2.transform(cv2.GaussianBlur(small, (0, 0), 1.5), _LUMA).reshape(gh, gw).astype(np.float32)
    dx, dy = cv2.Sobel(grey, cv2.CV_32F, 1, 0), cv2.Sobel(grey, cv2.CV_32F, 0, 1)
    gx, gy = (int(round(v)) for v in (grid or (0, 0)))
    col, row = (x - ox - gx) // block + np.arange(gw) + 4096, (y - oy - gy) // block + np.arange(gh) + 4096
    n = [np.stack([_noise(col, int(r), seed) for r in row]) for seed in (21, 22, 23, 24)]
    turn = np.where(np.hypot(dx, dy) > 6, np.arctan2(dx, -dy), (n[3] - 0.5) * 2.4)
    mx, my = (np.arange(gw) + 0.5 + (n[0] - 0.5) * 0.5) * block - ox, (np.arange(gh)[:, None] + 0.5 + (n[1] - 0.5) * 0.5) * block - oy
    along = np.stack([np.cos(turn), np.sin(turn)], -1) * 0.7 * block
    for k in np.argsort(n[2], axis=None):  # (the same order on top as the shader's)
        i, j = divmod(int(k), gw)
        a, b = (mx[i, j], my[i, j]) - along[i, j], (mx[i, j], my[i, j]) + along[i, j]
        cv2.line(out, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), (small[i, j] * (0.92 + 0.16 * n[3][i, j])).clip(0, 255).tolist(), max(1, block))
    return out


VELVET = (150, 10, 24)  # R, G, B


def curtain_fold(short: int) -> float:
    return max(14.0, short * 0.11)


def curtain_open(overlay: dict, visible: float, t: float) -> float:
    """How far a curtain is open at time t, as a share of its width: only a treat opens one (tease.py: opens, from when
    to when). Never more of a round shape than `visible` of it: its middle is where the most of it is."""
    opens = overlay.get("opens")
    if not opens:
        return 0.0
    k = min(1.0, max(0.0, (t - opens[0]) / 1.6), max(0.0, (opens[1] - t) / 0.8))
    return 0.78 * visible * k * k * (3 - 2 * k)


def _curtain(w: int, h: int, t: float, share: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """Red velvet (h, w, 3), and where it's open (h, w), as the shader draws it; worked out small."""
    f = max(1, min(w, h) // 160)
    x, y = np.meshgrid((np.arange(-(-w // f), dtype=np.float32) + 0.5) * f, (np.arange(-(-h // f), dtype=np.float32) + 0.5) * f)
    fold, half = curtain_fold(min(w, h)), w / 2
    gap = share * half * (0.94 + 0.06 * np.sin(y / h * 9 + t * 1.3))
    side = np.abs(x - half) - gap
    u = side / np.maximum(1 - gap / half, 0.05) + fold * 0.3 * y / h * np.sin(t * 0.9 + y / h * 3 + np.sign(x - half))
    a = 6.28318 * u / fold
    s = 0.5 + 0.5 * np.cos(a + 0.7 * np.sin(a * 0.37))
    v = (0.22 + 0.85 * s + 0.35 * s ** 8)[:, :, None] * np.array(VELVET[::-1], np.float32)
    big = cv2.resize(np.clip(v, 0, 255).astype(np.uint8), (w, h), interpolation=cv2.INTER_LINEAR)
    return big, cv2.resize((side < 0).astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0


def _mix(a: np.ndarray, b: np.ndarray, a_share: float) -> np.ndarray:
    return cv2.addWeighted(a, a_share, b, 1.0 - a_share, 0)


def pulse_visibility(overlay: dict, visible: float, t: float) -> float:
    """How much of the real picture the pulse shows at time t (0..1).
    overlay settings: pulse_level (fixed value, or None to cycle), pulse_period_s,
    pulse_peak (None = the intensity's see-through share), pulse_floor."""
    level = overlay.get("pulse_level")
    if level is not None:
        return float(level)
    period = max(0.2, float(overlay.get("pulse_period_s") or PULSE_PERIOD_S))
    peak = overlay.get("pulse_peak")
    peak = visible if peak is None else float(peak)
    floor = float(overlay.get("pulse_floor") or 0.0)
    phase = 0.5 - 0.5 * math.cos(2 * math.pi * (t % period) / period)  # 0 -> 1 -> 0
    return floor + (peak - floor) * phase


def beat(t: float, period: float) -> float:
    """A heart's double beat, 0..1."""
    p = t % period / period
    return min(1.0, math.exp(-((p - 0.12) / 0.05) ** 2) + 0.7 * math.exp(-((p - 0.32) / 0.06) ** 2))


def beat_period(overlay: dict) -> float:
    """Seconds from one heartbeat to the next: 1.2 at the usual pulse_period_s (3)."""
    return max(0.3, 0.4 * float(overlay.get("pulse_period_s") or PULSE_PERIOD_S))


def beat_visibility(overlay: dict, visible: float, t: float) -> float:
    """pulse_visibility for the heartbeat style (the same settings)."""
    if overlay.get("pulse_level") is not None:
        return pulse_visibility(overlay, visible, t)
    peak, floor = overlay.get("pulse_peak"), float(overlay.get("pulse_floor") or 0.0)
    return floor + ((visible if peak is None else float(peak)) - floor) * beat(t, beat_period(overlay))


def sweep(turns: float) -> float:
    """Where the searchlight is on its way (0..1) after so many sweeps: there and back, slower in the middle, and
    every third time it stops halfway for a moment and turns round."""
    n, p = int(turns), turns % 1.0
    go = 0.5 + 4 * (p - 0.5) ** 3 if n % 3 != 2 else 0.5 * math.sin(math.pi * p) ** 0.6
    return go if n % 2 == 0 else 1 - go


def tide(turns: float) -> float:
    """How far out the tide is, 0..1: it creeps out for two thirds of its time and rushes back in."""
    p = turns % 1.0
    k = p / 0.68 if p < 0.68 else 1 - (p - 0.68) / 0.12 if p < 0.80 else 0.0
    return k * k * (3 - 2 * k)


def almost_visibility(overlay: dict, visible: float, t: float) -> float:
    """pulse_visibility for the almost style: clears up in fits and starts over 6 pulse_period_s, trembles at
    the top, and snaps shut."""
    if overlay.get("pulse_level") is not None:
        return pulse_visibility(overlay, visible, t)
    period = 6 * max(0.2, float(overlay.get("pulse_period_s") or PULSE_PERIOD_S))
    p = (t - (overlay.get("pulse_from") or 0.0)) % period / period  # pulse_from: tease.py's start of a treat
    if p < 0.80:
        k = p / 0.80
        up = k + 0.09 * math.sin(6 * math.pi * k)  # three steps forward, each with half a step back
    elif p < 0.90:
        up = 1 - 0.12 * abs(math.sin((p - 0.80) * 10 * 5 * math.pi))
    else:
        up = max(0.0, 1 - (p - 0.90) / 0.02)
    peak, floor = overlay.get("pulse_peak"), float(overlay.get("pulse_floor") or 0.0)
    return floor + ((visible if peak is None else float(peak)) - floor) * min(1.0, max(0.0, up))


# --- words on the censors
CAPTION_S = 5.0  # how long one line stays
_LINES = {
    "teasing": ("NOT YET", "SO CLOSE", "KEEP DREAMING", "ASK NICELY", "JUST A PEEK?", "PATIENCE", "MAYBE LATER",
              "YOU WISH", "GETTING WARM?", "SLOWLY NOW", "WANT IT?", "BEG FOR IT"),
    "strict": ("DENIED", "LOOK AWAY", "NO PEEKING", "BEHAVE", "NOT FOR YOU", "EYES UP HERE", "HANDS OFF",
               "NOT ALLOWED", "YOU HAVEN'T EARNED IT"),
}


def caption_line(overlay: dict, t: float) -> str:
    """The words on the censors at time t ("" = none), never the same line twice in a row. The teasing
    director's come first ("say", tease.py)."""
    if overlay.get("say") is not None:
        return overlay["say"]
    kind = overlay.get("caption", "off")
    if kind == "own":
        return overlay.get("label_text") or "CENSORED"
    lines = _LINES.get(kind)
    return lines[int(t / CAPTION_S) * 5 % len(lines)] if lines else ""


def heart_size(style: str, short: int, block: int) -> int:
    """From one heart to the next (px, even), for the hearts and lace styles."""
    return 2 * (max(16, block * 2) // 2 if style == "hearts" else max(16, int(short * 0.09)) // 2)


def heart_scale(style: str, visible: float) -> float:
    """How big each heart is, as a share of that: lace's cover about `visible` of the area."""
    return 0.36 if style == "hearts" else min(0.42, math.sqrt(visible / 3.66))


@functools.lru_cache(maxsize=32)
def _hearts(period: int, scale: float) -> np.ndarray:
    """One repeat of rows of hearts (two rows, the second half a heart along): 1 inside one."""
    y, x = np.mgrid[0:2 * period, 0:period]
    x = (x + y // period * (period // 2)) % period
    u = (x + 0.5 - period / 2) / (period * scale)
    v = 0.125 - (y % period + 0.5 - period / 2) / (period * scale)
    return (((u * u + v * v - 1) ** 3 - u * u * v ** 3) <= 0).astype(np.uint8)


def hearts_color(color) -> tuple:
    """The hearts' own colour on a background of this one."""
    return (255, 255, 255) if sum(color) < 600 else (180, 105, 255)


def _tease(crop: np.ndarray, style: str, visible: float, color, w: int, h: int,
           t: float, overlay: dict, frame: np.ndarray, rect, grid=None) -> np.ndarray:
    """Censor that lets `visible` (0..1) of the real picture show through."""
    short = min(w, h)
    if style == "veil":
        # A milky haze over a strong blur, with some of the sharp picture mixed back in:
        # shapes and colours read through, details only faintly.
        soft = _blurred_at(frame, rect, _step(max(3, int(short * 0.05))), grid)
        haze = np.full(crop.shape, 228, np.uint8)
        hidden = _mix(soft, haze, 0.45)
        return np.ascontiguousarray(_mix(crop, hidden, visible * 0.65))
    if style in ("pulse", "heartbeat"):
        # Fades between pixelated and see-through. By default: fully pixelated -> the
        # intensity's see-through share (never fully clear) -> back, every 3 s. The period,
        # peak, floor, or a fixed level can be set in config.toml or through the API.
        hidden = _pixelated(frame, rect, _step(max(4, int(short * 0.12))), grid)
        shows = pulse_visibility if style == "pulse" else beat_visibility
        v = min(1.0, max(0.0, shows(overlay, visible, t)))
        return np.ascontiguousarray(_mix(crop, hidden, v))
    out = _fill(h, w, color)
    if style == "blinds":
        # Horizontal slats with narrow slits between them: half the intensity's see-through
        # share, on a fine pitch, so you only peek through thin lines.
        period = max(6, int(short * 0.045))
        slit = max(1, round(period * visible * 0.5))
        for k in range(slit):  # copy whole rows of the picture: row k, k+period, k+2*period...
            out[k::period] = crop[k::period]
        return out
    if style == "lace":
        hole = _hearts(heart_size(style, short, 0), heart_scale(style, visible))
        cv2.copyTo(crop, _tiled(hole, w, h), out)
        return out
    # mesh: a net with little square windows onto the picture.
    period = max(8, int(short * 0.06))
    side = max(1, round(period * math.sqrt(visible)))
    hole = np.zeros((period, period), np.uint8)
    hole[:side, :side] = 1
    cv2.copyTo(crop, _tiled(hole, w, h), out)
    return out


def into(out: np.ndarray, frame: np.ndarray, rect, overlay: dict, mask: np.ndarray | None = None,
         t: float | None = None, grid=None) -> None:
    """The censor for rect written straight into out: (h, w, 4) uint8 in Qt's ARGB32 byte order
    (B, G, R, A; not premultiplied), with mask (0..255, None = opaque) as its alpha. Pixelate is
    worked out at block size and enlarged straight into out - one pass over the patch, where
    apply() and a separate conversion to a masked, premultiplied image took five; black / white
    fill out once; the other styles go through apply()."""
    x, y, w, h = rect
    style = overlay.get("style", "pixelate")
    if style == "pixelate":
        block = _block(w, h, overlay.get("intensity", "medium"), overlay.get("strength", 16))
        small, ox, oy = _grid(frame, rect, block, grid)
        _enlarge(cv2.cvtColor(small, cv2.COLOR_BGR2BGRA), block, ox, oy, out)
    elif style in ("black", "white"):
        out[:] = (0, 0, 0, 255) if style == "black" else (255, 255, 255, 255)
    else:
        cv2.cvtColor(apply(frame, rect, overlay, t, grid), cv2.COLOR_BGR2BGRA, dst=out)
    if mask is not None:
        cv2.mixChannels([mask], [out], [0, 3])


def apply(frame: np.ndarray, rect, overlay: dict, t: float | None = None, grid=None) -> np.ndarray:
    """overlay: the [overlay] settings dict (style, intensity, color, strength).
    t: time in seconds, for animated styles (default: now).
    grid: (x, y) the mosaic / blur grid starts at, moved with the picture (see _grid)."""
    x, y, w, h = rect
    crop = frame[y:y + h, x:x + w]
    style = overlay.get("style", "pixelate")
    intensity = overlay.get("intensity", "medium")
    block = _block(w, h, intensity, overlay.get("strength", 16))
    color = color_bgr(overlay.get("color", "black"))

    if style in ("veil", "blinds", "mesh", "pulse", "heartbeat", "lace"):
        visible = TEASE_VISIBLE.get(intensity, 0.45)
        return _tease(np.ascontiguousarray(crop), style, visible, color, w, h,
                      time.monotonic() if t is None else t, overlay, frame, rect, grid)

    if style == "black":
        return np.zeros((h, w, 3), np.uint8)
    if style == "white":
        return np.full((h, w, 3), 255, np.uint8)
    if style == "solid":
        return _fill(h, w, color)
    if style == "blur":
        return _blurred_at(frame, rect, block, grid)
    if style == "frosted":
        glass = _blurred_at(frame, rect, _step(max(2, block // 2)), grid)
        # milky white wash over a blur (35% picture + 65% of 235), then grain of +-12
        out = cv2.convertScaleAbs(glass, alpha=0.35, beta=235 * 0.65 - 12)
        return cv2.add(out, _grain_for(w, h))
    if style == "static":
        cell = max(2, block // 3)
        noise = _rng.integers(0, 256, (max(1, h // cell), max(1, w // cell), 1), dtype=np.uint8)
        noise = cv2.resize(noise, (w, h), interpolation=cv2.INTER_NEAREST)
        return cv2.cvtColor(noise, cv2.COLOR_GRAY2BGR)
    if style in ("stripes", "checker"):
        size = max(6, block)
        if style == "stripes":
            other = (0, 0, 0) if sum(color) > 100 else (0, 210, 250)  # contrasting second colour
        else:
            other = (255, 255, 255) if sum(color) < 384 else (40, 40, 40)
        return _tiled(_pattern(style, size, color, other), w, h)
    if style == "hearts":
        out = _fill(h, w, color)
        cv2.copyTo(_fill(h, w, hearts_color(color)),
                   _tiled(_hearts(heart_size(style, min(w, h), block), heart_scale(style, 0)), w, h), out)
        return out
    if style == "hexagons":
        return _hexagons(frame, rect, block, grid)
    if style == "dots":
        return _dots(frame, rect, max(4, block), grid)
    if style == "thermal":
        return _thermal(frame, rect, block, grid)
    if style == "ascii":
        return _ascii(frame, rect, ascii_size(block), grid)
    if style == "oil":
        return _oil(frame, rect, oil_size(block), grid)
    if style == "curtain":  # (closed: only the card opens one)
        return _curtain(w, h, time.monotonic() if t is None else t)[0]
    if style == "glitch":
        return _glitch(frame, rect, block, time.monotonic() if t is None else t, grid)
    if style == "label":
        out = _fill(h, w, color)
        text = (caption_line(overlay, time.monotonic() if t is None else t) or overlay.get("label_text")
                or "CENSORED")
        ink = (255, 255, 255) if sum(color) < 384 else (0, 0, 0)
        font = cv2.FONT_HERSHEY_DUPLEX
        (tw, th), _ = cv2.getTextSize(text, font, 1.0, 2)
        scale = max(0.3, min(w * 0.85 / tw, h * 0.5 / th))
        thick = max(1, int(scale * 2))
        (tw, th), base = cv2.getTextSize(text, font, scale, thick)
        cv2.putText(out, text, ((w - tw) // 2, (h + th) // 2), font, scale, ink, thick, cv2.LINE_AA)
        if min(w, h) > 30:
            cv2.rectangle(out, (2, 2), (w - 3, h - 3), ink, max(1, thick // 2))
        return out
    # pixelate (default)
    return _pixelated(frame, rect, block, grid)
