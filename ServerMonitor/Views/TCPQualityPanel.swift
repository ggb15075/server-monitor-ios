import SwiftUI

extension TCPLossBand {
    var color: Color {
        switch self {
        case .clear: return MonitorStyle.mint
        case .light: return .orange
        case .high: return .red
        case .unavailable: return .secondary
        }
    }
}

struct TCPQualitySummary: View {
    let report: TCPQualityReport
    let demo: Bool
    let stale: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            Divider()
            HStack(spacing: 7) {
                Text("三网质量").font(.system(size: 13, weight: .semibold))
                Text("IPv4 大包 · 零丢包测点").foregroundColor(.secondary)
                Spacer(minLength: 0)
                Text("详情 ›").foregroundColor(MonitorStyle.mint)
            }
            HStack(spacing: 7) {
                ForEach(TCPQualityReport.carriers, id: \.self) { name in
                    let points = report.rows.filter { $0.carrier == name }
                    let color = summaryColor(points)
                    HStack(spacing: 4) {
                        Circle().fill(color).frame(width: 6, height: 6)
                        Text(name)
                        Text(points.isEmpty ? "—" : "\(points.filter { $0.band == .clear }.count)/\(points.count)")
                            .fontWeight(.semibold).monospacedDigit()
                    }
                    .lineLimit(1).minimumScaleFactor(0.75).foregroundColor(color)
                    .frame(maxWidth: .infinity).padding(.vertical, 9)
                    .background(color.opacity(0.10), in: RoundedRectangle(cornerRadius: 8))
                }
            }
            HStack {
                let high = report.rows.filter { $0.band == .high }
                let missing = report.rows.filter { $0.band == .unavailable }.count
                if !high.isEmpty {
                    let prefix = Set(high.map(\.carrier)).count == 1 ? high[0].carrier + " " : ""
                    Text("\(prefix)\(high.count) 个测点丢包率超过 20%").foregroundColor(.red)
                } else if missing > 0 {
                    Text("\(missing) 个测点无有效结果").foregroundColor(.orange)
                } else {
                    Text("\(report.rows.count) 个测点").foregroundColor(.secondary)
                }
                Spacer(minLength: 0)
                Text((demo ? "示例 " : stale || report.isStale() ? "旧值 " : "") + TCPQualityReport.dateLabel(report.checkedAt))
                    .foregroundColor(.secondary)
            }.font(.system(size: 10))
        }
        .font(.system(size: 11))
        .padding(.horizontal, 15).padding(.bottom, 14)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private func summaryColor(_ points: [TCPQualityPoint]) -> Color {
        if points.contains(where: { $0.band == .high }) { return .red }
        if points.contains(where: { $0.band == .light }) { return .orange }
        if points.isEmpty || points.contains(where: { $0.band == .unavailable }) { return .secondary }
        return MonitorStyle.mint
    }
}

@MainActor
struct TCPQualityPanel: View {
    let nodeID: String
    let status: RouteStatusResponse?
    let demo: Bool
    let submitting: Bool
    let error: String?
    let message: String?
    let run: () -> Void

    private var job: RouteJob? { status?.tcpJob(for: nodeID) }
    private var supported: Bool { status?.tcpqualityAvailable?.contains(nodeID) == true }
    private var busy: Bool { submitting || job?.isActive == true }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("IPv4 大包回程").font(.system(size: 16, weight: .semibold))
                Spacer()
                Button(busy ? "检测中…" : "立即检测", action: run)
                    .buttonStyle(.bordered).tint(MonitorStyle.mint)
                    .disabled(demo || !supported || busy || status?.canRun != true || error != nil)
                    .accessibilityIdentifier("tcp-run")
            }
            notices
            if let report = status?.tcpqualityReports?[nodeID], !report.rows.isEmpty {
                TCPQualityResults(report: report, demo: demo)
                    .id(nodeID + "|" + report.checkedAt)
            } else if supported {
                Text("尚无检测结果。").foregroundColor(.secondary)
            }
            if let schedule = status?.tcpqualitySchedule {
                if schedule.enabled == false {
                    Text("定时检测已关闭").foregroundColor(.secondary)
                } else if let hours = schedule.dailyAt, !hours.isEmpty {
                    Label("定时检测　每天 \(hours.joined(separator: "、"))（北京时间）", systemImage: "clock")
                        .foregroundColor(.secondary)
                } else if let next = schedule.nextRunAt {
                    Label("下次检测　\(TCPQualityReport.dateLabel(next)) 北京时间", systemImage: "clock")
                        .foregroundColor(.secondary)
                }
            }
        }
        .font(.system(size: 12))
    }

    @ViewBuilder private var notices: some View {
        if let error { Text(error).foregroundColor(.orange) }
        else if demo { Text("演示数据 · TcpQuality 报告示例").foregroundColor(MonitorStyle.violet) }
        else if status == nil { ProgressView("正在读取三网质量…") }
        else if status?.tcpqualityAvailable == nil { Text("升级主控后可使用三网质量检测。").foregroundColor(.secondary) }
        else if !supported { Text("节点尚未接入三网质量采集或暂时离线。").foregroundColor(.secondary) }
        else if status?.canRun != true { Text("只有管理员可提交检测。").foregroundColor(.secondary) }
        if let message { Text(message).foregroundColor(.secondary) }
        if let job, job.isActive {
            HStack {
                ProgressView().controlSize(.small)
                Text([job.stageTitle ?? job.statusTitle, job.progressTitle, job.elapsedTitle]
                    .compactMap { $0 }.joined(separator: " · "))
            }
            if status?.tcpqualityReports?[nodeID]?.rows.isEmpty == false {
                Text("后台检测期间保留上次成功结果。").foregroundColor(.secondary)
            }
        } else if let job, ["failed", "error", "timed_out", "interrupted"].contains(job.status) {
            Text(status?.tcpqualityReports?[nodeID]?.rows.isEmpty == false
                 ? "最近一次检测失败，已保留上次成功结果。" : "最近一次检测失败，暂无成功结果。")
                .foregroundColor(.orange)
        }
    }
}

@MainActor
private struct TCPQualityResults: View {
    let report: TCPQualityReport
    let demo: Bool
    @State private var selection: TCPLossBand?
    @State private var carrier: String?
    @State private var expanded: String?
    @State private var allPresented = false

    private var band: TCPLossBand { selection ?? report.defaultBand }
    private var points: [TCPQualityPoint] { report.filtered(carrier: carrier, band: band) }
    private var bands: [TCPLossBand] {
        report.rows.contains { $0.band == .unavailable } ? TCPLossBand.allCases : [.clear, .light, .high]
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("\(report.provinces.count) 个省级地区 · \(report.rows.count) 个测点　\(TCPQualityReport.dateLabel(report.checkedAt)) 北京时间")
                .font(.system(size: 11)).foregroundColor(.secondary)
            if !demo && report.isStale() {
                Text("报告时间不可用或已超过 24 小时，建议重测。").foregroundColor(.orange)
            }
            HStack(spacing: 7) {
                ForEach(bands, id: \.self) { item in bandButton(item) }
            }
            HStack {
                Text("\(band == .high ? "高丢包测点" : band.rawValue) · \(points.count)")
                    .font(.system(size: 14, weight: .semibold))
                Spacer()
                Menu {
                    Button("全部运营商") { carrier = nil; expanded = nil }
                    ForEach(TCPQualityReport.carriers, id: \.self) { name in
                        Button(name) { carrier = name; expanded = nil }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(carrier ?? "全部运营商")
                        Image(systemName: "chevron.down").font(.system(size: 10))
                    }.frame(minHeight: 36)
                }.accessibilityIdentifier("tcp-carrier")
            }
            if points.isEmpty {
                Text("当前筛选下没有测点。").foregroundColor(.secondary)
            } else {
                list
            }
            Button { allPresented = true } label: {
                HStack {
                    Label("查看全部 \(report.rows.count) 个测点", systemImage: "doc.text.magnifyingglass")
                    Spacer()
                    Image(systemName: "chevron.right")
                }.padding(.vertical, 8)
            }.buttonStyle(.bordered).tint(MonitorStyle.mint).accessibilityIdentifier("tcp-full")
        }
        .onAppear { if demo && selection == nil { expanded = points.first?.id } }
        .sheet(isPresented: $allPresented) { TCPQualityFullReport(report: report, demo: demo) }
    }

    private func bandButton(_ item: TCPLossBand) -> some View {
        Button {
            selection = item
            expanded = nil
        } label: {
            VStack(spacing: 2) {
                Text("\(report.filtered(carrier: carrier, band: item).count)").font(.system(size: 23, weight: .semibold))
                Text(item.rawValue).font(.system(size: 11)).lineLimit(1).minimumScaleFactor(0.72)
            }
            .frame(maxWidth: .infinity).padding(.vertical, 8)
            .foregroundColor(item.color)
            .background(item.color.opacity(0.10), in: RoundedRectangle(cornerRadius: 11))
            .overlay(RoundedRectangle(cornerRadius: 11).stroke(item.color, lineWidth: item == band ? 1.4 : 0))
        }
        .buttonStyle(.plain).accessibilityAddTraits(item == band ? .isSelected : [])
        .accessibilityIdentifier("tcp-band-" + item.rawValue)
    }

    private var list: some View {
        VStack(spacing: 0) {
            TCPQualityLine(point: nil, name: "测点", expanded: false, heading: true)
            ForEach(points.prefix(6)) { point in
                Divider()
                Button {
                    expanded = expanded == point.id ? nil : point.id
                } label: {
                    TCPQualityLine(point: point, name: point.province + point.carrier, expanded: expanded == point.id)
                        .frame(minHeight: 44).contentShape(Rectangle())
                }.buttonStyle(.plain).accessibilityIdentifier("tcp-point-" + point.id)
                if expanded == point.id {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("\(point.province) · 三网对比").fontWeight(.medium).foregroundColor(.secondary)
                        ForEach(report.byProvince(point.province)) { row in
                            TCPQualityLine(point: row, name: row.carrier)
                        }
                    }
                    .padding(12).background(MonitorStyle.muted, in: RoundedRectangle(cornerRadius: 10))
                    .padding(.bottom, 6)
                }
            }
            if points.count > 6 {
                Text("仅列出前 6 个测点，完整结果见下方报告。")
                    .font(.caption2).foregroundColor(.secondary).padding(.vertical, 7)
            }
        }
    }
}

struct TCPQualityLine: View {
    let point: TCPQualityPoint?
    let name: String
    var expanded: Bool? = nil
    var heading = false

    var body: some View {
        HStack(spacing: 4) {
            Text(name).fontWeight(heading ? .regular : .medium).frame(maxWidth: .infinity, alignment: .leading)
            Text(heading ? "线路" : point?.routeLabel ?? "—").frame(maxWidth: .infinity, alignment: .leading)
            Text(heading ? "延迟" : point?.rttLabel ?? "—").frame(width: 61, alignment: .trailing)
            Text(heading ? "丢包率" : point?.lossLabel ?? "—").fontWeight(heading ? .regular : .semibold)
                .foregroundColor(point?.band.color ?? .secondary).frame(width: 48, alignment: .trailing)
            if let expanded {
                Image(systemName: "chevron.right").rotationEffect(.degrees(expanded && !heading ? 90 : 0))
                    .font(.system(size: 10)).foregroundColor(.secondary).opacity(heading ? 0 : 1)
            }
        }
        .font(.system(size: heading ? 11 : 12)).monospacedDigit()
        .foregroundColor(heading ? .secondary : .primary)
        .lineLimit(1).minimumScaleFactor(0.72).frame(minHeight: 21)
        .accessibilityElement(children: .combine)
    }
}
