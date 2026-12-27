# How it works and speed

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [How it works](#how-it-works)
- [Speed](#speed)
- [Known limitations](#known-limitations)

## How it works

```
 Windows shows  ─▶ converted on ─▶ changed? ─no─▶ reuse last result (costs ~nothing)
 a new frame       the graphics      │yes
 (desktop          card, copied      ├─▶ whole-screen scan ─▶ HotScreen (ONNX, DirectML) ─▶ zoom check ─┐
  duplication)     to memory         │   (new content at once; else up to 30x/s, 15x/s on video)        │
                                     ├─▶ small-content scan: tiles that just changed first, ────────────┤
                                     │   then the others over and over (balanced: 0.6 s)                ▼
                                     └─▶ follow the censored areas with the moving picture ─▶ pad + hold ─▶ censor ─▶ overlay
                                         (up to 60x/s; scan results are moved to "now" too)               style
 mss grab ─▶ RapidOCR text finder (about once per second) ───────────────────────────────────────────────┘
```

| Part | File | Notes |
|---|---|---|
| Capture | `censor/gpu_capture.py`, `censor/capture.py` | DXGI desktop duplication, waking the censor when Windows shows a new frame; the graphics card converts it (16-bit colour on HDR monitors) and copies it to memory. If that can't open a monitor: duplication through `windows-capture`, then Windows Graphics Capture (checked to show the same picture), then `mss` |
| Following | `censor/tracking.py` | moves censored areas with the picture between scans (optical flow; a search of the whole screen after a jump), so boxes keep up with video and scrolling |
| NSFW detection | `censor/detector.py` | HotScreen YOLO11 (default) or NudeNet models, tiled; GPU with automatic CPU fallback (see [Detection models](detection.md#detection-models)) |
| GPU choice | `censor/gpu.py` | lists graphics adapters; `python -m censor.gpu` |
| Text detection | `censor/ocr.py` | RapidOCR (PaddleOCR models); a line containing a blocked word is censored |
| Zoom check | `censor/zoom.py` | looks at each find again on a sharp crop (see [Precision](detection.md#precision-zoom-check-confirmation-per-part-scores)) |
| Decision logic | `censor/worker.py`, `censor/decide.py`, `censor/regions.py` | label list, per-scan scores, cross-scale check, padding, merging, hold time |
| Allowlist | `censor/windows.py` | skips boxes where an allowed app's window (or allowed site's tab) is what's visible |
| Drawing on the graphics card | `censor/gpu_draw.py`, `censor/d3d.py` | every style and shape as shaders, straight from the captured picture into its own window (see [Drawing on the graphics card](#drawing-on-the-graphics-card)) |
| Effects | `censor/effects.py` | every censor style (pixelate, blur, bars, tease styles...), drawn by the processor |
| Life | `censor/lively.py` | how censors come and go, wobble, pulse with the sound and chip (see [More life](look.md#more-life)); listens to the sound's loudness and the mouse button only while one of those is on |
| Teasing | `censor/tease.py` | the [teasing director](teasing.md): decides, act by act, which look the censors have. It only chooses looks, but for a part it may leave bare for a moment (`uncover`) |
| Spotlight | `censor/spotlight.py` | the spotlight tease: the whole monitor hidden but one window that moves around what's censored |
| Shapes | `censor/shapes.py` | rounded outlines that always fully cover each area, plain boxes, or "body" (follows the person's outline) |
| Body outlines | `censor/segment.py` | outline models for the body shape (U²-Net person / MobileSAM object), run a few times a second in the background |
| Sound | `censor/audio.py`, `censor/sound_delay.py` | mutes an app's sound while something in its window is censored; plays sound later in strict mode |
| Watchdog | `censor/watchdog.py` | starts screen-censor again if it's ended without Quit |
| Escalation | `censor/escalate.py` | max strictness while a porn website or NSFW-titled video is open, logged |
| Overlay | `censor/overlay.py` | topmost, click-through, transparent window with `WDA_EXCLUDEFROMCAPTURE`, so the detector never sees its own boxes; a second one in front of it for the graphics card to draw in; also draws the "Blocked" panels |
| Control panel | `censor/panel.py`, `censor/previews.py` | the window with every setting; it presses the tray menu's own switches. Its style pictures are drawn by the processor on a made-up picture |
| Control API | `censor/api.py`, `censor/presence.py` | HTTP control, lock, schedules, uptime/downtime record |
| GPU guard | `censor/guard.py`, `censor/gpu_monitor.py` | gaming mode: GPU load watch, site panels, media-player blocking |
| Network block | `censor/netblock.py`, `admin\*.ps1` | whole-PC hosts-file block while gaming, through the admin helper |
| Settings | `config.toml` | edit it, then restart (most settings also switch instantly from the control panel) |

## Speed

### Keeping up with video

On a video, detection runs about 15 times a second. Boxes used to be drawn where the picture was when its frame was captured, so they trailed behind anything moving.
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
  Boxes on one body are followed as one group. In 300 random tests it was right or said "don't
  know", never wrong.
- **Jumps.** When that has no answer (a scroll wheel notch moves a page further than optical flow can
  follow), the same picture is looked for on the whole screen (~0.6 ms, at most 4 ms a frame) and the
  censor put there. It has to match well and be clearly the best match; otherwise the box stays put
  until the next scan.
- **Scene cuts.** A box whose picture was replaced by a different one comes down as soon as a scan of
  the new picture, and the small-content scan of the tiles it's in, found nothing there: after
  ~0.1 s instead of the full `hold_ms`. Until both have looked, it stays.
- **Scan results are moved to "now"** before they're used, from the frame the scan started on to the
  newest one, so a fresh box lands where the picture is, not where it was 30–60 ms ago.
- **Moving boxes are drawn stretched ahead** in the direction of motion, to where the picture will
  be when the drawing reaches the screen: 5.5 ms and 1.7 refreshes of that screen ahead when the
  graphics card draws (at least 40 ms with exact shapes, which have no spare edge), 50 ms when the
  processor does (the best measured here for each).
- **Scans run in their own threads**, so the small-image pass (15 tiles with HotScreen, 45 with
  NudeNet) no longer stalls everything for over 100 ms every half second.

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
detection that comes and goes between scans, not lag. (This table is from before the changes under
[Reaction time](#reaction-time); see EXPERIMENTS.md for newer runs.)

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

**Latest: woken by Windows, converted on the graphics card, card kept ready.** Time from a picture
appearing to its censor being drawn, in the real loop with made-up frames (RTX 3060, exact shape,
pixelate, no other copy running), median / slowest 5%:

| | Before | Now |
|---|---|---|
| One SDR monitor | 19 / 25 ms | **11 / 15 ms** |
| One HDR monitor | 27 / 37 ms | **11 / 14-16 ms** |
| Four monitors playing video | 14 / 29 ms | 14-15 / 20-21 ms |
| Small pictures on a page, covered within 100 ms | 11-22% | 57-67% |

- **No more asking for frames.** The loop used to look for a new frame 120 times a second. Now a thread
  per monitor sleeps until Windows shows one (`censor/gpu_capture.py`), and the loop is woken at once.
- **The graphics card converts the frame**, HDR included, instead of the processor (~8 ms per HDR frame
  before). The result is identical, value for value.
- **The card stays ready** (`[nsfw] keep_gpu_ready`, the default). After a quiet moment a card slows
  itself down, and the next scan took 9-49 ms. A tiny job every 4 ms keeps it awake, so that scan takes
  ~4 ms, for ~26 W more while the screen is quiet. It stops while paused and after 10 minutes without
  keyboard or mouse. Turn it off to save the power.
- **Small things are looked for right where the picture changed**, before the rest of the screen, and
  each find is censored as soon as it's confirmed.

**Drawing on the graphics card** (below) came after this table. With it, measured again with a longer
gap between the pictures and nothing else running, median / slowest 5%:

| | Drawn by the processor | Drawn by the graphics card |
|---|---|---|
| One SDR monitor | 10.5-10.7 / 14-15 ms | **9.3 / 12 ms** |
| One HDR monitor | 11.4-12.0 / 14 ms | **10.0 / 12 ms** |
| Four monitors playing video | 15.2-16.1 / 26-28 ms | **13.5-13.7 / 24-27 ms** |

Exact outlines take longer, as finding and checking parts goes first; until then the part is under its oval.
Since each outline is handed over as soon as it's there, they arrive after 35-49 ms on one SDR monitor (43-53 before)
and 50-66 ms with four busy ones (70-89 before), median.

### Drawing on the graphics card

`[overlay] gpu_drawing` (on by default, also in the tray and the API). The captured picture is already on
the graphics card, so the censor is made there too: the detection loop only sends what to draw (places,
small outlines, style, how fast it's moving), and shaders do the rest, straight into a see-through window
of its own that Windows puts on the screen (DirectComposition). No picture goes back and forth.

| | Drawn by the processor | Drawn by the graphics card |
|---|---|---|
| Drawing one frame of censors (exact shape, ~1.5 megapixels, moving): median / slowest 10% | 6.3-6.5 / 11 ms | **0.7 / 1.3 ms** |
| Change in the censor's shape from one refresh to the next, picture moving at 120 px/s: median / slowest 10% | 0.8-1.0% / 1.1-2.3% | **0.0-0.1% / 0.2-0.8%** |

- **It keeps up by itself.** Every new picture redraws a moving censor at once, where the picture has got
  to by then, without waiting for the detection loop. A new censor is drawn at once; one that only moved a
  few pixels since the last drawing waits for the next refresh.
- **It looks the same.** All styles, shapes, strengths, the face styles, the spotlight and allowlist
  cut-outs were compared with the processor's drawing pixel by pixel, off screen. Hiding styles differ by
  0-4 levels of 255 on average (TV noise and frosted glass are random in both); a censor's edge can
  differ by about a pixel. In 5,258 random boxes no pixel of a box (body shape: of its oval) was left open.
- **Things that move by themselves** (`pulse`, `heartbeat`, `glitch`, `peek`, smoke, a beating edge, a censor that's zipping shut) run on a clock of
  their own, up to 120 drawings a second, without the detection loop.
- **It doesn't jump.** An outline that's redone or a censor that goes fades out under the new one
  (`fade_ms`); the new one is there in full from the first drawing.
- **If the card can't** (a driver restart, no Direct3D 11), the processor's drawing takes over with
  nothing uncovered in between (8-12 ms, in a test with made-up failures), and the card is tried again a
  minute later. Turning the setting off does the same.
- **What's left to wait for** is a detection already running on the card, which can't be interrupted: about one
  drawing in ten is finished ~8 ms later because of it.

### Strict mode

`[overlay] strict` (off by default; tray > Strict mode, and the API). It can also switch itself on
[while a porn site or video is open](self-control.md#strict-mode-by-itself). Without it the censor is drawn over
the live screen, so something new shows for a frame or two before it's covered. With it, the censor's
window isn't see-through any more: it shows **its own copy of the screen, a moment late, and only pictures
whose scan is done**, with the censor already on them. What the detector finds is then never seen
uncovered. What it misses still is: strict mode closes the time gap, it doesn't make the detector better.

How a picture gets there:

1. A picture is taken and a copy of it kept on the graphics card.
2. It's scanned. Finds the scan isn't sure of are covered straight away; a closer look at them runs beside
   it, and uncovers them on a later picture if it says no. The spot isn't covered again for half a second then.
3. It goes up `strict_delay_ms` (20-1000) after it was on the real screen, or as soon as the scan is done if
   that's later.
4. New content (a new page, a cut) also waits for the small-content scan of the places that changed, up to
   `strict_small_ms`. What that scan finds late is put on the pictures still waiting, too.

**With a delay of 100 ms or more it looks ahead** (`censor/lookahead.py`):

- **Pictures are taken, scanned and drawn at the same time**, each by a thread of its own, so a slow moment costs no
  pictures. With a shorter delay the next picture is only taken once this one's scan is over.
- **Finds go back.** A part the detector only sees when it has turned to the front is followed back, picture by
  picture, through the ones that still wait, and covered from the moment it came in. It stops at a cut.
- **So do outlines.** A censor has its exact shape from its first picture on, and each picture gets the last outline
  made before it and the first one made after it.
- **Doubts are settled first.** Something it isn't sure about is looked at closer before its picture goes up.
- **Small content** is scanned everywhere up to 5 times a second, on a busy screen too.

On real videos the tuning never saw (5 clips, 30 s, exact shape, barely; only about 20 moments with parts, so take the
shares as rough):

| | 150 ms, before | 1 second, now |
|---|---|---|
| Pictures shown, of 1800 | 1088 | 1777 |
| How much of each part is covered | 95.0% | 96.5% |
| Parts less than half covered | 8.3% | 0% |
| Area blocked, compared with the parts | 6.7x | 3.9x |
| Rough first shape still showing | 91% of the time | 0.5% |

A second takes about 0.5 GB of memory and 0.5 GB on the graphics card for a 1920x1080 screen; a shorter delay gives it
back. After a scene change an old censor can stay up to about 0.7 s where the new scene hasn't been fully looked
at. Measured with one screen in normal brightness; not yet with four screens or HDR at the longer delays.

Measured in the real loop with made-up screens, off screen, with short delays (RTX 3060):

| | Behind the real screen, median / slowest 5% | Pictures a second |
|---|---|---|
| One SDR monitor, video | 20.5 / 22 ms | 60 (all of them) |
| One HDR monitor, video | 20.6 / 21.5 ms | 60 |
| Four monitors playing video | 40 / 47 ms | 30 on each |
| New content (a new page, a cut), as it waits for the small-content scan | 124 / 134 ms | |

On top of that comes the wait for the next refresh of the monitor (4 ms at 240 Hz, up to 17 ms at 60 Hz).

On real video with many cuts, played at 60 pictures a second, 37 a second get through with a delay of 20 ms, and new
scenes come up ~0.1 s late. From 100 ms on nearly all of them do.

So 20 ms suits everyday use, 150-300 ms suits watching videos, and a second is for watching with the best censoring.

What it does to everything else:

- **Mouse pointer:** not delayed, Windows draws it itself. It runs a little ahead of what it points at.
- **Typing, dragging, games:** they react that much later. 20 ms is about one refresh of a 60 Hz
  monitor; 150 ms you will notice; with a second it's hard to use anything, so keep that for watching. A game on the allowlist that fills the screen is shown directly, without any delay.
- **Allowlisted windows:** delayed like the rest, not censored.
- **Sound:** played later too, so it stays with the picture (see [Sound](apps-and-games.md#sound-in-strict-mode)).
- **HDR:** shown as normal brightness: highlights lose their extra glow while strict mode is on.
- **DRM video** (Netflix and the like): black, as screen captures don't get it.
- **Screenshots and recordings:** while one is made the real screen shows, censored the usual way.
- **The Start menu, notifications** and the other top layers of Windows are above the copy, so not delayed
  (and not censored, as always).
- **OCR words** are found about a second later, so those can still show first.
- **When a scan hangs** for more than a second, strict mode gives way: the real screen shows, censored the
  usual way, until the scan is back. A scan that ends in an error counts as done with nothing found.
- It needs detection on the graphics card and `gpu_drawing`; otherwise it stays off and the log says so.

**Before that: the whole path from picture to censor reworked.** Measured in the real worker loop on
in-memory frames (the explicit screenshots appearing on a dark 1920x1080 screen, exact shape,
pixelate; RTX 3060 shared with a running copy of the censor on four monitors; i7-13700K):

| | Before | Now |
|---|---|---|
| A picture appearing -> its censor drawn (median of 2-4 runs) | 28-30 ms | **15-19 ms** |
| ... of which the detection scan | 7.6 ms | 4.8 ms |
| One whole-screen detection on its own (median of 38 frames) | 6.8 ms | **4.0 ms** |
| The offline detection scoreboard, per frame (whole screen + tiles) | 121 ms | 72 ms |
| Drawing one frame of censors (exact shape, ~1.3 megapixels, moving picture): median / slowest 10% | 11.5 / 21.4 ms | **4.6 / 8.8 ms** |
| MobileSAM, per box (exact shape) | 12.1 ms | 9.2 ms |

Detections are identical (the offline scoreboard gives the same 349 of 440 parts, the same strays
and fit), MobileSAM's outlines are pixel-identical, and the shapes cover every box as before.

- **The scan's picture goes to the graphics card as bytes.** The model is given the letterboxed
  picture as it is and converts it on the card (detector._u8_model): 1.2 MB to upload instead of
  4.9 MB of floats, and three passes over it less on the CPU. The letterbox is kept from one scan to
  the next, only the picture rewritten. The model run went from 4.6 to 3.2 ms, its preparation
  from ~3 to ~0.5 ms. MobileSAM's encoder does the same (segment._sam_u8_encoder), with its padding
  kept exactly zero. Both need the `onnx` package, which the installer adds for the half-precision
  models; without it everything runs as before.
- **The loop reacts sooner.** A scan's result is drawn on the frame in hand at once, instead of
  first capturing and converting a new frame; with nothing on screen to follow the loop waits for
  the scan instead of capturing frames it can't use; a scan is handed its frame before the rest of
  the loop's work on it; the outline model gets its work only after the censor is drawn; and the
  frame's tracking pyramid is only made when motion is first measured on it (a result drawn on
  its own frame never needs it).
- **Drawing writes each pixel once.** Pixelate is worked out at block size and enlarged straight
  into the image the overlay paints (effects.into), with the shape as its alpha: one pass where
  five were (the effect at full size, a mask merge, a multiply, a colour conversion, a copy). The
  image memory is reused once the overlay lets go of it (no page faults), the rounded shapes are
  remembered by the boxes' places relative to each other, the exact shape's outlines come one per
  box so their finishing (margin, smoothing) is worked out once per MobileSAM run instead of every
  round, and the check of how much of each box an outline covers samples the box instead of
  resizing the whole area.

**Scanning fewer screens** (tray > Screens to scan, `[capture] monitor`) mostly saves work, not
time: every monitor has its own detection thread, and they only share the graphics card. Measured
the same way, with three other screens playing video (each scanned 13.5 times a second plus the
small-content pass): a picture on the remaining screen was censored after 17.2-17.5 ms median,
against 14.0-16.6 ms with no other screens. With a game holding the graphics card at 99%, every
screen's scans slow down a lot, and the fewer screens there are, the fewer scans wait in line;
gaming mode (GPU guard) is the setting for that.

**How far this can go.** Most of what's left is fixed by the hardware and the way the screen
works:
- **The picture has to be captured first.** In this measurement a new frame comes every 8.3 ms
  (120 per second), so a picture waits 4.2 ms on average (5.8 ms median, measured) before anything
  can see it; on a real monitor it's up to one refresh (16.7 ms at 60 Hz), and the censor then shows
  at the next refresh after it's drawn. That alone is more than 1/20 of the old 29 ms.
- **The detector itself.** One run of the model is 21.45 billion operations (counted from the
  file). The RTX 3060's tensor cores peak at ~51 trillion a second in half precision, so even a
  perfect runtime needs 0.42 ms for it, plus ~0.16 ms to read a 1080p frame from memory to shrink it
  and the upload: ~0.6 ms, almost all of a 10x target (0.68 ms) with nothing left for anything
  else. DirectML takes ~3.0 ms of graphics-card time for it (14% of that peak); TensorRT wasn't
  faster here either (see [look.md](look.md#exact-shape)).
- **Drawing on the processor.** Each censored pixel has to be read from the picture (3 bytes) and written for the
  overlay (4), and Qt then reads it again and blends it into the window (12 more): ~19 bytes a
  pixel, 26 MB for a 1.37-megapixel frame of censors. One CPU core moves ~39 GB/s (measured), so
  that's 0.67 ms before any arithmetic, and 87% of a 15x target (0.77 ms). That's why it's now
  [done on the graphics card](#drawing-on-the-graphics-card) instead.

**Earlier still (with an animated wallpaper running, HotScreen, the GPU shared with a second copy of
the censor):** a photo appearing was covered after **49 ms** median (34–86), down from 99 ms (5–123).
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
  - **HDR monitors** send 16-bit linear colour through duplication. screen-censor turned it into
    8-bit itself, with white at the monitor's "SDR content brightness" (read from Windows), because
    that is how Windows shows the censor. Windows' own 8-bit captures (Graphics Capture, `mss`) make
    anything an app draws in HDR, such as videos and images in Chrome, up to 4x too bright, so
    censors over it used to look much brighter than the picture. The conversion takes about 8 ms per
    changed 1080p frame. The console prints `capture: dxgi-hdr (HDR monitor, SDR white ... nits)`.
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

## Known limitations

- **Latency.** A censor is drawn about 9-14 ms after something appears (median on the test PC, the
  slowest 5% 12-27 ms) and shows on the next screen refresh, so new content can be visible for a
  frame or two. Small things can take longer (a thumbnail ~55-70 ms), and OCR takes about 1–2 s.
  [Strict mode](#strict-mode) closes that gap by showing everything a moment later.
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
  within a second rather than stopping; that monitor's censors are down for that second.
- **Display scaling.** Alignment was verified only on your monitors at 100% scale. If you use 125%
  or 150% scaling, re-run `tools\check_overlay.py`.
- The detectors make mistakes both ways. On held-out test material HotScreen caught 88% of exposed
  parts in still pictures and 93% in video frames. With NudeNet, tiling makes it more sensitive in both
  directions; in testing, something on a game screen scored 0.26–0.37 as
  "exposed", and once crossed 0.40. Add the game to `[allowlist] apps`, or raise `min_score`
  (try 0.5).
- Allowlisted apps running as administrator can't always be identified by a normal-user process.
  Those are never treated as allowed, so they stay censored (the safe way round).
