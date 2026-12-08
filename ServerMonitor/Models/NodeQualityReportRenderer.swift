import Foundation
import CoreFoundation

/// Render the complete saved NodeQuality JSON without a reduced measurement model.
/// Every module, unknown field and original log remains available in the document.
enum NodeQualityReportRenderer {
    static let maximumResponseBytes = 32 * 1024 * 1024

    static func document(data: Data, job: RouteJob) throws -> RouteReportDocument {
        guard job.hasFullReport, !data.isEmpty, data.count <= maximumResponseBytes,
              let original = String(data: data, encoding: .utf8),
              let envelope = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              envelope["status"] as? String == "success",
              let document = envelope["report"] as? [String: Any],
              schemaOne(document["schema"]), document["kind"] as? String == "nodequality",
              let metadata = document["job"] as? [String: Any],
              metadata["id"] as? String == job.id, metadata["direction"] as? String == "nodequality",
              let node = document["node"] as? [String: Any], node["uuid"] as? String == job.uuid,
              let report = document["report"] as? [String: Any],
              schemaOne(report["schema"]), report["kind"] as? String == "nodequality",
              let modules = report["modules"] as? [String: Any],
              let logs = report["logs"] as? [String: Any]
        else { throw MonitorError.invalidResponse }
        if let identifier = metadata["uuid"] as? String, identifier != job.uuid {
            throw MonitorError.invalidResponse
        }

        var sections = ""
        if report["demo"] as? Bool == true {
            sections += "<p class=\"demo\">演示数据 · 四模块界面示例，不代表真实检测结果。</p>"
        }
        let nodeName = node["name"] as? String ?? node["hostname"] as? String ?? job.uuid
        let moduleStatus = report["module_status"] as? [String: Any] ?? [:]
        for filename in moduleOrder(modules) {
            sections += "<section class=\"module\"><h2>" + escape(moduleTitle(filename)) + "</h2><p class=\"muted\">" + escape(filename) + "</p>"
            if let status = moduleStatus[filename] { sections += render(status) }
            if let value = modules[filename], !(value is NSNull) {
                sections += render(value)
            } else {
                sections += "<p class=\"muted\">原报告未提供有效模块 JSON；请按原始状态和日志判断。</p>"
            }
            sections += "</section>"
        }
        if modules.isEmpty { sections += "<section><h2>模块结果</h2><p>原报告没有模块结果。</p></section>" }

        let remaining = report.filter { !["modules", "logs"].contains($0.key) }
        sections += "<section><details><summary>检测信息</summary>" + render(node) + render(metadata) + "</details></section>"
        sections += "<section><h2>报告原始信息</h2>" + render(remaining) + "</section>"
        sections += "<section><h2>原始日志</h2>"
        if logs.isEmpty { sections += "<p class=\"muted\">原报告没有日志文件。</p>" }
        for filename in logs.keys.sorted() {
            sections += "<details><summary>" + escape(filename) + "</summary>"
            if let text = logs[filename] as? String { sections += "<pre>" + escape(text) + "</pre>" }
            else if let value = logs[filename] { sections += render(value) }
            sections += "</details>"
        }
        sections += "</section>"
        let documentExtras = document.filter { !["node", "job", "report"].contains($0.key) }
        let envelopeExtras = envelope.filter { !["status", "report"].contains($0.key) }
        sections += "<section><h2>附加原始字段</h2>" + render(documentExtras) + render(envelopeExtras) + "</section>"
        sections += "<section><details><summary>原始 JSON · 全部字段</summary><pre>" + escape(original) + "</pre></details></section>"
        let html = """
        <!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><style>
        :root{color-scheme:light dark;--bg:#f2f2f7;--card:#fff;--text:#1c1c1e;--muted:#68686f;--line:#e6e6eb;--soft:#f7f7fa}
        @media(prefers-color-scheme:dark){:root{--bg:#111115;--card:#1d1d23;--text:#f2f2f7;--muted:#adadb7;--line:#36363e;--soft:#25252d}}
        *{box-sizing:border-box}html,body{margin:0;max-width:100%;background:var(--bg);color:var(--text);font:14px -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;line-height:1.55}
        main{max-width:900px;margin:auto;padding:16px 12px 32px;min-width:0}h1{font-size:25px;line-height:1.3;margin:4px 0 8px}h2{font-size:17px;margin:0 0 12px}h3{font-size:12px;color:var(--muted);font-weight:500;margin:0 0 4px}p{margin:8px 0}h1,h2,h3,p,summary,.value{overflow-wrap:anywhere;word-break:break-word}
        section{min-width:0;max-width:100%;background:var(--card);border-radius:14px;padding:14px;margin:12px 0}.field{min-width:0;border-top:1px solid var(--line);padding:9px 0}.field:first-child{border-top:0}.field .field{margin-left:8px;padding-left:8px;border-left:2px solid var(--line)}.value{white-space:pre-wrap}.muted,.eyebrow{color:var(--muted);font-size:12px}.demo{padding:12px;border-radius:10px;color:#8350c8;background:#8350c817}
        .table-scroll{max-width:100%;min-width:0;overflow-x:auto;-webkit-overflow-scrolling:touch;border:1px solid var(--line);border-radius:8px;margin:8px 0}table{border-collapse:collapse;min-width:100%;font-size:12px}th,td{text-align:left;vertical-align:top;border-bottom:1px solid var(--line);padding:9px;min-width:110px;max-width:280px;overflow-wrap:anywhere;word-break:break-word}th{background:var(--soft);font-weight:600}td .field{margin-left:0;padding-left:0}ol{padding-left:24px;margin:8px 0}li{padding:5px 0;overflow-wrap:anywhere}summary{cursor:pointer;padding:8px 0;font-weight:600}details{min-width:0;max-width:100%;border-top:1px solid var(--line)}pre{max-width:100%;margin:8px 0;padding:10px;border-radius:8px;background:var(--soft);white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word;font:11px/1.55 ui-monospace,Menlo,monospace}
        </style></head><body><main><div class="eyebrow">NodeQuality · 完整原始结果</div><h1>完整检测报告</h1><p class="muted">\(escape(nodeName))</p>\(sections)</main></body></html>
        """
        return RouteReportDocument(html: html, rawJSON: data)
    }

    private static func moduleOrder(_ modules: [String: Any]) -> [String] {
        let known = ["hardware_quality.json", "ip_quality.json", "net_quality.json", "backroute_trace.json"]
        return known.filter { modules[$0] != nil } + modules.keys.filter { !known.contains($0) }.sorted()
    }

    private static func moduleTitle(_ filename: String) -> String {
        let titles = ["hardware_quality.json": "硬件质量", "ip_quality.json": "IP 质量",
                      "net_quality.json": "网络质量", "backroute_trace.json": "回程路由"]
        return titles[filename] ?? filename
    }

    private static func render(_ value: Any) -> String {
        if let object = value as? [String: Any] {
            if object.isEmpty { return "<span class=\"muted\">{}</span>" }
            return object.keys.sorted().map { key in
                "<div class=\"field\"><h3>" + escape(key) + "</h3>" + render(object[key]!) + "</div>"
            }.joined()
        }
        if let array = value as? [Any] {
            if array.isEmpty { return "<span class=\"muted\">[]</span>" }
            let rows = array.compactMap { $0 as? [String: Any] }
            if rows.count == array.count {
                let columns = Array(Set(rows.flatMap { $0.keys })).sorted()
                if !columns.isEmpty {
                    let header = columns.map { "<th>" + escape($0) + "</th>" }.joined()
                    var body = ""
                    for row in rows {
                        body += "<tr>"
                        for key in columns {
                            let content: String
                            if let value = row[key] { content = render(value) }
                            else { content = "<span class=\"muted\">—</span>" }
                            body += "<td>" + content + "</td>"
                        }
                        body += "</tr>"
                    }
                    return "<div class=\"table-scroll\"><table><thead><tr>" + header + "</tr></thead><tbody>" + body + "</tbody></table></div>"
                }
            }
            return "<ol>" + array.map { "<li>" + render($0) + "</li>" }.joined() + "</ol>"
        }
        if let text = value as? String { return "<span class=\"value\">" + escape(text) + "</span>" }
        let encoded = (try? JSONSerialization.data(withJSONObject: value, options: [.fragmentsAllowed, .sortedKeys]))
            .flatMap { String(data: $0, encoding: .utf8) } ?? "null"
        return "<span class=\"value\">" + escape(encoded) + "</span>"
    }

    private static func escape(_ text: String) -> String {
        text.replacingOccurrences(of: "&", with: "&amp;")
            .replacingOccurrences(of: "<", with: "&lt;")
            .replacingOccurrences(of: ">", with: "&gt;")
            .replacingOccurrences(of: "\"", with: "&quot;")
            .replacingOccurrences(of: "'", with: "&#39;")
    }

    private static func schemaOne(_ value: Any?) -> Bool {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else { return false }
        return number.doubleValue == 1
    }
}
