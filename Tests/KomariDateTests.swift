import XCTest
@testable import ServerMonitor

final class KomariDateTests: XCTestCase {
    func testWholeAndFractionalTimesPreserveOffsets() throws {
        let reference = Date(timeIntervalSince1970: 0)
        XCTAssertEqual(KomariDate.parse("1970-01-01T00:00:00Z"), reference)
        XCTAssertEqual(KomariDate.parse("1969-12-31T19:00:00-05:00"), reference)
        XCTAssertEqual(KomariDate.parse("1970-01-01T08:00:00.125+08:00"),
                       reference.addingTimeInterval(0.125))
        let precise = try XCTUnwrap(KomariDate.parse("1970-01-01T00:00:00.123456789Z"))
        XCTAssertEqual(precise.timeIntervalSince1970, 0.123456789, accuracy: 0.001)
    }

    func testMissingAndSentinelDatesStayUnknownAfterSuccessfulParse() {
        XCTAssertNotNil(KomariDate.parse("2026-12-18T01:02:03.125Z"))
        XCTAssertNil(KomariDate.parse(nil))
        XCTAssertNil(KomariDate.parse(""))
        XCTAssertNil(KomariDate.parse("0001-01-01T00:00:00Z"))
        XCTAssertNil(KomariDate.parse("0001-01-01T00:00:00.123+08:00"))
        XCTAssertNil(KomariDate.parse("invalid"))
    }

    func testConcurrentRefreshesKeepMixedTimestampsIndependent() async {
        let samples: [(String, Date?)] = [
            ("1970-01-01T08:00:01.125+08:00", Date(timeIntervalSince1970: 1.125)),
            ("1970-01-01T00:00:02Z", Date(timeIntervalSince1970: 2)),
            ("invalid", nil),
            ("1970-01-01T00:00:00.5Z", Date(timeIntervalSince1970: 0.5))
        ]
        await withTaskGroup(of: Bool.self) { group in
            for start in 0..<6 {
                group.addTask {
                    for index in 0..<1_000 {
                        let (text, expected) = samples[(start + index) % samples.count]
                        guard KomariDate.parse(text) == expected else { return false }
                    }
                    return true
                }
            }
            for await matched in group { XCTAssertTrue(matched) }
        }
    }
}
