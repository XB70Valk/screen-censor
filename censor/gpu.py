"""List the PC's graphics adapters (DXGI) so DirectML can be pointed at the right one.

DirectML's `device_id` is the adapter's position in this list. With several adapters
(e.g. an RTX card + the CPU's built-in Intel graphics + a virtual display adapter)
the default, 0, is not necessarily the fast one.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

DXGI_ADAPTER_FLAG_SOFTWARE = 2


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", wintypes.UINT),
        ("DeviceId", wintypes.UINT),
        ("SubSysId", wintypes.UINT),
        ("Revision", wintypes.UINT),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", _LUID),
        ("Flags", wintypes.UINT),
    ]


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


# IID_IDXGIFactory1 = {770aae78-f26f-4dba-a829-253c83d1b387}
_IID_IDXGIFactory1 = _GUID(0x770AAE78, 0xF26F, 0x4DBA,
                           (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87))


def _method(obj, index, restype, *argtypes):
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])


def list_adapters() -> list[dict]:
    """[{index, name, vram_mb, software}, ...] in DirectML device_id order."""
    factory = ctypes.c_void_p()
    hr = ctypes.windll.dxgi.CreateDXGIFactory1(ctypes.byref(_IID_IDXGIFactory1), ctypes.byref(factory))
    if hr != 0:
        return []
    adapters = []
    try:
        enum_adapters1 = _method(factory, 12, ctypes.HRESULT, wintypes.UINT,
                                 ctypes.POINTER(ctypes.c_void_p))
        i = 0
        while True:
            adapter = ctypes.c_void_p()
            try:
                enum_adapters1(factory, i, ctypes.byref(adapter))
            except OSError:  # DXGI_ERROR_NOT_FOUND: no more adapters
                break
            desc = _DXGI_ADAPTER_DESC1()
            _method(adapter, 10, ctypes.HRESULT, ctypes.POINTER(_DXGI_ADAPTER_DESC1))(
                adapter, ctypes.byref(desc))
            _method(adapter, 2, wintypes.ULONG)(adapter)  # Release
            adapters.append({
                "index": i,
                "name": desc.Description,
                "vram_mb": desc.DedicatedVideoMemory // (1024 * 1024),
                "software": bool(desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE),
            })
            i += 1
    finally:
        _method(factory, 2, wintypes.ULONG)(factory)  # Release
    return adapters


def pick_adapter(setting) -> tuple[int, str]:
    """setting "auto" = the hardware adapter with the most video memory; or an index."""
    adapters = list_adapters()
    if setting != "auto":
        index = int(setting)
        name = next((a["name"] for a in adapters if a["index"] == index), "?")
        return index, name
    hardware = [a for a in adapters if not a["software"]]
    if not hardware:
        return 0, "default"
    best = max(hardware, key=lambda a: a["vram_mb"])
    return best["index"], best["name"]


if __name__ == "__main__":
    for a in list_adapters():
        print(f"{a['index']}: {a['name']}  {a['vram_mb']} MB VRAM{'  (software)' if a['software'] else ''}")
    print("auto picks:", pick_adapter("auto"))
