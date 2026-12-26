"""Power management policy engine, packet deduplicator, rate limiter, and BlueZ disconnect helper."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import os
import re
import shutil
import subprocess
import sys
import time

from .lightbar import EFFECTS
from .protocol import UnifiedState


_CHOICES = {"lightbar_idle": ("keep", "dim", "off"), "lightbar_source": ("own", "openrgb", "signalrgb")}


@dataclass
class PowerConfig:
    """Mutable runtime toggles for relay & power-saving behavior."""

    output_mode: str = "sony"  # "sony" (uhid) or "xbox" (uinput)
    spoof_edge_as_dualsense: bool = True
    preserve_uniq: bool = True
    hide_physical_controller: bool = True
    switch_buttons_by_label: bool = False  # a Switch controller's A is the game's A, though it's on the right

    idle_disconnect_enabled: bool = True
    idle_timeout_seconds: int = 600
    stick_deadzone: float = 0.08

    lightbar_color: str = ""  # "#rrggbb", or "" for whatever Steam or the game sets
    lightbar_effect: str = "none"  # one of lightbar.EFFECTS
    lightbar_second_color: str = "#ff00ff"  # the other color of the "fade" effect
    lightbar_effect_speed_pct: int = 100
    lightbar_source: str = "own"  # or "openrgb" or "signalrgb", which then override the color and effect above
    openrgb_device: str = ""  # its name in OpenRGB; empty: the first one
    lightbar_brightness_pct: int = 25
    dim_on_low_battery: bool = True
    low_battery_threshold_pct: int = 20
    read_battery_voltage: bool = True
    battery_capacity_mah: int = 0  # 0 = use the original battery's rating for the model
    lightbar_idle: str = "off"  # what it does when nobody plays: "keep", "dim" or "off"
    lightbar_idle_seconds: int = 60
    lightbar_idle_dim_pct: int = 5
    lightbar_idle_off_seconds: int = 0  # how long after dimming it turns off; 0: it stays dim

    deduplicate_output_reports: bool = True
    output_rate_limit_hz: int = 20

    suppress_imu: bool = False
    suppress_rumble: bool = False
    release_adaptive_triggers: bool = True

    def update(self, patch: dict) -> list[str]:
        """Validate and apply partial config updates. Returns list of changed keys."""
        changed: list[str] = []
        if "lightbar_off_when_idle" in patch:  # the setting up to 0.7
            off = patch["lightbar_off_when_idle"]
            off = off.lower() in ("1", "true", "yes", "on") if isinstance(off, str) else bool(off)
            patch = {"lightbar_idle": "off" if off else "keep", **patch}
        for key, value in patch.items():
            if not hasattr(self, key):
                continue
            current = getattr(self, key)
            if isinstance(current, bool):
                coerced = bool(value) if not isinstance(value, str) else value.lower() in ("1", "true", "yes", "on")
            elif isinstance(current, int):
                coerced = int(value)
            elif isinstance(current, float):
                coerced = float(value)
            else:
                coerced = str(value)

            # Bounds validation
            if key == "output_mode":
                coerced = coerced.lower()
                if coerced not in ("sony", "xbox"):
                    raise ValueError("output_mode must be 'sony' or 'xbox'")
            elif key in ("lightbar_color", "lightbar_second_color"):
                coerced = coerced.strip().lower().lstrip("#")
                if coerced and not re.fullmatch(r"[0-9a-f]{6}", coerced):
                    raise ValueError(f"{key} must look like '#ff8800', or be empty")
                coerced = coerced and f"#{coerced}"
            elif key == "lightbar_effect":
                coerced = coerced.strip().lower()
                coerced = "none" if coerced in ("", "off", "false") else coerced
                if coerced not in EFFECTS:
                    raise ValueError(f"lightbar_effect must be one of: {', '.join(EFFECTS)}")
            elif key == "lightbar_effect_speed_pct":
                coerced = max(25, min(200, coerced))
            elif key == "idle_timeout_seconds":
                coerced = max(30, min(3600, coerced))
            elif key == "stick_deadzone":
                coerced = max(0.0, min(0.5, coerced))
            elif key in _CHOICES:
                coerced = coerced.strip().lower()
                if coerced not in _CHOICES[key]:
                    raise ValueError(f"{key} must be one of: {', '.join(_CHOICES[key])}")
            elif key == "lightbar_idle_seconds":
                coerced = max(5, min(3600, coerced))
            elif key == "lightbar_idle_off_seconds":
                coerced = max(0, min(3600, coerced))
            elif key in ("lightbar_idle_dim_pct", "lightbar_brightness_pct", "low_battery_threshold_pct"):
                coerced = max(0, min(100, coerced))
            elif key == "battery_capacity_mah":
                coerced = max(0, min(10000, coerced))
            elif key == "output_rate_limit_hz":
                coerced = max(0, min(250, coerced))

            if coerced != current:
                setattr(self, key, coerced)
                changed.append(key)
        return changed

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TelemetryStats:
    """Live packet and power-saving counters."""

    input_packets: int = 0
    output_packets_received: int = 0
    output_packets_sent: int = 0
    output_packets_deduped: int = 0
    output_packets_throttled: int = 0
    idle_disconnects: int = 0
    battery_pct: int | None = None
    charging: bool = False
    last_activity_ts: float = 0.0
    start_ts: float = 0.0
    input_hz: float = 0.0
    output_hz: float = 0.0

    def reset(self) -> None:
        now = time.monotonic()
        self.input_packets = 0
        self.output_packets_received = 0
        self.output_packets_sent = 0
        self.output_packets_deduped = 0
        self.output_packets_throttled = 0
        self.start_ts = now


class PowerPolicy:
    """Evaluates idle timers, lightbar scaling, and outbound report filtering."""

    def __init__(self, config: PowerConfig) -> None:
        self.config = config
        now = time.monotonic()
        self.stats = TelemetryStats(last_activity_ts=now, start_ts=now)
        self._last_output_payload: bytes | None = None
        self._last_output_sent_ts: float = 0.0
        self._pending_output: bytes | None = None
        self._rate_window_start: float = now
        self._rate_in_count: int = 0
        self._rate_out_count: int = 0

    def on_attach(self) -> None:
        """Reset per-connection state so a new controller starts with a fresh idle timer."""
        self.stats.last_activity_ts = time.monotonic()
        self.stats.battery_pct = None
        self.stats.charging = False
        self._last_output_payload = None
        self._last_output_sent_ts = 0.0
        self._pending_output = None

    def record_input(self, state: UnifiedState | None, now: float | None = None) -> bool:
        """Update activity timer and battery telemetry. Returns True if idle disconnect should fire."""
        ts = time.monotonic() if now is None else now
        self.stats.input_packets += 1
        self._rate_in_count += 1
        self._roll_hz_window(ts)

        if state is not None and state.battery_pct is not None:
            self.stats.battery_pct = state.battery_pct
            self.stats.charging = state.charging
        return self.idle_expired(state, ts)

    def idle_expired(self, state: UnifiedState | None, now: float | None = None) -> bool:
        """Whether the controller was left alone for too long, going by what is held right now."""
        ts = time.monotonic() if now is None else now
        if state is not None:
            if state.has_activity(self.config.stick_deadzone):
                self.stats.last_activity_ts = ts

        # Without a parsed state (e.g. DS3) we cannot tell idle from active use
        if state is None or not self.config.idle_disconnect_enabled:
            return False
        return (ts - self.stats.last_activity_ts) >= self.config.idle_timeout_seconds

    def idle_seconds(self, now: float | None = None) -> float:
        ts = time.monotonic() if now is None else now
        return max(0.0, ts - self.stats.last_activity_ts)

    def effective_lightbar_scale(self, now: float | None = None) -> float:
        """Compute [0.0, 1.0] lightbar brightness multiplier given power toggles."""
        base = self.config.lightbar_brightness_pct / 100.0
        idle_for = self.idle_seconds(now) - self.config.lightbar_idle_seconds
        if self.config.lightbar_idle != "keep" and idle_for >= 0:
            off_after = self.config.lightbar_idle_off_seconds
            if self.config.lightbar_idle == "off" or (off_after and idle_for >= off_after):
                return 0.0
            base = min(base, self.config.lightbar_idle_dim_pct / 100.0)
        if (
            self.config.dim_on_low_battery
            and not self.stats.charging
            and self.stats.battery_pct is not None
            and self.stats.battery_pct <= self.config.low_battery_threshold_pct
        ):
            return min(base, 0.15)
        return base

    def forget_last_output(self) -> None:
        self._last_output_payload = None

    def should_send_output(self, payload: bytes, now: float | None = None) -> bool:
        """Apply deduplication and TX rate limiting to outbound HID reports."""
        ts = time.monotonic() if now is None else now
        self.stats.output_packets_received += 1

        if self.config.deduplicate_output_reports and payload == self._last_output_payload:
            self.stats.output_packets_deduped += 1
            self._pending_output = None  # device already has the newest state
            return False

        limit_hz = self.config.output_rate_limit_hz
        if limit_hz > 0:
            min_interval = 1.0 / limit_hz
            if (ts - self._last_output_sent_ts) < min_interval:
                self.stats.output_packets_throttled += 1
                self._pending_output = payload
                return False

        self._mark_sent(payload, ts)
        return True

    def has_pending_output(self) -> bool:
        return self._pending_output is not None

    def take_pending_output(self, now: float | None = None) -> bytes | None:
        """Return the newest throttled report once the rate limit allows it.

        Dropping it for good would lose final states such as "rumble off".
        """
        payload = self._pending_output
        if payload is None:
            return None
        ts = time.monotonic() if now is None else now
        limit_hz = self.config.output_rate_limit_hz
        if limit_hz > 0 and (ts - self._last_output_sent_ts) < 1.0 / limit_hz:
            return None
        self._mark_sent(payload, ts)
        return payload

    def _mark_sent(self, payload: bytes, ts: float) -> None:
        self._pending_output = None
        self._last_output_payload = payload
        self._last_output_sent_ts = ts
        self.stats.output_packets_sent += 1
        self._rate_out_count += 1
        self._roll_hz_window(ts)

    def _roll_hz_window(self, ts: float) -> None:
        elapsed = ts - self._rate_window_start
        if elapsed >= 1.0:
            self.stats.input_hz = round(self._rate_in_count / elapsed, 1)
            self.stats.output_hz = round(self._rate_out_count / elapsed, 1)
            self._rate_window_start = ts
            self._rate_in_count = 0
            self._rate_out_count = 0


def _host_env() -> dict[str, str]:
    """Environment for host programs.

    In the AppImage, PyInstaller points LD_LIBRARY_PATH at the bundled libraries,
    which can break programs from the host.
    """
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
    return env


def disconnect_bluetooth_device(mac: str) -> tuple[bool, str]:
    """Disconnect a Bluetooth controller via BlueZ D-Bus (busctl) or bluetoothctl.

    Disconnecting a paired DS3/DS4/DualSense over BlueZ powers off the controller cleanly.
    """
    normalized = mac.strip().upper().replace("-", ":")
    if not normalized or ":" not in normalized:
        return False, "No valid Bluetooth MAC address associated with this controller"

    path_suffix = "dev_" + normalized.replace(":", "_")
    dbus_path = f"/org/bluez/hci0/{path_suffix}"

    busctl = shutil.which("busctl")
    if busctl:
        try:
            res = subprocess.run(
                [busctl, "call", "org.bluez", dbus_path, "org.bluez.Device1", "Disconnect"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=_host_env(),
            )
            if res.returncode == 0:
                return True, f"Disconnected {normalized} via BlueZ D-Bus"
        except (OSError, subprocess.SubprocessError):
            pass

    btctl = shutil.which("bluetoothctl")
    if btctl:
        try:
            res = subprocess.run(
                [btctl, "disconnect", normalized],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=_host_env(),
            )
            if res.returncode == 0:
                return True, f"Disconnected {normalized} via bluetoothctl"
            return False, res.stderr.strip() or res.stdout.strip() or "bluetoothctl failed"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)

    return False, "Neither busctl nor bluetoothctl found on PATH"
