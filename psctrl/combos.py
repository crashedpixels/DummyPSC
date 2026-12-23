"""Button combinations that other apps (DummyDeck) react to, such as PS + Triangle.

Only combinations are kept, not everything that's pressed: a button pressed while PS, Create/Share, Options
or the touchpad is held. The DualSense's mute button counts by itself, as games don't use it.
"""

from __future__ import annotations

from collections import deque
import threading

from .protocol import UnifiedState

HOLD_BUTTONS = ("ps", "share", "options", "touchpad")
SINGLE_BUTTONS = ("mute",)
_FIELDS = {"touchpad_btn": "touchpad", "l2_btn": "l2", "r2_btn": "r2"} | {
    name: name for name in ("cross", "circle", "square", "triangle", "l1", "r1", "l3", "r3", "ps", "share", "options", "mute")
}


def pressed_buttons(state: UnifiedState) -> set[str]:
    down = {name for attr, name in _FIELDS.items() if getattr(state, attr)}
    down |= {name for name, on in (("left", state.dpad_x < 0), ("right", state.dpad_x > 0),
                                   ("up", state.dpad_y < 0), ("down", state.dpad_y > 0)) if on}
    return down


class ComboWatcher:
    """update() runs in the relay loop for every input report; wait() in the web server's threads."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._down: set[str] = set()
        self._seq = 0
        self._recent: deque[tuple[int, str]] = deque(maxlen=32)

    def reset(self) -> None:
        self._down = set()

    def update(self, state: UnifiedState | None) -> None:
        if state is None:
            return
        down = pressed_buttons(state)
        new, before, self._down = down - self._down, self._down, down
        if not new:
            return
        held = [b for b in HOLD_BUTTONS if b in before and b in down]
        combos = [f"{h}+{b}" for b in sorted(new) for h in held]
        combos += [b for b in SINGLE_BUTTONS if b in new and not held]
        if combos:
            with self._changed:
                for combo in combos:
                    self._seq += 1
                    self._recent.append((self._seq, combo))
                self._changed.notify_all()

    def wait(self, after: int | None, timeout: float) -> dict:
        """Combos since number `after`, waiting for one if there are none. None (or a number from before a
        restart) only asks for the current number."""
        with self._changed:
            if after is None or after > self._seq:
                return {"seq": self._seq, "combos": []}
            self._changed.wait_for(lambda: self._seq > after, timeout)
            return {"seq": self._seq, "combos": [combo for seq, combo in self._recent if seq > after]}
