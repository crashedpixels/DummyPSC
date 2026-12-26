#!/usr/bin/env bash
# Start the daemon, CLI, web page, and GUI from a built AppImage. Needs xvfb-run.
set -euo pipefail

APP="$(readlink -f "$1")"
URL=http://127.0.0.1:18741
export APPIMAGE_EXTRACT_AND_RUN=1 QT_QPA_PLATFORM=xcb
export HOME="$(mktemp -d)"
unset WAYLAND_DISPLAY

"${APP}" --version
setsid "${APP}" daemon --simulate --port 18741 &
daemon=$!
# The AppImage wrapper starts a child, so stop the whole process group
trap 'kill -- "-${daemon}" 2>/dev/null || true' EXIT
for _ in $(seq 60); do curl -fs "${URL}/api/status" >/dev/null && break; sleep 0.5; done

curl -fs "${URL}/" | grep -q '<title>'
"${APP}" cli --url "${URL}" battery | grep -q '"estimated_current_ma"'

# The GUI must still be running when the timeout ends (exit code 124)
code=0
timeout 15 xvfb-run -a "${APP}" gui --url "${URL}" || code=$?
[[ "${code}" -eq 124 ]] || { echo "GUI exited early with ${code}" >&2; exit 1; }
# Same against an older or foreign daemon, whose status lacks newer fields
for status in '{"active_mode": "sony", "telemetry": {}, "config": {}}' '[]' 'not json'; do
  python3 - "${status}" <<'PY' &
import http.server, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = sys.argv[1].encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args): pass
http.server.HTTPServer(("127.0.0.1", 18742), Handler).serve_forever()
PY
  old=$!
  sleep 1
  code=0
  timeout 8 xvfb-run -a "${APP}" gui --url http://127.0.0.1:18742 || code=$?
  kill "${old}"
  wait "${old}" 2>/dev/null || true
  [[ "${code}" -eq 124 ]] || { echo "GUI exited early with ${code} on status: ${status}" >&2; exit 1; }
done
# On its own, the app runs the daemon, replaces a leftover one, and stops it when it goes
setsid "${APP}" daemon --simulate --port 8741 &
trap 'kill -- "-${daemon}" "-$!" 2>/dev/null || true' EXIT
for _ in $(seq 60); do curl -fs http://127.0.0.1:8741/api/status >/dev/null && break; sleep 0.5; done
xvfb-run -a "${APP}" gui --simulate &
app=$!
for _ in $(seq 60); do pgrep -f 'dummycontroller daemon .*--stop-with-stdin' >/dev/null && break; sleep 0.5; done
sleep 2
curl -fs http://127.0.0.1:8741/api/status | grep -q '"simulate": true'
pkill -KILL -f 'dummycontroller gui --simulate'  # even if it crashes
sleep 3
! curl -fs http://127.0.0.1:8741/api/status || { echo "The daemon outlived the app" >&2; exit 1; }
wait "${app}" || true
echo "Smoke test passed"
