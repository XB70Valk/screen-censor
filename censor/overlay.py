"""The censor overlay: a transparent, click-through, always-on-top window covering one monitor.

Window setup (the Win32 equivalents are in brackets):
  * FramelessWindowHint + WA_TranslucentBackground  [WS_EX_LAYERED]   - see-through except where we paint
  * WindowTransparentForInput                       [WS_EX_TRANSPARENT] - mouse clicks pass through
  * WindowStaysOnTopHint                            [WS_EX_TOPMOST]   - above normal windows
  * Tool                                            [WS_EX_TOOLWINDOW] - no taskbar / Alt-Tab entry
  * SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) - left out of screenshots and screen capture,
    including our own, so the detector never sees (and reacts to) its own censor boxes.

Staying on top: Windows puts the most recently activated always-on-top window in front, so an
app that makes itself topmost (some full-screen viewers and players) can cover the overlay.
Each overlay therefore checks ~10x a second whether any visible window is in front of it on its
monitor and, if so, moves itself back to the front (without taking focus). A WinEvent hook also
does this the moment the foreground app changes, which is when such windows jump forward.
"""
from __future__ import annotations

import ctypes
import math
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QRect, QRectF, Qt, QTimer, Slot
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QRegion, QScreen
from PySide6.QtWidgets import QWidget

WDA_NONE = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 2004+

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.GetTopWindow.argtypes = [wintypes.HWND]
_user32.GetTopWindow.restype = wintypes.HWND
_user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetWindow.restype = wintypes.HWND
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

_HWND_TOPMOST = wintypes.HWND(-1)
_GW_HWNDNEXT = 2
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE, _SWP_NOOWNERZORDER = 0x1, 0x2, 0x10, 0x200
_DWMWA_CLOAKED = 14
_OWN_PID = os.getpid()

_WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                   wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
_user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
                                    _WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
_user32.SetWinEventHook.restype = wintypes.HANDLE
_EVENT_SYSTEM_FOREGROUND = 0x0003
_WINEVENT_OUTOFCONTEXT, _WINEVENT_SKIPOWNPROCESS = 0x0, 0x2

_overlays: list["Overlay"] = []
_hook = None  # (handle, callback) kept alive for the life of the app


def _foreground_changed(*_args) -> None:
    for overlay in _overlays:
        overlay.keep_on_top()
        QTimer.singleShot(60, overlay.keep_on_top)  # again, after the new app finishes reordering


def _install_foreground_hook() -> None:
    """Called once, from the UI thread (whose Qt event loop delivers the events)."""
    global _hook
    if _hook is None:
        callback = _WINEVENTPROC(_foreground_changed)
        handle = _user32.SetWinEventHook(_EVENT_SYSTEM_FOREGROUND, _EVENT_SYSTEM_FOREGROUND, None,
                                         callback, 0, 0,
                                         _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS)
        _hook = (handle, callback)


def _pid_of(hwnd) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def screen_for_monitor(monitor: dict) -> QScreen:
    """Find the Qt screen that matches an mss monitor (mss uses physical pixels)."""
    screens = QGuiApplication.screens()
    for s in screens:
        g = s.geometry()
        if (g.x(), g.y()) == (monitor["left"], monitor["top"]):
            return s
    for s in screens:
        g, dpr = s.geometry(), s.devicePixelRatio()
        if (round(g.width() * dpr), round(g.height() * dpr)) == (monitor["width"], monitor["height"]):
            print(f"[overlay] matched screen {s.name()} by size only")
            return s
    print("[overlay] could not match monitor to a Qt screen; using the primary screen")
    return QGuiApplication.primaryScreen()


class Overlay(QWidget):
    def __init__(self, screen: QScreen):
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._patches: list[tuple[tuple[int, int, int, int], QImage]] = []
        self._blocks: list[tuple[int, int, int, int]] = []
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.raises = 0  # how often something covered us and we moved back on top
        self.label = screen.name()
        self._last_raise_msg = 0.0
        self._top_timer = QTimer(self)
        self._top_timer.timeout.connect(self.keep_on_top)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self not in _overlays:
            _overlays.append(self)
        _install_foreground_hook()
        self._top_timer.start(100)

    def retire(self) -> None:
        """Remove this overlay for good (e.g. its monitor was unplugged or switched off)."""
        self._top_timer.stop()
        if self in _overlays:
            _overlays.remove(self)
        self._patches = []
        self.hide()
        self.deleteLater()

    def _covered(self):
        """The first visible window (not ours) in front of us that overlaps our monitor, or None."""
        me = int(self.winId())
        mine = wintypes.RECT()
        _user32.GetWindowRect(me, ctypes.byref(mine))
        hwnd = _user32.GetTopWindow(None)
        while hwnd:
            if hwnd == me:
                return None
            if _user32.IsWindowVisible(hwnd) and _pid_of(hwnd) != _OWN_PID:
                cloaked = wintypes.DWORD()
                _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
                r = wintypes.RECT()
                _user32.GetWindowRect(hwnd, ctypes.byref(r))
                overlaps = (r.left < mine.right and r.right > mine.left
                            and r.top < mine.bottom and r.bottom > mine.top
                            and r.right - r.left > 1 and r.bottom - r.top > 1)
                if overlaps and not cloaked.value:
                    return hwnd
            hwnd = _user32.GetWindow(hwnd, _GW_HWNDNEXT)
        return None

    @Slot()
    def keep_on_top(self) -> None:
        if not self.isVisible():
            return
        cover = self._covered()
        if cover:
            _user32.SetWindowPos(int(self.winId()), _HWND_TOPMOST, 0, 0, 0, 0,
                                 _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE | _SWP_NOOWNERZORDER)
            self.raises += 1
            now = time.monotonic()
            if now - self._last_raise_msg > 10:
                from .windows import AppLookup
                app = AppLookup([]).window_app(cover) or "unknown app"
                if app.lower() != "explorer.exe":  # the taskbar does this all the time; not news
                    self._last_raise_msg = now
                    print(f"[overlay {self.label}] {app} went in front of the censor; "
                          "moved it back on top")

    def set_capture_excluded(self, excluded: bool) -> bool:
        """Hide (or un-hide) this window from screen capture. Call after show()."""
        hwnd = int(self.winId())
        ok = _user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if excluded else WDA_NONE)
        if not ok:
            print(f"[overlay] SetWindowDisplayAffinity failed, error {ctypes.get_last_error()}")
        return bool(ok)

    @Slot(list)
    def set_patches(self, patches: list) -> None:
        """patches: [((x, y, w, h) in physical monitor pixels, QImage of the same size), ...]
        Only the area around old and new boxes is repainted."""
        if not patches and not self._patches:
            return
        dpr = self.devicePixelRatioF()
        dirty = QRegion()
        for (x, y, w, h), _ in self._patches + patches:
            dirty += QRect(math.floor(x / dpr) - 1, math.floor(y / dpr) - 1,
                           math.ceil(w / dpr) + 3, math.ceil(h / dpr) + 3)
        self._patches = patches
        self.update(dirty)

    @Slot(list)
    def set_blocks(self, rects: list) -> None:
        """Opaque 'Blocked' panels (GPU guard), [(x, y, w, h) in physical monitor pixels]."""
        if rects == self._blocks:
            return
        self._blocks = rects
        self.update()

    def paintEvent(self, event) -> None:
        if not self._patches and not self._blocks:
            return
        dpr = self.devicePixelRatioF()  # Qt paints in logical pixels; captures are physical
        painter = QPainter(self)
        for (x, y, w, h), image in self._patches:
            painter.drawImage(QRectF(x / dpr, y / dpr, w / dpr, h / dpr), image)
        for x, y, w, h in self._blocks:
            box = QRectF(x / dpr, y / dpr, w / dpr, h / dpr)
            painter.fillRect(box, QColor(18, 18, 22))
            painter.setPen(QColor(235, 235, 235))
            font = painter.font()
            font.setPointSizeF(max(10.0, min(28.0, box.width() / 28)))
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter,
                             "Blocked\nwhile the GPU is busy (gaming mode)")
        painter.end()
