"""HTTP integration of authenticated node IPPure reports and panel permissions."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ip_quality
import route_hub


NOW = datetime(2026, 12, 7, 15, 10, tzinfo=timezone.utc)
TOKEN = "native-node-one-secret"
OTHER_TOKEN = "native-node-two-secret"
ADMIN = "Bearer native-panel-admin-secret"
KEY = "native-test-provider-secret"


class Providers:
    """No HTTP transport: these small fixtures exercise the actual store."""
    def geo(self, ip): return {"country": "Test country"}
    def network(self, ip): return {"asns": ["AS15169"]}
    def risk(self, ip, key): return {"score": 0, "proxy": False, "vpn": False}


class RPC:
    def __init__(self):
        self.value = {
            "node-one": {"uuid": "node-one", "token": TOKEN, "ipv4": "8.8.8.8",
                         "ipv6": "2001:4860:4860::8888", "public_remark": "keep first remark"},
            "node-two": {"uuid": "node-two", "token": OTHER_TOKEN, "ipv4": "1.1.1.1",
                         "public_remark": "keep second remark"}}
        self.masked = False
        self.edits = []

    def nodes(self):
        return copy.deepcopy(self.value)

    def caller(self, method, headers):
        if headers.get("Authorization") == ADMIN:
            return list(self.nodes().values()) if method == "admin:listClients" else self.nodes()
        if method == "admin:listClients":
            raise route_hub.Unauthorized("Denied")
        if headers.get("Cookie") == "session=native-viewer":
            if self.masked:
                return {"node-one": {"ipv4": "8.8.*.*", "ipv6": "2001:****"}}
            return {"node-one": self.nodes()["node-one"]}
        raise route_hub.Unauthorized("Denied")

    def edit_remark(self, identifier, remark):
        self.edits.append((identifier, remark))
        self.value[identifier]["public_remark"] = remark


class NativeHubHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.config = ip_quality.QualityConfig(self.root / "config.json")
        self.config.update({"proxycheck_api_key": KEY})
        self.store = ip_quality.IPQuality(self.root / "quality.db", self.config, providers=Providers())
        self.rpc = RPC()
        self.store.schedule(self.rpc.nodes(), NOW)
        while self.store.process_one(self.rpc.nodes, lambda: NOW):
            pass
        self.hub = route_hub.RouteHub(self.rpc, quality=self.store, clock=lambda: NOW)
        self.server = route_hub.RouteHTTPServer(("127.0.0.1", 0), self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.hub.jobs.close()
        self.temporary.cleanup()

    def request(self, path, body=None, headers=None):
        request = Request(self.origin + path, data=None if body is None else json.dumps(body).encode(),
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

    def quality(self, suffix, body=None, headers=None):
        return self.request(route_hub.ROUTE_PATH + "/ip-quality" + suffix, body, headers)

    def poll(self, token=TOKEN):
        code, result = self.quality("/poll", {"token": token})
        self.assertEqual(code, 200)
        return result["job"]

    def report(self, identifier="node-one"):
        return {"schema": 1, "checked_at": ip_quality.iso(NOW), "addresses": [
            {"version": 4 if ":" not in ip else 6, "status": "ok",
             "data": {"ip": ip, "score": 0, "residential": ":" not in ip, "broadcast": False}}
            for ip in ip_quality.public_addresses(self.rpc.value[identifier])]}

    def upload(self, job, report=None, token=TOKEN, headers=None):
        return self.quality("/report", {"token": token, "job_id": job["id"],
                                      "report": self.report() if report is None else report}, headers)

    def assert_no_secrets(self, result):
        serialized = json.dumps(result)
        for secret in (TOKEN, OTHER_TOKEN, ADMIN, KEY):
            self.assertNotIn(secret, serialized)

    def test_valid_agent_token_roundtrip_persists_real_store_without_panel_cookie(self):
        job = self.poll()
        self.assertEqual(set(job), {"id", "versions"})
        self.assertEqual(job["versions"], [4, 6])
        self.assert_no_secrets(job)
        self.assertEqual(self.upload(job), (200, {"status": "success"}))
        self.assertEqual(self.upload(job), (200, {"status": "success"}))
        self.assertIsNone(self.poll())
        code, result = self.quality("", headers={"Authorization": ADMIN})
        self.assertEqual(code, 200)
        addresses = result["nodes"]["node-one"]["addresses"]
        self.assertEqual([item["sources"]["native"]["status"] for item in addresses], ["ok", "ok"])
        self.assertIs(addresses[0]["sources"]["native"]["data"]["residential"], True)
        self.assertIs(addresses[1]["sources"]["native"]["data"]["residential"], False)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_results WHERE uuid='node-one'").fetchone()[0], 2)
        self.assert_no_secrets(result)
        self.assertEqual(self.rpc.edits, [])

    def test_bad_or_revoked_token_is_unauthorized_for_poll_and_report(self):
        job = self.poll()
        for bad in ("wrong-secret", "", None, 123, "bad\r\nsecret"):
            with self.subTest(token=bad):
                code, result = self.quality("/poll", {"token": bad})
                self.assertEqual(code, 401)
                self.assert_no_secrets(result)
                code, result = self.upload(job, token=bad)
                self.assertEqual(code, 401)
                self.assert_no_secrets(result)
        self.rpc.value["node-one"]["token"] = "rotated-agent-secret"
        self.assertEqual(self.upload(job)[0], 401)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_results").fetchone()[0], 0)

    def test_extra_identity_scope_or_url_fields_are_rejected(self):
        job = self.poll()
        for extra in ({"uuid": "node-two"}, {"node": "node-two"}, {"all": True}, {"url": "https://attacker.example"}):
            with self.subTest(extra=extra):
                self.assertEqual(self.quality("/poll", {"token": TOKEN, **extra})[0], 400)
                body = {"token": TOKEN, "job_id": job["id"], "report": self.report(), **extra}
                self.assertEqual(self.quality("/report", body)[0], 400)
        self.assertEqual(self.quality("/poll", {})[0], 400)
        self.assertEqual(self.quality("/report", {"token": TOKEN})[0], 400)

    def test_other_node_cannot_submit_a_claimed_job_even_with_own_valid_report(self):
        first = self.poll()
        second = self.poll(OTHER_TOKEN)
        code, result = self.upload(first, self.report("node-two"), OTHER_TOKEN)
        self.assertEqual(code, 409)
        self.assert_no_secrets(result)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_results").fetchone()[0], 0)
        self.assertEqual(self.upload(second, self.report("node-two"), OTHER_TOKEN)[0], 200)
        self.assertEqual(self.upload(first)[0], 200)

    def test_panel_permissions_and_node_permissions_cannot_substitute_for_each_other(self):
        job = self.poll()
        admin = {"Authorization": ADMIN, "Origin": self.origin}
        self.assertEqual(self.quality("/poll", {"token": "wrong-secret"}, admin)[0], 401)
        self.assertEqual(self.upload(job, token="wrong-secret", headers=admin)[0], 401)
        viewer = {"Cookie": "session=native-viewer", "Origin": self.origin}
        self.assertEqual(self.quality("/poll", {}, viewer)[0], 400)
        for headers in (viewer, {"Origin": self.origin, "Authorization": "Bearer " + TOKEN}, {"Origin": self.origin}):
            self.assertEqual(self.quality("/run", {"all": True}, headers)[0], 401)
            self.assertEqual(self.quality("/config", {"clear": True}, headers)[0], 401)
        self.assertEqual(self.config.key, KEY)

    def test_invalid_report_fields_return_400_without_saving_or_reflecting_secrets(self):
        job = self.poll()
        reports = []
        value = self.report(); value["addresses"][0]["data"]["residential"] = TOKEN; reports.append(value)
        value = self.report(); value["addresses"][1]["data"]["score"] = True; reports.append(value)
        value = self.report(); value["checked_at"] = "2026-12-07T15:10:00"; reports.append(value)
        value = self.report(); value["addresses"].pop(); reports.append(value)
        value = self.report(); value["error"] = KEY; reports.append(value)
        for value in reports:
            with self.subTest(report=value):
                code, result = self.upload(job, value)
                self.assertEqual(code, 400)
                self.assert_no_secrets(result)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_results").fetchone()[0], 0)
        self.assertEqual(self.upload(job)[0], 200)

    def test_registered_ip_change_invalidates_inflight_job_against_current_rpc_state(self):
        job = self.poll()
        old_report = self.report()
        self.rpc.value["node-one"]["ipv4"] = "9.9.9.9"
        code, result = self.upload(job, old_report)
        self.assertEqual(code, 409)
        self.assert_no_secrets(result)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM native_results").fetchone()[0], 0)

    def test_native_fields_follow_existing_masked_viewer_permissions(self):
        self.assertEqual(self.upload(self.poll())[0], 200)
        self.rpc.masked = True
        code, result = self.quality("", headers={"Cookie": "session=native-viewer"})
        self.assertEqual(code, 200)
        self.assertEqual(set(result["nodes"]), {"node-one"})
        self.assertEqual(result["nodes"]["node-one"]["addresses"], [])
        self.assertNotIn("8.8.8.8", json.dumps(result))
        self.assertNotIn("2001:4860:4860::8888", json.dumps(result))
        self.assert_no_secrets(result)

    def test_quality_tasks_survive_legacy_polls_and_run_independently_of_native_jobs(self):
        path = route_hub.ROUTE_PATH + "/poll"
        old_poll = {"token": TOKEN}
        poll = dict(old_poll, capabilities=["nodequality", "tcpquality"])
        for body in (old_poll, poll):
            code, result = self.request(path, body)
            self.assertEqual(code, 200)
            self.assertEqual(result, {"status": "success", "job": None})
        jobs = self.hub.jobs.enqueue({"node-one": self.rpc.value["node-one"]}, poll["capabilities"], NOW)
        self.assertEqual([job["direction"] for job in jobs], poll["capabilities"])
        self.assertIsNone(self.request(path, old_poll)[1]["job"])
        full = self.request(path, poll)[1]["job"]
        self.assertEqual(full, {"id": jobs[0]["id"], "direction": "nodequality"})
        native = self.poll()
        self.assertNotEqual(native["id"], full["id"])
        self.assertEqual(self.upload(native)[0], 200)
        self.assertEqual(self.request(path, poll)[1]["job"], full)
        self.hub.jobs.finish(full["id"], "node-one", full["direction"], NOW, error="interrupted")
        self.assertEqual(self.request(path, poll)[1]["job"], {"id": jobs[1]["id"], "direction": "tcpquality"})
        self.assertEqual(self.rpc.edits, [])


if __name__ == "__main__":
    unittest.main()
