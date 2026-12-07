import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest


MODULE_PATH = Path(__file__).resolve().parents[1] / "detect_routes.py"
SPEC = importlib.util.spec_from_file_location("detect_routes", MODULE_PATH)
routes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(routes)


def hop(ip, asn=None, *, success=True, geo_ip=None):
    return {"Success": success, "Address": {"IP": ip, "Zone": ""},
            "Geo": {"ip": geo_ip or ip, "asnumber": asn} if asn is not None else None}


def result(*hops, stop_reason="destination_reached"):
    return json.dumps({"Hops": [[item] for item in hops],
                       "StopReason": {"hop": len(hops), "reason": stop_reason}})


class RouteDetectionTests(unittest.TestCase):
    def test_observed_cn2_keeps_domestic_163_and_does_not_choose_gt_or_gia(self):
        report = routes.parse_trace(result(hop("59.43.1.1", "4809"),
                                           hop("202.96.134.133", "4134")), "电信", "202.96.134.133")
        self.assertEqual(report["label"], "AS4809 · 中国电信 · CN2（GT / GIA） + AS4134 · 中国电信 · ChinaNet（163 骨干网）")
        self.assertEqual(report["evidence"], ["AS4809", "AS4134"])
        self.assertTrue(report["reached_target"])

    def test_special_backbone_can_carry_traffic_to_another_carrier(self):
        report = routes.parse_trace(result(hop("8.8.8.8", "4809")), "联通", "210.21.196.6")
        self.assertEqual(report["label"], "AS4809 · 中国电信 · CN2（GT / GIA）")
        self.assertEqual(report["evidence"], ["AS4809"])
        self.assertFalse(report["reached_target"])

    def test_telecom_tail_does_not_hide_observed_unicom_9929_transit(self):
        # Synthetic hop addresses, with the measured ASN sequence as a regression.
        raw = result(hop("8.8.8.8", "1054"), hop("1.1.1.1", "10099"),
                     hop("9.9.9.9", "9929"), hop("202.96.134.133", "4134"))
        report = routes.parse_trace(raw, "电信", "202.96.134.133")
        self.assertEqual(report["label"], "AS10099 · 中国联通 · CUG + AS9929 · 中国联通 · CUII（A 网） + AS4134 · 中国电信 · ChinaNet（163 骨干网）")
        self.assertEqual(report["evidence"], ["AS1054", "AS10099", "AS9929", "AS4134"])
        self.assertTrue(report["reached_target"])

    def test_unicom_and_mobile_domestic_tails_keep_visible_special_backbone(self):
        for carrier, target, asns, label in [
            ("联通", "210.21.196.6", ["1054", "10099", "9929", "4837", "17623"],
             "AS10099 · 中国联通 · CUG + AS9929 · 中国联通 · CUII（A 网） + AS4837 · 中国联通 · China169（骨干网）"),
            ("移动", "211.136.192.6", ["1054", "58807", "9808", "56040"],
             "AS58807 · 中国移动 · CMIN2 / CMI2"),
        ]:
            probes = [hop(f"8.8.8.{index + 1}", asn) for index, asn in enumerate(asns[:-1])]
            probes.append(hop(target, asns[-1]))
            with self.subTest(carrier=carrier):
                report = routes.parse_trace(result(*probes), carrier, target)
                self.assertEqual(report["label"], label)
                self.assertTrue(report["reached_target"])

    def test_multiple_special_backbones_preserve_path_order_without_choosing_a_tier(self):
        raw = result(hop("8.8.8.8", "9929"), hop("1.1.1.1", "4809"),
                     hop("202.96.134.133", "4134"))
        report = routes.parse_trace(raw, "电信", "202.96.134.133")
        self.assertEqual(report["label"], "AS9929 · 中国联通 · CUII（A 网） + AS4809 · 中国电信 · CN2（GT / GIA） + AS4134 · 中国电信 · ChinaNet（163 骨干网）")

    def test_cross_carrier_cmi_is_visible_and_cmin2_does_not_hide_cmi_segment(self):
        raw = result(hop("8.8.8.8", "58807"), hop("1.1.1.1", "58453"),
                     hop("202.96.134.133", "4134"))
        report = routes.parse_trace(raw, "电信", "202.96.134.133")
        self.assertEqual(report["label"], "AS58807 · 中国移动 · CMIN2 / CMI2 + AS58453 · 中国移动 · CMI + AS4134 · 中国电信 · ChinaNet（163 骨干网）")
        self.assertTrue(report["reached_target"])

    def test_ordinary_cross_carrier_backbones_are_all_kept(self):
        raw = result(hop("8.8.8.8", "4134"), hop("210.21.196.6", "4837"))
        report = routes.parse_trace(raw, "联通", "210.21.196.6")
        self.assertEqual(report["label"], "AS4134 · 中国电信 · ChinaNet（163 骨干网） + AS4837 · 中国联通 · China169（骨干网）")
        cross_carrier = routes.parse_trace(result(hop("8.8.8.8", "4134")), "联通", "210.21.196.6")
        self.assertEqual(cross_carrier["label"], "AS4134 · 中国电信 · ChinaNet（163 骨干网）")

    def test_unreachable_destination_can_still_have_observed_backbone(self):
        report = routes.parse_trace(result(hop("8.8.8.8", "AS9929"), stop_reason="max_hops"),
                                    "联通", "210.21.196.6")
        self.assertEqual(report["label"], "AS9929 · 中国联通 · CUII（A 网）")
        self.assertFalse(report["reached_target"])

    def test_stop_reason_or_success_exit_does_not_prove_destination_reached(self):
        report = routes.parse_trace(result(hop("8.8.8.8", "58453")), "移动", "211.136.192.6")
        self.assertEqual(report["label"], "AS58453 · 中国移动 · CMI")
        self.assertFalse(report["reached_target"])

    def test_failed_private_wrong_family_and_mismatched_annotations_are_ignored(self):
        raw = result(hop("59.43.1.1", "4809", success=False),
                     hop("192.168.1.1", "4809"), hop("2001:4860:4860::8888", "4809"),
                     hop("8.8.8.8", "4809", geo_ip="1.1.1.1"))
        report = routes.parse_trace(raw, "电信", "202.96.134.133")
        self.assertEqual(report["label"], "")
        self.assertEqual(report["evidence"], [])
        self.assertFalse(report["reached_target"])

    def test_no_asn_and_bad_json_never_create_a_marketing_label(self):
        for raw in ["", "<html>rate limit</html>", '{"Hops": [', "[]", '{"Hops": {}}',
                    result(hop("202.96.134.133")),
                    result(hop("59.43.1.1", "CN2 GIA AS4809"))]:
            with self.subTest(raw=raw):
                report = routes.parse_trace(raw, "电信", "202.96.134.133")
                self.assertEqual(report["label"], "")

    def test_timeout_uses_only_complete_json_and_preserves_raw_output(self):
        raw = result(hop("8.8.8.8", "58807"), stop_reason="max_hops")

        def timeout_with_json(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], output=raw.encode(), stderr=b"partial")

        report, output, diagnostics = routes.collect_target("nexttrace", "移动", "211.136.192.6",
                                                           runner=timeout_with_json)
        self.assertEqual(report["label"], "AS58807 · 中国移动 · CMIN2 / CMI2")
        self.assertFalse(report["reached_target"])
        self.assertEqual(output, raw)
        self.assertIn("timed out", diagnostics)

        def timeout_truncated(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], output=b'{"Hops": [')

        report, _, _ = routes.collect_target("nexttrace", "移动", "211.136.192.6", runner=timeout_truncated)
        self.assertEqual(report["label"], "")

    def test_invocation_is_bounded_traditional_ipv4_and_not_shell_text(self):
        command = routes.trace_command("/opt/nexttrace", "202.96.134.133")
        self.assertEqual(command[0], "/opt/nexttrace")
        self.assertIn("--traceroute", command)
        self.assertIn("--ipv4", command)
        self.assertEqual(command[-1], "202.96.134.133")
        self.assertIn("--max-attempts", command)
        self.assertIn("--max-hops", command)

    def test_upload_uses_node_token_in_stdin_and_panel_single_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            config.write_text(json.dumps({"endpoint": "https://monitor.example.test", "token": "node-secret"}),
                              encoding="utf-8")
            calls = []

            def capture(command, **kwargs):
                calls.append((command, kwargs))
                return subprocess.CompletedProcess(command, 0,
                    '{"status":"success"}\n200', "")

            self.assertTrue(routes.upload_report({"schema": 1}, config, "我的备注", runner=capture))
            command, kwargs = calls[0]
            self.assertNotIn("node-secret", " ".join(command))
            self.assertNotIn("--location", command)
            self.assertNotIn("--insecure", command)
            self.assertEqual(command[-1], "https://monitor.example.test/api/yunshao/routes")
            body = json.loads(kwargs["input"])
            self.assertEqual(body["token"], "node-secret")
            self.assertEqual(body["report"], {"schema": 1})
            self.assertEqual(set(body), {"token", "report"})
            self.assertNotIn("我的备注", kwargs["input"])

    def test_redirect_and_rpc_error_are_upload_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            config.write_text(json.dumps({"endpoint": "https://monitor.example.test", "token": "node-secret"}),
                              encoding="utf-8")
            for response in ["<html>redirect</html>\n302",
                             '{"jsonrpc":"2.0","id":"yunshao-route","error":{"code":-1}}\n200',
                             '{"status":"success","error":"denied"}\n200',
                             '{"jsonrpc":"2.0","id":"yunshao-route","result":null}\n200']:
                with self.subTest(response=response):
                    calls = []
                    def fail(command, **kwargs):
                        calls.append(command)
                        return subprocess.CompletedProcess(command, 0, response, "")
                    self.assertFalse(routes.upload_report({"schema": 1}, config, runner=fail))
                    self.assertEqual(len(calls), 2)
                    self.assertTrue(all(command[-1].endswith("/api/yunshao/routes") for command in calls))

    def test_agent_endpoint_rejects_embedded_secrets_and_malformed_ports(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            for endpoint in ["https://user:pass@example.test", "https://example.test?token=secret",
                             "file:///tmp/target", "https://example.test:wrong"]:
                config.write_text(json.dumps({"endpoint": endpoint, "token": "node-secret"}), encoding="utf-8")
                with self.subTest(endpoint=endpoint):
                    with self.assertRaises(ValueError):
                        routes.agent_endpoint_and_token(config)

    def test_catalog_has_requested_eight_families_and_network_levels(self):
        expected = {
            "AS58807": ("中国移动", "CMIN2 / CMI2", "精品"),
            "AS58453": ("中国移动", "CMI", "普通"),
            "AS4809": ("中国电信", "CN2（GT / GIA）", "精品"),
            "AS36678": ("中国电信", "CTGNet / CTG", "精品"),
            "AS4134": ("中国电信", "ChinaNet（163 骨干网）", "普通"),
            "AS9929": ("中国联通", "CUII（A 网）", "精品"),
            "AS10099": ("中国联通", "CUG", "精品"),
            "AS4837": ("中国联通", "China169（骨干网）", "普通"),
        }
        probes = [hop(f"8.8.8.{index + 1}", asn) for index, asn in enumerate(expected)]
        parsed = routes.parse_trace(result(*probes), "阿里云杭州", "1.1.1.1")
        lines = routes.observed_lines(parsed["evidence"])
        self.assertEqual([line["asn"] for line in lines], list(expected))
        self.assertEqual({line["asn"]: (line["carrier"], line["name"], line["level"])
                          for line in lines}, expected)

    def test_evidence_keeps_nonadjacent_repeated_asn_and_does_not_guess_from_names(self):
        parsed = routes.parse_trace(result(hop("8.8.8.8", "AS36678"),
                                           hop("1.1.1.1", "4809"),
                                           hop("9.9.9.9", "36678")), "电信", "202.96.134.133")
        self.assertEqual(parsed["evidence"], ["AS36678", "AS4809", "AS36678"])
        self.assertEqual(parsed["label"], "AS36678 · 中国电信 · CTGNet / CTG + AS4809 · 中国电信 · CN2（GT / GIA） + AS36678 · 中国电信 · CTGNet / CTG")
        self.assertEqual(routes.observed_lines(["CN2 GIA", "China Telecom", "AS4809 premium", "AS12345"]), [])

    def saved_report(self, *, forward=False):
        return {"schema": 1, "checked_at": "2026-12-07T04:00:00Z",
                "direction": "中国大陆 → VPS" if forward else "VPS → 中国大陆（回程）",
                "ip_version": "IPv4", "paths": [
                    {"carrier": "阿里云杭州" if forward else "电信", "label": "old ignored label",
                     "evidence": ["AS10099", "AS9929", "AS4134"], "target": "8.8.8.8",
                     "reached_target": False, "source": "国内面板·阿里云杭州" if forward else "VPS"}]}

    def test_web_render_shows_asn_names_levels_and_reachability(self):
        rendered = routes.render_measurement(self.saved_report(), "回程线路")
        self.assertIn("AS10099", rendered)
        self.assertIn("CUG", rendered)
        self.assertIn("CUII（A 网）", rendered)
        self.assertIn("ChinaNet（163 骨干网）", rendered)
        self.assertIn("精品", rendered)
        self.assertIn("普通", rendered)
        self.assertIn("未确认到达目标", rendered)
        self.assertIn("2026-12-07 12:00:00（北京时间）", rendered)
        self.assertNotIn("old ignored label", rendered)

    def test_legacy_report_migrates_and_keeps_other_notes(self):
        report = self.saved_report()
        legacy = ("我的备注\n<details><summary>云哨线路检测</summary>\n\n[yunshao-route-v1]\n"
                  + json.dumps(report) + "\n[/yunshao-route-v1]\n\n</details>\n其他备注")
        updated = routes.replace_measurement(legacy, report)
        self.assertTrue(updated.startswith("我的备注\n"))
        self.assertTrue(updated.endswith("\n其他备注"))
        self.assertEqual(updated.count("[yunshao-route-v1]"), 1)
        self.assertNotIn("<summary>云哨线路检测</summary>", updated)
        self.assertIn("去程线路", updated)
        self.assertIn("线路未检测", updated)
        self.assertEqual(routes.extract_measurement(updated), report)

    def test_independent_directions_survive_repeated_alternating_updates(self):
        returned, forwarded = self.saved_report(), self.saved_report(forward=True)
        text = routes.replace_measurement("自己的备注", returned)
        for index in range(3):
            forwarded["checked_at"] = f"2026-12-07T04:0{index}:00Z"
            text = routes.replace_measurement(text, forwarded, forward=True)
            self.assertEqual(routes.extract_measurement(text), returned)
            self.assertEqual(routes.extract_measurement(text, forward=True), forwarded)
            returned["checked_at"] = f"2026-12-07T05:0{index}:00Z"
            text = routes.replace_measurement(text, returned)
            self.assertEqual(routes.extract_measurement(text, forward=True), forwarded)
        self.assertTrue(text.startswith("自己的备注"))
        self.assertEqual(text.count("[yunshao-route-v1]"), 1)
        self.assertEqual(text.count("[yunshao-forward-v1]"), 1)
        self.assertLess(text.index("去程线路"), text.index("回程线路"))

    def test_forward_first_adds_a_return_placeholder_without_copying_forward_data(self):
        forwarded = self.saved_report(forward=True)
        text = routes.replace_measurement("", forwarded, forward=True)
        self.assertEqual(routes.extract_measurement(text, forward=True), forwarded)
        self.assertIsNone(routes.extract_measurement(text))
        self.assertIn("回程线路", text)
        self.assertIn("线路未检测", text)

    def test_malformed_opposite_report_is_preserved_while_this_direction_updates(self):
        malformed = "[yunshao-forward-v1]{broken}[/yunshao-forward-v1]"
        text = routes.replace_measurement("自己的备注\n" + malformed, self.saved_report())
        self.assertIn(malformed, text)
        self.assertIsNone(routes.extract_measurement(text, forward=True))
        self.assertEqual(routes.extract_measurement(text), self.saved_report())
        with self.assertRaises(ValueError):
            routes.replace_measurement("[yunshao-route-v1]{truncated", self.saved_report())

    def test_report_metadata_is_escaped_and_machine_payload_cannot_end_the_block(self):
        report = self.saved_report()
        report["paths"][0]["carrier"] = "<script>alert(1)</script>|**fake**"
        report["paths"][0]["source"] = "</details>```[/yunshao-route-v1]"
        text = routes.replace_measurement("", report)
        self.assertNotIn("<script>", text)
        self.assertNotIn("</details>```", text)
        self.assertIn("&#124;", text)
        self.assertEqual(routes.extract_measurement(text), report)

    def test_unknown_evidence_never_reuses_a_marketing_label_for_the_web(self):
        report = self.saved_report()
        report["paths"][0]["evidence"] = ["AS12345"]
        report["paths"][0]["label"] = "CN2 GIA"
        rendered = routes.render_measurement(report, "线路")
        self.assertIn("无法判断", rendered)
        self.assertIn("AS12345", rendered)
        self.assertNotIn("CN2 GIA", rendered)

    def test_remark_size_limit_is_enforced_before_upload(self):
        with self.assertRaises(ValueError):
            routes.replace_measurement("备" * 88000, self.saved_report())

    def test_complete_hops_preserve_rtt_nanoseconds_metadata_and_timeouts(self):
        first = hop("129.250.1.1", "2914")
        first.update({"TTL": 1, "RTT": 15560000, "Hostname": "router.ntt.net"})
        first["Geo"].update({"country": "美国", "prov": "加利福尼亚", "city": "圣何塞",
                             "owner": "NTT", "domain": "ntt.net"})
        private = hop("10.0.0.1", "4809")
        last = hop("219.141.140.10", "4134")
        last.update({"TTL": 4, "RTT": 158000000})
        raw = json.dumps({"Hops": [[first, dict(first)], [private],
                                   [{"Success": False, "TTL": 3}], [last]]})
        parsed = routes.parse_trace(raw, "电信", "219.141.140.10")
        self.assertEqual(len(parsed["hops"]), 5)
        self.assertEqual(parsed["hops"][0]["rtt_ms"], 15.56)
        self.assertEqual(parsed["hops"][0]["organization"], "NTT")
        self.assertEqual(parsed["hops"][0]["location"], "美国 加利福尼亚 圣何塞")
        self.assertEqual(parsed["hops"][0]["hostname"], "router.ntt.net")
        self.assertEqual(parsed["hops"][2]["ip"], "10.0.0.1")
        self.assertIsNone(parsed["hops"][2]["asn"])
        self.assertFalse(parsed["hops"][3]["success"])
        self.assertEqual(parsed["hops"][3]["ttl"], 3)
        self.assertEqual(parsed["evidence"], ["AS2914", "AS4134"])
        self.assertTrue(parsed["reached_target"])

    def test_mismatched_geo_and_nonfinite_rtt_are_not_used(self):
        sample = hop("8.8.8.8", "4809", geo_ip="1.1.1.1")
        sample["Geo"].update({"owner": "fake", "country": "fake"})
        sample["RTT"] = float("inf")
        parsed = routes.parse_trace(result(sample), "电信", "219.141.140.10")
        measured = parsed["hops"][0]
        self.assertTrue(measured["success"])
        self.assertIsNone(measured["asn"])
        self.assertIsNone(measured["rtt_ms"])
        self.assertEqual(measured["organization"], "")
        self.assertEqual(measured["location"], "")

    def test_collect_report_has_fixed_beijing_targets_and_upload_job_id(self):
        commands = []
        def capture(command, **kwargs):
            commands.append(command)
            return subprocess.CompletedProcess(command, 0, result(hop(command[-1], "4134")), "")
        report = routes.collect_report("/nexttrace", runner=capture)
        self.assertEqual([command[-1] for command in commands],
                         ["219.141.140.10", "202.106.195.68", "221.179.155.161"])
        self.assertEqual(report["schema"], 1)
        self.assertTrue(all(path["reached_target"] for path in report["paths"]))
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "agent.json"
            config.write_text(json.dumps({"endpoint": "https://monitor.example.test", "token": "node-secret"}))
            submitted = []
            def upload(command, **kwargs):
                submitted.append(json.loads(kwargs["input"]))
                return subprocess.CompletedProcess(command, 0, '{"status":"success"}\n200', "")
            self.assertTrue(routes.upload_report(report, config, runner=upload, job_id="test-job"))
            self.assertEqual(submitted[0]["job_id"], "test-job")

    def test_reversed_incomplete_or_duplicate_managed_markers_are_not_a_successful_update(self):
        for forward in (False, True):
            start, end = routes.display_markers(forward)
            opening, closing = routes.route_markers(forward)
            for damaged in (end + "\n用户备注\n" + start + "truncated",
                            closing + "\n用户备注\n" + opening + "truncated",
                            start + "unclosed", end + "orphaned",
                            closing + "orphaned", opening + "unclosed",
                            start + "one" + end + start + "two" + end,
                            opening + "{}" + closing + opening + "{}" + closing):
                with self.subTest(forward=forward, damaged=damaged):
                    with self.assertRaises(ValueError):
                        routes.replace_measurement(damaged, self.saved_report(forward=forward),
                                                   forward=forward)


if __name__ == "__main__":
    unittest.main()
