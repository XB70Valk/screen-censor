# What gets censored

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Settings you'll most likely change (`config.toml`)](#settings-youll-most-likely-change-configtoml)
- [Strictness and scan](#strictness-and-scan)
- [Detection models](#detection-models)
- [Detection settings: what was measured](#detection-settings-what-was-measured)

## Settings you'll most likely change (`config.toml`)

- `[capture] monitor`: `"all"` (default) = every monitor, `0` = primary only, or a number from the
  startup list.
- `[nsfw] labels`: what gets censored. All 18 labels:
  `FEMALE_BREAST_EXPOSED`, `FEMALE_GENITALIA_EXPOSED`, `MALE_GENITALIA_EXPOSED`, `BUTTOCKS_EXPOSED`,
  `ANUS_EXPOSED`, `MALE_BREAST_EXPOSED`, `BELLY_EXPOSED`, `ARMPITS_EXPOSED`, `FEET_EXPOSED`,
  `FEMALE_BREAST_COVERED`, `FEMALE_GENITALIA_COVERED`, `BUTTOCKS_COVERED`, `ANUS_COVERED`,
  `BELLY_COVERED`, `ARMPITS_COVERED`, `FEET_COVERED`, `FACE_FEMALE`, `FACE_MALE`.
- `[nsfw] strictness` and `[nsfw] scan`: see below. Individual settings such as `min_score`,
  `labels` and `pad_ratio` can still be set explicitly; they override the preset.
- `[overlay] style` / `strength`, and `box_size` (how far past the detected area the censor reaches).

## Strictness and scan

**`strictness`** decides what gets censored, how sure the detector must be, and how big the boxes
are. The score needed depends on which scan found something (whole screen / 8 tiles / small-image
tiles). Choices made in the tray menu are saved to `config.toml`.

| Level | Censors | Score needed | Box padding | Merge | Hold |
|---|---|---|---|---|---|
| 1 `minimal` | exposed genitals only | 0.50 / 0.60 / 0.70 | 8 px | no | 0.3 s |
| 2 `low` | exposed nudity | 0.45 / 0.55 / 0.65 | 10 px + 5% | no | 0.4 s |
| 3 `normal` | exposed nudity | 0.40 / 0.50 / 0.60 | 12 px + 10% | no | 0.5 s |
| **4 `strict`** (default) | exposed nudity | 0.25 / 0.40 / 0.50 | 12 px + 25% | yes | 0.8 s |
| 5 `very_strict` | + underwear / lingerie / swimwear | 0.25 / 0.40 / 0.50 | 14 px + 30% | yes | 1.0 s |
| 6 `max` | + bare belly, bare male chest | 0.20 / 0.30 / 0.40 | 16 px + 40% | yes | 1.2 s |
Levels 5–6 also censor clothed people. That's what they're for, and it also means they'll censor
ordinary videos.

### Never censor the belly

`[nsfw] show_belly = true` (also tray > Never censor the belly, and the API's `show_belly`) keeps
the belly visible:

- Bare-belly detections are never censored, even at `max` or while escalation raises strictness.
- The belly the detector finds is cut out of the censor shapes around it, with a soft oval edge:
  the curves of the chest and crotch censors (and the melted join between them) no longer reach
  over it. Everything that was detected stays fully covered; only what the shapes added around it
  is cut. It's tracked like the censored areas, so it moves with the picture.
- A clothed-butt hit sitting on a belly the detector is surer of is taken to be the belly.

On the beach photo (bikini top and bottom censored, the belly between), the share of the belly
covered went from 60% to 7% at box size `normal`, 30% -> 3% at `smaller`, 17% -> 5% at `snug`
and 6% -> 3% at `barely`; live, 1% median. Not with the `box` shape, whose boxes are all
detection (at `normal` / `smaller` their padding can still reach the belly's edge).

### Clothed butts

`[nsfw] clothed_butts = true` (also in the tray menu, and the API's `clothed_butts`) censors butts
in clothing (jeans, leggings, yoga pants, shorts, cycling shorts, short skirts) on top of whatever
the strictness level censors. It's NudeNet's `BUTTOCKS_COVERED` label with its own scores,
`clothed_butt_scores = [0.25, 0.40, 0.45]` (whole screen / tiles / small tiles; a level that is
already stricter, like `max`, keeps its own). It's exempt from the cross-scale check: the coarse
scans almost never see a clothed butt the tiles found, so the check only threw real ones away.

**How well it works** was measured on 30 openly licensed stock photos (14 rear views in jeans,
leggings, shorts, skirts; 16 without a clothed butt: front views in shorts and jeans, dresses, a
burkini, jeans on a hanger), each at 5 sizes and 2 positions on a 2560x1440 screen:

| Scores (tiles / small tiles) | Clothed butts caught, per single frame | False alarms |
|---|---|---|
| 0.35 / 0.35 | 54% | 9% |
| **0.40 / 0.45** (default) | **48%** | **4%**, nearly all on tight lycra cycling shorts seen from the front |
| 0.45 / 0.50 | 45% | 3% |
| with the cross-scale check (old behaviour) | 34% | 3% |

- Rear views in leggings, jeans and cycling shorts are caught best (0.5–0.76). 5 of the 14 photos
  aren't recognised at any size: a side view, a close-up of a waistband, a short skirt, a close-up
  of denim shorts, shorts at the very edge of the picture. The model simply doesn't see those.
- In video it does better than the per-frame number: a butt is usually visible for many frames,
  boxes are held for 0.8 s and follow the picture in between.
- The bigger `640m` model was tried too: no better for clothed butts (it lost the yoga class and
  the cycling shorts, and had more false alarms), at several times the GPU cost.

To catch more at the cost of more mistakes, lower the scores in `config.toml`, e.g.
`clothed_butt_scores = [0.25, 0.35, 0.35]`. To check a folder of your own images (only numbers are
printed; images are never shown or saved):

```powershell
.venv\Scripts\python tools\eval_folder.py test_images\yours
```

File names starting `butt_` (or files in a `clothed_butt` subfolder) should be caught, `no_`
should not. `test_images\clothed_butts\CREDITS.txt` lists each stock photo's source and licence.
`test_images` is ignored by git.

## Detection models

`[nsfw] model` (also tray > Detector, and the API's `model`) picks the detector:

| Model | What it is | Per changed frame | Small-image pass |
|---|---|---|---|
| **`hotscreen`** (default) | HotScreen real+anime, YOLO11 small at 640 px | 11 ms | 15–18 tiles, ~170 ms every 0.4 s |
| `hotscreen-nano` | the same, nano | 8 ms | lighter |
| `nudenet` | NudeNet 320n, the original | 22 ms (whole screen + 8 tiles) | 45 tiles, ~110 ms every 0.4 s |
| `nudenet-640` | NudeNet 640m (`models\640m.onnx`) | slower | |

Or the path of another YOLO-style `.onnx`: its label names are read from the file (NudeNet's
spellings are used everywhere), its fixed input size is respected, and it gets Ultralytics'
preprocessing (RGB, grey letterbox) unless it's one of NudeNet's own models.

HotScreen (Perfectfox256/hotscreen-detection-models) is on Hugging Face under
AGPL-3.0, like NudeNet, and trained on both real photos and anime. Compared through the app's real
decisions on the test photos (every photo at 5 sizes and 2 positions on a 2560x1440 screen;
strict, clothed butts on):

| | Clothed butts caught | False alarms | Private test photos censored | Smallest thumbnail caught |
|---|---|---|---|---|
| NudeNet 320n | 67 / 140 | 8 / 160 | 55 / 80 | 110 px (90 px: 1 in 4) |
| NudeNet 320n + screen-shaped pass | 69 / 140 | 9 / 160 | 60 / 80 | |
| **HotScreen small** | **82 / 140** | **9 / 160** | **79 / 80** | **90 px** (thorough) |
| HotScreen nano | 80 / 140 | 14 / 160 | 80 / 80 | |

HotScreen takes one image at a time at 640x640, so it doesn't batch tiles like NudeNet. Its whole
screen at 640 already sees about as much as NudeNet's 8 tiles, so with HotScreen the scan presets
are: `fast` = whole screen only; `balanced` = + 8 tiles every 0.6 s; `thorough` = + 15–18 tiles
every 0.4 s. Over a second of video that's ~0.38 s of GPU time against NudeNet's ~0.47 s.

**Screen-shaped pass (NudeNet).** `[nsfw] wide_scan = true` (default) runs NudeNet's whole-screen
pass at 416x256 instead of squeezing a 16:9 screen into a padded 320x320 square: the same GPU work,
1.7x the pixels on screen content. Fixed-size models (HotScreen) ignore it. NudeNet's output is
still identical to stock NudeNet on the square scans (`tools\verify_detector.py`).

The models are in `models\hotscreen\` (downloaded from Hugging Face, with their licence and label
list). If they're missing, the app says so and uses NudeNet.

## Detection settings: what was measured

These were measured on this PC (i7-13700K, RTX 3060, 4 monitors) with a game using the GPU at 99%.
"Smallest caught" means the beach test photo, shrunk onto a 1920×1080 screen, still had its
test-mode regions found at score ≥ 0.40.

| `model` / `tile_rows` | Smallest caught | RTX, all 4 monitors | CPU, all 4 monitors |
|---|---|---|---|
| 320n / 0 (whole screen) | full-screen only | — | 10 fps, ~15 ms |
| **320n / 2 (default)** | **240 px tall** | **10 fps, ~30 ms** | 7.5 fps, ~100 ms |
| 640m @640 / 0 | 540 px tall | 10 fps, ~32 ms | ~3 fps, ~190 ms |
| 640m @640 / 1 | 360 px tall | — | too slow |

Tiling the small model beat the big model on small content, so it's the default. The big model is
still an option for testing.

**GPU notes**

- `gpu_device = "auto"` picks the card with the most video memory, which is your RTX.
  `python -m censor.gpu` lists the cards. On this PC, 1 is the Intel UHD 770, which was slower than
  the CPU here.
- Only one monitor's detection runs on a card at a time. Without that, several threads hitting the
  card at once while a game was using it crashed with error `80004005`.
- If detection fails on the GPU, that monitor prints `switching this monitor to CPU` and keeps
  censoring.
- The censor's GPU work competes with games. If a game stutters, set `use_gpu = false`; the CPU
  still manages about 7.5 fps on all 4 monitors.

**Checking it's right:** `tools\verify_detector.py <photo>` confirms that this app's faster detector
gives exactly the same boxes as stock NudeNet. `tools\debug_screen.py` shows what each setting finds
on your screens right now.
