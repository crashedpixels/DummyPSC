"""The hide helper (a script outside the package) and its client, over a real socket."""

from importlib.machinery import SourceFileLoader
import importlib.util
import os
from pathlib import Path
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

from dummycontroller.hiding import ControllerHider

SCRIPT = Path(__file__).parent.parent / "config" / "dummycontroller-hide"


def load_helper():
    loader = SourceFileLoader("dummycontroller_hide", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("dummycontroller_hide", loader))
    with mock.patch("sys.dont_write_bytecode", True):
        loader.exec_module(module)
    return module


class TestHiding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.h = load_helper()
        self.h.FLAG = self.root / "run" / "hide"
        self.h.HID_DEVICES = self.root / "devices"
        self.h.HIDRAW = self.root / "hidraw"
        self.h.GRACE_SECONDS = 0.2
        self.h.SEAT = self.root / "seat0"  # we are logged in at the screen
        self.h.SEAT.write_text(f"ACTIVE=1\nACTIVE_UID={os.getuid()}\n")
        self.h.subprocess = mock.Mock()
        self.h.print = lambda *a, **k: None
        self.driver = self.root / "driver"
        self.driver.mkdir()
        self.add("0005:054C:0CE6.0001", "0005:0000054C:00000CE6", "aa:bb", "hidraw0")
        self.add("0005:054C:0CE6.0002", "0005:0000054C:00000CE6", "dummycontroller/uhid", "hidraw1")
        self.add("0003:046D:C52B.0003", "0003:0000046D:0000C52B", "usb", "hidraw2")

    def add(self, name, hid_id, phys, hidraw):
        dev = self.h.HID_DEVICES / name
        dev.mkdir(parents=True)
        (dev / "uevent").write_text(f"DRIVER=x\nHID_ID={hid_id}\nHID_PHYS={phys}\n")
        (dev / "driver").symlink_to(self.driver)
        (self.h.HIDRAW / hidraw).mkdir(parents=True)
        (self.h.HIDRAW / hidraw / "device").symlink_to(dev)

    def start(self):
        path = str(self.root / "s")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen()

        def run():
            self.h.serve(listener)
            self.h.restore()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return ControllerHider(path)

    def test_only_the_real_controller_is_reregistered_and_handed_out(self):
        hider = self.start()
        hider.acquire()
        self.assertTrue(self.h.FLAG.exists())
        self.assertEqual((self.driver / "unbind").read_text(), "0005:054C:0CE6.0001")
        self.assertEqual((self.driver / "bind").read_text(), "0005:054C:0CE6.0001")
        started = time.monotonic()
        self.assertTrue(hider.active)
        self.assertLess(time.monotonic() - started, 0.5)

        real_open = os.open
        with mock.patch.object(self.h.os, "open", lambda p, f: real_open("/dev/null", f) if p == "/dev/hidraw0" else self.fail(p)):
            fd = hider.open("/dev/hidraw0")
            self.assertFalse(os.get_inheritable(fd))
            os.close(fd)
            for other in ("hidraw1", "hidraw2", "../mem", "hidraw0/../x"):
                with self.assertRaises(OSError):
                    hider.open("/x/" + other if "/" not in other else other)
        self.assertTrue(hider.active)

        hider.release()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.h.FLAG.exists())

    def test_other_controllers(self):
        self.add("0005:045E:0B13.0004", "0005:0000045E:00000B13", "aa", "hidraw3")
        self.add("0003:057E:2009.0005", "0003:0000057E:00002009", "usb", "hidraw4")
        self.add("0003:045E:0745.0006", "0003:0000045E:00000745", "usb", "hidraw5")  # a Microsoft keyboard
        real = [d.name for d in sorted(self.h.HID_DEVICES.iterdir()) if self.h.is_real_controller(d)]
        self.assertEqual(real, ["0003:057E:2009.0005", "0005:045E:0B13.0004", "0005:054C:0CE6.0001"])
        self.h.INPUT = self.root / "input"
        xpad = self.root / "xpad"
        xpad.mkdir()
        usb = self.root / "usb"
        usb.mkdir()
        (usb / "driver").symlink_to(xpad)
        for name, parent in (("event3", self.h.HID_DEVICES / "0005:045E:0B13.0004"), ("event5", self.h.HID_DEVICES / "0003:045E:0745.0006"), ("event7", usb)):
            (self.h.INPUT / name / "device").mkdir(parents=True)
            (self.h.INPUT / name / "device" / "device").symlink_to(parent)
        hider = self.start()
        hider.acquire()
        real_open = os.open
        opened = []
        with mock.patch.object(self.h.os, "open", lambda p, f: (opened.append(p), real_open("/dev/null", f))[1]), \
                mock.patch.object(self.h, "holders", lambda node: ["steam"] if node.endswith("event7") else []):
            for name in ("event3", "event7"):
                os.close(hider.open(f"/dev/input/{name}"))
            with self.assertRaises(OSError):
                hider.open("/dev/input/event5")
        self.assertEqual(opened, ["/dev/input/event3", "/dev/input/event7"])
        hider.release()
        self.thread.join(5)
        self.assertIn(mock.call(["udevadm", "trigger", "--action=change", str(self.h.INPUT / "event7")], check=False), self.h.subprocess.run.call_args_list)

    def test_the_udev_rules_know_the_same_controllers(self):
        rules = (SCRIPT.parent / "72-dummycontroller-hide.rules").read_text()
        ids = re.findall(r"\*:([0-9A-F]{4}):([0-9A-F]{4})\.\*", rules)
        self.assertEqual(len(ids), 16)
        for vid, pid in ids:
            self.assertTrue(self.h.KNOWN_ID.search(f"HID_ID=0005:0000{vid}:0000{pid}"), (vid, pid))

    def test_reconnecting_within_the_grace_period_stays_hidden(self):
        hider = self.start()
        with mock.patch.object(self.h, "reregister_controllers") as rereg:
            hider.acquire()
            hider.release()
            hider.acquire()
            time.sleep(0.4)
            self.assertEqual(rereg.call_count, 1)
            hider.release()
            self.thread.join(5)
            self.assertEqual(rereg.call_count, 2)

    def test_who_may_connect(self):
        client = mock.Mock()
        client.getsockopt.return_value = struct.pack("3i", 1, 4242, 4242)
        self.assertFalse(self.h.is_allowed(client))
        self.h.SEAT.write_text("ACTIVE_UID=42424\n")
        self.assertFalse(self.h.is_allowed(client))
        self.h.SEAT.write_text("ACTIVE_UID=4242\n")
        self.assertTrue(self.h.is_allowed(client))
        self.h.SEAT.unlink()
        self.assertFalse(self.h.is_allowed(client))
        with mock.patch.object(self.h.pwd, "getpwuid", return_value=mock.Mock(pw_name="me")), \
                mock.patch.object(self.h.grp, "getgrnam", return_value=mock.Mock(gr_mem=["me"])):
            self.assertTrue(self.h.is_allowed(client))

    def test_missing_helper(self):
        hider = ControllerHider(str(self.root / "missing"))
        with self.assertRaises(OSError):
            hider.acquire()
        self.assertFalse(hider.active)


if __name__ == "__main__":
    unittest.main()
