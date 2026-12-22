#!/usr/bin/env bash
# Run as "psctrl.AppImage setup". An AppImage cannot carry udev rules or services, so
# this installs them on the host, and the AppImage itself at a path the service can use.
set -euo pipefail

SHARE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HOME}/.local/bin/psctrl.AppImage"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run this as your normal user (it asks for sudo when needed)." >&2
  exit 1
fi
if [[ -z "${APPIMAGE:-}" ]]; then
  echo "Run this through the AppImage: ./psctrl-*.AppImage setup" >&2
  exit 1
fi

echo "==> Installing the AppImage to ${TARGET}..."
mkdir -p "${HOME}/.local/bin" "${HOME}/.config/psctrl" "${HOME}/.config/systemd/user" \
  "${HOME}/.local/share/applications" "${HOME}/.local/share/icons/hicolor/scalable/apps"
if [[ "$(readlink -f "${APPIMAGE}")" != "$(readlink -f "${TARGET}")" ]]; then
  # Copy then rename: the old file may be in use by the running service
  cp "${APPIMAGE}" "${TARGET}.new"
  chmod 755 "${TARGET}.new"
  mv -f "${TARGET}.new" "${TARGET}"
fi

echo "==> Installing udev rules and loading uhid/uinput (needs sudo)..."
# Go through a pipe: root cannot read files inside a FUSE-mounted AppImage
sudo tee /etc/udev/rules.d/99-psctrl.rules >/dev/null < "${SHARE}/99-psctrl.rules"
printf 'uhid\nuinput\n' | sudo tee /etc/modules-load.d/psctrl.conf >/dev/null
sudo modprobe -a uhid uinput || true
sudo udevadm control --reload-rules
sudo udevadm trigger
sudo usermod -aG input "$(id -un)"

echo "==> Installing config, background service, and app launcher..."
if [[ ! -f "${HOME}/.config/psctrl/config.toml" ]]; then
  cp "${SHARE}/default_config.toml" "${HOME}/.config/psctrl/config.toml"
  chmod 644 "${HOME}/.config/psctrl/config.toml"
fi
sed 's|^ExecStart=.*|ExecStart=%h/.local/bin/psctrl.AppImage daemon --config %h/.config/psctrl/config.toml|' \
  "${SHARE}/psctrl.service" > "${HOME}/.config/systemd/user/psctrl.service"
sed -e "s|^Exec=.*|Exec=\"${TARGET}\"|" -e 's|^Icon=.*|Icon=psctrl|' \
  "${SHARE}/psctrl-gui.desktop" > "${HOME}/.local/share/applications/psctrl-gui.desktop"
cat "${SHARE}/psctrl.svg" > "${HOME}/.local/share/icons/hicolor/scalable/apps/psctrl.svg"

systemctl --user daemon-reload
systemctl --user enable psctrl.service
systemctl --user restart psctrl.service

echo
echo "Done. Log out and back in once so the 'input' group applies, then open"
echo "'psctrl Controller Monitor' from your app menu."
