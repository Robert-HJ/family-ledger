import {
  applyLedgerContext, installLedgerRestoreGuard, ledgerContext, ledgerContextChanged, ledgerScope,
  ledgerScopeLabel, ledgerScopeVisibility, readLedgerAmounts, requestedLedgerScope, signalLedgerSessionChange, validLedgerMonth
} from "./session.js";
import {mountShopping} from "./shopping.js";

const $ = (id) => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const shown = (id, visible) => { $(id).hidden = !visible; };
const el = (tag, value, css) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  if (css) node.className = css;
  return node;
};
const kindNames = { expense: "지출", income: "수입", refund: "환불", transfer: "이체", card_payment: "카드 납부" };
const presets = {
  expense: ["식비", "생활용품", "주거·공과금", "교통", "건강", "교육·돌봄", "문화·여가", "의류·미용", "경조·선물", "세금·보험", "기타"],
  income: ["급여", "사업", "이자", "기타"]
};
const formatter = new Intl.NumberFormat("ko-KR");
const signedCalendarAmount = new Intl.NumberFormat("ko-KR", { signDisplay: "exceptZero" });
const compactCalendarAmount = new Intl.NumberFormat("ko-KR", {
  notation: "compact", maximumSignificantDigits: 3, signDisplay: "exceptZero"
});
const won = (n) => formatter.format(n) + "원";
function showMetric(id, value) {
  $(id).replaceChildren(formatter.format(value), el("span", "원", "metric-unit"));
}
function today() {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
  const get = k => parts.find(p => p.type === k).value;
  return [get("year"), get("month"), get("day")].join("-");
}
const transfer = kind => kind === "transfer" || kind === "card_payment";
const state = {
  me: null, month: today().slice(0, 7), entries: [], categories: null, members: [], assetOptions: new Map(), view: "list", section: "ledger",
  filterDate: "", filterCategory: null, edit: null, openedEntry: null, refundSource: null, entryTags: [],
  clientId: null, fetchId: 0, membersFetchId: 0, registration: false, session: 0
};
let saving = false;
let entryConflict = null;
let monthRequest = null;
let monthCloseSelection = null;
let monthCloseFetchId = -1;
let categoryRequest = null;
let assetOptionsRequest = null;
let contextProbe = null;
let restarting = false;
let switchingScope = false;
let foregroundTimer = 0;
let foregroundHandled = false;
let entryOpener = null;
let entryReturnId = null;
let originalRequest = null;
let entryPresets = [];
let presetRequest = null;
let signupCheckEmail = "";
let signupLoginEmail = "";
const favoriteRequests = new Map();
const shopping = mountShopping({api, clientId, section: $("shopping-section"),
  openList: () => { switchSection("shopping"); $("shopping-nav").focus(); },
  container: $("shopping-notifications-slot"), fallbackFocus: () => $("shopping-nav")});
function message(id, value) {
  text(id, value);
  shown(id, Boolean(value));
}
const changedSessionError = () => new Error("로그인 상태가 바뀌었습니다.");
const connectionError = () => Object.assign(
  new Error("서버에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요."), {status: 0}
);

async function api(path, options = {}) {
  if (restarting) throw changedSessionError();
  const session = state.session;
  const method = options.method || "GET";
  const headers = applyLedgerContext({Accept: "application/json"}, state.me);
  if (options.ifMatch) headers["If-Match"] = options.ifMatch;
  const init = { method, credentials: "same-origin", headers, redirect: options.redirect, signal: options.signal };
  if (method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    if (options.body !== undefined) init.body = JSON.stringify(options.body);
  }
  let res;
  try { res = await fetch("/api/" + path, init); }
  catch {
    if (session !== state.session) throw changedSessionError();
    throw connectionError();
  }
  if (session !== state.session) throw changedSessionError();
  if (ledgerContextChanged(res)) {
    if (!switchingScope || path === "me/ledger") restartLedger();
    throw changedSessionError();
  }
  const json = res.status === 204 ? null : options.readJson
    ? await options.readJson(res).catch(() => null)
    : await res.json().catch(() => null);
  if (session !== state.session) throw changedSessionError();
  if (res.ok) return json;
  const fallback = {
    400: "입력 내용을 확인해 주세요.", 401: "로그인이 필요하거나 로그인 정보가 맞지 않습니다.",
    403: "이 작업을 수행할 권한이 없습니다.", 404: "대상을 찾을 수 없습니다.",
    409: "이미 처리되었거나 다른 변경과 겹쳤습니다. 내역을 확인해 주세요.",
    410: "초대가 만료되었거나 이미 사용되었습니다.",
    422: "입력값 형식을 확인해 주세요.", 429: "요청이 너무 많습니다. 잠시 후 다시 시도하세요."
  };
  const error = new Error(typeof json?.detail === "string" ? json.detail : (fallback[res.status] || "요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요."));
  error.status = res.status;
  if (res.status === 401 && state.me) {
    resetSession();
    history.replaceState(null, "", "/");
    message("auth-error", "로그인이 만료됐습니다. 다시 로그인해 주세요.");
  }
  throw error;
}
function showAuth() {
  shown("loading", false); shown("workspace", false); shown("main-nav", false); shown("logout", false); shown("auth", true);
}
function resetSession() {
  state.session++; state.fetchId++; state.me = null; state.entries = []; state.categories = null; state.members = [];
  shopping.setEnabled(false);
  shopping.setPaused(false);
  state.assetOptions.clear();
  state.month = today().slice(0, 7); state.view = "list"; state.section = "ledger"; clearFocus();
  state.edit = null; state.openedEntry = null; state.refundSource = null; state.entryTags = []; state.clientId = null;
  clearRefundOriginal(); entryReturnId = null;
  setEntryConflict(null);
  entryPresets = []; presetRequest = null; favoriteRequests.clear();
  for (const id of ["preset-picker", "categories", "accounts", "counter-accounts", "entry-payer", "entry-tags"]) {
    $(id).replaceChildren();
  }
  for (const id of ["house-title", "out-total", "in-total", "transfer-total"]) text(id, "");
  clearSpendingChart();
  clearAssetOverview();
  clearMonthClose();
  monthCloseSelection = null;
  $("month-close").open = false;
  clearMonthCloseLink();
  $("ledger-assets").href = "/assets/";
  $("ledger-budget").href = "/tools/#budgets";
  $("search").value = ""; $("kind-filter").value = "";
  $("workspace").inert = false; $("logout").disabled = false; setSaving(false);
  monthRequest = null; categoryRequest = null; assetOptionsRequest = null; entryOpener = null;
  resetForegroundRefresh();
  $("entry-list").replaceChildren(); $("category-list").replaceChildren(); $("calendar-grid").replaceChildren(); $("members").replaceChildren();
  $("invite-code").value = ""; shown("invite-panel", false); $("entry-form").reset();
  if ($("entry-dialog").open) $("entry-dialog").close();
  shown("entry-dialog", true);
  $("auth-form").reset(); setRegistration(false); showAuth();
}
function restartLedger() {
  if (restarting) return;
  restarting = true;
  resetSession();
  shown("auth", false);
  shown("loading", true);
  location.replace("/");
}

function checkLedgerContext(signalled = false) {
  if (restarting || switchingScope || $("logout").disabled) return;
  const session = state.session;
  if (contextProbe?.session === session) {
    if (signalled) contextProbe.repeat = true;
    return contextProbe.task;
  }
  const expected = ledgerContext(state.me);
  if (!expected && (!signalled || $("auth").hidden || $("auth-submit").disabled ||
      $("email").value || $("password").value)) return;
  const probe = {session, repeat: false};
  contextProbe = probe;
  probe.task = api("me").then(current => {
    if (session === state.session && ledgerContext(current) !== expected) restartLedger();
  }).catch(() => {
    // The authenticated request handles expired and changed sessions.
  }).finally(() => {
    if (contextProbe !== probe) return;
    contextProbe = null;
    if (probe.repeat) checkLedgerContext(true);
  });
  return probe.task;
}

installLedgerRestoreGuard({
  getProfile: () => state.me, onChanged: restartLedger, onAnonymousSignal: () => checkLedgerContext(true),
});

function clearAuthFeedback() {
  signupCheckEmail = "";
  $("signup-check").type = "button";
  shown("signup-check", false);
  $("auth-submit").classList.replace("secondary", "primary");
  text("auth-submit", state.registration ? "계정 만들기" : "로그인");
  message("auth-error", "");
}
function setRegistration(on) {
  state.registration = on;
  signupLoginEmail = "";
  $("email").readOnly = false;
  text("auth-title", on ? "계정 만들기" : "로그인");
  text("auth-intro", on ? "새 장부를 만들거나 가족의 초대로 참여하세요." : "가족과 함께 쓰는 가계부에 로그인하세요.");
  text("auth-switch", on ? "이미 계정이 있나요? 로그인" : "처음이신가요? 계정 만들기");
  $("password").autocomplete = on ? "new-password" : "current-password";
  $("password").minLength = on ? 8 : 1;
  shown("registration", on);
  $("person-name").disabled = !on; $("person-name").required = on;
  updateJoinFields(); clearAuthFeedback();
}
function updateJoinFields() {
  const invite = $("join-type").value === "invite";
  for (const [id, field, selected] of [["house-name", "house-name-field", !invite], ["join-code", "join-code-field", invite]]) {
    $(id).disabled = !state.registration || !selected; $(id).required = !$(id).disabled; shown(field, selected);
  }
}
async function selectLedgerScope(scope) {
  const profile = await api("me/ledger", {method: "POST", body: {scope}});
  if (!ledgerContext(profile) || profile.id !== state.me?.id || profile.ledger_scope !== scope) {
    throw new Error("장부 전환을 확인하지 못했습니다. 다시 시도해 주세요.");
  }
  return profile;
}

async function enter(me) {
  state.me = me; const session = ++state.session;
  const url = new URL(location.href);
  const openMonthClose = url.hash === "#month-close";
  const requested = requestedLedgerScope();
  let scopeError = "";
  if (requested && requested !== ledgerScope(me)) {
    switchingScope = true;
    try {
      state.me = await selectLedgerScope(requested);
      signalLedgerSessionChange();
    } catch (error) { scopeError = error.message; }
    finally { switchingScope = false; }
  }
  if (session !== state.session) return;
  const month = url.searchParams.get("month");
  if (!scopeError && validLedgerMonth(month)) state.month = month;
  if (url.searchParams.has("scope")) {
    url.searchParams.delete("scope");
    if (scopeError) {
      url.searchParams.delete("month");
      url.searchParams.delete("preset");
      if (openMonthClose) url.hash = "";
    }
    history.replaceState(null, "", url);
  }
  const scope = ledgerScope(state.me);
  const personal = scope === "personal";
  $("auth-form").reset(); setRegistration(false);
  text("house-title", personal ? ledgerScopeLabel(scope) : state.me.household_name);
  text("ledger-visibility", ledgerScopeVisibility(scope));
  text("entry-visibility", `${ledgerScopeLabel(scope)} · ${ledgerScopeVisibility(scope)}`);
  shown("ledger-import", personal);
  shown("members-nav", !personal);
  shown("shopping-nav", !personal);
  shown("shared-scope", state.me.shared_available !== false);
  for (const button of $("ledger-scope-bar").querySelectorAll("button[data-scope]")) {
    button.setAttribute("aria-pressed", String(scope === button.dataset.scope));
  }
  shown("auth", false); shown("loading", false); shown("workspace", true); shown("main-nav", true); shown("logout", true); shown("tools-nav", true);
  const openShopping = !personal && url.hash === "#shopping";
  showSection(openShopping ? "shopping" : "ledger");
  if (url.hash === "#shopping") {
    url.hash = "";
    history.replaceState(null, "", url);
  }
  shopping.setEnabled(!personal);
  if (openShopping) $("shopping-nav").focus();
  $("kind-filter").value = ""; $("search").value = ""; setView("list"); message("notice", "");
  if (openMonthClose && !scopeError) $("month-close").open = true;
  fetchCategories();
  fetchMembers().catch(() => {});
  if (!openShopping) await loadMonth({focusClose: openMonthClose && !scopeError});
  if (scopeError && session === state.session) message("workspace-error", scopeError);
  if (session === state.session) await openLinkedPreset(session);
}

for (const button of $("ledger-scope-bar").querySelectorAll("button[data-scope]")) {
  button.addEventListener("click", async () => {
    const scope = button.dataset.scope;
    if (!state.me || scope === ledgerScope(state.me) || switchingScope || saving || $("entry-dialog").open) return;
    switchingScope = true;
    shopping.setPaused(true);
    const session = state.session;
    let profile;
    $("workspace").inert = true;
    $("logout").disabled = true;
    message("workspace-error", "");
    try {
      profile = await selectLedgerScope(scope);
    } catch (error) {
      if (session === state.session) message("workspace-error", error.message);
    } finally {
      switchingScope = false;
      if (!profile && session === state.session) {
        shopping.setPaused(false);
        $("workspace").inert = false;
        $("logout").disabled = false;
        button.focus();
      }
    }
    if (!profile || session !== state.session) return;
    const url = new URL(location.href);
    url.searchParams.set("month", state.month);
    history.replaceState(null, "", url);
    resetSession();
    const loaded = enter(profile);
    signalLedgerSessionChange();
    button.focus();
    await loaded;
  });
}
function showSignupUncertainty(email) {
  signupCheckEmail = email;
  message("auth-error", "가입 결과를 확인하지 못했습니다. 같은 이메일로 로그인해 확인해 주세요.");
  $("signup-check").type = "submit";
  shown("signup-check", true);
  $("auth-submit").classList.replace("primary", "secondary");
  text("auth-submit", "가입 다시 시도");
  $("signup-check").focus();
}
function validAuthProfile(profile, email) {
  // The server owns Unicode case folding. Only compare the local canonical form for ASCII email.
  const asciiEmail = /^[\x00-\x7f]+$/.test(email);
  return ledgerContext(profile) && profile.id.trim() && profile.household_id.trim() &&
    typeof profile.email === "string" && profile.email.trim() &&
    (!asciiEmail || profile.email === email.toLowerCase()) &&
    typeof profile.name === "string" && profile.name.trim() &&
    typeof profile.household_name === "string" && profile.household_name.trim() &&
    ["member", "owner"].includes(profile.role);
}
$("auth-switch").addEventListener("click", () => {
  if (signupLoginEmail) $("email").value = signupLoginEmail;
  setRegistration(!state.registration);
});
$("join-type").addEventListener("change", updateJoinFields);
$("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (restarting || $("auth-submit").disabled) return;
  if (e.submitter === $("signup-check") && signupCheckEmail) {
    const email = signupCheckEmail;
    const sameEmail = $("email").value.trim() === email;
    setRegistration(false);
    signupLoginEmail = email;
    $("email").value = email;
    $("email").readOnly = true;
    if (!sameEmail) $("password").value = "";
    $("password").focus();
    text("auth-switch", "계정 만들기로 돌아가기");
    return;
  }
  clearAuthFeedback();
  const session = state.session;
  const register = state.registration;
  const invite = register && $("join-type").value === "invite";
  if (signupLoginEmail) $("email").value = signupLoginEmail;
  const body = { email: $("email").value.trim(), password: $("password").value };
  if (register) {
    const fields = [
      ["person-name", "name", "내 이름을 입력해 주세요."],
      invite ? ["join-code", "invite_code", "초대 코드를 입력해 주세요."] :
        ["house-name", "household_name", "가족 장부 이름을 입력해 주세요."],
    ];
    for (const [id, key, prompt] of fields) {
      body[key] = $(id).value.trim();
      if (!body[key]) {
        message("auth-error", prompt);
        $(id).focus();
        return;
      }
    }
  }
  $("auth-draft").disabled = true; $("auth-submit").disabled = true; $("auth-switch").disabled = true;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15000);
  try {
    const me = await api(register ? "auth/register" : "auth/login", {
      method: "POST", body, redirect: "error", signal: controller.signal
    });
    if (!validAuthProfile(me, body.email) || (register && me.role !== (invite ? "member" : "owner"))) {
      if (register) showSignupUncertainty(body.email);
      else message("auth-error", "로그인 결과를 확인하지 못했습니다. 다시 시도해 주세요.");
      return;
    }
    signalLedgerSessionChange();
    await enter(me);
  } catch (err) {
    if (session !== state.session) return;
    if (register && (err.status === 0 || err.status >= 500)) showSignupUncertainty(body.email);
    else if (invite && err.status === 410) {
      message("auth-error", err.message + " 장부 관리자에게 새 초대 코드를 받아 다시 시도해 주세요.");
      $("auth-draft").disabled = false;
      $("join-code").focus();
    } else if (err.status === 0 && controller.signal.aborted) {
      message("auth-error", "로그인 결과를 확인하지 못했습니다. 다시 시도해 주세요.");
    } else message("auth-error", err.message);
  }
  finally {
    clearTimeout(timeout);
    $("auth-draft").disabled = false; $("auth-submit").disabled = false; $("auth-switch").disabled = false;
  }
});
$("logout").addEventListener("click", async () => {
  if (!state.me || restarting || $("logout").disabled) return;
  const session = ++state.session;
  state.fetchId++;
  monthRequest = null;
  shopping.setPaused(true);
  $("logout").disabled = true;
  $("workspace").inert = true;
  try {
    await api("auth/logout", { method: "POST", body: {} });
    resetSession();
    history.replaceState(null, "", "/");
    signalLedgerSessionChange();
  } catch (err) {
    if (session === state.session) message("workspace-error", err.message);
  } finally {
    if (session === state.session) {
      $("logout").disabled = false;
      $("workspace").inert = false;
      shopping.setPaused(false);
    }
  }
});
function setPeriodLabel() {
  const [y, m] = state.month.split("-");
  text("period", y + "년 " + Number(m) + "월"); $("month").value = state.month;
  const url = new URL(location.href);
  if (url.searchParams.has("month") && url.searchParams.get("month") !== state.month) {
    url.searchParams.set("month", state.month);
    history.replaceState(null, "", url);
  }
}
function changeMonth(month) {
  if (!validLedgerMonth(month) || month === state.month) { setPeriodLabel(); return; }
  monthCloseSelection = null;
  state.month = month; clearFocus(); message("notice", ""); loadMonth();
}
function monthDate(month, offset, day) {
  const date = new Date(month + "-01T12:00:00Z");
  date.setUTCMonth(date.getUTCMonth() + offset, day);
  return date;
}
function nudge(step) {
  const date = monthDate(state.month, step, 1);
  changeMonth(date.toISOString().slice(0, 7));
}
$("month").addEventListener("change", () => changeMonth($("month").value));
$("prev-month").addEventListener("click", () => nudge(-1));
$("next-month").addEventListener("click", () => nudge(1));
$("current-month").addEventListener("click", () => changeMonth(today().slice(0, 7)));
$("refresh").addEventListener("click", () => {
  if (monthRequest?.month !== state.month) loadMonth();
});
function clearFocus() {
  state.filterDate = "";
  state.filterCategory = null;
  $("account-filter").length = 1;
}

function clearAssetOverview(status = "") {
  message("asset-overview-status", status);
  $("ledger-balances").replaceChildren();
  shown("ledger-balances", false);
  text("asset-cutoff", "");
  $("asset-cutoff").removeAttribute("datetime");
}

function ledgerCutoff(month) {
  const lastDate = monthDate(month, 1, 0).toISOString().slice(0, 10);
  const currentDate = today();
  return lastDate < currentDate ? lastDate : currentDate;
}

async function loadAssetOverview(request, quiet) {
  if (!quiet) clearAssetOverview("잔액을 불러오는 중…");
  const cutoff = ledgerCutoff(request.month);
  const current = () => request.id === state.fetchId && state.section === "ledger";
  const query = "?" + new URLSearchParams({as_of: cutoff});
  $("ledger-assets").href = "/assets/" + query;
  $("ledger-budget").href = "/tools/?" + new URLSearchParams({scope: ledgerScope(state.me), month: request.month}) + "#budgets";
  try {
    const result = await api("assets" + query, {readJson: readLedgerAmounts});
    if (!current()) return;
    const balances = result.assets
      .filter(asset => asset.configured && !asset.linked_bank_account)
      .sort((a, b) => Number(b.kind === "bank") - Number(a.kind === "bank"));
    const status = !balances.length ? "설정된 자산이 없습니다." : balances.length > 3 ? "다른 계좌의 잔액은 자산에서 볼 수 있어요." : "";
    const rows = balances.slice(0, 3).map(asset => {
      const credit = asset.kind === "credit_card";
      const row = el("div");
      row.append(el("dt", credit ? `${asset.name} 미납액` : asset.name),
        el("dd", won(credit ? asset.unpaid_krw : asset.balance_krw)));
      return row;
    });
    $("ledger-balances").replaceChildren(...rows);
    shown("ledger-balances", rows.length > 0);
    message("asset-overview-status", status);
    $("asset-cutoff").dateTime = result.as_of;
    text("asset-cutoff", `${result.as_of} 기준`);
  } catch {
    if (current()) clearAssetOverview("잔액을 불러오지 못했습니다.");
  }
}

async function loadMonth({quiet = false, keepViews = false, focusClose = false} = {}) {
  const request = {id: ++state.fetchId, month: state.month};
  monthRequest = request;
  if (!quiet) {
    setPeriodLabel(); message("workspace-error", "");
    if (!keepViews) {
      state.entries = []; renderViews(true);
      clearSpendingChart();
      for (const key of ["out-total","in-total","transfer-total"]) text(key, "—");
    }
    clearMonthClose("불러오는 중…");
  }
  const overview = loadAssetOverview(request, quiet);
  if ($("month-close").open) loadMonthClose(request, quiet);
  try {
    const query = new URLSearchParams({month: request.month, category_paths: "true"});
    const entries = await api("entries?" + query);
    if (request.id !== state.fetchId || request.month !== state.month || (quiet && state.section !== "ledger")) return;
    entries.sort((a,b) => b.transaction_date.localeCompare(a.transaction_date));
    const totals = entries.reduce(addToTotals, emptyTotals());
    showMetric("out-total", totals.expense);
    showMetric("in-total", totals.income);
    showMetric("transfer-total", totals.transfers);
    if (quiet && !$("spending-figure").hidden && $("workspace-error").hidden && JSON.stringify(entries) === JSON.stringify(state.entries)) return;
    const clearedCategory = state.filterCategory && !entries.some(item => belongsToCategory(item, state.filterCategory));
    if (clearedCategory) clearFocus();
    state.entries = entries;
    renderSpendingChart(request.month, entries);
    message("workspace-error", "");
    const focused = document.activeElement;
    renderViews(false);
    if (clearedCategory && ["clear-date", "account-filter"].includes(focused?.id)) {
      document.querySelector('[data-view="category"]').focus({preventScroll: true});
    } else if (quiet) restoreLedgerFocus(focused);
    refreshSharedEntry(request.month, entries);
  } catch(err) {
    if (!quiet && request.id === state.fetchId && state.me) {
      clearSpendingChart();
      renderViews(true); text("entry-list","거래를 불러오지 못했습니다."); message("workspace-error", err.message);
    }
  } finally {
    // On narrow screens balances and transactions both precede the deep-link target.
    if (focusClose) await overview;
    if (monthRequest === request) monthRequest = null;
  }
  if (focusClose && request.id === state.fetchId && state.section === "ledger" && location.hash === "#month-close") focusMonthClose();
}
function restoreLedgerFocus(previous) {
  if (!previous?.id || previous.isConnected || !state.me || state.section !== "ledger") return;
  const fallback = document.querySelector('[data-view][aria-pressed="true"]');
  ($(previous.id) || fallback)?.focus({preventScroll: true});
}
function canRefreshOnReturn() {
  return state.me && !switchingScope && state.section === "ledger" && document.visibilityState === "visible";
}
function resetForegroundRefresh() {
  foregroundHandled = false;
  clearTimeout(foregroundTimer);
  foregroundTimer = 0;
}
function refreshOnReturn() {
  if (foregroundHandled || !canRefreshOnReturn()) return;
  foregroundHandled = true;
  foregroundTimer = setTimeout(() => {
    foregroundTimer = 0;
    if (!canRefreshOnReturn() || saving || monthRequest?.month === state.month) return;
    loadMonth({quiet: true});
  }, 120);
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    checkLedgerContext();
    refreshOnReturn();
  }
  else resetForegroundRefresh();
});
window.addEventListener("blur", resetForegroundRefresh);
window.addEventListener("focus", () => {
  checkLedgerContext();
  refreshOnReturn();
});
function setView(view) {
  if (view !== state.view && (view === "calendar" || state.view === "calendar")) clearFocus();
  state.view = view;
  for (const node of document.querySelectorAll("[data-view]")) node.setAttribute("aria-pressed", String(node.dataset.view === view));
  shown("calendar-area", view === "calendar"); shown("category-area", view === "category");
  renderViews(false);
}
for (const node of document.querySelectorAll("[data-view]")) node.addEventListener("click", () => setView(node.dataset.view));
function renderViews(loading) {
  const list = state.view === "list" || (state.view === "calendar" && Boolean(state.filterDate));
  const focus = state.filterDate || state.filterCategory?.label;
  const category = state.view === "list" ? state.filterCategory : null;
  shown("ledger-list", list);
  shown("list-filters", state.view === "list");
  shown("date-filter", state.view === "list" && Boolean(focus));
  shown("category-review", Boolean(category));
  if (focus) text("clear-date", `${state.filterDate ? dateTitle(state.filterDate) : focus} ×`);
  if (category) {
    $("account-filter").disabled = loading;
    if (loading) text("category-subtotal", "—");
    else updateCategoryAccounts(category);
  }
  if (loading) {
    shown("filter-feedback", false);
    text("filter-count", "");
    for (const key of ["entry-list", "calendar-grid", "category-list"]) text(key, "불러오는 중…");
  } else {
    if (list) renderList();
    else $("entry-list").replaceChildren();
    if (state.view === "calendar") renderCalendar();
    if (state.view === "category") renderCategories();
  }
}
function empty(title, hint) {
  const box = el("div", undefined, "empty");
  box.append(el("strong",title)); if (hint) box.append(el("p",hint)); return box;
}
function dateTitle(iso) {
  const date = new Date(iso + "T12:00:00Z");
  return new Intl.DateTimeFormat("ko-KR",{month:"long",day:"numeric",weekday:"short",timeZone:"Asia/Seoul"}).format(date);
}
function entryTitle(item) {
  return item.memo || item.merchant || (transfer(item.kind) ? kindNames[item.kind] : item.category) || kindNames[item.kind];
}
function entryRow(item, inMonthClose = false) {
  const editable = item.author_id === state.me?.id;
  const canOpen = editable || item.kind === "expense" || item.original_entry_id || inMonthClose;
  const row = el(canOpen ? "button" : "div", undefined, `entry-row ${item.kind}${editable ? " edit" : ""}`);
  const kind = el("span", kindNames[item.kind], "entry-kind");
  const details = el("span",undefined,"entry-details");
  const route = transfer(item.kind) ? [item.account, item.counter_account].filter(Boolean).join(" → ") : item.account;
  const title = entryTitle(item);
  const payer = item.payer_id && item.payer_id !== item.author_id && item.payer_name ? `결제 ${item.payer_name}` : "";
  const tags = (item.tags ?? []).map(tag => `#${tag}`).join(" ");
  const meta = el("span", [title !== item.category && !transfer(item.kind) && item.category,
    title !== item.merchant && item.merchant, route, item.author_name, payer, tags, item.original_entry_id && "연결 환불"
  ].filter(Boolean).join(" · "), "entry-meta");
  const amount = el("span", won(item.amount_krw), "entry-value");
  const figure = el("span", undefined, "entry-figure");
  details.append(el("span", title, "entry-title"), meta);
  figure.append(amount, kind);
  row.append(details, figure);
  if (canOpen) {
    const prefix = inMonthClose ? "month-close-" : "";
    row.id = `${prefix}ledger-entry-${item.id}`;
    if (inMonthClose) row.dataset.monthCloseEntry = "true";
    row.type = "button";
    row.setAttribute("aria-label", `${title} ${editable ? "수정" : "보기"}`);
    for (const [suffix, part] of [["kind", kind], ["meta", meta], ["amount", amount]]) part.id = `${prefix}entry-${item.id}-${suffix}`;
    row.setAttribute("aria-describedby", `${kind.id} ${meta.id} ${amount.id}`);
    row.addEventListener("click", () => openEntry(item, null, row));
  }
  return row;
}
const isExpense = item => item.kind === "expense" || item.kind === "refund";
const expenseChange = item => (item.kind === "refund" ? -1n : 1n) * BigInt(item.amount_krw);
const emptyTotals = () => ({expense: 0n, income: 0n, transfers: 0n});

function addToTotals(totals, item) {
  if (isExpense(item)) totals.expense += expenseChange(item);
  else if (item.kind === "income") totals.income += BigInt(item.amount_krw);
  else if (transfer(item.kind)) totals.transfers += BigInt(item.amount_krw);
  return totals;
}

const monthCloseGroups = ["month-close-uncategorized", "month-close-cards", "month-close-budgets"];

function clearMonthClose(status = "") {
  for (const id of monthCloseGroups) {
    $(id).replaceChildren(...(status ? [el("p", status, "month-close-note")] : []));
  }
  text("month-close-cutoff", "");
  message("month-close-net", "");
  renderMonthCloseDetail(null);
}

function renderMonthCloseDetail(detail) {
  shown("month-close-detail", Boolean(detail));
  text("month-close-detail-title", detail?.title ?? "");
  message("month-close-detail-note", detail?.note ?? "");
  const list = $("month-close-entries");
  list.replaceChildren();
  if (!detail) return;
  if (detail.entries.length) appendEntryGroups(list, detail.entries, true);
  else list.append(el("p", detail.empty, "month-close-note"));
}

function renderMonthCloseAction(group, id, label, figure, detail, selections) {
  const button = el("button", undefined, "month-close-action");
  button.id = id;
  button.type = "button";
  button.setAttribute("aria-controls", "month-close-detail");
  button.setAttribute("aria-expanded", String(id === monthCloseSelection));
  const amount = el("span", figure, "month-close-figure");
  amount.id = `${id}-figure`;
  button.setAttribute("aria-labelledby", `${id}-label`);
  button.setAttribute("aria-describedby", amount.id);
  const title = el("strong", label);
  title.id = `${id}-label`;
  button.append(title, amount);
  button.addEventListener("click", () => {
    monthCloseSelection = monthCloseSelection === id ? null : id;
    for (const action of $("month-close").querySelectorAll(".month-close-action")) {
      action.setAttribute("aria-expanded", String(action.id === monthCloseSelection));
    }
    renderMonthCloseDetail(monthCloseSelection ? detail : null);
    if (monthCloseSelection) $("month-close-detail-title").focus();
  });
  group.append(button);
  selections.set(id, detail);
}

function budgetRows(spending, category) {
  if (!category) return spending;
  return spending.filter(item => item.report_category === category || item.report_group === category);
}

async function loadMonthClose(request, quiet) {
  if (monthCloseFetchId === request.id) return;
  monthCloseFetchId = request.id;
  if (!quiet) clearMonthClose("불러오는 중…");
  const current = () => request.id === state.fetchId && request.month === state.month && state.section === "ledger";
  const query = new URLSearchParams({month: request.month, as_of: ledgerCutoff(request.month)});
  try {
    const close = await api("month-close?" + query, {readJson: readLedgerAmounts});
    if (current()) renderMonthClose(close);
  } catch {
    if (!current()) return;
    monthCloseFetchId = -1;
    clearMonthClose("월말 점검을 불러오지 못했습니다.");
  }
}

function clearMonthCloseLink() {
  if (location.hash !== "#month-close") return;
  const url = new URL(location.href);
  url.hash = "";
  history.replaceState(null, "", url);
}

function focusMonthClose() {
  const summary = $("month-close").querySelector("summary");
  summary.focus({preventScroll: true});
  summary.scrollIntoView({block: "start"});
}

window.addEventListener("hashchange", () => {
  if (!state.me || state.section !== "ledger" || location.hash !== "#month-close") return;
  $("month-close").open = true;
  focusMonthClose();
});

$("month-close").addEventListener("toggle", () => {
  if (!$("month-close").open) clearMonthCloseLink();
  else if (state.me && state.section === "ledger") {
    loadMonthClose({id: state.fetchId, month: state.month}, false);
  }
});

function renderMonthClose({month, entries, assets, budgets}) {
  const spending = entries.filter(isExpense);
  const focused = document.activeElement;
  const selections = new Map();
  clearMonthClose();
  const net = spending.reduce((sum, item) => sum + expenseChange(item), 0n);
  message("month-close-net", `선택한 달 순지출 ${won(net)}`);
  const [uncategorizedGroup, cardsGroup, budgetsGroup] = monthCloseGroups.map($);

  const uncategorized = spending.filter(item => {
    const category = (item.report_category ?? item.category ?? "").trim();
    return !category || category === "미분류";
  });
  const label = `미분류 거래 ${uncategorized.length}건`;
  if (uncategorized.length) {
    const total = uncategorized.reduce((sum, item) => sum + expenseChange(item), 0n);
    renderMonthCloseAction(uncategorizedGroup, "month-close-review-uncategorized", label, `순지출 ${won(total)}`, {
      title: "이 달 미분류 거래", entries: uncategorized,
    }, selections);
  } else uncategorizedGroup.append(el("p", label, "month-close-note"));

  text("month-close-cutoff", `${assets.as_of} 기준`);
  const cards = assets.assets.filter(asset => asset.kind === "credit_card");
  cards.sort((a, b) => Number(b.unpaid_krw > 0) - Number(a.unpaid_krw > 0));
  if (!cards.length) cardsGroup.append(el("p", "확인할 신용카드가 없습니다.", "month-close-note"));
  const beforeMonth = assets.as_of < month + "-01";
  const coverage = beforeMonth ? `${assets.as_of} 기준일은 선택한 달이 시작되기 전입니다.`
    : `${assets.as_of}까지 이 달에 기록한 거래입니다.`;
  for (const card of cards) {
    const movements = entries.filter(item => item.transaction_date <= assets.as_of &&
      (item.account === card.name || (transfer(item.kind) && item.counter_account === card.name)));
    renderMonthCloseAction(cardsGroup, `month-close-review-card-${encodeURIComponent(card.name)}`, card.name,
      won(card.unpaid_krw), {
        title: `${card.name} · 이 달 카드 거래`,
        note: `${coverage} 미납액에는 기초잔액과 이전 달 거래가 반영될 수 있어요.`,
        entries: movements, empty: "선택한 달에 기준일까지 기록된 카드 거래가 없습니다.",
      }, selections);
  }

  if (!budgets.length) budgetsGroup.append(el("p", "이 달에 설정한 예산이 없습니다.", "month-close-note"));
  for (const budget of budgets) {
    const title = budget.category || "장부 전체";
    const remaining = budget.remaining_krw;
    const difference = remaining < 0 ? `초과 ${won(-remaining)}` : `남음 ${won(remaining)}`;
    renderMonthCloseAction(budgetsGroup, `month-close-review-budget-${budget.id}`, title,
      `한도 ${won(budget.amount_krw)} · 사용 ${won(budget.spent_krw)} · ${difference}`, {
        title: `${title} · 예산에 반영된 거래`, entries: budgetRows(spending, budget.category),
        empty: "이 달에 예산에 반영된 거래가 없습니다.",
      }, selections);
  }

  const selected = selections.get(monthCloseSelection);
  if (!selected) monthCloseSelection = null;
  renderMonthCloseDetail(selected);
  if ($("month-close").open) restoreLedgerFocus(focused);
  refreshSharedEntry(month, entries, true);
}

function reportPath(item) {
  if (typeof item.report_group === "string" && item.report_group &&
      typeof item.report_category === "string" && item.report_category) {
    return {group: item.report_group, category: item.report_category};
  }
  const original = item.category || "기타";
  return {group: original, category: original};
}

function belongsToCategory(item, filter) {
  if (!isExpense(item)) return false;
  const {group, category} = reportPath(item);
  return group === filter.group && (filter.category === null || category === filter.category);
}

function updateCategoryAccounts(category) {
  const select = $("account-filter");
  const selected = select.value;
  const accounts = new Set(state.entries.filter(item => belongsToCategory(item, category)).map(item => item.account));
  if (selected) accounts.add(selected);
  select.length = 1;
  for (const name of [...accounts].sort((a, b) => a.localeCompare(b, "ko"))) {
    const option = el("option", name); option.value = name; select.append(option);
  }
  select.value = selected;
}
function renderList() {
  const root = $("entry-list"); root.replaceChildren();
  const kind = $("kind-filter").value, needle = $("search").value.trim().toLocaleLowerCase();
  const amountQuery = /^[\d,]+(?:\s*원)?$/.test(needle) ? needle.replace(/[,\s원]/g, "") : "";
  const account = state.filterCategory ? $("account-filter").value : "";
  const focus = state.filterDate || state.filterCategory;
  const filtered = state.entries.filter(item => (!kind || item.kind === kind)
    && (!state.filterDate || state.filterDate === item.transaction_date)
    && (!state.filterCategory || belongsToCategory(item, state.filterCategory))
    && (!account || item.account === account)
    && (!needle || (amountQuery && String(item.amount_krw).includes(amountQuery))
      || [item.category, ...(state.filterCategory ? [item.report_group, item.report_category] : []),
      item.account, item.counter_account, item.memo, item.author_name, item.amount_krw,
      item.merchant, item.payer_name, ...(item.tags ?? []).map(tag => `#${tag}`)
    ].some(value => String(value ?? "").toLocaleLowerCase().includes(needle))));
  const showFilters = state.view === "list" && Boolean(needle || kind || focus);
  shown("filter-feedback", showFilters);
  text("filter-count", showFilters ? `거래 ${filtered.length.toLocaleString("ko-KR")}건` : "");
  if (state.filterCategory) text("category-subtotal", won(filtered.reduce((sum, item) => sum + expenseChange(item), 0n)));
  if (!filtered.length) {
    root.append(empty(state.filterDate ? "이날 기록한 거래가 없습니다."
      : focus || kind || needle ? "조건에 맞는 거래가 없습니다." : "이번 달에 기록한 거래가 없습니다."));
    return;
  }
  appendEntryGroups(root, filtered);
}

function appendEntryGroups(root, entries, inMonthClose = false) {
  let lastDay, group;
  for (const item of entries) {
    if (lastDay !== item.transaction_date) {
      lastDay = item.transaction_date;
      group = el("section", undefined, "day-group");
      const date = el("time", dateTitle(lastDay));
      date.dateTime = lastDay;
      const heading = el("h3");
      heading.append(date);
      group.append(heading);
      root.append(group);
    }
    group.append(entryRow(item, inMonthClose));
  }
}
$("search").addEventListener("input",renderList); $("kind-filter").addEventListener("change",renderList);
$("account-filter").addEventListener("change", renderList);
$("reset-filters").addEventListener("click", () => {
  clearFocus();
  $("search").value = "";
  $("kind-filter").value = "";
  renderViews(false);
  $("search").focus();
});
$("clear-date").addEventListener("click", () => {
  clearFocus(); renderViews(false); document.querySelector('[data-view="list"]').focus();
});
function focusCategory(category) {
  clearFocus(); state.filterCategory = category; $("kind-filter").value = ""; $("search").value = ""; setView("list");
  $("account-filter").focus();
}
function chooseCalendarDate(date) {
  state.filterDate = date === state.filterDate ? "" : date;
  state.filterCategory = null;
  $("kind-filter").value = "";
  $("search").value = "";
  renderViews(false);
  $("calendar-grid").querySelector(`time[datetime="${date}"]`)?.parentElement.focus({preventScroll: true});
}
function calendarAmount(amount, kind) {
  const exact = signedCalendarAmount.format(amount);
  const label = el("small", undefined, kind);
  label.title = exact;
  label.append(el("span", exact, "calendar-amount-full"),
    el("span", compactCalendarAmount.format(amount), "calendar-amount-compact"));
  return label;
}
function totalsByDate(entries) {
  const counts = new Map();
  for (const item of entries) {
    const values = counts.get(item.transaction_date) || {count: 0, ...emptyTotals()};
    values.count++;
    counts.set(item.transaction_date, addToTotals(values, item));
  }
  return counts;
}

function clearSpendingChart() {
  shown("spending-figure", false);
  $("spending-bars").replaceChildren();
  $("spending-bars").removeAttribute("aria-label");
  text("chart-peak", "");
  text("chart-last-day", "");
}

function renderSpendingChart(month, entries) {
  const days = monthDate(month, 1, 0).getUTCDate();
  const totals = totalsByDate(entries);
  const values = Array.from({length: days}, (_, i) =>
    totals.get(month + "-" + String(i + 1).padStart(2, "0"))?.expense ?? 0n);
  const high = values.reduce((max, value) => value > max ? value : max, 0n);
  const low = values.reduce((min, value) => value < min ? value : min, 0n);
  const span = high - low;
  const percent = magnitude => span ? Number(magnitude * 10000n / span) / 100 : 0;
  const bars = $("spending-bars");
  bars.style.setProperty("--zero-level", percent(-low) + "%");
  bars.replaceChildren(...values.map((value, i) => {
    const bar = document.createElement("i");
    bar.dataset.sign = value < 0n ? "negative" : value > 0n ? "positive" : "zero";
    bar.style.setProperty("--bar-height", percent(value < 0n ? -value : value) + "%");
    bar.title = `${i + 1}일 순지출 ${won(value)}`;
    return bar;
  }));
  const note = high > 0n ? `최대 지출일 · ${values.indexOf(high) + 1}일 ${won(high)}`
    : low < 0n ? `최대 순환불일 · ${values.indexOf(low) + 1}일 ${won(-low)}`
    : "이 달의 날짜별 순지출은 모두 0원입니다.";
  bars.setAttribute("aria-label", month + " 날짜별 순지출. " + note);
  text("chart-last-day", days + "일");
  text("chart-peak", note);
  shown("spending-figure", true);
}

$("chart-calendar").addEventListener("click", () => {
  setView("calendar");
  document.querySelector('[data-view="calendar"]').focus();
});

function renderCalendar() {
  const root = $("calendar-grid"); root.replaceChildren();
  const start = monthDate(state.month, 0, 1).getUTCDay(), days = monthDate(state.month, 1, 0).getUTCDate();
  const counts = totalsByDate(state.entries);
  const currentDate = today();
  for (const day of ["일","월","화","수","목","금","토"]) root.append(el("div",day,"weekday"));
  for (let i=0; i<start; i++) root.append(el("div","","blank-day"));
  for (let n=1; n<=days; n++) {
    const date = state.month + "-" + String(n).padStart(2,"0"), data = counts.get(date);
    const button = el("button",undefined,"day-button" + (date===currentDate ? " today" : "")); button.type = "button";
    button.id = `ledger-day-${date}`;
    const label = [dateTitle(date), data ? `거래 ${data.count}건` : "거래 없음"];
    if (data?.income) label.push(`수입 ${won(data.income)}`);
    if (data?.expense) label.push(`순지출 ${won(data.expense)}`);
    button.setAttribute("aria-label", label.join(", "));
    button.setAttribute("aria-pressed", String(date === state.filterDate));
    if (date === currentDate) button.setAttribute("aria-current", "date");
    const dt = el("time",String(n)); dt.dateTime=date; button.append(dt);
    if (data?.income) button.append(calendarAmount(data.income, "income"));
    if (data?.expense) button.append(calendarAmount(-data.expense, data.expense > 0n ? "expense" : "refund"));
    if (data && !data.income && !data.expense) button.append(el("small", `${data.count}건`));
    button.addEventListener("click",()=>chooseCalendarDate(date)); root.append(button);
  }
  for (let i = (start + days) % 7; i && i < 7; i++) root.append(el("div", "", "blank-day"));
}
function categoryButton(filter, title, amount, max) {
  const headline = filter.category === null;
  const button = el("button", undefined, headline ? "category-row" : "category-leaf");
  button.type = "button";
  button.id = headline ? `ledger-category-${filter.group}` : `ledger-subcategory-${JSON.stringify([filter.group, filter.category])}`;
  button.append(el("span", title), el("strong", won(amount)));
  if (headline) {
    const bar = el("progress");
    bar.max = max; bar.value = Math.abs(Number(amount));
    bar.setAttribute("aria-hidden", "true");
    button.append(bar);
  }
  button.addEventListener("click", () => focusCategory(filter));
  return button;
}

function renderCategories() {
  const root = $("category-list"); root.replaceChildren();
  const groups = new Map();
  for (const item of state.entries) {
    if (!isExpense(item)) continue;
    const {group, category} = reportPath(item);
    if (!groups.has(group)) groups.set(group, {total: 0n, breakdown: new Map()});
    const section = groups.get(group);
    const amount = expenseChange(item);
    section.total += amount;
    section.breakdown.set(category, (section.breakdown.get(category) ?? 0n) + amount);
  }
  if (!groups.size) { root.append(empty("집계할 지출이 없습니다.")); return; }
  const max = [...groups.values()].reduce((largest, {total}) => Math.max(largest, Math.abs(Number(total))), 1);
  const ordered = [...groups].sort(([, a], [, b]) => a.total > b.total ? -1 : a.total < b.total ? 1 : 0);
  for (const [group, {total, breakdown}] of ordered) {
    root.append(categoryButton({group, category: null, label: group}, group, total, max));
    const children = [...breakdown.keys()].filter(category => category !== group);
    if (!children.length) continue;
    const details = el("div", undefined, "category-breakdown");
    details.setAttribute("role", "group");
    details.setAttribute("aria-label", `${group} 상세 분류`);
    for (const category of children) {
      const prefix = group + " > ";
      const title = category.startsWith(prefix) ? category.slice(prefix.length) : category;
      details.append(categoryButton({group, category, label: category}, title, breakdown.get(category)));
    }
    if (breakdown.has(group)) {
      const direct = "대분류에 직접 기록";
      details.append(categoryButton({group, category: group, label: `${group} · ${direct}`}, direct, breakdown.get(group)));
    }
    root.append(details);
  }
}
function options(id, values) {
  const list = $(id); list.replaceChildren();
  for (const value of [...new Set(values.filter(Boolean))]) { const node = el("option"); node.value = value; list.append(node); }
}
function updateEntryCategories() {
  const familyKind = $("entry-kind").value === "income" ? "income" : "expense";
  const configured = state.categories?.filter(category => category.kind === familyKind && !category.archived)
    .map(category => category.path || category.name);
  options("categories", configured ?? presets[familyKind]);
}

async function fetchCategories() {
  const session = state.session;
  const request = api("categories");
  categoryRequest = request;
  try {
    const value = await request;
    if (session !== state.session || request !== categoryRequest || !Array.isArray(value)) return;
    state.categories = value;
    updateEntryCategories();
  } catch {
    // Keep the available suggestions and let the user continue writing.
  }
}

async function fetchAssetOptions() {
  const session = state.session;
  const request = api("assets/options");
  assetOptionsRequest = request;
  try {
    const choices = await request;
    if (session !== state.session || request !== assetOptionsRequest ||
        !choices || typeof choices !== "object" || Array.isArray(choices)) return;
    state.assetOptions = new Map(Object.entries(choices));
    if ($("entry-dialog").open) updateEntryAccounts();
  } catch {
    // Keep the available suggestions and let the user continue writing.
  }
}

function updateEntryAccounts(changedField) {
  const kind = $("entry-kind").value;
  const isTransfer = transfer(kind);
  if (!isTransfer && changedField) return;
  const source = $("entry-account").value.trim();
  const recipient = $("entry-counter").value.trim();
  const names = [...state.assetOptions.keys(), ...state.entries.flatMap(x => [x.account, x.counter_account]),
    "현금", "생활비 통장", "생활비 카드"];
  const allowsDebit = kind === "expense" || kind === "refund";
  const eligible = names.filter(name => allowsDebit || state.assetOptions.get(name) !== "debit_card");
  if (changedField !== "entry-account") {
    options("accounts", isTransfer ? eligible.filter(name => name !== recipient) : eligible);
  }
  if (changedField !== "entry-counter") {
    options("counter-accounts", isTransfer ? eligible.filter(name => name !== source) : []);
  }
}

function entryFields() {
  const kind = $("entry-kind").value, isTransfer = transfer(kind);
  shown("counter-field", isTransfer); shown("category-field", !isTransfer);
  $("entry-counter").required = isTransfer; $("entry-category").required = !isTransfer;
  text("account-label", isTransfer ? "출금 자산" : "결제수단");
  updateEntryCategories();
  updateEntryAccounts();
}
function clientId() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const nums = crypto.getRandomValues(new Uint8Array(16)); nums[6]=(nums[6]&15)|64; nums[8]=(nums[8]&63)|128;
  const parts = [...nums].map(v=>v.toString(16).padStart(2,"0")).join("");
  return [parts.slice(0,8),parts.slice(8,12),parts.slice(12,16),parts.slice(16,20),parts.slice(20)].join("-");
}
async function openLinkedPreset(session) {
  const url = new URL(location.href);
  const id = url.searchParams.get("preset");
  if (!id) return;
  url.searchParams.delete("preset");
  history.replaceState(null, "", url);
  try {
    const items = await api("presets");
    if (session !== state.session) return;
    const preset = items.find(item => item.id === id);
    if (!preset) { message("notice", "자주 쓰는 거래를 찾을 수 없습니다."); return; }
    openEntry(null, preset);
  } catch (error) {
    if (session === state.session) message("notice", error.message);
  }
}

async function loadEntryPresets() {
  const panel = $("entry-presets"), picker = $("preset-picker");
  if (!panel.open || panel.hidden || !$("entry-dialog").open) return;
  const session = state.session, draft = state.clientId;
  picker.disabled = true;
  picker.replaceChildren(new Option("선택하세요", ""));
  message("preset-picker-status", "불러오는 중…");
  const request = api("presets");
  presetRequest = request;
  const currentDraft = () => request === presetRequest && session === state.session && draft === state.clientId
    && $("entry-dialog").open && panel.open;
  try {
    const items = await request;
    if (!currentDraft()) return;
    entryPresets = items;
    for (const item of items) picker.add(new Option(`${item.name} · ${won(item.amount_krw)} · ${item.account}`, item.id));
    picker.disabled = !items.length;
    message("preset-picker-status", items.length ? "" : "등록된 자주 쓰는 거래가 없습니다.");
  } catch (error) {
    if (currentDraft()) message("preset-picker-status", error.message);
  }
}

$("entry-presets").addEventListener("toggle", loadEntryPresets);
$("preset-picker").addEventListener("change", () => {
  const preset = entryPresets.find(item => item.id === $("preset-picker").value);
  if (!preset || saving) return;
  const date = $("entry-date").value, draft = state.clientId;
  populateEntry(null, preset, null);
  $("entry-date").value = date;
  state.clientId = draft;
  $("entry-amount").focus();
});

$("save-preset").addEventListener("click", async () => {
  const item = state.openedEntry, session = state.session;
  if (!item || item.kind === "refund" || saving) return;
  const name = $("favorite-name").value.trim();
  message("preset-save-error", ""); message("preset-save-status", "");
  if (!name) { message("preset-save-error", "자주 쓰는 거래의 이름을 입력해 주세요."); $("favorite-name").focus(); return; }
  const body = {
    name, kind: item.kind, amount_krw: item.amount_krw, category: item.category, account: item.account,
    counter_account: item.counter_account || "", memo: item.memo, merchant: item.merchant ?? "", tags: item.tags ?? []
  };
  const signature = JSON.stringify([item.id, body]);
  body.client_id = favoriteRequests.get(signature) || clientId();
  favoriteRequests.set(signature, body.client_id);
  setSaving(true);
  try {
    await api("presets", {method: "POST", body});
    if (session === state.session) message("preset-save-status", "자주 쓰는 거래에 저장했습니다.");
  } catch (error) {
    if (session !== state.session) return;
    if (error.status === 410) favoriteRequests.delete(signature);
    message("preset-save-error", error.message);
  } finally { if (session === state.session) setSaving(false); }
});
$("favorite-name").addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault(); $("save-preset").click();
});

function updatePayerOptions(selected = $("entry-payer").value) {
  const payer = $("entry-payer");
  const origin = state.refundSource;
  const item = state.openedEntry;
  const linked = Boolean(origin || item?.original_entry_id);
  let defaultName = `나 (${state.me.name})`;
  if (linked) {
    const originPayer = origin?.payer_name || origin?.author_name;
    defaultName = originPayer ? `원거래 결제자 (${originPayer})` : "원거래 결제자";
  }
  const choices = [new Option(defaultName, "")];
  const members = state.members.filter(member => member.id !== state.me.id);
  if (linked) choices.push(new Option(`${state.me.name} (나)`, state.me.id));
  for (const member of members) choices.push(new Option(member.name, member.id));
  if (item?.payer_id && item.payer_id !== state.me.id && !choices.some(choice => choice.value === item.payer_id)) {
    choices.push(new Option(item.payer_name || "기존 결제자", item.payer_id));
  }
  payer.replaceChildren(...choices);
  payer.value = choices.some(choice => choice.value === selected) ? selected : "";
}

function draftTags() {
  const typed = $("entry-tag").value.split(",").map(tag => tag.trim().replace(/^#/, "").trim()).filter(Boolean);
  const tags = [...new Set([...state.entryTags, ...typed])];
  if (tags.length > 10 || tags.some(tag => [...tag].length > 40)) {
    $("entry-extra").open = true;
    $("entry-tag").focus();
    throw new Error("태그는 10개까지, 각 태그는 40자까지 입력할 수 있습니다.");
  }
  return tags;
}

function renderTags(readOnly = $("entry-fields").disabled) {
  const tags = state.entryTags.map((tag, index) => {
    const pill = el(readOnly ? "span" : "button", `#${tag}${readOnly ? "" : " ×"}`, "entry-tag");
    if (!readOnly) {
      pill.type = "button";
      pill.setAttribute("aria-label", `${tag} 태그 삭제`);
      pill.addEventListener("click", () => {
        state.entryTags.splice(index, 1);
        renderTags();
        $("entry-tag").focus();
      });
    }
    return pill;
  });
  $("entry-tags").replaceChildren(...tags);
}

function addTags() {
  message("entry-error", "");
  try {
    state.entryTags = draftTags();
    $("entry-tag").value = "";
    renderTags();
    $("entry-tag").focus();
  } catch (error) { message("entry-error", error.message); }
}

function defaultFavoriteName(item) {
  return [...(item.merchant || item.memo || entryTitle(item)).trim()].slice(0, 40).join("").trim();
}

function clearRefundOriginal() {
  originalRequest?.abort();
  originalRequest = null;
  shown("entry-original", false);
  $("entry-original").removeAttribute("aria-disabled");
  message("entry-link", "");
}

function describeOriginal(item) {
  return `원거래 ${item.transaction_date} · ${entryTitle(item)} · ${won(item.amount_krw)}`;
}

function showRefundOriginal(item, origin) {
  clearRefundOriginal();
  if (origin) message("entry-link", describeOriginal(origin));
  if (!item?.original_entry_id) return;
  shown("entry-original", true);
  message("entry-link", "원거래를 불러오는 중…");
  resolveRefundOriginal();
}

function changedRefundDraft(item) {
  const fields = {
    "entry-date": item.transaction_date, "entry-amount": String(item.amount_krw), "entry-memo": item.memo || "",
    "entry-merchant": item.merchant || "", "entry-payer": item.payer_id || "", "entry-tag": ""
  };
  return Object.entries(fields).some(([id, value]) => $(id).value !== value) ||
    JSON.stringify(state.entryTags) !== JSON.stringify(item.tags ?? []);
}

async function resolveRefundOriginal(open = false) {
  const id = state.openedEntry?.original_entry_id;
  if (!id || (open && saving) || originalRequest) return;
  const controller = new AbortController(), session = state.session;
  originalRequest = controller;
  $("entry-original").setAttribute("aria-disabled", "true");
  const current = () => originalRequest === controller && session === state.session &&
    $("entry-dialog").open && state.openedEntry?.original_entry_id === id;
  try {
    const original = await api("entries/" + encodeURIComponent(id), {signal: controller.signal});
    if (!current()) return;
    if (original?.id !== id || original.kind !== "expense") {
      message("entry-link", "원거래를 볼 수 없습니다.");
      return;
    }
    message("entry-link", describeOriginal(original));
    if (!open || saving) return;
    if (state.edit && changedRefundDraft(state.edit) &&
        !window.confirm("저장하지 않은 변경을 버리고 원거래를 볼까요?")) return;
    openOriginalPurchase(original);
  } catch (error) {
    if (current()) message("entry-link", [403, 404].includes(error.status) ? "원거래를 볼 수 없습니다."
      : "원거래를 불러오지 못했습니다. 다시 시도해 주세요.");
  } finally {
    if (originalRequest === controller) {
      originalRequest = null;
      $("entry-original").removeAttribute("aria-disabled");
    }
  }
}

function openOriginalPurchase(original) {
  const month = original.transaction_date.slice(0, 7);
  if (month !== state.month) monthCloseSelection = null;
  state.month = month;
  clearFocus(); message("notice", "");
  $("search").value = ""; $("kind-filter").value = "";
  entryOpener = null;
  entryReturnId = `ledger-entry-${original.id}`;
  populateEntry(original, null, null);
  $("dialog-title").focus();
  setView("list");
  loadMonth();
}

function populateEntry(item, preset, origin) {
  const readOnly = Boolean(item && item.author_id !== state.me.id);
  state.edit = readOnly ? null : item;
  state.openedEntry = item;
  state.refundSource = origin;
  state.entryTags = [...(item?.tags ?? preset?.tags ?? [])];
  state.clientId = item ? null : clientId();
  $("entry-form").reset();
  entryPresets = []; presetRequest = null;
  $("entry-presets").open = false;
  $("favorite-entry").open = false;
  shown("entry-presets", !item && !origin);
  shown("favorite-entry", Boolean(item && item.kind !== "refund"));
  $("favorite-name").value = item ? defaultFavoriteName(item) : "";
  message("preset-picker-status", ""); message("preset-save-status", ""); message("preset-save-error", "");
  text("dialog-title", origin ? "부분 환불 기록" : readOnly ? "거래 보기" : item ? "거래 수정" : "거래 입력");
  text("save-entry", item ? "변경 저장" : "저장");
  shown("save-entry", !readOnly);
  shown("delete-entry", Boolean(state.edit));
  shown("entry-refund", item?.kind === "expense");
  message("entry-error", "");
  setEntryConflict(state.edit && !entryWriteTag(state.edit) ? "unavailable" : null);
  renderEntryFields(preset);
  showRefundOriginal(item, origin);
}

function renderEntryFields(preset, preserveExtra = false) {
  const item = state.openedEntry, origin = state.refundSource;
  const readOnly = Boolean(item && !state.edit);
  const linked = Boolean(origin || item?.original_entry_id);
  const fields = item || preset || origin;
  $("entry-fields").disabled = readOnly;
  $("entry-kind").value = origin ? "refund" : fields?.kind || "expense";
  $("entry-kind").disabled = linked;
  const date = today();
  const defaultDate = state.filterDate || (date.startsWith(state.month) ? date : `${state.month}-01`);
  const refundDate = origin ? (state.filterDate >= origin.transaction_date ? state.filterDate : date) : "";
  $("entry-date").min = origin?.transaction_date || "";
  $("entry-date").value = origin ? (refundDate < origin.transaction_date ? origin.transaction_date : refundDate)
    : item?.transaction_date || defaultDate;
  const recordedAt = item?.recorded_at;
  const recordedLabel = recordedAt ? new Date(recordedAt).toLocaleString("ko-KR", {
    dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Seoul"
  }) + " (한국시간)" : "알 수 없음";
  message("entry-recorded", item ? `기록 시각 · ${recordedLabel}` : "");
  $("entry-category").readOnly = linked;
  $("entry-account").readOnly = linked;
  $("entry-category").value = fields?.category || "";
  $("entry-amount").value = origin ? "" : fields?.amount_krw ?? "";
  $("entry-account").value = fields?.account || "";
  $("entry-counter").value = fields?.counter_account || "";
  $("entry-memo").value = origin ? "" : fields?.memo || "";
  $("entry-merchant").value = origin ? "" : fields?.merchant || "";
  const hasDetails = Boolean($("entry-merchant").value || state.entryTags.length || (item?.payer_id && item.payer_id !== item.author_id));
  const extra = $("entry-extra");
  if (!preserveExtra || extra.hidden || !hasDetails) extra.open = hasDetails && !preset;
  shown("entry-extra", !readOnly || hasDetails);
  shown("entry-tag", !readOnly);
  shown("add-tag", !readOnly);
  updatePayerOptions(item?.payer_id || "");
  renderTags(readOnly);
  entryFields();
}

function refreshSharedEntry(month, entries, fromMonthClose = false) {
  const dialog = $("entry-dialog"), item = state.openedEntry;
  if (state.section !== "ledger" || !dialog.open || !item || state.edit || state.refundSource ||
      item.transaction_date.slice(0, 7) !== month) return;
  if (fromMonthClose !== (entryOpener?.dataset.monthCloseEntry === "true")) return;
  const latest = entries.find(entry => entry.id === item.id);
  if (!latest) {
    state.openedEntry = null;
    dialog.close();
    message("notice", "선택한 달에서 이 거래를 볼 수 없습니다.");
    return;
  }
  if (JSON.stringify(latest) === JSON.stringify(item)) return;

  const focused = document.activeElement;
  state.openedEntry = latest;
  state.entryTags = [...(latest.tags ?? [])];
  if (!$("favorite-entry").open && $("favorite-name").value === defaultFavoriteName(item)) {
    $("favorite-name").value = defaultFavoriteName(latest);
  }
  shown("favorite-entry", latest.kind !== "refund");
  shown("entry-refund", latest.kind === "expense");
  renderEntryFields(null, true);
  if (latest.original_entry_id !== item.original_entry_id) showRefundOriginal(latest, null);
  if (dialog.contains(focused) && focused.closest("[hidden]")) $("close-dialog").focus({preventScroll: true});
}

function openEntry(item = null, preset = null, opener = document.activeElement) {
  if (!state.me || saving || $("entry-dialog").open) return;
  entryOpener = opener;
  populateEntry(item, preset, null);
  $("entry-dialog").showModal();
  if (!item) $("entry-amount").focus();
  if (!item || (state.edit && !item.original_entry_id)) fetchCategories();
  fetchAssetOptions();
  fetchMembers().catch(() => {});
}

$("entry-refund").addEventListener("click", () => {
  if (saving || state.openedEntry?.kind !== "expense") return;
  populateEntry(null, null, state.openedEntry);
  $("entry-amount").focus();
});
$("entry-original").addEventListener("click", () => resolveRefundOriginal(true));
$("add-tag").addEventListener("click", addTags);
$("entry-tag").addEventListener("keydown", event => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  addTags();
});
$("entry-kind").addEventListener("change",entryFields);
for (const id of ["entry-account", "entry-counter"]) {
  $(id).addEventListener("input", () => updateEntryAccounts(id));
}
$("new-entry").addEventListener("click",()=>openEntry());
$("close-dialog").addEventListener("click",()=>{ if (!saving) $("entry-dialog").close(); });
$("entry-dialog").addEventListener("cancel",e=>{ if (saving) e.preventDefault(); });
$("entry-dialog").addEventListener("close", () => {
  clearRefundOriginal();
  if (entryReturnId) {
    ($(entryReturnId) || document.querySelector('[data-view][aria-pressed="true"]'))?.focus();
  } else restoreLedgerFocus(entryOpener);
  entryOpener = null;
  entryReturnId = null;
});
function setSaving(value) {
  saving = value;
  for (const id of ["save-entry", "delete-entry", "entry-refund", "save-preset"]) {
    $(id).disabled = saving || Boolean(entryConflict);
  }
  $("close-dialog").disabled = saving;
  $("entry-reload").disabled = saving;
}

function entryWriteTag(item) {
  const revision = item.revision;
  return typeof revision === "string" && /^[0-9a-f]{64}$/.test(revision) ? `"${revision}"` : null;
}

function setEntryConflict(conflict) {
  entryConflict = conflict;
  const notices = {
    stale: "처음 열었을 때와 거래 내용이 달라졌습니다. 최신 내용으로 바꾸면 지금 입력한 내용이 지워집니다.",
    unavailable: "이 화면의 거래가 최신 내용인지 확인할 수 없습니다. 최신 내용으로 바꾸면 지금 입력한 내용이 지워집니다.",
    gone: "이 거래를 찾을 수 없습니다. 입력한 내용은 창을 닫기 전에 복사할 수 있습니다."
  };
  message("entry-conflict", notices[conflict] || "");
  shown("entry-reload", Boolean(conflict && conflict !== "gone"));
  setSaving(saving);
}

function reportEntryRequestError(error) {
  const conflicts = {404: "gone", 412: "stale", 428: "unavailable"};
  const conflict = conflicts[error.status];
  if (!conflict) { message("entry-error", error.message); return; }
  setEntryConflict(conflict);
  loadMonth({quiet: true});
}

function finishEntryRequest(session) {
  if (session !== state.session) return;
  setSaving(false);
  if (entryConflict) $(entryConflict === "gone" ? "close-dialog" : "entry-reload").focus();
}

$("entry-reload").addEventListener("click", async () => {
  if (!state.me || restarting || saving || !state.edit || !entryConflict || entryConflict === "gone") return;
  const session = state.session, snapshot = state.edit;
  setSaving(true); message("entry-error", "");
  try {
    const latest = await api("entries/" + encodeURIComponent(snapshot.id));
    if (session !== state.session) return;
    if (latest?.id !== snapshot.id || !entryWriteTag(latest)) {
      message("entry-error", "최신 거래를 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.");
      return;
    }
    populateEntry(latest, null, null);
    $("entry-amount").focus();
    if (latest.transaction_date !== snapshot.transaction_date) {
      const selectDate = state.view === "calendar" || Boolean(state.filterDate);
      state.month = latest.transaction_date.slice(0, 7);
      clearFocus();
      if (selectDate) state.filterDate = latest.transaction_date;
      $("search").value = ""; $("kind-filter").value = "";
      await loadMonth();
    } else {
      await loadMonth({quiet: true});
    }
  } catch (error) {
    if (session === state.session) reportEntryRequestError(error);
  } finally {
    finishEntryRequest(session);
  }
});

$("entry-form").addEventListener("submit",async e=>{
  e.preventDefault();
  if (!state.me || restarting || saving || entryConflict || $("entry-fields").disabled) return;
  const session = state.session;
  message("entry-error","");
  const kind = $("entry-kind").value, isTransfer = transfer(kind);
  const amount = Number($("entry-amount").value.replaceAll(",",""));
  const account = $("entry-account").value.trim(), counter = $("entry-counter").value.trim();
  if (!Number.isSafeInteger(amount) || amount <= 0) { message("entry-error","금액은 1원 이상의 정수로 입력해 주세요."); return; }
  if (state.refundSource && amount > state.refundSource.amount_krw) { message("entry-error", "환불 금액은 원거래 금액 이하여야 합니다."); return; }
  if (!account || (!isTransfer && !$("entry-category").value.trim()) || (isTransfer && !counter)) { message("entry-error","분류와 결제수단, 이체 자산을 확인해 주세요."); return; }
  if (isTransfer && account===counter) { message("entry-error","서로 다른 두 자산을 선택하세요."); return; }
  const body = {
    transaction_date: $("entry-date").value, kind, amount_krw: amount, category: isTransfer ? kindNames[kind] : $("entry-category").value.trim(),
    account, counter_account: isTransfer ? counter : null, memo: $("entry-memo").value.trim()
  };
  const snapshot = state.edit;
  const ifMatch = snapshot ? entryWriteTag(snapshot) : undefined;
  if (snapshot && !ifMatch) { setEntryConflict("unavailable"); return; }
  const merchant = $("entry-merchant").value.trim();
  const payerId = $("entry-payer").value;
  let tags;
  try { tags = draftTags(); }
  catch (error) { message("entry-error", error.message); return; }
  if (merchant !== (snapshot?.merchant ?? "")) body.merchant = merchant;
  if (JSON.stringify(tags) !== JSON.stringify(snapshot?.tags ?? [])) body.tags = tags;
  const previousPayer = snapshot?.payer_id;
  const previousDefault = previousPayer === state.me.id && !snapshot?.original_entry_id;
  if (payerId !== (previousDefault ? "" : previousPayer ?? "")) body.payer_id = payerId || null;
  if (state.refundSource) body.original_entry_id = state.refundSource.id;
  if (!snapshot) body.client_id = state.clientId;
  setSaving(true);
  try {
    const saved = await api(snapshot ? "entries/" + encodeURIComponent(snapshot.id) : "entries",
      {method: snapshot ? "PATCH" : "POST", body, ifMatch});
    if (session !== state.session) return;
    const month = body.transaction_date.slice(0,7);
    const keepViews = state.view === "calendar" && state.month === month;
    $("entry-dialog").close(); state.month = month; clearFocus();
    if (state.view === "calendar") state.filterDate = body.transaction_date;
    $("search").value=""; $("kind-filter").value="";
    message("notice", snapshot ? "거래를 수정했습니다." : state.refundSource ? "부분 환불을 기록했습니다." : "거래를 저장했습니다.");
    await loadMonth({keepViews});
    if (session === state.session && state.section === "ledger" && state.view === "calendar"
        && state.filterDate === body.transaction_date) {
      const row = $(`ledger-entry-${saved.id}`);
      if (row) {
        row.focus({preventScroll: true});
        row.scrollIntoView({block: "nearest"});
      }
    }
  } catch (error) {
    if (session !== state.session) return;
    if (snapshot) reportEntryRequestError(error);
    else message("entry-error", error.message);
  } finally { finishEntryRequest(session); }
});
$("delete-entry").addEventListener("click",async()=>{
  const snapshot = state.edit;
  if (!state.me || restarting || !snapshot || saving || entryConflict) return;
  const ifMatch = entryWriteTag(snapshot);
  if (!ifMatch) { setEntryConflict("unavailable"); return; }
  if (!window.confirm("이 거래를 삭제할까요? 가족의 장부와 합계에 바로 반영됩니다.")) return;
  const session = state.session;
  setSaving(true); message("entry-error","");
  try {
    await api("entries/" + encodeURIComponent(snapshot.id), {method: "DELETE", ifMatch});
    $("entry-dialog").close(); message("notice","거래를 삭제했습니다."); await loadMonth();
  } catch (error) {
    if (session === state.session) reportEntryRequestError(error);
  } finally { finishEntryRequest(session); }
});
function showSection(name) {
  state.section = name;
  const ledger = name === "ledger";
  for (const [id, section] of [["ledger-nav", "ledger"], ["members-nav", "family"], ["shopping-nav", "shopping"]]) {
    const active = name === section;
    $(id).classList.toggle("active", active);
    if (active) $(id).setAttribute("aria-current", "page");
    else $(id).removeAttribute("aria-current");
  }
  shown("ledger-section", ledger);
  shown("family-section", name === "family");
  shown("shopping-section", name === "shopping");
  shown("ledger-scope-bar", ledger || name === "shopping");
  shown("ledger-visibility", ledger || name === "shopping");
  shown("ledger-controls", ledger);
  shopping.setOpen(name === "shopping");
}
function switchSection(name) {
  if (!state.me || switchingScope || $("logout").disabled || (name !== "ledger" && ledgerScope(state.me) === "personal")) return;
  showSection(name);
  message("notice",""); message("workspace-error","");
  if (name === "ledger") loadMonth();
  if (name === "family") loadMembers();
}
$("ledger-nav").addEventListener("click",()=>switchSection("ledger"));
$("members-nav").addEventListener("click",()=>switchSection("family"));
$("shopping-nav").addEventListener("click",()=>switchSection("shopping"));
async function fetchMembers() {
  const session = state.session;
  const request = ++state.membersFetchId;
  const members = await api("members");
  if (session !== state.session || request !== state.membersFetchId) return;
  state.members = members;
  if ($("entry-dialog").open) updatePayerOptions();
  return members;
}
async function loadMembers() {
  const session=state.session;
  shown("create-invite",state.me?.role==="owner"); text("members","불러오는 중…");
  try {
    const members = await fetchMembers();
    if (!members || session !== state.session || state.section !== "family") return;
    const ul = $("members"); ul.replaceChildren();
    for (const person of members) {
      const li=el("li"); li.append(el("strong",person.name),el("span",(person.role==="owner"?"관리자":"구성원")+(String(person.id)===String(state.me.id)?" · 나":""),"entry-meta")); ul.append(li);
    }
  } catch(err) { if (session===state.session) { text("members",""); message("workspace-error",err.message); } }
}
$("create-invite").addEventListener("click",async()=>{
  const session=state.session; $("create-invite").disabled=true; message("workspace-error","");
  try {
    const invite=await api("invites",{method:"POST",body:{}});
    if (session!==state.session) return;
    $("invite-code").value=invite.code; shown("invite-panel",true); $("invite-code").select();
  } catch(err) { if (session===state.session) message("workspace-error",err.message); }
  finally { $("create-invite").disabled=false; }
});
$("copy-code").addEventListener("click",async()=>{
  try { await navigator.clipboard.writeText($("invite-code").value); message("notice","초대 코드를 복사했습니다."); }
  catch { $("invite-code").select(); message("notice","코드를 선택했습니다. 복사해 주세요."); }
});
async function start() {
  setRegistration(false);
  try { await enter(await api("me")); }
  catch(err) {
    showAuth();
    if (err.status!==401) message("auth-error",err.message);
  }
}
start();
