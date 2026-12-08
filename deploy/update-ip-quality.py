#!/usr/bin/env python3
"""Install IP quality on an existing YunShao panel, with rollback and read-back.

Run as root from the reviewed source tree. The route worker and metric agents
do not need reinstalling for centrally queried IP reputation information.
"""
from datetime import datetime, timezone
import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener


VERSION = "1.5.0"  # Existing hub wire version; publication assets below are v1.5.2.
ASSET_VERSION = "1.5.4"
FILES = {
    "scripts/ip_quality.py": Path("/opt/yunshao-route-hub/ip_quality.py"),
    "scripts/native_quality.py": Path("/opt/yunshao-route-hub/native_quality.py"),
    "scripts/route_hub.py": Path("/opt/yunshao-route-hub/route_hub.py"),
    "scripts/route_jobs.py": Path("/opt/yunshao-route-hub/route_jobs.py"),
    "scripts/detect_routes.py": Path("/opt/yunshao-route-hub/detect_routes.py"),
    "scripts/netquality_route.py": Path("/opt/yunshao-route-hub/netquality_route.py"),
    "scripts/vendor/netquality/nexttrace_route.sh": Path("/opt/yunshao-route-hub/vendor/netquality/nexttrace_route.sh"),
    "scripts/vendor/netquality/LICENSE": Path("/opt/yunshao-route-hub/vendor/netquality/LICENSE"),
    "scripts/vendor/netquality/UPSTREAM.json": Path("/opt/yunshao-route-hub/vendor/netquality/UPSTREAM.json"),
    "assets/routes.js": Path("/srv/yunshao-web/yunshao-routes/routes.js"),
    "assets/routes.css": Path("/srv/yunshao-web/yunshao-routes/routes.css"),
    "worker/detect_routes.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/detect_routes.py"),
    "worker/route_worker.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/route_worker.py"),
    "worker/collect_ip_quality.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/collect_ip_quality.py"),
    "worker/nodequality_report.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/nodequality_report.py"),
    "worker/enroll_agent.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/enroll_agent.py"),
    "worker/netquality_route.py": Path("/srv/yunshao-web/yunshao-routes/worker-v154/netquality_route.py"),
    "worker/vendor/netquality/nexttrace_route.sh": Path("/srv/yunshao-web/yunshao-routes/worker-v154/vendor/netquality/nexttrace_route.sh"),
    "worker/vendor/netquality/LICENSE": Path("/srv/yunshao-web/yunshao-routes/worker-v154/vendor/netquality/LICENSE"),
    "worker/vendor/netquality/UPSTREAM.json": Path("/srv/yunshao-web/yunshao-routes/worker-v154/vendor/netquality/UPSTREAM.json"),
    "deploy/upgrade-route-worker.sh": Path("/srv/yunshao-web/yunshao-routes/worker-v154/upgrade.sh"),
    "deploy/install.sh": Path("/srv/yunshao-web/yunshao-routes/worker-v154/install.sh"),
    "alias/upgrade-route-worker.sh": Path("/srv/yunshao-web/yunshao-routes/upgrade-route-worker.sh"),
}
SOURCE_FILES = {"worker/" + name: "scripts/" + name for name in (
    "detect_routes.py", "route_worker.py", "collect_ip_quality.py", "nodequality_report.py", "enroll_agent.py",
    "netquality_route.py", "vendor/netquality/nexttrace_route.sh", "vendor/netquality/LICENSE",
    "vendor/netquality/UPSTREAM.json")}
SOURCE_FILES["alias/upgrade-route-worker.sh"] = "deploy/upgrade-route-worker.sh"
CUSTOM_PATTERN = r"<!-- yunshao-route-ui-v\d+ -->.*?<!-- /yunshao-route-ui-v\d+ -->"
FRAGMENT = ('<!-- yunshao-route-ui-v154 -->\n'
            '<link rel="stylesheet" href="/yunshao-routes/routes.css?v=1.5.4">\n'
            '<script defer src="/yunshao-routes/routes.js?v=1.5.4"></script>\n'
            '<!-- /yunshao-route-ui-v154 -->')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    if str(path).startswith("/srv/yunshao-web/yunshao-routes/worker-v154/"):
        for directory in (path.parent, *path.parents):
            if str(directory).startswith("/srv/yunshao-web/yunshao-routes/worker-v154"):
                directory.chmod(0o755)
    temporary = path.with_name(path.name + ".ip-quality.tmp")
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def custom_body():
    path = "file:/var/lib/yunshao-monitor/data/komari.db?mode=ro"
    db = sqlite3.connect(path, uri=True)
    try:
        row = db.execute("SELECT value FROM configs WHERE key='custom_body'").fetchone()
        value = json.loads(row[0]) if row else ""
        if not isinstance(value, str):
            raise ValueError("The current custom_body is invalid.")
        return value
    finally:
        db.close()


def systemctl(*args):
    return subprocess.run(["systemctl", *args], check=True, capture_output=True, text=True)


def verify(opener, rpc, expected):
    for attempt in range(20):
        try:
            with opener.open("http://127.0.0.1:25776/health", timeout=3) as response:
                health = json.load(response)
                if health.get("status") != "ok" or health.get("version") != VERSION:
                    raise ValueError("Unexpected route hub version.")
            break
        except Exception:
            if attempt == 19:
                raise
            time.sleep(0.5)
    request = Request("http://127.0.0.1:25776/api/yunshao/routes/ip-quality",
                      headers={"Authorization": "Bearer " + rpc.api_key})
    with opener.open(request, timeout=45) as response:
        quality = json.load(response)
    if quality.get("status") != "success" or not isinstance(quality.get("nodes"), dict):
        raise ValueError("IP quality did not pass its authenticated read-back.")
    if quality.get("schedule", {}).get("interval_seconds") != 3600:
        raise ValueError("The hourly IP quality schedule is missing.")
    for relative, data in expected.items():
        if digest(FILES[relative].read_bytes()) != digest(data):
            raise ValueError("Installed file hash mismatch: " + relative)
    for service in ["yunshao-komari.service", "yunshao-route-hub.service", "caddy.service"]:
        systemctl("is-active", service)
    return quality


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--check-only", action="store_true", help="Read current state without installing")
    args = parser.parse_args()
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        parser.error("Run as root on the existing Linux VPS panel.")
    source = args.source_dir.resolve()
    expected = {relative: (source / SOURCE_FILES.get(relative, relative)).read_bytes() for relative in FILES}
    for relative, data in expected.items():
        if relative.endswith(".py"):
            compile(data.decode("utf8"), relative, "exec")
    if "scripts/vendor/netquality/UPSTREAM.json" in expected:
        provenance = json.loads(expected["scripts/vendor/netquality/UPSTREAM.json"])
        for name, key in (("nexttrace_route.sh", "vendored_file_sha256"), ("LICENSE", "license_sha256")):
            if digest(expected["scripts/vendor/netquality/" + name]) != provenance[key]:
                raise ValueError("The pinned NetQuality source bundle is invalid.")
    sys.path.insert(0, str(source / "scripts"))
    module = importlib.import_module("route_hub")
    importlib.import_module("ip_quality")
    credentials = Path("/etc/yunshao-route-hub/credentials.json")
    rpc = module.KomariRPC("http://127.0.0.1:25774", credentials)
    old_custom = custom_body()
    if len(re.findall(CUSTOM_PATTERN, old_custom, re.S)) != 1:
        raise ValueError("Expected exactly one existing YunShao UI fragment.")
    next_custom = re.sub(CUSTOM_PATTERN, lambda _: FRAGMENT, old_custom, flags=re.S)
    previous = {relative: target.read_bytes() if target.exists() else None
                for relative, target in FILES.items()}
    for relative, target in FILES.items():
        if ("/worker-v154/" in str(target).replace("\\", "/") and previous[relative] is not None
                and previous[relative] != expected[relative]):
            raise ValueError("Versioned worker-v154 assets already exist with different bytes; publish a new version.")
    changed = [relative for relative in FILES if previous[relative] != expected[relative]]
    preview = {"version": VERSION, "asset_version": ASSET_VERSION, "changed_files": changed,
               "settings_change": next_custom != old_custom,
               "sha256": {name: digest(data) for name, data in expected.items()}}
    if args.check_only:
        print(json.dumps({"status": "checked_only", **preview}))
        return
    opener = build_opener(ProxyHandler({}))
    backup = None
    if changed or next_custom != old_custom:
        backup = Path("/var/backups/yunshao-routes") / (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + "-ip-quality-v152")
        backup.mkdir(parents=True, mode=0o700)
        write(backup / "custom-body-before.json", json.dumps(old_custom, ensure_ascii=False).encode("utf8"))
        for relative, data in previous.items():
            if data is not None:
                write(backup / relative, data)
        write(backup / "manifest.json", json.dumps({
            "previous": {name: digest(data) if data is not None else None for name, data in previous.items()},
            "next": preview["sha256"], "changed_files": changed,
        }, indent=2).encode())
        # The default configuration and cache paths are inside the service's
        # existing writable state directory; no new ports or agent restart.
        state_directory = Path("/var/lib/yunshao-route-hub")
        state_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            # Stop only for the atomic module replacements, so no running hub
            # sees a mixed set of Python modules.
            if any(name.startswith("scripts/") for name in changed):
                systemctl("stop", "yunshao-route-hub.service")
            for relative in changed:
                mode = 0o700 if relative.startswith("scripts/") else 0o644
                write(FILES[relative], expected[relative], mode)
            if any(name.startswith("scripts/") for name in changed):
                systemctl("start", "yunshao-route-hub.service")
            if next_custom != old_custom:
                # Only edit this setting; preserve all unrelated panel fields.
                if custom_body() != old_custom:
                    raise ValueError("The panel settings changed during installation.")
                rpc.call("admin:editSettings", {"custom_body": next_custom})
            if custom_body() != next_custom:
                raise ValueError("The UI settings read-back did not match.")
            quality = verify(opener, rpc, expected)
        except Exception:
            if any(name.startswith("scripts/") for name in changed):
                systemctl("stop", "yunshao-route-hub.service")
            for relative in changed:
                target = FILES[relative]
                if previous[relative] is None:
                    target.unlink(missing_ok=True)
                else:
                    write(target, previous[relative], 0o700 if relative.startswith("scripts/") else 0o644)
            if any(name.startswith("scripts/") for name in changed):
                systemctl("start", "yunshao-route-hub.service")
            # Restore only our own settings edit; don't overwrite a later edit.
            if custom_body() == next_custom and next_custom != old_custom:
                rpc.call("admin:editSettings", {"custom_body": old_custom})
            raise
    else:
        quality = verify(opener, rpc, expected)
    result = {"status": "installed_and_readback_verified" if backup else "already_current",
              **preview, "backup": str(backup) if backup else None,
              "node_count": len(quality["nodes"]),
              "proxycheck_configured": quality.get("configured", {}).get("proxycheck", False),
              "checked_at": datetime.now(timezone.utc).isoformat()}
    write(source / ".ip-quality-v152-publication.json", json.dumps(result, indent=2).encode())
    print(json.dumps(result))


if __name__ == "__main__":
    main()
