import hashlib
import importlib.util
import io
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("netquality_route", SCRIPTS / "netquality_route.py")
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)


class NetQualityRouteTests(unittest.TestCase):
    def test_vendor_function_is_the_pinned_unmodified_upstream_function(self):
        vendor = adapter.checked_vendor()
        raw = vendor.read_bytes()
        function = raw[raw.index(b"nexttrace_route(){\n"):raw.index(b'\nnexttrace_route "$@"')]
        self.assertEqual(hashlib.sha256(function).hexdigest(), adapter.FUNCTION_SHA256)
        self.assertNotIn(b"59.43", function)
        self.assertNotIn(b"get_route_mode", function)
        manifest = json.loads((vendor.parent / "UPSTREAM.json").read_text())
        self.assertEqual(manifest["upstream_commit"], adapter.UPSTREAM_COMMIT)
        self.assertEqual(manifest["function_sha256"], adapter.FUNCTION_SHA256)

    def test_upstream_table_keeps_provider_cn2_and_actual_163_as_separate_evidence(self):
        raw = ("|0|5|154.5ms|59.43.182.85||[CT-CN2]|中国 北京 中国电信/CN2|\n"
               "|0|6|160.25ms|202.96.134.133|AS4134|[CHINANET]|中国 上海 电信|\n")
        path = adapter.parse_pipe(raw, "电信", adapter.HOSTNAMES[0], target_ip="202.96.134.133", city="上海")
        self.assertEqual(path["evidence"], ["AS4134"])
        self.assertEqual(path["cn2_evidence"], "provider_annotation")
        self.assertIn("ASN 未返回", path["label"])
        self.assertIn("AS4134", path["label"])
        self.assertIsNone(path["hops"][0]["asn"])
        self.assertEqual(path["hops"][0]["rtt_ms"], 154.5)
        self.assertTrue(path["reached_target"])

    def test_malformed_private_wrong_index_and_reversed_rows_cannot_invent_asn(self):
        raw = ("|1|1|12ms|59.43.1.1|AS4809||wrong target|\n"
               "|0|1|12ms|10.0.0.1|AS4809||CN2|\n"
               "|0|3|bad|59.43.182.85|||中国电信/CN2|\n"
               "|0|2|1ms|8.8.8.8|AS4809||out of order|\n"
               "|0|4|1ms|2001:4860:4860::8888|AS4809||IPv6|\n")
        path = adapter.parse_pipe(raw, "电信", adapter.HOSTNAMES[0], target_ip="8.8.8.8", city="上海")
        self.assertEqual(path["evidence"], [])
        self.assertEqual(len(path["hops"]), 2)
        self.assertEqual(path["cn2_evidence"], "provider_annotation")
        self.assertFalse(path["reached_target"])

    def test_address_fallback_and_conflicting_asn_stay_distinct(self):
        inferred = adapter.parse_pipe("|0|1|1ms|59.43.1.1|||unknown|", "电信", adapter.HOSTNAMES[0])
        self.assertEqual(inferred["cn2_evidence"], "address_inferred")
        conflict = adapter.parse_pipe("|0|1|1ms|59.43.1.1|AS4134||CN2|", "电信", adapter.HOSTNAMES[0])
        self.assertEqual(conflict["cn2_evidence"], "none")
        observed = adapter.parse_pipe("|0|1|1ms|59.43.1.1|AS4809||CN2|", "电信", adapter.HOSTNAMES[0])
        self.assertEqual(observed["cn2_evidence"], "observed_asn")
        bracket = adapter.parse_pipe("|0|1|1ms|59.43.1.1||[CT-CN2]|中国 电信|", "电信", adapter.HOSTNAMES[0])
        self.assertEqual(bracket["cn2_evidence"], "provider_annotation")

    def test_outer_timeout_kills_the_entire_collector_process_group(self):
        class Process:
            pid = 43210
            returncode = -adapter.KILL_SIGNAL
            calls = 0
            def communicate(self, timeout):
                self.calls += 1
                if self.calls == 1:
                    raise subprocess.TimeoutExpired("fake", timeout)
                return "partial output", "diagnostics"
        process = Process()
        with patch.object(adapter.os, "name", "posix"), patch.object(adapter.subprocess, "Popen", return_value=process) as popen, patch.object(adapter.os, "killpg", create=True) as killpg:
            result = adapter._run(["/bin/bash", "fixed-module"], {"PATH": "/private:/usr/bin:/bin"}, 600)
        killpg.assert_called_once_with(process.pid, adapter.KILL_SIGNAL)
        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(result.returncode, -adapter.KILL_SIGNAL)

    def test_timeout_shim_rejects_every_unexpected_command(self):
        for args in ([], ["sleep", "50"], ["-s", "SIGKILL", "50", "sh", "-c", "echo unsafe"]):
            self.assertEqual(adapter._timeout_shim(args), 125)

    def test_timeout_shim_preserves_raw_attempt_and_fixed_nexttrace_arguments(self):
        raw = b"traceroute to target\n5 59.43.182.85 China Telecom/CN2\n"
        class Process:
            returncode = 0
            def communicate(self, timeout):
                self.timeout = timeout
                return raw, None
        class Output:
            buffer = io.BytesIO()
        process, output = Process(), Output()
        arguments = ["-s", "SIGKILL", "50", "nexttrace", "-p", "80", "-q", "8",
                     "-4", "--tcp", "--psize", "1400", "202.96.134.133"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raw.txt"
            with patch.dict(adapter.os.environ, {"YUNSHAO_ROUTE_RAW": str(path)}), patch.object(
                    adapter.shutil, "which", return_value="/private/nexttrace"), patch.object(
                    adapter.subprocess, "Popen", return_value=process) as popen, patch.object(
                    adapter.sys, "stdout", output):
                self.assertEqual(adapter._timeout_shim(arguments), 0)
            self.assertEqual(path.read_bytes(), raw + b"\n")
        self.assertEqual(output.buffer.getvalue(), raw)
        self.assertEqual(process.timeout, 50)
        self.assertEqual(popen.call_args.args[0], ["/private/nexttrace", *arguments[4:]])
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("start_new_session", popen.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
