"""Offline contract, fixture and retry tests. No real probes or downloads."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import tcpquality_report as tq
import route_worker as worker

JOB = {"id": "83cbfd65-283d-4fe8-a297-e638b520f72d", "direction": "tcpquality"}
HEADER = "网络,IP版本,省份,运营商,域名,IP,状态,发送,收到,丢包率(%),平均延迟ms,线路,回程连接耗时ms\n"
FIRST = "IPv4大包,IPv4,天津,移动,example.test,192.0.2.1,OK,50,5,90.00,170.20,CMIN2\n"


def sample():
    return {"checked_at": datetime.now(timezone.utc).isoformat(),
            "rows": [dict(province="天津", carrier="移动", status="ok", route="CMIN2",
                          sent=50, received=5, loss_pct=90.0, rtt_ms=170.2)]}


class TcpQualityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def csv(self, data):
        path = self.root / "fixture.csv"
        path.write_text(data, encoding="utf-8-sig")
        return tq.parse_csv(path)

    def test_mixed_output_missing_cells_and_unknown_route(self):
        report = self.csv(HEADER + FIRST +
            "三网,IPv4,天津,移动,example.test,192.0.2.1,OK,25,25,0.00,120.25,4837\n"
            "IPv4大包,IPv4,贵州,联通,x,x,OK,25,24,4,193,163->4837\n"
            "IPv4大包,IPv4,天津,电信,x,x,OK,25,25,0,171,Hidden\n"
            "IPv4大包,IPv4,湖南,联通,x,x,OK,25,0,100,0,4837\n"
            "IPv4大包,IPv4,浙江,电信,x,x,FAIL,0,0,100,NPING_ERROR,failed\n"
            "IPv4大包,IPv4,北京,移动,x,x,SKIP,0,0,-,-,Hidden\n")
        cells = {(r["province"], r["carrier"]): r for r in report["rows"]}
        self.assertEqual(len(cells), 93)
        self.assertEqual(cells["天津", "移动"], sample()["rows"][0])
        self.assertEqual(cells["贵州", "联通"]["route"], "163->4837")
        self.assertIsNone(cells["天津", "电信"]["route"])
        self.assertEqual(cells["湖南", "联通"]["loss_pct"], 100)
        self.assertIsNone(cells["湖南", "联通"]["rtt_ms"])
        for key, status in [(("浙江", "电信"), "failed"), (("北京", "移动"), "skipped"),
                            (("上海", "移动"), "skipped")]:
            self.assertEqual(cells[key]["status"], status)
            self.assertIsNone(cells[key]["loss_pct"])
        self.assertNotIn("192.0.2.1", json.dumps(report))

    def test_bad_csv_never_produces_a_success(self):
        for contents in ["", HEADER, HEADER + FIRST * 2, HEADER + FIRST.replace("CMIN2", "<script>"),
                         HEADER + FIRST.replace("天津", "不存在"), HEADER + FIRST.replace("90.00", "1"),
                         HEADER + FIRST.replace("OK", "SKIP"), HEADER + FIRST.replace("OK", "FAIL")]:
            with self.subTest(contents=contents), self.assertRaises(ValueError):
                self.csv(contents)

    def test_untrusted_report_boundary(self):
        report = sample()
        for changes in [dict(rows=None), dict(rows=[]), dict(rows=report["rows"] * 2),
                        dict(checked_at="2026-12-11"), dict(checked_at="2026-13-01T00:00:00Z"),
                        dict(addresses=["secret"])]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                tq.validate_report({**report, **changes})
        for changes in [dict(sent=True), dict(received=-1), dict(received=51),
                        dict(route="</style>"), dict(loss_pct=float("nan")), dict(rtt_ms=float("inf")),
                        dict(status="ok", extra="secret"), dict(loss_pct=None), dict(status="failed"),
                        dict(route="X" * 49), dict(carrier="other"), dict(province={})]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                tq.validate_report({**report, "rows": [{**report["rows"][0], **changes}]})

    def test_pin_mismatch_never_executes(self):
        work = self.root / "private"
        work.mkdir()
        def fake_download(args, **kwargs):
            self.assertEqual(args[-1], tq.CORE_URL)
            self.assertIn(tq.COMMIT, args[-1])
            (work / "download").write_bytes(b"untrusted")
        with patch.object(tq.subprocess, "run", side_effect=fake_download):
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                tq._prepare_core(self.root, work, {})
        self.assertFalse((self.root / ("tcpquality-" + tq.COMMIT + ".sh")).exists())
        self.assertFalse((work / "runTcpQuality-core.sh").exists())

    def test_pinned_run_uses_only_a_private_job_csv(self):
        pinned = b'local CSV="/tmp/zstatic_nping_123.csv"'
        cache = self.root / ("tcpquality-" + tq.COMMIT + ".sh")
        cache.write_bytes(pinned)
        old = self.root / "zstatic_nping_stale.csv"
        old.write_text("not a result")
        def fake_run(command, cwd, env, timeout):
            self.assertEqual(command[2:], ["--only-large", "-v4", "--no-rank-upload", "-c", "25", "-p", "8"])
            self.assertEqual(timeout, 1800)
            self.assertEqual(env["TMPDIR"], str(cwd))
            self.assertNotIn("SECRET", env)
            self.assertNotIn("GET_NODES_URL", env)
            self.assertIn(b'"$TMPDIR/zstatic_nping_', Path(command[1]).read_bytes())
            (cwd / "zstatic_nping_123.csv").write_text(HEADER + FIRST, encoding="utf-8-sig")
        with patch.dict(os.environ, {"SECRET": "key", "GET_NODES_URL": "malicious"}), \
                patch.object(tq, "available", return_value=True), \
                patch.object(tq, "CORE_SHA256", hashlib.sha256(pinned).hexdigest()), \
                patch.object(Path, "symlink_to"), patch.object(tq, "_run", side_effect=fake_run):
            result = tq.collect_report(self.root, "/private/nexttrace")
            self.assertEqual(len(result["rows"]), 93)
            self.assertEqual(set(self.root.iterdir()), {old, cache})
            cache.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                tq.collect_report(self.root, "/private/nexttrace")

    def test_worker_ignores_remote_args_and_retries_only_delivery(self):
        events, uploads, probes = [], [], []
        def request(config, suffix, payload):
            events.append(suffix)
            if suffix == "/poll":
                self.assertEqual(payload, {"capabilities": ["nodequality", "tcpquality"]})
                return {"job": dict(JOB, command="ignored", url="ignored", target="ignored")}
            if suffix == "/heartbeat":
                self.assertEqual(payload["direction"], "tcpquality")
                return {"status": "success"}
            self.assertEqual(suffix, "/tcpquality/report")
            uploads.append(payload)
            return None if len(uploads) == 1 else {"status": "success"}
        def collect(state, binary, *, timeout, progress_callback):
            probes.append((state, binary, timeout))
            progress_callback("collecting", 95)
            return sample()
        def once():
            return worker.run_once(self.root / "agent.json", "/nexttrace", self.root, requester=request,
                                   tcpquality_collector=collect)
        self.assertEqual(once(), "upload_pending")
        self.assertEqual(once(), "completed")
        self.assertEqual(once(), "already_completed")
        self.assertEqual(probes, [(self.root, "/nexttrace", 1800)])
        self.assertEqual(uploads[0], uploads[1])
        self.assertEqual(set(uploads[0]), {"job_id", "report"})
        self.assertNotIn("ignored", json.dumps(uploads))
        self.assertFalse((self.root / "pending.json").exists())

    def test_missing_dependencies_and_bad_measurement(self):
        failures = []
        def request(config, suffix, payload):
            if suffix == "/poll":
                if not enabled:
                    self.assertNotIn("tcpquality", payload["capabilities"])
                return {"job": JOB}
            self.assertEqual(suffix, "/job-result")
            failures.append(payload)
            return {"status": "success"}
        enabled = False
        with patch.object(tq, "available", return_value=False):
            self.assertEqual(worker.run_once(self.root / "config", "/missing", self.root, requester=request), "idle")
        enabled = True
        self.assertEqual(worker.run_once(self.root / "config", "/nexttrace", self.root, requester=request,
            tcpquality_collector=lambda *args, **kwargs: {"secret": "sensitive"}), "failed")
        self.assertEqual(failures[0]["direction"], "tcpquality")
        self.assertNotIn("sensitive", json.dumps(failures))


if __name__ == "__main__":
    unittest.main()
