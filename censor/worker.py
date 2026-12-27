"""The capture -> detect -> censor loop, one per monitor, off the UI thread.

Speed notes:
  * Unchanged frames (Windows reports these with desktop duplication) skip detection and reuse
    the last result, so a static monitor costs almost nothing.
  * Idle monitors are checked often (cheap) so new content is caught quickly; monitors whose
    content keeps changing are scanned at up to max_fps.
  * Scans run in their own threads. Censored areas follow the moving picture between scans at
    follow_fps (see tracking.py), so boxes keep up with video instead of trailing behind it.
  * The overlay is only told to redraw when something actually changed.
"""
from __future__ import annotations

import collections
import contextlib
import os
import random
import sys
import threading
import time
from dataclasses import dataclass, replace

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from . import config, effects, eyes, gpu_draw, lookahead, segment, shapes, spotlight, tease, zoom
from .capture import Grabber, refresh_hz
from .config import (BELLIES, PART_OF, PARTS, active_labels, box_geometry, first_oval, part_on, resolve_path, strict_on,
                     threshold_for)
from .decide import RELATED, select
from .detector import SOON, NsfwDetector, _merge_overlaps, _tile_grid, scan_scale, tile_count
from .regions import RegionHold, merge_touching, pad_and_clip
from .tracking import Pyramid, find, motion, move, replaced
from .windows import AppLookup

SEARCH_S = 0.004     # after this long, no more searches of the whole screen for a jump on one frame
IDLE_POLL = 1 / 120  # how often an unchanged duplication monitor is re-checked (~0.1 ms a check)
# (OpenCV's thread count is set once for the whole app in censor/__init__.py.)


def to_qimage(bgr: np.ndarray, mask: np.ndarray | None = None) -> QImage:
    """A censor patch for the overlay. With a mask (0..255), outside the shape is transparent."""
    h, w = bgr.shape[:2]
    if mask is None:
        return QImage(bgr.data, w, h, bgr.strides[0], QImage.Format.Format_BGR888).copy()
    # Qt's ARGB32 is stored as B, G, R, A bytes; premultiplied alpha draws fastest.
    # (cv2 does the multiply ~6x faster than numpy; a colour never exceeds its alpha.)
    bgra = cv2.cvtColor(cv2.multiply(bgr, cv2.merge([mask, mask, mask]), scale=1 / 255),
                        cv2.COLOR_BGR2BGRA)
    bgra[:, :, 3] = mask
    return QImage(bgra.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()


class _Buffers(threading.local):
    """Memory for censor patches, reused once the overlay has let go of it. A QImage made over a
    buffer keeps a reference to it (and so does every copy Qt shares it with), so a buffer
    nothing but this pool refers to is provably free. Reusing it means writing into memory that's
    already mapped: fresh memory costs a page fault per 4 KB (~0.4 ms per megapixel)."""
    KEEP = 12

    def __init__(self):
        self.free: list[np.ndarray] = []

    def get(self, size: int) -> np.ndarray:
        idle = [b for b in self.free if sys.getrefcount(b) <= 3]  # the list, b, getrefcount's arg
        fits = [b for b in idle if b.size >= size]
        if fits:
            return min(fits, key=lambda b: b.size)
        if len(self.free) >= self.KEEP and idle:  # make room: drop the biggest idle one
            biggest = max(idle, key=lambda b: b.size)  # (by identity: arrays can't be compared with ==)
            self.free = [b for b in self.free if b is not biggest]
        buf = np.empty(size + size // 4, np.uint8)  # room to grow a little
        self.free.append(buf)
        return buf


_buffers = _Buffers()


def patch_image(frame: np.ndarray, rect, o: dict, mask: np.ndarray | None = None, grid=None) -> QImage:
    """A censor patch for the overlay, drawn straight into the QImage's memory (effects.into): no
    intermediate full-size images, no premultiplying (Qt blends a plain ARGB32 image as fast),
    no copy, and memory reused from earlier patches (_Buffers)."""
    w, h = rect[2], rect[3]
    raw = _buffers.get(w * h * 4)
    effects.into(raw[:w * h * 4].reshape(h, w, 4), frame, rect, o, mask, grid=grid)
    return QImage(raw, w, h, w * 4, QImage.Format.Format_ARGB32)


def body_shape(o: dict) -> bool:
    """Whether the "body" shape trims anything: from "snug" down there's no padding left to trim,
    so it's the rounded shape (it never cuts into a detection)."""
    return o.get("shape") == "body" and o.get("box_size", "normal") in ("normal", "smaller")


def outline_kind(o: dict) -> str | None:
    """What the outline thread runs for the current shape: "exact" (MobileSAM per box, the
    "exact" shape), the body shape's outline model, or None (no outlines needed)."""
    if o.get("shape") == "exact":
        return "exact"
    if body_shape(o) and o.get("body_model", "skin") != "skin":
        return o["body_model"]
    return None


def _oval(w: int, h: int) -> np.ndarray:
    mask = np.zeros((h, w), np.uint8)
    cv2.ellipse(mask, (w // 2, h // 2), (max(1, w // 2), max(1, h // 2)), 0, 0, 360, 255, -1, cv2.LINE_AA)
    return mask


def _smiley(w: int, h: int) -> tuple[np.ndarray, np.ndarray]:
    """A yellow smiley filling a w x h oval (BGR, mask)."""
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = (40, 200, 255)
    s = min(w, h)
    t = max(2, s // 30)
    for ex in (0.35, 0.65):  # eyes
        cv2.ellipse(img, (int(w * ex), int(h * 0.38)), (max(1, s // 14), max(2, s // 9)), 0, 0, 360,
                    (30, 30, 30), -1, cv2.LINE_AA)
    cv2.ellipse(img, (w // 2, int(h * 0.55)), (int(w * 0.27), int(h * 0.2)), 0, 15, 165,
                (30, 30, 30), t, cv2.LINE_AA)  # smile
    return img, _oval(w, h)


def _eye_bar(box, info, width: int, height: int):
    """(rect, mask) of a black bar through the eyes at the head's tilt (info: where eyes.py
    found them, relative to the face box), or None."""
    x, y, w, h = box
    _, rcx, rcy, angle, rdist = info
    pts = eyes.bar((x + rcx * w, y + rcy * h), angle, rdist * w, w, h)
    x0, y0 = max(0, int(pts[:, 0].min())), max(0, int(pts[:, 1].min()))
    x1, y1 = min(width, int(pts[:, 0].max()) + 2), min(height, int(pts[:, 1].max()) + 2)
    if x1 <= x0 or y1 <= y0:
        return None
    mask = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillPoly(mask, [np.round((pts - (x0, y0)) * 16).astype(np.int32)], 255, cv2.LINE_AA, shift=4)
    return (x0, y0, x1 - x0, y1 - y0), mask


def _eyes_of(box, eye_info: list):
    """The eyes (an entry of eye_info) found in this face box, or None."""
    x, y, w, h = box
    near = min(eye_info, default=None,
               key=lambda e: (e[0][0] + e[0][2] / 2 - x - w / 2) ** 2 + (e[0][1] + e[0][3] / 2 - y - h / 2) ** 2)
    if near is not None and abs(near[0][0] + near[0][2] / 2 - x - w / 2) < w / 2 \
            and abs(near[0][1] + near[0][3] / 2 - y - h / 2) < h / 2:
        return near
    return None


def _level_bar(box, width: int, height: int):
    """Where the eyes are in a (padded) face box when they weren't found (yet): about a third of the
    way down. None if that's off the screen."""
    x, y, w, h = box
    x0, x1 = max(0, x - w // 10), min(width, x + w + w // 10)
    y0, y1 = y + int(h * 0.22), min(height, y + int(h * 0.46))
    return (x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None


def _face_look(o: dict, style: str) -> dict:
    look = o if style == "same" else dict(o, style=style)
    return dict(o, style="blur", intensity="max") if look.get("style") == "spotlight" else look


def face_patches(frame: np.ndarray, boxes: list, o: dict, eye_info: list = ()) -> list:
    """[(rect, QImage), ...] hiding the faces in boxes, in the face_censor style:
    "same" (as the rest; the spotlight's blur for the spotlight), "blur", "pixelate", "black",
    "eye_bar" (a black bar across the eyes) or "emoji" (a smiley over the face).
    eye_info: [(face rect, eye centre x / w, y / h, tilt, eye distance / w)] from eyes.py: the eye
    bar goes through the eyes at the head's tilt; a face without it gets a level bar."""
    style = o.get("face_censor", "off")
    if style == "off" or not boxes:
        return []
    height, width = frame.shape[:2]
    out = []
    for x, y, w, h in boxes:
        if style == "eye_bar":
            near = _eyes_of((x, y, w, h), eye_info)
            if near is not None:
                got = _eye_bar((x, y, w, h), near, width, height)
                if got:
                    (bx, by, bw, bh), mask = got
                    out.append(((bx, by, bw, bh), to_qimage(np.zeros((bh, bw, 3), np.uint8), mask)))
                continue
            bar = _level_bar((x, y, w, h), width, height)
            if bar:
                out.append((bar, to_qimage(np.zeros((bar[3], bar[2], 3), np.uint8))))
            continue
        if style == "emoji":
            img, mask = _smiley(w, h)
        else:
            out.append(((x, y, w, h), patch_image(frame, (x, y, w, h), _face_look(o, style), _oval(w, h))))
            continue
        out.append(((x, y, w, h), to_qimage(img, mask)))
    return out


def make_patches(frame: np.ndarray, regions: list, boxes: list, o: dict, outlines=None,
                 spot: spotlight.Spotlight | None = None, faces: list = (),
                 face_boxes: list = (), eye_info: list = (), clear: list = (),
                 exempt: np.ndarray | None = None, text: list = (), grid_of=None, kind_of=None, merge: bool = False) -> list:
    """With face_boxes (faces to hide while something's censored): their patches on top.
    clear: areas kept visible (the belly, [nsfw] show_belly), cut out of the shapes.
    exempt: where allowlisted apps / sites show (_Exempt): nothing is ever drawn there.
    text: the boxes of censored words (OCR): the exact shape leaves their areas rounded.
    grid_of(rect): where the mosaic / blur grid over that patch starts (RegionHold.grid).
    kind_of(box), merge: see by_style."""
    out = [p for look, rs, bs in by_style(regions, boxes, o, kind_of, merge, text)
           for p in _patches(frame, rs, bs, look, outlines, spot, faces, clear, text, grid_of)]
    out += face_patches(frame, face_boxes, o, eye_info)
    return _cut_exempt(out, exempt) if exempt is not None else out


def by_style(regions: list, boxes: list, o: dict, kind_of=None, merge: bool = False, text: list = ()) -> list:
    """[(look, regions, boxes), ...]: what's drawn alike, when some parts have a style of their own ([overlay]
    part_styles). kind_of(box): what was found there. merge: whether areas that touch become one: then only those that
    look alike. Every box is in exactly one of them, so each is covered as it always is."""
    own = o.get("part_styles") if kind_of is not None and o.get("style") != "spotlight" else None
    if not own or not boxes:
        return [(o, regions, boxes)]
    groups: dict = {}
    for b in boxes:  # (blocked words aren't a part)
        groups.setdefault(own.get(None if b in text else PART_OF.get(kind_of(b)), o["style"]), []).append(b)
    looks = {s: o if s == o["style"] else dict(o, style=s, part=True) for s in groups}
    if len(groups) == 1:
        return [(looks[s], regions, boxes) for s in groups]
    return [(looks[s], merge_touching(bs) if merge else bs, bs) for s, bs in groups.items()]


def make_scene(frame: np.ndarray, regions: list, boxes: list, o: dict, outlines=None,
               spot: spotlight.Spotlight | None = None, faces: list = (), face_boxes: list = (),
               eye_info: list = (), clear: list = (), text: list = (), grid_of=None, speed_of=None,
               kind_of=None, merge: bool = False) -> list:
    """make_patches for the graphics card: the same censors as gpu_draw.Items, from the same
    arguments. speed_of(rect): how fast what's there is moving, (x, y) in px/s."""
    height, width = frame.shape[:2]
    exact, style = o.get("shape") == "exact", o.get("face_censor", "off")
    body = frame if body_shape(o) else None
    speed_of = speed_of or (lambda r: (0.0, 0.0))
    whole = (0, 0, width, height)
    items = []
    if o.get("style") == "spotlight" and spot is not None:  # still worked out here, shown by the card
        got = _spotlight(frame, regions, boxes, o, outlines, spot, faces, clear, text)
        if got is not None:
            items.append(gpu_draw.Item(whole, [(shapes.BOX, whole, None)], o, image=got))
    else:
        words, said = effects.caption_line(o, time.monotonic()), []
        for look, rs, bs in by_style(regions, boxes, o, kind_of, merge, text):
            if o.get("shape", "rounded") == "box":
                built = [(r, [(shapes.BOX, b, None) for b in rs if shapes._inside(b, r)]) for r, _ in shapes.join_boxes(rs, clear)]
            else:
                built = shapes.layers(rs, bs, width, height, body, outlines, clear, exact, text, first_oval(o))
            items += [gpu_draw.Item(r, todo, look, grid_of(r) if grid_of else (0.0, 0.0), speed_of(r)) for r, todo in built]
            if words and look.get("style") != "label":
                said += [i for i in (gpu_draw.words_on(r, look, words, speed_of(r)) for r, _ in built) if i is not None]
        items += said  # (on top of all of them)
    if style == "off":
        return items
    for box in face_boxes:
        x, y, w, h = box
        oval = (shapes.ELLIPSE, (x + w // 2, y + h // 2, max(1, w // 2), max(1, h // 2)), None)
        rect, todo, look, image = box, [oval, (shapes.PART, (0, 0, 0, 0), None)], o, None
        if style == "eye_bar":
            near, look = _eyes_of(box, eye_info), dict(o, style="black")
            if near is not None:
                got = _eye_bar(box, near, width, height)
                if not got:
                    continue
                rect, mask = got
                todo = [(shapes.MASK, rect, mask)]
            else:
                rect = _level_bar(box, width, height)
                if not rect:
                    continue
                todo = [(shapes.BOX, rect, None)]
        elif style == "emoji":
            image = np.dstack([_smiley(w, h)[0], np.full((h, w), 255, np.uint8)])
        else:
            look = _face_look(o, style)
        items.append(gpu_draw.Item(rect, todo, look, speed=speed_of(box), image=image))
    return items


def _cut_exempt(patches: list, exempt: np.ndarray) -> list:
    """Every patch with the exempt area (a grid of _Exempt.STEP px cells) made transparent."""
    s = _Exempt.STEP
    out = []
    for (x, y, w, h), img in patches:
        sub = exempt[y // s:-(-(y + h) // s), x // s:-(-(x + w) // s)]
        if not sub.any():
            out.append(((x, y, w, h), img))
            continue
        big = cv2.resize(sub.astype(np.uint8) * 255, (sub.shape[1] * s, sub.shape[0] * s),
                         interpolation=cv2.INTER_NEAREST)
        ox, oy = x - (x // s) * s, y - (y // s) * s
        keep = 255 - big[oy:oy + h, ox:ox + w]
        q = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        a = np.frombuffer(q.constBits(), np.uint8).reshape(h, q.bytesPerLine() // 4, 4)[:, :w]
        a = cv2.multiply(np.ascontiguousarray(a), cv2.merge([keep] * 4), scale=1 / 255)
        out.append(((x, y, w, h), QImage(a.data, w, h, w * 4, QImage.Format.Format_ARGB32_Premultiplied).copy()))
    return out


def _patches(frame: np.ndarray, regions: list, boxes: list, o: dict, outlines=None,
             spot: spotlight.Spotlight | None = None, faces: list = (), clear: list = (),
             text: list = (), grid_of=None) -> list:
    """[(rect, QImage), ...] for the overlay: boxes, or curved shapes that contain them.
    outlines: the outline model's latest results for the "body" shape (shapes.Outlines); areas
    without one follow skin colour. spot / faces: the spotlight tease (one patch covering the
    whole monitor) and the boxes of uncensored body parts (faces...) it may go to."""
    height, width = frame.shape[:2]
    box = o.get("shape", "rounded") == "box"
    if o.get("style") == "spotlight" and spot is not None:
        out = _spotlight(frame, regions, boxes, o, outlines, spot, faces, clear, text)
        if out is None:
            return []
        return [((0, 0, width, height),
                 QImage(out.data, width, height, width * 4, QImage.Format.Format_ARGB32_Premultiplied).copy())]
    if box:  # overlapping boxes as one patch (one pixel grid, no seam)
        return [(r, patch_image(frame, r, o, m, grid_of(r) if grid_of else None))
                for r, m in shapes.join_boxes(regions, clear)]
    body = frame if body_shape(o) else None
    return [(rect, patch_image(frame, rect, o, mask, grid_of(rect) if grid_of else None))
            for rect, mask in shapes.build(regions, boxes, width, height, body, outlines, clear,
                                           o.get("shape") == "exact", text, first_oval(o))]


def _spotlight(frame: np.ndarray, regions: list, boxes: list, o: dict, outlines, spot: spotlight.Spotlight,
               faces: list, clear: list, text: list) -> np.ndarray | None:
    """The spotlight's picture for the whole monitor (premultiplied B, G, R, A), or None."""
    if not regions:
        spot.reset()
        return None
    height, width = frame.shape[:2]
    built = ([(r, m if m is not None else np.full((r[3], r[2]), 255, np.uint8))
              for r, m in shapes.join_boxes(regions, clear)] if o.get("shape", "rounded") == "box" else
             shapes.build(regions, boxes, width, height, frame if body_shape(o) else None, outlines, clear,
                          o.get("shape") == "exact", text, first_oval(o)))
    return spot.render(frame, built, list(faces), o.get("intensity", "medium"), time.monotonic(),
                       min(0.5, max(0.0, float(o.get("spotlight_slip", 0.15)))),
                       o.get("spotlight_motion", "track"))


class OcrThread(threading.Thread):
    """Runs OCR on its own slower timer so it never stalls the NSFW loop."""

    def __init__(self, monitor: dict, words: list[str], interval_ms: int, threads: int):
        super().__init__(daemon=True, name="ocr")
        self.monitor, self.words, self.interval = monitor, words, interval_ms / 1000
        self.threads = threads
        self.paused = False
        self.last_ms = 0.0
        self._rects: list = []
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def run(self) -> None:
        from .ocr import TextFinder  # loads OCR models in this thread
        finder = TextFinder(self.words, self.threads)
        grabber = Grabber(self.monitor)  # mss: OCR is slow anyway
        try:
            while not self._stop.is_set():
                t0 = time.perf_counter()
                if self.paused:
                    with self._lock:
                        self._rects = []
                else:
                    try:
                        rects = finder.find(grabber.grab())
                    except Exception as e:  # keep the OCR thread alive whatever happens
                        print(f"[ocr] error: {str(e)[:160]}")
                        grabber.close()
                        grabber = Grabber(self.monitor)
                        rects = []
                    with self._lock:
                        self._rects = rects
                    self.last_ms = (time.perf_counter() - t0) * 1000
                self._stop.wait(max(0.05, self.interval - (time.perf_counter() - t0)))
        finally:
            grabber.close()

    def rects(self) -> list:
        with self._lock:
            return list(self._rects)

    def stop(self) -> None:
        self._stop.set()


def _not_among(dets: list, checked: list) -> list:
    """The finds that aren't among the checked ones (same part, about the same place)."""
    return [d for d in dets if not any(d.label == c.label and _overlap(d.rect, c.rect) > 0.3 for c in checked)]


class DetectWorker(QThread):
    patches_ready = Signal(list)

    def __init__(self, cfg: dict, monitor: dict, index: int):
        super().__init__()
        self.cfg, self.monitor, self.index = cfg, monitor, index
        self.name = f"monitor {index}"
        self.paused = False
        self.test_mode = bool(cfg["nsfw"]["test_mode"])
        self.why = False  # print what triggered each censor box (--why)
        self.shown: list = []  # censored areas on screen now (read by the audio muter)
        self.finds: list = []  # all that the last scan found, (label, share of the picture): for tease.Director
        self.drawn: list | None = None  # the same as they're drawn, gpu_draw.Items (None: not by the card)
        self.resting = False  # an allowlisted app fills its monitor (this and pace: for the control panel)
        self.pace: tuple | None = None  # (scans a second, ms a scan), over the last few seconds
        # The overlay is visible to screen capture (a screenshot or recording is being taken,
        # shield.py), so this monitor's own captures show the censor: what's censored stays as it
        # is (no following, nothing expires, no redraws from the picture under it); new things
        # elsewhere are still found and censored.
        self.capture_visible = False
        # The censor drawn on the graphics card (gpu_draw.Card, [overlay] gpu_drawing) instead of
        # through patches_ready and Qt. on_card: whether to, set by whoever made this worker;
        # card_window: the window it shows in (overlay.Overlay.add_card_window).
        self.on_card = False
        self.strict_on = False  # its monitor shows the delayed, checked copy (strict mode) now
        self.card_window: int | None = None
        self.card: gpu_draw.Card | None = None
        self._card_retry = 0.0  # when to try the card again after it failed
        self._card_new: gpu_draw.Card | None = None      # opened, not in use yet
        self._card_opening: threading.Thread | None = None
        self._outlines = shapes.Outlines()  # the loop's (_outline finishes new ones for it)
        self._eye_finder = None  # eyes.EyeFinder, made the first time an eye bar needs it
        self._eye_failed = False
        self._outline_failed: set = set()  # outline models that errored on this monitor
        self._running = True

    def stop(self) -> None:
        self._running = False

    def _make_detector(self, use_gpu: bool) -> NsfwDetector:
        """One detector for both scans. On the GPU it works in chunks the size of the main
        scan's tiles (8 for 2 rows; NudeNet's whole-screen pass runs on its own, shaped like the
        screen); the small-content scan is a few such chunks, so it never holds the GPU for long.
        One-image-at-a-time models (HotScreen) run every image on its own."""
        n = self.cfg["nsfw"]
        w, h = self.monitor["width"], self.monitor["height"]
        wide = bool(n.get("wide_active"))
        rows = [r for r in n["tile_rows"] if not (wide and r == 0)]
        chunk = max(1, tile_count(w, h, rows)) if rows else 1
        path = n["model_path"]
        # On the graphics card, a half-precision copy when there is one (tools\make_fp16.py): ~35%
        # faster per scan with the same detections (scores within 0.02 on 49 test images). The
        # CPU stays on the full-precision file (half precision is slower there).
        half = path.replace("-fp32.onnx", "-fp16.onnx") if path.endswith("-fp32.onnx") else ""
        if use_gpu and half and os.path.exists(half):
            det = NsfwDetector(half, n["resolution"], True, n["threads"], n["gpu_device"],
                               fixed_batch=chunk, wide=wide)
            if not det.on_gpu:  # no usable graphics card after all
                det = None
        else:
            det = None
        if det is None:
            det = NsfwDetector(path, n["resolution"], use_gpu, n["threads"], n["gpu_device"],
                               fixed_batch=chunk, wide=wide)
        n["resolution"], n["wide_active"] = det.resolution, det.wide  # what the file really takes
        return det

    def _detect(self, which: str, frame, scales) -> list:
        """Run one scan; on a GPU error, switch to the CPU and retry, so an error never
        leaves this monitor uncensored."""
        det = self._detector
        urgent = which == "main"  # main scans go ahead of small-content chunks on the GPU
        try:
            return det.detect(frame, scales, urgent, merge=False)  # decide.select needs per-scan boxes
        except Exception as e:
            print(f"[{self.name}] {which} scan error on {det.device}: {str(e).splitlines()[0][:160]}")
            if det.on_gpu:
                print(f"[{self.name}] switching this monitor to CPU")
                self._detector = det = self._make_detector(use_gpu=False)
            try:
                return det.detect(frame, scales, merge=False)
            except Exception as e2:
                print(f"[{self.name}] {which} scan error again: {str(e2)[:160]}")
                return []

    def _scan(self, which: str, frame, scales, scanner: "_Scanner | None" = None) -> list:
        """One scan, then the zoom-in / mirror check of what it found (zoom.py). With a scanner,
        the sure finds are handed over first (_Early), so they're censored as fast as before;
        the rest as they're checked. A main scan keeps the card for itself for its first zoomed looks
        (zoom.FREE_RUNS; outlines and small-content tiles wait, GpuQueue.urgent_scope), then they
        take turns."""
        det = self._detector
        if which == "main" and det is not None:
            with contextlib.ExitStack() as alone:
                alone.enter_context(det.urgent_scope())

                def ease() -> int:
                    alone.close()
                    return SOON
                if scanner is not None:
                    scanner.ease = ease
                return DetectWorker._scan_now(self, which, frame, scales, scanner)
        return DetectWorker._scan_now(self, which, frame, scales, scanner)

    def _scan_tiles(self, job, scanner: "_Scanner") -> "_Fine":
        """The small-content scan of some tiles (_FineTiles): first the ones whose picture just
        changed, checked and handed over before the rest is begun. Finds the zoom check can't
        drop are handed over as soon as their own tile is done, the others one by one as they're
        confirmed. Stops early (the rest stays due) when other tiles change."""
        frame, tiles, first, rest = job
        everything = set(range(len(tiles.rects)))
        if (self._detector.fixed_batch or 1) > 1:  # a model that takes a whole batch: all at once
            found = self._detect("fine", frame, [tiles.rows])
            return _Fine(self._check_zoom(frame, found, False, scanner), [], everything, True)
        labels, need, seen = self._judging(frame)
        out = _Fine([], [], set())
        for group, rank in ((first, SOON), (rest, False)):
            found, done, sure = [], set(), []
            for t in group:
                if group is rest and scanner.hurry:
                    break
                try:
                    found += self._detector.detect_tile(frame, tiles.rects[t], tiles.rows, rank)
                    done.add(t)
                except Exception:  # _detect reports it, and moves this monitor to the CPU
                    found, done = self._detect("fine", frame, [tiles.rows]), everything
                    break
                now = [d for d in found if d.label in labels and zoom.settled(d, need, seen)]
                if len(now) > len(sure):
                    sure = now
                    scanner.post(replace(out, early=sure))

            def progress(checked: list, sure=sure, out=out) -> None:
                scanner.post(replace(out, early=[d for d in checked if d.label in labels] + _not_among(sure, checked)))
            if done:
                judged = self._check_zoom(frame, _merge_overlaps(found), rank, scanner, progress=progress)
                out = _Fine(out.judged + judged, [], out.done | done)
                scanner.post(out)
            if done is everything:
                break
        return replace(out, final=True)

    def _scan_now(self, which: str, frame, scales, scanner: "_Scanner | None" = None) -> list:
        dets = self._detect(which, frame, scales)
        progress = None
        if scanner is not None:
            labels, need, seen = DetectWorker._judging(self, frame)
            sure = [d for d in dets if d.label not in labels or zoom.settled(d, need, seen)]

            def progress(checked: list) -> None:  # each find as soon as it's confirmed
                scanner.post(_Early(checked + _not_among(sure, checked)))
        return DetectWorker._check_zoom(self, frame, dets, which == "main", scanner, True, progress,
                                        getattr(scanner, "ease", None))

    def _judging(self, frame) -> tuple:
        """(labels being censored, need(det) -> the score it needs, seen(rows) -> how much that scan
        shrank the frame): what the zoom check decides by."""
        n, det, (h, w) = self.cfg["nsfw"], self._detector, frame.shape[:2]
        return (active_labels(self.cfg, self.test_mode), lambda d: threshold_for(n, d.rows, d.label),
                lambda rows: scan_scale(w, h, rows, det.resolution, det.wide))

    def _check_zoom(self, frame, dets: list, urgent, scanner: "_Scanner | None" = None,
                    hand_over: bool = False, progress=None, ease=None) -> list:
        """The zoom check (zoom.py) of one scan's finds. hand_over: the settled ones first."""
        if not self.cfg["nsfw"].get("zoom_check", True) or self._detector is None:
            return dets
        labels, need, seen = DetectWorker._judging(self, frame)
        cands = [d for d in dets if d.label in labels and d.score >= need(d) * zoom.LOOSE]
        if not cands:
            return dets
        if hand_over and scanner is not None and getattr(self, "strict_on", False):
            # the picture goes up now, with what isn't sure covered too; the loop has it looked at
            # closer meanwhile
            found = _Found(d for d in dets if d not in cands or zoom.settled(d, need, seen))
            found.doubts = [d for d in cands if not zoom.settled(d, need, seen)]
            return found
        if hand_over and scanner is not None:
            sure = [d for d in dets if d not in cands or zoom.settled(d, need, seen)]
            if any(d in cands for d in sure):
                scanner.post(_Early(sure))
        try:
            out, stats = zoom.check(self._detector, frame, dets, labels, need, seen, urgent,
                                    lambda: getattr(scanner, "hurry", False), progress, ease)
        except Exception as e:
            print(f"[{self.name}] zoom check error ({str(e).splitlines()[0][:120]}); judged unzoomed")
            return dets
        self.zoom_stats = stats
        return out

    def _outline_model(self, kind: str):
        n = self.cfg["nsfw"]
        model = kind  # the exact shape uses MobileSAM: the fast 512-px export, or rembg's
        if kind == "exact" and not segment.available("exact"):
            model = "object"
        return segment.make(model, n["use_gpu"], n["gpu_device"],
                            [p for p in PARTS if part_on(self.cfg, p)] if kind == "exact" else ())

    def _warm_outlines(self, kind: str) -> None:
        """Load the outline model in the background, ahead of the first find."""
        threading.Thread(target=self._outline_model, args=(kind,), daemon=True, name=f"{self.name} outline model").start()

    def _outline(self, job, scanner=None) -> list:
        """Run the body shape's outline model on a frame's censored areas (in the _Scanner
        thread). (kind, [(rect, prob), ...]); no outlines (skin colour) if there's no model or it
        fails. Areas without an outline yet (prev: each area's current one or None) go first, and
        each finished area is handed over at once (scanner.post), with the current outlines of the
        areas still to come, so the first outlines show without waiting for the rest. An area that had
        none is handed over box by box (the exact shape): the others keep their oval until theirs.
        The exact shape may leave boxes for later (segment.EXACT_SHARE): then the result ends
        with more=True, and the worker asks again at the next refresh."""
        frame, items, kind, prev, found = job
        seg = None if kind in self._outline_failed else self._outline_model(kind)
        if seg is None:
            return kind, [], False
        order = sorted(range(len(items)), key=lambda i: bool(prev[i]) if kind == "exact" else prev[i] is not None)
        done, more = [], False
        try:
            for k, i in enumerate(order):
                rect, members = items[i]
                if kind == "exact":  # one outline per box (prev: the area's current ones)
                    def ready(pieces):
                        for _, prob in pieces:  # finished here, so the drawing never waits for it
                            self._outlines.prepared(prob, shapes._exact_ready if self.card else shapes._exact_prep)

                    def each(pieces):
                        ready(pieces)
                        scanner.post((kind, done + pieces + shapes.Outlines.unique(
                            [p for j in order[k + 1:] for p in prev[j]], done + pieces), False))
                    pieces, complete = seg.exact_pieces(frame, members,
                                                        each if scanner is not None and not prev[i] else None, found)
                    ready(pieces)
                    done += pieces
                    more = more or not complete
                else:
                    done.append((rect, seg.outline(frame, rect, members)))
                if scanner is not None and k + 1 < len(order):
                    # exact: an outline reaching into two areas is in both their prev lists, so
                    # once each (shapes.Outlines.unique) - copies would pile up round after round
                    rest = (shapes.Outlines.unique([p for j in order[k + 1:] for p in prev[j]], done)
                            if kind == "exact" else
                            [(items[j][0], prev[j]) for j in order[k + 1:] if prev[j] is not None])
                    scanner.post((kind, done + rest, False))
            return kind, done, more
        except Exception as e:
            print(f"[{self.name}] {kind} outline model error ({str(e).splitlines()[0][:120]}); "
                  "using skin colour for the body shape")
            self._outline_failed.add(kind)
            return kind, [], False

    def _eyes(self, job) -> list:
        """Find the eyes in each face (in the _Scanner thread): [(face rect, eye centre x / w,
        y / h, tilt, eye distance / w)] for the faces where they were found."""
        frame, boxes, tilts = job
        if self._eye_failed:
            return []
        try:
            if self._eye_finder is None:
                self._eye_finder = eyes.EyeFinder()
            out = []
            for (x, y, w, h), tilt in zip(boxes, tilts):
                f = self._eye_finder.find(frame, (x, y, w, h), tilt)
                if f:
                    out.append(((x, y, w, h), (f["centre"][0] - x) / w, (f["centre"][1] - y) / h,
                                f["angle"], f["dist"] / w))
            return out
        except Exception as e:
            print(f"[{self.name}] eye finder error ({str(e).splitlines()[0][:120]}); eye bars stay level")
            self._eye_failed = True
            return []

    def _keep_drawn(self, scene: list | None, look: dict) -> None:
        """What's drawn now, for _touching. (Not the words; and the spotlight is one picture of the whole screen.)"""
        self.drawn = (None if scene is None or look["style"] == "spotlight"
                      else [i for i in scene if i.image is None and (i.look is look or i.look.get("part"))])

    def _allowed(self, o: dict) -> dict:
        """The look without chips in it while nothing may be lighter than usual, and without words while they're off."""
        return config.worded(self.cfg, dict(o, damage=False) if o.get("damage") and self.cfg.get("_escalated") else o)

    def _touching(self):
        """tease.Director.look's on(): whether a place on the desktop is on a censor as it's drawn."""
        items, ox, oy = self.drawn, self.monitor["left"], self.monitor["top"]
        return None if items is None else lambda x, y: any(gpu_draw.touches(i, x - ox, y - oy) for i in items)

    def _putter(self, outlines, spot, teaser, exempt_since):
        """What puts a picture together for lookahead.Film, on its thread: (take, those skipped, again)."""
        o, ox, oy = self.cfg["overlay"], self.monitor["left"], self.monitor["top"]
        lines = shapes.Outlines()
        lines.prepared = outlines.prepared  # (finished once, for both)
        shown, gap = None, _Gap()

        def put(take, skipped, again: bool) -> None:
            nonlocal shown
            rest, card, all_ = take.rest, self.card, take.all()
            height, width = take.image.shape[:2]
            od = teaser.look(self.index, o, [(x + ox, y + oy, w, h) for x, y, w, h in self.shown],
                             {b.kind for b in all_ if b.kind}, time.perf_counter(), self._touching(), self.finds)
            od = self._allowed(od)
            mask, words = exempt_since(take.when), effects.caption_line(od, time.monotonic())
            same = shown is not None and shown[0] is take and shown[1] is mask and shown[2] == words and shown[3] == od
            if card is None or (again and same and od["style"] != "spotlight"):
                return
            for t in (*skipped, take):  # (which boxes had an oval: moved along with the picture)
                if t.motion is not None and (shown is None or t is not shown[0]):
                    lines.missed = [_moved_rect(r, t.motion, width, height) for r in lines.missed]
            boxes = [b.rect for b in all_]
            regions = merge_touching(boxes) if rest["merge"] else boxes
            lines.items, lines.kind, lines.both_ways = take.outlines, rest["kind"], rest["both_ways"]

            def grid_of(rect):  # that of the box overlapping it most
                best = max(all_, key=lambda b: _shared_area(rect, b.rect), default=None)
                return best.grid if best is not None else (0.0, 0.0)
            kinds = {b.rect: b.kind for b in all_}
            left = gap.leave(od.get("uncover"), boxes, [b.rect for b in all_ if b.text], kinds.get)
            scene = make_scene(take.image, regions if left is boxes else merge_touching(left) if rest["merge"] else left,
                               left, od, lines if rest["body_on"] else None, spot, rest["parts"],
                               rest["faces"], rest["eyes"], rest["bellies"], [b.rect for b in all_ if b.text], grid_of,
                               None, kinds.get, rest["merge"])
            card.show(scene, take.image, take.when, mask, False, od.get("fade_ms", 0) / 1000)
            self._keep_drawn(scene, od)
            self.shown, shown = regions, (take, mask, words, dict(od))
        return put

    def _make_grabber(self) -> Grabber:
        g = Grabber(self.monitor, self.index, self.cfg["capture"]["method"])
        print(f"[{self.name}] capture: {g.method}" + (f" ({g.note})" if g.note else ""))
        return g

    def _open_card(self) -> None:
        try:
            self._card_new = gpu_draw.Card(self.monitor, self.card_window, refresh_hz(self.monitor))
        except Exception as e:
            print(f"[{self.name}] can't draw on the graphics card ({str(e)[:120]}); using the processor")
            self._card_retry = time.perf_counter() + CARD_RETRY_S

    def _switch_card(self, grabber, closing: list, wait: bool = False) -> bool:
        """Start or stop drawing on the graphics card, if that's wanted differently now. True: it
        switched, so everything has to be drawn again (there). The old drawing stays up a moment
        longer, until the new one shows (closing: [(when, card)]). Opening the card takes ~0.15 s, so
        it's done aside and used once it's there (wait: now)."""
        card = self.card
        if card is not None and card.error:
            print(f"[{self.name}] drawing on the graphics card stopped ({card.error}); using the processor")
            self._card_retry = time.perf_counter() + CARD_RETRY_S
        want = (self.on_card and bool(self.cfg["overlay"].get("gpu_drawing", True))
                and time.perf_counter() >= self._card_retry)
        if want == (card is not None):
            return False
        if want:
            if self._card_new is None and (self._card_opening is None or not self._card_opening.is_alive()):
                self._card_opening = threading.Thread(target=self._open_card, name=f"{self.name} card", daemon=True)
                self._card_opening.start()
            if wait:
                self._card_opening.join()
            if self._card_new is None:
                return False
            self.card, self._card_new = self._card_new, None
        else:
            self.card = None
            closing.append((time.perf_counter() + 0.2, card))
        if hasattr(grabber, "hand_over"):  # (test stand-ins for the screen don't have it)
            grabber.hand_over(self.card.picture if self.card else None)
        return True

    def run(self) -> None:
        """Safety net: whatever goes wrong, this monitor must keep being censored. If the loop
        ever raises, log it and start it again (fresh detector and capture) a second later."""
        import traceback
        while self._running:
            try:
                self._loop()
            except Exception as e:
                where = traceback.extract_tb(e.__traceback__)[-1]
                print(f"[{self.name}] unexpected error ({type(e).__name__}: {str(e)[:120]} "
                      f"at {os.path.basename(where.filename)}:{where.lineno}); restarting this monitor")
                self.patches_ready.emit([])
                time.sleep(1)

    def _loop(self) -> None:
        """One fast loop per monitor, with the scans in their own threads:

          capture -> follow the held boxes with the picture -> draw      (up to follow_fps)
                  -> the newest frame to the main scan thread whenever it's free
                  -> every fine_interval_ms, to the small-content scan thread

        Scan results come back for the frame they were made on. They're moved forward to the
        newest frame (tracking.motion) before deciding, so a box lands where the picture is now,
        not where it was when the scan started. Between scans the boxes keep following the
        picture, and are drawn stretched a little ahead of fast motion."""
        c = self.cfg
        n, o, teaser = c["nsfw"], c["overlay"], tease.of(c)
        warmed = None  # the outline model already asked for (_warm_outlines)

        self._detector = None
        main_scales, fine_rows = n["tile_rows"], int(n["fine_rows"])
        fine_every = n["fine_interval_ms"] / 1000
        scans_run = main_scales + ([fine_rows] if fine_rows > 0 else [])
        if n["enabled"]:
            self._detector = d = self._make_detector(n["use_gpu"])
            w, h = self.monitor["width"], self.monitor["height"]
            msg = (f"[{self.name}] NSFW model {os.path.basename(d.model_path)} ({n['model_name']}, "
                   f"{d.resolution} px{', screen-shaped whole-screen pass' if d.wide else ''}) on {d.device}; "
                   f"strictness {n['strictness']}, scan {n['scan']}: "
                   f"{tile_count(w, h, main_scales)} images per changed frame")
            if fine_rows > 0:
                msg += f" + {tile_count(w, h, [fine_rows])} for small content every {fine_every:.1f} s"
            print(msg)
        detector = self._detector is not None
        wake = threading.Event()  # set by a scan thread when it has a result
        main = fine = None
        if detector:
            main = _Scanner(f"{self.name} scan", lambda f: self._scan("main", f, main_scales, main), wake)
            main.start()
            if fine_rows > 0:
                fine = _Scanner(f"{self.name} small", lambda job: self._scan_tiles(job, fine), wake)
                fine.start()

        gen = 0                  # bumped when results still in flight must be thrown away
        fine_cands: list = []    # small-content hits, kept (and followed) until their tile's next scan
        fine_early: list = []    # sure ones of tiles still being scanned
        fine_due, fine_stale = 0.0, True
        fine_tiles = _FineTiles(self.monitor["width"], self.monitor["height"], fine_rows)
        fine_new: list = []      # tiles whose picture just changed: scanned at once, before the rest
        fine_asked = 0           # tiles of the scan under way
        fine_seen = [0.0] * len(fine_tiles.rects)  # when the frame of each tile's last scan was taken
        main_dets, main_t = [], -1.0  # the last whole-screen scan's finds, and when it was decided
        pending = True           # the screen changed since the last frame sent to the main scan
        weak_seen: list = []     # weak finds of the last scan, waiting for a second sighting
        next_scan = 0.0
        last_hits: list = []     # boxes of the last decision, kept alive while the screen is still
        last_why: set = set()
        last_look: tuple = ()
        last_labels: set | None = None
        last_boxes: list = []
        last_anim = 0.0
        drawn_frame = None       # the frame the overlay's current patches were made from
        frame = None             # the last frame captured
        last_move = -1.0         # when the picture under a held box last changed
        # Monitors that never stop changing (video, animated wallpaper) are eased off after
        # busy_after_s: main scan at busy_fps, small-content scan half as often. (Censored areas
        # still follow the picture at follow_fps in between.) A monitor whose screen changes after
        # being still is always scanned straight away.
        busy_fps, busy_after = c["capture"]["busy_fps"], c["capture"]["busy_after_s"]
        # ...except that new content on a busy monitor is scanned at once (_NewContent)
        was_visible = False      # capture_visible on the last loop
        news = _NewContent()
        scan_now = False
        # Wallpaper Engine's animation doesn't count as the screen changing ([capture]
        # ignore_wallpaper): it doesn't keep the monitor busy or start scans of its own
        wall = _Wallpaper(self.monitor, _NewContent.STEP)
        exempt = _Exempt(self.monitor)  # allowlisted apps / sites: never drawn over
        drawn_exempt = None
        wall_ignored = 0
        changing_since: float | None = None
        last_change = 0.0

        ocr = None
        if c["ocr"]["enabled"] and c["ocr"]["words"]:
            ocr = OcrThread(self.monitor, c["ocr"]["words"], c["ocr"]["interval_ms"],
                            c["ocr"]["threads"])
            ocr.start()

        allow = AppLookup(c["allowlist"]["apps"], c["allowlist"]["sites"])
        if allow.active:
            print(f"[{self.name}] allowlist: apps {sorted(allow.allowed) or '-'}, "
                  f"sites {allow.site_names or '-'}")
        else:
            allow = None
        app_fills_screen = False
        allowlisted = 0

        grabber = self._make_grabber()
        geo = box_geometry(o)
        hold = RegionHold(geo["padding"], o["hold_ms"], geo["pad_ratio"], geo["merge"], geo["shrink"], SMOOTH_S)
        period = 1 / max(1, c["capture"]["max_fps"])
        pos_pyr: Pyramid | None = None   # the frame the held boxes' positions refer to
        pos_t = 0.0
        pyr_frame = pyr_cache = None     # the last frame made into a pyramid, and its pyramid
        dirty, last_fresh = True, 0.0    # a changed frame not yet followed / drawn
        last_regions: list = []
        last_ocr: list = []
        # Body shape: the outline model runs in its own thread (started the first time the body
        # shape is used) every body_refresh_ms while the censored areas or the picture under them
        # change; its results follow the areas in between (shapes.Outlines).
        shaper = None
        outlines = shapes.Outlines()
        shape_due, shape_dirty, new_outline = 0.0, True, False
        shaped_frame, shaped_regions = None, []  # what the outline model was last given
        shaped_pyr = None                         # and that frame's pyramid, if it had one
        lead = LEAD_S  # how far ahead moving censors reach (less when the graphics card draws them)
        outlines.ahead = lambda r: hold.ahead(r, lead)  # moving outlines drawn ahead too
        self._outlines = outlines
        closing: list = []       # cards on their way out (_switch_card)
        # Strict mode ([overlay] strict): the card shows its own copy of the screen, and only pictures
        # whose own scan is done. One picture at a time is taken, scanned and handed over.
        strict = strict_said = False
        kept = checked = None    # the last picture the card kept / whose scan is done
        kept_exempt = None       # where allowlisted windows were then
        twin = None              # a later picture that turned out to be the kept one again
        scan_sent = 0.0          # when the scan under way was started
        fine_sent = 0.0          # and the small-content one
        unseen: dict = {}        # tiles of new content the small-content scan hasn't seen yet -> since when
        owed = False             # something to show had to wait on the last loop
        # With a longer delay pictures are taken and scanned ahead, and put together only just before
        # they go up, with what later ones showed (lookahead.py).
        film: lookahead.Film | None = None
        film_was = None          # the one before: its last scan may still be under way
        take = taken = None      # the picture in hand; that, if it's new
        # What the scan isn't sure of is looked at closer by a scan of its own, while pictures go on.
        closer: _Scanner | None = None
        close_asked, close_at = [], 0.0  # what it's looking at, since when
        close_cands: list = []   # what it said yes to: kept (and followed) until its next answer
        refused: list = []       # (rect, when): what it said no to: not covered as a doubt again right away
        doubts: list = []        # (rects) not decided yet: covered on the picture in hand
        scene_t = 0.0            # when what's on screen began (the last big change's picture)
        allowed = (None, None, None)  # (allowed windows now, then, both)

        exempts: collections.deque = collections.deque(maxlen=64)  # (from when on, where allowlisted windows were)
        exempt_all: tuple = ((), None)

        found_as: list = []  # strict mode: [(rect, label)] of what's held (its held boxes don't know)

        def kind_at(rect):
            """What was found at this box: the detector's label."""
            best = max(found_as, key=lambda f: _overlap(f[0], rect), default=None)
            return best[1] if best is not None and _overlap(best[0], rect) > 0.2 else hold.kind(rect)

        def exempt_since(when: float):
            """Where there was an allowlisted window from then until now, all the time (lookahead's thread asks)."""
            nonlocal exempt_all
            h = list(exempts)
            masks = [m for n, (_, m) in enumerate(h) if n + 1 == len(h) or h[n + 1][0] >= when - 0.25]
            if not masks or any(m is None for m in masks):
                return None
            if len(masks) == 1:
                return masks[0]
            if len(exempt_all[0]) != len(masks) or any(a is not b for a, b in zip(exempt_all[0], masks)):
                exempt_all = masks, np.logical_and.reduce(masks)
            return exempt_all[1]
        self._switch_card(grabber, closing, wait=True)
        # Spotlight tease: its window's state, and the uncensored body parts (faces, feet, ...) it
        # may go to (from the main scan, followed with the picture like the censored areas)
        spot = spotlight.Spotlight()
        faces: list = []
        # Faces hidden while something's censored ([overlay] face_censor), held like the censored
        # areas so they don't blink, with a little room around each
        face_hold = RegionHold(0, o["hold_ms"], 0.12, smooth_s=SMOOTH_S)
        # [nsfw] show_belly: the bellies the main scan finds, held and followed the same way, cut
        # out of the censor shapes
        belly_hold = RegionHold(0, o["hold_ms"])
        last_bellies: list = []
        drawn_bellies: list = []
        last_faces: list = []   # the last scan's face boxes
        # Eye bar: where the eyes are and the head's tilt (eyes.py, in its own thread ~5 times a
        # second while faces are hidden with the eye bar), followed with the picture in between
        eye_scan = None
        eye_info: list = []
        eye_due, new_eyes = 0.0, False
        drawn_faces: list = []  # face boxes on screen now
        gap = _Gap()             # the part the teasing director leaves bare, if it does
        frames = detections = follows = 0
        last_report = time.perf_counter()

        def stop_film() -> None:
            nonlocal film, film_was, take, taken
            if film is not None:
                film.stop()
                film_was, film, take, taken = film, None, None, None

        def reset() -> None:
            nonlocal gen, fine_cands, fine_stale, pending, last_hits, pos_pyr, last_regions, shape_dirty
            nonlocal faces, eye_info, fine_early, fine_new, main_dets, checked
            stop_film()
            fine_early, fine_new, main_dets = [], [], []
            eye_info = []
            while closing:
                closing.pop()[1].close()
            hold.clear()
            face_hold.clear()
            belly_hold.clear()
            faces = []
            spot.reset()
            outlines.clear()
            shape_dirty = True
            self.shown, self.finds = [], []
            unseen.clear()
            checked, self.strict_on = None, False
            doubts.clear(), refused.clear(), close_cands.clear()
            if self.card is not None:
                self.card.lift()
            gen += 1
            fine_cands, fine_stale, pending, last_hits, pos_pyr = [], True, True, [], None
            if last_regions:
                if self.card is not None:
                    self.card.show([], frame, 0.0)
                self.patches_ready.emit([])
                last_regions = []

        try:
            while self._running:
                t0 = time.perf_counter()
                if ocr:
                    ocr.paused = self.paused or app_fills_screen
                if self.paused:
                    reset()
                    time.sleep(0.2)
                    continue

                # An allowlisted app covering this whole monitor (e.g. a fullscreen game):
                # skip detection entirely, which also gives the GPU back to the game.
                if allow:
                    self.resting = fills = allow.fills_monitor(self.monitor)
                    if fills != app_fills_screen:
                        app_fills_screen = fills
                        print(f"[{self.name}] allowlisted app/site fills this monitor: detection paused"
                              if fills else f"[{self.name}] detection resumed")
                    if fills:
                        reset()
                        time.sleep(period)
                        continue

                if self._detector is not None and n.get("keep_gpu_ready", True):
                    self._detector.stay_ready()
                # Not while the censor shows in captures (the copy would show itself), nor while a scan
                # doesn't come back: the real screen shows then, censored the usual way.
                want_strict = strict_on(self.cfg)
                was_strict, strict = strict, (
                    want_strict and self.card is not None and main is not None and self._detector.on_gpu
                    and not self.capture_visible and (main.idle or t0 - scan_sent < STRICT_WAIT_S)
                    and not any(f.stuck(t0, STRICT_WAIT_S) for f in (film, film_was) if f is not None))
                delay = o.get("strict_delay_ms", 20) / 1000
                ahead = strict and delay >= lookahead.AHEAD_S and grabber.method in ("dxgi", "dxgi-hdr", "wgc")
                if film is not None and (not ahead or film.card is not self.card):
                    stop_film()
                if self.card is not None:
                    self.card.strict(delay if strict else None)
                if ahead and film is None and main.idle:
                    self.strict_on = True  # (from its first scan on)
                    main.take(gen)  # (the picture in hand is taken again)
                    film = lookahead.Film(self.name, grabber, self.card,
                                          lambda f: self._scan("main", f, main_scales, main),
                                          self._putter(outlines, spot, teaser, exempt_since), wake, delay, _same_picture)
                    unseen.clear()
                if film is not None:
                    film.delay = delay
                if strict != was_strict:
                    pending, checked = True, None
                    for left in (unseen, doubts, refused, close_cands):
                        left.clear()
                self.strict_on = news.strict = strict
                if strict != strict_said and (strict or not want_strict):
                    strict_said = strict
                    print(f"[{self.name}] strict mode {'on: only checked pictures are shown' if strict else 'off'}")
                try:
                    # A scan result waiting: draw it on the frame in hand first (it's what the
                    # scan saw, or newer), rather than capturing and converting a new one before
                    # the censor goes up; the next turn captures as usual.
                    # (Strict: the next one's only taken when this one's scan is over.)
                    if film is not None:
                        taken = film.next()
                        if taken is not None:
                            take, frame = taken, taken.image
                        elif take is None:  # none yet
                            wake.wait(0.05)
                            wake.clear()
                            continue
                    elif frame is not None and main is not None and (main.ready(gen) or (strict and not main.idle)):
                        grabber.changed = False
                    else:
                        frame = grabber.grab()
                except Exception as e:  # e.g. monitor asleep or resolution changed
                    print(f"[{self.name}] capture error: {e}; retrying")
                    stop_film()
                    grabber.close()
                    time.sleep(1)
                    grabber = self._make_grabber()
                    reset()
                    continue
                changed = grabber.changed if film is None else taken is not None
                if film is None and strict and kept is not None and frame is not kept and (
                        frame is twin or (changed and _same_picture(frame, kept))):
                    # Nothing really changed (Windows may well report the copy itself going up): not a
                    # new picture, or it would be scanned and shown over and over.
                    twin, frame, changed = frame, kept, False
                when = take.when if film is not None else getattr(grabber, "when", 0.0) or t0  # when that picture was on screen
                height, width = frame.shape[:2]
                frames += 1
                if changed:
                    s_ = _NewContent.STEP
                    wmask = (wall.update(t0, (len(range(s_ // 2, height, s_)), len(range(s_ // 2, width, s_))))
                             if c["capture"].get("ignore_wallpaper", True) else None)
                    new_content, only_wall = news.check(frame, t0, wmask)
                    if only_wall and not strict:
                        changed = False  # just the wallpaper moving
                        wall_ignored += 1
                    elif new_content:
                        scan_now = True
                        if fine:
                            touched = fine_tiles.touched(news.new_mask)
                            fine_new += [t for t in touched if t not in fine_new]
                            if strict:
                                unseen.update((t, t0) for t in touched if t not in unseen)
                                if news.cut:
                                    scene_t, refused = when, []
                                    if film is not None:
                                        take.cut = True
                if changed:
                    changing_since = changing_since or t0
                    last_change = t0
                    pending = fine_stale = True
                elif t0 - last_change > 0.25:  # still for a moment (checks run twice per frame)
                    changing_since = None
                busy = changing_since is not None and t0 - changing_since >= busy_after
                # A new picture to follow and draw: at most follow_fps times a second (the screen
                # is checked twice as often, so no frame waits long to be noticed).
                dirty = dirty or changed
                fresh = dirty and (strict or t0 - last_fresh >= 0.9 / max(1, c["capture"]["follow_fps"]))
                if fresh:
                    dirty, last_fresh = False, t0
                following = hold.active() or bool(fine_cands or fine_early or close_cands or refused)
                close_res = closer.take(gen) if closer and strict else None
                main_res = main.take(gen) if main else None
                fine_res = fine.take(gen) if fine else None
                decide = film is not None and (taken is not None or pending)  # its scan is done already
                send_main = (film is None and bool(main) and pending and main.idle
                             and (t0 >= next_scan or scan_now or strict))
                fine_all = fine_stale and t0 >= fine_due
                send_fine = bool(fine) and fine.idle and (bool(fine_new) or fine_all)
                if main:  # a scan's extra work (zoom checks, unchanged tiles) gives way to these
                    main.hurry = scan_now or (pending and t0 >= next_scan)
                if fine:
                    # (looking ahead, something changes at nearly every picture: the other tiles get their
                    # turn first, or they'd never be done; what's found late still goes back)
                    fine.hurry = bool(fine_new) and (film is None or t0 - fine_sent > min(FINE_TURN_S, delay / 4))

                # This frame as a grey pyramid (made once per frame): needed to follow boxes, to
                # move scan results to the frame the held boxes are placed on, and (sent along
                # with a frame to a scan) for that scan's results.
                pyr = None
                if (fresh and following) or main_res or fine_res or close_res or send_main or send_fine or decide:
                    if frame is not pyr_frame:
                        pyr_frame, pyr_cache = frame, Pyramid(frame)
                        pyr_cache.at, pyr_cache.when = t0, when
                    pyr = pyr_cache
                if decide:
                    main_res, pending, scan_now = (take.dets, pyr), False, False
                    if taken is not None:
                        take.pyr, kept, kept_exempt = pyr, frame, exempt.mask

                # Hand this frame to the scans that are free - first, so they start while this
                # turn follows and draws.
                if send_main:
                    if strict and frame is not kept:
                        self.card.keep(frame, when)
                        kept, kept_exempt = frame, exempt.update(c["allowlist"], t0, width, height)
                    main.submit(frame, pyr, gen)
                    scan_sent = t0
                    pending = scan_now = False
                    next_scan = t0 + (1 / max(1, busy_fps) if busy else period)
                if send_fine:
                    fine_sent = t0
                    # the longest unseen first: a scan that's cut short goes on from there
                    rest = sorted((t for t in range(len(fine_tiles.rects)) if t not in fine_new),
                                  key=fine_seen.__getitem__) if fine_all else []
                    fine.hurry = False
                    fine.submit((frame, fine_tiles, fine_new, rest), pyr, gen)
                    fine_asked, fine_new = len(fine_new) + len(rest), []
                    if fine_all:
                        fine_due = t0 + (min(fine_every, FINE_AHEAD_S) if film is not None else fine_every * (2 if busy else 1))
                        fine_stale = False

                # 1. Follow everything held with the picture: from the frame its positions refer
                # to (pos_pyr) to this one.
                visible = self.capture_visible
                if visible != was_visible:
                    pos_pyr, was_visible = None, visible  # follow afresh from the next frame
                if fresh and following:
                    if pos_pyr is not None and pos_pyr is not pyr:
                        # while the censor shows in captures, its inside can't be seen: follow the
                        # picture around it instead
                        # (what the closer look said yes or no to moves by its own picture, too)
                        motion_of = _group_motion(hold.boxes() + [d.rect for d in close_cands] + [r for r, _ in refused],
                                                  pos_pyr, pyr, ring=visible)
                        gone = None if visible else lambda r: replaced(pos_pyr, pyr, r)
                        hold.move(motion_of, t0 - pos_t, width, height, gone, pyr.at)
                        if taken is not None:
                            taken.motion = motion_of
                        # (a find whose picture is gone mustn't renew its censor: let_go decides)
                        fine_cands = _moved(fine_cands, motion_of, width, height, gone)
                        fine_early = _moved(fine_early, motion_of, width, height, gone)
                        close_cands = _moved(close_cands, motion_of, width, height, gone)
                        refused = [(_moved_rect(r, motion_of, width, height), t) for r, t in refused]
                        faces = _moved(faces, motion_of, width, height)
                        face_hold.move(motion_of, t0 - pos_t, width, height)
                        belly_hold.move(motion_of, t0 - pos_t, width, height)
                        outlines.move(motion_of, width, height)
                        eye_info = [(_moved_rect(e[0], motion_of, width, height), *e[1:]) for e in eye_info]
                        last_move = t0
                        follows += 1
                    pos_pyr, pos_t = pyr, t0
                elif not following:
                    pos_pyr = None
                # Scan results are moved to the frame the held boxes are placed on.
                target = pos_pyr if pos_pyr is not None else pyr

                # 2. Scan results: move them from the frame they were made on to that frame.
                labels = active_labels(c, self.test_mode)
                if labels != last_labels:  # switched in the tray: look again, also at a still screen
                    if last_labels is not None:
                        pending = scan_now = fine_stale = True
                    last_labels = labels

                def censor(rects: list, add_only: bool, kinds: list | None = None) -> list:
                    """Hold these boxes, less those on allowlisted windows; the ones that were held."""
                    nonlocal allowlisted
                    allowlisted = 0
                    if allow and rects:
                        # Drop boxes that sit entirely on an allowlisted app's visible window.
                        kept = [k for k, r in enumerate(rects)
                                if not allow.rect_allowed(r, self.monitor["left"], self.monitor["top"])]
                        allowlisted = len(rects) - len(kept)
                        rects, kinds = [rects[k] for k in kept], kinds and [kinds[k] for k in kept]
                    if self.capture_visible and rects:
                        # can't follow motion while the censor shows in captures (its own patches
                        # hide what's under them, and a part sticking out is found cut short), so
                        # what's found now gets a wider margin
                        rects = [r for r in (pad_and_clip(r, 0, width, height, CAPTURE_MARGIN) for r in rects) if r]
                        kinds = None
                    hold.update(rects, t0, width, height, add_only=add_only, kinds=kinds)
                    return rects

                if fine_res is not None:
                    res, f_pyr = fine_res
                    keep = lambda dets: [d for d in dets if d.label in labels  # noqa: E731
                                         and (d.checked or d.score >= threshold_for(n, d.rows, d.label))]
                    judged, fine_early = keep(res.judged), keep(res.early)
                    mo = _pair_motion(judged + fine_early, f_pyr, target)
                    judged, fine_early = _moved(judged, mo, width, height), _moved(fine_early, mo, width, height)
                    # a tile's new finds replace its old ones; other tiles' finds stay
                    fine_cands = judged + [d for d in fine_cands if fine_tiles.home(d.rect) not in res.done
                                           and not any(j.label == d.label and _overlap(j.rect, d.rect) > 0.45
                                                       for j in judged)]
                    for t in res.done:
                        fine_seen[t] = f_pyr.at
                        if unseen.get(t, 1e18) <= f_pyr.at:
                            del unseen[t]
                    if res.final and len(res.done) < fine_asked:  # stopped early for other tiles
                        fine_stale, fine_due = True, t0
                    if main_res is None:
                        # Censored at once: what the last whole-screen scan found is only needed
                        # for the cross-scale check (decide.py).
                        hits = select((main_dets if t0 - main_t < 0.5 else []) + fine_cands + fine_early,
                                      labels, n, width, height, scans_run)
                        held = censor([d.rect for d in hits if d.rows == fine_rows], True,
                                      [d.label for d in hits if d.rows == fine_rows])
                        if f_pyr is not target:
                            hold.mark([r for r in held if replaced(f_pyr, target, r)], target.at)
                        face_hold.update([], t0, width, height)
                        belly_hold.update([], t0, width, height)
                    if res.final:
                        pending = True  # decide again with them (on a still screen: scan it once more)
                if close_res is not None:
                    answer, f_pyr = close_res
                    yes = [d for d in answer if d.label in labels
                           and (d.checked or d.score >= threshold_for(n, d.rows, d.label))]
                    no = [d for d in close_asked if not any(_overlap(d.rect, y.rect) > 0.3 or _centre_in(d.rect, y.rect)
                                                            for y in yes)]
                    mo = _pair_motion(yes + no, f_pyr, target)
                    close_cands = _moved(yes, mo, width, height)
                    refused += [(d.rect, t0) for d in _moved(no, mo, width, height)]
                    if film is not None and no:
                        film.refuse([d.rect for d in _moved(no, mo, width, height)])
                    if main_res is None and fine_res is None:
                        hits = select((main_dets if t0 - main_t < 0.5 else []) + fine_cands + fine_early + close_cands,
                                      labels, n, width, height, scans_run)
                        got = censor([d.rect for d in hits if d.checked], False, [d.label for d in hits if d.checked])
                        if f_pyr is not target:
                            hold.mark([r for r in got if replaced(f_pyr, target, r)], target.at)
                        face_hold.update([], t0, width, height)
                        belly_hold.update([], t0, width, height)
                        doubts = [r for r in doubts if not any(_overlap(r, q) > 0.45 for q, _ in refused)]
                if main_res is not None:
                    dets, f_pyr = main_res
                    final = not isinstance(dets, _Early)
                    detections += final
                    useful = labels | RELATED | set(BELLIES)  # other labels can't change the decision
                    main_now = [d for d in dets if d.label in useful]
                    main_now = _moved(main_now, _pair_motion(main_now, f_pyr, target), width, height)
                    if final:
                        main_dets, main_t = main_now, t0
                        self.finds = [(d.label, d.rect[2] * d.rect[3] / (width * height)) for d in main_now or fine_cands
                                      if d.checked or d.score >= 0.4]
                    if f_pyr is pyr_cache and pyr_frame is frame:
                        checked = frame
                    hits = select(main_now + fine_cands + fine_early + close_cands, labels, n, width, height, scans_run)
                    if n.get("confirm_weak", True):
                        # a weak new find must be seen by two scans in a row (one-frame mistakes
                        # don't last); sure finds, ones next to a censor already shown, and the
                        # small-content scan's (kept from scan to scan) count at once
                        small = [d for d in hits if d.rows == fine_rows]
                        hits, weak = _confirm([d for d in hits if d.rows != fine_rows], weak_seen, hold.boxes())
                        hits = small + hits
                        if final:
                            weak_seen = [d.rect for d in weak]
                        if strict:  # nothing's shown before it's decided: covered now, not next time
                            hits, weak = hits + weak, []
                        if weak:  # look again straight away (a scan still checking stops early)
                            pending = scan_now = True
                    if strict:
                        unsure = [d for d in getattr(dets, "doubts", ()) if d.label in labels]
                        unsure = _moved(unsure, _pair_motion(unsure, f_pyr, target), width, height)
                        refused = [(r, t) for r, t in refused if t0 - t < REFUSED_S]
                        doubts = [d.rect for d in unsure if not any(_overlap(d.rect, r) > 0.45 for r, _ in refused)
                                  and not any(gpu_draw._share(d.rect, h.rect) > 0.95 for h in hits)]
                        if closer is None:
                            closer = _Scanner(f"{self.name} closer look",
                                              lambda job: self._check_zoom(*job, False, closer), wake)
                            closer.start()
                        # (also at what's sure, now and then: it makes the boxes fit better)
                        if closer.idle and (doubts or ((unsure or hits) and t0 - close_at > 0.1)):
                            close_asked, close_at = unsure, t0
                            closer.submit((frame, main_now + unsure), pyr, gen)
                    hide_faces = o.get("face_censor", "off") != "off"
                    if o["style"] == "spotlight" or hide_faces:
                        fc = [d for d in dets if d.score >= 0.4 and d.label not in labels
                              and d.label not in spotlight.NOT_PARTS]
                        faces = _moved(fc, _pair_motion(fc, f_pyr, target), width, height)
                    else:
                        faces = []
                    last_faces = [f.rect for f in faces if f.label in spotlight.FACES] if hide_faces else []
                    if allow and last_faces:
                        last_faces = [r for r in last_faces
                                      if not allow.rect_allowed(r, self.monitor["left"], self.monitor["top"])]
                    face_hold.update(last_faces, t0, width, height)
                    if n.get("show_belly"):
                        bl = [d for d in main_now if d.label in BELLIES and d.score >= 0.3]
                        last_bellies = [d.rect for d in bl]
                    else:
                        last_bellies = []
                    belly_hold.update(last_bellies, t0, width, height)
                    if self.why and hits:
                        sig = {(d.label, d.rows, d.rect[0] // 40, d.rect[1] // 40) for d in hits}
                        if sig != last_why:  # print only when what's being censored changes
                            print(f"[{self.name}] why: " + "; ".join(
                                f"{d.label} {d.score:.2f} ({'whole' if d.rows == 0 else f'{d.rows}-row tiles'},"
                                f" {d.rect[2]}x{d.rect[3]} at {d.rect[0]},{d.rect[1]})" for d in hits))
                        last_why = sig
                    # a quick first result only adds boxes: held ones keep their place until
                    # the fitted result (no hopping between the two)
                    if strict and hits:  # (what isn't found just now is still what it was)
                        found_as = [(d.rect, d.label) for d in hits] + [
                            f for f in found_as if not any(_overlap(d.rect, f[0]) > 0.2 for d in hits)]
                    if strict:
                        # a held box stays as it is if it covers what's found here now, for the same calm
                        there = [b for b in hold.boxes() if b]
                        fits = [any(gpu_draw._share(d.rect, b) > 0.97 and b[2] * b[3] < 2.5 * d.rect[2] * d.rect[3]
                                    for b in there) for d in hits]
                        last_hits = (censor([d.rect for d, f in zip(hits, fits) if not f], add_only=False)
                                     + censor([d.rect for d, f in zip(hits, fits) if f], add_only=True))
                    else:
                        last_hits = censor([d.rect for d in hits], add_only=not final, kinds=[d.label for d in hits])
                    if f_pyr is not target:
                        hold.mark([r for r in last_hits if replaced(f_pyr, target, r)], target.at)
                    if final:
                        # Censors left over from a scene that's gone: down now that this scan, and
                        # the small-content scan of those tiles, saw the new one and nothing at all
                        # there (not even something too unsure to censor).
                        maybe = [d.rect for d in main_now + fine_cands + fine_early if d.label in labels]
                        sighted = lambda r: _near_any(r, maybe) or any(_centre_in(m, r) for m in maybe)  # noqa: E731
                        unscanned = lambda r, since: any(fine_seen[t] < since for t in fine_tiles.under(r))  # noqa: E731
                        hold.let_go(lambda r, since: f_pyr.at < since or sighted(r) or unscanned(r, since))
                        if geo.get("scans"):
                            # (near a find isn't enough here: it has to be one like the box; and the
                            # small-content scan has no say in a box the whole-screen one can't overlook)
                            hold.unseen(geo["scans"], f_pyr.at, lambda r: any(_overlap(m, r) > 0.25 for m in maybe),
                                        lambda r, since: min(r[2:]) < 0.15 * height and unscanned(r, since))
                elif fine_res is not None or close_res is not None:
                    pass  # decided above
                elif not changed and not pending and main is not None and main.idle:
                    # Still screen, and the last scan saw this very picture: keep its boxes alive.
                    hold.update(last_hits, t0, width, height)
                    face_hold.update(last_faces, t0, width, height)
                    belly_hold.update(last_bellies, t0, width, height)
                else:
                    hold.update([], t0, width, height)  # just lets old boxes expire
                    face_hold.update([], t0, width, height)
                    belly_hold.update([], t0, width, height)

                if visible:  # the scans can't see under the censor now: keep it all
                    hold.keep(t0)
                    face_hold.keep(t0)
                    belly_hold.keep(t0)

                if pos_pyr is None and target is not None and (hold.active() or fine_cands or fine_early):
                    pos_pyr, pos_t = target, t0  # just started holding: placed on that frame

                # Strictness / style / intensity / colour can change from the tray while running, and the
                # teasing director (off: this is just o) changes how it's drawn, not where.
                ox, oy = self.monitor["left"], self.monitor["top"]
                # (film: that's asked when a picture is put together, _putter)
                od = o if film is not None else teaser.look(
                    self.index, o, [(x + ox, y + oy, w, h) for x, y, w, h in last_regions], hold.kinds(), t0,
                    self._touching(), self.finds)
                od = self._allowed(od)
                look = (n["strictness"], od["style"], od["intensity"], od["color"], o["shape"], o["box_size"],
                        o["padding"], o["pad_ratio"], o["merge"],
                        od["pulse_period_s"], od["pulse_peak"], od["pulse_floor"], od["pulse_level"],
                        o.get("face_censor", "off"), od.get("edge"), od.get("edge_width"), od.get("edge_color"),
                        o.get("label_text"), effects.caption_line(od, time.monotonic()), od.get("uncover"), od.get("opens"),
                        tuple(sorted(od["part_styles"].items())), *(od[k] for k in ("transition", "jelly", "beat_sync", "damage")))
                look_changed = look != last_look
                if look_changed:
                    geo = box_geometry(o)
                    hold.padding, hold.pad_ratio, hold.shrink = geo["padding"], geo["pad_ratio"], geo["shrink"]
                    hold.merge, hold.hold = geo["merge"], o["hold_ms"] / 1000
                    hold.unsure = geo.get("unsure", (0, 0.0))
                    face_hold.hold = belly_hold.hold = o["hold_ms"] / 1000
                    if o.get("face_censor", "off") == "off":
                        face_hold.clear()
                    last_look = look

                # 4. Draw. Moving boxes are stretched to where their picture will be when this
                # reaches the screen.
                switched = self._switch_card(grabber, closing)
                card = self.card
                lead = 0.0 if strict else gpu_draw.lead_s(card.hz, o.get("shape")) if card is not None else LEAD_S
                regions, boxes = hold.view(lead, width, height)
                if strict and last_hits and (film is not None or checked is frame):
                    # what was found on this very picture is covered in full, wherever the held boxes are
                    # by now (one that glides to a new place can be a few pixels short on one side)
                    own = [r for r in (pad_and_clip(r, geo["padding"], width, height, geo["pad_ratio"], geo["shrink"])
                                       for r in last_hits) if r and not _within(r, boxes)]
                    if own:
                        boxes = boxes + own
                        regions = merge_touching(regions + own) if geo["merge"] else regions + own
                extra = []
                if strict and doubts:
                    extra = [r for r in (pad_and_clip(d, geo["padding"], width, height, geo["pad_ratio"], geo["shrink"])
                                         for d in doubts) if r]
                    boxes = boxes + extra
                    regions = merge_touching(regions + extra) if geo["merge"] else regions + extra
                # faces are hidden only while something NSFW is censored on this monitor
                face_boxes = face_hold.view(lead, width, height)[1] if regions else []
                belly_boxes = (belly_hold.view(lead, width, height)[1]
                               if regions and n.get("show_belly") else [])
                want_eyes = bool(face_boxes) and o.get("face_censor") == "eye_bar" and eyes.available()
                if want_eyes and eye_scan is None:
                    eye_scan = _Scanner(f"{self.name} eyes", self._eyes, wake)
                    eye_scan.start()
                got_eyes = eye_scan.take(gen) if eye_scan else None
                if got_eyes is not None:
                    eye_info, new_eyes = got_eyes[0], True
                if not want_eyes:
                    eye_info = []
                elif eye_scan.idle and t0 >= eye_due:
                    tilts = []
                    for fx, fy, fw, fh in face_boxes:  # start from each face's last tilt
                        near = [e[3] for e in eye_info if abs(e[0][0] + e[0][2] / 2 - fx - fw / 2) < fw / 2
                                and abs(e[0][1] + e[0][3] / 2 - fy - fh / 2) < fh / 2]
                        tilts.append(near[0] if near else None)
                    eye_scan.submit((frame, face_boxes, tilts), None, gen)
                    eye_due = t0 + 0.2
                ocr_rects = ocr.rects() if ocr else []
                text_boxes = []
                if ocr_rects:
                    padded = [r for r in (pad_and_clip(r, geo["padding"], width, height, geo["pad_ratio"],
                                                       geo["shrink"])
                                          for r in ocr_rects) if r]
                    boxes, text_boxes = boxes + padded, padded
                    regions = merge_touching(regions + padded) if geo["merge"] else regions + padded
                found_as = [(b, k) for b in boxes if (k := kind_at(b))] if strict else []  # (where they are now)
                # what's drawn: all of it, but for a part the teasing director leaves bare for a moment
                # (that one still counts as censored for everything else)
                left = gap.leave(od.get("uncover"), boxes, text_boxes, hold.kind)
                covers = regions if left is boxes else merge_touching(left) if geo["merge"] else left
                if bool(regions) != bool(last_regions):
                    print(f"[{self.name}] censoring {len(regions)} region(s)" if regions
                          else f"[{self.name}] clear")

                # Body shape: newest outlines in, and the outline model handed this frame when
                # it's free, due, and the picture changed (or an area has no outline yet).
                kind = outline_kind(o)
                body_on = kind is not None
                if body_on and kind != warmed and detections:  # after the first scan, which goes first
                    warmed = kind
                    self._warm_outlines(kind)
                if body_on and shaper is None:
                    shaper = _Scanner(f"{self.name} outline", lambda job: self._outline(job, shaper), wake)
                    shaper.start()
                shaped = shaper.take(gen) if shaper else None
                if shaped is not None and shaped[0][0] == kind:
                    got = shaped[0][1]
                    if got and shaped_pyr is not None and pos_pyr is not None and shaped_pyr is not pos_pyr:
                        # made on an older frame: moved to where the picture is now
                        mo = _group_motion([r for r, _ in got], shaped_pyr, pos_pyr)
                        got = shapes.Outlines.moved(got, mo)
                    outlines.items, new_outline = shapes.Outlines.unique(got), True
                    if shaped[0][2]:  # some boxes were left for later: ask again when due
                        shape_dirty = True
                if outlines.items and (not body_on or outlines.kind != kind):
                    outlines.clear()  # body shape off, or another outline model picked
                    shape_dirty = new_outline = True
                outlines.kind = kind
                outlines.both_ways = geo.get("both_ways", 0.0)
                if not regions and outlines.items:
                    # nothing censored: an old outline must not be put on a new picture there
                    outlines.clear()
                # Redraw only if the picture under the boxes or the boxes themselves changed -
                # or an animated style (pulse) is showing and its next frame is due.
                # (a pulse held at a fixed pulse_level doesn't change, so it needn't be redrawn)
                ex_mask = exempt.update(c["allowlist"], t0, width, height)
                if not exempts or exempts[-1][1] is not ex_mask:
                    exempts.append((t0, ex_mask))
                if strict and ex_mask is not kept_exempt:  # only what's allowed both then and now
                    if ex_mask is not allowed[0] or kept_exempt is not allowed[1]:
                        allowed = (ex_mask, kept_exempt, None if ex_mask is None or kept_exempt is None
                                   else ex_mask & kept_exempt)
                    ex_mask = allowed[2]
                # Strict: only a picture that's checked is handed over, and new content not before the
                # small-content scan of its tiles, for a moment at most.
                hold_back = False
                if strict:
                    limit = o.get("strict_small_ms", 0) / 1000
                    for t in [t for t, since in unseen.items() if t0 - since >= limit]:
                        del unseen[t]
                    hold_back = checked is not frame or kept is not frame
                    look_changed = look_changed or main_res is not None or close_res is not None or owed
                    owed = hold_back
                rate = max((effects.ANIMATED.get(s, 0) for s in (od["style"], *od["part_styles"].values())), default=0)
                if card is not None and od["style"] != "spotlight":
                    rate = None  # the card does those by itself
                spot_on = od["style"] == "spotlight"
                fixed = od["style"] in ("pulse", "heartbeat") and od["pulse_level"] is not None
                animate = (bool(regions) and bool(rate) and not fixed
                           and t0 - last_anim >= 1 / rate and not visible)
                if animate:
                    last_anim = t0
                if film is not None:
                    if main_res is not None or fine_res is not None or close_res is not None or changed or look_changed \
                            or new_outline or new_eyes or boxes != last_boxes or ocr_rects != last_ocr \
                            or face_boxes != drawn_faces or belly_boxes != drawn_bellies:
                        film.wait_from, film.wait_s = min(unseen.values(), default=0.0), o.get("strict_small_ms", 0) / 1000
                        made = shaped_pyr.when if shaped is not None and shaped_pyr is not None else when
                        film.put(take, [lookahead.Box(tuple(b), kind_at(b), hold.grid(b), b in text_boxes,
                                                      any(b is e for e in extra)) for b in boxes],
                                 outlines.items, made, {
                                     "merge": geo["merge"], "body_on": body_on, "kind": kind, "both_ways": outlines.both_ways,
                                     "parts": [f.rect for f in faces if not (face_boxes and f.label in spotlight.FACES)],
                                     "faces": face_boxes, "eyes": eye_info, "bellies": belly_boxes})
                        drawn_faces, new_eyes, drawn_bellies, new_outline = face_boxes, False, belly_boxes, False
                elif not hold_back and (look_changed or switched or strict != was_strict or animate or regions != last_regions or boxes != last_boxes
                        or ocr_rects != last_ocr or (new_outline and regions) or face_boxes != drawn_faces
                        or (new_eyes and face_boxes) or belly_boxes != drawn_bellies
                        or (ex_mask is not drawn_exempt and (regions or face_boxes))
                        or (card is not None and fresh and card.moving)  # where it's placed now, its speed now
                        or (fresh and regions and not visible and (spot_on  # it shows the whole monitor
                                                   or (not (card is not None and card.drew(frame))
                                                       and _changed_under(frame, drawn_frame, regions + face_boxes))))):
                    # the spotlight doesn't rest on faces that are hidden
                    parts = [f.rect for f in faces if not (face_boxes and f.label in spotlight.FACES)]
                    drawn_exempt = ex_mask
                    drawn = False
                    if card is not None:
                        scene = make_scene(frame, covers, left, od, outlines if body_on else None, spot, parts,
                                           face_boxes, eye_info, belly_boxes, text_boxes, hold.grid,
                                           lambda r: _speed(r, hold, face_hold), kind_at, geo["merge"])
                        drawn = card.show(scene, frame, pos_pyr.when if pos_pyr is not None else when, ex_mask, visible,
                                          o.get("fade_ms", 0) / 1000, **({"held": bool(unseen)} if strict else {}))
                        if strict and scene:
                            card.look_back(scene, scene_t, lambda i, at: _earlier(i, when - at, frame, od))  # noqa: B023
                        if switched and drawn:
                            self.patches_ready.emit([])  # off the Qt window
                        elif not drawn:
                            switched = self._switch_card(grabber, closing)
                    self._keep_drawn(scene if drawn else None, od)
                    if not drawn:
                        self.patches_ready.emit(make_patches(frame, covers, left, od,
                                                             outlines if body_on else None,
                                                             spot, parts, face_boxes, eye_info, belly_boxes, ex_mask,
                                                             text_boxes, hold.grid, kind_at, geo["merge"]))
                    drawn_faces, new_eyes, drawn_bellies = face_boxes, False, belly_boxes
                    drawn_frame = frame
                    new_outline = False
                if strict and film is None and self.card is not None:
                    if hold_back and (fine_res is not None or close_res is not None) and regions:
                        # found while the picture in hand is still being scanned: at least on the ones that wait
                        self.card.look_back(make_scene(frame, covers, left, od, None, spot, [], [], [], [], [], hold.grid,
                                                       lambda r: _speed(r, hold, face_hold), kind_at, geo["merge"]), scene_t,
                                            lambda i, at: _earlier(i, when - at, frame, od))  # noqa: B023
                    if not unseen:
                        self.card.release()
                while closing and t0 >= closing[0][0]:
                    closing.pop(0)[1].close()
                # Outline work is handed over after the drawing, so the censor goes up first.
                if body_on and regions and shaper.idle:
                    lay = [one for _, rs, bs in by_style(regions, boxes, od, kind_at, geo["merge"], text_boxes)
                           for one in shapes.layout(rs, bs, width, height)]
                    if kind == "exact":  # words stay rounded (shapes.build): no outline needed
                        lay = [(r, m) for r, m in lay if not any(b in text_boxes for b in m)]
                    # exact shape: an area without an outline yet is outlined at once (its boxes'
                    # outlines are remembered, so that's cheap); everything else when due
                    missing = any(not outlines.has(r, m if kind == "exact" else ()) for r, m in lay)
                    if ((kind == "exact" and missing)
                            or (t0 >= shape_due and (shape_dirty or missing or _shifted(regions, shaped_regions)
                                                     or _changed_under(frame, shaped_frame, regions, margin=0)))):
                        shaper.submit((frame, lay, kind, [outlines.pieces_in(r) if kind == "exact" else outlines(r, m)
                                                          for r, m in lay],
                                       {b: hold.kind(b) for _, m in lay for b in m} if kind == "exact" else None), None, gen)
                        shape_dirty, shaped_frame, shaped_regions = False, frame, regions
                        shaped_pyr = pyr_cache if pyr_frame is frame else None
                        shape_due = t0 + max(100, int(o.get("body_refresh_ms", 300))) / 1000
                last_regions, last_ocr, last_boxes = regions, ocr_rects, boxes
                if film is None:
                    self.shown = regions

                now = time.perf_counter()
                if now - last_report >= 5:
                    span = now - last_report
                    msg = (f"[{self.name}] {grabber.method}, {frames / span:.0f} checks/s, "
                           f"{detections / span:.1f} detections/s")
                    if film is not None:
                        main.runs, main.busy_s = main.runs + film.runs, main.busy_s + film.busy_s
                        film.runs, film.busy_s = 0, 0.0
                    if main and main.runs:
                        msg += f" @ {1000 * main.busy_s / main.runs:.0f} ms"
                        self.pace = detections / span, 1000 * main.busy_s / main.runs
                        main.runs, main.busy_s = 0, 0.0
                    if follows:
                        msg += f", following {follows / span:.0f}/s"
                    if wall_ignored:
                        msg += f", wallpaper ignored {wall_ignored / span:.0f}/s"
                        wall_ignored = 0
                    if shaper and shaper.runs:
                        msg += (f", outlines {shaper.runs / span:.1f}/s "
                                f"@ {1000 * shaper.busy_s / shaper.runs:.0f} ms")
                        shaper.runs, shaper.busy_s = 0, 0.0
                    if ocr:
                        msg += f", ocr {ocr.last_ms:.0f} ms" if ocr.last_ms else ", ocr starting"
                    msg += f", {len(regions)} censored"
                    if allowlisted:
                        msg += f", {allowlisted} allowlisted"
                    print(msg)
                    frames = detections = follows = 0
                    last_report = now

                # When to look next:
                #   a moving picture under a censor box -> twice per follow_fps frame (boxes
                #                                          keep up with video)
                #   dxgi / wgc, nothing changed         -> IDLE_POLL (a check costs ~0.1 ms)
                #   a scan is running                   -> as soon as it reports back
                #   otherwise                           -> max_fps (busy_fps for endless motion)
                # A new frame wakes the loop too (Grabber.wait), except while it's only waiting for a scan.
                on_frame = True
                if film is not None:  # (it takes the pictures, and wakes this when one's scanned)
                    if not film.ready:
                        wake.wait(max(0.0, 0.05 - (time.perf_counter() - t0)))
                    wake.clear()
                    continue
                if strict and not main.idle:
                    wait, on_frame = 0.1, False
                elif hold.active() and t0 - last_move < 0.5:
                    wait = 0.5 / max(1, c["capture"]["follow_fps"])
                elif main and not main.idle and not hold.active() and not fine_cands and not fine_early:
                    # Nothing on screen to follow and a scan in flight: wait for its result (it
                    # wakes the loop) instead of capturing frames it can't take yet; it's then
                    # drawn on the frame in hand straight away.
                    wait, on_frame = 0.1, False
                elif grabber.method in ("dxgi", "dxgi-hdr", "wgc"):
                    wait = IDLE_POLL
                elif main and not main.idle:
                    wait = 0.1  # mss: woken early by the result
                else:
                    wait = 1 / max(1, busy_fps) if busy else period
                wait = max(0.0, wait - (time.perf_counter() - t0))
                if hasattr(grabber, "wait"):  # (test stand-ins for the screen don't have it)
                    grabber.wait(wait, wake, on_frame)
                else:
                    wake.wait(wait)
                wake.clear()
        finally:
            stop_film()
            grabber.close()
            for scanner in (main, fine, closer, shaper, eye_scan):
                if scanner:
                    scanner.stop()
            if ocr:
                ocr.stop()
            self.patches_ready.emit([])
            if self._card_opening is not None:
                self._card_opening.join(5)
            for gone in [c_ for _, c_ in closing] + [self.card, self._card_new]:
                if gone is not None:
                    gone.close()
            self.card = self._card_new = None


class _Gap:
    """The censored part that's left bare for a moment (tease.Director, "uncover"), followed from picture to picture."""

    def __init__(self):
        self._number = self._rect = None

    def leave(self, number, boxes: list, text: list, kind_of) -> list:
        """The boxes to draw: all of them (this very list), or without that part. number: a new one means another part,
        None that there's none. text: boxes of blocked words, they always stay. kind_of(box): what was found there."""
        if number is None:
            self._number = None
            return boxes
        can = [b for b in boxes if b not in text]
        if number != self._number:
            self._number, self._rect = number, random.choice(can) if can else None
        if self._rect is None or not can:
            return boxes
        near = max(can, key=lambda b: _overlap(b, self._rect))
        if _overlap(near, self._rect) < 0.3:  # it's gone, or there's another picture: all covered until the next one
            self._rect = None
            return boxes
        self._rect, kind = near, kind_of(near)
        # (the same part may be held as more than one box)
        return [b for b in boxes if b in text or b is not near and not (
            kind_of(b) == kind and _shared_area(b, near) > 0.6 * b[2] * b[3])]


class _Exempt:
    """Where allowlisted apps / sites are visible on this monitor ([allowlist]): a grid of STEP px
    cells, from every window's place and stacking order (refreshed 5 times a second), shrunk by a
    cell so it never reaches past an exempt window. Nothing the censor draws covers it."""
    STEP = 4

    def __init__(self, monitor: dict):
        self.mon = monitor
        self.mask = None
        self.t = -1.0

    def update(self, allow: dict, t: float, width: int, height: int) -> np.ndarray | None:
        if t - self.t < 0.2:
            return self.mask
        self.t = t
        from .windows import exempt_rects
        if not (allow.get("apps") or allow.get("sites")):
            self.mask = None
            return None
        s = self.STEP
        rows, cols = -(-height // s), -(-width // s)
        grid = np.zeros((rows, cols), np.uint8)
        for (x, y, w, h), ok in reversed(exempt_rects(allow)):  # back to front: the top one wins
            x0, y0 = x - self.mon["left"], y - self.mon["top"]
            c0, r0 = max(0, -(-x0 // s)), max(0, -(-y0 // s))
            c1, r1 = min(cols, (x0 + w) // s), min(rows, (y0 + h) // s)
            if c1 > c0 and r1 > r0:
                grid[r0:r1, c0:c1] = 1 if ok else 0
        if grid.any():
            grid = cv2.erode(grid, np.ones((3, 3), np.uint8))  # never past an exempt window's edge
        mask = grid.astype(bool) if grid.any() else None
        if (mask is None) != (self.mask is None) or (mask is not None and not np.array_equal(mask, self.mask)):
            self.mask = mask
        return self.mask


class _Wallpaper:
    """Where an animated wallpaper (Wallpaper Engine) shows on this monitor, on _NewContent's grid:
    cells no window covers (one cell of margin around windows). Only while it's running (checked
    every 5 s); the window layout is refreshed 4 times a second."""

    def __init__(self, monitor: dict, step: int):
        self.mon, self.step = monitor, step
        self.running, self.next_check, self.mask_t = False, 0.0, -1.0
        self.mask = None  # bool grid, True = the wallpaper shows there

    def update(self, t: float, shape) -> np.ndarray | None:
        from .windows import covering_rects, wallpaper_running
        if t >= self.next_check:
            try:
                self.running = wallpaper_running()
            except Exception:
                self.running = False
            self.next_check = t + 5.0
        if not self.running:
            self.mask = None
            return None
        if self.mask is None or self.mask.shape != shape or t - self.mask_t >= 0.25:
            s, half = self.step, self.step // 2
            mask = np.ones(shape, bool)
            mw, mh = self.mon["width"], self.mon["height"]
            for x, y, w, h in covering_rects():
                x0, y0 = x - self.mon["left"], y - self.mon["top"]
                if x0 >= mw or y0 >= mh or x0 + w <= 0 or y0 + h <= 0:
                    continue  # on another monitor (its margin mustn't spill onto this one)
                # cells whose sample point is inside the window, plus one around it
                c0 = max(0, -(-(x0 - half) // s) - 1)
                c1 = min(shape[1], (x0 + w - 1 - half) // s + 2)
                r0 = max(0, -(-(y0 - half) // s) - 1)
                r1 = min(shape[0], (y0 + h - 1 - half) // s + 2)
                if c1 > c0 and r1 > r0:
                    mask[r0:r1, c0:c1] = False
            self.mask, self.mask_t = mask, t
        return self.mask


class _FineTiles:
    """The small-content scan's tiles, on _NewContent's grid."""

    def __init__(self, width: int, height: int, rows: int):
        self.rows = rows
        self.rects = list(_tile_grid(width, height, rows)) if rows > 0 else []
        self.cols = max(1, len(self.rects) // max(1, rows))
        self.size = width / self.cols, height / max(1, rows)
        s, half = _NewContent.STEP, _NewContent.STEP // 2
        self.cells = [(slice(max(0, -(-(y0 - half) // s)), -(-(y1 - half) // s)),
                       slice(max(0, -(-(x0 - half) // s)), -(-(x1 - half) // s))) for x0, y0, x1, y1 in self.rects]

    def touched(self, mask) -> list[int]:
        """Tiles enough of these grid cells lie in, the most changed first."""
        counts = [int(mask[c].sum()) for c in self.cells]
        return [t for t in sorted(range(len(counts)), key=lambda t: -counts[t]) if counts[t] >= _NewContent.MIN_CELLS]

    def under(self, rect) -> list[int]:
        """The tiles whose own share of the screen the box reaches into."""
        (w, h), (x, y, bw, bh) = self.size, rect
        return [r * self.cols + c for r in range(max(0, int(y / h)), min(self.rows, int((y + bh - 1) / h) + 1))
                for c in range(max(0, int(x / w)), min(self.cols, int((x + bw - 1) / w) + 1))]

    def home(self, rect) -> int:
        """The tile whose own share of the screen (without the overlap) holds the box's centre."""
        col = min(self.cols - 1, max(0, int((rect[0] + rect[2] / 2) / self.size[0])))
        row = min(self.rows - 1, max(0, int((rect[1] + rect[3] / 2) / self.size[1])))
        return row * self.cols + col


@dataclass
class _Fine:
    """What the small-content scan found so far: finds of the tiles in `done`, zoom-checked, and
    the sure ones of tiles still under way."""
    judged: list
    early: list
    done: set
    final: bool = False


def _overlap(a, b) -> float:
    ix = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    union = a[2] * a[3] + b[2] * b[3] - ix * iy
    return ix * iy / union if union else 0.0


class _NewContent:
    """Tells new content apart from a monitor's usual motion, so a busy monitor (a video, an
    animated wallpaper) still scans something new - a window opening, a photo appearing - straight
    away instead of waiting for its busy_fps turn. A coarse grid (every 24 px) remembers which
    cells keep changing (~1 s memory); new content is many cells that had been quiet changing a
    lot at once. Measured on an animated wallpaper: its changes reached at most 2 such cells; a
    photo appearing changed ~260. Costs ~0.05 ms per changed frame."""
    STEP, BIG, QUIET, MIN_CELLS = 24, 60, 0.05, 8
    CUT = 0.35  # this share of the screen changing a lot at once is a new scene, however busy it was
    LEAST = 6  # strict mode: a lot is never less than this

    def __init__(self):
        self.prev = None
        self.act = None
        self.last_t = 0.0
        self.new_mask = None  # the cells with new content on the last frame checked
        self.cut = True       # whether that was a new scene
        # Strict mode: "a lot" is less on a picture with little contrast (a dark film), and one change
        # isn't yet motion, however long nothing had changed (paging through pictures).
        self.strict = False

    def check(self, frame: np.ndarray, t: float, wallpaper: np.ndarray | None = None) -> tuple[bool, bool]:
        """(new content, the change was only an animated wallpaper's). wallpaper: where it shows
        (_Wallpaper); a change counts as the wallpaper's if every cell that changed is on it and
        no more than a couple changed a lot (a window opening over it changes hundreds)."""
        s = self.STEP
        small = frame[s // 2::s, s // 2::s].astype(np.int16).sum(2)  # 3x grey
        new = only_wall = False
        if self.prev is not None and self.prev.shape == small.shape:
            d = np.abs(small - self.prev)
            much = min(self.BIG, max(self.LEAST, float(small.std()) / 3)) if self.strict else self.BIG
            big = d > 3 * much
            self.cut = big.mean() >= self.CUT
            self.new_mask = big if self.cut else big & (self.act < self.QUIET)
            new = int(self.new_mask.sum()) >= self.MIN_CELLS
            if wallpaper is not None and wallpaper.shape == d.shape:
                moved = d > 3 * 6
                only_wall = (bool(moved.any()) and not (moved & ~wallpaper).any()
                             and int(big.sum()) <= 2)
            decay = float(np.exp(-(t - self.last_t)))
            self.act *= decay
            share = min(1 - decay, 0.033) if self.strict else 1 - decay
            self.act += (d > 3 * min(24, much)) * share
        else:
            self.act = np.zeros(small.shape, np.float32)
            self.new_mask, new, self.cut = np.ones(small.shape, bool), True, True
        self.prev, self.last_t = small, t
        return new, only_wall


# Censor boxes glide inward over ~this long instead of hopping (RegionHold smooth_s); outward at once
SMOOTH_S = 0.12
# while the censor shows in screenshots / recordings (capture_visible): extra margin on what is found
CAPTURE_MARGIN = 0.15
FINE_AHEAD_S = 0.2   # looking ahead: every place is scanned for small content this often, on a busy screen too
FINE_TURN_S = 0.15   # looking ahead: how long a small-content scan may go on when other places change
REFUSED_S = 0.5      # strict mode: how long what the zoom check turned down isn't covered as a doubt again
STRICT_WAIT_S = 1.0  # strict mode: a scan that takes longer than this no longer holds the screen up
CARD_RETRY_S = 60.0  # after drawing on the graphics card failed: how long until it's tried again
LEAD_S = 3 / 60  # capture-to-screen delay to draw ahead of (frame pacing + overlay paint); measured best


def _speed(rect, hold: RegionHold, face_hold: RegionHold) -> tuple[float, float]:
    """How fast (px/s) what's censored at rect is moving."""
    v = hold.ahead(rect, 1.0)
    return v if any(v) else face_hold.ahead(rect, 1.0)


def _earlier(item, ago: float, frame: np.ndarray, o: dict) -> list:
    """A censor for what `item` covers now, where it was `ago` seconds before (strict mode's pictures
    that still wait): a curved shape a little larger, as that's worked out from its speed."""
    x, y, w, h = item.rect
    r = pad_and_clip((int(x - item.speed[0] * ago), int(y - item.speed[1] * ago), w, h), 0, frame.shape[1],
                     frame.shape[0], 0.05)
    o = item.look if item.look.get("part") else o
    return make_scene(frame, [r], [r], dict(o, shape="rounded", face_censor="off", caption="off", say="")) if r else []


def _within(rect, boxes: list) -> bool:
    """Whether one of the boxes covers this one, but for 1% of its size."""
    x, y, w, h = rect
    a, b = max(1, w // 100), max(1, h // 100)
    return any(p <= x + a and q <= y + b and p + s >= x + w - a and q + t >= y + h - b for p, q, s, t in boxes)


def _shared_area(a, b) -> int:
    return (max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
            * max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])))


def _same_picture(a: np.ndarray, b: np.ndarray) -> bool:
    return a.shape == b.shape and np.array_equal(a[::24], b[::24]) and np.array_equal(a, b)


def _changed_under(frame, drawn, regions, margin: float = 0.25) -> bool:
    """Whether the picture changed under (and just around, where curved shapes reach) any
    censored region since it was last drawn. Something changing elsewhere on the monitor - an
    animated wallpaper, a video next to a still picture - then doesn't cause redraws."""
    if drawn is None or drawn is frame or drawn.shape != frame.shape:
        return drawn is not frame
    height, width = frame.shape[:2]
    for x, y, w, h in regions:
        mx, my = int(margin * w) + 4, int(margin * h) + 4
        x0, y0, x1, y1 = max(0, x - mx), max(0, y - my), min(width, x + w + mx), min(height, y + h + my)
        if not np.array_equal(frame[y0:y1, x0:x1], drawn[y0:y1, x0:x1]):
            return True
    return False


def _shifted(now: list, before: list) -> bool:
    """Whether the censored areas moved or changed size by more than a few percent (a new scan's
    boxes differ by a pixel or two even on a still picture)."""
    if len(now) != len(before):
        return True
    for a, b in zip(sorted(now), sorted(before)):
        tol = max(4, 0.04 * max(a[2], a[3]))
        if any(abs(p - q) > tol for p, q in zip(a, b)):
            return True
    return False


def _centre_in(rect, area) -> bool:
    cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    return area[0] <= cx <= area[0] + area[2] and area[1] <= cy <= area[1] + area[3]


def _group_motion(boxes: list, prev: Pyramid, cur: Pyramid, ring: bool = False):
    """motion_of(rect) for following: boxes that touch (one body) are followed together, with
    one motion measured over their whole group, so following costs the same for one box or ten.
    A zoom moves each box away from / towards the group's centre as well as resizing it."""
    until = time.perf_counter() + SEARCH_S

    def measure(rect):
        m = motion(prev, cur, rect, ring)
        if m is None and not ring and time.perf_counter() < until:
            m = find(prev, cur, rect)  # it jumped, perhaps
        return m
    groups = {g: measure(g) for g in merge_touching(boxes)}

    def motion_of(rect):
        for g, m in groups.items():
            if _centre_in(rect, g):
                if m is None:
                    return None
                dx, dy, zoom = m
                gcx, gcy = g[0] + g[2] / 2, g[1] + g[3] / 2
                rcx, rcy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
                return dx + (zoom - 1) * (rcx - gcx), dy + (zoom - 1) * (rcy - gcy), zoom
        return measure(rect)  # not part of any held group (e.g. a new small hit)
    return motion_of


def _pair_motion(dets: list, prev, cur):
    """motion_of(rect) to move scan results from the frame they were made on to another one,
    measured once per group of touching detections (None when it's the same frame)."""
    if not dets or prev is None or cur is None or prev is cur:
        return None
    return _group_motion([d.rect for d in dets], prev, cur)


def _moved_rect(rect, motion_of, width: int, height: int):
    m = motion_of(rect)
    return (move(rect, *m, width, height) or rect) if m else rect


def _moved(dets: list, motion_of, width: int, height: int, gone=None) -> list:
    """Detections moved along with the picture (motion_of: rect -> (dx, dy, zoom) or None), less
    those where gone(rect) says there's another picture now."""
    if not dets or motion_of is None:
        return dets
    out = []
    for d in dets:
        m = motion_of(d.rect)
        if m is None and gone is not None and gone(d.rect):
            continue
        out.append(replace(d, rect=move(d.rect, *m, width, height) or d.rect) if m else d)
    return out


class _Early(list):
    """A scan's sure finds, handed over before its zoom check finishes (the full result follows)."""


class _Found(list):
    """Strict mode: what a scan is sure of, and what it isn't (doubts)."""
    doubts: list = []


CONFIRM_BELOW = 0.6  # finds scoring less than this need a second sighting (= zoom.STRONG)


def _confirm(hits: list, seen_before: list, shown: list) -> tuple[list, list]:
    """(hits to censor now, weak hits waiting for a second scan). A weak hit counts at once if
    the last scan also had it, or a censor is already over it (so a censor never blinks off)."""
    now, wait = [], []
    for d in hits:
        if d.score >= CONFIRM_BELOW or _near_any(d.rect, seen_before) or _near_any(d.rect, shown):
            now.append(d)
        else:
            wait.append(d)
    return now, wait


def _near_any(rect, others, grow: float = 0.5) -> bool:
    """rect's centre lies in one of the others, grown by `grow` of its size on each side (the
    picture may have moved a little between two scans)."""
    cx, cy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
    for x, y, w, h in others:
        gx, gy = w * grow, h * grow
        if x - gx <= cx <= x + w + gx and y - gy <= cy <= y + h + gy:
            return True
    return False


class _Scanner(threading.Thread):
    """Runs one kind of scan on the frames it's handed, one at a time, off the capture loop.
    take() returns (detections, pyramid of the frame they were made on) once, then None."""

    def __init__(self, name: str, scan, wake: threading.Event):
        super().__init__(daemon=True, name=name)
        self._scan, self._wake = scan, wake
        self._cond = threading.Condition()
        self._job = None
        self._result = None
        self._busy = False
        self._stopping = False
        self._current = None  # (gen, pyramid) of the frame being scanned, for post()
        self.runs, self.busy_s = 0, 0.0
        self.hurry = False  # set by the loop: something else is waiting, leave out what can wait

    @property
    def idle(self) -> bool:
        return not self._busy

    def submit(self, frame, pyr, gen: int) -> None:
        with self._cond:
            self._job, self._busy = (frame, pyr, gen), True
            self._cond.notify()

    def post(self, dets) -> None:
        """From inside the scan: hand over a first result now (the full one still follows)."""
        with self._cond:
            if self._current is not None:
                gen, pyr = self._current
                self._result = (gen, dets, pyr)
        self._wake.set()

    def ready(self, gen: int) -> bool:
        """Whether a result for this generation is waiting to be taken."""
        res = self._result
        return res is not None and res[0] == gen

    def take(self, gen: int):
        with self._cond:
            res, self._result = self._result, None
        if res is None or res[0] != gen:
            return None
        return res[1], res[2]

    def run(self) -> None:
        while True:
            with self._cond:
                while self._job is None and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                (frame, pyr, gen), self._job = self._job, None
                self._current = (gen, pyr)
            t = time.perf_counter()
            try:
                dets = self._scan(frame)
            except Exception as e:  # never leave the loop waiting on a dead scan
                print(f"[{self.name}] error: {str(e)[:160]}")
                dets = []
            with self._cond:
                self.runs += 1
                self.busy_s += time.perf_counter() - t
                self._result = (gen, dets, pyr)
                self._busy = self._job is not None
            self._wake.set()

    def stop(self) -> None:
        with self._cond:
            self._stopping = True
            self._cond.notify()
