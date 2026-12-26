"""Live sticks, triggers and buttons for other apps (DummyTuber's on-screen controller).

Nothing is worked out while nobody listens, and the relay loop never waits for a listener.
"""

from __future__ import annotations

import threading
import time
from typing import Iterator

from .combos import pressed_buttons
from .protocol import UnifiedState

MAX_PER_SECOND = 60
KEEPALIVE_SECONDS = 5.0


def snapshot(state: UnifiedState | None, model: str = "", lightbar: tuple[int, int, int] | None = None) -> dict:
    if state is None:
        return {"connected": False}
    axes = {name: round(getattr(state, name), 2) for name in ("lx", "ly", "rx", "ry", "l2", "r2")}
    return {"connected": True, "model": model, **axes, "buttons": sorted(pressed_buttons(state)),
            "lightbar": "#%02x%02x%02x" % lightbar if lightbar else None}


class InputWatcher:
    """update() runs in the relay loop for every input report; changes() in the web server's threads."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._state: UnifiedState | None = None
        self._model = ""
        self._listeners = 0
        self.lightbar: tuple[int, int, int] | None = None  # its color at full brightness; None: nobody said one

    def set_lightbar(self, color: tuple[int, int, int] | None) -> None:
        if color != self.lightbar:
            self.lightbar = color
            self._tell()

    def update(self, state: UnifiedState | None, model: str = "") -> None:
        self._state, self._model = state, model
        self._tell()

    def _tell(self) -> None:
        if self._listeners:
            with self._changed:
                self._changed.notify_all()

    def changes(self) -> Iterator[dict | None]:
        """What's pressed now, then every change to it. None now and then, to notice listeners that left."""
        with self._changed:
            self._listeners += 1
        try:
            last, said = None, 0.0
            while True:
                now = snapshot(self._state, self._model, self.lightbar)
                if now != last:
                    last, said = now, time.monotonic()
                    yield now
                    time.sleep(1 / MAX_PER_SECOND)
                    continue
                if time.monotonic() - said >= KEEPALIVE_SECONDS:
                    said = time.monotonic()
                    yield None
                with self._changed:
                    self._changed.wait(0.25)
        finally:
            with self._changed:
                self._listeners -= 1
