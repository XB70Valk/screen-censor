"""Config file guard: config.toml can't be edited to loosen censoring.

The app remembers the settings it last accepted (logs\\config_accepted.json): what it started
with, plus every change made in the tray menu (the place to change settings). Every 2 s while it
runs, and once at startup (edits made while it wasn't running), config.toml is compared with
them. A change that loosens censoring is put back in the file and logged (logs\\tamper.log), with
a tray notice; a change that makes it stricter, or doesn't matter, is kept (and applies at the
next Restart, as before).

Loosening means, per setting (RULES): a lower strictness / scan / escalation level, a smaller box
size, a lighter intensity, a tease style instead of a hiding one, hiding faces turned off,
protective switches turned off (detection, clothed butts, OCR, escalation, the watchdog, muting)
or show_belly / gaming mode turned on, higher score thresholds, shorter holds, fewer checks per
second, apps / sites added to an allowlist or ignore list, words / labels / sites removed from a
list, not every monitor, or the API's host changed. Anything else isn't guarded.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

from . import config, tamper

SNAPSHOT = config.ROOT / "logs" / "config_accepted.json"
_TEASE = {"veil", "blinds", "mesh", "pulse", "spotlight"}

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
    ("overlay", "box_size"): ["barely", "tight", "snug", "smaller", "normal"],
    ("overlay", "intensity"): ["lightest", "light", "medium", "heavy", "max"],
    ("overlay", "style"): "tease_looser",
    ("overlay", "face_censor"): "off_looser",
    ("overlay", "hold_ms"): "higher_safer",
    ("overlay", "padding"): "higher_safer",
    ("overlay", "pad_ratio"): "higher_safer",
    ("capture", "monitor"): "all_safest",
    ("capture", "max_fps"): "higher_safer",
    ("capture", "busy_fps"): "higher_safer",
    ("capture", "follow_fps"): "higher_safer",
    ("capture", "censor_captures"): "true_safer",
    ("ocr", "enabled"): "true_safer",
    ("ocr", "words"): "fewer_looser",
    ("allowlist", "apps"): "more_looser",
    ("allowlist", "sites"): "more_looser",
    ("escalate", "enabled"): "true_safer",
    ("escalate", "check_text"): "true_safer",
    ("escalate", "check_files"): "true_safer",
    ("escalate", "level"): list(config.STRICTNESS),
    ("escalate", "hold_minutes"): "higher_safer",
    ("escalate", "check_seconds"): "lower_safer",
    ("escalate", "text_seconds"): "lower_safer",
    ("escalate", "text_min_matches"): "lower_safer",
    ("escalate", "text_ignore_apps"): "more_looser",
    ("watchdog", "enabled"): "true_safer",
    ("audio", "mute_censored"): "true_safer",
    ("gpu_guard", "enabled"): "false_safer",
    ("gpu_guard", "on_percent"): "higher_safer",
    ("gpu_guard", "sites"): "fewer_looser",
    ("gpu_guard", "keywords"): "fewer_looser",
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
    if rule == "tease_looser":
        return _norm(new) in _TEASE and _norm(old) not in _TEASE
    if rule == "off_looser":
        return _norm(new) == "off" and _norm(old) != "off"
    if rule == "all_safest":
        return old == "all" or str(new) != "all"
    if rule in ("more_looser", "fewer_looser"):
        o = {str(x).lower() for x in (old or [])}
        n = {str(x).lower() for x in (new or [])} if isinstance(new, list) else set()
        return bool(n - o) if rule == "more_looser" else bool(o - n) or not isinstance(new, list)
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
            SNAPSHOT.write_text(json.dumps(self.accepted, indent=1), encoding="utf-8")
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

    def own_write(self) -> None:
        """The app saved a setting (tray menu): what's in the file now is accepted."""
        raw = self._read()
        if raw is not None:
            self.accepted = _values(raw)
            self._save()
        self._stamp = self._stamp_now()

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
        now = _values(raw)
        put_back, kept = [], []
        for (s, k), rule in RULES.items():
            name = f"{s}.{k}"
            if name not in self.accepted:
                self.accepted[name] = now[name]
                continue
            old, new = self.accepted[name], now[name]
            if old == new:
                continue
            if looser(rule, old, new):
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
        if put_back or kept:
            self._save()
        self._stamp = self._stamp_now()
        return [f"{s}.{k}" for s, k, _, _ in put_back]
