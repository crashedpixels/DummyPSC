# psctrl — PlayStation Controller Power Manager, Relay & GUI for CachyOS / Arch Linux

`psctrl` sits between your physical PlayStation controller (DualShock 3, DualShock 4, DualSense, or DualSense Edge) and Linux/Steam. It monitors live battery and Bluetooth report traffic, enforces power-saving toggles, and presents the controller as either:

- **Native Sony mode (`/dev/uhid`)** — preserves Sony VID/PID (`054C:*`), authentic HID report descriptor, and a deterministic MAC/`uniq` (the real one with one bit flipped, since the kernel rejects duplicates) so Steam Input recognizes it as a genuine DualShock 3/4 or DualSense.
- **Xbox 360 mode (`/dev/uinput`)** — exposes a standard `Microsoft X-Box 360 pad` (`045E:028E`) for games that prefer XInput layout.

Includes both a **native PyQt6 desktop GUI (`psctrl-gui`)** ideal for CachyOS / KDE Plasma and a **browser dashboard (`http://127.0.0.1:8741`)** + CLI (`psctrl`).

## Install with the AppImage

Download it from the [latest release](https://github.com/crashedpixels/DummyPSC/releases/latest), then:

```bash
chmod +x psctrl-*.AppImage
./psctrl-*.AppImage setup
```

`setup` installs the udev rules, background service, and app menu entry, and asks for your sudo password.
Log out and back in once afterwards. To update, download the new version and run `setup` again.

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

# 5. Copy default config and enable the background daemon
mkdir -p ~/.config/psctrl
cp /etc/psctrl/config.toml ~/.config/psctrl/config.toml
sudo systemctl enable --now psctrl-hide.socket
systemctl --user enable --now psctrl.service

# 6. Launch the native desktop GUI (or pick "psctrl Controller Monitor" in your app menu)
psctrl-gui
```

## Quick Test Without a Controller

```bash
# Terminal 1: start daemon in simulation mode
psctrld --simulate

# Terminal 2: launch native desktop GUI (or open http://127.0.0.1:8741)
psctrl-gui
```

## Lightbar Color

Tick **Custom Lightbar Color** in the GUI or web page, or use the command line. It replaces the color that Steam
or the game sets, on DualShock 4 and DualSense. The brightness cap and idle/low-battery dimming still apply, so
raise **Lightbar Cap** if the color looks dark.

```bash
psctrl set lightbar_color "#ff8800"
psctrl set lightbar_color off
```

## Hiding the Real Controller From Steam

While `psctrld` runs, Steam and games can only open the virtual controller, which avoids double input. When it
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
the window, or right-click it to quit. On desktops without a tray, closing the window quits. The background
service keeps running either way.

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
daemon restarts; put them in `~/.config/psctrl/config.toml` to keep them. Only the lightbar color and hiding the
real controller are saved there for you.

## DummyDeck

[DummyDeck](https://github.com/crashedpixels/DummyDeck) can show the battery level and control the lightbar, rumble, output mode and more from your phone through the daemon's local API. Turn on **DummyPSC** in its Integrations.

## Project Structure

- `PKGBUILD` — Arch / CachyOS package build installing binaries, `udev` rules, `systemd` user unit, and `.desktop` launcher.
- `psctrl/gui.py` — Native PyQt6 desktop GUI (`psctrl-gui`) with live telemetry cards, Sony/Xbox switcher, sliders/toggles, and event log.
- `psctrl/web/index.html` — Lightweight browser monitor served by `psctrld`.
- `psctrl/daemon.py` — Relay loop, `hidraw` auto-discovery, simulation mode, and localhost REST API (`127.0.0.1:8741`).
- `psctrl/virtual_devices.py` — `/dev/uhid` (native Sony) and `/dev/uinput` (Xbox 360) kernel backends.
- `psctrl/power.py` — Idle auto-disconnect with stick-drift deadzone, lightbar dimming/scaling, outbound packet deduplication, TX rate limiting, and BlueZ D-Bus disconnect helper.
- `psctrl/protocol.py` — Sony VID/PID database, Bluetooth CRC32 checksums (`0xA1`/`0xA2`), DS4/DualSense report parsers, IMU masking, and output report transforms.
- `psctrl/cli.py` — CLI client (`psctrl status`, `psctrl mode sony|xbox`, `psctrl set <key> <val>`, `psctrl disconnect`).
- `psctrl/hiding.py`, `config/psctrl-hide*`, `config/72-psctrl-hide.rules` — Root helper that hides the real controller, and its client.
- `config/99-psctrl.rules`, `config/psctrl.service`, `config/psctrl-gui.desktop`, `config/default_config.toml` — System integration configs.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

## Releasing

Set the version in `psctrl/__init__.py`, `pyproject.toml`, and `PKGBUILD`, commit, then push a matching tag
such as `v0.1.0`, or publish a release with that new tag on GitHub. GitHub Actions builds, tests, and publishes the AppImage.

## License

GNU General Public License v3.0. See [LICENSE](LICENSE).
