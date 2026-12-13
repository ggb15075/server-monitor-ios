import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("route_worker", SCRIPTS / "route_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
JOB_ID = "34b5009a-149d-4d74-afdf-b5f628e3b7b7"


class RouteWorkerTests(unittest.TestCase):
    def test_retired_jobs_never_launch_a_probe_and_old_panel_lease_is_released(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            for direction in ("forward", "return"):
                with self.subTest(direction=direction):
                    calls = []
                    def request(config, suffix, payload):
                        calls.append((suffix, payload))
                        return {"status": "success", "job": {"id": JOB_ID, "direction": direction}}
                    forbidden = mock.Mock(side_effect=AssertionError("No standalone route collection"))
                    self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                        requester=request, nodequality_collector=forbidden, tcpquality_collector=forbidden), "idle")
                    forbidden.assert_not_called()
                    self.assertEqual(calls[0], ("/poll", {"capabilities": ["nodequality", "tcpquality"]}))
                    if direction == "return":
                        self.assertEqual(calls[1][0], "/job-result")
                        self.assertEqual(calls[1][1]["job_id"], JOB_ID)
                    self.assertEqual(len(calls), 2 if direction == "return" else 1)
                    self.assertFalse((state / "pending.json").exists())
                    self.assertFalse((state / "active.json").exists())

    def test_capability_fallback_only_on_explicit_protocol_rejection(self):
        # A timeout or server error could follow a successful claim. Retrying
        # immediately under different capabilities could strand that task.
        for code in (None, 400, 401, 409, 502):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                polls = []
                def request(config, suffix, payload, *, status_out=None):
                    self.assertEqual(suffix, "/poll")
                    polls.append(payload["capabilities"])
                    if len(polls) == 1:
                        if code is not None:
                            status_out.append(code)
                        return None
                    return {"status": "success", "job": None}
                forbidden = mock.Mock(side_effect=AssertionError("Unexpected collection"))
                with mock.patch.object(worker, "request_json", request):
                    outcome = worker.run_once(state / "config", "/nexttrace", state,
                        requester=request, nodequality_collector=forbidden, tcpquality_collector=forbidden)
                self.assertEqual(outcome, "idle" if code == 400 else "offline")
                expected = [["nodequality", "tcpquality"]]
                if code == 400:
                    expected.append(["nodequality"])
                self.assertEqual(polls, expected)
                forbidden.assert_not_called()

    def test_legacy_result_can_be_delivered_once_without_running_a_collector(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            job = {"id": JOB_ID, "direction": "return"}
            report = {"schema": 1, "paths": [{"carrier": "电信", "hops": []}]}
            worker.save_pending(state / "pending.json", {"job": job, "report": report})
            def request(config, suffix, payload):
                calls.append((suffix, payload))
                return {"status": "success"} if suffix == "/heartbeat" or len(calls) > 2 else None
            forbidden = mock.Mock(side_effect=AssertionError("Must not probe a saved result"))
            for expected in ("upload_pending", "completed"):
                self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state, requester=request,
                    nodequality_collector=forbidden, tcpquality_collector=forbidden), expected)
                self.assertEqual((state / "pending.json").exists(), expected == "upload_pending")
            forbidden.assert_not_called()
            self.assertEqual([suffix for suffix, _ in calls], ["/heartbeat", ""] * 2)
            self.assertEqual(calls[1][1], {"job_id": JOB_ID, "report": report})
            self.assertEqual(calls[1], calls[3])

    def test_only_fixed_quality_uuid_jobs_are_accepted(self):
        for direction in ("nodequality", "tcpquality"):
            job = {"id": JOB_ID, "direction": direction}
            self.assertEqual(worker.valid_job(dict(job, command="ignored", target="ignored")), job)
        for job in [None, {}, {"id": JOB_ID, "direction": "forward"}, {"id": JOB_ID, "direction": "return"},
                    {"id": "$(touch /tmp/a)", "direction": "nodequality"},
                    {"id": 10, "direction": "tcpquality"}]:
            with self.subTest(job=job):
                self.assertIsNone(worker.valid_job(job))

    def test_collection_failure_reports_generic_error_without_credentials(self):
        for direction in ("nodequality", "tcpquality"):
            with self.subTest(direction=direction), tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                calls = []
                def request(config, suffix, payload):
                    calls.append((suffix, payload))
                    return {"status": "success", "job": {"id": JOB_ID, "direction": direction}}
                fail = mock.Mock(side_effect=OSError("do not disclose node-secret"))
                self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                    requester=request, nodequality_collector=fail, tcpquality_collector=fail), "failed")
                fail.assert_called_once()
                self.assertEqual(calls[1][0], "/job-result")
                self.assertEqual(calls[1][1]["job_id"], JOB_ID)
                self.assertEqual(calls[1][1]["direction"], direction)
                self.assertNotIn("node-secret", json.dumps(calls))

    def test_poll_credentials_stay_in_stdin_and_redirects_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            config.write_text(json.dumps({"endpoint": "https://monitor.example.test", "token": "node-secret"}))
            calls = []
            def request(command, **kwargs):
                calls.append((command, kwargs))
                return subprocess.CompletedProcess(command, 0, '{"status":"success","job":null}\n200', "")
            response = worker.request_json(config, "/poll", {}, runner=request)
            self.assertIsNone(response["job"])
            command, kwargs = calls[0]
            self.assertNotIn("node-secret", " ".join(command))
            self.assertNotIn("--location", command)
            self.assertNotIn("--insecure", command)
            self.assertEqual(command[-1], "https://monitor.example.test/api/yunshao/routes/poll")
            self.assertEqual(json.loads(kwargs["input"]), {"token": "node-secret"})
            def redirect(command, **kwargs):
                return subprocess.CompletedProcess(command, 0, '{"status":"success"}\n302', "")
            self.assertIsNone(worker.request_json(config, "/poll", {}, runner=redirect))

    def test_bad_pending_state_does_not_claim_or_rerun_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "pending.json").write_text("{broken")
            def unexpected(*args, **kwargs):
                self.fail("pending corruption must not cause another probe")
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=unexpected, nodequality_collector=unexpected, tcpquality_collector=unexpected), "pending_invalid")

    def test_expired_and_rejected_reports_are_cleared_so_next_manual_job_can_run(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            job = {"id": JOB_ID, "direction": "return"}
            worker.save_pending(state / "pending.json", {"job": job,
                "report": {"schema": 1, "checked_at": "2000-01-01T00:00:00Z"}})
            def request(config, suffix, payload):
                calls.append((suffix, payload))
                return {"status": "success"}
            def unexpected(*args, **kwargs):
                self.fail("old report must not be probed or uploaded again")
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=request, nodequality_collector=unexpected, tcpquality_collector=unexpected), "expired")
            self.assertFalse((state / "pending.json").exists())
            self.assertEqual(calls[0][0], "/job-result")
            for code in (400, 409):
                with self.subTest(code=code):
                    worker.save_pending(state / "pending.json", {"job": job, "report": {"schema": 1}})
                    def rejected(config, suffix, payload, *, status_out=None):
                        if suffix in ("/heartbeat", "/job-result"):
                            return {"status": "success"}
                        self.assertEqual(suffix, "")
                        status_out.append(code)
                        return None
                    with mock.patch.object(worker, "request_json", rejected):
                        self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                            requester=rejected, nodequality_collector=unexpected,
                            tcpquality_collector=unexpected), "rejected")
                    self.assertFalse((state / "pending.json").exists())
                    self.assertTrue(worker.load_active(state / "active.json")["failure_acknowledged"])


if __name__ == "__main__":
    unittest.main()
