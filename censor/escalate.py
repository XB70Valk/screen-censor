"""Escalation: while a porn website or an NSFW video is open, raise strictness to the maximum
([escalate] enabled), switch strict mode on ([escalate] strict_mode), or both, and log what happened
(logs\\escalation.log, and the main log).

What counts (checked every check_seconds in a background thread):
  * Websites: a browser window ([gpu_guard] browsers), open or minimized, whose title names a site
    or keyword from [gpu_guard] sites / keywords, or contains a domain from
    blocklists\\porn_domains.txt (~77,000 porn domains). Browsers only show the active tab's
    title, so a porn tab in the background isn't seen until it's the one showing.
  * Videos: a media player ([gpu_guard] players) whose window title, command line or open video
    files name one - e.g. Media Player playing "D:\\clips\\porn_clip.mp4". The new Windows Media
    Player's title is only "Media Player", so its open file is what gives it away.

  * On-screen text ([escalate] check_text, its own switch): every text_seconds, OCR reads the
    monitors whose picture changed (on the graphics card when use_gpu) and checks each line
    against the same lists and domains. At least text_min_matches matching lines (2) are needed,
    so one stray word in a headline doesn't count. Text in text_ignore_apps (editors,
    terminals - where this program's own lists and settings are) is blanked out first.

A browser or player showing another title is noticed within QUICK_S, and checked then.

Strictness goes back hold_minutes after the last one closed - exactly as it was, except for
anything changed in between: changing strictness (tray or API) while it's raised changes what it
goes back to (it stays raised), and a setting changed by hand is kept.
"""
from __future__ import annotations

import copy
import os
import re
import threading
import time

import psutil
from PySide6.QtCore import QObject, Signal

from . import config
from .guard import site_rules
from .windows import AppLookup, exempt_check, list_windows, normalize

LOG_FILE = config.ROOT / "logs" / "escalation.log"
DOMAINS_FILE = config.ROOT / "blocklists" / "porn_domains.txt"
VIDEO_EXT = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv", ".m4v", ".mpg", ".mpeg",
             ".ts", ".m2ts", ".mts", ".3gp", ".ogv", ".vob", ".rmvb", ".asf", ".divx", ".gif"}
_DOMAIN = re.compile(r"(?<![a-z0-9-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?![a-z0-9-])")
# everything a strictness level sets, and the level itself
_LEVEL_KEYS = sorted({("nsfw", "strictness")} | {k for lv in config.STRICTNESS.values() for k in lv})

QUICK_S = 0.2  # how often to look whether a browser's or player's title changed

_domains: set | None = None


def _porn_domains() -> set:
    global _domains
    if _domains is None:
        try:
            text = DOMAINS_FILE.read_text(encoding="utf-8", errors="ignore")
            _domains = {ln.strip().lower() for ln in text.splitlines()
                        if ln.strip() and not ln.startswith("#")}
        except OSError:
            _domains = set()
    return _domains


class Matcher:
    """Is this title / file path NSFW? Returns what matched, or None."""

    def __init__(self):
        self._key, self._rules = None, None

    def match(self, text: str, sites: list, keywords: list) -> str | None:
        key = (tuple(sites), tuple(keywords))
        if key != self._key:
            self._key, self._rules = key, site_rules(*key)
        if self._rules is not None:
            m = self._rules.search(text)
            if m:
                return m.group(0)
        domains = _porn_domains()
        for tok in _DOMAIN.findall(text.lower()):
            parts = tok.split(".")
            for i in range(len(parts) - 1):  # www.example.com -> example.com too
                d = ".".join(parts[i:])
                if d in domains:
                    return d
        return None


def titles(s: dict) -> set:
    """What the browsers and media players have in their titles now (takes 0.4 ms)."""
    apps = {normalize(a) for a in (*s["browsers"], *s["players"])}
    return {(w["app"], w["title"]) for w in list_windows(minimized=True) if normalize(w["app"]) in apps}


def scan(s: dict, matcher: Matcher, check_files: bool = True, allow: dict | None = None) -> list[dict]:
    """Every NSFW website / video open now. s: the [gpu_guard] settings (the lists). allow: the
    [allowlist] - its apps and sites never count."""
    is_exempt = exempt_check(allow or {})
    sites, keywords = s["sites"], s["keywords"]
    browsers = {normalize(b) for b in s["browsers"]}
    players = {normalize(p) for p in s["players"]}
    hits = []
    for w in list_windows(minimized=True):
        app = normalize(w["app"])
        if is_exempt(w["app"], w["title"]):
            continue
        if app in browsers or app in players:
            m = matcher.match(w["title"], sites, keywords)
            if m:
                hits.append({"kind": "website" if app in browsers else "video", "app": w["app"],
                             "what": w["title"], "match": m, "found_in": "window title"})
    if check_files:
        for p in psutil.process_iter(["name"]):
            if normalize(p.info["name"] or "") not in players or is_exempt(p.info["name"] or ""):
                continue
            paths = {}
            try:
                for a in p.cmdline()[1:]:
                    if os.path.splitext(a)[1].lower() in VIDEO_EXT:
                        paths[a] = "command line"
            except (psutil.Error, OSError):
                pass
            try:
                for f in p.open_files():
                    if os.path.splitext(f.path)[1].lower() in VIDEO_EXT:
                        paths.setdefault(f.path, "open file")
            except (psutil.Error, OSError):
                pass
            for path, where in paths.items():
                m = matcher.match(path, sites, keywords)
                if m:
                    hits.append({"kind": "video", "app": p.info["name"], "what": path,
                                 "match": m, "found_in": where})
    return hits


# Apps whose text never counts: editors, terminals and the like, where this program's own word
# lists, settings and code are shown ([escalate] text_ignore_apps replaces this list).
TEXT_IGNORE_APPS = ["code.exe", "cursor.exe", "notepad.exe", "notepad++.exe", "sublime_text.exe",
                    "devenv.exe", "pycharm64.exe", "idea64.exe", "windowsterminal.exe", "cmd.exe",
                    "powershell.exe", "pwsh.exe", "conhost.exe", "openconsole.exe", "claude.exe",
                    "python.exe", "pythonw.exe"]


class TextWatch:
    """Reads the screen's text (RapidOCR) for check_text; scan() -> hits like scan()'s."""
    STEP = 24

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._engine = None
        self.device = None
        self._seen: dict = {}  # monitor index -> (thumbnail, its matching lines)

    def _ocr(self):
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            gpu = bool(self.cfg["nsfw"].get("use_gpu", True))
            try:
                self._engine = RapidOCR(use_cls=False, intra_op_num_threads=2,
                                        det_use_dml=gpu, rec_use_dml=gpu)
                self.device = "GPU" if gpu else "CPU"
                if gpu:
                    # DirectML must not run at the same time as the detector / outline model on
                    # the card (it crashed the app: access violation), so every OCR call waits
                    # its turn in their queue, behind detection (background priority). RapidOCR
                    # uses the first card (adapter 0).
                    from .detector import _gpu_lock
                    lock = _gpu_lock(0)
                    for part in (self._engine.text_det.infer, self._engine.text_rec.session):
                        sess = part.session

                        def run(*a, _run=sess.run, **k):
                            lock.acquire(False)
                            try:
                                return _run(*a, **k)
                            finally:
                                lock.release()
                        sess.run = run
            except Exception:
                self._engine = RapidOCR(use_cls=False, intra_op_num_threads=2)
                self.device = "CPU"
        return self._engine

    def scan(self, matcher: Matcher) -> list[dict]:
        import numpy as np
        from .capture import Grabber, pick_monitors
        e, s = self.cfg["escalate"], self.cfg["gpu_guard"]
        ignore = {normalize(a) for a in e.get("text_ignore_apps") or TEXT_IGNORE_APPS}
        allow = self.cfg.get("allowlist", {})
        is_exempt = exempt_check(allow)
        wins = list_windows()  # front to back
        lookup = AppLookup([])
        allowed = AppLookup(allow.get("apps") or [], allow.get("sites") or [])
        lines = []  # (app, text, match)
        for index, mon in pick_monitors("all"):
            g = Grabber(mon)
            try:
                frame = g.grab()
            finally:
                g.close()
            thumb = frame[self.STEP // 2::self.STEP, self.STEP // 2::self.STEP].astype(np.int16)
            seen = self._seen.get(index)
            # (also read again when the ignore list or the lists it matches against changed)
            key = (frozenset(ignore), tuple(s["sites"]), tuple(s["keywords"]),
                   tuple(allow.get("apps") or []), tuple(allow.get("sites") or []))
            if (seen is not None and seen[2] == key and seen[0].shape == thumb.shape
                    and np.abs(seen[0] - thumb).mean() < 1.0):
                lines += seen[1]  # nothing changed there since it was last read
                continue
            # blank out ignored apps' windows (painted back to front: a window on top wins)
            hide = np.zeros(frame.shape[:2], bool)
            for w in reversed(wins):
                x, y, ww, hh = w["rect"]
                x0, y0 = max(0, x - mon["left"]), max(0, y - mon["top"])
                x1, y1 = min(mon["width"], x - mon["left"] + ww), min(mon["height"], y - mon["top"] + hh)
                if x1 > x0 and y1 > y0:
                    hide[y0:y1, x0:x1] = normalize(w["app"]) in ignore or is_exempt(w["app"], w["title"])
            if hide.all():
                found = []
            else:
                if hide.any():
                    frame = frame.copy()
                    frame[hide] = 128
                result, _ = self._ocr()(frame)
                found = []
                for box, text, score in result or []:
                    if score < 0.6:
                        continue
                    m = matcher.match(text, s["sites"], s["keywords"])
                    if m:
                        cx = mon["left"] + int(sum(p[0] for p in box) / 4)
                        cy = mon["top"] + int(sum(p[1] for p in box) / 4)
                        app = lookup.app_at(cx, cy) or "?"
                        if normalize(app) not in ignore and not allowed.allowed_at(cx, cy):
                            found.append((app, text.strip(), m))
            self._seen[index] = (thumb, found, key)
            lines += found
        if len(lines) < max(1, int(e.get("text_min_matches", 2))):
            return []
        hits = {}
        for app, text, m in lines:
            h = hits.setdefault(app, {"kind": "text", "app": app, "what": "on-screen text", "match": m,
                                      "found_in": "on-screen text", "example": text[:80], "words": set()})
            h["words"].add(m.lower())
        for h in hits.values():
            h["match"] = ", ".join(sorted(h.pop("words")))
        return list(hits.values())


def log(msg: str) -> None:
    """To the main log and logs\\escalation.log (kept under ~1 MB: the older half moves to .1)."""
    print(f"[escalate] {msg}")
    try:
        LOG_FILE.parent.mkdir(exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}\n")
    except OSError as e:
        print(f"[escalate] couldn't write {LOG_FILE.name}: {e}")


class Escalation(QObject):
    """Watches in its own thread; raises / restores strictness on the UI thread."""
    _found = Signal(object)  # list of hits, or None when switched off
    changed = Signal()       # strictness was raised or put back (refresh the tray)

    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.active = False
        self.raised = False       # active, and strictness is raised (not just strict mode)
        self.since = self.last_seen = 0.0
        self.current: dict = {}   # (kind, app, what) -> hit, open now
        self.snapshot: dict = {}  # level settings before raising (what they go back to)
        self.applied: dict = {}   # level settings as raised
        self._matcher = Matcher()
        self._text = TextWatch(cfg)
        self._text_hits: list = []
        self._stop = threading.Event()
        self._found.connect(self._on_found)

    def start(self) -> None:
        threading.Thread(target=self._run, name="escalate", daemon=True).start()
        threading.Thread(target=self._run_text, name="escalate-text", daemon=True).start()

    def _run_text(self) -> None:
        """On-screen text, in its own thread (an OCR pass can take a second or two)."""
        while not self._stop.is_set():
            e = self.cfg["escalate"]
            if e.get("check_text"):
                try:
                    self._text_hits = self._text.scan(Matcher())
                except Exception as ex:  # never let the watcher die
                    print(f"[escalate] text check failed: {str(ex)[:160]}")
                    self._text_hits = []
            else:
                self._text_hits = []
            self._stop.wait(max(1.0, float(e.get("text_seconds", 5))))

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            e = self.cfg["escalate"]
            hits = seen = None
            if e["enabled"] or e.get("strict_mode"):
                try:
                    seen = titles(self.cfg["gpu_guard"])
                    hits = scan(self.cfg["gpu_guard"], self._matcher, bool(e.get("check_files", True)),
                                self.cfg.get("allowlist"))
                except Exception as ex:  # never let the watcher die
                    print(f"[escalate] check failed: {str(ex)[:160]}")
                    hits = []
            if e.get("check_text"):
                hits = (hits or []) + list(self._text_hits)
            self._found.emit(hits)
            until = time.monotonic() + max(0.5, float(e.get("check_seconds", 2)))
            while time.monotonic() < until and not self._stop.wait(QUICK_S):
                try:
                    if seen is not None and titles(self.cfg["gpu_guard"]) != seen:
                        break
                except Exception:
                    break

    # --- on the UI thread ---------------------------------------------------------------------
    def _take(self) -> dict:
        return {k: copy.deepcopy(self.cfg[k[0]].get(k[1])) for k in _LEVEL_KEYS}

    def _raise(self) -> None:
        config.set_strictness(self.cfg, self.cfg["escalate"]["level"])
        self.applied = self._take()

    def _on_found(self, hits) -> None:
        now = time.time()
        if hits is None:  # switched off
            if self.active:
                self._end("escalation switched off")
            self.current = {}
            return
        e = self.cfg["escalate"]
        found = {(h["kind"], h["app"], h["what"]): h for h in hits}
        for key, h in found.items():
            if key not in self.current:
                if h["kind"] == "text":
                    log(f"NSFW text on screen in {h['app']}: {h['match']} (e.g. \"{h.get('example', '')}\")")
                else:
                    log(f"NSFW {h['kind']} open: {h['app']} - \"{h['what']}\" "
                        f"(matched {h['match']!r} in its {h['found_in']})")
        for key, h in self.current.items():
            if key not in found:
                log(f"gone: NSFW text in {h['app']}" if h["kind"] == "text" else
                    f"closed: {h['app']} - \"{h['what']}\"")
        if self.current and not found and self.active:
            back = f"strictness goes back to {self.snapshot[('nsfw', 'strictness')]}" if self.raised else "strict mode ends"
            log(f"nothing NSFW open any more; {back} in {e['hold_minutes']} min if it stays that way")
        self.current = found
        # (which of the two switches a hit counts for)
        raising = any(e.get("check_text") if h["kind"] == "text" else e["enabled"] for h in hits)
        if self.active and (raising and not self.raised
                            or self.raised and not (e["enabled"] or e.get("check_text"))):
            self._end("escalation switched off" if self.raised else "strictness is raised too now")
        if found:
            self.last_seen = now
            if not self.active:
                self._start(raising)
                return
        if not self.active:
            return
        self._keep_raised()
        if not found and now - self.last_seen >= float(e["hold_minutes"]) * 60:
            self._end(f"nothing NSFW open for {e['hold_minutes']} min")

    def _start(self, raising: bool) -> None:
        self.raised = raising
        if self.raised:
            level = self.cfg["escalate"]["level"]
            self.snapshot = self._take()
            before = self.snapshot[("nsfw", "strictness")]
            self._raise()
            log(f"strictness {before} -> {level}" if before != level else
                f"strictness already {level}; kept there while it's open")
        self.active, self.since = True, time.time()
        self.cfg["_escalated"] = True  # (config.strict_on)
        if self.cfg["escalate"].get("strict_mode"):
            log("strict mode is on while it's open")
        self.changed.emit()

    def _keep_raised(self) -> None:
        if not self.raised:
            return
        level = self.cfg["escalate"]["level"]
        now_level = self.cfg["nsfw"]["strictness"]
        if now_level == level:
            return
        if now_level == self.applied.get(("nsfw", "strictness")):
            self._raise()  # the escalation level itself was changed
            log(f"escalation level changed: strictness now {level}")
        else:  # someone picked another level (tray / API): that's what it goes back to
            self.snapshot = self._take()
            self._raise()
            log(f"strictness set to {now_level} while raised: kept at {level} for now, "
                f"goes back to {now_level} afterwards")
        self.changed.emit()

    def _end(self, reason: str) -> None:
        for k, v in self.snapshot.items():
            if self.cfg[k[0]].get(k[1]) == self.applied.get(k):  # untouched since: put back
                self.cfg[k[0]][k[1]] = copy.deepcopy(v)
        self.snapshot = {}
        self.active = self.cfg["_escalated"] = False
        secs = time.time() - self.since
        took = f"{secs:.0f} s" if secs < 90 else f"{secs / 60:.0f} min"
        log(f"{reason}: " + (f"strictness back to {self.cfg['nsfw']['strictness']} (raised for {took})" if self.raised
                             else f"back to normal after {took}"))
        self.changed.emit()

    def status(self) -> dict:
        e = self.cfg["escalate"]
        back_in = None
        if self.active and not self.current:
            back_in = max(0, int(self.last_seen + float(e["hold_minutes"]) * 60 - time.time()))
        return {"enabled": bool(e["enabled"]), "check_text": bool(e.get("check_text")),
                "text_ocr_on": self._text.device, "active": self.active, "level": e["level"],
                "strict_mode": self.active and bool(e.get("strict_mode")),
                "since": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.since)) if self.active else None,
                "goes_back_to": self.snapshot.get(("nsfw", "strictness")) if self.active else None,
                "goes_back_in_seconds": back_in,
                "open": [dict(h) for h in self.current.values()]}
