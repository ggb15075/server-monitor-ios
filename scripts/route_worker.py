#!/usr/bin/env python3
"""Receive fixed NodeQuality, TcpQuality and IP jobs using the Agent identity.

The worker accepts no remote shell, target, executable or probe arguments.
Schedules and the manual queue belong to the panel. Legacy return jobs can
only finish uploading a previously saved result. They may not launch a probe.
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
from urllib.parse import urlsplit, urlunsplit

import collect_ip_quality as native_quality
import tcpquality_report as tcpquality

MAX_NODEQUALITY_PENDING = 32 * 1024 * 1024


def agent_endpoint_and_token(config_path: Path) -> tuple[str, str]:
    """Only the root-owned local Agent config sets the upload destination."""
    try:
        if config_path.is_symlink() or config_path.stat().st_size > 131072:
            raise ValueError("invalid settings")
        config = json.loads(config_path.read_text(encoding="utf-8"))
        endpoint, token = config["endpoint"], config["token"]
        parts = urlsplit(endpoint)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.port == 0
                or any(ord(ch) < 33 or ord(ch) == 127 for ch in endpoint)
                or not isinstance(token, str) or not 1 <= len(token) <= 4096):
            raise ValueError("invalid settings")
        return urlunsplit((parts.scheme, parts.netloc,
                           parts.path.rstrip("/") + "/api/yunshao/routes", "", "")), token
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Cannot read a valid endpoint and token from the agent config.") from None


def request_json(config_path: Path, suffix: str, payload: dict[str, Any],
                 runner: Any = subprocess.run, *, status_out: list[int] | None = None) -> dict[str, Any] | None:
    endpoint, token = agent_endpoint_and_token(config_path)
    body = json.dumps({**payload, "token": token}, ensure_ascii=False, separators=(",", ":"))
    request_timeout = 90 if suffix == "/nodequality/report" else 15
    command = ["curl", "--disable", "--globoff", "--silent", "--show-error", "--request", "POST",
               "--header", "Content-Type: application/json", "--data-binary", "@-",
               "--connect-timeout", "5", "--max-time", str(request_timeout), "--max-redirs", "0",
               "--proto", "=http,https", "--write-out", "\n%{http_code}"]
    for family in (["--ipv6"], []):
        try:
            result = runner(command + family + [endpoint + suffix], input=body,
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=request_timeout + 5, check=False)
            output, separator, status = (result.stdout or "").rpartition("\n")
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


def valid_job(value: Any, *, persisted: bool = False) -> dict[str, str] | None:
    if (not isinstance(value, dict) or not isinstance(value.get("direction"), str)
            or value["direction"] not in {"nodequality", "tcpquality"}
            and not (persisted and value["direction"] == "return")):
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
    return {"id": identifier, "direction": value["direction"]}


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
    if path.is_symlink() or path.stat().st_size > MAX_NODEQUALITY_PENDING:
        raise ValueError("Pending report exceeds the allowed size")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or valid_job(value.get("job"), persisted=True) is None
            or not isinstance(value.get("report"), dict)):
        raise ValueError("Invalid pending route report")
    if value["job"]["direction"] == "nodequality":
        if value["report"].get("kind") != "nodequality" or value["report"].get("schema") != 1:
            raise ValueError("Invalid pending NodeQuality report")
    elif path.stat().st_size > 262144:
        raise ValueError("Pending route report exceeds the allowed size")
    elif value["job"]["direction"] == "tcpquality":
        tcpquality.validate_report(value["report"])
    return value


def load_active(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    if path.is_symlink() or path.stat().st_size > 4096:
        raise ValueError("Invalid active route state")
    value = json.loads(path.read_text(encoding="utf8"))
    if (not isinstance(value, dict) or valid_job(value.get("job"), persisted=True) is None
            or value.get("stage") not in {"collecting", "upload_pending", "completed", "failed", "interrupted"}):
        raise ValueError("Invalid active route state")
    return value


class JobHeartbeat:
    """A separate bounded-request thread keeps a long fixed probe lease alive."""
    def __init__(self, config_path: Path, job: dict, requester: Any, *, interval: float = 30):
        self.config_path, self.job, self.requester = config_path, job, requester
        self.interval = interval
        self.stage, self.progress = "collecting", None
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.loop, name="yunshao-route-heartbeat", daemon=True)

    def update(self, stage: str, progress: int | None = None) -> None:
        if stage not in {"collecting", "upload_pending"}:
            return
        if progress is not None and (type(progress) is not int or not 0 <= progress <= 100):
            return
        with self.lock:
            self.stage, self.progress = stage, progress

    def send(self) -> None:
        with self.lock:
            payload = {"job_id": self.job["id"], "stage": self.stage, "progress": self.progress}
            if self.job["direction"] in ("nodequality", "tcpquality"):
                payload["direction"] = self.job["direction"]
        try:
            self.requester(self.config_path, "/heartbeat", payload)
        except (OSError, ValueError, TypeError):
            # An unavailable endpoint never causes the worker to rerun a probe.
            pass

    def loop(self) -> None:
        while not self.stopping.wait(self.interval):
            self.send()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.stopping.set()
        self.thread.join(timeout=1)


def acknowledge_failure(config_path: Path, active_path: Path, active: dict,
                        requester: Any, *, interrupted: bool) -> bool:
    """Retain the non-replay marker until its fixed failure is acknowledged."""
    active.update(stage="interrupted" if interrupted else "failed", failure_acknowledged=False)
    save_pending(active_path, active)
    payload = {"job_id": active["job"]["id"], "error": "节点采集进程中断" if interrupted else "节点 NextTrace 采集或本地结果保存失败"}
    if active["job"]["direction"] == "nodequality":
        payload.update(direction="nodequality", error="节点采集进程中断" if interrupted else "节点 NodeQuality 采集或本地结果保存失败")
    elif active["job"]["direction"] == "tcpquality":
        payload.update(direction="tcpquality", error="节点采集进程中断" if interrupted else "节点 TcpQuality 采集或本地结果保存失败")
    if interrupted:
        payload["reason"] = "interrupted"
    statuses: list[int] = []
    try:
        if requester is request_json:
            response = requester(config_path, "/job-result", payload, status_out=statuses)
        else:
            response = requester(config_path, "/job-result", payload)
    except (OSError, ValueError, TypeError):
        response = None
    if response is not None or any(status in (400, 409) for status in statuses):
        active["failure_acknowledged"] = True
        save_pending(active_path, active)
        return True
    return False


def run_once(config_path: Path, binary: str, state_dir: Path,
             *, requester: Any = request_json, nodequality_collector: Any = None,
             tcpquality_collector: Any = None) -> str:
    """Retry persisted output before claiming another job; never repeat probes."""
    pending_path, active_path = state_dir / "pending.json", state_dir / "active.json"
    try:
        pending = load_pending(pending_path)
        active = load_active(active_path)
    except (OSError, ValueError, TypeError):
        # Do not silently discard an unreadable report and run the task again.
        return "pending_invalid"
    if pending is not None and active is not None and pending["job"] != active["job"]:
        return "pending_invalid"
    if pending is None and active is not None:
        if active["stage"] in {"collecting", "upload_pending"}:
            # The previous process stopped before a durable report existed.
            # Report interruption; never begin the same probes after restart.
            acknowledge_failure(config_path, active_path, active, requester, interrupted=True)
            return "interrupted" if active.get("failure_acknowledged") else "interruption_pending"
        if active["stage"] in {"failed", "interrupted"} and not active.get("failure_acknowledged"):
            acknowledged = acknowledge_failure(config_path, active_path, active, requester,
                                                interrupted=active["stage"] == "interrupted")
            return active["stage"] if acknowledged else "interruption_pending"
    if pending is None:
        capabilities = ["nodequality"]
        if tcpquality_collector is not None or tcpquality.available(binary):
            capabilities.append("tcpquality")
        # A v1.5.x hub rejects unknown capabilities before claiming any job.
        # Only retry a definite protocol rejection, never an ambiguous timeout.
        if requester is request_json and "tcpquality" in capabilities:
            statuses = []
            response = requester(config_path, "/poll", {"capabilities": capabilities}, status_out=statuses)
            if response is None and statuses and statuses[-1] == 400:
                capabilities = ["nodequality"]
                response = requester(config_path, "/poll", {"capabilities": capabilities})
        else:
            response = requester(config_path, "/poll", {"capabilities": capabilities})
        if response is None:
            return "offline"
        job = valid_job(response.get("job"))
        if job is None:
            # An old panel may still hand out legacy work. Release that
            # lease explicitly so it cannot block a queued official report.
            previous = valid_job(response.get("job"), persisted=True)
            if previous is not None and previous["direction"] == "return":
                requester(config_path, "/job-result", {"job_id": previous["id"], "error": "旧版线路检测已停用"})
            return "idle"
        if job["direction"] not in capabilities:
            return "idle"
        if active is not None and active["job"] == job:
            # A stale/lost claim response must never repeat a completed attempt.
            if active["stage"] == "completed":
                return "already_completed"
            acknowledge_failure(config_path, active_path, active, requester, interrupted=True)
            return "interrupted"
        active = {"schema": 1, "job": job, "stage": "collecting", "progress": 0,
                  "started_at": datetime.now(timezone.utc).isoformat()}
        try:
            # Claim intent is durable before the first probe process starts.
            save_pending(active_path, active)
            with JobHeartbeat(config_path, job, requester) as heartbeat:
                def progress(stage: str, value: int) -> None:
                    if stage != "collecting" or type(value) is not int or not 0 <= value <= 100:
                        return
                    active.update(stage=stage, progress=value)
                    save_pending(active_path, active)
                    heartbeat.update(stage, value)
                if job["direction"] == "nodequality":
                    if nodequality_collector is None:
                        from nodequality_report import collect_report as nodequality_collector
                    results_root = state_dir / "nodequality-results"
                    results_root.mkdir(mode=0o700, parents=True, exist_ok=True)
                    report = nodequality_collector(results_root / job["id"],
                                                   timeout=7200, progress_callback=progress)
                    if (not isinstance(report, dict) or report.get("kind") != "nodequality"
                            or report.get("schema") != 1
                            or len(json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf8")) > 24 * 1024 * 1024):
                        raise ValueError("Invalid NodeQuality collector output")
                elif job["direction"] == "tcpquality":
                    collect_tcp = tcpquality_collector or tcpquality.collect_report
                    report = tcpquality.validate_report(collect_tcp(
                        state_dir, binary, timeout=1800, progress_callback=progress))
                else:
                    raise ValueError("Unsupported worker job")
                pending = {"job": job, "report": report}
                save_pending(pending_path, pending)
                active.update(stage="upload_pending", progress=100)
                save_pending(active_path, active)
                heartbeat.update("upload_pending", 100)
        except Exception:
            # Never include executable exceptions or command text in the report.
            acknowledge_failure(config_path, active_path, active, requester, interrupted=False)
            return "failed"
    checked_at = pending["report"].get("checked_at")
    expired = False
    if isinstance(checked_at, str):
        try:
            checked = datetime.fromisoformat(checked_at.replace("Z", "+00:00"))
            expired = (checked.tzinfo is None or
                       abs((datetime.now(timezone.utc) - checked).total_seconds()) >
                       (3 * 3600 if pending["job"]["direction"] == "nodequality" else 3600))
        except ValueError:
            expired = True
    if expired:
        active = active or {"schema": 1, "job": pending["job"], "stage": "upload_pending"}
        acknowledge_failure(config_path, active_path, active, requester, interrupted=False)
        pending_path.unlink(missing_ok=True)
        return "expired"
    statuses: list[int] = []
    active = active or {"schema": 1, "job": pending["job"], "stage": "upload_pending", "progress": 100}
    save_pending(active_path, active)
    with JobHeartbeat(config_path, pending["job"], requester) as heartbeat:
        heartbeat.update("upload_pending", 100)
        # Persisted retries renew the upload phase but never collect again.
        heartbeat.send()
        suffix = {"return": "", "nodequality": "/nodequality/report",
                  "tcpquality": "/tcpquality/report"}[pending["job"]["direction"]]
        payload = {"job_id": pending["job"]["id"], "report": pending["report"]}
        if requester is request_json:
            uploaded = requester(config_path, suffix, payload, status_out=statuses) is not None
        else:
            uploaded = requester(config_path, suffix, payload) is not None
    if uploaded:
        active.update(stage="completed", progress=100)
        save_pending(active_path, active)
        pending_path.unlink(missing_ok=True)
        return "completed"
    if any(status in (400, 409) for status in statuses):
        acknowledge_failure(config_path, active_path, active, requester, interrupted=False)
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
    """Keep IPPure work responsive during a long report job."""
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
    parser.add_argument("--nexttrace", default="/opt/yunshao-route/nexttrace")
    parser.add_argument("--state-dir", type=Path, default=Path("/opt/yunshao-route/state"))
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--once", action="store_true", help="Poll once for diagnostics")
    args = parser.parse_args()
    if not 5 <= args.interval <= 300:
        parser.error("--interval must be 5–300 seconds")
    binary = str(Path(args.nexttrace).resolve())
    try:
        agent_endpoint_and_token(args.agent_config)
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
