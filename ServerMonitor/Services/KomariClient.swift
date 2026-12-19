import Foundation

struct MonitorSnapshot {
    var nodes: [ServerNode]
    var pingWarning: String?
}

struct ProbeRefresh: Sendable {
    var series: [String: [PingSeries]]
    var state: [String: ProbeReadState]
    var warning: String?
    var accessDenied: Bool = false
}

private enum ProbeRead<T> {
    case success(T), failed, unauthorized

    var value: T? {
        if case .success(let value) = self { return value }
        return nil
    }

    var denied: Bool {
        if case .unauthorized = self { return true }
        return false
    }
}

/// Start the two panel-wide reads before node IDs are available. Only the
/// matching consumer may publish them, after filtering by visible node IDs.
private struct ProbeFlight {
    typealias Result = (ProbeRead<KomariPingRecordsDTO>, ProbeRead<[KomariPingTaskDTO]>)
    let id = UUID()
    let reads: Task<Result, Never>
    var claimed = false
    var covered: Set<String> = []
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
    private let probeSession: URLSession
    private var latestNodeIDs: Set<String> = []
    private var latestStatuses: [String: KomariStatusDTO] = [:]
    private var pingWarning: String?
    private var pingCache = PingOverview()
    private var pingUpdatedAt: Date?
    private var probeStates: [String: ProbeReadState] = [:]
    private var pingRetryCursor = 0
    private var probeFlight: ProbeFlight?
    private var probeOwner: UUID?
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
        // Read-only probe recovery must never delay live metrics or detail reports.
        configuration.timeoutIntervalForRequest = 5
        configuration.timeoutIntervalForResource = 7
        self.probeSession = URLSession(configuration: configuration, delegate: NoRedirectDelegate(), delegateQueue: nil)
    }

    deinit {
        session.invalidateAndCancel()
        liveSession.invalidateAndCancel()
        probeSession.invalidateAndCancel()
    }

    func cancel() {
        invalidateProbes()
        session.invalidateAndCancel()
        liveSession.invalidateAndCancel()
        probeSession.invalidateAndCancel()
    }

    private func invalidateProbes() {
        probeFlight?.reads.cancel()
        probeFlight = nil
        pingCache = PingOverview()
        pingUpdatedAt = nil
        pingWarning = nil
        probeStates = [:]
        pingRetryCursor = 0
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
            invalidateProbes()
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

    func snapshot(includeProbes: Bool = true, prefetchProbes: Bool = false,
                  forceProbes: Bool = false, probeSessionID: UUID? = nil) async throws -> MonitorSnapshot {
        try Task.checkCancellation()
        if let probeSessionID, probeOwner != probeSessionID {
            // A scene may have stopped in between returning the live snapshot
            // and starting the consumer. Do not reuse an orphaned prefetch.
            probeFlight?.reads.cancel()
            probeFlight = nil
            probeOwner = probeSessionID
        }
        let started = includeProbes || prefetchProbes ? startProbeFlight(force: forceProbes) : nil
        do {
            async let metadata: [String: KomariNodeDTO] = call("common:getNodes")
            async let statuses: [String: KomariStatusDTO] = call("common:getNodesLatestStatus")
            let (meta, live) = try await (metadata, statuses)
            try Task.checkCancellation()
            if let probeSessionID, probeOwner != probeSessionID { throw CancellationError() }
            latestStatuses = live
            latestNodeIDs = Set(meta.keys)
            if includeProbes { _ = try await refreshProbes() }
            try Task.checkCancellation()
            let nodes = KomariMapper.nodes(meta, statuses: live, pings: pingCache).map { item in
                var node = item
                if let flight = probeFlight, !flight.covered.contains(node.id) {
                    node.probeReadState = .loading
                } else {
                    node.probeReadState = probeStates[node.id] ?? .loading
                }
                return node
            }
            return MonitorSnapshot(nodes: nodes, pingWarning: pingWarning)
        } catch {
            if let started, probeFlight?.id == started {
                probeFlight?.reads.cancel()
                probeFlight = nil
            }
            if !Task.isCancelled, probeSessionID == nil || probeOwner == probeSessionID,
               case MonitorError.unauthorized = error {
                latestNodeIDs = []
                latestStatuses = [:]
                invalidateProbes()
            }
            throw error
        }
    }

    @discardableResult
    private func startProbeFlight(force: Bool) -> UUID? {
        if let pending = probeFlight {
            guard pending.reads.isCancelled else { return nil }
            probeFlight = nil
        }
        let retryInterval: TimeInterval = pingWarning == nil ? 60 : 15
        let hasNewNodes = latestNodeIDs.contains(where: { probeStates[$0] == nil })
        guard force || hasNewNodes || (pingUpdatedAt.map({ Date().timeIntervalSince($0) >= retryInterval }) ?? true) else {
            return nil
        }
        let flight = ProbeFlight(reads: Task {
            async let broad = readProbes(KomariPingRecordsDTO.self, method: "common:getRecords",
                parameters: ["type": "ping", "hours": 1, "maxCount": 6000])
            async let configured = readProbes([KomariPingTaskDTO].self, method: "public:getPublicPingTasks")
            return await (broad, configured)
        })
        probeFlight = flight
        return flight.id
    }

    /// The live status endpoint only returns the last *successful* latency.
    /// Read actual stored samples; never request a new probe or substitute the
    /// success-only value for a missing/failed measurement.
    func refreshProbes(onPartial: (@Sendable (ProbeRefresh) async -> Void)? = nil) async throws -> ProbeRefresh? {
        try Task.checkCancellation()
        startProbeFlight(force: false)
        guard let flight = probeFlight, !flight.claimed else { return nil }
        probeFlight?.claimed = true
        defer { if probeFlight?.id == flight.id { probeFlight = nil } }
        return try await withTaskCancellationHandler(operation: {
            try await consumeProbes(flight, onPartial: onPartial)
        }, onCancel: { flight.reads.cancel() })
    }

    private func consumeProbes(_ flight: ProbeFlight,
                               onPartial: (@Sendable (ProbeRefresh) async -> Void)?) async throws -> ProbeRefresh {
        let nodeIDs = latestNodeIDs
        let (history, taskList) = await flight.reads.value
        try Task.checkCancellation()
        guard probeFlight?.id == flight.id else { throw CancellationError() }
        if history.denied || taskList.denied { return denyProbeAccess() }

        var next = await Self.makeOverview(history.value)
        try Task.checkCancellation()
        guard probeFlight?.id == flight.id else { throw CancellationError() }
        let missingTasks = next.tasks.isEmpty && taskList.value == nil
        if missingTasks {
            next.tasks = pingCache.tasks
        }
        for task in taskList.value ?? [] {
            if let id = task.id {
                // An older public response can omit clients; do not erase
                // assignments explicitly returned with the history.
                var merged = task
                if merged.clients == nil { merged.clients = next.tasks[String(id)]?.clients }
                next.tasks[String(id)] = merged
            }
        }
        next.records = next.records.filter { nodeIDs.contains($0.key) }

        let now = Date()
        let missing = nodeIDs.sorted().filter { id in
            let tasks = Self.fujianTaskIDs(nodeID: id, tasks: next.tasks, status: latestStatuses[id])
            return tasks.contains { task in
                next.records[id]?[task]?.last.map { now.timeIntervalSince($0.time) > 300 } ?? true
            }
        }
        let scoped = probeBatch(missing)
        if let onPartial, history.value != nil, !scoped.isEmpty {
            let covered = nodeIDs.subtracting(missing)
            if !covered.isEmpty {
                pingCache.tasks = next.tasks
                probeFlight?.covered = covered
                for id in covered {
                    pingCache.records[id] = next.records[id]
                    probeStates[id] = missingTasks ? .failed : sampleState(id, cache: next)
                }
                let published = Self.makeProbeRefresh(nodeIDs: covered, cache: pingCache, statuses: latestStatuses,
                                                      states: probeStates, warning: pingWarning)
                await onPartial(published)
                try Task.checkCancellation()
                guard probeFlight?.id == flight.id else { throw CancellationError() }
            }
        }
        // Strictly bound parallelism and total requests per refresh; rotate
        // the batch when a larger panel has more uncovered nodes.
        var recoveredNodes: Set<String> = []
        var failedNodes: Set<String> = []
        for offset in stride(from: 0, to: scoped.count, by: 3) {
            try Task.checkCancellation()
            let page = Array(scoped[offset..<min(offset + 3, scoped.count)])
            let denied = await withTaskGroup(of: (String, ProbeRead<KomariPingRecordsDTO>).self) { group in
                for id in page {
                    group.addTask { [self] in
                        let result = await readProbes(KomariPingRecordsDTO.self, method: "common:getRecords",
                            parameters: ["type": "ping", "uuid": id, "hours": 1, "maxCount": 480])
                        return (id, result)
                    }
                }
                for await (id, read) in group {
                    if read.denied { group.cancelAll(); return true }
                    guard let result = read.value else { failedNodes.insert(id); continue }
                    recoveredNodes.insert(id)
                    let scopedRecords = PingOverview(result).records[id, default: [:]]
                    let targets = Self.fujianTaskIDs(nodeID: id, tasks: next.tasks, status: latestStatuses[id])
                    for task in targets where scopedRecords[task] != nil {
                        let rows = scopedRecords[task, default: []]
                        // The broad result may be fresher than this node read.
                        // Keep all genuine timestamps without duplicate history bars.
                        var byID = Dictionary(next.records[id]?[task]?.map { ($0.id, $0) } ?? [],
                                              uniquingKeysWith: { _, new in new })
                        for row in rows { byID[row.id] = row }
                        next.records[id, default: [:]][task] = byID.values.sorted { $0.time < $1.time }
                    }
                }
                return false
            }
            try Task.checkCancellation()
            guard probeFlight?.id == flight.id else { throw CancellationError() }
            if denied { return denyProbeAccess() }
        }
        try Task.checkCancellation()
        guard probeFlight?.id == flight.id else { throw CancellationError() }
        let postponedNodes = Set(missing).subtracting(scoped)
        var states: [String: ProbeReadState] = [:]
        for id in nodeIDs {
            let failed = missingTasks || failedNodes.contains(id) || postponedNodes.contains(id)
                || history.value == nil && !recoveredNodes.contains(id)
            if failed {
                // Only retain recent verified samples for valid, still
                // assigned task IDs; no cross-panel or stale auth cache.
                let tasks = Self.fujianTaskIDs(nodeID: id, tasks: next.tasks, status: latestStatuses[id])
                for task in tasks {
                    let current = next.records[id]?[task]?.last?.time ?? .distantPast
                    if let saved = pingCache.records[id]?[task],
                       let cached = saved.last,
                       now.timeIntervalSince(cached.time) <= 3600,
                       cached.time > current {
                        next.records[id, default: [:]][task] = saved.filter { now.timeIntervalSince($0.time) <= 3600 }
                    }
                }
                states[id] = .failed
            } else {
                states[id] = sampleState(id, cache: next)
            }
        }
        pingWarning = history.value == nil || !failedNodes.isEmpty || !postponedNodes.isEmpty || missingTasks
            ? "部分福建探测历史暂未读取，保留可用记录，稍后自动重试。" : nil
        probeStates = states
        pingCache = next
        pingUpdatedAt = Date()
        return Self.makeProbeRefresh(nodeIDs: nodeIDs, cache: next, statuses: latestStatuses,
                                     states: states, warning: pingWarning)
    }

    // Mapping thousands of dates must not block the client's live-metrics actor.
    private nonisolated static func makeOverview(_ dto: KomariPingRecordsDTO?) async -> PingOverview {
        dto.map(PingOverview.init) ?? PingOverview()
    }

    private func sampleState(_ id: String, cache: PingOverview) -> ProbeReadState {
        let tasks = Self.fujianTaskIDs(nodeID: id, tasks: cache.tasks, status: latestStatuses[id])
        return tasks.contains { !(cache.records[id]?[$0]?.isEmpty ?? true) } ? .ready : .empty
    }

    private func denyProbeAccess() -> ProbeRefresh {
        invalidateProbes()
        pingUpdatedAt = Date()
        pingWarning = "无权读取福建探测历史，请检查连接权限。"
        probeStates = Dictionary(uniqueKeysWithValues: latestNodeIDs.map { ($0, .unavailable) })
        return ProbeRefresh(series: Dictionary(uniqueKeysWithValues: latestNodeIDs.map { ($0, []) }),
                            state: probeStates, warning: pingWarning, accessDenied: true)
    }

    private static func makeProbeRefresh(nodeIDs: Set<String>, cache: PingOverview, statuses: [String: KomariStatusDTO],
                                         states: [String: ProbeReadState], warning: String?) -> ProbeRefresh {
        let series = nodeIDs.reduce(into: [String: [PingSeries]]()) { result, id in
            result[id] = KomariMapper.pingSeries(for: id, status: statuses[id], pings: cache)
        }
        return ProbeRefresh(series: series, state: states, warning: warning)
    }

    private func probeBatch(_ ids: [String]) -> [String] {
        let limit = 9
        guard ids.count > limit else { pingRetryCursor = 0; return ids }
        let first = pingRetryCursor % ids.count
        pingRetryCursor = (first + limit) % ids.count
        return (0..<limit).map { ids[(first + $0) % ids.count] }
    }

    private static func fujianTaskIDs(nodeID: String, tasks: [String: KomariPingTaskDTO],
                                      status: KomariStatusDTO?) -> [String] {
        FujianTarget.all.compactMap { target in
            let matches = tasks.filter { key, task in
                let assigned = task.clients?.contains(nodeID) ?? (status?.ping?[key] != nil)
                return assigned
                    && task.name?.trimmingCharacters(in: .whitespacesAndNewlines) == target.name
                    && (task.type?.lowercased() ?? "icmp") == "icmp"
            }
            return matches.count == 1 ? matches.first?.key : nil
        }
    }

    private func readProbes<T: Decodable>(_ type: T.Type, method: String,
                                           parameters: [String: Any] = [:]) async -> ProbeRead<T> {
        do {
            let result: T = try await call(method, params: parameters, probeHistory: true)
            return .success(result)
        } catch MonitorError.unauthorized {
            return .unauthorized
        } catch {
            return .failed
        }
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

    private func call<T: Decodable>(_ method: String, params: [String: Any] = [:],
                                    probeHistory: Bool = false) async throws -> T {
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if !token.isEmpty { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        request.httpBody = try JSONSerialization.data(withJSONObject: [
            "jsonrpc": "2.0", "id": UUID().uuidString, "method": method, "params": params
        ])
        try Task.checkCancellation()
        let transport = probeHistory ? probeSession :
            (method == "common:getNodes" || method == "common:getNodesLatestStatus") ? liveSession : session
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
