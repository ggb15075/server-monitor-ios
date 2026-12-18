import copy
from contextlib import closing
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from traffic_ledger import TrafficLedger

SPEC = importlib.util.spec_from_file_location("route_hub", SCRIPTS / "route_hub.py")
hub_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hub_module)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
TOKEN = "test-agent-token-secret"
NODE = "node-one"
OTHER = "node-other"


def report():
    return {"schema": 1, "checked_at": hub_module.iso_time(NOW),
            "direction": "VPS → 中国大陆（回程）", "paths": []}


class FakeRPC:
    def __init__(self):
        self.value = {NODE: {"uuid": NODE, "token": TOKEN, "ipv4": "8.8.8.8",
                             "public_remark": "用户备注，不要覆盖", "price": 99},
                      OTHER: {"uuid": OTHER, "token": "other-secret", "ipv4": "192.168.1.2",
                              "public_remark": "另外的节点"}}
        self.edits = []
        self.relays = []
        self.fail_nodes = False
        self.fail_edit = False
        self.fail_relay = False

    def nodes(self):
        if self.fail_nodes:
            raise hub_module.HubError("Unavailable")
        return copy.deepcopy(self.value)

    def edit_remark(self, identifier, remark):
        if self.fail_edit:
            raise hub_module.HubError("Unavailable")
        self.edits.append((identifier, remark))
        self.value[identifier]["public_remark"] = remark

    def relay(self, raw):
        self.relays.append(raw)
        body = json.loads(raw)
        if self.fail_relay:
            return 200, json.dumps({"jsonrpc": "2.0", "id": body.get("id"),
                                    "error": {"code": -1}}).encode()
        return 200, json.dumps({"jsonrpc": "2.0", "id": body.get("id"),
                                "result": {"status": "success"}}).encode()

    def caller(self, method, headers):
        authorization = headers.get("Authorization", "")
        if method == "common:getNodes" and authorization in {"Bearer viewer", "Bearer admin"}:
            return self.nodes()
        if method == "admin:listClients" and authorization == "Bearer admin":
            return []
        raise hub_module.Unauthorized("denied")


class HubHTTPTests(unittest.TestCase):
    def setUp(self):
        self.rpc = FakeRPC()
        self.traffic = TrafficLedger(":memory:")
        self.hub = hub_module.RouteHub(self.rpc, clock=lambda: NOW, traffic=self.traffic)
        self.server = hub_module.RouteHTTPServer(("127.0.0.1", 0), self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.traffic.close()

    def post(self, body, path=hub_module.ROUTE_PATH):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        request = Request(self.origin + path, data=raw,
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_retired_upload_cannot_write_even_with_a_valid_identity(self):
        original = self.rpc.nodes()
        for token in (TOKEN, "bad", None):
            for extra in ({}, {"job_id": "old-job"}):
                code, response = self.post({"token": token, "report": report(), **extra})
                self.assertEqual(code, 400)
                self.assertNotIn(TOKEN, json.dumps(response))
        self.assertEqual(self.rpc.edits, [])
        self.assertEqual(self.rpc.nodes(), original)

    def test_large_request_is_rejected_before_panel_access(self):
        self.rpc.fail_nodes = True
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest("POST", hub_module.ROUTE_PATH)
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", str(hub_module.MAX_REPORT_BODY + 1))
            connection.endheaders()
            # The advertised size alone must trigger rejection, before the
            # server reads any body or attempts to call the panel.
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            response.read()
        finally:
            connection.close()
        self.assertEqual(self.rpc.edits, [])

    def test_traffic_status_is_admin_only_and_uses_node_token_identity(self):
        sample = {"token": TOKEN, "interface": "ens3", "rx_bytes": 123,
                  "tx_bytes": 456, "measured_at": int(NOW.timestamp())}
        self.assertEqual(self.post(sample, hub_module.ROUTE_PATH + "/traffic/report"),
                         (200, {"status": "success"}))
        def get_status(role):
            request = Request(self.origin + hub_module.ROUTE_PATH + "/status",
                              headers={"Authorization": "Bearer " + role}, method="GET")
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        _, viewer = get_status("viewer")
        _, admin = get_status("admin")
        self.assertNotIn("traffic_reports", viewer)
        self.assertEqual(admin["traffic_reports"][NODE]["source"], "vnstat")
        self.assertNotIn(TOKEN, json.dumps(admin))
        self.assertNotIn("interface", json.dumps(admin))

    def test_native_traffic_calibration_requires_admin_bearer(self):
        now = int(NOW.timestamp())
        self.hub.traffic_record({"token": TOKEN, "interface": "ens3", "rx_bytes": 1,
                                 "tx_bytes": 2, "measured_at": now})
        plan = {"uuid": NODE, "used_bytes": 10, "limit_bytes": 100, "direction": "sum",
                "next_reset": now + 3600, "unit_base": 1000, "monthly": False, "timezone": "UTC"}

        def request_for(role):
            return Request(self.origin + hub_module.ROUTE_PATH + "/traffic/calibrate",
                           data=json.dumps(plan).encode(), method="POST",
                           headers={"Content-Type": "application/json", "Authorization": "Bearer " + role})

        with self.assertRaises(HTTPError) as raised:
            urlopen(request_for("viewer"), timeout=5)
        self.assertEqual(raised.exception.code, 401)
        self.assertEqual(self.traffic.reports({NODE}, now)[NODE]["state"], "uncalibrated")
        with urlopen(request_for("admin"), timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"status": "success"})
        report = self.traffic.reports({NODE}, now)[NODE]
        self.assertEqual((report["state"], report["used_bytes"]), ("estimated", 10))

    def test_status_response_body_has_a_fixed_size_limit(self):
        large = {"jobs": "x" * (hub_module.MAX_STATUS_RESPONSE_BYTES + 1)}
        with patch.object(self.hub, "status", return_value=large):
            request = Request(self.origin + hub_module.ROUTE_PATH + "/status",
                              headers={"Authorization": "Bearer admin"}, method="GET")
            with self.assertRaises(HTTPError) as raised:
                urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 502)
        body = raised.exception.read()
        self.assertLess(len(body), 512)
        self.assertNotIn(b"x" * 64, body)

    def test_cross_origin_traffic_calibration_is_rejected_without_writing(self):
        self.hub.traffic_record({"token": TOKEN, "interface": "ens3", "rx_bytes": 1,
                                 "tx_bytes": 2, "measured_at": int(NOW.timestamp())})
        plan = {"uuid": NODE, "used_bytes": 10, "limit_bytes": 100, "direction": "sum",
                "next_reset": int(NOW.timestamp()) + 3600, "unit_base": 1000,
                "monthly": False, "timezone": "UTC"}
        raw = json.dumps(plan).encode()
        request = Request(self.origin + hub_module.ROUTE_PATH + "/traffic/calibrate", data=raw,
                          headers={"Content-Type": "application/json", "Origin": "https://attacker.invalid",
                                   "Authorization": "Bearer admin"},
                          method="POST")
        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=5)
        self.assertEqual(raised.exception.code, 403)
        self.assertEqual(self.traffic.reports({NODE}, int(NOW.timestamp()))[NODE]["state"], "uncalibrated")

    def test_oversized_traffic_report_is_rejected_before_panel_access(self):
        self.rpc.fail_nodes = True
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.putrequest("POST", hub_module.ROUTE_PATH + "/traffic/report")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Content-Length", "8193")
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            response.read()
        finally:
            connection.close()

    def test_normal_agent_metrics_are_relayed_byte_for_byte(self):
        raw = b'{ "jsonrpc": "2.0", "id": 42, "token": "other-secret", "method": "agent.report", "params": { "cpu": 2.5 } }'
        status, response = self.post(raw, hub_module.AGENT_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(response["id"], 42)
        self.assertEqual(self.rpc.relays, [raw])
        self.assertEqual(self.rpc.edits, [])

    def legacy(self):
        return {"jsonrpc": "2.0", "id": "legacy-original-id", "token": TOKEN,
                "method": "agent.basicInfo", "params": {"info": {
                    "os": "Linux", "public_remark": "过期的前缀\n[yunshao-route-v1]\n"
                    + json.dumps(report()) + "\n[/yunshao-route-v1]"}}}

    def test_legacy_upload_strips_stale_notes_without_touching_metrics(self):
        original = self.rpc.nodes()
        for marker in ("[yunshao-route-v1]", "[yunshao-forward-v1]"):
            request = self.legacy()
            request["params"]["info"]["public_remark"] = "stale " + marker + " old data"
            status, response = self.post(request, hub_module.AGENT_PATH)
            self.assertEqual((status, response["id"]), (200, request["id"]))
            del request["params"]["info"]["public_remark"]
            self.assertEqual(json.loads(self.rpc.relays[-1]), request)
        self.assertEqual(self.rpc.nodes(), original)
        self.assertEqual(self.rpc.edits, [])

    def test_ordinary_remark_is_relayed_byte_for_byte(self):
        request = self.legacy()
        request["params"]["info"]["public_remark"] = "备注"
        raw = json.dumps(request).encode()
        self.assertEqual(self.post(raw, hub_module.AGENT_PATH)[0], 200)
        self.assertEqual(self.rpc.relays, [raw])

    def test_legacy_relay_does_not_turn_upstream_rejection_into_success(self):
        self.rpc.fail_relay = True
        code, response = self.post(self.legacy(), hub_module.AGENT_PATH)
        self.assertEqual(code, 200)
        self.assertIn("error", response)
        self.assertEqual(self.rpc.edits, [])

    def test_duplicate_json_keys_and_nan_are_rejected(self):
        for raw in [b'{"token":"wrong","token":"right"}', b'{"report":NaN}', b'{bad']:
            self.assertEqual(self.post(raw, hub_module.AGENT_PATH)[0], 400)


class DatabaseAndSchedulerTests(unittest.TestCase):
    def test_database_is_read_only_and_uses_current_node_token(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "komari.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE clients(uuid TEXT, token TEXT, price REAL)")
                db.execute("INSERT INTO clients VALUES (?, ?, ?)", (NODE, TOKEN, 12.5))
                db.commit()
            verifier = hub_module.TokenDatabase(path)
            self.assertEqual(verifier.authenticate(TOKEN), NODE)
            with self.assertRaises(hub_module.Unauthorized):
                verifier.authenticate("invalid")
            with closing(sqlite3.connect(path)) as db:
                db.execute("UPDATE clients SET token = 'new-token'")
                db.commit()
            with self.assertRaises(hub_module.Unauthorized):
                verifier.authenticate(TOKEN)
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT price FROM clients").fetchone()[0], 12.5)

    def test_database_rejects_unknown_schema_and_does_not_create_missing_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.db"
            with self.assertRaises(hub_module.HubError):
                hub_module.TokenDatabase(path).authenticate(TOKEN)
            self.assertFalse(path.exists())
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE unrelated(uuid TEXT, token TEXT)")
                db.commit()
            with self.assertRaises(hub_module.HubError):
                hub_module.TokenDatabase(path).authenticate(TOKEN)

    def test_scheduler_dispatches_both_due_slots_without_scanning_nodes(self):
        rpc = FakeRPC()
        service = hub_module.RouteHub(rpc, clock=lambda: NOW.replace(hour=1))
        self.addCleanup(service.jobs.close)
        self.assertIsNone(service.poll({"token": TOKEN, "capabilities": ["nodequality", "tcpquality"]})["job"])
        with patch.object(service.stop, "wait", side_effect=lambda _: service.stop.set()):
            service.scheduler_loop()
        scheduled = service.jobs.db.execute("SELECT direction, trigger FROM route_jobs ORDER BY rowid").fetchall()
        self.assertEqual([tuple(row) for row in scheduled], [("nodequality", "automatic"), ("tcpquality", "automatic")])
        self.assertEqual(rpc.edits, [])
        self.assertFalse(hasattr(service, "process_forward_job"))
        self.assertFalse(hasattr(service, "collect_forward"))

    def test_binding_to_external_interface_is_rejected(self):
        with self.assertRaises(hub_module.HubError):
            hub_module.RouteHTTPServer(("0.0.0.0", 0), hub_module.RouteHub(FakeRPC()))


class LocalRPCTransportTests(unittest.TestCase):
    def test_admin_partial_edit_and_transparent_agent_http_error(self):
        requests = []

        class PanelHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                requests.append((self.path, self.headers.get("Authorization"), body, raw))
                if self.path == hub_module.AGENT_PATH:
                    code, payload = 401, b'{"status":"error","message":"agent rejected"}'
                else:
                    result = ({NODE: {"token": TOKEN, "public_remark": ""}}
                              if body["method"] == "common:getNodes" else None)
                    code, payload = 200, json.dumps({"jsonrpc": "2.0", "id": body["id"],
                                                     "result": result}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), PanelHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                credentials = Path(directory) / "credentials.json"
                credentials.write_text(json.dumps({"apiKey": "admin-local-test-key"}), encoding="utf-8")
                credentials.chmod(0o600)
                rpc = hub_module.KomariRPC("http://127.0.0.1:" + str(server.server_port), credentials)
                self.assertEqual(rpc.nodes()[NODE]["token"], TOKEN)
                rpc.edit_remark(NODE, "fresh public remark")
                raw = b'{"jsonrpc":"2.0","id":99,"token":"rejected","method":"agent.report"}'
                code, payload = rpc.relay(raw)
                self.assertEqual(code, 401)
                self.assertEqual(payload, b'{"status":"error","message":"agent rejected"}')
                self.assertEqual(requests[0][1], "Bearer admin-local-test-key")
                self.assertEqual(requests[1][2]["params"], {"uuid": NODE, "public_remark": "fresh public remark"})
                self.assertIsNone(requests[2][1])
                self.assertEqual(requests[2][3], raw)
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)

    def test_administrator_endpoint_cannot_send_key_off_loopback(self):
        for endpoint in ["https://monitor.example.test", "http://8.8.8.8", "http://user:pass@127.0.0.1",
                         "http://127.0.0.1/path", "http://127.0.0.1?secret=value"]:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(hub_module.HubError):
                    hub_module.KomariRPC(endpoint, Path("unused.json"))

    def test_omitted_nil_result_is_accepted_only_for_successful_known_void_edits(self):
        class PanelHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                response = {"jsonrpc": "2.0", "id": body["id"]}
                params = body.get("params", {})
                response_case = params.get("response_case")
                if params.get("public_remark") == "reject" or response_case == "error":
                    response["error"] = {"code": -1, "message": "rejected"}
                elif response_case == "wrong_id":
                    response["id"] = "not-the-request-id"
                elif response_case == "wrong_version":
                    response["jsonrpc"] = "1.0"
                payload = json.dumps(response).encode()
                self.send_response(503 if response_case == "http_error" else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), PanelHandler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                credentials = Path(directory) / "credentials.json"
                credentials.write_text(json.dumps({"apiKey": "admin-local-test-key"}), encoding="utf-8")
                credentials.chmod(0o600)
                rpc = hub_module.KomariRPC("http://127.0.0.1:" + str(server.server_port), credentials)
                self.assertIsNone(rpc.edit_remark(NODE, "accepted"))
                self.assertIsNone(rpc.call("admin:editSettings", {"custom_body": "accepted"}))
                with self.assertRaises(hub_module.HubError):
                    rpc.nodes()
                with self.assertRaises(hub_module.HubError):
                    rpc.edit_remark(NODE, "reject")
                for method in ("admin:listClients", "admin:unknownEdit"):
                    with self.subTest(method=method):
                        with self.assertRaises(hub_module.HubError):
                            rpc.call(method)
                for method in ("admin:editClient", "admin:editSettings"):
                    for response_case in ("error", "wrong_id", "wrong_version", "http_error"):
                        with self.subTest(method=method, response_case=response_case):
                            with self.assertRaises(hub_module.HubError):
                                rpc.call(method, {"response_case": response_case})
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
