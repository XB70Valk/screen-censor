# screen-censor

**Real-time NSFW screen censor and porn blocker for Windows.**

[![Latest release](https://img.shields.io/github/v/release/XB70Valk/screen-censor?label=download)](https://github.com/XB70Valk/screen-censor/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/XB70Valk/screen-censor/total)](https://github.com/XB70Valk/screen-censor/releases)
[![Check](https://github.com/XB70Valk/screen-censor/actions/workflows/check.yml/badge.svg)](https://github.com/XB70Valk/screen-censor/actions/workflows/check.yml)
[![Licence: AGPL-3.0](https://img.shields.io/github/license/XB70Valk/screen-censor)](LICENSE)
![Windows 10 | 11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6)

**screen-censor** is a free, open-source NSFW filter that detects nudity anywhere on your screen and
blurs, pixelates or blacks it out live - in browsers, videos, games and apps, on every monitor. It
runs entirely on your own PC with GPU-accelerated AI detection and sends nothing anywhere.

### [⬇ Download for Windows](https://github.com/XB70Valk/screen-censor/releases/latest) · [Documentation](docs/README.md) · [Control API](API.md) · [Report a problem](https://github.com/XB70Valk/screen-censor/issues/new/choose)

## Quick start

1. **Download** `screen-censor-vX.Y.zip` from the
   [latest release](https://github.com/XB70Valk/screen-censor/releases/latest).
2. **Extract it**: right-click the ZIP > **Extract All...**, into a folder that will stay put (for
   example `Documents\screen-censor`).
3. **Double-click `install.bat`** in that folder. If Windows says "Windows protected your PC", click
   **More info** > **Run anyway**.

The installer sets up everything (Python, packages, the detection models - about 5-10 minutes the
first time) and starts screen-censor. A **red dot** appears in the system tray, bottom right:
**click it** for the control panel. [More about installing](docs/install.md)

## What it does

| | |
|---|---|
| **Censors nudity live** | On the whole screen and every monitor, following moving video smoothly. ~4 ms per scan on an RTX 3060. [→](docs/how-it-works.md) |
| **Your choice of look** | Pixelate, blur, frosted glass, black bar, colours, honeycomb, "tease" styles (veil, blinds, mesh, lace, pulse, heartbeat, peek, spotlight, steam, smoke, shattered glass and more), a style for each part, zips and burns, jelly and beat sync, edges and glows, your own words; rounded, body-shaped or exact-outline censors. [→](docs/look.md) |
| **You choose what's censored** | Strictness levels from exposed genitals only up to lingerie, swimwear and clothed butts, plus an on/off switch for each body part. [→](docs/detection.md) |
| **Porn blocker** | Raises strictness while porn sites, NSFW videos or NSFW text are on screen; can block ~77,000 porn domains. [→](docs/self-control.md#escalation-porn-sites-and-videos) |
| **Strict mode** | Optional: shows the screen a moment late (20 ms, up to a second for the best censoring), so only pictures that have been checked are ever seen. Sound is delayed too. Can switch itself on while a porn site or video is open. [→](docs/how-it-works.md#strict-mode) |
| **Teasing** | Optional: the censors play with you, with dares, treats, punishments and surprises. [→](docs/teasing.md) |
| **Hides faces** | Blur, pixelate, an eye bar that follows head tilt, or a smiley - while NSFW content is shown. [→](docs/look.md#hiding-faces) |
| **Leaves trusted apps alone** | Games, apps and sites on your allowlist are never covered. [→](docs/apps-and-games.md) |
| **Covers screenshots and recordings** | Print Screen, the Snipping Tool and recorders like OBS capture the censor too. [→](docs/self-control.md#screenshots-and-recordings-show-the-censor) |
| **Built for self-control** | Tamper log, a settings guard, a keeper that restarts it, and an accountability report. [→](docs/self-control.md) |
| **Controllable by other programs** | An HTTP API for every setting, with locking and schedules. [→](API.md) |

## Using it

**Click the red dot** for the control panel: what's hidden, the look (with a live picture of each style), teasing,
strict mode, the self-control switches, screens and Pause. Right-clicking it gives a short menu.

![The control panel: the Home and Look pages](docs/panel.png)

Changes apply instantly. **App ▸ Open the settings file** opens `config.toml`, where every setting (including the
allowlist) is explained next to it; after editing that, choose **Restart**.

To try it safely without any explicit material, turn on **Test mode** on the panel's Home page: it also censors
swimwear, so any beach photo shows how it looks. [More](docs/install.md#testing-safely-no-explicit-material-needed)

## Documentation

| | |
|---|---|
| **[Installing and running](docs/install.md)** | Install, run, the control panel, testing safely |
| **[What gets censored](docs/detection.md)** | Strictness, scan modes, clothed butts, the belly, detection models |
| **[How it looks](docs/look.md)** | Styles, the spotlight, hiding faces, censor shapes |
| **[Teasing](docs/teasing.md)** | Censors that play with you: dares, treats, punishments and surprises |
| **[Self-control and security](docs/self-control.md)** | Tamper log, settings guard, keeper, screenshots, accountability report, escalation |
| **[Apps, games and sound](docs/apps-and-games.md)** | Allowlist, gaming mode, network block, muting |
| **[How it works and speed](docs/how-it-works.md)** | Detection, reaction time, video, limitations |
| **[Control API](API.md)** | Every endpoint and setting, with examples |
| **[Changelog](CHANGELOG.md)** | What's new in each version |
| **[Licences](docs/licences.md)** | This project and everything it uses |

## FAQ

**Does it send anything about me anywhere?**
No. It runs entirely on your PC. It only downloads things while installing (Python packages and the
detection models).

**Do I need a gaming graphics card?**
No, but it helps. With a DirectX 12 graphics card a scan takes a few milliseconds (~4 on an RTX 3060); without one it runs on
the processor, more slowly.

**Will it slow down my games?**
Add your games to the allowlist (when one fills the screen, scanning stops there), or turn on gaming
mode, which steps back while the graphics card is busy. [More](docs/apps-and-games.md)

**Can it be switched off?**
Yes - Pause or Quit in the tray (unless a program you've given control has locked the tray). The
self-control features make it harder to switch off *quietly*: every change is logged.
[More](docs/self-control.md)

**How do I update?**
Quit screen-censor first (right-click the red dot > **Quit**), or the old version keeps running. Then download the new
release, extract it over your folder (your `config.toml` and the models are kept) and double-click `install.bat` again.
[What's new in each version](CHANGELOG.md)

**How do I uninstall?**
In the tray: turn off **Start with Windows**, then **Quit**. If you installed the keeper or the network
block, run `admin\uninstall_keeper.ps1` / `admin\uninstall.ps1`. Then delete the folder and the
desktop shortcut.

## Support and security

- **Problems or ideas:** [open an issue](https://github.com/XB70Valk/screen-censor/issues/new/choose).
  Please never attach NSFW screenshots - describe what you saw.
- **Security problems:** report them privately, see [SECURITY.md](SECURITY.md).

## Licence

GNU Affero General Public License v3.0 ([LICENSE](LICENSE)), as the AGPL detectors it builds on
require. Built only from open components ([licences](docs/licences.md)); it is not a copy or
modification of any other product.
