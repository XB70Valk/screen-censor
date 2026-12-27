"""The control panel: a window with every setting, opened by clicking the tray's red dot.

It has no logic of its own for the settings. Each switch and choice stands for one of the tray menu's
actions (__main__.py builds them) and triggers that, so saving, the settings log, the guard and the lock while
a program is in control work the same from both. While it's open it looks at them a few times a second,
because the API and escalation change them too. The style pictures come from previews.py.
"""
from __future__ import annotations

import ctypes
import math
import time

import cv2
import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QIcon, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QMenu, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from . import config, effects, previews, tease

BACK, SIDE, CARD, RAISED, LINE = "#141118", "#0e0c11", "#1d1923", "#2a2532", "#312b3a"
TEXT, DIM, RED, PINK, GREEN, AMBER = "#f4f0f8", "#a79fb3", "#ff4a5a", "#ff74b1", "#52d391", "#ffb757"
TREATS = ("#cd8447", "#c3cbd6", "#f2c14b", "#ff74b1", "#9fe3ff")  # a treat's glow, by strength (tease.py)
FACE, ICONS = ["Segoe UI Variable Text", "Segoe UI"], ["Segoe Fluent Icons", "Segoe MDL2 Assets"]
STYLE = f"""
* {{ color: {TEXT}; font-size: 13px; }}
QWidget#window, QScrollArea, QWidget#page {{ background: {BACK}; border: none; }}
QWidget#side {{ background: {SIDE}; }}
QFrame#card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 14px; }}
QLabel {{ background: transparent; }}
QLabel#title {{ font-size: 26px; font-weight: 600; }}
QLabel#head {{ font-size: 15px; font-weight: 600; }}
QLabel#big {{ font-size: 22px; font-weight: 600; }}
QLabel#note {{ color: {DIM}; }}
QLabel#banner {{ background: #3a2a18; border: 1px solid #6b4a20; border-radius: 10px; padding: 10px 14px; }}
QLabel#says {{ background: {RAISED}; border-radius: 10px; padding: 9px 14px; color: {PINK}; font-weight: 600; }}
QPushButton {{ background: {RAISED}; border: 1px solid {LINE}; border-radius: 9px; padding: 8px 16px; font-weight: 600; }}
QPushButton:hover {{ background: #363040; }}
QPushButton:pressed {{ background: #241f2b; }}
QPushButton:focus {{ border-color: {DIM}; }}
QPushButton:disabled {{ color: #6b6375; background: #211d28; }}
QPushButton[main="true"] {{ background: {RED}; border-color: {RED}; color: #1c0508; }}
QPushButton[main="true"]:hover {{ background: #ff6a77; }}
QPushButton[main="true"]:disabled {{ background: #5b2b33; border-color: #5b2b33; color: #a98a90; }}
QPushButton[chip="true"] {{ background: transparent; border: 1px solid {LINE}; padding: 7px 13px; font-weight: 500; }}
QPushButton[chip="true"]:hover {{ background: {RAISED}; }}
QPushButton[chip="true"]:checked {{ background: #47202b; border-color: {RED}; }}
QPushButton[chip="true"]:focus {{ border-color: {TEXT}; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #3d3647; border-radius: 4px; min-height: 40px; }}
QScrollBar::handle:vertical:hover {{ background: #554c62; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: transparent; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 5px; }}
"""
MENU = f"""
QMenu {{ background: {CARD}; color: {TEXT}; border: 1px solid {LINE}; border-radius: 10px; padding: 6px; font-size: 13px; }}
QMenu::item {{ padding: 7px 26px 7px 30px; border-radius: 6px; margin: 1px 0; }}
QMenu::item:selected {{ background: #3a3345; }}
QMenu::item:disabled {{ color: #7d7588; }}
QMenu::item:default {{ font-weight: 600; }}
QMenu::separator {{ height: 1px; background: {LINE}; margin: 5px 8px; }}
QMenu::indicator {{ width: 12px; height: 12px; left: 9px; border-radius: 4px; border: 1px solid #655c72; }}
QMenu::indicator:exclusive {{ border-radius: 6px; }}
QMenu::indicator:checked {{ background: {RED}; border-color: {RED}; }}
QMenu::right-arrow {{ width: 9px; height: 9px; margin-right: 8px; }}
"""


def dress_menu(menu: QMenu) -> None:
    """The panel's look for a menu and everything under it."""
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    menu.setStyleSheet(MENU)
    for act in menu.actions():
        if act.menu():
            dress_menu(act.menu())


def in_two(text: str) -> tuple[str, str]:
    """A menu text as a name and what's said about it: "Gentle  -  treats come easily", "Blur (soft)"."""
    text = text.removeprefix("Tease: ")
    name, _, note = text.partition("  -  ") if "  -  " in text else text.partition(" (")
    note = note.removesuffix(")") if "  -  " not in text else note
    return name[:1].upper() + name[1:], note[:1].upper() + note[1:]


def _moving() -> bool:
    """Whether Windows is set to show animations. For what only decorates: the style pictures move anyway, since
    that's what they're there to show."""
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on.value)


def _image(bgr: np.ndarray) -> QImage:
    return QImage(bgr.tobytes(), bgr.shape[1], bgr.shape[0], 3 * bgr.shape[1], QImage.Format.Format_BGR888).copy()


def _painter(w: QWidget) -> QPainter:
    p = QPainter(w)
    p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    return p


def _font(px: int, weight=QFont.Weight.Normal, faces=FACE) -> QFont:
    f = QFont()
    f.setFamilies(faces)
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


def label(text: str = "", kind: str = "") -> QLabel:
    out = QLabel(text)
    out.setObjectName(kind)
    out.setWordWrap(True)
    out.setTextFormat(Qt.TextFormat.PlainText)
    return out


class Flow(QLayout):
    """Left to right, then the next line. column: every item this wide at least, stretched to fill the line.
    lines: the gap between lines, if it's not the same."""

    def __init__(self, gap: int = 8, column: int = 0, lines: int | None = None):
        super().__init__()
        self._items, self._gap, self._column, self._lines = [], gap, column, gap if lines is None else lines
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return self._place(QRect(0, 0, w, 0), False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize(0, 0)
        for i in self._items:
            size = size.expandedTo(i.minimumSize() if self._column else i.sizeHint())
        return size

    def setGeometry(self, r) -> None:  # noqa: N802
        super().setGeometry(r)
        self._place(r, True)

    def _place(self, r: QRect, move: bool) -> int:
        shown = [i for i in self._items if not i.isEmpty()]
        n = max(1, (r.width() + self._gap) // (self._column + self._gap)) if self._column else 0
        x, y, tall, at = r.x(), r.y(), 0, 0
        for item in shown:
            if n:
                w = (r.width() - (n - 1) * self._gap) // n
                size = QSize(w, item.heightForWidth(w) if item.hasHeightForWidth() else item.sizeHint().height())
                full = at == n
            else:
                size = item.sizeHint()
                full = at > 0 and x + size.width() > r.right() + 1
            if full:
                x, y, tall, at = r.x(), y + tall + self._lines, 0, 0
            if move:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x, tall, at = x + size.width() + self._gap, max(tall, size.height()), at + 1
        return y + tall - r.y()


class Switch(QAbstractButton):
    def __init__(self, name: str):
        super().__init__()
        self.setCheckable(True)
        self.setAccessibleName(name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(44, 24)
        self._at = 0.0
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(130)
        self._slide.valueChanged.connect(self._step)
        self.toggled.connect(self._go)

    def _step(self, v) -> None:
        self._at = float(v)
        self.update()

    def _go(self, on: bool) -> None:
        self._slide.stop()
        if not self.isVisible() or not _moving():
            return self._step(float(on))
        self._slide.setStartValue(self._at)
        self._slide.setEndValue(float(on))
        self._slide.start()

    def paintEvent(self, _) -> None:  # noqa: N802
        p, k = _painter(self), self._at
        if not self.isEnabled():
            p.setOpacity(0.4)
        off, on = QColor("#4a4256"), QColor(RED)
        p.setBrush(QColor.fromRgbF(*(a + (b - a) * k for a, b in zip(off.getRgbF()[:3], on.getRgbF()[:3]))))
        p.setPen(QPen(QColor(TEXT), 1.5) if self.hasFocus() else Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(1, 1, 42, 22), 11, 11)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(12 + 20 * k, 12), 8, 8)


class Row(QWidget):
    """A name, what it does, and its control at the right. Clicking anywhere on it works the switch."""

    def __init__(self, name: str, note: str = "", control: QWidget | None = None):
        super().__init__()
        across = QHBoxLayout(self)
        across.setContentsMargins(0, 7, 0, 7)
        across.setSpacing(18)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.name, self.note = label(name), label(note, "note")
        words.addWidget(self.name)
        words.addWidget(self.note)
        self.note.setVisible(bool(note))
        across.addLayout(words, 1)
        self.control = control
        if control is not None:
            across.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        if isinstance(control, Switch):
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if isinstance(self.control, Switch) and self.control.isEnabled() and self.rect().contains(e.position().toPoint()):
            self.control.click()


class Steps(QWidget):
    """The strictness levels on a line, from least to most."""
    picked = Signal(object)

    def __init__(self, values: list, names: list):
        super().__init__()
        self.values, self.names, self.at = values, names, 0
        self.setMinimumHeight(66)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Strictness")

    def show_value(self, value) -> None:
        if value in self.values and self.values.index(value) != self.at:
            self.at = self.values.index(value)
            self.update()

    def _x(self, i: int) -> float:
        return self.width() * (i + 0.5) / len(self.values)

    def mousePressEvent(self, e) -> None:  # noqa: N802
        i = min(len(self.values) - 1, max(0, int(e.position().x() * len(self.values) / self.width())))
        self.picked.emit(self.values[i])

    def keyPressEvent(self, e) -> None:  # noqa: N802
        i = self.at + {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(e.key(), 0)
        if i == self.at:
            return super().keyPressEvent(e)
        if 0 <= i < len(self.values):
            self.picked.emit(self.values[i])

    def paintEvent(self, _) -> None:  # noqa: N802
        p, y = _painter(self), 18
        if not self.isEnabled():
            p.setOpacity(0.45)
        p.setPen(QPen(QColor("#443c50"), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(self._x(0), y), QPointF(self._x(len(self.values) - 1), y))
        p.setPen(QPen(QColor(RED), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(self._x(0), y), QPointF(self._x(self.at), y))
        for i, name in enumerate(self.names):
            here = i == self.at
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(RED if i <= self.at else "#443c50"))
            p.drawEllipse(QPointF(self._x(i), y), 11 if here else 6, 11 if here else 6)
            if here:
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(QPointF(self._x(i), y), 4.5, 4.5)
                if self.hasFocus():
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor(TEXT), 1.5))
                    p.drawEllipse(QPointF(self._x(i), y), 14, 14)
            p.setPen(QColor(TEXT if here else DIM))
            p.setFont(_font(13, QFont.Weight.DemiBold if here else QFont.Weight.Normal))
            wide = self.width() / len(self.values)
            p.drawText(QRectF(self._x(i) - wide / 2, 38, wide, 22), Qt.AlignmentFlag.AlignCenter, name)


class Swatch(QAbstractButton):
    def __init__(self, name: str, rgb: tuple):
        super().__init__()
        self.rgb = rgb
        self.setCheckable(True)
        self.setToolTip(name)
        self.setAccessibleName(name)
        self.setFixedSize(34, 34)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _) -> None:  # noqa: N802
        p = _painter(self)
        if not self.isEnabled():
            p.setOpacity(0.4)
        if self.isChecked() or self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(RED if self.isChecked() else DIM), 2))
            p.drawEllipse(QRectF(2, 2, 30, 30))
        p.setPen(QPen(QColor("#5d5469"), 1))
        p.setBrush(QColor(*self.rgb))
        p.drawEllipse(QRectF(6, 6, 22, 22))


class Tile(QAbstractButton):
    """A style: its picture, which moves while the mouse is on it or it's the one in use."""

    def __init__(self, style: str, look):
        super().__init__()
        self.style_, self.look = style, look
        self.name, self.what = in_two(config.STYLES[style])
        self.setCheckable(True)
        self.setAccessibleName(f"{self.name}. {self.what}")
        self.setToolTip(self.what)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMouseTracking(True)
        self.setMinimumWidth(130)
        self._pic, self._key, self._preview, self.drawn = None, None, previews.Preview(), None

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(150, 118)

    def wants(self) -> tuple:
        """What its picture depends on; drawn: what that was when it was last drawn."""
        o = self.look()
        return o["intensity"], o["color"], o["strength"], o["label_text"]

    def moves(self) -> bool:
        return self.style_ in previews.MOVES and self.isEnabled() and (self.underMouse() or self.isChecked())

    def paintEvent(self, _) -> None:  # noqa: N802
        k = self.devicePixelRatioF()
        w, h = max(8, int(self.width() * k)), int((self.height() - 28) * k)
        o, self.drawn = self.look(), self.wants()
        key = (w, h, *self.drawn)
        if key != self._key or self.moves():
            at = self.mapFromGlobal(self.cursor().pos()) if self.underMouse() else None
            t = time.perf_counter() if self.moves() else 4.2
            look = dict(o, style=self.style_, pulse_from=None)
            pic = _cover(self._preview, look, w, h, (0, 0, w, h), t, at and (at.x() * k, at.y() * k))
            self._pic, self._key = _image(np.ascontiguousarray(pic)), key
        p = _painter(self)
        if not self.isEnabled():
            p.setOpacity(0.45)
        area = QRectF(2, 2, self.width() - 4, self.height() - 32)
        path = QPainterPath()
        path.addRoundedRect(area, 10, 10)
        p.save()
        p.setClipPath(path)
        p.drawImage(area, self._pic)
        if self.style_ == "label":
            _words(p, area, o.get("label_text") or "CENSORED", 15)
        p.restore()
        on = self.isChecked()
        p.setPen(QPen(QColor(RED if on else TEXT if self.hasFocus() else DIM if self.underMouse() else LINE), 2.5 if on else 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.setPen(QColor(TEXT if on or self.underMouse() else DIM))
        p.setFont(_font(13, QFont.Weight.DemiBold if on else QFont.Weight.Normal))
        p.drawText(QRectF(2, self.height() - 26, self.width() - 4, 22), Qt.AlignmentFlag.AlignCenter, self.name)


def _cover(preview: previews.Preview, look: dict, w: int, h: int, rect: tuple, t: float, mouse=None) -> np.ndarray:
    """The censor over rect of a w x h picture. Blocks, holes and slats are never finer than a few px, so on a censor this
    small most strengths would look the same. A still one is therefore drawn as large as on a real screen and shrunk; one that
    moves is drawn as it is (it's done 25 times a second), with its smallest block scaled down."""
    short = min(rect[2:])
    if look["style"] in previews.MOVES:
        look = dict(look, strength=max(2, round(look["strength"] * min(1.0, short / 360))))
        return preview.draw(previews.scene(w, h), rect, look, t, mouse)
    k = max(1, -(-400 // short))
    big = preview.draw(previews.scene(w * k, h * k), tuple(v * k for v in rect), look, t, None)
    return cv2.resize(big, tuple(rect[2:]), interpolation=cv2.INTER_AREA)


def _words(p: QPainter, area: QRectF, text: str, px: int) -> None:
    """Words in the middle, white with a dark rim, as on the censors."""
    f = _font(px, QFont.Weight.Bold)
    while px > 7 and QFontMetrics(f).horizontalAdvance(text) > area.width() * 0.86:
        px -= 1
        f.setPixelSize(px)
    path = QPainterPath()
    m = QFontMetrics(f)
    path.addText(area.center().x() - m.horizontalAdvance(text) / 2, area.center().y() + m.ascent() / 2 - m.descent() / 2, f, text)
    p.strokePath(path, QPen(QColor(0, 0, 0, 190), max(2.0, px / 6), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.fillPath(path, QColor("#ffffff"))


class Stage(QWidget):
    """How a censor looks now, on the sunset. The mouse works on it like on a real one."""
    SIZES = {"normal": 1.0, "smaller": 0.94, "snug": 0.88, "tight": 0.82, "barely": 0.76}

    def __init__(self, look, height: int):
        super().__init__()
        self.look = look
        self.setMinimumSize(240, height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self._preview, self.drawn = previews.Preview(), None

    def wants(self) -> tuple:
        """What the picture depends on; drawn: what that was when it was last drawn."""
        o = self.look()
        return (*(o[k] for k in ("style", "intensity", "color", "strength", "shape", "box_size", "edge", "edge_width", "edge_color", "label_text")),
                effects.caption_line(o, time.perf_counter()))

    def moves(self) -> bool:
        o = self.look()
        return o["style"] in previews.MOVES or o["edge"] == "beat"

    def picture(self, w: int, h: int, t: float, mouse=None) -> tuple[np.ndarray, tuple]:
        """The picture with the censor on it, and where the censor is."""
        o, frame = self.look(), previews.scene(w, h)
        k = self.SIZES.get(o["box_size"], 1.0)
        bw, bh = int(min(w * 0.72, h * 1.9) * k) & ~1, int(h * 0.74 * k) & ~1
        x, y = (w - bw) // 2, (h - bh) // 2
        mask = np.zeros((h, w), np.uint8)
        mask[y:y + bh, x:x + bw] = previews.shape(o["shape"], bw, bh)
        under, wide = frame, o["edge_width"] * h / 300 + 1
        more = min(x, y, int(4 * wide)) if o["edge"] == "soft" else 0  # a soft edge is more of the censor, fading out
        cover = frame.copy()
        cover[y - more:y + bh + more, x - more:x + bw + more] = _cover(
            self._preview, o, w, h, (x - more, y - more, bw + 2 * more, bh + 2 * more), t, mouse)
        if o["edge"] in ("glow", "beat", "line"):
            grown = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * int(wide) + 1,) * 2))
            rim = grown if o["edge"] == "line" else cv2.GaussianBlur(grown, (0, 0), 1.6 * wide)
            strong = 0.45 + 0.55 * effects.beat(t, 1.2) if o["edge"] == "beat" else 1.0
            rim = (rim * strong).astype(np.uint8)
            under = _over(under, np.full_like(frame, effects.color_bgr(o["edge_color"])), rim)
        elif o["edge"] == "soft":
            mask = cv2.max(mask, cv2.GaussianBlur(mask, (0, 0), 1.6 * wide))
        return _over(under, cover, mask), (x, y, bw, bh)

    def paintEvent(self, _) -> None:  # noqa: N802
        k, o, t = self.devicePixelRatioF(), self.look(), time.perf_counter()
        self.drawn = self.wants()
        w, h = int(self.width() * k), int(self.height() * k)
        at = self.mapFromGlobal(self.cursor().pos()) if self.underMouse() else None
        pic, (x, y, bw, bh) = self.picture(w, h, t, at and (at.x() * k, at.y() * k))
        p = _painter(self)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 14, 14)
        p.setClipPath(path)
        p.drawImage(QRectF(self.rect()), _image(np.ascontiguousarray(pic)))
        text = effects.caption_line(o, t) or (o["label_text"] or "CENSORED" if o["style"] == "label" else "")
        if text:
            _words(p, QRectF(x / k, y / k, bw / k, bh / k), text, 26)


def _over(under: np.ndarray, top: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    a = alpha.astype(np.float32) / 255
    return cv2.blendLinear(np.ascontiguousarray(top), np.ascontiguousarray(under), a, 1 - a)


class Dot(QWidget):
    """The red dot, big. While it's watching, rings go out from it."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(92, 92)
        self.color, self.alive = QColor(RED), False

    def paintEvent(self, _) -> None:  # noqa: N802
        p, t = _painter(self), time.perf_counter()
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(2 if self.alive else 0):
            k = (t / 2.8 + i / 2) % 1
            c = QColor(self.color)
            c.setAlphaF(0.34 * (1 - k))
            p.setBrush(c)
            p.drawEllipse(QPointF(46, 46), 22 + 22 * k, 22 + 22 * k)
        p.setBrush(self.color)
        p.setPen(QPen(QColor("#ffffff"), 2.5))
        p.drawEllipse(QPointF(46, 46), 21, 21)


class Ladder(QWidget):
    """The five strengths of a treat, lit up to the strongest you can get, and your level."""

    def __init__(self, count: int = 5, colors=TREATS):
        super().__init__()
        self.lit, self.count, self.colors = 0, count, colors
        self.setFixedHeight(14)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_lit(self, n: int) -> None:
        if n != self.lit:
            self.lit = n
            self.update()

    def paintEvent(self, _) -> None:  # noqa: N802
        p, w = _painter(self), (self.width() - 6 * (self.count - 1)) / self.count
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(self.count):
            p.setBrush(QColor(self.colors[i] if i < self.lit else "#3a3345"))
            p.drawRoundedRect(QRectF(i * (w + 6), 3, w, 8), 4, 4)


class Screens(QWidget):
    """The monitors as they stand; click one to watch only that one."""
    picked = Signal(object)

    def __init__(self, monitors: list):
        super().__init__()
        self.monitors, self.watched = monitors, set()
        self.setFixedHeight(230)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Screens to scan")

    def _rects(self) -> list[QRectF]:
        m = self.monitors
        if not m:
            return []
        x0, y0 = min(a["left"] for a in m), min(a["top"] for a in m)
        x1, y1 = max(a["left"] + a["width"] for a in m), max(a["top"] + a["height"] for a in m)
        k = min((self.width() - 8) / (x1 - x0), (self.height() - 8) / (y1 - y0))
        ox, oy = (self.width() - k * (x1 - x0)) / 2, (self.height() - k * (y1 - y0)) / 2
        return [QRectF(ox + k * (a["left"] - x0) + 3, oy + k * (a["top"] - y0) + 3, k * a["width"] - 6, k * a["height"] - 6) for a in m]

    def set_watched(self, numbers: set) -> None:
        if numbers != self.watched:
            self.watched = numbers
            self.update()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        for n, r in enumerate(self._rects(), start=1):
            if r.contains(e.position()):
                self.picked.emit(n)

    def paintEvent(self, _) -> None:  # noqa: N802
        p = _painter(self)
        if not self.isEnabled():
            p.setOpacity(0.5)
        for n, (r, m) in enumerate(zip(self._rects(), self.monitors), start=1):
            on = n in self.watched
            p.setBrush(QColor("#47202b" if on else RAISED))
            p.setPen(QPen(QColor(RED if on else "#4a4256"), 2))
            p.drawRoundedRect(r, 8, 8)
            p.setPen(QColor(TEXT if on else DIM))
            p.setFont(_font(24, QFont.Weight.DemiBold))
            p.drawText(r.adjusted(0, -16, 0, -16), Qt.AlignmentFlag.AlignCenter, str(n))
            p.setFont(_font(12))
            p.drawText(r.adjusted(0, 24, 0, 24), Qt.AlignmentFlag.AlignCenter,
                       f"{m['width']} x {m['height']}" + ("\nmain screen" if m.get("is_primary") else ""))


class Nav(QAbstractButton):
    def __init__(self, icon: str, name: str):
        super().__init__()
        self.icon_, self.name = icon, name
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setAccessibleName(name)
        self.setFixedHeight(42)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, _) -> None:  # noqa: N802
        p, on = _painter(self), self.isChecked()
        if on or self.underMouse() or self.hasFocus():
            p.setPen(QPen(QColor(DIM), 1) if self.hasFocus() and not on else Qt.PenStyle.NoPen)
            p.setBrush(QColor(RAISED if on else "#19161f"))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        p.setPen(QColor(RED if on else DIM))
        p.setFont(_font(17, faces=ICONS))
        p.drawText(QRectF(10, 0, 28, self.height()), Qt.AlignmentFlag.AlignCenter, self.icon_)
        p.setPen(QColor(TEXT if on else DIM))
        p.setFont(_font(14, QFont.Weight.DemiBold if on else QFont.Weight.Normal))
        p.drawText(QRectF(46, 0, self.width() - 50, self.height()), Qt.AlignmentFlag.AlignVCenter, self.name)


class Panel(QWidget):
    """app: what __main__ hands over: cfg, actions {name: QAction}, choices {(section, key): {value: QAction}},
    parts {part: QAction}, controller() -> who has locked the settings or None, workers(), state (paused, guard_active,
    test_mode), escalation(), teaser, monitors."""

    def __init__(self, app, icon: QIcon):
        super().__init__()
        self.app, self.cfg = app, app.cfg
        self.setObjectName("window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setWindowTitle("screen-censor")
        self.setWindowIcon(icon)
        self.setFont(_font(13))
        self.setStyleSheet(STYLE)
        self.resize(1060, 760)
        self.setMinimumSize(820, 540)
        self._syncs, self.moving = [], _moving()
        across = QHBoxLayout(self)
        across.setContentsMargins(0, 0, 0, 0)
        across.setSpacing(0)
        side = QWidget(objectName="side")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        side.setFixedWidth(212)
        self.side = QVBoxLayout(side)
        self.side.setContentsMargins(14, 20, 14, 16)
        self.side.setSpacing(4)
        name = label("screen-censor", "head")
        name.setContentsMargins(10, 0, 0, 14)
        self.side.addWidget(name)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        self.banner = label("", "banner")
        self.banner.hide()
        holder = QHBoxLayout()
        holder.setContentsMargins(30, 18, 30, 0)
        holder.addWidget(self.banner)
        right.addLayout(holder)
        self.pages, self.navs = QStackedWidget(), {}
        right.addWidget(self.pages, 1)
        across.addWidget(side)
        across.addLayout(right, 1)
        for key, icon_, title, build in (("home", "\ue80f", "Home", self._home), ("parts", "\ued1a", "What's hidden", self._parts),
                                         ("look", "\ue790", "Look", self._look), ("tease", "\ueb51", "Teasing", self._tease),
                                         ("safe", "\uea18", "Protection", self._safe), ("screens", "\ue7f4", "Screens and speed", self._screens),
                                         ("app", "\ue713", "App", self._app)):
            nav = Nav(icon_, title)
            nav.clicked.connect(lambda _=False, k=key: self.go(k))
            self.side.addWidget(nav)
            self.navs[key] = nav
            self._page(title)
            build()
            self.box.addStretch(1)
        self.side.addStretch(1)
        self.foot = label("", "note")
        self.foot.setContentsMargins(10, 0, 0, 0)
        self.side.addWidget(self.foot)
        self.pictures = [w for kind in (Stage, Tile) for w in self.findChildren(kind)]
        self.go("home")
        self._slow, self._fast = QTimer(self), QTimer(self)
        self._slow.setInterval(200)
        self._slow.timeout.connect(self.sync)
        self._fast.setInterval(40)
        self._fast.timeout.connect(self._animate)
        self.sync()

    # --- the window
    def open(self, page: str | None = None) -> None:
        if page:
            self.go(page)
        if not self.isVisible():
            screen = (QGuiApplication.screenAt(self.cursor().pos()) or QGuiApplication.primaryScreen()).availableGeometry()
            size = self.size().boundedTo(QSize(int(screen.width() * 0.94), int(screen.height() * 0.92)))
            self.resize(size)
            self.move(screen.center() - QRect(0, 0, size.width(), size.height()).center())
        self.sync()
        self.showNormal() if self.isMinimized() else self.show()
        self.raise_()
        self.activateWindow()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if QGuiApplication.platformName() == "windows":  # the title bar in the window's own colour
            for what, value in ((20, 1), (35, 0x18_11_14), (36, 0xF8_F0_F4)):  # dark mode; 0xBBGGRR: caption, its text
                ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(self.winId())), what, ctypes.byref(ctypes.c_int(value)), 4)
        self._slow.start()
        self._fast.start()

    def hideEvent(self, e) -> None:  # noqa: N802
        super().hideEvent(e)
        self._slow.stop()
        self._fast.stop()

    def changeEvent(self, e) -> None:  # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and hasattr(self, "_fast"):  # nothing to draw while it's minimized
            for t in (self._slow, self._fast):
                t.stop() if self.isMinimized() or not self.isVisible() else t.start()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        self.close() if e.key() == Qt.Key.Key_Escape else super().keyPressEvent(e)

    def go(self, page: str) -> None:
        self.pages.setCurrentIndex(list(self.navs).index(page))
        self.navs[page].setChecked(True)

    def _animate(self) -> None:
        page = self.pages.currentWidget()
        for kind in (Dot, Stage, Tile) if self.moving else (Stage, Tile):
            for w in page.findChildren(kind):
                if (w.alive if kind is Dot else w.moves()) and not w.visibleRegion().isEmpty():
                    w.update()

    # --- settings: each stands for actions of the tray menu
    def allowed(self) -> bool:
        return not self.app.controller()

    def sync(self) -> None:
        for each in self._syncs:
            each()
        for w in self.pictures:  # a still one isn't redrawn by itself
            if w.wants() != w.drawn:
                w.update()

    def _press(self, act, free: bool = False) -> None:
        if (free or self.allowed()) and act.isEnabled():
            act.trigger()
        self.sync()

    def toggle(self, act, name: str, note: str = "") -> Row:
        switch = Switch(name)
        switch.clicked.connect(lambda: self._press(act))

        def sync() -> None:
            switch.setChecked(act.isChecked())
            switch.setEnabled(self.allowed() and act.isEnabled())
        self._syncs.append(sync)
        return Row(name, note, switch)

    def button(self, act, text: str, main: bool = False, free: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setProperty("main", main)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: self._press(act, free))
        self._syncs.append(lambda: b.setEnabled((free or self.allowed()) and act.isEnabled()))
        return b

    def _choice(self, where: tuple, make, layout, note: QLabel | None = None, notes: dict | None = None) -> QWidget:
        """Buttons for one setting's values. make(value, text) -> a checkable button."""
        acts, holder, buttons = self.app.choices[where], QWidget(), {}
        layout.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(layout)
        for value, act in acts.items():
            buttons[value] = b = make(value, act.text())
            if b is None:
                del buttons[value]
                continue
            b.clicked.connect(lambda _=False, v=value: self._pick(where, v))
            layout.addWidget(b)

        def sync() -> None:
            now = config.chosen(self.cfg, *where)
            for value, b in buttons.items():
                b.setChecked(value == now)
                b.setEnabled(self.allowed())
            if note is not None:
                text = (notes or {}).get(now, in_two(acts[now].text())[1] if now in acts else "")
                note.setText(text)
                note.setVisible(bool(text))
        self._syncs.append(sync)
        return holder

    def _pick(self, where: tuple, value) -> None:
        act = self.app.choices[where].get(value)
        if act is not None and config.chosen(self.cfg, *where) != value:
            self._press(act)
        self.sync()

    def chips(self, where: tuple, names: dict | None = None, notes: dict | None = None, title: str = "", about: str = "") -> QWidget:
        """One setting: its name, a button for each value, and what the chosen one does."""
        def make(value, text):
            b = QPushButton((names or {}).get(value) or in_two(text)[0])
            b.setCheckable(True)
            b.setProperty("chip", True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            return b
        out = QWidget()
        down = QVBoxLayout(out)
        down.setContentsMargins(0, 8, 0, 8)
        down.setSpacing(7)
        if title:
            down.addWidget(label(title))
        if about:
            down.addWidget(label(about, "note"))
        note = label("", "note")
        down.addWidget(self._choice(where, make, Flow(7), note, notes))
        down.addWidget(note)
        return out

    def swatches(self, where: tuple, title: str) -> QWidget:
        def make(value, text):
            c = effects.color_bgr(value)
            return Swatch(text, (c[2], c[1], c[0]))
        out = QWidget()
        down = QVBoxLayout(out)
        down.setContentsMargins(0, 8, 0, 8)
        down.addWidget(label(title))
        down.addWidget(self._choice(where, make, Flow(3)))
        return out

    def own_style(self, part: str) -> Row:
        """A part's own style: a button that says which one, with a menu of them all."""
        where, b = ("part_styles", part), QPushButton()
        acts, menu = self.app.choices[where], QMenu(b)
        b.menu_, one = menu, {}
        for value, act in acts.items():
            one[value] = menu.addAction(in_two(act.text())[0])
            one[value].setCheckable(True)
            one[value].triggered.connect(lambda _=False, v=value: self._pick(where, v))
        dress_menu(menu)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: menu.popup(b.mapToGlobal(b.rect().bottomLeft())) if self.allowed() else None)

        def sync() -> None:
            now = config.chosen(self.cfg, *where)
            b.setText(in_two(acts[now].text())[0])
            b.setEnabled(self.allowed())
            for value, act in one.items():
                act.setChecked(value == now)
        self._syncs.append(sync)
        return Row(config.PARTS[part][0], "", b)

    # --- building blocks
    def _page(self, title: str) -> None:
        """A new page: self.box is what scrolls, self.top the title and what stays above it."""
        whole, page = QWidget(objectName="page"), QWidget(objectName="page")
        self.top = QVBoxLayout(whole)
        self.top.setContentsMargins(0, 22, 0, 0)
        self.top.setSpacing(12)
        head = label(title, "title")
        head.setContentsMargins(30, 0, 30, 0)
        self.top.addWidget(head)
        self.box = QVBoxLayout(page)
        self.box.setContentsMargins(30, 2, 30, 30)
        self.box.setSpacing(14)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        area.setWidget(page)
        self.top.addWidget(area, 1)
        self.pages.addWidget(whole)

    def card(self, title: str = "", *rows: QWidget, into=None) -> QVBoxLayout:
        frame = QFrame(objectName="card")
        down = QVBoxLayout(frame)
        down.setContentsMargins(20, 14, 20, 14)
        down.setSpacing(3)
        if title:
            head = label(title, "head")
            head.setContentsMargins(0, 2, 0, 5)
            down.addWidget(head)
        for r in rows:
            down.addWidget(r)
        (self.box if into is None else into).addWidget(frame)
        return down

    @staticmethod
    def _buttons() -> tuple[QWidget, Flow]:
        out, flow = QWidget(), Flow(9)
        down = QVBoxLayout(out)
        down.setContentsMargins(0, 9, 0, 4)
        down.addLayout(flow)
        return out, flow

    def strictness(self) -> list[QWidget]:
        where = ("nsfw", "strictness")
        steps = Steps(list(config.STRICTNESS), [k.replace("_", " ").capitalize() for k in config.STRICTNESS])
        steps.picked.connect(lambda v: self._pick(where, v))
        note = label("", "note")
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        def sync() -> None:
            now = self.cfg["nsfw"]["strictness"]
            steps.show_value(now)
            steps.setEnabled(self.allowed())
            text = config.STRICTNESS_INFO[now]
            note.setText("The same as the level before it, and also " + text[2:] if text.startswith("+") else text[:1].upper() + text[1:])
        self._syncs.append(sync)
        return [steps, note]

    # --- pages
    def _home(self) -> None:
        a = self.app.actions
        hero = self.card()
        across = QHBoxLayout()
        across.setSpacing(20)
        dot, big, small = Dot(), label("", "big"), label("", "note")
        words = QVBoxLayout()
        words.addStretch(1)
        words.addWidget(big)
        words.addWidget(small)
        words.addStretch(1)
        pause = self.button(a["pause"], "Pause", main=True)
        across.addWidget(dot)
        across.addLayout(words, 1)
        across.addWidget(pause, 0, Qt.AlignmentFlag.AlignVCenter)
        hero.addLayout(across)

        def sync() -> None:
            head, about, color, alive = self.what_now()
            big.setText(head)
            small.setText(about)
            pause.setText("Resume" if self.app.state["paused"] else "Pause")
            if (dot.color.name(), dot.alive) != (color, alive):
                dot.color, dot.alive = QColor(color), alive
                dot.update()
            who = self.app.controller()
            said = (f"\U0001f512  {who} is in control. You can look around, but you can't change anything until it lets go." if who else
                    "Test mode is on: harmless things, like clothes, are censored too." if self.app.state["test_mode"] else "")
            self.banner.setText(said)
            self.banner.setVisible(bool(said))
            self.foot.setText(head)
        self._syncs.append(sync)

        self.card("How strict", *self.strictness())
        grid = QGridLayout()
        grid.setSpacing(14)
        left, right = QVBoxLayout(), QVBoxLayout()
        look = self.card("How it looks now", Stage(self.now, 170), into=left)
        style = label("", "note")
        self._syncs.append(lambda: style.setText(f"{in_two(config.STYLES[self.cfg['overlay']['style']])[0]}, {self.cfg['overlay']['intensity']}"))
        more = QHBoxLayout()
        more.setContentsMargins(0, 9, 0, 2)
        more.addWidget(style, 1)
        change = QPushButton("Change the look")
        change.clicked.connect(lambda: self.go("look"))
        more.addWidget(change)
        look.addLayout(more)
        look.setStretch(1, 1)
        self.card("Quick switches",
                  self.toggle(a["tease"], "Tease me", "Dares, treats and punishments on the censors"),
                  self.toggle(a["strict"], "Strict mode", "Nothing shows before it's checked. Everything is a moment late."),
                  self.toggle(a["mute"], "Mute censored apps", "Their sound comes back when nothing's covered"),
                  self.toggle(a["test"], "Test mode", "Try it out safely: harmless things are censored too"), into=right).addStretch(1)
        grid.addLayout(left, 0, 0)
        grid.addLayout(right, 0, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.box.addLayout(grid)

    def now(self) -> dict:
        return config.worded(self.cfg, self.cfg["overlay"])

    def what_now(self) -> tuple[str, str, str, bool]:
        """What it's doing, in words: (headline, more, the dot's colour, watching)."""
        s, workers = self.app.state, self.app.workers()
        if s["paused"]:
            return "Paused", "Nothing is covered until you resume.", AMBER, False
        if s["guard_active"]:
            return "Gaming mode", "The graphics card is busy, so censoring is paused. Porn sites and media players are blocked meanwhile.", AMBER, False
        if not self.cfg["nsfw"]["enabled"]:
            return "Detection is off", "It's switched off in the settings file.", AMBER, False
        if not workers:
            return "Starting", "One moment.", AMBER, False
        if all(w.resting for w in workers):
            return "Resting", "Something on your allowlist fills the screen. It starts again when you leave it.", AMBER, False
        n = sum(len(w.shown) for w in workers)
        which = self.cfg["capture"]["monitor"]
        where = f"all {len(workers)} screens" if len(workers) > 1 else "your main screen" if which == 0 or workers[0].monitor.get("is_primary") else f"screen {workers[0].index}"
        about = "Nothing to cover right now." if not n else "Covering one thing right now." if n == 1 else f"Covering {n} things right now."
        looks = [w.pace for w in workers if w.pace]
        if looks:
            about += f" It looks {round(sum(p[0] for p in looks))} times a second, {round(sum(p[1] for p in looks) / len(looks))} ms each."
        if (self.app.escalation() or {}).get("active"):
            about += " It's stricter than usual, because something explicit is open."
        return f"Watching {where}", about, RED, True

    def _parts(self) -> None:
        self.card("How strict", *self.strictness())
        holder, flow = QWidget(), Flow(36, 250, 0)
        holder.setLayout(flow)
        for part, act in self.app.parts.items():
            flow.addWidget(self.toggle(act, act.text()))
        self.card("What to cover", label("The strictness decides which of these are on. Switch any of them yourself and it stays that way.", "note"), holder)
        a = self.app.actions
        self.card("Special cases",
                  self.toggle(a["belly"], "Never cover the belly", "It's cut out of the censors around it, too"),
                  self.toggle(a["butts"], "Clothed butts", "Jeans, leggings, shorts and skirts, whatever the strictness"),
                  self.chips(("overlay", "face_censor"), {"same": "Same style", "eye_bar": "Bar over the eyes"}, {"off": "Faces stay visible."}, "Faces",
                             "Hide them too, while something else on the screen is covered"))
        holder, flow = QWidget(), Flow(36, 250, 0)
        holder.setLayout(flow)
        for part in config.PARTS:
            flow.addWidget(self.own_style(part))
        self.card("A style for each part", label("Honeycomb on one, lace on another. The others look the way you chose under Look. A treat or a "
                                                 "punishment changes all of them.", "note"), holder)

    def _look(self) -> None:
        stage, hint, frame = Stage(self.now, 190), label("", "note"), QVBoxLayout()
        stage.setFixedHeight(190)
        frame.setContentsMargins(30, 0, 30, 0)
        frame.setSpacing(7)
        frame.addWidget(stage)
        frame.addWidget(hint)
        self._syncs.append(lambda: hint.setText("Move the mouse over it: this style answers to it." if self.now()["style"] in previews.MOUSE
                                                else in_two(config.STYLES[self.now()["style"]])[1]))
        self.top.insertLayout(1, frame)
        strong = [self.chips(("overlay", "intensity"), title="How strong", about="For the teases it decides how much shows through")]
        for title, about, styles in (("Covers everything", "", [s for s in config.STYLES if s not in config.TEASE]),
                                     ("Teases", "The picture partly shows through these", [s for s in config.STYLES if s in config.TEASE])):
            down = self.card(title)
            if about:
                down.addWidget(label(about, "note"))
                down.addSpacing(6)
            down.addWidget(self._choice(("overlay", "style"), lambda v, _t, s=styles: Tile(v, self.now) if v in s else None, Flow(12, 138)))
        window = self.chips(("overlay", "spotlight_motion"), {"track": "Tracks a part", "orbit": "Circles around"}, title="How the spotlight moves")
        down.addWidget(window)
        body = self.chips(("overlay", "body_model"), {"part": "Just the part"}, {"person": "The whole person, clothes included.", "object": "The tightest outline.",
                          "part": "Only the body part, if you have models for it.", "skin": "Goes by skin colour."}, "What the body shape follows")
        self._syncs.append(lambda: (window.setVisible(self.now()["style"] == "spotlight"), body.setVisible(self.now()["shape"] == "body")))
        self.card("Strength and shape", *strong,
                  self.chips(("overlay", "shape"), {"body": "Body", "exact": "Exact outline"}, {"rounded": "Curves around the area.", "box": "A plain box.",
                             "body": "Follows the body inside each area.", "exact": "Follows the outline of each part itself."}, "Shape"), body,
                  self.chips(("overlay", "box_size"), title="Size"))
        self.card("Colours and extras", self.swatches(("overlay", "color"), "Colour, for the styles that have one"),
                  self.chips(("overlay", "edge"), {"beat": "Heartbeat"}, title="Edge around the censor"),
                  self.swatches(("overlay", "edge_color"), "Edge colour"),
                  self.chips(("overlay", "caption"), title="Words on the censor"))
        a = self.app.actions
        self.card("More life", self.chips(("overlay", "transition"), {"surprise": "Surprise me"}, title="How it comes and goes",
                                          about="Everything is covered from the first moment, whichever you pick"),
                  self.toggle(a["jelly"], "Jelly", "Wobbles and stretches when what's under it moves fast"),
                  self.toggle(a["beat_sync"], "Beat sync", "Swells and lights up with the music or sound that's playing"),
                  self.toggle(a["damage"], "Chip it", "Click on it and a piece breaks off. It grows back, and never shows more than your strength allows"),
                  label("These need the graphics card's drawing.", "note"))

    def _tease(self) -> None:
        a, teaser = self.app.actions, self.app.teaser
        hero = self.card("", self.toggle(a["tease"], "Tease me", "The censors play with you: dares, treats, noes, punishments and surprises"))
        now, level = label("", "big"), Ladder(5, (PINK,) * 5)
        score, row, says = label("", "note"), label("", "note"), label("", "says")
        says.hide()
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 8, 0, 4)
        asks = []
        for text, say, main in (("Ask nicely", teaser.ask, True), ("Spin the wheel", teaser.spin, False)):
            b = QPushButton(text)
            b.setProperty("main", main)
            b.clicked.connect(lambda _=False, say=say: self._say(says, say))
            asks.append(b)
            buttons.addWidget(b)
        buttons.addWidget(says, 1)
        buttons.addStretch(1)
        for w in (now, level, score, row):
            hero.addWidget(w)
        hero.addLayout(buttons)
        ladder = Ladder()

        def sync() -> None:
            s = teaser.status()
            now.setText(s["task"].capitalize() if s["task"] else ACTS.get(s["act"], "Playing") if s["enabled"] else "Off")
            level.set_lit(s["level"] if s["enabled"] else 0)
            score.setText(f"Level {s['level']} of 5.  {s['treats']} treats, {s['jackpots']} jackpots, {s['denials']} noes.  "
                          f"Caught {s['caught']} times, punished {s['punished']} times.")
            perks = [PERKS[p] for p in s["perks"]]
            row.setText(f"Dares kept in a row: {s['streak']} (best {s['best_streak']}).  You have: {', '.join(perks) or 'no perks'}."
                        + (f"  The scene is {SCENES[s['scene'] - 1]}." if s["scene"] else ""))
            for b in asks:
                b.setEnabled(s["enabled"] and self.allowed())
            for w in (level, score, row):
                w.setVisible(s["enabled"])
            ladder.set_lit(tease._TOP[self.cfg["tease"]["show"]] + 1)
        self._syncs.append(sync)
        self.card("Treats", label("The highest strength you can get. Luck and patience decide the rest.", "note"), ladder,
                  self.chips(("tease", "show"), {"most": "Nearly all"}))
        self.card("The scene", self.toggle(a["tease_scene"], "Follow the scene", "Lighter than your own strength while it's calm, heavier when it gets intense. It tells you every time"),
                  self.chips(("tease", "uncover"), title="Leave a part bare", about="One censored part shows completely for a few seconds, then it's covered again"))
        self.card("Rules", self.chips(("tease", "mood"), title="Mood"), self.chips(("tease", "pace"), title="Pace"),
                  self.chips(("tease", "punish"), title="Punishments"),
                  self.toggle(a["tease_surprises"], "Surprises", "The wheel, touch or wait, red light, double or nothing, gifts and perks"),
                  self.toggle(a["tease_words"], "With words", "Lines and countdowns on the censors. Off: no words at all, also not those picked under Look"),
                  self.toggle(a["tease_mouse"], "Watch the mouse", "Reach for a censor and you're caught"))

    def _say(self, where: QLabel, say) -> None:
        if self.allowed():
            where.setText(say())
            where.show()
            QTimer.singleShot(6000, where.hide)

    def _safe(self) -> None:
        a = self.app.actions
        self.card("Strict mode", self.toggle(a["strict"], "Show only checked pictures", "Nothing can slip through before it's covered. The whole screen is a moment late."),
                  self.chips(("overlay", "strict_delay_ms"), title="How late"),
                  self.toggle(a["sound"], "Delay the sound as well", "So it stays with the picture"))
        self.card("When something explicit is open", self.toggle(a["escalate"], "Go to the highest strictness", "While a porn site or video is open, and a while after"),
                  self.toggle(a["auto_strict"], "Switch strict mode on"),
                  self.toggle(a["text"], "Also when NSFW words are on the screen", "It reads the screen every few seconds"))
        self.card("Elsewhere", self.toggle(a["mute"], "Mute censored apps", "Their sound comes back when nothing's covered"),
                  self.toggle(a["captures"], "Censor screenshots and recordings too"),
                  self.toggle(a["dog"], "Start again if it's closed", "Unless you use Quit"))

    def _screens(self) -> None:
        where = ("capture", "monitor")
        screens = Screens(self.app.monitors)
        screens.picked.connect(lambda n: self._pick(where, n))
        main = next((n for n, m in enumerate(self.app.monitors, 1) if m.get("is_primary")), 1)

        def sync() -> None:
            now = self.cfg["capture"]["monitor"]
            screens.set_watched(set(range(1, len(self.app.monitors) + 1)) if now == "all" else {main} if now == 0 else {now})
            screens.setEnabled(self.allowed())
        self._syncs.append(sync)
        names = {"all": "All of them", 0: "Main screen only", **{n: f"Only {n}" for n in range(1, len(self.app.monitors) + 1)}}
        self.card("Which screens it watches", label("Click one to watch only that one. The others aren't censored.", "note"), screens, self.chips(where, names, {}))
        a = self.app.actions
        self.card("Finding things", self.chips(("nsfw", "scan"), notes={
            "fast": "The least work for the graphics card. Misses very small things.", "balanced": "Finds things down to about 90 pixels.",
            "thorough": "Finds things down to about 70 pixels. The most work for the graphics card."}, title="How hard it looks"), self.chips(("nsfw", "model_name"), title="Detector"))
        self.card("Graphics card", self.toggle(a["gpu_drawing"], "Draw the censors on it", "Much faster, and some styles need it"),
                  self.toggle(a["gpu_ready"], "Keep it ready", "Reacts faster after a quiet moment, but uses more power"),
                  self.toggle(a["guard"], "Gaming mode", "When a game needs the card, censoring pauses, and porn sites and media players are blocked"))

    def _app(self) -> None:
        a = self.app.actions
        self.card("Starting", self.toggle(a["startup"], "Start with Windows"))
        files, flow = self._buttons()
        for name, text, free in (("settings", "Open the settings file", False), ("report", "Accountability report", True), ("log", "Open the log", True)):
            flow.addWidget(self.button(a[name], text, free=free))
        self.card("Files", label("The settings file has a few more settings than this window. Restart after changing it.", "note"), files)
        stop, flow = self._buttons()
        flow.addWidget(self.button(a["restart"], "Restart"))
        flow.addWidget(self.button(a["quit"], "Quit screen-censor"))
        self.card("Restart or quit", label("Nothing is censored after you quit, until you start it again.", "note"), stop)


SCENES = ("very calm", "calm", "about average", "intense", "very intense")  # the director's steps (tease.SCENES)
PERKS = {"pass": "a free pass", "short": "a short dare", "luck": "good luck"}
ACTS = {"away": "Waiting for something to cover", "hello": "Here we go", "build": "Building up", "dare": "A dare: hands off", "countdown": "Three, two, one",
        "treat": "A treat", "denied": "Not this time", "rest": "Catching your breath", "caught": "Caught!", "punish": "Punished", "wheel": "Round and round",
        "offer": "Touch, or wait?", "freeze": "Red light: don't move", "gamble": "Double or nothing?"}
