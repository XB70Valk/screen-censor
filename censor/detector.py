"""NSFW detector: YOLO-style ONNX models (NudeNet's, HotScreen's...), run through ONNX Runtime
on the CPU or a GPU (DirectML).

For NudeNet's models we use its model files, label list and image preprocessing unchanged, but
run the session ourselves (NudeNet ignores its `providers` argument) and replace its
post-processing, which loops over every candidate box in Python (8,400 per image for 640m), with
a numpy version that gives identical results much faster (checked by tools/verify_detector.py).
Other Ultralytics-exported detectors (HotScreen) work too: their label names are read from the
file, their fixed input size and batch are respected, and they get Ultralytics' preprocessing.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass

import cv2
import numpy as np
import onnxruntime as ort
import nudenet.nudenet as nn_mod

LABELS: list[str] = list(getattr(nn_mod, "__labels"))  # same order as the model's outputs
ALL_LABELS = LABELS + ["EYE"]  # every label any supported model reports (EYE: HotScreen)
_MIN_CANDIDATE_SCORE = 0.2  # NudeNet's own cut-off before NMS
_NMS_SCORE, _NMS_IOU = 0.25, 0.45  # NudeNet's own NMS settings

class GpuQueue:
    """One monitor thread at a time per graphics card (several threads submitting DirectML work
    to the same card at once, especially while a game is using it, can fail with 80004005).

    Unlike a plain Lock it is fair and prioritised: on release the card is handed straight to
    the next waiter, urgent work (a monitor's main scan) before background work (chunks of the
    small-content scan). A plain Lock lets a thread that releases and re-acquires in a loop keep
    the card, so a monitor whose screen just changed could wait behind a whole long scan."""

    def __init__(self):
        self._guard = threading.Lock()
        self._busy = False
        self._urgent: list[threading.Event] = []
        self._background: list[threading.Event] = []

    def acquire(self, urgent: bool) -> None:
        with self._guard:
            if not self._busy:
                self._busy = True
                return
            turn = threading.Event()
            (self._urgent if urgent else self._background).append(turn)
        turn.wait()  # the releasing thread hands the card over by setting this

    def release(self) -> None:
        with self._guard:
            queue = self._urgent or self._background
            if queue:
                queue.pop(0).set()  # stays busy: ownership passes directly
            else:
                self._busy = False


_gpu_queues: dict[int, GpuQueue] = {}
_gpu_queues_guard = threading.Lock()


def _gpu_lock(index: int) -> GpuQueue:
    with _gpu_queues_guard:
        return _gpu_queues.setdefault(index, GpuQueue())


@dataclass
class Detection:
    label: str
    score: float
    rect: tuple[int, int, int, int]  # x, y, w, h in image pixels
    rows: int = 0  # which scan found it: 0 = whole screen, N = N rows of tiles (smaller = zoomed in)


def _round32(v: float) -> int:
    return max(32, int(round(v / 32)) * 32)


def wide_shape(width: int, height: int, resolution: int) -> tuple[int, int]:
    """Input size (w, h) for a whole-screen pass shaped like the screen, with about as many
    pixels as resolution x resolution (multiples of 32, as YOLO models need). 16:9 at 320:
    416x256, so the screen shows 1.7x more pixels than squeezed into a padded 320x320."""
    aspect = width / max(1, height)
    return _round32(resolution * aspect ** 0.5), _round32(resolution / aspect ** 0.5)


class NsfwDetector:
    def __init__(self, model_path: str = "", resolution: int = 320, use_gpu: bool = False,
                 threads: int = 4, gpu_device="auto", fixed_batch: int | None = None,
                 wide: bool = False):
        """fixed_batch: on GPU, the exact number of tile images per run, if known in advance.
        Fixed sizes let DirectML pre-plan the work (about 2x faster).
        wide: run the whole-screen pass (rows = 0) shaped like the screen instead of a padded
        square, for models whose input size can change (NudeNet; fixed-size models ignore it)."""
        path = model_path or os.path.join(os.path.dirname(nn_mod.__file__), "320n.onnx")
        if not os.path.exists(path):
            raise SystemExit(f"NSFW model not found: {path}\nSee docs/detection.md > Detection models.")
        self.model_path = path
        self.threads = threads
        self._providers: list = ["CPUExecutionProvider"]
        self.device = "CPU"
        self._lock: GpuQueue | None = None
        if use_gpu:
            if "DmlExecutionProvider" in ort.get_available_providers():
                from .gpu import pick_adapter
                index, name = pick_adapter(gpu_device)
                self._providers.insert(0, ("DmlExecutionProvider", {"device_id": index}))
                self.device = f"GPU {index}: {name}"
                self._lock = _gpu_lock(index)
            else:
                print("[detector] use_gpu = true, but this onnxruntime has no DirectML. "
                      "Using CPU. See docs/install.md.")

        # What the model takes: fixed sizes are read from the file; NudeNet's are free.
        probe = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
        shape = probe.get_inputs()[0].shape  # [batch, 3, height, width]
        self.input_name = probe.get_inputs()[0].name
        self.fixed_size = isinstance(shape[2], int) and isinstance(shape[3], int)
        model_batch = shape[0] if isinstance(shape[0], int) else None
        self.labels = _model_labels(probe)
        # NudeNet's own models: BGR, padded bottom/right with black (its _read_image, unchanged).
        # Others (Ultralytics exports, e.g. HotScreen): RGB, centred letterbox in grey 114.
        self.nudenet_style = self.labels == LABELS
        del probe

        if self.fixed_size:
            self.resolution = int(shape[3])
            self.square = (int(shape[3]), int(shape[2]))
        else:
            self.resolution = resolution
            self.square = (resolution, resolution)
        if model_batch:  # e.g. HotScreen: one image per run
            fixed_batch = model_batch
        self.wide = bool(wide) and not self.fixed_size
        self._sessions: dict = {}
        self.on_gpu = self._lock is not None
        self.fixed_batch = fixed_batch if (self.on_gpu or model_batch) else None
        self.session = self._session(self.square, self.fixed_batch)
        self.providers = self.session.get_providers()
        if self.providers[0] == "CPUExecutionProvider":
            self.device, self._lock, self.on_gpu = "CPU", None, False
            if not model_batch:
                self.fixed_batch = None

    def _session(self, size: tuple[int, int], batch: int | None) -> ort.InferenceSession:
        """One session per input shape (made once): fixed shapes run fastest on DirectML."""
        key = (size, batch)
        if key not in self._sessions:
            options = ort.SessionOptions()
            # A few threads is as fast as "all cores" on hybrid CPUs and leaves room for OCR.
            options.intra_op_num_threads = max(0, int(self.threads))
            if self._lock is not None:
                options.enable_mem_pattern = False  # DirectML requirements
                options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            if not self.fixed_size:
                options.add_free_dimension_override_by_name("width", size[0])
                options.add_free_dimension_override_by_name("height", size[1])
                if batch:
                    options.add_free_dimension_override_by_name("batch", batch)
            self._sessions[key] = ort.InferenceSession(self.model_path, options,
                                                       providers=self._providers)
        return self._sessions[key]

    def _prepare(self, images: list[np.ndarray], size: tuple[int, int]) -> tuple[np.ndarray, list]:
        """The model input for these images, and per image how to map boxes back.
        NudeNet style: the same input as NudeNet's _read_image (checked by
        tools/verify_detector.py): pad bottom/right with black to the input's shape, shrink
        straight into one shared uint8 batch, convert to float once. NudeNet's two channel
        swaps cancel out, so the model gets BGR. Letterbox style: shrink keeping the aspect,
        centre on grey 114, RGB (what Ultralytics-exported models expect)."""
        in_w, in_h = size
        batch = np.empty((len(images), in_h, in_w, 3), np.uint8)
        metas = []
        for k, img in enumerate(images):
            h, w = img.shape[:2]
            if self.nudenet_style:
                if in_w == in_h:
                    cw = ch = max(h, w)  # exactly NudeNet's square padding
                else:
                    s = max(w / in_w, h / in_h)
                    cw, ch = max(w, int(round(in_w * s))), max(h, int(round(in_h * s)))
                padded = cv2.copyMakeBorder(img, 0, ch - h, 0, cw - w, cv2.BORDER_CONSTANT)
                cv2.resize(padded, (in_w, in_h), dst=batch[k], interpolation=cv2.INTER_LINEAR)
                metas.append((cw / in_w, ch / in_h, 0.0, 0.0, w, h))
            else:
                r = min(in_w / w, in_h / h)
                nw, nh = max(1, int(round(w * r))), max(1, int(round(h * r)))
                ox, oy = (in_w - nw) / 2, (in_h - nh) / 2
                batch[k] = 114
                top, left = int(round(oy - 0.1)), int(round(ox - 0.1))
                resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
                batch[k, top:top + nh, left:left + nw] = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
                metas.append((1 / r, 1 / r, float(left), float(top), w, h))
        blob = batch.transpose(0, 3, 1, 2).astype(np.float32)  # NCHW, as the model expects
        blob *= np.float32(1 / 255.0)
        return blob, metas

    def _run(self, images: list[np.ndarray], urgent: bool = True,
             size: tuple[int, int] | None = None) -> list[list[Detection]]:
        """Runs in chunks of `fixed_batch` images (the last chunk padded with blanks), taking
        the GPU lock per chunk. A big scan on one monitor then can't hold up a monitor whose
        screen just changed for more than one short chunk."""
        size = size or self.square
        chunk = (1 if size != self.square else self.fixed_batch) or len(images)
        session = self.session if size == self.square else self._session(size, 1 if self.on_gpu else None)
        results: list[list[Detection]] = []
        for start in range(0, len(images), chunk):
            part = images[start:start + chunk]
            blob, metas = self._prepare(part, size)
            if len(part) < chunk and (self.fixed_batch or size != self.square):
                blob = np.concatenate([blob, np.zeros((chunk - len(part), *blob.shape[1:]), blob.dtype)])
            feed = {self.input_name: blob}
            if self._lock:
                self._lock.acquire(urgent)
                try:
                    out = session.run(None, feed)[0]
                finally:
                    self._lock.release()
            else:
                out = session.run(None, feed)[0]  # (batch, 4+labels, boxes)
            results += [_postprocess(out[i], *metas[i], self.labels) for i in range(len(part))]
        return results

    def detect(self, bgr: np.ndarray, tile_rows=0, urgent: bool = True,
               merge: bool = True) -> list[Detection]:
        """tile_rows = 0: shrink the whole image to the model size in one go.
        tile_rows = N: cut the image into N rows of roughly square, overlapping tiles and
        detect in each, so things that are small on a big screen are still big enough to see.
        tile_rows = [0, 2, ...]: several scales in one batch (multi-scale). The whole-screen
        pass sees big things in one piece; tiles see small things up close."""
        scales = list(tile_rows) if isinstance(tile_rows, (list, tuple)) else [tile_rows]
        h, w = bgr.shape[:2]
        tiles = [(t, rows) for rows in scales for t in _tile_grid(w, h, rows)]
        if self.wide and 0 in scales:  # the whole screen goes through its own, screen-shaped run
            square = [(t, r) for t, r in tiles if r != 0]
            outs = self._run([bgr], urgent, wide_shape(w, h, self.resolution))
            outs += self._run([bgr[y0:y1, x0:x1] for (x0, y0, x1, y1), _ in square], urgent) if square else []
            tiles = [((0, 0, w, h), 0)] + square
        else:
            outs = self._run([bgr[y0:y1, x0:x1] for (x0, y0, x1, y1), _ in tiles], urgent)
        found = []
        for ((x0, y0, _, _), rows), dets in zip(tiles, outs):
            for d in dets:
                x, y, bw, bh = d.rect
                found.append(Detection(d.label, d.score, (x + x0, y + y0, bw, bh), rows))
        if scales == [0]:
            return found
        # merge=False keeps every scan's own boxes (needed for the cross-scale check);
        # duplicates from overlapping tiles within one scan are still removed.
        if merge:
            return _merge_overlaps(found)
        return [d for rows in scales for d in _merge_overlaps([f for f in found if f.rows == rows])]

    def batch_size(self, width: int, height: int, scales) -> int:
        """Images per GPU run for these scans (what worker passes as fixed_batch)."""
        rows = [r for r in scales if not (self.wide and r == 0)]
        return max(1, tile_count(width, height, rows)) if rows else 1


# Some models spell NudeNet's labels differently; everything here uses NudeNet's names.
_LABEL_ALIASES = {"FEMALE_FACE": "FACE_FEMALE", "MALE_FACE": "FACE_MALE"}


def _model_labels(session) -> list[str]:
    """The model's class names in output order (Ultralytics exports store them in the file's
    metadata); NudeNet's own list if the file doesn't say."""
    import ast
    names = session.get_modelmeta().custom_metadata_map.get("names")
    if not names:
        return LABELS
    try:
        d = ast.literal_eval(names)
        return [_LABEL_ALIASES.get(d[i], d[i]) for i in sorted(d)]
    except Exception:
        return LABELS


def scan_scale(w: int, h: int, rows: int, resolution: int, wide: bool = False) -> float:
    """How much a scan shrinks things: model input size / its largest tile's long side."""
    if rows <= 0 and wide:
        in_w, in_h = wide_shape(w, h, resolution)
        return min(in_w / w, in_h / h)
    side = max(max(x1 - x0, y1 - y0) for x0, y0, x1, y1 in _tile_grid(w, h, rows))
    return resolution / side


def _postprocess(raw: np.ndarray, sx: float, sy: float, ox: float, oy: float, img_w: int,
                 img_h: int, labels: list[str]) -> list[Detection]:
    """Vectorised copy of nudenet.nudenet._postprocess for one image. raw: (4+labels, boxes).
    (sx, sy): input pixels -> image pixels; (ox, oy): letterbox offset in the input."""
    rows = raw.T
    class_scores = rows[:, 4:]
    best = class_scores.max(axis=1)
    keep = best >= _MIN_CANDIDATE_SCORE
    if not keep.any():
        return []
    rows, best = rows[keep], best[keep]
    cls = class_scores[keep].argmax(axis=1)

    cx, cy, bw, bh = rows[:, 0] - ox, rows[:, 1] - oy, rows[:, 2], rows[:, 3]
    x = np.clip((cx - bw / 2) * sx, 0, img_w)
    y = np.clip((cy - bh / 2) * sy, 0, img_h)
    w = np.minimum(bw * sx, img_w - x)
    h = np.minimum(bh * sy, img_h - y)
    boxes = np.stack([x, y, w, h], axis=1)

    idx = cv2.dnn.NMSBoxes(boxes.tolist(), best.tolist(), _NMS_SCORE, _NMS_IOU)
    return [
        Detection(labels[cls[i]], float(best[i]), tuple(int(v) for v in boxes[i]))
        for i in np.array(idx, dtype=int).flatten()
    ]


def tile_count(w: int, h: int, rows) -> int:
    scales = list(rows) if isinstance(rows, (list, tuple)) else [rows]
    return sum(len(list(_tile_grid(w, h, r))) for r in scales)


def _tile_grid(w: int, h: int, rows: int, overlap: float = 0.15):
    if rows <= 0:
        yield (0, 0, w, h)  # the whole image
        return
    cols = max(1, round(rows * w / h))
    tw, th = w / cols, h / rows
    ow, oh = tw * overlap, th * overlap
    for r in range(rows):
        for c in range(cols):
            yield (int(max(0, c * tw - ow)), int(max(0, r * th - oh)),
                   int(min(w, (c + 1) * tw + ow)), int(min(h, (r + 1) * th + oh)))


def _merge_overlaps(dets: list[Detection]) -> list[Detection]:
    """Tiles overlap, so the same thing can be found twice; keep the best box per label."""
    out = []
    for label in {d.label for d in dets}:
        same = [d for d in dets if d.label == label]
        keep = cv2.dnn.NMSBoxes([list(d.rect) for d in same], [d.score for d in same], 0.0, 0.45)
        out += [same[i] for i in np.array(keep, dtype=int).flatten()]
    return out
