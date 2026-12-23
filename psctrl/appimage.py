"""Finds out whether the AppImage's setup has to run, and with what."""

from __future__ import annotations

import filecmp
import os
from pathlib import Path
import sys

from .hiding import SOCKET_PATH

SYSTEM_FILES = {
    "71-psctrl.rules": Path("/etc/udev/rules.d/71-psctrl.rules"),
    "72-psctrl-hide.rules": Path("/etc/udev/rules.d/72-psctrl-hide.rules"),
    "psctrl-hide": Path("/usr/local/lib/psctrl/psctrl-hide"),
    "psctrl-hide.socket": Path("/etc/systemd/system/psctrl-hide.socket"),
    "psctrl-hide.service": Path("/etc/systemd/system/psctrl-hide.service"),
}


def share_dir() -> Path | None:
    """The AppImage's own files, or None when we are not an AppImage."""
    if not os.environ.get("APPIMAGE") or not getattr(sys, "frozen", False):
        return None
    share = Path(sys.executable).resolve().parents[2] / "share" / "psctrl"
    return share if (share / "setup.sh").exists() else None


def _same(a: Path, b: Path) -> bool:
    filecmp.clear_cache()  # it goes by size and time, which can match for different files
    try:
        return filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def system_ready(share: Path) -> bool:
    return Path(SOCKET_PATH).exists() and all(_same(share / name, path) for name, path in SYSTEM_FILES.items())


def installed_app() -> Path:
    return Path.home() / ".local" / "bin" / "psctrl.AppImage"


def app_ready() -> bool:
    """Whether the app menu opens this version."""
    return _same(Path(os.environ["APPIMAGE"]), installed_app())
