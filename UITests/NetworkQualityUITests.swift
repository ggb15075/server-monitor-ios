import XCTest
import UIKit

/// Local-only launch modes. The existing official report rotation suite covers the real WKWebView.
final class NetworkQualityUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
        XCUIDevice.shared.orientation = .portrait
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
