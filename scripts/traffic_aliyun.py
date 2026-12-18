#!/usr/bin/env python3
"""Import one SWAS instance into the local hub using an existing read-only aliyun CLI profile.

RAM actions: swas-open:ListInstances and swas-open:ListInstancesTrafficPackages.
No access keys, response bodies or CLI diagnostics are stored in the ledger or logs.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time


def _read(action, region, instance_id, profile):
    command = ["aliyun", "swas-open", action, "--region", region, "--RegionId", region,
               "--InstanceIds", json.dumps([instance_id]), "--profile", profile]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=30, check=True)
        response = json.loads(result.stdout, parse_float=Decimal)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise ValueError("SWAS request failed") from None
    if not isinstance(response, dict) or response.get("Code") or response.get("Success") is False:
        raise ValueError("SWAS rejected the request")
    return response


def _select(response, field, instance_id):
    items = response.get(field)
    if not isinstance(items, list):
        raise ValueError("Invalid SWAS response")
    matches = [item for item in items if isinstance(item, dict) and item.get("InstanceId") == instance_id]
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous SWAS instance")
    return matches[0]


def _bytes(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int or not 0 <= value < 2 ** 63:
        raise ValueError("Invalid byte count")
    return value


def _next_month(now):
    # SWAS specifies the first day of the next calendar month, but its API has
    # no timestamp for the reset. Use China Standard Time for China accounts.
    current = datetime.fromtimestamp(now, timezone(timedelta(hours=8)))
    return int(current.replace(year=current.year + int(current.month == 12), month=current.month % 12 + 1,
                               day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())


def sync(ledger, uuid, region, instance_id, profile, *, now):
    if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value)
               for value in (region, instance_id, profile, uuid)):
        raise ValueError("Invalid SWAS configuration")
    instance = _select(_read("ListInstances", region, instance_id, profile), "Instances", instance_id)
    spec = instance.get("ResourceSpec")
    if instance.get("RegionId", region) != region or not isinstance(spec, dict):
        raise ValueError("Missing SWAS plan or wrong region")
    try:
        flow = Decimal(str(spec.get("Flow")))
    except InvalidOperation:
        raise ValueError("Unknown SWAS plan type") from None
    if not flow.is_finite() or flow < 0:
        raise ValueError("Invalid SWAS plan type")
    if flow == 0:
        # Explicit zero is SWAS's bandwidth plan. A missing field never reaches here.
        ledger.record_official(uuid, used_bytes=None, limit_bytes=None, next_reset=None, now=now, unit_base=1000)
        return

    package = _select(_read("ListInstancesTrafficPackages", region, instance_id, profile),
                      "InstanceTrafficPackageUsages", instance_id)
    limit = _bytes(package.get("TrafficPackageTotal"))
    used = _bytes(package.get("TrafficUsed"))
    remaining = _bytes(package.get("TrafficPackageRemaining"))
    overflow = _bytes(package.get("TrafficOverflow"))
    # The API defines total = used + remaining. Overflow is billed separately.
    if limit == 0 or used + remaining != limit or (overflow and remaining):
        raise ValueError("Inconsistent SWAS counters")
    ledger.record_official(uuid, used_bytes=_bytes(used + overflow), limit_bytes=limit,
                           next_reset=_next_month(now), now=now, unit_base=1000)


def main():
    from traffic_ledger import TrafficLedger

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--uuid", required=True, help="Komari node UUID")
    parser.add_argument("--region", required=True)
    parser.add_argument("--instance-id", required=True, help="Aliyun SWAS instance ID")
    parser.add_argument("--profile", required=True, help="Existing read-only aliyun CLI profile")
    args = parser.parse_args()
    try:
        with closing(TrafficLedger(args.database)) as ledger:
            sync(ledger, args.uuid, args.region, args.instance_id, args.profile, now=int(time.time()))
    except (ValueError, OSError, sqlite3.Error):
        print("SWAS sync failed. Check the CLI profile, region, instance, quota data and ledger.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
