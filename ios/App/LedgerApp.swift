import CryptoKit
import SwiftUI
import UIKit

@main
@MainActor
struct HouseholdLedgerApp: App {
    @UIApplicationDelegateAdaptor(ShoppingPushDelegate.self) private var shoppingPush
    @StateObject private var store = LedgerStore()
    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(store)
                .environmentObject(shoppingPush)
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
    static func location(server: URL, userId: String, householdId: String? = nil,
                         directoryName: String = "PendingEntries") throws -> URL {
        let directory = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                   appropriateFor: nil, create: true).appendingPathComponent(directoryName)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var protectedDirectory = directory
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try protectedDirectory.setResourceValues(values)
        let key = [server.absoluteString, userId, householdId].compactMap { $0 }.joined(separator: "|")
        let digest = SHA256.hash(data: Data(key.utf8))
        return directory.appendingPathComponent(digest.map { String(format: "%02x", $0) }.joined())
    }
}

@MainActor
final class LedgerStore: ObservableObject {
    enum LedgerRecovery {
        case loading
        case failed(String)
    }

    @Published private(set) var client: LedgerAPI?
    @Published private(set) var user: LedgerUser?
    @Published private(set) var ledgerRecovery: LedgerRecovery?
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
            signedIn(profile)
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
        do { signedIn(try await client.me()) }
        catch let response as HTTPFailure where response.status == 401 { user = nil }
        catch { self.error = error.localizedDescription }
    }

    func signedIn(_ profile: LedgerUser) {
        guard let client else { return }
        self.client = client.scoped(to: profile)
        user = profile
    }

    func isActive(_ origin: LedgerAPI) -> Bool { client === origin && ledgerRecovery == nil && user != nil }

    func switchLedger(to scope: LedgerScope, from origin: LedgerAPI) async {
        guard isActive(origin), let user, let current = user.ledgerScope, current != scope,
              scope != .shared || user.sharedAvailable != false else { return }
        ledgerRecovery = .loading
        do {
            signedIn(try await origin.switchLedger(to: scope))
            ledgerRecovery = nil
        } catch {
            // The server may have switched before its reply was lost. Read the session before showing any ledger.
            await recoverLedger(using: origin, expected: scope, switchIssue: error.localizedDescription)
        }
    }

    func retryLedgerRecovery() async {
        guard case .failed? = ledgerRecovery, let client else { return }
        ledgerRecovery = .loading
        await recoverLedger(using: client)
    }

    private func recoverLedger(using origin: LedgerAPI, expected: LedgerScope? = nil, switchIssue: String? = nil) async {
        do {
            let profile = try await origin.me()
            signedIn(profile)
            ledgerRecovery = nil
            if let expected, expected != profile.ledgerScope { error = switchIssue }
        } catch let failure as HTTPFailure where failure.status == 401 {
            user = nil
            ledgerRecovery = nil
            error = failure.localizedDescription
        } catch {
            ledgerRecovery = .failed(error.localizedDescription)
        }
    }

    func handleSessionFailure(_ error: Error, from origin: LedgerAPI) -> Bool {
        guard isActive(origin) else { return true }
        guard let failure = error as? HTTPFailure else { return false }
        if failure.status == 401 {
            user = nil
            self.error = failure.localizedDescription
            return true
        }
        if failure.ledgerContextChanged {
            ledgerRecovery = .loading
            Task { await recoverLedger(using: origin) }
            return true
        }
        return false
    }

    func signOut(from origin: LedgerAPI) async throws {
        guard isActive(origin) else { return }
        try await origin.logout()
        guard isActive(origin) else { return }
        user = nil
    }

    func leaveHousehold(password: String, from origin: LedgerAPI) async throws {
        guard isActive(origin) else { return }
        let departure = try await origin.leaveHousehold(password: password)
        guard isActive(origin) else { return }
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
            else if let recovery = store.ledgerRecovery {
                switch recovery {
                case .loading:
                    ProgressView("장부를 확인하는 중")
                case .failed(let message):
                    VStack(spacing: 16) {
                        InlineIssue(message: message)
                        Button("장부 다시 확인") { Task { await store.retryLedgerRecovery() } }
                            .buttonStyle(.bordered)
                    }
                    .padding()
                }
            }
            else if let client = store.client, let user = store.user {
                LedgerHomeView(client: client, user: user)
                    .id(ObjectIdentifier(client))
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
    private enum Mode { case login, signup }

    @EnvironmentObject private var store: LedgerStore
    @State private var server = ""
    @State private var mode = Mode.login
    @State private var joining = false
    @State private var email = ""
    @State private var password = ""
    @State private var name = ""
    @State private var household = ""
    @State private var invite = ""
    @State private var busy = false
    @State private var issue: String?
    @State private var signupRecoveryEmail: String?

    private var submittedEmail: String { email.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var signupHousehold: SignupHousehold? {
        let value = (joining ? invite : household).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return nil }
        return joining ? .join(invite: value) : .create(name: value)
    }
    private var canSubmit: Bool {
        guard !submittedEmail.isEmpty, !password.isEmpty else { return false }
        if mode == .login { return true }
        return signupRecoveryEmail == nil && signupHousehold != nil &&
            !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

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
                        Text("로그인").tag(Mode.login)
                        Text("가입").tag(Mode.signup)
                    }
                    .pickerStyle(.segmented)
                    .disabled(signupRecoveryEmail != nil)
                    .onChange(of: mode) { _ in issue = nil }
                    if mode == .signup, let recoveryEmail = signupRecoveryEmail {
                        InlineIssue(message: "가입 결과를 확인하지 못했습니다. 같은 이메일로 로그인해 확인할 수 있습니다.")
                        Button("로그인으로 확인") {
                            email = recoveryEmail
                            mode = .login
                        }
                        Button("가입 정보 수정", action: returnToSignup)
                    } else {
                        if mode == .signup {
                            TextField("이름", text: $name).textContentType(.name)
                                .accessibilityIdentifier("signin.name")
                        }
                        TextField("이메일", text: $email).keyboardType(.emailAddress)
                            .textContentType(.username).textInputAutocapitalization(.never).autocorrectionDisabled()
                            .accessibilityIdentifier("signin.email")
                            .disabled(signupRecoveryEmail != nil)
                        SecureField("비밀번호", text: $password)
                            .textContentType(mode == .signup ? .newPassword : .password)
                            .accessibilityIdentifier("signin.password")
                        if mode == .signup {
                            Picker("가구", selection: $joining) {
                                Text("새 가구 만들기").tag(false)
                                Text("초대받은 가구 참여").tag(true)
                            }
                            .accessibilityIdentifier("signin.household-choice")
                            if joining {
                                TextField("초대 코드", text: $invite).textInputAutocapitalization(.never).autocorrectionDisabled()
                                    .accessibilityIdentifier("signin.invite")
                            } else { TextField("가구 이름", text: $household) }
                        }
                        InlineIssue(message: issue)
                        Button(mode == .signup ? "가계부 시작" : "로그인") { submit(using: client) }
                            .accessibilityIdentifier("signin.submit")
                            .disabled(!canSubmit)
                        if signupRecoveryEmail != nil {
                            Button("가입 정보 수정", action: returnToSignup)
                        }
                    }
                }.disabled(busy)
                Section {
                    if let recoveryURL = client.address.recoveryURL {
                        Link("계정 복구", destination: recoveryURL).disabled(busy)
                    }
                    Button("서버 변경") { clearForm(); store.forgetServer() }.disabled(busy)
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

    private func submit(using client: LedgerAPI) {
        guard canSubmit else { return }
        let address = signupRecoveryEmail ?? submittedEmail
        run {
            let profile: LedgerUser
            if mode == .signup {
                guard let selection = signupHousehold else { return }
                do {
                    profile = try await client.register(email: address, password: password, name: name, household: selection)
                } catch SignupFailure.outcomeUnknown {
                    signupRecoveryEmail = address
                    return
                }
            } else {
                profile = try await client.login(email: address, password: password)
            }
            clearForm()
            store.signedIn(profile)
        }
    }

    private func returnToSignup() {
        signupRecoveryEmail = nil
        issue = nil
        mode = .signup
    }

    private func clearForm() {
        mode = .login
        joining = false
        email = ""
        password = ""
        name = ""
        household = ""
        invite = ""
        issue = nil
        signupRecoveryEmail = nil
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
