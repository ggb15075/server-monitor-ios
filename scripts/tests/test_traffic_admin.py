from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from traffic_admin import CONFIRMATION, apply_manual_unlimited
from traffic_ledger import TrafficLedger


class TrafficAdminTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.ledger = TrafficLedger(Path(self.folder.name) / "traffic.db")
        self.addCleanup(self.ledger.close)

    def test_explicit_confirmation_records_manual_unlimited_only_for_current_node(self):
        apply_manual_unlimited(self.ledger, {"node": {}}, "node", CONFIRMATION, now=1_800_000_000)
        report = self.ledger.reports({"node"}, 1_800_000_000)["node"]
        self.assertEqual(report, {"source": "manual", "state": "unlimited",
                                  "measured_at": 1_800_000_000, "unit_base": 1000})

    def test_wrong_confirmation_unknown_node_and_repeat_do_not_write(self):
        for nodes, node_uuid, phrase in (({"node": {}}, "node", "yes"), ({}, "node", CONFIRMATION)):
            with self.subTest(nodes=nodes, phrase=phrase), self.assertRaises(ValueError):
                apply_manual_unlimited(self.ledger, nodes, node_uuid, phrase, now=1_800_000_000)
        self.assertEqual(self.ledger.reports({"node"}, 1_800_000_000), {})
        apply_manual_unlimited(self.ledger, {"node": {}}, "node", CONFIRMATION, now=1_800_000_000)
        with self.assertRaises(ValueError):
            apply_manual_unlimited(self.ledger, {"node": {}}, "node", CONFIRMATION, now=1_800_000_001)
        self.assertEqual(self.ledger.reports({"node"}, 1_800_000_001)["node"]["measured_at"],
                         1_800_000_000)

    def test_cli_help_in_isolated_mode_outside_script_directory(self):
        script = Path(__file__).resolve().parents[1] / "traffic_admin.py"
        result = subprocess.run([sys.executable, "-I", "-B", str(script), "--help"], cwd=self.folder.name,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--node-uuid", result.stdout)
        self.assertIn("--confirm", result.stdout)

    def test_cli_imports_sibling_modules_in_isolated_mode_before_rejecting_confirmation(self):
        script = Path(__file__).resolve().parents[1] / "traffic_admin.py"
        result = subprocess.run([sys.executable, "-I", "-B", str(script), "--node-uuid", "node",
                                 "--confirm", "wrong"], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertIn("exact manual confirmation phrase", result.stderr)
        self.assertNotIn("ModuleNotFoundError", result.stderr)


if __name__ == "__main__":
    unittest.main()
