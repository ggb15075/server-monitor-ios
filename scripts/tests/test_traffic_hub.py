import json
from pathlib import Path
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from route_hub import RouteHub, InvalidReport, Unauthorized
from traffic_ledger import TrafficLedger


class MeteringTests(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.meter = TrafficLedger(":memory:")
        self.addCleanup(self.meter.close)
        self.rpc = Mock()
        self.rpc.nodes.return_value = {"one": {"token": "example-agent"}, "two": {"token": "another-agent"}}
        self.rpc.caller.side_effect = lambda method, headers: [] if method == "admin:listClients" else {"one": {}}
        jobs = Mock()
        jobs.status.side_effect = lambda *args: {"jobs": []}
        self.hub = RouteHub(self.rpc, traffic=self.meter, jobs=jobs,
                            clock=lambda: datetime.fromtimestamp(self.now, timezone.utc))
        self.sample = dict(token="example-agent", interface="ens3", measured_at=self.now, tx_bytes=3, rx_bytes=7)
        self.plan = dict(uuid="one", used_bytes=15, limit_bytes=1000, direction="sum", unit_base=1000,
                         next_reset=self.now + 3600, timezone="UTC", monthly=True)

    def test_estimate_is_bound_to_authenticated_node(self):
        self.hub.traffic_record(self.sample)
        self.hub.traffic_calibrate({}, self.plan)
        self.now += 120
        self.hub.traffic_record(dict(self.sample, tx_bytes=10, rx_bytes=11, measured_at=self.now))
        self.hub.traffic_record(dict(self.sample, token="another-agent"))
        result = self.hub.status({}, None)
        self.assertEqual(set(result["traffic_reports"]), {"one"})
        self.assertEqual(result["traffic_reports"]["one"]["used_bytes"], 26)
        self.assertNotIn("example-agent", json.dumps(result))
        self.assertNotIn("interface", json.dumps(result))
        with self.assertRaises(Unauthorized):
            self.hub.traffic_calibrate({}, dict(self.plan, uuid="two"))
        with self.assertRaises(InvalidReport):
            self.hub.traffic_record(dict(self.sample, uuid="two"))
        with self.assertRaises(Unauthorized):
            self.hub.traffic_record(dict(self.sample, token="unknown-token"))

    def test_readonly_and_unknown_nodes_cannot_change_usage(self):
        with self.assertRaises(InvalidReport):
            self.hub.traffic_calibrate({}, self.plan)
        self.hub.traffic_record(self.sample)
        def visitor(method, headers):
            if method == "admin:listClients":
                raise Unauthorized("denied")
            return {"one": {}}
        self.rpc.caller.side_effect = visitor
        for identifier in (None, "one"):
            response = self.hub.status({}, identifier)
            self.assertFalse(response["can_run"])
            self.assertNotIn("traffic_reports", response)
            self.assertNotIn("traffic_reports_truncated", response)
        with self.assertRaises(Unauthorized):
            self.hub.traffic_calibrate({}, self.plan)
        self.assertEqual(self.meter.reports({"one"}, self.now)["one"]["state"], "uncalibrated")

    def test_bad_calibration_never_changes_the_ledger(self):
        self.hub.traffic_record(self.sample)
        for fields in [dict(unit_base=10), dict(extra=1), dict(direction="any"), dict(used_bytes=-1),
                       dict(monthly=1), dict(next_reset=self.now), dict(timezone="No/Zone")]:
            with self.assertRaises(InvalidReport):
                self.hub.traffic_calibrate({}, dict(self.plan, **fields))
        self.assertEqual(self.meter.reports({"one"}, self.now)["one"]["state"], "uncalibrated")

    def test_status_traffic_reports_are_bounded_for_large_visible_rosters(self):
        visible = {f"node-{index:03d}-" + ("x" * 118): {} for index in range(80)}
        self.rpc.caller.side_effect = lambda method, headers: [] if method == "admin:listClients" else visible
        # Insert in reverse ID order so an unsorted database scan cannot pass.
        for identifier in reversed(visible):
            self.meter.record(identifier, dict(interface="ens3", rx_bytes=1, tx_bytes=2,
                                               measured_at=self.now), self.now)
        result = self.hub.status({}, None)
        self.assertEqual(len(result["traffic_reports"]), 32)
        self.assertTrue(result["traffic_reports_truncated"])
        wire = json.dumps(result, separators=(",", ":")).encode()
        self.assertLess(len(wire), 24_000)
        self.assertEqual(list(result["traffic_reports"]), sorted(visible)[:32])
        omitted = max(visible)
        self.assertNotIn(omitted, result["traffic_reports"])
        detail = self.hub.status({}, omitted)
        self.assertEqual(list(detail["traffic_reports"]), [omitted])
        self.assertNotIn("traffic_reports_truncated", detail)
        with self.assertRaises(Unauthorized):
            self.hub.status({}, "hidden")

        # Exactly one full page has no truncation flag.
        visible = dict(sorted(visible.items())[:32])
        complete = self.hub.status({}, None)
        self.assertNotIn("traffic_reports_truncated", complete)
        self.assertEqual(list(complete["traffic_reports"]), sorted(visible))
