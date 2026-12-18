import Foundation

struct DiagnosticSchedule: Decodable, Equatable {
    var timezone: String?
    var dailyAt: String?
    var intervalSeconds: Int?
    var nextRunAt: String?
    var enabled: Bool?

    var ipQualityMaximumAge: TimeInterval { intervalSeconds == 86_400 ? 25 * 60 * 60 : 90 * 60 }

    var ipQualityScheduleLabel: String {
        if enabled == false { return "自动检测未启用" }
        if let dailyAt, dailyAt.range(of: #"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"#, options: .regularExpression) != nil {
            let clock = timezone == "Asia/Shanghai" ? "北京时间 " : ""
            return "自动检测：每天 " + clock + dailyAt
        }
        if intervalSeconds == 3_600 { return "自动检测：每小时" }
        return "自动检测：按主控日程"
    }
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
    var officialReportUrl: String? = nil
    var reportState: String? = nil

    var isActive: Bool { status == "queued" || status == "running" }
    var hasReport: Bool { ["succeeded", "completed"].contains(status) && !(reportUrl?.isEmpty ?? true) }
    /// A route-only report is never presented as the complete NodeQuality result.
    var officialReportURL: URL? { OfficialNodeQualityReport.resolve(officialReportUrl) }
    var hasFullReport: Bool {
        direction == "nodequality" && ["succeeded", "completed"].contains(status) &&
        (reportState == nil || reportState == "available") && officialReportURL != nil
    }
    func isReportExpired(at date: Date = Date()) -> Bool {
        KomariDate.parse(reportExpiresAt).map { $0 <= date } ?? false
    }
    var directionTitle: String {
        switch direction {
        case "nodequality": return "完整检测报告"
        case "tcpquality": return "三网质量"
        case "speedtest": return "单线程测速"
        case "forward": return "去程"
        case "return": return "回程"
        default: return "网络检测"
        }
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

/// The saved official address is independent of the panel's expiring JSON API.
/// Only NodeQuality's exact public report URL can enter the in-app browser.
enum OfficialNodeQualityReport {
    static func resolve(_ text: String?) -> URL? {
        guard let text, text.utf8.count <= 2_048, text.hasPrefix("https://nodequality.com/r/"),
              !text.unicodeScalars.contains(where: { CharacterSet.whitespacesAndNewlines.contains($0) || CharacterSet.controlCharacters.contains($0) }),
              let parts = URLComponents(string: text), parts.scheme == "https",
              parts.host == "nodequality.com", parts.port == nil,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.percentEncodedPath == parts.path, parts.path.hasPrefix("/r/") else { return nil }
        let identifier = String(parts.path.dropFirst(3))
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
        guard identifier.utf8.count == 32,
              identifier.unicodeScalars.allSatisfy({ allowed.contains($0) }) else { return nil }
        return parts.url
    }
}

struct RouteStatusResponse: Decodable, Equatable {
    var status: String
    var canRun: Bool
    var jobs: [RouteJob]
    var schedule: DiagnosticSchedule?
    var workerLastSeen: String?
    var nodequalityAvailable: Bool? = nil
    var nodequalityAvailableIds: [String]? = nil
    var nodequalityJobs: [String: RouteJob]? = nil
    var fullReport: RouteJob? = nil
    var fullReports: [RouteJob]? = nil
    var fullReportJob: RouteJob? = nil
    var tcpqualityAvailable: [String]? = nil
    var tcpqualityReports: [String: TCPQualityReport]? = nil
    var tcpqualityJobs: [String: RouteJob]? = nil
    var tcpqualitySchedule: TCPQualitySchedule? = nil
    var trafficReports: TrafficReports? = nil
    var trafficReportsTruncated: Bool? = nil

    var speedtestAvailable: [String]? = nil
    var speedtestExcluded: Bool? = nil
    var speedtestJobs: [String: RouteJob]? = nil
    var speedtestReports: [String: SpeedReport]? = nil

    func speedJob(for id: String) -> RouteJob? {
        guard let job = speedtestJobs?[id], job.uuid == id, job.direction == "speedtest" else { return nil }
        return job
    }

    func allowsSpeedTest(for id: String) -> Bool {
        canRun && speedtestExcluded == false && speedtestAvailable?.contains(id) == true &&
        speedJob(for: id)?.isActive != true && tcpJob(for: id)?.isActive != true &&
        nodeQualityJob(for: id)?.isActive != true
    }

    func tcpJob(for id: String) -> RouteJob? {
        guard let job = tcpqualityJobs?[id], job.uuid == id, job.direction == "tcpquality" else { return nil }
        return job
    }

    func supportsNodeQuality(_ nodeID: String) -> Bool {
        // Older hubs expose only the Boolean on the single-node status endpoint.
        nodequalityAvailableIds?.contains(nodeID) ?? (nodequalityAvailable == true)
    }

    func nodeQualityJob(for nodeID: String) -> RouteJob? {
        [nodequalityJobs?[nodeID], fullReportJob].compactMap { $0 }.first {
            $0.uuid == nodeID && $0.direction == "nodequality"
        }
    }

    func completeReport(nodeID: String) -> RouteJob? {
        if let report = fullReport, report.uuid == nodeID, report.hasFullReport { return report }
        return fullReports?.first { $0.uuid == nodeID && $0.hasFullReport }
    }
}

struct RouteRunResponse: Decodable {
    var status: String
    var jobs: [RouteJob]

    func accepted(nodeID: String, direction: String) -> Bool {
        status == "success" && jobs.contains { $0.uuid == nodeID && $0.direction == direction && $0.isActive }
    }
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

    func isStale(at date: Date = Date(), maximumAge: TimeInterval = 90 * 60) -> Bool {
        if stale == true { return true }
        guard let time = KomariDate.parse(lastSuccessAt) ?? KomariDate.parse(checkedAt) else { return false }
        return date.timeIntervalSince(time) > maximumAge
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
        case "timed_out": return "已超时"
        case "interrupted": return "已中断"
        case "awaiting_agent": return "等待节点采集"
        case "ip_mismatch": return "出口 IP 不匹配"
        case "not_configured": return "未配置"
        case "not_supported": return "未接入"
        case "not_checked": return "尚未检测"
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
