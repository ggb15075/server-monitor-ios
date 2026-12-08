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
SPEC = importlib.util.spec_from_file_location("route_hub", SCRIPTS / "route_hub.py")
hub_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(hub_module)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
TOKEN = "test-agent-token-secret"
NODE = "node-one"
OTHER = "node-other"


def report(evidence=None):
    return {"schema": 1, "checked_at": hub_module.iso_time(NOW),
            "direction": hub_module.RETURN_DIRECTION, "ip_version": "IPv4",
            "paths": [{"carrier": "电信", "target": "202.96.134.133",
                       "label": "untrusted CN2 GIA advertisement", "evidence": evidence or ["AS4809"],
                       "reached_target": True}]}


def forward_report():
    return {"schema": 1, "checked_at": hub_module.iso_time(NOW),
            "direction": hub_module.FORWARD_DIRECTION, "ip_version": "IPv4",
            "paths": [{"carrier": "国内测点", "source": "国内面板", "target": "8.8.8.8",
                       "label": "", "evidence": ["AS4134"], "reached_target": False}]}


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


class HubHTTPTests(unittest.TestCase):
    def setUp(self):
        self.rpc = FakeRPC()
        self.hub = hub_module.RouteHub(self.rpc, clock=lambda: NOW)
        self.server = hub_module.RouteHTTPServer(("127.0.0.1", 0), self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def post(self, body, path=hub_module.ROUTE_PATH):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        request = Request(self.origin + path, data=raw,
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except HTTPError as error:
            return error.code, json.loads(error.read())

    def test_agent_can_only_update_its_own_remark_and_label_is_derived(self):
        status, response = self.post({"token": TOKEN, "report": report()})
        self.assertEqual((status, response), (200, {"status": "success"}))
        self.assertEqual([item[0] for item in self.rpc.edits], [NODE])
        updated = self.rpc.value[NODE]
        self.assertEqual(updated["price"], 99)
        self.assertIn("用户备注，不要覆盖", updated["public_remark"])
        self.assertNotIn("advertisement", updated["public_remark"])
        self.assertIn("AS4809", updated["public_remark"])
        self.assertEqual(self.rpc.value[OTHER]["public_remark"], "另外的节点")
        self.assertNotIn(TOKEN, json.dumps(response))
        # Legacy fixed-IP reports have no target_ip metadata. Their advertised
        # reachability must still be replaced by the actual successful hops.
        for target in ("202.96.134.133", "219.141.140.10"):
            for advertised, responder, expected in ((False, target, True),
                                                      (True, "8.8.8.8", False)):
                with self.subTest(target=target, advertised=advertised):
                    legacy = report()
                    legacy["paths"][0].update(target=target, reached_target=advertised,
                        hops=[{"ttl": 1, "ip": responder, "asn": None, "success": True}])
                    self.assertNotIn("target_ip", legacy["paths"][0])
                    self.assertEqual(self.post({"token": TOKEN, "report": legacy})[0], 200)
                    stored = hub_module.routes.extract_measurement(self.rpc.value[NODE]["public_remark"])
                    self.assertIs(stored["paths"][0]["reached_target"], expected)

    def test_invalid_and_missing_tokens_never_write(self):
        for token in ["wrong", "", None, "x\r\nsecret"]:
            with self.subTest(token=token):
                status, response = self.post({"token": token, "report": report()})
                self.assertEqual(status, 401)
                self.assertNotIn("secret", json.dumps(response))
        self.assertEqual(self.rpc.edits, [])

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

    def test_invalid_direction_target_time_and_evidence_are_rejected(self):
        invalid = []
        item = report(); item["direction"] = hub_module.FORWARD_DIRECTION; invalid.append(item)
        item = report(); item["ip_version"] = "IPv6"; invalid.append(item)
        item = report(); item["schema"] = True; invalid.append(item)
        item = report(); item["checked_at"] = hub_module.iso_time(NOW - timedelta(hours=2)); invalid.append(item)
        item = report(); item["paths"][0]["target"] = "1.1.1.1"; invalid.append(item)
        item = report(); item["paths"][0]["evidence"] = ["CN2 GIA AS4809"]; invalid.append(item)
        item = report(); item["paths"][0]["evidence"] = ["AS4294967296"]; invalid.append(item)
        item = report(); item["paths"][0]["evidence"] = [f"AS{x}" for x in range(1, 92)]; invalid.append(item)
        item = report(); item["paths"][0]["reached_target"] = "true"; invalid.append(item)
        item = report(); item["paths"][0]["source"] = "<script>"; invalid.append(item)
        item = report(); item["paths"] *= 4; invalid.append(item)
        for item in invalid:
            with self.subTest(report=item):
                self.assertEqual(self.post({"token": TOKEN, "report": item})[0], 400)
        self.assertEqual(self.rpc.edits, [])

    def test_detailed_tcp_profile_derives_observed_and_address_inferred_cn2(self):
        detailed = {
            "schema": 1, "checked_at": hub_module.iso_time(NOW),
            "direction": hub_module.RETURN_DIRECTION, "ip_version": "IPv4",
            "probe_mode": "detailed", "protocol": "TCP", "queries": 8, "packet_size": 1400,
            "paths": [
                {"carrier": "电信", "target": "bj-ct-v4.ip.zstaticcdn.com",
                 "target_city": "北京", "target_hostname": "bj-ct-v4.ip.zstaticcdn.com",
                 "target_ip": "219.141.140.10", "label": "CN2 GIA", "evidence": [],
                 "reached_target": True, "hops": [
                     {"ttl": 5, "ip": "59.43.1.1", "asn": None, "success": True,
                      "organization": "CN2-BackBone", "location": "上海", "hostname": "", "rtt_ms": 120.0}
                 ]},
                {"carrier": "联通", "target": "bj-cu-v4.ip.zstaticcdn.com",
                 "target_city": "北京", "target_hostname": "bj-cu-v4.ip.zstaticcdn.com",
                 "target_ip": "202.106.195.68", "label": "", "evidence": [],
                 "reached_target": True, "hops": [
                     {"ttl": 6, "ip": "59.43.2.2", "asn": "AS4809", "success": True,
                      "organization": "China Telecom", "location": "上海", "hostname": "", "rtt_ms": 130.0}
                 ]}
            ]
        }
        detailed["collector"] = dict(hub_module.routes.DETAILED_COLLECTOR)
        normalized = hub_module.normalize_return_report(detailed, NOW)
        self.assertEqual(normalized["collector"], hub_module.routes.DETAILED_COLLECTOR)
        for field, wrong in (("upstream_commit", "0" * 40), ("vendor_sha256", "0" * 64),
                             ("protocol", "UDP"), ("port", 443), ("adapter_version", True),
                             ("target_timeout_seconds", 601), ("unreviewed_argument", "--unsafe")):
            changed = copy.deepcopy(detailed)
            changed["collector"][field] = wrong
            with self.subTest(collector_field=field), self.assertRaises(hub_module.InvalidReport):
                hub_module.normalize_return_report(changed, NOW)
        changed = copy.deepcopy(detailed)
        del changed["collector"]["function_sha256"]
        with self.assertRaises(hub_module.InvalidReport):
            hub_module.normalize_return_report(changed, NOW)
        legacy = report()
        legacy["collector"] = dict(hub_module.routes.DETAILED_COLLECTOR)
        with self.assertRaises(hub_module.InvalidReport):
            hub_module.normalize_return_report(legacy, NOW)
        del detailed["collector"]
        self.assertNotIn("collector", hub_module.normalize_return_report(detailed, NOW))
        self.assertEqual(normalized["probe_mode"], "detailed")
        self.assertEqual(normalized["paths"][0]["cn2_evidence"], "provider_annotation")
        self.assertEqual(normalized["paths"][0]["cn2_classification"], "annotated")
        self.assertIn("数据源标注", normalized["paths"][0]["label"])
        self.assertEqual(normalized["paths"][1]["cn2_evidence"], "observed_asn")
        self.assertEqual(normalized["paths"][1]["cn2_classification"], "observed")
        detailed["paths"][0]["hops"][0]["asn"] = "AS4134"
        normalized = hub_module.normalize_return_report(detailed, NOW)
        self.assertEqual(normalized["paths"][0]["cn2_evidence"], "none")
        self.assertEqual(normalized["paths"][0]["evidence"], ["AS4134"])
        sample = detailed["paths"][0]["hops"][0]
        detailed["paths"][0]["hops"] = [dict(sample, ttl=ttl) for ttl in range(1, 31) for _ in range(8)]
        normalized = hub_module.normalize_return_report(detailed, NOW)
        self.assertEqual(len(normalized["paths"][0]["hops"]), 240)
        detailed["paths"][0]["hops"].append(dict(sample, ttl=30))
        with self.assertRaises(hub_module.InvalidReport):
            hub_module.normalize_return_report(detailed, NOW)

    def test_hub_rederives_provider_evidence_and_preserves_observed_163(self):
        sample = report(["AS4809"])
        path = sample["paths"][0]
        path.update(cn2_evidence="observed_asn", cn2_classification="observed",
                    hops=[{"ttl": 1, "ip": "59.43.182.85", "asn": None, "success": True,
                           "organization": "中国电信/CN2"},
                          {"ttl": 2, "ip": "202.96.134.133", "asn": "AS4134", "success": True}])
        normalized = hub_module.normalize_return_report(sample, NOW)["paths"][0]
        self.assertEqual(normalized["cn2_evidence"], "provider_annotation")
        self.assertEqual(normalized["cn2_classification"], "annotated")
        self.assertEqual(normalized["evidence"], ["AS4134"])
        self.assertIn("CN2（数据源标注，ASN 未返回）", normalized["label"])
        self.assertIn("AS4134", normalized["label"])
        path["hops"][0]["organization"] = "CN20"
        normalized = hub_module.normalize_return_report(sample, NOW)["paths"][0]
        self.assertEqual(normalized["cn2_evidence"], "address_inferred")
        path["hops"][0].update(asn="AS4134", organization="CN2")
        normalized = hub_module.normalize_return_report(sample, NOW)["paths"][0]
        self.assertEqual(normalized["cn2_evidence"], "none")

    def test_update_merges_latest_remark_and_keeps_both_directions(self):
        current = hub_module.routes.replace_measurement("第一份用户备注", forward_report(), forward=True)
        self.rpc.value[NODE]["public_remark"] = current + "\n用户刚修改的新备注"
        self.assertEqual(self.post({"token": TOKEN, "report": report()})[0], 200)
        updated = self.rpc.value[NODE]["public_remark"]
        self.assertIn("用户刚修改的新备注", updated)
        self.assertIn("第一份用户备注", updated)
        self.assertEqual(updated.count("[yunshao-route-v1]"), 1)
        self.assertEqual(updated.count("[yunshao-forward-v1]"), 1)

    def test_cannot_read_current_remark_or_cannot_write_is_not_success(self):
        self.rpc.fail_nodes = True
        self.assertEqual(self.post({"token": TOKEN, "report": report()})[0], 502)
        self.rpc.fail_nodes = False
        self.rpc.value[NODE]["public_remark"] = None
        self.assertEqual(self.post({"token": TOKEN, "report": report()})[0], 502)
        self.assertEqual(self.rpc.edits, [])
        self.rpc.value[NODE]["public_remark"] = ""
        self.rpc.fail_edit = True
        self.assertEqual(self.post({"token": TOKEN, "report": report()})[0], 502)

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

    def test_legacy_upload_removes_stale_remark_and_preserves_other_rpc_fields(self):
        self.rpc.value[NODE]["public_remark"] = hub_module.routes.replace_measurement(
            "最新网页备注", forward_report(), forward=True)
        status, response = self.post(self.legacy(), hub_module.AGENT_PATH)
        self.assertEqual(status, 200)
        self.assertEqual(response["id"], "legacy-original-id")
        proxied = json.loads(self.rpc.relays[0])
        self.assertEqual(proxied["params"]["info"], {"os": "Linux"})
        self.assertEqual(proxied["token"], TOKEN)
        updated = self.rpc.value[NODE]["public_remark"]
        self.assertNotIn("过期的前缀", updated)
        self.assertIn("最新网页备注", updated)
        self.assertIn("[yunshao-forward-v1]", updated)
        self.assertIn("[yunshao-route-v1]", updated)

    def test_legacy_identity_and_upstream_failure_do_not_write(self):
        body = self.legacy(); body["token"] = "wrong"
        self.assertEqual(self.post(body, hub_module.AGENT_PATH)[0], 401)
        self.assertEqual(self.rpc.relays, [])
        self.rpc.fail_relay = True
        self.assertEqual(self.post(self.legacy(), hub_module.AGENT_PATH)[0], 502)
        self.assertEqual(self.rpc.edits, [])

    def test_legacy_write_failure_does_not_return_agent_success(self):
        self.rpc.fail_edit = True
        self.assertEqual(self.post(self.legacy(), hub_module.AGENT_PATH)[0], 502)

    def test_duplicate_json_keys_and_nan_are_rejected(self):
        for raw in [b'{"token":"wrong","token":"right"}', b'{"report":NaN}', b'{bad']:
            self.assertEqual(self.post(raw)[0], 400)


class DatabaseAndForwardTests(unittest.TestCase):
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

    def test_forward_measurement_is_real_independent_and_cache_survives_restart(self):
        rpc = FakeRPC()
        rpc.value[NODE]["public_remark"] = hub_module.routes.replace_measurement("用户备注", report())
        calls = []

        def collector(binary, carrier, target, timeout):
            calls.append((binary, carrier, target, timeout))
            # The panel's actual outward path differs from the VPS return path.
            raw = json.dumps({"Hops": [[{"Success": True, "Address": {"IP": "1.1.1.1"},
                                            "Geo": {"ip": "1.1.1.1", "asnumber": "4134"}}],
                                       [{"Success": True, "Address": {"IP": target},
                                         "Geo": {"ip": target, "asnumber": "15169"}}]]})
            return hub_module.routes.parse_trace(raw, carrier, target), raw, ""

        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "checked.json"
            cache = hub_module.CheckedCache(cache_path)
            hub = hub_module.RouteHub(rpc, nexttrace="/opt/nexttrace", cache=cache,
                                      source="国内面板 · 单测点", clock=lambda: NOW, collector=collector)
            self.assertEqual(hub.collect_forward(), 1)
            self.assertEqual(calls, [("/opt/nexttrace", "国内", "8.8.8.8", 150)])
            updated = rpc.value[NODE]["public_remark"]
            document = updated.split("[yunshao-forward-v1]", 1)[1].split("[/yunshao-forward-v1]", 1)[0]
            forward = json.loads(document)
            self.assertEqual(forward["direction"], hub_module.FORWARD_DIRECTION)
            self.assertEqual(forward["paths"][0]["evidence"], ["AS4134", "AS15169"])
            self.assertEqual(forward["paths"][0]["source"], "国内面板 · 单测点")
            self.assertTrue(forward["paths"][0]["reached_target"])
            self.assertIn("[yunshao-route-v1]", updated)
            restarted = hub_module.RouteHub(rpc, cache=hub_module.CheckedCache(cache_path),
                                            clock=lambda: NOW, collector=collector)
            self.assertEqual(restarted.collect_forward(), 0)
            self.assertEqual(len(calls), 1)
            restarted.clock = lambda: NOW + timedelta(hours=24)
            self.assertEqual(restarted.collect_forward(), 1)
            self.assertEqual(len(calls), 2)

    def test_measurement_does_not_hold_writer_lock_and_keeps_concurrent_return(self):
        rpc = FakeRPC()
        entered = threading.Event()
        release = threading.Event()

        def collector(binary, carrier, target, timeout):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Return writer was blocked by NextTrace")
            return {"carrier": carrier, "target": target, "label": "", "evidence": ["AS4134"],
                    "reached_target": False}, "", ""

        hub = hub_module.RouteHub(rpc, clock=lambda: NOW, collector=collector)
        worker = threading.Thread(target=hub.collect_forward)
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            hub.receive({"token": TOKEN, "report": report()})
        finally:
            release.set()
            worker.join(4)
        self.assertFalse(worker.is_alive())
        current = rpc.value[NODE]["public_remark"]
        self.assertIn("[yunshao-route-v1]", current)
        self.assertIn("[yunshao-forward-v1]", current)
        self.assertEqual(len(rpc.edits), 2)

    def test_changed_target_during_measurement_is_not_saved(self):
        rpc = FakeRPC()

        def collector(binary, carrier, target, timeout):
            rpc.value[NODE]["ipv4"] = "1.1.1.1"
            return {"carrier": carrier, "target": target, "label": "", "evidence": [],
                    "reached_target": False}, "", ""

        hub = hub_module.RouteHub(rpc, clock=lambda: NOW, collector=collector)
        self.assertEqual(hub.collect_forward(), 0)
        self.assertEqual(rpc.edits, [])

    def test_bad_node_remark_does_not_stop_other_forward_measurements(self):
        rpc = FakeRPC()
        rpc.value[NODE]["public_remark"] = "malformed managed markers"
        rpc.value[OTHER]["ipv4"] = "1.1.1.1"
        original = hub_module.routes.replace_measurement

        def merge(remark, report, forward=False):
            if remark == "malformed managed markers":
                raise ValueError("Invalid managed route marker")
            return original(remark, report, forward=forward)

        def collector(binary, carrier, target, timeout):
            return {"carrier": carrier, "target": target, "label": "", "evidence": [],
                    "reached_target": False}, "", ""

        hub = hub_module.RouteHub(rpc, clock=lambda: NOW, collector=collector)
        with patch.object(hub_module.routes, "replace_measurement", side_effect=merge):
            self.assertEqual(hub.collect_forward(), 1)
        self.assertEqual(hub.forward_failures, 1)
        self.assertEqual([identifier for identifier, _ in rpc.edits], [OTHER])
        self.assertEqual(rpc.value[NODE]["public_remark"], "malformed managed markers")

    def test_only_real_public_ipv4_addresses_are_targets(self):
        for value in ["192.168.1.1", "127.0.0.1", "169.254.1.1", "100.64.0.1", "0.0.0.0",
                      "224.0.0.1", "255.255.255.255",
                      "2001:4860:4860::8888", "1.2.*.*", "8.8.8.8/masked", "8.8.8.8/99", None]:
            self.assertIsNone(hub_module.public_ipv4(value), value)
        self.assertEqual(hub_module.public_ipv4("8.8.8.8/24"), "8.8.8.8")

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
