import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

struct HTTPFailure: LocalizedError {
    let status: Int
    let message: String
    var errorDescription: String? { message }
}

enum HouseholdDeparture: Equatable {
    case completed
    case requiresSignIn
}

private final class RedirectPolicy: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        // API routes return a final response. A redirect must never forward a password, draft, or invite.
        completionHandler(nil)
    }
}

final class LedgerAPI {
    let address: ServerAddress
    let session: URLSession
    init(address: ServerAddress, configuration: URLSessionConfiguration = .default) {
        self.address = address
        configuration.httpCookieAcceptPolicy = .always
        configuration.httpShouldSetCookies = true
        configuration.urlCache = nil
        configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.timeoutIntervalForRequest = 25
        session = URLSession(configuration: configuration, delegate: RedirectPolicy(), delegateQueue: nil)
    }
    deinit { session.invalidateAndCancel() }

    private func data(_ path: String, method: String = "GET", body: Data? = nil,
                      query: [URLQueryItem] = []) async throws -> Data {
        let url = address.url.appendingPathComponent("api").appendingPathComponent(path)
        var components = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        if !query.isEmpty { components.queryItems = query }
        var request = URLRequest(url: components.url!)
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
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
            throw HTTPFailure(status: response.statusCode, message: detail?["detail"] as? String ?? fallback)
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
    func me() async throws -> LedgerUser { try decode(await data("me")) }
    func login(email: String, password: String) async throws -> LedgerUser {
        try decode(await data("auth/login", method: "POST", body: LedgerJSON.encoder.encode(["email": email, "password": password])))
    }
    func register(email: String, password: String, name: String, household: String, invite: String) async throws -> LedgerUser {
        var body = ["name": name, "email": email, "password": password]
        if !invite.isEmpty { body["invite_code"] = invite }
        else { body["household_name"] = household }
        return try decode(await data("auth/register", method: "POST", body: LedgerJSON.encoder.encode(body)))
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
    func summary(month: String) async throws -> MonthSummary {
        try decode(await data("summary", query: [URLQueryItem(name: "month", value: month)]))
    }
    func assets(asOf: Date) async throws -> AssetSnapshot {
        try decode(await data("assets", query: [URLQueryItem(name: "as_of", value: LedgerCalendar.day(asOf))]))
    }
    func assetOptions() async throws -> LedgerAssetOptions { try decode(await data("assets/options")) }
    func budgets(month: String) async throws -> [MonthBudget] {
        try decode(await data("budgets", query: [URLQueryItem(name: "month", value: month)]))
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
    func save(_ draft: EntryDraft, id: String? = nil) async throws {
        let encoded = try LedgerJSON.encoder.encode(draft.payload(forUpdate: id != nil))
        _ = try await data(id.map { "entries/\($0)" } ?? "entries", method: id == nil ? "POST" : "PATCH", body: encoded)
    }
    func delete(id: String) async throws { _ = try await data("entries/\(id)", method: "DELETE") }
}
