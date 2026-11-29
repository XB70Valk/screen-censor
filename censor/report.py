"""Accountability report: one self-contained HTML page (logs\\accountability.html) of how the censor
has been kept on, for you or someone you trust to look at. Tray > Accountability report opens it;
the API serves it at GET /report.

Made from what the censor already records:
  logs\\downtime.json   when it wasn't running, and why (ended without Quit / quit / PC off)
  logs\\tamper.log      quits, pauses, settings changed (loosening ones marked), config.toml
                       edits put back, API control, watchdog / keeper restarts, screenshots
  logs\\escalation.log  porn sites, NSFW videos and NSFW text on screen

    .venv\\Scripts\\python -m censor.report        (write it and open it)
"""
from __future__ import annotations

import html
import json
import re
import time
import tomllib
from collections import defaultdict
from pathlib import Path

from . import config, fileguard

LOGS = config.ROOT / "logs"
OUT = LOGS / "accountability.html"
DAYS = 30
TIMELINE_DAYS = 14

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\s+(.*)$")
_SETTING = re.compile(r"setting changed in the app: \[(\w+)\] (\w+) (.*) -> (.*)$")

# event kinds: (label, counts as an incident - breaks the "days clean" streak)
KINDS = {
    "off": ("Ended without Quit", True),
    "quit": ("Quit", True),
    "pause": ("Paused", True),
    "loosened": ("Setting loosened", True),
    "blocked": ("File edit blocked", True),
    "escalation": ("Escalation (porn site / video / text)", True),
    "setting": ("Setting changed", False),
    "api": ("API", False),
    "restart": ("Brought back (watchdog / keeper)", False),
    "capture": ("Screenshot / recording", False),
    "start": ("Started", False),
    "other": ("Other", False),
}


def _read_lines(name: str) -> list[tuple[float, str]]:
    out = []
    for path in (LOGS / (name + ".1"), LOGS / name):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            m = _LINE.match(line)
            if m:
                out.append((time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")), m.group(2)))
    return out


def _value(text: str):
    try:
        return tomllib.loads(f"v = {text}")["v"]
    except Exception:
        return text.strip()


def _classify(msg: str) -> str:
    m = _SETTING.search(msg)
    if m:
        s, k, old, new = m.groups()
        rule = fileguard.RULES.get((s, k))
        if old == "None":
            old_v = config.DEFAULTS.get(s, {}).get(k)
        else:
            old_v = _value(old)
        if rule is not None and fileguard.looser(rule, old_v, _value(new)):
            return "loosened"
        return "setting"
    if "Start with Windows off" in msg:
        return "loosened"
    if "quit from the tray" in msg:
        return "quit"
    if "detection paused" in msg:
        return "pause"
    if "put back" in msg:
        return "blocked"
    if msg.startswith("API"):
        return "api"
    if msg.startswith(("watchdog:", "keeper:")):
        return "restart"
    if msg.startswith("screenshot / recording"):
        return "capture"
    if msg.startswith("screen-censor started"):
        return "start"
    return "other"


def events(now: float | None = None) -> list[dict]:
    """Everything in the last DAYS days, newest first: {t, kind, text}."""
    now = now or time.time()
    since = now - DAYS * 86400
    ev = []
    for t, msg in _read_lines("tamper.log"):
        if t >= since and "before that it" not in msg:  # (downtime comes from downtime.json)
            ev.append({"t": t, "kind": _classify(msg), "text": msg})
    for t, msg in _read_lines("escalation.log"):
        if t >= since and msg.startswith(("NSFW website", "NSFW video", "NSFW text")):
            ev.append({"t": t, "kind": "escalation", "text": msg})
    try:
        down = json.loads((LOGS / "downtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        down = []
    boots, shuts = _windows_events(since - 86400)
    for d in down if isinstance(down, list) else []:
        if d.get("to", 0) < since:
            continue
        a, b, kind = d["from"], d["to"], d.get("kind")
        if kind == "quit":
            ev.append({"t": a, "kind": "quit_gap", "seconds": b - a,
                       "text": f"not running (quit) for {_span(b - a)}, until {_when(b)}"})
        elif kind == "not_started":
            ev.append({"t": a, "kind": "off", "seconds": b - a,
                       "text": f"not started after the PC started: off for {_span(b - a)}, until {_when(b)}"})
        elif kind == "censor_off":
            for s0, s1, k in _split_gap(a, b, boots, shuts):
                if k == "pc_off":
                    continue
                what = ("not started after the PC started" if k == "not_started"
                        else "ended without Quit (Task Manager, or a crash) while the PC was on")
                ev.append({"t": s0, "kind": "off", "seconds": s1 - s0,
                           "text": f"{what}: off for {_span(s1 - s0)}, until {_when(s1)}"})
    ev.sort(key=lambda e: -e["t"])
    return ev


def _windows_events(since: float) -> tuple[list, list]:
    """When Windows started (event 6005) and shut down cleanly (6006) since then, from the
    System event log - to tell "the PC was off" from "the censor was ended" in old records."""
    import subprocess
    days = max(1, int((time.time() - since) / 86400) + 1)
    ps = ("Get-WinEvent -FilterHashtable @{LogName='System'; Id=6005,6006; StartTime=(Get-Date).AddDays(-%d)} "
          "-ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Id) $(([DateTimeOffset]$_.TimeCreated).ToUnixTimeSeconds())\" }") % days
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                             text=True, timeout=30, creationflags=0x08000000).stdout
    except Exception:
        return [], []
    boots, shuts = [], []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit():
            (boots if parts[0] == "6005" else shuts).append(float(parts[1]))
    return sorted(boots), sorted(shuts)


def _split_gap(a: float, b: float, boots: list, shuts: list) -> list[tuple[float, float, str]]:
    """An old "ended without Quit" gap [a, b], split by Windows starting / shutting down in it:
    (start, end, "off" - the PC on, the censor not running | "pc_off" | "not_started" - after
    Windows started). A shutdown without a clean-shutdown record (power lost, a crash) counts as
    the PC being off from the last thing known (the benefit of the doubt)."""
    evs = sorted([(t, "boot") for t in boots if a < t < b] + [(t, "shut") for t in shuts if a < t < b])
    if not any(k == "boot" for _, k in evs):
        return [(a, b, "off")]
    out, on, since, booted = [], True, a, False
    if evs[0][1] == "boot":  # went down uncleanly right after the censor's last sign of life
        on = False
    for t, k in evs:
        if k == "shut" and on:
            out.append((since, t, "pc_off" if t - since < 180 else ("not_started" if booted else "off")))
            on, since = False, t
        elif k == "boot":
            out.append((since, t, "pc_off"))
            on, since, booted = True, t, True
    if on:
        out.append((since, b, "not_started" if b - since > 180 else "pc_off"))
    return out


def _when(t: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


def _span(s: float) -> str:
    s = int(s)
    if s < 90:
        return f"{s} s"
    if s < 5400:
        return f"{s // 60} min"
    if s < 172800:
        return f"{s / 3600:.1f} h"
    return f"{s / 86400:.1f} days"


def summary(ev: list[dict], now: float) -> dict:
    def window(days):
        since = now - days * 86400
        w = [e for e in ev if e["t"] >= since]
        off = sum(e.get("seconds", 0) for e in w if e["kind"] == "off")
        quit_off = sum(e.get("seconds", 0) for e in w if e["kind"] == "quit_gap")
        count = defaultdict(int)
        for e in w:
            count[e["kind"]] += 1
        return {"off_s": off, "quit_off_s": quit_off, "count": count}
    incidents = [e for e in ev if KINDS.get(e["kind"], ("", False))[1] or e["kind"] == "quit_gap"]
    last = incidents[0] if incidents else None
    return {"week": window(7), "month": window(DAYS), "last": last,
            "clean_days": (now - last["t"]) / 86400 if last else None}


def build(now: float | None = None) -> str:
    now = now or time.time()
    ev = events(now)
    sm = summary(ev, now)
    e = html.escape

    def card(label, value, sub=""):
        return (f'<div class="card"><div class="v">{e(value)}</div><div class="l">{e(label)}</div>'
                + (f'<div class="s">{e(sub)}</div>' if sub else "") + "</div>")

    w, m = sm["week"], sm["month"]
    if sm["last"]:
        streak = f"{sm['clean_days']:.1f}" if sm["clean_days"] < 10 else f"{sm['clean_days']:.0f}"
        streak_sub = f"last: {KINDS.get(sm['last']['kind'], ('Quit',))[0] if sm['last']['kind'] != 'quit_gap' else 'Not running (quit)'}, {_when(sm['last']['t'])}"
    else:
        streak, streak_sub = f"{DAYS}+", "nothing in the record"
    cards = "".join([
        card("days clean", streak, streak_sub),
        card("off without Quit, 7 days", _span(w["off_s"]) if w["off_s"] else "0", f"30 days: {_span(m['off_s']) if m['off_s'] else '0'}"),
        card("quit / off on purpose, 7 days", _span(w["quit_off_s"]) if w["quit_off_s"] else "0", f"30 days: {_span(m['quit_off_s']) if m['quit_off_s'] else '0'}"),
        card("settings loosened, 7 days", str(w["count"]["loosened"]), f"30 days: {m['count']['loosened']}"),
        card("file edits blocked, 7 days", str(w["count"]["blocked"]), f"30 days: {m['count']['blocked']}"),
        card("escalations, 7 days", str(w["count"]["escalation"]), f"30 days: {m['count']['escalation']}"),
    ])

    # day by day
    rows = []
    for i in range(TIMELINE_DAYS):
        day0 = time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)), "%Y-%m-%d"))
        day1 = day0 + 86400
        de = [x for x in ev if day0 <= x["t"] < day1]
        off = sum(min(x["t"] + x.get("seconds", 0), day1) - max(x["t"], day0)
                  for x in ev if x["kind"] == "off" and x["t"] < day1 and x["t"] + x.get("seconds", 0) > day0)
        qoff = sum(min(x["t"] + x.get("seconds", 0), day1) - max(x["t"], day0)
                   for x in ev if x["kind"] == "quit_gap" and x["t"] < day1 and x["t"] + x.get("seconds", 0) > day0)
        c = defaultdict(int)
        for x in de:
            c[x["kind"]] += 1
        bad = off > 0 or any(c[k] for k in ("quit", "pause", "loosened", "blocked", "escalation"))
        bar_off = max(0.0, min(1.0, off / 86400))
        bar_q = max(0.0, min(1.0 - bar_off, qoff / 86400))
        rows.append(
            f'<tr class="{"bad" if bad else ""}"><td>{time.strftime("%a %d %b", time.localtime(day0))}</td>'
            f'<td class="bar"><div><span class="off" style="width:{bar_off * 100:.1f}%"></span>'
            f'<span class="qoff" style="width:{bar_q * 100:.1f}%"></span></div></td>'
            f'<td>{_span(off) if off else ""}</td><td>{_span(qoff) if qoff else ""}</td>'
            + f"<td>{max(c['quit'], c['quit_gap']) or ''}</td>"
            + "".join(f"<td>{c[k] or ''}</td>" for k in ("pause", "loosened", "blocked", "escalation"))
            + "</tr>")
    table = "\n".join(rows)

    items = []
    for x in ev[:200]:
        label = "Not running (quit)" if x["kind"] == "quit_gap" else KINDS.get(x["kind"], ("Other",))[0]
        hot = x["kind"] in ("off", "loosened", "blocked", "escalation", "quit", "pause")
        items.append(f'<tr class="{"hot" if hot else ""}"><td class="t">{_when(x["t"])}</td>'
                     f'<td><span class="tag">{e(label)}</span></td><td>{e(x["text"])}</td></tr>')
    log_rows = "\n".join(items) or '<tr><td colspan="3">Nothing recorded yet.</td></tr>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Censor accountability</title>
<style>
:root {{ --bg:#f7f7f5; --fg:#1c1c1e; --muted:#6b6b70; --card:#fff; --line:#e4e4e0; --bad:#c2410c; --bad-bg:#fff1ea; --qoff:#a3a3a3; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#141416; --fg:#ececef; --muted:#9a9aa2; --card:#1d1d21; --line:#2c2c32; --bad:#fb923c; --bad-bg:#2a1c14; --qoff:#5b5b62; }} }}
body {{ margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 "Segoe UI", system-ui, sans-serif; }}
main {{ max-width:1000px; margin:0 auto; padding:28px 16px 48px; }}
h1 {{ font-size:24px; margin:0 0 4px; }} h2 {{ font-size:17px; margin:32px 0 10px; }}
.sub {{ color:var(--muted); margin:0 0 20px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:10px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
.card .v {{ font-size:26px; font-weight:600; }} .card .l {{ color:var(--muted); font-size:13px; }}
.card .s {{ color:var(--muted); font-size:12px; margin-top:4px; }}
.wrap {{ overflow-x:auto; background:var(--card); border:1px solid var(--line); border-radius:10px; }}
table {{ border-collapse:collapse; width:100%; font-size:13.5px; }}
th, td {{ text-align:left; padding:7px 10px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; font-size:12.5px; }}
tr:last-child td {{ border-bottom:none; }}
tr.bad td:first-child {{ color:var(--bad); font-weight:600; }}
td.bar div {{ width:160px; height:10px; background:var(--line); border-radius:5px; overflow:hidden; display:flex; }}
td.bar .off {{ background:var(--bad); }} td.bar .qoff {{ background:var(--qoff); }}
td.t {{ white-space:nowrap; color:var(--muted); }}
.tag {{ font-size:12px; padding:1px 7px; border-radius:9px; border:1px solid var(--line); white-space:nowrap; }}
tr.hot .tag {{ border-color:var(--bad); color:var(--bad); background:var(--bad-bg); }}
.note {{ color:var(--muted); font-size:12.5px; margin-top:28px; }}
</style></head><body><main>
<h1>Censor accountability</h1>
<p class="sub">Made {e(_when(now))} from the censor's own records, last {DAYS} days.</p>
<div class="cards">{cards}</div>
<h2>Day by day</h2>
<div class="wrap"><table>
<tr><th>Day</th><th>Off (red: ended without Quit, grey: quit)</th><th>Off, no Quit</th><th>Off, quit</th><th>Quits</th><th>Pauses</th><th>Loosened</th><th>Edits blocked</th><th>Escalations</th></tr>
{table}
</table></div>
<h2>What happened</h2>
<div class="wrap"><table>
<tr><th>When</th><th>What</th><th>Details</th></tr>
{log_rows}
</table></div>
<p class="note">"Ended without Quit" means it was closed from Task Manager or crashed (the watchdog and keeper then bring
it back). Loosened settings are the ones that censor less (lower strictness, a feature switched off, an app
allowlisted...). Blocked edits are changes to config.toml that would have loosened it and were put back.
The records live on this PC (logs folder); someone with access to it could delete them, but deleting them
shows up as missing history.</p>
</main></body></html>
"""


def write(now: float | None = None) -> Path:
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(build(now), encoding="utf-8")
    return OUT


if __name__ == "__main__":
    import os
    path = write()
    print(f"wrote {path}")
    os.startfile(path)
