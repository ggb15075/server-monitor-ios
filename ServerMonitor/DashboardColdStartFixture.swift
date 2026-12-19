#if DEBUG
import Foundation

/// UI tests use the real store and decoders with an isolated, offline panel.
/// Serve metrics immediately and let the test inspect the first card before
/// returning history and reports. No timers are needed to catch the transition.
final class DashboardColdStartFixture: URLProtocol {
    static let argument = "--test-dashboard-cold"
    @MainActor private static var waiting: [ObjectIdentifier: () -> Void] = [:]
    @MainActor private static var released = false
    @MainActor private static var revision = 0

    @MainActor static func makeStore() -> MonitorStore {
        let panel = "https://fixture.invalid"
        let defaults = UserDefaults(suiteName: "DashboardFixture-" + UUID().uuidString)!
        let client = try! KomariClient(config: PanelConfig(baseURL: panel), token: "", protocolClass: Self.self)
        let history = FujianTarget.all.enumerated().map { index, target in
            let sample = PingSample(id: "cached-\(index)", time: Date().addingTimeInterval(-40),
                                    value: Double(70 + index))
            return PingSeries(id: String(index + 1), name: target.name, kind: "icmp",
                              latestMilliseconds: sample.value, lossPercent: 0, samples: [sample])
        }
        let archive = FujianProbeArchive(scope: FujianProbeArchive.owner(panel: panel, token: ""),
                                         entries: ["fixture": history])
        defaults.set(try! JSONEncoder().encode(archive), forKey: "monitor.fujian-history.v1")
        return MonitorStore(testClient: client, defaults: defaults, panel: panel)
    }

    @MainActor static func releaseResponses() {
        released = true
        let callbacks = waiting
        waiting.removeAll()
        for callback in callbacks.values { callback() }
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    private func operation() -> String? {
        guard let url = request.url, url.host == "fixture.invalid" else { return nil }
        if request.httpMethod == "GET" { return url.lastPathComponent }
        guard url.path == "/api/rpc2" else { return nil }
        let json: Any?
        if let body = request.httpBody {
            json = try? JSONSerialization.jsonObject(with: body)
        } else if let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            json = try? JSONSerialization.jsonObject(with: stream, options: [])
        } else {
            return nil
        }
        return (json as? [String: Any])?["method"] as? String
    }

    override func startLoading() {
        let method = operation()
        DispatchQueue.main.async {
            if !Self.released && (method == "common:getRecords" || method == "status") {
                Self.waiting[ObjectIdentifier(self)] = { self.respond(to: method) }
            } else {
                self.respond(to: method)
            }
        }
    }

    override func stopLoading() {
        let id = ObjectIdentifier(self)
        DispatchQueue.main.async { Self.waiting[id] = nil }
    }

    @MainActor private func respond(to method: String?) {
        let now = Date()
        let timestamp = ISO8601DateFormatter().string(from: now)
        let tasks: [[String: Any]] = FujianTarget.all.enumerated().map {
            ["id": $0.offset + 1, "name": $0.element.name, "type": "icmp", "clients": ["fixture"]]
        }
        let body: [String: Any]
        switch method {
        case "common:getNodes":
            let old = #"[yunshao-route-v1]{"schema":1,"checked_at":"2020-01-01T00:00:00Z","direction":"return","ip_version":"4","paths":[{"carrier":"电信","target":"fixture","reached_target":false}]}[/yunshao-route-v1]"#
            let node: [String: Any] = ["name": "阿里云", "region": "CN", "public_remark": old,
                                       "traffic_limit": 109_951_162_777_600, "traffic_limit_type": "sum"]
            body = ["result": ["fixture": node]]
        case "common:getNodesLatestStatus":
            let metrics: [String: Any] = ["online": true, "cpu": 38, "net_total_up": 6_291_456,
                                          "net_total_down": 12_582_912]
            body = ["result": ["fixture": metrics]]
        case "public:getPublicPingTasks":
            body = ["result": tasks]
        case "common:getRecords":
            let records: [[String: Any]] = tasks.indices.map {
                ["task_id": $0 + 1, "client": "fixture", "time": timestamp, "value": 10 + $0]
            }
            body = ["result": ["tasks": tasks, "records": records]]
        case "ip-quality":
            body = ["status": "success", "can_run": true, "nodes": [:]]
        case "status":
            // Each successful refresh must reach the UI, even after a background transition.
            Self.revision += 1
            let rows: [[String: Any]] = TCPQualityReport.carriers.map {
                ["province": "浙江", "carrier": $0, "status": "ok", "loss_pct": 0, "rtt_ms": 9,
                 "route": "163-\(Self.revision)"]
            }
            let tcp: [String: Any] = ["checked_at": timestamp, "rows": rows]
            let traffic: [String: Any] = ["source": "manual", "state": "unlimited",
                                          "measured_at": Int(now.timeIntervalSince1970)]
            body = ["status": "success", "can_run": true, "jobs": [],
                    "traffic_reports": ["fixture": traffic], "tcpquality_reports": ["fixture": tcp]]
        default:
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }
}
#endif
