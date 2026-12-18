import SwiftUI

@MainActor
struct SpeedTestPanel: View {
    @EnvironmentObject private var store: MonitorStore
    let nodeID: String
    let status: RouteStatusResponse?
    let demo: Bool
    let submitting: Bool
    let error: String?
    let message: String?
    let run: (SpeedOptions) -> Void

    @State private var options = SpeedOptions()
    @State private var carrier: String?
    @State private var confirm = false
    @State private var confirmedOptions = SpeedOptions()
    @State private var share = false

    private var job: RouteJob? { status?.speedJob(for: nodeID) }
    private var report: SpeedReport? { demo ? .demo : status?.speedtestReports?[nodeID] }
    private var allowed: Bool { !demo && !submitting && error == nil && status?.allowsSpeedTest(for: nodeID) == true }
    private var busy: Bool { submitting || job?.isActive == true }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            controls
            if let error { note(error, color: .orange) }
            else if let blocker { note(blocker, color: .secondary) }
            if let message, job?.isActive != true { note(message, color: MonitorStyle.mint) }
            if let job { jobState(job) }
            if let report {
                results(report)
            } else {
                note("暂无成功测速。刷新、切换标签或返回前台只读取任务状态，不会发起测速。")
            }
        }
        .confirmationDialog("手动下发单线程测速？", isPresented: $confirm, titleVisibility: .visible) {
            Button("确认下发") {
                if allowed { run(confirmedOptions) }
            }.accessibilityIdentifier("speedtest-confirm")
            Button("取消", role: .cancel) {}
        } message: {
            Text(confirmationText(confirmedOptions))
        }
        .sheet(isPresented: $share) {
            if let report { SpeedShareView(report: report, demo: demo) }
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 5) {
            Label("单线程测速", systemImage: "speedometer")
                .font(.system(size: 15, weight: .semibold))
                .accessibilityAddTraits(.isHeader)
            note("独立 TCP 测速 · 仅手动下发")
            if demo { note("演示数据 · 不会发起测速", color: MonitorStyle.violet) }
        }
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Menu {
                    Button("国内三地三网") { options.city = "all" }
                    ForEach(SpeedOptions.domesticCities, id: \.self) { name in
                        Button("\(name)三网") {
                            options.city = name
                            options.apple = false
                        }
                    }
                } label: { Label(options.cityLabel, systemImage: "location") }
                .accessibilityIdentifier("speedtest-city")
                Spacer(minLength: 0)
                Menu {
                    Button("快速 · 每点每向 50 MiB") { options.sizeMib = 50 }
                    Button("完整 · 每点每向 500 MiB") { options.sizeMib = 500 }
                } label: {
                    Label(options.sizeMib == 500 ? "完整" : "快速", systemImage: "slider.horizontal.3")
                }.accessibilityIdentifier("speedtest-budget")
            }
            .buttonStyle(.bordered)
            .font(.system(size: 11, weight: .semibold))
            .tint(MonitorStyle.mint)
            .disabled(!allowed)
            if options.city == "all" {
                Toggle("加入 Apple IPv4 国际测速", isOn: $options.apple)
                    .font(.system(size: 11))
                    .tint(MonitorStyle.mint)
                    .disabled(!allowed)
                    .accessibilityIdentifier("speedtest-apple")
            }
            Text("目标载荷约 \(options.budgetLabel) · \(options.pointCount) 个测点，双向合计")
                .font(.system(size: 11, weight: .medium))
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier("speedtest-payload")
            if let warning = quotaWarning(options) { note(warning, color: .orange) }
            Button {
                confirmedOptions = options
                confirm = true
            } label: {
                Label(busy ? "测速处理中" : "立即测速", systemImage: "play.circle")
                    .font(.system(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 7)
            }
            .buttonStyle(.borderedProminent)
            .tint(MonitorStyle.mint)
            .disabled(!allowed)
            .accessibilityIdentifier("speedtest-run")
        }
    }

    private var blocker: String? {
        if demo { return nil }
        guard let status else { return "正在读取测速能力…" }
        if status.speedtestExcluded == true { return "此节点不参与独立测速。" }
        if status.speedtestExcluded == nil { return "此主控版本未提供单线程测速。" }
        if !status.canRun { return "只有面板管理员可以手动下发测速。" }
        if status.speedtestAvailable?.contains(nodeID) != true { return "节点采集器尚未升级或暂时离线。" }
        if status.tcpJob(for: nodeID)?.isActive == true || status.nodeQualityJob(for: nodeID)?.isActive == true {
            return "该节点已有三网检测或完整报告任务，结束后才能下发测速。"
        }
        return nil
    }

    private func quotaWarning(_ options: SpeedOptions) -> String? {
        guard !demo, let report = store.trafficReports[nodeID] else { return nil }
        let state = report.displayState(at: Int(Date().timeIntervalSince1970))
        guard state == .verified || state == .estimated,
              let limit = report.limitBytes, let used = report.usedBytes else { return nil }
        if max(0, limit - used) < Double(options.payloadMib) * 1_048_576 {
            return "剩余额度约 \(SpeedOptions.volumeLabel(max(0, limit - used)))，低于双向目标载荷；商家计费口径可能不同。"
        }
        return nil
    }

    private func confirmationText(_ options: SpeedOptions) -> String {
        var text = "\(options.cityLabel)\(options.apple ? " + Apple IPv4" : "")，双向目标载荷约 \(options.budgetLabel)。实际计费因传输开销与商家口径而异。仅下发一次，不会自动重试。"
        if let warning = quotaWarning(options) { text += "\n" + warning }
        return text
    }

    @ViewBuilder
    private func jobState(_ job: RouteJob) -> some View {
        if job.isActive {
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                note([job.stageTitle ?? job.statusTitle, job.progressTitle, job.elapsedTitle]
                    .compactMap { $0 }.joined(separator: " · "))
            }.accessibilityIdentifier("speedtest-progress")
        } else if !["success", "succeeded", "completed"].contains(job.status) {
            note("本次测速：\(job.statusTitle)。" + (report == nil ? "" : "下方仍为上次成功结果。"),
                 color: .orange)
        }
    }

    private func results(_ report: SpeedReport) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Divider()
            note("上次成功 · \(TCPQualityReport.dateLabel(report.checkedAt)) 北京时间")
            note("国内双向有效样本 \(report.sampleCount)/\(report.domestic.count) · 汇总不含 Apple IPv4")
            HStack(alignment: .top, spacing: 5) {
                stat("回程中位", report.medianReturn, decimals: 1, unit: " Mbps")
                stat("去程中位", report.medianForward, decimals: 1, unit: " Mbps")
                stat("最高回程重传", report.maxRetrans, decimals: 2, unit: "%")
            }
            HStack(spacing: 5) {
                filterButton("全部", value: nil)
                ForEach(SpeedOptions.carriers, id: \.self) { name in filterButton(name, value: name) }
            }
            ForEach(SpeedOptions.domesticCities, id: \.self) { city in
                let rows = report.domestic.filter { $0.city == city && (carrier == nil || carrier == $0.carrier) }
                if !rows.isEmpty {
                    Text(city).font(.system(size: 12, weight: .semibold))
                    ForEach(rows) { row in reportRow(row, international: false) }
                }
            }
            if let row = report.international {
                Text("国际").font(.system(size: 12, weight: .semibold))
                reportRow(row, international: true)
            }
            DisclosureGroup("TCP 参数") {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(report.tcp.entries.enumerated()), id: \.offset) { _, field in
                        HStack { Text(field.0); Spacer(minLength: 4); Text(field.1) }
                    }
                }.padding(.top, 8)
            }.font(.system(size: 11))
            Button { share = true } label: {
                Label("查看完整长图", systemImage: "photo")
                    .font(.system(size: 12, weight: .semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 7)
            }
            .buttonStyle(.bordered)
            .tint(MonitorStyle.mint)
            .accessibilityIdentifier("speedtest-share")
        }
    }

    private func filterButton(_ title: String, value: String?) -> some View {
        Button { carrier = value } label: {
            Text(title).font(.system(size: 11, weight: .semibold)).frame(maxWidth: .infinity)
        }
        .buttonStyle(.bordered)
        .tint(carrier == value ? MonitorStyle.mint : .secondary)
        .accessibilityAddTraits(carrier == value ? .isSelected : [])
        .accessibilityIdentifier("speedtest-carrier-" + title)
    }

    private func stat(_ title: String, _ value: Double?, decimals: Int, unit: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.system(size: 9)).foregroundColor(.secondary)
            Text(SpeedRow.metric(value, decimals: decimals, unit: unit))
                .font(.system(size: 12, weight: .semibold, design: .rounded))
                .minimumScaleFactor(0.65).lineLimit(1)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(6)
        .background(MonitorStyle.blue.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityElement(children: .combine)
    }

    private func reportRow(_ row: SpeedRow, international: Bool) -> some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 4) {
                if international { note("国际下载与上传以 VPS 为观察端。") }
                else { note("回程：VPS → 国内测点；去程：国内测点 → VPS。") }
                note("耗时为对应连接 TLS 握手，不是单向传播延迟。")
                if let reason = row.missingReason { note(reason, color: .orange) }
            }.padding(.top, 5)
        } label: {
            HStack(alignment: .top, spacing: 6) {
                Text(row.carrier).font(.system(size: 10, weight: .semibold))
                    .frame(width: international ? 67 : 28, alignment: .leading)
                measurement(international ? "下载" : "回程", row.returnMbps, row.returnMs)
                measurement(international ? "上传" : "去程", row.forwardMbps, row.forwardMs)
                VStack(alignment: .leading, spacing: 3) {
                    Text(international ? "重传" : "回程重传").foregroundColor(.secondary)
                    Text(SpeedRow.metric(row.retransPct, decimals: 2, unit: "%")).monospacedDigit()
                }.font(.system(size: 9)).frame(width: 45, alignment: .leading)
            }
            .accessibilityElement(children: .combine)
        }
        .padding(7)
        .background(MonitorStyle.blue.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityIdentifier("speedtest-row-" + row.id)
    }

    private func measurement(_ title: String, _ speed: Double?, _ latency: Double?) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).foregroundColor(.secondary)
            Text(SpeedRow.metric(speed, decimals: 1, unit: " Mbps"))
                .fontWeight(.semibold)
                .lineLimit(1).minimumScaleFactor(0.7)
            Text(SpeedRow.metric(latency, decimals: 0, unit: " ms")).foregroundColor(.secondary)
        }
        .font(.system(size: 9)).monospacedDigit()
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func note(_ text: String, color: Color = .secondary) -> some View {
        Text(text).font(.system(size: 10)).foregroundColor(color).fixedSize(horizontal: false, vertical: true)
    }
}
