# Licences

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

## Licences

**This project** is licensed under the GNU Affero General Public License v3.0 (`LICENSE`), as the
AGPL-3.0 detectors it builds on require.

| Component | Licence |
|---|---|
| NudeNet (code, `320n.onnx`, `640m.onnx`) | AGPL-3.0 (its PyPI metadata says MIT, but the licence files it ships are AGPL-3.0) |
| HotScreen models (`models\hotscreen\`, Perfectfox256 on Hugging Face) | AGPL-3.0 (`models\hotscreen\LICENSE`), fine-tuned from Ultralytics YOLO11 (AGPL-3.0) |
| U²-Net human segmentation, MobileSAM, Segment Anything decoder (`models\segment\`, from rembg's releases) | Apache-2.0 |
| YuNet face landmarks (`models\face\`, OpenCV model zoo) | MIT (`models\face\LICENSE`) |
| pycaw, comtypes | MIT |
| onnx (Apache-2.0), onnxconverter-common (MIT) | only used by `tools\make_fp16.py` |
| psutil | BSD-3-Clause |
| ONNX Runtime DirectML build | MIT |
| RapidOCR + PaddleOCR models | Apache-2.0 |
| ONNX Runtime | MIT |
| mss | MIT |
| windows-capture | MIT |
| OpenCV | Apache-2.0 |
| PySide6 (Qt) | LGPL-3.0 |

For private use on your own PC, none of these impose obligations. AGPL-3.0 only matters if you
distribute this tool or run it as a network service; then you must share your source under AGPL.
