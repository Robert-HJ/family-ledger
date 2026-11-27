import SwiftUI

private enum PendingEntry {
    case none, retryable, unreadable
}

private enum EntryConflict {
    case missingRevision, changed, deleted

    var message: String {
        switch self {
        case .missingRevision: return "거래의 버전 정보를 확인할 수 없습니다. 최신 거래를 열어 주세요."
        case .changed: return "열었을 때와 거래 내용이 달라졌습니다. 최신 거래를 확인한 뒤 다시 수정해 주세요."
        case .deleted: return "이미 삭제된 거래입니다. 작성하던 내용은 아래에서 확인할 수 있습니다."
        }
    }
}

struct EntryEditor: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let user: LedgerUser
    let refundSource: LedgerEntry?
    let onSaved: (Date?) -> Void
    @State private var entry: LedgerEntry?
    @State private var draft: EntryDraft
    @State private var conflict: EntryConflict?
    @FocusState private var amountFocused: Bool
    @State private var busy = false
    @State private var issue: String?
    @State private var members: [Member] = []
    @State private var categories: [LedgerCategoryOption]?
    @State private var categoryIsAutomatic = true
    @State private var assetOptions: LedgerAssetOptions?
    @State private var memberIssue: String?
    @State private var pendingEntry = PendingEntry.none
    @State private var legacyDraft: EntryDraft?
    @State private var choosingPreset = false
    @State private var deleteConfirmed = false
    @State private var discardConfirmed = false

    private var pending: Bool { pendingEntry != .none }
    private var linkedRefund: Bool { draft.originalEntryId != nil }
    private var selectedOriginal: LedgerEntry? {
        guard store.isActive(client), let refundSource, refundSource.id == draft.originalEntryId else { return nil }
        return refundSource
    }

    init(client: LedgerAPI, user: LedgerUser, entry: LedgerEntry?, draft: EntryDraft,
         refundSource: LedgerEntry? = nil, onSaved: @escaping (Date?) -> Void) {
        self.client = client; self.user = user; self.onSaved = onSaved
        self.refundSource = refundSource
        _entry = State(initialValue: entry)
        _draft = State(initialValue: draft)
        _conflict = State(initialValue: entry.flatMap { $0.revisionETag == nil ? .missingRevision : nil })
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
                if let legacyDraft {
                    legacyDraftNotice(legacyDraft)
                }
                if let entry, entry.kind == .refund, entry.originalEntryId != nil {
                    LedgerRefundOriginSection(client: client, refund: entry)
                } else if linkedRefund {
                    Section("원거래") {
                        if let original = selectedOriginal {
                            Text(original.merchant.flatMap { $0.isEmpty ? nil : $0 } ?? original.category)
                            Text(original.transactionDate + " · " + LedgerAmount.won(original.amountKrw))
                                .font(.subheadline).foregroundStyle(.secondary)
                        } else {
                            Text("연결된 지출")
                        }
                    }
                }
                if entry == nil && !linkedRefund && !pending {
                    Section {
                        Button {
                            amountFocused = false
                            choosingPreset = true
                        } label: {
                            Label("자주 쓰는 거래", systemImage: "star")
                                .frame(minHeight: 44)
                        }
                        .accessibilityIdentifier("entry.presets")
                        .disabled(busy)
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
                            .accessibilityIdentifier("entry.amount")
                        Text("원").foregroundStyle(.secondary).accessibilityHidden(true)
                    }
                    if linkedRefund {
                        LabeledContent("거래 유형", value: TransactionKind.refund.label)
                    } else {
                        Picker("거래 유형", selection: Binding(get: { draft.kind }, set: changeKind)) {
                            ForEach(TransactionKind.allCases) { Text($0.label).tag($0) }
                        }
                    }
                    if let originalDate = selectedOriginal.flatMap({ LedgerCalendar.parseDay($0.transactionDate) }) {
                        DatePicker("날짜", selection: $draft.date, in: originalDate..., displayedComponents: .date)
                    } else {
                        DatePicker("날짜", selection: $draft.date, displayedComponents: .date)
                    }
                    if let entry {
                        LabeledContent("기록 시각", value: entry.recordedAtTitle ?? "알 수 없음")
                            .accessibilityIdentifier("entry.recorded-at")
                    }
                }.disabled(busy || pending || conflict != nil)
                Section {
                    if linkedRefund {
                        LabeledContent("분류", value: draft.category)
                        LabeledContent("결제수단·자산", value: draft.account)
                    } else {
                        TextField("분류", text: Binding(get: { draft.category }, set: chooseCategory))
                            .accessibilityIdentifier("entry.category")
                        categoryPicker
                        TextField(draft.kind.movesFunds ? "출금 자산" : "결제수단·자산", text: $draft.account)
                            .accessibilityIdentifier("entry.account")
                        accountPicker(draft.kind.movesFunds ? "등록된 출금 자산에서 선택" : "등록된 결제수단에서 선택",
                                      id: "entry.accounts.source", selection: $draft.account,
                                      excluding: draft.kind.movesFunds ? draft.counterAccount : "")
                        if draft.kind.movesFunds {
                            TextField("입금 자산", text: $draft.counterAccount)
                                .accessibilityIdentifier("entry.counter-account")
                            accountPicker("등록된 입금 자산에서 선택", id: "entry.accounts.destination",
                                          selection: $draft.counterAccount, excluding: draft.account)
                        }
                    }
                    payerPicker
                    if let memberIssue {
                        InlineIssue(message: memberIssue)
                        Button("구성원 다시 불러오기") { Task { await loadMembers() } }
                    }
                }.disabled(busy || pending || conflict != nil)
                Section("추가 정보") {
                    TextField("거래처", text: Binding(
                        get: { draft.merchant ?? "" },
                        set: { draft.merchant = $0 }
                    ))
                    TextField("태그 (쉼표로 구분)", text: Binding(
                        get: { draft.displayTags },
                        set: { draft.tagsText = $0 }
                    ))
                    TextField("메모 (선택)", text: $draft.memo, axis: .vertical).lineLimit(1...4)
                }.disabled(busy || pending || conflict != nil)
                if conflict == nil, let issue { Section { InlineIssue(message: issue) } }
                if entry != nil && conflict == nil {
                    Section { Button("이 거래 삭제", role: .destructive) { deleteConfirmed = true } }.disabled(busy)
                }
            }
            .safeAreaInset(edge: .top, spacing: 0) {
                if let conflict { conflictNotice(conflict) }
            }
            .navigationTitle(entry != nil ? "거래 수정" : linkedRefund ? "부분 환불 입력" : "거래 입력")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if conflict == nil {
                        Button("닫기") { dismiss() }.disabled(busy)
                    } else {
                        Button("거래 목록") { dismiss(); onSaved(nil) }.disabled(busy)
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if busy { ProgressView() }
                    else {
                        Button(pending ? "다시 저장" : "저장") { save() }
                            .disabled(pendingEntry == .unreadable || conflict != nil)
                            .accessibilityIdentifier("entry.save")
                    }
                }
                ToolbarItemGroup(placement: .keyboard) {
                    if amountFocused {
                        Spacer()
                        Button("완료") { amountFocused = false }
                            .accessibilityIdentifier("entry.amount.done")
                    }
                }
            }
            .interactiveDismissDisabled(busy || conflict != nil)
            .navigationDestination(isPresented: $choosingPreset) {
                LedgerPresetPicker(client: client) { preset in
                    draft.apply(preset)
                    categoryIsAutomatic = false
                    issue = nil
                    choosingPreset = false
                }
            }
            .task {
                recoverDraft()
                if entry == nil && !pending && draft.amountText.isEmpty { amountFocused = true }
                async let memberRequest: Void = loadMembers()
                async let assetRequest: Void = loadAssetOptions()
                await loadCategories()
                await memberRequest
                await assetRequest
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

    private func conflictNotice(_ conflict: EntryConflict) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            InlineIssue(message: conflict.message)
                .accessibilityIdentifier("entry.conflict")
            if conflict != .deleted {
                Button("입력을 버리고 최신 거래 열기") { openLatestEntry() }
                    .disabled(busy)
                    .accessibilityIdentifier("entry.conflict.open-latest")
            }
            if let issue { InlineIssue(message: issue) }
        }
        .padding()
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.regularMaterial)
    }

    private func handleEntryFailure(_ error: Error) -> Bool {
        if store.handleSessionFailure(error, from: client) { return true }
        guard let failure = error as? HTTPFailure else { return false }
        guard entry != nil else { return false }
        switch failure.status {
        case 404: conflict = .deleted
        case 412: conflict = .changed
        case 428: conflict = .missingRevision
        default: return false
        }
        return true
    }

    private func openLatestEntry() {
        guard let entry, let conflict, conflict != .deleted, !busy else { return }
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                let latest = try await client.entry(id: entry.id)
                guard store.isActive(client) else { return }
                guard latest.revisionETag != nil else {
                    self.conflict = .missingRevision
                    return
                }
                self.entry = latest
                draft = EntryDraft(entry: latest)
                self.conflict = nil
            } catch {
                if !handleEntryFailure(error) { issue = error.localizedDescription }
            }
        }
    }

    private func changeKind(_ kind: TransactionKind) {
        guard kind != draft.kind else { return }
        draft.kind = kind
        if kind.movesFunds {
            draft.category = kind.label
        } else if ["이체", "카드대금", "식비", "급여"].contains(draft.category)
                    || (categoryIsAutomatic && draft.category.isEmpty) {
            draft.category = kind == .income ? "급여" : "식비"
            validateAutomaticCategory()
        }
    }

    private func chooseCategory(_ path: String) {
        draft.category = path
        categoryIsAutomatic = false
    }

    private func validateAutomaticCategory() {
        guard entry == nil, categoryIsAutomatic, !pending, !busy, !linkedRefund,
              !draft.kind.movesFunds, let categories else { return }
        draft.category = LedgerCategoryOption.activeDefault(draft.category, in: categories, for: draft.kind)
    }

    @ViewBuilder private var categoryPicker: some View {
        let options = LedgerCategoryOption.available(categories ?? [], for: draft.kind)
        if !options.isEmpty {
            Menu {
                ForEach(options) { option in
                    Button(option.path) { chooseCategory(option.path) }
                        .accessibilityIdentifier("entry.category." + option.path)
                }
            } label: {
                Label("등록된 분류에서 선택", systemImage: "list.bullet")
                    .frame(minHeight: 44)
            }
            .accessibilityIdentifier("entry.categories")
        }
    }

    @MainActor private func loadCategories() async {
        guard !linkedRefund else { return }
        do {
            let registered = try await client.categories()
            guard store.isActive(client), !Task.isCancelled else { return }
            categories = registered
            validateAutomaticCategory()
        } catch {
            if !Task.isCancelled { _ = store.handleSessionFailure(error, from: client) }
        }
    }

    @ViewBuilder private func accountPicker(_ label: String, id: String, selection: Binding<String>,
                                           excluding otherAccount: String) -> some View {
        let names = assetOptions?.names(for: draft.kind, excluding: otherAccount) ?? []
        if !names.isEmpty {
            Menu {
                ForEach(names, id: \.self) { name in
                    Button(name) { selection.wrappedValue = name }
                }
            } label: {
                Label(label, systemImage: "creditcard")
                    .frame(minHeight: 44)
            }
            .accessibilityIdentifier(id)
        }
    }

    @MainActor private func loadAssetOptions() async {
        guard !linkedRefund else { return }
        do {
            let options = try await client.assetOptions()
            guard store.isActive(client), !Task.isCancelled else { return }
            assetOptions = options
        } catch {
            if !Task.isCancelled { _ = store.handleSessionFailure(error, from: client) }
        }
    }

    private var payerPicker: some View {
        Picker("결제자", selection: Binding(
            get: { draft.payerId },
            set: { draft.selectPayer($0, editing: entry != nil) }
        )) {
            Text(linkedRefund ? "원거래 결제자 (기본)" : "작성자 (기본)").tag(nil as String?)
            ForEach(members) { member in
                Text(member.name).tag(Optional(member.id))
            }
            if let id = draft.payerId, !members.contains(where: { $0.id == id }) {
                Text(entry?.payerName ?? "선택한 결제자").tag(Optional(id))
            }
        }
    }

    @MainActor private func loadMembers() async {
        memberIssue = nil
        do {
            let registered = try await client.members()
            guard store.isActive(client), !Task.isCancelled else { return }
            members = registered
        } catch is CancellationError {
        } catch {
            if !Task.isCancelled && !store.handleSessionFailure(error, from: client) {
                memberIssue = error.localizedDescription
            }
        }
    }

    private func file() throws -> URL {
        try DraftCache.location(server: client.address.url, userId: user.id,
                                householdId: user.ledgerScope == nil ? nil : user.householdId)
    }
    private func clearDraft() throws {
        let url = try file()
        if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
        pendingEntry = .none
    }
    private func recoverDraft() {
        guard entry == nil, store.isActive(client) else { return }
        if user.ledgerScope != nil {
            legacyDraft = try? LedgerJSON.decoder.decode(EntryDraft.self, from: Data(contentsOf:
                DraftCache.location(server: client.address.url, userId: user.id)))
        }
        do {
            let url = try file()
            guard FileManager.default.fileExists(atPath: url.path) else { return }
            draft = try LedgerJSON.decoder.decode(EntryDraft.self, from: Data(contentsOf: url))
            categoryIsAutomatic = false
            pendingEntry = .retryable
        } catch { pendingEntry = .unreadable }
    }

    private func legacyDraftNotice(_ previous: EntryDraft) -> some View {
        Section {
            DisclosureGroup("이전 버전의 대기 입력 보기") {
                Text("기존 거래 목록에서 저장 여부와 사용할 장부를 확인한 뒤 필요한 경우 직접 입력하세요.")
                LabeledContent("날짜", value: LedgerCalendar.day(previous.date))
                LabeledContent("종류", value: previous.kind.label)
                LabeledContent("금액", value: previous.amountText)
                LabeledContent("자산", value: previous.account)
                if !previous.counterAccount.isEmpty { LabeledContent("입금 자산", value: previous.counterAccount) }
                if !previous.category.isEmpty { LabeledContent("분류", value: previous.category) }
                if let merchant = previous.merchant, !merchant.isEmpty { LabeledContent("거래처", value: merchant) }
                if !previous.memo.isEmpty { LabeledContent("메모", value: previous.memo) }
                if !previous.displayTags.isEmpty { LabeledContent("태그", value: previous.displayTags) }
                if previous.originalEntryId != nil { Text("원거래에 연결된 부분 환불") }
            }
            .textSelection(.enabled)
        }
    }

    private func save() {
        guard !busy, conflict == nil, pendingEntry != .unreadable, store.isActive(client) else { return }
        let wasPending = pending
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
                try await client.save(draft, editing: entry)
                guard store.isActive(client) else { return }
                if entry == nil { try clearDraft() }
                dismiss(); onSaved(draft.date)
            } catch {
                if handleEntryFailure(error) { return }
                if entry == nil, let failure = error as? HTTPFailure {
                    let rejected = [400, 422].contains(failure.status)
                        || (!wasPending && [404, 409].contains(failure.status))
                    if rejected {
                        do { try clearDraft() } catch { issue = error.localizedDescription; return }
                    }
                }
                issue = error.localizedDescription
            }
        }
    }
    private func remove() {
        guard let entry, !busy, conflict == nil, store.isActive(client) else { return }
        amountFocused = false
        busy = true; issue = nil
        Task { @MainActor in
            defer { busy = false }
            do {
                try await client.delete(entry: entry)
                guard store.isActive(client) else { return }
                dismiss()
                onSaved(nil)
            }
            catch {
                if !handleEntryFailure(error) { issue = error.localizedDescription }
            }
        }
    }
}
