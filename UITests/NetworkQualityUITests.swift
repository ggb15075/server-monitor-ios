import XCTest
import UIKit

/// Local-only launch modes. The existing official report rotation suite covers the real WKWebView.
final class NetworkQualityUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
    }

    func testColdDashboardHidesPanelPlaceholdersAndRefreshesAfterHome() {
        let app = XCUIApplication()
        app.launchArguments = ["--test-dashboard-cold"]
        app.launch()
        let card = app.descendants(matching: .any).matching(identifier: "node-fixture").firstMatch
        let route = app.scrollViews["route-badges-fixture"].staticTexts["dashboard-return-route"]
        let refresh = app.buttons["刷新监控"]
        func checkNoPlaceholders(_ label: String) {
            for text in ["探针累计", "100 TiB", "含旧值", "待确认", "过期"] {
                XCTAssertFalse(label.contains(text), label)
            }
        }
        func expectNewReport(after previous: String) {
            let predicate = NSPredicate(format: "label BEGINSWITH %@ AND label ENDSWITH %@ AND label != %@",
                                        "回程 163-", "IPv4 三网", previous)
            let updated = XCTNSPredicateExpectation(predicate: predicate, object: route)
            XCTAssertEqual(XCTWaiter.wait(for: [updated], timeout: 10), .completed)
            checkNoPlaceholders(route.label)
        }

        // Metrics must render while both history and official reports are held back.
        XCTAssertTrue(card.waitForExistence(timeout: 10))
        let pending = card.label
        XCTAssertTrue(pending.contains("阿里云") && pending.contains("CPU"), pending)
        XCTAssertTrue(pending.contains("流量报告") && pending.contains("缓存 · 同步中"), pending)
        checkNoPlaceholders(pending)
        XCTAssertEqual(route.label, "回程同步中")
        app.buttons["fixture-release"].tap()

        expectNewReport(after: "")
        let history = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label CONTAINS %@", "最近记录"),
                                                object: card)
        XCTAssertEqual(XCTWaiter.wait(for: [history], timeout: 10), .completed)
        let ready = card.label
        XCTAssertTrue(ready.contains("累计流量") && ready.contains("6 MiB") && ready.contains("12 MiB"), ready)
        checkNoPlaceholders(ready)

        let initial = route.label
        XCUIDevice.shared.press(.home)
        let background = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            let state = app.state
            return state == .runningBackground || state == .runningBackgroundSuspended
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [background], timeout: 8), .completed)
        app.activate()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 10))
        expectNewReport(after: initial)
        let resumed = route.label
        XCTAssertTrue(refresh.isHittable && refresh.isEnabled)
        refresh.tap()
        expectNewReport(after: resumed)
        checkNoPlaceholders(card.label)
    }

    func testManualSpeedTabPreservesOtherTabsAndNeverSubmitsInDemo() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--demo-node-detail"]
        app.launch()
        let tabs = app.segmentedControls.firstMatch
        XCTAssertTrue(tabs.buttons["三网质量"].waitForExistence(timeout: 12))
        XCTAssertTrue(tabs.buttons["三网质量"].isSelected)
        let speed = tabs.buttons["单线程测速"]
        XCTAssertLessThan(tabs.buttons["三网质量"].frame.midX, speed.frame.midX)
        XCTAssertLessThan(speed.frame.midX, tabs.buttons["IP 质量"].frame.midX)
        speed.tap()
        let run = app.buttons["speedtest-run"]
        XCTAssertTrue(run.waitForExistence(timeout: 8))
        XCTAssertFalse(run.isEnabled)
        XCTAssertTrue(app.buttons["nodequality-report"].exists)
        let filter = app.buttons["speedtest-carrier-电信"]
        if !filter.isHittable { app.swipeUp() }
        XCTAssertTrue(filter.waitForExistence(timeout: 5))
        if filter.isHittable {
            filter.tap()
            XCTAssertTrue(filter.isSelected)
        }
    }

    func testDashboardShowsFullWidthCitiesWithTwoColumnsOfServersAndFujianProbes() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--demo"]
        app.launch()
        let elements = app.descendants(matching: .any)
        func element(_ id: String) -> XCUIElement { elements.matching(identifier: id).firstMatch }
        let losAngeles = element("city-美国 · 洛杉矶")
        XCTAssertTrue(losAngeles.waitForExistence(timeout: 10))
        let first = element("node-demo-los-angeles")
        XCTAssertTrue(first.isHittable)
        XCTAssertTrue(first.label.contains("HHost"))
        XCTAssertTrue(elements.matching(NSPredicate(format: "label CONTAINS %@", "福建探测")).firstMatch.exists)
        XCTAssertFalse(elements.matching(NSPredicate(format: "label CONTAINS %@", "广东电信")).firstMatch.exists)
        let screen = app.frame
        XCTAssertGreaterThan(losAngeles.frame.width, screen.width * 0.75)
        XCTAssertLessThanOrEqual(losAngeles.frame.maxY, first.frame.minY)
        let second = element("node-demo-los-angeles-2")
        assertPair(first.frame, second.frame, in: screen)
        XCTAssertTrue(second.isHittable)
        let quotaDescription = first.label
        XCTAssertTrue(quotaDescription.contains("流量配额"), quotaDescription)
        XCTAssertTrue(quotaDescription.contains("2.60 GiB / 373 GiB"), quotaDescription)
        XCTAssertFalse(second.label.contains("流量配额"))
        XCTAssertTrue(second.label.contains("估算用量"), second.label)
        XCTAssertTrue(second.label.contains("38.86 GB / 400 GB"), second.label)
        try capture("CityTrafficQuota.png")

        let sanJose = element("city-美国 · 圣何塞")
        scrollToHeader(sanJose, in: app)
        try capture("CityFourServers.png")
        let a = element("node-demo-san-jose").frame
        let b = element("node-demo-san-jose-2").frame
        let c = element("node-demo-san-jose-3").frame
        let d = element("node-demo-san-jose-4").frame
        XCTAssertLessThanOrEqual(sanJose.frame.maxY, a.minY)
        assertPair(a, b, in: screen)
        assertPair(c, d, in: screen)
        XCTAssertEqual(a.minX, c.minX, accuracy: 3)
        XCTAssertEqual(b.minX, d.minX, accuracy: 3)
        XCTAssertLessThanOrEqual(max(a.maxY, b.maxY), min(c.minY, d.minY))

        let shanghai = element("city-中国 · 上海")
        scrollToHeader(shanghai, in: app)
        try capture("CitySingleServer.png")
        let shanghaiNode = element("node-demo-shanghai")
        XCTAssertTrue(shanghaiNode.label.contains("累计流量"), shanghaiNode.label)
        XCTAssertTrue(shanghaiNode.label.contains("6 GiB") && shanghaiNode.label.contains("12 GiB"), shanghaiNode.label)
        XCTAssertFalse(shanghaiNode.label.contains("流量配额"))
        let single = shanghaiNode.frame
        let next = element("city-日本 · 东京").frame
        XCTAssertLessThanOrEqual(shanghai.frame.maxY, single.minY)
        XCTAssertEqual(single.minX, a.minX, accuracy: 3)
        XCTAssertEqual(single.width, a.width, accuracy: 3)
        XCTAssertLessThanOrEqual(single.maxX, screen.midX)
        XCTAssertLessThanOrEqual(single.maxY, next.minY)
        XCTAssertGreaterThan(next.width, screen.width * 0.75)
    }

    func testLiveDashboardKeepsFourSanJoseCardsResponsiveDuringRefreshes() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--demo-live"]
        app.launch()
        let elements = app.descendants(matching: .any)
        func element(_ id: String) -> XCUIElement { elements.matching(identifier: id).firstMatch }
        XCTAssertTrue(element("city-美国 · 洛杉矶").waitForExistence(timeout: 10))

        let sanJose = element("city-美国 · 圣何塞")
        let shanghai = element("city-中国 · 上海")
        let shanghaiCard = element("node-demo-shanghai")
        let sanJoseCardIDs = ["node-demo-san-jose", "node-demo-san-jose-2", "node-demo-san-jose-3",
                              "node-demo-san-jose-4"]
        let first = element(sanJoseCardIDs[0])
        let screen = app.frame
        func assertSanJoseCardsAreVisible() {
            for id in sanJoseCardIDs {
                let card = element(id)
                XCTAssertTrue(card.isHittable, id)
                XCTAssertTrue(screen.contains(card.frame), id)
            }
        }
        func scrollToShanghai() {
            let initialY = sanJose.frame.minY
            scrollToHeader(shanghai, in: app)
            XCTAssertTrue(shanghaiCard.isHittable)
            if sanJose.exists {
                XCTAssertLessThan(sanJose.frame.minY, initialY - 50, "Scrolling did not move the San Jose section")
            }
        }

        scrollToHeader(sanJose, in: app)
        assertSanJoseCardsAreVisible()
        assertCardMetricsChange(first)
        try capture("CityFourServersLive.png")

        for _ in 0..<2 {
            scrollToShanghai()
            let initialY = shanghai.frame.minY
            scrollToHeader(sanJose, in: app, missingHeaderDelta: -0.4)
            assertSanJoseCardsAreVisible()
            if shanghai.exists {
                XCTAssertGreaterThan(shanghai.frame.minY, initialY + 50, "Scrolling did not return to San Jose")
            }
        }

        first.tap()
        let detail = app.navigationBars["SJC · Edge 01"]
        XCTAssertTrue(detail.waitForExistence(timeout: 8))
        let back = detail.buttons.firstMatch
        XCTAssertTrue(back.isHittable)
        back.tap()
        XCTAssertTrue(app.navigationBars["云哨"].waitForExistence(timeout: 8))
        scrollToHeader(sanJose, in: app)
        assertSanJoseCardsAreVisible()
        assertCardMetricsChange(first)
        scrollToShanghai()
    }

    func testLiveDashboardAndDetailResumeAfterReturningFromHome() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--demo-live", "--demo-lifecycle"]
        app.launch()
        let elements = app.descendants(matching: .any)
        func element(_ id: String) -> XCUIElement { elements.matching(identifier: id).firstMatch }
        let lifecycle = element("demo-lifecycle")
        let home = XCUIApplication(bundleIdentifier: "com.apple.springboard")
        func readLifecycle() throws -> DemoLifecycleSample {
            let value = lifecycle.value
            return try XCTUnwrap(DemoLifecycleSample(value), "Invalid demo lifecycle observation: \(String(describing: value))")
        }
        func returnFromHome() throws -> DemoLifecycleSample {
            let before = try readLifecycle()
            XCTAssertTrue(before.active, "Expected an active in-app scene before pressing Home")
            XCUIDevice.shared.press(.home)
            XCTAssertTrue(home.wait(for: .runningForeground, timeout: 15), "Home screen never became active")
            app.activate()
            XCTAssertTrue(app.wait(for: .runningForeground, timeout: 10))
            // The simulated process state can lag SpringBoard. Observe real UIKit callbacks
            // in the same app process; activating a relaunched process must not pass.
            let returned = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
                guard let after = DemoLifecycleSample(lifecycle.value) else { return false }
                return after.active && after.background > before.background && after.foreground > before.foreground
            }, object: nil)
            let result = XCTWaiter.wait(for: [returned], timeout: 12)
            let after = try readLifecycle()
            XCTAssertEqual(after.nonce, before.nonce, "activate() relaunched the app instead of resuming it")
            XCTAssertEqual(result, .completed,
                           "Missing UIKit lifecycle callbacks (background \(before.background) → \(after.background), foreground \(before.foreground) → \(after.foreground), active \(after.active))")
            return after
        }
        let first = element("node-demo-san-jose")
        let refresh = app.buttons["刷新监控"]
        func checkDashboard() {
            XCTAssertTrue(app.navigationBars["云哨"].waitForExistence(timeout: 8))
            for suffix in ["", "-2", "-3", "-4"] {
                let card = element("node-demo-san-jose" + suffix)
                XCTAssertTrue(card.isHittable, "Expected the same visible San Jose cards after resuming")
            }
            // Check automatic polling before manual refresh can change the demo values.
            assertCardMetricsChange(first)
            XCTAssertTrue(refresh.isEnabled && refresh.isHittable)
            refresh.tap()
            assertCardMetricsChange(first)
        }

        XCTAssertTrue(element("city-美国 · 洛杉矶").waitForExistence(timeout: 10))
        XCTAssertTrue(lifecycle.waitForExistence(timeout: 8))
        scrollToHeader(element("city-美国 · 圣何塞"), in: app)
        XCTAssertTrue(first.isHittable)
        _ = try returnFromHome()
        checkDashboard()
        try capture("CityForeground.png")

        first.tap()
        let detail = app.navigationBars["SJC · Edge 01"]
        XCTAssertTrue(detail.waitForExistence(timeout: 8))
        let detailCPU = element("detail-live-cpu")
        XCTAssertTrue(detailCPU.waitForExistence(timeout: 8))
        let resumed = try returnFromHome()
        XCTAssertTrue(detail.waitForExistence(timeout: 8))
        let visibleCPU = detailCPU.label
        XCTAssertTrue(visibleCPU.contains("%"), visibleCPU)
        let cpuUpdate = XCTNSPredicateExpectation(predicate: NSPredicate(format: "label CONTAINS %@ AND label != %@",
                                                                          "%", visibleCPU), object: detailCPU)
        XCTAssertEqual(XCTWaiter.wait(for: [cpuUpdate], timeout: 10), .completed,
                       "The detail CPU metric did not update after resuming")
        XCTAssertGreaterThan(try readLifecycle().demoTick, resumed.demoTick,
                             "Demo polling did not advance while the detail stayed open")
        XCTAssertTrue(detail.buttons.firstMatch.isHittable)
        detail.buttons.firstMatch.tap()
        checkDashboard()
    }

    private struct DemoLifecycleSample {
        let nonce: UUID
        let foreground: Int
        let background: Int
        let active: Bool
        let demoTick: Int

        init?(_ value: Any?) {
            guard let raw = value as? String else { return nil }
            let fields = raw.split(separator: "|", omittingEmptySubsequences: false)
            guard fields.count == 5, let nonce = UUID(uuidString: String(fields[0])),
                  let foreground = Int(fields[1]), let background = Int(fields[2]),
                  fields[3] == "0" || fields[3] == "1", let demoTick = Int(fields[4]) else { return nil }
            self.nonce = nonce
            self.foreground = foreground
            self.background = background
            self.active = fields[3] == "1"
            self.demoTick = demoTick
        }
    }

    func testDashboardRouteBadgesScrollHorizontallyAndAllowVerticalScrolling() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--demo"]
        app.launch()
        let strip = app.scrollViews["route-badges-demo-los-angeles"]
        XCTAssertTrue(strip.waitForExistence(timeout: 10))
        let inbound = strip.staticTexts["dashboard-return-route"]
        // The demo node has a legacy forward block. Only its measured return route belongs here.
        XCTAssertFalse(strip.staticTexts["dashboard-forward-route"].exists)
        XCTAssertTrue(inbound.label.hasPrefix("回程 "))
        XCTAssertTrue(inbound.label.contains("163→4837"))
        XCTAssertTrue(inbound.label.contains("IPv4 三网"))

        let initialX = inbound.frame.minX
        let startX = strip.coordinate(withNormalizedOffset: CGVector(dx: 0.92, dy: 0.5))
        let endX = strip.coordinate(withNormalizedOffset: CGVector(dx: 0.08, dy: 0.5))
        for _ in 0..<4 where inbound.frame.minX >= initialX - 10 {
            startX.press(forDuration: 0.1, thenDragTo: endX, withVelocity: .fast, thenHoldForDuration: 0.15)
        }
        XCTAssertLessThan(inbound.frame.minX, initialX - 10, "The long return label must scroll horizontally")
        XCTAssertFalse(strip.staticTexts.matching(NSPredicate(format: "label CONTAINS %@", "去程")).firstMatch.exists)
        XCTAssertTrue(app.navigationBars["云哨"].exists)
        try capture("CityRouteBadges.png")

        let initialY = strip.frame.midY
        let startY = strip.coordinate(withNormalizedOffset: CGVector(dx: 0.65, dy: 0.5))
        startY.press(forDuration: 0.1, thenDragTo: startY.withOffset(CGVector(dx: 0, dy: -140)),
                     withVelocity: .slow, thenHoldForDuration: 0.3)
        XCTAssertTrue(strip.exists)
        XCTAssertLessThan(strip.frame.midY, initialY - 50)
        XCTAssertTrue(app.navigationBars["云哨"].exists)
    }

    private func assertCardMetricsChange(_ card: XCUIElement) {
        let initialLabel = card.label
        let update = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            card.exists && card.isHittable && card.label != initialLabel
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [update], timeout: 8), .completed,
                       "Visible live demo card did not receive a metric update")
    }

    private func assertPair(_ left: CGRect, _ right: CGRect, in screen: CGRect) {
        XCTAssertEqual(left.minY, right.minY, accuracy: 3)
        XCTAssertGreaterThan(left.width, screen.width * 0.35)
        XCTAssertEqual(left.width, right.width, accuracy: 3)
        XCTAssertLessThanOrEqual(left.maxX, screen.midX)
        XCTAssertGreaterThanOrEqual(right.minX, screen.midX)
    }

    private func scrollToHeader(_ header: XCUIElement, in app: XCUIApplication, missingHeaderDelta: CGFloat = 0.4) {
        // A long flick may skip a lazy section. Drag from the gutter and hold
        // before releasing, then correct for the collapsing navigation title.
        let height = app.frame.height
        for _ in 0..<6 {
            let delta = header.exists ? header.frame.minY / height - 0.16 : missingHeaderDelta
            if abs(delta) < 0.035 { break }
            let start = app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: delta > 0 ? 0.82 : 0.26))
            let end = start.withOffset(CGVector(dx: 0, dy: -min(0.52, max(-0.45, delta)) * height))
            start.press(forDuration: 0.1, thenDragTo: end, withVelocity: .slow, thenHoldForDuration: 0.3)
        }
        XCTAssertTrue(header.exists)
        XCTAssertTrue(app.frame.contains(header.frame))
        XCTAssertGreaterThan(header.frame.width, app.frame.width * 0.75)
    }

    private func capture(_ name: String) throws {
        let data = try XCTUnwrap(XCUIScreen.main.screenshot().image.pngData())
        let attachment = XCTAttachment(data: data, uniformTypeIdentifier: "public.png")
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    func testDashboardSearchAndOnlineFilterRemoveEmptyCities() {
        let app = XCUIApplication()
        app.launchArguments = ["--demo"]
        app.launch()
        let search = app.textFields.firstMatch
        XCTAssertTrue(search.waitForExistence(timeout: 10))
        search.tap()
        search.typeText("SJC")
        let elements = app.descendants(matching: .any)
        XCTAssertTrue(elements.matching(identifier: "node-demo-san-jose").firstMatch.waitForExistence(timeout: 5))
        XCTAssertFalse(elements.matching(identifier: "city-美国 · 洛杉矶").firstMatch.exists)
        XCTAssertFalse(elements.matching(identifier: "city-中国 · 上海").firstMatch.exists)
        app.buttons["清空搜索"].tap()
        XCTAssertTrue(elements.matching(identifier: "city-美国 · 洛杉矶").firstMatch.waitForExistence(timeout: 5))

        search.tap()
        search.typeText("Singapore")
        let offline = elements.matching(identifier: "node-demo-singapore").firstMatch
        XCTAssertTrue(offline.waitForExistence(timeout: 5))
        app.buttons["仅显示在线服务器"].tap()
        XCTAssertTrue(app.staticTexts["没有匹配的服务器"].waitForExistence(timeout: 5))
        XCTAssertFalse(offline.exists)
        app.buttons["显示所有服务器"].tap()
        XCTAssertTrue(offline.waitForExistence(timeout: 5))
    }

    func testOnlyTwoNetworkTabsAndOneIndependentNodeQualityEntry() {
        let app = XCUIApplication()
        app.launchArguments = ["--demo-node-detail"]
        app.launch()
        let report = app.buttons["nodequality-report"]
        let tabs = app.segmentedControls.firstMatch
        XCTAssertTrue(app.buttons["tcp-point-天津/移动"].waitForExistence(timeout: 12))
        XCTAssertTrue(report.isEnabled)
        XCTAssertEqual(app.buttons.matching(identifier: "nodequality-report").count, 1)
        XCTAssertLessThan(report.frame.maxY, tabs.frame.minY)
        XCTAssertEqual(tabs.buttons.count, 3)
        XCTAssertTrue(tabs.buttons["三网质量"].isSelected)
        XCTAssertFalse(app.staticTexts["线路实测"].exists)
        XCTAssertFalse(app.buttons["nodequality-run"].isEnabled)
        XCTAssertFalse(app.buttons["tcp-run"].isEnabled)
        tabs.buttons["IP 质量"].tap()
        XCTAssertTrue(app.buttons["ip-quality-run"].waitForExistence(timeout: 5))
        XCTAssertTrue(report.isHittable)
        report.tap()
        XCTAssertTrue(app.buttons["完成"].waitForExistence(timeout: 5))
        XCTAssertFalse(app.webViews.firstMatch.exists, "Demo data must not load a third-party webpage")
        app.buttons["完成"].tap()
        XCTAssertTrue(tabs.buttons["IP 质量"].waitForExistence(timeout: 5))
        XCTAssertTrue(tabs.buttons["IP 质量"].isSelected)
    }

    func testDashboardOpensTCPQualityAndExportsAllFilteredPoints() {
        let app = XCUIApplication()
        app.launchArguments = ["--demo"]
        app.launch()
        let summary = app.descendants(matching: .any).matching(identifier: "tcp-summary-demo-los-angeles").firstMatch
        XCTAssertTrue(app.navigationBars["云哨"].waitForExistence(timeout: 10) || summary.exists)
        for _ in 0..<3 where !summary.isHittable { app.swipeUp() }
        XCTAssertTrue(summary.isHittable)
        summary.tap()
        let tianjin = app.buttons["tcp-point-天津/移动"]
        XCTAssertTrue(tianjin.waitForExistence(timeout: 10))
        XCTAssertTrue(app.staticTexts["天津 · 三网对比"].exists)
        app.buttons["tcp-band-零丢包"].tap()
        XCTAssertFalse(tianjin.exists)
        app.buttons["tcp-band-超过 20%"].tap()
        XCTAssertTrue(tianjin.waitForExistence(timeout: 5))
        let full = app.buttons["tcp-full"]
        for _ in 0..<3 where !full.isHittable { app.swipeUp() }
        full.tap()
        let export = app.buttons["tcp-export"]
        XCTAssertTrue(export.waitForExistence(timeout: 5))
        export.tap()
        XCTAssertTrue(app.buttons["分享"].waitForExistence(timeout: 15))
    }
}
