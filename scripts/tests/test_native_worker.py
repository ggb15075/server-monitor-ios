from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import route_worker as worker

JOB_ID = "34b5009a-149d-4d74-afdf-b5f628e3b7b7"
NOW = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
REPORT = {"schema": 1, "checked_at": "2026-12-07T15:00:00Z", "addresses": [
    {"version": 4, "status": "ok", "data": {"ip": "1.1.1.1", "score": 10,
                                           "residential": True, "broadcast": False}}]}


class NativeWorkerTests(unittest.TestCase):
    def test_persist_retry_does_not_repeat_measurements_or_touch_routes_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            route_pending = state / "pending.json"
            route_pending.write_text("old route report", encoding="utf-8")
            calls = []
            accepted = False
            def request(config, suffix, body, **kwargs):
                calls.append((suffix, body))
                if suffix.endswith("/poll"):
                    return {"status": "success", "job": {"id": JOB_ID, "versions": [4],
                                                          "url": "https://untrusted.test"}}
                return {"status": "success"} if accepted else None
            measures = []
            def collect(families):
                measures.append(families)
                return REPORT
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=request, collector=collect, clock=lambda: NOW), "upload_pending")
            pending = state / "ip-quality-pending.json"
            self.assertTrue(pending.exists())
            self.assertEqual(json.loads(pending.read_text(encoding="utf-8"))["job"], {"id": JOB_ID, "versions": [4]})
            accepted = True
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=request, collector=collect, clock=lambda: NOW), "completed")
            self.assertFalse(pending.exists())
            self.assertEqual(measures, [[4]])
            self.assertEqual([suffix for suffix, _ in calls].count("/ip-quality/poll"), 1)
            self.assertEqual(route_pending.read_text(encoding="utf-8"), "old route report")

    def test_invalid_jobs_never_run_remote_supplied_arguments(self):
        for job in [None, {"id": "$(touch /tmp/x)", "versions": [4]},
                    {"id": JOB_ID, "versions": ["4"]}, {"id": JOB_ID, "versions": [True]},
                    {"id": JOB_ID, "versions": [4, 4]}]:
            self.assertIsNone(worker.valid_quality_job(job))

    def test_collection_error_is_uploaded_without_exception_or_false_attributes(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            uploaded = []
            def request(config, suffix, body, **kwargs):
                if suffix.endswith("/poll"):
                    return {"status": "success", "job": {"id": JOB_ID, "versions": [4, 6]}}
                uploaded.append(body)
                return {"status": "success"}
            def fail(*args):
                raise OSError("private secret must not be uploaded")
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=request, collector=fail, clock=lambda: NOW), "completed")
            self.assertNotIn("private secret", json.dumps(uploaded))
            self.assertEqual(uploaded[0]["report"]["addresses"], [
                {"version": 4, "status": "error", "data": None}, {"version": 6, "status": "error", "data": None}])

    def test_expired_and_server_rejected_pending_are_released(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            pending = state / "ip-quality-pending.json"
            def unexpected(*args, **kwargs):
                self.fail("Must not poll or measure while processing persisted output")
            worker.save_pending(pending, {"job": {"id": JOB_ID, "versions": [4]}, "report": REPORT})
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=unexpected, collector=unexpected, clock=lambda: NOW + timedelta(hours=2)), "expired")
            self.assertFalse(pending.exists())
            worker.save_pending(pending, {"job": {"id": JOB_ID, "versions": [4]}, "report": REPORT})
            def rejected(config, suffix, body, **kwargs):
                self.assertEqual(suffix, "/ip-quality/report")
                kwargs["status_out"].append(409)
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=rejected, collector=unexpected, clock=lambda: NOW), "rejected")
            self.assertFalse(pending.exists())

    def test_corrupt_native_pending_never_reprobes(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "ip-quality-pending.json").write_text("{broken", encoding="utf-8")
            def unexpected(*args, **kwargs):
                self.fail("Corrupt persisted output must not trigger probes")
            self.assertEqual(worker.run_quality_once(state / "agent.json", state,
                requester=unexpected, collector=unexpected, clock=lambda: NOW), "pending_invalid")

    def test_http_rejection_is_visible_without_leaking_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            config.write_text(json.dumps({"endpoint": "https://monitor.example.test", "token": "private-token"}))
            statuses = []
            def reject(command, **kwargs):
                self.assertNotIn("private-token", " ".join(command))
                return subprocess.CompletedProcess(command, 0, '{"status":"error"}\n409', '')
            self.assertIsNone(worker.request_json(config, "/ip-quality/report", {}, runner=reject, status_out=statuses))
            self.assertEqual(statuses, [409])

    def test_once_reports_failure_in_either_independent_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            binary = state / "nexttrace"
            binary.write_bytes(b"placeholder")
            arguments = ["route_worker.py", "--agent-config", str(state / "agent.json"),
                         "--nexttrace", str(binary), "--state-dir", str(state), "--once"]
            for route_status, quality_status, expected in [
                    ("completed", "completed", 0), ("idle", "idle", 0),
                    ("completed", "idle", 0), ("idle", "completed", 0),
                    ("idle", "upload_pending", 1), ("completed", "rejected", 1),
                    ("idle", "storage_error", 1), ("idle", "offline", 1),
                    ("idle", "pending_invalid", 1), ("offline", "completed", 1)]:
                with self.subTest(route=route_status, native=quality_status), \
                        patch.object(sys, "argv", arguments), \
                        patch.object(worker, "agent_endpoint_and_token", return_value=("https://monitor.example", "token")), \
                        patch.object(worker, "worker_lock", return_value=nullcontext()), \
                        patch.object(worker.signal, "signal"), \
                        patch.object(worker, "run_quality_once", return_value=quality_status) as native_run, \
                        patch.object(worker, "run_once", return_value=route_status) as route_run:
                    self.assertEqual(worker.main(), expected)
                    native_run.assert_called_once()
                    route_run.assert_called_once()

    def test_native_poll_and_upload_complete_while_nodequality_collection_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            binary = state / "nexttrace"
            binary.write_bytes(b"placeholder")
            arguments = ["route_worker.py", "--agent-config", str(state / "agent.json"),
                         "--nexttrace", str(binary), "--state-dir", str(state), "--interval", "5"]
            route_started = threading.Event()
            native_uploaded = threading.Event()
            report_uploaded = threading.Event()
            handlers, threads, joins = {}, [], []
            failures = []
            original_thread = threading.Thread
            actual_route, actual_native = worker.run_once, worker.run_quality_once
            class RecordedThread(original_thread):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    threads.append(self)
                def join(self, timeout=None):
                    joins.append((self.name, timeout))
                    return super().join(timeout)
            def native_request(config, suffix, body, **kwargs):
                if suffix.endswith("/poll"):
                    if not route_started.wait(2):
                        failures.append("NodeQuality did not begin before the native task")
                        return {"status": "success", "job": None}
                    return {"status": "success", "job": {"id": JOB_ID, "versions": [4]}}
                self.assertEqual(suffix, "/ip-quality/report")
                self.assertEqual(body["report"], REPORT)
                native_uploaded.set()
                return {"status": "success"}
            def route_request(config, suffix, body):
                if suffix == "/poll":
                    return {"status": "success", "job": {"id": JOB_ID, "direction": "nodequality"}}
                if suffix == "/nodequality/report":
                    self.assertEqual(body["report"]["kind"], "nodequality")
                    report_uploaded.set()
                return {"status": "success"}
            def blocked_route(*args, **kwargs):
                route_started.set()
                if not native_uploaded.wait(2):
                    failures.append("IPPure could not upload while NodeQuality was blocked")
                return {"schema": 1, "kind": "nodequality"}
            def native_run(config, root):
                return actual_native(config, root, requester=native_request,
                                     collector=lambda families: REPORT, clock=lambda: NOW)
            def route_run(config, executable, root):
                try:
                    return actual_route(config, executable, root, requester=route_request,
                                        nodequality_collector=blocked_route)
                finally:
                    handlers[worker.signal.SIGTERM](None, None)
            with patch.object(sys, "argv", arguments), \
                    patch.object(worker, "agent_endpoint_and_token", return_value=("https://monitor.example", "token")), \
                    patch.object(worker, "worker_lock", return_value=nullcontext()), \
                    patch.object(worker.signal, "signal", side_effect=lambda number, handler: handlers.update({number: handler})), \
                    patch.object(worker.threading, "Thread", RecordedThread), \
                    patch.object(worker, "run_quality_once", side_effect=native_run), \
                    patch.object(worker, "run_once", side_effect=route_run):
                self.assertEqual(worker.main(), 0)
            self.assertEqual(failures, [])
            self.assertTrue(native_uploaded.is_set())
            self.assertTrue(report_uploaded.is_set())
            quality_threads = [item for item in threads if item.name == "yunshao-ip-quality"]
            heartbeat_threads = [item for item in threads if item.name == "yunshao-route-heartbeat"]
            self.assertEqual(len(quality_threads), 1)
            self.assertTrue(heartbeat_threads)
            self.assertEqual(len(quality_threads) + len(heartbeat_threads), len(threads))
            self.assertTrue(all(item.daemon for item in threads))
            self.assertEqual(joins.count(("yunshao-ip-quality", 1)), 1)
            self.assertEqual(len(joins), len(threads))
            self.assertTrue(all(timeout == 1 for _, timeout in joins))
            self.assertTrue(all(not item.is_alive() for item in threads))
            self.assertFalse((state / "ip-quality-pending.json").exists())


if __name__ == "__main__":
    unittest.main()
