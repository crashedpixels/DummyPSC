# Maintainer: Local CachyOS/Arch User
pkgname=psctrl
pkgver=0.7.2
pkgrel=1
pkgdesc="PlayStation, Xbox and Switch Pro controller power manager, telemetry monitor, native uhid / Xbox 360 relay, and PyQt6 GUI"
arch=('any')
license=('GPL-3.0-only')
depends=('python' 'bluez' 'bluez-utils')
optdepends=(
    'python-pyqt6: native desktop GUI (psctrl-gui)'
    'steam-devices-git: udev rules for Steam Input hidraw access'
)
makedepends=('python-build' 'python-installer' 'python-wheel' 'python-setuptools')
source=()
sha256sums=()

build() {
    cd "${startdir}"
    python -m build --wheel --no-isolation
}

package() {
    cd "${startdir}"
    python -m installer --destdir="$pkgdir" dist/*.whl
    install -Dm644 config/71-psctrl.rules "$pkgdir/usr/lib/udev/rules.d/71-psctrl.rules"
    install -Dm644 config/72-psctrl-hide.rules "$pkgdir/usr/lib/udev/rules.d/72-psctrl-hide.rules"
    install -Dm755 config/psctrl-hide "$pkgdir/usr/lib/psctrl/psctrl-hide"
    install -Dm644 config/psctrl-hide.socket "$pkgdir/usr/lib/systemd/system/psctrl-hide.socket"
    install -Dm644 config/psctrl-hide.service "$pkgdir/usr/lib/systemd/system/psctrl-hide.service"
    sed -i 's|/usr/local/lib/|/usr/lib/|' "$pkgdir/usr/lib/systemd/system/psctrl-hide.service"
    install -Dm644 config/psctrl-gui.desktop "$pkgdir/usr/share/applications/psctrl-gui.desktop"
    install -Dm644 config/default_config.toml "$pkgdir/etc/psctrl/config.toml"
}
