from pathlib import Path
import sqlite3
import tempfile
import unittest

from dummycontroller import from_psctrl as old


class TestFromPsctrl(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_settings(self):
        new = self.home / ".config/dummycontroller/config.toml"
        old.bring_settings(new, self.home)
        self.assertFalse(new.exists())
        before = self.home / ".config/psctrl/config.toml"
        before.parent.mkdir(parents=True)
        before.write_text("[power]\nlightbar_off_when_idle = false\n")
        old.bring_settings(new, self.home)
        self.assertEqual(new.read_text(), before.read_text())
        new.write_text("mine")
        old.bring_settings(new, self.home)
        self.assertEqual(new.read_text(), "mine")

    def test_history(self):
        before, new = self.home / ".local/share/psctrl/battery.db", self.home / ".local/share/dummycontroller/battery.db"
        before.parent.mkdir(parents=True)
        db = sqlite3.connect(before)
        self.addCleanup(db.close)
        db.executescript("create table t(a); insert into t values (7);")
        old.bring_history(new, self.home)
        copy = sqlite3.connect(new)
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("select a from t").fetchall(), [(7,)])
        self.assertTrue(before.exists())

    def test_history_that_cannot_be_read(self):
        before, new = self.home / ".local/share/psctrl/battery.db", self.home / ".local/share/dummycontroller/battery.db"
        before.parent.mkdir(parents=True)
        before.write_bytes(b"not a database" * 99)
        old.bring_history(new, self.home)
        self.assertEqual(list(new.parent.iterdir()), [])

    def test_login(self):
        autostart = self.home / "dummycontroller-gui.desktop"
        self.assertFalse(old.take_over_login(autostart))
        (self.home / "psctrl-gui.desktop").touch()
        self.assertTrue(old.take_over_login(autostart))
        self.assertFalse(old.take_over_login(autostart))


if __name__ == "__main__":
    unittest.main()
