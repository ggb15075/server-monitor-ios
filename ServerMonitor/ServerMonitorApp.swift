import SwiftUI
#if DEBUG
import Combine
import UIKit
#endif

@main
@MainActor
struct ServerMonitorApp: App {
    @StateObject private var store: MonitorStore
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let arguments = ProcessInfo.processInfo.arguments
#if DEBUG
        if arguments.contains(DashboardColdStartFixture.argument) {
            _store = StateObject(wrappedValue: DashboardColdStartFixture.makeStore())
            return
        }
        if OfficialReportPreview.isRequested(arguments) {
            // A fresh, non-demo connection keeps this read-only preview away from saved panels.
            let defaults = UserDefaults(suiteName: "OfficialReportPreview-" + UUID().uuidString)!
            _store = StateObject(wrappedValue: MonitorStore(defaults: defaults))
            return
        }
        if arguments.contains("--demo-live") {
            let store = MonitorStore(demo: true)
            store.liveDemoEnabled = true
            _store = StateObject(wrappedValue: store)
            return
        }
#endif
        let demo = ["--demo", "--demo-node-detail", "--demo-tcpquality", "--demo-ip-quality", "--demo-route-report"]
            .contains { arguments.contains($0) }
        // Establish the preview connection before report views observe it.
        _store = StateObject(wrappedValue: MonitorStore(demo: demo))
    }

    var body: some Scene {
        WindowGroup {
            Group {
#if DEBUG
                if ProcessInfo.processInfo.arguments.contains(DashboardColdStartFixture.argument) {
                    normalContent.overlay(alignment: .bottomTrailing) {
                        Button("返回测试数据") { DashboardColdStartFixture.releaseResponses() }
                            .accessibilityIdentifier("fixture-release")
                            .buttonStyle(.borderedProminent)
                            .padding()
                    }
                } else if OfficialReportPreview.isRequested(ProcessInfo.processInfo.arguments) {
                    NavigationStack {
                        if let job = OfficialReportPreview.job(environment: ProcessInfo.processInfo.environment) {
                            RouteReportView(job: job, nodeName: ProcessInfo.processInfo.environment["NODEQUALITY_REPORT_NODE_NAME"] ?? "已保存的官方报告")
                        } else {
                            Text("官方报告预览地址无效")
                                .padding().navigationTitle("完整检测报告")
                        }
                    }
                } else if DemoLifecycleTest.enabled {
                    normalContent.overlay(alignment: .bottomTrailing) {
                        DemoLifecycleBadge(active: scenePhase == .active, tick: store.demoTick)
                            .padding(6)
                    }
                } else {
                    normalContent
                }
#else
                normalContent
#endif
            }
                .environmentObject(store)
                .tint(MonitorStyle.mint)
                .onAppear {
                    store.setActive(scenePhase == .active)
                }
                .onChange(of: scenePhase) { phase in
                    store.setActive(phase == .active)
                }
        }
    }

    @ViewBuilder
    private var normalContent: some View {
        let arguments = ProcessInfo.processInfo.arguments
        if ["--demo-node-detail", "--demo-tcpquality", "--demo-ip-quality"].contains(where: arguments.contains) {
            NavigationStack {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        MessageBanner(text: "演示模式 · 以下为示例节点的网络详情。", symbol: "sparkles", color: MonitorStyle.violet)
                        if let node = store.nodes.first {
                            NodeNetworkView(node: node, showIPQuality: arguments.contains("--demo-ip-quality"))
                        }
                    }.padding(16).frame(maxWidth: 680).frame(maxWidth: .infinity)
                }
                .background(MonitorStyle.background)
                .navigationTitle("网络详情 · 演示")
                .navigationBarTitleDisplayMode(.inline)
            }
        } else if ProcessInfo.processInfo.arguments.contains("--demo-route-report") {
            NavigationStack {
                RouteReportView(job: DemoData.routeReportJob(), nodeName: "HHost.LA.China-Optimized")
            }
        } else {
            DashboardView()
        }
    }
}

#if DEBUG
enum DemoLifecycleTest {
    static let enabled: Bool = {
        let arguments = ProcessInfo.processInfo.arguments
        return arguments.contains("--demo-live") && arguments.contains("--demo-lifecycle")
    }()
}

/// Distinguishes a real return from Home from a relaunch without relying on XCTest's cached app state.
@MainActor
private final class DemoLifecycleObserver: ObservableObject {
    static let processNonce = UUID().uuidString
    @Published private(set) var foregroundCount = 0
    @Published private(set) var backgroundCount = 0
    private var subscriptions = Set<AnyCancellable>()

    init() {
        let center = NotificationCenter.default
        center.publisher(for: UIApplication.willEnterForegroundNotification)
            .sink { [weak self] _ in self?.foregroundCount += 1 }
            .store(in: &subscriptions)
        center.publisher(for: UIApplication.didEnterBackgroundNotification)
            .sink { [weak self] _ in self?.backgroundCount += 1 }
            .store(in: &subscriptions)
    }
}

@MainActor
private struct DemoLifecycleBadge: View {
    @StateObject private var lifecycle = DemoLifecycleObserver()
    let active: Bool
    let tick: Int

    var body: some View {
        let state = "\(DemoLifecycleObserver.processNonce)|\(lifecycle.foregroundCount)|\(lifecycle.backgroundCount)|\(active ? 1 : 0)|\(tick)"
        Text("Lifecycle")
            .font(.caption2)
            .padding(3)
            .foregroundStyle(.clear)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Lifecycle")
            .accessibilityIdentifier("demo-lifecycle")
            .accessibilityValue(Text(verbatim: state))
            .allowsHitTesting(false)
    }
}

/// CI opens an existing public report. It never enqueues a measurement or uploads results.
enum OfficialReportPreview {
    static func isRequested(_ arguments: [String]) -> Bool {
        arguments.contains("--official-report-preview")
    }

    static func job(environment: [String: String]) -> RouteJob? {
        guard let url = OfficialNodeQualityReport.resolve(environment["NODEQUALITY_REPORT_URL"]) else { return nil }
        return RouteJob(id: "official-report-preview", uuid: "official-report-preview", direction: "nodequality",
                        status: "succeeded", officialReportUrl: url.absoluteString)
    }
}
#endif
