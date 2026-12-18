import SwiftUI

@MainActor
struct NodeNetworkView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.scenePhase) private var scenePhase
    let node: ServerNode
    private enum NetworkTab: Hashable { case quality, speedTest, ipQuality }
    @State private var tab: NetworkTab
    @State private var speedOperation: Task<Void, Never>?
    @State private var speedMessage: String?
    @State private var submittingSpeed = false
    @State private var speedSubmissionScope: String?
    @State private var pendingSpeedRequest: UUID?
    @State private var routes: RouteStatusResponse?
    @State private var quality: IPQualityResponse?
    @State private var routeError: String?
    @State private var qualityError: String?
    @State private var reportMessage: String?
    @State private var qualityMessage: String?
    @State private var submittingReport = false
    @State private var submittingQuality = false
    @State private var loadingRequest: UUID?
    @State private var refreshSignal = UUID()
    @State private var loadedScope = ""
    @State private var reportOperation: Task<Void, Never>?
    @State private var qualityOperation: Task<Void, Never>?
    @State private var selectedReport: RouteJob?
    @State private var routeRequestID = UUID()
    @State private var qualityRequestID = UUID()
    @State private var tcpOperation: Task<Void, Never>?
    @State private var tcpMessage: String?
    @State private var submittingTCP = false

    init(node: ServerNode, showIPQuality: Bool = false) {
        self.node = node
        _tab = State(initialValue: showIPQuality ? .ipQuality : .quality)
    }

    private var qualityNode: IPQualityNode? { quality?.nodes[node.id] }
    private var reportJob: RouteJob? { routes?.nodeQualityJob(for: node.id) }
    private var reportBusy: Bool { submittingReport || reportJob?.isActive == true }
    private var reportEnabled: Bool {
        !store.isDemo && !reportBusy && routeError == nil &&
        routes?.canRun == true && routes?.supportsNodeQuality(node.id) == true
    }
    private var qualityBusy: Bool { submittingQuality || qualityNode?.isBusy == true }
    private var loading: Bool { loadingRequest != nil }
    private var scope: String { "\(store.connectionID)-\(node.id)" }
    private var taskID: String { "\(scope)-\(scenePhase == .active)-\(refreshSignal)" }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            reportBar
            VStack(alignment: .leading, spacing: 15) {
                HStack {
                    Label("网络详情", systemImage: "network")
                        .font(.system(size: 14, weight: .semibold))
                    Spacer()
                    if loading { ProgressView().scaleEffect(0.75) }
                    Button { refreshSignal = UUID() } label: { Image(systemName: "arrow.clockwise") }
                        .accessibilityLabel("刷新检测报告、三网质量和 IP 质量")
                        .disabled(loading)
                }
                Picker("网络详情类别", selection: $tab) {
                    Text("三网质量").tag(NetworkTab.quality)
                    Text("单线程测速").tag(NetworkTab.speedTest)
                    Text("IP 质量").tag(NetworkTab.ipQuality)
                }.pickerStyle(.segmented)
                if tab == .quality {
                    TCPQualityPanel(nodeID: node.id, status: routes, demo: store.isDemo,
                                    submitting: submittingTCP, error: routeError, message: tcpMessage, run: runTCP)
                } else if tab == .speedTest {
                    SpeedTestPanel(nodeID: node.id, status: routes, demo: store.isDemo,
                                   submitting: submittingSpeed, error: routeError, message: speedMessage,
                                   run: runSpeed).id(scope)
                } else { qualityContent }
            }
            .padding(17)
            .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 17))
        }
        .task(id: taskID) {
            guard !Task.isCancelled, scenePhase == .active else { return }
            if loadedScope != scope {
                routes = nil; quality = nil; routeError = nil; qualityError = nil
                reportMessage = nil; qualityMessage = nil; tcpMessage = nil
                selectedReport = nil
                speedOperation?.cancel()
                submittingSpeed = false; speedMessage = nil
                speedSubmissionScope = nil; pendingSpeedRequest = nil
                loadedScope = scope
            }
            await refresh()
            guard !store.isDemo else { return }
            // Poll both independent queues while this screen is visible, including
            // native jobs after central lookups have already completed.
            while !Task.isCancelled {
                do { try await Task.sleep(nanoseconds: 5_000_000_000) } catch { return }
                guard !Task.isCancelled else { return }
                await refresh()
            }
        }
        .onDisappear { reportOperation?.cancel(); qualityOperation?.cancel(); tcpOperation?.cancel(); speedOperation?.cancel() }
        .sheet(item: $selectedReport) { job in
            NavigationStack { RouteReportView(job: job, nodeName: node.name) }
                .environmentObject(store)
        }
    }

    private var reportBar: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 12) {
                Button {
                    if let report = reportEntry { selectedReport = report }
                } label: {
                    HStack(spacing: 9) {
                        Image(systemName: "doc.text.magnifyingglass")
                            .font(.system(size: 19)).foregroundColor(MonitorStyle.mint)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(reportEntry == nil ? "完整检测报告" : "查看完整检测报告")
                                .font(.system(size: 14, weight: .semibold))
                            Text("NodeQuality · 每天北京时间 08:00")
                                .font(.system(size: 10)).foregroundColor(.secondary)
                        }
                        Spacer(minLength: 0)
                        if reportEntry != nil {
                            Image(systemName: "chevron.right").font(.caption).foregroundColor(MonitorStyle.mint)
                        }
                    }
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain).disabled(reportEntry == nil)
                .accessibilityIdentifier("nodequality-report")
                Button(reportBusy ? "检测中" : reportEntry == nil ? "检测" : "重测", action: runReport)
                    .buttonStyle(.bordered).tint(MonitorStyle.mint).font(.system(size: 12, weight: .medium))
                    .disabled(!reportEnabled).accessibilityIdentifier("nodequality-run")
            }
            if let job = reportJob, job.isActive {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    note([job.stageTitle ?? job.statusTitle, job.progressTitle, job.elapsedTitle]
                        .compactMap { $0 }.joined(separator: " · "))
                }
            } else if let job = reportJob, ["failed", "error", "timed_out", "interrupted"].contains(job.status) {
                note(job.statusTitle + (job.error.map { " · " + $0 } ?? ""), color: .orange)
            }
            if let report = reportEntry {
                timestamp("上次完成", report.finishedAt ?? report.createdAt)
            } else if routes != nil && !reportBusy {
                note("暂无可用的官方报告。")
            }
            if let reportMessage { note(reportMessage) }
            if let routeError {
                if tab == .ipQuality { note(routeError, color: .orange) }
            } else if let routes, !store.isDemo {
                if !routes.supportsNodeQuality(node.id) {
                    note("节点未接入完整检测或暂时离线。")
                } else if !routes.canRun {
                    note("仅管理员可发起检测。")
                }
            }
        }
        .padding(.horizontal, 17).padding(.vertical, 11)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 17))
    }

    private var reportEntry: RouteJob? {
        if store.isDemo, let report = routes?.fullReport, report.uuid == node.id { return report }
        return routes?.completeReport(nodeID: node.id)
    }

    private var qualityContent: some View {
        VStack(alignment: .leading, spacing: 13) {
            actionButton(qualityBusy ? "IP 检测中…" : "立即检测 IP", symbol: "checkmark.shield",
                         disabled: qualityBusy || quality?.canRun != true || qualityError != nil || store.isDemo) { runQuality() }
                .accessibilityIdentifier("ip-quality-run")
            if let schedule = quality?.schedule {
                note(schedule.ipQualityScheduleLabel)
                if schedule.enabled != false, let next = schedule.nextRunAt { timestamp("下次", next) }
            } else {
                note("正在等待读取主控的自动检测日程。")
            }
            if store.isDemo { note("演示数据 · 分数及地址仅供预览。", color: MonitorStyle.violet) }
            else if quality?.canRun == false { note("使用面板管理员 API Token 连接后可手动检测。") }
            if let qualityMessage { note(qualityMessage, color: MonitorStyle.mint) }
            if let qualityError { note(qualityError, color: .orange) }
            note("评分越高代表对应来源评估的风险越高；IPPure 与 Proxycheck 分别展示。")
            if let current = qualityNode {
                HStack {
                    Text(current.statusTitle).font(.system(size: 11, weight: .medium))
                    Spacer()
                    if current.isBusy { ProgressView().scaleEffect(0.7) }
                }
                if let message = current.message { note(message) }
                if current.addresses.isEmpty {
                    note(current.status == "no_address" ? "当前访问权限下没有可查询的公网地址。" : "等待首批查询结果；没有结果的属性显示为未知。")
                }
                ForEach(Array(current.addresses.prefix(8))) { address in
                    qualityAddress(address)
                }
                if let events = current.history, !events.isEmpty {
                    DisclosureGroup("近期变化 · \(min(events.count, 30)) 条") {
                        VStack(alignment: .leading, spacing: 9) {
                            ForEach(Array(events.prefix(30).enumerated()), id: \.offset) { _, event in
                                VStack(alignment: .leading, spacing: 3) {
                                    note(event.message ?? "IP 信息已更新")
                                    if let ip = event.ip { note(ip) }
                                    timestamp("时间", event.checkedAt)
                                }
                            }
                        }.padding(.top, 8)
                    }.font(.system(size: 11))
                }
            } else if qualityError == nil {
                note(loading ? "正在读取 IP 质量…" : "尚无 IP 质量结果。下拉或点右上角刷新。")
            }
            if quality?.configured?.proxycheck == false { note("主控尚未配置 Proxycheck。可在网页面板保存数据源 Key，App 只读取结果。") }
        }
    }

    private func qualityAddress(_ address: IPQualityAddress) -> some View {
        VStack(alignment: .leading, spacing: 13) {
            VStack(alignment: .leading, spacing: 4) {
                Text("IPv\(address.version)").font(.system(size: 11, weight: .semibold)).foregroundColor(MonitorStyle.blue)
                Text(address.ip).font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
            }
            sourcePanel("native", source: address.sources["native"])
            sourcePanel("risk", source: address.sources["risk"])
            DisclosureGroup("基础信息与 BGP 网段") {
                VStack(alignment: .leading, spacing: 14) {
                    sourcePanel("geo", source: address.sources["geo"])
                    sourcePanel("network", source: address.sources["network"])
                    sourcePanel("blacklist", source: address.sources["blacklist"])
                }.padding(.top, 12)
            }.font(.system(size: 11))
        }
        .padding(12)
        .background(MonitorStyle.blue.opacity(0.035), in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(MonitorStyle.blue.opacity(0.12), lineWidth: 1))
    }

    private func sourcePanel(_ key: String, source: IPQualitySource?) -> some View {
        let names = ["native": "住宅 / 广播属性 · IPPure", "risk": "风险标签 · Proxycheck", "geo": "基础信息 · ipwho.is", "network": "BGP 网段 · RIPEstat", "blacklist": "黑名单"]
        let data = source?.hasData == true ? source?.data : nil
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text(names[key] ?? key).font(.system(size: 12, weight: .semibold))
                Spacer(minLength: 4)
                Text(source?.statusTitle ?? "未知").font(.system(size: 9)).foregroundColor(.secondary)
            }
            if source?.isStale(maximumAge: quality?.schedule?.ipQualityMaximumAge ?? 90 * 60) == true ||
                ["error", "ip_mismatch"].contains(source?.status ?? "") {
                note(source?.hasData == true ? "旧值 · 本次未获得有效新结果，下方保留上次成功数据。" : "本次未获得有效结果，属性未知。", color: .orange)
            }
            if key == "native" {
                scoreRow("IPPure", score: data?.score)
                field("住宅属性", DiagnosticStatus.flag(data?.residential))
                field("广播标志", DiagnosticStatus.flag(data?.broadcast))
                field("采集出口", data?.ip ?? "未知")
                note("由节点本机直连采集；住宅、广播属性采用 IPPure 的判断。")
            } else if key == "risk" {
                scoreRow("Proxycheck", score: data?.score)
                HStack(spacing: 15) {
                    compactFlag("代理", data?.proxy)
                    compactFlag("VPN", data?.vpn)
                    compactFlag("机房", data?.hosting)
                }
                field("类型", data?.typeTitle ?? "未知")
                field("服务商", data?.provider ?? "未知")
            } else if key == "geo" {
                field("国家 / 地区", joined([data?.country, data?.countryCode]))
                field("省 / 城市", joined([data?.region, data?.city]))
                field("ASN", data?.asn ?? "未知")
                field("ISP", data?.isp ?? "未知")
                field("机构", data?.organization ?? "未知")
            } else if key == "network" {
                field("宣告网段", data?.prefix ?? "未知")
                field("宣告 ASN", data?.asns?.joined(separator: " · ") ?? "未知")
                note("基于 RIPEstat 周期性路由数据。")
            } else { note("尚未接入黑名单查询源，当前结果未知。") }
            if let message = source?.message, !message.isEmpty { note(message) }
            if key == "native", source?.status == "awaiting_agent", source?.message == nil {
                note("等待节点采集服务接入或恢复连接。")
            }
            if let checked = source?.checkedAt { timestamp("本次查询", checked) }
            if let success = source?.lastSuccessAt { timestamp("上次成功", success) }
        }
    }

    private func scoreRow(_ name: String, score: Double?) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text("\(name) 风险评分").font(.system(size: 11)).foregroundColor(.secondary)
            Spacer()
            Text(DiagnosticStatus.score(score)).font(.system(size: 19, weight: .semibold, design: .rounded))
                .foregroundColor(score.map { $0 >= 60 ? Color.orange : MonitorStyle.mint } ?? .secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private func compactFlag(_ name: String, _ value: Bool?) -> some View {
        Text("\(name) · \(DiagnosticStatus.flag(value))").font(.system(size: 10)).foregroundColor(.secondary)
    }

    private func field(_ title: String, _ value: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(title).foregroundColor(.secondary)
            Spacer(minLength: 0)
            Text(value.isEmpty ? "未知" : value).multilineTextAlignment(.trailing).textSelection(.enabled)
        }.font(.system(size: 10))
    }

    private func joined(_ values: [String?]) -> String {
        let text = values.compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
        return text.isEmpty ? "未知" : text
    }

    private func note(_ text: String, color: Color = .secondary) -> some View {
        Text(text).font(.system(size: 10)).foregroundColor(color).fixedSize(horizontal: false, vertical: true)
    }

    private func timestamp(_ label: String, _ value: String?) -> some View {
        Group {
            if let date = KomariDate.parse(value) {
                Text("\(label)：\(Self.beijingFormatter.string(from: date)) 北京时间")
                    .font(.system(size: 9)).foregroundColor(.secondary)
            }
        }
    }

    private static let beijingFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.timeZone = TimeZone(identifier: "Asia/Shanghai")
        formatter.dateFormat = "MM-dd HH:mm:ss"
        return formatter
    }()

    private func actionButton(_ title: String, symbol: String, disabled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: symbol).font(.system(size: 12, weight: .semibold))
                .frame(maxWidth: .infinity).padding(.vertical, 8)
        }.buttonStyle(.bordered).tint(MonitorStyle.mint).disabled(disabled)
    }

    private func refresh() async {
        // Manual refresh and foreground entry both restart the view's structured task.
        // The old pair of requests can still be unwinding when its replacement starts.
        guard !Task.isCancelled else { return }
        let requestID = UUID()
        loadingRequest = requestID
        defer { if loadingRequest == requestID { loadingRequest = nil } }
        async let route: Void = refreshRoutes()
        async let ip: Void = refreshQuality()
        _ = await (route, ip)
    }

    private func refreshRoutes() async {
        // A poll started before a manual submission must not replace its newer status.
        guard !Task.isCancelled else { return }
        let requestID = UUID()
        routeRequestID = requestID
        do {
            let result = try await store.fetchRouteStatus(nodeID: node.id)
            guard !Task.isCancelled, requestID == routeRequestID else { return }
            routes = result; routeError = nil
            if !store.isDemo, reportEntry == nil { selectedReport = nil }
            if result.tcpJob(for: node.id)?.isActive == true { tcpMessage = nil }
            if result.nodeQualityJob(for: node.id)?.isActive == true { reportMessage = nil }
        } catch {
            guard !Task.isCancelled, requestID == routeRequestID, !(error is CancellationError) else { return }
            if case MonitorError.unauthorized = error { routes = nil; selectedReport = nil }
            routeError = diagnosticError(error, name: "网络检测")
        }
    }

    private func refreshQuality() async {
        guard !Task.isCancelled else { return }
        let requestID = UUID()
        qualityRequestID = requestID
        do {
            let result = try await store.fetchIPQuality(nodeID: node.id)
            guard !Task.isCancelled, requestID == qualityRequestID else { return }
            quality = result; qualityError = nil
        } catch {
            guard !Task.isCancelled, requestID == qualityRequestID, !(error is CancellationError) else { return }
            if case MonitorError.unauthorized = error { quality = nil; qualityMessage = nil }
            qualityError = diagnosticError(error, name: "IP 质量")
        }
    }

    private func diagnosticError(_ error: Error, name: String) -> String {
        if let known = error as? MonitorError {
            switch known {
            case .unauthorized: return "无法读取\(name)，请检查面板 API Token 及访问权限。"
            case .http(404): return "该面板尚未接入\(name)接口。升级主控后可使用此功能。"
            default: break
            }
        }
        return "\(name)服务暂时无法连接，保留上次读取结果；页面显示期间会自动重试。"
    }

    private func runReport() {
        guard reportEnabled else { return }
        submittingReport = true
        reportMessage = nil
        reportOperation = Task {
            defer { submittingReport = false }
            do {
                let result = try await store.runNodeQuality(nodeID: node.id)
                guard !Task.isCancelled else { return }
                reportMessage = result.accepted(nodeID: node.id, direction: "nodequality")
                    ? "已提交，等待节点领取任务。" : "没有可提交的完整检测任务，请检查节点状态。"
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                reportMessage = "提交结果尚未确认，请刷新状态后再试。"
            }
            await refreshRoutes()
        }
    }

    private func runTCP() {
        guard !submittingTCP, !store.isDemo, routeError == nil, routes?.canRun == true,
              routes?.tcpqualityAvailable?.contains(node.id) == true, routes?.tcpJob(for: node.id)?.isActive != true else { return }
        submittingTCP = true
        tcpMessage = nil
        tcpOperation = Task {
            defer { submittingTCP = false }
            do {
                let result = try await store.runTCPQuality(nodeID: node.id)
                guard !Task.isCancelled else { return }
                tcpMessage = result.accepted(nodeID: node.id, direction: "tcpquality")
                    ? "已提交，等待节点领取任务。" : "没有可提交的三网检测任务，请检查节点状态。"
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                tcpMessage = "提交结果尚未确认，请刷新状态后再试。"
            }
            await refreshRoutes()
        }
    }

    private func runSpeed(_ options: SpeedOptions) {
        guard options.isValid, !store.isDemo, !submittingSpeed, !submittingTCP, !submittingReport,
              scenePhase == .active, loadedScope == scope, routeError == nil,
              routes?.allowsSpeedTest(for: node.id) == true else { return }
        let origin = scope
        let requestID = UUID()
        pendingSpeedRequest = requestID
        speedSubmissionScope = origin
        submittingSpeed = true
        speedMessage = nil
        speedOperation = Task {
            defer {
                if speedSubmissionScope == origin && pendingSpeedRequest == requestID {
                    submittingSpeed = false
                    pendingSpeedRequest = nil
                }
            }
            do {
                let result = try await store.runSpeedTest(nodeID: node.id, options: options, requestID: requestID)
                guard origin == scope, !Task.isCancelled else { return }
                speedMessage = result.accepted(nodeID: node.id, direction: "speedtest")
                    ? "已提交，等待节点领取。"
                    : "未提交测速：节点不支持、忙碌或任务已存在。"
            } catch {
                guard origin == scope, !Task.isCancelled, !(error is CancellationError) else { return }
                if case MonitorError.unauthorized = error {
                    speedMessage = "当前权限不能下发测速。"
                } else {
                    speedMessage = "未确认提交结果，请先查看任务状态。App 不会自动重试。"
                }
            }
            await refreshRoutes()
        }
    }

    private func runQuality() {
        guard !qualityBusy, quality?.canRun == true, !store.isDemo else { return }
        submittingQuality = true; qualityMessage = nil
        qualityOperation = Task {
            defer { submittingQuality = false }
            do {
                let result = try await store.runIPQuality(nodeID: node.id)
                guard !Task.isCancelled else { return }
                qualityMessage = result.queued > 0 || (result.nativeQueued ?? 0) > 0 ? "IP 检测已提交，主控查询与节点采集分别更新。" : "任务已存在或仍在冷却期，请稍后刷新结果。"
                await refreshQuality()
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                qualityMessage = "提交失败，请检查管理员权限或网络后重试。"
            }
        }
    }
}
