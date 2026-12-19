import Foundation
import Network

/// Each direction has its own measurement, timestamp and evidence.
struct RouteReport: Equatable {
    var forward: RouteMeasurement?
    var returnRoute: RouteMeasurement?
}

struct RouteMeasurement: Equatable {
    var checkedAt: Date
    var direction: String
    var ipVersion: String
    var paths: [RoutePath]
    var probeMode: String? = nil
    var protocolName: String? = nil
    var queries: Int? = nil
    var packetSize: Int? = nil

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

    var containsCN2: Bool { paths.contains { $0.cn2Evidence == "observed_asn" || $0.backbones.contains { $0.asn == "AS4809" } } }
    var hasAnnotatedCN2: Bool { !containsCN2 && paths.contains { $0.cn2Evidence == "provider_annotation" } }
    var hasInferredCN2: Bool { !containsCN2 && !hasAnnotatedCN2 && paths.contains { $0.cn2Evidence == "address_inferred" } }

    var cn2Summary: String {
        if containsCN2 { return "观察到 CN2 · AS4809" }
        if hasAnnotatedCN2 { return "CN2 数据源标注（ASN 未返回）" }
        if hasInferredCN2 { return "CN2 地址段推断（待 ASN 确认）" }
        return paths.allSatisfy { !$0.evidence.isEmpty } ? "未观察到 CN2" : "CN2 待确认"
    }

    /// Compact dashboard labels use the same measured evidence as the details.
    var dashboardSummary: String {
        var labels: [String] = []
        if containsCN2 { labels.append("CN2") }
        else if hasAnnotatedCN2 { labels.append("CN2（标注）") }
        else if hasInferredCN2 { labels.append("CN2（推断）") }
        var seen = Set<String>()
        for backbone in paths.flatMap(\.backbones) where backbone.asn != "AS4809" {
            if seen.insert(backbone.asn).inserted { labels.append(backbone.shortName) }
        }
        return labels.isEmpty ? "待确认" : labels.joined(separator: " / ")
    }
}

/// TcpQuality measures IPv4 return paths only. Forward blocks in public remarks
/// are historical and no longer have an active collector.
struct DashboardRouteSummary {
    let returnTitle: String?
    let returnWarning: Bool

    init(report: RouteReport?, tcp: TCPQualityReport?, refreshFailed: Bool,
         readState: DashboardReportState = .ready, now: Date = Date()) {
        // Public remarks can be many days older than the private report. A
        // pending/failed request is not evidence that a node uses a legacy hub.
        let legacy = readState == .ready ? report?.returnRoute : nil
        if readState == .empty {
            returnTitle = "回程暂无数据"
            returnWarning = false
            return
        }

        var seen = Set<String>()
        let labels = (tcp?.rows ?? []).compactMap { point -> String? in
            guard point.status == "ok", let raw = point.route else { return nil }
            let label = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !["", "-", "hidden", "failed", "unknown", "未识别"].contains(label.lowercased()),
                  seen.insert(label.uppercased()).inserted else { return nil }
            return String(label.prefix(48))
        }
        let tcpDate = KomariDate.parse(tcp?.checkedAt)
        let preferTCP = legacy == nil || legacy?.dashboardSummary == "待确认" ||
            (tcpDate ?? .distantPast) >= (legacy?.checkedAt ?? .distantPast)
        if let tcp, !labels.isEmpty, preferTCP {
            let stale = tcp.isStale(at: now)
            let prefix: String
            switch readState {
            case .failed: prefix = "回程同步失败 · 缓存 "
            case .loading: prefix = "回程同步中 · 缓存 "
            case .ready, .empty: prefix = "回程 "
            }
            let suffix = stale ? " · 过期" : refreshFailed && readState == .ready ? " · 旧值" : ""
            returnTitle = prefix + labels.joined(separator: " / ") + " · IPv4 三网" + suffix
            returnWarning = stale || refreshFailed || readState == .failed
        } else if readState == .loading || readState == .failed {
            returnTitle = readState == .loading ? "回程同步中" : "回程同步失败"
            returnWarning = readState == .failed
        } else if let legacy {
            let stale = legacy.isStale(at: now)
            returnTitle = "回程 \(legacy.dashboardSummary)\(stale ? " · 过期" : "")"
            returnWarning = stale || legacy.hasAnnotatedCN2 || legacy.hasInferredCN2
        } else {
            returnTitle = tcp?.rows.isEmpty == false ? "回程未识别" : nil
            returnWarning = true
        }
    }
}

enum RouteReportParser {
    static let openingMarker = "[yunshao-route-v1]"
    static let closingMarker = "[/yunshao-route-v1]"
    static let forwardOpeningMarker = "[yunshao-forward-v1]"
    static let forwardClosingMarker = "[/yunshao-forward-v1]"

    /// Ordinary remarks, labels and node tags never count as route evidence.
    static func parse(_ remark: String?) -> RouteReport? {
        guard let remark, remark.utf8.count <= 256 * 1024 else { return nil }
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
        let paths = wire.paths.prefix(wire.probeMode == "detailed" ? 4 : 3).compactMap { path -> RoutePath? in
            let carrier = path.carrier.trimmingCharacters(in: .whitespacesAndNewlines)
            let target = path.target.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !carrier.isEmpty, carrier.count <= 32, !target.isEmpty, target.count <= 128,
                  seen.insert(carrier + "-" + target).inserted else { return nil }
            let hops = (path.hops ?? []).prefix(512).compactMap { hop -> RouteHop? in
                guard let ttl = hop.ttl, (1...255).contains(ttl) else { return nil }
                let ip = String((hop.ip ?? "").prefix(64))
                let success = hop.success == true
                let asn = success && RouteHop.isPublicAddress(ip) ? hop.asn.flatMap(RouteBackbone.normalizedASN) : nil
                let rtt = hop.rttMs.flatMap { $0.isFinite && (0...600_000).contains($0) ? $0 : nil }
                return RouteHop(ttl: ttl, ip: ip, asn: asn, organization: hop.organization,
                                location: hop.location, hostname: hop.hostname, success: success, rttMilliseconds: rtt)
            }
            let rawEvidence = hops.isEmpty ? (path.evidence ?? []).prefix(512).compactMap(RouteBackbone.normalizedASN) : hops.compactMap(\.asn)
            // Preserve path loops and separate responders; collapse adjacent repeats only.
            var evidence: [String] = []
            for asn in rawEvidence where evidence.last != asn { evidence.append(asn) }
            let observedCN2 = evidence.contains("AS4809")
            let annotatedCN2 = !observedCN2 && hops.contains { hop in
                hop.success && hop.asn == nil && RouteHop.isPublicAddress(hop.ip) &&
                    (hop.organization ?? "").range(of: "(^|[^A-Za-z0-9])CN2(?=$|[^A-Za-z0-9])", options: [.regularExpression, .caseInsensitive]) != nil
            }
            let inferredCN2 = !observedCN2 && !annotatedCN2 && hops.contains { hop in
                hop.success && hop.asn == nil && hop.ip.hasPrefix("59.43.") && RouteHop.isPublicAddress(hop.ip)
            }
            let cn2Evidence = observedCN2 ? "observed_asn" : annotatedCN2 ? "provider_annotation" : inferredCN2 ? "address_inferred" : "none"
            let source = path.source?.trimmingCharacters(in: .whitespacesAndNewlines)
            return RoutePath(carrier: carrier, label: String((path.label ?? "").prefix(128)), evidence: evidence,
                             target: target, reachedTarget: path.reachedTarget,
                             source: source.flatMap { $0.isEmpty ? nil : String($0.prefix(256)) },
                             hops: hops, error: path.error.map { String($0.prefix(512)) },
                             targetCity: path.targetCity.map { String($0.prefix(32)) },
                             targetHostname: path.targetHostname.map { String($0.prefix(128)) },
                             targetIP: path.targetIP.map { String($0.prefix(64)) },
                             cn2Evidence: cn2Evidence,
                             cn2Classification: observedCN2 ? "observed" : annotatedCN2 ? "annotated" : inferredCN2 ? "inferred" : "none")
        }
        guard !paths.isEmpty else { return nil }
        return RouteMeasurement(checkedAt: checkedAt, direction: String(wire.direction.prefix(80)),
                                ipVersion: wire.ipVersion, paths: paths,
                                probeMode: wire.probeMode, protocolName: wire.protocolName,
                                queries: wire.queries, packetSize: wire.packetSize)
    }

    private struct StoredReport: Decodable {
        var schema: Int
        var checkedAt: String
        var direction: String
        var ipVersion: String
        var paths: [StoredPath]
        var probeMode: String?
        var protocolName: String?
        var queries: Int?
        var packetSize: Int?

        private enum CodingKeys: String, CodingKey {
            case schema, checkedAt, direction, ipVersion, paths, probeMode
            case protocolName = "protocol"
            case queries, packetSize
        }
    }

    private struct StoredPath: Decodable {
        var carrier: String
        var label: String?
        var evidence: [String]?
        var target: String
        var reachedTarget: Bool
        var source: String?
        var hops: [StoredHop]?
        var error: String?
        var targetCity: String?
        var targetHostname: String?
        var targetIP: String?
        var cn2Evidence: String?
        var cn2Classification: String?
        var evidenceSource: String?

        private enum CodingKeys: String, CodingKey {
            case carrier, label, evidence, target, reachedTarget, source, hops, error
            case targetCity, targetHostname, cn2Evidence, cn2Classification, evidenceSource
            case targetIP = "targetIp"
        }
    }

    private struct StoredHop: Decodable {
        var ttl: Int?
        var ip: String?
        var asn: String?
        var organization: String?
        var location: String?
        var hostname: String?
        var success: Bool?
        var rttMs: Double?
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
    var hops: [RouteHop] = []
    var error: String? = nil
    var targetCity: String? = nil
    var targetHostname: String? = nil
    var targetIP: String? = nil
    var cn2Evidence: String = "none"
    var cn2Classification: String = "none"

    var cn2EvidenceLabel: String? {
        switch cn2Evidence {
        case "observed_asn": return "实测观察到 CN2（AS4809）"
        case "provider_annotation": return "CN2 数据源标注，ASN 未返回"
        case "address_inferred": return "CN2 地址段推断，待 ASN 确认"
        default: return nil
        }
    }

    var asnSummary: String {
        evidence.map { number in
            if let known = RouteBackbone.lookup(number) { return "\(number) · \(known.name)" }
            if let organization = hops.first(where: { $0.asn == number && !($0.organization ?? "").isEmpty })?.organization {
                return "\(number) · \(organization)"
            }
            return number
        }.joined(separator: " → ")
    }

    var backbones: [RouteBackbone] {
        var seen = Set<String>()
        return evidence.compactMap(RouteBackbone.lookup).filter { seen.insert($0.asn).inserted }
    }

    var displayLabel: String {
        let chain = backbones.isEmpty ? "无法判断" : backbones.map { "\($0.asn) · \($0.name)" }.joined(separator: " → ")
        switch cn2Evidence {
        case "provider_annotation": return "CN2（数据源标注）；已观测 ASN：\(chain)"
        case "address_inferred": return "CN2（地址段推断）；已观测 ASN：\(chain)"
        default: return chain
        }
    }
}

struct RouteHop: Equatable {
    var ttl: Int
    var ip: String
    var asn: String?
    var organization: String?
    var location: String?
    var hostname: String?
    var success: Bool
    var rttMilliseconds: Double?

    static func isPublicAddress(_ text: String) -> Bool {
        if let address = IPv4Address(text) {
            let b = Array(address.rawValue)
            let a = Int(b[0]), second = Int(b[1]), third = Int(b[2])
            return !(a == 0 || a == 10 || a == 127 || a >= 224 ||
                (a == 100 && (64...127).contains(second)) || (a == 169 && second == 254) ||
                (a == 172 && (16...31).contains(second)) ||
                (a == 192 && (second == 168 || (second == 0 && (third == 0 || third == 2)))) ||
                (a == 198 && (second == 18 || second == 19 || (second == 51 && third == 100))) ||
                (a == 203 && second == 0 && third == 113))
        }
        if let address = IPv6Address(text) {
            let b = Array(address.rawValue)
            // Only global unicast 2000::/3; exclude the documentation allocation.
            return b[0] & 0xe0 == 0x20 && !(b[0] == 0x20 && b[1] == 0x01 && b[2] == 0x0d && b[3] == 0xb8)
        }
        return false
    }
}

struct RouteBackbone: Identifiable, Equatable {
    var id: String { asn }
    var asn: String
    var carrier: String
    var name: String
    var isPremium: Bool

    var tier: String { isPremium ? "精品" : "普通" }

    var shortName: String {
        switch asn {
        case "AS58807": return "CMIN2"
        case "AS58453": return "CMI"
        case "AS4809": return "CN2"
        case "AS36678": return "CTG"
        case "AS4134": return "163"
        case "AS9929": return "9929"
        case "AS10099": return "CUG"
        case "AS4837": return "4837"
        default: return asn
        }
    }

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
        case "AS4809": return RouteBackbone(asn: asn, carrier: "中国电信", name: "CN2", isPremium: true)
        case "AS36678": return RouteBackbone(asn: asn, carrier: "中国电信", name: "CTGNet / CTG", isPremium: true)
        case "AS4134": return RouteBackbone(asn: asn, carrier: "中国电信", name: "ChinaNet（163 骨干网）", isPremium: false)
        case "AS9929": return RouteBackbone(asn: asn, carrier: "中国联通", name: "CUII（A 网）", isPremium: true)
        case "AS10099": return RouteBackbone(asn: asn, carrier: "中国联通", name: "CUG", isPremium: true)
        case "AS4837": return RouteBackbone(asn: asn, carrier: "中国联通", name: "China169（骨干网）", isPremium: false)
        default: return nil
        }
    }
}
