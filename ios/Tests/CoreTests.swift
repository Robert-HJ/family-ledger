import Foundation
import XCTest
@testable import LedgerCore

final class CoreTests: XCTestCase {
    func testServerAddressAcceptsAnHTTPSOriginOnly() throws {
        XCTAssertEqual(try ServerAddress("house.example.org:443").url.absoluteString, "https://house.example.org:443")
        for unsafe in ["http://house.example.org", "https://user:pwd@house.example.org",
                       "https://house.example.org/api", "https://house.example.org/?key=test",
                       "ftp://house.example.org", "https://house.example.org#fragment"] {
            XCTAssertThrowsError(try ServerAddress(unsafe), unsafe)
        }
        XCTAssertNoThrow(try ServerAddress("http://localhost:8000", allowLocalHTTP: true))
        XCTAssertThrowsError(try ServerAddress("http://localhost:8000", allowLocalHTTP: false))
    }

    func testKoreanDateAndYearBoundary() throws {
        let utc = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-30T16:00:00Z"))
        XCTAssertEqual(LedgerCalendar.day(utc), "2026-12-01")
        XCTAssertTrue(LedgerCalendar.dayTitle(utc).contains("12월"))
        XCTAssertEqual(LedgerCalendar.month(LedgerCalendar.shift(utc, months: 1)), "2027-01")
    }

    func testCalendarIncludesEmptyLeapDayAndPadsCompleteWeeks() throws {
        let february = try XCTUnwrap(LedgerCalendar.parseDay("2028-02-10"))
        let weeks = LedgerCalendar.weeks(in: february)
        XCTAssertEqual(weeks.map(\.count), [7, 7, 7, 7, 7])
        XCTAssertNil(weeks[0][0])
        XCTAssertEqual(weeks[0][2].map(LedgerCalendar.day), "2028-02-01")
        XCTAssertEqual(weeks[4][2].map(LedgerCalendar.day), "2028-02-29")
        XCTAssertNil(weeks[4][3])
        XCTAssertEqual(weeks.flatMap { $0 }.compactMap { $0 }.count, 29)
    }

    func testSelectedDayPrefillsNewDraftAndRemainsSelectedAfterSaving() throws {
        let today = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-06"))
        let monthEnd = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        let nextDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-12-01"))
        var period = LedgerPeriod(now: today)
        XCTAssertEqual(period.newEntryDate(now: today), today)

        period.select(monthEnd)
        let draft = EntryDraft(date: period.newEntryDate(now: today))
        XCTAssertEqual(draft.date, monthEnd)
        XCTAssertEqual(period.newEntryDate(now: today, usingSelectedDay: false), today)
        period.recordSave(on: draft.date, selectingDay: true)
        XCTAssertEqual(period.selectedDay, monthEnd)
        XCTAssertEqual(period.key, "2026-11")

        period.recordSave(on: nextDay, selectingDay: true)
        XCTAssertEqual(period.selectedDay, nextDay)
        XCTAssertEqual(period.key, "2026-12")
        period.shiftMonth(by: 1)
        XCTAssertNil(period.selectedDay)
        XCTAssertEqual(LedgerCalendar.day(period.newEntryDate(now: today)), "2027-01-01")
    }

    func testWonFormattingAndTransactionSigns() {
        XCTAssertEqual(LedgerAmount.won(0), "0원")
        XCTAssertEqual(LedgerAmount.won(-1_234_567), "−1,234,567원")
        XCTAssertEqual(LedgerAmount.transaction(10_000, kind: .income), "+10,000원")
        XCTAssertEqual(LedgerAmount.transaction(10_000, kind: .expense), "−10,000원")
        XCTAssertEqual(LedgerAmount.transaction(10_000, kind: .refund), "+10,000원")
        XCTAssertEqual(LedgerAmount.transaction(10_000, kind: .cardPayment), "10,000원")
    }

    func testEditingRetainsTransactionDateAndDoesNotSendClientID() throws {
        let raw = #"{"id":"e","transaction_date":"2026-12-31","kind":"transfer","amount_krw":9000,"category":"이체","account":"은행","counter_account":"저축","memo":"월말","author_id":"a","author_name":"하나"}"#
        let entry = try LedgerJSON.decoder.decode(LedgerEntry.self, from: Data(raw.utf8))
        var draft = EntryDraft(entry: entry)
        draft.amountText = "12,000"
        let payload = try draft.payload(forUpdate: true)
        XCTAssertEqual(payload.transactionDate, "2026-12-31")
        XCTAssertEqual(payload.counterAccount, "저축")
        XCTAssertEqual(payload.amountKrw, 12_000)
        XCTAssertNil(payload.clientId)
    }

    func testEntryAndSummaryMatchServerJSON() throws {
        let raw = #"{"id":"e","transaction_date":"2026-12-01","kind":"refund","amount_krw":10000,"category":"식비","account":"카드","counter_account":"","memo":"","author_id":"a","author_name":"하나"}"#
        let entry = try LedgerJSON.decoder.decode(LedgerEntry.self, from: Data(raw.utf8))
        XCTAssertEqual(entry.amountKrw, 10000)
        XCTAssertEqual(entry.kind, .refund)
        let summary = Data(#"{"transaction_count":1,"income_krw":0,"net_expense_krw":-10000,"transfers_krw":0}"#.utf8)
        XCTAssertEqual(try LedgerJSON.decoder.decode(MonthSummary.self, from: summary).netExpenseKrw, -10000)
    }

    func testDraftRetryKeepsClientIDAndTransferHasDestination() throws {
        var draft = EntryDraft()
        draft.amountText = "10,000"
        draft.kind = .transfer
        draft.account = "은행"
        draft.counterAccount = "은행"
        XCTAssertThrowsError(try draft.payload())
        draft.counterAccount = "저축"
        let savedDraft = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        XCTAssertEqual(try draft.payload().clientId, try savedDraft.payload().clientId)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: LedgerJSON.encoder.encode(savedDraft.payload())) as? [String:Any])
        XCTAssertEqual(body["counter_account"] as? String, "저축")
        XCTAssertEqual(body["amount_krw"] as? Int, 10000)
        XCTAssertEqual(body["client_id"] as? String, draft.clientId)
    }
}
