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
    @Published private(set) var trafficReports: [String: TrafficReport] = [:]
    @Published private(set) var trafficReportsTruncated = false
    @Published private(set) var canCalibrate = false
    @Published private(set) var cityQuality: [String: IPQualityNode] = [:]
    private var citiesUpdatedAt: Date?
    // A missing row is meaningful only after the corresponding read finished.
    // Older panels can omit an entire extension and retain their legacy summary.
    @Published private(set) var dashboardReportState: DashboardReportState = .loading
    private struct Coverage: Equatable {
        var traffic: DashboardReportState
        var route: DashboardReportState

        init(_ state: DashboardReportState) {
            traffic = state
            route = state
        }

        init(_ response: RouteStatusResponse) {
            if response.canRun, let reports = response.trafficReports {
                traffic = reports.values == nil ? .failed : .empty
            } else {
                traffic = .ready
            }
            route = response.tcpqualityReports == nil ? .ready : .empty
        }
    }
    @Published private var coverage = Coverage(.loading)
    @Published private var detailCoverage: [String: Coverage] = [:]
    private var retryReportsAfter: Date?

    func trafficReportState(for id: String) -> DashboardReportState {
        let state = (detailCoverage[id] ?? coverage).traffic
        return state == .empty && trafficReports[id] != nil ? .ready : state
    }

    func routeReportState(for id: String) -> DashboardReportState {
        let state = (detailCoverage[id] ?? coverage).route
        return state == .empty && tcpReports[id] != nil ? .ready : state
    }

    private func resetReportReads(_ state: DashboardReportState) {
        dashboardReportState = state
        coverage = Coverage(state)
        if !detailCoverage.isEmpty { detailCoverage = [:] }
        retryReportsAfter = nil
    }

    private let defaults: UserDefaults
    private let configKey = "monitor.panel.v1"
    private let probeCacheKey = "monitor.fujian-history.v1"
    private var probeCacheOwner: String?
    private var savedProbes: [String: [PingSeries]] = [:]
    private var client: KomariClient?
    private var pollingTask: Task<Void, Never>?
    private var refreshTask: Task<MonitorSnapshot, Error>?
    private var probeTask: Task<Void, Never>?
    private var summariesTask: Task<Void, Never>?
    private var citiesTask: Task<Void, Never>?
    // Scrolling to the app switcher suspends requests, not the authenticated panel.
    private var connection = UUID()
    private var generation = UUID()
    private var active = false
#if DEBUG
    var liveDemoEnabled = false
    private(set) var demoTick = 0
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
            let token = KeychainStore.read(account: url.absoluteString)
            client = try? KomariClient(config: normalized, token: token)
            setProbeCacheScope(panel: url.absoluteString, token: token)
        }
    }

#if DEBUG
    init(testClient: KomariClient, defaults: UserDefaults, panel: String? = nil, token: String = "") {
        self.defaults = defaults
        client = testClient
        if let panel {
            config.baseURL = panel
            setProbeCacheScope(panel: panel, token: token)
        }
    }
#endif

    deinit {
        pollingTask?.cancel()
        refreshTask?.cancel()
        probeTask?.cancel()
        summariesTask?.cancel()
        citiesTask?.cancel()
    }

    var storedToken: String {
        guard let url = try? config.validatedURL() else { return "" }
        return KeychainStore.read(account: url.absoluteString)
    }

    /// Changes when the panel/session changes so detail tasks discard previous credentials and data.
    var connectionID: String { connection.uuidString }

    func testConnection(_ config: PanelConfig, token: String) async throws -> Int {
        let candidate = try KomariClient(config: config, token: token)
        do {
            let result = try await candidate.snapshot(includeProbes: false)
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
            let snapshot = try await candidate.snapshot(includeProbes: false)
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
            trafficReports = [:]
            trafficReportsTruncated = false
            canCalibrate = false
            tcpSummaryStale = false
            setProbeCacheScope(panel: normalized.baseURL, token: token)
            nodes = withSavedProbes(snapshot.nodes)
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

    func refresh(forceProbes: Bool = false) async {
        guard active, !Task.isCancelled else { return }
#if DEBUG
        if isDemo && liveDemoEnabled {
            advanceLiveDemo()
            return
        }
#endif
        guard !isDemo, let client = client, refreshTask == nil else { return }
        let requestGeneration = generation
        if let due = retryReportsAfter, Date() >= due { requestDashboardReports() }
        let prefetch = probeTask == nil
        let task = Task {
            try await client.snapshot(includeProbes: false, prefetchProbes: prefetch,
                                      forceProbes: prefetch && forceProbes, probeSessionID: requestGeneration)
        }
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
            let current = withSavedProbes(result.nodes)
            if nodes != current { nodes = current }
            if warningMessage != result.pingWarning { warningMessage = result.pingWarning }
            if errorMessage != nil { errorMessage = nil }
            lastUpdated = Date()
            startProbeRefresh(client)
        } catch {
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            let message = Self.friendlyError(error)
            if errorMessage != message { errorMessage = message }
            // Retained data is explicitly stale: never continue showing an unverified online badge.
            if case MonitorError.unauthorized = error {
                probeTask?.cancel()
                summariesTask?.cancel()
                citiesTask?.cancel()
                savedProbes = [:]
                defaults.removeObject(forKey: probeCacheKey)
                clearCities()
                tcpReports = [:]
                invalidateTraffic(error)
                resetReportReads(.failed)
                retryReportsAfter = Date().addingTimeInterval(15)
                nodes = []
            } else if nodes.contains(where: \.isOnline) {
                nodes = nodes.map { var node = $0; node.isOnline = false
                    if node.pings.contains(where: { !$0.samples.isEmpty }) { node.probeReadState = .failed }
                    return node }
            }
        }
    }

    private func startProbeRefresh(_ client: KomariClient) {
        guard probeTask == nil else { return }
        let ticket = generation
        probeTask = Task { [weak self] in
            let update = try? await client.refreshProbes { [weak self] partial in
                await self?.applyProbeRefresh(partial, generation: ticket)
            }
            guard let self, self.generation == ticket else { return }
            self.probeTask = nil
            if let update { self.applyProbeRefresh(update, generation: ticket) }
        }
    }

    private func applyProbeRefresh(_ update: ProbeRefresh, generation ticket: UUID) {
        guard generation == ticket, !Task.isCancelled else { return }
        var current = nodes
        let before = savedProbes
        if update.accessDenied { savedProbes = [:] }
        for index in current.indices {
            let id = current[index].id
            guard let series = update.series[id] else { continue }
            current[index].pings = series
            current[index].probeReadState = update.state[id] ?? .unavailable
            if current[index].probeReadState == .empty { savedProbes[id] = nil }
            if !update.accessDenied && current[index].probeReadState == .ready && probeCacheOwner != nil {
                let genuine = FujianProbeArchive.cacheable(series, at: Date())
                savedProbes[id] = genuine.isEmpty ? nil : genuine
            }
        }
        if savedProbes != before { persistProbeCache() }
        current = withSavedProbes(current)
        if current != nodes { nodes = current }
        if warningMessage != update.warning { warningMessage = update.warning }
    }

    private func setProbeCacheScope(panel: String, token: String) {
        let owner = FujianProbeArchive.owner(panel: panel, token: token)
        probeCacheOwner = owner
        guard let data = defaults.data(forKey: probeCacheKey),
              data.count <= FujianProbeArchive.maxBytes,
              let saved = try? JSONDecoder().decode(FujianProbeArchive.self, from: data), saved.scope == owner else {
            savedProbes = [:]
            defaults.removeObject(forKey: probeCacheKey)
            return
        }
        savedProbes = saved.entries
    }

    private func withSavedProbes(_ readings: [ServerNode], now: Date = Date()) -> [ServerNode] {
        guard probeCacheOwner != nil, !savedProbes.isEmpty else { return readings }
        return readings.map { reading in
            var node = reading
            guard node.probeReadState == .loading || node.probeReadState == .failed,
                  let current = savedProbes[node.id],
                  !node.pings.contains(where: { !$0.samples.isEmpty }) else { return node }
            let valid = FujianProbeArchive.cacheable(current, at: now)
            guard !valid.isEmpty else { return node }
            // Cache provenance and sample age are independent. Keep .loading
            // or .failed here. The chart derives actual expiry from timestamps.
            node.pings = valid
            return node
        }
    }

    private func persistProbeCache() {
        guard let owner = probeCacheOwner else { return }
        let now = Date()
        let visible = Set(nodes.map(\.id))
        let limited = savedProbes.keys.filter(visible.contains).sorted().prefix(24)
        let entries = limited.reduce(into: [String: [PingSeries]]()) { result, id in
            let values = FujianProbeArchive.cacheable(savedProbes[id] ?? [], at: now)
            if !values.isEmpty { result[id] = values }
        }
        savedProbes = entries
        guard !entries.isEmpty,
              let data = try? JSONEncoder().encode(FujianProbeArchive(scope: owner, entries: entries)),
              data.count <= FujianProbeArchive.maxBytes else {
            defaults.removeObject(forKey: probeCacheKey)
            return
        }
        defaults.set(data, forKey: probeCacheKey)
    }

    // Share report reads between the timer, pull to refresh and the toolbar.
    // UIRefreshControl only waits for live metrics.
    func requestDashboardReports(forceCities: Bool = false) {
        guard active, !isDemo, client != nil, !Task.isCancelled else { return }
        let ticket = generation
        if summariesTask == nil {
            summariesTask = Task { [weak self] in
                await self?.refreshTCPSummaries()
                if self?.generation == ticket { self?.summariesTask = nil }
            }
        }
        if citiesTask == nil {
            citiesTask = Task { [weak self] in
                await self?.refreshCities(force: forceCities)
                if self?.generation == ticket { self?.citiesTask = nil }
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
        let ticket = generation
        let samples = try await client.history(nodeID: nodeID)
        guard ticket == generation, !Task.isCancelled else { throw CancellationError() }
        return samples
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
            let truncated = status.canRun && status.trafficReportsTruncated == true
            if trafficReportsTruncated != truncated { trafficReportsTruncated = truncated }
            updateTraffic(status.trafficReports, admin: status.canRun)
            let next = Coverage(status)
            if coverage != next { coverage = next }
            if !detailCoverage.isEmpty { detailCoverage = [:] }
            if dashboardReportState != .ready { dashboardReportState = .ready }
            retryReportsAfter = next.traffic == .failed ? Date().addingTimeInterval(15) : nil
            if tcpSummaryStale { tcpSummaryStale = false }
        } catch {
            guard generation == requestGeneration, !Task.isCancelled else { return }
            if case MonitorError.unauthorized = error, !tcpReports.isEmpty { tcpReports = [:] }
            invalidateTraffic(error)
            resetReportReads(.failed)
            retryReportsAfter = Date().addingTimeInterval(15)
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

    func runSpeedTest(nodeID: String, options: SpeedOptions, requestID: UUID) async throws -> RouteRunResponse {
        guard !isDemo, let client, options.isValid else { throw MonitorError.invalidResponse }
        let requestGeneration = generation
        let result = try await client.runSpeedTest(nodeID: nodeID, options: options, requestID: requestID)
        guard generation == requestGeneration, !Task.isCancelled else { throw CancellationError() }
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
            invalidateTraffic(error, nodeID: nodeID)
            if case MonitorError.unauthorized = error {
                tcpReports = [:]
                resetReportReads(.failed)
            } else {
                detailCoverage[nodeID] = Coverage(.failed)
            }
            retryReportsAfter = Date().addingTimeInterval(15)
            throw error
        }
        guard requestGeneration == generation, !Task.isCancelled else { throw CancellationError() }
        if tcpReports[nodeID] != result.tcpqualityReports?[nodeID] {
            tcpReports[nodeID] = result.tcpqualityReports?[nodeID]
        }
        updateTraffic(result.trafficReports, admin: result.canRun, nodeID: nodeID)
        let next = Coverage(result)
        if detailCoverage[nodeID] != next { detailCoverage[nodeID] = next }
        return result
    }

    func calibrate(nodeID: String, calibration: TrafficCalibration, connection: String) async throws {
        guard let client, !isDemo, connectionID == connection, canCalibrate,
              trafficReports[nodeID]?.allowsCalibration == true else { throw MonitorError.unauthorized }
        try await client.calibrate(nodeID: nodeID, calibration: calibration)
        guard connectionID == connection else { throw CancellationError() }
        _ = try? await fetchRouteStatus(nodeID: nodeID)
    }

    private func updateTraffic(_ reports: TrafficReports?, admin: Bool, nodeID: String? = nil) {
        let permitted = admin && reports?.values != nil
        if canCalibrate != permitted { canCalibrate = permitted }
        if !admin {
            trafficReportsTruncated = false
            if !trafficReports.isEmpty { trafficReports = [:] }
            return
        }
        // Older hubs omit the extension. Corrupt data should never look like a fresh reading.
        if let reports, reports.values == nil {
            invalidateTraffic(MonitorError.invalidResponse, nodeID: nodeID)
            return
        }
        let values = reports?.values ?? [:]
        if let nodeID {
            if trafficReports[nodeID] != values[nodeID] { trafficReports[nodeID] = values[nodeID] }
        } else {
            // A summary page intentionally omits nodes beyond the first 32.
            // Keep any detail fetched for those nodes until the next full response.
            var updated = values
            if trafficReportsTruncated {
                let visible = Set(nodes.map(\.id))
                for (key, report) in trafficReports where visible.contains(key) && values[key] == nil {
                    updated[key] = report.staleCopy
                }
            }
            if trafficReports != updated { trafficReports = updated }
        }
    }

    private func invalidateTraffic(_ error: Error, nodeID: String? = nil) {
        if case MonitorError.unauthorized = error {
            canCalibrate = false
            trafficReportsTruncated = false
            trafficReports = [:]
        } else if let nodeID {
            if let report = trafficReports[nodeID], report.state != .stale {
                trafficReports[nodeID] = report.staleCopy
            }
        } else {
            let stale = trafficReports.mapValues(\.staleCopy)
            if trafficReports != stale { trafficReports = stale }
        }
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
        else { stopCurrentRequests(changingPanel: false) }
    }

    func useDemo() {
        stopCurrentRequests()
        isDemo = true
        resetReportReads(.ready)
        clearCities()
        nodes = DemoData.nodes
        tcpSummaryStale = false
        tcpReports = ["demo-los-angeles": DemoData.tcpQuality]
        let now = Int(Date().timeIntervalSince1970)
        trafficReports = [
            "demo-los-angeles-2": TrafficReport(source: .vnstat, state: .estimated, measuredAt: now,
                                                 usedBytes: 38_860_000_000, limitBytes: 400_000_000_000,
                                                 nextReset: now + 864_000, unitBase: 1000),
            "demo-shanghai": TrafficReport(source: .manual, state: .unlimited, measuredAt: now)
        ]
        canCalibrate = false
        trafficReportsTruncated = false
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
        probeCacheOwner = nil
        savedProbes = [:]
        defaults.removeObject(forKey: probeCacheKey)
        clearCities()
        nodes = []
        tcpReports = [:]
        canCalibrate = false
        trafficReports = [:]
        trafficReportsTruncated = false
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
        // Launch report reads before the first metrics suspension. All three
        // streams are independent, so slow history cannot block live cards.
        requestDashboardReports()
        pollingTask = Task { [weak self] in
            var firstRead = true
            while !Task.isCancelled {
                await self?.refresh(forceProbes: firstRead)
                firstRead = false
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

    private func stopCurrentRequests(changingPanel: Bool = true) {
        if changingPanel {
            connection = UUID()
            resetReportReads(.loading)
        }
        generation = UUID()
        probeTask?.cancel()
        probeTask = nil
        summariesTask?.cancel()
        summariesTask = nil
        citiesTask?.cancel()
        citiesTask = nil
        pollingTask?.cancel()
        pollingTask = nil
        refreshTask?.cancel()
        refreshTask = nil
        if isLoading { isLoading = false }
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
