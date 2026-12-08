from datetime import timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from test_route_hub import FakeRPC, NOW, NODE, OTHER, TOKEN, report, hub_module as hub
from test_route_worker import worker, JOB_ID
from route_jobs import RouteJobs, JobError, stamp


class HeartbeatQueueTests(unittest.TestCase):
    def test_renewal_stage_and_runtime_persist_but_hard_deadline_never_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.db"
            jobs = RouteJobs(path)
            queued = jobs.enqueue({NODE: {}}, ["return"], NOW)[0]
            jobs.claim("return", NOW, NODE)
            for minutes in (10, 20, 30, 40):
                jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=minutes), stage="collecting", progress=minutes)
            latest = jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=41), stage="upload_pending", progress=100)
            self.assertEqual(latest["hard_deadline"], stamp(NOW + timedelta(minutes=45)))
            self.assertEqual(latest["elapsed_seconds"], 41 * 60)
            jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=40), stage="collecting", progress=0)
            row = jobs.verify(queued["id"], NODE, "return", NOW + timedelta(minutes=42))
            self.assertEqual(row["stage"], "upload_pending")
            self.assertEqual(row["progress"], 100)
            self.assertEqual(row["lease_until"], stamp(NOW + timedelta(minutes=45)))
            jobs.close()
            jobs = RouteJobs(path)
            self.assertEqual(jobs.status(NOW + timedelta(minutes=43), {NODE})["jobs"][0]["stage"], "upload_pending")
            with self.assertRaises(JobError):
                jobs.heartbeat(queued["id"], NODE, NOW + timedelta(minutes=45), stage="collecting")
            final = jobs.status(NOW + timedelta(minutes=45), {NODE})["jobs"][0]
            self.assertEqual((final["status"], final["stage"]), ("failed", "timed_out"))
            jobs.close()

    def test_only_running_owner_capability_can_renew_and_terminal_results_are_idempotent(self):
        jobs = RouteJobs()
        task = jobs.enqueue({NODE: {}}, ["return"], NOW)[0]
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, stage="collecting")
        jobs.claim("return", NOW, NODE)
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], OTHER, NOW, stage="collecting")
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, stage="collecting", progress=True)
        jobs.finish(task["id"], NODE, "return", NOW, error="interrupted", stage="interrupted")
        jobs.finish(task["id"], NODE, "return", NOW + timedelta(seconds=1), error="replay", stage="interrupted")
        self.assertEqual(jobs.status(NOW, {NODE})["jobs"][0]["error"], "interrupted")
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, stage="collecting")
        new = jobs.enqueue({NODE: {}}, ["return"], NOW + timedelta(seconds=2))[0]
        self.assertNotEqual(new["id"], task["id"])
        jobs.close()

    def test_additive_migration_keeps_old_workers_original_lease(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE route_jobs (id TEXT PRIMARY KEY,uuid TEXT,direction TEXT,status TEXT,trigger TEXT,created_at TEXT,started_at TEXT,finished_at TEXT,error TEXT,target TEXT,lease_until TEXT,report TEXT)")
            db.execute("INSERT INTO route_jobs(id,uuid,direction,status,trigger,created_at,started_at,lease_until) VALUES(?,?,'return','running','manual',?,?,?)",
                       (JOB_ID, NODE, stamp(NOW), stamp(NOW), stamp(NOW + timedelta(minutes=15))))
            db.commit(); db.close()
            jobs = RouteJobs(path)
            row = jobs.status(NOW + timedelta(minutes=1), {NODE})["jobs"][0]
            self.assertEqual(row["stage"], "collecting")
            self.assertEqual(row["hard_deadline"], stamp(NOW + timedelta(minutes=45)))
            self.assertEqual(jobs.status(NOW + timedelta(minutes=16), {NODE})["jobs"][0]["stage"], "timed_out")
            jobs.close()

    def test_hub_auth_and_fixed_payload_do_not_allow_cross_node_or_shell_fields(self):
        service = hub.RouteHub(FakeRPC(), clock=lambda: NOW)
        task = service.jobs.enqueue({NODE: {}}, ["return"], NOW)[0]
        service.poll({"token": TOKEN})
        body = {"token": TOKEN, "job_id": task["id"], "stage": "upload_pending", "progress": 100}
        self.assertEqual(service.heartbeat(body)["job"]["stage"], "upload_pending")
        with self.assertRaises(JobError): service.heartbeat({**body, "token": "other-secret"})
        with self.assertRaises(hub.InvalidReport): service.heartbeat({**body, "command": "id"})
        with self.assertRaises(hub.InvalidReport): service.heartbeat({**body, "stage": []})
        service.job_result({"token": TOKEN, "job_id": task["id"], "reason": "interrupted"})
        state = service.jobs.status(NOW, {NODE})["jobs"][0]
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
            self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, collector=unexpected), "interruption_pending")
            self.assertEqual(requests[0][0], "/job-result")
            self.assertEqual(requests[0][1]["reason"], "interrupted")
            def accepted(config, suffix, payload): return {"status": "success"}
            self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=accepted, collector=unexpected), "interrupted")
            self.assertTrue(worker.load_active(state / "active.json")["failure_acknowledged"])

    def test_heartbeat_runs_during_blocked_collector_and_pending_retries_keep_exact_report(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            beat = threading.Event()
            probes, received = [], []
            result = {"schema": 1, "paths": [{"hops": [{"ttl": 1, "ip": "59.43.1.1"}]}]}
            def request(config, suffix, payload):
                if suffix == "/heartbeat": beat.set(); return {"status": "success"}
                return {"status": "success", "job": {"id": JOB_ID, "direction": "return"}}
            def collect(*args):
                probes.append(1)
                self.assertTrue(beat.wait(1), "heartbeat must run independently while collector blocks")
                return result
            def reject(actual, config, **kwargs): received.append(actual); return False
            original = worker.JobHeartbeat
            def fast(*args, **kwargs): return original(*args, interval=0.01, **kwargs)
            with mock.patch.object(worker, "JobHeartbeat", side_effect=fast):
                self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, collector=collect, uploader=reject), "upload_pending")
                original_bytes = (state / "pending.json").read_bytes()
                self.assertEqual(worker.run_once(state / "config", "/nexttrace", state, requester=request, collector=collect, uploader=reject), "upload_pending")
                self.assertEqual((state / "pending.json").read_bytes(), original_bytes)
            self.assertEqual(len(probes), 1)
            self.assertEqual(received, [result, result])


if __name__ == "__main__":
    unittest.main()
