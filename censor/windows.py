"""Which app is showing at a given point on screen. Used by the allowlist.

WindowFromPoint returns the window the user actually sees at a point, taking overlapping
windows into account, and skips our click-through overlay. So a detection is only
allowlisted if the allowed app is really what is visible there.

List your open windows and their process names (to fill in the allowlist):

    .venv\\Scripts\\python -m censor.windows
"""
from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")

_user32.WindowFromPoint.argtypes = [wintypes.POINT]
_user32.WindowFromPoint.restype = wintypes.HWND
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumChildWindows.argtypes = [wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM]

_GA_ROOT = 2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DWMWA_CLOAKED = 14
_OWN_PID = os.getpid()


def normalize(name: str) -> str:
    """'BeamNG.drive.x64.exe' -> 'beamng.drive.x64' so config entries work with or without .exe."""
    name = name.strip().lower()
    return name[:-4] if name.endswith(".exe") else name


def _pid_of(hwnd) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_name(pid: int) -> str:
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""  # e.g. a protected system process: unknown, so never allowlisted
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value)
    finally:
        _kernel32.CloseHandle(handle)


def site_pattern(site: str) -> re.Pattern:
    """Matches a browser title whose site part is `site`, e.g. "Some video - YouTube - Brave",
    "YouTube - Google Chrome", "Video — YouTube — Mozilla Firefox". The site has to stand between
    title separators, so a page merely titled "My YouTube tips" does not count."""
    sep = r"[-–—|]"
    return re.compile(rf"(?:^|\s{sep}\s){re.escape(site.strip())}(?:\s{sep}\s|$)", re.IGNORECASE)


class AppLookup:
    def __init__(self, allowed: list[str], sites: list[str] = ()):
        """allowed: process names never censored. sites: site names (e.g. "YouTube") whose
        browser windows are never censored while that site is the tab being shown."""
        self.allowed = {normalize(a) for a in allowed if a.strip()}
        self.sites = [site_pattern(s) for s in sites if s.strip()]
        self.site_names = [s.strip() for s in sites if s.strip()]
        self._names: dict[int, str] = {}
        self._cache_time = time.monotonic()

    @property
    def active(self) -> bool:
        return bool(self.allowed or self.sites)

    def _name(self, pid: int) -> str:
        now = time.monotonic()
        if now - self._cache_time > 30:  # process ids get reused; refresh now and then
            self._names.clear()
            self._cache_time = now
        if pid not in self._names:
            self._names[pid] = _process_name(pid)
        return self._names[pid]

    def window_app(self, hwnd) -> str:
        """Process name for a top-level window. Store apps (Photos, Settings...) live inside an
        ApplicationFrameHost.exe frame, so look at the frame's child window for the real app."""
        pid = _pid_of(hwnd)
        name = self._name(pid)
        if normalize(name) == "applicationframehost":
            found = []

            def child(h, _):
                cpid = _pid_of(h)
                if cpid != pid:
                    found.append(cpid)
                    return False
                return True

            _user32.EnumChildWindows(hwnd, _WNDENUMPROC(child), 0)
            if found:
                name = self._name(found[0])
        return name

    @staticmethod
    def _root_at(x: int, y: int):
        """The top-level window visible at screen point (x, y), physical pixels, or None."""
        hwnd = _user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return None
        root = _user32.GetAncestor(hwnd, _GA_ROOT) or hwnd
        if _pid_of(root) == _OWN_PID:
            return None  # should not happen (overlay is click-through); fail safe: not allowed
        return root

    def app_at(self, x: int, y: int) -> str:
        """Process name of the app visible at screen point (x, y), physical pixels."""
        root = self._root_at(x, y)
        return self.window_app(root) if root else ""

    def allowed_at(self, x: int, y: int) -> bool:
        if not self.active:
            return False
        root = self._root_at(x, y)
        if not root:
            return False
        if self.allowed and normalize(self.window_app(root)) in self.allowed:
            return True
        if self.sites:
            title = ctypes.create_unicode_buffer(512)
            _user32.GetWindowTextW(root, title, 512)
            return any(p.search(title.value) for p in self.sites)
        return False

    def rect_allowed(self, rect, origin_x: int, origin_y: int) -> bool:
        """True only if the centre and all four (inset) corners of the box show an allowed app,
        so a box that is partly over another window still gets censored."""
        x, y, w, h = rect
        x += origin_x
        y += origin_y
        dx, dy = w * 0.1, h * 0.1
        points = [(x + w / 2, y + h / 2), (x + dx, y + dy), (x + w - dx, y + dy),
                  (x + dx, y + h - dy), (x + w - dx, y + h - dy)]
        return all(self.allowed_at(px, py) for px, py in points)

    def fills_monitor(self, monitor: dict) -> bool:
        """True if an allowed app is what's visible across the whole monitor (5x3 sample grid)."""
        if not self.active:
            return False
        left, top, w, h = monitor["left"], monitor["top"], monitor["width"], monitor["height"]
        return all(self.allowed_at(left + w * (i + 0.5) / 5, top + h * (j + 0.5) / 3)
                   for i in range(5) for j in range(3))


def list_windows(minimized: bool = False) -> list[dict]:
    """Visible top-level windows, front to back (minimized ones too if asked; their rect is
    meaningless then)."""
    lookup = AppLookup([])
    windows = []

    def visit(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or (_user32.IsIconic(hwnd) and not minimized):
            return True
        cloaked = wintypes.DWORD()
        _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        if (r.right - r.left < 50 or r.bottom - r.top < 50) and not _user32.IsIconic(hwnd):
            return True
        title = ctypes.create_unicode_buffer(256)
        _user32.GetWindowTextW(hwnd, title, 256)
        if not title.value:
            return True
        windows.append({"app": lookup.window_app(hwnd), "title": title.value,
                        "rect": (r.left, r.top, r.right - r.left, r.bottom - r.top)})
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return windows


# --- animated wallpapers ------------------------------------------------------------------------
# Wallpaper Engine draws inside the desktop itself, not in a window of its own, so where it shows
# is wherever no window covers the desktop.
WALLPAPER_APPS = ("wallpaper64.exe", "wallpaper32.exe")
_DESKTOP_CLASSES = ("Progman", "WorkerW")
_GWL_EXSTYLE = -20
_WS_EX_LAYERED, _WS_EX_TRANSPARENT = 0x80000, 0x20
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long


def wallpaper_running() -> bool:
    """Whether Wallpaper Engine is running."""
    import psutil
    for p in psutil.process_iter(["name"]):
        if (p.info.get("name") or "").lower() in WALLPAPER_APPS:
            return True
    return False


def covering_rects() -> list[tuple[int, int, int, int]]:
    """Screen rects of everything drawn over the desktop: every visible top-level window
    (taskbar, menus and popups too), except the desktop itself and click-through overlays (like
    the censor's own, which hide nothing - the picture under them is what counts)."""
    rects = []
    cls = ctypes.create_unicode_buffer(64)

    def visit(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        cloaked = wintypes.DWORD()
        _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        _user32.GetClassNameW(hwnd, cls, 64)
        if cls.value in _DESKTOP_CLASSES:
            return True
        ex = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if ex & _WS_EX_TRANSPARENT and ex & _WS_EX_LAYERED:
            return True
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.right > r.left and r.bottom > r.top:
            rects.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return rects


def exempt_check(allow: dict):
    """is_exempt(app, title) for the [allowlist] settings: an allowlisted app (process name), or a
    window whose title names an allowlisted site."""
    apps = {normalize(a) for a in (allow.get("apps") or []) if str(a).strip()}
    sites = [site_pattern(s) for s in (allow.get("sites") or []) if str(s).strip()]

    def is_exempt(app: str, title: str = "") -> bool:
        return normalize(app or "") in apps or any(p.search(title or "") for p in sites)
    return is_exempt


def exempt_rects(allow: dict) -> list[tuple[tuple[int, int, int, int], bool]]:
    """Every visible window, front to back, as (screen rect, exempt?) - to work out where exempt
    windows show. Leaves out the desktop, minimized / hidden windows and click-through overlays
    (the censor's own: they hide nothing)."""
    is_exempt = exempt_check(allow)
    lookup = AppLookup([])
    out = []
    cls = ctypes.create_unicode_buffer(64)
    title = ctypes.create_unicode_buffer(512)

    def visit(hwnd, _):
        if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
            return True
        cloaked = wintypes.DWORD()
        _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
        if cloaked.value or _pid_of(hwnd) == _OWN_PID:
            return True
        _user32.GetClassNameW(hwnd, cls, 64)
        if cls.value in _DESKTOP_CLASSES:
            return True
        ex = _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if ex & _WS_EX_TRANSPARENT and ex & _WS_EX_LAYERED:
            return True
        r = wintypes.RECT()
        _user32.GetWindowRect(hwnd, ctypes.byref(r))
        if r.right <= r.left or r.bottom <= r.top:
            return True
        _user32.GetWindowTextW(hwnd, title, 512)
        out.append(((r.left, r.top, r.right - r.left, r.bottom - r.top),
                    is_exempt(lookup.window_app(hwnd), title.value)))
        return True

    _user32.EnumWindows(_WNDENUMPROC(visit), 0)
    return out


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(errors="replace")  # window titles can contain emoji the console can't show
    print("Open windows, front to back. Put the 'app' name in config.toml [allowlist] apps.\n")
    print(f"{'app':32} {'position + size':28} title")
    for w in list_windows():
        print(f"{w['app'][:32]:32} {str(w['rect']):28} {w['title'][:60]}")
