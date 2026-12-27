# Apps, games and sound

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Sound](#sound)
- [GPU guard (gaming mode)](#gpu-guard-gaming-mode)
- [Allowlist (games and other trusted apps)](#allowlist-games-and-other-trusted-apps)

## Sound

`[audio] mute_censored = true` (also tray > Mute sound of censored apps, and the API's
`mute_audio`) mutes an app while something in its window is censored, and unmutes it one second
after the censoring stops. It works per app through Windows' own volume mixer:

- Apps are matched by name, because browsers play sound from a separate helper process. So all
  tabs of that browser go quiet, not only the censored one.
- Only what it muted is unmuted: an app you muted yourself stays muted.
- What's muted is written to `logs\muted.json`; if screen-censor is ended while something is
  muted, the next start unmutes it. Quit unmutes everything.
- Windows remembers a program's mute after it's closed. An app that was closed while muted is unmuted when it
  comes back, also after a restart of the PC.
- YouTube and other allowlisted apps and sites are never censored, so never muted.

### Sound in strict mode

In [strict mode](how-it-works.md#strict-mode) the picture is a moment late, so the sound is held back as well
(`[audio] delay_with_strict`, on by default; tray > Delay sound with strict mode; the API's `delay_sound`).
No driver is needed and your sound output isn't changed:

- Each program that plays something is turned down to 1/1000 in Windows' volume mixer (you'll see that in
  the mixer), recorded by Windows' own program recording, and played again, late, at its own volume.
- **The shortest delay is about 55 ms**, as recording and playing take that long. With the default 20 ms of
  strict mode the sound is then ~35 ms behind the picture, which is hard to notice. For an exact match,
  pick a strict mode delay of 60 ms or more.
- Changing a program's volume while it's delayed works: the new volume is taken over.
- **It can't blare.** What's played is held against how loud the program itself says it is, so a volume that
  jumps back up doesn't get made 1000 times louder.
- **Volumes are put back** when strict mode or the app ends. A helper program does the delaying; if the app is
  ended in whatever way, it puts them back by itself. If the helper is ended, the app does it. They're
  also written to `logs\sound_delay.json`, for the next start after a power cut. A program that was closed
  while turned down gets its volume back when it's opened again.
- Not delayed: Windows' own sounds, programs using a device exclusively or not letting themselves be
  recorded, and the mixers of virtual sound cards (SteelSeries Sonar, Voicemeeter): what comes out of
  those was delayed already.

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
