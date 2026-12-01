"""Pixel-level outlines for the "body" shape, from segmentation models.

Two models, both Apache-2.0, from rembg's model releases (github.com/danielgatis/rembg):
  "person" - U2-Net human segmentation (u2net_human_seg.onnx, 176 MB): outlines whole people,
             clothes included.
  "object" - MobileSAM (mobile_sam.encoder.onnx 28 MB + SAM ViT-H decoder 16.5 MB): outlines
             exactly the thing inside each detection box (box-prompted "segment anything").
  "skin"   - no model: skin colour (shapes._body).
They're far too slow for every frame, so the worker runs them in a background thread a few times a
second and the outlines follow the censored areas in between (see worker._Shaper). One model is
loaded per kind and graphics card, shared by all monitors.

Both need to see some of the picture around a censored area: a crop of just the fabric over a
butt doesn't look like a person to U2-Net (it finds nothing). So each area is looked at with
CONTEXT times its size around it, and the outline cut back to the area. Measured on the stock test
photos against U2-Net on the whole photo: without context the outlines agree 79% (some areas not
at all), with 1x context 97% (worst 57%), at the same speed (U2-Net always works at 320 px).
MobileSAM works at 1024 px on the crop, so it's given less context to keep its detail.

A model's outline is only ever used to trim the padding *around* a detection: shapes.refine()
always covers an oval inside each detection box, fills holes, and never goes past the rounded
shape.
"""
from __future__ import annotations

import threading

import cv2
import numpy as np
import onnxruntime as ort

from . import config

DIR = config.ROOT / "models" / "segment"
FILES = {
    "person": ["u2net_human_seg.onnx"],
    "object": ["mobile_sam.encoder.onnx", "sam_vit_h_4b8939.decoder.onnx"],
}
CONTEXT = {"person": 1.0, "object": 0.5}  # share of an area's width / height shown on each side
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


def available(kind: str) -> bool:
    return kind in FILES and all((DIR / f).exists() for f in FILES[kind])


class Segmenter:
    """Outline probability (0..255) of censored areas of a frame, given their detection boxes."""

    def __init__(self, kind: str, use_gpu: bool = True, gpu_device="auto"):
        self.kind = kind
        providers: list = ["CPUExecutionProvider"]
        self._lock = None
        if use_gpu and "DmlExecutionProvider" in ort.get_available_providers():
            from .detector import _gpu_lock
            from .gpu import pick_adapter
            index, _ = pick_adapter(gpu_device)
            providers.insert(0, ("DmlExecutionProvider", {"device_id": index}))
            self._lock = _gpu_lock(index)  # share the card fairly with detection
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False
        opts.intra_op_num_threads = 2
        self._sessions = [ort.InferenceSession(str(DIR / f), opts, providers=providers)
                          for f in FILES[kind]]
        if self._sessions[0].get_providers()[0] == "CPUExecutionProvider":
            self._lock = None
        self.device = "GPU" if self._lock else "CPU"

    def _run(self, session, feed: dict):
        if self._lock:
            self._lock.acquire(False)  # background priority: detection goes first
            try:
                return session.run(None, feed)
            finally:
                self._lock.release()
        return session.run(None, feed)

    def outline(self, frame: np.ndarray, rect, members: list, context: float | None = None) -> np.ndarray:
        """frame: BGR screen; rect: the area (x, y, w, h); members: its detection boxes (screen
        coordinates). Returns uint8 (h, w) for the area."""
        x, y, w, h = rect
        context = CONTEXT[self.kind] if context is None else context
        fh, fw = frame.shape[:2]
        cx0, cy0 = max(0, int(x - w * context)), max(0, int(y - h * context))
        cx1, cy1 = min(fw, int(x + w + w * context + 0.5)), min(fh, int(y + h + h * context + 0.5))
        crop = frame[cy0:cy1, cx0:cx1]
        ch, cw = crop.shape[:2]
        if self.kind == "person":
            rgb = cv2.cvtColor(cv2.resize(crop, (320, 320), interpolation=cv2.INTER_AREA),
                               cv2.COLOR_BGR2RGB).astype(np.float32)
            rgb = (rgb / max(1.0, float(rgb.max())) - _MEAN) / _STD
            pred = self._run(self._sessions[0], {"input.1": rgb.transpose(2, 0, 1)[None]})[0][0, 0]
            # already a probability (sigmoid); rembg stretches it to min..max, which would turn
            # "no person here" (max ~0.1) into a full-strength outline of noise
            full = cv2.resize(np.clip(pred * 255, 0, 255).astype(np.uint8), (cw, ch),
                              interpolation=cv2.INTER_LINEAR)
        else:  # MobileSAM: encode the crop once, then one box prompt per detection
            enc, dec = self._sessions
            s = 1024 / max(ch, cw)
            rgb = cv2.cvtColor(cv2.resize(crop, (max(1, round(cw * s)), max(1, round(ch * s))),
                                          interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).astype(np.float32)
            emb = self._run(enc, {"input_image": rgb})[0]
            ih, iw = rgb.shape[:2]
            full = np.zeros((ch, cw), np.uint8)
            for bx, by, bw, bh in members:
                bx, by = bx - cx0, by - cy0
                pts = np.array([[[bx * s, by * s], [(bx + bw) * s, (by + bh) * s], [0, 0]]], np.float32)
                masks, iou, _ = self._run(dec, {
                    "image_embeddings": emb, "point_coords": pts,
                    "point_labels": np.array([[2, 3, -1]], np.float32),
                    "mask_input": np.zeros((1, 1, 256, 256), np.float32),
                    "has_mask_input": np.zeros(1, np.float32),
                    "orig_im_size": np.array([ih, iw], np.float32)})
                m = masks[0, int(np.argmax(iou[0]))] if masks.shape[1] > 1 else masks[0, 0]
                m = cv2.resize((m > 0).astype(np.uint8) * 255, (cw, ch), interpolation=cv2.INTER_LINEAR)
                full = np.maximum(full, m)
        return full[y - cy0:y - cy0 + h, x - cx0:x - cx0 + w]


_shared: dict = {}
_shared_guard = threading.Lock()


def make(kind: str, use_gpu: bool, gpu_device) -> Segmenter | None:
    """The segmenter for this kind (one per kind and card, shared by all monitors), or None (skin
    colour) if it's "skin", its files are missing or it can't be loaded."""
    if kind == "skin":
        return None
    key = (kind, bool(use_gpu), str(gpu_device))
    with _shared_guard:
        if key in _shared:
            return _shared[key]
        seg = None
        if not available(kind):
            print(f"[segment] {kind} outline model not found in {DIR}; using skin colour. "
                  "See docs/look.md > Body shape.")
        else:
            try:
                seg = Segmenter(kind, use_gpu, gpu_device)
                print(f"[segment] {kind} outline model on {seg.device}")
            except Exception as e:
                print(f"[segment] couldn't load the {kind} outline model ({str(e)[:120]}); using skin colour")
        _shared[key] = seg
        return seg
