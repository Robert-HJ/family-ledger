import SwiftUI

struct LedgerMonthCloseView: View {
    private enum Destination: Hashable {
        case uncategorized
        case card(String)
        case budget(String)
        case entry(String)
    }

    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let user: LedgerUser
    let month: Date
    let onEntryChanged: () -> Void
    @State private var cutoff: Date
    @State private var response: (cutoff: String, result: Result<LedgerMonthClose, Error>)?
    @State private var requestID = UUID()
    @State private var editing: LedgerEntry?

    init(client: LedgerAPI, user: LedgerUser, month: Date, onEntryChanged: @escaping () -> Void) {
        self.client = client
        self.user = user
        self.month = month
        self.onEntryChanged = onEntryChanged
        let today = LedgerCalendar.calendar.startOfDay(for: Date())
        _cutoff = State(initialValue: min(today, LedgerCalendar.monthEnd(month)))
    }

    private var cutoffKey: String { LedgerCalendar.day(cutoff) }

    private var report: LedgerMonthClose? {
        guard let response, response.cutoff == cutoffKey else { return nil }
        return try? response.result.get()
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text(LedgerCalendar.title(month)).font(.headline)
                    if let report {
                        LedgerMoneyRow(label: "월 순지출", value: report.summary.netExpenseKrw)
                    }
                } header: {
                    Text(user.ledgerScope?.title ?? user.householdName)
                }
                if let report {
                    uncategorizedSection(report)
                }
                cardSection(report)
                if let report {
                    budgetSection(report)
                } else if let response, response.cutoff == cutoffKey, case .failure(let error) = response.result {
                    Section {
                        InlineIssue(message: error.localizedDescription)
                        Button("다시 불러오기") { Task { await refresh() } }
                    }
                } else {
                    ProgressView("월말 점검을 불러오는 중")
                }
            }
            .scrollContentBackground(.hidden)
            .background(Color.ledgerPaper)
            .navigationTitle("월말 점검")
            .navigationBarTitleDisplayMode(.inline)
            .navigationDestination(for: Destination.self, destination: destination)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("닫기") { dismiss() }
                }
            }
            .refreshable { await refresh() }
        }
        .environment(\.calendar, LedgerCalendar.calendar)
        .environment(\.timeZone, LedgerCalendar.calendar.timeZone)
        .task(id: cutoffKey) { await refresh() }
        .onChange(of: scenePhase) { phase in
            if phase == .active { Task { await refresh() } }
        }
        .sheet(item: $editing) { entry in
            let source = store.isActive(client) ? report?.month.originalExpense(for: entry) : nil
            EntryEditor(client: client, user: user, entry: entry, draft: EntryDraft(entry: entry), refundSource: source) { _ in
                onEntryChanged()
                Task { await refresh() }
            }
        }
    }

    private func uncategorizedSection(_ report: LedgerMonthClose) -> some View {
        Section("미분류 지출·환불") {
            let selection = report.uncategorized
            if selection.entries.isEmpty {
                Text("미분류 거래가 없어요.").foregroundStyle(.secondary)
            } else {
                NavigationLink(value: Destination.uncategorized) {
                    LedgerMoneyRow(label: "\(selection.entries.count)건 · 순지출", value: selection.netExpenseKrw)
                }
                .accessibilityIdentifier("ledger.month-close.uncategorized")
            }
        }
    }

    private func cardSection(_ report: LedgerMonthClose?) -> some View {
        Section {
            NavigationLink {
                LedgerCardStatementsView(client: client, cutoff: min(cutoff, Date()))
            } label: {
                Label("카드 청구 대조", systemImage: "creditcard")
            }
            .accessibilityIdentifier("ledger.month-close.card-statements")
            DatePicker("기준일", selection: $cutoff, in: ...LedgerCalendar.monthEnd(month), displayedComponents: .date)
                .frame(minHeight: 44)
                .accessibilityIdentifier("ledger.month-close.cutoff")
            if let report {
                if report.cards.isEmpty {
                    Text("이 기준일까지 확인할 신용카드가 없어요.").foregroundStyle(.secondary)
                }
                ForEach(report.cards) { card in
                    NavigationLink(value: Destination.card(card.name)) {
                        VStack(alignment: .leading, spacing: 5) {
                            Text(card.name).font(.headline)
                            if let unpaid = card.unpaidKrw {
                                LedgerMoneyRow(label: "미납액", value: unpaid, accent: unpaid > 0)
                            }
                        }
                    }
                    .accessibilityIdentifier("ledger.month-close.card." + card.name)
                }
            }
        } header: {
            Text("카드 미납액")
        } footer: {
            Text("기준일까지의 카드 잔액으로, 기초 잔액과 이전 달 거래도 반영돼요.")
        }
    }

    private func budgetSection(_ report: LedgerMonthClose) -> some View {
        Section("월 예산") {
            if report.budgets.isEmpty {
                Text("이 달에 설정한 예산이 없어요.").foregroundStyle(.secondary)
            }
            ForEach(report.budgets) { budget in
                NavigationLink(value: Destination.budget(budget.id)) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(budget.category.isEmpty ? "장부 전체" : budget.category).font(.headline)
                        LedgerMoneyRow(label: "한도", value: Decimal(budget.amountKrw))
                        let spending = report.budgetSpending(for: budget).netExpenseKrw
                        LedgerMoneyRow(label: "사용액", value: spending)
                        let remaining = Decimal(budget.amountKrw) - spending
                        LedgerMoneyRow(label: remaining < 0 ? "초과 금액" : "남은 금액",
                                       value: remaining < 0 ? -remaining : remaining, accent: remaining < 0)
                    }
                }
                .accessibilityIdentifier("ledger.month-close.budget." + budget.category)
            }
        }
    }

    @ViewBuilder private func destination(_ route: Destination) -> some View {
        switch route {
        case .uncategorized:
            entriesView(title: "미분류 지출·환불", entries: report?.uncategorized.entries ?? [])
        case .card(let name):
            let timing = cutoffKey < LedgerCalendar.month(month) + "-01"
                ? "기준일 \(cutoffKey)은 선택한 달이 시작되기 전이에요."
                : "기준일 \(cutoffKey)까지 이 달에 기록된 카드 거래입니다."
            entriesView(title: name, entries: report?.cardEntries(named: name) ?? [],
                        note: timing + " 미납액에는 기초 잔액과 이전 달 거래도 반영돼요.")
        case .budget(let id):
            let budget = report?.budgets.first { $0.id == id }
            let title = budget.flatMap { $0.category.isEmpty ? nil : $0.category } ?? "장부 전체"
            entriesView(title: title, entries: budget.flatMap { report?.budgetSpending(for: $0).entries } ?? [])
        case .entry(let id):
            let entry = report?.month.entries.first { $0.id == id }
            Form {
                if let entry {
                    LedgerEntryDetailSections(client: client, entry: entry)
                } else {
                    Text("이 달에 표시되지 않는 거래예요.")
                }
            }
            .navigationTitle("거래 보기")
            .toolbar {
                if let entry, entry.authorId == user.id {
                    ToolbarItem(placement: .primaryAction) {
                        Button("수정") { editing = entry }
                    }
                }
            }
        }
    }

    private func entriesView(title: String, entries: [LedgerEntry], note: String? = nil) -> some View {
        List {
            if let note {
                Text(note).font(.subheadline).foregroundStyle(.secondary)
            }
            if entries.isEmpty {
                Text("표시할 거래가 없어요.").foregroundStyle(.secondary)
            }
            ForEach(entries) { entry in
                NavigationLink(value: Destination.entry(entry.id)) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(entry.title).font(.headline)
                        let account = entry.counterAccount.flatMap { $0.isEmpty ? nil : $0 }
                            .map { "\(entry.account) → \($0)" } ?? entry.account
                        Text("\(entry.transactionDate) · \(entry.kind.label) · \(account)")
                            .font(.caption).foregroundStyle(.secondary)
                        Text(LedgerAmount.transaction(entry.amountKrw, kind: entry.kind))
                            .monospacedDigit()
                    }
                    .frame(minHeight: 44)
                    .accessibilityElement(children: .combine)
                }
                .accessibilityIdentifier("ledger.month-close.entry." + entry.id)
            }
        }
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
    }

    @MainActor private func refresh() async {
        guard !Task.isCancelled, store.isActive(client) else { return }
        let request = UUID()
        let date = cutoff
        let key = LedgerCalendar.day(date)
        requestID = request
        do {
            let result = try await client.monthClose(month: LedgerCalendar.month(month), cutoff: date)
            guard !Task.isCancelled, store.isActive(client), request == requestID, key == cutoffKey else { return }
            response = (key, .success(result))
        } catch {
            guard !Task.isCancelled, request == requestID, key == cutoffKey else { return }
            if !store.handleSessionFailure(error, from: client) { response = (key, .failure(error)) }
        }
    }
}
