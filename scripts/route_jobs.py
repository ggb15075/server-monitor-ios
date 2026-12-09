"""Persistent fixed-capability route jobs and a daily Beijing-time schedule.

This database contains node IDs and measurement results, never node credentials.
All queue transitions use SQLite transactions so repeated clicks and restarts
cannot create concurrent jobs for the same node and direction.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import uuid


BEIJING = timezone(timedelta(hours=8), "Asia/Shanghai")
ACTIVE = ("queued", "running")
LEASE = timedelta(minutes=15)
MAX_RUNTIME = timedelta(minutes=45)
NODEQUALITY_RUNTIME = timedelta(hours=2)
RUNNING_STAGES = {"collecting": 1, "upload_pending": 2}
REPORT_LINK_TTL = timedelta(hours=24)


class ReportNotFound(LookupError):
    pass


class ReportGone(LookupError):
    pass


def official_report_url(value) -> str | None:
    """Accept only an original NodeQuality report destination, never a redirect host."""
    if isinstance(value, str) and re.fullmatch(r"https://nodequality\.com/r/[A-Za-z0-9]{32}", value):
        return value
    return None


def stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def schedule(now: datetime) -> dict:
    local = now.astimezone(BEIJING)
    upcoming = local.replace(hour=8, minute=0, second=0, microsecond=0)
    if local >= upcoming:
        upcoming += timedelta(days=1)
    return {"timezone": "Asia/Shanghai", "daily_at": "08:00", "enabled": True,
            "next_run_at": stamp(upcoming)}


class JobError(ValueError):
    pass


class RouteJobs:
    def __init__(self, path: Path | str = ":memory:"):
        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS route_jobs (
                id TEXT PRIMARY KEY, uuid TEXT NOT NULL, direction TEXT NOT NULL,
                status TEXT NOT NULL, trigger TEXT NOT NULL, created_at TEXT NOT NULL,
                started_at TEXT, finished_at TEXT, error TEXT, target TEXT,
                lease_until TEXT, report TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS route_active
                ON route_jobs(uuid, direction) WHERE status IN ('queued', 'running');
            CREATE INDEX IF NOT EXISTS route_created ON route_jobs(created_at);
            CREATE TABLE IF NOT EXISTS route_schedule (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS route_workers (uuid TEXT PRIMARY KEY, last_seen TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS route_report_links (
                id TEXT PRIMARY KEY, job_id TEXT NOT NULL, created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS route_report_job ON route_report_links(job_id, expires_at);
        """)
        # Additive migration keeps existing jobs and older workers compatible.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(route_jobs)")}
        for name, definition in (("stage", "TEXT"), ("progress", "INTEGER"),
                                 ("heartbeat_at", "TEXT"), ("hard_deadline", "TEXT"),
                                 ("report_revoked_at", "TEXT")):
            if name not in columns:
                self.db.execute(f"ALTER TABLE route_jobs ADD COLUMN {name} {definition}")
        worker_columns = {row[1] for row in self.db.execute("PRAGMA table_info(route_workers)")}
        if "capabilities" not in worker_columns:
            self.db.execute("ALTER TABLE route_workers ADD COLUMN capabilities TEXT NOT NULL DEFAULT '[]'")
        self.db.execute("UPDATE route_jobs SET hard_deadline=strftime('%Y-%m-%dT%H:%M:%SZ',started_at,'+45 minutes') "
                        "WHERE status='running' AND started_at IS NOT NULL AND hard_deadline IS NULL")
        self.db.commit()
        if str(path) != ":memory:":
            path.chmod(0o600)

    @contextmanager
    def transaction(self):
        with self.lock:
            try:
                self.db.execute("BEGIN IMMEDIATE")
                yield self.db
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

    @staticmethod
    def public(row, now: datetime | None = None) -> dict:
        value = {key: row[key] for key in ("id", "uuid", "direction", "status", "trigger",
                "created_at", "started_at", "finished_at", "error", "heartbeat_at", "hard_deadline", "progress")}
        value["stage"] = row["stage"] or {"queued": "queued", "running": "collecting",
                "succeeded": "completed", "failed": "failed"}.get(row["status"], row["status"])
        value["elapsed_seconds"] = 0
        if row["started_at"]:
            end = row["finished_at"] or (stamp(now) if now is not None else row["heartbeat_at"] or row["started_at"])
            value["elapsed_seconds"] = max(0, int((datetime.fromisoformat(end.replace("Z", "+00:00"))
                - datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))).total_seconds()))
        return value

    def _expire(self, db, now: datetime) -> None:
        db.execute("""UPDATE route_jobs SET status='failed', stage='timed_out', finished_at=?,
            error='检测超时，请重新检测。', lease_until=NULL
            WHERE status='running' AND (lease_until < ? OR hard_deadline <= ?)""", (stamp(now), stamp(now), stamp(now)))
        db.execute("""UPDATE route_jobs SET status='failed', stage='failed', finished_at=?,
            error='节点未领取任务，请检查采集服务后重试。'
            WHERE status='queued' AND created_at < ?""", (stamp(now), stamp(now - timedelta(days=1))))
        db.execute("DELETE FROM route_jobs WHERE status NOT IN ('queued','running') AND created_at < ?",
                   (stamp(now - timedelta(days=90)),))
        db.execute("DELETE FROM route_report_links WHERE job_id NOT IN (SELECT id FROM route_jobs)")

    def _report_link(self, db, job_id: str, now: datetime) -> dict:
        """Issue a node-bound read locator, never an authentication credential.

        A new status read renews an expired locator without rerunning probes.
        Old locators remain in the database so callers receive 410, while
        explicit report revocation blocks every locator for the same task.
        """
        row = db.execute("SELECT direction,status,report,report_revoked_at FROM route_jobs WHERE id=?", (job_id,)).fetchone()
        empty = {"report_id": None, "report_url": None, "report_data_url": None,
                 "official_report_url": None, "report_expires_at": None, "report_state": "unavailable"}
        if row is None or row["status"] != "succeeded" or not row["report"]:
            return empty
        if row["report_revoked_at"]:
            return {**empty, "report_state": "revoked"}
        official = None
        if row["direction"] == "nodequality":
            try:
                stored = json.loads(row["report"])
                if isinstance(stored, dict) and stored.get("kind") == "nodequality" and stored.get("schema") == 1:
                    official = official_report_url(stored.get("official_report_url"))
            except (TypeError, ValueError):
                pass
        link = db.execute("SELECT * FROM route_report_links WHERE job_id=? AND revoked_at IS NULL "
                          "AND expires_at>? ORDER BY created_at DESC,id DESC LIMIT 1", (job_id, stamp(now))).fetchone()
        if link is None:
            identifier = secrets.token_urlsafe(24)
            db.execute("INSERT INTO route_report_links(id,job_id,created_at,expires_at) VALUES(?,?,?,?)",
                       (identifier, job_id, stamp(now), stamp(now + REPORT_LINK_TTL)))
            link = db.execute("SELECT * FROM route_report_links WHERE id=?", (identifier,)).fetchone()
        path = "/api/yunshao/routes/reports/" + link["id"]
        return {"report_id": link["id"], "report_url": path, "report_data_url": path + "/data",
                "official_report_url": official, "report_expires_at": link["expires_at"], "report_state": "available"}

    def report(self, report_id: str, now: datetime, visible: set[str]) -> dict:
        with self.transaction() as db:
            self._expire(db, now)
            row = db.execute("SELECT j.*,l.id AS report_id,l.expires_at AS report_expires_at,"
                "l.revoked_at AS link_revoked_at FROM route_report_links l "
                "JOIN route_jobs j ON j.id=l.job_id WHERE l.id=?", (report_id,)).fetchone()
            if row is None or row["uuid"] not in visible:
                raise ReportNotFound()
            if row["link_revoked_at"] or row["report_revoked_at"] or row["report_expires_at"] <= stamp(now):
                raise ReportGone()
            if row["status"] != "succeeded" or not row["report"]:
                raise ReportNotFound()
            value = dict(row)
        return value

    def revoke_report(self, report_id: str, now: datetime, visible: set[str]) -> None:
        with self.transaction() as db:
            row = db.execute("SELECT j.id,j.uuid FROM route_report_links l "
                "JOIN route_jobs j ON j.id=l.job_id WHERE l.id=?", (report_id,)).fetchone()
            if row is None or row["uuid"] not in visible:
                raise ReportNotFound()
            db.execute("UPDATE route_jobs SET report_revoked_at=? WHERE id=?", (stamp(now), row["id"]))
            db.execute("UPDATE route_report_links SET revoked_at=? WHERE job_id=?", (stamp(now), row["id"]))

    def _enqueue(self, db, nodes: dict, directions, now: datetime, trigger: str) -> list[dict]:
        self._expire(db, now)
        result = []
        # Hard cap bounds storage and an accidental bulk request.
        if len(nodes) > 1000:
            raise JobError("一次最多检测 1000 台服务器。")
        for identifier, node in nodes.items():
            for direction in directions:
                if direction not in {"forward", "return", "nodequality"}:
                    raise JobError("未知检测方向。")
                if direction == "nodequality" and (trigger != "manual" or identifier not in self._capable(db, now, {identifier})):
                    continue
                existing = db.execute("SELECT * FROM route_jobs WHERE uuid=? AND direction=? "
                    "AND status IN ('queued','running')", (identifier, direction)).fetchone()
                if existing:
                    result.append(self.public(existing))
                    continue
                target = node.get("ipv4") if direction == "forward" else None
                job_id = str(uuid.uuid4())
                db.execute("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at,target) "
                    "VALUES(?,?,?,'queued',?,?,?)", (job_id, identifier, direction, trigger, stamp(now), target))
                row = db.execute("SELECT * FROM route_jobs WHERE id=?", (job_id,)).fetchone()
                result.append(self.public(row))
        return result

    def enqueue(self, nodes: dict, directions, now: datetime, trigger: str = "manual") -> list[dict]:
        with self.transaction() as db:
            return self._enqueue(db, nodes, directions, now, trigger)

    def daily(self, nodes: dict, now: datetime) -> bool:
        local = now.astimezone(BEIJING)
        if local.hour < 8:
            return False
        day = local.date().isoformat()
        with self.transaction() as db:
            last = db.execute("SELECT value FROM route_schedule WHERE key='last_beijing_day'").fetchone()
            if last and last[0] >= day:
                return False
            self._enqueue(db, nodes, ("forward", "return"), now, "automatic")
            db.execute("INSERT OR REPLACE INTO route_schedule VALUES('last_beijing_day',?)", (day,))
            return True

    def daily_due(self, now: datetime) -> bool:
        local = now.astimezone(BEIJING)
        if local.hour < 8:
            return False
        with self.lock:
            last = self.db.execute("SELECT value FROM route_schedule WHERE key='last_beijing_day'").fetchone()
            return last is None or last[0] < local.date().isoformat()

    @staticmethod
    def _seen(db, identifier: str, now: datetime, capabilities=None) -> None:
        if capabilities is None:
            db.execute("INSERT INTO route_workers(uuid,last_seen) VALUES(?,?) ON CONFLICT(uuid) "
                       "DO UPDATE SET last_seen=excluded.last_seen", (identifier, stamp(now)))
        else:
            db.execute("INSERT INTO route_workers(uuid,last_seen,capabilities) VALUES(?,?,?) ON CONFLICT(uuid) "
                       "DO UPDATE SET last_seen=excluded.last_seen,capabilities=excluded.capabilities",
                       (identifier, stamp(now), json.dumps(capabilities)))

    @staticmethod
    def _capable(db, now: datetime, identifiers: set[str]) -> set[str]:
        result = set()
        for row in db.execute("SELECT uuid,capabilities FROM route_workers WHERE last_seen>=?", (stamp(now - LEASE),)):
            if row["uuid"] in identifiers and "nodequality" in json.loads(row["capabilities"]):
                result.add(row["uuid"])
        return result

    def claim(self, direction: str, now: datetime, identifier: str | None = None, *, capabilities=None) -> dict | None:
        if direction not in {"forward", "return", "nodequality"}:
            raise JobError("未知检测方向。")
        if capabilities is not None and (not isinstance(capabilities, list)
                or any(item != "nodequality" for item in capabilities) or len(capabilities) > 1):
            raise JobError("未知节点能力。")
        with self.transaction() as db:
            self._expire(db, now)
            if identifier is not None:
                self._seen(db, identifier, now, capabilities)
            capable = identifier is not None and identifier in self._capable(db, now, {identifier})
            if direction == "nodequality" and not capable:
                return None
            query = "SELECT * FROM route_jobs WHERE direction=? AND status='queued'"
            params = [direction]
            if identifier is not None:
                query += " AND uuid=?"
                params.append(identifier)
                # Do not assign a second job to a busy worker.
                worker_directions = ("return", "nodequality") if direction != "forward" else (direction,)
                running = db.execute("SELECT * FROM route_jobs WHERE uuid=? AND direction IN ("
                                     + ",".join("?" for _ in worker_directions) + ") AND status='running'",
                                     (identifier, *worker_directions)).fetchone()
                if running:
                    # A lost claim response must not strand the task. The node
                    # worker holds a local process lock and polls serially, so
                    # repeat polling resumes the same capability without
                    # extending its original lease.
                    return dict(running) if running["direction"] != "nodequality" or capable else None
            row = db.execute(query + " ORDER BY created_at,id LIMIT 1", params).fetchone()
            if row is None:
                return None
            runtime = NODEQUALITY_RUNTIME if direction == "nodequality" else MAX_RUNTIME
            db.execute("UPDATE route_jobs SET status='running',stage='collecting',started_at=?,lease_until=?,"
                       "heartbeat_at=?,hard_deadline=? WHERE id=?",
                       (stamp(now), stamp(now + LEASE), stamp(now), stamp(now + runtime), row["id"]))
            return dict(db.execute("SELECT * FROM route_jobs WHERE id=?", (row["id"],)).fetchone())

    def heartbeat(self, job_id: str, identifier: str, now: datetime, *, stage: str,
                  progress: int | None = None, direction: str = "return") -> dict:
        """Renew only a live, node-bound return capability, never its hard limit."""
        if (direction not in {"return", "nodequality"} or not isinstance(job_id, str) or len(job_id) > 64 or not isinstance(stage, str) or stage not in RUNNING_STAGES
                or progress is not None and (type(progress) is not int or not 0 <= progress <= 100)):
            raise JobError("无效检测心跳。")
        invalid = False
        result = None
        with self.transaction() as db:
            self._expire(db, now)
            row = db.execute("SELECT * FROM route_jobs WHERE id=? AND uuid=? AND direction=?",
                             (job_id, identifier, direction)).fetchone()
            if (row is None or row["status"] != "running" or not row["hard_deadline"]
                    or row["hard_deadline"] <= stamp(now)):
                invalid = True
            elif stamp(now) < (row["heartbeat_at"] or row["started_at"]):
                # A delayed/clock-regressed heartbeat cannot shorten a lease or
                # move a newer stage backwards.
                result = self.public(row, now)
            else:
                previous = row["stage"] or "collecting"
                next_stage = stage if RUNNING_STAGES[stage] >= RUNNING_STAGES.get(previous, 0) else previous
                next_progress = row["progress"]
                if progress is not None:
                    next_progress = max(progress, next_progress or 0)
                deadline = datetime.fromisoformat(row["hard_deadline"].replace("Z", "+00:00"))
                db.execute("UPDATE route_jobs SET heartbeat_at=?,lease_until=?,stage=?,progress=? WHERE id=?",
                    (stamp(now), min(stamp(now + LEASE), stamp(deadline)), next_stage, next_progress, job_id))
                self._seen(db, identifier, now)
                result = self.public(db.execute("SELECT * FROM route_jobs WHERE id=?", (job_id,)).fetchone(), now)
        if invalid:
            raise JobError("任务已失效，请重新检测。")
        return result

    def verify(self, job_id: str, identifier: str, direction: str, now: datetime) -> dict:
        if not isinstance(job_id, str) or len(job_id) > 64:
            raise JobError("无效检测任务。")
        with self.transaction() as db:
            self._expire(db, now)
            row = db.execute("SELECT * FROM route_jobs WHERE id=? AND uuid=? AND direction=?",
                             (job_id, identifier, direction)).fetchone()
            result = dict(row) if row is not None else None
        if result is None or result["status"] not in {"running", "succeeded"}:
            raise JobError("任务已失效，请重新检测。")
        return result

    @contextmanager
    def completing(self, job_id: str, identifier: str, direction: str, now: datetime,
                   *, report: dict):
        """Reserve a live submission across its external remark write.

        Expiration is committed before rejecting an old capability. A valid
        completion then holds the queue transaction until the remark write and
        success transition finish, so a concurrent status poll cannot expire
        the task between those operations. A failed write rolls back completion
        and leaves the live task retryable.
        """
        document = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
        with self.lock:
            current = self.verify(job_id, identifier, direction, now)
            if current["status"] == "succeeded":
                yield current
                return
            with self.transaction() as db:
                row = db.execute("SELECT * FROM route_jobs WHERE id=? AND uuid=? AND direction=?",
                                 (job_id, identifier, direction)).fetchone()
                if (row is None or row["status"] != "running"
                        or row["lease_until"] is None or row["lease_until"] < stamp(now)):
                    raise JobError("任务已失效，请重新检测。")
                yield dict(row)
                db.execute("UPDATE route_jobs SET status='succeeded',stage='completed',progress=100,finished_at=?,error=NULL,report=?,"
                           "lease_until=NULL WHERE id=?", (stamp(now), document, job_id))

    def finish(self, job_id: str, identifier: str, direction: str, now: datetime,
               *, report: dict | None = None, error: str | None = None, stage: str | None = None) -> None:
        invalid = False
        with self.transaction() as db:
            self._expire(db, now)
            row = db.execute("SELECT * FROM route_jobs WHERE id=? AND uuid=? AND direction=?",
                             (job_id, identifier, direction)).fetchone()
            if row is None or row["status"] != "running":
                if row is not None and row["status"] == "succeeded" and report is not None:
                    return
                if row is not None and row["status"] in {"failed", "succeeded"} and error is not None:
                    # Replayed failure acknowledgements never revive or alter a
                    # completed report, and do not strand local restart state.
                    return
                invalid = True
            else:
                db.execute("UPDATE route_jobs SET status=?,stage=?,progress=?,finished_at=?,error=?,report=?,lease_until=NULL WHERE id=?",
                    ("failed" if error else "succeeded", "interrupted" if error and stage == "interrupted" else "failed" if error else "completed",
                     row["progress"] if error else 100, stamp(now), error,
                     json.dumps(report, ensure_ascii=False, separators=(",", ":")) if report else None, job_id))
        if invalid:
            raise JobError("任务已失效，请重新检测。")

    def status(self, now: datetime, visible: set[str], identifier: str | None = None) -> dict:
        with self.transaction() as db:
            self._expire(db, now)
            identifiers = sorted(visible & {identifier} if identifier is not None else visible)
            if len(identifiers) > 1000:
                raise JobError("一次最多查看 1000 台服务器。")
            # Filter visibility in SQL before limiting. Keep every active task
            # and the latest state for each node/direction, even with >30 nodes;
            # recent completed events are an additional, separately bounded list.
            columns = "id,uuid,direction,status,trigger,created_at,started_at,finished_at,error,stage,progress,heartbeat_at,hard_deadline"
            required = []
            recent = []
            history_limit = 20 if identifier is not None else 60
            for offset in range(0, len(identifiers), 900):
                chunk = identifiers[offset:offset + 900]
                placeholders = ",".join("?" for _ in chunk)
                required.extend(db.execute(f"""WITH ranked AS (
                    SELECT {columns},rowid AS sequence,
                    ROW_NUMBER() OVER (PARTITION BY uuid,direction ORDER BY created_at DESC,rowid DESC) AS position
                    FROM route_jobs WHERE uuid IN ({placeholders})
                ) SELECT {columns},sequence FROM ranked
                  WHERE status IN ('queued','running') OR position=1""", chunk).fetchall())
                recent.extend(db.execute(f"SELECT {columns},rowid AS sequence FROM route_jobs "
                    f"WHERE uuid IN ({placeholders}) AND status NOT IN ('queued','running') "
                    "ORDER BY created_at DESC,rowid DESC LIMIT ?", [*chunk, history_limit]).fetchall())
            order = lambda row: (row["created_at"], row["sequence"])
            recent.sort(key=order, reverse=True)
            unique = {row["id"]: row for row in required}
            unique.update({row["id"]: row for row in recent[:history_limit]})
            selected = [self.public(row, now) for row in sorted(unique.values(), key=order, reverse=True)
                        if row["direction"] != "nodequality"]
            for item in selected:
                item.update(self._report_link(db, item["id"], now))
            worker = db.execute("SELECT last_seen FROM route_workers WHERE uuid=?", (identifier,)).fetchone()
            workers = {}
            for offset in range(0, len(identifiers), 900):
                chunk = identifiers[offset:offset + 900]
                placeholders = ",".join("?" for _ in chunk)
                for row in db.execute(f"SELECT uuid,last_seen FROM route_workers WHERE uuid IN ({placeholders})", chunk):
                    workers[row["uuid"]] = {"last_seen": row["last_seen"]}
            full_jobs, full_success = [], []
            for node_id in identifiers:
                latest = db.execute("SELECT * FROM route_jobs WHERE uuid=? AND direction='nodequality' "
                                    "ORDER BY created_at DESC,rowid DESC LIMIT 1", (node_id,)).fetchone()
                success = db.execute("SELECT * FROM route_jobs WHERE uuid=? AND direction='nodequality' "
                                     "AND status='succeeded' AND report IS NOT NULL AND report_revoked_at IS NULL "
                                     "ORDER BY finished_at DESC,rowid DESC LIMIT 1", (node_id,)).fetchone()
                if latest is not None: full_jobs.append(latest)
                if success is not None: full_success.append(success)
            latest = max(full_jobs, key=lambda row: row["created_at"], default=None)
            success = max(full_success, key=lambda row: row["finished_at"], default=None)
            full_reports = []
            for row in sorted(full_success, key=lambda item: item["finished_at"], reverse=True):
                reference = self.public(row, now)
                reference.update(self._report_link(db, row["id"], now))
                full_reports.append(reference)
            full_report = next((item for item in full_reports if success is not None and item["id"] == success["id"]), None)
            full_report_job = self.public(latest, now) if latest is not None else None
            if full_report_job is not None:
                full_report_job.update(self._report_link(db, latest["id"], now))
            return {"schedule": schedule(now), "jobs": selected,
                    "nodequality_available": bool(self._capable(db, now, set(identifiers))),
                    "full_report": full_report,
                    "full_reports": full_reports,
                    "full_report_job": full_report_job,
                    "worker_last_seen": worker[0] if worker else None,
                    "workers": workers}

    def close(self):
        with self.lock:
            self.db.close()
