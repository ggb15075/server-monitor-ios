#!/usr/bin/env python3
"""Loopback route hub: serialize both directions into Komari public remarks.

Only the panel needs an administrator API key. Agent uploads authenticate with
their existing node token, and can update only that node's measured return path.
Forward paths are independent NextTrace measurements made on this panel.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hmac
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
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
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

import detect_routes as routes


RETURN_DIRECTION = "VPS → 中国大陆（回程）"
FORWARD_DIRECTION = "中国大陆 → VPS（去程）"
ROUTE_PATH = "/api/yunshao/routes"
AGENT_PATH = "/api/clients/v2/rpc"
MAX_REPORT_BODY = 32768
MAX_AGENT_BODY = 2 * 1024 * 1024
MAX_RPC_BODY = 4 * 1024 * 1024
MAX_REMARK_BYTES = 65536
TARGETS = {carrier: target for _, carrier, target in routes.TARGETS}
NODE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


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


def plain_source(value: Any) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or not value.strip()
            or any(ord(char) < 32 or ord(char) == 127 or char in "<>" for char in value)):
        raise InvalidReport("Invalid measurement source.")
    return value.strip()


def normalize_return_report(value: Any, now: datetime | None = None) -> dict[str, Any]:
    """Keep a small explicit schema and derive display names from ASN evidence."""
    if not isinstance(value, dict) or set(value) - {
            "schema", "checked_at", "direction", "ip_version", "paths"}:
        raise InvalidReport("Invalid report object.")
    if type(value.get("schema")) is not int or value["schema"] != 1:
        raise InvalidReport("Unsupported report version.")
    if value.get("direction") != RETURN_DIRECTION or value.get("ip_version") != "IPv4":
        raise InvalidReport("Only measured IPv4 return paths are accepted.")
    checked = timestamp(value.get("checked_at"))
    if abs(((now or utc_now()) - checked).total_seconds()) > 3600:
        raise InvalidReport("The report is outside the one-hour upload window.")
    paths = value.get("paths")
    if not isinstance(paths, list) or not 1 <= len(paths) <= 3:
        raise InvalidReport("Invalid number of paths.")
    normalized = []
    carriers = set()
    for path in paths:
        if not isinstance(path, dict) or set(path) - {
                "carrier", "target", "label", "evidence", "reached_target", "source"}:
            raise InvalidReport("Invalid path object.")
        carrier = path.get("carrier")
        if not isinstance(carrier, str) or carrier not in TARGETS or carrier in carriers:
            raise InvalidReport("Invalid or duplicate carrier.")
        if path.get("target") != TARGETS[carrier] or type(path.get("reached_target")) is not bool:
            raise InvalidReport("Invalid path destination or reachability.")
        carriers.add(carrier)
        evidence = path.get("evidence")
        if not isinstance(evidence, list) or len(evidence) > 32:
            raise InvalidReport("Invalid ASN evidence.")
        canonical = []
        for asn in evidence:
            if (not isinstance(asn, str) or not re.fullmatch(r"AS[1-9][0-9]{0,9}", asn)
                    or routes.normalized_asn(asn) != asn or asn in canonical):
                raise InvalidReport("Invalid ASN evidence.")
            canonical.append(asn)
        # The uploaded label is never trusted, including old client names.
        item = {"carrier": carrier, "target": TARGETS[carrier],
                "label": routes.route_label(canonical), "evidence": canonical,
                "reached_target": path["reached_target"]}
        if "source" in path:
            item["source"] = plain_source(path["source"])
        normalized.append(item)
    return {"schema": 1, "checked_at": iso_time(checked), "direction": RETURN_DIRECTION,
            "ip_version": "IPv4", "paths": normalized}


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
                or ("result" not in response and method != "admin:editClient")):
            raise HubError("The panel RPC was rejected.")
        # Komari 1.6.2 omits its nil result on a successful partial client edit.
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


def public_ipv4(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        # Accept a real IPv4 or a valid CIDR interface, never masked placeholders.
        address = ipaddress.ip_interface(value.strip()).ip if "/" in value else ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return (str(address) if address.version == 4 and address.is_global
            and not address.is_multicast and not address.is_reserved else None)


class CheckedCache:
    def __init__(self, path: Path):
        self.path = path
        self.entries: dict[str, dict[str, str]] = {}
        try:
            if path.stat().st_size > 1024 * 1024:
                raise HubError("The forward cache is too large.")
            value = json_object(path.read_bytes())
            if not isinstance(value, dict):
                raise HubError("Invalid forward cache.")
            for key, entry in value.items():
                if (not isinstance(key, str) or not NODE_ID.fullmatch(key) or not isinstance(entry, dict)
                        or public_ipv4(entry.get("target")) is None):
                    raise HubError("Invalid forward cache.")
                timestamp(entry.get("checked_at"))
            self.entries = value
        except FileNotFoundError:
            pass
        except (OSError, InvalidReport) as error:
            raise HubError("Cannot read the forward cache.") from error

    def due(self, identifier: str, target: str, now: datetime) -> bool:
        entry = self.entries.get(identifier)
        if entry is None or entry.get("target") != target:
            return True
        elapsed = (now - timestamp(entry["checked_at"])).total_seconds()
        return elapsed >= 86400 or elapsed < -3600

    def record(self, identifier: str, target: str, now: datetime) -> None:
        updated = dict(self.entries)
        updated[identifier] = {"target": target, "checked_at": iso_time(now)}
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(updated, stream, ensure_ascii=False, separators=(",", ":"))
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            self.path.chmod(0o600)
            self.entries = updated
        except OSError as error:
            raise HubError("Cannot save the forward cache.") from error
        finally:
            temporary.unlink(missing_ok=True)


class RouteHub:
    def __init__(self, rpc: Any, *, database: TokenDatabase | None = None,
                 nexttrace: str = "nexttrace", source: str = "国内面板",
                 cache: CheckedCache | None = None, clock: Any = utc_now,
                 collector: Any = None):
        self.rpc = rpc
        self.database = database
        self.nexttrace = nexttrace
        self.source = plain_source(source)
        self.cache = cache
        self.clock = clock
        self.collector = collector or routes.collect_target
        self.write_lock = threading.RLock()
        self.stop = threading.Event()
        self.forward_failures = 0

    def authenticate(self, token: Any, nodes: dict[str, dict[str, Any]] | None = None) -> str:
        token = valid_token(token)
        if self.database is not None:
            return self.database.authenticate(token)
        if nodes is None:
            nodes = self.rpc.nodes()
        return match_token(token, [(key, node.get("token")) for key, node in nodes.items()])

    def _write_locked(self, identifier: str, report: dict[str, Any], *, forward: bool,
                      nodes: dict[str, dict[str, Any]] | None = None) -> None:
        current = (nodes if nodes is not None else self.rpc.nodes()).get(identifier)
        if not isinstance(current, dict):
            raise HubError("The node no longer exists.")
        remark = current.get("public_remark", "")
        if not isinstance(remark, str) or len(remark.encode("utf-8")) > MAX_REMARK_BYTES:
            raise HubError("Cannot read a valid current public remark.")
        try:
            merged = routes.replace_measurement(remark, report, forward=forward)
        except (ValueError, TypeError) as error:
            raise HubError("Cannot merge the current public remark.") from error
        if not isinstance(merged, str) or len(merged.encode("utf-8")) > MAX_REMARK_BYTES:
            raise HubError("The merged public remark is too large.")
        self.rpc.edit_remark(identifier, merged)

    def receive(self, body: Any) -> None:
        if not isinstance(body, dict) or set(body) != {"token", "report"}:
            raise InvalidReport("Expected an agent token and a report.")
        report = normalize_return_report(body["report"], self.clock())
        with self.write_lock:
            nodes = self.rpc.nodes()
            identifier = self.authenticate(body["token"], nodes)
            self._write_locked(identifier, report, forward=False, nodes=nodes)

    def relay_agent(self, raw: bytes) -> tuple[int, bytes]:
        body = json_object(raw)
        if not isinstance(body, dict):
            return self.rpc.relay(raw)
        params = body.get("params")
        info = params.get("info") if isinstance(params, dict) else None
        remark = info.get("public_remark") if isinstance(info, dict) else None
        if (body.get("method") != "agent.basicInfo" or not isinstance(remark, str)
                or "[yunshao-route-v1]" not in remark):
            return self.rpc.relay(raw)
        if (len(remark.encode("utf-8")) > MAX_REMARK_BYTES
                or remark.count("[yunshao-route-v1]") != 1
                or remark.count("[/yunshao-route-v1]") != 1):
            raise InvalidReport("Invalid legacy route report.")
        document = remark.split("[yunshao-route-v1]", 1)[1].split("[/yunshao-route-v1]", 1)[0]
        report = normalize_return_report(json_object(document.encode("utf-8")), self.clock())
        del info["public_remark"]
        stripped = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self.write_lock:
            nodes = self.rpc.nodes()
            identifier = self.authenticate(body.get("token"), nodes)
            status_code, response = self.rpc.relay(stripped)
            envelope = json_object(response)
            if (status_code != 200 or not isinstance(envelope, dict) or "error" in envelope
                    or envelope.get("id") != body.get("id")
                    or not isinstance(envelope.get("result"), dict)
                    or envelope["result"].get("status") != "success"):
                raise HubError("The local agent request was rejected.")
            # The basic-info RPC may have changed other metadata; read again now.
            self._write_locked(identifier, report, forward=False)
            return status_code, response

    def collect_forward(self, *, force: bool = False) -> int:
        nodes = self.rpc.nodes()
        completed = 0
        self.forward_failures = 0
        for identifier, node in nodes.items():
            if self.stop.is_set():
                break
            target = public_ipv4(node.get("ipv4"))
            if target is None or (not force and self.cache is not None
                                  and not self.cache.due(identifier, target, self.clock())):
                continue
            # Real source->destination measurement, outside the remark writer lock.
            path, _, _ = self.collector(self.nexttrace, "国内测点", target, timeout=150)
            path["source"] = self.source
            report = {"schema": 1, "checked_at": iso_time(self.clock()),
                      "direction": FORWARD_DIRECTION, "ip_version": "IPv4", "paths": [path]}
            try:
                with self.write_lock:
                    latest = self.rpc.nodes()
                    current = latest.get(identifier)
                    # Do not attach the old target's route after a node IP change.
                    if not isinstance(current, dict) or public_ipv4(current.get("ipv4")) != target:
                        continue
                    self._write_locked(identifier, report, forward=True, nodes=latest)
                if self.cache is not None:
                    self.cache.record(identifier, target, self.clock())
                completed += 1
            except HubError:
                self.forward_failures += 1
                print("A forward report could not be saved; it will be retried.", file=sys.stderr)
        return completed

    def forward_loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.collect_forward()
            except HubError:
                print("The forward scan could not read panel nodes; it will be retried.", file=sys.stderr)
            self.stop.wait(300)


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

    def do_GET(self) -> None:
        if self.path == "/health":
            self.respond(200, {"status": "ok"})
        else:
            self.respond(404, {"status": "error", "message": "Unknown endpoint."})

    def do_POST(self) -> None:
        if self.path not in {ROUTE_PATH, AGENT_PATH}:
            self.respond(404, {"status": "error", "message": "Unknown endpoint."})
            return
        limit = MAX_REPORT_BODY if self.path == ROUTE_PATH else MAX_AGENT_BODY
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
            if self.path == AGENT_PATH:
                code, payload = self.server.hub.relay_agent(raw)
                self.respond(code, payload)
            else:
                self.server.hub.receive(json_object(raw))
                self.respond(200, {"status": "success"})
        except Unauthorized:
            self.respond(401, {"status": "error", "message": "Invalid agent identity."})
        except InvalidReport:
            self.respond(400, {"status": "error", "message": "Invalid route report or JSON body."})
        except (HubError, OSError, ValueError, TypeError):
            self.respond(502, {"status": "error", "message": "The route update could not be completed."})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", required=True, type=Path, help="Local mode-0600 JSON containing apiKey")
    parser.add_argument("--database", type=Path, help="Optional read-only Komari database for agent-token verification")
    parser.add_argument("--endpoint", default="http://127.0.0.1:25774", help="Local Komari HTTP origin")
    parser.add_argument("--nexttrace", required=True, help="Official NextTrace executable")
    parser.add_argument("--source", default="国内面板", help="Actual location/name of this forward measurement source")
    parser.add_argument("--cache", type=Path, default=Path("/var/lib/yunshao-route-hub/checked.json"))
    parser.add_argument("--port", type=int, default=25776)
    parser.add_argument("--once", action="store_true", help="Measure forward paths once and exit; respects the daily cache")
    parser.add_argument("--force", action="store_true", help="With --once, remeasure even if the daily cache is current")
    arguments = parser.parse_args()
    if not 1 <= arguments.port <= 65535 or (arguments.force and not arguments.once):
        parser.error("Invalid port or --force without --once")
    if not Path(arguments.nexttrace).is_file():
        parser.error("--nexttrace must name an existing executable")
    try:
        rpc = KomariRPC(arguments.endpoint, arguments.credentials)
        hub = RouteHub(rpc, database=TokenDatabase(arguments.database) if arguments.database else None,
                       nexttrace=arguments.nexttrace, source=arguments.source, cache=CheckedCache(arguments.cache))
        if arguments.once:
            hub.collect_forward(force=arguments.force)
            return 1 if hub.forward_failures else 0
        server = RouteHTTPServer(("127.0.0.1", arguments.port), hub)
    except (HubError, OSError, ValueError):
        print("Cannot initialize the route hub. Check local paths and permissions.", file=sys.stderr)
        return 1
    worker = threading.Thread(target=hub.forward_loop, daemon=True, name="forward-routes")
    worker.start()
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
