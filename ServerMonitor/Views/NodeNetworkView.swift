import SwiftUI

@MainActor
struct NodeNetworkView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.scenePhase) private var scenePhase
    let node: ServerNode
    @State private var tab = 0
    @State private var routes: RouteStatusResponse?
    @State private var quality: IPQualityResponse?
    @State private var routeError: String?
    @State private var qualityError: String?
    @State private var routeMessage: String?
    @State private var qualityMessage: String?
    @State private var submittingRoute = false
    @State private var submittingQuality = false
    @State private var loading = false
    @State private var loadedConnection = ""
    @State private var routeOperation: Task<Void, Never>?
    @State private var qualityOperation: Task<Void, Never>?
    @State private var selectedReport: RouteJob?

    private var qualityNode: IPQualityNode? { quality?.nodes[node.id] }
    private var routeBusy: Bool {
        let fullReportBusy = routes?.fullReportJob?.uuid == node.id && routes?.fullReportJob?.isActive == true
        return submittingRoute || (routes?.jobs.contains { $0.uuid == node.id && $0.isActive } ?? false) || fullReportBusy
    }
    private var qualityBusy: Bool { submittingQuality || qualityNode?.isBusy == true }
    private var taskID: String { "\(store.connectionID)-\(node.id)-\(scenePhase == .active)" }

    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack {
                Label("网络详情", systemImage: "network")
                    .font(.system(size: 14, weight: .semibold))
                Spacer()
                if loading { ProgressView().scaleEffect(0.75) }
                Button { Task { await refresh() } } label: { Image(systemName: "arrow.clockwise") }
                    .accessibilityLabel("刷新线路和 IP 质量结果")
                    .disabled(loading)
            }
            Picker("网络详情类别", selection: $tab) {
                Text("线路实测").tag(0)
                Text("IP 质量").tag(1)
            }.pickerStyle(.segmented)
            if tab == 0 { routeContent } else { qualityContent }
        }
        .padding(17)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 17))
        .task(id: taskID) {
            guard scenePhase == .active else { return }
            if loadedConnection != store.connectionID {
                routes = nil; quality = nil; routeError = nil; qualityError = nil
                routeMessage = nil; qualityMessage = nil
                loadedConnection = store.connectionID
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
        .onDisappear { routeOperation?.cancel(); qualityOperation?.cancel() }
        .sheet(item: $selectedReport) { job in
            NavigationStack { RouteReportView(job: job, nodeName: node.name) }
                .environmentObject(store)
        }
    }

    private var routeContent: some View {
        VStack(alignment: .leading, spacing: 13) {
            actionButton(routeBusy ? "线路检测中…" : "立即检测去程和回程", symbol: "point.topleft.down.to.point.bottomright.curvepath",
                         disabled: routeBusy || routes?.canRun != true || routeError != nil || store.isDemo) { runRoutes() }
            if store.isDemo {
                note("双向线路、任务状态及 IP 数据均为演示示例。")
            } else if routes?.canRun == false {
                note("使用面板管理员 API Token 连接后可手动检测。")
            }
            if let routeMessage { note(routeMessage, color: MonitorStyle.mint) }
            if let routeError { note(routeError, color: .orange) }
            note("自动检测：每天北京时间 08:00")
            if let next = routes?.schedule?.nextRunAt { timestamp("下次", next) }
            ForEach(latestJobs) { job in
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text(job.directionTitle).fontWeight(.medium)
                        Spacer()
                        if job.isActive { ProgressView().scaleEffect(0.65) }
                        Text(job.statusTitle).foregroundColor(job.status == "failed" ? .orange : .secondary)
                    }.font(.system(size: 11))
                    if let stage = job.stageTitle {
                        note([stage, job.progressTitle, job.elapsedTitle].compactMap { $0 }.joined(separator: " · "))
                    }
                    if job.isActive {
                        timestamp("最近心跳", job.heartbeatAt)
                        note("检测在节点后台继续；下方保留上次成功结果，完成后更新。")
                    }
                    if let error = job.error, !error.isEmpty { note(error, color: .orange) }
                    timestamp(job.finishedAt == nil ? "提交" : "完成", job.finishedAt ?? job.createdAt)
                }
            }
            if let report = reportEntry {
                Button { selectedReport = report } label: {
                    HStack {
                        Label("查看完整检测报告", systemImage: "doc.text.magnifyingglass")
                        Spacer()
                        Image(systemName: "chevron.right").font(.system(size: 10, weight: .semibold))
                    }.font(.system(size: 12, weight: .medium)).padding(.vertical, 6)
                }.buttonStyle(.bordered).tint(MonitorStyle.mint)
            }
            if let seen = routes?.workerLastSeen { timestamp("节点采集服务最近连接", seen) }
            RouteDirectionPanel(direction: .forward, measurement: node.routeReport?.forward, detailed: true)
            RouteDirectionPanel(direction: .returnRoute, measurement: node.routeReport?.returnRoute, detailed: true)
            note("实测 ASN、CN2 数据源标注和地址段推断分别展示；未返回 ASN 的标注不作为 AS4809 实测。去程由所列国内测点发起，回程由 VPS 本机发起，均仅代表所列目标。单凭 ASN 无法区分 GT 与 GIA。")
        }
    }

    private var reportEntry: RouteJob? {
        if store.isDemo, let report = routes?.fullReport, report.uuid == node.id { return report }
        return routes?.completeReport(nodeID: node.id)
    }

    private var latestJobs: [RouteJob] {
        var directions = Set<String>()
        var latest = Array((routes?.jobs ?? []).filter {
            $0.uuid == node.id && ["forward", "return"].contains($0.direction) && directions.insert($0.direction).inserted
        }.prefix(2))
        if let reportJob = routes?.fullReportJob, reportJob.uuid == node.id, reportJob.direction == "nodequality" {
            latest.append(reportJob)
        }
        return latest
    }

    private var qualityContent: some View {
        VStack(alignment: .leading, spacing: 13) {
            actionButton(qualityBusy ? "IP 检测中…" : "立即检测 IP", symbol: "checkmark.shield",
                         disabled: qualityBusy || quality?.canRun != true || qualityError != nil || store.isDemo) { runQuality() }
            note("自动检测：每小时北京时间整点")
            if let next = quality?.schedule?.nextRunAt { timestamp("下次", next) }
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
            if source?.isStale() == true || ["error", "ip_mismatch"].contains(source?.status ?? "") {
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
        guard !loading else { return }
        loading = true
        defer { loading = false }
        async let route: Void = refreshRoutes()
        async let ip: Void = refreshQuality()
        _ = await (route, ip)
    }

    private func refreshRoutes() async {
        do {
            let result = try await store.fetchRouteStatus(nodeID: node.id)
            guard !Task.isCancelled else { return }
            routes = result; routeError = nil
        } catch {
            guard !Task.isCancelled, !(error is CancellationError) else { return }
            routeError = diagnosticError(error, name: "线路")
        }
    }

    private func refreshQuality() async {
        do {
            let result = try await store.fetchIPQuality(nodeID: node.id)
            guard !Task.isCancelled else { return }
            quality = result; qualityError = nil
        } catch {
            guard !Task.isCancelled, !(error is CancellationError) else { return }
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

    private func runRoutes() {
        guard !routeBusy, routes?.canRun == true, !store.isDemo else { return }
        submittingRoute = true; routeMessage = nil
        routeOperation = Task {
            defer { submittingRoute = false }
            do {
                let result = try await store.runRoutes(nodeID: node.id, includeNodeQuality: routes?.nodequalityAvailable == true)
                guard !Task.isCancelled else { return }
                routeMessage = result.jobs.isEmpty ? "任务已存在，正在刷新状态。" : "双向线路任务已提交，等待测点和节点完成。"
                await refreshRoutes()
                await store.refresh()
            } catch {
                guard !Task.isCancelled, !(error is CancellationError) else { return }
                routeMessage = "提交结果暂未确认，后台任务可能已建立；正在读取状态，请勿重复提交。"
                await refreshRoutes()
            }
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
