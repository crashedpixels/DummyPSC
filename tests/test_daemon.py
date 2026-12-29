"""Relay loop and HTTP API tests using pipes/sockets in place of real devices."""

import http.server
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

from dummycontroller import controllers, daemon as d, hide_watch
from dummycontroller.combos import ComboWatcher
from dummycontroller.power import PowerConfig
from dummycontroller.protocol import ControllerModel, UnifiedState, output_report_color


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class TestRelayLoop(unittest.TestCase):
    def setUp(self):
        self.dev, self.pad = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        ctrl = d.PhysicalController(
            "/dev/fake", "pad", 0x054C, 0x0CE6, ControllerModel.DUALSENSE, "AA:BB:CC:DD:EE:FF", d.BUS_BLUETOOTH, b"")
        real_open = os.open
        self.daemon = d.RelayDaemon(PowerConfig(output_mode="xbox"), simulate=True)  # in-memory battery DB
        self.daemon.simulate = False
        self.xbox = mock.Mock()
        self.virtual, self.game = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)  # the game's side of the virtual controller
        self.addCleanup(self.virtual.close)
        self.addCleanup(self.game.close)
        self.xbox.return_value = self._virtual_pad()
        for p in (
            mock.patch.object(controllers, "discover_sony_controllers", return_value=[ctrl]),
            mock.patch.object(d.os, "open", lambda path, *a: os.dup(self.dev.fileno()) if path == "/dev/fake" else real_open(path, *a)),
            mock.patch.object(d, "XboxUinputDevice", self.xbox),
            mock.patch.object(d, "read_sysfs_battery", return_value=(None, False)),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.thread = threading.Thread(target=self.daemon.run_loop, daemon=True)

    def tearDown(self):
        self.daemon.running = False
        self.thread.join(5)
        self.dev.close()
        self.pad.close()
        self.daemon.battery.close()

    def _virtual_pad(self):
        return mock.Mock(fd=self.virtual.fileno(), rumble_strength=mock.Mock(return_value=0))

    def _idle_report(self):
        buf = bytearray(78)
        buf[0] = 0x31
        buf[2:6] = b"\x80" * 4
        buf[9] = 0x08
        return bytes(buf)

    def test_controller_attached_long_after_start_is_not_disconnected(self):
        self.daemon.policy.stats.last_activity_ts -= 3600
        with mock.patch.object(d, "disconnect_bluetooth_device", return_value=(True, "ok")) as disc:
            self.thread.start()
            self.pad.send(self._idle_report())
            self.assertTrue(_wait(lambda: self.daemon.policy.stats.input_packets >= 1))
            time.sleep(0.05)
            disc.assert_not_called()

    def test_failed_idle_disconnect_is_not_retried_per_packet(self):
        with mock.patch.object(d, "disconnect_bluetooth_device", return_value=(False, "no")) as disc:
            self.thread.start()
            self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
            with self.daemon.lock:
                self.daemon.policy.stats.last_activity_ts -= 3600
            for _ in range(20):
                self.pad.send(self._idle_report())
            self.assertTrue(_wait(lambda: self.daemon.policy.stats.input_packets >= 20))
            self.assertEqual(disc.call_count, 1)
            self.assertEqual(self.daemon.policy.stats.idle_disconnects, 0)

    def test_virtual_device_failure_retries_and_loop_survives(self):
        good, bad = self._virtual_pad(), self._virtual_pad()
        bad.send_state.side_effect = OSError("boom")
        self.xbox.side_effect = [PermissionError("denied"), bad, good]
        with mock.patch.object(d.time, "sleep", lambda _s: None):
            self.thread.start()
            self.pad.send(self._idle_report())
            deadline = time.monotonic() + 5
            while self.xbox.call_count < 3 and time.monotonic() < deadline:
                threading.Event().wait(0.01)
        self.assertEqual(self.xbox.call_count, 3)
        self.assertTrue(self.thread.is_alive())

    def test_game_rumble_reaches_the_controller_in_xbox_mode(self):
        pad = self.xbox.return_value
        pad.read_rumble.side_effect = lambda: self.virtual.recv(64)
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.pad.settimeout(2)

        def strength():
            for _ in range(20):
                report = self.pad.recv(256)
                if output_report_color(ControllerModel.DUALSENSE, report) is None:
                    return report[5]

        for wanted in (200, 0):
            pad.rumble_strength.return_value = wanted
            self.game.send(b"x")
            self.assertEqual(strength(), wanted)

    def test_others_see_the_lightbar_color_at_full_brightness(self):
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        seen = self.daemon.live_input
        self.assertIsNone(seen.lightbar)
        self.daemon.update_config({"lightbar_color": "#ff8800", "lightbar_brightness_pct": 10})
        self.assertTrue(_wait(lambda: seen.lightbar == (255, 136, 0)))
        seen.update(UnifiedState(), "dualsense")
        self.assertEqual(next(seen.changes())["lightbar"], "#ff8800")
        self.daemon.play_effect({"flash": "#0000ff", "seconds": 1})
        self.assertTrue(_wait(lambda: seen.lightbar == (0, 0, 255)))
        self.assertTrue(_wait(lambda: seen.lightbar == (0, 0, 0)))
        self.assertTrue(_wait(lambda: seen.lightbar == (255, 136, 0)))

    def test_an_xbox_controller_is_taken_over(self):
        ctrl = d.PhysicalController("/dev/fake", "Xbox", 0x045E, 0x0B12, ControllerModel.XBOX, "AA:BB", d.BUS_BLUETOOTH, b"")
        self.daemon.config.output_mode = self.daemon._active_mode = "sony"
        sent = self.xbox.return_value.send_state
        with mock.patch.object(controllers, "discover_sony_controllers", return_value=[]), \
                mock.patch.object(d, "discover_controllers", return_value=[ctrl]), \
                mock.patch.object(d.gamepads, "Gamepad") as taken, \
                mock.patch.object(d, "disconnect_bluetooth_device", return_value=(True, "ok")) as disc:
            taken.side_effect = lambda fd, model: mock.Mock(
                state=UnifiedState(), read=lambda: (os.read(fd, 9), UnifiedState(cross=True))[1])
            self.thread.start()
            self.pad.send(b"x")
            self.assertTrue(_wait(lambda: sent.called))
            self.assertTrue(sent.call_args[0][0].cross)
            self.assertEqual(self.daemon.get_status()["active_mode"], "xbox")
            self.daemon.update_config({"output_mode": "xbox"})
            self.assertEqual(self.xbox.call_count, 1)  # it already was one
            pad = self.daemon._pad
            self.daemon.play_effect({"rumble": 100, "seconds": 0.1})
            self.assertTrue(_wait(lambda: [c[0][0] for c in pad.rumble.call_args_list] == [255, 0]))
            with self.daemon.lock:  # it says nothing while it lies there
                self.daemon._last_state = UnifiedState()
                self.daemon.policy.stats.last_activity_ts -= 3600
            self.assertTrue(_wait(lambda: disc.called))

    def _pad_colors(self):
        colors = []
        self.pad.settimeout(0.05)
        try:
            while True:
                color = output_report_color(ControllerModel.DUALSENSE, self.pad.recv(256))
                if color is not None:
                    colors.append(color)
        except TimeoutError:
            return colors

    def test_lightbar_color_is_sent_without_a_game(self):
        self.daemon.config.read_battery_voltage = False
        self.daemon.config.lightbar_brightness_pct = 100
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.assertEqual(self._pad_colors(), [])
        self.daemon.update_config({"lightbar_color": "#ff8800"})
        time.sleep(0.4)
        self.assertEqual(self._pad_colors(), [(255, 136, 0)])
        with self.daemon.lock:
            self.daemon.policy.stats.last_activity_ts -= 100  # idle turns it off
        time.sleep(0.4)
        self.assertEqual(self._pad_colors()[-1], (0, 0, 0))

    def test_lightbar_effect_plays_and_stops(self):
        self.daemon.config.read_battery_voltage = False
        self.daemon.config.lightbar_brightness_pct = 100
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.daemon.update_config({"lightbar_effect": "rainbow", "lightbar_effect_speed_pct": 200})
        time.sleep(1)
        colors = self._pad_colors()
        self.assertGreater(len(set(colors)), 8)
        self.assertLessEqual(len(colors), 24)  # no more packets than steps
        with self.daemon.lock:
            self.daemon.policy.stats.last_activity_ts -= 100  # idle: off, and nothing more is sent
        time.sleep(0.4)
        self.assertEqual(self._pad_colors()[-1], (0, 0, 0))
        time.sleep(0.2)
        self.assertEqual(self._pad_colors(), [])
        with self.daemon.lock:
            self.daemon.policy.stats.last_activity_ts = time.monotonic()
        self.daemon.update_config({"lightbar_effect": "none"})
        time.sleep(0.4)
        self.assertEqual(self._pad_colors()[-1], (0, 0, 64))  # the usual blue

    def test_another_apps_color_shows_over_an_effect_with_its_own_colors(self):
        seen = self.daemon.live_input
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.daemon.update_config({"lightbar_color": "#010203"})
        self.daemon.update_config({"lightbar_effect": "police"})
        police = ((255, 0, 0), (0, 0, 255))
        self.assertTrue(_wait(lambda: seen.lightbar in police))
        self.daemon.update_config({"lightbar_color": "#00ff00"})
        self.assertTrue(_wait(lambda: seen.lightbar == (0, 255, 0)))
        time.sleep(0.2)
        self.assertEqual(seen.lightbar, (0, 255, 0))
        self.daemon.update_config({"lightbar_color": "#010203"})
        self.assertTrue(_wait(lambda: seen.lightbar in police))

    def test_dims_then_turns_off_when_idle(self):
        cfg = self.daemon.config
        cfg.read_battery_voltage = False
        cfg.update({"lightbar_brightness_pct": 100, "lightbar_idle": "dim", "lightbar_idle_dim_pct": 50, "lightbar_idle_off_seconds": 60})
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.assertEqual(self._pad_colors(), [])  # nobody says a color, so the controller's own blue stays
        for idle, color in ((61, (0, 0, 32)), (121, (0, 0, 0)), (0, (0, 0, 64))):
            with self.daemon.lock:
                self.daemon.policy.stats.last_activity_ts = time.monotonic() - idle
            time.sleep(0.5)
            self.assertEqual(self._pad_colors()[-1:], [color])

    def test_color_from_openrgb(self):
        cfg = self.daemon.config
        cfg.read_battery_voltage = False
        cfg.lightbar_brightness_pct = 100
        rgb = self.daemon.rgb = mock.Mock(status=lambda: {})
        rgb.color.return_value = (1, 2, 3)
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.daemon.update_config({"lightbar_source": "openrgb", "lightbar_color": "#0a0b0c", "openrgb_device": "Mouse"})
        time.sleep(0.5)
        rgb.follow.assert_called_with("openrgb", "Mouse")
        self.assertEqual(self._pad_colors()[-1], (1, 2, 3))
        self.daemon.update_config({"lightbar_color": "#00ff00"})  # another app, for a moment
        time.sleep(0.3)
        self.assertEqual(self._pad_colors()[-1], (0, 255, 0))
        self.daemon.update_config({"lightbar_color": "#0a0b0c"})
        rgb.color.return_value = (4, 5, 6)
        time.sleep(0.3)
        self.assertEqual(self._pad_colors()[-1], (4, 5, 6))
        rgb.color.return_value = None  # OpenRGB was closed: back to the setting
        time.sleep(0.3)
        self.assertEqual(self._pad_colors()[-1], (10, 11, 12))
        self.assertIn("lightbar", self.daemon.get_status()["capabilities"])

    def test_effect_replaces_the_games_color(self):
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.daemon.config.lightbar_effect = "battery"
        self.daemon.policy.stats.battery_pct = 100
        self.daemon._game_color = (9, 9, 9)
        with self.daemon.lock:
            self.assertEqual(self.daemon._effect_color_locked(), (0, 255, 0))
        self.daemon.update_config({"lightbar_effect": "breathing"})
        with self.daemon.lock:
            color = self.daemon._effect_color_locked()
        self.assertTrue(color[0] == color[1] == color[2] <= 9)

    def test_effect_rumbles_and_flashes_then_puts_things_back(self):
        self.daemon.config.read_battery_voltage = False
        self.daemon.config.lightbar_brightness_pct = 100
        self.daemon.config.lightbar_color = "#0000ff"
        self.assertFalse(self.daemon.play_effect({"rumble": 50})["ok"])  # nothing connected
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.assertTrue(self.daemon.play_effect({"rumble": 100, "flash": "#ff0000", "seconds": 0.6})["ok"])
        time.sleep(1.2)
        self.pad.setblocking(False)
        colors, motors = [], []
        while True:
            try:
                raw = self.pad.recv(256)
            except BlockingIOError:
                break
            if (color := output_report_color(ControllerModel.DUALSENSE, raw)) is not None:
                colors.append(color)
            elif raw[3] & 0x03:
                motors.append(tuple(raw[5:7]))
        self.assertEqual(motors, [(255, 255), (0, 0)])
        self.assertIn((255, 0, 0), colors)
        self.assertEqual(colors[-1], (0, 0, 255))
        self.assertEqual(self.daemon.config.lightbar_color, "#0000ff")
        self.daemon.config.suppress_rumble = True
        self.assertFalse(self.daemon.play_effect({"rumble": 50})["ok"])
        for bad in ({}, {"rumble": 101}, {"flash": "red"}, {"rumble": 5, "seconds": 60}):
            with self.assertRaises(ValueError):
                self.daemon.play_effect(bad)

    def test_missing_hide_helper_does_not_interrupt_play(self):
        with mock.patch.object(hide_watch, "HIDE_RETRY_SECONDS", 0.0):
            self.thread.start()
            self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
            time.sleep(0.6)
            self.assertEqual(self.xbox.call_count, 1)
        status = self.daemon.get_status()
        self.assertFalse(status["physical_hidden"])
        self.assertTrue(status["hide_error"])

    def test_hides_once_the_helper_gets_installed(self):
        hider = self.daemon._hider = mock.Mock(active=False)
        hider.acquire.side_effect = FileNotFoundError()
        hider.installed_id.return_value = None
        self.thread.start()
        self.assertTrue(_wait(lambda: self.daemon.active_ctrl))
        self.assertEqual(self.daemon.get_status()["hide_error"], "its helper is not installed")
        hider.acquire.side_effect = None
        hider.open.side_effect = lambda _path: os.dup(self.dev.fileno())
        hider.installed_id.return_value = (1, 2)
        self.assertTrue(_wait(lambda: self.daemon.get_status()["physical_hidden"] and self.daemon.active_ctrl))
        self.assertEqual(hider.acquire.call_count, 2)

    def test_slow_hiding_check_does_not_hold_up_the_relay(self):
        hider = self.daemon._hider = mock.Mock(active=False)

        def acquire():
            hider.active = True

        hider.acquire.side_effect = acquire
        hider.open.side_effect = lambda _path: os.dup(self.dev.fileno())
        looking, done = threading.Event(), threading.Event()
        self.addCleanup(done.set)

        def slow(_path):
            looking.set()
            done.wait(10)
            return ["steam"]

        with mock.patch.object(hide_watch, "other_holders", slow), mock.patch.object(hide_watch, "reachable_nodes", return_value=[]):
            self.thread.start()
            self.assertTrue(looking.wait(10))
            before = self.daemon.policy.stats.input_packets
            self.pad.send(self._idle_report())
            self.assertTrue(_wait(lambda: self.daemon.policy.stats.input_packets > before))
            done.set()
            self.assertTrue(_wait(lambda: self.daemon.get_status()["hide_error"] == "steam still has it open"))
        self.assertFalse(self.daemon.get_status()["physical_hidden"])

    def test_voltage_is_polled_and_gives_up_when_unsupported(self):
        with mock.patch.object(d, "VOLTAGE_POLL_SECONDS", 0.0), \
                mock.patch.object(d, "read_battery_voltage", side_effect=[3800] + [None] * 9) as read:
            self.thread.start()
            for _ in range(10):
                self.pad.send(self._idle_report())
                time.sleep(0.03)
            self.assertEqual(read.call_count, 1 + d.VOLTAGE_MAX_FAILURES)
            self.assertIsNone(self.daemon.get_status()["telemetry"]["voltage_mv"])


class TestSaveSettings(unittest.TestCase):
    def test_keeps_the_rest_of_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.toml"
            path.write_text("# mine\n[server]\nport = 1\n\n[power] # x\nstick_deadzone = 0.1 # keep\n")
            d.save_settings(path, {"lightbar_color": "#010203", "hide_physical_controller": False})
            d.save_settings(path, {"lightbar_color": "#ff8800"})
            text = path.read_text()
            self.assertIn("stick_deadzone = 0.1 # keep", text)
            self.assertEqual(text.count("lightbar_color"), 1)
            cfg, _, port = d.load_config_file(path)
            self.assertEqual((cfg.lightbar_color, cfg.hide_physical_controller, cfg.stick_deadzone, port), ("#ff8800", False, 0.1, 1))
            path.write_text("")
            d.save_settings(path, {"lightbar_color": ""})
            self.assertEqual(d.load_config_file(path)[0].lightbar_color, "")


class TestCombos(unittest.TestCase):
    def setUp(self):
        self.watcher = ComboWatcher()

    def press(self, **buttons):
        self.watcher.update(UnifiedState(**buttons))

    def seen(self):
        return self.watcher.wait(0, 0)["combos"]

    def test_only_combinations_and_mute_are_reported(self):
        self.press(triangle=True)
        self.press(ps=True)
        self.assertEqual(self.seen(), [])
        self.press(ps=True, triangle=True)
        self.press(ps=True, triangle=True)  # still held: once is enough
        self.press(ps=True)
        self.press(ps=True, dpad_y=-1)
        self.press()
        self.press(mute=True)
        self.assertEqual(self.seen(), ["ps+triangle", "ps+up", "mute"])

    def test_waiting_ends_when_one_is_pressed(self):
        self.assertEqual(self.watcher.wait(None, 5), {"seq": 0, "combos": []})
        self.assertEqual(self.watcher.wait(99, 5)["seq"], 0)  # the number is from before a restart
        self.press(share=True)
        threading.Timer(0.1, lambda: self.press(share=True, cross=True)).start()
        start = time.monotonic()
        self.assertEqual(self.watcher.wait(0, 5), {"seq": 1, "combos": ["share+cross"]})
        self.assertLess(time.monotonic() - start, 1)


class TestHttpApi(unittest.TestCase):
    def setUp(self):
        self.daemon = d.RelayDaemon(PowerConfig(), simulate=True)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), d.make_http_handler(self.daemon))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.daemon.battery.close()

    def test_live_input(self):
        self.daemon.live_input.update(UnifiedState(lx=0.5, cross=True), "ds4_v2")
        with urllib.request.urlopen(self.base + "/api/input", timeout=5) as resp:
            def event():
                line = resp.readline()
                resp.readline()
                return json.loads(line.removeprefix(b"data: "))

            first = event()
            self.assertEqual((first["connected"], first["model"], first["lx"], first["buttons"]), (True, "ds4_v2", 0.5, ["cross"]))
            self.daemon.live_input.update(UnifiedState(r2=1.0, dpad_y=-1))
            second = event()
            self.assertEqual((second["r2"], second["buttons"]), (1.0, ["up"]))
            self.daemon.live_input.update(None)
            self.assertEqual(event(), {"connected": False})
        self.assertTrue(_wait(lambda: self.daemon.live_input.update(None) or not self.daemon.live_input._listeners, 12))
        other = urllib.request.Request(self.base + "/api/input", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(other, timeout=5)

    def test_events(self):
        with urllib.request.urlopen(self.base + "/api/events", timeout=8) as resp:
            def event():
                while not (line := resp.readline()).startswith(b"data: "):
                    self.assertTrue(line)
                return json.loads(line.removeprefix(b"data: "))

            first = event()["status"]
            self.assertEqual(first["config"]["lightbar_color"], self.daemon.config.lightbar_color)
            self.assertEqual(set(first["telemetry"]), {"battery_pct", "charging"})
            self.daemon.policy.stats.input_packets += 5  # not worth telling
            self.assertEqual(self._post({"lightbar_color": "#ff8800"}), 200)
            self.assertEqual(event()["status"]["config"]["lightbar_color"], "#ff8800")
            self.daemon.combos.update(UnifiedState(ps=True))
            self.daemon.combos.update(UnifiedState(ps=True, circle=True))
            self.assertEqual(event(), {"combo": "ps+circle"})
        for host, status in (("evil.example", 403), ("evil.example:8741", 403), ("192.168.1.5:8741", 200), ("localhost:8741", 200)):
            other = urllib.request.Request(self.base + "/api/events", headers={"Host": host})
            try:
                with urllib.request.urlopen(other, timeout=5) as resp:
                    self.assertEqual(resp.status, status, host)
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, status, host)
                exc.close()

    def _post(self, body, origin=None):
        req = urllib.request.Request(self.base + "/api/config", data=json.dumps(body).encode(), method="POST")
        if origin:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.close()
            return exc.code

    def test_origin_check(self):
        self.assertEqual(self._post({"suppress_imu": True}), 200)
        self.assertEqual(self._post({"suppress_imu": False}, origin=self.base), 200)
        self.assertEqual(self._post({"suppress_imu": True}, origin="https://evil.example"), 403)
        self.assertFalse(self.daemon.config.suppress_imu)

    def test_bad_bodies_get_400(self):
        self.assertEqual(self._post([1]), 400)
        self.assertEqual(self._post({"idle_timeout_seconds": None}), 400)


if __name__ == "__main__":
    unittest.main()
