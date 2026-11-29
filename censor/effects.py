"""Censor styles. Each takes the captured frame and a box and returns the replacement pixels (BGR).

    style     - see config.STYLES: pixelate, blur, frosted, black, white, solid, label,
                static, stripes, checker, and the tease styles veil, blinds, mesh, pulse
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
"""
from __future__ import annotations

import math
import time

import cv2
import numpy as np

from .config import INTENSITY, TEASE_VISIBLE, color_bgr

_rng = np.random.default_rng()
# styles that change over time, and how often (per second) they're redrawn while shown
ANIMATED = {"pulse": 20, "spotlight": 40}
PULSE_PERIOD_S = 3.0


def _block(w: int, h: int, intensity: str, strength: int) -> int:
    share = INTENSITY.get(intensity, 0.10)
    # strength is the smallest block (16 px); "lightest" lowers that too, or on boxes under
    # ~600 px it would look the same as "light"
    floor = int(strength) * min(1.0, share / INTENSITY["light"])
    return max(2, int(floor), int(min(w, h) * share))


def _shrink(crop: np.ndarray, block: int) -> np.ndarray:
    h, w = crop.shape[:2]
    return cv2.resize(crop, (max(1, w // block), max(1, h // block)), interpolation=cv2.INTER_AREA)


def _blurred(crop: np.ndarray, block: int) -> np.ndarray:
    # Shrink, blur, grow back: a very strong blur that stays fast on big boxes.
    h, w = crop.shape[:2]
    small = cv2.GaussianBlur(_shrink(crop, block), (0, 0), 1.5)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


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


def _tease(crop: np.ndarray, style: str, visible: float, color, w: int, h: int,
           t: float, overlay: dict) -> np.ndarray:
    """Censor that lets `visible` (0..1) of the real picture show through."""
    short = min(w, h)
    if style == "veil":
        # A milky haze over a strong blur, with some of the sharp picture mixed back in:
        # shapes and colours read through, details only faintly.
        soft = _blurred(crop, max(3, int(short * 0.05)))
        haze = np.full(crop.shape, 228, np.uint8)
        hidden = _mix(soft, haze, 0.45)
        return np.ascontiguousarray(_mix(crop, hidden, visible * 0.65))
    if style == "pulse":
        # Fades between pixelated and see-through. By default: fully pixelated -> the
        # intensity's see-through share (never fully clear) -> back, every 3 s. The period,
        # peak, floor, or a fixed level can be set in config.toml or through the API.
        block = max(4, int(short * 0.12))
        hidden = cv2.resize(_shrink(crop, block), (w, h), interpolation=cv2.INTER_NEAREST)
        v = min(1.0, max(0.0, pulse_visibility(overlay, visible, t)))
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
    # mesh: a net with little square windows onto the picture.
    period = max(8, int(short * 0.06))
    side = max(1, round(period * math.sqrt(visible)))
    hole = np.zeros((period, period), np.uint8)
    hole[:side, :side] = 1
    cv2.copyTo(crop, _tiled(hole, w, h), out)
    return out


def apply(frame: np.ndarray, rect, overlay: dict, t: float | None = None) -> np.ndarray:
    """overlay: the [overlay] settings dict (style, intensity, color, strength).
    t: time in seconds, for animated styles (default: now)."""
    x, y, w, h = rect
    crop = frame[y:y + h, x:x + w]
    style = overlay.get("style", "pixelate")
    intensity = overlay.get("intensity", "medium")
    block = _block(w, h, intensity, overlay.get("strength", 16))
    color = color_bgr(overlay.get("color", "black"))

    if style in ("veil", "blinds", "mesh", "pulse"):
        visible = TEASE_VISIBLE.get(intensity, 0.45)
        return _tease(np.ascontiguousarray(crop), style, visible, color, w, h,
                      time.monotonic() if t is None else t, overlay)

    if style == "black":
        return np.zeros((h, w, 3), np.uint8)
    if style == "white":
        return np.full((h, w, 3), 255, np.uint8)
    if style == "solid":
        return _fill(h, w, color)
    if style == "blur":
        return np.ascontiguousarray(_blurred(crop, block))
    if style == "frosted":
        glass = _blurred(crop, max(2, block // 2))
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
    if style == "label":
        out = _fill(h, w, color)
        text = "CENSORED"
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
    return np.ascontiguousarray(cv2.resize(_shrink(crop, block), (w, h), interpolation=cv2.INTER_NEAREST))
