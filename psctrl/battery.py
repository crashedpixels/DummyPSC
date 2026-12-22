"""SQLite-backed battery history tracker and drain-rate estimator for psctrl."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
import time


DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "psctrl" / "battery.db"

# A longer pause between samples means the controller was off, not draining
MAX_SAMPLE_GAP_SECONDS = 600.0

NOMINAL_VOLTAGE_MV = 3650
# Original battery ratings in mAh, keyed by ControllerModel value
MODEL_CAPACITY_MAH = {
    "dualsense": 1560,
    "dualsense_edge": 1050,
    "ds4_v1": 1000,
    "ds4_v2": 1000,
    "ds4_dongle": 1000,
    "ds3": 570,
}


def _drain_rate(rows: list[dict]) -> float | None:
    """Percent per hour of controller-on time since the last charge, or None if unknown.

    Levels only move in ~10% steps, so with two or more steps the rate is measured
    from step to step, which removes the partly used first and last step.
    """
    active = 0.0
    dropped = 0
    steps: list[tuple[float, int]] = []
    prev: dict | None = None
    for row in rows:
        if row["charging"]:
            active, dropped, steps, prev = 0.0, 0, [], None
            continue
        if prev is not None:
            gap = row["ts"] - prev["ts"]
            change = prev["battery_pct"] - row["battery_pct"]
            if gap <= MAX_SAMPLE_GAP_SECONDS:
                active += gap
                dropped += change
                if change:
                    steps.append((active, dropped))
            elif change < 0:  # charged while we were not watching
                active, dropped, steps = 0.0, 0, []
        prev = row

    if len(steps) >= 2:
        seconds = steps[-1][0] - steps[0][0]
        drop = steps[-1][1] - steps[0][1]
        if seconds > 60.0 and drop > 0:
            return drop / (seconds / 3600.0)
    if active > 60.0 and dropped > 0:
        return dropped / (active / 3600.0)
    return None


@dataclass
class BatterySummary:
    samples: int = 0
    current_pct: int | None = None
    charging: bool = False
    session_start_pct: int | None = None
    session_drop_pct: int = 0
    drain_pct_per_hour: float | None = None
    estimated_minutes_left: int | None = None
    last_recorded_ts: float | None = None
    capacity_mah: int | None = None
    # Estimates from drain rate x capacity; the controllers do not report current
    estimated_current_ma: int | None = None
    estimated_power_w: float | None = None

    def to_dict(self) -> dict:
        return {
            "samples": self.samples,
            "current_pct": self.current_pct,
            "charging": self.charging,
            "session_start_pct": self.session_start_pct,
            "session_drop_pct": self.session_drop_pct,
            "drain_pct_per_hour": self.drain_pct_per_hour,
            "estimated_minutes_left": self.estimated_minutes_left,
            "last_recorded_ts": self.last_recorded_ts,
            "capacity_mah": self.capacity_mah,
            "estimated_current_ma": self.estimated_current_ma,
            "estimated_power_w": self.estimated_power_w,
        }


class BatteryTracker:
    """Records controller battery samples and computes drain rate & time remaining."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH, min_interval_seconds: float = 300.0) -> None:
        self.db_path = str(db_path)
        self.min_interval_seconds = min_interval_seconds
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

        self._last_pct: int | None = None
        self._last_charging: bool | None = None
        self._last_ts: float = 0.0
        self._last_mac: str | None = None
        self._session_start_pct: int | None = None

    def _init_schema(self) -> None:
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS battery_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                mac TEXT NOT NULL,
                model TEXT NOT NULL,
                battery_pct INTEGER NOT NULL,
                charging INTEGER NOT NULL,
                output_mode TEXT NOT NULL,
                lightbar_pct INTEGER NOT NULL,
                input_hz REAL NOT NULL,
                output_hz REAL NOT NULL,
                voltage_mv INTEGER
            )
            """
        )
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(battery_samples)")}
        if "voltage_mv" not in columns:  # database from an older version
            self._conn.execute("ALTER TABLE battery_samples ADD COLUMN voltage_mv INTEGER")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_battery_mac_ts ON battery_samples(mac, ts)"
        )
        self._conn.commit()

    def record(
        self,
        *,
        mac: str,
        model: str,
        battery_pct: int | None,
        charging: bool,
        output_mode: str,
        lightbar_pct: int,
        input_hz: float = 0.0,
        output_hz: float = 0.0,
        voltage_mv: int | None = None,
        now: float | None = None,
        force: bool = False,
    ) -> bool:
        """Persist a reading when battery %, charging state, or min_interval changes."""
        if battery_pct is None:
            return False
        pct = max(0, min(100, int(battery_pct)))
        ts = time.time() if now is None else float(now)

        mac = (mac or "unknown").strip().upper()
        if mac != self._last_mac:
            self._last_mac = mac
            self._last_pct = None
            self._last_charging = None
            self._session_start_pct = None

        if self._session_start_pct is None or (self._last_charging is True and not charging):
            self._session_start_pct = pct

        changed = (pct != self._last_pct) or (charging != self._last_charging)
        due = (ts - self._last_ts) >= self.min_interval_seconds
        if not (force or changed or due):
            return False

        self._conn.execute(
            """
            INSERT INTO battery_samples (ts, mac, model, battery_pct, charging, output_mode, lightbar_pct, input_hz, output_hz, voltage_mv)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, mac, model, pct, int(charging), output_mode, int(lightbar_pct), float(input_hz), float(output_hz), voltage_mv),
        )
        self._conn.commit()
        self._last_pct = pct
        self._last_charging = charging
        self._last_ts = ts
        return True

    def get_history(self, mac: str | None = None, limit: int = 120) -> list[dict]:
        """Return chronological battery readings (oldest -> newest)."""
        lim = max(1, min(1000, int(limit)))
        if mac:
            mac = mac.strip().upper()
            cur = self._conn.execute(
                """
                SELECT ts, mac, model, battery_pct, charging, output_mode, lightbar_pct, input_hz, output_hz, voltage_mv
                FROM battery_samples
                WHERE UPPER(mac) = ?
                ORDER BY ts DESC
                LIMIT ?
                """,
                (mac, lim),
            )
        else:
            cur = self._conn.execute(
                """
                SELECT ts, mac, model, battery_pct, charging, output_mode, lightbar_pct, input_hz, output_hz, voltage_mv
                FROM battery_samples
                ORDER BY ts DESC
                LIMIT ?
                """,
                (lim,),
            )
        rows = [dict(r) for r in cur.fetchall()]
        rows.reverse()
        for r in rows:
            r["charging"] = bool(r["charging"])
        return rows

    def get_summary(self, mac: str | None = None, capacity_mah: int = 0) -> BatterySummary:
        """Compute drain rate, time remaining, and estimated current/power since the last charge.

        `capacity_mah` overrides the original battery rating for the model when > 0.
        """
        history = self.get_history(mac=mac, limit=1000)
        if not history:
            return BatterySummary()

        latest = history[-1]
        current_pct = int(latest["battery_pct"])
        charging = bool(latest["charging"])
        start_pct = self._session_start_pct if self._session_start_pct is not None else int(history[0]["battery_pct"])
        session_drop = max(0, start_pct - current_pct) if not charging else 0

        drain_rate: float | None = None
        est_minutes: int | None = None

        if not charging:
            drain_rate = _drain_rate(history)
            if drain_rate:
                est_minutes = int(round((current_pct / drain_rate) * 60.0))

        capacity = capacity_mah if capacity_mah > 0 else MODEL_CAPACITY_MAH.get(latest["model"])
        est_ma: int | None = None
        est_w: float | None = None
        if drain_rate and capacity:
            current_ma = drain_rate / 100.0 * capacity
            voltage_mv = latest["voltage_mv"] or NOMINAL_VOLTAGE_MV
            est_ma = round(current_ma)
            est_w = round(current_ma * voltage_mv / 1_000_000.0, 2)

        return BatterySummary(
            samples=len(history),
            current_pct=current_pct,
            charging=charging,
            session_start_pct=start_pct,
            session_drop_pct=session_drop,
            drain_pct_per_hour=round(drain_rate, 2) if drain_rate else None,
            estimated_minutes_left=est_minutes,
            last_recorded_ts=latest["ts"],
            capacity_mah=capacity,
            estimated_current_ma=est_ma,
            estimated_power_w=est_w,
        )

    def clear(self, mac: str | None = None) -> None:
        if mac:
            self._conn.execute("DELETE FROM battery_samples WHERE UPPER(mac) = ?", (mac.strip().upper(),))
        else:
            self._conn.execute("DELETE FROM battery_samples")
        self._conn.commit()
        self._last_pct = None
        self._last_charging = None
        self._last_ts = 0.0
        self._session_start_pct = None

    def close(self) -> None:
        self._conn.close()


def read_sysfs_battery(mac: str = "") -> tuple[int | None, bool]:
    """Read Sony/PlayStation controller battery level from /sys/class/power_supply/.

    Prefers the entry whose name contains `mac` when several controllers are connected.
    """
    ps_dir = Path("/sys/class/power_supply")
    if not ps_dir.exists():
        return None, False
    for entry in sorted(ps_dir.iterdir(), key=lambda e: (not mac or mac.lower() not in e.name.lower(), e.name)):
        name = entry.name.lower()
        matched = any(k in name for k in ("sony_controller_battery", "ps-controller-battery", "dualsense", "dualshock"))
        if not matched:
            for meta_file in ("model_name", "manufacturer"):
                p = entry / meta_file
                if p.exists():
                    try:
                        txt = p.read_text(encoding="utf-8", errors="ignore").lower()
                        if any(k in txt for k in ("sony", "dualsense", "dualshock", "playstation", "wireless controller")):
                            matched = True
                            break
                    except OSError:
                        pass
        if matched:
            try:
                cap_path = entry / "capacity"
                if not cap_path.exists():
                    continue
                cap = int(cap_path.read_text(encoding="utf-8").strip())
                status_path = entry / "status"
                status = status_path.read_text(encoding="utf-8").strip().lower() if status_path.exists() else ""
                return max(0, min(100, cap)), status in ("charging", "full")
            except (OSError, ValueError):
                continue
    return None, False
