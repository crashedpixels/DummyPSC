# DummyController — Controller Power Manager, Relay & GUI for SteamOS, CachyOS and other Linux

DummyController (this repository is DummyPSC, and up to 0.7 the app was called psctrl) sits between your controller and Linux/Steam. It works with PlayStation controllers (DualShock 3, DualShock 4, DualSense, DualSense Edge), Xbox controllers and the Switch Pro controller ([what differs](#xbox-and-switch-pro-controllers)). It monitors live battery and Bluetooth report traffic, enforces power-saving toggles, and presents the controller as either:

- **Native Sony mode (`/dev/uhid`)** — preserves Sony VID/PID (`054C:*`), authentic HID report descriptor, and a deterministic MAC/`uniq` (the real one with one bit flipped, since the kernel rejects duplicates) so Steam Input recognizes it as a genuine DualShock 3/4 or DualSense.
- **Xbox 360 mode (`/dev/uinput`)** — exposes a standard `Microsoft X-Box 360 pad` (`045E:028E`) for games that prefer XInput layout.

Includes both a **native PyQt6 desktop GUI (`dummycontroller-gui`)** ideal for CachyOS / KDE Plasma and a **browser dashboard (`http://127.0.0.1:8741`)** + CLI (`dummycontroller`).

## Install with the AppImage

Download it from the [latest release](https://github.com/crashedpixels/DummyPSC/releases/latest), then:

```bash
chmod +x DummyController-*.AppImage
./DummyController-*.AppImage
```

Click **Set Up** in the window. It installs the udev rules, the service that hides the real controller, and the app
menu entry, and asks for your password. To update, download the new version and open it; the button appears again if
something has to be updated. `./DummyController-*.AppImage setup` does the same in a terminal.

With the AppImage, use `~/.local/bin/DummyController.AppImage cli` where this page says `dummycontroller`, and
`~/.local/bin/DummyController.AppImage daemon` for `dummycontrollerd`. It needs x86-64 Linux with glibc 2.35 or newer. If it
reports a FUSE error, add `--appimage-extract-and-run` as the first option.

### On a Steam Deck (SteamOS)

Set it up in Desktop Mode. A Steam Deck has no password at first, and setup needs one: open Konsole, type `passwd` and choose one.
Setup lists its files in `/etc/atomic-update.conf.d`, so SteamOS updates keep them. If **Set Up** shows up again after an update anyway, click it.

### Coming from psctrl

Open the new version and click **Set Up** once more. It takes over your settings, battery history and **Start at Login**,
and removes psctrl from your app menu and system. Pinned icons and scripts that use the `psctrl` command need the new name.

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
mkdir -p ~/.config/dummycontroller
cp /etc/dummycontroller/config.toml ~/.config/dummycontroller/config.toml
sudo systemctl enable --now dummycontroller-hide.socket

# 6. Launch the native desktop GUI (or pick "DummyController" in your app menu)
dummycontroller-gui
```

## Quick Test Without a Controller

```bash
dummycontroller-gui --simulate
```

## Settings

The window and the web page have the same pages, listed on the left: an overview with the battery and the settings you change most, one page per
group of settings, and the event log. They show what the connected controller can do: an Xbox controller has no lightbar settings, and only the
DualSense Edge has the ones for the Edge. Without a controller, most of it is hidden. Changes are saved in
`~/.config/dummycontroller/config.toml`, except for what games see (PlayStation or Xbox 360), which goes back to the file's when the app
restarts. `dummycontroller set` can change everything, whatever is connected.

## Lightbar Color

Turn on **Your Own Color** in the GUI or web page, or use the command line. It replaces the color that Steam
or the game sets, on DualShock 4 and DualSense. The brightness and idle/low-battery dimming still apply, so
raise **Brightness** if the color looks dark.

```bash
dummycontroller set lightbar_color "#ff8800"
dummycontroller set lightbar_color off
```

### Effects

**Effect** makes it move: Breathing, Heartbeat, Fade Between Two Colors and React to Buttons use your own
color (or the game's), while Rainbow, Fire, Police and Battery Level have their own. **Effect Speed** goes from a
quarter to double speed. From the command line:

```bash
dummycontroller set lightbar_effect rainbow   # none, breathing, heartbeat, fade, react, rainbow, fire, police, battery
dummycontroller set lightbar_second_color "#00ffaa"   # what fade goes to
dummycontroller set lightbar_effect_speed_pct 50
```

A moving light sends up to 20 small packets a second, which costs a little battery. It stops when the lightbar turns
off because you're idle. If another app sets a color, such as DummyLauncher for a game, it shows instead of an effect
with its own colors until that app puts yours back.

### OpenRGB and SignalRGB

**Color Comes From** makes the lightbar match the rest of your desk. Effects and your own color wait meanwhile, and come
back when the other program closes. Brightness and dimming still apply.

- **OpenRGB:** press **Start Server** on its SDK Server tab (there is a setting to do that at startup). Then choose the
  **Device to Follow**; the lightbar gets the color in the middle of it. Leave the controller itself out: that would be following itself.
- **SignalRGB** (Linux beta): choosing it puts a small plugin in `Documents/WhirlwindFX/Plugins`. Restart SignalRGB once,
  and **Controller Light Bar** shows up with your devices, where you can place it on the canvas. To remove it, delete `DummyController.js` there.

```bash
dummycontroller set lightbar_source openrgb   # own, openrgb, signalrgb
dummycontroller set openrgb_device "My Keyboard"
```

### When You Stop Playing

The lightbar can stay on, dim, or turn off, after a time you choose. If it dims, it can also turn off some time later,
before the controller itself turns off. The settings are `lightbar_idle` (`keep`, `dim`, `off`), `lightbar_idle_seconds`,
`lightbar_idle_dim_pct` and `lightbar_idle_off_seconds`.

## Xbox and Switch Pro Controllers

DummyController takes these over completely too: games and Steam only get what comes out of its virtual controller. Button
combinations for DummyDeck, the controller DummyTuber's avatar holds, rumble effects, idle disconnect (on Bluetooth)
and hiding work the same. What differs:

- Games always see an **Xbox 360 controller**, whatever the output mode says.
- There's no lightbar, battery voltage, or motion sensors. Tilt controls set up in Steam won't work, because the virtual controller has none.
- The battery level shows if the Linux driver reports one. The Switch Pro controller only has five steps.
- The Switch Pro controller's buttons count **by where they are**, so B (at the bottom) is the game's A. Turn on
  **Go by the Letters** to make A the game's A.
- An Xbox controller on a cable or USB adapter can still be listed in Steam if Steam was open first, but it does nothing there.

Other makers' Xbox controllers work when they use the kernel's `xpad` driver. One controller is used at a time, and a
PlayStation one goes first. In Xbox 360 mode, the rumble of games now reaches your controller.

After updating from an older version, click **Set Up** again so that the hiding service learns about these controllers.

## Hiding the Real Controller From Steam

While DummyController runs, Steam and games can only open the virtual controller, which avoids double input. When it
stops, the real controller becomes available again. A small root service (`dummycontroller-hide`) does this, because
`dummycontrollerd` runs as the same user as Steam. It re-registers the controller at that moment, so programs that already
had it open lose it. To turn it off: `dummycontroller set hide_physical_controller off`.

To remove the service:

```bash
sudo systemctl disable --now dummycontroller-hide.socket dummycontroller-hide.service
sudo rm -rf /usr/local/lib/dummycontroller /etc/systemd/system/dummycontroller-hide.* /etc/udev/rules.d/72-dummycontroller-hide.rules
```

## Tray Icon

Closing the window keeps DummyController in the system tray, where its icon shows the controller's battery. The exact level is in its
tooltip, and as a number on the taskbar button on KDE. Click the icon to open
the window, or right-click it to quit. On desktops without a tray, closing the window quits.

The app runs the relay (`dummycontrollerd`) itself. Quitting stops it and gives the controller back to Steam. To have it
from login on, tick **Start at Login** in the tray menu. Without a desktop, run `dummycontrollerd` on its own.

## Battery Monitoring

`dummycontroller battery`, the GUI, and the web page show:

| Reading | Source |
|---|---|
| Battery % | Reported by the controller, in ~10% steps |
| Voltage | Reported by DualSense / DualSense Edge only, through an undocumented read-only command |
| Drain rate, time left | Calculated from % over controller-on time since the last charge |
| mA, W | **Estimated** as drain rate × battery capacity (× voltage). No controller reports current |

The estimates are averages, need at least one battery step (often 30+ minutes) to appear, and assume the
original battery's capacity. For a worn or replaced battery, set the real one:

```bash
dummycontroller set battery_capacity_mah 1300
```

To stop voltage requests: `dummycontroller set read_battery_voltage off`.

## DummyDeck

[DummyDeck](https://github.com/crashedpixels/DummyDeck) can show the battery level and control the lightbar, rumble, output mode and more from your phone through the daemon's local API. Turn on **DummyPSC** in its Integrations. Button combinations such as PS + Triangle can press its pads too; the game still sees those buttons.

[DummyLauncher](https://github.com/crashedpixels/DummyLauncher) can switch the controller to Sony or Xbox mode and set a lightbar color for each game, and puts your settings back afterwards.

[DummyTuber](https://github.com/crashedpixels/Dummytuber) can show your avatar holding a controller that moves with yours and has your lightbar color, and rumble or flash the controller on stream events. While DummyPSC runs, any program on this PC can read which controller buttons are pressed and the lightbar color (`GET /api/input`); other devices and websites can't.

## Project Structure

- `PKGBUILD` — Arch / CachyOS package build installing binaries, `udev` rules, and `.desktop` launcher.
- `dummycontroller/gui.py` — Native PyQt6 desktop GUI (`dummycontroller-gui`) with an overview, a page per group of settings, battery tracking, and the event log. `widgets.py` has what its window is made of.
- `dummycontroller/web/*.png` — The controllers' pictures in both, by the names in `settings_menu.PICTURES`; `controller.png` is for the rest. The ones that end in `_light` are the light in white, which gets the light bar's color. Same size, transparent background.
- `dummycontroller/web/index.html` — Lightweight browser monitor served by `dummycontrollerd`.
- `dummycontroller/combos.py` — Button combinations for other apps. `GET /api/events` reports them and every change of status or settings.
- `dummycontroller/live_input.py` — Live sticks and buttons for DummyTuber's on-screen controller (`GET /api/input`).
- `dummycontroller/daemon.py` — The relay between the real and the virtual controller. `effects.py` is its lightbar and rumble, `hide_watch.py` keeps the real controller hidden, `simulation.py` is the pretend controller.
- `dummycontroller/controllers.py` — `hidraw` auto-discovery and direct questions to a controller.
- `dummycontroller/web_api.py` — Web page and localhost REST API (`127.0.0.1:8741`).
- `dummycontroller/config_file.py` — The TOML config, and the settings file from **Event Log > Settings**.
- `dummycontroller/virtual_devices.py` — `/dev/uhid` (native Sony) and `/dev/uinput` (Xbox 360) kernel backends.
- `dummycontroller/gamepads.py` — Xbox and Switch Pro controllers, through the kernel's input events.
- `dummycontroller/lightbar.py` — The lightbar effects.
- `dummycontroller/rgb_sources.py`, `dummycontroller/web/signalrgb_plugin.js` — The lightbar color from OpenRGB and SignalRGB.
- `dummycontroller/settings_menu.py` — Which settings the GUI and web page show for which controller.
- `dummycontroller/from_psctrl.py`, `packaging/remove-psctrl.sh` — Take over from psctrl, its name up to 0.7.
- `dummycontroller/power.py` — Idle auto-disconnect with stick-drift deadzone, lightbar dimming/scaling, outbound packet deduplication, TX rate limiting, and BlueZ D-Bus disconnect helper.
- `dummycontroller/protocol.py` — Sony VID/PID database, Bluetooth CRC32 checksums (`0xA1`/`0xA2`), DS4/DualSense report parsers, IMU masking, and output report transforms.
- `dummycontroller/cli.py` — CLI client (`dummycontroller status`, `dummycontroller mode sony|xbox`, `dummycontroller set <key> <val>`, `dummycontroller disconnect`).
- `dummycontroller/service.py` — Runs `dummycontrollerd` as part of the app and replaces one left over from an older version.
- `dummycontroller/hiding.py`, `config/dummycontroller-hide*`, `config/72-dummycontroller-hide.rules` — Root helper that hides the real controller, and its client.
- `config/71-dummycontroller.rules`, `config/dummycontroller-gui.desktop`, `config/default_config.toml` — System integration configs.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Releasing

Set the version in `dummycontroller/__init__.py`, `pyproject.toml`, and `PKGBUILD`, commit, then push a matching tag
such as `v0.1.0`, or publish a release with that new tag on GitHub. GitHub Actions builds, tests, and publishes the AppImage.

Describe the changes in `release-notes/<tag>.md`, such as `release-notes/v0.5.0.md`, and commit it before publishing. Leave
the release's description empty: the build fills it in with the install steps and that file. A description you write yourself is kept.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
