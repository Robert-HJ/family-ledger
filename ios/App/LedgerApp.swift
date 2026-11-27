import CryptoKit
import SwiftUI
import UIKit

@main
@MainActor
struct HouseholdLedgerApp: App {
    @StateObject private var store = LedgerStore()
    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(store)
                .environment(\.calendar, LedgerCalendar.calendar)
                .environment(\.timeZone, LedgerCalendar.calendar.timeZone)
                .environment(\.locale, Locale(identifier: "ko_KR"))
                .tint(.ledgerAccent)
        }
    }
}

extension Color {
    private static let ledgerRed = UIColor(red: 173.0 / 255, green: 73.0 / 255, blue: 57.0 / 255, alpha: 1)
    static let ledgerButtonAccent = Color(uiColor: ledgerRed)
    static let ledgerAccent = Color(uiColor: UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0.96, green: 0.65, blue: 0.59, alpha: 1)
            : Color.ledgerRed
    })
    static let ledgerIncome = Color(uiColor: UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 0.64, green: 0.79, blue: 0.94, alpha: 1)
            : UIColor(red: 0.19, green: 0.36, blue: 0.53, alpha: 1)
    })
    static let ledgerPaper = Color(uiColor: UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? .systemGroupedBackground
            : UIColor(red: 0.985, green: 0.975, blue: 0.96, alpha: 1)
    })
}

enum DraftCache {
    static func location(server: URL, userId: String) throws -> URL {
        let directory = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                   appropriateFor: nil, create: true).appendingPathComponent("PendingEntries")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var protectedDirectory = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try protectedDirectory.setResourceValues(values)
        let digest = SHA256.hash(data: Data("\(server.absoluteString)|\(userId)".utf8))
        return directory.appendingPathComponent(digest.map { String(format: "%02x", $0) }.joined())
    }
}

@MainActor
final class LedgerStore: ObservableObject {
    @Published private(set) var client: LedgerAPI?
    @Published private(set) var user: LedgerUser?
    @Published var restoring = false
    @Published var error: String?

    init() {
        if let value = UserDefaults.standard.string(forKey: "ledger.server"),
           let address = try? Self.address(value) { client = LedgerAPI(address: address) }
    }

    private static func address(_ value: String) throws -> ServerAddress {
        #if DEBUG
        return try ServerAddress(value, allowLocalHTTP: true)
        #else
        return try ServerAddress(value)
        #endif
    }

    func connect(_ raw: String) async throws {
        let address = try Self.address(raw)
        let newClient = LedgerAPI(address: address)
        do {
            let profile = try await newClient.me()
            client = newClient
            user = profile
        } catch let response as HTTPFailure where response.status == 401 {
            client = newClient
            user = nil
        }
        UserDefaults.standard.set(address.url.absoluteString, forKey: "ledger.server")
    }

    func restore() async {
        guard let client else { return }
        restoring = true
        defer { restoring = false }
        do { user = try await client.me() }
        catch let response as HTTPFailure where response.status == 401 { user = nil }
        catch { self.error = error.localizedDescription }
    }

    func signedIn(_ profile: LedgerUser) { user = profile }
    func report(_ failure: Error) {
        if let rejected = failure as? HTTPFailure, rejected.status == 401 { user = nil }
        if (failure as? URLError)?.code != .cancelled && !(failure is CancellationError) {
            error = failure.localizedDescription
        }
    }
    func signOut() async throws {
        guard let client else { return }
        try await client.logout()
        user = nil
    }
    func leaveHousehold(password: String) async throws {
        guard let client else { return }
        let departure = try await client.leaveHousehold(password: password)
        user = nil
        switch departure {
        case .completed:
            error = "가구에서 나왔습니다. 다시 참여하려면 새 초대 코드와 현재 비밀번호가 필요합니다."
        case .requiresSignIn:
            error = "가구 나가기 결과를 확인하지 못했습니다. 다시 로그인해 주세요. 이미 가구에서 나왔다면 새 초대 코드가 필요합니다."
        }
    }
    func forgetServer() {
        guard user == nil else { return }
        client?.clearSessionCookie()
        client = nil
        UserDefaults.standard.removeObject(forKey: "ledger.server")
    }
}

private struct RootView: View {
    @EnvironmentObject private var store: LedgerStore
    @State private var started = false
    var body: some View {
        NavigationStack {
            if store.restoring { ProgressView("가계부를 불러오는 중") }
            else if let client = store.client, let user = store.user {
                LedgerHomeView(client: client, user: user)
                    .id(LedgerSessionScope(server: client.address.url, userId: user.id, householdId: user.householdId))
            } else {
                SignInView()
            }
        }
        .task {
            guard !started else { return }
            started = true
            await store.restore()
        }
        .alert("확인해 주세요", isPresented: Binding(get: { store.error != nil }, set: { if !$0 { store.error = nil } })) {
            Button("확인") { store.error = nil }
        } message: { Text(store.error ?? "") }
    }
}

struct InlineIssue: View {
    let message: String?
    var body: some View {
        if let message {
            Label(message, systemImage: "exclamationmark.circle")
                .font(.footnote).foregroundStyle(.red).accessibilityLabel("오류: " + message)
        }
    }
}

struct SignInView: View {
    @EnvironmentObject private var store: LedgerStore
    @State private var server = ""
    @State private var mode = 0
    @State private var joining = false
    @State private var email = ""
    @State private var password = ""
    @State private var name = ""
    @State private var household = ""
    @State private var invite = ""
    @State private var busy = false
    @State private var issue: String?

    var body: some View {
        Form {
            Section {
                Label("가족 가계부", systemImage: "book.closed.fill")
                    .font(.largeTitle.bold())
                    .padding(.vertical, 12)
            }.listRowBackground(Color.clear)
            if let client = store.client {
                Section {
                    Picker("계정", selection: $mode) {
                        Text("로그인").tag(0)
                        Text("가입").tag(1)
                    }.pickerStyle(.segmented)
                    if mode == 1 {
                        TextField("이름", text: $name).textContentType(.name)
                    }
                    TextField("이메일", text: $email).keyboardType(.emailAddress)
                        .textContentType(.username).textInputAutocapitalization(.never).autocorrectionDisabled()
                        .accessibilityIdentifier("signin.email")
                    SecureField("비밀번호", text: $password)
                        .textContentType(mode == 1 ? .newPassword : .password)
                        .accessibilityIdentifier("signin.password")
                    if mode == 1 {
                        Picker("가구", selection: $joining) {
                            Text("새 가구 만들기").tag(false)
                            Text("초대받은 가구 참여").tag(true)
                        }
                        if joining {
                            TextField("초대 코드", text: $invite).textInputAutocapitalization(.never).autocorrectionDisabled()
                        } else { TextField("가구 이름", text: $household) }
                    }
                    InlineIssue(message: issue)
                    Button(mode == 1 ? "가계부 시작" : "로그인") {
                        run {
                            let address = email.trimmingCharacters(in: .whitespacesAndNewlines)
                            let user: LedgerUser
                            if mode == 1 {
                                user = try await client.register(email: address, password: password, name: name,
                                    household: joining ? "" : household, invite: joining ? invite.trimmingCharacters(in: .whitespacesAndNewlines) : "")
                            } else { user = try await client.login(email: address, password: password) }
                            password = ""
                            store.signedIn(user)
                        }
                    }
                    .accessibilityIdentifier("signin.submit")
                    .disabled(email.isEmpty || password.isEmpty || (mode == 1 && (name.isEmpty || (joining ? invite.isEmpty : household.isEmpty))))
                }.disabled(busy)
                Section {
                    if let recoveryURL = client.address.recoveryURL {
                        Link("계정 복구", destination: recoveryURL).disabled(busy)
                    }
                    Button("서버 변경") { issue = nil; password = ""; store.forgetServer() }.disabled(busy)
                } footer: { Text(client.address.url.absoluteString) }
            } else {
                Section {
                    TextField("https://", text: $server).keyboardType(.URL).textContentType(.URL)
                        .textInputAutocapitalization(.never).autocorrectionDisabled()
                    InlineIssue(message: issue)
                    Button("서버 연결") { run { try await store.connect(server) } }
                        .disabled(server.isEmpty || busy)
                } header: { Text("가계부 서버 주소") }
                footer: { Text("가족이 웹에서 가계부를 여는 주소를 입력하세요.") }
            }
            if busy { ProgressView() }
        }
        .scrollContentBackground(.hidden).background(Color.ledgerPaper)
        .navigationBarTitleDisplayMode(.inline)
    }
    private func run(_ action: @escaping () async throws -> Void) {
        guard !busy else { return }
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do { try await action() }
            catch { issue = error.localizedDescription }
        }
    }
}
