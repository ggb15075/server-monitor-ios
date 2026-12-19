import Foundation
import CryptoKit

/// Public Komari responses omit the destination. Only use dedicated, explicitly
/// named tasks, never the first three IDs or a generic carrier summary.
struct FujianProbes {
    let tasks: [PingSeries]
    let report: TCPQualityReport?
    let readState: ProbeReadState
    private let freshnessCutoff: Date

    init(node: ServerNode, report: TCPQualityReport?, now: Date = Date()) {
        readState = node.probeReadState
        freshnessCutoff = now.addingTimeInterval(-300)
        let selected = FujianTarget.all.compactMap { target -> PingSeries? in
            let matches = node.pings.filter {
                $0.isAssigned && $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name
            }
            // Do not merge different targets which happen to have the same name.
            return matches.count == 1 ? matches.first : nil
        }
        tasks = selected
        // A scheduled report is an independent snapshot. Never splice its values
        // into a live series or backfill a failed measurement.
        if let report, !report.byProvince("福建").isEmpty,
           selected.isEmpty || selected.allSatisfy({ $0.samples.isEmpty }) {
            self.report = report
        } else {
            self.report = nil
        }
    }

    var hasSamples: Bool { tasks.contains { !$0.samples.isEmpty } }
    var hasOldSamples: Bool { tasks.contains(where: isStale) }

    /// The age of a measurement and the outcome of a read are independent.
    /// A saved timeline can still be recent while its replacement is loading.
    var statusLabel: String {
        switch readState {
        case .loading: return hasSamples ? "缓存 · 同步中" : "同步中"
        case .failed: return hasSamples ? "缓存 · 同步失败" : "同步失败"
        case .unavailable: return "暂不可读"
        case .empty: return "暂无数据"
        case .ready, .stale:
            if hasOldSamples { return "含旧值" }
            if hasSamples { return "最近记录" }
            return tasks.isEmpty ? "暂无数据" : "等待上报"
        }
    }

    var missingCarrierLabel: String {
        switch readState {
        case .loading: return "同步中"
        case .failed: return "同步失败"
        case .unavailable: return "暂不可读"
        case .empty: return "暂无数据"
        case .ready, .stale: return "未配置或任务重名"
        }
    }

    var emptyMessage: String {
        switch readState {
        case .loading: return "正在同步福建三网探测记录。"
        case .failed: return "同步失败，稍后自动重试。"
        case .unavailable: return "探测记录暂不可读，请检查面板权限。"
        case .empty, .ready, .stale:
            return tasks.isEmpty ? "可在连接设置中启用福建三网探测。" : "等待福建三网探测上报。"
        }
    }

    func isStale(_ series: PingSeries) -> Bool {
        guard let latest = series.samples.last else { return false }
        return readState == .stale || latest.time < freshnessCutoff
    }

    func task(for target: FujianTarget) -> PingSeries? {
        tasks.first { $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name }
    }
}

/// Keep a small, short-lived cache of genuine Fujian samples only. The scope
/// fingerprint binds it to the exact panel URL and credential without storing either.
struct FujianProbeArchive: Codable {
    static let maxBytes = 256 * 1024
    let scope: String
    let entries: [String: [PingSeries]]

    static func owner(panel: String, token: String) -> String {
        let token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        let scope = Data(("YunShao Fujian cache v1|" + panel + "|" + token).utf8)
        return SHA256.hash(data: scope).map { String(format: "%02x", $0) }.joined()
    }

    static func cacheable(_ series: [PingSeries], at now: Date) -> [PingSeries] {
        FujianTarget.all.compactMap { target in
            let matches = series.filter {
                $0.isAssigned && $0.kind.lowercased() == "icmp"
                    && $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name
            }
            guard matches.count == 1, var result = matches.first else { return nil }
            let valid = result.samples.filter {
                let age = now.timeIntervalSince($0.time)
                return (-60...3600).contains(age) && $0.value.isFinite
            }.sorted { $0.time < $1.time }
            guard let latest = valid.last else { return nil }
            result.samples = Array(valid.suffix(24))
            result.latestMilliseconds = latest.value
            if let loss = result.lossPercent, !loss.isFinite || !(0...100).contains(loss) {
                result.lossPercent = nil
            }
            return result
        }
    }
}
