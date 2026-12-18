import XCTest
@testable import ServerMonitor

final class DashboardCityTests: XCTestCase {
    private let nodes = [
        ServerNode(id: "a", name: "Host.LA.01", region: "🇺🇸", tags: ["专线"], isOnline: true),
        ServerNode(id: "b", name: "San Jose 02", region: "US"),
        ServerNode(id: "c", name: "上海市 03", region: "中国", isOnline: true),
        ServerNode(id: "d", name: "美国洛杉 04", region: "美国"),
        ServerNode(id: "e", name: "SJC5", region: "us", isOnline: true),
        ServerNode(id: "f", name: "Shanghai 06", region: "CN")
    ]

    func testSameCitySharesASectionAndKeepsPanelOrder() {
        let groups = DashboardCityGroup.make(nodes: nodes, quality: [:], search: "", onlineOnly: false)
        XCTAssertEqual(groups.map { $0.city.title }, ["美国 · 洛杉矶", "美国 · 圣何塞", "中国 · 上海"])
        XCTAssertEqual(groups.map { $0.nodes.map(\.id) }, [["a", "d"], ["b", "e"], ["c", "f"]])
    }

    func testSearchMatchesCountryCityAliasesNameTagsAndOnlineState() {
        func filtered(_ search: String, online: Bool = false) -> [[String]] {
            DashboardCityGroup.make(nodes: nodes, quality: [:], search: search, onlineOnly: online)
                .map { $0.nodes.map(\.id) }
        }
        XCTAssertEqual(filtered("美国"), [["a", "d"], ["b", "e"]])
        XCTAssertEqual(filtered(" LAX "), [["a", "d"]])
        XCTAssertEqual(filtered("美国圣何塞", online: true), [["e"]])
        XCTAssertEqual(filtered("上海"), [["c", "f"]])
        XCTAssertEqual(filtered("host."), [["a"]])
        XCTAssertEqual(filtered("专线"), [["a"]])
        XCTAssertEqual(filtered("6", online: true), [])
    }

    func testCountryAloneNeverPicksASpecificCityOrMatchesAPartialToken() {
        let us = DashboardCity.resolve(node: ServerNode(id: "a", name: "Cloudflare", region: "US"), quality: nil)
        let cn = DashboardCity.resolve(node: ServerNode(id: "b", name: "LAX", region: "🇨🇳"), quality: nil)
        XCTAssertEqual(us.city, "城市待识别")
        XCTAssertEqual(cn.city, "城市待识别")
        XCTAssertNotEqual(us, cn)
    }

    func testExplicitLabelsOverrideGeoAndSupportArbitraryCities() throws {
        let quality = try qualitySample()
        var node = ServerNode(id: "a", name: "LAX", region: "美国", tags: ["城市：圣何塞"])
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "圣何塞")
        node.tags = ["city=Portland"]
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).title, "美国 · Portland")
        node.tags = ["洛杉矶"]
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "洛杉矶")
    }

    func testMatchingGeoPrefersIPv4ThenIPv6AndIgnoresStaleOrReplacedAddresses() throws {
        var quality = try qualitySample()
        var node = ServerNode(id: "a", name: "edge", region: "US", ipv4: "192.0.2.1", ipv6: "2001:db8::1")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "西雅图")
        node.ipv4 = "192.0.2.2"
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "洛杉矶")
        node.ipv4 = "192.0.2.1"
        quality.addresses[1].sources["geo"]?.stale = true
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "洛杉矶")
        quality.addresses[0].sources["geo"]?.lastSuccessAt = "2000-01-01T00:00:00Z"
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).city, "城市待识别")
        node.id = "other"
        let other = try qualitySample()
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: other).city, "城市待识别")
    }

    func testTraditionalAndEnglishNamesInGeoShareTheSimplifiedCity() throws {
        var geo = try qualitySample()
        geo.addresses[1].sources["geo"]?.data?.city = "聖荷西"
        let hosts = [ServerNode(id: "a", name: "edge-01"), nodes[1], nodes[4]]
        let groups = DashboardCityGroup.make(nodes: hosts, quality: ["a": geo], search: "圣何塞", onlineOnly: false)
        XCTAssertEqual(groups.map { $0.city.title }, ["美国 · 圣何塞"])
        XCTAssertEqual(groups.first?.nodes.count, 3)
        geo.addresses[1].sources["geo"]?.data?.city = "萬錦"
        geo.addresses[1].sources["geo"]?.data?.countryCode = "CA"
        var exact = hosts[0]
        exact.ipv4 = "192.0.2.1"
        XCTAssertEqual(DashboardCity.resolve(node: exact, quality: geo).title, "加拿大 · 万锦")
    }

    func testGeoOnlyCityIsGroupedAndSearchable() throws {
        let node = ServerNode(id: "a", name: "edge-01")
        let quality = try qualitySample()
        let groups = DashboardCityGroup.make(nodes: [node], quality: ["a": quality], search: "西雅图", onlineOnly: false)
        XCTAssertEqual(groups.first?.city.title, "美国 · 西雅图")
    }

    func testQualifiedLocationWinsAgainstIPRegistryAndNodeNickname() throws {
        let quality = try qualitySample()
        let node = ServerNode(id: "a", name: "SJC-to-SEA", region: "加拿大 · Greater Toronto",
                              ipv4: "192.0.2.1")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).title, "加拿大 · Greater Toronto")
        var flagged = node
        flagged.region = "🇨🇦 万锦市"
        XCTAssertEqual(DashboardCity.resolve(node: flagged, quality: quality).title, "加拿大 · 万锦")
        flagged.tags = ["国家：加拿大", "城市：多伦多"]
        XCTAssertEqual(DashboardCity.resolve(node: flagged, quality: quality).title, "加拿大 · 多伦多")
    }

    func testKnownMetroNameDoesNotReshuffleWhenIPRegistryDiffers() throws {
        let quality = try qualitySample()
        let node = ServerNode(id: "a", name: "CN2-LAX-01", region: "US", ipv4: "192.0.2.1")
        let first = DashboardCity.resolve(node: node, quality: nil)
        XCTAssertEqual(first.title, "美国 · 洛杉矶")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality), first)
        var competing = node
        competing.name = "LAX-SJC-CN2"
        XCTAssertEqual(DashboardCity.resolve(node: competing, quality: nil).city, "城市待识别")
    }

    func testPanelCountrySurvivesWrongGeoAndGenericProviderLabel() throws {
        var quality = try qualitySample()
        quality.addresses[1].sources["geo"]?.data?.countryCode = "CA"
        quality.addresses[1].sources["geo"]?.data?.city = "Burlington"
        let node = ServerNode(id: "a", name: "Tier 3T CN2", region: "US", ipv4: "192.0.2.1", ipv6: "2001:db8::2")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality).title, "美国 · 城市待识别")
        let unanchored = ServerNode(id: "a", name: "Burlington CN2")
        XCTAssertEqual(DashboardCity.resolve(node: unanchored, quality: nil).title, "城市待识别")
        let canada = ServerNode(id: "a", name: "CA host", region: "CA", ipv4: "192.0.2.1")
        XCTAssertEqual(DashboardCity.resolve(node: canada, quality: quality).title, "加拿大 · Burlington")
    }

    func testDisagreeingCountriesAndDuplicateResultsDoNotInventACity() throws {
        var quality = try qualitySample()
        quality.addresses[0].sources["geo"]?.data?.countryCode = "CA"
        quality.addresses[0].sources["geo"]?.data?.city = "Toronto"
        let hidden = ServerNode(id: "a", name: "edge")
        XCTAssertEqual(DashboardCity.resolve(node: hidden, quality: quality).title, "城市待识别")
        var visible = hidden
        visible.ipv6 = "2001:0DB8:0:0:0:0:0:1"
        XCTAssertEqual(DashboardCity.resolve(node: visible, quality: quality).title, "加拿大 · 多伦多")
        visible.ipv4 = "192.0.2.1"
        XCTAssertEqual(DashboardCity.resolve(node: visible, quality: quality).title, "城市待识别")
        quality.addresses.reverse()
        XCTAssertEqual(DashboardCity.resolve(node: visible, quality: quality).title, "城市待识别")
    }

    func testDatedKnownAddressGeoSurvivesShortOutageButCannotFollowReassignedIP() throws {
        var quality = try qualitySample()
        quality.addresses[1].sources["geo"]?.status = "error"
        quality.addresses[1].sources["geo"]?.stale = true
        quality.addresses[1].sources["geo"]?.lastSuccessAt = "2026-12-18T12:00:00Z"
        let now = try XCTUnwrap(KomariDate.parse("2026-12-18T15:00:00Z"))
        var node = ServerNode(id: "a", name: "edge", region: "US", ipv4: "192.0.2.1", ipv6: "2001:db8::2")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality, now: now).title, "美国 · 西雅图")
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality, now: now.addingTimeInterval(8 * 86400)).title,
                       "美国 · 城市待识别")
        node.ipv4 = "192.0.2.2"
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality, now: now).title, "美国 · 城市待识别")
        node.ipv4 = "192.0.2.1"
        quality.addresses[1].sources["geo"]?.status = "ip_mismatch"
        XCTAssertEqual(DashboardCity.resolve(node: node, quality: quality, now: now).title, "美国 · 城市待识别")
    }

    func testCaseAndAccentDoNotSplitTyposInTheSameConfiguredCity() {
        let nodes = [
            ServerNode(id: "a", name: "node a", region: "CA", tags: ["city=Montréal"]),
            ServerNode(id: "b", name: "node b", region: "CA", tags: ["city=montreal"]),
            ServerNode(id: "c", name: "node c", region: "US", tags: ["city=Montreal"])
        ]
        let groups = DashboardCityGroup.make(nodes: nodes, quality: [:], search: "", onlineOnly: false)
        XCTAssertEqual(groups.map { $0.nodes.map(\.id) }, [["a", "b"], ["c"]])
        XCTAssertEqual(groups.first?.city.title, "加拿大 · Montréal")
    }

    private func qualitySample() throws -> IPQualityNode {
        let json = """
        {"uuid":"a","status":"completed","addresses":[
            {"version":6,"ip":"2001:db8::1","sources":{"geo":{"status":"ok","data":{"country_code":"US","city":"Los Angeles"}}}},
            {"version":4,"ip":"192.0.2.1","sources":{"geo":{"status":"ok","data":{"country_code":"US","city":"Seattle"}}}}
        ]}
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(IPQualityNode.self, from: Data(json.utf8))
    }
}
