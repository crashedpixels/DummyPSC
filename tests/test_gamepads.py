"""Xbox and Switch Pro controllers, and games' rumble, against a stand-in for the kernel's ioctls."""

from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest import mock

from dummycontroller import gamepads as g, virtual_devices as v
from dummycontroller.protocol import ControllerModel


def events(*items):
    return b"".join(v.INPUT_EVENT.pack(1, 2, *item) for item in items)


SYN = (v.EV_SYN, v.SYN_REPORT, 0)
STICK = (-32768, 32767)
XPAD = {v.ABS_X: STICK, v.ABS_Y: STICK, v.ABS_RX: STICK, v.ABS_RY: STICK, v.ABS_Z: (0, 1023), v.ABS_RZ: (0, 1023), v.ABS_HAT0X: (-1, 1), v.ABS_HAT0Y: (-1, 1)}
BLUETOOTH = {v.ABS_X: (0, 65535), v.ABS_Y: (0, 65535), v.ABS_Z: (0, 65535), v.ABS_RZ: (0, 65535), g.ABS_GAS: (0, 1023), g.ABS_BRAKE: (0, 1023), v.ABS_HAT0X: (-1, 1), v.ABS_HAT0Y: (-1, 1)}
SWITCH = {v.ABS_X: (-32767, 32767), v.ABS_Y: (-32767, 32767), v.ABS_RX: (-32767, 32767), v.ABS_RY: (-32767, 32767), v.ABS_HAT0X: (-1, 1), v.ABS_HAT0Y: (-1, 1)}


class TestGamepad(unittest.TestCase):
    def open(self, model, axes):
        self.axes, self.down, self.values, self.rumbled = axes, set(), {}, []
        dev, self.wire = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        dev.setblocking(False)
        self.addCleanup(self.wire.close)
        patch = mock.patch.object(g.fcntl, "ioctl", self.ioctl)
        patch.start()
        self.addCleanup(patch.stop)
        pad = g.Gamepad(dev.detach(), model)
        self.addCleanup(pad.close)
        self.assertTrue(self.grabbed)
        return pad

    def ioctl(self, fd, request, arg):
        if request == g.EVIOCGRAB:
            self.grabbed = arg == 1
        elif request == g.EVIOCGKEY:
            bits = bytearray(96)
            for code in self.down:
                bits[code // 8] |= 1 << code % 8
            return bytes(bits)
        elif request == g.EVIOCSFF:
            kind, effect_id, *_, strong, weak = struct.unpack_from("<HhHHHHHxxHH", arg)
            self.assertEqual((kind, len(arg)), (v.FF_RUMBLE, 48))
            self.rumbled.append((effect_id, strong, weak))
            struct.pack_into("<h", arg, 2, 4)
        else:
            low, high = self.axes.get(request - 0x80184540) or self.fail_axis()
            middle = 0 if low < 0 or high == 1023 else (low + high) // 2
            return struct.pack("<iiiiii", self.values.get(request - 0x80184540, middle), low, high, 0, 0, 0)
        return 0

    def fail_axis(self):
        raise OSError(22, "no such axis")

    def test_xbox_on_a_cable(self):
        pad = self.open(ControllerModel.XBOX, XPAD)
        self.assertFalse(pad.state.has_activity())
        self.wire.send(events((3, v.ABS_X, 32767), (3, v.ABS_RY, -32768), (3, v.ABS_Z, 1023), (3, v.ABS_HAT0Y, -1), (1, v.BTN_NORTH, 1), (1, v.BTN_SELECT, 1), SYN))
        s = pad.read()
        self.assertEqual((s.lx, s.ry, s.l2, s.l2_btn, s.dpad_y, s.square, s.triangle, s.share), (1, -1, 1, True, -1, True, False, True))
        self.wire.send(events((1, v.BTN_NORTH, 0)))
        self.assertIsNone(pad.read())  # the rest is still to come
        self.wire.send(events(SYN))
        self.assertFalse(pad.read().square)

    def test_xbox_on_bluetooth_has_its_axes_elsewhere(self):
        pad = self.open(ControllerModel.XBOX, BLUETOOTH)
        self.assertFalse(pad.state.has_activity())
        self.wire.send(events((3, v.ABS_Z, 65535), (3, g.ABS_GAS, 1023), SYN))
        s = pad.read()
        self.assertEqual((s.rx, s.r2, s.l2), (1, 1, 0))

    def test_switch_pro(self):
        pad = self.open(ControllerModel.SWITCH_PRO, SWITCH)
        self.wire.send(events((1, v.BTN_NORTH, 1), (1, g.BTN_TL2, 1), (1, g.BTN_Z, 1), SYN))
        s = pad.read()
        self.assertEqual((s.triangle, s.square, s.l2, s.l2_btn, s.touchpad_btn), (True, False, 1, True, True))

    def test_catches_up_after_missing_events(self):
        pad = self.open(ControllerModel.XBOX, XPAD)
        self.down, self.values = {v.BTN_SOUTH}, {v.ABS_X: 32767}
        self.wire.send(events((v.EV_SYN, g.SYN_DROPPED, 0), (1, v.BTN_EAST, 1), SYN))
        s = pad.read()
        self.assertEqual((s.cross, s.circle, s.lx), (True, False, 1))

    def test_rumble_and_unplugging(self):
        pad = self.open(ControllerModel.XBOX, XPAD)
        for strength in (255, 128, 0):
            pad.rumble(strength)
        self.assertEqual(self.rumbled, [(-1, 65535, 65535), (4, 32896, 32896)])
        self.assertEqual([v.INPUT_EVENT.unpack(self.wire.recv(24))[2:] for _ in range(3)], [(v.EV_FF, 4, 1), (v.EV_FF, 4, 1), (v.EV_FF, 4, 0)])
        self.wire.close()
        with self.assertRaises(OSError):
            pad.read()


class TestDiscovery(unittest.TestCase):
    def test_which_ones_count(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        def add(number, where, vid, pid, driver, key="7cdb000000000000 0 0 0 0"):
            parent = root / "devices" / where
            device = parent / "input" / f"input{number}"
            (device / "id").mkdir(parents=True)
            (device / "capabilities").mkdir()
            for path, text in (("id/bustype", "0005"), ("id/vendor", vid), ("id/product", pid), ("capabilities/key", key), ("uniq", "aa:bb")):
                (device / path).write_text(text + "\n")
            (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
            (parent / "driver").symlink_to(root / "drivers" / driver)
            (device / "device").symlink_to(parent)
            (root / "input" / f"event{number}").mkdir(parents=True)
            (root / "input" / f"event{number}" / "device").symlink_to(device)
            return parent

        add(2, "virtual/input/ours", "045e", "028e", "none")
        add(3, "usb/pdp", "0e6f", "0139", "xpad")
        pro = add(4, "virtual/misc/uhid/pro", "057e", "2009", "nintendo")
        add(5, "virtual/misc/uhid/imu", "057e", "2009", "nintendo", key="0")
        add(6, "usb/keyboard", "045e", "0745", "hid-generic", key="10000 7 ff9f207ac14057ff febeffdfffefffff fffffffffffffffe")
        add(7, "usb/other", "046d", "c216", "logitech")
        (pro / "power_supply" / "battery").mkdir(parents=True)
        (pro / "power_supply" / "battery" / "capacity_level").write_text("Low\n")
        (pro / "power_supply" / "battery" / "status").write_text("Discharging\n")
        with mock.patch.object(g, "INPUT", root / "input"):
            self.assertEqual([(p["path"], p["model"].value) for p in g.discover()], [("/dev/input/event3", "xbox"), ("/dev/input/event4", "switch_pro")])
            self.assertEqual((g.read_battery("/dev/input/event4"), g.read_battery("/dev/input/event3")), ((20, False), (None, False)))


class TestGameRumble(unittest.TestCase):
    def test_upload_play_and_erase(self):
        dev, game = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        dev.setblocking(False)
        self.addCleanup(game.close)
        answered = []

        def ioctl(fd, request, arg=0):
            if request == v.UI_BEGIN_FF_UPLOAD:
                self.assertEqual(len(arg), 104)
                struct.pack_into("<HhHHHHHxxHH", arg, 8, v.FF_RUMBLE, 3, 0, 0, 0, 500, 0, 0x8000, 0xC000)
            elif request == v.UI_BEGIN_FF_ERASE:
                struct.pack_into("<I", arg, 8, 3)
            elif request in (v.UI_END_FF_UPLOAD, v.UI_END_FF_ERASE):
                answered.append(struct.unpack_from("<Ii", arg))
            return 0

        with mock.patch.object(v.fcntl, "ioctl", ioctl), mock.patch.object(v.os, "open", return_value=dev.detach()), mock.patch.object(v, "time") as clock:
            clock.monotonic.return_value = 100.0
            pad = v.XboxUinputDevice()
            self.addCleanup(pad.close)
            pad.read_rumble()  # nothing there
            game.send(events((v.EV_UINPUT, v.UI_FF_UPLOAD, 7)))
            pad.read_rumble()
            self.assertEqual(pad.rumble_strength(), 0)
            game.send(events((v.EV_FF, 3, 1)))
            pad.read_rumble()
            self.assertEqual(pad.rumble_strength(), 0xC0)
            clock.monotonic.return_value = 100.6
            self.assertEqual(pad.rumble_strength(), 0)
            game.send(events((v.EV_FF, 3, 1), (v.EV_UINPUT, v.UI_FF_ERASE, 8), (v.EV_FF, 3, 1)))
            pad.read_rumble()
            self.assertEqual((pad.rumble_strength(), answered), (0, [(7, 0), (8, 0)]))


if __name__ == "__main__":
    unittest.main()
