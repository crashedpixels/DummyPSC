#!/usr/bin/env bash
# Build dist/psctrl-<version>-x86_64.AppImage. Needs: pip install -r requirements.txt
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PKG="${ROOT}/packaging/appimage"
WORK="${ROOT}/build/appimage"
APPDIR="${WORK}/psctrl.AppDir"
VERSION="$(cd "${ROOT}" && python3 -c 'import psctrl; print(psctrl.__version__)')"
OUT="${ROOT}/dist/psctrl-${VERSION}-x86_64.AppImage"

fetch() {  # url sha256 destination
  [[ -f "$3" ]] || curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum --check --quiet
}

rm -rf "${APPDIR}"
mkdir -p "${WORK}" "${ROOT}/dist" "${APPDIR}/usr/lib" "${APPDIR}/usr/share/psctrl"
fetch https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage \
  ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0 "${WORK}/appimagetool"
fetch https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64 \
  2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d "${WORK}/runtime"
chmod +x "${WORK}/appimagetool"

python3 -m PyInstaller --noconfirm --clean --onedir --name psctrl \
  --paths "${ROOT}" --add-data "${ROOT}/psctrl/web:psctrl/web" \
  --distpath "${APPDIR}/usr/lib" --workpath "${WORK}/pyinstaller" --specpath "${WORK}" \
  "${PKG}/entry.py"

install -m 755 "${PKG}/AppRun" "${APPDIR}/AppRun"
install -m 644 "${PKG}/setup.sh" "${PKG}/psctrl.svg" "${ROOT}/LICENSE" "${ROOT}/config/99-psctrl.rules" \
  "${ROOT}/config/default_config.toml" "${ROOT}/config/psctrl.service" "${ROOT}/config/psctrl-gui.desktop" \
  "${ROOT}/config/72-psctrl-hide.rules" "${ROOT}"/config/psctrl-hide{,.socket,.service} \
  "${APPDIR}/usr/share/psctrl/"
sed -e 's|^Exec=.*|Exec=psctrl|' -e 's|^Icon=.*|Icon=psctrl|' "${ROOT}/config/psctrl-gui.desktop" > "${APPDIR}/psctrl.desktop"
install -m 644 "${PKG}/psctrl.svg" "${APPDIR}/psctrl.svg"

rm -f "${OUT}"
ARCH=x86_64 "${WORK}/appimagetool" --appimage-extract-and-run --no-appstream \
  --runtime-file "${WORK}/runtime" "${APPDIR}" "${OUT}"
echo "Built ${OUT}"
