"""Native desktop GUI for psctrl (PyQt6 — ideal for CachyOS / Arch KDE Plasma)."""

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

from . import __version__, appimage
from .daemon import load_config_file
from .lightbar import EFFECTS, uses_color
from .power import _host_env
from .service import CONFIG_PATH, OwnedDaemon, stop_process

from PyQt6.QtCore import QPointF, QProcess, QProcessEnvironment, QRectF, QSocketNotifier, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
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
QLabel, QCheckBox, QScrollArea, QWidget#Controls {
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
QPushButton#ModeBtn:checked {
    background-color: #1e3a5f;
    border-color: #3b82f6;
    color: #93c5fd;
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


AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "psctrl-gui.desktop"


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
        self.setMinimumHeight(120)

    def set_history(self, history: list[dict]) -> None:
        self._points = [max(0, min(100, int(p["battery_pct"]))) for p in history]
        self.update()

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


def app_icon() -> QIcon:
    for name in ("psctrl", "input-gaming"):
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
    pixmap = QPixmap(64, 64)  # no icon theme: draw a simple gamepad
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#3b82f6"))
    p.drawRoundedRect(QRectF(4, 16, 56, 32), 16, 16)
    p.setBrush(QColor("#ffffff"))
    p.drawRect(QRectF(13, 30, 14, 4))
    p.drawRect(QRectF(18, 25, 4, 14))
    p.drawEllipse(QRectF(38, 30, 7, 7))
    p.drawEllipse(QRectF(46, 24, 7, 7))
    p.end()
    return QIcon(pixmap)


class SingleInstance:
    """Lets a second launch bring up the running window instead of opening another."""

    def __init__(self, name: str) -> None:
        self._path = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/psctrl-{os.getuid()}") / f"{name}.sock"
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


class PsctrlWindow(QMainWindow):
    def __init__(self, base_url: str, daemon: OwnedDaemon | None = None) -> None:
        super().__init__()
        self._daemon = daemon
        self._started = time.monotonic()
        self.api = ApiClient(base_url)
        self._syncing = False
        self._color = "#0000ff"  # what ticking the box starts with
        self._second_color = "#ff00ff"
        self._quitting = False
        self.setWindowTitle("psctrl — Controller Power & Relay Monitor")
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
            "Add this version of psctrl to your app menu."
            if self._system_ready
            else "psctrl needs to be set up on this computer, or updated, to hide the real controller from Steam. "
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
            "PSCTRL_ELEVATE": "pkexec",
            "PSCTRL_SKIP_ROOT": "1" if self._system_ready else "",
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
        elif restart:
            self._daemon.restart()  # it hides the controller when it starts

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu(self)
        menu.addAction("Open psctrl", self.show_window)
        self.act_battery = menu.addAction("Battery: —")
        self.act_battery.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Disconnect Controller", self._disconnect_now)
        if self._daemon:
            act = menu.addAction("Start at Login")
            act.setCheckable(True)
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
            command = f'"{path}" gui' if os.environ.get("APPIMAGE") else f'"{shutil.which("psctrl-gui") or "psctrl-gui"}"'
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(f"[Desktop Entry]\nType=Application\nName=psctrl\nExec={command} --tray\nIcon=psctrl\n")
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
        title = QLabel("psctrl — Controller Power & Relay Monitor")
        title.setObjectName("Title")
        self.lbl_ctrl = QLabel("Connecting to psctrld…")
        self.lbl_ctrl.setObjectName("Muted")
        self.lbl_ctrl.setWordWrap(True)
        self.lbl_ctrl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_box.addWidget(title)
        title_box.addWidget(self.lbl_ctrl)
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
        ctrl_lay.setSpacing(10)

        mode_row = QHBoxLayout()
        self.btn_sony = QPushButton("Native Sony (uhid)")
        self.btn_xbox = QPushButton("Xbox 360 (uinput)")
        for b in (self.btn_sony, self.btn_xbox):
            b.setObjectName("ModeBtn")
            b.setCheckable(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.btn_sony)
        self.mode_group.addButton(self.btn_xbox)
        self.btn_sony.clicked.connect(lambda: self._set_cfg({"output_mode": "sony"}))
        self.btn_xbox.clicked.connect(lambda: self._set_cfg({"output_mode": "xbox"}))
        mode_row.addWidget(self.btn_sony)
        mode_row.addWidget(self.btn_xbox)
        ctrl_lay.addLayout(mode_row)

        self.checks: dict[str, QCheckBox] = {}
        check_specs = [
            ("hide_physical_controller", "Hide Real Controller From Steam and Games"),
            ("idle_disconnect_enabled", "Idle Auto-Disconnect (BlueZ power off)"),
            ("dim_on_low_battery", "Dim Lightbar on Low Battery (≤20%)"),
            ("lightbar_off_when_idle", "Turn Lightbar Off When Idle (60s)"),
            ("deduplicate_output_reports", "Deduplicate Identical Output Reports"),
            ("suppress_imu", "Suppress IMU (Zero Gyro/Accel Bytes)"),
            ("suppress_rumble", "Suppress Rumble / Haptics"),
            ("release_adaptive_triggers", "Release Adaptive Trigger Holding Torque"),
            ("spoof_edge_as_dualsense", "Spoof DualSense Edge as Standard DS5"),
            ("switch_buttons_by_label", "Switch Pro: Go by the Letters (A Is A)"),
            ("read_battery_voltage", "Read Battery Voltage (DualSense, once a minute)"),
        ]
        for key, label in check_specs:
            cb = QCheckBox(label)
            cb.toggled.connect(lambda checked, k=key: self._set_cfg({k: checked}))
            self.checks[key] = cb
            ctrl_lay.addWidget(cb)

        color_row = QHBoxLayout()
        self.chk_color = QCheckBox("Custom Lightbar Color")
        self.chk_color.toggled.connect(lambda on: self._set_cfg({"lightbar_color": self._color if on else ""}))
        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(72, 26)
        self.btn_color.setToolTip("Choose the lightbar color")
        self.btn_color.clicked.connect(self._pick_color)
        self._show_color(False)
        color_row.addWidget(self.chk_color)
        color_row.addStretch()
        color_row.addWidget(self.btn_color)
        ctrl_lay.addLayout(color_row)

        effect_row = QHBoxLayout()
        self.cmb_effect = QComboBox()
        for key, (label, _) in EFFECTS.items():
            self.cmb_effect.addItem(label, key)
        self.cmb_effect.activated.connect(lambda i: self._set_cfg({"lightbar_effect": self.cmb_effect.itemData(i)}))
        self.btn_second = QPushButton()
        self.btn_second.setFixedSize(72, 26)
        self.btn_second.setToolTip("Choose the color to fade to")
        self.btn_second.clicked.connect(self._pick_second_color)
        self.btn_second.hide()
        effect_row.addWidget(QLabel("Lightbar Effect"))
        effect_row.addStretch()
        effect_row.addWidget(self.btn_second)
        effect_row.addWidget(self.cmb_effect)
        ctrl_lay.addLayout(effect_row)

        grid = QGridLayout()
        self.sliders: dict[str, tuple[QSlider, QLabel, float, str]] = {}
        slider_specs = [
            ("idle_timeout_seconds", "Idle Timeout", 30, 1800, 1.0, "s"),
            ("stick_deadzone", "Stick Deadzone", 0, 30, 0.01, ""),
            ("lightbar_brightness_pct", "Lightbar Cap", 0, 100, 1.0, "%"),
            ("lightbar_effect_speed_pct", "Effect Speed", 25, 200, 1.0, "%"),
            ("battery_capacity_mah", "Battery Capacity (0 = original)", 0, 5000, 1.0, " mAh"),
            ("output_rate_limit_hz", "Output TX Rate Cap", 0, 120, 1.0, " Hz"),
        ]
        for row, (key, label, lo, hi, scale, unit) in enumerate(slider_specs):
            lbl = QLabel(label)
            val_lbl = QLabel("—")
            val_lbl.setMinimumWidth(64)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            sld = QSlider(Qt.Orientation.Horizontal)
            sld.setRange(lo, hi)
            sld.valueChanged.connect(
                lambda v, vl=val_lbl, sc=scale, u=unit: vl.setText(f"{v * sc:.2f}{u}" if sc < 1 else f"{int(v * sc)}{u}")
            )
            sld.sliderReleased.connect(
                lambda k=key, s=sld, sc=scale: self._set_cfg({k: round(s.value() * sc, 2) if sc < 1 else int(s.value() * sc)})
            )
            self.sliders[key] = (sld, val_lbl, scale, unit)
            grid.addWidget(lbl, row, 0)
            grid.addWidget(sld, row, 1)
            grid.addWidget(val_lbl, row, 2)
        ctrl_lay.addLayout(grid)

        actions = QHBoxLayout()
        btn_disc = QPushButton("Disconnect Controller")
        btn_disc.setObjectName("Danger")
        btn_disc.clicked.connect(self._disconnect_now)
        btn_reset = QPushButton("Reset Counters")
        btn_reset.clicked.connect(self._reset_stats)
        actions.addWidget(btn_disc)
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

    def _show_color(self, on: bool) -> None:
        border = "#eef1f7" if on else "#2a2f3e"
        self.btn_color.setStyleSheet(f"background-color: {self._color}; border: 1px solid {border}; padding: 0;")

    def _pick_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._color), self, "Lightbar Color")
        if color.isValid():
            self._color = color.name()
            self._set_cfg({"lightbar_color": self._color})

    def _pick_second_color(self) -> None:
        color = QColorDialog.getColor(QColor(self._second_color), self, "Color to Fade To")
        if color.isValid():
            self._set_cfg({"lightbar_second_color": color.name()})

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
                self.lbl_ctrl.setText(f"Cannot reach psctrld at {self.api.base_url} ({reason})")
            return

        # An exception in a Qt slot, or here on startup, closes the app without a word
        try:
            self._show_status(d)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            self.lbl_badge.setText("INCOMPATIBLE DAEMON")
            self.lbl_ctrl.setText(f"Unexpected answer from psctrld ({exc!r})")

    def _show_battery_in_tray(self, telemetry: dict | None) -> None:
        pct = telemetry["battery_pct"] if telemetry else None
        text = "psctrl service offline" if telemetry is None else "Battery: —" if pct is None else f"Battery: {pct}%"
        if pct is not None and telemetry["charging"]:
            text += " (charging)"
        self.act_battery.setText(text)
        self.tray.setToolTip(f"psctrl · {text}")

    def _show_status(self, d: dict) -> None:
        c = d.get("controller")
        t = d["telemetry"]
        cfg = d["config"]

        sim_prefix = "SIM · " if d.get("simulate") else ""
        self.lbl_badge.setText(sim_prefix + ("XBOX 360 MODE" if d["active_mode"] == "xbox" else "NATIVE SONY MODE"))
        self.lbl_ctrl.setText(
            f"{c['name']} · {c['vid']}:{c['pid']} · {c['uniq'] or 'no MAC'} ({c['bus']})"
            if c
            else "No Sony controller connected"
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
            self.btn_sony.setChecked(cfg["output_mode"] == "sony")
            self.btn_xbox.setChecked(cfg["output_mode"] == "xbox")
            for k, cb in self.checks.items():
                cb.setEnabled(k in cfg)  # an older daemon lacks newer settings
                if k not in cfg:
                    continue
                cb.setChecked(bool(cfg[k]))
            color = cfg.get("lightbar_color")
            effect = cfg.get("lightbar_effect")
            settable = color is not None and uses_color(effect or "none")
            self.chk_color.setEnabled(settable)
            self.btn_color.setEnabled(settable)
            self.cmb_effect.setEnabled(effect is not None)
            if not self.cmb_effect.view().isVisible():
                self.cmb_effect.setCurrentIndex(max(0, self.cmb_effect.findData(effect or "none")))
            self._second_color = cfg.get("lightbar_second_color") or "#000000"
            self.btn_second.setStyleSheet(f"background-color: {self._second_color}; border: 1px solid #eef1f7; padding: 0;")
            self.btn_second.setVisible(effect == "fade")
            self.chk_color.setChecked(bool(color))
            self._color = color or self._color
            self._show_color(bool(color))
            for k, (sld, val_lbl, sc, unit) in self.sliders.items():
                sld.setEnabled(k in cfg)
                if k not in cfg:
                    continue
                if not sld.isSliderDown():
                    raw_val = cfg[k]
                    sld.setValue(int(round(raw_val / sc)))
                    val_lbl.setText(f"{raw_val:.2f}{unit}" if sc < 1 else f"{int(raw_val)}{unit}")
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
    parser = argparse.ArgumentParser(prog="psctrl-gui", description="Desktop app for psctrl. Runs psctrld while it is open.")
    parser.add_argument("--url", help="Only show a psctrld that runs elsewhere, e.g. http://127.0.0.1:8741")
    parser.add_argument("--simulate", action="store_true", help="Try it without a controller")
    parser.add_argument("--tray", action="store_true", help="Start in the system tray")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    app.setApplicationName("psctrl")
    app.setDesktopFileName("psctrl-gui")
    app.setStyleSheet(DARK_QSS)
    app.setQuitOnLastWindowClosed(False)  # closing hides to the tray; see closeEvent
    instance = SingleInstance("psctrl-gui" + (f"-{zlib.crc32(args.url.encode()):x}" if args.url else ""))
    if instance.show_running():
        return 0

    daemon = None
    url = args.url
    if not url:
        port = 8741
        try:
            port = load_config_file(CONFIG_PATH)[2]
        except (OSError, ValueError, TypeError):
            pass  # psctrld reports what is wrong with the file
        url = f"http://127.0.0.1:{port}"
        daemon = OwnedDaemon(port, simulate=args.simulate)
        daemon.start()

    app.setWindowIcon(app_icon())
    win = PsctrlWindow(url, daemon)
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
