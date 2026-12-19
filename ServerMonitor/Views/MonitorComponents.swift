import SwiftUI

enum MonitorStyle {
    static let mint = Color(red: 0.13, green: 0.65, blue: 0.49)
    static let violet = Color(red: 0.56, green: 0.36, blue: 0.84)
    static let blue = Color(red: 0.24, green: 0.49, blue: 0.89)
    static let orange = Color(red: 0.92, green: 0.53, blue: 0.25)
    static let background = Color(uiColor: .systemGroupedBackground)
    static let card = Color(uiColor: .secondarySystemGroupedBackground)
    static let muted = Color(uiColor: .tertiarySystemFill)
}

enum MonitorFormat {
    static func percent(_ value: Double?) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: value < 10 ? "%.1f%%" : "%.0f%%", value)
    }

    static func decimal(_ value: Double?, digits: Int = 2) -> String {
        guard let value, value.isFinite else { return "—" }
        return String(format: "%.*f", digits, value)
    }

    static func bytes(_ value: Double?) -> String {
        guard let value, value.isFinite, value >= 0 else { return "—" }
        let units = ["B", "KB", "MB", "GB", "TB", "PB"]
        var scaled = value
        var index = 0
        while scaled >= 1024 && index < units.count - 1 {
            scaled /= 1024
            index += 1
        }
        return String(format: scaled >= 100 || index == 0 ? "%.0f %@" : "%.2f %@", scaled, units[index])
    }

    static func speed(_ value: Double?) -> String {
        value == nil ? "—" : "\(bytes(value))/s"
    }

    static func duration(_ seconds: Double?) -> String {
        guard let seconds, seconds.isFinite, seconds >= 0 else { return "—" }
        if seconds >= 86400 { return "\(Int(seconds / 86400))天" }
        if seconds >= 3600 { return "\(Int(seconds / 3600))小时" }
        if seconds >= 60 { return "\(Int(seconds / 60))分钟" }
        return "\(Int(seconds))秒"
    }

    static func flag(_ region: String) -> String {
        let scalars = Array(region.unicodeScalars)
        if scalars.count == 2 && scalars.allSatisfy({ (0x1F1E6...0x1F1FF).contains($0.value) }) {
            return region
        }
        let code = region.uppercased()
        guard code.count == 2, code.unicodeScalars.allSatisfy({ (65...90).contains(Int($0.value)) }) else {
            return "🌐"
        }
        return String(String.UnicodeScalarView(code.unicodeScalars.compactMap { UnicodeScalar(127397 + $0.value) }))
    }

    static func price(_ node: ServerNode) -> String {
        guard let price = node.price else { return "未设置价格" }
        let cycle: String
        switch node.billingCycleDays {
        case 30, 31: cycle = "/月"
        case 365, 366: cycle = "/年"
        case .some(let days) where days > 0: cycle = "/\(days)天"
        default: cycle = ""
        }
        return "\(node.currency)\(decimal(price))\(cycle)"
    }

    static func expiry(_ date: Date?) -> String {
        guard let date else { return "未设置到期" }
        let days = Calendar.current.dateComponents([.day], from: Date(), to: date).day ?? 0
        if date < Date() { return "已到期" }
        return days == 0 ? "今日到期" : "余 \(days) 天"
    }
}

struct Pill: View {
    let title: String
    var color: Color = .secondary
    var compact = false

    var body: some View {
        Text(title)
            .font(.system(size: 10, weight: .semibold))
            .lineLimit(1)
            .minimumScaleFactor(compact ? 0.8 : 1)
            .padding(.horizontal, compact ? 4 : 7)
            .padding(.vertical, 4)
            .foregroundColor(color)
            .background(color.opacity(0.10), in: RoundedRectangle(cornerRadius: 6))
    }
}

struct SegmentedBar: View {
    let percent: Double?
    let color: Color
    var count = 22

    private var activeCount: Int {
        guard let percent, percent.isFinite, percent > 0 else { return 0 }
        return min(count, max(1, Int(ceil(min(100, percent) / 100 * Double(count)))))
    }

    var body: some View {
        HStack(spacing: 2) {
            ForEach(0..<count, id: \.self) { index in
                RoundedRectangle(cornerRadius: 1.5)
                    .fill(index < activeCount ? color : MonitorStyle.muted)
            }
        }
        .frame(height: 6)
        .accessibilityHidden(true)
    }
}

struct MetricTile: View {
    let title: String
    let symbol: String
    let value: String
    let percent: Double?
    let color: Color

    var body: some View {
        VStack(spacing: 7) {
            HStack(spacing: 4) {
                Image(systemName: symbol).foregroundColor(color)
                Text(title).foregroundColor(.secondary)
                Spacer(minLength: 3)
                Text(value).fontWeight(.semibold).foregroundColor(.primary)
            }
            .font(.system(size: 11))
            SegmentedBar(percent: percent, color: color)
        }
        .accessibilityElement(children: .combine)
    }
}

struct PairStat: View {
    let firstIcon: String
    let first: String
    let secondIcon: String
    let second: String
    var color: Color = .primary

    var body: some View {
        VStack(spacing: 5) {
            stat(firstIcon, first)
            stat(secondIcon, second)
        }
        .font(.system(size: 10, weight: .semibold))
        .foregroundColor(color)
    }

    private func stat(_ icon: String, _ value: String) -> some View {
        HStack(spacing: 3) {
            Image(systemName: icon).font(.system(size: 9))
            Spacer(minLength: 1)
            Text(value).lineLimit(1).minimumScaleFactor(0.75)
        }
    }
}

struct PingStrip: View {
    let ping: PingSeries
    var compactName: String? = nil

    private var color: Color {
        guard let latency = ping.latestMilliseconds else { return .secondary }
        return sampleColor(latency)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 4) {
                Text(compactName ?? ping.name).fontWeight(.medium).lineLimit(1)
                Spacer(minLength: 4)
                Text(ping.latestMilliseconds.map { $0 < 0 ? "超时" : "\(MonitorFormat.decimal($0, digits: 0)) ms" } ?? "无数据")
                    .foregroundColor(color).fontWeight(.semibold)
                if compactName == nil { Text("·").foregroundColor(Color(uiColor: .tertiaryLabel)) }
                Text("\(ping.kind.lowercased() == "icmp" ? "丢包" : "失败") \(MonitorFormat.percent(ping.lossPercent))")
                    .foregroundColor((ping.lossPercent ?? 0) > 5 ? .orange : MonitorStyle.mint)
            }
            .font(.system(size: 10)).lineLimit(1).minimumScaleFactor(0.78)
            if ping.samples.isEmpty {
                Text("暂无探测历史").font(.system(size: 9)).foregroundColor(.secondary)
            } else {
                history(ping.samples.suffix(36))
            }
        }
    }

    private func history(_ samples: ArraySlice<PingSample>) -> some View {
        Canvas { context, size in
            guard !samples.isEmpty, size.width > 0 else { return }
            let count = CGFloat(samples.count)
            let gap = min(compactName == nil ? 2 : 1, size.width / (2 * count))
            let width = (size.width - (count - 1) * gap) / count
            for (index, sample) in samples.enumerated() {
                let rect = CGRect(x: CGFloat(index) * (width + gap), y: 0, width: width, height: size.height)
                context.fill(Path(roundedRect: rect, cornerRadius: 1.5), with: .color(sampleColor(sample.value)))
            }
        }
        .frame(height: compactName == nil ? 6 : 4)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(ping.name)，最近 \(samples.count) 次真实探测记录，左旧右新")
    }

    private func sampleColor(_ value: Double) -> Color {
        if value < 0 { return .red }
        if value >= 250 { return MonitorStyle.orange }
        if value >= 100 { return Color(red: 0.71, green: 0.78, blue: 0.22) }
        return MonitorStyle.mint
    }
}

struct MessageBanner: View {
    let text: String
    var symbol = "exclamationmark.circle"
    var color: Color = .orange

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: symbol).padding(.top, 1)
            Text(text).fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .font(.system(size: 12))
        .foregroundColor(color)
        .padding(12)
        .background(color.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
    }
}

struct DashboardRouteBadges: View {
    let report: RouteReport?
    let tcp: TCPQualityReport?
    let readState: DashboardReportState
    var compact = false

    var body: some View {
        let badges = DashboardRouteSummary(report: report, tcp: tcp,
                                           refreshFailed: readState == .failed, readState: readState)
        let neutral = readState == .loading || readState == .empty
        if let inbound = badges.returnTitle {
            Pill(title: inbound, color: neutral ? .secondary : badges.returnWarning ? MonitorStyle.orange : MonitorStyle.mint,
                 compact: compact)
                .accessibilityIdentifier("dashboard-return-route")
        } else {
            Pill(title: "线路未检测", compact: compact)
        }
    }
}

struct TrafficSummaryView: View {
    let traffic: TrafficSummary
    let compact: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(traffic.title).font(.system(size: 10)).foregroundColor(.secondary)
            Text(traffic.value)
                .font(.system(size: compact ? 11 : 13, weight: .semibold, design: .rounded))
                .foregroundColor(traffic.warning ? MonitorStyle.orange : .primary)
                .lineLimit(1).minimumScaleFactor(0.75)
            if let fraction = traffic.fraction {
                ProgressView(value: fraction)
                    .progressViewStyle(.linear)
                    .tint(fraction >= 1 ? MonitorStyle.orange : MonitorStyle.mint)
                    .accessibilityHidden(true)
            }
            if let counters = traffic.agentCounters {
                Text("探针累计 / 面板配额").font(.system(size: 10)).foregroundColor(.secondary)
                Text(counters).font(.system(size: 11, weight: .semibold, design: .rounded))
                    .lineLimit(1).minimumScaleFactor(0.75)
            }
            if !compact {
                Group {
                    if let note = traffic.note { Text(note) }
                    if let measured = traffic.measuredAt {
                        Text("采集时间（本地） \(measured.formatted(date: .numeric, time: .shortened))")
                    }
                    if let reset = traffic.resetAt {
                        Text("下次重置（本地） \(reset.formatted(date: .numeric, time: .shortened))")
                    }
                }.font(.system(size: 11)).foregroundColor(.secondary)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct ServerCard: View {
    let node: ServerNode
    let tcpReport: TCPQualityReport?
    let routeState: DashboardReportState
    let trafficReport: TrafficReport?
    let trafficState: DashboardReportState

    @ViewBuilder
    private var cpuMetric: some View {
        let metric = MetricTile(title: "CPU", symbol: "cpu", value: MonitorFormat.percent(node.cpuPercent),
                                percent: node.cpuPercent, color: MonitorStyle.blue)
#if DEBUG
        if DemoLifecycleTest.enabled {
            metric.accessibilityIdentifier("detail-live-cpu")
        } else {
            metric
        }
#else
        metric
#endif
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack(spacing: 8) {
                Text(MonitorFormat.flag(node.region)).font(.system(size: 16))
                Text(node.name).font(.system(size: 14, weight: .bold)).lineLimit(1)
                Spacer(minLength: 2)
                Circle().fill(node.isOnline ? MonitorStyle.mint : .gray).frame(width: 6, height: 6)
                Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold)).foregroundColor(Color(uiColor: .tertiaryLabel))
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 5) {
                    if !node.os.isEmpty { Pill(title: node.os, color: .secondary) }
                    if node.ipv4 != nil { Pill(title: "IPv4", color: MonitorStyle.mint) }
                    if node.ipv6 != nil { Pill(title: "IPv6", color: MonitorStyle.mint) }
                    DashboardRouteBadges(report: node.routeReport, tcp: tcpReport, readState: routeState)
                    ForEach(Array(node.tags.enumerated()), id: \.offset) { _, tag in
                        Pill(title: tag, color: MonitorStyle.violet)
                    }
                }
            }
            Divider()
            VStack(spacing: 11) {
                HStack(spacing: 15) {
                    cpuMetric
                    MetricTile(title: "内存", symbol: "memorychip", value: MonitorFormat.percent(node.memoryPercent), percent: node.memoryPercent, color: MonitorStyle.violet)
                }
                HStack(spacing: 15) {
                    MetricTile(title: "磁盘", symbol: "internaldrive", value: MonitorFormat.percent(node.diskPercent), percent: node.diskPercent, color: MonitorStyle.orange)
                    MetricTile(title: "负载", symbol: "gauge", value: MonitorFormat.decimal(node.load1), percent: node.cpuCores > 0 ? node.load1.map { $0 / Double(node.cpuCores) * 100 } : nil, color: .pink)
                }
            }
            HStack(spacing: 9) {
                PairStat(firstIcon: "arrow.up", first: MonitorFormat.speed(node.uploadBytesPerSecond), secondIcon: "arrow.down", second: MonitorFormat.speed(node.downloadBytesPerSecond), color: MonitorStyle.mint)
                Divider()
                PairStat(firstIcon: "arrow.up.to.line", first: TrafficSummary.amount(node.totalUploadBytes), secondIcon: "arrow.down.to.line", second: TrafficSummary.amount(node.totalDownloadBytes))
                Divider()
                PairStat(firstIcon: "calendar", first: MonitorFormat.expiry(node.expiresAt), secondIcon: "creditcard", second: MonitorFormat.price(node), color: MonitorStyle.mint)
                Divider()
                PairStat(firstIcon: "network", first: "TCP \(node.tcpConnections.map(String.init) ?? "—")", secondIcon: "network", second: "UDP \(node.udpConnections.map(String.init) ?? "—")", color: MonitorStyle.mint)
            }
            .frame(height: 31)
            .padding(10)
            .background(Color(uiColor: .tertiarySystemGroupedBackground), in: RoundedRectangle(cornerRadius: 9))
            HStack(spacing: 4) {
                Image(systemName: "clock").font(.system(size: 10))
                Text("运行 \(MonitorFormat.duration(node.uptimeSeconds))")
                Spacer()
                Text(node.isOnline ? "在线" : "离线").fontWeight(.semibold)
                    .foregroundColor(node.isOnline ? MonitorStyle.mint : .secondary)
            }
            .font(.system(size: 10)).foregroundColor(.secondary)
            if let traffic = TrafficSummary(node: node, report: trafficReport, readState: trafficState) {
                TrafficSummaryView(traffic: traffic, compact: false)
            }
            Divider()
            FujianProbePanel(node: node, report: tcpReport, stale: routeState == .failed, compact: false)
        }
        .padding(15)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 17))
        .overlay(RoundedRectangle(cornerRadius: 17).stroke(Color.primary.opacity(0.035), lineWidth: 1))
        .contentShape(RoundedRectangle(cornerRadius: 17))
    }
}

struct FujianProbePanel: View, Equatable {
    private let probes: FujianProbes
    private let reportIsStale: Bool
    private let compact: Bool

    init(node: ServerNode, report: TCPQualityReport?, stale: Bool, compact: Bool = false) {
        let probes = FujianProbes(node: node, report: report)
        self.probes = probes
        self.reportIsStale = stale || (probes.report?.isStale() ?? false)
        self.compact = compact
    }

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.compact == rhs.compact && lhs.reportIsStale == rhs.reportIsStale &&
            lhs.probes.tasks == rhs.probes.tasks && lhs.probes.report == rhs.probes.report &&
            lhs.probes.readState == rhs.probes.readState &&
            lhs.probes.tasks.map(lhs.probes.isStale) == rhs.probes.tasks.map(rhs.probes.isStale)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 4) {
                Image(systemName: "waveform.path.ecg").foregroundColor(MonitorStyle.mint)
                Text("福建探测").fontWeight(.semibold)
                Spacer(minLength: 1)
                Text(probes.report == nil ? probes.statusLabel : "大包报告")
                    .foregroundColor(probes.hasOldSamples || probes.readState == .failed ||
                                     probes.readState == .unavailable ? MonitorStyle.orange : .secondary)
            }
            .font(.system(size: compact ? 11 : 13))
            .lineLimit(1).minimumScaleFactor(0.85)

            if let snapshot = probes.report {
                ForEach(snapshot.byProvince("福建")) { point in
                    HStack {
                        Text(point.carrier)
                        Spacer()
                        Text(point.rttLabel)
                        Text(point.lossLabel).foregroundColor(point.band.color)
                    }
                }
                Text((reportIsStale ? "旧值 · " : "") + TCPQualityReport.dateLabel(snapshot.checkedAt) + " 北京")
                    .foregroundColor(reportIsStale ? MonitorStyle.orange : .secondary)
                Text(probes.emptyMessage)
                    .foregroundColor(.secondary)
            } else if probes.tasks.isEmpty && (!compact || probes.readState != .loading) {
                Text(probes.emptyMessage)
                    .foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                ForEach(FujianTarget.all, id: \.name) { target in
                    if let task = probes.task(for: target) {
                        if compact {
                            PingStrip(ping: task, compactName: target.carrier + (probes.isStale(task) ? " · 旧值" : ""))
                        } else {
                            VStack(alignment: .leading, spacing: 2) {
                                PingStrip(ping: task)
                                if probes.isStale(task) {
                                    Text("旧值").foregroundColor(MonitorStyle.orange)
                                }
                            }
                        }
                    } else {
                        // Reserve the height of the incoming latency strip on cold launch.
                        Text(target.carrier + " · " + probes.missingCarrierLabel)
                            .foregroundColor(.secondary)
                            .frame(minHeight: compact ? 21 : nil)
                    }
                }
            }
        }
        .font(.system(size: compact ? 10 : 12)).monospacedDigit()
        .accessibilityElement(children: .combine)
    }
}
