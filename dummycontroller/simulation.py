"""A pretend DualSense, to try the app without a controller."""

from __future__ import annotations

import random
import time
from typing import TYPE_CHECKING

from .controllers import PhysicalController
from .protocol import SONY_VID, ControllerModel, UnifiedState
from .virtual_devices import BUS_BLUETOOTH

if TYPE_CHECKING:
    from .daemon import RelayDaemon

MAC = "A4:AE:12:4C:9B:02"


def run(relay: RelayDaemon) -> None:
    with relay.lock:
        relay.active_ctrl = PhysicalController(
            hidraw_path="/dev/hidraw-sim",
            name="Sony Interactive Entertainment DualSense Wireless Controller",
            vid=SONY_VID,
            pid=0x0CE6,
            model=ControllerModel.DUALSENSE,
            uniq=MAC,
            bus=BUS_BLUETOOTH,
            report_descriptor=b"",
        )
        relay.policy.stats.battery_pct = 74
        relay.policy.stats.charging = False
        now_wall = time.time()
        relay._voltage_mv = 3820
        for i in range(16):  # 75 minutes of play, one sample every 5 minutes
            pct = round(92 - i * 1.2)
            relay.battery.record(
                mac=MAC,
                model="dualsense",
                battery_pct=pct,
                charging=False,
                output_mode=relay._active_mode,
                lightbar_pct=round(relay.policy.effective_lightbar_scale() * 100),
                input_hz=20.0,
                output_hz=10.0,
                voltage_mv=3980 - i * 11,
                now=now_wall - (15 - i) * 300.0,
                force=True,
            )
        relay.log("info", f"Simulated DualSense attached (MAC {MAC})")

    tick = 0
    while relay.running:
        time.sleep(0.05)  # 20 Hz simulation tick
        tick += 1
        with relay.lock:
            # Simulate occasional gentle stick drift vs real input
            moving = (tick % 80) < 35
            state = UnifiedState(
                lx=0.42 if moving else random.uniform(-0.02, 0.02),
                ly=-0.18 if moving else random.uniform(-0.02, 0.02),
                cross=moving and (tick % 10 == 0),
                battery_pct=max(5, 74 - (tick // 600)),
                charging=False,
            )
            relay.policy.record_input(state)
            relay._last_state = state
            relay.live_input.update(state, "dualsense")
            relay._update_lightbar_locked()
            if tick % 100 == 0:
                relay.battery.record(
                    mac=MAC,
                    model="dualsense",
                    battery_pct=state.battery_pct,
                    charging=state.charging,
                    output_mode=relay._active_mode,
                    lightbar_pct=round(relay.policy.effective_lightbar_scale() * 100),
                    input_hz=relay.policy.stats.input_hz,
                    output_hz=relay.policy.stats.output_hz,
                    voltage_mv=relay._voltage_mv,
                )
            # Simulate outbound LED/rumble packets from Steam Input
            if tick % 2 == 0:
                scale = relay.policy.effective_lightbar_scale()
                dummy_out = f"led:{round(scale * 255)}:rumble:{0 if relay.config.suppress_rumble else (tick // 20 % 2)}".encode()
                relay.policy.should_send_output(dummy_out)
