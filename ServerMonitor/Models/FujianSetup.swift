import Foundation

struct FujianTarget: Equatable {
    let carrier: String
    let host: String
    var name: String { "福建" + carrier }

    static let all: [FujianTarget] = [
        FujianTarget(carrier: "电信", host: "fj-ct-v4.ip.zstaticcdn.com"),
        FujianTarget(carrier: "联通", host: "fj-cu-v4.ip.zstaticcdn.com"),
        FujianTarget(carrier: "移动", host: "fj-cm-v4.ip.zstaticcdn.com")
    ]

    func parameters(clients: [String]) -> [String: Any] {
        // default_on applies to future clients only. Existing clients must be listed.
        ["name": name, "target": host, "type": "icmp", "interval": 60,
         "clients": clients, "default_on": true]
    }
}

// Only the administrator method includes the real target. Never log or persist
// these records, which can contain private endpoints for unrelated tasks.
struct AdminPingTask: Decodable {
    let name: String
    let target: String
    let type: String
    let clients: [String]?

    var host: String {
        let text = target.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return text.hasSuffix(".") ? String(text.dropLast()) : text
    }
}

struct CreatedPingTask: Decodable {
    let taskId: Int
}

struct FujianSetup {
    let clients: [String]

    init(nodeIDs: [String]) throws {
        let ids = nodeIDs.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        clients = Set(ids.filter { !$0.isEmpty }).sorted()
        guard !clients.isEmpty else { throw FujianSetupError.noNodes }
    }

    // Preflight all carriers before the first write. Editing an existing target
    // would mix its old measurements with Fujian samples under the same task ID.
    func missingTargets(in tasks: [AdminPingTask]) throws -> [FujianTarget] {
        let required = Set(clients)
        return try FujianTarget.all.filter { target in
            let matches = tasks.filter {
                $0.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name || $0.host == target.host
            }
            guard let task = matches.first else { return true }
            guard matches.count == 1 else { throw FujianSetupError.duplicate(target.name) }
            guard task.host == target.host else { throw FujianSetupError.wrongTarget(target.name) }
            guard task.name.trimmingCharacters(in: .whitespacesAndNewlines) == target.name else {
                throw FujianSetupError.wrongName(target)
            }
            guard task.type.lowercased() == "icmp" else { throw FujianSetupError.wrongType(target.name) }
            let missing = required.subtracting(task.clients ?? [])
            guard missing.isEmpty else { throw FujianSetupError.missingClients(target.name, missing.count) }
            return false
        }
    }
}

enum FujianSetupError: LocalizedError, Equatable {
    case noNodes, busy, adminRequired
    case duplicate(String), wrongTarget(String), wrongName(FujianTarget), wrongType(String)
    case missingClients(String, Int), unconfirmed(String, Int)

    var errorDescription: String? {
        switch self {
        case .noNodes: return "暂无可分配的节点，请刷新面板后重试。"
        case .busy: return "正在配置福建探测，请稍候。"
        case .adminRequired: return "请在连接设置中使用 Komari 管理员 API Key 后再启用福建探测。"
        case .duplicate(let name): return "发现多条与「\(name)」同名或同目标的任务，请先在 Komari 核对。"
        case .wrongTarget(let name): return "「\(name)」已指向其他目标。请在 Komari 为旧任务改名，保留原目标和历史后重试。"
        case .wrongName(let target): return "目标 \(target.host) 已有任务，请在 Komari 将其命名为「\(target.name)」后重试。"
        case .wrongType(let name): return "「\(name)」已有其他类型的探测，请在 Komari 核对 ICMP 任务。"
        case .missingClients(let name, let count): return "「\(name)」已有任务，还有 \(count) 台未分配。请在 Komari 补选节点后重试。"
        case .unconfirmed(let name, let count): return "本次已确认新建 \(count) 条任务。「\(name)」创建结果未确认，请刷新后重试，已存在的任务会跳过。"
        }
    }
}
