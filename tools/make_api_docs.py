"""Writes API.md, the control API reference, from the API's own list of settings (censor/api.py), so
the documented settings are always exactly the ones the API accepts.

    .venv\\Scripts\\python tools\\make_api_docs.py           (write API.md)
    .venv\\Scripts\\python tools\\make_api_docs.py --check   (exit 1 if API.md is out of date)
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from censor import api, config  # noqa: E402

OUT = ROOT / "API.md"

# (group title, [(setting, what it does)])
GROUPS = [
    ("Control and state", [
        ("paused", "Pause all censoring (detection stops; nothing is drawn)."),
        ("test_mode", "Also censor the harmless `test_labels`, to try things out on swimwear photos."),
        ("test_labels", "The labels test mode adds (see `labels` in `GET /options`)."),
        ("start_with_windows", "Start screen-censor when you sign in to Windows."),
        ("watchdog", "Start it again within ~4 s if it's ended without Quit."),
        ("gaming_mode", "`auto` follows the GPU load (gaming-mode rules below); `on` / `off` force it."),
    ]),
    ("Detection: what gets censored", [
        ("detection_enabled", "NSFW detection at all (on-screen text censoring still runs if on)."),
        ("strictness", "How readily and how much to censor; `max` includes lingerie, swimwear, bare belly."),
        ("clothed_butts", "Also censor clothed butts (jeans, leggings, shorts...) at any strictness."),
        ("clothed_butt_scores", "Scores a clothed butt needs: whole screen, tiles, small tiles."),
        ("never_censor", "Parts never censored, whatever the strictness level (see `parts` in `GET /options`)."),
        ("always_censor", "Parts always censored, whatever the strictness level."),
        ("show_belly", "Never censor the belly (cut out of the shapes around it; detections stay covered)."),
        ("labels", "Exactly which detector labels are censored (overrides the strictness level's list)."),
        ("min_score", "Score needed on the whole-screen scan (lower = censors more)."),
        ("tile_min_score", "Score needed on the tile scan."),
        ("fine_min_score", "Score needed on the small-content scan."),
        ("cross_check_px", "Tile hits big enough for a coarser scan to see must be confirmed by it (0 = off)."),
        ("scan", "How hard to look: `fast`, `balanced` (+ small images), `thorough`."),
        ("tile_rows", "Scales scanned on every changed frame: `0` = whole screen, N = N rows of tiles."),
        ("fine_rows", "Rows of the small-content pass (0 = off)."),
        ("fine_interval_ms", "How often the small-content pass runs."),
        ("model", "The detector: `hotscreen` (default), `hotscreen-nano`, `nudenet`, `nudenet-640`."),
        ("wide_scan", "NudeNet only: scan the screen in its own shape instead of a padded square."),
        ("use_gpu", "Run detection on the graphics card (DirectML)."),
        ("gpu_device", "Which graphics card (`auto` = the one with the most memory)."),
        ("keep_gpu_ready", "Keep the graphics card's clock up between scans: reacts faster after a quiet spell, uses more power."),
        ("threads", "CPU threads for detection when it runs on the CPU."),
    ]),
    ("Look: how it's censored", [
        ("style", "How censored areas look (hiding styles and tease styles)."),
        ("intensity", "How heavy the style is; for tease styles, how much shows through."),
        ("color", "Colour for solid / label / patterns / blinds / mesh / lace, or any `#RRGGBB`."),
        ("strength", "Smallest pixel block, in px."),
        ("shape", "`rounded` (curve that fully covers each area), `box`, `body` (follows the person) or `exact` (just the part's own outline)."),
        ("box_size", "How far past the detection the censor reaches, `normal` down to `barely`. With the exact shape: how much room the outline gets."),
        ("body_model", "What the `body` shape follows: `person` outline, `object` outline, or `skin` colour."),
        ("gpu_drawing", "Draw the censor on the graphics card (much faster); off = on the processor."),
        ("strict", "Strict mode: show a slightly delayed copy of the screen, and only pictures that have been checked. Needs `gpu_drawing`."),
        ("strict_delay_ms", "Strict mode: how far behind the real screen the copy is, in ms (at least; checking can take longer). From 100 on, what's found later is also put on the pictures still waiting."),
        ("strict_small_ms", "Strict mode: how long new content may wait for the scan for small parts, in ms (0 = don't wait)."),
        ("edge", "What's drawn around each censor (always outside it). Needs `gpu_drawing`."),
        ("edge_width", "How wide the edge is, in px."),
        ("edge_color", "Colour of a line or glow edge, or any `#RRGGBB`."),
        ("fade_ms", "How long a shape that changes or goes takes to fade out under the new one (0 = at once). Needs `gpu_drawing`."),
        ("caption", "Words on the censors: `own` = `label_text`, `teasing` / `strict` = changing lines. Needs `gpu_drawing`, but for the `label` style."),
        ("label_text", "What the `label` style and `caption` `own` say."),
        ("part_styles", "Another style for some parts: `{\"breasts\": \"hexagons\", \"covered_butts\": \"black\"}` (any style but `spotlight`; parts as in `never_censor`; `{}` = none)."),
        ("transition", "How a censor comes and goes: `soft` (fades, by `fade_ms`), `zip`, `slam`, `grow`, `burn` or `surprise`. Everything is covered from the first moment. Needs `gpu_drawing`."),
        ("jelly", "It wobbles and stretches when what's under it moves fast. Needs `gpu_drawing`."),
        ("beat_sync", "It swells and lights up with the sound that's playing. Needs `gpu_drawing`."),
        ("damage", "Clicking on it breaks a piece off, which grows back in 8 s; never more than the intensity's share for tease styles. Not while escalated. Needs `gpu_drawing`."),
        ("tease", "The teasing director: censors that play with you (docs/teasing.md)."),
        ("tease_mood", "How it treats you: `gentle`, `playful` or `cruel`."),
        ("tease_pace", "How long its build-ups and dares take."),
        ("tease_show", "How much a treat may let through: `nothing` (hearts), `little` (up to a fifth), `more` (up to nearly half), `lots` (up to 60%) or `most` (up to three quarters)."),
        ("tease_punish", "Punishments when caught, after a no and at random: `never`, `sometimes` or `often`. They only ever hide more. Wiping the steam too much is a workout, but for `never`."),
        ("tease_surprises", "A wheel, offers, red light, double or nothing, small gifts."),
        ("tease_words", "It talks, on the censors. `false`: no words on them at all, `caption` included (setting a `caption` switches it back on). Needs `gpu_drawing`, but for the `label` style."),
        ("tease_mouse", "Reaching for a censor with the mouse gets you caught, and wiping the steam too much gets you a workout."),
        ("tease_scene", "Lighter than your own intensity while the scene is calm, heavier when it gets intense, with a remark every time."),
        ("tease_uncover", "How often one censored part, picked at random, is left completely bare for a few seconds: `never`, `sometimes` or `often`."),
        ("body_refresh_ms", "How often the outline model looks again while the picture changes."),
        ("padding", "Extra pixels around each detection."),
        ("pad_ratio", "Plus this share of the detection's size, on each side."),
        ("merge", "Join censored areas that touch into one block."),
        ("hold_ms", "Keep an area censored this long after the detector last saw it."),
        ("face_censor", "Hide faces too while something NSFW is censored on that monitor."),
        ("pulse_period_s", "Pulse style: seconds for one fade from hidden to see-through and back (a heartbeat takes 0.4 x this)."),
        ("pulse_peak", "Pulse / heartbeat style: most visible point (`null` = the intensity's share)."),
        ("pulse_floor", "Pulse / heartbeat style: least visible point."),
        ("pulse_level", "Pulse / heartbeat style: hold at this visibility (`null` = fade again)."),
        ("spotlight_motion", "Spotlight style: `track` (rests on uncensored body parts) or `orbit`."),
        ("spotlight_slip", "Spotlight style: how far its window slips into what's censored (share of its radius)."),
    ]),
    ("Capture and speed", [
        ("monitor", "`\"all\"`, `0` (primary) or a monitor number (see `monitors` in `/status`)."),
        ("capture_method", "`auto` (desktop duplication / graphics capture) or `mss` (slower)."),
        ("max_fps", "Most scans a second on a changing monitor."),
        ("busy_fps", "Scans a second on a monitor that never stops changing (video, animated wallpaper)."),
        ("busy_after_s", "Seconds of non-stop change before a monitor counts as busy."),
        ("follow_fps", "How often censored areas follow moving video between scans."),
        ("ignore_wallpaper", "Wallpaper Engine's animation doesn't count as the screen changing."),
        ("censor_captures", "Screenshots and recordings show the censor too."),
    ]),
    ("Allowlist and on-screen text", [
        ("allowlist_apps", "Apps never censored (process names). A program can add, never remove the user's own."),
        ("allowlist_sites", "Sites never censored (as browsers show them in the title). Same rule."),
        ("ocr_enabled", "Censor lines of on-screen text that contain `ocr_words`."),
        ("ocr_words", "Words / phrases to censor on screen (any case)."),
        ("ocr_interval_ms", "How often the screen's text is read."),
        ("ocr_threads", "CPU threads for reading text."),
    ]),
    ("Escalation: stricter while porn is open", [
        ("escalate_enabled", "Raise strictness while a porn site (browser title) or NSFW video is open."),
        ("escalate_check_text", "Also while NSFW words are on screen (reads the screen's text)."),
        ("escalate_level", "The strictness it raises to."),
        ("escalate_hold_minutes", "How long it stays raised after the last one closed."),
        ("escalate_check_files", "Also look at the video files media players have open."),
        ("escalate_strict_mode", "Strict mode by itself while a porn site or NSFW video is open (also without `escalate_enabled`). Needs `gpu_drawing`."),
        ("escalate_check_seconds", "How often windows and players are checked."),
        ("escalate_text_seconds", "How often the screen's text is read for escalation."),
        ("escalate_text_min_matches", "Matching lines of text needed at once."),
    ]),
    ("Sound", [
        ("mute_audio", "Mute an app while something in its window is censored."),
        ("delay_sound", "Strict mode: play all sound later too, so it stays with the picture."),
    ]),
    ("Gaming mode (GPU guard)", [
        ("gpu_guard_enabled", "When the graphics card is busy (a game), stop censoring and block porn sites / players instead."),
        ("gpu_guard_network_block", "Also block ~77,000 porn domains PC-wide meanwhile (needs the admin helper)."),
        ("gpu_guard_on_percent", "GPU load (not counting screen-censor) that turns gaming mode on..."),
        ("gpu_guard_on_seconds", "...for this long."),
        ("gpu_guard_off_percent", "GPU load that turns it off again..."),
        ("gpu_guard_off_seconds", "...for this long."),
        ("gpu_guard_sites", "Sites whose browser windows get a \"Blocked\" panel."),
        ("gpu_guard_keywords", "Words in a browser title that get it a \"Blocked\" panel."),
        ("gpu_guard_browsers", "Which apps count as browsers."),
        ("gpu_guard_players", "Media players closed while gaming mode is on."),
    ]),
]


def accepts(kind) -> str:
    d = api._describe(kind)
    t = d.get("type", "")
    if t == "choice":
        vals = d["values"]
        return ", ".join(f"`{v}`" for v in vals)
    if "min" in d and "max" in d:
        return f"{t} {d['min']}-{d['max']}"
    if "min" in d:
        return f"{t} >= {d['min']}"
    return t


def settings_tables() -> str:
    names = [n for _, rows in GROUPS for n, _ in rows]
    missing = set(api.SETTINGS) - set(names)
    extra = set(names) - set(api.SETTINGS)
    if missing or extra or len(names) != len(set(names)):
        raise SystemExit(f"API.md groups out of step with censor/api.py: missing {sorted(missing)}, "
                         f"unknown {sorted(extra)}")
    out = []
    for title, rows in GROUPS:
        out.append(f"### {title}\n\n| Setting | Accepts | Applies | What it does |\n|---|---|---|---|")
        for name, what in rows:
            kind, restart = api.SETTINGS[name][2], api.SETTINGS[name][3]
            out.append(f"| `{name}` | {accepts(kind)} | {'restarts monitors' if restart else 'at once'} | {what} |")
        out.append("")
    return "\n".join(out)


def build() -> str:
    n = len(api.SETTINGS)
    styles = ", ".join(f"`{s}`" for s in config.STYLES)
    return f'''# screen-censor control API

screen-censor has a small HTTP + JSON API, so **any program can control it**: change any of its {n}
settings, lock the user's tray menu while it's in charge, schedule changes for later, and read what
the censor is doing. Use it to build a controller, a timer, an accountability tool, or to tie the
censor into another app. Everything here is also discoverable at run time with `GET /options`.

<!-- This file is generated by tools/make_api_docs.py from censor/api.py - edit those, then run it. -->

## Connecting

- **Address:** `http://127.0.0.1:8765` - this PC only. (`[api] host` / `port` in `config.toml`.)
- **Token:** every request needs the token from `config.toml` `[api] token` (made on first run), as
  `Authorization: Bearer <token>`. No or wrong token: `401`. The token is a password: only give it to
  the program that should have control. Changing it revokes access.
- **Body:** JSON (`Content-Type: application/json`). Answers are JSON, except `GET /report`.
- **Controller name:** say who you are with `"controller": "My app"` in the body (or the header
  `X-Controller: My app`). The user sees it in the tray ("Controlled by My app") and in the tamper log.

## How control works

1. **Take control** with `POST /control/acquire` - or just send `POST /settings`, which takes it
   automatically. While a program has control, the tray's settings, Pause, Restart and Quit are greyed
   out, and its settings override the user's.
2. **Change settings** with `POST /settings` - any combination in one request.
3. **Give control back** with `POST /control/release`: the user's own settings come back (or keep
   yours with `{{"keep_settings": true}}`).

The API never changes `config.toml`. Control survives restarts (`logs\\api_state.json`). Every
change is written to the user's tamper log (`logs\\tamper.log`), so it's never secret.

## Endpoints

| Request | Body | Does |
|---|---|---|
| `GET /status` | - | Everything about the censor now: control, all settings, schedules, presence, gaming mode, escalation, monitors |
| `GET /options` | - | Every setting with what it accepts (`type`, `values` or `min`/`max`) and whether it restarts the monitors |
| `GET /report` | - | The accountability report as an HTML page |
| `POST /control/acquire` | `{{"controller": "My app"}}` | Take control (locks the tray) |
| `POST /settings` | `{{"controller": "My app", "strictness": "max", "style": "black"}}` | Change settings; takes control if nobody has it |
| `POST /schedule` | `{{"label": "freetime", "after_seconds": 1200, "settings": {{"paused": false}}}}` | Apply settings once, later - even if your program has gone or the app restarted |
| `POST /control/release` | `{{}}` or `{{"keep_settings": true}}` | Give control back |
| `POST /restart` | `{{}}` | Restart cleanly (e.g. after an update); control carries over |

**Errors.** A bad value is refused with a reason per setting (HTTP `400`,
`{{"ok": false, "applied": {{...}}, "errors": {{"style": "..."}}}}`); the good ones in the same request
still apply. Unknown endpoint: `404`. A `strictness` change is applied first, so explicit values
like `min_score` in the same request override the level.

## `GET /status`

```json
{{
  "locked": true,
  "controller": "My app",
  "since": "2026-11-30 14:09:30",
  "settings": {{"strictness": "max", "style": "pixelate", "...": "every setting below"}},
  "overrides": {{"strictness": "max"}},
  "schedules": [{{"label": "freetime", "in_seconds": 840, "settings": {{"paused": false}}}}],
  "schedule": {{"label": "freetime", "in_seconds": 840, "settings": {{"paused": false}}}},
  "presence": {{
    "started_at": 1795900000.0, "last_seen": 1795903600.0, "starts_with_windows": true,
    "downtime": [{{"from": 1795800000.0, "to": 1795803600.0, "seconds": 3600, "kind": "quit"}}]
  }},
  "gpu_guard": {{"active": false, "gpu_percent": 12, "own_gpu_percent": 3, "forced": null,
                "available": true, "blocked_windows": 0,
                "network_block": {{"installed": false, "blocked": false, "domains": 0, "at": "", "error": null}}}},
  "escalation": {{"enabled": true, "check_text": true, "text_ocr_on": "GPU", "active": false, "level": "max", "strict_mode": false,
                 "since": null, "goes_back_to": null, "goes_back_in_seconds": null, "open": []}},
  "monitors": [{{"number": 1, "width": 2560, "height": 1440, "left": 0, "top": 0, "primary": true}}]
}}
```

- `overrides`: what your program has set (what goes back when you release).
- `schedules`: pending scheduled changes, soonest first (`schedule` is the soonest, for older clients).
- `presence.downtime`: when the censor wasn't running, so a controller can tell if it was turned off
  while it wasn't watching. `kind`: `quit` (quit on purpose), `censor_off` (ended without Quit: Task
  Manager or a crash), `pc_off` (Windows shut down / restarted), `not_started` (not started for a
  while after Windows started). Gaps under 45 s aren't recorded.
- `escalation.open`: what's raising strictness now: `{{"kind", "app", "what", "match", "found_in"}}`.

## Schedules

`POST /schedule` applies settings once, `after_seconds` from now, on its own - even if your program
has closed or the PC restarted (missed ones fire at the next start). Each `label` is its own slot:
scheduling a label again replaces only that one; empty `settings` cancels it. Releasing control
cancels them all. Use them for free time that re-locks itself, a level that lasts a day, or a
fail-safe that hands control back if your program crashes:

```json
{{"label": "failsafe", "after_seconds": 7200, "settings": {{"strictness": "strict", "paused": false}}}}
```

## Settings

`POST /settings` accepts any of these, in any combination. "Restarts monitors" means detection
restarts on its own for about a second; everything else applies at once. `style` is one of
{styles}. The detector `labels` are listed by `GET /options`.

{settings_tables()}
Not in the API on purpose: the `[api]` section itself (so a controller can't lock itself or others
out) and `resolution` (only for custom model files).

## Examples

All examples read the token from `config.toml` (`[api] token`).

**PowerShell**

```powershell
$token = (Select-String -Path config.toml -Pattern '^token = "(.*)"').Matches[0].Groups[1].Value
$h = @{{ Authorization = "Bearer $token" }}
$api = "http://127.0.0.1:8765"
Invoke-RestMethod -Method Post "$api/settings" -Headers $h -ContentType application/json `
  -Body '{{"controller": "PowerShell", "strictness": "max", "style": "black"}}'
(Invoke-RestMethod "$api/status" -Headers $h).settings.strictness
Invoke-RestMethod -Method Post "$api/control/release" -Headers $h -ContentType application/json -Body '{{}}'
```

**Python** (standard library only)

```python
import json, tomllib, urllib.request

token = tomllib.load(open("config.toml", "rb"))["api"]["token"]

def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8765" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={{"Authorization": f"Bearer {{token}}",
                                          "Content-Type": "application/json"}})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())

call("POST", "/settings", {{"controller": "My script", "style": "pulse", "pulse_period_s": 1.5}})
print(call("GET", "/status")["settings"]["style"])
call("POST", "/control/release", {{}})
```

**curl**

```
curl -H "Authorization: Bearer <token>" http://127.0.0.1:8765/status
curl -X POST -H "Authorization: Bearer <token>" -H "Content-Type: application/json" -d "{{\\"paused\\": true, \\"controller\\": \\"curl\\"}}" http://127.0.0.1:8765/settings
```

**JavaScript** (Node 18+)

```js
const token = "<token from config.toml>";
const api = (path, body) => fetch("http://127.0.0.1:8765" + path, {{
  method: body ? "POST" : "GET",
  headers: {{ Authorization: `Bearer ${{token}}`, "Content-Type": "application/json" }},
  body: body && JSON.stringify(body),
}}).then(r => r.json());

await api("/settings", {{ controller: "My app", strictness: "strict", face_censor: "eye_bar" }});
console.log((await api("/status")).locked);
await api("/control/release", {{}});
```

**Included client** (`tools\\api_client.py`, reads the token itself):

```powershell
.venv\\Scripts\\python tools\\api_client.py set strictness=max style=black
.venv\\Scripts\\python tools\\api_client.py status
.venv\\Scripts\\python tools\\api_client.py release
```

## Being a good controller

- Name yourself (`controller`), and **release control** when you're done.
- Add a **fail-safe schedule** that hands control back if your program stops unexpectedly.
- Allowlisted apps and sites stay exempt: you can add to `allowlist_apps` / `allowlist_sites`, but
  the user's own entries are always kept.
- It's a commitment tool, not a lock against the PC's owner: everything you do is in the tamper log.
'''


def main() -> int:
    text = build()
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("API.md is out of date: run tools\\make_api_docs.py")
            return 1
        print("API.md is up to date")
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({len(api.SETTINGS)} settings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
