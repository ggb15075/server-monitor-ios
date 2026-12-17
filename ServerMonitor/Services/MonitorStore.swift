import Foundation
import Combine

@MainActor
final class MonitorStore: ObservableObject {
    @Published private(set) var config = PanelConfig()
    @Published private(set) var nodes: [ServerNode] = []
    @Published private(set) var isLoading = false
    @Published private(set) var errorMessage: String?
    @Published private(set) var warningMessage: String?
    @Published private(set) var lastUpdated: Date?
    @Published private(set) var isDemo = false
    @Published private(set) var tcpReports: [String: TCPQualityReport] = [:]
    @Published private(set) var tcpSummaryStale = false
    @Published private(set) var cityQuality: [String: IPQualityNode] = [:]
    private var citiesUpdatedAt: Date?

    private let defaults: UserDefaults
    private let configKey = "monitor.panel.v1"
    private var client: KomariClient?
    private var pollingTask: Task<Void, Never>?
    private var refreshTask: Task<MonitorSnapshot, Error>?
    private var generation = UUID()
    private var active = false
#if DEBUG
    var liveDemoEnabled = false
    private var demoTick = 0
#endif

    init(defaults: UserDefaults = .standard, demo: Bool = false) {
        self.defaults = defaults
        if demo {
            useDemo()
            return
        }
        if let data = defaults.data(forKey: configKey),
           let saved = try? JSONDecoder().decode(PanelConfig.self, from: data),
           let url = try? saved.validatedURL() {
            var normalized = saved
            normalized.refreshInterval = saved.refreshInterval.isFinite ? min(60, max(3, saved.refreshInterval)) : 5
            config = normalized
            client = try? KomariClient(config: normalized, token: KeychainStore.read(account: url.absoluteString))
        }
    }

    deinit {
        pollingTask?.cancel()
        refreshTask?.cancel()
    }

    var storedToken: String {
        guard let url = try? config.validatedURL() else { return "" }
        return KeychainStore.read(account: url.absoluteString)
    }

    /// Changes when the panel/session changes so detail tasks discard previous credentials and data.
    var connectionID: String { generation.uuidString }

    func testConnection(_ config: PanelConfig, token: String) async throws -> Int {
        let candidate = try KomariClient(config: config, token: token)
        do {
            let result = try await candidate.snapshot()
            await candidate.cancel()
            return result.nodes.count
        } catch {
            await candidate.cancel()
            throw error
        }
    }

    func configure(_ newConfig: PanelConfig, token: String) async throws {
        var normalized = newConfig
        normalized.baseURL = try newConfig.validatedURL().absoluteString
        normalized.name = newConfig.name.trimmingCharacters(in: .whitespacesAndNewlines)
        if normalized.name.isEmpty { normalized.name = "我的面板" }
        normalized.refreshInterval = newConfig.refreshInterval.isFinite ? min(60, max(3, newConfig.refreshInterval)) : 5
        let candidate = try KomariClient(config: normalized, token: token)
        do {
            let snapshot = try await candidate.snapshot()
            try Task.checkCancellation()
            try KeychainStore.save(token.trimmingCharacters(in: .whitespacesAndNewlines), account: normalized.baseURL)
            let persisted = try JSONEncoder().encode(normalized)
            stopCurrentRequests()
            let oldClient = client
            client = candidate
            config = normalized
            isDemo = false
            clearCities()
            tcpReports = [:]
            tcpSummaryStale = false
            nodes = snapshot.nodes
            warningMessage = snapshot.pingWarning
            errorMessage = nil
            lastUpdated = Date()
            defaults.set(persisted, forKey: configKey)
            if let oldClient = oldClient { await oldClient.cancel() }
            if active { startPolling() }
        } catch {
            await candidate.cancel()
            throw error
        }
    }

    func refresh() async {
#if DEBUG
        if isDemo && liveDemoEnabled {
            advanceLiveDemo()
            return
        }
#endif
        guard !isDemo, let client = client, refreshTask == nil else { return }
        let requestGeneration = generation
        let task = Task { try await client.snapshot() }
        refreshTask = task
        isLoading = true
        defer {
            if generation == requestGeneration {
                refreshTask = nil
                isLoading = false
            }
        }
        do {
            let result = try await withTaskCancellationHandler(operation: { try await task.value }, onCancel: { task.cancel() })
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if nodes != result.nodes { nodes = result.nodes }
            if warningMessage != result.pingWarning { warningMessage = result.pingWarning }
            if errorMessage != nil { errorMessage = nil }
            lastUpdated = Date()
        } catch {
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            let message = Self.friendlyError(error)
            if errorMessage != message { errorMessage = message }
            // Retained data is explicitly stale: never continue showing an unverified online badge.
            if nodes.contains(where: \.isOnline) {
                nodes = nodes.map { var node = $0; node.isOnline = false; return node }
            }
        }
    }

    func enableFujianProbes() async throws -> Int {
        guard !isDemo, let client, errorMessage == nil else { throw FujianSetupError.adminRequired }
        let requestGeneration = generation
        let count = try await client.enableFujianProbes(nodeIDs: nodes.map(\.id))
        guard requestGeneration == generation, !Task.isCancelled else { throw CancellationError() }
        await refresh()
        return count
    }

    func fetchHistory(nodeID: String) async throws -> [MetricSample] {
        if isDemo { return DemoData.history(nodeID: nodeID) }
        guard let client = client else { return [] }
        return try await client.history(nodeID: nodeID)
    }

    // One read of the panel's existing IP reports, never a new geolocation request per card.
    func refreshCities(force: Bool = false) async {
        guard !isDemo, let client, !Task.isCancelled else { return }
        if !force, let citiesUpdatedAt, Date().timeIntervalSince(citiesUpdatedAt) < 900 { return }
        let requestGeneration = generation
        do {
            let response = try await client.ipQuality()
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if cityQuality != response.nodes { cityQuality = response.nodes }
            citiesUpdatedAt = Date()
        } catch {
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if case MonitorError.unauthorized = error { clearCities() }
        }
    }

    private func clearCities() {
        if !cityQuality.isEmpty { cityQuality = [:] }
        citiesUpdatedAt = nil
    }

    // Read all visible reports once per dashboard update, independently of live metrics.
    func refreshTCPSummaries() async {
        guard !isDemo, let client, !Task.isCancelled else { return }
        let requestGeneration = generation
        do {
            let status = try await client.routeStatus()
            guard generation == requestGeneration, !Task.isCancelled else { return }
            let reports = status.tcpqualityReports ?? [:]
            if tcpReports != reports { tcpReports = reports }
            if tcpSummaryStale { tcpSummaryStale = false }
        } catch {
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if case MonitorError.unauthorized = error, !tcpReports.isEmpty { tcpReports = [:] }
            if !tcpSummaryStale { tcpSummaryStale = true }
        }
    }

    func runTCPQuality(nodeID: String) async throws -> RouteRunResponse {
        guard !isDemo, let client else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result = try await client.runTCPQuality(nodeID: nodeID)
        guard generation == requestGeneration else { throw CancellationError() }
        return result
    }

    func fetchRouteStatus(nodeID: String) async throws -> RouteStatusResponse {
        if isDemo { return try DemoData.routeStatus(nodeID: nodeID) }
        guard !isDemo, let client else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result: RouteStatusResponse
        do {
            result = try await client.routeStatus(nodeID: nodeID)
        } catch {
            guard requestGeneration == generation, !Task.isCancelled else { throw CancellationError() }
            if case MonitorError.unauthorized = error { tcpReports[nodeID] = nil }
            throw error
        }
        guard requestGeneration == generation, !Task.isCancelled else { throw CancellationError() }
        if tcpReports[nodeID] != result.tcpqualityReports?[nodeID] {
            tcpReports[nodeID] = result.tcpqualityReports?[nodeID]
        }
        return result
    }

    func fetchIPQuality(nodeID: String) async throws -> IPQualityResponse {
        if isDemo { return try DemoData.ipQuality(nodeID: nodeID) }
        guard !isDemo, let client else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result = try await client.ipQuality(nodeID: nodeID)
        guard requestGeneration == generation, !Task.isCancelled else { throw CancellationError() }
        if cityQuality[nodeID] != result.nodes[nodeID] {
            cityQuality[nodeID] = result.nodes[nodeID]
        }
        return result
    }

    func runNodeQuality(nodeID: String) async throws -> RouteRunResponse {
        guard !isDemo, let client else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result = try await client.runNodeQuality(nodeID: nodeID)
        guard requestGeneration == generation else { throw CancellationError() }
        return result
    }

    func runIPQuality(nodeID: String) async throws -> IPQualityRunResponse {
        guard !isDemo, let client else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result = try await client.runIPQuality(nodeID: nodeID)
        guard requestGeneration == generation else { throw CancellationError() }
        return result
    }

    func setActive(_ value: Bool) {
        guard active != value else { return }
        active = value
        if value { startPolling() }
        else { stopCurrentRequests() }
    }

    func useDemo() {
        stopCurrentRequests()
        isDemo = true
        clearCities()
        nodes = DemoData.nodes
        tcpSummaryStale = false
        tcpReports = ["demo-los-angeles": DemoData.tcpQuality]
        errorMessage = nil
        warningMessage = nil
        lastUpdated = Date()
    }

    func disconnect() {
        stopCurrentRequests()
        if let url = try? config.validatedURL() { KeychainStore.remove(account: url.absoluteString) }
        let oldClient = client
        client = nil
        if let oldClient = oldClient { Task { await oldClient.cancel() } }
        config = PanelConfig()
        clearCities()
        nodes = []
        tcpReports = [:]
        tcpSummaryStale = false
        isDemo = false
        errorMessage = nil
        warningMessage = nil
        lastUpdated = nil
        defaults.removeObject(forKey: configKey)
    }

    private func startPolling() {
        guard active, pollingTask == nil else { return }
#if DEBUG
        if isDemo && liveDemoEnabled {
            pollingTask = Task { [weak self] in
                while !Task.isCancelled {
                    do { try await Task.sleep(nanoseconds: 900_000_000) } catch { return }
                    guard !Task.isCancelled, let self else { return }
                    self.advanceLiveDemo()
                }
            }
            return
        }
#endif
        guard !isDemo, client != nil else { return }
        pollingTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                guard let interval = self?.config.refreshInterval else { return }
                do { try await Task.sleep(nanoseconds: UInt64(interval * 1_000_000_000)) }
                catch { return }
            }
        }
    }

#if DEBUG
    /// Exercise the live dashboard with stable node IDs and a full probe history, without using a panel.
    private func advanceLiveDemo() {
        demoTick += 1
        let now = Date()
        nodes = nodes.enumerated().map { index, item in
            guard item.isOnline else { return item }
            var node = item
            node.cpuPercent = Double((demoTick * 3 + index * 5) % 70) + 0.3
            // Keep most refreshes metric-only, as they are between real probe samples.
            if demoTick % 3 == 0 {
                node.pings = item.pings.map { item in
                    var series = item
                    let value = max(1, (item.latestMilliseconds ?? 50) + Double(demoTick % 8) - 3)
                    series.samples = Array(item.samples.suffix(35)) + [
                        PingSample(id: "\(item.id)-live-\(demoTick)", time: now, value: value)
                    ]
                    series.latestMilliseconds = value
                    series.lossPercent = Double(series.samples.filter { $0.value < 0 }.count) /
                        Double(series.samples.count) * 100
                    return series
                }
            }
            return node
        }
        lastUpdated = now
    }
#endif

    private func stopCurrentRequests() {
        generation = UUID()
        pollingTask?.cancel()
        pollingTask = nil
        refreshTask?.cancel()
        refreshTask = nil
        isLoading = false
    }

    private static func friendlyError(_ error: Error) -> String {
        if let known = error as? MonitorError { return known.localizedDescription }
        if let network = error as? URLError {
            switch network.code {
            case .notConnectedToInternet: return "网络未连接，当前保留上次数据。"
            case .timedOut: return "面板连接超时，当前保留上次数据。"
            case .secureConnectionFailed, .serverCertificateUntrusted, .serverCertificateHasBadDate:
                return "HTTPS 证书验证失败，请检查服务器证书。"
            default: return "无法连接面板，请检查网络、地址和端口。"
            }
        }
        return "数据更新失败，请检查面板连接。"
    }
}
