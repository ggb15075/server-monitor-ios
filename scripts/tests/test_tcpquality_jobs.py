"""Offline queue, retained measurements and loopback HTTP checks for TcpQuality."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

import test_route_jobs as old
from route_jobs import JobError, RouteJobs, tcpquality_schedule, NODEQUALITY_DISABLED

NODE, OTHER, TOKEN, NOW = old.NODE, old.OTHER, old.TOKEN, old.NOW
TQ = "tcpquality"
CAPS = ["nodequality", TQ]


class QueueTests(unittest.TestCase):
    def test_slots_do_not_replace_daily_reports_or_duplicate_on_restart(self):
        morning = datetime(2026, 12, 10, 1, tzinfo=timezone.utc)
        evening = morning + timedelta(hours=12)
        nodes = {NODE: {}, OTHER: {}}
        self.assertEqual(tcpquality_schedule(morning - timedelta(seconds=1))["next_run_at"], old.hub.iso_time(morning))
        self.assertEqual(tcpquality_schedule(morning)["next_run_at"], old.hub.iso_time(evening))
        self.assertEqual(tcpquality_schedule(evening)["next_run_at"], old.hub.iso_time(morning + timedelta(days=1)))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "queue.db"
            q = RouteJobs(path)
            try:
                self.assertFalse(q.run_tcpquality_slot(nodes, morning - timedelta(seconds=1)))
                q.claim(None, morning, NODE, capabilities=CAPS)
                q.claim(None, morning, OTHER, capabilities=["nodequality"])
                self.assertTrue(q.run_tcpquality_slot(nodes, morning))
                task = q.claim(TQ, morning, NODE)
                self.assertEqual(task["trigger"], "automatic")
                self.assertIsNone(q.claim(TQ, morning, OTHER))
                q.finish(task["id"], NODE, TQ, morning, report={"rows": []})
            finally:
                q.close()
            q = RouteJobs(path)
            try:
                self.assertFalse(q.run_tcpquality_slot(nodes, morning + timedelta(minutes=20)))
                self.assertFalse(q.tcpquality_due(evening - timedelta(seconds=1)))
                q.claim(None, evening, NODE, capabilities=[TQ])
                self.assertTrue(q.run_tcpquality_slot(nodes, evening))
                self.assertTrue(q.daily_due(evening))
                self.assertEqual(q.db.execute("SELECT count(*) FROM route_jobs WHERE direction=?", (TQ,)).fetchone()[0], 2)
            finally:
                q.close()

    def test_upgrade_drains_old_queued_jobs_and_never_dispatches_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            q = RouteJobs(path)
            try:
                for kind in ("return", "forward"):
                    with self.assertRaises(JobError):
                        q.enqueue({NODE: {}}, [kind], NOW)
                    with self.assertRaises(JobError):
                        q.claim(kind, NOW, NODE)
                with q.transaction() as db:
                    db.executemany("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at) "
                                   "VALUES(?,?,?,?,'manual',?)",
                                   [(kind + state, node, kind, state, old.hub.iso_time(NOW))
                                    for kind in ("forward", "return")
                                    for node, state in ((NODE, "queued"), (OTHER, "running"), (NODE, "succeeded"))])
                self.assertIsNone(q.claim(None, NOW, NODE, capabilities=CAPS))
            finally:
                q.close()
            q = RouteJobs(path)
            try:
                for row in q.db.execute("SELECT id,status,stage,lease_until FROM route_jobs"):
                    if row["id"].endswith("succeeded"):
                        self.assertEqual(row["status"], "succeeded")
                    else:
                        self.assertEqual((row["status"], row["stage"], row["lease_until"]),
                                         ("failed", "interrupted", None))
                self.assertEqual(q.db.execute("SELECT count(*) FROM route_jobs").fetchone()[0], 6)
                self.assertIsNone(q.claim(None, NOW, NODE, capabilities=CAPS))
                self.assertIsNone(q.claim(None, NOW, OTHER, capabilities=CAPS))
            finally:
                q.close()

    def test_only_recent_eligible_nodes_and_one_worker_job_at_a_time(self):
        q = RouteJobs()
        self.addCleanup(q.close)
        nodes = {node: {} for node in (NODE, OTHER, *NODEQUALITY_DISABLED)}
        for node in nodes:
            when = NOW - timedelta(minutes=16) if node == OTHER else NOW
            q.claim(None, when, node, capabilities=CAPS)
        self.assertEqual(set(q.status(NOW, set(nodes))["tcpquality_available"]), {NODE, *NODEQUALITY_DISABLED})
        task, = q.enqueue({NODE: {}}, [TQ], NOW)
        self.assertEqual(q.claim(TQ, NOW, NODE)["id"], task["id"])
        full, = q.enqueue({NODE: {}}, ["nodequality"], NOW)
        self.assertEqual(q.claim(None, NOW, NODE, capabilities=CAPS)["id"], task["id"])
        self.assertIsNone(q.claim(None, NOW, NODE, capabilities=[]))
        q.finish(task["id"], NODE, TQ, NOW, report={"checked_at": old.hub.iso_time(NOW)})
        self.assertEqual(q.claim(None, NOW, NODE, capabilities=CAPS)["id"], full["id"])
        self.assertIn(NODE, q.status(NOW, {NODE})["tcpquality_reports"])
        self.assertNotIn(NODE, q.status(NOW, {OTHER})["tcpquality_reports"])
        self.assertNotIn(NODE, q.status(NOW + timedelta(days=91), {NODE})["tcpquality_reports"])


class HTTPTests(unittest.TestCase):
    setUp = old.JobHTTPTests.setUp
    tearDown = old.JobHTTPTests.tearDown
    request = old.JobHTTPTests.request
    admin = {"Authorization": "Bearer admin-test"}
    viewer = {"Cookie": "session_token=viewer-test"}
    poll = {"token": TOKEN, "capabilities": CAPS}

    def test_job_lifecycle_and_failed_retry_keeps_the_last_good_measurement(self):
        code, _ = self.request("/poll", self.poll)
        self.assertEqual(code, 200)
        body = {"all": True, "direction": TQ}
        self.assertEqual(self.request("/run", body, self.viewer)[0], 403)
        self.assertEqual(self.request("/run", body, {"Authorization": "Bearer viewer-test"})[0], 401)
        self.assertEqual(self.request("/run", dict(body, command="test"), self.admin)[0], 400)
        code, result = self.request("/run", body, self.admin)
        self.assertEqual(code, 202)
        task, = result["jobs"]
        self.assertEqual(task["id"], self.request("/run", body, self.admin)[1]["jobs"][0]["id"])
        self.assertEqual(self.request("/poll", self.poll)[1]["job"], {"id": task["id"], "direction": TQ})
        claim = {"job_id": task["id"], "token": TOKEN}
        self.assertEqual(self.request("/heartbeat", dict(claim, stage="collecting", direction=TQ))[0], 200)
        row = {"province": "天津", "carrier": "移动", "status": "ok", "route": "CMIN2",
               "loss_pct": 8, "rtt_ms": 170, "sent": 25, "received": 23}
        report = {"checked_at": old.hub.iso_time(NOW), "rows": [row]}
        upload = dict(claim, report=report)
        post = "/tcpquality/report"
        self.assertEqual(self.request(post, dict(upload, token="other-secret"))[0], 409)
        for bad in [dict(report, rows=[]), dict(report, checked_at="1999-12-01T00:00:00Z"),
                    dict(report, rows=[row, row]), dict(report, token="private")]:
            self.assertEqual(self.request(post, dict(claim, report=bad))[0], 400)
        for _ in range(2):
            self.assertEqual(self.request(post, upload)[0], 200)
        self.assertFalse(self.rpc.edits)
        next_job = self.request("/run", body, self.admin)[1]["jobs"][0]
        self.assertNotEqual(next_job["id"], task["id"])
        self.request("/poll", self.poll)
        failure = {"job_id": next_job["id"], "direction": TQ, "token": TOKEN, "error": "private"}
        self.assertEqual(self.request("/job-result", failure)[0], 200)
        status, payload = self.request("/status?uuid=" + NODE, headers=self.viewer)
        self.assertEqual(status, 200)
        self.assertFalse(payload["can_run"])
        self.assertEqual(payload["tcpquality_jobs"][NODE]["status"], "failed")
        self.assertEqual(payload["tcpquality_reports"][NODE]["rows"][0]["loss_pct"], 8)
        self.assertFalse(payload["jobs"])
        self.assertNotIn("private", str(payload))
        self.assertNotIn(TOKEN, str(payload))
        self.assertEqual(self.request("/status?uuid=" + OTHER, headers=self.viewer)[0], 401)

    def test_unknown_and_duplicate_capabilities_rejected(self):
        for caps in [[TQ, TQ], [TQ, "shell"], [TQ, {}], "tcpquality"]:
            self.assertEqual(self.request("/poll", {"token": TOKEN, "capabilities": caps})[0], 400)
        self.assertEqual(self.request("/poll", {"token": TOKEN})[0], 200)
        self.assertEqual(self.request("/run", {"uuid": NODE, "direction": TQ}, self.admin)[1]["jobs"], [])
