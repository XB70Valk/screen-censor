"""Screen capture, one Grabber per thread.

Three methods:
  * DXGI Desktop Duplication (windows-capture): the screen is copied from the GPU in a few ms,
    and Windows tells us when nothing changed, so unchanged frames cost nothing.
  * Windows Graphics Capture ("wgc", windows-capture): Windows hands over a new frame on its own
    thread whenever the screen changes, in normal 8-bit colour even on HDR monitors (where
    duplication only gives 16-bit linear colour). ~0.5 ms per frame. Used for HDR monitors.
  * mss (GDI BitBlt): slow (15-35 ms per screen on this PC, and grabs from several threads wait
    for each other), but works everywhere. The fallback when the others fail.

All three leave our overlay out of the image because it sets WDA_EXCLUDEFROMCAPTURE.
After grab(), `changed` says whether the screen differs from the previous grab.

Duplication quirk: a new session's first frame can be all black (Windows only sends a real
image once something changes), so the starting image always comes from mss, all-black
duplication frames are ignored, and every RESYNC_S seconds without a reported change an mss grab
double-checks that duplication hasn't silently stopped reporting changes.
"""
from __future__ import annotations

import threading
import time

import cv2
import mss
import numpy as np

RESYNC_S = 2.0


def list_monitors() -> list[dict]:
    """Index 0 is the whole virtual desktop; 1.. are the individual monitors."""
    with mss.MSS() as sct:
        return [dict(m) for m in sct.monitors]


def pick_monitors(setting) -> list[tuple[int, dict]]:
    """Turn the config value (0, N or "all") into [(index, monitor), ...]."""
    mons = list_monitors()
    if setting == "all":
        return list(enumerate(mons))[1:]
    index = int(setting)
    if index == 0:
        for i, m in enumerate(mons[1:], start=1):
            if m.get("is_primary"):
                return [(i, m)]
        return [(1, mons[1])]
    if not 1 <= index < len(mons):
        raise SystemExit(f"config: monitor = {index}, but valid numbers are 1..{len(mons) - 1}")
    return [(index, mons[index])]


class _WgcStream:
    """Windows Graphics Capture of one monitor. Windows calls back on its own thread with a new
    frame whenever the screen changes; the newest one is kept here (as BGR)."""

    def __init__(self, index: int, width: int, height: int):
        from windows_capture import WindowsCapture
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._seq = 0
        self._stopping = False
        self.closed = False
        self.error = ""
        cap = WindowsCapture(cursor_capture=False, draw_border=False, monitor_index=index,
                             minimum_update_interval=1)

        @cap.event
        def on_frame_arrived(frame, control):
            if self._stopping:
                control.stop()
                return
            buf = frame.frame_buffer
            if buf.shape[0] != height or buf.shape[1] != width:
                self.error = f"capture size {buf.shape[1]}x{buf.shape[0]} doesn't match"
                self.closed = True
                control.stop()
                return
            image = cv2.cvtColor(buf, cv2.COLOR_BGRA2BGR)  # also copies it out of Windows' buffer
            with self._lock:
                self._frame, self._seq = image, self._seq + 1

        @cap.event
        def on_closed():
            self.closed = True

        self._control = cap.start_free_threaded()

    def latest(self) -> tuple[np.ndarray | None, int]:
        with self._lock:
            return self._frame, self._seq

    def stop(self) -> None:
        self._stopping = True
        try:
            self._control.stop()
        except Exception:
            pass


class Grabber:
    def __init__(self, monitor: dict, index: int | None = None, method: str = "auto"):
        """index: the monitor's number (as from pick_monitors), needed for duplication / wgc.
        method: "auto" (duplication if possible, else wgc - HDR monitors, or duplication not
        available - else mss) or "mss"."""
        self.monitor = {k: monitor[k] for k in ("left", "top", "width", "height")}
        self.index = index
        self.changed = True
        self.note = ""
        self._last: np.ndarray | None = None
        self._dup = None
        self._wgc: _WgcStream | None = None
        self._wgc_seq = 0
        self._sct = mss.MSS()  # always available: start image, resync, fallback
        self._next_resync = 0.0
        self._dup_change = -1e9  # when duplication last reported a changed frame
        if method == "auto" and index is not None:
            self._start_duplication()
            if self._dup is None:  # HDR monitor, or duplication can't open this output
                self._start_wgc()
        self.method = "dxgi" if self._dup is not None else "wgc" if self._wgc is not None else "mss"

    # --- Windows Graphics Capture (HDR monitors)
    def _start_wgc(self) -> None:
        try:
            stream = _WgcStream(self.index, self.monitor["width"], self.monitor["height"])
            deadline = time.monotonic() + 1.0  # the first frame always comes straight away
            while stream.latest()[0] is None and not stream.closed and time.monotonic() < deadline:
                time.sleep(0.01)
            frame = stream.latest()[0]
            if frame is None:
                stream.stop()
                self.note += f"; graphics capture gave no frame{': ' + stream.error if stream.error else ''}"
                return
            # Windows may number monitors differently for graphics capture: make sure this is
            # really the same screen (same picture as a direct grab), never censor the wrong one.
            ref = self._grab_mss()
            diff = float(np.abs(cv2.resize(frame, (64, 36)).astype(np.int16)
                                - cv2.resize(ref, (64, 36)).astype(np.int16)).mean())
            self._last, self.changed = None, True
            if diff > 12:
                stream.stop()
                self.note += f"; graphics capture showed a different picture (diff {diff:.0f}), not used"
                return
            self._wgc = stream
            self.note += ", using graphics capture"
        except Exception as e:
            self.note += f"; graphics capture unavailable: {str(e)[:80]}"

    def _grab_wgc(self) -> np.ndarray:
        frame, seq = self._wgc.latest()
        if self._wgc.closed or frame is None:
            reason = self._wgc.error or "graphics capture stopped"
            self._wgc.stop()
            self._wgc = None
            print(f"[capture] monitor {self.index}: {reason}; switching to mss")
            self.method = "mss"
            return self._grab_mss()
        self.changed = seq != self._wgc_seq or self._last is None
        self._wgc_seq = seq
        self._last = frame
        return frame

    # --- DXGI desktop duplication
    def _start_duplication(self) -> None:
        try:
            from windows_capture import DxgiDuplicationSession
            dup = DxgiDuplicationSession(self.index)
            frame = None
            for _ in range(20):  # the first frame always arrives; give it up to 1 s
                frame = dup.acquire_frame(50)
                if frame is not None:
                    break
            if frame is None:
                self.note = "duplication gave no frame"
            elif frame.color_format != "bgra8":
                self.note = f"HDR monitor ({frame.color_format})"
            elif (frame.width, frame.height) != (self.monitor["width"], self.monitor["height"]):
                self.note = f"duplication size {frame.width}x{frame.height} doesn't match"
            else:
                self._dup = dup
                self._last = None  # the first grab takes the real starting image with mss
        except Exception as e:
            self.note = f"duplication unavailable: {str(e)[:80]}"

    def _fall_back_to_mss(self, reason: str) -> None:
        print(f"[capture] monitor {self.index}: {reason}; switching to mss")
        self._dup = None
        self.method = "mss"

    def _grab_dxgi(self) -> np.ndarray:
        now = time.monotonic()
        if self._last is not None and now >= self._next_resync and now - self._dup_change < RESYNC_S:
            # Duplication delivered a change recently, so it's clearly working: skip the slow
            # mss double-check (a ~30 ms stall that would make censor boxes following video stutter).
            self._next_resync = now + RESYNC_S
        if self._last is None or now >= self._next_resync:
            # Start image, and a periodic double-check that duplication isn't missing changes.
            self._next_resync = now + RESYNC_S
            for _ in range(5):  # drop anything queued; mss is newer anyway
                if self._acquire(0) is None:
                    break
            return self._grab_mss()
        frame = self._acquire(0)
        if self._last is None or self._dup is None:
            # Duplication was just reconnected (start image cleared) or given up: use mss now.
            return self._grab_mss()
        if frame is None:  # nothing on this monitor changed
            self.changed = False
            return self._last
        if frame.color_format != "bgra8" or frame.width != self.monitor["width"]:
            self._fall_back_to_mss("display mode changed")
            return self._grab_mss()
        image = cv2.cvtColor(frame.to_numpy(), cv2.COLOR_BGRA2BGR)
        if not image[::17, ::23].any() and not image.any():
            # All black: an empty first frame after (re)connecting, not a real picture.
            self.changed = False
            return self._last
        self._last = image
        self.changed = True
        self._dup_change = now
        return self._last

    def _acquire(self, timeout_ms: int):
        if self._dup is None:
            return None
        try:
            return self._dup.acquire_frame(timeout_ms)
        except Exception:
            try:  # access is lost on mode changes, UAC prompts, etc.; reconnect once
                self._dup.recreate()
                self._last = None  # take a fresh start image with mss
                return None
            except Exception as e:
                self._fall_back_to_mss(f"duplication lost ({str(e)[:60]})")
                return None

    # --- mss
    def _grab_mss(self) -> np.ndarray:
        bgra = np.asarray(self._sct.grab(self.monitor))
        frame = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        self.changed = self._last is None or not np.array_equal(frame, self._last)
        self._last = frame
        return frame

    def grab(self) -> np.ndarray:
        """Return the monitor as a BGR image (height x width x 3, uint8)."""
        if self._dup is not None:
            return self._grab_dxgi()
        if self._wgc is not None:
            return self._grab_wgc()
        return self._grab_mss()

    def close(self) -> None:
        self._dup = None
        if self._wgc is not None:
            self._wgc.stop()
            self._wgc = None
        self._sct.close()
