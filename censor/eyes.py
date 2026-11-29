"""Where the eyes are in a face, and how far the head is tilted - for the eye bar
([overlay] face_censor = "eye_bar"), so the bar runs through both eyes at the head's angle.

Uses YuNet, a small face-landmark model (OpenCV model zoo, MIT licence, 230 KB:
models\\face\\face_detection_yunet_2023mar.onnx), through onnxruntime on the CPU. Each face is cut
out (a square 1.6x the detector's face box), turned upright by the tilt found last time, scaled to
the model's 640 px and searched; the angle between the two eyes it finds is added on. YuNet reads
the eyes best on a nearly upright face, so turning it upright first matters: on a photo turned by
known angles it was within 5 degrees up to 40 degrees of tilt (two passes from upright), where one
pass read 40 degrees as ~24. ~5.5 ms per pass per face.
"""
from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np

MODEL = Path(__file__).resolve().parent.parent / "models" / "face" / "face_detection_yunet_2023mar.onnx"
S = 640           # the model's input size
CROP = 1.6        # crop side, times the face box's longer side
MIN_SCORE = 0.6


def available() -> bool:
    return MODEL.exists()


class EyeFinder:
    """find(frame, rect) for one face; not thread-safe (one per monitor thread)."""

    def __init__(self):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        self._sess = ort.InferenceSession(str(MODEL), so, providers=["CPUExecutionProvider"])
        self._input = self._sess.get_inputs()[0].name
        self._names = [o.name for o in self._sess.get_outputs()]

    def _detect(self, img: np.ndarray):
        """(score, [(x, y) x 5 landmarks]) of the best face in a 640x640 BGR image, or None.
        Landmarks: the person's right eye, left eye, nose, mouth corners."""
        blob = img.transpose(2, 0, 1)[None].astype(np.float32)
        outs = dict(zip(self._names, self._sess.run(None, {self._input: blob})))
        best = None
        for s in (8, 16, 32):  # decoded as OpenCV's FaceDetectorYN does
            cols = S // s
            score = np.sqrt(np.clip(outs[f"cls_{s}"].reshape(-1), 0, 1)
                            * np.clip(outs[f"obj_{s}"].reshape(-1), 0, 1))
            i = int(np.argmax(score))
            if best is None or score[i] > best[0]:
                r, c = divmod(i, cols)
                k = outs[f"kps_{s}"].reshape(-1, 10)[i]
                best = (float(score[i]), [((k[2 * n] + c) * s, (k[2 * n + 1] + r) * s) for n in range(5)])
        return best if best and best[0] >= MIN_SCORE else None

    def find(self, frame: np.ndarray, rect, tilt: float | None = None) -> dict | None:
        """Eyes of the face in rect (x, y, w, h). tilt: the angle found last time (one pass from
        there), or None (two passes from upright). Returns {"angle": degrees, counter-clockwise
        on screen, "centre": (x, y) between the eyes, "dist": px between them} or None."""
        x, y, w, h = rect
        cx, cy = x + w / 2, y + h / 2
        scale = S / (CROP * max(w, h))
        angle = 0.0 if tilt is None else float(tilt)
        found = None
        for _ in range(2 if tilt is None else 1):
            M = cv2.getRotationMatrix2D((cx, cy), -angle, scale)  # turns the face upright
            M[0, 2] += S / 2 - cx
            M[1, 2] += S / 2 - cy
            crop = cv2.warpAffine(frame, M, (S, S), flags=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
            got = self._detect(crop)
            if got is None:
                return None
            (rx, ry), (lx, ly) = got[1][0], got[1][1]
            rest = -math.degrees(math.atan2(ly - ry, lx - rx))
            rest = (rest + 90) % 180 - 90  # a profile can swap them; a bar has no direction
            angle += rest
            inv = cv2.invertAffineTransform(M)
            mid = inv @ np.array([(rx + lx) / 2, (ry + ly) / 2, 1.0])
            found = {"angle": (angle + 90) % 180 - 90, "centre": (float(mid[0]), float(mid[1])),
                     "dist": math.hypot(lx - rx, ly - ry) / scale}
        return found


def bar(centre, angle: float, dist: float, face_w: int, face_h: int):
    """Corners (4 x 2 float32) of an eye bar through `centre` at `angle` (degrees,
    counter-clockwise on screen): wide enough for both eyes and a bit beyond."""
    length = max(2.6 * dist, 0.9 * face_w)
    thick = max(0.75 * dist, 0.2 * face_h)
    a = math.radians(angle)
    u = np.array([math.cos(a), -math.sin(a)]) * length / 2  # along the eyes (screen y is down)
    n = np.array([math.sin(a), math.cos(a)]) * thick / 2
    c = np.array(centre)
    return np.array([c - u - n, c + u - n, c + u + n, c - u + n], np.float32)
