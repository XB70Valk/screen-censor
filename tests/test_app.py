"""Offline tests of the parts a mistake in would weaken the censor or lose settings: no screen, sound or
network needed (nor a graphics card, but for Drawn, skipped without), and nothing outside a temporary folder is written.

    .venv\\Scripts\\python -m unittest discover tests
"""
import copy
import contextlib
import io
import os
import random
import re
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np

from censor import (api, audio, background, config, escalate, fileguard, gpu_draw, lively, regions, segment, shapes, tamper, tease,
                    worker)

EXAMPLE = (ROOT / "config.example.toml").read_text(encoding="utf-8")


class Mouse(unittest.TestCase):
    """What the mouse is on, and the steam it wipes away (the drawing itself: tools and EXPERIMENTS.md)."""
    BOX = (100, 100, 400, 300)

    def item(self, layers, intensity="light"):
        return gpu_draw.Item(self.BOX, layers, {"style": "steam", "intensity": intensity})

    def test_touching_follows_the_shape(self):
        oval = [(shapes.ELLIPSE, (300, 250, 200, 150), None), (shapes.PART, (0, 0, 0, 0), None)]
        half = np.zeros((30, 40), np.uint8)
        half[:, :20] = 255
        for layers, on, off in (
                ([(shapes.BOX, self.BOX, None)], [(100, 100), (499, 399), (97, 100)], [(90, 100), (505, 200)]),
                (oval, [(300, 250), (103, 250)], [(110, 110), (490, 390)]),
                ([(shapes.MASK, self.BOX, half)], [(150, 200), (299, 200)], [(310, 200), (450, 200)]),
                (oval[:1] + [(shapes.OUTLINE, self.BOX, half), (shapes.CUT, (0, 0, 0, 0), None)], [(150, 250)], [(110, 110), (400, 250)]),
                (oval + [(shapes.CLEAR, (300, 250, 50, 50), 4), (shapes.CARVE, (0, 0, 0, 0), None)], [(150, 250)], [(300, 250)])):
            item = self.item(layers)
            self.assertEqual([gpu_draw.touches(item, *p) for p in on], [True] * len(on), layers)
            self.assertEqual([gpu_draw.touches(item, *p) for p in off], [False] * len(off), layers)

    def test_real_shapes_are_touched_where_theyre_drawn(self):
        """covers() against the processor's own masks."""
        frame = np.zeros((600, 800, 3), np.uint8)
        rng = random.Random(5)
        for shape in ("rounded", "box"):
            for _ in range(20):
                boxes = [(rng.randint(20, 400), rng.randint(20, 300), rng.randint(60, 300), rng.randint(60, 250)) for _ in range(rng.randint(1, 3))]
                merged = regions.merge_touching(boxes)
                o = dict(config.DEFAULTS["overlay"], shape=shape)
                drawn, said = np.zeros((600, 800), bool), np.zeros((600, 800), bool)
                y, x = np.mgrid[0:600, 0:800] + 0.5
                built = (shapes.join_boxes(merged) if shape == "box" else shapes.build(merged, boxes, 800, 600))
                for (bx, by, bw, bh), m in built:
                    drawn[by:by + bh, bx:bx + bw] |= True if m is None else m > 127
                for i in worker.make_scene(frame, merged, boxes, o):
                    said |= gpu_draw.covers(i, x, y)
                self.assertLess(np.count_nonzero(drawn ^ said) / np.count_nonzero(drawn), 0.06)

    def wipe(self, steam, path, width=40.0, item=None, most=1.0, hz=60, t=100.0):
        """The mouse along these places, one a drawing. The trail then, and the time."""
        for at in path:
            x, y, w, h = self.BOX
            on = x <= at[0] < x + w and y <= at[1] < y + h
            last = steam.update(t, at, width, on, [item] if item else [], most)
            t += 1 / hz
        return np.frombuffer(last, np.float32).reshape(-1, 4), t

    @staticmethod
    def clear_at(trail, x, y):
        """What the shader makes of it."""
        best = 0.0
        for k, (tx, ty, r, c) in enumerate(trail.tolist()):
            if r == 0:
                break
            fx, fy, _, fc = trail[k - 1].tolist() if r > 0 else (tx, ty, r, c)
            wx, wy, px, py = tx - fx, ty - fy, x - fx, y - fy
            u = min(1.0, max(0.0, (px * wx + py * wy) / max(wx * wx + wy * wy, 1e-3)))
            if ((px - u * wx) ** 2 + (py - u * wy) ** 2) ** 0.5 < 0.5 * abs(r):
                best = max(best, fc + (c - fc) * u)
        return best

    def test_a_quick_wipe_has_no_gaps(self):
        for step in (5, 40, 90):  # px a drawing: 300, 2400 and 5400 px/s
            trail, _ = self.wipe(gpu_draw._Steam(), [(x, 250) for x in range(60, 500, step)])
            for x in range(105, 60 + (440 - 1) // step * step, 7):
                self.assertGreater(self.clear_at(trail, x, 250), 0.5, (step, x))
            self.assertEqual(self.clear_at(trail, 300, 320), 0.0)

    def test_a_wipe_stays_until_its_fogged_over(self):
        for step in (4, 13, 35):  # all of a long one, not only its last bit
            steam, there, x = gpu_draw._Steam(), [], 110
            for _ in range(66):  # 1.1 s
                there.append((x, 250))
                x += step
                if not 110 < x < 490:
                    step = -step
                    x += 2 * step
            trail, t = self.wipe(steam, there)
            self.assertGreater(self.clear_at(trail, *there[2]), 0.5)
            trail, _ = self.wipe(steam, [there[-1]], t=t + steam.FADE_S)
            self.assertEqual(trail[:, 3].max(), 0.0)

    def test_two_wipes_arent_joined(self):
        steam = gpu_draw._Steam()
        _, t = self.wipe(steam, [(x, 150) for x in range(110, 200, 10)])
        _, t = self.wipe(steam, [(x, 50) for x in range(200, 440, 20)], t=t)  # round the outside
        trail, t = self.wipe(steam, [(440, y) for y in range(50, 260, 20)], t=t)
        self.assertGreater(self.clear_at(trail, 440, 200), 0.5)
        self.assertEqual(self.clear_at(trail, 320, 200), 0.0)
        steam = gpu_draw._Steam()  # put somewhere else (a touch): not a stroke across
        trail, _ = self.wipe(steam, [(110, 110), (115, 110), (480, 390), (485, 390)], hz=240)
        self.assertEqual(self.clear_at(trail, 300, 250), 0.0)

    def test_after_shutting_it_starts_afresh(self):
        steam, t = gpu_draw._Steam(), 100.0
        rub = [(150 + k % 10 * 20, 250) for k in range(270)]  # 4.5 s: shut
        trail, t = self.wipe(steam, rub)
        self.assertGreater(steam.shut, t)
        trail, t = self.wipe(steam, [(150 + k % 10 * 3, 390) for k in range(180)], t=t)  # still rubbing, elsewhere
        trail, t = self.wipe(steam, [(150 + k * 3, 390) for k in range(12)], t=t)
        self.assertGreater(trail[:, 3].max(), 0.5)
        self.assertEqual(self.clear_at(trail, 200, 320), 0.0)

    def test_never_more_open_than_allowed(self):
        half = np.zeros((30, 40), np.uint8)
        half[:, :20] = 255
        rng = random.Random(2)
        for layers, there in (([(shapes.BOX, self.BOX, None)], (100, 500)), ([(shapes.MASK, self.BOX, half)], (100, 300))):
            for intensity, limit in config.TEASE_VISIBLE.items():
                item, see = self.item(layers, intensity), min(0.95, limit + 0.25)
                wild = [(rng.randint(101, there[1] - 1), rng.randint(101, 398)) for _ in range(100)]
                trail, _ = self.wipe(gpu_draw._Steam(), wild, 60.0, item, limit / see, hz=30)
                spots = [(x, y) for x in range(105, there[1], 14) for y in range(105, 400, 14)]
                shows = see * sum(self.clear_at(trail, *p) for p in spots) / len(spots)
                self.assertLessEqual(shows, limit * 1.05)
                self.assertGreater(shows, limit * 0.5)


class InFolder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.cfg = self.dir / "config.toml"
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        for module, name, value in ((tamper, "LOG_FILE", self.dir / "tamper.log"),
                                    (fileguard, "SNAPSHOT", self.dir / "accepted.json"),
                                    (audio, "STATE_FILE", self.dir / "muted.json")):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, value)

    def read(self) -> dict:
        return tomllib.loads(self.cfg.read_text(encoding="utf-8"))


class Teasing(unittest.TestCase):
    """The director, with a made-up clock and mouse: one censor at (100, 100), 300 x 300."""
    AREA, OFF, ON = (100, 100, 300, 300), (5000, 5000), (200, 200)

    def start(self, seed=1, style="pixelate", intensity="medium", **settings):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg["tease"].update({"enabled": True, "punish": "never", "surprises": False, **settings})
        cfg["overlay"].update(style=style, intensity=intensity)
        self.o, self.at, self.t = cfg["overlay"], self.OFF, 1000.0
        self.d = tease.Director(cfg, random.Random(seed), lambda: self.at)
        return self.d

    def run_for(self, seconds, areas=(AREA,), each=None):
        for _ in range(round(seconds * 20)):
            self.t += 0.05
            look = self.d.look(1, self.o, areas, {"FEMALE_BREAST_EXPOSED"}, self.t)
            if each:
                each(look)
        return look

    def until(self, act, limit=600):
        for _ in range(limit * 20):
            if self.d.act == act:
                return
            self.run_for(0.05)
        self.fail(f"never got to {act}")

    def test_off_changes_nothing(self):
        self.start(enabled=False)
        self.assertIs(self.run_for(5), self.o)

    def test_never_shows_more_than_allowed(self):
        show = {"nothing": 0.0, "little": 0.20, "more": 0.45}
        heavier = list(config.INTENSITY)
        for mood in config.TEASE_MOODS:
            for allowed, most in show.items():
                for style, intensity in (("pixelate", "medium"), ("black", "light"), ("veil", "max"), ("spotlight", "heavy")):
                    with self.subTest(mood=mood, show=allowed, style=style):
                        self.start(3, style, intensity, mood=mood, show=allowed, pace="fast")
                        self.o.update(pulse_peak=1.0, pulse_floor=0.5)  # must not reach a treat
                        own = config.TEASE_VISIBLE[intensity] if style in config.TEASE else 0.0

                        def check(k):
                            self.assertLessEqual(set(a for a in k if k[a] != self.o.get(a)), set(tease.KEYS))
                            treat = self.d.act == "treat" and "pulse_from" in k
                            if treat:  # only a treat may show more than your own style, and only as far as allowed
                                self.assertNotEqual(allowed, "nothing")
                                self.assertIn(k["style"], config.TEASE | {"curtain"})
                                self.assertLessEqual(config.TEASE_VISIBLE[k["intensity"]], max(most, own))
                                self.assertEqual((k["pulse_peak"], k["pulse_floor"], k["pulse_level"]), (None, 0.0, None))
                            elif k["style"] == style:
                                self.assertGreaterEqual(heavier.index(k["intensity"]), heavier.index(intensity))
                            else:
                                self.assertEqual(k["style"], "hearts")
                            self.assertRegex(k["say"], r"^[ -~]{0,30}$")
                        self.run_for(600, each=check)
                        self.assertGreater(self.d.status()["rounds"], 3)

    def test_reaching_during_a_dare_is_caught(self):
        self.start()
        self.until("dare")
        level = self.d.level
        for self.at in ((90, 90), self.ON):  # the mouse moves onto the censor
            look = self.run_for(0.3)
        self.assertEqual((self.d.act, look["intensity"], self.d.score["caught"]), ("caught", "max", 1))
        self.assertLessEqual(self.d.level, level)
        self.run_for(300)  # left lying there: not caught again and again
        self.assertEqual(self.d.score["caught"], 1)
        for self.at in ((90, 90), self.ON):
            self.until("dare")
            self.run_for(0.3)
        self.assertEqual(self.d.score["caught"], 2)

    def test_a_parked_mouse_isnt_reaching(self):
        self.start()
        self.at = self.ON
        self.run_for(300)
        self.assertEqual(self.d.score["caught"], 0)
        self.assertGreater(self.d.score["rounds"], 3)

    def test_cruel_says_yes_in_the_end(self):
        self.start(mood="cruel", pace="fast")
        noes = most = 0

        def count(_):
            nonlocal most
            most = max(most, self.d.noes)
        self.run_for(3600, each=count)
        self.assertGreater(self.d.score["treats"], 0)
        self.assertLessEqual(most, 6)
        self.assertGreater(self.d.score["denials"], self.d.score["treats"])

    def test_treats_for_the_mouse_say_so(self):
        self.start(mood="gentle", show="more", pace="fast")
        said = set()

        def listen(k):
            if self.d.act == "treat" and self.d.kind == "plain" and k["say"] and k["style"] in ("steam", "peek", "shy"):
                said.add((k["style"], k["say"]))
        self.run_for(7200, each=listen)
        self.assertEqual({"steam", "peek", "shy"}, {style for style, _ in said})
        for style, line in said:
            self.assertIn(line, tease.LINES[style])

    def test_everything_on_stays_within_its_limits(self):
        """Every setting, with a restless mouse: only treats may show more than your own style, up to the limit, and
        only the flat styles (nothing of the picture in them) punish."""
        flat, heavier = {look.get("style") for *_, look in tease.PUNISHMENTS.values()} - {None}, list(config.INTENSITY)
        self.assertLessEqual(flat, {"black", "static", "stripes", "label", "checker", "solid"})
        limit = {"nothing": 0.0, "little": 0.20, "more": 0.45, "lots": 0.60, "most": 0.75}
        self.assertEqual(set(limit), set(config.TEASE_SHOW))
        acts, kinds, penalties, tiers = set(), set(), set(), set()
        for n, (mood, (allowed, most)) in enumerate((m, x) for m in config.TEASE_MOODS for x in limit.items()):
            for m, (style, intensity) in enumerate((("pixelate", "light"), ("veil", "heavy"), ("spotlight", "medium"))):
                with self.subTest(mood=mood, show=allowed, style=style):
                    self.start(100 * m + n, style, intensity, mood=mood, show=allowed, pace="fast", punish="often", surprises=True)
                    own = config.TEASE_VISIBLE[intensity] if style in config.TEASE and style != "spotlight" else 0.0
                    hand = random.Random(n)

                    def check(k):
                        d = self.d
                        acts.add(d.act)
                        self.assertLessEqual({a for a in k if k[a] != self.o.get(a)}, set(tease.KEYS))
                        self.assertRegex(k["say"], r"^[ -~]{0,30}$")
                        self.assertNotIn("{", k["say"])
                        if d.act == "punish":
                            penalties.add(d.penalty)
                            self.assertIn(k["style"], {style} if style == "spotlight" else flat | {style})
                            if k["style"] == style != "spotlight":
                                self.assertEqual(k["intensity"], "max")
                        elif d.act == "treat" and "pulse_from" in k:
                            kinds.add(d.kind)
                            tiers.add(k["intensity"])
                            self.assertIn(k["style"], config.TEASE | {"curtain"})
                            self.assertEqual("opens" in k, k["style"] == "curtain")
                            self.assertLessEqual(config.TEASE_VISIBLE[k["intensity"]], max(most, own))
                            self.assertEqual((k["pulse_peak"], k["pulse_floor"], k["pulse_level"]), (None, 0.0, None))
                        elif d.act == "treat" and k["style"] == "hearts":
                            pass
                        else:
                            self.assertEqual(k["style"], style)
                            self.assertGreaterEqual(heavier.index(k["intensity"]), heavier.index(intensity))
                        if hand.random() < 0.02:  # now and then the mouse goes somewhere
                            self.at = (hand.randint(0, 700), hand.randint(0, 700)) if hand.random() < 0.4 else self.OFF
                    self.run_for(400, each=check)
        self.assertEqual(acts, {"hello", "build", "dare", "countdown", "treat", "denied", "caught", "rest", "punish",
                                "wheel", "offer", "freeze", "gamble"})
        self.assertEqual(penalties - {"workout"}, {k for k, (_, often, *_) in tease.PUNISHMENTS.items() if often})
        self.assertEqual(kinds, {*tease.KINDS, "jackpot"})
        self.assertEqual(tiers, set(tease.TIERS))

    def force(self, act, **settings):
        """A director with everything on, in this act right now."""
        self.start(**{"mood": "playful", "show": "most", "punish": "often", "surprises": True, **settings})
        self.run_for(0.2)
        self.d._enter(act, self.t, self.d.cfg["tease"])

    def touch(self, seconds=0.3):
        for self.at in ((90, 90), self.ON):
            look = self.run_for(seconds)
        return look

    def test_turning_treats_down_works_in_the_middle_of_one(self):
        self.force("treat")
        self.d._tier = 4
        self.assertEqual(self.run_for(0.2)["intensity"], "lightest")
        self.d.cfg["tease"]["show"] = "little"
        self.assertEqual(self.run_for(0.1)["intensity"], "max")
        self.d.cfg["tease"]["show"] = "nothing"
        self.assertEqual(self.run_for(0.1)["style"], "hearts")

    def test_climb_opens_step_by_step(self):
        for seed in range(200):
            self.force("treat")
            self.d.rng.seed(seed)
            self.d._more = 4
            self.run_for(0.05)
            if self.d.kind == "climb":
                break
        seen = []
        while self.d.act == "treat":
            seen.append(self.run_for(0.05)["intensity"])
        self.assertEqual(list(dict.fromkeys(seen[:-1])), list(tease.TIERS))

    def test_punishments_count(self):
        self.force("rest")
        s = self.d.cfg["tease"]
        self.d._punish(self.t, s, "time_out")
        until = self.d.until
        self.touch()
        self.assertEqual((self.d.act, self.d.until), ("punish", until + 5))
        self.d._punish(self.t, s, "sorry")
        self.run_for(5)
        left = self.d.until - self.t
        self.touch()  # a twitch: from the start again
        self.assertGreater(self.d.until - self.t, left + 3)
        self.d.level = 3
        self.d._punish(self.t, s, "back_to_one")
        self.assertEqual(self.d.level, 0)
        self.d._punish(self.t, s, "cancelled")
        self.d._enter("treat", self.t, s)
        self.assertEqual(self.run_for(0.1)["style"], "hearts")
        self.d._enter("dare", self.t, s)
        self.d._punish(self.t, s, "double")
        self.d._enter("dare", self.t, s)
        self.assertGreaterEqual(self.d.until - self.t, 24)
        self.d._enter("dare", self.t, s)
        self.assertLess(self.d.until - self.t, 24)  # only the next one

    def test_a_free_pass_forgives_once(self):
        self.force("dare")
        self.d.perks.add("pass")
        self.touch()
        self.assertEqual((self.d.act, self.d.score["caught"], self.d.perks), ("rest", 0, set()))
        self.d._enter("dare", self.t, self.d.cfg["tease"])
        self.touch()
        self.assertEqual(self.d.score["caught"], 1)

    def test_offers_red_light_and_bets(self):
        self.force("offer")
        self.touch()
        self.assertEqual((self.d.act, self.d._top_tier), ("treat", 0))  # took the small one
        self.force("offer")
        self.run_for(13.2)
        self.assertEqual((self.d.act, self.d.score["treats"]), ("treat", 1))
        self.assertGreater(self.d._top_tier, 0)
        self.force("freeze")
        self.run_for(2)
        self.at = (4000, 4000)  # it moved, wherever that was
        self.run_for(0.1)
        self.assertEqual((self.d.act, self.d.score["caught"]), ("caught", 1))
        ends = set()
        for seed in range(20):
            self.force("gamble")
            self.d.rng.seed(seed)
            self.touch(0.2)
            ends.add(self.d.act)
        self.assertEqual(ends, {"treat", "punish", "rest"})

    def test_with_words_off_there_are_none(self):
        """Whatever put them there, and with teasing on or off."""
        frame = np.zeros((600, 800, 3), np.uint8)
        for enabled in (True, False):
            for caption in config.CAPTIONS:
                self.start(4, enabled=enabled, words=False, follow_scene=True, show="most", punish="often")
                self.o["caption"] = caption
                w = worker.DetectWorker(self.d.cfg, {"left": 0, "top": 0, "width": 800, "height": 600}, 1)

                def words(k):
                    k = w._allowed(k)
                    line = worker.effects.caption_line(k, self.t)
                    return line or any(i.words for i in worker.make_scene(frame, [self.AREA], [self.AREA], k))
                self.run_for(60, each=lambda k: self.assertFalse(words(k)))
                self.assertEqual(config.chosen(self.d.cfg, "overlay", "caption"), "off")
                config.set_look(self.d.cfg, "caption", "off")
                self.assertFalse(self.d.cfg["tease"]["words"])
                config.set_look(self.d.cfg, "caption", "strict")  # whoever picks words wants to see them
                self.assertTrue(self.d.cfg["tease"]["words"])
                self.assertEqual(config.chosen(self.d.cfg, "overlay", "caption"), "strict")
                self.d.cfg["tease"]["enabled"] = False
                self.assertTrue(words(self.o))

    def test_your_own_curtain_opens(self):
        self.start(5, "curtain", mood="gentle", pace="fast", show="most")
        opened = []

        def check(k):
            self.assertEqual(k["style"], "curtain")
            if "opens" in k:
                self.assertEqual(self.d.act, "treat")
                self.assertGreater(k["opens"][1], k["opens"][0])
                opened.append(self.d.kind)
        self.run_for(1800, each=check)
        self.assertGreater(len(set(opened)), 3)

    def test_without_the_mouse_nothing_needs_it(self):
        self.start(3, mood="gentle", pace="fast", punish="often", surprises=True, show="most", follow_mouse=False)
        seen = set()
        self.run_for(3600, each=lambda _: seen.add((self.d.act, self.d.penalty, self.d.kind)))
        self.assertFalse({a for a, _, _ in seen} & {"offer", "freeze", "gamble", "caught"})
        self.assertNotIn("sorry", {p for _, p, _ in seen})
        self.assertNotIn("still", {k for _, _, k in seen})
        self.assertNotIn("workout", {p for _, p, _ in seen})
        self.start(3, mood="gentle", pace="fast", show="most", follow_mouse=False)
        styles = set()
        self.run_for(3600, each=lambda k: styles.add(k["style"]))
        self.assertIn("tiles", styles)
        self.assertFalse(styles & {"steam", "smoke", "peek"})

    def steam(self, **settings):
        """In a treat that's steam, for as long as the test needs it."""
        self.force("treat", **{"mood": "playful", "punish": "sometimes", **settings})
        self.d._make_treat(self.d.cfg["tease"], self.o)
        self.d.kind, self.d._plan, self.d._top_tier, self.d.until = "plain", [(0.0, "steam", 3)], 3, self.t + 1000
        self.run_for(0.1)

    def wipe(self, seconds):
        """Rubs over the censor, and what was said meanwhile."""
        said = []
        for k in range(round(seconds * 20)):
            self.at = (150 + k % 10 * 20, 200)
            said.append(self.run_for(0.05)["say"])
            if self.d.act == "punish":
                break
        return said

    def test_wiping_too_much_is_a_workout(self):
        for mood in config.TEASE_MOODS:
            with self.subTest(mood=mood):
                self.steam(mood=mood)
                limit = tease._MOODS[mood]["wipe"]
                self.wipe(limit * 0.5)
                self.assertEqual(self.d.act, "treat")
                said = self.wipe(limit)
                self.assertTrue(set(said) & set(tease.LINES["easy"]))  # warned first
                self.assertEqual((self.d.act, self.d.penalty, self.d.score["workouts"]), ("punish", "workout", 1))
                k = self.run_for(0.1)
                self.assertEqual(k["style"], "black")
                self.assertIn(k["say"], tease.LINES["wiped"])
                k = self.run_for(3)
                self.assertRegex(k["say"], r"^[ -~]{5,30}$")
                self.assertTrue(k["say"].startswith(self.d.status()["task"]), k["say"])
                self.run_for(self.d.until - self.t + 0.1)
                self.assertEqual(self.d.act, "rest")
                self.assertIn(self.d._line, tease.LINES["done"])

    def test_a_little_wiping_is_fine(self):
        self.steam()
        for _ in range(10):  # a second at a time, with time in between
            self.wipe(1.0)
            self.run_for(4)
        self.assertEqual((self.d.act, self.d.score["workouts"]), ("treat", 0))
        self.steam()
        self.at = self.ON
        self.run_for(30)  # only lying there isn't wiping
        self.assertEqual(self.d.score["workouts"], 0)
        self.at = self.OFF
        for k in range(200):  # nor is moving beside it
            self.at = (900 + k % 10 * 20, 200)
            self.run_for(0.05)
        self.assertEqual(self.d.score["workouts"], 0)

    def test_no_workout_when_punishments_are_off(self):
        self.steam(punish="never")
        self.assertFalse(set(self.wipe(20)) & set(tease.LINES["easy"]))
        self.assertEqual((self.d.act, self.d.score["punished"]), ("treat", 0))
        self.steam(words=False)  # it couldn't say what to do: one of the others
        for k in range(200):
            self.at = (150 + k % 10 * 20, 200)
            self.run_for(0.05)
            if self.d.act == "punish":
                break
        self.assertEqual(self.d.act, "punish")
        self.assertNotEqual(self.d.penalty, "workout")

    def test_a_workout_waits_for_the_mouse_and_is_seen_through(self):
        self.force("rest")
        s = self.d.cfg["tease"]
        self.d._punish(self.t, s, "workout")
        self.run_for(5)
        left = self.d.until - self.t
        for k in range(100):  # 5 s of moving, wherever that is
            self.at = (4000 + k * 10, 4000)
            look = self.run_for(0.05)
        self.assertAlmostEqual(self.d.until - self.t, left, delta=0.7)
        self.assertIn(look["say"], tease.LINES["workout"])
        for k in range(20 * 200):  # but not for ever
            self.at = (4000 + k % 50 * 10, 4000)
            self.run_for(0.05)
        self.assertNotEqual(self.d.act, "punish")
        self.d._punish(self.t, s, "workout")
        self.run_for(5, areas=())  # nothing censored any more: the others stop then, this one goes on
        self.assertEqual((self.d.act, self.d.penalty), ("punish", "workout"))
        self.run_for(150, areas=())
        self.assertEqual(self.d.act, "away")
        self.d._punish(self.t, s, "lights_out")
        self.run_for(5, areas=())
        self.assertEqual(self.d.act, "away")

    def test_workouts_get_harder_up_to_a_limit(self):
        self.force("rest", mood="cruel")
        s, longest = self.d.cfg["tease"], 0
        for n in range(200):
            self.d._punish(self.t, s, "workout")
            words, many, each = next(w for w in tease.WORKOUTS if w[0] == self.d._last_task)
            count = int(re.search(r"\d+", self.d.task)[0])
            self.assertEqual(count, round(many * 1.7 * min(1.5, 1 + 0.25 * n)))
            self.assertLessEqual(len(self.d.task) + 7, 30)
            longest = max(longest, self.d._lasts)
        self.assertLess(longest, 120)

    def test_a_trembling_mouse_isnt_moving(self):
        for n in range(20):
            self.force("freeze")
            self.d.rng.seed(n)
            self.at = self.ON
            self.run_for(1.0)
            shake = random.Random(n)
            while self.d.act == "freeze":
                self.at = (200 + shake.randint(0, 1), 200 + shake.randint(0, 1))
                self.run_for(0.05)
            self.assertEqual(self.d.score["caught"], 0)
        self.force("freeze")
        self.run_for(2)
        for k in range(20):  # slowly is moving, though
            self.at = (4000 + k, 4000)
            self.run_for(0.05)
        self.assertEqual(self.d.score["caught"], 1)

    def test_only_the_censor_itself_can_be_touched(self):
        """The areas are boxes; what's drawn isn't."""
        def run(seconds):
            for _ in range(round(seconds * 20)):
                self.t += 0.05
                self.d.look(1, self.o, [self.AREA], set(), self.t, lambda x, y: x < 200 or x > 400)
        for at, act in (((300, 200), "dare"), ((150, 200), "caught"), ((420, 200), "caught")):  # in the box but beside it; on it; past the box
            self.force("dare")
            self.at = (at[0], 90)
            run(0.3)
            self.at = at
            run(0.5)
            self.assertEqual(self.d.act, act)

    def test_there_are_lines_enough(self):
        lines = [x for v in tease.LINES.values() for y in v for x in ([y] if isinstance(y, str) else y)]
        self.assertGreaterEqual(len(lines), 300)
        self.assertEqual(len(lines), len(set(lines)))
        for x in lines:
            self.assertRegex(x.replace("{n}", "120"), r"^[ -~]{1,30}$")
        self.start()
        picked = [self.d._pick(("build", 0)) for _ in range(120)]
        self.assertEqual(set(picked), set(tease.LINES["build"][0]))
        self.assertTrue(all(a != b for a, b in zip(picked, picked[1:])))
        self.d._room = 12  # a small censor: only short ones
        self.assertLessEqual(max(len(self.d._pick("denied")) for _ in range(50)), 12)

    def test_spinning_the_wheel(self):
        self.start(surprises=True)
        self.assertIn("nothing to spin", self.d.spin())
        self.run_for(1)
        self.assertIn("Round", self.d.spin())
        said = []
        self.run_for(5, each=lambda k: said.append(k["say"]))
        self.assertEqual(said[-1], self.d._wheel[-1][0])
        self.assertGreater(len(dict.fromkeys(said)), 5)
        self.run_for(10)
        self.until("build")
        self.assertIn("needs a rest", self.d.spin())

    def test_a_mouse_already_there_gets_a_moment(self):
        self.start()
        self.until("build")
        self.touch(0.5)
        self.d._enter("dare", self.t, self.d.cfg["tease"])
        self.run_for(0.3)
        self.at = self.OFF
        self.run_for(3)
        self.assertEqual((self.d.act, self.d.score["caught"]), ("dare", 0))

    def test_treats_show_nothing_while_escalated(self):
        self.start(mood="gentle", show="more", pace="fast")
        self.d.cfg["_escalated"] = True
        self.run_for(600, each=lambda k: self.assertNotIn(k["style"], config.TEASE))
        self.assertGreater(self.d.score["treats"], 0)

    def test_stops_when_nothing_is_censored(self):
        self.start()
        self.until("build")
        self.assertIs(self.run_for(5, areas=()), self.o)
        self.assertEqual(self.d.act, "away")
        self.run_for(0.1)
        self.assertEqual(self.d.act, "rest")  # not a stranger yet: no new hello

    def test_asking(self):
        self.start(mood="gentle")
        self.assertIn("nothing to ask", self.d.ask())
        answers = set()
        for seed in range(30):
            self.start(seed, mood="gentle")
            self.until("build")
            self.d.ask()
            answers.add(self.d.act)
            if self.d.act == "countdown":
                self.until("treat", 5)
        self.assertEqual(answers, {"countdown", "dare"})

    def test_the_file_guard_wants_it_switched_on_in_the_tray(self):
        self.assertTrue(fileguard.looser(fileguard.RULES["tease", "enabled"], False, True))
        self.assertTrue(fileguard.looser(fileguard.RULES["tease", "show"], "nothing", "little"))
        self.assertFalse(fileguard.looser(fileguard.RULES["tease", "show"], "more", "nothing"))
        self.assertTrue(fileguard.looser(fileguard.RULES["tease", "show"], "more", "most"))
        self.assertTrue(fileguard.looser(fileguard.RULES["tease", "follow_scene"], False, True))
        self.assertTrue(fileguard.looser(fileguard.RULES["tease", "uncover"], "never", "sometimes"))
        self.assertFalse(fileguard.looser(fileguard.RULES["tease", "uncover"], "often", "never"))
        for style in ("almost", "tiles", "searchlight", "tide", "steam", "shy", "puzzle", "smoke", "shatter", "hologram"):
            self.assertTrue(fileguard.looser(fileguard.RULES["overlay", "style"], "pixelate", style))
        self.assertTrue(fileguard.looser(fileguard.RULES["overlay", "damage"], False, True))
        parts = fileguard.RULES["overlay", "part_styles"]
        for old, new, loose in (({}, {"butts": "veil"}, True), ({}, {"butts": "black"}, False), ({"butts": "black"}, {}, True),
                                ({"butts": "lace"}, {}, False), ({"butts": "black"}, {"butts": "hearts"}, False), ({}, "veil", True),
                                ({"butts": "lace"}, {"butts": "veil", "feet": "blur"}, False)):
            self.assertEqual(fileguard.looser(parts, old, new), loose, f"{old} -> {new}")


    # --- following the scene, and parts left bare
    CALM, WILD = [("FEMALE_BREAST_EXPOSED", 0.01)], [("FEMALE_GENITALIA_EXPOSED", 0.1), ("MALE_GENITALIA_EXPOSED", 0.1), ("BUTTOCKS_EXPOSED", 0.1)]

    def watch(self, seconds, finds, each=None):
        """Every look for so long, and what changed: [(act, intensity before, after, what it said right then)]."""
        changes, was = [], None
        for _ in range(round(seconds * 20)):
            self.t += 0.05
            k = self.d.look(1, self.o, [self.AREA], {"FEMALE_BREAST_EXPOSED"}, self.t, None, finds)
            if each:
                each(k)
            if self.d.act in tease._FREE:
                if was is not None and was[0] != k["intensity"]:
                    changes.append((self.d.act, was[0], k["intensity"], k.get("say")))
                was = (k["intensity"],)
        return changes

    def test_heat_goes_by_what_shows_and_how_big(self):
        order = [[], [("FACE_FEMALE", 0.3)], [("BELLY_EXPOSED", 0.1)], [("FEMALE_BREAST_COVERED", 0.05)], self.CALM, [("FEMALE_BREAST_EXPOSED", 0.09)],
                 [("FEMALE_BREAST_EXPOSED", 0.09), ("BUTTOCKS_EXPOSED", 0.09)], [("FEMALE_GENITALIA_EXPOSED", 0.09), ("BUTTOCKS_EXPOSED", 0.09)], self.WILD]
        heats = [tease.heat(x) for x in order]
        self.assertEqual(heats, sorted(heats))
        self.assertEqual(heats[:2], [0.0, 0.0])
        self.assertLess(heats[4], tease.SCENES[0])
        self.assertGreater(heats[-1], tease.SCENES[-1] + tease.STICKY)
        self.assertLessEqual(tease.heat([(x, 1.0) for x in tease._HEAT]), 1.0)
        self.assertAlmostEqual(tease.heat([("FEMALE_BREAST_EXPOSED", 0.01)] * 2), tease.heat([("FEMALE_BREAST_EXPOSED", 0.02)]))

    def test_the_censor_follows_the_scene_and_says_so_every_time(self):
        names = list(config.INTENSITY)
        ups = downs = 0
        for seed in range(6):
            self.start(seed, follow_scene=True, show="lots", mood=("gentle", "playful", "cruel")[seed % 3])
            self.assertEqual(self.watch(3, self.CALM), [])  # not before it has looked for a while
            for finds in (self.CALM, self.WILD) * 3:
                changes = self.watch(90, finds)
                self.assertTrue(changes)
                for _, was, now, said in changes:
                    up = names.index(now) > names.index(was)
                    self.assertIn(said, tease.LINES["hotter" if up else "cooler"])
                    self.assertEqual(up, finds is self.WILD)
                    ups, downs = ups + up, downs + (not up)
                self.assertEqual(changes[-1][2], "max" if finds is self.WILD else "lightest")  # yours is medium: two steps
        self.assertGreater(min(ups, downs), 15)

    def test_a_scene_that_wavers_doesnt_flicker(self):
        self.start(3, follow_scene=True)
        rng = random.Random(1)
        edge = [("FEMALE_BREAST_EXPOSED", 0.09), ("BUTTOCKS_EXPOSED", 0.03)]
        changes = [c for _ in range(300) for c in self.watch(0.4, rng.choice((edge, self.CALM, self.WILD, [])))]
        self.assertLessEqual(len(changes), 120 / tease.SCENE_AGAIN_S)

    def test_your_own_intensity_is_the_middle(self):
        names = list(config.INTENSITY)
        for own in names:
            for style in ("pixelate", "black", "spotlight"):
                with self.subTest(own=own, style=style):
                    self.start(2, style, own, follow_scene=True)
                    seen = {x for f in (self.CALM, self.WILD) for _, a, b, said in self.watch(120, f) for x in (a, b)} | {own}
                    n = names.index(own)
                    want = {names[max(0, n - 2)], own, names[min(4, n + 2)]} if style == "pixelate" else {own}
                    self.assertLessEqual(want, seen)
                    self.assertLessEqual({names.index(x) for x in seen}, set(range(max(0, n - 2), n + 3)) if style == "pixelate" else {n})
                    self.assertEqual(self.d.status()["scene"] is None, style != "pixelate")

    def test_never_lighter_while_escalated(self):
        self.start(2, follow_scene=True, uncover="often", pace="slow")
        self.watch(90, self.CALM)
        self.d.cfg["_escalated"] = True
        names = list(config.INTENSITY)

        def check(k):
            self.assertGreaterEqual(names.index(k["intensity"]), names.index("medium"))
            self.assertNotIn("uncover", k)
        self.watch(0.1, self.CALM)
        self.watch(120, self.CALM, check)
        self.assertEqual(self.watch(90, self.WILD, check)[-1][2], "max")

    def test_a_part_is_left_bare_now_and_then(self):
        for uncover, mood, least, most in (("sometimes", "playful", 4, 26), ("often", "playful", 10, 70), ("often", "cruel", 10, 70), ("sometimes", "gentle", 4, 26)):
            with self.subTest(uncover=uncover, mood=mood):
                self.start(4, uncover=uncover, mood=mood, punish="often", show="lots", surprises=True)
                bare, after = {}, []

                def check(k):
                    if "uncover" in k:
                        self.assertIn(self.d.act, tease._FREE)
                        self.assertEqual(self.d.status()["uncovering"], True)
                        bare[k["uncover"]] = bare.get(k["uncover"], 0) + 0.05
                        after.append(None)
                    elif after and after[-1] is None:
                        after.append((self.d.act, k["say"]))
                self.watch(900, self.CALM, check)
                self.assertTrue(least <= len(bare) <= most, len(bare))
                low, high = tease._MOODS[mood]["stay"]
                self.assertTrue(all(low / 2 - 0.1 <= x <= high / 2 + 0.1 for x in bare.values()), bare)
                for act, said in filter(None, after):
                    self.assertIn(act, tease._FREE)
                    self.assertIn(said, tease.LINES["slipped"])
        self.start(4, "spotlight", uncover="often")
        self.watch(300, self.CALM, lambda k: self.assertNotIn("uncover", k))
        self.start(4)  # (off unless you ask for it)
        self.watch(300, self.CALM, lambda k: self.assertNotIn("uncover", k))

    def test_a_mouse_where_it_was_bare_gets_a_moment(self):
        self.start(4, uncover="often")
        while not (self.d._slip and self.d.act == "dare"):
            self.watch(0.05, self.CALM)
        while self.d._slip:
            self.watch(0.05, self.CALM)
        for x in range(8):  # it moves on for less than the moment it gets
            self.at = (200 + 9 * x, 200)
            self.watch(0.1, self.CALM)
        self.at = self.OFF
        self.watch(1, self.CALM)
        self.assertEqual(self.d.score["caught"], 0)

    def test_only_one_monitor_at_a_time(self):
        self.start(4, uncover="often")
        got = {1: set(), 2: set()}
        for _ in range(20 * 600):
            self.t += 0.05
            both = [self.d.look(who, self.o, [self.AREA], set(), self.t) for who in (1, 2)]
            self.assertLess(sum("uncover" in k for k in both), 2)
            for who, k in zip((1, 2), both):
                got[who] |= {k["uncover"]} if "uncover" in k else set()
        self.assertTrue(got[1] and got[2] and not got[1] & got[2])


class LeftBare(unittest.TestCase):
    """worker._Gap: which box isn't drawn while a part is left bare."""
    A, B, INSIDE = (100, 100, 200, 200), (500, 100, 200, 200), (150, 150, 60, 60)

    def test_one_part_and_its_doubles(self):
        gap, kinds = worker._Gap(), {self.A: "x", self.B: "y", self.INSIDE: "z", (110, 110, 150, 150): "x"}
        boxes = list(kinds)
        self.assertIs(gap.leave(None, boxes, [], kinds.get), boxes)
        got = {frozenset(gap.leave(n, boxes, [], kinds.get)) for n in range(60)}
        every = frozenset(boxes)
        self.assertIn(every - {self.B}, got)
        self.assertIn(every - {self.INSIDE}, got)
        self.assertIn(every - {self.A, (110, 110, 150, 150)}, got)  # held twice: neither; the other part in it stays
        self.assertNotIn(every, got)

    def test_it_follows_the_part_and_no_other(self):
        gap, moved = worker._Gap(), [self.A, self.B]
        left = gap.leave(1, moved, [], lambda b: None)
        self.assertEqual(len(left), 1)
        stays = moved.index(left[0])
        for _ in range(60):
            moved = [(x + 15, y + 4, w, h) for x, y, w, h in moved]
            self.assertEqual(gap.leave(1, moved, [], lambda b: None), [moved[stays]])
        other = [(3000, 900, 200, 200), (3300, 900, 200, 200)]  # another picture: all covered
        self.assertEqual(gap.leave(1, other, [], lambda b: None), other)
        self.assertEqual(gap.leave(1, moved, [], lambda b: None), moved)  # and it stays so, until the next one
        self.assertEqual(len(gap.leave(2, moved, [], lambda b: None)), 1)

    def test_blocked_words_are_never_bare(self):
        for n in range(20):
            gap = worker._Gap()
            self.assertEqual(gap.leave(n, [self.A], [self.A], lambda b: None), [self.A])
            self.assertEqual(gap.leave(n + 100, [self.A, self.B], [self.A], lambda b: None), [self.A])

    def test_the_real_censor_leaves_it_out(self):
        """Every shape: the rest is covered just as before, the bare part not at all."""
        frame = np.full((600, 900, 3), 120, np.uint8)
        for shape in config.SHAPES:
            o = dict(config.DEFAULTS["overlay"], shape=shape, style="black", hold_ms=500, padding=0, pad_ratio=0.0)
            gap = worker._Gap()
            left = gap.leave(1, [self.A, self.B], [], lambda b: None)
            self.assertEqual(len(left), 1)
            covered = np.zeros(frame.shape[:2], bool)
            for (x, y, w, h), img in worker.make_patches(frame, left, left, o):
                a = np.frombuffer(img.convertToFormat(img.Format.Format_ARGB32).constBits(), np.uint8).reshape(h, -1, 4)[:, :w, 3]
                covered[y:y + h, x:x + w] |= a > 0
            for x, y, w, h in (self.A, self.B):
                here = covered[y:y + h, x:x + w]
                self.assertEqual(here[h // 2, w // 2], (x, y, w, h) in left, shape)
                self.assertTrue((x, y, w, h) in left or not here.any(), shape)


class HeldBoxes(unittest.TestCase):
    """Old boxes must go when they're replaced, and never when they may be hiding something."""

    def setUp(self):
        self.hold = regions.RegionHold(0, 1000)

    def see(self, at, *found, quick=False):
        return self.hold.update([r for r, _ in found], at, 1920, 1080, add_only=quick, kinds=[k for _, k in found])

    def test_a_new_box_of_the_part_replaces_the_old_one(self):
        old, new = (100, 100, 300, 300), (150, 150, 700, 700)
        self.see(0.0, (old, "breast"))
        self.assertEqual(self.see(0.1, (new, "breast")), [new])

    def test_one_of_two_breasts_doesnt(self):
        both, left = (100, 100, 400, 200), (100, 160, 180, 100)
        self.see(0.0, (both, "breast"))
        self.assertEqual(self.see(0.1, (left, "breast")), [both, left])

    def test_nor_another_part_nor_a_quick_first_result(self):
        old, new = (100, 100, 300, 300), (50, 50, 800, 800)
        self.see(0.0, (old, "genitals"))
        self.assertIn(old, self.see(0.1, (new, "butt")))
        self.assertIn(old, self.see(0.2, (new, "genitals"), quick=True))

    def test_a_missed_frame_uncovers_nothing(self):
        box = (100, 100, 300, 300)
        self.see(0.0, (box, "breast"))
        self.assertEqual(self.see(0.1), [box])
        self.assertEqual(self.see(1.1), [])

    def test_empty_scans_in_a_row(self):
        box, nothing, never = (100, 100, 300, 300), lambda r: False, lambda r, since: False
        self.see(0.0, (box, "breast"))
        for k in range(20):  # strict mode: many scans in no time
            self.hold.unseen(4, 0.01 * k, nothing, never)
        self.assertEqual(self.hold.boxes(), [box])
        self.hold.unseen(4, 0.3, lambda r: True, never)  # one of them saw something there: from the start again
        for at in (0.4, 0.5, 0.6):
            self.hold.unseen(4, at, nothing, never)
        self.assertEqual(self.hold.boxes(), [box])
        self.hold.unseen(4, 0.7, nothing, lambda r, since: True)  # small content not looked at yet
        self.assertEqual(self.hold.boxes(), [box])
        self.hold.unseen(4, 0.8, nothing, never)
        self.assertEqual(self.hold.boxes(), [])


class SavingSettings(InFolder):
    def save(self, text, section, key, value):
        self.cfg.write_text(text, encoding="utf-8")
        config.save_setting(self.cfg, section, key, value)
        return self.read()

    def test_every_kind_of_value_comes_back_the_same(self):
        for v in (True, 3, 0.25, "plain", 'a "quoted" \\ one', "two\nlines\tand a tab", "#ff00ff", [], ["a", "b # c"],
                  {"BUTTOCKS_EXPOSED": [0.3, 0.45, 0.55]}):
            with self.subTest(v):
                self.assertEqual(self.save("[nsfw]\nother = 1\n", "nsfw", "x", v)["nsfw"], {"other": 1, "x": v})
                self.assertEqual(self.save("[nsfw]\nx = 5  # note\nother = 1\n", "nsfw", "x", v)["nsfw"],
                                 {"other": 1, "x": v})

    def test_section_header_with_a_comment(self):
        got = self.save("[nsfw]  # what to censor\nscan = 'fast'\n[ocr]\nenabled = true\n", "nsfw", "scan", "thorough")
        self.assertEqual(got, {"nsfw": {"scan": "thorough"}, "ocr": {"enabled": True}})

    def test_list_over_several_lines(self):
        text = "[ocr]\nwords = [\n  'one',  # first ]\n  'two',\n]\nenabled = true\n"
        self.assertEqual(self.save(text, "ocr", "words", ["x"])["ocr"], {"words": ["x"], "enabled": True})

    def test_none_takes_the_setting_out(self):
        self.assertEqual(self.save("[nsfw]\nmin_score = 0.9\nscan = 'fast'\n", "nsfw", "min_score", None)["nsfw"],
                         {"scan": "fast"})
        self.assertEqual(self.save("[nsfw]\nscan = 'fast'\n", "nsfw", "min_score", None)["nsfw"], {"scan": "fast"})

    def test_the_file_is_never_half_written(self):
        """Whoever reads it while it's being saved gets a whole one, old or new."""
        self.cfg.write_text(EXAMPLE, encoding="utf-8")
        bad, over = [], threading.Event()

        def reader():
            while not over.is_set():
                try:
                    if "token" not in tomllib.loads(self.cfg.read_text(encoding="utf-8")).get("api", {}):
                        bad.append("cut short")
                except PermissionError:
                    pass
                except Exception as e:
                    bad.append(str(e))
        t = threading.Thread(target=reader)
        t.start()
        for n in range(300):
            config.save_setting(self.cfg, "capture", "max_fps", 30 + n % 2)
        over.set()
        t.join()
        self.assertEqual(bad, [])


class SettingsGuard(InFolder):
    def edited(self, *changes, start=""):
        """What's in the file after these [(section, key, value), ...] were put in it by hand."""
        self.cfg.write_text(start, encoding="utf-8")
        fileguard.SNAPSHOT.unlink(missing_ok=True)
        guard = fileguard.FileGuard(self.cfg)
        guard.startup()
        data = tomllib.loads(start)
        for section, key, value in changes:
            data.setdefault(section, {})[key] = value
        self.cfg.write_text("".join(f"[{s}]\n" + "".join(f"{k} = {config._toml_value(v)}\n" for k, v in d.items())
                                    for s, d in data.items()), encoding="utf-8")
        put_back = guard.check("in a test")
        config.load(self.cfg)  # it must still load
        return put_back, self.read()

    def test_looser_edits_are_put_back(self):
        for section, key, value in (
                ("nsfw", "min_score", 0.95), ("nsfw", "labels", []), ("nsfw", "strictness", "minimal"),
                ("nsfw", "part_scores", {"BUTTOCKS_EXPOSED": [0.99]}), ("nsfw", "never_censor", ["breasts"]),
                ("nsfw", "model", "C:\\nothing.onnx"), ("nsfw", "tile_rows", []), ("nsfw", "fine_rows", 0),
                ("nsfw", "fine_interval_ms", 60000), ("nsfw", "cross_check_px", 1),
                ("nsfw", "clothed_butt_scores", [1.0, 1.0, 1.0]),
                ("overlay", "hold_ms", 0), ("overlay", "padding", 0), ("overlay", "pad_ratio", 0.0),
                ("overlay", "style", "mesh"), ("overlay", "strength", 1),
                ("capture", "recorder_apps", ["x.exe"]), ("ocr", "interval_ms", 600000),
                ("gpu_guard", "on_seconds", 0), ("gpu_guard", "off_percent", 1), ("gpu_guard", "off_seconds", 100000),
                ("gpu_guard", "browsers", []), ("gpu_guard", "players", [])):
            with self.subTest(f"{section}.{key}"):
                put_back, after = self.edited((section, key, value))
                self.assertEqual(put_back, [f"{section}.{key}"])
                now = config.load(self.cfg)[section][key]
                self.cfg.write_text("", encoding="utf-8")
                self.assertEqual(now, config.load(self.cfg)[section][key])

    def test_looser_edit_of_a_setting_that_was_there(self):
        start = "[nsfw]\npart_scores = {BUTTOCKS_EXPOSED = [0.3, 0.4, 0.5]}\nmin_score = 0.2\n"
        put_back, after = self.edited(("nsfw", "part_scores", {"BUTTOCKS_EXPOSED": [0.9]}), ("nsfw", "min_score", 0.8),
                                      start=start)
        self.assertEqual(sorted(put_back), ["nsfw.min_score", "nsfw.part_scores"])
        self.assertEqual(after, tomllib.loads(start))

    def test_stricter_edits_stay(self):
        for section, key, value in (("overlay", "hold_ms", 5000), ("overlay", "padding", 200), ("overlay", "pad_ratio", 0.9),
                                    ("nsfw", "scan", "thorough"), ("nsfw", "strictness", "max"), ("overlay", "strict", True),
                                    ("nsfw", "always_censor", ["feet"]), ("nsfw", "fine_interval_ms", 100)):
            with self.subTest(f"{section}.{key}"):
                put_back, after = self.edited((section, key, value))
                self.assertEqual(put_back, [])
                self.assertEqual(after[section][key], value)

    def test_settings_new_since_an_update_are_guarded_from_the_next_start(self):
        self.cfg.write_text("[overlay]\nstyle = 'hexagons'\n", encoding="utf-8")
        guard = fileguard.FileGuard(self.cfg)
        guard.startup()
        for name in ("overlay.damage", "overlay.part_styles"):  # as an older version left it
            del guard.accepted[name]
        guard._save()
        self.assertEqual(fileguard.FileGuard(self.cfg).startup(), [])
        self.cfg.write_text("[overlay]\nstyle = 'hexagons'\ndamage = true\npart_styles = {butts = 'veil'}\n", encoding="utf-8")
        self.assertEqual(sorted(fileguard.FileGuard(self.cfg).startup()), ["overlay.damage", "overlay.part_styles"])
        self.assertEqual(self.read(), {"overlay": {"style": "hexagons", "damage": False, "part_styles": {}}})

    def test_a_change_in_the_app_doesnt_accept_other_edits(self):
        self.cfg.write_text("[nsfw]\nstrictness = 'strict'\n[ocr]\nenabled = true\n", encoding="utf-8")
        guard = fileguard.FileGuard(self.cfg)
        guard.startup()
        self.cfg.write_text("[nsfw]\nstrictness = 'minimal'\n[ocr]\nenabled = true\n", encoding="utf-8")
        config.save_setting(self.cfg, "ocr", "enabled", False)  # the tray
        guard.own_write("ocr", "enabled")
        guard.poll()
        self.assertEqual(self.read(), {"nsfw": {"strictness": "strict"}, "ocr": {"enabled": False}})


class Settings(InFolder):
    def test_typo_is_reported_as_a_settings_problem(self):
        self.cfg.write_text("[nsfw]\nscan = fast\n", encoding="utf-8")
        with self.assertRaises(SystemExit) as e:
            config.load(self.cfg)
        self.assertIn("line 2", str(e.exception))

    def test_example_loads(self):
        self.cfg.write_text(EXAMPLE, encoding="utf-8")
        self.assertEqual(config.load(self.cfg)["overlay"]["strict"], False)


class LogFile(InFolder):
    def test_many_threads_and_a_file_that_cant_be_moved(self):
        path = self.dir / "censor.log"
        self.addCleanup(setattr, background, "LOG_MAX_BYTES", background.LOG_MAX_BYTES)
        background.LOG_MAX_BYTES = 20_000
        log = background._LogFile(path)
        errors = []

        def many(k):
            for n in range(400):
                try:
                    print(f"thread {k} line {n} " + "x" * 40, file=log)
                except Exception as e:
                    errors.append(repr(e))
        with open(path, encoding="utf-8"):  # another program has it open: Windows won't rename it
            threads = [threading.Thread(target=many, args=(k,)) for k in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(errors, [])
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual([x for x in lines if not re.fullmatch(r"[\d :-]{19} thread \d line \d+ x{40}", x)], [])
        self.assertEqual(len(lines), 2400)
        log._f.close()


class Shortcuts(unittest.TestCase):
    def test_folder_with_an_apostrophe(self):
        import subprocess
        from unittest import mock
        with mock.patch.object(subprocess, "run") as run:
            background.make_shortcut(Path(tempfile.gettempdir()) / "O'Brien.lnk")
        self.assertIn("O''Brien.lnk'", run.call_args.args[0][-1])


class Muting(InFolder):
    """Windows keeps an app's mute after the app is closed, so it has to be taken off the next time."""

    def setUp(self):
        super().setUp()
        self.windows = {"player.exe": False}  # what Windows remembers
        self.open: dict = {}                  # pid -> app
        test = self

        class Volume:
            def __init__(self, app):
                self.app = app

            def GetMute(self):
                return test.windows[self.app]

            def SetMute(self, on, _):
                test.windows[self.app] = bool(on)

        class Session:
            def __init__(self, pid, app):
                self.ProcessId, self.SimpleAudioVolume = pid, Volume(app)
        self.addCleanup(setattr, audio, "_sessions", audio._sessions)
        audio._sessions = lambda app: [Session(p, a) for p, a in self.open.items() if a == app]
        self.now = 100.0
        self.addCleanup(setattr, audio, "time", audio.time)
        audio.time = type("Clock", (), {"monotonic": staticmethod(lambda: self.now)})

    def test_closed_while_muted(self):
        m = audio.Muter()
        self.open = {1: "player.exe"}
        m.update({"player.exe"})
        self.assertTrue(self.windows["player.exe"])
        self.open = {}
        self.now += 5
        m.update(set())
        m = audio.Muter()  # ... and screen-censor was started again
        self.open = {2: "player.exe"}
        self.now += 60
        m.update(set())
        self.assertFalse(self.windows["player.exe"])

    def test_reopened_while_still_censored(self):
        m = audio.Muter()
        self.open = {1: "player.exe"}
        m.update({"player.exe"})
        self.open = {2: "player.exe"}  # Windows starts it muted
        m.update({"player.exe"})
        self.now += 5
        m.update(set())
        self.assertFalse(self.windows["player.exe"])

    def test_what_you_muted_stays_muted(self):
        m = audio.Muter()
        self.windows["player.exe"] = True
        self.open = {1: "player.exe"}
        m.update({"player.exe"})
        self.now += 5
        m.update(set())
        self.assertTrue(self.windows["player.exe"])


class AutomaticStrictMode(InFolder):
    SITE = [{"kind": "website", "app": "browser.exe", "what": "a site", "match": "site", "found_in": "window title"}]

    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, escalate, "LOG_FILE", escalate.LOG_FILE)
        escalate.LOG_FILE = self.dir / "escalation.log"
        self.now = 1000.0
        self.addCleanup(setattr, escalate, "time", escalate.time)
        import time
        escalate.time = type("Clock", (), {"time": staticmethod(lambda: self.now), "strftime": time.strftime,
                                           "localtime": time.localtime, "monotonic": time.monotonic})

    def watcher(self, **settings):
        self.c = config.load(self.cfg)
        self.c["escalate"].update({"enabled": False, "check_text": False, "strict_mode": True, "hold_minutes": 5, **settings})
        return escalate.Escalation(self.c)

    def test_on_while_open_and_off_after_the_hold(self):
        w = self.watcher()
        w._on_found([])
        self.assertFalse(config.strict_on(self.c))
        w._on_found(self.SITE)
        self.assertTrue(config.strict_on(self.c))
        self.assertEqual(self.c["nsfw"]["strictness"], "strict")  # not raised: that's another switch
        self.now += 100
        w._on_found([])
        self.assertTrue(config.strict_on(self.c))
        self.now += 301
        w._on_found([])
        self.assertFalse(config.strict_on(self.c))
        self.assertFalse(self.c["overlay"]["strict"])  # your own switch was never touched

    def test_both_and_switching_one_off_meanwhile(self):
        w = self.watcher(enabled=True)
        w._on_found(self.SITE)
        self.assertEqual((config.strict_on(self.c), self.c["nsfw"]["strictness"]), (True, "max"))
        self.c["escalate"]["enabled"] = False
        w._on_found(self.SITE)
        self.assertEqual((config.strict_on(self.c), self.c["nsfw"]["strictness"]), (True, "strict"))
        self.c["escalate"]["enabled"], self.c["escalate"]["strict_mode"] = True, False
        w._on_found(self.SITE)
        self.assertEqual((config.strict_on(self.c), self.c["nsfw"]["strictness"]), (False, "max"))
        self.c["escalate"]["enabled"] = False
        w._on_found(None)
        self.assertEqual((w.active, self.c["nsfw"]["strictness"]), (False, "strict"))

    def test_a_new_title_is_noticed_at_once(self):
        import time
        shown = [("browser.exe", "news")]
        for name in ("list_windows",):
            self.addCleanup(setattr, escalate, name, getattr(escalate, name))
        escalate.list_windows = lambda **_: [{"app": a, "title": t, "rect": (0, 0, 9, 9)} for a, t in shown]
        w = self.watcher(check_files=False, check_seconds=30)
        self.c["gpu_guard"].update({"browsers": ["browser.exe"], "sites": ["badsite.com"], "keywords": []})
        got = []
        w._found.disconnect()
        w._found = type("Signal", (), {"emit": staticmethod(lambda hits: got.append((time.monotonic(), hits)))})
        t = threading.Thread(target=w._run, daemon=True)
        t.start()
        time.sleep(0.3)
        changed = time.monotonic()
        shown[:] = [("browser.exe", "badsite.com - home")]
        time.sleep(0.7)
        w.stop()
        t.join()
        self.assertEqual(got[0][1], [])
        self.assertEqual(got[1][1][0]["match"], "badsite.com")
        self.assertLess(got[1][0] - changed, 0.5)


class Names(unittest.TestCase):
    def test_every_name_used_is_defined(self):
        """A name that nothing defines only fails once that line runs (in a detection thread, say)."""
        import builtins
        import symtable
        missing = []

        def look(table, known, file):
            for s in table.get_symbols():
                if s.is_global() and s.is_referenced() and s.get_name() not in known:
                    missing.append(f"{file}: {s.get_name()} in {table.get_name()}")
            for child in table.get_children():
                look(child, known, file)

        def set_in_functions(table):
            for child in table.get_children():
                yield from (s.get_name() for s in child.get_symbols() if s.is_declared_global() and s.is_assigned())
                yield from set_in_functions(child)
        for path in sorted((ROOT / "censor").glob("*.py")):
            top = symtable.symtable(path.read_text(encoding="utf-8"), str(path), "exec")
            known = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
            look(top, known | set(dir(builtins)) | {"__file__", "__name__"} | set(set_in_functions(top)), path.name)
        self.assertEqual(missing, [])


class Shapes(unittest.TestCase):
    def test_rounded_shapes_cover_every_box(self):
        rng = np.random.default_rng(1)
        for _ in range(60):
            boxes = [tuple(int(v) for v in (*rng.integers(0, 500, 2), *rng.integers(8, 260, 2))) for _ in range(rng.integers(1, 5))]
            boxes = [(x, y, min(w, 640 - x), min(h, 480 - y)) for x, y, w, h in boxes if x < 632 and y < 472]
            covered = np.zeros((480, 640), np.uint8)
            for (x, y, w, h), m in shapes.build(boxes, boxes, 640, 480):
                covered[y:y + h, x:x + w] = np.maximum(covered[y:y + h, x:x + w], m)
            for x, y, w, h in boxes:
                self.assertEqual(covered[y:y + h, x:x + w].min(), 255)

    def test_exact_shape_waiting_for_its_outline_is_an_oval_about_the_box(self):
        box = (400, 300, 200, 120)
        reach = config.first_oval({"box_size": "barely"})
        (rect, mask), = shapes.build([box], [box], 1920, 1080, None, shapes.Outlines(), exact=True, first=reach)
        full = np.zeros((1080, 1920), np.uint8)
        full[rect[1]:rect[1] + rect[3], rect[0]:rect[0] + rect[2]] = mask
        for x, y in ((500, 360), (405, 360), (595, 360), (500, 305), (500, 415)):
            self.assertEqual(full[y, x], 255)
        self.assertLess((full > 127).sum(), 1.1 * box[2] * box[3])
        word, = shapes.build([box], [box], 1920, 1080, None, shapes.Outlines(), exact=True, text=[box], first=reach)
        self.assertGreater((word[1] > 127).sum(), 1.4 * box[2] * box[3])  # a word stays covered to its corners

    def test_only_an_outline_across_the_whole_box_does_without_the_oval(self):
        box, both = (100, 100, 200, 100), np.zeros((100, 200), np.uint8)
        both[10:90, 5:80] = both[10:90, 120:195] = 255  # two breasts in one box
        one = both.copy()
        one[:, 100:] = 0
        for mask, moved, known, want in ((both, 0, True, True), (one, 0, True, False), (both, 90, True, False),
                                         (both, 0, False, False)):
            o = shapes.Outlines()
            o.items = [((100 + moved, 100, 200, 100), mask.view(segment.Known) if known else mask)]
            with self.subTest(moved=moved, known=known):
                self.assertEqual(o.knows(box), want)

    def test_exact_shape_without_an_outline_still_covers_the_middle(self):
        box = (100, 100, 80, 120)
        missed = shapes.Outlines()
        missed.items = [((90, 90, 100, 140), np.zeros((140, 100), np.uint8))]  # the outline model found nothing
        for outlines in (None, shapes.Outlines(), missed):
            (rect, mask), = shapes.build([box], [box], 640, 480, outlines=outlines, exact=True)
            self.assertEqual(mask[160 - rect[1], 140 - rect[0]], 255)
            self.assertGreater((mask > 127).sum(), 0.75 * 80 * 120)


class Lively(unittest.TestCase):
    """How censors come, go, wobble, pulse and chip (lively.py), with a made-up clock."""
    BOX = (100, 100, 400, 300)

    def scene(self, *rects, speed=(0.0, 0.0), **look):
        o = dict(config.DEFAULTS["overlay"], **look)
        items = [gpu_draw.Item(r, [(shapes.BOX, r, None)], o, speed=speed) for r in rects]
        return SimpleNamespace(items=items, floats=np.zeros((len(items), 40), np.float32))

    def fill(self, l, scene, t):
        return l.fill(scene, None, t, gpu_draw.covers)

    def test_comes_once_and_goes_its_way(self):
        for name, kind in lively.KINDS.items():
            l, s = lively.Lively(random.Random(1)), self.scene(self.BOX, transition=name)
            self.assertEqual(l.follow(s, 10.0), {})
            self.fill(l, s, 10.1)
            self.assertEqual(s.floats[0, 32], kind)
            self.assertGreater(l.rate(10.1), 0)
            self.fill(l, s, 11.0)
            self.assertEqual((s.floats[0, 32], l.rate(11.0)), (0, 0))
            self.assertEqual(l.follow(self.scene((110, 104, 380, 310), transition=name), 11.0), {})  # the same one
            self.assertEqual(l.follow(None, 11.1), {0: kind})
            again = self.scene(self.BOX, transition=name)
            l.follow(again, 11.3)  # back at once: a scan had missed it
            self.fill(l, again, 11.35)
            self.assertEqual(again.floats[0, 32], 0)
            l.follow(None, 12.0)
            l.follow(again, 14.0)
            self.fill(l, again, 14.1)
            self.assertEqual(again.floats[0, 32], kind)

    def test_soft_and_quiet_do_nothing(self):
        for quiet, name in ((False, "soft"), (True, "zip")):
            l, s = lively.Lively(), self.scene(self.BOX, transition=name)
            l.follow(s, 10.0, quiet)
            self.fill(l, s, 10.1)
            self.assertFalse(s.floats.any())
            self.assertEqual((l.rate(10.1), l.follow(None, 10.2, quiet)), (0, {}))

    def test_a_moving_censor_stays_the_same_one(self):
        l, t = lively.Lively(), 10.0
        for k in range(30):  # 1800 px/s, two of them past each other
            gone = l.follow(self.scene((60 * k, 100, 200, 200), (1800 - 60 * k, 500, 200, 200), transition="burn"), t)
            self.assertEqual(gone, {})
            t += 1 / 30
        self.assertEqual(len(l.tracks), 2)

    def test_jelly_hangs_behind_and_settles(self):
        for speed, sign in (((900.0, 0.0), -1), ((-900.0, 0.0), 1), ((80.0, 0.0), 0)):
            l, s = lively.Lively(), self.scene(self.BOX, speed=speed, jelly=True)
            l.follow(s, 10.0)
            far = 0.0
            for k in range(1, 60):
                self.fill(l, s, 10 + k / 60)
                far = max(far, abs(s.floats[0, 36]))
                if k == 12:
                    self.assertEqual(np.sign(s.floats[0, 36]), sign)
            self.assertLessEqual(far, 1.4 * min(60, 0.16 * 300) + 1e-3)
            calm = self.scene(self.BOX, jelly=True)
            l.follow(calm, 11.0)
            for k in range(60 * 4):
                self.fill(l, calm, 11 + k / 60)
            self.assertFalse(calm.floats[0, 36:38].any())
            self.assertEqual(l.rate(15.0), 0)

    def test_chips_stay_within_the_limit_and_grow_back(self):
        rng = random.Random(3)
        for intensity in config.INTENSITY:
            l, s = lively.Lively(rng), self.scene(self.BOX, damage=True, intensity=intensity)
            l.follow(s, 10.0)
            self.assertFalse(l.click(20, 20, 10.0, None, gpu_draw.touches))  # beside it
            for k in range(60):
                self.assertTrue(l.click(rng.randint(110, 490), rng.randint(110, 390), 10 + k / 50, None, gpu_draw.touches))
                chips = self.fill(l, s, 10.05 + k / 50)
                self.assertLessEqual(len(chips), lively.CHIPS)
                self.assertLessEqual(sum(np.pi * r * r for *_, r, _ in chips), config.TEASE_VISIBLE[intensity] * 400 * 300 * 1.001)
            self.assertTrue(chips)
            self.assertEqual(self.fill(l, s, 11.3 + lively.HEAL_S), [])
            l.click(200, 200, 30.0, None, gpu_draw.touches)
            s.items[0].look["damage"] = False  # escalated, or punished
            self.assertEqual(self.fill(l, s, 30.1), [])
            self.assertFalse(l.click(200, 200, 30.2, None, gpu_draw.touches))

    def test_the_beat_is_what_is_sudden(self):
        p, seen = lively.Pulse(), []
        for k in range(1000):  # ten seconds of drums, two a second, over a hum
            seen.append(p.update(0.8 if k % 50 < 3 else 0.12, 0.01))
        seen = np.array(seen[500:]).reshape(-1, 50)
        self.assertGreater(seen[:, :5].max(1).min(), 0.7)
        self.assertLess(seen[:, 40:].max(), 0.2)
        for _ in range(600):  # one long note
            p.update(0.5, 0.01)
        self.assertLess(p.now, 0.05)
        p, rng, seen = lively.Pulse(), random.Random(1), []
        for k in range(1000):  # loud all the time, a little louder on the beat
            seen.append(p.update((0.21 if k % 50 < 6 else 0.17) * rng.uniform(0.97, 1.03), 0.01))
        seen = np.array(seen[500:]).reshape(-1, 50)
        self.assertGreater(seen[:, :8].max(1).min(), 0.6)
        self.assertLess(seen[:, 40:].max(), 0.35)
        self.assertLess(max([p.update(0.0, 0.01) for _ in range(300)][100:]), 0.01)

    def test_parts_with_a_style_of_their_own(self):
        a, b, c = (100, 100, 100, 100), (180, 100, 100, 100), (400, 300, 60, 60)
        kinds = {a: "FEMALE_BREAST_EXPOSED", b: "BUTTOCKS_EXPOSED", c: "BUTTOCKS_EXPOSED"}
        o = dict(config.DEFAULTS["overlay"], style="blur")
        whole = regions.merge_touching([a, b, c])
        self.assertEqual(len(whole), 2)
        self.assertEqual(worker.by_style(whole, [a, b, c], o, kinds.get, True), [(o, whole, [a, b, c])])
        o["part_styles"] = {"breasts": "hearts"}
        got = worker.by_style(whole, [a, b, c], o, kinds.get, True)
        self.assertEqual([(k["style"], bs) for k, _, bs in got], [("hearts", [a]), ("blur", [b, c])])
        self.assertIs(got[1][0], o)
        self.assertEqual(worker.by_style(whole, [a, b, c], o, None, True)[0][0], o)
        self.assertEqual([k["style"] for k, *_ in worker.by_style([a], [a], o, kinds.get, True, [a])], ["blur"])  # a blocked word
        frame = np.zeros((500, 600, 3), np.uint8)
        for shape in config.SHAPES:
            o["shape"] = shape
            items = [i for i in worker.make_scene(frame, whole, [a, b, c], o, kind_of=kinds.get, merge=True) if not i.words]
            self.assertEqual({i.look["style"] for i in items}, {"hearts", "blur"})
            for x, y, w, h in (a, b, c):
                self.assertTrue(any(gpu_draw.touches(i, x + w / 2, y + h / 2) for i in items), shape)
            covered = np.zeros(frame.shape[:2], bool)
            for (x, y, w, h), img in worker.make_patches(frame, whole, [a, b, c], o, kind_of=kinds.get, merge=True):
                alpha = np.frombuffer(img.convertToFormat(img.Format.Format_ARGB32).constBits(), np.uint8).reshape(h, -1, 4)[:, :w, 3]
                covered[y:y + h, x:x + w] |= alpha > 0
            self.assertTrue(all(covered[y + h // 2, x + w // 2] for x, y, w, h in (a, b, c)), shape)

    def test_a_treat_or_punishment_is_for_all_parts(self):
        cfg = copy.deepcopy(config.DEFAULTS)
        cfg["tease"].update(enabled=True, show="most", punish="often")
        cfg["overlay"].update(part_styles={"breasts": "hearts"}, damage=True)
        d, t = tease.Director(cfg, random.Random(2), lambda: (5000, 5000)), 1000.0
        own, theirs = 0, 0
        for _ in range(20000):
            t += 0.05
            k = d.look(1, cfg["overlay"], [(100, 100, 300, 300)], {"FEMALE_BREAST_EXPOSED"}, t)
            if "style" in d._over:
                self.assertEqual(k["part_styles"], {})
                theirs += 1
            else:
                self.assertEqual(k["part_styles"], {"breasts": "hearts"})
                own += 1
            self.assertEqual(k["damage"], d.act not in ("punish", "denied", "caught", "freeze"))
        self.assertGreater(min(own, theirs), 100)


class Drawn(unittest.TestCase):
    """What the graphics card really draws, off screen. Skipped where there's none."""
    W, H, BOX = 640, 400, (60, 40, 420, 300)

    @classmethod
    def setUpClass(cls):
        from censor.d3d import RGBA8, RTV, SRV
        try:
            cls.p = gpu_draw.Painter(0, 0, cls.W, cls.H)
        except Exception as e:
            raise unittest.SkipTest(f"no graphics card to draw with: {e}")
        cls.addClassCleanup(cls.p.close)
        cls.tex = cls.p.texture(cls.W, cls.H, RGBA8, RTV | SRV)
        cls.view = cls.p.view(cls.tex, RTV)
        cls.frame = np.ascontiguousarray(np.random.default_rng(1).integers(0, 255, (cls.H, cls.W, 3), np.uint8))
        cls.p.mouse = lambda: (-500, -500)

    def alpha(self, t=100.0, act=(0, 0, 0, 0), warp=(0, 0, 0, 0), chips=(), under=None, **look):
        x, y, w, h = self.BOX
        oval = [(shapes.ELLIPSE, (x + w / 2, y + h / 2, w / 2 - 1, h / 2 - 1), None), (shapes.PART, (0, 0, 0, 0), None)]
        s = self.p.scene([gpu_draw.Item(self.BOX, oval, dict(config.DEFAULTS["overlay"], **look))])
        s.floats[:, 32:36], s.floats[:, 36:40] = act, warp
        self.p.chips = np.array(chips, np.float32).tobytes()
        self.p.paint(self.view, s, gpu_draw.Picture(self.frame, None, 1.0), t=t)
        self.p.chips = b""
        return self.p.read(self.tex)[..., 3].astype(int)

    def test_nothing_is_less_covered_for_coming_wobbling_or_pulsing(self):
        for style in ("hexagons", "black", "ascii", "label"):
            plain = self.alpha(style=style)
            self.assertGreater((plain == 255).mean(), 0.3)
            for act, warp in [((k, p, s, 0), (0, 0, 0, 0)) for k in lively.KINDS.values() for p in (0.0, 0.02, 0.3, 0.6, 0.98)
                              for s in ((0.0, 0.4) if k == 2 else (0.0,))] + [((0, 0, 0, 0), (40, -30, 2, 0)), ((0, 0, 0, 0), (-60, 0, 5, 0)),
                                                                             ((0, 0, 0.06, 0), (0, 0, 0, 1)), ((1, 0.5, 0.06, 0), (30, 30, 1, 1))]:
                got = self.alpha(style=style, act=act, warp=warp)
                self.assertGreaterEqual(int((got - plain).min()), -1, f"{style} {act} {warp}")

    def test_new_hiding_styles_hide(self):
        flat = self.alpha(style="black")
        for style in ("ascii", "oil", "curtain", "smoke", "shatter"):  # (smoke: the mouse is elsewhere)
            for intensity in config.INTENSITY:
                self.assertTrue(np.array_equal(self.alpha(style=style, intensity=intensity), flat), f"{style} {intensity}")

    def test_see_through_ones_show_no_more_than_allowed(self):
        whole = self.alpha(style="black").sum()
        for intensity, most in config.TEASE_VISIBLE.items():
            for t in (100.0, 101.3, 103.1, 107.7):
                self.assertLessEqual(1 - self.alpha(t=t, style="hologram", intensity=intensity).sum() / whole, most + 0.01)
                shut = self.alpha(t=t, style="curtain", intensity=intensity, opens=(90.0, 120.0))
                self.assertLessEqual(1 - shut.sum() / whole, most + 0.01)
                self.assertGreater(1 - shut.sum() / whole, 0.5 * most)
            self.assertEqual(self.alpha(t=121.0, style="curtain", intensity=intensity, opens=(90.0, 120.0)).sum(), whole)

    def test_chips_are_holes_of_their_size_at_most(self):
        plain = self.alpha(style="hexagons")
        chips = [(200, 180, 40, 7), (330, 200, 25, 31)]
        off = plain - self.alpha(style="hexagons", act=(0, 0, 0, 1), chips=chips)
        self.assertGreater(off.max(), 250)
        self.assertLessEqual(off.sum() / 255, sum(np.pi * r * r for *_, r, _ in chips) * 1.02)
        y, x = np.mgrid[0:self.H, 0:self.W] + 0.5
        self.assertFalse(off[np.logical_and.reduce([np.hypot(x - a, y - b) > r + 1.5 for a, b, r, _ in chips])].any())
        self.assertFalse((plain - self.alpha(style="hexagons", chips=chips)).any())  # not one that doesn't chip

    def test_the_card_plays_it_all(self):
        """The window's own code, with no window: coming, clicks, the beat, and going."""
        card = gpu_draw.Card({"left": 0, "top": 0, "width": self.W, "height": self.H}, None)
        try:
            o = dict(config.DEFAULTS["overlay"], style="hexagons", transition="zip", jelly=True, damage=True, beat_sync=True)
            item = gpu_draw.Item(self.BOX, [(shapes.BOX, self.BOX, None)], o)
            with unittest.mock.patch.object(lively.senses, "want") as want:
                self.assertTrue(card.show([item], self.frame, time.perf_counter()), card.error)
                self.assertEqual(want.call_args.args[1:], (True, True))
                time.sleep(0.2)
                self.assertGreater(card.drawings, 5)
                time.sleep(0.5)
                still = card.drawings
                time.sleep(0.15)
                self.assertLessEqual(card.drawings - still, 1)  # at rest again
                card.clicked(200, 200)
                time.sleep(0.15)
                self.assertGreater(card.drawings, still + 3)
                self.assertEqual(len(card._lively.on[0].chips), 1)
                card.clicked(5, 5)
                self.assertEqual(len(card._lively.on[0].chips), 1)
                card.heard(1.0)
                time.sleep(0.1)
                self.assertGreater(card._scene.floats[0, 34], 0)
                self.assertTrue(card.show([], self.frame, time.perf_counter()), card.error)
                self.assertEqual([f.how for f in card._fading], [lively.KINDS["zip"]])
                time.sleep(0.7)
                self.assertEqual((card._fading, card.error), ([], ""))
        finally:
            card.close()


class ControlApi(unittest.TestCase):
    def test_odd_requests_get_an_answer(self):
        import http.client
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        bridge = type("Bridge", (), {"call": lambda self, path, body, who: (200, {"ok": True})})()
        server = api.start_server(bridge, "127.0.0.1", port, "right")
        try:
            for headers, code in (({"Authorization": "Bearer right"}, 200), ({"Authorization": "Bearer wrong"}, 401), ({}, 401),
                                  ({"X-API-Token": "w\xf6rong"}, 401),
                                  ({"X-API-Token": "right", "Content-Length": "many"}, 400),
                                  ({"X-API-Token": "right", "Content-Length": "-5"}, 400)):
                with self.subTest(headers):
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    c.putrequest("POST", "/settings")
                    for k, v in headers.items():
                        c.putheader(k, v.encode("latin-1"))
                    c.endheaders()
                    self.assertEqual(c.getresponse().status, code)
                    c.close()
        finally:
            server.shutdown()
            server.server_close()


class ControlPanel(unittest.TestCase):
    """The control panel (panel.py) on stand-ins for the tray menu's actions. Never shown."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def make(self):
        from PySide6.QtGui import QAction, QIcon
        from censor import panel
        cfg, done, who = copy.deepcopy(config.DEFAULTS), [], [None]
        cfg["nsfw"]["model_name"] = "hotscreen"

        def act(name, does=lambda: None):
            name = name if isinstance(name, str) else f"{name[0]}={name[1]}"
            a = QAction(name)
            a.setCheckable(True)
            a.triggered.connect(lambda: (done.append(name), does()))
            return a

        def choice(section, key, values):
            return (section, key), {v: act((key, v), lambda v=v: cfg[section].__setitem__(key, v)) for v in values}

        def own(part):
            return ("part_styles", part), {v: act((part, v), lambda v=v: cfg["overlay"]["part_styles"].update({part: v}))
                                           for v in ("same", *config.STYLES) if v != "spotlight"}
        o = "overlay"
        choices = dict((choice("nsfw", "strictness", config.STRICTNESS), choice(o, "style", config.STYLES), choice(o, "shape", config.SHAPES),
                        choice(o, "box_size", config.BOX_SIZES), choice(o, "body_model", config.BODY_MODELS), choice(o, "color", config.COLORS),
                        choice(o, "spotlight_motion", config.SPOTLIGHT_MOTIONS), choice(o, "face_censor", config.FACE_CENSOR),
                        choice(o, "intensity", config.INTENSITY), choice(o, "strict_delay_ms", config.STRICT_DELAYS), choice(o, "edge", config.EDGES),
                        choice(o, "edge_color", config.COLORS), choice(o, "caption", config.CAPTIONS), choice("nsfw", "model_name", config.MODELS),
                        choice("nsfw", "scan", config.SCAN), choice("capture", "monitor", ["all", 0, 1]), choice("tease", "mood", config.TEASE_MOODS),
                        choice("tease", "pace", config.TEASE_PACES), choice("tease", "show", config.TEASE_SHOW), choice("tease", "punish", config.TEASE_PUNISH),
                        choice("tease", "uncover", config.TEASE_UNCOVER), choice(o, "transition", config.TRANSITIONS), *map(own, config.PARTS)))
        names = ("pause test butts belly strict sound gpu_drawing gpu_ready escalate text auto_strict captures mute guard dog startup settings restart "
                 "report log quit tease tease_words tease_mouse tease_surprises tease_scene jelly beat_sync damage").split()
        p = panel.Panel(SimpleNamespace(cfg=cfg, choices=choices, parts={k: act(v[0]) for k, v in config.PARTS.items()}, teaser=tease.of(cfg),
                                        state={"paused": False, "guard_active": False, "test_mode": False}, workers=lambda: [], escalation=lambda: {},
                                        monitors=[{"left": 0, "top": 0, "width": 1920, "height": 1080, "is_primary": True}],
                                        controller=lambda: who[0], actions={n: act(n) for n in names}), QIcon())
        self.addCleanup(p.deleteLater)
        return p, cfg, done, who, panel

    def test_every_control_does_what_the_menu_does(self):
        p, cfg, done, _, panel = self.make()
        for w in p.findChildren(panel.Switch):
            done.clear()
            was = w.isChecked()
            w.click()
            self.assertEqual((len(done), w.isChecked()), (1, not was), w.accessibleName())
        want = {f"{key}={v}" for (section, key), d in p.app.choices.items() for v in d if config.chosen(cfg, section, key) != v}
        done.clear()
        for b in p.findChildren(panel.QPushButton) + p.findChildren(panel.Tile) + p.findChildren(panel.Swatch):
            if b.isCheckable():
                b.click()
                self.assertTrue(b.isChecked())
            for one in b.menu_.actions() if hasattr(b, "menu_") else ():  # a part's own style
                one.trigger()
                self.assertEqual(b.text(), one.text())
        self.assertLessEqual({w for w in want if not w.startswith("strictness")}, set(done))

    def test_locked_means_locked(self):
        p, cfg, done, who, panel = self.make()
        who[0] = "someone"
        p.sync()
        now = lambda: {k: dict(v) for k, v in cfg.items() if isinstance(v, dict)}  # noqa: E731
        before = now()
        for w in p.findChildren(panel.QAbstractButton):
            w.setEnabled(True)
            if not isinstance(w, panel.Nav):
                w.click()
        for s in p.findChildren(panel.Steps):
            s.picked.emit("minimal")
        self.assertEqual(set(done), {"report", "log"})  # only for looking at
        self.assertEqual(now(), before)
        self.assertFalse(p.banner.isHidden())

    def test_says_what_it_is_doing(self):
        p, cfg, _, _, _ = self.make()
        w = SimpleNamespace(resting=False, shown=[1], pace=(10, 5), monitor={"is_primary": True}, index=1)
        p.app.workers = lambda: [w]
        self.assertEqual(p.what_now()[0], "Watching your main screen")
        self.assertIn("one thing", p.what_now()[1])
        w.resting = True
        self.assertEqual(p.what_now()[0], "Resting")
        p.app.state["guard_active"] = True
        self.assertEqual(p.what_now()[0], "Gaming mode")
        p.app.state["paused"] = True
        self.assertEqual((p.what_now()[0], p.what_now()[3]), ("Paused", False))

    def test_pictures_follow_the_look(self):
        """By themselves, as on a screen: nothing here asks them to draw."""
        p, cfg, _, _, panel = self.make()
        p.moving = False  # Windows' animations are off
        drawn = []
        for kind in (panel.Stage, panel.Tile, panel.Dot):
            old = kind.paintEvent
            self.addCleanup(setattr, kind, "paintEvent", old)
            kind.paintEvent = lambda w, e, old=old: (drawn.append(w), old(w, e))[1]
        p.show()
        p._fast.stop()  # (else what moves is redrawn all the time anyway)
        self.addCleanup(p.hide)

        def settle():
            for _ in range(4):
                self.app.processEvents()
        for page in ("home", "look"):
            p.go(page)
            settle()
            here = p.pages.currentWidget()
            stage = here.findChild(panel.Stage)
            for (section, key), values in p.app.choices.items():
                if section != "overlay" or key not in ("style", "intensity", "color", "shape", "box_size", "edge", "edge_color", "caption"):
                    continue
                for v in values:
                    if cfg[section][key] == v:
                        continue
                    drawn.clear()
                    p._pick((section, key), v)
                    settle()
                    self.assertIn(stage, drawn, f"{page}: {key} = {v}")
                    if page == "look" and key in ("intensity", "color"):
                        self.assertTrue(any(isinstance(w, panel.Tile) for w in drawn), f"tiles: {key} = {v}")
            p._pick(("overlay", "caption"), "off")  # (its lines change by themselves)
            settle()
            drawn.clear()
            for _ in range(5):
                p.sync()
                settle()
            self.assertEqual(drawn, [], "nothing changed, so nothing is drawn")
            p._pick(("overlay", "edge"), "none")  # (the last one tried beats like a heart)
            for style, moves in (("puzzle", True), ("steam", True), ("black", False)):
                cfg["overlay"]["style"] = style  # as if through the API
                p.sync()
                settle()
                self.assertEqual(stage.drawn[0], style)
                drawn.clear()
                p._animate()
                settle()
                self.assertEqual(stage in drawn, moves, style)
                self.assertFalse(any(isinstance(w, panel.Dot) for w in drawn))

    def test_every_strength_looks_different(self):
        p, cfg, _, _, panel = self.make()
        look = cfg["overlay"]
        for stage in p.findChildren(panel.Stage):
            for style in ("pixelate", "blur", "dots", "hexagons", "blinds", "veil", "mesh", "lace", "almost", "glitch"):
                for size in config.BOX_SIZES:
                    look.update(style=style, box_size=size)
                    pics = []
                    for look["intensity"] in config.INTENSITY:
                        pics.append(stage.picture(400, 190, 12.0)[0].astype(int))
                    for a, b, name in zip(pics, pics[1:], list(config.INTENSITY)[1:]):
                        self.assertGreater(np.abs(a - b).mean(), 0.15, f"{style}, {size}: {name} looks like the one before it")

    def test_style_pictures(self):
        from censor import previews
        pic, rect = previews.scene(160, 96), (0, 0, 160, 96)
        self.assertEqual(pic.shape, (96, 160, 3))
        for style in config.STYLES:
            for strength in config.INTENSITY:
                with self.subTest(style=style, strength=strength):
                    look, one = dict(config.DEFAULTS["overlay"], style=style, intensity=strength), previews.Preview()
                    outs = [one.draw(pic, rect, look, t, (80, 48)) for t in (1.0, 1.5, 8.0)]
                    self.assertTrue(all(o.shape == pic.shape and o.dtype == np.uint8 for o in outs))
                    if style not in config.TEASE:
                        same = np.mean([(np.abs(o.astype(int) - pic).max(2) < 3).mean() for o in outs])
                        self.assertLess(same, 0.5)  # (flat sky stays much the same colour as a mosaic)
        for shape in config.SHAPES:
            self.assertGreater(previews.shape(shape, 90, 60).mean(), 100)


if __name__ == "__main__":
    unittest.main()
