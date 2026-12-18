#!/usr/bin/env python3
"""Run with python3 -I -B as root on the existing private YunShao hub.

Stage the reviewed scripts in a root-owned directory. Use --check first.
Does not edit Caddy, panel settings, databases, credentials or worker files.
"""
import argparse
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time


LIVE = Path("/opt/yunshao-route-hub")
BACKUPS = Path("/var/backups/yunshao-routes")
HUB = "route_hub.py"
MODULES = ("traffic_ledger.py", "traffic_admin.py", HUB)
# v1.6.4 source 112ec173, whose loopback hub reported 1.6.0.
PREVIOUS = "8a0f67558c8ab5507ca8be2bbd15739bce796281b2e963d1f35ea8a337afb29d"


def trusted(path, *, directory=False):
    attrs = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(attrs.st_mode) or attrs.st_uid != 0 or attrs.st_mode & 0o022:
        raise ValueError("Expected protected, root-owned path: " + str(path))
    return stat.S_IMODE(attrs.st_mode)


def snapshot():
    result = {}
    for name in MODULES:
        target = LIVE / name
        if target.is_symlink() or target.exists():
            mode = trusted(target)
            result[name] = (target.read_bytes(), mode)
    return result


def replace(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.chmod(mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def service(action):
    subprocess.run(["/usr/bin/systemctl", action, "yunshao-route-hub.service"],
                   check=True, capture_output=True)


def read_local(path):
    connection = HTTPConnection("127.0.0.1", 25776, timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read(1024)
    finally:
        connection.close()


def verify(version):
    for attempt in range(20):
        try:
            code, body = read_local("/health")
            if code != 200 or json.loads(body) != {"status": "ok", "version": version}:
                raise ValueError("Unexpected hub version.")
            break
        except (OSError, HTTPException, ValueError):
            if attempt == 19:
                raise
            time.sleep(0.5)
    if read_local("/api/yunshao/routes/status")[0] != 401:
        raise ValueError("Expected private hub to reject anonymous status requests.")
    service("is-active")


def update(source, check):
    trusted(LIVE, directory=True)
    trusted(source, directory=True)
    expected = {}
    for name in MODULES:
        path = source / name
        trusted(path)
        data = path.read_bytes()
        compile(data, name, "exec")
        expected[name] = (data, 0o700)
    before = snapshot()
    if before == expected:
        verify("1.7.0")
        return {"status": "already_current"}
    if set(before) != {HUB} or sha256(before[HUB][0]).hexdigest() != PREVIOUS:
        raise ValueError("Unknown live modules. Review differences before updating.")
    verify("1.6.0")
    manifest = {"previous": PREVIOUS, "previous_mode": oct(before[HUB][1]),
                "next": {name: sha256(data).hexdigest() for name, (data, _) in expected.items()}}
    if check:
        return {"status": "checked_only", **manifest}
    BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
    trusted(BACKUPS, directory=True)
    backup = Path(tempfile.mkdtemp(prefix="traffic-v170-", dir=BACKUPS))
    replace(backup / HUB, before[HUB][0])
    replace(backup / "manifest.json", json.dumps(manifest).encode())
    written = []
    try:
        service("stop")
        if snapshot() != before:
            raise ValueError("Live modules changed during preflight.")
        for name in MODULES:
            replace(LIVE / name, *expected[name])
            written.append(name)
        if snapshot() != expected:
            raise ValueError("Installed modules did not match.")
        service("start")
        verify("1.7.0")
    except BaseException as error:
        try:
            if written:
                service("stop")
                current = snapshot()
                for name in reversed(written):
                    if current.get(name) != expected[name]:
                        raise ValueError("Concurrent module edit detected.")
                    if name in before:
                        replace(LIVE / name, *before[name])
                    else:
                        (LIVE / name).unlink()
            service("start")
            verify("1.6.0")
        except BaseException as rollback:
            raise RuntimeError("Check service and recover from " + str(backup)) from rollback
        raise RuntimeError("Update failed. Previous service restored. Backup: " + str(backup)) from error
    return {"status": "verified", "backup": str(backup), **manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Preflight only")
    parser.add_argument("--source-dir", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    if getattr(os, "geteuid", lambda: -1)() != 0:
        parser.error("Run as root on the existing Linux panel.")
    import fcntl
    os.umask(0o077)
    fd = os.open(LIVE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps(update(args.source_dir / "scripts", args.check)))
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
