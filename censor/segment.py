"""Pixel-level outlines for the "body" shape, from segmentation models.

Two models, both Apache-2.0, from rembg's model releases (github.com/danielgatis/rembg):
  "person" - U2-Net human segmentation (u2net_human_seg.onnx, 176 MB): outlines whole people,
             clothes included.
  "object" - MobileSAM (mobile_sam.encoder.onnx 28 MB + SAM ViT-H decoder 16.5 MB): outlines
             exactly the thing inside each detection box (box-prompted "segment anything").
  "part"   - body-part segmentation (YOLO11 segmentation models, one per part, in models/parts:
             any Ultralytics-exported *-seg ONNX files placed there are used together). Outlines
             just the part itself (breast / areola / nipple, genitals), not the whole person.
             Optional: no such model comes with screen-censor.
  "skin"   - no model: skin colour (shapes._body).
The "exact" shape (shapes._exact) uses MobileSAM differently, preferably the 512-px export
(FILES["exact"], tools/export_mobile_sam.py; else the "object" files): each detection box gets its own
close crop (EXACT_CONTEXT) and a centre point as well as the box as its prompt (Segmenter.exact).
Measured on explicit screenshots, prompted with the padded boxes the censor draws: the centre point
took the parts found under 30% from 7-36% to 0-7% (breasts 33% -> 0%, butts 36% -> 7%), and the
close crop covered more of each detection (71-97% of its box) than 0.5x context (48-91%).
They're far too slow for every frame, so the worker runs them in a background thread a few times a
second and the outlines follow the censored areas in between (see shapes.Outlines). One model is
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

import contextlib
import threading
import time

import cv2
import numpy as np
import onnxruntime as ort

from . import config

DIR = config.ROOT / "models" / "segment"
PARTS_DIR = config.ROOT / "models" / "parts"
FILES = {
    "person": ["u2net_human_seg.onnx"],
    "object": ["mobile_sam.encoder.onnx", "sam_vit_h_4b8939.decoder.onnx"],
    # MobileSAM re-exported for 512-px input, encoder in half precision (tools/export_mobile_sam.py):
    # the exact shape's outlines in ~17 ms a box instead of ~75 (see Segmenter._sam_box)
    "exact": ["mobile_sam_512.encoder-fp16.onnx", "mobile_sam_512.decoder.onnx"],
}
CONTEXT = {"person": 1.0, "object": 0.5, "part": 1.0}  # share of an area's size shown on each side
EXACT_CONTEXT = 0.15  # the "exact" shape: share of each box's size shown around it
EXACT_GROW = 0.10  # ... and how far (share of the box, per side) its outline may reach past the box
# The exact shape's outline per box is remembered (Segmenter.exact) and only worked out again when
# the picture under the box changes by more than EXACT_CHANGE (mean grey-level difference of a
# 24x24 thumbnail, 0-255). MobileSAM's encoder holds the graphics card ~40-90 ms per box, and the
# scans wait for it, so it may use at most EXACT_SHARE of the time, with bursts of up to
# EXACT_BURST s (~4 new boxes at once); boxes it can't get to keep their last outline, or
# get their oval (shapes._exact) until a later round.
EXACT_CHANGE = 12.0
EXACT_SHARE = 0.35
EXACT_BURST = 0.30
# A remembered outline is put where its picture is now (Segmenter._track) when phase correlation
# finds it at least this surely (0-1); otherwise on the box.
TRACK_SURE = 0.1
PART_SCORE = 0.25  # a part model's instance needs this score to count
# Optional, for the exact shape: a segmentation model per body part (same kind as models\parts, but named after
# config.PARTS, like breasts.onnx, and exported for a small picture: 320 px is plenty for one part close up). It knows
# the part, where MobileSAM outlines whatever fills the box. Not finding EXACT_KNOWN of the box, it's MobileSAM's turn.
CLOSE_DIR = PARTS_DIR / "close"
CLOSE_GAP_S = 1.0  # between loading two close-up models
EXACT_KNOWN = 0.15
EXACT_KNOWN_GROW = 0.02  # its outline gets this margin (share of the box's short side)


class Known(np.ndarray):
    """An outline by a model that recognised the part. It may fill much less of the box than the box's oval (two
    breasts in one box) and still be right, if it reaches across the box (spans): shapes.Outlines.knows."""


# A detection's box ends where the part does, so a right outline is about as wide and high as the box. One breast of
# the two in a box isn't, nor is an outline left behind by its picture.
EXACT_SPANS = 0.6


def extent(mask: np.ndarray) -> tuple[int, int, int, int]:
    """The rectangle around what a mask covers."""
    return cv2.boundingRect((np.asarray(mask) > 127).astype(np.uint8))


def spans(ext, x: int, y: int, box) -> bool:
    """Whether an outline whose extent is ext, with its corner at x, y, is about the size of the box and on it."""
    ex, ey, ew, eh = ext[0] + x, ext[1] + y, ext[2], ext[3]
    iw, ih = min(ex + ew, box[0] + box[2]) - max(ex, box[0]), min(ey + eh, box[1] + box[3]) - max(ey, box[1])
    return iw > 0 and ih > 0 and iw * ih >= EXACT_SPANS * (ew * eh + box[2] * box[3] - iw * ih)


def _files(kind: str) -> list:
    if kind == "part":
        return sorted(PARTS_DIR.glob("*.onnx")) if PARTS_DIR.exists() else []
    return [DIR / f for f in FILES.get(kind, [])]
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


def available(kind: str) -> bool:
    files = _files(kind)
    return bool(files) and all(f.exists() for f in files)


_SAM_U8 = "image_u8"


def _sam_u8_encoder(path, mean: np.ndarray, std: np.ndarray) -> bytes | None:
    """The 512-px MobileSAM encoder taking its picture as bytes (1 x 512 x 512 x RGBA, alpha 255
    where the picture is and 0 in the padding) and normalising it on the graphics card itself:
    (RGB - mean) / std, times the alpha clipped to 0..1 so the padding is exactly the zero SAM
    expects - the same arithmetic as the CPU did, so the same outlines. 1 MB to upload instead of
    3 MB of floats, and ~2 ms less CPU work per box. None without the onnx package."""
    try:
        import onnx
        from onnx import TensorProto, helper
    except Exception:
        return None
    try:
        m = onnx.load(str(path))
        g = m.graph
        x = g.input[0]
        dims = [d.dim_value for d in x.type.tensor_type.shape.dim]
        if x.type.tensor_type.elem_type != TensorProto.FLOAT or dims[:2] != [1, 3]:
            return None
        h, w = dims[2], dims[3]
        g.input.remove(x)
        g.input.insert(0, helper.make_tensor_value_info(_SAM_U8, TensorProto.UINT8, [1, h, w, 4]))
        g.initializer.extend([
            helper.make_tensor("_u8_mean", TensorProto.FLOAT, [3], [float(v) for v in mean]),
            helper.make_tensor("_u8_std", TensorProto.FLOAT, [3], [float(v) for v in std]),
            helper.make_tensor("_u8_split", TensorProto.INT64, [2], [3, 1]),
            helper.make_tensor("_u8_zero", TensorProto.FLOAT, [], [0.0]),
            helper.make_tensor("_u8_one", TensorProto.FLOAT, [], [1.0])])
        steps = [helper.make_node("Cast", [_SAM_U8], ["_u8_f"], to=TensorProto.FLOAT),
                 helper.make_node("Split", ["_u8_f", "_u8_split"], ["_u8_rgb", "_u8_a"], axis=3),
                 helper.make_node("Sub", ["_u8_rgb", "_u8_mean"], ["_u8_c"]),
                 helper.make_node("Div", ["_u8_c", "_u8_std"], ["_u8_n"]),
                 helper.make_node("Clip", ["_u8_a", "_u8_zero", "_u8_one"], ["_u8_valid"]),
                 helper.make_node("Mul", ["_u8_n", "_u8_valid"], ["_u8_m"]),
                 helper.make_node("Transpose", ["_u8_m"], [x.name], perm=[0, 3, 1, 2])]
        for node in reversed(steps):
            g.node.insert(0, node)
        return m.SerializeToString()
    except Exception as e:
        print(f"[segment] couldn't move the encoder's input preparation onto the graphics card ({str(e)[:100]})")
        return None


class Segmenter:
    """Outline probability (0..255) of censored areas of a frame, given their detection boxes."""

    def __init__(self, kind: str, use_gpu: bool = True, gpu_device="auto"):
        self.kind = kind
        providers: list = ["CPUExecutionProvider"]
        self._lock = None
        self._mine = threading.local()  # .held: this thread has the card, .used: for how long so far (_card)
        if use_gpu and "DmlExecutionProvider" in ort.get_available_providers():
            from .detector import OUTLINE, _gpu_lock
            from .gpu import pick_adapter
            index, _ = pick_adapter(gpu_device)
            providers.insert(0, ("DmlExecutionProvider", {"device_id": index}))
            self._lock, self._rank = _gpu_lock(index), OUTLINE  # share the card fairly with detection
        opts = ort.SessionOptions()
        opts.enable_mem_pattern = False
        opts.intra_op_num_threads = 2
        files = _files(kind)
        # the fast exact model on the graphics card takes its picture as bytes (_sam_u8_encoder)
        self._u8 = (_sam_u8_encoder(files[0], self._SAM_MEAN, self._SAM_STD)
                    if kind == "exact" and self._lock is not None else None)
        self._u8_bufs: dict = {}
        self._sessions = [ort.InferenceSession(self._u8 if (k == 0 and self._u8) else str(f), opts,
                                               providers=providers)
                          for k, f in enumerate(files)]
        if self._sessions[0].get_providers()[0] == "CPUExecutionProvider":
            self._lock = None
        self.device = "GPU" if self._lock else "CPU"
        # the exact shape's remembered outlines: [box, thumbnail, mask over the grown box, last used,
        # the grown box it was made for, the picture there (grey, for _track)]
        self._close: dict = {}  # label -> its part model (CLOSE_DIR)
        self._asked: set = set()  # part names want_close has had
        self._close_how = dict(sess_options=opts, providers=providers)
        self._kept: list = []
        self._windows: dict = {}  # _track's Hanning windows by size
        self._debt, self._debt_t = 0.0, time.perf_counter()  # MobileSAM time over its share
        self._kept_guard = threading.Lock()  # one copy is shared by every monitor's thread

    def warm(self) -> None:
        """Run it once on an empty picture: the first run holds the graphics card for ~0.4 s, which
        would otherwise happen just when the first censor has to go up."""
        frame = np.zeros((256, 256, 3), np.uint8)
        if self.kind == "exact":
            self._sam_box(frame, (64, 64, 128, 128))
        else:
            self.outline(frame, (64, 64, 128, 128), [(64, 64, 128, 128)])

    def want_close(self, parts) -> None:
        """Load these parts' own models (config.PARTS names) in the background, if they're in CLOSE_DIR and weren't
        asked for before. Until one is there, its part gets MobileSAM's outlines."""
        new = [p for p in parts if p not in self._asked]
        self._asked.update(new)
        new = [p for p in new if (CLOSE_DIR / f"{p}.onnx").exists()]
        if new and self.kind == "exact":
            threading.Thread(target=self._load_close, args=(new,), name="close-up models", daemon=True).start()

    def _load_close(self, parts) -> None:
        for name in parts:
            # onnxruntime lets no other Python thread run while it loads one (~0.5 s, the graphics driver's
            # compiling): only the parts being censored, one at a time, and what's on the screen comes first.
            time.sleep(CLOSE_GAP_S)
            file, labels = CLOSE_DIR / f"{name}.onnx", config.PARTS[name][1]
            try:
                session = ort.InferenceSession(str(file), **self._close_how)
                self._part_mask(session, np.zeros((256, 256, 3), np.uint8))
            except Exception as e:
                print(f"[segment] couldn't load {file.name} ({str(e)[:120]}); using MobileSAM for those parts")
                continue
            self._close.update(dict.fromkeys(labels, session))
            print(f"[segment] close-up outline model for {name} on {self.device}")

    @contextlib.contextmanager
    def _card(self):
        """The graphics card, for one or more runs in a row (_run inside it doesn't ask again).
        self._mine.used adds up how long this thread had it."""
        mine = self._mine
        if getattr(mine, "held", False):
            yield
            return
        if self._lock is not None:
            self._lock.acquire(self._rank)  # main scans go first
        mine.held, t = True, time.perf_counter()
        try:
            yield
        finally:
            mine.held, mine.used = False, getattr(mine, "used", 0.0) + time.perf_counter() - t
            if self._lock is not None:
                self._lock.release()

    def _run(self, session, feed: dict):
        with self._card():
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
        elif self.kind == "part":
            full = np.zeros((ch, cw), np.uint8)
            for session in self._sessions:
                full = np.maximum(full, self._part_mask(session, crop))
        else:  # MobileSAM: encode the crop once, then one box prompt per detection
            full = self._sam(crop, [(bx - cx0, by - cy0, bw, bh) for bx, by, bw, bh in members])
        return full[y - cy0:y - cy0 + h, x - cx0:x - cx0 + w]

    def _sam(self, crop: np.ndarray, boxes: list, point: bool = False) -> np.ndarray:
        """MobileSAM on a crop: the union (0..255, crop-sized) of one mask per box (crop
        coordinates), each prompted with the box and, with point, its centre too."""
        ch, cw = crop.shape[:2]
        enc, dec = self._sessions
        s = 1024 / max(ch, cw)
        rgb = cv2.cvtColor(cv2.resize(crop, (max(1, round(cw * s)), max(1, round(ch * s))),
                                      interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).astype(np.float32)
        emb = self._run(enc, {"input_image": rgb})[0]
        ih, iw = rgb.shape[:2]
        full = np.zeros((ch, cw), np.uint8)
        for bx, by, bw, bh in boxes:
            pts = [[bx * s, by * s], [(bx + bw) * s, (by + bh) * s]]
            labels = [2, 3]  # box corners
            if point:
                pts.append([(bx + bw / 2) * s, (by + bh / 2) * s])
                labels.append(1)  # a point on the thing
            pts.append([0, 0])
            labels.append(-1)  # padding point (SAM's ONNX export expects one)
            masks, iou, _ = self._run(dec, {
                "image_embeddings": emb, "point_coords": np.array([pts], np.float32),
                "point_labels": np.array([labels], np.float32),
                "mask_input": np.zeros((1, 1, 256, 256), np.float32),
                "has_mask_input": np.zeros(1, np.float32),
                "orig_im_size": np.array([ih, iw], np.float32)})
            m = masks[0, int(np.argmax(iou[0]))] if masks.shape[1] > 1 else masks[0, 0]
            m = cv2.resize((m > 0).astype(np.uint8) * 255, (cw, ch), interpolation=cv2.INTER_LINEAR)
            full = np.maximum(full, m)
        return full

    def exact(self, frame: np.ndarray, rect, members: list) -> np.ndarray:
        """The "exact" shape's outline (MobileSAM only): each detection box looked at on its own,
        closely (EXACT_CONTEXT around it), prompted with the box and its centre, and the outline
        kept to the box plus EXACT_GROW. uint8 (h, w) for the area rect, like outline().
        A box's outline is remembered and reused while the picture under it stays the same, placed
        where that picture is now (_track: found again around the box, so it holds still with the
        picture rather than hopping with each scan's slightly different box); new boxes go first, then the biggest, within MobileSAM's
        share of the card (EXACT_SHARE). A box without one is left empty here.
        Returns (mask, complete): complete is False if a box was skipped or kept an outline of a
        picture that has since changed (call again later). The mask is exact_pieces' outlines
        laid together over rect."""
        x, y, w, h = rect
        fh, fw = frame.shape[:2]
        out = np.zeros((h, w), np.uint8)
        pieces, complete = self.exact_pieces(frame, members)
        for (gx0, gy0, gw, gh), mask in pieces:
            sx0, sy0 = max(gx0, 0, x), max(gy0, 0, y)
            sx1, sy1 = min(gx0 + gw, fw, x + w), min(gy0 + gh, fh, y + h)
            if sx1 > sx0 and sy1 > sy0:
                np.maximum(out[sy0 - y:sy1 - y, sx0 - x:sx1 - x], mask[sy0 - gy0:sy1 - gy0, sx0 - gx0:sx1 - gx0],
                           out=out[sy0 - y:sy1 - y, sx0 - x:sx1 - x])
        return out, complete

    def exact_pieces(self, frame: np.ndarray, members: list, each=None, kinds=None) -> tuple[list, bool]:
        """exact()'s outlines one box at a time: ([(rect, mask)], complete), each mask (0..255) the
        size of its rect, which may reach off the screen. A remembered outline comes back as the
        very same array every time (never stretched or copied), so whatever is worked out from it
        (shapes._exact_prep) can be kept until MobileSAM really outlines that box again.
        each(the outlines so far) is called after every box that had to be outlined, but the last.
        kinds: {box: what the detector found there}, for the part models."""
        out = []
        now = time.perf_counter()
        jobs, complete, taken = [], True, set()
        for b in members:
            bx, by, bw, bh = b
            gx, gy = int(bw * EXACT_GROW) + 1, int(bh * EXACT_GROW) + 1
            grown = (bx - gx, by - gy, bw + 2 * gx, bh + 2 * gy)
            thumb = self._thumb(frame, b)
            if thumb is None:
                continue
            label = kinds.get(b) if kinds else None
            kept = self._find(b, taken, label)
            place, fresh = None, False
            if kept is not None:
                taken.add(id(kept))
                place = self._track(frame, kept, grown)
                fresh = self._change(frame, kept, place, thumb) <= EXACT_CHANGE
            jobs.append((kept is not None, fresh, -bw * bh, b, grown, thumb, kept, place, label))
        jobs.sort(key=lambda j: j[:3])
        for n, (_, fresh, _, b, grown, thumb, kept, place, label) in enumerate(jobs, 1):
            mask, ran = None, False
            if not fresh and self._may_run(now):
                ran = True
                self._mine.used = 0.0
                mask = self._exact_box(frame, b, grown, label)
                self._spent(self._mine.used)  # (not the time it waited: with several busy monitors that's most of it)
                with self._kept_guard:
                    self._kept = [k for k in self._kept if k is not kept] + [
                        [b, thumb, mask, now, grown, self._grey(frame, grown), label]]
            elif kept is not None:
                mask, kept[0], kept[3] = kept[2], b, now  # the last outline, where its picture is now
                if place is None:  # not found again: on the box, at its own size
                    mh, mw = mask.shape
                    place = (round(grown[0] + grown[2] / 2 - mw / 2), round(grown[1] + grown[3] / 2 - mh / 2), mw, mh)
                grown = place
            complete = complete and (fresh or ran)
            if mask is None:
                continue
            if mask.shape != (grown[3], grown[2]):
                mask = cv2.resize(mask, (grown[2], grown[3]), interpolation=cv2.INTER_LINEAR).view(type(mask))
            out.append((grown, mask))
            if ran and each is not None and n < len(jobs):
                each(out)
        with self._kept_guard:  # forget outlines not used for a while
            self._kept = [k for k in self._kept if now - k[3] < 2.0][-64:]
        return out, complete

    _TRACK_SIDE = 96  # px: the picture under a kept outline is matched at this size

    def _grey(self, frame: np.ndarray, rect):
        """The picture in rect, grey and at most _TRACK_SIDE across (None if not all on screen)."""
        x, y, w, h = rect
        fh, fw = frame.shape[:2]
        if x < 0 or y < 0 or x + w > fw or y + h > fh or w < 8 or h < 8:
            return None
        g = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        k = min(1.0, self._TRACK_SIDE / max(w, h))
        if k < 1:
            g = cv2.resize(g, (max(8, round(w * k)), max(8, round(h * k))), interpolation=cv2.INTER_AREA)
        return g.astype(np.float32)

    def _track(self, frame: np.ndarray, kept, grown):
        """Where a kept outline's picture is now: its grown rect, found by phase correlation
        around the box's grown rect now. None (place it on the box) if not found surely."""
        ref = kept[5] if len(kept) > 5 else None
        if ref is None:
            return None
        w0, h0 = kept[4][2], kept[4][3]
        c = (round(grown[0] + grown[2] / 2 - w0 / 2), round(grown[1] + grown[3] / 2 - h0 / 2), w0, h0)
        cur = self._grey(frame, c)
        if cur is None or cur.shape != ref.shape:
            return None
        win = self._windows.get(ref.shape)
        if win is None:
            win = self._windows[ref.shape] = cv2.createHanningWindow((ref.shape[1], ref.shape[0]), cv2.CV_32F)
        (sx, sy), sure = cv2.phaseCorrelate(ref, cur, win)
        k = ref.shape[1] / w0
        sx, sy = sx / k, sy / k
        if sure < TRACK_SURE or abs(sx) > w0 * 0.25 or abs(sy) > h0 * 0.25:
            return None
        return round(c[0] + sx), round(c[1] + sy), w0, h0

    def _exact_box(self, frame: np.ndarray, box, grown, label=None) -> np.ndarray:
        """The outline of one box, over the grown box (0..255, outside the frame 0): by the part's own model
        (then it's a Known), else MobileSAM."""
        bx, by, bw, bh = box
        fh, fw = frame.shape[:2]
        cx0, cy0 = max(0, int(bx - bw * EXACT_CONTEXT)), max(0, int(by - bh * EXACT_CONTEXT))
        cx1 = min(fw, int(bx + bw + bw * EXACT_CONTEXT + 0.5))
        cy1 = min(fh, int(by + bh + bh * EXACT_CONTEXT + 0.5))
        gx0, gy0, gw, gh = grown
        out = np.zeros((gh, gw), np.uint8)
        if cx1 - cx0 < 2 or cy1 - cy0 < 2:
            return out
        m = None
        if label in self._close:
            m = self._part_mask(self._close[label], frame[cy0:cy1, cx0:cx1])
            inside = m[max(0, by - cy0):by - cy0 + bh, max(0, bx - cx0):bx - cx0 + bw]
            if inside.size and (np.count_nonzero(inside > 127) >= EXACT_KNOWN * bw * bh
                                and spans(extent(inside), max(bx, cx0), max(by, cy0), box)):
                k = 2 * round(min(bw, bh) * EXACT_KNOWN_GROW) + 1
                m = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
                out = out.view(Known)
            else:
                m = None
        if m is None:
            m = self._sam_box(frame[cy0:cy1, cx0:cx1], (bx - cx0, by - cy0, bw, bh))
        sx0, sy0 = max(gx0, cx0), max(gy0, cy0)
        sx1, sy1 = min(gx0 + gw, cx1), min(gy0 + gh, cy1)
        if sx1 > sx0 and sy1 > sy0:
            out[sy0 - gy0:sy1 - gy0, sx0 - gx0:sx1 - gx0] = m[sy0 - cy0:sy1 - cy0, sx0 - cx0:sx1 - cx0]
        return out

    _SAM_SIZE = 512
    _SAM_MEAN = np.array([123.675, 116.28, 103.53], np.float32)
    _SAM_STD = np.array([58.395, 57.12, 57.375], np.float32)

    def _sam_box(self, crop: np.ndarray, box) -> np.ndarray:
        """One box's outline in its crop (0/255, crop-sized), prompted with the box and its centre.
        Kind "exact" (the 512-px export) if it's what was loaded, else rembg's MobileSAM (_sam).
        Measured per box on the explicit screenshots against rembg's 1024-px model: 17 ms against
        75, covers 82% of each detection box against 79% (under half: 2% of boxes against 12%),
        and reaches past the box less (31% of its area against 39%). The 512 export's own decoder
        is MobileSAM's (rembg pairs its encoder with the original SAM's)."""
        if self.kind != "exact":
            return self._sam(crop, [box], point=True)
        enc, dec = self._sessions
        size = self._SAM_SIZE
        ch, cw = crop.shape[:2]
        s = size / max(ch, cw)
        nw, nh = max(1, round(cw * s)), max(1, round(ch * s))
        bx, by, bw, bh = box
        prompt = {"coords": np.array([[[bx * s, by * s], [(bx + bw) * s, (by + bh) * s],
                                       [(bx + bw / 2) * s, (by + bh / 2) * s], [0, 0]]], np.float32),
                  "labels": np.array([[2, 3, 1, -1]], np.float32)}
        small = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)
        if self._u8 is not None:  # bytes in a buffer kept per thread; padding: alpha 0
            held = self._u8_bufs.get(threading.get_ident())
            if held is None:
                held = self._u8_bufs[threading.get_ident()] = [np.zeros((1, size, size, 4), np.uint8), None]
            buf, place = held
            if place != (nw, nh):
                buf[:] = 0
                held[1] = (nw, nh)
            cv2.cvtColor(small, cv2.COLOR_BGR2RGBA, dst=buf[0, :nh, :nw])
            feed = {_SAM_U8: buf}
        else:
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            x = np.zeros((size, size, 3), np.float32)  # padded below and to the right, as SAM expects
            x[:nh, :nw] = (rgb.astype(np.float32) - self._SAM_MEAN) / self._SAM_STD
            feed = {"image": x.transpose(2, 0, 1)[None]}
        with self._card():  # one after the other: another job in between would only make this one later
            logits = self._run(dec, {"emb": self._run(enc, feed)[0], **prompt})[0][0, 0]
        logits = cv2.resize(logits, (size, size), interpolation=cv2.INTER_LINEAR)[:nh, :nw]
        logits = cv2.resize(logits, (cw, ch), interpolation=cv2.INTER_LINEAR)
        return (logits > 0).astype(np.uint8) * 255

    @staticmethod
    def _thumb(frame: np.ndarray, box):
        bx, by, bw, bh = box
        fh, fw = frame.shape[:2]
        crop = frame[max(0, by):min(fh, by + bh), max(0, bx):min(fw, bx + bw)]
        if crop.shape[0] < 2 or crop.shape[1] < 2:
            return None
        return cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (24, 24),
                          interpolation=cv2.INTER_AREA).astype(np.float32)

    def _find(self, box, taken=(), label=None):
        """The remembered outline of this box: the nearest one of a similar size whose centre is
        within 60% of the box's size (the picture may have moved since; _change checks it's the
        same picture), not already taken by another box."""
        best, best_d = None, 0.6
        bx, by = box[0] + box[2] / 2, box[1] + box[3] / 2
        with self._kept_guard:
            for k in self._kept:
                r = k[0]
                if id(k) in taken or k[6] != label or not 0.67 <= (r[2] * r[3]) / max(1, box[2] * box[3]) <= 1.5:
                    continue
                d = max(abs(r[0] + r[2] / 2 - bx) / max(r[2], box[2]),
                        abs(r[1] + r[3] / 2 - by) / max(r[3], box[3]))
                if d < best_d:
                    best, best_d = k, d
        return best

    def _change(self, frame: np.ndarray, kept, place, thumb) -> float:
        """How much the picture under a kept outline has changed (mean grey-level difference,
        0-255, at 24x24): where _track found it (place) if it did, else under the box."""
        if place is not None:
            cur = self._grey(frame, place)
            if cur is not None:
                ref = kept[5]
                return float(np.abs(cv2.resize(ref, (24, 24), interpolation=cv2.INTER_AREA)
                                    - cv2.resize(cur, (24, 24), interpolation=cv2.INTER_AREA)).mean())
        return float(np.abs(kept[1] - thumb).mean())

    def _may_run(self, now: float) -> bool:
        with self._kept_guard:
            self._debt = max(0.0, self._debt - (now - self._debt_t) * EXACT_SHARE)
            self._debt_t = now
            return self._debt < EXACT_BURST

    def _spent(self, seconds: float) -> None:
        with self._kept_guard:
            self._debt += seconds  # paid back at EXACT_SHARE per second: that share of the time


    def _part_mask(self, session, crop: np.ndarray) -> np.ndarray:
        """One YOLO segmentation model on the crop: the union of its instances' masks (0/255),
        crop-sized. Ultralytics output: (1, 4 + classes + 32, N) boxes with mask coefficients,
        and (1, 32, size / 4, size / 4) prototype masks."""
        ch, cw = crop.shape[:2]
        size = session.get_inputs()[0].shape[2]  # (a name if the model takes any size)
        size = size if isinstance(size, int) else 640
        r = min(size / cw, size / ch)
        nw, nh = max(1, round(cw * r)), max(1, round(ch * r))
        ox, oy = (size - nw) // 2, (size - nh) // 2
        img = np.full((size, size, 3), 114, np.uint8)
        img[oy:oy + nh, ox:ox + nw] = cv2.resize(crop, (nw, nh), interpolation=cv2.INTER_AREA)
        blob = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).transpose(2, 0, 1)[None].astype(np.float32) / 255
        pred, protos = self._run(session, {session.get_inputs()[0].name: blob})[:2]
        pred = pred[0].T  # (N, 4 + classes + 32)
        nc = pred.shape[1] - 4 - protos.shape[1]
        scores = pred[:, 4:4 + nc].max(axis=1)
        keep = scores >= PART_SCORE
        out = np.zeros((ch, cw), np.uint8)
        if not keep.any():
            return out
        pred, scores = pred[keep], scores[keep]
        boxes = np.stack([pred[:, 0] - pred[:, 2] / 2, pred[:, 1] - pred[:, 3] / 2, pred[:, 2], pred[:, 3]], 1)
        idx = np.array(cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), PART_SCORE, 0.5), int).flatten()
        if not len(idx):
            return out
        p = protos[0]  # (32, 160, 160)
        ph, pw = p.shape[1:]
        logits = pred[idx, 4 + nc:] @ p.reshape(p.shape[0], -1)  # (k, 160*160)
        masks = (logits.reshape(-1, ph, pw) > 0)  # sigmoid > 0.5
        sx, sy = pw / size, ph / size
        union = np.zeros((ph, pw), np.uint8)
        for m, (bx, by, bw, bh) in zip(masks, boxes[idx]):
            x0, y0 = max(0, int(bx * sx)), max(0, int(by * sy))
            x1, y1 = min(pw, int(np.ceil((bx + bw) * sx))), min(ph, int(np.ceil((by + bh) * sy)))
            union[y0:y1, x0:x1] |= m[y0:y1, x0:x1].astype(np.uint8)  # only inside its own box
        # letterbox -> crop
        lx0, ly0 = int(ox * sx), int(oy * sy)
        lx1, ly1 = int(np.ceil((ox + nw) * sx)), int(np.ceil((oy + nh) * sy))
        inner = union[ly0:ly1, lx0:lx1]
        if inner.size == 0:
            return out
        return cv2.resize(inner * 255, (cw, ch), interpolation=cv2.INTER_LINEAR)


_shared: dict = {}
_shared_guard = threading.Lock()


def make(kind: str, use_gpu: bool, gpu_device, parts=()) -> Segmenter | None:
    """The segmenter for this kind (one per kind and card, shared by all monitors), or None (skin
    colour) if it's "skin", its files are missing or it can't be loaded. parts: being censored (want_close)."""
    if kind == "skin":
        return None
    key = (kind, bool(use_gpu), str(gpu_device))
    with _shared_guard:
        if key in _shared:
            if _shared[key] is not None:
                _shared[key].want_close(parts)
            return _shared[key]
        seg = None
        if not available(kind):
            where = PARTS_DIR if kind == "part" else DIR
            print(f"[segment] {kind} outline model not found in {where}; using skin colour. "
                  "See docs/look.md > Body shape.")
        else:
            try:
                seg = Segmenter(kind, use_gpu, gpu_device)
                seg.warm()
                print(f"[segment] {kind} outline model on {seg.device}")
                seg.want_close(parts)
            except Exception as e:
                print(f"[segment] couldn't load the {kind} outline model ({str(e)[:120]}); using skin colour")
        _shared[key] = seg
        return seg
