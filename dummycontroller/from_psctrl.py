"""Up to 0.7 this app was called psctrl. Takes over its settings and battery history, and its place at login."""

from __future__ import annotations

from pathlib import Path
import shutil
import sqlite3


def bring_settings(new: Path, home: Path | None = None) -> None:
    old = (home or Path.home()) / ".config" / "psctrl" / "config.toml"
    if new.exists() or not old.exists():
        return
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(old, new)
    except OSError:
        pass  # starts with the usual settings


def bring_history(new: Path, home: Path | None = None) -> None:
    old = (home or Path.home()) / ".local" / "share" / "psctrl" / "battery.db"
    if new.exists() or not old.exists():
        return
    part = new.with_name(new.name + ".part")
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        part.unlink(missing_ok=True)
        source, target = sqlite3.connect(f"file:{old}?mode=ro", uri=True), sqlite3.connect(part)
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
        part.replace(new)
    except (OSError, sqlite3.Error):
        part.unlink(missing_ok=True)  # starts a new history


def take_over_login(autostart: Path) -> bool:
    """Whether psctrl started at login. It won't any more."""
    old = autostart.with_name("psctrl-gui.desktop")
    if not old.exists():
        return False
    try:
        old.unlink()
    except OSError:
        return False
    return True
