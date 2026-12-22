"""Linux kernel virtual device backends: Native Sony via /dev/uhid and Xbox 360 via /dev/uinput."""

from __future__ import annotations

import errno
import fcntl
import os
import struct

from .protocol import UnifiedState, XBOX_360_PID, XBOX_VID

# --- Linux UHID constants (linux/uhid.h) ---
UHID_DESTROY = 1
UHID_START = 2
UHID_STOP = 3
UHID_OPEN = 4
UHID_CLOSE = 5
UHID_OUTPUT = 6
UHID_GET_REPORT = 9
UHID_GET_REPORT_REPLY = 10
UHID_CREATE2 = 11
UHID_INPUT2 = 12
UHID_SET_REPORT = 13
UHID_SET_REPORT_REPLY = 14

BUS_USB = 0x03
BUS_BLUETOOTH = 0x05

UHID_DATA_MAX = 4096
# struct uhid_event { __u32 type; union { ... } u; }
UHID_EVENT_SIZE = 4 + 4380  # conservative read buffer matching kernel struct size

# --- Linux uinput / input constants (linux/uinput.h, linux/input-event-codes.h) ---
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_ABSBIT = 0x40045567
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504
UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0x00

BTN_SOUTH = 0x130  # A
BTN_EAST = 0x131   # B
BTN_NORTH = 0x133  # X
BTN_WEST = 0x134   # Y
BTN_TL = 0x136     # LB
BTN_TR = 0x137     # RB
BTN_SELECT = 0x13A # Back
BTN_START = 0x13B  # Start
BTN_MODE = 0x13C   # Guide
BTN_THUMBL = 0x13D # L3
BTN_THUMBR = 0x13E # R3

ABS_X = 0x00
ABS_Y = 0x01
ABS_Z = 0x02     # LT
ABS_RX = 0x03
ABS_RY = 0x04
ABS_RZ = 0x05    # RT
ABS_HAT0X = 0x10
ABS_HAT0Y = 0x11


class UhidDevice:
    """Virtual native Sony HID controller backed by /dev/uhid.

    Creates a genuine /dev/hidraw* node with matching Sony VID/PID, descriptor,
    and deterministic `uniq` (a MAC derived from the physical one) so Steam Input recognizes it natively.
    """

    def __init__(
        self,
        *,
        name: str,
        vendor: int,
        product: int,
        report_descriptor: bytes,
        uniq: str = "",
        bus: int = BUS_BLUETOOTH,
        version: int = 0x0100,
        country: int = 0,
    ) -> None:
        self.name = name
        self.vendor = vendor
        self.product = product
        self.uniq = uniq
        self.fd = os.open("/dev/uhid", os.O_RDWR | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            self._create(name, report_descriptor, uniq, bus, vendor, product, version, country)
        except OSError:
            os.close(self.fd)
            self.fd = -1
            raise

    def _create(
        self,
        name: str,
        rdesc: bytes,
        uniq: str,
        bus: int,
        vendor: int,
        product: int,
        version: int,
        country: int,
    ) -> None:
        # struct uhid_create2_req:
        #   name[128], phys[64], uniq[64], rd_size(H), bus(H),
        #   vendor(I), product(I), version(I), country(I), rd_data[4096]
        name_b = name.encode("utf-8")[:127].ljust(128, b"\x00")
        phys_b = b"psctrl/uhid".ljust(64, b"\x00")
        uniq_b = uniq.encode("utf-8")[:63].ljust(64, b"\x00")
        rd_data = rdesc[:UHID_DATA_MAX].ljust(UHID_DATA_MAX, b"\x00")
        payload = struct.pack(
            "<I128s64s64sHHIIII4096s",
            UHID_CREATE2,
            name_b,
            phys_b,
            uniq_b,
            len(rdesc),
            bus,
            vendor,
            product,
            version,
            country,
            rd_data,
        )
        os.write(self.fd, payload)

    def send_input(self, report: bytes) -> None:
        """Emit a raw HID input report via UHID_INPUT2."""
        size = min(len(report), UHID_DATA_MAX)
        payload = struct.pack("<IH", UHID_INPUT2, size) + report[:size]
        os.write(self.fd, payload)

    def read_events(self) -> list[tuple[str, bytes]]:
        """Read pending kernel UHID events (output reports, feature requests)."""
        events: list[tuple[str, bytes]] = []
        while True:
            try:
                data = os.read(self.fd, UHID_EVENT_SIZE)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                raise
            if len(data) < 4:
                break
            ev_type = struct.unpack_from("<I", data, 0)[0]
            if ev_type == UHID_OUTPUT and len(data) >= 6 + UHID_DATA_MAX:
                size = struct.unpack_from("<H", data, 4 + UHID_DATA_MAX)[0]
                report = data[4 : 4 + min(size, UHID_DATA_MAX)]
                events.append(("output", report))
            elif ev_type == UHID_GET_REPORT and len(data) >= 10:
                events.append(("get_report", data[4:10]))
            elif ev_type == UHID_SET_REPORT and len(data) >= 12:
                events.append(("set_report", data[4:]))
        return events

    def reply_get_report(self, req_id: int, err: int, report: bytes) -> None:
        size = min(len(report), UHID_DATA_MAX)
        payload = struct.pack("<IIHH", UHID_GET_REPORT_REPLY, req_id, err, size) + report[:size]
        os.write(self.fd, payload)

    def reply_set_report(self, req_id: int, err: int) -> None:
        payload = struct.pack("<IIH", UHID_SET_REPORT_REPLY, req_id, err)
        os.write(self.fd, payload)

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.write(self.fd, struct.pack("<I", UHID_DESTROY))
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1


class XboxUinputDevice:
    """Virtual Xbox 360 Controller (045E:028E) backed by /dev/uinput."""

    NAME = "Microsoft X-Box 360 pad"

    def __init__(self) -> None:
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            self._configure()
        except OSError:
            os.close(self.fd)
            self.fd = -1
            raise
        self._last_state: dict[tuple[int, int], int] = {}

    def _configure(self) -> None:
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
        fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_SYN)

        for key in (
            BTN_SOUTH, BTN_EAST, BTN_NORTH, BTN_WEST,
            BTN_TL, BTN_TR, BTN_SELECT, BTN_START,
            BTN_MODE, BTN_THUMBL, BTN_THUMBR,
        ):
            fcntl.ioctl(self.fd, UI_SET_KEYBIT, key)

        abs_specs = [
            (ABS_X, -32768, 32767, 16, 128),
            (ABS_Y, -32768, 32767, 16, 128),
            (ABS_RX, -32768, 32767, 16, 128),
            (ABS_RY, -32768, 32767, 16, 128),
            (ABS_Z, 0, 255, 0, 0),
            (ABS_RZ, 0, 255, 0, 0),
            (ABS_HAT0X, -1, 1, 0, 0),
            (ABS_HAT0Y, -1, 1, 0, 0),
        ]
        for code, minimum, maximum, fuzz, flat in abs_specs:
            fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
            # struct uinput_abs_setup { __u16 code; struct input_absinfo absinfo; }
            setup = struct.pack("<HHiiiiii", code, 0, 0, minimum, maximum, fuzz, flat, 0)
            fcntl.ioctl(self.fd, UI_ABS_SETUP, setup)

        # struct uinput_setup { struct input_id id; char name[80]; __u32 ff_effects_max; }
        name_b = self.NAME.encode("utf-8")[:79].ljust(80, b"\x00")
        dev_setup = struct.pack("<HHHH80sI", BUS_USB, XBOX_VID, XBOX_360_PID, 0x0110, name_b, 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, dev_setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def _emit(self, ev_type: int, code: int, value: int, buf: bytearray) -> None:
        key = (ev_type, code)
        if self._last_state.get(key) == value:
            return
        self._last_state[key] = value
        # struct input_event on 64-bit Linux: timeval(qq), type(H), code(H), value(i)
        buf += struct.pack("<qqHHi", 0, 0, ev_type, code, value)

    def send_state(self, state: UnifiedState) -> None:
        """Translate UnifiedState (PlayStation layout) to Xbox 360 input events."""
        buf = bytearray()
        # Face buttons: Cross->A, Circle->B, Square->X, Triangle->Y
        self._emit(EV_KEY, BTN_SOUTH, int(state.cross), buf)
        self._emit(EV_KEY, BTN_EAST, int(state.circle), buf)
        self._emit(EV_KEY, BTN_NORTH, int(state.square), buf)
        self._emit(EV_KEY, BTN_WEST, int(state.triangle), buf)
        self._emit(EV_KEY, BTN_TL, int(state.l1), buf)
        self._emit(EV_KEY, BTN_TR, int(state.r1), buf)
        self._emit(EV_KEY, BTN_SELECT, int(state.share), buf)
        self._emit(EV_KEY, BTN_START, int(state.options), buf)
        self._emit(EV_KEY, BTN_MODE, int(state.ps), buf)
        self._emit(EV_KEY, BTN_THUMBL, int(state.l3), buf)
        self._emit(EV_KEY, BTN_THUMBR, int(state.r3), buf)

        self._emit(EV_ABS, ABS_X, int(max(-32768, min(32767, state.lx * 32767))), buf)
        self._emit(EV_ABS, ABS_Y, int(max(-32768, min(32767, state.ly * 32767))), buf)
        self._emit(EV_ABS, ABS_RX, int(max(-32768, min(32767, state.rx * 32767))), buf)
        self._emit(EV_ABS, ABS_RY, int(max(-32768, min(32767, state.ry * 32767))), buf)
        self._emit(EV_ABS, ABS_Z, int(max(0, min(255, state.l2 * 255))), buf)
        self._emit(EV_ABS, ABS_RZ, int(max(0, min(255, state.r2 * 255))), buf)
        self._emit(EV_ABS, ABS_HAT0X, int(state.dpad_x), buf)
        self._emit(EV_ABS, ABS_HAT0Y, int(state.dpad_y), buf)

        if buf:
            buf += struct.pack("<qqHHi", 0, 0, EV_SYN, SYN_REPORT, 0)
            os.write(self.fd, bytes(buf))

    def close(self) -> None:
        if self.fd >= 0:
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1
