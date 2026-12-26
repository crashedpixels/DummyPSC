#!/bin/sh
# Up to 0.7 this app was called psctrl. Removes its system files; run as root. Its successor's are already there.
systemctl disable --now psctrl-hide.socket psctrl-hide.service 2>/dev/null || true  # gives back a hidden controller
rm -f /etc/systemd/system/psctrl-hide.socket /etc/systemd/system/psctrl-hide.service \
  /etc/udev/rules.d/71-psctrl.rules /etc/udev/rules.d/72-psctrl-hide.rules /etc/udev/rules.d/99-psctrl.rules \
  /etc/modules-load.d/psctrl.conf /usr/local/lib/psctrl/psctrl-hide
rmdir /usr/local/lib/psctrl 2>/dev/null || true
if [ -d /opt/psctrl/psctrl ]; then  # from install.sh
  rm -rf /opt/psctrl
  rm -f /usr/local/bin/psctrl /usr/local/bin/psctrld /usr/local/bin/psctrl-gui
fi
