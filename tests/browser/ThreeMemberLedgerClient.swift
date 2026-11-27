import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

// Small command-line adapter for the production Swift client used by three_member_ledger_smoke.py.
@main
struct ThreeMemberLedgerClient {
    struct Transaction: Encodable {
        let id, date, category, account, author, memo: String
        let amount: Int

        init(_ entry: LedgerEntry) {
            id = entry.id
            date = entry.transactionDate
            category = entry.category
            account = entry.account
            author = entry.authorName
            memo = entry.memo ?? ""
            amount = entry.amountKrw
        }
    }

    struct Month: Encodable {
        let income, expense, transfers: Decimal
        let count: Int
        let transactions: [Transaction]
        let days: [String: DayTotals]
    }

    struct DayTotals: Encodable {
        let count: Int
        let income, expense, transfers: Decimal

        init(_ totals: LedgerTotals) {
            count = totals.transactionCount
            income = totals.incomeKrw
            expense = totals.netExpenseKrw
            transfers = totals.transfersKrw
        }
    }

    static func main() async throws {
        let args = CommandLine.arguments
        guard args.count >= 5 else { throw LedgerMessage("Expected origin, email, operation and date or month.") }
        let address = try ServerAddress(args[1], allowLocalHTTP: true)
        guard address.url.scheme == "http" else { throw LedgerMessage("This fixture requires a local HTTP server.") }
        let client = LedgerAPI(address: address, configuration: .ephemeral)
        _ = try await client.login(email: args[2], password: "Test-only-password")

        switch (args[3], args.count) {
        case ("expense", 9):
            guard let date = LedgerCalendar.parseDay(args[4]) else { throw LedgerMessage("Invalid expense date.") }
            var draft = EntryDraft(date: date)
            draft.amountText = args[5]
            draft.category = args[6]
            draft.account = args[7]
            draft.memo = args[8]
            try await client.save(draft)
        case ("correct-amount", 7):
            let rows = try await client.entries(month: args[4])
            guard let opened = rows.first(where: { $0.id == args[5] }) else {
                throw LedgerMessage("The transaction to correct was not found in the selected month.")
            }
            var draft = EntryDraft(entry: opened)
            draft.amountText = args[6]
            try await client.save(draft, editing: opened)
        case ("month", 5):
            let snapshot = try await client.monthSnapshot(month: args[4])
            let totals = snapshot.summary
            try emit(Month(income: totals.incomeKrw, expense: totals.netExpenseKrw,
                           transfers: totals.transfersKrw, count: totals.transactionCount,
                           transactions: snapshot.entries.map(Transaction.init),
                           days: snapshot.dayTotals.mapValues(DayTotals.init)))
        case ("assets", 5):
            guard let date = LedgerCalendar.parseDay(args[4]) else { throw LedgerMessage("Invalid asset date.") }
            let snapshot = try await client.assets(asOf: date)
            try emit(Dictionary(uniqueKeysWithValues: snapshot.assets.map { ($0.name, $0.balanceKrw) }))
        default:
            throw LedgerMessage("Invalid fixture operation or arguments.")
        }
    }

    private static func emit(_ value: some Encodable) throws {
        print(String(decoding: try JSONEncoder().encode(value), as: UTF8.self))
    }
}
