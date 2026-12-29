"""The config file (TOML), and saving the settings to a file of your own to load them again."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tomllib

from .power import PowerConfig


def load_config_file(path: Path | None) -> tuple[PowerConfig, str, int]:
    cfg = PowerConfig()
    host = "127.0.0.1"
    port = 8741
    if not path or not path.exists():
        return cfg, host, port
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    srv = raw.get("server", {})
    host = str(srv.get("host", host))
    port = int(srv.get("port", port))
    merged = {}
    merged.update(raw.get("relay", {}))
    merged.update(raw.get("power", {}))
    cfg.update(merged)
    return cfg, host, port


def save_settings(path: Path, values: dict[str, str | bool | int | float]) -> None:
    """Set keys of the TOML config in place, keeping the user's comments and order."""
    path = path.resolve()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    for key, value in values.items():
        line = f"{key} = {json.dumps(value)}"
        text, found = re.subn(rf"(?m)^[ \t]*{key}[ \t]*=.*$", line, text, count=1)
        if not found:
            text, found = re.subn(r"(?m)^\[power\][ \t]*(#.*)?$", lambda m: f"{m[0]}\n{line}", text, count=1)
        if not found:
            text = f"{text.rstrip()}\n\n[power]\n{line}\n"
    tomllib.loads(text)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def export_settings(config: dict) -> dict:
    """The settings of a status answer, for a file."""
    return {"app": "DummyController", "version": 1, "settings": {key: config[key] for key in PowerConfig().to_dict() if key in config}}


def import_settings(data: object) -> dict:
    """The settings in such a file, checked. Raises ValueError when something's wrong with it."""
    if not isinstance(data, dict) or data.get("app") != "DummyController" or not isinstance(data.get("settings"), dict):
        raise ValueError("That isn't a DummyController settings file")
    known = PowerConfig()
    settings = {key: value for key, value in data["settings"].items() if key in known.to_dict()}
    if not all(isinstance(value, (str, int, float)) for value in settings.values()):
        raise ValueError("That settings file is damaged")
    try:
        known.update(settings)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"That settings file is damaged: {exc}") from None
    return {key: getattr(known, key) for key in settings}
