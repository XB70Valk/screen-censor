"""Plays other programs' sound a moment late, so it stays with the picture in strict mode.

Windows has no way to hold back another program's sound, short of a driver. What it does have is a
way to record what one program plays (process loopback, Windows 10 2004 and later), in full precision.
So each program that plays something is turned down to 1/1000 of its volume in Windows' mixer (60 dB:
nothing left to hear), recorded, made 1000 times louder again and played, late, on the same output.
Sound is floating point the whole way, so nothing is lost by it. (Muting it instead doesn't work: the
recording is silent then. For the same reason the app's own muting still works.)

It runs as a program of its own (python -m censor.sound_delay), for steady timing, and so that it can
put every program's volume back when screen-censor ends in whatever way: its input closes then. The
volumes are also written to logs\\sound_delay.json first, for the next start, should the PC be switched
off in the middle. Windows remembers a program's volume after it's closed, so one that was closed while
turned down stays in that file, and gets its volume back as soon as it plays something again.

Not delayed: Windows' own sounds, programs that play in exclusive mode or don't let themselves be
recorded (they'd be silent, so they're let go again), and the mixers of virtual sound cards (what
comes out of them has been delayed already).
"""
from __future__ import annotations

import collections
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes

import numpy as np

from . import config

QUIET = 0.001          # what a delayed program's volume is multiplied by
LOOK_S = 0.1           # how often to look for programs that started or stopped playing, and at the volumes
SETTLE_S = 0.06        # after turning a program down: this long until what's recorded is all turned down
LET_GO_S = 20.0        # a program that's been silent for this long gets its volume back
PUT_BACK_S = 3.0       # how often to look whether a program that was closed while turned down is back
OUT_S = 0.018          # from being handed to Windows to where the recordings' times are taken (measured)
SILENT_S = 2.0         # plays, but records as silence for this long: it can't be recorded
# mixers of virtual sound cards: they play what other programs gave them
MIXERS = {"audiodg.exe", "steelseriessonar.exe", "steelseriesggclient.exe", "steelseriesgg.exe", "voicemeeter.exe",
          "voicemeeterpro.exe", "voicemeeter8.exe", "voicemeeter8x64.exe", "voicemeeterb.exe", "wavelink.exe",
          "nvidia broadcast.exe", "vban_vaio.exe", "pythonw.exe", "python.exe"}

VP, HR, U32, I64 = ctypes.c_void_p, ctypes.c_long, ctypes.c_uint32, ctypes.c_longlong
_IID_CLIENT = "1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"
_EVENT, _LOOPBACK, _CONVERT = 0x00040000, 0x00020000, 0x80000000 | 0x08000000  # stream flags


def _guid(text: str):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(obj, index: int, *types, res=HR):
    """One of obj's methods."""
    table = ctypes.cast(obj, ctypes.POINTER(VP))[0]
    f = ctypes.WINFUNCTYPE(res, VP, *types)(ctypes.cast(table, ctypes.POINTER(VP))[index])
    return lambda *a: f(obj, *a)


def _ok(hr: int, what: str) -> None:
    if hr < 0:
        raise OSError(f"{what} failed ({hr & 0xFFFFFFFF:08x})")


def _release(obj) -> None:
    if obj:
        _call(obj, 2, res=U32)()


class _Format(ctypes.Structure):  # WAVEFORMATEXTENSIBLE
    _pack_ = 1
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD), ("rate", U32), ("bytes_s", U32),
                ("align", wintypes.WORD), ("bits", wintypes.WORD), ("size", wintypes.WORD), ("valid", wintypes.WORD),
                ("mask", U32), ("kind", ctypes.c_ubyte * 16)]


class _Client:
    """An audio stream: what's common to playing and recording."""

    def __init__(self, client, flags: int, fmt: _Format, buffer_ms: int):
        self._k32 = ctypes.WinDLL("kernel32")
        self._k32.CreateEventW.restype = VP
        self._k32.WaitForSingleObject.argtypes = [VP, U32]
        self._k32.CloseHandle.argtypes = [VP]
        self.client, self.fmt, self._held = client, fmt, [client]
        self.event = self._k32.CreateEventW(None, 0, 0, None)
        _ok(_call(client, 3, U32, U32, I64, I64, VP, VP)(0, flags | _EVENT, buffer_ms * 10000, 0, ctypes.byref(fmt),
                                                       None), "Initialize")
        _ok(_call(client, 13, VP)(self.event), "SetEventHandle")

    def service(self, iid: str):
        out = VP()
        _ok(_call(self.client, 14, VP, VP)(_guid(iid), ctypes.byref(out)), "GetService")
        self._held.append(out)
        return out

    def start(self) -> None:
        _ok(_call(self.client, 10)(), "Start")

    def wait(self, ms: int) -> bool:
        return self._k32.WaitForSingleObject(self.event, ms) == 0

    def close(self) -> None:
        if self._held:
            _call(self.client, 11)()  # Stop
            for obj in reversed(self._held):
                _release(obj)
            self._held = []
            self._k32.CloseHandle(self.event)


class _Player(_Client):
    """Plays on an output, in that output's own format."""

    def __init__(self, device):
        client, fmt = VP(), VP()
        _ok(_call(device, 3, VP, U32, VP, VP)(_guid(_IID_CLIENT), 23, None, ctypes.byref(client)), "Activate")
        _ok(_call(client, 8, VP)(ctypes.byref(fmt)), "GetMixFormat")
        f = _Format()
        ctypes.memmove(ctypes.byref(f), fmt, min(ctypes.sizeof(f), 18 + _Format.from_address(fmt.value).size))
        ctypes.WinDLL("ole32").CoTaskMemFree(fmt)
        if f.bits != 32:
            _release(client)
            raise OSError(f"this output mixes in {f.bits} bits")
        super().__init__(client, 0, f, 40)
        self._pad = _call(client, 6, VP)
        self._out = self.service("F294ACFC-3146-4483-A7BF-ADDCA7C260E2")
        self._get, self._put = _call(self._out, 3, U32, VP), _call(self._out, 4, U32, U32)
        clock, speed = self.service("CD63314F-3FBA-4a1b-812C-EF96358728E7"), ctypes.c_ulonglong()
        _ok(_call(clock, 3, VP)(ctypes.byref(speed)), "GetFrequency")
        self._speed, self._where, self.written = speed.value, _call(clock, 4, VP, VP), 0

    def queued(self) -> int:
        n = U32()
        _ok(self._pad(ctypes.byref(n)), "GetCurrentPadding")  # fails once the output is gone
        return n.value

    def next_at(self) -> float | None:
        """When what's written next comes out, by the output's own clock (perf_counter time)."""
        at, when = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        _ok(self._where(ctypes.byref(at), ctypes.byref(when)), "GetPosition")
        return when.value / 1e7 + self.written / self.fmt.rate - at.value / self._speed if at.value else None

    def write(self, a: np.ndarray) -> None:
        p = VP()
        _ok(self._get(len(a), ctypes.byref(p)), "GetBuffer")
        ctypes.memmove(p, a.ctypes.data, a.nbytes)
        self._put(len(a), 0)
        self.written += len(a)


class _Params(ctypes.Structure):
    _fields_ = [("kind", U32), ("pid", U32), ("mode", U32)]


class _Blob(ctypes.Structure):  # a PROPVARIANT that holds a blob
    _fields_ = [("vt", wintypes.WORD), ("r", wintypes.WORD * 3), ("size", U32), ("p", VP)]


_callbacks: list = []  # never freed: Windows may still hold on to one


def _when_done(done: threading.Event) -> int:
    """An IActivateAudioInterfaceCompletionHandler that sets `done`."""
    known = {bytes(_guid(s)) for s in ("00000000-0000-0000-C000-000000000046", "41D949AB-9862-444A-80F6-C261334DA5EB",
                                       "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")}

    def query(this, iid, out):
        ok = ctypes.string_at(iid, 16) in known
        out[0] = this if ok else None
        return 0 if ok else -2147467262

    def finished(_this, _operation):
        done.set()
        return 0
    fns = (ctypes.WINFUNCTYPE(HR, VP, VP, ctypes.POINTER(VP))(query), ctypes.WINFUNCTYPE(U32, VP)(lambda t: 1),
           ctypes.WINFUNCTYPE(U32, VP)(lambda t: 1), ctypes.WINFUNCTYPE(HR, VP, VP)(finished))
    table = (VP * 4)(*(ctypes.cast(f, VP).value for f in fns))
    obj = (VP * 1)(ctypes.addressof(table))
    _callbacks.append((fns, table, obj))
    return ctypes.addressof(obj)


class _Recorder(_Client):
    """Records what one process plays, wherever it plays it."""

    def __init__(self, pid: int, fmt: _Format):
        done = threading.Event()
        params = _Params(1, pid, 0)  # process loopback, the process and what it started
        blob = _Blob(65, (wintypes.WORD * 3)(), ctypes.sizeof(params), ctypes.addressof(params))
        op, hr, client = VP(), HR(), VP()
        _ok(ctypes.WinDLL("mmdevapi").ActivateAudioInterfaceAsync(
            ctypes.c_wchar_p("VAD\\Process_Loopback"), _guid(_IID_CLIENT), ctypes.byref(blob), VP(_when_done(done)),
            ctypes.byref(op)), "ActivateAudioInterfaceAsync")
        try:
            if not done.wait(3):
                raise OSError("Windows doesn't answer")
            _ok(_call(op, 3, VP, VP)(ctypes.byref(hr), ctypes.byref(client)), "GetActivateResult")
            _ok(hr.value, "recording a program")
        finally:
            _release(op)
        super().__init__(client, _LOOPBACK | _CONVERT, fmt, 20)
        cap = self.service("C8ADBD64-E71E-48a0-A4DE-185C395CD317")
        self._next, self._get = _call(cap, 5, VP), _call(cap, 3, VP, VP, VP, VP, VP)
        self._done = _call(cap, 4, U32)

    def read(self) -> list:
        """What came in since: [(samples, when the first of them was played)] (perf_counter time)."""
        out = []
        while True:
            n = U32()
            _ok(self._next(ctypes.byref(n)), "GetNextPacketSize")
            if not n.value:
                return out
            p, flags, pos, when = VP(), U32(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
            _ok(self._get(*(ctypes.byref(v) for v in (p, n, flags, pos, when))), "GetBuffer")
            shape = (n.value, self.fmt.channels)
            a = (np.zeros(shape, np.float32) if flags.value & 2 else
                 np.frombuffer(ctypes.string_at(p, n.value * self.fmt.align), np.float32).reshape(shape).copy())
            self._done(n.value)
            out.append((a, when.value / 1e7))


class Line:
    """The delay itself: takes sound as it's recorded and gives it out `delay` seconds after it was
    played. Kept on time by leaving out or repeating single samples (the two clocks aren't exactly
    alike), and by jumping, with a short fade, when it's far off.

    Never louder than the program itself: what's made 1000 times louder is held against how loud the
    program says it is (`loud`, its level meter, which doesn't go by its volume). So nothing blares
    when a volume jumps back up, or if the recording ever had something else in it."""

    def __init__(self, rate: int, channels: int, gain: float):
        self.rate, self.channels, self.gain = rate, channels, gain
        self._parts: collections.deque = collections.deque()  # (samples, when the first was played)
        self._level = 0.0        # fades in from silence
        self.end = 0.0          # when what came in last ends
        self.held_back = 0       # blocks that were too loud to be right

    def add(self, a: np.ndarray, when: float, loud: float = 1.0) -> None:
        peak = float(np.abs(a).max()) * self.gain if a.size else 0.0
        most = 2.0 * loud + 2e-5  # (the meter can miss the very top of a sudden sound)
        if peak > most:
            self.held_back += 1
            a = a * (most / peak) if peak < 4 * most else np.zeros_like(a)
        if abs(when - self.end) < 0.005:  # goes on where the last one ended (its times jitter a little)
            when = self.end + 0.02 * (when - self.end)
        self.end = when + len(a) / self.rate
        self._parts.append((a, when))
        while len(self._parts) > 400:  # 4 s: nobody takes it
            self._parts.popleft()

    def take(self, n: int, played_at: float) -> np.ndarray:
        """The next n samples; played_at: when the sound was played that's due as they come out."""
        if not self._parts:
            self._level = 0.0
            return np.zeros((n, self.channels), np.float32)
        off = played_at - self._parts[0][1]  # how far behind the start of what's here is
        skip = 0
        if off < -0.003:  # not due yet: silence for as long as that takes
            skip, self._level = min(n, int(-off * self.rate)), 0.0
        elif off > 0.003:  # late: leave some out
            self._drop(int(off * self.rate))
            self._level = 0.0
        elif abs(off) > 0.0005 and len(self._parts[0][0]) > 8:  # a sample at a time does it
            a, when = self._parts[0]
            self._parts[0] = ((a[1:], when + 1 / self.rate) if off > 0
                              else (np.concatenate([a[:1], a]), when - 1 / self.rate))
        out = np.zeros((n, self.channels), np.float32)
        got = self._next(n - skip)
        if len(got):
            got *= self.gain
            if self._level < 1:
                steps = np.minimum(1.0, self._level + np.arange(1, len(got) + 1) / (0.005 * self.rate))
                got *= steps[:, None].astype(np.float32)
                self._level = float(steps[-1])
            out[skip:skip + len(got)] = got
        return np.clip(out, -1.0, 1.0, out=out)

    def _drop(self, n: int) -> None:
        while n > 0 and self._parts:
            a, when = self._parts.popleft()
            if len(a) > n:
                self._parts.appendleft((a[n:], when + n / self.rate))
            n -= len(a)

    def _next(self, n: int) -> np.ndarray:
        got = [np.zeros((0, self.channels), np.float32)]
        end = None
        while n > 0 and self._parts:
            a, when = self._parts[0]
            if end is not None and abs(when - end) > 0.003:
                break  # a gap in the recording: the next take() waits for it
            self._parts.popleft()
            if len(a) > n:
                self._parts.appendleft((a[n:], when + n / self.rate))
                a = a[:n]
            end = when + len(a) / self.rate
            got.append(a)
            n -= len(a)
        return np.concatenate(got)


def _line(sid: str) -> str:
    """What Windows remembers a volume by: a line's name without the process it's for."""
    return sid.rsplit("|", 1)[0]


class _Session:
    """One line in Windows' volume mixer, of a program that's delayed."""

    def __init__(self, sid: str, app: str, volume, meter, was: float):
        self.sid, self.app, self.volume, self.meter = sid, app, volume, meter
        self.was = was  # its own volume

    def down(self) -> bool:
        """Turn it down, if it isn't. True: it wasn't. (Somebody changed its volume, or it's new.)"""
        at = self.volume.GetMasterVolume()
        want = self.was * QUIET
        if abs(at - want) <= 0.02 * want + 1e-7:
            return False
        if at > QUIET * 1.01:
            self.was = at
        self.volume.SetMasterVolume(self.was * QUIET, None)
        return True


class _Program(threading.Thread):
    """One program (with what it started) whose sound is delayed: recorded, held, and played on the
    output it plays on."""

    def __init__(self, pid: int, name: str, device, delay_s, changed):
        super().__init__(daemon=True, name=f"sound of {name}")
        self.pid, self.app, self._delay, self._changed = pid, name, delay_s, changed
        self.sessions: tuple = ()  # its lines in the mixer: turned down and read here, so within 10 ms
        self.error = ""
        self.active_at = time.perf_counter()  # it last played
        self.held_back = 0
        self.real_delay = 0.0
        self._stopping = False
        self.player = _Player(device)
        try:
            self.recorder = _Recorder(pid, self.player.fmt)
        except Exception:
            self.player.close()
            raise
        self.start()

    def stop(self) -> None:
        self._stopping = True
        self.join(1.0)

    def run(self) -> None:
        ctypes.WinDLL("ole32").CoInitializeEx(None, 0)
        task = U32()
        ctypes.WinDLL("avrt").AvSetMmThreadCharacteristicsW(ctypes.c_wchar_p("Pro Audio"), ctypes.byref(task))
        p, r = self.player, self.recorder
        rate, ch = p.fmt.rate, p.fmt.channels
        line = Line(rate, ch, 1 / QUIET)
        asked, more = 0.0, 0.0  # the delay asked for, and what it takes on top to always have the sound in time
        at = None  # when what's written next comes out, evened out
        louds: collections.deque = collections.deque(maxlen=8)  # how loud it said it was, the last moments
        good_from = float("inf")  # what was played before this wasn't turned down yet: it was heard directly
        silent_since = None
        try:
            p.write(np.zeros((int(0.01 * rate), ch), np.float32))
            r.start(), p.start()
            while not self._stopping:
                p.wait(50)
                loud = 0.0
                for s in self.sessions:
                    if s.down():
                        good_from = time.perf_counter() + SETTLE_S
                        self._changed()
                    if not s.volume.GetMute():
                        loud += s.meter.GetPeakValue() * s.was
                louds.append(loud)
                if self._delay() != asked:
                    asked, more = self._delay(), 0.0
                heard, got = False, r.read()
                for a, when in got:
                    if when >= good_from:
                        heard = heard or bool(a.any())
                        line.add(a, when, max(louds))
                self.held_back = line.held_back
                now = time.perf_counter()
                if heard or loud < 1e-4 or now < good_from + 0.2:
                    silent_since = None
                elif silent_since is None:
                    silent_since = now
                elif now - silent_since > SILENT_S:
                    raise PermissionError("it doesn't let itself be recorded")
                queued = p.queued()
                # how much is always queued to play: some more when there's time for it
                n = int(min(0.03, max(0.01, asked - 0.08)) * rate) - queued
                if n > 0:
                    new = p.next_at()
                    if new is not None:
                        at = new if at is None or abs(new - at) > 0.01 else at + 0.05 * (new - at)
                        due = at + OUT_S - asked - more
                        short = due + n / rate - line.end
                        if got and line.end and 0 < short and more < 0.1:
                            more += short + 0.002  # not recorded yet: a little later then, from now on
                            due -= short + 0.002
                        self.real_delay = asked + more
                        p.write(line.take(n, due))
                        at += n / rate
                    else:  # not playing yet
                        p.write(np.zeros((n, ch), np.float32))
        except Exception as e:
            self.error = str(e)[:120] or type(e).__name__
            self.never = isinstance(e, PermissionError)
        finally:
            r.close(), p.close()


class _Entry(ctypes.Structure):  # PROCESSENTRY32W
    _fields_ = [("size", U32), ("usage", U32), ("pid", U32), ("heap", ctypes.c_size_t), ("module", U32), ("threads", U32),
                ("parent", U32), ("priority", ctypes.c_long), ("flags", U32), ("exe", ctypes.c_wchar * 260)]


def _processes() -> dict[int, tuple[int, str]]:
    """{pid: (what started it, program)} of everything running. (psutil's way of finding out what
    started something stops all of Python for 30-40 ms, so also the sound.)"""
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateToolhelp32Snapshot.restype = VP
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [VP, VP]
    k32.CloseHandle.argtypes = [VP]
    snap, e, out = VP(k32.CreateToolhelp32Snapshot(2, 0)), _Entry(size=ctypes.sizeof(_Entry)), {}
    more = k32.Process32FirstW(snap, ctypes.byref(e))
    while more:
        out[e.pid] = (e.parent, e.exe)
        more = k32.Process32NextW(snap, ctypes.byref(e))
    k32.CloseHandle(snap)
    return out


def _started_by(pid: int, running: dict) -> list[int]:
    """What started this program, what started that, and so on."""
    out = []
    while pid in running and running[pid][0] in running and running[pid][0] not in (*out, pid, 0):
        pid = running[pid][0]
        out.append(pid)
    return out


class SoundDelay:
    """All programs that play something. look() finds them, and is called over and over."""

    def __init__(self, delay_s: float, state_file, skip_pids=(), log=print):
        from pycaw.pycaw import AudioUtilities
        self.delay_s, self._file, self._log = delay_s, state_file, log
        # Never recorded: this program, and whatever it was started by (Explorer, usually): recording
        # those records everything they started, so also what's played here.
        self._running = _processes()
        self._skip = {os.getpid(), *_started_by(os.getpid(), self._running), *skip_pids}
        for pid in skip_pids:
            self._skip.update(_started_by(pid, self._running))
        self._tops: dict[int, int] = {}   # program -> the one that's recorded for it
        self._enum = AudioUtilities.GetDeviceEnumerator()
        self._programs: dict[int, _Program] = {}
        self._never: dict[int, str] = {}  # programs that can't be delayed -> why
        self._write = threading.Lock()
        self._owed: dict[str, tuple] = {}  # closed while turned down: line -> (its name, program, own volume)

    # --- Windows' mixer
    def _sessions(self):
        """(name of the line, pid, program, playing now?, control, its output) of every program."""
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioSessionControl2, IAudioSessionManager2
        outputs = self._enum.EnumAudioEndpoints(0, 1)
        for i in range(outputs.GetCount()):
            try:
                device = outputs.Item(i)
                found = device.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(
                    IAudioSessionManager2).GetSessionEnumerator()
                lines = [found.GetSession(k).QueryInterface(IAudioSessionControl2) for k in range(found.GetCount())]
            except Exception:  # an output that went away meanwhile
                continue
            for c in lines:
                try:
                    pid, state = c.GetProcessId(), c.GetState()
                    if not pid or pid in self._skip or state == 2 or c.IsSystemSoundsSession() == 0:
                        continue
                    if pid not in self._running:
                        self._running = _processes()
                    name = self._running[pid][1]
                    if name.lower() not in MIXERS:
                        yield c.GetSessionInstanceIdentifier(), pid, name, state == 1, c, device
                except Exception:  # it ended meanwhile
                    continue

    def _first(self, pid: int, those: set) -> int:
        """The topmost of `those` that this program was started by (or itself): recording that one
        records this one too, so they must not be delayed separately."""
        top = pid
        for q in _started_by(pid, self._running):
            if q in self._skip:
                break
            if q in those:
                top = q
        return top

    def look(self) -> None:
        from pycaw.pycaw import IAudioMeterInformation, ISimpleAudioVolume
        now = time.perf_counter()
        lines = [x for x in self._sessions() if x[1] not in self._never]
        pids = {x[1] for x in lines}
        if pids != self._tops.keys():
            self._running = _processes()
            self._tops = {pid: self._first(pid, pids) for pid in pids}
        tops = self._tops
        for pid in [p for p in self._programs if tops.get(p) != p]:
            self._let_go(pid)  # it ended, or what started it plays too now
        for pid, name, output in {(tops[x[1]], x[2], x[5]) for x in lines if x[3]}:
            p = self._programs.get(pid)
            if p is not None and (p.error or not p.is_alive()):
                self._log(f"[sound] {p.app}: {p.error or 'stopped'}")
                if getattr(p, "never", False):
                    self._never[pid] = p.error
                self._let_go(pid)
                continue
            if p is None:
                try:
                    p = self._programs[pid] = _Program(pid, name, ctypes.cast(output, VP), lambda: self.delay_s, self._save)
                    self._log(f"[sound] {name}: delayed")
                except Exception as e:
                    self._never[pid] = str(e)
                    self._log(f"[sound] {name} can't be delayed ({str(e)[:100]})")
                    continue
            p.active_at = now
        for sid, pid, name, _playing, c, _output in lines:
            p = self._programs.get(tops[pid])
            if p is not None and not any(s.sid == sid for s in p.sessions):
                volume = c.QueryInterface(ISimpleAudioVolume)
                at = volume.GetMasterVolume()
                owed = self._owed.pop(_line(sid), None)
                if at <= QUIET * 1.01:  # left like this: closed while turned down, or a delay that ended badly
                    at = owed[2] if owed else min(1.0, at / QUIET)
                p.sessions = (*p.sessions, _Session(sid, name, volume, c.QueryInterface(IAudioMeterInformation), at))
                self._save()
        for pid, p in list(self._programs.items()):
            if now - p.active_at > LET_GO_S:
                self._let_go(pid)

    def _let_go(self, pid: int) -> None:
        p = self._programs.pop(pid)
        p.stop()
        there = {x[0] for x in self._sessions()}
        for s in p.sessions:
            try:
                if s.volume.GetMasterVolume() <= QUIET * 1.01:
                    s.volume.SetMasterVolume(s.was, None)
                    if s.sid in there:
                        continue
                    self._owed[_line(s.sid)] = (s.sid, s.app, s.was)  # it ended: that didn't do anything
            except Exception:
                self._owed[_line(s.sid)] = (s.sid, s.app, s.was)
        self._save()

    def stop(self) -> None:
        """Every program back to its own volume."""
        for pid in list(self._programs):
            self._let_go(pid)

    def _save(self) -> None:
        with self._write:
            try:
                self._file.parent.mkdir(exist_ok=True)
                config.write_file(self._file, json.dumps(
                    [[s.sid, s.app, s.was] for p in list(self._programs.values()) for s in p.sessions]
                    + [list(x) for x in list(self._owed.values())]))
            except OSError:
                pass

    def recover(self) -> None:
        """Put back what was left turned down: by a run that ended badly, or because the program was
        closed meanwhile. What isn't there now stays in the file, for when it's back."""
        from pycaw.pycaw import ISimpleAudioVolume
        self._owed = waiting = _left(self._file)
        if not waiting:
            return
        back = set()
        for sid, _pid, name, _playing, c, _output in self._sessions():
            if (owed := waiting.get(_line(sid))) is None:
                continue
            volume = c.QueryInterface(ISimpleAudioVolume)
            if volume.GetMasterVolume() <= QUIET * 1.01:
                volume.SetMasterVolume(owed[2], None)
                self._log(f"[sound] {name}: volume put back")
            back.add(_line(sid))
        if back:
            self._owed = {k: v for k, v in waiting.items() if k not in back}
            self._save()


def _left(state_file) -> dict[str, tuple]:
    """What's still turned down, from the file: line -> (its name, program, own volume)."""
    try:
        return {_line(sid): (sid, app, was) for sid, app, was in json.loads(state_file.read_text(encoding="utf-8"))}
    except Exception:
        return {}


class Helper:
    """The app's side: the program that does it, started and stopped as needed."""

    def __init__(self, state_file, log=print):
        self._file, self._log = state_file, log
        self._process: subprocess.Popen | None = None
        self._delay = 0.0
        self._next_try = 0.0
        self._next_look = 0.0

    def want(self, delay_s: float | None) -> None:
        """Delay all sound by this much (None: don't). Call it now and then: it also starts the
        program again if it was closed, and looks after volumes that couldn't be put back yet."""
        p = self._process
        if p is not None and p.poll() is not None:
            self._log("[sound] the sound delay stopped; volumes are put back")
            self._process = p = None
            self._next_try = time.monotonic() + 5
            self._run(["--recover"]).wait(10)
        if delay_s is None:
            self.stop()
            if time.monotonic() >= self._next_look:
                self._next_look = time.monotonic() + PUT_BACK_S
                if _left(self._file):
                    SoundDelay(0.0, self._file, log=self._log).recover()
            return
        if p is None:
            if time.monotonic() < self._next_try:
                return
            p = self._process = self._run([])
            self._delay = 0.0
        if delay_s != self._delay:
            self._delay = delay_s
            try:
                p.stdin.write(f"{delay_s:.4f}\n".encode())
                p.stdin.flush()
            except OSError:
                pass  # it ended: seen the next time

    def _run(self, args: list) -> subprocess.Popen:
        from . import background
        exe = background.PYTHONW if background.PYTHONW.exists() else sys.executable
        return subprocess.Popen([str(exe), "-m", "censor.sound_delay", str(self._file), str(os.getpid()), *args],
                                cwd=str(config.ROOT), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=background.CREATE_NO_WINDOW)

    def stop(self) -> None:
        p, self._process = self._process, None
        if p is None:
            return
        try:
            p.stdin.close()  # it puts the volumes back and ends
            p.wait(4)
        except Exception:
            p.kill()
            self._run(["--recover"]).wait(10)


class OnAThread:
    """A Helper that's never waited for (ending the program takes a moment), except at the very end."""

    def __init__(self, helper: Helper):
        self._helper, self._wanted = helper, None
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sound delay", daemon=True)
        self._thread.start()

    def want(self, delay_s: float | None) -> None:
        self._wanted = delay_s

    def stop(self) -> None:
        self._over.set()
        self._thread.join(15)

    def _run(self) -> None:
        import comtypes
        comtypes.CoInitializeEx(0)  # any thread may use anything
        while not self._over.wait(0.25):
            try:
                self._helper.want(self._wanted)
            except Exception as e:
                print(f"[sound] {e}")
        self._helper.stop()


def main() -> int:
    """sound_delay STATE_FILE PARENT_PID [--recover]; the delay in seconds comes in on its input."""
    from pathlib import Path
    sys.coinit_flags = 0  # comtypes: any thread may use anything
    sys.setswitchinterval(0.0005)
    import warnings
    warnings.filterwarnings("ignore")
    state, parent = Path(sys.argv[1]), int(sys.argv[2])
    from . import background
    log_file = background._LogFile(state.with_suffix(".log"))
    s = SoundDelay(0.0, state, {parent}, lambda text: print(text, file=log_file))
    s.recover()
    if "--recover" in sys.argv:
        return 0
    over = threading.Event()

    def listen() -> None:
        for line in sys.stdin.buffer:
            try:
                s.delay_s = min(2.0, max(0.0, float(line)))
            except ValueError:
                pass
        over.set()  # screen-censor ended, or wants it to stop
    threading.Thread(target=listen, daemon=True).start()
    try:
        while not over.wait(LOOK_S):
            if s.delay_s > 0:
                s.look()
    finally:
        s.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
