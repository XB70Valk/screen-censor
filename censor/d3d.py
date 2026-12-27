"""The Direct3D 11 the capture (gpu_capture.py) and the drawing (gpu_draw.py) share, through ctypes:
nothing to compile or install. Device is one Direct3D device on the graphics card that drives a
given monitor; everything made with it is released in close()."""
from __future__ import annotations

import ctypes
import functools
from ctypes import wintypes

from .gpu import _GUID, _IID_IDXGIFactory1, _method

VP, U32, HR = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_long
BGRA8, RGBA8, RGBA16F, R8 = 87, 28, 10, 61            # DXGI formats (all UNORM but the 16F)
SRV, RTV, UAV, CONSTANT = 0x8, 0x20, 0x80, 0x4        # bind flags
KEYED_MUTEX = 0x100                                   # shared between devices, taken in turns


def guid(text: str) -> _GUID:
    a, b, c, d, e = text.split("-")
    return _GUID(int(a, 16), int(b, 16), int(c, 16), (ctypes.c_ubyte * 8)(*bytes.fromhex(d + e)))


IID_TEXTURE2D = guid("6F15AAF2-D208-4E89-9AB4-489535D34F9C")
IID_OUTPUT5 = guid("80A07424-AB52-42EB-833C-0C42FD282D98")
IID_DXGI_DEVICE = guid("54EC77FA-1377-44E6-8C32-88FD5F44C84C")
IID_DXGI_RESOURCE = guid("035F3AB4-482E-4E50-B41F-8A7F8BD8960B")
IID_KEYED_MUTEX = guid("9D8E1289-D7B3-465F-8126-250E349AF85D")
IID_FACTORY2 = guid("50C83A1C-E072-4C48-87B0-3630FA36A6D0")


class TexDesc(ctypes.Structure):
    _fields_ = [(n, U32) for n in ("w", "h", "mips", "arr", "fmt", "sc", "sq", "usage", "bind", "cpu", "misc")]


class BufDesc(ctypes.Structure):
    _fields_ = [(n, U32) for n in ("size", "usage", "bind", "cpu", "misc", "stride")]


class BufView(ctypes.Structure):  # a shader-resource or unordered-access view of a buffer
    _fields_ = [(n, U32) for n in ("fmt", "dim", "first", "num", "flags", "unused")]


class Mapped(ctypes.Structure):
    _fields_ = [("p", VP), ("row", U32), ("depth", U32)]


class OutDesc(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar * 32), ("rc", wintypes.RECT), ("attached", wintypes.BOOL),
                ("rotation", U32), ("monitor", wintypes.HMONITOR)]


def check(hr: int, what: str) -> None:
    if hr & 0x80000000:
        raise OSError(f"{what} failed ({hr & 0xFFFFFFFF:08x})")


def release(obj) -> None:
    if obj:
        _method(obj, 2, wintypes.ULONG)(obj)


def ask(obj, iid: _GUID, what: str) -> VP:
    """obj's other interface (QueryInterface); release it."""
    out = VP()
    check(_method(obj, 0, HR, VP, VP)(obj, ctypes.byref(iid), ctypes.byref(out)), what)
    return out


def quick(obj, index: int, restype, *argtypes):
    """One of obj's methods, looked up once, for calls that only queue work. Python's lock is kept
    during the call: giving it up and waiting to get it back costs far more than the call does, and
    up to 5 ms when another thread is busy."""
    table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(VP))).contents
    return functools.partial(ctypes.PYFUNCTYPE(restype, VP, *argtypes)(table[index]), obj)


@functools.lru_cache(maxsize=None)
def _compiled(source: str, entry: str, kind: str) -> bytes:
    """A shader's code for the card (compiling takes most of the time opening a device does, and
    every monitor uses the same ones)."""
    code, err = VP(), VP()
    src = source.encode()
    hr = ctypes.WinDLL("d3dcompiler_47").D3DCompile(src, len(src), None, None, None, entry.encode(),
                                                    f"{kind}_5_0".encode(), 1 << 15, 0, ctypes.byref(code),
                                                    ctypes.byref(err))
    why = ctypes.string_at(_method(err, 3, VP)(err)).decode(errors="replace")[:300] if err else ""
    release(err)
    check(hr, f"D3DCompile ({why.strip()})" if why else "D3DCompile")
    out = ctypes.string_at(_method(code, 3, VP)(code), _method(code, 4, ctypes.c_size_t)(code))
    release(code)
    return out


class Device:
    """A Direct3D 11 device on the graphics card that drives the monitor whose top-left corner is
    (left, top). Not for two threads at once."""

    def __init__(self, left: int, top: int):
        self._held: list = []  # every object made, released in close()
        try:
            self._open_device(left, top)
        except Exception:
            Device.close(self)
            raise

    def made(self, obj):
        self._held.append(obj)
        return obj

    def let_go(self, obj) -> None:
        """This one isn't needed any more."""
        self._held = [o for o in self._held if o is not obj]
        release(obj)

    def close(self) -> None:
        if self._held:  # let go of what's bound, and do it now rather than some time later
            _method(self.ctx, 110, None)(self.ctx)  # ClearState
            _method(self.ctx, 111, None)(self.ctx)  # Flush
        for obj in reversed(self._held):
            release(obj)
        self._held = []

    def _open_device(self, left: int, top: int) -> None:
        self.factory = VP()
        check(ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(_IID_IDXGIFactory1), ctypes.byref(self.factory)),
              "CreateDXGIFactory1")
        self.made(self.factory)
        found = None
        i = 0
        while found is None:
            adapter = VP()
            if _method(self.factory, 12, HR, wintypes.UINT, VP)(self.factory, i, ctypes.byref(adapter)):
                raise OSError("no graphics card drives this monitor")
            self.made(adapter)
            j = 0
            while True:
                out = VP()
                if _method(adapter, 7, HR, wintypes.UINT, VP)(adapter, j, ctypes.byref(out)):
                    break
                self.made(out)
                d = OutDesc()
                _method(out, 7, HR, VP)(out, ctypes.byref(d))
                if (d.rc.left, d.rc.top) == (left, top):
                    found = adapter, out, d.rotation
                    break
                j += 1
            i += 1
        adapter, self.output, self.rotation = found
        self.dev, self.ctx = VP(), VP()
        level = (U32 * 1)(0xB000)  # Direct3D 11.0
        check(ctypes.WinDLL("d3d11").D3D11CreateDevice(adapter, 0, None, 0x20, level, 1, 7, ctypes.byref(self.dev),
                                                       None, ctypes.byref(self.ctx)), "D3D11CreateDevice")
        self.made(self.dev), self.made(self.ctx)

    def create(self, index: int, what: str, *args) -> VP:
        """One of the device's Create... methods that takes args and gives back one object."""
        out = VP()
        check(_method(self.dev, index, HR, *[VP] * len(args), VP)(self.dev, *args, ctypes.byref(out)), what)
        return self.made(out)

    def buffer(self, size: int, usage=0, bind=0, cpu=0, misc=0, stride=0) -> VP:
        return self.create(3, "CreateBuffer", ctypes.byref(BufDesc(size, usage, bind, cpu, misc, stride)), None)

    def texture(self, w: int, h: int, fmt: int, bind=0, usage=0, cpu=0, misc=0, first=None) -> VP:
        """first: (address, bytes a row) of its starting content."""
        d = TexDesc(w, h, 1, 1, fmt, 1, 0, usage, bind, cpu, misc)
        data = ctypes.byref(Mapped(*first, 0)) if first else None
        return self.create(5, "CreateTexture2D", ctypes.byref(d), data)

    def view(self, resource, kind: int, desc=None) -> VP:
        """A shader-resource (SRV), unordered-access (UAV) or render-target (RTV) view."""
        return self.create({SRV: 7, UAV: 8, RTV: 9}[kind], "a view", resource, ctypes.byref(desc) if desc else None)

    def list_of(self, count: int, stride: int) -> tuple[VP, VP]:
        """(buffer, view) of count records of stride bytes that a shader reads."""
        buf = self.buffer(count * stride, bind=SRV, misc=0x40, stride=stride)  # structured
        return buf, self.view(buf, SRV, BufView(0, 1, 0, count))

    def shader(self, source: str, entry: str = "main", kind: str = "cs") -> VP:
        """A compiled compute ("cs"), vertex ("vs") or pixel ("ps") shader."""
        out, code = VP(), _compiled(source, entry, kind)
        index = {"cs": 18, "vs": 12, "ps": 15}[kind]
        check(_method(self.dev, index, HR, ctypes.c_char_p, ctypes.c_size_t, VP, VP)(
            self.dev, code, len(code), None, ctypes.byref(out)), "a shader")
        return self.made(out)
