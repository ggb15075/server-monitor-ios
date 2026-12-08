from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_route_hub import FakeRPC, NOW, NODE, OTHER, TOKEN, report, hub_module as hub
from route_jobs import RouteJobs, schedule, JobError


class QueueTests(unittest.TestCase):
    def test_beijing_eight_not_host_timezone_and_restart_does_not_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.db"
            jobs = RouteJobs(path)
            before = datetime(2026, 12, 7, 23, 59, 59, tzinfo=timezone.utc)
            # This is 07:59:59 on December 8 in Beijing.
            self.assertEqual(schedule(before)["next_run_at"], "2026-12-08T00:00:00Z")
            nodes = FakeRPC().nodes()
            # Mark the previous day completed, then prove the next boundary.
            jobs.daily(nodes, before - timedelta(days=1))
            self.assertFalse(jobs.daily(nodes, before))
            at_eight = before + timedelta(seconds=1)
            self.assertTrue(jobs.daily(nodes, at_eight))
            self.assertFalse(jobs.daily(nodes, at_eight + timedelta(hours=2)))
            count = jobs.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0]
            jobs.close()
            restored = RouteJobs(path)
            self.assertFalse(restored.daily(nodes, at_eight + timedelta(hours=5)))
            self.assertEqual(restored.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0], count)
            restored.close()

    def test_atomic_repeated_manual_and_automatic_share_active_jobs(self):
        jobs = RouteJobs()
        nodes = {NODE: FakeRPC().nodes()[NODE]}
        output = []
        threads = [threading.Thread(target=lambda: output.append(jobs.enqueue(nodes, ["return"], NOW)[0]["id"]))
                   for _ in range(10)]
        for worker in threads: worker.start()
        for worker in threads: worker.join()
        self.assertEqual(len(set(output)), 1)
        self.assertTrue(jobs.daily(nodes, NOW))
        self.assertEqual(len(jobs.status(NOW, {NODE})["jobs"]), 2)
        job = jobs.claim("return", NOW, NODE)
        retried = jobs.claim("return", NOW + timedelta(seconds=5), NODE)
        self.assertEqual(retried["id"], job["id"])
        self.assertEqual(retried["lease_until"], job["lease_until"])
        with self.assertRaises(JobError):
            jobs.verify(job["id"], OTHER, "return", NOW)
        jobs.finish(job["id"], NODE, "return", NOW, report=report())
        # A retry after a lost HTTP response is idempotent.
        jobs.finish(job["id"], NODE, "return", NOW, report=report())
        self.assertNotEqual(jobs.enqueue(nodes, ["return"], NOW)[0]["id"], job["id"])

    def test_lease_and_offline_queue_expire_with_public_reasons(self):
        jobs = RouteJobs()
        nodes = FakeRPC().nodes()
        jobs.enqueue(nodes, ["return"], NOW)
        jobs.claim("return", NOW, NODE)
        status = jobs.status(NOW + timedelta(minutes=16), {NODE, OTHER})
        self.assertEqual(next(j for j in status["jobs"] if j["uuid"] == NODE)["status"], "failed")
        status = jobs.status(NOW + timedelta(days=2), {NODE, OTHER})
        self.assertTrue(all(j["status"] == "failed" for j in status["jobs"]))
        self.assertEqual(jobs.status(NOW, {NODE})["jobs"][0]["uuid"], NODE)

    def test_expired_submission_is_rejected_without_a_prior_status_request(self):
        jobs = RouteJobs()
        nodes = {NODE: FakeRPC().nodes()[NODE]}
        jobs.enqueue(nodes, ["return"], NOW)
        old = jobs.claim("return", NOW, NODE)
        late = NOW + timedelta(minutes=16)
        with self.assertRaises(JobError):
            jobs.verify(old["id"], NODE, "return", late)
        with self.assertRaises(JobError):
            jobs.finish(old["id"], NODE, "return", late, report=report())
        new = jobs.enqueue(nodes, ["return"], late)[0]
        self.assertNotEqual(new["id"], old["id"])
        writes = []
        with self.assertRaises(JobError):
            with jobs.completing(old["id"], NODE, "return", late, report=report()):
                writes.append("old report")
        self.assertEqual(writes, [])
        self.assertEqual(jobs.db.execute("SELECT status FROM route_jobs WHERE id=?", (old["id"],)).fetchone()[0], "failed")

    def test_completion_cannot_be_expired_between_remark_write_and_success(self):
        jobs = RouteJobs()
        jobs.enqueue({NODE: FakeRPC().nodes()[NODE]}, ["return"], NOW)
        job = jobs.claim("return", NOW, NODE)
        entered, release, status_started, status_done = (threading.Event() for _ in range(4))
        outcome = []
        errors = []
        def complete():
            try:
                with jobs.completing(job["id"], NODE, "return", NOW, report=report()):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("Completion test was not released")
            except Exception as error:
                errors.append(error)
        def read_status():
            status_started.set()
            outcome.append(jobs.status(NOW + timedelta(minutes=16), {NODE}))
            status_done.set()
        writer = threading.Thread(target=complete)
        reader = threading.Thread(target=read_status)
        writer.start()
        try:
            self.assertTrue(entered.wait(2))
            reader.start()
            self.assertTrue(status_started.wait(2))
            self.assertFalse(status_done.wait(0.05))
        finally:
            release.set()
            writer.join(4)
            if reader.ident is not None: reader.join(4)
        self.assertFalse(errors)
        self.assertFalse(writer.is_alive())
        self.assertFalse(reader.is_alive())
        self.assertEqual(outcome[0]["jobs"][0]["status"], "succeeded")
        with jobs.completing(job["id"], NODE, "return", NOW + timedelta(hours=1), report=report()) as replay:
            self.assertEqual(replay["status"], "succeeded")

    def test_failed_remark_write_leaves_live_completion_retryable(self):
        jobs = RouteJobs()
        jobs.enqueue({NODE: FakeRPC().nodes()[NODE]}, ["return"], NOW)
        job = jobs.claim("return", NOW, NODE)
        with self.assertRaises(OSError):
            with jobs.completing(job["id"], NODE, "return", NOW, report=report()):
                raise OSError("simulated panel write failure")
        self.assertEqual(jobs.verify(job["id"], NODE, "return", NOW)["status"], "running")
        with jobs.completing(job["id"], NODE, "return", NOW, report=report()):
            pass
        self.assertEqual(jobs.verify(job["id"], NODE, "return", NOW)["status"], "succeeded")

    def test_global_status_keeps_all_active_and_latest_node_directions(self):
        jobs = RouteJobs()
        nodes = {f"node-{index}": {} for index in range(40)}
        queued = jobs.enqueue(nodes, ["forward", "return"], NOW)
        self.assertEqual(len(queued), 80)
        self.assertEqual(len(jobs.status(NOW, set(nodes))["jobs"]), 80)
        for identifier in nodes:
            for direction in ("forward", "return"):
                task = jobs.claim(direction, NOW, identifier)
                jobs.finish(task["id"], identifier, direction, NOW, report={"schema": 1})
        states = jobs.status(NOW, set(nodes))["jobs"]
        self.assertEqual(len({(j["uuid"], j["direction"]) for j in states}), 80)
        self.assertTrue(all(j["status"] == "succeeded" for j in states))
        # A busy invisible node must not hide the selected node behind a global
        # pre-filter history limit.
        with jobs.transaction() as db:
            db.executemany("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at) "
                           "VALUES(?,?,'return','succeeded','manual',?)",
                           [(f"invisible-{index}", "not-visible", hub.iso_time(NOW + timedelta(seconds=1)))
                            for index in range(5100)])
        selected = jobs.status(NOW + timedelta(seconds=2), set(nodes), "node-0")["jobs"]
        self.assertEqual({j["direction"] for j in selected}, {"forward", "return"})
        self.assertTrue(all(j["uuid"] == "node-0" for j in selected))

    def test_worker_roster_only_discloses_visible_nodes(self):
        jobs = RouteJobs()
        jobs.claim("return", NOW, NODE)
        jobs.claim("return", NOW + timedelta(seconds=1), OTHER)
        visible = jobs.status(NOW + timedelta(seconds=2), {NODE})
        self.assertEqual(visible["workers"], {NODE: {"last_seen": hub.iso_time(NOW)}})
        self.assertIsNone(visible["worker_last_seen"])
        selected = jobs.status(NOW + timedelta(seconds=2), {NODE}, NODE)
        self.assertEqual(selected["worker_last_seen"], hub.iso_time(NOW))
        self.assertEqual(selected["workers"], visible["workers"])


class AccessRPC(FakeRPC):
    def caller(self, method, headers):
        if headers.get("Authorization") == "Bearer admin-test":
            return list(self.nodes().values()) if method == "admin:listClients" else self.nodes()
        if method == "admin:listClients":
            raise hub.Unauthorized("Denied")
        if headers.get("Cookie") == "session_token=viewer-test":
            return {NODE: self.nodes()[NODE]}
        raise hub.Unauthorized("Denied")


class JobHTTPTests(unittest.TestCase):
    def setUp(self):
        self.rpc = AccessRPC()
        self.hub = hub.RouteHub(self.rpc, clock=lambda: NOW)
        self.server = hub.RouteHTTPServer(("127.0.0.1", 0), self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(2)

    def request(self, suffix, body=None, headers=None):
        req = Request(self.origin + hub.ROUTE_PATH + suffix,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **(headers or {})},
            method="POST" if body is not None else "GET")
        try:
            with urlopen(req, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            return error.code, json.load(error)

    def raw_get(self, path, headers=None):
        req = Request(self.origin + path, headers=headers or {})
        try:
            with urlopen(req, timeout=3) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            return error.code, error.headers, error.read()

    def test_admin_trigger_worker_claim_and_submit_complete_end_to_end(self):
        code, result = self.request("/run", {"uuid": NODE, "direction": "return"},
                                    {"Authorization": "Bearer admin-test"})
        self.assertEqual(code, 202)
        job_id = result["jobs"][0]["id"]
        self.assertEqual(self.request("/poll", {"token": "wrong"})[0], 401)
        self.assertIsNone(self.request("/poll", {"token": "other-secret"})[1]["job"])
        code, result = self.request("/poll", {"token": TOKEN})
        self.assertEqual(result["job"], {"id": job_id, "direction": "return"})
        self.assertEqual(self.request("", {"token": "other-secret", "job_id": job_id, "report": report()})[0], 409)
        self.assertEqual(self.request("", {"token": TOKEN, "job_id": job_id, "report": report()})[0], 200)
        edits = len(self.rpc.edits)
        self.assertEqual(self.request("", {"token": TOKEN, "job_id": job_id, "report": report()})[0], 200)
        self.assertEqual(len(self.rpc.edits), edits)
        code, result = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        self.assertFalse(result["can_run"])
        self.assertEqual(result["schedule"]["daily_at"], "08:00")
        self.assertEqual(result["jobs"][0]["status"], "succeeded")
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_completed_report_has_authenticated_mobile_html_and_json_link(self):
        code, queued = self.request("/run", {"uuid": NODE, "direction": "return"},
                                    {"Authorization": "Bearer admin-test"})
        self.assertEqual(code, 202)
        job_id = queued["jobs"][0]["id"]
        self.assertEqual(self.request("/poll", {"token": TOKEN})[1]["job"]["id"], job_id)
        self.assertEqual(self.request("", {"token": TOKEN, "job_id": job_id, "report": report()})[0], 200)
        code, status = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        job = next(item for item in status["jobs"] if item["id"] == job_id)
        self.assertEqual(job["report_state"], "available")
        self.assertTrue(job["report_url"].startswith("/api/yunshao/routes/reports/"))
        self.assertTrue(job["report_data_url"].endswith("/data"))
        code, headers, body = self.raw_get(job["report_url"], {"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        page = body.decode("utf-8")
        self.assertIn("线路检测报告", page)
        self.assertIn("AS4809", page)
        code, headers, body = self.raw_get(job["report_data_url"], {"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))
        data = json.loads(body)
        self.assertEqual(data["status"], "success")
        self.assertEqual(data["report"]["job"]["id"], job_id)
        self.assertNotIn(TOKEN, body.decode("utf-8"))
        self.assertEqual(self.raw_get(job["report_url"])[0], 401)

    def test_report_link_expires_renews_from_status_and_revoke_returns_gone(self):
        code, queued = self.request("/run", {"uuid": NODE, "direction": "return"},
                                    {"Authorization": "Bearer admin-test"})
        self.assertEqual(code, 202)
        job_id = queued["jobs"][0]["id"]
        self.request("/poll", {"token": TOKEN})
        self.request("", {"token": TOKEN, "job_id": job_id, "report": report()})
        _, status = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})
        old_url = next(item for item in status["jobs"] if item["id"] == job_id)["report_url"]
        self.hub.clock = lambda: NOW + timedelta(days=2)
        self.assertEqual(self.raw_get(old_url, {"Cookie": "session_token=viewer-test"})[0], 410)
        _, renewed = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})
        new_job = next(item for item in renewed["jobs"] if item["id"] == job_id)
        self.assertNotEqual(new_job["report_url"], old_url)
        self.assertEqual(self.raw_get(new_job["report_url"], {"Cookie": "session_token=viewer-test"})[0], 200)
        self.hub.clock = lambda: NOW
        self.assertEqual(self.request(old_url.removeprefix(hub.ROUTE_PATH) + "/revoke", {}, {"Authorization": "Bearer admin-test"})[0], 200)
        self.assertEqual(self.raw_get(new_job["report_url"], {"Cookie": "session_token=viewer-test"})[0], 410)

    def test_caller_authority_and_cross_site_creation_are_rejected(self):
        self.assertEqual(self.request("/run", {"all": True}, {"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.request("/run", {"all": True}, {"Cookie": "session_token=viewer-test", "Origin": self.origin})[0], 401)
        self.assertEqual(self.request("/run", {"all": True}, {"Authorization": "Bearer admin-test", "Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.request("/status")[0], 401)
        self.assertEqual(self.request("/status?uuid=" + OTHER, headers={"Cookie": "session_token=viewer-test"})[0], 401)
        self.assertEqual(self.hub.jobs.status(NOW, {NODE, OTHER})["jobs"], [])

    def test_untrusted_hop_evidence_is_recomputed_and_all_rows_preserved(self):
        value = report()
        path = value["paths"][0]
        path["hops"] = [
            {"ttl": 1, "ip": "10.0.0.1", "asn": "AS4809", "success": True, "rtt_ms": 0.4},
            {"ttl": 2, "ip": "1.1.1.1", "asn": "AS2914", "success": True, "rtt_ms": 1.2},
            {"ttl": 3, "ip": None, "asn": None, "success": False, "rtt_ms": None},
            {"ttl": 4, "ip": path["target"], "asn": "AS4134", "success": True, "rtt_ms": 150},
            {"ttl": 4, "ip": "8.8.8.8", "asn": "AS2914", "success": True, "rtt_ms": 160}]
        normalized = hub.normalize_return_report(value, NOW)["paths"][0]
        self.assertEqual(normalized["evidence"], ["AS2914", "AS4134", "AS2914"])
        self.assertEqual(len(normalized["hops"]), 5)
        self.assertIsNone(normalized["hops"][0]["asn"])
        self.assertTrue(normalized["reached_target"])
        path["hops"][0]["rtt_ms"] = float("nan")
        with self.assertRaises(hub.InvalidReport): hub.normalize_return_report(value, NOW)

    def test_failure_text_never_reflects_agent_credentials(self):
        queued = self.hub.jobs.enqueue({NODE: self.rpc.nodes()[NODE]}, ["return"], NOW)[0]
        self.hub.poll({"token": TOKEN})
        self.assertEqual(self.request("/job-result", {"token": TOKEN, "job_id": queued["id"], "error": TOKEN})[0], 200)
        status = self.hub.jobs.status(NOW, {NODE})
        self.assertNotIn(TOKEN, json.dumps(status))
        self.assertEqual(status["jobs"][0]["status"], "failed")

    def test_forward_queue_uses_real_current_target_and_preserves_return(self):
        self.rpc.value[NODE]["public_remark"] = hub.routes.replace_measurement("Note", report())
        calls = []
        def collector(binary, carrier, target, timeout):
            calls.append(target)
            return {"carrier": carrier, "target": target, "label": "", "evidence": ["AS2914"],
                    "reached_target": True, "hops": []}, "", ""
        self.hub.collector = collector
        self.hub.jobs.enqueue({NODE: self.rpc.nodes()[NODE]}, ["forward"], NOW)
        self.assertTrue(self.hub.process_forward_job())
        self.assertEqual(calls, ["8.8.8.8"])
        self.assertIn("[yunshao-forward-v1]", self.rpc.value[NODE]["public_remark"])
        self.assertIn("[yunshao-route-v1]", self.rpc.value[NODE]["public_remark"])
        self.assertEqual(self.hub.jobs.status(NOW, {NODE})["jobs"][0]["status"], "succeeded")


if __name__ == "__main__":
    unittest.main()
