import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import XCTest
@testable import LedgerCore

final class CoreTests: XCTestCase {
    func testAccountReconciliationUsesTheLinkedBankAndExactSignedAmounts() throws {
        let json = #"{"as_of":"2026-10-31","assets":[{"name":"통장","kind":"bank","balance_krw":500000,"balance_krw_exact":"500000"},{"name":"체크카드","kind":null,"balance_krw":0,"linked_bank_account":"통장"},{"name":"신용카드","kind":"credit_card","balance_krw":50000}]}"#
        let snapshot = try LedgerJSON.decoder.decode(AssetSnapshot.self, from: Data(json.utf8))
        XCTAssertEqual(Set(snapshot.reconcilableAssets.map(\.name)), Set(["통장", "체크카드"]))
        let comparison = try snapshot.reconcile(account: "체크카드", observed: "450,000")
        XCTAssertEqual(comparison.ledgerAccount, "통장")
        XCTAssertEqual(comparison.ledgerBalance, 500_000)
        XCTAssertEqual(comparison.difference, -50_000)
        XCTAssertEqual(try snapshot.reconcile(account: "통장", observed: "-1").difference, -500_001)
        XCTAssertThrowsError(try snapshot.reconcile(account: "통장", observed: "500000.5"))
        XCTAssertThrowsError(try snapshot.reconcile(account: "신용카드", observed: "50000"))
    }

    func testContributionRetryPreservesTheReviewedPayloadAndRequestID() throws {
        let date = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        let draft = ContributionDraft(date: date, amount: "300,000", personalAccount: "개인", sharedAccount: "공용")
        let attempt = try draft.review(householdID: "shared", householdName: "가상 공동 장부", editing: nil)
        let saved = try LedgerJSON.encoder.encode(attempt)
        let retry = try LedgerJSON.decoder.decode(ContributionAttempt.self, from: saved)
        XCTAssertEqual(retry, attempt)
        XCTAssertEqual(retry.sharedHouseholdName, "가상 공동 장부")
        XCTAssertNotEqual(try draft.review(householdID: "shared", editing: nil).clientId, retry.clientId)
        XCTAssertEqual(retry.values.amountKrw, 300_000)
        XCTAssertEqual(retry.values.transactionDate, "2026-11-30")
        XCTAssertThrowsError(try ContributionDraft(date: date, amount: "30.5", personalAccount: "개인", sharedAccount: "공용")
            .review(householdID: "shared", editing: nil))
    }

    func testScheduleDecodesLegacyRowsAndCapturesExactAuthorPreview() throws {
        let row = #"{"id":"plan", "author_id":"writer", "name":"월말 이체", "mode":"monthly", "kind":"transfer", "amount_krw":8999999999999999, "category":"이체", "account":"현금", "counter_account":"통장", "start_date":"2016-01-31", "count":null, "posted_count":2, "due_count":121, "active":true, "next_date":"2016-03-31", "next_amount_krw":8999999999999999}"#
        for extra in ["", #", "posting":null"#] {
            let legacy = try LedgerJSON.decoder.decode(LedgerSchedule.self, from: Data((row.dropLast() + extra + "}").utf8))
            XCTAssertEqual(legacy.dueCount, 121)
            XCTAssertNil(legacy.confirmation(for: "writer"))
        }
        let posting = #", "posting":{"through_count":122, "count":120, "first_date":"2016-03-31", "last_date":"2026-02-28", "amount_krw":"1079999999999999880"}}"#
        let schedule = try LedgerJSON.decoder.decode(LedgerSchedule.self, from: Data((row.dropLast() + posting).utf8))
        XCTAssertNil(schedule.confirmation(for: "another-member"))
        let confirmation = try XCTUnwrap(schedule.confirmation(for: "writer"))
        XCTAssertEqual(confirmation.preview.throughCount, 122)
        XCTAssertEqual(confirmation.preview.count, 120)
        XCTAssertEqual(confirmation.preview.firstDate, "2016-03-31")
        XCTAssertEqual(confirmation.preview.lastDate, "2026-02-28")
        XCTAssertEqual(confirmation.preview.amountTitle, "1,079,999,999,999,999,880원")
    }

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

    func testRecoveryLinkUsesSameHTTPSOriginAndNoCredentials() throws {
        XCTAssertEqual(try ServerAddress("https://ledger.example.test:8443/").recoveryURL?.absoluteString,
                       "https://ledger.example.test:8443/tools/#recover")
        XCTAssertNil(try ServerAddress("http://localhost:8000", allowLocalHTTP: true).recoveryURL)
    }

    func testUnansweredDepartureEndsLocalSessionAndRequiresSignIn() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [DroppedDepartureResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)
        let storage = try XCTUnwrap(client.session.configuration.httpCookieStorage)
        for name in ["family_session", "other_cookie"] {
            let cookie = try XCTUnwrap(HTTPCookie(properties: [
                .domain: "ledger.example.test", .path: "/", .name: name, .value: "synthetic",
            ]))
            storage.setCookie(cookie)
        }
        let outcome = try await client.leaveHousehold(password: "synthetic password")
        XCTAssertEqual(outcome, .requiresSignIn)
        XCTAssertEqual(storage.cookies(for: address.url)?.map(\.name), ["other_cookie"])
    }

    func testBlankInviteCannotFallBackToCreatingAHousehold() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SignupResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)
        do {
            _ = try await client.register(email: "committed@example.test", password: "test-password", name: "구성원",
                                          household: "가상 장부", invite: " \t\n ")
            XCTFail("A blank invitation reached the registration endpoint.")
        } catch let failure as LedgerMessage {
            XCTAssertEqual(failure.message, "초대 코드를 입력하세요.")
        }
    }

    func testSignupKeepsDefinitiveRejectionSeparateFromUnknownOutcome() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SignupResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)
        do {
            _ = try await client.register(email: "rejected@example.test", password: "test-password", name: "구성원",
                                          household: "", invite: "test-invite")
            XCTFail("A rejected invitation was accepted.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 422)
            XCTAssertEqual(failure.message, "초대 코드를 확인하세요.")
        }

        for scenario in ["dropped", "unavailable", "invalid"] {
            do {
                _ = try await client.register(email: "\(scenario)@example.test", password: "test-password",
                                              name: "구성원", household: "", invite: "test-invite")
                XCTFail("An unconfirmed registration returned a user (\(scenario)).")
            } catch {
                XCTAssertEqual(error.localizedDescription, "가입 결과를 확인하지 못했습니다.", scenario)
            }
        }
    }

    func testSignupAcceptsOnlyAUsableProfileForTheSubmittedAccountAndHouseholdChoice() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SignupResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)
        for scenario in ["missing-user", "missing-household", "blank-household", "blank-name", "wrong-role", "wrong-email"] {
            do {
                _ = try await client.register(email: "\(scenario)@example.test", password: "test-password",
                                              name: "구성원", household: .join(invite: "test-invite"))
                XCTFail("An unusable registration profile was accepted (\(scenario)).")
            } catch SignupFailure.outcomeUnknown {}
        }

        // The expected forms are produced by Python str.casefold(), as on the API.
        for (input, normalized) in [("Straße@EXAMPLE.TEST", "strasse@example.test"),
                                    ("ꭰ@EXAMPLE.TEST", "Ꭰ@example.test"),
                                    ("ᲀ@EXAMPLE.TEST", "в@example.test"),
                                    ("ΟΣ@EXAMPLE.TEST", "οσ@example.test"),
                                    ("İ@EXAMPLE.TEST", "i\u{0307}@example.test")] {
            let profile = try await client.register(email: input, password: "test-password",
                                                    name: "구성원", household: .join(invite: "test-invite"))
            XCTAssertEqual(profile.email, normalized)
        }
    }

    func testLoginRequiresAUsableProfileForTheSubmittedAccount() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [SignupResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)

        for email in ["wrong-email@example.test", "missing-household@example.test", "invalid-role@example.test",
                      "ı@example.test", "café@example.test", "a+b@example.test"] {
            do {
                _ = try await client.login(email: email, password: "test-password")
                XCTFail("An unusable login profile was accepted (\(email)).")
            } catch is LedgerMessage {}
        }
        let profile = try await client.login(email: "ꭰ@EXAMPLE.TEST", password: "test-password")
        XCTAssertEqual(profile.email, "Ꭰ@example.test")
    }

    func testKoreanDateAndYearBoundary() throws {
        let utc = try XCTUnwrap(ISO8601DateFormatter().date(from: "2026-11-30T16:00:00Z"))
        XCTAssertEqual(LedgerCalendar.day(utc), "2026-12-01")
        XCTAssertTrue(LedgerCalendar.dayTitle(utc).contains("12월"))
        XCTAssertEqual(LedgerCalendar.month(LedgerCalendar.shift(utc, months: 1)), "2027-01")
    }

    func testRecordedTimeUsesSeoulAndLeavesLegacyValuesUnknown() throws {
        let legacy = #"{"id":"e","transaction_date":"2026-11-01","kind":"expense","amount_krw":1000,"category":"식비","account":"현금","author_id":"a","author_name":"가족"}"#
        let cases: [(String, String?)] = [
            ("", nil),
            (#", "recorded_at": null"#, nil),
            (#", "recorded_at": "2026-11-30T23:42:00.123Z""#, "2026. 12. 1. 08:42:00"),
            (#", "recorded_at": "2026-11-30T23:42:00Z""#, "2026. 12. 1. 08:42:00"),
            (#", "recorded_at": "unavailable""#, nil),
        ]
        for (extra, expected) in cases {
            let data = Data((legacy.dropLast() + extra + "}").utf8)
            let entry = try LedgerJSON.decoder.decode(LedgerEntry.self, from: data)
            XCTAssertEqual(entry.recordedAtTitle, expected)
            XCTAssertEqual(entry.transactionDate, "2026-11-01")
        }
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

    func testMonthlySnapshotUsesUnfilteredCategoryPathResponse() async throws {
        let address = try ServerAddress("https://ledger.example.test")
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [MonthEntriesResponse.self]
        let client = LedgerAPI(address: address, configuration: configuration)
        let requestsBefore = MonthEntriesResponse.requests

        let november = try await client.monthSnapshot(month: "2026-11")
        XCTAssertEqual(november.month, "2026-11")
        XCTAssertEqual(november.entries.map(\.id), ["income", "expense", "refund", "transfer", "payment"])
        XCTAssertEqual(november.summary.incomeKrw, 95_000)
        XCTAssertEqual(november.summary.netExpenseKrw, 32_500)
        XCTAssertEqual(november.summary.transfersKrw, 14_000)
        XCTAssertEqual(november.summary.transactionCount, 5)
        let november29 = try XCTUnwrap(november.dayTotals["2026-11-29"])
        XCTAssertEqual(november29.transactionCount, 1)
        XCTAssertEqual(november29.incomeKrw, 95_000)
        XCTAssertEqual(november29.netExpenseKrw, 0)
        XCTAssertEqual(november29.transfersKrw, 0)
        let november30 = try XCTUnwrap(november.dayTotals["2026-11-30"])
        XCTAssertEqual(november30.transactionCount, 4)
        XCTAssertEqual(november30.incomeKrw, 0)
        XCTAssertEqual(november30.netExpenseKrw, 32_500)
        XCTAssertEqual(november30.transfersKrw, 14_000)
        XCTAssertNil(november.dayTotals["2026-11-28"])
        XCTAssertEqual(MonthEntriesResponse.requests - requestsBefore, 1)
        let category = try XCTUnwrap(LedgerExpenseCategory.grouped(november.entries).first)
        XCTAssertEqual(category.id, "먹거리")
        let matching = category.selection(account: "카드", child: "먹거리 > 시장", query: "장보기")
        XCTAssertEqual(matching.entries.map(\.id), ["expense"])
        XCTAssertEqual(matching.netExpenseKrw, 35_000)
        XCTAssertEqual(november.summary.netExpenseKrw, 32_500)
        XCTAssertEqual(november.dayTotals["2026-11-30"]?.netExpenseKrw, 32_500)

        let december = try await client.monthSnapshot(month: "2026-12")
        XCTAssertEqual(december.month, "2026-12")
        XCTAssertTrue(december.entries.isEmpty)
        XCTAssertEqual(december.summary.transactionCount, 0)
        XCTAssertEqual(december.summary.incomeKrw, 0)
        XCTAssertEqual(december.summary.netExpenseKrw, 0)
        XCTAssertEqual(december.summary.transfersKrw, 0)
        XCTAssertTrue(december.dayTotals.isEmpty)

        do {
            _ = try await client.monthSnapshot(month: "2027-01")
            XCTFail("An HTTP error produced a snapshot.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 401)
        }
        XCTAssertEqual(MonthEntriesResponse.requests - requestsBefore, 3)
    }

    func testHomeRejectsLateMonthResponsesAfterTheSessionOrViewChanges() throws {
        let address = try ServerAddress("https://ledger.example.test")
        let client = LedgerAPI(address: address, configuration: .ephemeral)
        let replacementClient = LedgerAPI(address: address, configuration: .ephemeral)
        let user = LedgerUser(id: "account", name: "하나", email: "account@example.test", householdId: "home",
                              householdName: "가족 장부", role: "owner")
        let otherUser = LedgerUser(id: "new-account", name: "두리", email: "other@example.test", householdId: "home",
                                   householdName: "가족 장부", role: "member")
        let otherHousehold = LedgerUser(id: user.id, name: user.name, email: user.email, householdId: "new-home",
                                        householdName: "다른 장부", role: "member")
        let scope = LedgerMonthLoadScope(client: client, user: user, month: "2026-11")
        var refresh = LedgerMonthRefresh()

        XCTAssertNil(refresh.begin(scope, ifCurrent: scope))
        refresh.setVisible(true)
        let original = try XCTUnwrap(refresh.begin(scope, ifCurrent: scope))
        XCTAssertTrue(refresh.accepts(original, current: scope))

        let differentScopes: [LedgerMonthLoadScope?] = [
            LedgerMonthLoadScope(client: replacementClient, user: user, month: scope.month),
            LedgerMonthLoadScope(client: client, user: otherUser, month: scope.month),
            LedgerMonthLoadScope(client: client, user: otherHousehold, month: scope.month),
            LedgerMonthLoadScope(client: client, user: user, month: "2026-12"),
            nil,
        ]
        for current in differentScopes {
            XCTAssertFalse(refresh.accepts(original, current: current))
            XCTAssertNil(refresh.begin(scope, ifCurrent: current))
        }

        let latest = try XCTUnwrap(refresh.begin(scope, ifCurrent: scope))
        XCTAssertFalse(refresh.accepts(original, current: scope))
        XCTAssertTrue(refresh.accepts(latest, current: scope))
        refresh.setVisible(false)
        XCTAssertFalse(refresh.accepts(latest, current: scope))
        refresh.setVisible(true)
        XCTAssertFalse(refresh.accepts(latest, current: scope))
    }

    func testMonthAndCategoryTotalsPreserveWonDigitsBeyondIntMax() throws {
        let rows = try LedgerJSON.decoder.decode([LedgerEntry].self, from: Data(#"""
        [
          {"id":"income","transaction_date":"2026-12-01","kind":"income","amount_krw":8999999999999999,"category":"수입","account":"현금","author_id":"a","author_name":"하나"},
          {"id":"expense","transaction_date":"2026-12-01","kind":"expense","amount_krw":8999999999999999,"category":"식비","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"transfer","transaction_date":"2026-12-01","kind":"transfer","amount_krw":8999999999999999,"category":"","account":"현금","author_id":"a","author_name":"하나"},
          {"id":"refund","transaction_date":"2026-12-01","kind":"refund","amount_krw":7,"category":"식비","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"payment","transaction_date":"2026-12-01","kind":"card_payment","amount_krw":8,"category":"","account":"현금","author_id":"a","author_name":"하나"},
          {"id":"larger-refund","transaction_date":"2026-12-01","kind":"refund","amount_krw":8999999999999999,"category":"식비","account":"카드","author_id":"a","author_name":"하나"}
        ]
        """#.utf8))
        let manyRows = Array(repeating: rows.prefix(3), count: 1025).flatMap { $0 } + rows[3..<5]
        let snapshot = LedgerMonthSnapshot(month: "2026-12", entries: manyRows)
        XCTAssertEqual(snapshot.summary.transactionCount, 3077)
        XCTAssertEqual(LedgerAmount.won(snapshot.summary.incomeKrw), "9,224,999,999,999,998,975원")
        XCTAssertEqual(LedgerAmount.won(snapshot.summary.netExpenseKrw), "9,224,999,999,999,998,968원")
        XCTAssertEqual(LedgerAmount.won(snapshot.summary.transfersKrw), "9,224,999,999,999,998,983원")
        let day = try XCTUnwrap(snapshot.dayTotals["2026-12-01"])
        XCTAssertEqual(LedgerAmount.won(day.incomeKrw), "9,224,999,999,999,998,975원")
        XCTAssertEqual(LedgerAmount.won(day.netExpenseKrw), "9,224,999,999,999,998,968원")
        XCTAssertEqual(LedgerAmount.won(day.transfersKrw), "9,224,999,999,999,998,983원")
        let category = try XCTUnwrap(LedgerExpenseCategory.grouped(snapshot.entries).first)
        XCTAssertEqual(LedgerAmount.won(category.netExpenseKrw), "9,224,999,999,999,998,968원")
        XCTAssertEqual(LedgerAmount.won(category.selection(account: "카드").netExpenseKrw), "9,224,999,999,999,998,968원")

        let refunds = Array(repeating: rows[5], count: 1025)
        let refundOnly = LedgerMonthSnapshot(month: "2026-12", entries: refunds)
        XCTAssertEqual(LedgerAmount.won(refundOnly.summary.netExpenseKrw), "−9,224,999,999,999,998,975원")
        let refundDay = try XCTUnwrap(refundOnly.dayTotals["2026-12-01"])
        XCTAssertEqual(LedgerAmount.won(refundDay.netExpenseKrw), "−9,224,999,999,999,998,975원")
    }

    func testLegacyEntryCannotBeEditedOrDeletedUntilItHasARevision() async throws {
        let raw = #"{"id":"e","transaction_date":"2026-12-01","kind":"expense","amount_krw":10000,"category":"식비","account":"카드","memo":"","author_id":"a","author_name":"하나"}"#
        let legacy = try LedgerJSON.decoder.decode(LedgerEntry.self, from: Data(raw.utf8))
        XCTAssertEqual(legacy.amountKrw, 10_000)
        XCTAssertNil(legacy.revisionETag)
        let client = LedgerAPI(address: try ServerAddress("https://ledger.example.test"), configuration: .ephemeral)
        do {
            try await client.save(EntryDraft(entry: legacy), editing: legacy)
            XCTFail("An edit without a usable revision reached the server.")
        } catch is LedgerMessage {}
        do {
            try await client.delete(entry: legacy)
            XCTFail("A delete without a usable revision reached the server.")
        } catch is LedgerMessage {}
    }

    func testMonthlyExpenseBreakdownUsesOnlyVisibleExpensesAndRefunds() throws {
        let items: [(String, String, Int, String, String, String)] = [
            ("groceries", "expense", 35_000, "식비", "생활비 카드", "마트"),
            ("cash", "expense", 28_000, "식비", "현금", "시장"),
            ("refund", "refund", 7_000, "식비", "생활비 카드", "마트"),
            ("income", "income", 140_000, "식비", "생활비 카드", "마트"),
            ("transfer", "transfer", 90_000, "식비", "생활비 카드", "마트"),
            ("payment", "card_payment", 15_000, "식비", "생활비 카드", "마트"),
            ("refund-only", "refund", 8_000, "교통비", "이전 카드", "교통비"),
            ("subcategory", "expense", 4_000, "식비 > 외식", "현금", "분식"),
        ]
        let json = try JSONSerialization.data(withJSONObject: items.map { id, kind, amount, category, account, memo in
            ["id": id, "kind": kind, "amount_krw": amount, "category": category, "account": account,
             "memo": memo, "author_id": "author", "author_name": "가족", "transaction_date": "2026-12-01"]
        })
        let entries = try LedgerJSON.decoder.decode([LedgerEntry].self, from: json)
        let categories = LedgerExpenseCategory.grouped(entries)

        XCTAssertEqual(categories.map(\.id), ["식비", "식비 > 외식", "교통비"])
        XCTAssertEqual(categories.map(\.netExpenseKrw), [56_000, 4_000, -8_000])
        let food = try XCTUnwrap(categories.first)
        XCTAssertEqual(food.accounts, ["생활비 카드", "현금"])
        let card = food.selection(account: "생활비 카드")
        XCTAssertEqual(card.entries.map(\.id), ["groceries", "refund"])
        XCTAssertEqual(card.netExpenseKrw, 28_000)
        let search = food.selection(query: "서점")
        XCTAssertTrue(search.entries.isEmpty)
        XCTAssertEqual(search.netExpenseKrw, 0)
        XCTAssertEqual(food.selection(query: "시장").entries.map(\.id), ["cash"])
        XCTAssertEqual(food.selection(query: "시장").netExpenseKrw, 28_000)
        XCTAssertTrue(food.selection(account: "생활비 카드", query: "시장").entries.isEmpty)
        XCTAssertTrue(food.selection(account: "이전 카드").entries.isEmpty)
    }

    func testMonthlyBreakdownUsesRegisteredCurrentPathsWithoutSplittingFreeText() throws {
        let rows: [[String: Any]] = [
            ["id": "parent", "kind": "expense", "amount_krw": 10000, "category": "식비", "account": "현금",
             "report_group": "먹거리", "report_category": "먹거리"],
            ["id": "purchase", "kind": "expense", "amount_krw": 32000, "category": "식비 > 장보기", "account": "카드",
             "report_group": "먹거리", "report_category": "먹거리 > 시장"],
            ["id": "refund", "kind": "refund", "amount_krw": 7000, "category": "식비 > 장보기", "account": "카드",
             "report_group": "먹거리", "report_category": "먹거리 > 시장"],
            ["id": "another-child", "kind": "expense", "amount_krw": 4000, "category": "먹거리 > 외식", "account": "카드",
             "report_group": "먹거리", "report_category": "먹거리 > 외식"],
            ["id": "legacy", "kind": "expense", "amount_krw": 3000, "category": "먹거리 > 직접 기록", "account": "현금"],
        ]
        let common = ["author_id": "family", "author_name": "가족", "transaction_date": "2026-12-01"]
        let data = try JSONSerialization.data(withJSONObject: rows.map { $0.merging(common) { existing, _ in existing } })
        let entries = try LedgerJSON.decoder.decode([LedgerEntry].self, from: data)
        let categories = LedgerExpenseCategory.grouped(entries)
        XCTAssertEqual(categories.map(\.id), ["먹거리", "먹거리 > 직접 기록"])
        XCTAssertEqual(categories.map(\.netExpenseKrw), [39_000, 3_000])
        let food = try XCTUnwrap(categories.first)
        XCTAssertEqual(food.detailPaths, ["먹거리", "먹거리 > 시장", "먹거리 > 외식"])
        let groceries = food.selection(account: "카드", child: "먹거리 > 시장", query: "시장")
        XCTAssertEqual(groceries.entries.map(\.id), ["purchase", "refund"])
        XCTAssertEqual(groceries.netExpenseKrw, 25_000)
        XCTAssertEqual(groceries.entries.first?.category, "식비 > 장보기")
        XCTAssertTrue(food.selection(account: "현금", child: "먹거리 > 시장").entries.isEmpty)
        XCTAssertEqual(food.selection(query: "먹거리").netExpenseKrw, 39_000)
        let direct = food.selection(child: "먹거리")
        XCTAssertEqual(direct.entries.map(\.id), ["parent"])
        XCTAssertEqual(direct.netExpenseKrw, 10_000)
        let parentAndMarket = try XCTUnwrap(LedgerExpenseCategory.grouped(entries.filter { $0.id != "another-child" }).first)
        XCTAssertEqual(parentAndMarket.netExpenseKrw, 35_000)
        let directOnly = try XCTUnwrap(LedgerExpenseCategory.grouped(direct.entries).first)
        XCTAssertTrue(directOnly.detailPaths.isEmpty)
    }

    func testMonthCloseUncategorizedNetsLegacyRefundsAndExcludesLabelledTransactions() throws {
        let rows = try LedgerJSON.decoder.decode([LedgerEntry].self, from: Data(#"""
        [
          {"id":"blank","transaction_date":"2026-12-01","kind":"expense","amount_krw":9000,"category":"","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"named","transaction_date":"2026-12-01","kind":"expense","amount_krw":7000,"category":"미분류","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"refund","transaction_date":"2026-12-02","kind":"refund","amount_krw":4000,"category":"","account":"카드","author_id":"a","author_name":"하나","original_entry_id":"blank"},
          {"id":"custom","transaction_date":"2026-12-01","kind":"expense","amount_krw":2000,"category":"직접 입력","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"income","transaction_date":"2026-12-01","kind":"income","amount_krw":8000,"category":"미분류","account":"현금","author_id":"a","author_name":"하나"}
        ]
        """#.utf8))
        let month = LedgerMonthSnapshot(month: "2026-12", entries: rows)
        let assets = AssetSnapshot(asOf: "2026-12-02", assets: [])
        let close = LedgerMonthClose(month: month, assets: assets, budgets: [])
        XCTAssertEqual(close.uncategorized.entries.map(\.id), ["blank", "named", "refund"])
        XCTAssertEqual(close.uncategorized.netExpenseKrw, 12_000)
    }

    func testCategorySuggestionsUseOnlyActiveCategoriesAppropriateToTheDraft() throws {
        let json = #"[{"id":"p","kind":"expense","path":"식비","archived":false},{"id":"c","kind":"expense","path":"식비 > 장보기","archived":false},{"id":"old","kind":"expense","path":"식비 > 과거","archived":true},{"id":"income","kind":"income","path":"급여","archived":false}]"#
        let categories = try LedgerJSON.decoder.decode([LedgerCategoryOption].self, from: Data(json.utf8))
        XCTAssertEqual(LedgerCategoryOption.available(categories, for: .expense).map(\.path), ["식비", "식비 > 장보기"])
        XCTAssertEqual(LedgerCategoryOption.available(categories, for: .refund).map(\.path), ["식비", "식비 > 장보기"])
        XCTAssertEqual(LedgerCategoryOption.available(categories, for: .income).map(\.path), ["급여"])
        XCTAssertTrue(LedgerCategoryOption.available(categories, for: .cardPayment).isEmpty)
        XCTAssertEqual(LedgerCategoryOption.activeDefault("식비", in: categories, for: .expense), "식비")
        XCTAssertEqual(LedgerCategoryOption.activeDefault("식비 > 과거", in: categories, for: .expense), "")
        XCTAssertEqual(LedgerCategoryOption.activeDefault("식비", in: categories, for: .income), "")
    }

    func testMonthCloseTotalsBeyondMachineIntegerRangeKeepExactWon() throws {
        let card = Data(#"{"name":"카드","kind":"credit_card","balance_krw":-17000000000000003001,"balance_krw_exact":"-17000000000000003001","unpaid_krw":17000000000000003001,"unpaid_krw_exact":"17000000000000003001"}"#.utf8)
        let budget = Data(#"{"id":"b","month":"2026-11","category":"","amount_krw":20,"spent_krw":17000000000000003001,"spent_krw_exact":"17000000000000003001","remaining_krw":-17000000000000002981,"remaining_krw_exact":"-17000000000000002981"}"#.utf8)
        let asset = try LedgerJSON.decoder.decode(AssetBalance.self, from: card)
        let envelope = try LedgerJSON.decoder.decode(MonthBudget.self, from: budget)
        let expected = try XCTUnwrap(Decimal(string: "17000000000000003001"))
        XCTAssertEqual(asset.balanceKrw, -expected)
        XCTAssertEqual(asset.unpaidKrw, expected)
        XCTAssertEqual(envelope.spentKrw, expected)
        XCTAssertEqual(envelope.remainingKrw, 20 - expected)
    }

    func testAssetSnapshotPreservesCutoffBankBalanceCardUnpaidAndUnknownKind() throws {
        let data = Data(#"{"as_of":"2026-11-30","assets":[{"name":"통장","kind":"bank","configured":true,"balance_krw":95000,"opening_balance_krw":100000,"inflow_krw":0,"outflow_krw":5000,"unpaid_krw":null},{"name":"카드","kind":"credit_card","configured":true,"balance_krw":-5000,"opening_balance_krw":0,"inflow_krw":0,"outflow_krw":5000,"unpaid_krw":5000},{"name":"미분류","kind":null,"configured":false,"balance_krw":0,"opening_balance_krw":0,"inflow_krw":0,"outflow_krw":0,"unpaid_krw":null}]}"#.utf8)
        let snapshot = try LedgerJSON.decoder.decode(AssetSnapshot.self, from: data)
        XCTAssertEqual(snapshot.asOf, "2026-11-30")
        XCTAssertEqual(snapshot.assets.map(\.kind), [.bank, .creditCard, nil])
        XCTAssertEqual(snapshot.assets.map(\.balanceKrw), [95_000, -5_000, 0])
        XCTAssertEqual(snapshot.assets.map(\.unpaidKrw), [nil, 5_000, nil])
    }

    func testDebitAssetUsesAnAdditiveBankLinkForOlderDecoders() throws {
        struct PreviousAsset: Decodable {
            let name: String
            let kind: AssetKind?
            let balanceKrw: Int
            let unpaidKrw: Int?
        }
        let data = Data(#"{"name":"생활비 체크카드","kind":null,"linked_bank_account":"생활비 통장","balance_krw":0,"unpaid_krw":null}"#.utf8)
        let legacy = try LedgerJSON.decoder.decode(PreviousAsset.self, from: data)
        XCTAssertEqual(legacy.name, "생활비 체크카드")
        XCTAssertNil(legacy.kind)
        XCTAssertEqual(legacy.balanceKrw, 0)
        XCTAssertNil(legacy.unpaidKrw)
        let current = try LedgerJSON.decoder.decode(AssetBalance.self, from: data)
        XCTAssertEqual(current.linkedBankAccount, "생활비 통장")
    }

    func testAssetOptionsOfferCustomDebitForExpensesAndExcludeOppositeTransferAsset() throws {
        let json = #"{"우리 가족 체크카드":"debit_card","생활비 통장":"bank","공용 신용카드":"credit_card","USD_여행 자금":"new_kind","종류 미정":null}"#
        let options = try LedgerJSON.decoder.decode(LedgerAssetOptions.self, from: Data(json.utf8))
        let debit = "우리 가족 체크카드"
        XCTAssertTrue(options.names(for: .expense).contains(debit))
        XCTAssertTrue(options.names(for: .refund).contains(debit))
        XCTAssertFalse(options.names(for: .income).contains(debit))
        XCTAssertFalse(options.names(for: .transfer).contains(debit))
        XCTAssertFalse(options.names(for: .cardPayment).contains(debit))
        XCTAssertFalse(options.names(for: .transfer, excluding: " 생활비 통장 ").contains("생활비 통장"))
        XCTAssertFalse(options.names(for: .cardPayment, excluding: "공용 신용카드").contains("공용 신용카드"))
        XCTAssertTrue(options.names(for: .expense).contains("USD_여행 자금"))
        XCTAssertTrue(options.names(for: .expense).contains("종류 미정"))
        let empty = try LedgerJSON.decoder.decode(LedgerAssetOptions.self, from: Data("{}".utf8))
        XCTAssertTrue(empty.names(for: .expense).isEmpty)
    }

    func testBudgetPreservesOverallScopeAndNegativeRefundSpend() throws {
        let data = Data(#"{"id":"budget","month":"2026-12","category":"","amount_krw":50000,"spent_krw":-2500,"remaining_krw":52500}"#.utf8)
        let budget = try LedgerJSON.decoder.decode(MonthBudget.self, from: data)
        XCTAssertEqual(budget.title, "가구 전체")
        XCTAssertEqual(budget.month, "2026-12")
        XCTAssertEqual(budget.amountKrw, 50_000)
        XCTAssertEqual(budget.spentKrw, -2_500)
        XCTAssertEqual(budget.remainingKrw, 52_500)
    }

    func testPresetApplicationPreservesSelectedDateRequestIDAndManualAmountOverride() throws {
        let encoded = Data(#"{"id":"preset","author_id":"other-family-member","name":"생활비 옮기기","kind":"transfer","amount_krw":50000,"category":"저축 이체","account":"생활비 통장","counter_account":"저축 통장","memo":"월급 받은 날"}"#.utf8)
        let preset = try LedgerJSON.decoder.decode(EntryPreset.self, from: encoded)
        let date = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        var draft = EntryDraft(date: date)
        let clientId = draft.clientId
        draft.merchant = "직접 입력"
        draft.apply(preset)
        XCTAssertEqual(draft.amountText, "50000")
        draft.amountText = "38,000"
        let retry = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        let payload = try retry.payload()
        XCTAssertEqual(payload.clientId, clientId)
        XCTAssertEqual(payload.transactionDate, "2026-11-30")
        XCTAssertEqual(payload.kind, .transfer)
        XCTAssertEqual(payload.category, "저축 이체")
        XCTAssertEqual(payload.account, "생활비 통장")
        XCTAssertEqual(payload.counterAccount, "저축 통장")
        XCTAssertEqual(payload.memo, "월급 받은 날")
        XCTAssertEqual(payload.amountKrw, 38_000)
        XCTAssertEqual(payload.merchant, "직접 입력")
    }

    func testFavoriteDraftReusesSavedDetailsAndKeepsNextDayAndNewAmount() throws {
        let source = Data(#"{"id":"source","transaction_date":"2026-11-29","kind":"expense","amount_krw":35000,"category":"식비","account":"생활비 카드","memo":"장보기","author_id":"author","author_name":"하나","payer_id":"another","merchant":"마트","tags":["식재료, 식비","가족"]}"#.utf8)
        let entry = try LedgerJSON.decoder.decode(LedgerEntry.self, from: source)
        let payload = EntryPresetPayload(entry: entry, name: "마트 장보기", clientId: "favorite-request")
        var response = try XCTUnwrap(JSONSerialization.jsonObject(with: LedgerJSON.encoder.encode(payload)) as? [String: Any])
        XCTAssertEqual(response["client_id"] as? String, "favorite-request")
        XCTAssertNil(response["transaction_date"])
        XCTAssertNil(response["payer_id"])
        XCTAssertNil(response["original_entry_id"])
        response["id"] = "favorite"
        let favorite = try LedgerJSON.decoder.decode(EntryPreset.self, from: JSONSerialization.data(withJSONObject: response))
        let nextDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        var draft = EntryDraft(date: nextDay)
        draft.apply(favorite)
        XCTAssertEqual(draft.amountText, "35000")
        draft.amountText = "28000"
        let recovered = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        let nextEntry = try recovered.payload()
        XCTAssertEqual(nextEntry.transactionDate, "2026-11-30")
        XCTAssertEqual(nextEntry.amountKrw, 28_000)
        XCTAssertEqual(nextEntry.kind, .expense)
        XCTAssertEqual(nextEntry.category, "식비")
        XCTAssertEqual(nextEntry.account, "생활비 카드")
        XCTAssertEqual(nextEntry.memo, "장보기")
        XCTAssertEqual(nextEntry.merchant, "마트")
        XCTAssertEqual(nextEntry.tags, ["식재료, 식비", "가족"])
        XCTAssertNil(nextEntry.payerId)
        XCTAssertNil(nextEntry.originalEntryId)
    }

    func testLegacyPendingInputDecodesWithSameIDAndAbsentOptionalFields() throws {
        let raw = #"{"client_id":"older-request","date":0,"kind":"expense","amount_text":"1000","category":"식비","account":"카드","counter_account":"","memo":""}"#
        let draft = try LedgerJSON.decoder.decode(EntryDraft.self, from: Data(raw.utf8))
        let payload = try draft.payload()
        XCTAssertEqual(payload.clientId, "older-request")
        XCTAssertNil(payload.payerId)
        XCTAssertNil(payload.merchant)
        XCTAssertNil(payload.tags)
        XCTAssertNil(payload.originalEntryId)
    }

    func testEntryFieldsDecodeSearchAndRoundTripThroughEditing() throws {
        let raw = #"{"id":"purchase","transaction_date":"2026-11-30","kind":"expense","amount_krw":10000,"category":"식비","account":"카드","memo":"","author_id":"author","author_name":"하나","payer_id":"payer","payer_name":"두리","merchant":"서울 마트","tags":["장보기","가족"]}"#
        let entry = try LedgerJSON.decoder.decode(LedgerEntry.self, from: Data(raw.utf8))
        XCTAssertTrue(entry.matches("두리"))
        XCTAssertTrue(entry.matches("서울 마트"))
        XCTAssertTrue(entry.matches("장보기"))
        XCTAssertTrue(entry.matches("#가족"))
        XCTAssertFalse(entry.matches("항공권"))
        var draft = EntryDraft(entry: entry)
        draft.merchant = ""
        draft.tagsText = " "
        let cleared = try draft.payload(forUpdate: true)
        XCTAssertNil(cleared.payerId)
        XCTAssertEqual(cleared.merchant, "")
        XCTAssertEqual(cleared.tags, [])
        draft.selectPayer("another-member", editing: true)
        XCTAssertEqual(try draft.payload(forUpdate: true).payerId, .member("another-member"))
        draft.selectPayer(nil, editing: true)
        let reset = try XCTUnwrap(JSONSerialization.jsonObject(with: LedgerJSON.encoder.encode(draft.payload(forUpdate: true))) as? [String: Any])
        XCTAssertTrue(reset["payer_id"] is NSNull)
    }

    func testSavedRefundFindsItsOriginalDateInTheLoadedMonth() throws {
        let raw = """
        [
          {"id":"purchase","transaction_date":"2026-11-20","kind":"expense","amount_krw":10000,"category":"식비","account":"카드","author_id":"a","author_name":"하나"},
          {"id":"refund","transaction_date":"2026-11-25","kind":"refund","amount_krw":2500,"category":"식비","account":"카드","author_id":"a","author_name":"하나","original_entry_id":"purchase"}
        ]
        """
        let entries = try LedgerJSON.decoder.decode([LedgerEntry].self, from: Data(raw.utf8))
        let refund = try XCTUnwrap(entries.last)
        let fullMonth = LedgerMonthSnapshot(month: "2026-11", entries: entries)
        let missingOriginal = LedgerMonthSnapshot(month: "2026-11", entries: [refund])
        XCTAssertEqual(fullMonth.originalExpense(for: refund)?.transactionDate, "2026-11-20")
        XCTAssertNil(missingOriginal.originalExpense(for: refund))
    }

    func testLinkedPartialRefundKeepsPurchaseFieldsAndCurrentDateAcrossRetry() throws {
        let raw = #"{"id":"purchase","transaction_date":"2026-11-30","kind":"expense","amount_krw":10000,"category":"식비","account":"카드","author_id":"author","author_name":"하나","merchant":"서울 마트"}"#
        let original = try LedgerJSON.decoder.decode(LedgerEntry.self, from: Data(raw.utf8))
        let today = try XCTUnwrap(LedgerCalendar.parseDay("2026-12-01"))
        var draft = EntryDraft(refunding: original, date: today)
        XCTAssertEqual(draft.amountText, "")
        draft.amountText = "2,500"
        draft.tagsText = " 장보기, 일부, , 장보기 "
        let savedDraft = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        let payload = try savedDraft.payload()
        XCTAssertEqual(payload.clientId, draft.clientId)
        XCTAssertEqual(payload.originalEntryId, original.id)
        XCTAssertEqual(payload.transactionDate, "2026-12-01")
        XCTAssertEqual(payload.kind, .refund)
        XCTAssertEqual(payload.amountKrw, 2500)
        XCTAssertEqual(payload.category, original.category)
        XCTAssertEqual(payload.account, original.account)
        XCTAssertEqual(payload.tags, ["장보기", "일부"])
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

private final class MonthEntriesResponse: URLProtocol {
    private static let lock = NSLock()
    private static var requestCount = 0
    static var requests: Int { lock.withLock { requestCount } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.withLock { Self.requestCount += 1 }
        guard request.httpMethod == "GET", let url = request.url, url.path == "/api/entries",
              let query = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
              query.count == 2, query.contains(URLQueryItem(name: "category_paths", value: "true")) else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let status: Int
        let body: String
        switch query.first(where: { $0.name == "month" })?.value {
        case "2026-11":
            status = 200
            body = #"""
            [
              {"id":"income","transaction_date":"2026-11-29","kind":"income","amount_krw":95000,"category":"급여","account":"은행","author_id":"a","author_name":"하나"},
              {"id":"expense","transaction_date":"2026-11-30","kind":"expense","amount_krw":35000,"category":"식비","memo":"장보기","account":"카드","author_id":"a","author_name":"하나","report_group":"먹거리","report_category":"먹거리 > 시장"},
              {"id":"refund","transaction_date":"2026-11-30","kind":"refund","amount_krw":2500,"category":"식비","account":"카드","author_id":"a","author_name":"하나","report_group":"먹거리","report_category":"먹거리 > 시장"},
              {"id":"transfer","transaction_date":"2026-11-30","kind":"transfer","amount_krw":10000,"category":"","account":"은행","counter_account":"현금","author_id":"a","author_name":"하나"},
              {"id":"payment","transaction_date":"2026-11-30","kind":"card_payment","amount_krw":4000,"category":"","account":"은행","counter_account":"카드","author_id":"a","author_name":"하나"}
            ]
            """#
        case "2026-12":
            status = 200
            body = "[]"
        default:
            status = 401
            body = #"{"detail":"로그인이 필요합니다."}"#
        }
        guard let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil) else { return }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}

private final class DroppedDepartureResponse: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
    }
    override func stopLoading() {}
}

private final class SignupResponse: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, ["/api/auth/register", "/api/auth/login"].contains(url.path),
              request.httpMethod == "POST",
              let body = request.httpBody,
              let fields = (try? JSONSerialization.jsonObject(with: body)) as? [String: String],
              let email = fields["email"] else {
            client?.urlProtocol(self, didFailWithError: URLError(.unsupportedURL))
            return
        }
        let status: Int
        let payload: Data
        switch email {
        case "rejected@example.test":
            status = 422
            payload = Data(#"{"detail":"초대 코드를 확인하세요."}"#.utf8)
        case "dropped@example.test":
            client?.urlProtocol(self, didFailWithError: URLError(.networkConnectionLost))
            return
        case "unavailable@example.test":
            status = 503
            payload = Data(#"{"detail":"Service unavailable"}"#.utf8)
        case "invalid@example.test":
            status = 201
            payload = Data("{}".utf8)
        default:
            status = url.path == "/api/auth/login" ? 200 : 201
            let fixtureEmails = [
                "wrong-email@example.test": "different@example.test",
                "Straße@EXAMPLE.TEST": "strasse@example.test",
                "ꭰ@EXAMPLE.TEST": "Ꭰ@example.test",
                "ᲀ@EXAMPLE.TEST": "в@example.test",
                "ΟΣ@EXAMPLE.TEST": "οσ@example.test",
                "İ@EXAMPLE.TEST": "i\u{0307}@example.test",
                "ı@example.test": "i@example.test",
                "café@example.test": "cafe\u{0301}@example.test",
                "a+b@example.test": "aaab@example.test",
            ]
            let fixtureRoles = ["wrong-role@example.test": "owner", "invalid-role@example.test": "invalid"]
            let profile = [
                "id": email == "missing-user@example.test" ? "" : "account",
                "name": email == "blank-name@example.test" ? " " : "구성원",
                "email": fixtureEmails[email] ?? email,
                "household_id": email == "missing-household@example.test" ? "" : "home",
                "household_name": email == "blank-household@example.test" ? " " : "가상 장부",
                "role": fixtureRoles[email] ?? "member",
            ]
            guard let encoded = try? JSONSerialization.data(withJSONObject: profile) else { return }
            payload = encoded
        }
        guard let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil) else { return }
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: payload)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
