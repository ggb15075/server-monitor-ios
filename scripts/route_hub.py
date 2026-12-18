#!/usr/bin/env python3
"""Loopback hub for NodeQuality, TcpQuality and IP quality.

Keep official report links and private NodeQuality archives readable across upgrades.
No production task starts standalone forward or return measurements.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hmac
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import threading
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, parse_qs
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

from route_jobs import (RouteJobs, JobError, ReportGone, ReportNotFound, official_report_url,
                        WORKER_TASKS, OPTIONAL_TASKS)
from ip_quality import IPQuality, QualityConfig, QualityError, NativeJobError, public_addresses
from traffic_ledger import MAX_STATUS_REPORTS, TrafficLedger


ROUTE_PATH = "/api/yunshao/routes"
AGENT_PATH = "/api/clients/v2/rpc"
MAX_REPORT_BODY = 256 * 1024
MAX_NODEQUALITY_BODY = 32 * 1024 * 1024
MAX_NODEQUALITY_REPORT = 24 * 1024 * 1024
MAX_AGENT_BODY = 2 * 1024 * 1024
MAX_RPC_BODY = 16 * 1024 * 1024
MAX_STATUS_RESPONSE_BYTES = 512 * 1024
NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
REPORT_ID = re.compile(r"[A-Za-z0-9_-]{24,80}\Z")


class HubError(Exception):
    """A generic public error; never include request bodies or credentials."""


class InvalidReport(HubError):
    pass


class Unauthorized(HubError):
    pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or len(value) > 64:
        raise InvalidReport("Invalid measurement time.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise InvalidReport("Invalid measurement time.") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise InvalidReport("Measurement time needs a timezone.")
    return parsed.astimezone(timezone.utc)


def iso_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def json_object(data: bytes) -> Any:
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def no_constant(_: str) -> None:
        raise ValueError("Invalid JSON constant")

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_pairs,
                          parse_constant=no_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise InvalidReport("Invalid JSON body.") from error


def validate_nodequality_report(value: Any, now: datetime) -> dict[str, Any]:
    """Validate the fixed report envelope without projecting or dropping module fields."""
    if (not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 1 or value.get("kind") != "nodequality"
            or not isinstance(value.get("modules"), dict) or not value["modules"]
            or not any(isinstance(module, (dict, list)) for module in value["modules"].values())
            or not isinstance(value.get("logs"), dict)
            or any(not isinstance(name, str) or not isinstance(log, str) for name, log in value["logs"].items())
            or not isinstance(value.get("module_status", {}), dict)
            or any(not isinstance(state, dict) for state in value.get("module_status", {}).values())):
        raise InvalidReport("Invalid NodeQuality report.")
    script = value.get("script")
    if (not isinstance(script, dict) or script.get("url") != "https://run.NodeQuality.com"
            or not isinstance(script.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", script["sha256"])
            or not isinstance(value.get("archive_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", value["archive_sha256"])
            or not isinstance(value.get("upload_response"), str) or not value["upload_response"].strip()):
        raise InvalidReport("Invalid NodeQuality provenance.")
    official = value.get("official_report_url")
    if not isinstance(official, str):
        raise InvalidReport("Missing official NodeQuality report URL.")
    try:
        valid_url = official_report_url(official) is not None
        document = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")
    except (ValueError, TypeError, RecursionError) as error:
        raise InvalidReport("Invalid NodeQuality report encoding.") from error
    if not valid_url or len(document) > MAX_NODEQUALITY_REPORT:
        raise InvalidReport("Invalid or oversized NodeQuality report.")
    checked = timestamp(value.get("checked_at"))
    if not -300 <= (now - checked).total_seconds() <= 3 * 3600:
        raise InvalidReport("NodeQuality report is outside the upload window.")
    return value


def report_document(row: dict[str, Any], visible_node: dict[str, Any]) -> dict[str, Any]:
    try:
        report = json.loads(row["report"])
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise HubError("Stored route report is invalid.") from error
    if not isinstance(report, dict):
        raise HubError("Stored route report is invalid.")
    node = {"uuid": row["uuid"]}
    for key in ("name", "title", "hostname", "ipv4", "ipv6"):
        value = visible_node.get(key)
        if isinstance(value, str) and value.strip():
            node[key] = value.strip()[:256]
    document = {"schema": 1, "job": {"id": row["id"], "uuid": row["uuid"], "direction": row["direction"],
            "status": row["status"], "trigger": row["trigger"], "created_at": row["created_at"],
            "started_at": row["started_at"], "finished_at": row["finished_at"],
            "report_id": row["report_id"], "report_expires_at": row["report_expires_at"]},
            "node": node, "report": report}
    if row["direction"] == "nodequality":
        if report.get("kind") != "nodequality" or report.get("schema") != 1:
            raise HubError("Stored NodeQuality report is invalid.")
        document["kind"] = "nodequality"
    return document


def valid_token(value: Any) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise Unauthorized("Invalid agent identity.")
    return value


def match_token(token: str, candidates: list[tuple[Any, Any]]) -> str:
    supplied = token.encode("utf-8")
    matches = []
    # Do not stop at a matching row or use SQLite string equality for tokens.
    for identifier, stored in candidates:
        candidate = stored.encode("utf-8") if isinstance(stored, str) else b""
        equal = hmac.compare_digest(supplied, candidate)
        if equal and isinstance(identifier, str) and NODE_ID.fullmatch(identifier):
            matches.append(identifier)
    if len(matches) != 1:
        raise Unauthorized("Invalid agent identity.")
    return matches[0]


class TokenDatabase:
    """Read only the clients table; token revocation takes effect immediately."""

    def __init__(self, path: Path):
        self.path = path.resolve()

    def authenticate(self, token: str) -> str:
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
                db.execute("PRAGMA query_only = ON")
                fields = {row[1] for row in db.execute('PRAGMA table_info("clients")')}
                if not {"uuid", "token"}.issubset(fields):
                    raise HubError("Unsupported clients database schema.")
                candidates = db.execute('SELECT "uuid", "token" FROM "clients" LIMIT 10001').fetchall()
                if len(candidates) > 10000:
                    raise HubError("Too many registered clients.")
        except sqlite3.Error as error:
            raise HubError("Cannot verify agent identity.") from error
        return match_token(token, candidates)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request: Any, fp: Any, code: int, message: str,
                         headers: Any, newurl: str) -> None:
        return None


class KomariRPC:
    def __init__(self, endpoint: str, credentials: Path):
        parts = urlsplit(endpoint)
        if (parts.scheme != "http" or parts.hostname not in {"localhost", "127.0.0.1", "::1"}
                or parts.username or parts.password or parts.path not in {"", "/"}
                or parts.query or parts.fragment):
            raise HubError("Komari endpoint must be loopback HTTP without a path.")
        self.endpoint = endpoint.rstrip("/")
        try:
            if os.name != "nt" and stat.S_IMODE(credentials.stat().st_mode) & 0o077:
                raise HubError("The credentials file must have mode 0600.")
            if credentials.stat().st_size > 65536:
                raise ValueError()
            value = json_object(credentials.read_bytes())
            key = value.get("apiKey", value.get("api_key")) if isinstance(value, dict) else None
            if (not isinstance(key, str) or not key or len(key) > 4096
                    or any(ord(char) < 33 or ord(char) > 126 for char in key)):
                raise ValueError()
            self.api_key = key
        except (OSError, ValueError, InvalidReport) as error:
            raise HubError("Cannot read the local API credentials.") from error
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, path: str, body: bytes, *, administrator: bool = False) -> tuple[int, bytes]:
        if path not in {"/api/rpc2", AGENT_PATH}:
            raise HubError("Unsupported local RPC path.")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if administrator:
            headers["Authorization"] = "Bearer " + self.api_key
        request = Request(self.endpoint + path, data=body, headers=headers, method="POST")
        try:
            with self.opener.open(request, timeout=35) as response:
                payload = response.read(MAX_RPC_BODY + 1)
                if len(payload) > MAX_RPC_BODY:
                    raise HubError("Local RPC response is too large.")
                return response.status, payload
        except HTTPError as error:
            # Preserve an agent RPC's own HTTP/JSON rejection. Administrator
            # calls still check the status and envelope before any further edit.
            try:
                payload = error.read(MAX_RPC_BODY + 1)
                if len(payload) > MAX_RPC_BODY:
                    raise HubError("Local RPC response is too large.")
                return error.code, payload
            finally:
                error.close()
        except (OSError, HTTPException, URLError, ValueError) as error:
            raise HubError("The local panel request failed.") from error

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        request_id = "route-hub-" + uuid.uuid4().hex
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method,
                           "params": params or {}}, separators=(",", ":")).encode()
        status_code, data = self.request("/api/rpc2", body, administrator=True)
        response = json_object(data)
        if (status_code != 200 or not isinstance(response, dict) or "error" in response
                or response.get("jsonrpc") != "2.0" or response.get("id") != request_id
                or ("result" not in response and method not in {"admin:editClient", "admin:editSettings"})):
            raise HubError("The panel RPC was rejected.")
        # Komari 1.6.2 omits its nil result on successful client/settings edits.
        # Read methods must still return an explicit result, never a guessed one.
        return response.get("result")

    def nodes(self) -> dict[str, dict[str, Any]]:
        value = self.call("common:getNodes")
        if (not isinstance(value, dict) or len(value) > 10000
                or any(not isinstance(key, str) or not NODE_ID.fullmatch(key)
                       or not isinstance(node, dict) for key, node in value.items())):
            raise HubError("Cannot read current panel nodes.")
        return value

    def edit_remark(self, identifier: str, remark: str) -> None:
        # Partial edit: never resubmit a node snapshot or financial fields.
        self.call("admin:editClient", {"uuid": identifier, "public_remark": remark})

    def relay(self, body: bytes) -> tuple[int, bytes]:
        return self.request(AGENT_PATH, body)

    def caller(self, method: str, headers: Any) -> Any:
        """Ask Komari to authorize the actual caller, never the hub's own key."""
        if method not in {"common:getNodes", "admin:listClients"}:
            raise Unauthorized("Unsupported permission check.")
        request_id = "route-access-" + uuid.uuid4().hex
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": {}}).encode()
        forwarded = {"Content-Type": "application/json", "Accept": "application/json"}
        for name in ("Cookie", "Authorization"):
            value = headers.get(name)
            if value:
                if len(value) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in value):
                    raise Unauthorized("Invalid caller credentials.")
                forwarded[name] = value
        request = Request(self.endpoint + "/api/rpc2", data=body, headers=forwarded, method="POST")
        try:
            with self.opener.open(request, timeout=15) as response:
                data = response.read(MAX_RPC_BODY + 1)
                if len(data) > MAX_RPC_BODY or response.status != 200:
                    raise Unauthorized("Panel access was rejected.")
            envelope = json_object(data)
            if (not isinstance(envelope, dict) or envelope.get("id") != request_id
                    or "error" in envelope or "result" not in envelope):
                raise Unauthorized("Panel access was rejected.")
            return envelope["result"]
        except HTTPError as error:
            error.close()
            raise Unauthorized("Panel access was rejected.") from error
        except (OSError, HTTPException, URLError, InvalidReport) as error:
            raise HubError("Cannot verify panel access.") from error


class RouteHub:
    def __init__(self, rpc: Any, *, database: TokenDatabase | None = None,
                 clock: Any = utc_now, jobs: RouteJobs | None = None,
                 quality: IPQuality | None = None, traffic: TrafficLedger | None = None):
        self.rpc = rpc
        self.database = database
        self.clock = clock
        self.write_lock = threading.RLock()
        self.stop = threading.Event()
        self.jobs = jobs or RouteJobs()
        self.quality = quality
        self.traffic = traffic

    def traffic_record(self, body: Any) -> None:
        if self.traffic is None:
            raise HubError("Metering is offline.")
        if not isinstance(body, dict) or set(body) != {"token", "interface", "rx_bytes", "tx_bytes", "measured_at"}:
            raise InvalidReport("Invalid agent reading.")
        identifier = self.authenticate(body["token"])
        try:
            self.traffic.record(identifier, {k: v for k, v in body.items() if k != "token"},
                                int(self.clock().timestamp()))
        except ValueError as error:
            raise InvalidReport("Invalid reading.") from error

    def traffic_calibrate(self, headers: Any, body: Any) -> None:
        if self.traffic is None:
            raise HubError("Metering is offline.")
        if not isinstance(self.rpc.caller("admin:listClients", headers), list):
            raise Unauthorized("Administrator required.")
        if not isinstance(body, dict) or set(body) != {
                "uuid", "used_bytes", "limit_bytes", "direction", "next_reset", "unit_base", "monthly", "timezone"}:
            raise InvalidReport("Invalid calibration fields.")
        identifier = body["uuid"]
        visible = self.rpc.caller("common:getNodes", headers)
        if (not isinstance(visible, dict) or not isinstance(identifier, str)
                or not NODE_ID.fullmatch(identifier) or identifier not in visible):
            raise Unauthorized("Unknown node.")
        now = int(self.clock().timestamp())
        if (type(body["monthly"]) is not bool or not isinstance(body["timezone"], str)
                or not re.fullmatch(r"[a-zA-Z0-9_+./-]{1,64}", body["timezone"])
                or type(body["next_reset"]) is not int or not now < body["next_reset"] <= now + 370 * 86400):
            raise InvalidReport("Invalid reset settings.")
        try:
            self.traffic.calibrate(identifier, now=now, **{k: v for k, v in body.items() if k != "uuid"})
        except (ValueError, OverflowError, KeyError, TypeError) as error:
            raise InvalidReport("Check usage, reset time and vnStat sample freshness.") from error

    def quality_access(self, headers: Any, *, administrator: bool = False) -> dict[str, Any]:
        if self.quality is None:
            raise HubError("IP quality service is unavailable.")
        if administrator and not isinstance(self.rpc.caller("admin:listClients", headers), list):
            raise Unauthorized("Administrator access is required.")
        visible = self.rpc.caller("common:getNodes", headers)
        if not isinstance(visible, dict):
            raise Unauthorized("Panel access is required.")
        return visible

    def quality_status(self, headers: Any, identifier: str | None) -> dict[str, Any]:
        visible = self.quality_access(headers)
        if identifier is not None and (not NODE_ID.fullmatch(identifier) or identifier not in visible):
            raise Unauthorized("The node is not visible.")
        can_run = False
        try:
            can_run = isinstance(self.rpc.caller("admin:listClients", headers), list)
        except Unauthorized:
            pass
        result = self.quality.status(set(visible), self.clock(), identifier)
        if not can_run:
            # Komari may expose the node while masking one or both IP fields.
            # The hub's own administrator RPC must not undo that redaction.
            for key, item in result["nodes"].items():
                allowed = set(public_addresses(visible[key])) if isinstance(visible[key], dict) else set()
                item["addresses"] = [address for address in item["addresses"] if address.get("ip") in allowed]
                item["history"] = [event for event in item.get("history", []) if event.get("ip") in allowed]
                if not item["addresses"]:
                    item.update(status="no_address", checked_at=None, last_success_at=None,
                                history=[], message="面板未向当前访问者公开可查询的公网地址。")
        result["can_run"] = can_run
        return result

    def quality_run(self, body: Any, headers: Any) -> dict[str, Any]:
        visible = self.quality_access(headers, administrator=True)
        if (not isinstance(body, dict) or set(body) - {"uuid", "all"}
                or ("uuid" in body) == ("all" in body)
                or ("all" in body and body["all"] is not True)):
            raise InvalidReport("Choose a node or all nodes.")
        nodes = self.rpc.nodes()
        nodes = {key: value for key, value in nodes.items() if key in visible}
        if "uuid" in body:
            identifier = body["uuid"]
            if not isinstance(identifier, str) or not NODE_ID.fullmatch(identifier) or identifier not in nodes:
                raise InvalidReport("Unknown node.")
            nodes = {identifier: nodes[identifier]}
        return {"status": "success", **self.quality.enqueue_request(nodes, self.clock(), manual=True)}

    def quality_config(self, headers: Any, body: Any = None) -> dict[str, Any]:
        self.quality_access(headers, administrator=True)
        if body is not None:
            try:
                changed = self.quality.config.update(body)
            except QualityError as error:
                raise InvalidReport("Invalid provider configuration.") from error
            if changed:
                # A newly configured key takes effect without a service restart.
                self.quality.enqueue(self.rpc.nodes(), self.clock(), scheduled=True)
        return {"status": "success", "configured": self.quality.config.configured()}

    def quality_loop(self) -> None:
        if self.quality is not None:
            self.quality.loop(self.rpc.nodes, self.clock, self.stop)

    def quality_native_poll(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or set(body) != {"token"}:
            raise InvalidReport("Expected an agent identity.")
        if self.quality is None:
            raise HubError("IP quality service is unavailable.")
        with self.write_lock:
            nodes = self.rpc.nodes()
            identifier = self.authenticate(body["token"], nodes)
            node = nodes.get(identifier)
            if not isinstance(node, dict):
                raise Unauthorized("The node no longer exists.")
            job = self.quality.native_poll(identifier, node, self.clock())
        return {"status": "success", "job": job}

    def quality_native_report(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or set(body) != {"token", "job_id", "report"}:
            raise InvalidReport("Expected an agent identity, task and report.")
        if self.quality is None:
            raise HubError("IP quality service is unavailable.")
        with self.write_lock:
            nodes = self.rpc.nodes()
            identifier = self.authenticate(body["token"], nodes)
            node = nodes.get(identifier)
            if not isinstance(node, dict):
                raise Unauthorized("The node no longer exists.")
            try:
                self.quality.native_receive(identifier, node, body["job_id"], body["report"], self.clock())
            except NativeJobError as error:
                raise JobError("Node IP quality task is no longer valid.") from error
            except QualityError as error:
                raise InvalidReport("Invalid node IP quality report.") from error
        return {"status": "success"}

    def authenticate(self, token: Any, nodes: dict[str, dict[str, Any]] | None = None) -> str:
        token = valid_token(token)
        if self.database is not None:
            return self.database.authenticate(token)
        if nodes is None:
            nodes = self.rpc.nodes()
        return match_token(token, [(key, node.get("token")) for key, node in nodes.items()])

    def poll(self, body: Any) -> dict[str, Any]:
        if (not isinstance(body, dict) or set(body) - {"token", "capabilities"} or "token" not in body
                or not isinstance(body.get("capabilities", []), list)
                or len(body.get("capabilities", [])) > len(OPTIONAL_TASKS)
                or any(value not in OPTIONAL_TASKS for value in body.get("capabilities", []))
                or len(set(body.get("capabilities", []))) != len(body.get("capabilities", []))):
            raise InvalidReport("Expected an agent identity.")
        identifier = self.authenticate(body["token"])
        capabilities = body.get("capabilities", [])
        job = self.jobs.claim(None, self.clock(), identifier, capabilities=capabilities)
        return {"status": "success", "job": {"id": job["id"], "direction": job["direction"]} if job else None}

    def receive_nodequality(self, body: Any) -> None:
        if not isinstance(body, dict) or set(body) != {"token", "job_id", "report"}:
            raise InvalidReport("Expected a fixed NodeQuality task report.")
        identifier = self.authenticate(body["token"])
        report = validate_nodequality_report(body["report"], self.clock())
        # Full reports are private job data. They never replace route public_remark.
        with self.jobs.completing(body["job_id"], identifier, "nodequality", self.clock(), report=report):
            pass

    def receive_tcpquality(self, body: Any) -> None:
        from tcpquality_report import validate_report
        if not isinstance(body, dict) or set(body) != {"token", "job_id", "report"}:
            raise InvalidReport("Expected a fixed TcpQuality task report.")
        identifier = self.authenticate(body["token"])
        now = self.clock()
        job = self.jobs.verify(body["job_id"], identifier, "tcpquality", now)
        if job["status"] == "succeeded":
            return
        try:
            report = validate_report(body["report"])
        except (TypeError, KeyError, ValueError, OverflowError) as error:
            raise InvalidReport("Invalid TcpQuality measurement.") from error
        checked = timestamp(report["checked_at"])
        if not timestamp(job["started_at"]) - timedelta(minutes=5) <= checked <= now + timedelta(minutes=5):
            raise InvalidReport("Measurement is outside its task window.")
        # Store the result only on the node-bound job, never in public_remark.
        self.jobs.finish(body["job_id"], identifier, "tcpquality", now, report=report)

    def heartbeat(self, body: Any) -> dict[str, Any]:
        if (not isinstance(body, dict) or set(body) - {"token", "job_id", "stage", "progress", "direction"}
                or not {"token", "job_id", "stage"}.issubset(body)
                or not isinstance(body.get("stage"), str) or body["stage"] not in {"collecting", "upload_pending"}
                or "progress" in body and body["progress"] is not None
                and (type(body["progress"]) is not int or not 0 <= body["progress"] <= 100)):
            raise InvalidReport("Expected a fixed task heartbeat.")
        if body.get("direction") not in WORKER_TASKS:
            raise InvalidReport("Invalid fixed task kind.")
        identifier = self.authenticate(body["token"])
        job = self.jobs.heartbeat(body["job_id"], identifier, self.clock(),
                                  stage=body["stage"], progress=body.get("progress"), direction=body.get("direction"))
        return {"status": "success", "job": job}

    def job_result(self, body: Any) -> None:
        if (not isinstance(body, dict) or set(body) - {"token", "job_id", "error", "reason", "direction"}
                or not {"token", "job_id"}.issubset(body)
                or body.get("reason") not in (None, "interrupted")):
            raise InvalidReport("Expected an agent identity and task.")
        if body.get("direction") not in WORKER_TASKS:
            raise InvalidReport("Invalid fixed task kind.")
        identifier = self.authenticate(body["token"])
        # A caller's arbitrary diagnostic text may contain credentials: store a
        # fixed public explanation rather than reflecting it into logs or the UI.
        interrupted = body.get("reason") == "interrupted"
        self.jobs.finish(body["job_id"], identifier, body.get("direction"), self.clock(),
                         error="节点采集进程中断，本任务不会重复探测，请重新检测。" if interrupted else "采集未完成，请检查节点采集服务后重试。",
                         stage="interrupted" if interrupted else None)

    def manual(self, body: Any, headers: Any) -> list[dict[str, Any]]:
        # This is a read-only administrator RPC with the incoming credentials.
        # Successful hub-owned RPCs must never grant callers admin permission.
        allowed = self.rpc.caller("admin:listClients", headers)
        if not isinstance(allowed, list):
            raise Unauthorized("Administrator access is required.")
        if (not isinstance(body, dict) or set(body) - {"uuid", "all", "direction", "include_nodequality"}
                or ("uuid" in body) == ("all" in body)
                or ("all" in body and body["all"] is not True)
                or type(body.get("include_nodequality", False)) is not bool):
            raise InvalidReport("Choose a node or all nodes.")
        direction = body.get("direction")
        # Older Apps bundled a full report with a trace request. Honor the
        # explicit report flag only. A trace-only request must not start work.
        if body.get("include_nodequality") and direction in (None, "both", "forward", "return"):
            direction = "nodequality"
        if direction not in OPTIONAL_TASKS or (direction == "tcpquality" and body.get("include_nodequality")):
            raise InvalidReport("Choose a supported quality task.")
        nodes = self.rpc.nodes()
        if "uuid" in body:
            identifier = body["uuid"]
            if not isinstance(identifier, str) or not NODE_ID.fullmatch(identifier) or identifier not in nodes:
                raise InvalidReport("Unknown node.")
            nodes = {identifier: nodes[identifier]}
        return self.jobs.enqueue(nodes, (direction,), self.clock())

    def status(self, headers: Any, identifier: str | None) -> dict[str, Any]:
        visible = self.rpc.caller("common:getNodes", headers)
        if not isinstance(visible, dict):
            raise Unauthorized("Panel access is required.")
        if identifier is not None and (not NODE_ID.fullmatch(identifier) or identifier not in visible):
            raise Unauthorized("The node is not visible.")
        can_run = False
        try:
            can_run = isinstance(self.rpc.caller("admin:listClients", headers), list)
        except Unauthorized:
            pass
        result = self.jobs.status(self.clock(), set(visible), identifier)
        result.update({"status": "success", "can_run": can_run})
        # Billing information is only visible to a panel administrator, scoped to this request.
        if can_run and self.traffic is not None:
            try:
                traffic_nodes = {identifier} if identifier is not None else set(visible)
                result["traffic_reports"] = self.traffic.reports(
                    traffic_nodes, int(self.clock().timestamp()))
                if identifier is None and len(traffic_nodes) > MAX_STATUS_REPORTS:
                    result["traffic_reports_truncated"] = True
            except (sqlite3.Error, OSError, ValueError):
                # An unavailable usage database must not disable unrelated network reports.
                result["traffic_reports"] = None
        return result

    def route_report(self, report_id: str, headers: Any) -> dict[str, Any]:
        if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
            raise ReportNotFound()
        visible = self.rpc.caller("common:getNodes", headers)
        if not isinstance(visible, dict):
            raise Unauthorized("Panel access is required.")
        row = self.jobs.report(report_id, self.clock(), set(visible))
        node = visible.get(row["uuid"])
        if not isinstance(node, dict):
            raise ReportNotFound()
        return report_document(row, node)

    def revoke_route_report(self, report_id: str, headers: Any) -> None:
        if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id):
            raise ReportNotFound()
        allowed = self.rpc.caller("admin:listClients", headers)
        if not isinstance(allowed, list):
            raise Unauthorized("Administrator access is required.")
        visible = self.rpc.caller("common:getNodes", headers)
        if not isinstance(visible, dict):
            raise Unauthorized("Panel access is required.")
        self.jobs.revoke_report(report_id, self.clock(), set(visible))

    def scheduler_loop(self) -> None:
        while not self.stop.is_set():
            try:
                now = self.clock()
                full_report_due = self.jobs.daily_due(now)
                tcp_due = self.jobs.tcpquality_due(now)
                if full_report_due or tcp_due:
                    nodes = self.rpc.nodes()
                    if full_report_due:
                        self.jobs.daily(nodes, now)
                    if tcp_due:
                        self.jobs.run_tcpquality_slot(nodes, now)
            except (HubError, JobError, OSError, sqlite3.Error):
                print("The route schedule could not be updated; it will be retried.", file=sys.stderr)
            # At most a few seconds of dispatch delay at 08:00. The Beijing
            # calendar and run marker are independent of the VPS system timezone.
            self.stop.wait(5)

    def relay_agent(self, raw: bytes) -> tuple[int, bytes]:
        # A pre-upgrade timer may still include a stale public_remark. Relay
        # ordinary metrics unchanged, but never let it overwrite user notes.
        body = json_object(raw)
        if isinstance(body, dict) and body.get("method") == "agent.basicInfo":
            params = body.get("params")
            info = params.get("info") if isinstance(params, dict) else None
            remark = info.get("public_remark") if isinstance(info, dict) else None
            if isinstance(remark, str) and any(marker in remark for marker in
                                               ("[yunshao-route-v1]", "[yunshao-forward-v1]")):
                del info["public_remark"]
                raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf8")
        return self.rpc.relay(raw)


class RouteHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], hub: RouteHub):
        if address[0] != "127.0.0.1":
            raise HubError("The route hub must bind to 127.0.0.1.")
        self.hub = hub
        super().__init__(address, RouteHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The default traceback can contain request data from exception messages.
        pass


class RouteHandler(BaseHTTPRequestHandler):
    server_version = "YunShaoRouteHub"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(40)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def respond(self, code: int, payload: bytes | dict[str, Any]) -> None:
        data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                if isinstance(payload, dict) else payload)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def redirect_official_report(self, value: Any) -> None:
        destination = official_report_url(value)
        if destination is None:
            raise HubError("Stored official report URL is invalid.")
        self.send_response(302)
        self.send_header("Location", destination)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path == "/health":
            self.respond(200, {"status": "ok", "version": "1.7.0"})
            return
        parts = urlsplit(self.path)
        report_match = re.fullmatch(re.escape(ROUTE_PATH) + r"/reports/([A-Za-z0-9_-]+)(/data)?", parts.path)
        if report_match:
            if parts.query:
                self.respond(400, {"status": "error", "message": "Invalid report request."})
                return
            try:
                document = self.server.hub.route_report(report_match.group(1), self.headers)
                if report_match.group(2):
                    self.respond(200, {"status": "success", "report": document})
                else:
                    self.redirect_official_report(document["report"].get("official_report_url"))
            except Unauthorized:
                self.respond(401, {"status": "error", "message": "请登录面板后查看检测报告。"})
            except ReportGone:
                self.respond(410, {"status": "error", "message": "检测报告已过期或已撤销，请刷新状态后重新打开。"})
            except ReportNotFound:
                self.respond(404, {"status": "error", "message": "检测报告不存在或当前账号不可见。"})
            except (HubError, OSError, sqlite3.Error, ValueError, TypeError):
                self.respond(502, {"status": "error", "message": "暂时无法读取检测报告。"})
            return
        quality_path = ROUTE_PATH + "/ip-quality"
        if parts.path not in {ROUTE_PATH + "/status", quality_path, quality_path + "/config"}:
            self.respond(404, {"status": "error", "message": "Unknown endpoint."})
            return
        try:
            params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=2)
            if set(params) - {"uuid"} or ("uuid" in params and len(params["uuid"]) != 1):
                raise InvalidReport("Invalid status request.")
            identifier = params.get("uuid", [None])[0]
            if identifier is not None and (not isinstance(identifier, str) or len(identifier) > 128):
                raise InvalidReport("Invalid node.")
            if parts.path == quality_path + "/config":
                if params:
                    raise InvalidReport("Invalid configuration request.")
                result = self.server.hub.quality_config(self.headers)
            elif parts.path == quality_path:
                result = self.server.hub.quality_status(self.headers, identifier)
            else:
                result = self.server.hub.status(self.headers, identifier)
            if (parts.path == ROUTE_PATH + "/status"
                    and len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                    > MAX_STATUS_RESPONSE_BYTES):
                self.respond(502, {"status": "error", "message": "Status response is too large."})
                return
            self.respond(200, result)
        except Unauthorized:
            self.respond(401, {"status": "error", "message": "请登录面板后查看检测状态。"})
        except (InvalidReport, ValueError):
            self.respond(400, {"status": "error", "message": "无效状态查询。"})
        except (HubError, QualityError, OSError, sqlite3.Error):
            self.respond(502, {"status": "error", "message": "暂时无法读取检测状态。"})

    def same_origin(self) -> bool:
        # Native API clients use Bearer and have no ambient browser cookies.
        # Browser POSTs must originate at this panel; prevent cross-site task
        # creation using an administrator's existing login session.
        site = self.headers.get("Sec-Fetch-Site", "")
        if site and site not in {"same-origin", "none"}:
            return False
        origin = self.headers.get("Origin")
        if origin:
            try:
                parts = urlsplit(origin)
            except ValueError:
                return False
            return (parts.scheme in {"http", "https"} and parts.netloc == self.headers.get("Host")
                    and parts.path in {"", "/"} and not parts.query and not parts.fragment)
        return bool(self.headers.get("Authorization")) or site == "same-origin"

    def do_POST(self) -> None:
        request_path = urlsplit(self.path).path
        revoke_match = re.fullmatch(re.escape(ROUTE_PATH) + r"/reports/([A-Za-z0-9_-]+)/revoke", request_path)
        if request_path not in {ROUTE_PATH, AGENT_PATH, ROUTE_PATH + "/poll",
                             ROUTE_PATH + "/traffic/report", ROUTE_PATH + "/traffic/calibrate",
                             ROUTE_PATH + "/run", ROUTE_PATH + "/job-result", ROUTE_PATH + "/heartbeat", ROUTE_PATH + "/nodequality/report",
                             ROUTE_PATH + "/tcpquality/report", ROUTE_PATH + "/ip-quality/run", ROUTE_PATH + "/ip-quality/config",
                             ROUTE_PATH + "/ip-quality/poll", ROUTE_PATH + "/ip-quality/report"} and not revoke_match:
            self.respond(404, {"status": "error", "message": "Unknown endpoint."})
            return
        limit = (MAX_NODEQUALITY_BODY if request_path == ROUTE_PATH + "/nodequality/report" else
                 MAX_AGENT_BODY if request_path == AGENT_PATH else
                 MAX_REPORT_BODY if request_path in {ROUTE_PATH, ROUTE_PATH + "/tcpquality/report"} else 8192)
        if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            self.respond(411, {"status": "error", "message": "A content length is required."})
            return
        length_text = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,10}", length_text):
            self.respond(400, {"status": "error", "message": "Invalid content length."})
            return
        length = int(length_text)
        if not 0 < length <= limit:
            self.respond(413, {"status": "error", "message": "Request body is too large or empty."})
            return
        if self.headers.get_content_type() != "application/json":
            self.respond(415, {"status": "error", "message": "Expected JSON."})
            return
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise InvalidReport("Incomplete request body.")
            # Consume the bounded request first. Closing a socket with unread
            # POST data can replace the 403 with a reset on Windows.
            if (request_path in {ROUTE_PATH + "/run", ROUTE_PATH + "/ip-quality/run", ROUTE_PATH + "/ip-quality/config",
                                ROUTE_PATH + "/traffic/calibrate"}
                    or revoke_match) and not self.same_origin():
                self.respond(403, {"status": "error", "message": "请从面板内发起检测。"})
                return
            if request_path == AGENT_PATH:
                code, payload = self.server.hub.relay_agent(raw)
                self.respond(code, payload)
            elif request_path == ROUTE_PATH:
                # A definite rejection lets pre-upgrade workers clear saved uploads.
                self.respond(400, {"status": "error", "message": "独立线路实测已停用。"})
            elif request_path == ROUTE_PATH + "/poll":
                self.respond(200, self.server.hub.poll(json_object(raw)))
            elif request_path == ROUTE_PATH + "/traffic/report":
                self.server.hub.traffic_record(json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/traffic/calibrate":
                self.server.hub.traffic_calibrate(self.headers, json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/nodequality/report":
                self.server.hub.receive_nodequality(json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/tcpquality/report":
                self.server.hub.receive_tcpquality(json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/heartbeat":
                self.respond(200, self.server.hub.heartbeat(json_object(raw)))
            elif request_path == ROUTE_PATH + "/job-result":
                self.server.hub.job_result(json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/ip-quality/run":
                self.respond(202, self.server.hub.quality_run(json_object(raw), self.headers))
            elif request_path == ROUTE_PATH + "/ip-quality/config":
                self.respond(200, self.server.hub.quality_config(self.headers, json_object(raw)))
            elif request_path == ROUTE_PATH + "/ip-quality/poll":
                self.respond(200, self.server.hub.quality_native_poll(json_object(raw)))
            elif request_path == ROUTE_PATH + "/ip-quality/report":
                self.respond(200, self.server.hub.quality_native_report(json_object(raw)))
            elif revoke_match:
                body = json_object(raw)
                if body != {}:
                    raise InvalidReport("Expected an empty revoke request.")
                self.server.hub.revoke_route_report(revoke_match.group(1), self.headers)
                self.respond(200, {"status": "success"})
            else:
                jobs = self.server.hub.manual(json_object(raw), self.headers)
                self.respond(202, {"status": "success", "jobs": jobs})
        except Unauthorized:
            self.respond(401, {"status": "error", "message": "需要有效身份；手动检测请使用管理员登录。"})
        except ReportNotFound:
            self.respond(404, {"status": "error", "message": "检测报告不存在或当前账号不可见。"})
        except JobError:
            self.respond(409, {"status": "error", "message": "任务已失效，请重新检测。"})
        except InvalidReport:
            self.respond(400, {"status": "error", "message": "Invalid route report or JSON body."})
        except (HubError, QualityError, OSError, ValueError, TypeError, sqlite3.Error):
            self.respond(502, {"status": "error", "message": "The route update could not be completed."})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", required=True, type=Path, help="Local mode-0600 JSON containing apiKey")
    parser.add_argument("--database", type=Path, help="Optional read-only Komari database for agent-token verification")
    parser.add_argument("--endpoint", default="http://127.0.0.1:25774", help="Local Komari HTTP origin")
    # Parse flags from old service units, but no longer start any route scanner.
    for name in ("--nexttrace", "--source", "--cache"):
        parser.add_argument(name, help=argparse.SUPPRESS)
    parser.add_argument("--jobs", type=Path, default=Path("/var/lib/yunshao-route-hub/jobs.db"))
    parser.add_argument("--traffic-db", type=Path, default=Path("/var/lib/yunshao-route-hub/traffic.db"))
    parser.add_argument("--ip-quality-db", type=Path, default=Path("/var/lib/yunshao-route-hub/ip-quality.db"))
    parser.add_argument("--ip-quality-config", type=Path, default=Path("/var/lib/yunshao-route-hub/ip-quality-config.json"))
    parser.add_argument("--port", type=int, default=25776)
    arguments = parser.parse_args()
    if not 1 <= arguments.port <= 65535:
        parser.error("Invalid port")
    try:
        rpc = KomariRPC(arguments.endpoint, arguments.credentials)
        hub = RouteHub(rpc, database=TokenDatabase(arguments.database) if arguments.database else None,
                       jobs=RouteJobs(arguments.jobs),
                       traffic=TrafficLedger(arguments.traffic_db),
                       quality=IPQuality(arguments.ip_quality_db, QualityConfig(arguments.ip_quality_config)))
        server = RouteHTTPServer(("127.0.0.1", arguments.port), hub)
    except (HubError, QualityError, OSError, ValueError):
        print("Cannot initialize the route hub. Check local paths and permissions.", file=sys.stderr)
        return 1
    for name, target in (("quality-scheduler", hub.scheduler_loop), ("ip-quality", hub.quality_loop)):
        threading.Thread(target=target, daemon=True, name=name).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
