"""Client for the dummycontroller-hide root helper (config/dummycontroller-hide)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import select
import socket

SOCKET_PATH = "/run/dummycontroller-hide.sock"


def reachable_nodes(path: str) -> list[str]:
    """Device nodes of a controller that this user, and so Steam, can still open. `path` is one of them."""
    name = os.path.basename(path)
    device = Path("/sys/class/input", name, "device", "device") if name.startswith("event") else Path("/sys/class/hidraw", name, "device")
    nodes = [Path("/dev", p.name) for p in device.glob("hidraw/hidraw*")]
    nodes += [Path("/dev/input", p.name) for p in device.glob("input/input*/*") if re.fullmatch(r"(event|js)\d+", p.name)]
    return sorted(str(n) for n in nodes if os.access(n, os.R_OK))


def other_holders(path: str) -> list[str]:
    """This user's other programs that have the controller open."""
    names = set()
    for fd in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            if os.readlink(fd) == path and int(fd.parts[2]) != os.getpid():
                names.add(Path("/proc", fd.parts[2], "comm").read_text().strip())
        except OSError:
            continue
    return sorted(names)


class ControllerHider:
    """The real controller stays hidden from other programs while this is connected."""

    def __init__(self, path: str = SOCKET_PATH) -> None:
        self._path = path
        self._sock: socket.socket | None = None

    def acquire(self) -> None:
        """Hide the controller. Raises OSError if the helper is missing or fails."""
        if self._sock:
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            sock.settimeout(20.0)  # re-registering a Bluetooth controller takes a while
            sock.connect(self._path)
            if sock.recv(64) != b"ready":
                raise OSError("the helper refused or stopped")
        except OSError:
            sock.close()
            raise
        self._sock = sock

    def installed_id(self) -> tuple[int, int] | None:
        """Changes when the helper's socket is set up anew."""
        try:
            st = os.stat(self._path)
        except OSError:
            return None
        return st.st_ino, st.st_mtime_ns

    @property
    def active(self) -> bool:
        """Whether the helper is still there; it only ever speaks when spoken to."""
        if self._sock:
            if not select.select([self._sock], [], [], 0)[0]:
                return True
            self.release()  # readable without a question means it hung up
        return False

    def open(self, path: str) -> int:
        """Get a descriptor for a hidden controller."""
        if not self._sock:
            raise OSError("not connected to the helper")
        try:
            self._sock.send(os.path.basename(path).encode())
            message, fds, _, _ = socket.recv_fds(self._sock, 256, 1)
        except OSError:
            self.release()
            raise
        if not fds:
            raise OSError(message.decode("utf-8", "replace") or "the helper stopped")
        os.set_inheritable(fds[0], False)
        return fds[0]

    def release(self) -> None:
        if self._sock:
            self._sock.close()
            self._sock = None
