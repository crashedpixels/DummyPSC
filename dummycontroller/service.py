"""Runs the daemon as part of the desktop app, so both always have the same version."""

from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from .power import _host_env

CONFIG_PATH = Path.home() / ".config" / "dummycontroller" / "config.toml"
RESTART_SECONDS = 5.0


def listener_pid(port: int) -> int | None:
    """The process of this user that listens on a local TCP port."""
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            col = row.split()
            if col[3] == "0A" and int(col[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(f"socket:[{col[9]}]")
    for proc in Path("/proc").glob("[0-9]*") if inodes else ():
        try:
            if any(os.readlink(fd) in inodes for fd in (proc / "fd").iterdir()):
                return int(proc.name)
        except OSError:
            continue  # another user's process, or one that just ended
    return None


def is_our_daemon(pid: int) -> bool:
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
    except OSError:
        return False
    names = [os.path.basename(a) for a in args]
    for ours in ("dummycontroller", "psctrl"):  # psctrl: its name up to 0.7
        if f"{ours}.daemon" in args or f"{ours}d" in names:
            return True
        if "daemon" in args and any(ours in n.lower() for n in names[: args.index("daemon")]):
            return True
    return False


def stop_process(pid: int, timeout: float = 5.0) -> bool:
    for sig in (signal.SIGTERM, signal.SIGKILL):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                os.kill(pid, sig if sig else 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            try:  # it may be our own child or wait for its parent
                if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
            except OSError:
                return True
            sig = 0
            time.sleep(0.05)
    return False


def disable_old_service() -> None:
    """Up to 0.2.0, the daemon ran as a systemd user service that updates did not always replace."""
    try:
        subprocess.run(["systemctl", "--user", "disable", "--now", "psctrl.service"],
                       capture_output=True, timeout=15, check=False, env=_host_env())
    except (OSError, subprocess.SubprocessError):
        pass


class OwnedDaemon:
    """The daemon as a child process. It also stops if we crash, because its stdin closes."""

    def __init__(self, port: int, simulate: bool = False) -> None:
        self.port = port
        self.simulate = simulate
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._stopping = threading.Event()
        self._restarting = False
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        disable_old_service()
        while not self._stopping.is_set():
            if self._make_way():
                self._spawn()
                if self._proc:
                    self._proc.wait()
                    if self._stopping.is_set():
                        return
                    if self._restarting:
                        self._restarting = False
                        continue
                    self.error = f"the controller service stopped (exit code {self._proc.returncode})"
            self._stopping.wait(RESTART_SECONDS)

    def _make_way(self) -> bool:
        """Stop a daemon left over from before, whatever its version."""
        pid = listener_pid(self.port)
        if pid is None:
            return True
        if is_our_daemon(pid) and stop_process(pid):
            return True
        self.error = f"port {self.port} is used by another program (process {pid})"
        return False

    def _spawn(self) -> None:
        command = [sys.executable, "daemon"] if getattr(sys, "frozen", False) else [sys.executable, "-m", "dummycontroller.daemon"]
        command += ["--config", str(CONFIG_PATH), "--stop-with-stdin"]
        if self.simulate:
            command.append("--simulate")
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        if not getattr(sys, "frozen", False):
            root = str(Path(__file__).parent.parent)
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (root, env.get("PYTHONPATH"))))
        try:
            self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, env=env)
            self.error = None
        except OSError as exc:
            self._proc = None
            self.error = f"could not start the controller service: {exc}"
        if self._stopping.is_set():
            self._stop_proc()

    def _stop_proc(self) -> None:
        if self._proc and self._proc.stdin:
            try:
                self._proc.stdin.close()
            except OSError:
                pass

    def restart(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._restarting = True
            self._stop_proc()

    def stop(self) -> None:
        self._stopping.set()
        self._stop_proc()
        self._thread.join(6)
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
