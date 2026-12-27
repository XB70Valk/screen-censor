"""NSFW detector: YOLO-style ONNX models (NudeNet's, HotScreen's...), run through ONNX Runtime
on the CPU or a GPU (DirectML).

For NudeNet's models we use its model files, label list and image preprocessing unchanged, but
run the session ourselves (NudeNet ignores its `providers` argument) and replace its
post-processing, which loops over every candidate box in Python (8,400 per image for 640m), with
a numpy version that gives identical results much faster (checked by tools/verify_detector.py).
Other Ultralytics-exported detectors (HotScreen) work too: their label names are read from the
file, their fixed input size and batch are respected, and they get Ultralytics' preprocessing.

On the graphics card those models take the letterboxed picture as it is (_u8_model): bytes, not
floats, with the conversion to the model's input done on the card. A 640x640 picture is then 1.2 MB
to upload instead of 4.9 MB, the CPU skips three passes over it, and the letterbox is drawn into a
buffer kept from one scan to the next (only the picture is rewritten). The outputs are identical;
a scan's model run went from 4.6 to 3.2 ms, its preparation from ~3 to ~0.5 ms (RTX 3060).
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np
import onnxruntime as ort
import nudenet.nudenet as nn_mod

LABELS: list[str] = list(getattr(nn_mod, "__labels"))  # same order as the model's outputs
ALL_LABELS = LABELS + ["EYE"]  # every label any supported model reports (EYE: HotScreen)
_MIN_CANDIDATE_SCORE = 0.2  # NudeNet's own cut-off before NMS
_NMS_SCORE, _NMS_IOU = 0.25, 0.45  # NudeNet's own NMS settings

SOON, OUTLINE = 2, 3  # GpuQueue's ranks between True (urgent) and False (background)


class GpuQueue:
    """One monitor thread at a time per graphics card (several threads submitting DirectML work
    to the same card at once, especially while a game is using it, can fail with 80004005).

    Unlike a plain Lock it is fair and prioritised: on release the card is handed straight to
    the next waiter: urgent work (a monitor's main scan), then SOON (small-content tiles where
    something new appeared, and outlines: they take turns), then background work (the other tiles,
    which are scanned over and over). A plain Lock lets a thread that releases and re-acquires in a
    loop keep the card, so a monitor whose screen just changed could wait behind a whole long scan.

    A main scan is several runs (the scan, then its zoom-in checks, zoom.py) with a little CPU work
    between them; inside urgent_scope() background work and outlines don't slip into those gaps (a MobileSAM
    run there held each scan up by up to ~60 ms per gap). It waits for the scan to finish, but
    never more than HOLD_OFF_S, so a card busy with scans all the time can't starve it."""

    HOLD_OFF_S = 0.05

    def __init__(self):
        self._guard = threading.Lock()
        self._busy = False
        self.last_used = 0.0
        self._urgent: list[threading.Event] = []
        self._soon: list[threading.Event] = []
        self._background: list[threading.Event] = []
        self._scopes = 0
        self._scope_end = threading.Condition()

    @contextlib.contextmanager
    def urgent_scope(self):
        with self._scope_end:
            self._scopes += 1
        try:
            yield
        finally:
            with self._scope_end:
                self._scopes -= 1
                self._scope_end.notify_all()

    def acquire(self, urgent) -> None:
        """urgent: True, SOON, OUTLINE (SOON, but not between the runs of a main scan) or False."""
        if not urgent or urgent == OUTLINE:
            deadline = time.perf_counter() + self.HOLD_OFF_S
            with self._scope_end:
                while self._scopes > 0:
                    left = deadline - time.perf_counter()
                    if left <= 0:
                        break
                    self._scope_end.wait(left)
        with self._guard:
            if not self._busy:
                self._busy = True
                return
            turn = threading.Event()
            (self._background if not urgent else self._soon if urgent in (SOON, OUTLINE) else self._urgent).append(turn)
        turn.wait()  # the releasing thread hands the card over by setting this

    def try_acquire(self) -> bool:
        """Take the card only if nobody has it (_KeepReady)."""
        with self._guard:
            if self._busy:
                return False
            self._busy = True
            return True

    def release(self) -> None:
        self.last_used = time.perf_counter()
        with self._guard:
            queue = self._urgent or self._soon or self._background
            if queue:
                queue.pop(0).set()  # stays busy: ownership passes directly
            else:
                self._busy = False


_gpu_queues: dict[int, GpuQueue] = {}
_gpu_queues_guard = threading.Lock()


def _gpu_lock(index: int) -> GpuQueue:
    with _gpu_queues_guard:
        return _gpu_queues.setdefault(index, GpuQueue())


class _KeepReady(threading.Thread):
    """Keeps a graphics card's clock up between scans ([nsfw] keep_gpu_ready). A card with nothing
    to do slows itself down within ~50 ms, and the first scan after a quiet spell then takes
    10-50 ms instead of ~4: exactly when a picture appears on a still screen. So while a monitor
    is being watched, a ~2 ms job runs whenever the card has been free for GAP_S (smaller or rarer
    ones didn't hold the clock up; +26 W on an RTX 3060). It never waits in line for the card.

    Stops by itself: 0.5 s after the last wanted() (paused, gaming mode, an allowlisted full-screen
    app), and while nobody has touched the PC for AWAY_S."""
    GAP_S, AWAY_S = 0.004, 600.0

    def __init__(self, queue: GpuQueue, device_id: int):
        super().__init__(daemon=True, name="keep the graphics card ready")
        self._queue, self._device = queue, device_id
        self._until = 0.0
        self.runs = 0
        self.start()

    def wanted(self) -> None:
        self._until = time.perf_counter() + 0.5

    def _session(self) -> ort.InferenceSession:
        """Four 3x3 convolutions on an empty 512x512 picture: work, but nothing to send or read."""
        from onnx import TensorProto, helper
        weights, nodes, last = [], [], "x"
        for i in range(4):
            shape = [32, 1 if i == 0 else 32, 3, 3]
            weights.append(helper.make_tensor(f"w{i}", TensorProto.FLOAT, shape, [0.01] * int(np.prod(shape))))
            nodes.append(helper.make_node("Conv", [last, f"w{i}"], [f"c{i}"], pads=[1, 1, 1, 1]))
            last = f"c{i}"
        nodes.append(helper.make_node("GlobalMaxPool", [last], ["y"]))
        graph = helper.make_graph(
            nodes, "keep_ready", [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 1, 512, 512])],
            [helper.make_tensor_value_info("y", TensorProto.FLOAT, None)], weights)
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
        model.ir_version = 9
        options = ort.SessionOptions()
        options.enable_mem_pattern = False  # DirectML requirement
        return ort.InferenceSession(model.SerializeToString(), options,
                                    providers=[("DmlExecutionProvider", {"device_id": self._device})])

    def run(self) -> None:
        session = None
        feed = {"x": np.zeros((1, 1, 512, 512), np.float32)}
        try:
            while True:
                now = time.perf_counter()
                if now >= self._until or _seconds_since_input() > self.AWAY_S:
                    time.sleep(0.05)
                    continue
                if now - self._queue.last_used < self.GAP_S or not self._queue.try_acquire():
                    time.sleep(self.GAP_S / 2)
                    continue
                try:
                    session = session or self._session()
                    session.run(None, feed)
                    self.runs += 1
                finally:
                    self._queue.release()
        except Exception as e:  # scans just start slower after a quiet spell, as before
            print(f"[detector] can't keep the graphics card ready ({str(e)[:100]})")


class _LastInput(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint), ("tick", ctypes.c_uint)]


def _seconds_since_input() -> float:
    """How long ago the keyboard or mouse was last used."""
    info = _LastInput(ctypes.sizeof(_LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - info.tick) & 0xFFFFFFFF) / 1000


_keep_ready: dict[int, _KeepReady] = {}


@dataclass
class Detection:
    label: str
    score: float
    rect: tuple[int, int, int, int]  # x, y, w, h in image pixels
    rows: int = 0  # which scan found it: 0 = whole screen, N = N rows of tiles (smaller = zoomed in)
    checked: bool = False  # confirmed by a zoomed-in (and mirrored) look, see zoom.py


_U8_INPUT = "pixels_u8"


def _u8_model(path: str) -> bytes | None:
    """The model with its input preparation moved onto the graphics card: it takes the
    letterboxed picture as bytes (batch x height x width x RGB) and converts it to the model's
    input itself (to float, x 1/255, to channels-first) - the same arithmetic as _prepare, so the
    outputs are identical. None if the onnx package isn't there (the installer adds it for
    tools/make_fp16.py) or the model doesn't take a fixed-size float RGB input."""
    try:
        import onnx
        from onnx import TensorProto, helper
    except Exception:
        return None
    try:
        m = onnx.load(path)
        g = m.graph
        x = g.input[0]
        t = x.type.tensor_type
        dims = [d.dim_value if d.HasField("dim_value") else 0 for d in t.shape.dim]
        if t.elem_type != TensorProto.FLOAT or len(dims) != 4 or 0 in dims or dims[1] != 3:
            return None
        n, _, h, w = dims
        g.input.remove(x)
        g.input.insert(0, helper.make_tensor_value_info(_U8_INPUT, TensorProto.UINT8, [n, h, w, 3]))
        g.initializer.append(helper.make_tensor("_u8_scale", TensorProto.FLOAT, [], [1 / 255.0]))
        steps = [helper.make_node("Cast", [_U8_INPUT], ["_u8_float"], to=TensorProto.FLOAT),
                 helper.make_node("Mul", ["_u8_float", "_u8_scale"], ["_u8_scaled"]),
                 helper.make_node("Transpose", ["_u8_scaled"], [x.name], perm=[0, 3, 1, 2])]
        for node in reversed(steps):
            g.node.insert(0, node)
        return m.SerializeToString()
    except Exception as e:
        print(f"[detector] couldn't move the input preparation onto the graphics card ({str(e)[:100]})")
        return None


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
                self._lock, self._index = _gpu_lock(index), index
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

        # On the graphics card, Ultralytics-style fixed-size models take bytes (_u8_model).
        self._u8 = (_u8_model(path) if use_gpu and self._lock is not None and self.fixed_size
                    and not self.nudenet_style else None)
        self._bufs: dict = {}  # _prepare_u8's letterbox buffers, per thread and shape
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
        if self._u8 is not None:
            self.input_name = _U8_INPUT
        self.providers = self.session.get_providers()
        if self.providers[0] == "CPUExecutionProvider":
            self.device, self._lock, self.on_gpu = "CPU", None, False
            if not model_batch:
                self.fixed_batch = None

    def stay_ready(self) -> None:
        """Keep the graphics card's clock up for the next half second (_KeepReady): called over and
        over while this monitor is watched. One job a card, however many monitors ask."""
        if self._lock is None:
            return
        job = _keep_ready.get(self._index)
        if job is None:
            with _gpu_queues_guard:
                job = _keep_ready.get(self._index)
                if job is None:
                    job = _keep_ready[self._index] = _KeepReady(self._lock, self._index)
        job.wanted()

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
            self._sessions[key] = ort.InferenceSession(self._u8 or self.model_path, options,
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

    def _prepare_u8(self, images: list[np.ndarray], size: tuple[int, int], n: int) -> tuple[np.ndarray, list]:
        """_prepare's letterbox for a _u8_model: the same picture, as bytes (n x height x width x
        RGB), drawn into a buffer kept per thread and shape. The grey 114 border is only redrawn
        when the picture's place in it changes; the resized picture is written straight into it."""
        in_w, in_h = size
        key = (threading.get_ident(), n, in_h, in_w)
        held = self._bufs.get(key)
        if held is None:
            held = self._bufs[key] = [np.full((n, in_h, in_w, 3), 114, np.uint8), [None] * n]
        batch, places = held
        metas = []
        for k, img in enumerate(images):
            h, w = img.shape[:2]
            r = min(in_w / w, in_h / h)
            nw, nh = max(1, int(round(w * r))), max(1, int(round(h * r)))
            ox, oy = (in_w - nw) / 2, (in_h - nh) / 2
            top, left = int(round(oy - 0.1)), int(round(ox - 0.1))
            if places[k] != (nw, nh, top, left):
                batch[k] = 114
                places[k] = (nw, nh, top, left)
            resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
            cv2.cvtColor(resized, cv2.COLOR_BGR2RGB, dst=batch[k, top:top + nh, left:left + nw])
            metas.append((1 / r, 1 / r, float(left), float(top), w, h))
        return batch, metas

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
            if self._u8 is not None:  # a padded chunk's extra slots keep old pictures: ignored
                blob, metas = self._prepare_u8(part, size, chunk)
            else:
                blob, metas = self._prepare(part, size)
            if self._u8 is None and len(part) < chunk and (self.fixed_batch or size != self.square):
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

    def detect_tile(self, bgr: np.ndarray, tile: tuple, rows: int, urgent: bool = False) -> list[Detection]:
        """One tile (x0, y0, x1, y1) of a scan with this many rows, on its own; boxes in bgr's pixels."""
        x0, y0, x1, y1 = tile
        found = self._run([bgr[y0:y1, x0:x1]], urgent)[0]
        return [Detection(d.label, d.score, (d.rect[0] + x0, d.rect[1] + y0, *d.rect[2:]), rows) for d in found]

    def urgent_scope(self):
        """A main scan's runs kept together on the card (GpuQueue.urgent_scope); a no-op on CPU."""
        return self._lock.urgent_scope() if self._lock is not None else contextlib.nullcontext()

    def detect_images(self, images: list[np.ndarray], urgent: bool = True) -> list[list[Detection]]:
        """Each image on its own (zoomed crops): boxes in that image's pixels."""
        return self._run(images, urgent)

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
    # along each row of raw (one value per box: contiguous), and only the kept boxes gathered
    best = raw[4:].max(axis=0)
    keep = np.flatnonzero(best >= _MIN_CANDIDATE_SCORE)
    if not keep.size:
        return []
    rows, best = raw[:, keep], best[keep]
    cls = rows[4:].argmax(axis=0)

    cx, cy, bw, bh = rows[0] - ox, rows[1] - oy, rows[2], rows[3]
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
