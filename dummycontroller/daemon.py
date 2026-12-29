"""DummyController daemon — Linux controller relay daemon with live web monitor and REST API."""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterator
from dataclasses import replace
import http.server
import os
from pathlib import Path
import random
import select
import signal
import struct
import sys
import threading
import time

from . import __version__, from_psctrl, gamepads, settings_menu, simulation
from .battery import DEFAULT_DB_PATH, BatteryTracker, read_sysfs_battery
from .combos import ComboWatcher
from .config_file import load_config_file, save_settings
from .controllers import PhysicalController, discover_controllers, get_feature, read_battery_voltage, set_feature
from .effects import Effects
from .hide_watch import HideWatch
from .hiding import ControllerHider
from .live_input import KEEPALIVE_SECONDS, InputWatcher
from .power import PowerConfig, PowerPolicy, disconnect_bluetooth_device
from .protocol import (
    ControllerModel,
    SONY_VID,
    UnifiedState,
    mask_input_imu,
    output_report_color,
    parse_color,
    parse_input_report,
    rewrite_mac_report,
    supports_battery_voltage,
    transform_output_report,
    virtual_uniq,
)
from .rgb_sources import RgbFollower
from .virtual_devices import BUS_BLUETOOTH, UhidDevice, XboxUinputDevice
from .web_api import make_http_handler

VOLTAGE_POLL_SECONDS = 60.0
VOLTAGE_MAX_FAILURES = 3

STATUS_CHECK_SECONDS = 0.25  # how soon other apps hear of a change
# Other apps switch these for a game or a moment, so they last until a restart. The rest is written to the config file
NOT_SAVED = {"output_mode"}


class RelayDaemon(Effects, HideWatch):
    """Manages active controller relay, power policy, simulation mode, and telemetry logs."""

    def __init__(self, config: PowerConfig, *, simulate: bool = False, config_path: Path | None = None) -> None:
        self.lock = threading.Lock()
        self.config = config
        self.config_path = config_path
        self.policy = PowerPolicy(config)
        if not simulate:
            from_psctrl.bring_history(DEFAULT_DB_PATH)
        self.battery = BatteryTracker(db_path=":memory:" if simulate else DEFAULT_DB_PATH)
        self.combos = ComboWatcher()
        self.simulate = simulate
        self.running = True
        self.logs: deque[dict] = deque(maxlen=60)

        self.active_ctrl: PhysicalController | None = None
        self._phys_fd: int = -1
        self._pad: gamepads.Gamepad | None = None  # an Xbox or Switch controller; it uses _phys_fd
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
        self._hider = ControllerHider()
        self._next_hide_try: float = 0.0
        self._hide_error: str | None = None
        self._hiding: bool = False
        self._hide_changed: bool = False
        self._failed_helper: tuple[int, int] | None = None
        self._next_helper_check: float = 0.0
        self._next_hide_check: float = 0.0
        self._hide_checker: threading.Thread | None = None
        self._game_color: tuple[int, int, int] | None = None
        self._lightbar_sent: tuple[int, int, int] | None = None
        self._lightbar_resend: list[float] = []
        self._lightbar_seq: int = 0
        self.live_input = InputWatcher()
        self._flash: tuple[tuple[int, int, int], float] | None = None  # color, when it ends
        self._effect_over: str = config.lightbar_color  # the color setting that goes with the effect
        self._effect_step: tuple[int, tuple[int, int, int]] | None = None
        self.rgb = RgbFollower()
        self._pushed: tuple[float, float] = (0.0, 0.0)  # how hard buttons are pressed, fading out; as of when
        self._rumble: tuple[int, float] | None = None  # strength 0-255, when it ends
        self._rumble_sent = 0

        self.log("info", "DummyController started" + (" (simulation mode)" if simulate else ""))

    def log(self, level: str, message: str) -> None:
        self.logs.appendleft({
            "ts": time.strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        })

    def events(self) -> Iterator[dict | None]:
        """For other apps: {"status": ...} now and after every change, {"combo": ...} when one is pressed. None now and then,
        to notice listeners that left."""
        seq, last, said = self.combos.wait(None, 0)["seq"], None, 0.0
        while True:
            with self.lock:  # not the packet counters and timers of get_status(): those change all the time
                ctrl, stats = self.active_ctrl, self.policy.stats
                now = {
                    "controller": {"name": ctrl.name, "model": ctrl.model.value} if ctrl else None,
                    "telemetry": {"battery_pct": stats.battery_pct, "charging": stats.charging},
                    "config": self.config.to_dict(),
                    "hide_error": self._hide_error,
                }
            if now != last:
                last, said = now, time.monotonic()
                yield {"status": now}
            pressed = self.combos.wait(seq, STATUS_CHECK_SECONDS)  # answers at once when one is pressed
            seq = pressed["seq"]
            for combo in pressed["combos"]:
                yield {"combo": combo}
            if time.monotonic() - said >= KEEPALIVE_SECONDS:
                said = time.monotonic()
                yield None

    def get_status(self) -> dict:
        with self.lock:
            ctrl = None
            if self.active_ctrl:
                ctrl = {
                    "name": self.active_ctrl.name,
                    "model": self.active_ctrl.model.value,
                    "short_name": settings_menu.NAMES.get(self.active_ctrl.model, self.active_ctrl.name),
                    "picture": settings_menu.PICTURES.get(self.active_ctrl.model, settings_menu.PLAIN_PICTURE),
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
                "active_mode": self._mode_locked(),
                "physical_hidden": self._hiding and not self._hide_error,
                "hide_error": self._hide_error,
                "config": self.config.to_dict(),
                # What it can do; None without a controller. The menu goes by this
                "capabilities": settings_menu.capabilities(
                    self.active_ctrl.model, self.active_ctrl.bus == BUS_BLUETOOTH, self.policy.stats.battery_pct is not None
                ) if self.active_ctrl else None,
                "rgb": self.rgb.status(),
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
                    "lightbar_color": "#%02x%02x%02x" % tuple(self.live_input.lightbar) if self.live_input.lightbar else None,
                },
                "logs": list(self.logs),
            }

    def _mode_locked(self) -> str:
        """What games see. Only a PlayStation controller can be shown as one."""
        return "xbox" if self.active_ctrl and self.active_ctrl.model in gamepads.MODELS else self._active_mode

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
            if "hide_physical_controller" in changed:
                self._next_hide_try = 0.0
                self._hide_changed = True
            if "lightbar_effect" in patch or "lightbar_source" in patch:
                self._effect_over = self.config.lightbar_color
            if any(key.startswith("lightbar_") for key in changed):
                self._effect_step = None
            if "lightbar_color" in changed:
                # Again a moment later, in case a throttled report still has the old color
                self._lightbar_resend = [time.monotonic() + 0.5]
            to_save = {k: getattr(self.config, k) for k in changed if k not in NOT_SAVED}
            if to_save and self.config_path:
                try:
                    save_settings(self.config_path, to_save)
                except (OSError, ValueError) as exc:
                    self.log("warn", f"Could not save {', '.join(to_save)} to {self.config_path}: {exc}")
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
        if self._pad:
            self.log("info", f"Output mode is now '{mode}'. It's for PlayStation controllers: this one stays an Xbox controller")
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
        if self.config.output_mode == "xbox" or ctrl.model in gamepads.MODELS:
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
        self._pad = None
        self.active_ctrl = None
        self._last_state = None
        self.live_input.update(None)
        self._flash = self._rumble = None
        self._rumble_sent = 0
        self.rgb.follow("own")
        self._game_color = None
        self._lightbar_sent = None
        self._voltage_mv = None
        self._voltage_failures = 0
        self._next_voltage_poll = 0.0

    def run_loop(self) -> None:
        if self.simulate:
            simulation.run(self)
        else:
            self._run_hardware()

    def _for_game(self, state: UnifiedState) -> UnifiedState:
        if not self.config.switch_buttons_by_label or not self._pad or self._pad.model != ControllerModel.SWITCH_PRO:
            return state
        return replace(state, cross=state.circle, circle=state.cross, square=state.triangle, triangle=state.square)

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
        self._hider.release()

    def _open_controller(self, ctrl: PhysicalController) -> int:
        if self._hiding:
            try:
                return self._hider.open(ctrl.hidraw_path)
            except OSError:
                # A helper from before 0.7 only knows PlayStation controllers. We grab the others anyway
                if ctrl.model not in gamepads.MODELS or not os.access(ctrl.hidraw_path, os.R_OK | os.W_OK):
                    raise
        return os.open(ctrl.hidraw_path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)

    def _attach(self) -> bool:
        """Take the first controller there is. Waits a moment when that doesn't work out."""
        candidates = discover_controllers()
        if not candidates:
            time.sleep(1.5)
            return False
        ctrl = candidates[0]
        try:
            fd = self._open_controller(ctrl)
            with self.lock:
                self.active_ctrl = ctrl
                self._phys_fd = fd
                if ctrl.model in gamepads.MODELS:
                    self._pad = gamepads.Gamepad(fd, ctrl.model)
                    self._last_state = self._pad.state
                    self.live_input.update(self._last_state, ctrl.model.value)
                self._last_sysfs_poll = 0.0
                self.policy.on_attach()
                self.combos.reset()
                self._next_hide_check = time.monotonic() + 2.0
                # The kernel driver sets its own color while it starts up
                self._lightbar_resend = [time.monotonic() + s for s in (1.0, 3.0)]
                self._open_virtual_locked(ctrl)
                self.log("info", f"Attached {ctrl.name} ({ctrl.hidraw_path}, uniq={ctrl.uniq})")
        except OSError as exc:
            with self.lock:
                self.log("error", f"Failed to attach {ctrl.hidraw_path}: {exc}")
                self._teardown_hardware_locked()
            time.sleep(2.0)
            return False
        return True

    def _wait_for_input(self) -> list[int] | None:
        """The descriptors with something to read, after a short while at most. None when the controller is gone."""
        fds = [self._phys_fd]
        if self._uhid and self._uhid.fd >= 0:
            fds.append(self._uhid.fd)
        if self._xbox:
            fds.append(self._xbox.fd)

        try:
            # Wake sooner while a throttled output report is waiting
            if self.policy.has_pending_output():
                timeout = 0.01
            elif self._pad or self._rumble_sent or self._flash or self.config.lightbar_effect != "none" or self.config.lightbar_source != "own":
                timeout = 0.03  # rumbles, flashes and effects have to start and end on time, and the controller may send nothing meanwhile
            else:
                timeout = 0.25
            return select.select(fds, [], [], timeout)[0]
        except (OSError, ValueError):
            with self.lock:
                self._teardown_hardware_locked()
            return None

    def _answer_game_locked(self) -> None:
        """What the game or Steam sends to the virtual PlayStation controller: light and rumble, and questions about it."""
        for ev_kind, payload in self._uhid.read_events():
            if ev_kind == "output":
                game_color = output_report_color(self.active_ctrl.model, payload)
                flash = self._flash_color_locked()
                transformed = transform_output_report(
                    self.active_ctrl.model,
                    payload,
                    lightbar_scale=1.0 if flash else self.policy.effective_lightbar_scale(),
                    lightbar_color=flash or self._effect_color_locked() or parse_color(self.config.lightbar_color),
                    suppress_rumble=self.config.suppress_rumble,
                    release_adaptive_triggers=self.config.release_adaptive_triggers,
                    rumble=self._rumble[0] if self._rumble else 0,
                )
                if game_color is not None:
                    self._game_color = game_color
                    self._lightbar_sent = output_report_color(self.active_ctrl.model, transformed)
                if self.policy.should_send_output(transformed):
                    try:
                        os.write(self._phys_fd, transformed)
                    except OSError:
                        pass
            elif ev_kind == "get_report":
                req_id, rnum = struct.unpack_from("<IB", payload, 0)
                try:
                    report = rewrite_mac_report(self.active_ctrl.model, get_feature(self._phys_fd, rnum), self._random_mac)
                    self._uhid.reply_get_report(req_id, 0, report)
                except OSError as exc:
                    self._uhid.reply_get_report(req_id, exc.errno or 5, b"")
            elif ev_kind == "set_report":
                req_id, _rnum, _rtype, rsize = struct.unpack_from("<IBBH", payload, 0)
                rbytes = payload[8 : 8 + min(rsize, 4096)]
                try:
                    set_feature(self._phys_fd, rbytes)
                    self._uhid.reply_set_report(req_id, 0)
                except OSError as exc:
                    self._uhid.reply_set_report(req_id, exc.errno or 5)

    def _maybe_poll_sysfs(self, now_mono: float) -> None:
        """The battery level from the system, for controllers that don't send it."""
        # Only fall back to sysfs when input reports carry no battery level: the
        # two sources round differently and would alternate in the history.
        ctrl = self.active_ctrl
        state = self._last_state
        if ctrl and (state is None or state.battery_pct is None) and (now_mono - self._last_sysfs_poll) >= 10.0:
            self._last_sysfs_poll = now_mono
            sys_pct, sys_chg = gamepads.read_battery(ctrl.hidraw_path) if self._pad else read_sysfs_battery(ctrl.uniq)
            if sys_pct is not None:
                with self.lock:
                    self.policy.stats.battery_pct = sys_pct
                    self.policy.stats.charging = sys_chg
                    self._record_battery_locked(ctrl, sys_pct, sys_chg)

    def _record_battery_locked(self, ctrl: PhysicalController, pct: int, charging: bool, voltage_mv: int | None = None) -> None:
        self.battery.record(
            mac=ctrl.uniq,
            model=ctrl.model.value,
            battery_pct=pct,
            charging=charging,
            output_mode=self._mode_locked(),
            lightbar_pct=round(self.policy.effective_lightbar_scale() * 100),
            input_hz=self.policy.stats.input_hz,
            output_hz=self.policy.stats.output_hz,
            voltage_mv=voltage_mv,
        )

    def _relay_until_stopped(self) -> None:
        next_disconnect_try = 0.0
        while self.running:
            self._retry_hiding()
            if not self.active_ctrl or self._hide_changed:
                self._hide_changed = False
                self._update_hiding()
            if not self.active_ctrl and not self._attach():
                continue

            readable = self._wait_for_input()
            if readable is None:
                continue

            should_disconnect_mac: str | None = None
            with self.lock:
                if self._pad and self._phys_fd not in readable:  # it only speaks up when something changes
                    if self.policy.idle_expired(self._last_state) and self.active_ctrl.bus == BUS_BLUETOOTH and time.monotonic() >= next_disconnect_try:
                        should_disconnect_mac = self.active_ctrl.uniq
                if self._phys_fd in readable:
                    try:
                        raw = b"" if self._pad else os.read(self._phys_fd, 256)
                        state = self._pad.read() if self._pad else None
                    except OSError:
                        self.log("warn", "Physical controller disconnected")
                        self._teardown_hardware_locked()
                        continue

                    if (raw or state) and self.active_ctrl:
                        if raw:
                            state = parse_input_report(self.active_ctrl.model, raw)
                        idle_fired = self.policy.record_input(state)
                        self.combos.update(state)
                        self._last_state = state
                        if state is not None:
                            self.live_input.update(state, self.active_ctrl.model.value)
                        if state is not None and state.battery_pct is not None:
                            self._record_battery_locked(self.active_ctrl, state.battery_pct, state.charging, self._voltage_mv)

                        if self._xbox and state is not None:
                            self._xbox.send_state(self._for_game(state))
                        elif self._uhid:
                            out_raw = mask_input_imu(self.active_ctrl.model, raw) if self.config.suppress_imu else raw
                            self._uhid.send_input(out_raw)

                        if idle_fired and self.active_ctrl.bus == BUS_BLUETOOTH and time.monotonic() >= next_disconnect_try:
                            should_disconnect_mac = self.active_ctrl.uniq

                if self._xbox and self._xbox.fd in readable:
                    self._xbox.read_rumble()

                if self._uhid and self._uhid.fd in readable and self.active_ctrl:
                    self._answer_game_locked()

                self._maybe_poll_voltage_locked()
                pending = self.policy.take_pending_output() if self._phys_fd >= 0 else None
                if pending is not None:
                    try:
                        os.write(self._phys_fd, pending)
                    except OSError:
                        pass
                self._update_lightbar_locked()
                self._update_rumble_locked()

            now_mono = time.monotonic()
            if now_mono >= self._next_hide_check:
                self._next_hide_check = now_mono + 30.0
                self._start_hide_check()
            self._maybe_poll_sysfs(now_mono)

            if should_disconnect_mac:
                ok, msg = disconnect_bluetooth_device(should_disconnect_mac)
                with self.lock:
                    self.log("warn", f"Idle timeout reached — {msg}")
                    if ok:
                        self.policy.stats.idle_disconnects += 1
                        self._teardown_hardware_locked()
                    else:
                        next_disconnect_try = time.monotonic() + 30.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dummycontrollerd", description="PlayStation controller power & relay daemon")
    parser.add_argument("--config", type=Path, default=None, help="Path to TOML config file")
    parser.add_argument("--host", default=None, help="Bind host for web monitor & API")
    parser.add_argument("--port", type=int, default=None, help="Bind port for web monitor & API")
    parser.add_argument("--simulate", action="store_true", help="Run with a simulated DualSense controller")
    parser.add_argument("--stop-with-stdin", action="store_true", help="Stop when standard input closes (used by the GUI)")
    args = parser.parse_args(argv)

    if args.config:
        from_psctrl.bring_settings(args.config)
    cfg, host, port = load_config_file(args.config)
    if args.host:
        host = args.host
    if args.port:
        port = args.port

    daemon = RelayDaemon(cfg, simulate=args.simulate, config_path=args.config)
    server = http.server.ThreadingHTTPServer((host, port), make_http_handler(daemon))

    def _stop(_sig, _frame) -> None:
        daemon.running = False
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    worker = threading.Thread(target=daemon.run_loop, daemon=True)
    worker.start()

    if args.stop_with_stdin:
        def _wait_for_eof() -> None:
            sys.stdin.buffer.read()
            os.kill(os.getpid(), signal.SIGTERM)

        threading.Thread(target=_wait_for_eof, daemon=True).start()

    print(f"DummyController web page running at http://{host}:{port}")
    try:
        server.serve_forever()
    finally:
        daemon.running = False
        worker.join(timeout=2.0)
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
