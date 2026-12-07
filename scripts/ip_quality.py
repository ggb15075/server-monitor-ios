#!/usr/bin/env python3
"""Hourly IP reputation lookups, independent of node route measurements.

Only normalized, source-labelled results enter the SQLite store. Provider keys
stay in a separate mode-0600 file and no remote diagnostic is reflected to users.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

from native_quality import NativeQuality, NativeQualityError, NativeJobError as NativeTaskError


INTERVAL = 3600
STALE_AFTER = 3900
MANUAL_COOLDOWN = 60
MAX_BODY = 512 * 1024
NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
BEIJING = timezone(timedelta(hours=8))


class QualityError(Exception):
    """Fixed, public-safe quality error."""


class NativeJobError(QualityError):
    """A replaced or expired authenticated native measurement task."""


def iso(now: datetime) -> str:
    return now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parsed(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def current_hour(now: datetime) -> str:
    return iso(now.astimezone(BEIJING).replace(minute=0, second=0, microsecond=0))


def next_hour(now: datetime) -> str:
    return iso(parsed(current_hour(now)) + timedelta(hours=1))


def public_addresses(node: dict[str, Any]) -> list[str]:
    result = []
    for field, version in (("ipv4", 4), ("ipv6", 6)):
        value = node.get(field)
        if not isinstance(value, str) or len(value) > 128:
            continue
        try:
            address = ipaddress.ip_interface(value.strip()).ip if "/" in value else ipaddress.ip_address(value.strip())
        except ValueError:
            continue
        if (address.version == version and address.is_global and not address.is_multicast
                and not address.is_reserved and not getattr(address, "ipv4_mapped", None)):
            result.append(str(address))
    return result


def clean(value: Any, maximum: int = 256) -> str | None:
    if not isinstance(value, str):
        return None
    value = "".join(c for c in value if ord(c) >= 32 and ord(c) != 127).strip()
    return value[:maximum] or None


def asn(value: Any) -> str | None:
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str):
        return None
    value = value.upper().removeprefix("AS")
    return "AS" + str(int(value)) if re.fullmatch(r"[0-9]{1,10}", value) and 0 < int(value) <= 4294967295 else None


def boolean(value: Any) -> bool | None:
    if type(value) is bool:
        return value
    if isinstance(value, str) and value.lower() in {"yes", "no"}:
        return value.lower() == "yes"
    return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        return None


class Providers:
    """All requests use fixed HTTPS origins and never follow redirects."""

    def __init__(self, fetch=None):
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.fetch = fetch or self._fetch

    def _fetch(self, url: str) -> dict[str, Any]:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in {"ipwho.is", "stat.ripe.net", "proxycheck.io"}:
            raise QualityError("不支持的数据源。")
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "YunShao-IPQuality/1.4.0"})
        try:
            with self.opener.open(request, timeout=12) as response:
                raw = response.read(MAX_BODY + 1)
                if response.status != 200 or len(raw) > MAX_BODY:
                    raise QualityError("数据源暂不可用或响应无效。")
            value = json.loads(raw.decode("utf-8"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except HTTPError as error:
            code = error.code
            error.close()
            raise QualityError("数据源额度已用完，请稍后重试。" if code == 429 else "数据源请求失败，请稍后重试。") from None
        except (OSError, URLError, HTTPException, ValueError, RecursionError):
            raise QualityError("数据源连接失败或响应无效，请稍后重试。") from None

    def geo(self, ip: str) -> dict[str, Any]:
        value = self.fetch("https://ipwho.is/" + quote(ip, safe=":") + "?lang=zh-CN")
        try:
            same_address = ipaddress.ip_address(value.get("ip")) == ipaddress.ip_address(ip)
        except (ValueError, TypeError):
            same_address = False
        if value.get("success") is not True or not same_address:
            raise QualityError("IP 地理数据暂不可用。")
        connection = value.get("connection")
        if not isinstance(connection, dict):
            raise QualityError("IP 地理数据不完整。")
        return {"country": clean(value.get("country")), "country_code": clean(value.get("country_code"), 2),
                "region": clean(value.get("region")), "city": clean(value.get("city")),
                "asn": asn(connection.get("asn")), "isp": clean(connection.get("isp")),
                "organization": clean(connection.get("org"))}

    def network(self, ip: str) -> dict[str, Any]:
        value = self.fetch("https://stat.ripe.net/data/network-info/data.json?" + urlencode({"resource": ip}))
        data = value.get("data")
        if value.get("status") != "ok" or not isinstance(data, dict) or not isinstance(data.get("asns"), list):
            raise QualityError("网段数据暂不可用。")
        prefix = data.get("prefix")
        if prefix is not None:
            try:
                network = ipaddress.ip_network(prefix, strict=False)
                if ipaddress.ip_address(ip) not in network:
                    raise ValueError()
                prefix = str(network)
            except (ValueError, TypeError):
                raise QualityError("网段数据无效。") from None
        return {"prefix": prefix, "asns": list(dict.fromkeys(filter(None, (asn(x) for x in data["asns"][:100]))))}

    def risk(self, ip: str, key: str) -> dict[str, Any]:
        params = {"key": key, "vpn": 3, "asn": 1, "risk": 1, "tag": 0, "ver": "19-November-2024"}
        value = self.fetch("https://proxycheck.io/v2/" + quote(ip, safe=":") + "?" + urlencode(params))
        # Warning/denied/invalid-key responses are not a clean bill of health.
        data = value.get(ip)
        if value.get("status") != "ok" or not isinstance(data, dict):
            raise QualityError("风险查询失败，请检查密钥和额度。")
        score = data.get("risk")
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100:
            raise QualityError("风险评分缺失或无效。")
        proxy, vpn = boolean(data.get("proxy")), boolean(data.get("vpn"))
        if proxy is None or vpn is None:
            raise QualityError("风险标签缺失或无效。")
        kind = clean(data.get("type"), 64)
        hosting = boolean(data.get("hosting"))
        if hosting is None and kind and kind.lower() in {"hosting", "datacenter", "data center"}:
            hosting = True
        return {"score": score, "proxy": proxy, "vpn": vpn, "hosting": hosting,
                "type": kind, "provider": clean(data.get("provider"))}


class QualityConfig:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.key = ""
        try:
            if path.stat().st_size > 4096 or (os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077):
                raise QualityError("IP 质量配置权限无效。")
            value = json.loads(path.read_text(encoding="utf-8"))
            key = value.get("proxycheck_api_key", "")
            if not isinstance(key, str) or (key and not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", key)):
                raise ValueError()
            self.key = key
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, AttributeError):
            raise QualityError("IP 质量配置无效。") from None

    def configured(self) -> dict[str, bool]:
        with self.lock:
            return {"proxycheck": bool(self.key)}

    def update(self, value: Any) -> bool:
        if (not isinstance(value, dict) or not value or set(value) - {"proxycheck_api_key", "clear"}
                or ("clear" in value and type(value["clear"]) is not bool)):
            raise QualityError("无效的密钥设置。")
        key = value.get("proxycheck_api_key", "")
        if not isinstance(key, str):
            raise QualityError("无效的密钥设置。")
        key = key.strip()
        if key and not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", key):
            raise QualityError("密钥格式无效。")
        if key and value.get("clear"):
            raise QualityError("请选择保存密钥或清除密钥。")
        with self.lock:
            new_key = "" if value.get("clear") else key or self.key
            if self.key == new_key:
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump({"proxycheck_api_key": new_key}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
                self.path.chmod(0o600)
                self.key = new_key
            finally:
                temporary.unlink(missing_ok=True)
            return True


def unavailable_sources() -> dict[str, dict[str, Any]]:
    return {"blacklist": {"status": "not_configured", "message": "尚未接入黑名单数据源，不能据此判断未命中。"},
            "native": {"status": "awaiting_agent", "source": "IPPure", "message": "等待节点采集服务接入 IPPure 本机检测。"}}


class IPQuality:
    def __init__(self, path: Path, config: QualityConfig, *, providers=None):
        self.path = path
        self.config = config
        self.providers = providers or Providers()
        self.lock = threading.RLock()
        self.wake = threading.Event()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connect() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS quality_nodes (
                uuid TEXT PRIMARY KEY, addresses TEXT NOT NULL, result TEXT NOT NULL,
                last_manual TEXT);
                CREATE TABLE IF NOT EXISTS quality_jobs (
                uuid TEXT PRIMARY KEY, addresses TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL, retry_at TEXT);
                CREATE TABLE IF NOT EXISTS quality_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(quality_jobs)")}
            if "retry_at" not in columns:
                db.execute("ALTER TABLE quality_jobs ADD COLUMN retry_at TEXT")
            db.execute("UPDATE quality_jobs SET status='queued' WHERE status='running'")
        path.chmod(0o600)
        self.native = NativeQuality(self.connect, self.lock, public_addresses)

    def connect(self):
        # closing is needed: sqlite's transaction context does not close handles.
        class Connection:
            def __enter__(inner):
                inner.db = sqlite3.connect(self.path, timeout=10)
                return inner.db
            def __exit__(inner, *error):
                try:
                    if error[0] is None:
                        inner.db.commit()
                    else:
                        inner.db.rollback()
                finally:
                    inner.db.close()
        return Connection()

    @staticmethod
    def empty(identifier: str) -> dict[str, Any]:
        return {"uuid": identifier, "status": "queued", "addresses": [], "history": [],
                "checked_at": None, "last_success_at": None}

    def _enqueue_counts(self, nodes: dict[str, dict[str, Any]], now: datetime, *, manual=False, scheduled=False) -> dict[str, int]:
        queued = 0
        with self.lock, self.connect() as db:
            for identifier, node in nodes.items():
                if not NODE_ID.fullmatch(identifier) or not isinstance(node, dict):
                    continue
                addresses = public_addresses(node)
                encoded = json.dumps(addresses)
                row = db.execute("SELECT addresses,result,last_manual FROM quality_nodes WHERE uuid=?", (identifier,)).fetchone()
                changed = row is None or row[0] != encoded
                if row is None:
                    result = self.empty(identifier)
                    db.execute("INSERT INTO quality_nodes VALUES (?,?,?,NULL)", (identifier, encoded, json.dumps(result)))
                elif changed:
                    result = json.loads(row[1])
                    result["history"] = [{"checked_at": iso(now), "message": "节点公网 IP 已变更，等待重新检测。"}] + result.get("history", [])[:29]
                    result.update(status="queued", addresses=[], checked_at=None, last_success_at=None)
                    db.execute("UPDATE quality_nodes SET addresses=?,result=? WHERE uuid=?", (encoded, json.dumps(result), identifier))
                    # Discard a job for the former IP; the worker also checks at commit.
                    db.execute("DELETE FROM quality_jobs WHERE uuid=?", (identifier,))
                if not (changed or scheduled or manual):
                    continue
                if manual and row and row[2] and (now - parsed(row[2])).total_seconds() < MANUAL_COOLDOWN and not changed:
                    continue
                if not addresses:
                    result = self.empty(identifier) if row is None else json.loads(db.execute("SELECT result FROM quality_nodes WHERE uuid=?", (identifier,)).fetchone()[0])
                    result.update(status="no_address", addresses=[], checked_at=iso(now))
                    db.execute("UPDATE quality_nodes SET result=? WHERE uuid=?", (json.dumps(result), identifier))
                    continue
                cursor = db.execute("INSERT OR IGNORE INTO quality_jobs(uuid,addresses,status,created_at) VALUES (?,?,'queued',?)", (identifier, encoded, iso(now)))
                queued += cursor.rowcount
                if manual and cursor.rowcount:
                    db.execute("UPDATE quality_nodes SET last_manual=? WHERE uuid=?", (iso(now), identifier))
        if queued:
            self.wake.set()
        valid_nodes = {key: node for key, node in nodes.items()
                       if isinstance(key, str) and NODE_ID.fullmatch(key) and isinstance(node, dict)}
        native_queued = self.native.enqueue(valid_nodes, now, manual=manual, scheduled=scheduled)
        return {"queued": queued, "native_queued": native_queued}

    def enqueue(self, nodes: dict[str, dict[str, Any]], now: datetime, *, manual=False, scheduled=False) -> int:
        return self._enqueue_counts(nodes, now, manual=manual, scheduled=scheduled)["queued"]

    def enqueue_request(self, nodes: dict[str, dict[str, Any]], now: datetime, *, manual=True) -> dict[str, int]:
        """Return both queue counts for this request without shared mutable state."""
        return self._enqueue_counts(nodes, now, manual=manual)

    def schedule(self, nodes: dict[str, dict[str, Any]], now: datetime) -> int:
        with self.lock, self.connect() as db:
            marker = db.execute("SELECT value FROM quality_meta WHERE key='hour'", ()).fetchone()
            due = marker is None or marker[0] != current_hour(now)
            # enqueue commits before the run marker; a crash can only duplicate an
            # idempotently deduplicated pending job, never skip the whole hour.
            queued = self.enqueue(nodes, now, scheduled=due)
            if due:
                db.execute("INSERT OR REPLACE INTO quality_meta VALUES ('hour',?)", (current_hour(now),))
            visible = set(nodes)
            for identifier, in db.execute("SELECT uuid FROM quality_nodes").fetchall():
                if identifier not in visible:
                    db.execute("DELETE FROM quality_nodes WHERE uuid=?", (identifier,))
                    db.execute("DELETE FROM quality_jobs WHERE uuid=?", (identifier,))
        self.native.retain(set(nodes))
        return queued

    def native_poll(self, identifier: str, node: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        try:
            return self.native.poll(identifier, node, now)
        except NativeQualityError as error:
            raise QualityError(str(error)) from None

    def native_receive(self, identifier: str, node: dict[str, Any], job_id: str,
                       report: dict[str, Any], now: datetime) -> None:
        try:
            self.native.receive(identifier, node, job_id, report, now)
        except NativeTaskError as error:
            raise NativeJobError(str(error)) from None
        except NativeQualityError as error:
            raise QualityError(str(error)) from None

    def source(self, name: str, ip: str, previous: dict[str, Any], now: datetime, key: str) -> dict[str, Any]:
        source_name = {"geo": "ipwho.is", "network": "RIPEstat", "risk": "Proxycheck"}[name]
        if name == "risk" and not key:
            return {"status": "not_configured", "source": source_name, "data": None, "stale": False,
                    "checked_at": iso(now), "last_success_at": None, "message": "尚未配置 Proxycheck API Key。"}
        try:
            data = self.providers.risk(ip, key) if name == "risk" else getattr(self.providers, name)(ip)
            return {"status": "ok", "source": source_name, "data": data, "checked_at": iso(now),
                    "last_success_at": iso(now), "stale": False, "message": ""}
        except Exception:
            # Upstream exceptions can contain the full URL and therefore the key.
            return {"status": "error", "source": source_name, "checked_at": iso(now), "stale": True,
                    "last_success_at": previous.get("last_success_at"), "data": previous.get("data"),
                    "message": "数据源查询失败或额度受限；有旧数据时保留上次结果。"}

    def process_one(self, nodes_getter, now_getter) -> bool:
        with self.lock, self.connect() as db:
            job = db.execute("SELECT uuid,addresses,created_at FROM quality_jobs WHERE status='queued' AND (retry_at IS NULL OR retry_at<=?) ORDER BY created_at,uuid LIMIT 1", (iso(now_getter()),)).fetchone()
            if not job:
                return False
            identifier, encoded, created = job
            db.execute("UPDATE quality_jobs SET status='running' WHERE uuid=?", (identifier,))
            previous_row = db.execute("SELECT result FROM quality_nodes WHERE uuid=?", (identifier,)).fetchone()
            previous = json.loads(previous_row[0]) if previous_row else self.empty(identifier)
        now = now_getter()
        old_addresses = {x["ip"]: x for x in previous.get("addresses", [])}
        addresses = []
        with self.config.lock:
            key = self.config.key
        for ip in json.loads(encoded):
            old = old_addresses.get(ip, {})
            sources = {name: self.source(name, ip, old.get("sources", {}).get(name, {}), now, key)
                       for name in ("geo", "network", "risk")}
            statuses = [source["status"] for source in sources.values()]
            status = "completed" if all(x == "ok" for x in statuses) else "partial" if "ok" in statuses else "error"
            sources.update(unavailable_sources())
            successes = [x["last_success_at"] for x in sources.values() if x.get("last_success_at")]
            addresses.append({"ip": ip, "version": ipaddress.ip_address(ip).version, "status": status,
                              "checked_at": iso(now), "last_success_at": max(successes) if successes else None,
                              "sources": sources})
        # Never attach a lookup for a former address to a changed/deleted node.
        try:
            current = nodes_getter().get(identifier)
        except Exception:
            with self.lock, self.connect() as db:
                db.execute("UPDATE quality_jobs SET status='queued',retry_at=? WHERE uuid=? AND addresses=? AND created_at=?",
                           (iso(now_getter() + timedelta(seconds=60)), identifier, encoded, created))
            return True
        if not isinstance(current, dict) or json.dumps(public_addresses(current)) != encoded:
            with self.lock, self.connect() as db:
                db.execute("DELETE FROM quality_jobs WHERE uuid=? AND addresses=? AND created_at=?", (identifier, encoded, created))
            return True
        now = now_getter()
        statuses = [x["status"] for x in addresses]
        status = "completed" if statuses and all(x == "completed" for x in statuses) else "partial" if any(x in {"completed", "partial"} for x in statuses) else "error"
        successes = [x["last_success_at"] for x in addresses if x.get("last_success_at")]
        result = {"uuid": identifier, "status": status, "addresses": addresses, "checked_at": iso(now),
                  "last_success_at": max(successes) if successes else None, "history": previous.get("history", [])}
        changes = []
        for address in addresses:
            old = old_addresses.get(address["ip"])
            if old:
                for name in ("geo", "network", "risk"):
                    before, after = old.get("sources", {}).get(name, {}), address["sources"][name]
                    if after["status"] == "ok" and before.get("data") is not None and before["data"] != after["data"]:
                        changes.append({"checked_at": iso(now), "ip": address["ip"],
                                        "message": {"geo": "IP 地理或运营商信息发生变化。", "network": "网段或宣告 ASN 发生变化。", "risk": "Proxycheck 风险评分或标签发生变化。"}[name]})
        if not previous.get("checked_at"):
            changes.append({"checked_at": iso(now), "message": "首次 IP 质量检测已完成。"})
        result["history"] = (changes + result["history"])[:30]
        with self.lock, self.connect() as db:
            active = db.execute("SELECT addresses,created_at FROM quality_jobs WHERE uuid=?", (identifier,)).fetchone()
            row = db.execute("SELECT addresses FROM quality_nodes WHERE uuid=?", (identifier,)).fetchone()
            if active == (encoded, created) and row and row[0] == encoded:
                with self.config.lock:
                    if key != self.config.key:
                        # Do not publish a result collected with a replaced key.
                        db.execute("UPDATE quality_jobs SET status='queued',retry_at=NULL WHERE uuid=?", (identifier,))
                        return True
                db.execute("UPDATE quality_nodes SET result=? WHERE uuid=?", (json.dumps(result, ensure_ascii=False), identifier))
                db.execute("DELETE FROM quality_jobs WHERE uuid=?", (identifier,))
        return True

    def status(self, visible: set[str], now: datetime, identifier=None) -> dict[str, Any]:
        result = {}
        with self.lock, self.connect() as db:
            pending = dict(db.execute("SELECT uuid,status FROM quality_jobs"))
            for key in sorted(visible):
                if identifier is not None and key != identifier:
                    continue
                row = db.execute("SELECT result FROM quality_nodes WHERE uuid=?", (key,)).fetchone()
                item = json.loads(row[0]) if row else self.empty(key)
                if key in pending:
                    item["status"] = pending[key]
                for address in item["addresses"]:
                    for name, source in address["sources"].items():
                        if source.get("last_success_at") and (now - parsed(source["last_success_at"])).total_seconds() > STALE_AFTER:
                            source["stale"] = True
                        if name == "risk" and not self.config.configured()["proxycheck"]:
                            source.update(status="not_configured", data=None, last_success_at=None, stale=False,
                                          message="尚未配置 Proxycheck API Key。")
                result[key] = item
        for key, item in result.items():
            native = self.native.sources(key, [address["ip"] for address in item["addresses"]], now)
            for address in item["addresses"]:
                address["sources"]["native"] = native[address["ip"]]
        return {"status": "success", "configured": self.config.configured(), "nodes": result,
                "schedule": {"timezone": "Asia/Shanghai", "interval_seconds": INTERVAL, "next_run_at": next_hour(now)}}

    def loop(self, nodes_getter, clock, stop: threading.Event) -> None:
        next_scan = None
        while not stop.is_set():
            try:
                now = clock()
                if next_scan is None or now >= next_scan or current_hour(now) != current_hour(next_scan - timedelta(seconds=60)):
                    self.schedule(nodes_getter(), now)
                    next_scan = now + timedelta(seconds=60)
                if self.process_one(nodes_getter, clock):
                    continue
            except Exception:
                # Retriable errors remain private and cannot stop route collection.
                pass
            self.wake.wait(1)
            self.wake.clear()
