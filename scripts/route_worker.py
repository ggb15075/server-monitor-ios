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
import threading
from typing import Any
import uuid

import detect_routes as routes
import collect_ip_quality as native_quality


def request_json(config_path: Path, suffix: str, payload: dict[str, Any],
                 runner: Any = subprocess.run, *, status_out: list[int] | None = None) -> dict[str, Any] | None:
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
            if separator and status.isdigit() and status_out is not None:
                status_out.append(int(status))
            if result.returncode or not separator or not status.isdigit() or not 200 <= int(status) < 300:
                if separator and status.isdigit() and int(status) in (400, 409):
                    return None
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


def valid_quality_job(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    identifier = value.get("id")
    if not isinstance(identifier, str):
        return None
    try:
        if str(uuid.UUID(identifier)) != identifier.lower():
            return None
        families = native_quality.versions(value.get("versions"))
    except ValueError:
        return None
    return {"id": identifier, "versions": families}


def load_quality_pending(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if path.stat().st_size > 16384:
        raise ValueError("Pending attributes report exceeds the allowed size")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or valid_quality_job(value.get("job")) is None
            or not isinstance(value.get("report"), dict)):
        raise ValueError("Invalid pending attributes report")
    return value


def run_quality_once(config_path: Path, state_dir: Path,
                     *, requester: Any = request_json,
                     collector: Any = native_quality.collect_report,
                     clock: Any = None) -> str:
    """Process independent fixed IPPure work, persisting before upload retries."""
    pending_path = state_dir / "ip-quality-pending.json"
    now = (clock or (lambda: datetime.now(timezone.utc)))()
    try:
        pending = load_quality_pending(pending_path)
    except (OSError, ValueError, TypeError):
        return "pending_invalid"
    if pending is None:
        response = requester(config_path, "/ip-quality/poll", {})
        if response is None:
            return "offline"
        job = valid_quality_job(response.get("job"))
        if job is None:
            return "idle"
        try:
            report = collector(job["versions"])
        except Exception:
            # Attribute absence and execution failures must never become false
            # residential/broadcast flags or a fabricated zero risk score.
            report = {"schema": 1, "checked_at": now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                      "addresses": [{"version": version, "status": "error", "data": None}
                                    for version in job["versions"]]}
        pending = {"job": job, "report": report}
        try:
            save_pending(pending_path, pending)
        except (OSError, ValueError, TypeError):
            return "storage_error"
    try:
        checked = datetime.fromisoformat(pending["report"]["checked_at"].replace("Z", "+00:00"))
        expired = (checked.tzinfo is None or checked.utcoffset() is None
                   or abs((now - checked).total_seconds()) > 3600)
    except (KeyError, ValueError, TypeError, AttributeError):
        expired = True
    if expired:
        pending_path.unlink(missing_ok=True)
        return "expired"
    statuses: list[int] = []
    response = requester(config_path, "/ip-quality/report",
                         {"job_id": pending["job"]["id"], "report": pending["report"]},
                         status_out=statuses)
    if response is not None:
        pending_path.unlink(missing_ok=True)
        return "completed"
    if any(status in (400, 409) for status in statuses):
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


def quality_loop(config_path: Path, state_dir: Path, interval: int,
                 stopping: threading.Event) -> None:
    """Keep IPPure work responsive while NextTrace runs its longer probes."""
    last_status = None
    while not stopping.is_set():
        try:
            status = run_quality_once(config_path, state_dir)
        except (OSError, ValueError):
            status = "configuration_or_storage_error"
        if status != last_status:
            print("YunShao IP quality worker: " + status, flush=True)
            last_status = status
        stopping.wait(interval)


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
    stopping = threading.Event()
    def stop(_signum: int, _frame: Any) -> None:
        stopping.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with worker_lock(args.state_dir / "worker.lock"):
            if args.once:
                try:
                    quality_status = run_quality_once(args.agent_config, args.state_dir)
                except (OSError, ValueError):
                    quality_status = "configuration_or_storage_error"
                try:
                    status = run_once(args.agent_config, binary, args.state_dir)
                except (OSError, ValueError):
                    status = "configuration_or_storage_error"
                print("YunShao IP quality worker: " + quality_status, flush=True)
                print("YunShao route worker: " + status, flush=True)
                return 0 if status in ("completed", "idle") and quality_status in ("completed", "idle") else 1
            native_thread = threading.Thread(target=quality_loop,
                args=(args.agent_config, args.state_dir, args.interval, stopping),
                name="yunshao-ip-quality", daemon=True)
            native_thread.start()
            try:
                last_status = None
                while not stopping.is_set():
                    try:
                        status = run_once(args.agent_config, binary, args.state_dir)
                    except (OSError, ValueError):
                        status = "configuration_or_storage_error"
                    if status != last_status:
                        print("YunShao route worker: " + status, flush=True)
                        last_status = status
                    stopping.wait(args.interval)
            finally:
                stopping.set()
                # Native subprocesses already have timeouts. A daemon thread
                # and bounded join keep shutdown responsive if a request stalls.
                native_thread.join(timeout=1)
    except BlockingIOError:
        print("Another route worker is already running.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
