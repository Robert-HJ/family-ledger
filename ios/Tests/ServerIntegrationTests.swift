import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif
import XCTest
@testable import LedgerCore

final class ServerIntegrationTests: XCTestCase {
    private func verifyFamilyShopping(owner a: LedgerAPI, member b: LedgerAPI, authorName: String) async throws {
        let suffix = UUID().uuidString
        let item = try await a.addShoppingItem(name: "가상 우유", listName: "마트", clientId: suffix)
        let retry = try await a.addShoppingItem(name: "가상 우유", listName: "마트", clientId: suffix)
        XCTAssertEqual(item.id, retry.id)
        let before = try await b.shoppingItems()
        XCTAssertEqual(before, [item])
        let notices = try await b.shoppingNotifications()
        XCTAssertEqual(notices.map(\.itemId), [item.id])
        XCTAssertEqual(notices.first?.authorName, authorName)
        let own = try await a.shoppingNotifications()
        XCTAssertTrue(own.isEmpty)
        try await b.readShoppingNotifications(ids: [item.id])
        let read = try await b.shoppingNotifications()
        XCTAssertTrue(read.isEmpty)
        try await b.purchaseShoppingItem(id: item.id)
        let after = try await a.shoppingItems()
        XCTAssertTrue(after.isEmpty)
    }

    private func verifyContributionMovesTwoBalancesWithoutSpendingAndReplaysSafely(shared: LedgerAPI,
                                                                                 personal: LedgerAPI) async throws {
        let sharedBank = "공용 통장"
        let privateBank = "비공개 통장"
        try await writeFixture(shared, "assets", method: "PUT", body: ["name": sharedBank, "kind": "bank", "opening_balance_krw": 0])
        try await writeFixture(personal, "assets", method: "PUT", body: ["name": privateBank, "kind": "bank", "opening_balance_krw": 500_000])
        let options = try await personal.contributionOptions()
        XCTAssertEqual(options.personalAccounts, [privateBank])
        XCTAssertEqual(options.sharedAccounts, [sharedBank])
        let date = try XCTUnwrap(LedgerCalendar.parseDay("2026-09-30"))
        var draft = ContributionDraft(date: date, amount: "300000", personalAccount: privateBank, sharedAccount: sharedBank)
        let attempt = try draft.review(householdID: options.sharedHouseholdId, householdName: options.sharedHouseholdName, editing: nil)
        let created = try await personal.submitContribution(attempt)
        let replay = try await personal.submitContribution(attempt)
        XCTAssertEqual(replay.id, created.id)
        let personalAssets = try await personal.assets(asOf: date)
        let sharedAssets = try await shared.assets(asOf: date)
        XCTAssertEqual(personalAssets.assets.first { $0.name == privateBank }?.balanceKrw, 200_000)
        XCTAssertEqual(sharedAssets.assets.first { $0.name == sharedBank }?.balanceKrw, 300_000)
        let publicRows = try await shared.contributions(month: "2026-09")
        let publicRow = try XCTUnwrap(publicRows.first)
        XCTAssertEqual(publicRows.count, 1)
        XCTAssertNotEqual(publicRow.id, created.id)
        XCTAssertNil(publicRow.personalAccount)
        XCTAssertNil(publicRow.sharedHouseholdId)
        XCTAssertEqual(publicRow.amountKrw, 300_000)
        let sharedSummary = try await shared.summary(month: "2026-09")
        let personalSummary = try await personal.summary(month: "2026-09")
        XCTAssertEqual(sharedSummary.incomeKrw, 0)
        XCTAssertEqual(personalSummary.netExpenseKrw, 0)

        draft.date = try XCTUnwrap(LedgerCalendar.parseDay("2026-10-01"))
        draft.amount = "250000"
        let correction = try draft.review(householdID: options.sharedHouseholdId, editing: created)
        let corrected = try await personal.submitContribution(correction)
        let previousMonth = try await shared.contributions(month: "2026-09")
        let nextMonth = try await shared.contributions(month: "2026-10")
        XCTAssertTrue(previousMonth.isEmpty)
        XCTAssertEqual(nextMonth.map(\.amountKrw), [250_000])
        let cancellation = try ContributionAttempt.cancel(corrected)
        let cancelled = try await personal.submitContribution(cancellation)
        let repeatedCancellation = try await personal.submitContribution(cancellation)
        XCTAssertEqual(cancelled.cancelled, true)
        XCTAssertEqual(repeatedCancellation.id, corrected.id)
        let afterCancellation = try await shared.contributions(month: "2026-10")
        XCTAssertTrue(afterCancellation.isEmpty)
    }

    private func verifyCardStatementKeepsTheCurrentBillSeparateFromLaterPurchases(owner: LedgerAPI, client: LedgerAPI) async throws {
        let card = "가상 + & 신용카드"
        let bank = "대조용 은행"
        try await writeFixture(owner, "assets", method: "PUT", body: ["name": card, "kind": "credit_card", "opening_balance_krw": 0])
        try await writeFixture(owner, "assets", method: "PUT", body: ["name": bank, "kind": "bank", "opening_balance_krw": 200_000])
        let closing = try XCTUnwrap(LedgerCalendar.parseDay("2026-10-10"))
        let later = try XCTUnwrap(LedgerCalendar.parseDay("2026-10-20"))
        let paidDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-10-30"))
        var first = EntryDraft(date: closing)
        first.account = card
        first.amountText = "70000"
        try await client.save(first)
        var second = EntryDraft(date: later)
        second.account = card
        second.amountText = "40000"
        try await client.save(second)
        let statement = try await client.saveCardStatement(card: card, date: closing, amount: 70_000)
        let cards = try await client.cardStatements(asOf: later)
        XCTAssertEqual(cards.statements.map(\.card), [card])
        let before = try await client.cardStatementDetail(statement, asOf: later)
        XCTAssertEqual(before.currentDueKrw, 70_000)
        XCTAssertEqual(before.nextDueKrw, 40_000)
        XCTAssertEqual(before.totalUnpaidKrw, 110_000)
        XCTAssertEqual(before.entries.map(\.entry.amountKrw).sorted(), [40_000, 70_000])
        let entry = try XCTUnwrap(before.entries.first { $0.cohort == .statement }?.entry)
        let fetched = try await client.entry(id: entry.id)
        XCTAssertEqual(fetched.amountKrw, 70_000)

        var payment = EntryDraft(date: paidDay)
        payment.kind = .cardPayment
        payment.account = bank
        payment.counterAccount = card
        payment.amountText = "70000"
        try await client.save(payment)
        let after = try await client.cardStatementDetail(statement, asOf: paidDay)
        XCTAssertEqual(after.currentDueKrw, 0)
        XCTAssertEqual(after.totalUnpaidKrw, 40_000)
        let summary = try await client.summary(month: "2026-10")
        XCTAssertEqual(summary.netExpenseKrw, 110_000)
        let laterPurchase = try XCTUnwrap(before.entries.first { $0.cohort == .later }?.entry)
        var refund = EntryDraft(refunding: laterPurchase, date: paidDay)
        refund.amountText = "5000"
        try await client.save(refund)
        let afterRefund = try await client.cardStatementDetail(statement, asOf: paidDay)
        XCTAssertEqual(afterRefund.nextDueKrw, 35_000)
        let refundRow = try XCTUnwrap(afterRefund.entries.first { $0.entry.kind == .refund }?.entry)
        let original = try await client.originalExpense(for: refundRow)
        XCTAssertEqual(original.id, laterPurchase.id)
        let corrected = try await client.saveCardStatement(card: card, date: closing, amount: 69_000)
        XCTAssertEqual(corrected.statementAmountKrw, 69_000)
        let difference = try await client.cardStatementDetail(corrected, asOf: paidDay)
        XCTAssertEqual(difference.differenceKrw, -1_000)
        XCTAssertEqual(difference.nextDueKrw, 35_000)
        try await client.deleteCardStatement(corrected)
        let remaining = try await client.cardStatements(asOf: paidDay)
        let ledger = try await client.entries(month: "2026-10")
        XCTAssertTrue(remaining.statements.isEmpty)
        XCTAssertEqual(ledger.count, 4)
    }

    func testNativePersonalLedgerSwitchIsPrivateAndRejectsStaleRequests() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        let ownerEmail = "ledger-owner-\(suffix)@example.test"
        let ownerShared = try await owner.register(email: ownerEmail, password: password,
                                                   name: "작성자", household: .create(name: "가족 장부"))
        let sharedOwnerClient = owner.scoped(to: ownerShared)
        let invite = try await sharedOwnerClient.invite()
        let memberShared = try await member.register(email: "ledger-member-\(suffix)@example.test", password: password,
                                                     name: "가족", household: .join(invite: invite))
        let sharedMemberClient = member.scoped(to: memberShared)
        try await verifyFamilyShopping(owner: sharedOwnerClient, member: sharedMemberClient, authorName: ownerShared.name)
        XCTAssertEqual(ownerShared.ledgerScope, .shared)
        XCTAssertEqual(memberShared.householdId, ownerShared.householdId)

        let month = "2026-11"
        let date = try XCTUnwrap(LedgerCalendar.parseDay(month + "-30"))
        var shared = EntryDraft(date: date)
        shared.amountText = "3500"
        shared.account = "현금"
        shared.memo = "공유 장보기"
        try await sharedOwnerClient.save(shared)

        let ownerPersonal = try await sharedOwnerClient.switchLedger(to: .personal)
        let personalOwnerClient = owner.scoped(to: ownerPersonal)
        XCTAssertEqual(ownerPersonal.ledgerScope, .personal)
        XCTAssertEqual(ownerPersonal.id, ownerShared.id)
        XCTAssertNotEqual(ownerPersonal.householdId, ownerShared.householdId)
        let personalMembers = try await personalOwnerClient.members()
        XCTAssertEqual(personalMembers.map(\.id), [ownerShared.id])

        var staleDraft = EntryDraft(date: date)
        staleDraft.amountText = "9000"
        staleDraft.account = "현금"
        staleDraft.memo = "전환 전에 작성한 거래"
        do {
            try await sharedOwnerClient.save(staleDraft)
            XCTFail("A request pinned to the shared ledger wrote into the newly active personal ledger.")
        } catch let failure as HTTPFailure {
            XCTAssertTrue(failure.ledgerContextChanged)
        }
        do {
            _ = try await sharedOwnerClient.monthSnapshot(month: month)
            XCTFail("A request pinned to the shared ledger read the newly active personal ledger.")
        } catch let failure as HTTPFailure {
            XCTAssertTrue(failure.ledgerContextChanged)
        }
        let restoredProfile = try await sharedOwnerClient.me()
        XCTAssertEqual(restoredProfile.householdId, ownerPersonal.householdId)

        var personal = EntryDraft(date: date)
        personal.amountText = "1200"
        personal.account = "현금"
        personal.memo = "개인 기록"
        try await personalOwnerClient.save(personal)
        let personalSnapshot = try await personalOwnerClient.monthSnapshot(month: month)
        let memberSharedSnapshot = try await sharedMemberClient.monthSnapshot(month: month)
        XCTAssertEqual(personalSnapshot.entries.map(\.memo), ["개인 기록"])
        XCTAssertEqual(personalSnapshot.summary.netExpenseKrw, 1_200)
        XCTAssertEqual(memberSharedSnapshot.entries.map(\.memo), ["공유 장보기"])
        XCTAssertEqual(memberSharedSnapshot.summary.netExpenseKrw, 3_500)

        let memberPersonal = try await sharedMemberClient.switchLedger(to: .personal)
        XCTAssertNotEqual(memberPersonal.householdId, ownerPersonal.householdId)
        let personalMemberClient = member.scoped(to: memberPersonal)
        let memberPersonalSnapshot = try await personalMemberClient.monthSnapshot(month: month)
        XCTAssertTrue(memberPersonalSnapshot.entries.isEmpty)
        var memberPrivateDraft = EntryDraft(date: date)
        memberPrivateDraft.amountText = "2400"
        memberPrivateDraft.account = "현금"
        memberPrivateDraft.memo = "가족 구성원의 개인 기록"
        try await personalMemberClient.save(memberPrivateDraft)
        let ownerBack = try await personalOwnerClient.switchLedger(to: .shared)
        XCTAssertEqual(ownerBack.householdId, ownerShared.householdId)
        let ownerSharedSnapshot = try await owner.scoped(to: ownerBack).monthSnapshot(month: month)
        XCTAssertEqual(ownerSharedSnapshot.entries.map(\.memo), ["공유 장보기"])
        try await verifyContributionMovesTwoBalancesWithoutSpendingAndReplaysSafely(shared: owner.scoped(to: ownerBack),
                                                                                    personal: personalMemberClient)
        let memberBack = try await personalMemberClient.switchLedger(to: .shared)
        XCTAssertEqual(memberBack.householdId, ownerShared.householdId)
        XCTAssertEqual(memberBack.role, "member")

        let selectedPersonalAgain = try await owner.scoped(to: ownerBack).switchLedger(to: .personal)
        XCTAssertEqual(selectedPersonalAgain.householdId, ownerPersonal.householdId)
        let freshLoginClient = LedgerAPI(address: address, configuration: .ephemeral)
        let freshLogin = try await freshLoginClient.login(email: ownerEmail, password: password)
        XCTAssertEqual(freshLogin.ledgerScope, .shared)
        XCTAssertEqual(freshLogin.householdId, ownerShared.householdId)

        let departure = try await member.scoped(to: memberBack).leaveHousehold(password: password)
        XCTAssertEqual(departure, .completed)
        let afterDeparture = try await member.login(email: memberShared.email, password: password)
        XCTAssertEqual(afterDeparture.ledgerScope, .personal)
        XCTAssertEqual(afterDeparture.sharedAvailable, false)
        XCTAssertEqual(afterDeparture.householdId, memberPersonal.householdId)
        let retained = try await member.scoped(to: afterDeparture).monthSnapshot(month: month)
        XCTAssertEqual(retained.entries.map(\.memo), ["가족 구성원의 개인 기록"])
        XCTAssertEqual(retained.summary.netExpenseKrw, 2_400)
    }

    func testNativeMonthlySnapshotStaysConsistentAcrossAFamilyCorrectionAndMonthMove() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let reader = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        _ = try await owner.register(email: "owner-\(suffix)@example.test", password: password,
                                     name: "작성자", household: "가족 장부", invite: "")
        let invite = try await owner.invite()
        _ = try await reader.register(email: "reader-\(suffix)@example.test", password: password,
                                      name: "구성원", household: "", invite: invite)
        var shopping = EntryDraft(date: try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30")))
        shopping.amountText = "35,000"
        shopping.account = "현금"
        shopping.memo = "장보기"
        try await owner.save(shopping)

        let before = try await reader.monthSnapshot(month: "2026-11")
        let original = try XCTUnwrap(before.entries.first)
        XCTAssertEqual(original.amountKrw, 35_000)
        XCTAssertEqual(before.summary.netExpenseKrw, 35_000)
        XCTAssertEqual(before.summary.transactionCount, 1)

        var corrected = EntryDraft(entry: original)
        corrected.amountText = "30,000"
        try await owner.save(corrected, editing: original)

        let afterCorrection = try await reader.monthSnapshot(month: "2026-11")
        XCTAssertEqual(afterCorrection.entries.map(\.id), [original.id])
        XCTAssertEqual(afterCorrection.entries.map(\.amountKrw), [30_000])
        XCTAssertEqual(afterCorrection.summary.netExpenseKrw, 30_000)
        XCTAssertEqual(before.entries.map(\.amountKrw), [35_000])
        XCTAssertEqual(before.summary.netExpenseKrw, 35_000)

        let correctedEntry = try XCTUnwrap(afterCorrection.entries.first)
        var moved = EntryDraft(entry: correctedEntry)
        moved.date = try XCTUnwrap(LedgerCalendar.parseDay("2026-12-01"))
        try await owner.save(moved, editing: correctedEntry)

        let emptyMonth = try await reader.monthSnapshot(month: "2026-11")
        XCTAssertTrue(emptyMonth.entries.isEmpty)
        XCTAssertEqual(emptyMonth.summary.netExpenseKrw, 0)
        XCTAssertEqual(emptyMonth.summary.transactionCount, 0)

        let after = try await reader.monthSnapshot(month: "2026-12")
        XCTAssertEqual(after.entries.map(\.id), [original.id])
        XCTAssertEqual(after.entries.map(\.amountKrw), [30_000])
        XCTAssertEqual(after.summary.netExpenseKrw, 30_000)
        XCTAssertEqual(after.summary.transactionCount, 1)
    }

    func testNativeSignupRejectsBlankJoinAndKeepsTheAccountInTheInvitedHousehold() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let email = "Straße-ꭰ-\(UUID().uuidString)@example.test"
        let password = "test-only-password"
        let ownerProfile = try await owner.register(email: "owner-\(email)", password: password, name: "작성자",
                                                    household: .create(name: "공유 장부"))
        let invite = try await owner.invite()

        do {
            _ = try await member.register(email: email, password: password, name: "가족",
                                          household: .join(invite: " \t\n "))
            XCTFail("A blank invitation was accepted.")
        } catch is LedgerMessage {}
        do {
            _ = try await member.login(email: email, password: password)
            XCTFail("A blank invitation created an account.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 401)
        }

        let createdMember = try await member.register(email: email, password: password, name: "가족",
                                                       household: .join(invite: "  \(invite)  "))
        try await member.logout()
        let profile = try await member.login(email: email, password: password)
        XCTAssertEqual(profile.id, createdMember.id)
        XCTAssertEqual(profile.householdId, ownerProfile.householdId)
        XCTAssertEqual(profile.role, "member")
        let membersAfterLogin = try await owner.members()
        XCTAssertEqual(Set(membersAfterLogin.map(\.id)), [ownerProfile.id, profile.id])
    }

    func testNativeScheduleReplaysOnlyTheOriginalConfirmedBatch() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        let email = "schedule-owner-\(suffix)@example.test"
        let author = try await owner.register(email: email, password: password,
                                              name: "작성자", household: "공유 장부", invite: "")
        let invite = try await owner.invite()
        let viewer = try await member.register(email: "schedule-member-\(suffix)@example.test", password: password,
                                               name: "가족", household: "", invite: invite)
        let now = Date()
        let start = LedgerCalendar.month(LedgerCalendar.shift(now, months: -121)) + "-01"
        let last = LedgerCalendar.month(LedgerCalendar.shift(now, months: -2)) + "-01"
        let currentMonth = LedgerCalendar.month(now)
        try await writeFixture(owner, "schedules", method: "POST", body: [
            "name": "생활비", "mode": "monthly", "kind": "expense", "amount_krw": 1250,
            "start_date": start, "category": "생활용품", "account": "현금",
        ])
        let familySchedules = try await member.schedules()
        let schedule = try XCTUnwrap(familySchedules.first)
        XCTAssertEqual(schedule.postedCount, 0)
        XCTAssertEqual(schedule.postedHistory?.count, 0)
        XCTAssertNil(schedule.postedHistory?.latest)
        XCTAssertEqual(schedule.nextDate, start)
        XCTAssertEqual(schedule.dueCount, 122)
        XCTAssertNil(schedule.confirmation(for: viewer.id))
        let original = try XCTUnwrap(schedule.confirmation(for: author.id))
        XCTAssertEqual(original.preview.throughCount, 120)
        XCTAssertEqual(original.preview.firstDate, start)
        XCTAssertEqual(original.preview.lastDate, last)
        XCTAssertEqual(original.preview.amountKrw, "150000")
        let before = try await member.summary(month: String(last.prefix(7)))
        XCTAssertEqual(before.netExpenseKrw, 0)

        let otherDevice = LedgerAPI(address: address, configuration: .ephemeral)
        let signedIn = try await otherDevice.login(email: email, password: password)
        let sharedOwner = owner.scoped(to: author)
        let sharedMember = member.scoped(to: viewer)
        let secondOwner = otherDevice.scoped(to: signedIn)
        async let ownerAttempt = sharedOwner.postSchedule(original)
        async let repeatAttempt = secondOwner.postSchedule(original)
        do {
            _ = try await sharedMember.postSchedule(original)
            XCTFail("Another family member posted the schedule.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 403)
        }

        let results = try await [ownerAttempt, repeatAttempt].sorted { $0.postedCount < $1.postedCount }
        XCTAssertEqual(results.map(\.postedCount), [0, 120])
        XCTAssertEqual(results.map(\.amountKrwExact), ["0", "150000"])
        XCTAssertEqual(results.map(\.remainingDue), [2, 2])
        let advanced = try await owner.schedules()
        let refreshed = try XCTUnwrap(advanced.first)
        let next = try XCTUnwrap(refreshed.confirmation(for: author.id))
        XCTAssertEqual(next.preview.throughCount, 122)
        XCTAssertEqual(refreshed.postedCount, 120)
        let observed = try await member.schedules()
        XCTAssertEqual(observed.first?.postedHistory?.count, 120)
        XCTAssertEqual(observed.first?.postedHistory?.latest?.scheduledDate, last)
        XCTAssertEqual(observed.first?.postedHistory?.latest?.transactionDate, last)
        XCTAssertEqual(observed.first?.postedHistory?.latest?.amountKrw, 1250)

        // A device that lost the first reply still holds the original confirmation.
        let retry = try await owner.postSchedule(original)
        XCTAssertEqual(retry.postedCount, 0)
        XCTAssertEqual(retry.amountKrwExact, "0")
        XCTAssertEqual(retry.remainingDue, 2)
        let posted = try await member.entries(month: String(last.prefix(7)))
        let postedSummary = try await member.summary(month: String(last.prefix(7)))
        let stillPlanned = try await member.summary(month: currentMonth)
        XCTAssertEqual(posted.map(\.transactionDate), [last])
        XCTAssertEqual(postedSummary.netExpenseKrw, 1250)
        XCTAssertEqual(stillPlanned.netExpenseKrw, 0)

        let personalProfile = try await sharedOwner.switchLedger(to: .personal)
        let personalOwner = owner.scoped(to: personalProfile)
        let emptyPersonal = try await personalOwner.schedules()
        XCTAssertTrue(emptyPersonal.isEmpty)
        let personalDate = currentMonth + "-01"
        try await writeFixture(personalOwner, "schedules", method: "POST", body: [
            "name": "개인 할부", "mode": "installment", "kind": "expense", "amount_krw": 700,
            "start_date": personalDate, "count": 1, "category": "생활용품", "account": "현금",
        ])
        let planned = try await personalOwner.schedules()
        let personal = try XCTUnwrap(planned.first)
        XCTAssertEqual(personal.savedCount, 0)
        XCTAssertEqual(personal.nextDate, personalDate)
        let personalConfirmation = try XCTUnwrap(personal.confirmation(for: author.id))
        _ = try await personalOwner.postSchedule(personalConfirmation)
        let personalSchedules = try await personalOwner.schedules()
        let completed = try XCTUnwrap(personalSchedules.first)
        XCTAssertFalse(completed.active)
        XCTAssertNil(completed.nextDate)
        XCTAssertEqual(completed.savedCount, 1)
        XCTAssertEqual(completed.postedHistory?.latest?.transactionDate, personalDate)
        let sharedSchedules = try await member.schedules()
        XCTAssertEqual(sharedSchedules.map(\.id), [schedule.id])
        let personalSummary = try await personalOwner.summary(month: currentMonth)
        let sharedSummary = try await member.summary(month: currentMonth)
        XCTAssertEqual(personalSummary.netExpenseKrw, 700)
        XCTAssertEqual(sharedSummary.netExpenseKrw, 0)
    }

    func testNativeAssetChoicesAreHouseholdScopedAndCustomDebitAffectsLinkedBank() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let outsider = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        _ = try await owner.register(email: "asset-owner-\(suffix)@example.test", password: password,
                                     name: "관리자", household: "공유 장부", invite: "")
        let invite = try await owner.invite()
        _ = try await member.register(email: "asset-member-\(suffix)@example.test", password: password,
                                      name: "구성원", household: "", invite: invite)
        _ = try await outsider.register(email: "asset-outsider-\(suffix)@example.test", password: password,
                                        name: "다른 사람", household: "별도 장부", invite: "")
        let bank = "공용 생활비 통장"
        let debit = "파란_우리집 Debit 카드"
        try await writeFixture(owner, "assets", method: "PUT", body: ["name": bank, "kind": "bank", "opening_balance_krw": 550_000])
        try await writeFixture(owner, "assets", method: "PUT", body: ["name": debit, "kind": "debit_card",
                                                                       "linked_bank_account": bank, "opening_balance_krw": 0])
        try await writeFixture(outsider, "assets", method: "PUT", body: ["name": "별도 통장", "kind": "bank", "opening_balance_krw": 200_000])
        let choices = try await member.assetOptions()
        let separateChoices = try await outsider.assetOptions()
        XCTAssertEqual(Set(choices.names(for: .expense)), Set([bank, debit]))
        XCTAssertEqual(choices.names(for: .transfer), [bank])
        XCTAssertEqual(separateChoices.names(for: .expense), ["별도 통장"])
        let before = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-28"))
        let purchaseDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-29"))
        let refundDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        let opening = try await member.assets(asOf: before)
        let beforeComparison = try opening.reconcile(account: debit, observed: "550000")
        XCTAssertEqual(beforeComparison.ledgerBalance, 550_000)
        XCTAssertEqual(beforeComparison.difference, 0)
        var purchase = EntryDraft(date: purchaseDay)
        purchase.account = try XCTUnwrap(choices.names(for: .expense).first { $0 == debit })
        purchase.amountText = "50000"
        try await member.save(purchase)
        let afterPurchase = try await owner.assets(asOf: purchaseDay)
        let afterComparison = try afterPurchase.reconcile(account: debit, observed: "500000")
        XCTAssertEqual(afterComparison.ledgerBalance, 500_000)
        XCTAssertEqual(afterComparison.difference, 0)
        let purchases = try await owner.entries(month: "2026-11")
        let source = try XCTUnwrap(purchases.first)
        XCTAssertEqual(source.account, debit)
        var refund = EntryDraft(refunding: source, date: refundDay)
        refund.amountText = "5000"
        try await owner.save(refund)
        let afterRefund = try await member.assets(asOf: refundDay)
        XCTAssertEqual(afterRefund.assets.first { $0.name == bank }?.balanceKrw, 505_000)
        let summary = try await member.summary(month: "2026-11")
        XCTAssertEqual(summary.netExpenseKrw, 45_000)
    }

    func testNativeReportMatchesParentAndChildBudgetsAcrossRenameAndArchive() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        _ = try await owner.register(email: "categories-\(UUID().uuidString)@example.test", password: "test-only-password",
                                     name: "분류 시험", household: "가족 장부", invite: "")
        let options = try await owner.categories()
        let parent = try XCTUnwrap(options.first { $0.kind == .expense && $0.path == "식비" })
        let child = try XCTUnwrap(options.first { $0.path == "식비 > 장보기" })
        let month = "2026-11"
        for path in [parent.path, child.path] {
            try await writeFixture(owner, "budgets", method: "PUT", body: ["month": month, "category": path, "amount_krw": 60_000])
        }
        let day = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-15"))
        for (path, account, amount) in [(parent.path, "현금", "8000"), (child.path, "생활비 카드", "35000"),
                                        ("식비 > 직접 기록", "현금", "3000")] {
            var draft = EntryDraft(date: day)
            draft.category = path
            draft.account = account
            draft.amountText = amount
            try await owner.save(draft)
        }
        let beforeRename = try await owner.entries(month: month)
        let purchase = try XCTUnwrap(beforeRename.first { $0.category == child.path })
        XCTAssertNil(purchase.reportGroup)
        var refund = EntryDraft(refunding: purchase, date: day)
        refund.amountText = "7000"
        try await owner.save(refund)
        try await writeFixture(owner, "categories/\(parent.id)", method: "PATCH", body: ["name": "먹거리"])
        try await writeFixture(owner, "categories/\(child.id)", method: "PATCH", body: ["name": "시장", "archived": true])

        let active = LedgerCategoryOption.available(try await owner.categories(), for: .expense)
        XCTAssertFalse(active.contains { $0.id == child.id })
        XCTAssertTrue(active.contains { $0.id == parent.id && $0.path == "먹거리" })
        let entries = try await owner.entries(month: month, categoryPaths: true)
        let categories = LedgerExpenseCategory.grouped(entries)
        XCTAssertEqual(categories.map(\.id), ["먹거리", "식비 > 직접 기록"])
        let food = try XCTUnwrap(categories.first)
        let market = food.selection(account: "생활비 카드", child: "먹거리 > 시장")
        XCTAssertEqual(food.detailPaths, ["먹거리", "먹거리 > 시장"])
        XCTAssertEqual(food.selection(child: "먹거리").netExpenseKrw, 8_000)
        XCTAssertEqual(Set(market.entries.map(\.kind)), [.expense, .refund])
        XCTAssertTrue(market.entries.allSatisfy { $0.category == "식비 > 장보기" })
        XCTAssertEqual(market.netExpenseKrw, 28_000)
        XCTAssertEqual(food.netExpenseKrw, 36_000)
        let summary = try await owner.summary(month: month)
        XCTAssertEqual(categories.reduce(0) { $0 + $1.netExpenseKrw }, Decimal(summary.netExpenseKrw))
        let budgets = try await owner.budgets(month: month)
        XCTAssertEqual(budgets.first { $0.category == "먹거리" }?.spentKrw, food.netExpenseKrw)
        XCTAssertEqual(budgets.first { $0.category == "먹거리 > 시장" }?.spentKrw, market.netExpenseKrw)
        let close = try await owner.monthClose(month: month, cutoff: day)
        let foodBudget = try XCTUnwrap(close.budgets.first { $0.category == "먹거리" })
        XCTAssertEqual(close.budgetSpending(for: foodBudget).netExpenseKrw, 36_000)
        XCTAssertTrue(close.uncategorized.entries.isEmpty)
    }

    @MainActor
    func testNativeFavoriteSharesSavedDetailsAndCreatesOnlyTheNextDayDraft() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let partner = LedgerAPI(address: address, configuration: .ephemeral)
        let outsider = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString.lowercased()
        let password = "test-only-password"
        _ = try await owner.register(email: "owner-\(suffix)@example.test", password: password,
                                     name: "하나", household: "생활비", invite: "")
        let invite = try await owner.invite()
        let familyUser = try await partner.register(email: "partner-\(suffix)@example.test", password: password,
                                                    name: "두리", household: "", invite: invite)
        _ = try await outsider.register(email: "stranger-\(suffix)@example.test", password: password,
                                        name: "세나", household: "다른 가구", invite: "")
        let firstDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-29"))
        let nextDay = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        var first = EntryDraft(date: firstDay)
        first.account = "생활비 카드"
        first.amountText = "35000"
        first.merchant = "마트"
        first.tagsText = "장보기, 가족"
        try await owner.save(first)

        let initial = try await owner.entries(month: "2026-11")
        let purchase = try XCTUnwrap(initial.first)
        let scope = LedgerSessionScope(server: address.url, userId: purchase.authorId, householdId: familyUser.householdId)
        let favoriteSaves = PendingFavoriteSaves()
        var savedBeforeResponseWasLost: EntryPreset?
        do {
            _ = try await favoriteSaves.save(entry: purchase, name: "  마트 장보기  ", scope: scope) { payload in
                savedBeforeResponseWasLost = try await owner.savePreset(payload)
                throw URLError(.networkConnectionLost)
            }
            XCTFail("The response was expected to be lost after saving.")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .networkConnectionLost)
        }
        let otherUser = LedgerSessionScope(server: address.url, userId: familyUser.id, householdId: scope.householdId)
        let otherHousehold = LedgerSessionScope(server: address.url, userId: scope.userId, householdId: "different-household")
        XCTAssertNil(favoriteSaves.pendingName(for: purchase, scope: otherUser))
        XCTAssertNil(favoriteSaves.pendingName(for: purchase, scope: otherHousehold))
        let reopenedName = try XCTUnwrap(favoriteSaves.pendingName(for: purchase, scope: scope))
        XCTAssertEqual(reopenedName, "마트 장보기")
        let saved = try await favoriteSaves.save(entry: purchase, name: reopenedName, scope: scope, submit: owner.savePreset)
        XCTAssertEqual(saved.id, savedBeforeResponseWasLost?.id)
        XCTAssertNil(favoriteSaves.pendingName(for: purchase, scope: scope))
        let outsideFavorites = try await outsider.presets()
        XCTAssertTrue(outsideFavorites.isEmpty)

        let favorites = try await partner.presets()
        XCTAssertEqual(favorites.map(\.id), [saved.id])
        let favorite = try XCTUnwrap(favorites.first)
        var next = EntryDraft(date: nextDay)
        next.apply(favorite)
        next.amountText = "28000"
        try await partner.save(next)

        let shared = try await owner.entries(month: "2026-11")
        XCTAssertEqual(shared.map(\.transactionDate), ["2026-11-30", "2026-11-29"])
        XCTAssertEqual(shared.map(\.amountKrw), [28_000, 35_000])
        XCTAssertTrue(shared.allSatisfy { $0.merchant == "마트" && $0.tags == ["장보기", "가족"] })
        XCTAssertEqual(shared.first?.payerId, familyUser.id)
        XCTAssertNotNil(shared.first?.recordedAtTitle)
        let food = try XCTUnwrap(LedgerExpenseCategory.grouped(shared).first)
        XCTAssertEqual(food.id, "식비")
        XCTAssertEqual(food.selection(account: "생활비 카드").netExpenseKrw, 63_000)
        let alternateName = "주말 장보기"
        var deletedFavoriteID: String?
        do {
            _ = try await favoriteSaves.save(entry: purchase, name: alternateName, scope: scope) { payload in
                let created = try await owner.savePreset(payload)
                deletedFavoriteID = created.id
                let url = address.url.appendingPathComponent("api/presets/\(created.id)")
                var delete = URLRequest(url: url)
                delete.httpMethod = "DELETE"
                delete.setValue(address.url.absoluteString, forHTTPHeaderField: "Origin")
                let (_, response) = try await owner.session.data(for: delete)
                XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 204)
                throw URLError(.networkConnectionLost)
            }
            XCTFail("The second response was also expected to be lost.")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .networkConnectionLost)
        }
        do {
            _ = try await favoriteSaves.save(entry: purchase, name: alternateName, scope: scope, submit: owner.savePreset)
            XCTFail("A deleted favorite still accepted a replay.")
        } catch let error as HTTPFailure {
            XCTAssertEqual(error.status, 410)
        }
        XCTAssertNil(favoriteSaves.pendingName(for: purchase, scope: scope))
        let recreated = try await favoriteSaves.save(entry: purchase, name: alternateName, scope: scope, submit: owner.savePreset)
        XCTAssertNotEqual(recreated.id, deletedFavoriteID)
        XCTAssertNotEqual(recreated.id, saved.id)
    }

    func testNativeClientSharesEntriesWithinHousehold() async throws {
        let address = try integrationAddress()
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

        let entry = try XCTUnwrap(entries.first)
        do {
            try await member.delete(entry: entry)
            XCTFail("A member deleted another author's entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 403)
        }

        var edit = EntryDraft(entry: entry)
        edit.amountText = "8,000"
        try await owner.save(edit, editing: entry)
        let updated = try await member.summary(month: "2026-11")
        XCTAssertEqual(updated.netExpenseKrw, 8_000)
        let latest = try await owner.entry(id: entry.id)
        try await owner.delete(entry: latest)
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

    func testNativeClientPreservesDetailsAndAppliesCrossMonthPartialRefund() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let outsider = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        let ownerProfile = try await owner.register(email: "owner-\(suffix)@example.test", password: password,
                                                    name: "하나", household: "가족 장부", invite: "")
        let invite = try await owner.invite()
        let memberProfile = try await member.register(email: "member-\(suffix)@example.test", password: password,
                                                      name: "두리", household: "", invite: invite)
        let outsiderProfile = try await outsider.register(email: "outsider-\(suffix)@example.test", password: password,
                                                          name: "보람", household: "별도 장부", invite: "")

        let purchaseDate = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        var purchase = EntryDraft(date: purchaseDate)
        purchase.amountText = "10,000"
        purchase.account = "공동 카드"
        purchase.merchant = "동네 마트"
        purchase.tagsText = "장보기, 가족"
        purchase.selectPayer(memberProfile.id, editing: false)
        try await owner.save(purchase)
        let purchases = try await member.monthSnapshot(month: "2026-11").entries
        let original = try XCTUnwrap(purchases.first)
        let timestamp = try XCTUnwrap(original.recordedAt)
        XCTAssertNotNil(original.recordedAtTitle)
        XCTAssertEqual(original.transactionDate, "2026-11-30")
        XCTAssertEqual(original.authorName, "하나")
        XCTAssertEqual(original.authorId, ownerProfile.id)
        XCTAssertEqual(original.payerId, memberProfile.id)
        XCTAssertEqual(original.payerName, "두리")
        XCTAssertEqual(original.merchant, "동네 마트")
        XCTAssertEqual(original.tags, ["장보기", "가족"])
        var editedPurchase = EntryDraft(entry: original)
        editedPurchase.selectPayer(nil, editing: true)
        try await owner.save(editedPurchase, editing: original)
        let detailAfterEdit = try await member.entry(id: original.id)
        XCTAssertEqual(detailAfterEdit.recordedAt, timestamp)
        XCTAssertEqual(detailAfterEdit.payerId, ownerProfile.id)
        do {
            _ = try await outsider.entry(id: original.id)
            XCTFail("A different household read a family member’s transaction.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }

        let refundDate = try XCTUnwrap(LedgerCalendar.parseDay("2026-12-01"))
        var refund = EntryDraft(refunding: original, date: refundDate)
        refund.amountText = "2,500"
        do {
            try await outsider.save(refund)
            XCTFail("Another household linked a private purchase.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }
        try await member.save(refund)
        let recovered = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(refund))
        try await member.save(recovered)
        let refunds = try await owner.entries(month: "2026-12")
        XCTAssertEqual(refunds.count, 1)
        let recorded = try XCTUnwrap(refunds.first)
        XCTAssertEqual(recorded.originalEntryId, original.id)
        XCTAssertEqual(recorded.category, original.category)
        XCTAssertEqual(recorded.account, original.account)
        XCTAssertEqual(recorded.authorId, memberProfile.id)
        XCTAssertEqual(recorded.payerId, ownerProfile.id)

        let ownerShared = owner.scoped(to: ownerProfile)
        let memberShared = member.scoped(to: memberProfile)
        for familyClient in [ownerShared, memberShared] {
            let source = try await familyClient.originalExpense(for: recorded)
            XCTAssertEqual(source.id, original.id)
            XCTAssertEqual(source.transactionDate, "2026-11-30")
            XCTAssertEqual(source.title, "동네 마트")
            XCTAssertEqual(source.merchant, "동네 마트")
            XCTAssertEqual(source.amountKrw, 10_000)
        }
        do {
            _ = try await outsider.scoped(to: outsiderProfile).originalExpense(for: recorded)
            XCTFail("An unrelated household read the refund's source.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }

        var edited = EntryDraft(entry: recorded)
        edited.merchant = ""
        edited.tagsText = "반품"
        edited.selectPayer(memberProfile.id, editing: true)
        try await member.save(edited, editing: recorded)
        let customPayer = try await owner.entries(month: "2026-12")
        XCTAssertEqual(customPayer.first?.payerId, memberProfile.id)
        let updatedRefund = try XCTUnwrap(customPayer.first)
        var defaultPayerEdit = EntryDraft(entry: updatedRefund)
        defaultPayerEdit.selectPayer(nil, editing: true)
        try await member.save(defaultPayerEdit, editing: updatedRefund)
        let editedRefunds = try await owner.entries(month: "2026-12")
        XCTAssertEqual(editedRefunds.first?.originalEntryId, original.id)
        XCTAssertEqual(editedRefunds.first?.merchant, "")
        XCTAssertEqual(editedRefunds.first?.tags, ["반품"])
        XCTAssertEqual(editedRefunds.first?.payerId, ownerProfile.id)

        var excessive = EntryDraft(refunding: original, date: refundDate)
        excessive.amountText = "7,501"
        do {
            try await owner.save(excessive)
            XCTFail("Refunds exceeded the original purchase.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 409)
        }
        let november = try await owner.summary(month: "2026-11")
        let december = try await owner.summary(month: "2026-12")
        XCTAssertEqual(november.netExpenseKrw, 10_000)
        XCTAssertEqual(december.netExpenseKrw, -2_500)
        let novemberCategory = try XCTUnwrap(LedgerExpenseCategory.grouped(purchases).first)
        let decemberCategory = try XCTUnwrap(LedgerExpenseCategory.grouped(editedRefunds).first)
        XCTAssertEqual(novemberCategory.selection(account: original.account).netExpenseKrw, Decimal(november.netExpenseKrw))
        let cardRefunds = decemberCategory.selection(account: original.account)
        XCTAssertEqual(cardRefunds.entries.map(\.id), [recorded.id])
        XCTAssertEqual(cardRefunds.netExpenseKrw, Decimal(december.netExpenseKrw))

        let personalProfile = try await ownerShared.switchLedger(to: .personal)
        do {
            _ = try await ownerShared.originalExpense(for: recorded)
            XCTFail("A stale shared-ledger request resolved a refund after the ledger switched.")
        } catch let failure as HTTPFailure {
            XCTAssertTrue(failure.ledgerContextChanged)
        }
        do {
            _ = try await owner.scoped(to: personalProfile).originalExpense(for: recorded)
            XCTFail("The personal ledger read a shared refund's source.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }
    }

    func testNativeClientReadsHouseholdAssetsMonthCloseAndBudgetsAndReusesPreset() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let outsider = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        let ownerProfile = try await owner.register(email: "owner-\(suffix)@example.test", password: password,
                                                    name: "혁준", household: "가족 장부", invite: "")
        let invite = try await owner.invite()
        let memberProfile = try await member.register(email: "member-\(suffix)@example.test", password: password,
                                                      name: "소진", household: "", invite: invite)
        let outsiderProfile = try await outsider.register(email: "outsider-\(suffix)@example.test", password: password,
                                                          name: "보람", household: "별도 장부", invite: "")

        try await writeFixture(owner, "assets", method: "PUT",
                               body: ["name": "생활비 통장", "kind": "bank", "opening_balance_krw": 100_000])
        try await writeFixture(owner, "assets", method: "PUT",
                               body: ["name": "공동 카드", "kind": "credit_card", "opening_balance_krw": -10_000])
        try await writeFixture(owner, "budgets", method: "PUT",
                               body: ["month": "2026-11", "category": "식비", "amount_krw": 50_000])
        try await writeFixture(owner, "presets", method: "POST", body: [
            "name": "가족 저녁", "kind": "expense", "category": "식비",
            "account": "공동 카드", "amount_krw": 9000, "memo": "가족 저녁",
        ])

        let presets = try await member.presets()
        XCTAssertEqual(presets.map(\.name), ["가족 저녁"])
        let initialEntries = try await member.entries(month: "2026-11")
        XCTAssertTrue(initialEntries.isEmpty)
        let date = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30"))
        var draft = EntryDraft(date: date)
        draft.apply(try XCTUnwrap(presets.first))
        draft.amountText = "7,000"
        try await member.save(draft)
        let recovered = try LedgerJSON.decoder.decode(EntryDraft.self, from: LedgerJSON.encoder.encode(draft))
        try await member.save(recovered)
        let entries = try await owner.entries(month: "2026-11")
        XCTAssertEqual(entries.map(\.amountKrw), [7000])

        let cutoff = try XCTUnwrap(LedgerCalendar.parseDay("2026-11-29"))
        let previous = try await member.assets(asOf: cutoff)
        let snapshot = try await member.assets(asOf: date)
        XCTAssertEqual(previous.asOf, "2026-11-29")
        XCTAssertEqual(previous.assets.first { $0.kind == .creditCard }?.unpaidKrw, 10_000)
        XCTAssertEqual(snapshot.asOf, "2026-11-30")
        XCTAssertEqual(snapshot.assets.first { $0.kind == .creditCard }?.unpaidKrw, 17_000)
        XCTAssertEqual(snapshot.assets.first { $0.kind == .bank }?.balanceKrw, 100_000)
        let budgets = try await member.budgets(month: "2026-11")
        XCTAssertEqual(budgets.map(\.category), ["식비"])
        XCTAssertEqual(budgets.first?.spentKrw, 7000)
        XCTAssertEqual(budgets.first?.remainingKrw, 43_000)
        let december = try await member.budgets(month: "2026-12")
        XCTAssertTrue(december.isEmpty)

        let distantAssets = try await outsider.assets(asOf: date)
        let distantBudgets = try await outsider.budgets(month: "2026-11")
        let distantPresets = try await outsider.presets()
        XCTAssertTrue(distantAssets.assets.isEmpty)
        XCTAssertTrue(distantBudgets.isEmpty)
        XCTAssertTrue(distantPresets.isEmpty)

        let rider = LedgerAPI(address: address, configuration: .ephemeral)
        let riderInvite = try await owner.invite()
        let riderProfile = try await rider.register(email: "close-rider-\(suffix)@example.test", password: password,
                                                    name: "세 번째", household: .join(invite: riderInvite))
        try await verifyCardStatementKeepsTheCurrentBillSeparateFromLaterPurchases(owner: owner.scoped(to: ownerProfile),
                                                                                   client: member.scoped(to: memberProfile))
        try await verifyMonthClose(owner: owner.scoped(to: ownerProfile), shopper: member.scoped(to: memberProfile),
                                   rider: rider.scoped(to: riderProfile), outsider: outsider.scoped(to: outsiderProfile))
    }

    private func verifyMonthClose(owner ownerShared: LedgerAPI, shopper shopperShared: LedgerAPI,
                                  rider riderShared: LedgerAPI, outsider: LedgerAPI) async throws {
        let bank = "공동 통장"
        let card = "월말 공동 카드"
        let november = "2025-11", december = "2025-12"
        let midmonth = try XCTUnwrap(LedgerCalendar.parseDay(november + "-15"))
        let lastDay = try XCTUnwrap(LedgerCalendar.parseDay(november + "-30"))
        let refundDay = try XCTUnwrap(LedgerCalendar.parseDay(december + "-02"))
        try await writeFixture(ownerShared, "assets", method: "PUT",
                               body: ["name": bank, "kind": "bank", "opening_balance_krw": 200_000])
        try await writeFixture(ownerShared, "assets", method: "PUT",
                               body: ["name": card, "kind": "credit_card", "opening_balance_krw": 0])
        for month in [november, december] {
            for category in ["", "식비", "식비 > 장보기"] {
                try await writeFixture(ownerShared, "budgets", method: "PUT",
                                       body: ["month": month, "category": category, "amount_krw": 30_000])
            }
        }
        var shopping = EntryDraft(date: lastDay)
        shopping.account = card
        shopping.category = "식비 > 장보기"
        shopping.amountText = "35000"
        try await shopperShared.save(shopping)
        var travel = EntryDraft(date: midmonth)
        travel.account = card
        travel.category = "미분류"
        travel.amountText = "5000"
        try await riderShared.save(travel)
        var payment = EntryDraft(date: lastDay)
        payment.kind = .cardPayment
        payment.account = bank
        payment.counterAccount = card
        payment.amountText = "40000"
        try await ownerShared.save(payment)

        let beforePayment = try await ownerShared.monthClose(month: november, cutoff: midmonth)
        XCTAssertEqual(beforePayment.cards.first { $0.name == card }?.unpaidKrw, 5_000)
        XCTAssertEqual(beforePayment.cardEntries(named: card).map(\.amountKrw), [5_000])

        let close = try await ownerShared.monthClose(month: november, cutoff: lastDay)
        XCTAssertEqual(close.summary.netExpenseKrw, 40_000)
        XCTAssertEqual(close.cards.first { $0.name == card }?.unpaidKrw, 0)
        XCTAssertEqual(close.cards.first { $0.name == "공동 카드" }?.unpaidKrw, 10_000)
        XCTAssertTrue(close.cardEntries(named: "공동 카드").isEmpty)
        XCTAssertEqual(close.assets.assets.first { $0.name == bank }?.balanceKrw, 160_000)
        XCTAssertEqual(close.cardEntries(named: card).count, 3)
        XCTAssertEqual(Set(close.cardEntries(named: card).map(\.kind)), [.expense, .cardPayment])
        XCTAssertEqual(close.uncategorized.entries.map(\.amountKrw), [5_000])
        XCTAssertEqual(close.uncategorized.netExpenseKrw, 5_000)
        XCTAssertEqual(close.budgets.first { $0.category.isEmpty }?.spentKrw, 40_000)
        let parent = try XCTUnwrap(close.budgets.first { $0.category == "식비" })
        let child = try XCTUnwrap(close.budgets.first { $0.category == "식비 > 장보기" })
        XCTAssertEqual(parent.remainingKrw, -5_000)
        XCTAssertEqual(close.budgetSpending(for: parent).entries.map(\.amountKrw), [35_000])
        let original = try XCTUnwrap(close.budgetSpending(for: child).entries.first)
        XCTAssertEqual(original.amountKrw, 35_000)

        var refund = EntryDraft(refunding: original, date: refundDay)
        refund.amountText = "5000"
        try await riderShared.save(refund)
        let decemberClose = try await shopperShared.monthClose(month: december, cutoff: refundDay)
        let decemberFood = try XCTUnwrap(decemberClose.budgets.first { $0.category == "식비" })
        XCTAssertEqual(decemberClose.summary.netExpenseKrw, -5_000)
        XCTAssertEqual(decemberFood.spentKrw, -5_000)
        XCTAssertEqual(decemberFood.remainingKrw, 35_000)
        let refundSpending = decemberClose.budgetSpending(for: decemberFood)
        XCTAssertEqual(refundSpending.netExpenseKrw, -5_000)
        XCTAssertEqual(refundSpending.entries.map(\.originalEntryId), [original.id])
        let novemberAfterRefund = try await shopperShared.monthClose(month: november, cutoff: lastDay)
        XCTAssertEqual(novemberAfterRefund.summary.netExpenseKrw, 40_000)
        XCTAssertEqual(novemberAfterRefund.cards.first { $0.name == card }?.unpaidKrw, 0)

        let privateProfile = try await ownerShared.switchLedger(to: .personal)
        let privateClient = ownerShared.scoped(to: privateProfile)
        var personal = EntryDraft(date: lastDay)
        personal.account = "개인 통장"
        personal.amountText = "12300"
        personal.category = "미분류"
        try await privateClient.save(personal)
        let privateClose = try await privateClient.monthClose(month: november, cutoff: lastDay)
        let stillShared = try await shopperShared.monthClose(month: november, cutoff: lastDay)
        let distant = try await outsider.monthClose(month: november, cutoff: lastDay)
        XCTAssertEqual(privateClose.uncategorized.netExpenseKrw, 12_300)
        XCTAssertTrue(privateClose.cards.isEmpty)
        XCTAssertEqual(stillShared.uncategorized.entries.map(\.account), [card])
        XCTAssertTrue(distant.uncategorized.entries.isEmpty)
        XCTAssertTrue(distant.cards.isEmpty)
        XCTAssertTrue(distant.budgets.isEmpty)
        do {
            _ = try await ownerShared.monthClose(month: november, cutoff: lastDay)
            XCTFail("A stale close request crossed the active ledger boundary.")
        } catch let failure as HTTPFailure {
            XCTAssertTrue(failure.ledgerContextChanged)
        }
    }

    func testNativeEntryChangesRequireTheOpenedRevision() async throws {
        let address = try integrationAddress()
        let first = LedgerAPI(address: address, configuration: .ephemeral)
        let second = LedgerAPI(address: address, configuration: .ephemeral)
        let otherAuthor = LedgerAPI(address: address, configuration: .ephemeral)
        let email = "entry-\(UUID().uuidString)@example.test"
        let password = "test-only-password"
        _ = try await first.register(email: email, password: password, name: "작성자", household: "가족 장부", invite: "")
        _ = try await second.login(email: email, password: password)
        let invite = try await first.invite()
        _ = try await otherAuthor.register(email: "other-" + email, password: password, name: "구성원",
                                           household: "", invite: invite)

        var purchase = EntryDraft(date: try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30")))
        purchase.amountText = "35000"
        purchase.account = "현금"
        try await first.save(purchase)
        let firstList = try await first.entries(month: "2026-11")
        let secondList = try await second.entries(month: "2026-11")
        let openedFirst = try XCTUnwrap(firstList.first)
        let openedSecond = try XCTUnwrap(secondList.first)
        XCTAssertEqual(openedSecond.amountKrw, 35_000)

        var edited = EntryDraft(entry: openedFirst)
        edited.amountText = "30000"
        edited.date = try XCTUnwrap(LedgerCalendar.parseDay("2026-12-01"))
        try await first.save(edited, editing: openedFirst)

        var stale = EntryDraft(entry: openedSecond)
        stale.memo = "다른 기기의 메모"
        do {
            try await second.save(stale, editing: openedSecond)
            XCTFail("A stale memo overwrote the 30,000-won entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 412)
        }
        do {
            try await second.delete(entry: openedSecond)
            XCTFail("A stale editor deleted the 30,000-won entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 412)
        }

        let reviewed = try await second.entry(id: openedSecond.id)
        XCTAssertEqual(reviewed.amountKrw, 30_000)
        XCTAssertEqual(reviewed.transactionDate, "2026-12-01")
        XCTAssertEqual(reviewed.memo, "")
        var reviewedDraft = EntryDraft(entry: reviewed)
        reviewedDraft.memo = stale.memo
        do {
            try await otherAuthor.save(reviewedDraft, editing: reviewed)
            XCTFail("A family member edited another author's entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 403)
        }
        try await second.save(reviewedDraft, editing: reviewed)
        let latest = try await first.entry(id: reviewed.id)
        XCTAssertEqual(latest.amountKrw, 30_000)
        XCTAssertEqual(latest.memo, "다른 기기의 메모")
        try await first.delete(entry: latest)
        do {
            _ = try await second.entry(id: reviewed.id)
            XCTFail("A deleted entry remained available for review.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }
        do {
            try await second.save(reviewedDraft, editing: reviewed)
            XCTFail("A stale editor wrote to a deleted entry.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 404)
        }
    }

    func testNativeMemberCanLeaveWithoutDeletingHistory() async throws {
        let address = try integrationAddress()
        let owner = LedgerAPI(address: address, configuration: .ephemeral)
        let member = LedgerAPI(address: address, configuration: .ephemeral)
        let secondDevice = LedgerAPI(address: address, configuration: .ephemeral)
        let suffix = UUID().uuidString
        let password = "test-only-password"
        _ = try await owner.register(email: "owner-\(suffix)@example.test", password: password,
                                     name: "관리자", household: "가족 장부", invite: "")
        let invite = try await owner.invite()
        let email = "member-\(suffix)@example.test"
        let profile = try await member.register(email: email, password: password,
                                                name: "구성원", household: "", invite: invite)
        _ = try await secondDevice.login(email: email, password: password)

        var draft = EntryDraft(date: try XCTUnwrap(LedgerCalendar.parseDay("2026-11-30")))
        draft.amountText = "2800"
        draft.account = "현금"
        try await member.save(draft)
        do {
            _ = try await owner.leaveHousehold(password: password)
            XCTFail("The owner left the household.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 409)
        }
        do {
            _ = try await member.leaveHousehold(password: "incorrect password")
            XCTFail("Departure accepted an incorrect password.")
        } catch let failure as HTTPFailure {
            XCTAssertEqual(failure.status, 403)
        }
        let signedIn = try await member.me()
        XCTAssertEqual(signedIn.id, profile.id)

        let outcome = try await member.leaveHousehold(password: password)
        XCTAssertEqual(outcome, .completed)
        XCTAssertFalse(member.session.configuration.httpCookieStorage?.cookies(for: address.url)?
            .contains { $0.name == "family_session" } ?? true)
        for device in [member, secondDevice] {
            do {
                _ = try await device.me()
                XCTFail("An old session still worked after departure.")
            } catch let failure as HTTPFailure {
                XCTAssertEqual(failure.status, 401)
            }
        }
        let members = try await owner.members()
        XCTAssertFalse(members.contains { $0.id == profile.id })
        let entries = try await owner.entries(month: "2026-11")
        let retained = try XCTUnwrap(entries.first)
        XCTAssertEqual(retained.authorId, profile.id)
        XCTAssertEqual(retained.authorName, "구성원")
        XCTAssertEqual(retained.amountKrw, 2800)
    }

    private func integrationAddress() throws -> ServerAddress {
        guard let origin = ProcessInfo.processInfo.environment["LEDGER_IOS_TEST_ORIGIN"] else {
            throw XCTSkip("Set LEDGER_IOS_TEST_ORIGIN for the disposable local test server.")
        }
        let address = try ServerAddress(origin, allowLocalHTTP: true)
        try XCTSkipUnless(address.url.scheme == "http", "Use the local HTTP test server.")
        return address
    }

    private func writeFixture(_ client: LedgerAPI, _ endpoint: String,
                              method: String, body: [String: Any]) async throws {
        let url = client.address.url.appendingPathComponent("api").appendingPathComponent(endpoint)
        var request = URLRequest(url: url)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(client.address.url.absoluteString, forHTTPHeaderField: "Origin")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (data, response) = try await client.session.data(for: request)
        let status = try XCTUnwrap((response as? HTTPURLResponse)?.statusCode)
        XCTAssertTrue((200..<300).contains(status), "Fixture \(endpoint): \(String(decoding: data, as: UTF8.self))")
    }
}
