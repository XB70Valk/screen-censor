"""Running in the background: log file instead of a console, one copy at a time, shortcuts.

    .venv\\Scripts\\python -m censor.background --desktop-shortcut   (make a desktop shortcut)
"""
from __future__ import annotations

import ctypes
import io
import os
import subprocess
import sys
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
    """A text stream that timestamps each line, flushes immediately and rotates at 2 MB."""

    def __init__(self, path: Path):
        self.path = path
        self._partial = ""
        self._open()

    def _open(self):
        self.path.parent.mkdir(exist_ok=True)
        if self.path.exists() and self.path.stat().st_size > LOG_MAX_BYTES:
            old = self.path.with_name("censor.old.log")
            old.unlink(missing_ok=True)
            self.path.rename(old)
        self._f = open(self.path, "a", encoding="utf-8", errors="replace")

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        self._partial += s
        while "\n" in self._partial:
            line, self._partial = self._partial.split("\n", 1)
            self._f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
        self._f.flush()
        if self._f.tell() > LOG_MAX_BYTES:
            self._f.close()
            self._open()
        return len(s)

    def flush(self) -> None:
        self._f.flush()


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


def start_new_copy(extra_args: list[str]) -> None:
    """Start a fresh windowless copy (used by Restart)."""
    subprocess.Popen([str(PYTHONW), "-m", "censor", *extra_args], cwd=str(ROOT),
                     creationflags=CREATE_NO_WINDOW, close_fds=True)


# --- shortcuts --------------------------------------------------------------------------------

def make_shortcut(link: Path) -> None:
    """A .lnk that starts screen-censor with no console window."""
    link.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$s = New-Object -ComObject WScript.Shell; "
        f"$l = $s.CreateShortcut('{link}'); "
        f"$l.TargetPath = '{PYTHONW}'; "
        "$l.Arguments = '-m censor'; "
        f"$l.WorkingDirectory = '{ROOT}'; "
        "$l.Description = 'screen-censor (runs in the background; tray icon to control it)'; "
        + (f"$l.IconLocation = '{ICON}'; " if ICON.exists() else "")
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
