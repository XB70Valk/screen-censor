"""Desktop duplication on the graphics card (Direct3D 11 through ctypes: nothing to compile).

capture.py's older way asks 120 times a second whether the screen changed, then converts the whole
picture on the processor (~3 ms, ~10 ms in HDR). Here a thread per monitor sleeps inside Windows
until a new frame is presented (woken ~0.1 ms after it), a compute shader turns it into the 8-bit
BGR picture the rest of the app works on - HDR included - and only that comes back from the card.

The same shader can also leave the picture on the card, in a texture other devices can open
(SharedPicture): that's what gpu_draw.py makes the mosaics from.

Stream has the same face as capture._WgcStream (latest / closed / error / stop), so the Grabber can
fall back to the older ways whenever this can't open a monitor or stops working.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import NamedTuple

import numpy as np

from .d3d import (BGRA8 as _BGRA8, HR as _HR, IID_DXGI_RESOURCE, IID_KEYED_MUTEX, IID_OUTPUT5,
                  IID_TEXTURE2D as _IID_TEXTURE2D, KEYED_MUTEX, RGBA8, RGBA16F as _RGBA16F, SRV, U32 as _U32, UAV,
                  VP as _VP, BufView, Device, Mapped as _Mapped, TexDesc as _Tex, ask, check as _check,
                  release as _release)
from .gpu import _method

_WAIT_TIMEOUT = 0x887A0027


def _ticks() -> int:
    n = ctypes.c_longlong()
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(n))
    return n.value


_TICKS = _ticks()  # performance-counter ticks a second (time.perf_counter() counts the same ticks)


class Picture(NamedTuple):
    """A picture of the screen, for gpu_draw.py."""
    image: np.ndarray                      # BGR
    shared: "SharedPicture | None" = None  # the same on the graphics card, if it is
    when: float = 0.0                      # when it was on screen (time.perf_counter())
    number: int = 0                        # SharedPicture.number then: another one, it's written over

MIN_GAP_S = 1 / 120   # at most this often: a 240 Hz video needn't be converted 240 times a second
QUIET_S = 2.0         # no change for this long: double-check that none was missed
KEEP = 16             # pictures kept for reuse (scans, tracking and drawing hold on to a few)
SHARED = 4            # pictures on the card at a time: the newest, and room to write the next

# 4 pixels -> 12 bytes of B, G, R. HDR: linear colour / the monitor's SDR white, encoded as sRGB
# (the same sums as capture._hdr_lut).
_HLSL = """
Texture2D<float4> src : register(t0);
RWByteAddressBuffer dst : register(u0);
RWTexture2D<unorm float4> kept : register(u1);
cbuffer C : register(b0) { uint W; uint COLS; float WHITE; uint HDR; };
uint3 px(uint x, uint y) {
  float3 c = src.Load(int3(min(x, W - 1), y, 0)).rgb;
  if (HDR) {
    c = saturate(c / WHITE);
    c = lerp(1.055 * pow(max(c, 1e-6), 1 / 2.4) - 0.055, c * 12.92, step(c, 0.0031308));
  }
  return uint3(round(saturate(c) * 255));
}
[numthreads(8, 8, 1)]
void main(uint3 id : SV_DispatchThreadID) {
  if (id.x >= COLS) return;
  uint x = id.x * 4;
  uint3 a = px(x, id.y), b = px(x + 1, id.y), c = px(x + 2, id.y), d = px(x + 3, id.y);
  kept[uint2(x, id.y)] = float4(a / 255.0, 1); kept[uint2(x + 1, id.y)] = float4(b / 255.0, 1);
  kept[uint2(x + 2, id.y)] = float4(c / 255.0, 1); kept[uint2(x + 3, id.y)] = float4(d / 255.0, 1);
  dst.Store3((id.y * COLS + id.x) * 12, uint3(a.b | (a.g << 8) | (a.r << 16) | (b.b << 24),
                                             b.g | (b.r << 8) | (c.b << 16) | (c.g << 24),
                                             c.r | (d.b << 8) | (d.g << 16) | (d.r << 24)));
}
"""


class _FrameInfo(ctypes.Structure):
    _fields_ = [("present", ctypes.c_longlong), ("mouse", ctypes.c_longlong), ("frames", _U32),
                ("coalesced", wintypes.BOOL), ("masked", wintypes.BOOL), ("px", ctypes.c_long),
                ("py", ctypes.c_long), ("visible", wintypes.BOOL), ("meta", _U32), ("shape", _U32)]


class SharedPicture:
    """A picture on the graphics card that another device can open (by handle). Whoever uses it takes
    turns through its keyed mutex, key 0."""

    def __init__(self, screen: "Screen"):
        tex = screen.texture(screen.w, screen.h, RGBA8, SRV | UAV, misc=KEYED_MUTEX)
        self.view = screen.view(tex, UAV)
        self.turns = screen.made(ask(tex, IID_KEYED_MUTEX, "IDXGIKeyedMutex"))
        res, handle = ask(tex, IID_DXGI_RESOURCE, "IDXGIResource"), _VP()
        try:
            _check(_method(res, 8, _HR, _VP)(res, ctypes.byref(handle)), "GetSharedHandle")
        finally:
            _release(res)
        self.handle = handle.value
        self.number = 0  # goes up with every picture written to it (read and written in one's turn)


class Screen(Device):
    """One monitor's duplication and the shader that converts its frames. Used by one thread."""

    def __init__(self, left: int, top: int, width: int, height: int):
        self.w, self.h = width, height
        self.cols = -(-width // 4)
        self.size = self.cols * 12 * height
        self.hdr = False
        self._dup = self._src = self._srv = None
        self._src_fmt = 0
        self._shared: list[SharedPicture] = []
        self._last_shared = 0
        self.share = False                        # whether convert() leaves its picture on the card too
        self.shared: SharedPicture | None = None  # the last one it left there
        super().__init__(left, top)
        try:
            if self.rotation > 1:
                raise OSError("rotated monitor")
            self._output5 = self.made(ask(self.output, IID_OUTPUT5, "IDXGIOutput5"))
            self._make_shader()
            self.duplicate()
        except Exception:
            self.close()
            raise

    def _make_shader(self) -> None:
        self._shader = self.shader(_HLSL)
        self._out = self.buffer(self.size, bind=0x80, misc=0x20)       # written by the shader (raw)
        self._stage = self.buffer(self.size, usage=3, cpu=0x20000)     # read by the processor
        self._const = self.buffer(16, bind=0x4)
        self._uav = self.view(self._out, 0x80, BufView(39, 1, 0, self.size // 4, 1))  # raw

    def duplicate(self) -> None:
        """(Re)start duplication: needed after a mode change, an HDR switch or a UAC prompt."""
        _release(self._dup)
        self._dup = None
        dup = _VP()
        formats = (_U32 * 2)(_RGBA16F, _BGRA8)  # whichever the desktop is in: 16-bit when HDR is on
        _check(_method(self._output5, 26, _HR, _VP, _U32, _U32, _VP, _VP)(
            self._output5, self.dev, 0, 2, formats, ctypes.byref(dup)), "DuplicateOutput1")
        self._dup = dup

    def acquire(self, timeout_ms: int) -> int | None:
        """Wait inside Windows for the next frame and copy it (on the card). Its present time
        (QueryPerformanceCounter), 0 if only the mouse moved, or None if nothing came."""
        info, res = _FrameInfo(), _VP()
        hr = _method(self._dup, 8, _HR, wintypes.UINT, _VP, _VP)(self._dup, timeout_ms, ctypes.byref(info),
                                                                 ctypes.byref(res)) & 0xFFFFFFFF
        if hr == _WAIT_TIMEOUT:
            return None
        _check(hr, "AcquireNextFrame")
        try:
            if info.present:
                self._take(res)
        finally:
            _release(res)
            _method(self._dup, 14, _HR)(self._dup)
        return info.present

    def _take(self, res) -> None:
        tex = _VP()
        _check(_method(res, 0, _HR, _VP, _VP)(res, ctypes.byref(_IID_TEXTURE2D), ctypes.byref(tex)), "ID3D11Texture2D")
        try:
            d = _Tex()
            _method(tex, 10, None, _VP)(tex, ctypes.byref(d))
            if (d.w, d.h) != (self.w, self.h) or d.fmt not in (_BGRA8, _RGBA16F):
                raise OSError(f"the screen is now {d.w}x{d.h}, format {d.fmt}")
            if d.fmt != self._src_fmt:
                self._make_source(d.fmt)
            _method(self.ctx, 47, None, _VP, _VP)(self.ctx, self._src, tex)  # CopyResource
        finally:
            _release(tex)

    def _make_source(self, fmt: int) -> None:
        _release(self._srv), _release(self._src)
        self._srv = self._src = None
        src, srv = _VP(), _VP()
        d = _Tex(self.w, self.h, 1, 1, fmt, 1, 0, 0, 0x8, 0, 0)
        _check(_method(self.dev, 5, _HR, _VP, _VP, _VP)(self.dev, ctypes.byref(d), None, ctypes.byref(src)),
               "CreateTexture2D")
        self._src = src
        _check(_method(self.dev, 7, _HR, _VP, _VP, _VP)(self.dev, src, None, ctypes.byref(srv)),
               "CreateShaderResourceView")
        self._srv, self._src_fmt, self.hdr = srv, fmt, fmt == _RGBA16F

    def _free(self) -> SharedPicture | None:
        """The next shared picture to write to, taken (None: all in use)."""
        while len(self._shared) < SHARED:
            self._shared.append(SharedPicture(self))
        for k in range(1, SHARED):  # not the last one: it may be about to be drawn from
            i = (self._last_shared + k) % SHARED
            turns = self._shared[i].turns
            if _method(turns, 8, _HR, ctypes.c_uint64, _U32)(turns, 0, 0) == 0:
                self._last_shared = i
                return self._shared[i]
        return None

    def convert(self, white: float, out: np.ndarray) -> None:
        """The frame acquire() took, as BGR bytes in `out` (self.size bytes, self.cols * 12 a row),
        and with self.share also on the card (self.shared; None: no room)."""
        c, none = self.ctx, (_VP * 2)()
        shared = self.shared = self._free() if self.share else None
        if shared:
            shared.number += 1
        const = (ctypes.c_ubyte * 16).from_buffer_copy(
            np.array([self.w, self.cols], np.uint32).tobytes() + np.float32(white).tobytes()
            + np.uint32(self.hdr).tobytes())
        _method(c, 48, None, _VP, _U32, _VP, _VP, _U32, _U32)(c, self._const, 0, None, const, 0, 0)
        _method(c, 69, None, _VP, _VP, _U32)(c, self._shader, None, 0)
        _method(c, 67, None, _U32, _U32, _VP)(c, 0, 1, (_VP * 1)(self._srv))
        _method(c, 68, None, _U32, _U32, _VP, _VP)(c, 0, 2, (_VP * 2)(self._uav, shared.view if shared else None), None)
        _method(c, 71, None, _U32, _U32, _VP)(c, 0, 1, (_VP * 1)(self._const))
        _method(c, 41, None, _U32, _U32, _U32)(c, -(-self.cols // 8), -(-self.h // 8), 1)  # Dispatch
        _method(c, 68, None, _U32, _U32, _VP, _VP)(c, 0, 2, none, None)
        _method(c, 67, None, _U32, _U32, _VP)(c, 0, 1, none)
        if shared:
            _method(shared.turns, 9, _HR, ctypes.c_uint64)(shared.turns, 0)
        _method(c, 47, None, _VP, _VP)(c, self._stage, self._out)
        m = _Mapped()
        _check(_method(c, 14, _HR, _VP, _U32, _U32, _U32, _VP)(c, self._stage, 0, 1, 0, ctypes.byref(m)), "Map")
        try:
            ctypes.memmove(out.ctypes.data, m.p, self.size)
        finally:
            _method(c, 15, None, _VP, _U32)(c, self._stage, 0)

    def close(self) -> None:
        for obj in (self._dup, self._srv, self._src):
            _release(obj)
        self._dup = self._srv = self._src = None
        super().close()


class Stream(threading.Thread):
    """The newest picture of one monitor, kept up to date by its own thread. on_change: an Event to
    set whenever there's a new one (None: don't), see Grabber.wait."""

    def __init__(self, monitor: dict, white, grab_slow, name: str = "capture"):
        """white(): the monitor's SDR white level (capture.sdr_white). grab_slow(): the screen the
        slow, always-working way (mss), as BGR - for SDR monitors' start image and double-checks."""
        super().__init__(daemon=True, name=name)
        self.mon, self._white, self._grab_slow = monitor, white, grab_slow
        self.closed, self.error = False, ""
        self.on_change: threading.Event | None = None
        # called with every new picture (gpu_draw.Picture), on the thread it came in on
        self.on_picture = None
        self.when: dict[int, float] = {}  # the last pictures' numbers -> when each was presented (s)
        self.hdr = False
        self.presented = 0           # when Windows presented the newest picture (performance counter)
        self._latest: tuple = (None, 0)
        self._lock = threading.Lock()  # one publisher at a time (this thread or its double-check)
        self._pool: list[np.ndarray] = []
        self._stopping = False
        self._ready = threading.Event()
        self._recheck: threading.Thread | None = None
        self._redo = False
        self.start()

    # --- for the Grabber
    def latest(self) -> tuple[np.ndarray | None, int]:
        return self._latest

    def wait_first(self, seconds: float) -> bool:
        self._ready.wait(seconds)
        return self._latest[0] is not None

    def stop(self) -> None:
        self._stopping = True
        if threading.current_thread() is not self:
            self.join(2.0)

    # --- the thread
    def _publish(self, image: np.ndarray, presented: int = 0, only_after: tuple | None = None, shared=None) -> bool:
        """only_after: don't, if something newer than this came in meanwhile."""
        when = presented / _TICKS if presented else time.perf_counter()
        with self._lock:
            if only_after is not None and self._latest is not only_after:
                return False
            self.presented = presented
            number = self._latest[1] + 1
            self.when[number] = when
            self.when.pop(number - 32, None)
            self._latest = (image, number)
        self._ready.set()
        event = self.on_change
        if event is not None:
            event.set()
        tell = self.on_picture
        if tell is not None:
            tell(Picture(image, shared, when, shared.number if shared else 0))
        return True

    def _buffer(self, size: int) -> np.ndarray:
        """Memory nothing holds on to any more (a picture and every cut-out of it refer to it)."""
        for buf in self._pool:
            if buf.size == size and sys.getrefcount(buf) <= 3:  # the pool, buf, getrefcount's own
                return buf
        buf = np.empty(size, np.uint8)
        if len(self._pool) < KEEP:
            self._pool.append(buf)
        return buf

    def run(self) -> None:
        screen = None
        try:
            m = self.mon
            screen = Screen(m["left"], m["top"], m["width"], m["height"])
            self._loop(screen)
        except Exception as e:
            self.error = str(e)[:120]
        finally:
            if screen is not None:
                screen.close()
            self.closed = True
            self._ready.set()
            event = self.on_change
            if event is not None:
                event.set()  # the Grabber falls back at once

    def _loop(self, screen: Screen) -> None:
        white = self._white() or 0.0
        first, last_frame, empty = True, time.monotonic(), 0
        checked = last_frame
        while not self._stopping:
            if self._redo:  # a change was missed (the double-check found it): start over
                self._redo, first = False, True
                self._reconnect(screen)
            try:
                presented = screen.acquire(100)
            except OSError:  # a mode change, HDR switched, a UAC prompt, ...
                self._reconnect(screen)
                first = True
                continue
            now = time.monotonic()
            if not presented:  # nothing, or only the mouse
                if now - max(last_frame, checked) >= QUIET_S:
                    checked = now
                    white = self._white() or white
                    if screen.hdr:
                        self._redo = True  # its first frame is the whole screen as it is now
                    elif self._recheck is None or not self._recheck.is_alive():
                        self._recheck = threading.Thread(target=self._double_check, daemon=True,
                                                         name=f"{self.name} check")
                        self._recheck.start()
                continue
            if screen.hdr and (first or not white):
                white = self._white() or white
                if not white:
                    raise OSError("HDR monitor, but Windows didn't give its SDR brightness")
            self.hdr = screen.hdr
            raw = self._buffer(screen.size)
            screen.share = self.on_picture is not None
            screen.convert(white or 1.0, raw)
            image = raw.reshape(screen.h, screen.cols * 12)[:, :screen.w * 3].reshape(screen.h, screen.w, 3)
            blank = not image[::17, ::23].any() and not image.any()
            last = self._latest[0]
            if blank and first:  # a new duplication's empty first frame, not a real picture
                if last is None and screen.hdr and empty < 3:
                    empty, self._redo = empty + 1, True  # another try gives a real one
                    continue
                image = None if last is not None else image if screen.hdr else self._grab_slow()
            elif first and last is not None and np.array_equal(image, last):
                image = None     # reconnected, and nothing had changed
            if not (blank and image is None):
                first = False
            if image is not None:
                self._publish(image, presented, shared=screen.shared if image.base is not None else None)
            last_frame = now
            spare = MIN_GAP_S - (time.monotonic() - now)
            if spare > 0:
                time.sleep(spare)

    def _reconnect(self, screen: Screen) -> None:
        for attempt in range(20):  # a UAC prompt or mode change can take a moment
            try:
                return screen.duplicate()
            except OSError:
                if attempt == 19 or self._stopping:
                    raise
                time.sleep(0.05)

    def _double_check(self) -> None:
        """After a quiet spell: does the screen really still look like the newest picture? In its
        own thread, since the slow way takes ~30 ms and a change could come meanwhile."""
        try:
            before = self._latest
            now = self._grab_slow()
        except Exception:
            return
        if before[0] is not None and not np.array_equal(now, before[0]) and self._publish(now, only_after=before):
            self._redo = True
