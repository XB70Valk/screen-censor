"""Make the exact shape's fast outline model: MobileSAM re-exported for 512-px input, its encoder
in half precision (models\\segment\\mobile_sam_512.encoder-fp16.onnx + mobile_sam_512.decoder.onnx).
Optional: without them the exact shape uses rembg's 1024-px MobileSAM, ~4x slower (docs/look.md >
Exact shape).

    python tools\\export_mobile_sam.py C:\\path\\to\\mobile_sam.pt

Needs mobile_sam.pt (40.7 MB, github.com/ChaoningZhang/MobileSAM, weights/, Apache-2.0) and, in a
separate Python environment, torch (CPU is enough), ultralytics, onnx and onnxconverter-common - not
in the censor's own .venv: torch is large and the censor doesn't need it.
"""
import sys
import warnings
from pathlib import Path

import onnx
import torch
import torch.nn as nn
from onnxconverter_common import float16
from ultralytics.models.sam.build import build_mobile_sam

SIZE = 512
out = Path(__file__).resolve().parent.parent / "models" / "segment"
state = torch.load(sys.argv[1], map_location="cpu", weights_only=True)
sam = build_mobile_sam()
missing, _ = sam.load_state_dict(state, strict=False)
if missing:
    raise SystemExit(f"not a MobileSAM checkpoint (missing {missing[:3]})")
sam.eval()
sam.image_encoder.set_imgsz([SIZE, SIZE])
E = SIZE // 16  # embedding grid: 32x32
pe = sam.prompt_encoder
pe.image_embedding_size, pe.input_image_size = (E, E), (SIZE, SIZE)


class Encoder(nn.Module):
    """(1, 3, 512, 512) normalised RGB, padded below / right -> (1, 256, 32, 32)."""

    def __init__(self):
        super().__init__()
        self.enc = sam.image_encoder

    def forward(self, image):
        return self.enc(image)


class Decoder(nn.Module):
    """Points in 512-px input coordinates, labels as SAM's ONNX export (2 / 3 box corners, 1 a
    point on the thing, -1 padding) -> the single-mask output's logits (1, 1, 128, 128) and score."""

    def __init__(self):
        super().__init__()
        self.pe, self.md = pe, sam.mask_decoder

    def forward(self, emb, coords, labels):
        p = self.pe.pe_layer._pe_encoding((coords + 0.5) / SIZE)
        lab = labels.unsqueeze(-1).expand_as(p)
        p = p * (lab != -1) + self.pe.not_a_point_embed.weight * (lab == -1)
        for i in range(4):
            p = p + self.pe.point_embeddings[i].weight * (lab == i)
        dense = self.pe.no_mask_embed.weight.reshape(1, -1, 1, 1).expand(1, -1, E, E)
        masks, iou = self.md.predict_masks(emb, self.pe.get_dense_pe(), p, dense)
        return masks[:, :1], iou[:, :1]


warnings.filterwarnings("ignore")
with torch.no_grad():
    x = torch.zeros(1, 3, SIZE, SIZE)
    emb = Encoder()(x)
    tmp = out / "mobile_sam_512.encoder.tmp.onnx"
    torch.onnx.export(Encoder(), (x,), str(tmp), input_names=["image"], output_names=["emb"],
                      opset_version=17, dynamo=False)
    coords = torch.tensor([[[10.0, 10.0], [200.0, 300.0], [105.0, 155.0], [0.0, 0.0]]])
    labels = torch.tensor([[2.0, 3.0, 1.0, -1.0]])
    torch.onnx.export(Decoder(), (emb, coords, labels), str(out / "mobile_sam_512.decoder.onnx"),
                      input_names=["emb", "coords", "labels"], output_names=["masks", "iou"],
                      opset_version=17, dynamo=False)
# half precision: ~8 ms instead of ~15 on an RTX 3060 (DirectML), the same outlines
onnx.save(float16.convert_float_to_float16(onnx.load(str(tmp)), keep_io_types=True),
          str(out / "mobile_sam_512.encoder-fp16.onnx"))
tmp.unlink()
for name in ("mobile_sam_512.encoder-fp16.onnx", "mobile_sam_512.decoder.onnx"):
    print(f"{name}: {(out / name).stat().st_size / 1e6:.1f} MB")
