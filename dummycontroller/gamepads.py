"""Xbox and Switch Pro controllers, read through the kernel's input events (/dev/input/event*).

The kernel already understands these, wired or wireless, so there is no report format to parse. The device is
grabbed while we use it: other programs get nothing from it, only from our virtual controller.
"""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
import re
import struct

from .protocol import ControllerModel, UnifiedState, XBOX_VID
from .virtual_devices import (
    ABS_HAT0X, ABS_HAT0Y, ABS_RX, ABS_RY, ABS_RZ, ABS_X, ABS_Y, ABS_Z,
    BTN_EAST, BTN_MODE, BTN_NORTH, BTN_SELECT, BTN_SOUTH, BTN_START, BTN_THUMBL, BTN_THUMBR, BTN_TL, BTN_TR, BTN_WEST,
    EV_ABS, EV_FF, EV_KEY, EV_SYN, FF_RUMBLE, INPUT_EVENT, SYN_REPORT,
)

INPUT = Path("/sys/class/input")
NINTENDO_VID = 0x057E
SWITCH_PRO_PID = 0x2009
MODELS = (ControllerModel.XBOX, ControllerModel.SWITCH_PRO)

SYN_DROPPED = 3
BTN_Z = 0x135  # the Switch controller's Capture button
BTN_TL2, BTN_TR2 = 0x138, 0x139
ABS_GAS, ABS_BRAKE = 0x09, 0x0A  # the triggers of an Xbox controller on Bluetooth

EVIOCGRAB = 0x40044590
EVIOCSFF = 0x40304580
EVIOCGKEY = 0x80604518  # 96 bytes, one bit per button

BUTTONS = {
    BTN_SOUTH: "cross", BTN_EAST: "circle", BTN_TL: "l1", BTN_TR: "r1", BTN_TL2: "l2_btn", BTN_TR2: "r2_btn",
    BTN_SELECT: "share", BTN_START: "options", BTN_MODE: "ps", BTN_THUMBL: "l3", BTN_THUMBR: "r3", BTN_Z: "touchpad_btn",
}
# Named after where they are, as on a PlayStation controller. The two drivers disagree on these codes
FACE = {
    ControllerModel.XBOX: {BTN_NORTH: "square", BTN_WEST: "triangle"},  # X on the left, Y at the top
    ControllerModel.SWITCH_PRO: {BTN_WEST: "square", BTN_NORTH: "triangle"},
}
LEVELS = {"full": 100, "high": 75, "normal": 50, "low": 20, "critical": 5}


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""


def _has_button(device: Path, code: int) -> bool:
    words = _text(device / "capabilities" / "key").split()  # 64 bits each, the last word first
    index = code // 64
    return index < len(words) and bool(int(words[-1 - index], 16) >> code % 64 & 1)


def identify(vid: int, pid: int, driver: str) -> tuple[ControllerModel, str] | None:
    if vid == NINTENDO_VID and pid == SWITCH_PRO_PID:
        return ControllerModel.SWITCH_PRO, "Nintendo Switch Pro Controller"
    if vid == XBOX_VID or driver == "xpad":  # other makers' Xbox controllers use the same driver
        return ControllerModel.XBOX, "Xbox Controller"
    return None


def discover() -> list[dict]:
    """The connected ones: path, name, vid, pid, model, uniq and bus."""
    found = []
    for entry in sorted(INPUT.glob("event*"), key=lambda p: int(p.name[5:])):
        device = entry / "device"
        # Virtual ones, ours and Steam's, sit right under /devices/virtual/input
        if "/devices/virtual/input/" in str(device.resolve()) or not _has_button(device, BTN_SOUTH):
            continue
        try:
            bus, vid, pid = (int(_text(device / "id" / k), 16) for k in ("bustype", "vendor", "product"))
        except ValueError:
            continue
        info = identify(vid, pid, (device / "device" / "driver").resolve().name)
        if info:
            found.append({"path": f"/dev/input/{entry.name}", "name": info[1], "vid": vid, "pid": pid,
                          "model": info[0], "uniq": _text(device / "uniq") or f"usb-{vid:04x}-{pid:04x}", "bus": bus})
    return found


def read_battery(path: str) -> tuple[int | None, bool]:
    """From the kernel, if its driver reports one. The Switch controller only has five levels."""
    for supply in sorted((INPUT / os.path.basename(path) / "device" / "device").glob("power_supply/*")):
        percent = _text(supply / "capacity")
        level = int(percent) if percent.isdigit() else LEVELS.get(_text(supply / "capacity_level").lower())
        if level is not None:
            return max(0, min(100, level)), _text(supply / "status").lower() in ("charging", "full")
    return None, False


class Gamepad:
    """Takes over `fd`, an open event device."""

    def __init__(self, fd: int, model: ControllerModel) -> None:
        self.fd = fd
        self.model = model
        self._state = UnifiedState()
        self._ranges: dict[int, tuple[int, int]] = {}
        self._dropped = False
        self._effect = -1
        self._can_rumble = True
        self._buttons = BUTTONS | FACE[model]
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 1)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                raise OSError(errno.EBUSY, "another program has the controller to itself") from exc
            raise
        values = {code: value for code in (ABS_X, ABS_Y, ABS_RX, ABS_RY, ABS_Z, ABS_RZ, ABS_GAS, ABS_BRAKE, ABS_HAT0X, ABS_HAT0Y)
                  if (value := self._read_axis(code)) is not None}
        # On Bluetooth, Xbox controllers have the right stick where the triggers are otherwise
        triggers = (ABS_BRAKE, ABS_GAS) if ABS_GAS in self._ranges else (ABS_Z, ABS_RZ)
        right = (ABS_Z, ABS_RZ) if ABS_GAS in self._ranges else (ABS_RX, ABS_RY)
        self._sticks = {ABS_X: "lx", ABS_Y: "ly", right[0]: "rx", right[1]: "ry"}
        self._triggers = {triggers[0]: "l2", triggers[1]: "r2"}
        for code, value in values.items():
            self._set_axis(code, value)
        self._read_buttons()

    def _read_axis(self, code: int) -> int | None:
        """Its value now; also remembers its range. None if there is no such axis."""
        try:
            info = fcntl.ioctl(self.fd, 0x80184540 + code, bytes(24))  # EVIOCGABS
        except OSError:
            return None
        value, low, high = struct.unpack_from("<iii", info)
        if high <= low:
            return None
        self._ranges[code] = (low, high)
        return value

    def _read_buttons(self) -> None:
        try:
            bits = fcntl.ioctl(self.fd, EVIOCGKEY, bytes(96))
        except OSError:
            return
        for code in self._buttons:
            self._set_button(code, bool(bits[code // 8] >> code % 8 & 1))

    def _set_axis(self, code: int, value: int) -> None:
        if code not in self._ranges:
            return
        low, high = self._ranges[code]
        part = max(0.0, min(1.0, (value - low) / (high - low)))
        if code in self._sticks:
            setattr(self._state, self._sticks[code], part * 2 - 1)
        elif code in self._triggers:
            name = self._triggers[code]
            setattr(self._state, name, part)
            setattr(self._state, f"{name}_btn", part > 0.5)
        elif code in (ABS_HAT0X, ABS_HAT0Y):
            setattr(self._state, "dpad_x" if code == ABS_HAT0X else "dpad_y", (value > 0) - (value < 0))

    def _set_button(self, code: int, down: bool) -> None:
        name = self._buttons.get(code)
        if name in ("l2_btn", "r2_btn"):
            if self._triggers.keys() & self._ranges.keys():
                return  # it has real triggers, which say more
            setattr(self._state, name[:2], float(down))
        if name:
            setattr(self._state, name, down)

    def read(self) -> UnifiedState | None:
        """What changed, as a whole state. None if only half of a change has arrived. OSError when unplugged."""
        try:
            data = os.read(self.fd, INPUT_EVENT.size * 64)
        except BlockingIOError:
            return None
        if not data:
            raise OSError(errno.ENODEV, "unplugged")
        complete = False
        for _, _, kind, code, value in INPUT_EVENT.iter_unpack(data):
            if kind == EV_SYN and code == SYN_DROPPED:
                self._dropped = True  # we were too slow: what follows is incomplete
            elif kind == EV_SYN and code == SYN_REPORT:
                if self._dropped:
                    self._dropped = False
                    for axis in list(self._ranges):
                        if (now := self._read_axis(axis)) is not None:
                            self._set_axis(axis, now)
                    self._read_buttons()
                complete = True
            elif self._dropped:
                continue
            elif kind == EV_ABS:
                self._set_axis(code, value)
            elif kind == EV_KEY:
                self._set_button(code, bool(value))
        return self.state if complete else None

    @property
    def state(self) -> UnifiedState:
        return UnifiedState(**vars(self._state))

    def rumble(self, strength: int) -> None:
        """0-255, until told otherwise."""
        if not self._can_rumble:
            return
        try:
            if strength:
                level = strength * 257
                effect = bytearray(struct.pack("<HhHHHHHxxHH28x", FF_RUMBLE, self._effect, 0, 0, 0, 0, 0, level, level))
                fcntl.ioctl(self.fd, EVIOCSFF, effect)
                self._effect = struct.unpack_from("<h", effect, 2)[0]
            if self._effect >= 0:
                os.write(self.fd, INPUT_EVENT.pack(0, 0, EV_FF, self._effect, int(strength > 0)))
        except OSError:
            self._can_rumble = False  # it has no motors, or its driver doesn't use them

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)  # this also ends the grab and the rumble
            self.fd = -1


def is_event_path(path: str) -> bool:
    return bool(re.fullmatch(r"event\d+", os.path.basename(path)))
