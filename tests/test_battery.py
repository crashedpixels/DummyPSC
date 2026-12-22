"""Unit tests for BatteryTracker persistence, downsampling, and drain-rate estimates."""

import unittest

from psctrl.battery import BatteryTracker


class TestBatteryTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.tracker = BatteryTracker(db_path=":memory:", min_interval_seconds=300.0)

    def tearDown(self) -> None:
        self.tracker.close()

    def test_downsample_and_record_on_change(self) -> None:
        t0 = 1_000_000.0
        self.assertTrue(self.tracker.record(
            mac="AA:BB:CC:DD:EE:FF", model="dualsense", battery_pct=80, charging=False,
            output_mode="sony", lightbar_pct=25, now=t0,
        ))
        # Same pct, within 300s -> skipped
        self.assertFalse(self.tracker.record(
            mac="AA:BB:CC:DD:EE:FF", model="dualsense", battery_pct=80, charging=False,
            output_mode="sony", lightbar_pct=25, now=t0 + 60,
        ))
        # Pct changed -> recorded
        self.assertTrue(self.tracker.record(
            mac="AA:BB:CC:DD:EE:FF", model="dualsense", battery_pct=70, charging=False,
            output_mode="sony", lightbar_pct=25, now=t0 + 3600,
        ))
        hist = self.tracker.get_history("AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(hist), 2)
        summary = self.tracker.get_summary("AA:BB:CC:DD:EE:FF")
        self.assertEqual(summary.drain_pct_per_hour, 10.0)
        self.assertEqual(summary.estimated_minutes_left, 420)  # 70% / 10%/hr = 7h
        self.assertEqual(summary.session_drop_pct, 10)

    def test_charging_resets_drain_estimate(self) -> None:
        t0 = 2_000_000.0
        self.tracker.record(mac="M1", model="ds4_v2", battery_pct=50, charging=False, output_mode="sony", lightbar_pct=20, now=t0)
        self.tracker.record(mac="M1", model="ds4_v2", battery_pct=55, charging=True, output_mode="sony", lightbar_pct=20, now=t0 + 600)
        summary = self.tracker.get_summary("M1")
        self.assertTrue(summary.charging)
        self.assertIsNone(summary.drain_pct_per_hour)
        self.assertIsNone(summary.estimated_minutes_left)

    def test_clear_history(self) -> None:
        self.tracker.record(mac="M1", model="dualsense", battery_pct=65, charging=False, output_mode="xbox", lightbar_pct=0, now=1000.0)
        self.assertEqual(self.tracker.get_summary("M1").samples, 1)
        self.tracker.clear("M1")
        self.assertEqual(self.tracker.get_summary("M1").samples, 0)


if __name__ == "__main__":
    unittest.main()
