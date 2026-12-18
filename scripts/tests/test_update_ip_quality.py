"""Exercise deployment rollback and idempotence without connecting to a VPS."""
from contextlib import ExitStack
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "update-ip-quality.py"
spec = importlib.util.spec_from_file_location("quality_updater", DEPLOY)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


web_spec = importlib.util.spec_from_file_location("web_updater", DEPLOY.with_name("update-route-web.py"))
web = importlib.util.module_from_spec(web_spec)
web_spec.loader.exec_module(web)


class BundleTests(unittest.TestCase):
    def test_web_and_ip_updates_use_identical_current_modules(self):
        hub = {Path(key).name for key in updater.FILES if key.startswith("scripts/")}
        worker = {Path(key).name for key in updater.FILES if key.startswith("worker/")}
        self.assertEqual(hub, set(web.HUB_MODULES))
        self.assertEqual(worker, set(web.WORKER_MODULES))
        self.assertIn("tcpquality_report.py", hub & worker)
        self.assertIn("traffic_admin.py", hub)
        self.assertFalse((hub | worker) & {"detect_routes.py", "netquality_route.py", "nexttrace_route.sh"})
        for relative in updater.FILES:
            self.assertTrue((DEPLOY.parents[1] / updater.SOURCE_FILES.get(relative, relative)).is_file(), relative)

    def test_web_service_restart_failure_restores_modules_configuration_and_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            hub, asset, caddy = root / "hub.py", root / "new.js", root / "Caddyfile"
            hub.write_bytes(b"old hub")
            caddy.write_bytes(b"old config")
            files = {hub: (b"new hub", 0o700), asset: (b"new asset", 0o644), caddy: (b"new config", 0o644)}
            calls = []

            def service(*args):
                calls.append(args)
                if args[1] == "is-active":
                    raise RuntimeError("service failed")

            with patch.object(web, "run", service), self.assertRaisesRegex(RuntimeError, "Previous files restored"):
                web.install_files(files, caddy, root)
            self.assertEqual(hub.read_bytes(), b"old hub")
            self.assertEqual(caddy.read_bytes(), b"old config")
            self.assertFalse(asset.exists())
            self.assertEqual(calls[-2:], [("systemctl", "start", "yunshao-route-hub.service"),
                                          ("systemctl", "reload", "caddy")])

    def test_caddy_limit_only_changes_for_the_original_full_report(self):
        template = DEPLOY.with_name("route-hub.caddy").read_text(encoding="utf-8")
        start = template.index("    @yunshao_small_requests")
        end = template.index("    reverse_proxy", start)
        previous = template[:start] + "    request_body {\n        max_size 2MB\n    }\n" + template[end:]
        self.assertEqual(web.upgrade_caddy(previous), template)
        self.assertEqual(web.upgrade_caddy(template), template)
        self.assertEqual(template.count("max_size 33554432"), 1)
        self.assertEqual(template.count("max_size 2MB"), 2)
        self.assertIn("request_body /api/yunshao/routes/nodequality/report {", template)
        with self.assertRaisesRegex(ValueError, "Unrecognized"):
            web.upgrade_caddy("handle /other { }")


class DeploymentTests(unittest.TestCase):
    def scenario(self, *, current=False, fail_verify=False, concurrent=False, check_only=False):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            source = root / "source"
            destination = root / "live"
            files = {"scripts/route_hub.py": destination / "route_hub.py",
                     "scripts/ip_quality.py": destination / "ip_quality.py",
                     "assets/routes.js": destination / "routes.js"}
            new_data = {name: b"# reviewed source\n" for name in files}
            old_data = {"scripts/route_hub.py": b"# installed hub\n",
                        "scripts/ip_quality.py": None,
                        "assets/routes.js": b"// installed browser\n"}
            for name, target in files.items():
                staged = source / name
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_bytes(new_data[name])
                data = new_data[name] if current else old_data[name]
                if data is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
            original_custom = "user content\n<!-- yunshao-route-ui-v131 -->old<!-- /yunshao-route-ui-v131 -->"
            settings = ["user content\n" + updater.FRAGMENT if current else original_custom]
            edits = []
            service_calls = []
            def edit(method, params):
                self.assertEqual(method, "admin:editSettings")
                settings[0] = params["custom_body"]
                edits.append(settings[0])
            rpc = SimpleNamespace(call=edit)
            module = SimpleNamespace(KomariRPC=lambda *_: rpc)
            stack.enter_context(patch.object(updater, "FILES", files))
            stack.enter_context(patch.object(updater.os, "geteuid", lambda: 0, create=True))
            stack.enter_context(patch.object(updater.importlib, "import_module", lambda _: module))
            stack.enter_context(patch.object(updater, "custom_body", lambda: settings[0]))
            stack.enter_context(patch.object(updater, "systemctl", lambda *args: service_calls.append(args)))
            def verify(*_):
                if fail_verify:
                    raise ValueError("verification failed")
                return {"nodes": {"node-a": {}}, "configured": {"proxycheck": False}}
            stack.enter_context(patch.object(updater, "verify", verify))
            original_write = updater.write
            def private_write(path, data, mode=0o600):
                # Redirect Linux-only backup/state paths into this fixture.
                text_path = str(path).replace("\\", "/")
                if text_path.startswith("/var/") and not path.is_relative_to(root):
                    path = root / text_path.lstrip("/")
                original_write(path, data, mode)
                if concurrent and path == files["assets/routes.js"] and data == new_data["assets/routes.js"]:
                    settings[0] = "user's later edit"
            stack.enter_context(patch.object(updater, "write", private_write))
            original_mkdir = Path.mkdir
            def private_mkdir(path, *args, **kwargs):
                text_path = str(path).replace("\\", "/")
                if text_path.startswith("/var/") and not path.is_relative_to(root):
                    path = root / text_path.lstrip("/")
                return original_mkdir(path, *args, **kwargs)
            stack.enter_context(patch.object(Path, "mkdir", private_mkdir))
            arguments = [str(DEPLOY), "--source-dir", str(source)]
            if check_only:
                arguments.append("--check-only")
            stack.enter_context(patch.object(sys, "argv", arguments))
            output = stack.enter_context(patch.object(sys, "stdout", new_callable=io.StringIO))
            error = None
            try:
                updater.main()
            except ValueError as caught:
                error = caught
            return {"settings": settings[0], "edits": edits, "services": service_calls,
                    "files": {name: target.read_bytes() if target.exists() else None for name, target in files.items()},
                    "old": old_data, "new": new_data, "error": error,
                    "original_custom": original_custom, "output": output.getvalue()}

    def test_check_only_does_not_mutate_existing_deployment(self):
        result = self.scenario(check_only=True)
        self.assertEqual(result["files"], result["old"])
        self.assertEqual(result["services"], [])
        self.assertEqual(result["edits"], [])
        self.assertEqual(json.loads(result["output"])["status"], "checked_only")

    def test_failed_readback_restores_code_assets_and_settings(self):
        result = self.scenario(fail_verify=True)
        self.assertIsInstance(result["error"], ValueError)
        self.assertEqual(result["files"], result["old"])
        self.assertEqual(result["settings"], result["original_custom"])
        self.assertEqual(result["services"][-1], ("start", "yunshao-route-hub.service"))

    def test_second_install_does_not_restart_or_rewrite_settings(self):
        result = self.scenario(current=True)
        self.assertIsNone(result["error"])
        self.assertEqual(result["services"], [])
        self.assertEqual(result["edits"], [])
        self.assertEqual(json.loads(result["output"])["status"], "already_current")

    def test_concurrent_panel_edit_is_preserved_on_rollback(self):
        result = self.scenario(concurrent=True)
        self.assertIsInstance(result["error"], ValueError)
        self.assertEqual(result["files"], result["old"])
        self.assertEqual(result["settings"], "user's later edit")
        self.assertEqual(result["edits"], [])


if __name__ == "__main__":
    unittest.main()
