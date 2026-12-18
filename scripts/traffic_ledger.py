"""Per-node billing snapshots and calibrated vnStat estimates for the cloud hub.

Times are integer Unix seconds. Agent input is cumulative byte counters only.
Only the hub's administrative and provider integrations supply billing data.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import datetime, timedelta, timezone as fixed_timezone, tzinfo
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


MAX_SAMPLE_AGE = 15 * 60
MAX_PROVIDER_AGE = 60 * 60
MAX_CLOCK_SKEW = 120
MAX_INTEGER = (1 << 63) - 1
MAX_STATUS_REPORTS = 32


def _integer(value: Any, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= MAX_INTEGER:
        raise ValueError("Expected a nonnegative integer in range.")
    return value


def _validate(uuid: str, now: int) -> None:
    if not isinstance(uuid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uuid):
        raise ValueError("Invalid node identifier.")
    _integer(now)


def _plan(used_bytes: int | None, limit_bytes: int | None, next_reset: int | None,
          now: int, unit_base: int, *, manual: bool = False) -> None:
    if type(unit_base) is not int or unit_base not in (1000, 1024):
        raise ValueError("Unsupported unit base.")
    if next_reset is not None:
        _integer(next_reset, now + 1)
    if used_bytes is not None:
        _integer(used_bytes)
    if limit_bytes is not None:
        _integer(limit_bytes, 1)
        if used_bytes is None or (next_reset is None and not manual):
            raise ValueError("A metered plan requires usage and a future reset.")
    elif manual and (used_bytes is not None or next_reset is not None):
        raise ValueError("A manual unlimited plan cannot have a usage baseline or reset.")


def _zone(key: str) -> tzinfo:
    if not isinstance(key, str) or len(key) > 128:
        raise ValueError("Invalid billing timezone.")
    try:
        return ZoneInfo(key)
    except ZoneInfoNotFoundError:
        # The embedded Windows Python used by the local admin tool may lack tzdata.
        if key in ("UTC", "Etc/UTC"):
            return fixed_timezone.utc
        if key == "Asia/Shanghai":
            return fixed_timezone(timedelta(hours=8))
        raise ValueError("Billing timezone unavailable. Install IANA tzdata.") from None


def _advance_month(anchor: int, cutoff: int, zone_name: str) -> int:
    """Use the original local date and clock, so a short February cannot shift March."""
    zone = _zone(zone_name)
    try:
        initial = datetime.fromtimestamp(anchor, zone)
        current = datetime.fromtimestamp(cutoff, zone)
        year = current.year + (current.month == 12)
        month = current.month % 12 + 1
        day = min(initial.day, monthrange(year, month)[1])
        following = initial.replace(year=year, month=month, day=day, fold=0)
        stamp = int(following.timestamp())
        # Never silently move a non-existent local clock time across a DST jump.
        if datetime.fromtimestamp(stamp, zone) != following:
            raise ValueError("Nonexistent billing time.")
        return stamp
    except (OverflowError, OSError) as error:
        raise ValueError("Invalid billing date.") from error


class TrafficLedger:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), timeout=5, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS vnstat (
                uuid TEXT PRIMARY KEY, interface TEXT NOT NULL, measured_at INTEGER NOT NULL,
                rx_bytes INTEGER NOT NULL, tx_bytes INTEGER NOT NULL, gap INTEGER NOT NULL DEFAULT 0,
                base_rx INTEGER, base_tx INTEGER, base_used INTEGER, direction TEXT,
                limit_bytes INTEGER, next_reset INTEGER, unit_base INTEGER
            );
            CREATE TABLE IF NOT EXISTS provider (
                uuid TEXT PRIMARY KEY, measured_at INTEGER NOT NULL, used_bytes INTEGER,
                limit_bytes INTEGER, next_reset INTEGER, unit_base INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS monthly_plan (
                uuid TEXT PRIMARY KEY, anchor INTEGER NOT NULL, timezone TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS one_time_plan (
                uuid TEXT PRIMARY KEY, timezone TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manual (
                uuid TEXT PRIMARY KEY, measured_at INTEGER NOT NULL, used_bytes INTEGER,
                limit_bytes INTEGER, next_reset INTEGER, unit_base INTEGER NOT NULL
            );
        """)

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def record(self, uuid: str, body: dict[str, Any], now: int) -> None:
        """The caller resolves uuid from the authenticated agent, never its payload."""
        _validate(uuid, now)
        if not isinstance(body, dict) or set(body) != {"interface", "rx_bytes", "tx_bytes", "measured_at"}:
            raise ValueError("Invalid traffic sample fields.")
        nic = body["interface"]
        if not isinstance(nic, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", nic) or nic in (".", "..", "lo"):
            raise ValueError("Invalid traffic interface.")
        rx = _integer(body["rx_bytes"])
        tx = _integer(body["tx_bytes"])
        at = _integer(body["measured_at"])
        if at > now + MAX_CLOCK_SKEW:
            raise ValueError("Traffic sample is in the future.")
        with self.lock, self.db:
            # Another process may be calibrating this node through the local admin tool.
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.db.execute("SELECT * FROM vnstat WHERE uuid=?", (uuid,)).fetchone()
            if previous is None:
                self.db.execute("""INSERT INTO vnstat(uuid,interface,measured_at,rx_bytes,tx_bytes)
                                   VALUES(?,?,?,?,?)""", (uuid, nic, at, rx, tx))
                return
            if at <= previous["measured_at"]:
                old = (previous["interface"], previous["rx_bytes"], previous["tx_bytes"])
                if at == previous["measured_at"] and (nic, rx, tx) != old:
                    raise ValueError("Conflicting traffic sample.")
                return
            # A gap remains sticky until explicit calibration. A later increase cannot
            # prove how many bytes went unobserved before a counter reset.
            gap = (previous["gap"] or nic != previous["interface"]
                   or rx < previous["rx_bytes"] or tx < previous["tx_bytes"])
            cutoff = previous["next_reset"]
            if not gap and cutoff is not None and at >= cutoff:
                calendar = self.db.execute("SELECT * FROM monthly_plan WHERE uuid=?", (uuid,)).fetchone()
                if calendar:
                    if cutoff > now:
                        raise ValueError("Worker clock is ahead of the billing boundary.")
                    span = at - previous["measured_at"]
                    elapsed = cutoff - previous["measured_at"]
                    if not 0 < elapsed <= span <= MAX_SAMPLE_AGE:
                        gap = True
                    else:
                        try:
                            following = _advance_month(calendar["anchor"], cutoff, calendar["timezone"])
                        except ValueError:
                            gap = True
                        else:
                            # Linear interpolation is an estimate. Keep math in integers,
                            # including for counters larger than a float's exact range.
                            base_rx = previous["rx_bytes"] + (rx - previous["rx_bytes"]) * elapsed // span
                            base_tx = previous["tx_bytes"] + (tx - previous["tx_bytes"]) * elapsed // span
                            self.db.execute("""UPDATE vnstat SET base_rx=?, base_tx=?, base_used=0,
                                               next_reset=? WHERE uuid=?""", (base_rx, base_tx, following, uuid))
            self.db.execute("""UPDATE vnstat SET interface=?, measured_at=?, rx_bytes=?, tx_bytes=?, gap=?
                               WHERE uuid=?""", (nic, at, rx, tx, int(gap), uuid))

    def calibrate(self, uuid: str, *, used_bytes: int, limit_bytes: int, direction: str,
                  next_reset: int, now: int, unit_base: int = 1000, monthly: bool = False,
                  timezone: str = "UTC") -> None:
        """Tie a current merchant reading to the latest fresh vnStat totals."""
        _validate(uuid, now)
        _integer(limit_bytes, 1)
        _plan(used_bytes, limit_bytes, next_reset, now, unit_base)
        if direction not in ("sum", "up", "down", "max"):
            raise ValueError("Unsupported billing direction.")
        if type(monthly) is not bool:
            raise ValueError("Invalid billing frequency.")
        if not monthly:
            _zone(timezone)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("""SELECT measured_at, next_reset, anchor, timezone
                                     FROM vnstat LEFT JOIN monthly_plan USING(uuid)
                                     WHERE uuid=?""", (uuid,)).fetchone()
            if row is None or not -MAX_CLOCK_SKEW <= now - row["measured_at"] <= MAX_SAMPLE_AGE:
                raise ValueError("A fresh vnStat reading is required.")
            if row["next_reset"] is not None and row["measured_at"] < row["next_reset"] <= now:
                raise ValueError("Wait for a vnStat reading within the new billing period.")
            if row["measured_at"] >= next_reset:
                raise ValueError("The current reading already crosses the specified reset.")
            if self.db.execute("SELECT 1 FROM provider WHERE uuid=?", (uuid,)).fetchone():
                raise ValueError("This node uses provider snapshots.")
            manual = self.db.execute("SELECT * FROM manual WHERE uuid=?", (uuid,)).fetchone()
            if manual is not None:
                if manual["limit_bytes"] is None:
                    raise ValueError("This node is configured as unlimited.")
                if manual["next_reset"] is not None and row["measured_at"] < manual["next_reset"] <= now:
                    raise ValueError("Wait for a vnStat reading within the new billing period.")
                self.db.execute("DELETE FROM manual WHERE uuid=?", (uuid,))
            if monthly:
                # The next reset may be a shortened February occurrence of a
                # 29th/30th/31st plan. Adjusting usage must not change its day.
                anchor = next_reset
                if (row["anchor"] is not None and row["next_reset"] == next_reset
                        and row["timezone"] == timezone):
                    anchor = row["anchor"]
                _advance_month(anchor, next_reset, timezone)
                self.db.execute("DELETE FROM one_time_plan WHERE uuid=?", (uuid,))
                self.db.execute("""INSERT INTO monthly_plan(uuid,anchor,timezone) VALUES(?,?,?)
                                   ON CONFLICT(uuid) DO UPDATE SET
                                   anchor=excluded.anchor, timezone=excluded.timezone""",
                                (uuid, anchor, timezone))
            else:
                self.db.execute("DELETE FROM monthly_plan WHERE uuid=?", (uuid,))
                self.db.execute("""INSERT INTO one_time_plan(uuid,timezone) VALUES(?,?)
                                   ON CONFLICT(uuid) DO UPDATE SET timezone=excluded.timezone""",
                                (uuid, timezone))
            self.db.execute("""UPDATE vnstat SET base_rx=rx_bytes, base_tx=tx_bytes, base_used=?,
                               direction=?, next_reset=?, limit_bytes=?, unit_base=?, gap=0 WHERE uuid=?""",
                            (used_bytes, direction, next_reset, limit_bytes, unit_base, uuid))

    def record_manual(self, uuid: str, *, used_bytes: int | None, limit_bytes: int | None,
                      next_reset: int | None, now: int, unit_base: int = 1000) -> None:
        """Save a dated screenshot amount. Never add worker data without explicit calibration."""
        _validate(uuid, now)
        _plan(used_bytes, limit_bytes, next_reset, now, unit_base, manual=True)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM provider WHERE uuid=?", (uuid,)).fetchone():
                raise ValueError("This node uses provider snapshots.")
            self.db.execute("""INSERT INTO manual(uuid,measured_at,used_bytes,limit_bytes,next_reset,unit_base)
                               VALUES(?,?,?,?,?,?) ON CONFLICT(uuid) DO UPDATE SET
                               measured_at=excluded.measured_at, used_bytes=excluded.used_bytes,
                               limit_bytes=excluded.limit_bytes, next_reset=excluded.next_reset,
                               unit_base=excluded.unit_base WHERE excluded.measured_at>=manual.measured_at""",
                            (uuid, now, used_bytes, limit_bytes, next_reset, unit_base))

    def set_manual_unlimited_once(self, uuid: str, *, now: int) -> None:
        """Record an operator-confirmed unlimited plan once, without a usage baseline."""
        _validate(uuid, now)
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM provider WHERE uuid=?", (uuid,)).fetchone():
                raise ValueError("This node uses provider snapshots.")
            if self.db.execute("SELECT 1 FROM manual WHERE uuid=?", (uuid,)).fetchone():
                raise ValueError("A manual plan is already recorded for this node.")
            self.db.execute("""INSERT INTO manual(uuid,measured_at,used_bytes,limit_bytes,next_reset,unit_base)
                               VALUES(?,?,NULL,NULL,NULL,1000)""", (uuid, now))

    def record_official(self, uuid: str, *, used_bytes: int | None, limit_bytes: int | None,
                        next_reset: int | None, now: int, unit_base: int = 1000) -> None:
        """Only trusted provider code may pass None for a confirmed unlimited plan."""
        _validate(uuid, now)
        _plan(used_bytes, limit_bytes, next_reset, now, unit_base)
        with self.lock, self.db:
            self.db.execute("""INSERT INTO provider(uuid,measured_at,used_bytes,limit_bytes,next_reset,unit_base)
                               VALUES(?,?,?,?,?,?) ON CONFLICT(uuid) DO UPDATE SET
                               measured_at=excluded.measured_at, used_bytes=excluded.used_bytes,
                               limit_bytes=excluded.limit_bytes, next_reset=excluded.next_reset,
                               unit_base=excluded.unit_base WHERE excluded.measured_at>=provider.measured_at""",
                            (uuid, now, used_bytes, limit_bytes, next_reset, unit_base))

    @staticmethod
    def _sample_report(row: sqlite3.Row, now: int) -> dict[str, Any]:
        item = {key: row[key] for key in ("measured_at", "rx_bytes", "tx_bytes")}
        item["source"] = "vnstat"
        # Keep calibration settings available when a gap or stale sample
        # invalidates the estimate. Legacy one-time plans have no saved zone.
        if row["base_used"] is not None:
            item.update(direction=row["direction"], monthly=row["anchor"] is not None,
                        limit_bytes=row["limit_bytes"], unit_base=row["unit_base"])
            if row["timezone"] is not None:
                item["timezone"] = row["timezone"]
            if row["next_reset"] is not None and row["next_reset"] > now:
                item["next_reset"] = row["next_reset"]
        if row["gap"]:
            item["state"] = "gap"
        elif row["next_reset"] is not None and now >= row["next_reset"]:
            item["state"] = "expired"
        elif not -MAX_CLOCK_SKEW <= now - row["measured_at"] <= MAX_SAMPLE_AGE:
            item["state"] = "stale"
        elif row["base_used"] is None:
            item["state"] = "uncalibrated"
        else:
            # Anchor each estimate to a single baseline. Repeated measurements and
            # delayed deliveries never add the same interval a second time.
            used = row["base_used"]
            if row["direction"] in ("sum", "up"):
                used += row["tx_bytes"] - row["base_tx"]
            if row["direction"] in ("sum", "down"):
                used += row["rx_bytes"] - row["base_rx"]
            if row["direction"] == "max":
                used += max(row["tx_bytes"] - row["base_tx"], row["rx_bytes"] - row["base_rx"])
            if used > MAX_INTEGER:
                item["state"] = "gap"
            else:
                item.update(state="estimated", used_bytes=used)
        return item

    @staticmethod
    def _manual_report(row: sqlite3.Row, now: int) -> dict[str, Any]:
        item = {"source": "manual", "measured_at": row["measured_at"], "unit_base": row["unit_base"]}
        if row["worker_at"] is not None:
            item["worker_at"] = row["worker_at"]
        if row["limit_bytes"] is None:
            item["state"] = "unlimited"
        elif row["next_reset"] is not None and now >= row["next_reset"]:
            item["state"] = "expired"
            item["next_reset"] = row["next_reset"]
        else:
            item.update(state="uncalibrated", used_bytes=row["used_bytes"], limit_bytes=row["limit_bytes"])
            if row["next_reset"] is not None:
                item["next_reset"] = row["next_reset"]
        return item

    @staticmethod
    def _provider_report(row: sqlite3.Row, now: int) -> dict[str, Any]:
        item = {"source": "provider", "measured_at": row["measured_at"]}
        if row["next_reset"] is not None and now >= row["next_reset"]:
            item["state"] = "expired"
        elif not 0 <= now - row["measured_at"] <= MAX_PROVIDER_AGE:
            item["state"] = "stale"
        else:
            item["state"] = "unlimited" if row["limit_bytes"] is None else "verified"
            item.update({key: row[key] for key in ("used_bytes", "limit_bytes", "next_reset", "unit_base")
                         if row[key] is not None})
        return item

    def reports(self, visible: set[str], now: int) -> dict[str, dict[str, Any]]:
        _integer(now)
        if not isinstance(visible, (set, frozenset)):
            raise ValueError("A set of visible nodes is required.")
        selected = set(sorted(visible)[:MAX_STATUS_REPORTS])
        result = {}
        if not selected:
            return result
        with self.lock, self.db:
            self.db.execute("BEGIN")
            for row in self.db.execute("""SELECT vnstat.*, monthly_plan.anchor,
                                          COALESCE(monthly_plan.timezone, one_time_plan.timezone) AS timezone
                                          FROM vnstat LEFT JOIN monthly_plan USING(uuid)
                                          LEFT JOIN one_time_plan USING(uuid)"""):
                if row["uuid"] in selected:
                    result[row["uuid"]] = self._sample_report(row, now)
            for row in self.db.execute("""SELECT manual.*, vnstat.measured_at AS worker_at
                                          FROM manual LEFT JOIN vnstat USING(uuid)"""):
                if row["uuid"] in selected:
                    result[row["uuid"]] = self._manual_report(row, now)
            # An expired or stale provider snapshot still owns the node. A worker
            # can neither replace official figures nor claim unlimited service.
            for row in self.db.execute("SELECT * FROM provider"):
                if row["uuid"] in selected:
                    result[row["uuid"]] = self._provider_report(row, now)
        return {identifier: result[identifier] for identifier in sorted(result)}
