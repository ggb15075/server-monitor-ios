import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ip_quality as quality
import route_hub as hub

NOW = datetime(2026, 12, 7, 9, 32, 45, tzinfo=timezone.utc)
IP4 = "8.8.8.8"
IP6 = "2001:4860:4860::8888"
KEY = "secret-test-key-123"


class TestProviders:
    def __init__(self):
        self.calls = []
        self.fail = set()
        self.score = 42
        self.on_geo = None

    def result(self, source, ip):
        self.calls.append((source, ip))
        if source in self.fail:
            raise RuntimeError("https://provider.invalid/?key=" + KEY)
        return {"geo": {"country": "美国", "country_code": "US", "region": "加州", "city": "测试城市",
                        "asn": "AS15169", "isp": "Google", "organization": "Google LLC"},
                "network": {"prefix": "8.8.8.0/24" if ip == IP4 else "2001:4860::/32", "asns": ["AS15169"]},
                "risk": {"score": self.score, "proxy": False, "vpn": False, "hosting": True,
                         "type": "Hosting", "provider": "Google"}}[source]

    def geo(self, ip):
        if self.on_geo:
            self.on_geo()
        return self.result("geo", ip)

    def network(self, ip):
        return self.result("network", ip)

    def risk(self, ip, key):
        assert key == KEY or key == "replacement-key"
        return self.result("risk", ip)


class ParsingTests(unittest.TestCase):
    def test_only_current_public_ipv4_and_ipv6_are_used(self):
        self.assertEqual(quality.public_addresses({"ipv4": "8.8.8.8/24", "ipv6": IP6}), [IP4, IP6])
        for ip in ["192.168.1.1", "127.0.0.1", "100.64.0.1", "224.0.0.1", "8.8.*.*", "", None]:
            self.assertEqual(quality.public_addresses({"ipv4": ip}), [])
        for ip in ["::1", "fe80::1", "fc00::1", "2001:db8::1", "::ffff:8.8.8.8"]:
            self.assertEqual(quality.public_addresses({"ipv6": ip}), [])

    def test_geo_matches_equivalent_ipv6_and_normalizes_metadata(self):
        provider = quality.Providers(lambda _: {"success": True, "ip": "2001:4860:4860:0:0:0:0:8888",
            "country": " 美国\n", "country_code": "US", "connection": {"asn": 15169, "org": "Google"}})
        result = provider.geo(IP6)
        self.assertEqual(result["asn"], "AS15169")
        self.assertEqual(result["country"], "美国")
        self.assertIsNone(result["isp"])
        provider.fetch = lambda _: {"success": True, "ip": "1.1.1.1", "connection": {}}
        with self.assertRaises(quality.QualityError):
            provider.geo(IP4)

    def test_network_requires_prefix_containing_the_actual_ip(self):
        provider = quality.Providers(lambda _: {"status": "ok", "data": {"prefix": "8.8.8.0/24", "asns": [15169, "AS15169", -1, "bad"]}})
        self.assertEqual(provider.network(IP4), {"prefix": "8.8.8.0/24", "asns": ["AS15169"]})
        provider.fetch = lambda _: {"status": "ok", "data": {"prefix": "1.1.1.0/24", "asns": [13335]}}
        with self.assertRaises(quality.QualityError):
            provider.network(IP4)

    def test_risk_missing_invalid_or_denied_results_never_become_zero(self):
        base = {"status": "ok", IP4: {"risk": 0, "proxy": "no", "vpn": "no", "type": "Hosting"}}
        urls = []
        provider = quality.Providers(lambda url: urls.append(url) or copy.deepcopy(base))
        result = provider.risk(IP4, KEY)
        self.assertEqual(result["score"], 0)
        self.assertIs(result["hosting"], True)
        self.assertEqual(parse_qs(urlsplit(urls[0]).query)["vpn"], ["3"])
        for score in [None, "0", -1, 101, True, float("nan")]:
            value = copy.deepcopy(base)
            value[IP4]["risk"] = score
            provider.fetch = lambda _, value=value: value
            with self.subTest(score=score), self.assertRaises(quality.QualityError):
                provider.risk(IP4, KEY)
        for value in [{"status": "denied", "message": KEY}, {"status": "warning", IP4: base[IP4]},
                      {"status": "ok", IP4: {"risk": 1, "proxy": "no"}}]:
            provider.fetch = lambda _, value=value: value
            with self.assertRaises(quality.QualityError):
                provider.risk(IP4, KEY)

    def test_network_transport_bounds_response_and_hides_key_in_errors(self):
        provider = quality.Providers()
        error = HTTPError("https://proxycheck.io/?key=" + KEY, 429, KEY, {}, io.BytesIO(KEY.encode()))
        with patch.object(provider.opener, "open", side_effect=error):
            with self.assertRaises(quality.QualityError) as result:
                provider._fetch("https://proxycheck.io/v2/8.8.8.8?key=" + KEY)
        self.assertNotIn(KEY, str(result.exception))
        self.assertTrue(error.fp.closed)
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def read(self, bound):
                self.bound = bound
                return b"x" * bound
        response = Response()
        with patch.object(provider.opener, "open", return_value=response):
            with self.assertRaises(quality.QualityError):
                provider._fetch("https://ipwho.is/8.8.8.8")
        self.assertEqual(response.bound, quality.MAX_BODY + 1)
        for url in ["http://ipwho.is/8.8.8.8", "https://attacker.example/8.8.8.8"]:
            with self.assertRaises(quality.QualityError):
                provider._fetch(url)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.config = quality.QualityConfig(self.root / "config.json")
        self.providers = TestProviders()
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.nodes = {"node-one": {"ipv4": IP4, "ipv6": IP6}, "private": {"ipv4": "192.168.1.1"}}

    def tearDown(self):
        self.temporary.cleanup()

    def run_one(self, now=NOW):
        return self.store.process_one(lambda: copy.deepcopy(self.nodes), lambda: now)

    def node(self, now=NOW):
        return self.store.status(set(self.nodes), now)["nodes"]["node-one"]

    def test_key_save_blank_retain_clear_and_no_key_in_public_configuration(self):
        self.assertTrue(self.config.update({"proxycheck_api_key": KEY}))
        self.assertFalse(self.config.update({"proxycheck_api_key": ""}))
        self.assertEqual(quality.QualityConfig(self.config.path).key, KEY)
        self.assertEqual(self.config.configured(), {"proxycheck": True})
        for body in [{"proxycheck_api_key": "short"}, {"proxycheck_api_key": KEY, "clear": True},
                     {"clear": "yes"}, {"extra": "bad"}, None]:
            with self.assertRaises(quality.QualityError):
                self.config.update(body)
        self.assertTrue(self.config.update({"clear": True}))
        self.assertEqual(quality.QualityConfig(self.config.path).key, "")

    def test_first_scan_ipv6_missing_key_and_hourly_marker_persist(self):
        self.assertEqual(self.store.schedule(self.nodes, NOW), 1)
        self.assertTrue(self.run_one())
        self.assertFalse(self.run_one())
        result = self.node()
        self.assertEqual([x["version"] for x in result["addresses"]], [4, 6])
        self.assertEqual(result["status"], "partial")
        for address in result["addresses"]:
            self.assertEqual(address["sources"]["risk"]["status"], "not_configured")
            self.assertIsNone(address["sources"]["risk"]["data"])
            self.assertEqual(address["sources"]["blacklist"]["status"], "not_configured")
        self.assertEqual(len(self.providers.calls), 4)
        self.assertEqual(self.store.schedule(self.nodes, NOW + timedelta(minutes=20)), 0)
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.assertEqual(self.store.schedule(self.nodes, NOW + timedelta(minutes=21)), 0)
        self.assertEqual(self.store.schedule(self.nodes, NOW.replace(hour=10, minute=0)), 1)
        schedule = self.store.status(set(self.nodes), NOW)["schedule"]
        self.assertEqual(schedule["next_run_at"], "2026-12-07T10:00:00Z")
        self.assertEqual(schedule["interval_seconds"], 3600)

    def test_retry_preserves_success_per_source_without_leaking_errors(self):
        self.config.update({"proxycheck_api_key": KEY})
        self.store.enqueue(self.nodes, NOW)
        self.run_one()
        self.providers.fail = {"risk", "geo"}
        later = NOW + timedelta(hours=1)
        self.store.enqueue(self.nodes, later, scheduled=True)
        self.run_one(later)
        result = self.node(later)
        first = result["addresses"][0]["sources"]
        self.assertEqual(first["risk"]["status"], "error")
        self.assertEqual(first["risk"]["data"]["score"], 42)
        self.assertEqual(first["risk"]["last_success_at"], quality.iso(NOW))
        self.assertEqual(first["network"]["status"], "ok")
        self.assertTrue(first["risk"]["stale"])
        self.assertNotIn(KEY, json.dumps(result))
        self.assertNotIn("provider.invalid", json.dumps(result))

    def test_no_previous_success_keeps_data_unknown(self):
        self.config.update({"proxycheck_api_key": KEY})
        self.providers.fail = {"risk", "geo", "network"}
        self.store.enqueue(self.nodes, NOW)
        self.run_one()
        self.assertEqual(self.node()["status"], "error")
        for source in self.node()["addresses"][0]["sources"].values():
            self.assertIsNone(source.get("data"))

    def test_manual_deduplication_cooldown_and_restart_recovery(self):
        self.assertEqual(self.store.enqueue(self.nodes, NOW, manual=True), 1)
        self.assertEqual(self.store.enqueue(self.nodes, NOW + timedelta(seconds=1), manual=True), 0)
        with self.store.connect() as db:
            db.execute("UPDATE quality_jobs SET status='running'")
        self.store = quality.IPQuality(self.root / "quality.db", self.config, providers=self.providers)
        self.assertEqual(self.node()["status"], "queued")
        self.run_one()
        self.assertEqual(self.store.enqueue(self.nodes, NOW + timedelta(seconds=59), manual=True), 0)
        self.assertEqual(self.store.enqueue(self.nodes, NOW + timedelta(seconds=61), manual=True), 1)

    def test_ip_change_drops_old_success_immediately_and_inflight_cannot_overwrite(self):
        self.store.enqueue(self.nodes, NOW)
        self.run_one()
        self.nodes["node-one"]["ipv4"] = "1.1.1.1"
        self.store.schedule(self.nodes, NOW + timedelta(seconds=10))
        self.assertEqual(self.node()["addresses"], [])
        self.assertTrue(self.node()["history"])
        self.providers.on_geo = lambda: self.nodes["node-one"].update(ipv4="9.9.9.9")
        self.run_one(NOW + timedelta(seconds=11))
        self.assertEqual(self.node()["addresses"], [])
        self.store.schedule(self.nodes, NOW + timedelta(seconds=60))
        self.providers.on_geo = None
        self.run_one(NOW + timedelta(seconds=61))
        self.assertEqual(self.node()["addresses"][0]["ip"], "9.9.9.9")

    def test_key_replacement_during_lookup_requeues_without_old_key_result(self):
        self.config.update({"proxycheck_api_key": KEY})
        self.store.enqueue(self.nodes, NOW)
        self.providers.on_geo = lambda: self.config.update({"proxycheck_api_key": "replacement-key"})
        self.run_one()
        self.assertEqual(self.node()["status"], "queued")
        self.assertEqual(self.node()["addresses"], [])
        self.providers.on_geo = None
        self.run_one()
        self.assertEqual(self.node()["status"], "completed")

    def test_panel_outage_does_not_immediately_repeat_provider_requests(self):
        self.store.enqueue(self.nodes, NOW)
        def unavailable(): raise RuntimeError("panel unavailable")
        self.assertTrue(self.store.process_one(unavailable, lambda: NOW))
        count = len(self.providers.calls)
        self.assertFalse(self.store.process_one(unavailable, lambda: NOW + timedelta(seconds=59)))
        self.assertEqual(len(self.providers.calls), count)
        self.assertTrue(self.run_one(NOW + timedelta(seconds=60)))

    def test_history_is_bounded_and_removed_nodes_are_pruned(self):
        self.config.update({"proxycheck_api_key": KEY})
        for index in range(35):
            self.providers.score = index
            now = NOW + timedelta(hours=index)
            self.store.schedule(self.nodes, now)
            self.run_one(now)
        self.assertEqual(len(self.node(NOW + timedelta(hours=35))["history"]), 30)
        self.store.schedule({}, NOW + timedelta(hours=36))
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM quality_nodes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM quality_jobs").fetchone()[0], 0)

    def test_cached_success_becomes_stale_even_without_a_new_attempt(self):
        self.store.enqueue(self.nodes, NOW)
        self.run_one()
        result = self.node(NOW + timedelta(seconds=quality.STALE_AFTER + 1))
        self.assertTrue(result["addresses"][0]["sources"]["geo"]["stale"])


class AccessRPC:
    def __init__(self):
        self.value = {"node-one": {"ipv4": IP4, "ipv6": IP6}, "hidden-node": {"ipv4": "1.1.1.1"}}
        self.masked = False
    def nodes(self): return copy.deepcopy(self.value)
    def caller(self, method, headers):
        if headers.get("Authorization") == "Bearer admin-test":
            return list(self.nodes().values()) if method == "admin:listClients" else self.nodes()
        if method == "admin:listClients": raise hub.Unauthorized("Denied")
        if headers.get("Cookie") == "session=viewer-test":
            return {"node-one": {"ipv4": "8.8.*.*", "ipv6": "2001:****"}} if self.masked else {"node-one": self.nodes()["node-one"]}
        raise hub.Unauthorized("Denied")


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.config = quality.QualityConfig(root / "config.json")
        self.store = quality.IPQuality(root / "quality.db", self.config, providers=TestProviders())
        self.rpc = AccessRPC()
        self.route_hub = hub.RouteHub(self.rpc, clock=lambda: NOW, quality=self.store)
        self.server = hub.RouteHTTPServer(("127.0.0.1", 0), self.route_hub)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = "http://127.0.0.1:" + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)
        self.temporary.cleanup()

    def request(self, suffix="", body=None, headers=None):
        path = hub.ROUTE_PATH + "/ip-quality" + suffix
        request = Request(self.origin + path, data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            try:
                return error.code, json.load(error)
            finally:
                error.close()

    def test_viewer_can_read_only_visible_nodes_and_cannot_configure_or_run(self):
        self.store.schedule(self.rpc.nodes(), NOW)
        self.store.process_one(self.rpc.nodes, lambda: NOW)
        headers = {"Cookie": "session=viewer-test", "Origin": self.origin}
        code, result = self.request(headers=headers)
        self.assertEqual(code, 200)
        self.assertEqual(set(result["nodes"]), {"node-one"})
        self.assertFalse(result["can_run"])
        self.assertEqual(self.request("?uuid=hidden-node", headers=headers)[0], 401)
        self.assertEqual(self.request("/config", headers=headers)[0], 401)
        self.assertEqual(self.request("/config", {"proxycheck_api_key": KEY}, headers)[0], 401)
        self.assertEqual(self.request("/run", {"all": True}, headers)[0], 401)

    def test_masked_viewer_cannot_recover_addresses_cached_metadata_or_history(self):
        self.store.schedule(self.rpc.nodes(), NOW)
        while self.store.process_one(self.rpc.nodes, lambda: NOW): pass
        self.rpc.masked = True
        code, result = self.request(headers={"Cookie": "session=viewer-test"})
        self.assertEqual(code, 200)
        node = result["nodes"]["node-one"]
        self.assertEqual(node["addresses"], [])
        self.assertEqual(node["history"], [])
        self.assertNotIn(IP4, json.dumps(result))
        self.assertNotIn(IP6, json.dumps(result))
        self.assertNotIn("Google", json.dumps(result))

    def test_admin_save_and_run_are_same_origin_only_and_never_return_key(self):
        admin = {"Authorization": "Bearer admin-test"}
        cross = {**admin, "Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site"}
        for endpoint, body in [("/run", {"all": True}), ("/config", {"proxycheck_api_key": KEY})]:
            self.assertEqual(self.request(endpoint, body, cross)[0], 403)
        code, result = self.request("/config", {"proxycheck_api_key": KEY}, admin)
        self.assertEqual(code, 200)
        self.assertEqual(result["configured"], {"proxycheck": True})
        self.assertNotIn(KEY, json.dumps(result))
        self.assertNotIn(KEY, json.dumps(self.request("/config", headers=admin)))
        self.assertEqual(self.request("/run", {"uuid": "node-one"}, admin)[0], 202)
        self.assertEqual(self.request("/config", {"proxycheck_api_key": "bad"}, admin)[0], 400)
        self.assertEqual(self.config.key, KEY)
        self.assertEqual(self.request("/config", {"clear": True}, admin)[0], 200)

    def test_query_and_body_validation_cannot_expand_scope(self):
        admin = {"Authorization": "Bearer admin-test"}
        for suffix in ["?uuid=node-one&uuid=hidden-node", "?unknown=1", "/config?uuid=node-one"]:
            self.assertEqual(self.request(suffix, headers=admin)[0], 400)
        for body in [{"all": False}, {"uuid": "node-one", "all": True}, {"uuid": "missing"}, {"url": "https://attacker.example"}]:
            self.assertEqual(self.request("/run", body, admin)[0], 400)
        self.assertEqual(self.request()[0], 401)


if __name__ == "__main__":
    unittest.main()
