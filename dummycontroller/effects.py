"""What the relay itself makes the controller do: the lightbar's color, flashes and rumbles."""

from __future__ import annotations

import os
import re
import time

from .lightbar import REACT_FADE_SECONDS, STEPS_PER_SECOND, effect_color, push, uses_color
from .protocol import build_lightbar_report, build_rumble_report, has_lightbar, parse_color, scale_color
from .virtual_devices import BUS_BLUETOOTH


class Effects:
    """Part of RelayDaemon, which has the state these work with. Names ending in _locked: call them with its lock held."""

    def play_effect(self, body: dict) -> dict:
        """Rumble and/or flash the lightbar for a moment. Nothing is saved, and it stops by itself."""
        seconds = float(body.get("seconds", 1))
        if not 0 < seconds <= 10:
            raise ValueError("seconds must be above 0 and at most 10")
        strength = float(body.get("rumble") or 0)
        if not 0 <= strength <= 100:
            raise ValueError("rumble must be 0 to 100")
        color = body.get("flash") or ""
        if not isinstance(color, str) or (color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color)):
            raise ValueError("flash must be a color such as #ff0000")
        if not strength and not color:
            raise ValueError("Nothing to do: give rumble, flash or both")
        with self.lock:
            if not self.active_ctrl:
                return {"ok": False, "message": "No controller connected"}
            if strength and self.config.suppress_rumble and not color:
                return {"ok": False, "message": "Rumble is switched off in DummyController"}
            until = time.monotonic() + seconds
            if color:
                self._flash = (parse_color(color), until)
            if strength and not self.config.suppress_rumble:
                self._rumble = (round(strength * 2.55), until)
            if self.simulate:
                self.log("info", f"[SIM] Effect: rumble {strength:g}%, flash {color or 'none'}, {seconds:g} s")
        return {"ok": True, "message": "Playing on the controller"}

    def _flash_color_locked(self) -> tuple[int, int, int] | None:
        """The color a flash wants right now: on and off twice a second. None when there's no flash."""
        if not self._flash:
            return None
        color, until = self._flash
        left = until - time.monotonic()
        if left <= 0:
            self._flash = None
            return None
        # Not dimmed when idle: that's when you'd be reading chat
        return scale_color(color, self.config.lightbar_brightness_pct / 100) if int(left * 4) % 2 == 0 else (0, 0, 0)

    def _effect_color_locked(self) -> tuple[int, int, int] | None:
        """The color of OpenRGB, SignalRGB or the chosen effect right now, at full brightness. None when there's none of that."""
        cfg = self.config
        self.rgb.follow(cfg.lightbar_source if self.active_ctrl and has_lightbar(self.active_ctrl.model) else "own", cfg.openrgb_device)
        followed = self.rgb.color()
        # Those and Rainbow and the like hide the color setting. So when another app sets a color (DummyLauncher for a game,
        # a DummyDeck pad), that one shows, and the effect is back once the app puts the color back.
        if followed is None and cfg.lightbar_effect == "none":
            return None
        if (followed or not uses_color(cfg.lightbar_effect)) and cfg.lightbar_color != self._effect_over:
            return None
        now = time.monotonic()
        level, since = self._pushed
        level = max(push(self._last_state), level - (now - since) / REACT_FADE_SECONDS, 0.0)
        self._pushed = (level, now)
        rate = min(STEPS_PER_SECOND, cfg.output_rate_limit_hz or STEPS_PER_SECOND)
        step = int(now * rate)
        if self._effect_step is None or self._effect_step[0] != step:
            base = parse_color(cfg.lightbar_color) or self._game_color or (0, 0, 255)
            second = parse_color(cfg.lightbar_second_color) or (0, 0, 0)
            color = followed or effect_color(cfg.lightbar_effect, step / rate * cfg.lightbar_effect_speed_pct / 100,
                                             base, second, self.policy.stats.battery_pct, level)
            self._effect_step = (step, color)
        return self._effect_step[1]

    def _update_rumble_locked(self) -> None:
        ctrl = self.active_ctrl
        if not ctrl or self._phys_fd < 0:
            return
        if self._rumble and (self._rumble[1] <= time.monotonic() or self.config.suppress_rumble):
            self._rumble = None
        strength = self._rumble[0] if self._rumble else 0
        if self._xbox and not self.config.suppress_rumble:
            strength = max(strength, self._xbox.rumble_strength())
        if strength == self._rumble_sent:
            return
        self._rumble_sent = strength
        if self._pad:
            self._pad.rumble(strength)
            return
        self._lightbar_seq += 1
        report = build_rumble_report(ctrl.model, ctrl.bus == BUS_BLUETOOTH, strength, self._lightbar_seq)
        if report:
            self.policy.forget_last_output()  # the game's next report counts, even if it's the same as before
            try:
                os.write(self._phys_fd, report)
            except OSError:
                pass

    def _update_lightbar_locked(self) -> None:
        """Send the lightbar color when it should change without the game asking for it.

        That is a new color, an effect, or the brightness changing (idle, low battery, the setting).
        """
        ctrl = self.active_ctrl
        base = self._effect_color_locked() or parse_color(self.config.lightbar_color) or self._game_color
        flashing = self._flash is not None
        flash = self._flash_color_locked()
        # Others get to see the color itself, however dim the real one is
        self.live_input.set_lightbar((self._flash[0] if any(flash) else (0, 0, 0)) if flash and self._flash else base)
        scale = self.policy.effective_lightbar_scale()
        resting = scale < self.config.lightbar_brightness_pct / 100  # idle, or low on battery
        if not ctrl or self._phys_fd < 0 or (base is None and not flashing and not resting and self._lightbar_sent is None):
            return
        # Nobody says a color (any more): after a flash or an effect, go back to the usual blue
        color = flash or scale_color(base or (0, 0, 64), scale)
        now = time.monotonic()
        due = [t for t in self._lightbar_resend if t <= now]
        if color == self._lightbar_sent and not due:
            return
        self._lightbar_resend = [t for t in self._lightbar_resend if t > now]
        self._lightbar_sent = color
        self._lightbar_seq += 1
        report = build_lightbar_report(ctrl.model, ctrl.bus == BUS_BLUETOOTH, color, self._lightbar_seq)
        if report:
            try:
                os.write(self._phys_fd, report)
            except OSError:
                pass
