import XCTest
import UIKit

/// Local-only launch modes. The existing official report rotation suite covers the real WKWebView.
final class NetworkQualityUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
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
        assertPair(first.frame, element("node-demo-los-angeles-2").frame, in: screen)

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
        let single = element("node-demo-shanghai").frame
        let next = element("city-日本 · 东京").frame
        XCTAssertLessThanOrEqual(shanghai.frame.maxY, single.minY)
        XCTAssertEqual(single.minX, a.minX, accuracy: 3)
        XCTAssertEqual(single.width, a.width, accuracy: 3)
        XCTAssertLessThanOrEqual(single.maxX, screen.midX)
        XCTAssertLessThanOrEqual(single.maxY, next.minY)
        XCTAssertGreaterThan(next.width, screen.width * 0.75)
    }

    private func assertPair(_ left: CGRect, _ right: CGRect, in screen: CGRect) {
        XCTAssertEqual(left.minY, right.minY, accuracy: 3)
        XCTAssertGreaterThan(left.width, screen.width * 0.35)
        XCTAssertEqual(left.width, right.width, accuracy: 3)
        XCTAssertLessThanOrEqual(left.maxX, screen.midX)
        XCTAssertGreaterThanOrEqual(right.minX, screen.midX)
    }

    private func scrollToHeader(_ header: XCUIElement, in app: XCUIApplication) {
        // A long flick may skip a lazy section. Drag from the gutter and hold
        // before releasing, then correct for the collapsing navigation title.
        let height = app.frame.height
        for _ in 0..<6 {
            let delta = header.exists ? header.frame.minY / height - 0.16 : 0.4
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
        XCTAssertEqual(tabs.buttons.count, 2)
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
