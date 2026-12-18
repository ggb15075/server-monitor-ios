import SwiftUI

@MainActor
struct ConnectionSettingsView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.dismiss) private var dismiss
    @State private var name = "我的云主控"
    @State private var address = ""
    @State private var token = ""
    @State private var refreshInterval = 5.0
    @State private var checkingConnection = false
    @State private var savedToken = ""
    @State private var confirmFujian = false
    @State private var enablingFujian = false
    @State private var createdProbes: Int?
    @State private var probeError: String?
    @State private var status: String?
    @State private var hasError = false
    @State private var loaded = false
    @State private var operation: Task<Void, Never>?

    private var isBusy: Bool { checkingConnection || enablingFujian }

    private var probeUnavailable: String? {
        if !loaded || store.isDemo || store.config.baseURL.isEmpty || store.lastUpdated == nil ||
            store.errorMessage != nil || store.nodes.isEmpty {
            return "请先连接面板并加载节点。"
        }
        if address != store.config.baseURL || token != savedToken {
            return "连接信息已更改，请先保存。"
        }
        if token.isEmpty { return "请先填写并保存 Komari 管理员 API Token。" }
        return nil
    }

    private var config: PanelConfig {
        PanelConfig(name: name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "我的云主控" : name.trimmingCharacters(in: .whitespacesAndNewlines), baseURL: address.trimmingCharacters(in: .whitespacesAndNewlines), refreshInterval: refreshInterval)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack(spacing: 12) {
                        Image(systemName: "externaldrive.connected.to.line.below")
                            .font(.system(size: 28)).foregroundColor(MonitorStyle.mint)
                        VStack(alignment: .leading, spacing: 4) {
                            Text("连接 Komari").font(.headline)
                            Text("从云主控读取服务器监控数据").font(.caption).foregroundColor(.secondary)
                        }
                    }.padding(.vertical, 8)
                }
                Section {
                    TextField("面板名称", text: $name)
                    TextField("https://monitor.example.com", text: $address)
                        .keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .accessibilityLabel("Komari 面板地址")
                    SecureField("API Token（公开面板可留空）", text: $token)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                } header: {
                    Text("面板连接")
                } footer: {
                    Text("填写 Komari 面板首页地址。局域网示例：http://192.168.1.10:25774。Token 保存在手机钥匙串中。")
                }
                .disabled(enablingFujian)
                Section {
                    Picker("刷新间隔", selection: $refreshInterval) {
                        Text("5 秒").tag(5.0)
                        Text("10 秒").tag(10.0)
                        Text("15 秒").tag(15.0)
                        Text("30 秒").tag(30.0)
                        Text("60 秒").tag(60.0)
                    }
                } header: {
                    Text("数据更新")
                } footer: {
                    Text("App 在前台时自动刷新。网络探测与历史记录由云主控与 Agent 持续采集。")
                }
                Section {
                    Button {
                        startOperation(save: false)
                    } label: {
                        HStack {
                            Text("测试连接")
                            Spacer()
                            if checkingConnection { ProgressView() } else { Image(systemName: "network") }
                        }
                    }.disabled(isBusy || address.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    if let status {
                        Text(status).font(.footnote).foregroundColor(hasError ? .red : MonitorStyle.mint)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if loaded && !store.isDemo && !store.config.baseURL.isEmpty {
                    fujianSection
                }
                Section {
                    Button {
                        store.useDemo()
                        dismiss()
                    } label: {
                        Label("查看演示数据", systemImage: "sparkles")
                    }.disabled(isBusy)
                    if store.isDemo || !store.config.baseURL.isEmpty {
                        Button(role: .destructive) {
                            store.disconnect()
                            dismiss()
                        } label: {
                            Text("断开当前面板并清除连接信息")
                        }.disabled(isBusy)
                    }
                }
                Section {
                    LabeledContent("应用", value: "云哨")
                    LabeledContent("支持系统", value: "iOS 16 及以上")
                    Link("Komari 开源项目", destination: URL(string: "https://github.com/komari-monitor/komari")!)
                    Text("只显示后端返回的指标。缺失数据以 — 表示；网络历史色块来自真实探测记录。")
                        .font(.footnote).foregroundColor(.secondary)
                } header: {
                    Text("关于")
                }
            }
            .navigationTitle("连接设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { operation?.cancel(); dismiss() }
                        .disabled(enablingFujian)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") { startOperation(save: true) }
                        .fontWeight(.semibold)
                        .disabled(isBusy || address.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onAppear {
                guard !loaded else { return }
                loaded = true
                name = store.config.name
                address = store.config.baseURL
                refreshInterval = store.config.refreshInterval
                token = store.storedToken
                savedToken = token
            }
            .onDisappear { operation?.cancel() }
            .interactiveDismissDisabled(isBusy)
        }
    }

    private var fujianSection: some View {
        Section {
            Button {
                confirmFujian = true
            } label: {
                HStack {
                    Text("启用福建三网探测")
                    Spacer()
                    if enablingFujian { ProgressView() } else { Image(systemName: "antenna.radiowaves.left.and.right") }
                }
            }
            .disabled(isBusy || probeUnavailable != nil || createdProbes != nil)
            .alert("启用福建三网探测？", isPresented: $confirmFujian) {
                Button("确认启用") { enableFujian() }
                Button("取消", role: .cancel) {}
            } message: {
                Text("将在「\(store.config.name)」的所有节点上补齐福建电信、联通、移动探测。新增任务每 60 秒执行一次 ICMP 探测，自动分配给新节点。已有任务保持不变。")
            }
            if let count = createdProbes {
                Text(count == 0 ? "福建三网任务已存在，无需重复添加。" : "已新增 \(count) 条任务，等待节点上报数据。")
                    .font(.footnote).foregroundColor(MonitorStyle.mint)
            } else if let probeError {
                Text(probeError).font(.footnote).foregroundColor(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
        } header: {
            Text("网络探测")
        } footer: {
            Text(probeUnavailable ?? "由各节点探测福建电信、联通和移动。需要管理员权限。")
        }
    }

    private func enableFujian() {
        guard !isBusy, createdProbes == nil, probeUnavailable == nil else { return }
        enablingFujian = true
        probeError = nil
        operation = Task {
            defer { enablingFujian = false }
            do {
                let count = try await store.enableFujianProbes()
                guard !Task.isCancelled else { return }
                createdProbes = count
            } catch {
                guard !Task.isCancelled else { return }
                probeError = error.localizedDescription
            }
        }
    }

    private func startOperation(save: Bool) {
        guard !isBusy else { return }
        checkingConnection = true
        status = nil
        operation = Task {
            defer { checkingConnection = false }
            do {
                if save {
                    try await store.configure(config, token: token.trimmingCharacters(in: .whitespacesAndNewlines))
                    guard !Task.isCancelled else { return }
                    dismiss()
                } else {
                    let count = try await store.testConnection(config, token: token.trimmingCharacters(in: .whitespacesAndNewlines))
                    guard !Task.isCancelled else { return }
                    hasError = false
                    status = "连接成功，读取到 \(count) 台服务器。"
                }
            } catch {
                guard !Task.isCancelled else { return }
                hasError = true
                status = error.localizedDescription
            }
        }
    }
}
