from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import collect_ip_quality as collector

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)


class CollectIPQualityTests(unittest.TestCase):
    def test_fixed_direct_endpoint_family_tls_and_resource_limits(self):
        calls = []
        def run(command, **kwargs):
            calls.append((command, kwargs))
            output = Path(command[command.index("--output") + 1])
            output.write_text(json.dumps({"ip": "1.1.1.1", "fraudScore": 0,
                                          "isResidential": False, "isBroadcast": True}), encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "200", "")
        report = collector.collect_report([4], runner=run, clock=lambda: NOW)
        self.assertEqual(report, {"schema": 1, "checked_at": "2026-12-07T15:00:00Z", "addresses": [
            {"version": 4, "status": "ok", "data": {"ip": "1.1.1.1", "score": 0,
                "residential": False, "broadcast": True}}]})
        command, kwargs = calls[0]
        self.assertEqual(command[-1], collector.ENDPOINT)
        self.assertEqual(command[command.index("--noproxy") + 1], "*")
        self.assertEqual(command[command.index("--proto") + 1], "=https")
        self.assertEqual(command[command.index("--max-redirs") + 1], "0")
        self.assertEqual(command[command.index("--max-filesize") + 1], str(collector.MAX_BODY))
        self.assertIn("--ipv4", command)
        self.assertNotIn("--location", command)
        self.assertNotIn("--insecure", command)
        self.assertEqual(kwargs["timeout"], 25)
        self.assertFalse(Path(command[command.index("--output") + 1]).exists())

    def test_each_family_is_separate_and_missing_ipv6_is_unknown(self):
        def run(command, **kwargs):
            if "--ipv6" in command:
                raise subprocess.TimeoutExpired(command, 25)
            Path(command[command.index("--output") + 1]).write_text(
                '{"ip":"8.8.8.8","fraudScore":12,"isResidential":true}', encoding="utf-8")
            return subprocess.CompletedProcess(command, 0, "200", "")
        result = collector.collect_report([6, 4], runner=run, clock=lambda: NOW)
        self.assertEqual(result["addresses"][0]["data"]["broadcast"], None)
        self.assertEqual(result["addresses"][1], {"version": 6, "status": "error", "data": None})

    def test_upstream_flags_are_strict_and_missing_values_do_not_become_false(self):
        data = collector.normalize({"ip": "1.1.1.1", "fraudScore": 10,
                                    "isResidential": "false", "isBroadcast": 0}, 4)
        self.assertEqual(data["score"], 10)
        self.assertIsNone(data["residential"])
        self.assertIsNone(data["broadcast"])
        for score in [True, -1, 101, float("inf"), float("nan"), "0"]:
            data = collector.normalize({"ip": "1.1.1.1", "fraudScore": score, "isResidential": False}, 4)
            self.assertIsNone(data["score"])
            self.assertFalse(data["residential"])

    def test_untrusted_versions_addresses_and_absent_attributes_are_rejected(self):
        for value in [[], [4, 4], [True], ["4"], [4, 6, 4], [5], "4"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                collector.collect_report(value)
        for ip, version in [("127.0.0.1", 4), ("10.1.1.1", 4), ("::1", 6),
                            ("1.1.1.1", 6), ("2606:4700:4700::1111", 4),
                            ("fe80::1%eth0", 6), (1234, 4)]:
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                collector.normalize({"ip": ip, "fraudScore": 12}, version)
        with self.assertRaises(ValueError):
            collector.normalize({"ip": "1.1.1.1"}, 4)

    def test_redirect_non_json_and_oversized_responses_remain_error(self):
        for code, body in [("302", '{}'), ("200", '<html>blocked</html>'),
                           ("200", "x" * (collector.MAX_BODY + 1)), ("403", '{}')]:
            def run(command, **kwargs):
                Path(command[command.index("--output") + 1]).write_text(body, encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, code, "")
            report = collector.collect_report([4], runner=run, clock=lambda: NOW)
            self.assertEqual(report["addresses"], [{"version": 4, "status": "error", "data": None}])


if __name__ == "__main__":
    unittest.main()
