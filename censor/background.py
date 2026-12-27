"""Running in the background: log file instead of a console, one copy at a time, shortcuts.

    .venv\\Scripts\\python -m censor.background --desktop-shortcut   (make a desktop shortcut)
"""
from __future__ import annotations

import ctypes
import io
import os
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "censor.log"
LOG_MAX_BYTES = 2_000_000  # then censor.log -> censor.old.log
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
ICON = ROOT / "logs" / "censor.ico"  # written by the app on first run
STARTUP_LINK = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu"
                / "Programs" / "Startup" / "screen-censor.lnk")
CREATE_NO_WINDOW = 0x08000000


# --- log file ---------------------------------------------------------------------------------

class _LogFile(io.TextIOBase):
    """A text stream that timestamps each line, flushes immediately and rotates at 2 MB. Any thread may
    write to it, and a log that can't be written (disk full, say) never stops who's writing."""

    def __init__(self, path: Path):
        self.path = path
        self._partial: dict[int, str] = {}  # thread -> its line so far
        self._lock = threading.Lock()
        self._open()

    def _open(self):
        self.path.parent.mkdir(exist_ok=True)
        self._full = LOG_MAX_BYTES
        if self.path.exists() and (size := self.path.stat().st_size) > LOG_MAX_BYTES:
            try:
                os.replace(self.path, self.path.with_name(self.path.stem + ".old.log"))
            except OSError:  # another program has it open: go on in this one, and try again later
                self._full = size + LOG_MAX_BYTES // 10
        self._f = open(self.path, "a", encoding="utf-8", errors="replace")

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        me = threading.get_ident()
        with self._lock:
            *lines, rest = (self._partial.pop(me, "") + s).split("\n")
            if rest:
                self._partial[me] = rest
            if lines:
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                try:
                    if self._f.closed:
                        self._open()
                    self._f.write("".join(f"{now} {line}\n" for line in lines))
                    self._f.flush()
                    if self._f.tell() > self._full:
                        self._f.close()
                        self._open()
                except OSError:
                    pass
        return len(s)


def log_to_file() -> None:
    """Send print() output and errors to logs/censor.log (there's no console to show them)."""
    stream = _LogFile(LOG_FILE)
    sys.stdout = stream
    sys.stderr = stream
    print("=" * 60)
    print(f"screen-censor started (pid {os.getpid()})")


# --- one copy at a time -----------------------------------------------------------------------

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateEventW.restype = _kernel32.OpenEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_ERROR_ALREADY_EXISTS = 183
_mutex = None


def claim_single_instance() -> bool:
    """False if another copy of screen-censor is already running."""
    global _mutex
    _mutex = _kernel32.CreateMutexW(None, False, "Local\\screen-censor-single-instance")
    return ctypes.get_last_error() != _ERROR_ALREADY_EXISTS


def release_single_instance() -> None:
    global _mutex
    if _mutex:
        _kernel32.CloseHandle(_mutex)
        _mutex = None


_PANEL = "Local\\screen-censor-open-panel"  # an event: set it and the running copy opens its control panel


def panel_requests():
    """The running copy's: a function that says whether another copy has asked for the control panel since the last call."""
    handle = _kernel32.CreateEventW(None, False, False, _PANEL)
    return lambda: bool(handle) and _kernel32.WaitForSingleObject(handle, 0) == 0


def ask_for_panel() -> bool:
    """From another copy: have the running one open its control panel. False if it can't."""
    handle = _kernel32.OpenEventW(2, False, _PANEL)  # EVENT_MODIFY_STATE
    if not handle:
        return False
    ctypes.windll.user32.AllowSetForegroundWindow(-1)  # it may come to the front
    done = bool(_kernel32.SetEvent(handle))
    _kernel32.CloseHandle(handle)
    return done


def start_new_copy(extra_args: list[str]) -> None:
    """Start a fresh windowless copy (used by Restart)."""
    subprocess.Popen([str(PYTHONW), "-m", "censor", *extra_args], cwd=str(ROOT),
                     creationflags=CREATE_NO_WINDOW, close_fds=True)


# --- shortcuts --------------------------------------------------------------------------------

def make_shortcut(link: Path) -> None:
    """A .lnk that starts screen-censor with no console window."""
    link.parent.mkdir(parents=True, exist_ok=True)

    def text(path) -> str:  # PowerShell takes all of these for the end of a '...' text
        return re.sub("(['\u2018\u2019\u201a\u201b])", r"\1\1", str(path))
    ps = (
        "$s = New-Object -ComObject WScript.Shell; "
        f"$l = $s.CreateShortcut('{text(link)}'); "
        f"$l.TargetPath = '{text(PYTHONW)}'; "
        "$l.Arguments = '-m censor'; "
        f"$l.WorkingDirectory = '{text(ROOT)}'; "
        "$l.Description = 'screen-censor (runs in the background; tray icon to control it)'; "
        + (f"$l.IconLocation = '{text(ICON)}'; " if ICON.exists() else "")
        + "$l.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                   check=True, creationflags=CREATE_NO_WINDOW, capture_output=True)


def startup_enabled() -> bool:
    return STARTUP_LINK.exists()


def set_startup(on: bool) -> None:
    if on:
        make_shortcut(STARTUP_LINK)
    else:
        STARTUP_LINK.unlink(missing_ok=True)


def desktop_dir() -> Path:
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)  # CSIDL_DESKTOPDIRECTORY
    return Path(buf.value)


if __name__ == "__main__":
    if "--desktop-shortcut" in sys.argv:
        link = desktop_dir() / "screen-censor.lnk"
        make_shortcut(link)
        print(f"created {link}")
    else:
        print(__doc__)
