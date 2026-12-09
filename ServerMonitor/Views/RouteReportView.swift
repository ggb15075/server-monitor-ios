import SwiftUI
import WebKit

@MainActor
struct RouteReportView: View {
    @EnvironmentObject private var store: MonitorStore
    @Environment(\.dismiss) private var dismiss
    let job: RouteJob
    let nodeName: String
    @State private var reload = UUID()
    @State private var loading = true
    @State private var failed = false

    var body: some View {
        Group {
            if store.isDemo {
                message("演示模式", detail: "演示数据没有官方报告。\n真实检测完成后，这里将直接显示 NodeQuality 官方原始网页。")
            } else if job.hasFullReport, let url = job.officialReportURL {
                ZStack {
                    OfficialReportWebView(url: url, loading: $loading, failed: $failed)
                        .id(reload).ignoresSafeArea(.container, edges: .bottom)
                    if failed {
                        message("官方报告暂时无法打开", detail: "请检查网络连接后重试。")
                            .background(MonitorStyle.background)
                    } else if loading {
                        ProgressView("正在打开官方报告…")
                            .padding(16).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                    }
                }
            } else {
                message("暂无完整检测报告", detail: "这条任务尚未提供有效的 NodeQuality 官方报告地址。")
            }
        }
        .background(MonitorStyle.background)
        .navigationTitle("完整检测报告")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .navigationBarLeading) { Button("完成") { dismiss() } }
            ToolbarItem(placement: .principal) {
                VStack(spacing: 1) {
                    Text("完整检测报告").font(.headline)
                    Text(nodeName).font(.system(size: 9)).foregroundColor(.secondary).lineLimit(1)
                }
            }
            ToolbarItem(placement: .navigationBarTrailing) {
                Button { refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .accessibilityLabel("重新打开官方报告")
                    .disabled(store.isDemo || !job.hasFullReport)
            }
        }
        .onChange(of: store.connectionID) { _ in dismiss() }
    }

    private func refresh() { loading = true; failed = false; reload = UUID() }

    private func message(_ title: String, detail: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "doc.text.magnifyingglass").font(.system(size: 35, weight: .light)).foregroundColor(.secondary)
            Text(title).font(.headline)
            Text(detail).font(.subheadline).foregroundColor(.secondary).multilineTextAlignment(.center)
            if failed { Button("重试") { refresh() }.buttonStyle(.borderedProminent).tint(MonitorStyle.mint) }
        }.padding(24).frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// The original public website receives no panel token, injected HTML or shared cookies.
private struct OfficialReportWebView: UIViewRepresentable {
    let url: URL
    @Binding var loading: Bool
    @Binding var failed: Bool

    func makeCoordinator() -> Coordinator { Coordinator(loading: $loading, failed: $failed) }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        view.allowsBackForwardNavigationGestures = true
        view.load(URLRequest(url: url))
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate {
        private var loading: Binding<Bool>
        private var failed: Binding<Bool>
        init(loading: Binding<Bool>, failed: Binding<Bool>) { self.loading = loading; self.failed = failed }
        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { loading.wrappedValue = false }
        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { finish(error) }
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { finish(error) }
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            loading.wrappedValue = false; failed.wrappedValue = true
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            if navigationResponse.isForMainFrame,
               let response = navigationResponse.response as? HTTPURLResponse, response.statusCode >= 400 {
                loading.wrappedValue = false; failed.wrappedValue = true
                decisionHandler(.cancel); return
            }
            decisionHandler(.allow)
        }

        private func finish(_ error: Error) {
            guard (error as? URLError)?.code != .cancelled else { return }
            loading.wrappedValue = false; failed.wrappedValue = true
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            // Preserve the official page's normal scripts, CSS, images and subframes.
            if navigationAction.targetFrame?.isMainFrame == false { decisionHandler(.allow); return }
            guard let url = navigationAction.request.url,
                  let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  parts.scheme?.lowercased() == "https", parts.host?.lowercased() == "nodequality.com",
                  parts.user == nil, parts.password == nil, parts.port == nil else {
                decisionHandler(.cancel); return
            }
            decisionHandler(.allow)
        }
    }
}
