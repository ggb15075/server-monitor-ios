from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from test_route_hub import FakeRPC, NOW, NODE, OTHER, TOKEN, hub_module as hub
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
            jobs.claim(None, before, NODE, capabilities=["nodequality"])
            self.assertTrue(jobs.daily(nodes, at_eight))
            self.assertEqual(jobs.db.execute("SELECT direction FROM route_jobs").fetchone()[0], "nodequality")
            self.assertFalse(jobs.daily(nodes, at_eight + timedelta(hours=2)))
            count = jobs.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0]
            jobs.close()
            restored = RouteJobs(path)
            self.assertFalse(restored.daily(nodes, at_eight + timedelta(hours=5)))
            self.assertEqual(restored.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0], count)
            restored.close()

    def test_atomic_repeated_manual_and_automatic_share_active_jobs(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        nodes = {NODE: FakeRPC().nodes()[NODE]}
        output = []
        threads = [threading.Thread(target=lambda: output.append(jobs.enqueue(nodes, ["nodequality"], NOW)[0]["id"]))
                   for _ in range(10)]
        for worker in threads: worker.start()
        for worker in threads: worker.join()
        self.assertEqual(len(set(output)), 1)
        self.assertTrue(jobs.daily(nodes, NOW))
        self.assertEqual(len(jobs.status(NOW, {NODE})["nodequality_jobs"]), 1)
        job = jobs.claim("nodequality", NOW, NODE)
        retried = jobs.claim("nodequality", NOW + timedelta(seconds=5), NODE)
        self.assertEqual(retried["id"], job["id"])
        self.assertEqual(retried["lease_until"], job["lease_until"])
        with self.assertRaises(JobError):
            jobs.verify(job["id"], OTHER, "nodequality", NOW)
        jobs.finish(job["id"], NODE, "nodequality", NOW, report={"schema": 1, "kind": "nodequality"})
        # A retry after a lost HTTP response is idempotent.
        jobs.finish(job["id"], NODE, "nodequality", NOW, report={"schema": 1, "kind": "nodequality"})
        self.assertNotEqual(jobs.enqueue(nodes, ["nodequality"], NOW)[0]["id"], job["id"])

    def test_lease_and_offline_queue_expire_with_public_reasons(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        nodes = FakeRPC().nodes()
        jobs.claim(None, NOW, OTHER, capabilities=["nodequality"])
        jobs.enqueue(nodes, ["nodequality"], NOW)
        jobs.claim("nodequality", NOW, NODE)
        status = jobs.status(NOW + timedelta(minutes=16), {NODE, OTHER})
        self.assertEqual(status["nodequality_jobs"][NODE]["status"], "failed")
        status = jobs.status(NOW + timedelta(days=2), {NODE, OTHER})
        self.assertTrue(all(j["status"] == "failed" for j in status["nodequality_jobs"].values()))
        self.assertEqual(jobs.status(NOW, {NODE})["nodequality_jobs"][NODE]["uuid"], NODE)

    def test_expired_submission_is_rejected_without_a_prior_status_request(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        nodes = {NODE: FakeRPC().nodes()[NODE]}
        jobs.enqueue(nodes, ["nodequality"], NOW)
        old = jobs.claim("nodequality", NOW, NODE)
        late = NOW + timedelta(minutes=16)
        with self.assertRaises(JobError):
            jobs.verify(old["id"], NODE, "nodequality", late)
        with self.assertRaises(JobError):
            jobs.finish(old["id"], NODE, "nodequality", late, report={"schema": 1, "kind": "nodequality"})
        jobs.claim(None, late, NODE, capabilities=["nodequality"])
        new = jobs.enqueue(nodes, ["nodequality"], late)[0]
        self.assertNotEqual(new["id"], old["id"])
        writes = []
        with self.assertRaises(JobError):
            with jobs.completing(old["id"], NODE, "nodequality", late, report={"schema": 1, "kind": "nodequality"}):
                writes.append("old report")
        self.assertEqual(writes, [])
        self.assertEqual(jobs.db.execute("SELECT status FROM route_jobs WHERE id=?", (old["id"],)).fetchone()[0], "failed")

    def test_completion_cannot_be_expired_between_report_write_and_success(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        jobs.enqueue({NODE: FakeRPC().nodes()[NODE]}, ["nodequality"], NOW)
        job = jobs.claim("nodequality", NOW, NODE)
        entered, release, status_started, status_done = (threading.Event() for _ in range(4))
        outcome = []
        errors = []
        def complete():
            try:
                with jobs.completing(job["id"], NODE, "nodequality", NOW, report={"schema": 1, "kind": "nodequality"}):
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
        self.assertEqual(outcome[0]["nodequality_jobs"][NODE]["status"], "succeeded")
        with jobs.completing(job["id"], NODE, "nodequality", NOW + timedelta(hours=1), report={"schema": 1, "kind": "nodequality"}) as replay:
            self.assertEqual(replay["status"], "succeeded")

    def test_failed_report_write_leaves_live_completion_retryable(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        jobs.enqueue({NODE: FakeRPC().nodes()[NODE]}, ["nodequality"], NOW)
        job = jobs.claim("nodequality", NOW, NODE)
        with self.assertRaises(OSError):
            with jobs.completing(job["id"], NODE, "nodequality", NOW, report={"schema": 1, "kind": "nodequality"}):
                raise OSError("simulated panel write failure")
        self.assertEqual(jobs.verify(job["id"], NODE, "nodequality", NOW)["status"], "running")
        with jobs.completing(job["id"], NODE, "nodequality", NOW, report={"schema": 1, "kind": "nodequality"}):
            pass
        self.assertEqual(jobs.verify(job["id"], NODE, "nodequality", NOW)["status"], "succeeded")

    def test_global_status_keeps_all_active_and_latest_node_directions(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        nodes = {f"node-{index}": {} for index in range(40)}
        for node in nodes:
            jobs.claim(None, NOW, node, capabilities=["nodequality", "tcpquality"])
        queued = jobs.enqueue(nodes, ["nodequality", "tcpquality"], NOW)
        self.assertEqual(len(queued), 80)
        active = jobs.status(NOW, set(nodes))
        for direction in ("nodequality", "tcpquality"):
            self.assertEqual(set(active[direction + "_jobs"]), set(nodes))
            for node in nodes:
                task = jobs.claim(direction, NOW, node)
                jobs.finish(task["id"], node, direction, NOW, report={"schema": 1, "kind": direction})
        states = jobs.status(NOW, set(nodes))
        for key in ("nodequality_jobs", "tcpquality_jobs"):
            self.assertEqual(len(states[key]), 40)
            self.assertTrue(all(j["status"] == "succeeded" for j in states[key].values()))
        with jobs.transaction() as db:
            db.executemany("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at) "
                           "VALUES(?,?,'tcpquality','succeeded','manual',?)",
                           [(f"invisible-{index}", "not-visible", hub.iso_time(NOW + timedelta(seconds=1)))
                            for index in range(5100)])
        selected = jobs.status(NOW + timedelta(seconds=2), set(nodes), "node-0")
        for key in ("nodequality_jobs", "tcpquality_jobs", "tcpquality_reports"):
            self.assertEqual(set(selected[key]), {"node-0"})
        self.assertEqual(selected["jobs"], [])

    def test_worker_roster_only_discloses_visible_nodes(self):
        jobs = RouteJobs()
        jobs.claim(None, NOW, NODE, capabilities=[])
        jobs.claim(None, NOW + timedelta(seconds=1), OTHER, capabilities=[])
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

    def test_legacy_manual_requests_cannot_restart_retired_probes(self):
        for direction in ("both", "forward", "return"):
            code, _ = self.request("/run", {"uuid": NODE, "direction": direction},
                                   {"Authorization": "Bearer admin-test"})
            self.assertEqual(code, 400)
        self.assertEqual(self.request("/poll", {"token": "wrong"})[0], 401)
        self.assertIsNone(self.request("/poll", {"token": TOKEN})[1]["job"])
        self.assertEqual(self.hub.jobs.db.execute("SELECT count(*) FROM route_jobs").fetchone()[0], 0)

    def archived_result(self):
        from test_nodequality_jobs import full_report
        jobs = self.hub.jobs
        jobs.claim(None, NOW, NODE, capabilities=["nodequality"])
        task, = jobs.enqueue({NODE: {}}, ["nodequality"], NOW)
        jobs.claim("nodequality", NOW, NODE)
        payload = {"job_id": task["id"], "report": full_report()}
        self.assertEqual(self.request("/nodequality/report", {**payload, "token": "other-secret"})[0], 409)
        for _ in range(2):
            self.assertEqual(self.request("/nodequality/report", {**payload, "token": TOKEN})[0], 200)
        self.assertEqual(self.rpc.edits, [])
        status = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})[1]
        self.assertFalse(status["can_run"])
        self.assertEqual(status["schedule"]["daily_at"], "08:00")
        self.assertEqual(status["jobs"], [])
        self.assertNotIn(TOKEN, json.dumps(status))
        return status["full_report"]

    def test_completed_report_has_authenticated_json_and_official_link(self):
        job = self.archived_result()
        self.assertEqual(job["report_state"], "available")
        self.assertTrue(job["report_url"].startswith("/api/yunshao/routes/reports/"))
        self.assertTrue(job["report_data_url"].endswith("/data"))
        code, headers, body = self.raw_get(job["report_data_url"], {"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        self.assertIn("application/json", headers.get("Content-Type", ""))
        data = json.loads(body)
        self.assertEqual(data["report"]["job"]["id"], job["id"])
        self.assertEqual(data["report"]["report"]["official_report_url"], job["official_report_url"])
        self.assertNotIn(TOKEN, body.decode("utf-8"))
        self.assertEqual(self.raw_get(job["report_url"])[0], 401)

    def test_report_link_expires_renews_from_status_and_revoke_returns_gone(self):
        job = self.archived_result()
        job_id, old_url = job["id"], job["report_url"]
        self.hub.clock = lambda: NOW + timedelta(days=2)
        self.assertEqual(self.raw_get(old_url, {"Cookie": "session_token=viewer-test"})[0], 410)
        renewed = self.hub.jobs.status(self.hub.clock(), {NODE})
        new_job = next(item for item in renewed["full_reports"] if item["id"] == job_id)
        self.assertNotEqual(new_job["report_url"], old_url)
        self.assertEqual(self.raw_get(new_job["report_data_url"], {"Cookie": "session_token=viewer-test"})[0], 200)
        self.hub.clock = lambda: NOW
        self.assertEqual(self.request(old_url.removeprefix(hub.ROUTE_PATH) + "/revoke", {}, {"Authorization": "Bearer admin-test"})[0], 200)
        self.assertEqual(self.raw_get(new_job["report_data_url"], {"Cookie": "session_token=viewer-test"})[0], 410)

    def test_caller_authority_and_cross_site_creation_are_rejected(self):
        self.assertEqual(self.request("/run", {"all": True}, {"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.request("/run", {"all": True}, {"Cookie": "session_token=viewer-test", "Origin": self.origin})[0], 401)
        self.assertEqual(self.request("/run", {"all": True}, {"Authorization": "Bearer admin-test", "Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.request("/status")[0], 401)
        self.assertEqual(self.request("/status?uuid=" + OTHER, headers={"Cookie": "session_token=viewer-test"})[0], 401)
        self.assertEqual(self.hub.jobs.status(NOW, {NODE, OTHER})["jobs"], [])

    def test_failure_text_never_reflects_agent_credentials(self):
        self.hub.jobs.claim(None, NOW, NODE, capabilities=["tcpquality"])
        queued, = self.hub.jobs.enqueue({NODE: {}}, ["tcpquality"], NOW)
        self.hub.jobs.claim("tcpquality", NOW, NODE)
        self.assertEqual(self.request("/job-result", {"token": TOKEN, "job_id": queued["id"],
                                                     "direction": "tcpquality", "error": TOKEN})[0], 200)
        status = self.hub.jobs.status(NOW, {NODE})
        self.assertNotIn(TOKEN, json.dumps(status))
        self.assertEqual(status["tcpquality_jobs"][NODE]["status"], "failed")

    def test_retired_jobs_rejected_even_below_http_layer(self):
        for direction in ("forward", "return", "both"):
            with self.assertRaises(JobError):
                self.hub.jobs.enqueue({NODE: {}}, [direction], NOW)
            with self.assertRaises(JobError):
                self.hub.jobs.claim(direction, NOW, NODE)
            with self.assertRaises(JobError):
                self.hub.jobs.finish("legacy-id", NODE, direction, NOW, error="expired")
        self.assertEqual(self.rpc.edits, [])
        self.assertEqual(self.hub.jobs.db.execute("SELECT count(*) FROM route_jobs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
