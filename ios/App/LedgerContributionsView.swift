import SwiftUI

struct LedgerContributionsView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let user: LedgerUser
    let onChanged: () -> Void
    @State private var month: Date
    @State private var reload = UUID()
    @State private var editor: ContributionEditorRoute?
    @State private var pending: ContributionAttempt?
    @State private var cacheReady = false
    @State private var cacheIssue: String?

    private struct Listing {
        let records: [LedgerContribution]
        let options: ContributionOptions?
        let optionsIssue: String?
    }

    private var canWrite: Bool { user.ledgerScope == .personal && user.sharedAvailable != false }

    init(client: LedgerAPI, user: LedgerUser, month: Date, onChanged: @escaping () -> Void) {
        self.client = client
        self.user = user
        self.onChanged = onChanged
        _month = State(initialValue: month)
    }

    var body: some View {
        NavigationStack {
            let monthKey = LedgerCalendar.month(month)
            LedgerReadList(client: client, key: monthKey + reload.uuidString, fetch: { try await listing(monthKey) }) {
                Section {
                    HStack {
                        monthButton("이전 달", systemImage: "chevron.left", offset: -1)
                        Spacer()
                        Text(LedgerCalendar.title(month)).font(.headline)
                        Spacer()
                        monthButton("다음 달", systemImage: "chevron.right", offset: 1)
                    }
                } header: {
                    Text(user.ledgerScope?.title ?? user.householdName)
                }
                if let pending {
                    Section {
                        if canWrite {
                            Button("대기 중인 분담금 확인") { editor = .review(pending, pending: true) }
                        } else {
                            Text("공동 장부에 다시 참여하면 대기 중인 요청을 확인할 수 있어요.").foregroundStyle(.secondary)
                        }
                    }
                }
                if let cacheIssue {
                    Section {
                        InlineIssue(message: cacheIssue)
                        Button("대기 요청 다시 확인") { readPending() }
                    }
                }
            } rows: { listing in
                if let issue = listing.optionsIssue { InlineIssue(message: issue) }
                if let options = listing.options {
                    Section {
                        Button { editor = .new(options) } label: {
                            Label("분담금 기록", systemImage: "plus")
                        }
                        .disabled(!cacheReady || pending != nil || options.personalAccounts.isEmpty || options.sharedAccounts.isEmpty)
                        .accessibilityIdentifier("contributions.add")
                    } header: {
                        Text(options.sharedHouseholdName)
                    } footer: {
                        if options.personalAccounts.isEmpty || options.sharedAccounts.isEmpty {
                            Text("웹의 자산 설정에서 개인 통장과 공동 통장을 등록해 주세요.")
                        }
                    }
                } else if user.ledgerScope == .shared {
                    Text("개인 장부에서 공동 분담금을 기록할 수 있어요.").foregroundStyle(.secondary)
                }
                Section("분담금 내역") {
                    if listing.records.isEmpty {
                        Text("이 달에 기록된 분담금이 없어요.").foregroundStyle(.secondary)
                    }
                    ForEach(listing.records) { record in
                        recordRow(record, options: listing.options)
                    }
                }
            }
            .navigationTitle("공동 분담금")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } } }
        }
        .task { if user.ledgerScope == .personal { readPending() } }
        .sheet(item: $editor) { route in
            LedgerContributionEditor(client: client, route: route, month: month, persist: persist) { result in
                complete(result)
            }
        }
    }

    private func monthButton(_ title: String, systemImage: String, offset: Int) -> some View {
        Button { month = LedgerCalendar.shift(month, months: offset) } label: {
            Image(systemName: systemImage).frame(width: 44, height: 44)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
    }

    private func recordRow(_ record: LedgerContribution, options: ContributionOptions?) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(record.transactionDate).font(.subheadline).foregroundStyle(.secondary)
            LedgerMoneyRow(label: record.sharedAccount, value: Decimal(record.amountKrw))
            if user.ledgerScope == .personal, let personal = record.personalAccount {
                LabeledContent("개인 출금 통장", value: personal)
            }
            if cacheReady, pending == nil, let options, options.sharedHouseholdId == record.sharedHouseholdId {
                Menu("분담금 관리") {
                    Button("정정") { editor = .edit(record, options) }
                        .disabled(options.personalAccounts.isEmpty || options.sharedAccounts.isEmpty)
                    Button("기록 취소", role: .destructive) {
                        do { editor = .review(try ContributionAttempt.cancel(record, householdName: options.sharedHouseholdName), pending: false) }
                        catch { cacheIssue = error.localizedDescription }
                    }
                }
            }
        }
        .padding(.vertical, 4)
    }

    private func listing(_ month: String) async throws -> Listing {
        let records = try await client.contributions(month: month)
        guard canWrite else { return Listing(records: records, options: nil, optionsIssue: nil) }
        do {
            return Listing(records: records, options: try await client.contributionOptions(), optionsIssue: nil)
        } catch let failure as HTTPFailure where failure.status == 403 && !failure.ledgerContextChanged {
            return Listing(records: records, options: nil, optionsIssue: failure.localizedDescription)
        }
    }

    private func cacheFile() throws -> URL {
        try DraftCache.location(server: client.address.url, userId: user.id, householdId: user.householdId,
                                directoryName: "PendingContributions")
    }

    @MainActor private func readPending() {
        guard store.isActive(client) else { return }
        do {
            let file = try cacheFile()
            do {
                pending = try LedgerJSON.decoder.decode(ContributionAttempt.self, from: Data(contentsOf: file))
            } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
                pending = nil
            }
            cacheIssue = nil
            cacheReady = true
        } catch {
            cacheIssue = "이 기기에 저장된 분담금 요청을 읽을 수 없어요."
            cacheReady = false
        }
    }

    @MainActor private func persist(_ attempt: ContributionAttempt) throws {
        guard cacheReady, pending == nil, store.isActive(client) else {
            throw LedgerMessage("대기 중인 분담금 요청을 먼저 확인해 주세요.")
        }
        try LedgerJSON.encoder.encode(attempt).write(to: cacheFile(), options: [.atomic, .completeFileProtection])
        pending = attempt
    }

    @MainActor private func complete(_ result: LedgerContribution?) {
        guard store.isActive(client) else { return }
        do {
            try FileManager.default.removeItem(at: cacheFile())
            pending = nil
        } catch let error as CocoaError where error.code == .fileNoSuchFile {
            pending = nil
        } catch {
            readPending()
            cacheIssue = "이 기기의 대기 요청을 정리하지 못했어요. 다시 확인해 주세요."
        }
        if let result, let date = LedgerCalendar.parseDay(result.transactionDate) { month = date }
        reload = UUID()
        onChanged()
    }
}

private enum ContributionEditorRoute: Identifiable {
    case new(ContributionOptions)
    case edit(LedgerContribution, ContributionOptions)
    case review(ContributionAttempt, pending: Bool)

    var id: String {
        switch self {
        case .new: return "new"
        case .edit(let record, _): return record.id
        case .review(let attempt, _): return attempt.id
        }
    }
}

private struct LedgerContributionEditor: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let persist: (ContributionAttempt) throws -> Void
    let finish: (LedgerContribution?) -> Void
    let options: ContributionOptions?
    let record: LedgerContribution?
    @State private var draft: ContributionDraft
    @State private var review: ContributionAttempt?
    @State private var requestPersisted: Bool
    @State private var saving = false
    @State private var rejected = false
    @State private var issue: String?

    init(client: LedgerAPI, route: ContributionEditorRoute, month: Date,
         persist: @escaping (ContributionAttempt) throws -> Void, finish: @escaping (LedgerContribution?) -> Void) {
        self.client = client
        self.persist = persist
        self.finish = finish
        let initialDate = LedgerPeriod(now: month).newEntryDate(usingSelectedDay: false)
        switch route {
        case .new(let options):
            self.options = options
            record = nil
            _draft = State(initialValue: ContributionDraft(date: initialDate, amount: "", personalAccount: options.personalAccounts.first ?? "",
                                                            sharedAccount: options.sharedAccounts.first ?? ""))
            _review = State(initialValue: nil)
            _requestPersisted = State(initialValue: false)
        case .edit(let record, let options):
            self.options = options
            self.record = record
            let personalAccount = options.personalAccounts.first { $0 == record.personalAccount } ?? ""
            let sharedAccount = options.sharedAccounts.first { $0 == record.sharedAccount } ?? ""
            _draft = State(initialValue: ContributionDraft(date: LedgerCalendar.parseDay(record.transactionDate) ?? initialDate,
                                                            amount: String(record.amountKrw), personalAccount: personalAccount,
                                                            sharedAccount: sharedAccount))
            _review = State(initialValue: nil)
            _requestPersisted = State(initialValue: false)
        case .review(let attempt, let pending):
            options = nil
            record = nil
            _draft = State(initialValue: ContributionDraft(date: initialDate, amount: "", personalAccount: "", sharedAccount: ""))
            _review = State(initialValue: attempt)
            _requestPersisted = State(initialValue: pending)
        }
    }

    var body: some View {
        NavigationStack {
            Form {
                if let review { reviewSection(review) }
                else if let options { inputSection(options) }
                if let issue { InlineIssue(message: issue) }
            }
            .navigationTitle(review != nil ? "분담금 확인" : "공동 분담금 기록")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("닫기") { dismiss() }.disabled(saving)
                }
            }
        }
        .interactiveDismissDisabled(saving)
    }

    private func inputSection(_ options: ContributionOptions) -> some View {
        Section {
            DatePicker("거래일", selection: $draft.date, displayedComponents: .date)
            TextField("금액 (원)", text: $draft.amount).keyboardType(.numberPad)
            Picker("출금할 개인 통장", selection: $draft.personalAccount) {
                if draft.personalAccount.isEmpty { Text("선택").tag("") }
                ForEach(options.personalAccounts, id: \.self) { Text($0).tag($0) }
            }
            Picker("입금할 공동 통장", selection: $draft.sharedAccount) {
                if draft.sharedAccount.isEmpty { Text("선택").tag("") }
                ForEach(options.sharedAccounts, id: \.self) { Text($0).tag($0) }
            }
            Button("공동에 보일 내용 확인") {
                do {
                    review = try draft.review(householdID: options.sharedHouseholdId,
                                              householdName: options.sharedHouseholdName, editing: record)
                    issue = nil
                } catch { issue = error.localizedDescription }
            }
        }
    }

    @ViewBuilder private func reviewSection(_ attempt: ContributionAttempt) -> some View {
        Section("공동 장부에 표시") {
            if let name = attempt.sharedHouseholdName { LabeledContent("공동 장부", value: name) }
            LabeledContent("항목", value: "공동 분담금")
            LabeledContent("거래일", value: attempt.values.transactionDate)
            LedgerMoneyRow(label: "금액", value: Decimal(attempt.values.amountKrw))
            LabeledContent("공동 입금 통장", value: attempt.values.sharedAccount)
        }
        Section("개인 장부에서만 확인") {
            LabeledContent("개인 출금 통장", value: attempt.values.personalAccount)
        }
        Section {
            if saving {
                ProgressView("처리하는 중")
            } else if !rejected {
                if requestPersisted {
                    Button("같은 요청으로 다시 확인") { Task { await submit(attempt) } }
                } else if attempt.isCancellation {
                    Button("분담금 기록 취소", role: .destructive) { Task { await submit(attempt) } }
                } else {
                    Button(attempt.entryId == nil ? "분담금 저장" : "정정 저장") { Task { await submit(attempt) } }
                    Button("입력으로 돌아가기") { review = nil }
                }
            }
        } footer: {
            if attempt.isCancellation { Text("취소하면 두 장부의 분담금 기록이 함께 취소돼요.") }
            else { Text("분담금은 두 장부의 잔액에 반영돼요.") }
        }
    }

    @MainActor private func submit(_ attempt: ContributionAttempt) async {
        guard !saving, !rejected, store.isActive(client) else { return }
        saving = true
        issue = nil
        defer { saving = false }
        let isRetry = requestPersisted
        if !isRetry {
            do {
                try persist(attempt)
                requestPersisted = true
            } catch {
                issue = "이 기기에 분담금 요청을 저장할 수 없어요. 다시 시도해 주세요."
                return
            }
        }
        do {
            let result = try await client.submitContribution(attempt)
            guard store.isActive(client) else { return }
            finish(result)
            dismiss()
        } catch {
            if !isRetry, let failure = error as? HTTPFailure,
               failure.status == 401 || failure.ledgerContextChanged {
                // The server refused the first send before writing. Ask for a new review after session recovery.
                finish(nil)
            }
            guard !store.handleSessionFailure(error, from: client) else { return }
            if let failure = error as? HTTPFailure, [400, 403, 404, 409, 422].contains(failure.status) {
                finish(nil)
                rejected = true
                issue = failure.localizedDescription
            } else {
                issue = "처리 결과를 확인하지 못했어요. 같은 요청으로 다시 확인해 주세요."
            }
        }
    }
}
