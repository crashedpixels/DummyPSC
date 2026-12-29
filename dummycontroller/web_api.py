"""The web page and the API that the app, the web page and other apps use."""

from __future__ import annotations

import http.server
import ipaddress
import json
from pathlib import Path
from typing import TYPE_CHECKING

from . import settings_menu

if TYPE_CHECKING:
    from .daemon import RelayDaemon

WEB_INDEX_PATH = Path(__file__).parent / "web" / "index.html"
PICTURE_PATHS = {f"/{file.name}" for file in WEB_INDEX_PATH.parent.glob("*.png")}


def is_address(host: str) -> bool:
    """Whether a Host header is this PC or a bare address, not the name of some website."""
    name = host if host.endswith("]") else host.rsplit(":", 1)[0]
    if name == "localhost":
        return True
    try:
        ipaddress.ip_address(name.strip("[]"))
        return True
    except ValueError:
        return False


def make_http_handler(daemon: RelayDaemon):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/" or self.path.startswith("/index.html"):
                html = WEB_INDEX_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if self.path in PICTURE_PATHS:
                picture = WEB_INDEX_PATH.with_name(self.path[1:]).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(picture)))
                self.end_headers()
                self.wfile.write(picture)
                return
            if self.path == "/api/menu":
                self._send_json(200, {"sections": settings_menu.as_json(), "quick": settings_menu.QUICK})
                return
            if self.path == "/api/status":
                self._send_json(200, daemon.get_status())
                return
            if self.path == "/api/events":
                self._stream(daemon.events)
                return
            if self.path == "/api/input":
                self._stream(daemon.live_input.changes)
                return
            if self.path.startswith("/api/battery"):
                limit = 120
                if "limit=" in self.path:
                    try:
                        limit = int(self.path.split("limit=", 1)[1].split("&", 1)[0])
                    except ValueError:
                        pass
                self._send_json(200, daemon.get_battery(limit=limit))
                return
            self._send_json(404, {"error": "Not found"})

        def _stream(self, source) -> None:
            """Every change from source, as server-sent events, until the listener leaves."""
            # A website could point its own name at this PC; it must not get to read what you press. Addresses are fine
            if not is_address(self.headers.get("Host", "")):
                self._send_json(403, {"error": "Refused"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            changes = source()
            try:
                for change in changes:
                    self.wfile.write(b": \n\n" if change is None else b"data: " + json.dumps(change).encode() + b"\n\n")
            except OSError:
                pass
            finally:
                changes.close()

        def do_POST(self) -> None:  # noqa: N802
            # Browsers send Origin on cross-site POSTs; don't let other sites drive the API
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1] != self.headers.get("Host"):
                self._send_json(403, {"error": "Cross-origin request refused"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except ValueError:
                self._send_json(400, {"error": "Invalid JSON"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"error": "Expected a JSON object"})
                return

            if self.path == "/api/config":
                try:
                    self._send_json(200, daemon.update_config(body))
                except (TypeError, ValueError, OverflowError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/effect":
                try:
                    self._send_json(200, daemon.play_effect(body))
                except (TypeError, ValueError) as exc:
                    self._send_json(400, {"error": str(exc)})
                return
            if self.path == "/api/disconnect":
                self._send_json(200, daemon.manual_disconnect())
                return
            if self.path == "/api/reset-stats":
                self._send_json(200, daemon.reset_stats())
                return
            if self.path == "/api/battery/clear":
                self._send_json(200, daemon.clear_battery())
                return
            self._send_json(404, {"error": "Not found"})

    return Handler
