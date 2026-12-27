#!/bin/sh
# The part of setup.sh that needs root. Runs from a root-only copy of the files next to it.
# $1 = the user to set up
set -eu
cd "$(dirname "$0")"

echo "==> Installing device rules..."
install -Dm644 71-dummycontroller.rules /etc/udev/rules.d/71-dummycontroller.rules
install -Dm644 72-dummycontroller-hide.rules /etc/udev/rules.d/72-dummycontroller-hide.rules
sh remove-psctrl.sh
mkdir -p /etc/modules-load.d
printf 'uhid\nuinput\n' > /etc/modules-load.d/dummycontroller.conf
chmod 644 /etc/modules-load.d/dummycontroller.conf
modprobe -a uhid uinput || true
udevadm control --reload-rules
udevadm trigger
usermod -aG input "$1"

echo "==> Installing the helper that hides the real controller from Steam..."
if [ ! -x /usr/bin/python3 ]; then
  echo "Hiding the controller needs python3. Install it, then set up DummyController again." >&2
  exit 1
fi
install -Dm755 dummycontroller-hide /usr/local/lib/dummycontroller/dummycontroller-hide
chmod 755 /usr/local/lib/dummycontroller
install -Dm644 dummycontroller-hide.socket /etc/systemd/system/dummycontroller-hide.socket
install -Dm644 dummycontroller-hide.service /etc/systemd/system/dummycontroller-hide.service
if [ -d /etc/atomic-update.conf.d ]; then  # SteamOS: a system update drops everything in /etc that isn't listed here
  cat > /etc/atomic-update.conf.d/dummycontroller.conf <<'EOF'
/etc/atomic-update.conf.d/dummycontroller.conf
/etc/modules-load.d/dummycontroller.conf
/etc/systemd/system/dummycontroller-hide.service
/etc/systemd/system/dummycontroller-hide.socket
/etc/systemd/system/sockets.target.wants/dummycontroller-hide.socket
/etc/udev/rules.d/71-dummycontroller.rules
/etc/udev/rules.d/72-dummycontroller-hide.rules
EOF
fi
systemctl daemon-reload
systemctl enable dummycontroller-hide.socket
systemctl stop dummycontroller-hide.service 2>/dev/null || true  # an update's old helper
systemctl restart dummycontroller-hide.socket
