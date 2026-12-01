# Installing and running

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Install](#install)
- [Run](#run)
- [Testing safely (no explicit material needed)](#testing-safely-no-explicit-material-needed)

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
| Censor clothed butts | Also censor butts in jeans, leggings, shorts, short skirts, at any strictness (see [Clothed butts](detection.md#clothed-butts)). Switches instantly |
| Max strictness while porn sites / videos are open | See [Escalation](self-control.md#escalation-porn-sites-and-videos) |
| Mute sound of censored apps | While something in a window is censored, that app is muted (see [Sound](apps-and-games.md#sound)) |
| GPU guard (gaming mode) | See [GPU guard](apps-and-games.md#gpu-guard-gaming-mode) |
| Bring back if closed (watchdog) | Start screen-censor again if it's ended without Quit (see [Watchdog](self-control.md#watchdog)) |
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
