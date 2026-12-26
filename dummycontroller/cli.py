"""CLI client to query and toggle the running DummyController daemon over localhost HTTP API."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def _request(base_url: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(base_url + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _parse_value(raw: str):
    low = raw.lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dummycontroller", description="Control the running DummyController daemon")
    parser.add_argument("--url", default="http://127.0.0.1:8741", help="Daemon API base URL")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show active controller, telemetry, and current toggles")

    p_mode = sub.add_parser("mode", help="Switch virtual output mode (sony or xbox)")
    p_mode.add_argument("target", choices=("sony", "xbox"))

    p_set = sub.add_parser("set", help="Update any config toggle live")
    p_set.add_argument("key")
    p_set.add_argument("value")

    sub.add_parser("disconnect", help="Disconnect (power off) active Bluetooth controller")
    sub.add_parser("reset-stats", help="Reset packet counters")
    p_bat = sub.add_parser("battery", help="Show battery history and drain rate")
    p_bat.add_argument("--clear", action="store_true", help="Clear stored battery history")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "status":
            res = _request(args.url, "GET", "/api/status")
        elif args.cmd == "mode":
            res = _request(args.url, "POST", "/api/config", {"output_mode": args.target})
        elif args.cmd == "set":
            value = _parse_value(args.value)
            if args.key in ("lightbar_color", "lightbar_second_color"):  # "001122" is not a number here
                value = "" if value is False else args.value
            res = _request(args.url, "POST", "/api/config", {args.key: value})
        elif args.cmd == "disconnect":
            res = _request(args.url, "POST", "/api/disconnect", {})
        elif args.cmd == "reset-stats":
            res = _request(args.url, "POST", "/api/reset-stats", {})
        elif args.cmd == "battery":
            res = _request(args.url, "POST", "/api/battery/clear", {}) if args.clear else _request(args.url, "GET", "/api/battery")
        else:
            parser.error("Unknown command")
            return 2
    except urllib.error.HTTPError as exc:
        print(f"DummyController refused: {exc.read().decode('utf-8', 'replace')}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"Could not reach DummyController at {args.url}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
