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
        let view = OrientationAwareReportWebView(frame: .zero, configuration: configuration)
        let coordinator = context.coordinator
        view.viewportDidChange = { [weak view, weak coordinator] size in
            guard let view else { return }
            coordinator?.viewportChanged(view, size: size)
        }
        view.navigationDelegate = coordinator
        view.allowsBackForwardNavigationGestures = true
#if DEBUG
        coordinator.enableDiagnosticsIfRequested(for: view)
#endif
        view.load(URLRequest(url: url))
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {
        context.coordinator.viewportChanged(view, size: view.bounds.size)
    }

    /// WKWebView reports bounds after rotation and split-view resizing.
    private final class OrientationAwareReportWebView: WKWebView {
        var viewportDidChange: ((CGSize) -> Void)?
        private var lastReportedSize = CGSize.zero

        override func layoutSubviews() {
            super.layoutSubviews()
            guard bounds.size != lastReportedSize else { return }
            lastReportedSize = bounds.size
            viewportDidChange?(bounds.size)
        }
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        private var loading: Binding<Bool>
        private var failed: Binding<Bool>
        private var pageLoaded = false
        private var lastViewportSize = CGSize.zero
        private var lastAppliedSize = CGSize.zero
        private var scaleRequest = 0
        private var measuredContentWidth: CGFloat = 0

#if DEBUG
        private var diagnosticTimer: Timer?
        private weak var diagnosticLabel: UILabel?
        private var diagnosticEvents: [[String: Any]] = []
        private var lastDiagnosticSignature = ""
        deinit { diagnosticTimer?.invalidate() }
#endif

        init(loading: Binding<Bool>, failed: Binding<Bool>) { self.loading = loading; self.failed = failed }
        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            invalidateMeasurement()
            loading.wrappedValue = true
            failed.wrappedValue = false
            webView.pageZoom = 1
        }
        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            loading.wrappedValue = false
            pageLoaded = true
            lastAppliedSize = .zero
            applyPageScale(to: webView, size: webView.bounds.size)
        }
        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { finish(error) }
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) { finish(error) }
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
            invalidateMeasurement()
            loading.wrappedValue = false; failed.wrappedValue = true
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            if navigationResponse.isForMainFrame,
               let response = navigationResponse.response as? HTTPURLResponse, response.statusCode >= 400 {
                invalidateMeasurement()
                loading.wrappedValue = false; failed.wrappedValue = true
                decisionHandler(.cancel); return
            }
            decisionHandler(.allow)
        }

        private func finish(_ error: Error) {
            guard (error as? URLError)?.code != .cancelled else { return }
            invalidateMeasurement()
            loading.wrappedValue = false; failed.wrappedValue = true
        }

        private func invalidateMeasurement() {
            pageLoaded = false
            lastAppliedSize = .zero
            measuredContentWidth = 0
            scaleRequest += 1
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

        func viewportChanged(_ webView: WKWebView, size: CGSize) {
            guard size.width > 0, size.height > 0, size != lastViewportSize else { return }
            lastViewportSize = size
            guard pageLoaded else { return }
            applyPageScale(to: webView, size: size)
        }

        private func applyPageScale(to webView: WKWebView, size: CGSize) {
            guard size.width > 0, size.height > 0, size != lastAppliedSize else { return }
            lastAppliedSize = size
            scaleRequest += 1
            let request = scaleRequest

            // Restore native scale immediately on rotation. Read-only retries also
            // cover the report canvas arriving after the SPA's navigation finishes.
            webView.pageZoom = 1
            measurePage(in: webView, size: size, request: request, attempt: 0)
        }

        private static let measurementScript = """
        (() => {
            const wrapper = document.getElementById('viewport-wrapper');
            const wrapperWidth = wrapper ? Math.max(wrapper.scrollWidth, wrapper.offsetWidth) : 0;
            return {
                // The explicit canvas stays in CSS pixels across pageZoom changes.
                // A zoomed layout viewport must not inflate a later retry's width.
                width: wrapperWidth || Math.max(document.documentElement.scrollWidth,
                    document.body?.scrollWidth || 0, document.documentElement.clientWidth),
                wrapperWidth: wrapperWidth,
                wrapperRectWidth: wrapper?.getBoundingClientRect().width || 0,
                wrapperScrollLeft: wrapper?.scrollLeft || 0,
                wrapperParentScrollLeft: wrapper?.parentElement?.scrollLeft || 0,
                wrapperParentScrollWidth: wrapper?.parentElement?.scrollWidth || 0,
                wrapperParentClientWidth: wrapper?.parentElement?.clientWidth || 0,
                textLength: document.body?.innerText.length || 0,
                readyState: document.readyState,
                innerWidth: window.innerWidth,
                visualViewportWidth: window.visualViewport?.width || 0,
                visualViewportScale: window.visualViewport?.scale || 1
            };
        })()
        """

        private func measurePage(in webView: WKWebView, size: CGSize, request: Int, attempt: Int) {
            webView.evaluateJavaScript(Self.measurementScript) { [weak self, weak webView] value, _ in
                guard let self, let webView, self.pageLoaded, self.scaleRequest == request else { return }
                let result = value as? [String: Any] ?? [:]
                let contentWidth = (result["width"] as? NSNumber)?.doubleValue ?? Double(size.width)
                let wrapperWidth = (result["wrapperWidth"] as? NSNumber)?.doubleValue ?? 0
                let textLength = (result["textLength"] as? NSNumber)?.intValue ?? 0
                self.measuredContentWidth = CGFloat(contentWidth)
                webView.pageZoom = OfficialReportPageScale.factor(
                    contentWidth: self.measuredContentWidth, viewportSize: size
                )
                guard (wrapperWidth <= 0 || textLength < 100), attempt < 360 else { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self, weak webView] in
                    guard let self, let webView, self.pageLoaded, self.scaleRequest == request else { return }
                    self.measurePage(in: webView, size: size, request: request, attempt: attempt + 1)
                }
            }
        }

#if DEBUG
        /// Preview-only telemetry reads the real WKWebView; it never changes the
        /// official DOM or participates in a release build.
        func enableDiagnosticsIfRequested(for webView: WKWebView) {
            let process = ProcessInfo.processInfo
            guard OfficialReportPreview.isRequested(process.arguments),
                  process.environment["NODEQUALITY_REPORT_DIAGNOSTICS"] == "1" else { return }
            webView.accessibilityIdentifier = "official-report-webview"
            let label = UILabel(frame: CGRect(x: 0, y: 0, width: 1, height: 1))
            label.isAccessibilityElement = true
            label.accessibilityIdentifier = "official-report-scale-observation"
            label.accessibilityLabel = "Official report scale observation"
            // No text or background is drawn; keep the element accessible to XCTest.
            label.alpha = 1
            label.isUserInteractionEnabled = false
            webView.addSubview(label)
            diagnosticLabel = label
            diagnosticTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self, weak webView] timer in
                guard let self, let webView else { timer.invalidate(); return }
                self.recordDiagnostics(from: webView)
            }
        }

        private func recordDiagnostics(from webView: WKWebView) {
            let request = scaleRequest
            let diagnosticScript = """
            (() => {
                const result = \(Self.measurementScript);
                let offset = Math.max(window.scrollX, document.documentElement.scrollLeft, document.body?.scrollLeft || 0);
                let extent = Math.max(document.documentElement.scrollWidth - document.documentElement.clientWidth,
                    (document.body?.scrollWidth || 0) - (document.body?.clientWidth || 0));
                for (const element of document.querySelectorAll('*')) {
                    offset = Math.max(offset, element.scrollLeft);
                    if (element.scrollWidth > element.clientWidth && /auto|scroll/.test(getComputedStyle(element).overflowX)) {
                        extent = Math.max(extent, element.scrollWidth - element.clientWidth);
                    }
                }
                result.horizontalScrollOffset = offset;
                result.horizontalScrollExtent = extent;
                return result;
            })()
            """
            webView.evaluateJavaScript(diagnosticScript) { [weak self, weak webView] value, _ in
                guard let self, let webView, self.scaleRequest == request else { return }
                let result = value as? [String: Any] ?? [:]
                let size = webView.bounds.size
                let wrapperWidth = (result["wrapperWidth"] as? NSNumber)?.doubleValue ?? 0
                let wrapperRectWidth = (result["wrapperRectWidth"] as? NSNumber)?.doubleValue ?? 0
                let textLength = (result["textLength"] as? NSNumber)?.intValue ?? 0
                let expected = OfficialReportPageScale.factor(contentWidth: self.measuredContentWidth, viewportSize: size)
                let orientation = size.width < size.height ? "portrait" : "landscape"
                let ready = self.pageLoaded && self.measuredContentWidth > 0 && wrapperWidth > 0 && textLength >= 100
                    && Double(self.measuredContentWidth) + 0.5 >= wrapperWidth
                    && abs(webView.pageZoom - expected) < 0.001
                    && size == self.lastAppliedSize
                var sample: [String: Any] = [
                    "url": webView.url?.absoluteString ?? "",
                    "viewport_width": Double(size.width), "viewport_height": Double(size.height),
                    "content_css_width": Double(self.measuredContentWidth),
                    "wrapper_width": wrapperWidth, "wrapper_rect_width": wrapperRectWidth,
                    "wrapper_scroll_left": (result["wrapperScrollLeft"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_scroll_left": (result["wrapperParentScrollLeft"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_scroll_width": (result["wrapperParentScrollWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_client_width": (result["wrapperParentClientWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_projected_width": wrapperRectWidth * Double(webView.pageZoom * webView.scrollView.zoomScale),
                    "page_zoom": Double(webView.pageZoom), "scroll_zoom_scale": Double(webView.scrollView.zoomScale),
                    "scroll_content_width": Double(webView.scrollView.contentSize.width),
                    "scroll_content_height": Double(webView.scrollView.contentSize.height),
                    "scroll_offset_x": Double(webView.scrollView.contentOffset.x),
                    "scroll_offset_y": Double(webView.scrollView.contentOffset.y),
                    "horizontal_scroll_offset": max(Double(webView.scrollView.contentOffset.x),
                        (result["horizontalScrollOffset"] as? NSNumber)?.doubleValue ?? 0),
                    "horizontal_scroll_extent": max(Double(webView.scrollView.contentSize.width - size.width),
                        (result["horizontalScrollExtent"] as? NSNumber)?.doubleValue ?? 0),
                    "orientation": orientation, "ready": ready, "measurement_sequence": request,
                    "document_ready_state": result["readyState"] as? String ?? "",
                    "report_text_length": textLength,
                    "inner_width": (result["innerWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "visual_viewport_width": (result["visualViewportWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "visual_viewport_scale": (result["visualViewportScale"] as? NSNumber)?.doubleValue ?? 1
                ]
                guard let signatureData = try? JSONSerialization.data(withJSONObject: sample, options: [.sortedKeys]),
                      let signature = String(data: signatureData, encoding: .utf8),
                      signature != self.lastDiagnosticSignature else { return }
                self.lastDiagnosticSignature = signature
                sample["measured_at"] = ISO8601DateFormatter().string(from: Date())
                self.diagnosticEvents.append(sample)
                let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
                if let data = try? JSONSerialization.data(withJSONObject: sample, options: [.prettyPrinted, .sortedKeys]) {
                    self.diagnosticLabel?.accessibilityValue = String(data: data, encoding: .utf8)
                    try? data.write(to: documents.appendingPathComponent("OfficialReportScale-\(orientation).json"), options: .atomic)
                }
                if let data = try? JSONSerialization.data(withJSONObject: self.diagnosticEvents, options: [.prettyPrinted, .sortedKeys]) {
                    try? data.write(to: documents.appendingPathComponent("OfficialReportScale-events.json"), options: .atomic)
                }
            }
        }
#endif
    }
}

/// Fit the official page to the available width in portrait. Landscape restores
/// the page's original one-to-one scale so wide report rows remain legible.
enum OfficialReportPageScale {
    static func factor(contentWidth: CGFloat, viewportSize: CGSize) -> CGFloat {
        guard viewportSize.width.isFinite, viewportSize.height.isFinite,
              viewportSize.width > 0, viewportSize.height > 0,
              contentWidth.isFinite, contentWidth > 0 else { return 1 }
        guard viewportSize.width < viewportSize.height else { return 1 }
        return min(1, viewportSize.width / contentWidth)
    }
}
