import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ip_quality as quality
from native_quality import LEASE_SECONDS

NOW = datetime(2026, 12, 7, 14, 30, tzinfo=timezone.utc)
IP4 = "8.8.8.8"
IP6 = "2001:4860:4860::8888"


class Providers:
    on_geo = None
    def geo(self, ip):
        if self.on_geo:
            self.on_geo()
        return {"country": "test"}
    def network(self, ip): return {"asns": []}
    def risk(self, ip, key): return {"score": 0, "proxy": False, "vpn": False}


class NativeStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.providers = Providers()
        self.config = quality.QualityConfig(self.root / "config.json")
        self.config.update({"proxycheck_api_key": "test-native-key"})
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.nodes = {"node-one": {"ipv4": IP4, "ipv6": IP6}}
        self.store.schedule(self.nodes, NOW)
        self.store.process_one(lambda: self.nodes, lambda: NOW)

    def tearDown(self):
        self.temporary.cleanup()

    def sources(self, now=NOW):
        node = self.store.status(set(self.nodes), now)["nodes"]["node-one"]
        return {address["version"]: address["sources"]["native"] for address in node["addresses"]}

    def poll(self, now=NOW):
        return self.store.native_poll("node-one", self.nodes["node-one"], now)

    def report(self, now=NOW):
        return {"schema": 1, "checked_at": quality.iso(now), "addresses": [
            {"version": 4, "status": "ok", "data": {"ip": IP4, "score": 0, "residential": False, "broadcast": False}},
            {"version": 6, "status": "ok", "data": {"ip": IP6, "score": 12, "residential": True, "broadcast": None}}]}

    def receive(self, job, report=None, now=NOW):
        self.store.native_receive("node-one", self.nodes["node-one"], job["id"], self.report(now) if report is None else report, now)

    def test_missing_worker_has_independent_pending_state_and_never_blocks_central_quality(self):
        value = self.store.status(set(self.nodes), NOW)["nodes"]["node-one"]
        self.assertEqual(value["status"], "completed")
        self.assertTrue(all(source["status"] == "awaiting_agent" for source in self.sources().values()))
        self.assertIsNone(self.sources()[4]["data"])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM quality_jobs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM native_jobs").fetchone()[0], 1)

    def test_dual_stack_report_preserves_zero_false_and_null_and_does_not_infer_native(self):
        job = self.poll()
        self.assertEqual(job["versions"], [4, 6])
        self.assertEqual(set(job), {"id", "versions"})
        self.assertEqual(self.sources()[4]["status"], "running")
        self.receive(job)
        first, second = self.sources()[4], self.sources()[6]
        self.assertEqual(first["source"], "IPPure")
        self.assertEqual(first["data"]["score"], 0)
        self.assertIs(first["data"]["residential"], False)
        self.assertIs(first["data"]["broadcast"], False)
        self.assertIs(second["data"]["residential"], True)
        self.assertIsNone(second["data"]["broadcast"])
        self.assertNotIn("native", first["data"])
        self.assertIsNone(self.poll())

    def test_report_retry_is_idempotent_but_changed_report_cannot_replace_completed_job(self):
        job = self.poll()
        self.receive(job)
        before = self.sources()
        self.receive(job)
        self.assertEqual(self.sources(), before)
        changed = self.report()
        changed["addresses"][0]["data"]["score"] = 80
        with self.assertRaises(quality.NativeJobError):
            self.receive(job, changed)
        self.assertEqual(self.sources(), before)

    def test_restart_preserves_running_lease_and_completed_measurements(self):
        job = self.poll()
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.assertEqual(self.poll(NOW + timedelta(seconds=20)), job)
        self.receive(job, now=NOW + timedelta(seconds=20))
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.assertEqual(self.sources()[4]["status"], "ok")
        self.assertIsNone(self.poll())

    def test_poll_retry_does_not_extend_lease_and_expired_report_cannot_commit(self):
        job = self.poll()
        self.assertEqual(self.poll(NOW + timedelta(seconds=LEASE_SECONDS - 1)), job)
        later = NOW + timedelta(seconds=LEASE_SECONDS + 1)
        with self.assertRaises(quality.NativeJobError):
            self.receive(job, now=later)
        self.assertIsNone(self.poll(later))
        self.assertEqual(self.sources(later)[4]["status"], "error")
        self.assertIsNone(self.sources(later)[4]["data"])

    def test_wrong_node_or_unclaimed_task_cannot_update_results(self):
        with self.store.connect() as db:
            job_id = db.execute("SELECT id FROM native_jobs WHERE uuid='node-one'").fetchone()[0]
        with self.assertRaises(quality.NativeJobError):
            self.receive({"id": job_id})
        job = self.poll()
        with self.assertRaises(quality.NativeJobError):
            self.store.native_receive("another-node", self.nodes["node-one"], job["id"], self.report(), NOW)
        self.assertIsNone(self.sources()[4]["data"])

    def test_mismatched_exit_is_explicit_and_never_stored_as_a_node_address(self):
        job = self.poll()
        report = self.report()
        report["addresses"][0]["data"]["ip"] = "1.1.1.1"
        self.receive(job, report)
        self.assertEqual(self.sources()[4]["status"], "ip_mismatch")
        self.assertIsNone(self.sources()[4]["data"])
        self.assertEqual(self.sources()[6]["status"], "ok")
        self.assertNotIn("1.1.1.1", json.dumps(self.store.status(set(self.nodes), NOW)))

    def test_failure_retains_last_success_and_marks_stale(self):
        self.receive(self.poll())
        later = NOW + timedelta(hours=1)
        self.store.schedule(self.nodes, later)
        job = self.poll(later)
        report = self.report(later)
        report["addresses"][0] = {"version": 4, "status": "error", "data": None}
        self.receive(job, report, later)
        source = self.sources(later)[4]
        self.assertEqual(source["status"], "error")
        self.assertEqual(source["last_success_at"], quality.iso(NOW))
        self.assertEqual(source["data"]["score"], 0)
        self.assertTrue(source["stale"])
        self.assertEqual(self.sources(later)[6]["status"], "ok")

    def test_missing_all_attribute_fields_never_becomes_zero_or_false(self):
        job = self.poll()
        report = self.report()
        report["addresses"][0]["data"] = {"ip": IP4}
        self.receive(job, report)
        self.assertEqual(self.sources()[4]["status"], "error")
        self.assertIsNone(self.sources()[4]["data"])

    def test_invalid_fields_time_and_incomplete_families_are_rejected_atomically(self):
        job = self.poll()
        reports = []
        for field, bad in [("score", True), ("score", -1), ("score", 101), ("score", "0"), ("score", float("nan")),
                           ("residential", "false"), ("broadcast", 0), ("ip", "127.0.0.1")]:
            report = self.report()
            report["addresses"][0]["data"][field] = bad
            reports.append(report)
        report = self.report(); report["addresses"].pop(); reports.append(report)
        report = self.report(); report["addresses"][1] = copy.deepcopy(report["addresses"][0]); reports.append(report)
        report = self.report(); report["addresses"][0]["status"] = []; reports.append(report)
        report = self.report(); report["checked_at"] = "2026-12-07T14:30:00"; reports.append(report)
        report = self.report(NOW - timedelta(hours=2)); reports.append(report)
        report = self.report(); report["url"] = "https://attacker.example"; reports.append(report)
        for report in reports:
            with self.subTest(report=report), self.assertRaises(quality.QualityError):
                self.receive(job, report)
            self.assertIsNone(self.sources()[4]["data"])
            self.assertIsNone(self.sources()[6]["data"])

    def test_ip_change_discards_cached_results_and_old_inflight_job(self):
        job = self.poll()
        self.nodes["node-one"]["ipv4"] = "1.1.1.1"
        with self.assertRaises(quality.NativeJobError):
            self.receive(job)
        self.store.schedule(self.nodes, NOW + timedelta(seconds=10))
        new_job = self.poll(NOW + timedelta(seconds=11))
        self.assertNotEqual(job["id"], new_job["id"])
        with self.assertRaises(quality.NativeJobError):
            self.receive(job)

    def test_central_lookup_inflight_does_not_erase_concurrent_native_upload(self):
        job = self.poll()
        later = NOW + timedelta(seconds=61)
        self.store.enqueue(self.nodes, later, manual=True)
        self.providers.on_geo = lambda: self.receive(job)
        self.store.process_one(lambda: self.nodes, lambda: later)
        self.assertEqual(self.sources(later)[4]["status"], "ok")
        self.assertIs(self.sources(later)[6]["data"]["residential"], True)

    def test_manual_deduplication_cooldown_hourly_and_node_pruning(self):
        self.receive(self.poll())
        self.store.enqueue(self.nodes, NOW, manual=True)
        job = self.poll()
        self.receive(job)
        self.store.enqueue(self.nodes, NOW + timedelta(seconds=59), manual=True)
        self.assertIsNone(self.poll(NOW + timedelta(seconds=59)))
        self.store.enqueue(self.nodes, NOW + timedelta(seconds=61), manual=True)
        job = self.poll(NOW + timedelta(seconds=61))
        self.assertIsNotNone(job)
        self.receive(job, now=NOW + timedelta(seconds=61))
        self.store.schedule(self.nodes, NOW + timedelta(hours=1))
        self.assertIsNotNone(self.poll(NOW + timedelta(hours=1)))
        self.store.schedule({}, NOW + timedelta(hours=2))
        with self.store.connect() as db:
            for table in ("native_nodes", "native_jobs", "native_results"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_ipv6_equivalence_is_accepted_and_old_success_expires_without_new_attempt(self):
        job = self.poll()
        report = self.report()
        report["addresses"][1]["data"]["ip"] = "2001:4860:4860:0:0:0:0:8888"
        self.receive(job, report)
        self.assertEqual(self.sources()[6]["data"]["ip"], IP6)
        self.assertTrue(self.sources(NOW + timedelta(seconds=quality.STALE_AFTER + 1))[6]["stale"])

    def test_manual_request_reports_native_queue_when_central_job_is_already_active(self):
        self.receive(self.poll())
        later = NOW + timedelta(seconds=61)
        self.store.enqueue(self.nodes, later, scheduled=True)
        self.receive(self.poll(later), now=later)
        # The central query is still queued while the node task already finished.
        result = self.store.enqueue_request(self.nodes, later + timedelta(seconds=1))
        self.assertEqual(result, {"queued": 0, "native_queued": 1})
        self.assertIsNotNone(self.poll(later + timedelta(seconds=1)))
        self.assertEqual(self.store.enqueue_request(self.nodes, later + timedelta(seconds=2)),
                         {"queued": 0, "native_queued": 0})


if __name__ == "__main__":
    unittest.main()
