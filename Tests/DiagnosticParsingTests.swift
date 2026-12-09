import XCTest
@testable import ServerMonitor

final class DiagnosticParsingTests: XCTestCase {
    func testOfficialReportPageFitsPortraitAndRestoresNativeLandscapeScale() {
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 1_000, viewportSize: CGSize(width: 390, height: 844)), 0.39, accuracy: 0.001)
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 390, viewportSize: CGSize(width: 390, height: 844)), 1)
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 300, viewportSize: CGSize(width: 390, height: 844)), 1)
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 1_000, viewportSize: CGSize(width: 844, height: 390)), 1)
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 0, viewportSize: CGSize(width: 390, height: 844)), 1)
    }

    func testOfficialReportPageScaleRejectsInvalidMeasurementsAndDoesNotEnlargeSquareViewport() {
        let portrait = CGSize(width: 390, height: 844)
        for width in [CGFloat(-1), .nan, .infinity] {
            XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: width, viewportSize: portrait), 1)
        }
        for size in [CGSize.zero, CGSize(width: 390, height: 0),
                     CGSize(width: CGFloat.nan, height: 844), CGSize(width: 390, height: CGFloat.infinity)] {
            XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 1_000, viewportSize: size), 1)
        }
        XCTAssertEqual(OfficialReportPageScale.factor(contentWidth: 1_000, viewportSize: CGSize(width: 600, height: 600)), 1)
    }

#if DEBUG
    func testOfficialReportPreviewRequiresExplicitFlagAndTrustedEnvironmentURL() throws {
        XCTAssertFalse(OfficialReportPreview.isRequested(["ServerMonitor", "--demo-route-report"]))
        XCTAssertTrue(OfficialReportPreview.isRequested(["ServerMonitor", "--official-report-preview"]))
        let valid = "https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"
        let job = try XCTUnwrap(OfficialReportPreview.job(environment: ["NODEQUALITY_REPORT_URL": valid]))
        XCTAssertTrue(job.hasFullReport)
        XCTAssertEqual(job.officialReportURL?.absoluteString, valid)
        XCTAssertNil(job.reportDataUrl)
        XCTAssertNil(OfficialReportPreview.job(environment: [:]))
        XCTAssertNil(OfficialReportPreview.job(environment: ["NODEQUALITY_REPORT_URL": "https://evil.example/r/0123456789abcdefghijklmnopqrstuv"]))
    }
#endif

    @MainActor
    func testDemoReportConnectionIsReadyBeforeViewAndStableAcrossRepeatedSceneState() async throws {
        let suite = "NodeQualityTests-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = MonitorStore(defaults: defaults, demo: true)
        XCTAssertTrue(store.isDemo)
        XCTAssertFalse(store.nodes.isEmpty)
        let connection = store.connectionID
        store.setActive(false)
        store.setActive(true)
        store.setActive(true)
        XCTAssertEqual(store.connectionID, connection)
        let demoJob = DemoData.routeReportJob()
        XCTAssertNil(demoJob.officialReportURL)
        XCTAssertFalse(demoJob.hasFullReport)
        store.setActive(false)
        XCTAssertNotEqual(store.connectionID, connection)
        let inactiveConnection = store.connectionID
        store.setActive(false)
        XCTAssertEqual(store.connectionID, inactiveConnection)
        store.disconnect()
        XCTAssertNotEqual(store.connectionID, inactiveConnection)
    }

    func testCompleteReportReferenceIsSingleNodeQualityResultRatherThanRouteJobs() throws {
        let full = #"{"id":"full","uuid":"ali","direction":"nodequality","status":"succeeded","report_url":"/api/yunshao/routes/reports/full","official_report_url":"https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"}"#
        let response: RouteStatusResponse = try diagnostic(#"{"status":"success","can_run":true,"jobs":[{"id":"route","uuid":"ali","direction":"return","status":"succeeded","report_url":"/api/yunshao/routes/reports/route"}],"nodequality_available":true,"full_report": "# + full + "}")
        XCTAssertEqual(response.nodequalityAvailable, true)
        XCTAssertEqual(response.completeReport(nodeID: "ali")?.id, "full")
        XCTAssertNil(response.completeReport(nodeID: "another-node"))
        var routeOnly = response
        routeOnly.fullReport?.direction = "return"
        XCTAssertNil(routeOnly.completeReport(nodeID: "ali"))
        routeOnly.fullReport = nil
        XCTAssertNil(routeOnly.completeReport(nodeID: "ali"))
        XCTAssertEqual(response.jobs.first?.direction, "return")
    }

    func testOfficialReportURLRejectsLookalikesCredentialsAndNonReportPaths() throws {
        let valid = "https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"
        XCTAssertEqual(OfficialNodeQualityReport.resolve(valid)?.absoluteString, valid)
        for invalid in ["http://nodequality.com/r/0123456789abcdefghijklmnopqrstuv",
                        "HTTPS://nodequality.com/r/0123456789abcdefghijklmnopqrstuv",
                        "https://NODEQUALITY.com/r/0123456789abcdefghijklmnopqrstuv",
                        "https://nodequality.com.evil.example/r/0123456789abcdefghijklmnopqrstuv",
                        "https://www.nodequality.com/r/0123456789abcdefghijklmnopqrstuv",
                        "https://user:password@nodequality.com/r/0123456789abcdefghijklmnopqrstuv",
                        "https://nodequality.com:443/r/0123456789abcdefghijklmnopqrstuv",
                        valid + "?token=secret", valid + "#fragment", valid + "/",
                        valid + "\n", " " + valid,
                        "https://nodequality.com/r/short", "https://nodequality.com/r/0123456789abcdefghijklmnopqrstu_",
                        "https://nodequality.com/r/%30123456789abcdefghijklmnopqrstuv",
                        "/api/yunshao/routes/reports/full"] {
            XCTAssertNil(OfficialNodeQualityReport.resolve(invalid), invalid)
        }
    }

    func testOfficialReportAvailabilityIgnoresExpiredLocalJSONLink() throws {
        var job: RouteJob = try plain(#"{"id":"full","uuid":"ali","direction":"nodequality","status":"succeeded","official_report_url":"https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv","report_expires_at":"2000-01-01T00:00:00Z"}"#)
        XCTAssertTrue(job.hasFullReport)
        XCTAssertNil(job.reportDataUrl)
        XCTAssertTrue(job.isReportExpired())
        job.officialReportUrl = "https://evil.example/r/0123456789abcdefghijklmnopqrstuv"
        XCTAssertFalse(job.hasFullReport)
        job.officialReportUrl = "https://nodequality.com/r/0123456789abcdefghijklmnopqrstuv"
        job.status = "failed"
        XCTAssertFalse(job.hasFullReport)
        job.status = "succeeded"; job.direction = "return"
        XCTAssertFalse(job.hasFullReport)
    }

    func testQualityResponseKeepsProviderEvidenceZeroFalseAndUnknownSeparate() throws {
        let response: IPQualityResponse = try diagnostic(qualityResponse)
        let node = try XCTUnwrap(response.nodes["ali"])
        let address = try XCTUnwrap(node.addresses.first)
        let native = try XCTUnwrap(address.sources["native"])
        let risk = try XCTUnwrap(address.sources["risk"])
        XCTAssertTrue(response.canRun)
        XCTAssertEqual(response.configured?.proxycheck, true)
        XCTAssertEqual(address.version, 4)
        XCTAssertEqual(native.source, "IPPure")
        XCTAssertEqual(native.data?.score, 0)
        XCTAssertEqual(native.data?.residential, false)
        XCTAssertNil(native.data?.broadcast)
        XCTAssertNil(native.data?.hosting)
        XCTAssertEqual(risk.source, "Proxycheck")
        XCTAssertEqual(risk.data?.score, 66)
        XCTAssertEqual(risk.data?.vpn, true)
        XCTAssertEqual(risk.data?.proxy, false)
        XCTAssertNil(risk.data?.residential)
        XCTAssertEqual(risk.data?.typeTitle, "住宅（Residential）")
        XCTAssertEqual(response.schedule?.timezone, "Asia/Shanghai")
        XCTAssertEqual(response.schedule?.intervalSeconds, 3600)
        XCTAssertEqual(response.schedule?.nextRunAt, "2026-12-07T16:00:00Z")
        XCTAssertNil(response.schedule?.dailyAt)
    }

    func testMalformedFlagsRemainUnknownWithoutDiscardingOtherMeasurements() throws {
        let value: IPQualityData = try plain(#"{"score":60,"proxy":"no","vpn":0,"hosting":null,"residential":1,"broadcast":"false","country":" 美国 ","asn":"as15169"}"#)
        XCTAssertEqual(value.score, 60)
        XCTAssertNil(value.proxy)
        XCTAssertNil(value.vpn)
        XCTAssertNil(value.hosting)
        XCTAssertNil(value.residential)
        XCTAssertNil(value.broadcast)
        XCTAssertEqual(value.country, "美国")
        XCTAssertEqual(value.asn, "AS15169")
    }

    func testAbsentNullAndInvalidScoresNeverBecomeZero() throws {
        for value in ["{}", #"{"score":null}"#, #"{"score":true}"#,
                      #"{"score":"0"}"#, #"{"score":-1}"#, #"{"score":101}"#] {
            let data: IPQualityData = try plain(value)
            XCTAssertNil(data.score, value)
        }
        let zero: IPQualityData = try plain(#"{"score":0,"proxy":false}"#)
        XCTAssertEqual(zero.score, 0)
        XCTAssertEqual(zero.proxy, false)
        XCTAssertNil(zero.residential)
        XCTAssertEqual(DiagnosticStatus.flag(false), "否")
        XCTAssertEqual(DiagnosticStatus.flag(nil), "未知")
        XCTAssertEqual(DiagnosticStatus.score(nil), "未知")
        XCTAssertTrue(DiagnosticStatus.score(zero.score).hasSuffix("/100"))
    }

    func testFailedSourceRetainsPriorEvidenceAndItsOriginalSuccessTime() throws {
        let source: IPQualitySource = try plain(#"{"status":"error","source":"IPPure","checked_at":"2026-12-07T15:01:00Z","last_success_at":"2026-12-07T14:00:00Z","stale":true,"message":"上游查询失败","data":{"ip":"203.0.113.10","score":0,"residential":false,"broadcast":false}}"#)
        XCTAssertTrue(source.hasData)
        XCTAssertEqual(source.statusTitle, "检测失败")
        XCTAssertEqual(source.lastSuccessAt, "2026-12-07T14:00:00Z")
        XCTAssertEqual(source.data?.score, 0)
        XCTAssertEqual(source.data?.broadcast, false)
        XCTAssertTrue(source.isStale(at: try date("2026-12-07T15:01:00Z")))
    }

    func testSourceAgeUsesLastSuccessRatherThanLatestFailedAttempt() throws {
        let source: IPQualitySource = try plain(#"{"status":"queued","checked_at":"2026-12-07T15:29:59Z","last_success_at":"2026-12-07T14:00:00Z","stale":false,"data":{"score":12}}"#)
        XCTAssertTrue(source.hasData)
        XCTAssertFalse(source.isStale(at: try date("2026-12-07T15:30:00Z")))
        XCTAssertTrue(source.isStale(at: try date("2026-12-07T15:30:01Z")))
    }

    func testUnverifiedOrMismatchedNativeValuesAreNotDisplayableEvidence() throws {
        for status in ["awaiting_agent", "ip_mismatch", "error", "queued"] {
            let source: IPQualitySource = try plain("{\"status\":\"\(status)\",\"data\":{\"score\":60,\"residential\":false}}")
            XCTAssertFalse(source.hasData, status)
        }
        let unknown: IPQualitySource = try plain(#"{"status":"awaiting_agent","data":null,"stale":false}"#)
        XCTAssertFalse(unknown.hasData)
        XCTAssertFalse(unknown.isStale(at: Date()))
    }

    func testNativeQueueDoesNotBlockIndependentCentralQualityRefresh() throws {
        let text = qualityResponse.replacingOccurrences(of: #""source":"IPPure","status":"ok""#,
                                                        with: #""source":"IPPure","status":"awaiting_agent""#)
        let response: IPQualityResponse = try diagnostic(text)
        let node = try XCTUnwrap(response.nodes["ali"])
        XCTAssertEqual(node.addresses.first?.sources["native"]?.status, "awaiting_agent")
        XCTAssertEqual(node.status, "completed")
        XCTAssertFalse(node.isBusy)
        let pending: IPQualityNode = try plain(#"{"uuid":"ali","status":"queued","addresses":[]}"#)
        XCTAssertTrue(pending.isBusy)
    }

    func testMaskedAddressAndUnavailableProviderDoNotInventQualityValues() throws {
        let response: IPQualityResponse = try diagnostic(#"{"status":"success","can_run":false,"nodes":{"private":{"uuid":"private","status":"no_address","addresses":[],"checked_at":null,"last_success_at":null,"history":[],"message":"面板未公开公网地址"}},"configured":{"proxycheck":false}}"#)
        let node = try XCTUnwrap(response.nodes["private"])
        XCTAssertFalse(response.canRun)
        XCTAssertEqual(response.configured?.proxycheck, false)
        XCTAssertTrue(node.addresses.isEmpty)
        XCTAssertNil(node.lastSuccessAt)
        XCTAssertEqual(node.statusTitle, "暂无可查询公网 IP")
    }

    func testRouteProgressDecodesWithoutChangingOldJobCompatibility() throws {
        let job: RouteJob = try plain(#"{"id":"long","uuid":"3t","direction":"return","status":"running","stage":"upload_pending","progress":100,"elapsed_seconds":1840,"heartbeat_at":"2026-12-08T07:30:00Z","hard_deadline":"2026-12-08T07:45:00Z"}"#)
        XCTAssertTrue(job.isActive)
        XCTAssertEqual(job.stageTitle, "等待上传结果")
        XCTAssertEqual(job.progressTitle, "100%")
        XCTAssertEqual(job.elapsedTitle, "已用 30 分 40 秒")
        XCTAssertEqual(job.heartbeatAt, "2026-12-08T07:30:00Z")
        let legacy: RouteJob = try plain(#"{"id":"old","uuid":"3t","direction":"return","status":"succeeded"}"#)
        XCTAssertNil(legacy.stageTitle)
        XCTAssertNil(legacy.elapsedTitle)
        XCTAssertFalse(legacy.isActive)
    }

    func testCompletedRouteJobCarriesReportLinkAndExpiry() throws {
        let job: RouteJob = try plain(#"{"id":"report","uuid":"ali","direction":"return","status":"succeeded","report_id":"rpt_abc-123","report_url":"/api/yunshao/routes/reports/rpt_abc-123","report_data_url":"/api/yunshao/routes/reports/rpt_abc-123/data","report_expires_at":"2026-12-08T16:00:00Z"}"#)
        XCTAssertTrue(job.hasReport)
        XCTAssertEqual(job.reportId, "rpt_abc-123")
        XCTAssertEqual(job.reportUrl, "/api/yunshao/routes/reports/rpt_abc-123")
        XCTAssertEqual(job.reportDataUrl, "/api/yunshao/routes/reports/rpt_abc-123/data")
        XCTAssertFalse(job.isReportExpired(at: try date("2026-12-08T15:59:59Z")))
        XCTAssertTrue(job.isReportExpired(at: try date("2026-12-08T16:00:00Z")))
    }


    func testRouteJobsKeepDirectionStatusAndWorkerTimestampIndependent() throws {
        let response: RouteStatusResponse = try diagnostic(routeResponse)
        XCTAssertTrue(response.canRun)
        XCTAssertEqual(response.workerLastSeen, "2026-12-07T15:00:01Z")
        XCTAssertEqual(response.jobs.map(\.directionTitle), ["去程", "回程", "回程", "去程"])
        XCTAssertEqual(response.jobs.map(\.isActive), [true, true, false, false])
        XCTAssertEqual(response.jobs.map(\.statusTitle), ["已排队", "检测中", "检测失败", "已完成"])
        XCTAssertEqual(response.jobs[2].error, "节点未领取任务，请检查采集服务后重试。")
        XCTAssertNil(response.jobs[0].startedAt)
        XCTAssertNotNil(response.jobs[1].startedAt)
        XCTAssertEqual(response.schedule?.dailyAt, "08:00")
        XCTAssertEqual(response.schedule?.enabled, true)
        XCTAssertNil(response.schedule?.intervalSeconds)
    }

    func testQualityEnqueueResponseSeparatesCentralAndNativeCounts() throws {
        let response: IPQualityRunResponse = try diagnostic(#"{"status":"success","queued":0,"native_queued":1}"#)
        XCTAssertEqual(response.queued, 0)
        XCTAssertEqual(response.nativeQueued, 1)
        let oldResponse: IPQualityRunResponse = try diagnostic(#"{"status":"success","queued":1}"#)
        XCTAssertEqual(oldResponse.queued, 1)
        XCTAssertNil(oldResponse.nativeQueued)
    }

    func testDiagnosticErrorAndLoginHTMLCannotMasqueradeAsSuccessfulResults() {
        for text in ["<html>login</html>", #"{"status":"error","can_run":true,"nodes":{}}"#,
                     #"{"can_run":true,"nodes":{}}"#,
                     #"{"status":"success","can_run":"true","nodes":{}}"#] {
            XCTAssertThrowsError(try KomariClient.decodeDiagnostic(IPQualityResponse.self, data: Data(text.utf8)), text)
        }
    }

    func testRichRouteEvidenceComesFromRespondingPublicHopsAndPreservesLoops() throws {
        let remark = #"[yunshao-forward-v1]{"schema":1,"checked_at":"2026-12-07T15:00:00Z","direction":"中国大陆 → VPS（去程）","ip_version":"IPv4","paths":[{"carrier":"国内","label":"商家声称 CN2 GIA","target":"8.8.8.8","reached_target":true,"source":"上海面板服务器","evidence":["AS4809"],"hops":[{"ttl":1,"ip":"10.0.0.1","asn":"AS4809","rtt_ms":0,"success":true},{"ttl":2,"ip":"8.8.4.4","asn":"AS15169","organization":"Google","rtt_ms":0,"success":true},{"ttl":3,"ip":"1.1.1.1","asn":"AS13335","organization":"Cloudflare","rtt_ms":12.5,"success":true},{"ttl":4,"ip":null,"asn":"AS4134","rtt_ms":null,"success":false},{"ttl":5,"ip":"8.8.8.8","asn":"AS15169","organization":"Google","rtt_ms":18.5,"success":true}]}]}[/yunshao-forward-v1]"#
        let measurement = try XCTUnwrap(RouteReportParser.parse(remark)?.forward)
        let path = try XCTUnwrap(measurement.paths.first)
        XCTAssertEqual(path.hops.count, 5)
        XCTAssertNil(path.hops[0].asn)
        XCTAssertEqual(path.hops[1].rttMilliseconds, 0)
        XCTAssertFalse(path.hops[3].success)
        XCTAssertNil(path.hops[3].asn)
        XCTAssertNil(path.hops[3].rttMilliseconds)
        XCTAssertEqual(path.evidence, ["AS15169", "AS13335", "AS15169"])
        XCTAssertFalse(measurement.containsCN2)
        XCTAssertEqual(path.source, "上海面板服务器")
        XCTAssertTrue(path.asnSummary.contains("AS15169 · Google"))
        XCTAssertTrue(path.asnSummary.contains("AS13335 · Cloudflare"))
        XCTAssertFalse(path.asnSummary.contains("AS4809"))
    }

    func testMultipathRespondersAtSameTTLAndFailedRouteErrorRemainVisible() throws {
        let remark = #"[yunshao-route-v1]{"schema":1,"checked_at":"2026-12-07T15:00:00Z","direction":"VPS → 中国大陆（回程）","ip_version":"IPv4","paths":[{"carrier":"联通","target":"8.8.8.8","reached_target":false,"error":"目标未响应","hops":[{"ttl":2,"ip":"1.1.1.1","asn":"AS13335","rtt_ms":3.5,"success":true},{"ttl":2,"ip":"1.0.0.1","asn":"AS13335","rtt_ms":null,"success":true},{"ttl":3,"ip":"100.64.0.1","asn":"AS4809","rtt_ms":1,"success":true},{"ttl":4,"ip":"192.0.2.1","asn":"AS4134","rtt_ms":1,"success":true}]}]}[/yunshao-route-v1]"#
        let path = try XCTUnwrap(RouteReportParser.parse(remark)?.returnRoute?.paths.first)
        XCTAssertEqual(path.hops.map(\.ttl), [2, 2, 3, 4])
        XCTAssertEqual(path.hops[0].rttMilliseconds, 3.5)
        XCTAssertNil(path.hops[1].rttMilliseconds)
        XCTAssertNil(path.hops[2].asn)
        XCTAssertNil(path.hops[3].asn)
        XCTAssertEqual(path.evidence, ["AS13335"])
        XCTAssertEqual(path.error, "目标未响应")
        XCTAssertFalse(path.reachedTarget)
    }

    func testLegacyEvidencePreservesRevisitedASNWithoutInferringItFromLabels() throws {
        let remark = #"[yunshao-route-v1]{"schema":1,"checked_at":"2026-12-07T15:00:00Z","direction":"VPS → 中国大陆（回程）","ip_version":"IPv4","paths":[{"carrier":"电信","label":"CN2 GIA","evidence":["AS4134","AS4134","AS15169","AS4134"],"target":"8.8.8.8","reached_target":true}]}[/yunshao-route-v1]"#
        let measurement = try XCTUnwrap(RouteReportParser.parse(remark)?.returnRoute)
        XCTAssertEqual(measurement.paths.first?.evidence, ["AS4134", "AS15169", "AS4134"])
        XCTAssertTrue(try XCTUnwrap(measurement.paths.first).hops.isEmpty)
        XCTAssertFalse(measurement.containsCN2)
    }

    private func diagnostic<T: Decodable>(_ text: String) throws -> T {
        try KomariClient.decodeDiagnostic(T.self, data: Data(text.utf8))
    }

    private func plain<T: Decodable>(_ text: String) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(T.self, from: Data(text.utf8))
    }

    private func date(_ text: String) throws -> Date {
        try XCTUnwrap(KomariDate.parse(text))
    }

    private var qualityResponse: String {
        #"{"status":"success","can_run":true,"configured":{"proxycheck":true},"nodes":{"ali":{"uuid":"ali","status":"completed","addresses":[{"ip":"203.0.113.10","version":4,"status":"completed","checked_at":"2026-12-07T15:00:00Z","last_success_at":"2026-12-07T15:00:00Z","sources":{"geo":{"source":"ipwho.is","status":"ok","data":{"country":"中国","country_code":"CN","region":"上海","city":"上海","asn":"AS64500","isp":"Example Network","organization":"Example Network"},"stale":false},"network":{"source":"RIPEstat","status":"ok","data":{"prefix":"203.0.113.0/24","asns":["AS64500"]},"stale":false},"risk":{"source":"Proxycheck","status":"ok","data":{"score":66,"proxy":false,"vpn":true,"hosting":true,"type":"Residential","provider":"Example"},"checked_at":"2026-12-07T15:00:00Z","last_success_at":"2026-12-07T15:00:00Z","stale":false},"native":{"source":"IPPure","status":"ok","data":{"ip":"203.0.113.10","score":0,"residential":false,"broadcast":null},"checked_at":"2026-12-07T15:00:00Z","last_success_at":"2026-12-07T15:00:00Z","stale":false}}}],"checked_at":"2026-12-07T15:00:00Z","last_success_at":"2026-12-07T15:00:00Z","history":[]}},"schedule":{"timezone":"Asia/Shanghai","interval_seconds":3600,"next_run_at":"2026-12-07T16:00:00Z"}}"#
    }

    private var routeResponse: String {
        #"{"status":"success","can_run":true,"worker_last_seen":"2026-12-07T15:00:01Z","workers":{"ali":{"last_seen":"2026-12-07T15:00:01Z"}},"jobs":[{"id":"one","uuid":"ali","direction":"forward","status":"queued","trigger":"manual","created_at":"2026-12-07T15:00:00Z","started_at":null,"finished_at":null,"error":null},{"id":"two","uuid":"ali","direction":"return","status":"running","trigger":"manual","created_at":"2026-12-07T15:00:00Z","started_at":"2026-12-07T15:00:01Z","finished_at":null,"error":null},{"id":"three","uuid":"ali","direction":"return","status":"failed","trigger":"scheduled","created_at":"2026-12-06T00:00:00Z","started_at":null,"finished_at":"2026-12-07T00:00:01Z","error":"节点未领取任务，请检查采集服务后重试。"},{"id":"four","uuid":"ali","direction":"forward","status":"succeeded","trigger":"scheduled","created_at":"2026-12-06T00:00:00Z","started_at":"2026-12-06T00:00:01Z","finished_at":"2026-12-06T00:01:00Z","error":null}],"schedule":{"timezone":"Asia/Shanghai","daily_at":"08:00","enabled":true,"next_run_at":"2026-12-08T00:00:00Z"}}"#
    }
}
