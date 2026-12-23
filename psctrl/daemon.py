"""psctrld — Linux PlayStation controller relay daemon with live web monitor and REST API."""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass
import fcntl
import http.server
import json
import os
from pathlib import Path
import random
import select
import signal
import struct
import threading
import time
import tomllib

from . import __version__
from .battery import BatteryTracker, read_sysfs_battery
from .power import PowerConfig, PowerPolicy, disconnect_bluetooth_device
from .protocol import (
    ControllerModel,
    SONY_VID,
    TEST_RESULT_REPORT,
    UnifiedState,
    build_battery_voltage_request,
    identify_sony_model,
    mask_input_imu,
    parse_battery_voltage_reply,
    parse_input_report,
    rewrite_mac_report,
    supports_battery_voltage,
    transform_output_report,
    virtual_uniq,
)
from .virtual_devices import BUS_BLUETOOTH, UhidDevice, XboxUinputDevice

# Linux hidraw ioctl for reading report descriptor
# HIDIOCGRDESCSIZE = _IOR('H', 0x01, int)
# HIDIOCGRDESC     = _IOR('H', 0x02, struct hidraw_report_descriptor)
HIDIOCGRDESCSIZE = 0x80044801
HIDIOCGRDESC = 0x90044802
HID_MAX_DESCRIPTOR_SIZE = 4096

VOLTAGE_POLL_SECONDS = 60.0
VOLTAGE_MAX_FAILURES = 3

WEB_INDEX_PATH = Path(__file__).parent / "web" / "index.html"


@dataclass
class PhysicalController:
    hidraw_path: str
    name: str
    vid: int
    pid: int
    model: ControllerModel
    uniq: str
    bus: int
    report_descriptor: bytes


def discover_sony_controllers() -> list[PhysicalController]:
    """Scan /sys/class/hidraw/ for connected Sony PlayStation controllers."""
    found: list[PhysicalController] = []
    sys_hidraw = Path("/sys/class/hidraw")
    if not sys_hidraw.exists():
        return found

    for entry in sorted(sys_hidraw.iterdir()):
        uevent_path = entry / "device" / "uevent"
        if not uevent_path.exists():
            continue
        try:
            text = uevent_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        hid_id = ""
        hid_uniq = ""
        hid_phys = ""
        for line in text.splitlines():
            if line.startswith("HID_ID="):
                hid_id = line.split("=", 1)[1].strip()
            elif line.startswith("HID_UNIQ="):
                hid_uniq = line.split("=", 1)[1].strip()
            elif line.startswith("HID_PHYS="):
                hid_phys = line.split("=", 1)[1].strip()

        if hid_phys == "psctrl/uhid":
            continue

        parts = hid_id.split(":")
        if len(parts) != 3:
            continue
        try:
            bus = int(parts[0], 16)
            vid = int(parts[1], 16)
            pid = int(parts[2], 16)
        except ValueError:
            continue

        info = identify_sony_model(vid, pid)
        if not info:
            continue
        model, canonical_name = info
        dev_path = f"/dev/{entry.name}"

        rdesc = b""
        try:
            fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            try:
                size_buf = bytearray(4)
                fcntl.ioctl(fd, HIDIOCGRDESCSIZE, size_buf)
                desc_size = struct.unpack("<I", size_buf)[0]
                desc_buf = bytearray(4 + HID_MAX_DESCRIPTOR_SIZE)
                struct.pack_into("<I", desc_buf, 0, min(desc_size, HID_MAX_DESCRIPTOR_SIZE))
                fcntl.ioctl(fd, HIDIOCGRDESC, desc_buf)
                rdesc = bytes(desc_buf[4 : 4 + min(desc_size, HID_MAX_DESCRIPTOR_SIZE)])
            finally:
                os.close(fd)
        except OSError:
            continue

        found.append(
            PhysicalController(
                hidraw_path=dev_path,
                name=canonical_name,
                vid=vid,
                pid=pid,
                model=model,
                uniq=hid_uniq,
                bus=bus or BUS_BLUETOOTH,
                report_descriptor=rdesc,
            )
        )
    return found


def _get_feature(fd: int, report_id: int) -> bytes:
    buf = bytearray(256)
    buf[0] = report_id
    # HIDIOCGFEATURE(256) = _IOWR('H', 0x07, 256)
    n = fcntl.ioctl(fd, 0xC1004807, buf)
    return bytes(buf[: n if isinstance(n, int) and n > 0 else len(buf)])


def _set_feature(fd: int, report: bytes) -> None:
    # HIDIOCSFEATURE(len) = _IOWR('H', 0x06, len)
    fcntl.ioctl(fd, (3 << 30) | (len(report) << 16) | (ord("H") << 8) | 0x06, bytearray(report))


def read_battery_voltage(fd: int, bluetooth: bool) -> int | None:
    """Ask a DualSense for its battery voltage in mV. Blocks; None if it does not answer."""
    try:
        _set_feature(fd, build_battery_voltage_request(bluetooth))
        for _ in range(5):
            millivolts = parse_battery_voltage_reply(_get_feature(fd, TEST_RESULT_REPORT))
            if millivolts is not None:
                return millivolts
            time.sleep(0.01)
    except OSError:
        pass
    return None


def load_config_file(path: Path | None) -> tuple[PowerConfig, str, int]:
    cfg = PowerConfig()
    host = "127.0.0.1"
    port = 8741
    if not path or not path.exists():
        return cfg, host, port
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    srv = raw.get("server", {})
    host = str(srv.get("host", host))
    port = int(srv.get("port", port))
    merged = {}
    merged.update(raw.get("relay", {}))
    merged.update(raw.get("power", {}))
    cfg.update(merged)
    return cfg, host, port


class RelayDaemon:
    """Manages active controller relay, power policy, simulation mode, and telemetry logs."""

    def __init__(self, config: PowerConfig, *, simulate: bool = False) -> None:
        self.lock = threading.Lock()
        self.config = config
        self.policy = PowerPolicy(config)
        self.battery = BatteryTracker(db_path=":memory:" if simulate else None or (Path.home() / ".local" / "share" / "psctrl" / "battery.db"))
        self.simulate = simulate
        self.running = True
        self.logs: deque[dict] = deque(maxlen=60)

        self.active_ctrl: PhysicalController | None = None
        self._phys_fd: int = -1
        self._uhid: UhidDevice | None = None
        self._xbox: XboxUinputDevice | None = None
        self._random_mac: bytes | None = None  # set when preserve_uniq is off
        self._active_mode: str = config.output_mode
        self._last_state: UnifiedState | None = None
        self._last_sysfs_poll: float = 0.0
        self._voltage_mv: int | None = None
        self._voltage_failures: int = 0
        self._next_voltage_poll: float = 0.0
        self._voltage_thread: threading.Thread | None = None

        self.log("info", "psctrld initialized" + (" (simulation mode)" if simulate else ""))

    def log(self, level: str, message: str) -> None:
        self.logs.appendleft({
            "ts": time.strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        })

    def get_status(self) -> dict:
        with self.lock:
            ctrl = None
            if self.active_ctrl:
                ctrl = {
                    "name": self.active_ctrl.name,
                    "model": self.active_ctrl.model.value,
                    "vid": f"{self.active_ctrl.vid:04X}",
                    "pid": f"{self.active_ctrl.pid:04X}",
                    "uniq": self.active_ctrl.uniq,
                    "hidraw_path": self.active_ctrl.hidraw_path,
                    "bus": "bluetooth" if self.active_ctrl.bus == BUS_BLUETOOTH else "usb",
                }
            idle_s = round(self.policy.idle_seconds(), 1)
            rem_s = max(0.0, self.config.idle_timeout_seconds - idle_s) if self.config.idle_disconnect_enabled else None
            stats = self.policy.stats
            return {
                "version": __version__,
                "simulate": self.simulate,
                "controller": ctrl,
                "active_mode": self._active_mode,
                "config": self.config.to_dict(),
                "battery_tracking": self._battery_summary_locked(),
                "telemetry": {
                    "battery_pct": stats.battery_pct,
                    "charging": stats.charging,
                    "voltage_mv": self._voltage_mv,
                    "input_packets": stats.input_packets,
                    "output_packets_received": stats.output_packets_received,
                    "output_packets_sent": stats.output_packets_sent,
                    "output_packets_deduped": stats.output_packets_deduped,
                    "output_packets_throttled": stats.output_packets_throttled,
                    "idle_disconnects": stats.idle_disconnects,
                    "input_hz": stats.input_hz,
                    "output_hz": stats.output_hz,
                    "idle_seconds": idle_s,
                    "idle_remaining_seconds": round(rem_s, 1) if rem_s is not None else None,
                    "effective_lightbar_pct": round(self.policy.effective_lightbar_scale() * 100),
                },
                "logs": list(self.logs),
            }

    def _battery_summary_locked(self) -> dict:
        mac = self.active_ctrl.uniq if self.active_ctrl else None
        return self.battery.get_summary(mac, self.config.battery_capacity_mah).to_dict()

    def _maybe_poll_voltage_locked(self) -> None:
        """Start a voltage read when one is due.

        It runs on its own thread and descriptor because a Bluetooth feature report
        round trip would otherwise hold up input.
        """
        ctrl = self.active_ctrl
        if not ctrl or self._phys_fd < 0 or not self.config.read_battery_voltage:
            return
        if not supports_battery_voltage(ctrl.model) or self._voltage_failures >= VOLTAGE_MAX_FAILURES:
            return
        now = time.monotonic()
        if now < self._next_voltage_poll or (self._voltage_thread and self._voltage_thread.is_alive()):
            return
        self._next_voltage_poll = now + VOLTAGE_POLL_SECONDS
        fd = os.dup(self._phys_fd)
        self._voltage_thread = threading.Thread(target=self._voltage_worker, args=(ctrl, fd), daemon=True)
        self._voltage_thread.start()

    def _voltage_worker(self, ctrl: PhysicalController, fd: int) -> None:
        try:
            millivolts = read_battery_voltage(fd, ctrl.bus == BUS_BLUETOOTH)
        finally:
            os.close(fd)
        with self.lock:
            if self.active_ctrl is not ctrl or not self.config.read_battery_voltage:
                return
            self._voltage_mv = millivolts
            if millivolts is not None:
                self._voltage_failures = 0
                return
            self._voltage_failures += 1
            if self._voltage_failures == VOLTAGE_MAX_FAILURES:
                self.log("info", "Controller does not report battery voltage; not asking again until it reconnects")

    def update_config(self, patch: dict) -> dict:
        with self.lock:
            changed = self.config.update(patch)
            if changed:
                self.log("info", f"Updated toggles: {', '.join(changed)}")
            if "read_battery_voltage" in changed:
                self._voltage_failures = 0
                self._next_voltage_poll = 0.0
                if not self.config.read_battery_voltage:
                    self._voltage_mv = None
            if "output_mode" in changed:
                self._switch_output_mode_locked(self.config.output_mode)
        return self.get_status()

    def get_battery(self, limit: int = 120) -> dict:
        with self.lock:
            mac = self.active_ctrl.uniq if self.active_ctrl else None
            return {
                "summary": self._battery_summary_locked(),
                "history": self.battery.get_history(mac=mac, limit=limit),
            }

    def clear_battery(self) -> dict:
        with self.lock:
            mac = self.active_ctrl.uniq if self.active_ctrl else None
            self.battery.clear(mac)
            self.log("info", "Battery history cleared")
            return {"summary": self._battery_summary_locked(), "history": []}

    def reset_stats(self) -> dict:
        with self.lock:
            self.policy.stats.reset()
            self.log("info", "Telemetry counters reset")
        return self.get_status()

    def manual_disconnect(self) -> dict:
        with self.lock:
            if not self.active_ctrl:
                return {"ok": False, "message": "No active controller connected"}
            mac = self.active_ctrl.uniq
            if self.simulate:
                self.policy.stats.idle_disconnects += 1
                self.log("warn", f"[SIM] Disconnected {mac} (power off)")
                return {"ok": True, "message": f"[SIM] Sent BlueZ Disconnect to {mac}"}
        ok, msg = disconnect_bluetooth_device(mac)
        with self.lock:
            self.log("warn" if ok else "error", msg)
            if ok:
                self.policy.stats.idle_disconnects += 1
                self._teardown_hardware_locked()
        return {"ok": ok, "message": msg}

    def _switch_output_mode_locked(self, mode: str) -> None:
        self._active_mode = mode
        if self.simulate or not self.active_ctrl:
            self.log("info", f"Output mode switched to '{mode}'")
            return
        self._close_virtual_locked()
        try:
            self._open_virtual_locked(self.active_ctrl)
        except OSError as exc:
            self.log("error", f"Failed to create virtual device in '{mode}' mode: {exc}")
            self._teardown_hardware_locked()  # the relay loop will retry
            return
        self.log("info", f"Re-registered virtual device in '{mode}' mode")

    def _open_virtual_locked(self, ctrl: PhysicalController) -> None:
        if self.config.output_mode == "xbox":
            self._xbox = XboxUinputDevice()
            self.log("info", "Created virtual Xbox 360 Controller (045E:028E) via /dev/uinput")
        else:
            pid = ctrl.pid
            name = ctrl.name
            if self.config.spoof_edge_as_dualsense and ctrl.model == ControllerModel.DUALSENSE_EDGE:
                pid = 0x0CE6
                name = "Sony Interactive Entertainment DualSense Wireless Controller"
            # Random MACs are locally administered unicast (low bits of the first byte = 10)
            self._random_mac = None if self.config.preserve_uniq else bytes([random.randrange(256) & 0xFC | 0x02]) + random.randbytes(5)
            uniq = virtual_uniq(ctrl.uniq, self._random_mac)
            self._uhid = UhidDevice(
                name=name,
                vendor=SONY_VID,
                product=pid,
                report_descriptor=ctrl.report_descriptor,
                uniq=uniq,
                bus=ctrl.bus,
            )
            self.log("info", f"Created virtual Sony device ({SONY_VID:04X}:{pid:04X}, uniq={uniq}) via /dev/uhid")

    def _close_virtual_locked(self) -> None:
        if self._uhid:
            self._uhid.close()
            self._uhid = None
        if self._xbox:
            self._xbox.close()
            self._xbox = None

    def _teardown_hardware_locked(self) -> None:
        self._close_virtual_locked()
        if self._phys_fd >= 0:
            try:
                os.close(self._phys_fd)
            except OSError:
                pass
            self._phys_fd = -1
        self.active_ctrl = None
        self._last_state = None
        self._voltage_mv = None
        self._voltage_failures = 0
        self._next_voltage_poll = 0.0

    def run_loop(self) -> None:
        if self.simulate:
            self._run_simulation()
        else:
            self._run_hardware()

    def _run_simulation(self) -> None:
        with self.lock:
            self.active_ctrl = PhysicalController(
                hidraw_path="/dev/hidraw-sim",
                name="Sony Interactive Entertainment DualSense Wireless Controller",
                vid=SONY_VID,
                pid=0x0CE6,
                model=ControllerModel.DUALSENSE,
                uniq="A4:AE:12:4C:9B:02",
                bus=BUS_BLUETOOTH,
                report_descriptor=b"",
            )
            self.policy.stats.battery_pct = 74
            self.policy.stats.charging = False
            now_wall = time.time()
            self._voltage_mv = 3820
            for i in range(16):  # 75 minutes of play, one sample every 5 minutes
                pct = round(92 - i * 1.2)
                self.battery.record(
                    mac="A4:AE:12:4C:9B:02",
                    model="dualsense",
                    battery_pct=pct,
                    charging=False,
                    output_mode=self._active_mode,
                    lightbar_pct=round(self.policy.effective_lightbar_scale() * 100),
                    input_hz=20.0,
                    output_hz=10.0,
                    voltage_mv=3980 - i * 11,
                    now=now_wall - (15 - i) * 300.0,
                    force=True,
                )
            self.log("info", "Simulated DualSense attached (MAC A4:AE:12:4C:9B:02)")

        tick = 0
        while self.running:
            time.sleep(0.05)  # 20 Hz simulation tick
            tick += 1
            with self.lock:
                # Simulate occasional gentle stick drift vs real input
                moving = (tick % 80) < 35
                state = UnifiedState(
                    lx=0.42 if moving else random.uniform(-0.02, 0.02),
                    ly=-0.18 if moving else random.uniform(-0.02, 0.02),
                    cross=moving and (tick % 10 == 0),
                    battery_pct=max(5, 74 - (tick // 600)),
                    charging=False,
                )
                self.policy.record_input(state)
                if tick % 100 == 0:
                    self.battery.record(
                        mac="A4:AE:12:4C:9B:02",
                        model="dualsense",
                        battery_pct=state.battery_pct,
                        charging=state.charging,
                        output_mode=self._active_mode,
                        lightbar_pct=round(self.policy.effective_lightbar_scale() * 100),
                        input_hz=self.policy.stats.input_hz,
                        output_hz=self.policy.stats.output_hz,
                        voltage_mv=self._voltage_mv,
                    )
                # Simulate outbound LED/rumble packets from Steam Input
                if tick % 2 == 0:
                    scale = self.policy.effective_lightbar_scale()
                    dummy_out = f"led:{round(scale * 255)}:rumble:{0 if self.config.suppress_rumble else (tick // 20 % 2)}".encode()
                    self.policy.should_send_output(dummy_out)

    def _run_hardware(self) -> None:
        while self.running:
            try:
                self._relay_until_stopped()
            except Exception as exc:  # keep the daemon alive; re-attach from scratch
                with self.lock:
                    self.log("error", f"Relay error, re-attaching: {exc}")
                    self._teardown_hardware_locked()
                time.sleep(2.0)
        with self.lock:
            self._teardown_hardware_locked()

    def _relay_until_stopped(self) -> None:
        next_disconnect_try = 0.0
        while self.running:
            if not self.active_ctrl:
                candidates = discover_sony_controllers()
                if candidates:
                    ctrl = candidates[0]
                    try:
                        fd = os.open(ctrl.hidraw_path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
                        with self.lock:
                            self.active_ctrl = ctrl
                            self._phys_fd = fd
                            self._last_sysfs_poll = 0.0
                            self.policy.on_attach()
                            self._open_virtual_locked(ctrl)
                            self.log("info", f"Attached {ctrl.name} ({ctrl.hidraw_path}, uniq={ctrl.uniq})")
                    except OSError as exc:
                        with self.lock:
                            self.log("error", f"Failed to attach {ctrl.hidraw_path}: {exc}")
                            self._teardown_hardware_locked()
                        time.sleep(2.0)
                        continue
                else:
                    time.sleep(1.5)
                    continue

            fds = [self._phys_fd]
            if self._uhid and self._uhid.fd >= 0:
                fds.append(self._uhid.fd)

            try:
                # Wake sooner while a throttled output report is waiting
                timeout = 0.01 if self.policy.has_pending_output() else 0.25
                readable, _, _ = select.select(fds, [], [], timeout)
            except (OSError, ValueError):
                with self.lock:
                    self._teardown_hardware_locked()
                continue

            should_disconnect_mac: str | None = None
            with self.lock:
                if self._phys_fd in readable:
                    try:
                        raw = os.read(self._phys_fd, 256)
                    except OSError:
                        self.log("warn", "Physical controller disconnected")
                        self._teardown_hardware_locked()
                        continue

                    if raw and self.active_ctrl:
                        state = parse_input_report(self.active_ctrl.model, raw)
                        idle_fired = self.policy.record_input(state)
                        self._last_state = state
                        if state is not None and state.battery_pct is not None:
                            self.battery.record(
                                mac=self.active_ctrl.uniq,
                                model=self.active_ctrl.model.value,
                                battery_pct=state.battery_pct,
                                charging=state.charging,
                                output_mode=self._active_mode,
                                lightbar_pct=round(self.policy.effective_lightbar_scale() * 100),
                                input_hz=self.policy.stats.input_hz,
                                output_hz=self.policy.stats.output_hz,
                                voltage_mv=self._voltage_mv,
                            )

                        if self._active_mode == "xbox" and self._xbox and state is not None:
                            self._xbox.send_state(state)
                        elif self._uhid:
                            out_raw = mask_input_imu(self.active_ctrl.model, raw) if self.config.suppress_imu else raw
                            self._uhid.send_input(out_raw)

                        if idle_fired and self.active_ctrl.bus == BUS_BLUETOOTH and time.monotonic() >= next_disconnect_try:
                            should_disconnect_mac = self.active_ctrl.uniq

                if self._uhid and self._uhid.fd in readable and self.active_ctrl:
                    for ev_kind, payload in self._uhid.read_events():
                        if ev_kind == "output":
                            transformed = transform_output_report(
                                self.active_ctrl.model,
                                payload,
                                lightbar_scale=self.policy.effective_lightbar_scale(),
                                suppress_rumble=self.config.suppress_rumble,
                                release_adaptive_triggers=self.config.release_adaptive_triggers,
                            )
                            if self.policy.should_send_output(transformed):
                                try:
                                    os.write(self._phys_fd, transformed)
                                except OSError:
                                    pass
                        elif ev_kind == "get_report":
                            req_id, rnum = struct.unpack_from("<IB", payload, 0)
                            try:
                                report = rewrite_mac_report(self.active_ctrl.model, _get_feature(self._phys_fd, rnum), self._random_mac)
                                self._uhid.reply_get_report(req_id, 0, report)
                            except OSError as exc:
                                self._uhid.reply_get_report(req_id, exc.errno or 5, b"")
                        elif ev_kind == "set_report":
                            req_id, _rnum, _rtype, rsize = struct.unpack_from("<IBBH", payload, 0)
                            rbytes = payload[8 : 8 + min(rsize, 4096)]
                            try:
                                _set_feature(self._phys_fd, rbytes)
                                self._uhid.reply_set_report(req_id, 0)
                            except OSError as exc:
                                self._uhid.reply_set_report(req_id, exc.errno or 5)

                self._maybe_poll_voltage_locked()
                pending = self.policy.take_pending_output() if self._phys_fd >= 0 else None
                if pending is not None:
                    try:
                        os.write(self._phys_fd, pending)
                    except OSError:
                        pass

            now_mono = time.monotonic()
            # Only fall back to sysfs when input reports carry no battery level: the
            # two sources round differently and would alternate in the history.
            ctrl = self.active_ctrl
            state = self._last_state
            if ctrl and (state is None or state.battery_pct is None) and (now_mono - self._last_sysfs_poll) >= 10.0:
                self._last_sysfs_poll = now_mono
                sys_pct, sys_chg = read_sysfs_battery(ctrl.uniq)
                if sys_pct is not None:
                    with self.lock:
                        self.policy.stats.battery_pct = sys_pct
                        self.policy.stats.charging = sys_chg
                        self.battery.record(
                            mac=ctrl.uniq,
                            model=ctrl.model.value,
                            battery_pct=sys_pct,
                            charging=sys_chg,
                            output_mode=self._active_mode,
                            lightbar_pct=round(self.policy.effective_lightbar_scale() * 100),
                            input_hz=self.policy.stats.input_hz,
                            output_hz=self.policy.stats.output_hz,
                        )

            if should_disconnect_mac:
                ok, msg = disconnect_bluetooth_device(should_disconnect_mac)
                with self.lock:
                    self.log("warn", f"Idle timeout reached — {msg}")
                    if ok:
                        self.policy.stats.idle_disconnects += 1
                        self._teardown_hardware_locked()
                    else:
                        next_disconnect_try = time.monotonic() + 30.0


def make_http_handler(daemon: RelayDaemon):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/" or self.path.startswith("/index.html"):
                html = WEB_INDEX_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if self.path == "/api/status":
                self._send_json(200, daemon.get_status())
                return
            if self.path.startswith("/api/battery"):
                limit = 120
                if "limit=" in self.path:
                    try:
                        limit = int(self.path.split("limit=", 1)[1].split("&", 1)[0])
                    except ValueError:
                        pass
                self._send_json(200, daemon.get_battery(limit=limit))
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            # Browsers send Origin on cross-site POSTs; don't let other sites drive the API
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
                self._send_json(403, {"error": "Cross-origin request refused"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"error": "Expected a JSON object"})
                return

            if self.path == "/api/config":
                try:
                    self._send_json(200, daemon.update_config(body))
                except (TypeError, ValueError, OverflowError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/disconnect":
                self._send_json(200, daemon.manual_disconnect())
                return
            if self.path == "/api/reset-stats":
                self._send_json(200, daemon.reset_stats())
                return
            if self.path == "/api/battery/clear":
                self._send_json(200, daemon.clear_battery())
                return
            self._send_json(404, {"error": "Not found"})

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="psctrld", description="PlayStation controller power & relay daemon")
    parser.add_argument("--config", type=Path, default=None, help="Path to TOML config file")
    parser.add_argument("--host", default=None, help="Bind host for web monitor & API")
    parser.add_argument("--port", type=int, default=None, help="Bind port for web monitor & API")
    parser.add_argument("--simulate", action="store_true", help="Run with a simulated DualSense controller")
    args = parser.parse_args(argv)

    cfg, host, port = load_config_file(args.config)
    if args.host:
        host = args.host
    if args.port:
        port = args.port

    daemon = RelayDaemon(cfg, simulate=args.simulate)
    server = http.server.ThreadingHTTPServer((host, port), make_http_handler(daemon))

    def _stop(_sig, _frame) -> None:
        daemon.running = False
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    worker = threading.Thread(target=daemon.run_loop, daemon=True)
    worker.start()

    print(f"psctrld web monitor running at http://{host}:{port}")
    try:
        server.serve_forever()
    finally:
        daemon.running = False
        worker.join(timeout=2.0)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
