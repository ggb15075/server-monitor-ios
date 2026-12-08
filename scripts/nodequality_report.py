"""Run the complete official NodeQuality script once and retain its real upload.

The downloaded script is unchanged. A private curl shim captures only its exact
five-argument official upload, then sends the identical bytes once. Every other
curl invocation is exec'd unchanged. Importing this module performs no I/O.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from typing import Any
import urllib.parse
import urllib.request
import zipfile


SCRIPT_URL = "https://run.NodeQuality.com"
SCRIPT_REDIRECT = "https://raw.githubusercontent.com/LloydAsp/NodeQuality/refs/heads/main/NodeQuality.sh"
UPLOAD_URL = "https://api.nodequality.com/api/v1/record"
UPLOAD_ARGS = ("-X", "POST", "--data-binary", "@-", UPLOAD_URL)
MODULE_FILES = ("hardware_quality.json", "ip_quality.json", "net_quality.json", "backroute_trace.json")
MAX_SCRIPT = 512 * 1024
MAX_ARCHIVE = 16 * 1024 * 1024
MAX_ENCODED = (MAX_ARCHIVE * 4 // 3) + 2 * 1024 * 1024
MAX_EXPANDED = 16 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
MAX_REPORT = 24 * 1024 * 1024
MAX_RESPONSE = 256 * 1024
MAX_CONSOLE = 16 * 1024 * 1024


class NodeQualityError(ValueError):
    """A public-safe error; original artifacts remain in the private directory."""


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        os.chmod(path, 0o600)
        stream.write(data)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def _strict_json(text: str) -> Any:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    def constant(_value):
        raise ValueError("non-finite JSON number")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=constant)


class _OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if newurl not in (SCRIPT_URL, SCRIPT_URL + "/", SCRIPT_REDIRECT):
            raise NodeQualityError("NodeQuality 脚本重定向地址发生变化，未开始检测。")
        return super().redirect_request(request, fp, code, message, headers, newurl)


def _download_script() -> bytes:
    request = urllib.request.Request(SCRIPT_URL, headers={"User-Agent": "YunShao-NodeQuality/1"})
    try:
        with urllib.request.build_opener(_OfficialRedirect()).open(request, timeout=30) as response:
            if response.geturl() not in (SCRIPT_URL, SCRIPT_URL + "/", SCRIPT_REDIRECT):
                raise NodeQualityError("NodeQuality 脚本来源发生变化，未开始检测。")
            data = response.read(MAX_SCRIPT + 1)
    except (OSError, UnicodeError) as error:
        raise NodeQualityError("无法读取官方 NodeQuality 脚本，未开始检测。") from error
    if len(data) > MAX_SCRIPT:
        raise NodeQualityError("官方 NodeQuality 脚本超过大小上限，未开始检测。")
    return data


def _validate_script(data: bytes) -> None:
    # Fail before probes if the capture contract changes upstream. The actual
    # bytes and SHA are retained; this check does not rewrite the script.
    try:
        text = data.decode("utf8")
    except UnicodeError as error:
        raise NodeQualityError("官方 NodeQuality 脚本编码无效，未开始检测。") from error
    upload = r"base64 \$work_dir/result\.zip \| curl -X POST\s+--data-binary @- \$uploadAPI"
    reads = ("run_hardware_quality_test", "run_ip_quality_test", "run_net_quality_test", "run_net_trace_test")
    if (len(data) > MAX_SCRIPT or not text.startswith("#!/bin/bash")
            or 'uploadAPI="' + UPLOAD_URL + '"' not in text
            or len(re.findall(upload, text)) != 1
            or any(text.count("read " + name) != 1 for name in reads)
            or any(name not in text for name in MODULE_FILES)):
        raise NodeQualityError("官方 NodeQuality 脚本接口已变化，未开始检测。")


def _valid_report_url(value: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(value)
        return (parts.scheme == "https" and parts.hostname == "nodequality.com"
                and parts.netloc.lower() == "nodequality.com" and not parts.query and not parts.fragment
                and re.fullmatch(r"/r/[A-Za-z0-9]{32}", parts.path) is not None)
    except ValueError:
        return False


def report_url(response: str) -> str:
    """Accept an explicit official URL, never manufacture one from a token.

    The public shell prints the upload response unchanged, without specifying a
    response schema. Handle its real text or JSON while rejecting explicit
    failure flags. Fixtures in tests are synthetic, not copied from a blocked
    official record API.
    """
    strings = [response]
    try:
        parsed = _strict_json(response)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        if parsed.get("success") is False or parsed.get("ok") is False or parsed.get("status") in ("error", "failed", "failure"):
            raise NodeQualityError("官方 NodeQuality 上传未确认成功，已保留原始响应。")
        stack = [parsed]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, str):
                strings.append(item)
    elif parsed is None and re.search(r"(?i)\b(?:error|failed|failure|forbidden)\b|失败|错误", response):
        raise NodeQualityError("官方 NodeQuality 上传未确认成功，已保留原始响应。")
    candidates = set()
    for text in strings:
        for candidate in re.findall(r'https?://[^\s<>"\'\\]+', text):
            candidate = candidate.rstrip(".,;，。；）)")
            if _valid_report_url(candidate):
                candidates.add(candidate)
    if len(candidates) != 1:
        raise NodeQualityError("官方上传响应没有确认唯一报告链接，已保留产物且不会重测。")
    return candidates.pop()


def parse_archive(encoded: bytes) -> tuple[bytes, dict, dict, dict]:
    """Read flat ZIP entries in memory. Preserve every JSON field and log byte."""
    if len(encoded) > MAX_ENCODED:
        raise NodeQualityError("NodeQuality 原始报告超过大小上限，未截断数据。")
    try:
        archive = base64.b64decode(b"".join(encoded.split()), validate=True)
        if len(archive) > MAX_ARCHIVE:
            raise ValueError("archive too large")
        modules, logs, statuses = {}, {}, {}
        with zipfile.ZipFile(io.BytesIO(archive)) as source:
            entries = source.infolist()
            if not entries or len(entries) > 32 or len({item.filename for item in entries}) != len(entries):
                raise ValueError("ambiguous archive entries")
            if sum(item.file_size for item in entries) > MAX_EXPANDED:
                raise ValueError("expanded archive too large")
            for item in entries:
                name = item.filename
                mode = item.external_attr >> 16
                if (not re.fullmatch(r"[A-Za-z0-9_-]+\.(?:json|log)", name)
                        or item.is_dir() or stat.S_ISLNK(mode) or (mode and stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                        or item.flag_bits & 1 or item.file_size > MAX_FILE):
                    raise ValueError("unsafe archive entry")
                data = source.read(item)  # ZIP CRC is checked here.
                if len(data) != item.file_size:
                    raise ValueError("entry size changed")
                text = data.decode("utf8")
                if name.endswith(".log"):
                    logs[name] = text
                else:
                    try:
                        modules[name] = _strict_json(text)
                        if not isinstance(modules[name], (dict, list)):
                            raise ValueError("module is not structured JSON")
                        statuses[name] = {"status": "available", "log_file": name[:-5] + ".log"}
                    except (ValueError, RecursionError):
                        modules[name] = None
                        statuses[name] = {"status": "invalid", "log_file": name[:-5] + ".log"}
        for name in MODULE_FILES:
            if name not in modules:
                modules[name] = None
                statuses[name] = {"status": "missing", "log_file": name[:-5] + ".log"}
        if not any(statuses[name]["status"] == "available" for name in MODULE_FILES):
            raise ValueError("no valid official module")
        return archive, modules, logs, statuses
    except (ValueError, UnicodeError, OSError, RuntimeError, binascii.Error, zipfile.BadZipFile, NotImplementedError) as error:
        raise NodeQualityError("NodeQuality 原始压缩报告无效或超限，未截断且不会重测。") from error


def assemble_report(directory: Path, script_sha256: str, exit_code: int) -> dict:
    """An official cleanup exit of 1 may succeed; captures decide the result."""
    try:
        if (directory / "upload-duplicate.json").exists():
            raise ValueError("repeated upload attempted")
        upload = _strict_json((directory / "upload-result.json").read_text(encoding="utf8"))
        if upload.get("exit_code") != 0:
            raise ValueError("official upload failed")
        response = (directory / "upload-response.txt").read_bytes()
        if len(response) > MAX_RESPONSE:
            raise ValueError("response too large")
        response_text = response.decode("utf8")
        url = report_url(response_text)
        archive, modules, logs, statuses = parse_archive((directory / "upload.base64").read_bytes())
        result = {"schema": 1, "kind": "nodequality", "checked_at": _stamp(),
                  "script": {"url": SCRIPT_URL, "sha256": script_sha256},
                  "official_report_url": url, "modules": modules, "logs": logs,
                  "module_status": statuses, "archive_sha256": hashlib.sha256(archive).hexdigest(),
                  "upload_response": response_text}
        if len(_json_bytes(result)) > MAX_REPORT:
            raise ValueError("complete report too large")
        _write(directory / "result.zip", archive)
        _write(directory / "report.json", _json_bytes(result))
        _write(directory / "completed.json", _json_bytes({"at": _stamp(), "script_exit_code": exit_code,
                                                         "report_sha256": hashlib.sha256(_json_bytes(result)).hexdigest()}))
        return result
    except NodeQualityError:
        raise
    except (OSError, ValueError, RecursionError) as error:
        raise NodeQualityError("NodeQuality 未取得有效完整报告，原始产物已保留且不会重测。") from error


def _stop_group(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    # Also kill descendants left behind after a parent/trap has already exited.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=10)


def _run_script(script: Path, directory: Path, timeout: float, env: dict) -> int:
    # Unbuffered handles keep tell() aligned with writes made by the child.
    with (directory / "stdout.log").open("xb", buffering=0) as stdout, (directory / "stderr.log").open("xb", buffering=0) as stderr:
        os.chmod(stdout.name, 0o600)
        os.chmod(stderr.name, 0o600)
        process = subprocess.Popen(["/bin/bash", str(script)], stdin=subprocess.PIPE, stdout=stdout,
                                   stderr=stderr, cwd=directory / "work", env=env, start_new_session=True)
        deadline = time.monotonic() + timeout
        try:
            try:
                process.stdin.write(b"\n\n\n\n")  # All four official defaults, no fast/low mode.
                process.stdin.close()
            except BrokenPipeError:
                pass
            while process.poll() is None:
                if time.monotonic() >= deadline or stdout.tell() > MAX_CONSOLE or stderr.tell() > MAX_CONSOLE:
                    raise NodeQualityError("NodeQuality 检测超时或日志超限，已停止且不会自动重测。")
                try:
                    process.wait(timeout=min(1, max(0.01, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    pass
            if stdout.tell() > MAX_CONSOLE or stderr.tell() > MAX_CONSOLE:
                raise NodeQualityError("NodeQuality 日志超限，已保留现场且不会自动重测。")
            return process.returncode
        finally:
            _stop_group(process)


def _require_runtime() -> None:
    if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise NodeQualityError("完整 NodeQuality 检测需要现有 Linux 节点的 root 运行环境。")


def collect_report(output_dir, timeout=7200, progress_callback=None) -> dict:
    """Execute one fixed complete benchmark in a new private directory.

    An existing directory is an outstanding/successful attempt, never a reason
    to replay a benchmark or upload. The worker's durable pending state handles
    delivery retries separately.
    """
    _require_runtime()
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 1 <= timeout <= 7200:
        raise NodeQualityError("NodeQuality 检测时限无效。")
    directory = Path(output_dir).absolute()
    if directory.exists() or directory.is_symlink():
        raise NodeQualityError("该 NodeQuality 检测已经开始，保留现场且不会重复执行。")
    curl = shutil.which("curl")
    if not curl or not Path("/bin/bash").is_file() or any(char.isspace() for char in sys.executable):
        raise NodeQualityError("节点缺少完整 NodeQuality 检测运行依赖。")
    directory.mkdir(parents=True, mode=0o700)
    os.chmod(directory, 0o700)
    _write(directory / "intent.json", _json_bytes({"state": "started", "at": _stamp(), "script_url": SCRIPT_URL}))
    if progress_callback:
        progress_callback("collecting", 0)
    script_data = _download_script()
    script_sha = hashlib.sha256(script_data).hexdigest()
    script = directory / "NodeQuality.sh"
    _write(script, script_data)
    _write(directory / "script.json", _json_bytes({"url": SCRIPT_URL, "sha256": script_sha}))
    _validate_script(script_data)
    tools = directory / "tools"
    tools.mkdir(mode=0o700)
    (directory / "work").mkdir(mode=0o700)
    shim = tools / "curl"
    # Python shebang and run_path use literal local paths, never shell text.
    launcher = ("#!" + sys.executable + "\nimport runpy, sys\nsys.argv.insert(1, '--curl-shim')\n"
                "runpy.run_path(" + repr(str(Path(__file__).resolve())) + ", run_name='__main__')\n")
    _write(shim, launcher.encode("utf8"))
    shim.chmod(0o700)
    env = {key: value for key, value in os.environ.items()
           if key not in {"BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH"} and not key.startswith("BASH_FUNC_")}
    env.update(PATH=str(tools) + ":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
               LC_ALL="C.UTF-8", TERM="dumb", YUNSHAO_NQ_CAPTURE=str(directory), YUNSHAO_NQ_CURL=str(Path(curl).resolve()))
    if progress_callback:
        progress_callback("collecting", 5)
    exit_code = _run_script(script, directory, timeout, env)
    if progress_callback:
        progress_callback("collecting", 95)
    report = assemble_report(directory, script_sha, exit_code)
    if progress_callback:
        progress_callback("collecting", 100)
    return report


def _curl_shim(arguments: list[str]) -> int:
    """Called only by the private PATH executable; never retries the upload."""
    real_curl = os.environ["YUNSHAO_NQ_CURL"]
    if tuple(arguments) != UPLOAD_ARGS:
        os.execv(real_curl, [real_curl, *arguments])
        return 127
    directory = Path(os.environ["YUNSHAO_NQ_CAPTURE"])
    try:
        _write(directory / "upload-intent.json", _json_bytes({"at": _stamp(), "url": UPLOAD_URL}))
    except FileExistsError:
        try:
            _write(directory / "upload-duplicate.json", _json_bytes({"at": _stamp()}))
        except FileExistsError:
            pass
        return 125
    try:
        with (directory / "upload.base64").open("xb") as capture:
            os.chmod(capture.name, 0o600)
            total = 0
            while True:
                data = sys.stdin.buffer.read(64 * 1024)
                if not data:
                    break
                total += len(data)
                if total > MAX_ENCODED:
                    return 125
                capture.write(data)
        with (directory / "upload.base64").open("rb") as capture, (directory / "upload-response.txt").open("xb") as response:
            os.chmod(response.name, 0o600)
            process = subprocess.Popen([real_curl, *arguments], stdin=capture, stdout=subprocess.PIPE)
            total = 0
            try:
                while True:
                    data = process.stdout.read(4096)
                    if not data:
                        break
                    total += len(data)
                    if total > MAX_RESPONSE:
                        process.kill()
                        return 125
                    response.write(data)
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                exit_code = process.wait()
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()
        _write(directory / "upload-result.json", _json_bytes({"at": _stamp(), "exit_code": exit_code}))
        return exit_code
    except (OSError, ValueError):
        return 125


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--curl-shim":
        raise SystemExit(_curl_shim(sys.argv[2:]))
    raise SystemExit("This fixed collector is invoked by the existing node worker only.")
