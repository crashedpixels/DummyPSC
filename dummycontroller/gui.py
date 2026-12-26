"""Native desktop GUI for DummyController (PyQt6 — ideal for CachyOS / Arch KDE Plasma)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib

from . import __version__, appimage, from_psctrl, settings_menu
from .daemon import load_config_file
from .power import _host_env
from .service import CONFIG_PATH, OwnedDaemon, stop_process

from PyQt6.QtCore import QPointF, QProcess, QProcessEnvironment, QRectF, QSize, QSocketNotifier, Qt, QTimer
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSlider,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


DARK_QSS = """
QMainWindow, QWidget {
    background-color: #0f1117;
    color: #eef1f7;
    font-family: "Noto Sans", "Inter", sans-serif;
    font-size: 13px;
}
QLabel, QCheckBox, QSlider, QScrollArea, QWidget#Controls {
    background-color: transparent;
}
QFrame#Card {
    background-color: #181b24;
    border: 1px solid #2a2f3e;
    border-radius: 10px;
}
QLabel#Title {
    font-size: 18px;
    font-weight: 700;
}
QLabel#Muted {
    color: #8b93a7;
    font-size: 12px;
}
QLabel#StatValue {
    font-size: 20px;
    font-weight: 700;
}
QPushButton {
    background-color: #232836;
    border: 1px solid #2a2f3e;
    border-radius: 7px;
    padding: 8px 14px;
    font-weight: 600;
}
QComboBox {
    background-color: #232836;
    border: 1px solid #2a2f3e;
    border-radius: 7px;
    padding: 5px 10px;
}
QComboBox QAbstractItemView {
    background-color: #181b24;
    selection-background-color: #1e3a5f;
}
QPushButton:hover {
    background-color: #2b3244;
}
QLabel#Section {
    font-size: 14px;
    font-weight: 700;
    margin-top: 12px;
}
QSlider::groove:horizontal {
    background-color: #2a2f3e;
    height: 4px;
    border-radius: 2px;
}
QSlider::sub-page:horizontal {
    background-color: #3b82f6;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background-color: #eef1f7;
    width: 14px;
    margin: -5px 0;
    border-radius: 7px;
}
QFrame#Banner {
    background-color: #2d2410;
    border: 1px solid #f59e0b;
    border-radius: 10px;
}
QPushButton#Danger {
    background-color: #3b1d24;
    border-color: #ef4444;
    color: #fca5a5;
}
QTextEdit {
    background-color: #10131a;
    border: 1px solid #2a2f3e;
    border-radius: 8px;
    font-family: monospace;
    font-size: 11px;
}
"""


AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "dummycontroller-gui.desktop"


class ApiClient:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    @staticmethod
    @contextmanager
    def _open(req, timeout: float):
        """Report every transport failure as URLError.

        Timeouts and dropped connections can surface as other exception types, and
        an uncaught exception in a Qt slot aborts the whole GUI.
        """
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                yield resp
        except urllib.error.URLError:
            raise
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise urllib.error.URLError(exc) from exc

    def get_status(self) -> dict:
        with self._open(f"{self.base_url}/api/status", timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_battery(self, limit: int = 120) -> dict:
        with self._open(f"{self.base_url}/api/battery?limit={limit}", timeout=2) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def post(self, path: str, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        # BlueZ disconnect may try two helpers with a 5s timeout each
        with self._open(req, timeout=12) as resp:
            return json.loads(resp.read().decode("utf-8"))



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
        painter.fillRect(0, 0, w, h, QColor("#10131a"))
        painter.setPen(QPen(QColor("#2a2f3e"), 1))
        painter.drawRoundedRect(0, 0, w - 1, h - 1, 8, 8)

        # Horizontal 50% guide
        painter.setPen(QPen(QColor("#1f2432"), 1, Qt.PenStyle.DashLine))
        painter.drawLine(10, h // 2, w - 10, h // 2)

        if len(self._points) < 2:
            painter.setPen(QColor("#8b93a7"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Collecting battery samples…")
            return

        pen = QPen(QColor("#10b981"), 2.5)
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
        painter.setPen(QPen(QColor("#4b5368"), 1))
        painter.drawLine(QPointF(pts[i].x(), 1), QPointF(pts[i].x(), h - 2))
        painter.setPen(QPen(QColor("#10131a"), 2))
        painter.setBrush(QColor("#10b981"))
        painter.drawEllipse(pts[i], 5, 5)
        text = self.point_text(i)
        box_w, box_h = painter.fontMetrics().horizontalAdvance(text) + 16, painter.fontMetrics().height() + 8
        x = max(4.0, min(w - box_w - 4.0, pts[i].x() - box_w / 2))
        y = pts[i].y() - box_h - 10 if pts[i].y() > h / 2 else pts[i].y() + 10  # never over the point
        painter.setPen(QPen(QColor("#3a4157"), 1))
        painter.setBrush(QColor("#222736"))
        painter.drawRoundedRect(QRectF(x, y, box_w, box_h), 5, 5)
        painter.setPen(QColor("#eef1f7"))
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
        p.setBrush(QColor("#22c55e" if charging or battery_pct > 40 else "#f59e0b" if battery_pct > 15 else "#ef4444"))
        p.drawRoundedRect(QRectF(34, 158, max(14.0, 168 * battery_pct / 100), 64), 6, 6)
        if charging:
            p.setPen(QPen(QColor("#111214"), 10, join=Qt.PenJoinStyle.RoundJoin))
            p.setBrush(QColor("#ffffff"))
            p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in ((132, 142), (82, 200), (114, 200), (104, 238), (154, 180), (122, 180))]))
    p.end()
    return QIcon(pixmap)


def taskbar_badge(battery_pct: int | None) -> None:
    """The level as a number on the taskbar button. KDE and some docks show it; others ignore the signal."""
    signal = QDBusMessage.createSignal("/com/github/crashedpixels/DummyController", "com.canonical.Unity.LauncherEntry", "Update")
    signal.setArguments(["application://dummycontroller-gui.desktop", {"count": battery_pct or 0, "count-visible": battery_pct is not None}])
    QDBusConnection.sessionBus().send(signal)


class SingleInstance:
    """Lets a second launch bring up the running window instead of opening another."""

    def __init__(self, name: str) -> None:
        self._path = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/dummycontroller-{os.getuid()}") / f"{name}.sock"
        self._listener: socket.socket | None = None
        self._notifier: QSocketNotifier | None = None

    def show_running(self) -> bool:
        """Bring up the running window. An app of another version is closed instead."""
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as s:
            s.settimeout(5.0)  # the window may be waiting for the daemon
            try:
                s.connect(str(self._path))
                # Wayland only lets us take focus with the token our launcher was given
                s.send(b"show " + os.environ.get("XDG_ACTIVATION_TOKEN", "").encode())
                same = s.recv(64).decode("utf-8", "replace") == f"ok {__version__}"
                pid = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            except OSError:
                return False
        if not same:
            stop_process(pid, timeout=10.0)
        return same

    @staticmethod
    def close_psctrl() -> None:
        """Close this app from when it was called psctrl: only one of them can have the controller."""
        old = SingleInstance("psctrl-gui")
        if not os.environ.get("XDG_RUNTIME_DIR"):
            old._path = Path(f"/tmp/psctrl-{os.getuid()}/psctrl-gui.sock")
        old.show_running()

    def listen(self, on_show) -> None:
        try:
            self._path.parent.mkdir(mode=0o700, exist_ok=True)
            self._path.unlink(missing_ok=True)
            self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self._listener.bind(str(self._path))
            self._listener.listen()
        except OSError:
            return  # only means a second launch opens a second window

        def accept() -> None:
            try:
                conn, _ = self._listener.accept()
                with conn:
                    conn.settimeout(1.0)
                    token = conn.recv(512).decode("utf-8", "replace").removeprefix("show").strip()
                    conn.send(f"ok {__version__}".encode())
            except OSError:
                return
            if token:
                os.environ["XDG_ACTIVATION_TOKEN"] = token
            on_show()

        self._notifier = QSocketNotifier(self._listener.fileno(), QSocketNotifier.Type.Read)
        self._notifier.activated.connect(accept)

    def close(self) -> None:
        if self._listener:
            self._listener.close()
            self._path.unlink(missing_ok=True)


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
        p.setPen(QPen(QColor("#93c5fd" if self.hasFocus() else "#3b82f6" if self.isChecked() else "#4a5268"), 1))
        p.setBrush(QColor("#3b82f6" if self.isChecked() else "#232836"))
        p.drawRoundedRect(body, 9, 9)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#eef1f7" if self.isChecked() else "#8b93a7"))
        p.drawEllipse(QPointF(body.right() - 9 if self.isChecked() else body.left() + 9, body.center().y()), 6, 6)


class SettingRow(QWidget):
    """A setting's name and hint, with its control on the right."""

    def __init__(self, setting: settings_menu.Setting, change) -> None:
        super().__init__()
        self.setting = setting
        self.setObjectName("Controls")
        self._change = lambda value: change({setting.key: value})
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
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
        border = "#eef1f7" if value else "#2a2f3e"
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


class ControllerWindow(QMainWindow):
    def __init__(self, base_url: str, daemon: OwnedDaemon | None = None) -> None:
        super().__init__()
        self._daemon = daemon
        self._started = time.monotonic()
        self.api = ApiClient(base_url)
        self._syncing = False
        self._quitting = False
        self.setWindowTitle("DummyController")
        self.resize(960, 800)
        self._build_ui()
        self._build_tray()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

    def _setup_banner(self) -> QFrame:
        self.banner = QFrame()
        self.banner.setObjectName("Banner")
        lay = QHBoxLayout(self.banner)
        lay.setContentsMargins(14, 10, 14, 10)
        self.lbl_setup = QLabel()
        self.lbl_setup.setWordWrap(True)
        self.lbl_setup.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_setup = QPushButton("Set Up")
        self.btn_setup.clicked.connect(self._run_setup)
        lay.addWidget(self.lbl_setup, stretch=1)
        lay.addWidget(self.btn_setup)
        self._setup: QProcess | None = None
        self._check_setup()
        return self.banner

    def _check_setup(self) -> None:
        share = appimage.share_dir() if self._daemon else None
        self._system_ready = share is None or appimage.system_ready(share)
        needed = not self._system_ready or (share is not None and not appimage.app_ready())
        self.lbl_setup.setText(
            "Add this version of DummyController to your app menu."
            if self._system_ready
            else "DummyController needs to be set up on this computer, or updated, to hide the real controller from Steam. "
            "Your desktop will ask for your password."
        )
        self.banner.setVisible(needed)

    def _run_setup(self) -> None:
        share = appimage.share_dir()
        if not share or self._setup:
            return
        env = QProcessEnvironment()
        for key, value in {
            **_host_env(),
            "DUMMYCONTROLLER_ELEVATE": "pkexec",
            "DUMMYCONTROLLER_SKIP_ROOT": "1" if self._system_ready else "",
        }.items():
            env.insert(key, value)
        self.btn_setup.setEnabled(False)
        self.lbl_setup.setText("Setting up…")
        self._setup = QProcess(self)
        self._setup.setProcessEnvironment(env)
        self._setup.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._setup.finished.connect(self._setup_done)
        self._setup.errorOccurred.connect(
            lambda error: self._setup_done(-1) if error == QProcess.ProcessError.FailedToStart else None
        )
        self._setup.start("bash", [str(share / "setup.sh")])

    def _setup_done(self, code: int, _status=None) -> None:
        output = bytes(self._setup.readAll()).decode("utf-8", "replace").strip()
        self._setup.deleteLater()
        self._setup = None
        self.btn_setup.setEnabled(True)
        restart = not self._system_ready
        self._check_setup()
        if code == 126:  # pkexec: the password window was closed
            self.lbl_setup.setText("Setup was cancelled. Nothing changed on the system.")
        elif code != 0:
            lines = [line for line in output.splitlines() if line and not line.startswith("==>")]
            details = "\n".join(lines[-3:]) or f"exit code {code}"
            self.lbl_setup.setText(
                f"Setup did not finish: {details}\nYou can also run it in a terminal:  \"{os.environ.get('APPIMAGE')}\" setup"
            )
        else:
            if AUTOSTART.exists():
                self._set_autostart(True)  # with the copy in the app menu, not the download
        if code == 0 and restart:
            self._daemon.restart()  # it hides the controller when it starts

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        self._shown_battery: tuple | None = None
        menu = QMenu(self)
        menu.addAction("Open DummyController", self.show_window)
        self.act_battery = menu.addAction("Battery: —")
        self.act_battery.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Disconnect Controller", self._disconnect_now)
        if self._daemon:
            act = menu.addAction("Start at Login")
            act.setCheckable(True)
            if from_psctrl.take_over_login(AUTOSTART):
                self._set_autostart(True)
            act.setChecked(AUTOSTART.exists())
            act.toggled.connect(self._set_autostart)
        menu.addAction("Quit", self.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_clicked)
        self.tray.show()

    def _set_autostart(self, on: bool) -> None:
        try:
            if not on:
                AUTOSTART.unlink(missing_ok=True)
                return
            installed = appimage.installed_app()  # stays put, unlike a download
            path = str(installed) if installed.exists() else os.environ.get("APPIMAGE")
            command = f'"{path}" gui' if os.environ.get("APPIMAGE") else f'"{shutil.which("dummycontroller-gui") or "dummycontroller-gui"}"'
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(f"[Desktop Entry]\nType=Application\nName=DummyController\nExec={command} --tray\nIcon=dummycontroller\n")
        except OSError as exc:
            self.lbl_ctrl.setText(f"Could not change the login setting: {exc}")

    def _tray_clicked(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason != QSystemTrayIcon.ActivationReason.Trigger:
            return
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_window()

    def show_window(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def quit(self) -> None:
        self._quitting = True
        QApplication.quit()

    def closeEvent(self, event) -> None:  # noqa: N802
        # Without a tray (e.g. plain GNOME) a hidden window could not be reached again
        if self._quitting or not QSystemTrayIcon.isSystemTrayAvailable():
            event.accept()
            self.quit()
            return
        event.ignore()
        self.hide()  # no notification: sending one blocks while the desktop is slow to take it

    def showEvent(self, event) -> None:  # noqa: N802
        self.timer_interval(1000)
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self.timer_interval(5000)  # only the tray's battery level is visible
        super().hideEvent(event)

    def timer_interval(self, ms: int) -> None:
        if hasattr(self, "timer"):
            self.timer.setInterval(ms)

    def _stat_card(self, label_text: str) -> tuple[QFrame, QLabel, QLabel]:
        frame = QFrame()
        frame.setObjectName("Card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 12, 14, 12)
        lbl = QLabel(label_text.upper())
        lbl.setObjectName("Muted")
        val = QLabel("—")
        val.setObjectName("StatValue")
        sub = QLabel("")
        sub.setObjectName("Muted")
        lay.addWidget(lbl)
        lay.addWidget(val)
        lay.addWidget(sub)
        return frame, val, sub

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(18, 18, 18, 18)
        outer.setSpacing(14)

        # Header
        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("DummyController")
        title.setObjectName("Title")
        self.lbl_ctrl = QLabel("Connecting to the controller service…")
        self.lbl_ctrl.setObjectName("Muted")
        self.lbl_ctrl.setWordWrap(True)
        self.lbl_ctrl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_box.addWidget(title)
        title_box.addWidget(self.lbl_ctrl)
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(44, 44))
        hdr.addWidget(logo)
        hdr.addSpacing(6)
        hdr.addLayout(title_box, stretch=1)
        self.lbl_badge = QLabel("OFFLINE")
        hdr.addWidget(self.lbl_badge)
        outer.addLayout(hdr)
        outer.addWidget(self._setup_banner())

        # Stat cards
        stats_row = QHBoxLayout()
        c1, self.val_bat, self.sub_bat = self._stat_card("Battery")
        c2, self.val_hz, self.sub_hz = self._stat_card("Packet Rate")
        c3, self.val_saved, self.sub_saved = self._stat_card("TX Saved")
        c4, self.val_idle, self.sub_idle = self._stat_card("Idle Shutdown")
        for c in (c1, c2, c3, c4):
            stats_row.addWidget(c)
        outer.addLayout(stats_row)

        # Main panels
        panels = QHBoxLayout()
        panels.setSpacing(14)

        # Left: controls
        ctrl_card = QFrame()
        ctrl_card.setObjectName("Card")
        ctrl_card.setMinimumWidth(480)
        # Scrolls when the screen is too short for all the controls
        card_lay = QVBoxLayout(ctrl_card)
        card_lay.setContentsMargins(1, 1, 1, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        controls = QWidget()
        controls.setObjectName("Controls")
        scroll.setWidget(controls)
        card_lay.addWidget(scroll)
        ctrl_lay = QVBoxLayout(controls)
        ctrl_lay.setContentsMargins(16, 14, 16, 14)
        ctrl_lay.setSpacing(4)

        self.lbl_model = QLabel("No Controller Connected")
        self.lbl_model.setObjectName("Title")
        self.lbl_connect = QLabel("Connect one and its settings show up here.")
        self.lbl_connect.setObjectName("Muted")
        self.lbl_connect.setWordWrap(True)
        ctrl_lay.addWidget(self.lbl_model)
        ctrl_lay.addWidget(self.lbl_connect)
        self.rows: list[tuple[QLabel, list[SettingRow]]] = []
        for section in settings_menu.SECTIONS:
            heading = QLabel(section.title)
            heading.setObjectName("Section")
            ctrl_lay.addWidget(heading)
            rows = []
            for setting in section.settings:
                row = SettingRow(setting, self._set_cfg)
                ctrl_lay.addWidget(row)
                rows.append(row)
                if setting.key == "lightbar_source":
                    self.lbl_rgb = QLabel()
                    self.lbl_rgb.setObjectName("Muted")
                    self.lbl_rgb.setWordWrap(True)
                    ctrl_lay.addWidget(self.lbl_rgb)
            self.rows.append((heading, rows))
        ctrl_lay.addStretch()

        actions = QHBoxLayout()
        self.btn_disc = QPushButton("Disconnect Controller")
        self.btn_disc.setObjectName("Danger")
        self.btn_disc.clicked.connect(self._disconnect_now)
        btn_reset = QPushButton("Reset Counters")
        btn_reset.clicked.connect(self._reset_stats)
        actions.addWidget(self.btn_disc)
        actions.addWidget(btn_reset)
        actions.addStretch()
        ctrl_lay.addLayout(actions)

        panels.addWidget(ctrl_card, stretch=3)

        # Right: battery tracking + event log
        right_col = QVBoxLayout()
        right_col.setSpacing(12)

        bat_card = QFrame()
        bat_card.setObjectName("Card")
        bat_lay = QVBoxLayout(bat_card)
        bat_lay.setContentsMargins(16, 14, 16, 14)
        bat_hdr = QHBoxLayout()
        bat_hdr.addWidget(QLabel("Battery Tracking"))
        bat_hdr.addStretch()
        btn_clr_bat = QPushButton("Clear")
        btn_clr_bat.clicked.connect(self._clear_battery)
        bat_hdr.addWidget(btn_clr_bat)
        bat_lay.addLayout(bat_hdr)
        self.lbl_bat_track = QLabel("Waiting for samples…")
        self.lbl_bat_track.setObjectName("Muted")
        self.lbl_bat_track.setWordWrap(True)
        bat_lay.addWidget(self.lbl_bat_track)
        self.bat_chart = BatteryChartWidget()
        bat_lay.addWidget(self.bat_chart)
        right_col.addWidget(bat_card)

        log_card = QFrame()
        log_card.setObjectName("Card")
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(16, 14, 16, 14)
        log_lay.addWidget(QLabel("Event Log"))
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        log_lay.addWidget(self.log_box)
        right_col.addWidget(log_card, stretch=1)

        panels.addLayout(right_col, stretch=2)

        outer.addLayout(panels)

    def _set_cfg(self, patch: dict) -> None:
        if self._syncing:
            return
        try:
            self.api.post("/api/config", patch)
            self.refresh()
        except urllib.error.URLError:
            pass

    def _disconnect_now(self) -> None:
        try:
            self.api.post("/api/disconnect", {})
            self.refresh()
        except urllib.error.URLError:
            pass

    def _clear_battery(self) -> None:
        try:
            self.api.post("/api/battery/clear", {})
            self.refresh()
        except urllib.error.URLError:
            pass

    def _reset_stats(self) -> None:
        try:
            self.api.post("/api/reset-stats", {})
            self.refresh()
        except urllib.error.URLError:
            pass

    def refresh(self) -> None:
        try:
            d = self.api.get_status()
        except urllib.error.URLError as exc:
            self.lbl_badge.setText("DAEMON OFFLINE")
            self._show_battery_in_tray(None)
            if self._daemon and time.monotonic() - self._started < 20 and not self._daemon.error:
                self.lbl_badge.setText("STARTING")
                self.lbl_ctrl.setText("Starting the controller service…")
            else:
                reason = self._daemon.error if self._daemon and self._daemon.error else exc.reason
                self.lbl_ctrl.setText(f"Cannot reach the controller service at {self.api.base_url} ({reason})")
            return

        # An exception in a Qt slot, or here on startup, closes the app without a word
        try:
            self._show_status(d)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            self.lbl_badge.setText("INCOMPATIBLE DAEMON")
            self.lbl_ctrl.setText(f"Unexpected answer from the controller service ({exc!r})")

    def _show_settings(self, d: dict) -> None:
        """Only what the connected controller can do, and what matters with the settings as they are."""
        c, can = d.get("controller"), d.get("capabilities")
        if "capabilities" not in d:  # an older daemon
            can = [row.setting.needs for _, rows in self.rows for row in rows]
        self.lbl_model.setText(c.get("short_name", c["name"]) if c else "No Controller Connected")
        self.lbl_connect.setVisible(not c)
        self.btn_disc.setVisible(bool(c) and c["bus"] == "bluetooth")
        rgb = (d.get("rgb") or {}).get("message", "") if can and "lightbar" in can else ""
        self.lbl_rgb.setText(rgb)
        self.lbl_rgb.setVisible(bool(rgb))
        for heading, rows in self.rows:
            shown = [row for row in rows if settings_menu.is_shown(row.setting, can, d["config"])]
            for row in rows:
                if row in shown:
                    row.show_value(d)
                row.setVisible(row in shown)
            heading.setVisible(bool(shown))

    def _show_battery_in_tray(self, telemetry: dict | None) -> None:
        pct = telemetry["battery_pct"] if telemetry else None
        text = "Controller service offline" if telemetry is None else "Battery: —" if pct is None else f"Battery: {pct}%"
        if pct is not None and telemetry["charging"]:
            text += " (charging)"
        self.act_battery.setText(text)
        self.tray.setToolTip(f"DummyController · {text}")
        now = (pct, pct is not None and telemetry["charging"])
        if now != self._shown_battery:
            self._shown_battery = now
            icon = app_icon(*now)
            self.tray.setIcon(icon)
            self.setWindowIcon(icon)
            taskbar_badge(pct)

    def _show_status(self, d: dict) -> None:
        c = d.get("controller")
        t = d["telemetry"]

        sim_prefix = "SIM · " if d.get("simulate") else ""
        self.lbl_badge.setText(sim_prefix + ("XBOX 360 MODE" if d["active_mode"] == "xbox" else "NATIVE SONY MODE"))
        self.lbl_ctrl.setText(
            f"{c['name']} · {c['vid']}:{c['pid']} · {c['uniq'] or 'no MAC'} ({c['bus']})"
            if c
            else "No controller connected"
        )
        if d.get("physical_hidden"):
            self.lbl_ctrl.setText(f"{self.lbl_ctrl.text()} · hidden from Steam (checked)")
        elif d.get("hide_error"):
            self.lbl_ctrl.setText(
                f"{self.lbl_ctrl.text()}\nSteam can still see the real controller ({d['hide_error']})."
            )
        if d.get("version") != __version__:
            self.lbl_ctrl.setText(
                f"{self.lbl_ctrl.text()}\nThe background service is a different version "
                f"({d.get('version', 'older')}, this app is {__version__})."
            )
        self._show_battery_in_tray(t if c else {"battery_pct": None})
        self.val_bat.setText(f"{t['battery_pct']}%" if t["battery_pct"] is not None else "—")
        volts = f" · {t['voltage_mv'] / 1000:.2f} V" if t.get("voltage_mv") else ""
        self.sub_bat.setText(("Charging" if t["charging"] else "On battery") + volts)
        self.val_hz.setText(f"{t['input_hz']} / {t['output_hz']} Hz")
        self.sub_hz.setText("Input / Output TX")
        saved = t["output_packets_deduped"] + t["output_packets_throttled"]
        self.val_saved.setText(f"{saved:,}")
        self.sub_saved.setText(f"{t['output_packets_deduped']} deduped · {t['output_packets_throttled']} throttled")
        rem = t["idle_remaining_seconds"]
        self.val_idle.setText(f"{round(rem)}s" if rem is not None else "Off")
        self.sub_idle.setText(f"Lightbar: {t['effective_lightbar_pct']}%")

        self._syncing = True
        try:
            self._show_settings(d)
        finally:
            self._syncing = False

        if not self.isVisible() and self.timer.interval() > 1000:
            return
        lines = [f"[{l['ts']}] {l['level'].upper():5s} {l['message']}" for l in d.get("logs", [])]
        self.log_box.setPlainText("\n".join(lines))

        try:
            b = self.api.get_battery(120)
            s = b["summary"]
            drain = f"{s['drain_pct_per_hour']}%/hr" if s["drain_pct_per_hour"] is not None else ("Charging" if s["charging"] else "Collecting data")
            eta = f"{s['estimated_minutes_left'] // 60}h {s['estimated_minutes_left'] % 60}m left" if s["estimated_minutes_left"] is not None else "—"
            power = f"\n≈{s['estimated_current_ma']} mA / {s['estimated_power_w']} W (estimated)" if s.get("estimated_current_ma") is not None else ""
            self.lbl_bat_track.setText(f"Drain: {drain} · Est: {eta} · Drop: {s['session_drop_pct']}% · {s['samples']} pts{power}")
            self.bat_chart.set_history(b["history"])
        except urllib.error.URLError as exc:
            self.lbl_bat_track.setText(f"Battery API unavailable ({exc.reason})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dummycontroller-gui", description="DummyController. Runs the controller service while it is open.")
    parser.add_argument("--url", help="Only show a daemon that runs elsewhere, e.g. http://127.0.0.1:8741")
    parser.add_argument("--simulate", action="store_true", help="Try it without a controller")
    parser.add_argument("--tray", action="store_true", help="Start in the system tray")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    app.setApplicationName("DummyController")
    app.setDesktopFileName("dummycontroller-gui")
    app.setStyleSheet(DARK_QSS)
    app.setQuitOnLastWindowClosed(False)  # closing hides to the tray; see closeEvent
    instance = SingleInstance("dummycontroller-gui" + (f"-{zlib.crc32(args.url.encode()):x}" if args.url else ""))
    if instance.show_running():
        return 0

    daemon = None
    url = args.url
    if not url:
        SingleInstance.close_psctrl()
        from_psctrl.bring_settings(CONFIG_PATH)
        port = 8741
        try:
            port = load_config_file(CONFIG_PATH)[2]
        except (OSError, ValueError, TypeError):
            pass  # the daemon reports what is wrong with the file
        url = f"http://127.0.0.1:{port}"
        daemon = OwnedDaemon(port, simulate=args.simulate)
        daemon.start()

    app.setWindowIcon(app_icon())
    win = ControllerWindow(url, daemon)
    # Do not hold up logging out
    app.commitDataRequest.connect(lambda _session: setattr(win, "_quitting", True))
    instance.listen(win.show_window)
    # So that the controller is handed back when we are told to stop, too. Python only
    # runs signal handlers between bytecodes; the window's timer gives it the chance.
    signal.signal(signal.SIGTERM, lambda *_: win.quit())
    signal.signal(signal.SIGINT, lambda *_: win.quit())
    if not args.tray or not QSystemTrayIcon.isSystemTrayAvailable():
        win.show()
    try:
        return app.exec()
    finally:
        if daemon:
            daemon.stop()
        instance.close()


if __name__ == "__main__":
    raise SystemExit(main())
