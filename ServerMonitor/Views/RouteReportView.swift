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

/// Loads the official page unchanged, with a presentation-only viewport rule.
/// No panel token, report HTML or shared cookies are supplied to the website.
private struct OfficialReportWebView: UIViewRepresentable {
    let url: URL
    @Binding var loading: Bool
    @Binding var failed: Bool

    func makeCoordinator() -> Coordinator { Coordinator(loading: $loading, failed: $failed) }

    func makeUIView(context: Context) -> ReportViewportView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        // The official desktop scroller uses 70% of its viewport. Giving that
        // scroller the available width prevents a second, independent crop.
        // All original report nodes, terminal rendering and scripts are retained.
        let presentation = """
        (() => {
            const style = document.createElement('style');
            style.textContent = '#terminal-container { width: calc(100% - 40px) !important; max-width: none !important; margin-left: 20px !important; margin-right: 20px !important; padding: 0 !important; box-sizing: border-box !important; }';
            document.documentElement.appendChild(style);
        })();
        """
        configuration.userContentController.addUserScript(WKUserScript(
            source: presentation, injectionTime: .atDocumentStart, forMainFrameOnly: true
        ))
        let host = ReportViewportView(configuration: configuration)
        let coordinator = context.coordinator
        host.viewportDidChange = { [weak host, weak coordinator] size in
            guard let host else { return }
            coordinator?.viewportChanged(host, size: size)
        }
        host.webView.navigationDelegate = coordinator
        host.webView.allowsBackForwardNavigationGestures = true
#if DEBUG
        coordinator.enableDiagnosticsIfRequested(for: host)
#endif
        host.webView.load(URLRequest(url: url))
        return host
    }

    func updateUIView(_ host: ReportViewportView, context: Context) {
        context.coordinator.viewportChanged(host, size: host.bounds.size)
    }

    /// The WebView lays out at report width before UIKit scales its rendered view.
    /// WKWebView.pageZoom would also shrink the website's own overflow viewport,
    /// which leaves a narrow clipped strip rather than fitting the report.
    final class ReportViewportView: UIView {
        let webView: WKWebView
        var viewportDidChange: ((CGSize) -> Void)?
        private var lastReportedSize = CGSize.zero
        private(set) var contentWidth: CGFloat = 0
        private(set) var contentScale: CGFloat = 1

        init(configuration: WKWebViewConfiguration) {
            webView = WKWebView(frame: .zero, configuration: configuration)
            super.init(frame: .zero)
            clipsToBounds = true
            addSubview(webView)
        }

        required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

        func setContentWidth(_ width: CGFloat) {
            guard abs(contentWidth - width) > 0.5 else { return }
            contentWidth = width
            setNeedsLayout()
            layoutIfNeeded()
        }

        override func layoutSubviews() {
            super.layoutSubviews()
            let size = bounds.size
            guard size.width > 0, size.height > 0 else { return }
            let scale = OfficialReportPageScale.factor(contentWidth: contentWidth, viewportSize: size)
            let layoutWidth = size.width / scale
            contentScale = scale
            webView.transform = .identity
            webView.bounds = CGRect(x: 0, y: 0, width: layoutWidth, height: size.height / scale)
            webView.center = CGPoint(x: bounds.midX, y: bounds.midY)
            webView.transform = CGAffineTransform(scaleX: scale, y: scale)
            guard size != lastReportedSize else { return }
            lastReportedSize = size
            viewportDidChange?(size)
        }
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        private var loading: Binding<Bool>
        private var failed: Binding<Bool>
        private weak var host: ReportViewportView?
        private var pageLoaded = false
        private var lastViewportSize = CGSize.zero
        private var lastAppliedSize = CGSize.zero
        private var scaleRequest = 0
        private var measuredContentWidth: CGFloat = 0
        private var stableSampleCount = 0
        private var lastGeometrySignature = ""
        private var measurementReady = false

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
            pageLoaded = true
            lastAppliedSize = .zero
            guard let host else { return }
            applyPageScale(to: host, size: host.bounds.size)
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
            measurementReady = false
            stableSampleCount = 0
            lastGeometrySignature = ""
            host?.setContentWidth(0)
            scaleRequest += 1
        }
        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            if navigationAction.targetFrame?.isMainFrame == false { decisionHandler(.allow); return }
            guard let url = navigationAction.request.url,
                  let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
                  parts.scheme?.lowercased() == "https", parts.host?.lowercased() == "nodequality.com",
                  parts.user == nil, parts.password == nil, parts.port == nil else {
                decisionHandler(.cancel); return
            }
            decisionHandler(.allow)
        }
        func viewportChanged(_ host: ReportViewportView, size: CGSize) {
            self.host = host
            guard size.width > 0, size.height > 0, size != lastViewportSize else { return }
            lastViewportSize = size
            guard pageLoaded else { return }
            applyPageScale(to: host, size: size)
        }
        private func applyPageScale(to host: ReportViewportView, size: CGSize) {
            guard size.width > 0, size.height > 0, size != lastAppliedSize else { return }
            lastAppliedSize = size
            scaleRequest += 1
            measurementReady = false
            stableSampleCount = 0
            lastGeometrySignature = ""
            let request = scaleRequest
            if size.width < size.height {
                host.webView.evaluateJavaScript("document.getElementById('terminal-container')?.scrollTo(0, 0); window.scrollTo(0, 0);", completionHandler: nil)
            }
            measurePage(in: host, size: size, request: request, attempt: 0)
        }
        private static let measurementScript = """
        (() => {
            const wrapper = document.getElementById('viewport-wrapper');
            const wrapperWidth = wrapper ? Math.max(wrapper.scrollWidth, wrapper.offsetWidth) : 0;
            const parent = wrapper?.parentElement;
            return {
                width: wrapperWidth + 40,
                wrapperWidth: wrapperWidth,
                wrapperRectWidth: wrapper?.getBoundingClientRect().width || 0,
                wrapperScrollLeft: wrapper?.scrollLeft || 0,
                wrapperParentScrollLeft: parent?.scrollLeft || 0,
                wrapperParentScrollWidth: parent?.scrollWidth || 0,
                wrapperParentClientWidth: parent?.clientWidth || 0,
                textLength: document.body?.innerText.length || 0,
                readyState: document.readyState,
                fontsReady: !document.fonts || document.fonts.status === 'loaded',
                innerWidth: window.innerWidth,
                visualViewportWidth: window.visualViewport?.width || 0,
                visualViewportScale: window.visualViewport?.scale || 1
            };
        })()
        """
        private func measurePage(in host: ReportViewportView, size: CGSize, request: Int, attempt: Int) {
            let webView = host.webView
            webView.evaluateJavaScript(Self.measurementScript) { [weak self, weak host] value, _ in
                guard let self, let host, self.pageLoaded, self.scaleRequest == request else { return }
                let result = value as? [String: Any] ?? [:]
                let contentWidth = (result["width"] as? NSNumber)?.doubleValue ?? 0
                let wrapperWidth = (result["wrapperWidth"] as? NSNumber)?.doubleValue ?? 0
                let textLength = (result["textLength"] as? NSNumber)?.intValue ?? 0
                let complete = result["readyState"] as? String == "complete"
                    && result["fontsReady"] as? Bool == true && wrapperWidth >= 900 && textLength > 1000
                if complete {
                    self.measuredContentWidth = CGFloat(contentWidth)
                    host.setContentWidth(CGFloat(contentWidth))
                    let parentWidth = (result["wrapperParentClientWidth"] as? NSNumber)?.doubleValue ?? 0
                    let visualScale = (result["visualViewportScale"] as? NSNumber)?.doubleValue ?? 0
                    let innerWidth = (result["innerWidth"] as? NSNumber)?.doubleValue ?? 0
                    let fits = size.width >= size.height || parentWidth + 2 >= wrapperWidth
                    let nativeGeometry = abs(host.webView.frame.width - size.width) < 1
                        && abs(innerWidth - Double(host.webView.bounds.width)) < 2 && abs(visualScale - 1) < 0.01
                    let signature = "\(contentWidth)|\(textLength)|\(parentWidth)|\(innerWidth)"
                    self.stableSampleCount = fits && nativeGeometry && signature == self.lastGeometrySignature
                        ? self.stableSampleCount + 1 : 0
                    self.lastGeometrySignature = signature
                    if self.stableSampleCount >= 6 {
                        self.measurementReady = true
                        self.loading.wrappedValue = false
                        return
                    }
                }
                guard attempt < 360 else {
                    self.loading.wrappedValue = false; self.failed.wrappedValue = true
                    return
                }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self, weak host] in
                    guard let self, let host, self.pageLoaded, self.scaleRequest == request else { return }
                    self.measurePage(in: host, size: size, request: request, attempt: attempt + 1)
                }
            }
        }
#if DEBUG
        /// Preview-only telemetry records actual UIKit and DOM geometry.
        func enableDiagnosticsIfRequested(for host: ReportViewportView) {
            let process = ProcessInfo.processInfo
            guard OfficialReportPreview.isRequested(process.arguments),
                  process.environment["NODEQUALITY_REPORT_DIAGNOSTICS"] == "1" else { return }
            let webView = host.webView
            webView.accessibilityIdentifier = "official-report-webview"
            let label = UILabel(frame: CGRect(x: 0, y: 0, width: 1, height: 1))
            label.isAccessibilityElement = true
            label.accessibilityIdentifier = "official-report-scale-observation"
            label.accessibilityLabel = "Official report scale observation"
            label.isUserInteractionEnabled = false
            host.addSubview(label)
            diagnosticLabel = label
            diagnosticTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self, weak host] timer in
                guard let self, let host else { timer.invalidate(); return }
                self.recordDiagnostics(from: host)
            }
        }
        private func recordDiagnostics(from host: ReportViewportView) {
            let request = scaleRequest
            let webView = host.webView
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
            webView.evaluateJavaScript(diagnosticScript) { [weak self, weak host] value, _ in
                guard let self, let host, self.scaleRequest == request else { return }
                let result = value as? [String: Any] ?? [:]
                let size = host.bounds.size
                let webView = host.webView
                let wrapperWidth = (result["wrapperWidth"] as? NSNumber)?.doubleValue ?? 0
                let wrapperRectWidth = (result["wrapperRectWidth"] as? NSNumber)?.doubleValue ?? 0
                let parentWidth = (result["wrapperParentClientWidth"] as? NSNumber)?.doubleValue ?? 0
                let textLength = (result["textLength"] as? NSNumber)?.intValue ?? 0
                let expected = OfficialReportPageScale.factor(contentWidth: self.measuredContentWidth, viewportSize: size)
                let orientation = size.width < size.height ? "portrait" : "landscape"
                let visualScale = (result["visualViewportScale"] as? NSNumber)?.doubleValue ?? 0
                let innerWidth = (result["innerWidth"] as? NSNumber)?.doubleValue ?? 0
                let ready = self.pageLoaded && self.measurementReady && textLength > 1000 && wrapperWidth >= 900
                    && abs(Double(self.measuredContentWidth) - wrapperWidth - 40) < 1
                    && abs(host.contentScale - expected) < 0.001 && abs(webView.pageZoom - 1) < 0.001
                    && abs(webView.frame.width - size.width) < 1 && abs(visualScale - 1) < 0.01
                    && abs(innerWidth - Double(webView.bounds.width)) < 2
                    && (orientation == "landscape" || parentWidth + 2 >= wrapperWidth)
                    && result["readyState"] as? String == "complete" && result["fontsReady"] as? Bool == true
                    && size == self.lastAppliedSize
                var sample: [String: Any] = [
                    "url": webView.url?.absoluteString ?? "",
                    "viewport_width": Double(size.width), "viewport_height": Double(size.height),
                    "content_css_width": Double(self.measuredContentWidth),
                    "content_scale": Double(host.contentScale), "scale_method": "native_view_transform",
                    "layout_viewport_width": Double(webView.bounds.width),
                    "native_frame_width": Double(webView.frame.width), "stable_sample_count": self.stableSampleCount,
                    "wrapper_width": wrapperWidth, "wrapper_rect_width": wrapperRectWidth,
                    "wrapper_scroll_left": (result["wrapperScrollLeft"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_scroll_left": (result["wrapperParentScrollLeft"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_scroll_width": (result["wrapperParentScrollWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "wrapper_parent_client_width": parentWidth,
                    "wrapper_projected_width": wrapperRectWidth * Double(host.contentScale),
                    "page_zoom": Double(webView.pageZoom), "scroll_zoom_scale": Double(webView.scrollView.zoomScale),
                    "scroll_content_width": Double(webView.scrollView.contentSize.width),
                    "scroll_content_height": Double(webView.scrollView.contentSize.height),
                    "scroll_offset_x": Double(webView.scrollView.contentOffset.x),
                    "scroll_offset_y": Double(webView.scrollView.contentOffset.y),
                    "horizontal_scroll_offset": max(Double(webView.scrollView.contentOffset.x),
                        (result["horizontalScrollOffset"] as? NSNumber)?.doubleValue ?? 0),
                    "horizontal_scroll_extent": max(Double(webView.scrollView.contentSize.width - webView.bounds.width),
                        (result["horizontalScrollExtent"] as? NSNumber)?.doubleValue ?? 0),
                    "orientation": orientation, "ready": ready, "measurement_sequence": request,
                    "document_ready_state": result["readyState"] as? String ?? "",
                    "report_text_length": textLength, "inner_width": innerWidth,
                    "visual_viewport_width": (result["visualViewportWidth"] as? NSNumber)?.doubleValue ?? 0,
                    "visual_viewport_scale": visualScale
                ]
                guard let data = try? JSONSerialization.data(withJSONObject: sample, options: [.sortedKeys]),
                      let signature = String(data: data, encoding: .utf8), signature != self.lastDiagnosticSignature else { return }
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

/// Fit the rendered native view in portrait; landscape retains one-to-one scale.
enum OfficialReportPageScale {
    static func factor(contentWidth: CGFloat, viewportSize: CGSize) -> CGFloat {
        guard viewportSize.width.isFinite, viewportSize.height.isFinite,
              viewportSize.width > 0, viewportSize.height > 0,
              contentWidth.isFinite, contentWidth > 0 else { return 1 }
        guard viewportSize.width < viewportSize.height else { return 1 }
        return min(1, viewportSize.width / contentWidth)
    }
}
