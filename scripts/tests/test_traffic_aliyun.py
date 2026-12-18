import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import traffic_aliyun as swas
from traffic_ledger import TrafficLedger


NOW = int(datetime(2026, 12, 17, tzinfo=timezone.utc).timestamp())
RESET = int(datetime(2026, 12, 31, 16, tzinfo=timezone.utc).timestamp())


def response(field, *items):
    return subprocess.CompletedProcess([], 0, json.dumps({field: list(items)}).encode())


def instances(flow):
    return response("Instances", {"InstanceId": "other", "ResourceSpec": {"Flow": 0}},
                    {"InstanceId": "selected", "RegionId": "cn-shanghai", "ResourceSpec": {"Flow": flow}})


def package(**overrides):
    return response("InstanceTrafficPackageUsages",
                    {"InstanceId": "other", "TrafficUsed": 5000},
                    {"InstanceId": "selected", "TrafficUsed": 10000, "TrafficPackageTotal": 20000,
                     "TrafficPackageRemaining": 10000, "TrafficOverflow": 0, **overrides})


class AliyunTrafficTests(unittest.TestCase):
    def setUp(self):
        self.ledger = Mock()
        run = patch.object(swas.subprocess, "run")
        self.run = run.start()
        self.addCleanup(run.stop)

    def sync(self, *results):
        self.run.side_effect = results
        swas.sync(self.ledger, "node", "cn-shanghai", "selected", "readonly", now=NOW)

    def test_fixed_plan_exact_instance_and_byte_counts(self):
        self.sync(instances(818.5), package(TrafficUsed="10000"))
        self.ledger.record_official.assert_called_once_with(
            "node", used_bytes=10000, limit_bytes=20000, next_reset=RESET, now=NOW, unit_base=1000)
        self.assertEqual(self.run.call_count, 2)
        for invocation, action in zip(self.run.call_args_list, ("ListInstances", "ListInstancesTrafficPackages")):
            self.assertEqual(invocation.args[0], ["aliyun", "swas-open", action, "--region", "cn-shanghai",
                             "--RegionId", "cn-shanghai", "--InstanceIds", '["selected"]', "--profile", "readonly"])
            self.assertEqual(invocation.kwargs["stderr"], subprocess.DEVNULL)

    def test_explicit_zero_only_marks_bandwidth_plan(self):
        for value in (0, 0.0, "0"):
            with self.subTest(flow=value):
                self.ledger.reset_mock()
                self.sync(instances(value))
                self.ledger.record_official.assert_called_once_with(
                    "node", used_bytes=None, limit_bytes=None, next_reset=None, now=NOW, unit_base=1000)

    def test_separately_billed_overflow(self):
        self.sync(instances("818"), package(TrafficUsed=20000, TrafficPackageRemaining=0, TrafficOverflow=123))
        self.assertEqual(self.ledger.record_official.call_args.kwargs["used_bytes"], 20123)

    def test_ambiguous_or_missing_plan_cannot_overwrite_previous_snapshot(self):
        selected = {"InstanceId": "selected", "ResourceSpec": {"Flow": 0}}
        for invalid in [instances(None), instances(False), instances(-1), instances("NaN"),
                        response("Instances", selected, selected), response("Instances", {"InstanceId": "other"}),
                        response("Instances", {"InstanceId": "selected", "ResourceSpec": {}}),
                        response("Instances", {**selected, "RegionId": "other"})]:
            with self.subTest(response=invalid), self.assertRaises(ValueError):
                self.sync(invalid)
        self.ledger.record_official.assert_not_called()

    def test_reject_inconsistent_partial_or_unavailable_package(self):
        for invalid in (package(InstanceId="other"), package(TrafficUsed=False), package(TrafficUsed=-5),
                        package(TrafficPackageRemaining=0), package(TrafficPackageTotal=0),
                        package(TrafficUsed="1.7"), package(TrafficOverflow=2),
                        subprocess.TimeoutExpired("aliyun", 30), FileNotFoundError(),
                        subprocess.CompletedProcess([], 0, b"{}"), subprocess.CompletedProcess([], 0, b"broken")):
            with self.subTest(response=invalid), self.assertRaises(ValueError):
                self.sync(instances(100), invalid)
        self.ledger.record_official.assert_not_called()

    def test_billing_month_uses_china_time_across_new_year(self):
        self.assertEqual(swas._next_month(RESET - 1), RESET)
        self.assertEqual(swas._next_month(RESET), RESET + 31 * 86400)

    def test_official_snapshot_is_visible_and_survives_failed_sync(self):
        self.ledger = TrafficLedger(":memory:")
        self.addCleanup(self.ledger.close)
        self.sync(instances(100), package())
        with self.assertRaises(ValueError):
            self.sync(instances(None))
        report = self.ledger.reports({"node"}, NOW)["node"]
        self.assertEqual((report["state"], report["used_bytes"], report["next_reset"]),
                         ("verified", 10000, RESET))
        self.sync(instances(0))
        self.assertEqual(self.ledger.reports({"node"}, NOW)["node"]["state"], "unlimited")
