#!/usr/bin/env python3
"""Publish one cumulative vnStat 2.x sample for a chosen billing interface."""

from __future__ import annotations

import argparse
from datetime import datetime
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit


AGENT_CONFIG = Path("/opt/yunshao-agent/config.json")
REPORT_PATH = "/api/yunshao/routes/traffic/report"
MAX_COUNTER = (1 << 63) - 1


def valid_interface(value: str) -> bool:
    return (isinstance(value, str) and value != "lo"
            and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}", value) is not None)


def _number(value: object) -> int:
    if type(value) is not int or not 0 <= value <= MAX_COUNTER:
        raise ValueError("Invalid counter or timestamp")
    return value


def _updated_at(updated: dict) -> int:
    # Prefer the epoch calculated by vnStat. The legacy date is local wall time.
    if "timestamp" in updated:
        result = _number(updated["timestamp"])
    else:
        date, time = updated["date"], updated["time"]
        result = int(datetime(_number(date["year"]), _number(date["month"]), _number(date["day"]),
                              _number(time["hour"]), _number(time["minute"]), _number(time.get("second", 0))).timestamp())
    if result <= 0:
        raise ValueError("Missing last update")
    return result


def parse_sample(data: dict, interface: str) -> dict:
    """Reject ambiguous interfaces and legacy KiB output. Retain integer counts."""
    try:
        if (not valid_interface(interface) or not str(data["vnstatversion"]).startswith("2.")
                or str(data["jsonversion"]) != "2"):
            raise ValueError
        matching = [row for row in data["interfaces"] if row["name"] == interface]
        if len(matching) != 1:
            raise ValueError
        row = matching[0]
        counters = row["traffic"]["total"]
        return {"interface": interface, "rx_bytes": _number(counters["rx"]),
                "tx_bytes": _number(counters["tx"]), "measured_at": _updated_at(row["updated"])}
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, IndexError):
        raise ValueError("vnStat 2.x has no valid sample for the selected interface.") from None


def read_sample(interface: str) -> dict:
    if not valid_interface(interface):
        raise ValueError("Choose one billing interface.")
    # vnStat 2.10 normally stores local wall time in SQLite. Its reader
    # converts that value into an epoch using the host timezone. Do not force
    # UTC or inherit a shell-only TZ override that differs from vnstatd.
    result = subprocess.run(["/usr/bin/vnstat", "-i", interface, "--json", "s"],
                            capture_output=True, check=True, timeout=10,
                            env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    return parse_sample(json.loads(result.stdout), interface)


def agent_connection(path: Path) -> tuple[str, int, str, str]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 131072:
            raise ValueError
        cfg = json.loads(path.read_text(encoding="utf-8"))
        endpoint, token = cfg["endpoint"], cfg["token"]
        if (not isinstance(endpoint, str) or not endpoint.isascii()
                or any(ord(ch) <= 32 or ord(ch) == 127 for ch in endpoint)
                or "\\" in endpoint or not isinstance(token, str) or not 1 <= len(token) <= 4096):
            raise ValueError
        origin = urlsplit(endpoint)
        if (origin.scheme != "https" or not origin.hostname or origin.port == 0
                or origin.username is not None or origin.password is not None
                or origin.query or origin.fragment):
            raise ValueError
        return origin.hostname, origin.port or 443, origin.path.rstrip("/") + REPORT_PATH, token
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("A readable agent config with an HTTPS endpoint is required.") from None


def publish(origin: tuple[str, int, str, str], sample: dict) -> None:
    host, port, path, token = origin
    # HTTPSConnection verifies the server certificate and never follows redirects.
    connection = http.client.HTTPSConnection(host, port, timeout=15)
    try:
        connection.request("POST", path, body=json.dumps({**sample, "token": token}).encode("utf-8"),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Report was rejected.")
        body = response.read(8193)
        if len(body) > 8192:
            raise ValueError("Unexpected response.")
        reply = json.loads(body)
        if not isinstance(reply, dict) or reply.get("status") != "success" or "error" in reply:
            raise ValueError("Report was rejected.")
    finally:
        connection.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interface", required=True)
    parser.add_argument("--agent-config", type=Path, default=AGENT_CONFIG)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Read local counters only.")
    mode.add_argument("--check-config", action="store_true", help="Validate local configuration only.")
    args = parser.parse_args(argv)
    # Errors intentionally omit config contents, HTTP responses and subprocess output.
    try:
        if not valid_interface(args.interface):
            raise ValueError
        origin = agent_connection(args.agent_config)
    except ValueError:
        print("Check the selected interface and local HTTPS agent settings.", file=sys.stderr)
        return 2
    if args.check_config:
        return 0
    try:
        sample = read_sample(args.interface)
    except (OSError, subprocess.SubprocessError):
        print("Cannot query vnStat. Check vnstat.service, vnstat --dbiflist and database permissions.", file=sys.stderr)
        return 3
    except ValueError:
        print("Invalid vnStat 2.x JSON or missing billing interface. Check vnstat --dbiflist.", file=sys.stderr)
        return 3
    age = int(time.time()) - sample["measured_at"]
    if not -120 <= age <= 900:
        print(f"vnStat sample age={age}s outside -120..900s. Check host time, vnstatd timezone and last update.",
              file=sys.stderr)
        return 3
    if args.check:
        print(json.dumps(sample))
        return 0
    try:
        publish(origin, sample)
    except (OSError, ValueError, http.client.HTTPException):
        print("Traffic report failed. The next run will read cumulative counters again.", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
