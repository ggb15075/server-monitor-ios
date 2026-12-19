import Foundation
import XCTest
@testable import ServerMonitor

final class DashboardPresentation181Tests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_797_638_640) // 2026-12-19 08:04 CST

    private var hub: ServerNode {
        let old = RouteMeasurement(checkedAt: now.addingTimeInterval(-6 * 86_400),
                                   direction: "回程", ipVersion: "IPv4", paths: [])
        return ServerNode(id: "hub", name: "阿里云", totalUploadBytes: 1_073_741_824,
                          totalDownloadBytes: 2_147_483_648, trafficLimitBytes: 109_951_162_777_600,
                          trafficUsedBytes: 85_292_000, routeReport: RouteReport(returnRoute: old))
    }

    private var report: TCPQualityReport {
        let rows = (0..<93).map { index -> TCPQualityPoint in
            let province = index < 3 ? "福建" : "省份\(index / 3)"
            let route = index < 58 ? ["163", "4837", "CMI"][index % 3] : "hidden"
            return TCPQualityPoint(province: province, carrier: TCPQualityReport.carriers[index % 3],
                                   status: "ok", route: route, lossPct: 0, rttMs: 20)
        }
        return TCPQualityReport(checkedAt: "2026-12-19T00:04:00Z", rows: rows)
    }

    private func samples(_ ages: [TimeInterval]) -> [PingSeries] {
        ages.enumerated().map { index, age in
            let sample = PingSample(id: "sample-\(index)", time: now.addingTimeInterval(-age), value: 23)
            return PingSeries(id: String(index), name: FujianTarget.all[index].name, kind: "icmp",
                              latestMilliseconds: sample.value, lossPercent: 0, samples: [sample])
        }
    }

    func testNoPlaceholderQuotaOrOldRemarkBeforeAFirmResult() throws {
        let states: [(DashboardReportState, String)] = [
            (.loading, "同步中"), (.failed, "同步失败"), (.empty, "暂无数据")
        ]
        for (state, expected) in states {
            let traffic = try XCTUnwrap(TrafficSummary(node: hub, report: nil, readState: state, now: now))
            XCTAssertEqual(traffic.title, "流量报告")
            XCTAssertEqual(traffic.value, expected)
            XCTAssertEqual(traffic.warning, state == .failed)
            XCTAssertNil(traffic.fraction)
            XCTAssertNil(traffic.agentCounters)
            let route = DashboardRouteSummary(report: hub.routeReport, tcp: nil,
                                              refreshFailed: state == .failed, readState: state, now: now)
            XCTAssertEqual(route.returnTitle, "回程" + expected)
            XCTAssertEqual(route.returnWarning, state == .failed)
        }
    }

    func testConfirmedLegacyPanelRetainsQuotaAndAgeWarning() throws {
        let traffic = try XCTUnwrap(TrafficSummary(node: hub, report: nil, readState: .ready, now: now))
        XCTAssertEqual(traffic.title, "流量配额 · 探针累计")
        XCTAssertTrue(traffic.value.hasSuffix(" / 100 TiB"))
        let route = DashboardRouteSummary(report: hub.routeReport, tcp: nil, refreshFailed: false,
                                          readState: .ready, now: now)
        XCTAssertEqual(route.returnTitle, "回程 待确认 · 过期")
        XCTAssertTrue(route.returnWarning)
    }

    func testConfirmedUnlimitedPlanNeverUsesPanelQuotaEvenIfNextReadFails() throws {
        let plan = TrafficReport(source: .manual, state: .unlimited, measuredAt: 1_797_000_000)
        let traffic = try XCTUnwrap(TrafficSummary(node: hub, report: plan, readState: .ready, now: now))
        XCTAssertEqual(traffic.title, "累计流量")
        XCTAssertEqual(traffic.value, "↑ 1 GiB  ↓ 2 GiB")
        XCTAssertNil(traffic.agentCounters)
        let retry = try XCTUnwrap(TrafficSummary(node: hub, report: plan.staleCopy, readState: .failed, now: now))
        XCTAssertTrue(retry.title.contains("同步失败"))
        XCTAssertEqual(retry.value, traffic.value)
        XCTAssertNil(retry.agentCounters)
        let invalid = try XCTUnwrap(TrafficSummary(node: hub, report: .invalid, readState: .ready, now: now))
        XCTAssertEqual(invalid.value, "用量暂不可用")
        XCTAssertNil(invalid.agentCounters)
    }

    func testProductionShapedIPv4ReportWinsAndKeepsActualAgeAndFailureSeparate() throws {
        let tcp = report
        XCTAssertEqual(tcp.rows.count, 93)
        XCTAssertEqual(tcp.rows.filter { $0.route != "hidden" }.count, 58)
        let expected = "回程 163 / 4837 / CMI · IPv4 三网"
        let fresh = DashboardRouteSummary(report: hub.routeReport, tcp: tcp, refreshFailed: false,
                                          readState: .ready, now: now)
        XCTAssertEqual(fresh.returnTitle, expected)
        let expired = DashboardRouteSummary(report: hub.routeReport, tcp: tcp, refreshFailed: false,
                                            readState: .ready, now: now.addingTimeInterval(86_401))
        XCTAssertEqual(expired.returnTitle, expected + " · 过期")
        let failure = DashboardRouteSummary(report: hub.routeReport, tcp: tcp, refreshFailed: true,
                                            readState: .failed, now: now)
        let title = try XCTUnwrap(failure.returnTitle)
        XCTAssertTrue(title.hasPrefix("回程同步失败 · 缓存 "))
        XCTAssertTrue(title.contains("IPv4 三网"))
        XCTAssertFalse(title.contains("过期"))
    }

    func testThreeWarmAndFiveColdNodesDoNotStartAsExpired() {
        for index in 0..<8 {
            let warm = index < 3
            var node = ServerNode(id: "\(index)", name: "节点 \(index)",
                                  pings: warm ? samples([30, 31, 32]) : [], probeReadState: .loading)
            let initial = FujianProbes(node: node, report: nil, now: now)
            XCTAssertEqual(initial.statusLabel, warm ? "缓存 · 同步中" : "同步中")
            XCTAssertFalse(initial.hasOldSamples)
            node.pings = samples([11, 12, 13])
            node.probeReadState = .ready
            let fresh = FujianProbes(node: node, report: nil, now: now)
            XCTAssertEqual(fresh.statusLabel, "最近记录")
            XCTAssertFalse(fresh.hasOldSamples)
        }
    }

    func testFreshnessIsPerCarrierAndFailureDoesNotAgeRecentSamples() {
        var node = ServerNode(id: "partial", name: "部分缓存", pings: samples([300, 301]),
                              probeReadState: .loading)
        let pending = FujianProbes(node: node, report: report, now: now)
        XCTAssertEqual(pending.statusLabel, "缓存 · 同步中")
        XCTAssertEqual(pending.missingCarrierLabel, "同步中")
        XCTAssertNil(pending.report)
        XCTAssertEqual(pending.tasks.map(pending.isStale), [false, true])
        node.probeReadState = .ready
        XCTAssertEqual(FujianProbes(node: node, report: nil, now: now).statusLabel, "含旧值")
        node.probeReadState = .failed
        node.pings = samples([35])
        let retry = FujianProbes(node: node, report: nil, now: now)
        XCTAssertEqual(retry.statusLabel, "缓存 · 同步失败")
        XCTAssertFalse(retry.hasOldSamples)
    }

    func testNoSamplesDistinguishEmptyFailureAndDeniedAccessFromScheduledSnapshot() {
        let states: [(ProbeReadState, String)] = [
            (.empty, "暂无数据"), (.failed, "同步失败"), (.unavailable, "暂不可读"), (.loading, "同步中")
        ]
        for (state, expected) in states {
            let node = ServerNode(id: "new", name: "节点", probeReadState: state)
            let probes = FujianProbes(node: node, report: report, now: now)
            XCTAssertEqual(probes.statusLabel, expected)
            XCTAssertFalse(probes.hasSamples)
            XCTAssertFalse(probes.hasOldSamples)
            XCTAssertEqual(probes.report?.byProvince("福建").count, 3)
        }
    }
}
