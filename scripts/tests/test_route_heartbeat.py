from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from test_route_hub import FakeRPC, NOW, NODE, OTHER, TOKEN, hub_module as hub
from test_route_worker import worker, JOB_ID
from route_jobs import RouteJobs, JobError, stamp


class HeartbeatQueueTests(unittest.TestCase):
    def test_renewal_stage_and_runtime_persist_but_hard_deadline_never_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.db"
            jobs = RouteJobs(path)
            jobs.claim(None, NOW, NODE, capabilities=["tcpquality"])
            queued = jobs.enqueue({NODE: {}}, ["tcpquality"], NOW)[0]
            jobs.claim("tcpquality", NOW, NODE)
            for minutes in (10, 20, 30, 40):
                jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=minutes), direction="tcpquality", stage="collecting", progress=minutes)
            latest = jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=41), direction="tcpquality", stage="upload_pending", progress=100)
            self.assertEqual(latest["hard_deadline"], stamp(NOW + timedelta(minutes=45)))
            self.assertEqual(latest["elapsed_seconds"], 41 * 60)
            jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=40), direction="tcpquality", stage="collecting", progress=0)
            row = jobs.verify(queued["id"], NODE, "tcpquality", NOW + timedelta(minutes=42))
            self.assertEqual(row["stage"], "upload_pending")
            self.assertEqual(row["progress"], 100)
            self.assertEqual(row["lease_until"], stamp(NOW + timedelta(minutes=45)))
            jobs.close()
            jobs = RouteJobs(path)
            self.assertEqual(jobs.status(NOW + timedelta(minutes=43), {NODE})["tcpquality_jobs"][NODE]["stage"], "upload_pending")
            with self.assertRaises(JobError):
                jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=45), direction="tcpquality", stage="collecting")
            final = jobs.status(NOW + timedelta(minutes=45), {NODE})["tcpquality_jobs"][NODE]
            self.assertEqual((final["status"], final["stage"]), ("failed", "timed_out"))
            jobs.close()

    def test_only_running_owner_capability_can_renew_and_terminal_results_are_idempotent(self):
        jobs = RouteJobs()
        jobs.claim(None, NOW, NODE, capabilities=["tcpquality"])
        task = jobs.enqueue({NODE: {}}, ["tcpquality"], NOW)[0]
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, direction="tcpquality", stage="collecting")
        jobs.claim("tcpquality", NOW, NODE)
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], OTHER, NOW, direction="tcpquality", stage="collecting")
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, direction="tcpquality", stage="collecting", progress=True)
        jobs.finish(task["id"], NODE, "tcpquality", NOW, error="interrupted", stage="interrupted")
        jobs.finish(task["id"], NODE, "tcpquality", NOW + timedelta(seconds=1), error="replay", stage="interrupted")
        self.assertEqual(jobs.status(NOW, {NODE})["tcpquality_jobs"][NODE]["error"], "interrupted")
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, direction="tcpquality", stage="collecting")
        new = jobs.enqueue({NODE: {}}, ["tcpquality"], NOW + timedelta(seconds=2))[0]
        self.assertNotEqual(new["id"], task["id"])
        jobs.close()

    def test_additive_migration_terminates_pre_upgrade_route_lease_without_extending_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE route_jobs (id TEXT PRIMARY KEY,uuid TEXT,direction TEXT,status TEXT,trigger TEXT,created_at TEXT,started_at TEXT,finished_at TEXT,error TEXT,target TEXT,lease_until TEXT,report TEXT)")
            db.execute("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at,started_at,lease_until) VALUES(?,?,'return','running','manual',?,?,?)",
                       (JOB_ID, NODE, stamp(NOW), stamp(NOW), stamp(NOW + timedelta(minutes=15))))
            db.commit(); db.close()
            jobs = RouteJobs(path)
            row = jobs.db.execute("SELECT * FROM route_jobs WHERE id=?", (JOB_ID,)).fetchone()
            self.assertEqual((row["status"], row["stage"]), ("failed", "interrupted"))
            self.assertIsNone(row["lease_until"])
            self.assertEqual(row["hard_deadline"], stamp(NOW + timedelta(minutes=45)))
            with self.assertRaises(JobError):
                jobs.heartbeat(JOB_ID, NODE, NOW, stage="collecting", direction="return")
            self.assertIsNone(jobs.claim(None, NOW, NODE, capabilities=["nodequality"]))
            jobs.close()

    def test_hub_auth_and_fixed_payload_do_not_allow_cross_node_or_shell_fields(self):
        service = hub.RouteHub(FakeRPC(), clock=lambda: NOW)
        service.jobs.claim(None, NOW, NODE, capabilities=["tcpquality"])
        task = service.jobs.enqueue({NODE: {}}, ["tcpquality"], NOW)[0]
        service.jobs.claim("tcpquality", NOW, NODE)
        body = {"token": TOKEN, "job_id": task["id"], "direction": "tcpquality", "stage": "upload_pending", "progress": 100}
        for extra in ({}, {"direction": "return"}, {"direction": "forward"}):
            attempt = {"token": TOKEN, "job_id": task["id"], **extra}
            with self.assertRaises(hub.InvalidReport):
                service.heartbeat(dict(attempt, stage="collecting"))
            with self.assertRaises(hub.InvalidReport):
                service.job_result(dict(attempt, reason="interrupted"))
        self.assertEqual(service.heartbeat(body)["job"]["stage"], "upload_pending")
        with self.assertRaises(JobError): service.heartbeat({**body, "token": "other-secret"})
        with self.assertRaises(hub.InvalidReport): service.heartbeat({**body, "command": "id"})
        with self.assertRaises(hub.InvalidReport): service.heartbeat({**body, "stage": []})
        service.job_result({"token": TOKEN, "job_id": task["id"], "direction": "tcpquality", "reason": "interrupted"})
        state = service.jobs.status(NOW, {NODE})["tcpquality_jobs"][NODE]
        self.assertEqual(state["stage"], "interrupted")
        self.assertNotIn(TOKEN, json.dumps(state))


class HeartbeatWorkerTests(unittest.TestCase):
    def test_restart_reports_interruption_without_running_or_reclaiming_same_job(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            worker.save_pending(state / "active.json", {"schema": 1, "job": {"id": JOB_ID, "direction": "return"}, "stage": "collecting"})
            requests = []
            def request(config, suffix, payload):
                requests.append((suffix, payload))
                return None
            def unexpected(*args, **kwargs): self.fail("a persisted started attempt must never be probed after restart")
            self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, nodequality_collector=unexpected, tcpquality_collector=unexpected), "interruption_pending")
            self.assertEqual(requests[0][0], "/job-result")
            self.assertEqual(requests[0][1]["reason"], "interrupted")
            def accepted(config, suffix, payload): return {"status": "success"}
            self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=accepted, nodequality_collector=unexpected, tcpquality_collector=unexpected), "interrupted")
            self.assertTrue(worker.load_active(state / "active.json")["failure_acknowledged"])

    def test_heartbeat_runs_during_blocked_collector_and_pending_retries_keep_exact_report(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            beat = threading.Event()
            probes, received = [], []
            result = {"schema": 1, "kind": "nodequality", "modules": {"network.json": {"test": True}}}
            def request(config, suffix, payload):
                if suffix == "/heartbeat":
                    self.assertEqual(payload["direction"], "nodequality")
                    beat.set()
                    return {"status": "success"}
                if suffix == "/nodequality/report":
                    received.append(payload["report"])
                    return None
                self.assertEqual(suffix, "/poll")
                return {"status": "success", "job": {"id": JOB_ID, "direction": "nodequality"}}
            def collect(*args, **kwargs):
                probes.append(1)
                self.assertTrue(beat.wait(1), "heartbeat must run independently while collector blocks")
                return result
            original = worker.JobHeartbeat
            def fast(*args, **kwargs): return original(*args, interval=0.01, **kwargs)
            with mock.patch.object(worker, "JobHeartbeat", side_effect=fast):
                self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, nodequality_collector=collect), "upload_pending")
                original_bytes = (state / "pending.json").read_bytes()
                self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, nodequality_collector=collect), "upload_pending")
                self.assertEqual((state / "pending.json").read_bytes(), original_bytes)
            self.assertEqual(len(probes), 1)
            self.assertEqual(received, [result, result])


if __name__ == "__main__":
    unittest.main()
