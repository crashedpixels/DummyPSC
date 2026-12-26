"""The app's ownership of dummycontrollerd, with real processes in simulation mode."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.request

from dummycontroller import service

ROOT = Path(__file__).parent.parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := cond():
            return result
        time.sleep(0.05)
    return None


class TestOwnedDaemon(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.port = free_port()
        self.config = Path(tmp.name) / "config.toml"
        self.config.write_text(f"[server]\nport = {self.port}\n")
        for p in (mock.patch.object(service, "CONFIG_PATH", self.config), mock.patch.object(service, "disable_old_service")):
            p.start()
            self.addCleanup(p.stop)

    def listener(self):
        return service.listener_pid(self.port)

    def test_replaces_a_leftover_daemon_and_stops_with_the_app(self):
        old = subprocess.Popen([sys.executable, "-m", "dummycontroller.daemon", "--simulate", "--port", str(self.port)],
                               cwd=ROOT, stdout=subprocess.DEVNULL)
        self.addCleanup(old.wait)
        self.addCleanup(old.kill)
        self.assertEqual(wait(self.listener), old.pid)
        owned = service.OwnedDaemon(self.port, simulate=True)
        owned.start()
        self.addCleanup(owned.stop)
        pid = wait(lambda: self.listener() not in (None, old.pid) and self.listener())
        self.assertTrue(pid)
        self.assertIsNotNone(old.poll())
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/status", timeout=5) as resp:
            self.assertTrue(json.load(resp)["simulate"])
        owned.stop()
        self.assertIsNone(self.listener())

    def test_leaves_other_programs_alone(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", self.port))
            other.listen()
            self.assertEqual(self.listener(), os.getpid())
            owned = service.OwnedDaemon(self.port, simulate=True)
            owned.start()
            self.assertTrue(wait(lambda: owned.error))
            self.assertIn("another program", owned.error)
            owned.stop()


class TestIsOurDaemon(unittest.TestCase):
    def test_command_lines(self):
        for args, expected in (
            (["/tmp/.mount_x/usr/lib/dummycontroller/dummycontroller", "daemon", "--config", "x"], True),
            (["/home/me/.local/bin/DummyController.AppImage", "daemon"], True),
            (["/usr/bin/python3", "-m", "dummycontroller.daemon"], True),
            (["/usr/bin/python", "/usr/bin/dummycontrollerd"], True),
            (["/home/me/.local/bin/psctrl.AppImage", "daemon"], True),  # its name up to 0.7
            (["/usr/bin/python3", "-m", "psctrl.daemon"], True),
            (["/x/dummycontroller", "gui"], False),
            (["nginx", "daemon", "dummycontroller"], False),
        ):
            with mock.patch.object(service.Path, "read_bytes", return_value="\0".join(args).encode()):
                self.assertEqual(service.is_our_daemon(1), expected, args)


if __name__ == "__main__":
    unittest.main()
