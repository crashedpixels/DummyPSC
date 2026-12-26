#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Please run ./install.sh as your normal user (it will prompt for sudo when needed)."
  exit 1
fi

echo "==> Installing Arch / CachyOS dependencies..."
if command -v pacman >/dev/null 2>&1; then
  sudo pacman -S --needed --noconfirm python python-pyqt6 bluez bluez-utils
else
  echo "Note: pacman not found. Ensure Python 3.11+, PyQt6, and BlueZ (bluez-utils) are installed."
fi

echo "==> Installing DummyController application files to /opt/dummycontroller..."
sudo rm -rf /opt/dummycontroller
sudo mkdir -p /opt/dummycontroller
sudo cp -r "${SCRIPT_DIR}/dummycontroller" /opt/dummycontroller/
sudo cp -r "${SCRIPT_DIR}/config" /opt/dummycontroller/
sudo chmod -R a+rX /opt/dummycontroller

echo "==> Creating launchers in /usr/local/bin..."
for cmd in "dummycontroller:dummycontroller.cli" "dummycontrollerd:dummycontroller.daemon" "dummycontroller-gui:dummycontroller.gui"; do
  bin_name="${cmd%%:*}"
  mod_name="${cmd#*:}"
  sudo tee "/usr/local/bin/${bin_name}" >/dev/null <<EOF
#!/usr/bin/env bash
PYTHONPATH=/opt/dummycontroller exec /usr/bin/python3 -m ${mod_name} "\$@"
EOF
  sudo chmod 755 "/usr/local/bin/${bin_name}"
done

echo "==> Loading uhid/uinput kernel modules and persisting across reboots..."
sudo modprobe -a uhid uinput || true
echo -e "uhid\nuinput" | sudo tee /etc/modules-load.d/dummycontroller.conf >/dev/null

echo "==> Installing the helper that hides the real controller from Steam..."
sudo install -Dm755 -o root -g root "${SCRIPT_DIR}/config/dummycontroller-hide" /usr/local/lib/dummycontroller/dummycontroller-hide
sudo cp "${SCRIPT_DIR}/config/dummycontroller-hide.socket" "${SCRIPT_DIR}/config/dummycontroller-hide.service" /etc/systemd/system/

echo "==> Installing udev rules..."
sudo cp "${SCRIPT_DIR}/config/71-dummycontroller.rules" "${SCRIPT_DIR}/config/72-dummycontroller-hide.rules" /etc/udev/rules.d/
sudo sh "${SCRIPT_DIR}/packaging/remove-psctrl.sh"
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "==> Adding ${USER} to the 'input' group..."
sudo usermod -aG input "${USER}"

echo "==> Installing user config and app drawer launcher..."
mkdir -p "${HOME}/.config/dummycontroller" "${HOME}/.local/share/applications"

if [[ ! -f "${HOME}/.config/dummycontroller/config.toml" ]]; then
  old="${HOME}/.config/psctrl/config.toml"  # up to 0.7 this app was called psctrl
  if [[ -f "${old}" ]]; then cp "${old}" "${HOME}/.config/dummycontroller/config.toml"
  else cp "${SCRIPT_DIR}/config/default_config.toml" "${HOME}/.config/dummycontroller/config.toml"; fi
fi

install -Dm644 "${SCRIPT_DIR}/packaging/appimage/dummycontroller.svg" "${HOME}/.local/share/icons/hicolor/scalable/apps/dummycontroller.svg"
cat > "${HOME}/.local/share/applications/dummycontroller-gui.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=DummyController
Comment=Monitor controller battery/TX rate and toggle Sony/Xbox relay features
Exec=/usr/local/bin/dummycontroller-gui
Icon=dummycontroller
Terminal=false
Categories=Game;Utility;Settings;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${HOME}/.local/share/applications" || true
fi

sudo systemctl daemon-reload
sudo systemctl enable dummycontroller-hide.socket
sudo systemctl stop dummycontroller-hide.service 2>/dev/null || true  # an update's old helper
sudo systemctl restart dummycontroller-hide.socket

# psctrl, as it was called, and the service it was up to 0.2.0
systemctl --user disable --now psctrl.service 2>/dev/null || true
rm -f "${HOME}/.config/systemd/user/psctrl.service" "${HOME}/.local/share/applications/psctrl-gui.desktop"
systemctl --user daemon-reload || true

echo ""
echo "Done! Open 'DummyController' from your app drawer (Games/Utilities)."
echo "The controller goes through DummyController while it is open or in the tray."
