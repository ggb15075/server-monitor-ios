"""Persistent fixed-capability, per-node IPPure measurements.

The authenticated hub supplies node identity and current registered addresses.
Jobs contain address families only; no remote URL, command or credential enters
this store. Results remain separate from central IP reputation lookups.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import math
import uuid


LEASE_SECONDS = 300
STALE_SECONDS = 3900
WORKER_SECONDS = 90
MANUAL_SECONDS = 60


class NativeQualityError(ValueError):
    """A fixed public-safe validation error."""


class NativeJobError(NativeQualityError):
    """The authenticated task is expired, replaced, or already completed."""


def stamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parsed(value):
    try:
        if not isinstance(value, str) or len(value) > 64:
            raise ValueError()
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        raise NativeQualityError("无效的节点采集时间。") from None


def valid_id(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def report_value(value, now, expected):
    """Validate the entire report before applying any of its address results."""
    if (not isinstance(value, dict) or set(value) != {"schema", "checked_at", "addresses"}
            or type(value.get("schema")) is not int or value["schema"] != 1):
        raise NativeQualityError("无效的节点属性报告。")
    checked = parsed(value.get("checked_at"))
    if abs((now - checked).total_seconds()) > 3600:
        raise NativeQualityError("节点属性报告已超出上传时限。")
    entries = value.get("addresses")
    if not isinstance(entries, list) or len(entries) != len(expected):
        raise NativeQualityError("节点属性报告的地址族不完整。")
    output = {}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) - {"version", "status", "data"}
                or type(entry.get("version")) is not int or entry["version"] not in expected
                or entry["version"] in output or not isinstance(entry.get("status"), str)
                or entry["status"] not in {"ok", "error"}):
            raise NativeQualityError("无效的节点属性地址结果。")
        version = entry["version"]
        data = entry.get("data")
        if entry["status"] == "error":
            if data is not None:
                raise NativeQualityError("无效的节点属性失败结果。")
            output[version] = {"status": "error", "data": None}
            continue
        if (not isinstance(data, dict) or set(data) - {"ip", "score", "residential", "broadcast"}
                or not isinstance(data.get("ip"), str) or len(data["ip"]) > 64):
            raise NativeQualityError("无效的 IPPure 属性字段。")
        try:
            address = ipaddress.ip_address(data["ip"])
            if address.version != version or not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError()
        except ValueError:
            raise NativeQualityError("无效的 IPPure 出口地址。") from None
        score = data.get("score")
        if score is not None and (type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100):
            raise NativeQualityError("无效的 IPPure 风险评分。")
        for field in ("residential", "broadcast"):
            if data.get(field) is not None and type(data[field]) is not bool:
                raise NativeQualityError("无效的 IPPure 属性标志。")
        normalized = {"ip": str(address), "score": score,
                      "residential": data.get("residential"), "broadcast": data.get("broadcast")}
        if str(address) != expected[version]:
            output[version] = {"status": "ip_mismatch", "data": None}
        elif all(normalized[field] is None for field in ("score", "residential", "broadcast")):
            output[version] = {"status": "error", "data": None}
        else:
            output[version] = {"status": "ok", "data": normalized}
    if set(output) != set(expected):
        raise NativeQualityError("节点属性报告的地址族不完整。")
    return stamp(checked), output


class NativeQuality:
    def __init__(self, connect, lock, addresses):
        self.connect, self.lock, self.addresses = connect, lock, addresses
        with self.lock, self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS native_nodes (
                    uuid TEXT PRIMARY KEY, addresses TEXT NOT NULL,
                    last_seen TEXT, last_manual TEXT);
                CREATE TABLE IF NOT EXISTS native_jobs (
                    uuid TEXT PRIMARY KEY, id TEXT UNIQUE NOT NULL, addresses TEXT NOT NULL,
                    status TEXT NOT NULL, created_at TEXT NOT NULL, lease_until TEXT,
                    report_hash TEXT);
                CREATE TABLE IF NOT EXISTS native_results (
                    uuid TEXT NOT NULL, ip TEXT NOT NULL, source TEXT NOT NULL,
                    PRIMARY KEY(uuid,ip));
            """)

    @staticmethod
    def _expected(encoded):
        return {ipaddress.ip_address(ip).version: ip for ip in json.loads(encoded)}

    def _failure(self, db, identifier, ip, status, checked):
        row = db.execute("SELECT source FROM native_results WHERE uuid=? AND ip=?", (identifier, ip)).fetchone()
        previous = json.loads(row[0]) if row else {}
        message = ("节点出口 IP 与面板登记地址不一致，未采用本次结果。" if status == "ip_mismatch"
                   else "节点 IPPure 查询失败、字段缺失或采集超时；有旧数据时保留上次结果。")
        source = {"source": "IPPure", "status": status, "checked_at": checked,
                  "last_success_at": previous.get("last_success_at"), "data": previous.get("data"),
                  "stale": bool(previous.get("last_success_at")), "message": message}
        db.execute("INSERT OR REPLACE INTO native_results VALUES (?,?,?)", (identifier, ip, json.dumps(source)))

    def _expire(self, db, now):
        rows = db.execute("SELECT uuid,addresses FROM native_jobs WHERE status='running' AND lease_until<?", (stamp(now),)).fetchall()
        for identifier, addresses in rows:
            for ip in json.loads(addresses):
                self._failure(db, identifier, ip, "error", stamp(now))
            db.execute("UPDATE native_jobs SET status='error',lease_until=NULL WHERE uuid=?", (identifier,))

    def enqueue(self, nodes, now, *, manual=False, scheduled=False):
        count = 0
        with self.lock, self.connect() as db:
            self._expire(db, now)
            for identifier, node in nodes.items():
                if not isinstance(node, dict):
                    continue
                addresses = self.addresses(node)
                encoded = json.dumps(addresses)
                row = db.execute("SELECT addresses,last_manual FROM native_nodes WHERE uuid=?", (identifier,)).fetchone()
                changed = row is None or row[0] != encoded
                if row is None:
                    db.execute("INSERT INTO native_nodes(uuid,addresses) VALUES (?,?)", (identifier, encoded))
                elif changed:
                    db.execute("UPDATE native_nodes SET addresses=?,last_manual=NULL WHERE uuid=?", (encoded, identifier))
                    db.execute("DELETE FROM native_jobs WHERE uuid=?", (identifier,))
                    db.execute("DELETE FROM native_results WHERE uuid=?", (identifier,))
                if not (changed or scheduled or manual):
                    continue
                if manual and not changed and row and row[1] and (now - parsed(row[1])).total_seconds() < MANUAL_SECONDS:
                    continue
                if not addresses:
                    continue
                active = db.execute("SELECT status FROM native_jobs WHERE uuid=?", (identifier,)).fetchone()
                if active and active[0] in {"queued", "running"}:
                    continue
                db.execute("INSERT OR REPLACE INTO native_jobs VALUES (?,?,?,'queued',?,NULL,NULL)",
                           (identifier, str(uuid.uuid4()), encoded, stamp(now)))
                if manual:
                    db.execute("UPDATE native_nodes SET last_manual=? WHERE uuid=?", (stamp(now), identifier))
                count += 1
        return count

    def retain(self, identifiers):
        with self.lock, self.connect() as db:
            for identifier, in db.execute("SELECT uuid FROM native_nodes").fetchall():
                if identifier not in identifiers:
                    for table in ("native_nodes", "native_jobs", "native_results"):
                        db.execute("DELETE FROM " + table + " WHERE uuid=?", (identifier,))

    def poll(self, identifier, node, now):
        self.enqueue({identifier: node}, now)
        with self.lock, self.connect() as db:
            self._expire(db, now)
            db.execute("UPDATE native_nodes SET last_seen=? WHERE uuid=?", (stamp(now), identifier))
            row = db.execute("SELECT id,addresses,status FROM native_jobs WHERE uuid=?", (identifier,)).fetchone()
            if not row or row[2] not in {"queued", "running"}:
                return None
            if row[2] == "queued":
                db.execute("UPDATE native_jobs SET status='running',lease_until=? WHERE uuid=?",
                           (stamp(now + timedelta(seconds=LEASE_SECONDS)), identifier))
            return {"id": row[0], "versions": sorted(self._expected(row[1]))}

    def receive(self, identifier, node, job_id, report, now):
        if not valid_id(job_id):
            raise NativeQualityError("无效的节点属性任务。")
        expected = {ipaddress.ip_address(ip).version: ip for ip in self.addresses(node)}
        checked, results = report_value(report, now, expected)
        digest = hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        # Commit timeout transitions before validation can reject an old upload.
        # A rejected request must not roll the timeout state back to running.
        with self.lock, self.connect() as db:
            self._expire(db, now)
        with self.lock, self.connect() as db:
            row = db.execute("SELECT id,addresses,status,report_hash FROM native_jobs WHERE uuid=?", (identifier,)).fetchone()
            if (not row or row[0] != job_id or self._expected(row[1]) != expected
                    or row[2] not in {"running", "succeeded"}):
                raise NativeJobError("节点属性任务已失效，请重新检测。")
            if row[2] == "succeeded":
                if row[3] != digest:
                    raise NativeJobError("节点属性任务已完成，不接受不同的报告。")
                return
            for version, result in results.items():
                ip = expected[version]
                if result["status"] != "ok":
                    self._failure(db, identifier, ip, result["status"], checked)
                else:
                    source = {"source": "IPPure", "status": "ok", "data": result["data"],
                              "checked_at": checked, "last_success_at": checked, "stale": False,
                              "message": "IPPure 节点本机检测；住宅与广播标志分别由该数据源判定。"}
                    db.execute("INSERT OR REPLACE INTO native_results VALUES (?,?,?)", (identifier, ip, json.dumps(source)))
            db.execute("UPDATE native_jobs SET status='succeeded',lease_until=NULL,report_hash=? WHERE uuid=?", (digest, identifier))

    def sources(self, identifier, addresses, now):
        output = {}
        with self.lock, self.connect() as db:
            self._expire(db, now)
            worker = db.execute("SELECT last_seen FROM native_nodes WHERE uuid=?", (identifier,)).fetchone()
            online = bool(worker and worker[0] and 0 <= (now - parsed(worker[0])).total_seconds() <= WORKER_SECONDS)
            job = db.execute("SELECT status,addresses FROM native_jobs WHERE uuid=?", (identifier,)).fetchone()
            for ip in addresses:
                row = db.execute("SELECT source FROM native_results WHERE uuid=? AND ip=?", (identifier, ip)).fetchone()
                source = json.loads(row[0]) if row else {"source": "IPPure", "status": "awaiting_agent", "data": None,
                    "checked_at": None, "last_success_at": None, "stale": False,
                    "message": "等待节点采集服务接入 IPPure 本机检测。"}
                if source.get("last_success_at") and (now - parsed(source["last_success_at"])).total_seconds() > STALE_SECONDS:
                    source["stale"] = True
                if job and ip in json.loads(job[1]) and job[0] in {"queued", "running"}:
                    source["status"] = "running" if job[0] == "running" else "queued" if online else "awaiting_agent"
                    source["message"] = {"running": "节点正在查询 IPPure。", "queued": "已排队，等待节点领取 IPPure 检测任务。",
                        "awaiting_agent": "等待节点采集服务接入或恢复连接，主控查询已单独执行。"}[source["status"]]
                output[ip] = source
        return output
