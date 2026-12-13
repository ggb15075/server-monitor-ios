"""Fixed NodeQuality capability integration, with synthetic reports only."""
from datetime import datetime, timedelta, timezone
import copy
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import route_hub as hub
import route_worker as worker
from route_jobs import (RouteJobs, JobError, NODEQUALITY_RUNTIME, official_report_url,
                        DAILY_NODEQUALITY_EXCLUDED, NODEQUALITY_DISABLED, ReportNotFound)
import test_route_jobs as legacy

NODE, OTHER, TOKEN, NOW = legacy.NODE, legacy.OTHER, legacy.TOKEN, legacy.NOW

JOB_ID = "34b5009a-149d-4d74-afdf-b5f628e3b7b7"
ALIYUN = "e28ebdcf-b379-4050-b368-b4f68745a4f8"
RECORDED_ALIYUN = "e28ebdcf-f013-43fc-874a-fd1d83914432"


def full_report(now=NOW):
    return {"schema": 1, "kind": "nodequality", "checked_at": hub.iso_time(now),
            "script": {"url": "https://run.NodeQuality.com", "sha256": "a" * 64},
            "official_report_url": "https://nodequality.com/r/" + "T" * 32,
            "modules": {"hardware.json": {"unknown_future_field": {"null": None, "zero": 0, "false": False}},
                        "network.json": [1, {"new_column": "原数据"}], "ip.json": None, "backroute.json": {}},
            "module_status": {"ip.json": {"status": "missing", "log_file": "ip.log"}},
            "logs": {"network.log": "<script>untrusted()</script>\n" + "原始日志" * 70000},
            "archive_sha256": "b" * 64, "upload_response": '{"url":"https://nodequality.com/r/' + 'T' * 32 + '"}',
            "future_top_level": {"unrecognized": [False, 0, None]}}


class NodeQualityQueueTests(unittest.TestCase):
    def test_official_destinations_are_exact_and_status_never_exposes_an_untrusted_url(self):
        suffix = "/r/" + "T" * 32
        value = "https://nodequality.com" + suffix
        self.assertEqual(official_report_url(value), value)
        unsafe = [None, 12, "http://nodequality.com" + suffix, "https://nodequality.com.evil.test" + suffix,
                  "https://evil.test@nodequality.com" + suffix, "https://nodequality.com:443" + suffix,
                  "https://nodequality.com" + suffix + "?redirect=https://evil.test",
                  "https://nodequality.com" + suffix + "#fragment", "//nodequality.com" + suffix,
                  "javascript:alert(1)", "https://nodequality.com/r/short",
                  "https://nodequality.com" + suffix + "\r\nLocation: https://evil.test",
                  "https://nodequality.com" + suffix + "\n"]
        for value in unsafe:
            self.assertIsNone(official_report_url(value))
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim("nodequality", NOW, NODE, capabilities=["nodequality"])
        task = jobs.enqueue({NODE: {}}, ["nodequality"], NOW)[0]
        jobs.claim("nodequality", NOW, NODE, capabilities=["nodequality"])
        jobs.finish(task["id"], NODE, "nodequality", NOW, report=full_report())
        for value in unsafe:
            with jobs.transaction() as db:
                db.execute("UPDATE route_jobs SET report=? WHERE id=?",
                           (json.dumps({**full_report(), "official_report_url": value}), task["id"]))
            status = jobs.status(NOW, {NODE}, NODE)
            for item in (status["full_report"], status["full_reports"][0], status["full_report_job"]):
                self.assertIsNone(item["official_report_url"])

    def test_daily_schedule_queues_full_reports_only_for_recently_capable_nodes(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        nodes = {NODE: {}, OTHER: {}}
        self.assertEqual(jobs.enqueue(nodes, ["nodequality"], NOW), [])
        at_eight = NOW.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        jobs.claim(None, at_eight, NODE, capabilities=["nodequality"])
        jobs.claim(None, at_eight, OTHER, capabilities=[])
        self.assertTrue(jobs.status(at_eight, set(nodes), NODE)["nodequality_available"])
        self.assertFalse(jobs.status(at_eight, set(nodes), OTHER)["nodequality_available"])

        self.assertTrue(jobs.daily(nodes, at_eight))
        self.assertFalse(jobs.daily(nodes, at_eight + timedelta(minutes=10)))
        queued = jobs.status(at_eight, set(nodes))["jobs"]
        full = jobs.db.execute("SELECT uuid,trigger,status FROM route_jobs WHERE direction='nodequality'").fetchall()
        self.assertEqual(len(full), 1)
        self.assertEqual(tuple(full[0]), (NODE, "automatic", "queued"))
        self.assertEqual(jobs.status(at_eight, set(nodes), NODE)["full_report_job"]["trigger"], "automatic")
        self.assertIsNone(jobs.status(at_eight, set(nodes), OTHER)["full_report_job"])
        self.assertEqual(queued, [])

    def test_daily_schedule_excludes_aliyun_but_keeps_other_capable_nodes(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        other = NODE
        self.assertEqual(NODEQUALITY_DISABLED, {ALIYUN, RECORDED_ALIYUN})
        self.assertEqual(DAILY_NODEQUALITY_EXCLUDED, NODEQUALITY_DISABLED)
        nodes = {ALIYUN: {}, RECORDED_ALIYUN: {}, other: {}}
        at_eight = NOW.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        for identifier in nodes:
            jobs.claim(None, at_eight, identifier, capabilities=["nodequality"])

        self.assertTrue(jobs.daily(nodes, at_eight))
        full = jobs.db.execute("SELECT uuid,trigger,status FROM route_jobs WHERE direction='nodequality' ORDER BY uuid").fetchall()
        self.assertEqual([tuple(row) for row in full], [(other, "automatic", "queued")])
        for aliyun in (ALIYUN, RECORDED_ALIYUN):
            status = jobs.status(at_eight, set(nodes), aliyun)
            self.assertFalse(status["nodequality_available"])
            self.assertIsNone(status["full_report_job"])
            self.assertEqual(status["jobs"], [])
        self.assertEqual(jobs.status(at_eight, set(nodes), other)["full_report_job"]["trigger"], "automatic")
        count = jobs.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0]
        self.assertFalse(jobs.daily(nodes, at_eight + timedelta(minutes=10)))
        self.assertEqual(jobs.db.execute("SELECT COUNT(*) FROM route_jobs").fetchone()[0], count)

    def test_disabled_full_report_history_is_hidden_without_deleting_it(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        # Model a successful report retained from before this node was disabled.
        jobs.claim("nodequality", NOW, NODE, capabilities=["nodequality"])
        task = jobs.enqueue({NODE: {}}, ["nodequality"], NOW)[0]
        jobs.claim("nodequality", NOW, NODE)
        jobs.finish(task["id"], NODE, "nodequality", NOW, report=full_report())
        report_id = jobs.status(NOW, {NODE}, NODE)["full_report"]["report_id"]
        with jobs.transaction() as db:
            db.execute("UPDATE route_jobs SET uuid=? WHERE id=?", (ALIYUN, task["id"]))
        jobs.claim(None, NOW, ALIYUN, capabilities=["nodequality"])
        self.assertEqual(jobs.enqueue({ALIYUN: {}}, ["nodequality"], NOW), [])
        self.assertIsNone(jobs.claim("nodequality", NOW, ALIYUN, capabilities=["nodequality"]))
        for selected in (None, ALIYUN):
            status = jobs.status(NOW, {ALIYUN}, selected)
            self.assertFalse(status["nodequality_available"])
            self.assertIsNone(status["full_report"])
            self.assertIsNone(status["full_report_job"])
            self.assertEqual(status["full_reports"], [])
        with self.assertRaises(ReportNotFound):
            jobs.report(report_id, NOW, {ALIYUN})
        self.assertEqual(jobs.db.execute("SELECT status FROM route_jobs WHERE id=?", (task["id"],)).fetchone()[0],
                         "succeeded")

    def test_full_report_has_independent_two_hour_limit_and_no_route_heartbeat(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        jobs.claim("nodequality", NOW, NODE, capabilities=["nodequality"])
        task = jobs.enqueue({NODE: {}}, ["nodequality"], NOW)[0]
        claimed = jobs.claim("nodequality", NOW, NODE)
        self.assertEqual(claimed["id"], task["id"])
        self.assertEqual(claimed["hard_deadline"], hub.iso_time(NOW + NODEQUALITY_RUNTIME))
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW, stage="collecting", direction="return")
        for minute in range(10, 120, 10):
            latest = jobs.heartbeat(task["id"], NODE, NOW + timedelta(minutes=minute),
                                    stage="collecting", direction="nodequality")
            self.assertEqual(latest["hard_deadline"], claimed["hard_deadline"])
        with self.assertRaises(JobError):
            jobs.heartbeat(task["id"], NODE, NOW + NODEQUALITY_RUNTIME, stage="upload_pending", direction="nodequality")

    def test_lost_claim_response_cannot_start_second_kind_on_busy_worker(self):
        jobs = RouteJobs()
        self.addCleanup(jobs.close)
        capabilities = ["tcpquality", "nodequality"]
        jobs.claim(None, NOW, NODE, capabilities=capabilities)
        tcp, full = jobs.enqueue({NODE: {}}, capabilities, NOW)
        for _ in range(2):
            claimed = jobs.claim(None, NOW, NODE, capabilities=capabilities)
            self.assertEqual(claimed["id"], tcp["id"])
        self.assertIsNone(jobs.claim(None, NOW, NODE, capabilities=["nodequality"]))
        self.assertEqual(jobs.db.execute("SELECT COUNT(*) FROM route_jobs WHERE status='running'").fetchone()[0], 1)
        jobs.finish(tcp["id"], NODE, "tcpquality", NOW, report={"schema": 1})
        self.assertEqual(jobs.claim(None, NOW, NODE, capabilities=capabilities)["id"], full["id"])
        jobs.enqueue({NODE: {}}, ["tcpquality"], NOW)
        self.assertIsNone(jobs.claim(None, NOW, NODE, capabilities=[]))
        self.assertEqual(jobs.db.execute("SELECT COUNT(*) FROM route_jobs WHERE status='running'").fetchone()[0], 1)
        self.assertEqual(full["direction"], "nodequality")


class NodeQualityHTTPTests(unittest.TestCase):
    setUp = legacy.JobHTTPTests.setUp
    tearDown = legacy.JobHTTPTests.tearDown
    request = legacy.JobHTTPTests.request
    def raw_get(self, path, headers=None):
        # Inspect the local compatibility redirect without visiting NodeQuality.
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request("GET", path, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def test_disabled_full_report_and_legacy_clients_cannot_create_route_jobs(self):
        self.rpc.value[ALIYUN] = {"uuid": ALIYUN, "token": "aliyun-test-secret"}
        admin = {"Authorization": "Bearer admin-test"}
        poll = {"token": "aliyun-test-secret", "capabilities": ["nodequality", "tcpquality"]}
        self.assertEqual(self.request("/poll", poll)[0], 200)
        code, queued = self.request("/run", {"uuid": ALIYUN, "direction": "both", "include_nodequality": True}, admin)
        self.assertEqual(code, 202)
        self.assertEqual(queued["jobs"], [])
        self.assertIsNone(self.request("/poll", poll)[1]["job"])
        code, status = self.request("/status?uuid=" + ALIYUN, headers=admin)
        self.assertEqual(code, 200)
        self.assertFalse(status["nodequality_available"])
        self.assertEqual(status["tcpquality_available"], [ALIYUN])
        self.assertIsNone(status["full_report_job"])
        self.assertEqual(status["jobs"], [])
        self.request("/poll", {"token": TOKEN, "capabilities": ["nodequality"]})
        code, bulk = self.request("/run", {"all": True, "direction": "both", "include_nodequality": True}, admin)
        self.assertEqual(code, 202)
        self.assertEqual([(j["uuid"], j["direction"]) for j in bulk["jobs"]], [(NODE, "nodequality")])
        status = self.request("/status", headers=admin)[1]
        self.assertEqual(status["nodequality_available_ids"], [NODE])
        self.assertEqual(list(status["nodequality_jobs"]), [NODE])
        self.assertEqual(self.rpc.edits, [])

    def test_complete_original_report_survives_private_json_and_never_edits_route_remark(self):
        self.assertEqual(self.request("/poll", {"token": TOKEN, "capabilities": ["nodequality"]})[0], 200)
        self.assertEqual(self.request("/poll", {"token": "other-secret"})[0], 200)
        code, queued = self.request("/run", {"all": True, "direction": "return", "include_nodequality": True},
                                    {"Authorization": "Bearer admin-test"})
        self.assertEqual(code, 202)
        full = [item for item in queued["jobs"] if item["direction"] == "nodequality"]
        self.assertEqual(len(full), 1)
        task = full[0]
        self.assertEqual(task["uuid"], NODE)
        claimed = self.request("/poll", {"token": TOKEN, "capabilities": ["nodequality"]})[1]["job"]
        self.assertEqual(claimed, {"id": task["id"], "direction": "nodequality"})
        report = full_report()
        payload = {"token": TOKEN, "job_id": task["id"], "report": report}
        self.assertEqual(self.request("/nodequality/report", {**payload, "token": "wrong"})[0], 401)
        self.assertEqual(self.request("", {**payload, "report": {**report, "logs": {}}})[0], 400)
        self.assertEqual(self.request("/nodequality/report", {**payload, "token": "other-secret"})[0], 409)
        edits_before = copy.deepcopy(self.rpc.edits)
        self.assertEqual(self.request("/nodequality/report", payload)[0], 200)
        self.assertEqual(self.request("/nodequality/report", payload)[0], 200)
        self.assertEqual(self.rpc.edits, edits_before)
        status = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})[1]
        self.assertEqual(status["full_report"]["id"], task["id"])
        self.assertEqual(status["full_report"]["official_report_url"], report["official_report_url"])
        self.assertEqual(status["full_reports"][0]["official_report_url"], report["official_report_url"])
        self.assertEqual(status["full_report_job"]["official_report_url"], report["official_report_url"])
        self.assertEqual([item["id"] for item in status["full_reports"]], [task["id"]])
        self.assertEqual(status["full_report_job"]["status"], "succeeded")
        self.assertEqual(status["jobs"], [])
        data_url = status["full_report"]["report_data_url"]
        self.assertEqual(self.raw_get(data_url)[0], 401)
        code, _, raw = self.raw_get(data_url, {"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 200)
        document = json.loads(raw)["report"]
        self.assertEqual(document["kind"], "nodequality")
        self.assertEqual(document["job"]["uuid"], NODE)
        self.assertEqual(document["report"], report)
        self.assertEqual(self.raw_get(status["full_report"]["report_url"])[0], 401)
        code, headers, body = self.raw_get(status["full_report"]["report_url"], {"Cookie": "session_token=viewer-test"})
        self.assertEqual(code, 302)
        self.assertEqual(headers["Location"], report["official_report_url"])
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", headers["Cache-Control"])
        self.assertEqual(body, b"")

        # A new attempt has independent progress while the previous complete
        # report remains available, and other-node viewers cannot retrieve it.
        later = NOW + timedelta(seconds=5)
        self.hub.clock = lambda: later
        new_jobs = self.request("/run", {"uuid": NODE, "direction": "nodequality"},
                                {"Authorization": "Bearer admin-test"})[1]["jobs"]
        self.assertNotEqual(new_jobs[0]["id"], task["id"])
        status = self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})[1]
        self.assertEqual(status["full_report"]["id"], task["id"])
        self.assertEqual(status["full_report_job"]["id"], new_jobs[0]["id"])
        self.assertEqual(status["full_report_job"]["status"], "queued")
        global_status = self.request("/status", headers={"Authorization": "Bearer admin-test"})[1]
        self.assertEqual([item["uuid"] for item in global_status["full_reports"]], [NODE])
        self.assertEqual(self.request(status["full_report"]["report_url"].removeprefix(hub.ROUTE_PATH) + "/revoke", {},
                                      {"Authorization": "Bearer admin-test"})[0], 200)
        self.assertIsNone(self.request("/status?uuid=" + NODE, headers={"Cookie": "session_token=viewer-test"})[1]["full_report"])

    def test_fixed_capability_and_types_reject_arbitrary_commands_and_route_reports(self):
        for body in [{"token": TOKEN, "capabilities": ["shell"]},
                     {"token": TOKEN, "capabilities": "nodequality"},
                     {"token": TOKEN, "capabilities": ["nodequality"], "command": "bash"}]:
            self.assertEqual(self.request("/poll", body)[0], 400)
        self.assertEqual(self.request("/run", {"uuid": NODE, "include_nodequality": "true"},
                                      {"Authorization": "Bearer admin-test"})[0], 400)
        for changes in [{"kind": "return"}, {"official_report_url": "https://evil.example/r/" + "a" * 32},
                        {"script": {"url": "https://evil.example", "sha256": "a" * 64}},
                        {"modules": {"missing.json": None}}]:
            with self.assertRaises(hub.InvalidReport):
                hub.validate_nodequality_report({**full_report(), **changes}, NOW)


class NodeQualityWorkerTests(unittest.TestCase):
    def test_official_collection_runs_once_and_exact_result_retries_from_durable_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            collection = []
            uploads = []
            requests = []
            original = full_report(datetime.now(timezone.utc))
            accept = False
            def request(config, suffix, payload):
                requests.append((suffix, payload))
                if suffix == "/poll":
                    self.assertEqual(payload, {"capabilities": ["nodequality"]})
                    return {"status": "success", "job": {"id": JOB_ID, "direction": "nodequality",
                            "command": "ignored", "timeout": 1, "target": "ignored"}}
                if suffix == "/nodequality/report":
                    uploads.append(copy.deepcopy(payload))
                    return {"status": "success"} if accept else None
                self.assertEqual(payload["direction"], "nodequality")
                return {"status": "success"}
            def collect(output_dir, *, timeout, progress_callback):
                collection.append((output_dir, timeout))
                self.assertEqual(timeout, 7200)
                self.assertTrue(str(output_dir).endswith(JOB_ID))
                progress_callback("collecting", 35)
                return original
            def forbidden(*args, **kwargs):
                self.fail("A complete report must not execute or upload the route collector")
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state, requester=request,
                                             nodequality_collector=collect), "upload_pending")
            self.assertEqual(json.loads((state / "pending.json").read_text(encoding="utf8"))["report"], original)
            accept = True
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state, requester=request,
                                             nodequality_collector=forbidden), "completed")
            self.assertEqual(len(collection), 1)
            self.assertEqual(uploads[0], uploads[1])
            self.assertFalse((state / "pending.json").exists())
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state, requester=request,
                                             nodequality_collector=forbidden), "already_completed")

    def test_restart_marker_reports_interruption_without_repeating_official_script(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            worker.save_pending(state / "active.json", {"job": {"id": JOB_ID, "direction": "nodequality"}, "stage": "collecting"})
            calls = []
            def request(config, suffix, payload):
                calls.append((suffix, payload))
                return {"status": "success"}
            def forbidden(*args, **kwargs): self.fail("A restarted task cannot repeat the official detector")
            self.assertEqual(worker.run_once(state / "agent.json", "/nexttrace", state, requester=request,
                                             nodequality_collector=forbidden), "interrupted")
            self.assertEqual(calls[0][0], "/job-result")
            self.assertEqual(calls[0][1]["direction"], "nodequality")


if __name__ == "__main__": unittest.main()
