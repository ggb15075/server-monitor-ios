import SwiftUI

@MainActor
struct DashboardView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.scenePhase) private var scenePhase
    @State private var search = ""
    @State private var showSettings = false
    @State private var onlineOnly = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    header
                    if store.isDemo {
                        MessageBanner(text: "演示模式 · 以下为示例数据", symbol: "sparkles", color: MonitorStyle.violet)
                    }
                    if let error = store.errorMessage {
                        MessageBanner(text: "更新失败：\(error)\(store.nodes.isEmpty ? "" : "。下方保留上次成功获取的数据。")", color: .red)
                    }
                    if let warning = store.warningMessage {
                        MessageBanner(text: warning)
                    }
                    if store.nodes.isEmpty {
                        if store.isLoading {
                            VStack(spacing: 14) {
                                ProgressView()
                                Text("正在读取 NAS 监控数据…").font(.subheadline).foregroundColor(.secondary)
                            }.frame(maxWidth: .infinity).padding(.vertical, 80)
                        } else if store.config.baseURL.isEmpty && !store.isDemo {
                            welcome
                        } else {
                            emptyState(title: "还没有监控节点", subtitle: "在 Komari 后台添加服务器，并在服务器上安装采集 Agent。随后下拉刷新。", symbol: "server.rack")
                        }
                    } else {
                        searchBar
                        let groups = DashboardCityGroup.make(nodes: store.nodes, quality: store.cityQuality,
                                                              search: search, onlineOnly: onlineOnly)
                        if groups.isEmpty {
                            emptyState(title: "没有匹配的服务器", subtitle: "试试其他名称、城市或标签。", symbol: "magnifyingglass")
                        } else {
                            CityDashboardGrid(groups: groups)
                        }
                    }
                    footer
                }
                .padding(.horizontal, 12)
                .padding(.top, 10)
                .padding(.bottom, 24)
                .frame(maxWidth: store.nodes.isEmpty ? 680 : 960)
                .frame(maxWidth: .infinity)
            }
            .background(MonitorStyle.background)
            .navigationTitle("云哨")
            .navigationBarTitleDisplayMode(.large)
            .toolbar {
                ToolbarItemGroup(placement: .navigationBarTrailing) {
                    Button { Task { await refreshDashboard() } } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                    .accessibilityLabel("刷新监控")
                    .disabled(store.isLoading || (store.config.baseURL.isEmpty && !store.isDemo))
                    Button { showSettings = true } label: {
                        Image(systemName: "slider.horizontal.3")
                    }.accessibilityLabel("连接设置")
                }
            }
            .refreshable { await refreshDashboard() }
            .task(id: "\(store.connectionID)-\(scenePhase == .active)") {
                guard scenePhase == .active, !store.isDemo else { return }
                while !Task.isCancelled {
                    async let quality: Void = store.refreshTCPSummaries()
                    async let cities: Void = store.refreshCities()
                    _ = await (quality, cities)
                    do { try await Task.sleep(nanoseconds: 60_000_000_000) } catch { return }
                }
            }
            .sheet(isPresented: $showSettings) { ConnectionSettingsView() }
        }
    }

    private func refreshDashboard() async {
        async let metrics: Void = store.refresh()
        async let quality: Void = store.refreshTCPSummaries()
        async let cities: Void = store.refreshCities(force: true)
        _ = await (metrics, quality, cities)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 6) {
                Image(systemName: "waveform.path.ecg").foregroundColor(MonitorStyle.mint)
                Text(store.isDemo ? "服务器监控" : store.config.name)
                    .fontWeight(.semibold).lineLimit(1)
                Spacer(minLength: 3)
                if !store.nodes.isEmpty {
                    Text("按城市分组").foregroundColor(.secondary)
                }
            }.font(.system(size: 13))
            if !store.nodes.isEmpty {
                HStack(spacing: 0) {
                    summary("服务器", value: store.nodes.count, color: .primary)
                    Spacer()
                    summary("在线", value: store.nodes.filter(\.isOnline).count, color: MonitorStyle.mint)
                    Spacer()
                    summary("离线", value: store.nodes.filter { !$0.isOnline }.count, color: .secondary)
                }
                .padding(.horizontal, 16).padding(.vertical, 10)
                .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 15))
            }
        }
    }

    private func summary(_ title: String, value: Int, color: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            Text("\(value)").font(.system(size: 25, weight: .bold, design: .rounded)).foregroundColor(color)
            Text(title).font(.system(size: 11)).foregroundColor(.secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private var searchBar: some View {
        HStack(spacing: 9) {
            Image(systemName: "magnifyingglass").foregroundColor(.secondary)
            TextField("搜索名称、城市或标签", text: $search)
                .font(.system(size: 13)).autocorrectionDisabled()
            if !search.isEmpty {
                Button { search = "" } label: { Image(systemName: "xmark.circle.fill").foregroundColor(.secondary) }
                    .accessibilityLabel("清空搜索")
            }
            Button { onlineOnly.toggle() } label: {
                Image(systemName: onlineOnly ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
                    .foregroundColor(onlineOnly ? MonitorStyle.mint : .secondary)
            }
            .accessibilityLabel(onlineOnly ? "显示所有服务器" : "仅显示在线服务器")
        }
        .padding(12)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 12))
    }

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 22) {
            Image(systemName: "server.rack")
                .font(.system(size: 43, weight: .light)).foregroundColor(MonitorStyle.mint)
                .frame(width: 82, height: 82)
                .background(MonitorStyle.mint.opacity(0.08), in: RoundedRectangle(cornerRadius: 22))
            VStack(alignment: .leading, spacing: 8) {
                Text("连接你的 NAS")
                    .font(.title2.bold())
                Text("将 NAS 上的 Komari 面板连到云哨，即可随时查看服务器状态、流量和网络质量。")
                    .font(.subheadline).foregroundColor(.secondary).lineSpacing(4)
            }
            VStack(alignment: .leading, spacing: 12) {
                welcomeStep("1", "在 NAS Docker 中运行 Komari")
                welcomeStep("2", "在服务器安装采集 Agent")
                welcomeStep("3", "填入面板地址，开始监控")
            }
            Button { showSettings = true } label: {
                HStack { Text("添加监控面板"); Spacer(); Image(systemName: "arrow.right") }
                    .font(.system(size: 15, weight: .semibold))
                    .padding(16).foregroundColor(.white)
                    .background(MonitorStyle.mint, in: RoundedRectangle(cornerRadius: 12))
            }
            Button { store.useDemo() } label: {
                Text("先看看演示界面").font(.system(size: 13, weight: .medium))
                    .frame(maxWidth: .infinity)
            }
        }
        .padding(23)
        .background(MonitorStyle.card, in: RoundedRectangle(cornerRadius: 21))
    }

    private func welcomeStep(_ number: String, _ title: String) -> some View {
        HStack(spacing: 9) {
            Text(number).font(.system(size: 10, weight: .bold, design: .rounded))
                .frame(width: 20, height: 20)
                .background(MonitorStyle.mint.opacity(0.1), in: Circle()).foregroundColor(MonitorStyle.mint)
            Text(title).font(.system(size: 12)).foregroundColor(.secondary)
        }
    }

    private func emptyState(title: String, subtitle: String, symbol: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: symbol).font(.system(size: 34, weight: .light)).foregroundColor(.secondary)
            Text(title).font(.headline)
            Text(subtitle).font(.subheadline).foregroundColor(.secondary).multilineTextAlignment(.center)
            Button("连接设置") { showSettings = true }.font(.subheadline.weight(.semibold)).padding(.top, 5)
        }.frame(maxWidth: .infinity).padding(.horizontal, 24).padding(.vertical, 44)
    }

    private var footer: some View {
        VStack(spacing: 5) {
            if let updated = store.lastUpdated {
                HStack(spacing: 5) {
                    if store.isLoading { ProgressView().scaleEffect(0.6) }
                    Text("最后更新 \(updated.formatted(date: .omitted, time: .standard))")
                }
            }
            Text(store.isDemo ? "演示数据仅用于界面预览" : "数据来自你的 Komari 面板")
        }
        .font(.system(size: 10)).foregroundColor(.secondary)
        .frame(maxWidth: .infinity).padding(.top, 3)
    }
}

@MainActor
struct CityDashboardGrid: View {
    @EnvironmentObject private var store: MonitorStore
    let groups: [DashboardCityGroup]

    private let columns = [GridItem(.flexible(minimum: 0), spacing: 12, alignment: .top),
                           GridItem(.flexible(minimum: 0), spacing: 12, alignment: .top)]

    var body: some View {
        // Each section starts a fresh row, including after an odd number of servers.
        LazyVGrid(columns: columns, alignment: .leading, spacing: 12) {
            ForEach(groups) { group in
                Section {
                    ForEach(group.nodes) { node in
                        serverTile(node)
                    }
                } header: {
                    cityHeader(group)
                }
            }
        }
    }

    private func cityHeader(_ group: DashboardCityGroup) -> some View {
        HStack(spacing: 8) {
            Text(MonitorFormat.flag(group.city.countryCode))
                .accessibilityHidden(true)
            Text(group.city.title)
                .font(.system(size: 15, weight: .bold))
                .lineLimit(2).minimumScaleFactor(0.85)
                .layoutPriority(1)
            Rectangle()
                .fill(Color(uiColor: .separator))
                .frame(height: 1)
                .accessibilityHidden(true)
            Text("\(group.nodes.count) 台")
                .font(.system(size: 12, weight: .medium, design: .rounded))
                .foregroundColor(.secondary)
                .fixedSize()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
        .accessibilityIdentifier("city-" + group.city.title)
    }

    private func serverTile(_ node: ServerNode) -> some View {
        let report = store.tcpReports[node.id]
        return VStack(spacing: 0) {
            NavigationLink {
                NodeDetailView(nodeID: node.id)
            } label: {
                CityNodeCard(node: node, tcpReport: report,
                           tcpSummaryStale: store.tcpSummaryStale)
            }
            .accessibilityIdentifier("node-" + node.id)
            .buttonStyle(.plain)

            if node.routeReport != nil || report != nil {
                // Keep the horizontal scroll area separate from both navigation links.
                ScrollView(.horizontal) {
                    HStack(spacing: 5) {
                        DashboardRouteBadges(report: node.routeReport, tcp: report,
                                             refreshFailed: store.tcpSummaryStale, compact: true)
                    }
                    .fixedSize(horizontal: true, vertical: false)
                    .padding(.horizontal, 10)
                    .frame(minHeight: 32)
                }
                .accessibilityIdentifier("route-badges-" + node.id)
                .background(MonitorStyle.muted.opacity(0.25))
            }

            if let report, !report.rows.isEmpty {
                NavigationLink {
                    ScrollView {
                        if let current = store.nodes.first(where: { $0.id == node.id }) {
                            NodeNetworkView(node: current)
                                .padding(16).frame(maxWidth: 680)
                        } else {
                            Text("节点已移除")
                        }
                    }
                    .background(MonitorStyle.background)
                    .navigationTitle(node.name)
                    .navigationBarTitleDisplayMode(.inline)
                } label: {
                    HStack(spacing: 4) {
                        Text("全国三网").fontWeight(.medium)
                        Spacer(minLength: 1)
                        let clear = report.rows.filter { $0.band == .clear }.count
                        Text("\(clear)/\(report.rows.count) 零丢包")
                        Image(systemName: "chevron.right").font(.system(size: 9))
                    }
                    .font(.system(size: 10)).lineLimit(1).minimumScaleFactor(0.8)
                    .foregroundColor(store.tcpSummaryStale || (!store.isDemo && report.isStale())
                                     ? MonitorStyle.orange : MonitorStyle.mint)
                    .frame(minHeight: 38).padding(.horizontal, 10)
                    .background(MonitorStyle.mint.opacity(0.07))
                    .contentShape(Rectangle())
                }
                .accessibilityIdentifier("tcp-summary-" + node.id)
            }
        }
        .buttonStyle(.plain)
        .background(MonitorStyle.card)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

private struct CityNodeCard: View {
    let node: ServerNode
    let tcpReport: TCPQualityReport?
    let tcpSummaryStale: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 5) {
                Circle().fill(node.isOnline ? MonitorStyle.mint : .gray).frame(width: 7, height: 7)
                    .accessibilityLabel(node.isOnline ? "在线" : "离线")
                Text(node.name).font(.system(size: 13, weight: .semibold))
                    .lineLimit(2).truncationMode(.middle)
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.system(size: 9)).foregroundColor(.secondary)
            }
            HStack(spacing: 4) {
                Text(node.isOnline ? "在线" : "离线").foregroundColor(node.isOnline ? MonitorStyle.mint : .secondary)
                if !node.os.isEmpty { Text(node.os) }
                Spacer(minLength: 0)
                if node.ipv4 != nil { Text("v4") }
                if node.ipv6 != nil { Text("v6") }
            }.font(.system(size: 10)).foregroundColor(.secondary).lineLimit(1)
            HStack(spacing: 8) {
                metric("CPU", node.cpuPercent, MonitorStyle.blue)
                metric("内存", node.memoryPercent, MonitorStyle.violet)
                metric("磁盘", node.diskPercent, MonitorStyle.orange)
            }
            HStack(spacing: 5) {
                rate("arrow.up", node.uploadBytesPerSecond, MonitorStyle.mint)
                rate("arrow.down", node.downloadBytesPerSecond, MonitorStyle.blue)
            }
            if let quota = TrafficQuota(node: node) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("流量配额").font(.system(size: 10)).foregroundColor(.secondary)
                    Text("\(MonitorFormat.bytes(quota.used)) / \(MonitorFormat.bytes(quota.limit))")
                        .font(.system(size: 11, weight: .semibold, design: .rounded))
                        .lineLimit(1).minimumScaleFactor(0.75)
                    if let fraction = quota.fractionUsed {
                        ProgressView(value: fraction)
                            .progressViewStyle(.linear)
                            .tint(fraction >= 1 ? MonitorStyle.orange : MonitorStyle.mint)
                            .accessibilityHidden(true)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider()
            FujianProbePanel(node: node, report: tcpReport, stale: tcpSummaryStale, compact: true)
                .equatable()
        }
        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private func metric(_ title: String, _ value: Double?, _ color: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title).font(.system(size: 10)).foregroundColor(.secondary)
            Text(MonitorFormat.percent(value)).font(.system(size: 12, weight: .semibold, design: .rounded))
                .lineLimit(1).minimumScaleFactor(0.8)
            SegmentedBar(percent: value, color: color, count: 6)
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    private func rate(_ icon: String, _ value: Double?, _ color: Color) -> some View {
        HStack(spacing: 2) {
            Image(systemName: icon).foregroundColor(color)
            Text(MonitorFormat.speed(value)).lineLimit(1).minimumScaleFactor(0.72)
        }.font(.system(size: 10, weight: .medium)).frame(maxWidth: .infinity, alignment: .leading)
    }
}
