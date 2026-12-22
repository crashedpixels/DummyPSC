#!/usr/bin/env bash
# Start the daemon, CLI, web page, and GUI from a built AppImage. Needs xvfb-run.
set -euo pipefail

APP="$(readlink -f "$1")"
URL=http://127.0.0.1:18741
export APPIMAGE_EXTRACT_AND_RUN=1 QT_QPA_PLATFORM=xcb
export HOME="$(mktemp -d)"
unset WAYLAND_DISPLAY

"${APP}" --version
"${APP}" daemon --simulate --port 18741 &
daemon=$!
trap 'kill "${daemon}" 2>/dev/null || true' EXIT
for _ in $(seq 60); do curl -fs "${URL}/api/status" >/dev/null && break; sleep 0.5; done

curl -fs "${URL}/" | grep -q '<title>'
"${APP}" cli --url "${URL}" battery | grep -q '"estimated_current_ma"'

# The GUI must still be running when the timeout ends (exit code 124)
code=0
timeout 15 xvfb-run -a "${APP}" gui --url "${URL}" || code=$?
[[ "${code}" -eq 124 ]] || { echo "GUI exited early with ${code}" >&2; exit 1; }
echo "Smoke test passed"
