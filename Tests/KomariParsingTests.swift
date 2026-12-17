import XCTest
@testable import ServerMonitor

final class KomariParsingTests: XCTestCase {
    func testMappingUsesRealOnlineStatusCorrectDirectionsAndTCPCount() throws {
        let metadata: [String: KomariNodeDTO] = try decode(#"{"jsonrpc":"2.0","id":"1","result":{"node-1":{"uuid":"node-1","name":"Test","cpu_cores":2,"mem_total":1000,"disk_total":2000,"tags":"CN2;IPv6","traffic_limit":100000,"traffic_limit_type":"sum","expired_at":"2027-01-01T00:00:00.123456789Z"}}}"#)
        let statuses: [String: KomariStatusDTO] = try decode(#"{"result":{"node-1":{"time":"2026-11-17T01:00:00Z","cpu":0.7,"ram":110,"ram_total":1000,"disk":380,"disk_total":2000,"load":0,"net_in":651,"net_out":86,"net_total_up":547,"net_total_down":2250,"connections":42,"connections_udp":5,"online":true,"uptime":14400}}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: statuses).first)
        XCTAssertTrue(node.isOnline)
        XCTAssertEqual(node.memoryPercent, 11)
        XCTAssertEqual(node.diskPercent, 19)
        XCTAssertEqual(node.uploadBytesPerSecond, 86)
        XCTAssertEqual(node.downloadBytesPerSecond, 651)
        XCTAssertEqual(node.tcpConnections, 37)
        XCTAssertEqual(node.udpConnections, 5)
        XCTAssertEqual(node.trafficUsedBytes, 2797)
        XCTAssertEqual(node.tags, ["CN2", "IPv6"])
        XCTAssertNotNil(node.expiresAt)
    }

    func testMissingReportIsOfflineAndDoesNotInventZeroMetrics() throws {
        let metadata: [String: KomariNodeDTO] = try decode(#"{"result":{"n":{"name":"Offline","mem_total":0}}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: [:]).first)
        XCTAssertFalse(node.isOnline)
        XCTAssertNil(node.cpuPercent)
        XCTAssertNil(node.memoryPercent)
        XCTAssertNil(node.totalUploadBytes)
        XCTAssertNil(node.trafficUsedBytes)
        XCTAssertTrue(node.pings.isEmpty)
    }

    func testLatestFailedPingIsNotReplacedByOlderSuccessfulSummary() throws {
        let meta: [String: KomariNodeDTO] = try decode(#"{"result":{"n":{"name":"Node"}}}"#)
        let statuses: [String: KomariStatusDTO] = try decode(#"{"result":{"n":{"online":true,"ping":{"1":{"name":"电信","latest":20,"loss":50}}}}}"#)
        let pings: KomariPingRecordsDTO = try decode(#"{"result":{"tasks":[{"id":1,"name":"电信","type":"icmp"}],"records":[{"client":"n","task_id":1,"time":"2026-11-17T01:00:01Z","value":-1},{"client":"n","task_id":1,"time":"2026-11-17T01:00:00Z","value":20}]}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(meta, statuses: statuses, pings: PingOverview(pings)).first)
        XCTAssertEqual(node.pings.first?.latestMilliseconds, -1)
        XCTAssertEqual(node.pings.first?.lossPercent, 50)
        XCTAssertEqual(node.pings.first?.kind, "icmp")
        XCTAssertEqual(node.pings.first?.samples.count, 2)
    }

    func testTrafficModesAndUnknownMode() {
        XCTAssertEqual(MetricMath.traffic(up: 12, down: 30, type: "max"), 30)
        XCTAssertEqual(MetricMath.traffic(up: 12, down: 30, type: "min"), 12)
        XCTAssertEqual(MetricMath.traffic(up: 12, down: 30, type: "sum"), 42)
        XCTAssertEqual(MetricMath.traffic(up: 12, down: 30, type: "up"), 12)
        XCTAssertEqual(MetricMath.traffic(up: 12, down: 30, type: "down"), 30)
        XCTAssertNil(MetricMath.traffic(up: 12, down: 30, type: "unknown"))
        XCTAssertNil(MetricMath.percent(used: 5, total: 0))
    }

    func testTrafficQuotaDistinguishesUnavailableUsageFromZeroAndCapsProgress() throws {
        var node = ServerNode(id: "n", name: "Node")
        XCTAssertNil(TrafficQuota(node: node))
        for invalidLimit in [0.0, -1, .infinity] {
            node.trafficLimitBytes = invalidLimit
            XCTAssertNil(TrafficQuota(node: node))
        }

        node.trafficLimitBytes = 100
        let unknown = try XCTUnwrap(TrafficQuota(node: node))
        XCTAssertEqual(unknown.limit, 100)
        XCTAssertNil(unknown.used)
        XCTAssertNil(unknown.fractionUsed)

        node.trafficUsedBytes = 0
        XCTAssertEqual(TrafficQuota(node: node)?.fractionUsed, 0)
        node.trafficUsedBytes = 25
        XCTAssertEqual(TrafficQuota(node: node)?.fractionUsed, 0.25)
        node.trafficUsedBytes = 130
        XCTAssertEqual(TrafficQuota(node: node)?.used, 130)
        XCTAssertEqual(TrafficQuota(node: node)?.fractionUsed, 1)
    }

    func testInvalidRPCAndHTMLAreNotEmptySuccessfulPanels() {
        XCTAssertThrowsError(try KomariClient.decode([String: KomariNodeDTO].self, data: Data(#"{"jsonrpc":"2.0","error":{"code":-32601,"message":"missing"}}"#.utf8)))
        XCTAssertThrowsError(try KomariClient.decode([String: KomariNodeDTO].self, data: Data("<html>login</html>".utf8)))
        XCTAssertThrowsError(try KomariClient.decode([String: KomariNodeDTO].self, data: Data(#"{"status":"success"}"#.utf8)))
    }

    func testUnauthorizedRPCUsesKomari161ErrorCodes() {
        for code in [-32040, -32041] {
            let data = Data("{\"error\":{\"code\":\(code)}}".utf8)
            XCTAssertThrowsError(try KomariClient.decode([String: KomariNodeDTO].self, data: data)) { error in
                guard case MonitorError.unauthorized = error else { return XCTFail("Wrong error: \(error)") }
            }
        }
    }

    func testAssignedProbeWithoutSamplesStaysUnknown() throws {
        let metadata: [String: KomariNodeDTO] = try decode(#"{"result":{"n":{"name":"New node"}}}"#)
        let response: KomariPingRecordsDTO = try decode(#"{"result":{"tasks":[{"id":1,"name":"电信","type":"tcp","clients":["n"]}],"records":[]}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: [:], pings: PingOverview(response)).first)
        XCTAssertEqual(node.pings.count, 1)
        XCTAssertEqual(node.pings.first?.kind, "tcp")
        XCTAssertNil(node.pings.first?.latestMilliseconds)
        XCTAssertNil(node.pings.first?.lossPercent)
    }

    func testPanelURLRejectsEmbeddedSecretsAndPreservesBasePath() throws {
        XCTAssertThrowsError(try PanelConfig(baseURL: "https://name:password@example.com").validatedURL())
        XCTAssertThrowsError(try PanelConfig(baseURL: "https://example.com?token=secret").validatedURL())
        XCTAssertThrowsError(try PanelConfig(baseURL: "file:///etc/passwd").validatedURL())
        XCTAssertEqual(try PanelConfig(baseURL: " https://example.com/monitor/ ").validatedURL().absoluteString, "https://example.com/monitor")
    }

    func testHistoricalMetricsUseTimestampAndDoNotTreatBytesAsPercent() throws {
        let response: KomariHistoryDTO = try decode(#"{"result":{"records":{"n":[{"time":"2026-11-17T01:00:00.125Z","cpu":42,"ram":512,"ram_total":1024,"net_in":500,"net_out":200}]}}}"#)
        let rows = KomariMapper.history(response, nodeID: "n")
        XCTAssertEqual(rows.count, 1)
        XCTAssertEqual(rows.first?.memoryPercent, 50)
        XCTAssertEqual(rows.first?.uploadBytesPerSecond, 200)
    }

    func testRouteReportReadsOnlyVersionedBlockAndPreservesMeasurementMeaning() throws {
        let remark = "自己的公开备注\n" + routeBlock + "\n其他说明"
        let parsed = try XCTUnwrap(RouteReportParser.parse(remark))
        XCTAssertNil(parsed.forward)
        let report = try XCTUnwrap(parsed.returnRoute)
        XCTAssertEqual(report.direction, "VPS → 中国大陆（回程）")
        XCTAssertEqual(report.ipVersionLabel, "IPv4")
        XCTAssertEqual(report.paths.count, 2)
        XCTAssertEqual(report.paths[0].displayLabel, "AS4134 · ChinaNet（163 骨干网）")
        XCTAssertEqual(report.paths[0].evidence, ["AS4134"])
        XCTAssertTrue(report.paths[0].reachedTarget)
        XCTAssertEqual(report.paths[1].displayLabel, "无法判断")
        XCTAssertFalse(report.paths[1].reachedTarget)
    }

    func testRouteReportDoesNotInferRoutingFromOrdinaryRemarkOrTags() throws {
        let metadata: [String: KomariNodeDTO] = try decode(#"{"result":{"n":{"name":"Node","tags":"CN2 GIA;9929","public_remark":"商家说是CN2 GIA"}}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: [:]).first)
        XCTAssertNil(node.routeReport)
        XCTAssertEqual(node.tags, ["CN2 GIA", "9929"])
    }

    func testInvalidRouteReportDoesNotBreakNodeMetrics() throws {
        for invalid in [routeBlock.replacingOccurrences(of: "\"schema\":1", with: "\"schema\":2"),
                        routeBlock.replacingOccurrences(of: "2026-11-17T01:00:00Z", with: "invalid"),
                        "[yunshao-route-v1]{invalid}[/yunshao-route-v1]",
                        routeBlock.replacingOccurrences(of: "[/yunshao-route-v1]", with: "")] {
            XCTAssertNil(RouteReportParser.parse(invalid))
        }
        let metadata: [String: KomariNodeDTO] = try decode(#"{"result":{"n":{"name":"Node","public_remark":"[yunshao-route-v1]{invalid}[/yunshao-route-v1]"}}}"#)
        let statuses: [String: KomariStatusDTO] = try decode(#"{"result":{"n":{"online":true,"cpu":7}}}"#)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: statuses).first)
        XCTAssertNil(node.routeReport)
        XCTAssertEqual(node.cpuPercent, 7)
        XCTAssertTrue(node.isOnline)
    }

    func testRouteReportFlowsFromKomariPublicRemarkIntoNode() throws {
        let metadataData = try JSONSerialization.data(withJSONObject: ["result": ["n": ["name": "Node", "public_remark": routeBlock]]])
        let metadata = try KomariClient.decode([String: KomariNodeDTO].self, data: metadataData)
        let node = try XCTUnwrap(KomariMapper.nodes(metadata, statuses: [:]).first)
        XCTAssertEqual(node.routeReport?.returnRoute?.paths.first?.label, "电信163")
        XCTAssertNotNil(node.routeReport?.returnRoute?.checkedAt)
        XCTAssertNil(node.routeReport?.forward)
    }

    func testRouteReportBecomesStaleAfter48HoursWithoutChangingItsEvidence() throws {
        let report = try XCTUnwrap(RouteReportParser.parse(routeBlock)?.returnRoute)
        XCTAssertFalse(report.isStale(at: report.checkedAt.addingTimeInterval(48 * 60 * 60)))
        XCTAssertTrue(report.isStale(at: report.checkedAt.addingTimeInterval(48 * 60 * 60 + 1)))
        XCTAssertEqual(report.paths.first?.evidence, ["AS4134"])
    }

    func testForwardAndReturnReportsKeepSeparateEvidenceSourcesAndTimestamps() throws {
        for remark in [forwardBlock + routeBlock, routeBlock + forwardBlock] {
            let report = try XCTUnwrap(RouteReportParser.parse(remark))
            let forward = try XCTUnwrap(report.forward)
            let returnRoute = try XCTUnwrap(report.returnRoute)
            XCTAssertEqual(forward.paths.first?.evidence, ["AS4134", "AS4809"])
            XCTAssertEqual(forward.paths.first?.source, "上海面板服务器")
            XCTAssertEqual(forward.paths.first?.target, "198.51.100.20")
            XCTAssertEqual(returnRoute.paths.first?.evidence, ["AS4134"])
            XCTAssertNil(returnRoute.paths.first?.source)
            XCTAssertTrue(forward.containsCN2)
            XCTAssertFalse(returnRoute.containsCN2)
            XCTAssertEqual(forward.cn2Summary, "观察到 CN2 · AS4809")
            XCTAssertEqual(returnRoute.cn2Summary, "CN2 待确认")
            XCTAssertFalse(forward.isStale(at: forward.checkedAt))
            XCTAssertTrue(returnRoute.isStale(at: forward.checkedAt))
        }
    }

    func testOneInvalidDirectionDoesNotHideTheOtherOrCopyItsResults() throws {
        let returnOnly = try XCTUnwrap(RouteReportParser.parse("[yunshao-forward-v1]{invalid}[/yunshao-forward-v1]" + routeBlock))
        XCTAssertNil(returnOnly.forward)
        XCTAssertNotNil(returnOnly.returnRoute)
        let forwardOnly = try XCTUnwrap(RouteReportParser.parse(forwardBlock + "[yunshao-route-v1]{invalid}[/yunshao-route-v1]"))
        XCTAssertNotNil(forwardOnly.forward)
        XCTAssertNil(forwardOnly.returnRoute)
        XCTAssertNotNil(RouteReportParser.parse(forwardBlock)?.forward)
        XCTAssertNil(RouteReportParser.parse(forwardBlock)?.returnRoute)
    }

    func testASNDisplayPreservesCrossCarrierSegmentsAndIgnoresPromotionalLabels() throws {
        let mixed = RoutePath(carrier: "电信", label: "商家声称全程 CN2 GIA", evidence: ["as10099", "9929", "AS4134", "AS9929", "AS58453", "AS58807", "AS36678", "AS4837"], target: "192.0.2.1", reachedTarget: false)
        XCTAssertEqual(mixed.backbones.map(\.asn), ["AS10099", "AS9929", "AS4134", "AS58453", "AS58807", "AS36678", "AS4837"])
        XCTAssertEqual(mixed.backbones.map(\.name), ["CUG", "CUII（A 网）", "ChinaNet（163 骨干网）", "CMI", "CMIN2 / CMI2", "CTGNet / CTG", "China169（骨干网）"])
        XCTAssertEqual(mixed.backbones.map(\.isPremium), [true, true, false, false, true, true, false])
        XCTAssertFalse(mixed.displayLabel.contains("GIA"))
        let unknown = RoutePath(carrier: "电信", label: "CN2 GIA", evidence: ["AS54574", "CN2 AS4809", "AS0", "AS4294967296"], target: "192.0.2.1", reachedTarget: true)
        XCTAssertEqual(unknown.displayLabel, "无法判断")
        XCTAssertTrue(unknown.backbones.isEmpty)
        let cn2 = try XCTUnwrap(RouteBackbone.lookup("4809"))
        XCTAssertEqual(cn2.name, "CN2")
        XCTAssertEqual(cn2.tier, "精品")
        let ordinary = RouteMeasurement(checkedAt: Date(), direction: "回程", ipVersion: "IPv4", paths: [mixed])
        XCTAssertEqual(ordinary.cn2Summary, "未观察到 CN2")
    }

    func testParserNormalizesASNFieldsWithoutAcceptingFreeFormEvidence() throws {
        let block = forwardBlock.replacingOccurrences(of: "[\"AS4134\",\"AS4809\"]", with: "[\" as4809 \",\"4809\",\"AS4134\",\"CN2 AS4809\",\"AS0\",\"AS4294967296\",\"AS54574\"]")
        let measurement = try XCTUnwrap(RouteReportParser.parse(block)?.forward)
        XCTAssertEqual(measurement.paths.first?.evidence, ["AS4809", "AS4134", "AS54574"])
        XCTAssertEqual(measurement.paths.first?.backbones.map(\.asn), ["AS4809", "AS4134"])
    }

    func testDetailedRouteKeepsProbeMetadataAndSeparatesAddressInference() throws {
        let block = #"[yunshao-route-v1]{"schema":1,"checked_at":"2026-11-20T01:00:00Z","direction":"VPS → 中国大陆（回程）","ip_version":"IPv4","probe_mode":"detailed","protocol":"TCP","queries":8,"packet_size":1400,"paths":[{"carrier":"电信","target":"bj-ct-v4.ip.zstaticcdn.com","target_city":"北京","target_hostname":"bj-ct-v4.ip.zstaticcdn.com","reached_target":true,"hops":[{"ttl":6,"ip":"59.43.1.1","asn":null,"success":true}]},{"carrier":"联通","target":"bj-cu-v4.ip.zstaticcdn.com","target_city":"北京","target_hostname":"bj-cu-v4.ip.zstaticcdn.com","reached_target":true,"hops":[{"ttl":7,"ip":"59.43.2.2","asn":"AS4809","success":true}]},{"carrier":"移动","target":"bj-cm-v4.ip.zstaticcdn.com","target_city":"北京","target_hostname":"bj-cm-v4.ip.zstaticcdn.com","reached_target":true,"hops":[]},{"carrier":"电信","target":"sh-ct-v4.ip.zstaticcdn.com","target_city":"上海","target_hostname":"sh-ct-v4.ip.zstaticcdn.com","reached_target":true,"hops":[]}] }[/yunshao-route-v1]"#
        let measurement = try XCTUnwrap(RouteReportParser.parse(block)?.returnRoute)
        XCTAssertEqual(measurement.probeMode, "detailed")
        XCTAssertEqual(measurement.protocolName, "TCP")
        XCTAssertEqual(measurement.queries, 8)
        XCTAssertEqual(measurement.packetSize, 1400)
        XCTAssertEqual(measurement.paths.count, 4)
        XCTAssertEqual(measurement.paths[0].cn2Evidence, "address_inferred")
        XCTAssertEqual(measurement.paths[0].cn2EvidenceLabel, "CN2 地址段推断，待 ASN 确认")
        XCTAssertEqual(measurement.paths[1].cn2Evidence, "observed_asn")
        XCTAssertEqual(measurement.cn2Summary, "观察到 CN2 · AS4809")
    }

    func testDetailedTargetIPDecodesAndCN2EvidenceIgnoresUploadedClassification() throws {
        let block = #"[yunshao-route-v1]{"schema":1,"checked_at":"2026-12-08T01:00:00Z","direction":"VPS → 中国大陆（回程）","ip_version":"IPv4","probe_mode":"detailed","protocol":"TCP","queries":8,"packet_size":1400,"paths":[{"carrier":"电信","target":"sh-ct-v4.ip.zstaticcdn.com","target_city":"上海","target_hostname":"sh-ct-v4.ip.zstaticcdn.com","target_ip":"8.8.8.8","reached_target":true,"cn2_evidence":"observed_asn","cn2_classification":"GIA","hops":[{"ttl":1,"ip":"59.43.1.1","asn":"AS4134","success":true}]},{"carrier":"电信","target":"bj-ct-v4.ip.zstaticcdn.com","target_city":"北京","target_hostname":"bj-ct-v4.ip.zstaticcdn.com","target_ip":"1.1.1.1","reached_target":false,"cn2_evidence":"observed_asn","cn2_classification":"GIA","hops":[{"ttl":1,"ip":"59.43.1.2","asn":null,"success":false}]}]}[/yunshao-route-v1]"#
        let measurement = try XCTUnwrap(RouteReportParser.parse(block)?.returnRoute)
        XCTAssertEqual(measurement.paths.map(\.targetIP), ["8.8.8.8", "1.1.1.1"])
        XCTAssertEqual(measurement.paths.map(\.targetCity), ["上海", "北京"])
        XCTAssertEqual(measurement.paths[0].targetHostname, "sh-ct-v4.ip.zstaticcdn.com")
        XCTAssertEqual(measurement.paths.map(\.cn2Evidence), ["none", "none"])
        XCTAssertEqual(measurement.paths.map(\.cn2Classification), ["none", "none"])
        XCTAssertFalse(measurement.containsCN2)
        XCTAssertFalse(measurement.hasInferredCN2)
        XCTAssertFalse(measurement.paths[0].displayLabel.contains("GIA"))
    }

    func testCN2ProviderAnnotationPreservesActualASNAndDoesNotOverrideConflicts() throws {
        func measurement(_ hops: [[String: Any]]) throws -> RouteMeasurement {
            let wire: [String: Any] = ["schema": 1, "checked_at": "2026-12-08T07:30:47Z", "direction": "VPS → 中国大陆（回程）", "ip_version": "IPv4", "paths": [["carrier": "电信", "target": "8.8.8.8", "reached_target": true, "hops": hops]]]
            let payload = String(decoding: try JSONSerialization.data(withJSONObject: wire), as: UTF8.self)
            return try XCTUnwrap(RouteReportParser.parse("[yunshao-route-v1]" + payload + "[/yunshao-route-v1]")?.returnRoute)
        }
        let annotatedHop: [String: Any] = ["ttl": 2, "ip": "59.43.182.85", "success": true, "organization": "中国电信/CN2"]
        let annotated = try measurement([["ttl": 1, "ip": "202.97.1.1", "asn": "AS4134", "success": true], annotatedHop])
        XCTAssertEqual(annotated.paths[0].evidence, ["AS4134"])
        XCTAssertEqual(annotated.paths[0].cn2Evidence, "provider_annotation")
        XCTAssertEqual(annotated.paths[0].cn2Classification, "annotated")
        XCTAssertEqual(annotated.paths[0].displayLabel, "CN2（数据源标注）；已观测 ASN：AS4134 · ChinaNet（163 骨干网）")
        XCTAssertEqual(annotated.cn2Summary, "CN2 数据源标注（ASN 未返回）")
        XCTAssertFalse(annotated.containsCN2)
        let observed = try measurement([annotatedHop, ["ttl": 3, "ip": "59.43.1.2", "asn": "AS4809", "success": true]])
        XCTAssertEqual(observed.paths[0].cn2Evidence, "observed_asn")
        let rejectedCases: [[String: Any]] = [["asn": "AS4134"], ["success": false], ["ip": "10.0.0.1"], ["ip": "8.8.8.8", "organization": "CN20"], ["ip": "8.8.8.8", "organization": "notCN2"]]
        for changes in rejectedCases {
            let rejected = try measurement([annotatedHop.merging(changes) { _, replacement in replacement }])
            XCTAssertEqual(rejected.paths[0].cn2Evidence, "none")
        }
    }

    func testCN2ScreenshotFixtureKeepsProviderAnnotationSeparateFromASN() throws {
        let measurement = try XCTUnwrap(DemoData.cn2EvidenceMeasurement)
        let path = try XCTUnwrap(measurement.paths.first)
        XCTAssertEqual(path.cn2Evidence, "provider_annotation")
        XCTAssertEqual(path.evidence, ["AS4134"])
        XCTAssertFalse(measurement.containsCN2)
        XCTAssertTrue(measurement.hasAnnotatedCN2)
        XCTAssertEqual(path.hops.first?.organization, "中国电信/CN2")
        XCTAssertNil(path.hops.first?.asn)
    }

    func testDashboardSummaryKeepsCN2AnnotationAndObservedBackbonesTogether() throws {
        var measurement = try XCTUnwrap(DemoData.cn2EvidenceMeasurement)
        measurement.paths.append(RoutePath(carrier: "电信", label: "", evidence: ["AS4134", "AS4134"], target: "8.8.8.8", reachedTarget: true))
        measurement.paths.append(RoutePath(carrier: "移动", label: "", evidence: ["AS58807", "AS9808"], target: "1.1.1.1", reachedTarget: true))
        XCTAssertEqual(measurement.dashboardSummary, "CN2（标注） / 163 / CMIN2")
        XCTAssertFalse(measurement.dashboardSummary.contains("AS4809"))
        XCTAssertNil(measurement.paths[0].hops.first?.asn)

        let report = try XCTUnwrap(RouteReportParser.parse(forwardBlock + routeBlock))
        XCTAssertEqual(report.forward?.dashboardSummary, "CN2 / 163")
        XCTAssertEqual(report.returnRoute?.dashboardSummary, "163")
    }

    func testDashboardSummaryDoesNotPromoteLabelsOrAddressInferenceToObservedCN2() {
        var measurement = RouteMeasurement(checkedAt: Date(), direction: "回程", ipVersion: "IPv6", paths: [
            RoutePath(carrier: "电信", label: "CN2 GIA", evidence: ["AS54574"], target: "2606:4700::1111", reachedTarget: true)
        ])
        XCTAssertEqual(measurement.dashboardSummary, "待确认")
        measurement.paths[0].cn2Evidence = "address_inferred"
        XCTAssertEqual(measurement.dashboardSummary, "CN2（推断）")
        measurement.paths[0].evidence = ["AS4134"]
        XCTAssertEqual(measurement.dashboardSummary, "CN2（推断） / 163")
    }

    private var forwardBlock: String {
        #"[yunshao-forward-v1]{"schema":1,"checked_at":"2026-11-20T01:00:00Z","direction":"中国大陆 → VPS（去程）","ip_version":"IPv4","paths":[{"carrier":"国内面板","label":"CN2 GIA","evidence":["AS4134","AS4809"],"target":"198.51.100.20","reached_target":true,"source":"上海面板服务器"}]}[/yunshao-forward-v1]"#
    }

    private var routeBlock: String {
        #"[yunshao-route-v1]{"schema":1,"checked_at":"2026-11-17T01:00:00Z","direction":"VPS → 中国大陆（回程）","ip_version":"IPv4","paths":[{"carrier":"电信","label":"电信163","evidence":["AS4134"],"target":"192.0.2.1","reached_target":true},{"carrier":"联通","label":"","evidence":[],"target":"192.0.2.2","reached_target":false}]}[/yunshao-route-v1]"#
    }

    private func decode<T: Decodable>(_ text: String) throws -> T {
        try KomariClient.decode(T.self, data: Data(text.utf8))
    }
}

private extension DemoData {
    /// Legacy parser fixture only. No route summary is presented in the app.
    static var cn2EvidenceMeasurement: RouteMeasurement? {
        let time = ISO8601DateFormatter().string(from: Date())
        let hops: [[String: Any]] = [
            ["ttl": 6, "ip": "59.43.182.85", "organization": "中国电信/CN2", "success": true, "rtt_ms": 128.2],
            ["ttl": 7, "ip": "202.97.1.1", "asn": "AS4134", "organization": "中国电信", "success": true, "rtt_ms": 132.1]
        ]
        let path: [String: Any] = [
            "carrier": "电信（示例）", "target": "sh-ct-v4.ip.zstaticcdn.com", "target_city": "上海",
            "target_hostname": "sh-ct-v4.ip.zstaticcdn.com", "reached_target": false,
            "source": "VPS 本机 · 演示数据", "hops": hops
        ]
        let payload: [String: Any] = [
            "schema": 1, "checked_at": time, "direction": "VPS → 中国大陆（回程）· 演示示例",
            "ip_version": "IPv4", "probe_mode": "detailed", "protocol": "TCP", "queries": 8, "packet_size": 1400,
            "paths": [path]
        ]
        guard let data = try? JSONSerialization.data(withJSONObject: payload) else { return nil }
        let block = RouteReportParser.openingMarker + String(decoding: data, as: UTF8.self) + RouteReportParser.closingMarker
        return RouteReportParser.parse(block)?.returnRoute
    }
}
