const $ = id => document.getElementById(id);
const tabs = [...$("tabs").querySelectorAll("a")];
const sections = [...tabs.map(link => link.hash.slice(1)), "recover"];
const kinds = {expense: "지출", income: "수입", refund: "환불", transfer: "이체", card_payment: "카드 납부"};
const columns = {
  transaction_date: "거래일", kind: "종류", account: "결제수단·출금 자산", counter_account: "입금 자산",
  category: "분류", amount_krw: "금액(원)", memo: "메모"
};
const xlsxType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
const formatter = new Intl.NumberFormat("ko-KR");
const won = value => `${formatter.format(value)}원`;
const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit"}).format();
const isTransfer = kind => kind === "transfer" || kind === "card_payment";
const state = {me: null, ready: false, active: "", categories: [], preview: null, exchangeBusy: false};
let receipts = [];
const rowChecks = () => [...$("preview-rows").querySelectorAll("input:not([disabled])")];
const selectedRows = () => rowChecks().filter(input => input.checked).map(input => Number(input.value));
const refreshTokens = new Map();

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (className) element.className = className;
  return element;
}

function showNotice(message = "", error = false) {
  $("notice").textContent = message;
  $("notice").classList.toggle("error", error);
}

function clearSession() {
  state.me = null;
  state.categories = [];
  receipts = [];
  refreshTokens.clear();
  clearPreview();
  $("new-code").textContent = "";
  for (const id of ["import-result", "budget-list", "schedule-list", "preset-list", "category-list", "members-list"]) {
    $(id).replaceChildren();
  }
  for (const id of ["preview-form", "budget-form", "schedule-form", "preset-form", "category-form", "code-form"]) {
    $(id).reset();
  }
  $("category-names").replaceChildren();
  $("household").textContent = "";
  showSection();
}

async function api(path, {method = "GET", data, file} = {}) {
  const headers = {Accept: "application/json"};
  let body;
  if (file) {
    headers["Content-Type"] = xlsxType;
    body = file;
  } else if (method !== "GET" && method !== "DELETE") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(data ?? {});
  }
  let response;
  try {
    response = await fetch(`/api/${path}`, {method, headers, body, credentials: "same-origin"});
  } catch {
    throw new Error("서버에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요.");
  }
  const json = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.ok) return json;
  if (response.status === 401 && state.me) clearSession();
  const error = new Error(typeof json?.detail === "string" ? json.detail : "요청을 처리하지 못했습니다. 다시 시도해 주세요.");
  error.status = response.status;
  throw error;
}

function item(title, hint, actions = []) {
  const entry = node("div", undefined, "item");
  const details = node("div");
  details.append(node("strong", title));
  if (hint) details.append(node("small", hint));
  entry.append(details);
  if (actions.length) {
    const controls = node("div", undefined, "row");
    controls.append(...actions);
    entry.append(controls);
  }
  return entry;
}

function renderList(id, entries, empty) {
  $(id).replaceChildren(...(entries.length ? entries : [node("p", empty)]));
}

function action(label, task) {
  const button = node("button", label, "secondary");
  button.type = "button";
  button.addEventListener("click", () => run([button], task));
  return button;
}

async function run(controls, task) {
  const active = state.active;
  const enabled = controls.filter(control => !control.disabled);
  if (!enabled.length) return;
  enabled.forEach(control => { control.disabled = true; });
  showNotice();
  try {
    const message = await task();
    if (message && state.active === active) showNotice(message);
  } catch (error) {
    if (state.active === active || error.status === 401) showNotice(error.message, true);
  } finally {
    enabled.forEach(control => { control.disabled = false; });
  }
}

function onSubmit(id, task) {
  const form = $(id);
  form.addEventListener("submit", event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    run([...form.elements].filter(control => control.tagName !== "FIELDSET"), () => task(form, values));
  });
}

async function readList(key, path, render) {
  const token = Symbol();
  refreshTokens.set(key, token);
  try {
    const results = await api(path);
    if (refreshTokens.get(key) === token) render(results);
  } catch (error) {
    if (refreshTokens.get(key) === token || error.status === 401) throw error;
  }
}

function option(label, value = label) {
  const choice = node("option", label);
  choice.value = value;
  return choice;
}

function clearPreview() {
  state.preview = null;
  $("preview").hidden = true;
  for (const id of ["preview-rows", "preview-totals", "mapping", "sheet"]) $(id).replaceChildren();
  updateSelection();
}

function updateSelection() {
  const hasPreview = Boolean(state.preview?.preview_id);
  const pendingMapping = !$("mapping-form").hidden && $("mapping-form").dataset.changed === "true";
  $("select-ready").disabled = state.exchangeBusy || !hasPreview || pendingMapping || !rowChecks().some(check => check.dataset.status === "ready");
  $("clear-rows").disabled = state.exchangeBusy || pendingMapping || !selectedRows().length;
  $("commit-import").disabled = state.exchangeBusy || !hasPreview || pendingMapping || !selectedRows().length;
}

async function exchangeOperation(task) {
  if (state.exchangeBusy) return;
  state.exchangeBusy = true;
  $("preview-form").querySelector("button").disabled = true;
  $("preview-form").elements.file.disabled = true;
  $("mapping-form").querySelector("button").disabled = true;
  $("sheet").disabled = true;
  $("mapping").querySelectorAll("select").forEach(select => { select.disabled = true; });
  $("preview-rows").inert = true;
  updateSelection();
  try {
    return await task();
  } finally {
    state.exchangeBusy = false;
    $("preview-form").querySelector("button").disabled = false;
    $("preview-form").elements.file.disabled = false;
    $("mapping-form").querySelector("button").disabled = false;
    $("sheet").disabled = false;
    $("mapping").querySelectorAll("select").forEach(select => { select.disabled = false; });
    $("preview-rows").inert = false;
    updateSelection();
  }
}

async function previewFile(file, sheet, mapping) {
  if (!file) throw new Error("엑셀 파일을 선택해 주세요.");
  if (file.size > 4 * 1024 * 1024) throw new Error("4MB 이하의 XLSX 파일을 선택하세요.");
  const query = new URLSearchParams();
  if (sheet) query.set("sheet", sheet);
  if (mapping) query.set("mapping", JSON.stringify(mapping));
  renderPreview(await api(`exchange/preview?${query}`, {method: "POST", file}));
}

function receiptStorageKey() {
  return `family-ledger.imports.${state.me.id}`;
}

function loadReceipts() {
  try {
    const stored = JSON.parse(sessionStorage.getItem(receiptStorageKey()));
    if (Array.isArray(stored)) receipts = stored.filter(batch => /^[a-f0-9]{32}$/.test(batch?.batch_id)
      && Number.isInteger(batch.added) && Number.isInteger(batch.skipped));
  } catch {
    // The receipts remain available in the current view if browser storage is unavailable.
  }
  renderReceipts();
}

function saveReceipts() {
  try { sessionStorage.setItem(receiptStorageKey(), JSON.stringify(receipts)); }
  catch { /* Browser storage can be unavailable. */ }
  renderReceipts();
}

function renderReceipts() {
  $("import-result").replaceChildren(...receipts.map(batch => {
    if (batch.removed !== undefined) return item(batch.removed ? `${batch.removed}건을 되돌렸습니다.` : "가져오기가 이미 되돌려졌습니다.");
    const undo = action("가져오기 되돌리기", async () => {
      if (!window.confirm(`이번에 가져온 ${batch.added}건을 장부에서 되돌릴까요?`)) return;
      const result = await api(`exchange/undo/${batch.batch_id}`, {method: "POST"});
      if (!state.me) return;
      batch.removed = result.removed;
      saveReceipts();
    });
    return item(`${batch.added}건을 가져왔습니다.`, batch.skipped ? `이미 가져온 ${batch.skipped}건 건너뜀` : "", batch.added ? [undo] : []);
  }));
}

function renderPreview(preview) {
  state.preview = preview;
  $("preview").hidden = false;
  $("mapping-form").dataset.changed = "false";
  $("sheet").replaceChildren(...preview.sheets.map(sheet => option(sheet)));
  $("sheet").value = preview.sheet;
  const labels = Object.entries(columns).map(([key, title]) => {
    const label = node("label", title);
    const field = node("select");
    field.name = key;
    field.append(option("연결 안 함", ""), ...preview.columns.map(column => option(column)));
    field.value = preview.mapping[key] ?? "";
    label.append(field);
    return label;
  });
  $("mapping").replaceChildren(...labels);

  const summary = [preview.missing.length
    ? node("p", `연결이 필요한 열 · ${preview.missing.map(key => columns[key]).join(", ")}`)
    : node("p", preview.rows.length ? `미리보기 ${preview.rows.length}행 · 가져올 거래를 선택하세요.` : "가져올 거래가 없습니다.")];
  for (const [month, total] of Object.entries(preview.totals)) {
    summary.push(node("p", `${month} · 유효 ${total.transaction_count}건 · 수입 ${won(total.income_krw)} · 순지출 ${won(total.net_expense_krw)} · 이체 ${won(total.transfers_krw)}`));
  }
  $("preview-totals").replaceChildren(...summary);
  $("preview-rows").replaceChildren(...preview.rows.map(renderPreviewRow));
  updateSelection();
}

function renderPreviewRow(row) {
  const tr = node("tr");
  const toggle = node("input");
  toggle.type = "checkbox";
  toggle.value = row.row;
  toggle.dataset.status = row.status;
  toggle.disabled = !["ready", "overlap"].includes(row.status);
  toggle.setAttribute("aria-label", `${row.row}행 가져오기`);
  const cell = node("td");
  cell.append(toggle);
  const status = {ready: "새 거래", overlap: "중복 가능성", duplicate: "가져온 거래", error: "오류"}[row.status];
  tr.append(cell, ...[
    row.row, row.transaction_date ?? "", kinds[row.kind] ?? "", row.category ?? "", row.account ?? "",
    row.counter_account ?? "", row.memo ?? "", row.amount_krw === undefined ? "" : won(row.amount_krw),
    [status, row.message].filter(Boolean).join(" · ")
  ].map(value => node("td", value)));
  return tr;
}

const previewFileInput = $("preview-form").elements.file;
previewFileInput.addEventListener("change", clearPreview);
$("preview-form").addEventListener("submit", event => {
  event.preventDefault();
  const file = previewFileInput.files[0];
  run([$("preview-form").querySelector("button")], () => exchangeOperation(async () => {
    clearPreview();
    await previewFile(file);
  }));
});
$("sheet").addEventListener("change", () => {
  const file = previewFileInput.files[0];
  const sheet = $("sheet").value;
  run([$("sheet")], () => exchangeOperation(async () => {
    clearPreview();
    await previewFile(file, sheet);
  }));
});
$("mapping").addEventListener("change", () => {
  $("mapping-form").dataset.changed = "true";
  updateSelection();
});
$("mapping-form").addEventListener("submit", event => {
  event.preventDefault();
  const values = new FormData($("mapping-form"));
  const sheet = values.get("sheet");
  values.delete("sheet");
  run([$("mapping-form").querySelector("button")], () => exchangeOperation(() => previewFile(
    previewFileInput.files[0], sheet, Object.fromEntries(values)
  )));
});
$("preview-rows").addEventListener("change", updateSelection);
$("select-ready").addEventListener("click", () => {
  for (const check of rowChecks()) if (check.dataset.status === "ready") check.checked = true;
  updateSelection();
});
$("clear-rows").addEventListener("click", () => {
  for (const check of rowChecks()) check.checked = false;
  updateSelection();
});
$("commit-import").addEventListener("click", () => {
  const rows = selectedRows();
  const previewId = state.preview?.preview_id;
  if (!previewId || !rows.length || state.exchangeBusy) return;
  if (!window.confirm(`선택한 ${rows.length}건을 가족 장부에 가져올까요?`)) return;
  run([$("commit-import")], () => exchangeOperation(async () => {
    const batch = await api("exchange/commit", {method: "POST", data: {preview_id: previewId, rows}});
    clearPreview();
    if (!state.me) return;
    receipts.unshift(batch);
    saveReceipts();
  })).finally(updateSelection);
});

function activeCategories(kind) {
  return state.categories.filter(category => category.kind === kind && !category.archived);
}

async function readCategories() {
  await readList("categories", "categories", categories => {
    state.categories = categories;
    $("category-names").replaceChildren(...activeCategories("expense").map(category => option(category.path)));
    for (const id of ["schedule-form", "preset-form"]) updateEntryFields($(id));
    updateParentOptions();
    renderCategories();
  });
}

function updateParentOptions() {
  const fields = $("category-form").elements;
  const selected = fields.parent_id.value;
  fields.parent_id.replaceChildren(option("대분류로 추가", ""), ...activeCategories(fields.kind.value)
    .filter(category => !category.parent_id).map(category => option(category.name, category.id)));
  fields.parent_id.value = [...fields.parent_id.options].some(o => o.value === selected) ? selected : "";
}

function renderCategories() {
  const entries = state.categories.map(category => {
    const actions = [];
    if (state.me.role === "owner") {
      actions.push(action("이름 바꾸기", async () => {
        const name = window.prompt("새 분류 이름", category.name)?.trim();
        if (!name || name === category.name) return;
        await api(`categories/${category.id}`, {method: "PATCH", data: {name}});
        await readCategories();
        return "분류 이름을 바꿨습니다.";
      }));
      const parentArchived = state.categories.some(parent => parent.id === category.parent_id && parent.archived);
      if (!parentArchived) actions.push(action(category.archived ? "복원" : "보관", async () => {
        if (!category.archived && !window.confirm(`${category.path} 분류를 보관할까요? 하위 분류도 함께 보관됩니다.`)) return;
        await api(`categories/${category.id}`, {method: "PATCH", data: {archived: !category.archived}});
        await readCategories();
        return category.archived ? "분류를 복원했습니다." : "분류를 보관했습니다.";
      }));
    }
    return item(category.path, [kinds[category.kind], category.archived && "보관함"].filter(Boolean).join(" · "), actions);
  });
  renderList("category-list", entries, "등록된 분류가 없습니다.");
}

$("category-form").elements.kind.addEventListener("change", updateParentOptions);
onSubmit("category-form", async (form, data) => {
  await api("categories", {method: "POST", data: {...data, parent_id: data.parent_id || null}});
  form.elements.name.value = "";
  await readCategories();
  return "분류를 추가했습니다.";
});

$("budget-month").value = today.slice(0, 7);
async function readBudgets() {
  const month = $("budget-month").value;
  if (!month) {
    refreshTokens.delete("budgets");
    renderList("budget-list", [], "예산을 조회할 월을 선택하세요.");
    return;
  }
  await readList("budgets", `budgets?${new URLSearchParams({month})}`, budgets => {
    const entries = budgets.map(budget => {
      const actions = state.me.role === "owner" ? [
        action("한도 변경", () => {
          const fields = $("budget-form").elements;
          fields.category.value = budget.category;
          fields.amount_krw.value = budget.amount_krw;
          fields.amount_krw.focus();
        }),
        action("예산 삭제", async () => {
          if (!window.confirm("이 달의 예산 한도를 삭제할까요?")) return;
          await api(`budgets/${budget.id}`, {method: "DELETE"});
          await readBudgets();
          return "예산을 삭제했습니다.";
        })
      ] : [];
      return item(budget.category || "가구 전체", `한도 ${won(budget.amount_krw)} · 사용 ${won(budget.spent_krw)} · 남음 ${won(budget.remaining_krw)}`, actions);
    });
    renderList("budget-list", entries, "이 달에 설정한 예산이 없습니다.");
  });
}

$("budget-month").addEventListener("change", async () => {
  $("budget-list").replaceChildren();
  $("budget-form").reset();
  try { await readBudgets(); }
  catch (error) { if (state.active === "budgets") showNotice(error.message, true); }
});
onSubmit("budget-form", async (form, data) => {
  const month = $("budget-month").value;
  if (!month) throw new Error("예산을 설정할 월을 선택하세요.");
  await api("budgets", {method: "PUT", data: {month, category: data.category, amount_krw: Number(data.amount_krw)}});
  form.reset();
  await readBudgets();
  return `${month} 예산을 저장했습니다.`;
});

function field(name, labelText, element, properties = {}) {
  const label = node("label");
  label.append(node("span", labelText));
  const input = node(element);
  Object.assign(input, {name}, properties);
  label.append(input);
  return label;
}

function setupEntryFields(form) {
  const kind = field("kind", "거래 종류", "select");
  kind.lastElementChild.append(...Object.entries(kinds).map(([key, label]) => option(label, key)));
  const amount = field("amount_krw", "금액(원)", "input", {type: "number", min: 1, max: 9000000000000000, step: 1, required: true});
  const category = field("category", "분류", "input", {maxLength: 100});
  const categoryList = node("datalist");
  categoryList.id = `${form.id}-categories`;
  category.lastElementChild.setAttribute("list", categoryList.id);
  const account = field("account", columns.account, "input", {maxLength: 100, required: true});
  const counter = field("counter_account", columns.counter_account, "input", {maxLength: 100});
  const memo = field("memo", "메모", "input", {maxLength: 1000});
  form.querySelector(".entry-fields").append(kind, amount, category, account, counter, memo, categoryList);
  form.elements.kind.addEventListener("change", () => updateEntryFields(form));
  form.elements.mode?.addEventListener("change", () => updateEntryFields(form));
  updateEntryFields(form);
}

function updateEntryFields(form) {
  const fields = form.elements;
  const installment = fields.mode?.value === "installment";
  const expenseOnly = installment && fields.kind.value !== "expense";
  if (expenseOnly) fields.kind.value = "expense";
  fields.kind.querySelectorAll("option").forEach(choice => { choice.disabled = installment && choice.value !== "expense"; });
  const transfer = isTransfer(fields.kind.value);
  fields.category.closest("label").hidden = transfer;
  fields.category.required = !transfer;
  fields.counter_account.closest("label").hidden = !transfer;
  fields.counter_account.required = transfer;
  fields.amount_krw.closest("label").firstElementChild.textContent = installment ? "총금액(원)" : "금액(원)";
  if (fields.count) fields.count.required = installment;
  $(`${form.id}-categories`).replaceChildren(...activeCategories(fields.kind.value === "income" ? "income" : "expense")
    .map(category => option(category.path)));
}

function clientId() {
  return [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, "0")).join("");
}

const pendingTemplates = new WeakMap();
function entryData(values) {
  const transfer = isTransfer(values.kind);
  const data = {
    name: values.name.trim(), kind: values.kind, amount_krw: Number(values.amount_krw),
    category: transfer ? "" : values.category.trim(), account: values.account.trim(),
    counter_account: transfer ? values.counter_account.trim() : "", memo: values.memo.trim()
  };
  if (!data.name || !data.account || (!transfer && !data.category)) throw new Error("이름, 분류, 결제수단을 확인해 주세요.");
  if (transfer && (!data.counter_account || data.account === data.counter_account)) throw new Error("서로 다른 출금·입금 자산을 입력해 주세요.");
  if (values.mode) {
    Object.assign(data, {mode: values.mode, start_date: values.start_date, count: values.count ? Number(values.count) : null});
    if (values.mode === "installment" && data.amount_krw < data.count) throw new Error("할부 회차별 금액은 1원 이상이어야 합니다.");
  }
  return data;
}

function entryHint(entry) {
  return [kinds[entry.kind], won(entry.amount_krw), entry.category, entry.counter_account ? `${entry.account} → ${entry.counter_account}` : entry.account]
    .filter(Boolean).join(" · ");
}

async function readTemplates(key) {
  const schedule = key === "schedules";
  await readList(key, key, results => {
    const entries = results.map(entry => {
      const actions = [];
      let hint = entryHint(entry);
      if (schedule) {
        const progress = `${entry.posted_count}${entry.count ? `/${entry.count}` : ""}회 기록`;
        const next = entry.next_date ? `다음 ${entry.next_date} ${won(entry.next_amount_krw)}` : "완료";
        hint = `${hint} · ${entry.mode === "installment" ? "할부 총액" : "매월 반복"} · ${progress} · ${next}`;
        if (entry.due_count) hint += ` · 기록할 거래 ${entry.due_count}건`;
        if (entry.author_id === state.me.id && entry.due_count) actions.push(action("도래한 거래 기록", async () => {
          if (!window.confirm(`기록할 거래 ${entry.due_count}건을 가족 장부에 기록할까요?`)) return;
          const result = await api(`schedules/${entry.id}/post-due`, {method: "POST"});
          await readTemplates(key);
          return `${result.posted_count}건 (${won(result.amount_krw)})을 기록했습니다.`;
        }));
      } else {
        const link = node("a", "이 거래 입력", "chip");
        link.href = `/?${new URLSearchParams({preset: entry.id})}`;
        actions.push(link);
      }
      if (entry.author_id === state.me.id && (!schedule || entry.active)) {
        actions.push(action(schedule ? "일정 중단" : "항목 삭제", async () => {
          if (!window.confirm(schedule ? "앞으로 이 일정의 거래 기록을 중단할까요?" : "자주 쓰는 거래에서 이 항목을 삭제할까요?")) return;
          await api(`${key}/${entry.id}`, {method: "DELETE"});
          await readTemplates(key);
          return schedule ? "일정을 중단했습니다." : "항목을 삭제했습니다.";
        }));
      }
      return item(entry.name, hint, actions);
    });
    renderList(schedule ? "schedule-list" : "preset-list", entries, schedule ? "등록된 일정이 없습니다." : "자주 쓰는 거래가 없습니다.");
  });
}

for (const [id, key] of [["schedule-form", "schedules"], ["preset-form", "presets"]]) {
  const form = $(id);
  if (form.elements.start_date) form.elements.start_date.defaultValue = today;
  setupEntryFields(form);
  onSubmit(id, async (form, values) => {
    const data = entryData(values);
    const signature = JSON.stringify(data);
    const previous = pendingTemplates.get(form);
    data.client_id = previous?.signature === signature ? previous.id : clientId();
    pendingTemplates.set(form, {signature, id: data.client_id});
    await api(key, {method: "POST", data});
    pendingTemplates.delete(form);
    form.reset();
    updateEntryFields(form);
    await readTemplates(key);
    return key === "schedules" ? "일정을 저장했습니다." : "항목을 저장했습니다.";
  });
}

async function readMembers() {
  await readList("account", "members", members => {
    const entries = members.map(member => {
      const canRevoke = state.me.role === "owner" && member.role !== "owner";
      const actions = canRevoke ? [action("접근 해제", async () => {
        if (!window.confirm(`${member.name}님의 가족 장부 접근을 해제할까요? 이 구성원은 바로 로그아웃됩니다.`)) return;
        await api(`members/${member.id}`, {method: "DELETE"});
        await readMembers();
        return "구성원의 접근을 해제했습니다.";
      })] : [];
      return item(member.name, [member.role === "owner" ? "관리자" : "구성원", member.id === state.me.id && "나"].filter(Boolean).join(" · "), actions);
    });
    renderList("members-list", entries, "가족 구성원이 없습니다.");
  });
}

onSubmit("code-form", async (form, data) => {
  const password = data.password;
  form.reset();
  const result = await api("auth/recovery-code", {method: "POST", data: {password}});
  if (state.active === "account" && state.me) $("new-code").textContent = result.code;
});

onSubmit("recover-form", async (form, data) => {
  await api("auth/recover", {method: "POST", data});
  form.reset();
  return "비밀번호를 재설정했습니다. 가계부에서 새 비밀번호로 로그인하세요.";
});

const loads = {
  budgets: () => Promise.all([readBudgets(), readCategories()]),
  schedules: () => Promise.all([readTemplates("schedules"), readCategories()]),
  presets: () => Promise.all([readTemplates("presets"), readCategories()]),
  categories: readCategories,
  account: readMembers
};

function showSection() {
  const fragment = location.hash.slice(1);
  const requested = sections.includes(fragment) ? fragment : "exchange";
  if (state.active === "account" && requested !== "account") {
    $("new-code").textContent = "";
    $("code-form").reset();
  }
  if (state.active === "recover" && requested !== "recover") $("recover-form").reset();
  state.active = state.ready ? requested : "";
  $("tabs").hidden = !state.me;
  $("assets-link").hidden = !state.me;
  for (const id of sections) $(id).hidden = !(state.active === id && (state.me || id === "recover"));
  for (const link of tabs) {
    if (state.active === link.hash.slice(1)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const id of ["budget-form", "category-form"]) $(id).hidden = state.me?.role !== "owner";
  if (!state.ready) return;
  showNotice();
  if (!state.me && requested !== "recover") showNotice("장부 도구를 사용하려면 가계부에서 로그인해 주세요.");
  if (state.me && loads[requested]) {
    loads[requested]().catch(error => { if (requested === state.active) showNotice(error.message, true); });
  }
}

window.addEventListener("hashchange", showSection);
window.addEventListener("pagehide", () => {
  $("new-code").textContent = "";
  $("code-form").reset();
  $("recover-form").reset();
});
showSection();
try {
  state.me = await api("me");
  $("household").textContent = state.me.household_name;
  loadReceipts();
} catch (error) {
  if (error.status !== 401) {
    state.ready = true;
    showSection();
    showNotice(error.message, true);
  }
} finally {
  if (!state.ready) {
    state.ready = true;
    showSection();
  }
}
