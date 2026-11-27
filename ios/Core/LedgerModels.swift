import Foundation

enum LedgerJSON {
    static var encoder: JSONEncoder {
        let coder = JSONEncoder()
        coder.keyEncodingStrategy = .convertToSnakeCase
        return coder
    }
    static var decoder: JSONDecoder {
        let coder = JSONDecoder()
        coder.keyDecodingStrategy = .convertFromSnakeCase
        return coder
    }
}

struct LedgerMessage: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct ServerAddress: Equatable {
    let url: URL

    var recoveryURL: URL? {
        guard url.scheme?.lowercased() == "https",
              var recovery = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return nil }
        recovery.path = "/tools/"
        recovery.fragment = "recover"
        return recovery.url
    }

    var webToolsURL: URL { url.appendingPathComponent("tools", isDirectory: true) }

    init(_ input: String, allowLocalHTTP: Bool = false) throws {
        let value = input.trimmingCharacters(in: .whitespacesAndNewlines)
        let candidate = value.contains("://") ? value : "https://" + value
        guard var parts = URLComponents(string: candidate),
              let scheme = parts.scheme?.lowercased(), let host = parts.host?.lowercased(),
              !host.isEmpty, parts.user == nil, parts.password == nil, parts.query == nil,
              parts.fragment == nil, ["", "/"].contains(parts.path),
              parts.port.map({ (1...65535).contains($0) }) ?? true else {
            throw LedgerMessage("서버 주소를 확인해 주세요. 예: https://ledger.example.com")
        }
        let loopback = ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
        guard scheme == "https" || (allowLocalHTTP && loopback && scheme == "http") else {
            throw LedgerMessage("HTTPS 주소로 연결해 주세요.")
        }
        parts.path = ""
        guard let url = parts.url else { throw LedgerMessage("올바른 서버 주소를 입력해 주세요.") }
        self.url = url
    }
}

enum LedgerCalendar {
    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Asia/Seoul")!
        return calendar
    }
    static func day(_ date: Date) -> String {
        let parts = calendar.dateComponents([.year,.month,.day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year!, parts.month!, parts.day!)
    }
    static func month(_ date: Date) -> String { String(day(date).prefix(7)) }
    static func shift(_ date: Date, months: Int) -> Date {
        let start = calendar.date(from: calendar.dateComponents([.year,.month], from: date))!
        return calendar.date(byAdding: .month, value: months, to: start)!
    }
    static func monthEnd(_ date: Date) -> Date {
        calendar.date(byAdding: .day, value: -1, to: shift(date, months: 1))!
    }
    static func parseDay(_ text: String) -> Date? {
        let parts = text.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        var components = DateComponents()
        components.year = parts[0]; components.month = parts[1]; components.day = parts[2]
        guard let result = calendar.date(from: components), day(result) == text else { return nil }
        return result
    }
    static func title(_ date: Date) -> String {
        let parts = calendar.dateComponents([.year,.month], from: date)
        return "\(parts.year!)년 \(parts.month!)월"
    }

    private static let dayTitleFormatter: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "ko_KR")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.setLocalizedDateFormatFromTemplate("MMMdEEEE")
        return formatter
    }()

    static func dayTitle(_ date: Date) -> String {
        dayTitleFormatter.string(from: date)
    }

    static func recordedTimeTitle(_ timestamp: String) -> String? {
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var date = parser.date(from: timestamp)
        if date == nil {
            parser.formatOptions = [.withInternetDateTime]
            date = parser.date(from: timestamp)
        }
        guard let date else { return nil }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "ko_KR")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "yyyy. M. d. HH:mm:ss"
        return formatter.string(from: date)
    }

    static func weeks(in date: Date) -> [[Date?]] {
        let calendar = calendar
        let first = shift(date, months: 0)
        let leading = calendar.component(.weekday, from: first) - 1
        let days = calendar.range(of: .day, in: .month, for: first)!.count
        return stride(from: 0, to: leading + days, by: 7).map { week in
            (week..<(week + 7)).map { column in
                let day = column - leading
                guard (0..<days).contains(day) else { return nil }
                return calendar.date(byAdding: .day, value: day, to: first)
            }
        }
    }
}

struct LedgerPeriod {
    private(set) var month: Date
    private(set) var selectedDay: Date?

    init(now: Date = Date()) {
        month = LedgerCalendar.shift(now, months: 0)
    }

    var key: String { LedgerCalendar.month(month) }

    func newEntryDate(now: Date = Date(), usingSelectedDay: Bool = true) -> Date {
        if usingSelectedDay, let selectedDay { return selectedDay }
        return key == LedgerCalendar.month(now) ? now : month
    }

    mutating func shiftMonth(by amount: Int) {
        month = LedgerCalendar.shift(month, months: amount)
        selectedDay = nil
    }

    mutating func select(_ date: Date?) {
        selectedDay = date.map { LedgerCalendar.calendar.startOfDay(for: $0) }
    }

    mutating func recordSave(on date: Date, selectingDay: Bool) {
        let newMonth = LedgerCalendar.shift(date, months: 0)
        if month != newMonth { selectedDay = nil }
        month = newMonth
        if selectingDay { select(date) }
    }
}

enum LedgerAmount {
    static func wholeWon(_ input: String) throws -> Decimal {
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        let pattern = #"^[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)$"#
        let clean = text.replacingOccurrences(of: ",", with: "").replacingOccurrences(of: "−", with: "-")
        let digits = clean.drop(while: { $0 == "+" || $0 == "-" || $0 == "0" })
        guard text.range(of: pattern, options: .regularExpression) != nil, digits.utf8.count <= 38,
              let amount = Decimal(string: clean, locale: Locale(identifier: "en_US_POSIX")) else {
            throw LedgerMessage("원 단위 정수 금액을 입력해 주세요.")
        }
        return amount
    }

    static func recordableWon(_ input: String, allowsZero: Bool = false) throws -> Int {
        let amount = try wholeWon(input)
        guard amount >= (allowsZero ? 0 : 1), amount <= 9_000_000_000_000_000 else {
            throw LedgerMessage(allowsZero ? "0원 이상의 기록 가능한 금액을 입력해 주세요." : "0원보다 큰 기록 가능한 금액을 입력해 주세요.")
        }
        return NSDecimalNumber(decimal: amount).intValue
    }

    static func won(_ amount: Int) -> String {
        let digits = amount.magnitude.formatted(.number.locale(Locale(identifier: "ko_KR")))
        return (amount < 0 ? "−" : "") + digits + "원"
    }

    static func won(_ amount: Decimal) -> String {
        let magnitude = amount < 0 ? -amount : amount
        let digits = magnitude.formatted(.number.locale(Locale(identifier: "ko_KR")))
        return (amount < 0 ? "−" : "") + digits + "원"
    }

    static func won(exact amount: String) -> String {
        Int(amount).map(won) ?? (amount + "원")
    }

    static func transaction(_ amount: Int, kind: TransactionKind) -> String {
        switch kind {
        case .expense: return "−" + won(amount)
        case .income, .refund: return "+" + won(amount)
        case .transfer, .cardPayment: return won(amount)
        }
    }
}

enum TransactionKind: String, CaseIterable, Codable, Identifiable {
    case expense, income, refund, transfer
    case cardPayment = "card_payment"
    var id: String { rawValue }
    var label: String {
        switch self {
        case .expense: return "지출"
        case .income: return "수입"
        case .refund: return "환불"
        case .transfer: return "이체"
        case .cardPayment: return "카드대금"
        }
    }
    var movesFunds: Bool { self == .transfer || self == .cardPayment }
}

enum LedgerScope: String, Decodable, CaseIterable, Identifiable {
    case shared, personal

    var id: Self { self }
    var title: String { self == .shared ? "공유 장부" : "개인 장부" }
}

struct LedgerUser: Decodable, Identifiable {
    let id, name, email, householdId, householdName, role: String
    var ledgerScope: LedgerScope? = nil
    var sharedAvailable: Bool? = nil

    func sessionScope(server: URL) -> LedgerSessionScope {
        LedgerSessionScope(server: server, userId: id, householdId: householdId)
    }
}

struct LedgerSessionScope: Hashable {
    let server: URL
    let userId, householdId: String
}

struct Member: Decodable, Identifiable {
    let id, name, role: String
}

struct MonthSummary: Decodable {
    let transactionCount, incomeKrw, netExpenseKrw, transfersKrw: Int
}

struct LedgerMonthLoadScope: Hashable {
    let month: String
    private let clientID: ObjectIdentifier
    private let userID, householdID: String

    init(client: LedgerAPI, user: LedgerUser, month: String) {
        self.month = month
        clientID = ObjectIdentifier(client)
        userID = user.id
        householdID = user.householdId
    }
}

struct LedgerMonthRefresh {
    struct Request: Equatable {
        let scope: LedgerMonthLoadScope
        private let id = UUID()
    }

    private(set) var isVisible = false
    private var latestRequest: Request?

    mutating func setVisible(_ visible: Bool) {
        isVisible = visible
        if !visible { latestRequest = nil }
    }

    mutating func begin(_ scope: LedgerMonthLoadScope, ifCurrent current: LedgerMonthLoadScope?) -> Request? {
        guard isVisible, scope == current else { return nil }
        let request = Request(scope: scope)
        latestRequest = request
        return request
    }

    func accepts(_ request: Request, current: LedgerMonthLoadScope?) -> Bool {
        isVisible && request == latestRequest && request.scope == current
    }
}

struct LedgerMonthSnapshot {
    let month: String
    let entries: [LedgerEntry]
    let summary: LedgerTotals
    let dayTotals: [String: LedgerTotals]

    init(month: String, entries: [LedgerEntry]) {
        self.month = month
        self.entries = entries
        var monthTotals = LedgerTotals()
        var days: [String: LedgerTotals] = [:]
        for entry in entries {
            monthTotals.include(entry)
            days[entry.transactionDate, default: LedgerTotals()].include(entry)
        }
        summary = monthTotals
        dayTotals = days
    }

    func originalExpense(for refund: LedgerEntry) -> LedgerEntry? {
        guard refund.kind == .refund, let originalID = refund.originalEntryId else { return nil }
        return entries.first { $0.id == originalID && $0.kind == .expense }
    }
}

struct LedgerTotals {
    private(set) var transactionCount = 0
    private(set) var incomeKrw: Decimal = 0
    private(set) var netExpenseKrw: Decimal = 0
    private(set) var transfersKrw: Decimal = 0

    fileprivate mutating func include(_ entry: LedgerEntry) {
        transactionCount += 1
        switch entry.kind {
        case .income: incomeKrw += Decimal(entry.amountKrw)
        case .expense, .refund: netExpenseKrw += entry.expenseImpactKrw
        case .transfer, .cardPayment: transfersKrw += Decimal(entry.amountKrw)
        }
    }
}

struct LedgerSchedule: Decodable, Identifiable {
    enum Mode: String, Decodable {
        case monthly, installment

        var title: String { self == .monthly ? "매월 반복" : "할부" }
    }

    let id, authorId, name: String
    let mode: Mode
    let kind: TransactionKind
    let account, counterAccount, category, startDate: String
    let amountKrw, postedCount, dueCount: Int
    let count, nextAmountKrw: Int?
    let nextDate: String?
    let active: Bool
    let posting: SchedulePostingPreview?
    let postedHistory: SchedulePostedHistory?

    var savedCount: Int { postedHistory?.count ?? postedCount }
    var deletedCount: Int { max(0, postedCount - savedCount) }

    func confirmation(for userId: String) -> SchedulePostConfirmation? {
        guard authorId == userId, active, dueCount > 0, let posting else { return nil }
        return SchedulePostConfirmation(id: id, name: name, preview: posting)
    }
}

struct SchedulePostedHistory: Decodable {
    struct Entry: Decodable {
        let scheduledDate, transactionDate: String
        let amountKrw: Int
    }

    let count: Int
    let latest: Entry?
}

struct SchedulePostingPreview: Decodable {
    let throughCount, count: Int
    let firstDate, lastDate, amountKrw: String

    var amountTitle: String { LedgerAmount.won(exact: amountKrw) }
    var dateRange: String { firstDate == lastDate ? firstDate : firstDate + " ~ " + lastDate }
}

struct SchedulePostConfirmation: Identifiable {
    let id, name: String
    let preview: SchedulePostingPreview
}

struct SchedulePostResult: Decodable {
    let postedCount, remainingDue: Int
    let amountKrwExact: String
}

enum AssetKind: String, Decodable {
    case cash, bank, savings
    case creditCard = "credit_card"

    var title: String {
        switch self {
        case .cash: return "현금"
        case .bank: return "은행"
        case .savings: return "저축"
        case .creditCard: return "신용카드"
        }
    }
}

private extension KeyedDecodingContainer {
    func won(_ key: Key, exact: Key) throws -> Decimal {
        if let text = try decodeIfPresent(String.self, forKey: exact) {
            guard let amount = Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")) else {
                throw DecodingError.dataCorruptedError(forKey: exact, in: self, debugDescription: "Invalid won amount")
            }
            return amount
        }
        return try decode(Decimal.self, forKey: key)
    }
}

struct AssetBalance: Decodable, Identifiable {
    let name: String
    let kind: AssetKind?
    let balanceKrw: Decimal
    let unpaidKrw: Decimal?
    let linkedBankAccount: String?
    var id: String { name }

    private enum CodingKeys: String, CodingKey {
        case name, kind, balanceKrw, unpaidKrw, linkedBankAccount, balanceKrwExact, unpaidKrwExact
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        name = try values.decode(String.self, forKey: .name)
        kind = try values.decodeIfPresent(AssetKind.self, forKey: .kind)
        linkedBankAccount = try values.decodeIfPresent(String.self, forKey: .linkedBankAccount)
        balanceKrw = try values.won(.balanceKrw, exact: .balanceKrwExact)
        if values.contains(.unpaidKrw), try !values.decodeNil(forKey: .unpaidKrw) {
            unpaidKrw = try values.won(.unpaidKrw, exact: .unpaidKrwExact)
        } else {
            unpaidKrw = nil
        }
    }
}

struct AssetSnapshot: Decodable {
    let asOf: String
    let assets: [AssetBalance]

    var reconcilableAssets: [AssetBalance] { assets.filter { reconciliationAccount(for: $0.name) != nil } }

    func reconciliationAccount(for name: String) -> AssetBalance? {
        guard let selected = assets.first(where: { $0.name == name }) else { return nil }
        let account: AssetBalance
        if let linkedBank = selected.linkedBankAccount {
            guard let bank = assets.first(where: { $0.name == linkedBank && $0.kind == .bank }) else { return nil }
            account = bank
        } else {
            account = selected
        }
        switch account.kind {
        case .bank, .cash, .savings: return account
        case .creditCard, nil: return nil
        }
    }

    func reconcile(account name: String, observed amount: String) throws -> AssetReconciliation {
        guard let account = reconciliationAccount(for: name) else { throw LedgerMessage("대조할 계좌를 선택해 주세요.") }
        return AssetReconciliation(ledgerAccount: account.name, ledgerBalance: account.balanceKrw,
                                   observedBalance: try LedgerAmount.wholeWon(amount))
    }
}

struct AssetReconciliation {
    let ledgerAccount: String
    let ledgerBalance, observedBalance: Decimal
    var difference: Decimal { observedBalance - ledgerBalance }
}

struct ContributionOptions: Decodable {
    let sharedHouseholdId, sharedHouseholdName: String
    let personalAccounts, sharedAccounts: [String]
}

struct LedgerContribution: Decodable, Identifiable {
    let id, transactionDate, sharedAccount: String
    let amountKrw: Int
    let personalAccount, sharedHouseholdId: String?
    let revision: Int?
    let cancelled: Bool?
}

struct ContributionDraft {
    var date: Date
    var amount: String
    var personalAccount, sharedAccount: String

    func review(householdID: String, householdName: String? = nil, editing: LedgerContribution?) throws -> ContributionAttempt {
        guard !householdID.isEmpty, !personalAccount.isEmpty, !sharedAccount.isEmpty else {
            throw LedgerMessage("출금할 개인 통장과 입금할 공동 통장을 선택해 주세요.")
        }
        if let editing, editing.revision == nil || editing.sharedHouseholdId != householdID || editing.cancelled == true {
            throw LedgerMessage("이 분담금의 최신 상태를 확인해 주세요.")
        }
        let values = ContributionAttempt.Values(sharedHouseholdId: householdID, transactionDate: LedgerCalendar.day(date),
                                                personalAccount: personalAccount, sharedAccount: sharedAccount,
                                                amountKrw: try LedgerAmount.recordableWon(amount))
        return ContributionAttempt(clientId: UUID().uuidString, values: values, sharedHouseholdName: householdName, entryId: editing?.id,
                                   expectedRevision: editing?.revision, isCancellation: false)
    }
}

struct ContributionAttempt: Codable, Equatable, Identifiable {
    struct Values: Codable, Equatable {
        let sharedHouseholdId, transactionDate, personalAccount, sharedAccount: String
        let amountKrw: Int
    }

    let clientId: String
    let values: Values
    let sharedHouseholdName: String?
    let entryId: String?
    let expectedRevision: Int?
    let isCancellation: Bool
    var id: String { clientId }

    static func cancel(_ record: LedgerContribution, householdName: String? = nil) throws -> Self {
        guard let revision = record.revision, let personalAccount = record.personalAccount,
              let sharedHouseholdId = record.sharedHouseholdId, record.cancelled != true else {
            throw LedgerMessage("이 분담금의 최신 상태를 확인해 주세요.")
        }
        let values = Values(sharedHouseholdId: sharedHouseholdId, transactionDate: record.transactionDate,
                            personalAccount: personalAccount, sharedAccount: record.sharedAccount, amountKrw: record.amountKrw)
        return Self(clientId: UUID().uuidString, values: values, sharedHouseholdName: householdName, entryId: record.id,
                    expectedRevision: revision, isCancellation: true)
    }
}

struct LedgerCardStatement: Decodable, Identifiable {
    let card, statementDate: String
    let statementAmountKrw: Int
    var id: String { card + "|" + statementDate }
}

struct LedgerCardStatementList: Decodable {
    let asOf: String
    let cards: [String]
    let statements: [LedgerCardStatement]
}

struct LedgerCardStatementDetail: Decodable {
    struct Movement: Decodable, Identifiable {
        enum Cohort: String, Decodable { case statement, later }
        let entry: LedgerEntry
        let cohort: Cohort
        let movementKrw: Decimal
        var id: String { entry.id }

        private enum CodingKeys: String, CodingKey { case entry, cohort, movementKrw, movementKrwExact }

        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            entry = try values.decode(LedgerEntry.self, forKey: .entry)
            cohort = try values.decode(Cohort.self, forKey: .cohort)
            movementKrw = try values.won(.movementKrw, exact: .movementKrwExact)
        }
    }

    let card, statementDate, asOf: String
    let statementAmountKrw, ledgerAtStatementKrw, differenceKrw, openingDebtKrw: Decimal
    let currentDueKrw, nextDueKrw, totalUnpaidKrw, creditKrw, paymentsKrw: Decimal
    let entries: [Movement]

    private enum CodingKeys: String, CodingKey {
        case card, statementDate, asOf, entries
        case statementAmountKrw, ledgerAtStatementKrw, differenceKrw, openingDebtKrw
        case currentDueKrw, nextDueKrw, totalUnpaidKrw, creditKrw, paymentsKrw
        case statementAmountKrwExact, ledgerAtStatementKrwExact, differenceKrwExact, currentDueKrwExact, nextDueKrwExact
        case totalUnpaidKrwExact, creditKrwExact, paymentsKrwExact, openingDebtKrwExact
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        card = try values.decode(String.self, forKey: .card)
        statementDate = try values.decode(String.self, forKey: .statementDate)
        asOf = try values.decode(String.self, forKey: .asOf)
        statementAmountKrw = try values.won(.statementAmountKrw, exact: .statementAmountKrwExact)
        ledgerAtStatementKrw = try values.won(.ledgerAtStatementKrw, exact: .ledgerAtStatementKrwExact)
        differenceKrw = try values.won(.differenceKrw, exact: .differenceKrwExact)
        openingDebtKrw = values.contains(.openingDebtKrw) ? try values.won(.openingDebtKrw, exact: .openingDebtKrwExact) : 0
        currentDueKrw = try values.won(.currentDueKrw, exact: .currentDueKrwExact)
        nextDueKrw = try values.won(.nextDueKrw, exact: .nextDueKrwExact)
        totalUnpaidKrw = try values.won(.totalUnpaidKrw, exact: .totalUnpaidKrwExact)
        creditKrw = try values.won(.creditKrw, exact: .creditKrwExact)
        paymentsKrw = try values.won(.paymentsKrw, exact: .paymentsKrwExact)
        entries = try values.decode([Movement].self, forKey: .entries)
    }
}

struct LedgerAssetOptions: Decodable {
    private let kindsByName: [String: String?]

    init(from decoder: Decoder) throws {
        kindsByName = try decoder.singleValueContainer().decode([String: String?].self)
    }

    func names(for transaction: TransactionKind, excluding otherAccount: String = "") -> [String] {
        let other = otherAccount.trimmingCharacters(in: .whitespacesAndNewlines)
        let allowsDebit = transaction == .expense || transaction == .refund
        return kindsByName.filter { name, kind in
            !name.isEmpty && name != other && (allowsDebit || kind != "debit_card")
        }.keys.sorted()
    }
}

struct MonthBudget: Decodable, Identifiable {
    let id, month, category: String
    let amountKrw: Int
    let spentKrw, remainingKrw: Decimal

    private enum CodingKeys: String, CodingKey {
        case id, month, category, amountKrw, spentKrw, remainingKrw, spentKrwExact, remainingKrwExact
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(String.self, forKey: .id)
        month = try values.decode(String.self, forKey: .month)
        category = try values.decode(String.self, forKey: .category)
        amountKrw = try values.decode(Int.self, forKey: .amountKrw)
        spentKrw = try values.won(.spentKrw, exact: .spentKrwExact)
        remainingKrw = try values.won(.remainingKrw, exact: .remainingKrwExact)
    }

    var title: String { category.isEmpty ? "가구 전체" : category }
}

struct LedgerMonthClose {
    let month: LedgerMonthSnapshot
    let assets: AssetSnapshot
    let budgets: [MonthBudget]

    var summary: LedgerTotals { month.summary }
    var cards: [AssetBalance] {
        assets.assets.filter { $0.kind == .creditCard }.sorted { left, right in
            (left.unpaidKrw ?? 0) > 0 && (right.unpaidKrw ?? 0) <= 0
        }
    }

    var uncategorized: LedgerExpenseSelection {
        LedgerExpenseSelection(entries: month.entries.filter { entry in
            let path = (entry.reportCategory ?? entry.category).trimmingCharacters(in: .whitespacesAndNewlines)
            return entry.affectsNetExpense && (path.isEmpty || path == "미분류")
        })
    }

    func cardEntries(named name: String) -> [LedgerEntry] {
        month.entries.filter { entry in
            entry.transactionDate <= assets.asOf &&
                (entry.account == name || (entry.kind.movesFunds && entry.counterAccount == name))
        }
    }

    func budgetSpending(for budget: MonthBudget) -> LedgerExpenseSelection {
        LedgerExpenseSelection(entries: month.entries.filter { entry in
            entry.affectsNetExpense && (budget.category.isEmpty || entry.reportCategory == budget.category ||
                entry.reportGroup == budget.category)
        })
    }
}

struct LedgerCategoryOption: Decodable, Identifiable {
    let id, path: String
    let kind: TransactionKind
    let archived: Bool

    static func available(_ catalogue: [Self], for kind: TransactionKind) -> [Self] {
        guard !kind.movesFunds else { return [] }
        let familyKind: TransactionKind = kind == .income ? .income : .expense
        return catalogue.filter { !$0.archived && $0.kind == familyKind }
    }

    static func activeDefault(_ path: String, in catalogue: [Self], for kind: TransactionKind) -> String {
        available(catalogue, for: kind).contains { $0.path == path } ? path : ""
    }
}

struct EntryPreset: Decodable, Identifiable {
    let id, name: String
    let kind: TransactionKind
    let amountKrw: Int
    let category, account, counterAccount, memo: String
    let merchant: String?
    let tags: [String]?
}

struct EntryPresetPayload: Encodable {
    let name: String
    var clientId: String?
    let kind: TransactionKind
    let amountKrw: Int
    let category, account, counterAccount, memo: String
    let merchant: String?
    let tags: [String]?

    init(entry: LedgerEntry, name: String, clientId: String? = nil) {
        self.name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        self.clientId = clientId
        kind = entry.kind
        amountKrw = entry.amountKrw
        category = entry.category.trimmingCharacters(in: .whitespacesAndNewlines)
        account = entry.account.trimmingCharacters(in: .whitespacesAndNewlines)
        counterAccount = entry.counterAccount?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        memo = entry.memo?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let savedMerchant = entry.merchant?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        merchant = savedMerchant.isEmpty ? nil : savedMerchant
        tags = entry.tags.flatMap { $0.isEmpty ? nil : $0 }
    }
}

final class PendingFavoriteSaves {
    private struct Attempt {
        let scope: LedgerSessionScope
        let sourceId, name, requestId: String
        let encodedIntent: Data
    }

    private var attempts: [Attempt] = []

    @MainActor func pendingName(for entry: LedgerEntry, scope: LedgerSessionScope) -> String? {
        attempts.last { attempt in
            attempt.scope == scope && attempt.sourceId == entry.id &&
                (try? encodeIntent(EntryPresetPayload(entry: entry, name: attempt.name))) == attempt.encodedIntent
        }?.name
    }

    @MainActor func save(entry: LedgerEntry, name: String, scope: LedgerSessionScope,
                         submit: (EntryPresetPayload) async throws -> EntryPreset) async throws -> EntryPreset {
        var payload = EntryPresetPayload(entry: entry, name: name)
        let intent = try encodeIntent(payload)
        let attempt: Attempt
        if let index = attempts.firstIndex(where: {
            $0.scope == scope && $0.sourceId == entry.id && $0.encodedIntent == intent
        }) {
            attempt = attempts.remove(at: index)
        } else {
            attempt = Attempt(scope: scope, sourceId: entry.id, name: payload.name,
                              requestId: UUID().uuidString, encodedIntent: intent)
        }
        attempts.append(attempt)
        payload.clientId = attempt.requestId
        do {
            let favorite = try await submit(payload)
            attempts.removeAll { $0.requestId == attempt.requestId }
            return favorite
        } catch let error as HTTPFailure where error.status == 410 {
            attempts.removeAll { $0.requestId == attempt.requestId }
            throw error
        }
    }

    private func encodeIntent(_ payload: EntryPresetPayload) throws -> Data {
        let encoder = LedgerJSON.encoder
        encoder.outputFormatting = .sortedKeys
        return try encoder.encode(payload)
    }
}

struct LedgerEntry: Decodable, Identifiable {
    let id, transactionDate: String
    let kind: TransactionKind
    let amountKrw: Int
    let category, account: String
    let counterAccount, memo: String?
    let authorId, authorName: String
    let payerId, payerName, merchant, originalEntryId: String?
    let tags: [String]?
    let recordedAt: String?
    let reportGroup, reportCategory: String?
    let revision: String?

    fileprivate var affectsNetExpense: Bool { kind == .expense || kind == .refund }

    fileprivate var expenseImpactKrw: Decimal {
        switch kind {
        case .expense: return Decimal(amountKrw)
        case .refund: return -Decimal(amountKrw)
        case .income, .transfer, .cardPayment: return 0
        }
    }

    var revisionETag: String? {
        guard let revision, revision.utf8.count == 64,
              revision.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else { return nil }
        return "\"\(revision)\""
    }

    var title: String {
        if let merchant, !merchant.isEmpty { return merchant }
        if let memo, !memo.isEmpty { return memo }
        return category.isEmpty ? kind.label : category
    }

    var recordedAtTitle: String? { recordedAt.flatMap(LedgerCalendar.recordedTimeTitle) }

    func matches(_ query: String, includeReportPaths: Bool = false) -> Bool {
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty else { return true }
        var fields = [kind.label, category, account, authorName, counterAccount, memo, payerName, merchant]
        if includeReportPaths { fields += [reportGroup, reportCategory] }
        let tagTerm = term.hasPrefix("#") ? String(term.dropFirst()) : term
        return fields.compactMap { $0 }.contains { $0.localizedCaseInsensitiveContains(term) }
            || (!tagTerm.isEmpty && (tags ?? []).contains { $0.localizedCaseInsensitiveContains(tagTerm) })
    }
}

struct LedgerExpenseSelection {
    let entries: [LedgerEntry]

    fileprivate init(entries: [LedgerEntry]) { self.entries = entries }

    var netExpenseKrw: Decimal {
        entries.reduce(0) { $0 + $1.expenseImpactKrw }
    }
}

struct LedgerExpenseCategory: Identifiable {
    let id: String
    private let entries: [LedgerEntry]
    let netExpenseKrw: Decimal

    var title: String { id.isEmpty ? "분류 없음" : id }
    var accounts: [String] { Set(entries.map(\.account)).sorted() }
    var detailPaths: [String] {
        let paths = Set(entries.map(detailPath(of:)))
        let children = paths.filter { $0 != id }.sorted()
        guard !children.isEmpty else { return [] }
        return paths.contains(id) ? [id] + children : children
    }

    private init(id: String, entries: [LedgerEntry]) {
        self.id = id
        self.entries = entries
        netExpenseKrw = LedgerExpenseSelection(entries: entries).netExpenseKrw
    }

    static func grouped(_ entries: [LedgerEntry], query: String = "") -> [Self] {
        let expenses = entries.filter { entry in
            entry.affectsNetExpense && entry.matches(query, includeReportPaths: true)
        }
        return Dictionary(grouping: expenses) { $0.reportGroup ?? $0.category }
            .map { Self(id: $0.key, entries: $0.value) }
            .sorted { lhs, rhs in
                if lhs.netExpenseKrw == rhs.netExpenseKrw { return lhs.id < rhs.id }
                return lhs.netExpenseKrw > rhs.netExpenseKrw
            }
    }

    func selection(account: String? = nil, child: String? = nil, query: String = "") -> LedgerExpenseSelection {
        LedgerExpenseSelection(entries: entries.filter { entry in
            (account == nil || entry.account == account) &&
                (child == nil || detailPath(of: entry) == child) &&
                entry.matches(query, includeReportPaths: true)
        })
    }

    private func detailPath(of entry: LedgerEntry) -> String {
        entry.reportGroup == id ? (entry.reportCategory ?? id) : id
    }
}

enum RequestedPayer: Encodable, Equatable {
    case defaultPayer
    case member(String)

    func encode(to encoder: Encoder) throws {
        var value = encoder.singleValueContainer()
        switch self {
        case .defaultPayer: try value.encodeNil()
        case .member(let id): try value.encode(id)
        }
    }
}

struct EntryPayload: Encodable {
    var clientId: String?
    let transactionDate: String
    let kind: TransactionKind
    let amountKrw: Int
    let category, account, counterAccount, memo: String
    let payerId: RequestedPayer?
    let merchant: String?
    let tags: [String]?
    let originalEntryId: String?
}

struct EntryDraft: Codable {
    var clientId = UUID().uuidString
    var date: Date
    var kind = TransactionKind.expense
    var amountText = ""
    var category = "식비"
    var account = ""
    var counterAccount = ""
    var memo = ""
    var payerId: String?
    var merchant: String?
    var tagsText: String?
    private(set) var originalEntryId: String?
    private var existingPayerId: String?
    private var existingTags: [String]?
    private var requestsDefaultPayer: Bool?

    var displayTags: String { tagsText ?? existingTags?.joined(separator: ", ") ?? "" }

    init(date: Date = Date()) { self.date = date }
    init(entry: LedgerEntry) {
        date = LedgerCalendar.parseDay(entry.transactionDate) ?? Date()
        kind = entry.kind
        amountText = String(entry.amountKrw)
        category = entry.category
        account = entry.account
        counterAccount = entry.counterAccount ?? ""
        memo = entry.memo ?? ""
        payerId = entry.payerId
        existingPayerId = entry.payerId
        merchant = entry.merchant
        existingTags = entry.tags
        originalEntryId = entry.originalEntryId
    }

    init(refunding entry: LedgerEntry, date: Date = Date()) {
        self.date = date
        kind = .refund
        category = entry.category
        account = entry.account
        merchant = entry.merchant
        originalEntryId = entry.id
    }

    mutating func selectPayer(_ id: String?, editing: Bool) {
        payerId = id
        requestsDefaultPayer = editing && id == nil ? true : nil
    }

    mutating func apply(_ preset: EntryPreset) {
        guard originalEntryId == nil else { return }
        kind = preset.kind
        amountText = String(preset.amountKrw)
        category = preset.category
        account = preset.account
        counterAccount = preset.counterAccount
        memo = preset.memo
        if let merchant = preset.merchant { self.merchant = merchant }
        if let tags = preset.tags {
            existingTags = tags
            tagsText = nil
        }
    }

    private func parsedTags() throws -> [String]? {
        guard let tagsText else { return nil }
        var seen = Set<String>()
        let tags = tagsText.split(whereSeparator: { $0 == "," || $0.isNewline })
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty && seen.insert($0).inserted }
        guard tags.count <= 10, tags.allSatisfy({ $0.unicodeScalars.count <= 40 }) else {
            throw LedgerMessage("태그는 40자 이내로 최대 10개까지 입력해 주세요.")
        }
        return tags
    }

    func payload(forUpdate: Bool = false) throws -> EntryPayload {
        let digits = amountText.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: ",", with: "")
        guard !digits.isEmpty, digits.allSatisfy({ $0 >= "0" && $0 <= "9" }),
              let amount = Int(digits), amount > 0 else { throw LedgerMessage("1원 이상의 금액을 입력해 주세요.") }
        let source = account.trimmingCharacters(in: .whitespacesAndNewlines)
        let target = kind.movesFunds ? counterAccount.trimmingCharacters(in: .whitespacesAndNewlines) : ""
        let group = category.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !source.isEmpty else { throw LedgerMessage("결제수단을 입력해 주세요.") }
        guard !kind.movesFunds || (!target.isEmpty && source != target) else {
            throw LedgerMessage("서로 다른 출금 자산과 입금 자산을 입력해 주세요.")
        }
        guard !group.isEmpty else { throw LedgerMessage("분류를 입력해 주세요.") }
        let cleanedMerchant = merchant?.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (cleanedMerchant?.unicodeScalars.count ?? 0) <= 100 else {
            throw LedgerMessage("거래처는 100자 이내로 입력해 주세요.")
        }
        let requestedPayer: RequestedPayer?
        if forUpdate && requestsDefaultPayer == true {
            requestedPayer = .defaultPayer
        } else if forUpdate && payerId == existingPayerId {
            requestedPayer = nil
        } else {
            requestedPayer = payerId.map(RequestedPayer.member)
        }
        return EntryPayload(clientId: forUpdate ? nil : clientId, transactionDate: LedgerCalendar.day(date),
                            kind: kind, amountKrw: amount, category: group, account: source,
                            counterAccount: target, memo: memo.trimmingCharacters(in: .whitespacesAndNewlines),
                            payerId: requestedPayer, merchant: cleanedMerchant,
                            tags: try parsedTags() ?? (forUpdate ? nil : existingTags),
                            originalEntryId: originalEntryId)
    }
}
