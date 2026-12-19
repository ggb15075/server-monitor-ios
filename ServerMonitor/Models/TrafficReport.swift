import Foundation

extension KeyedDecodingContainer {
    // An older hub omits this key. A current hub sends an explicit null
    // when billing is unavailable while still serving valid route reports.
    func decodeIfPresent(_ type: TrafficReports.Type, forKey key: Key) throws -> TrafficReports? {
        guard contains(key) else { return nil }
        if try decodeNil(forKey: key) { return .unavailable }
        return try decode(type, forKey: key)
    }
}

/// An optional status extension. A malformed row must not disable route or IP diagnostics.
struct TrafficReports: Decodable, Equatable {
    private struct Row: Decodable {
        let report: TrafficReport
        init(from decoder: Decoder) {
            report = (try? TrafficReport(from: decoder)) ?? .invalid
        }
    }

    let values: [String: TrafficReport]?

    static let unavailable = TrafficReports()
    private init() { values = nil }

    init(from decoder: Decoder) {
        // JSONDecoder preserves dictionary keys (including node IDs with underscores)
        // when decoding through its single-value container.
        values = (try? decoder.singleValueContainer().decode([String: Row].self))?.mapValues(\.report)
    }
}

struct TrafficReport: Decodable, Equatable {
    enum Source: String, Decodable { case provider, vnstat, manual, unknown }
    enum State: String, Decodable {
        case verified, unlimited, estimated, uncalibrated, expired, stale, gap, unavailable
    }

    let source: Source
    var state: State
    let measuredAt: Int
    var usedBytes: Double?
    var limitBytes: Double?
    var nextReset: Int?
    var unitBase: Int?
    var rxBytes: Double?
    var txBytes: Double?
    var workerAt: Int?
    var direction: String?
    var monthly: Bool?
    var timezone: String?

    var sampleAt: Int? {
        guard let stamp = (source == .vnstat ? measuredAt : workerAt),
              (1...253_402_300_799).contains(stamp) else { return nil }
        return stamp
    }
    var allowsCalibration: Bool {
        (source == .vnstat || source == .manual) && state != .unlimited
    }

    static let invalid = TrafficReport(source: .unknown, state: .unavailable, measuredAt: 0)

    var staleCopy: Self {
        // An explicitly configured unmetered plan is independent of the polling schedule.
        if source == .manual && state == .unlimited && limitBytes == nil { return self }
        var copy = self
        copy.state = .stale
        return copy
    }

    func displayState(at time: Int) -> State {
        guard source != .unknown, measuredAt > 0, measuredAt <= time + 120 else { return .unavailable }
        if let nextReset, nextReset <= time { return .expired }
        if let nextReset, nextReset > 253_402_300_799 { return .unavailable }
        // Respect the hub's freshness window even while showing cached data on screen.
        if source != .manual && state != .gap && state != .expired &&
            time - measuredAt > (source == .provider ? 3600 : 900) {
            return .stale
        }
        switch state {
        case .unlimited:
            guard limitBytes == nil else { return .unavailable }
            if source == .manual {
                return usedBytes == nil && nextReset == nil ? .unlimited : .unavailable
            }
            return source == .provider ? .unlimited : .unavailable
        case .verified, .estimated, .uncalibrated:
            if state == .uncalibrated && source == .vnstat { return state }
            guard (source == .provider && state == .verified) || (source == .vnstat && state == .estimated)
                    || (source == .manual && state == .uncalibrated),
                  let limit = MetricMath.nonnegative(limitBytes), limit > 0,
                  MetricMath.nonnegative(usedBytes) != nil, unitBase == 1000 || unitBase == 1024,
                  let nextReset, nextReset > measuredAt else { return .unavailable }
            return state
        case .expired, .stale, .gap, .unavailable:
            return state
        }
    }
}

/// The dashboard and detail screen must use the same source, units and time window.
struct TrafficSummary {
    let title: String
    let value: String
    var fraction: Double?
    var warning = false
    var measuredAt: Date?
    var resetAt: Date?
    var note: String?
    var agentCounters: String?

    init?(node: ServerNode, report: TrafficReport?, readState: DashboardReportState = .ready,
          now: Date = Date()) {
        // Panel quota fields can be placeholders. Only use them as a fallback
        // after the hub has confirmed this connection uses the legacy format.
        if readState != .ready {
            if readState == .failed, let report, report.source == .manual,
               report.displayState(at: Int(now.timeIntervalSince1970)) == .unlimited {
                title = "累计流量 · 报告同步失败"
                value = Self.counters(node)
                note = "上次报告为不限额，当前显示探针累计计数。"
                warning = true
                return
            }
            title = "流量报告"
            switch readState {
            case .loading: value = "同步中"
            case .failed:
                value = "同步失败"
                warning = true
            case .empty, .ready: value = "暂无数据"
            }
            return
        }
        guard let report else {
            guard let quota = TrafficQuota(node: node) else {
                guard MetricMath.nonnegative(node.totalUploadBytes) != nil ||
                        MetricMath.nonnegative(node.totalDownloadBytes) != nil else { return nil }
                title = "累计流量"
                value = Self.counters(node)
                return
            }
            title = "流量配额 · 探针累计"
            value = Self.legacyValue(quota)
            fraction = quota.fractionUsed
            note = "探针按面板规则累计，可能与商家账期不同。"
            return
        }

        let time = Int(now.timeIntervalSince1970)
        let state = report.displayState(at: time)
        if report.source == .manual && state == .unlimited {
            title = "累计流量"
            value = Self.counters(node)
            return
        }
        if report.measuredAt > 0, report.measuredAt <= time + 120 {
            measuredAt = Date(timeIntervalSince1970: Double(report.measuredAt))
        }
        let snapshot = report.source == .manual && state == .uncalibrated
        switch report.source {
        case .provider: title = "商家用量"
        case .vnstat: title = "估算用量"
        case .manual:
            let date = Date(timeIntervalSince1970: Double(report.measuredAt))
            title = snapshot ? "商家快照 · " + date.formatted(.dateTime.month(.twoDigits).day(.twoDigits)) : "商家快照"
        case .unknown: title = "流量配额"
        }
        if state == .verified || state == .estimated || snapshot,
           let used = report.usedBytes, let limit = report.limitBytes, let base = report.unitBase,
           let reset = report.nextReset {
            value = Self.amount(used, base: base) + " / " + Self.amount(limit, base: base)
            fraction = min(used, limit) / limit
            resetAt = Date(timeIntervalSince1970: Double(reset))
            if snapshot {
                note = "手动记录的商家用量，仅反映快照时刻，等待校准。"
            } else {
                note = state == .verified ? "用量来自商家控制台。" : "按校准值与 vnStat 网卡增量估算。"
            }
            return
        }
        warning = state != .unlimited
        switch state {
        case .unlimited:
            value = "无固定流量配额"
            if let used = MetricMath.nonnegative(report.usedBytes), let base = report.unitBase,
               base == 1000 || base == 1024 {
                note = "商家已记录用量 \(Self.amount(used, base: base))。"
            }
        case .uncalibrated: value = "等待校准"
        case .expired: value = "等待新账期数据"
        case .stale: value = "数据已过期"
        case .gap: value = "采集有缺口，需校准"
        default: value = "用量暂不可用"
        }
        if report.source == .vnstat, state == .uncalibrated || state == .gap,
           let rx = MetricMath.nonnegative(report.rxBytes), let tx = MetricMath.nonnegative(report.txBytes) {
            note = "vnStat 累计上传 \(Self.amount(tx))，下载 \(Self.amount(rx))。"
        }
        // Keep the panel's existing counters separate from a missing or outdated billing snapshot.
        if warning, report.source != .unknown, let quota = TrafficQuota(node: node) {
            agentCounters = Self.legacyValue(quota)
        }
    }

    private static func counters(_ node: ServerNode) -> String {
        "↑ \(amount(node.totalUploadBytes))  ↓ \(amount(node.totalDownloadBytes))"
    }

    private static func legacyValue(_ quota: TrafficQuota) -> String {
        let limit = quota.limit / 1_073_741_824
        let label: String
        if limit >= 1024 && limit.truncatingRemainder(dividingBy: 1024) == 0 {
            label = String(format: "%.0f TiB", limit / 1024)
        } else if limit >= 100 {
            label = String(format: "%.0f GiB", limit)
        } else {
            label = amount(quota.limit)
        }
        return amount(quota.used) + " / " + label
    }

    /// Keep large plans in GB/GiB so values can be checked against the provider at a glance.
    static func amount(_ bytes: Double?, base: Int = 1024) -> String {
        guard let bytes = MetricMath.nonnegative(bytes), base == 1000 || base == 1024 else { return "—" }
        let units = base == 1024 ? ["B", "KiB", "MiB", "GiB"] : ["B", "KB", "MB", "GB"]
        var value = bytes
        var index = 0
        while value >= Double(base) && index < units.count - 1 {
            value /= Double(base)
            index += 1
        }
        let digits = index == 0 || value.rounded() == value ? 0 : 2
        return String(format: "%.*f %@", digits, value, units[index])
    }
}
