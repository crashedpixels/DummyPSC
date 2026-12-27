from pathlib import Path
import unittest

from dummycontroller import settings_menu as menu
from dummycontroller.power import PowerConfig
from dummycontroller.protocol import ControllerModel as M

ALL = [s for section in menu.SECTIONS for s in section.settings]


def shown(model, bluetooth=True, battery=True, **config):
    cfg = PowerConfig()
    cfg.update(config)
    can = menu.capabilities(model, bluetooth, battery) if model else None
    return {s.key for s in ALL if menu.is_shown(s, can, cfg.to_dict())}


class TestSettingsMenu(unittest.TestCase):
    def test_every_setting_exists_and_takes_what_the_menu_offers(self):
        known = {c for model in M for c in menu.capabilities(model, True, True)}
        for s in ALL:
            self.assertTrue(hasattr(PowerConfig(), s.key), s.key)
            self.assertIn(s.needs, known | {""})
            for value in [key for key, _ in s.choices] + ([s.low, s.high] if s.kind == "slider" else []):
                cfg = PowerConfig()
                cfg.update({s.key: value})
                self.assertEqual(getattr(cfg, s.key), value, s.key)
            for key, values in s.when:
                self.assertIn(getattr(PowerConfig(), key).__class__, {type(v) for v in values}, s.key)

    def test_each_controller_gets_its_own(self):
        light = {"lightbar_source", "lightbar_effect", "lightbar_brightness_pct", "lightbar_idle"}
        self.assertEqual(shown(None), {"hide_physical_controller"})
        dualsense, edge, ds4 = shown(M.DUALSENSE), shown(M.DUALSENSE_EDGE), shown(M.DS4_V2)
        self.assertLessEqual(light, dualsense & ds4)
        self.assertEqual(edge - dualsense, {"spoof_edge_as_dualsense"})
        self.assertEqual(dualsense - ds4, {"release_adaptive_triggers", "read_battery_voltage"})
        xbox, switch = shown(M.XBOX), shown(M.SWITCH_PRO)
        self.assertFalse((light | {"output_mode", "suppress_imu"}) & (xbox | switch))
        self.assertEqual(switch - xbox, {"switch_buttons_by_label"})
        self.assertIn("idle_disconnect_enabled", xbox)
        self.assertNotIn("idle_disconnect_enabled", shown(M.XBOX, bluetooth=False))
        self.assertFalse({"idle_disconnect_enabled", "suppress_rumble", "lightbar_idle"} & shown(M.DS3))

    def test_only_what_matters_right_now(self):
        self.assertNotIn("lightbar_effect", shown(M.DUALSENSE, lightbar_source="openrgb"))
        self.assertIn("openrgb_device", shown(M.DUALSENSE, lightbar_source="openrgb"))
        self.assertNotIn("lightbar_color", shown(M.DUALSENSE, lightbar_effect="rainbow"))
        self.assertNotIn("lightbar_idle_seconds", shown(M.DUALSENSE, lightbar_idle="keep"))
        self.assertNotIn("lightbar_idle_off_seconds", shown(M.DUALSENSE))
        self.assertIn("lightbar_idle_off_seconds", shown(M.DUALSENSE, lightbar_idle="dim"))

    def test_every_picture_is_there(self):
        web = Path(menu.__file__).parent / "web"
        for model in M:
            picture = menu.PICTURES.get(model, menu.PLAIN_PICTURE)
            self.assertTrue((web / f"{picture}.png").exists(), model)
            if "lightbar" in menu.capabilities(model, True, True):
                self.assertTrue((web / f"{picture}_light.png").exists(), model)

    def test_values_in_words(self):
        by_key = {s.key: s for s in ALL}
        for key, value, text in (("lightbar_idle_seconds", 90, "1 min 30 s"), ("lightbar_idle_seconds", 60, "1 min"),
                                 ("lightbar_idle_off_seconds", 0, "Never"), ("stick_deadzone", 0.08, "8%"),
                                 ("battery_capacity_mah", 1560, "1560 mAh"), ("battery_capacity_mah", 0, "Original")):
            self.assertEqual(menu.show_value(by_key[key], value), text)


if __name__ == "__main__":
    unittest.main()
