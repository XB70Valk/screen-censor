# Self-control and security

[← Documentation](README.md) · [Main page](../README.md) · [Control API](../API.md)

**On this page:** 
- [Security](#security)
- [Watchdog](#watchdog)
- [Escalation (porn sites and videos)](#escalation-porn-sites-and-videos)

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
place to change settings; a change made there accepts that one setting, not other edits that happen to be
in the file). Every 2 s while it runs, and once at startup (for edits made while it
wasn't running), the file is compared with them: a change that loosens censoring is put back in
the file, logged, and a tray notice says so; a change that makes it stricter (or doesn't matter)
is kept, and applies at the next Restart as before.

Loosening (`censor/fileguard.py` RULES): a lower strictness / scan / escalation level, a smaller box
size, a lighter intensity, a tease style instead of a hiding one, hiding faces off, protective
switches off (detection, clothed butts, single parts, OCR, escalation and its text check and strict mode, the
watchdog, muting, strict mode or a shorter delay for it, drawing on the graphics card, which it needs,
NudeNet's screen-shaped look, merging),
`show_belly` or gaming mode on, the teasing director on, its treats showing more, its following the scene or leaving parts bare, chips where you click, a see-through style for one part, a weaker detector or one of your own, fewer or no small tiles, a see-through or
thinner censor, higher score thresholds, shorter holds, fewer checks per second, apps
or sites added to an allowlist / ignore list, words, labels, sites, recorders, browsers or players taken off a
list, not every monitor, or the API host changed. A setting taken out of the file counts as its default. A file
with a typo in it is reported by line, and the app doesn't start on it. Tested: lower strictness, an allowlisted app, and the watchdog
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

`[escalate] enabled = true` (also tray > Max strictness while porn sites / videos are
open, and the API's `escalate_enabled`; off in the example settings) raises strictness to `max` while a porn website or an
NSFW video is open, and writes what happened to `logs\escalation.log` (and the main log).

What it looks at, every 2 seconds in its own thread (~11 ms a check), and within 0.2 s when a browser or
player shows another title:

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

### Strict mode by itself

`[escalate] strict_mode = true` (off by default; tray > Strict mode while porn sites / videos are open; the API's
`escalate_strict_mode`) switches [strict mode](how-it-works.md#strict-mode) on when one of these opens, and
off again `hold_minutes` after the last one closed. So the screen (and the sound) is only late while it matters.

- It's its own switch: it works with raising strictness off, and with it on you get both.
- With the check for NSFW words on too, those count as well.
- Strict mode switched on by hand stays on.
- A page counts from when its title is there, so the first moment of it is shown the usual way.

### What the log looks like

For a test with harmless stand-ins (a blank window titled like a porn page, an empty file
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
strict_mode = false    # strict mode by itself while one of them is open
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
