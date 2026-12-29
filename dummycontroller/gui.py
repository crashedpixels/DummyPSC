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
from .config_file import export_settings, import_settings, load_config_file
from .power import _host_env
from .service import CONFIG_PATH, OwnedDaemon, stop_process
from .widgets import BatteryChartWidget, ControllerPicture, DARK_QSS, SettingRow, app_icon, line_icon, time_left

from PyQt6.QtCore import QProcess, QProcessEnvironment, QSize, QSocketNotifier, Qt, QTimer
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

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


class ControllerWindow(QMainWindow):
    def __init__(self, base_url: str, daemon: OwnedDaemon | None = None) -> None:
        super().__init__()
        self._daemon = daemon
        self._started = time.monotonic()
        self.api = ApiClient(base_url)
        self._syncing = False
        self._quitting = False
        self.setWindowTitle("DummyController")
        self.resize(1020, 760)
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
        if not self._system_ready and not appimage.has_password():
            self.lbl_setup.setText(
                "Setting up DummyController needs a password, and this account has none yet, as usual on a Steam Deck. "
                "Open Konsole, type  passwd  and choose one. Then click Set Up."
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

    def _card(self, title: str = "", *buttons: QPushButton) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(18, 14, 18, 14)
        lay.setSpacing(6)
        if title:
            head = QHBoxLayout()
            head.addWidget(self._label(title, "Section"), stretch=1)
            for button in buttons:
                head.addWidget(button)
            lay.addLayout(head)
        return frame, lay

    def _label(self, text: str = "", kind: str = "Muted") -> QLabel:
        label = QLabel(text)
        label.setObjectName(kind)
        label.setWordWrap(kind == "Muted")
        return label

    def _button(self, text: str, clicked) -> QPushButton:
        button = QPushButton(text)
        button.clicked.connect(clicked)
        return button

    def _page(self, name: str, title: str = "") -> QVBoxLayout:
        """A page and its button in the sidebar. It scrolls when the window is too short for it."""
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inside = QWidget()
        inside.setObjectName("Controls")
        scroll.setWidget(inside)
        lay = QVBoxLayout(inside)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addWidget(self._label(title or name, "Title"))
        button = QPushButton(line_icon(name), name if len(name) < 24 else name.split(",")[0] + " and More")
        button.setToolTip(name if len(name) >= 24 else "")
        button.setIconSize(QSize(20, 20))
        button.setCheckable(True)
        button.setAutoExclusive(True)
        button.clicked.connect(lambda: self.pages.setCurrentWidget(scroll))
        self.nav[name] = button
        self.side.addWidget(button)
        self.pages.addWidget(scroll)
        return lay

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        side = QWidget()
        side.setObjectName("Side")
        side.setFixedWidth(226)
        self.side = QVBoxLayout(side)
        self.side.setContentsMargins(10, 16, 10, 14)
        self.side.setSpacing(3)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(30, 30))
        brand.addWidget(logo)
        brand.addWidget(self._label("DummyController", "Brand"), stretch=1)
        self.side.addLayout(brand)
        self.side.addSpacing(12)
        outer.addWidget(side)

        right = QVBoxLayout()
        right.setSpacing(0)
        top = QVBoxLayout()
        top.setContentsMargins(24, 0, 24, 0)
        top.addWidget(self._setup_banner())
        right.addLayout(top)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, stretch=1)
        outer.addLayout(right, stretch=1)

        self.nav: dict[str, QPushButton] = {}
        self.rows: list[tuple[QWidget | None, list[SettingRow]]] = []  # what to hide when none of the rows show, and the rows
        self._build_overview()
        for section in settings_menu.SECTIONS:
            page = self._page(section.title)
            card, lay = self._card()
            rows = []
            for setting in section.settings:
                rows.append(SettingRow(setting, self._set_cfg))
                lay.addWidget(rows[-1])
                if setting.key == "lightbar_source":
                    self.lbl_rgb = self._label()
                    lay.addWidget(self.lbl_rgb)
            page.addWidget(card)
            if section.title == "Battery":
                self._build_battery(page)
                self.rows.append((card, rows))
            else:
                self.rows.append((self.nav[section.title], rows))
            page.addStretch()
        self._build_log()
        self.side.addStretch()
        self.lbl_badge = self._label("Offline", "Badge")
        self.side.addWidget(self.lbl_badge, alignment=Qt.AlignmentFlag.AlignLeft)
        self.nav["Overview"].setChecked(True)

    def _build_overview(self) -> None:
        page = self._page("Overview", "No Controller Connected")
        self.lbl_model = page.itemAt(0).widget()
        head = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(2)
        page.removeWidget(self.lbl_model)
        words.addWidget(self.lbl_model)
        self.lbl_ctrl = self._label("Connecting to the controller service…")
        self.lbl_ctrl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        words.addWidget(self.lbl_ctrl)
        head.addLayout(words, stretch=1)
        self.btn_disc = self._button("Turn Off Now", self._disconnect_now)
        head.addWidget(self.btn_disc, alignment=Qt.AlignmentFlag.AlignTop)
        page.addLayout(head)

        cards = QHBoxLayout()
        cards.setSpacing(14)
        card, lay = self._card()
        self.picture = ControllerPicture()
        lay.addWidget(self.picture, stretch=1)
        level = QHBoxLayout()
        self.val_bat = self._label("—", "StatValue")
        level.addWidget(self.val_bat)
        self.sub_bat = self._label()
        level.addWidget(self.sub_bat, stretch=1)
        lay.addLayout(level)
        self.lbl_idle = self._label()
        lay.addWidget(self.lbl_idle)
        cards.addWidget(card, stretch=2)
        card, lay = self._card("Quick Settings")
        rows = [SettingRow(setting, self._set_cfg) for setting in settings_menu.quick()]
        for row in rows:
            lay.addWidget(row)
        lay.addStretch()
        self.rows.append((None, rows))
        cards.addWidget(card, stretch=3)
        page.addLayout(cards)

        card, lay = self._card("Battery")
        self.small_chart = BatteryChartWidget()
        lay.addWidget(self.small_chart)
        page.addWidget(card)
        page.addStretch()

    def _build_battery(self, page: QVBoxLayout) -> None:
        card, lay = self._card("Battery Tracking", self._button("Clear", self._clear_battery))
        self.lbl_bat_track = self._label("Waiting for samples…")
        lay.addWidget(self.lbl_bat_track)
        self.bat_chart = BatteryChartWidget()
        self.bat_chart.setMinimumHeight(200)
        lay.addWidget(self.bat_chart)
        page.insertWidget(1, card)

    def _build_log(self) -> None:
        page = self._page("Event Log")
        card, lay = self._card("Traffic", self._button("Reset Counters", self._reset_stats))
        counts = QHBoxLayout()
        self.val_hz, self.val_saved = self._label("—", "Count"), self._label("—", "Count")
        self.sub_saved = self._label()
        for value, note in ((self.val_hz, self._label("Packets in / out")), (self.val_saved, self.sub_saved)):
            box = QVBoxLayout()
            box.setSpacing(0)
            box.addWidget(value)
            box.addWidget(note)
            counts.addLayout(box, stretch=1)
        lay.addLayout(counts)
        page.addWidget(card)
        card, lay = self._card("Settings", self._button("Save to File…", self._export), self._button("Load from File…", self._import))
        self.lbl_file = self._label("All settings as one file, to keep or to use on another PC.")
        lay.addWidget(self.lbl_file)
        page.addWidget(card)
        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(240)
        page.addWidget(self.log_box, stretch=1)

    def _set_cfg(self, patch: dict) -> None:
        if self._syncing:
            return
        try:
            self.api.post("/api/config", patch)
            self.refresh()
        except urllib.error.URLError:
            pass

    def _export(self) -> None:
        name = str(Path.home() / f"DummyController-settings-{time.strftime('%Y-%m-%d')}.json")
        path, _ = QFileDialog.getSaveFileName(self, "Save settings", name, "Settings (*.json)")
        if not path:
            return
        try:
            data = export_settings(self.api.get_status()["config"])
            Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        except (OSError, KeyError, TypeError) as exc:  # URLError is an OSError
            self.lbl_file.setText(f"Not saved: {exc}")
        else:
            self.lbl_file.setText(f"Saved to {path}")

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Load settings", str(Path.home()), "Settings (*.json)")
        if not path:
            return
        try:
            self.api.post("/api/config", import_settings(json.loads(Path(path).read_text(encoding="utf-8"))))
        except (OSError, ValueError) as exc:
            self.lbl_file.setText(f"Not loaded: {exc}")
        else:
            self.lbl_file.setText("Loaded.")
            self.refresh()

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
            self.lbl_badge.setText("Offline")
            self._show_battery_in_tray(None)
            if self._daemon and time.monotonic() - self._started < 20 and not self._daemon.error:
                self.lbl_badge.setText("Starting")
                self.lbl_ctrl.setText("Starting the controller service…")
            else:
                reason = self._daemon.error if self._daemon and self._daemon.error else exc.reason
                self.lbl_ctrl.setText(f"Cannot reach the controller service at {self.api.base_url} ({reason})")
            return

        # An exception in a Qt slot, or here on startup, closes the app without a word
        try:
            self._show_status(d)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            self.lbl_badge.setText("Incompatible")
            self.lbl_ctrl.setText(f"Unexpected answer from the controller service ({exc!r})")

    def _show_settings(self, d: dict) -> None:
        """Only what the connected controller can do, and what matters with the settings as they are."""
        c, can = d.get("controller"), d.get("capabilities")
        if "capabilities" not in d:  # an older daemon
            can = [row.setting.needs for _, rows in self.rows for row in rows]
        self.lbl_model.setText(c.get("short_name", c["name"]) if c else "No Controller Connected")
        self.picture.show_controller(
            c.get("picture", settings_menu.PLAIN_PICTURE) if c else settings_menu.PLAIN_PICTURE,
            d["telemetry"].get("lightbar_color") if can and "lightbar" in can else None,
        )
        self.btn_disc.setVisible(bool(c) and c["bus"] == "bluetooth")
        rgb = (d.get("rgb") or {}).get("message", "") if can and "lightbar" in can else ""
        self.lbl_rgb.setText(rgb)
        self.lbl_rgb.setVisible(bool(rgb))
        for holder, rows in self.rows:
            shown = [row for row in rows if settings_menu.is_shown(row.setting, can, d["config"])]
            for row in rows:
                if row in shown:
                    row.show_value(d)
                row.setVisible(row in shown)
            if holder:
                holder.setVisible(bool(shown))
                if not shown and isinstance(holder, QPushButton) and holder.isChecked():  # its controller has gone
                    self.nav["Overview"].click()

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

        sim_prefix = "Trial · " if d.get("simulate") else ""
        self.lbl_badge.setText(sim_prefix + ("Shown as Xbox 360" if d["active_mode"] == "xbox" else "Shown as PlayStation"))
        self.lbl_ctrl.setText(
            f"{c['name']} · {c['vid']}:{c['pid']} · {c['uniq'] or 'no MAC'} ({c['bus']})"
            if c
            else "Connect one and its settings show up here."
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
        self.val_bat.setText(f"{t['battery_pct']}%" if c and t["battery_pct"] is not None else "—")
        volts = f" · {t['voltage_mv'] / 1000:.2f} V" if t.get("voltage_mv") else ""
        self.sub_bat.setText((("Charging" if t["charging"] else "On battery") + volts) if c else "")
        self.val_hz.setText(f"{t['input_hz']} / {t['output_hz']} per second")
        saved = t["output_packets_deduped"] + t["output_packets_throttled"]
        self.val_saved.setText(f"{saved:,} not sent")
        self.sub_saved.setText(f"{t['output_packets_deduped']} repeated · {t['output_packets_throttled']} over the limit")
        rem = t["idle_remaining_seconds"]
        self.lbl_idle.setText(f"Turns off in {time_left(rem)} unless you play" if c and rem is not None else "")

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
            self.small_chart.set_history(b["history"])
            if c and s["estimated_minutes_left"] is not None and not t["charging"]:
                self.sub_bat.setText(f"About {eta}{volts}")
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
