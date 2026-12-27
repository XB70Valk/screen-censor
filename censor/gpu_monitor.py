"""Read how busy the graphics card is (0-100 %) for the GPU guard, NOT counting screen-censor itself.

The guard used to read the driver's total (NVML), which includes screen-censor's own detection: on
busy video the censor alone pushed it over the threshold, gaming mode paused detection, the load
fell, gaming mode switched off, detection started again... every minute or two, closing media
players each time. So it now reads Windows' per-process GPU counters (the ones Task Manager's GPU
column shows, any make of card): each engine's load is added up over every process except this
one, and the busiest engine counts, as in Task Manager. Our own share is kept in own_percent.

If those counters can't be read, it falls back to NVML (nvml.dll ships with every NVIDIA driver):
the card's total less what NVML says this process used (drivers that won't say: the total).
~5-15 ms a reading.

    .venv\\Scripts\\python -m censor.gpu_monitor     (prints the GPU load once a second)
"""
from __future__ import annotations

import ctypes
import os
import re
import time
from ctypes import wintypes

_PDH_FMT_DOUBLE, _PDH_FMT_NOCAP100 = 0x00000200, 0x00008000
_PDH_MORE_DATA = 0x800007D2
_ENGINE = re.compile(r"pid_(\d+)_luid_(\w+?)_(\w+?)_phys_(\d+)_eng_(\d+)_engtype_")


class _Utilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _ProcessUse(ctypes.Structure):  # nvmlProcessUtilizationSample_t
    _fields_ = [("pid", ctypes.c_uint), ("time_us", ctypes.c_ulonglong), ("gpu", ctypes.c_uint),
                ("memory", ctypes.c_uint), ("encoder", ctypes.c_uint), ("decoder", ctypes.c_uint)]


class _FmtValue(ctypes.Structure):  # PDH_FMT_COUNTERVALUE with the double member of its union
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


class _FmtItem(ctypes.Structure):  # PDH_FMT_COUNTERVALUE_ITEM_W
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _FmtValue)]


class _EngineCounters:
    """\\GPU Engine(*)\\Utilization Percentage for every process and engine."""

    def __init__(self):
        self._pdh = ctypes.WinDLL("pdh")
        self._query, self._counter = wintypes.HANDLE(), wintypes.HANDLE()
        if self._pdh.PdhOpenQueryW(None, 0, ctypes.byref(self._query)) != 0:
            raise OSError("PdhOpenQuery failed")
        if self._pdh.PdhAddEnglishCounterW(self._query, r"\GPU Engine(*)\Utilization Percentage", 0,
                                           ctypes.byref(self._counter)) != 0:
            raise OSError("no GPU Engine counters")
        self._pdh.PdhCollectQueryData(self._query)  # the first sample only starts the clock

    def read(self) -> list[tuple[str, float]] | None:
        if self._pdh.PdhCollectQueryData(self._query) != 0:
            return None
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        fmt = _PDH_FMT_DOUBLE | _PDH_FMT_NOCAP100
        st = self._pdh.PdhGetFormattedCounterArrayW(self._counter, fmt, ctypes.byref(size),
                                                     ctypes.byref(count), None) & 0xFFFFFFFF
        if st != _PDH_MORE_DATA or not count.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if self._pdh.PdhGetFormattedCounterArrayW(self._counter, fmt, ctypes.byref(size),
                                                  ctypes.byref(count), buf) != 0:
            return None
        items = ctypes.cast(buf, ctypes.POINTER(_FmtItem * count.value)).contents
        return [(it.szName, it.FmtValue.doubleValue) for it in items if it.FmtValue.CStatus in (0, 1)]


class GpuMonitor:
    def __init__(self, exclude_pids: set[int] | None = None):
        self.exclude = set(exclude_pids or {os.getpid()})
        self.own_percent: int | None = None  # screen-censor's own share, at the last reading
        self.error = ""
        self.method = ""
        self._engines = None
        self._nvml = None
        self._handles: list = []
        try:
            self._engines = _EngineCounters()
            self.method = "windows"
            return
        except OSError as e:
            self.error = f"Windows GPU counters unavailable ({e})"
        for path in ("nvml.dll", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32", "nvml.dll"),
                     r"C:\Program Files\NVIDIA Corporation\NVSMI\nvml.dll"):
            try:
                self._nvml = ctypes.CDLL(path)
                break
            except OSError:
                continue
        if self._nvml is None:
            self.error += "; no NVIDIA driver (nvml.dll) found"
            return
        if self._nvml.nvmlInit_v2() != 0:
            self.error += "; NVIDIA driver didn't start NVML"
            self._nvml = None
            return
        count = ctypes.c_uint()
        self._nvml.nvmlDeviceGetCount_v2(ctypes.byref(count))
        for i in range(count.value):
            handle = ctypes.c_void_p()
            if self._nvml.nvmlDeviceGetHandleByIndex_v2(i, ctypes.byref(handle)) == 0:
                self._handles.append(handle)
        if not self._handles:
            self.error += "; no NVIDIA GPU found"
            self._nvml = None
        else:
            self.method = "nvml"

    def available(self) -> bool:
        return self._engines is not None or self._nvml is not None

    def percent(self) -> int | None:
        """GPU load in % from everything except screen-censor, or None if it can't be read now."""
        if self._engines is not None:
            items = self._engines.read()
            if items is None:
                return None
            others: dict = {}
            own: dict = {}
            for name, value in items:
                m = _ENGINE.match(name)
                if not m:
                    continue
                engine = m.groups()[1:]  # (luid, luid, phys, eng)
                side = own if int(m.group(1)) in self.exclude else others
                side[engine] = side.get(engine, 0.0) + value
            self.own_percent = round(min(100.0, max(own.values(), default=0.0)))
            return round(min(100.0, max(others.values(), default=0.0)))
        if not self._nvml:
            return None
        best = None
        self.own_percent = 0
        for handle in self._handles:
            u = _Utilization()
            if self._nvml.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(u)) == 0:
                own = min(u.gpu, self._own_nvml(handle))
                self.own_percent = max(self.own_percent, own)
                best = u.gpu - own if best is None else max(best, u.gpu - own)
        return best

    def _own_nvml(self, handle) -> int:
        """What screen-censor itself used of this card over the last second (0 if NVML won't say)."""
        since = ctypes.c_ulonglong(int((time.time() - 1.0) * 1e6))
        samples, count = (_ProcessUse * 256)(), ctypes.c_uint(256)
        if self._nvml.nvmlDeviceGetProcessUtilization(handle, samples, ctypes.byref(count), since) != 0:
            return 0
        newest = {}
        for s in samples[:count.value]:
            if s.pid in self.exclude and s.time_us >= newest.get(s.pid, (0, 0))[0]:
                newest[s.pid] = (s.time_us, s.gpu)
        return sum(gpu for _, gpu in newest.values())


if __name__ == "__main__":
    import sys
    # optional: also leave out these process ids (e.g. a running screen-censor), to compare
    extra = {int(a) for a in sys.argv[1:] if a.isdigit()}
    m = GpuMonitor({os.getpid(), *extra})
    if not m.available():
        print("GPU load can't be read:", m.error)
    else:
        print("reading:", m.method)
        for _ in range(10):
            time.sleep(1)
            t = time.perf_counter()
            pct = m.percent()
            print(f"GPU load without screen-censor: {pct} %, screen-censor's own: {m.own_percent} %  "
                  f"({(time.perf_counter() - t) * 1000:.0f} ms)")
