import XCTest
@testable import ServerMonitor

final class FujianSetupTests: XCTestCase {
    private let targets = FujianTarget.all

    private func task(_ target: FujianTarget, clients: [String] = ["a", "b"]) -> AdminPingTask {
        AdminPingTask(name: target.name, target: target.host, type: "icmp", clients: clients)
    }

    func testThreeIndependentICMPTasksForCurrentAndFutureClients() throws {
        let setup = try FujianSetup(nodeIDs: ["b", "", " a ", "b"])
        let old = AdminPingTask(name: "广东电信", target: "gd-ct-v4.ip.zstaticcdn.com", type: "icmp", clients: ["a", "b"])
        let missing = try setup.missingTargets(in: [old])
        XCTAssertEqual(missing.map(\.name), ["福建电信", "福建联通", "福建移动"])
        XCTAssertEqual(missing.map(\.host), ["fj-ct-v4.ip.zstaticcdn.com", "fj-cu-v4.ip.zstaticcdn.com", "fj-cm-v4.ip.zstaticcdn.com"])
        for target in missing {
            let fields = target.parameters(clients: setup.clients)
            XCTAssertEqual(fields["name"] as? String, target.name)
            XCTAssertEqual(fields["target"] as? String, target.host)
            XCTAssertEqual(fields["clients"] as? [String], ["a", "b"])
            XCTAssertEqual(fields["default_on"] as? Bool, true)
            XCTAssertEqual(fields["interval"] as? Int, 60)
            XCTAssertEqual(fields["type"] as? String, "icmp")
            XCTAssertNil(fields["id"])
        }
        XCTAssertThrowsError(try FujianSetup(nodeIDs: ["", " "]))
    }

    func testRecheckSkipsTasksCreatedBeforeAnInterruptedRequest() throws {
        let setup = try FujianSetup(nodeIDs: ["a"])
        let existing = targets.map { task($0) }
        for count in 0...targets.count {
            XCTAssertEqual(try setup.missingTargets(in: Array(existing.prefix(count))), Array(targets.dropFirst(count)))
        }
    }

    func testConflictsFailPreflightEvenWhenEarlierCarriersAreMissing() throws {
        let setup = try FujianSetup(nodeIDs: ["a", "b"])
        let last = try XCTUnwrap(targets.last)
        let conflicts: [([AdminPingTask], FujianSetupError)] = [
            ([AdminPingTask(name: last.name, target: "gd-cm-v4.ip.zstaticcdn.com", type: "icmp", clients: ["a", "b"])],
             .wrongTarget(last.name)),
            ([AdminPingTask(name: "测试", target: last.host, type: "icmp", clients: ["a", "b"])],
             .wrongName(last)),
            ([AdminPingTask(name: last.name, target: last.host, type: "tcp", clients: ["a", "b"])],
             .wrongType(last.name)),
            ([task(last, clients: ["a", "c"])], .missingClients(last.name, 1)),
            ([task(last), task(last)], .duplicate(last.name))
        ]
        for (tasks, expected) in conflicts {
            XCTAssertThrowsError(try setup.missingTargets(in: tasks)) { error in
                XCTAssertEqual(error as? FujianSetupError, expected)
            }
        }
    }

    func testAdminRPCRequiresTargetAndDecodesTaskID() throws {
        let admin = Data(#"{"result":[{"id":9,"name":"福建电信","target":"FJ-CT-V4.IP.ZSTATICCDN.COM.","type":"icmp","clients":["n"]}]}"#.utf8)
        let tasks = try KomariClient.decode([AdminPingTask].self, data: admin)
        let setup = try FujianSetup(nodeIDs: ["n"])
        XCTAssertEqual(try setup.missingTargets(in: tasks), Array(targets.dropFirst()))
        let noTarget = Data(#"{"result":[{"id":9,"name":"福建电信","type":"icmp","clients":["n"]}]}"#.utf8)
        XCTAssertThrowsError(try KomariClient.decode([AdminPingTask].self, data: noTarget))
        let added = try KomariClient.decode(CreatedPingTask.self, data: Data(#"{"result":{"task_id":10}}"#.utf8))
        XCTAssertEqual(added.taskId, 10)
    }
}
