import SwiftUI

struct LedgerCardStatementsView: View {
    let client: LedgerAPI
    @State private var cutoff: Date
    @State private var reload = UUID()
    @State private var editor: LedgerCardStatementList?
    @State private var showingEditor = false

    init(client: LedgerAPI, cutoff: Date) {
        self.client = client
        _cutoff = State(initialValue: cutoff)
    }

    var body: some View {
        let date = cutoff
        LedgerReadList(client: client, key: LedgerCalendar.day(date), reload: reload,
                       fetch: { try await client.cardStatements(asOf: date) }) {
            Section {
                DatePicker("조회 기준일", selection: $cutoff, in: ...Date(), displayedComponents: .date)
            }
        } rows: { value in
            Section {
                Button {
                    editor = value
                    showingEditor = true
                } label: {
                    Label("카드 청구서 입력", systemImage: "plus")
                }
                .disabled(value.cards.isEmpty)
                .accessibilityIdentifier("card-statements.add")
            } footer: {
                if value.cards.isEmpty { Text("웹 자산 설정에서 신용카드를 등록해 주세요.") }
            }
            Section("저장한 청구서") {
                ForEach(value.statements) { statement in
                    NavigationLink {
                        LedgerCardStatementDetailView(client: client, statement: statement, cutoff: date) { reload = UUID() }
                    } label: {
                        VStack(alignment: .leading, spacing: 5) {
                            Text(statement.card).font(.headline)
                            LabeledContent("청구 마감일", value: statement.statementDate)
                            LedgerMoneyRow(label: "청구 금액", value: Decimal(statement.statementAmountKrw))
                        }
                    }
                }
                if value.statements.isEmpty {
                    Text("이 기준일까지 저장한 카드 청구서가 없어요.").foregroundStyle(.secondary)
                }
            }
        }
        .navigationTitle("카드 청구 대조")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $showingEditor) {
            if let editor {
                LedgerCardStatementEditor(client: client, cutoff: date, cards: editor.cards, existing: editor.statements) { _ in
                    reload = UUID()
                }
            }
        }
    }
}

private struct LedgerCardStatementDetailView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    @State private var statement: LedgerCardStatement
    let cutoff: Date
    let onChanged: () -> Void
    @State private var reload = UUID()
    @State private var editing = false
    @State private var confirmingDelete = false
    @State private var deleting = false
    @State private var issue: String?

    init(client: LedgerAPI, statement: LedgerCardStatement, cutoff: Date, onChanged: @escaping () -> Void) {
        self.client = client
        self.cutoff = cutoff
        self.onChanged = onChanged
        _statement = State(initialValue: statement)
    }

    var body: some View {
        LedgerReadList(client: client, key: LedgerCalendar.day(cutoff), reload: reload,
                       fetch: { try await client.cardStatementDetail(statement, asOf: cutoff) }) {
            Section {
                LabeledContent("청구 마감일", value: statement.statementDate)
                LabeledContent("조회 기준일", value: LedgerCalendar.day(cutoff))
                if let issue { InlineIssue(message: issue) }
            }
        } rows: { detail in
            Section("청구서 대조") {
                LedgerMoneyRow(label: "입력한 청구 금액", value: detail.statementAmountKrw)
                LedgerMoneyRow(label: "마감일의 장부 미납액", value: detail.ledgerAtStatementKrw)
                LedgerMoneyRow(label: "차이 (청구서 − 장부)", value: detail.differenceKrw, accent: detail.differenceKrw != 0,
                               showPositiveSign: true)
                if detail.openingDebtKrw != 0 {
                    LedgerMoneyRow(label: "카드 기초 잔액의 미납 반영", value: detail.openingDebtKrw)
                }
            }
            Section("기준일의 미납·납부") {
                LedgerMoneyRow(label: "이번 청구 남은 금액", value: detail.currentDueKrw, accent: detail.currentDueKrw > 0)
                    .accessibilityIdentifier("card-statements.current-due")
                LedgerMoneyRow(label: "다음 회차 이후 미납액", value: detail.nextDueKrw)
                LedgerMoneyRow(label: "장부 총미납", value: detail.totalUnpaidKrw)
                    .accessibilityIdentifier("card-statements.total-unpaid")
                LedgerMoneyRow(label: "마감 후 납부액", value: detail.paymentsKrw)
                if detail.creditKrw > 0 { LedgerMoneyRow(label: "카드에 남은 초과 입금액", value: detail.creditKrw) }
            }
            movements(detail.entries, cohort: .statement, title: "이번 청구와 납부 근거")
            movements(detail.entries, cohort: .later, title: "다음 회차 거래")
            Section {
                Button("청구 금액 정정") {
                    statement = LedgerCardStatement(card: detail.card, statementDate: detail.statementDate,
                                                    statementAmountKrw: NSDecimalNumber(decimal: detail.statementAmountKrw).intValue)
                    editing = true
                }
                .disabled(deleting)
                Button("청구 대조 기록 취소", role: .destructive) { confirmingDelete = true }
                    .disabled(deleting)
            }
        }
        .navigationTitle(statement.card)
        .navigationBarTitleDisplayMode(.inline)
        .confirmationDialog("청구 대조 기록을 취소할까요?", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("대조 기록 취소", role: .destructive) { Task { await delete() } }
        } message: {
            Text("이 청구서에 입력한 마감일과 금액을 지워요.")
        }
        .sheet(isPresented: $editing) {
            LedgerCardStatementEditor(client: client, cutoff: cutoff, cards: [statement.card], editing: statement) { updated in
                statement = updated
                reload = UUID()
                onChanged()
            }
        }
    }

    private func movements(_ entries: [LedgerCardStatementDetail.Movement],
                           cohort: LedgerCardStatementDetail.Movement.Cohort, title: String) -> some View {
        Section(title) {
            let matching = entries.filter { $0.cohort == cohort }
            if matching.isEmpty { Text("이 범위의 거래가 없어요.").foregroundStyle(.secondary) }
            ForEach(matching) { movement in
                NavigationLink {
                    LedgerCardStatementEntryView(client: client, id: movement.entry.id)
                } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(movement.entry.title).font(.headline)
                        Text(movement.entry.transactionDate + " · " + movement.entry.kind.label)
                            .font(.subheadline).foregroundStyle(.secondary)
                        LedgerMoneyRow(label: "미납액 변동", value: movement.movementKrw, showPositiveSign: true)
                    }
                }
            }
        }
    }

    @MainActor private func delete() async {
        guard !deleting, store.isActive(client) else { return }
        deleting = true
        issue = nil
        defer { deleting = false }
        do {
            try await client.deleteCardStatement(statement)
        } catch {
            guard !store.handleSessionFailure(error, from: client) else { return }
            if (error as? HTTPFailure)?.status != 404 {
                issue = error.localizedDescription
                return
            }
        }
        guard store.isActive(client) else { return }
        onChanged()
        dismiss()
    }
}

private struct LedgerCardStatementEntryView: View {
    let client: LedgerAPI
    let id: String

    var body: some View {
        LedgerReadList(client: client, key: id, fetch: { try await client.entry(id: id) }) {
            EmptyView()
        } rows: { entry in
            LedgerEntryDetailSections(client: client, entry: entry)
        }
        .navigationTitle("장부 거래 보기")
        .navigationBarTitleDisplayMode(.inline)
    }
}

private struct LedgerCardStatementEditor: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let cutoff: Date
    let cards: [String]
    let existing: [LedgerCardStatement]
    let editing: LedgerCardStatement?
    let onSaved: (LedgerCardStatement) -> Void
    @State private var card: String
    @State private var date: Date
    @State private var amount: String
    @State private var saving = false
    @State private var confirmingReplacement = false
    @State private var issue: String?

    init(client: LedgerAPI, cutoff: Date, cards: [String], existing: [LedgerCardStatement] = [],
         editing: LedgerCardStatement? = nil, onSaved: @escaping (LedgerCardStatement) -> Void) {
        self.client = client
        self.cutoff = cutoff
        self.cards = cards
        self.existing = existing
        self.editing = editing
        self.onSaved = onSaved
        _card = State(initialValue: editing?.card ?? cards.first ?? "")
        _date = State(initialValue: editing.flatMap { LedgerCalendar.parseDay($0.statementDate) } ?? cutoff)
        _amount = State(initialValue: editing.map { String($0.statementAmountKrw) } ?? "")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    if let editing {
                        LabeledContent("신용카드", value: editing.card)
                        LabeledContent("청구 마감일", value: editing.statementDate)
                    } else {
                        Picker("신용카드", selection: $card) {
                            ForEach(cards, id: \.self) { Text($0).tag($0) }
                        }
                        DatePicker("청구 마감일", selection: $date, in: ...cutoff, displayedComponents: .date)
                    }
                    TextField("청구 금액 (원)", text: $amount).keyboardType(.numberPad)
                } footer: {
                    Text("카드사가 보낸 청구서의 마감일과 금액을 입력하세요.")
                }
                .disabled(saving)
                if let issue { InlineIssue(message: issue) }
                if saving { ProgressView("청구서를 저장하는 중") }
            }
            .navigationTitle(editing == nil ? "카드 청구서 입력" : "청구 금액 정정")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("닫기") { dismiss() }.disabled(saving) }
                ToolbarItem(placement: .confirmationAction) {
                    Button("저장") { prepareSave() }.disabled(saving || card.isEmpty)
                }
            }
            .confirmationDialog("이 날짜의 청구 금액을 정정할까요?", isPresented: $confirmingReplacement, titleVisibility: .visible) {
                Button("청구 금액 정정") { Task { await save() } }
            }
        }
        .interactiveDismissDisabled(saving)
    }

    private func prepareSave() {
        let day = LedgerCalendar.day(date)
        if editing == nil, existing.contains(where: { $0.card == card && $0.statementDate == day }) {
            confirmingReplacement = true
        } else {
            Task { await save() }
        }
    }

    @MainActor private func save() async {
        guard !saving, store.isActive(client) else { return }
        saving = true
        issue = nil
        defer { saving = false }
        do {
            let value = try LedgerAmount.recordableWon(amount, allowsZero: true)
            let statement = try await client.saveCardStatement(card: card, date: date, amount: value)
            guard store.isActive(client) else { return }
            onSaved(statement)
            dismiss()
        } catch {
            if !store.handleSessionFailure(error, from: client) { issue = error.localizedDescription }
        }
    }
}
