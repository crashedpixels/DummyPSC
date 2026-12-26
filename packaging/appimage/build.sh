#!/usr/bin/env bash
# Build dist/DummyController-<version>-x86_64.AppImage. Needs: pip install -r requirements.txt
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PKG="${ROOT}/packaging/appimage"
WORK="${ROOT}/build/appimage"
APPDIR="${WORK}/dummycontroller.AppDir"
VERSION="$(cd "${ROOT}" && python3 -c 'import dummycontroller; print(dummycontroller.__version__)')"
OUT="${ROOT}/dist/DummyController-${VERSION}-x86_64.AppImage"

fetch() {  # url sha256 destination
  [[ -f "$3" ]] || curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum --check --quiet
}

rm -rf "${APPDIR}"
mkdir -p "${WORK}" "${ROOT}/dist" "${APPDIR}/usr/lib" "${APPDIR}/usr/share/dummycontroller"
fetch https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
  ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0 "${WORK}/appimagetool"
fetch https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
  2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d "${WORK}/runtime"
chmod +x "${WORK}/appimagetool"

python3 -m PyInstaller --noconfirm --clean --onedir --name dummycontroller \
  --paths "${ROOT}" --add-data "${ROOT}/dummycontroller/web:dummycontroller/web" \
  --distpath "${APPDIR}/usr/lib" --workpath "${WORK}/pyinstaller" --specpath "${WORK}" \
  "${PKG}/entry.py"

install -m 755 "${PKG}/AppRun" "${APPDIR}/AppRun"
install -m 644 "${PKG}/setup.sh" "${PKG}/setup-root.sh" "${ROOT}/packaging/remove-psctrl.sh" "${PKG}/dummycontroller.svg" "${ROOT}/LICENSE" "${ROOT}/config/71-dummycontroller.rules" \
  "${ROOT}/config/default_config.toml" "${ROOT}/config/dummycontroller-gui.desktop" \
  "${ROOT}/config/72-dummycontroller-hide.rules" "${ROOT}"/config/dummycontroller-hide{,.socket,.service} \
  "${APPDIR}/usr/share/dummycontroller/"
sed -e 's|^Exec=.*|Exec=dummycontroller|' -e 's|^Icon=.*|Icon=dummycontroller|' "${ROOT}/config/dummycontroller-gui.desktop" > "${APPDIR}/dummycontroller.desktop"
install -m 644 "${PKG}/dummycontroller.svg" "${APPDIR}/dummycontroller.svg"

rm -f "${OUT}"
ARCH=x86_64 "${WORK}/appimagetool" --appimage-extract-and-run --no-appstream \
  --runtime-file "${WORK}/runtime" "${APPDIR}" "${OUT}"
echo "Built ${OUT}"
