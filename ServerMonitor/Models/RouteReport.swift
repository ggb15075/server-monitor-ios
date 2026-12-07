import Foundation

/// Each direction has its own measurement, timestamp and evidence.
struct RouteReport: Equatable {
    var forward: RouteMeasurement?
    var returnRoute: RouteMeasurement?
}

enum RouteDirection: Equatable {
    case forward
    case returnRoute

    var title: String { self == .forward ? "去程" : "回程" }
    var caption: String { self == .forward ? "国内测点 → VPS" : "VPS → 国内目标" }
    var symbol: String { self == .forward ? "arrow.up.right" : "arrow.down.left" }
}

struct RouteMeasurement: Equatable {
    var checkedAt: Date
    var direction: String
    var ipVersion: String
    var paths: [RoutePath]

    func isStale(at date: Date = Date()) -> Bool {
        date.timeIntervalSince(checkedAt) > 48 * 60 * 60
    }

    var ipVersionLabel: String {
        switch ipVersion.lowercased() {
        case "4", "ipv4": return "IPv4"
        case "6", "ipv6": return "IPv6"
        default: return "IP 协议未提供"
        }
    }

    var containsCN2: Bool { paths.contains { $0.backbones.contains { $0.asn == "AS4809" } } }

    var cn2Summary: String {
        if containsCN2 { return "观察到 CN2 · AS4809" }
        return paths.allSatisfy { !$0.evidence.isEmpty } ? "未观察到 CN2" : "CN2 待确认"
    }
}

enum RouteReportParser {
    static let openingMarker = "[yunshao-route-v1]"
    static let closingMarker = "[/yunshao-route-v1]"
    static let forwardOpeningMarker = "[yunshao-forward-v1]"
    static let forwardClosingMarker = "[/yunshao-forward-v1]"

    /// Ordinary remarks, labels and node tags never count as route evidence.
    static func parse(_ remark: String?) -> RouteReport? {
        guard let remark, remark.utf8.count <= 65_536 else { return nil }
        let forward = measurement(in: remark, openingMarker: forwardOpeningMarker,
                                  closingMarker: forwardClosingMarker)
        let returnRoute = measurement(in: remark, openingMarker: openingMarker,
                                      closingMarker: closingMarker)
        guard forward != nil || returnRoute != nil else { return nil }
        return RouteReport(forward: forward, returnRoute: returnRoute)
    }

    private static func measurement(in remark: String, openingMarker: String,
                                    closingMarker: String) -> RouteMeasurement? {
        guard let opening = remark.range(of: openingMarker),
              let closing = remark.range(of: closingMarker, range: opening.upperBound..<remark.endIndex) else { return nil }
        let payload = String(remark[opening.upperBound..<closing.lowerBound])
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let wire = try? decoder.decode(StoredReport.self, from: Data(payload.utf8)),
              wire.schema == 1, let checkedAt = KomariDate.parse(wire.checkedAt) else { return nil }
        var seen = Set<String>()
        let paths = wire.paths.prefix(3).compactMap { path -> RoutePath? in
            let carrier = path.carrier.trimmingCharacters(in: .whitespacesAndNewlines)
            let target = path.target.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !carrier.isEmpty, carrier.count <= 32, !target.isEmpty, target.count <= 128,
                  seen.insert(carrier + "-" + target).inserted else { return nil }
            var observed = Set<String>()
            let evidence = path.evidence.prefix(32).compactMap(RouteBackbone.normalizedASN)
                .filter { observed.insert($0).inserted }
            let source = path.source?.trimmingCharacters(in: .whitespacesAndNewlines)
            return RoutePath(carrier: carrier, label: String(path.label.prefix(128)), evidence: evidence,
                             target: target, reachedTarget: path.reachedTarget,
                             source: source.flatMap { $0.isEmpty ? nil : String($0.prefix(256)) })
        }
        guard !paths.isEmpty else { return nil }
        return RouteMeasurement(checkedAt: checkedAt, direction: String(wire.direction.prefix(80)),
                                ipVersion: wire.ipVersion, paths: paths)
    }

    private struct StoredReport: Decodable {
        var schema: Int
        var checkedAt: String
        var direction: String
        var ipVersion: String
        var paths: [StoredPath]
    }

    private struct StoredPath: Decodable {
        var carrier: String
        var label: String
        var evidence: [String]
        var target: String
        var reachedTarget: Bool
        var source: String?
    }
}

struct RoutePath: Identifiable, Equatable {
    var id: String { carrier + "-" + target }
    var carrier: String
    /// Retained for compatibility with saved reports; display names come from ASN evidence.
    var label: String
    var evidence: [String]
    var target: String
    var reachedTarget: Bool
    var source: String? = nil

    var backbones: [RouteBackbone] {
        var seen = Set<String>()
        return evidence.compactMap(RouteBackbone.lookup).filter { seen.insert($0.asn).inserted }
    }

    var displayLabel: String {
        backbones.isEmpty ? "无法判断" : backbones.map { "\($0.asn) · \($0.name)" }.joined(separator: " → ")
    }
}

struct RouteBackbone: Identifiable, Equatable {
    var id: String { asn }
    var asn: String
    var carrier: String
    var name: String
    var isPremium: Bool

    var tier: String { isPremium ? "精品" : "普通" }

    static func normalizedASN(_ text: String) -> String? {
        var number = text.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        if number.hasPrefix("AS") { number.removeFirst(2) }
        guard !number.isEmpty, number.utf8.allSatisfy({ (48...57).contains($0) }),
              let value = UInt64(number), value > 0, value <= 4_294_967_295 else { return nil }
        return "AS\(value)"
    }

    static func lookup(_ text: String) -> RouteBackbone? {
        guard let asn = normalizedASN(text) else { return nil }
        switch asn {
        case "AS58807": return RouteBackbone(asn: asn, carrier: "中国移动", name: "CMIN2 / CMI2", isPremium: true)
        case "AS58453": return RouteBackbone(asn: asn, carrier: "中国移动", name: "CMI", isPremium: false)
        case "AS4809": return RouteBackbone(asn: asn, carrier: "中国电信", name: "CN2（GT / GIA）", isPremium: true)
        case "AS36678": return RouteBackbone(asn: asn, carrier: "中国电信", name: "CTGNet / CTG", isPremium: true)
        case "AS4134": return RouteBackbone(asn: asn, carrier: "中国电信", name: "ChinaNet（163 骨干网）", isPremium: false)
        case "AS9929": return RouteBackbone(asn: asn, carrier: "中国联通", name: "CUII（A 网）", isPremium: true)
        case "AS10099": return RouteBackbone(asn: asn, carrier: "中国联通", name: "CUG", isPremium: true)
        case "AS4837": return RouteBackbone(asn: asn, carrier: "中国联通", name: "China169（骨干网）", isPremium: false)
        default: return nil
        }
    }
}
