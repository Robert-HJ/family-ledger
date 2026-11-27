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
    @State private var leavePassword = ""
    @State private var confirmLeave = false

    private var isPersonal: Bool { user.ledgerScope == .personal }
    private var title: String { isPersonal ? "계정" : "가족 및 계정" }

    var body: some View {
        NavigationStack {
            Form {
                if !isPersonal {
                    Section(user.householdName) {
                        ForEach(members) { member in
                            HStack {
                                Text(member.name)
                                Spacer()
                                Text(member.role == "owner" ? "가구 관리자" : "구성원").foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                if !isPersonal && user.role == "owner" {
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
                    if let recoveryURL = client.address.recoveryURL {
                        Link("계정 복구", destination: recoveryURL).disabled(busy)
                    }
                    Button("로그아웃", role: .destructive) {
                        run { try await store.signOut(from: client); dismiss() }
                    }.disabled(busy)
                }
                if !isPersonal && user.role == "member" {
                    Section("가구 나가기") {
                        Text("기존 거래와 작성자 기록은 가족 장부에 남습니다. 모든 기기에서 로그아웃되고 복구 코드는 만료됩니다. 다시 참여하려면 새 초대 코드와 현재 비밀번호가 필요합니다.")
                            .font(.subheadline).foregroundStyle(.secondary)
                        SecureField("현재 비밀번호", text: $leavePassword)
                            .textContentType(.password)
                        Button("이 가구 나가기", role: .destructive) { confirmLeave = true }
                            .disabled(leavePassword.isEmpty)
                    }.disabled(busy)
                } else if !isPersonal && user.role == "owner" {
                    Section {
                        Text("가구 관리자는 가구에서 나갈 수 없습니다.")
                            .font(.subheadline).foregroundStyle(.secondary)
                    }
                }
                if busy { ProgressView() }
                if let issue {
                    Section {
                        InlineIssue(message: issue)
                        if !isPersonal {
                            Button("구성원 새로고침") { run { members = try await client.members() } }.disabled(busy)
                        }
                    }
                }
            }.navigationTitle(title).navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("닫기") { dismiss() }.disabled(busy)
                    }
                }
                .confirmationDialog("이 가구에서 나갈까요?", isPresented: $confirmLeave, titleVisibility: .visible) {
                    Button("가구 나가기", role: .destructive) {
                        let password = leavePassword
                        leavePassword = ""
                        run {
                            try await store.leaveHousehold(password: password, from: client)
                            dismiss()
                        }
                    }
                    Button("취소", role: .cancel) { leavePassword = "" }
                } message: {
                    Text("모든 기기에서 로그아웃됩니다.")
                }
                .task {
                    if !isPersonal { run { members = try await client.members() } }
                }
        }
        .interactiveDismissDisabled(busy)
        .onDisappear { leavePassword = "" }
    }
    private func run(_ operation: @escaping () async throws -> Void) {
        guard !busy, store.isActive(client) else { return }
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do { try await operation() }
            catch {
                if !store.handleSessionFailure(error, from: client) { issue = error.localizedDescription }
            }
        }
    }
}
