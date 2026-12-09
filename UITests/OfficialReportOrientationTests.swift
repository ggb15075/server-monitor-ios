import XCTest
import UIKit

/// Opens an already saved public report in the actual App. No measurement or upload is started.
final class OfficialReportOrientationTests: XCTestCase {
    private let reportURL = "https://nodequality.com/r/l7fuYmrcQhZXGEm6psdDECdrKABkHUlU"

    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    func testOfficialReportFitsPortraitAndRestoresLandscape() throws {
        XCUIDevice.shared.orientation = .portrait
        let app = XCUIApplication()
        app.launchArguments = ["--official-report-preview"]
        app.launchEnvironment = [
            "NODEQUALITY_REPORT_URL": reportURL,
            "NODEQUALITY_REPORT_NODE_NAME": "3T · 已保存的官方报告",
            "NODEQUALITY_REPORT_DIAGNOSTICS": "1"
        ]
        app.launch()
        let observation = app.descendants(matching: .any)
            .matching(identifier: "official-report-scale-observation").firstMatch
        XCTAssertTrue(observation.waitForExistence(timeout: 180), "The actual WKWebView must publish its scale observation")

        var samples = [String: [String: Any]]()
        samples["portrait"] = try waitForObservation(observation, orientation: "portrait")
        try capture("RouteReport.png", observation: samples["portrait"]!)

        XCUIDevice.shared.orientation = .landscapeLeft
        samples["landscape"] = try waitForObservation(observation, orientation: "landscape")
        try capture("RouteReportLandscape.png", observation: samples["landscape"]!)

        let webView = app.webViews.firstMatch
        XCTAssertTrue(webView.waitForExistence(timeout: 10))
        webView.swipeLeft(velocity: .slow)
        samples["landscape_scrolled"] = try waitForObservation(observation, orientation: "landscape", scrolled: true)
        try capture("RouteReportLandscapeScrolled.png", observation: samples["landscape_scrolled"]!)

        // Rotate the same WKWebView back once more to detect stale landscape callbacks.
        XCUIDevice.shared.orientation = .portrait
        samples["portrait_restored"] = try waitForObservation(observation, orientation: "portrait")

        let data = try JSONSerialization.data(withJSONObject: samples, options: [.prettyPrinted, .sortedKeys])
        let attachment = XCTAttachment(data: data, uniformTypeIdentifier: "public.json")
        attachment.name = "OfficialReportScale-observations.json"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func capture(_ name: String, observation: [String: Any]) throws {
        let image = XCUIScreen.main.screenshot().image
        let pixels = try XCTUnwrap(image.cgImage, "The actual screen capture must contain pixels")
        let rawSize = CGSize(width: CGFloat(pixels.width) / image.scale,
                             height: CGFloat(pixels.height) / image.scale)
        let displaySize: CGSize
        switch image.imageOrientation {
        case .left, .leftMirrored, .right, .rightMirrored:
            displaySize = CGSize(width: rawSize.height, height: rawSize.width)
        default:
            displaySize = rawSize
        }
        // XCUIScreen can store landscape captures as portrait pixel data plus
        // UIImage orientation metadata. Draw the image using that metadata so
        // the exported PNG has canonical, upright pixels for OCR and geometry.
        let format = UIGraphicsImageRendererFormat()
        format.scale = image.scale
        format.opaque = true
        let upright = UIGraphicsImageRenderer(size: displaySize, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: displaySize))
        }
        let uprightPixels = try XCTUnwrap(upright.cgImage)
        let expectedPortrait = observation["orientation"] as? String == "portrait"
        XCTAssertEqual(uprightPixels.width < uprightPixels.height, expectedPortrait,
                       "Captured pixel orientation must agree with the real WKWebView observation")
        XCTAssertEqual(upright.imageOrientation, .up)
        let data = try XCTUnwrap(upright.pngData())
        let attachment = XCTAttachment(data: data, uniformTypeIdentifier: "public.png")
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    private func waitForObservation(_ element: XCUIElement, orientation: String,
                                    scrolled: Bool = false) throws -> [String: Any] {
        let deadline = Date().addingTimeInterval(180)
        var last = "No observation"
        repeat {
            if let value = element.value as? String,
               let data = value.data(using: .utf8),
               let record = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                last = value
                let zoom = (record["content_scale"] as? NSNumber)?.doubleValue ?? -1
                let width = (record["viewport_width"] as? NSNumber)?.doubleValue ?? 0
                let content = (record["content_css_width"] as? NSNumber)?.doubleValue ?? 0
                let offset = (record["horizontal_scroll_offset"] as? NSNumber)?.doubleValue ?? 0
                let portraitFits = zoom > 0 && zoom < 1 && abs(zoom - min(1, width / content)) < 0.015
                let scaleReady = orientation == "portrait" ? portraitFits : abs(zoom - 1) < 0.001
                let textLength = (record["report_text_length"] as? NSNumber)?.intValue ?? 0
                let stable = (record["stable_sample_count"] as? NSNumber)?.intValue ?? 0
                let nativeWidth = (record["native_frame_width"] as? NSNumber)?.doubleValue ?? 0
                let actualGeometry = abs(nativeWidth - width) < 1
                    && record["scale_method"] as? String == "native_view_transform"
                if record["ready"] as? Bool == true, record["orientation"] as? String == orientation,
                   record["url"] as? String == reportURL, scaleReady, actualGeometry,
                   textLength > 1000, stable >= 6, record["document_ready_state"] as? String == "complete",
                   !scrolled || offset > 10 {
                    return record
                }
            }
            Thread.sleep(forTimeInterval: 0.25)
        } while Date() < deadline
        XCTFail("Expected \(orientation), scrolled=\(scrolled): \(last)")
        throw NSError(domain: "OfficialReportOrientation", code: 1,
                      userInfo: [NSLocalizedDescriptionKey: last])
    }
}
