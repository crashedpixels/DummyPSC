import unittest

from dummycontroller.lightbar import EFFECTS, effect_color, push
from dummycontroller.power import PowerConfig, PowerPolicy
from dummycontroller.protocol import UnifiedState

COLOR, SECOND = (255, 136, 0), (0, 0, 255)


def play(effect, seconds=60, **more):
    return [effect_color(effect, i / 20, COLOR, SECOND, **more) for i in range(seconds * 20)]


class LightbarEffects(unittest.TestCase):
    def test_every_effect_gives_valid_colors(self):
        for effect in EFFECTS:
            for color in play(effect, battery_pct=50):
                self.assertTrue(len(color) == 3 and all(isinstance(v, int) and 0 <= v <= 255 for v in color), (effect, color))

    def test_nothing_flashes_more_than_three_times_a_second(self):
        for effect in EFFECTS:
            if effect in ("none", "react", "battery"):
                continue
            # at double speed, a second passes in two seconds of the effect
            red = [c[0] for c in play(effect, 20)]
            ups = [i for i in range(1, len(red)) if red[i] >= 128 > red[i - 1]]
            worst = max((sum(1 for u in ups if start <= u < start + 40) for start in range(len(red))), default=0)
            self.assertLessEqual(worst, 3, effect)

    def test_effects_that_use_the_color(self):
        self.assertIn(COLOR, play("breathing"))
        self.assertIn(COLOR, play("fade"))
        self.assertIn(SECOND, play("fade"))
        self.assertEqual(effect_color("react", 0, COLOR, SECOND, pushed=1.0), COLOR)
        self.assertLess(effect_color("react", 0, COLOR, SECOND)[0], 40)

    def test_battery_goes_from_red_to_green(self):
        self.assertEqual([effect_color("battery", 0, COLOR, SECOND, battery_pct=p) for p in (0, 50, 100)],
                         [(255, 0, 0), (255, 255, 0), (0, 255, 0)])

    def test_push(self):
        self.assertEqual(push(None), 0)
        self.assertEqual(push(UnifiedState(l2=0.3, l2_btn=True)), 0.3)
        self.assertEqual(push(UnifiedState(cross=True)), 1)
        self.assertEqual(push(UnifiedState(lx=1.0)), 0)

    def test_settings(self):
        cfg = PowerConfig()
        cfg.update({"lightbar_effect": "Rainbow", "lightbar_effect_speed_pct": 900, "lightbar_second_color": "00FF00"})
        self.assertEqual((cfg.lightbar_effect, cfg.lightbar_effect_speed_pct, cfg.lightbar_second_color), ("rainbow", 200, "#00ff00"))
        cfg.update({"lightbar_effect": False})  # the CLI: set lightbar_effect off
        self.assertEqual(cfg.lightbar_effect, "none")
        with self.assertRaises(ValueError):
            cfg.update({"lightbar_effect": "disco"})

    def test_idle(self):
        policy = PowerPolicy(PowerConfig(lightbar_brightness_pct=40))

        def at(seconds):
            return round(policy.effective_lightbar_scale(now=policy.stats.last_activity_ts + seconds + 0.01), 2)
        self.assertEqual((at(59), at(60)), (0.4, 0))
        policy.config.update({"lightbar_idle": "dim", "lightbar_idle_seconds": 120, "lightbar_idle_dim_pct": 10})
        self.assertEqual((at(119), at(120), at(9999)), (0.4, 0.1, 0.1))
        policy.config.update({"lightbar_idle_off_seconds": 300})
        self.assertEqual((at(419), at(420)), (0.1, 0))
        policy.config.update({"lightbar_brightness_pct": 5})
        self.assertEqual(at(130), 0.05)  # never brighter than usual
        policy.config.update({"lightbar_off_when_idle": False})  # the setting up to 0.7
        self.assertEqual((policy.config.lightbar_idle, at(9999)), ("keep", 0.05))
        policy.config.update({"lightbar_off_when_idle": True})
        self.assertEqual(policy.config.lightbar_idle, "off")


if __name__ == "__main__":
    unittest.main()
