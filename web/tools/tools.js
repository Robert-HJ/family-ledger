import {importFingerprint, previewWorkbook, readWorkbook} from "./local-xlsx.js";
import {createImportBalances} from "./import-balances.js";
import {
  applyLedgerContext, installLedgerRestoreGuard, ledgerContext, ledgerContextChanged, ledgerScope,
  ledgerScopeLabel, ledgerScopeVisibility, ledgerUrl, readLedgerAmounts, requestedLedgerScope, signalLedgerSessionChange, validLedgerMonth
} from "/session.js";
import {mountShopping} from "/shopping.js";

const $ = id => document.getElementById(id);
const tabs = [...$("tabs").querySelectorAll("a")];
const sections = [...tabs.map(link => link.hash.slice(1)), "recover"];
const kinds = {expense: "지출", income: "수입", refund: "환불", transfer: "이체", card_payment: "카드 납부"};
const columns = {
  transaction_date: "거래일", kind: "종류", account: "결제수단·출금 자산", counter_account: "입금 자산",
  category: "분류", amount_krw: "금액(원)", memo: "메모"
};
const {amount_krw, memo, ...entryColumns} = columns;
const importColumns = {...entryColumns, account: "자산·결제수단", counter_account: "상대 자산",
  category: "분류·대분류", subcategory: "소분류", amount_krw, memo, transfer_reference: "이체 식별자"};
const formatter = new Intl.NumberFormat("ko-KR");
const won = value => `${formatter.format(value)}원`;
const today = new Intl.DateTimeFormat("sv-SE", {timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit"}).format();
const recordedAt = new Intl.DateTimeFormat("ko-KR", {timeZone: "Asia/Seoul", dateStyle: "medium", timeStyle: "medium"});
const isTransfer = kind => kind === "transfer" || kind === "card_payment";
const state = {me: null, ready: false, active: "", categories: [], workbook: null, preview: null, exchangeBusy: false};
let importHistory = {batches: [], next: null, loading: false};
let restarting = false;
let switchingScope = false;
const rowChecks = () => [...$("preview-rows").querySelectorAll("input:not([disabled])")];
const selectedRows = () => rowChecks().filter(input => input.checked).map(input => Number(input.value));
const refreshTokens = new Map();
const importBalances = createImportBalances({
  lookup: query => api(`assets/import-range?${query}`), won, onChange: updateSelection,
});
const shopping = mountShopping({
  api: (path, {body, ...options}) => api(path, {...options, data: body}),
  container: $("shopping-notifications-slot"), fallbackFocus: () => $("ledger-back"),
});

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
  shopping.setEnabled(false);
  state.me = null;
  state.categories = [];
  importHistory = {batches: [], next: null, loading: false};
  refreshTokens.clear();
  clearPreview();
  $("new-code").textContent = "";
  for (const id of ["import-batches", "import-feedback", "import-months", "import-history-status", "budget-list",
    "schedule-list", "preset-list", "category-list", "members-list"]) {
    $(id).replaceChildren();
  }
  updateImportHistoryControls();
  for (const id of ["preview-form", "budget-form", "schedule-form", "preset-form", "category-form",
    "code-form", "leave-form", "recover-form"]) {
    $(id).reset();
  }
  $("category-names").replaceChildren();
  $("household").textContent = "";
  $("schedules-scope").textContent = "";
  $("ledger-back").href = "/";
  showSection();
}

function restartSession() {
  if (restarting) return;
  restarting = true;
  clearSession();
  location.replace("/");
}

function requireCurrentSession(profile) {
  if (restarting || profile !== state.me) throw new Error("로그인한 계정이 바뀌었습니다.");
}

async function request(path, {method = "GET", data, accept = "application/json", signal} = {}) {
  const profile = state.me;
  requireCurrentSession(profile);
  if (!profile && path !== "me" && path !== "auth/recover") {
    throw new Error("가계부에서 로그인해 주세요.");
  }
  const headers = {Accept: accept};
  applyLedgerContext(headers, profile);
  let body;
  if (method !== "GET" && method !== "DELETE") {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(data ?? {});
  }
  let response;
  try {
    response = await fetch(`/api/${path}`, {method, headers, body, signal, credentials: "same-origin"});
  } catch {
    throw new Error("서버에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요.");
  }
  requireCurrentSession(profile);
  if (ledgerContextChanged(response) || (profile && response.status === 401)) {
    restartSession();
    requireCurrentSession(profile);
  }
  return {response, profile};
}

async function api(path, options) {
  const {response, profile} = await request(path, options);
  const json = response.status === 204 ? null : await readLedgerAmounts(response).catch(() => null);
  requireCurrentSession(profile);
  if (response.ok) return json;
  const error = new Error(typeof json?.detail === "string" ? json.detail : "요청을 처리하지 못했습니다. 다시 시도해 주세요.");
  error.status = response.status;
  throw error;
}

async function checkSession() {
  const expected = ledgerContext(state.me);
  if (!expected || restarting || switchingScope) return;
  try {
    if (ledgerContext(await api("me")) !== expected) restartSession();
  } catch { /* A transient connection error does not discard the current draft. */ }
}

function item(title, hint, actions = [], tag = "div") {
  const entry = node(tag, undefined, "item");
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
  if (restarting) return;
  const profile = state.me;
  const active = state.active;
  const enabled = controls.filter(control => !control.disabled);
  if (!enabled.length) return;
  enabled.forEach(control => { control.disabled = true; });
  showNotice();
  try {
    const message = await task();
    if (message && state.me === profile && state.active === active) showNotice(message);
  } catch (error) {
    if (!restarting && state.me === profile && (state.active === active || error.status === 401)) {
      showNotice(error.message, true);
    }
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
  state.workbook = null;
  state.preview = null;
  $("preview").hidden = true;
  $("range-start").value = "";
  $("range-end").value = "";
  $("kind-mode").value = "type";
  for (const id of ["preview-rows", "preview-totals", "mapping", "sheet"]) $(id).replaceChildren();
  updateSelection();
}

const emptyImportTotals = () => ({income: 0n, expense: 0n, transfer: 0n});

function addImportAmount(total, row) {
  const amount = BigInt(row.amount_krw);
  if (row.kind === "income") total.income += amount;
  else if (row.kind === "expense") total.expense += amount;
  else if (row.kind === "refund") total.expense -= amount;
  else total.transfer += amount;
}

function importTotalsText(total) {
  return `수입 ${won(total.income)} · 순지출 ${won(total.expense)} · 이체 ${won(total.transfer)}`;
}

function updateSelection() {
  const hasPreview = Boolean(state.preview?.legacySource);
  const pendingMapping = !$("mapping-form").hidden && $("mapping-form").dataset.changed === "true";
  const selected = new Set(pendingMapping ? [] : selectedRows());
  $("select-ready").disabled = state.exchangeBusy || !hasPreview || pendingMapping || !rowChecks().some(check => check.dataset.status === "ready");
  $("clear-rows").disabled = state.exchangeBusy || !selected.size;
  $("separate-import").hidden = state.preview?.separateSource ||
    !$("preview-rows").querySelector('input[data-status="duplicate"], input[data-status="overlap"]');
  $("separate-import").disabled = state.exchangeBusy || pendingMapping;
  const totals = new Map();
  const rows = [];
  for (const row of state.preview?.rows ?? []) {
    if (!selected.has(row.row)) continue;
    rows.push(row);
    const month = row.transaction_date.slice(0, 7);
    const total = totals.get(month) ?? emptyImportTotals();
    addImportAmount(total, row);
    totals.set(month, total);
  }
  importBalances.update(state.preview, rows, state.exchangeBusy);
  $("commit-import").disabled = state.exchangeBusy || !hasPreview || !selected.size || importBalances.blocked;
  const result = [...totals.entries()].sort().map(([month, total]) => node("p",
    `${month} · ${importTotalsText(total)}`));
  const destination = ledgerScopeLabel(ledgerScope(state.me));
  $("selection-summary").replaceChildren(node("p", `${destination}에 가져올 거래 ${selected.size}건`), ...result);
}

async function exchangeOperation(task) {
  if (state.exchangeBusy) return;
  state.exchangeBusy = true;
  $("preview-form").querySelector("button").disabled = true;
  $("preview-form").elements.file.disabled = true;
  $("mapping-form").querySelector("button").disabled = true;
  $("sheet").disabled = true;
  $("date-range").disabled = true;
  updateMappingControls();
  $("preview-rows").inert = true;
  updateSelection();
  updateImportHistoryControls();
  try {
    return await task();
  } finally {
    state.exchangeBusy = false;
    $("preview-form").querySelector("button").disabled = false;
    $("preview-form").elements.file.disabled = false;
    $("mapping-form").querySelector("button").disabled = false;
    $("sheet").disabled = false;
    $("date-range").disabled = false;
    updateMappingControls();
    $("preview-rows").inert = false;
    updateSelection();
    updateImportHistoryControls();
  }
}

async function previewFile(file, sheet, mapping, kindMode) {
  const profile = state.me;
  const workbook = mapping ? state.workbook : await readWorkbook(file, sheet);
  requireCurrentSession(profile);
  state.workbook = workbook;
  const preview = await previewWorkbook(workbook, mapping, kindMode);
  requireCurrentSession(profile);
  renderPreview(preview);
}

function previousSources(records, workbook, selection) {
  const history = records.filter(record => record[0] === workbook);
  const original = history.find(record => record.length === 2);
  const separate = history.filter(record => record.length === 3);
  const exact = separate.filter(([, fingerprint]) => fingerprint === selection);
  return [...exact.map(record => record[2]), original?.[1], workbook,
    ...separate.map(record => record[2]), selection].filter(Boolean);
}

async function priorSelection(projection, selectedRows) {
  if (!projection) return null;
  const selected = new Map(selectedRows.map(row => [row.row, row.category]));
  const rows = projection.rows.filter(row => selected.has(row.row));
  const categories = {};
  for (const row of rows) {
    const category = selected.get(row.row);
    const parts = row.category.split(">").map(part => part.trim());
    if (row.category !== category && parts.length === 2 && parts.every(Boolean) && parts.join(" > ") === category) {
      categories[row.row] = row.category;
    }
  }
  return {source: projection.source, selection: rows.length === selected.size ? await importFingerprint(rows) : null,
    categories};
}

async function sourceFor(selection, workbook, prior) {
  // Match workbook digests locally. Only send one if it already exists on this household's ledger.
  const records = importSources().reverse();
  const candidates = previousSources(records, workbook, selection);
  if (prior) candidates.push(...previousSources(records, prior.source, prior.selection));
  const relevant = new Set(candidates);
  const known = new Set();
  let cursor = null;
  do {
    const query = cursor ? "?" + new URLSearchParams({after: cursor}) : "";
    const page = await api("exchange/sources" + query);
    for (const source of page.sources) {
      if (relevant.has(source)) known.add(source);
    }
    cursor = page.next;
  } while (cursor);
  return candidates.find(source => known.has(source)) ?? selection;
}

function importSources() {
  try {
    const raw = JSON.parse(localStorage.getItem(`family-ledger.sources.${state.me.household_id}`) ?? "[]");
    const digest = /^[a-f0-9]{64}$/;
    return raw.filter(record => Array.isArray(record) && [2, 3].includes(record.length)
      && record.every(hash => typeof hash === "string" && digest.test(hash)));
  } catch {
    return [];
  }
}

function rememberSource(legacySource, source, selection) {
  const sources = importSources().filter(record => {
    if (record[0] !== legacySource) return true;
    if (!selection) return record.length !== 2;
    return record[1] !== selection || record[2] !== source;
  });
  sources.push(selection ? [legacySource, selection, source] : [legacySource, source]);
  try {
    localStorage.setItem(`family-ledger.sources.${state.me.household_id}`, JSON.stringify(sources.slice(-128)));
  } catch { /* Invalid or unavailable browser storage falls back to server comparison. */ }
}

function importMessage(id, message = "", error = false) {
  const status = $(id);
  status.textContent = message;
  status.classList.toggle("error", error);
}

function importedMonthLink(date) {
  const month = date.slice(0, 7);
  const [year, number] = month.split("-");
  const link = node("a", `${year}년 ${Number(number)}월 장부 보기`, "chip");
  link.href = ledgerUrl(ledgerScope(state.me), {month});
  return link;
}

function showImportedMonth(date) {
  $("import-months").replaceChildren(...(date ? [importedMonthLink(date)] : []));
  $("import-months").hidden = !date;
}

function updateImportHistoryControls() {
  const busy = importHistory.loading || state.exchangeBusy;
  $("import-history-refresh").disabled = busy;
  $("import-history-more").hidden = importHistory.next === null;
  $("import-history-more").disabled = busy;
  for (const undo of $("import-batches").querySelectorAll("button")) undo.disabled = busy;
}

async function readImportHistory(after = null) {
  const token = Symbol();
  refreshTokens.set("import-history", token);
  importHistory.loading = true;
  updateImportHistoryControls();
  importMessage("import-history-status", "가져오기 기록을 불러오는 중입니다.");
  try {
    const query = after === null ? "" : "?" + new URLSearchParams({after});
    const page = await api("exchange/batches" + query);
    if (refreshTokens.get("import-history") !== token) return;
    if (!Array.isArray(page?.batches)) throw new Error("Invalid import history");
    importHistory.batches = after === null ? page.batches : [...importHistory.batches, ...page.batches];
    importHistory.next = page.next;
    renderImportHistory();
    importMessage("import-history-status", importHistory.batches.length ? "" : "가져오기 기록이 없습니다.");
  } catch {
    if (refreshTokens.get("import-history") !== token) return;
    importMessage("import-history-status", "가져오기 기록을 불러오지 못했습니다. 기록 새로고침으로 다시 확인해 주세요.", true);
  } finally {
    if (refreshTokens.get("import-history") === token) {
      importHistory.loading = false;
      updateImportHistoryControls();
    }
  }
}

function describeImportBatch(batch) {
  const dates = [...new Set([batch.first_date, batch.last_date].filter(Boolean))].join(" ~ ");
  const time = batch.recorded_at ? new Date(batch.recorded_at) : null;
  const recorded = time && Number.isFinite(time.valueOf()) ? `가져온 시각 ${recordedAt.format(time)}` : "";
  return [dates && `거래일 ${dates}`, recorded].filter(Boolean).join(" · ");
}

function renderImportHistory() {
  const descriptions = importHistory.batches.map(describeImportBatch);
  $("import-batches").replaceChildren(...importHistory.batches.map((batch, index) => {
    const description = descriptions[index];
    let details = description;
    if (!description || descriptions.some((other, otherIndex) => otherIndex !== index && other === description)) {
      const prefix = batch.batch_id.slice(0, 8);
      const id = importHistory.batches.some(other => other !== batch && other.batch_id.startsWith(prefix)) ? batch.batch_id : prefix;
      details = [description, `기록 ${id}`].filter(Boolean).join(" · ");
    }
    const undo = action("가져오기 되돌리기", () => exchangeOperation(async () => {
      if (!window.confirm(`${details}\n가져온 ${batch.added}건을 장부에서 되돌릴까요?`)) return;
      importMessage("import-feedback");
      const result = await changeImport("undo/" + encodeURIComponent(batch.batch_id), undefined, "되돌리기", "removed");
      if (!result) return;
      batch.undone = true;
      showImportedMonth();
      renderImportHistory();
      importMessage("import-feedback", result.removed ? `${result.removed}건을 되돌렸습니다.` : "가져오기가 이미 되돌려졌습니다.");
    }));
    const title = batch.undone ? `가져온 ${batch.added}건 · 되돌림` : `${batch.added}건을 가져왔습니다.`;
    const skipped = batch.skipped ? `이미 가져온 ${batch.skipped}건 건너뜀` : "";
    const importedDate = batch.last_date || batch.first_date;
    const link = importedDate && importedMonthLink(importedDate);
    return item(title, [details, skipped].filter(Boolean).join(" · "), batch.undone ? [] : [link, undo].filter(Boolean), "li");
  }));
}

async function changeImport(path, data, label, countKey) {
  const profile = state.me;
  try {
    const result = await api("exchange/" + path, {method: "POST", data});
    if (!Number.isInteger(result?.[countKey])) throw new Error("Invalid import response");
    return result;
  } catch (error) {
    requireCurrentSession(profile);
    if (error.status >= 400 && error.status < 500) throw error;
    importMessage("import-feedback", `${label} 결과를 확인하지 못했습니다. 기록을 확인한 뒤 다시 시도해 주세요.`, true);
    await readImportHistory();
    return null;
  }
}

$("import-history-refresh").addEventListener("click", () => readImportHistory());
$("import-history-more").addEventListener("click", () => readImportHistory(importHistory.next));

function renderPreview(preview) {
  state.preview = preview;
  $("preview").hidden = false;
  $("mapping-form").dataset.changed = "false";
  $("sheet").replaceChildren(...preview.sheets.map(sheet => option(sheet)));
  $("sheet").value = preview.sheet;
  const previousKind = $("mapping").querySelector('select[name="kind"]')?.value;
  $("kind-mode").value = preview.kindMode;
  $("mapping-form").querySelector("button").hidden = Boolean(preview.fixedFormat);
  const labels = [];
  for (const [key, title] of Object.entries(importColumns)) {
    const fixed = preview.fixedFormat?.[key];
    if (preview.fixedFormat && !fixed) continue;
    const label = node("label", title);
    const field = node("select");
    field.name = key;
    const available = fixed ? [fixed] : preview.columns;
    if (!fixed) field.append(option("연결 안 함", ""));
    field.append(...available.map(column => option(column)));
    field.value = preview.mapping[key] ?? (key === "kind" ? previousKind ?? "" : "");
    label.append(field);
    labels.push(label);
  }
  $("mapping").replaceChildren(...labels);
  updateMappingControls();
  renderPreviewRows();
}

function updateMappingControls() {
  const fixed = state.preview?.fixedFormat;
  $("kind-mode").disabled = state.exchangeBusy || Boolean(fixed);
  for (const select of $("mapping").querySelectorAll("select")) {
    select.disabled = state.exchangeBusy || Boolean(fixed)
      || (select.name === "kind" && $("kind-mode").value !== "type");
  }
}

function renderPreviewRows(selected = new Set()) {
  const preview = state.preview;
  if (!preview) return;
  const startInput = $("range-start");
  const endInput = $("range-end");
  const start = startInput.value;
  const end = endInput.value;
  const rangeError = !startInput.validity.valid || !endInput.validity.valid ? "시작일과 종료일을 확인하세요."
    : start && end && start > end ? "종료일은 시작일 이후로 선택하세요." : "";
  const rows = rangeError ? [] : preview.rows.filter(({transaction_date: date}) =>
    !date || ((!start || date >= start) && (!end || date <= end)));
  const missingColumns = preview.missing.map(key => importColumns[key]).join(", ");
  const message = rangeError || (missingColumns ? `연결이 필요한 열 · ${missingColumns}`
    : rows.length ? `미리보기 ${rows.length}행 · 가져올 거래를 선택하세요.` : "가져올 거래가 없습니다.");
  $("preview-totals").replaceChildren(node("p", message));
  if (preview.fixedFormat) {
    $("preview-totals").append(node("p", "편한가계부 형식입니다. 선택한 거래는 내용이 메모로, KRW가 원화 금액으로 들어갑니다. 추가입력·원래 금액·화폐·잔액은 브라우저에서만 처리합니다."));
  }
  $("preview-rows").replaceChildren(...rows.map(renderPreviewRow));
  for (const check of rowChecks()) check.checked = selected.has(Number(check.value));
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
  const status = {ready: "가져올 수 있음", overlap: "중복 가능성", duplicate: "가져온 거래", error: "오류",
    "transfer-review": "이체 확인 필요", "transfer-linked": "연결된 입금 행"}[row.status];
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
$("mapping-form").addEventListener("change", event => {
  if (event.target === $("sheet")) return;
  updateMappingControls();
  $("mapping-form").dataset.changed = "true";
  updateSelection();
});
$("mapping-form").addEventListener("submit", event => {
  event.preventDefault();
  const values = new FormData($("mapping-form"));
  const sheet = values.get("sheet");
  const kindMode = values.get("kind_mode");
  values.delete("sheet");
  values.delete("kind_mode");
  run([$("mapping-form").querySelector("button")], () => exchangeOperation(() => previewFile(
    previewFileInput.files[0], sheet, Object.fromEntries(values), kindMode
  )));
});
$("date-range").addEventListener("input", () => renderPreviewRows(new Set(selectedRows())));
$("preview-rows").addEventListener("change", updateSelection);
$("select-ready").addEventListener("click", () => {
  for (const check of rowChecks()) if (check.dataset.status === "ready") check.checked = true;
  updateSelection();
});
$("clear-rows").addEventListener("click", () => {
  for (const check of rowChecks()) check.checked = false;
  updateSelection();
});
$("separate-import").addEventListener("click", () => {
  if (!window.confirm("기존 기록과 실제로 다른 구매인가요? 같은 구매를 다시 기록하면 합계가 커집니다.")) return;
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  state.preview.separateSource = [...bytes].map(byte => byte.toString(16).padStart(2, "0")).join("");
  state.preview.rows = state.preview.rows.map(row => row.status === "duplicate"
    ? {...row, status: "overlap", message: "실제로 다른 구매인지 확인하고 직접 선택하세요."}
    : row);
  renderPreviewRows();
  $("preview-rows").querySelector('input[data-status="overlap"]')?.focus();
  showNotice("별개 거래로 추가할 행을 각각 선택하세요.");
});
$("commit-import").addEventListener("click", () => {
  const profile = state.me;
  const selected = new Set(selectedRows());
  const legacySource = state.preview?.legacySource;
  if (!profile || !legacySource || !selected.size || state.exchangeBusy || importBalances.blocked) return;
  const separateSource = state.preview.separateSource;
  const priorProjection = state.preview.priorProjection;
  const reviewed = new Set();
  const rows = state.preview.rows.filter(row => selected.has(row.row)).map(({status, message, ...fields}) => {
    if (status === "overlap") reviewed.add(fields.row);
    return fields;
  });
  if (!rows.length) return;
  let firstDate = rows[0].transaction_date;
  let lastDate = firstDate;
  const totals = emptyImportTotals();
  for (const row of rows) {
    if (row.transaction_date < firstDate) firstDate = row.transaction_date;
    if (row.transaction_date > lastDate) lastDate = row.transaction_date;
    addImportAmount(totals, row);
  }
  const dates = firstDate === lastDate ? firstDate : `${firstDate} ~ ${lastDate}`;
  const scope = ledgerScope(profile);
  const destination = scope === "personal" ? ledgerScopeLabel(scope) : `${ledgerScopeLabel(scope)} · ${profile.household_name}`;
  if (!window.confirm([destination, ledgerScopeVisibility(scope), `선택한 거래 · ${dates} · ${rows.length}건`,
    importTotalsText(totals), $("import-history-balance-hint").textContent,
    "이 거래를 서버에 보내 장부에 가져올까요?"].join("\n"))) return;
  run([$("commit-import")], () => exchangeOperation(async () => {
    if (importBalances.reviewed && !await importBalances.verify()) return;
    requireCurrentSession(profile);
    importMessage("import-feedback");
    showImportedMonth();
    const selection = await importFingerprint(rows);
    const prior = await priorSelection(priorProjection, rows);
    requireCurrentSession(profile);
    const source = separateSource ?? await sourceFor(selection, legacySource, prior);
    requireCurrentSession(profile);
    const data = separateSource ? {source, rows, separate: true} : {source, rows};
    if (prior && Object.keys(prior.categories).length) data.prior_categories = prior.categories;
    const confirmed = await api("exchange/preview", {method: "POST", data});
    const matches = new Map(confirmed.rows.map(row => [row.row, row]));
    const newOverlaps = new Set(confirmed.rows.filter(row => row.status === "overlap" && !reviewed.has(row.row)).map(row => row.row));
    const duplicates = confirmed.rows.filter(row => row.status === "duplicate");
    if (newOverlaps.size || duplicates.length) {
      state.preview.rows = state.preview.rows.map(row => ({...row, ...matches.get(row.row)}));
      for (const number of newOverlaps) selected.delete(number);
      renderPreviewRows(selected);
      return newOverlaps.size
        ? "중복 가능성이 있는 행은 선택을 해제했습니다. 확인한 뒤 필요한 행만 선택하세요."
        : "이미 가져온 행을 제외했습니다. 동일한 내용이 별개 구매라면 별개 거래로 가져올 수 있습니다.";
    }
    // Retain the validated source locally even if the commit's reply never arrives.
    // sourceFor only reuses it once the server confirms it is known.
    rememberSource(legacySource, source, separateSource ? selection : null);
    const batch = await changeImport("commit", {
      preview_id: confirmed.preview_id, rows: rows.map(row => row.row),
    }, "가져오기", "added");
    if (!batch) return;
    clearPreview();
    if (!batch.added) importMessage("import-feedback", `이미 가져온 ${batch.skipped}건을 건너뛰었습니다.`);
    await readImportHistory();
    requireCurrentSession(profile);
    if (batch.added && !importHistory.batches.some(item => item.batch_id === batch.batch_id)) {
      importMessage("import-feedback", `${batch.added}건을 가져왔습니다.`);
      if (!batch.skipped) showImportedMonth(lastDate);
    }
  })).finally(updateSelection);
});

for (const button of document.querySelectorAll("[data-export]")) {
  button.addEventListener("click", () => run([button], async () => {
    const format = button.dataset.export;
    const {response, profile} = await request("exchange/export." + format, {accept: "*/*"});
    if (!response.ok) throw new Error("장부 파일을 다운로드하지 못했습니다.");
    const contents = await response.blob();
    requireCurrentSession(profile);
    const url = URL.createObjectURL(contents);
    const download = document.createElement("a");
    download.href = url;
    download.download = "family-ledger." + format;
    download.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }));
}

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

const budgetMonth = new URLSearchParams(location.search).get("month");
$("budget-month").value = validLedgerMonth(budgetMonth) ? budgetMonth : today.slice(0, 7);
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
  const amount = won(entry.amount_krw);
  const value = entry.mode === "installment" ? `할부 총액 ${amount}` : entry.mode === "monthly" ? `매월 ${amount}` : amount;
  return [kinds[entry.kind], value, entry.category, entry.counter_account ? `${entry.account} → ${entry.counter_account}` : entry.account]
    .filter(Boolean).join(" · ");
}

async function postSchedule(entry, posting) {
  const range = posting.first_date === posting.last_date ? posting.first_date : `${posting.first_date} ~ ${posting.last_date}`;
  const total = won(BigInt(posting.amount_krw));
  if (!window.confirm(`${entry.name}\n${range} · ${posting.count}회 · 합계 ${total}\n${ledgerScopeLabel(ledgerScope(state.me))}에 기록할까요?`)) return;
  let result;
  try {
    result = await api(`schedules/${entry.id}/post-through`, {
      method: "POST", data: {through_count: posting.through_count},
    });
    if (!Number.isInteger(result?.posted_count) || typeof result.amount_krw_exact !== "string") {
      throw new Error();
    }
  } catch (error) {
    if (error.status >= 400 && error.status < 500) throw error;
    throw new Error("기록 결과를 확인하지 못했습니다. 같은 회차로 다시 시도하거나 목록을 새로고침해 주세요.");
  }
  const message = result.posted_count
    ? `${result.posted_count}건 (${won(BigInt(result.amount_krw_exact))})을 기록했습니다.`
    : "확인한 회차는 이미 기록됐습니다.";
  try {
    await readTemplates("schedules");
  } catch {
    return message + " 목록을 새로고침해 현재 회차를 확인해 주세요.";
  }
  return message;
}

function scheduleStatus(entry) {
  const status = node("div", undefined, "schedule-status");
  const next = entry.next_date
    ? `다음 기록일 ${entry.next_date} · ${won(entry.next_amount_krw)}`
    : "일정 완료";
  status.append(node("strong", next));
  if (entry.due_count) status.append(node("small", `기록 대기 ${entry.due_count}회`));

  const history = entry.posted_history;
  const savedCount = history?.count ?? entry.posted_count;
  status.append(node("small", `장부에 저장됨 ${savedCount}회${entry.count ? ` / 전체 ${entry.count}회` : ""}`));
  if (history?.latest) {
    const {transaction_date, scheduled_date, amount_krw} = history.latest;
    const scheduled = transaction_date === scheduled_date ? "" : ` (예정일 ${scheduled_date})`;
    status.append(node("small", `최근 기록 ${transaction_date} · ${won(amount_krw)}${scheduled}`));
  }
  const deletedCount = entry.posted_count - savedCount;
  if (deletedCount > 0) status.append(node("small", `장부에서 삭제됨 ${deletedCount}회`));
  return status;
}

async function readTemplates(key) {
  const schedule = key === "schedules";
  await readList(key, key, results => {
    const entries = results.map(entry => {
      const actions = [];
      let hint = entryHint(entry);
      if (schedule) {
        if (entry.posting && entry.author_id === state.me.id) {
          actions.push(action("도래한 거래 기록", () => postSchedule(entry, entry.posting)));
        } else if (entry.due_count && entry.author_id !== state.me.id) {
          hint += " · 작성자가 기록할 수 있습니다.";
        } else if (entry.due_count && entry.posting === undefined) {
          hint += " · 서버를 업데이트하면 이 회차를 기록할 수 있습니다.";
        }
      } else {
        const link = node("a", "이 거래 입력", "chip");
        link.href = ledgerUrl(ledgerScope(state.me), {preset: entry.id});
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
      const row = item(entry.name, hint, actions);
      if (schedule) row.firstElementChild.append(scheduleStatus(entry));
      return row;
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

onSubmit("leave-form", async (form, data) => {
  form.reset();
  if (!window.confirm("이 가구에서 나갈까요? 모든 기기에서 로그아웃됩니다.")) return;
  await api("me/leave", {method: "POST", data: {password: data.password, confirm: true}});
  clearSession();
  signalLedgerSessionChange();
  showNotice("가구에서 나왔습니다. 다시 참여하려면 새 초대 코드가 필요합니다.");
});

onSubmit("recover-form", async (form, data) => {
  await api("auth/recover", {method: "POST", data});
  form.reset();
  signalLedgerSessionChange();
  return "비밀번호를 재설정했습니다. 가계부에서 새 비밀번호로 로그인하세요.";
});

const loads = {
  exchange: () => state.exchangeBusy ? Promise.resolve() : readImportHistory(),
  budgets: () => Promise.all([readBudgets(), readCategories()]),
  schedules: () => Promise.all([readTemplates("schedules"), readCategories()]),
  presets: () => Promise.all([readTemplates("presets"), readCategories()]),
  categories: readCategories,
  account: readMembers
};

function showSection() {
  const scope = ledgerScope(state.me);
  const personal = scope === "personal";
  const fragment = location.hash.slice(1);
  const requested = sections.includes(fragment) ? fragment : "exchange";
  if (state.active === "account" && requested !== "account") {
    $("new-code").textContent = "";
    $("code-form").reset();
    $("leave-form").reset();
  }
  if (state.active === "recover" && requested !== "recover") $("recover-form").reset();
  state.active = state.ready ? requested : "";
  $("tabs").hidden = !state.me;
  $("assets-link").hidden = !state.me;
  for (const id of sections) $(id).hidden = !(state.active === id && (state.me || id === "recover"));
  for (const link of tabs) {
    if (link.hash === "#account") link.textContent = personal ? "계정" : "계정·가족";
    if (state.active === link.hash.slice(1)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const id of ["budget-form", "category-form"]) $(id).hidden = state.me?.role !== "owner";
  $("account-heading").textContent = personal ? "계정" : "계정·가족";
  $("members-list").hidden = personal;
  $("leave-form").hidden = personal || state.me?.role !== "member";
  $("owner-leave-info").hidden = personal || state.me?.role !== "owner";
  if (!state.ready) return;
  showNotice();
  if (!state.me && requested !== "recover") showNotice("장부 도구를 사용하려면 가계부에서 로그인해 주세요.");
  if (state.me && loads[requested] && !(personal && requested === "account")) {
    loads[requested]().catch(error => { if (requested === state.active) showNotice(error.message, true); });
  }
}

window.addEventListener("hashchange", showSection);
window.addEventListener("focus", checkSession);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") checkSession();
});
installLedgerRestoreGuard({getProfile: () => state.me, onChanged: restartSession});
window.addEventListener("pagehide", () => {
  $("new-code").textContent = "";
  $("code-form").reset();
  $("leave-form").reset();
  $("recover-form").reset();
});
showSection();
try {
  state.me = await api("me");
  const requested = requestedLedgerScope();
  if (requested && requested !== ledgerScope(state.me)) {
    const userId = state.me.id;
    switchingScope = true;
    try {
      const profile = await api("me/ledger", {method: "POST", data: {scope: requested}});
      if (!ledgerContext(profile) || profile.id !== userId || profile.ledger_scope !== requested) {
        throw new Error("장부 전환을 확인하지 못했습니다. 다시 시도해 주세요.");
      }
      state.me = profile;
      signalLedgerSessionChange();
    } finally { switchingScope = false; }
  }
  const scope = ledgerScope(state.me);
  const personal = scope === "personal";
  $("household").textContent = personal ? ledgerScopeLabel(scope) : state.me.household_name;
  shopping.setEnabled(!personal);
  $("ledger-back").href = ledgerUrl(scope);
  $("schedules-scope").textContent = ledgerScopeLabel(scope);
  $("destination").textContent = personal ? "가져올 장부 · 내 장부" : `가져올 장부 · 공동 생활비 (${state.me.household_name})`;
  $("destination-visibility").textContent = ledgerScopeVisibility(scope);
  if (personal) $("export-note").textContent = "내 장부의 거래를 내려받습니다.";
} catch (error) {
  if (error.status !== 401) {
    clearSession();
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
