import SwiftUI

struct LedgerReadList<Value, Header: View, Rows: View>: View {
    @EnvironmentObject private var store: LedgerStore
    @Environment(\.scenePhase) private var scenePhase
    let client: LedgerAPI
    let key: String
    let reload: UUID?
    let fetch: () async throws -> Value
    let header: () -> Header
    let rows: (Value) -> Rows
    @State private var response: (key: String, result: Result<Value, Error>)?
    @State private var requestID = UUID()

    init(client: LedgerAPI, key: String, reload: UUID? = nil, fetch: @escaping () async throws -> Value,
         @ViewBuilder header: @escaping () -> Header, @ViewBuilder rows: @escaping (Value) -> Rows) {
        self.client = client
        self.key = key
        self.reload = reload
        self.fetch = fetch
        self.header = header
        self.rows = rows
    }

    var body: some View {
        List {
            header()
            if let response, response.key == key {
                switch response.result {
                case .success(let value):
                    rows(value)
                case .failure(let error):
                    Section {
                        InlineIssue(message: error.localizedDescription)
                        Button("다시 불러오기") { Task { await refresh() } }
                    }
                }
            } else {
                ProgressView("불러오는 중")
            }
        }
        .scrollContentBackground(.hidden)
        .background(Color.ledgerPaper)
        .task(id: [key, reload?.uuidString ?? ""]) { await refresh() }
        .refreshable { await refresh() }
        .onChange(of: scenePhase) { phase in
            if phase == .active { Task { await refresh() } }
        }
    }

    @MainActor private func refresh() async {
        guard store.isActive(client) else { return }
        let request = UUID()
        requestID = request
        do {
            let value = try await fetch()
            guard request == requestID, store.isActive(client), !Task.isCancelled else { return }
            response = (key, .success(value))
        } catch {
            guard request == requestID, !Task.isCancelled else { return }
            guard !store.handleSessionFailure(error, from: client) else { return }
            response = (key, .failure(error))
        }
    }
}

struct LedgerAssetsView: View {
    @Environment(\.dismiss) private var dismiss
    let client: LedgerAPI
    @State private var cutoff = Date()

    var body: some View {
        NavigationStack {
            let date = cutoff
            LedgerReadList(client: client, key: LedgerCalendar.day(date), fetch: { try await client.assets(asOf: date) }) {
                Section {
                    NavigationLink {
                        LedgerAssetReconciliationView(client: client, cutoff: cutoff)
                    } label: {
                        Label("계좌 잔액 대조", systemImage: "equal.circle")
                    }
                    .accessibilityIdentifier("assets.reconciliation")
                    NavigationLink {
                        LedgerCardStatementsView(client: client, cutoff: min(cutoff, Date()))
                    } label: {
                        Label("카드 청구 대조", systemImage: "creditcard")
                    }
                }
                Section("기준일") {
                    DatePicker("기준일", selection: $cutoff, displayedComponents: .date)
                        .labelsHidden()
                        .accessibilityLabel("기준일")
                        .frame(minHeight: 44)
                }
            } rows: { snapshot in
                if snapshot.assets.isEmpty {
                    Text("이 기준일까지 기록된 자산이 없어요.").foregroundStyle(.secondary)
                }
                ForEach(snapshot.assets) { asset in
                    VStack(alignment: .leading, spacing: 7) {
                        Text(asset.name).font(.headline)
                        if let bank = asset.linkedBankAccount {
                            Text("체크카드 · 연결 계좌 \(bank)").font(.subheadline).foregroundStyle(.secondary)
                            if asset.balanceKrw != 0 {
                                LedgerMoneyRow(label: "연결 전 거래 잔액", value: asset.balanceKrw)
                            }
                        } else {
                            if let kind = asset.kind {
                                Text(kind.title).font(.subheadline).foregroundStyle(.secondary)
                            }
                            LedgerMoneyRow(label: "잔액", value: asset.balanceKrw)
                        }
                        if let unpaid = asset.unpaidKrw {
                            LedgerMoneyRow(label: "미납액", value: unpaid, accent: unpaid > 0)
                        }
                    }
                    .padding(.vertical, 4)
                    .accessibilityElement(children: .combine)
                }
            }
            .navigationTitle("자산")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } }
            }
        }
    }
}

private struct LedgerAssetReconciliationView: View {
    let client: LedgerAPI
    @State private var cutoff: Date
    @State private var selected = ""
    @State private var observed = ""

    init(client: LedgerAPI, cutoff: Date) {
        self.client = client
        _cutoff = State(initialValue: cutoff)
    }

    var body: some View {
        let date = cutoff
        LedgerReadList(client: client, key: LedgerCalendar.day(date), fetch: { try await client.assets(asOf: date) }) {
            Section {
                DatePicker("기준일", selection: $cutoff, displayedComponents: .date)
            }
        } rows: { snapshot in
            let accounts = snapshot.reconcilableAssets
            let account = accounts.first(where: { $0.name == selected })?.name ?? accounts.first?.name ?? ""
            if let bank = snapshot.reconciliationAccount(for: account) {
                Section {
                    Picker("대조할 계좌", selection: Binding(get: { account }, set: {
                        selected = $0
                        observed = ""
                    })) {
                        ForEach(accounts) { asset in Text(asset.name).tag(asset.name) }
                    }
                    if bank.name != account {
                        LabeledContent("체크카드 연결 계좌", value: bank.name)
                    }
                    LedgerMoneyRow(label: "장부 잔액", value: bank.balanceKrw)
                    TextField("실제 잔액 (원)", text: $observed)
                        .keyboardType(.numbersAndPunctuation)
                        .accessibilityIdentifier("assets.reconciliation.observed")
                } footer: {
                    Text("기준일에 통장이나 현금에서 확인한 실제 잔액을 입력하세요.")
                }
                if !observed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    comparison(snapshot, account: account)
                }
            } else {
                Text("이 기준일에 대조할 은행·저축·현금 계좌가 없어요.").foregroundStyle(.secondary)
            }
            Section {
                Link("웹에서 엑셀 이관 열기", destination: client.address.webToolsURL)
            } footer: {
                Text("웹에서 같은 장부를 선택한 뒤 엑셀을 이관하세요.")
            }
        }
        .navigationTitle("계좌 잔액 대조")
        .navigationBarTitleDisplayMode(.inline)
        .onChange(of: LedgerCalendar.day(cutoff)) { _ in observed = "" }
    }

    @ViewBuilder private func comparison(_ snapshot: AssetSnapshot, account: String) -> some View {
        if let result = try? snapshot.reconcile(account: account, observed: observed) {
            Section("대조 결과") {
                LedgerMoneyRow(label: "실제 잔액", value: result.observedBalance)
                LedgerMoneyRow(label: "차이 (실제 − 장부)", value: result.difference, accent: result.difference != 0,
                               showPositiveSign: true)
                    .accessibilityIdentifier("assets.reconciliation.difference")
                Label(result.difference == 0 ? "잔액 일치" : "잔액 차이 있음",
                      systemImage: result.difference == 0 ? "checkmark.circle" : "exclamationmark.circle")
            }
        } else {
            InlineIssue(message: "원 단위 정수 금액을 입력해 주세요.")
        }
    }
}

struct LedgerBudgetsView: View {
    @Environment(\.dismiss) private var dismiss
    let client: LedgerAPI
    let month: Date

    var body: some View {
        NavigationStack {
            let key = LedgerCalendar.month(month)
            LedgerReadList(client: client, key: key, fetch: { try await client.budgets(month: key) }) {
                Text(LedgerCalendar.title(month))
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
            } rows: { budgets in
                if budgets.isEmpty {
                    Text("이 달에 설정한 예산이 없어요.").foregroundStyle(.secondary)
                }
                ForEach(budgets) { budget in
                    VStack(alignment: .leading, spacing: 7) {
                        Text(budget.title).font(.headline)
                        LedgerMoneyRow(label: "한도", value: Decimal(budget.amountKrw))
                        LedgerMoneyRow(label: "사용액", value: budget.spentKrw)
                        LedgerMoneyRow(label: "남은 금액", value: budget.remainingKrw, accent: budget.remainingKrw < 0)
                    }
                    .padding(.vertical, 4)
                    .accessibilityElement(children: .combine)
                }
            }
            .navigationTitle("월 예산")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } }
            }
        }
    }
}

struct LedgerSchedulesView: View {
    @Environment(\.dismiss) private var dismiss
    let client: LedgerAPI
    let user: LedgerUser
    let onPosted: () -> Void
    @State private var refreshKey = UUID()
    @State private var confirmation: SchedulePostConfirmation?
    @State private var result: SchedulePostResult?

    var body: some View {
        NavigationStack {
            LedgerReadList(client: client, key: refreshKey.uuidString, fetch: client.schedules) {
                if let result {
                    Section {
                        if result.postedCount == 0 {
                            Text("확인한 범위는 이미 장부에 저장됐어요.")
                        } else {
                            Text("장부에 \(result.postedCount)건 저장했어요")
                                .font(.headline)
                            Text("저장 금액 \(LedgerAmount.won(exact: result.amountKrwExact))")
                        }
                        if result.remainingDue > 0 {
                            Text("날짜가 지난 미저장 거래 \(result.remainingDue)건")
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text((user.ledgerScope ?? .shared).title).font(.headline)
                    Text("장부에 기록한 거래만 해당 거래일의 월 합계에 들어가요. 일정 추가와 관리는 웹에서 할 수 있어요.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
            } rows: { schedules in
                if schedules.isEmpty {
                    Text("설정된 반복·할부 일정이 없어요.").foregroundStyle(.secondary)
                }
                ForEach(schedules) { schedule in
                    Section {
                        scheduleDetails(schedule)
                        if let prepared = schedule.confirmation(for: user.id) {
                            Button("저장 범위 확인") { confirmation = prepared }
                                .frame(minHeight: 44)
                                .accessibilityIdentifier("schedule.preview." + schedule.id)
                        } else if schedule.dueCount > 0, schedule.authorId != user.id {
                            Text("작성자가 장부에 저장할 수 있어요.")
                                .font(.footnote).foregroundStyle(.secondary)
                        } else if schedule.dueCount > 0 {
                            Text("웹에서 장부에 저장할 수 있어요.")
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .navigationTitle("반복·할부")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("닫기") { dismiss() } }
            }
            .sheet(item: $confirmation) { prepared in
                LedgerScheduleConfirmationView(client: client, confirmation: prepared) { posted in
                    confirmation = nil
                    result = posted
                    refreshKey = UUID()
                    onPosted()
                }
            }
        }
    }

    private func scheduleDetails(_ schedule: LedgerSchedule) -> some View {
        let account = schedule.counterAccount.isEmpty
            ? schedule.account : schedule.account + " → " + schedule.counterAccount
        let details = [schedule.mode.title, schedule.kind.label, schedule.category, account]
            .filter { !$0.isEmpty }.joined(separator: " · ")
        let configuredAmount = LedgerAmount.won(schedule.amountKrw)
        return VStack(alignment: .leading, spacing: 6) {
            Text(schedule.name).font(.headline)
            Text(details).font(.subheadline).foregroundStyle(.secondary)
            Text(schedule.mode == .installment ? "할부 총액 \(configuredAmount)" : "매월 \(configuredAmount)")
            if let date = schedule.nextDate, let amount = schedule.nextAmountKrw {
                Text("다음 기록일 \(date) · \(LedgerAmount.won(amount))").fontWeight(.semibold)
            } else if !schedule.active {
                Text("일정 완료").fontWeight(.semibold)
            }
            if schedule.dueCount > 0 {
                Text("기록 대기 \(schedule.dueCount)회").foregroundStyle(.secondary)
            }
            if let count = schedule.count {
                Text("장부에 저장됨 \(schedule.savedCount)회 / 전체 \(count)회")
            } else {
                Text("장부에 저장됨 \(schedule.savedCount)회")
            }
            if let latest = schedule.postedHistory?.latest {
                Text("최근 기록 \(latest.transactionDate) · \(LedgerAmount.won(latest.amountKrw))")
                if latest.scheduledDate != latest.transactionDate {
                    Text("예정일 \(latest.scheduledDate)").foregroundStyle(.secondary)
                }
            }
            if schedule.deletedCount > 0 {
                Text("장부에서 삭제됨 \(schedule.deletedCount)회").foregroundStyle(.secondary)
            }
        }
        .padding(.vertical, 4)
        .accessibilityElement(children: .combine)
    }
}

private struct LedgerScheduleConfirmationView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let confirmation: SchedulePostConfirmation
    let onPosted: (SchedulePostResult) -> Void
    @State private var saving = false
    @State private var issue: String?
    @State private var uncertain = false

    var body: some View {
        NavigationStack {
            List {
                Section("장부에 저장할 거래") {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(confirmation.name).font(.headline)
                        Text("예정 \(confirmation.preview.count)건 · \(confirmation.preview.amountTitle)")
                        Text(confirmation.preview.dateRange)
                    }
                    .accessibilityElement(children: .combine)
                }
                if let issue { InlineIssue(message: issue) }
                if saving { ProgressView("저장 중") }
            }
            .navigationTitle("저장 범위 확인")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("취소") { dismiss() }.disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(uncertain ? "같은 범위 다시 저장" : "장부에 저장") { Task { await post() } }
                        .disabled(saving)
                        .accessibilityIdentifier("schedule.confirm")
                }
            }
        }
        .interactiveDismissDisabled(saving)
    }

    @MainActor private func post() async {
        guard !saving, store.isActive(client) else { return }
        saving = true
        issue = nil
        defer { saving = false }
        do {
            let result = try await client.postSchedule(confirmation)
            guard store.isActive(client) else { return }
            onPosted(result)
        } catch {
            guard !store.handleSessionFailure(error, from: client) else { return }
            if let failure = error as? HTTPFailure, (400..<500).contains(failure.status) {
                issue = failure.localizedDescription
            } else {
                uncertain = true
                issue = "저장 결과를 확인하지 못했어요. 다시 저장을 누르면 지금 보이는 범위만 요청해요."
            }
        }
    }
}

struct LedgerSavePresetView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let scope: LedgerScope?
    let submit: (String) async throws -> Void
    @State private var name: String
    @State private var busy = false
    @State private var issue: String?
    @State private var saved = false

    private var trimmedName: String { name.trimmingCharacters(in: .whitespacesAndNewlines) }

    init(client: LedgerAPI, scope: LedgerScope?, name: String, submit: @escaping (String) async throws -> Void) {
        self.client = client
        self.scope = scope
        self.submit = submit
        _name = State(initialValue: name)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("이름", text: $name)
                        .disabled(busy)
                        .accessibilityIdentifier("favorite.name")
                } footer: {
                    Text(scope == .personal ? "개인 장부에서 불러와 사용할 수 있어요." : "같은 가구의 가족이 불러와 사용할 수 있어요.")
                }
                if let issue { InlineIssue(message: issue) }
            }
            .navigationTitle("자주 쓰는 거래로 저장")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("닫기") { dismiss() }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    if busy {
                        ProgressView()
                    } else {
                        Button("저장") { Task { await save() } }
                            .disabled(trimmedName.isEmpty)
                            .accessibilityIdentifier("favorite.save")
                    }
                }
            }
            .alert("자주 쓰는 거래에 저장했어요.", isPresented: $saved) {
                Button("확인") { dismiss() }
            }
            .interactiveDismissDisabled(busy)
        }
    }

    @MainActor private func save() async {
        let preparedName = trimmedName
        guard !busy, !preparedName.isEmpty, store.isActive(client) else { return }
        guard preparedName.unicodeScalars.count <= 40 else {
            issue = "이름은 40자 이내로 입력해 주세요."
            return
        }
        issue = nil
        busy = true
        defer { busy = false }
        do {
            try await submit(preparedName)
            guard store.isActive(client) else { return }
            saved = true
        } catch {
            if !store.handleSessionFailure(error, from: client) { issue = error.localizedDescription }
        }
    }
}

struct LedgerPresetPicker: View {
    let client: LedgerAPI
    let select: (EntryPreset) -> Void
    @State private var search = ""

    var body: some View {
        LedgerReadList(client: client, key: "presets", fetch: { try await client.presets() }) {
            EmptyView()
        } rows: { presets in
            let filtered = presets.filter { preset in
                search.isEmpty || [preset.name, preset.category, preset.account, preset.counterAccount, preset.merchant ?? ""]
                    .contains { $0.localizedCaseInsensitiveContains(search) }
            }
            if filtered.isEmpty {
                Text(presets.isEmpty ? "저장된 자주 쓰는 거래가 없어요." : "검색 결과가 없어요.")
                    .foregroundStyle(.secondary)
            }
            ForEach(filtered) { preset in
                Button {
                    select(preset)
                } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(preset.name).font(.headline)
                        Text(details(for: preset)).font(.subheadline).foregroundStyle(.secondary)
                        Text(LedgerAmount.won(preset.amountKrw)).monospacedDigit()
                    }
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .padding(.vertical, 3)
                    .contentShape(Rectangle())
                    .accessibilityElement(children: .combine)
                }
                .buttonStyle(.plain)
                .accessibilityHint("이 거래의 내용을 입력 양식에 채웁니다.")
                .accessibilityIdentifier("entry.preset." + preset.name)
            }
        }
        .navigationTitle("자주 쓰는 거래")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $search, prompt: "이름, 분류, 자산")
    }

    private func details(for preset: EntryPreset) -> String {
        let asset = preset.counterAccount.isEmpty ? preset.account : preset.account + " → " + preset.counterAccount
        return [preset.kind.label, preset.category, asset].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

struct LedgerMoneyRow: View {
    let label: String
    let value: Decimal
    var accent = false
    var showPositiveSign = false

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline) {
                title.fixedSize()
                Spacer(minLength: 12)
                amount.fixedSize()
            }
            VStack(alignment: .leading, spacing: 3) {
                title
                amount.lineLimit(1).minimumScaleFactor(0.65)
            }
        }
    }

    private var title: some View { Text(label).font(.subheadline).foregroundStyle(.secondary) }
    private var amount: some View {
        Text((showPositiveSign && value > 0 ? "+" : "") + LedgerAmount.won(value))
            .font(.body.weight(.medium))
            .monospacedDigit()
            .foregroundStyle(accent ? Color.ledgerAccent : .primary)
    }
}
