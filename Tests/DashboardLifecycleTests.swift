import Foundation
import XCTest
@testable import ServerMonitor

/// Intercept every request locally. Only the first two live calls after allowPair
/// finish. History and dashboard reports stay pending until cancellation.
private final class DelayedPanel: URLProtocol {
    private static let lock = NSLock()
    private static var remaining = 0
    private static var pending = 0
    private static var stops = 0
    private var waiting = false

    static func allowPair() {
        lock.lock()
        remaining = 2
        lock.unlock()
    }

    static var counts: (pending: Int, stopped: Int) {
        lock.lock()
        defer { lock.unlock() }
        return (pending, stops)
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private var isLiveRequest: Bool {
        guard request.url?.path.hasSuffix("/api/rpc2") == true else { return false }
        var body = request.httpBody ?? Data()
        if body.isEmpty, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 1024)
            while true {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                body.append(contentsOf: buffer.prefix(count))
            }
        }
        guard let json = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
              let method = json["method"] as? String else { return false }
        return method == "common:getNodes" || method == "common:getNodesLatestStatus"
    }

    override func startLoading() {
        let live = isLiveRequest
        Self.lock.lock()
        guard live, Self.remaining > 0 else {
            waiting = true
            Self.pending += 1
            Self.lock.unlock()
            return
        }
        Self.remaining -= 1
        Self.lock.unlock()
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        let body = #"{"result":{"test":{"online":true,"cpu":38,"name":"Test Node"}}}"#
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {
        Self.lock.lock()
        defer { Self.lock.unlock() }
        if waiting {
            waiting = false
            Self.pending -= 1
            Self.stops += 1
        }
    }
}

final class DashboardLifecycleTests: XCTestCase {
    @MainActor
    func testForegroundResumesWhileOldMetricsProbesAndReportsAreBlocked() async throws {
        let suite = "Lifecycle-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let client = try KomariClient(config: PanelConfig(baseURL: "https://fixture.invalid"),
                                      token: "", protocolClass: DelayedPanel.self)
        let store = MonitorStore(testClient: client, defaults: defaults)
        defer { store.setActive(false) }
        let connection = store.connectionID
        store.setActive(true)
        for _ in 0..<150 where DelayedPanel.counts.pending < 6 {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertTrue(store.isLoading)
        XCTAssertEqual(DelayedPanel.counts.pending, 6)
        store.setActive(false)
        XCTAssertFalse(store.isLoading)
        for _ in 0..<150 where DelayedPanel.counts.pending != 0 {
            try await Task.sleep(nanoseconds: 10_000_000)
        }
        XCTAssertEqual(DelayedPanel.counts.pending, 0)
        XCTAssertGreaterThanOrEqual(DelayedPanel.counts.stopped, 6)
        for _ in 0..<2 {
            let previous = store.lastUpdated
            DelayedPanel.allowPair()
            store.setActive(true)
            store.setActive(true)
            for _ in 0..<150 where store.lastUpdated == previous {
                try await Task.sleep(nanoseconds: 10_000_000)
            }
            XCTAssertNotEqual(store.lastUpdated, previous)
            XCTAssertFalse(store.isLoading)
            XCTAssertEqual(store.nodes.first?.cpuPercent, 38)
            XCTAssertNil(store.errorMessage)
            store.requestDashboardReports(forceCities: true)
            store.requestDashboardReports(forceCities: true)
            for _ in 0..<150 where DelayedPanel.counts.pending < 4 {
                try await Task.sleep(nanoseconds: 10_000_000)
            }
            XCTAssertEqual(DelayedPanel.counts.pending, 4)
            store.setActive(false)
            for _ in 0..<150 where DelayedPanel.counts.pending != 0 {
                try await Task.sleep(nanoseconds: 10_000_000)
            }
            XCTAssertEqual(DelayedPanel.counts.pending, 0)
            XCTAssertEqual(store.connectionID, connection)
            XCTAssertEqual(store.nodes.first?.isOnline, true)
            XCTAssertNil(store.warningMessage)
        }
    }
}
