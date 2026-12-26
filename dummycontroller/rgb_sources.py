"""Takes the lightbar's color from OpenRGB or SignalRGB, so that the controller matches the rest of the desk."""

from __future__ import annotations

from pathlib import Path
import re
import socket
import struct
import threading
import time

RGB = tuple[int, int, int]

OPENRGB_ADDRESS = ("127.0.0.1", 6742)  # "SDK Server" in OpenRGB
OPENRGB_PROTOCOL = 4  # the newest that this reads; newer servers speak it too
OPENRGB_READS_PER_SECOND = 15
SIGNALRGB_PORT = 8742
SIGNALRGB_PLUGIN = Path(__file__).parent / "web" / "signalrgb_plugin.js"
RETRY_SECONDS = 3.0
STALE_SECONDS = 3.0  # without news for this long, the lightbar goes by its own settings again

_COUNT, _DATA, _VERSION, _NAME, _LIST_CHANGED = 0, 1, 40, 50, 100


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data, self._at = data, 0

    def take(self, size: int) -> bytes:
        part = self._data[self._at : self._at + size]
        if len(part) != size:
            raise ValueError("OpenRGB sent less than it announced")
        self._at += size
        return part

    def u16(self) -> int:
        return struct.unpack("<H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack("<I", self.take(4))[0]

    def text(self) -> str:
        return self.take(self.u16()).rstrip(b"\0").decode("utf-8", "replace")

    def colors(self) -> list[RGB]:
        raw = self.take(4 * self.u16())
        return [tuple(raw[i : i + 3]) for i in range(0, len(raw), 4)]


def read_device(data: bytes, version: int) -> tuple[str, RGB | None]:
    """Name and color of a device, from OpenRGB's description of it."""
    r = _Reader(data)
    r.take(8)  # size and type
    name = r.text()
    for _ in range(5 if version >= 1 else 4):  # vendor, description, version, serial, location
        r.text()
    modes = r.u16()
    active = r.u32()
    fixed = None
    for index in range(modes):
        r.text()
        r.take(4 * (4 + (2 if version >= 3 else 0) + 2))  # value, flags, speeds, brightness, number of colors
        r.take(4 * (1 + (1 if version >= 3 else 0) + 1))  # speed, brightness, direction
        by_mode = r.u32() == 2  # the mode has colors of its own, instead of one for each light
        colors = r.colors()
        if index == active and by_mode and colors:
            fixed = colors[0]
    for _ in range(r.u16()):  # zones
        r.text()
        r.take(16)
        r.take(r.u16())
        for _ in range(r.u16() if version >= 4 else 0):  # segments
            r.text()
            r.take(12)
    for _ in range(r.u16()):  # lights
        r.text()
        r.take(4)
    colors = r.colors()
    return name, fixed or (colors[len(colors) // 2] if colors else None)


class _OpenRGB:
    def __init__(self) -> None:
        self._sock = socket.create_connection(OPENRGB_ADDRESS, timeout=3)
        self.list_changed = False
        try:
            self._send(_VERSION, struct.pack("<I", OPENRGB_PROTOCOL))
            self._version = min(OPENRGB_PROTOCOL, struct.unpack("<I", self._receive(_VERSION)[:4])[0])
            self._send(_NAME, b"DummyController\0")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._sock.close()

    def _send(self, what: int, body: bytes = b"", device: int = 0) -> None:
        self._sock.sendall(struct.pack("<4sIII", b"ORGB", device, what, len(body)) + body)

    def _exactly(self, size: int) -> bytes:
        parts = bytearray()
        while len(parts) < size:
            part = self._sock.recv(size - len(parts))
            if not part:
                raise OSError("OpenRGB hung up")
            parts += part
        return bytes(parts)

    def _receive(self, wanted: int) -> bytes:
        while True:
            magic, _, what, size = struct.unpack("<4sIII", self._exactly(16))
            if magic != b"ORGB" or size > 8 << 20:
                raise ValueError("this isn't OpenRGB")
            body = self._exactly(size)
            if what == _LIST_CHANGED:
                self.list_changed = True
            if what == wanted:
                return body

    def count(self) -> int:
        self._send(_COUNT)
        return struct.unpack("<I", self._receive(_COUNT)[:4])[0]

    def device(self, index: int) -> tuple[str, RGB | None]:
        self._send(_DATA, struct.pack("<I", self._version), index)
        return read_device(self._receive(_DATA), self._version)


def signalrgb_folder(home: Path | None = None) -> Path:
    """Where SignalRGB looks for the user's own plugins."""
    home = home or Path.home()
    documents = home / "Documents"
    try:
        found = re.search(r'^XDG_DOCUMENTS_DIR="(.+)"', (home / ".config/user-dirs.dirs").read_text(), re.M)
        if found:
            documents = Path(found[1].replace("$HOME", str(home)))
    except OSError:
        pass
    return documents / "WhirlwindFX" / "Plugins"


def install_signalrgb_plugin() -> bool:
    """Whether it's new, so that SignalRGB has to be restarted."""
    target = signalrgb_folder() / "DummyController.js"
    plugin = SIGNALRGB_PLUGIN.read_text(encoding="utf-8").replace("__PORT__", str(SIGNALRGB_PORT))
    if target.exists() and target.read_text(encoding="utf-8", errors="replace") == plugin:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(plugin, encoding="utf-8")
    return True


class RgbFollower:
    """follow() says whom to ask; color() is what they said last."""

    def __init__(self) -> None:
        self._following = ("own", "")
        self._stop = threading.Event()
        self._color: tuple[RGB, float] | None = None
        self.message = ""
        self.connected = False
        self.devices: list[str] = []

    def follow(self, source: str, device: str = "") -> None:
        if (source, device) == self._following:
            return
        self._stop.set()
        if source != self._following[0]:
            self._color = None
            self.devices = []
        self._following = (source, device)
        self.connected, self.message = False, "Connecting…" if source != "own" else ""
        self._stop = threading.Event()
        work = {"openrgb": self._ask_openrgb, "signalrgb": self._hear_signalrgb}.get(source)
        if work:
            threading.Thread(target=work, args=(self._stop, device), daemon=True).start()

    def color(self) -> RGB | None:
        last = self._color
        return last[0] if last and time.monotonic() - last[1] < STALE_SECONDS else None

    def status(self) -> dict:
        return {"connected": self.connected, "message": self.message, "devices": self.devices}

    def _say(self, stop: threading.Event, connected: bool, message: str) -> None:
        if not stop.is_set():  # otherwise someone else has the word
            self.connected, self.message = connected, message

    def _ask_openrgb(self, stop: threading.Event, wanted: str) -> None:
        while not stop.is_set():
            server = None
            try:
                server = _OpenRGB()
                self._follow_openrgb(server, stop, wanted)
            except (OSError, ValueError, struct.error):
                self._say(stop, False, "OpenRGB doesn't answer. Open it, and press Start Server on its SDK Server tab.")
            finally:
                if server:
                    server.close()
            stop.wait(RETRY_SECONDS)

    def _follow_openrgb(self, server: _OpenRGB, stop: threading.Event, wanted: str) -> None:
        while not stop.is_set():
            server.list_changed = False
            names = [server.device(i)[0] for i in range(server.count())]
            if stop.is_set():
                return
            self.devices = list(dict.fromkeys(names))
            if not names or (wanted and wanted not in names):
                self._say(stop, False, f"OpenRGB doesn't list {wanted} right now." if names else "OpenRGB has no devices.")
                stop.wait(RETRY_SECONDS)
                continue
            index = names.index(wanted) if wanted else 0
            while not stop.is_set() and not server.list_changed:
                name, color = server.device(index)
                if name != names[index]:
                    break
                if color and not stop.is_set():
                    self._color = (color, time.monotonic())
                self._say(stop, True, f"Following {name}.")
                stop.wait(1 / OPENRGB_READS_PER_SECOND)

    def _hear_signalrgb(self, stop: threading.Event, _device: str) -> None:
        try:
            install_signalrgb_plugin()
        except OSError as exc:
            self._say(stop, False, f"Couldn't add the plugin to SignalRGB: {exc}")
            return
        while not stop.is_set():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.bind(("127.0.0.1", SIGNALRGB_PORT))
                    sock.settimeout(0.5)
                    while not stop.is_set():
                        try:
                            packet = sock.recv(64)
                        except TimeoutError:
                            packet = b""
                        if len(packet) == 5 and packet[:2] == b"DC" and not stop.is_set():
                            self._color = (tuple(packet[2:]), time.monotonic())
                        if self.color() is None:
                            self._say(stop, False, "Waiting for SignalRGB. Its plugin is installed: restart SignalRGB once, "
                                                   "and DummyController shows up with your devices.")
                        else:
                            self._say(stop, True, "Following SignalRGB.")
            except OSError as exc:
                self._say(stop, False, f"Can't listen for SignalRGB: {exc.strerror}")
                stop.wait(RETRY_SECONDS)
