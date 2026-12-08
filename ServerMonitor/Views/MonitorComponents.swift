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

    var body: some View {
        Text(title)
            .font(.system(size: 10, weight: .semibold))
            .lineLimit(1)
            .padding(.horizontal, 7)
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

    private var color: Color {
        guard let latency = ping.latestMilliseconds else { return .secondary }
        return sampleColor(latency)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 4) {
                Text(ping.name).fontWeight(.medium).lineLimit(1)
                Spacer(minLength: 4)
                Text(ping.latestMilliseconds.map { $0 < 0 ? "超时" : "\(MonitorFormat.decimal($0, digits: 0)) ms" } ?? "无数据")
                    .foregroundColor(color).fontWeight(.semibold)
                Text("·").foregroundColor(Color(uiColor: .tertiaryLabel))
                Text("\(ping.kind.lowercased() == "icmp" ? "丢包" : "失败") \(MonitorFormat.percent(ping.lossPercent))")
                    .foregroundColor((ping.lossPercent ?? 0) > 5 ? .orange : MonitorStyle.mint)
            }
            .font(.system(size: 10))
            if ping.samples.isEmpty {
                Text("暂无探测历史").font(.system(size: 9)).foregroundColor(.secondary)
            } else {
                HStack(spacing: 2) {
                    ForEach(Array(ping.samples.suffix(36))) { sample in
                        RoundedRectangle(cornerRadius: 1.5).fill(sampleColor(sample.value))
                    }
                }
                .frame(height: 6)
                .accessibilityLabel("\(ping.name)，最近 \(min(ping.samples.count, 36)) 次真实探测记录，左旧右新")
            }
        }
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

struct ServerCard: View {
    let node: ServerNode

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
                    DashboardRouteBadges(report: node.routeReport)
                    ForEach(Array(node.tags.enumerated()), id: \.offset) { _, tag in
                        Pill(title: tag, color: MonitorStyle.violet)
                    }
                }
            }
            Divider()
            VStack(spacing: 11) {
                HStack(spacing: 15) {
                    MetricTile(title: "CPU", symbol: "cpu", value: MonitorFormat.percent(node.cpuPercent), percent: node.cpuPercent, color: MonitorStyle.blue)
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
                PairStat(firstIcon: "arrow.up.to.line", first: MonitorFormat.bytes(node.totalUploadBytes), secondIcon: "arrow.down.to.line", second: MonitorFormat.bytes(node.totalDownloadBytes))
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
            if let limit = node.trafficLimitBytes, limit > 0 {
                VStack(spacing: 6) {
                    HStack {
                        Text("累计流量 / 配额")
                        Spacer()
                        Text("\(MonitorFormat.bytes(node.trafficUsedBytes)) / \(MonitorFormat.bytes(limit))")
                    }.font(.system(size: 10)).foregroundColor(.secondary)
                    SegmentedBar(percent: node.trafficUsedBytes.map { $0 / limit * 100 }, color: MonitorStyle.mint, count: 30)
                    if node.trafficUsedBytes == nil {
                        Text("探针累计用量未提供").font(.system(size: 9)).foregroundColor(.secondary).frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            if !node.pings.isEmpty {
                Divider()
                VStack(spacing: 9) {
                    ForEach(node.pings.prefix(3)) { PingStrip(ping: $0) }
                }
            } else {
                HStack(spacing: 5) {
                    Image(systemName: "waveform.path")
                    Text("尚未配置网络探测")
                }.font(.system(size: 10)).foregroundColor(.secondary)
            }
        }
        .padding(15)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 17))
        .overlay(RoundedRectangle(cornerRadius: 17).stroke(Color.primary.opacity(0.035), lineWidth: 1))
        .contentShape(RoundedRectangle(cornerRadius: 17))
    }
}

struct DashboardRouteBadges: View {
    let report: RouteReport?

    var body: some View {
        if let report {
            badge(direction: .returnRoute, measurement: report.returnRoute)
            badge(direction: .forward, measurement: report.forward)
        } else {
            Pill(title: "线路未检测")
        }
    }

    @ViewBuilder
    private func badge(direction: RouteDirection, measurement: RouteMeasurement?) -> some View {
        if let measurement {
            let stale = measurement.isStale()
            let annotated = measurement.hasAnnotatedCN2 || measurement.hasInferredCN2
            Pill(title: "\(direction.title) \(measurement.dashboardSummary)\(stale ? " · 过期" : "")",
                 color: stale || annotated ? MonitorStyle.orange : (direction == .forward ? MonitorStyle.blue : MonitorStyle.mint))
                .accessibilityLabel("\(measurement.ipVersionLabel)\(direction.title)线路：\(measurement.dashboardSummary)\(stale ? "，超过48小时，待重测" : "")")
        } else {
            Pill(title: "\(direction.title)未检测")
        }
    }
}

/// Full direction evidence for the node details; the dashboard uses compact badges.
struct RouteDirectionPanel: View {
    let direction: RouteDirection
    let measurement: RouteMeasurement?
    var detailed = false

    private var tint: Color { direction == .forward ? MonitorStyle.blue : MonitorStyle.mint }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Label(direction.title, systemImage: direction.symbol)
                    .font(.system(size: 12, weight: .bold)).foregroundColor(tint)
                Text(direction.caption).font(.system(size: 10)).foregroundColor(.secondary)
                Spacer(minLength: 0)
            }
            if let measurement {
                HStack(spacing: 5) {
                    Text(measurement.ipVersionLabel)
                    Text("·")
                    Text(measurement.checkedAt.formatted(date: .numeric, time: .shortened))
                    Spacer(minLength: 0)
                }.font(.system(size: 9)).foregroundColor(.secondary)
                if measurement.probeMode == "detailed" {
                    Text("详细回程 · \(measurement.protocolName ?? "TCP") · \(measurement.queries ?? 8) 次/跳 · \(measurement.packetSize ?? 1400) 字节")
                        .font(.system(size: 9)).foregroundColor(.secondary)
                }
                if measurement.isStale() {
                    Text("超过 48 小时 · 待重测，下方为上次结果")
                        .font(.system(size: 10)).foregroundColor(.orange)
                }
                Text(measurement.cn2Summary)
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundColor(measurement.containsCN2 ? .red : .secondary)
                ForEach(measurement.paths) { path in
                    pathView(path, stale: measurement.isStale())
                }
            } else {
                Text("\(direction.title)未检测").font(.system(size: 11)).foregroundColor(.secondary)
                if detailed {
                    Text(direction == .forward ? "等待国内测点向 VPS 发起探测。" : "等待 VPS 向国内目标发起探测。")
                        .font(.system(size: 10)).foregroundColor(.secondary)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(11)
        .background(tint.opacity(0.045), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(tint.opacity(0.14), lineWidth: 1))
    }

    private func pathView(_ path: RoutePath, stale: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(direction == .forward ? "\(path.carrier)测点" : "\(path.targetCity.map { $0 + " · " } ?? "")\(path.carrier)目标")
                .font(.system(size: 10, weight: .semibold)).foregroundColor(.secondary)
            if let cn2Evidence = path.cn2EvidenceLabel {
                Text(cn2Evidence)
                    .font(.system(size: 12, weight: .bold))
                    .foregroundColor(path.cn2Evidence == "observed_asn" ? .red : .orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if path.backbones.isEmpty {
                Text("无法判断 · 未识别到表内 ASN")
                    .font(.system(size: 11)).foregroundColor(.secondary)
            } else {
                ForEach(path.backbones) { backbone in
                    backboneView(backbone, stale: stale)
                }
            }
            // The source is essential for a forward measurement even in the compact card.
            Group {
                Text("执行位置：\(path.source ?? (direction == .forward ? "测点未提供" : "VPS 本机"))")
                    .font(.system(size: 9)).foregroundColor(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if detailed {
                Text("目标：\(path.targetCity.map { $0 + " · " } ?? "")\(path.targetHostname ?? path.target)\(path.targetIP.map { "（" + $0 + "）" } ?? "")")
                    .font(.system(size: 10, design: .monospaced)).textSelection(.enabled)
                Text(path.reachedTarget ? "已到达目标" : "未确认到达目标 · 已显示可见网段")
                    .font(.system(size: 10)).foregroundColor(path.reachedTarget ? .secondary : .orange)
                if !path.evidence.isEmpty {
                    Text(path.asnSummary)
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.secondary).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let error = path.error, !error.isEmpty {
                    Text(error).font(.system(size: 10)).foregroundColor(.orange)
                }
                DisclosureGroup("逐跳路由 · \(path.hops.count) 条响应") {
                    if path.hops.isEmpty {
                        Text("此历史报告尚未保存逐跳数据，重新检测后可查看。")
                            .font(.system(size: 10)).foregroundColor(.secondary).padding(.top, 6)
                    } else {
                        LazyVStack(alignment: .leading, spacing: 9) {
                            ForEach(Array(path.hops.enumerated()), id: \.offset) { _, hop in
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                                        Text("\(hop.ttl)").foregroundColor(.secondary).frame(width: 20, alignment: .leading)
                                        Text(hop.ip.isEmpty ? "*" : hop.ip).textSelection(.enabled)
                                        Spacer(minLength: 0)
                                        Text(hop.rttMilliseconds.map { $0.formatted(.number.precision(.fractionLength(0...2))) + " ms" } ?? (hop.success ? "—" : "超时"))
                                            .foregroundColor(.secondary)
                                    }.font(.system(size: 10, design: .monospaced))
                                    if let asn = hop.asn {
                                        Text([asn, hop.organization].compactMap { $0 }.joined(separator: " · "))
                                            .font(.system(size: 10)).foregroundColor(.secondary).textSelection(.enabled)
                                    } else if let organization = hop.organization, !organization.isEmpty {
                                        Text("数据源标注：\(organization) · ASN 未返回")
                                            .font(.system(size: 10)).foregroundColor(.secondary).textSelection(.enabled)
                                    }
                                    if let location = hop.location, !location.isEmpty {
                                        Text(location).font(.system(size: 9)).foregroundColor(.secondary)
                                    }
                                    if let hostname = hop.hostname, !hostname.isEmpty {
                                        Text(hostname).font(.system(size: 9)).foregroundColor(.secondary).textSelection(.enabled)
                                    }
                                }
                                if hop != path.hops.last { Divider().opacity(0.4) }
                            }
                        }.padding(.top, 8)
                    }
                }.font(.system(size: 10))
            } else if !path.reachedTarget {
                Text("未确认到达目标").font(.system(size: 9)).foregroundColor(.orange)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func backboneView(_ backbone: RouteBackbone, stale: Bool) -> some View {
        let color = stale ? Color.secondary : backboneColor(backbone)
        return HStack(alignment: .top, spacing: 6) {
            VStack(alignment: .leading, spacing: 3) {
                Text("\(backbone.asn) · \(backbone.name)")
                    .font(.system(size: 11, weight: .semibold))
                    .fixedSize(horizontal: false, vertical: true)
                Text(backbone.carrier).font(.system(size: 9)).foregroundColor(.secondary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            Text(backbone.tier)
                .font(.system(size: 9, weight: .semibold))
                .padding(.horizontal, 5).padding(.vertical, 3)
                .background(color.opacity(0.09), in: RoundedRectangle(cornerRadius: 4))
                .fixedSize()
        }
        .foregroundColor(color)
        .accessibilityElement(children: .combine)
    }

    private func backboneColor(_ backbone: RouteBackbone) -> Color {
        switch backbone.carrier {
        case "中国电信": return .red
        case "中国联通": return MonitorStyle.violet
        default: return MonitorStyle.mint
        }
    }
}
