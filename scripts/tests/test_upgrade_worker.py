"""Exercise the actual embedded upgrade transaction against files and fake systemd."""
import json
import os
from pathlib import Path
import stat
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "upgrade-route-worker.sh"
BODY = SCRIPT.read_text(encoding="utf-8").split("# BEGIN YUNSHAO_UPGRADE_TRANSACTION\n", 1)[1]
BODY = BODY.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
NAMESPACE = {"__name__": "upgrade_worker_tests"}
exec(compile(BODY, str(SCRIPT), "exec"), NAMESPACE)
upgrade = NAMESPACE["upgrade"]

WORKER = "yunshao-route-worker.service"
ROUTE = "yunshao-route.service"
TIMER = "yunshao-route.timer"
UNIT = """[Service]
ExecStart=/usr/bin/python3 /opt/yunshao-route/route_worker.py --agent-config /opt/yunshao-agent/config.json
ReadWritePaths=/opt/yunshao-route/state
[Install]
WantedBy=multi-user.target
"""


class FakeSystemd:
    def __init__(self, services, fail_start=False):
        self.services = {name: dict(state) for name, state in services.items()}
        self.fail_start = fail_start
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append(command[1:])
        operation = command[1]
        name = command[-1]
        code, out = 0, ""
        if operation == "daemon-reload":
            pass
        elif operation == "is-enabled":
            out = self.services[name]["enabled"]
            code = 0 if out in ("enabled", "enabled-runtime") else 1
        elif operation == "is-active":
            active = self.services[name]["active"]
            out = "active" if active else "inactive"
            code = 0 if active else 3
        elif operation == "disable":
            self.services[name]["enabled"] = "disabled"
            if "--now" in command:
                self.services[name]["active"] = False
        elif operation == "enable":
            self.services[name]["enabled"] = "enabled-runtime" if "--runtime" in command else "enabled"
        elif operation == "stop":
            self.services[name]["active"] = False
        elif operation == "start":
            if name == WORKER and self.fail_start:
                self.fail_start = False
                code = 1
            else:
                self.services[name]["active"] = True
        else:
            raise AssertionError("Unexpected systemctl command: " + repr(command))
        return subprocess.CompletedProcess(command, code, out + "\n", "")


class UpgradeWorkerTests(unittest.TestCase):
    def fixture(self, task_root, native_exists=True):
        source, root, units, agent = (task_root / name for name in ("source", "route", "units", "agent"))
        for directory in (source / "scripts", root, units, agent):
            directory.mkdir(parents=True)
        config = agent / "config.json"
        config.write_bytes(b'{"token":"unchanged-node-identity"}')
        (root / "nexttrace").write_bytes(b"unchanged-nexttrace")
        for name in ("detect_routes.py", "route_worker.py", "collect_ip_quality.py", "nodequality_report.py"):
            (source / "scripts" / name).write_bytes(("# new " + name + "\n").encode())
            if native_exists or name != "collect_ip_quality.py":
                (root / name).write_bytes(("# old " + name + "\n").encode())
                (root / name).chmod(0o600)
        for relative in ("netquality_route.py", "vendor/netquality/nexttrace_route.sh", "vendor/netquality/LICENSE", "vendor/netquality/UPSTREAM.json"):
            destination = source / "scripts" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "scripts" / relative, destination)
        (source / "scripts" / "enroll_agent.py").write_text("ROUTE_WORKER_UNIT = " + repr(UNIT) + "\n", encoding="utf-8")
        (units / WORKER).write_text(UNIT + "# old unit\n", encoding="utf-8")
        (units / ROUTE).write_text("ExecStart=/usr/bin/python3 /opt/yunshao-route/detect_routes.py\n", encoding="utf-8")
        (units / TIMER).write_text("Unit=yunshao-route.service\n", encoding="utf-8")
        return source, root, units, config

    def test_worker_start_failure_restores_original_files_modes_and_service_states(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            original = {path: (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
                        for path in [*root.glob("*.py"), *units.iterdir(), config, root / "nexttrace"]}
            states = {WORKER: {"enabled": "disabled", "active": True},
                      ROUTE: {"enabled": "disabled", "active": True},
                      TIMER: {"enabled": "enabled-runtime", "active": True}}
            systemd = FakeSystemd(states, fail_start=True)
            with self.assertRaisesRegex(RuntimeError, "previous code and route service states were restored"):
                upgrade(source, root, units, config, systemd)
            self.assertEqual(systemd.services, states)
            for path, (content, mode) in original.items():
                self.assertEqual(path.read_bytes(), content, path.name)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode, path.name)
            backup, = root.glob("upgrade-backup-*")
            record = json.loads((backup / "upgrade-state.json").read_text())
            self.assertEqual(record["status"], "rolled_back")
            self.assertEqual(record["rollback_errors"], [])

    def test_rollback_removes_new_collector_when_previous_install_had_none(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve(), native_exists=False)
            systemd = FakeSystemd({WORKER: {"enabled": "enabled", "active": True},
                                  ROUTE: {"enabled": "disabled", "active": False},
                                  TIMER: {"enabled": "disabled", "active": False}}, fail_start=True)
            with self.assertRaisesRegex(RuntimeError, "were restored"):
                upgrade(source, root, units, config, systemd)
            self.assertFalse((root / "collect_ip_quality.py").exists())
            self.assertFalse((root / "netquality_route.py").exists())
            self.assertFalse((root / "vendor/netquality/nexttrace_route.sh").exists())
            self.assertTrue(systemd.services[WORKER]["active"])

    def test_incomplete_bundle_stops_before_any_service_change(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            (source / "scripts" / "collect_ip_quality.py").unlink()
            systemd = FakeSystemd({})
            with self.assertRaisesRegex(ValueError, "incomplete"):
                upgrade(source, root, units, config, systemd)
            self.assertEqual(systemd.calls, [])
            self.assertEqual(list(root.glob("upgrade-backup-*")), [])

    def test_success_is_idempotent_and_preserves_agent_identity_and_nexttrace(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            systemd = FakeSystemd({WORKER: {"enabled": "enabled", "active": True},
                                  ROUTE: {"enabled": "disabled", "active": False},
                                  TIMER: {"enabled": "enabled", "active": True}})
            identity, binary = config.read_bytes(), (root / "nexttrace").read_bytes()
            backup = upgrade(source, root, units, config, systemd)
            self.assertEqual(json.loads((backup / "upgrade-state.json").read_text())["status"], "completed")
            self.assertEqual(config.read_bytes(), identity)
            self.assertEqual((root / "nexttrace").read_bytes(), binary)
            self.assertTrue(systemd.services[WORKER]["active"])
            self.assertFalse(systemd.services[TIMER]["active"])
            for relative in ("netquality_route.py", "vendor/netquality/nexttrace_route.sh", "vendor/netquality/LICENSE", "vendor/netquality/UPSTREAM.json"):
                self.assertEqual((root / relative).read_bytes(), (source / "scripts" / relative).read_bytes())
            if os.name == "nt":
                # Windows chmod does not expose POSIX executable permissions;
                # the no-op permission check is validated on the Linux target.
                return
            systemd.calls.clear()
            self.assertIsNone(upgrade(source, root, units, config, systemd))
            self.assertTrue(all(call[0] in ("is-active", "is-enabled") for call in systemd.calls))
            self.assertEqual(len(list(root.glob("upgrade-backup-*"))), 1)

    def test_source_check_validates_complete_vendor_without_service_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            systemd = FakeSystemd({})
            self.assertIsNone(upgrade(source, root, units, config, systemd, source_check_only=True))
            self.assertEqual(systemd.calls, [])
            self.assertFalse((root / "vendor").exists())
            self.assertEqual(list(root.glob("upgrade-backup-*")), [])

    def test_changed_vendor_fails_before_stopping_services(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            (source / "scripts/vendor/netquality/nexttrace_route.sh").write_text("altered function")
            systemd = FakeSystemd({})
            with self.assertRaisesRegex(ValueError, "NetQuality source bundle is invalid"):
                upgrade(source, root, units, config, systemd)
            self.assertEqual(systemd.calls, [])

    def test_upgrade_failure_restores_existing_nested_vendor_files(self):
        with tempfile.TemporaryDirectory() as directory:
            source, root, units, config = self.fixture(Path(directory).resolve())
            vendor = root / "vendor/netquality"
            vendor.mkdir(parents=True)
            (vendor / "nexttrace_route.sh").write_bytes(b"old reviewed vendor")
            (vendor / "LICENSE").write_bytes(b"old license")
            (vendor / "UPSTREAM.json").write_bytes(b"old provenance")
            systemd = FakeSystemd({WORKER: {"enabled": "enabled", "active": True},
                                  ROUTE: {"enabled": "disabled", "active": False},
                                  TIMER: {"enabled": "disabled", "active": False}}, fail_start=True)
            with self.assertRaisesRegex(RuntimeError, "were restored"):
                upgrade(source, root, units, config, systemd)
            self.assertEqual((vendor / "nexttrace_route.sh").read_bytes(), b"old reviewed vendor")
            self.assertEqual((vendor / "LICENSE").read_bytes(), b"old license")
            self.assertEqual((vendor / "UPSTREAM.json").read_bytes(), b"old provenance")


if __name__ == "__main__":
    unittest.main()
