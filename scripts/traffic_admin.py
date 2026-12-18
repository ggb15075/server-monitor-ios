#!/usr/bin/env python3
"""Perform a one-time, local administrator confirmation in the traffic ledger."""
from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys
import time

# Python's isolated mode removes the script directory from sys.path. Install the
# reviewed sibling modules explicitly so the one-time root command works with -I.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from route_hub import HubError, KomariRPC
from traffic_ledger import TrafficLedger


CONFIRMATION = "I CONFIRM THIS ALIBABA PLAN IS UNLIMITED"
TRAFFIC_DATABASE = Path("/var/lib/yunshao-route-hub/traffic.db")
KOMARI_CREDENTIALS = Path("/etc/yunshao-route-hub/credentials.json")


def apply_manual_unlimited(ledger: TrafficLedger, nodes: dict, node_uuid: str,
                           confirmation: str, *, now: int) -> None:
    """Validate an explicit operator action against the current local node list."""
    if confirmation != CONFIRMATION:
        raise ValueError("The exact manual confirmation phrase is required.")
    if not isinstance(nodes, dict) or node_uuid not in nodes:
        raise ValueError("The node is not present in the current Komari panel.")
    ledger.set_manual_unlimited_once(node_uuid, now=now)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node-uuid", required=True, help="Current Komari node UUID for the Alibaba VPS.")
    parser.add_argument("--confirm", required=True, help="Must equal the exact manual confirmation phrase.")
    args = parser.parse_args(argv)
    if args.confirm != CONFIRMATION:
        parser.error("Use the exact manual confirmation phrase after verifying Alibaba plan details.")

    try:
        if TRAFFIC_DATABASE.is_symlink() or not TRAFFIC_DATABASE.is_file():
            raise ValueError("The existing traffic database was not found.")
        with TRAFFIC_DATABASE.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\x00":
                raise ValueError("The traffic database file is invalid.")
        rpc = KomariRPC("http://127.0.0.1:25774", KOMARI_CREDENTIALS)
        nodes = rpc.nodes()
        ledger = TrafficLedger(TRAFFIC_DATABASE)
        try:
            apply_manual_unlimited(ledger, nodes, args.node_uuid, args.confirm, now=int(time.time()))
        finally:
            ledger.close()
    except (HubError, OSError, sqlite3.Error, ValueError, TypeError):
        print("Manual unlimited entry was not saved. Check the node and local traffic service.", file=sys.stderr)
        return 2
    print("Saved source=manual, state=unlimited once. The app will show cumulative agent upload/download only.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
