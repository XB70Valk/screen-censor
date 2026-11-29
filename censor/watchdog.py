"""Watchdog: brings screen-censor back if it's closed without Quit (Task Manager, a crash).

Runs as its own windowless process (pythonw -m censor.watchdog), started by the app. Every
2 seconds it checks that the app is running (its single-instance lock exists). If the app is
gone for two checks in a row:
  * it exited cleanly (tray Quit, Ctrl+C, Restart, Windows shutting down - logs\\presence.json
    says so): the watchdog exits too, nothing is restarted;
  * otherwise (ended in Task Manager, crashed): it starts a fresh copy.
The app in turn restarts the watchdog if the watchdog is closed, so ending one of the two
brings it straight back. More than 5 restarts within 2 minutes (something is broken, e.g. a
settings typo) and it waits a minute between tries. Log: logs\\watchdog.log.
`[watchdog] enabled = false` (or the tray's "Bring back if closed") turns it off.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from ctypes import wintypes

from . import background, config, tamper

APP_MUTEX = "Local\\screen-censor-single-instance"
WATCHDOG_MUTEX = "Local\\screen-censor-watchdog"
LOG = background.LOG_DIR / "watchdog.log"
CHECK_S = 2.0

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenMutexW.restype = wintypes.HANDLE
_k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateMutexW.restype = wintypes.HANDLE
_SYNCHRONIZE = 0x00100000


def _exists(name: str) -> bool:
    h = _k32.OpenMutexW(_SYNCHRONIZE, False, name)
    if h:
        _k32.CloseHandle(h)
        return True
    return False


def app_running() -> bool:
    return _exists(APP_MUTEX)


def running() -> bool:
    """Is a watchdog running?"""
    return _exists(WATCHDOG_MUTEX)


def start() -> None:
    """Start the watchdog in the background (the app calls this; harmless if one is running)."""
    subprocess.Popen([str(background.PYTHONW), "-m", "censor.watchdog"], cwd=str(config.ROOT),
                     creationflags=background.CREATE_NO_WINDOW, close_fds=True)


def _clean_exit() -> str:
    """How the app last exited, if cleanly ("quit" / "os_shutdown"), else ""."""
    try:
        return json.loads((config.ROOT / "logs" / "presence.json").read_text()).get("exit", "")
    except Exception:
        return ""


def _enabled() -> bool:
    try:
        return bool(config.load()["watchdog"]["enabled"])
    except BaseException:  # a settings typo mustn't stop the watchdog from doing its job
        return True


def _log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line)
    try:
        LOG.parent.mkdir(exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    mutex = _k32.CreateMutexW(None, False, WATCHDOG_MUTEX)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: one is enough
        return 0
    _log("watchdog started")
    missing = 0
    restarts: list[float] = []
    next_settings_check = 0.0
    try:
        while True:
            time.sleep(CHECK_S)
            now = time.monotonic()
            if now >= next_settings_check:
                next_settings_check = now + 10
                if not _enabled():
                    _log("turned off in the settings; watchdog exits")
                    return 0
            if app_running():
                missing = 0
                continue
            missing += 1
            if missing < 2:
                continue  # a Restart hands over between copies: give it a moment
            how = _clean_exit()
            if how:
                _log(f"screen-censor exited cleanly ({how}); watchdog exits")
                return 0
            restarts = [t for t in restarts if now - t < 120]
            if len(restarts) >= 5:
                _log("screen-censor keeps stopping (5 restarts in 2 minutes); next try in 60 s")
                time.sleep(60)
                restarts.clear()
            _log("screen-censor was closed without Quit (ended or crashed): starting it again")
            tamper.log("watchdog: screen-censor was closed without Quit (ended or crashed): started it again")
            background.start_new_copy([])
            restarts.append(time.monotonic())
            missing = -5  # give the new copy ~10 s to start before checking again
    finally:
        if mutex:
            _k32.CloseHandle(mutex)


if __name__ == "__main__":
    sys.exit(main())
