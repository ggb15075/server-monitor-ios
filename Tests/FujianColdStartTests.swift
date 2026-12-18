import Foundation
import XCTest
@testable import ServerMonitor

private final class FujianPanelFixture: URLProtocol {
    private static let lock = NSLock()
    private static var calls: [(String, String?)] = []
    private static let measured = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-20))
    private static let ids = ["covered", "cn2", "unassigned"]

    static func reset() {
        lock.lock(); defer { lock.unlock() }
        calls = []
    }

    static var log: [(String, String?)] {
        lock.lock(); defer { lock.unlock() }
        return calls
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private func payload() -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while true {
            let count = stream.read(&buffer, maxLength: 4096)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }

    override func startLoading() {
        guard let data = try? JSONSerialization.jsonObject(with: payload()) as? [String: Any],
              let method = data["method"] as? String else {
            client?.urlProtocol(self, didFailWithError: URLError(.cannotDecodeRawData))
            return
        }
        let params = data["params"] as? [String: Any]
        let id = params?["uuid"] as? String
        Self.lock.lock()
        Self.calls.append((method, id))
        Self.lock.unlock()
        let tasks: [[String: Any]] = FujianTarget.all.enumerated().map {
            ["id": $0.offset + 1, "name": $0.element.name, "type": "icmp", "clients": ["covered", "cn2"]]
        }
        func record(_ name: String, _ id: Int, _ value: Int) -> [String: Any] {
            ["task_id": id, "time": Self.measured, "value": value, "client": name]
        }
        let result: Any
        switch method {
        case "common:getNodes":
            result = Dictionary(uniqueKeysWithValues: Self.ids.map { ($0, ["name": $0]) })
        case "common:getNodesLatestStatus":
            let summaries = Dictionary(uniqueKeysWithValues: FujianTarget.all.enumerated().map {
                (String($0.offset + 1), ["name": $0.element.name, "latest": 999, "loss": 0] as [String: Any])
            })
            result = Dictionary(uniqueKeysWithValues: Self.ids.map {
                ($0, ["online": true, "cpu": 24, "ping": summaries] as [String: Any])
            })
        case "public:getPublicPingTasks":
            result = tasks
        case "common:getRecords":
            guard params?["type"] as? String == "ping", params?["hours"] as? Int == 1 else {
                client?.urlProtocol(self, didFailWithError: URLError(.badURL)); return
            }
            if let id {
                guard id == "cn2", params?["maxCount"] as? Int == 480 else {
                    client?.urlProtocol(self, didFailWithError: URLError(.badURL)); return
                }
                // The nil entry for the third carrier is deliberate: never use the
                // success-only latest status value when history has no actual sample.
                result = ["records": [record(id, 2, -1), record("unassigned", 3, 500)]]
            } else {
                result = ["records": [record("covered", 1, 11), record("covered", 2, 12),
                                      record("covered", 3, 13), record("cn2", 1, 50)], "tasks": tasks]
            }
        default:
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if let output = try? JSONSerialization.data(withJSONObject: ["result": result]) {
            client?.urlProtocol(self, didLoad: output)
            client?.urlProtocolDidFinishLoading(self)
        } else {
            client?.urlProtocol(self, didFailWithError: URLError(.cannotDecodeContentData))
        }
    }

    override func stopLoading() {}
}

private actor ProbePartials {
    var values: [ProbeRefresh] = []
    func record(_ partial: ProbeRefresh) { values.append(partial) }
}

final class FujianColdStartTests: XCTestCase {
    func testColdCardBackfillsOnlyAnAssignedNodeAndNeverStartsProbes() async throws {
        FujianPanelFixture.reset()
        let client = try KomariClient(config: PanelConfig(baseURL: "https://fixture.invalid"),
                                      token: "", protocolClass: FujianPanelFixture.self)
        let live = try await client.snapshot(includeProbes: false)
        XCTAssertEqual(live.nodes.count, 3)
        XCTAssertTrue(live.nodes.allSatisfy { $0.probeReadState == .loading })
        XCTAssertTrue(live.nodes.allSatisfy { $0.pings.allSatisfy { $0.samples.isEmpty && $0.latestMilliseconds == nil } })
        let partials = ProbePartials()
        let refresh = try await client.refreshProbes { await partials.record($0) }
        let update = try XCTUnwrap(refresh)
        let early = await partials.values.first
        XCTAssertEqual(early?.series["covered"]?.first?.latestMilliseconds, 11)
        XCTAssertNil(early?.series["cn2"])
        let cn2 = try XCTUnwrap(update.series["cn2"])
        XCTAssertEqual(cn2.first(where: { $0.id == "1" })?.latestMilliseconds, 50)
        XCTAssertEqual(cn2.first(where: { $0.id == "1" })?.lossPercent, 0)
        XCTAssertEqual(cn2.first(where: { $0.id == "2" })?.latestMilliseconds, -1)
        XCTAssertNil(cn2.first(where: { $0.id == "3" })?.latestMilliseconds)
        XCTAssertTrue(update.series["unassigned"]?.allSatisfy { $0.samples.isEmpty } == true)
        XCTAssertEqual(update.state["cn2"], .ready)
        XCTAssertNil(update.warning)
        XCTAssertEqual(FujianPanelFixture.log.compactMap { $0.1 }, ["cn2"])
        XCTAssertTrue(FujianPanelFixture.log.allSatisfy {
            $0.0 == "common:getNodes" || $0.0 == "common:getNodesLatestStatus"
                || $0.0 == "common:getRecords" || $0.0 == "public:getPublicPingTasks"
        })
        let later = try await client.snapshot(includeProbes: false)
        XCTAssertEqual(later.nodes.first(where: { $0.id == "cn2" })?.pings.first?.latestMilliseconds, 50)
        XCTAssertEqual(later.nodes.first(where: { $0.id == "cn2" })?.cpuPercent, 24)
        await client.cancel()
    }

    func testArchiveUsesExactPanelAndIdentityPreservesZerosAndExpiresGenuineSamples() throws {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let recent = PingSample(id: "measured", time: now.addingTimeInterval(-30), value: 0)
        let series = PingSeries(id: "1", name: FujianTarget.all[0].name, kind: "icmp",
                                latestMilliseconds: 999, lossPercent: 0, samples: [recent])
        let cached = try XCTUnwrap(FujianProbeArchive.cacheable([series], at: now).first)
        XCTAssertEqual(cached.latestMilliseconds, 0)
        XCTAssertEqual(cached.lossPercent, 0)
        XCTAssertTrue(FujianProbeArchive.cacheable([cached], at: now.addingTimeInterval(3601)).isEmpty)
        let owner = FujianProbeArchive.owner(panel: "https://admin.example", token: "first")
        XCTAssertNotEqual(owner, FujianProbeArchive.owner(panel: "https://admin.example", token: "second"))
        XCTAssertNotEqual(owner, FujianProbeArchive.owner(panel: "https://other.example", token: "first"))
        XCTAssertFalse(owner.contains("admin"))
        XCTAssertFalse(owner.contains("first"))
        let node = ServerNode(id: "cache", name: "cache", pings: [cached], probeReadState: .stale)
        XCTAssertTrue(FujianProbes(node: node, report: nil, now: now).hasOldSamples)
        let persisted = FujianProbeArchive(scope: owner, entries: ["cache": [cached]])
        let restored = try JSONDecoder().decode(FujianProbeArchive.self, from: JSONEncoder().encode(persisted))
        XCTAssertEqual(restored.scope, owner)
        XCTAssertEqual(restored.entries["cache"], [cached])
    }
}
