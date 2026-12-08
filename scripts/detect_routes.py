#!/usr/bin/env python3
"""Bounded IPv4 return-route measurement using NextTrace 1.7.6.

No administrator credentials are required or read. stdout contains one route
report; diagnostics go to stderr. An optional upload uses only the existing
Agent endpoint and token. The panel's route hub merges this node's return report
with the separately measured forward report and current public remark.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from html import escape
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import netquality_route


TARGETS = (
    ("telecom", "电信", "219.141.140.10"),
    ("unicom", "联通", "202.106.195.68"),
    ("mobile", "移动", "221.179.155.161"),
)

# The detailed profile mirrors the four default NetQuality city/carrier routes.
# Targets remain fixed hostnames (rather than caller-supplied values); each
# hostname resolves locally once so the exact IPv4 destination can be recorded.
DETAILED_TARGETS = (
    {"carrier": "电信", "target": "sh-ct-v4.ip.zstaticcdn.com",
     "city": "上海", "hostname": "sh-ct-v4.ip.zstaticcdn.com"},
    {"carrier": "电信", "target": "bj-ct-v4.ip.zstaticcdn.com",
     "city": "北京", "hostname": "bj-ct-v4.ip.zstaticcdn.com"},
    {"carrier": "联通", "target": "bj-cu-v4.ip.zstaticcdn.com",
     "city": "北京", "hostname": "bj-cu-v4.ip.zstaticcdn.com"},
    {"carrier": "移动", "target": "bj-cm-v4.ip.zstaticcdn.com",
     "city": "北京", "hostname": "bj-cm-v4.ip.zstaticcdn.com"},
)
DETAILED_PROFILE = {"probe_mode": "detailed", "protocol": "TCP",
                    "queries": 8, "packet_size": 1400}
DETAILED_COLLECTOR = netquality_route.COLLECTOR

# Names describe the ASN's network family. In particular, AS4809 by itself
# cannot distinguish a commercial CN2 GT service from CN2 GIA.
ROUTE_CATALOG = {
    "AS2914": {"carrier": "NTT", "name": "NTT", "level": "上游"},
    "AS3356": {"carrier": "Lumen / Level3", "name": "Level3", "level": "上游"},
    "AS58807": {"carrier": "中国移动", "name": "CMIN2 / CMI2", "level": "精品"},
    "AS58453": {"carrier": "中国移动", "name": "CMI", "level": "普通"},
    "AS4809": {"carrier": "中国电信", "name": "CN2", "level": "精品"},
    "AS36678": {"carrier": "中国电信", "name": "CTGNet / CTG", "level": "精品"},
    "AS4134": {"carrier": "中国电信", "name": "ChinaNet（163 骨干网）", "level": "普通"},
    "AS9929": {"carrier": "中国联通", "name": "CUII（A 网）", "level": "精品"},
    "AS10099": {"carrier": "中国联通", "name": "CUG", "level": "精品"},
    "AS4837": {"carrier": "中国联通", "name": "China169（骨干网）", "level": "普通"},
}


def normalized_asn(value: Any) -> str | None:
    """Accept the explicit ASN field, never owner names or free-form hop text."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(?:AS)?([1-9][0-9]{0,9})", value.strip(), re.IGNORECASE)
    if not match or int(match.group(1)) > 4294967295:
        return None
    return "AS" + str(int(match.group(1)))


def observed_lines(evidence: Any) -> list[dict[str, str]]:
    """Map explicit ASN evidence in observation order, keeping every known segment."""
    if not isinstance(evidence, (list, tuple)):
        return []
    lines = []
    previous = None
    for value in evidence:
        asn = normalized_asn(value)
        if asn in ROUTE_CATALOG and previous != asn:
            lines.append({"asn": asn, **ROUTE_CATALOG[asn]})
        previous = asn
    return lines


def route_label(evidence: Any, *, cn2_evidence: str | None = None) -> str:
    labels = [f"{line['asn']} · {line['carrier']} · {line['name']}"
              for line in observed_lines(evidence)]
    if cn2_evidence == "provider_annotation":
        labels.insert(0, "CN2（数据源标注，ASN 未返回）")
    elif cn2_evidence == "address_inferred":
        labels.insert(0, "CN2（地址段推断，ASN 未返回）")
    return " + ".join(labels)


def cn2_evidence(evidence: Any, hops: Any) -> tuple[str, str]:
    """Keep observed ASNs, provider annotations and prefix inference distinct.

    NetQuality's terminal presentation fills AS4809 for 59.43.* addresses.
    Retain its useful CN2 identification without rewriting an absent raw ASN.
    An explicit different ASN on the same hop takes precedence over its name.
    """
    if isinstance(evidence, (list, tuple)) and "AS4809" in evidence:
        return "observed_asn", "observed"
    public = []
    for hop in hops if isinstance(hops, list) else []:
        if not isinstance(hop, dict) or hop.get("success") is not True or hop.get("asn"):
            continue
        try:
            address = ipaddress.ip_address(hop.get("ip"))
        except (ValueError, TypeError):
            continue
        if address.version == 4 and address.is_global:
            public.append((hop, address))
    if any(isinstance(hop.get("organization"), str)
           and re.search(r"(^|[^A-Za-z0-9])CN2(?=$|[^A-Za-z0-9])", hop["organization"], re.IGNORECASE)
           for hop, _ in public):
        return "provider_annotation", "annotated"
    if any(str(address).startswith("59.43.") for _, address in public):
        return "address_inferred", "inferred"
    return "none", "none"


def parse_trace(stdout: str, carrier: str, target: str, *, target_ip: str | None = None,
                target_city: str | None = None, target_hostname: str | None = None,
                probe_mode: str = "legacy", protocol: str = "ICMP",
                queries: int = 2, packet_size: int | None = None) -> dict[str, Any]:
    """Read the traditional NextTrace 1.7.6 JSON contract conservatively.

    Hops is [][]Hop; Hop.Success and Address.IP are Go-exported keys, while
    Geo.asnumber uses a lower-case JSON tag. Unknown or partial JSON is unknown.
    Exit status is intentionally not used as proof of reaching the destination.
    """
    resolved_target = target_ip or target
    path: dict[str, Any] = {
        "carrier": carrier,
        "label": "",
        "evidence": [],
        "target": target,
        "reached_target": False,
        "hops": [],
    }
    if target_city is not None:
        path["target_city"] = target_city
    if target_hostname is not None:
        path["target_hostname"] = target_hostname
    if target_ip is not None:
        path["target_ip"] = target_ip
    try:
        destination_ip = ipaddress.ip_address(resolved_target)
    except (ValueError, TypeError):
        # A detailed hostname may fail DNS resolution transiently. The hop
        # evidence is still useful; only exact destination reachability becomes
        # unknown in that case.
        destination_ip = None
    try:
        result = json.loads(stdout)
    except (ValueError, TypeError):
        path["error"] = "NextTrace 未返回完整有效的 JSON 报告"
        return path
    if destination_ip is not None and destination_ip.version != 4:
        return path
    if not isinstance(result, dict):
        return path
    hops = result.get("Hops")
    if not isinstance(hops, list):
        path["error"] = "NextTrace 报告缺少逐跳数据"
        return path
    for index, probes in enumerate(hops[:30], start=1):
        if not isinstance(probes, list):
            continue
        # Preserve query samples, including timeouts and multiple responders.
        samples = []
        for probe in probes[:max(3, min(8, queries))]:
            if not isinstance(probe, dict):
                continue
            ttl = probe.get("TTL", index)
            if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 64:
                ttl = index
            measured = {"ttl": ttl, "ip": None, "asn": None,
                        "organization": "", "location": "", "hostname": "",
                        "rtt_ms": None, "success": False}
            address = probe.get("Address")
            if not isinstance(address, dict) or probe.get("Success") is not True:
                samples.append(measured)
                continue
            try:
                hop_ip = ipaddress.ip_address(address.get("IP", ""))
            except (ValueError, TypeError):
                samples.append(measured)
                continue
            if hop_ip.version != 4:
                samples.append(measured)
                continue
            measured["ip"] = str(hop_ip)
            measured["success"] = True
            measured["hostname"] = metadata_text(probe.get("Hostname"))
            rtt = probe.get("RTT")
            # Go's time.Duration JSON encoding is nanoseconds, not milliseconds.
            if (isinstance(rtt, (int, float)) and not isinstance(rtt, bool)
                    and 0 <= rtt <= 150_000_000_000 and math.isfinite(rtt)):
                measured["rtt_ms"] = round(rtt / 1_000_000, 3)
            if destination_ip is not None and hop_ip == destination_ip:
                path["reached_target"] = True
            # ASN annotations on RFC1918 or other non-public hops are not proof.
            if not hop_ip.is_global:
                samples.append(measured)
                continue
            geo = probe.get("Geo")
            if not isinstance(geo, dict):
                samples.append(measured)
                continue
            # Reject a provider response explicitly annotated for a different IP.
            geo_ip = geo.get("ip")
            if geo_ip:
                try:
                    if ipaddress.ip_address(geo_ip) != hop_ip:
                        samples.append(measured)
                        continue
                except (ValueError, TypeError):
                    samples.append(measured)
                    continue
            asn = normalized_asn(geo.get("asnumber"))
            measured["asn"] = asn
            measured["organization"] = next((metadata_text(geo.get(key)) for key in
                ("owner", "isp", "whois") if metadata_text(geo.get(key))), "")
            measured["location"] = " ".join(dict.fromkeys(metadata_text(geo.get(key))
                for key in ("country", "prov", "city", "district") if metadata_text(geo.get(key))))[:120]
            if not measured["hostname"]:
                measured["hostname"] = metadata_text(geo.get("domain"))
            samples.append(measured)
        if not samples:
            samples = [{"ttl": index, "ip": None, "asn": None,
                        "organization": "", "location": "", "hostname": "",
                        "rtt_ms": None, "success": False}]
        for measured in samples[:max(1, min(8, queries))]:
            path["hops"].append(measured)
            asn = measured["asn"]
            # Only adjacent repetitions collapse; A→B→A remains a visible route.
            if asn and (not path["evidence"] or path["evidence"][-1] != asn):
                path["evidence"].append(asn)
    # An ordinary domestic tail must remain visible alongside premium transit;
    # neither the target carrier nor a priority list is a reason to hide it.
    path["cn2_evidence"], path["cn2_classification"] = cn2_evidence(path["evidence"], path["hops"])
    path["label"] = route_label(path["evidence"], cn2_evidence=path["cn2_evidence"])
    return path


def metadata_text(value: Any, limit: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(character for character in value
                             if ord(character) >= 32 and ord(character) != 127).split())[:limit]


def trace_command(binary: str, target: str, *, profile: str = "legacy") -> list[str]:
    if profile == "detailed":
        return [
            binary, "--traceroute", "--ipv4", "--tcp", "--port", "80",
            "--json", "--no-rdns", "--queries", "8", "--psize", "1400",
            "--max-attempts", "4", "--max-hops", "30",
            "--parallel-requests", "6", "--timeout", "1500",
            "--data-provider", "NextTrace-API", target,
        ]
    if profile != "legacy":
        raise ValueError("Unknown route probe profile")
    return [
        binary, "--traceroute", "--ipv4", "--json", "--no-rdns",
        "--queries", "2", "--max-attempts", "4", "--max-hops", "30",
        "--parallel-requests", "6", "--timeout", "1500",
        "--data-provider", "NextTrace-API", target,
    ]


def text_output(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def collect_target(binary: str, carrier: str, target: str, timeout: float = 150,
                   runner: Any = subprocess.run, *, profile: str = "legacy",
                   target_ip: str | None = None, target_city: str | None = None,
                   target_hostname: str | None = None) -> tuple[dict[str, Any], str, str]:
    try:
        completed = runner(trace_command(binary, target_ip or target, profile=profile), capture_output=True,
                           text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, check=False)
        stdout = text_output(completed.stdout)
        stderr = text_output(completed.stderr)
        if completed.returncode:
            stderr += f"\nNextTrace exit code: {completed.returncode}\n"
    except subprocess.TimeoutExpired as error:
        # A completed JSON document may have been emitted just before timeout.
        # Truncated output must not be turned into an invented route.
        stdout = text_output(error.stdout)
        stderr = text_output(error.stderr) + f"\nNextTrace timed out after {timeout:g}s.\n"
    except OSError as error:
        stdout = ""
        stderr = f"Cannot run NextTrace: {error}\n"
    detailed = profile == "detailed"
    return parse_trace(stdout, carrier, target, target_ip=target_ip,
                       target_city=target_city, target_hostname=target_hostname,
                       probe_mode=profile, protocol="TCP" if detailed else "ICMP",
                       queries=8 if detailed else 2, packet_size=1400 if detailed else None), stdout, stderr


def collect_report(binary: str, timeout: float = 150, output_root: Path | None = None,
                   runner: Any = subprocess.run, *, profile: str = "legacy",
                   progress_callback: Any = None) -> dict[str, Any]:
    """Measure fixed local targets; no remote command/target is accepted.

    ``legacy`` preserves the original three-IP ICMP contract and its timeout.
    ``detailed`` runs the pinned, unchanged official NetQuality route function
    with a separate 600-second process-group bound for each fixed target.
    """
    started = datetime.now(timezone.utc)
    output_dir = None
    if output_root:
        output_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        output_dir = output_root / started.strftime("%Y%m%dT%H%M%S.%fZ")
        output_dir.mkdir(mode=0o700)
    paths = []
    if progress_callback is not None:
        progress_callback("collecting", 0)
    if profile == "detailed":
        targets = ((str(index), item["carrier"], item["target"], item["city"], item["hostname"])
                   for index, item in enumerate(DETAILED_TARGETS))
    elif profile == "legacy":
        targets = ((identifier, carrier, target, None, None)
                   for identifier, carrier, target in TARGETS)
    else:
        raise ValueError("Unknown route probe profile")
    for identifier, carrier, target, city, hostname in targets:
        target_ip = None
        if hostname:
            try:
                resolved = socket.getaddrinfo(hostname, 80, socket.AF_INET, socket.SOCK_STREAM)
                target_ip = next((item[4][0] for item in resolved if item[4]), None)
            except OSError:
                target_ip = None
        if profile == "detailed":
            # Production workers always supply output_root and retain all raw
            # NextTrace attempts, official pipe output and stderr. A temporary
            # private directory supports callers which only need the report.
            if output_dir is not None:
                path, raw, diagnostics = netquality_route.collect_target(
                    binary, carrier, hostname, target_ip=target_ip, city=city,
                    index=int(identifier), output_dir=output_dir, timeout=600)
            else:
                with tempfile.TemporaryDirectory(prefix="yunshao-netquality-") as temporary:
                    path, raw, diagnostics = netquality_route.collect_target(
                        binary, carrier, hostname, target_ip=target_ip, city=city,
                        index=int(identifier), output_dir=Path(temporary), timeout=600)
        else:
            path, raw, diagnostics = collect_target(binary, carrier, target, timeout, runner,
                                                    profile=profile, target_ip=target_ip,
                                                    target_city=city, target_hostname=hostname)
            path["source"] = "VPS 本机 · 北京三网目标"
        paths.append(path)
        if progress_callback is not None:
            total = len(DETAILED_TARGETS) if profile == "detailed" else len(TARGETS)
            progress_callback("collecting", len(paths) * 100 // total)
        if output_dir and profile == "legacy":
            write_private(output_dir / f"{identifier}.json", raw)
            write_private(output_dir / f"{identifier}.stderr.txt", diagnostics)
    report = {"schema": 1,
              "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
              "direction": "VPS → 中国大陆（回程）", "ip_version": "IPv4", "paths": paths}
    if profile == "detailed":
        report.update(DETAILED_PROFILE)
        report["collector"] = dict(DETAILED_COLLECTOR)
    if output_dir:
        write_private(output_dir / "report.json", json.dumps(report, ensure_ascii=False, separators=(",", ":")) + "\n")
    return report


def write_private(path: Path, content: str) -> None:
    # Raw measurements contain network addresses. New output directories are
    # private, and individual files are never made globally readable by us.
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    path.chmod(0o600)


def agent_endpoint_and_token(config_path: Path) -> tuple[str, str]:
    """Read only the existing node's credentials; never emit them in diagnostics."""
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        endpoint, token = config["endpoint"], config["token"]
        parts = urlsplit(endpoint)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or not isinstance(token, str)
                or not token or len(token) > 4096 or parts.port == 0):
            raise ValueError("invalid agent settings")
        api = urlunsplit((parts.scheme, parts.netloc,
                          parts.path.rstrip("/") + "/api/yunshao/routes", "", ""))
        return api, token
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError("Cannot read a valid endpoint and token from the agent config.") from error


def markdown_text(value: Any, limit: int = 256) -> str:
    """Keep measured metadata as text in Markdown, including table cells."""
    text = escape(str(value)[:limit]).replace("\r", " ").replace("\n", " ")
    for character in "\\`*_{}[]()#!":
        text = text.replace(character, "\\" + character)
    return text.replace("|", "&#124;")


def measurement_time(value: Any) -> str:
    try:
        checked = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if checked.tzinfo is None:
            return markdown_text(value)
        from datetime import timedelta
        return checked.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S（北京时间）")
    except (ValueError, TypeError, OverflowError):
        return markdown_text(value or "未提供")


def render_measurement(report: dict[str, Any] | None, title: str) -> str:
    """Human-readable route evidence, also used by the panel's forward worker."""
    lines = [f"### {markdown_text(title)}", ""]
    if report is None:
        return "\n".join(lines + ["线路未检测", ""])
    lines.extend([f"检测时间：{measurement_time(report.get('checked_at'))}  ",
                  f"{markdown_text(report.get('direction', '方向未提供'))} · "
                  f"{markdown_text(report.get('ip_version', 'IP 协议未提供'))}", ""])
    paths = report.get("paths", [])
    if not isinstance(paths, list) or not paths:
        lines.extend(["无可用路径，无法判断线路。", ""])
    for path in paths[:4 if report.get("probe_mode") == "detailed" else 3]:
        if not isinstance(path, dict):
            continue
        lines.extend([f"**{markdown_text(path.get('carrier', '测点'))}**", ""])
        if path.get("source"):
            lines.extend([f"来源：{markdown_text(path['source'])}  "])
        reached = "已到达目标" if path.get("reached_target") is True else "未确认到达目标"
        lines.extend([f"目标：{markdown_text(path.get('target', '未提供'))} · {reached}", ""])
        evidence = path.get("evidence", [])
        kind, _ = cn2_evidence(evidence, path.get("hops"))
        if kind == "provider_annotation":
            lines.extend(["**CN2（数据源标注，ASN 未返回）**", ""])
        elif kind == "address_inferred":
            lines.extend(["**CN2（地址段推断，ASN 未返回）**", ""])
        catalog = observed_lines(evidence)
        if catalog:
            lines.extend(["| ASN | 运营商 | 线路名称 | 级别 |",
                          "| --- | --- | --- | --- |"])
            for line in catalog:
                lines.append(f"| **{line['asn']}** | {line['carrier']} | **{line['name']}** | {line['level']} |")
        else:
            lines.append("未识别到已收录线路，无法判断。")
        asns = []
        if isinstance(evidence, list):
            asns = [asn for value in evidence[:64] if (asn := normalized_asn(value))]
        lines.extend(["", "可见 ASN：" + (" → ".join(asns) if asns else "未获得有效 ASN"), ""])
        if path.get("error"):
            lines.extend(["检测提示：" + markdown_text(path["error"]), ""])
    lines.extend(["级别表示该 ASN 对应的网络类别；AS4809 归为 CN2，GT / GIA 尚未区分。", ""])
    return "\n".join(lines)


def route_markers(forward: bool = False) -> tuple[str, str]:
    name = "yunshao-forward-v1" if forward else "yunshao-route-v1"
    return f"[{name}]", f"[/{name}]"


def display_markers(forward: bool = False) -> tuple[str, str]:
    name = "yunshao-forward-display-v1" if forward else "yunshao-return-display-v1"
    return f"<!-- {name}:start -->", f"<!-- {name}:end -->"


def render_route_block(report: dict[str, Any] | None, forward: bool = False) -> str:
    """An independently replaceable direction, with machine data folded away."""
    start, end = display_markers(forward)
    title = "去程线路 · 中国大陆 → VPS" if forward else "回程线路 · VPS → 中国大陆"
    content = start + "\n\n" + render_measurement(report, title)
    if report is not None:
        opening, closing = route_markers(forward)
        # These substitutions retain valid JSON while preventing report strings
        # from ending a code fence, details element or versioned data block.
        document = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
        for character, replacement in (("<", "\\u003c"), (">", "\\u003e"),
                                       ("&", "\\u0026"), ("`", "\\u0060"), ("/", "\\/")):
            document = document.replace(character, replacement)
        content += ("\n<details><summary>查看原始检测报告</summary>\n\n```json\n" + opening + "\n"
                    + document + "\n" + closing + "\n```\n\n</details>\n")
    return content + "\n" + end


def extract_measurement(remark: str, forward: bool = False) -> dict[str, Any] | None:
    opening, closing = route_markers(forward)
    if opening not in remark:
        return None
    payload = remark.split(opening, 1)[1].split(closing, 1)
    if len(payload) != 2:
        return None
    try:
        report = json.loads(payload[0])
        return report if isinstance(report, dict) and report.get("schema") == 1 else None
    except (ValueError, TypeError):
        return None


def replace_measurement(remark: str, report: dict[str, Any], forward: bool = False) -> str:
    """Replace this direction only; never reinterpret the other as its reverse."""
    if not isinstance(remark, str) or len(remark.encode("utf-8")) > 262144:
        raise ValueError("The existing public remark is invalid or exceeds 256 KiB.")
    start, end = display_markers(forward)
    opening, closing = route_markers(forward)
    block = render_route_block(report, forward)
    pattern = re.escape(start) + r".*?" + re.escape(end)
    if start in remark or end in remark:
        if remark.count(start) != 1 or remark.count(end) != 1:
            raise ValueError("The saved route display is incomplete; public remark was left unchanged.")
        updated, replaced = re.subn(pattern, lambda _: block, remark, flags=re.DOTALL)
        if replaced != 1:
            raise ValueError("The saved route display markers are out of order; public remark was left unchanged.")
    else:
        # Migrate only the known old detector wrapper, without swallowing a
        # user's surrounding details or the independently saved other direction.
        legacy = (r"<details>\s*<summary>云哨线路检测</summary>\s*" + re.escape(opening)
                  + r".*?" + re.escape(closing) + r"\s*</details>")
        if re.search(legacy, remark, flags=re.DOTALL):
            updated = re.sub(legacy, lambda _: block, remark, flags=re.DOTALL)
        elif opening in remark or closing in remark:
            if remark.count(opening) != 1 or remark.count(closing) != 1:
                raise ValueError("The saved route report is incomplete; public remark was left unchanged.")
            updated, replaced = re.subn(re.escape(opening) + r".*?" + re.escape(closing),
                                       lambda _: block, remark, flags=re.DOTALL)
            if replaced != 1:
                raise ValueError("The saved route report markers are out of order; public remark was left unchanged.")
        else:
            updated = remark.rstrip() + ("\n\n" if remark.strip() else "") + block
    other_start, _ = display_markers(not forward)
    other_opening, _ = route_markers(not forward)
    if other_start not in updated and other_opening not in updated:
        placeholder = render_route_block(None, not forward)
        if forward:
            updated += "\n\n" + placeholder
        else:
            updated = updated.replace(block, placeholder + "\n\n" + block, 1)
    if len(updated.encode("utf-8")) > 262144:
        raise ValueError("The combined public remark exceeds 256 KiB.")
    return updated


def upload_report(report: dict[str, Any], config_path: Path, prefix: str = "",
                  runner: Any = subprocess.run, job_id: str | None = None,
                  status_out: list[int] | None = None) -> bool:
    """Submit to the panel's single writer; no direct basicInfo overwrite fallback.

    prefix remains an accepted argument for existing service invocations. The
    panel always merges its current public remark, so stale local prefixes are
    intentionally not sent or used as the source of saved remarks.
    """
    endpoint, token = agent_endpoint_and_token(config_path)
    payload = {"token": token, "report": report}
    if job_id is not None:
        payload["job_id"] = job_id
    body = json.dumps(payload,
                      ensure_ascii=False, separators=(",", ":"))
    command = ["curl", "--silent", "--show-error", "--request", "POST",
               "--header", "Content-Type: application/json", "--data-binary", "@-",
               "--connect-timeout", "10", "--max-time", "35", "--max-redirs", "0",
               "--proto", "=http,https", "--write-out", "\n%{http_code}"]
    # Prefer a reachable IPv6 endpoint when a domain also has a private A record.
    # Do not follow redirects: a node token must stay at the configured origin.
    for family in (["--ipv6"], []):
        try:
            completed = runner(command + family + [endpoint], input=body, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=40, check=False)
            output = text_output(completed.stdout)
            response_text, separator, status = output.rpartition("\n")
            if separator and status.isdigit() and status_out is not None:
                status_out.append(int(status))
            if separator and status in ("400", "409"):
                return False
            if completed.returncode or not separator or not status.isdigit() or not 200 <= int(status) < 300:
                continue
            response = json.loads(response_text)
            if (isinstance(response, dict) and "error" not in response
                    and response.get("status") == "success"):
                return True
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nexttrace", required=True, help="Path to official NextTrace 1.7.6 binary")
    parser.add_argument("--timeout", type=float, default=150, help="Per-target timeout, 1–150 seconds")
    parser.add_argument("--output-dir", type=Path, help="Save a new private subdirectory containing raw JSON and report")
    parser.add_argument("--agent-config", type=Path,
                        help="Submit to the panel route hub with this node's existing Agent endpoint/token")
    parser.add_argument("--remark-prefix-file", type=Path,
                        help="Legacy service compatibility; current public remarks are preserved by the route hub")
    parser.add_argument("--job-id", help="Panel-issued task ID for an already claimed route job")
    parser.add_argument("--profile", choices=("legacy", "detailed"), default="legacy",
                        help="Route probe profile (detailed uses four fixed TCP-80 city targets)")
    arguments = parser.parse_args()
    if not 1 <= arguments.timeout <= 150:
        parser.error("--timeout must be between 1 and 150 seconds")
    binary = str(Path(arguments.nexttrace).expanduser().resolve())
    if not Path(binary).is_file():
        parser.error("--nexttrace must identify an existing executable file")
    prefix = ""
    if arguments.remark_prefix_file:
        try:
            if arguments.remark_prefix_file.stat().st_size > 32768:
                parser.error("--remark-prefix-file must not exceed 32 KiB")
            prefix = arguments.remark_prefix_file.read_text(encoding="utf-8")
            if "[yunshao-route-v1]" in prefix or "[/yunshao-route-v1]" in prefix:
                parser.error("--remark-prefix-file must contain only your other remark text, without a route block")
        except (OSError, UnicodeError):
            parser.error("Cannot read --remark-prefix-file as UTF-8")
    if arguments.agent_config:
        try:
            agent_endpoint_and_token(arguments.agent_config)
        except ValueError as error:
            parser.error(str(error))

    report = collect_report(binary, arguments.timeout,
                            arguments.output_dir.expanduser().resolve() if arguments.output_dir else None,
                            profile=arguments.profile)
    document = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    print(document)
    if arguments.agent_config:
        try:
            uploaded = upload_report(report, arguments.agent_config, prefix, job_id=arguments.job_id)
        except ValueError:
            uploaded = False
        if not uploaded:
            print("Route report was measured, but the panel route hub upload failed. "
                  "Check /api/yunshao/routes is deployed. No direct remark overwrite was attempted.",
                  file=sys.stderr)
            return 1
        print("Route report accepted by the panel route hub with this node's existing agent identity.", file=sys.stderr)
    # Unknown or unreachable paths are valid measurements, not collector errors.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
