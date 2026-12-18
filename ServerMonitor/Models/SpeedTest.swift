import Foundation

struct SpeedOptions: Decodable, Equatable {
    static let domesticCities = ["北京", "上海", "广东"]
    static let carriers = ["电信", "联通", "移动"]

    var city = "all"
    var apple = false
    var sizeMib = 50

    var isValid: Bool {
        (city == "all" || Self.domesticCities.contains(city)) &&
        (!apple || city == "all") && [50, 500].contains(sizeMib)
    }
    var pointCount: Int { isValid ? (city == "all" ? 9 : 3) + (apple ? 1 : 0) : 0 }
    var payloadMib: Int { isValid ? pointCount * sizeMib * 2 : 0 }
    var budgetLabel: String { Self.volumeLabel(Double(payloadMib) * 1_048_576) }
    var cityLabel: String { city == "all" ? "国内三地三网" : "\(city)三网" }
    var parameters: [String: Any] { ["city": city, "apple": apple, "size_mib": sizeMib] }

    static func volumeLabel(_ bytes: Double) -> String {
        let mib = bytes / 1_048_576
        return mib >= 1_024 ? String(format: "%.2f GiB", mib / 1_024) : String(format: "%.0f MiB", mib)
    }
}

struct SpeedRow: Decodable, Equatable, Identifiable {
    var city: String
    var carrier: String
    var returnMbps: Double?
    var forwardMbps: Double?
    var retransPct: Double?
    var returnMs: Double?
    var forwardMs: Double?

    var id: String { city + "/" + carrier }
    var fullyMeasured: Bool { returnMbps != nil && forwardMbps != nil }
    var missingReason: String? {
        if returnMbps == nil && forwardMbps == nil { return "两个方向均未取得有效值" }
        if !fullyMeasured { return "一个方向未取得有效值" }
        if retransPct == nil { return "重传率不可用" }
        return nil
    }
    static func metric(_ value: Double?, decimals: Int, unit: String) -> String {
        guard let value, value.isFinite, value >= 0 else { return "—" }
        return String(format: "%.*f", decimals, value) + unit
    }
}

struct SpeedTCP: Decodable, Equatable {
    var congestion: String?
    var qdisc: String?
    var wmem: String?
    var rmem: String?
    var windowScaling: Bool?
    var moderateRcvbuf: Bool?

    var entries: [(String, String)] {
        [
            ("拥塞控制", congestion ?? "—"), ("队列算法", qdisc ?? "—"),
            ("TCP 发送缓冲区", wmem ?? "—"), ("TCP 接收缓冲区", rmem ?? "—"),
            ("窗口缩放", Self.flag(windowScaling)), ("接收自调", Self.flag(moderateRcvbuf))
        ]
    }

    private static func flag(_ value: Bool?) -> String { value.map { $0 ? "开启" : "关闭" } ?? "—" }
}

struct SpeedReport: Decodable, Equatable {
    var checkedAt: String
    var options: SpeedOptions
    var rows: [SpeedRow]
    var tcp: SpeedTCP

    var domestic: [SpeedRow] { rows.filter { SpeedOptions.domesticCities.contains($0.city) } }
    var international: SpeedRow? { rows.first { $0.city == "国际" && $0.carrier == "Apple IPv4" } }
    var medianReturn: Double? { Self.median(domestic.compactMap(\.returnMbps)) }
    var medianForward: Double? { Self.median(domestic.compactMap(\.forwardMbps)) }
    var maxRetrans: Double? { domestic.compactMap(\.retransPct).max() }
    var sampleCount: Int { domestic.filter(\.fullyMeasured).count }

    private static func median(_ values: [Double]) -> Double? {
        guard !values.isEmpty else { return nil }
        let sorted = values.sorted()
        let mid = sorted.count / 2
        return sorted.count.isMultiple(of: 2) ? sorted[mid - 1] / 2 + sorted[mid] / 2 : sorted[mid]
    }

    static let demo: Self = {
        let numbers: [(Double, Double, Double)] = [
            (525.4, 112.0, 0.0), (502.0, 109.2, 0.04), (470.2, 96.2, 0.23),
            (493.4, 112.8, 0.02), (525.1, 110.0, 0.0), (410.5, 109.5, 0.15),
            (505.3, 118.1, 0.08), (472.3, 115.0, 0.02), (459.0, 4.6, 0.0)
        ]
        let rows = SpeedOptions.domesticCities.enumerated().flatMap { city in
            SpeedOptions.carriers.enumerated().map { carrier -> SpeedRow in
                let offset = city.offset * 3 + carrier.offset
                let sample = numbers[offset]
                return SpeedRow(city: city.element, carrier: carrier.element, returnMbps: sample.0,
                                forwardMbps: sample.1, retransPct: sample.2, returnMs: Double(178 + 4 * offset),
                                forwardMs: Double(177 + 4 * offset))
            }
        }
        let apple = SpeedRow(city: "国际", carrier: "Apple IPv4", returnMbps: 385.4, forwardMbps: 97.6,
                             retransPct: nil, returnMs: 58, forwardMs: 61)
        return Self(checkedAt: "2026-12-18T12:00:00Z",
                    options: SpeedOptions(city: "all", apple: true), rows: rows + [apple],
                    tcp: SpeedTCP(congestion: "bbr", qdisc: "fq", wmem: "4096 16384 4096000",
                                  rmem: "4096 16384 4096000", windowScaling: true, moderateRcvbuf: true))
    }()
}
