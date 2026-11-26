import SwiftUI

private enum PendingEntry {
    case none, retryable, unreadable
}

struct EntryEditor: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let user: LedgerUser
    let entry: LedgerEntry?
    let onSaved: (Date?) -> Void
    @State private var draft: EntryDraft
    @FocusState private var amountFocused: Bool
    @State private var busy = false
    @State private var issue: String?
    @State private var pendingEntry = PendingEntry.none
    @State private var deleteConfirmed = false
    @State private var discardConfirmed = false

    private var pending: Bool { pendingEntry != .none }

    init(client: LedgerAPI, user: LedgerUser, entry: LedgerEntry?, draft: EntryDraft, onSaved: @escaping (Date?) -> Void) {
        self.client = client; self.user = user; self.entry = entry; self.onSaved = onSaved
        _draft = State(initialValue: draft)
    }
    var body: some View {
        NavigationStack {
            Form {
                if pending {
                    Section {
                        Text(pendingEntry == .retryable
                            ? "저장 결과를 확인하지 못한 입력이 있어요. 같은 내용으로 다시 저장하면 중복을 확인합니다."
                            : "대기 중인 입력을 읽을 수 없어요. 거래 목록에서 저장 여부를 확인해 주세요.")
                        Button("대기 중인 입력 지우기", role: .destructive) { discardConfirmed = true }
                    }
                }
                Section {
                    HStack {
                        Text("금액").accessibilityHidden(true)
                        TextField("0", text: $draft.amountText).keyboardType(.numberPad)
                            .multilineTextAlignment(.trailing)
                            .font(.title2.weight(.semibold))
                            .monospacedDigit()
                            .focused($amountFocused)
                            .accessibilityLabel("거래 금액")
                            .accessibilityHint("원 단위로 입력합니다.")
                        Text("원").foregroundStyle(.secondary).accessibilityHidden(true)
                    }
                    Picker("거래 유형", selection: $draft.kind) {
                        ForEach(TransactionKind.allCases) { Text($0.label).tag($0) }
                    }
                    DatePicker("날짜", selection: $draft.date, displayedComponents: .date)
                }.disabled(busy || pending)
                Section {
                    TextField("분류", text: $draft.category)
                    TextField(draft.kind.movesFunds ? "출금 자산" : "결제수단·자산", text: $draft.account)
                    if draft.kind.movesFunds { TextField("입금 자산", text: $draft.counterAccount) }
                    TextField("메모 (선택)", text: $draft.memo, axis: .vertical).lineLimit(1...4)
                }.disabled(busy || pending)
                if let issue { Section { InlineIssue(message: issue) } }
                if entry != nil {
                    Section { Button("이 거래 삭제", role: .destructive) { deleteConfirmed = true } }.disabled(busy)
                }
            }
            .navigationTitle(entry == nil ? "거래 입력" : "거래 수정").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("닫기") { dismiss() }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    if busy { ProgressView() }
                    else {
                        Button(pending ? "다시 저장" : "저장") { save() }
                            .disabled(pendingEntry == .unreadable)
                    }
                }
                ToolbarItemGroup(placement: .keyboard) {
                    if amountFocused {
                        Spacer()
                        Button("완료") { amountFocused = false }
                    }
                }
            }
            .interactiveDismissDisabled(busy)
            .task {
                recoverDraft()
                if entry == nil && !pending && draft.amountText.isEmpty { amountFocused = true }
            }
            .onChange(of: draft.kind) { kind in
                guard !pending else { return }
                if kind.movesFunds { draft.category = kind.label }
                else if ["이체", "카드대금", "식비", "급여"].contains(draft.category) {
                    draft.category = kind == .income ? "급여" : "식비"
                }
            }
            .confirmationDialog("이 거래를 삭제할까요?", isPresented: $deleteConfirmed, titleVisibility: .visible) {
                Button("삭제", role: .destructive) { remove() }
                Button("취소", role: .cancel) {}
            }
            .confirmationDialog("먼저 거래 목록에서 저장 여부를 확인하세요.", isPresented: $discardConfirmed, titleVisibility: .visible) {
                Button("대기 입력 지우기", role: .destructive) {
                    do { try clearDraft(); dismiss(); onSaved(nil) }
                    catch { issue = error.localizedDescription }
                }
                Button("취소", role: .cancel) {}
            }
        }
    }
    private func file() throws -> URL { try DraftCache.location(server: client.address.url, userId: user.id) }
    private func clearDraft() throws {
        let url = try file()
        if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
        pendingEntry = .none
    }
    private func recoverDraft() {
        guard entry == nil else { return }
        do {
            let url = try file()
            guard FileManager.default.fileExists(atPath: url.path) else { return }
            draft = try LedgerJSON.decoder.decode(EntryDraft.self, from: Data(contentsOf: url))
            pendingEntry = .retryable
        } catch { pendingEntry = .unreadable }
    }
    private func save() {
        guard !busy, pendingEntry != .unreadable else { return }
        do {
            _ = try draft.payload(forUpdate: entry != nil)
            if entry == nil {
                try LedgerJSON.encoder.encode(draft).write(to: file(), options: [.atomic, .completeFileProtection])
                pendingEntry = .retryable
            }
        } catch { issue = error.localizedDescription; return }
        amountFocused = false
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                try await client.save(draft, id: entry?.id)
                if entry == nil { try clearDraft() }
                dismiss(); onSaved(draft.date)
            } catch {
                if let failure = error as? HTTPFailure {
                    if failure.status == 401 { store.report(failure); return }
                    if entry == nil && [400, 422].contains(failure.status) {
                        do { try clearDraft() } catch { issue = error.localizedDescription; return }
                    }
                }
                issue = error.localizedDescription
            }
        }
    }
    private func remove() {
        guard let entry, !busy else { return }
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do { try await client.delete(id: entry.id); dismiss(); onSaved(nil) }
            catch {
                if let failure = error as? HTTPFailure, failure.status == 401 { store.report(failure) }
                else { issue = error.localizedDescription }
            }
        }
    }
}
