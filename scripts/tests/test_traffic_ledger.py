from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from traffic_ledger import TrafficLedger, MAX_PROVIDER_AGE, MAX_SAMPLE_AGE, MAX_STATUS_REPORTS


NOW = 1_800_000_000
RESET = NOW + 86400
SAMPLE = dict(interface="ens3", rx_bytes=400_000, tx_bytes=600_000, measured_at=NOW)
PLAN = dict(used_bytes=800, limit_bytes=1000, next_reset=RESET, now=NOW)


class TrafficLedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "traffic.db"
        self.ledger = TrafficLedger(self.path)
        self.addCleanup(self.ledger.close)

    def sample(self, offset=0, rx=0, tx=0, interface="ens3"):
        data = dict(interface=interface, rx_bytes=SAMPLE["rx_bytes"] + rx,
                    tx_bytes=SAMPLE["tx_bytes"] + tx, measured_at=NOW + offset)
        self.ledger.record("node", data, NOW + offset)

    def report(self, at=NOW):
        return self.ledger.reports({"node"}, at)["node"]

    def test_unknown_does_not_mean_zero_or_unlimited_and_visibility_is_filtered(self):
        self.assertEqual(self.ledger.reports({"node"}, NOW), {})
        self.sample()
        self.assertEqual(self.report(), dict(source="vnstat", state="uncalibrated",
                                             measured_at=NOW, rx_bytes=400_000, tx_bytes=600_000))
        self.ledger.record_official("other", **PLAN)
        self.assertEqual(set(self.ledger.reports({"node"}, NOW)), {"node"})
        self.assertEqual(self.ledger.reports(set(), NOW), {})
        self.assertEqual(self.ledger.reports({"other"}, NOW)["other"]["state"], "verified")

    def test_direction_and_recalibration_never_use_preexisting_counters(self):
        self.sample()
        for i, (direction, delta) in enumerate((("up", 170), ("down", 130), ("sum", 300))):
            with self.subTest(direction=direction):
                self.ledger.calibrate("node", direction=direction, unit_base=1024,
                                      **dict(PLAN, now=NOW + i))
                self.assertEqual(self.report(NOW + i)["used_bytes"], 800)
                self.sample(i + 1, 130 * (i + 1), 170 * (i + 1))
                row = self.report(NOW + i + 1)
                self.assertEqual(row["state"], "estimated")
                self.assertEqual(row["used_bytes"], 800 + delta)
                self.assertEqual(row["unit_base"], 1024)
                self.assertEqual(row["next_reset"], RESET)
                self.assertEqual(row["limit_bytes"], 1000)
                self.assertEqual(row["direction"], direction)
                self.assertIs(row["monthly"], False)
                self.assertEqual(row["timezone"], "UTC")

    def test_calibration_settings_survive_restart_and_unusable_samples(self):
        self.sample()
        self.ledger.calibrate("node", direction="up", monthly=True, **PLAN)
        self.ledger.calibrate("node", direction="max", timezone="Asia/Shanghai", unit_base=1024, **PLAN)
        self.ledger.close()
        self.ledger = TrafficLedger(self.path)
        self.addCleanup(self.ledger.close)
        def check_settings(at, state):
            report = self.report(at)
            self.assertEqual(report["state"], state)
            self.assertIs(report["monthly"], False)
            self.assertEqual(report["direction"], "max")
            self.assertEqual(report["timezone"], "Asia/Shanghai")
            self.assertEqual(report["unit_base"], 1024)
            self.assertEqual(report["limit_bytes"], 1000)
            self.assertEqual(report["next_reset"], RESET)
            if state != "estimated":
                self.assertNotIn("used_bytes", report)
        check_settings(NOW, "estimated")
        check_settings(NOW + MAX_SAMPLE_AGE + 1, "stale")
        self.sample(MAX_SAMPLE_AGE + 2, interface="ens5")
        check_settings(NOW + MAX_SAMPLE_AGE + 2, "gap")

    def test_legacy_one_time_plan_does_not_invent_timezone_or_lose_usage(self):
        self.sample()
        self.ledger.calibrate("node", direction="down", **PLAN)
        self.ledger.record("monthly", SAMPLE, NOW)
        self.ledger.calibrate("monthly", direction="sum", monthly=True, timezone="Asia/Shanghai", **PLAN)
        # Recreate the previous schema, which only retained zones for monthly plans.
        self.ledger.db.execute("DROP TABLE one_time_plan")
        self.ledger.close()
        self.ledger = TrafficLedger(self.path)
        self.addCleanup(self.ledger.close)
        report = self.report()
        self.assertEqual(report["used_bytes"], 800)
        self.assertEqual(report["direction"], "down")
        self.assertIs(report["monthly"], False)
        self.assertNotIn("timezone", report)
        monthly = self.ledger.reports({"monthly"}, NOW)["monthly"]
        self.assertIs(monthly["monthly"], True)
        self.assertEqual(monthly["timezone"], "Asia/Shanghai")
        self.ledger.calibrate("node", direction="up", timezone="Asia/Shanghai", **PLAN)
        self.assertEqual(self.report()["timezone"], "Asia/Shanghai")

    def test_out_of_order_and_replayed_samples_survive_restart(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", **PLAN)
        self.sample(1, 12, 23)
        self.sample(1, 12, 23)
        self.ledger.record("node", SAMPLE, NOW + 2)
        with self.assertRaises(ValueError):
            self.sample(1, 0, 0)
        self.ledger.close()
        self.ledger = TrafficLedger(self.path)
        self.addCleanup(self.ledger.close)
        self.assertEqual(self.report(NOW + 3)["used_bytes"], 835)
        self.sample(4, 20, 25)
        self.assertEqual(self.report(NOW + 4)["used_bytes"], 845)

    def test_interface_change_or_drop_requires_new_calibration(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", **PLAN)
        self.sample(1, -10, 20)
        self.assertEqual(self.report(NOW + 1)["state"], "gap")
        self.sample(2, 500, 500)
        self.assertEqual(self.report(NOW + 2)["state"], "gap")
        self.assertNotIn("used_bytes", self.report(NOW + 2))
        self.ledger.calibrate("node", direction="up", **dict(PLAN, now=NOW + 2))
        self.assertEqual(self.report(NOW + 2)["used_bytes"], 800)
        self.sample(3, 501, 501, "ens5")
        self.assertEqual(self.report(NOW + 3)["state"], "gap")

    def test_missing_or_stale_sample_cannot_calibrate(self):
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="up", **PLAN)
        self.sample()
        self.ledger.calibrate("node", direction="up", **PLAN)
        later = NOW + MAX_SAMPLE_AGE + 1
        self.assertEqual(self.report(later)["state"], "stale")
        self.assertNotIn("used_bytes", self.report(later))
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="up", **dict(PLAN, now=later))
        self.sample(MAX_SAMPLE_AGE + 2, tx=10)
        self.assertEqual(self.report(later + 1)["used_bytes"], 810)

    def test_period_boundary_never_invents_zero_or_reuses_old_measurement(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", **PLAN)
        self.sample(86399, 100, 200)
        self.assertEqual(self.report(RESET)["state"], "expired")
        self.assertNotIn("used_bytes", self.report(RESET))
        new = dict(PLAN, now=RESET, next_reset=RESET + 10000, used_bytes=0)
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="sum", **new)
        self.sample(86400, 110, 220)
        self.assertEqual(self.report(RESET)["state"], "expired")
        self.ledger.calibrate("node", direction="sum", **new)
        self.assertEqual(self.report(RESET)["used_bytes"], 0)

    def test_provider_takes_precedence_even_if_a_worker_is_newer(self):
        self.sample()
        self.ledger.calibrate("node", direction="up", **PLAN)
        self.ledger.record_official("node", **dict(PLAN, used_bytes=1_101))
        self.ledger.record_official("node", **dict(PLAN, now=NOW - 1))
        self.sample(1, tx=10)
        self.assertEqual(self.report(NOW + 1), dict(source="provider", state="verified",
                                                    measured_at=NOW, used_bytes=1_101,
                                                    limit_bytes=1000, unit_base=1000, next_reset=RESET))
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="down", **dict(PLAN, now=NOW + 1))
        later = NOW + MAX_PROVIDER_AGE + 1
        self.sample(MAX_PROVIDER_AGE + 1, tx=88)
        self.assertEqual(self.report(later), dict(source="provider", state="stale", measured_at=NOW))
        self.assertEqual(self.report(RESET)["state"], "expired")

    def test_explicit_unlimited_does_not_invent_usage(self):
        self.ledger.record_official("node", used_bytes=None, limit_bytes=None, next_reset=None, now=NOW)
        self.assertEqual(self.report(), dict(source="provider", state="unlimited", measured_at=NOW,
                                             unit_base=1000))
        self.ledger.record_official("node", used_bytes=75, limit_bytes=None, next_reset=None, now=NOW + 1)
        self.assertEqual(self.report(NOW + 1)["used_bytes"], 75)

    def test_invalid_worker_fields_do_not_change_the_counter(self):
        for bad in (dict(token="not-accepted"), dict(uuid="other"), dict(limit_bytes=None),
                    dict(rx_bytes=True), dict(tx_bytes=2 ** 63), dict(rx_bytes=-1),
                    dict(tx_bytes=1.5), dict(measured_at=NOW + 600), dict(interface="lo"),
                    dict(interface="eth0/../ens3"), dict(interface=None)):
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                self.ledger.record("node", dict(SAMPLE, **bad), NOW)
        self.assertEqual(self.ledger.reports({"node"}, NOW), {})

    def test_invalid_plans_are_rejected_and_previous_estimate_is_kept(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", **PLAN)
        for bad in (dict(used_bytes=-1), dict(used_bytes=None), dict(next_reset=NOW),
                    dict(next_reset=None), dict(limit_bytes=0), dict(unit_base=1000.0)):
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                self.ledger.calibrate("node", direction="sum", **dict(PLAN, **bad))
            with self.subTest(fields=bad), self.assertRaises(ValueError):
                self.ledger.record_official("node", **dict(PLAN, **bad))
        self.assertEqual(self.report()["used_bytes"], 800)

    def test_concurrent_updates_have_one_monotonic_result(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", **PLAN)
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda i: self.sample(i, i, i), range(1, 51)))
        self.assertEqual(self.report(NOW + 50)["used_bytes"], 900)

    def test_manual_is_a_dated_snapshot_until_explicit_calibration(self):
        self.ledger.record_manual("node", **PLAN)
        self.assertEqual(self.report(), dict(source="manual", state="uncalibrated", measured_at=NOW,
                                             used_bytes=800, limit_bytes=1000, unit_base=1000, next_reset=RESET))
        self.sample(30)
        self.sample(60, 10000, 10000)
        self.assertEqual(self.report(NOW + 60)["worker_at"], NOW + 60)
        self.assertEqual(self.report(NOW + 60)["used_bytes"], 800)
        self.assertEqual(self.report(NOW + 60)["measured_at"], NOW)
        self.assertEqual(self.report(RESET)["state"], "expired")
        self.assertNotIn("used_bytes", self.report(RESET))
        self.ledger.calibrate("node", direction="max", **dict(PLAN, now=NOW + 60))
        self.sample(90, 10080, 10010)
        self.assertEqual(self.report(NOW + 90)["used_bytes"], 880)
        self.sample(120, 10100, 10150)
        self.assertEqual(self.report(NOW + 120)["used_bytes"], 950)
        self.assertEqual(self.report(NOW + 120)["source"], "vnstat")

    def test_manual_unlimited_persists_and_worker_or_calibration_cannot_replace_it(self):
        self.ledger.record_manual("node", used_bytes=None, limit_bytes=None, next_reset=None, now=NOW)
        self.sample()
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="sum", **PLAN)
        with self.assertRaises(ValueError):
            self.ledger.record_manual("node", **dict(PLAN, limit_bytes=None))
        self.assertEqual(self.report(RESET + 1)["state"], "unlimited")
        self.assertNotIn("used_bytes", self.report(RESET + 1))
        self.ledger.record_official("node", **PLAN)
        self.assertEqual(self.report()["state"], "verified")

    def test_one_time_manual_unlimited_entry_cannot_be_replaced_or_repeated(self):
        self.ledger.set_manual_unlimited_once("node", now=NOW)
        self.assertEqual(self.report(), {"source": "manual", "state": "unlimited",
                                         "measured_at": NOW, "unit_base": 1000})
        with self.assertRaises(ValueError):
            self.ledger.set_manual_unlimited_once("node", now=NOW + 1)
        self.sample(1)
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="sum", **dict(PLAN, now=NOW + 1))
        self.assertEqual(self.report(NOW + 1)["measured_at"], NOW)

    def test_reports_have_a_deterministic_node_limit(self):
        for index in range(MAX_STATUS_REPORTS + 3):
            identifier = f"node-{index:03d}"
            self.ledger.record(identifier, dict(SAMPLE), NOW)
        result = self.ledger.reports({f"node-{index:03d}" for index in range(MAX_STATUS_REPORTS + 3)}, NOW)
        self.assertEqual(len(result), MAX_STATUS_REPORTS)
        self.assertEqual(set(result), {f"node-{index:03d}" for index in range(MAX_STATUS_REPORTS)})

    def test_manual_without_confirmed_reset_remains_dated_and_does_not_roll(self):
        self.ledger.record_manual("node", **dict(PLAN, next_reset=None))
        self.assertNotIn("next_reset", self.report())
        self.assertEqual(self.report(RESET)["state"], "uncalibrated")
        self.assertEqual(self.ledger.reports({"other"}, NOW), {})

    def test_monthly_uses_original_day_after_short_month_and_interpolates(self):
        def epoch(text):
            return int(datetime.fromisoformat(text + "T03:55:00+08:00").timestamp())

        jan, feb, mar = [epoch(day) for day in ("2027-01-31", "2027-02-28", "2027-03-31")]
        self.sample(jan - NOW - 60)
        self.ledger.calibrate("node", direction="sum", monthly=True, timezone="Asia/Shanghai",
                              **dict(PLAN, next_reset=jan, now=jan - 60))
        self.sample(jan - NOW + 30, 300, 120)
        self.assertEqual(self.report(jan + 30)["used_bytes"], 140)
        self.assertEqual(self.report(jan + 30)["next_reset"], feb)
        self.sample(feb - NOW - 100, 450, 200)
        self.sample(feb - NOW, 500, 400)
        self.assertEqual(self.report(feb)["used_bytes"], 0)
        self.assertEqual(self.report(feb)["next_reset"], mar)
        self.sample(feb - NOW + 60, 550, 560)
        self.assertEqual(self.report(feb + 60)["used_bytes"], 210)

    def test_monthly_coverage_gap_rejects_estimate_until_recalibration(self):
        self.sample()
        self.ledger.calibrate("node", direction="sum", monthly=True, **PLAN)
        self.sample(86400 - 600, 40, 50)
        self.sample(86400 + 301, 80, 100)
        self.assertEqual(self.report(RESET + 301)["state"], "gap")
        self.sample(86400 + 360, 90, 130)
        self.assertNotIn("used_bytes", self.report(RESET + 360))
        self.ledger.calibrate("node", direction="up", monthly=False,
                              **dict(PLAN, now=RESET + 360, next_reset=RESET + 400, used_bytes=12))
        self.sample(86400 + 480, 91, 150)
        self.assertEqual(self.report(RESET + 480)["state"], "expired")
        self.assertIs(self.report(RESET + 480)["monthly"], False)
        self.assertNotIn("next_reset", self.report(RESET + 480))

    def test_monthly_recalibration_retains_original_day_unless_schedule_changes(self):
        def epoch(text):
            return int(datetime.fromisoformat(text + "T03:55:00+08:00").timestamp())

        jan, feb, mar = [epoch(day) for day in ("2027-01-31", "2027-02-28", "2027-03-31")]
        for uuid, reset, following in (("unchanged", feb, mar),
                                       ("changed", epoch("2027-02-25"), epoch("2027-03-25"))):
            with self.subTest(uuid=uuid):
                def sample(at):
                    self.ledger.record(uuid, dict(SAMPLE, measured_at=at), at)
                sample(jan - 60)
                self.ledger.calibrate(uuid, direction="sum", monthly=True, timezone="Asia/Shanghai",
                                      **dict(PLAN, next_reset=jan, now=jan - 60))
                sample(jan + 30)
                self.assertEqual(self.ledger.reports({uuid}, jan + 30)[uuid]["next_reset"], feb)
                self.ledger.calibrate(uuid, direction="down", monthly=True, timezone="Asia/Shanghai",
                                      **dict(PLAN, next_reset=reset, now=jan + 30, used_bytes=12))
                sample(reset - 30)
                sample(reset + 30)
                report = self.ledger.reports({uuid}, reset + 30)[uuid]
                self.assertEqual(report["next_reset"], following)
                self.assertEqual(report["direction"], "down")
                self.assertIs(report["monthly"], True)
                self.assertEqual(report["timezone"], "Asia/Shanghai")

    def test_monthly_invalid_timezone_does_not_change_manual_data(self):
        self.sample()
        self.ledger.record_manual("node", **PLAN)
        with self.assertRaises(ValueError):
            self.ledger.calibrate("node", direction="sum", monthly=True, timezone="Invalid/Timezone", **PLAN)
        self.assertEqual(self.report()["source"], "manual")
