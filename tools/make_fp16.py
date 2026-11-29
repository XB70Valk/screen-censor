"""Make half-precision (FP16) copies of the HotScreen models, which the censor uses on the graphics
card instead of the FP32 files when they exist (~35% faster per scan, same detections).

    .venv\\Scripts\\python tools\\make_fp16.py

Needs the `onnx` and `onnxconverter-common` packages (pip install onnx onnxconverter-common).
Inputs and outputs stay FP32, so nothing else changes. Writes <name>-fp16.onnx next to each
<name>-fp32.onnx in models\\hotscreen; delete them to go back to FP32.
"""
import warnings
from pathlib import Path

import onnx
from onnxconverter_common import float16

folder = Path(__file__).resolve().parent.parent / "models" / "hotscreen"
warnings.filterwarnings("ignore", module="onnxconverter_common")  # tiny weights rounded: harmless
for src in sorted(folder.glob("*-fp32.onnx")):
    dst = src.with_name(src.name.replace("-fp32.onnx", "-fp16.onnx"))
    onnx.save(float16.convert_float_to_float16(onnx.load(str(src)), keep_io_types=True), str(dst))
    print(f"{dst.name}: {dst.stat().st_size / 1e6:.1f} MB")
