# How it works and speed

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [How it works](#how-it-works)
- [Speed](#speed)
- [Known limitations](#known-limitations)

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
| Capture | `censor/capture.py` | DXGI desktop duplication (`windows-capture`), which reports unchanged frames, in 16-bit colour on HDR monitors; Windows Graphics Capture wherever duplication can't open a monitor (checked to show the same picture); `mss` as a fallback |
| Following | `censor/tracking.py` | moves censored areas with the picture between scans (optical flow), so boxes keep up with video |
| NSFW detection | `censor/detector.py` | HotScreen YOLO11 (default) or NudeNet models, tiled; GPU with automatic CPU fallback (see [Detection models](detection.md#detection-models)) |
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
  - **HDR monitors** send 16-bit linear colour through duplication. screen-censor turns it into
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
