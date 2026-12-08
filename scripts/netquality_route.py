"""Fixed NetQuality nexttrace_route adapter; no download or probe on import.

The vendored upstream function remains unchanged. A narrow timeout executable
keeps its NextTrace process in the worker's process group and records raw stdout
before the upstream function formats it. No upper-level NetQuality ASN rewrite
or full NodeQuality benchmark runs here.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Any

UPSTREAM_COMMIT = "709e7670e9b2c8be7fa6cfbfb1d606c789dd5ad9"
FUNCTION_SHA256 = "4b6c23d606285ec57aa46b3a562f655061a55ae63108b4b21eda467002b42d51"
VENDOR_SHA256 = "5a328631d2b979f4168421140e09630bf92a89f3412021eeee9d5cd1519a3c65"
VENDOR = Path(__file__).resolve().parent / "vendor/netquality/nexttrace_route.sh"
HOSTNAMES = ("sh-ct-v4.ip.zstaticcdn.com", "bj-ct-v4.ip.zstaticcdn.com",
             "bj-cu-v4.ip.zstaticcdn.com", "bj-cm-v4.ip.zstaticcdn.com")
COLLECTOR = {"name": "NetQuality", "module": "nexttrace_route", "upstream_commit": UPSTREAM_COMMIT,
             "function_sha256": FUNCTION_SHA256, "vendor_sha256": VENDOR_SHA256,
             "adapter_version": 1, "asn_policy": "raw_asn_preserved",
             "protocol": "TCP", "port": 80, "queries": 8, "packet_size": 1400,
             "attempt_timeout_seconds": 50, "max_attempts": 10,
             "retry_delay_seconds": 5, "target_timeout_seconds": 600}
KILL_SIGNAL = getattr(signal, "SIGKILL", 9)


def checked_vendor() -> Path:
    if VENDOR.is_symlink() or not VENDOR.is_file() or hashlib.sha256(VENDOR.read_bytes()).hexdigest() != VENDOR_SHA256:
        raise ValueError("The pinned NetQuality route function is absent or changed")
    return VENDOR


def parse_pipe(output: str, carrier: str, hostname: str, *, target_ip: str | None = None,
               city: str | None = None, index: int = 0) -> dict[str, Any]:
    """Parse the upstream function's own table before get_route_mode rewrites it."""
    import detect_routes as routes
    path = {"carrier": carrier, "target": hostname, "target_hostname": hostname,
            "target_city": city or ("上海" if hostname == HOSTNAMES[0] else "北京"),
            "source": "VPS 本机 · NetQuality 官方回程模块", "reached_target": False,
            "evidence": [], "hops": []}
    if target_ip is not None:
        path["target_ip"] = target_ip
    previous_ttl = 0
    for line in output.splitlines():
        # Final empty field and a potentially literal | in the description are
        # handled without treating provider text as another executable field.
        fields = line.split("|", 7)
        if len(fields) != 8 or fields[0] or fields[1] != str(index):
            continue
        try:
            ttl = int(fields[2])
            address = ipaddress.ip_address(fields[4])
        except (ValueError, TypeError):
            continue
        if address.version != 4 or not previous_ttl <= ttl <= 30 or ttl < 1:
            continue
        previous_ttl = ttl
        asn = routes.normalized_asn(fields[5]) if address.is_global else None
        description = routes.metadata_text(" ".join((fields[6], fields[7].removesuffix("|"))))
        rtt = None
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)ms", fields[3].strip())
        if match:
            parsed = float(match.group(1))
            if math.isfinite(parsed) and 0 <= parsed <= 600000:
                rtt = parsed
        measured = {"ttl": ttl, "ip": str(address), "asn": asn,
                    "organization": description if address.is_global else "",
                    "location": "", "hostname": "", "rtt_ms": rtt, "success": True}
        path["hops"].append(measured)
        if asn and (not path["evidence"] or path["evidence"][-1] != asn):
            path["evidence"].append(asn)
        if target_ip is not None and str(address) == target_ip:
            path["reached_target"] = True
        if len(path["hops"]) == 240:
            break
    path["cn2_evidence"], path["cn2_classification"] = routes.cn2_evidence(path["evidence"], path["hops"])
    path["label"] = routes.route_label(path["evidence"], cn2_evidence=path["cn2_evidence"])
    if not path["hops"]:
        path["error"] = "NetQuality 回程模块未返回有效逐跳路由"
    return path


def _private_write(path: Path, content: str) -> None:
    with path.open("x", encoding="utf8") as stream:
        stream.write(content)
    path.chmod(0o600)


def _run(command: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess:
    if os.name != "posix":
        raise OSError("The fixed route adapter requires the existing Linux node")
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, encoding="utf8", errors="replace",
                               env=env, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        # The narrow timeout shim and NextTrace inherit this group. No nested
        # timeout process creates an independent group and survives the limit.
        try:
            os.killpg(process.pid, KILL_SIGNAL)
        except ProcessLookupError:
            pass
        stdout, stderr = process.communicate(timeout=10)
        return subprocess.CompletedProcess(command, -KILL_SIGNAL, stdout,
                                           stderr + "\nNetQuality route module exceeded its execution limit.\n")


def collect_target(binary: str, carrier: str, hostname: str, *, target_ip: str | None,
                   city: str, index: int, output_dir: Path, timeout: float = 600,
                   runner: Any = _run) -> tuple[dict[str, Any], str, str]:
    """Run only one of four fixed targets; persist raw attempts and module output."""
    if hostname not in HOSTNAMES or index not in range(4) or HOSTNAMES[index] != hostname:
        raise ValueError("Unknown fixed NetQuality route target")
    if not 1 <= timeout <= 600:
        raise ValueError("NetQuality route timeout must be between one and 600 seconds")
    destination = target_ip or hostname
    if target_ip is not None:
        address = ipaddress.ip_address(target_ip)
        if address.version != 4 or not address.is_global or str(address) != target_ip:
            raise ValueError("Invalid resolved route destination")
    executable = Path(binary).resolve()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ValueError("An existing executable NextTrace is required")
    vendor = checked_vendor()
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output_dir.is_symlink():
        raise ValueError("Redirected route output directory")
    raw_path = (output_dir / f"{index}.nexttrace.txt").resolve()
    _private_write(raw_path, "")
    with tempfile.TemporaryDirectory(prefix=".netquality-tools-", dir=output_dir) as directory:
        tools = Path(directory)
        tools.chmod(0o700)
        (tools / "nexttrace").symlink_to(executable)
        shim = tools / "timeout"
        shim.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " "
                        + shlex.quote(str(Path(__file__).resolve())) + ' --timeout-shim "$@"\n', encoding="utf8")
        shim.chmod(0o700)
        env = dict(os.environ, PATH=str(tools) + ":/usr/bin:/bin", LC_ALL="C.UTF-8",
                   YUNSHAO_ROUTE_RAW=str(raw_path))
        result = runner(["/bin/bash", str(vendor), destination, "1", str(index), "4"], env, timeout)
    stdout, stderr = str(result.stdout or ""), str(result.stderr or "")
    _private_write(output_dir / f"{index}.netquality.pipe.txt", stdout)
    _private_write(output_dir / f"{index}.netquality.stderr.txt", stderr)
    path = parse_pipe(stdout, carrier, hostname, target_ip=target_ip, city=city, index=index)
    if result.returncode:
        path["error"] = "NetQuality 回程模块执行失败或超时"
    return path, stdout, stderr


def _timeout_shim(arguments: list[str]) -> int:
    """The exact timeout form used by the unmodified vendored function."""
    if (len(arguments) != 13 or arguments[:4] != ["-s", "SIGKILL", "50", "nexttrace"]
            or arguments[4:10] != ["-p", "80", "-q", "8", "-4", "--tcp"]
            or arguments[10:12] != ["--psize", "1400"]):
        return 125
    raw_path = Path(os.environ["YUNSHAO_ROUTE_RAW"])
    command = [shutil.which("nexttrace") or "nexttrace", *arguments[4:]]
    # Inherit the outer process group so its 600-second kill covers all work.
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=None)
    try:
        stdout, _ = process.communicate(timeout=50)
        code = process.returncode
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, _ = process.communicate(timeout=5)
        code = 137
    with raw_path.open("ab") as stream:
        stream.write(stdout)
        stream.write(b"\n")
    sys.stdout.buffer.write(stdout)
    return code


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--timeout-shim":
        raise SystemExit(_timeout_shim(sys.argv[2:]))
    argparse.ArgumentParser(description=__doc__).error("Only the fixed collector may invoke this adapter")
