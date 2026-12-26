"""Sony PlayStation HID protocol definitions, CRC32 helpers, and unified input/output parsing."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import zlib

SONY_VID = 0x054C
XBOX_VID = 0x045E
XBOX_360_PID = 0x028E


class ControllerModel(str, Enum):
    DS3 = "ds3"
    DS4_V1 = "ds4_v1"
    DS4_V2 = "ds4_v2"
    DS4_DONGLE = "ds4_dongle"
    DUALSENSE = "dualsense"
    DUALSENSE_EDGE = "dualsense_edge"
    XBOX = "xbox"  # these two are read by gamepads.py
    SWITCH_PRO = "switch_pro"
    UNKNOWN = "unknown"


SONY_MODELS: dict[int, tuple[ControllerModel, str]] = {
    0x0268: (ControllerModel.DS3, "Sony PLAYSTATION(R)3 Controller"),
    0x05C4: (ControllerModel.DS4_V1, "Sony Interactive Entertainment Wireless Controller"),
    0x09CC: (ControllerModel.DS4_V2, "Sony Interactive Entertainment Wireless Controller"),
    0x0BA0: (ControllerModel.DS4_DONGLE, "Sony Interactive Entertainment Wireless Controller"),
    0x0CE6: (ControllerModel.DUALSENSE, "Sony Interactive Entertainment DualSense Wireless Controller"),
    0x0DF2: (ControllerModel.DUALSENSE_EDGE, "Sony Interactive Entertainment DualSense Edge Wireless Controller"),
}


def identify_sony_model(vid: int, pid: int) -> tuple[ControllerModel, str] | None:
    """Return (ControllerModel, canonical_name) if VID/PID is a known Sony controller."""
    if vid != SONY_VID:
        return None
    return SONY_MODELS.get(pid)


def compute_bt_crc32(seed: int, payload: bytes) -> int:
    """Compute IEEE 802.3 CRC32 used by DS4/DualSense Bluetooth HID reports.

    Args:
        seed: 0xA1 for input reports, 0xA2 for output reports, 0xA3 for feature reports.
        payload: Report bytes excluding the trailing 4-byte CRC32.
    """
    return zlib.crc32(bytes([seed]) + payload) & 0xFFFFFFFF


def verify_bt_crc32(seed: int, report: bytes) -> bool:
    """Verify the trailing 4-byte little-endian CRC32 on a Bluetooth HID report."""
    if len(report) < 5:
        return False
    expected = int.from_bytes(report[-4:], "little")
    return compute_bt_crc32(seed, report[:-4]) == expected


def attach_bt_crc32(seed: int, payload_without_crc: bytes) -> bytes:
    """Append a 4-byte little-endian Bluetooth CRC32 checksum."""
    crc = compute_bt_crc32(seed, payload_without_crc)
    return payload_without_crc + crc.to_bytes(4, "little")


# Feature reports carrying the controller's own MAC: (offset, little_endian)
_MAC_REPORTS: dict[ControllerModel, dict[int, tuple[int, bool]]] = {
    ControllerModel.DS3: {0xF2: (4, False)},
    ControllerModel.DS4_V1: {0x12: (1, True), 0x81: (1, True)},
    ControllerModel.DS4_V2: {0x12: (1, True), 0x81: (1, True)},
    ControllerModel.DS4_DONGLE: {0x12: (1, True), 0x81: (1, True)},
    ControllerModel.DUALSENSE: {0x09: (1, True)},
    ControllerModel.DUALSENSE_EDGE: {0x09: (1, True)},
}


def virtual_mac(mac: bytes) -> bytes:
    """Derive the virtual controller's MAC (most significant byte first).

    hid-playstation and hid-sony refuse a second device with the same MAC, so the
    virtual controller cannot reuse the physical one's. Flipping the "locally
    administered" bit gives a distinct address that is stable per controller.
    """
    return bytes([mac[0] ^ 0x02]) + mac[1:]


def virtual_uniq(uniq: str, override: bytes | None = None) -> str:
    """Map a physical `uniq` MAC string to the virtual one (or to `override`)."""
    if override is None:
        try:
            mac = bytes(int(part, 16) for part in uniq.split(":"))  # ValueError if not all bytes
        except ValueError:
            return uniq
        if len(mac) != 6:
            return uniq
        override = virtual_mac(mac)
    return override.hex(":")


def rewrite_mac_report(model: ControllerModel, report: bytes, override: bytes | None = None) -> bytes:
    """Replace the MAC in a feature report so it agrees with `virtual_uniq`."""
    entry = _MAC_REPORTS.get(model, {}).get(report[0]) if report else None
    if entry is None:
        return report
    offset, little_endian = entry
    if len(report) < offset + 6:
        return report
    mac = report[offset : offset + 6]
    if little_endian:
        mac = mac[::-1]
    mac = virtual_mac(mac) if override is None else override
    if little_endian:
        mac = mac[::-1]
    patched = report[:offset] + mac + report[offset + 6 :]
    # Bluetooth feature reports end in a CRC the kernel verifies; USB ones do not
    if verify_bt_crc32(0xA3, report):
        patched = attach_bt_crc32(0xA3, patched[:-4])
    return patched


# DualSense factory test channel: write [0x80, device, action], then poll 0x81 until it
# echoes the command with status 2. "Analog data / battery" (4, 3) only reads; its
# result starts with the battery voltage in mV. Undocumented; command and layout as
# used by daidr/dualsense-tester and dualshock-tools.
TEST_COMMAND_REPORT = 0x80
TEST_RESULT_REPORT = 0x81
TEST_REPORT_SIZE = 64
_READ_BATTERY_COMMAND = bytes([4, 3])


def supports_battery_voltage(model: ControllerModel) -> bool:
    return model in (ControllerModel.DUALSENSE, ControllerModel.DUALSENSE_EDGE)


def build_battery_voltage_request(bluetooth: bool) -> bytes:
    report = (bytes([TEST_COMMAND_REPORT]) + _READ_BATTERY_COMMAND).ljust(TEST_REPORT_SIZE, b"\x00")
    if bluetooth:
        # Feature reports sent to the controller use seed 0x53, unlike the 0xA3 of replies
        report = attach_bt_crc32(0x53, report[:-4])
    return report


def parse_battery_voltage_reply(report: bytes) -> int | None:
    """Return millivolts, or None if this is not a finished, plausible answer."""
    if len(report) < 6 or report[:4] != bytes([TEST_RESULT_REPORT]) + _READ_BATTERY_COMMAND + b"\x02":
        return None
    millivolts = int.from_bytes(report[4:6], "little")
    return millivolts if 2500 <= millivolts <= 4500 else None


@dataclass
class UnifiedState:
    """Normalized controller state extracted from raw DS3/DS4/DualSense HID reports."""

    # Sticks normalized to [-1.0, 1.0]
    lx: float = 0.0
    ly: float = 0.0
    rx: float = 0.0
    ry: float = 0.0

    # Triggers normalized to [0.0, 1.0]
    l2: float = 0.0
    r2: float = 0.0

    # D-Pad: (-1 left, 0 center, 1 right), (-1 up, 0 center, 1 down)
    dpad_x: int = 0
    dpad_y: int = 0

    # Buttons
    cross: bool = False
    circle: bool = False
    square: bool = False
    triangle: bool = False
    l1: bool = False
    r1: bool = False
    l2_btn: bool = False
    r2_btn: bool = False
    share: bool = False
    options: bool = False
    l3: bool = False
    r3: bool = False
    ps: bool = False
    touchpad_btn: bool = False
    mute: bool = False

    # Power & sensors
    battery_pct: int | None = None
    charging: bool = False
    imu_active: bool = False
    raw_extra: dict = field(default_factory=dict)

    def has_activity(self, stick_deadzone: float = 0.08) -> bool:
        """Return True if any button, trigger, d-pad, or stick exceeds deadzone."""
        if any((
            self.cross, self.circle, self.square, self.triangle,
            self.l1, self.r1, self.l2_btn, self.r2_btn,
            self.share, self.options, self.l3, self.r3,
            self.ps, self.touchpad_btn, self.mute,
            self.dpad_x != 0, self.dpad_y != 0,
            self.l2 > stick_deadzone, self.r2 > stick_deadzone,
        )):
            return True
        return (
            abs(self.lx) > stick_deadzone
            or abs(self.ly) > stick_deadzone
            or abs(self.rx) > stick_deadzone
            or abs(self.ry) > stick_deadzone
        )


def _u8_to_axis(val: int) -> float:
    return max(-1.0, min(1.0, (val - 128) / 127.0))


def _decode_dpad(nibble: int) -> tuple[int, int]:
    # 0=N, 1=NE, 2=E, 3=SE, 4=S, 5=SW, 6=W, 7=NW, 8=released
    table = {
        0: (0, -1),
        1: (1, -1),
        2: (1, 0),
        3: (1, 1),
        4: (0, 1),
        5: (-1, 1),
        6: (-1, 0),
        7: (-1, -1),
    }
    return table.get(nibble & 0x0F, (0, 0))


def _parse_ds4_body(body: bytes) -> UnifiedState:
    """Parse common DS4 button/axis/battery payload starting at LX byte."""
    if len(body) < 30:
        return UnifiedState()
    lx, ly, rx, ry = body[0], body[1], body[2], body[3]
    b0, b1, b2 = body[4], body[5], body[6]
    l2_raw, r2_raw = body[7], body[8]
    dpad_x, dpad_y = _decode_dpad(b0 & 0x0F)

    # Battery byte (offset 29 in standard DS4 body)
    bat_byte = body[29]
    charging = bool(bat_byte & 0x10)
    raw_level = bat_byte & 0x0F
    battery_pct = min(100, (raw_level + 1) * 10) if raw_level <= 10 else None

    return UnifiedState(
        lx=_u8_to_axis(lx),
        ly=_u8_to_axis(ly),
        rx=_u8_to_axis(rx),
        ry=_u8_to_axis(ry),
        l2=l2_raw / 255.0,
        r2=r2_raw / 255.0,
        dpad_x=dpad_x,
        dpad_y=dpad_y,
        square=bool(b0 & 0x10),
        cross=bool(b0 & 0x20),
        circle=bool(b0 & 0x40),
        triangle=bool(b0 & 0x80),
        l1=bool(b1 & 0x01),
        r1=bool(b1 & 0x02),
        l2_btn=bool(b1 & 0x04),
        r2_btn=bool(b1 & 0x08),
        share=bool(b1 & 0x10),
        options=bool(b1 & 0x20),
        l3=bool(b1 & 0x40),
        r3=bool(b1 & 0x80),
        ps=bool(b2 & 0x01),
        touchpad_btn=bool(b2 & 0x02),
        battery_pct=battery_pct,
        charging=charging,
    )


def _parse_dualsense_body(body: bytes) -> UnifiedState:
    """Parse the DualSense payload shared by BT 0x31 and USB 0x01, starting at LX byte."""
    if len(body) < 54:
        return UnifiedState()
    lx, ly, rx, ry = body[0], body[1], body[2], body[3]
    l2_raw, r2_raw = body[4], body[5]
    # Note: byte 6 is the sequence counter
    b0, b1, b2 = body[7], body[8], body[9]
    dpad_x, dpad_y = _decode_dpad(b0 & 0x0F)

    status0 = body[52]
    charging = ((status0 >> 4) & 0x0F) in (1, 2)
    raw_level = status0 & 0x0F
    battery_pct = min(100, (raw_level * 10) + 5) if raw_level <= 10 else None

    return UnifiedState(
        lx=_u8_to_axis(lx),
        ly=_u8_to_axis(ly),
        rx=_u8_to_axis(rx),
        ry=_u8_to_axis(ry),
        l2=l2_raw / 255.0,
        r2=r2_raw / 255.0,
        dpad_x=dpad_x,
        dpad_y=dpad_y,
        square=bool(b0 & 0x10),
        cross=bool(b0 & 0x20),
        circle=bool(b0 & 0x40),
        triangle=bool(b0 & 0x80),
        l1=bool(b1 & 0x01),
        r1=bool(b1 & 0x02),
        l2_btn=bool(b1 & 0x04),
        r2_btn=bool(b1 & 0x08),
        share=bool(b1 & 0x10),
        options=bool(b1 & 0x20),
        l3=bool(b1 & 0x40),
        r3=bool(b1 & 0x80),
        ps=bool(b2 & 0x01),
        touchpad_btn=bool(b2 & 0x02),
        mute=bool(b2 & 0x04),
        battery_pct=battery_pct,
        charging=charging,
    )


def parse_input_report(model: ControllerModel, report: bytes) -> UnifiedState | None:
    """Parse a raw Bluetooth/USB HID input report into UnifiedState."""
    if not report:
        return None
    report_id = report[0]

    if model in (ControllerModel.DS4_V1, ControllerModel.DS4_V2, ControllerModel.DS4_DONGLE):
        if report_id == 0x11 and len(report) >= 78:
            # Bluetooth full report: [0x11, 0xC0, 0x00, LX, ...]
            return _parse_ds4_body(report[3:])
        if report_id == 0x01 and len(report) >= 64:
            # USB report: [0x01, LX, ...]
            return _parse_ds4_body(report[1:])
        return None

    if model in (ControllerModel.DUALSENSE, ControllerModel.DUALSENSE_EDGE):
        if report_id == 0x31 and len(report) >= 78:
            # Bluetooth full report: [0x31, 0x02, LX, ...]
            return _parse_dualsense_body(report[2:])
        if report_id == 0x01 and len(report) >= 64:
            # USB report: [0x01, LX, ...] with the same body as Bluetooth 0x31
            return _parse_dualsense_body(report[1:])
        if report_id == 0x01 and len(report) >= 10:
            # Simple BT report: [0x01, LX, LY, RX, RY, buttons(3), L2, R2]
            lx, ly, rx, ry = report[1], report[2], report[3], report[4]
            b0, b1, b2 = report[5], report[6], report[7]
            dpad_x, dpad_y = _decode_dpad(b0 & 0x0F)
            return UnifiedState(
                lx=_u8_to_axis(lx),
                ly=_u8_to_axis(ly),
                rx=_u8_to_axis(rx),
                ry=_u8_to_axis(ry),
                l2=report[8] / 255.0,
                r2=report[9] / 255.0,
                dpad_x=dpad_x,
                dpad_y=dpad_y,
                square=bool(b0 & 0x10),
                cross=bool(b0 & 0x20),
                circle=bool(b0 & 0x40),
                triangle=bool(b0 & 0x80),
                l1=bool(b1 & 0x01),
                r1=bool(b1 & 0x02),
                l2_btn=bool(b1 & 0x04),
                r2_btn=bool(b1 & 0x08),
                share=bool(b1 & 0x10),
                options=bool(b1 & 0x20),
                l3=bool(b1 & 0x40),
                r3=bool(b1 & 0x80),
                ps=bool(b2 & 0x01),
                touchpad_btn=bool(b2 & 0x02),
            )
        return None

    return None


def mask_input_imu(model: ControllerModel, report: bytes) -> bytes:
    """Zero out gyro/accelerometer bytes in DS4/DualSense BT input reports when IMU gating is enabled."""
    if not report:
        return report
    buf = bytearray(report)
    if model in (ControllerModel.DS4_V1, ControllerModel.DS4_V2) and buf[0] == 0x11 and len(buf) >= 78:
        # DS4 BT gyro/accel occupy bytes 15..26 (12 bytes)
        buf[15:27] = b"\x00" * 12
        return attach_bt_crc32(0xA1, bytes(buf[:-4]))
    if model in (ControllerModel.DUALSENSE, ControllerModel.DUALSENSE_EDGE) and buf[0] == 0x31 and len(buf) >= 78:
        # DualSense BT gyro/accel occupy bytes 17..28 (12 bytes)
        buf[17:29] = b"\x00" * 12
        return attach_bt_crc32(0xA1, bytes(buf[:-4]))
    return report


_DS4_MODELS = (ControllerModel.DS4_V1, ControllerModel.DS4_V2)
_DS5_MODELS = (ControllerModel.DUALSENSE, ControllerModel.DUALSENSE_EDGE)


def parse_color(value: str) -> tuple[int, int, int] | None:
    """'#rrggbb' to an RGB tuple; None for an empty string."""
    return tuple(bytes.fromhex(value.lstrip("#"))) if value else None


def has_lightbar(model: ControllerModel) -> bool:
    return model in _DS4_MODELS or model in _DS5_MODELS


def _lightbar_field(model: ControllerModel, report: bytes) -> tuple[int, int, int] | None:
    """(flag byte, flag bit, offset of RGB) of an output report, or None if it has no lightbar."""
    if model in _DS4_MODELS:
        if report[0] == 0x11 and len(report) >= 78:
            return 3, 0x02, 8
        if report[0] == 0x05 and len(report) >= 9:
            return 1, 0x02, 6
    if model in _DS5_MODELS:
        if report[0] == 0x31 and len(report) >= 78:
            c = _ds5_bt_common(report)
            return c + 1, 0x04, c + 44
        if report[0] == 0x02 and len(report) >= 48:
            return 2, 0x04, 45
    return None


def _ds5_bt_common(report: bytes) -> int:
    # Two layouts are in use. Linux hid-playstation sends
    # [0x31, seq << 4, 0x10, common...]; some userspace drivers send
    # [0x31, 0x02, common...] with no separate tag byte.
    return 2 if report[1] & 0x02 else 3


def output_report_color(model: ControllerModel, report: bytes) -> tuple[int, int, int] | None:
    """The lightbar color an output report sets, or None if it leaves the color alone."""
    field = _lightbar_field(model, report) if report else None
    if not field or not report[field[0]] & field[1]:
        return None
    return tuple(report[field[2] : field[2] + 3])


def _output_report(model: ControllerModel, bluetooth: bool, seq: int) -> bytearray | None:
    """An output report that changes nothing yet. None for models without a lightbar."""
    if model in _DS4_MODELS:
        buf = bytearray(78 if bluetooth else 32)
        buf[0:2] = b"\x11\xc0" if bluetooth else b"\x05\x00"  # 0xC0: HID data with CRC
    elif model in _DS5_MODELS:
        buf = bytearray(78 if bluetooth else 63)
        buf[0:3] = bytes((0x31, (seq & 0x0F) << 4, 0x10)) if bluetooth else b"\x02\x00\x00"
    else:
        return None
    return buf


def _seal(buf: bytearray) -> bytes:
    return attach_bt_crc32(0xA2, bytes(buf[:-4])) if buf[0] in (0x11, 0x31) else bytes(buf)


def build_lightbar_report(
    model: ControllerModel, bluetooth: bool, rgb: tuple[int, int, int], seq: int = 0
) -> bytes | None:
    """An output report that sets only the lightbar. None for models without one."""
    buf = _output_report(model, bluetooth, seq)
    if buf is None:
        return None
    flag_byte, flag, offset = _lightbar_field(model, buf)
    buf[flag_byte] = flag
    buf[offset : offset + 3] = bytes(rgb)
    return _seal(buf)


def _motor_field(model: ControllerModel, buf: bytes) -> tuple[int, int, int]:
    """(flag byte, flag bits, offset of the right and left motor) of an output report."""
    if model in _DS4_MODELS:
        return (3, 0x01, 6) if buf[0] == 0x11 else (1, 0x01, 4)
    c = _ds5_bt_common(buf) if buf[0] == 0x31 else 1
    return c, 0x03, c + 2


def build_rumble_report(model: ControllerModel, bluetooth: bool, strength: int, seq: int = 0) -> bytes | None:
    """An output report that sets only the rumble motors (0-255). None for models we can't rumble."""
    buf = _output_report(model, bluetooth, seq)
    if buf is None:
        return None
    flag_byte, flags, offset = _motor_field(model, buf)
    buf[flag_byte] = flags
    buf[offset : offset + 2] = bytes((strength, strength))
    return _seal(buf)


def scale_color(rgb: tuple[int, int, int], scale: float) -> tuple[int, int, int]:
    return tuple(int(v * max(0.0, min(1.0, scale))) for v in rgb)


def transform_output_report(
    model: ControllerModel,
    report: bytes,
    *,
    lightbar_scale: float = 1.0,
    lightbar_color: tuple[int, int, int] | None = None,
    suppress_rumble: bool = False,
    release_adaptive_triggers: bool = False,
    rumble: int = 0,
) -> bytes:
    """Apply lightbar, rumble, and trigger settings to an output report; fix the Bluetooth CRC32.

    `lightbar_color` replaces the color chosen by the game. `rumble` (0-255) is the least it rumbles.
    """
    color = output_report_color(model, report)
    field = _lightbar_field(model, report) if report else None
    if not field:
        return report

    buf = bytearray(report)
    if color is not None:
        buf[field[2] : field[2] + 3] = bytes(scale_color(lightbar_color or color, lightbar_scale))

    flag_byte, flags, motors = _motor_field(model, buf)
    if suppress_rumble:
        buf[motors : motors + 2] = b"\0\0"
    elif rumble:
        game = buf[motors : motors + 2] if buf[flag_byte] & 0x01 else b"\0\0"
        buf[motors : motors + 2] = bytes(max(rumble, m) for m in game)
        buf[flag_byte] |= flags

    if model in _DS5_MODELS:
        # common: +0 valid_flag0, +1 valid_flag1, +2/+3 right/left motor,
        # +10/+21 right/left trigger mode, +44..46 lightbar RGB
        c = _ds5_bt_common(buf) if buf[0] == 0x31 else 1
        if release_adaptive_triggers:
            # 0x05 = reset/off; valid_flag0 bits 2 and 3 enable the trigger fields
            buf[c] |= 0x0C
            buf[c + 10] = 0x05
            buf[c + 21] = 0x05
        if lightbar_color is not None:
            buf[c + 1] &= ~0x08  # "release LEDs" would drop our color

    return _seal(buf)
