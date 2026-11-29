"""Check that the overlay (1) lines up with screen pixels and (2) is hidden from screen capture,
for every capture method the app uses on that monitor.

Shows a magenta rectangle near the top-left of the monitor, and a small blinking square
lower down (it keeps the screen changing so desktop duplication sends real frames), for
about three seconds. Both are click-through or harmless.

    .venv\\Scripts\\python tools\\check_overlay.py              (monitor from config.toml)
    .venv\\Scripts\\python tools\\check_overlay.py --monitor 1  (a specific monitor)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QWidget

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from censor import config  # noqa: E402
from censor.capture import Grabber, pick_monitors  # noqa: E402
from censor.overlay import Overlay, screen_for_monitor  # noqa: E402

TEST_RECT = (200, 200, 240, 160)  # x, y, w, h in physical pixels from the monitor's top-left


def magenta_box(frame: np.ndarray, margin: int = 80):
    """Bounding box of the test magenta near TEST_RECT (so pink things elsewhere on screen,
    e.g. in a chat app, don't count)."""
    x, y, w, h = TEST_RECT
    x0, y0 = max(0, x - margin), max(0, y - margin)
    area = frame[y0:y + h + margin, x0:x + w + margin]
    b, g, r = area[:, :, 0].astype(int), area[:, :, 1].astype(int), area[:, :, 2].astype(int)
    ys, xs = np.nonzero((r > 235) & (b > 235) & (g < 25))
    if len(xs) < 50:
        return None
    return (int(xs.min()) + x0, int(ys.min()) + y0,
            int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--monitor", help="monitor number to test (default: config.toml setting)")
    args = ap.parse_args()

    app = QApplication(sys.argv)
    cfg = config.load()
    setting = args.monitor if args.monitor is not None else cfg["capture"]["monitor"]
    if setting == "all":
        setting = 0
    index, mon = pick_monitors(setting)[0]
    screen = screen_for_monitor(mon)
    print(f"Monitor {index}: {mon['width']}x{mon['height']} at ({mon['left']},{mon['top']}), "
          f"Qt screen {screen.name()} scale {screen.devicePixelRatio():.2f}")

    overlay = Overlay(screen)
    overlay.show()
    img = QImage(TEST_RECT[2], TEST_RECT[3], QImage.Format.Format_RGB888)
    img.fill(QColor(255, 0, 255))
    overlay.set_patches([(TEST_RECT, img)])

    probe = Grabber(mon, index, cfg["capture"]["method"])
    uses_dxgi = probe.method == "dxgi"
    print(f"Capture method: {probe.method}" + (f" ({probe.note})" if probe.note else ""))
    probe.close()

    # A small blinking square, so the screen keeps changing and duplication sends real frames.
    g = screen.geometry()
    ticker = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                     | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
    ticker.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    ticker.setGeometry(g.x() + 40, g.y() + g.height() - 140, 30, 30)
    ticker.setAutoFillBackground(True)
    colors = [QColor(20, 20, 20), QColor(230, 230, 230)]

    def blink(i=[0]):
        pal = ticker.palette()
        pal.setColor(ticker.backgroundRole(), colors[i[0] % 2])
        ticker.setPalette(pal)
        i[0] += 1

    blink_timer = QTimer()
    blink_timer.timeout.connect(blink)
    if uses_dxgi:
        ticker.show()
        blink_timer.start(40)

    session = {"s": None, "frames": []}

    def dxgi_start():
        from windows_capture import DxgiDuplicationSession
        session["s"] = DxgiDuplicationSession(index)
        session["frames"] = []
        poll_timer.start(15)

    def dxgi_poll():
        f = session["s"].acquire_frame(0)
        if f is not None:
            image = cv2.cvtColor(f.to_numpy(), cv2.COLOR_BGRA2BGR)
            if image.any():  # skip the empty first frame
                session["frames"].append(image)

    def dxgi_stop():
        poll_timer.stop()
        frames = session["frames"]
        session["s"] = None
        return len(frames), next((b for b in (magenta_box(f) for f in frames) if b), None)

    poll_timer = QTimer()
    poll_timer.timeout.connect(dxgi_poll)
    results: dict = {}

    def mss_grab():
        gr = Grabber(mon, method="mss")
        frame = gr.grab()
        gr.close()
        return frame

    def control_step():
        overlay.set_capture_excluded(False)
        if uses_dxgi:
            QTimer.singleShot(200, dxgi_start)
        QTimer.singleShot(1000, control_grab)

    def control_grab():
        results["visible"] = magenta_box(mss_grab())
        if uses_dxgi:
            results["dxgi_visible"] = dxgi_stop()
        results["affinity_ok"] = overlay.set_capture_excluded(True)
        if uses_dxgi:
            QTimer.singleShot(200, dxgi_start)
        QTimer.singleShot(1000, hidden_grab)

    def hidden_grab():
        results["hidden"] = magenta_box(mss_grab())
        if uses_dxgi:
            results["dxgi_hidden"] = dxgi_stop()
        app.quit()

    QTimer.singleShot(500, control_step)
    app.exec()

    ok = True
    print("\n1) Overlay draws in the right place (capture allowed, control test)")
    if results.get("visible") is None:
        print("   FAIL - magenta box not found in the capture at all")
        ok = False
    else:
        off = max(abs(a - b) for a, b in zip(results["visible"], TEST_RECT))
        print(f"   expected {TEST_RECT}, found {results['visible']}  (max error {off}px)")
        print("   PASS" if off <= 2 else "   FAIL - position/scale mismatch (DPI scaling?)")
        ok &= off <= 2
    if uses_dxgi:
        n, box = results["dxgi_visible"]
        good = n > 0 and box is not None
        print(f"   duplication: {n} real frames, box {'seen at ' + str(box) if box else 'NOT seen'}"
              f" -> {'PASS' if good else 'FAIL'}")
        ok &= good

    print("2) Overlay is hidden from capture (WDA_EXCLUDEFROMCAPTURE)")
    print(f"   SetWindowDisplayAffinity returned {'OK' if results.get('affinity_ok') else 'FAILED'}")
    if results.get("hidden") is None and results.get("affinity_ok"):
        print("   mss: PASS - box was on screen but not in the capture")
    else:
        print(f"   mss: FAIL - box still captured at {results.get('hidden')}")
        ok = False
    if uses_dxgi:
        n, box = results["dxgi_hidden"]
        good = n > 0 and box is None
        print(f"   duplication: {n} real frames, box {'still seen at ' + str(box) if box else 'not seen'}"
              f" -> {'PASS' if good else 'FAIL'}")
        ok &= good

    print("\nALL PASS" if ok else "\nSOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
