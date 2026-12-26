# Maintainer: Local CachyOS/Arch User
pkgname=dummycontroller
pkgver=0.8.0
pkgrel=1
pkgdesc="PlayStation, Xbox and Switch Pro controller power manager, telemetry monitor, native uhid / Xbox 360 relay, and PyQt6 GUI"
arch=('any')
license=('GPL-3.0-only')
depends=('python' 'bluez' 'bluez-utils')
optdepends=(
    'python-pyqt6: native desktop GUI (dummycontroller-gui)'
    'steam-devices-git: udev rules for Steam Input hidraw access'
)
replaces=('psctrl')  # its name up to 0.7
conflicts=('psctrl')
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
    install -Dm644 config/71-dummycontroller.rules "$pkgdir/usr/lib/udev/rules.d/71-dummycontroller.rules"
    install -Dm644 config/72-dummycontroller-hide.rules "$pkgdir/usr/lib/udev/rules.d/72-dummycontroller-hide.rules"
    install -Dm755 config/dummycontroller-hide "$pkgdir/usr/lib/dummycontroller/dummycontroller-hide"
    install -Dm644 config/dummycontroller-hide.socket "$pkgdir/usr/lib/systemd/system/dummycontroller-hide.socket"
    install -Dm644 config/dummycontroller-hide.service "$pkgdir/usr/lib/systemd/system/dummycontroller-hide.service"
    sed -i 's|/usr/local/lib/|/usr/lib/|' "$pkgdir/usr/lib/systemd/system/dummycontroller-hide.service"
    install -Dm644 config/dummycontroller-gui.desktop "$pkgdir/usr/share/applications/dummycontroller-gui.desktop"
    install -Dm644 packaging/appimage/dummycontroller.svg "$pkgdir/usr/share/icons/hicolor/scalable/apps/dummycontroller.svg"
    install -Dm644 config/default_config.toml "$pkgdir/etc/dummycontroller/config.toml"
}
