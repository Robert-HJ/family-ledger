import SwiftUI

private struct EntrySelection: Identifiable {
    let entry: LedgerEntry?
    let draft: EntryDraft
    var id: String { entry?.id ?? "new" }

    init(newOn date: Date) {
        entry = nil
        draft = EntryDraft(date: date)
    }

    init(editing entry: LedgerEntry) {
        self.entry = entry
        draft = EntryDraft(entry: entry)
    }
}

private enum LedgerDisplay: String, CaseIterable, Identifiable {
    case daily = "일별"
    case calendar = "달력"
    var id: Self { self }
}

struct LedgerHomeView: View {
    @EnvironmentObject private var store: LedgerStore
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    let client: LedgerAPI
    let user: LedgerUser
    @State private var period = LedgerPeriod()
    @State private var display = LedgerDisplay.daily
    @State private var entries: [LedgerEntry] = []
    @State private var summary: MonthSummary?
    @State private var loadError: String?
    @State private var loadedMonth = ""
    @State private var requestID = UUID()
    @State private var editing: EntrySelection?
    @State private var familyOpen = false
    @State private var filter = ""
    @State private var search = ""

    private var selectedDay: Date? { display == .calendar ? period.selectedDay : nil }
    private var monthEntries: [LedgerEntry] { loadedMonth == period.key ? entries : [] }
    private var monthSummary: MonthSummary? { loadedMonth == period.key ? summary : nil }
    private var visibleGroups: [String: [LedgerEntry]] {
        let date = selectedDay.map(LedgerCalendar.day)
        let filtered = monthEntries.filter { entry in
            (date == nil || entry.transactionDate == date) &&
            (filter.isEmpty || entry.kind.rawValue == filter) &&
            (search.isEmpty || [entry.kind.label, entry.category, entry.memo ?? "", entry.account,
                               entry.counterAccount ?? "", entry.authorName]
                .contains { $0.localizedCaseInsensitiveContains(search) })
        }
        return Dictionary(grouping: filtered, by: \.transactionDate)
    }

    var body: some View {
        List {
            ledgerHeader
            if let loadError {
                InlineIssue(message: loadError)
                Button("다시 불러오기") { Task { await refresh() } }
            } else if loadedMonth != period.key {
                ProgressView("거래를 불러오는 중")
            } else {
                transactionList
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
        .background(Color.ledgerPaper)
        .navigationTitle(user.householdName)
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .automatic), prompt: "분류, 메모, 자산, 작성자")
        .toolbar {
            ToolbarItem(placement: .navigationBarTrailing) {
                Button { familyOpen = true } label: {
                    Image(systemName: "person.2").frame(minWidth: 44, minHeight: 44)
                }.accessibilityLabel("가족 및 계정")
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
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .background(.regularMaterial)
        }
        .task(id: period.key) { await refresh() }
        .refreshable { await refresh() }
        .sheet(item: $editing) { selection in
            EntryEditor(client: client, user: user, entry: selection.entry, draft: selection.draft) { savedDate in
                let previous = period.key
                if let savedDate {
                    period.recordSave(on: savedDate, selectingDay: display == .calendar)
                }
                if previous == period.key { Task { await refresh() } }
            }
        }
        .sheet(isPresented: $familyOpen) { FamilyView(client: client, user: user) }
    }

    private var ledgerHeader: some View {
        Section {
            VStack(alignment: .leading, spacing: 10) {
                monthSelector
                Picker("장부 보기", selection: $display) {
                    ForEach(LedgerDisplay.allCases) { value in Text(value.rawValue).tag(value) }
                }
                .pickerStyle(.segmented)
                .controlSize(.large)
                .frame(minHeight: 44)
                monthTotals
                if display == .calendar {
                    Divider()
                    LedgerMonthCalendar(
                        month: period.month,
                        counts: Dictionary(grouping: monthEntries, by: \.transactionDate).mapValues { $0.count },
                        selection: selectedDay,
                        select: { period.select($0) }
                    )
                }
                Divider()
                listControls
            }
            .padding(.vertical, 4)
            .listRowSeparator(.hidden)
            .listRowBackground(Color.ledgerPaper)
        }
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
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 16) {
                total("수입", value: monthSummary?.incomeKrw, color: .ledgerIncome, measureUnconstrained: true)
                total("순지출", value: monthSummary?.netExpenseKrw, color: .ledgerAccent, measureUnconstrained: true)
                total("이체", value: monthSummary?.transfersKrw, color: .primary, measureUnconstrained: true)
                Spacer(minLength: 0)
            }
            VStack(alignment: .leading, spacing: 8) {
                total("수입", value: monthSummary?.incomeKrw, color: .ledgerIncome)
                total("순지출", value: monthSummary?.netExpenseKrw, color: .ledgerAccent)
                total("이체", value: monthSummary?.transfersKrw, color: .primary)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("월 합계")
    }

    private func total(_ label: String, value: Int?, color: Color, measureUnconstrained: Bool = false) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label).font(.caption).foregroundStyle(.secondary)
            Text(value.map(LedgerAmount.won) ?? "—")
                .font(.subheadline.weight(.semibold))
                .monospacedDigit()
                .foregroundStyle(color)
                .lineLimit(1)
                .minimumScaleFactor(0.6)
        }
        .fixedSize(horizontal: measureUnconstrained, vertical: false)
        .accessibilityElement(children: .combine)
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
        let groups = visibleGroups
        if let selectedDay {
            let key = LedgerCalendar.day(selectedDay)
            daySection(day: key, entries: groups[key] ?? [])
        } else if groups.isEmpty {
            Text(emptyMessage(forDay: false)).foregroundStyle(.secondary)
        } else {
            ForEach(groups.keys.sorted(by: >), id: \.self) { day in
                daySection(day: day, entries: groups[day] ?? [])
            }
        }
    }

    private func emptyMessage(forDay: Bool) -> String {
        if !search.isEmpty || !filter.isEmpty { return "조건에 맞는 거래가 없어요." }
        return forDay ? "이 날짜에 거래가 없어요." : "이번 달에 거래가 없어요."
    }

    private func daySection(day: String, entries: [LedgerEntry]) -> some View {
        Section {
            if entries.isEmpty { Text(emptyMessage(forDay: true)).foregroundStyle(.secondary) }
            ForEach(entries) { entry in
                if entry.authorId == user.id {
                    Button {
                        editing = EntrySelection(editing: entry)
                    } label: {
                        row(entry)
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("거래를 수정합니다.")
                } else {
                    row(entry)
                }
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

    private func row(_ entry: LedgerEntry) -> some View {
        let memo = entry.memo ?? ""
        var labels = [entry.kind.label]
        if !memo.isEmpty && !entry.category.isEmpty && entry.category != entry.kind.label {
            labels.append(entry.category)
        }
        if entry.kind.movesFunds, let destination = entry.counterAccount, !destination.isEmpty {
            labels.append("\(entry.account) → \(destination)")
        } else {
            labels.append(entry.account)
        }
        labels.append(entry.authorName)

        return VStack(alignment: .leading, spacing: 0) {
            if dynamicTypeSize.isAccessibilitySize {
                transactionDetails(title: memo.isEmpty ? entry.category : memo, labels: labels)
                transactionAmount(entry).frame(maxWidth: .infinity, alignment: .trailing)
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    transactionDetails(title: memo.isEmpty ? entry.category : memo, labels: labels)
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
        let key = period.key
        let request = UUID()
        requestID = request
        loadError = nil
        do {
            async let fetchedEntries = client.entries(month: key)
            async let fetchedSummary = client.summary(month: key)
            let results = try await (fetchedEntries, fetchedSummary)
            guard request == requestID, period.key == key, !Task.isCancelled else { return }
            entries = results.0
            summary = results.1
            loadedMonth = key
        } catch {
            guard request == requestID, period.key == key, !Task.isCancelled else { return }
            if let failure = error as? HTTPFailure, failure.status == 401 { store.report(failure) }
            else { loadError = error.localizedDescription }
        }
    }
}

private struct LedgerMonthCalendar: View {
    let month: Date
    let counts: [String: Int]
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
        let count = counts[day, default: 0]
        return Button { select(date) } label: {
            VStack(spacing: 3) {
                Text(LedgerCalendar.calendar.component(.day, from: date).formatted())
                    .font(.subheadline.weight(selected || today ? .semibold : .regular))
                    .lineLimit(1)
                    .minimumScaleFactor(0.65)
                Circle().fill(count > 0 ? (selected ? Color.white : .ledgerAccent) : .clear)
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
        .accessibilityValue(count == 0 ? "거래 없음" : "\(count)건")
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}
