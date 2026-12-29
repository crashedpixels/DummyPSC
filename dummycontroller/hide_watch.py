"""Keeps the real controller hidden from Steam while that's wanted, and checks that it is."""

from __future__ import annotations

import threading
import time

from .controllers import PhysicalController
from .hiding import other_holders, reachable_nodes

HIDE_RETRY_SECONDS = 30.0


class HideWatch:
    """Part of RelayDaemon, which has the state these work with."""

    def _retry_hiding(self) -> None:
        # Hiding has to detach the controller first, so in mid-game only try it again
        # if the helper was installed or updated since it failed
        if self._hide_error and not self._hiding and time.monotonic() >= self._next_helper_check:
            self._next_helper_check = time.monotonic() + 2.0
            helper = self._hider.installed_id()
            if helper and helper != self._failed_helper:
                self._next_hide_try = 0.0
                self._hide_changed = True

    def _update_hiding(self) -> None:
        """Connect to or leave the root helper so that it matches the setting."""
        wanted = self.config.hide_physical_controller
        active = self._hider.active
        if wanted and not active and time.monotonic() >= self._next_hide_try:
            self._next_hide_try = time.monotonic() + HIDE_RETRY_SECONDS
            with self.lock:
                self._teardown_hardware_locked()  # the helper re-registers the controller
            try:
                self._hider.acquire()
                active, error = True, None
                self._next_hide_try = 0.0  # if the helper dies, hide again right away
            except FileNotFoundError:
                self._failed_helper = None
                error = "its helper is not installed"
            except OSError as exc:
                self._failed_helper = self._hider.installed_id()
                error = exc.strerror or str(exc)
            with self.lock:
                if active:
                    self.log("info", "Real controller is hidden from Steam and other programs")
                elif error != self._hide_error:
                    self.log("warn", f"Steam can still see the real controller: {error}")
                self._hide_error = error
        elif not wanted and (active or self._hide_error):
            with self.lock:
                self._teardown_hardware_locked()
                self._hide_error = None
                if active:
                    self.log("info", "Real controller is visible to other programs")
            self._hider.release()
            active = False
        self._hiding = active

    def _start_hide_check(self) -> None:
        """Looking through every program's open files is slow, so it must not hold up the relay."""
        ctrl = self.active_ctrl
        if not ctrl or not self._hiding or self.simulate or (self._hide_checker and self._hide_checker.is_alive()):
            return
        self._hide_checker = threading.Thread(target=self._check_hidden, args=(ctrl,), daemon=True)
        self._hide_checker.start()

    def _check_hidden(self, ctrl: PhysicalController) -> None:
        """Find out whether hiding really worked, instead of assuming it."""
        problems = []
        if nodes := reachable_nodes(ctrl.hidraw_path):
            problems.append(f"{', '.join(nodes)} can still be opened")
        if names := other_holders(ctrl.hidraw_path):
            problems.append(f"{', '.join(names)} still has it open")
        error = "; ".join(problems) or None
        with self.lock:
            if ctrl is not self.active_ctrl or not self._hiding:
                return  # it was unplugged, or hiding was turned off, while we looked
            if error and error != self._hide_error:
                self.log("warn", f"Steam can still see the real controller: {error}")
            self._hide_error = error
