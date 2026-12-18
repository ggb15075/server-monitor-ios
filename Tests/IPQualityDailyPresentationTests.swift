import Foundation
import XCTest
@testable import ServerMonitor

final class IPQualityDailyPresentationTests: XCTestCase {
    func testDailyScheduleHonorsDailyFreshnessWithoutMaskingServerStale() throws {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let schedule = try decoder.decode(DiagnosticSchedule.self, from: Data(#"{"enabled":true,"interval_seconds":86400,"daily_at":"10:00","timezone":"Asia/Shanghai"}"#.utf8))
        XCTAssertEqual(schedule.ipQualityScheduleLabel, "自动检测：每天 北京时间 10:00")
        let source = try decoder.decode(IPQualitySource.self, from: Data(#"{"source":"geo","status":"ok","stale":false,"checked_at":"2026-12-18T02:00:00Z"}"#.utf8))
        let checked = try XCTUnwrap(KomariDate.parse("2026-12-18T02:00:00Z"))
        XCTAssertTrue(source.isStale(at: checked.addingTimeInterval(2 * 3600)))
        XCTAssertFalse(source.isStale(at: checked.addingTimeInterval(24 * 3600), maximumAge: schedule.ipQualityMaximumAge))
        XCTAssertTrue(source.isStale(at: checked.addingTimeInterval(25 * 3600 + 1), maximumAge: schedule.ipQualityMaximumAge))
    }
}
