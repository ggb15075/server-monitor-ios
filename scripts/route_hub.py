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
import html
import hmac
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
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

import detect_routes as routes
from route_jobs import RouteJobs, JobError, ReportGone, ReportNotFound, official_report_url
from ip_quality import IPQuality, QualityConfig, QualityError, NativeJobError, public_addresses


RETURN_DIRECTION = "VPS → 中国大陆（回程）"
FORWARD_DIRECTION = "中国大陆 → VPS（去程）"
ROUTE_PATH = "/api/yunshao/routes"
AGENT_PATH = "/api/clients/v2/rpc"
MAX_REPORT_BODY = 256 * 1024
MAX_NODEQUALITY_BODY = 32 * 1024 * 1024
MAX_NODEQUALITY_REPORT = 24 * 1024 * 1024
MAX_AGENT_BODY = 2 * 1024 * 1024
MAX_RPC_BODY = 16 * 1024 * 1024
MAX_REMARK_BYTES = 256 * 1024
TARGETS = {carrier: target for _, carrier, target in routes.TARGETS}
# The detailed route mode mirrors the four high-signal NetQuality targets.
# Keep this list in the hub as a validation boundary: an agent may only submit
# the fixed destinations issued by the collector, never an arbitrary hostname.
DETAILED_TARGETS = {
    ("电信", "sh-ct-v4.ip.zstaticcdn.com"): {"city": "上海", "hostname": "sh-ct-v4.ip.zstaticcdn.com"},
    ("电信", "bj-ct-v4.ip.zstaticcdn.com"): {"city": "北京", "hostname": "bj-ct-v4.ip.zstaticcdn.com"},
    ("联通", "bj-cu-v4.ip.zstaticcdn.com"): {"city": "北京", "hostname": "bj-cu-v4.ip.zstaticcdn.com"},
    ("移动", "bj-cm-v4.ip.zstaticcdn.com"): {"city": "北京", "hostname": "bj-cm-v4.ip.zstaticcdn.com"},
}
LEGACY_TARGETS = {"电信": "202.96.134.133", "联通": "210.21.196.6", "移动": "211.136.192.6"}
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


def plain_source(value: Any) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or not value.strip()
            or any(ord(char) < 32 or ord(char) == 127 or char in "<>" for char in value)):
        raise InvalidReport("Invalid measurement source.")
    return value.strip()


def hop_text(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise InvalidReport("Invalid hop metadata.")
    return value


def normalize_hops(value: Any, limit: int = 90) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) > limit:
        raise InvalidReport("Invalid hop list.")
    result = []
    previous_ttl = 0
    for hop in value:
        if not isinstance(hop, dict) or set(hop) - {"ttl", "ip", "asn", "organization", "location", "hostname", "rtt_ms", "success"}:
            raise InvalidReport("Invalid hop object.")
        ttl = hop.get("ttl")
        if type(ttl) is not int or not 1 <= ttl <= 64 or ttl < previous_ttl:
            raise InvalidReport("Invalid hop order.")
        previous_ttl = ttl
        if type(hop.get("success")) is not bool:
            raise InvalidReport("Invalid hop response.")
        ip = hop.get("ip")
        address = None
        if ip is not None:
            try:
                address = ipaddress.ip_address(ip)
            except (ValueError, TypeError) as error:
                raise InvalidReport("Invalid hop address.") from error
            if address.version != 4 or str(address) != ip:
                raise InvalidReport("Invalid hop address.")
        asn = hop.get("asn")
        if asn is not None and (not isinstance(asn, str) or routes.normalized_asn(asn) != asn):
            raise InvalidReport("Invalid hop ASN.")
        # Private/responding hops remain visible but do not establish ASN evidence.
        if not hop["success"] or address is None or not address.is_global:
            asn = None
        rtt = hop.get("rtt_ms")
        if rtt is not None and (type(rtt) not in (int, float) or not math.isfinite(rtt) or not 0 <= rtt <= 600000):
            raise InvalidReport("Invalid hop latency.")
        result.append({"ttl": ttl, "ip": ip, "asn": asn,
                       "organization": hop_text(hop.get("organization", "")),
                       "location": hop_text(hop.get("location", "")),
                       "hostname": hop_text(hop.get("hostname", "")),
                       "rtt_ms": rtt, "success": hop["success"]})
    return result


def normalize_return_report(value: Any, now: datetime | None = None) -> dict[str, Any]:
    """Keep a small explicit schema and derive display names from ASN evidence."""
    if not isinstance(value, dict) or set(value) - {
            "schema", "checked_at", "direction", "ip_version", "paths",
            "probe_mode", "protocol", "queries", "packet_size", "collector"}:
        raise InvalidReport("Invalid report object.")
    if type(value.get("schema")) is not int or value["schema"] != 1:
        raise InvalidReport("Unsupported report version.")
    if value.get("direction") != RETURN_DIRECTION or value.get("ip_version") != "IPv4":
        raise InvalidReport("Only measured IPv4 return paths are accepted.")
    checked = timestamp(value.get("checked_at"))
    if abs(((now or utc_now()) - checked).total_seconds()) > 3600:
        raise InvalidReport("The report is outside the one-hour upload window.")
    paths = value.get("paths")
    detailed = value.get("probe_mode") == "detailed"
    if not isinstance(paths, list) or not 1 <= len(paths) <= (4 if detailed else 3):
        raise InvalidReport("Invalid number of paths.")
    metadata: dict[str, Any] = {}
    if "probe_mode" in value:
        if value["probe_mode"] not in {"legacy", "detailed"}:
            raise InvalidReport("Invalid route probe mode.")
        metadata["probe_mode"] = value["probe_mode"]
    if "protocol" in value:
        if value["protocol"] not in {"ICMP", "TCP", "UDP"}:
            raise InvalidReport("Invalid route probe protocol.")
        metadata["protocol"] = value["protocol"]
    if "queries" in value:
        if type(value["queries"]) is not int or not 1 <= value["queries"] <= 32:
            raise InvalidReport("Invalid route probe query count.")
        metadata["queries"] = value["queries"]
    if "packet_size" in value:
        if type(value["packet_size"]) is not int or not 256 <= value["packet_size"] <= 9000:
            raise InvalidReport("Invalid route probe packet size.")
        metadata["packet_size"] = value["packet_size"]
    if detailed and (metadata.get("protocol") != "TCP" or metadata.get("queries") != 8
                     or metadata.get("packet_size") != 1400):
        raise InvalidReport("Detailed route reports must use the reviewed TCP probe profile.")
    if "collector" in value:
        collector = value["collector"]
        # This is provenance supplied by an authenticated node, never evidence
        # of an ASN. Preserve only the complete reviewed module contract. Old
        # workers without this field remain accepted during a rolling upgrade.
        expected = routes.DETAILED_COLLECTOR
        if (not detailed or not isinstance(collector, dict) or set(collector) != set(expected)
                or any(type(collector[key]) is not type(item) or collector[key] != item
                       for key, item in expected.items())):
            raise InvalidReport("Invalid pinned route collector metadata.")
        metadata["collector"] = dict(expected)
    normalized = []
    carriers = set()
    for path in paths:
        if not isinstance(path, dict) or set(path) - {
                "carrier", "target", "label", "evidence", "reached_target", "source", "hops", "error",
                "target_city", "target_hostname", "target_ip", "cn2_evidence", "cn2_classification",
                "evidence_source"}:
            raise InvalidReport("Invalid path object.")
        carrier = path.get("carrier")
        target = path.get("target")
        if not isinstance(carrier, str) or not isinstance(target, str):
            raise InvalidReport("Invalid route carrier or destination.")
        key = (carrier, target)
        if detailed and key not in DETAILED_TARGETS:
            raise InvalidReport("Invalid detailed route destination.")
        if carrier not in TARGETS and key not in DETAILED_TARGETS:
            raise InvalidReport("Invalid or duplicate carrier.")
        if key in DETAILED_TARGETS:
            expected = DETAILED_TARGETS[key]
            if (not isinstance(path.get("target_hostname", target), str)
                    or not isinstance(path.get("target_city", expected["city"]), str)
                    or path.get("target_hostname", target) != expected["hostname"]
                    or path.get("target_city", expected["city"]) != expected["city"]):
                raise InvalidReport("Invalid detailed route destination metadata.")
        elif target not in {TARGETS[carrier], LEGACY_TARGETS[carrier]}:
            raise InvalidReport("Invalid path destination or reachability.")
        if key in carriers or type(path.get("reached_target")) is not bool:
            raise InvalidReport("Invalid path destination or reachability.")
        carriers.add(key)
        target_ip = path.get("target_ip")
        if target_ip is not None:
            try:
                address = ipaddress.ip_address(target_ip)
            except (ValueError, TypeError) as error:
                raise InvalidReport("Invalid route target address.") from error
            if address.version != 4 or not address.is_global:
                raise InvalidReport("Invalid route target address.")
        for field, limit in (("target_city", 32), ("target_hostname", 128)):
            if field in path and (not isinstance(path[field], str) or not path[field].strip()
                                  or len(path[field]) > limit
                                  or any(ord(char) < 32 or ord(char) == 127 for char in path[field])):
                raise InvalidReport("Invalid route destination metadata.")
        evidence = path.get("evidence")
        if not isinstance(evidence, list) or len(evidence) > (240 if detailed else 90):
            raise InvalidReport("Invalid ASN evidence.")
        canonical = []
        for asn in evidence:
            if (not isinstance(asn, str) or not re.fullmatch(r"AS[1-9][0-9]{0,9}", asn)
                    or routes.normalized_asn(asn) != asn):
                raise InvalidReport("Invalid ASN evidence.")
            if not canonical or canonical[-1] != asn:
                canonical.append(asn)
        hops = normalize_hops(path["hops"], 240 if detailed else 90) if "hops" in path else None
        if hops is not None:
            canonical = []
            for hop in hops:
                if hop["asn"] and (not canonical or canonical[-1] != hop["asn"]):
                    canonical.append(hop["asn"])
        # A submitted label/classification cannot establish CN2. Re-derive the
        # ASN, provider-name and address-prefix levels from normalized hops;
        # names and prefixes never become an invented AS4809 observation.
        cn2_evidence, cn2_classification = routes.cn2_evidence(canonical, hops)
        # The uploaded label is never trusted, including old client names.
        item = {"carrier": carrier, "target": target,
                "label": routes.route_label(canonical, cn2_evidence=cn2_evidence), "evidence": canonical,
                "reached_target": path["reached_target"], "cn2_evidence": cn2_evidence,
                "cn2_classification": cn2_classification, "evidence_source": cn2_evidence}
        for field in ("target_city", "target_hostname", "target_ip"):
            if field in path and path[field] is not None:
                item[field] = path[field]
        if "source" in path:
            item["source"] = plain_source(path["source"])
        if hops is not None:
            item["hops"] = hops
            # Hostname targets cannot be compared directly with hop IPs. The
            # collector may provide the resolved target_ip; otherwise retain
            # its explicit reachability flag rather than turning a successful
            # hostname probe into a false negative.
            comparison_target = target_ip or (target if key not in DETAILED_TARGETS else None)
            if comparison_target is not None:
                item["reached_target"] = any(h["success"] and h["ip"] == comparison_target for h in hops)
        if "error" in path:
            item["error"] = hop_text(path["error"])
        normalized.append(item)
    report = {"schema": 1, "checked_at": iso_time(checked), "direction": RETURN_DIRECTION,
              "ip_version": "IPv4", "paths": normalized}
    report.update(metadata)
    return report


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


def nodequality_html(document: dict[str, Any]) -> bytes:
    """Self-contained complete module JSON and logs; never invent a route summary."""
    def text(value): return html.escape(str(value), quote=True)
    def raw(value): return text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))
    report = document["report"]
    sections = []
    for name, value in report["modules"].items():
        state = report.get("module_status", {}).get(name, {})
        sections.append("<section><h2>" + text(name) + "</h2><p>" + text(state.get("status", "available" if value is not None else "missing"))
                        + "</p><pre>" + raw(value) + "</pre></section>")
    for name, value in report["logs"].items():
        sections.append("<section><h2>" + text(name) + "</h2><pre>" + text(value) + "</pre></section>")
    page = "<!doctype html><html lang=zh-CN><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
    page += "<title>NodeQuality 完整检测报告</title><style>:root{color-scheme:light dark}*{box-sizing:border-box}body{margin:0;background:Canvas;color:CanvasText;font:15px/1.6 -apple-system,BlinkMacSystemFont,sans-serif}main{max-width:860px;margin:auto;padding:18px 14px 32px}h1{font-size:24px}h2{font-size:17px}h1,h2,p{overflow-wrap:anywhere}section{border:1px solid #8885;border-radius:14px;margin:14px 0;padding:14px;min-width:0}pre{white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:12px/1.5 ui-monospace,monospace;max-width:100%}.scroll{overflow-x:auto}table{border-collapse:collapse}td,th{padding:6px;border:1px solid #8885}summary{cursor:pointer}</style></head><body><main>"
    page += "<h1>NodeQuality 完整检测报告</h1><p>" + text(document["node"].get("name", document["node"]["uuid"])) + "</p><p>" + text(report.get("checked_at")) + "</p>"
    page += "<p>模块状态按原始产物显示；缺失或无效模块不代表检测成功。</p><p>官方报告：" + text(report["official_report_url"]) + "</p>"
    page += "".join(sections) + "<section><details><summary>查看完整原始报告 JSON</summary><pre>" + raw(report) + "</pre></details></section></main></body></html>"
    return page.encode("utf8")


def report_html(document: dict[str, Any]) -> bytes:
    """Render a self-contained mobile report; all worker text is escaped."""
    if document.get("kind") == "nodequality":
        return nodequality_html(document)
    job = document["job"]
    node = document["node"]
    report = document["report"]
    title = str(node.get("name") or node.get("hostname") or node.get("uuid") or "线路检测报告")
    subtitle = " · ".join(str(value) for value in (report.get("direction"), report.get("ip_version")) if value)
    def text(value: Any) -> str:
        return html.escape(str(value), quote=True)
    def cell(value: Any) -> str:
        return "<td>" + ("—" if value is None or value == "" else text(value)) + "</td>"
    cards = []
    for path in report.get("paths", []):
        if not isinstance(path, dict):
            continue
        evidence = path.get("evidence") if isinstance(path.get("evidence"), list) else []
        rows = []
        hops = path.get("hops") if isinstance(path.get("hops"), list) else []
        for hop in hops:
            if not isinstance(hop, dict):
                continue
            rows.append("<tr>" + "".join(cell(hop.get(key)) for key in
                ("ttl", "ip", "hostname", "asn", "organization", "location", "rtt_ms", "success")) + "</tr>")
        hop_table = ("<div class=scroll><table><thead><tr>" + "".join("<th>" + text(name) + "</th>" for name in
            ("TTL", "IP", "主机名", "ASN", "机构", "地区", "RTT ms", "成功")) +
            "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>") if rows else "<p class=muted>没有逐跳数据。</p>"
        cards.append("<section class=card><h2>" + text(path.get("carrier", "目标")) + "</h2>"
            "<div class=grid><div><b>目标</b><span>" + text(path.get("target")) + "</span></div>"
            "<div><b>城市</b><span>" + text(path.get("target_city")) + "</span></div>"
            "<div><b>线路判定</b><span>" + text(path.get("label")) + "</span></div>"
            "<div><b>到达目标</b><span>" + text("是" if path.get("reached_target") else "否") + "</span></div></div>"
            "<p><b>证据 ASN：</b>" + text(" → ".join(str(item) for item in evidence) if evidence else "未知") + "</p>"
            + ("<p><b>错误：</b>" + text(path.get("error")) + "</p>" if path.get("error") else "") + hop_table + "</section>")
    raw = text(json.dumps(report, ensure_ascii=False, indent=2))
    html_text = "<!doctype html><html lang=zh-CN><head><meta charset=utf-8>"
    html_text += "<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
    html_text += "<title>" + text(title) + "</title><style>"
    html_text += ":root{color-scheme:light dark;--bg:#f5f6fa;--card:#fff;--text:#17181c;--muted:#70747d;--accent:#16a579;--line:#e2e4e9}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}main{max-width:720px;margin:0 auto;padding:calc(18px + env(safe-area-inset-top)) 14px calc(28px + env(safe-area-inset-bottom))}.hero{padding:8px 4px 12px}h1{font-size:24px;line-height:1.2;margin:0 0 5px;word-break:break-word}h2{font-size:17px;margin:0 0 12px}.muted{color:var(--muted)}.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin:12px 0;box-shadow:0 2px 12px #00000008}.status{display:inline-flex;padding:4px 9px;border-radius:999px;background:#dff7ee;color:#087851;font-weight:600;margin:8px 0}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.grid div{background:color-mix(in srgb,var(--bg) 80%,var(--card));border-radius:10px;padding:9px}.grid b,.grid span{display:block}.grid b{font-size:12px;color:var(--muted);font-weight:500}.grid span{margin-top:2px;word-break:break-word}table{border-collapse:collapse;width:100%;font-size:12px;min-width:680px}th,td{text-align:left;border-bottom:1px solid var(--line);padding:7px 8px;vertical-align:top}th{color:var(--muted);font-weight:600;position:sticky;top:0;background:var(--card)}.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px}details summary{cursor:pointer;font-weight:600}.raw{white-space:pre-wrap;word-break:break-word;font:12px/1.45 ui-monospace,SFMono-Regular,Menlo,monospace;max-height:420px;overflow:auto;background:#111827;color:#e5e7eb;border-radius:10px;padding:12px}@media(prefers-color-scheme:dark){:root{--bg:#111318;--card:#1b1e24;--text:#f5f7fb;--muted:#a6acb7;--line:#30343d}}@media(max-width:420px){main{padding-left:12px;padding-right:12px}.grid{grid-template-columns:1fr 1fr}.card{padding:14px}}"
    html_text += "</style></head><body><main><header class=hero><h1>" + text(title) + "</h1><div class=muted>线路检测报告 · " + text(subtitle or "线路检测") + "</div><div class=status>检测完成</div><div class=muted>检测时间：" + text(report.get("checked_at") or job.get("finished_at")) + "<br>报告有效期至：" + text(job.get("report_expires_at")) + "</div></header>"
    html_text += "<section class=card><h2>任务信息</h2><div class=grid><div><b>任务 ID</b><span>" + text(job.get("id")) + "</span></div><div><b>节点 UUID</b><span>" + text(node.get("uuid")) + "</span></div><div><b>方向</b><span>" + text(report.get("direction")) + "</span></div><div><b>IP 版本</b><span>" + text(report.get("ip_version")) + "</span></div></div></section>"
    html_text += "".join(cards) or "<section class=card><p>报告没有可展示的路径数据。</p></section>"
    html_text += "<section class=card><details><summary>查看原始报告 JSON</summary><pre class=raw>" + raw + "</pre></details></section></main></body></html>"
    return html_text.encode("utf-8")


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
                 collector: Any = None, jobs: RouteJobs | None = None,
                 quality: IPQuality | None = None):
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
        self.jobs = jobs or RouteJobs()
        self.quality = quality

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
        if (not isinstance(body, dict) or not {"token", "report"}.issubset(body)
                or set(body) - {"token", "report", "job_id"}):
            raise InvalidReport("Expected an agent token and a report.")
        report = normalize_return_report(body["report"], self.clock())
        with self.write_lock:
            nodes = self.rpc.nodes()
            identifier = self.authenticate(body["token"], nodes)
            if "job_id" in body:
                with self.jobs.completing(body["job_id"], identifier, "return", self.clock(), report=report) as job:
                    if job["status"] != "succeeded":
                        self._write_locked(identifier, report, forward=False, nodes=nodes)
            else:
                self._write_locked(identifier, report, forward=False, nodes=nodes)

    def poll(self, body: Any) -> dict[str, Any]:
        if (not isinstance(body, dict) or set(body) - {"token", "capabilities"} or "token" not in body
                or not isinstance(body.get("capabilities", []), list)
                or len(body.get("capabilities", [])) > 1
                or any(value != "nodequality" for value in body.get("capabilities", []))):
            raise InvalidReport("Expected an agent identity.")
        identifier = self.authenticate(body["token"])
        capabilities = body.get("capabilities", [])
        job = self.jobs.claim("nodequality" if "nodequality" in capabilities else "return", self.clock(), identifier,
                              capabilities=capabilities)
        if job is None and "nodequality" in capabilities:
            job = self.jobs.claim("return", self.clock(), identifier)
        return {"status": "success", "job": {"id": job["id"], "direction": job["direction"]} if job else None}

    def receive_nodequality(self, body: Any) -> None:
        if not isinstance(body, dict) or set(body) != {"token", "job_id", "report"}:
            raise InvalidReport("Expected a fixed NodeQuality task report.")
        identifier = self.authenticate(body["token"])
        report = validate_nodequality_report(body["report"], self.clock())
        # Full reports are private job data. They never replace route public_remark.
        with self.jobs.completing(body["job_id"], identifier, "nodequality", self.clock(), report=report):
            pass

    def heartbeat(self, body: Any) -> dict[str, Any]:
        if (not isinstance(body, dict) or set(body) - {"token", "job_id", "stage", "progress", "direction"}
                or not {"token", "job_id", "stage"}.issubset(body)
                or not isinstance(body.get("stage"), str) or body["stage"] not in {"collecting", "upload_pending"}
                or "progress" in body and body["progress"] is not None
                and (type(body["progress"]) is not int or not 0 <= body["progress"] <= 100)):
            raise InvalidReport("Expected a fixed task heartbeat.")
        if not isinstance(body.get("direction", "return"), str) or body.get("direction", "return") not in {"return", "nodequality"}:
            raise InvalidReport("Invalid fixed task kind.")
        identifier = self.authenticate(body["token"])
        job = self.jobs.heartbeat(body["job_id"], identifier, self.clock(),
                                  stage=body["stage"], progress=body.get("progress"), direction=body.get("direction", "return"))
        return {"status": "success", "job": job}

    def job_result(self, body: Any) -> None:
        if (not isinstance(body, dict) or set(body) - {"token", "job_id", "error", "reason", "direction"}
                or not {"token", "job_id"}.issubset(body)
                or body.get("reason") not in {None, "interrupted"}):
            raise InvalidReport("Expected an agent identity and task.")
        if not isinstance(body.get("direction", "return"), str) or body.get("direction", "return") not in {"return", "nodequality"}:
            raise InvalidReport("Invalid fixed task kind.")
        identifier = self.authenticate(body["token"])
        # A caller's arbitrary diagnostic text may contain credentials: store a
        # fixed public explanation rather than reflecting it into logs or the UI.
        interrupted = body.get("reason") == "interrupted"
        self.jobs.finish(body["job_id"], identifier, body.get("direction", "return"), self.clock(),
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
        direction = body.get("direction", "both")
        if not isinstance(direction, str) or direction not in {"both", "forward", "return", "nodequality"}:
            raise InvalidReport("Invalid route direction.")
        nodes = self.rpc.nodes()
        if "uuid" in body:
            identifier = body["uuid"]
            if not isinstance(identifier, str) or not NODE_ID.fullmatch(identifier) or identifier not in nodes:
                raise InvalidReport("Unknown node.")
            nodes = {identifier: nodes[identifier]}
        directions = ("forward", "return") if direction == "both" else (direction,)
        if body.get("include_nodequality") and "nodequality" not in directions:
            directions = (*directions, "nodequality")
        return self.jobs.enqueue(nodes, directions, self.clock())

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

    def process_forward_job(self) -> bool:
        job = self.jobs.claim("forward", self.clock())
        if job is None:
            return False
        identifier = job["uuid"]
        try:
            node = self.rpc.nodes().get(identifier)
            target = public_ipv4(node.get("ipv4")) if isinstance(node, dict) else None
            if target is None:
                raise JobError("节点缺少可探测的公网 IPv4。")
            path, _, _ = self.collector(self.nexttrace, "国内", target, timeout=150)
            path["source"] = self.source
            report = {"schema": 1, "checked_at": iso_time(self.clock()),
                      "direction": FORWARD_DIRECTION, "ip_version": "IPv4", "paths": [path]}
            with self.write_lock:
                latest = self.rpc.nodes()
                current = latest.get(identifier)
                if not isinstance(current, dict) or public_ipv4(current.get("ipv4")) != target:
                    raise JobError("节点地址已变更，请重新检测。")
                with self.jobs.completing(job["id"], identifier, "forward", self.clock(), report=report) as current_job:
                    if current_job["status"] != "succeeded":
                        self._write_locked(identifier, report, forward=True, nodes=latest)
        except JobError as error:
            self.jobs.finish(job["id"], identifier, "forward", self.clock(), error=str(error))
        except Exception:
            self.jobs.finish(job["id"], identifier, "forward", self.clock(),
                             error="去程采集或保存失败，请重新检测。")
        return True

    def scheduler_loop(self) -> None:
        while not self.stop.is_set():
            try:
                if self.jobs.daily_due(self.clock()):
                    self.jobs.daily(self.rpc.nodes(), self.clock())
            except (HubError, JobError, OSError, sqlite3.Error):
                print("The route schedule could not be updated; it will be retried.", file=sys.stderr)
            # At most a few seconds of dispatch delay at 08:00. The Beijing
            # calendar and run marker are independent of the VPS system timezone.
            self.stop.wait(5)

    def jobs_loop(self) -> None:
        while not self.stop.is_set():
            try:
                if self.process_forward_job():
                    continue
            except (HubError, JobError, OSError, sqlite3.Error):
                print("A route job could not be processed; it will be retried.", file=sys.stderr)
            self.stop.wait(2)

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
            path, _, _ = self.collector(self.nexttrace, "国内", target, timeout=150)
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

    def respond_html(self, code: int, data: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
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
            self.respond(200, {"status": "ok", "version": "1.5.0"})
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
                elif document.get("kind") == "nodequality":
                    self.redirect_official_report(document["report"].get("official_report_url"))
                else:
                    self.respond_html(200, report_html(document))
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
            parts = urlsplit(origin)
            return (parts.scheme in {"http", "https"} and parts.netloc == self.headers.get("Host")
                    and parts.path in {"", "/"} and not parts.query and not parts.fragment)
        return bool(self.headers.get("Authorization")) or site == "same-origin"

    def do_POST(self) -> None:
        request_path = urlsplit(self.path).path
        revoke_match = re.fullmatch(re.escape(ROUTE_PATH) + r"/reports/([A-Za-z0-9_-]+)/revoke", request_path)
        if request_path not in {ROUTE_PATH, AGENT_PATH, ROUTE_PATH + "/poll",
                             ROUTE_PATH + "/run", ROUTE_PATH + "/job-result", ROUTE_PATH + "/heartbeat", ROUTE_PATH + "/nodequality/report",
                             ROUTE_PATH + "/ip-quality/run", ROUTE_PATH + "/ip-quality/config",
                             ROUTE_PATH + "/ip-quality/poll", ROUTE_PATH + "/ip-quality/report"} and not revoke_match:
            self.respond(404, {"status": "error", "message": "Unknown endpoint."})
            return
        limit = (MAX_NODEQUALITY_BODY if request_path == ROUTE_PATH + "/nodequality/report" else
                 MAX_AGENT_BODY if request_path == AGENT_PATH else MAX_REPORT_BODY if request_path == ROUTE_PATH else 8192)
        if (request_path in {ROUTE_PATH + "/run", ROUTE_PATH + "/ip-quality/run", ROUTE_PATH + "/ip-quality/config"}
                or revoke_match) and not self.same_origin():
            self.respond(403, {"status": "error", "message": "请从面板内发起检测。"})
            return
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
            if request_path == AGENT_PATH:
                code, payload = self.server.hub.relay_agent(raw)
                self.respond(code, payload)
            elif request_path == ROUTE_PATH:
                self.server.hub.receive(json_object(raw))
                self.respond(200, {"status": "success"})
            elif request_path == ROUTE_PATH + "/poll":
                self.respond(200, self.server.hub.poll(json_object(raw)))
            elif request_path == ROUTE_PATH + "/nodequality/report":
                self.server.hub.receive_nodequality(json_object(raw))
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
    parser.add_argument("--nexttrace", required=True, help="Official NextTrace executable")
    parser.add_argument("--source", default="国内面板", help="Actual location/name of this forward measurement source")
    parser.add_argument("--cache", type=Path, default=Path("/var/lib/yunshao-route-hub/checked.json"))
    parser.add_argument("--jobs", type=Path, default=Path("/var/lib/yunshao-route-hub/jobs.db"))
    parser.add_argument("--ip-quality-db", type=Path, default=Path("/var/lib/yunshao-route-hub/ip-quality.db"))
    parser.add_argument("--ip-quality-config", type=Path, default=Path("/var/lib/yunshao-route-hub/ip-quality-config.json"))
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
                       nexttrace=arguments.nexttrace, source=arguments.source, cache=CheckedCache(arguments.cache),
                       jobs=RouteJobs(arguments.jobs),
                       quality=IPQuality(arguments.ip_quality_db, QualityConfig(arguments.ip_quality_config)) if not arguments.once else None)
        if arguments.once:
            hub.collect_forward(force=arguments.force)
            return 1 if hub.forward_failures else 0
        server = RouteHTTPServer(("127.0.0.1", arguments.port), hub)
    except (HubError, QualityError, OSError, ValueError):
        print("Cannot initialize the route hub. Check local paths and permissions.", file=sys.stderr)
        return 1
    for name, target in (("route-scheduler", hub.scheduler_loop), ("forward-routes", hub.jobs_loop),
                         ("ip-quality", hub.quality_loop)):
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
