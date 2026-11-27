import XCTest

final class LedgerUITests: XCTestCase {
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

        let calendar = app.segmentedControls["ledger.display"].buttons["달력"]
        let calendarButton = calendar.waitForExistence(timeout: 2) ? calendar : app.buttons.matching(identifier: "달력").firstMatch
        tap(calendarButton, using: app)

        // The fixture's peer expense was recorded on the first of the month.
        let firstDay = app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH %@ AND identifier ENDSWITH %@",
                                                       "ledger.calendar.", "-01")).firstMatch
        waitForValue("1건", on: firstDay)
        tap(firstDay, using: app)

        tap(app.buttons["ledger.add-entry"], using: app)
        enter("5500", in: app.textFields["entry.amount"], using: app)
        let done = app.buttons["entry.amount.done"]
        if done.exists && done.isHittable { done.tap() }
        enter("Fixture UI Cash", in: app.textFields["entry.account"], using: app)
        tap(app.buttons["entry.save"], using: app)

        XCTAssertTrue(app.buttons["ledger.add-entry"].waitForExistence(timeout: 10))
        waitForValue("8,500원", on: netExpense)
        waitForValue("2건", on: firstDay)
        assertText("Fixture UI Cash", in: app)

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
    private func textContaining(_ text: String, in app: XCUIApplication) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
    }
}
