import {
  applyLedgerContext, installLedgerRestoreGuard, ledgerContext, ledgerContextChanged, ledgerScope, ledgerScopeLabel, readLedgerAmounts
} from "/session.js";
import {mountContributions} from "./contributions.js";
import {createCardStatements} from "./statements.js";
import {mountShopping} from "/shopping.js";

const byId = id => document.getElementById(id);
const kinds = { cash: "현금", bank: "은행 계좌", savings: "저축", credit_card: "신용카드", debit_card: "체크카드" };
const assetKind = asset => asset?.linked_bank_account ? "debit_card" : asset?.kind;
const formatter = new Intl.NumberFormat("ko-KR");
const won = amount => formatter.format(amount) + "원";

const dialog = byId("settings");
const settings = byId("settings-form");
const dateField = byId("as-of");
const reconciliationAsset = byId("reconciliation-asset");
const reconciliationAmount = byId("reconciliation-amount");
let isOwner = false;
let profile = null;
let restarting = false;
let selectedDate = null;
let balanceDate = null;
let requestNumber = 0;
let displayedAssets = [];
const contributions = mountContributions({api, refreshBalances: () => loadBalances(selectedDate), won});
const cardStatements = createCardStatements(api);
const shopping = mountShopping({
  api(path, {body, ...options}) {
    if (body !== undefined) {
      options.body = JSON.stringify(body);
      options.headers = {"Content-Type": "application/json"};
    }
    return api(`/api/${path}`, options);
  },
  container: byId("shopping-notifications-slot"), fallbackFocus: () => byId("assets-back"),
});

function restartSession() {
  if (restarting) return;
  restarting = true;
  shopping.setEnabled(false);
  profile = null;
  isOwner = false;
  requestNumber++;
  displayedAssets = [];
  balanceDate = null;
  contributions.reset({discardPending: true});
  cardStatements.reset();
  renderReconciliation();
  if (dialog.open) dialog.close();
  settings.reset();
  byId("linked-bank").replaceChildren();
  byId("settings-error").textContent = "";
  byId("household").textContent = "";
  byId("asset-list").replaceChildren();
  byId("ledger").hidden = true;
  byId("add-asset").hidden = true;
  notice();
  location.replace("/");
}

function requireCurrentSession(subject) {
  if (restarting || subject !== profile) throw new Error("로그인한 계정이 바뀌었습니다.");
}

async function api(path, options = {}) {
  const subject = profile;
  requireCurrentSession(subject);
  if (!subject && path !== "/api/me") throw new Error("가계부에서 로그인해 주세요.");
  const headers = {Accept: "application/json", ...options.headers};
  applyLedgerContext(headers, subject);
  const response = await fetch(path, {...options, headers, credentials: "same-origin"});
  requireCurrentSession(subject);
  if (ledgerContextChanged(response) || (subject && response.status === 401)) {
    restartSession();
    requireCurrentSession(subject);
  }
  if (response.status === 204) return null;
  const result = await readLedgerAmounts(response);
  requireCurrentSession(subject);
  if (!response.ok) {
    const error = new Error(result.detail || "요청을 처리하지 못했습니다.");
    error.status = response.status;
    throw error;
  }
  return result;
}

async function checkSession() {
  const expected = ledgerContext(profile);
  if (!expected || restarting) return;
  try {
    if (ledgerContext(await api("/api/me")) !== expected) restartSession();
  } catch { /* A transient connection error does not discard the current draft. */ }
}

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function notice(text = "", isError = false) {
  const status = byId("notice");
  status.textContent = text;
  status.classList.toggle("error", isError);
}

function showError(error) {
  if (error.status === 401) {
    notice("로그인이 필요합니다.", true);
    byId("login-link").hidden = false;
    byId("ledger").hidden = true;
    byId("add-asset").hidden = true;
  } else {
    notice(error.message || "자산 잔액을 불러오지 못했습니다.", true);
  }
}

function movement(label, amount, sign, className) {
  const group = node("div");
  group.append(node("dt", label), node("dd", (amount > 0 ? sign : "") + won(amount), className));
  return group;
}

function assetRow(asset) {
  const row = node("li", undefined, "asset-row");
  const details = node("div");
  const kind = assetKind(asset);
  const description = kind === "debit_card"
    ? kinds.debit_card + " · 연결 계좌 " + asset.linked_bank_account
    : kinds[kind] ?? "종류 미설정";
  details.append(node("h3", asset.name), node("p", description, "asset-kind"));
  if (isOwner) {
    const edit = node("button", "설정", "text-button edit");
    edit.type = "button";
    edit.setAttribute("aria-label", asset.name + " 설정");
    edit.addEventListener("click", () => showSettings(asset));
    details.append(edit);
  }

  row.append(details);
  if (kind === "debit_card" && !asset.inflow_krw && !asset.outflow_krw) return row;

  const movements = node("dl", undefined, "movements");
  movements.append(
    movement("들어온 금액", asset.inflow_krw, "+", "incoming"),
    movement("나간 금액", asset.outflow_krw, "−", "outgoing"),
  );
  const total = node("div", undefined, "asset-total");
  total.append(
    node("small", kind === "debit_card" ? "연결 전 거래 잔액" : "잔액"),
    node("strong", won(asset.balance_krw), asset.balance_krw < 0 ? "debt" : ""),
  );
  if (asset.unpaid_krw !== null) {
    total.append(node("p", "미납액 " + won(asset.unpaid_krw), asset.unpaid_krw > 0 ? "debt" : ""));
  }
  row.append(movements, total);
  return row;
}

function clearReconciliationResult() {
  reconciliationAmount.removeAttribute("aria-invalid");
  byId("reconciliation-error").textContent = "";
  byId("reconciliation-status").textContent = "";
  byId("reconciliation-result").hidden = true;
  for (const field of ["ledger", "actual", "difference"]) {
    byId("reconciliation-" + field).textContent = "";
  }
}

function resetReconciliationAmount() {
  reconciliationAmount.value = "";
  clearReconciliationResult();
}

function syncReconciliationDate() {
  const current = balanceDate === dateField.value;
  byId("reconciliation-submit").disabled = !current;
  byId("reconciliation-pending").hidden = current;
}

function renderReconciliation() {
  const selected = reconciliationAsset.value;
  const eligible = displayedAssets.filter(asset => ["cash", "bank", "savings"].includes(assetKind(asset)));
  reconciliationAsset.replaceChildren(
    new Option("자산을 선택하세요", ""),
    ...eligible.map(asset => new Option(asset.name, asset.name)),
  );
  reconciliationAsset.value = eligible.some(asset => asset.name === selected) ? selected : "";
  byId("reconciliation-form").hidden = !eligible.length;
  byId("reconciliation-empty").hidden = Boolean(eligible.length);
  const date = byId("reconciliation-date");
  date.dateTime = balanceDate ?? "";
  date.textContent = balanceDate ? `${balanceDate} 기준` : "";
  resetReconciliationAmount();
  syncReconciliationDate();
}

byId("reconciliation-form").addEventListener("submit", event => {
  event.preventDefault();
  const asset = displayedAssets.find(item => item.name === reconciliationAsset.value);
  if (restarting || balanceDate !== dateField.value || !asset) return;
  clearReconciliationResult();
  const text = reconciliationAmount.value.trim();
  if (!/^-?(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text)) {
    reconciliationAmount.setAttribute("aria-invalid", "true");
    byId("reconciliation-error").textContent = "원 단위 정수로 입력하세요.";
    reconciliationAmount.focus();
    return;
  }
  const actual = BigInt(text.replaceAll(",", ""));
  const expected = BigInt(asset.balance_krw);
  const difference = actual - expected;
  const status = byId("reconciliation-status");
  status.classList.toggle("difference", difference !== 0n);
  byId("reconciliation-ledger").textContent = won(expected);
  byId("reconciliation-actual").textContent = won(actual);
  byId("reconciliation-difference").textContent = (difference > 0n ? "+" : "") + won(difference);
  byId("reconciliation-result").hidden = false;
  status.textContent = difference === 0n ? "잔액 일치" : "잔액 차이 있음";
});
reconciliationAsset.addEventListener("change", resetReconciliationAmount);
reconciliationAmount.addEventListener("input", clearReconciliationResult);
dateField.addEventListener("input", () => {
  resetReconciliationAmount();
  syncReconciliationDate();
});

async function loadBalances(cutoff, message = "") {
  const request = ++requestNumber;
  const query = cutoff ? "?" + new URLSearchParams({ as_of: cutoff }) : "";
  balanceDate = null;
  cardStatements.reset();
  resetReconciliationAmount();
  syncReconciliationDate();
  try {
    const result = await api("/api/assets" + query);
    if (request !== requestNumber) return;
    selectedDate = cutoff;
    dateField.value = result.as_of;
    balanceDate = result.as_of;
    displayedAssets = result.assets;
    renderReconciliation();
    byId("asset-list").replaceChildren(...result.assets.map(assetRow));
    byId("empty").hidden = result.assets.length > 0;
    byId("ledger").hidden = false;
    notice(message);
    await cardStatements.load(balanceDate);
  } catch (error) {
    if (request === requestNumber) showError(error);
  }
}

function showSettings(asset) {
  if (!isOwner || restarting) return;
  byId("settings-title").textContent = asset ? "자산 설정" : "자산 추가";
  byId("asset-name").value = asset?.name ?? "";
  byId("asset-name").readOnly = Boolean(asset);
  const kind = assetKind(asset);
  const kindField = byId("asset-kind");
  for (const option of kindField.options) {
    option.disabled = kind === "debit_card" ? option.value !== kind
      : option.value === "debit_card" && (asset?.configured || kind === "credit_card");
  }
  kindField.value = kind ?? "";
  byId("opening").value = asset?.opening_balance_krw ?? 0;
  byId("linked-bank").replaceChildren(
    new Option("은행 계좌를 선택하세요", ""),
    ...displayedAssets.filter(item => item.kind === "bank" && item.name !== asset?.name)
      .map(item => new Option(item.name, item.name)),
  );
  byId("linked-bank").value = asset?.linked_bank_account ?? "";
  updateKindFields();
  byId("settings-error").textContent = "";
  dialog.showModal();
  const firstField = kind === "debit_card" ? "linked-bank" : asset ? "asset-kind" : "asset-name";
  byId(firstField).focus();
}

function updateKindFields() {
  const debit = byId("asset-kind").value === "debit_card";
  const linked = byId("linked-bank");
  byId("linked-bank-field").hidden = !debit;
  byId("opening-field").hidden = debit;
  linked.disabled = !debit;
  byId("opening").disabled = debit;
  byId("asset-name-hint").textContent = debit
    ? "거래에 표시할 체크카드 이름을 입력하세요."
    : "기존 거래와 연결하려면 거래에 기록된 이름을 그대로 사용하세요.";
  byId("linked-bank-hint").textContent = linked.options.length > 1
    ? "연결 계좌 변경은 새 거래부터 적용됩니다."
    : "먼저 은행 계좌를 추가하세요.";
}

byId("date-form").addEventListener("submit", event => {
  event.preventDefault();
  loadBalances(dateField.value);
});
byId("today").addEventListener("click", () => loadBalances(null));
byId("add-asset").addEventListener("click", () => showSettings());
byId("cancel-settings").addEventListener("click", () => dialog.close());
byId("asset-kind").addEventListener("change", updateKindFields);
settings.addEventListener("submit", async event => {
  event.preventDefault();
  if (!isOwner || restarting) return;
  const name = byId("asset-name").value.trim();
  const errorText = byId("settings-error");
  if (!name) {
    errorText.textContent = "자산 이름을 입력하세요.";
    return;
  }
  if (!byId("asset-name").readOnly && displayedAssets.some(asset => asset.name === name && asset.configured)) {
    errorText.textContent = "같은 이름의 자산이 있습니다. 목록에서 해당 자산의 설정을 여세요.";
    return;
  }
  const button = byId("save-settings");
  button.disabled = true;
  errorText.textContent = "";
  try {
    const kind = byId("asset-kind").value;
    const body = { name, kind, opening_balance_krw: Number(byId("opening").value) };
    if (kind === "debit_card") {
      body.opening_balance_krw = 0;
      body.linked_bank_account = byId("linked-bank").value;
    }
    await api("/api/assets", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    dialog.close();
    await loadBalances(selectedDate, "자산 설정을 저장했습니다.");
    contributions.refreshOptions();
  } catch (error) {
    if (!restarting) errorText.textContent = error.message || "자산 설정을 저장하지 못했습니다.";
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  try {
    profile = await api("/api/me");
    isOwner = profile.role === "owner";
    byId("household").textContent = ledgerScope(profile) === "personal" ? ledgerScopeLabel("personal") : profile.household_name;
    shopping.setEnabled(ledgerScope(profile) === "shared");
    byId("add-asset").hidden = !isOwner;
    const date = new URLSearchParams(location.search).get("as_of");
    await loadBalances(/^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(date ?? "") ? date : null);
    if (!restarting && balanceDate) {
      contributions.load(profile, balanceDate);
      if (location.hash === "#reconciliation") byId("reconciliation").scrollIntoView();
      if (location.hash === "#contributions") byId("contributions").scrollIntoView();
      if (location.hash === "#card-statements") byId("card-statements").scrollIntoView();
    }
  } catch (error) {
    showError(error);
  }
}

window.addEventListener("focus", checkSession);
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") checkSession();
});
installLedgerRestoreGuard({getProfile: () => profile, onChanged: restartSession});
initialize();
