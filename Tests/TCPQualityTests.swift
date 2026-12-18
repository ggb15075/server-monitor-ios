import XCTest
import UIKit
@testable import ServerMonitor

final class TCPQualityTests: XCTestCase {
    private func status(_ raw: String) throws -> RouteStatusResponse {
        try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: Data(raw.utf8))
    }

    func testDashboardRouteBadgesUseReturnLabelsAndIgnoreRetiredForwardReports() throws {
        let date = try XCTUnwrap(KomariDate.parse("2026-12-13T12:00:00Z"))
        let points = ["163", "Hidden", "163", "4837", "CMI", "unknown", "failed"].enumerated().map { i, name in
            TCPQualityPoint(province: String(i), carrier: "电信", status: "ok", route: name, lossPct: 0, rttMs: 10)
        }
        let tcp = TCPQualityReport(checkedAt: "2026-12-13T12:00:00Z", rows: points)
        let live = DashboardRouteSummary(report: nil, tcp: tcp, refreshFailed: false, now: date)
        XCTAssertEqual(live.returnTitle, "回程 163 / 4837 / CMI · IPv4 三网")
        let old = RouteMeasurement(checkedAt: date.addingTimeInterval(-200000), direction: "回程", ipVersion: "IPv4", paths: [
            RoutePath(carrier: "电信", label: "", evidence: ["AS4134"], target: "192.0.2.1", reachedTarget: true)
        ])
        let forward = RouteMeasurement(checkedAt: old.checkedAt, direction: "去程", ipVersion: "IPv4", paths: [
            RoutePath(carrier: "移动", label: "", evidence: ["AS58807"], target: "192.0.2.2", reachedTarget: true)
        ])
        let forwardOnly = RouteReport(forward: forward)
        XCTAssertNil(DashboardRouteSummary(report: forwardOnly, tcp: nil, refreshFailed: false, now: date).returnTitle)
        XCTAssertEqual(DashboardRouteSummary(report: forwardOnly, tcp: tcp, refreshFailed: false, now: date).returnTitle,
                       live.returnTitle)
        let legacy = RouteReport(forward: forward, returnRoute: old)
        let cached = DashboardRouteSummary(report: legacy, tcp: tcp, refreshFailed: true, now: date)
        XCTAssertEqual(cached.returnTitle, "回程 163 / 4837 / CMI · IPv4 三网 · 旧值")
        let hidden = TCPQualityReport(checkedAt: tcp.checkedAt, rows: [points[1]])
        XCTAssertEqual(DashboardRouteSummary(report: legacy, tcp: hidden, refreshFailed: false, now: date).returnTitle,
                       "回程 163 · 过期")
        XCTAssertEqual(DashboardRouteSummary(report: nil, tcp: hidden, refreshFailed: false).returnTitle, "回程未识别")
        XCTAssertNil(DashboardRouteSummary(report: nil, tcp: nil, refreshFailed: false).returnTitle)
    }

    func testOldSingleNodeStatusPreservesReportEvenWithoutTCPFields() throws {
        let result = try status(#"{"status":"success","can_run":false,"nodequality_available":true,"jobs":[],"full_report":{"id":"saved","direction":"nodequality","status":"succeeded","uuid":"node-1","official_report_url":"https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"}}"#)
        XCTAssertNil(result.tcpqualityAvailable)
        XCTAssertNil(result.tcpqualityReports)
        XCTAssertNil(result.tcpqualitySchedule)
        XCTAssertTrue(result.supportsNodeQuality("node-1"))
        XCTAssertEqual(result.completeReport(nodeID: "node-1")?.id, "saved")
        XCTAssertNil(result.completeReport(nodeID: "another-node"))
        XCTAssertFalse(result.canRun)
    }

    func testRevokedNodeQualityReportIsNotOpenedEvenIfTheURLRemains() throws {
        let result = try status(#"{"status":"success","can_run":false,"jobs":[],"full_report":{"id":"saved","direction":"nodequality","status":"succeeded","uuid":"node-1","report_state":"revoked","official_report_url":"https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"}}"#)
        XCTAssertEqual(result.fullReport?.reportState, "revoked")
        XCTAssertNil(result.completeReport(nodeID: "node-1"))
    }

    func testSubmissionRequiresAnActiveTaskOfTheRequestedTypeAndNode() throws {
        var result = try KomariClient.decodeDiagnostic(RouteRunResponse.self, data: Data(#"{"status":"success","jobs":[]}"#.utf8))
        XCTAssertFalse(result.accepted(nodeID: "n", direction: "tcpquality"))
        result.jobs = [RouteJob(id: "1", uuid: "n", direction: "tcpquality", status: "queued")]
        XCTAssertEqual(result.jobs.first?.directionTitle, "三网质量")
        XCTAssertTrue(result.accepted(nodeID: "n", direction: "tcpquality"))
        XCTAssertFalse(result.accepted(nodeID: "other", direction: "tcpquality"))
        XCTAssertFalse(result.accepted(nodeID: "n", direction: "nodequality"))
        result.jobs[0].status = "failed"
        XCTAssertFalse(result.accepted(nodeID: "n", direction: "tcpquality"))
    }

    func testNewJobsNeverReplaceLastCompletedReportOrExposeAnotherNode() throws {
        let result = try status(#"""
        {
          "status":"success","can_run":true,"jobs":[],
          "nodequality_available":true,"nodequality_available_ids":["node-1"],
          "nodequality_jobs":{
            "node-1":{"id":"new","direction":"nodequality","status":"running","uuid":"node-1","progress":12},
            "bad":{"id":"hidden","direction":"nodequality","status":"running","uuid":"other"}
          },
          "full_report_job":{"id":"test","direction":"return","status":"running","uuid":"node-2"},
          "full_reports":[{"id":"saved","direction":"nodequality","status":"succeeded","uuid":"node-1",
            "official_report_url":"https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"}],
          "tcpquality_available":["node-2"],
          "tcpquality_jobs":{"node-2":{"id":"tcp","direction":"tcpquality","status":"failed","uuid":"node-2"}},
          "tcpquality_schedule":{"daily_at":["09:00","21:00"],"enabled":true,"next_run_at":"2026-12-11T13:00:00Z"},
          "tcpquality_reports":{
            "node-2":{"checked_at":"2026-12-11T09:05:30Z","rows":[
              {"province":"天津","carrier":"移动","status":"ok","route":"CMIN2","loss_pct":90,"rtt_ms":170,"sent":100,"received":10},
              {"province":"上海","carrier":"联通","status":"skipped","route":null,"loss_pct":null,"rtt_ms":null,"sent":0,"received":0},
              {"province":"贵州","carrier":"电信","status":"failed","route":null,"loss_pct":null,"rtt_ms":null,"sent":0,"received":0}
            ]}
          }
        }
        """#)
        XCTAssertTrue(result.supportsNodeQuality("node-1"))
        XCTAssertFalse(result.supportsNodeQuality("node-2"))
        XCTAssertEqual(result.nodeQualityJob(for: "node-1")?.progress, 12)
        XCTAssertNil(result.nodeQualityJob(for: "node-2"))
        XCTAssertNil(result.nodeQualityJob(for: "bad"))
        XCTAssertEqual(result.completeReport(nodeID: "node-1")?.id, "saved")
        XCTAssertNil(result.completeReport(nodeID: "node-2"))
        XCTAssertNil(result.tcpJob(for: "node-1"))
        XCTAssertEqual(result.tcpJob(for: "node-2")?.status, "failed")
        XCTAssertEqual(result.tcpqualitySchedule?.dailyAt, ["09:00", "21:00"])
        let report = try XCTUnwrap(result.tcpqualityReports?["node-2"])
        XCTAssertEqual(report.rows.count, 3)
        XCTAssertEqual(report.rows.map(\.band), [.high, .unavailable, .unavailable])
        XCTAssertEqual(report.rows.map(\.lossLabel), ["90%", "跳过", "失败"])
        XCTAssertEqual(report.rows.map(\.rttLabel), ["170 ms", "—", "—"])
        XCTAssertEqual(TCPQualityReport.dateLabel(report.checkedAt), "12-11 17:05")
        let measured = try XCTUnwrap(KomariDate.parse(report.checkedAt))
        XCTAssertFalse(report.isStale(at: measured))
        XCTAssertTrue(report.isStale(at: measured.addingTimeInterval(86401)))
    }

    func testBoundaryAndMalformedResultsCannotBecomeZeroLossOrBreakOtherTabs() throws {
        let result = try status(#"""
        {"status":"success","can_run":true,"jobs":[],"tcpquality_reports":{
            "node-1":{"checked_at":"2026-12-11T09:05:30Z","rows":[
                {"province":"天津","carrier":"电信","status":"ok","loss_pct":0},
                {"province":"天津","carrier":"电信","status":"ok","loss_pct":99},
                {"province":"天津","carrier":"联通","status":"ok","loss_pct":20},
                {"province":"天津","carrier":"移动","status":"ok","loss_pct":20.01},
                {"province":"北京","carrier":"联通","status":"ok","loss_pct":-1},
                {"province":"北京","carrier":"移动","status":"ok","loss_pct":100,"rtt_ms":0},
                {"province":"北京","carrier":"电信","status":"ok","loss_pct":null},
                {"province":"河北","carrier":"其他","status":"ok","loss_pct":0},
                {"province":"上海","carrier":"移动","status":"ok","loss_pct":"broken"}
            ]}
        }}
        """#)
        let report = try XCTUnwrap(result.tcpqualityReports?["node-1"])
        XCTAssertEqual(report.rows.count, 6)
        XCTAssertEqual(report.byProvince("天津").map(\.band), [.clear, .light, .high])
        XCTAssertEqual(report.filtered(band: .unavailable).count, 2)
        XCTAssertEqual(report.filtered(band: .clear).count, 1)
        XCTAssertEqual(report.filtered(band: .high).first?.rttLabel, "—")
        XCTAssertEqual(report.rows[0].routeLabel, "未识别")
    }

    func testDemoMatchesProvidedScreenshotAndRemainsReadOnly() throws {
        let status = try DemoData.routeStatus(nodeID: "demo-los-angeles")
        XCTAssertFalse(status.canRun)
        XCTAssertTrue(status.jobs.isEmpty)
        let report = try XCTUnwrap(status.tcpqualityReports?["demo-los-angeles"])
        XCTAssertEqual(report.rows.count, 93)
        XCTAssertEqual(report.provinces.count, 31)
        XCTAssertEqual(report.defaultBand, .high)
        XCTAssertEqual(TCPLossBand.allCases.map { report.filtered(band: $0).count }, [85, 5, 3, 0])
        XCTAssertEqual(TCPQualityReport.carriers.map { report.filtered(carrier: $0, band: .clear).count }, [31, 29, 25])
        XCTAssertEqual(report.filtered(band: .high).map(\.province), ["天津", "内蒙古", "海南"])
        XCTAssertEqual(report.byProvince("天津").map(\.lossLabel), ["0%", "0%", "90%"])
        XCTAssertNil(try DemoData.routeStatus(nodeID: "demo-tokyo").tcpqualityReports)
    }

    @MainActor
    func testDemoCannotSubmitNewJobsAndDisconnectClearsSummary() async throws {
        let suite = "TCPQualityTests-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = MonitorStore(defaults: defaults, demo: true)
        let node = try XCTUnwrap(store.nodes.first)
        XCTAssertEqual(store.tcpReports[node.id]?.rows.count, 93)
        do { _ = try await store.runNodeQuality(nodeID: node.id); XCTFail("Demo must reject jobs") } catch {}
        do { _ = try await store.runTCPQuality(nodeID: node.id); XCTFail("Demo must reject jobs") } catch {}
        store.disconnect()
        XCTAssertTrue(store.tcpReports.isEmpty)
    }

    @MainActor
    func testCompleteImageRendersWithoutAServerOrAVisibleScrollView() async throws {
        let image = try XCTUnwrap(TCPQualityExport.image(report: DemoData.tcpQuality, demo: true))
        let pixels = try XCTUnwrap(image.cgImage)
        XCTAssertEqual(pixels.width, 2200)
        XCTAssertGreaterThan(pixels.height, 31 * 44 * 2)
        XCTAssertNotNil(image.pngData())
    }
}
