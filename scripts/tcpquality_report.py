"""Fixed TcpQuality IPv4 large-packet collector and shared report validator.

Only the pinned upstream core runs, in a job-private directory. No panel
credentials, target list, caller arguments or executable paths enter its API.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile


COMMIT = "fb421a605f3e9490c49bffdf7048486c88452625"
CORE_URL = f"https://raw.githubusercontent.com/ibsgss/TcpQuality/{COMMIT}/runTcpQuality-core.sh"
CORE_SHA256 = "decede03416f247e967e72918e8403f094db6257848d23a785881e1783171904"
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
PROVINCES = ("河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 广东 海南 "
             "四川 贵州 云南 陕西 甘肃 青海 内蒙古 广西 西藏 宁夏 新疆 北京 天津 上海 重庆").split()
CARRIERS = ("电信", "联通", "移动")
FIELDS = {"province", "carrier", "status", "route", "loss_pct", "rtt_ms", "sent", "received"}
CSV_HEADER = "网络,IP版本,省份,运营商,域名,IP,状态,发送,收到,丢包率(%),平均延迟ms,线路".split(",")
ROUTE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*(?:(?:->|→)[A-Za-z0-9][A-Za-z0-9._+-]*)*")


def _number(value, ceiling):
    return type(value) in (int, float) and 0 <= value <= ceiling and math.isfinite(value)


def validate_report(report: dict) -> dict:
    """Validate the public, address-free subset on both sides of the wire."""
    if not isinstance(report, dict) or set(report) != {"checked_at", "rows"}:
        raise ValueError("Invalid TcpQuality report")
    stamp, rows = report["checked_at"], report["rows"]
    if not isinstance(stamp, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", stamp):
        raise ValueError("Invalid TcpQuality timestamp")
    datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if not isinstance(rows, list) or not 1 <= len(rows) <= len(PROVINCES) * len(CARRIERS):
        raise ValueError("Invalid TcpQuality row count")
    seen = set()
    measured = False
    for row in rows:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError("Invalid TcpQuality fields")
        province, carrier = row["province"], row["carrier"]
        if province not in PROVINCES or carrier not in CARRIERS or (province, carrier) in seen:
            raise ValueError("Invalid or duplicate TcpQuality node")
        seen.add((province, carrier))
        sent, received, loss, delay = (row[key] for key in ("sent", "received", "loss_pct", "rtt_ms"))
        if type(sent) is not int or type(received) is not int or not 0 <= received <= sent <= 1200:
            raise ValueError("Invalid TcpQuality counters")
        route = row["route"]
        if route is not None and (not isinstance(route, str) or len(route) > 48 or not ROUTE.fullmatch(route)):
            raise ValueError("Invalid TcpQuality route")
        if row["status"] in ("failed", "skipped"):
            if sent or received or loss is not None or delay is not None or route is not None:
                raise ValueError("Failed or skipped probe has measurements")
            continue
        if (row["status"] != "ok" or not sent or not _number(loss, 100)
                or abs(loss - (sent - received) * 100 / sent) > 0.011
                or (not received and delay is not None)
                or (received and not _number(delay, 60000))):
            raise ValueError("Inconsistent TcpQuality measurement")
        measured = True
    if not measured:
        raise ValueError("No usable TcpQuality probes")
    return report


def _empty(province, carrier, status="skipped"):
    return dict(province=province, carrier=carrier, status=status, sent=0, received=0,
                route=None, rtt_ms=None, loss_pct=None)


def parse_csv(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 256 * 1024:
        raise ValueError("Invalid TcpQuality output file")
    cells = {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            # The official header includes extra speed-test columns. The
            # large-packet records themselves contain only the first twelve.
            if next(reader, [])[:12] != CSV_HEADER:
                raise ValueError("Unexpected TcpQuality CSV schema")
            for record in reader:
                if not record or record[0] != "IPv4大包":
                    continue
                if len(record) < 12 or record[1] != "IPv4" or any(record[12:]):
                    raise ValueError("Malformed TcpQuality record")
                province, carrier = record[2:4]
                if province not in PROVINCES or carrier not in CARRIERS or (province, carrier) in cells:
                    raise ValueError("Unknown or duplicate TcpQuality measurement")
                status, sent, received, loss, latency, route = record[6:12]
                if status == "OK":
                    sent, received = int(sent), int(received)
                    row = dict(province=province, carrier=carrier, status="ok", sent=sent, received=received,
                               loss_pct=float(loss), rtt_ms=float(latency) if received else None,
                               route=None if route.lower() in ("", "-", "hidden", "failed", "unknown") else route)
                elif status in ("FAIL", "SKIP"):
                    row = _empty(province, carrier, "failed" if status == "FAIL" else "skipped")
                else:
                    raise ValueError("Unknown TcpQuality probe status")
                cells[province, carrier] = row
    except csv.Error as error:
        raise ValueError("Malformed TcpQuality CSV") from error
    return validate_report({
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "rows": [cells.get((p, c), _empty(p, c)) for p in PROVINCES for c in CARRIERS],
    })


def available(binary: str) -> bool:
    """The panel cannot cause a missing package to be installed by a job."""
    return (getattr(os, "geteuid", lambda: -1)() == 0 and Path(binary).is_file()
            and os.access(binary, os.X_OK)
            and all(shutil.which(cmd, path=SYSTEM_PATH) for cmd in ("bash", "nping", "curl", "awk", "getent")))


def _prepare_core(state: Path, work: Path, env: dict) -> Path:
    cache = state / ("tcpquality-" + COMMIT + ".sh")
    if cache.is_symlink():
        raise ValueError("Unexpected TcpQuality cache path")
    if not cache.exists():
        download = work / "download"
        subprocess.run(["curl", "--disable", "--fail", "--silent", "--proto", "=https",
                        "--connect-timeout", "8", "--max-time", "45", "--max-filesize", "524288",
                        "--output", str(download), CORE_URL], env=env, cwd=work,
                       stdin=subprocess.DEVNULL, timeout=50, check=True)
        if hashlib.sha256(download.read_bytes()).hexdigest() != CORE_SHA256:
            raise ValueError("TcpQuality download digest mismatch")
        download.chmod(0o600)
        os.replace(download, cache)
    if not cache.is_file() or cache.stat().st_size > 524288:
        raise ValueError("Invalid TcpQuality cache")
    core = cache.read_bytes()
    if hashlib.sha256(core).hexdigest() != CORE_SHA256:
        raise ValueError("TcpQuality core digest mismatch")
    # Upstream currently hardcodes /tmp for CSV. Redirect only that path in
    # a disposable copy, never glob shared /tmp or reuse a previous job's CSV.
    core = core.replace(b'"/tmp/zstatic_nping_', b'"$TMPDIR/zstatic_nping_')
    script = work / "runTcpQuality-core.sh"
    script.write_bytes(core)
    return script


def _run(command, work, env, timeout):
    with subprocess.Popen(command, cwd=work, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True) as process:
        try:
            if process.wait(timeout=timeout):
                raise ValueError("TcpQuality returned a failure")
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise


def collect_report(state: Path, binary: str, *, timeout=1800, progress_callback=None) -> dict:
    if not available(binary):
        raise ValueError("TcpQuality dependencies unavailable")
    state = state.resolve()
    with tempfile.TemporaryDirectory(prefix="tcpquality-", dir=state) as directory:
        work = Path(directory)
        # Upstream invokes nexttrace-tiny with flags supported by the existing
        # checksum-pinned NextTrace binary. No second binary is downloaded.
        (work / "nexttrace-tiny").symlink_to(Path(binary).resolve())
        env = {"PATH": str(work) + ":" + SYSTEM_PATH, "LC_ALL": "C.UTF-8", "TERM": "dumb",
               "HOME": str(work), "TMPDIR": str(work), "TCPQUALITY_NIX_BOOTSTRAPPED": "1"}
        script = _prepare_core(state, work, env)
        if progress_callback:
            progress_callback("collecting", 5)
        _run(["/bin/bash", str(script), "--only-large", "-v4", "--no-rank-upload", "-c", "25", "-p", "8"],
             work, env, timeout)
        if progress_callback:
            progress_callback("collecting", 95)
        outputs = list(work.glob("zstatic_nping_*.csv"))
        if len(outputs) != 1:
            raise ValueError("Expected exactly one TcpQuality CSV")
        return parse_csv(outputs[0])


def prepare_dependencies():
    """Installer only. Never install packages from a scheduled worker job."""
    if shutil.which("nping", path=SYSTEM_PATH):
        return
    env = {"PATH": SYSTEM_PATH, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"}
    packages = {"apt-get": ["install", "-y", "--no-install-recommends", "nmap"],
                "dnf": ["install", "-y", "nmap"], "yum": ["install", "-y", "nmap"]}
    for manager, args in packages.items():
        if not shutil.which(manager, path=SYSTEM_PATH):
            continue
        try:
            if manager == "apt-get":
                subprocess.run([manager, "update", "-qq"], env=env, check=False, timeout=180)
            subprocess.run([manager, *args], env=env, check=True, timeout=300)
        except (OSError, subprocess.SubprocessError):
            pass
        break
    if not shutil.which("nping", path=SYSTEM_PATH):
        print("TcpQuality disabled until nping (nmap) is installed. Other probes are unaffected.", file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:] != ["--prepare-dependencies"]:
        raise SystemExit("Use the route worker to run TcpQuality.")
    prepare_dependencies()
