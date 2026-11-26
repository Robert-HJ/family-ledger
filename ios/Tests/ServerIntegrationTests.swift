import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import XCTest
@testable import LedgerCore

final class ServerIntegrationTests: XCTestCase {
    func testNativeClientSharesEntriesWithinHousehold() async throws {
        guard let origin = ProcessInfo.processInfo.environment["LEDGER_IOS_TEST_ORIGIN"] else {
            throw XCTSkip("Set LEDGER_IOS_TEST_ORIGIN for the disposable local test server.")
        }
        let address = try ServerAddress(origin, allowLocalHTTP: true)
        try XCTSkipUnless(address.url.scheme == "http", "Use the local HTTP test server.")
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let outsider = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString.lowercased()
        let ownerEmail = "owner-\(suffix)@example.test"
        let password = "test-only-password"
        let profile = try await owner.register(email: ownerEmail, password: password,
                                               name: "관리자", household: "가족 장부", invite: "")
        let restored = try await owner.me()
        XCTAssertEqual(restored.id, profile.id)
        let code = try await owner.invite()
        let family = try await member.register(email: "member-\(suffix)@example.test", password: password,
                                               name: "가족", household: "", invite: code)
        _ = try await outsider.register(email: "other-\(suffix)@example.test", password: password,
                                        name: "다른 관리자", household: "다른 장부", invite: "")
        let members = try await owner.members()
        XCTAssertEqual(family.householdId, profile.householdId)
        XCTAssertEqual(Set(members.map(\.id)), Set([profile.id, family.id]))

        var draft = EntryDraft()
        draft.date = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-23"))
        draft.amountText = "10,000"
        draft.account = "카드"
        try await owner.save(draft)
        let recovered = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        try await owner.save(recovered)

        let entries = try await member.entries(month: "2026-11")
        let otherEntries = try await outsider.entries(month: "2026-11")
        let summary = try await member.summary(month: "2026-11")
        XCTAssertEqual(entries.count, 1)
        XCTAssertTrue(otherEntries.isEmpty)
        XCTAssertEqual(summary.netExpenseKrw, 10_000)

        let id = try XCTUnwrap(entries.first?.id)
        do {
            try await member.delete(id: id)
            XCTFail("A member deleted another author's entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 403)
        }

        draft.amountText = "8,000"
        try await owner.save(draft, id: id)
        let updated = try await member.summary(month: "2026-11")
        XCTAssertEqual(updated.netExpenseKrw, 8_000)
        try await owner.delete(id: id)
        let afterDelete = try await member.entries(month: "2026-11")
        XCTAssertTrue(afterDelete.isEmpty)
        try await owner.logout()
        do {
            _ = try await owner.me()
            XCTFail("An ended session still worked.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 401)
        }
        let signedIn = try await owner.login(email: ownerEmail, password: password)
        XCTAssertEqual(signedIn.id, profile.id)
    }
}
