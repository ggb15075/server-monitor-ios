import Foundation

struct MonitorSnapshot {
    var nodes: [ServerNode]
    var pingWarning: String?
}

private struct DiagnosticEnvelopeStatus: Decodable { var status: String }

/// Do not forward a panel key to another origin, including HTTP redirects.
private final class NoRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

actor KomariClient {
    private let panelURL: URL
    private let url: URL
    private let token: String
    private let session: URLSession
    private let liveSession: URLSession
    private var latestStatuses: [String: KomariStatusDTO] = [:]
    private var pingWarning: String?
    private var pingCache = PingOverview()
    private var pingUpdatedAt: Date?
    private var pingGeneration = UUID()
    private var configuringFujian = false

    init(config: PanelConfig, token: String, protocolClass: URLProtocol.Type? = nil) throws {
        let panelURL = try config.validatedURL()
        self.panelURL = panelURL
        self.url = panelURL.appendingPathComponent("api/rpc2")
        self.token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 20
        configuration.timeoutIntervalForResource = 30
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        if let protocolClass { configuration.protocolClasses = [protocolClass] }
        self.session = URLSession(configuration: configuration, delegate: NoRedirectDelegate(), delegateQueue: nil)
        // A stalled history or report request must not occupy a live connection.
        configuration.timeoutIntervalForRequest = 7
        configuration.timeoutIntervalForResource = 10
        self.liveSession = URLSession(configuration: configuration, delegate: NoRedirectDelegate(), delegateQueue: nil)
    }

    deinit {
        session.invalidateAndCancel()
        liveSession.invalidateAndCancel()
    }

    func cancel() {
        session.invalidateAndCancel()
        liveSession.invalidateAndCancel()
    }

    /// Called only after an administrator opts in. Never update or delete old task IDs.
    func enableFujianProbes(nodeIDs: [String]) async throws -> Int {
        guard !configuringFujian else { throw FujianSetupError.busy }
        guard !token.isEmpty else { throw FujianSetupError.adminRequired }
        let plan = try FujianSetup(nodeIDs: nodeIDs)
        configuringFujian = true
        defer {
            configuringFujian = false
            // A timed-out add may already have succeeded. Also invalidate any
            // concurrent snapshot started before the new tasks were visible.
            pingGeneration = UUID()
            pingCache = PingOverview()
            pingUpdatedAt = nil
        }
        try Task.checkCancellation()
        let tasks: [AdminPingTask]
        do {
            tasks = try await call("admin:getAllPingTasks")
        } catch MonitorError.unauthorized {
            throw FujianSetupError.adminRequired
        }
        let missing = try plan.missingTargets(in: tasks)
        var created = 0
        for target in missing {
            try Task.checkCancellation()
            do {
                let result: CreatedPingTask = try await call("admin:addPingTask", params: target.parameters(clients: plan.clients))
                guard result.taskId > 0 else { throw MonitorError.invalidResponse }
                created += 1
            } catch {
                try Task.checkCancellation()
                if case MonitorError.unauthorized = error {
                    throw FujianSetupError.adminRequired
                }
                throw FujianSetupError.unconfirmed(target.name, created)
            }
        }
        return created
    }

    func snapshot(includeProbes: Bool = true) async throws -> MonitorSnapshot {
        async let metadata: [String: KomariNodeDTO] = call("common:getNodes")
        async let statuses: [String: KomariStatusDTO] = call("common:getNodesLatestStatus")
        let (meta, live) = try await (metadata, statuses)
        try Task.checkCancellation()
        latestStatuses = live
        if includeProbes { _ = try await refreshProbes() }
        try Task.checkCancellation()
        return MonitorSnapshot(nodes: KomariMapper.nodes(meta, statuses: live, pings: pingCache), pingWarning: pingWarning)
    }

    /// Runs independently of the live snapshot. Never replay an earlier CPU or traffic reading.
    func refreshProbes() async throws -> (series: [String: [PingSeries]], warning: String?)? {
        try Task.checkCancellation()
        if pingUpdatedAt.map({ Date().timeIntervalSince($0) >= 60 }) ?? true {
            let generation = pingGeneration
            do {
                async let pingRecords: KomariPingRecordsDTO = call("common:getRecords", params: [
                    "type": "ping", "hours": 1, "maxCount": 6000
                ])
                async let pingTasks: [KomariPingTaskDTO] = call("public:getPublicPingTasks")
                let (records, tasks) = try await (pingRecords, pingTasks)
                guard generation == pingGeneration else { throw CancellationError() }
                var nextCache = PingOverview(records)
                for task in tasks {
                    if let id = task.id { nextCache.tasks[String(id)] = task }
                }
                try Task.checkCancellation()
                pingWarning = nil
                pingCache = nextCache
                pingUpdatedAt = Date()
            } catch is CancellationError {
                throw CancellationError()
            } catch {
                if Task.isCancelled || generation != pingGeneration { throw CancellationError() }
                pingWarning = "实时指标已更新；网络探测历史暂时无法读取，稍后自动重试。"
                // Failed history refresh must not display an earlier window as current.
                pingCache = PingOverview()
                pingUpdatedAt = nil
            }
            let ids = Set(latestStatuses.keys).union(pingCache.records.keys)
                .union(pingCache.tasks.values.flatMap { $0.clients ?? [] })
            var series: [String: [PingSeries]] = [:]
            for id in ids {
                series[id] = KomariMapper.pingSeries(for: id, status: latestStatuses[id], pings: pingCache)
            }
            return (series, pingWarning)
        }
        return nil
    }

    func history(nodeID: String) async throws -> [MetricSample] {
        let dto: KomariHistoryDTO = try await call("common:getRecords", params: [
            "type": "load", "uuid": nodeID, "hours": 1, "maxCount": 180
        ])
        return KomariMapper.history(dto, nodeID: nodeID)
    }

    func routeStatus(nodeID: String? = nil) async throws -> RouteStatusResponse {
        try await diagnostic("status", nodeID: nodeID)
    }

    func calibrate(nodeID: String, calibration: TrafficCalibration) async throws {
        let _: DiagnosticEnvelopeStatus = try await diagnostic("traffic/calibrate",
            body: calibration.parameters(nodeID: nodeID))
    }

    func runTCPQuality(nodeID: String) async throws -> RouteRunResponse {
        try await diagnostic("run", body: ["uuid": nodeID, "direction": "tcpquality"])
    }

    func runSpeedTest(nodeID: String, options: SpeedOptions, requestID: UUID) async throws -> RouteRunResponse {
        try Task.checkCancellation()
        return try await diagnostic("run", body: [
            "uuid": nodeID, "direction": "speedtest", "options": options.parameters,
            "request_id": requestID.uuidString.lowercased()
        ])
    }

    func ipQuality(nodeID: String? = nil) async throws -> IPQualityResponse {
        try await diagnostic("ip-quality", nodeID: nodeID)
    }

    func runNodeQuality(nodeID: String) async throws -> RouteRunResponse {
        try await diagnostic("run", body: ["uuid": nodeID, "direction": "nodequality"])
    }

    func runIPQuality(nodeID: String) async throws -> IPQualityRunResponse {
        try await diagnostic("ip-quality/run", body: ["uuid": nodeID])
    }

    private func diagnostic<T: Decodable>(_ path: String, nodeID: String? = nil,
                                          body: [String: Any]? = nil) async throws -> T {
        guard var parts = URLComponents(url: panelURL.appendingPathComponent("api/yunshao/routes/" + path),
                                        resolvingAgainstBaseURL: false) else { throw MonitorError.invalidURL }
        if let nodeID { parts.queryItems = [URLQueryItem(name: "uuid", value: nodeID)] }
        guard let endpoint = parts.url else { throw MonitorError.invalidURL }
        var request = URLRequest(url: endpoint)
        request.httpMethod = body == nil ? "GET" : "POST"
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if !token.isEmpty { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await session.data(for: request)
        try Task.checkCancellation()
        guard let response = response as? HTTPURLResponse else { throw MonitorError.invalidResponse }
        if [401, 403].contains(response.statusCode) { throw MonitorError.unauthorized }
        guard (200...299).contains(response.statusCode) else { throw MonitorError.http(response.statusCode) }
        return try Self.decodeDiagnostic(T.self, data: data)
    }

    nonisolated static func decodeDiagnostic<T: Decodable>(_ type: T.Type, data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard data.count <= 2 * 1024 * 1024,
              let status = try? decoder.decode(DiagnosticEnvelopeStatus.self, from: data), status.status == "success",
              let value = try? decoder.decode(T.self, from: data) else { throw MonitorError.invalidResponse }
        return value
    }

    private func call<T: Decodable>(_ method: String, params: [String: Any] = [:]) async throws -> T {
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if !token.isEmpty { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        request.httpBody = try JSONSerialization.data(withJSONObject: [
            "jsonrpc": "2.0", "id": UUID().uuidString, "method": method, "params": params
        ])
        try Task.checkCancellation()
        let transport = (method == "common:getNodes" || method == "common:getNodesLatestStatus") ? liveSession : session
        let (data, response) = try await transport.data(for: request)
        try Task.checkCancellation()
        guard let response = response as? HTTPURLResponse else { throw MonitorError.invalidResponse }
        if [401, 403].contains(response.statusCode) { throw MonitorError.unauthorized }
        guard (200...299).contains(response.statusCode) else { throw MonitorError.http(response.statusCode) }
        return try Self.decode(T.self, data: data)
    }

    nonisolated static func decode<T: Decodable>(_ type: T.Type, data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let envelope: RPCEnvelope<T>
        do { envelope = try decoder.decode(RPCEnvelope<T>.self, from: data) }
        catch { throw MonitorError.invalidResponse }
        if let error = envelope.error {
            if [-32040, -32041].contains(error.code) { throw MonitorError.unauthorized }
            throw MonitorError.rpc(error.code)
        }
        guard let value = envelope.result else { throw MonitorError.invalidResponse }
        return value
    }
}
