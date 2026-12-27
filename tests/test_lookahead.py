"""Strict mode with a longer delay (lookahead.py): on made-up pictures, without a screen or a graphics card."""
import threading
import time
import unittest

import cv2
import numpy as np

from censor.lookahead import Box, Film, Take
from censor.tracking import Pyramid

W, H = 640, 360


def ground(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    big = cv2.GaussianBlur(rng.integers(0, 255, (H + 80, W + 400, 3), np.uint8), (0, 0), 3)
    return cv2.normalize(big, None, 20, 235, cv2.NORM_MINMAX)


class Card:
    """What a Film needs of gpu_draw.Card."""

    def __init__(self):
        self.ahead, self.kept, self.dropped = False, [], []

    def keep(self, image, when):
        self.kept.append(when)

    def drop(self, image):
        self.dropped.append(id(image))


class Screen:
    """A picture that moves 4 px to the right each time (or whatever `make` gives)."""

    def __init__(self, make, every=0.02):
        self.make, self.every, self.n, self.next = make, every, -1, 0.0
        self.changed, self.when, self.image = False, 0.0, None

    def grab(self):
        now = time.perf_counter()
        self.changed = now >= self.next
        if self.changed:
            self.n, self.next, self.when = self.n + 1, now + self.every, now
            self.image = self.make(self.n)
        return self.image


class Film_(Film):
    """Without its threads: a test takes the steps itself."""

    def __init__(self, delay=1.0):
        self.card, self.delay, self.error = Card(), delay, None
        self.composed = []
        self._compose = lambda take, skipped, again: self.composed.append((take, again))
        self._cond = threading.Condition()
        import collections
        self._coming, self._takes, self._jobs = collections.deque(), collections.deque(), collections.deque()
        self._made, self._stopping, self.went_back, self.thinned = {}, False, 0, 0
        self.wait_from = self.wait_s = 0.0

    def decide(self, take, boxes=(), outlines=(), made=None):
        take.pyr = take.pyr or Pyramid(take.image)
        self.put(take, [Box(tuple(b), "x") for b in boxes], list(outlines), take.when if made is None else made, {"merge": False})

    def work(self):
        while self._jobs:
            take, boxes, shapes = self._jobs.popleft()
            takes = list(self._takes)
            self._go_back(takes[:takes.index(take) + 1], boxes, shapes)


def strip(n, step=4, seed=1):
    """n pictures of something moving `step` px to the right each time."""
    g = ground(seed)
    return [Take(g[20:20 + H, 200 - step * k:200 - step * k + W].copy(), 100.0 + k / 60) for k in range(n)]


class GoingBack(unittest.TestCase):
    def test_a_late_find_goes_back_along_its_motion(self):
        film, takes = Film_(), strip(12)
        for t in takes[:-1]:
            film.decide(t)
        film.decide(takes[-1], [(300, 150, 80, 60)])
        film.work()
        for k, t in enumerate(takes):
            (b,) = [b.rect for b in t.all()]
            x = 300 - 4 * (11 - k)
            self.assertTrue(x - 7 <= b[0] <= x and x + 80 <= b[0] + b[2] <= x + 87, (k, b))  # a little wider
            self.assertTrue(143 <= b[1] <= 150 and 210 <= b[1] + b[3] <= 217, (k, b))

    def test_a_plain_thing_on_a_page_is_followed_back_too(self):
        """Nothing to hold on to inside it, and it turns round."""
        film, places = Film_(), [(int(250 + 90 * np.sin(k / 4)), int(120 + 60 * np.sin(k / 2.5))) for k in range(26)]
        page, takes = ground(1)[:H, :W], []
        for k, (x, y) in enumerate(places):
            page_ = page.copy()
            page_[y:y + 80, x:x + 80] = (200, 120, 220)
            takes.append(Take(page_, 100.0 + k / 60))
        for t in takes[:-1]:
            film.decide(t)
        film.decide(takes[-1], [(*places[-1], 80, 80)])
        film.work()
        for (x, y), t in zip(places, takes):
            (b,) = [b.rect for b in t.all()]
            self.assertTrue(b[0] <= x and b[1] <= y and b[0] + b[2] >= x + 80 and b[1] + b[3] >= y + 80, (b, x, y))
            self.assertLess(b[2] * b[3], 1.8 * 80 * 80)

    def test_not_into_the_scene_before(self):
        film, takes = Film_(), strip(6, seed=1) + strip(6, seed=2)
        takes[6].cut = True
        for t in takes[:-1]:
            film.decide(t)
        film.decide(takes[-1], [(300, 150, 80, 60)])
        film.work()
        self.assertEqual([len(t.all()) for t in takes], [0] * 6 + [1] * 6)

    def test_a_picture_that_came_in_later_is_told_without_a_cut(self):
        film, takes = Film_(), strip(10, step=0)
        photo = ground(5)[:120, :160]
        for t in takes[5:]:
            t.image[100:220, 200:360] = photo  # (a photo that opens on a page)
        for t in takes[:-1]:
            film.decide(t)
        film.decide(takes[-1], [(230, 120, 90, 80)])
        film.work()
        self.assertEqual([len(t.all()) for t in takes], [0] * 5 + [1] * 5)

    def test_it_stops_where_it_was_censored_already(self):
        film, takes = Film_(), strip(10, step=0)
        for k, t in enumerate(takes):
            film.decide(t, [(300, 150, 80, 60)] if k < 4 or k == 9 else [])
        film.work()
        self.assertEqual([len(t.all()) for t in takes], [1] * 10)
        self.assertEqual(film.went_back, 5)

    def test_what_was_put_together_stays_as_it_is(self):
        film, takes = Film_(), strip(8)
        for t in takes[:-1]:
            film.decide(t)
        for t in takes[:5]:
            t.done = t.version
        film.decide(takes[-1], [(300, 150, 80, 60)])
        film.work()
        self.assertEqual([len(t.all()) for t in takes], [0] * 5 + [1] * 3)

    def test_plain_pictures_are_covered_too(self):
        """Nothing to follow in them: it stays where it is, and grows a little."""
        film = Film_()
        takes = [Take(np.full((H, W, 3), 120, np.uint8), 100.0 + k / 60) for k in range(8)]
        for t in takes[:-1]:
            film.decide(t)
        film.decide(takes[-1], [(300, 150, 80, 60)])
        film.work()
        for t in takes:
            (b,) = [b.rect for b in t.all()]
            self.assertTrue(b[0] <= 300 and b[1] <= 150 and b[0] + b[2] >= 380 and b[1] + b[3] >= 210)

    def test_an_outline_goes_back_and_each_picture_gets_the_one_before_and_after(self):
        film, takes = Film_(), strip(12)
        first, second = np.zeros((4, 4)), np.ones((4, 4))
        for k, t in enumerate(takes):
            x = 200 + 4 * k
            mine = [] if k < 5 else [((x, 150, 80, 60), first)] if k < 11 else [((x, 150, 80, 60), second)]
            film.decide(t, [(x, 150, 80, 60)], mine, takes[4].when if k < 11 else takes[10].when)
        film.work()
        got = ["".join(sorted("1" if p is first else "2" for _, p in t.outlines)) for t in takes]
        self.assertEqual(got[:4], ["1"] * 4)          # the first one made is the nearest
        self.assertEqual(got[4:10], ["12"] * 6)       # between the two: both
        self.assertEqual(got[11], "2")
        for k, t in enumerate(takes):
            for r, _ in t.outlines:
                self.assertLessEqual(abs(r[0] - (200 + 4 * k)), 4)

    def test_a_doubt_stays_on_its_own_picture_and_goes_when_its_turned_down(self):
        film, takes = Film_(), strip(8, step=0)
        for k, t in enumerate(takes):
            t.pyr = Pyramid(t.image)
            sure, unsure = Box((100, 100, 60, 60), "x"), Box((300, 150, 80, 60), None, unsure=True)
            film.put(t, [sure] + ([unsure] if k >= 5 else []), [], t.when, {"merge": False})
        film.work()
        self.assertEqual([len(t.all()) for t in takes], [1] * 5 + [2] * 3)
        takes[5].done = takes[5].version
        film.refuse([(302, 152, 78, 60)])
        self.assertEqual([len(t.all()) for t in takes], [1] * 5 + [2, 1, 1])  # (one's up already)
        film.refuse([(100, 100, 60, 60)])  # (what's sure isn't touched)
        self.assertEqual([len(t.all()) for t in takes], [1] * 5 + [2, 1, 1])


class InTime(unittest.TestCase):
    """The real threads, at real speed."""

    def play(self, scan_s, delay, seconds, every=1 / 60):
        put, wake = [], threading.Event()

        def scan(image):
            time.sleep(scan_s)
            return []
        g = ground(3)
        screen = Screen(lambda n: g[20:20 + H, 200 - n % 100:200 - n % 100 + W].copy(), every)
        film = Film("test", screen, Card(), scan, lambda take, skipped, again: again or put.append((time.perf_counter(), take.when)),
                    wake, delay, lambda a, b: False)
        end, decided = time.perf_counter() + seconds, []
        try:
            while time.perf_counter() < end:
                take = film.next()
                if take is None:
                    wake.wait(0.02)
                    wake.clear()
                    continue
                take.pyr = Pyramid(take.image)
                film.put(take, [], [], take.when, {"merge": False})
                decided.append(take.when)
        finally:
            film.stop()
        return film, screen, decided, put

    def test_every_picture_in_order_and_in_time(self):
        film, screen, decided, put = self.play(0.004, 0.2, 1.2)
        self.assertEqual(decided, sorted(decided))
        self.assertEqual([w for _, w in put], sorted(w for _, w in put))
        self.assertGreater(len(put), 0.75 * (screen.n - 13))
        self.assertLess(np.percentile([t - w for t, w in put], 90), 0.2)  # before it has to go up

    def test_slow_scans_thin_it_out_evenly(self):
        film, screen, decided, put = self.play(0.04, 0.4, 1.6)
        self.assertGreater(film.thinned, 0)
        self.assertGreater(len(put), 12)
        self.assertLess(np.median([t - w for t, w in put]), 0.5)

    def test_a_dead_screen_is_reported(self):
        class Dead(Screen):
            def grab(self):
                raise OSError("gone")
        film = Film("test", Dead(None), Card(), lambda f: [], lambda *a: None, threading.Event(), 0.2, lambda a, b: False)
        time.sleep(0.1)
        with self.assertRaises(OSError):
            film.next()
        film.stop()

    def test_a_failed_drawing_is_reported(self):
        def broken(*_):
            raise RuntimeError("card gone")
        g, wake = ground(3)[:H, :W], threading.Event()
        film = Film("test", Screen(lambda n: g.copy()), Card(), lambda f: [], broken, wake, 0.1, lambda a, b: False)
        with self.assertRaises(RuntimeError):
            for _ in range(60):
                take = film.next()
                if take is None:
                    time.sleep(0.01)
                else:
                    take.pyr = Pyramid(take.image)
                    film.put(take, [], [], take.when, {"merge": False})
        film.stop()


class OwnFinds(unittest.TestCase):
    def test_within(self):
        from censor.worker import _within
        self.assertTrue(_within((100, 100, 170, 170), [(0, 0, 50, 50), (99, 101, 172, 168)]))
        self.assertFalse(_within((100, 100, 170, 170), [(90, 90, 178, 200)]))      # 2 px short on the right
        self.assertFalse(_within((100, 100, 170, 170), [(100, 100, 100, 170), (190, 100, 100, 170)]))
        self.assertFalse(_within((100, 100, 170, 170), []))


if __name__ == "__main__":
    unittest.main()
