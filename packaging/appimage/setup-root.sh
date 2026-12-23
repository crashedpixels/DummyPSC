#!/bin/sh
# The part of setup.sh that needs root. Runs from a root-only copy of the files next to it.
# $1 = the user to set up
set -eu
cd "$(dirname "$0")"

echo "==> Installing device rules..."
install -Dm644 71-psctrl.rules /etc/udev/rules.d/71-psctrl.rules
install -Dm644 72-psctrl-hide.rules /etc/udev/rules.d/72-psctrl-hide.rules
rm -f /etc/udev/rules.d/99-psctrl.rules  # the old name of 71
mkdir -p /etc/modules-load.d
printf 'uhid\nuinput\n' > /etc/modules-load.d/psctrl.conf
chmod 644 /etc/modules-load.d/psctrl.conf
modprobe -a uhid uinput || true
udevadm control --reload-rules
udevadm trigger
usermod -aG input "$1"

echo "==> Installing the helper that hides the real controller from Steam..."
if [ ! -x /usr/bin/python3 ]; then
  echo "Hiding the controller needs python3. Install it, then set up psctrl again." >&2
  exit 1
fi
install -Dm755 psctrl-hide /usr/local/lib/psctrl/psctrl-hide
chmod 755 /usr/local/lib/psctrl
install -Dm644 psctrl-hide.socket /etc/systemd/system/psctrl-hide.socket
install -Dm644 psctrl-hide.service /etc/systemd/system/psctrl-hide.service
systemctl daemon-reload
systemctl enable psctrl-hide.socket
systemctl stop psctrl-hide.service 2>/dev/null || true  # an update's old helper
systemctl restart psctrl-hide.socket
