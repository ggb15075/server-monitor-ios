import Foundation
import XCTest
@testable import ServerMonitor

/// Only local RPC responses. A healthy live summary deliberately disagrees
/// with the genuine sample so it cannot silently replace a failed probe.
private final class ProbeFixture181: URLProtocol {
    enum Reply { case fresh, stale, failed, empty, denied, scopedDenied, liveDenied }
    private static let lock = NSLock()
    private static var mode: Reply = .fresh
    private static var historyReads = 0
    private static var scopedReads = 0

    static func respond(_ reply: Reply, reset: Bool = false) {
        lock.lock()
        defer { lock.unlock() }
        mode = reply
        if reset { historyReads = 0; scopedReads = 0 }
    }

    static var counts: (broad: Int, scoped: Int) {
        lock.lock()
        defer { lock.unlock() }
        return (historyReads, scopedReads)
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    private func payload() -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 1024)
        while true {
            let size = stream.read(&buffer, maxLength: buffer.count)
            if size <= 0 { return data }
            data.append(contentsOf: buffer.prefix(size))
        }
    }

    override func startLoading() {
        guard let data = try? JSONSerialization.jsonObject(with: payload()) as? [String: Any],
              let method = data["method"] as? String else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        let scoped = (data["params"] as? [String: Any])?["uuid"] != nil
        Self.lock.lock()
        let mode = Self.mode
        if method == "common:getRecords" {
            if scoped { Self.scopedReads += 1 } else { Self.historyReads += 1 }
        }
        Self.lock.unlock()
        let result: Any
        var code = 200
        switch method {
        case "common:getNodes":
            result = ["node": ["name": "Node"]]
            if mode == .liveDenied { code = 403 }
        case "common:getNodesLatestStatus":
            result = ["node": ["online": true, "ping": ["1": ["latest": 999]]] as [String: Any]]
        case "public:getPublicPingTasks":
            result = [["id": 1, "name": FujianTarget.all[0].name, "type": "icmp", "clients": ["node"]] as [String: Any]]
        case "common:getRecords":
            if mode == .failed { code = 503 }
            if mode == .denied || (scoped && mode == .scopedDenied) { code = 403 }
            let date = Date().addingTimeInterval(mode == .stale ? -601 : -10)
            let sample: [String: Any] = ["task_id": 1, "time": ISO8601DateFormatter().string(from: date),
                                         "value": 17, "client": "node"]
            result = ["records": (mode == .fresh || mode == .stale) ? [sample] : []]
        default:
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        let payload = try! JSONSerialization.data(withJSONObject: ["result": result])
        client?.urlProtocol(self, didLoad: payload)
        client?.urlProtocolDidFinishLoading(self)
    }
}

final class ProbeClient181Tests: XCTestCase {
    private func makeClient() throws -> KomariClient {
        ProbeFixture181.respond(.fresh, reset: true)
        return try KomariClient(config: PanelConfig(baseURL: "https://fixture.invalid"),
                                token: "", protocolClass: ProbeFixture181.self)
    }

    func testReadFailureCacheManualRetryAndSuccessfulEmptyResponse() async throws {
        let client = try makeClient()
        let scene = UUID()
        let initial = try await client.snapshot(probeSessionID: scene)
        XCTAssertEqual(initial.nodes.first?.pings.first?.latestMilliseconds, 17)
        XCTAssertEqual(initial.nodes.first?.probeReadState, .ready)
        ProbeFixture181.respond(.failed)
        let cached = try await client.snapshot(includeProbes: false, prefetchProbes: true,
                                               forceProbes: true, probeSessionID: scene)
        XCTAssertEqual(cached.nodes.first?.probeReadState, .loading)
        let failed = try await client.refreshProbes()
        XCTAssertEqual(failed?.state["node"], .failed)
        XCTAssertEqual(failed?.series["node"]?.first?.latestMilliseconds, 17)
        XCTAssertNotNil(failed?.warning)
        let suppressed = try await client.refreshProbes()
        XCTAssertNil(suppressed)
        XCTAssertEqual(ProbeFixture181.counts.broad, 2)
        XCTAssertEqual(ProbeFixture181.counts.scoped, 1)
        ProbeFixture181.respond(.empty)
        let empty = try await client.snapshot(forceProbes: true, probeSessionID: scene)
        XCTAssertEqual(empty.nodes.first?.probeReadState, .empty)
        XCTAssertNil(empty.nodes.first?.pings.first?.latestMilliseconds)
        XCTAssertNil(empty.pingWarning)
        XCTAssertEqual(ProbeFixture181.counts.broad, 3)
        await client.cancel()
    }

    func testAuthorizationFailureInvalidatesBothWideAndScopedReadings() async throws {
        let client = try makeClient()
        for mode in [ProbeFixture181.Reply.denied, .scopedDenied] {
            ProbeFixture181.respond(.fresh)
            _ = try await client.snapshot(forceProbes: true)
            ProbeFixture181.respond(mode)
            _ = try await client.snapshot(includeProbes: false, prefetchProbes: true, forceProbes: true)
            let denied = try await client.refreshProbes()
            XCTAssertEqual(denied?.accessDenied, true)
            XCTAssertEqual(denied?.state["node"], .unavailable)
            XCTAssertEqual(denied?.series["node"]?.isEmpty, true)
            let next = try await client.snapshot(includeProbes: false)
            XCTAssertTrue(next.nodes.first?.pings.allSatisfy { $0.samples.isEmpty } == true)
        }
        ProbeFixture181.respond(.fresh)
        _ = try await client.snapshot(forceProbes: true)
        ProbeFixture181.respond(.liveDenied)
        do {
            _ = try await client.snapshot(includeProbes: false, prefetchProbes: true, forceProbes: true)
            XCTFail("Expected access denial")
        } catch MonitorError.unauthorized {}
        ProbeFixture181.respond(.fresh)
        let restored = try await client.snapshot(includeProbes: false)
        XCTAssertEqual(restored.nodes.first?.probeReadState, .loading)
        XCTAssertTrue(restored.nodes.first?.pings.allSatisfy { $0.samples.isEmpty } == true)
        await client.cancel()
    }

    func testNewForegroundNeverConsumesAnAbandonedPrefetch() async throws {
        let client = try makeClient()
        _ = try await client.snapshot(includeProbes: false, prefetchProbes: true, probeSessionID: UUID())
        for _ in 0..<100 where ProbeFixture181.counts.broad == 0 {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertEqual(ProbeFixture181.counts.broad, 1)
        ProbeFixture181.respond(.stale)
        let current = try await client.snapshot(forceProbes: true, probeSessionID: UUID())
        let node = try XCTUnwrap(current.nodes.first)
        XCTAssertTrue(FujianProbes(node: node, report: nil).hasOldSamples)
        XCTAssertEqual(ProbeFixture181.counts.broad, 2)
        XCTAssertEqual(ProbeFixture181.counts.scoped, 1)
        await client.cancel()
    }
}
