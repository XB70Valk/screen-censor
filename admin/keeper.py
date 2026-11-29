"""screen-censor keeper: started by the scheduled task "screen-censor keeper" (admin\\install_keeper.ps1)
at sign-in and every minute, as your normal account. It runs from a copy in
C:\\Program Files\\screen-censor (only admins can change it), and the task itself can only be changed
or deleted by an admin - so ending screen-censor in Task Manager (the app and its watchdog) or
deleting its Startup shortcut doesn't keep it off.

Each run (a moment, then it exits):
  * screen-censor running -> nothing to do.
  * its watchdog running -> give it a few seconds to bring it back first.
  * screen-censor was quit (tray Quit) or Windows shut down, since this sign-in -> respected until
    the next sign-in.
  * otherwise (ended without Quit, or it hasn't run since signing in) -> start it, and say so in
    logs\\tamper.log.
    pythonw keeper.py [--dry-run]    (--dry-run: only print what it would do)
"""
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
APP_MUTEX = os.environ.get("SC_KEEPER_APP_MUTEX", "Local\\screen-censor-single-instance")
WATCHDOG_MUTEX = os.environ.get("SC_KEEPER_WATCHDOG_MUTEX", "Local\\screen-censor-watchdog")

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenMutexW.restype = wintypes.HANDLE
_k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]


def exists(name: str) -> bool:
    h = _k32.OpenMutexW(0x00100000, False, name)
    if h:
        _k32.CloseHandle(h)
        return True
    return False


def settings() -> dict:
    # utf-8-sig: Windows PowerShell writes keeper.json with a byte-order mark
    with open(os.environ.get("SC_KEEPER_JSON", os.path.join(HERE, "keeper.json")), encoding="utf-8-sig") as f:
        return json.load(f)


def log(project: str, msg: str) -> None:
    try:
        path = os.path.join(project, "logs", "tamper.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  keeper: {msg}\n")
    except OSError:
        pass


def signed_in_at() -> float:
    """When this Windows session started (its explorer.exe), or 0 if unknown."""
    try:
        import psutil
        me = psutil.Process().username()
        times = [p.info["create_time"] for p in psutil.process_iter(["name", "create_time", "username"])
                 if (p.info["name"] or "").lower() == "explorer.exe" and p.info["username"] == me]
        return min(times) if times else 0.0
    except Exception:
        return 0.0


def decide(project: str) -> str:
    """"running", "watchdog", "quit" (respected) or "start: <why>"."""
    if exists(APP_MUTEX):
        return "running"
    try:
        with open(os.path.join(project, "logs", "presence.json"), encoding="utf-8") as f:
            pres = json.load(f)
    except (OSError, ValueError):
        pres = {}
    last_seen = float(pres.get("last_seen", 0))
    since_login = signed_in_at()
    if since_login and last_seen < since_login:
        return "start: it hasn't run since signing in"
    if pres.get("exit") in ("quit", "os_shutdown"):
        return "quit"
    return "start: it was ended without Quit"


def main() -> int:
    cfg = settings()
    project, pythonw = cfg["project"], cfg["pythonw"]
    dry = "--dry-run" in sys.argv
    what = decide(project)
    if what == "start: it was ended without Quit" and exists(WATCHDOG_MUTEX) and not dry:
        time.sleep(8)  # the watchdog is on it (it restarts within ~4 s)
        what = decide(project)
    if dry:
        print(what)
        return 0
    if not what.startswith("start"):
        return 0
    subprocess.Popen([pythonw, "-m", "censor"], cwd=project, close_fds=True,
                     creationflags=0x08000000 | 0x00000008)  # no window, detached
    log(project, f"screen-censor wasn't running ({what[7:]}): started it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
