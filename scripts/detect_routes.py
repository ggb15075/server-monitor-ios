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
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit, urlunsplit


TARGETS = (
    ("telecom", "电信", "219.141.140.10"),
    ("unicom", "联通", "202.106.195.68"),
    ("mobile", "移动", "221.179.155.161"),
)

# Names describe the ASN's network family. In particular, AS4809 by itself
# cannot distinguish a commercial CN2 GT service from CN2 GIA.
ROUTE_CATALOG = {
    "AS2914": {"carrier": "NTT", "name": "NTT", "level": "上游"},
    "AS3356": {"carrier": "Lumen / Level3", "name": "Level3", "level": "上游"},
    "AS58807": {"carrier": "中国移动", "name": "CMIN2 / CMI2", "level": "精品"},
    "AS58453": {"carrier": "中国移动", "name": "CMI", "level": "普通"},
    "AS4809": {"carrier": "中国电信", "name": "CN2（GT / GIA）", "level": "精品"},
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


def route_label(evidence: Any) -> str:
    return " + ".join(f"{line['asn']} · {line['carrier']} · {line['name']}"
                      for line in observed_lines(evidence))


def parse_trace(stdout: str, carrier: str, target: str) -> dict[str, Any]:
    """Read the traditional NextTrace 1.7.6 JSON contract conservatively.

    Hops is [][]Hop; Hop.Success and Address.IP are Go-exported keys, while
    Geo.asnumber uses a lower-case JSON tag. Unknown or partial JSON is unknown.
    Exit status is intentionally not used as proof of reaching the destination.
    """
    path: dict[str, Any] = {
        "carrier": carrier,
        "label": "",
        "evidence": [],
        "target": target,
        "reached_target": False,
        "hops": [],
    }
    try:
        target_ip = ipaddress.ip_address(target)
        result = json.loads(stdout)
    except (ValueError, TypeError):
        path["error"] = "NextTrace 未返回完整有效的 JSON 报告"
        return path
    if target_ip.version != 4 or not isinstance(result, dict):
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
        for probe in probes[:3]:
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
            if hop_ip == target_ip:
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
        for measured in samples[:3]:
            path["hops"].append(measured)
            asn = measured["asn"]
            # Only adjacent repetitions collapse; A→B→A remains a visible route.
            if asn and (not path["evidence"] or path["evidence"][-1] != asn):
                path["evidence"].append(asn)
    # An ordinary domestic tail must remain visible alongside premium transit;
    # neither the target carrier nor a priority list is a reason to hide it.
    path["label"] = route_label(path["evidence"])
    return path


def metadata_text(value: Any, limit: int = 120) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(character for character in value
                             if ord(character) >= 32 and ord(character) != 127).split())[:limit]


def trace_command(binary: str, target: str) -> list[str]:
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
                   runner: Any = subprocess.run) -> tuple[dict[str, Any], str, str]:
    try:
        completed = runner(trace_command(binary, target), capture_output=True,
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
    return parse_trace(stdout, carrier, target), stdout, stderr


def collect_report(binary: str, timeout: float = 150, output_root: Path | None = None,
                   runner: Any = subprocess.run) -> dict[str, Any]:
    """Measure the fixed local targets; no remote command/target is accepted."""
    started = datetime.now(timezone.utc)
    output_dir = None
    if output_root:
        output_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        output_dir = output_root / started.strftime("%Y%m%dT%H%M%S.%fZ")
        output_dir.mkdir(mode=0o700)
    paths = []
    for identifier, carrier, target in TARGETS:
        path, raw, diagnostics = collect_target(binary, carrier, target, timeout, runner)
        path["source"] = "VPS 本机 · 北京三网目标"
        paths.append(path)
        if output_dir:
            write_private(output_dir / f"{identifier}.json", raw)
            write_private(output_dir / f"{identifier}.stderr.txt", diagnostics)
    report = {"schema": 1,
              "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
              "direction": "VPS → 中国大陆（回程）", "ip_version": "IPv4", "paths": paths}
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
    for path in paths[:3]:
        if not isinstance(path, dict):
            continue
        lines.extend([f"**{markdown_text(path.get('carrier', '测点'))}**", ""])
        if path.get("source"):
            lines.extend([f"来源：{markdown_text(path['source'])}  "])
        reached = "已到达目标" if path.get("reached_target") is True else "未确认到达目标"
        lines.extend([f"目标：{markdown_text(path.get('target', '未提供'))} · {reached}", ""])
        evidence = path.get("evidence", [])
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
                            arguments.output_dir.expanduser().resolve() if arguments.output_dir else None)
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
