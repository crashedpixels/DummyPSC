#!/usr/bin/env bash
# Run as "psctrl.AppImage setup", or by the app's Set Up button. An AppImage cannot carry
# udev rules or a root service, so this installs them on the host, and the AppImage itself
# where the app menu finds it.
#
# PSCTRL_ELEVATE     how to become root: sudo (default), or pkexec for a password window
# PSCTRL_SKIP_ROOT   set to 1 if the system files are already up to date
set -euo pipefail

SHARE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET="${HOME}/.local/bin/psctrl.AppImage"
ELEVATE="${PSCTRL_ELEVATE:-sudo}"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Run this as your normal user (it asks for your password when needed)." >&2
  exit 1
fi
if [[ -z "${APPIMAGE:-}" ]]; then
  echo "Run this through the AppImage: ./psctrl-*.AppImage setup" >&2
  exit 1
fi
if [[ "${PSCTRL_SKIP_ROOT:-}" != 1 ]] && ! command -v "${ELEVATE}" >/dev/null; then
  echo "${ELEVATE} is not installed. Run this in a terminal instead: \"${APPIMAGE}\" setup" >&2
  exit 1
fi

if [[ "${PSCTRL_SKIP_ROOT:-}" != 1 ]]; then
  echo "==> Setting up the system (needs your password)..."
  # Through a pipe: root cannot read files inside a FUSE-mounted AppImage
  # shellcheck disable=SC2016  # for the root shell to expand
  tar -C "${SHARE}" -c setup-root.sh 71-psctrl.rules 72-psctrl-hide.rules \
    psctrl-hide psctrl-hide.socket psctrl-hide.service |
    "${ELEVATE}" /bin/sh -c 'set -e; d=$(mktemp -d); trap "rm -r \"$d\"" EXIT; tar -x -C "$d"; sh "$d/setup-root.sh" "$1"' \
      psctrl-setup "$(id -un)"
fi

echo "==> Installing the AppImage to ${TARGET}..."
mkdir -p "${HOME}/.local/bin" "${HOME}/.config/psctrl" \
  "${HOME}/.local/share/applications" "${HOME}/.local/share/icons/hicolor/scalable/apps"
if [[ "$(readlink -f "${APPIMAGE}")" != "$(readlink -f "${TARGET}")" ]]; then
  # Copy then rename: the old file may be running
  cp "${APPIMAGE}" "${TARGET}.new"
  chmod 755 "${TARGET}.new"
  mv -f "${TARGET}.new" "${TARGET}"
fi

echo "==> Installing config and app launcher..."
if [[ ! -f "${HOME}/.config/psctrl/config.toml" ]]; then
  cp "${SHARE}/default_config.toml" "${HOME}/.config/psctrl/config.toml"
  chmod 644 "${HOME}/.config/psctrl/config.toml"
fi
sed -e "s|^Exec=.*|Exec=\"${TARGET}\"|" -e 's|^Icon=.*|Icon=psctrl|' \
  "${SHARE}/psctrl-gui.desktop" > "${HOME}/.local/share/applications/psctrl-gui.desktop"
cat "${SHARE}/psctrl.svg" > "${HOME}/.local/share/icons/hicolor/scalable/apps/psctrl.svg"

# Up to 0.2.0 psctrl ran as a service; now the app starts and stops it
systemctl --user disable --now psctrl.service 2>/dev/null || true
rm -f "${HOME}/.config/systemd/user/psctrl.service"
systemctl --user daemon-reload || true

echo
echo "Done. Open 'psctrl Controller Monitor' from your app menu. The controller goes through"
echo "psctrl while it is open or in the tray. If it was already open, open it again to update it."
