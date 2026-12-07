import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("route_worker", SCRIPTS / "route_worker.py")
worker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(worker)
JOB_ID = "34b5009a-149d-4d74-afdf-b5f628e3b7b7"


class RouteWorkerTests(unittest.TestCase):
    def test_claim_measure_upload_and_retry_without_repeating_probes(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            report = {"schema": 1, "paths": [{"carrier": "电信", "hops": []}]}
            def request(config, suffix, payload):
                calls.append(("request", suffix, payload))
                return {"status": "success", "job": {"id": JOB_ID, "direction": "return",
                        "command": "untrusted", "target": "untrusted"}}
            def collect(binary, timeout, root):
                calls.append(("collect", binary, timeout))
                return report
            def rejected(report, config, **kwargs):
                calls.append(("upload", kwargs["job_id"]))
                return False
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=request, collector=collect, uploader=rejected), "upload_pending")
            self.assertTrue((state / "pending.json").exists())
            persisted = json.loads((state / "pending.json").read_text(encoding="utf-8"))
            self.assertEqual(persisted["job"], {"id": JOB_ID, "direction": "return"})
            def accepted(actual, config, **kwargs):
                self.assertEqual(actual, report)
                self.assertEqual(kwargs["job_id"], JOB_ID)
                return True
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=request, collector=collect, uploader=accepted), "completed")
            self.assertFalse((state / "pending.json").exists())
            self.assertEqual(len([call for call in calls if call[0] == "request"]), 1)
            self.assertEqual(len([call for call in calls if call[0] == "collect"]), 1)

    def test_only_fixed_return_uuid_jobs_are_accepted(self):
        for job in [None, {}, {"id": JOB_ID, "direction": "forward"},
                    {"id": "$(touch /tmp/a)", "direction": "return"},
                    {"id": 10, "direction": "return"}]:
            with self.subTest(job=job):
                self.assertIsNone(worker.valid_job(job))

    def test_collection_failure_reports_generic_error_without_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            calls = []
            def request(config, suffix, payload):
                calls.append((suffix, payload))
                return {"status": "success", "job": {"id": JOB_ID, "direction": "return"}}
            def fail(*args):
                raise OSError("do not disclose node-secret")
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=request, collector=fail), "failed")
            self.assertEqual(calls[1][0], "/job-result")
            self.assertEqual(calls[1][1]["job_id"], JOB_ID)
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
                requester=unexpected, collector=unexpected, uploader=unexpected), "pending_invalid")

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
                requester=request, collector=unexpected, uploader=unexpected), "expired")
            self.assertFalse((state / "pending.json").exists())
            self.assertEqual(calls[0][0], "/job-result")
            worker.save_pending(state / "pending.json", {"job": job, "report": {"schema": 1}})
            def rejected(report, config, **kwargs):
                kwargs["status_out"].append(409)
                return False
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                requester=request, collector=unexpected, uploader=rejected), "rejected")
            self.assertFalse((state / "pending.json").exists())


if __name__ == "__main__":
    unittest.main()
