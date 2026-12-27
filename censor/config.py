"""Load config.toml and fill in defaults for anything missing.

Presets fill in groups of settings; anything written explicitly in config.toml overrides them:
  [nsfw] strictness = "minimal" | "low" | "normal" | "strict" | "very_strict" | "max"
  [nsfw] scan       = "fast" | "balanced" | "thorough"
  [overlay] style / intensity / color - how censored areas look (see STYLES, INTENSITY, COLORS)

The tray menu can switch strictness, style, intensity and colour while running (set_* below)
and saves the choice back into config.toml (save_setting), keeping the file's comments.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.toml"

# --- label groups (NudeNet's 18 labels) -------------------------------------------------------
GENITALS = ["FEMALE_GENITALIA_EXPOSED", "MALE_GENITALIA_EXPOSED", "ANUS_EXPOSED"]
EXPOSED = ["FEMALE_BREAST_EXPOSED", *GENITALS, "BUTTOCKS_EXPOSED"]
COVERED_INTIMATE = [  # underwear, lingerie, swimwear over intimate areas
    "FEMALE_BREAST_COVERED", "FEMALE_GENITALIA_COVERED", "BUTTOCKS_COVERED", "ANUS_COVERED",
]
SKIN = ["BELLY_EXPOSED", "MALE_BREAST_EXPOSED"]
CLOTHED_BUTT = "BUTTOCKS_COVERED"  # NudeNet's label for butts under clothing (any kind)
# What can be switched on and off by itself ([nsfw] never_censor / always_censor, tray > What to
# censor, the API): name -> (menu text, detector labels). The strictness level decides about the rest.
PARTS: dict[str, tuple] = {
    "breasts": ("Bare breasts", ("FEMALE_BREAST_EXPOSED",)),
    "female_genitals": ("Female genitals", ("FEMALE_GENITALIA_EXPOSED",)),
    "male_genitals": ("Male genitals", ("MALE_GENITALIA_EXPOSED",)),
    "butts": ("Bare butts", ("BUTTOCKS_EXPOSED",)),
    "anus": ("Anus", ("ANUS_EXPOSED", "ANUS_COVERED")),
    "covered_breasts": ("Breasts in a bra, swimwear or clothes", ("FEMALE_BREAST_COVERED",)),
    "covered_genitals": ("Crotch in underwear or swimwear", ("FEMALE_GENITALIA_COVERED",)),
    "covered_butts": ("Butts in clothes", ("BUTTOCKS_COVERED",)),
    "belly": ("Bare belly", ("BELLY_EXPOSED",)),
    "male_chest": ("Bare male chest", ("MALE_BREAST_EXPOSED",)),
    "armpits": ("Bare armpits", ("ARMPITS_EXPOSED",)),
    "feet": ("Bare feet", ("FEET_EXPOSED",)),
}


PART_OF = {label: part for part, (_, labels) in PARTS.items() for label in labels}


def _level(labels, scores, padding, pad_ratio, merge, hold_ms):
    whole, tiles, fine = scores
    return {("nsfw", "labels"): labels, ("nsfw", "min_score"): whole,
            ("nsfw", "tile_min_score"): tiles, ("nsfw", "fine_min_score"): fine,
            ("overlay", "padding"): padding, ("overlay", "pad_ratio"): pad_ratio,
            ("overlay", "merge"): merge, ("overlay", "hold_ms"): hold_ms}


# Strictness: what gets censored, how sure the detector must be, and how big the boxes are.
# Scores are needed per scan (whole screen / tiles / small-content tiles): zoomed-in tiles
# make more mistakes - on YouTube every false alarm came from them (up to 0.47), none from the
# whole-screen pass. pad_ratio: extra padding as a share of the box size, per side.
# merge: join boxes that touch into one block. hold_ms: keep a box up this long after a miss.
STRICTNESS: dict[str, dict] = {
    "minimal":     _level(GENITALS, (0.50, 0.60, 0.70), 8, 0.00, False, 300),
    "low":         _level(EXPOSED, (0.45, 0.55, 0.65), 10, 0.05, False, 400),
    "normal":      _level(EXPOSED, (0.40, 0.50, 0.60), 12, 0.10, False, 500),
    "strict":      _level(EXPOSED, (0.25, 0.40, 0.50), 12, 0.25, True, 800),
    "very_strict": _level(EXPOSED + COVERED_INTIMATE, (0.25, 0.40, 0.50), 14, 0.30, True, 1000),
    "max":         _level(EXPOSED + COVERED_INTIMATE + SKIN, (0.20, 0.30, 0.40), 16, 0.40, True, 1200),
}
STRICTNESS_INFO = {
    "minimal": "only exposed genitals; very sure; tight boxes",
    "low": "exposed nudity; very sure; tight boxes",
    "normal": "exposed nudity; fairly sure",
    "strict": "exposed nudity; less sure; padded, merged blocks",
    "very_strict": "+ underwear, lingerie, swimwear",
    "max": "+ bare belly, bare male chest; bigger blocks",
}

# Scan: how hard to look for big and tiny content. tile_rows: scans on every changed frame
# (0 = whole screen, N = N rows of tiles). fine_rows / fine_interval_ms: extra small-tile pass.
SCAN: dict[str, dict] = {
    "fast": {("nsfw", "tile_rows"): [2], ("nsfw", "fine_rows"): 0,
             ("nsfw", "fine_interval_ms"): 0},
    "balanced": {("nsfw", "tile_rows"): [0, 2], ("nsfw", "fine_rows"): 4,
                 ("nsfw", "fine_interval_ms"): 600},
    "thorough": {("nsfw", "tile_rows"): [0, 2], ("nsfw", "fine_rows"): 5,
                 ("nsfw", "fine_interval_ms"): 400},
}

# Detector models. HotScreen (Ultralytics YOLO11, trained on real and anime images, AGPL-3.0 like
# NudeNet) found 22% more clothed butts and 79 of 80 test-file placements against NudeNet's 55,
# with the same false-alarm rate, and is cheaper per frame (docs/detection.md > Detection models).
# name -> (file, input size, family, menu text). Family picks the scan presets below.
MODELS = {
    "hotscreen": ("models/hotscreen/hs-real-anime-y11s-640-fp32.onnx", 640, "yolo640",
                  "HotScreen small  -  best (default)"),
    "hotscreen-nano": ("models/hotscreen/hs-real-anime-y11n-640-fp32.onnx", 640, "yolo640",
                       "HotScreen nano  -  lighter, more false alarms"),
    "nudenet": ("", 320, "nudenet", "NudeNet 320n  -  the original"),
    "nudenet-640": ("models/640m.onnx", 640, "nudenet", "NudeNet 640m"),
}
# Scan presets for 640-px models that take one image at a time (HotScreen): the whole screen at
# 640 sees about as much detail as NudeNet's 8 tiles, so tiles only run in the small-image pass.
SCAN_640: dict[str, dict] = {
    "fast": {("nsfw", "tile_rows"): [0], ("nsfw", "fine_rows"): 0, ("nsfw", "fine_interval_ms"): 0},
    "balanced": {("nsfw", "tile_rows"): [0], ("nsfw", "fine_rows"): 2,
                 ("nsfw", "fine_interval_ms"): 600},
    # over and over: 50 ms from the start of one pass (~60 ms) to the next, 100 on a busy monitor
    "thorough": {("nsfw", "tile_rows"): [0], ("nsfw", "fine_rows"): 3,
                 ("nsfw", "fine_interval_ms"): 50},
}


def _apply_model(cfg: dict) -> None:
    """Resolve [nsfw] model (a name from MODELS, or a path to an .onnx) into model_path,
    model_name, family and (for named models) resolution."""
    n = cfg["nsfw"]
    name = str(n["model"] or "nudenet").strip()
    key = name.lower()
    if key in MODELS:
        file, res, family, _ = MODELS[key]
        path = resolve_path(file) if file else ""
        if file and not Path(path).exists():
            print(f"config: model {key!r} isn't downloaded ({path}); using NudeNet 320n. "
                  "See docs/detection.md > Detection models.")
            key, path, res, family = "nudenet", "", 320, "nudenet"
        n["resolution"] = res
    else:  # a custom model file: its input size comes from the file (or `resolution`)
        path, family = resolve_path(name), "custom"
    n["model_name"], n["model_path"], n["family"] = key, path, family
    # the screen-shaped whole-screen pass needs a model with a free input size (NudeNet's)
    n["wide_active"] = bool(n.get("wide_scan", True)) and family in ("nudenet", "custom")


def available_models() -> dict:
    """Named models whose files are present, for the tray menu."""
    return {k: v[3] for k, v in MODELS.items() if not v[0] or (ROOT / v[0]).exists()}


# Look of censored areas (implemented in effects.py).
STYLES = {
    "pixelate": "Pixelate (mosaic)",
    "blur": "Blur",
    "frosted": "Frosted glass",
    "black": "Black bar",
    "white": "White box",
    "solid": "Solid colour",
    "label": "'CENSORED' label",
    "static": "TV static",
    "stripes": "Hazard stripes",
    "checker": "Checkerboard",
    "hexagons": "Honeycomb mosaic",
    "dots": "Dots (like a printed photo)",
    "thermal": "Heat camera",
    "glitch": "Glitch (blocks that jump about)",
    "hearts": "Hearts",
    "ascii": "ASCII art (letters and symbols)",
    "oil": "Oil painting (big brush strokes)",
    "curtain": "Curtain (red velvet that sways)",
    # Tease styles: the picture partly shows through (see effects.py).
    "veil": "Tease: see-through veil",
    "blinds": "Tease: blinds (peek through gaps)",
    "mesh": "Tease: mesh (little windows)",
    "pulse": "Tease: pulse (fades in and out)",
    "heartbeat": "Tease: heartbeat (shows a little with every beat)",
    "lace": "Tease: lace (little heart-shaped windows)",
    "peek": "Tease: peek (a window under the mouse; stare and it closes)",
    "spotlight": "Tease: spotlight (the screen hidden, a window wanders just past it)",
    # These need the graphics card's drawing (without it they're a plain mosaic, like peek).
    "almost": "Tease: almost (slowly clears up, snaps shut just before)",
    "tiles": "Tease: tiles (little shutters flip open and shut)",
    "searchlight": "Tease: searchlight (a strip of light sweeps over)",
    "tide": "Tease: tide (clears from the edges, never the middle)",
    "steam": "Tease: steam (wipe it with the mouse, it fogs over again)",
    "shy": "Tease: shy (covers up when the mouse comes near)",
    "puzzle": "Tease: puzzle (all there, but in shuffled pieces)",
    "smoke": "Tease: smoke (thick and drifting, the mouse swirls it away)",
    "shatter": "Tease: shattered glass (every shard shows a shifted bit)",
    "hologram": "Tease: hologram (scan lines that flicker and drift)",
}
# Intensity: block size (pixelate/blur/frosted) as a share of the box's short side,
# so big boxes don't keep recognisable shapes. Also scales stripes/checker/static.
# styles that let some of the picture through (see effects.py, fileguard.py)
TEASE = frozenset({"veil", "blinds", "mesh", "pulse", "heartbeat", "lace", "peek", "spotlight",
                   "almost", "tiles", "searchlight", "tide", "steam", "shy", "puzzle", "smoke", "shatter", "hologram"})
# What's drawn around a censor, outside it (gpu_draw.py; only when the graphics card draws).
EDGES = {
    "none": "None",
    "soft": "Soft (fades out around it)",
    "line": "Line",
    "glow": "Glow",
    "beat": "Glow with a heartbeat",
}
# How a censor comes and goes (lively.py; only when the graphics card draws). It covers everything from the first
# moment all the same: what moves is its look.
TRANSITIONS = {
    "soft": "Soft (fades)",
    "zip": "Zip (zips shut, unzips to go)",
    "slam": "Slam (slams down, flies off)",
    "grow": "Grow (from the middle, and back into it)",
    "burn": "Burn (burns in, burns away)",
    "surprise": "Surprise me (another one every time)",
}
# Words on every censor (gpu_draw.py) and what the "label" style says (effects.caption_line).
CAPTIONS = {
    "off": "Off",
    "own": "Your own words (label_text)",
    "teasing": "Teasing",
    "strict": "Strict",
}
INTENSITY = {"lightest": 0.025, "light": 0.05, "medium": 0.10, "heavy": 0.17, "max": 0.30}
# For the tease styles, intensity sets how much of the real picture shows through
# (lightest = nearly all of it ... max = barely visible, but still see-through). For the
# spotlight, it sets how blurred the rest of the screen is (see spotlight.py).
TEASE_VISIBLE = {"lightest": 0.75, "light": 0.60, "medium": 0.45, "heavy": 0.32, "max": 0.20}
COLORS = {  # name -> RGB, for solid / label / stripes / checker
    "black": (0, 0, 0), "white": (255, 255, 255), "grey": (128, 128, 128),
    "pink": (255, 105, 180), "red": (220, 30, 30), "blue": (40, 90, 220),
    "purple": (130, 50, 200), "yellow": (250, 210, 0),
}

# GPU guard defaults. Site names as they appear in browser titles; keywords are whole words.
GUARD_SITES = [
    "pornhub", "pornhub.com", "xvideos", "xvideos.com", "xnxx", "xnxx.com", "xhamster",
    "xhamster.com", "redtube", "youporn", "tube8", "spankbang", "eporner", "beeg", "motherless",
    "porntrex", "txxx", "hqporner", "daftsex", "thisvid", "youjizz", "tnaflix", "sunporno",
    "porn.com", "4tube", "porntube", "fapello", "erome", "rule34", "rule34.xxx", "nhentai",
    "e-hentai", "hanime", "hentaihaven", "f95zone", "chaturbate", "stripchat", "bongacams",
    "camsoda", "cam4", "myfreecams", "livejasmin", "onlyfans", "fansly", "manyvids", "brazzers",
    "realitykings", "bangbros", "naughty america", "clips4sale", "iwara", "sxyprn", "noodlemagazine",
]
GUARD_KEYWORDS = ["porn", "porno", "xxx", "hentai", "nsfw", "sex videos", "sex video",
                  "sex tape", "nude videos", "camgirl", "camgirls", "gonewild"]
GUARD_PLAYERS = [
    "vlc.exe", "Microsoft.Media.Player.exe", "Video.UI.exe", "wmplayer.exe", "mpc-hc64.exe",
    "mpc-hc.exe", "mpc-be64.exe", "mpc-be.exe", "PotPlayerMini64.exe", "PotPlayerMini.exe",
    "PotPlayer64.exe", "mpv.exe", "KMPlayer64.exe", "KMPlayer.exe", "GOM.exe", "GOMPlayer.exe",
    "smplayer.exe", "QuickTimePlayer.exe", "Kodi.exe", "PotPlayer.exe",
]

DEFAULTS: dict = {
    "capture": {"monitor": "all", "max_fps": 30, "method": "auto",
                "busy_fps": 15, "busy_after_s": 1.0, "follow_fps": 60,
                # Wallpaper Engine's animation doesn't count as the screen changing (worker._Wallpaper)
                "ignore_wallpaper": True,
                # screenshots and recordings show the censor too (shield.py); recorder_apps
                # replaces its list of recording / screen-sharing programs
                "censor_captures": True, "recorder_apps": []},
    "nsfw": {
        "enabled": True,
        "strictness": "strict",
        "scan": "balanced",
        "model": "hotscreen",  # see MODELS
        "resolution": 320,       # input size for a custom model file (named models set their own)
        # NudeNet: run the whole-screen pass shaped like the screen (416x256 for 16:9) instead of
        # a padded 320x320 square: 1.7x the detail for the same GPU work. Fixed-size models ignore it.
        "wide_scan": True,
        "use_gpu": True,
        "gpu_device": "auto",
        # Keep the graphics card's clock up while screens are watched, so the first scan after a
        # quiet spell isn't 3-10x slower (detector._KeepReady).
        "keep_gpu_ready": True,
        "threads": 4,
        "cross_check_px": 24,  # see decide.py; 0 turns the cross-scale check off
        # Look again at each find on a sharp, full-resolution crop, straight and mirrored, and
        # keep borderline ones only if both views agree; fits every box tighter (zoom.py).
        "zoom_check": True,
        # A weak new find (score under 0.6) is censored only once two scans in a row see it.
        "confirm_weak": True,
        # Per body part scores, overriding the strictness level's: {label = [whole screen, tiles,
        # small tiles]}, e.g. {"BUTTOCKS_EXPOSED" = [0.30, 0.45, 0.55]}. Empty = one score for all.
        "part_scores": {},
        # Also censor clothed butts (jeans, leggings, shorts, skirts) at every strictness level.
        "clothed_butts": False,
        # Parts never / always censored, whatever the strictness level (names: PARTS). A part in both
        # is censored.
        "never_censor": [],
        "always_censor": [],
        # Never censor the belly: bare-belly detections aren't censored (even at "max" or while
        # escalated), and the belly the detector finds is cut out of the censor shapes around it
        # (worker / shapes.carve), keeping every detected box covered.
        "show_belly": False,
        # Scores a clothed butt needs (whole screen / tiles / small tiles), when that's lower than
        # the strictness level's. Chosen on 300 test-photo placements: 48% of clothed butts
        # caught, 4% false alarms, nearly all on tight lycra (see docs/detection.md > Clothed butts).
        "clothed_butt_scores": [0.25, 0.40, 0.45],
        "test_mode": False,
        "test_labels": [
            "FEMALE_BREAST_COVERED",
            "FEMALE_GENITALIA_COVERED",
            "BUTTOCKS_COVERED",
            "BELLY_EXPOSED",
        ],
    },
    "ocr": {"enabled": False, "interval_ms": 1000, "threads": 4, "words": []},
    "allowlist": {"apps": [], "sites": []},
    "overlay": {"style": "pixelate", "intensity": "medium", "color": "black", "strength": 16,
                # "rounded" = curved shapes that fully contain each area (see shapes.py), "box"
                "shape": "rounded",
                # how far the censor reaches past what was detected (see BOX_SIZES)
                "box_size": "normal",
                # what the "body" shape follows (see BODY_MODELS / segment.py), and how often the
                # outline model looks at the picture again while something's censored
                "body_model": "person", "body_refresh_ms": 300,
                # draw the censor on the graphics card (gpu_draw.py) instead of the processor
                "gpu_drawing": True,
                # strict mode: the card shows its own copy of the screen, this much (ms) behind the real
                # one, and only pictures that have been scanned. New content waits up to strict_small_ms
                # for the small-content scan too. Needs gpu_drawing.
                "strict": False, "strict_delay_ms": 20, "strict_small_ms": 120,
                # around each censor (see EDGES), how wide in px and in which colour; and how long
                # (ms) an old shape takes to fade out under the new one. Only when the card draws.
                "edge": "none", "edge_width": 6, "edge_color": "white", "fade_ms": 120,
                # more that only the card draws (lively.py): how a censor comes and goes (see TRANSITIONS), whether it
                # wobbles when what's under it moves fast, pulses with the sound that's playing, and chips where you
                # click on it (what shows through the chips is never more than the intensity's share: TEASE_VISIBLE)
                "transition": "soft", "jelly": False, "beat_sync": False, "damage": False,
                # a style of their own for some parts: {PARTS name = style}, e.g. { breasts = "hearts" }
                "part_styles": {},
                # words on the censors (see CAPTIONS), and your own / what the "label" style says
                "caption": "off", "label_text": "CENSORED",
                # spotlight tease: how far its window slips into what's censored now and then
                # (share of the window's radius; 0 = never)
                "spotlight_slip": 0.15,
                # spotlight tease: how its window moves (see SPOTLIGHT_MOTIONS / spotlight.py)
                "spotlight_motion": "track",
                # hide faces too while something NSFW is censored (see FACE_CENSOR)
                "face_censor": "off",
                # Pulse style (see effects.pulse_visibility). None = automatic / cycling.
                "pulse_period_s": 3.0, "pulse_peak": None, "pulse_floor": 0.0, "pulse_level": None},
    # Mute an app's sound while something in its window is censored (see audio.py).
    # delay_with_strict: play all sound later too in strict mode, so it stays with the picture
    # (see sound_delay.py).
    "audio": {"mute_censored": True, "delay_with_strict": True},
    # The teasing director (see tease.py): censors that play with you. show: how much a treat may let through.
    "tease": {"enabled": False, "mood": "playful", "pace": "normal", "show": "nothing", "punish": "sometimes",
              "surprises": True, "words": True, "follow_mouse": True,
              # follow_scene: your intensity goes lighter in a calm scene and heavier in an intense one. uncover: how
              # often a censored part is left bare for a moment (then all of it shows, whatever `show` says).
              "follow_scene": False, "uncover": "never"},
    # Escalation (see escalate.py): while a porn website or an NSFW video (by its title or file
    # name) is open, raise strictness to `level`, until hold_minutes after the last one closed,
    # and log it in logs\escalation.log. Uses the site / keyword / browser / player lists from
    # [gpu_guard]. check_files: also look at the video files media players have open.
    "escalate": {"enabled": True, "level": "max", "hold_minutes": 10, "check_seconds": 2,
                 "check_files": True, "strict_mode": False,
                 # on-screen text (OCR): its own switch, as it costs GPU / CPU (escalate.TextWatch)
                 "check_text": False, "text_seconds": 5, "text_min_matches": 2,
                 "text_ignore_apps": []},
    # Watchdog (see watchdog.py): start screen-censor again if it's closed without Quit.
    "watchdog": {"enabled": True},
    # Control API (see api.py): another program can take control and change settings.
    "api": {"enabled": True, "host": "127.0.0.1", "port": 8765, "token": ""},
    # GPU guard / gaming mode (see guard.py).
    "gpu_guard": {
        "enabled": True,
        # Also block porn sites in the hosts file while gaming mode is on (needs the admin
        # helper from admin\install.ps1; without it this does nothing).
        "network_block": True,
        # GPU load from everything except screen-censor itself (see gpu_monitor.py)
        "on_percent": 90, "on_seconds": 5,
        "off_percent": 70, "off_seconds": 30,
        "sites": GUARD_SITES,
        "keywords": GUARD_KEYWORDS,
        "browsers": ["brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe",
                     "vivaldi.exe", "waterfox.exe", "librewolf.exe", "iexplore.exe"],
        "players": GUARD_PLAYERS,
    },
}

_ALIASES = {"very strict": "very_strict", "verystrict": "very_strict", "maximum": "max",
            "extreme": "max",  # removed level: old settings / API calls / saved locks still work
            "pixelated": "pixelate", "pixel": "pixelate", "mosaic": "pixelate",
            "black_bar": "black", "blackbar": "black", "bar": "black", "censored": "label",
            "noise": "static", "glass": "frosted", "gray": "grey",
            "tease": "veil", "see_through": "veil", "seethrough": "veil", "blind": "blinds",
            "letters": "ascii", "painting": "oil", "velvet": "curtain", "glass_shards": "shatter", "shattered": "shatter",
            "net": "mesh", "fade": "pulse", "heart_beat": "heartbeat", "honeycomb": "hexagons", "halftone": "dots", "spot": "spotlight", "peephole": "spotlight",
            "lighter": "lightest", "very_light": "lightest", "very light": "lightest"}


def _norm(value: str) -> str:
    v = str(value).strip().lower()
    return _ALIASES.get(v, v.replace(" ", "_"))


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _apply_preset(cfg: dict, presets: dict, name_key: str) -> None:
    name = cfg["nsfw"][name_key] = _norm(cfg["nsfw"][name_key])
    if name not in presets:
        raise SystemExit(f"config: {name_key} = {name!r}; use one of {', '.join(presets)}")
    explicit = cfg["_explicit"]
    for (section, key), value in presets[name].items():
        if (section, key) not in explicit:  # an explicit setting in config.toml wins
            cfg[section][key] = copy.deepcopy(value)
    if name_key == "scan":
        rows = cfg["nsfw"]["tile_rows"]
        cfg["nsfw"]["tile_rows"] = list(rows) if isinstance(rows, (list, tuple)) else [rows]


SHAPES = {"rounded": "Rounded (curves around the area)", "box": "Box",
          "body": "Body (follows the outline of the body inside each area)",
          "exact": "Exact (the outline of each censored part itself; needs MobileSAM)"}
# What the "body" shape follows: an outline model (models\segment, see segment.py) or skin colour.
BODY_MODELS = {
    "person": "Person outline (U2-Net, clothes included)",
    "object": "Object outline (MobileSAM, tightest)",
    "part": "Just the body part (part models in models\\parts, if you have them)",
    "skin": "Skin colour (no model)",
}

# Hide faces too while something NSFW is censored on that monitor, and how (worker.face_patches).
FACE_CENSOR = {
    "off": "Off",
    "same": "Same style as the rest",
    "blur": "Blur",
    "pixelate": "Pixelate",
    "black": "Black",
    "eye_bar": "Black bar over the eyes",
    "emoji": "Smiley",
}

# The teasing director's settings (tease.py), and what the tray says about them.
TEASE_MOODS = {
    "gentle": "Gentle  -  treats come easily",
    "playful": "Playful  -  about half the time, and it bluffs",
    "cruel": "Cruel  -  long waits, mostly no",
}
TEASE_PACES = {"slow": "Slow", "normal": "Normal", "fast": "Fast"}
TEASE_SHOW = {
    "nothing": "Nothing  -  a treat is hearts, still fully covered",
    "little": "A little  -  up to a fifth shows, for a few seconds",
    "more": "More  -  from a fifth up to nearly half",
    "lots": "A lot  -  from a fifth up to 60%",
    "most": "Nearly everything  -  from a fifth up to three quarters",
}
TEASE_PUNISH = {
    "never": "Never",
    "sometimes": "Sometimes  -  half the times you're caught, and now and then for no reason",
    "often": "Often  -  nearly every time, and more at random",
}
TEASE_UNCOVER = {
    "never": "Never",
    "sometimes": "Sometimes  -  one part, every minute or so, for a few seconds",
    "often": "Often  -  one part, every 20 seconds or so",
}
# How the spotlight tease's window moves (spotlight.py).
SPOTLIGHT_MOTIONS = {
    "track": "Tracks a body part, then switches",
    "orbit": "Circles around what's censored",
}

# Box size: how far the censor reaches past what the detector found. "normal" is the strictness
# level's padding; the smaller sizes drop the padding, then shrink the detector's own box around
# its centre, down to "barely", which just about hides what was found (with the rounded shape,
# its curve lands on the detector's box). Below "smaller" touching boxes aren't merged into one
# block either, since that would make them bigger again.
BOX_SIZES = {
    "normal": "Normal (padding from the strictness level)",
    "smaller": "Smaller (half the padding)",
    "snug": "Snug (exactly what was detected)",
    "tight": "Tight (a bit inside what was detected)",
    "barely": "Barely (just about hides it)",
}
# name -> (share of the level's padding, shrink of the detected box for the rounded / box shape,
#          merging allowed). A box hides less than an oval through its corners, so it shrinks less:
# at "barely" the rounded shape still covers ~84% of the detected area (its corners are left out,
# usually background) and the box ~72% (thin strips along its edges are left out).
_BOX_GEOMETRY = {
    "normal": (1.0, (1.0, 1.0), True),
    "smaller": (0.5, (1.0, 1.0), True),
    "snug": (0.0, (1.0, 1.0), False),
    "tight": (0.0, (0.85, 0.92), False),
    "barely": (0.0, (0.72, 0.85), False),
}


# The "exact" shape: name -> (share of the level's padding the outline model's box gets, how far the oval shown until
# the outline is there reaches, in half box sizes: 1.41 goes through the box's corners). The model outlines whatever
# is in its box, so padding makes the outline itself take in more than the part (docs/look.md > Exact shape). The box
# is never shrunk: that would cut the outline short. Last: after how many complete scans in a row with nothing there
# a box goes (0: only once it's hold_ms old). On moving video those left-over boxes were most of the extra.
_EXACT_FIT = {
    "normal": (0.5, 2 ** 0.5, 0),
    "smaller": (0.4, 1.3, 0),
    "snug": (0.3, 1.25, 0),
    "tight": (0.2, 1.2, 6),
    "barely": (0.13, 1.15, 4),
}


def first_oval(o: dict) -> float:
    """How far the exact shape's oval reaches while an area has no outline yet (_EXACT_FIT)."""
    return _EXACT_FIT[o.get("box_size", "normal")][1]


def box_geometry(o: dict) -> dict:
    """padding / pad_ratio / shrink / merge to use, from the [overlay] settings and box_size."""
    if o.get("shape") == "exact":
        share, _, scans = _EXACT_FIT[o.get("box_size", "normal")]
        return {"padding": int(round(o["padding"] * share)), "pad_ratio": o["pad_ratio"] * share,
                "shrink": 1.0, "merge": False, "scans": scans, "both_ways": 1.0 if scans else 0.0,
                "unsure": (int(round(o["padding"] * 0.5)), o["pad_ratio"] * 0.5) if scans else (0, 0.0)}
    share, shrinks, merge_ok = _BOX_GEOMETRY[o.get("box_size", "normal")]
    shrink = shrinks[1] if o.get("shape") == "box" else shrinks[0]
    return {"padding": int(round(o["padding"] * share)), "pad_ratio": o["pad_ratio"] * share,
            "shrink": shrink, "merge": bool(o["merge"]) and merge_ok}


def label_text_ok(text) -> bool:
    """The "label" style's font only has plain (ASCII) characters."""
    return isinstance(text, str) and bool(text.strip()) and re.fullmatch(r"[ -~]{1,24}", text) is not None


def part_styles(value) -> dict:
    """[overlay] part_styles with its names as they should be. ValueError if one isn't a part or a style."""
    if not isinstance(value, dict):
        raise ValueError('must be parts and their styles, like { breasts = "hearts" }')
    out = {}
    for part, style in value.items():
        part, style = _norm(str(part)), _norm(str(style))
        if part not in PARTS:
            raise ValueError(f"has {part!r}; use {', '.join(PARTS)}")
        if style not in STYLES or style == "spotlight":  # (that one hides the whole screen)
            raise ValueError(f"has {style!r} for {part}; use one of {', '.join(s for s in STYLES if s != 'spotlight')}")
        out[part] = style
    return out


def _check_look(cfg: dict) -> None:
    o = cfg["overlay"]
    for key, allowed in (("style", STYLES), ("intensity", INTENSITY), ("shape", SHAPES),
                         ("box_size", BOX_SIZES), ("body_model", BODY_MODELS),
                         ("spotlight_motion", SPOTLIGHT_MOTIONS), ("face_censor", FACE_CENSOR),
                         ("edge", EDGES), ("caption", CAPTIONS), ("transition", TRANSITIONS)):
        o[key] = _norm(o[key])
        if o[key] not in allowed:
            raise SystemExit(f"config: {key} = {o[key]!r}; use one of {', '.join(allowed)}")
    for key in ("color", "edge_color"):
        color = _norm(o[key])
        if color not in COLORS and not re.fullmatch(r"#[0-9a-f]{6}", color):
            raise SystemExit(f"config: {key} = {o[key]!r}; use one of {', '.join(COLORS)} or #RRGGBB")
        o[key] = color
    for key, lo, hi in (("edge_width", 1, 40), ("fade_ms", 0, 1000), ("strict_delay_ms", 0, 1000),
                        ("strict_small_ms", 0, 300)):
        v = o[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise SystemExit(f"config: {key} = {v!r}; use a number from {lo} to {hi}")
    if not label_text_ok(o["label_text"]):
        raise SystemExit(f"config: label_text = {o['label_text']!r}; use 1 to 24 plain letters, digits and signs")
    try:
        o["part_styles"] = part_styles(o["part_styles"])
    except ValueError as e:
        raise SystemExit(f"config: part_styles {e}") from None
    p = o["pulse_period_s"]
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0.2 <= p <= 600:
        raise SystemExit(f"config: pulse_period_s = {p!r}; use seconds from 0.2 to 600")
    for key in ("pulse_peak", "pulse_floor", "pulse_level"):
        v = o.get(key)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1):
            raise SystemExit(f"config: {key} = {v!r}; use a number from 0 to 1")
    v = o.get("spotlight_slip", 0.15)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 0.5:
        raise SystemExit(f"config: spotlight_slip = {v!r}; use a share of the window from 0 to 0.5")


def _check_types(cfg: dict) -> None:
    """A number where a number belongs, and so on: a text there would only fail later, in the middle of
    the detection."""
    presets = {k: v for level in (STRICTNESS["strict"], SCAN["balanced"]) for k, v in level.items()}
    known = presets | {(s, k): v for s, d in DEFAULTS.items() for k, v in d.items() if v is not None}
    for (section, key), usual in known.items():
        v = cfg[section][key]
        if (section, key) in (("capture", "monitor"), ("nsfw", "gpu_device")):
            good, want = isinstance(v, (int, str)) and not isinstance(v, bool), "a number or a word"
        elif isinstance(usual, bool):
            good, want = isinstance(v, bool), "true or false"
        elif isinstance(usual, (int, float)):
            good, want = isinstance(v, (int, float)) and not isinstance(v, bool), "a number"
        elif isinstance(usual, list):
            good, want = isinstance(v, list), 'a list, like ["one", "two"]'
        elif isinstance(usual, dict):
            good, want = isinstance(v, dict), "{ NAME = value }"
        else:
            good, want = isinstance(v, str), "a text in quotes"
        if not good:
            raise SystemExit(f"config: [{section}] {key} = {v!r}; use {want}")


def load(path: Path = CONFIG_PATH) -> dict:
    """The settings. SystemExit, saying what's wrong, if the file has a mistake in it."""
    data: dict = {}
    if path.exists():
        with path.open("rb") as f:
            try:
                data = tomllib.load(f)
            except ValueError as e:  # not TOML, or not UTF-8
                raise SystemExit(f"config: {path.name} has a typo: {e}") from None
    for section in DEFAULTS:
        if not isinstance(data.get(section, {}), dict):
            raise SystemExit(f"config: {section} is the name of a section: write [{section}] above its settings")
    cfg = _merge(DEFAULTS, data)
    cfg["_explicit"] = {(s, k) for s, d in data.items() if isinstance(d, dict) for k in d}
    cfg["_path"] = path
    _apply_preset(cfg, STRICTNESS, "strictness")
    _apply_model(cfg)
    _apply_preset(cfg, _scan_presets(cfg), "scan")
    _check_types(cfg)
    _check_look(cfg)
    _check_parts(cfg)
    _check_escalate(cfg)
    t = cfg["tease"]
    for key, allowed in (("mood", TEASE_MOODS), ("pace", TEASE_PACES), ("show", TEASE_SHOW), ("punish", TEASE_PUNISH),
                         ("uncover", TEASE_UNCOVER)):
        t[key] = _norm(t[key])
        if t[key] not in allowed:
            raise SystemExit(f"config: [tease] {key} = {t[key]!r}; use one of {', '.join(allowed)}")
    return cfg


def _check_parts(cfg: dict) -> None:
    for key in ("never_censor", "always_censor"):
        v = cfg["nsfw"][key]
        if not isinstance(v, list) or not all(isinstance(x, str) and _norm(x) in PARTS for x in v):
            raise SystemExit(f"config: [nsfw] {key} = {v!r}; use a list with any of {', '.join(PARTS)}")
        cfg["nsfw"][key] = [_norm(x) for x in v]


def _check_escalate(cfg: dict) -> None:
    e = cfg["escalate"]
    e["level"] = _norm(e["level"])
    if e["level"] not in STRICTNESS:
        raise SystemExit(f"config: [escalate] level = {e['level']!r}; use one of {', '.join(STRICTNESS)}")
    for key, lo, hi in (("hold_minutes", 0, 1440), ("check_seconds", 0.5, 60), ("text_seconds", 1, 600),
                        ("text_min_matches", 1, 100)):
        v = e[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise SystemExit(f"config: [escalate] {key} = {v!r}; use a number from {lo} to {hi}")


def _scan_presets(cfg: dict) -> dict:
    return SCAN_640 if cfg["nsfw"].get("family") == "yolo640" else SCAN


def set_model(cfg: dict, name: str) -> None:  # needs a restart of the monitors
    cfg["nsfw"]["model"] = name
    _apply_model(cfg)
    _apply_preset(cfg, _scan_presets(cfg), "scan")


# --- changing settings while running (tray menu) -------------------------------------------------
# The detection threads read these dicts on every loop, so changes apply on the next frame.

def strict_on(cfg: dict) -> bool:
    """Strict mode: switched on, or on by itself while a porn site / NSFW video is open (escalate.py)."""
    return bool(cfg["overlay"].get("strict")
                or cfg.get("_escalated") and cfg.get("escalate", {}).get("strict_mode"))


def set_strictness(cfg: dict, name: str) -> None:
    cfg["nsfw"]["strictness"] = name
    _apply_preset(cfg, STRICTNESS, "strictness")


def set_scan(cfg: dict, name: str) -> None:  # needs a restart of the monitors (batch sizes)
    cfg["nsfw"]["scan"] = name
    _apply_preset(cfg, _scan_presets(cfg), "scan")


STRICT_DELAYS = {20: "20 ms  -  shortest", 60: "60 ms  -  the sound keeps up exactly",
                 150: "150 ms  -  for videos; what it finds a little later is covered from the start too",
                 300: "300 ms  -  for videos, with more time to look",
                 500: "Half a second  -  even more time to look",
                 1000: "1 second  -  the best censoring, for watching only: clicks and typing show a second late"}


def chosen(cfg: dict, section: str, key: str):
    """What a choice in the menu stands at. Section "part_styles": that part's own style, or "same"."""
    if section == "part_styles":
        return cfg["overlay"]["part_styles"].get(key, "same")
    return (worded(cfg, cfg["overlay"]) if (section, key) == ("overlay", "caption") else cfg[section]).get(key)


def worded(cfg: dict, overlay: dict) -> dict:
    """This look, without its caption while [tease] words is off: then there are no words on the censors at all."""
    return dict(overlay, caption="off") if overlay.get("caption", "off") != "off" and not cfg["tease"]["words"] else overlay


def set_look(cfg: dict, key: str, value: str) -> None:
    cfg["overlay"][key] = value
    _check_look(cfg)
    if key == "caption" and cfg["overlay"]["caption"] != "off":
        cfg["tease"]["words"] = True  # (whoever picks words wants to see them)


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml_value(str(k))} = {_toml_value(v)}" for k, v in value.items()) + "}"
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


def write_file(path: Path, text: str) -> None:
    """Write a file so that whoever reads it meanwhile, or a power cut, finds the old one or the new one,
    never half of one."""
    new = path.with_name(path.name + ".new")
    with new.open("w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    for _ in range(50):
        try:
            os.replace(new, path)
            return
        except PermissionError:  # somebody is reading it just now
            time.sleep(0.01)
    path.write_text(text, encoding="utf-8")
    new.unlink(missing_ok=True)


# Called after every save_setting: fn(section, key, old value text or None, new value, source).
# source: "app" (tray menu, API token) or "guard" (fileguard putting a loosening edit back).
SAVE_HOOKS: list = []


def save_setting(path: Path, section: str, key: str, value, source: str = "app") -> None:
    """Set `key = value` in [section] of config.toml, keeping everything else (comments too).
    A value spread over several lines (a list) is replaced as a whole. None: take the setting out."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = text.splitlines()
    line_new = None if value is None else f"{key} = {_toml_value(value)}"
    current, start, old = None, None, None
    for i, line in enumerate(lines):
        header = re.match(r"\s*\[([^\]]+)\]\s*(#.*)?$", line)
        if header:
            current = header.group(1).strip()
            if current == section:
                start = i
            continue
        if current == section and re.match(rf"\s*{re.escape(key)}\s*=", line):
            end = i
            if re.match(rf"\s*{re.escape(key)}\s*=\s*\[", line) and "]" not in line.split("#")[0]:
                while end + 1 < len(lines) and "]" not in lines[end].split("#")[0]:
                    end += 1  # a list over several lines: up to its closing bracket
            old = re.sub(r"\s+#.*$", "", " ".join(x.strip() for x in lines[i:end + 1]).split("=", 1)[1]).strip()
            comment = re.search(r"\s+#.*$", line) if end == i else None
            lines[i:end + 1] = [line_new + (comment.group(0) if comment else "")] if line_new else []
            break
    else:
        if line_new is None:
            return
        if start is None:
            lines += ["", f"[{section}]", line_new]
        else:
            lines.insert(start + 1, line_new)
    write_file(path, "\n".join(lines) + "\n")
    for fn in SAVE_HOOKS:
        try:
            fn(section, key, old, value, source)
        except Exception as e:  # a hook must never stop a setting from being saved
            print(f"config: save hook failed: {e}")


def resolve_path(p: str) -> str:
    """Model paths in config are relative to the project folder."""
    if not p:
        return ""
    path = Path(p)
    return str(path if path.is_absolute() else ROOT / path)


def color_bgr(name: str) -> tuple[int, int, int]:
    if name.startswith("#"):
        r, g, b = (int(name[i:i + 2], 16) for i in (1, 3, 5))
    else:
        r, g, b = COLORS[name]
    return (b, g, r)


def threshold_for(n: dict, rows: int, label: str | None = None) -> float:
    """Score a detection needs, given the scan that found it (Detection.rows) and its label."""
    if rows <= 0:
        k, need = 0, n["min_score"]
    elif n["fine_rows"] and rows >= n["fine_rows"]:
        k, need = 2, n["fine_min_score"]
    else:
        k, need = 1, n["tile_min_score"]
    if label == CLOTHED_BUTT and n.get("clothed_butts"):
        need = min(need, float(n["clothed_butt_scores"][k]))
    part = (n.get("part_scores") or {}).get(label)
    if part:
        need = float(part[min(k, len(part) - 1)])
    return need


BELLIES = ("BELLY_EXPOSED", "BELLY_COVERED")


def _labels_of(parts) -> set[str]:
    return {label for p in parts or () for label in PARTS[p][1]}


def part_on(cfg: dict, part: str) -> bool:
    """Whether this part (PARTS) is being censored now."""
    return bool(_labels_of([part]) & active_labels(cfg, False))


def set_part(cfg: dict, part: str, on: bool) -> list[str]:
    """Switch one part on or off, whatever the strictness level. The [nsfw] settings that changed."""
    n = cfg["nsfw"]
    old = {k: n[k] for k in ("never_censor", "always_censor", "show_belly")}
    never, always = ([p for p in n[k] if p != part] for k in ("never_censor", "always_censor"))
    if on and part == "belly":
        n["show_belly"] = False
    if on:
        n["always_censor"], n["never_censor"] = always, never
        if not part_on(cfg, part):  # not at this strictness level
            n["always_censor"] = always + [part]
    else:
        n["never_censor"], n["always_censor"] = never + [part], always
    return [k for k, v in old.items() if n[k] != v]


def active_labels(cfg: dict, test_mode: bool | None = None) -> set[str]:
    n = cfg["nsfw"]
    labels = set(n["labels"])
    if n.get("clothed_butts"):
        labels.add(CLOTHED_BUTT)
    labels -= _labels_of(n.get("never_censor"))
    labels |= _labels_of(n.get("always_censor"))
    if n["test_mode"] if test_mode is None else test_mode:
        labels |= set(n["test_labels"])
    if n.get("show_belly"):
        labels -= set(BELLIES)
    return labels
