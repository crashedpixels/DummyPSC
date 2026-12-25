# psctrl — Controller Power Manager, Relay & GUI for CachyOS / Arch Linux

`psctrl` sits between your controller and Linux/Steam. It works with PlayStation controllers (DualShock 3, DualShock 4, DualSense, DualSense Edge), Xbox controllers and the Switch Pro controller ([what differs](#xbox-and-switch-pro-controllers)). It monitors live battery and Bluetooth report traffic, enforces power-saving toggles, and presents the controller as either:

- **Native Sony mode (`/dev/uhid`)** — preserves Sony VID/PID (`054C:*`), authentic HID report descriptor, and a deterministic MAC/`uniq` (the real one with one bit flipped, since the kernel rejects duplicates) so Steam Input recognizes it as a genuine DualShock 3/4 or DualSense.
- **Xbox 360 mode (`/dev/uinput`)** — exposes a standard `Microsoft X-Box 360 pad` (`045E:028E`) for games that prefer XInput layout.

Includes both a **native PyQt6 desktop GUI (`psctrl-gui`)** ideal for CachyOS / KDE Plasma and a **browser dashboard (`http://127.0.0.1:8741`)** + CLI (`psctrl`).

## Install with the AppImage

Download it from the [latest release](https://github.com/crashedpixels/DummyPSC/releases/latest), then:

```bash
chmod +x psctrl-*.AppImage
./psctrl-*.AppImage
```

Click **Set Up** in the window. It installs the udev rules, the service that hides the real controller, and the app
menu entry, and asks for your password. To update, download the new version and open it; the button appears again if
something has to be updated. `./psctrl-*.AppImage setup` does the same in a terminal.

With the AppImage, use `~/.local/bin/psctrl.AppImage cli` where this page says `psctrl`, and
`~/.local/bin/psctrl.AppImage daemon` for `psctrld`. It needs x86-64 Linux with glibc 2.35 or newer. If it
reports a FUSE error, add `--appimage-extract-and-run` as the first option.

## Install on CachyOS / Arch Linux

```bash
# 1. Install build & GUI dependencies
sudo pacman -S python python-build python-installer python-wheel python-setuptools python-pyqt6 bluez bluez-utils

# 2. From a clone of this repository, build/install the package
makepkg -si

# 3. Load kernel modules & reload udev rules
sudo modprobe -a uhid uinput
sudo udevadm control --reload-rules && sudo udevadm trigger

# 4. Ensure your user is in the 'input' group (log out & back in once)
sudo usermod -aG input "$USER"

# 5. Copy the default config and enable controller hiding
mkdir -p ~/.config/psctrl
cp /etc/psctrl/config.toml ~/.config/psctrl/config.toml
sudo systemctl enable --now psctrl-hide.socket

# 6. Launch the native desktop GUI (or pick "psctrl Controller Monitor" in your app menu)
psctrl-gui
```

## Quick Test Without a Controller

```bash
psctrl-gui --simulate
```

## Lightbar Color

Tick **Custom Lightbar Color** in the GUI or web page, or use the command line. It replaces the color that Steam
or the game sets, on DualShock 4 and DualSense. The brightness cap and idle/low-battery dimming still apply, so
raise **Lightbar Cap** if the color looks dark.

```bash
psctrl set lightbar_color "#ff8800"
psctrl set lightbar_color off
```

### Effects

**Lightbar Effect** makes it move: Breathing, Heartbeat, Fade Between Two Colors and React to Buttons use your custom
color (or the game's), while Rainbow, Fire, Police and Battery Level have their own. **Effect Speed** goes from a
quarter to double speed. From the command line:

```bash
psctrl set lightbar_effect rainbow   # none, breathing, heartbeat, fade, react, rainbow, fire, police, battery
psctrl set lightbar_second_color "#00ffaa"   # what fade goes to
psctrl set lightbar_effect_speed_pct 50
```

A moving light sends up to 20 small packets a second, which costs a little battery. It stops when the lightbar turns
off because you're idle. If another app sets a color, such as DummyLauncher for a game, it shows instead of an effect
with its own colors until that app puts yours back.

## Xbox and Switch Pro Controllers

psctrl takes these over completely too: games and Steam only get what comes out of its virtual controller. Button
combinations for DummyDeck, the controller DummyTuber's avatar holds, rumble effects, idle disconnect (on Bluetooth)
and hiding work the same. What differs:

- Games always see an **Xbox 360 controller**, whatever the output mode says.
- There's no lightbar, battery voltage, or motion sensors. Tilt controls set up in Steam won't work, because the virtual controller has none.
- The battery level shows if the Linux driver reports one. The Switch Pro controller only has five steps.
- The Switch Pro controller's buttons count **by where they are**, so B (at the bottom) is the game's A. Turn on
  **Switch Pro: Go by the Letters** to make A the game's A.
- An Xbox controller on a cable or USB adapter can still be listed in Steam if Steam was open first, but it does nothing there.

Other makers' Xbox controllers work when they use the kernel's `xpad` driver. One controller is used at a time, and a
PlayStation one goes first. In Xbox 360 mode, the rumble of games now reaches your controller.

After updating from an older version, click **Set Up** again so that the hiding service learns about these controllers.

## Hiding the Real Controller From Steam

While psctrl runs, Steam and games can only open the virtual controller, which avoids double input. When it
stops, the real controller becomes available again. A small root service (`psctrl-hide`) does this, because
`psctrld` runs as the same user as Steam. It re-registers the controller at that moment, so programs that already
had it open lose it. To turn it off: `psctrl set hide_physical_controller off`.

To remove the service:

```bash
sudo systemctl disable --now psctrl-hide.socket psctrl-hide.service
sudo rm -rf /usr/local/lib/psctrl /etc/systemd/system/psctrl-hide.* /etc/udev/rules.d/72-psctrl-hide.rules
```

## Tray Icon

Closing the window keeps psctrl in the system tray, with the battery level in its tooltip. Click the icon to open
the window, or right-click it to quit. On desktops without a tray, closing the window quits.

The app runs the relay (`psctrld`) itself. Quitting stops it and gives the controller back to Steam. To have it
from login on, tick **Start at Login** in the tray menu. Without a desktop, run `psctrld` on its own.

## Battery Monitoring

`psctrl battery`, the GUI, and the web page show:

| Reading | Source |
|---|---|
| Battery % | Reported by the controller, in ~10% steps |
| Voltage | Reported by DualSense / DualSense Edge only, through an undocumented read-only command |
| Drain rate, time left | Calculated from % over controller-on time since the last charge |
| mA, W | **Estimated** as drain rate × battery capacity (× voltage). No controller reports current |

The estimates are averages, need at least one battery step (often 30+ minutes) to appear, and assume the
original battery's capacity. For a worn or replaced battery, set the real one:

```bash
psctrl set battery_capacity_mah 1300
```

To stop voltage requests: `psctrl set read_battery_voltage off`. Changes made with `psctrl set` last until the
daemon restarts; put them in `~/.config/psctrl/config.toml` to keep them. Only the lightbar color, its effect and hiding the
real controller are saved there for you.

## DummyDeck

[DummyDeck](https://github.com/crashedpixels/DummyDeck) can show the battery level and control the lightbar, rumble, output mode and more from your phone through the daemon's local API. Turn on **DummyPSC** in its Integrations. Button combinations such as PS + Triangle can press its pads too; the game still sees those buttons.

[DummyLauncher](https://github.com/crashedpixels/DummyLauncher) can switch the controller to Sony or Xbox mode and set a lightbar color for each game, and puts your settings back afterwards.

[DummyTuber](https://github.com/crashedpixels/Dummytuber) can show your avatar holding a controller that moves with yours and has your lightbar color, and rumble or flash the controller on stream events. While DummyPSC runs, any program on this PC can read which controller buttons are pressed and the lightbar color (`GET /api/input`); other devices and websites can't.

## Project Structure

- `PKGBUILD` — Arch / CachyOS package build installing binaries, `udev` rules, and `.desktop` launcher.
- `psctrl/gui.py` — Native PyQt6 desktop GUI (`psctrl-gui`) with live telemetry cards, Sony/Xbox switcher, sliders/toggles, and event log.
- `psctrl/web/index.html` — Lightweight browser monitor served by `psctrld`.
- `psctrl/combos.py` — Button combinations for other apps (`GET /api/combos`).
- `psctrl/live_input.py` — Live sticks and buttons for DummyTuber's on-screen controller (`GET /api/input`).
- `psctrl/daemon.py` — Relay loop, `hidraw` auto-discovery, simulation mode, and localhost REST API (`127.0.0.1:8741`).
- `psctrl/virtual_devices.py` — `/dev/uhid` (native Sony) and `/dev/uinput` (Xbox 360) kernel backends.
- `psctrl/gamepads.py` — Xbox and Switch Pro controllers, through the kernel's input events.
- `psctrl/lightbar.py` — The lightbar effects.
- `psctrl/power.py` — Idle auto-disconnect with stick-drift deadzone, lightbar dimming/scaling, outbound packet deduplication, TX rate limiting, and BlueZ D-Bus disconnect helper.
- `psctrl/protocol.py` — Sony VID/PID database, Bluetooth CRC32 checksums (`0xA1`/`0xA2`), DS4/DualSense report parsers, IMU masking, and output report transforms.
- `psctrl/cli.py` — CLI client (`psctrl status`, `psctrl mode sony|xbox`, `psctrl set <key> <val>`, `psctrl disconnect`).
- `psctrl/service.py` — Runs `psctrld` as part of the app and replaces one left over from an older version.
- `psctrl/hiding.py`, `config/psctrl-hide*`, `config/72-psctrl-hide.rules` — Root helper that hides the real controller, and its client.
- `config/71-psctrl.rules`, `config/psctrl-gui.desktop`, `config/default_config.toml` — System integration configs.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Releasing

Set the version in `psctrl/__init__.py`, `pyproject.toml`, and `PKGBUILD`, commit, then push a matching tag
such as `v0.1.0`, or publish a release with that new tag on GitHub. GitHub Actions builds, tests, and publishes the AppImage.

Describe the changes in `release-notes/<tag>.md`, such as `release-notes/v0.5.0.md`, and commit it before publishing. Leave
the release's description empty: the build fills it in with the install steps and that file. A description you write yourself is kept.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
