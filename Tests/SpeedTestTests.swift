import XCTest
@testable import ServerMonitor

final class SpeedTestTests: XCTestCase {
    func testManualBudgetDefaultsAndWireKeys() {
        let options = SpeedOptions()
        XCTAssertFalse(options.apple)
        XCTAssertTrue(options.isValid)
        XCTAssertEqual(options.payloadMib, 900)
        XCTAssertEqual(options.parameters["size_mib"] as? Int, 50)
        XCTAssertEqual(options.parameters["city"] as? String, "all")
        XCTAssertEqual(options.parameters["apple"] as? Bool, false)
        XCTAssertEqual(Set(options.parameters.keys), Set(["size_mib", "apple", "city"]))
        XCTAssertEqual(SpeedOptions(city: "广东", sizeMib: 500).payloadMib, 3000)
        XCTAssertEqual(SpeedOptions(city: "all", apple: true, sizeMib: 500).payloadMib, 10000)
        XCTAssertFalse(SpeedOptions(city: "上海", apple: true).isValid)
        XCTAssertFalse(SpeedOptions(sizeMib: Int.max).isValid)
    }

    func testSnakeCaseStatusPreservesNodeIdentifierZeroAndMissingValues() throws {
        let fixture = """
        {
          "status":"success","can_run":true,"jobs":[],
          "speedtest_available":["node_1"],"speedtest_excluded":false,
          "speedtest_jobs":{"node_1":{"id":"run","uuid":"node_1","direction":"speedtest","status":"failed"}},
          "speedtest_reports":{"node_1":{
            "checked_at":"2026-12-18T12:00:00Z",
            "options":{"city":"北京","apple":false,"size_mib":50},
            "rows":[
              {"city":"北京","carrier":"电信","return_mbps":100,"forward_mbps":20,"retrans_pct":0,"return_ms":19,"forward_ms":21},
              {"city":"北京","carrier":"联通","return_mbps":200,"forward_mbps":null,"retrans_pct":0.5,"return_ms":20,"forward_ms":null},
              {"city":"北京","carrier":"移动","return_mbps":null,"forward_mbps":40,"retrans_pct":null,"return_ms":null,"forward_ms":30}
            ],
            "tcp":{"congestion":"bbr","qdisc":"fq","wmem":null,"rmem":null,"window_scaling":true,"moderate_rcvbuf":false}
          }}
        }
        """
        let response = try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: Data(fixture.utf8))
        XCTAssertTrue(response.allowsSpeedTest(for: "node_1"))
        XCTAssertFalse(response.allowsSpeedTest(for: "node-1"))
        XCTAssertEqual(response.speedJob(for: "node_1")?.status, "failed")
        let report = try XCTUnwrap(response.speedtestReports?["node_1"])
        XCTAssertEqual(report.options.sizeMib, 50)
        XCTAssertEqual(report.tcp.moderateRcvbuf, false)
        XCTAssertEqual(report.rows[0].retransPct, 0)
        XCTAssertNil(report.rows[1].forwardMs)
        XCTAssertNil(report.rows[2].retransPct)
        XCTAssertEqual(report.medianReturn, 150)
        XCTAssertEqual(report.medianForward, 30)
        XCTAssertEqual(report.maxRetrans, 0.5)
        XCTAssertEqual(report.sampleCount, 1)
    }

    func testLegacyPermissionsAndJobsFailClosed() throws {
        let fixture = """
        {"status":"success","can_run":true,"jobs":[],"tcpquality_available":["node_1"]}
        """
        var status = try KomariClient.decodeDiagnostic(RouteStatusResponse.self, data: Data(fixture.utf8))
        XCTAssertEqual(status.tcpqualityAvailable, ["node_1"])
        XCTAssertFalse(status.allowsSpeedTest(for: "node_1"))
        status.speedtestAvailable = ["node_1"]
        status.speedtestExcluded = true
        XCTAssertFalse(status.allowsSpeedTest(for: "node_1"))
        status.speedtestExcluded = false
        XCTAssertTrue(status.allowsSpeedTest(for: "node_1"))
        status.tcpqualityJobs = ["node_1": RouteJob(id: "run", uuid: "node_1", direction: "tcpquality", status: "running")]
        XCTAssertFalse(status.allowsSpeedTest(for: "node_1"))
        status.tcpqualityJobs = nil
        status.canRun = false
        XCTAssertFalse(status.allowsSpeedTest(for: "node_1"))
    }

    func testInternationalDoesNotEnterDomesticSummaryAndDemoHasNineRows() {
        var report = SpeedReport.demo
        XCTAssertEqual(report.domestic.count, 9)
        XCTAssertEqual(report.sampleCount, 9)
        XCTAssertEqual(report.international?.carrier, "Apple IPv4")
        let median = report.medianReturn
        report.rows[9].returnMbps = 1_000_000
        XCTAssertEqual(report.medianReturn, median)
    }
}
