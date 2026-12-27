"""Mute an app's sound while something in its window is censored.

While a censored area sits on a window (a browser tab, a video player), every audio session of
that app is muted; one second after its last censored area goes, the sessions are unmuted. Only
sessions this muted are unmuted again, so anything you muted yourself stays muted.

Apps are matched by process name, not process id: browsers play sound from a separate helper
process, so muting the window's own process would do nothing. The catch: all of that browser's
tabs go quiet, not just the censored one.

Windows remembers a mute after the app is closed, and mutes it again the next time. So an app that
was closed while muted is unmuted as soon as it's back.

What's muted is written to logs\\muted.json, so if screen-censor is ended while something is
muted, the next start unmutes it. Uses Windows Core Audio through pycaw.
"""
from __future__ import annotations

import json
import os
import time

from . import config
from .windows import AppLookup, normalize

STATE_FILE = config.ROOT / "logs" / "muted.json"
RELEASE_S = 1.0  # keep muted this long after the last censored area on the app went away
OWED_S = 2.0     # how often to look whether an app that was closed while muted is back


def _sessions(app: str):
    """Audio sessions belonging to app (by process name), never our own."""
    from pycaw.pycaw import AudioUtilities
    want = normalize(app)
    out = []
    for s in AudioUtilities.GetAllSessions():
        p = s.Process
        if p is not None and p.pid != os.getpid():
            try:
                if normalize(p.name()) == want:
                    out.append(s)
            except Exception:  # the process ended meanwhile
                pass
    return out


class Muter:
    def __init__(self):
        self.lookup = AppLookup([])
        self.muted: dict[str, set[int]] = {}  # app -> pids of the sessions we muted
        self.owed: set[str] = set()  # apps Windows will start muted, because of us
        self._next_owed = 0.0
        self.last_seen: dict[str, float] = {}
        self.available = True
        try:
            import pycaw.pycaw  # noqa: F401
        except Exception as e:
            print(f"[audio] muting unavailable ({e})")
            self.available = False
            return
        self._recover()

    allowlist: dict = {}  # [allowlist]: never muted (set by the app)

    def apps_under(self, rects_by_monitor: list) -> set[str]:
        """Apps whose window is under the centre of a censored area.
        rects_by_monitor: [(monitor dict, [(x, y, w, h), ...]), ...] in monitor pixels."""
        apps = set()
        for mon, rects in rects_by_monitor:
            for x, y, w, h in rects:
                app = self.lookup.app_at(mon["left"] + x + w // 2, mon["top"] + y + h // 2)
                if (app and normalize(app) not in ("explorer", "pythonw", "python")
                        and normalize(app) not in {normalize(a) for a in self.allowlist.get("apps") or []}):
                    apps.add(app)
        return apps

    def update(self, apps: set[str], enabled: bool = True) -> None:
        """Call a few times a second with the apps that show censored content right now."""
        if not self.available:
            return
        now = time.monotonic()
        if enabled:
            for app in apps:
                self.last_seen[app] = now
                self._mute(app)  # also catches sound that starts after muting began
        for app in list(self.muted):
            if not enabled or now - self.last_seen.get(app, 0) > RELEASE_S:
                self._unmute(app)
        if self.owed and now >= self._next_owed:
            self._next_owed = now + OWED_S
            for app in self.owed - self.muted.keys():
                self._unmute(app)

    def release_all(self) -> None:
        for app in list(self.muted):
            self._unmute(app)

    # --- internals
    def _mute(self, app: str) -> None:
        mine = self.muted.setdefault(app, set())
        changed = False
        try:
            for s in _sessions(app):
                vol = s.SimpleAudioVolume
                if s.ProcessId not in mine and not vol.GetMute():
                    vol.SetMute(1, None)
                    mine.add(s.ProcessId)
                    changed = True
        except Exception as e:
            print(f"[audio] couldn't mute {app}: {e}")
        if changed:
            print(f"[audio] muted {app} (censored content on screen)")
            self._save()

    def _unmute(self, app: str) -> None:
        mine = self.muted.pop(app, set())
        before = app in self.owed
        self.owed.discard(app)
        try:
            found = _sessions(app)
            # one of the sessions we muted is gone: Windows gives its mute to the app's next one
            closed = before or not mine <= {s.ProcessId for s in found}
            for s in found:
                if s.ProcessId in mine or closed:
                    s.SimpleAudioVolume.SetMute(0, None)
            if closed and not found:
                self.owed.add(app)
        except Exception as e:
            print(f"[audio] couldn't unmute {app}: {e}")
            self.owed.add(app)
        if (mine or before) and app not in self.owed:
            print(f"[audio] unmuted {app}")
        if mine or before != (app in self.owed):
            self._save()

    def _save(self) -> None:
        try:
            STATE_FILE.parent.mkdir(exist_ok=True)
            config.write_file(STATE_FILE, json.dumps({a: sorted(self.muted.get(a, ()))
                                                      for a in self.muted.keys() | self.owed
                                                      if self.muted.get(a) or a in self.owed}))
        except OSError:
            pass

    def _recover(self) -> None:
        """Unmute whatever a previous run left muted (it was ended while censoring)."""
        try:
            left = json.loads(STATE_FILE.read_text())
        except Exception:
            return
        for app, pids in left.items():
            self.muted[app] = set(pids)
            if not pids:
                self.owed.add(app)
            self._unmute(app)
