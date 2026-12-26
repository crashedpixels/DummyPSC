"""Unit tests for BatteryTracker persistence, downsampling, and drain-rate estimates."""

import os
import sqlite3
import tempfile
import unittest

from dummycontroller.battery import BatteryTracker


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
        for minutes in range(5, 60, 5):
            self._add(t0 + minutes * 60, 80)
        # Pct changed -> recorded
        self.assertTrue(self._add(t0 + 3600, 70))
        hist = self.tracker.get_history("AA:BB:CC:DD:EE:FF")
        self.assertEqual(len(hist), 13)
        summary = self.tracker.get_summary("AA:BB:CC:DD:EE:FF")
        self.assertEqual(summary.drain_pct_per_hour, 10.0)
        self.assertEqual(summary.estimated_minutes_left, 420)  # 70% / 10%/hr = 7h
        self.assertEqual(summary.session_drop_pct, 10)

    def _add(self, ts, pct, charging=False, mac="AA:BB:CC:DD:EE:FF", **kw):
        return self.tracker.record(mac=mac, model="dualsense", battery_pct=pct, charging=charging,
                                   output_mode="sony", lightbar_pct=25, now=ts, **kw)

    def _play(self, start, minutes, pct_at):
        for m in range(0, minutes + 1, 5):
            self._add(start + m * 60, pct_at(m))

    def test_time_switched_off_is_not_counted(self) -> None:
        # 10%/hr of play, split by a night with the controller off
        self._play(0, 60, lambda m: 80 if m < 60 else 70)
        self._play(100_000, 60, lambda m: 70 if m < 60 else 60)
        self.assertEqual(self.tracker.get_summary().drain_pct_per_hour, 10.0)

    def test_rate_measured_between_steps(self) -> None:
        # Watching starts 10 min before a step; steps are then 60 min apart
        self._play(0, 135, lambda m: 80 - 10 * ((m + 50) // 60))
        self.assertEqual(self.tracker.get_summary().drain_pct_per_hour, 10.0)

    def test_unseen_charge_starts_over(self) -> None:
        self._play(0, 60, lambda m: 80 if m < 60 else 70)
        self._play(100_000, 30, lambda m: 100)
        self.assertIsNone(self.tracker.get_summary().drain_pct_per_hour)

    def test_current_and_power_estimate(self) -> None:
        self._play(0, 60, lambda m: 80 if m < 60 else 70)
        s = self.tracker.get_summary()
        self.assertEqual((s.capacity_mah, s.estimated_current_ma, s.estimated_power_w), (1560, 156, 0.57))
        self._add(3900, 70, voltage_mv=4000)
        s = self.tracker.get_summary(capacity_mah=1000)
        self.assertEqual(s.capacity_mah, 1000)
        self.assertAlmostEqual(s.estimated_power_w, s.estimated_current_ma * 4.0 / 1000, places=2)

    def test_old_database_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "battery.db")
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE battery_samples (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
                mac TEXT NOT NULL, model TEXT NOT NULL, battery_pct INTEGER NOT NULL, charging INTEGER NOT NULL,
                output_mode TEXT NOT NULL, lightbar_pct INTEGER NOT NULL, input_hz REAL NOT NULL, output_hz REAL NOT NULL)""")
            conn.execute("INSERT INTO battery_samples VALUES (1, 1.0, 'M1', 'dualsense', 80, 0, 'sony', 25, 0, 0)")
            conn.commit()
            conn.close()
            for _ in range(2):  # opening twice must also work
                tracker = BatteryTracker(db_path=path)
                tracker.record(mac="M1", model="dualsense", battery_pct=70, charging=False, output_mode="sony",
                               lightbar_pct=25, voltage_mv=3800, force=True)
                history = tracker.get_history("M1")
                tracker.close()
            self.assertEqual([r["voltage_mv"] for r in history], [None, 3800, 3800])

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
