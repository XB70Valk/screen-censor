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
import re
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
    "thorough": {("nsfw", "tile_rows"): [0], ("nsfw", "fine_rows"): 3,
                 ("nsfw", "fine_interval_ms"): 400},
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
    # Tease styles: the picture partly shows through (see effects.py).
    "veil": "Tease: see-through veil",
    "blinds": "Tease: blinds (peek through gaps)",
    "mesh": "Tease: mesh (little windows)",
    "pulse": "Tease: pulse (fades in and out)",
    "spotlight": "Tease: spotlight (the screen hidden, a window wanders just past it)",
}
# Intensity: block size (pixelate/blur/frosted) as a share of the box's short side,
# so big boxes don't keep recognisable shapes. Also scales stripes/checker/static.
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
        "threads": 4,
        "cross_check_px": 24,  # see decide.py; 0 turns the cross-scale check off
        # Also censor clothed butts (jeans, leggings, shorts, skirts) at every strictness level.
        "clothed_butts": False,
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
    "audio": {"mute_censored": True},
    # Escalation (see escalate.py): while a porn website or an NSFW video (by its title or file
    # name) is open, raise strictness to `level`, until hold_minutes after the last one closed,
    # and log it in logs\escalation.log. Uses the site / keyword / browser / player lists from
    # [gpu_guard]. check_files: also look at the video files media players have open.
    "escalate": {"enabled": True, "level": "max", "hold_minutes": 10, "check_seconds": 2,
                 "check_files": True,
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
            "net": "mesh", "fade": "pulse", "spot": "spotlight", "peephole": "spotlight",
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
          "body": "Body (follows the outline of the body inside each area)"}
# What the "body" shape follows: an outline model (models\segment, see segment.py) or skin colour.
BODY_MODELS = {
    "person": "Person outline (U2-Net, clothes included)",
    "object": "Object outline (MobileSAM, tightest)",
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


def box_geometry(o: dict) -> dict:
    """padding / pad_ratio / shrink / merge to use, from the [overlay] settings and box_size."""
    share, shrinks, merge_ok = _BOX_GEOMETRY[o.get("box_size", "normal")]
    shrink = shrinks[1] if o.get("shape") == "box" else shrinks[0]
    return {"padding": int(round(o["padding"] * share)), "pad_ratio": o["pad_ratio"] * share,
            "shrink": shrink, "merge": bool(o["merge"]) and merge_ok}


def _check_look(cfg: dict) -> None:
    o = cfg["overlay"]
    for key, allowed in (("style", STYLES), ("intensity", INTENSITY), ("shape", SHAPES),
                         ("box_size", BOX_SIZES), ("body_model", BODY_MODELS),
                         ("spotlight_motion", SPOTLIGHT_MOTIONS), ("face_censor", FACE_CENSOR)):
        o[key] = _norm(o[key])
        if o[key] not in allowed:
            raise SystemExit(f"config: {key} = {o[key]!r}; use one of {', '.join(allowed)}")
    color = _norm(o["color"])
    if color not in COLORS and not re.fullmatch(r"#[0-9a-f]{6}", color):
        raise SystemExit(f"config: color = {o['color']!r}; use one of {', '.join(COLORS)} or #RRGGBB")
    o["color"] = color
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


def load(path: Path = CONFIG_PATH) -> dict:
    data: dict = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
    cfg = _merge(DEFAULTS, data)
    cfg["_explicit"] = {(s, k) for s, d in data.items() if isinstance(d, dict) for k in d}
    cfg["_path"] = path
    _apply_preset(cfg, STRICTNESS, "strictness")
    _apply_model(cfg)
    _apply_preset(cfg, _scan_presets(cfg), "scan")
    _check_look(cfg)
    _check_escalate(cfg)
    return cfg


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

def set_strictness(cfg: dict, name: str) -> None:
    cfg["nsfw"]["strictness"] = name
    _apply_preset(cfg, STRICTNESS, "strictness")


def set_scan(cfg: dict, name: str) -> None:  # needs a restart of the monitors (batch sizes)
    cfg["nsfw"]["scan"] = name
    _apply_preset(cfg, _scan_presets(cfg), "scan")


def set_look(cfg: dict, key: str, value: str) -> None:
    cfg["overlay"][key] = value
    _check_look(cfg)


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


# Called after every save_setting: fn(section, key, old value text or None, new value, source).
# source: "app" (tray menu, API token) or "guard" (fileguard putting a loosening edit back).
SAVE_HOOKS: list = []


def save_setting(path: Path, section: str, key: str, value, source: str = "app") -> None:
    """Set `key = value` in [section] of config.toml, keeping everything else (comments too).
    A value spread over several lines (a list) is replaced as a whole."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = text.splitlines()
    line_new = f"{key} = {_toml_value(value)}"
    current, start, old = None, None, None
    for i, line in enumerate(lines):
        header = re.match(r"\s*\[([^\]]+)\]\s*$", line)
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
            lines[i:end + 1] = [line_new + (comment.group(0) if comment else "")]
            break
    else:
        if start is None:
            lines += ["", f"[{section}]", line_new]
        else:
            lines.insert(start + 1, line_new)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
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
    return need


BELLIES = ("BELLY_EXPOSED", "BELLY_COVERED")


def active_labels(cfg: dict, test_mode: bool | None = None) -> set[str]:
    n = cfg["nsfw"]
    labels = set(n["labels"])
    if n.get("clothed_butts"):
        labels.add(CLOTHED_BUTT)
    if n["test_mode"] if test_mode is None else test_mode:
        labels |= set(n["test_labels"])
    if n.get("show_belly"):
        labels -= set(BELLIES)
    return labels
