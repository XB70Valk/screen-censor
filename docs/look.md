# How it looks

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Styles](#styles)
- [Spotlight](#spotlight)
- [Hiding faces](#hiding-faces)
- [Body shape](#body-shape)

## Styles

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

## Spotlight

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

## Hiding faces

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

## Body shape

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
  or the drawing. Censored areas follow moving pictures in between (see [Speed](how-it-works.md#speed)).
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
