import SwiftUI

@main
@MainActor
struct ServerMonitorApp: App {
    @StateObject private var store: MonitorStore
    @Environment(\.scenePhase) private var scenePhase

    init() {
        let arguments = ProcessInfo.processInfo.arguments
        let demo = ["--demo", "--demo-node-detail", "--demo-cn2-evidence", "--demo-route-report"]
            .contains { arguments.contains($0) }
        // Establish the preview connection before report views observe it.
        _store = StateObject(wrappedValue: MonitorStore(demo: demo))
    }

    var body: some Scene {
        WindowGroup {
            Group {
                if ProcessInfo.processInfo.arguments.contains("--demo-cn2-evidence") {
                    NavigationStack {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 16) {
                                MessageBanner(text: "演示模式 · CN2 数据源标注与实测 ASN 并列示例。", symbol: "sparkles", color: MonitorStyle.violet)
                                RouteDirectionPanel(direction: .returnRoute, measurement: DemoData.cn2EvidenceMeasurement, detailed: true)
                            }.padding(16).frame(maxWidth: 680).frame(maxWidth: .infinity)
                        }
                        .background(MonitorStyle.background)
                        .navigationTitle("CN2 证据 · 演示")
                        .navigationBarTitleDisplayMode(.inline)
                    }
                } else if ProcessInfo.processInfo.arguments.contains("--demo-node-detail") {
                    NavigationStack {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 16) {
                                MessageBanner(text: "演示模式 · 以下为示例节点的网络详情。", symbol: "sparkles", color: MonitorStyle.violet)
                                if let node = store.nodes.first { NodeNetworkView(node: node) }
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
}
