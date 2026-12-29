"""Saving the settings to a file of your own, and loading them again."""

import json
import unittest

from dummycontroller.config_file import export_settings, import_settings
from dummycontroller.power import PowerConfig


class SettingsFileTest(unittest.TestCase):
    def test_there_and_back(self):
        config = PowerConfig(lightbar_color="#ff8800", idle_timeout_seconds=900, suppress_rumble=True)
        data = json.loads(json.dumps(export_settings({**config.to_dict(), "unknown": 1})))
        self.assertNotIn("unknown", data["settings"])
        self.assertEqual(import_settings(data), config.to_dict())

    def test_from_another_version(self):
        self.assertEqual(import_settings({"app": "DummyController", "settings": {"someday": [1], "suppress_imu": True}}), {"suppress_imu": True})

    def test_a_bad_file(self):
        app = {"app": "DummyController"}
        for bad in (None, [], {}, app, {"app": "Other", "settings": {}}, {**app, "settings": [1]}, {**app, "settings": {"lightbar_color": "red"}},
                    {**app, "settings": {"idle_timeout_seconds": "soon"}}, {**app, "settings": {"suppress_imu": None}}):
            with self.assertRaises(ValueError):
                import_settings(bad)


if __name__ == "__main__":
    unittest.main()
