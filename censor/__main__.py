"""Start screen-censor.

    .venv\\Scripts\\pythonw -m censor   in the background, no window (what the shortcuts do)
    .venv\\Scripts\\python -m censor    with a console showing what it's doing

Control it from the tray icon: click the red dot for the control panel (panel.py), right-click it for the menu. In the background, output goes to logs\\censor.log.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import api, audio, background, config, fileguard, netblock, panel, presence, report, shield, sound_delay, tamper, tease, watchdog
from .capture import list_monitors, pick_monitors
from .escalate import Escalation
from .guard import Guard
from .overlay import Overlay, screen_for_monitor
from .worker import DetectWorker


def make_tray_icon() -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#d33"))
    p.setPen(QColor("#fff"))
    p.drawEllipse(6, 6, 52, 52)
    p.end()
    return QIcon(pix)


def print_monitors() -> None:
    print("Monitors (use the number in config.toml [capture] monitor):")
    for i, m in enumerate(list_monitors()[1:], start=1):
        tag = "  <- primary" if m.get("is_primary") else ""
        print(f"  {i}: {m['width']}x{m['height']} at ({m['left']},{m['top']}) {m.get('name', '')}{tag}")


def main() -> int:
    ap = argparse.ArgumentParser(prog="censor")
    ap.add_argument("--seconds", type=float, default=0, help="quit automatically after N seconds")
    ap.add_argument("--restart", action="store_true",
                    help="ask the running copy to restart cleanly (through the API), then exit")
    ap.add_argument("--config", default=str(config.CONFIG_PATH), help="settings file to use")
    ap.add_argument("--test-mode", action="store_true", help="start with Test mode on")
    ap.add_argument("--why", action="store_true",
                    help="print the label, score and scan behind each censor box")
    ap.add_argument("--visible-to-capture", action="store_true",
                    help="debug only: let screenshots see the overlay (causes flicker)")
    ap.add_argument("--simulate-display-change", type=float, default=0, metavar="SECONDS",
                    help="debug only: act as if the monitor layout changed after N seconds")
    ap.add_argument("--log", action="store_true", help="write output to logs\\censor.log")
    ap.add_argument("--simulate-gpu", type=int, default=None, metavar="PERCENT",
                    help="debug only: pretend the GPU is this busy (tests gaming mode)")
    args = ap.parse_args()
    if args.restart:  # tell the running copy to restart cleanly, through its API
        import json as _json
        import urllib.request
        c = config.load(Path(args.config))["api"]
        req = urllib.request.Request(f"http://127.0.0.1:{c['port']}/restart", data=b"{}", method="POST",
                                     headers={"Authorization": f"Bearer {c['token']}",
                                              "Content-Type": "application/json", "X-Controller": "command line"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                print(_json.loads(r.read()))
            return 0
        except Exception as e:
            print(f"Couldn't reach the running screen-censor's API: {e}")
            return 1

    if sys.stdout is None or args.log:  # pythonw (no console): keep a log file instead
        background.log_to_file()

    app = QApplication(sys.argv)  # create first: it sets per-monitor DPI awareness
    app.setQuitOnLastWindowClosed(False)

    if not background.claim_single_instance():
        print("screen-censor is already running; this copy exits")
        if background.ask_for_panel():
            return 0
        tray = QSystemTrayIcon(make_tray_icon(), app)
        tray.show()
        tray.showMessage("screen-censor is already running",
                         "Click the red dot in the tray (under the ^ arrow).",
                         QSystemTrayIcon.MessageIcon.Information, 4000)
        QTimer.singleShot(4500, app.quit)
        app.exec()
        return 0

    # Heartbeat + downtime record, as early as possible: it also replaces the previous run's
    # "exited cleanly" mark, which the watchdog reads to tell Quit apart from being ended.
    pres = presence.Presence(background.startup_enabled)

    if not background.ICON.exists():  # icon for the shortcuts
        background.ICON.parent.mkdir(exist_ok=True)
        make_tray_icon().pixmap(64, 64).save(str(background.ICON), "ICO")

    # Tamper log: this start, and how the last run ended (presence: killed / quit / PC off)
    tamper.log("screen-censor started")
    for gap in pres.downtime[-1:]:
        if abs(gap.get("to", 0) - pres.started_at) < 5:
            what = {"censor_off": "was ended without Quit (Task Manager, or a crash)",
                    "quit": "was quit", "pc_off": "was off with the PC (shut down / signed out)"}
            tamper.log(f"before that it {what.get(gap.get('kind'), 'was off')} at {tamper.when(gap['from'])}: "
                       f"not running for {tamper.span(gap['seconds'])}")
    # Config file guard: put back loosening edits to config.toml made while it wasn't running
    file_guard = fileguard.FileGuard(Path(args.config))
    guard_put_back = file_guard.startup()

    def on_saved(section, key, old, value, source) -> None:
        if source != "app":
            return
        file_guard.own_write(section, key)
        shown = "(hidden)" if (section, key) == ("api", "token") else f"{old} -> {config._toml_value(value)}"
        tamper.log(f"setting changed in the app: [{section}] {key} {shown}")

    config.SAVE_HOOKS.append(on_saved)

    try:
        cfg = config.load(Path(args.config))
    except SystemExit as e:  # a typo in config.toml: say so where the user will see it
        print(f"Settings problem: {e}")
        tray = QSystemTrayIcon(make_tray_icon(), app)
        tray.show()
        tray.showMessage("screen-censor could not start", f"Settings problem: {e}",
                         QSystemTrayIcon.MessageIcon.Critical, 8000)
        QTimer.singleShot(8500, app.quit)
        app.exec()
        return 1
    if args.test_mode:
        cfg["nsfw"]["test_mode"] = True

    state = {"overlays": [], "workers": [], "paused": False,
             "test_mode": bool(cfg["nsfw"]["test_mode"]),
             "guard_active": False, "blocks": [], "monitor_map": []}

    def build() -> None:
        """One overlay + one detection thread per watched monitor."""
        print_monitors()
        try:
            monitors = pick_monitors(cfg["capture"]["monitor"])
        except SystemExit as e:  # e.g. config names a monitor that's switched off right now
            print(f"{e}; watching all monitors instead")
            monitors = pick_monitors("all")
        for index, mon in monitors:
            overlay = Overlay(screen_for_monitor(mon))
            overlay.label = f"monitor {index}"
            overlay.show()
            if args.visible_to_capture:
                print("DEBUG: overlay left visible to capture")
            elif not overlay.set_capture_excluded(True):
                print("WARNING: overlay is visible to capture; censor boxes may flicker.")
            worker = DetectWorker(cfg, mon, index)
            worker.card_window = overlay.add_card_window(mon, not args.visible_to_capture)
            worker.on_card = worker.card_window is not None  # ([overlay] gpu_drawing can still say no)
            worker.why = args.why
            worker.paused = state["paused"] or state["guard_active"]
            worker.test_mode = state["test_mode"]
            worker.patches_ready.connect(overlay.set_patches)
            state["overlays"].append(overlay)
            state["workers"].append(worker)
            state["monitor_map"].append((overlay, mon))
        for w in state["workers"]:
            w.start()
        show_blocks(state["blocks"])  # gaming mode may already be blocking windows
        if "shield" in state:  # screenshots / recordings: the new overlays too
            state["shield"].hwnds = [h for o in state["overlays"] for h in o.hwnds()]
            if state["shield"].visible:
                set_capture_visible(True)

    def set_capture_visible(on: bool) -> None:
        """A screenshot or recording is being taken (shield.py): the censor shows in it."""
        for o in state["overlays"]:
            if not args.visible_to_capture:
                o.set_capture_excluded(not on)
        for w in state["workers"]:
            w.capture_visible = on

    def teardown() -> None:
        for w in state["workers"]:
            w.stop()
        for w in state["workers"]:
            w.wait(5000)
        for o in state["overlays"]:
            o.retire()
        state["workers"], state["overlays"], state["monitor_map"] = [], [], []

    def show_blocks(rects: list) -> None:
        """GPU guard: hand each overlay the 'Blocked' panels on its monitor (screen -> monitor
        coordinates, clipped to the monitor)."""
        state["blocks"] = list(rects)
        for overlay, m in state["monitor_map"]:
            mine = []
            for x, y, w, h in rects:
                x0, y0 = max(x, m["left"]), max(y, m["top"])
                x1 = min(x + w, m["left"] + m["width"])
                y1 = min(y + h, m["top"] + m["height"])
                if x1 > x0 and y1 > y0:
                    mine.append((x0 - m["left"], y0 - m["top"], x1 - x0, y1 - y0))
            overlay.set_blocks(mine)

    # Monitors switching off, waking up, being plugged in or changing resolution change the
    # layout; the old capture areas and overlays would then be wrong. Rebuild everything once
    # the layout has settled for 2 s.
    rebuild = QTimer()
    rebuild.setSingleShot(True)
    rebuild.setInterval(2000)

    def on_rebuild() -> None:
        reason = state.pop("rebuild_reason", "display layout changed")
        print(f"Restarting the monitors ({reason})")
        teardown()
        build()
        if reason == "display layout changed":
            tray.showMessage("screen-censor", f"Display layout changed. Watching "
                             f"{len(state['workers'])} monitor(s).",
                             QSystemTrayIcon.MessageIcon.Information, 3000)

    def restart_monitors(reason: str) -> None:
        state["rebuild_reason"] = reason
        rebuild.start()

    rebuild.timeout.connect(on_rebuild)

    def watch_screen(screen) -> None:
        screen.geometryChanged.connect(lambda *_: rebuild.start())

    for s in QGuiApplication.screens():
        watch_screen(s)
    app.screenAdded.connect(lambda s: (watch_screen(s), rebuild.start()))
    app.screenRemoved.connect(lambda *_: rebuild.start())
    app.primaryScreenChanged.connect(lambda *_: rebuild.start())

    tray = QSystemTrayIcon(make_tray_icon(), app)
    tray.setToolTip("screen-censor")
    menu = QMenu()
    pause = QAction("Pause", menu, checkable=True)

    def apply_pause() -> None:
        """Detection runs unless the user/API paused it or gaming mode is on."""
        for w in state["workers"]:
            w.paused = state["paused"] or state["guard_active"]

    def set_paused(on: bool) -> None:
        if state["paused"] != on:
            tamper.log("detection paused" if on else "detection resumed")
        state["paused"] = on
        apply_pause()
        if pause.isChecked() != on:  # changed by the API: keep the tick in step
            pause.blockSignals(True)
            pause.setChecked(on)
            pause.blockSignals(False)

    def set_test(on: bool) -> None:
        if state["test_mode"] != on:
            tamper.log(f"test mode {'on' if on else 'off'}")
        state["test_mode"] = on
        for w in state["workers"]:
            w.test_mode = on
        if test.isChecked() != on:
            test.blockSignals(True)
            test.setChecked(on)
            test.blockSignals(False)

    pause.toggled.connect(set_paused)
    test = QAction("Test mode (harmless labels)", menu, checkable=True, checked=state["test_mode"])
    test.toggled.connect(set_test)
    butts = QAction("Censor clothed butts (jeans, leggings, shorts...)", menu, checkable=True,
                    checked=bool(cfg["nsfw"]["clothed_butts"]))

    def set_butts(on: bool) -> None:
        cfg["nsfw"]["clothed_butts"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "nsfw", "clothed_butts", on)
        if on and "covered_butts" in cfg["nsfw"]["never_censor"]:  # switched off under What to censor
            for key in config.set_part(cfg, "covered_butts", True):
                config.save_setting(Path(args.config), "nsfw", key, cfg["nsfw"][key])
        sync_choices()
        print(f"Clothed butts: {'censored' if on else 'not censored'}")

    butts.toggled.connect(set_butts)
    belly = QAction("Never censor the belly", menu, checkable=True, checked=bool(cfg["nsfw"]["show_belly"]))

    def set_belly(on: bool) -> None:
        cfg["nsfw"]["show_belly"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "nsfw", "show_belly", on)
        sync_choices()
        print(f"Belly: {'never censored' if on else 'censored when the strictness level says so'}")

    belly.toggled.connect(set_belly)

    gpu_ready = QAction("Keep the graphics card ready (reacts faster, uses more power)", menu, checkable=True,
                        checked=bool(cfg["nsfw"]["keep_gpu_ready"]))

    def set_gpu_ready(on: bool) -> None:
        cfg["nsfw"]["keep_gpu_ready"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "nsfw", "keep_gpu_ready", on)

    gpu_ready.toggled.connect(set_gpu_ready)
    gpu_drawing = QAction("Draw the censor on the graphics card (faster)", menu, checkable=True,
                          checked=bool(cfg["overlay"]["gpu_drawing"]))

    def set_gpu_drawing(on: bool) -> None:
        cfg["overlay"]["gpu_drawing"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "overlay", "gpu_drawing", on)

    gpu_drawing.toggled.connect(set_gpu_drawing)
    strict_toggle = QAction("Strict mode (show only checked pictures)", menu, checkable=True,
                            checked=bool(cfg["overlay"]["strict"]))

    def set_strict(on: bool) -> None:
        cfg["overlay"]["strict"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "overlay", "strict", on)

    strict_toggle.toggled.connect(set_strict)
    sound_toggle = QAction("Delay sound with strict mode", menu, checkable=True,
                           checked=bool(cfg["audio"]["delay_with_strict"]))

    def set_sound(on: bool) -> None:
        cfg["audio"]["delay_with_strict"] = on  # read by sound_tick
        config.save_setting(Path(args.config), "audio", "delay_with_strict", on)

    sound_toggle.toggled.connect(set_sound)
    escalate_toggle = QAction("Max strictness while porn sites / videos are open", menu, checkable=True,
                              checked=bool(cfg["escalate"]["enabled"]))

    def set_escalate(on: bool) -> None:
        cfg["escalate"]["enabled"] = on  # read by the escalation watcher on every check
        config.save_setting(Path(args.config), "escalate", "enabled", on)
        print(f"Escalation on porn sites / videos: {'on' if on else 'off'}")

    escalate_toggle.toggled.connect(set_escalate)
    auto_strict = QAction("Strict mode while porn sites / videos are open", menu, checkable=True, checked=bool(cfg["escalate"]["strict_mode"]))

    def set_auto_strict(on: bool) -> None:
        cfg["escalate"]["strict_mode"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "escalate", "strict_mode", on)

    auto_strict.toggled.connect(set_auto_strict)
    text_toggle = QAction("Max strictness while NSFW words are on screen", menu, checkable=True,
                          checked=bool(cfg["escalate"]["check_text"]))

    def set_text(on: bool) -> None:
        cfg["escalate"]["check_text"] = on  # read by the text watcher on every check
        config.save_setting(Path(args.config), "escalate", "check_text", on)
        print(f"Escalation on NSFW words on screen: {'on' if on else 'off'}")

    text_toggle.toggled.connect(set_text)
    captures_toggle = QAction("Censor screenshots and recordings too", menu, checkable=True,
                              checked=bool(cfg["capture"]["censor_captures"]))

    def set_captures(on: bool) -> None:
        cfg["capture"]["censor_captures"] = on  # read by the shield on every check
        config.save_setting(Path(args.config), "capture", "censor_captures", on)
        print(f"Censor screenshots and recordings: {'on' if on else 'off'}")

    captures_toggle.toggled.connect(set_captures)

    def open_in_notepad(path: Path) -> None:
        if path.exists():
            subprocess.Popen(["notepad.exe", str(path)])
        else:
            tray.showMessage("screen-censor", f"{path.name} doesn't exist yet.",
                             QSystemTrayIcon.MessageIcon.Information, 3000)

    settings = QAction("Open settings (config.toml)", menu)
    settings.triggered.connect(lambda: open_in_notepad(Path(args.config)))

    def restart(how: str = "from the tray (apply settings)") -> None:
        """Apply edited settings: start a fresh background copy, then quit this one."""
        print("Restarting to apply settings")
        tamper.log(f"restarted {how}")
        background.release_single_instance()
        background.start_new_copy(["--why"] if args.why else [])
        app.quit()

    restart_action = QAction("Restart (apply settings)", menu)
    restart_action.triggered.connect(lambda: restart())
    report_action = QAction("Accountability report", menu)

    def open_report() -> None:
        try:
            os.startfile(report.write())
        except Exception as e:
            print(f"Could not make the accountability report: {e}")

    report_action.triggered.connect(open_report)
    log_action = QAction("Open log", menu)
    log_action.triggered.connect(lambda: open_in_notepad(background.LOG_FILE))

    startup = QAction("Start with Windows", menu, checkable=True,
                      checked=background.startup_enabled())

    def set_startup(on: bool) -> None:
        try:
            background.set_startup(on)
            print(f"Start with Windows: {'on' if on else 'off'}")
            tamper.log(f"Start with Windows {'on' if on else 'off'}")
        except Exception as e:
            print(f"Could not change Start with Windows: {e}")
            tray.showMessage("screen-censor", "Couldn't change 'Start with Windows'.",
                             QSystemTrayIcon.MessageIcon.Warning, 4000)
            startup.blockSignals(True)
            startup.setChecked(background.startup_enabled())
            startup.blockSignals(False)

    startup.toggled.connect(set_startup)
    quit_action = QAction("Quit", menu)
    quit_action.triggered.connect(lambda: tamper.log("quit from the tray"))
    quit_action.triggered.connect(app.quit)

    # --- live choices: apply on the next frame and are saved to config.toml -------------------
    config_path = Path(args.config)

    def update_tooltip() -> None:
        n, o = cfg["nsfw"], cfg["overlay"]
        tray.setToolTip(f"screen-censor: {n['strictness'].replace('_', ' ')}, "
                        f"{config.STYLES[o['style']].lower()} ({o['intensity']}), scan {n['scan']}")

    def save(section: str, key: str, value: str) -> None:
        try:
            config.save_setting(config_path, section, key, value)
        except Exception as e:
            print(f"Could not save {key} to {config_path.name}: {e}")

    choice_actions: dict[tuple, dict] = {}  # (section, key) -> {value: QAction}, to re-sync ticks

    def choice_menu(title: str, options: dict, current: str, on_pick, where: tuple) -> QMenu:
        sub = QMenu(title, menu)
        group = QActionGroup(sub)
        group.setExclusive(True)
        choice_actions[where] = {}
        for value, text in options.items():
            act = QAction(text, sub, checkable=True, checked=(value == current))
            act.triggered.connect(lambda _=False, v=value: on_pick(v))
            group.addAction(act)
            sub.addAction(act)
            choice_actions[where][value] = act
        return sub

    def sync_choices() -> None:
        """Tick whatever is actually in effect (the API may have changed it)."""
        for (section, key), acts in choice_actions.items():
            current = config.chosen(cfg, section, key)
            for value, act in acts.items():
                act.setChecked(value == current)
        for part, act in part_actions.items():
            act.setChecked(config.part_on(cfg, part))
        for act, on in toggles():
            if act.isChecked() != bool(on):
                act.blockSignals(True)  # only the tick: it's in effect already
                act.setChecked(bool(on))
                act.blockSignals(False)

    def pick_strictness(name: str) -> None:
        config.set_strictness(cfg, name)
        save("nsfw", "strictness", name)
        print(f"Strictness: {name}")
        update_tooltip()
        sync_choices()  # the level decides which parts are censored

    def pick_look(key: str, value: str) -> None:
        words = cfg["tease"]["words"]
        config.set_look(cfg, key, value)
        save("overlay", key, value)
        if cfg["tease"]["words"] != words:  # words were picked while they were off
            save("tease", "words", cfg["tease"]["words"])
            sync_choices()
        print(f"{key.replace('_', ' ').capitalize()}: {value}")
        update_tooltip()

    def pick_model(name: str) -> None:
        config.set_model(cfg, name)
        save("nsfw", "model", name)
        print(f"Detector: {name}")
        update_tooltip()
        restart_monitors("detector changed")  # new model and batch sizes: restart the threads

    def pick_scan(name: str) -> None:
        config.set_scan(cfg, name)
        save("nsfw", "scan", name)
        print(f"Scan: {name}")
        update_tooltip()
        restart_monitors("scan changed")  # batch sizes change, so the detection threads restart

    def pick_screens(value) -> None:
        cfg["capture"]["monitor"] = value
        save("capture", "monitor", value)
        print(f"Screens to scan: {screen_names.get(value, value)}")
        restart_monitors("screens to scan changed")  # one detection thread per watched monitor

    # "all", 0 (the primary) or a monitor number, as [capture] monitor in config.toml
    screen_names = {"all": "All screens", 0: "Primary screen only"}
    for i, m in enumerate(list_monitors()[1:], start=1):
        screen_names[i] = (f"Only monitor {i}  ({m['width']}x{m['height']}"
                           f"{', primary' if m.get('is_primary') else ''})")
    if cfg["capture"]["monitor"] not in screen_names:  # a monitor that isn't plugged in now
        screen_names[cfg["capture"]["monitor"]] = f"Only monitor {cfg['capture']['monitor']}  (not connected)"

    levels = {k: f"{i}  {k.replace('_', ' ').capitalize()}  -  {config.STRICTNESS_INFO[k]}"
              for i, k in enumerate(config.STRICTNESS, start=1)}
    colors = {k: k.capitalize() for k in config.COLORS}
    if cfg["overlay"]["color"] not in colors:  # a custom #RRGGBB from config.toml
        colors[cfg["overlay"]["color"]] = cfg["overlay"]["color"]
    submenus = [
        choice_menu("Strictness", levels, cfg["nsfw"]["strictness"], pick_strictness,
                    ("nsfw", "strictness")),
        choice_menu("Style", config.STYLES, cfg["overlay"]["style"],
                    lambda v: pick_look("style", v), ("overlay", "style")),
        choice_menu("Shape", config.SHAPES, cfg["overlay"]["shape"],
                    lambda v: pick_look("shape", v), ("overlay", "shape")),
        choice_menu("Box size", config.BOX_SIZES, cfg["overlay"]["box_size"],
                    lambda v: pick_look("box_size", v), ("overlay", "box_size")),
        choice_menu("Body shape follows", config.BODY_MODELS, cfg["overlay"]["body_model"],
                    lambda v: pick_look("body_model", v), ("overlay", "body_model")),
        choice_menu("Spotlight moves", config.SPOTLIGHT_MOTIONS, cfg["overlay"]["spotlight_motion"],
                    lambda v: pick_look("spotlight_motion", v), ("overlay", "spotlight_motion")),
        choice_menu("Hide faces (while NSFW is censored)", config.FACE_CENSOR, cfg["overlay"]["face_censor"],
                    lambda v: pick_look("face_censor", v), ("overlay", "face_censor")),
        choice_menu("Intensity", {k: k.capitalize() for k in config.INTENSITY},
                    cfg["overlay"]["intensity"], lambda v: pick_look("intensity", v),
                    ("overlay", "intensity")),
        choice_menu("Colour (solid, label, patterns, lace)", colors, cfg["overlay"]["color"],
                    lambda v: pick_look("color", v), ("overlay", "color")),
        choice_menu("Strict mode delay", {cfg["overlay"]["strict_delay_ms"]: f"{cfg['overlay']['strict_delay_ms']} ms",
                                          **config.STRICT_DELAYS}, cfg["overlay"]["strict_delay_ms"],
                    lambda v: pick_look("strict_delay_ms", v), ("overlay", "strict_delay_ms")),
        choice_menu("Edge around the censor", config.EDGES, cfg["overlay"]["edge"],
                    lambda v: pick_look("edge", v), ("overlay", "edge")),
        choice_menu("Edge colour", {**{k: k.capitalize() for k in config.COLORS},
                                    cfg["overlay"]["edge_color"]: cfg["overlay"]["edge_color"].capitalize()},
                    cfg["overlay"]["edge_color"], lambda v: pick_look("edge_color", v), ("overlay", "edge_color")),
        choice_menu("Words on the censor", config.CAPTIONS, cfg["overlay"]["caption"],
                    lambda v: pick_look("caption", v), ("overlay", "caption")),
        choice_menu("Detector", config.available_models(), cfg["nsfw"]["model_name"], pick_model,
                    ("nsfw", "model_name")),
        choice_menu("Scan", {"fast": "Fast  -  least GPU, misses big & tiny",
                             "balanced": "Balanced  -  big + down to ~90 px",
                             "thorough": "Thorough  -  down to ~70 px, most GPU"},
                    cfg["nsfw"]["scan"], pick_scan, ("nsfw", "scan")),
        choice_menu("Screens to scan", screen_names, cfg["capture"]["monitor"], pick_screens,
                    ("capture", "monitor")),
    ]

    # What to censor: a tick per part, showing what's really censored now
    parts_menu = QMenu("What to censor", menu)
    part_actions = {}

    def pick_part(part: str, on: bool) -> None:
        for key in config.set_part(cfg, part, on):  # read by the detection threads on every frame
            save("nsfw", key, cfg["nsfw"][key])
        print(f"{config.PARTS[part][0]}: {'censored' if on else 'not censored'}")
        sync_choices()

    for part, (text, _) in config.PARTS.items():
        part_actions[part] = act = QAction(text, parts_menu, checkable=True, checked=config.part_on(cfg, part))
        act.triggered.connect(lambda on, p=part: pick_part(p, on))
        parts_menu.addAction(act)
    submenus.insert(1, parts_menu)

    # More life in the censors (lively.py), and a style of their own for some parts
    lively_menu, own_menu = QMenu("More life in the censors", menu), QMenu("A style for each part", menu)
    lively_menu.addMenu(choice_menu("How they come and go", config.TRANSITIONS, cfg["overlay"]["transition"],
                                    lambda v: pick_look("transition", v), ("overlay", "transition")))
    lively = {}
    for key, text in (("jelly", "Wobble like jelly when it moves fast"), ("beat_sync", "Pulse with the sound that's playing"),
                      ("damage", "Click to chip pieces off (they grow back)")):
        lively[key] = act = QAction(text, lively_menu, checkable=True, checked=bool(cfg["overlay"][key]))
        act.toggled.connect(lambda on, k=key: pick_look(k, on))
        lively_menu.addAction(act)

    def pick_own(part: str, style: str) -> None:
        own = {p: s for p, s in cfg["overlay"]["part_styles"].items() if p != part}
        pick_look("part_styles", own if style == "same" else {**own, part: style})

    own_names = {"same": "Same as the rest", **{k: v for k, v in config.STYLES.items() if k != "spotlight"}}  # (that hides the screen)
    for part, (text, _) in config.PARTS.items():
        own_menu.addMenu(choice_menu(text, own_names, config.chosen(cfg, "part_styles", part), lambda v, p=part: pick_own(p, v),
                                     ("part_styles", part)))
    submenus[4:4] = [own_menu, lively_menu]

    # The teasing director (tease.py): censors that play with you
    teaser = tease.of(cfg)
    tease_menu = QMenu("Teasing", menu)
    tease_toggle = QAction("Tease me", tease_menu, checkable=True, checked=bool(cfg["tease"]["enabled"]))
    tease_words = QAction("With words", tease_menu, checkable=True, checked=bool(cfg["tease"]["words"]))
    tease_mouse = QAction("Watch the mouse (don't touch!)", tease_menu, checkable=True,
                          checked=bool(cfg["tease"]["follow_mouse"]))
    tease_surprises = QAction("Surprises (wheel, offers, red light, double or nothing)", tease_menu, checkable=True,
                              checked=bool(cfg["tease"]["surprises"]))
    tease_scene = QAction("Follow the scene (calm: lighter, intense: heavier)", tease_menu, checkable=True,
                          checked=bool(cfg["tease"]["follow_scene"]))
    tease_ask, tease_spin = QAction("Ask nicely", tease_menu), QAction("Spin the wheel", tease_menu)
    tease_score, tease_row = QAction("", tease_menu), QAction("", tease_menu)
    tease_score.setEnabled(False)
    tease_row.setEnabled(False)

    def pick_tease(key: str, value) -> None:
        cfg["tease"][key] = value  # read by the detection threads on every frame
        save("tease", key, value)
        if key == "words":  # (it also decides about the words under Look)
            sync_choices()
        print(f"Teasing {key.replace('_', ' ')}: {value}")

    def show_score() -> None:
        s = teaser.status()
        for act in (tease_ask, tease_spin):
            act.setEnabled(s["enabled"] and not control.locked)
        tease_score.setText(f"Level {s['level']}  -  {s['treats']} treats ({s['jackpots']} jackpots), {s['denials']} noes, "
                            f"caught {s['caught']}x, punished {s['punished']}x" if s["enabled"] else "Off")
        perks = [{"pass": "a free pass", "short": "a short dare", "luck": "good luck"}[p] for p in s["perks"]]
        tease_row.setText(f"Dares kept in a row: {s['streak']} (best {s['best_streak']})  -  you have: {', '.join(perks) or 'nothing'}")
        tease_row.setVisible(s["enabled"])

    for act, key in ((tease_toggle, "enabled"), (tease_surprises, "surprises"), (tease_words, "words"),
                     (tease_mouse, "follow_mouse"), (tease_scene, "follow_scene")):
        act.toggled.connect(lambda on, k=key: pick_tease(k, on))
    for act, say in ((tease_ask, teaser.ask), (tease_spin, teaser.spin)):
        act.triggered.connect(lambda _=False, say=say: tray.showMessage("screen-censor", say(),
                                                                       QSystemTrayIcon.MessageIcon.NoIcon, 3000))
    tease_menu.addActions([tease_toggle, tease_ask, tease_spin, tease_score, tease_row])
    tease_menu.addSeparator()
    for title, key, names in (("Mood", "mood", config.TEASE_MOODS), ("Pace", "pace", config.TEASE_PACES),
                              ("A treat shows", "show", config.TEASE_SHOW), ("Punishments", "punish", config.TEASE_PUNISH),
                              ("Leave a part bare", "uncover", config.TEASE_UNCOVER)):
        tease_menu.addMenu(choice_menu(title, names, cfg["tease"][key], lambda v, k=key: pick_tease(k, v), ("tease", key)))
    tease_menu.addActions([tease_scene, tease_surprises, tease_words, tease_mouse])
    tease_menu.aboutToShow.connect(show_score)
    submenus.insert(4, tease_menu)

    # Shown at the top while a program controls screen-censor through the API.
    lock_header = QAction("", menu)
    lock_header.setEnabled(False)
    lock_header.setVisible(False)
    # Shown while gaming mode (GPU guard) is on; and its on/off switch.
    guard_header = QAction("", menu)
    guard_header.setEnabled(False)
    guard_header.setVisible(False)
    mute_toggle = QAction("Mute sound of censored apps", menu, checkable=True,
                          checked=bool(cfg["audio"]["mute_censored"]))

    def toggle_mute(on: bool) -> None:
        cfg["audio"]["mute_censored"] = on
        save("audio", "mute_censored", on)
        print(f"Mute censored apps: {'on' if on else 'off'}")

    mute_toggle.toggled.connect(toggle_mute)
    dog_toggle = QAction("Bring back if closed (watchdog)", menu, checkable=True,
                         checked=bool(cfg["watchdog"]["enabled"]))

    def keep_watchdog() -> None:
        if cfg["watchdog"]["enabled"] and not watchdog.running():
            watchdog.start()

    def toggle_dog(on: bool) -> None:
        cfg["watchdog"]["enabled"] = on
        save("watchdog", "enabled", on)  # a running watchdog reads this and exits when off
        print(f"Watchdog: {'on' if on else 'off'}")
        keep_watchdog()

    dog_toggle.toggled.connect(toggle_dog)
    guard_toggle = QAction("GPU guard (gaming mode)", menu, checkable=True,
                           checked=bool(cfg["gpu_guard"]["enabled"]))

    for item in (lock_header, guard_header, pause, test, butts, belly, strict_toggle, sound_toggle, gpu_drawing, gpu_ready, escalate_toggle, text_toggle,
                 auto_strict, captures_toggle, mute_toggle, guard_toggle, dog_toggle, None,
                 *submenus, None,
                 settings, restart_action, report_action, log_action, startup, None, quit_action):
        if item is None:
            menu.addSeparator()
        elif isinstance(item, QMenu):
            menu.addMenu(item)
        else:
            menu.addAction(item)
    # Everything the user could change; all locked while the API is in control.
    user_controls = [pause, test, butts, belly, strict_toggle, sound_toggle, gpu_drawing, gpu_ready, escalate_toggle, text_toggle, auto_strict, captures_toggle, mute_toggle, guard_toggle, dog_toggle, settings,
                     restart_action,
                     startup, quit_action,
                     *[m.menuAction() for m in submenus]]

    def toggles() -> tuple:
        """The menu's switches, and whether what each is for is on: the API, or another switch, may have changed it."""
        return ((butts, cfg["nsfw"]["clothed_butts"]), (belly, cfg["nsfw"]["show_belly"]),
                (gpu_ready, cfg["nsfw"]["keep_gpu_ready"]), (gpu_drawing, cfg["overlay"]["gpu_drawing"]),
                (strict_toggle, cfg["overlay"]["strict"]), (sound_toggle, cfg["audio"]["delay_with_strict"]),
                (dog_toggle, cfg["watchdog"]["enabled"]), (guard_toggle, cfg["gpu_guard"]["enabled"]),
                (escalate_toggle, cfg["escalate"]["enabled"]), (text_toggle, cfg["escalate"]["check_text"]),
                (auto_strict, cfg["escalate"]["strict_mode"]), (captures_toggle, cfg["capture"]["censor_captures"]),
                (tease_toggle, cfg["tease"]["enabled"]), (tease_words, cfg["tease"]["words"]),
                (tease_surprises, cfg["tease"]["surprises"]), (tease_mouse, cfg["tease"]["follow_mouse"]),
                (tease_scene, cfg["tease"]["follow_scene"]), *((act, cfg["overlay"][key]) for key, act in lively.items()),
                (mute_toggle, cfg["audio"]["mute_censored"]))

    def refresh_lock() -> None:
        locked = control.locked
        if locked != state.get("tray_locked"):
            state["tray_locked"] = locked
            print(f"[tray] menu {'LOCKED (controlled through the API)' if locked else 'unlocked'}"
                  f" - {sum(a.isEnabled() == locked for a in user_controls)} controls changed")
        for act in user_controls:
            act.setEnabled(not locked)
        lock_header.setVisible(locked)
        if locked:
            lock_header.setText(f"\U0001F512 Controlled by {control.controller} (API) - settings locked")
        sync_choices()
        update_tooltip()
        if locked:
            tray.setToolTip(f"\U0001F512 controlled by {control.controller}  |  " + tray.toolTip())

    # --- the control panel (panel.py), and a short menu with the long one inside it
    def open_panel() -> None:
        if "panel" not in state:  # made when it's first wanted
            state["panel"] = panel.Panel(SimpleNamespace(
                cfg=cfg, choices=choice_actions, parts=part_actions, state=state, teaser=teaser, monitors=list_monitors()[1:],
                workers=lambda: state["workers"], escalation=escalation.status,
                controller=lambda: control.controller if control.locked else None,
                actions={"pause": pause, "test": test, "butts": butts, "belly": belly, "strict": strict_toggle, "sound": sound_toggle,
                         "gpu_drawing": gpu_drawing, "gpu_ready": gpu_ready, "escalate": escalate_toggle, "text": text_toggle,
                         "auto_strict": auto_strict, "captures": captures_toggle, "mute": mute_toggle, "guard": guard_toggle,
                         "dog": dog_toggle, "startup": startup, "settings": settings, "restart": restart_action, "report": report_action,
                         "log": log_action, "quit": quit_action, "tease": tease_toggle, "tease_words": tease_words,
                         "tease_mouse": tease_mouse, "tease_surprises": tease_surprises,
                         "tease_scene": tease_scene, **lively}), make_tray_icon())
        state["panel"].open()

    quick = QMenu()
    menu.setTitle("All settings")
    open_action = QAction("Open the control panel", quick)
    open_action.triggered.connect(open_panel)
    quick.setDefaultAction(open_action)
    quick.addActions([lock_header, guard_header, open_action])
    quick.addSeparator()
    quick.addAction(pause)
    quick.addMenu(tease_menu)
    quick.addMenu(menu)
    quick.addSeparator()
    quick.addActions([restart_action, quit_action])
    panel.dress_menu(quick)
    clicks = (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
    tray.activated.connect(lambda how: open_panel() if how in clicks else None)
    asked, ask_timer = background.panel_requests(), QTimer()  # the app was started again: show the panel instead
    ask_timer.timeout.connect(lambda: open_panel() if asked() else None)
    ask_timer.start(200)
    tray.setContextMenu(quick)
    update_tooltip()
    tray.show()

    # --- GPU guard / gaming mode ------------------------------------------------------------
    # When the GPU is busy (e.g. a game), stop censoring and instead block porn sites and
    # media players until it calms down. See guard.py.
    state["gaming_mode"] = "auto"  # "auto" = follow the GPU; "on"/"off" = forced (API)
    guard = Guard(cfg["gpu_guard"])
    guard.allowlist = cfg["allowlist"]  # (the same dict: live changes apply)
    # Escalation: max strictness while a porn site / NSFW video is open (see escalate.py)
    escalation = Escalation(cfg)
    escalation.changed.connect(lambda: refresh_lock())  # tray ticks and tooltip show the level

    def on_guard(on: bool, reason: str) -> None:
        state["guard_active"] = on
        apply_pause()
        if cfg["gpu_guard"]["network_block"] or not on:
            netblock.request(on)  # hosts-file block, if the admin helper is installed
        guard_header.setVisible(on)
        if on:
            guard_header.setText("\U0001F3AE Gaming mode: censor paused, porn sites + media players blocked")
            tray.showMessage("screen-censor: gaming mode on",
                             f"{reason}. Censoring paused to free the GPU; porn sites and media "
                             "players are blocked until it calms down.",
                             QSystemTrayIcon.MessageIcon.Information, 5000)
        else:
            tray.showMessage("screen-censor: gaming mode off",
                             f"{reason}. Censoring is back on.",
                             QSystemTrayIcon.MessageIcon.Information, 4000)

    def on_player_closed(name: str) -> None:
        now = time.monotonic()
        if now - state.get("player_msg_at", 0) > 10:
            state["player_msg_at"] = now
            tray.showMessage("screen-censor", f"{name} was closed: media players are blocked in "
                             "gaming mode.", QSystemTrayIcon.MessageIcon.Information, 4000)

    def set_gaming_mode(mode: str) -> None:
        state["gaming_mode"] = mode
        guard.forced = {"auto": None, "on": True, "off": False}[mode]
        guard.check()

    def toggle_guard(on: bool) -> None:
        cfg["gpu_guard"]["enabled"] = on
        save("gpu_guard", "enabled", on)
        print(f"GPU guard: {'on' if on else 'off'}")
        guard.check()

    if netblock.installed():
        print("[netblock] admin helper installed: porn sites are also blocked in the hosts file "
              "during gaming mode")
        netblock.request(False)  # start clean (e.g. if the app stopped while gaming mode was on)
    guard.active_changed.connect(on_guard)
    guard.blocks_changed.connect(show_blocks)
    guard.player_closed.connect(on_player_closed)
    guard_toggle.toggled.connect(toggle_guard)

    # --- control API ------------------------------------------------------------------------
    def monitors_info() -> list:
        return [{"number": i, "width": m["width"], "height": m["height"], "left": m["left"],
                 "top": m["top"], "primary": bool(m.get("is_primary"))}
                for i, m in enumerate(list_monitors()[1:], start=1)]

    # How this run ends decides how the next start labels the gap: a clean exit (Windows shutting
    # down, or Quit) is not suspicious; no mark at all means it was killed or crashed.
    app.commitDataRequest.connect(lambda *_: pres.mark_exit("os_shutdown"))
    app.commitDataRequest.connect(lambda *_: tamper.log("Windows is shutting down / signing out"))
    app.aboutToQuit.connect(lambda: pres.mark_exit("quit"))

    control = api.Control(cfg, {
        "set_paused": set_paused, "set_test": set_test,
        "restart": lambda how: QTimer.singleShot(300, lambda: restart(how)),  # after the reply
        "get_state": lambda: {"paused": state["paused"], "test_mode": state["test_mode"],
                              "gaming_mode": state["gaming_mode"],
                              "start_with_windows": background.startup_enabled()},
        "set_gaming_mode": set_gaming_mode,
        "set_startup": lambda on: startup.setChecked(bool(on)),  # the tray switch does the work
        "guard": guard.status,
        "escalation": escalation.status,
        "rebuild": lambda: restart_monitors("settings changed through the API"),
        "on_lock_changed": refresh_lock,
        "notify": lambda title, text: tray.showMessage(title, text,
                                                       QSystemTrayIcon.MessageIcon.Information, 5000),
        "monitors": monitors_info,
        "presence": pres.info,
    })
    api_server = None
    if cfg["api"]["enabled"]:
        control.restore()  # still controlled from before a restart? then stay locked
        bridge = api.Bridge(control)
        token = api.ensure_token(cfg)
        api_server = api.start_server(bridge, cfg["api"]["host"], int(cfg["api"]["port"]), token)
    elif api.STATE_FILE.exists():
        print("[api] the API is disabled in config.toml, so the saved API lock is ignored")
    refresh_lock()

    # Let Ctrl+C in the console stop the app (Qt otherwise swallows it).
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    tick = QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)

    # config.toml edits while running: loosening ones are put back (fileguard)
    file_guard.notify = lambda msg: tray.showMessage("screen-censor", msg, QSystemTrayIcon.MessageIcon.Warning, 6000)
    if guard_put_back:
        file_guard.notify("config.toml was edited while screen-censor wasn't running; put back: "
                          + ", ".join(guard_put_back))
    file_timer = QTimer()
    file_timer.timeout.connect(file_guard.poll)
    file_timer.start(2000)
    heartbeat = QTimer()  # record that the censor is alive, for the downtime check
    heartbeat.timeout.connect(pres.beat)
    heartbeat.start(15000)

    muter = audio.Muter()  # also unmutes anything a previous run left muted
    muter.allowlist = cfg["allowlist"]

    def mute_tick() -> None:
        on = bool(cfg["audio"]["mute_censored"])
        if on or muter.muted or muter.owed:
            shown = [(w.monitor, list(w.shown)) for w in state["workers"]] if on else []
            muter.update(muter.apps_under(shown) if on else set(), on)

    mute_timer = QTimer()
    mute_timer.timeout.connect(mute_tick)
    mute_timer.start(250)
    app.aboutToQuit.connect(muter.release_all)

    # Strict mode: sound is delayed as well (sound_delay.py), while any screen shows its delayed copy.
    delayed_sound = sound_delay.OnAThread(sound_delay.Helper(background.LOG_DIR / "sound_delay.json"))
    strict_at = [-1e9]  # when one last did: short breaks (a screenshot, say) don't switch the sound

    def sound_tick() -> None:
        now = time.monotonic()
        if any(w.strict_on for w in state["workers"]):
            strict_at[0] = now
        on = config.strict_on(cfg) and cfg["audio"]["delay_with_strict"] and now - strict_at[0] < 5
        delayed_sound.want(cfg["overlay"]["strict_delay_ms"] / 1000 if on else None)

    sound_timer = QTimer()
    sound_timer.timeout.connect(sound_tick)
    sound_timer.start(250)
    app.aboutToQuit.connect(delayed_sound.stop)

    dog_timer = QTimer()  # keep the watchdog running (it restarts us; we restart it)
    dog_timer.timeout.connect(keep_watchdog)
    dog_timer.start(5000)
    keep_watchdog()

    schedule_tick = QTimer()  # fire a due auto-revert (free time ending, a timed level lapsing)
    schedule_tick.timeout.connect(lambda: control.poll_schedule())
    schedule_tick.start(5000)
    if args.seconds:
        QTimer.singleShot(int(args.seconds * 1000), app.quit)
    if args.simulate_display_change:
        QTimer.singleShot(int(args.simulate_display_change * 1000), rebuild.start)

    build()
    guard.start()
    escalation.start()
    app.aboutToQuit.connect(escalation.stop)
    # screenshots / recordings show the censor (shield.py)
    capture_shield = shield.Shield(cfg, set_capture_visible)
    capture_shield.hwnds = [h for o in state["overlays"] for h in o.hwnds()]
    state["shield"] = capture_shield
    capture_shield.start()
    app.aboutToQuit.connect(capture_shield.stop)
    if args.simulate_gpu is not None:  # debug: pretend the GPU is this busy
        guard.read_gpu = lambda: args.simulate_gpu
        guard.available = True
        guard.start()
    mode = "ON (harmless test labels censored too)" if state["test_mode"] else "off"
    print(f"Running on {len(state['workers'])} monitor(s). Test mode: {mode}.")
    print("Tray icon (red dot, may be under the ^ arrow) > Quit, or Ctrl+C here, to stop.")
    tray.showMessage("screen-censor", f"Watching {len(state['workers'])} monitor(s). Test mode {mode}.",
                     QSystemTrayIcon.MessageIcon.Information, 4000)
    code = app.exec()

    rebuild.stop()
    guard.stop()  # gaming mode off -> on_guard switches the hosts-file block off too
    teardown()
    tray.hide()
    return code


if __name__ == "__main__":
    sys.exit(main())
