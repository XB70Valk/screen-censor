"""Screen capture, one Grabber per thread.

Four methods, tried in this order:
  * DXGI Desktop Duplication with the picture converted on the graphics card (gpu_capture.py): a
    thread that Windows wakes for every new frame, so a change is noticed at once (Grabber.wait).
  * The same duplication through the windows-capture package, asked again and again whether
    anything changed, and converted on the processor.
    On HDR monitors duplication gives 16-bit linear colour, which is turned into 8-bit at the
    monitor's SDR brightness (see "HDR monitors" below). ~8 ms per changed frame.
  * Windows Graphics Capture ("wgc", windows-capture): Windows hands over a new frame on its own
    thread whenever the screen changes, in 8-bit colour. ~0.5 ms per frame. Used when duplication
    can't open a monitor.
  * mss (GDI BitBlt): slow (15-35 ms per screen on this PC, and grabs from several threads wait
    for each other), but works everywhere. The fallback when the others fail.

All of them leave our overlay out of the image because it sets WDA_EXCLUDEFROMCAPTURE.
After grab(), `changed` says whether the screen differs from the previous grab.

Duplication quirk: a new session's first frame can be all black (Windows only sends a real
image once something changes), so the starting image always comes from mss, all-black
duplication frames are ignored, and every RESYNC_S seconds without a reported change an mss grab
double-checks that duplication hasn't silently stopped reporting changes.

HDR monitors: our overlay is ordinary 8-bit (SDR) content, which Windows shows with white at the
monitor's "SDR content brightness". So the picture we censor from must be 8-bit on that same
scale. Windows' own 8-bit captures (graphics capture, mss) get this wrong for areas an app draws
in HDR (videos and images in Chrome, for example): they come out up to 4x too bright, and so did
the censor patches over them. Instead we take duplication's 16-bit linear picture, divide by the
SDR white level and encode it as sRGB, so a patch matches the screen (only HDR highlights brighter
than SDR white are clipped).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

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


# --- HDR monitors

class _DevMode(ctypes.Structure):  # DEVMODEW, as far as the refresh rate
    _fields_ = [("a", ctypes.c_byte * 68), ("size", ctypes.c_ushort), ("b", ctypes.c_byte * 114),
                ("hz", ctypes.c_uint), ("c", ctypes.c_byte * 32)]


def refresh_hz(monitor: dict) -> float:
    """How many times a second this monitor redraws (60 if Windows won't say)."""
    class Info(ctypes.Structure):  # MONITORINFOEXW
        _fields_ = [("size", ctypes.c_uint), ("rects", ctypes.c_long * 8), ("flags", ctypes.c_uint),
                    ("name", ctypes.c_wchar * 32)]
    try:
        u, at = ctypes.WinDLL("user32"), ctypes.wintypes.POINT(monitor["left"] + 1, monitor["top"] + 1)
        u.MonitorFromPoint.restype, u.MonitorFromPoint.argtypes = ctypes.c_void_p, (ctypes.wintypes.POINT, ctypes.c_uint)
        info, mode = Info(ctypes.sizeof(Info)), _DevMode()
        mode.size = ctypes.sizeof(mode)
        if (u.GetMonitorInfoW(ctypes.c_void_p(u.MonitorFromPoint(at, 2)), ctypes.byref(info))
                and u.EnumDisplaySettingsW(info.name, -1, ctypes.byref(mode)) and 20 <= mode.hz <= 1000):
            return float(mode.hz)
    except Exception:
        pass
    return 60.0


class _LUID(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_int32)]


class _PathInfo(ctypes.Structure):  # DISPLAYCONFIG_PATH_INFO (72 bytes)
    _fields_ = [("src_adapter", _LUID), ("src_id", ctypes.c_uint32), ("src_mode", ctypes.c_uint32),
                ("src_flags", ctypes.c_uint32),
                ("tgt_adapter", _LUID), ("tgt_id", ctypes.c_uint32), ("tgt_mode", ctypes.c_uint32),
                ("tgt_rest", ctypes.c_uint32 * 8), ("flags", ctypes.c_uint32)]


class _ModeInfo(ctypes.Structure):  # DISPLAYCONFIG_MODE_INFO (64 bytes); the source mode in `mode`
    _fields_ = [("type", ctypes.c_uint32), ("id", ctypes.c_uint32), ("adapter", _LUID),
                ("mode", ctypes.c_uint32 * 12)]


class _SdrWhite(ctypes.Structure):  # DISPLAYCONFIG_SDR_WHITE_LEVEL
    _fields_ = [("type", ctypes.c_int32), ("size", ctypes.c_uint32), ("adapter", _LUID),
                ("id", ctypes.c_uint32), ("level", ctypes.c_uint32)]


def sdr_white(left: int, top: int) -> float | None:
    """The SDR white level of the monitor whose top-left corner is (left, top), in scRGB units
    (1.0 = 80 nits; Windows' "SDR content brightness" slider), or None if Windows won't say."""
    try:
        user32 = ctypes.windll.user32
        n_paths, n_modes = ctypes.c_uint32(), ctypes.c_uint32()
        QDC_ONLY_ACTIVE_PATHS = 2
        if user32.GetDisplayConfigBufferSizes(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths),
                                              ctypes.byref(n_modes)):
            return None
        paths, modes = (_PathInfo * n_paths.value)(), (_ModeInfo * n_modes.value)()
        if user32.QueryDisplayConfig(QDC_ONLY_ACTIVE_PATHS, ctypes.byref(n_paths), paths,
                                     ctypes.byref(n_modes), modes, None):
            return None
        for p in paths[:n_paths.value]:
            if p.src_mode >= n_modes.value or modes[p.src_mode].type != 1:  # 1 = source mode
                continue
            m = modes[p.src_mode].mode  # width, height, pixelFormat, position.x, position.y
            if (ctypes.c_int32(m[3]).value, ctypes.c_int32(m[4]).value) != (left, top):
                continue
            q = _SdrWhite(11, ctypes.sizeof(_SdrWhite), p.tgt_adapter, p.tgt_id, 0)  # GET_SDR_WHITE_LEVEL
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(q)) or not q.level:
                return None
            return q.level / 1000.0
    except Exception:
        pass
    return None


def _hdr_lut(white: float) -> np.ndarray:
    """8-bit sRGB for every 16-bit float bit pattern, with `white` (scRGB) as full white."""
    with np.errstate(invalid="ignore", divide="ignore", over="ignore"):
        x = np.arange(65536, dtype=np.uint16).view(np.float16).astype(np.float32) / white
    x = np.clip(np.nan_to_num(x, nan=0.0, posinf=1.0, neginf=0.0), 0.0, 1.0)
    s = np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1 / 2.4) - 0.055)
    return np.round(s * 255).astype(np.uint8)


_HDR_THREADS = max(1, min(8, (os.cpu_count() or 4) // 2))
_hdr_pool = ThreadPoolExecutor(_HDR_THREADS, "hdr-convert")


def _hdr_to_bgr(rgba16f: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """16-bit float RGBA -> 8-bit BGR through the LUT, in strips on a few threads (numpy's take
    releases the GIL): ~8 ms for 1920x1080 instead of ~16 ms on one."""
    bits = rgba16f.view(np.uint16)
    out = np.empty(bits.shape, np.uint8)
    h, n = bits.shape[0], _HDR_THREADS
    cuts = [h * i // n for i in range(n + 1)]
    list(_hdr_pool.map(lambda i: np.take(lut, bits[cuts[i]:cuts[i + 1]], out=out[cuts[i]:cuts[i + 1]]),
                       range(n)))
    return cv2.cvtColor(out, cv2.COLOR_RGBA2BGR)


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
        method: "auto" (duplication on the graphics card, else through windows-capture, else wgc,
        else mss) or "mss"."""
        self.monitor = {k: monitor[k] for k in ("left", "top", "width", "height")}
        self.index = index
        self.changed = True
        self.note = ""
        self._last: np.ndarray | None = None
        self._dup = None
        self._wgc: _WgcStream | None = None
        self._gpu_seq = 0
        self.when = 0.0          # when the last picture was on screen (time.perf_counter()), if known
        self._to = None          # hand_over()
        self._wgc_seq = 0
        self._gpu = None  # gpu_capture.Stream
        self._sct = mss.MSS()  # always available: start image, resync, fallback
        self._next_resync = 0.0
        self._dup_change = -1e9  # when duplication last reported a changed frame
        self._hdr_lut: np.ndarray | None = None  # set on HDR monitors (16-bit duplication)
        self._white = 0.0
        if method == "auto" and index is not None:
            self._start_gpu()
            if self._gpu is None:
                self._start_polled()
        if self._gpu is None:
            self._name_method()

    def _start_polled(self) -> None:
        self._start_duplication()
        if self._dup is None:  # duplication can't open this output
            self._start_wgc()

    def _name_method(self) -> None:
        self.method = ("dxgi-hdr" if self._hdr_lut is not None else "dxgi") if self._dup is not None \
            else "wgc" if self._wgc is not None else "mss"

    # --- duplication converted on the graphics card
    def _start_gpu(self) -> None:
        try:
            from .gpu_capture import Stream
            m = self.monitor
            stream = Stream(m, lambda: sdr_white(m["left"], m["top"]), self._grab_slow, f"monitor {self.index} capture")
        except Exception as e:
            self.note += f"graphics-card capture unavailable: {str(e)[:80]}; "
            return
        if not stream.wait_first(2.0) or stream.closed:
            stream.stop()
            self.note += f"graphics-card capture gave no picture{': ' + stream.error if stream.error else ''}; "
            return
        self._gpu, self.method = stream, "dxgi-hdr" if stream.hdr else "dxgi"
        stream.on_picture = self._to
        self.note = "converted on the graphics card"

    def _grab_slow(self) -> np.ndarray:
        """mss, on whichever thread asks (its handles belong to the thread that made them)."""
        with mss.MSS() as sct:
            return cv2.cvtColor(np.asarray(sct.grab(self.monitor)), cv2.COLOR_BGRA2BGR)

    def _grab_gpu(self) -> np.ndarray:
        stream = self._gpu
        frame, seq = stream.latest()
        if stream.closed:
            print(f"[capture] monitor {self.index}: {stream.error or 'graphics-card capture stopped'}; "
                  "switching to the slower way")
            stream.stop()
            self._gpu, self.when = None, 0.0
            self._start_polled()
            self._name_method()
            return self.grab()
        self.changed = seq != self._gpu_seq
        self._gpu_seq, self._last, self.when = seq, frame, stream.when.get(seq, 0.0)
        return frame

    def hand_over(self, to) -> None:
        """Call to(gpu_capture.Picture) with every new picture from now on (None: stop), if the
        capture runs on the graphics card."""
        self._to = to
        if self._gpu is not None:
            self._gpu.on_picture = to

    def wait(self, seconds: float, wake: threading.Event, frames: bool = True) -> None:
        """Until `wake` is set, `seconds` have passed or (frames) the screen changed."""
        stream = self._gpu
        if stream is not None:
            stream.on_change = wake if frames else None
            if frames and stream.latest()[1] != self._gpu_seq:
                return  # changed since the last grab
        wake.wait(seconds)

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
            elif (frame.width, frame.height) != (self.monitor["width"], self.monitor["height"]):
                self.note = f"duplication size {frame.width}x{frame.height} doesn't match"
            elif frame.color_format == "rgba16f":
                if not self._set_white():
                    self.note = "HDR monitor, but Windows didn't give its SDR brightness"
                    return
                image = _hdr_to_bgr(frame.to_numpy(), self._hdr_lut)
                self._dup = dup
                # duplication's first frame is the whole screen; if it's black, the first grab
                # restarts duplication for a real one
                self._last = image if image[::17, ::23].any() else None
                self._next_resync = time.monotonic() + RESYNC_S
                self.note = f"HDR monitor, SDR white {self._white * 80:.0f} nits"
            elif frame.color_format != "bgra8":
                self.note = f"duplication colour format {frame.color_format} not supported"
            else:
                self._dup = dup
                self._last = None  # the first grab takes the real starting image with mss
        except Exception as e:
            self.note = f"duplication unavailable: {str(e)[:80]}"

    def _set_white(self) -> bool:
        """(Re)read the HDR monitor's SDR white level; rebuild the colour table if it changed."""
        white = sdr_white(self.monitor["left"], self.monitor["top"])
        if not white:
            return self._hdr_lut is not None  # keep the last known level
        if abs(white - self._white) > 1e-3:
            self._white, self._hdr_lut = white, _hdr_lut(white)
        return True

    def _hdr_resync(self) -> np.ndarray:
        """HDR monitors' start image and double-check: mss would bring back the too-bright
        picture, so restart duplication instead (~30 ms); its first frame is the whole screen."""
        self._set_white()
        frame = None
        try:
            self._dup.recreate()
            for _ in range(10):
                frame = self._dup.acquire_frame(20)
                if frame is not None:
                    break
        except Exception as e:
            self._fall_back_to_mss(f"duplication lost ({str(e)[:60]})")
            return self._grab_mss()
        if frame is None:
            if self._last is not None:
                self.changed = False
                return self._last
            self._fall_back_to_mss("duplication gave no frame")
            return self._grab_mss()
        if frame.color_format != "rgba16f" or frame.width != self.monitor["width"]:
            self._fall_back_to_mss("display mode changed")
            return self._grab_mss()
        image = _hdr_to_bgr(frame.to_numpy(), self._hdr_lut)
        if not image[::17, ::23].any() and not image.any() and self._last is not None:
            self.changed = False  # an empty first frame, not a real picture
            return self._last
        self.changed = self._last is None or not np.array_equal(image, self._last)
        self._last = image
        return image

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
            if self._hdr_lut is not None:
                return self._hdr_resync()
            for _ in range(5):  # drop anything queued; mss is newer anyway
                if self._acquire(0) is None:
                    break
            return self._grab_mss()
        frame = self._acquire(0)
        if self._last is None or self._dup is None:
            # Duplication was just reconnected (start image cleared) or given up: use mss now.
            if self._dup is not None and self._hdr_lut is not None:
                return self._hdr_resync()
            return self._grab_mss()
        if frame is None:  # nothing on this monitor changed
            self.changed = False
            return self._last
        want = "rgba16f" if self._hdr_lut is not None else "bgra8"
        if frame.color_format != want or frame.width != self.monitor["width"]:
            self._fall_back_to_mss("display mode changed")
            return self._grab_mss()
        if self._hdr_lut is not None:
            image = _hdr_to_bgr(frame.to_numpy(), self._hdr_lut)
        else:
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
        if self._gpu is not None:
            return self._grab_gpu()
        if self._dup is not None:
            return self._grab_dxgi()
        if self._wgc is not None:
            return self._grab_wgc()
        return self._grab_mss()

    def close(self) -> None:
        self._dup = None
        if self._gpu is not None:
            self._gpu.stop()
            self._gpu = None
        if self._wgc is not None:
            self._wgc.stop()
            self._wgc = None
        self._sct.close()
