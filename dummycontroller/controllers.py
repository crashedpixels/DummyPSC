"""Finds the controllers that are plugged in or paired, and talks to a PlayStation one directly."""

from __future__ import annotations

from dataclasses import dataclass
import fcntl
from pathlib import Path
import time

from . import gamepads
from .protocol import TEST_RESULT_REPORT, ControllerModel, build_battery_voltage_request, identify_sony_model, parse_battery_voltage_reply
from .virtual_devices import BUS_BLUETOOTH


@dataclass
class PhysicalController:
    hidraw_path: str  # or /dev/input/event* for the ones in gamepads.py
    name: str
    vid: int
    pid: int
    model: ControllerModel
    uniq: str
    bus: int
    report_descriptor: bytes


def discover_sony_controllers() -> list[PhysicalController]:
    """Scan /sys/class/hidraw/ for connected Sony PlayStation controllers."""
    found: list[PhysicalController] = []
    sys_hidraw = Path("/sys/class/hidraw")
    if not sys_hidraw.exists():
        return found

    for entry in sorted(sys_hidraw.iterdir()):
        uevent_path = entry / "device" / "uevent"
        if not uevent_path.exists():
            continue
        try:
            text = uevent_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        hid_id = ""
        hid_uniq = ""
        hid_phys = ""
        for line in text.splitlines():
            if line.startswith("HID_ID="):
                hid_id = line.split("=", 1)[1].strip()
            elif line.startswith("HID_UNIQ="):
                hid_uniq = line.split("=", 1)[1].strip()
            elif line.startswith("HID_PHYS="):
                hid_phys = line.split("=", 1)[1].strip()

        if hid_phys in ("dummycontroller/uhid", "psctrl/uhid"):  # ours; psctrl: its name up to 0.7
            continue

        parts = hid_id.split(":")
        if len(parts) != 3:
            continue
        try:
            bus = int(parts[0], 16)
            vid = int(parts[1], 16)
            pid = int(parts[2], 16)
        except ValueError:
            continue

        info = identify_sony_model(vid, pid)
        if not info:
            continue
        model, canonical_name = info
        dev_path = f"/dev/{entry.name}"

        try:  # from sysfs, because the device node may be hidden from us too
            rdesc = (entry / "device" / "report_descriptor").read_bytes()
        except OSError:
            continue

        found.append(
            PhysicalController(
                hidraw_path=dev_path,
                name=canonical_name,
                vid=vid,
                pid=pid,
                model=model,
                uniq=hid_uniq,
                bus=bus or BUS_BLUETOOTH,
                report_descriptor=rdesc,
            )
        )
    return found


def discover_controllers() -> list[PhysicalController]:
    """PlayStation controllers first: they can do the most."""
    others = [PhysicalController(p["path"], p["name"], p["vid"], p["pid"], p["model"], p["uniq"], p["bus"], b"") for p in gamepads.discover()]
    return discover_sony_controllers() + others


def get_feature(fd: int, report_id: int) -> bytes:
    buf = bytearray(256)
    buf[0] = report_id
    # HIDIOCGFEATURE(256) = _IOWR('H', 0x07, 256)
    n = fcntl.ioctl(fd, 0xC1004807, buf)
    return bytes(buf[: n if isinstance(n, int) and n > 0 else len(buf)])


def set_feature(fd: int, report: bytes) -> None:
    # HIDIOCSFEATURE(len) = _IOWR('H', 0x06, len)
    fcntl.ioctl(fd, (3 << 30) | (len(report) << 16) | (ord("H") << 8) | 0x06, bytearray(report))


def read_battery_voltage(fd: int, bluetooth: bool) -> int | None:
    """Ask a DualSense for its battery voltage in mV. Blocks; None if it does not answer."""
    try:
        set_feature(fd, build_battery_voltage_request(bluetooth))
        for _ in range(5):
            millivolts = parse_battery_voltage_reply(get_feature(fd, TEST_RESULT_REPORT))
            if millivolts is not None:
                return millivolts
            time.sleep(0.01)
    except OSError:
        pass
    return None
