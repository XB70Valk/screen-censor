"""On-screen text finder using RapidOCR (PaddleOCR models on ONNX Runtime)."""
from __future__ import annotations

import numpy as np
from rapidocr_onnxruntime import RapidOCR


class TextFinder:
    def __init__(self, words: list[str], threads: int = 4):
        # use_cls=False skips the upside-down-text classifier (~30% faster; screens are upright).
        # Capping threads is ~2x faster on hybrid P/E-core CPUs and avoids starving the detector.
        self.engine = RapidOCR(use_cls=False, intra_op_num_threads=max(1, int(threads)))
        self.words = [w.lower() for w in words if w.strip()]

    def read_all(self, bgr: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        """Every text line found: (text, confidence, (x, y, w, h))."""
        result, _ = self.engine(bgr)
        lines = []
        for box, text, score in result or []:
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            x0, y0 = int(min(xs)), int(min(ys))
            lines.append((text, float(score), (x0, y0, int(max(xs)) - x0, int(max(ys)) - y0)))
        return lines

    def is_blocked(self, text: str) -> bool:
        low = text.lower()
        return any(w in low for w in self.words)

    def find(self, bgr: np.ndarray) -> list[tuple[int, int, int, int]]:
        """Boxes of text lines that contain a blocked word."""
        return [rect for text, _, rect in self.read_all(bgr) if self.is_blocked(text)]
