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

import os
import threading
import time
from dataclasses import replace

import cv2
import numpy as np
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from . import effects, eyes, segment, shapes, spotlight
from .capture import Grabber
from .config import BELLIES, active_labels, box_geometry, resolve_path, threshold_for
from .decide import RELATED, select
from .detector import NsfwDetector, tile_count
from .regions import RegionHold, merge_touching, pad_and_clip
from .tracking import Pyramid, motion, move
from .windows import AppLookup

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


def body_shape(o: dict) -> bool:
    """Whether the "body" shape trims anything: from "snug" down there's no padding left to trim,
    so it's the rounded shape (it never cuts into a detection)."""
    return o.get("shape") == "body" and o.get("box_size", "normal") in ("normal", "smaller")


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
    """(rect, QImage) of a black bar through the eyes at the head's tilt (info: where eyes.py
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
    return (x0, y0, x1 - x0, y1 - y0), to_qimage(np.zeros((y1 - y0, x1 - x0, 3), np.uint8), mask)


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
            near = min(eye_info, default=None,
                       key=lambda e: (e[0][0] + e[0][2] / 2 - x - w / 2) ** 2 + (e[0][1] + e[0][3] / 2 - y - h / 2) ** 2)
            if near is not None and abs(near[0][0] + near[0][2] / 2 - x - w / 2) < w / 2 \
                    and abs(near[0][1] + near[0][3] / 2 - y - h / 2) < h / 2:
                got = _eye_bar((x, y, w, h), near, width, height)
                if got:
                    out.append(got)
                continue
            # no eyes found (yet): the eyes sit about a third of the way down a (padded) face box
            bx0, bx1 = max(0, x - w // 10), min(width, x + w + w // 10)
            by0, by1 = y + int(h * 0.22), min(height, y + int(h * 0.46))
            if bx1 > bx0 and by1 > by0:
                out.append(((bx0, by0, bx1 - bx0, by1 - by0),
                            to_qimage(np.zeros((by1 - by0, bx1 - bx0, 3), np.uint8))))
            continue
        if style == "emoji":
            img, mask = _smiley(w, h)
        else:
            look = o if style == "same" else dict(o, style=style)
            if look.get("style") == "spotlight":
                look = dict(o, style="blur", intensity="max")
            img, mask = effects.apply(frame, (x, y, w, h), look), _oval(w, h)
        out.append(((x, y, w, h), to_qimage(img, mask)))
    return out


def make_patches(frame: np.ndarray, regions: list, boxes: list, o: dict, outlines=None,
                 spot: spotlight.Spotlight | None = None, faces: list = (),
                 face_boxes: list = (), eye_info: list = (), clear: list = (),
                 exempt: np.ndarray | None = None) -> list:
    """With face_boxes (faces to hide while something's censored): their patches on top.
    clear: areas kept visible (the belly, [nsfw] show_belly), cut out of the shapes.
    exempt: where allowlisted apps / sites show (_Exempt): nothing is ever drawn there."""
    out = (_patches(frame, regions, boxes, o, outlines, spot, faces, clear)
           + face_patches(frame, face_boxes, o, eye_info))
    return _cut_exempt(out, exempt) if exempt is not None else out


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
             spot: spotlight.Spotlight | None = None, faces: list = (), clear: list = ()) -> list:
    """[(rect, QImage), ...] for the overlay: boxes, or curved shapes that contain them.
    outlines: the outline model's latest results for the "body" shape (shapes.Outlines); areas
    without one follow skin colour. spot / faces: the spotlight tease (one patch covering the
    whole monitor) and the boxes of uncensored body parts (faces...) it may go to."""
    height, width = frame.shape[:2]
    box = o.get("shape", "rounded") == "box"
    if o.get("style") == "spotlight" and spot is not None:
        if not regions:
            spot.reset()
            return []
        built = ([(r, m if m is not None else np.full((r[3], r[2]), 255, np.uint8))
                  for r, m in shapes.join_boxes(regions, clear)] if box else
                 shapes.build(regions, boxes, width, height, frame if body_shape(o) else None, outlines, clear))
        out = spot.render(frame, built, list(faces), o.get("intensity", "medium"), time.monotonic(),
                          min(0.5, max(0.0, float(o.get("spotlight_slip", 0.15)))),
                          o.get("spotlight_motion", "track"))
        if out is None:
            return []
        return [((0, 0, width, height),
                 QImage(out.data, width, height, width * 4, QImage.Format.Format_ARGB32_Premultiplied).copy())]
    if box:  # overlapping boxes as one patch (one pixel grid, no seam)
        return [(r, to_qimage(effects.apply(frame, r, o), m)) for r, m in shapes.join_boxes(regions, clear)]
    body = frame if body_shape(o) else None
    return [(rect, to_qimage(effects.apply(frame, rect, o), mask))
            for rect, mask in shapes.build(regions, boxes, width, height, body, outlines, clear)]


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
        # The overlay is visible to screen capture (a screenshot or recording is being taken,
        # shield.py), so this monitor's own captures show the censor: what's censored stays as it
        # is (no following, nothing expires, no redraws from the picture under it); new things
        # elsewhere are still found and censored.
        self.capture_visible = False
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

    def _outline(self, job) -> list:
        """Run the body shape's outline model on a frame's censored areas (in the _Scanner
        thread). (kind, [(rect, prob), ...]); no outlines (skin colour) if there's no model or it
        fails."""
        frame, items, kind = job
        n = self.cfg["nsfw"]
        seg = None if kind in self._outline_failed else segment.make(kind, n["use_gpu"], n["gpu_device"])
        if seg is None:
            return kind, []
        try:
            return kind, [(rect, seg.outline(frame, rect, members)) for rect, members in items]
        except Exception as e:
            print(f"[{self.name}] {kind} outline model error ({str(e).splitlines()[0][:120]}); "
                  "using skin colour for the body shape")
            self._outline_failed.add(kind)
            return kind, []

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

    def _make_grabber(self) -> Grabber:
        g = Grabber(self.monitor, self.index, self.cfg["capture"]["method"])
        print(f"[{self.name}] capture: {g.method}" + (f" ({g.note})" if g.note else ""))
        return g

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
        n, o = c["nsfw"], c["overlay"]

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
            main = _Scanner(f"{self.name} scan", lambda f: self._detect("main", f, main_scales), wake)
            main.start()
            if fine_rows > 0:
                fine = _Scanner(f"{self.name} small", lambda f: self._detect("fine", f, [fine_rows]),
                                wake)
                fine.start()

        gen = 0                  # bumped when results still in flight must be thrown away
        fine_cands: list = []    # small-content hits, kept (and followed) until the next pass
        fine_due, fine_stale = 0.0, True
        pending = True           # the screen changed since the last frame sent to the main scan
        next_scan = 0.0
        last_hits: list = []     # boxes of the last decision, kept alive while the screen is still
        last_why: set = set()
        last_look: tuple = ()
        last_boxes: list = []
        last_anim = 0.0
        drawn_frame = None       # the frame the overlay's current patches were made from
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
        frames = detections = follows = 0
        last_report = time.perf_counter()

        def reset() -> None:
            nonlocal gen, fine_cands, fine_stale, pending, last_hits, pos_pyr, last_regions, shape_dirty
            nonlocal faces, eye_info
            eye_info = []
            hold.clear()
            face_hold.clear()
            belly_hold.clear()
            faces = []
            spot.reset()
            outlines.clear()
            shape_dirty = True
            self.shown = []
            gen += 1
            fine_cands, fine_stale, pending, last_hits, pos_pyr = [], True, True, [], None
            if last_regions:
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
                    fills = allow.fills_monitor(self.monitor)
                    if fills != app_fills_screen:
                        app_fills_screen = fills
                        print(f"[{self.name}] allowlisted app/site fills this monitor: detection paused"
                              if fills else f"[{self.name}] detection resumed")
                    if fills:
                        reset()
                        time.sleep(period)
                        continue

                try:
                    frame = grabber.grab()
                except Exception as e:  # e.g. monitor asleep or resolution changed
                    print(f"[{self.name}] capture error: {e}; retrying")
                    grabber.close()
                    time.sleep(1)
                    grabber = self._make_grabber()
                    reset()
                    continue
                changed = grabber.changed
                height, width = frame.shape[:2]
                frames += 1
                if changed:
                    s_ = _NewContent.STEP
                    wmask = (wall.update(t0, (len(range(s_ // 2, height, s_)), len(range(s_ // 2, width, s_))))
                             if c["capture"].get("ignore_wallpaper", True) else None)
                    new_content, only_wall = news.check(frame, t0, wmask)
                    if only_wall:
                        changed = False  # just the wallpaper moving
                        wall_ignored += 1
                    elif new_content:
                        scan_now = True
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
                fresh = dirty and t0 - last_fresh >= 0.9 / max(1, c["capture"]["follow_fps"])
                if fresh:
                    dirty, last_fresh = False, t0
                following = hold.active() or bool(fine_cands)
                main_res = main.take(gen) if main else None
                fine_res = fine.take(gen) if fine else None
                send_main = bool(main) and pending and main.idle and (t0 >= next_scan or scan_now)
                send_fine = bool(fine) and fine_stale and fine.idle and t0 >= fine_due

                # This frame as a grey pyramid (made once per frame): needed to follow boxes, to
                # move scan results to the frame the held boxes are placed on, and (sent along
                # with a frame to a scan) for that scan's results.
                pyr = None
                if (fresh and following) or main_res or fine_res or send_main or send_fine:
                    if frame is not pyr_frame:
                        pyr_frame, pyr_cache = frame, Pyramid(frame)
                    pyr = pyr_cache

                # 1. Follow everything held with the picture: from the frame its positions refer
                # to (pos_pyr) to this one.
                visible = self.capture_visible
                if visible != was_visible:
                    pos_pyr, was_visible = None, visible  # follow afresh from the next frame
                if fresh and following:
                    if pos_pyr is not None and pos_pyr is not pyr:
                        # while the censor shows in captures, its inside can't be seen: follow the
                        # picture around it instead
                        motion_of = _group_motion(hold.boxes(), pos_pyr, pyr, ring=visible)
                        hold.move(motion_of, t0 - pos_t, width, height)
                        fine_cands = _moved(fine_cands, motion_of, width, height)
                        faces = _moved(faces, motion_of, width, height)
                        face_hold.move(motion_of, t0 - pos_t, width, height)
                        belly_hold.move(motion_of, t0 - pos_t, width, height)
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
                if fine_res is not None:
                    dets, f_pyr = fine_res
                    keep = [d for d in dets
                            if d.label in labels and d.score >= threshold_for(n, d.rows, d.label)]
                    fine_cands = _moved(keep, _pair_motion(keep, f_pyr, target), width, height)
                    pending = True  # decide again with them (on a still screen: scan it once more)
                if main_res is not None:
                    dets, f_pyr = main_res
                    detections += 1
                    useful = labels | RELATED | set(BELLIES)  # other labels can't change the decision
                    main_now = [d for d in dets if d.label in useful]
                    main_now = _moved(main_now, _pair_motion(main_now, f_pyr, target), width, height)
                    hits = select(main_now + fine_cands, labels, n, width, height, scans_run)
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
                    rects = [d.rect for d in hits]
                    if allow and rects:
                        # Drop boxes that sit entirely on an allowlisted app's visible window.
                        kept = [r for r in rects
                                if not allow.rect_allowed(r, self.monitor["left"], self.monitor["top"])]
                        allowlisted = len(rects) - len(kept)
                        rects = kept
                    else:
                        allowlisted = 0
                    if self.capture_visible and rects:
                        # can't follow motion while the censor shows in captures (its own patches
                        # hide what's under them, and a part sticking out is found cut short), so
                        # what's found now gets a wider margin
                        rects = [r for r in (pad_and_clip(r, 0, width, height, CAPTURE_MARGIN) for r in rects) if r]
                    hold.update(rects, t0, width, height)
                    last_hits = rects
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

                # 3. Hand this frame to the scans that are free.
                if send_main:
                    main.submit(frame, pyr, gen)
                    pending = scan_now = False
                    next_scan = t0 + (1 / max(1, busy_fps) if busy else period)
                if send_fine:
                    fine.submit(frame, pyr, gen)
                    fine_due, fine_stale = t0 + fine_every * (2 if busy else 1), False
                if pos_pyr is None and target is not None and (hold.active() or fine_cands):
                    pos_pyr, pos_t = target, t0  # just started holding: placed on that frame

                # Strictness / style / intensity / colour can change from the tray while running.
                look = (n["strictness"], o["style"], o["intensity"], o["color"], o["shape"], o["box_size"],
                        o["padding"], o["pad_ratio"], o["merge"],
                        o["pulse_period_s"], o["pulse_peak"], o["pulse_floor"], o["pulse_level"],
                        o.get("face_censor", "off"))
                look_changed = look != last_look
                if look_changed:
                    geo = box_geometry(o)
                    hold.padding, hold.pad_ratio, hold.shrink = geo["padding"], geo["pad_ratio"], geo["shrink"]
                    hold.merge, hold.hold = geo["merge"], o["hold_ms"] / 1000
                    face_hold.hold = belly_hold.hold = o["hold_ms"] / 1000
                    if o.get("face_censor", "off") == "off":
                        face_hold.clear()
                    last_look = look

                # 4. Draw. Moving boxes are stretched to where their picture will be when this
                # reaches the screen.
                regions, boxes = hold.view(LEAD_S, width, height)
                # faces are hidden only while something NSFW is censored on this monitor
                face_boxes = face_hold.view(LEAD_S, width, height)[1] if regions else []
                belly_boxes = (belly_hold.view(LEAD_S, width, height)[1]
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
                if ocr_rects:
                    padded = [r for r in (pad_and_clip(r, geo["padding"], width, height, geo["pad_ratio"],
                                                       geo["shrink"])
                                          for r in ocr_rects) if r]
                    boxes = boxes + padded
                    regions = merge_touching(regions + padded) if geo["merge"] else regions + padded
                if bool(regions) != bool(last_regions):
                    print(f"[{self.name}] censoring {len(regions)} region(s)" if regions
                          else f"[{self.name}] clear")

                # Body shape: newest outlines in, and the outline model handed this frame when
                # it's free, due, and the picture changed (or an area has no outline yet).
                body_on = body_shape(o) and o.get("body_model", "skin") != "skin"
                if body_on and shaper is None:
                    shaper = _Scanner(f"{self.name} outline", self._outline, wake)
                    shaper.start()
                shaped = shaper.take(gen) if shaper else None
                if shaped is not None and shaped[0][0] == o.get("body_model"):
                    outlines.items, new_outline = shaped[0][1], True
                if outlines.items and (not body_on or outlines.kind != o.get("body_model")):
                    outlines.clear()  # body shape off, or another outline model picked
                    shape_dirty = new_outline = True
                outlines.kind = o.get("body_model")
                if body_on and regions and shaper.idle and t0 >= shape_due:
                    lay = shapes.layout(regions, boxes, width, height)
                    if (shape_dirty or _shifted(regions, shaped_regions)
                            or any(not outlines.has(r) for r, _ in lay)
                            or _changed_under(frame, shaped_frame, regions, margin=0)):
                        shaper.submit((frame, lay, o["body_model"]), None, gen)
                        shape_dirty, shaped_frame, shaped_regions = False, frame, regions
                        shape_due = t0 + max(100, int(o.get("body_refresh_ms", 300))) / 1000
                # Redraw only if the picture under the boxes or the boxes themselves changed -
                # or an animated style (pulse) is showing and its next frame is due.
                # (a pulse held at a fixed pulse_level doesn't change, so it needn't be redrawn)
                ex_mask = exempt.update(c["allowlist"], t0, width, height)
                rate = effects.ANIMATED.get(o["style"])
                spot_on = o["style"] == "spotlight"
                animate = (bool(regions) and bool(rate) and (spot_on or o["pulse_level"] is None)
                           and t0 - last_anim >= 1 / rate and not visible)
                if animate:
                    last_anim = t0
                if (look_changed or animate or regions != last_regions or boxes != last_boxes
                        or ocr_rects != last_ocr or (new_outline and regions) or face_boxes != drawn_faces
                        or (new_eyes and face_boxes) or belly_boxes != drawn_bellies
                        or (ex_mask is not drawn_exempt and (regions or face_boxes))
                        or (fresh and regions and not visible and (spot_on  # it shows the whole monitor
                                                   or _changed_under(frame, drawn_frame, regions + face_boxes)))):
                    # the spotlight doesn't rest on faces that are hidden
                    parts = [f.rect for f in faces if not (face_boxes and f.label in spotlight.FACES)]
                    drawn_exempt = ex_mask
                    self.patches_ready.emit(make_patches(frame, regions, boxes, o,
                                                         outlines if body_on else None,
                                                         spot, parts, face_boxes, eye_info, belly_boxes, ex_mask))
                    drawn_faces, new_eyes, drawn_bellies = face_boxes, False, belly_boxes
                    drawn_frame = frame
                    new_outline = False
                last_regions, last_ocr, last_boxes = regions, ocr_rects, boxes
                self.shown = regions

                now = time.perf_counter()
                if now - last_report >= 5:
                    span = now - last_report
                    msg = (f"[{self.name}] {grabber.method}, {frames / span:.0f} checks/s, "
                           f"{detections / span:.1f} detections/s")
                    if main and main.runs:
                        msg += f" @ {1000 * main.busy_s / main.runs:.0f} ms"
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
                if hold.active() and t0 - last_move < 0.5:
                    wait = 0.5 / max(1, c["capture"]["follow_fps"])
                elif grabber.method in ("dxgi", "dxgi-hdr", "wgc"):
                    wait = IDLE_POLL
                elif main and not main.idle:
                    wait = 0.1  # mss: woken early by the result
                else:
                    wait = 1 / max(1, busy_fps) if busy else period
                wake.wait(max(0.0, wait - (time.perf_counter() - t0)))
                wake.clear()
        finally:
            grabber.close()
            for scanner in (main, fine, shaper, eye_scan):
                if scanner:
                    scanner.stop()
            if ocr:
                ocr.stop()
            self.patches_ready.emit([])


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


class _NewContent:
    """Tells new content apart from a monitor's usual motion, so a busy monitor (a video, an
    animated wallpaper) still scans something new - a window opening, a photo appearing - straight
    away instead of waiting for its busy_fps turn. A coarse grid (every 24 px) remembers which
    cells keep changing (~1 s memory); new content is many cells that had been quiet changing a
    lot at once. Measured on an animated wallpaper: its changes reached at most 2 such cells; a
    photo appearing changed ~260. Costs ~0.05 ms per changed frame."""
    STEP, BIG, QUIET, MIN_CELLS = 24, 60, 0.05, 8

    def __init__(self):
        self.prev = None
        self.act = None
        self.last_t = 0.0

    def check(self, frame: np.ndarray, t: float, wallpaper: np.ndarray | None = None) -> tuple[bool, bool]:
        """(new content, the change was only an animated wallpaper's). wallpaper: where it shows
        (_Wallpaper); a change counts as the wallpaper's if every cell that changed is on it and
        no more than a couple changed a lot (a window opening over it changes hundreds)."""
        s = self.STEP
        small = frame[s // 2::s, s // 2::s].astype(np.int16).sum(2)  # 3x grey
        new = only_wall = False
        if self.prev is not None and self.prev.shape == small.shape:
            d = np.abs(small - self.prev)
            big = d > 3 * self.BIG
            new = int((big & (self.act < self.QUIET)).sum()) >= self.MIN_CELLS
            if wallpaper is not None and wallpaper.shape == d.shape:
                moved = d > 3 * 6
                only_wall = (bool(moved.any()) and not (moved & ~wallpaper).any()
                             and int(big.sum()) <= 2)
            decay = float(np.exp(-(t - self.last_t)))
            self.act *= decay
            self.act += (d > 3 * 24) * (1 - decay)
        else:
            self.act = np.zeros(small.shape, np.float32)
        self.prev, self.last_t = small, t
        return new, only_wall


# Censor boxes glide inward over ~this long instead of hopping (RegionHold smooth_s); outward at once
SMOOTH_S = 0.12
# while the censor shows in screenshots / recordings (capture_visible): extra margin on what is found
CAPTURE_MARGIN = 0.15
LEAD_S = 3 / 60  # capture-to-screen delay to draw ahead of (frame pacing + overlay paint); measured best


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
    groups = {g: motion(prev, cur, g, ring) for g in merge_touching(boxes)}

    def motion_of(rect):
        for g, m in groups.items():
            if _centre_in(rect, g):
                if m is None:
                    return None
                dx, dy, zoom = m
                gcx, gcy = g[0] + g[2] / 2, g[1] + g[3] / 2
                rcx, rcy = rect[0] + rect[2] / 2, rect[1] + rect[3] / 2
                return dx + (zoom - 1) * (rcx - gcx), dy + (zoom - 1) * (rcy - gcy), zoom
        return motion(prev, cur, rect, ring)  # not part of any held group (e.g. a new small hit)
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


def _moved(dets: list, motion_of, width: int, height: int) -> list:
    """Detections moved along with the picture (motion_of: rect -> (dx, dy, zoom) or None)."""
    if not dets or motion_of is None:
        return dets
    out = []
    for d in dets:
        m = motion_of(d.rect)
        out.append(replace(d, rect=move(d.rect, *m, width, height) or d.rect) if m else d)
    return out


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
        self.runs, self.busy_s = 0, 0.0

    @property
    def idle(self) -> bool:
        return not self._busy

    def submit(self, frame, pyr, gen: int) -> None:
        with self._cond:
            self._job, self._busy = (frame, pyr, gen), True
            self._cond.notify()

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
