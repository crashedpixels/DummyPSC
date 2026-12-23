"""Native desktop GUI for psctrl (PyQt6 — ideal for CachyOS / Arch KDE Plasma)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.client
import json
import os
import sys
import urllib.error
import urllib.request

from . import __version__

from PyQt6.QtCore import QPointF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSlider,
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
QPushButton:hover {
    background-color: #2b3244;
}
QPushButton#ModeBtn:checked {
    background-color: #1e3a5f;
    border-color: #3b82f6;
    color: #93c5fd;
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


SETUP_HINT = (
    f"To install or update it, run in a terminal:  \"{os.environ['APPIMAGE']}\" setup"
    if os.environ.get("APPIMAGE")
    else "Check it with:  systemctl --user status psctrl.service"
)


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


class PsctrlWindow(QMainWindow):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.api = ApiClient(base_url)
        self._syncing = False
        self.setWindowTitle("psctrl — PlayStation Power & Relay Monitor")
        self.resize(960, 680)
        self._build_ui()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        self.refresh()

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
        title = QLabel("psctrl — PlayStation Power & Relay Monitor")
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
        ctrl_lay = QVBoxLayout(ctrl_card)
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
            ("idle_disconnect_enabled", "Idle Auto-Disconnect (BlueZ power off)"),
            ("dim_on_low_battery", "Dim Lightbar on Low Battery (≤20%)"),
            ("lightbar_off_when_idle", "Turn Lightbar Off When Idle (60s)"),
            ("deduplicate_output_reports", "Deduplicate Identical Output Reports"),
            ("suppress_imu", "Suppress IMU (Zero Gyro/Accel Bytes)"),
            ("suppress_rumble", "Suppress Rumble / Haptics"),
            ("release_adaptive_triggers", "Release Adaptive Trigger Holding Torque"),
            ("spoof_edge_as_dualsense", "Spoof DualSense Edge as Standard DS5"),
            ("read_battery_voltage", "Read Battery Voltage (DualSense, once a minute)"),
        ]
        for key, label in check_specs:
            cb = QCheckBox(label)
            cb.toggled.connect(lambda checked, k=key: self._set_cfg({k: checked}))
            self.checks[key] = cb
            ctrl_lay.addWidget(cb)

        grid = QGridLayout()
        self.sliders: dict[str, tuple[QSlider, QLabel, float, str]] = {}
        slider_specs = [
            ("idle_timeout_seconds", "Idle Timeout", 30, 1800, 1.0, "s"),
            ("stick_deadzone", "Stick Deadzone", 0, 30, 0.01, ""),
            ("lightbar_brightness_pct", "Lightbar Cap", 0, 100, 1.0, "%"),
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
            self.lbl_ctrl.setText(f"Cannot reach psctrld at {self.api.base_url} ({exc.reason})\n{SETUP_HINT}")
            return

        # An exception in a Qt slot, or here on startup, closes the app without a word
        try:
            self._show_status(d)
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            self.lbl_badge.setText("INCOMPATIBLE DAEMON")
            self.lbl_ctrl.setText(f"Unexpected answer from psctrld ({exc!r})\n{SETUP_HINT}")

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
        if d.get("version") != __version__:
            self.lbl_ctrl.setText(
                f"{self.lbl_ctrl.text()}\nThe background service is a different version "
                f"({d.get('version', 'older')}, this app is {__version__}). {SETUP_HINT}"
            )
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
            self.lbl_bat_track.setText(f"Battery API unavailable ({exc.reason}) — restart psctrl.service")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="psctrl-gui", description="Native desktop GUI for psctrld")
    parser.add_argument("--url", default="http://127.0.0.1:8741", help="psctrld HTTP API URL")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv)
    app.setStyleSheet(DARK_QSS)
    win = PsctrlWindow(args.url)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
