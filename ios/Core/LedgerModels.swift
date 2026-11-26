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
    static func won(_ amount: Int) -> String {
        let digits = amount.magnitude.formatted(.number.locale(Locale(identifier: "ko_KR")))
        return (amount < 0 ? "−" : "") + digits + "원"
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

struct LedgerUser: Decodable, Identifiable {
    let id, name, email, householdId, householdName, role: String
}

struct Member: Decodable, Identifiable {
    let id, name, role: String
}

struct MonthSummary: Decodable {
    let transactionCount, incomeKrw, netExpenseKrw, transfersKrw: Int
}

struct LedgerEntry: Decodable, Identifiable {
    let id, transactionDate: String
    let kind: TransactionKind
    let amountKrw: Int
    let category, account: String
    let counterAccount, memo: String?
    let authorId, authorName: String
}

struct EntryPayload: Encodable {
    var clientId: String?
    let transactionDate: String
    let kind: TransactionKind
    let amountKrw: Int
    let category, account, counterAccount, memo: String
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

    init(date: Date = Date()) { self.date = date }
    init(entry: LedgerEntry) {
        date = LedgerCalendar.parseDay(entry.transactionDate) ?? Date()
        kind = entry.kind
        amountText = String(entry.amountKrw)
        category = entry.category
        account = entry.account
        counterAccount = entry.counterAccount ?? ""
        memo = entry.memo ?? ""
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
        return EntryPayload(clientId: forUpdate ? nil : clientId, transactionDate: LedgerCalendar.day(date),
                            kind: kind, amountKrw: amount, category: group, account: source,
                            counterAccount: target, memo: memo.trimmingCharacters(in: .whitespacesAndNewlines))
    }
}
