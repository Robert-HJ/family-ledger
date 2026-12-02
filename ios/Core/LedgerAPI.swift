import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

struct HTTPFailure: LocalizedError {
    let status: Int
    let message: String
    let ledgerContextChanged: Bool
    var errorDescription: String? { message }
}

enum HouseholdDeparture: Equatable {
    case completed
    case requiresSignIn
}

enum SignupHousehold {
    case create(name: String)
    case join(invite: String)
}

enum SignupFailure: LocalizedError {
    case outcomeUnknown

    var errorDescription: String? { "가입 결과를 확인하지 못했습니다." }
}

private final class RedirectPolicy: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        // API routes return a final response. A redirect must never forward a password, draft, or invite.
        completionHandler(nil)
    }
}

private final class LedgerTransport {
    let session: URLSession

    init(configuration: URLSessionConfiguration) {
        configuration.httpCookieAcceptPolicy = .always
        configuration.httpShouldSetCookies = true
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.timeoutIntervalForRequest = 25
        session = URLSession(configuration: configuration, delegate: RedirectPolicy(), delegateQueue: nil)
    }
    deinit { session.invalidateAndCancel() }
}

final class LedgerAPI {
    let address: ServerAddress
    private let transport: LedgerTransport
    private let context: LedgerSessionScope?
    var session: URLSession { transport.session }

    convenience init(address: ServerAddress, configuration: URLSessionConfiguration = .default) {
        self.init(address: address, transport: LedgerTransport(configuration: configuration), context: nil)
    }

    private init(address: ServerAddress, transport: LedgerTransport, context: LedgerSessionScope?) {
        self.address = address
        self.transport = transport
        self.context = context
    }

    func scoped(to user: LedgerUser) -> LedgerAPI {
        LedgerAPI(address: address, transport: transport, context: user.sessionScope(server: address.url))
    }

    private func data(_ path: String, method: String = "GET", body: Data? = nil, ifMatch: String? = nil,
                      query: [URLQueryItem] = [], includeContext: Bool = true) async throws -> Data {
        let url = address.url.appendingPathComponent("api").appendingPathComponent(path)
        var components = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        if !query.isEmpty {
            components.queryItems = query
            // The server uses form-style query decoding, where an unescaped plus is a space.
            components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        }
        var request = URLRequest(url: components.url!)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if let ifMatch { request.setValue(ifMatch, forHTTPHeaderField: "If-Match") }
        if includeContext, let context {
            request.setValue("\(context.userId)/\(context.householdId)", forHTTPHeaderField: "X-Ledger-Context")
        }
        if method != "GET" {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.setValue(address.url.absoluteString, forHTTPHeaderField: "Origin")
            request.httpBody = body ?? Data("{}".utf8)
        }
        let (result, rawResponse) = try await session.data(for: request)
        guard let response = rawResponse as? HTTPURLResponse else { throw LedgerMessage("서버 응답을 읽을 수 없습니다.") }
        guard (200..<300).contains(response.statusCode) else {
            let detail = (try? JSONSerialization.jsonObject(with: result)) as? [String: Any]
            let fallback = response.statusCode == 401 ? "로그인이 필요합니다." : "요청을 처리하지 못했습니다 (\(response.statusCode))."
            throw HTTPFailure(status: response.statusCode, message: detail?["detail"] as? String ?? fallback,
                              ledgerContextChanged: response.statusCode == 409
                                  && response.value(forHTTPHeaderField: "X-Ledger-Context-Changed") == "1")
        }
        #if canImport(FoundationNetworking)
        // Linux URLSession can leave its cookie storage empty after a successful Set-Cookie response.
        if let header = response.value(forHTTPHeaderField: "Set-Cookie"),
           let storage = session.configuration.httpCookieStorage {
            let cookies = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": header], for: url)
            for cookie in cookies where cookie.name == "family_session" && cookie.domain == url.host && cookie.path == "/" {
                if cookie.value.isEmpty || cookie.expiresDate.map({ $0 <= Date() }) == true {
                    storage.deleteCookie(cookie)
                } else {
                    storage.setCookies([cookie], for: url, mainDocumentURL: nil)
                }
            }
        }
        #endif
        return result
    }
    private func decode<T: Decodable>(_ payload: Data) throws -> T { try LedgerJSON.decoder.decode(T.self, from: payload) }
    func me() async throws -> LedgerUser { try decode(await data("me", includeContext: false)) }

    func switchLedger(to scope: LedgerScope) async throws -> LedgerUser {
        guard let context else { throw LedgerMessage("현재 장부를 먼저 확인해 주세요.") }
        let body = try LedgerJSON.encoder.encode(["scope": scope.rawValue])
        let profile: LedgerUser = try decode(await data("me/ledger", method: "POST", body: body))
        guard profile.id == context.userId, profile.ledgerScope == scope, !profile.householdId.isEmpty else {
            throw LedgerMessage("전환한 장부를 확인할 수 없습니다.")
        }
        return profile
    }

    func login(email: String, password: String) async throws -> LedgerUser {
        let body = try LedgerJSON.encoder.encode(["email": email, "password": password])
        let payload = try await data("auth/login", method: "POST", body: body, includeContext: false)
        guard let profile: LedgerUser = try? decode(payload), isUsableAuthProfile(profile, email: email) else {
            throw LedgerMessage("로그인 응답을 확인하지 못했습니다. 다시 시도해 주세요.")
        }
        return profile
    }
    func register(email: String, password: String, name: String, household: String, invite: String) async throws -> LedgerUser {
        let selection: SignupHousehold = invite.isEmpty ? .create(name: household) : .join(invite: invite)
        return try await register(email: email, password: password, name: name, household: selection)
    }
    func register(email: String, password: String, name: String, household: SignupHousehold) async throws -> LedgerUser {
        var body = ["name": name, "email": email, "password": password]
        let expectedRole: String
        switch household {
        case .create(let name):
            let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { throw LedgerMessage("가구 이름을 입력하세요.") }
            body["household_name"] = trimmed
            expectedRole = "owner"
        case .join(let invite):
            let trimmed = invite.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else { throw LedgerMessage("초대 코드를 입력하세요.") }
            body["invite_code"] = trimmed
            expectedRole = "member"
        }
        let payload = try LedgerJSON.encoder.encode(body)
        let profile: LedgerUser
        do {
            profile = try decode(await data("auth/register", method: "POST", body: payload, includeContext: false))
        } catch let failure as HTTPFailure where (400..<500).contains(failure.status) {
            throw failure
        } catch {
            throw SignupFailure.outcomeUnknown
        }
        guard profile.role == expectedRole, isUsableAuthProfile(profile, email: email) else {
            throw SignupFailure.outcomeUnknown
        }
        return profile
    }

    private func isUsableAuthProfile(_ profile: LedgerUser, email: String) -> Bool {
        let requiredFields = [profile.id, profile.householdId, profile.name, profile.householdName]
        guard ["owner", "member"].contains(profile.role),
              requiredFields.allSatisfy({ !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }) else {
            return false
        }
        // The server uses Unicode case folding, including multi-character folds such as ß → ss.
        let submitted = email.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !submitted.isEmpty else { return false }
        let literal = NSRegularExpression.escapedPattern(for: submitted)
        guard let identity = try? NSRegularExpression(pattern: "\\A\(literal)\\z", options: .caseInsensitive) else {
            return false
        }
        return identity.firstMatch(in: profile.email, range: NSRange(profile.email.startIndex..., in: profile.email)) != nil
    }

    func logout() async throws { _ = try await data("auth/logout", method: "POST") }

    func leaveHousehold(password: String) async throws -> HouseholdDeparture {
        struct Confirmation: Encodable {
            let password: String
            let confirm = true
        }
        let confirmation = try LedgerJSON.encoder.encode(Confirmation(password: password))
        do {
            _ = try await data("me/leave", method: "POST", body: confirmation)
        } catch let failure as HTTPFailure where [400, 403, 409, 415, 422, 429].contains(failure.status) {
            throw failure
        } catch {
            // The server may have accepted the request before the response was lost.
            clearSessionCookie()
            return .requiresSignIn
        }
        clearSessionCookie()
        return .completed
    }

    func clearSessionCookie() {
        let url = address.url.appendingPathComponent("api").appendingPathComponent("me")
        guard let storage = session.configuration.httpCookieStorage else { return }
        for cookie in storage.cookies(for: url) ?? [] where cookie.name == "family_session" {
            storage.deleteCookie(cookie)
        }
    }

    func entries(month: String, categoryPaths: Bool = false) async throws -> [LedgerEntry] {
        var query = [URLQueryItem(name: "month", value: month)]
        if categoryPaths { query.append(URLQueryItem(name: "category_paths", value: "true")) }
        return try decode(await data("entries", query: query))
    }
    func monthSnapshot(month: String) async throws -> LedgerMonthSnapshot {
        let monthEntries = try await entries(month: month, categoryPaths: true)
        return LedgerMonthSnapshot(month: month, entries: monthEntries)
    }
    func summary(month: String) async throws -> MonthSummary {
        try decode(await data("summary", query: [URLQueryItem(name: "month", value: month)]))
    }
    func assets(asOf: Date) async throws -> AssetSnapshot {
        try decode(await data("assets", query: [URLQueryItem(name: "as_of", value: LedgerCalendar.day(asOf))]))
    }
    func assetOptions() async throws -> LedgerAssetOptions { try decode(await data("assets/options")) }

    func contributions(month: String) async throws -> [LedgerContribution] {
        try decode(await data("contributions", query: [URLQueryItem(name: "month", value: month)]))
    }

    func contributionOptions() async throws -> ContributionOptions {
        try decode(await data("contributions/options"))
    }

    func submitContribution(_ attempt: ContributionAttempt) async throws -> LedgerContribution {
        struct Confirmation: Encodable {
            let clientId: String
            let expectedRevision: Int
            let confirmed = true
        }
        struct Contribution: Encodable {
            let clientId, sharedHouseholdId, transactionDate, personalAccount, sharedAccount: String
            let amountKrw: Int
            let expectedRevision: Int?
            let confirmed = true
        }
        let encoder = LedgerJSON.encoder
        if attempt.isCancellation {
            guard let entryId = attempt.entryId, let revision = attempt.expectedRevision else {
                throw LedgerMessage("취소할 분담금을 다시 확인해 주세요.")
            }
            let payload = try encoder.encode(Confirmation(clientId: attempt.clientId, expectedRevision: revision))
            return try decode(await data("contributions/\(entryId)/cancel", method: "POST", body: payload))
        }
        let values = attempt.values
        let payload = try encoder.encode(Contribution(clientId: attempt.clientId, sharedHouseholdId: values.sharedHouseholdId,
                                                      transactionDate: values.transactionDate, personalAccount: values.personalAccount,
                                                      sharedAccount: values.sharedAccount, amountKrw: values.amountKrw,
                                                      expectedRevision: attempt.expectedRevision))
        if let entryId = attempt.entryId {
            return try decode(await data("contributions/\(entryId)", method: "PUT", body: payload))
        }
        return try decode(await data("contributions", method: "POST", body: payload))
    }

    func cardStatements(asOf: Date) async throws -> LedgerCardStatementList {
        try decode(await data("card-statements", query: [URLQueryItem(name: "as_of", value: LedgerCalendar.day(asOf))]))
    }

    func cardStatementDetail(_ statement: LedgerCardStatement, asOf: Date) async throws -> LedgerCardStatementDetail {
        let query = [URLQueryItem(name: "card", value: statement.card),
                     URLQueryItem(name: "statement_date", value: statement.statementDate),
                     URLQueryItem(name: "as_of", value: LedgerCalendar.day(asOf))]
        return try decode(await data("card-statements/detail", query: query))
    }

    func saveCardStatement(card: String, date: Date, amount: Int) async throws -> LedgerCardStatement {
        struct Statement: Encodable {
            let card, statementDate: String
            let statementAmountKrw: Int
        }
        let payload = try LedgerJSON.encoder.encode(Statement(card: card, statementDate: LedgerCalendar.day(date), statementAmountKrw: amount))
        return try decode(await data("card-statements", method: "PUT", body: payload))
    }

    func deleteCardStatement(_ statement: LedgerCardStatement) async throws {
        let query = [URLQueryItem(name: "card", value: statement.card),
                     URLQueryItem(name: "statement_date", value: statement.statementDate)]
        _ = try await data("card-statements", method: "DELETE", query: query)
    }

    func budgets(month: String) async throws -> [MonthBudget] {
        try decode(await data("budgets", query: [URLQueryItem(name: "month", value: month)]))
    }
    func monthClose(month: String, cutoff: Date) async throws -> LedgerMonthClose {
        struct Response: Decodable {
            let month: String
            let entries: [LedgerEntry]
            let assets: AssetSnapshot
            let budgets: [MonthBudget]
        }
        let query = [URLQueryItem(name: "month", value: month),
                     URLQueryItem(name: "as_of", value: LedgerCalendar.day(cutoff))]
        let response: Response = try decode(await data("month-close", query: query))
        let ledger = LedgerMonthSnapshot(month: response.month, entries: response.entries)
        return LedgerMonthClose(month: ledger, assets: response.assets, budgets: response.budgets)
    }
    func schedules() async throws -> [LedgerSchedule] { try decode(await data("schedules")) }
    func postSchedule(_ confirmation: SchedulePostConfirmation) async throws -> SchedulePostResult {
        let body = try LedgerJSON.encoder.encode(["through_count": confirmation.preview.throughCount])
        return try decode(await data("schedules/\(confirmation.id)/post-through", method: "POST", body: body))
    }
    func categories() async throws -> [LedgerCategoryOption] { try decode(await data("categories")) }
    func presets() async throws -> [EntryPreset] { try decode(await data("presets")) }
    func savePreset(_ preset: EntryPresetPayload) async throws -> EntryPreset {
        let encoded = try LedgerJSON.encoder.encode(preset)
        return try decode(await data("presets", method: "POST", body: encoded))
    }
    func members() async throws -> [Member] { try decode(await data("members")) }
    func invite() async throws -> String {
        struct Code: Decodable { let code: String }
        let result: Code = try decode(await data("invites", method: "POST"))
        return result.code
    }
    func entry(id: String) async throws -> LedgerEntry { try decode(await data("entries/\(id)")) }
    func originalExpense(for refund: LedgerEntry) async throws -> LedgerEntry {
        let unavailable = LedgerMessage("연결된 지출을 확인할 수 없습니다.")
        guard context != nil, refund.kind == .refund, let id = refund.originalEntryId,
              !id.isEmpty else { throw unavailable }
        let original = try await entry(id: id)
        guard original.id == id, original.kind == .expense else { throw unavailable }
        return original
    }

    func save(_ draft: EntryDraft, editing entry: LedgerEntry? = nil) async throws {
        let ifMatch = try entry.map(requiredETag)
        let encoded = try LedgerJSON.encoder.encode(draft.payload(forUpdate: entry != nil))
        _ = try await data(entry.map { "entries/\($0.id)" } ?? "entries",
                           method: entry == nil ? "POST" : "PATCH", body: encoded, ifMatch: ifMatch)
    }
    func delete(entry: LedgerEntry) async throws {
        _ = try await data("entries/\(entry.id)", method: "DELETE", ifMatch: requiredETag(entry))
    }

    private func requiredETag(_ entry: LedgerEntry) throws -> String {
        guard let tag = entry.revisionETag else { throw LedgerMessage("최신 거래를 열어 내용을 확인해 주세요.") }
        return tag
    }
}

struct ShoppingItem: Decodable, Identifiable, Equatable {
    let id, name, listName: String
}

struct ShoppingNotice: Decodable, Equatable, Identifiable {
    let itemId, name, listName, authorName: String
    var id: String { itemId }
}

extension LedgerAPI {
    func shoppingItems() async throws -> [ShoppingItem] {
        struct Result: Decodable { let items: [ShoppingItem] }
        let result: Result = try decode(await data("shopping/items"))
        return result.items
    }

    func addShoppingItem(name: String, listName: String, clientId: String) async throws -> ShoppingItem {
        let body = try LedgerJSON.encoder.encode(["name": name, "list_name": listName, "client_id": clientId])
        return try decode(await data("shopping/items", method: "POST", body: body))
    }

    func purchaseShoppingItem(id: String) async throws {
        _ = try await data("shopping/items/\(id)/purchase", method: "POST")
    }

    func shoppingNotifications() async throws -> [ShoppingNotice] {
        struct Result: Decodable { let notifications: [ShoppingNotice] }
        let result: Result = try decode(await data("shopping/notifications"))
        return result.notifications
    }

    func readShoppingNotifications(ids: [String]) async throws {
        let body = try LedgerJSON.encoder.encode(["item_ids": ids])
        _ = try await data("shopping/notifications/read", method: "POST", body: body)
    }

    func shoppingPushAvailable() async throws -> Bool {
        struct Result: Decodable { let enabled: Bool }
        let result: Result = try decode(await data("shopping/device"))
        return result.enabled
    }

    func registerShoppingDevice(token: String) async throws {
        let body = try LedgerJSON.encoder.encode(["token": token])
        _ = try await data("shopping/device", method: "POST", body: body)
    }
}
