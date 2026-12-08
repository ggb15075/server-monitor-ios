"""Offline fixtures only: no official benchmark or upload runs in these tests."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import nodequality_report as nq


URL = "https://nodequality.com/r/" + "A1" * 16


def archive(entries=None):
    # Explicitly synthetic values, not a fixture from the inaccessible record API.
    entries = entries if entries is not None else {
        name: json.dumps({"synthetic_fixture": True, "unknown": {"nested": [False, None, {"future": "完整原字段"}]}}, ensure_ascii=False)
        for name in nq.MODULE_FILES}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as output:
        for name, data in entries.items():
            output.writestr(name, data)
    raw = stream.getvalue()
    return base64.encodebytes(raw), raw


class CapturingInput(io.BytesIO):
    def close(self):
        self.saved = self.getvalue()
        super().close()


class Output:
    def __init__(self):
        self.buffer = io.BytesIO()


class FakeUpload:
    def __init__(self, response, code=0):
        self.stdout = io.BytesIO(response)
        self.returncode = code
        self.killed = False

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True


class ArchiveTests(unittest.TestCase):
    def test_unknown_fields_and_all_original_logs_survive(self):
        values = {"new_unrecognized": {"a": [1, True, None, "内容"]}, "original": 42}
        encoded, original = archive({
            **{name: json.dumps(values, ensure_ascii=False) for name in nq.MODULE_FILES},
            "header_info.log": "\x1b[32m原始头部\r\n",
            "net_quality.log": "原始网络结果\n",
            "future_module.json": '{"unknown_module":{"all":[1,2,3]}}'})
        raw, modules, logs, statuses = nq.parse_archive(encoded)
        self.assertEqual(raw, original)
        for name in nq.MODULE_FILES:
            self.assertEqual(modules[name], values)
            self.assertEqual(statuses[name]["status"], "available")
        self.assertEqual(modules["future_module.json"], {"unknown_module": {"all": [1, 2, 3]}})
        self.assertEqual(logs["header_info.log"], "\x1b[32m原始头部\r\n")

    def test_partial_failure_is_visible_without_fabricated_data(self):
        encoded, _ = archive({"hardware_quality.json": '{"real_fixture_value":1}',
                              "ip_quality.json": "not-json", "ip_quality.log": "测试失败原文"})
        _, modules, logs, statuses = nq.parse_archive(encoded)
        self.assertIsNone(modules["ip_quality.json"])
        self.assertEqual(statuses["ip_quality.json"]["status"], "invalid")
        self.assertIsNone(modules["net_quality.json"])
        self.assertEqual(statuses["net_quality.json"]["status"], "missing")
        self.assertEqual(logs["ip_quality.log"], "测试失败原文")

    def test_archive_traversal_corruption_and_size_limits_fail(self):
        for encoded in (b"not-base64", base64.b64encode(b"not-a-zip"), archive({"../escape.json": "{}"})[0]):
            with self.subTest(encoded=encoded[:30]), self.assertRaises(nq.NodeQualityError):
                nq.parse_archive(encoded)
        with patch.object(nq, "MAX_FILE", 8), self.assertRaises(nq.NodeQualityError):
            nq.parse_archive(archive()[0])
        with self.assertRaises(nq.NodeQualityError):
            nq.parse_archive(archive({"header_info.log": "No JSON was produced"})[0])

    def test_symlink_and_duplicate_archive_entries_fail(self):
        for symlink in (False, True):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as output:
                if symlink:
                    item = zipfile.ZipInfo("hardware_quality.json")
                    item.create_system = 3
                    item.external_attr = (stat.S_IFLNK | 0o777) << 16
                    output.writestr(item, "outside")
                else:
                    output.writestr("hardware_quality.json", "{}")
                    with self.assertWarns(UserWarning):
                        output.writestr("hardware_quality.json", "{}")
            with self.subTest(symlink=symlink), self.assertRaises(nq.NodeQualityError):
                nq.parse_archive(base64.b64encode(stream.getvalue()))


class ResponseTests(unittest.TestCase):
    def test_explicit_url_in_original_text_or_nested_json(self):
        self.assertEqual(nq.report_url("Synthetic response: " + URL + "\n"), URL)
        self.assertEqual(nq.report_url(json.dumps({"success": True, "future": {"url": URL}})), URL)

    def test_tokens_failure_flags_and_non_official_urls_are_not_accepted(self):
        for response in (json.dumps({"success": True, "token": "A1" * 16}),
                         json.dumps({"success": False, "url": URL}),
                         "ERROR failed upload, reference: " + URL,
                         URL.replace("https://", "http://"), URL + "?secret=x", URL + "#fragment",
                         URL.replace("nodequality.com", "nodequality.com.evil.example"),
                         URL.replace("nodequality.com", "user@nodequality.com")):
            with self.subTest(response=response), self.assertRaises(nq.NodeQualityError):
                nq.report_url(response)


class CaptureTests(unittest.TestCase):
    def test_existing_attempt_is_never_downloaded_or_executed_again(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(nq, "_require_runtime"), \
                patch.object(nq, "_download_script") as download, patch.object(nq, "_run_script") as run:
            with self.assertRaises(nq.NodeQualityError):
                nq.collect_report(Path(temp))
            download.assert_not_called()
            run.assert_not_called()

    def test_exact_upload_is_forwarded_once_and_bytes_are_identical(self):
        encoded, _ = archive()
        stdout = Output()
        calls = []
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            real = str(Path(sys.executable).resolve())

            def spawn(args, **kwargs):
                calls.append((args, kwargs["stdin"].read()))
                return FakeUpload((URL + "\n").encode())

            with patch.dict(os.environ, {"YUNSHAO_NQ_CURL": real, "YUNSHAO_NQ_CAPTURE": str(directory)}), \
                    patch.object(nq.sys, "stdin", type("Input", (), {"buffer": io.BytesIO(encoded)})()), \
                    patch.object(nq.sys, "stdout", stdout), patch.object(nq.subprocess, "Popen", side_effect=spawn):
                self.assertEqual(nq._curl_shim(list(nq.UPLOAD_ARGS)), 0)
                self.assertEqual(nq._curl_shim(list(nq.UPLOAD_ARGS)), 125)
            self.assertEqual(calls, [([real, *nq.UPLOAD_ARGS], encoded)])
            self.assertEqual((directory / "upload.base64").read_bytes(), encoded)
            self.assertEqual(stdout.buffer.getvalue(), (URL + "\n").encode())
            self.assertTrue((directory / "upload-duplicate.json").is_file())

    def test_any_other_curl_arguments_are_execed_unchanged(self):
        args = ["-sL", "https://Net.Check.Place"]
        with patch.dict(os.environ, {"YUNSHAO_NQ_CURL": "/fixed/curl"}), \
                patch.object(nq.os, "execv", side_effect=RuntimeError("exec sentinel")) as execute:
            with self.assertRaisesRegex(RuntimeError, "exec sentinel"):
                nq._curl_shim(args)
            execute.assert_called_once_with("/fixed/curl", ["/fixed/curl", *args])

    def test_cleanup_exit_one_succeeds_only_with_real_capture_evidence(self):
        encoded, raw = archive()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "upload.base64").write_bytes(encoded)
            (directory / "upload-response.txt").write_text(URL, encoding="utf8")
            (directory / "upload-result.json").write_text('{"exit_code":0}', encoding="utf8")
            result = nq.assemble_report(directory, "a" * 64, 1)
            self.assertEqual(result["archive_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(result["script"], {"url": nq.SCRIPT_URL, "sha256": "a" * 64})
            self.assertEqual(result["official_report_url"], URL)
            self.assertEqual(result["upload_response"], URL)
            self.assertEqual(json.loads((directory / "completed.json").read_text())["script_exit_code"], 1)
        with tempfile.TemporaryDirectory() as temp, self.assertRaises(nq.NodeQualityError):
            nq.assemble_report(Path(temp), "a" * 64, 0)

    def test_failed_curl_or_duplicate_never_produces_success_report(self):
        for duplicate in (False, True):
            with tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                (directory / "upload.base64").write_bytes(archive()[0])
                (directory / "upload-response.txt").write_text(URL, encoding="utf8")
                (directory / "upload-result.json").write_text(json.dumps({"exit_code": 0 if duplicate else 22}), encoding="utf8")
                if duplicate:
                    (directory / "upload-duplicate.json").write_text("{}")
                with self.assertRaises(nq.NodeQualityError):
                    nq.assemble_report(directory, "a" * 64, 1)
                self.assertFalse((directory / "report.json").exists())

    def test_complete_report_over_limit_is_rejected_not_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            (directory / "upload.base64").write_bytes(archive()[0])
            (directory / "upload-response.txt").write_text(URL, encoding="utf8")
            (directory / "upload-result.json").write_text('{"exit_code":0}', encoding="utf8")
            with patch.object(nq, "MAX_REPORT", 40), self.assertRaises(nq.NodeQualityError):
                nq.assemble_report(directory, "a" * 64, 1)
            self.assertFalse((directory / "report.json").exists())
            self.assertTrue((directory / "upload.base64").exists())

    def test_script_gets_exactly_four_default_answers_and_private_process_group(self):
        process = FakeUpload(b"", 1)
        process.stdin = CapturingInput()
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(nq.subprocess, "Popen", return_value=process) as spawn, \
                patch.object(nq, "_stop_group") as stop:
            directory = Path(temp)
            (directory / "work").mkdir()
            self.assertEqual(nq._run_script(directory / "script.sh", directory, 5, {}), 1)
            self.assertEqual(process.stdin.saved, b"\n\n\n\n")
            self.assertTrue(spawn.call_args.kwargs["start_new_session"])
            self.assertEqual(spawn.call_args.args[0], ["/bin/bash", str(directory / "script.sh")])
            stop.assert_called_once_with(process)

    def test_timeout_stops_group_and_never_assembles_a_report(self):
        process = FakeUpload(b"", 0)
        process.stdin = CapturingInput()
        process.poll = lambda: None
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(nq.subprocess, "Popen", return_value=process), \
                patch.object(nq.time, "monotonic", side_effect=[100, 102]), \
                patch.object(nq, "_stop_group") as stop:
            directory = Path(temp)
            (directory / "work").mkdir()
            with self.assertRaises(nq.NodeQualityError):
                nq._run_script(directory / "script.sh", directory, 1, {})
            stop.assert_called_once_with(process)

    @unittest.skipUnless(os.name == "posix", "POSIX executable curl fixture")
    def test_real_shim_subprocess_streams_to_one_local_fake_curl(self):
        encoded, _ = archive()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            fake = directory / "fake-curl"
            received = directory / "received.base64"
            fake.write_text("#!" + sys.executable + "\nimport sys\nfrom pathlib import Path\n"
                            + "Path(" + repr(str(received)) + ").write_bytes(sys.stdin.buffer.read())\n"
                            + "sys.stdout.write(" + repr(URL + "\n") + ")\n", encoding="utf8")
            fake.chmod(0o700)
            env = dict(os.environ, YUNSHAO_NQ_CURL=str(fake), YUNSHAO_NQ_CAPTURE=str(directory))
            command = [sys.executable, nq.__file__, "--curl-shim", *nq.UPLOAD_ARGS]
            result = subprocess.run(command, input=encoded, capture_output=True, env=env, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, (URL + "\n").encode())
            self.assertEqual(received.read_bytes(), encoded)
            before = received.stat().st_mtime_ns
            duplicate = subprocess.run(command, input=encoded, capture_output=True, env=env, timeout=10)
            self.assertEqual(duplicate.returncode, 125)
            self.assertEqual(received.stat().st_mtime_ns, before)

    @unittest.skipUnless(os.name == "posix", "POSIX process group signals")
    def test_group_stop_also_kills_descendants_after_parent_exits(self):
        process = FakeUpload(b"", 1)
        process.pid = 12345
        with patch.object(nq.os, "killpg") as kill:
            nq._stop_group(process)
            self.assertEqual([call.args for call in kill.call_args_list], [(12345, signal.SIGTERM), (12345, signal.SIGKILL)])


if __name__ == "__main__":
    unittest.main()
