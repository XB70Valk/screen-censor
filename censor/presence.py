"""Heartbeat + downtime record.

A controlling program can read this through GET /status to tell whether the censor was
turned off while the controller wasn't watching. Every beat writes logs/presence.json with the
current time; on start-up, a gap since the last recorded beat is written to logs/downtime.json as
a downtime window, with a "kind" saying how the previous run ended:
  "pc_off"     - it exited cleanly because Windows was shutting down / logging off
  "quit"       - it exited cleanly some other way (tray Quit, Ctrl+C)
  "censor_off" - no clean exit at all, and Windows didn't restart in between: killed (e.g. Task
                 Manager) or crashed
  When Windows did restart in between (the PC was shut down / lost power without the censor marking
  it), the gap is split: "pc_off" up to Windows starting, then "not_started" for however long the
  censor took to start after that (if longer than NOT_STARTED_AFTER_S).
This module only writes two small JSON files - it never censors, pauses, changes any setting,
or sends anything anywhere.
"""
from __future__ import annotations

import json
import os
import time

from . import config

PRESENCE_FILE = config.ROOT / "logs" / "presence.json"
DOWNTIME_FILE = config.ROOT / "logs" / "downtime.json"
GRACE_SECONDS = 45   # ignore gaps shorter than this (a quick restart isn't "downtime")
KEEP = 50            # remember the last N downtime windows
NOT_STARTED_AFTER_S = 180  # signing in and the Startup folder take this long at most


def _boot_time() -> float:
    try:
        import psutil
        return float(psutil.boot_time())
    except Exception:
        return 0.0


class Presence:
    """Writes a heartbeat file and remembers windows where the censor wasn't running."""

    def __init__(self, startup_check=None) -> None:
        self.started_at = time.time()
        self.downtime = self._load_downtime()
        self.exit_kind = ""
        self.startup_check = startup_check  # callable -> bool: does it start with Windows?

        prev = self._load_presence()
        if prev:
            last = float(prev.get("last_seen", self.started_at))
            gap = self.started_at - last
            if gap > GRACE_SECONDS:
                kind = {"os_shutdown": "pc_off", "quit": "quit"}.get(prev.get("exit", ""), "censor_off")
                boot = _boot_time()
                if kind == "censor_off" and last < boot < self.started_at:
                    # Windows started again in between: the PC was shut down / lost power without
                    # the censor getting to mark it - not a kill. Then, if it took a while to come
                    # back after Windows started, it wasn't started ("not_started").
                    self.downtime.append({"from": last, "to": boot, "seconds": int(boot - last), "kind": "pc_off"})
                    if self.started_at - boot > NOT_STARTED_AFTER_S:
                        self.downtime.append({"from": boot, "to": self.started_at,
                                              "seconds": int(self.started_at - boot), "kind": "not_started"})
                else:
                    self.downtime.append({"from": last, "to": self.started_at, "seconds": int(gap), "kind": kind})
                self.downtime = self.downtime[-KEEP:]
                self._save_downtime()

        self.beat()

    # --- reading the previous run's files
    @staticmethod
    def _load_presence() -> dict | None:
        try:
            return json.loads(PRESENCE_FILE.read_text())
        except Exception:
            return None

    @staticmethod
    def _load_downtime() -> list:
        try:
            data = json.loads(DOWNTIME_FILE.read_text())
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_downtime(self) -> None:
        try:
            DOWNTIME_FILE.parent.mkdir(exist_ok=True)
            config.write_file(DOWNTIME_FILE, json.dumps(self.downtime, indent=1))
        except Exception:
            pass

    # --- while running
    def beat(self) -> None:
        """Called on a timer: record that the censor is alive right now. Once a clean exit has been
        marked, later beats keep that mark (a beat can still fire while Windows is shutting down)."""
        self._write({"exit": self.exit_kind} if self.exit_kind else {})

    def mark_exit(self, kind: str) -> None:
        """Called when the app exits cleanly: "os_shutdown" (Windows ending the session) or "quit".
        A shutdown mark is never downgraded to a plain quit (both fire when Windows shuts down)."""
        if self.exit_kind == "os_shutdown":
            return
        self.exit_kind = kind
        self._write({"exit": kind})

    def _write(self, extra: dict) -> None:
        try:
            PRESENCE_FILE.parent.mkdir(exist_ok=True)
            data = {"pid": os.getpid(), "started_at": self.started_at, "last_seen": time.time()}
            data.update(extra)
            config.write_file(PRESENCE_FILE, json.dumps(data))
        except Exception:
            pass

    def info(self) -> dict:
        """What GET /status reports: when this run started and recent downtime windows."""
        starts = None
        if self.startup_check is not None:
            try:
                starts = bool(self.startup_check())
            except Exception:
                starts = None
        return {"started_at": self.started_at, "last_seen": time.time(),
                "downtime": list(self.downtime), "starts_with_windows": starts}
