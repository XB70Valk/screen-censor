# Experiments

Every experiment, kept or not, with the numbers it gave. Newest phase last. Times are medians unless
marked otherwise; p95 means 95% of cases were faster. "Drawn" means the censor picture is finished
in memory. Nothing here includes the time Windows then needs to put it on the monitor, unless it says so.

Test material is private and not part of this repository. Tests print numbers only: images and videos
are never shown, copied, saved or uploaded.

## Phase 0: baseline (2026-12-22)

**Setup.** i7-13700K, RTX 3060 12 GB, Windows 11. Four monitors, all on the RTX 3060: 1920x1080 at
60 Hz, 2560x1440 at 60 Hz, 1920x1080 at 240 Hz HDR (SDR white 320 nits), 1920x1080 at 144 Hz.
onnxruntime-directml 1.24.4. No other copy of the censor was running and no game was open. An
animated wallpaper and a browser were (about 13-47% graphics-card load). Settings unless noted:
very_strict, thorough, exact shape, tight, pixelate. No app code was changed in this phase.

### 0.1 Existing benchmarks, unmodified, three rounds

| Metric | Docs said | Round 1 / 2 / 3 | Target |
|---|---|---|---|
| Picture appears -> drawn, median | 15-19 ms | 15.8 / 15.7 / 14.3 ms | 8 ms, p95 12 ms |
| Same, 3 other busy monitors, median | 15-17.5 ms | 18.0 / 16.6 / 19.9 ms | |
| Same, slowest 10% | | 21.8 / 19.6 / 22.0 ms | |
| Drawing one frame, median | 4.6 ms | 4.77 / 5.08 / 4.82 ms | 1 ms |
| Drawing one frame, slowest 10% | 8.8 ms | 10.65 / 9.70 / 10.26 ms | 2 ms |
| Exact shape ready, median | 88-100 ms | 67 / 58 / 62 ms | 25 ms |
| Shape change per drawing, 120 px/s, median | 0.26-0.34% | 0.00 / 0.01 / 0.00% | 0.1% |
| Same, slowest 10% | 3.8-4.1% | 0.94 / 1.15 / 0.82% | 1% |
| Shape change, 240 px/s, slowest 10% | 3.4-4.0% | 2.31 / 1.97 / 1.75% | |
| Drawings per second while moving | 50-65 | 52.9 / 55.0 / 55.3 | every refresh |
| Parts caught, old scoreboard (one run) | 349/440 | 349/440 | 430/440 |
| Small parts, 140 px (one run) | 52/110 | 64/110 | 100/110 |
| Stray censors, old scoreboard (one run) | 76 | 92 | 15 |
| Box fit, old scoreboard (one run) | 0.88 | 0.87 | 0.95 |
| Clothed butts, one frame (0.10) | 82/140 | 88/140 | 126/140 |

These benchmarks feed ready-made pictures to the loop, so they skip the real screen's colour
conversion. 0.2 includes it.

### 0.2 One frame, stage by stage

The real loop with real conversion costs, 100 pictures per run. Milliseconds since the picture
appeared, p50 / p95 / p99.

| | 1 monitor SDR, quiet | 1 SDR, busy | 1 HDR, quiet | 1 HDR, busy | 4 SDR, busy | 4 HDR, busy |
|---|---|---|---|---|---|---|
| New frame noticed | 9.0 / 14.7 / 15.2 | 9.8 / 25.5 / 27.8 | 8.0 / 15.0 / 15.6 | 8.4 / 27.2 / 34.4 | 8.1 / 21.3 / 27.2 | 9.6 / 26.4 / 37.3 |
| Captured and converted | 11.1 / 17.0 / 17.8 | 12.2 / 27.7 / 30.0 | 19.4 / 26.4 / 27.0 | 17.9 / 36.4 / 43.6 | 11.1 / 24.3 / 29.9 | 20.1 / 38.6 / 49.0 |
| Detector done | 16.4 / 22.8 / 25.6 | 15.5 / 28.0 / 29.6 | 25.3 / 31.7 / 33.8 | 20.5 / 30.8 / 34.7 | 17.1 / 28.6 / 34.1 | 25.2 / 33.7 / 37.6 |
| **Censor drawn** | **19.8 / 26.9 / 28.3** | **17.9 / 32.8 / 38.4** | **28.5 / 35.3 / 37.0** | **20.0 / 36.3 / 45.3** | **15.6 / 32.8 / 42.4** | **22.4 / 43.4 / 52.0** |
| Zoom checks done | 32.7 / 57.9 / 73.0 | 31.3 / 59.1 / 63.9 | 41.8 / 64.9 / 66.6 | 37.1 / 69.6 / 76.5 | 37.3 / 69.8 / 80.3 | 43.5 / 80.2 / 91.1 |
| Exact outline drawn | 61.6 / 122 / 169 | 30.8 / 87.5 / 97.7 | 74.5 / 130 / 159 | 34.6 / 116 / 166 | 26.0 / 101 / 147 | 26.2 / 164 / 196 |

All 100 pictures were censored in every run. On busy screens some steps show a lower time than the
one before them, because a censor already up from an earlier frame can cover the new picture.

Steps on their own (p50 / p95 / p99, 4 HDR monitors busy): copy out of the capture 2.3 / 3.1 / 3.5,
HDR to 8-bit 7.7 / 10.1 / 11.3 (SDR colour conversion 1.2 / 1.6 / 2.0), shrink to the detector's size
0.7 / 1.7 / 2.5, wait for the card 0.2 / 6.5 / 9.8, detector 3.6 / 6.8 / 7.9, zoom check
23 / 65 / 163, following one group 0.7 / 2.3 / 3.4, shapes 1.6 / 8.4 / 11.9, drawing one frame
4.3 / 11.7 / 15.1, outline encoder 7.0 / 10.6 / 11.4, outline decoder 1.5 / 3.4 / 4.4.

Known waits, from the code: the loop asks for a new frame 120 times a second instead of being woken
(up to 8.3 ms); one detector run at a time per card; results cross two threads; Qt hands the picture
to the window thread.

### 0.3 Capture: today's path against staying on the card

Real monitors, 12 s each. A = today (poll, copy to memory, convert, shrink on the processor). B = a
prototype (Windows wakes it, a shader converts and shrinks, only the 640x640 result is read back).

| Monitor | A, frame to detector input | B, frame to detector input | B, shown by Windows -> input |
|---|---|---|---|
| 1080p SDR | 2.9 ms (p95 3.7) | 1.2 ms (2.5) | 1.3 ms (2.6) |
| 1080p HDR | 10.0 ms (p95 12.4) | 1.9 ms (2.4) | 2.0 ms (2.6) |
| 1440p SDR | too few frames | 1.2 ms (2.4) | 1.3 ms (2.7) |

A also waits to notice the frame, which its column leaves out. On the 60 Hz SDR monitor both gave
the same picture, value for value. HDR was switched off on that monitor before its repeat run, so
the HDR conversion was checked on made-up HDR pictures instead: identical at 1080p, and never more
than 1 level of 255 apart at 1440p. The HDR timings are from one run.

### 0.4 Detector: input size, batching, idle card

| Input | small model | nano model |
|---|---|---|
| 384x640 (screen-shaped, no grey bars) | 2.43 ms | 1.95 ms |
| 640x640 (today) | 3.25 ms | 2.28 ms |
| 544x960 | 4.29 ms | 2.73 ms |
| 736x1280 | 7.07 ms | 4.61 ms |
| 1088x1920 (full 1080p detail) | 15.02 ms | 10.29 ms |

- Batching barely helps at 640x640 (2.68 ms an image at 8 against 3.25 alone) but halves the cost of
  small crops: 320x320 costs 0.78 ms at 8 against 1.64 alone.
- **An idle card is slow.** After 100 ms without work one run takes 11.9 ms (p95 21), after 2 s
  26.8 ms (p95 61), against 3.5 ms when busy, because the card lowers its clock. A tiny run every 4 ms
  keeps it at 4.7-6.1 ms (p95 7.4-8.7). Every 16 ms is not enough (9.8-11.8 ms).
- Leaving the input on the card saves nothing by itself (3.27 against 3.33 ms).

### 0.5 Drawing on the card (prototype, off screen)

A mosaic over 1.37 megapixels with a mask: 0.12 ms on the card, 0.07 ms of processor time. With a
full-screen mask upload every frame: 0.42 ms. It leaves out working out the shapes and putting the
result on the monitor.

### 0.6 Outline models

MobileSAM today: encoder 6.69 ms + decoder 1.19 ms for each part. U2-Net person outline: 23.9 ms
(the docs say ~37). A YOLO11s model that gives boxes and outlines together, full precision: 9.9 ms at
640x640 and 6.3 ms at 384x640 for everything on screen; 2.4-2.5 ms a crop in batches of 320x320.
In half precision that model
takes 5.8 ms at 640x640 (p95 7.3), 3.8 ms at 384x640, 12.7 ms at 736x1280, and 1.35 ms a crop in
batches of eight 320x320. The part models at hand miss genitals often and have no butt class, so
they show the speed, not a finished replacement.

### 0.7 Following

Known shifts of 60 groups of real parts between two frames:

| Shift | No answer | Error, median / p95 |
|---|---|---|
| 2-25 px (up to 1500 px/s), clear | 0% | 0.02 / 0.4 px |
| 15 px with motion blur or heavy compression | 0% | 0.03-0.12 / 0.7 px |
| 15 px, half hidden | 2% | 1.0 / 15 px (15% wrong by over 4 px) |
| 60 px jump | 23% | 0 / 0 px |
| 120 px jump (about one wheel notch) | **83%** | 0 / 0.4 px |
| 300 px scroll | **97%** | wrong half the time it answers |

### 0.8 Coverage while moving (in memory, 60 Hz)

The area censored while the picture stood still, checked at every refresh against the newest drawing
finished by then. Average / worst 5% of refreshes.

| Speed | Rounded, normal size, strict | Exact, tight, very_strict |
|---|---|---|
| 150 px/s | 99.6% / 93.8% | 98.2% / 75.1% |
| 400 px/s | 98.3% / 69.3% | 97.0% / 62.4% |
| 900 px/s | 96.4% / 47.1% | 87.1% / 61.7% |
| 1500 px/s | 96.5% / 59.8% | 88.5% / 55.1% |

Below the documented 99.2-99.9% / 94-99.8%. That came from a test on a real monitor with a different
way of judging, so the two are not directly comparable. Settling which one is right comes before
changing the docs.

### 0.9 Scoreboard v2

The old scoreboard's answers came from the detector being tested, so it could not show parts the
detector never sees. The new one uses parts agreed by at least two of four independently trained
model families (or one that is sure in both mirror views). They are still models, not people: some
answers are wrong, and parts all of them miss are not counted. Of 75 parts in the 47 pictures, the
app's detector never saw 5 at full size.

Pictures are placed on a 1920x1080 screen at five sizes, darkened, rotated, blurred and compressed,
partly hidden, and as thumbnail pages. Exposed parts, tuning pictures (10 with exposed parts; 95%
range by resampling pictures):

| Variant | Caught | Stray censors | ms per screen |
|---|---|---|---|
| First look only | 33.6% (24-60) | 11 | 6 |
| First look 384x640 | 32.6% | 10 | 5 |
| First look 544x960 | 47.9% | 24 | 11 |
| First look 736x1280 | 56.6% | 33 | 15 |
| One look at 1088x1920, zoom check | 65.8% | 27 | 24 |
| Without the zoom check | 55.6% | 63 | 75 |
| **App today** | **67.4% (58-91)** | **43** | **80** |
| 384x640 + 1088x1920 | 59.6% | 22 | 32 |
| 736x1280 + 1088x1920 | 65.6% | 40 | 40 |
| Unlimited zoom checks | 70.8% | 45 | 75 |
| 4 / 5 rows of small tiles, unlimited zoom | 72.7 / 73.4% | 55 / 70 | 128 / 207 |
| Score limits x0.7 / x0.5 | 69.9 / 70.4% | 69 / 103 | 84 / 82 |
| Everything at once ("ceiling") | 79.2% (71-95) | 225 | 221 |

Held-out pictures, app today: 83.8% (43-99, only 4 pictures).

When each of 860 exposed parts (all pictures) gets covered: 24% by the first look, 10% after its zoom
check, 3% wait for a second scan (confirm_weak), **34% only by the small-image pass**, which runs every
0.4-0.8 s, and 29% not in one frame at all.

### 0.10 Clothed butts, one frame each

14 photos x 5 sizes x 2 places: 88/140 (87 without the zoom check). Ordinary photos wrongly covered:
5/160 (9 without). The same at strict and very_strict. Size hardly matters (20/28 at full height,
16/28 at a quarter), so more zoom will not fix it.

### 0.11 Video

Six private adult videos, 60 fps. 5-minute blocks (or alternating picks in short files) are assigned
to tuning or held-out for good. References as in 0.9.

Single frames, full screen and in a 40%-size window:

| Variant | Exposed parts caught | Stray censors |
|---|---|---|
| **App today, held-out (210 frames)** | **89.3% (87.1-91.2)** | 110 |
| App today, tuning (210 frames) | 88.6% (86.4-90.6) | 93 |
| First look only | 82.1% | 19 |
| Without the zoom check | 87.5% | 80 |
| 736x1280 + 1088x1920 | 87.8% | 67 |
| Unlimited, looser zoom checks | 88.7% | 102 |
| Score limits x0.5 | 90.8% | 314 |
| Everything at once | 90.1% | 676 |

Full screen, the zoom check loses finds (542 -> 520 of 588); in a small window it gains them
(487 -> 522). 45 of 172 breasts the other models agree on were never seen by the app's detector.

The live loop at normal speed, 39 clips of 8 s each:

| | Tuning | Held-out |
|---|---|---|
| Exposed parts covered, about 5 checks a second | 93.2% (91.5-94.8) | 93.1% (90.9-94.8) |
| Average area of a part covered | 86.5% | 86.4% |
| Parts under 10% covered | 2.5% | 2.7% |
| Covered within 1 s of a cut, or before the next | 553/628 | 660/721 |
| "Nothing to hide" moments with a censor up | 67/83 | 136/154 |

The last row is probably the 1-second hold carrying censors over a scene cut (about one cut a
second); single empty frames got one in 4 of 22 and 5 of 32. Not proven.

### 0.12 Ways content can slip through, found in the code

- An unexpected error in the detection thread clears that monitor's censors, then waits 1 s.
- A capture error does the same.
- After a second failed detector run the result counts as "nothing found", so censors expire.
- When displays change, overlays are gone for about 2 s while monitors are rebuilt.
- Different parts that overlap can be merged as one find, and only the surest label is kept.
- Gaming mode's NVIDIA fallback counts the censor's own graphics load, so heavier use could pause it.

### 0.13 Failed or thrown away

- The input-size and idle tests failed the first time: my reshaping forced a length on pieces the
  model joins later. Fixed; the reshaped model matches the original.
- Half-precision outline models failed to convert until their input size was fixed first.
- The first "1 SDR, quiet" trace overlapped other work on the processor and was run again.
- The clothed-butt test first looked for the model in the wrong place.

### 0.14 Not measured yet

- Time until a censor is visible on the monitor (needs a small test window on screen).
- What caused error 80004005 when two monitors used the card at once. Provoking it could reset the
  graphics driver and blank the screens for a moment.
- 24-hour stability.

## Plan after phase 0, ranked

Ranked by the order of priorities: nothing visible uncovered, then speed, then holding still, then
outlines, then false alarms. "Expected" figures are worked out from the measurements above, not measured.

| # | Step | Evidence | Expected |
|---|---|---|---|
| 1 | Errors never uncover: keep censors up, cover the monitor, recover | 0.12 | closes known leaks |
| 2 | Zoom check never drops a large, clear find; no limit of 6 | 0.9, 0.11 | up to +22 of 588 full screen; +3.4 points on stills |
| 3 | Full-detail look right after every change, changed areas first | 0.4, 0.9 | most of the 34% that waits 0.4-0.8 s |
| 4 | Woken by Windows, frame stays on the card, card kept awake | 0.2-0.4 | about 8-10 ms less, about 18 on HDR |
| 5 | Follow jumps and scrolling; let go at scene cuts once the new scene is checked | 0.7, 0.8, 0.11 | the 83-97% "no answer" cases |
| 6 | Overlay drawn on the card at every refresh; Qt stays as fallback | 0.1, 0.5, 0.8 | drawing under 1 ms (done: phase 2, 0.7 ms) |
| 7 | Private training of a larger model (separate, optional, never published) | 0.9-0.11 | the only way past ~79% (stills) / ~91% (video) |
| 8 | Outlines for all parts in one run | 0.6 | about 6 ms for all instead of 8 ms each; needs 7 for genitals and butts |
| 9 | Strict mode: a slightly delayed, already censored copy | 0.4 | after 3, 4 and 6 |

Not worth doing: score limits x0.5 or more small tiles (few extra finds, many stray censors).
Later, only if still needed: native TensorRT for the detector.

## Phase 1: plan steps 2-5 (2026-12-22)

Same PC and settings as phase 0. The censor was not running and no game was open. Built in a copy of
the project; "old" is the untouched project code, run alternately with the new code. Step 1 of the
plan (what happens on errors) is **not** part of this phase and is still open.

### 1.1 Keeping the card awake

One scan after a quiet spell, for different small jobs run in between (median after 0.1 / 0.5 / 2 s
of quiet; card power while idle):

| Job in between | Scan after quiet | Power |
|---|---|---|
| None (old) | 9-21 / 17-34 / 39-49 ms | 25 W |
| 256 px, every 4 ms | 5-7 / 8.5 / 11-13 ms | 34 W |
| 256 px, every 2 ms | 7.2 / 7.0 / 7.0 ms | 36 W |
| **512 px, 32x4 channels, every 4 ms (kept)** | **3.84 / 4.12 / 4.32 ms** | **52 W** |
| 512 px, every 2 ms | 3.9 / 3.6 / 4.2 ms | 92 W |
| 256 px, without a pause | worse than every 4 ms | 125 W |

It runs only while the card is free, one job a card however many monitors ask, stops half a second
after the last monitor stops asking (paused, gaming mode) and after 10 minutes without keyboard or
mouse. Checked: 139 jobs a second while wanted, 0 after, 0 with nobody at the PC.

**Gaming mode.** The NVIDIA fallback counter now subtracts the censor's own load: it read 0-8% for
everything else while the censor itself used 24-33%, so the extra work can't pause censoring.

### 1.2 Zoom check: which finds it may drop

Tuning sets only. "Big" is a find at least that many pixels in its own scan's shrunk picture; the
zoomed views can't drop those. The old rule protected finds the zoomed crop would show less than 1.5x
larger, and allowed 6 looks a scan. "None" protects nothing; every row but the old rule and the one
marked so also lifts the limit of 6.

| Rule | Stills, exposed parts (of 730) | Stray | Video, exposed parts (of 1176) | Stray | Clothed butts (of 140) | False alarms on ordinary photos (of 160) |
|---|---|---|---|---|---|---|
| Old | 492 (67.4%) | 43 | 1042 (88.6%) | 93 | 88 | 5 |
| None, still at most 6 looks | 489 (67.0%) | 32 | 1037 (88.2%) | 62 | | |
| None | 514 (70.4%) | 34 | 1036 (88.1%) | 66 | 86 | 2 |
| 100 px | 516 (70.7%) | 44 | 1052 (89.5%) | 104 | | |
| 64 px | 519 (71.1%) | 59 | 1062 (90.3%) | 112 | 90 | 5 |
| 48 px | 522 (71.5%) | 66 | 1066 (90.6%) | 119 | | |
| **32 px (kept)** | **523 (71.6%)** | **69** | **1077 (91.6%)** | **127** | **91** | **7** |

Lifting the limit gave most of the gain on stills, protecting big finds most of it on video. 32 px was
kept because missing something matters more here than a stray censor; the price is 2 more false alarms
on 160 ordinary photos. Box fit did not change (0.70 stills, 0.72 video). Starting the zoom check at 45% of the usual score
instead of 60% gave 4 more on stills and 1 more stray: not kept.

### 1.3 Capture woken by Windows, converted on the card

`censor/gpu_capture.py`. The loop used to ask for a new frame 120 times a second, then copy and convert
it on the processor. Now a thread per monitor sleeps until Windows shows a frame, a shader converts it
(HDR too), and the loop is woken. Together with 1.1, alternating with the old code, two rounds of 30
pictures each. Milliseconds since the picture appeared, p50 / p95 / p99:

| Screens | Old, noticed | New, noticed | Old, drawn | New, drawn |
|---|---|---|---|---|
| 1 SDR, quiet | 7.1 / 14 / 28, 5.6 / 13 / 14 | 0.4 / 1.7 / 1.9, 0.4 / 0.7 / 0.9 | 22.3 / 31.7 / 43.2, 16.5 / 26.3 / 29.4 | 12.2 / 20.4 / 21.0, 10.8 / 18.7 / 21.2 |
| 1 HDR, quiet | 8.8 / 15 / 17, 7.0 / 15 / 16 | 0.4 / 0.7 / 1.6, 0.4 / 1.0 / 1.9 | 38.9 / 48.8 / 53.4, 37.2 / 51.0 / 52.0 | 12.5 / 23.7 / 27.4, 14.2 / 20.7 / 21.0 |
| 4 SDR, busy | 9.8 / 23 / 76, 10 / 24 / 28 | 0.4 / 0.7 / 0.8, 0.6 / 5.1 / 51 | 22.1 / 32.9 / 101, 16.4 / 48.5 / 49.8 | 11.4 / 16.1 / 17.9, 17.0 / 47.9 / 121 |
| 4 HDR, busy | 8.3 / 24 / 66, 19 / 44 / 49 | 0.5 / 10 / 16, 1.5 / 11 / 12 | 19.2 / 42.3 / 93.9, 29.6 / 80.7 / 104 | 13.5 / 26.8 / 39.3, 14.9 / 34.5 / 40.1 |

- The second busy round was slower for old and new alike; something else on the PC was using the card.
- One picture of 30 was missed in the second busy HDR round, by the old and by the new code.
- **Same picture:** made-up HDR and SDR frames at 1920x1080, 2560x1440 and 1366x768 come out identical to
  the old conversion, value for value.
- **Losing the screen:** 20 made-up connection losses on each of the four real monitors, about 1,700
  grabs, never an empty one. When it can't come back at all, the old capture takes over after 1.1-1.2 s.

### 1.4 A crash with many censors, found on the way

With more than 12 censor pictures in use, making room in the picture memory compared two arrays with
`==` and raised an error. The loop then clears that monitor's censors and starts again about a second
later. A page of thumbnails sets it off. Fixed by comparing identity; 4,000 random requests pass where
the old code fails. On the thumbnail test below, this alone raised the parts covered from 359 to 440
of 550. The comparisons below use the old code **with** this fix, so they show the other changes only.

### 1.5 A full-detail look right after a change

The small-content scan now starts with the tiles whose picture just changed, instead of waiting for its
turn every 0.4 s (0.8 s on a busy monitor). Eight pictures of 200-300 px appear at once, 18 pages, 550
exposed parts; time until a part is at least half covered:

| Screen | Code | Within 50 / 100 / 200 / 400 ms | Median | Slowest 5% | Covered at all |
|---|---|---|---|---|---|
| Quiet | Old | 9-10 / 11 / 55-67 / 75% | 164-182 ms | 708-721 ms | 80.0% |
| Quiet | **New** | **30-32 / 60-63 / 72-74 / 81%** | **66-68 ms** | **422-449 ms** | **86.5%** |
| Video beside it | Old | 19-20 / 21-22 / 21-22 / 33-44% | 396-491 ms | 927-939 ms | 83% |
| Video beside it | **New** | **29 / 65-66 / 78-79 / 81%** | **66-68 ms** | **423-425 ms** | **86.5%** |

First version, thrown away: every find waited until all zoom checks of the page were done (only 45% within
200 ms, worse than the old code's 68%). Now finds the zoom check can't overrule are censored as soon as
their own tile is done, the others one by one as they're confirmed, and tiles with new content go ahead
of outlines in the card's queue.

### 1.6 Jumps and scrolling

When following has no answer, the same picture is looked for on the whole screen (0.6 ms, 1.5 ms when it
isn't there, at most 4 ms a frame). A picture on a made-up page jumps; the share of what was covered
that's open during the next half second, two runs each, old / new:

| Jump | Quiet screen | Video beside it |
|---|---|---|
| 60 px | 6.6, 9.6 / **3.1, 2.7%** | 20.0, 19.7 / **4.5, 4.7%** |
| 120 px | 13.3, 13.2 / **6.0, 5.4%** | 26.5, 20.7 / **5.6, 6.2%** |
| 300 px | 16.4, 18.1 / **5.7, 5.2%** | 40.8, 35.7 / **13.7, 10.2%** |
| 240 px back | 19.0, 14.6 / **10.8, 12.1%** | 29.0, 27.1 / **16.3, 14.7%** |
| 500 px (mostly off the screen) | 50.1, 50.6 / 52.6, 37.0% | 53.5, 51.3 / 39.0, 41.2% |
| 500 px back | **12.9, 12.1** / 17.5, 26.9% | **11.3, 11.2** / 19.1, 19.4% |

The last row is worse. The old code left censors standing where the picture had been for a second, which
happened to be where it came back to; the new code has taken them down by then (1.7) and has to find the
parts again. A first version of this test had a page that was too short for the long jumps. Those numbers
were thrown away.

### 1.7 Scene cuts

A box whose picture was replaced by another one comes down once a scan of the new picture, and the
small-content scan of the tiles it's in, found nothing there. Before, it stayed for `hold_ms`.

| | Old | New |
|---|---|---|
| Old censor still up after the picture is gone, median | 1083-1333 ms | **83-108 ms** (217-242 ms with two tests sharing the card) |
| Next picture's parts covered, slowest 5%, quiet | 222-258 ms | **101-115 ms** |
| Same, video beside it | 624-627 ms | **128-133 ms** |
| Next picture's parts covered at all, four other layouts (of 181) | 169, 161, 163, 164 | **174, 172, 169, 174** |

On the first layout alone it was 173 old against 170 new, twice; the four others went the other way. In
the slowest scene of the 14 the old censor still stays up about a second. Why was not looked into.

### 1.8 Saved graphics-card time, tested: the small pass and busy_fps

18 clips of 6 s from the tuning videos, playing in a 640x360 window on a made-up 1080p page at normal
speed; 943 part-moments, checked about 5 times a second against slower models. "Fast pass": the
small-content pass every 50 ms instead of 400 (twice that on a busy monitor), so nearly without a break.

| | Covered (95% range) | Average area | Almost fully open | Censor up with nothing to hide |
|---|---|---|---|---|
| Old | 89.6% (84.7-93.8) | 82.4% | 5.6% | 37/95 |
| New, 1.1-1.7 | 91.2% (87.7-94.1) | 84.2% | 3.7% | 44/95 |
| **New + fast pass (kept for `thorough`)** | **94.5% (91.9-96.7)** | **87.4%** | **1.8%** | **55/95** |
| New + fast pass + busy_fps 30 | 93.7% (91.0-96.0) | 87.1% | 1.5% | 57/95 |

- `busy_fps` stays at 15: 30 gave nothing here.
- The price of the fast pass with four busy monitors, drawn p50 / p95 in two rounds of 25: 13.2 / 18.6
  and 13.3 / 17.9 ms without it, 14.6 / 26.1 and 14.3 / 23.0 ms with it. Coverage ranks above speed
  here, so it was kept. `balanced` and `fast` keep their timing.
- More censors in moments where the slower models found nothing: false alarms, held censors or parts
  those models missed. Not told apart.

### 1.9 Three things the final comparison caught

**A close-up left partly open while panning.** Parts marked once on the still pictures by the slower
models, the same marks for every version; three pictures sliding, share of each part's area covered:

| Speed | Old: average / worst 5% / moments under half covered | New before the fix | **New after it** |
|---|---|---|---|
| 150 px/s | 88.7% / 80.7% / 0% | 78.0% / 33.4% / 6.7% | **93.3% / 80.8% / 0%** |
| 400 px/s | 88.7% / 69.9% / 0% | 86.2% / 68.1% / 0% | **93.4% / 82.7% / 0%** |
| 900 px/s | 91.4% / 84.6% / 0% | 91.5% / 83.5% / 0% | **94.1% / 86.4% / 0%** |
| 1500 px/s | 90.8% / 69.5% / 0% | 93.3% / 71.9% / 0.4% | **96.3% / 87.2% / 0%** |

The box was right; the exact outline in it took in a third to two thirds of the part. An outline counted
as good from 40% of the oval in its box. First guess, that boxes were let go too early (1.7), was wrong:
that never happened in this test. The limit is now 75% (fast outline model, 85 boxes, 43 parts):

| Limit | Boxes drawn as ovals | Lowest butt | Lowest female genitals | Exact area, share of rounded |
|---|---|---|---|---|
| 40% (old) | 0 | 71% | 67% | 59% |
| **75% (kept)** | **14** | **80%** | **79%** | **59%** |

The older moving test (`cover_move.py`) judges each version by its own outline while standing still, so a
version that covers more at rest looks worse in motion. Its live-settings figures aren't used any more.

**Outlines late with four busy monitors.** The endless small pass filled the card's queue and new tiles
always went first: the exact shape was ready after 208-242 ms (old 30-46). Outlines now take turns with
new tiles and go ahead of the rest: 84-100 ms. Letting them go ahead of new tiles too gave 101 ms, no
better, so not kept. Still slower than the old code there; the oval covers the part until then.

**Late parts on a dense page.** Lifting the limit of six zoomed looks (1.2) made the whole-screen scan
check up to 34 views on a page with 17 finds before handing over anything. On that page (a copy of the
reaction test showing only it), time until seven of its parts were covered:

| Version | Five parts | The other two | Exact shape ready |
|---|---|---|---|
| Old | 54-57 ms | 54-57 ms | 73 ms |
| New before the fix | 221-224 ms | 221-224 ms | not measured |
| + finds not censored yet first, each handed over once confirmed | 35-45 ms | 132-140 ms | 184 ms |
| + the first six looks at top priority again | 41-51 ms | 204-272 ms | 34 ms |
| + finds that reach the usual score before doubtful ones | 36-42 ms | 115-116 ms | 36 ms |
| **+ a weak find ends the scan's extra looks early (kept)** | **33-41 ms** | **68-73 ms** | **157 ms** |

The last two parts hang on one weak find (score 0.51), which has to be seen by two scans. The exact shape
is later on this page than in the version before; coverage was put first. Catches did not change: 525 of
730 on stills, 1073 of 1176 on video, clothed butts 91/140 with 7 false alarms of 160.

### 1.10 Held-out material, looked at once

The zoom rule of 1.2 (32 px), chosen on the tuning sets:

| | Old | New |
|---|---|---|
| Stills, exposed parts | 129/154 (83.8%), 12 stray | **135/154 (87.7%), 14 stray** |
| Video frames, exposed parts | 1016/1138 (89.3%), 110 stray | **1053/1138 (92.5%), 145 stray** |

### 1.11 Existing tests

Unmodified, on the new code: belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path,
screens menu, shapes: same results as the old code. `api_full` has a fixed list of settings and
stops on the new `keep_gpu_ready`; with that added to a copy of the test, 9 of 9. The loop tests pause
while an allowlisted window fills the screen, so they were run with an empty allowlist.
Not run, because they show windows on the screen: functional, smooth, exempt, capture, join, escalate
and text-escalate tests.

### 1.12 Final comparison

The app's code before this phase against the finished code, new / old / new, one test at a time, allowlist
empty for both. "Checked in a trace" is p50 / p95 since the picture appeared, 25 pictures each.

| | Old | New (two runs) |
|---|---|---|
| Censor drawn, 1 SDR screen | 19.0 / 25.1 ms | **10.8 / 15.2, 11.1 / 15.4 ms** |
| Censor drawn, 1 HDR screen | 27.1 / 36.5 ms | **10.6 / 16.4, 11.0 / 13.6 ms** |
| Censor drawn, 4 busy SDR screens | 14.2 / 29.0 ms | 14.6 / 20.9, 14.2 / 20.1 ms |
| Reaction benchmark, first censor / all parts, slowest 10% | 17 / 81 ms | 16 / 37, 15 / 30 ms |
| Same with 3 other busy screens | 14.2, 14.8 ms | 15.9, 15.6 ms |
| Exact shape ready: 1 SDR / 1 HDR / 4 busy | 58 / 70 / 16 ms | 73, 72 / 61, 65 / 94, 80 ms |
| Exact shape ready, reaction benchmark | 64 ms | 70, 71 ms |
| Drawing one frame, median / slowest 10% | 4.8 / 9.7 ms | 5.6 / 14.2, 5.4 / 13.4 ms |
| Exact shape change per drawing at 120 px/s, median / p90 | 0.00 / 1.04% | 0.07 / 1.00, 0.07 / 1.10% |
| Overlay updates while panning | 56/s | 60, 59/s |
| Moving, 150 px/s: average / worst 5% (fixed parts) | 87.8 / 66.7% | 90.5 / 79.6, 90.3 / 80.6% |
| 400 px/s | 86.4 / 56.4% | 92.7 / 83.1, 92.5 / 82.9% |
| 900 px/s | 92.8 / 84.5% | 92.9 / 86.3, 93.5 / 85.8% |
| 1500 px/s | 90.6 / 69.4% | 95.0 / 85.1, 95.4 / 85.1% |

Accuracy:

| | Old | New |
|---|---|---|
| Original scoreboard | 349/440 (79%), 92 stray, IoU 0.87 | 361/440 (82%), 113 stray, IoU 0.88 |
| ... of which female genitals / exposed butts | 45/64, 46/64 | 43/64, 54/64 |
| Clothed butts, one frame / false alarms | 88/140, 5/160 | 91/140, 7/160 |
| **Held-out video, played live** (18 clips of 6 s, 95 cuts, 1394 part-moments) | 92.5% (90.8-94.1) | **96.0% (94.9-97.1)** |
| ... average area covered / almost fully open | 86.9% / 2.3% | 93.5% / 2.2% |
| ... parts covered within 1 s of a cut or before the next | 151/165 | 154/165 |
| ... moments with nothing to hide that had a censor up | 36/46 | 45/46 |

Scrolling with the finished code, open during the next half second, quiet / busy: 60 px 2.6 / 5.2%, 120 px
4.6 / 7.5%, 300 px 7.1 / 10.9%, 240 px back 7.5 / 10.1%, 500 px 42.8 / 55.4%, 500 px back 15.6 / 14.8%. Old
censors after a cut: 117 ms median on a quiet screen, 550 ms with a video beside it (83-108 ms in both
before 1.9; the slower figure was not looked into, 14 scenes).

- **Worse than before:** drawing (more is covered), exact shapes with four busy screens, stray censors,
  the scoreboard's female genitals by 2 of 64, a page scrolled back 500 px on some runs.
- **A trap:** the first try of this comparison showed 68-147 ms. The last change had added an argument to
  `_scan_now`, which the tracer and the busy-screens test wrap, so the main scan failed inside those tests
  only. The function has its old arguments again and the four affected tests were redone.
- The security test (14 of 14) was run in the project folder after the code was put in place.

### Left after this phase

Step 1 of the plan (errors take a monitor's censors down for about a second) is still open. Next biggest
gaps: drawing (needs the overlay on the graphics card), small parts and genitals in still pictures (needs
a better model), exact shapes with several busy monitors.

## Phase 2: plan step 6, drawing on the graphics card (2026-12-22)

RTX 3060, driver as in phase 0. Everything below was measured off screen: the same window-less swap chain,
device and shaders as live, but nothing shown. No material was looked at except by the detectors.

### 2.1 Design

- The capture shader writes its converted picture to a shared texture as well (a ring of 4, keyed mutex).
  gpu_draw.py opens it on a device of its own, so capture never waits for drawing or the other way round.
- The loop sends rectangles with a list of layers (ellipses, small masks, cut-outs) instead of finished
  pictures. Shapes that took the processor 2.8 ms (p90 10-11 ms) are now worked out per pixel by the card.
- One draw call for all areas; mosaics by averaging in two compute passes, on the same grid as before.
- Shown through DirectComposition in a second click-through window. No compiler or new library: ctypes.

### 2.2 Same looks

Random scenes (1-5 boxes, 5 strengths, faces, belly cut-outs, allowlist cut-outs), the card's picture
against make_patches + Qt over the same background. Difference of 0-255 well inside the censor, mean / 99%:
pixelate 0.2 / 0.9, blur 0.4 / 1.0, black 0.0 / 0.0, white 0.0 / 0.1, solid 0.8 / 10, label 0.0 / 0.0, stripes
0.0 / 0.0, checker 0.0 / 0.0, veil 0.6 / 1.4, blinds 0.1 / 6.2, mesh 0.0 / 0.0, pulse 1.3 / 8.3 (mostly where face
and box overlap). Frosted (5.9) and static (78) are random in both. Spotlight 0.1-0.3 at three screen sizes.

- Area covered by one and not the other: box 0.01%, body 0.03%, rounded 0.3%, exact 0.3% (all but one
  scene under 0.1%).
- 5,258 random boxes (rounded, box, body): 0 with a pixel not fully covered (body: of its inner oval).
- The masks the processor makes are unchanged: 400 random scenes, 0 differences from the app's.
- Exact shape, outline or oval: the card's version looks at ~40 points across a box instead of every pixel.
  24 of 1,500 boxes came out differently, all within 0.6 points of the 67% limit.

### 2.3 Making the layers cheap

585 real drawings (4.8 boxes): median / p90 of working out what to draw.

| Change | ms |
|---|---|
| First version | 1.01 / 5.21 |
| Outline check on fewer points, answers remembered; melted ovals at half the size | 0.57 / 2.62 |
| ... which made them up to 10% bigger (cv2's smooth edge adds most of a small pixel): corrected | same |
| Small blobs remembered, float blur (3x faster than 8-bit here), stop counting once it's enough | **0.37 / 1.50** |

### 2.4 How far to draw ahead

Pictures sliding at 900 px/s, 60 Hz, two parts, average / worst 5% covered (standing still: 96.2 / 92.5%):
1.5 frames ahead 94.8 / 89.4%, **2 frames 96.1 / 91.5%**, the processor's drawing (3 frames) 94.9 / 89.7%.

### 2.5 Failing over

Made-up failures in the real loop: Qt draws again after 8 and 12 ms, with no moment without a drawing;
switching the setting off and on: no gap either. The card is tried again after 60 s (opened aside: it
takes 130 ms). 12,000 drawings: memory and handles level. Opening a device leaves 2 handles behind each
time (the capture's did already); that only happens when screens change.

### 2.6 Traps

- `shared` is a reserved word in HLSL: the capture shader failed to compile, and the app would have
  quietly used the slower capture. Found by the drawing-time test.
- The four-screens trace counted leftovers of the picture before (they stay up to ~1.4 s while other
  screens are busy, in the old code too) as the new censor: 6-9 ms. Pictures are now further apart.

### 2.7 Second round: as far as it goes

Asked for after the first version worked. RTX 3060; the main screen runs at 240 Hz, the others at 144, 60 and 59.

**Processor time per drawing**, 439 captured real drawings (1.56 megapixels), median / p90 / p99, ms:

| Version | What to draw | One drawing |
|---|---|---|
| Today's app (drawn by the processor) | 6.04 / 10.78 / 14.16 | 6.34 / 11.04 / 14.42 |
| First version (2.3), outlines finished beforehand as the app does | 0.43 / 1.29 / 1.93 | 0.90 / 1.86 / 2.73 |
| Melted ovals worked out by the card, touching shapes found all at once, outlines checked on 32 x 32 points | 0.25 / 1.03 / 2.15 | 0.69 / 1.57 / 2.90 |
| ... stopping at the first outline that covers enough | **0.22 / 0.63 / 1.03** | **0.64 / 1.20 / 1.72** |

(2.3's p90 of 1.50 counted finishing the outlines, which the outline thread does ahead of time.)

What failed on the way:
- Checking all boxes' outlines in one big array: 2.9 ms in the slowest tenth, worse than one by one (0.57).
- Melting on the card in one pass (every small pixel looks at its whole neighbourhood): the card took up to
  13.7 ms at p90. Across, then down: 2.9.
- Melted ovals came out 0.4% too small at first; the ellipses are now grown a little more (0.65 of a small
  pixel): about 0.2% either way. Joined the same way as before in 544 of 544 real scenes, 786 of 791 random ones.

**How far ahead a moving censor reaches.** Three parts moving at 900 px/s, rounded shape, one run each:
average area covered / worst 5% of moments.

| Ahead by | 240 Hz | 144 Hz | 60 Hz |
|---|---|---|---|
| 4.2 ms | 97.9 / 95.1% | | |
| 8.3 ms | 98.0 / 95.4% | 97.5 / 87.8% | |
| 12.5 ms | **98.3 / 96.2%** | 98.2 / 94.4% | |
| 16.7 ms | 98.0 / 94.9% | 98.4 / 95.6% | 98.1 / 95.0% |
| 25 ms | 97.8 / 82.5% | **98.6 / 96.6%** | 98.4 / 95.5% |
| 33.3 ms | | | **98.7 / 96.3%** |

The best distance depends on how often the screen redraws, so it's now worked out from that: 5.5 ms + 1.67
refreshes (12.5 ms at 240 Hz, 17 at 144, 33 at 60). The first version used 33 ms everywhere, too far on the
240 Hz screen. The differences next to the best value are within what one run can tell.

**Getting ahead of the models on the card.** Time until a drawing was finished on the card while the detector
ran without a pause (median / p90 / p99, ms; two rounds each):

| GPU thread priority | Round 1 | Round 2 | One detection |
|---|---|---|---|
| models resting | 0.74 / 1.52 / 10.2 | | |
| 0 (normal) | 0.96 / 8.16 / 11.6 | 1.04 / 8.91 / 11.0 | 4.7 |
| 7 (used) | 0.94 / 1.95 / 11.0 | 1.02 / 8.77 / 10.7 | 4.7 |
| 0x4000001E ("realtime") | refused by Windows | refused by Windows | |

7 stays: it costs detection nothing, but the two rounds disagree, so no gain is claimed. One drawing in ten
or more can still wait for a detection already running on the card, which can't be interrupted.

**Tried and taken out:** not redrawing when everything would land where the last drawing already has it (within a
pixel). 139 drawings a second instead of 162, and coverage was no better (98.0 / 93.7% against 98.7 / 96.3%).

**Python's thread-switch time** (`sys.setswitchinterval`), four busy screens, 20 pictures, two runs each: 0.5 ms
instead of the usual 5 ms made it worse: censor drawn at 14.3 / 48.6 and 16.5 / 41.6 ms (median / p95) against
14.5 / 32.7 and 13.8 / 32.8. Working out what to draw took up to 3 ms at p95 instead of 1 (the threads interrupt
each other more). Left alone.

**The first censor after starting.** With four busy screens one picture in each run was captured 107-235 ms
late. Picture by picture it was always the first one: the outline model was loaded when the first find needed
it, and its first run held the card for ~0.4 s, for every screen. It's now loaded right after the first scan.
(Loading it together with the detector instead made the first scan 0.45 s later.) So the hold-up comes just
after starting instead of with the first find.

**Shapes that change don't jump** (`fade_ms`). 25 outline changes from the captured drawings, biggest change
between two drawings as a share of the censor, median / slowest tenth / most: 0.75 / 2.53 / 6.1% without fading,
0.73 / 1.36 / 3.4% with 120 ms. Only what goes away fades. What's new is there at once, so half of a jump
stays. No fading while the picture moves: at 120 px/s it made no difference beyond the spread.

### 2.8 New looks and switches

- Styles: hexagons, dots, thermal, glitch, hearts; teasing ones: heartbeat, lace, peek. Edges (soft, line, glow, beat),
  words (your own, teasing, strict), fading. The styles that hide are drawn by the processor too; edges, words
  on other styles, fading and the peek window need the card.
- The card has its own clock for styles that move (up to 120 drawings a second), so they no longer cost the
  detection loop anything. Only the changed part of the screen is handed to Windows.
- **What to censor**: a switch per part (`never_censor`, `always_censor`). Checked for all 12 parts at all 6 levels:
  a tick always says what's really censored, and off stays off when the level changes. On a still picture in
  the real loop: gone after 1.0 s (the hold time), back after 35 ms, same area. The settings guard puts
  back a part switched off by editing the file.

**Ways a part could slip through the drawing**, each a test (off screen, noise; every pixel of every box has to be
covered): at the edges and corners of the screen; 1-6 px small; 400 at once; the whole screen; all 15 hiding
styles in both shapes at 5 strengths; every edge and words; five other screen sizes, one of them upright;
moved on with the picture; beside an allowed window and with a belly cut out; outlines that miss the part
or don't exist (its oval has to be there); another place or style in the middle of a fade. All 11 pass.

### 2.9 What the comparison turned up

- **Fading slowed detection down.** Four busy screens: one scan took 7.0-7.5 ms instead of 3.6-3.9 (today's app)
  and 4.6-5.2 (first version); handing a drawing over took up to 9 ms (p95). Switching single things off, 8 pictures
  each: drawing the whole window 7.2, no outline shapes 4.7, **no fading 5.2**. Every time a shape changed again
  while the last one was still fading, another copy was added: up to 48 on top of each other, 120 times a
  second, just after a picture had appeared. Now one per place and 60 times a second: 5.0 ms, against
  4.7 without any fading. The fade itself measures the same as before.
- **Two drawings per refresh.** While something moves, both the new picture and the loop's new places
  caused a drawing. If a place is within 4 px of the last one and the last drawing is less than a refresh old, it now
  waits for the next. (1 px wasn't enough: that's the version taken out in 2.7.)
- **The test treated all four made-up screens as 240 Hz.** They now have the real rates (240, 144, 60, 144).
- **At most 2,048 shapes and 256 areas at once**: beyond that the card gave up and the processor took over. Found
  by the slip-through test with 400 boxes. Now 16,384 and 2,048.
- The exact shapes differed from today's by up to 14% in 5 of 456 random scenes: one outline each, covering 67-69% of its
  part, right at the limit where the app picks an oval instead. Either is allowed.
- **Exact shapes covered less while moving fast** (91-92% of a part's area at 900 px/s, today's app 93-95%, 2-3
  points of spread between runs of the same code). The look-ahead had been chosen with rounded shapes, which have
  spare edge. Alternated three times at 240 Hz, average / worst 5%: 12.5 ms ahead 89.8-95.2 / 76-81% at 900 px/s and
  88.6-92.0 / 81-83% at 1500; **40 ms 91.7-93.7 / 85% and 94.8-96.3 / 85-87%**. Exact shapes now use 40 ms.
- A time limit of 330 s cut both video runs off before they printed anything: measured again with the
  reference answers of the earlier run.

### 2.10 Existing tests

Unmodified, on the new code: belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path,
screens menu, shapes: same results as before. API: 9 of 9 with the new settings added to a copy of the
test (87 settings).
Security test: 14 of 14, on a copy of this version with the keeper beside it (the user's censor was running by then).

### 2.11 Final comparison

Today's app (steps 2-5) against this version, one test at a time, the censor closed, everything off screen. Test runs are
capped at 20 minutes from here on, so most figures are one or two runs each: ranges where there were two.

| | Before | Now | Target |
|---|---|---|---|
| Censor drawn, one SDR screen (median / p95) | 10.5-10.7 / 14.4-15.4 ms | **9.3 / 12.0 ms** | 8 / 12 |
| ... one HDR screen | 11.4-12.0 / 14.2-14.5 ms | **10.0 / 11.7 ms** | |
| ... four busy screens | 15.2-16.1 / 26.1-27.5 ms | 13.5-13.7 / 23.9-27.0 ms | |
| Drawing one frame of censors (median / p90) | 6.3-6.5 / 11.0-11.3 ms | **0.71 / 1.31 ms** | 1 / 2 |
| Exact outline drawn, one screen (median) | 60-80 ms | 58-62 ms | 25 |
| ... four busy screens | 92-96 ms | 115-137 ms | |
| Shape change per refresh at 120 px/s (median / p90) | 0.8-1.0 / 1.1-2.3% | **0.0-0.1 / 0.2-0.8%** | 0.1 / 1 |
| Drawings a second while moving (60 pictures a second) | 80-101 | 136-153 | every refresh |
| Held-out video: parts covered | 97.1% (95.9-98.5) | 97.8% (96.3-98.8) | |
| ... average area covered / almost fully open | 93.6 / 1.3% | 95.1 / 1.4% | |
| ... covered within 1 s of a cut or clip start | 157 of 165 | 151 of 165 | |
| ... a censor up with nothing to hide | 46 of 46 | 45 of 46 | |

- The before figures for one HDR and four busy screens: two runs each, the now figure for HDR is one. A run of the version
  before the fading fix had an HDR p95 of 17.2 ms.
- In both runs with four busy screens the very first picture, 2.6 s after starting, got no censor within its 0.45 s: the
  models were still loading. It's left out above. Before, the outline model held things up after the first find instead.
- **The held-out video shows no clear change.** The version before the longer look-ahead got 98.3% (97.4-99.0), 155 of 165
  after cuts and 44 of 46; the final one 97.8, 151 and 45. All of it is inside the spread, the dip after cuts included, but that
  one points the wrong way and needs more clips to settle.
- The user's own censor was started during the last 2 minutes of the final version's video run, so that run shared the card.
- The held-out video is the same as in phase 1, where today's app got 96.0%: a run moves by about a point.
- Not measured: the time until it's visible on a real screen, and a 24-hour run. The new window has never been shown on a
  real monitor (needs a yes first), only made and closed.

### Left after phase 2

- 8 ms median: 4-5 ms of the 9.3 are the scan itself and ~2 the capture. The drawing no longer matters here.
- Outlines with four busy screens come later than before: the card has more to do, and they go last.
- The slowest tenth of drawings waits for a detection already running on the card (2.7).

## Phase 3: plan step 9, strict mode with delayed sound (2026-12-23)

Same PC and rules as before. Measured off screen; the sound with signals too quiet to hear, from players of my own.
Strict mode has not been shown on a real screen yet, and the sound delay has not been used on real programs.

### 3.1 Design

- The overlay's window of phase 2 turns opaque: under the censor it draws its own copy of the picture (copied on
  the card from the capture's shared texture, 0.1-0.3 ms). Nothing else in the drawing changes.
- A picture goes up when its own scan is done and `strict_delay_ms` have passed since it was on the real screen.
  One picture at a time is scanned; the ones in between aren't shown.
- The copy was compared with the picture the detector got, on all four real screens (read only, numbers only): 358 of 358
  the same in every pixel, all of them opaque.

### 3.2 What had to change around it

| Found by | Problem | Fix |
|---|---|---|
| leak test 4 | finds the scan wasn't sure of were left open until the zoom check was done | covered at once, and taken off if the check says no |
| timing | with the zoom check in the way (13-98 ms) only every few pictures got shown | it runs beside the scan, on a thread of its own |
| leak test 5 | after a jump, a held box that overlapped the new find kept its old place: part of it was open on 1-3 pictures of a run | a held box only stays if it covers 97% of the new find |
| leak test 6 | small parts on a new page are only found by the small-content scan | new content waits for that scan, at most `strict_small_ms` |
| leak test 6, dark | on a dark picture a new scene changed too little to count as new content | what counts as a lot goes by the picture's contrast |
| leak test 8 | what's found late missed the pictures that were already waiting | it's put on those too (look_back) |
| timing | a turned-down doubt was covered again on the next picture: a flicker | not for half a second, and that spot moves with the picture |

### 3.3 Leak tests: 10 ways something could slip through

With a made-up detector whose answers and delays are known; every drawing read back and compared with where the part
is on that very picture. Not one drawing with an open spot in any of them:

1. a moving part, 2. a scan that takes 45 ms, 3. a part that's there for a single picture, 4. finds it isn't sure of,
5. a new scene every 5 pictures, 6. a small part on a new page (20 of 20 tries, light and dark), 7. a 150 ms delay,
8. a find that comes 6 pictures late, 9. a scan that hangs for 1.8 s, 10. switching it off and on.

Test 7 was too strict about how many pictures get through while the test itself reads each of them back (25-27 of 100, wanted 30); lowered to 15 as the
timing run shows all 60 a second there.

### 3.4 Delay

Real detector, real loop, made-up screens at 60 pictures a second (RTX 3060, the user's censor not running):

| | behind the real screen, median / p95 | between pictures |
|---|---|---|
| one screen, still | 20.5 / 21.1 ms | |
| one screen, video | 20.5 / 22.0 ms | 16.7 ms |
| one HDR screen, video | 20.6 / 21.5 ms | 16.7 ms |
| four screens, video | 40.2 / 46.6 ms | 33.3 ms |
| one screen, video, 150 ms asked | 150.6 / 151.0 ms | 16.7 ms |
| new content, with the wait for the small-content scan: one still screen | 124 / 134 ms | |
| ... four screens with video | 148 / 169 ms | |

The target (under 33 ms) is met on one screen and missed with four busy ones: they take turns on one card, a scan and its
copies take ~10 ms each. New content that waits for the small-content scan is over it by design; `strict_small_ms = 0`
turns the wait off, and small parts on a new page can then show for ~0.1 s.

### 3.5 On video

The 10 tuning clips of 6 s, full screen, one screen, every picture of the film a sixtieth of a second (so a 30-a-second film runs at double
speed: harder than life). What counts is what went up: each part on a picture that was shown, at its least covered while it was up.

| | 20 ms | 150 ms |
|---|---|---|
| pictures shown, of 4,320 | 2,240 (37 a second) | 2,944 (49 a second) |
| between pictures, median / p95 | 24 / 84 ms | 17 / 34 ms |
| behind the real screen, median / p95 | 23.8 / 40.6 ms | 150.8 / 152.3 ms |
| parts under half covered | 9 of 587 (1.5%) | 5 of 858 (0.6%) |
| average area covered | 96.0% | 97.9% |
| first pictures after a cut that were shown | none | 50 parts, all covered (99.7% of the area) |

- The rest that's open is what the detector doesn't find (the reference is slower, bigger models).
- With 20 ms the first pictures of each new scene are skipped while the small-content scan looks: ~0.1 s of the last scene instead. With 150 ms that
  wait fits inside the delay, so it plays through.
- One run each: a run moves by about a point. Strict mode off, same clips, counted the live way (what's covered at the end of a
  picture's sixtieth of a second): 97.6% of 1,103 parts at least half covered; the time before that, 11 ms median after a cut, is what strict mode takes away.

**A mistake of the test itself:** its recording hook read a field that's empty in strict mode, which stopped the
card's drawing a few seconds in. The first runs said that only 332 of 4,320 pictures were shown; those numbers are void. The test now reports it when
the drawing stops.

### 3.6 Sound

- Windows can record a single program (process loopback), but that recording is after its volume. So muting it silences the
  recording too. Turned down to 1/1000 it still records well, as the sound is kept in 32-bit float.
- Shortest delay possible: 52-62 ms on both outputs tried (Realtek, SteelSeries Sonar). 60 ms asked: 60-62; 150 ms asked:
  146-154. Loudness 99-100% of the original, no gaps, the waveforms alike to 0.97-1.0.
- Waking up in time isn't enough to keep that steady (jitter, gaps); the output's own clock is.
- psutil's parents() held Python up for 40 ms at a time, which was heard as gaps: replaced by a process snapshot.
- Safety: 30 volume jumps while it was running came out at most 1.06x as loud as the original (without the guard
  it could be up to 1000x); helper killed: the app puts the volumes back and starts it again; app killed: the helper puts them back; a program and its child are
  heard once.
- Not possible without a driver: less than ~52 ms, Windows' own sounds, exclusive mode.

- Tested only with inaudible signals from players of my own, a few seconds each.

### 3.7 Memory

4,900 pictures in 40 s, switching on and off and between 20 and 150 ms: level at ~310 MB and 23 copies on the card (8 MB each at 1080p,
so ~185 MB a screen at 150 ms). A 24-hour run is still to do.

### 3.8 Existing tests

Unmodified, on the new code with strict mode off: belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path,
screens menu, shapes: same results as before. Security: 14 of 14 on a copy. API: 9 of 9 with the four new settings added to a
copy of the test (91 settings). Phase 2's own checks: looks, masks (400 scenes, 0 different), 5,258 boxes covered, outlines that slip, switches, features, parts loop,
memory over 12,000 drawings: all as before.

The tray test of the parts menu failed, on the old code as well: it started from the user's own settings, which had changed since.
A copy that starts from the example settings passes, as does a new one for the strict mode switches.

Speed with strict mode off, old and new code in turns (censor drawn, median / p95):

| | before | with this phase's code |
|---|---|---|
| one screen, still (2 runs each) | 8.0 / 10.0, 9.4 / 13.3 ms | 8.5 / 11.9, 9.3 / 12.0 ms |
| four busy screens (2 runs each) | 13.2 / 18.9, 13.7 / 18.3 ms | 12.7 / 23.7, 13.6 / 19.7 ms |

No clear change; the p95 with four screens may be a little higher (16 pictures a run, so one picture decides it).

### Left after phase 3

- Never shown on a real screen, and never used on the user's own programs' sound: both need a yes first.
- Four busy screens: 40 ms behind instead of 33.
- What the detector doesn't find is shown, in strict mode as well: that's the biggest weakness now (plan step 7).
- A picture whose scan ends in an error is shown.

## Phase 4: the whole code reviewed, and what that turned up (2026-12-23)

Every module, tool and guide was read once more; suspicions were turned into tests first, run on the code as it was, and
fixed only when they came true. The tests are in `tests/test_app.py` (23; temporary folders only, no windows,
nothing of the PC's own settings), and run on every pull request.

### 4.1 Bugs found

On the old code 18 of these tests gave 29 failures and 6 errors; on the new code all pass.

| What went wrong | Now |
|---|---|
| The config file guard let ~20 looser settings through (a weaker or own detector, no small tiles, a thinner censor, gaming mode's limits, recorders taken off the list ...), and a setting taken out of the file counted as "not looser" | rules for all of them; a missing setting counts as what the levels say |
| A change in the tray also accepted every other edit in the file at that moment | only the setting changed is accepted |
| Settings were written straight into config.toml: a reader (the guard, a second start) could see half a file, and a crash meanwhile would have left it that way | written beside it, then swapped in |
| A typo in config.toml ended in a Python error nobody sees | says which line, in plain words |
| An app closed while it was muted stayed muted for good, as Windows remembers it. The same for a program closed while strict mode had it at 1/1000 | put back when the app is there again, also after a restart |
| The log broke when several threads wrote at once, or when the full file couldn't be renamed | one lock; carries on in the old file |
| An apostrophe or curly quote in the folder's name broke Start with Windows | escaped |
| Odd API requests (a token with an accent, a broken length) stopped the answer | 401 / 400 |

Not changed, small: the accountability report's days are an hour off around a clock change.
A suspicion that didn't hold: listing programs with psutil slows the loops down (0.8 ms, other threads' p99 1.47 against
1.35 ms).

### 4.2 Strict mode by itself

`[escalate] strict_mode`: on while a porn site or video is open. The check used to run every 2 s, so a page could be up that long
first; browser and player titles are now compared every 0.2 s, and a change is checked at once (test: under 0.5 s with a 60 s interval).
My first version crashed the detection loop (a name it didn't have); the video job showed it, and one of the tests now
looks for names that nothing defines, in every module.

### 4.3 Tried, not kept: the first look shaped like the screen

HotScreen takes 640x640, so 44% of what it works through on a 16:9 screen is grey bars. Rewriting the constants that spell the size
out (not the weights) makes the same model take any shape. Phase 0 tried 384x640: the same scale without the bars, which only saves time.
Here the pixels went to the screen instead. On scoreboard v2 that looked like a clear win for the first look alone:

| Input | Exposed parts, tuning | held out | Strays, tuning / held out | Model run |
|---|---|---|---|---|
| 640x640 (today) | 35.1% | 54.5% | 30 / 3 | 3.93 ms |
| 768x448 | 45.9% | 59.7% | 25 / 6 | 3.50 ms |
| 832x480 | 47.9% | 66.2% | 26 / 9 | 3.94 ms |

With all passes done the totals were the same (661 and 662 of 884 exposed parts; old scoreboard 361 and 360 of 440), so what it had to give was time.
In the running loop it didn't:

| 768x448 in the loop, same code, switched off / on | off | on |
|---|---|---|
| 8 thumbnails appear: covered within 50 / 100 / 200 / 400 ms | 36 / 51 / 70 / 86% | 23 / 41 / 66 / 86% |
| ... median | 63 ms | 105 ms |
| Scene changes beside a video: covered within 50 / 100 / 200 ms, in the end | 78 / 86 / 93%, 96.7% | 71 / 89 / 99%, 100% |
| First censor drawn, one screen (2 runs each, against the version before) | 8.6, 8.7 ms | 9.2, 9.6 ms |

It finds 28% more in one look, but unsure finds each get a closer look first: the first scan with its checks took 44 instead of 30 ms on the
thumbnails, and the small-content scan waits for that. Shrinking a 1080p picture to 768x432 also takes 0.5 ms longer than to 640x360 (an exact third).
Worth another try only if the closer looks can run in one batch.

**A mistake on the way:** the first timing runs "with" it never used it, as the settings code knows this model's family by another name. The log line
that says which shape is used gave it away.

### 4.4 Outlines sooner

Where an exact outline's time went, one screen: covered at 8.6 ms, outline asked for at 9.2, first model run over at 31.5, drawn at 43.3. So most of it was
waiting. Three changes, each measured on its own:

1. Each box's outline is handed over as soon as it's there, not when all of its area's are (the others keep their oval until then).
2. The outline model's two runs stay together. Other jobs used to get in between: 4.7 ms for a run of 1.3.
3. The outline model may use 35% of the card's time, but its waiting was counted as use. Only the runs count now.

Old and new in turns, median / p95 of 14-20 pictures a run, the exact outline drawn after the picture appeared:

| | before | now |
|---|---|---|
| One SDR screen | 43 / 73, 46 / 76, 53 / 90 ms | 35 / 69, 36 / 67, 37 / 70, 41 / 67, 49 / 88 ms |
| One HDR screen | 59 / 88 ms | 53 / 102 ms |
| Four busy screens | 70 / 181, 73 / 142, 89 / 229 ms | 57 / 96, 50 / 117, 66 / 163 ms |

The first censor is as fast as it was (one screen 8.4-11.9 before, 7.9-10.7 ms now; four busy 14.4-16.7 before, 11.3-16.3 ms now: within the scatter,
other programs were running).

### 4.5 Video, with a better answer key

The reference for the videos was made by four model families, but one of them calls genitals "item", so its votes for them never counted.
Counted now: 320 instead of 302 female and 299 instead of 283 male genitals in the held-out clips' 645 moments; the rest is the same. Older
video numbers were made with the old key and can't be compared with these.

The 18 held-out clips of 6 s, full screen, one run each, neutral settings (every part on):

| | before | now | now, strict mode (20 ms) |
|---|---|---|---|
| Parts at least half covered at the end of a picture's sixtieth of a second | 96.3% (95%: 94.8-98.0) | 97.2% (95.3-98.5) | |
| Average area covered | 93.2% | 94.0% | |
| Female / male genitals | 286/297, 244/259 | 289/297, 251/259 | |
| After a cut: covered within 1 s | 158/173 | 166/173 | |
| Parts under half covered on pictures that were shown | | | 5 of 532 (0.9%) |

A run moves by about a point, so before and now are the same. Another program was playing a video meanwhile.

### 4.6 What didn't change

- Four busy screens in strict mode: 32-36 ms behind the screen, before and after (three runs each). Four looks of ~4.7 ms take longer than a
  60 Hz refresh lasts, so on this card that is the limit with one look per picture and screen.
- Existing tests, unmodified: belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path, screens menu, shapes:
  same results as before. Leak tests for strict mode: 10 of 10 and 8 of 8. Two checks failed now and then when repeated. A picture "out of order", 1 of 10 runs
  now and 1 of 9 on the old code: the test counts the last picture of the film before. A turned-down find covered in 12% of the drawings (limit 10%), 2 of 10
  runs now and none of 9 on the old code: on its own it passed 28 of 28 times on both, and its code is unchanged; it's a cover too many, not one too few.
- The loop tests read which windows are really open: with an allowlisted video full screen they draw nothing, and still end without an error.
  Run them with an empty allowlist.
- Sound tests with silent players: 4 + 4 + 5 pass. Security: 14 of 14 on a copy. API: 9 of 9, now 92 settings. Tray menus: all pass.

### Left after phase 4

- Parts the detector doesn't know: 361 of 440 on the old scoreboard. That needs a better model.
- An outline can't be there at 25 ms: the zoom checks go first, as they decide what gets covered at all.
- The 24-hour run, and tests on the real screen.

## Phase 5: other ready-made detectors (23 December 2026)

Question: is there a stronger detector to download, alone or as a second one beside HotScreen? Nothing was put in the app.

**Tested:** Pakaho-q1's YOLO26s (Hugging Face `Pakaho-q1/yolo26-nsfw-labels`, v3 and v2, AGPL-3.0, 19 classes, 640x640) and three larger
part models (one part each, no licence given, so not usable here). Half precision, DirectML, median per look: HotScreen 5.1 ms, YOLO26 5.0 ms,
each larger model 22 ms. The class list on YOLO26's page is in another order than in its file; the file's is right,
and that's the one the app reads.

**Answer key:** scoreboard v2's key was made with HotScreen among its voters and none of these, so it favours HotScreen. A second one has all five
families voting; only parts two or more agree on count (83 in 47 pictures). Parts count as caught when all boxes together cover half of them:
YOLO26 boxes each breast on its own, HotScreen often both at once, and judged box by box YOLO26 looked far worse than it is (breasts 30 of 166
with the thumbnail pages, against 103 of 150 without them, box by box and together).

| Through the app's scans, zoom check and decision, 893 screens | Exposed parts | Clothed parts | Strays |
|---|---|---|---|
| HotScreen (today) | 596/823 | 397/717 | 131 |
| YOLO26 v3 alone | 520/823 | 319/717 | 116 |
| HotScreen, score limits x0.7 | 615/823 | 434/717 | 180 |
| HotScreen, YOLO26 adding what it has nothing for | 610/823 | 445/717 | 185 |
| ... only where HotScreen half sees it too, or YOLO26 is sure (0.7) | 603/823 | 437/717 | 147 |

| | HotScreen | YOLO26 v3 | Both | HotScreen x0.7 |
|---|---|---|---|---|
| Clothed butts, photos labelled by a person | 91/140 | 93/140 | 106/140 | 93/140 |
| ... ordinary photos wrongly covered | 7/160 | 10/160 | 15/160 | 12/160 |
| 70 held-out video frames, two sizes: exposed parts | 367/398 | 287/398 | 372/398 | 378/398 |
| ... male genitals | 97/110 | 45/110 | 99/110 | 100/110 |
| ... strays | 42 | 56 | 87 | 92 |

- **YOLO26 is not a replacement.** As a second detector it takes as long again per look, and on exposed parts lower score limits do as much
  without it. Its one real gain is clothed butts. v2 found nothing v3 didn't.
- **The larger part models add nothing:** 21 more exposed parts on 900 screens, all of them in one picture; on every 4th screen 0 more (640 px) or
  1 more (832 px, the size their author gives) at the same limit, for 4-5 more strays. With tiles: 0-2 more, and about 2-4 times the strays.
- **Switched-off parts cost the others.** With only bare breasts, female genitals and anus switched on, HotScreen covers 239 of 441 of those
  parts; with every part on, 315: it often gives a part its neighbour's name, or a neighbour's box covers it.
- Not measured: YOLO26 fine-tuned or at 768/960 px, and both detectors in the running loop.

## Phase 6: less blocked around each part (23 December 2026)

Question: with the exact shape, why does the censor block so much more than the part, and what can go? In the app.

**Method:** the real loop on moving video at real speed, in memory, nothing shown; bare breasts, female genitals, butts and anus switched on,
box size `barely`, very strict. The referee is a larger part model (breasts, genitals) and an outline model on butts two detectors agree on.
Its breast and genital outlines come from the same family as the close-up models, so it flatters those. Settings were picked on tuning clips.
Held-out clips were run twice: the first version covered too little there (88%), was changed on the tuning clips, and run again.

**What was wrong:** `box_size` did nothing with the exact shape, so the outline model got a padded box and the first oval was 2.6 times what was found.
Old boxes piled up: 16-21 drawn where a fresh look finds 3. And MobileSAM outlines whatever fills the box it's given.

| Held-out video, 12 clips, 67 cuts, 448 parts | Before | Now |
|---|---|---|
| Blocked, in total, against the parts' own area | 3.3x | 2.6x |
| ... beyond the parts | 2.3x | 1.6x |
| Share of the screen blocked, mean (the parts: 13%) | 44% | 34% |
| Of each part covered, mean | 96.9% | 95.0% |
| ... butts / breasts / female genitals (17 only) | 97.5 / 96.1 / 99.4% | 94.1 / 95.7 / 95.9% |
| Parts under half covered | 1.1% | 1.8% |
| The first oval's stay: median / slowest tenth | 29 / 91 ms | 41 / 187 ms |

| Held-out single frames, median: blocked against the part (covered) | Before | Now |
|---|---|---|
| First oval: breast / butt / female genitals (4-5 only) | 5.1x / 3.6x / 4.3x (all 100%) | 2.5x / 1.8x / 2.2x (99 / 98 / 97%) |
| Finished outline: breast / butt / female genitals | 2.7x / 1.8x / 2.5x (99.5 / 98 / 100%) | 1.3x / 1.5x / 2.0x (98 / 96 / 97%) |

- **Worst case, tuning clips with up to 25 cuts in 5 seconds** (9 clips, 153 parts): before 96.7% covered, 4.1x blocked; now 89-92% (two runs), 2.9-3.2x.
  Most misses there are boxes that aren't up yet or not in the right place yet; the old, bigger shapes hid them by accident.
- **Outlines aren't faster.** Off screen, pictures appearing on a quiet screen: 48-50 ms before and now, slowest tenth 83-89 ms. Nearly all of
  it is waiting for the zoom checks, which decide what gets covered at all. What changed is how big the shape is until then.
- **Close-up part models** (320 px, half precision): 6 ms a part against MobileSAM's 9; breasts on tuning frames 97% covered at 1.2x, against 94.5% at 1.7x.
- **Loading a model stops every thread for ~0.5 s** (onnxruntime keeps Python's lock while the driver compiles). At start, the three of them
  hid the first picture; now they load one at a time, only the parts switched on, after the first scan. In that first moment coverage
  drops: on the clips with many cuts 86% with the loading in the film, 89-92% without.

**Tried and not kept:** no room at all around the box (butts 83% covered on tuning clips, 88% overall on held-out ones), outlines every 100 ms, 30 or
60 scans a second, small parts looked for every 100-150 ms, no limit on the outlines' share of the card (81.6 and 85.6% covered against 85.6 and
86.6%), splitting a wide breast box in two, loading models without graph clean-up or with their weights in a separate file (as long).

**Existing tests, unmodified:** belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path, screens menu, shapes: same results.
Strict-mode leak tests: all pass. API 9 of 9. Security 14 of 14 (told where Python is). Unit tests: 30, 7 of them new.

### Left after phase 6

- Butts have no part model of their own, so their outlines are MobileSAM's.
- The extra oval is still in about 6 of 10 drawings on video.

## Phase 7: teasing (2026-12-23)

Seven new see-through styles and a "director" that runs them ([docs/teasing.md](docs/teasing.md)). Everything was drawn off screen on
made-up pictures; the loop tests ran in memory. Not yet seen on a real monitor.

**How much shows** inside a 640 x 520 box over 12 s, mean / most, against the limit for that intensity:

| Style | max (0.20) | heavy (0.32) | medium (0.45) |
|---|---|---|---|
| almost | 0.11 / 0.20 | 0.18 / 0.31 | 0.25 / 0.44 |
| tiles | 0.10 / 0.15 | 0.16 / 0.22 | 0.22 / 0.30 |
| searchlight | 0.07 / 0.08 | 0.10 / 0.12 | 0.15 / 0.18 |
| tide | 0.04 / 0.12 | 0.07 / 0.24 | 0.12 / 0.38 |
| steam (mouse moving over it) | 0.02 / 0.02 | 0.03 / 0.04 | 0.04 / 0.07 |
| shy (mouse away) | 0.20 / 0.20 | 0.32 / 0.32 | 0.45 / 0.45 |
| puzzle | never see-through | | |

- **The director, every act really drawn** (own style black, a mosaic or a veil; 260 s each): outside treats never more than the own style shows.
  Treats: 0 with `nothing`, 0.20 at most with `little`, 0.45 with `more` (0.07 and 0.17 on average).
- **Speed, teasing off:** first censor, median of 11 pictures, old and new in turns: 5.9 and 6.8 ms against 6.6 and 5.3. With teasing on 6.2.
  Too few pictures to tell apart less than about 1.5 ms.

**Wrong at first, and fixed:**
- `tide` had a round shoreline, so the corners of a box were always open: 0.29 where 0.20 is the limit.
- `steam` at max let 0.27 through when wiped fast: its wiped trail is narrower now.
- Once caught, a mouse left lying on the censor was caught again every few seconds.
- A treat could change its strength halfway, and could have loosened the censor during escalation.
- Animations used a clock that ticks 64 times a second on Windows (Python 3.11's `time.monotonic`), so every animated style, the old ones
  too, moved in 16 ms steps. They use the precise clock now.

**Existing tests, unmodified:** belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path, screens menu, shapes: same results.
Strict-mode leak tests: all pass, and two of them again with the director on. Security 14 of 14. API 9 of 9, with values for the six new settings
added to it (it fails on purpose when a setting is missing). Unit tests: 40, 10 of them new. The Teasing menu was tried in the real app, off screen.

## Phase 8: more treats, punishments, surprises (2026-12-23)

The teasing director got five strengths of treats in seven kinds, 12 punishments, and surprises (a wheel, offers, red light, double or
nothing, gifts); see [docs/teasing.md](docs/teasing.md). It still only chooses looks.

**How much treats show**, 450 of them forced one after another and drawn off screen on a made-up picture (`treats_alpha.py`), over all five
settings of `show`:

| Strength | Limit | Most shown | On average |
|---|---|---|---|
| hearts (`nothing`) | 0 | 0.00 | 0.00 |
| 1 | 0.20 | 0.22 | 0.06-0.09 |
| 2 | 0.32 | 0.33 | 0.08-0.14 |
| 3 | 0.45 | 0.46 | 0.22-0.26 |
| 4 | 0.60 | 0.62 | 0.29-0.31 |
| 5 | 0.75 | 0.74 | 0.33 |

The bit over the limit is whole pixels of the older `lace` and `mesh` patterns.

- **Punishments:** 10 of the 12 looks are the same to the last bit whatever the picture is. The snow is new noise at every drawing; it's no more like
  the picture (0.02) than like one it never saw (0.07). The cold shoulder is your own style at max.
- **Every setting with a restless mouse** (15 combinations x 3 styles, 400 s each, no drawing): only treats ever go past the user's own style, never past
  `show`. Every act, kind, strength and punishment came up.
- **Speed:** first censor, median of 10 pictures, teasing on, in turns: 18.5 and 15.2 ms for phase 7's version, 16.3 and 15.2 for this one; 14.5 with
  teasing off. Phase 7's own numbers (about 6 ms) were taken an hour earlier with the card less busy, so only compare within a row.

**Wrong at first:**
- The first version of the drawing test passed but proved little: with a restless mouse hardly any treats came up. Now treats are forced.
- A strict-mode leak test failed twice with teasing on. Once only 22 of 100 pictures were shown (25 needed) while two other tests ran beside it.
  Once pictures were "out of order": the test's recorder takes a few ms a drawing, and a drawing begun before a film started was filed as its first.
  With that gap widened on purpose it happened in 13 of 38 films, with teasing on and off alike; leaving those records out, in 0 of 19. Nothing was
  uncovered in any run. The test itself wasn't changed.

**Existing tests, unmodified:** belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path, screens menu, shapes: pass. Security 14 of 14.
API 9 of 9, with values for the two new settings. The Teasing menu in the real app, off screen: pass. Unit tests: 49, 9 of them new; two of phase 7's
were changed (one now runs with punishments and surprises off, one looks for the new lines).

## Phase 9: the control panel (2026-12-23)

A window with every setting (`censor/panel.py`), opened by clicking the tray's dot. It has no settings logic of its own: each control
triggers the tray menu's action.

- **In the real app, off screen:** 34 switches, 138 choices and 112 buttons each did what they say and were saved to `config.toml`. Everything in the
  menu is in the panel. While a program is in control all are off, and pressing them anyway changes nothing.
- **Does it slow the censor down?** Time to the first censor, median of 11 pictures, in turns: 14.4 and 17.4 ms without the panel's drawing, 15.9 and
  16.2 ms with it (the Look page with the slowest style, puzzle, 25 pictures a second, ~13 ms each on a busy processor). No difference beyond the
  spread. Nothing is drawn while it's closed or minimized.
- **Style pictures:** effects.py draws the styles it can. The rest are worked out by the processor from the shaders' numbers; beside the card's own drawing
  of 8 of them, the mean colour differs by 0-1 of 255, for puzzle by 6 (its pieces are in another random order). The spotlight's is only an impression.
- **Is the panel itself taken for something to censor?** No finds on any page.

**Wrong at first:**
- Almost and shy were drawn over a mosaic instead of a blur, and puzzle's pieces had no dark rims: found by comparing with the card.
- Switching a part under "What to cover" left the linked switch (the belly, clothed butts) showing its old state. The menu had this too. Fixed for both.
- `QWinEventNotifier` refuses a plain handle in this PySide6, so a second copy's request is looked for 5 times a second instead.

**Existing tests, unmodified:** all pass, except `parts_menu_test.py`, which fails 3 checks the same way on phase 8's code (it expects older defaults; the
version of it with neutral settings passes on both). Unit tests: 55, 6 of them new.

**Wrong on the real screen, found by the user the same evening:** the pictures didn't change when another look was picked.
- A still style's picture was only redrawn when something else made the window redraw, and with Windows' animations off (as on that PC) the moving styles stood
  still too. The first tests missed it because they asked for each picture themselves. The new one clicks through the Look page with a mouse and reads
  the window back: on the first version 0 of 67 clicks changed the big picture, now all 67 do.
- That test also showed strengths that looked the same in the preview (blocks and slats are never finer than a few px). Still styles are now drawn as
  large as on a real screen and shrunk.
- Cost per step (25 a second) with the Look page open: 0 ms with a still style, 4-9 ms with puzzle, at most 14 ms (dots with a beating edge).

## Phase 10: strict mode with up to a second to look (2026-12-25)

Asked for: a much better strict mode, and a delay of up to a second. Strict mode took a picture, scanned it, and showed it with what was known then. New
from 100 ms on: `censor/lookahead.py` (see how-it-works.md, "Strict mode").

Real loop, real videos in memory at 60 pictures a second, exact shape, barely, teasing off. Numbers only.

| Tuning clips (12 clips, 60 s) | Shown of 3600 | Covered | Under half | Blocked | First shape up |
|---|---|---|---|---|---|
| Before, 150 ms | 2306 | 98.1% | 0.4% | x5.24 | 68.9% |
| Looking ahead, 150 ms | 3542 | 93.9% | 1.7% | x2.57 | 5.7% |
| Looking ahead, 1000 ms | 3447 | 95.3% | 1.0% | x2.97 | 2.5% |
| + the outline before and after, 1000 ms | 3461 | 96.1% | 0.8% | x3.05 | 5.0% |

| Held-out clips (5 clips, 30 s, ~20 moments with parts) | Shown of 1800 | Covered | Under half | Blocked | First shape up |
|---|---|---|---|---|---|
| Before, 150 ms | 1088 | 95.0% | 8.3% | x6.73 | 90.8% |
| Looking ahead, 150 ms (not the last version) | 1772 | 89.5% | 0.0% | x2.65 | 2.4% |
| Looking ahead, 1000 ms (not the last version) | 1767 | 93.2% | 5.0% | x3.61 | 2.4% |
| **Last version, 1000 ms** | 1777 | 96.5% | 0.0% | x3.86 | 0.5% |

So the old mode's high coverage at 150 ms came from blocking more than half the screen: a find was put on the waiting pictures as a large rounded shape
each time, over the exact one. On the tuning clips the new one covers 2 points less of each part than that, with 40% less blocked.

**Leaks, made-up screens:** the ten old tests pass at 20 ms, their first four at 500 ms as well. New ones: found 25 pictures late while it swings about; seen by one scan
in ten; not into the scene before; the delay changed 6 times and strict mode switched off and on 3 times while playing; scans of 40 ms; 10 switches just
as something starts; 39 jumps to a place that overlaps the old one. Nothing uncovered in the last versions they were run on.

**Sound:** asked 300 ms, got 311; asked 1000 ms, got 1006; no gaps. **Memory** at a second, one 1080p screen: +520 MB, +470 MB on the card, 61 pictures; back to 10
pictures at 20 ms.

**Wrong at first:**
- Following a plain square back lost it: the motion measured was the page's behind it. Each step back is now compared with the picture, and looked for
  nearby if it doesn't fit. The box that's followed also mustn't grow, only the one that's drawn.
- One drawing of ~750 had a corner of a part uncovered, on the last, still picture: a held box that glides to a new place was 2 px short. What a picture's own scan
  found is now always covered in full, in short-delay strict mode too. Then 0 of 809.
- Giving the card its memory back called a function by a wrong name, which restarted the screen's loop. Found by the memory test.
- An allowlisted window was only looked up when a picture was decided and when it went up. Now all the time in between.
- A censor from the scene before stayed 1.4 s in one test. Scanning for small content more often brought that to 0.7 s. The test's own limit (hardly ever)
  is still not met. It's on the safe side, so it was left.
- The very first run was thrown away: teasing was on and the card was busy with the running app.

**Not tested:** four screens or HDR with the longer delays, on the real screen, and the last version on the tuning clips. All tests together were kept to about 20 minutes.

**Existing tests, unmodified:** belly, exact outlines (2), eye bar, guard, loop (3), report, save, scan path, screens menu, shapes, security 14 of 14, API 9 of 9, the
menus and the panel pass (run on versions shortly before the last). Unit tests: 69, 14 of them new.

## Phase 11: the mouse, more lines, workouts (2026-12-25)

Asked for: fix the mouse tracking, 100 more lines, a physical punishment for wiping too much. Everything was drawn off screen; the loop ran on a made-up
screen (a stock photo of someone in leggings) with a made-up mouse. Not yet seen on a real monitor.

**Three things were wrong with the mouse:**

| | Before | Now |
|---|---|---|
| Steam: how much of the mouse's way in the last 0.8 s is wiped, at 400 / 1200 / 3000 / 6000 px/s (60 drawings a second) | max 100 / 51 / 49 / 39%, light 100 / 100 / 71 / 77% | 100% at all of them |
| What counts as touching, a slanting outline: share of the box that isn't the censor but got you caught | 67% | 0%, but for a 4 px margin |
| ... a rounded censor: share of it that didn't count | 38% | 1% (areas melted together: 2%, 8% at most) |
| Red light with a hand off a mouse that trembles by one pixel: caught | 50 of 50 | 0 of 20 |

- **Steam:** the mouse is only seen once a drawing, and each place was a dot of its own: gaps when it's quick. There was room for 24, so a longer wipe lost its
  beginning long before it fogged over. Now it's the way from place to place, and there's room for all of 2.6 s.
- **That opens more**, so what's open is added up at every drawing, over the censor's own shape, and all of it gets mistier past the intensity's limit. Most
  shown when wiping wildly: 0.18 of 0.20 (max), 0.39 of 0.45 (medium), 0.56 of 0.60 (light).
- **Cost:** 1.6 ms a drawing for a 640 x 480 censor while wiping (1.0 idle), 8.0 for a whole 2560 x 1440 screen (6.0 idle). The panel's preview 4 ms.

**In the real loop**, exact and rounded, and strict mode with 150 ms: beside an outline but inside its box a dare went on, on it it was over; wiping brought the
warning, then the workout, black over all of the censor.

**Wrong at first:** the shader's loop over the places, with its end in the loop's own condition, showed nothing at all: Windows' shader compiler gets that wrong.
With the same check inside the loop it's right.

Lines: 162 before, 319 now, all different; 15 of the new ones are about wiping. Lines too long for the widest censor aren't picked if there's a shorter one.
With `follow_mouse` off, steam and peek no longer come up as treats (the docs said so already). Unit tests: 84, 15 of them new; two of phase 8's were changed
(one leaves the workout out of what comes by chance and uses more seeds, one also looks for steam and peek without the mouse).

## Phase 12: following the scene, parts left bare (2026-12-25)

Asked for: the censor lighter in a calm scene and heavier in an intense one, with a remark at every change; and random censored parts that show sometimes.
Two settings, both off by default: `[tease] follow_scene` and `uncover`.

**How intense a scene is** (`tease.heat`): each part the last whole-screen scan found has a weight (genitals 0.65, bare breasts and butts 0.40, covered ones 0.15 to 0.25),
half of it when tiny, all of it from 30% of the picture's width and height; they're combined as chances are. Measured on 24 stretches of 40 s from the test videos,
5 frames a second (4800 frames; labels, scores and sizes only, nothing looked at or kept):

| Smoothed heat | 5% | 10% | 30% | 50% | 70% | 90% | 95% |
|---|---|---|---|---|---|---|---|
| of the frames with something censored | 0.42 | 0.46 | 0.58 | 0.66 | 0.73 | 0.80 | 0.83 |

With edges at 0.45, 0.58, 0.68 and 0.77 the five steps are on 10 / 16 / 28 / 27 / 19% of the time. Changes come 7 to 10 times a minute with 6 to 8 s between them, so it's 10 s
at least, and only in a build-up, a dare or a rest. Motion isn't used: scrolling a page would count as action. These videos are all explicit; photos and ordinary film
will be on the light side more.

**In the real loop** (stock photo of clothed people, off screen, the intense scene made up), exact and rounded, card and processor, still and moving, strict with 20 and 150 ms: during a
part left bare, one box of the 3 to 5 had nothing over its middle and the others did (twice two: the same part, held twice); in 2082 looks in between, none was bare. The strength
went medium, lightest, max, with a remark each time. Not yet seen on a real monitor.

**Seen on the way, not new:** with five copies running at once, a still picture that changes once a second was uncovered 2 or 3 times in the first 10 s: scans took longer than `hold_ms`.
The code from before this phase does the same; with three copies neither did.

Lines: 383 (24 for getting heavier, 24 for lighter, 16 for a part covered again). Unit tests: 96, 12 of them new.

## Phase 13: the censor itself: six styles, coming and going, jelly, beat, chips, a style per part (2026-12-26)

Asked for from a list of ideas. New styles `ascii`, `oil`, `curtain` (hiding), `smoke`, `shatter`, `hologram` (teases); `[overlay] transition`, `jelly`, `beat_sync`,
`damage` and `part_styles`, all off or neutral by default. Detection is unchanged.

**The rule for all of it:** a censor covers its whole shape from its first drawing to its last. An arrival plays over black; a wobble or a swell is the shape *and* the
bent shape, never the bent one alone. Only chips and the see-through styles let the picture through, by no more than `config.TEASE_VISIBLE`. Checked on the card's own
drawing, off screen (`tests/test_app.py` Drawn): four styles x 28 states of arriving, wobbling and pulsing, no pixel less covered than at rest; chips never add up to more
than their circles; the hologram and the open curtain at four moments and all strengths within the limit.

**Cost** of a drawing on an RTX 3060 at 2560 x 1440 (640 x 480 censor / the whole screen, ms): ascii .09 / .68, oil .19 / 1.5, curtain .06 / .40, smoke .27 / 1.1,
shatter .22 / 2.5, hologram .26 / 2.7; arriving in flames .81 / 4.4, a wobble .21 / 2.1, a beat .24 / 2.1, 24 chips .52 / 2.5. The old styles pay for the bigger shader: three
alternating runs of old and new gave about .10 -> .13 and .65 -> 1.0 (the card was busy with something else as well, so the numbers move about). Making the shader takes
0.9 s instead of 0.25, once a start, on a thread of its own. Listening to the sound and the mouse button: about 1% of one processor core, only while wanted.

**In the real loop** (stock photo of clothed people, off screen), everything on at once: exact and rounded, card and processor, still and moving, strict with 20 and 150 ms: over
1500 looks. Nothing stayed uncovered; most chipped away with 23 clicks in 11 s 6% (45% allowed). With 20 ms, in about one look of 270 a small new box was on the loop's list but
not among what's drawn yet, gone 10 ms later; the same with everything new switched off. In the log censors sometimes cleared for a moment; with old and new
side by side the old code did so too (phase 12's note on an overloaded card).

**Wrong at first:**
- The thread that listens to the sound set its own way of threading with Windows before loading the sound library, which then refused to load. In the app something else had loaded
  it already; in a program of its own nothing was heard, and nothing said so. Now it does it the library's way, and says so in the log if it can't hear.
- The beat was "louder than usual by so much", which music that's loud all the time hardly ever is. It now goes by how much the loudness varies: 1.4 beats a second on
  what was playing on this PC (loudness only), at rest for half of the time.
- "fade" as a transition's name was turned into `pulse` by the aliases for styles, so it's `soft`.
- In strict mode a held box doesn't know what was found there, so a part that wasn't found for a moment went back to the general style (in 25 to 59 of 268 looks).
  Its label is now remembered for as long as it's held: 0 of 267.
- Not new: settings the guard didn't know yet (guarded since an update) were accepted at every start without being written down, so a loosening edit of them
  could slip through until something else was saved. They're written down at the first start now.
- Working out the shape again for every effect made the shader 1.2 s to build.

A click on a chip reaches what's under the censor too: the window lets everything through, on purpose. Not yet seen on a real monitor.

Lines: 399 (16 for smoke, curtain and hologram). Unit tests: 111, 15 of them new; five of those draw on the graphics card, off screen, and are skipped without one.
