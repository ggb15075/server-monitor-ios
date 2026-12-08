import SwiftUI
import WebKit

@MainActor
struct RouteReportView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.dismiss) private var dismiss
    let job: RouteJob
    let nodeName: String
    @State private var html: String?
    @State private var error: String?
    @State private var loading = false

    var body: some View {
        Group {
            if let html {
                RouteReportWebView(html: html)
                    .ignoresSafeArea(.container, edges: .bottom)
            } else if loading {
                VStack(spacing: 12) {
                    ProgressView()
                    Text("正在读取检测报告…").font(.subheadline).foregroundColor(.secondary)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(spacing: 12) {
                    Image(systemName: "doc.text.magnifyingglass").font(.system(size: 35, weight: .light)).foregroundColor(.secondary)
                    Text(error ?? "暂无完整检测报告").font(.headline).multilineTextAlignment(.center)
                    Text("请刷新线路状态后重试。\n报告只在面板授权的有效期内可读取。")
                        .font(.subheadline).foregroundColor(.secondary).multilineTextAlignment(.center)
                    Button("重新读取") { Task { await load() } }
                        .buttonStyle(.borderedProminent).tint(MonitorStyle.mint)
                }.padding(24).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(MonitorStyle.background)
        .navigationTitle("完整检测报告")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .navigationBarLeading) {
                Button("完成") { dismiss() }
            }
            ToolbarItem(placement: .principal) {
                VStack(spacing: 1) {
                    Text("完整检测报告").font(.headline)
                    Text(nodeName).font(.system(size: 9)).foregroundColor(.secondary).lineLimit(1)
                }
            }
            ToolbarItem(placement: .navigationBarTrailing) {
                Button { Task { await load() } } label: { Image(systemName: "arrow.clockwise") }
                    .accessibilityLabel("重新读取报告")
                    .disabled(loading)
            }
        }
        .task(id: "\(job.id)-\(job.reportDataUrl ?? "")") { await load() }
        .onChange(of: store.connectionID) { _ in dismiss() }
    }

    private func load() async {
        guard !loading else { return }
        loading = true
        let connection = store.connectionID
        defer { loading = false }
        do {
            guard job.hasFullReport else { throw MonitorError.http(404) }
            let current: RouteJob
            if job.isReportExpired() { current = try await refreshedJob() }
            else { current = job }
            let document: RouteReportDocument
            do {
                document = try await store.fetchRouteReport(job: current)
            } catch MonitorError.http(410) {
                // A status refresh grants a new short-lived link for retained
                // reports; revoked or deleted reports are never resurrected.
                let renewed = try await refreshedJob()
                document = try await store.fetchRouteReport(job: renewed)
            }
            try Task.checkCancellation()
            guard connection == store.connectionID else { return }
            html = document.html
            error = nil
        } catch is CancellationError {
            return
        } catch let known as MonitorError {
            guard !Task.isCancelled, connection == store.connectionID else { return }
            html = nil
            switch known {
            case .unauthorized: error = "面板拒绝读取报告，请重新连接面板。"
            case .http(404): error = "这条任务没有可读取的完整报告。"
            case .http(410): error = "报告已过期或已被撤销，请重新检测。"
            default: error = "报告暂时无法读取，请稍后重试。"
            }
        } catch {
            guard !Task.isCancelled, connection == store.connectionID else { return }
            html = nil
            self.error = "报告暂时无法读取，请稍后重试。"
        }
    }

    private func refreshedJob() async throws -> RouteJob {
        let status = try await store.fetchRouteStatus(nodeID: job.uuid)
        guard let refreshed = status.completeReport(nodeID: job.uuid), refreshed.id == job.id else { throw MonitorError.http(410) }
        return refreshed
    }
}

private struct RouteReportWebView: UIViewRepresentable {
    let html: String

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = false
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        configuration.websiteDataStore = .nonPersistent()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.allowsLinkPreview = false
        view.allowsBackForwardNavigationGestures = false
        view.scrollView.alwaysBounceVertical = true
        view.backgroundColor = .systemGroupedBackground
        let secured = Self.secureHTML(html)
        context.coordinator.lastHTML = secured
        view.loadHTMLString(secured, baseURL: nil)
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {
        let secured = Self.secureHTML(html)
        guard context.coordinator.lastHTML != secured else { return }
        context.coordinator.lastHTML = secured
        view.loadHTMLString(secured, baseURL: nil)
    }

    private static func secureHTML(_ html: String) -> String {
        let policy = #"<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; script-src 'none'; connect-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'">"#
        if let head = html.range(of: "<head", options: [.caseInsensitive]) {
            guard let end = html.range(of: ">", range: head.upperBound..<html.endIndex) else { return policy + html }
            return String(html[..<end.upperBound]) + policy + String(html[end.upperBound...])
        }
        return policy + html
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var lastHTML: String?

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            // Reports are self-contained HTML. Prevent links or redirects from
            // turning this read-only surface into an arbitrary browser.
            let url = navigationAction.request.url
            let inlineDocument = url == nil || (url?.scheme == "about" && url?.absoluteString == "about:blank")
            decisionHandler(navigationAction.navigationType == .other && inlineDocument ? .allow : .cancel)
        }
    }
}
