"""Local control API: another program can take control of screen-censor and change any setting.

While a controller holds control, its settings override the user's and the tray menu is locked.
When it releases control, the user's own settings (config.toml) come back. API changes are
never written to config.toml. Control survives a restart (logs/api_state.json) until released.

HTTP + JSON on http://127.0.0.1:<port>, every request needs the token:
    Authorization: Bearer <token>        (or header  X-API-Token: <token>)

    GET  /status            locked?, controller, current settings, monitors
    GET  /options           allowed values (levels, styles, labels, setting names)
    POST /control/acquire   {"controller": "name"}              take control
    POST /control/release   {}                                  give control back
    POST /settings          {"strictness": "max", "style": "black", ...}
                            (takes control automatically if nobody has it)
    POST /schedule          {"after_seconds": 1200, "settings": {"paused": false}, "label": "freetime"}
                            apply those settings once, that many seconds from now, on their own
                            (one pending change per label; empty settings cancel that label)

See API.md, and tools/api_client.py for a ready-made client.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot

from . import config, tamper, tease

STATE_FILE = config.ROOT / "logs" / "api_state.json"
MAX_BODY = 64 * 1024


# --- settings the API can change ----------------------------------------------------------------
# flat name -> (section, key, kind, restart_needed)
#   kind: a type, a dict of allowed names, ("range", lo, hi, int | float), "labels", "monitor",
#   "words", "apps", "rows" (list of tile rows), "scores3" (3 scores 0..1) or "gpu"
# Everything in config.toml can be changed here, except [api] itself (a controller could lock
# itself out) and `resolution` (only for custom model files; named models set their own).
SETTINGS: dict[str, tuple] = {
    "strictness":       ("nsfw", "strictness", config.STRICTNESS, False),
    "scan":             ("nsfw", "scan", config.SCAN, True),
    "model":            ("nsfw", "model", config.MODELS, True),
    "wide_scan":        ("nsfw", "wide_scan", bool, True),
    "style":            ("overlay", "style", config.STYLES, False),
    "intensity":        ("overlay", "intensity", config.INTENSITY, False),
    "color":            ("overlay", "color", "color", False),
    "shape":            ("overlay", "shape", config.SHAPES, False),
    "box_size":         ("overlay", "box_size", config.BOX_SIZES, False),
    "body_model":       ("overlay", "body_model", config.BODY_MODELS, False),
    "spotlight_slip":   ("overlay", "spotlight_slip", ("range", 0.0, 0.5, float), False),
    "spotlight_motion": ("overlay", "spotlight_motion", config.SPOTLIGHT_MOTIONS, False),
    "face_censor":      ("overlay", "face_censor", config.FACE_CENSOR, False),
    "gpu_drawing":      ("overlay", "gpu_drawing", bool, False),  # read every frame
    "strict":           ("overlay", "strict", bool, False),
    "strict_delay_ms":  ("overlay", "strict_delay_ms", ("range", 0, 1000, int), False),
    "strict_small_ms":  ("overlay", "strict_small_ms", ("range", 0, 300, int), False),
    "edge":             ("overlay", "edge", config.EDGES, False),
    "edge_width":       ("overlay", "edge_width", ("range", 1, 40, int), False),
    "edge_color":       ("overlay", "edge_color", "color", False),
    "fade_ms":          ("overlay", "fade_ms", ("range", 0, 1000, int), False),
    "caption":          ("overlay", "caption", config.CAPTIONS, False),
    "label_text":       ("overlay", "label_text", "label", False),
    "part_styles":      ("overlay", "part_styles", "part_styles", False),
    "transition":       ("overlay", "transition", config.TRANSITIONS, False),
    "jelly":            ("overlay", "jelly", bool, False),
    "beat_sync":        ("overlay", "beat_sync", bool, False),
    "damage":           ("overlay", "damage", bool, False),
    # the teasing director (see tease.py)
    "tease":            ("tease", "enabled", bool, False),
    "tease_mood":       ("tease", "mood", config.TEASE_MOODS, False),
    "tease_pace":       ("tease", "pace", config.TEASE_PACES, False),
    "tease_show":       ("tease", "show", config.TEASE_SHOW, False),
    "tease_punish":     ("tease", "punish", config.TEASE_PUNISH, False),
    "tease_surprises":  ("tease", "surprises", bool, False),
    "tease_words":      ("tease", "words", bool, False),
    "tease_mouse":      ("tease", "follow_mouse", bool, False),
    "tease_scene":      ("tease", "follow_scene", bool, False),
    "tease_uncover":    ("tease", "uncover", config.TEASE_UNCOVER, False),
    "body_refresh_ms":  ("overlay", "body_refresh_ms", ("range", 100, 10000, int), False),
    "paused":           ("_state", "paused", bool, False),
    "test_mode":        ("_state", "test_mode", bool, False),
    "test_labels":      ("nsfw", "test_labels", "labels", False),
    "start_with_windows": ("_state", "start_with_windows", bool, False),
    "detection_enabled": ("nsfw", "enabled", bool, True),
    "labels":           ("nsfw", "labels", "labels", False),
    "min_score":        ("nsfw", "min_score", float, False),
    "tile_min_score":   ("nsfw", "tile_min_score", float, False),
    "fine_min_score":   ("nsfw", "fine_min_score", float, False),
    "cross_check_px":   ("nsfw", "cross_check_px", int, False),
    "pulse_period_s":   ("overlay", "pulse_period_s", "seconds", False),
    "pulse_peak":       ("overlay", "pulse_peak", "share_or_null", False),
    "pulse_floor":      ("overlay", "pulse_floor", float, False),
    "pulse_level":      ("overlay", "pulse_level", "share_or_null", False),
    "never_censor":     ("nsfw", "never_censor", "parts", False),
    "always_censor":    ("nsfw", "always_censor", "parts", False),
    "clothed_butts":    ("nsfw", "clothed_butts", bool, False),
    "show_belly":       ("nsfw", "show_belly", bool, False),
    "clothed_butt_scores": ("nsfw", "clothed_butt_scores", "scores3", False),
    "tile_rows":        ("nsfw", "tile_rows", "rows", True),
    "fine_rows":        ("nsfw", "fine_rows", ("range", 0, 8, int), True),
    "fine_interval_ms": ("nsfw", "fine_interval_ms", ("range", 0, 10000, int), True),
    "watchdog":         ("watchdog", "enabled", bool, False),
    # escalation (see escalate.py): max strictness while porn sites / NSFW videos are open
    "escalate_enabled":      ("escalate", "enabled", bool, False),
    "escalate_level":        ("escalate", "level", config.STRICTNESS, False),
    "escalate_hold_minutes": ("escalate", "hold_minutes", ("range", 0, 1440, float), False),
    "escalate_check_files":  ("escalate", "check_files", bool, False),
    "escalate_strict_mode":  ("escalate", "strict_mode", bool, False),
    "escalate_check_seconds": ("escalate", "check_seconds", ("range", 0.5, 60.0, float), False),
    "escalate_check_text":   ("escalate", "check_text", bool, False),
    "escalate_text_seconds": ("escalate", "text_seconds", ("range", 1.0, 600.0, float), False),
    "escalate_text_min_matches": ("escalate", "text_min_matches", ("range", 1, 100, int), False),
    "mute_audio":       ("audio", "mute_censored", bool, False),
    "delay_sound":      ("audio", "delay_with_strict", bool, False),
    "padding":          ("overlay", "padding", int, False),
    "pad_ratio":        ("overlay", "pad_ratio", float, False),
    "merge":            ("overlay", "merge", bool, False),
    "hold_ms":          ("overlay", "hold_ms", int, False),
    "strength":         ("overlay", "strength", int, False),
    "max_fps":          ("capture", "max_fps", int, True),
    "busy_fps":         ("capture", "busy_fps", int, True),
    "follow_fps":       ("capture", "follow_fps", int, False),  # read every frame: instant
    "ignore_wallpaper": ("capture", "ignore_wallpaper", bool, False),  # read every frame
    "censor_captures":  ("capture", "censor_captures", bool, False),
    "busy_after_s":     ("capture", "busy_after_s", ("range", 0.0, 60.0, float), True),
    "capture_method":   ("capture", "method", {"auto": "desktop duplication / graphics capture",
                                               "mss": "plain screenshots (slower)"}, True),
    "monitor":          ("capture", "monitor", "monitor", True),
    "allowlist_apps":   ("allowlist", "apps", "apps", True),
    "allowlist_sites":  ("allowlist", "sites", "apps", True),
    "ocr_enabled":      ("ocr", "enabled", bool, True),
    "ocr_words":        ("ocr", "words", "words", True),
    "ocr_interval_ms":  ("ocr", "interval_ms", int, True),
    "ocr_threads":      ("ocr", "threads", ("range", 1, 64, int), True),
    "use_gpu":          ("nsfw", "use_gpu", bool, True),
    "gpu_device":       ("nsfw", "gpu_device", "gpu", True),
    "keep_gpu_ready":   ("nsfw", "keep_gpu_ready", bool, False),  # read every frame
    "threads":          ("nsfw", "threads", ("range", 1, 64, int), True),
    # GPU guard / gaming mode (see guard.py)
    "gaming_mode":           ("_state", "gaming_mode", {"auto": "follow the GPU load",
                                                        "on": "force gaming mode on",
                                                        "off": "force gaming mode off"}, False),
    "gpu_guard_enabled":     ("gpu_guard", "enabled", bool, False),
    "gpu_guard_network_block": ("gpu_guard", "network_block", bool, False),
    "gpu_guard_on_percent":  ("gpu_guard", "on_percent", "percent", False),
    "gpu_guard_on_seconds":  ("gpu_guard", "on_seconds", int, False),
    "gpu_guard_off_percent": ("gpu_guard", "off_percent", "percent", False),
    "gpu_guard_off_seconds": ("gpu_guard", "off_seconds", int, False),
    "gpu_guard_sites":       ("gpu_guard", "sites", "words", False),
    "gpu_guard_keywords":    ("gpu_guard", "keywords", "words", False),
    "gpu_guard_browsers":    ("gpu_guard", "browsers", "apps", False),
    "gpu_guard_players":     ("gpu_guard", "players", "apps", False),
}
# Order matters: presets first, so explicit values in the same request win over them.
_ORDER = ["strictness", "model", "scan"]  # the model decides which scan presets apply


def _validate(name: str, value):
    """Return the cleaned value, or raise ValueError with a readable message."""
    section, key, kind, _ = SETTINGS[name]
    if isinstance(kind, tuple) and kind[0] == "range":
        _, lo, hi, typ = kind
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise ValueError(f"must be a number from {lo} to {hi}")
        if typ is int and value != int(value):
            raise ValueError("must be a whole number")
        return typ(value)
    if kind == "rows":
        if (not isinstance(value, list) or not value
                or not all(isinstance(x, int) and not isinstance(x, bool) and 0 <= x <= 8 for x in value)):
            raise ValueError("must be a list of tile rows from 0 (whole screen) to 8, e.g. [0, 2]")
        return sorted(set(value))
    if kind == "scores3":
        if (not isinstance(value, list) or len(value) != 3
                or not all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1 for x in value)):
            raise ValueError("must be 3 scores from 0 to 1: [whole screen, tiles, small tiles]")
        return [float(x) for x in value]
    if kind == "gpu":
        if value == "auto" or (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
            return value
        raise ValueError('must be "auto" or a graphics card number (see the startup log)')
    if isinstance(kind, dict):
        v = config._norm(value)
        if v not in kind:
            raise ValueError(f"must be one of {', '.join(kind)}")
        return v
    if kind is bool:
        if not isinstance(value, bool):
            raise ValueError("must be true or false")
        return value
    if kind is int:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError("must be a number >= 0")
        return int(value)
    if kind is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError("must be a number from 0 to 1")
        return float(value)
    if kind == "percent":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 100:
            raise ValueError("must be a percentage from 1 to 100")
        return int(value)
    if kind == "seconds":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.2 <= value <= 600:
            raise ValueError("must be seconds from 0.2 to 600")
        return float(value)
    if kind == "share_or_null":
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError("must be a number from 0 to 1, or null")
        return float(value)
    if kind == "color":
        v = config._norm(value)
        import re
        if v not in config.COLORS and not re.fullmatch(r"#[0-9a-f]{6}", v):
            raise ValueError(f"must be one of {', '.join(config.COLORS)} or #RRGGBB")
        return v
    if kind == "label":
        if not config.label_text_ok(value):
            raise ValueError("must be 1 to 24 plain letters, digits and signs")
        return value
    if kind == "parts":
        if not isinstance(value, list) or not all(isinstance(x, str) and config._norm(x) in config.PARTS for x in value):
            raise ValueError(f"must be a list with any of {', '.join(config.PARTS)}")
        return [config._norm(x) for x in value]
    if kind == "part_styles":
        return config.part_styles(value)
    if kind == "labels":
        from .detector import ALL_LABELS
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ValueError("must be a list of label names")
        bad = [x for x in value if x not in ALL_LABELS]
        if bad:
            raise ValueError(f"unknown labels {bad}; see GET /options")
        return list(value)
    if kind == "monitor":
        if value == "all" or (isinstance(value, int) and not isinstance(value, bool) and value >= 0):
            return value
        raise ValueError('must be "all", 0 (primary) or a monitor number')
    if kind in ("words", "apps"):
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise ValueError("must be a list of strings")
        return list(value)
    raise ValueError("unsupported")


def _describe(kind) -> dict:
    """What a setting accepts, for GET /options."""
    if isinstance(kind, dict):
        return {"type": "choice", "values": list(kind)}
    if isinstance(kind, tuple) and kind[0] == "range":
        return {"type": "integer" if kind[3] is int else "number", "min": kind[1], "max": kind[2]}
    simple = {bool: {"type": "boolean"}, int: {"type": "integer", "min": 0},
              float: {"type": "number", "min": 0, "max": 1}}
    if kind in simple:
        return simple[kind]
    return {"percent": {"type": "integer", "min": 1, "max": 100},
            "seconds": {"type": "number", "min": 0.2, "max": 600},
            "share_or_null": {"type": "number or null", "min": 0, "max": 1},
            "color": {"type": "choice", "values": list(config.COLORS) + ["#RRGGBB"]},
            "labels": {"type": "list of labels"}, "parts": {"type": "list of parts"}, "part_styles": {"type": "parts and their styles"}, "label": {"type": "string of 1 to 24 plain characters"},
            "monitor": {"type": '"all" or a monitor number'},
            "words": {"type": "list of strings"}, "apps": {"type": "list of strings"},
            "rows": {"type": "list of tile rows 0-8"},
            "scores3": {"type": "3 numbers 0-1"},
            "gpu": {"type": '"auto" or a graphics card number'}}.get(kind, {})


class Control:
    """Who is in charge, and the API's overrides. Lives in the UI thread."""

    def __init__(self, cfg: dict, hooks: dict):
        """hooks: callables from the app - set_paused(bool), set_test(bool), get_state() -> dict,
        rebuild(), on_lock_changed(), notify(title, text), monitors() -> list."""
        self.cfg = cfg
        self.hooks = hooks
        self.locked = False
        self.controller = ""
        self.since = 0.0
        self.overrides: dict = {}  # flat name -> value, as applied by the API
        self.user_state: dict = {}  # paused / test_mode before the API took over
        # Pending changes that apply themselves later, by label: {"freetime": {"at": epoch, "settings": {...}}, ...}
        self.schedules: dict = {}

    # --- persistence
    def _save(self) -> None:
        STATE_FILE.parent.mkdir(exist_ok=True)
        if self.locked:
            config.write_file(STATE_FILE, json.dumps({"controller": self.controller, "since": self.since,
                                              "overrides": self.overrides,
                                              "user_state": self.user_state,
                                              "schedules": self.schedules}, indent=1))
        else:
            STATE_FILE.unlink(missing_ok=True)

    def restore(self) -> None:
        """On start-up: if a controller still held control when the app stopped, keep it."""
        if not STATE_FILE.exists():
            return
        try:
            saved = json.loads(STATE_FILE.read_text())
        except Exception as e:
            print(f"[api] could not read {STATE_FILE.name}: {e}")
            return
        self.acquire(saved.get("controller", "api"), quiet=True, since=saved.get("since"))
        self.user_state = saved.get("user_state", self.user_state)
        result = self.apply(saved.get("overrides", {}), quiet=True)
        print(f"[api] control restored for {self.controller!r} "
              f"({len(result['applied'])} setting(s) re-applied)")
        self.schedules = dict(saved.get("schedules") or {})
        if saved.get("schedule"):  # state file from the single-slot version
            self.schedules.setdefault("default", saved["schedule"])
        self.poll_schedule(quiet=True)  # auto-reverts that fell due while stopped fire now

    # --- actions
    def acquire(self, controller: str, quiet: bool = False, since: float | None = None) -> dict:
        controller = (controller or "api")[:60]
        if not self.locked:
            self.user_state = dict(self.hooks["get_state"]())
            self.locked = True
            self.since = since or time.time()
            print(f"[api] control taken by {controller!r}")
            if not quiet:
                tamper.log(f"API: control taken by {controller!r}")
            if not quiet:
                self.hooks["notify"]("screen-censor is now controlled remotely",
                                     f"{controller} has taken control. Settings are locked.")
        self.controller = controller
        self._save()
        self.hooks["on_lock_changed"]()
        return self.status()

    def release(self, keep_settings: bool = False) -> dict:
        if not self.locked:
            return self.status()
        who = self.controller
        self.locked, self.controller, self.since = False, "", 0.0
        overrides, self.overrides = self.overrides, {}
        self.schedules = {}  # giving control back cancels every pending auto-revert
        self._save()
        if not keep_settings:
            self._restore_user_settings(overrides)
        print(f"[api] control released by {who!r}" + (" (settings kept)" if keep_settings else ""))
        tamper.log(f"API: control released by {who!r}" + (" (its settings kept)" if keep_settings else ""))
        self.hooks["notify"]("screen-censor: control returned to you",
                             f"{who} released control. Your settings are back.")
        self.hooks["on_lock_changed"]()
        return self.status()

    def _restore_user_settings(self, overrides: dict) -> None:
        try:
            fresh = config.load(self.cfg["_path"])
        except SystemExit as e:  # config.toml has a mistake in it since: these settings stay till it's mended
            print(f"[api] {e}")
            self.hooks["notify"]("screen-censor: your settings couldn't be read", str(e))
            fresh = {}
        restart = any(SETTINGS[k][3] for k in overrides if k in SETTINGS)
        for section, values in fresh.items():
            if isinstance(values, dict) and isinstance(self.cfg.get(section), dict):
                self.cfg[section].clear()  # in place: the detection threads hold these dicts
                self.cfg[section].update(values)
            else:
                self.cfg[section] = values
        self.hooks["set_paused"](self.user_state.get("paused", False))
        self.hooks["set_test"](self.user_state.get("test_mode", self.cfg["nsfw"]["test_mode"]))
        self.hooks.get("set_gaming_mode", lambda v: None)(self.user_state.get("gaming_mode", "auto"))
        if "start_with_windows" in overrides and "start_with_windows" in self.user_state:
            self.hooks.get("set_startup", lambda v: None)(self.user_state["start_with_windows"])
        if restart:
            self.hooks["rebuild"]()

    def apply(self, payload: dict, quiet: bool = False) -> dict:
        applied, errors, restart = {}, {}, False
        names = sorted(payload, key=lambda k: (_ORDER.index(k) if k in _ORDER else len(_ORDER)))
        for name in names:
            if name not in SETTINGS:
                errors[name] = "unknown setting; see GET /options"
                continue
            try:
                value = _validate(name, payload[name])
            except ValueError as e:
                errors[name] = str(e)
                continue
            section, key, _, needs_restart = SETTINGS[name]
            if name == "strictness":
                config.set_strictness(self.cfg, value)
            elif name == "scan":
                config.set_scan(self.cfg, value)
            elif name == "model":
                config.set_model(self.cfg, value)
            elif name == "wide_scan":
                self.cfg["nsfw"]["wide_scan"] = value
                config.set_model(self.cfg, self.cfg["nsfw"]["model"])
            elif name in ("style", "intensity", "color", "shape", "box_size", "body_model",
                          "spotlight_slip", "spotlight_motion", "face_censor",
                          "edge", "edge_width", "edge_color", "fade_ms", "label_text", "caption",
                          "strict_delay_ms", "strict_small_ms"):
                config.set_look(self.cfg, key, value)
            elif name == "paused":
                self.hooks["set_paused"](value)
            elif name == "test_mode":
                self.hooks["set_test"](value)
            elif name == "gaming_mode":
                self.hooks.get("set_gaming_mode", lambda v: None)(value)
            elif name == "start_with_windows":
                self.hooks.get("set_startup", lambda v: None)(value)
            elif name in ("allowlist_apps", "allowlist_sites"):
                # a program may add exemptions, never take away the user's own (config.toml)
                try:
                    own = list(config.load(self.cfg["_path"])["allowlist"][key])
                except BaseException:
                    own = []
                value = own + [v for v in value if str(v).lower() not in {str(o).lower() for o in own}]
                self.cfg[section][key] = value
            else:
                self.cfg[section][key] = value
            applied[name] = value
            self.overrides[name] = value
            restart |= needs_restart
        if applied:
            self._save()
            if not quiet:
                print(f"[api] {self.controller} set {applied}")
                tamper.log(f"API: {self.controller or 'a program'} set {applied}")
            if restart and not quiet:
                self.hooks["rebuild"]()
            self.hooks["on_lock_changed"]()  # refresh the tray's display of the settings
        return {"ok": not errors, "applied": applied, "errors": errors,
                "restarting_monitors": bool(restart and applied and not quiet),
                "status": self.status()}

    # --- scheduled auto-reverts ----------------------------------------------------------------
    # Pending changes that apply themselves after a delay, even if the controller has gone away or the
    # app restarts: free time that re-locks on its own, a level that lasts a day, a no-porn week, a
    # fail-safe. Each has a label: setting a label again replaces only that one, so they don't
    # overwrite each other. Empty settings cancel that label. Releasing control cancels them all.
    def schedule_set(self, after_seconds, settings: dict, label: str = "default") -> dict:
        try:
            after = max(0.0, float(after_seconds))
        except (TypeError, ValueError):
            return {"ok": False, "errors": {"after_seconds": "must be a number of seconds"},
                    "status": self.status()}

        label = str(label or "default")[:40]
        cleaned, errors = {}, {}
        for name, value in (settings or {}).items():
            if name not in SETTINGS:
                errors[name] = "unknown setting; see GET /options"
                continue
            try:
                cleaned[name] = _validate(name, value)
            except ValueError as e:
                errors[name] = str(e)
        if errors:
            return {"ok": False, "errors": errors, "status": self.status()}

        if cleaned:
            self.schedules[label] = {"at": time.time() + after, "settings": cleaned}
        else:
            self.schedules.pop(label, None)
        self._save()
        self.hooks["on_lock_changed"]()
        return {"ok": True, "label": label, "scheduled": cleaned, "in_seconds": int(after),
                "status": self.status()}

    def poll_schedule(self, quiet: bool = False) -> bool:
        """Called on a timer (and on start-up): apply every pending change that is due, oldest first."""
        now = time.time()
        due = sorted((item.get("at", 0), label) for label, item in self.schedules.items()
                     if now >= item.get("at", 0))
        if not due:
            return False
        merged = {}
        for _, label in due:
            merged.update(self.schedules.pop(label).get("settings", {}))  # later ones win
        if merged:
            self.apply(merged, quiet=quiet)  # apply() saves and refreshes the tray
        else:
            self._save()
            self.hooks["on_lock_changed"]()
        return True

    def _schedules_status(self) -> list:
        now = time.time()
        return [{"label": label, "in_seconds": max(0, int(item["at"] - now)),
                 "settings": dict(item.get("settings", {}))}
                for label, item in sorted(self.schedules.items(), key=lambda kv: kv[1].get("at", 0))]

    # --- reading
    def settings(self) -> dict:
        out = {}
        state = self.hooks["get_state"]()
        for name, (section, key, _, _) in SETTINGS.items():
            out[name] = state.get(key) if section == "_state" else self.cfg.get(section, {}).get(key)
        return out

    def status(self) -> dict:
        return {"locked": self.locked, "controller": self.controller or None,
                "since": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.since)) if self.locked else None,
                "settings": self.settings(), "overrides": dict(self.overrides),
                "schedules": self._schedules_status(),
                "schedule": (self._schedules_status() or [None])[0],  # the next one (older clients)
                "presence": self.hooks.get("presence", lambda: None)(),
                "gpu_guard": self.hooks.get("guard", lambda: None)(),
                "escalation": self.hooks.get("escalation", lambda: None)(),
                "tease": tease.of(self.cfg).status(),
                "monitors": self.hooks["monitors"]()}

    @staticmethod
    def options() -> dict:
        from .detector import ALL_LABELS
        return {"strictness": {k: config.STRICTNESS_INFO[k] for k in config.STRICTNESS},
                "scan": list(config.SCAN), "model": {k: v[3] for k, v in config.MODELS.items()},
                "style": config.STYLES, "intensity": list(config.INTENSITY),
                "color": list(config.COLORS) + ["#RRGGBB"], "labels": ALL_LABELS,
                "parts": {k: v[0] for k, v in config.PARTS.items()},
                "settings": {n: dict(_describe(s[2]), restarts_monitors=s[3])
                             for n, s in SETTINGS.items()}}


class Bridge(QObject):
    """Carries requests from the HTTP thread to the UI thread and waits for the answer."""
    request = Signal(object)

    def __init__(self, control: Control):
        super().__init__()
        self.control = control
        self.request.connect(self._handle)

    @Slot(object)
    def _handle(self, job: dict) -> None:
        c = self.control
        try:
            path, body = job["path"], job["body"]
            if path == "/status":
                job["result"] = (200, c.status())
            elif path == "/options":
                job["result"] = (200, c.options())
            elif path == "/control/acquire":
                job["result"] = (200, c.acquire(body.get("controller", "")))
            elif path == "/control/release":
                job["result"] = (200, c.release(bool(body.get("keep_settings", False))))
            elif path == "/settings":
                if not c.locked:
                    c.acquire(body.pop("controller", "") or job.get("controller", ""))
                else:
                    body.pop("controller", None)
                result = c.apply(body)
                job["result"] = (200 if result["ok"] else 400, result)
            elif path == "/schedule":
                if not c.locked:
                    c.acquire(body.pop("controller", "") or job.get("controller", ""))
                else:
                    body.pop("controller", None)
                result = c.schedule_set(body.get("after_seconds", 0), body.get("settings", {}),
                                        body.get("label", "default"))
                job["result"] = (200 if result["ok"] else 400, result)
            elif path == "/restart":  # a clean restart (Quit + start), e.g. after an update
                c.hooks["restart"](f"through the API ({job.get('controller') or 'a program'})")
                job["result"] = (200, {"ok": True, "restarting": True})
            else:
                job["result"] = (404, {"error": f"no such endpoint {path}"})
        except Exception as e:
            job["result"] = (500, {"error": f"{type(e).__name__}: {e}"})
        finally:
            job["done"].set()

    def call(self, path: str, body: dict, controller: str) -> tuple[int, dict]:
        job = {"path": path, "body": body, "controller": controller, "done": threading.Event()}
        self.request.emit(job)
        if not job["done"].wait(10):
            return 503, {"error": "screen-censor is busy; try again"}
        return job["result"]


def ensure_token(cfg: dict) -> str:
    """The API token from config.toml; generated and saved there on first use."""
    token = str(cfg["api"].get("token") or "")
    if len(token) < 16:
        token = secrets.token_urlsafe(24)
        cfg["api"]["token"] = token
        config.save_setting(cfg["_path"], "api", "token", token)
        print("[api] generated a new API token (saved in config.toml [api] token)")
    return token


def start_server(bridge: Bridge, host: str, port: int, token: str) -> ThreadingHTTPServer | None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):  # keep the log quiet
            pass

        def _reply(self, code: int, data: dict) -> None:
            raw = json.dumps(data, indent=1).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authorised(self) -> bool:
            given = self.headers.get("X-API-Token") or ""
            auth = self.headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
            if secrets.compare_digest(given.encode("utf-8", "replace"), token.encode("utf-8", "replace")):
                return True
            self._reply(401, {"error": "missing or wrong API token"})
            return False

        def do_GET(self):
            if not self._authorised():
                return
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path == "/report":  # the accountability report (report.py), as a web page
                from . import report
                raw = report.build().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._reply(*bridge.call(path, {}, ""))

        def do_POST(self):
            if not self._authorised():
                return
            length = self.headers.get("Content-Length") or "0"
            if not (length.isascii() and length.isdigit()):
                return self._reply(400, {"error": "bad Content-Length"})
            length = int(length)
            if length > MAX_BODY:
                return self._reply(413, {"error": "request too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
            except ValueError as e:
                return self._reply(400, {"error": f"bad JSON: {e}"})
            controller = self.headers.get("X-Controller", "")
            self._reply(*bridge.call(self.path.split("?")[0].rstrip("/"), body, controller))

    try:
        server = ThreadingHTTPServer((host, port), Handler)
    except OSError as e:
        print(f"[api] could not listen on {host}:{port} ({e}); the API is off")
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="api", daemon=True).start()
    where = "this PC only" if host in ("127.0.0.1", "localhost") else "OTHER COMPUTERS TOO"
    print(f"[api] listening on http://{host}:{port} ({where})")
    return server
