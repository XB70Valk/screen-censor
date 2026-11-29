"""GPU guard ("gaming mode"): when the graphics card is busy, stop censoring to give the GPU back,
and instead block porn websites and media players until it calms down.

  * Trigger, with hysteresis so it doesn't flicker:
      on  when GPU load >= on_percent  for on_seconds   (default 90 % for 5 s)
      off when GPU load <  off_percent for off_seconds  (default 70 % for 30 s)
    The load is everything except screen-censor itself (gpu_monitor.py), so the censor's own
    detection can't switch gaming mode on, and pausing it can't switch gaming mode off.
  * Websites: browser windows whose title shows a blocked site or keyword get covered by an
    opaque "Blocked" panel (works in every browser, private windows too, without admin rights).
    Only titles are checked, so a site with a neutral title isn't caught.
  * Media players: processes on the `players` list are closed as soon as they appear.

Everything runs on the UI thread from one 1-second timer; each check takes a few milliseconds.
"""
from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

from .gpu_monitor import GpuMonitor
from .windows import exempt_check, list_windows, normalize

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_TH32CS_SNAPPROCESS, _PROCESS_TERMINATE = 0x2, 0x1
_INVALID_HANDLE = wintypes.HANDLE(-1).value


def running_processes() -> list[tuple[int, str]]:
    """[(pid, exe name), ...] for every running process."""
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE:
        return []
    out = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append((entry.th32ProcessID, entry.szExeFile))
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)
    return out


def close_process(pid: int) -> bool:
    handle = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        return bool(_kernel32.TerminateProcess(handle, 1))
    finally:
        _kernel32.CloseHandle(handle)


def site_rules(sites: list[str], keywords: list[str]) -> re.Pattern | None:
    """One case-insensitive pattern: any blocked site name or keyword appearing in a window
    title as a separate word. "xxx" matches "Free XXX videos" and "porn" matches
    "Porn - Pornhub.com", but "porn" doesn't match inside "pornographic"."""
    words = [re.escape(s.strip()) for s in list(sites) + list(keywords) if s.strip()]
    if not words:
        return None
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(words) + r")(?![a-z0-9])", re.IGNORECASE)


class Guard(QObject):
    active_changed = Signal(bool, str)   # (gaming mode on?, reason)
    blocks_changed = Signal(list)        # [(x, y, w, h) screen rects of blocked windows]
    player_closed = Signal(str)          # name of a media player that was closed

    def __init__(self, settings: dict, gpu_reader=None):
        """settings: the [gpu_guard] dict (read on every check, so live changes apply).
        gpu_reader: callable returning the GPU load in % (for tests); default NVML."""
        super().__init__()
        self.s = settings
        self.allowlist: dict = {}  # [allowlist]: never blocked or closed (set by the app)
        self.gpu = GpuMonitor() if gpu_reader is None else None
        self.read_gpu = gpu_reader or (self.gpu.percent if self.gpu.available() else (lambda: None))
        self.available = gpu_reader is not None or self.gpu.available()
        self.active = False
        self.forced: bool | None = None  # set by the API: True/False overrides the GPU trigger
        self.last_percent: int | None = None
        self._above_since: float | None = None
        self._below_since: float | None = None
        self._blocks: list = []
        self._closed_pids: set[int] = set()
        self._rules_key = None
        self._rules = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)

    def start(self) -> None:
        if not self.available:
            print(f"[guard] GPU load can't be read ({self.gpu.error}); the GPU guard is off")
            return
        self._timer.start(1000)
        print(f"[guard] watching GPU load ({self.gpu.method if self.gpu else 'test'}): "
              f"on at >= {self.s['on_percent']}% for {self.s['on_seconds']} s, "
              f"off below {self.s['off_percent']}% for {self.s['off_seconds']} s")

    def stop(self) -> None:
        self._timer.stop()
        if self.active:
            self._set_active(False, "stopped")

    # --- the check, once a second ----------------------------------------------------------------
    def check(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        pct = self.read_gpu()
        self.last_percent = pct
        if not self.s["enabled"] and self.forced is None:
            if self.active:
                self._set_active(False, "GPU guard turned off")
            return

        if self.forced is not None:
            if self.forced != self.active:
                self._set_active(self.forced, "set through the API")
        elif pct is not None:
            if pct >= self.s["on_percent"]:
                self._above_since = self._above_since or now
            else:
                self._above_since = None
            if pct < self.s["off_percent"]:
                self._below_since = self._below_since or now
            else:
                self._below_since = None
            if not self.active and self._above_since and now - self._above_since >= self.s["on_seconds"]:
                own = self.gpu.own_percent if self.gpu else None
                self._set_active(True, f"GPU at {pct}%" + (f", not counting screen-censor's own {own}%"
                                                         if own else ""))
            elif self.active and self._below_since and now - self._below_since >= self.s["off_seconds"]:
                self._set_active(False, f"GPU down to {pct}%")

        if self.active:
            self._close_players()
            self._update_blocks()

    def _set_active(self, on: bool, reason: str) -> None:
        self.active = on
        self._above_since = self._below_since = None
        print(f"[guard] gaming mode {'ON' if on else 'off'} ({reason})")
        self.active_changed.emit(on, reason)
        if not on and self._blocks:
            self._blocks = []
            self.blocks_changed.emit([])
        self._closed_pids.clear()

    # --- blocking --------------------------------------------------------------------------------
    def _close_players(self) -> None:
        players = {normalize(p) for p in self.s["players"]} - {normalize(a) for a in self.allowlist.get("apps") or []}
        for pid, exe in running_processes():
            if normalize(exe) in players and pid not in self._closed_pids:
                if close_process(pid):
                    self._closed_pids.add(pid)
                    print(f"[guard] closed media player {exe} (pid {pid})")
                    self.player_closed.emit(exe)

    def _pattern(self):
        key = (tuple(self.s["sites"]), tuple(self.s["keywords"]))
        if key != self._rules_key:
            self._rules_key, self._rules = key, site_rules(*key)
        return self._rules

    def blocked_windows(self) -> list[dict]:
        rules = self._pattern()
        if rules is None:
            return []
        browsers = {normalize(b) for b in self.s["browsers"]}
        is_exempt = exempt_check(self.allowlist)
        return [w for w in list_windows()
                if normalize(w["app"]) in browsers and rules.search(w["title"])
                and not is_exempt(w["app"], w["title"])]

    def _update_blocks(self) -> None:
        blocks = sorted(w["rect"] for w in self.blocked_windows())
        if blocks != self._blocks:
            if blocks and not self._blocks:
                print(f"[guard] blocking {len(blocks)} browser window(s) showing blocked sites")
            self._blocks = blocks
            self.blocks_changed.emit(list(blocks))

    def status(self) -> dict:
        from . import netblock
        return {"active": self.active, "gpu_percent": self.last_percent,
                "own_gpu_percent": self.gpu.own_percent if self.gpu else None,
                "forced": self.forced, "available": self.available,
                "blocked_windows": len(self._blocks), "network_block": netblock.status()}
