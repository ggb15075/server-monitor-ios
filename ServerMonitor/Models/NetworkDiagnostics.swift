import Foundation

struct DiagnosticSchedule: Decodable, Equatable {
    var timezone: String?
    var dailyAt: String?
    var intervalSeconds: Int?
    var nextRunAt: String?
    var enabled: Bool?
}

struct RouteJob: Decodable, Equatable, Identifiable {
    var id: String
    var uuid: String
    var direction: String
    var status: String
    var trigger: String?
    var createdAt: String?
    var startedAt: String?
    var finishedAt: String?
    var error: String?
    var stage: String? = nil
    var progress: Int? = nil
    var heartbeatAt: String? = nil
    var hardDeadline: String? = nil
    var elapsedSeconds: Int? = nil
    var reportId: String? = nil
    var reportUrl: String? = nil
    var reportDataUrl: String? = nil
    var reportExpiresAt: String? = nil

    var isActive: Bool { status == "queued" || status == "running" }
    var hasReport: Bool { ["succeeded", "completed"].contains(status) && !(reportUrl?.isEmpty ?? true) }
    /// A route-only report is never presented as the complete NodeQuality result.
    var hasFullReport: Bool { direction == "nodequality" && hasReport && !(reportDataUrl?.isEmpty ?? true) }
    func isReportExpired(at date: Date = Date()) -> Bool {
        KomariDate.parse(reportExpiresAt).map { $0 <= date } ?? false
    }
    var directionTitle: String {
        direction == "forward" ? "去程" : direction == "return" ? "回程" : direction == "nodequality" ? "完整检测报告" : "线路"
    }
    var statusTitle: String { DiagnosticStatus.title(status) }
    var stageTitle: String? {
        switch stage {
        case "queued": return "等待领取"
        case "collecting": return "节点采集中"
        case "upload_pending": return "等待上传结果"
        case "completed": return "已完成"
        case "interrupted": return "执行中断"
        case "failed": return "检测失败"
        case "timed_out": return "已超时"
        default: return nil
        }
    }
    var progressTitle: String? {
        guard let progress, (0...100).contains(progress) else { return nil }
        return "\(progress)%"
    }
    var elapsedTitle: String? {
        guard let seconds = elapsedSeconds, seconds >= 0 else { return nil }
        return "已用 \(seconds / 60) 分 \(seconds % 60) 秒"
    }
}

struct RouteReportDocument: Equatable {
    var html: String
    /// Original response bytes, including every module and fields unknown to this app.
    var rawJSON: Data? = nil
}

/// A report is read through the authenticated panel client, never an arbitrary URL
/// returned by a node. The key is not given to WebKit, query strings or redirects.
enum RouteReportLink {
    static func resolveData(_ text: String?, reportURL: String?, panelURL: URL) -> URL? {
        guard let page = resolve(reportURL, panelURL: panelURL), let text, text.utf8.count <= 2_048,
              let supplied = URL(string: text, relativeTo: panelURL.appendingPathComponent(""))?.absoluteURL,
              supplied.absoluteString == page.appendingPathComponent("data").absoluteString else { return nil }
        return supplied
    }

    static func resolve(_ text: String?, panelURL: URL) -> URL? {
        guard let text, !text.isEmpty, text.utf8.count <= 2_048,
              let base = URLComponents(url: panelURL, resolvingAgainstBaseURL: false),
              let url = URL(string: text, relativeTo: panelURL.appendingPathComponent(""))?.absoluteURL,
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.scheme?.lowercased() == base.scheme?.lowercased(),
              parts.host?.lowercased() == base.host?.lowercased(),
              effectivePort(parts) == effectivePort(base),
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil else { return nil }
        let prefixes = [
            panelURL.appendingPathComponent("api/yunshao/routes/reports").path + "/",
            "/api/yunshao/routes/reports/"
        ]
        guard let prefix = prefixes.first(where: { parts.path.hasPrefix($0) }) else { return nil }
        let identifier = String(parts.path.dropFirst(prefix.count))
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
        guard (1...200).contains(identifier.utf8.count),
              identifier.unicodeScalars.allSatisfy({ allowed.contains($0) }),
              !parts.percentEncodedPath.contains("%") else { return nil }
        return url
    }

    private static func effectivePort(_ parts: URLComponents) -> Int? {
        parts.port ?? (parts.scheme?.lowercased() == "https" ? 443 : parts.scheme?.lowercased() == "http" ? 80 : nil)
    }
}

struct RouteStatusResponse: Decodable, Equatable {
    var status: String
    var canRun: Bool
    var jobs: [RouteJob]
    var schedule: DiagnosticSchedule?
    var workerLastSeen: String?
    var nodequalityAvailable: Bool? = nil
    var fullReport: RouteJob? = nil
    var fullReportJob: RouteJob? = nil

    func completeReport(nodeID: String) -> RouteJob? {
        guard let report = fullReport, report.uuid == nodeID, report.hasFullReport else { return nil }
        return report
    }
}

struct RouteRunResponse: Decodable {
    var status: String
    var jobs: [RouteJob]
}

struct IPQualityRunResponse: Decodable {
    var status: String
    var queued: Int
    var nativeQueued: Int?
}

struct QualityConfiguration: Decodable, Equatable {
    var proxycheck: Bool?
}

struct IPQualityResponse: Decodable, Equatable {
    var status: String
    var canRun: Bool
    var nodes: [String: IPQualityNode]
    var configured: QualityConfiguration?
    var schedule: DiagnosticSchedule?
}

struct IPQualityNode: Decodable, Equatable {
    var uuid: String
    var status: String
    var addresses: [IPQualityAddress]
    var checkedAt: String?
    var lastSuccessAt: String?
    var history: [IPQualityHistory]?
    var message: String?

    /// Native collection is independent; a disconnected worker must not disable central lookups.
    var isBusy: Bool { status == "queued" || status == "running" }
    var statusTitle: String { DiagnosticStatus.title(status) }
}

struct IPQualityHistory: Decodable, Equatable {
    var checkedAt: String?
    var ip: String?
    var message: String?
}

struct IPQualityAddress: Decodable, Equatable, Identifiable {
    var id: String { ip }
    var ip: String
    var version: Int
    var status: String?
    var checkedAt: String?
    var lastSuccessAt: String?
    var sources: [String: IPQualitySource]
}

struct IPQualitySource: Decodable, Equatable {
    var status: String?
    var source: String?
    var message: String?
    var checkedAt: String?
    var lastSuccessAt: String?
    var stale: Bool?
    var data: IPQualityData?

    var statusTitle: String { DiagnosticStatus.title(status ?? "unknown") }
    var hasData: Bool { data != nil && (status == "ok" || KomariDate.parse(lastSuccessAt) != nil) }

    func isStale(at date: Date = Date()) -> Bool {
        if stale == true { return true }
        guard let time = KomariDate.parse(lastSuccessAt) ?? KomariDate.parse(checkedAt) else { return false }
        return date.timeIntervalSince(time) > 90 * 60
    }
}

/// Decode each optional measurement separately. Malformed values stay unknown and
/// never turn into a zero score, a false flag, or a failed whole-panel response.
struct IPQualityData: Decodable, Equatable {
    var country: String?
    var countryCode: String?
    var region: String?
    var city: String?
    var asn: String?
    var isp: String?
    var organization: String?
    var prefix: String?
    var asns: [String]?
    var score: Double?
    var proxy: Bool?
    var vpn: Bool?
    var hosting: Bool?
    var residential: Bool?
    var broadcast: Bool?
    var type: String?
    var provider: String?
    var ip: String?

    enum CodingKeys: String, CodingKey {
        case country, countryCode, region, city, asn, isp, organization, prefix, asns
        case score, proxy, vpn, hosting, residential, broadcast, type, provider, ip
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func text(_ key: CodingKeys) -> String? {
            guard let value = try? c.decode(String.self, forKey: key) else { return nil }
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : String(trimmed.prefix(512))
        }
        country = text(.country); countryCode = text(.countryCode)
        region = text(.region); city = text(.city)
        asn = text(.asn).flatMap(RouteBackbone.normalizedASN)
        isp = text(.isp); organization = text(.organization); prefix = text(.prefix)
        asns = (try? c.decode([String].self, forKey: .asns))?.prefix(32).compactMap(RouteBackbone.normalizedASN)
        let rawScore = try? c.decode(Double.self, forKey: .score)
        score = rawScore.flatMap { $0.isFinite && (0...100).contains($0) ? $0 : nil }
        proxy = try? c.decode(Bool.self, forKey: .proxy)
        vpn = try? c.decode(Bool.self, forKey: .vpn)
        hosting = try? c.decode(Bool.self, forKey: .hosting)
        residential = try? c.decode(Bool.self, forKey: .residential)
        broadcast = try? c.decode(Bool.self, forKey: .broadcast)
        type = text(.type); provider = text(.provider); ip = text(.ip)
    }

    var typeTitle: String {
        guard let type else { return "未知" }
        let names = ["residential": "住宅", "business": "商业", "wireless": "移动网络",
                     "hosting": "机房 / 托管", "datacenter": "数据中心", "data center": "数据中心"]
        return names[type.lowercased()].map { "\($0)（\(type)）" } ?? type
    }
}

enum DiagnosticStatus {
    static func title(_ status: String) -> String {
        switch status {
        case "ok": return "已查询"
        case "queued": return "已排队"
        case "running": return "检测中"
        case "succeeded", "completed": return "已完成"
        case "partial": return "部分完成"
        case "failed", "error": return "检测失败"
        case "awaiting_agent": return "等待节点采集"
        case "ip_mismatch": return "出口 IP 不匹配"
        case "not_configured": return "未配置"
        case "not_supported": return "未接入"
        case "no_address": return "暂无可查询公网 IP"
        default: return "未知"
        }
    }

    static func flag(_ value: Bool?) -> String {
        guard let value else { return "未知" }
        return value ? "是" : "否"
    }

    static func score(_ value: Double?) -> String {
        guard let value else { return "未知" }
        return value.formatted(.number.precision(.fractionLength(0...1))) + "/100"
    }
}
