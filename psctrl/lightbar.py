"""Lightbar effects: which color the lightbar has at a given moment, at full brightness."""

from __future__ import annotations

import colorsys
import math

from .combos import pressed_buttons
from .protocol import UnifiedState

RGB = tuple[int, int, int]

# Shown in this order in the app. The second value: whether it is played in the lightbar color.
EFFECTS: dict[str, tuple[str, bool]] = {
    "none": ("None", True),
    "breathing": ("Breathing", True),
    "heartbeat": ("Heartbeat", True),
    "fade": ("Fade Between Two Colors", True),
    "react": ("React to Buttons", True),
    "rainbow": ("Rainbow", False),
    "fire": ("Fire", False),
    "police": ("Police", False),
    "battery": ("Battery Level", False),
}
STEPS_PER_SECOND = 20  # every step is a radio packet, so no more than looks smooth
REACT_FADE_SECONDS = 0.6


def uses_color(effect: str) -> bool:
    return EFFECTS[effect][1]


def mix(a: RGB, b: RGB, share: float) -> RGB:
    return tuple(round(x + (y - x) * share) for x, y in zip(a, b))


def _wave(turns: float) -> float:
    """0 to 1 and back, once per turn."""
    return (1 - math.cos(turns * math.tau)) / 2


def _beat(since: float) -> float:
    return math.exp(-since * 9) if since >= 0 else 0.0


def push(state: UnifiedState | None) -> float:
    """How hard the controller is being pressed right now, 0 to 1."""
    if state is None:
        return 0.0
    if pressed_buttons(state) - {"l2", "r2"}:  # those say pressed at the slightest touch
        return 1.0
    return max(0.0, min(1.0, max(state.l2, state.r2)))


def effect_color(effect: str, t: float, color: RGB, second: RGB, battery_pct: int | None = None, pushed: float = 0.0) -> RGB:
    """`t` is in seconds, already sped up or slowed down. None of these flash more than three times a second."""
    black = (0, 0, 0)
    if effect == "breathing":
        return mix(black, color, 0.06 + 0.94 * _wave(t / 4))
    if effect == "heartbeat":
        at = t % 1.6
        return mix(black, color, 0.08 + 0.92 * max(_beat(at), 0.7 * _beat(at - 0.35)))
    if effect == "fade":
        return mix(color, second, _wave(t / 6))
    if effect == "react":
        return mix(black, color, 0.12 + 0.88 * pushed)
    if effect == "rainbow":
        return tuple(round(v * 255) for v in colorsys.hsv_to_rgb(t / 8 % 1, 1, 1))
    if effect == "fire":
        # Waves that never line up look random, without jumping
        flicker = (math.sin(t * 7.3) + math.sin(t * 11.9 + 1) + math.sin(t * 3.1 + 2)) / 6 + 0.5
        return mix((110, 14, 0), (255, 96, 0), flicker)
    if effect == "police":
        return (255, 0, 0) if t % 1 < 0.5 else (0, 0, 255)
    if effect == "battery":
        if battery_pct is None:
            return color
        return tuple(round(v * 255) for v in colorsys.hsv_to_rgb(max(0, min(100, battery_pct)) / 100 / 3, 1, 1))
    return color
