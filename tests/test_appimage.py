import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from dummycontroller import appimage


class TestSetupNeeded(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.share = self.root / "share"
        self.share.mkdir()
        self.installed = {name: self.root / f"etc-{name}" for name in appimage.SYSTEM_FILES}
        for name, path in self.installed.items():
            (self.share / name).write_text(name)
            path.write_text(name)
        self.socket = self.root / "socket"
        self.socket.touch()
        for p in (mock.patch.object(appimage, "SYSTEM_FILES", self.installed),
                  mock.patch.object(appimage, "SOCKET_PATH", str(self.socket)),
                  mock.patch.dict(os.environ, {"APPIMAGE": str(self.root / "new.AppImage"), "HOME": str(self.root)})):
            p.start()
            self.addCleanup(p.stop)

    def test_system_files(self):
        self.assertTrue(appimage.system_ready(self.share))
        for path in self.installed.values():
            content = path.read_text()
            path.write_text("older")
            self.assertFalse(appimage.system_ready(self.share), path)
            path.unlink()
            self.assertFalse(appimage.system_ready(self.share), path)
            path.write_text(content)
        self.socket.unlink()
        self.assertFalse(appimage.system_ready(self.share))

    def test_app_menu_copy(self):
        (self.root / "new.AppImage").write_text("v2")
        self.assertFalse(appimage.app_ready())
        appimage.installed_app().parent.mkdir(parents=True)
        appimage.installed_app().write_text("v1")
        self.assertFalse(appimage.app_ready())
        appimage.installed_app().write_text("v2")
        self.assertTrue(appimage.app_ready())

    def test_not_an_appimage(self):
        self.assertIsNone(appimage.share_dir())


if __name__ == "__main__":
    unittest.main()
