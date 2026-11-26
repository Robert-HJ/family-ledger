import SwiftUI
import UIKit

struct FamilyView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let user: LedgerUser
    @State private var members: [Member] = []
    @State private var code = ""
    @State private var issue: String?
    @State private var busy = false
    @State private var copied = false
    var body: some View {
        NavigationStack {
            Form {
                Section(user.householdName) {
                    ForEach(members) { member in
                        HStack {
                            Text(member.name)
                            Spacer()
                            Text(member.role == "owner" ? "가구 관리자" : "구성원").foregroundStyle(.secondary)
                        }
                    }
                }
                if user.role == "owner" {
                    Section("가족 초대") {
                        if !code.isEmpty {
                            Text(code).font(.body.monospaced()).textSelection(.enabled)
                            Button(copied ? "복사됨" : "초대 코드 복사") {
                                UIPasteboard.general.setItems([["public.utf8-plain-text": code]],
                                    options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(300)])
                                copied = true
                            }
                        }
                        Button(code.isEmpty ? "초대 코드 만들기" : "다른 가족용 코드 만들기") {
                            run { code = try await client.invite(); copied = false }
                        }.disabled(busy)
                    }
                }
                Section("계정") {
                    Text(user.email)
                    Text(client.address.url.absoluteString).font(.footnote).foregroundStyle(.secondary)
                    Button("로그아웃", role: .destructive) {
                        run { try await store.signOut(); dismiss() }
                    }.disabled(busy)
                }
                if busy { ProgressView() }
                if let issue {
                    Section {
                        InlineIssue(message: issue)
                        Button("구성원 새로고침") { run { members = try await client.members() } }.disabled(busy)
                    }
                }
            }.navigationTitle("가족 및 계정").navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } } }
                .task { run { members = try await client.members() } }
        }
    }
    private func run(_ operation: @escaping () async throws -> Void) {
        guard !busy else { return }
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do { try await operation() }
            catch {
                if let failure = error as? HTTPFailure, failure.status == 401 { store.report(failure) }
                else { issue = error.localizedDescription }
            }
        }
    }
}
