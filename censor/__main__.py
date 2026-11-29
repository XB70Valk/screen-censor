"""Start screen-censor.

    .venv\\Scripts\\pythonw -m censor   in the background, no window (what the shortcuts do)
    .venv\\Scripts\\python -m censor    with a console showing what it's doing

Control it from the tray icon (red dot). In the background, output goes to logs\\censor.log.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QActionGroup, QColor, QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import api, audio, background, config, fileguard, netblock, presence, report, shield, tamper, watchdog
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
        tray = QSystemTrayIcon(make_tray_icon(), app)
        tray.show()
        tray.showMessage("screen-censor is already running",
                         "Look for the red dot in the tray (under the ^ arrow).",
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
        file_guard.own_write()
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
            state["shield"].hwnds = [int(o.winId()) for o in state["overlays"]]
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
        print(f"Clothed butts: {'censored' if on else 'not censored'}")

    butts.toggled.connect(set_butts)
    belly = QAction("Never censor the belly", menu, checkable=True, checked=bool(cfg["nsfw"]["show_belly"]))

    def set_belly(on: bool) -> None:
        cfg["nsfw"]["show_belly"] = on  # read by the detection threads on every frame
        config.save_setting(Path(args.config), "nsfw", "show_belly", on)
        print(f"Belly: {'never censored' if on else 'censored when the strictness level says so'}")

    belly.toggled.connect(set_belly)
    escalate_toggle = QAction("Max strictness while porn sites / videos are open", menu, checkable=True,
                              checked=bool(cfg["escalate"]["enabled"]))

    def set_escalate(on: bool) -> None:
        cfg["escalate"]["enabled"] = on  # read by the escalation watcher on every check
        config.save_setting(Path(args.config), "escalate", "enabled", on)
        print(f"Escalation on porn sites / videos: {'on' if on else 'off'}")

    escalate_toggle.toggled.connect(set_escalate)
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
            current = cfg[section].get(key)
            for value, act in acts.items():
                act.setChecked(value == current)

    def pick_strictness(name: str) -> None:
        config.set_strictness(cfg, name)
        save("nsfw", "strictness", name)
        print(f"Strictness: {name}")
        update_tooltip()

    def pick_look(key: str, value: str) -> None:
        config.set_look(cfg, key, value)
        save("overlay", key, value)
        print(f"{key.capitalize()}: {value}")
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
        choice_menu("Colour (solid, label, stripes, checker)", colors, cfg["overlay"]["color"],
                    lambda v: pick_look("color", v), ("overlay", "color")),
        choice_menu("Detector", config.available_models(), cfg["nsfw"]["model_name"], pick_model,
                    ("nsfw", "model_name")),
        choice_menu("Scan", {"fast": "Fast  -  least GPU, misses big & tiny",
                             "balanced": "Balanced  -  big + down to ~90 px",
                             "thorough": "Thorough  -  down to ~70 px, most GPU"},
                    cfg["nsfw"]["scan"], pick_scan, ("nsfw", "scan")),
    ]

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

    for item in (lock_header, guard_header, pause, test, butts, belly, escalate_toggle, text_toggle, captures_toggle, mute_toggle, guard_toggle,
                 dog_toggle, None,
                 *submenus, None,
                 settings, restart_action, report_action, log_action, startup, None, quit_action):
        if item is None:
            menu.addSeparator()
        elif isinstance(item, QMenu):
            menu.addMenu(item)
        else:
            menu.addAction(item)
    # Everything the user could change; all locked while the API is in control.
    user_controls = [pause, test, butts, belly, escalate_toggle, text_toggle, captures_toggle, mute_toggle, guard_toggle, dog_toggle, settings,
                     restart_action,
                     startup, quit_action,
                     *[m.menuAction() for m in submenus]]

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
        for act, on in ((butts, cfg["nsfw"]["clothed_butts"]), (belly, cfg["nsfw"]["show_belly"]),
                        (dog_toggle, cfg["watchdog"]["enabled"]),
                        (escalate_toggle, cfg["escalate"]["enabled"]),
                        (text_toggle, cfg["escalate"]["check_text"]),
                        (captures_toggle, cfg["capture"]["censor_captures"]),
                        (mute_toggle, cfg["audio"]["mute_censored"])):
            if act.isChecked() != bool(on):  # the API may have changed it
                act.blockSignals(True)
                act.setChecked(bool(on))
                act.blockSignals(False)
        update_tooltip()
        if locked:
            tray.setToolTip(f"\U0001F512 controlled by {control.controller}  |  " + tray.toolTip())

    tray.setContextMenu(menu)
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
        if on or muter.muted:
            shown = [(w.monitor, list(w.shown)) for w in state["workers"]] if on else []
            muter.update(muter.apps_under(shown) if on else set(), on)

    mute_timer = QTimer()
    mute_timer.timeout.connect(mute_tick)
    mute_timer.start(250)
    app.aboutToQuit.connect(muter.release_all)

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
    capture_shield.hwnds = [int(o.winId()) for o in state["overlays"]]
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
