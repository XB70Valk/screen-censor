"""What makes the censors livelier, on top of their style: how they come and go ([overlay] transition), wobble when what's
under them moves fast (jelly), pulse with the sound that's playing (beat_sync), and chip where you click (damage).

Lively follows one monitor's censors from drawing to drawing (gpu_draw._Live has one) and works out what the shaders need
for that. The rule for all of it: a censor covers its whole shape from its first drawing to its last. A new one zips shut
over a dark cover, not over the picture; one that wobbles or swells is drawn as it is *and* deformed, on top of each other.
Only chips let the picture through, for at most as much of the area as the see-through styles show at this intensity
(config.TEASE_VISIBLE), and never while escalated or punished (then `damage` is off: worker.py, tease.py).

Senses is the one thread that listens: to how loud the PC's sound is, and for clicks. It only runs while a censor that
wants it is on screen, asks Windows 100 times a second (0.01 ms each), and records nothing: neither sound nor clicks are
kept, sent or logged.
"""
from __future__ import annotations

import collections
import ctypes
import math
import random
import threading
import time
from typing import NamedTuple

import numpy as np

from .config import TEASE_VISIBLE

KINDS = {"zip": 1, "slam": 2, "grow": 3, "burn": 4}  # as the shader knows them; below 0: going
COMES_S, GOES_S = 0.45, 0.40   # how long a transition lasts
GONE_S = 0.6                   # a censor that's back this soon was never gone (a scan that missed it)
CHIPS = 24                     # at most this many at once
HEAL_S = 8.0                   # a chip has grown back after this long
FAST = 150.0                   # px/s: slower than this nothing wobbles (boxes tremble a little)
SWELL = 0.06                   # how much bigger the loudest beat makes a censor
_SPRING, _DAMPING = 2 * math.pi * 3.2, 0.18


class _Chip(NamedTuple):
    x: float  # where on the censor, as a share of its size: it goes along with it
    y: float
    r: float  # px
    when: float
    seed: float


class _Track:
    """One censor, for as long as there's one at that place."""

    def __init__(self, rect: tuple, now: float, kind: int):
        self.rect, self.seen, self.since, self.kind = rect, now, now, kind
        self.speed = (0.0, 0.0)               # as its places say, for when nobody else does (strict mode)
        self.pull, self.going = [0.0, 0.0], [0.0, 0.0]  # the spring: how far it hangs behind (px), how fast that changes
        self.stepped = now
        self.chips: list[_Chip] = []
        self.share = 0.0                      # how much of its box it covers (0: not worked out yet)

    @property
    def wobbles(self) -> bool:
        return any(abs(v) > 0.4 for v in self.pull) or any(abs(v) > 6 for v in self.going)


def _overlap(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    return w * h / max(1.0, min(a[2] * a[3], b[2] * b[3])) if w > 0 and h > 0 else 0.0


def _near(a, b) -> float:
    """How much b looks like a's next place, 0..1."""
    far = math.hypot(a[0] + a[2] / 2 - b[0] - b[2] / 2, a[1] + a[3] / 2 - b[1] - b[3] / 2)
    size = min(max(a[2], a[3]), max(b[2], b[3]))
    return max(_overlap(a, b), 0.6 * (1 - far / max(1.0, 0.8 * size)))


class Lively:
    """One monitor's. Its caller holds the lock (gpu_draw._Live)."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.tracks: list[_Track] = []
        self.on: list = []        # each of the drawn items' track, or None (words)
        self.scene = None
        self.beat = 0.0           # how loud the beat is right now, 0..1 (Senses)
        self.wants = (False, False)  # the sound, clicks

    # --- a new scene
    def follow(self, scene, now: float, quiet: bool = False) -> dict:
        """The censors are these from now on (None: none any more). What went with nothing in its place, and how it goes:
        {its number in the last scene: KINDS}. quiet: nothing moves (while screenshots show the censor)."""
        items = scene.items if scene is not None else []
        was, old = list(self.on), self.scene
        free = {id(t): t for t in self.tracks if now - t.seen < GONE_S or t in was}
        self.on = []
        pairs = []
        plain = [i.words or i.look.get("style") == "spotlight" for i in items]
        for n, i in enumerate(items):
            if not plain[n]:
                pairs += [(k, n, key) for key, t in free.items() if (k := _near(t.rect, i.rect)) > 0.3]
        got: dict = {}
        for _, n, key in sorted(pairs, reverse=True):
            if n not in got and key in free:
                got[n] = free.pop(key)
        for n, i in enumerate(items):
            if plain[n]:
                self.on.append(None)
                continue
            t = got.get(n)
            if t is None:
                t = _Track(i.rect, now, 0 if quiet else self._pick(i.look))
                if quiet:
                    t.since = -1e9
                self.tracks.append(t)
            else:
                dt = now - t.seen
                if dt > 0.004:
                    k = min(1.0, dt / 0.05)
                    t.speed = tuple((1 - k) * v + k * (i.rect[a] + i.rect[a + 2] / 2 - t.rect[a] - t.rect[a + 2] / 2) / dt
                                    for a, v in enumerate(t.speed)) if dt < 0.2 else (0.0, 0.0)
            if t.rect[2:] != i.rect[2:]:
                t.share = 0.0
            t.rect, t.seen = i.rect, now
            self.on.append(t)
        here = {id(t) for t in self.on if t is not None}
        gone = {}
        if old is not None and not quiet:
            for n, (i, t) in enumerate(zip(old.items, was)):
                if t is not None and id(t) not in here and (kind := self._pick(i.look)):
                    gone[n] = kind
        self.tracks = [t for t in self.tracks if id(t) in here or now - t.seen < GONE_S]
        self.scene = scene
        looks = [] if quiet else [i.look for i, p in zip(items, plain) if not p]
        self.wants = any(o.get("beat_sync") for o in looks), any(o.get("damage") for o in looks)
        self.beat = self.beat if self.wants[0] else 0.0
        return gone

    def _pick(self, look: dict) -> int:
        name = look.get("transition", "soft")
        return self.rng.choice(list(KINDS.values())) if name == "surprise" else KINDS.get(name, 0)

    # --- a click
    def click(self, x: float, y: float, now: float, shifts, touches) -> bool:
        """The mouse was clicked at (x, y): whether that chipped something. touches(item, x, y)."""
        hit = False
        for n, t in enumerate(self.on):
            i = self.scene.items[n] if t is not None else None
            if i is None or not i.look.get("damage"):
                continue
            dx, dy = shifts[n] if shifts is not None else (0, 0)
            if not touches(i, x - dx, y - dy):
                continue
            rx, ry, w, h = i.rect
            see = TEASE_VISIBLE.get(i.look.get("intensity"), 0.45)
            r = min(110.0, max(9.0, min(w, h) * (0.08 + 0.14 * see))) * self.rng.uniform(0.85, 1.2)
            t.chips = [*t.chips, _Chip((x - dx - rx) / w, (y - dy - ry) / h, r, now, self.rng.random() * 100)][-CHIPS:]
            hit = True
        return hit

    # --- every drawing
    def fill(self, scene, shifts, now: float, covers) -> list:
        """What the shaders need for each item, into the scene's floats; the chips: [(x, y, radius, seed)], px."""
        chips = []
        for n, (i, t) in enumerate(zip(scene.items, self.on)):
            act, warp = [0.0] * 4, [0.0] * 4
            if t is not None:
                k = (now - t.since) / COMES_S
                if t.kind and 0 <= k < 1:
                    act[0], act[1] = t.kind, k
                    if t.kind == KINDS["slam"]:  # comes down, and bounces once
                        act[2] = 0.5 * (1 - k / 0.45) ** 2 if k < 0.45 else 0.07 * math.sin((k - 0.45) / 0.55 * math.pi) * (1 - k)
                if i.look.get("jelly"):
                    self._spring(t, i, now)
                    warp[:3] = *t.pull, now * 7 % 6.28318
                elif t.wobbles:
                    t.pull, t.going = [0.0, 0.0], [0.0, 0.0]
                if i.look.get("beat_sync") and self.beat > 0.01:
                    act[2], warp[3] = act[2] + SWELL * self.beat, self.beat
                if i.look.get("damage"):
                    act[3] = 1.0
                    chips += self._chips(t, i, shifts[n] if shifts is not None else (0, 0), now, covers)
                else:
                    t.chips = []
            scene.floats[n, 32:40] = *act, *warp
        return chips[:CHIPS]

    @staticmethod
    def _spring(t: _Track, item, now: float) -> None:
        """What hangs behind a moving censor, like jelly on a plate that's pushed."""
        dt, t.stepped = min(0.1, max(0.0, now - t.stepped)), now
        v = item.speed if any(item.speed) else t.speed if now - t.seen < 0.1 else (0.0, 0.0)
        most = min(60.0, 0.16 * min(item.rect[2:]))
        fast = math.hypot(*v)
        want = [0.0, 0.0] if fast < FAST else [-a / fast * min(most, 0.05 * (fast - FAST)) for a in v]
        for _ in range(max(1, math.ceil(dt * 240))):
            step = dt / max(1, math.ceil(dt * 240))
            for a in (0, 1):
                t.going[a] += step * (_SPRING ** 2 * (want[a] - t.pull[a]) - 2 * _DAMPING * _SPRING * t.going[a])
                t.pull[a] = min(1.4 * most, max(-1.4 * most, t.pull[a] + step * t.going[a]))
        if not t.wobbles and not any(want):
            t.pull, t.going = [0.0, 0.0], [0.0, 0.0]

    @staticmethod
    def _chips(t: _Track, item, shift, now: float, covers) -> list:
        """The censor's chips now. Together never more than its intensity lets through: past that all of them shrink."""
        t.chips = [c for c in t.chips if now - c.when < HEAL_S]
        if not t.chips:
            return []
        x, y, w, h = item.rect
        if not t.share:
            at = np.meshgrid(x + (np.arange(24) + 0.5) * w / 24, y + (np.arange(24) + 0.5) * h / 24)
            t.share = max(0.02, float(np.mean(covers(item, *at))))
        r = [c.r * min(1.0, (now - c.when) / 0.05 + 0.3) * (1 - ((now - c.when) / HEAL_S) ** 1.5) for c in t.chips]
        most = TEASE_VISIBLE.get(item.look.get("intensity"), 0.45) * w * h * t.share
        k = min(1.0, math.sqrt(most / max(1e-6, math.pi * sum(v * v for v in r))))
        return [(x + shift[0] + c.x * w, y + shift[1] + c.y * h, v * k, c.seed) for c, v in zip(t.chips, r) if v * k > 0.5]

    def rate(self, now: float) -> int:
        """How often all this needs drawing again, times a second; 0: it's at rest."""
        out = 0
        for t in self.on:
            if t is None:
                continue
            if (t.kind and now - t.since < COMES_S + 0.05) or t.wobbles:
                return 120
            if t.chips:
                out = max(out, 60 if now - t.chips[-1].when < 0.4 else 30)
        return 120 if self.beat > 0.01 and self.wants[0] else out


class Pulse:
    """A beat out of how loud it is: sudden loudness, against how loud it has been and how much that changes
    (pop music is loud all the time, its beat only a little louder)."""
    FALLS_S, KNOWS_S = 0.16, 1.2

    def __init__(self):
        self.usual, self.varies, self.now = 0.0, 0.0, 0.0

    def update(self, loud: float, dt: float) -> float:
        """loud: the sound's peak, 0..1. The beat, 0..1."""
        more, k = loud - self.usual, 1 - math.exp(-dt / self.KNOWS_S)
        jump = (more - 0.7 * self.varies) / (1.2 * self.varies + 0.06 * self.usual + 0.002) if loud > 0.004 else 0.0
        self.now = max(self.now * math.exp(-dt / self.FALLS_S), min(1.0, max(0.0, jump)))
        self.usual += more * k
        self.varies += (abs(more) - self.varies) * k
        return self.now


def _loudness():
    """Asks Windows how loud all sound is just now, 0..1: a function. It goes by what the PC's usual output plays."""
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    comtypes.CoInitialize()  # for this thread, the way the first import does it (another way and it would refuse to load)
    device = AudioUtilities.GetDeviceEnumerator().GetDefaultAudioEndpoint(0, 1)
    return device.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None).QueryInterface(IAudioMeterInformation).GetPeakValue


class Senses(threading.Thread):
    """Listens for the cards that want it: card.heard(beat), card.clicked(x, y)."""
    EVERY_S, AGAIN_S = 0.01, 5.0  # how often it asks; how often it looks which output is the usual one

    def __init__(self):
        super().__init__(name="senses", daemon=True)
        self._cards: dict = {}  # id -> (card, wants the sound, wants clicks)
        self._work = threading.Event()
        self._lock = threading.Lock()

    def want(self, card, sound: bool, clicks: bool) -> None:
        with self._lock:
            if sound or clicks:
                self._cards[id(card)] = card, sound, clicks
                self._work.set()
                if not self.is_alive():
                    self.start()
            elif self._cards.pop(id(card), None) and not self._cards:
                self._work.clear()

    def run(self) -> None:
        user = ctypes.windll.user32
        user.GetAsyncKeyState.restype = ctypes.c_short
        loud, asked, pulse, down, last, said = None, -1e9, Pulse(), True, time.perf_counter(), ""
        while True:
            if not self._work.is_set():
                self._work.wait()
                down, last, pulse = True, time.perf_counter(), Pulse()  # (a button held since before isn't a click)
            now = time.perf_counter()
            dt, last = min(0.1, now - last), now
            with self._lock:
                cards = list(self._cards.values())
            if any(sound for _, sound, _ in cards):
                try:
                    if now - asked > self.AGAIN_S:
                        loud, asked = _loudness(), now
                    beat = pulse.update(loud(), dt) if loud else 0.0
                except Exception as e:  # no sound device, or it was unplugged: asked again later
                    if str(e) != said:
                        said = str(e)
                        print(f"[beat] can't hear the sound that's playing, trying again: {e}")
                    loud, asked, beat = None, now, 0.0
                for card, sound, _ in cards:
                    if sound:
                        card.heard(beat)
            if any(clicks for *_, clicks in cards):
                state = user.GetAsyncKeyState(2 if user.GetSystemMetrics(23) else 1)  # (left and right swapped)
                pressed = bool(state & 0x8000)
                if (pressed or state & 1) and not down:
                    p = (ctypes.c_long * 2)()
                    user.GetCursorPos(ctypes.byref(p))
                    for card, _, clicks in cards:
                        if clicks:
                            card.clicked(p[0], p[1])
                down = pressed
            time.sleep(self.EVERY_S)


senses = Senses()
