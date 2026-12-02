import SwiftUI
import UserNotifications
import UIKit

@MainActor
final class ShoppingPushDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate, ObservableObject {
    @Published var token: String?
    @Published var registrationError: String?
    @Published var openedShopping = false

    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        token = deviceToken.map { String(format: "%02x", $0) }.joined()
        registrationError = nil
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        registrationError = "이 iPhone을 알림 서비스에 등록하지 못했습니다. 네트워크 연결과 앱의 푸시 서명 설정을 확인해 주세요."
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                            didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        Task { @MainActor in
            openedShopping = true
            completionHandler()
        }
    }
}

@MainActor
final class ShoppingInbox: ObservableObject {
    @Published private(set) var notices: [ShoppingNotice] = []
    @Published var pushStatus: String?
    private var generation = 0

    func refresh(_ client: LedgerAPI, store: LedgerStore) async {
        let started = generation
        do {
            let latest = try await client.shoppingNotifications()
            guard !Task.isCancelled, store.isActive(client), started == generation else { return }
            notices = latest
        } catch {
            if !Task.isCancelled { _ = store.handleSessionFailure(error, from: client) }
        }
    }

    func markRead(_ client: LedgerAPI, store: LedgerStore) async throws {
        let ids = notices.map(\.id)
        try await client.readShoppingNotifications(ids: ids)
        guard store.isActive(client) else { return }
        generation += 1
        let read = Set(ids)
        notices.removeAll { read.contains($0.id) }
    }

    private func preference(_ client: LedgerAPI, _ user: LedgerUser) -> String {
        "ledger.shopping.push.\(client.address.url.absoluteString).\(user.id)"
    }

    func register(_ client: LedgerAPI, user: LedgerUser, push: ShoppingPushDelegate, store: LedgerStore,
                  requestPermission: Bool) async {
        let key = preference(client, user)
        guard store.isActive(client), requestPermission || UserDefaults.standard.bool(forKey: key) else { return }
        do {
            guard try await client.shoppingPushAvailable() else {
                pushStatus = "이 서버는 앱 안에서 장보기 알림을 제공합니다."
                return
            }
            let center = UNUserNotificationCenter.current()
            let allowed: Bool
            if requestPermission {
                allowed = try await center.requestAuthorization(options: [.alert, .sound])
            } else {
                let settings = await center.notificationSettings()
                allowed = [.authorized, .provisional, .ephemeral].contains(settings.authorizationStatus)
            }
            guard store.isActive(client) else { return }
            guard allowed else {
                pushStatus = "iPhone 설정에서 가족 가계부 알림을 허용해 주세요."
                return
            }
            UserDefaults.standard.set(true, forKey: key)
            if let token = push.token {
                try await client.registerShoppingDevice(token: token)
                pushStatus = "이 iPhone에서 장보기 알림을 받습니다."
            } else {
                push.registrationError = nil
                pushStatus = "이 iPhone을 등록하는 중…"
                UIApplication.shared.registerForRemoteNotifications()
            }
        } catch {
            if !store.handleSessionFailure(error, from: client) { pushStatus = error.localizedDescription }
        }
    }
}

@MainActor
struct ShoppingView: View {
    let client: LedgerAPI
    let user: LedgerUser
    @ObservedObject var inbox: ShoppingInbox
    @EnvironmentObject private var store: LedgerStore
    @EnvironmentObject private var push: ShoppingPushDelegate
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var phase
    @State private var items: [ShoppingItem]?
    @State private var name = ""
    @State private var list = "장보기"
    @State private var clientId = UUID().uuidString
    @State private var busy = false
    @State private var epoch = 0
    @State private var issue: String?

    private var lists: [String] { Set((items ?? []).map(\.listName)).sorted() }
    private func trimmed(_ text: String) -> String { text.trimmingCharacters(in: .whitespacesAndNewlines) }

    var body: some View {
        NavigationStack {
            List {
                Section("살 물건 추가") {
                    TextField("목록 이름", text: $list)
                        .onChange(of: list) { _ in clientId = UUID().uuidString }
                    if !lists.isEmpty {
                        Menu("기존 목록 선택") {
                            ForEach(lists, id: \.self) { title in Button(title) { list = title } }
                        }
                    }
                    TextField("물건 이름", text: $name)
                        .onChange(of: name) { _ in clientId = UUID().uuidString }
                    Button("목록에 추가") {
                        let title = trimmed(list), product = trimmed(name), key = clientId
                        mutate {
                            let item = try await client.addShoppingItem(name: product, listName: title, clientId: key)
                            items = [item] + (items ?? []).filter { $0.id != item.id }
                            name = ""
                            clientId = UUID().uuidString
                        }
                    }
                    .disabled(trimmed(list).isEmpty || trimmed(name).isEmpty)
                }
                .disabled(busy)
                if let issue { InlineIssue(message: issue) }
                if items == nil {
                    ProgressView("목록 불러오는 중")
                } else if lists.isEmpty {
                    Text("아직 살 물건이 없습니다.").foregroundStyle(.secondary)
                }
                ForEach(lists, id: \.self) { title in
                    Section(title) {
                        ForEach((items ?? []).filter { $0.listName == title }) { item in
                            HStack {
                                Text(item.name)
                                Spacer()
                                Button("구매 완료") {
                                    mutate {
                                        try await client.purchaseShoppingItem(id: item.id)
                                        items?.removeAll { $0.id == item.id }
                                    }
                                }
                                .buttonStyle(.bordered)
                                .accessibilityLabel("\(item.name) 구매 완료")
                                .disabled(busy)
                            }
                        }
                    }
                }
                Section("장보기 알림") {
                    ForEach(inbox.notices) { notice in
                        Text("\(notice.authorName)님이 \(notice.listName)에 \(notice.name)을 추가했어요.")
                    }
                    if !inbox.notices.isEmpty {
                        Button("모두 읽음") { mutate { try await inbox.markRead(client, store: store) } }
                            .disabled(busy)
                    }
                    Button("이 iPhone에서 푸시 알림 받기") {
                        Task { await inbox.register(client, user: user, push: push, store: store, requestPermission: true) }
                    }
                    if let status = push.registrationError ?? inbox.pushStatus { Text(status).font(.footnote) }
                }
            }
            .navigationTitle("가족 장보기")
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } } }
            .refreshable { await reload() }
            .task(id: phase) {
                guard phase == .active else { return }
                while !Task.isCancelled {
                    await reload()
                    do { try await Task.sleep(nanoseconds: 4_000_000_000) } catch { return }
                }
            }
        }
    }

    @MainActor private func reload() async {
        guard !busy, store.isActive(client) else { return }
        epoch += 1
        let request = epoch
        do {
            let latest = try await client.shoppingItems()
            if !Task.isCancelled, store.isActive(client), request == epoch { items = latest }
        } catch {
            if !Task.isCancelled, request == epoch, !store.handleSessionFailure(error, from: client) {
                issue = error.localizedDescription
            }
        }
    }

    private func mutate(_ action: @escaping @MainActor () async throws -> Void) {
        guard !busy, store.isActive(client) else { return }
        busy = true
        epoch += 1
        issue = nil
        Task { @MainActor in
            defer { busy = false }
            do { try await action() }
            catch {
                if !store.handleSessionFailure(error, from: client) { issue = error.localizedDescription }
            }
        }
    }
}
