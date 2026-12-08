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
    def test_builtin_collector_uses_four_target_detailed_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            probes = []
            reports = []

            def request(config, suffix, payload):
                self.assertIn(suffix, ("/poll", "/heartbeat"))
                if suffix == "/heartbeat":
                    return {"status": "success"}
                return {"status": "success", "job": {"id": JOB_ID, "direction": "return"}}

            def collect_target(binary, carrier, target, **kwargs):
                probes.append((binary, carrier, target, kwargs["timeout"], kwargs))
                return {"carrier": carrier, "target": target, "hops": [],
                        "reached_target": False}, "{}", ""

            def upload(report, config, **kwargs):
                reports.append(report)
                self.assertEqual(kwargs["job_id"], JOB_ID)
                return True

            # Exercise the real default collector rather than an injected
            # replacement; only DNS and the external probes are simulated.
            with mock.patch.object(worker.routes.netquality_route, "collect_target", side_effect=collect_target), \
                    mock.patch.object(worker.routes.socket, "getaddrinfo", return_value=[]):
                self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state,
                    requester=request, uploader=upload), "completed")
            self.assertEqual(len(probes), 4)
            self.assertEqual([probe[2] for probe in probes],
                             [item["hostname"] for item in worker.routes.DETAILED_TARGETS])
            self.assertTrue(all(probe[0] == "/nexttrace" and probe[3] == 600 for probe in probes))
            self.assertEqual([probe[4]["index"] for probe in probes], [0, 1, 2, 3])
            self.assertEqual(len(reports), 1)
            self.assertEqual({key: reports[0][key] for key in worker.routes.DETAILED_PROFILE},
                             {"probe_mode": "detailed", "protocol": "TCP",
                              "queries": 8, "packet_size": 1400})
            self.assertEqual(len(reports[0]["paths"]), 4)
            self.assertEqual(reports[0]["collector"], worker.routes.DETAILED_COLLECTOR)
            self.assertFalse((state / "pending.json").exists())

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
            self.assertEqual(len([call for call in calls if call[0] == "request" and call[1] == "/poll"]), 1)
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
