"""Collect the calling node's IPPure attributes over a fixed direct HTTPS URL.

No address, URL, executable or shell command is accepted from the panel. IPv4
and IPv6 are queried separately so a failed family remains unknown.
"""
from __future__ import annotations

from datetime import datetime, timezone
import ipaddress
import json
import math
from pathlib import Path
import subprocess
import tempfile
from typing import Any

ENDPOINT = "https://my.ippure.com/v1/info"
MAX_BODY = 65536


def versions(value: Any) -> list[int]:
    if (not isinstance(value, list) or not 1 <= len(value) <= 2
            or any(type(item) is not int or item not in (4, 6) for item in value)
            or len(set(value)) != len(value)):
        raise ValueError("Invalid IP families")
    return sorted(value)


def normalize(value: Any, version: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Invalid IPPure response")
    raw_ip = value.get("ip")
    if not isinstance(raw_ip, str) or len(raw_ip) > 64 or "%" in raw_ip:
        raise ValueError("Invalid IPPure address")
    address = ipaddress.ip_address(raw_ip)
    if not address.is_global or address.version != version:
        raise ValueError("Unexpected IPPure address family")
    score = value.get("fraudScore")
    if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100:
        score = None
    residential = value.get("isResidential")
    broadcast = value.get("isBroadcast")
    residential = residential if type(residential) is bool else None
    broadcast = broadcast if type(broadcast) is bool else None
    if score is None and residential is None and broadcast is None:
        raise ValueError("IPPure attributes are absent")
    return {"ip": str(address), "score": score,
            "residential": residential, "broadcast": broadcast}


def collect_address(version: int, *, runner: Any = subprocess.run) -> dict[str, Any]:
    if type(version) is not int or version not in (4, 6):
        raise ValueError("Invalid IP family")
    # Curl's size limit and the readback bound both apply. Store the response in
    # a private temporary directory, keeping upstream data out of process logs.
    with tempfile.TemporaryDirectory(prefix="yunshao-ippure-") as directory:
        output = Path(directory) / "response.json"
        command = ["curl", "--silent", "--show-error", "--noproxy", "*",
                   "--ipv4" if version == 4 else "--ipv6",
                   "--connect-timeout", "5", "--max-time", "20",
                   "--max-filesize", str(MAX_BODY), "--max-redirs", "0",
                   "--proto", "=https", "--user-agent", "YunShao-IPQuality/1.5.0",
                   "--output", str(output), "--write-out", "%{http_code}", ENDPOINT]
        result = runner(command, capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=25, check=False)
        if result.returncode or str(result.stdout).strip() != "200":
            raise ValueError("IPPure request failed")
        if not output.is_file() or not 0 < output.stat().st_size <= MAX_BODY:
            raise ValueError("IPPure response size is invalid")
        with output.open("rb") as stream:
            raw = stream.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError("IPPure response is too large")
        return normalize(json.loads(raw.decode("utf-8")), version)


def collect_report(families: list[int], *, runner: Any = subprocess.run,
                   clock: Any = None) -> dict[str, Any]:
    selected = versions(families)
    checked = (clock or (lambda: datetime.now(timezone.utc)))()
    if checked.tzinfo is None or checked.utcoffset() is None:
        raise ValueError("Measurement time needs a timezone")
    addresses = []
    for version in selected:
        try:
            data = collect_address(version, runner=runner)
            addresses.append({"version": version, "status": "ok", "data": data})
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            addresses.append({"version": version, "status": "error", "data": None})
    return {"schema": 1,
            "checked_at": checked.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "addresses": addresses}
