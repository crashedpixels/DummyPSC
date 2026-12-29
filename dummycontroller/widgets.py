"""What the app's window is made of: its colors and icons, the controller's picture, the battery chart and a row for each setting."""

from __future__ import annotations

from pathlib import Path
import time

from . import settings_menu

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)


# SteamOS's Vapor theme, with the crash logo's gold where Vapor is blue
BG, SIDE, PANEL, RAISED, LINE = "#151c23", "#1a212a", "#24272c", "#31363b", "#3b4045"
TEXT, MUTED, FAINT, GOLD, ON_GOLD = "#eff0f1", "#bdc3c7", "#98a1a9", "#f2c21b", "#1f1f26"
OK, WARN, BAD = "#8fbb57", "#d9954f", "#ec5f6c"

DARK_QSS = f"""
QMainWindow, QWidget {{ background-color: {BG}; color: {TEXT}; font-family: "Noto Sans", "Inter", sans-serif; font-size: 13px; }}
QLabel, QCheckBox, QSlider, QScrollArea, QWidget#Controls {{ background-color: transparent; }}
QWidget#Side {{ background-color: {SIDE}; }}
QWidget#Side QWidget {{ background-color: transparent; }}
QFrame#Card {{ background-color: {PANEL}; border: 1px solid {LINE}; border-radius: 6px; }}
QLabel#Brand {{ font-size: 15px; font-weight: 700; }}
QLabel#Title {{ font-size: 20px; font-weight: 700; }}
QLabel#Section {{ font-size: 14px; font-weight: 600; }}
QLabel#Muted {{ color: {FAINT}; font-size: 12px; }}
QLabel#StatValue {{ font-size: 26px; font-weight: 700; }}
QLabel#Count {{ font-size: 16px; font-weight: 600; }}
QLabel#Badge {{ background-color: {RAISED}; color: {MUTED}; border-radius: 3px; padding: 3px 9px; font-size: 12px; font-weight: 600; }}
QPushButton {{ background-color: {RAISED}; border: 1px solid {LINE}; border-radius: 4px; padding: 7px 14px; }}
QPushButton:hover, QPushButton:focus, QComboBox:hover, QComboBox:focus {{ border-color: {FAINT}; }}
QWidget#Side QPushButton {{ border: 0; border-left: 3px solid transparent; border-radius: 4px; padding: 9px 10px; text-align: left; color: {MUTED}; }}
QWidget#Side QPushButton:hover, QWidget#Side QPushButton:focus {{ background-color: {RAISED}; color: {TEXT}; }}
QWidget#Side QPushButton:checked {{ background-color: rgba(242, 194, 27, 38); border-left-color: {GOLD}; color: {TEXT}; font-weight: 600; }}
QComboBox {{ background-color: {BG}; border: 1px solid {LINE}; border-radius: 4px; padding: 6px 10px; }}
QComboBox QAbstractItemView {{ background-color: {PANEL}; border: 1px solid {LINE}; selection-background-color: #4b4321; selection-color: {TEXT}; }}
QSlider::groove:horizontal {{ background-color: {LINE}; height: 4px; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background-color: {GOLD}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background-color: {TEXT}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QSlider::handle:horizontal:focus {{ background-color: {GOLD}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {LINE}; border-radius: 5px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QFrame#Banner {{ background-color: #433527; border: 1px solid {WARN}; border-radius: 6px; }}
QFrame#Banner QLabel {{ color: #f0c08d; }}
QMenu {{ background-color: {PANEL}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; }}
QMenu::item:selected {{ background-color: #4b4321; }}
QMenu::item:disabled {{ color: {FAINT}; }}
QToolTip {{ background-color: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; }}
QTextEdit {{ background-color: {BG}; border: 1px solid {LINE}; border-radius: 4px; font-family: monospace; font-size: 12px; }}
"""

WEB = Path(__file__).parent / "web"  # its pictures are shared with the web page

# Line icons for the sidebar, on a 24 x 24 grid: lines through points, and circles
ICONS = {
    "Overview": ([[(4, 11), (12, 4), (20, 11), (20, 20), (4, 20), (4, 11)], [(10, 20), (10, 14), (14, 14), (14, 20)]], []),
    "Controller": ([[(6, 7), (18, 7), (21, 17), (18, 18), (15, 14), (9, 14), (6, 18), (3, 17), (6, 7)]], [(9, 10.5, 1), (15, 10.5, 1)]),
    "Light Bar": ([[(12, 2), (12, 4)], [(4.5, 5), (6, 6.5)], [(19.5, 5), (18, 6.5)], [(2, 12), (4, 12)], [(22, 12), (20, 12)], [(9.5, 18), (9.5, 21), (14.5, 21), (14.5, 18)]], [(12, 12, 5)]),
    "When You Stop Playing": ([[(12, 7), (12, 12), (15.5, 14)]], [(12, 12, 9)]),
    "Rumble, Triggers and Motion": ([[(3, 9), (3, 15)], [(6, 6), (6, 18)], [(21, 9), (21, 15)], [(18, 6), (18, 18)], [(9.5, 4), (14.5, 4), (14.5, 20), (9.5, 20), (9.5, 4)]], []),
    "Battery": ([[(2, 7), (19, 7), (19, 17), (2, 17), (2, 7)], [(22, 10), (22, 14)], [(6, 10), (6, 14)], [(10, 10), (10, 14)]], []),
    "Event Log": ([[(8, 6), (20, 6)], [(8, 12), (20, 12)], [(8, 18), (20, 18)]], [(4, 6, 0.6), (4, 12, 0.6), (4, 18, 0.6)]),
}


def line_icon(name: str) -> QIcon:
    icon = QIcon()
    lines, circles = ICONS[name]
    for color, state in ((MUTED, QIcon.State.Off), (GOLD, QIcon.State.On)):
        pixmap = QPixmap(48, 48)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(2, 2)
        p.setPen(QPen(QColor(color), 1.8, cap=Qt.PenCapStyle.RoundCap, join=Qt.PenJoinStyle.RoundJoin))
        for line in lines:
            p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in line]))
        for x, y, radius in circles:
            p.drawEllipse(QPointF(x, y), radius, radius)
        p.end()
        icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


class ControllerPicture(QWidget):
    """The controller, with its light in the color it has now."""

    def __init__(self) -> None:
        super().__init__()
        self._name, self._light = "", None
        self.show_controller(settings_menu.PLAIN_PICTURE, None)
        self.setObjectName("Controls")
        self.setMinimumSize(250, 170)

    def show_controller(self, name: str, light: str | None) -> None:
        if (name, light) == (self._name, self._light):
            return
        if name != self._name:
            self._picture, self._mask = QPixmap(str(WEB / f"{name}.png")), QPixmap(str(WEB / f"{name}_light.png"))
        self._name, self._light = name, light
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        size = self._picture.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        box = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2, size.width(), size.height())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        sharp = size * self.devicePixelRatioF()  # scaled here: the painter's own scaling leaves jagged edges
        smooth = (Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap(box, self._picture.scaled(sharp, *smooth), QRectF(0, 0, sharp.width(), sharp.height()))
        if self._light and not self._mask.isNull():
            light = self._mask.scaled(sharp, *smooth)
            tint = QPainter(light)
            tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            tint.fillRect(light.rect(), QColor(self._light))
            tint.end()
            p.drawPixmap(box, light, QRectF(light.rect()))


class BatteryChartWidget(QWidget):
    """Lightweight native QPainter battery-history sparkline (zero extra deps)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: list[int] = []
        self._history: list[dict] = []
        self._mouse_x: float | None = None
        self.setMinimumHeight(120)
        self.setMouseTracking(True)

    def set_history(self, history: list[dict]) -> None:
        self._points = [max(0, min(100, int(p["battery_pct"]))) for p in history]
        self._history = history
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._mouse_x = event.position().x()
        self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._mouse_x = None
        self.update()

    def point_text(self, i: int) -> str:
        """Such as "74% · 12 min ago"."""
        charging = " (charging)" if self._history[i].get("charging") else ""
        return f"{self._points[i]}%{charging} · {time_ago(time.time() - self._history[i]['ts'])}"

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        painter.fillRect(0, 0, w, h, QColor(BG))
        painter.setPen(QPen(QColor(LINE), 1))
        painter.drawRoundedRect(0, 0, w - 1, h - 1, 4, 4)

        # Horizontal 50% guide
        painter.setPen(QPen(QColor(LINE), 1, Qt.PenStyle.DashLine))
        painter.drawLine(10, h // 2, w - 10, h // 2)

        if len(self._points) < 2:
            painter.setPen(QColor(FAINT))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Collecting battery samples…")
            return

        pen = QPen(QColor(OK), 2.5)
        painter.setPen(pen)
        n = len(self._points)
        pad_x, pad_y = 12.0, 12.0
        usable_w = max(1.0, w - 2 * pad_x)
        usable_h = max(1.0, h - 2 * pad_y)
        pts = [
            QPointF(pad_x + (i / (n - 1)) * usable_w, (h - pad_y) - (val / 100.0) * usable_h)
            for i, val in enumerate(self._points)
        ]
        for i in range(len(pts) - 1):
            painter.drawLine(pts[i], pts[i + 1])

        if self._mouse_x is None:
            return
        i = max(0, min(n - 1, round((self._mouse_x - pad_x) / usable_w * (n - 1))))
        painter.setPen(QPen(QColor(FAINT), 1))
        painter.drawLine(QPointF(pts[i].x(), 1), QPointF(pts[i].x(), h - 2))
        painter.setPen(QPen(QColor(BG), 2))
        painter.setBrush(QColor(OK))
        painter.drawEllipse(pts[i], 5, 5)
        text = self.point_text(i)
        box_w, box_h = painter.fontMetrics().horizontalAdvance(text) + 16, painter.fontMetrics().height() + 8
        x = max(4.0, min(w - box_w - 4.0, pts[i].x() - box_w / 2))
        y = pts[i].y() - box_h - 10 if pts[i].y() > h / 2 else pts[i].y() + 10  # never over the point
        painter.setPen(QPen(QColor(LINE), 1))
        painter.setBrush(QColor(RAISED))
        painter.drawRoundedRect(QRectF(x, y, box_w, box_h), 5, 5)
        painter.setPen(QColor(TEXT))
        painter.drawText(QRectF(x, y, box_w, box_h), Qt.AlignmentFlag.AlignCenter, text)


def time_ago(seconds: float) -> str:
    minutes = int(max(0, seconds) // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 24 * 60:
        return f"{minutes // 60} h {minutes % 60} min ago"
    days = minutes // (24 * 60)
    return f"{days} day{'s' if days > 1 else ''} ago"


def time_left(seconds: float) -> str:
    return f"{round(seconds / 60)} min" if seconds >= 90 else f"{round(seconds)} s"


def app_icon(battery_pct: int | None = None, charging: bool = False) -> QIcon:
    """The crash-test marker, with a battery over it if there's a level to show. Drawn here, so it looks the same with any icon theme."""
    pixmap = QPixmap(256, 256)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#111214"))
    p.drawRoundedRect(QRectF(0, 0, 256, 256), 52, 52)
    p.setBrush(QColor("#f2c21b"))
    p.drawEllipse(QRectF(26, 26, 204, 204))
    p.setBrush(QColor("#111214"))
    for quarter in (90, 270):  # top left and bottom right
        p.drawPie(QRectF(36, 36, 184, 184), quarter * 16, 90 * 16)
    if battery_pct is not None:  # big enough to read at the size of a tray icon
        p.setBrush(QColor("#111214"))
        p.drawRoundedRect(QRectF(0, 124, 256, 132), 34, 34)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(12, 136, 212, 108), 24, 24)
        p.drawRoundedRect(QRectF(220, 168, 26, 44), 8, 8)
        p.setBrush(QColor("#111214"))
        p.drawRoundedRect(QRectF(28, 152, 180, 76), 10, 10)
        p.setBrush(QColor(OK if charging or battery_pct > 40 else WARN if battery_pct > 15 else BAD))
        p.drawRoundedRect(QRectF(34, 158, max(14.0, 168 * battery_pct / 100), 64), 6, 6)
        if charging:
            p.setPen(QPen(QColor("#111214"), 10, join=Qt.PenJoinStyle.RoundJoin))
            p.setBrush(QColor("#ffffff"))
            p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in ((132, 142), (82, 200), (114, 200), (104, 238), (154, 180), (122, 180))]))
    p.end()
    return QIcon(pixmap)


class Switch(QCheckBox):
    """A check box that shows as a switch: the style sheet's own can't be told from nothing while it's off."""

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(36, 20)

    minimumSizeHint = sizeHint  # noqa: N815

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(1, self.height() / 2 - 9, 34, 18)
        p.setPen(QPen(QColor(TEXT if self.hasFocus() else GOLD if self.isChecked() else FAINT), 1))
        p.setBrush(QColor(GOLD if self.isChecked() else BG))
        p.drawRoundedRect(body, 9, 9)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ON_GOLD if self.isChecked() else MUTED))
        p.drawEllipse(QPointF(body.right() - 9 if self.isChecked() else body.left() + 9, body.center().y()), 6, 6)


class SettingRow(QWidget):
    """A setting's name and hint, with its control on the right."""

    def __init__(self, setting: settings_menu.Setting, change) -> None:
        super().__init__()
        self.setting = setting
        self.setObjectName("Controls")
        self._change = lambda value: change({setting.key: value})
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 6, 0, 6)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.addWidget(QLabel(setting.label))
        if setting.hint:
            hint = QLabel(setting.hint)
            hint.setObjectName("Muted")
            hint.setWordWrap(True)
            words.addWidget(hint)
        lay.addLayout(words, stretch=1)
        self._color = "#0000ff"  # what ticking the box of an optional color starts with
        getattr(self, f"_build_{setting.kind}")(lay)

    def _build_switch(self, lay: QHBoxLayout) -> None:
        self.box = Switch()
        self.box.setAccessibleName(self.setting.label)
        self.box.clicked.connect(lambda on: self._change(on != self.setting.invert))
        lay.addWidget(self.box)

    def _show_switch(self, value, _status: dict) -> None:
        self.box.setChecked(bool(value) != self.setting.invert)

    def _build_choice(self, lay: QHBoxLayout) -> None:
        self.menu = QComboBox()
        self.menu.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.menu.setAccessibleName(self.setting.label)
        self._fill([(label, key) for key, label in self.setting.choices])
        self.menu.activated.connect(lambda i: self._change(self.menu.itemData(i)))
        lay.addWidget(self.menu)

    def _fill(self, choices: list[tuple[str, str]]) -> None:
        self._choices = choices
        self.menu.clear()
        for label, key in choices:
            self.menu.addItem(label, key)

    def _show_choice(self, value, _status: dict) -> None:
        if not self.menu.view().isVisible():
            self.menu.setCurrentIndex(self.menu.findData(value))

    _build_device = _build_choice

    def _show_device(self, value, status: dict) -> None:
        devices = (status.get("rgb") or {}).get("devices") or []
        choices = [("The First One", "")] + [(name, name) for name in dict.fromkeys(devices + ([value] if value else []))]
        if choices != self._choices and not self.menu.view().isVisible():
            self._fill(choices)
        self._show_choice(value, status)

    def _build_color(self, lay: QHBoxLayout) -> None:
        self.box = Switch()
        self.box.setAccessibleName(self.setting.label)
        self.box.setVisible(self.setting.optional)
        self.box.clicked.connect(lambda on: self._change(self._color if on else ""))
        self.swatch = QPushButton()
        self.swatch.setFixedSize(72, 26)
        self.swatch.setAccessibleName(f"Choose: {self.setting.label}")
        self.swatch.clicked.connect(self._pick)
        lay.addWidget(self.box)
        lay.addWidget(self.swatch)

    def _pick(self) -> None:
        color = QColorDialog.getColor(QColor(self._color), self.window(), self.setting.label)
        if color.isValid():
            self._change(color.name())

    def _show_color(self, value, _status: dict) -> None:
        self._color = value or self._color
        self.box.setChecked(bool(value))
        border = TEXT if value else LINE
        self.swatch.setStyleSheet(f"background-color: {self._color}; border: 1px solid {border}; padding: 0;")

    def _build_slider(self, lay: QHBoxLayout) -> None:
        st = self.setting
        self.value = QLabel("—")
        self.value.setMinimumWidth(84)
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName(st.label)
        self.slider.setFixedWidth(150)
        self.slider.setRange(round(st.low / st.step), round(st.high / st.step))
        self.slider.valueChanged.connect(lambda _v: self.value.setText(settings_menu.show_value(st, self._slid())))
        self.slider.sliderReleased.connect(self._send_slider)
        # Keys and clicks beside the handle; while it's dragged, only the release counts
        self.slider.actionTriggered.connect(lambda _a: None if self.slider.isSliderDown() else QTimer.singleShot(0, self._send_slider))
        lay.addWidget(self.slider)
        lay.addWidget(self.value)

    def _slid(self) -> float:
        return round(self.slider.value() * self.setting.step, 2) if self.setting.step < 1 else int(self.slider.value() * self.setting.step)

    def _send_slider(self) -> None:
        self._change(self._slid())

    def _show_slider(self, value, _status: dict) -> None:
        if not self.slider.isSliderDown():
            self.slider.setValue(round(value / self.setting.step))
            self.value.setText(settings_menu.show_value(self.setting, value))  # it can be between two steps

    def show_value(self, status: dict) -> None:
        getattr(self, f"_show_{self.setting.kind}")(status["config"][self.setting.key], status)
