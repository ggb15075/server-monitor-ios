import XCTest
@testable import ServerMonitor

final class TrafficReportTests: XCTestCase {
    func testCalibrationKeepsExactUnitAndZeroButRejectsBadValues() {
        XCTAssertEqual(TrafficCalibration.bytes("0", base: 1024), 0)
        XCTAssertEqual(TrafficCalibration.bytes("0,5", base: 1024), 536870912)
        XCTAssertEqual(TrafficCalibration.bytes("93.97", base: 1000), 93970000000)
        for input in ["-1","", "1e30", "nan", "0.1.1"] {
            XCTAssertNil(TrafficCalibration.bytes(input, base: 1000))
        }
    }
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let node = ServerNode(id: "n-1", name: "Node", trafficLimitBytes: 400 * 1_073_741_824,
                                  trafficUsedBytes: 42.32 * 1_073_741_824)

    private func status(_ raw: String) throws -> RouteStatusResponse {
        try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: Data(raw.utf8))
    }

    func testRecalibrationKeepsSavedPlanAndCustomTimezone() throws {
        let response = try status(#"""
        {"status":"success","can_run":true,"jobs":[],"traffic_reports":{
          "n-1":{"source":"vnstat","state":"estimated","measured_at":1799999990,
                 "limit_bytes":400000000000,"used_bytes":10,"unit_base":1000,
                 "next_reset":1800003600,"direction":"down","monthly":true,"timezone":"Europe/Paris"}
        }}
        """#)
        let report = try XCTUnwrap(response.trafficReports?.values?[node.id])
        var form = TrafficCalibrationForm(node: node, report: report, now: now)
        XCTAssertTrue(form.zones.contains("Europe/Paris"))
        XCTAssertEqual(form.quota, "400")
        form.amount = "0"
        let params = try XCTUnwrap(form.calibration(at: now)).parameters(nodeID: node.id)
        XCTAssertEqual(params["direction"] as? String, "down")
        XCTAssertEqual(params["timezone"] as? String, "Europe/Paris")
        XCTAssertEqual(params["monthly"] as? Bool, true)
        XCTAssertEqual(params["next_reset"] as? Int, 1_800_003_600)
        XCTAssertEqual(params["limit_bytes"] as? Int64, 400_000_000_000)
        XCTAssertNil(form.calibration(at: now.addingTimeInterval(3600)))
    }

    func testNewOrExpiredPlanNeedsAnExplicitFutureReset() throws {
        var report = TrafficReport(source: .vnstat, state: .uncalibrated, measuredAt: 1_799_999_990)
        report.timezone = ""
        for stamp in [nil, 1_800_000_000, 1_799_999_990, Int.max] as [Int?] {
            report.nextReset = stamp
            var form = TrafficCalibrationForm(node: node, report: report, now: now)
            XCTAssertNil(form.reset)
            XCTAssertEqual(form.zone, TimeZone.current.identifier)
            XCTAssertFalse(form.monthly)
            XCTAssertEqual(form.direction, node.trafficLimitType)
            form.amount = "25.4"
            XCTAssertNil(form.calibration(at: now))
            form.reset = now.addingTimeInterval(371 * 86400)
            XCTAssertNil(form.calibration(at: now))
            form.reset = now.addingTimeInterval(24 * 3600)
            XCTAssertNotNil(form.calibration(at: now))
        }
    }

    func testInvalidManualUnlimitedCannotBypassDisplayValidation() throws {
        let reports = [
            TrafficReport(source: .manual, state: .unlimited, measuredAt: 0),
            TrafficReport(source: .manual, state: .unlimited, measuredAt: 1_800_000_121),
            TrafficReport(source: .manual, state: .unlimited, measuredAt: 1_799_999_990, limitBytes: 400),
            TrafficReport(source: .manual, state: .unlimited, measuredAt: 1_799_999_990, usedBytes: 100),
            TrafficReport(source: .manual, state: .unlimited, measuredAt: 1_799_999_990, nextReset: 1_800_003_600)
        ]
        for report in reports {
            let summary = try XCTUnwrap(TrafficSummary(node: node, report: report, now: now))
            XCTAssertTrue(summary.warning)
            XCTAssertNotEqual(summary.title, "累计流量")
            XCTAssertEqual(summary.value, "用量暂不可用")
        }
        let invalid = TrafficReport(source: .vnstat, state: .uncalibrated, measuredAt: Int.min)
        XCTAssertNil(invalid.sampleAt)
    }

    func testOldHubLabelsAgentTotalsAndFormatsBinaryGiB() throws {
        let decoded = try status(#"{"status":"success","can_run":false,"jobs":[]}"#)
        XCTAssertNil(decoded.trafficReports)
        XCTAssertNil(decoded.trafficReportsTruncated)
        let display = try XCTUnwrap(TrafficSummary(node: node, report: nil))
        XCTAssertEqual(display.title, "流量配额 · 探针累计")
        XCTAssertEqual(display.value, "42.32 GiB / 400 GiB")
        XCTAssertEqual(try XCTUnwrap(display.fraction), 0.1058, accuracy: 0.00001)
        XCTAssertNil(TrafficSummary(node: ServerNode(id: "no-limit", name: "Test"), report: nil))
        let demo = try XCTUnwrap(DemoData.nodes.first)
        XCTAssertEqual(TrafficSummary(node: demo, report: nil)?.value, "2.60 GiB / 373 GiB")
        var large = node
        large.trafficLimitBytes = 3 * 1_099_511_627_776
        XCTAssertEqual(TrafficSummary(node: large, report: nil)?.value, "42.32 GiB / 3 TiB")
    }

    func testTruncatedTrafficRosterIsReportedByTheHubEnvelope() throws {
        let decoded = try status(#"{"status":"success","can_run":true,"jobs":[],"traffic_reports":{},"traffic_reports_truncated":true}"#)
        XCTAssertEqual(decoded.trafficReportsTruncated, true)
    }

    func testTrafficReportsUseIndependentSourcesAndAreIsolatedFromMalformedRows() throws {
        let decoded = try status(#"""
        {"status":"success","can_run":true,"jobs":[],"traffic_reports":{
          "n-1":{"source":"provider","state":"verified","measured_at":1799999990,"used_bytes":38860000000,
                 "limit_bytes":2000000000000,"next_reset":1800003600,"unit_base":1000},
          "n-2":{"source":"vnstat","state":"estimated","measured_at":1799999900,"rx_bytes":1700,
                 "tx_bytes":4500,"used_bytes":1073741824,"limit_bytes":1099511627776,
                 "next_reset":1800003600,"unit_base":1024},
          "n-3":{"source":"vnstat","state":"estimated","measured_at":"broken"},
          "n-4":null,"edge_node_4":{"source":"manual","state":"unlimited","measured_at":1799999990}
        }}
        """#)
        let reports = try XCTUnwrap(decoded.trafficReports?.values)
        let provider = try XCTUnwrap(TrafficSummary(node: node, report: reports["n-1"], now: now))
        XCTAssertEqual(provider.title, "商家用量")
        XCTAssertEqual(provider.value, "38.86 GB / 2000 GB")
        XCTAssertEqual(provider.resetAt, now.addingTimeInterval(3600))
        XCTAssertEqual(provider.measuredAt, now.addingTimeInterval(-10))
        let estimate = try XCTUnwrap(TrafficSummary(node: node, report: reports["n-2"], now: now))
        XCTAssertEqual(estimate.title, "估算用量")
        XCTAssertEqual(estimate.value, "1 GiB / 1024 GiB")
        XCTAssertEqual(reports["n-2"]?.txBytes, 4500)
        XCTAssertEqual(reports["n-3"], .invalid)
        XCTAssertEqual(reports["n-4"], .invalid)
        XCTAssertEqual(reports["edge_node_4"]?.state, .unlimited)
    }

    func testOnlyExplicitProviderConfirmationAllowsAnAutomaticUnlimitedReport() throws {
        let provider = TrafficReport(source: .provider, state: .unlimited, measuredAt: 1_799_999_990)
        let display = try XCTUnwrap(TrafficSummary(node: node, report: provider, now: now))
        XCTAssertEqual(display.value, "无固定流量配额")
        XCTAssertNil(display.fraction)
        let invalid = TrafficReport(source: .vnstat, state: .unlimited, measuredAt: 1_799_999_990)
        XCTAssertEqual(invalid.displayState(at: 1_800_000_000), .unavailable)
        XCTAssertEqual(provider.staleCopy.displayState(at: 1_800_000_000), .stale)
        XCTAssertEqual(provider.displayState(at: 1_800_003_591), .stale)
        let noQuota = TrafficReport(source: .provider, state: .verified, measuredAt: 1_799_999_990)
        XCTAssertEqual(noQuota.displayState(at: 1_800_000_000), .unavailable)
    }

    func testManualUnlimitedUsesLiveCountersEvenWhenSnapshotIsOldOrRefreshFails() throws {
        let decoded = try status(#"""
        {"status":"success","can_run":true,"jobs":[],"traffic_reports":{
          "n-1":{"source":"manual","state":"unlimited","measured_at":1790000000}
        }}
        """#)
        let report = try XCTUnwrap(decoded.trafficReports?.values?["n-1"])
        XCTAssertEqual(report.staleCopy.displayState(at: 1_800_000_000), .unlimited)
        var current = node
        current.totalUploadBytes = 1_073_741_824
        current.totalDownloadBytes = 2_147_483_648
        let summary = try XCTUnwrap(TrafficSummary(node: current, report: report.staleCopy, now: now))
        XCTAssertEqual(summary.title, "累计流量")
        XCTAssertEqual(summary.value, "↑ 1 GiB  ↓ 2 GiB")
        XCTAssertNil(summary.fraction)
        XCTAssertNil(summary.agentCounters)
        XCTAssertNil(summary.measuredAt)
        current.totalUploadBytes = 0
        current.totalDownloadBytes = nil
        XCTAssertEqual(TrafficSummary(node: current, report: report, now: now)?.value, "↑ 0 B  ↓ —")
        current.trafficLimitBytes = 0
        let legacy = try XCTUnwrap(TrafficSummary(node: current, report: nil, now: now))
        XCTAssertEqual(legacy.value, "↑ 0 B  ↓ —")
        XCTAssertNil(legacy.fraction)
    }

    func testManualMerchantSnapshotIsDatedAndOnlyAppliesUntilNextReset() throws {
        let decoded = try status(#"""
        {"status":"success","can_run":true,"jobs":[],"traffic_reports":{
          "n-1":{"source":"manual","state":"uncalibrated","measured_at":1799900000,"used_bytes":42320000000,
                 "limit_bytes":400000000000,"unit_base":1000,"next_reset":1800003600}
        }}
        """#)
        let report = try XCTUnwrap(decoded.trafficReports?.values?["n-1"])
        let summary = try XCTUnwrap(TrafficSummary(node: node, report: report, now: now))
        XCTAssertTrue(summary.title.hasPrefix("商家快照 · "))
        XCTAssertEqual(summary.value, "42.32 GB / 400 GB")
        XCTAssertEqual(summary.measuredAt, now.addingTimeInterval(-100_000))
        XCTAssertEqual(summary.resetAt, now.addingTimeInterval(3600))
        let expired = try XCTUnwrap(TrafficSummary(node: node, report: report, now: now.addingTimeInterval(3600)))
        XCTAssertEqual(expired.value, "等待新账期数据")
        XCTAssertNil(expired.fraction)
    }

    func testMissingCalibrationStaleReportsAndPastPeriodsKeepSeparateKomariTotals() throws {
        var sample = TrafficReport(source: .vnstat, state: .estimated, measuredAt: 1_799_999_990,
                                   usedBytes: 1200, limitBytes: 1000, nextReset: 1_800_000_010, unitBase: 1000)
        XCTAssertEqual(TrafficSummary(node: node, report: sample, now: now)?.fraction, 1)
        XCTAssertEqual(sample.displayState(at: 1_800_000_010), .expired)
        sample.nextReset = 1_800_002_000
        XCTAssertEqual(sample.displayState(at: 1_800_000_891), .stale)
        for state in [TrafficReport.State.uncalibrated, .stale, .expired, .gap, .unavailable] {
            sample.state = state
            let display = try XCTUnwrap(TrafficSummary(node: node, report: sample, now: now))
            XCTAssertNil(display.fraction)
            XCTAssertTrue(display.warning)
            XCTAssertFalse(display.value.contains("400 GiB"))
            XCTAssertEqual(display.agentCounters, "42.32 GiB / 400 GiB")
        }
    }
}
