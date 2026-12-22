"""Unit tests for psctrl protocol parsing, CRC32 checksums, and power policy."""

import unittest

from psctrl.power import PowerConfig, PowerPolicy
from psctrl.protocol import (
    ControllerModel,
    SONY_VID,
    UnifiedState,
    attach_bt_crc32,
    identify_sony_model,
    mask_input_imu,
    parse_input_report,
    transform_output_report,
    verify_bt_crc32,
)


class TestProtocol(unittest.TestCase):
    def test_identify_models(self):
        self.assertEqual(identify_sony_model(SONY_VID, 0x0CE6)[0], ControllerModel.DUALSENSE)
        self.assertEqual(identify_sony_model(SONY_VID, 0x0DF2)[0], ControllerModel.DUALSENSE_EDGE)
        self.assertEqual(identify_sony_model(SONY_VID, 0x09CC)[0], ControllerModel.DS4_V2)
        self.assertEqual(identify_sony_model(SONY_VID, 0x0268)[0], ControllerModel.DS3)
        self.assertIsNone(identify_sony_model(0x045E, 0x028E))

    def test_bt_crc32_roundtrip(self):
        payload = bytes([0x31, 0x02]) + bytes(72)
        packet = attach_bt_crc32(0xA2, payload)
        self.assertEqual(len(packet), 78)
        self.assertTrue(verify_bt_crc32(0xA2, packet))
        self.assertFalse(verify_bt_crc32(0xA1, packet))

    def test_parse_ds4_bt_report(self):
        buf = bytearray(78)
        buf[0] = 0x11
        buf[3] = 255  # LX full right
        buf[4] = 128  # LY center
        buf[7] = 0x20 # Cross pressed
        buf[10] = 255 # L2 full
        buf[32] = 0x15 # Charging (0x10) + level 5 -> 60%
        state = parse_input_report(ControllerModel.DS4_V2, bytes(buf))
        self.assertIsNotNone(state)
        self.assertTrue(state.cross)
        self.assertGreater(state.lx, 0.99)
        self.assertEqual(state.l2, 1.0)
        self.assertTrue(state.charging)
        self.assertEqual(state.battery_pct, 60)

    def test_transform_dualsense_output_report(self):
        buf = bytearray(74)
        buf[0] = 0x31
        buf[3] = 0x04  # valid_flag1 lightbar bit
        buf[5] = 200   # right rumble
        buf[6] = 180   # left rumble
        buf[47], buf[48], buf[49] = 200, 100, 40
        pkt = attach_bt_crc32(0xA2, bytes(buf))
        out = transform_output_report(
            ControllerModel.DUALSENSE,
            pkt,
            lightbar_scale=0.25,
            suppress_rumble=True,
            release_adaptive_triggers=True,
        )
        self.assertTrue(verify_bt_crc32(0xA2, out))
        self.assertEqual(out[5], 0)
        self.assertEqual(out[6], 0)
        self.assertEqual((out[47], out[48], out[49]), (50, 25, 10))
        self.assertEqual(out[13], 0x05)
        self.assertEqual(out[24], 0x05)

    def test_mask_imu_zeroes_sensors(self):
        buf = bytearray(74)
        buf[0] = 0x31
        buf[17:29] = b"\x7F" * 12
        pkt = attach_bt_crc32(0xA1, bytes(buf))
        masked = mask_input_imu(ControllerModel.DUALSENSE, pkt)
        self.assertEqual(masked[17:29], b"\x00" * 12)
        self.assertTrue(verify_bt_crc32(0xA1, masked))


class TestPowerPolicy(unittest.TestCase):
    def test_idle_deadzone_and_timeout(self):
        cfg = PowerConfig(idle_disconnect_enabled=True, idle_timeout_seconds=60, stick_deadzone=0.08)
        policy = PowerPolicy(cfg)
        start = policy.stats.last_activity_ts
        drift = UnifiedState(lx=0.05, ly=-0.04)
        self.assertFalse(policy.record_input(drift, now=start + 30))
        self.assertTrue(policy.record_input(drift, now=start + 61))
        active = UnifiedState(cross=True)
        self.assertFalse(policy.record_input(active, now=start + 62))

    def test_dedup_and_rate_limit(self):
        cfg = PowerConfig(deduplicate_output_reports=True, output_rate_limit_hz=10)
        policy = PowerPolicy(cfg)
        t0 = policy.stats.start_ts
        self.assertTrue(policy.should_send_output(b"pkt1", now=t0 + 1.0))
        self.assertFalse(policy.should_send_output(b"pkt1", now=t0 + 2.0)) # deduped
        self.assertFalse(policy.should_send_output(b"pkt2", now=t0 + 1.02)) # throttled
        self.assertTrue(policy.should_send_output(b"pkt2", now=t0 + 1.2))
        self.assertEqual(policy.stats.output_packets_sent, 2)
        self.assertEqual(policy.stats.output_packets_deduped, 1)
        self.assertEqual(policy.stats.output_packets_throttled, 1)


if __name__ == "__main__":
    unittest.main()
