import Foundation
import XCTest

final class LedgerUITests: XCTestCase {
    @MainActor
    func testWhitespaceInviteCannotSubmitSignup() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-ledger.server", "http://127.0.0.1:8194"]
        app.launch()

        tap(app.segmentedControls.buttons["가입"], using: app)
        enter("Invite test", in: app.textFields["signin.name"], using: app)
        enter("invite@ledger-ui.example", in: app.textFields["signin.email"], using: app)
        enter("fixture-ui-password", in: app.secureTextFields["signin.password"], using: app)
        let choice = app.descendants(matching: .any).matching(identifier: "signin.household-choice").firstMatch
        tap(choice, using: app)
        tap(app.buttons["초대받은 가구 참여"], using: app)

        let invite = app.textFields["signin.invite"]
        enter("   ", in: invite, using: app)
        let submit = app.buttons["signin.submit"]
        XCTAssertTrue(submit.waitForExistence(timeout: 5))
        XCTAssertFalse(submit.isEnabled)

        invite.typeText("fixture-invite")
        XCTAssertTrue(submit.isEnabled)
    }

    @MainActor
    func testFamilyExpenseInCalendarAndAfterRelaunch() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launchArguments = ["-ledger.server", "http://localhost:8194"]
        app.launch()

        enter("owner@ledger-ui.example", in: app.textFields["signin.email"], using: app)
        enter("fixture-ui-password", in: app.secureTextFields["signin.password"], using: app)
        tap(app.buttons["signin.submit"], using: app)

        let netExpense = app.descendants(matching: .any).matching(identifier: "ledger.summary.net-expense").firstMatch
        waitForValue("3,000원", on: netExpense)
        XCTAssertTrue(textContaining("Fixture Family Grocery", in: app).waitForExistence(timeout: 10))

        tap(app.buttons["장부 메뉴"], using: app)
        tap(app.buttons["가족 장보기"], using: app)
        enter("Fixture shopping milk", in: app.textFields["물건 이름"], using: app)
        tap(app.buttons["목록에 추가"], using: app)
        let purchase = app.buttons["Fixture shopping milk 구매 완료"]
        tap(purchase, using: app)
        XCTAssertTrue(app.staticTexts["아직 살 물건이 없습니다."].waitForExistence(timeout: 8))
        tap(app.buttons["닫기"], using: app)
        waitForValue("3,000원", on: netExpense)

        let calendar = app.segmentedControls["ledger.display"].buttons["달력"]
        let calendarButton = calendar.waitForExistence(timeout: 2) ? calendar : app.buttons.matching(identifier: "달력").firstMatch
        tap(calendarButton, using: app)

        // The fixture's peer expense was recorded on the first of the month.
        let firstDay = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND identifier ENDSWITH %@",
                                                       "ledger.calendar.", "-01")).firstMatch
        let dayIncome = app.descendants(matching: .any).matching(identifier: "ledger.day-summary.income").firstMatch
        let dayExpense = app.descendants(matching: .any).matching(identifier: "ledger.day-summary.net-expense").firstMatch
        let dayTransfers = app.descendants(matching: .any).matching(identifier: "ledger.day-summary.transfers").firstMatch
        waitForValue("1건, 수입 0원, 순지출 3,000원, 이체 0원", on: firstDay)
        tap(firstDay, using: app)
        waitForValue("0원", on: dayIncome)
        waitForValue("3,000원", on: dayExpense)
        waitForValue("0원", on: dayTransfers)

        let selectedDate = String(firstDay.identifier.dropFirst("ledger.calendar.".count))
        let peerRow = app.buttons["ledger.entry.detail"]
        tap(peerRow, using: app)
        XCTAssertTrue(app.navigationBars["거래 보기"].waitForExistence(timeout: 5))
        waitForValue("−3,000원", on: detailField("금액", in: app))
        waitForValue(selectedDate, on: detailField("날짜", in: app))
        let recordedAt = detailField("기록 시각", in: app)
        XCTAssertTrue(recordedAt.waitForExistence(timeout: 5))
        XCTAssertNotNil((recordedAt.value as? String)?.range(
            of: #"^\d{4}\. \d{1,2}\. \d{1,2}\. \d{2}:\d{2}:\d{2}$"#, options: .regularExpression))
        waitForValue("Fixture Family Member", on: detailField("작성자", in: app))
        waitForValue("Fixture Owner", on: detailField("결제자", in: app))
        waitForValue("Fixture Card", on: detailField("결제수단·자산", in: app))
        waitForValue("식비", on: detailField("분류", in: app))
        waitForValue("Fixture Family Grocery", on: detailField("거래처", in: app))
        waitForValue("Fixture Grocery Memo", on: detailField("메모", in: app))
        waitForValue("#weekly", on: detailField("태그", in: app))
        XCTAssertFalse(app.buttons["entry.save"].exists)
        XCTAssertFalse(app.buttons["이 거래 삭제"].exists)
        XCTAssertFalse(app.textFields["entry.amount"].exists)
        tap(app.buttons["닫기"], using: app)

        tap(app.buttons["ledger.add-entry"], using: app)
        enter("5500", in: app.textFields["entry.amount"], using: app)
        let done = app.buttons["entry.amount.done"]
        if done.exists && done.isHittable { done.tap() }
        tap(app.buttons["entry.categories"], using: app)
        tap(app.buttons["식비 > 외식"], using: app)
        waitForValue("식비 > 외식", on: app.textFields["entry.category"])
        tap(app.buttons["entry.accounts.source"], using: app)
        tap(app.buttons["Fixture UI Cash"], using: app)
        waitForValue("Fixture UI Cash", on: app.textFields["entry.account"])
        tap(app.buttons["entry.save"], using: app)

        XCTAssertTrue(app.buttons["ledger.add-entry"].waitForExistence(timeout: 10))
        waitForValue("8,500원", on: netExpense)
        waitForValue("2건, 수입 0원, 순지출 8,500원, 이체 0원", on: firstDay)
        waitForValue("8,500원", on: dayExpense)
        assertText("Fixture UI Cash", in: app)

        let ownRow = app.buttons.matching(NSPredicate(format: "label CONTAINS %@", "Fixture UI Cash")).firstMatch
        tap(ownRow, using: app)
        XCTAssertTrue(app.navigationBars["거래 수정"].waitForExistence(timeout: 5))
        let ownAmount = app.textFields["entry.amount"]
        waitForValue("5500", on: ownAmount)
        XCTAssertTrue(ownAmount.isEnabled)
        XCTAssertTrue(app.buttons["entry.save"].isEnabled)
        tap(app.buttons["닫기"], using: app)

        app.terminate()
        app.launch()
        waitForValue("8,500원", on: netExpense)
        XCTAssertTrue(textContaining("Fixture Family Grocery", in: app).waitForExistence(timeout: 10))
        XCTAssertTrue(textContaining("Fixture UI Cash", in: app).waitForExistence(timeout: 10))

        let categorySegment = app.segmentedControls["ledger.display"].buttons["분류별"]
        let categoryButton = categorySegment.waitForExistence(timeout: 2)
            ? categorySegment : app.buttons.matching(identifier: "분류별").firstMatch
        tap(categoryButton, using: app)
        tap(app.buttons["ledger.category.식비"], using: app)
        let subtotal = app.descendants(matching: .any).matching(identifier: "ledger.category.subtotal").firstMatch
        waitForValue("8,500원", on: subtotal)

        let children = app.buttons["ledger.category.child"]
        tap(children, using: app)
        tap(app.buttons["식비 > 외식"], using: app)
        waitForValue("5,500원", on: subtotal)
        tap(children, using: app)
        tap(app.buttons["대분류에 직접 기록"], using: app)
        waitForValue("3,000원", on: subtotal)
        tap(children, using: app)
        tap(app.buttons["분류 전체"], using: app)
        waitForValue("8,500원", on: subtotal)

        let accounts = app.buttons["ledger.category.account"]
        tap(accounts, using: app)
        tap(app.buttons["Fixture Card"], using: app)
        waitForValue("3,000원", on: subtotal)
        assertText("Fixture Family Grocery", in: app)
        XCTAssertFalse(textContaining("Fixture UI Cash", in: app).exists)

        tap(accounts, using: app)
        tap(app.buttons["전체 결제수단"], using: app)
        waitForValue("8,500원", on: subtotal)
        assertText("Fixture UI Cash", in: app)

        if !calendarButton.isHittable { scrollUp(in: app) }
        tap(calendarButton, using: app)
        tap(firstDay, using: app)
        tap(app.buttons["거래 옵션 Fixture Family Grocery"], using: app)
        XCTAssertTrue(app.buttons["부분 환불 입력"].waitForExistence(timeout: 5))
        tap(app.buttons["ledger.favorite.from-entry"], using: app)
        waitForValue("Fixture Family Grocery", on: app.textFields["favorite.name"])
        tap(app.buttons["favorite.save"], using: app)
        tap(app.alerts.buttons["확인"], using: app)

        let secondDay = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND identifier ENDSWITH %@",
                                                        "ledger.calendar.", "-02")).firstMatch
        if !secondDay.isHittable { scrollUp(in: app) }
        waitForValue("거래 없음", on: secondDay)
        tap(secondDay, using: app)
        XCTAssertFalse(dayExpense.exists)
        assertText("이 날짜에 거래가 없어요.", in: app)
        waitForValue("8,500원", on: netExpense)
        tap(app.buttons["ledger.add-entry"], using: app)
        tap(app.buttons["entry.presets"], using: app)
        tap(app.buttons["entry.preset.Fixture Family Grocery"], using: app)
        let favoriteAmount = app.textFields["entry.amount"]
        waitForValue("3000", on: favoriteAmount)
        waitForValue("Fixture Card", on: app.textFields["entry.account"])
        waitForValue("식비", on: app.textFields["entry.category"])
        enter(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 4) + "28000", in: favoriteAmount, using: app)
        if done.exists && done.isHittable { done.tap() }
        tap(app.buttons["entry.save"], using: app)
        waitForValue("36,500원", on: netExpense)
        waitForValue("1건, 수입 0원, 순지출 28,000원, 이체 0원", on: secondDay)
        waitForValue("28,000원", on: dayExpense)
        assertText("Fixture Family Grocery", in: app)

        tap(app.buttons["장부 메뉴"], using: app)
        tap(app.buttons["반복·할부"], using: app)
        assertText("Fixture Schedule", in: app)
        assertText("장부에 저장됨 0회", in: app)
        assertText("다음 기록일", in: app)
        tap(app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "schedule.preview.")).firstMatch,
            using: app)
        assertText("2,501원", in: app)
        assertText("예정 1건", in: app)
        tap(app.buttons["취소"], using: app)
        assertText("장부에 저장됨 0회", in: app)
        tap(app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@", "schedule.preview.")).firstMatch,
            using: app)
        tap(app.buttons["schedule.confirm"], using: app)
        assertText("장부에 1건 저장했어요", in: app)
        assertText("최근 기록", in: app)
        assertText("장부에 저장됨 1회", in: app)
        tap(app.buttons["닫기"], using: app)
        waitForValue("39,001원", on: netExpense)

        let scope = app.descendants(matching: .any).matching(identifier: "ledger.scope").firstMatch
        if !scope.isHittable { scrollUp(in: app) }
        waitForValue("공유 장부", on: scope)
        tap(scope, using: app)
        tap(app.buttons["ledger.scope.personal"], using: app)
        waitForValue("개인 장부", on: scope)
        waitForValue("0원", on: netExpense)
        XCTAssertFalse(textContaining("Fixture Family Grocery", in: app).exists)

        app.terminate()
        app.launch()
        waitForValue("개인 장부", on: scope)
        waitForValue("0원", on: netExpense)
        tap(scope, using: app)
        tap(app.buttons["ledger.scope.shared"], using: app)
        waitForValue("공유 장부", on: scope)
        waitForValue("39,001원", on: netExpense)
        assertText("Fixture Family Grocery", in: app)
    }

    @MainActor
    func testOpenPeerDetailRefreshesOnForeground() async throws {
        continueAfterFailure = false
        let origin = "http://127.0.0.1:8194"
        let password = "fixture-ui-password"
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieAcceptPolicy = .always
        let author = URLSession(configuration: configuration)
        defer { author.invalidateAndCancel() }
        let readerEmail = "refresh-reader@ledger-ui.example"
        let reader = try await fixtureRequest(author, origin, "auth/login", method: "POST", fields: [
            "email": readerEmail, "password": password,
        ])
        let payerID = try XCTUnwrap(reader["id"] as? String)
        _ = try await fixtureRequest(author, origin, "auth/login", method: "POST", fields: [
            "email": "refresh-author@ledger-ui.example", "password": password,
        ])
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try XCTUnwrap(TimeZone(identifier: "Asia/Seoul"))
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "yyyy-MM"
        let month = try XCTUnwrap(calendar.dateInterval(of: .month, for: Date()))
        let date = formatter.string(from: month.start) + "-01"
        let nextDate = formatter.string(from: month.end) + "-01"
        let original = try await fixtureRequest(author, origin, "entries", method: "POST", fields: [
            "client_id": UUID().uuidString, "transaction_date": date, "kind": "expense", "amount_krw": 5100,
            "category": "식비", "account": "Original Fixture Card", "merchant": "Fixture Foreground Grocery",
        ])
        let revision = try XCTUnwrap(original["revision"] as? String)
        let id = try XCTUnwrap(original["id"] as? String)
        let path = "entries/" + id

        let app = XCUIApplication()
        app.launchArguments = ["-ledger.server", origin]
        app.launch()
        enter(readerEmail, in: app.textFields["signin.email"], using: app)
        enter(password, in: app.secureTextFields["signin.password"], using: app)
        tap(app.buttons["signin.submit"], using: app)

        let row = app.buttons["ledger.entry.detail"]
        tap(row, using: app)
        let amount = detailField("금액", in: app)
        waitForValue("−5,100원", on: amount)
        waitForValue("Fixture Refresh Author", on: detailField("결제자", in: app))
        waitForValue("Original Fixture Card", on: detailField("결제수단·자산", in: app))

        XCUIDevice.shared.press(.home)
        let corrected = try await fixtureRequest(author, origin, path, method: "PATCH", fields: [
            "amount_krw": 4200, "account": "Updated Fixture Cash", "payer_id": payerID,
        ], revision: revision)
        app.activate()
        if !amount.exists { scrollUp(in: app) }
        waitForValue("−4,200원", on: amount)
        waitForValue("Fixture Refresh Reader", on: detailField("결제자", in: app))
        waitForValue("Updated Fixture Cash", on: detailField("결제수단·자산", in: app))
        XCTAssertFalse(app.buttons["entry.save"].exists)
        tap(app.buttons["닫기"], using: app)
        let netExpense = app.descendants(matching: .any).matching(identifier: "ledger.summary.net-expense").firstMatch
        waitForValue("4,200원", on: netExpense)
        tap(row, using: app)

        XCUIDevice.shared.press(.home)
        let moved = try await fixtureRequest(author, origin, path, method: "PATCH", fields: [
            "transaction_date": nextDate,
        ], revision: try XCTUnwrap(corrected["revision"] as? String))
        app.activate()
        let unavailable = app.staticTexts["이 달에 표시되지 않는 거래예요."]
        XCTAssertTrue(unavailable.waitForExistence(timeout: 10))
        XCTAssertFalse(amount.exists)
        tap(app.buttons["닫기"], using: app)
        waitForValue("0원", on: netExpense)
        XCTAssertFalse(row.exists)
        XCTAssertFalse(app.buttons["거래 옵션 Fixture Foreground Grocery"].exists)

        tap(app.buttons["다음 달"], using: app)
        waitForValue("4,200원", on: netExpense)
        tap(row, using: app)
        waitForValue(nextDate, on: detailField("날짜", in: app))
        XCUIDevice.shared.press(.home)
        _ = try await fixtureRequest(author, origin, path, method: "DELETE",
                                     revision: try XCTUnwrap(moved["revision"] as? String))
        app.activate()
        XCTAssertTrue(unavailable.waitForExistence(timeout: 10))
        XCTAssertFalse(amount.exists)
        tap(app.buttons["닫기"], using: app)
        waitForValue("0원", on: netExpense)
        XCTAssertFalse(row.exists)
        XCTAssertFalse(app.buttons["거래 옵션 Fixture Foreground Grocery"].exists)

        tap(app.buttons["장부 메뉴"], using: app)
        tap(app.buttons["가족 및 계정"], using: app)
        tap(app.buttons["로그아웃"], using: app)
        XCTAssertTrue(app.textFields["signin.email"].waitForExistence(timeout: 5))
    }

    private func fixtureRequest(_ session: URLSession, _ origin: String, _ path: String, method: String,
                                fields: [String: Any] = [:], revision: String? = nil) async throws -> [String: Any] {
        let url = try XCTUnwrap(URL(string: origin + "/api/" + path))
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue(origin, forHTTPHeaderField: "Origin")
        if let revision { request.setValue("\"\(revision)\"", forHTTPHeaderField: "If-Match") }
        if method != "DELETE" {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: fields)
        }
        let (data, response) = try await session.data(for: request)
        let http = try XCTUnwrap(response as? HTTPURLResponse)
        let status = http.statusCode
        XCTAssertTrue((200..<300).contains(status), "\(method) /api/\(path) returned \(status)")
        if let header = http.value(forHTTPHeaderField: "Set-Cookie"),
           let storage = session.configuration.httpCookieStorage {
            let cookies = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": header], for: url)
            storage.setCookies(cookies, for: url, mainDocumentURL: nil)
        }
        if status == 204 { return [:] }
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }

    @MainActor
    private func detailField(_ label: String, in app: XCUIApplication) -> XCUIElement {
        let field = app.descendants(matching: .any).matching(NSPredicate(format: "label == %@", label)).firstMatch
        for _ in 0..<3 {
            if field.waitForExistence(timeout: 2) { return field }
            scrollDown(in: app)
        }
        return field
    }

    @MainActor
    private func enter(_ text: String, in element: XCUIElement, using app: XCUIApplication,
                       file: StaticString = #filePath, line: UInt = #line) {
        tap(element, using: app, file: file, line: line)
        element.typeText(text)
    }

    @MainActor
    private func tap(_ element: XCUIElement, using app: XCUIApplication,
                     file: StaticString = #filePath, line: UInt = #line) {
        _ = element.waitForExistence(timeout: 3)
        if !element.isHittable {
            for _ in 0..<4 {
                if element.isHittable { break }
                scrollDown(in: app)
            }
        }
        XCTAssertTrue(element.waitForExistence(timeout: 10), file: file, line: line)
        XCTAssertTrue(element.isHittable, file: file, line: line)
        element.tap()
    }

    @MainActor
    private func waitForValue(_ expected: String, on element: XCUIElement,
                              file: StaticString = #filePath, line: UInt = #line) {
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == true AND value == %@", expected),
                                              object: element)
        XCTAssertEqual(XCTWaiter.wait(for: [ready], timeout: 12), .completed,
                       "Expected \(expected) for \(element)", file: file, line: line)
    }

    @MainActor
    private func assertText(_ text: String, in app: XCUIApplication,
                            file: StaticString = #filePath, line: UInt = #line) {
        let match = textContaining(text, in: app)
        for _ in 0..<3 {
            if match.waitForExistence(timeout: 2) { return }
            scrollDown(in: app)
        }
        XCTAssertTrue(match.waitForExistence(timeout: 5), file: file, line: line)
    }

    @MainActor
    private func scrollDown(in app: XCUIApplication) {
        let scrolling = app.collectionViews.firstMatch
        if scrolling.exists { scrolling.swipeUp() } else { app.swipeUp() }
    }

    @MainActor
    private func scrollUp(in app: XCUIApplication) {
        let scrolling = app.collectionViews.firstMatch
        if scrolling.exists { scrolling.swipeDown() } else { app.swipeDown() }
    }

    @MainActor
    private func textContaining(_ text: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }
}
