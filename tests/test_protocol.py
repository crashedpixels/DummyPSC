"""Unit tests for dummycontroller protocol parsing, CRC32 checksums, and power policy."""

import unittest

from dummycontroller import protocol
from dummycontroller.power import PowerConfig, PowerPolicy
from dummycontroller.protocol import (
    ControllerModel,
    SONY_VID,
    UnifiedState,
    attach_bt_crc32,
    build_battery_voltage_request,
    identify_sony_model,
    mask_input_imu,
    parse_battery_voltage_reply,
    parse_input_report,
    rewrite_mac_report,
    transform_output_report,
    verify_bt_crc32,
    virtual_uniq,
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
        buf[2] = 0x10  # hid-playstation tag byte
        buf[4] = 0x04  # valid_flag1 lightbar bit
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
        self.assertEqual(out[2], 0x10)  # tag untouched
        self.assertEqual(out[3], 0x0C)  # trigger-enable bits

    def test_rumble_adds_to_the_games(self):
        for model, usb, bt in ((ControllerModel.DS4_V2, 4, 6), (ControllerModel.DUALSENSE, 3, 5)):
            for bluetooth, motors in ((False, usb), (True, bt)):
                game = protocol.build_rumble_report(model, bluetooth, 90)
                self.assertEqual(game[motors:motors + 2], bytes((90, 90)))
                out = transform_output_report(model, game, rumble=200)
                self.assertEqual(out[motors:motors + 2], bytes((200, 200)))
                self.assertEqual(transform_output_report(model, game, rumble=40), game)
                self.assertTrue(not bluetooth or verify_bt_crc32(0xA2, out))
                color = protocol.build_lightbar_report(model, bluetooth, (1, 2, 3))
                self.assertEqual(transform_output_report(model, color, rumble=200)[motors:motors + 2], bytes((200, 200)))

    def test_transform_dualsense_output_without_tag_byte(self):
        buf = bytearray(74)
        buf[0], buf[1] = 0x31, 0x02
        buf[3] = 0x04
        buf[4], buf[5] = 200, 180
        buf[46], buf[47], buf[48] = 200, 100, 40
        out = transform_output_report(
            ControllerModel.DUALSENSE, attach_bt_crc32(0xA2, bytes(buf)),
            lightbar_scale=0.25, suppress_rumble=True, release_adaptive_triggers=True,
        )
        self.assertEqual((out[4], out[5]), (0, 0))
        self.assertEqual((out[46], out[47], out[48]), (50, 25, 10))
        self.assertEqual((out[2], out[12], out[23]), (0x0C, 0x05, 0x05))

    def test_parse_dualsense_usb_report(self):
        buf = bytearray(64)
        buf[0] = 0x01
        buf[1:5] = b"\x80" * 4
        buf[5] = 255   # L2
        buf[7] = 1     # sequence counter, not buttons
        buf[8] = 0x28  # Cross + d-pad released
        buf[53] = 0x17 # charging, level 7
        state = parse_input_report(ControllerModel.DUALSENSE, bytes(buf))
        self.assertTrue(state.cross)
        self.assertFalse(state.ps)
        self.assertEqual(state.l2, 1.0)
        self.assertEqual((state.battery_pct, state.charging), (75, True))

    def test_mask_imu_zeroes_sensors(self):
        buf = bytearray(74)
        buf[0] = 0x31
        buf[17:29] = b"\x7F" * 12
        pkt = attach_bt_crc32(0xA1, bytes(buf))
        masked = mask_input_imu(ControllerModel.DUALSENSE, pkt)
        self.assertEqual(masked[17:29], b"\x00" * 12)
        self.assertTrue(verify_bt_crc32(0xA1, masked))


class TestBatteryVoltage(unittest.TestCase):
    def test_request(self):
        usb = build_battery_voltage_request(bluetooth=False)
        self.assertEqual(usb, b"\x80\x04\x03" + bytes(61))
        bt = build_battery_voltage_request(bluetooth=True)
        self.assertEqual((len(bt), bt[:3]), (64, b"\x80\x04\x03"))
        self.assertTrue(verify_bt_crc32(0x53, bt))

    def test_reply(self):
        def reply(status, mv):
            return bytes([0x81, 4, 3, status]) + mv.to_bytes(2, "little") + bytes(58)
        self.assertEqual(parse_battery_voltage_reply(reply(2, 3842)), 3842)
        self.assertIsNone(parse_battery_voltage_reply(reply(1, 3842)))  # still running
        self.assertIsNone(parse_battery_voltage_reply(reply(2, 0)))
        self.assertIsNone(parse_battery_voltage_reply(b"\x81" + bytes(63)))
        self.assertIsNone(parse_battery_voltage_reply(b""))


class TestLightbar(unittest.TestCase):
    CASES = (
        (ControllerModel.DUALSENSE, True, 78, 47),
        (ControllerModel.DUALSENSE_EDGE, False, 63, 45),
        (ControllerModel.DS4_V2, True, 78, 8),
        (ControllerModel.DS4_V1, False, 32, 6),
    )

    def test_built_report_and_override(self):
        for model, bt, size, offset in self.CASES:
            with self.subTest(model=model, bt=bt):
                report = protocol.build_lightbar_report(model, bt, (200, 100, 50), seq=17)
                self.assertEqual(len(report), size)
                self.assertEqual(tuple(report[offset : offset + 3]), (200, 100, 50))
                self.assertEqual(protocol.output_report_color(model, report), (200, 100, 50))
                out = transform_output_report(model, report, lightbar_scale=0.5, lightbar_color=(0, 255, 10))
                self.assertEqual(protocol.output_report_color(model, out), (0, 127, 5))
                if bt:
                    self.assertEqual(out, protocol.attach_bt_crc32(0xA2, out[:-4]))

    def test_reports_that_leave_the_lightbar_alone_still_do(self):
        report = bytearray(63)
        report[0] = 0x02
        out = transform_output_report(ControllerModel.DUALSENSE, bytes(report), lightbar_color=(1, 2, 3))
        self.assertIsNone(protocol.output_report_color(ControllerModel.DUALSENSE, out))

    def test_dualshock3_has_no_lightbar(self):
        self.assertIsNone(protocol.build_lightbar_report(ControllerModel.DS3, True, (1, 2, 3)))
        self.assertEqual(transform_output_report(ControllerModel.DS3, b"\x01\x02", lightbar_color=(1, 2, 3)), b"\x01\x02")

    def test_color_setting(self):
        cfg = PowerConfig()
        cfg.update({"lightbar_color": "FF8800"})
        self.assertEqual(cfg.lightbar_color, "#ff8800")
        self.assertEqual(protocol.parse_color(cfg.lightbar_color), (255, 136, 0))
        for bad in ("red", "#fff", "#12345g"):
            with self.assertRaises(ValueError):
                cfg.update({"lightbar_color": bad})
        cfg.update({"lightbar_color": ""})
        self.assertIsNone(protocol.parse_color(cfg.lightbar_color))


class TestVirtualMac(unittest.TestCase):
    MAC = bytes.fromhex("a4ae124c9b02")
    VIRTUAL = bytes.fromhex("a6ae124c9b02")

    def test_uniq(self):
        self.assertEqual(virtual_uniq("A4:AE:12:4C:9B:02"), "a6:ae:12:4c:9b:02")
        self.assertEqual(virtual_uniq("", self.MAC), "a4:ae:12:4c:9b:02")
        for other in ("", "serial123", "aa:bb", "1:2:3:4:5:fff"):
            self.assertEqual(virtual_uniq(other), other)

    def test_dualsense_bt_report_keeps_valid_crc(self):
        report = attach_bt_crc32(0xA3, b"\x09" + self.MAC[::-1] + bytes(9))
        out = rewrite_mac_report(ControllerModel.DUALSENSE, report)
        self.assertEqual((len(out), out[1:7]), (20, self.VIRTUAL[::-1]))
        self.assertTrue(verify_bt_crc32(0xA3, out))

    def test_usb_reports(self):
        out = rewrite_mac_report(ControllerModel.DS4_V2, b"\x12" + self.MAC[::-1] + bytes(9))
        self.assertEqual(out, b"\x12" + self.VIRTUAL[::-1] + bytes(9))
        out = rewrite_mac_report(ControllerModel.DS3, b"\xf2\xff\xff\x00" + self.MAC + bytes(7))
        self.assertEqual(out, b"\xf2\xff\xff\x00" + self.VIRTUAL + bytes(7))

    def test_other_reports_untouched(self):
        for report in (b"", b"\x09\x01", b"\x05" + bytes(40)):
            self.assertEqual(rewrite_mac_report(ControllerModel.DUALSENSE, report), report)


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

    def test_throttled_output_is_sent_later(self):
        policy = PowerPolicy(PowerConfig(output_rate_limit_hz=10))
        t0 = policy.stats.start_ts
        self.assertTrue(policy.should_send_output(b"rumble-on", now=t0 + 1.0))
        self.assertFalse(policy.should_send_output(b"rumble-off", now=t0 + 1.02))
        self.assertIsNone(policy.take_pending_output(now=t0 + 1.05))
        self.assertEqual(policy.take_pending_output(now=t0 + 1.2), b"rumble-off")
        self.assertIsNone(policy.take_pending_output(now=t0 + 2.0))

    def test_unparsed_reports_never_trigger_idle_disconnect(self):
        policy = PowerPolicy(PowerConfig(idle_timeout_seconds=60))
        self.assertFalse(policy.record_input(None, now=policy.stats.start_ts + 3600))

    def test_attach_restarts_idle_timer(self):
        policy = PowerPolicy(PowerConfig(idle_timeout_seconds=60))
        policy.stats.last_activity_ts -= 3600
        policy.on_attach()
        self.assertFalse(policy.record_input(UnifiedState()))


if __name__ == "__main__":
    unittest.main()
