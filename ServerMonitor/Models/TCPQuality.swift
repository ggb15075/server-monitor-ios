import Foundation

struct TCPQualitySchedule: Decodable, Equatable {
    var dailyAt: [String]?
    var nextRunAt: String?
    var enabled: Bool?
}

enum TCPLossBand: String, CaseIterable {
    case clear = "零丢包"
    case light = "有丢包 ≤20%"
    case high = "超过 20%"
    case unavailable = "无有效结果"
}

struct TCPQualityPoint: Decodable, Equatable, Identifiable {
    let province: String
    let carrier: String
    let status: String
    let route: String?
    let lossPct: Double?
    let rttMs: Double?
    var sent: Int? = nil
    var received: Int? = nil

    var id: String { province + "/" + carrier }
    var band: TCPLossBand {
        guard status == "ok", let lossPct, (0...100).contains(lossPct) else { return .unavailable }
        if lossPct == 0 { return .clear }
        return lossPct > 20 ? .high : .light
    }
    var routeLabel: String {
        guard let route, !route.isEmpty, !["hidden", "failed"].contains(route.lowercased()) else { return "未识别" }
        return String(route.prefix(32))
    }
    var rttLabel: String {
        guard band != .unavailable, lossPct != 100, let rttMs, rttMs >= 0, rttMs.isFinite else { return "—" }
        return rttMs.formatted(.number.precision(.fractionLength(0...1))) + " ms"
    }
    var lossLabel: String {
        guard band != .unavailable, let lossPct else {
            return status == "skipped" ? "跳过" : status == "failed" ? "失败" : "未知"
        }
        return lossPct.formatted(.number.precision(.fractionLength(0...2))) + "%"
    }
}

struct TCPQualityReport: Decodable, Equatable {
    static let carriers = ["电信", "联通", "移动"]
    let checkedAt: String
    let rows: [TCPQualityPoint]

    init(checkedAt: String, rows: [TCPQualityPoint]) {
        self.checkedAt = checkedAt
        var seen = Set<String>()
        self.rows = rows.filter {
            Self.carriers.contains($0.carrier) && !$0.province.isEmpty && $0.province.count <= 12 &&
            seen.insert($0.id).inserted
        }.prefix(93).map { $0 }
    }

    // A partial or invalid measurement must never disable the existing route/IP tabs.
    private enum CodingKeys: CodingKey { case checkedAt, rows }
    private struct ParsedRow: Decodable {
        let point: TCPQualityPoint?
        init(from decoder: Decoder) throws { point = try? TCPQualityPoint(from: decoder) }
    }
    init(from decoder: Decoder) throws {
        let fields = try? decoder.container(keyedBy: CodingKeys.self)
        let date = try? fields?.decode(String.self, forKey: .checkedAt)
        let decoded = try? fields?.decode([ParsedRow].self, forKey: .rows)
        self.init(checkedAt: date ?? "", rows: decoded?.compactMap(\.point) ?? [])
    }

    var provinces: [String] {
        var seen = Set<String>()
        return rows.map(\.province).filter { seen.insert($0).inserted }
    }

    func byProvince(_ province: String) -> [TCPQualityPoint] {
        Self.carriers.compactMap { key in rows.first { $0.province == province && $0.carrier == key } }
    }

    func filtered(carrier: String? = nil, band: TCPLossBand? = nil) -> [TCPQualityPoint] {
        rows.filter { (carrier == nil || $0.carrier == carrier) && (band == nil || $0.band == band) }
            .sorted { ($0.lossPct ?? -1) > ($1.lossPct ?? -1) }
    }

    var defaultBand: TCPLossBand {
        [TCPLossBand.high, .light, .unavailable, .clear].first { band in rows.contains { $0.band == band } } ?? .clear
    }

    func isStale(at date: Date = Date()) -> Bool {
        guard let time = KomariDate.parse(checkedAt) else { return true }
        return date.timeIntervalSince(time) > 24 * 3600
    }

    static func dateLabel(_ raw: String) -> String {
        guard let date = KomariDate.parse(raw) else { return "时间未知" }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.timeZone = TimeZone(identifier: "Asia/Shanghai")
        formatter.dateFormat = "MM-dd HH:mm"
        return formatter.string(from: date)
    }
}

extension DemoData {
    // User-provided TcpQuality example. No synthetic packet counts or fallback for live nodes.
    static let tcpQuality: TCPQualityReport = {
        let points: [(String, Int, Int, Int)] = [
            ("河北",172,196,174), ("山西",181,191,176), ("辽宁",182,204,182), ("吉林",189,181,186), ("黑龙江",195,184,188),
            ("江苏",160,178,172), ("浙江",155,170,162), ("安徽",154,170,187), ("福建",166,205,211), ("江西",164,189,172),
            ("山东",174,193,178), ("河南",168,167,173), ("湖北",163,168,181), ("湖南",182,181,168), ("广东",170,172,177),
            ("海南",161,217,176), ("四川",182,184,197), ("贵州",182,193,201), ("云南",187,190,194), ("陕西",175,175,193),
            ("甘肃",177,186,183), ("青海",192,182,199), ("内蒙古",180,170,171), ("广西",178,192,179), ("西藏",187,214,221),
            ("宁夏",187,191,194), ("新疆",178,199,228), ("北京",169,163,165), ("天津",171,166,170), ("上海",150,148,164), ("重庆",179,186,179)
        ]
        let losses: [String: Double] = ["海南":30, "内蒙古":80, "西藏":4, "宁夏":4, "北京":8, "天津":90]
        var rows = [TCPQualityPoint]()
        for (province, ct, cu, cm) in points {
            let telecom = ["浙江","贵州","内蒙古","上海"].contains(province) ? "163" : "CN2GIA"
            let unicom = ["黑龙江","湖北","广东","陕西","青海","西藏","北京","上海"].contains(province)
                ? "CN2GIA" : (["贵州","云南"].contains(province) ? "163→4837" : "4837")
            let mobile = ["安徽","福建"].contains(province) ? "4837" : "CMIN2"
            rows.append(TCPQualityPoint(province: province, carrier: "电信", status: "ok", route: telecom, lossPct: 0, rttMs: Double(ct)))
            rows.append(TCPQualityPoint(province: province, carrier: "联通", status: "ok", route: unicom,
                                        lossPct: ["湖南","贵州"].contains(province) ? 4 : 0, rttMs: Double(cu)))
            rows.append(TCPQualityPoint(province: province, carrier: "移动", status: "ok", route: mobile,
                                        lossPct: losses[province] ?? 0, rttMs: Double(cm)))
        }
        return TCPQualityReport(checkedAt: "2026-12-11T09:05:30Z", rows: rows)
    }()
}
