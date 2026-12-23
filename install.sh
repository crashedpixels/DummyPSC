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

echo "==> Installing psctrl application files to /opt/psctrl..."
sudo rm -rf /opt/psctrl
sudo mkdir -p /opt/psctrl
sudo cp -r "${SCRIPT_DIR}/psctrl" /opt/psctrl/
sudo cp -r "${SCRIPT_DIR}/config" /opt/psctrl/
sudo chmod -R a+rX /opt/psctrl

echo "==> Creating launchers in /usr/local/bin..."
for cmd in "psctrl:psctrl.cli" "psctrld:psctrl.daemon" "psctrl-gui:psctrl.gui"; do
  bin_name="${cmd%%:*}"
  mod_name="${cmd#*:}"
  sudo tee "/usr/local/bin/${bin_name}" >/dev/null <<EOF
#!/usr/bin/env bash
PYTHONPATH=/opt/psctrl exec /usr/bin/python3 -m ${mod_name} "\$@"
EOF
  sudo chmod 755 "/usr/local/bin/${bin_name}"
done

echo "==> Loading uhid/uinput kernel modules and persisting across reboots..."
sudo modprobe -a uhid uinput || true
echo -e "uhid\nuinput" | sudo tee /etc/modules-load.d/psctrl.conf >/dev/null

echo "==> Installing the helper that hides the real controller from Steam..."
sudo install -Dm755 -o root -g root "${SCRIPT_DIR}/config/psctrl-hide" /usr/local/lib/psctrl/psctrl-hide
sudo cp "${SCRIPT_DIR}/config/psctrl-hide.socket" /etc/systemd/system/psctrl-hide.socket
sed 's|/usr/lib/psctrl/|/usr/local/lib/psctrl/|' "${SCRIPT_DIR}/config/psctrl-hide.service" |
  sudo tee /etc/systemd/system/psctrl-hide.service >/dev/null

echo "==> Installing udev rules..."
sudo cp "${SCRIPT_DIR}/config/99-psctrl.rules" "${SCRIPT_DIR}/config/72-psctrl-hide.rules" /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "==> Adding ${USER} to the 'input' group..."
sudo usermod -aG input "${USER}"

echo "==> Installing user config, systemd service, and app drawer launcher..."
mkdir -p "${HOME}/.config/psctrl" "${HOME}/.config/systemd/user" "${HOME}/.local/share/applications"

if [[ ! -f "${HOME}/.config/psctrl/config.toml" ]]; then
  cp "${SCRIPT_DIR}/config/default_config.toml" "${HOME}/.config/psctrl/config.toml"
fi

cat > "${HOME}/.config/systemd/user/psctrl.service" <<EOF
[Unit]
Description=psctrl PlayStation Controller Power Manager & Relay Daemon
After=bluetooth.target

[Service]
Type=simple
ExecStart=/usr/local/bin/psctrld --config %h/.config/psctrl/config.toml
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

cat > "${HOME}/.local/share/applications/psctrl-gui.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=psctrl Controller Monitor
Comment=Monitor PlayStation controller battery/TX rate and toggle Sony/Xbox relay features
Exec=/usr/local/bin/psctrl-gui
Icon=input-gaming
Terminal=false
Categories=Game;Utility;Settings;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${HOME}/.local/share/applications" || true
fi

sudo systemctl daemon-reload
sudo systemctl enable psctrl-hide.socket
sudo systemctl stop psctrl-hide.service 2>/dev/null || true  # an update's old helper
sudo systemctl restart psctrl-hide.socket

systemctl --user daemon-reload
systemctl --user enable psctrl.service
systemctl --user restart psctrl.service

echo ""
echo "Done! 'psctrl Controller Monitor' is now in your app drawer (Games/Utilities)."
echo "If this is your first time joining the 'input' group, log out and back in once so permissions apply."
