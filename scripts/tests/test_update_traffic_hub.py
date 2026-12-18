"""Offline traffic hub deployment tests. No system services or network access."""
from hashlib import sha256
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "update-traffic-hub.py"
spec = spec_from_file_location("traffic_update", DEPLOY)
updater = module_from_spec(spec)
spec.loader.exec_module(updater)


class TrafficUpdateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source, self.live, self.backups = root / "scripts", root / "live", root / "backups"
        self.source.mkdir()
        self.live.mkdir()
        self.old = b"# installed version\n"
        self.target = self.live / "route_hub.py"
        self.target.write_bytes(self.old)
        self.untouched = self.live / "route_jobs.py"
        self.untouched.write_bytes(b"# keep\n")
        for name in updater.MODULES:
            (self.source / name).write_bytes(b"# reviewed\n")
        for key, value in (("LIVE", self.live), ("BACKUPS", self.backups),
                           ("PREVIOUS", sha256(self.old).hexdigest())):
            self.enterContext(patch.object(updater, key, value))
        self.services = self.enterContext(patch.object(updater, "service"))
        self.verify = self.enterContext(patch.object(updater, "verify"))
        self.enterContext(patch.object(updater, "trusted", return_value=0o700))

    def test_preflight_does_not_create_a_backup_or_restart(self):
        self.assertEqual(updater.update(self.source, True)["status"], "checked_only")
        self.assertFalse(self.backups.exists())
        self.services.assert_not_called()
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_unknown_hub_and_unexpected_existing_files_are_preserved(self):
        self.target.write_bytes(b"# later patch")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            updater.update(self.source, False)
        self.target.write_bytes(self.old)
        (self.live / "traffic_ledger.py").write_bytes(b"# other installation")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            updater.update(self.source, False)
        self.services.assert_not_called()
        self.assertFalse(self.backups.exists())

    def test_install_keeps_backup_and_second_run_has_no_restart(self):
        result = updater.update(self.source, False)
        backup = Path(result["backup"])
        self.assertEqual((backup / "route_hub.py").read_bytes(), self.old)
        self.assertEqual(self.untouched.read_bytes(), b"# keep\n")
        self.assertEqual(updater.update(self.source, False)["status"], "already_current")
        self.assertEqual([c.args[0] for c in self.services.call_args_list], ["stop", "start"])

    def test_verification_failure_restores_original_service_and_modules(self):
        self.verify.side_effect = [None, ValueError("wrong health"), None]
        with self.assertRaisesRegex(RuntimeError, "Previous service restored"):
            updater.update(self.source, False)
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual(self.untouched.read_bytes(), b"# keep\n")
        self.assertEqual(set(updater.snapshot()), {"route_hub.py"})
        self.assertEqual([c.args[0] for c in self.services.call_args_list], ["stop", "start"] * 2)
        self.assertEqual(self.verify.call_args.args, ("1.6.0",))

    def test_concurrent_edit_before_write_is_preserved(self):
        def service(action):
            if action == "stop":
                self.target.write_bytes(b"# concurrent patch")
        self.services.side_effect = service
        with self.assertRaises(RuntimeError):
            updater.update(self.source, False)
        self.assertEqual(self.target.read_bytes(), b"# concurrent patch")
        self.assertEqual(set(updater.snapshot()), {"route_hub.py"})


if __name__ == "__main__":
    unittest.main()
