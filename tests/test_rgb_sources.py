import base64
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

from dummycontroller import rgb_sources as rgb

# What OpenRGB 0.9's own code makes of a keyboard with two modes, a matrix, a segment and four lights
KEYBOARD = base64.b64decode("UQEAAAUAAAAOAFRlc3QgS2V5Ym9hcmQAAgBWAAIAZAACADEAAgBzAAIAbAACAAAAAAAHAERpcmVjdAAAAAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAcAU3RhdGljAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAEAAAACAAAAAAAAAAAAAAAAAAAAAgAAAAEACQgHAAIABQBLZXlzAAIAAAADAAAAAwAAAAMAAAAYAAIAAAACAAAAAAAAAAEAAAACAAAA/////wEABABTZWcAAQAAAAAAAAADAAAABABCYXIAAAAAAAEAAAABAAAAAQAAAAAAAAAEAAYAS2V5IDAAAAAAAAYAS2V5IDEAAQAAAAYAS2V5IDIAAgAAAAYAS2V5IDMAAwAAAAQAAQIDAAQFBgD/iAAACgsMAA==")


def wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class FakeOpenRGB:
    def __init__(self):
        self.devices = [KEYBOARD, KEYBOARD.replace(b"Test Keyboard", b"Test Mousepad").replace(bytes([255, 136, 0, 0]), bytes([1, 200, 3, 0]))]
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.clients = []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            self.clients.append(client)
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        stream = client.makefile("rb")
        while head := stream.read(16):
            _, device, what, size = struct.unpack("<4sIII", head)
            stream.read(size)
            answer = {40: struct.pack("<I", 5), 0: struct.pack("<I", len(self.devices))}.get(what)
            if what == 1:
                answer = self.devices[device]
            if answer is not None:
                # News can come in between a question and its answer
                client.sendall(struct.pack("<4sIII", b"ORGB", 0, 99, 0) + struct.pack("<4sIII", b"ORGB", device, what, len(answer)) + answer)

    def close(self):
        self.listener.shutdown(socket.SHUT_RDWR)  # or the accept() going on would still take one
        self.listener.close()
        for client in self.clients:
            client.shutdown(socket.SHUT_RDWR)
            client.close()


class TestOpenRGB(unittest.TestCase):
    def setUp(self):
        self.server = FakeOpenRGB()
        self.follower = rgb.RgbFollower()
        self.addCleanup(self.follower.follow, "own")
        for p in (mock.patch.object(rgb, "OPENRGB_ADDRESS", self.server.listener.getsockname()), mock.patch.object(rgb, "RETRY_SECONDS", 0.1),
                  mock.patch.object(rgb, "STALE_SECONDS", 0.5)):
            p.start()
            self.addCleanup(p.stop)

    def test_reads_a_device(self):
        self.assertEqual(rgb.read_device(KEYBOARD, 4), ("Test Keyboard", (255, 136, 0)))
        with self.assertRaises(ValueError):
            rgb.read_device(KEYBOARD[:200], 4)

    def test_follows_and_comes_back(self):
        self.follower.follow("openrgb")
        self.assertTrue(wait(lambda: self.follower.color() == (255, 136, 0)))
        self.assertEqual(self.follower.status(), {"connected": True, "message": "Following Test Keyboard.",
                                                  "devices": ["Test Keyboard", "Test Mousepad"]})
        self.follower.follow("openrgb", "Test Mousepad")
        self.assertTrue(wait(lambda: self.follower.color() == (1, 200, 3)))
        self.server.close()
        self.assertTrue(wait(lambda: self.follower.color() is None))
        self.assertTrue(wait(lambda: "Start Server" in self.follower.message))
        self.follower.follow("own")
        self.assertEqual(self.follower.status(), {"connected": False, "message": "", "devices": []})

    def test_a_device_that_is_gone(self):
        self.addCleanup(self.server.close)
        self.follower.follow("openrgb", "Old Mouse")
        self.assertTrue(wait(lambda: "doesn't list Old Mouse" in self.follower.message))
        self.assertIsNone(self.follower.color())


class TestSignalRGB(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        for p in (mock.patch.object(rgb.Path, "home", return_value=self.home), mock.patch.object(rgb, "SIGNALRGB_PORT", self.port)):
            p.start()
            self.addCleanup(p.stop)

    def test_plugin_folder(self):
        self.assertEqual(rgb.signalrgb_folder(), self.home / "Documents/WhirlwindFX/Plugins")
        (self.home / ".config").mkdir()
        (self.home / ".config/user-dirs.dirs").write_text('XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n')
        self.assertEqual(rgb.signalrgb_folder(), self.home / "Dokumente/WhirlwindFX/Plugins")

    def test_installs_the_plugin_and_takes_its_colors(self):
        follower = rgb.RgbFollower()
        self.addCleanup(follower.follow, "own")
        follower.follow("signalrgb")
        self.assertTrue(wait(lambda: "restart SignalRGB" in follower.message))
        self.assertIn(f"PORT = {self.port};", (rgb.signalrgb_folder() / "DummyController.js").read_text())
        self.assertFalse(rgb.install_signalrgb_plugin())
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.sendto(b"nonsense", ("127.0.0.1", self.port))
            s.sendto(b"DC\x01\x02\x03", ("127.0.0.1", self.port))
        self.assertTrue(wait(lambda: follower.connected))
        self.assertEqual(follower.color(), (1, 2, 3))


if __name__ == "__main__":
    unittest.main()
