"""Config file guard: config.toml can't be edited to loosen censoring.

The app remembers the settings it last accepted (logs\\config_accepted.json): what it started
with, plus every change made in the tray menu (the place to change settings). Every 2 s while it
runs, and once at startup (edits made while it wasn't running), config.toml is compared with
them. A change that loosens censoring is put back in the file and logged (logs\\tamper.log), with
a tray notice; a change that makes it stricter, or doesn't matter, is kept (and applies at the
next Restart, as before).

Loosening means, per setting (RULES): a lower strictness / scan / escalation level, a smaller box
size, a lighter intensity, a tease style instead of a hiding one (for one part too), chips where you click, hiding faces turned off,
parts switched off (never_censor /
always_censor), protective switches turned off (detection, clothed butts, OCR, escalation, the watchdog, muting)
or show_belly / gaming mode / the teasing director turned on, treats that show more, teasing that follows the scene or leaves parts bare, higher score thresholds, shorter holds, fewer checks per
second, a weaker detector or one of your own, apps / sites added to an allowlist or ignore list, words /
labels / sites removed from a list, not every monitor, or the API's host changed. Anything else isn't
guarded. A setting that isn't in the file counts as what it comes to (its default, or what the
strictness / scan level says).
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

from . import config, tamper
from .shield import RECORDER_APPS

SNAPSHOT = config.ROOT / "logs" / "config_accepted.json"
_TEASE = config.TEASE

RULES: dict[tuple[str, str], object] = {
    ("nsfw", "enabled"): "true_safer",
    ("nsfw", "strictness"): list(config.STRICTNESS),
    ("nsfw", "scan"): ["fast", "balanced", "thorough"],
    ("nsfw", "clothed_butts"): "true_safer",
    ("nsfw", "show_belly"): "false_safer",
    ("nsfw", "min_score"): "lower_safer",
    ("nsfw", "tile_min_score"): "lower_safer",
    ("nsfw", "fine_min_score"): "lower_safer",
    ("nsfw", "labels"): "fewer_looser",
    ("nsfw", "never_censor"): "more_looser",
    ("nsfw", "always_censor"): "fewer_looser",
    ("nsfw", "zoom_check"): "true_safer",
    ("nsfw", "confirm_weak"): "false_safer",
    ("nsfw", "wide_scan"): "true_safer",
    ("nsfw", "part_scores"): "scores_looser",
    ("nsfw", "clothed_butt_scores"): "each_lower_safer",
    ("nsfw", "model"): ["nudenet", "nudenet-640", "hotscreen-nano", "hotscreen"],
    ("nsfw", "tile_rows"): "fewer_looser",
    ("nsfw", "fine_rows"): "higher_safer",
    ("nsfw", "fine_interval_ms"): "lower_safer",
    ("nsfw", "cross_check_px"): "zero_or_higher_safer",
    ("overlay", "box_size"): ["barely", "tight", "snug", "smaller", "normal"],
    ("overlay", "intensity"): ["lightest", "light", "medium", "heavy", "max"],
    ("overlay", "style"): "tease_looser",
    ("overlay", "part_styles"): "parts_tease_looser",
    ("overlay", "damage"): "false_safer",  # what shows through the chips
    ("overlay", "face_censor"): "off_looser",
    ("overlay", "strict"): "true_safer",
    ("overlay", "strict_delay_ms"): "higher_safer",
    ("overlay", "strict_small_ms"): "higher_safer",
    ("overlay", "gpu_drawing"): "true_safer",  # strict mode needs it
    ("overlay", "hold_ms"): "higher_safer",
    ("overlay", "padding"): "higher_safer",
    ("overlay", "pad_ratio"): "higher_safer",
    ("overlay", "merge"): "true_safer",
    ("overlay", "shape"): ["exact", "body", "box", "rounded"],
    ("overlay", "strength"): "higher_safer",
    ("overlay", "pulse_level"): "lower_safer",
    ("overlay", "pulse_peak"): "lower_safer",
    ("overlay", "pulse_floor"): "lower_safer",
    ("overlay", "spotlight_slip"): "lower_safer",
    ("capture", "monitor"): "all_safest",
    ("capture", "max_fps"): "higher_safer",
    ("capture", "busy_fps"): "higher_safer",
    ("capture", "follow_fps"): "higher_safer",
    ("capture", "busy_after_s"): "higher_safer",
    ("capture", "censor_captures"): "true_safer",
    ("capture", "recorder_apps"): "fewer_looser",
    ("ocr", "enabled"): "true_safer",
    ("ocr", "interval_ms"): "lower_safer",
    ("ocr", "words"): "fewer_looser",
    ("allowlist", "apps"): "more_looser",
    ("allowlist", "sites"): "more_looser",
    ("tease", "enabled"): "false_safer",  # its treats may show some (as far as show goes)
    ("tease", "show"): ["most", "lots", "more", "little", "nothing"],
    ("tease", "follow_scene"): "false_safer",  # lighter than your own in a calm scene
    ("tease", "uncover"): ["often", "sometimes", "never"],
    ("escalate", "enabled"): "true_safer",
    ("escalate", "check_text"): "true_safer",
    ("escalate", "check_files"): "true_safer",
    ("escalate", "strict_mode"): "true_safer",
    ("escalate", "level"): list(config.STRICTNESS),
    ("escalate", "hold_minutes"): "higher_safer",
    ("escalate", "check_seconds"): "lower_safer",
    ("escalate", "text_seconds"): "lower_safer",
    ("escalate", "text_min_matches"): "lower_safer",
    ("escalate", "text_ignore_apps"): "more_looser",
    ("watchdog", "enabled"): "true_safer",
    ("audio", "mute_censored"): "true_safer",
    ("gpu_guard", "enabled"): "false_safer",
    ("gpu_guard", "network_block"): "true_safer",
    ("gpu_guard", "on_percent"): "higher_safer",
    ("gpu_guard", "on_seconds"): "higher_safer",
    ("gpu_guard", "off_percent"): "higher_safer",
    ("gpu_guard", "off_seconds"): "lower_safer",
    ("gpu_guard", "sites"): "fewer_looser",
    ("gpu_guard", "keywords"): "fewer_looser",
    ("gpu_guard", "browsers"): "fewer_looser",
    ("gpu_guard", "players"): "fewer_looser",
    ("api", "host"): "any_change",
}


def _norm(v):
    return config._norm(v) if isinstance(v, str) else v


def looser(rule, old, new) -> bool:
    """Whether going from old to new loosens censoring, by the setting's rule."""
    if old == new:
        return False
    if isinstance(rule, list):
        o, n = _norm(old), _norm(new)
        return o in rule and (n not in rule or rule.index(n) < rule.index(o))
    if rule == "true_safer":
        return bool(old) and not bool(new)
    if rule == "false_safer":
        return not bool(old) and bool(new)
    if rule in ("lower_safer", "higher_safer"):
        if not isinstance(new, (int, float)) or isinstance(new, bool):
            return True  # not a number: not accepted
        if old is None or isinstance(old, bool) or not isinstance(old, (int, float)):
            return rule == "lower_safer"  # adding an override of a preset: could only loosen it
        return new > old if rule == "lower_safer" else new < old
    if rule == "zero_or_higher_safer":
        return new != 0 and (not isinstance(new, (int, float)) or isinstance(new, bool) or not old or new < old)
    if rule == "each_lower_safer":
        return (not isinstance(new, list) or not isinstance(old, list) or len(new) < len(old)
                or any(not isinstance(n, (int, float)) or n > o for n, o in zip(new, old)))
    if rule == "tease_looser":
        return _norm(new) in _TEASE and _norm(old) not in _TEASE
    if rule == "parts_tease_looser":  # a part gets a see-through style, or loses the hiding one it had
        o, n = (({_norm(p): _norm(s) for p, s in v.items()} if isinstance(v, dict) else {}) for v in (old, new))
        return (not isinstance(new, dict) or any(s in _TEASE and o.get(p) not in _TEASE for p, s in n.items())
                or any(s not in _TEASE and p not in n for p, s in o.items()))
    if rule == "off_looser":
        return _norm(new) == "off" and _norm(old) != "off"
    if rule == "all_safest":
        return old == "all" or str(new) != "all"
    if rule in ("more_looser", "fewer_looser"):
        o = {str(x).lower() for x in (old or [])}
        n = {str(x).lower() for x in (new or [])} if isinstance(new, list) else set()
        return bool(n - o) if rule == "more_looser" else bool(o - n) or not isinstance(new, list)
    if rule == "scores_looser":
        # per-part scores {label: [scores]}: a higher score, or a new override (it can only replace
        # the level's), or dropping a part's override, can loosen it
        o = old if isinstance(old, dict) else {}
        if not isinstance(new, dict):
            return True
        for label, vals in new.items():
            was = o.get(label)
            if not isinstance(vals, list) or not all(isinstance(v, (int, float)) for v in vals):
                return True
            if was is None or any(v > w for v, w in zip(vals, was)) or len(vals) < len(was):
                return True
        return any(label not in new for label in o)
    if rule == "any_change":
        return True
    return False


def _values(raw: dict) -> dict:
    """The guarded settings' values in a parsed config.toml (the default where it's not set)."""
    out = {}
    for (s, k) in RULES:
        sec = raw.get(s) if isinstance(raw.get(s), dict) else {}
        out[f"{s}.{k}"] = sec[k] if k in sec else config.DEFAULTS.get(s, {}).get(k)
    return out


def _in_effect(values: dict, section: str, key: str):
    """What a guarded setting comes to: its value, or if it has none, what the levels chosen say."""
    v = values.get(f"{section}.{key}")
    if (section, key) == ("capture", "recorder_apps"):
        return v or RECORDER_APPS
    if v is not None:
        return v
    if key in ("pulse_level", "pulse_peak"):
        return config.TEASE_VISIBLE.get(_norm(values.get("overlay.intensity")))
    model = config.MODELS.get(str(values.get("nsfw.model")).strip().lower())
    scans = config.SCAN_640 if model and model[2] == "yolo640" else config.SCAN
    for level, presets in (("nsfw.strictness", config.STRICTNESS), ("nsfw.scan", scans)):
        preset = presets.get(_norm(values.get(level)), {})
        if (section, key) in preset:
            return preset[section, key]
    return None


class FileGuard:
    def __init__(self, path: Path, notify=None):
        self.path = Path(path)
        self.notify = notify or (lambda msg: None)
        self.accepted: dict = {}
        self._stamp = None

    def _read(self) -> dict | None:
        try:
            return tomllib.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return None  # missing / half-written / a typo: config.load reports it, nothing to guard

    def _stamp_now(self):
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def _save(self) -> None:
        try:
            SNAPSHOT.parent.mkdir(exist_ok=True)
            config.write_file(SNAPSHOT, json.dumps(self.accepted, indent=1))
        except OSError:
            pass

    def startup(self) -> list[str]:
        """Before the settings are loaded: put back loosening edits made while it wasn't running."""
        try:
            self.accepted = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.accepted = {}
        if not self.accepted:  # first run with the guard: what's there now is the starting point
            raw = self._read()
            if raw is not None:
                self.accepted = _values(raw)
                self._save()
            self._stamp = self._stamp_now()
            return []
        return self.check("while screen-censor wasn't running")

    def own_write(self, section: str = "", key: str = "") -> None:
        """The app saved this setting (tray menu): what's in the file for it now is accepted. (Only for
        this one: anything else in the file may have been edited by hand just before. No setting named:
        everything is.)"""
        raw = self._read()
        if raw is not None:
            now = _values(raw)
            self.accepted.update(now if not section else {k: v for k, v in now.items() if k == f"{section}.{key}"})
            self._save()
        self.check("while screen-censor was running")

    def poll(self) -> list[str]:
        if self._stamp_now() == self._stamp:
            return []
        return self.check("while screen-censor was running")

    def check(self, when: str) -> list[str]:
        """Compare config.toml with the accepted settings; put back what loosens. Returns the
        names put back."""
        raw = self._read()
        if raw is None:
            self._stamp = self._stamp_now()
            return []
        now, before = _values(raw), dict(self.accepted)
        new_ones = any(f"{s}.{k}" not in before for s, k in RULES)  # guarded since an update: written down at once
        put_back, kept = [], []
        for (s, k), rule in RULES.items():
            name = f"{s}.{k}"
            if name not in self.accepted:
                self.accepted[name] = now[name]
                continue
            old, new = self.accepted[name], now[name]
            if old == new:
                continue
            if looser(rule, _in_effect(before, s, k), _in_effect(now, s, k)):
                put_back.append((s, k, old, new))
            else:
                kept.append((s, k, old, new))
        for s, k, old, new in put_back:
            try:
                config.save_setting(self.path, s, k, old, source="guard")
                tamper.log(f"config.toml edited {when}: [{s}] {k} = {new!r} would loosen censoring "
                           f"(was {old!r}): put back")
            except Exception as e:
                tamper.log(f"config.toml edited {when}: [{s}] {k} = {new!r} would loosen censoring, "
                           f"but couldn't be put back: {e}")
        for s, k, old, new in kept:
            self.accepted[f"{s}.{k}"] = new
            tamper.log(f"config.toml edited {when}: [{s}] {k} {old!r} -> {new!r} (not looser: kept)")
        if put_back:
            self.notify("config.toml: put back " + ", ".join(k for _, k, _, _ in put_back)
                        + " - editing the file can't loosen censoring. Use the tray menu.")
        if put_back or kept or new_ones:
            self._save()
        self._stamp = self._stamp_now()
        return [f"{s}.{k}" for s, k, _, _ in put_back]
