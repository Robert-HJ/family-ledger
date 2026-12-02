import SwiftUI

private struct EntrySelection: Identifiable {
    let entry: LedgerEntry?
    let draft: EntryDraft
    let refundSource: LedgerEntry?
    var id: String { entry?.id ?? "new" }

    init(newOn date: Date) {
        entry = nil
        draft = EntryDraft(date: date)
        refundSource = nil
    }

    init(editing entry: LedgerEntry, refundSource: LedgerEntry?) {
        self.entry = entry
        draft = EntryDraft(entry: entry)
        self.refundSource = refundSource
    }

    init(refunding entry: LedgerEntry) {
        self.entry = nil
        let today = Date()
        let originalDate = LedgerCalendar.parseDay(entry.transactionDate) ?? today
        draft = EntryDraft(refunding: entry, date: max(today, originalDate))
        refundSource = entry
    }
}

private enum LedgerDisplay: String, CaseIterable, Identifiable {
    case daily = "일별"
    case calendar = "달력"
    case category = "분류별"
    var id: Self { self }
}

private enum LedgerDestination: Identifiable {
    case assets, budgets, monthClose, schedules, contributions, family, shopping
    case favorite(LedgerEntry)
    case entryDetail(id: String)

    var id: String {
        switch self {
        case .assets: return "assets"
        case .budgets: return "budgets"
        case .monthClose: return "month-close"
        case .schedules: return "schedules"
        case .contributions: return "contributions"
        case .shopping: return "shopping"
        case .family: return "family"
        case .favorite(let entry): return "favorite-" + entry.id
        case .entryDetail(let id): return "entry-detail-" + id
        }
    }
}

struct LedgerHomeView: View {
    @EnvironmentObject private var store: LedgerStore
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    @Environment(\.scenePhase) private var scenePhase
    let client: LedgerAPI
    let user: LedgerUser
    @State private var period = LedgerPeriod()
    @State private var display = LedgerDisplay.daily
    @State private var loaded: (scope: LedgerMonthLoadScope, snapshot: LedgerMonthSnapshot)?
    @State private var failed: (scope: LedgerMonthLoadScope, message: String)?
    @State private var monthRefresh = LedgerMonthRefresh()
    @State private var editing: EntrySelection?
    @State private var destination: LedgerDestination?
    @StateObject private var shoppingInbox = ShoppingInbox()
    @EnvironmentObject private var shoppingPush: ShoppingPushDelegate
    @State private var filter = ""
    @State private var search = ""
    @State private var selectedCategory: String?
    @State private var selectedChild: String?
    @State private var selectedAccount: String?
    @State private var favoriteSaves = PendingFavoriteSaves()

    private func openShoppingAlert() {
        guard shoppingPush.openedShopping else { return }
        shoppingPush.openedShopping = false
        if user.ledgerScope == .shared { destination = .shopping }
    }

    private var selectedDay: Date? { display == .calendar ? period.selectedDay : nil }
    private var loadScope: LedgerMonthLoadScope { LedgerMonthLoadScope(client: client, user: user, month: period.key) }
    private var activeSnapshot: LedgerMonthSnapshot? { loaded?.scope == loadScope ? loaded?.snapshot : nil }
    private var loadError: String? { failed?.scope == loadScope ? failed?.message : nil }
    private var monthEntries: [LedgerEntry] { activeSnapshot?.entries ?? [] }
    private var monthSummary: LedgerTotals? { activeSnapshot?.summary }
    private var visibleEntries: [LedgerEntry] {
        let date = selectedDay.map(LedgerCalendar.day)
        return monthEntries.filter { entry in
            (date == nil || entry.transactionDate == date) &&
            (filter.isEmpty || entry.kind.rawValue == filter) &&
            entry.matches(search)
        }
    }

    var body: some View {
        let scheduledLoad = monthRefresh.isVisible ? loadScope : nil
        List {
            if user.ledgerScope == .shared, let notice = shoppingInbox.notices.first {
                Button { destination = .shopping } label: {
                    Label("\(notice.authorName)님이 \(notice.listName)에 \(notice.name)을 추가했어요.", systemImage: "cart.badge.plus")
                }
            }
            ledgerHeader
            if let loadError {
                InlineIssue(message: loadError)
                Button("다시 불러오기") { Task { await refresh() } }
            } else if activeSnapshot == nil {
                ProgressView("거래를 불러오는 중")
            } else if display == .category {
                categoryReport
            } else {
                transactionList
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.ledgerPaper)
        .navigationTitle(user.householdName)
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .automatic), prompt: "거래처, 태그, 결제자 등")
        .toolbar {
            ToolbarItem(placement: .navigationBarTrailing) {
                Menu {
                    if user.ledgerScope == .shared {
                        Button { destination = .shopping } label: { Label("가족 장보기", systemImage: "cart") }
                    }
                    Button { destination = .assets } label: {
                        Label("자산", systemImage: "building.columns")
                    }
                    Button { destination = .budgets } label: {
                        Label("월 예산", systemImage: "chart.bar")
                    }
                    Button { destination = .schedules } label: {
                        Label("반복·할부", systemImage: "calendar.badge.clock")
                    }
                    Button { destination = .contributions } label: {
                        Label("공동 분담금", systemImage: "arrow.left.arrow.right")
                    }
                    Button { destination = .family } label: {
                        if user.ledgerScope == .personal {
                            Label("계정", systemImage: "person.crop.circle")
                        } else {
                            Label("가족 및 계정", systemImage: "person.2")
                        }
                    }
                } label: {
                    Image(systemName: "line.3.horizontal").frame(minWidth: 44, minHeight: 44)
                }
                .accessibilityLabel("장부 메뉴")
            }
        }
        .safeAreaInset(edge: .bottom) {
            Button {
                editing = EntrySelection(newOn: period.newEntryDate(usingSelectedDay: display == .calendar))
            } label: {
                Label("거래 입력", systemImage: "plus")
                    .font(.headline)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(.borderedProminent)
            .tint(.ledgerButtonAccent)
            .accessibilityHint(selectedDay.map { LedgerCalendar.dayTitle($0) + " 거래를 입력합니다." } ?? "")
            .accessibilityIdentifier("ledger.add-entry")
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .background(.regularMaterial)
        }
        .onAppear { monthRefresh.setVisible(true) }
        .onDisappear { monthRefresh.setVisible(false) }
        .task(id: scheduledLoad) {
            if let scheduledLoad { await refresh(scheduledLoad) }
        }
        .onChange(of: period.key) { _ in clearCategory() }
        .refreshable { await refresh() }
        .onChange(of: scenePhase) { phase in
            if phase == .active { Task { await refresh() } }
        }
        .task(id: scenePhase) {
            guard user.ledgerScope == .shared, scenePhase == .active else { return }
            await shoppingInbox.register(client, user: user, push: shoppingPush, store: store, requestPermission: false)
            while !Task.isCancelled {
                await shoppingInbox.refresh(client, store: store)
                do { try await Task.sleep(nanoseconds: 5_000_000_000) } catch { return }
            }
        }
        .onReceive(shoppingPush.$token.compactMap { $0 }) { _ in
            guard user.ledgerScope == .shared else { return }
            Task { await shoppingInbox.register(client, user: user, push: shoppingPush, store: store, requestPermission: false) }
        }
        .onChange(of: shoppingPush.openedShopping) { _ in openShoppingAlert() }
        .onAppear { openShoppingAlert() }
        .sheet(item: $editing) { selection in
            EntryEditor(client: client, user: user, entry: selection.entry, draft: selection.draft,
                        refundSource: selection.refundSource) { savedDate in
                let previous = period.key
                if let savedDate {
                    period.recordSave(on: savedDate, selectingDay: display == .calendar)
                }
                if previous == period.key { Task { await refresh() } }
            }
        }
        .sheet(item: $destination) { destination in
            switch destination {
            case .shopping:
                ShoppingView(client: client, user: user, inbox: shoppingInbox)
            case .assets:
                LedgerAssetsView(client: client)
            case .budgets:
                LedgerBudgetsView(client: client, month: period.month)
            case .monthClose:
                LedgerMonthCloseView(client: client, user: user, month: period.month) {
                    Task { await refresh() }
                }
            case .schedules:
                LedgerSchedulesView(client: client, user: user) { Task { await refresh() } }
            case .contributions:
                LedgerContributionsView(client: client, user: user, month: period.month) { Task { await refresh() } }
            case .family:
                FamilyView(client: client, user: user)
            case .entryDetail(let id):
                LedgerEntryDetails(client: client, entryID: id, scope: loadScope, loaded: $loaded)
            case .favorite(let entry):
                let scope = user.sessionScope(server: client.address.url)
                let suggestedName = favoriteSaves.pendingName(for: entry, scope: scope)
                    ?? String(entry.title.unicodeScalars.prefix(40))
                LedgerSavePresetView(client: client, scope: user.ledgerScope, name: suggestedName) { name in
                    _ = try await favoriteSaves.save(entry: entry, name: name, scope: scope, submit: client.savePreset)
                }
            }
        }
    }

    private var ledgerHeader: some View {
        Section {
            VStack(alignment: .leading, spacing: 10) {
                if let scope = user.ledgerScope {
                    if user.sharedAvailable == false {
                        Label(scope.title, systemImage: "person")
                            .font(.headline)
                            .frame(minHeight: 44)
                    } else {
                        ledgerSelector(scope)
                    }
                }
                monthSelector
                Picker("장부 보기", selection: $display) {
                    ForEach(LedgerDisplay.allCases) { value in Text(value.rawValue).tag(value) }
                }
                .pickerStyle(.segmented)
                .controlSize(.large)
                .frame(minHeight: 44)
                .accessibilityIdentifier("ledger.display")
                monthTotals
                Button { destination = .monthClose } label: {
                    Label("월말 점검", systemImage: "checklist")
                        .frame(minHeight: 44)
                }
                .buttonStyle(.borderless)
                .accessibilityIdentifier("ledger.month-close.open")
                if display == .calendar {
                    Divider()
                    LedgerMonthCalendar(
                        month: period.month,
                        dayTotals: activeSnapshot?.dayTotals,
                        selection: selectedDay,
                        select: { period.select($0) }
                    )
                    if let selectedDay, let totals = activeSnapshot?.dayTotals[LedgerCalendar.day(selectedDay)] {
                        daySummary(totals)
                    }
                }
                if display != .category {
                    Divider()
                    listControls
                }
            }
            .padding(.vertical, 4)
            .listRowSeparator(.hidden)
            .listRowBackground(Color.ledgerPaper)
        }
    }

    private func ledgerSelector(_ current: LedgerScope) -> some View {
        Menu {
            ForEach(LedgerScope.allCases) { scope in
                Button {
                    Task { await store.switchLedger(to: scope, from: client) }
                } label: {
                    if scope == current {
                        Label(scope.title, systemImage: "checkmark")
                    } else {
                        Text(scope.title)
                    }
                }
                .accessibilityIdentifier("ledger.scope." + scope.rawValue)
            }
        } label: {
            HStack {
                Image(systemName: current == .personal ? "person" : "person.2")
                Text(current.title).font(.headline)
                Image(systemName: "chevron.up.chevron.down").font(.caption)
            }
            .frame(minHeight: 44)
        }
        .accessibilityLabel("장부 선택")
        .accessibilityValue(current.title)
        .accessibilityIdentifier("ledger.scope")
    }

    private var monthSelector: some View {
        HStack {
            monthButton("이전 달", icon: "chevron.left", offset: -1)
            Text(LedgerCalendar.title(period.month))
                .font(.title3.weight(.semibold))
                .frame(maxWidth: .infinity)
                .multilineTextAlignment(.center)
                .accessibilityAddTraits(.isHeader)
            monthButton("다음 달", icon: "chevron.right", offset: 1)
        }
    }

    private func monthButton(_ label: String, icon: String, offset: Int) -> some View {
        Button { period.shiftMonth(by: offset) } label: {
            Image(systemName: icon)
                .font(.body.weight(.semibold))
                .foregroundStyle(Color.ledgerAccent)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
    }

    private var monthTotals: some View {
        totalsView(monthSummary, idPrefix: "ledger.summary")
            .accessibilityElement(children: .contain)
            .accessibilityLabel("월 합계")
    }

    private func daySummary(_ totals: LedgerTotals) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("이날 합계")
                .font(.subheadline.weight(.semibold))
                .accessibilityAddTraits(.isHeader)
            totalsView(totals, idPrefix: "ledger.day-summary")
        }
        .accessibilityElement(children: .contain)
    }

    private func totalsView(_ totals: LedgerTotals?, idPrefix: String) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 16) {
                total("수입", id: idPrefix + ".income", value: totals?.incomeKrw, color: .ledgerIncome, measureUnconstrained: true)
                total("순지출", id: idPrefix + ".net-expense", value: totals?.netExpenseKrw, color: .ledgerAccent, measureUnconstrained: true)
                total("이체", id: idPrefix + ".transfers", value: totals?.transfersKrw, color: .primary, measureUnconstrained: true)
                Spacer(minLength: 0)
            }
            VStack(alignment: .leading, spacing: 8) {
                total("수입", id: idPrefix + ".income", value: totals?.incomeKrw, color: .ledgerIncome)
                total("순지출", id: idPrefix + ".net-expense", value: totals?.netExpenseKrw, color: .ledgerAccent)
                total("이체", id: idPrefix + ".transfers", value: totals?.transfersKrw, color: .primary)
            }
        }
    }

    private func total(_ label: String, id: String, value: Decimal?, color: Color, measureUnconstrained: Bool = false) -> some View {
        let amount = value.map(LedgerAmount.won) ?? "—"
        return VStack(alignment: .leading, spacing: 3) {
            Text(label).font(.caption).foregroundStyle(.secondary)
            Text(amount)
                .font(.subheadline.weight(.semibold))
                .monospacedDigit()
                .foregroundStyle(color)
                .lineLimit(measureUnconstrained ? 1 : nil)
        }
        .fixedSize(horizontal: measureUnconstrained, vertical: true)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(amount)
        .accessibilityIdentifier(id)
    }

    private var listControls: some View {
        HStack {
            if selectedDay != nil {
                Button { period.select(nil) } label: {
                    Label("월 전체", systemImage: "calendar")
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.borderless)
                .accessibilityHint("선택한 날짜를 해제하고 한 달 거래를 봅니다.")
            } else {
                Text("거래 내역").font(.subheadline.weight(.semibold))
            }
            Spacer(minLength: 8)
            Menu {
                Picker("유형", selection: $filter) {
                    Text("전체 유형").tag("")
                    ForEach(TransactionKind.allCases) { Text($0.label).tag($0.rawValue) }
                }
            } label: {
                Label(TransactionKind(rawValue: filter)?.label ?? "전체 유형",
                      systemImage: "line.3.horizontal.decrease.circle")
                    .font(.subheadline)
                    .frame(minWidth: 44, minHeight: 44)
                    .contentShape(Rectangle())
            }
            .accessibilityHint("거래 유형을 선택합니다.")
        }
    }

    @ViewBuilder private var transactionList: some View {
        if let selectedDay {
            daySection(day: LedgerCalendar.day(selectedDay), entries: visibleEntries)
        } else {
            monthTransactionList(visibleEntries, empty: emptyMessage(forDay: false))
        }
    }

    @ViewBuilder private func monthTransactionList(_ entries: [LedgerEntry], empty: String) -> some View {
        if entries.isEmpty {
            Text(empty).foregroundStyle(.secondary)
        } else {
            let groups = Dictionary(grouping: entries, by: \.transactionDate)
            ForEach(groups.keys.sorted(by: >), id: \.self) { day in
                daySection(day: day, entries: groups[day] ?? [])
            }
        }
    }

    @ViewBuilder private var categoryReport: some View {
        let categories = LedgerExpenseCategory.grouped(monthEntries)
        if let category = categories.first(where: { $0.id == selectedCategory }) {
            let selection = category.selection(account: selectedAccount, child: selectedChild, query: search)
            Section {
                categoryControls(category, subtotal: selection.netExpenseKrw)
            }
            monthTransactionList(selection.entries, empty: "조건에 맞는 지출이나 환불이 없어요.")
        } else {
            let searching = !search.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            let results = searching ? LedgerExpenseCategory.grouped(monthEntries, query: search) : categories
            Section("분류별 순지출") {
                if results.isEmpty {
                    Text(searching ? "조건에 맞는 지출이나 환불이 없어요." : "이번 달에 지출이나 환불이 없어요.")
                        .foregroundStyle(.secondary)
                }
                ForEach(results) { category in
                    Button {
                        selectedCategory = category.id
                        selectedChild = nil
                        selectedAccount = nil
                    } label: {
                        LabeledContent {
                            Text(LedgerAmount.won(category.netExpenseKrw)).monospacedDigit()
                        } label: {
                            Label(category.title, systemImage: "chevron.right")
                        }
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(category.title)
                    .accessibilityValue(LedgerAmount.won(category.netExpenseKrw))
                    .accessibilityIdentifier("ledger.category." + category.id)
                }
            }
        }
    }

    private func categoryControls(_ category: LedgerExpenseCategory, subtotal: Decimal) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Button { clearCategory() } label: {
                Label("모든 분류", systemImage: "chevron.left")
                    .frame(minHeight: 44)
            }
            .buttonStyle(.borderless)
            Text(category.title).font(.headline).accessibilityAddTraits(.isHeader)
            let detailPaths = category.detailPaths
            if !detailPaths.isEmpty {
                Menu {
                    Button("분류 전체") { selectedChild = nil }
                    ForEach(detailPaths, id: \.self) { path in
                        Button(categoryDetailTitle(path, parent: category.id)) { selectedChild = path }
                    }
                } label: {
                    Label(selectedChild.map { categoryDetailTitle($0, parent: category.id) } ?? "분류 전체",
                          systemImage: "folder")
                        .frame(minHeight: 44)
                }
                .accessibilityHint("대분류에 직접 기록한 내역이나 소분류를 선택합니다.")
                .accessibilityIdentifier("ledger.category.child")
            }
            Menu {
                Button("전체 결제수단") { selectedAccount = nil }
                ForEach(category.accounts, id: \.self) { account in
                    Button(account.isEmpty ? "결제수단 없음" : account) { selectedAccount = account }
                }
            } label: {
                Label(selectedAccount.map { $0.isEmpty ? "결제수단 없음" : $0 } ?? "전체 결제수단",
                      systemImage: "line.3.horizontal.decrease.circle")
                    .frame(minHeight: 44)
            }
            .accessibilityHint("결제수단을 선택합니다.")
            .accessibilityIdentifier("ledger.category.account")
            total("선택 내역 순지출", id: "ledger.category.subtotal", value: subtotal, color: .ledgerAccent)
        }
    }

    private func categoryDetailTitle(_ path: String, parent: String) -> String {
        path == parent ? "대분류에 직접 기록" : path
    }

    private func reconcileCategorySelection(with entries: [LedgerEntry]) {
        guard let selectedCategory else { return }
        guard let category = LedgerExpenseCategory.grouped(entries).first(where: { $0.id == selectedCategory }) else {
            clearCategory()
            return
        }
        if let selectedChild, !category.detailPaths.contains(selectedChild) { self.selectedChild = nil }
        if let selectedAccount, !category.accounts.contains(selectedAccount) { self.selectedAccount = nil }
    }

    private func clearCategory() {
        selectedCategory = nil
        selectedChild = nil
        selectedAccount = nil
    }

    private func emptyMessage(forDay: Bool) -> String {
        if !search.isEmpty || !filter.isEmpty { return "조건에 맞는 거래가 없어요." }
        return forDay ? "이 날짜에 거래가 없어요." : "이번 달에 거래가 없어요."
    }

    private func daySection(day: String, entries: [LedgerEntry]) -> some View {
        Section {
            if entries.isEmpty { Text(emptyMessage(forDay: true)).foregroundStyle(.secondary) }
            ForEach(entries) { entry in
                transactionRow(entry)
            }
        } header: {
            HStack(spacing: 10) {
                Text(LedgerCalendar.parseDay(day).map(LedgerCalendar.dayTitle) ?? day)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .textCase(nil)
                    .accessibilityAddTraits(.isHeader)
                Rectangle()
                    .fill(Color.secondary.opacity(0.24))
                    .frame(height: 1)
                    .accessibilityHidden(true)
            }
            .padding(.vertical, 5)
        }
    }

    private func transactionRow(_ entry: LedgerEntry) -> some View {
        let canSaveFavorite = entry.kind != .refund && !entry.account.isEmpty
        return HStack(spacing: 4) {
            if entry.authorId == user.id {
                Button {
                    let source = store.isActive(client) ? activeSnapshot?.originalExpense(for: entry) : nil
                    editing = EntrySelection(editing: entry, refundSource: source)
                } label: {
                    row(entry)
                }
                .buttonStyle(.plain)
                .accessibilityHint("거래를 수정합니다.")
            } else {
                Button {
                    destination = .entryDetail(id: entry.id)
                } label: {
                    HStack(spacing: 8) {
                        row(entry)
                        Image(systemName: "chevron.right")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                            .accessibilityHidden(true)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityHint("거래 내역을 확인합니다.")
                .accessibilityIdentifier("ledger.entry.detail")
            }

            if canSaveFavorite || entry.kind == .expense {
                Menu {
                    if canSaveFavorite {
                        Button { destination = .favorite(entry) } label: {
                            Label("자주 쓰는 거래로 저장", systemImage: "star")
                        }
                        .accessibilityIdentifier("ledger.favorite.from-entry")
                    }
                    if entry.kind == .expense {
                        Button {
                            editing = EntrySelection(refunding: entry)
                        } label: {
                            Label("부분 환불 입력", systemImage: "arrow.uturn.backward")
                        }
                    }
                } label: {
                    Image(systemName: "ellipsis")
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .accessibilityLabel("거래 옵션 " + entry.title)
            } else {
                Color.clear.frame(width: 44, height: 1).accessibilityHidden(true)
            }
        }
    }

    private func row(_ entry: LedgerEntry) -> some View {
        let memo = entry.memo ?? ""
        let category = (display == .category ? entry.reportCategory : nil) ?? entry.category
        let title = memo.isEmpty && (entry.merchant ?? "").isEmpty && !category.isEmpty ? category : entry.title
        var labels = [entry.kind.label]
        if !category.isEmpty && category != title && category != entry.kind.label {
            labels.append(category)
        }
        if !memo.isEmpty && memo != title { labels.append(memo) }
        if entry.kind.movesFunds, let destination = entry.counterAccount, !destination.isEmpty {
            labels.append("\(entry.account) → \(destination)")
        } else {
            labels.append(entry.account)
        }
        let payer = entry.payerName ?? entry.authorName
        labels.append(entry.payerId == nil || entry.payerId == entry.authorId
            ? "결제·작성 " + entry.authorName : "결제 " + payer + " · 작성 " + entry.authorName)
        labels.append(contentsOf: (entry.tags ?? []).map { "#" + $0 })

        return VStack(alignment: .leading, spacing: 0) {
            if dynamicTypeSize.isAccessibilitySize {
                transactionDetails(title: title, labels: labels)
                transactionAmount(entry).frame(maxWidth: .infinity, alignment: .trailing)
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    transactionDetails(title: title, labels: labels)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    transactionAmount(entry)
                }
            }
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private func transactionDetails(title: String, labels: [String]) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title.isEmpty ? labels[0] : title).font(.body.weight(.medium))
            Text(labels.joined(separator: " · ")).font(.caption).foregroundStyle(.secondary)
        }
        .fixedSize(horizontal: false, vertical: true)
    }

    private func transactionAmount(_ entry: LedgerEntry) -> some View {
        Text(LedgerAmount.transaction(entry.amountKrw, kind: entry.kind))
            .font(.body.weight(.semibold))
            .monospacedDigit()
            .foregroundStyle(amountColor(for: entry.kind))
            .lineLimit(1)
            .minimumScaleFactor(dynamicTypeSize.isAccessibilitySize ? 0.6 : 0.8)
    }

    private func amountColor(for kind: TransactionKind) -> Color {
        switch kind {
        case .income: return .ledgerIncome
        case .expense: return .ledgerAccent
        case .refund, .transfer, .cardPayment: return .primary
        }
    }

    @MainActor private func refresh() async {
        await refresh(loadScope)
    }

    @MainActor private var storeLoadScope: LedgerMonthLoadScope? {
        guard let client = store.client, let user = store.user, store.isActive(client) else { return nil }
        return LedgerMonthLoadScope(client: client, user: user, month: period.key)
    }

    @MainActor private func refresh(_ scope: LedgerMonthLoadScope) async {
        guard !Task.isCancelled, let request = monthRefresh.begin(scope, ifCurrent: storeLoadScope) else { return }
        failed = nil
        do {
            let result = try await client.monthSnapshot(month: scope.month)
            guard !Task.isCancelled, monthRefresh.accepts(request, current: storeLoadScope) else { return }
            reconcileCategorySelection(with: result.entries)
            loaded = (scope, result)
        } catch {
            guard !Task.isCancelled, monthRefresh.accepts(request, current: storeLoadScope) else { return }
            if !store.handleSessionFailure(error, from: client) { failed = (scope, error.localizedDescription) }
        }
    }
}

private struct LedgerEntryDetails: View {
    @Environment(\.dismiss) private var dismiss
    let client: LedgerAPI
    let entryID: String
    let scope: LedgerMonthLoadScope
    @Binding var loaded: (scope: LedgerMonthLoadScope, snapshot: LedgerMonthSnapshot)?

    private var entry: LedgerEntry? {
        guard let loaded, loaded.scope == scope else { return nil }
        return loaded.snapshot.entries.first { $0.id == entryID }
    }

    var body: some View {
        NavigationStack {
            Form {
                if let entry {
                    LedgerEntryDetailSections(client: client, entry: entry)
                } else {
                    Text("이 달에 표시되지 않는 거래예요.")
                }
            }
            .navigationTitle("거래 보기")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("닫기") { dismiss() }
                }
            }
        }
    }
}

struct LedgerEntryDetailSections: View {
    let client: LedgerAPI
    let entry: LedgerEntry

    var body: some View {
        Section {
            detail("금액", value: LedgerAmount.transaction(entry.amountKrw, kind: entry.kind))
            detail("거래 유형", value: entry.kind.label)
            detail("날짜", value: entry.transactionDate)
            detail("기록 시각", value: entry.recordedAtTitle ?? "알 수 없음")
        }
        Section {
            detail("작성자", value: entry.authorName)
            detail("결제자", value: entry.payerName ?? entry.authorName)
            detail(entry.kind.movesFunds ? "출금 자산" : "결제수단·자산", value: entry.account)
            if entry.kind.movesFunds, let account = entry.counterAccount, !account.isEmpty {
                detail("입금 자산", value: account)
            }
            if !entry.category.isEmpty {
                detail("분류", value: entry.category)
            }
        }
        if entry.kind == .refund, entry.originalEntryId != nil {
            LedgerRefundOriginSection(client: client, refund: entry)
        }
        Section {
            if let merchant = entry.merchant, !merchant.isEmpty {
                detail("거래처", value: merchant)
            }
            if let memo = entry.memo, !memo.isEmpty {
                detail("메모", value: memo)
            }
            if let tags = entry.tags, !tags.isEmpty {
                detail("태그", value: tags.map { "#" + $0 }.joined(separator: " "))
            }
        }
    }

    private func detail(_ title: String, value: String) -> some View {
        LabeledContent {
            Text(value).fixedSize(horizontal: false, vertical: true)
        } label: {
            Text(title)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(title))
        .accessibilityValue(Text(value))
    }
}

struct LedgerRefundOriginSection: View {
    let client: LedgerAPI
    let refund: LedgerEntry
    @State private var showingOriginal = false

    var body: some View {
        Section("원거래") {
            Button {
                showingOriginal = true
            } label: {
                Label("원거래 보기", systemImage: "arrow.up.right")
                    .frame(minHeight: 44)
            }
            .accessibilityIdentifier("entry.refund-origin.open")
        }
        .sheet(isPresented: $showingOriginal) {
            LedgerRefundOriginView(client: client, refund: refund)
                .id(refund.originalEntryId)
        }
    }
}

private struct LedgerRefundOriginView: View {
    @Environment(\.dismiss) private var dismiss
    @EnvironmentObject private var store: LedgerStore
    let client: LedgerAPI
    let refund: LedgerEntry
    @State private var original: LedgerEntry?
    @State private var failed = false
    @State private var attempt = UUID()

    var body: some View {
        NavigationStack {
            Form {
                if !store.isActive(client) {
                    InlineIssue(message: "현재 장부에서 원거래를 확인할 수 없어요.")
                } else if let original {
                    Section {
                        LabeledContent("날짜", value: original.transactionDate)
                        if let merchant = original.merchant, !merchant.isEmpty {
                            LabeledContent("거래처", value: merchant)
                        } else {
                            LabeledContent("거래", value: original.title)
                        }
                        LabeledContent("금액", value: LedgerAmount.transaction(original.amountKrw, kind: original.kind))
                    }
                } else if failed {
                    Section {
                        InlineIssue(message: "원거래를 불러오지 못했어요.")
                        Button("다시 불러오기") {
                            failed = false
                            attempt = UUID()
                        }
                    }
                } else {
                    ProgressView("원거래를 불러오는 중")
                }
            }
            .navigationTitle("원거래 보기")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("닫기") { dismiss() }
                        .accessibilityIdentifier("entry.refund-origin.close")
                }
            }
        }
        .task(id: attempt) { await loadOriginal() }
    }

    @MainActor private func loadOriginal() async {
        guard !Task.isCancelled, store.isActive(client) else { return }
        original = nil
        do {
            let source = try await client.originalExpense(for: refund)
            guard !Task.isCancelled, store.isActive(client) else { return }
            original = source
        } catch {
            guard !Task.isCancelled, store.isActive(client) else { return }
            if !store.handleSessionFailure(error, from: client) { failed = true }
        }
    }
}

private struct LedgerMonthCalendar: View {
    let month: Date
    let dayTotals: [String: LedgerTotals]?
    let selection: Date?
    let select: (Date) -> Void
    private let weekdays = ["일", "월", "화", "수", "목", "금", "토"]

    var body: some View {
        let weeks = LedgerCalendar.weeks(in: month)
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                ForEach(weekdays, id: \.self) { weekday in
                    Text(weekday)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity)
                }
            }
            .padding(.vertical, 5)
            .accessibilityHidden(true)
            ForEach(weeks.indices, id: \.self) { row in
                HStack(spacing: 0) {
                    ForEach(weeks[row].indices, id: \.self) { column in
                        if let day = weeks[row][column] {
                            dayButton(day)
                        } else {
                            Color.clear
                                .frame(maxWidth: .infinity, minHeight: 44)
                                .accessibilityHidden(true)
                        }
                    }
                }
            }
        }
    }

    private func dayButton(_ date: Date) -> some View {
        let day = LedgerCalendar.day(date)
        let selected = selection.map(LedgerCalendar.day) == day
        let today = LedgerCalendar.day(Date()) == day
        let totals = dayTotals?[day]
        return Button { select(date) } label: {
            VStack(spacing: 3) {
                Text(LedgerCalendar.calendar.component(.day, from: date).formatted())
                    .font(.subheadline.weight(selected || today ? .semibold : .regular))
                    .lineLimit(1)
                    .minimumScaleFactor(0.65)
                Circle().fill(totals != nil ? (selected ? Color.white : .ledgerAccent) : .clear)
                    .frame(width: 4, height: 4)
            }
            .foregroundStyle(selected ? Color.white : .primary)
            .frame(maxWidth: .infinity, minHeight: 44)
            .background {
                if selected {
                    RoundedRectangle(cornerRadius: 8).fill(Color.ledgerButtonAccent)
                } else if today {
                    RoundedRectangle(cornerRadius: 8).strokeBorder(Color.ledgerAccent, lineWidth: 1)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(LedgerCalendar.dayTitle(date) + (today ? ", 오늘" : ""))
        .accessibilityValue(accessibilityValue(for: totals))
        .accessibilityIdentifier("ledger.calendar." + day)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func accessibilityValue(for totals: LedgerTotals?) -> String {
        guard let totals else { return dayTotals == nil ? "거래 내역 미확인" : "거래 없음" }
        return "\(totals.transactionCount)건, 수입 \(LedgerAmount.won(totals.incomeKrw)), "
            + "순지출 \(LedgerAmount.won(totals.netExpenseKrw)), 이체 \(LedgerAmount.won(totals.transfersKrw))"
    }
}
