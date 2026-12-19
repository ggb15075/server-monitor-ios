import Foundation
import XCTest
@testable import ServerMonitor

/// Each test has its own panel, request gates and defaults suite. Opening a gate
/// controls completion order without relying on simulator speed or network access.
private final class StartupPanel: URLProtocol {
    enum Read: Hashable { case metadata, metrics, tasks, history, reports, cities }
    enum TrafficReply { case unlimited, unavailable, legacy }
    static let ids = ["hub", "400g", "cn2", "four", "five", "six", "seven", "eight"]
    private static let lock = NSLock()
    private static var panels: [String: Scenario] = [:]

    final class Scenario {
        let host = UUID().uuidString.lowercased() + ".invalid"
        var url: String { "https://" + host }
        let age: TimeInterval?
        let traffic: TrafficReply
        fileprivate var held: Set<Read>
        fileprivate var errors: Set<Read>
        fileprivate var calls: [Read] = []
        fileprivate var pending: [(Read, StartupPanel)] = []

        init(held: Set<Read>, errors: Set<Read>, age: TimeInterval?, traffic: TrafficReply) {
            self.held = held
            self.errors = errors
            self.age = age
            self.traffic = traffic
            StartupPanel.lock.lock()
            StartupPanel.panels[host] = self
            StartupPanel.lock.unlock()
        }

        func remove() {
            StartupPanel.lock.lock()
            StartupPanel.panels[host] = nil
            StartupPanel.lock.unlock()
        }

        func count(_ read: Read) -> Int {
            StartupPanel.lock.lock(); defer { StartupPanel.lock.unlock() }
            return calls.filter { $0 == read }.count
        }

        func release(_ reads: Set<Read>) {
            StartupPanel.lock.lock()
            held.subtract(reads)
            errors.subtract(reads)
            let queued = pending.filter { reads.contains($0.0) }
            pending.removeAll { reads.contains($0.0) }
            StartupPanel.lock.unlock()
            for (read, request) in queued { request.finish(read, age: age, traffic: traffic, failed: false) }
        }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private func requestedRead() throws -> Read {
        switch (request.httpMethod, request.url?.lastPathComponent) {
        case ("GET", "status"): return .reports
        case ("GET", "ip-quality"): return .cities
        case ("POST", "rpc2"): break
        default: throw URLError(.unsupportedURL)
        }
        var body = request.httpBody ?? Data()
        if body.isEmpty, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var bytes = [UInt8](repeating: 0, count: 4096)
            while true {
                let size = stream.read(&bytes, maxLength: 4096)
                if size <= 0 { break }
                body.append(contentsOf: bytes.prefix(size))
            }
        }
        let rpc = try JSONSerialization.jsonObject(with: body) as? [String: Any]
        switch rpc?["method"] as? String {
        case "common:getNodes": return .metadata
        case "common:getNodesLatestStatus": return .metrics
        case "public:getPublicPingTasks": return .tasks
        case "common:getRecords":
            guard (rpc?["params"] as? [String: Any])?["type"] as? String == "ping" else {
                throw URLError(.unsupportedURL)
            }
            return .history
        default: throw URLError(.unsupportedURL)
        }
    }

    override func startLoading() {
        guard let read = try? requestedRead(), let host = request.url?.host else {
            XCTFail("Unexpected request during passive dashboard loading")
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        Self.lock.lock()
        guard let panel = Self.panels[host] else {
            Self.lock.unlock()
            client?.urlProtocol(self, didFailWithError: URLError(.cancelled))
            return
        }
        panel.calls.append(read)
        let held = panel.held.contains(read)
        let failed = panel.errors.contains(read)
        if held { panel.pending.append((read, self)) }
        Self.lock.unlock()
        if !held { finish(read, age: panel.age, traffic: panel.traffic, failed: failed) }
    }

    override func stopLoading() {
        Self.lock.lock(); defer { Self.lock.unlock() }
        Self.panels[request.url?.host ?? ""]?.pending.removeAll { $0.1 === self }
    }

    private func finish(_ read: Read, age: TimeInterval?, traffic: TrafficReply, failed: Bool) {
        let response = HTTPURLResponse(url: request.url!, statusCode: failed ? 503 : 200,
                                       httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        do {
            let data = try JSONSerialization.data(withJSONObject: Self.reply(read, age: age, traffic: traffic))
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }

    private static func reply(_ read: Read, age: TimeInterval?, traffic: TrafficReply) -> [String: Any] {
        let tasks: [[String: Any]] = FujianTarget.all.enumerated().map {
            ["id": $0.offset + 1, "type": "icmp", "name": $0.element.name, "clients": ids]
        }
        switch read {
        case .metadata:
            let legacy = #"[yunshao-route-v1]{"schema":1,"direction":"return","ip_version":"IPv4","checked_at":"2020-01-01T00:00:00Z","paths":[{"carrier":"电信","label":"","target":"test","reached_target":false}]}[/yunshao-route-v1]"#
            var nodes = Dictionary(uniqueKeysWithValues: ids.map { ($0, ["name": $0] as [String: Any]) })
            nodes["hub"] = ["name": "Hub", "traffic_limit": 109_951_162_777_600, "public_remark": legacy]
            return ["result": nodes]
        case .metrics:
            let item: [String: Any] = ["online": true, "cpu": 31, "net_total_up": 85_292_000, "net_total_down": 0]
            return ["result": Dictionary(uniqueKeysWithValues: ids.map { ($0, item) })]
        case .tasks:
            return ["result": tasks]
        case .history:
            var records: [[String: Any]] = []
            if let age {
                let stamp = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-age))
                for id in ids {
                    for task in 1...3 {
                        records.append(["client": id, "task_id": task, "time": stamp, "value": task + 10])
                    }
                }
            }
            return ["result": ["records": records, "tasks": tasks]]
        case .cities:
            return ["status": "success", "can_run": true, "nodes": [String: Any]()]
        case .reports:
            let now = Date()
            let rows: [[String: Any]] = (0..<93).map { i in
                ["province": "P\(i / 3)", "carrier": TCPQualityReport.carriers[i % 3], "status": "ok",
                 "route": i < 58 ? "CMI" : "hidden", "loss_pct": 0, "rtt_ms": 33]
            }
            let tcp: [String: Any] = ["checked_at": ISO8601DateFormatter().string(from: now), "rows": rows]
            var envelope: [String: Any] = ["status": "success", "can_run": true, "jobs": [String](),
                                            "tcpquality_reports": ["hub": tcp]]
            switch traffic {
            case .unlimited:
                let report: [String: Any] = ["state": "unlimited", "source": "manual",
                                             "measured_at": Int(now.timeIntervalSince1970)]
                envelope["traffic_reports"] = ["hub": report]
            case .unavailable:
                envelope["traffic_reports"] = NSNull()
            case .legacy:
                break
            }
            return envelope
        }
    }
}

final class StartupStore181Tests: XCTestCase {
    private let archiveKey = "monitor.fujian-history.v1"

    private func isolatedDefaults() throws -> UserDefaults {
        let suite = "StartupStore-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        addTeardownBlock { defaults.removePersistentDomain(forName: suite) }
        return defaults
    }

    private func seed(_ defaults: UserDefaults, panel: String, token: String) throws {
        var entries: [String: [PingSeries]] = [:]
        for (i, id) in StartupPanel.ids.prefix(3).enumerated() {
            let point = PingSample(id: id, time: Date().addingTimeInterval(-45), value: Double(50 + i))
            entries[id] = [PingSeries(id: "1", name: FujianTarget.all[0].name, kind: "icmp",
                                      latestMilliseconds: point.value, samples: [point])]
        }
        let owner = FujianProbeArchive.owner(panel: panel, token: token)
        let archive = FujianProbeArchive(scope: owner, entries: entries)
        defaults.set(try JSONEncoder().encode(archive), forKey: archiveKey)
    }

    @MainActor
    private func makeStore(held: Set<StartupPanel.Read> = [], errors: Set<StartupPanel.Read> = [],
                           age: TimeInterval? = 15, cacheToken: String? = nil,
                           otherPanel: Bool = false,
                           traffic: StartupPanel.TrafficReply = .unlimited) throws -> (MonitorStore, StartupPanel.Scenario) {
        let panel = StartupPanel.Scenario(held: held, errors: errors, age: age, traffic: traffic)
        addTeardownBlock { panel.remove() }
        let defaults = try isolatedDefaults()
        if let cacheToken {
            try seed(defaults, panel: otherPanel ? "https://another.invalid" : panel.url, token: cacheToken)
        }
        let client = try KomariClient(config: PanelConfig(baseURL: panel.url), token: "current",
                                      protocolClass: StartupPanel.self)
        let store = MonitorStore(testClient: client, defaults: defaults, panel: panel.url, token: "current")
        store.setActive(true)
        return (store, panel)
    }

    @MainActor
    private func until(file: StaticString = #filePath, line: UInt = #line, _ condition: () -> Bool) async throws {
        for _ in 0..<300 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTFail("Expected dashboard state was never reached", file: file, line: line)
        throw URLError(.timedOut)
    }

    @MainActor
    func testThreeCachedAndFiveUncachedNodesStartSynchronizingThenUseActualSamples() async throws {
        let (store, panel) = try makeStore(held: [.history, .reports], cacheToken: "current")
        defer { store.setActive(false) }
        try await until { store.nodes.count == 8 && panel.count(.history) > 0 && panel.count(.reports) > 0 }
        XCTAssertFalse(store.isLoading)
        XCTAssertEqual(store.dashboardReportState, .loading)
        XCTAssertEqual(store.trafficReportState(for: "hub"), .loading)
        XCTAssertEqual(store.routeReportState(for: "hub"), .loading)
        let hub = try XCTUnwrap(store.nodes.first { $0.id == "hub" })
        XCTAssertEqual(hub.trafficLimitBytes, 109_951_162_777_600)
        XCTAssertTrue(hub.routeReport?.returnRoute?.isStale() == true)
        for (i, id) in StartupPanel.ids.enumerated() {
            let node = try XCTUnwrap(store.nodes.first { $0.id == id })
            XCTAssertEqual(node.probeReadState, .loading)
            let probes = FujianProbes(node: node, report: nil)
            XCTAssertFalse(probes.hasOldSamples)
            XCTAssertEqual(probes.statusLabel, i < 3 ? "缓存 · 同步中" : "同步中")
            XCTAssertEqual(probes.tasks.first?.latestMilliseconds, i < 3 ? Double(50 + i) : nil)
        }
        panel.release([.history])
        try await until { store.nodes.allSatisfy { $0.probeReadState == .ready } }
        for node in store.nodes {
            XCTAssertEqual(node.pings.compactMap(\.latestMilliseconds), [11, 12, 13])
        }
        XCTAssertEqual(store.dashboardReportState, .loading)
        panel.release([.reports])
        try await until { store.dashboardReportState == .ready }
        XCTAssertEqual(store.trafficReportState(for: "hub"), .ready)
        XCTAssertEqual(store.routeReportState(for: "hub"), .ready)
        XCTAssertEqual(store.trafficReports["hub"]?.state, .unlimited)
        XCTAssertEqual(store.tcpReports["hub"]?.rows.count, 93)
        XCTAssertEqual(store.tcpReports["hub"]?.rows.filter { $0.route == "CMI" }.count, 58)
        XCTAssertEqual(store.trafficReportState(for: "cn2"), .empty)
        XCTAssertEqual(store.routeReportState(for: "cn2"), .empty)
    }

    @MainActor
    func testHistoryAndReportsStartBeforeSlowMetricsAndSurviveTheirArrival() async throws {
        let (store, panel) = try makeStore(held: [.metrics, .metadata])
        defer { store.setActive(false) }
        try await until {
            panel.count(.history) > 0 && panel.count(.tasks) > 0 && panel.count(.metrics) > 0 &&
                panel.count(.metadata) > 0 && store.dashboardReportState == .ready
        }
        XCTAssertTrue(store.nodes.isEmpty)
        XCTAssertEqual(store.trafficReports["hub"]?.state, .unlimited)
        XCTAssertEqual(store.routeReportState(for: "hub"), .ready)
        panel.release([.metrics, .metadata])
        try await until {
            store.nodes.count == 8 && store.nodes.allSatisfy { $0.probeReadState == .ready }
                && store.trafficReports["hub"]?.state == .unlimited && store.tcpReports["hub"]?.rows.count == 93
        }
        XCTAssertTrue(store.nodes.allSatisfy { $0.pings.count == 3 && $0.cpuPercent == 31 })
        XCTAssertEqual(panel.count(.history), 1)
    }

    @MainActor
    func testHistoryAndReportFailureLeaveMetricsLiveAndSupportManualRetry() async throws {
        let (store, panel) = try makeStore(errors: [.history, .reports], cacheToken: "current")
        defer { store.setActive(false) }
        try await until {
            store.dashboardReportState == .failed && store.nodes.count == 8 &&
                store.nodes.allSatisfy { $0.probeReadState == .failed }
        }
        XCTAssertTrue(store.nodes.allSatisfy(\.isOnline))
        let hub = try XCTUnwrap(store.nodes.first { $0.id == "hub" })
        let cached = FujianProbes(node: hub, report: nil)
        XCTAssertEqual(cached.statusLabel, "缓存 · 同步失败")
        XCTAssertEqual(cached.tasks.first?.latestMilliseconds, 50)
        XCTAssertEqual(store.routeReportState(for: "hub"), .failed)
        XCTAssertEqual(store.trafficReportState(for: "hub"), .failed)
        XCTAssertNil(store.trafficReports["hub"])
        let attempts = panel.count(.history)
        panel.release([.history, .reports])
        store.requestDashboardReports(forceCities: true)
        await store.refresh(forceProbes: true)
        try await until {
            store.dashboardReportState == .ready && store.nodes.allSatisfy { $0.probeReadState == .ready }
        }
        XCTAssertGreaterThan(panel.count(.history), attempts)
        XCTAssertEqual(store.trafficReports["hub"]?.state, .unlimited)
        XCTAssertNil(store.warningMessage)
    }

    @MainActor
    func testExplicitlyUnavailableTrafficNeverShowsLegacyQuotaOrDiscardsTCPReport() async throws {
        let cases: [(StartupPanel.TrafficReply, DashboardReportState)] = [
            (.unavailable, .failed), (.legacy, .ready)
        ]
        for (traffic, expectedState) in cases {
            let (store, _) = try makeStore(traffic: traffic)
            defer { store.setActive(false) }
            try await until { store.dashboardReportState == .ready && store.nodes.count == 8 }
            let hub = try XCTUnwrap(store.nodes.first { $0.id == "hub" })
            XCTAssertEqual(hub.trafficLimitBytes, 109_951_162_777_600)
            XCTAssertNil(store.trafficReports[hub.id])
            let state = store.trafficReportState(for: hub.id)
            XCTAssertEqual(state, expectedState)
            let summary = try XCTUnwrap(TrafficSummary(node: hub, report: store.trafficReports[hub.id],
                                                       readState: state))
            if expectedState == .failed {
                XCTAssertEqual(summary.value, "同步失败")
                XCTAssertNil(summary.fraction)
            } else {
                XCTAssertEqual(summary.title, "流量配额 · 探针累计")
                XCTAssertTrue(summary.value.hasSuffix(" / 100 TiB"))
            }

            let tcp = try XCTUnwrap(store.tcpReports[hub.id])
            XCTAssertEqual(tcp.rows.count, 93)
            let routeState = store.routeReportState(for: hub.id)
            XCTAssertEqual(routeState, .ready)
            let route = DashboardRouteSummary(report: hub.routeReport, tcp: tcp,
                                              refreshFailed: routeState == .failed, readState: routeState)
            XCTAssertTrue(route.returnTitle?.contains("CMI") == true)
            XCTAssertFalse(route.returnWarning)
        }
    }

    @MainActor
    func testDifferentAccountOrPanelCannotReadAnotherOwnersCachedHistory() async throws {
        for otherPanel in [false, true] {
            let (store, panel) = try makeStore(held: [.history], cacheToken: otherPanel ? "current" : "old",
                                              otherPanel: otherPanel)
            defer { store.setActive(false) }
            try await until { store.nodes.count == 8 && panel.count(.history) > 0 }
            XCTAssertTrue(store.nodes.allSatisfy { $0.pings.allSatisfy { $0.samples.isEmpty } })
            panel.release([.history])
            try await until { store.nodes.allSatisfy { $0.probeReadState == .ready } }
        }
    }

    @MainActor
    func testNoMeasurementsAndGenuinelyOldMeasurementsAreDistinct() async throws {
        let (empty, _) = try makeStore(age: nil, cacheToken: "current")
        defer { empty.setActive(false) }
        try await until { empty.nodes.count == 8 && empty.nodes.allSatisfy { $0.probeReadState == .empty } }
        XCTAssertFalse(empty.nodes.contains { FujianProbes(node: $0, report: nil).hasSamples })
        let (old, _) = try makeStore(age: 600)
        defer { old.setActive(false) }
        try await until { old.nodes.count == 8 && old.nodes.allSatisfy { $0.probeReadState != .loading } }
        XCTAssertTrue(old.nodes.allSatisfy { FujianProbes(node: $0, report: nil).hasOldSamples })
    }

    @MainActor
    func testExistingPanelAndArchiveKeysSurviveReinitializationWithoutReconfiguration() throws {
        let defaults = try isolatedDefaults()
        let url = "https://" + UUID().uuidString.lowercased() + ".invalid"
        let legacy = Data(#"{"name":"Saved","baseURL":"\#(url)","refreshInterval":15}"#.utf8)
        defaults.set(legacy, forKey: "monitor.panel.v1")
        try seed(defaults, panel: url, token: "")
        let archive = try XCTUnwrap(defaults.data(forKey: archiveKey))
        for _ in 0..<2 {
            let store = MonitorStore(defaults: defaults)
            XCTAssertEqual(store.config, PanelConfig(name: "Saved", baseURL: url, refreshInterval: 15))
            XCTAssertEqual(defaults.data(forKey: "monitor.panel.v1"), legacy)
            XCTAssertEqual(defaults.data(forKey: archiveKey), archive)
        }
    }
}
