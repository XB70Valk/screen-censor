# What gets censored

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Settings you'll most likely change (`config.toml`)](#settings-youll-most-likely-change-configtoml)
- [Strictness and scan](#strictness-and-scan)
- [Choosing what's censored](#choosing-whats-censored)
- [Detection models](#detection-models)
- [Precision: zoom check, confirmation, per-part scores](#precision-zoom-check-confirmation-per-part-scores)
- [Detection settings: what was measured](#detection-settings-what-was-measured)

## Settings you'll most likely change (`config.toml`)

- `[capture] monitor`: `"all"` (default) = every monitor, `0` = primary only, or a number from the
  startup list.
- `[nsfw] never_censor` / `always_censor`: switch single parts off or on (see [Choosing what's
  censored](#choosing-whats-censored); easiest in the tray menu).
- `[nsfw] labels`: the detector's own list of what gets censored. All 18 labels:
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

### Choosing what's censored

Tray > **What to censor** has a tick for each part. A tick means it's being censored now; click it to
switch that part off or on. It works at once and is remembered, whatever the strictness level, also while
escalation raises it. Everything you haven't clicked follows the strictness level.

| Tick | Name in `config.toml` / the API |
|---|---|
| Bare breasts | `breasts` |
| Female genitals | `female_genitals` |
| Male genitals | `male_genitals` |
| Bare butts | `butts` |
| Anus | `anus` |
| Breasts in a bra, swimwear or clothes | `covered_breasts` |
| Crotch in underwear or swimwear | `covered_genitals` |
| Butts in clothes | `covered_butts` |
| Bare belly | `belly` |
| Bare male chest | `male_chest` |
| Bare armpits | `armpits` |
| Bare feet | `feet` |

In the file, parts switched off are in `[nsfw] never_censor`, ones switched on at a level that doesn't
include them in `always_censor` (a part in both is censored). The settings guard puts back an edit of
the file that switches a part off; use the tray.

- **The detector can mix up neighbours.** It sometimes takes genitals seen from behind for a butt, for
  example. With one of the two switched off, such a mistake stays uncovered.
- **A censor next to it can still reach over** a part that's switched off, at the bigger box sizes. Only the
  belly is cut out (below).
- Switching a part off takes effect once its censor's hold time is over (up to 1.2 s).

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
| **`hotscreen`** (default) | HotScreen real+anime, YOLO11 small at 640 px | ~4 ms | 15 tiles (more on wide screens), ~4 ms each, over and over |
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
are: `fast` = whole screen only; `balanced` = + 8 tiles every 0.6 s (1.2 s on a monitor that never
stops changing); `thorough` = + 15 tiles over and over while the screen changes (about 10 times a
second at most; it used to be every 0.4 s). Tiles where something new just appeared are looked at
straight away, in both modes that use them. In a small video window, running the pass over and over
raised the parts covered from 91.2% to 94.5%, for more graphics-card use and ~1 ms slower reactions
with four busy monitors.

**Screen-shaped pass (NudeNet).** `[nsfw] wide_scan = true` (default) runs NudeNet's whole-screen
pass at 416x256 instead of squeezing a 16:9 screen into a padded 320x320 square: the same GPU work,
1.7x the pixels on screen content. Fixed-size models (HotScreen) ignore it. NudeNet's output is
still identical to stock NudeNet on the square scans (`tools\verify_detector.py`).

The models are in `models\hotscreen\` (downloaded from Hugging Face, with their licence and label
list). If they're missing, the app says so and uses NudeNet.

**Other models tried (December 2026).** HotScreen's small model is the largest HotScreen
publishes. On the offline scoreboard below, NudeNet 640m caught fewer clothed butts on photos a
person labelled (10 of 28 against HotScreen's 17), far fewer small images, and took about three
times as long per scan; its boxes were a little tighter. EraX-NSFW (YOLO11 medium, Apache-2.0) has
no classes for butts or clothed parts, so it can't replace HotScreen, and it called 6 of 46
clothed test photos a sex act. Pakaho-q1's YOLO26s (v3, AGPL-3.0) is as fast as
HotScreen but caught fewer exposed parts (520 against 596 of 823), on video under half of the male
genitals; beside HotScreen it caught more clothed butts (106 against 91 of 140) and covered twice
as many ordinary photos by mistake (EXPERIMENTS.md, Phase 5). None of them is used.

## Precision: zoom check, confirmation, per-part scores

**Zoom check** (`[nsfw] zoom_check = true`, `censor\zoom.py`). The whole-screen scan sees a
1920-pixel-wide monitor squeezed into 640 pixels, so a small part of the picture is judged from a
third of its detail. Every find is looked at again on a full-resolution crop around it (5x its
size, so the model sees the body around it) and, unless it's a sure thing, on the same crop
mirrored:

- **Sure finds** (score 0.6 or more) are censored straight away, as fast as before; the zoomed
  look only fits their box tighter. They're never dropped.
- **Borderline finds**, from 60% of the usual score up, are kept only if the two zoomed views
  agree: their average score must reach the usual score. So something just under the usual score
  can be caught, and something over it that the sharper views don't back up is dropped.
- **Boxes** are the zoomed views' boxes averaged: tighter, and steadier from scan to scan.
- **More of the same part** that both zoomed views find (a second breast next to the first) is
  added. A *different* part turning up only in the zoomed crop isn't: those were made up.
- **Big finds** (at least 32 pixels across in their own scan's shrunk picture, 96 on a 1920-pixel
  screen) that reach the usual score are never dropped either: the zoomed views can only add to
  them. The crop loses the rest of the body around a big find, and dropping those lost real ones.

Each zoomed look takes ~3.5 ms on an RTX 3060 (~9 ms before the scan's picture went to the card as
bytes, see [How it works](how-it-works.md#reaction-time)); a scan always gets 6, and more (up to
40) as long as nothing new on the screen is waiting to be scanned, and only when it found something.
Finds that aren't censored yet are looked at first. A scan and its first 6 looks keep the graphics card
together: other work (the small-content scan's tiles, the exact shape's outlines) waits for them, up to
50 ms, instead of slipping into the gaps between the runs (each gap could otherwise hold the scan up by
a whole MobileSAM run, ~60 ms); after those they take turns. A scan's sure finds are censored before its
zoomed looks begin, and the others as soon as each is confirmed; these quick results only add new boxes,
and boxes already censored keep their place until the fitted result, so they don't hop between the two. On the offline scoreboard (47 test images - 7 explicit screenshots, the rest clothed
photos - each at 4 sizes and 2 positions on a 1920x1080 screen; exposed parts plus clothed butts,
covered breasts and covered crotches):

| | Parts caught | Small (140 px) | Exposed breasts | Exposed butts | Genitals | Stray censors | Box fit (IoU) |
|---|---|---|---|---|---|---|---|
| Without zoom check | 272 / 440 (62%) | 30 / 110 | 30 / 40 | 28 / 64 | 50 / 112 | 91 | 0.84 |
| **With zoom check** | **325 / 440 (74%)** | **52 / 110** | **40 / 40** | **44 / 64** | **66 / 112** | **76** | **0.88** |
| Same test today | 361 / 440 (82%) | 64 / 110 | 40 / 40 | 54 / 64 | 74 / 112 | 113 | 0.88 |

**Confirmation** (`[nsfw] confirm_weak = true`). A weak new find (score under 0.6) is censored
only once two scans in a row see it, so a one-frame mistake never flashes a censor. The second scan
runs straight away; a find next to a censor that's already shown counts at once, so a censor never
blinks off.

**Per-part scores** (`[nsfw] part_scores`). By default one score applies to every body part (per
scan: whole screen, tiles, small tiles). `part_scores = { BUTTOCKS_EXPOSED = [0.30, 0.45, 0.55] }`
gives a part its own. `tools\tune_parts.py` suggests them from your own test images
(`test_images\yours`, numbers only): per part, the highest score that still catches 95% of what's
really there. It needs at least 10 examples of a part; clothed butts keep their own,
person-labelled `clothed_butt_scores`.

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
