#!/usr/bin/env python3
"""Receive fixed NextTrace jobs from the panel using this node's Agent identity.

The worker accepts no remote shell, target, executable or probe arguments.
The panel owns the daily 08:00 Asia/Shanghai schedule and manual queue.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any
import uuid

import detect_routes as routes


def request_json(config_path: Path, suffix: str, payload: dict[str, Any],
                 runner: Any = subprocess.run) -> dict[str, Any] | None:
    endpoint, token = routes.agent_endpoint_and_token(config_path)
    body = json.dumps({**payload, "token": token}, ensure_ascii=False, separators=(",", ":"))
    command = ["curl", "--silent", "--show-error", "--request", "POST",
               "--header", "Content-Type: application/json", "--data-binary", "@-",
               "--connect-timeout", "5", "--max-time", "15", "--max-redirs", "0",
               "--proto", "=http,https", "--write-out", "\n%{http_code}"]
    for family in (["--ipv6"], []):
        try:
            result = runner(command + family + [endpoint + suffix], input=body,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=20, check=False)
            output, separator, status = routes.text_output(result.stdout).rpartition("\n")
            if result.returncode or not separator or not status.isdigit() or not 200 <= int(status) < 300:
                continue
            decoded = json.loads(output)
            if isinstance(decoded, dict) and decoded.get("status") == "success" and "error" not in decoded:
                return decoded
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return None


def valid_job(value: Any) -> dict[str, str] | None:
    if not isinstance(value, dict) or value.get("direction") != "return":
        return None
    identifier = value.get("id")
    if not isinstance(identifier, str):
        return None
    try:
        if str(uuid.UUID(identifier)) != identifier.lower():
            return None
    except ValueError:
        return None
    # Copy only fixed capability fields. The server cannot inject arguments.
    return {"id": identifier, "direction": "return"}


def save_pending(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    path.chmod(0o600)


def load_pending(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if path.stat().st_size > 262144:
        raise ValueError("Pending report exceeds the allowed size")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or valid_job(value.get("job")) is None
            or not isinstance(value.get("report"), dict)):
        raise ValueError("Invalid pending route report")
    return value


def run_once(config_path: Path, binary: str, state_dir: Path,
             *, requester: Any = request_json, collector: Any = routes.collect_report,
             uploader: Any = routes.upload_report) -> str:
    """Retry persisted output before claiming another job; never repeat probes."""
    pending_path = state_dir / "pending.json"
    try:
        pending = load_pending(pending_path)
    except (OSError, ValueError, TypeError):
        # Do not silently discard an unreadable report and run the task again.
        return "pending_invalid"
    if pending is None:
        response = requester(config_path, "/poll", {})
        if response is None:
            return "offline"
        job = valid_job(response.get("job"))
        if job is None:
            return "idle"
        try:
            report = collector(binary, 150, state_dir / "results")
            pending = {"job": job, "report": report}
            save_pending(pending_path, pending)
        except Exception:
            # Never include executable exceptions or command text in the report.
            requester(config_path, "/job-result", {"job_id": job["id"],
                "error": "节点 NextTrace 采集或本地结果保存失败"})
            return "failed"
    checked_at = pending["report"].get("checked_at")
    expired = False
    if isinstance(checked_at, str):
        try:
            checked = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
            expired = (checked.tzinfo is None or
                       abs((datetime.now(timezone.utc) - checked).total_seconds()) > 3600)
        except ValueError:
            expired = True
    if expired:
        requester(config_path, "/job-result", {"job_id": pending["job"]["id"],
            "error": "节点报告上传超过一小时，请重新检测"})
        pending_path.unlink(missing_ok=True)
        return "expired"
    statuses: list[int] = []
    if uploader(pending["report"], config_path, job_id=pending["job"]["id"], status_out=statuses):
        pending_path.unlink(missing_ok=True)
        return "completed"
    if any(status in (400, 409) for status in statuses):
        requester(config_path, "/job-result", {"job_id": pending["job"]["id"],
            "error": "面板拒绝已过期或无效的节点报告，请重新检测"})
        pending_path.unlink(missing_ok=True)
        return "rejected"
    return "upload_pending"


@contextmanager
def worker_lock(path: Path):
    # Linux systemd deployment. Keep imports portable for parser/unit tests.
    import fcntl
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(descriptor)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent-config", type=Path, required=True)
    parser.add_argument("--nexttrace", required=True)
    parser.add_argument("--state-dir", type=Path, default=Path("/opt/yunshao-route/state"))
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--once", action="store_true", help="Poll once for diagnostics")
    args = parser.parse_args()
    if not 5 <= args.interval <= 300:
        parser.error("--interval must be 5–300 seconds")
    binary = str(Path(args.nexttrace).resolve())
    if not Path(binary).is_file():
        parser.error("NextTrace executable does not exist")
    try:
        routes.agent_endpoint_and_token(args.agent_config)
    except ValueError:
        parser.error("Cannot read a valid existing Agent configuration")
    args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stopping = False
    def stop(_signum: int, _frame: Any) -> None:
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with worker_lock(args.state_dir / "worker.lock"):
            last_status = None
            while not stopping:
                try:
                    status = run_once(args.agent_config, binary, args.state_dir)
                except (OSError, ValueError):
                    status = "configuration_or_storage_error"
                if status != last_status:
                    print("YunShao route worker: " + status, flush=True)
                    last_status = status
                if args.once:
                    return 0 if status in ("completed", "idle") else 1
                for _ in range(args.interval):
                    if stopping:
                        break
                    time.sleep(1)
    except BlockingIOError:
        print("Another route worker is already running.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
