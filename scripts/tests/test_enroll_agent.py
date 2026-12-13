import importlib.util
import hashlib
import json
from pathlib import Path
import re
import subprocess
import shutil
import tempfile
import unittest
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "enroll_agent.py"
SPEC = importlib.util.spec_from_file_location("enroll_agent", MODULE_PATH)
enroll = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(enroll)


class EnrollmentHelperTests(unittest.TestCase):
    def test_endpoint_requires_https_and_removes_trailing_slashes(self):
        self.assertEqual(enroll.normalize_endpoint("HTTPS://Monitor.Example:443/base///"),
                         "https://monitor.example:443/base")
        with self.assertRaises(ValueError):
            enroll.normalize_endpoint("http://monitor.example")
        self.assertEqual(enroll.normalize_endpoint("http://127.0.0.1:25774/", allow_http=True),
                         "http://127.0.0.1:25774")

    def test_endpoint_rejects_credentials_queries_fragments_and_malformed_ports(self):
        for endpoint in (
            "https://user:pass@example.test",
            "https://example.test?token=secret",
            "https://example.test/#fragment",
            "https://example.test:wrong",
            "https://example.test/path with spaces",
            "https://example.test/path\nInjected: yes",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                enroll.normalize_endpoint(endpoint, allow_http=True)

    def test_secrets_are_bounded_and_reject_control_characters(self):
        self.assertEqual(enroll.validate_secret("registration-key", "key", 12), "registration-key")
        for key in ("short", "bad key", "line\nbreak", "x" * 4097):
            with self.subTest(key=key[:16]), self.assertRaises(ValueError):
                enroll.validate_secret(key, "key", 12)

    def test_new_agent_config_has_safe_defaults_and_only_node_token(self):
        config = enroll.build_agent_config("https://monitor.example", "node-token")
        self.assertEqual(config["endpoint"], "https://monitor.example")
        self.assertEqual(config["token"], "node-token")
        self.assertEqual(config["interval"], 3)
        self.assertIs(config["disable_auto_update"], True)
        self.assertIs(config["disable_web_ssh"], True)
        self.assertIs(config["ignore_unsafe_cert"], False)
        self.assertEqual(config["prefer_ip_version"], "4")
        self.assertEqual(enroll.build_agent_config("https://monitor.example", "node-token", "6")[
            "prefer_ip_version"], "6")
        self.assertNotIn("auto_discovery_key", config)
        self.assertNotIn("api_key", config)

    def test_registration_response_must_include_success_uuid_and_node_token(self):
        self.assertEqual(enroll.extract_registration({"status": "success", "data": {
            "uuid": "node-uuid", "token": "node-token"}}), ("node-uuid", "node-token"))
        for response in (
            {},
            {"status": "failed", "data": {"uuid": "node-uuid", "token": "node-token"}},
            {"status": "success", "data": {"uuid": "", "token": "node-token"}},
            {"status": "success", "data": {"uuid": "node-uuid", "token": ""}},
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                enroll.extract_registration(response)

    def test_existing_config_is_reused_only_for_same_endpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            original = {"endpoint": "https://monitor.example/", "token": "existing-node-token"}
            path.write_text(json.dumps(original), encoding="utf-8")
            self.assertEqual(enroll.read_existing_config(path, "https://monitor.example"), original)
            with self.assertRaisesRegex(ValueError, "another endpoint"):
                enroll.read_existing_config(path, "https://different.example")

    def test_existing_config_rejects_invalid_json_missing_token_and_symlinks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                enroll.read_existing_config(path, "https://monitor.example")
            path.write_text(json.dumps({"endpoint": "https://monitor.example"}), encoding="utf-8")
            with self.assertRaises(ValueError):
                enroll.read_existing_config(path, "https://monitor.example")
            target = Path(directory) / "target.json"
            target.write_text(json.dumps({"endpoint": "https://monitor.example", "token": "token"}),
                              encoding="utf-8")
            path.unlink()
            path.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "symlink"):
                enroll.read_existing_config(path, "https://monitor.example")

    def test_registration_key_and_request_body_are_passed_only_via_curl_stdin(self):
        key = "test-registration-secret"
        body = {"method": "agent.basicInfo", "token": "node-token"}
        calls = []

        def capture(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0,
                '{"status":"success","data":{"uuid":"uuid","token":"node-token"}}\n200', "")

        response = enroll.request_json("https://monitor.example", "/api/clients/register?name=host",
            bearer=key, runner=capture)
        self.assertEqual(response["data"]["uuid"], "uuid")
        command, options = calls[0]
        self.assertIn("--config", command)
        self.assertNotIn(key, " ".join(command))
        self.assertIn("--max-redirs", command)
        self.assertIn("Authorization: Bearer " + key, options["input"])
        self.assertIn("https://monitor.example/api/clients/register?name=host", options["input"])

        calls.clear()
        enroll.request_json("https://monitor.example", "/api/clients/v2/rpc", body,
                            runner=capture)
        _, options = calls[0]
        encoded_body = json.dumps(body, separators=(",", ":"))
        self.assertIn(enroll.curl_config_escape(encoded_body), options["input"])
        self.assertNotIn("node-token", " ".join(calls[0][0]))

    def test_panel_reachability_prefers_ipv6_and_accepts_only_2xx(self):
        calls = []

        def ipv6_available(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "204", "")

        self.assertEqual(enroll.choose_family("https://monitor.example", runner=ipv6_available), "--ipv6")
        self.assertIn("--ipv6", calls[0])
        self.assertNotIn("--ipv4", calls[0])
        calls.clear()

        def ipv6_fails_ipv4_works(command, **kwargs):
            calls.append(command)
            if "--ipv6" in command:
                return subprocess.CompletedProcess(command, 7, "000", "connect failed")
            return subprocess.CompletedProcess(command, 0, "200", "")

        self.assertEqual(enroll.choose_family("https://monitor.example", runner=ipv6_fails_ipv4_works), "--ipv4")
        self.assertIn("--ipv6", calls[0])
        self.assertIn("--ipv4", calls[1])

    def test_non_2xx_responses_fail_for_both_address_families(self):
        for status in ("301", "401", "500"):
            with self.subTest(status=status):
                calls = []

                def rejected(command, **kwargs):
                    calls.append(command)
                    return subprocess.CompletedProcess(command, 0, status, "")

                with self.assertRaisesRegex(ValueError, "cannot reach the panel"):
                    enroll.choose_family("https://monitor.example", runner=rejected)
                self.assertEqual(len(calls), 2)
                self.assertIn("--ipv6", calls[0])
                self.assertIn("--ipv4", calls[1])

    def test_dual_stack_failure_has_safe_diagnostic_without_curl_stderr(self):
        calls = []
        sentinel = "proxy-password-must-not-leak"

        def unreachable(command, **kwargs):
            calls.append(command)
            code = 6 if "--ipv6" in command else 7
            return subprocess.CompletedProcess(command, code, "000", sentinel)

        with self.assertRaises(ValueError) as error:
            enroll.choose_family("https://monitor.example", runner=unreachable)
        diagnostic = str(error.exception)
        self.assertIn("IPv6", diagnostic)
        self.assertIn("IPv4", diagnostic)
        self.assertIn("DNS resolution failed", diagnostic)
        self.assertIn("connection failed", diagnostic)
        self.assertNotIn(sentinel, diagnostic)
        self.assertEqual(len(calls), 2)

    def test_request_json_rejects_redirects_http_errors_and_malformed_json(self):
        for output, code in (
            ('{"status":"success"}\n302', 0),
            ("not json\n200", 0),
            ('{"status":"success"}\n200', 22),
        ):
            with self.subTest(output=output, code=code):
                def fail(command, **kwargs):
                    return subprocess.CompletedProcess(command, code, output, "")
                with self.assertRaises(ValueError):
                    enroll.request_json("https://monitor.example", "/api/clients/register",
                                        bearer="registration-key", runner=fail)

    def test_nexttrace_and_agent_release_hashes_are_pinned_for_supported_architectures(self):
        self.assertEqual(set(enroll.AGENT_HASHES), {"amd64", "arm64"})
        self.assertEqual(set(enroll.NEXTTRACE_HASHES), {"amd64", "arm64"})
        for digest in (*enroll.AGENT_HASHES.values(), *enroll.NEXTTRACE_HASHES.values()):
            with self.subTest(digest=digest):
                self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_existing_node_without_prefix_installs_worker_without_reenrollment_or_metadata_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            task_root = Path(directory).resolve()
            agent_root = task_root / "agent"
            route_root = task_root / "route"
            unit_root = task_root / "units"
            source = task_root / "source"
            for folder in (agent_root, unit_root, source):
                folder.mkdir()
            config = {"endpoint": "https://monitor.example", "token": "saved-node-token"}
            config_path = agent_root / "config.json"
            original = json.dumps(config).encode()
            config_path.write_bytes(original)
            (unit_root / "yunshao-route.timer").write_text("Unit=yunshao-route.service\n")
            (unit_root / "yunshao-route.service").write_text(
                "ExecStart=/usr/bin/python3 /opt/yunshao-route/detect_routes.py\n")
            (source / "route_worker.py").write_text("# worker\n")
            (source / "collect_ip_quality.py").write_text("# IPPure collector\n")
            (source / "nodequality_report.py").write_text("# official full report collector\n")
            shutil.copyfile(MODULE_PATH.parent / "tcpquality_report.py", source / "tcpquality_report.py")
            operations = []
            requests = []
            def systemctl(*args, **kwargs):
                operations.append(args)
                output = {"is-active": "active", "is-enabled": "enabled"}.get(args[0], "")
                return subprocess.CompletedProcess(args, 0, output, "")
            def download(url, destination, expected):
                destination.write_bytes(b"verified-binary")
            def request(endpoint, path, body=None, **kwargs):
                requests.append((path, body))
                return {"id": "yunshao-install", "result": {"status": "success"}}
            with patch.object(enroll, "AGENT_ROOT", agent_root), patch.object(enroll, "ROUTE_ROOT", route_root), \
                    patch.object(enroll, "UNIT_ROOT", unit_root), patch.object(enroll, "run_systemctl", systemctl), \
                    patch.object(enroll, "download_checked", download), patch.object(enroll, "request_json", request), \
                    patch.object(enroll, "choose_family", return_value="--ipv4"), \
                    patch.object(enroll.platform, "machine", return_value="x86_64"):
                self.assertEqual(enroll.install("https://monitor.example", "", "", "", source), 0)
            self.assertEqual(config_path.read_bytes(), original)
            self.assertEqual(requests, [("/api/clients/v2/rpc", {"jsonrpc": "2.0", "id": "yunshao-install",
                "token": "saved-node-token", "method": "agent.basicInfo", "params": {"info": {}}})])
            self.assertEqual((route_root / "route_worker.py").read_bytes(), (source / "route_worker.py").read_bytes())
            self.assertEqual((route_root / "collect_ip_quality.py").read_bytes(), (source / "collect_ip_quality.py").read_bytes())
            self.assertEqual((route_root / "nodequality_report.py").read_bytes(), (source / "nodequality_report.py").read_bytes())
            self.assertEqual((route_root / "tcpquality_report.py").read_bytes(), (source / "tcpquality_report.py").read_bytes())
            self.assertTrue((route_root / "state").is_dir())
            self.assertFalse((route_root / "remark-prefix.txt").exists())
            self.assertFalse((unit_root / "yunshao-route.timer").exists())
            self.assertFalse((unit_root / "yunshao-route.service").exists())
            self.assertFalse((route_root / "detect_routes.py").exists())
            self.assertEqual((route_root / "nexttrace").read_bytes(), b"verified-binary")
            backup, = route_root.glob("retired-units-*")
            self.assertTrue((backup / "yunshao-route.timer").is_file())
            self.assertIn(("disable", "--now", "yunshao-route.service"), operations)
            self.assertLess(operations.index(("is-active", "yunshao-route-worker.service")),
                            operations.index(("disable", "--now", "yunshao-route.timer")))
            self.assertIn(("disable", "--now", "yunshao-route.timer"), operations)
            self.assertIn(("restart", "yunshao-route-worker.service"), operations)
            self.assertNotIn(("start", "--no-block", "yunshao-route.service"), operations)

    def test_missing_native_collector_fails_before_network_download_or_any_install_write(self):
        with tempfile.TemporaryDirectory() as directory:
            task_root = Path(directory).resolve()
            agent_root, route_root, unit_root, source = (task_root / name for name in ("agent", "route", "units", "source"))
            agent_root.mkdir()
            source.mkdir()
            saved = b'{"endpoint":"https://monitor.example","token":"saved-node-token"}'
            (agent_root / "config.json").write_bytes(saved)
            (source / "route_worker.py").write_text("# requires collect_ip_quality\n")
            def systemctl(*args, **kwargs):
                self.assertEqual(args[0], "show")
                return subprocess.CompletedProcess(args, 0, "", "")
            with patch.object(enroll, "AGENT_ROOT", agent_root), patch.object(enroll, "ROUTE_ROOT", route_root), \
                    patch.object(enroll, "UNIT_ROOT", unit_root), patch.object(enroll, "run_systemctl", systemctl), \
                    patch.object(enroll, "download_checked") as download, \
                    patch.object(enroll, "request_json") as request, patch.object(enroll, "atomic_write") as write, \
                    patch.object(enroll, "choose_family") as choose, \
                    patch.object(enroll.platform, "machine", return_value="x86_64"):
                with self.assertRaisesRegex(ValueError, "source bundle is incomplete"):
                    enroll.install("https://monitor.example", "", "", "", source)
                download.assert_not_called()
                request.assert_not_called()
                write.assert_not_called()
                choose.assert_not_called()
            self.assertEqual((agent_root / "config.json").read_bytes(), saved)
            self.assertFalse(route_root.exists())

    def test_retirement_rollback_restores_timer_but_never_restarts_oneshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timer, oneshot = root / "yunshao-route.timer", root / "yunshao-route.service"
            timer.write_text("Unit=yunshao-route.service")
            oneshot.write_text("ExecStart=/usr/bin/python3 /opt/yunshao-route/detect_routes.py")
            calls = []

            def systemctl(*args, **kwargs):
                calls.append(args)
                if args == ("daemon-reload",) and calls.count(args) == 1:
                    raise RuntimeError("failed reload")
                output = {"is-enabled": "enabled-runtime", "is-active": "active"}.get(args[0], "")
                return subprocess.CompletedProcess(args, 0, output, "")

            with patch.object(enroll, "UNIT_ROOT", root), patch.object(enroll, "ROUTE_ROOT", root), \
                    patch.object(enroll, "run_systemctl", systemctl), self.assertRaisesRegex(RuntimeError, "failed reload"):
                enroll.retire_legacy_units()
            self.assertTrue(timer.exists() and oneshot.exists())
            self.assertIn(("disable", "--runtime", "--now", timer.name), calls)
            self.assertIn(("enable", "--runtime", timer.name), calls)
            self.assertIn(("start", timer.name), calls)
            self.assertNotIn(("start", oneshot.name), calls)

    def test_public_bootstraps_pin_exact_worker_dependencies(self):
        root = MODULE_PATH.parents[1]
        for filename in ("deploy/install.sh", "deploy/upgrade-route-worker.sh"):
            self.check_bootstrap_pins(root, filename)

    def check_bootstrap_pins(self, root, filename):
        bootstrap = (root / filename).read_text(encoding="utf-8")
        self.assertIn("worker-v160", bootstrap)
        batch = re.search(r"for TASK_HELPER in ([^;]+); do", bootstrap)
        self.assertIsNotNone(batch)
        self.assertCountEqual(batch.group(1).split(), ("enroll_agent.py", *enroll.ROUTE_ASSETS))
        self.assertNotIn("vendor/netquality", bootstrap)
        for variable, name in (("TASK_ENROLL_SHA256", "enroll_agent.py"),
                               ("TASK_WORKER_SHA256", "route_worker.py"),
                               ("TASK_NATIVE_SHA256", "collect_ip_quality.py"),
                               ("TASK_NODEQUALITY_SHA256", "nodequality_report.py"),
                               ("TASK_TCPQUALITY_SHA256", "tcpquality_report.py")):
            self.assertIn(f'"${variable}"', bootstrap)
            self.assertIn('/' + name + '" | sha256sum --check', bootstrap)
            expected = re.search(variable + r"='([0-9a-f]{64})'", bootstrap)
            self.assertIsNotNone(expected, variable)
            actual = hashlib.sha256((root / "scripts" / name).read_bytes()).hexdigest()
            self.assertEqual(expected.group(1), actual, name)


if __name__ == "__main__":
    unittest.main()
