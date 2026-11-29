"""Censor screenshots and recordings too ([capture] censor_captures).

The overlay is normally hidden from screen capture, because the censor captures the screen itself
to find what to hide: if it saw its own censor patches it would think the picture was clean, take
them away, see it again, and flicker. Windows hides a window from every capturer or from none, so
the censor would also be missing from screenshots and recordings. So while one is being taken,
the overlay is made visible to capture, and each monitor's detection keeps what's censored as it
is (worker.capture_visible: no following, nothing expires; new things elsewhere still censored):

  * Screenshots: a low-level keyboard hook sees Print Screen (any modifiers) and Win+Shift+S before
    Windows does, makes the overlay visible to capture right there, waits for the screen to be
    redrawn (DwmFlush), and only then lets the key through - so the picture taken includes the
    censor. That covers the Snipping Tool, and ShareX / Greenshot / Lightshot on their usual
    Print Screen keys. Visible for SCREENSHOT_S after the last such key, and while a screenshot
    tool's capture screen is open (SCREENSHOT_APPS).
  * Recordings and screen sharing: while a recorder runs (RECORDER_APPS, or [capture]
    recorder_apps): OBS, Streamlabs, Bandicam, Camtasia, XSplit, ffmpeg (ShareX / many
    recorders), Zoom screen sharing.
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

from . import tamper

SCREENSHOT_S = 6.0
SCREENSHOT_APPS = ["screenclippinghost.exe", "snippingtool.exe"]
RECORDER_APPS = ["obs64.exe", "obs32.exe", "obs.exe", "streamlabs obs.exe", "bdcam.exe",
                 "camtasiarecorder.exe", "xsplit.core.exe", "ffmpeg.exe", "cpthost.exe",
                 "screenrec.exe", "screenpresso.exe"]

_WH_KEYBOARD_LL, _WM_KEYDOWN, _WM_SYSKEYDOWN = 13, 0x0100, 0x0104
_VK_SNAPSHOT, _VK_S, _VK_SHIFT, _VK_LWIN, _VK_RWIN = 0x2C, 0x53, 0x10, 0x5B, 0x5C
_WDA_NONE = 0
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _KBD(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


_HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.UINT]
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def _down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


class Shield(QObject):
    """Decides when the overlay is visible to capture; set_visible(bool) does the switching (on the
    UI thread). hwnds: the overlays' window handles (the keyboard hook switches them at once)."""
    changed = Signal(bool, str)  # visible to capture now, why

    def __init__(self, cfg: dict, set_visible):
        super().__init__()
        self.cfg = cfg
        self.set_visible = set_visible
        self.hwnds: list[int] = []
        self.visible = False
        self.reason = ""
        self._until = 0.0          # screenshot key: visible until then
        self._apps: list[str] = []  # capture apps running now (background check)
        self._stop = threading.Event()
        self._hook_thread_id = 0
        self._proc = _HOOKPROC(self._on_key)  # keep a reference: it's called from Windows
        self._timer = QTimer()
        self._timer.timeout.connect(self._tick)

    def enabled(self) -> bool:
        return bool(self.cfg["capture"].get("censor_captures", True))

    # --- the keyboard hook (its own thread, with a message loop) ------------------------------
    def _on_key(self, code, wparam, lparam):
        try:
            if code == 0 and wparam in (_WM_KEYDOWN, _WM_SYSKEYDOWN) and self.enabled():
                vk = ctypes.cast(lparam, ctypes.POINTER(_KBD)).contents.vkCode
                if vk == _VK_SNAPSHOT or (vk == _VK_S and _down(_VK_SHIFT)
                                          and (_down(_VK_LWIN) or _down(_VK_RWIN))):
                    self._until = time.monotonic() + SCREENSHOT_S
                    if not self.visible:
                        for h in list(self.hwnds):
                            _user32.SetWindowDisplayAffinity(h, _WDA_NONE)
                        _dwmapi.DwmFlush()  # the next frame on screen includes the censor
        except Exception:
            pass  # never hold up the keyboard
        return _user32.CallNextHookEx(None, code, wparam, lparam)

    def _hook_loop(self) -> None:
        self._hook_thread_id = _kernel32.GetCurrentThreadId()
        hook = _user32.SetWindowsHookExW(_WH_KEYBOARD_LL, self._proc, _kernel32.GetModuleHandleW(None), 0)
        if not hook:
            print(f"[shield] keyboard hook failed (error {ctypes.get_last_error()}); "
                  "screenshots by key aren't covered")
            return
        msg = wintypes.MSG()
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        _user32.UnhookWindowsHookEx(hook)

    # --- capture apps (background check every 0.5 s) -----------------------------------------
    def _watch_apps(self) -> None:
        import psutil
        while not self._stop.is_set():
            c = self.cfg["capture"]
            shots = {a.lower() for a in SCREENSHOT_APPS}
            recs = {a.lower() for a in (c.get("recorder_apps") or RECORDER_APPS)}
            found = []
            try:
                for p in psutil.process_iter(["name"]):
                    n = (p.info.get("name") or "").lower()
                    if n in shots or n in recs:
                        found.append(n)
            except Exception:
                pass
            self._apps = sorted(set(found))
            self._stop.wait(0.5)

    # --- on the UI thread ---------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._hook_loop, name="shield-keys", daemon=True).start()
        threading.Thread(target=self._watch_apps, name="shield-apps", daemon=True).start()
        self._timer.start(100)

    def stop(self) -> None:
        self._stop.set()
        if self._hook_thread_id:
            _user32.PostThreadMessageW(self._hook_thread_id, 0x0012, 0, 0)  # WM_QUIT

    def _tick(self) -> None:
        on, why = False, ""
        if self.enabled():
            if time.monotonic() < self._until:
                on, why = True, "screenshot key"
            elif self._apps:
                on, why = True, ", ".join(self._apps)
        if on != self.visible:
            self.visible, self.reason = on, why
            self.set_visible(on)
            if on:
                print(f"[shield] screenshot / recording ({why}): censor visible to capture")
                tamper.log(f"screenshot / recording ({why}): the censor shows in it")
            else:
                print("[shield] capture over: censor hidden from capture again")
            self.changed.emit(on, why)
