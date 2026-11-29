"""Download the models screen-censor uses (they're too big for the repository, and have their own
licences). Safe to run again: files already there (right size) are skipped.

    .venv\\Scripts\\python tools\\get_models.py            (the ones in use: HotScreen, outlines, YuNet)
    .venv\\Scripts\\python tools\\get_models.py --all      (also NudeNet 640m and HotScreen nano)

Then optionally make the faster half-precision copies of the HotScreen models for the graphics card:
    .venv\\Scripts\\python -m pip install onnx onnxconverter-common
    .venv\\Scripts\\python tools\\make_fp16.py

Sources and licences:
  HotScreen (Perfectfox256 on Hugging Face) ............ AGPL-3.0
  U2-Net human segmentation, MobileSAM, SAM decoder (rembg's releases) ... Apache-2.0
  YuNet face landmarks (OpenCV model zoo) .............. MIT
  NudeNet 640m (notAI-tech/NudeNet releases) ........... AGPL-3.0
"""
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "models"
HS = "https://huggingface.co/Perfectfox256/hotscreen-detection-models/resolve/main/yolo-07-2025/"
REMBG = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/"
MODELS = [  # (path under models\, url, size in bytes, only with --all)
    ("hotscreen/hs-real-anime-y11s-640-fp32.onnx", HS + "hs-real-anime-y11s-640-fp32.onnx", 37930666, False),
    ("hotscreen/hs-real-anime-y11n-640-fp32.onnx", HS + "hs-real-anime-y11n-640-fp32.onnx", 10595556, True),
    ("segment/u2net_human_seg.onnx", REMBG + "u2net_human_seg.onnx", 175997641, False),
    ("segment/mobile_sam.encoder.onnx", REMBG + "mobile_sam.encoder.onnx", 28157098, False),
    ("segment/sam_vit_h_4b8939.decoder.onnx", REMBG + "sam_vit_h_4b8939.decoder.onnx", 16500630, False),
    ("face/face_detection_yunet_2023mar.onnx",
     "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
     232589, False),
    ("640m.onnx", "https://api.github.com/repos/notAI-tech/NudeNet/releases/assets/176832019", 103538690, True),
]


def main() -> int:
    every = "--all" in sys.argv
    failed = 0
    for rel, url, size, optional in MODELS:
        if optional and not every:
            continue
        dest = ROOT / rel
        if dest.exists() and dest.stat().st_size == size:
            print(f"have  {rel}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"get   {rel} ({size / 1e6:.1f} MB) ...", flush=True)
        req = urllib.request.Request(url, headers={"Accept": "application/octet-stream",
                                                   "User-Agent": "screen-censor-get-models"})
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            with urllib.request.urlopen(req, timeout=60) as r, tmp.open("wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            if tmp.stat().st_size != size:
                raise ValueError(f"got {tmp.stat().st_size} bytes, expected {size}")
            tmp.replace(dest)
        except Exception as e:
            tmp.unlink(missing_ok=True)
            print(f"      failed: {e}")
            failed += 1
    print("done" if not failed else f"{failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
