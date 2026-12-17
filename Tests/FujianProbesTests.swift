import XCTest
@testable import ServerMonitor

final class FujianProbesTests: XCTestCase {
    private func task(_ id: Int, _ name: String, clients: [String] = ["n"]) -> KomariPingTaskDTO {
        KomariPingTaskDTO(id: id, name: name, type: "icmp", clients: clients)
    }

    private func record(_ id: Int, _ value: Double, time: String = "2026-12-17T01:01:00Z") -> KomariPingRecordDTO {
        KomariPingRecordDTO(taskId: id, time: time, value: value, client: "n")
    }

    private func mapped(_ tasks: [KomariPingTaskDTO], _ records: [KomariPingRecordDTO],
                        summaries: [String: KomariPingSummaryDTO] = [:]) throws -> ServerNode {
        let overview = PingOverview(KomariPingRecordsDTO(records: records, tasks: tasks))
        let metadata = KomariNodeDTO(uuid: nil, name: "Node", region: nil, os: nil, cpuName: nil,
                                     cpuCores: nil, memTotal: nil, diskTotal: nil, ipv4: nil,
                                     ipv6: nil, tags: nil, publicRemark: nil, group: nil, weight: nil,
                                     price: nil, currency: nil, billingCycle: nil, expiredAt: nil,
                                     trafficLimit: nil, trafficLimitType: nil)
        let status = KomariStatusDTO(client: nil, time: nil, cpu: nil, ram: nil, ramTotal: nil,
                                     disk: nil, diskTotal: nil, load: nil, netIn: nil, netOut: nil,
                                     netTotalUp: nil, netTotalDown: nil, connections: nil,
                                     connectionsUdp: nil, online: true, uptime: nil, ping: summaries)
        let nodes = KomariMapper.nodes(["n": metadata], statuses: ["n": status], pings: overview)
        return try XCTUnwrap(nodes.first)
    }

    private func report(_ provinces: [String]) -> TCPQualityReport {
        let rows = provinces.map {
            TCPQualityPoint(province: $0, carrier: "电信", status: "ok", route: nil,
                            lossPct: 0, rttMs: $0 == "福建" ? 25 : 999)
        }
        return TCPQualityReport(checkedAt: "2026-12-17T01:00:00Z", rows: rows)
    }

    func testSelectsFujianInCarrierOrderEvenWhenGuangdongComesFirst() throws {
        let node = try mapped([task(1, "广东电信"), task(2, "福建移动"), task(3, "福建联通"), task(4, "福建电信")],
                              [record(1, 999), record(2, 31), record(3, 28), record(4, 23)])
        let probes = FujianProbes(node: node, report: report(["福建"]))
        XCTAssertEqual(probes.tasks.map(\.name), ["福建电信", "福建联通", "福建移动"])
        XCTAssertEqual(probes.tasks.compactMap(\.latestMilliseconds), [23, 28, 31])
        XCTAssertNil(probes.report)
    }

    func testGenericNamesAndOtherProvincesDoNotMatch() throws {
        let node = try mapped([task(1, "广东电信"), task(2, "联通"), task(3, "广东移动"), task(4, "福建电信备用")],
                              [record(1, 10), record(2, 20), record(3, 30), record(4, 40)])
        let probes = FujianProbes(node: node, report: report(["广东"]))
        XCTAssertTrue(probes.tasks.isEmpty)
        XCTAssertNil(probes.report)
    }

    func testAmbiguousCarrierIsOmittedAndOtherCarriersRemainAvailable() throws {
        let node = try mapped([task(1, "福建电信"), task(2, " 福建电信 "), task(3, " 福建移动\n")],
                              [record(1, 10), record(2, 20), record(3, 0)])
        let probes = FujianProbes(node: node, report: report(["福建"]))
        XCTAssertEqual(probes.tasks.map(\.id), ["3"])
        XCTAssertNil(probes.task(for: FujianTarget.all[0]))
        XCTAssertEqual(probes.task(for: FujianTarget.all[2])?.latestMilliseconds, 0)
        XCTAssertNil(probes.report)
    }

    func testUnassignedAndRemovedTasksCannotShadowCurrentFujianTask() throws {
        let node = try mapped([task(1, "福建电信", clients: ["other"]), task(2, "福建联通", clients: []),
                               task(4, "福建电信")],
                              [record(1, 10), record(2, 20), record(3, 30), record(4, 40)],
                              summaries: ["3": KomariPingSummaryDTO(name: "福建移动", latest: 30, loss: 0)])
        let probes = FujianProbes(node: node, report: nil)
        XCTAssertEqual(probes.tasks.map(\.id), ["4"])
        XCTAssertEqual(probes.tasks.first?.latestMilliseconds, 40)
    }

    func testTimeoutBeatsEarlierSuccessAndScheduledReport() throws {
        let node = try mapped([task(1, "福建电信")],
                              [record(1, -1), record(1, 16, time: "2026-12-17T01:00:00Z")],
                              summaries: ["1": KomariPingSummaryDTO(name: "福建电信", latest: 16, loss: 50)])
        let probes = FujianProbes(node: node, report: report(["福建"]))
        let current = try XCTUnwrap(probes.tasks.first)
        XCTAssertEqual(current.samples.map(\.value), [16, -1])
        XCTAssertEqual(current.latestMilliseconds, -1)
        XCTAssertEqual(current.lossPercent, 50)
        XCTAssertNil(probes.report)
    }

    func testScheduledReportIsSeparateWhenOnlyGuangdongHasLiveData() throws {
        let node = try mapped([task(1, "广东电信")], [record(1, 999)])
        let scheduled = report(["广东", "福建"])
        let probes = FujianProbes(node: node, report: scheduled)
        XCTAssertTrue(probes.tasks.isEmpty)
        XCTAssertEqual(probes.report?.checkedAt, scheduled.checkedAt)
        XCTAssertEqual(probes.report?.byProvince("福建").first?.rttMs, 25)
    }

    func testNewTasksStayUnknownUntilActualSamplesArrive() throws {
        let node = try mapped([task(1, "福建电信"), task(2, "福建联通"), task(3, "福建移动")], [])
        let waiting = FujianProbes(node: node, report: nil)
        XCTAssertEqual(waiting.tasks.count, 3)
        XCTAssertTrue(waiting.tasks.allSatisfy { $0.samples.isEmpty && $0.latestMilliseconds == nil })
        XCTAssertNil(waiting.report)
        let scheduled = report(["福建"])
        let withReport = FujianProbes(node: node, report: scheduled)
        XCTAssertEqual(withReport.tasks, waiting.tasks)
        XCTAssertEqual(withReport.report, scheduled)
    }
}
