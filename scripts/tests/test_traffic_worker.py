import contextlib
from datetime import datetime
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import traffic_worker as worker


def fixture():
    return {"vnstatversion": "2.10", "jsonversion": "2", "interfaces": [
        {"name": "docker0", "traffic": {"total": {"rx": 700, "tx": 900}}},
        {"name": "enp1s0", "updated": {"timestamp": 1712012345},
         "traffic": {"total": {"rx": 9100000000000123, "tx": 0}}}
    ]}


class TrafficWorkerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "test.json"
        self.endpoint("https://panel.invalid:8443/base/")
        self.args = ["--agent-config", str(self.config), "--interface", "enp1s0"]

    def endpoint(self, address):
        self.config.write_text(json.dumps({"endpoint": address, "token": "fixture-only"}), encoding="utf-8")

    def test_one_interface_integer_byte_counters_and_original_timestamp(self):
        self.assertEqual(worker.parse_sample(fixture(), "enp1s0"),
                         {"interface": "enp1s0", "rx_bytes": 9100000000000123,
                          "tx_bytes": 0, "measured_at": 1712012345})

    def test_legacy_2x_timestamp_uses_local_time_and_explicit_interface(self):
        output = fixture()
        output["vnstatversion"] = "2.6"
        output["interfaces"][1]["updated"] = {"date": {"year": 2024, "month": 1, "day": 1},
                                              "time": {"hour": 0, "minute": 3}}
        with mock.patch.object(worker.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(output).encode()
            self.assertEqual(worker.read_sample("enp1s0")["measured_at"], int(datetime(2024, 1, 1, 0, 3).timestamp()))
            self.assertNotIn("TZ", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.args[0], ["/usr/bin/vnstat", "-i", "enp1s0", "--json", "s"])
            self.assertTrue(run.call_args.kwargs["check"])

    def test_daemon_local_clock_is_not_reinterpreted_as_utc(self):
        # The CLI converts the daemon's local database time to a Unix timestamp.
        # Simulate west and east offsets and ensure no fixed correction is applied.
        now = 1_800_000_000
        for offset in [-18000, 28800, 0]:
            def cli(*args, **kwargs):
                env = kwargs["env"]
                data = fixture()
                data["interfaces"][1]["updated"]["timestamp"] = now + (offset if "TZ" in env else 0)
                return mock.Mock(stdout=json.dumps(data).encode())
            with self.subTest(offset=offset), mock.patch.object(worker.subprocess, "run", side_effect=cli), \
                    mock.patch.object(worker.time, "time", return_value=now), \
                    mock.patch.object(worker, "publish") as publish:
                self.assertEqual(worker.main(self.args), 0)
                self.assertEqual(publish.call_args.args[1]["measured_at"], now)

    def test_actual_stale_and_future_samples_remain_rejected_with_diagnostic(self):
        for age in (18000, 901, -121, -28800):
            sample = worker.parse_sample(fixture(), "enp1s0")
            with self.subTest(age=age), mock.patch.object(worker, "read_sample", return_value=sample), \
                    mock.patch.object(worker.time, "time", return_value=sample["measured_at"] + age), \
                    mock.patch.object(worker, "publish") as publish, contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(worker.main(self.args + ["--check"]), 3)
                self.assertIn(f"age={age}s", error.getvalue())
                self.assertNotIn("fixture-only", error.getvalue())
                publish.assert_not_called()

    def test_missing_duplicate_legacy_or_invalid_samples_rejected(self):
        invalid = [None, {}, {**fixture(), "vnstatversion": "1.18"}, {**fixture(), "jsonversion": "1"}]
        dup = fixture()
        dup["interfaces"].append(dup["interfaces"][1])
        invalid.append(dup)
        for value in (-1, True, None, 2 ** 63, 8.0, "9"):
            item = fixture()
            item["interfaces"][1]["traffic"]["total"]["tx"] = value
            invalid.append(item)
        for updated in ({}, {"timestamp": 0}, {"timestamp": False}, None):
            item = fixture()
            item["interfaces"][1]["updated"] = updated
            invalid.append(item)
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                worker.parse_sample(data, "enp1s0")
        with self.assertRaises(ValueError):
            worker.parse_sample(fixture(), "eth0")

    def test_bad_interface_cannot_trigger_command(self):
        with mock.patch.object(worker.subprocess, "run") as run:
            for name in ("lo", "", "eth0+eth1", "eth0\n", "bad name", "/tmp/file", "--json", "x" * 16):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    worker.read_sample(name)
            run.assert_not_called()

    def test_invalid_endpoints_never_send(self):
        with mock.patch.object(worker.http.client, "HTTPSConnection") as connection:
            for address in ("http://panel.invalid", "https://user@panel.invalid",
                            "https://panel.invalid/?q=x", "https://panel.invalid/#x",
                            "https://panel.invalid:0", "https://panel.invalid/\nother"):
                self.endpoint(address)
                with self.subTest(address=address), self.assertRaises(ValueError):
                    worker.agent_connection(self.config)
            connection.assert_not_called()

    def test_check_local_data_never_uploads(self):
        sample = worker.parse_sample(fixture(), "enp1s0")
        with mock.patch.object(worker.time, "time", return_value=sample["measured_at"]), \
                mock.patch.object(worker, "publish") as publish, \
                mock.patch.object(worker, "read_sample", return_value=sample) as read, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(worker.main(self.args + ["--check-config"]), 0)
            read.assert_not_called()
            self.assertEqual(worker.main(self.args + ["--check"]), 0)
            self.assertEqual(json.loads(out.getvalue()), sample)
            publish.assert_not_called()

    def test_stale_database_does_not_confirm_setup(self):
        sample = worker.parse_sample(fixture(), "enp1s0")
        with mock.patch.object(worker, "publish") as publish, \
                mock.patch.object(worker, "read_sample", return_value=sample), \
                mock.patch.object(worker.time, "time", return_value=sample["measured_at"] + 901), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(worker.main(self.args + ["--check"]), 3)
            self.assertEqual(worker.main(self.args), 3)
            publish.assert_not_called()

    def test_post_exact_fields_and_no_redirect(self):
        sample = worker.parse_sample(fixture(), "enp1s0")
        with mock.patch.object(worker.http.client, "HTTPSConnection") as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"status":"success"}'
            worker.publish(worker.agent_connection(self.config), sample)
            connection.assert_called_once_with("panel.invalid", 8443, timeout=15)
            self.assertEqual(client.request.call_args.args, ("POST", "/base/api/yunshao/routes/traffic/report"))
            self.assertEqual(json.loads(client.request.call_args.kwargs["body"]), {**sample, "token": "fixture-only"})
            for code, data in [(307, b""), (401, b""), (200, b"{}"), (200, b"x" * 8193)]:
                client.reset_mock()
                response.status, response.read.return_value = code, data
                with self.subTest(code=code), self.assertRaises(ValueError):
                    worker.publish(worker.agent_connection(self.config), sample)
                client.request.assert_called_once()
                client.close.assert_called_once()

    def test_failures_do_not_print_local_or_remote_secrets(self):
        with mock.patch.object(worker, "read_sample") as read, \
                mock.patch.object(worker, "publish") as publish, \
                contextlib.redirect_stderr(io.StringIO()) as out:
            read.side_effect = subprocess.TimeoutExpired("fixture-only", 10)
            self.assertEqual(worker.main(self.args), 3)
            publish.assert_not_called()
            read.side_effect = None
            sample = worker.parse_sample(fixture(), "enp1s0")
            read.return_value = sample
            publish.side_effect = OSError("fixture-only")
            with mock.patch.object(worker.time, "time", return_value=sample["measured_at"]):
                self.assertEqual(worker.main(self.args), 4)
            self.assertNotIn("fixture-only", out.getvalue())

    def test_installer_preserves_existing_database_and_agent(self):
        path = SCRIPTS.parent / "deploy" / "install-traffic-worker.sh"
        script = path.read_text(encoding="utf-8")
        self.assertIn("DynamicUser=yes", script)
        self.assertIn("LoadCredential=agent.json:$config", script)
        self.assertNotIn("vnstat --remove", script)
        self.assertNotIn("systemctl restart", script)
        self.assertNotIn("rm -rf", script)
        self.assertIn("install-traffic-worker.sh auto", script)
        self.assertIn("ip -o route show default", script)
        self.assertIn("Multiple default-route interfaces found", script)
        self.assertIn('"/sys/class/net/$iface/device"', script)
        self.assertIn("manifest.sha256", script)
        self.assertIn("sha256sum --check --status", script)
        self.assertIn("Managed files changed since installation", script)
        if shutil.which("sh"):
            subprocess.run(["sh", "-n", str(path)], check=True)


if __name__ == "__main__":
    unittest.main()
