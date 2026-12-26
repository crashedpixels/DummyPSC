#!/usr/bin/env bash
# Run as "DummyController.AppImage setup", or by the app's Set Up button. An AppImage cannot carry
# udev rules or a root service, so this installs them on the host, and the AppImage itself
# where the app menu finds it.
#
# DUMMYCONTROLLER_ELEVATE     how to become root: sudo (default), or pkexec for a password window
# DUMMYCONTROLLER_SKIP_ROOT   set to 1 if the system files are already up to date
set -euo pipefail

SHARE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HOME}/.local/bin/DummyController.AppImage"
ELEVATE="${DUMMYCONTROLLER_ELEVATE:-sudo}"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run this as your normal user (it asks for your password when needed)." >&2
  exit 1
fi
if [[ -z "${APPIMAGE:-}" ]]; then
  echo "Run this through the AppImage: ./DummyController-*.AppImage setup" >&2
  exit 1
fi
if [[ "${DUMMYCONTROLLER_SKIP_ROOT:-}" != 1 ]] && ! command -v "${ELEVATE}" >/dev/null; then
  echo "${ELEVATE} is not installed. Run this in a terminal instead: \"${APPIMAGE}\" setup" >&2
  exit 1
fi

if [[ "${DUMMYCONTROLLER_SKIP_ROOT:-}" != 1 ]]; then
  echo "==> Setting up the system (needs your password)..."
  # Through a pipe: root cannot read files inside a FUSE-mounted AppImage
  # shellcheck disable=SC2016  # for the root shell to expand
  tar -C "${SHARE}" -c setup-root.sh remove-psctrl.sh 71-dummycontroller.rules 72-dummycontroller-hide.rules \
    dummycontroller-hide dummycontroller-hide.socket dummycontroller-hide.service |
    "${ELEVATE}" /bin/sh -c 'set -e; d=$(mktemp -d); trap "rm -r \"$d\"" EXIT; tar -x -C "$d"; sh "$d/setup-root.sh" "$1"' \
      dummycontroller-setup "$(id -un)"
fi

echo "==> Installing the AppImage to ${TARGET}..."
mkdir -p "${HOME}/.local/bin" "${HOME}/.config/dummycontroller" \
  "${HOME}/.local/share/applications" "${HOME}/.local/share/icons/hicolor/scalable/apps"
if [[ "$(readlink -f "${APPIMAGE}")" != "$(readlink -f "${TARGET}")" ]]; then
  # Copy then rename: the old file may be running
  cp "${APPIMAGE}" "${TARGET}.new"
  chmod 755 "${TARGET}.new"
  mv -f "${TARGET}.new" "${TARGET}"
fi

echo "==> Installing config and app launcher..."
if [[ ! -f "${HOME}/.config/dummycontroller/config.toml" ]]; then
  old="${HOME}/.config/psctrl/config.toml"  # up to 0.7 this app was called psctrl
  if [[ -f "${old}" ]]; then cp "${old}" "${HOME}/.config/dummycontroller/config.toml"
  else cp "${SHARE}/default_config.toml" "${HOME}/.config/dummycontroller/config.toml"; fi
  chmod 644 "${HOME}/.config/dummycontroller/config.toml"
fi
sed -e "s|^Exec=.*|Exec=\"${TARGET}\"|" -e 's|^Icon=.*|Icon=dummycontroller|' \
  "${SHARE}/dummycontroller-gui.desktop" > "${HOME}/.local/share/applications/dummycontroller-gui.desktop"
cat "${SHARE}/dummycontroller.svg" > "${HOME}/.local/share/icons/hicolor/scalable/apps/dummycontroller.svg"

# psctrl, as it was called, and the service it was up to 0.2.0
systemctl --user disable --now psctrl.service 2>/dev/null || true
rm -f "${HOME}/.config/systemd/user/psctrl.service" "${HOME}/.local/bin/psctrl.AppImage" \
  "${HOME}/.local/share/applications/psctrl-gui.desktop" "${HOME}/.local/share/icons/hicolor/scalable/apps/psctrl.svg"
systemctl --user daemon-reload || true

echo
echo "Done. Open 'DummyController' from your app menu. The controller goes through"
echo "DummyController while it is open or in the tray. If it was already open, open it again to update it."
