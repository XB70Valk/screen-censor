# screen-censor: real-time NSFW screen censor and porn blocker for Windows

**screen-censor** is a free, open-source NSFW filter for Windows that detects nudity anywhere on your
screen and blurs, pixelates or blacks it out live - in browsers, videos, games and apps, on every
monitor. It runs entirely on your own PC with GPU-accelerated AI detection and sends nothing anywhere.

**[Download the latest release](https://github.com/XB70Valk/screen-censor/releases/latest)** - extract it
and double-click `install.bat` ([install steps](#install)).

**Features**

- **Real-time nudity detection** on the whole screen and every monitor, following moving video smoothly
- **Censor styles**: pixelate, blur, frosted glass, black bar, solid colour, plus "tease" styles
  (veil, blinds, mesh, pulse, spotlight); rounded or body-shaped censor outlines
- **Adjustable strictness** from exposed nudity only up to lingerie, swimwear and clothed butts
- **Porn blocker**: raises strictness while porn sites, NSFW videos or NSFW text are on screen, and can
  block ~77,000 porn domains
- **Hide faces** (blur, pixelate, eye bar that follows head tilt, smiley) while NSFW content is shown
- **Allowlist** for games, apps and sites that should never be censored
- **Screenshots and recordings show the censor** too (Print Screen, Snipping Tool, OBS)
- **Self-control and accountability**: tamper log, config file guard, keeper that restarts it, and an
  accountability report
- **HTTP control API** so other programs can drive it
- **Fast**: NudeNet / HotScreen models on the GPU through ONNX Runtime + DirectML (~15 ms a scan)

It is built only from open components (see [Licences](#licences)). It is not a
copy or modification of any other product.

## How it works

```
 screen grab ─▶ changed? ─no─▶ reuse last result (costs ~nothing)
 (DXGI dup. /    │yes
  graphics       ├─▶ scan thread: cut into tiles ─▶ NudeNet (ONNX, RTX via DirectML) ─┐
  capture)       │   (up to 30x/s, 15x/s on non-stop video)                           │
                 │                                                                    ▼
                 └─▶ follow the censored areas with the moving picture ─▶ pad + hold ─▶ censor ─▶ overlay
                     (up to 60x/s, optical flow; scan results are moved to "now" too)    style
 mss grab ─▶ RapidOCR text finder (about once per second) ──────────────────────────────┘
```

| Part | File | Notes |
|---|---|---|
| Capture | `censor/capture.py` | DXGI desktop duplication (`windows-capture`), which reports unchanged frames; Windows Graphics Capture for HDR monitors and wherever duplication can't open a monitor (checked to show the same picture); `mss` as a fallback |
| Following | `censor/tracking.py` | moves censored areas with the picture between scans (optical flow), so boxes keep up with video |
| NSFW detection | `censor/detector.py` | HotScreen YOLO11 (default) or NudeNet models, tiled; GPU with automatic CPU fallback (see [Detection models](#detection-models)) |
| GPU choice | `censor/gpu.py` | lists graphics adapters; `python -m censor.gpu` |
| Text detection | `censor/ocr.py` | RapidOCR (PaddleOCR models); a line containing a blocked word is censored |
| Decision logic | `censor/worker.py`, `censor/decide.py`, `censor/regions.py` | label list, per-scan scores, cross-scale check, padding, merging, hold time |
| Allowlist | `censor/windows.py` | skips boxes where an allowed app's window (or allowed site's tab) is what's visible |
| Effects | `censor/effects.py` | every censor style (pixelate, blur, bars, tease styles...) |
| Spotlight | `censor/spotlight.py` | the spotlight tease: the whole monitor hidden but one window that moves around what's censored |
| Shapes | `censor/shapes.py` | rounded outlines that always fully cover each area, plain boxes, or "body" (follows the person's outline) |
| Body outlines | `censor/segment.py` | outline models for the body shape (U²-Net person / MobileSAM object), run a few times a second in the background |
| Sound | `censor/audio.py` | mutes an app's sound while something in its window is censored |
| Watchdog | `censor/watchdog.py` | starts screen-censor again if it's ended without Quit |
| Escalation | `censor/escalate.py` | max strictness while a porn website or NSFW-titled video is open, logged |
| Overlay | `censor/overlay.py` | topmost, click-through, transparent window with `WDA_EXCLUDEFROMCAPTURE`, so the detector never sees its own boxes; also draws the "Blocked" panels |
| Control API | `censor/api.py`, `censor/presence.py` | HTTP control, lock, schedules, uptime/downtime record |
| GPU guard | `censor/guard.py`, `censor/gpu_monitor.py` | gaming mode: GPU load watch, site panels, media-player blocking |
| Network block | `censor/netblock.py`, `admin\*.ps1` | whole-PC hosts-file block while gaming, through the admin helper |
| Settings | `config.toml` | edit it, then restart (most settings also switch instantly from the tray) |

## Install

Needs Windows 10 or 11. A graphics card that supports DirectX 12 makes it fast (otherwise it uses the
processor).

1. **Download it.** Get `screen-censor-vX.Y.zip` from the
   [latest release](https://github.com/XB70Valk/screen-censor/releases/latest), then right-click the
   ZIP > **Extract All...** into a folder that will stay put, e.g. `Documents\screen-censor`.
   (Or `git clone` it.)
2. **Double-click `install.bat`** in that folder. If Windows warns about it ("Windows protected your
   PC"), click **More info** > **Run anyway**. It does everything, asking only a few yes/no questions:
   - installs Python 3.11 if you don't have it (offers to, with winget),
   - sets up its own Python environment and packages (in the folder's `.venv`, nothing system-wide),
   - downloads the detection models (~260 MB) and makes faster copies for the graphics card,
   - creates your settings file (`config.toml`), a desktop shortcut, and starting with Windows,
   - optionally, with admin permission: the keeper and the network block (see below; both "no" by
     default),
   - and starts screen-censor: a red dot appears in the system tray (bottom right).

   The first install takes about 5-10 minutes, mostly downloading.
3. **Use it from the tray icon**: right-click the red dot for every setting. Your settings file opens
   from there too (Open settings).

Running `install.bat` again is safe: it skips what's already done, so it also repairs an install or
finishes one that stopped (e.g. the internet dropped).

<details><summary>Installing by hand instead</summary>

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install --no-deps -r requirements.txt
.venv\Scripts\python tools\get_models.py
.venv\Scripts\python -m pip install onnx onnxconverter-common   # optional: faster models
.venv\Scripts\python tools\make_fp16.py                         # optional: faster models
copy config.example.toml config.toml
.venv\Scripts\python -m censor.background --desktop-shortcut
```

`--no-deps` matters: NudeNet and RapidOCR ask for the CPU-only `onnxruntime`, which would clash with
the GPU build (`onnxruntime-directml`) pinned in `requirements.txt`. The models aren't in the
repository (they're big and have their own licences); `tools\get_models.py --all` also gets NudeNet
640m and HotScreen nano. `config.example.toml` explains every setting; without a `config.toml` the
built-in defaults apply. The API token is generated on first run.

</details>

## Run

**In the background (normal use):** double-click **screen-censor** on your desktop. No window
opens. It runs with the windowless `pythonw.exe`, and a red dot appears in the system tray (look
under the ^ arrow). Right-click the dot for:

| Menu item | What it does |
|---|---|
| Pause | Stop censoring until unticked |
| Test mode | Also censor the harmless test labels (swimsuits) |
| Censor clothed butts | Also censor butts in jeans, leggings, shorts, short skirts, at any strictness (see [Clothed butts](#clothed-butts)). Switches instantly |
| Max strictness while porn sites / videos are open | See [Escalation](#escalation-porn-sites-and-videos) |
| Mute sound of censored apps | While something in a window is censored, that app is muted (see [Sound](#sound)) |
| GPU guard (gaming mode) | See [GPU guard](#gpu-guard-gaming-mode) |
| Bring back if closed (watchdog) | Start screen-censor again if it's ended without Quit (see [Watchdog](#watchdog)) |
| Strictness ▸ | 6 levels from Minimal to Max (see below). Switches instantly |
| Style ▸ | 10 looks: pixelate, blur, frosted glass, black bar, white, solid colour, "CENSORED" label, TV static, hazard stripes, checkerboard. Switches instantly |
| Intensity ▸ | Lightest / Light / Medium / Heavy / Max: how much of the picture shows through |
| Box size ▸ | Normal / Smaller / Snug / Tight / Barely: how far the censor reaches past what was found (see **Box size** under Strictness and scan). Switches within a second |
| Colour ▸ | For solid, label, stripes and checker |
| Detector ▸ | HotScreen small (default) / HotScreen nano / NudeNet 320n / NudeNet 640m (restarts the monitors for a second) |
| Scan ▸ | Fast / Balanced / Thorough (restarts the monitors for a second) |
| Open settings | `config.toml` in Notepad |
| Restart (apply settings) | Start a fresh copy that reads the edited settings |
| Open log | `logs\censor.log`, everything it would have printed (rotates at 2 MB) |
| Start with Windows | Tick to start automatically when you log in; untick to stop. It adds or removes a shortcut in your Startup folder |
| Quit | Stop it |

Only one copy runs at a time. Starting it again just shows "already running". If the desktop
shortcut is lost: `.venv\Scripts\python -m censor.background --desktop-shortcut`.

**With a console (to watch what it's doing):**

```powershell
.venv\Scripts\python -m censor
```

Ctrl+C in the console also stops it. Every 5 seconds it prints a status line per
monitor, for example `[monitor 4] dxgi, 58 checks/s, 0.2 detections/s @ 25 ms, 0 censored`:
the capture method, how often the screen was looked at, how often it changed enough to run
detection, and how long detection took.

## Testing safely (no explicit material needed)

**1. The overlay works on your setup.** This flashes a magenta box for about 2 seconds:

```powershell
.venv\Scripts\python tools\check_overlay.py
```

Both checks should say PASS. Use `--monitor N` to test another monitor.

**2. The detector, on a harmless photo.** Use a swimsuit, beach or gym photo. `--test-mode` adds the
`*_COVERED` and `BELLY_EXPOSED` labels to the censor list:

```powershell
.venv\Scripts\python tools\test_image.py "C:\path\to\beach.jpg" --test-mode
```

It prints every detection with its label, score and action, and writes
`output\<name>_annotated.png` and `output\<name>_censored.png`.

**3. Live, on screen.** Open the same photo, then start the app in test mode:

```powershell
.venv\Scripts\python -m censor --test-mode
```

Within about 0.1 s the photo is pixelated and the console prints `[monitor N] censoring 3 region(s)`.
Untick **Test mode** in the tray menu (the red dot, possibly under the ^ arrow). The console should
print `clear` and the photo should be left alone, which confirms the real label list isn't
over-triggering. Without test mode, a swimsuit photo is *supposed* to be left alone.

**4. OCR.** Set `[ocr] enabled = true` and `words = ["blocked phrase"]`, start the app, and open a
page or document containing "blocked phrase". That line is censored within about 1–2 s.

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

**How censored areas look** is set by `[overlay] style`, `intensity` and `color`, or from the tray:

| Style | Look |
|---|---|
| `pixelate` | mosaic of the picture underneath |
| `blur` | heavy blur |
| `frosted` | milky frosted glass |
| `black` / `white` | solid black bar / white box |
| `solid` | solid box in `color` |
| `label` | "CENSORED" written on `color` |
| `static` | TV noise |
| `stripes` / `checker` | hazard stripes / checkerboard in `color` |
| **Tease styles** (the picture partly shows through) | |
| `veil` | milky see-through haze: shapes and colours read through, details only faintly |
| `blinds` | bars in `color` with thin slits you can peek through (about 30% of the area visible at light, 9% at max) |
| `mesh` | a net in `color` with little windows onto the picture |
| `pulse` | slowly fades between fully pixelated and almost visible, about every 3 s (never fully clear). Speed, range, or a fixed level: `pulse_period_s`, `pulse_peak`, `pulse_floor`, `pulse_level` in `[overlay]` or through the API |
| `spotlight` | the whole monitor is blurred, except one round window that keeps moving around what's censored, just missing it, and now and then rests on a face (see [Spotlight](#spotlight)) |

For the tease styles, `intensity` sets how much shows through: `lightest` is nearly all of it,
`max` barely, but still see-through. `pulse` and `spotlight` redraw continuously while they're on
screen; the others only redraw when the picture changes.

`intensity` (`lightest`, `light`, `medium`, `heavy`, `max`) sets the block size relative to the box:
lightest is half of light (finer blocks, more detail shows), light keeps rough shapes, max leaves
nothing recognisable. `color` is black, white, grey, pink, red, blue,
purple, yellow, or any `"#RRGGBB"`. To see them all side by side on a harmless photo:

```powershell
.venv\Scripts\python tools\preview_styles.py "C:\path\to\beach.jpg" --color pink
```

This writes `output\styles_preview.png`, `output\intensity_preview.png` and
`output\tease_preview.png`.

### Spotlight

`style = "spotlight"` (tray > Style > Tease: spotlight) hides a whole monitor while something on it
is censored: everything is blurred except one round window onto the real picture. Monitors with
nothing censored are left alone.

- **How it moves** - `[overlay] spotlight_motion` (also tray > Spotlight moves, and the API):
  - `track` (default): it's only ever on a body part the detector found that isn't censored (a
    face, feet, armpits... one that's clear of what's censored), and stays on it, moving with the
    picture (video, scrolling). After 2-4 s it switches: it jumps quickly (~0.3 s) to another
    body part, or stays if that's the only one. With no such body part on the monitor, the window
    is closed and the whole monitor stays blurred. Slips here are leans: the window leans from
    the body part toward the nearest censored area and back (below). Tested on a photo
    sliding 500 px back and forth at up to 400 px/s: it stayed within 2-3 px of the face; live,
    with a window moving at 300 px/s, within ~30 px (the detector's lag).
  - `orbit`: the old way, below.
- **Orbit.** Around what's censored, just missing it: it glides along the line
  where its see-through part comes within ~10 px of the censored shapes (its soft edge lies over
  them, where they stay fully covered), speeding up and slowing down, and turns back every few
  seconds. Every 5–9 s it goes to a face or other uncensored body part the detector found (if
  it's clear of the censored shapes) and rests there for 1.5–2.5 s. When the picture moves, the path
  and the face move with it.
- **Slips a little into what's censored.** Every 3–6 s, while circling (orbit) or resting on a
  body part (track, where it leans toward the nearest censored area, staying over the part), the window slips into a
  censored area for 1–1.8 s and back out, showing a sliver of it. How far:
  `[overlay] spotlight_slip` (also the API), a share of the window's radius, default `0.15`;
  `0` = never. It can't go deeper than that, even if the window lags behind fast video: the rest
  of each censored shape is drawn over everything, including the window, and blurred far more
  than the rest of the screen (at least 2.5x, unrecognisable even at `lightest`). Measured live at
  0.15: 17% of frames showed some of a censored area, never deeper than 15% of the window's radius
  (about 30 px for a 440 px window). At 0, no censored pixel is ever uncovered.
- **Intensity** sets how blurred the rest of the screen is: `lightest` is soft, `max` leaves only
  colours.
- **Size.** A big window: its radius is 45% of the largest censored area, between 12% and 25% of
  the monitor's height (up to 720 px across on a 1440 px monitor). Where there's no room for it
  beside what's censored, it shrinks to 75% or 55% of that rather than closing; on a face that's
  close to what's censored it's smaller too.
- **Speed.** Worked out at a quarter of the monitor's size and scaled up once: ~8.5 ms per redraw
  for a 2560x1440 monitor in the monitor's own thread, under 1 ms to paint. It redraws 40 times a
  second on a still picture, and on every new frame of video (50-60/s measured).
- `tools\preview_styles.py` shows it at every intensity in `tease_preview.png`.

**Shape.** `[overlay] shape` (also tray > Shape, and the API) decides the outline:

- `rounded` (default): a smooth curve around each area instead of a box. Each detection gets an
  ellipse drawn through its box's four corners, so the curve always contains the whole box and only
  bulges past its sides. It never cuts a corner off. Detections merged into one block (strict and
  up) melt together into a single body-shaped outline. As a final guarantee, every pixel of every
  detection box is set fully opaque whatever the curve drawing does. Outside the curve the screen
  shows through normally.
- `box`: plain rectangles, as before.
- `body`: within the rounded shape, only the person is covered, following their outline, so
  background beside them (sea, sky, a towel, the room) stays visible. See
  [Body shape](#body-shape) below.

**Overlapping areas join up**, with every shape and box size. Censored areas whose shapes overlap
or touch are drawn as one patch, with the style applied once over all of them: one pixel grid
for pixelate, one blur, no seam or double edge where they meet. Rounded shapes are redrawn
together and melt into one smooth blob, like merged blocks do; body shapes and boxes are
combined as they are. (Before, each area was drawn on its own, so two overlapping ovals showed
two edges and pixel blocks that didn't line up.) It costs about 0.5–1.2 ms for a group of three.
Before / after: `output\join_before_after.png`.

Checked on 7,114 random boxes and merged groups: no pixel of any box was left uncovered. Live on
screen, 100% of every detection box was covered. (That holds at box sizes `normal` to `snug`;
`tight` and `barely`, below, deliberately shrink the box first.) A rounded shape is about 1.6× the box's area, so
it covers a little more around the edges than a box does.

**Box size.** `[overlay] box_size` (also tray > Box size, and the API) decides how far the censor
reaches past what the detector found, from the strictness level's generous padding down to just
about hiding it:

| Size | What it does | Rounded: share of the detected area covered / size | Box: covered / size |
|---|---|---|---|
| `normal` | the strictness level's padding (strict: 12 px + 25% per side), boxes merged | 100% / 4.0x | 100% / 2.5x |
| `smaller` | half that padding | 100% / 2.7x | 100% / 1.7x |
| `snug` | exactly what was detected, no padding, not merged | 100% / 1.6x | 100% / 1.0x |
| `tight` | a bit inside what was detected | 96% / 1.2x | 85% / 0.85x |
| `barely` | just about hides it: corners (rounded) or thin edges (box) can show | 83% / 0.85x | 72% / 0.72x |

(Measured on a 300x240 detection at strict. "Size" is the drawn area compared with the detected
box.) The detector's boxes include a little room around what they found, so at `barely` the curve
sits on the edge of the detected box and the content itself is still covered, just. The box shape
shrinks less than the rounded one, because a box loses its edges where an oval only loses its
corners. To compare them on a photo:

```powershell
.venv\Scripts\python tools\preview_styles.py "C:\path\to\beach.jpg"
```

That also writes `output\size_preview.png`: every size in both shapes, with the detections
outlined in green. When you switch size, boxes already on screen keep their old size until their
hold runs out (under a second) rather than disappearing, so nothing is uncovered in between.
Small boxes follow motion slightly less completely (at `barely`, 96.7% covered at 900 px/s against
99.8% at `normal`), because the same few pixels of lag are a bigger share of a small box.

### Hiding faces

`[overlay] face_censor` (also tray > Hide faces (while NSFW is censored), and the API) hides the
faces the detector finds on a monitor too, but only while something NSFW is censored on that
monitor; with nothing NSFW there, faces are left alone. Faces are held like the censored areas
(no blinking when the detector misses one for a moment) and move with the picture.

| `face_censor` | Looks like |
|---|---|
| `off` | faces aren't hidden (default) |
| `same` | the same style as the rest (pixelate, blur, a tease...); with the spotlight, a strong blur |
| `blur` / `pixelate` / `black` | an oval of that style over the face |
| `eye_bar` | a black bar through both eyes, tilted with the head (see below) |
| `emoji` | a yellow smiley over the face |

**Eye bar tilt.** The bar follows the line between the eyes, found by YuNet, a small face-landmark
model (`models\face\`, OpenCV model zoo, 230 KB), in its own thread about 5 times a second per
face (~9 ms each, CPU), and moves with the picture in between. Each face is turned upright by its
last tilt before the model looks again, because YuNet reads eyes well only on a nearly upright face
(on its own it read a 40 degree tilt as ~24). Measured on the beach photo turned by known angles:
within 1 degree up to 45 degrees; live, a photo turned 30 degrees gave a bar turned 28, steady
within 1 degree while it moved. Until the eyes are first found (a fraction of a second), or if
the model can't find them (a face seen from the side, very small), the bar is level, a third of
the way down the face.

Each style costs under half a millisecond per face to draw. With the spotlight, hidden faces are drawn on top
of it and its window never rests on them; in track mode, if the face was the only uncensored
body part, its window stays closed (the whole monitor blurred). Preview: `output\face_styles.png`.

### Body shape

`[overlay] shape = "body"` (also tray > Shape) covers, within the rounded shape, only the person:
the outline of the body around each detection, plus an oval inside each detection box and anything
enclosed, so clothing, a nipple or a shadow inside a detection is never left showing. What's
beside the body stays visible. It trims the padding at box sizes `normal` and `smaller`; from
`snug` down there's no padding left to trim, so it's the rounded shape.

`[overlay] body_model` (also tray > Body shape follows, and the API's `body_model`) picks what
finds the outline:

| `body_model` | What it is | Time per outline (RTX 3060) | Covers (beach photo) |
|---|---|---|---|
| **`person`** (default) | U²-Net human segmentation: the whole person, clothes included | ~37 ms | 61% |
| `object` | MobileSAM, given each detection box: just the thing inside it (tightest) | ~130 ms | 53% |
| `skin` | skin colour, no model | drawn every frame | 72% |

("Covers" is the share of the censored rectangles that's covered; the rounded shape covers 84%.)
Skin colour can't tell clothing from background and takes in skin-coloured sand or wood next to
the body; the models outline the person whatever they're wearing.

How it keeps up:

- **In the background.** The models are far too slow for every frame, so they run in their own
  thread every `body_refresh_ms` (default 300) while the censored areas, or the picture under them,
  change: ~3 outlines a second on video, once on a still picture. They use the graphics card at
  background priority (detection always goes first), and one copy of the model is shared by all
  monitors.
- **Between outlines**, each outline follows its area as the picture moves. Until an area's first
  outline arrives (and for an area that has just appeared or grown a lot) it uses skin colour.
- **Context.** Each area is shown to the model with its own size around it on each side: a close
  crop of the fabric over a butt doesn't look like a person to U²-Net, which then finds nothing.
  On the stock test photos its outlines agreed with an outline of the whole photo 79% without
  context and 97% with it, at the same speed.
- **Never uncovers a detection.** The outline only decides how much of the padding around each
  detection stays visible: the oval inside every detection box is drawn at full size afterwards,
  holes are filled, and the shape never reaches past the rounded one.
- **Speed.** The shape is worked out at a small size (short side 192 px) and scaled up, so drawing
  costs 1–6 ms even for an area 1100 px across (skin colour 2–8 ms, rounded 0.5–2 ms).

Measured live on the beach photo moving back and forth: what each shape covered on the still
photo stayed covered 98–99% of the time on average at 300 and 900 px/s (person at 900 px/s 97.8%,
worst 5% of the time 94%; the rounded shape 98.5–99.8%), with 65–70 redraws a second.

The models are in `models\segment\` (from rembg's model releases, Apache-2.0): `u2net_human_seg.onnx`
(176 MB), `mobile_sam.encoder.onnx` (28 MB) and `sam_vit_h_4b8939.decoder.onnx` (16.5 MB). If
they're missing, the app says so and uses skin colour.

If you set `labels`, `min_score`, `padding` and so on explicitly in `config.toml`, those keep
their values whichever level you pick.

**False alarms (for example on YouTube).** Tile scans zoom in, and zoomed-in views of ordinary
clothed people sometimes look like nudity to the model. On a YouTube video, every false alarm came
from tiles and none from the whole-screen pass. Two rules handle this (`censor/decide.py`):

1. Tiles need a higher score, as in the table above.
2. **Cross-scale check:** if a tile hit is big enough that a coarser scan would see it too, the coarser
   scan must have found something related in the same spot. Thumbnails, which are too small for
   coarser scans, are judged on their score alone. `cross_check_px = 0` turns this off.

On 2 minutes of recorded YouTube, these cut false alarms from 6 frames to 0. The test photo was
still caught at every size from zoomed-in down to 110 px tall. A live 2-minute run afterwards had
none. This was measured on one video, so some will still slip through. To see what caused a box,
start with `--why`:

```powershell
.venv\Scripts\python -m censor --why
```

That prints, for example,
`[monitor 1] why: FEMALE_BREAST_EXPOSED 0.42 (2-row tiles, 144x102 at 1199,737)`.

Merging turns several detections on one body into a single solid block. On the test photo, strict
turned 5 detections into 1 block from chest to hips. Coarse blocks stop big boxes keeping
recognisable shapes. `max` also censors clothed chests: on a YouTube video here it censored 2.

**`scan`** decides how hard to look. Every scan uses the same model; what changes is how the screen
is cut up:

| | Every changed frame | Small-image pass | Smallest caught | Reaction | Extra GPU |
|---|---|---|---|---|---|
| `fast` | 8 tiles | — | ~180 px | ~50 ms | lowest |
| **`balanced`** (default) | whole screen + 8 tiles | 28 tiles every 0.6 s | 90 px | ~45 ms | ~+24% |
| `thorough` | whole screen + 8 tiles | 45 tiles every 0.4 s | ~70 px | ~85 ms | ~+33% |

Why both a whole-screen pass and tiles: tiles alone cut a big image into pieces the model can't
recognise. On a zoomed-in test photo, tiles alone covered 4% of it; with the whole-screen pass,
50%. Small tiles are what catch thumbnails.

How it stays quick:

- The main scan and the small-image pass each run in their own thread, so neither delays the other
  or the drawing. Censored areas follow moving pictures in between (see [Speed](#speed)).
- GPU work runs in chunks of 9 images through a fair queue: a main scan goes ahead of small-image
  chunks, from any monitor.
- A monitor that has been changing non-stop for 1 s (a video, an animated wallpaper) is scanned at
  `busy_fps` (15) and does the small-image pass half as often.

Test-photo results with the old default against `balanced` + `strict` (positions caught / share of
the photo covered):

| Photo height | 2700 (zoomed) | 1080 | 540 | 240 | 140 | 110 | 90 | 70 |
|---|---|---|---|---|---|---|---|---|
| Old (tiles only, 0.40) | 4% | 14% | 4/4, 14% | 4/4, 23% | 0/4 | 0/4 | 0/4 | 0/4 |
| New | 50% | 33% | 4/4, 29% | 4/4, 35% | 4/4 | 4/4 | 4/4 | `thorough` only |

These measurements use a harmless swimsuit photo with test-mode labels. Real explicit content goes
through the same model and box geometry, but wasn't part of the testing.
- `[ocr] words`: matched case-insensitively anywhere in a line.
- `[allowlist] apps`: apps that are never censored (see below).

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

## Sound

`[audio] mute_censored = true` (also tray > Mute sound of censored apps, and the API's
`mute_audio`) mutes an app while something in its window is censored, and unmutes it one second
after the censoring stops. It works per app through Windows' own volume mixer:

- Apps are matched by name, because browsers play sound from a separate helper process. So all
  tabs of that browser go quiet, not only the censored one.
- Only what it muted is unmuted: an app you muted yourself stays muted.
- What's muted is written to `logs\muted.json`; if screen-censor is ended while something is
  muted, the next start unmutes it. Quit unmutes everything.
- YouTube and other allowlisted apps and sites are never censored, so never muted.

## Security

Three things make the censor hard to switch off or get around without it showing.

### Tamper log

`logs\tamper.log` lists, with times, everything that changed how or whether the censor works:
settings changed in the tray (the API token is never written), pausing / resuming, test mode,
Start with Windows, Quit, Restart, Windows shutting down, the API taking / releasing control and
what it set, each start - and how the last run ended (`before that it was ended without Quit
(Task Manager, or a crash) at ...: not running for 12.7 h`) - config.toml edits the file guard
put back or kept, and the watchdog / keeper starting it again. Kept under ~1 MB.

### Config file guard

config.toml can't be edited to loosen censoring. The app remembers the settings it last accepted
(`logs\config_accepted.json`: what it started with, plus every change made in the tray menu, the
place to change settings). Every 2 s while it runs, and once at startup (for edits made while it
wasn't running), the file is compared with them: a change that loosens censoring is put back in
the file, logged, and a tray notice says so; a change that makes it stricter (or doesn't matter)
is kept, and applies at the next Restart as before.

Loosening (`censor/fileguard.py` RULES): a lower strictness / scan / escalation level, a smaller box
size, a lighter intensity, a tease style instead of a hiding one, hiding faces off, protective
switches off (detection, clothed butts, OCR, escalation and its text check, the watchdog, muting),
`show_belly` or gaming mode on, higher score thresholds, shorter holds, fewer checks per second, apps
or sites added to an allowlist / ignore list, words, labels or sites taken off a list, not every
monitor, or the API host changed. Tested: lower strictness, an allowlisted app, and the watchdog
and text check switched off while it wasn't running were all put back; a bigger box size and
`show_belly = false` were kept; a tray change was accepted; live, an edit to `strictness =
"minimal"` was put back within 2 s.

### Screenshots and recordings show the censor

`[capture] censor_captures = true` (default; tray > Censor screenshots and recordings too; API
`censor_captures`). The overlay is normally hidden from screen capture: the censor captures the
screen itself to find what to hide, and if it saw its own patches it would take them away and
flicker. Windows hides a window from every capturer or none, so screenshots and recordings used to
show the uncensored picture. Now (`censor/shield.py`):

- **Screenshots.** A keyboard hook sees Print Screen (any modifiers) and Win+Shift+S before Windows
  does, makes the censor visible to capture right there, waits for the screen to be redrawn, and
  only then lets the key through. That covers the Snipping Tool and ShareX / Greenshot / Lightshot
  on their usual Print Screen keys; also while the snipping screen is open. 6 s per key press.
- **Recordings and screen sharing.** While a recorder runs - OBS, Streamlabs, Bandicam, Camtasia,
  XSplit, ffmpeg (ShareX's recorder and many others), Zoom screen sharing; `[capture]
  recorder_apps = [...]` replaces the list - the censor stays visible to capture.
- Meanwhile each monitor can't see under its own censor, so it follows the picture *around* each
  censored area instead (its movement is the movement underneath), nothing expires, what's found
  gets an extra 15% margin, and new things elsewhere are still found and censored.

Tested (real worker, overlay and shield; screenshots via GDI like Print Screen): normally a
screenshot shows the raw picture; right after the Print Screen key it showed the censor; while a
"recorder" ran the censor showed in captures, never dropped out in 350 checks, followed the photo
as it moved 300 px and kept 100% of the moved content covered; afterwards it was hidden from capture
again. Not covered: Xbox Game Bar / NVIDIA recordings (they run all the time, so "recording now"
can't be told apart) - add their recorder process to `recorder_apps` if you use them, which keeps
the censor in captures whenever they run. Every key press is passed through a small Python hook (a
few microseconds).

### Accountability report

Tray > Accountability report (or `GET /report` with the API token, or
`.venv\Scripts\python -m censor.report`) writes `logs\accountability.html` and opens it: the last
30 days of how the censor was kept on, for you or someone you trust.

- **Days clean** since the last incident: off without Quit, a quit, a pause, a loosened setting, a
  blocked config.toml edit, or an escalation (porn site / video / NSFW text).
- Time off without Quit vs. quit, for 7 and 30 days; settings loosened; file edits blocked;
  escalations.
- **Day by day** for 14 days (a bar of time off per day) and **what happened**, newest first.

Made from `logs\downtime.json`, `tamper.log` and `escalation.log`. "Off without Quit" only counts
time the PC was on: when Windows restarted in a gap (shut down, power lost) without the censor
getting to say so, that part is the PC being off, and only the time after Windows started until
the censor did counts ("not started after the PC started"). Older records are split using Windows'
own start / clean-shutdown events.

### Keeper (admin, optional)

The watchdog brings the censor back if it's ended, but ending both it and the watchdog in Task
Manager, or deleting the Startup shortcut, used to keep it off. The keeper is a scheduled task,
"screen-censor keeper", that runs `admin\keeper.py` from a copy in `C:\Program Files\screen-censor`
at sign-in and every minute:

- censor running -> nothing; its watchdog running -> gives it a few seconds first;
- quit on purpose (tray Quit, Windows shut down) since this sign-in -> left alone until the next
  sign-in;
- otherwise (ended without Quit, or not run since signing in, Startup shortcut or not) -> starts
  it and says so in the tamper log.

It runs as your normal account (no admin rights while running), in your session so the censor
can draw. Only admins can change the task or the copy: your account can read and run it, not
change, disable or delete it, without an approved admin prompt.

    powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\install_keeper.ps1"
    powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\uninstall_keeper.ps1"

Limits, honestly: the keeper still runs the project's own Python and code (in a folder your account
can change), and an administrator can remove anything after approving a prompt; nothing here needs
a PIN, so the tray menu can still loosen settings or Quit (and that's in the tamper log).

## Watchdog

`[watchdog] enabled = true` (also tray > Bring back if closed, and the API's `watchdog`) runs a
small second process (`pythonw -m censor.watchdog`, log in `logs\watchdog.log`) that starts
screen-censor again within ~4 seconds if it's ended without Quit (Task Manager, a crash). The app
restarts the watchdog too, so ending one of the two brings it straight back.

- **Quit, Restart and Windows shutting down are respected**: the app records a clean exit, and the
  watchdog exits instead of restarting it.
- After 5 restarts within 2 minutes (something's really broken) it waits a minute between tries.
- While a program controls screen-censor through the API, the tray's Quit and this switch are
  locked, so the only way out is ending both processes in Task Manager.

## Escalation (porn sites and videos)

`[escalate] enabled = true` (default; also tray > Max strictness while porn sites / videos are
open, and the API's `escalate_enabled`) raises strictness to `max` while a porn website or an
NSFW video is open, and writes what happened to `logs\escalation.log` (and the main log).

What it looks at, every 2 seconds in its own thread (~11 ms a check):

- **Websites:** browser windows, open or minimized, whose title names a porn site or keyword from
  the `[gpu_guard]` lists (`sites`, `keywords`), or contains one of the ~77,000 porn domains in
  `blocklists\porn_domains.txt`. Browsers only show the active tab's title, so a porn tab
  behind another tab isn't seen until it's the one showing.
- **Videos:** media players on the `[gpu_guard] players` list (VLC, Media Player, Movies & TV,
  MPC, PotPlayer, mpv...) whose window title, command line or **open video file** names one, e.g.
  `D:\clips\porn_clip.mp4`. The new Windows Media Player's title is only "Media Player", so the
  file it has open is what gives it away. (`check_files = false` turns the file check off.)

Words count only as whole words: "porn" matches "porn_clip.mp4" and "Porn - Pornhub.com", but not
"pornographic".

While it's raised:

- **Strictness stays at `level`** (default `max`) for as long as something matches, and
  `hold_minutes` (default 10) after the last one closed. Then it goes back exactly as it was.
- **Changing strictness meanwhile** (tray or API) changes what it goes back to; it stays raised
  until then. A setting changed by hand (say `min_score`) is kept, not overwritten.
- **Switching it off** puts strictness back at once.
- `GET /status` shows it under `escalation`: whether it's raised, since when, what it goes back to
  and in how long, and what's open.

The log, for a test with harmless stand-ins (a blank window titled like a porn page, an empty file
named `porn_clip.mp4`):

```text
20:55:01  NSFW website open: python.exe - "Pornhub - test page" (matched 'Pornhub' in its window title)
20:55:01  strictness normal -> max
20:55:05  strictness set to low while raised: kept at max for now, goes back to low afterwards
20:55:07  closed: python.exe - "Pornhub - test page"
20:55:07  nothing NSFW open any more; strictness goes back to low in 10 min if it stays that way
20:55:12  NSFW video open: python.exe - "...\porn_clip.mp4" (matched 'porn' in its open file)
```

`config.toml`:

```toml
[escalate]
enabled = true
level = "max"          # any strictness level
hold_minutes = 10      # stay raised this long after the last one closed (0 = go back at once)
check_seconds = 2
check_files = true     # also look at the video files media players have open
```

Not covered: videos streamed in a player by a neutral name, and media players that aren't on the
list. Media titles that apps report to Windows (the media overlay with the volume keys) would
catch more, but reading them needs an extra Python package.


### NSFW words on screen

`[escalate] check_text = true` (tray > Max strictness while NSFW words are on screen; API
`escalate_check_text`) also raises strictness when NSFW text is on screen - a caption, a page
of video titles, a domain name - not just in window titles. It's its own switch: it works with
the site / video check off.

- Every `text_seconds` (5), OCR (RapidOCR, on the graphics card with `use_gpu`) reads the text of
  every monitor whose picture changed since it was last read, and checks each line against the
  same site / keyword lists and ~77,000 porn domains.
- At least `text_min_matches` (2) matching lines are needed, so one stray word in a headline
  doesn't raise anything.
- Text in editors and terminals (VS Code, Notepad, Windows Terminal, the Claude app, Python...)
  is blanked out before reading, since that's where this program's own lists, settings and code
  are shown. `text_ignore_apps = [...]` replaces that list.
- It's logged like the rest (`logs\escalation.log`): the app, the words matched and an example
  line, then when it's gone and strictness goes back.
- Cost: reading a monitor takes ~0.2 s with little text, up to ~0.8 s for a page full of it
  (GPU); ~1 s for all four monitors here, every 5 s while they change.

Tested with a window of text: harmless text and a single NSFW line didn't raise anything; four
NSFW lines raised it to max within ~2 s and it was logged; the same text in an ignored app, or
gone, put it back. On the real screens nothing matched.

## Control API (let another program take control)

Another program can take control of screen-censor, change **every setting**, and lock you out of
changing them, until it releases control. While it's in control:

- **Its settings override yours.** The tray menu shows "🔒 Controlled by <name>", and Pause, Test
  mode, every settings submenu, Open settings, Restart, Start with Windows and Quit are greyed out.
- **The lock survives restarts.** It's saved in `logs\api_state.json`, so quitting and starting
  again keeps the controller's settings and the lock.
- **Your `config.toml` is never changed** by the API. When the controller releases control, your
  own settings come back. It can choose to leave its settings in place instead (`keep_settings`).

It's a commitment device, not protection against the PC's owner. Ending both `pythonw.exe`
processes in Task Manager (the app and its [watchdog](#watchdog), which otherwise restart each
other) and deleting `logs\api_state.json` clears the lock, as does setting
`[api] enabled = false` in `config.toml`.

**Connecting.** HTTP + JSON at `http://127.0.0.1:8765`, this PC only. Every request needs the
token from `config.toml` `[api] token`, sent as `Authorization: Bearer <token>`. Without it the
answer is `401`, which also stops websites you visit from reaching the API. Setting `host` to
`0.0.0.0` lets other computers on your network connect; only do that on purpose.

| Request | Body | Does |
|---|---|---|
| `GET /status` | — | Locked?, controller, every current setting, pending `schedules`, `presence` (uptime, recent downtime windows, Start with Windows), monitors |
| `GET /options` | — | Allowed values: levels, styles, colours, labels, setting names |
| `POST /control/acquire` | `{"controller": "name"}` | Take control (locks the tray) |
| `POST /settings` | `{"strictness": "max", "style": "black", ...}` | Change settings; takes control automatically if nobody has it |
| `POST /schedule` | `{"label": "freetime", "after_seconds": 1200, "settings": {"paused": false}}` | Apply those settings once, that many seconds from now, on their own — even if the controller has gone or the app restarts. Each `label` (default `"default"`) is its own slot: setting a label again replaces only that one, and empty `settings` cancels only that one. Releasing control cancels them all. |
| `POST /control/release` | `{}` or `{"keep_settings": true}` | Give control back |
| `POST /restart` | `{}` | Restart cleanly (Quit + start again), e.g. after an update - control and its settings carry over. Also: `.venv\\Scripts\\python -m censor --restart` |

`GET /status` extras: `escalation` is `{"enabled", "active", "level", "since", "goes_back_to",
"goes_back_in_seconds", "open": [{"kind", "app", "what", "match", "found_in"}, ...]}` (see
[Escalation](#escalation-porn-sites-and-videos)); `schedules` is a list of `{"label", "in_seconds", "settings"}`, soonest first
(`schedule` is the soonest one or `null`, for older clients); `presence` is
`{"started_at", "last_seen", "starts_with_windows", "downtime": [{"from", "to", "seconds", "kind"}, ...]}`.
The downtime list lets a controller tell whether the censor was turned off while it wasn't watching,
and `kind` says how the previous run ended: `"pc_off"` (exited cleanly because Windows shut down or
logged off), `"quit"` (exited cleanly from the tray or Ctrl+C), or `"censor_off"` (no clean exit —
killed in Task Manager, crashed, or power lost). Gaps under 45 seconds aren't recorded. Pending
schedules make free time re-lock on its own, a strictness level last a day, or a no-porn week end by
itself, each without disturbing the others.

**Settings `/settings` accepts** (any combination, in one request):

| Name | Values | Applies |
|---|---|---|
| `strictness` | `minimal`, `low`, `normal`, `strict`, `very_strict`, `max` | instantly |
| `style`, `intensity`, `color` | as in the tray | instantly |
| `shape` | `rounded` (curve that fully covers each area) / `box` / `body` | instantly |
| `box_size` | `normal`, `smaller`, `snug`, `tight`, `barely` | within a second |
| `body_model` | `person`, `object`, `skin`: what the body shape follows | within a second |
| `face_censor` | `off`, `same`, `blur`, `pixelate`, `black`, `eye_bar`, `emoji`: hide faces too while something NSFW is censored on that monitor | instantly |
| `spotlight_motion` | `track` (only on uncensored body parts, moving with the picture, switching every 2-4 s) or `orbit` (circles what's censored) | instantly |
| `spotlight_slip` | 0–0.5: how far the spotlight slips into censored areas now and then (share of its radius; 0 = never) | instantly |
| `body_refresh_ms` | 100–10000: how often the body shape's outline model looks again | instantly |
| `test_labels` | list of label names: what test mode adds (see `/options`) | instantly |
| `start_with_windows` | `true` / `false`: the tray's Start with Windows (put back as it was on release) | instantly |
| `clothed_butt_scores` | 3 scores 0–1: `[whole screen, tiles, small tiles]` thresholds for clothed butts | instantly |
| `paused`, `test_mode` | `true` / `false` | instantly |
| `clothed_butts` | `true` / `false`: also censor clothed butts | instantly |
| `show_belly` | `true` / `false`: never censor the belly (cut out of the shapes around it) | instantly |
| `mute_audio` | `true` / `false`: mute apps while they show censored content | instantly |
| `watchdog` | `true` / `false`: start screen-censor again if it's ended without Quit | instantly |
| `escalate_enabled` | `true` / `false`: max strictness while porn sites / NSFW videos are open | instantly |
| `escalate_level` | the strictness level it raises to (default `max`) | instantly |
| `escalate_hold_minutes` | 0–1440: how long it stays raised after the last one closed | instantly |
| `escalate_check_files`, `escalate_check_seconds` | also check players' open video files; how often to check (0.5–60 s) | instantly |
| `model` | `hotscreen`, `hotscreen-nano`, `nudenet`, `nudenet-640` | restarts the monitors |
| `wide_scan` | `true` / `false`: NudeNet's screen-shaped whole-screen pass | restarts the monitors |
| `labels` | list of label names (see `/options`) | instantly |
| `min_score`, `tile_min_score`, `fine_min_score` | 0–1 | instantly |
| `pulse_period_s` | seconds for one pulse fade cycle, 0.2–600 (default 3) | instantly |
| `pulse_peak` | 0–1: most visible point of the pulse, or `null` = the intensity's share | instantly |
| `pulse_floor` | 0–1: least visible point (default 0 = fully pixelated) | instantly |
| `pulse_level` | 0–1: **hold** the pulse at this visibility (stops the cycle), or `null` to cycle again | instantly |
| `padding`, `hold_ms`, `strength`, `cross_check_px` | numbers | instantly |
| `pad_ratio` | 0–1 | instantly |
| `merge` | `true` / `false` | instantly |
| `scan` | `fast` / `balanced` / `thorough` | restarts the monitors (about a second) |
| `monitor` | `"all"`, `0` (primary) or a number | restarts the monitors |
| `max_fps`, `busy_fps` | numbers | restarts the monitors |
| `censor_captures` | true / false: screenshots and recordings show the censor too | instantly |
| `ignore_wallpaper` | true / false: Wallpaper Engine's animation doesn't count as the screen changing | instantly |
| `follow_fps` | how often censored areas follow moving video, per second (default 60) | instantly |
| `allowlist_apps`, `allowlist_sites`, `ocr_words` | lists of text | restarts the monitors |
| `ocr_enabled`, `use_gpu` | `true` / `false` | restarts the monitors |
| `ocr_interval_ms` | number | restarts the monitors |
| `detection_enabled` | `true` / `false`: NSFW detection at all (OCR still runs if on) | restarts the monitors |
| `tile_rows` | list of tile rows 0–8 for every changed frame, `0` = whole screen, e.g. `[0, 2]` | restarts the monitors |
| `fine_rows`, `fine_interval_ms` | small-content pass: rows 0–8 (0 = off), and how often (ms) | restarts the monitors |
| `busy_after_s` | 0–60: seconds of non-stop change before a monitor's scans are eased off | restarts the monitors |
| `capture_method` | `"auto"` (duplication / graphics capture) or `"mss"` | restarts the monitors |
| `gpu_device` | `"auto"` or a graphics card number (see the startup log) | restarts the monitors |
| `threads`, `ocr_threads` | 1–64: CPU threads for detection (CPU only) / OCR | restarts the monitors |
| `gaming_mode` | `"auto"` (follow the GPU), `"on"`, `"off"` | instantly |
| `gpu_guard_enabled`, `gpu_guard_network_block` | `true` / `false` | instantly |
| `gpu_guard_on_percent`, `gpu_guard_off_percent` | 1–100 | instantly |
| `gpu_guard_on_seconds`, `gpu_guard_off_seconds` | seconds | instantly |
| `gpu_guard_sites`, `gpu_guard_keywords`, `gpu_guard_browsers`, `gpu_guard_players` | lists of text | instantly |

That's every setting in `config.toml` except `[api]` itself (so a controller can't lock itself
out) and `resolution` (only used by custom model files; the named models set their own).
`GET /options` lists each setting with what it accepts (`type`, `values` or `min`/`max`) and whether
it restarts the monitors, so a program can discover them. Checked through the real API: all 77 set
in one request, each one refuses a bad value, and releasing control brings every one back.

Bad values are rejected with a reason per setting (HTTP 400); good ones in the same request still
apply. A `strictness` change in the same request is applied first, so explicit values like
`min_score` override the level.

**Try it** with the included client, which reads the token from `config.toml` and is also a working
example to copy:

Driving the pulse: `pulse_level` lets a controller set the visibility directly (for example
ramping it up step by step), and `pulse_level=null` hands it back to the automatic fade.

```powershell
.venv\Scripts\python tools\api_client.py set style=pulse pulse_period_s=1.5 pulse_peak=0.6
.venv\Scripts\python tools\api_client.py set pulse_level=0.3
.venv\Scripts\python tools\api_client.py set pulse_level=null
```

```powershell
.venv\Scripts\python tools\api_client.py acquire --name "My controller"
.venv\Scripts\python tools\api_client.py set strictness=max style=black intensity=max
.venv\Scripts\python tools\api_client.py status
.venv\Scripts\python tools\api_client.py release
```

From PowerShell directly:

```powershell
$h = @{ Authorization = "Bearer <token>" }
Invoke-RestMethod -Method Post http://127.0.0.1:8765/settings -Headers $h -ContentType 'application/json' -Body '{"controller":"PS","style":"label","color":"pink"}'
Invoke-RestMethod -Method Post http://127.0.0.1:8765/control/release -Headers $h -ContentType 'application/json' -Body '{}'
```

## GPU guard (gaming mode)

When the graphics card is busy, for example with a game, the censor steps aside to give the GPU
back, and blocks porn instead:

- **It turns on** when GPU load stays at or above **90% for 5 s**, and **off** when it stays below
  **70% for 30 s**.
- **The load doesn't count screen-censor itself.** It's read once a second from Windows'
  per-process GPU counters (the same as Task Manager's GPU column, any make of card), adding up
  every process except screen-censor on each GPU engine; the busiest engine counts. It used to be
  the NVIDIA driver's total, which counted the censor's own detection and reads high for any
  light, constant activity (38% for a quiet desktop with an animated wallpaper, where Task Manager
  shows ~11%). So watching video, the censor alone could push it over the line; gaming mode then
  paused detection, the load fell, gaming mode switched off, detection started again, every minute
  or two, closing media players each time. Measured now: the censor's detection flat out took the
  NVIDIA total to 70% but the guard reads 7%; another program doing the same work reads 81%.
  (`.venv\Scripts\python -m censor.gpu_monitor` prints both once a second. Without those Windows
  counters it falls back to the NVIDIA total.) `GET /status` shows the reading as
  `gpu_guard.gpu_percent` and the censor's own share as `gpu_guard.own_gpu_percent`.
- **While it's on:**
  - **Censoring is paused**, freeing the GPU.
  - **Browser windows showing a porn site are covered** by a solid "Blocked" panel. This works in
    Brave, Chrome, Edge, Firefox, Opera and Vivaldi, private windows included. A window counts
    when its title contains a blocked site (about 50 built in: Pornhub, XVideos, xHamster, XNXX,
    OnlyFans, Chaturbate…) or a keyword ("porn", "xxx", "hentai", "nsfw"…) as a separate word,
    so "Sussex" or "pornographic film regulation – BBC News" don't count.
  - **Media players are closed as soon as they start:** VLC, Media Player, Films & TV, MPC-HC/BE,
    PotPlayer, mpv, KMPlayer, GOM, SMPlayer, Windows Media Player, QuickTime, Kodi. Only names on
    this list are touched.
- The tray shows "🎮 Gaming mode …" while it's on, with notifications when it switches. **GPU guard
  (gaming mode)** in the tray turns it on or off; it's locked while the API is in control.

**Limits.** The title check works without admin rights, but a porn site whose title doesn't name
it gets through, and it doesn't stop other apps from showing images. The network block below fixes
the first part.

### Network block (admin, optional)

With the admin helper installed, gaming mode also blocks porn sites **for the whole PC**: about
77,000 porn domains are added to the Windows hosts file while gaming mode is on and removed when
it turns off. Blocked sites simply don't load, in every browser and app.

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\install.ps1"
```

Windows asks for admin rights once. The installer:

1. Copies the helper (`admin\netblock.ps1`) and the domain list into
   `C:\Program Files\screen-censor\`, which only admins can change, so nothing on the PC can
   tamper with what runs with admin rights.
2. Creates the scheduled task **"screen-censor network block"**, which runs the helper with admin
   rights. Your normal account can start it but not change it; that's how the censor switches the
   block on and off without a prompt each time.
3. Turns off the browsers' built-in "secure DNS" (Chrome, Brave, Edge, Firefox) with policies, so
   they can't go around the hosts file. Those browsers then say **"Managed by your organization"**.
4. Checks that the block starts switched off.

**Safety.** The helper does one thing only: it adds or removes its own marked section of the
hosts file. It takes only an on/off request, writes only `0.0.0.0 <domain>` lines (block, never
redirect) for well-formed domains from its protected list, and leaves the rest of the hosts file
byte-for-byte as it was. It was tested on a copy: switching on then off restored the file exactly,
and a booby-trapped list that tried to add redirect lines was refused.

**Domain list.** `blocklists\porn_domains.txt` is StevenBlack's "porn-only" hosts list (MIT
licence, about 76,800 domains) plus the built-in sites. It contains no general sites like Reddit,
Tumblr, itch.io or Imgur, only porn-specific parts of them such as adult Tumblr blogs. To update
it, re-download the list, rebuild the file, and run the installer again.

**Notes.**
- Pages already open keep what they've loaded; new pages and reloads are blocked.
- If the censor is closed abruptly while gaming mode is on, the block stays until the next start,
  which switches it off.
- `.venv\Scripts\python -m censor.netblock` shows the status; `... on` and `... off` switch it by
  hand.
- `gpu_guard_network_block` in the API, or `network_block = false` in `[gpu_guard]`, keeps gaming
  mode to the title check.

**Remove** everything (hosts block, task, Program Files folder, browser policies, which are
restored to how they were):

```powershell
powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\uninstall.ps1"
```

Settings are in `config.toml` `[gpu_guard]` (thresholds, and optionally your own `sites`,
`keywords`, `players` lists). Through the API: `gaming_mode` (`"auto"`, `"on"`, `"off"`),
`gpu_guard_enabled`, `gpu_guard_on_percent`, `gpu_guard_on_seconds`, `gpu_guard_off_percent`,
`gpu_guard_off_seconds`, `gpu_guard_sites`, `gpu_guard_keywords`, `gpu_guard_browsers`,
`gpu_guard_players`. `GET /status` includes `gpu_guard` (active, GPU %, blocked windows).
Check what the guard sees with `.venv\Scripts\python -m censor.gpu_monitor`.

## Allowlist (games and other trusted apps)

**Always exempt.** Wherever an allowlisted app's window, or a browser showing an allowlisted site,
is visible, nothing the censor draws ever covers it - worked out from every window's place and
stacking order 5 times a second, and cut out of whatever is drawn, at the very end: censored areas
that only partly overlap it, the spotlight's whole-monitor blur, hidden faces and eye bars, text
lines. (A thin strip of up to ~8 px along its edge may stay covered: the cut never reaches past
the window.) Exempt windows also never count for escalation (window titles, NSFW text on screen),
never get a gaming-mode "Blocked" panel, an exempt media player is never closed, and an exempt
app is never muted. A program using the API can add exemptions, but never take away yours (the
ones in config.toml). Tested with a "... - YouTube - Brave" window over half of a censored photo:
nothing drawn over it, with pixelate and with the spotlight, while the rest stayed censored.

```toml
[allowlist]
apps = ["BeamNG.drive.x64.exe"]
```

To find an app's name, open it and run `.venv\Scripts\python -m censor.windows`. It lists your open
windows, front to back, with their process names.

**Websites** are allowlisted by the site name browsers put in the window title:

```toml
[allowlist]
sites = ["YouTube"]
```

A browser window is exempt while it's showing a YouTube tab, for example
`Some video - YouTube - Brave`. Other tabs, other windows and anything on top are still censored.
The site name has to appear as the site part of the title, between dashes or bars, so a page merely
*called* "My YouTube tips" doesn't count. This works in Brave, Chrome, Edge and Firefox. If a
YouTube video fills a monitor, detection pauses there, just like for an allowlisted game.

The title is set by the website, so this trusts the site to be what its title says. Pages on other
sites can't use YouTube's site-name position in the title.

How it decides:

- Before drawing a box, it asks Windows which app is **visible** at the box's centre and its four
  corners (`WindowFromPoint`, which looks through the click-through overlay). The box is skipped
  only if all five points show an allowed app.
- Another window on top of the game, or a box half over the game and half over something else, is
  still censored. So are other monitors.
- If an allowed app covers a whole monitor (sampled on a 5×3 grid), detection on that monitor pauses
  and the console prints `detection paused`. This also gives the GPU back to a fullscreen game.
- The status line shows `N allowlisted` when it skips boxes, so you can tell an allowlisted skip
  apart from nothing being found.

Tested here with harmless stand-ins: the beach photo in an allowlisted Photos window was detected but
not censored, while the same photo in Paint on top was censored. With Paint allowlisted and
maximized, detection on that monitor paused.

## Speed

### Keeping up with video

Detection takes about 30 ms per frame, and on a video it runs about 15 times a second. Boxes used to
be drawn where the picture was when its frame was captured, so they trailed behind anything moving.
Now:

- **Smooth, no hopping.** Each censored box's edges are smoothed as they're drawn: an edge that
  must move out to cover more moves at once, one that would move in (the box shrinking, a scan
  correcting the position, the detector's box coming out a little smaller) glides there over
  ~0.12 s (`SMOOTH_S` in `censor/worker.py`). What's drawn is therefore never smaller than the
  box, so it can't uncover anything. On a photo moving at 300 px/s, in alternating runs: jumps of
  over 6 px went from 4.9-6.5/s to 1.3-3.2/s, jitter around the smooth path from 3-4 px to 2 px
  (worst 16-32 -> 8-15 px), coverage the same or better; on a still photo nothing moves at all.
- **Censored areas follow the picture** up to `follow_fps` (60) times a second, between scans.
  `censor/tracking.py` measures how the picture inside each area moved since the last frame (optical
  flow on a few dozen points, checked forwards and backwards, plus zoom) and moves the box with it.
  Boxes on one body are followed as one group. It never guesses: when it can't tell (flat colour, a
  cut to a new scene), the box stays put until the next scan, about 70 ms later. In 300 random tests
  it was right or said "don't know", never wrong.
- **Scan results are moved to "now"** before they're used, from the frame the scan started on to the
  newest one, so a fresh box lands where the picture is, not where it was 30–60 ms ago.
- **Moving boxes are drawn stretched ahead** in the direction of motion, to where the picture will
  be when the drawing reaches the screen (3 frames ahead, the best measured here).
- **Scans run in their own threads**, so the small-image pass (45 tiles) no longer stalls everything
  for over 100 ms every half second.
- **HDR monitors use Windows Graphics Capture** (0.5 ms per frame, same colours as before) instead of
  `mss`, which took 20–35 ms per frame here and limited that monitor to about 14 updates a second.

Measured with a harmless test photo sliding across the screen (test mode, strict, black, rounded),
checking 50 times a second how much of its censored area was actually covered:

| Speed | Before: covered on average / worst 5% of the time | Now |
|---|---|---|
| Still | 100% / 100% | 100% / 100% |
| 150 px/s (slow pan) | 98.7% / 92% | 99.2–99.6% / 95–97% |
| 400 px/s | 94.1% / 82% | 99.0–99.7% / 94–99% |
| 900 px/s (fast) | 76–86% / 51–59% | **99.7–99.9% / 98–99.8%** |
| 1500 px/s (very fast) | — | 99.6–99.8% / 97–99% |
| Overlay updates per second | 14–22 | 50–65 |

The small rest uncovered at slower speeds is in the middle of the photo, not at its edges: it's one
detection that comes and goes between scans, not lag.

**Cost:** GPU use is unchanged (same number of scans). Following uses CPU only while something
censored is moving: the whole app took about 1.2–1.5 cores during the 900 px/s test, against 1.3
before. `follow_fps = 30` halves the following cost; boxes then move every other frame.

Two CPU fixes came with it: OpenCV is limited to one thread per task (with all 24 its idle threads
spin, and following burned 5 cores), and the overlay redraws only when the picture under a censored
area changed, so an animated wallpaper elsewhere doesn't make it redraw.

**Every style costs about the same.** With boxes redrawn up to 60 times a second, the slow styles
mattered. Time to draw one large censored area (700x900 px, rounded shape):

| | Before | Now |
|---|---|---|
| checker, mesh, stripes, frosted | 42–45 ms | 6.6–10 ms |
| blinds | 34 ms | 5.9 ms |
| the rest (pixelate, blur, black, veil, pulse...) | 8–14 ms | 4.7–9.8 ms |
| any style, plain box shape | up to 23 ms | 0.7–3.2 ms |

Patterns are now a small tile repeated instead of computed per pixel, the see-through styles copy
whole rows of the picture, frosted glass reuses one noise texture, and the curved outline of merged
boxes is built at a small size (0.5 ms instead of 4.5). Stripes, checker, blinds and mesh are
pixel-for-pixel identical to before (checked on 3,840 box sizes and colours). Normal-sized areas
take under 1 ms in every style.

### Reaction time

**Latest (with an animated wallpaper running, HotScreen, the GPU shared with a second copy of the
censor):** a photo appearing was covered after **49 ms** median (34–86), down from 99 ms (5–123).
Three changes:

- **Half-precision model on the graphics card.** `models\hotscreen\*-fp16.onnx`, made from the
  FP32 files by `tools\make_fp16.py`, used automatically on the GPU when present (the CPU keeps
  FP32). A whole-screen scan 22.9 -> 14.8 ms, the small-content tiles 182 -> 116 ms (with the GPU
  busy); on 49 test images 299 of 300 detections matched, scores within 0.016. Delete the fp16
  files to go back.
- **New content on a busy monitor is scanned at once.** A monitor that never stops changing (a
  video, an animated wallpaper) is scanned at `busy_fps` to save GPU, so a photo appearing used to
  wait up to 66 ms for its turn. Now many screen cells that had been quiet changing a lot at once
  (a window opening, a photo appearing) skip the wait; the wallpaper's own changes never do (at
  most 2 such cells against ~260 for a photo), so the busy monitor still scans ~13 times a second.
- **Unchanged monitors are re-checked 120 times a second** instead of 60 (~0.1 ms of CPU each).

Following a moving picture was already quick (under 1 ms to build and draw the patches; 98.7% of
the censored area covered at 400 px/s, 73 redraws/s).

**Wallpaper Engine is ignored** (`[capture] ignore_wallpaper = true`, the default; also the API).
Its animation used to count as the screen changing, so every monitor showing it was "busy" and
scanned ~13-15 times a second for nothing. Now, while Wallpaper Engine runs, a change that's only
where the wallpaper shows (wherever no window covers the desktop; window layout refreshed 4 times
a second) doesn't count. Anything in a window, the taskbar or a popup still does, and so does a
big change over the wallpaper (a window opening: hundreds of grid cells change a lot at once; the
wallpaper's own animation, at most 2). The wallpaper itself is still scanned whenever anything
else on that monitor changes, and what's censored on it stays censored. Measured: monitors
showing the wallpaper went from 13-15 scans/s to 2-5; a photo appearing over the wallpaper was
covered after 28-38 ms, and followed at 400 px/s with 98.7% covered.

**Earlier:**

Measured on this PC: time from a photo appearing on screen to the censor deciding to cover it.
The box then shows on the next screen refresh.

| | Before | Now |
|---|---|---|
| Monitor 4 (SDR, desktop duplication), median of 12 | 120 ms | **50 ms** (29–98) |
| Monitor 3 (HDR, mss), median of 5 | 78 ms | 60 ms |
| CPU | 1.4 cores | 2.0 cores |
| Extra GPU load, with a video and an animated wallpaper always changing | +4–9 pts | +31 pts |

What changed:

- **Capture.** DXGI desktop duplication copies a monitor in 0.1–1.5 ms, instead of 16 ms
  (30 ms at 1440p) with `mss`. It also says when nothing changed, so a static monitor skips detection
  and is re-checked 60 times a second for almost nothing.
  - **HDR monitors** send 16-bit linear colour through duplication, so they automatically use
    Windows Graphics Capture, which hands over normal 8-bit colour (checked identical to `mss`). The
    console prints `capture: wgc (HDR monitor ..., using graphics capture)`. If that fails, `mss`.
  - **The first duplication frame can be all black**, which is a Windows quirk. So the starting image
    comes from `mss`, all-black frames are ignored, and after 2 s without any reported change an
    `mss` grab double-checks that nothing was missed.
- **Tile preparation** is 2× faster (5 ms instead of 12) and bit-identical to NudeNet's, as checked
  by `tools\verify_detector.py`.
- **`max_fps` 10 → 30.** This only applies to monitors whose content keeps changing.
- **The overlay only redraws** when boxes or the picture under them changed, and only around the
  boxes.

**Cost:** monitors that never stop changing (a video, an animated wallpaper) now run detection about
27 times a second instead of 10. If GPU use matters, for example while gaming on another monitor,
set `max_fps = 15`. That still reacts faster than before on static monitors, because they're
checked 60 times a second either way. `method = "mss"` turns duplication off entirely.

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

## Known limitations

- **Latency.** A box appears about 100 ms after content does (one capture plus one detection), and
  OCR takes about 1–2 s. Fast-moving video can show a few frames uncensored.
- **DRM video** (for example Netflix in Edge or Chrome) is black in screen captures, so it can't be
  detected.
- **Staying on top.** Apps that make themselves "always on top" (some full-screen viewers and
  players) can go in front of the overlay. The overlay checks about 10 times a second, and instantly
  whenever you switch apps, and moves back in front. The console says so, for example
  `[overlay monitor 3] Photos.exe went in front of the censor; moved it back on top`.
  It can't go above Windows' own top layers: the Start menu, search, Task View, notifications,
  the lock screen and admin (UAC) prompts. Getting above those needs a digitally signed program
  installed under Program Files ("UIAccess").
- **Exclusive-fullscreen games** draw above normal windows, including the overlay. Borderless
  windowed mode is fine.
- **Monitors switching off, waking up or being plugged in** change the display layout. The censor
  notices, waits 2 s for things to settle, and restarts on the new layout. The console prints
  `Display layout changed`. If any monitor's loop hits an unexpected error, it logs it and restarts
  within a second rather than stopping.
- **Display scaling.** Alignment was verified only on your monitors at 100% scale. If you use 125%
  or 150% scaling, re-run `tools\check_overlay.py`.
- NudeNet is a general-purpose detector and makes mistakes both ways. Tiling makes it more
  sensitive in both directions. In testing, something on a game screen scored 0.26–0.37 as
  "exposed", and once crossed 0.40. Add the game to `[allowlist] apps`, or raise `min_score`
  (try 0.5).
- Allowlisted apps running as administrator can't always be identified by a normal-user process.
  Those are never treated as allowed, so they stay censored (the safe way round).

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

## Ideas for next steps

- Start with Windows: put a shortcut to `pythonw -m censor` in `shell:startup`.
- A small settings window instead of editing `config.toml`.
- OCR on the GPU (RapidOCR supports DirectML too).
- A tray menu item to allowlist whatever app is in front, without editing `config.toml`.
