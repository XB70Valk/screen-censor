# How it looks

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Styles](#styles)
- [A style for each part](#a-style-for-each-part)
- [Edges, words and fading](#edges-words-and-fading)
- [More life: coming and going, jelly, beat, chips](#more-life)
- [Spotlight](#spotlight)
- [Hiding faces](#hiding-faces)
- [Body shape](#body-shape)
- [Exact shape](#exact-shape)
- [Holding still](#holding-still)

## Styles

**How censored areas look** is set by `[overlay] style`, `intensity` and `color`, or on the control panel's
**Look** page, with a picture of each:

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
| `hexagons` | honeycomb mosaic |
| `dots` | a dot per block, bigger where it's brighter, like a printed photo |
| `thermal` | blurred and coloured by brightness, like a heat camera |
| `glitch` | a mosaic whose bands jump aside, 8 times a second |
| `hearts` | hearts on `color` |
| `ascii` | letters and signs in the picture's colours, denser where it's brighter |
| `oil` | big overlapping brush strokes: the colours are there, no detail |
| `curtain` | red velvet that sways. With [teasing](teasing.md) on, treats draw it open. Never see-through otherwise |
| **Tease styles** (the picture partly shows through) | |
| `veil` | milky see-through haze: shapes and colours read through, details only faintly |
| `blinds` | bars in `color` with thin slits you can peek through (about 30% of the area visible at light, 9% at max) |
| `mesh` | a net in `color` with little windows onto the picture |
| `pulse` | slowly fades between fully pixelated and almost visible, about every 3 s (never fully clear). Speed, range, or a fixed level: `pulse_period_s`, `pulse_peak`, `pulse_floor`, `pulse_level` in `[overlay]` or through the API |
| `heartbeat` | like `pulse`, in the rhythm of a heart: a little shows with every double beat, 50 a minute (0.4 x `pulse_period_s` each) |
| `lace` | a net in `color` with little heart-shaped windows |
| `peek` | pixelated, with a small window where the mouse points. Stare for 2.5 s and it closes; it opens again once the mouse has been away for a second. Without the graphics card's drawing it stays closed |
| `almost` | blurred, clears up bit by bit (two steps forward, one back), trembles near the top and snaps shut. 18 s a round (6 x `pulse_period_s`) |
| `tiles` | a mosaic whose tiles flip open and shut like little shutters, a few at a time |
| `searchlight` | a mosaic with a slanted strip of clear picture sweeping across, there and back |
| `tide` | clears slowly from the edges inwards, then rushes back. The middle never shows |
| `steam` | steamed-up glass: wipe it with the mouse to see through; it fogs over again in 2-3 s. However much you wipe, no more is open at once than the intensity allows: past that all of it gets mistier. Rub for 4 s and it stays shut for 3 (with [teasing](teasing.md#workouts-for-wiping-too-much) on, too much of it is a workout) |
| `shy` | a see-through blur that covers up when the mouse comes near, and slowly opens again once it has gone |
| `puzzle` | a finer mosaic in shuffled pieces: it's all there, but nothing is in its place. Never see-through |
| `smoke` | thick drifting smoke: wave it away with the mouse, it swirls aside and closes again. The same limits as `steam` |
| `shatter` | cracked glass: every shard shows a shifted bit of the picture, blocky. Nothing is in its place, and never see-through |
| `hologram` | the picture in blue light behind scan lines that drift and flicker; it shows a little between them |
| `spotlight` | the whole monitor is blurred, except one round window that keeps moving around what's censored, just missing it, and now and then rests on a face (see [Spotlight](#spotlight)) |

`almost`, `tiles`, `searchlight`, `tide`, `steam`, `shy`, `puzzle`, `smoke`, `shatter` and `hologram` need the graphics card's drawing; without it
they're a plain mosaic. To have the censors play with you instead of keeping one style, see [Teasing](teasing.md).

For the tease styles, `intensity` sets how much shows through: `lightest` is nearly all of it,
`max` barely, but still see-through. (For `peek`, `steam`, `smoke` and `searchlight`, how big and how clear the open part is; for `puzzle` and `shatter`, how fine the mosaic.) The settings
guard treats changing from a hiding style to a tease style as loosening. `pulse`, `heartbeat`, `peek`,
`glitch`, `spotlight`, `curtain` and the ten just named redraw continuously while they're on screen; the others only when the
picture changes.

`intensity` (`lightest`, `light`, `medium`, `heavy`, `max`) sets the block size relative to the box:
lightest is half of light (finer blocks, more detail shows), light keeps rough shapes, max leaves
nothing recognisable. `color` is black, white, grey, pink, red, blue,
purple, yellow, or any `"#RRGGBB"`. To see them all side by side on a harmless photo:

```powershell
.venv\Scripts\python tools\preview_styles.py "C:\path\to\beach.jpg" --color pink
```

This writes `output\styles_preview.png`, `output\intensity_preview.png` and
`output\tease_preview.png`.

## A style for each part

Each part can have a style of its own: honeycomb on one, black on another, lace on a third. Set it on the control panel's
**What's hidden** page (or tray > A style for each part, the API's `part_styles`), or in `config.toml`:

```toml
[overlay]
part_styles = {breasts = "hexagons", covered_butts = "black"}
```

- The names are those of [the parts](detection.md#choosing-whats-censored). Parts you don't name look the way `style` says, and strength, colour,
  shape and edge are the same for all.
- Any style but `spotlight`, which hides the whole screen. With `spotlight` as your `style`, these don't count.
- Where parts that touch are joined into one block (box sizes normal and smaller), only those that look alike are now.
- While [teasing](teasing.md) gives a treat or a punishment, that's how all of them look.
- Works with either way of drawing, and in strict mode.

## Edges, words and fading

These are drawn by the graphics card (`[overlay] gpu_drawing`, on by default). None of them can show
more than the censor alone does.

- **Edge** - `[overlay] edge` (also tray > Edge around the censor, and the API): `soft` (the censor itself
  fades out around its shape), `line`, `glow`, or `beat` (a glow with a heartbeat). It follows the
  censor's outline, whatever its shape, and is always outside it. `edge_width` is 1-40 px, `edge_color`
  as `color`.
- **Words** - `[overlay] caption` (also tray > Words on the censor, and the API): `own` writes `label_text`
  across every censor big enough for it, `teasing` and `strict` a line that changes every 5 seconds
  (teasing you, or telling you off). They also replace "CENSORED" in the `label` style. **With words** on the Teasing page
  (`[tease] words`) switches all words off; picking some here switches it back on.
- **Fading** - `[overlay] fade_ms` (default 120): when an outline is redrawn or a censor goes away, the old
  shape fades out under the new one instead of jumping. The new shape is there in full from the first
  moment. Not while the picture moves, nor in tease styles.

## More life

All off by default, on the control panel's **Look** page (or tray > More life in the censors, and the API). They need the graphics
card's drawing. **None of them uncovers anything, but for the chips**: a censor's whole shape is covered from its first drawing to its last.

- **Coming and going** - `[overlay] transition`:
  - `soft` (default): it's just there, and fades out.
  - `zip`: teeth run down the middle and pull it shut; the same way back when it goes.
  - `slam`: it drops in from above and shakes. It flies off again.
  - `grow`: from the middle outwards, and back into it.
  - `burn`: glowing edges eat their way across.
  - `surprise`: another one of them every time.

  A new censor takes 0.45 s; until it's there, its place is black. One that a scan missed for a moment (0.6 s) doesn't
  come in all over again, and neither does one that moves. Tease styles don't show how they go.
- **Jelly** - `jelly`: when what's under it moves fast (150 px/s or more) the censor stretches after it, wobbles and
  settles. It covers its own place all the while; the stretch is on top of that.
- **Beat sync** - `beat_sync`: it swells and lights up with the beat of whatever is playing. It only asks Windows how loud the
  PC's usual output is, 100 times a second. Nothing is recorded, and nothing leaves the app. Muted apps make no beat.
- **Chips** - `damage`: click on the censor and a piece breaks off, with cracks around it. It grows back in 8 seconds. All open
  chips together never show more than the tease styles do at your intensity (a fifth at `max`, 45% at `medium`, three quarters at `lightest`):
  past that the oldest close. **Whatever is under the censor gets the click too**, as always. No chips while
  [escalation](self-control.md) is on, nor during a teasing punishment, a "no" or red light. Reaching for the censor still gets you caught.
  The settings guard treats switching it on in `config.toml` as loosening.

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
- `exact`: only the censored part itself, following its own outline (a breast, a butt, genitals),
  with no oval around it. See [Exact shape](#exact-shape) below.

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

**Drawn by the graphics card.** With `[overlay] gpu_drawing = true` (the default, also in the tray and
the API) all of this is drawn by the graphics card, several times faster. The styles look the same; see
[how it works](how-it-works.md#drawing-on-the-graphics-card).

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
| **`person`** (default) | U²-Net human segmentation: the whole person, clothes included | ~24 ms | 61% |
| `object` | MobileSAM, given each detection box: just the thing inside it (tightest) | ~75 ms per box | 53% |
| `part` | body-part segmentation: just the part itself (breast, genitals), from YOLO11 segmentation models you put in `models\parts` (none come with screen-censor). Tested: good on breasts (outlines ~70% of the box, never missed), often finds nothing on genitals, nothing for butts - then only the oval inside each box is covered | ~22 ms per model | |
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

## Exact shape

`[overlay] shape = "exact"` (also tray > Shape, and the API) covers only the censored part itself:
the outline of the breast, butt or genitals the detector found, with a thin margin, and nothing
else. There's no oval or curve around it as with the other shapes, and no box: the censor has the
part's own shape.

- **How.** MobileSAM is given each detection on its own: a close crop (15% of the box around it) and the box plus its centre point as the prompt. The
  outline may reach 10% past the box, gets a margin of ~2% of the area's size so its edge never
  shows a sliver of what's under it, and has its holes filled. It runs in the background like the
  body shape (`body_refresh_ms`) and follows the picture in between.
- **Model.** MobileSAM re-exported for 512-px input with its encoder in half precision
  (`models\segment\mobile_sam_512.encoder-fp16.onnx` 14 MB + `mobile_sam_512.decoder.onnx` 16 MB,
  made by `tools\export_mobile_sam.py` from MobileSAM's own `mobile_sam.pt`, Apache-2.0). Each
  close crop is a small part enlarged, so 1024 px added work but no detail. Per box on the explicit
  screenshots, against rembg's 1024-px MobileSAM (the `object` model): 17 ms instead of 75, covers
  82% of each detection box instead of 79% (under half covered: 2% of boxes instead of 12%), and
  reaches past the box less (31% of its area instead of 39%). Without these two files the exact
  shape uses the `object` model.
- **Speed.** Also:
  - each box's outline is remembered and only worked out again when the picture under it
    changes; a still picture costs nothing after its first outlines. The remembered outline is
    found again where its picture has moved to (see [Holding still](#holding-still));
  - a new area is outlined at once (not at the next `body_refresh_ms`), new boxes first, and each
    area's outline is drawn as soon as it's ready;
  - MobileSAM may use at most 35% of the graphics card's time (with the fast model ~20 boxes a
    second), and it waits (up to 50 ms) for a scan in progress to finish, so detection always goes
    first. Boxes it hasn't got to keep their oval, or their last outline, until a later round: on a
    page of 23 thumbnails, 39 outlines were made in its first 1.5 s.
  - its picture goes to the graphics card as bytes and is normalised there, with the padding
    kept exactly zero: 9.2 ms a box instead of 12.1, the same outlines (December 2026, on its own:
    6.7 ms for the encoder and 1.2 ms for the decoder);
  - Tried and not used: sharing one crop between boxes (coverage fell from 79% to 18-61%), half
    precision of rembg's model (broken outlines), the Intel graphics (~500 ms a box), the CPU (~310
    ms), and NVIDIA's CUDA engine (onnxruntime-gpu 1.32) instead of DirectML: slower here, 32 ms
    against 15 for the 512 encoder and 7.5 against 5.7 ms for HotScreen. TensorRT 10.14 (fp16,
    the version onnxruntime-gpu 1.32 is built for) was measured too: the 512 encoder in 4.5-5.9 ms
    against DirectML's 9.1-9.8 (fp16), HotScreen no faster (5.3-5.4 against 5.1-5.5 ms), the
    decoder the same (1.3-1.6 ms). ~4 ms a box isn't worth ~2.9 GB of NVIDIA-only libraries, a
    second runtime (it can't share the app's environment with DirectML's) and a ~5-minute engine
    build per model on first use.
- **Misses.** If MobileSAM finds less than 75% of the oval inside a detection box, that box gets
  the oval instead, since a miss must never uncover a detection. (It was 40%: on a close-up the
  outline could then take in a third of the part and still count.) A box near that line doesn't
  flick between the two: one that has its oval keeps it until the outline covers 83%, and one
  with an outline gets the oval only below 67%. Until an area's first outline
  arrives (a fraction of a second), and if MobileSAM is missing, areas have the rounded shape.
- **Words** found by OCR keep the rounded shape: they have no outline to follow.
- **Box size** decides how much room the outline gets, and how big the oval is that covers a part until its outline is
  there. (Before 23 December 2026 it did nothing here, and every size worked like `normal`.)

  | Size | Room around what was found (share of the strictness level's padding) | First oval |
  |---|---|---|
  | `normal` | 50% | through the corners of that box |
  | `smaller` | 40% | 1.3 x the box |
  | `snug` | 30% | 1.25 x |
  | `tight` | 20% | 1.2 x |
  | `barely` | 13% | 1.15 x |

  At `tight` and `barely` a censor is also let go sooner: after 6 or 4 scans in a row (and at least a quarter of a second)
  that found nothing there, not only after `hold_ms`. A place that couldn't be looked at closely yet doesn't count. And a
  box is drawn with half the level's padding on top while it's uncertain: the picture under it was just replaced, or no
  scan has found it again for 0.12 s.
- **Old boxes go when they're replaced.** When a scan finds a part again, older boxes of the same part that are at least 60%
  inside the new one go at once. They used to stay until `hold_ms` ran out: on moving video 16-21 boxes were drawn where a
  fresh look found 3.
- **Close-up models (optional, not included).** If `models\parts\close\` holds a segmentation model for a part
  (`breasts.onnx`, `female_genitals.onnx`, `male_genitals.onnx`: YOLO segmentation, 320-px input), it draws that part's
  outline from a close crop, and MobileSAM does the rest. Its outline counts only if it fills 15% of the box and spans it
  from side to side; one breast of two doesn't. Only the parts being censored are loaded, one at a time, after
  censoring has started: loading one stops the whole program for about half a second.
- **Belly** (`show_belly`): nothing to cut out, an exact shape doesn't reach it.

Measured on 43 parts the detector found in explicit screenshots (normal strictness, the fast
outline model):

| Part | Share of its detection box covered: median (lowest) |
|---|---|
| Breasts | 94% (82%) |
| Butts | 96% (80%) |
| Female genitals | 100% (79%) |
| Male genitals | 87% (77%) |
| Anus | 100% (100%) |

The rest of each box is mostly background around the part; an oval drawn in a box covers 79% of
it. The exact shape is 59% of the rounded shape's area (58–69% per screenshot) and 87% of the body
shape's (MobileSAM). 14 of 85 boxes got their oval. The real worker loop with this shape on
a moving picture drew a censor in 509 of 511 drawings, with no errors.

Timed in the real worker loop on in-memory frames (explicit screenshots appearing on a dark screen,
RTX 3060, while the censor itself ran on four monitors):

| | First censor (median) | Exact shape (median) | 90% of parts covered within | Outline round | Scan |
|---|---|---|---|---|---|
| First version (every box, every refresh, 1024 px) | ~45 ms | - | 375 ms | 0.2-0.9 s (0.4-3 s live) | 80-145 ms |
| Remembered outlines, 35% share | 41-46 ms | ~205 ms | 196-236 ms | 66-133 ms | 20-75 ms |
| **+ 512-px half-precision model** | **29 ms** | **100 ms** | **105 ms** | **29-70 ms** | **19-54 ms** |

With the rounded shape, 90% of parts are covered within 132-151 ms (was 163-184: scans no longer
wait behind background work between their zoom-in checks). Outlines take turns on the graphics card
with small-content tiles where something new appeared, and go ahead of the other tiles.

The prompt and crop were picked by measurement, prompted with the padded boxes the censor draws:
the centre point took parts found under 30% of their box from 7–36% to 0–7% (breasts 33% to 0%,
butts 36% to 7%), and the close crop covered more of each detection than half a box of context.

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
- GPU work runs in small pieces (NudeNet: 9 images; HotScreen: one) through a fair queue: a main
  scan goes ahead of small-image work, from any monitor.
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

## Holding still

The censor stays put on a still picture and moves with the picture when it moves, without
wobbling, flickering or a shimmering mosaic:

- **The mosaic moves with the picture.** Pixelate, blur, frosted, veil and pulse work on a grid of
  blocks fixed to the picture, not to the censor's box. Before, the blocks were counted from the
  box's corner and sized from the box, so whenever a box moved or changed size by a pixel
  (smoothing, each scan's slightly different box), every block in it changed. Block sizes also
  come in steps (... 16, 20, 24, 28, 32, 40 ...), so a box a few pixels bigger keeps its blocks.
- **Outlines hold still with the picture** (body and exact shapes). Each outline is placed where
  its picture is and moved along with it, never stretched over the area's box, so the box
  growing and shrinking doesn't reshape it; a moving one is also drawn where its picture will be
  when the drawing reaches the screen. The exact shape's margin and smoothing are worked out once
  per outline. A remembered outline is put where the picture under it is now (found by phase
  correlation), not on each scan's slightly different box, and is still recognised after the
  picture has moved (before, a box that had moved a third of its size lost its outline and fell
  back to its oval until MobileSAM got round to it again).
- **No flicker between outline and oval** (see Misses above), and **quick results don't move
  boxes**: a scan's quick first result only adds new boxes (see
  [detection](detection.md#precision-zoom-check-confirmation-per-part-scores)).

Measured in the real worker loop on in-memory frames (nothing shown on screen): the 7 explicit
screenshots, each panned 150 px back and forth, exact shape, pixelate, comparing each drawing with
the one before in the picture's own coordinates (two runs each for "after"):

| | Before | After |
|---|---|---|
| Share of the shape that changes per drawing at 120 px/s: median / 90th percentile | 1.38% / 11.3% | 0.26-0.34% / 3.8-4.1% |
| ... at 240 px/s | 1.71% / 12.4% | 0.37-0.41% / 3.4-4.0% |
| Mosaic change per drawing where it stays covered (0-255), 120 px/s: median / 90th | 3.0 / 9.0 | 0.2 / 3.4 |
| Still picture: shape change median / 90th | 0.01% / 0.06% | 0.01% / 0.05% |

Time to censor is unchanged (first censor 26 ms, exact outline 88 ms, median). What's left is
mostly real change: MobileSAM outlining a box afresh when the picture under it changes, and boxes
appearing or going.
