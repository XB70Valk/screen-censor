"""Strict mode with time to spare ([overlay] strict_delay_ms from AHEAD_S up).

With a short delay a picture is censored with what's known when its own scan is done. With a longer
one it can wait for what comes after it, and that's what this is for:

  Film        takes every new picture off the screen, keeps a copy on the graphics card and has them
              scanned one after the other, on threads of its own: while one is being decided, the next
              is already looked at, so a slow moment costs no pictures.
  the loop    (worker.py) decides about each picture in turn, as always, and writes down what's to be
              censored on it (Take).
  going back  what turns up on a picture and wasn't censored on the one before is followed back, picture
              by picture, through the ones that still wait: a part the detector only sees when it has
              turned to the front is covered from the moment it came in. Outlines go back too, so a
              censor has its exact shape from its first picture on.
  putting     a picture is only put together (COMPOSE_S before it goes up) with all that's known by then.
  together
"""
from __future__ import annotations

import collections
import threading
import time
from typing import NamedTuple

import numpy as np

from .regions import _covered, _iou
from .tracking import Pyramid, alike, move, nearby

AHEAD_S = 0.1        # the delay this starts at: less isn't enough to go back much
COMPOSE_S = 0.03     # a picture is put together this long before it goes up
GAP_S = 1 / 75       # pictures aren't taken faster than this, however fast the monitor is
BACKLOG = 0.35       # this share of the delay may be waiting to be scanned and decided; more is thinned out
COVERED = 0.9        # a box this much covered on the picture before needn't go back any further
LOST = 15            # a box whose motion can't be told goes back this many pictures more, and grows a little
SAME = 0.9           # a step back whose picture is less alike than this is looked for again
GROW_PX = 0.4        # what goes back gets this much wider on every side with each picture: small errors add up
STILL_S = 0.05       # how often a picture that stays up is looked at again (its look may have changed)


class Box(NamedTuple):
    """Something to censor on a picture."""
    rect: tuple
    kind: str | None = None      # what was found there
    grid: tuple = (0.0, 0.0)     # where its mosaic starts (regions.RegionHold.grid)
    text: bool = False           # blocked words
    unsure: bool = False         # covered until it has been looked at closer: only on its own picture


class Take:
    """One picture, between the screen and the window."""

    def __init__(self, image: np.ndarray, when: float):
        self.image, self.when = image, when
        self.dets: list | None = None      # what its scan found (None: not scanned yet)
        self.pyr: Pyramid | None = None
        self.cut = False                   # the first of a new scene
        self.motion = None                 # how the picture moved since the one before (the loop's)
        self.boxes: list[Box] | None = None      # None: not decided yet
        self.back: list[Box] = []          # what later pictures gave it
        self.outlines: list = []           # [(rect, outline)]
        self.rest: dict = {}               # what else the drawing needs (worker.make_scene's arguments)
        self.sent: tuple = ([], set())     # what already went back from here: boxes, outlines
        self.version = self.done = 0       # changes; the version that was put together last

    def all(self) -> list[Box]:
        return (self.boxes or []) + self.back


class Film(threading.Thread):
    """The pictures between the screen and the window, oldest first."""

    def __init__(self, name: str, grabber, card, scan, compose, wake: threading.Event, delay: float, same):
        """scan(image) -> what's found on it. compose(take): put it together and hand it to the card, on
        this one's own thread. wake: set when there's a picture for the loop (next). same(a, b): whether
        two pictures are the same."""
        super().__init__(name=f"{name} film", daemon=True)
        self.card, self.delay, self.error = card, delay, None
        self._grabber, self._scan, self._compose, self._wake, self._same = grabber, scan, compose, wake, same
        self._cond = threading.Condition()
        self._coming: collections.deque[Take] = collections.deque()  # not decided yet
        self._takes: collections.deque[Take] = collections.deque()   # decided; the last ones stay a while
        self._scanning_since = 0.0
        self._jobs: collections.deque = collections.deque()          # (take, boxes, outlines) to go back from
        self._made: dict = {}              # id(outline) -> (outline, when the picture it was made on was up)
        self._new = threading.Event()
        self._stopping = False
        self.wait_from, self.wait_s = 0.0, 0.0  # new content from this moment on waits this long at most (small parts)
        self.runs, self.busy_s = 0, 0.0
        self.thinned = self.went_back = 0
        card.ahead = True
        self._others = [threading.Thread(target=self._told, args=(t,), name=f"{name} {n}", daemon=True)
                        for t, n in ((self._run_scans, "scan ahead"), (self._run_back, "going back"),
                                     (self._run_compose, "putting together"))]
        for t in (self, *self._others):
            t.start()

    def stop(self) -> None:
        """(A scan that's under way isn't waited for.)"""
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        self._new.set()
        for t in (self, self._others[1], self._others[2]):
            t.join(2.0)
        self.card.ahead = False
        with self._cond:  # (the worker keeps the last one a while: not its pictures as well)
            for kept in (self._coming, self._takes, self._jobs, self._made):
                kept.clear()

    def stuck(self, now: float, limit: float) -> bool:
        """Whether a scan has been under way for longer than this."""
        since = self._scanning_since
        return bool(since) and now - since > limit

    # --- taking pictures
    def run(self) -> None:
        last, late, taken = None, None, -1.0
        try:
            while not self._stopping:
                image = self._grabber.grab()
                now = time.perf_counter()
                if self._grabber.changed:
                    late = (image, getattr(self._grabber, "when", 0.0) or now)
                if late is not None and last is not None and (late[0] is last or self._same(late[0], last)):
                    late = None  # nothing really changed (Windows may well report the copy itself going up)
                if late is not None and late[1] - taken >= GAP_S * 0.9 or late is not None and now - taken >= GAP_S * 1.5:
                    if self._add(Take(*late)):
                        last, taken, late = late[0], late[1], None
                self._new.clear()
                pause = 0.004 if late is None else 0.002
                if hasattr(self._grabber, "wait"):  # (test stand-ins for the screen don't have it)
                    self._grabber.wait(pause, self._new, True)
                else:
                    self._new.wait(pause)
        except Exception as e:
            self._tell(e)

    def _tell(self, e: Exception) -> None:
        """(The loop reports it and starts over: next().)"""
        self.error = e
        self._wake.set()

    def _told(self, run) -> None:
        try:
            run()
        except Exception as e:
            self._tell(e)

    def _add(self, take: Take) -> bool:
        with self._cond:
            most = max(4, int(BACKLOG * self.delay / GAP_S))
            if len(self._coming) >= most:
                # too much at once: every other one that's still to be scanned goes, so it stays even
                keep, drop = collections.deque(), []
                for n, t in enumerate(self._coming):
                    (drop if n and t.dets is None and n % 2 else keep).append(t)
                if not drop:
                    return False  # (this one's tried again: the newest picture is never left out)
                self._coming, self.thinned = keep, self.thinned + len(drop)
                for t in drop:
                    self.card.drop(t.image)
        self.card.keep(take.image, take.when)
        with self._cond:
            self._coming.append(take)
            self._cond.notify_all()
        return True

    def _run_scans(self) -> None:
        while True:
            with self._cond:
                take = next((t for t in self._coming if t.dets is None), None)
                while take is None and not self._stopping:
                    self._cond.wait()
                    take = next((t for t in self._coming if t.dets is None), None)
                if self._stopping:
                    return
                self._scanning_since = t0 = time.perf_counter()
            try:
                dets = self._scan(take.image)
            except Exception as e:  # (as worker._Scanner does)
                print(f"[{self.name}] scan error: {str(e)[:160]}")
                dets = []
            with self._cond:
                take.dets, self._scanning_since = dets, 0.0
                self.runs, self.busy_s = self.runs + 1, self.busy_s + time.perf_counter() - t0
            self._wake.set()

    # --- the loop's side
    def next(self) -> Take | None:
        """The next picture whose scan is done, in order."""
        if self.error is not None:
            raise self.error
        with self._cond:
            if self._coming and self._coming[0].dets is not None:
                return self._coming.popleft()
        return None

    @property
    def ready(self) -> bool:
        coming = self._coming
        return bool(coming) and coming[0].dets is not None

    def put(self, take: Take, boxes: list[Box], outlines: list, made: float, rest: dict) -> None:
        """What's to be censored on it, as far as it's known now (again, when that changed). made: when
        the picture the outlines it didn't have yet were made on was up."""
        with self._cond:
            first = take.boxes is None
            if not first and boxes == take.boxes and rest == take.rest and _same_items(outlines, take.outlines):
                return
            for _, line in outlines:
                self._made.setdefault(id(line), (line, made))
            take.boxes, take.outlines, take.rest = boxes, list(outlines), rest
            take.version += 1
            before = self._takes[-1] if self._takes else None
            if first:
                self._takes.append(take)
            elif len(self._takes) > 1:
                before = self._takes[-2]
            if before is not None and before is not take and not take.cut and not before.done:
                old, sent, lines = [b.rect for b in before.all()], *take.sent
                more = [b for b in boxes if not b.unsure and _covered(b.rect, old) < COVERED
                        and _covered(b.rect, sent) < 0.97]
                had = {id(p) for _, p in before.outlines}
                shapes = [(r, p) for r, p in outlines if id(p) not in had and id(p) not in lines]
                if more or shapes:
                    sent += [b.rect for b in more]
                    lines.update(id(p) for _, p in shapes)
                    self._jobs.append((take, more, shapes))
            self._cond.notify_all()

    def refuse(self, rects: list) -> None:
        """Looked at closer, these are nothing: off the pictures still waiting, if all that was there was
        the doubt."""
        with self._cond:
            for t in reversed(self._takes):
                if t.done:
                    break
                keep = [b for b in t.boxes if not b.unsure or not any(_iou(b.rect, r) > 0.3 for r in rects)]
                if len(keep) < len(t.boxes):
                    t.boxes, t.version = keep, t.version + 1
                if t.cut:
                    break

    # --- going back
    def _run_back(self) -> None:
        while True:
            with self._cond:
                while not self._jobs and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                take, boxes, shapes = self._jobs.popleft()
                takes = list(self._takes)
            try:
                self._go_back(takes[:takes.index(take) + 1], boxes, shapes)
            except ValueError:
                pass  # (that picture has left already)
            except Exception as e:
                print(f"[{self.name}] couldn't follow a find back: {type(e).__name__}: {str(e)[:120]}")

    def _go_back(self, takes: list, boxes: list, shapes: list) -> None:
        """Follow these from the last of takes back through the ones before it."""
        lost = [0] * len(boxes)
        after = takes[-1]
        for steps, take in enumerate(reversed(takes[:-1]), 1):
            wider = round(steps * GROW_PX)
            if after.cut or after.pyr is None or take.pyr is None or not (boxes or shapes) or self._stopping:
                return
            moved = _steps([b.rect for b in boxes] + [r for r, _ in shapes], after.pyr, take.pyr)
            now_boxes, now_lost, now_shapes = [], [], []
            for b, n in zip(boxes, lost):
                step, away = moved[b.rect]
                if step is None and away:
                    continue  # there's another picture here: it came in after this one
                r = move(b.rect, *(step or (0.0, 0.0, 1.0 if n < 1 else 1.02)), take.pyr.width, take.pyr.height)
                n = 0 if step is not None else n + 1
                if r is None or n > LOST:
                    continue
                dx, dy = (step or (0.0, 0.0))[:2]
                now_boxes.append(b._replace(rect=r, grid=(b.grid[0] + dx, b.grid[1] + dy)))
                now_lost.append(n)
            for r, line in shapes:
                step, away = moved[r]
                if step is None and away:
                    continue
                dx, dy = (step or (0.0, 0.0))[:2]
                now_shapes.append(((round(r[0] + dx), round(r[1] + dy), r[2], r[3]), line))
            boxes, lost, shapes = [], [], []
            with self._cond:
                if take.done:
                    return  # it's too late for this one and all before it
                have = [b.rect for b in take.all()]
                for b, n in zip(now_boxes, now_lost):
                    if _covered(b.rect, have) < COVERED:
                        # (only what's drawn: the wider it got, the more of the page behind it'd be followed)
                        take.back.append(b._replace(rect=_wider(b.rect, wider, take.pyr.width, take.pyr.height)))
                        boxes.append(b)
                        lost.append(n)
                        self.went_back += 1
                for r, line in now_shapes:
                    # the last one made before this picture and the first one made after it are both used:
                    # what changed in between is covered either way
                    after_it = self._made_at(line) > take.when
                    near = [k for k, (q, p) in enumerate(take.outlines) if _iou(q, r) > 0.4
                            and (p is line or (self._made_at(p) > take.when) == after_it)]
                    if any(take.outlines[k][1] is line or abs(self._made_at(take.outlines[k][1]) - take.when)
                           <= abs(self._made_at(line) - take.when) for k in near):
                        continue  # it has one made on a picture nearer to it, and so do the ones before
                    take.outlines = [o for k, o in enumerate(take.outlines) if k not in near] + [(r, line)]
                    shapes.append((r, line))
                if boxes or shapes:
                    take.version += 1
            after = take

    def _made_at(self, line) -> float:
        return self._made.get(id(line), (line, 0.0))[1]

    # --- putting together
    def _run_compose(self) -> None:
        shown = None
        while True:
            with self._cond:
                if self._stopping:
                    return
                now = time.perf_counter()
                due = [t for t in self._takes if not t.done and now >= t.when + self.delay - COMPOSE_S and not self._held(t, now)]
                if due:
                    take = due[-1]  # (if several are due, only the newest would be seen)
                    skipped = due[:-1]
                    for t in skipped:
                        t.done = -1
                elif shown is not None and (shown.version != shown.done or now - self._looked >= STILL_S):
                    take, skipped = shown, []
                else:
                    ahead = next((t.when + self.delay - COMPOSE_S - now for t in self._takes if not t.done), STILL_S)
                    self._cond.wait(min(STILL_S, max(0.001, ahead)))
                    continue
                again, version = take is shown and take.version == take.done, take.version
                self._looked = now
                take.done = version
            for t in skipped:
                self.card.drop(t.image)
            self._compose(take, skipped, again)
            shown = take
            with self._cond:
                while len(self._takes) > 1 and self._takes[0] is not take and self._takes[0].done:
                    self._takes.popleft()
                if len(self._made) > 400:
                    used = {id(p) for t in self._takes for _, p in t.outlines}
                    self._made = {k: v for k, v in self._made.items() if k in used}

    _looked = 0.0

    def _held(self, take: Take, now: float) -> bool:
        """Whether it waits for the small-content scan of what's new on it."""
        return bool(self.wait_from) and take.when >= self.wait_from - 0.02 and now - self.wait_from < self.wait_s


def _wider(r: tuple, by: int, width: int, height: int) -> tuple:
    x0, y0 = max(0, r[0] - by), max(0, r[1] - by)
    return x0, y0, min(width, r[0] + r[2] + by) - x0, min(height, r[1] + r[3] + by) - y0


def _same_items(a: list, b: list) -> bool:
    return len(a) == len(b) and all(p is q and tuple(r) == tuple(s) for (r, p), (s, q) in zip(a, b))


def _steps(rects: list, now: Pyramid, before: Pyramid) -> dict:
    """rect -> (how it moves from this picture to the one before, or None; whether there's another picture there)."""
    from .worker import _group_motion
    out, motion_of = {}, _group_motion(rects, now, before)
    for r in rects:
        if r in out:
            continue
        m = motion_of(r)
        # something plain (skin, a drawing) is told by its edges: they're part of what's compared
        seen = _wider(r, max(4, min(r[2], r[3]) // 12), now.width, now.height)
        good = alike(now, before, seen, *(m[:2] if m else (0, 0)), 2)
        if good < SAME:  # it isn't there: the motion was the background's, perhaps
            there = nearby(now, before, seen)
            better = alike(now, before, seen, *there, 2) if there is not None else -1.0
            if better > good + 0.05:
                m, good = (*there, 1.0), better
        away = good < 0.45 and alike(now, before, r, *(m[:2] if m else (0, 0)), 6) < 0.5  # (not: too dark to tell)
        out[r] = None if away else m, away
    return out
