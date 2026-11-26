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
const won = (n) => formatter.format(n) + "원";
function today() {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date());
  const get = k => parts.find(p => p.type === k).value;
  return [get("year"), get("month"), get("day")].join("-");
}
const transfer = kind => kind === "transfer" || kind === "card_payment";
const state = {
  me: null, month: today().slice(0, 7), entries: [], categories: [], view: "list", section: "ledger",
  filterDate: "", filterCategory: "", edit: null, clientId: null, fetchId: 0, registration: false, session: 0
};
let saving = false;
function message(id, value) {
  text(id, value);
  shown(id, Boolean(value));
}
async function api(path, options = {}) {
  const method = options.method || "GET";
  const init = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
  if (method !== "GET") {
    init.headers["Content-Type"] = "application/json";
    if (options.body !== undefined) init.body = JSON.stringify(options.body);
  }
  let res;
  try { res = await fetch("/api/" + path, init); }
  catch { throw new Error("서버에 연결할 수 없습니다. 인터넷 연결을 확인해 주세요."); }
  const json = res.status === 204 ? null : await res.json().catch(() => null);
  if (res.ok) return json;
  const fallback = {
    400: "입력 내용을 확인해 주세요.", 401: "로그인이 필요하거나 로그인 정보가 맞지 않습니다.",
    403: "이 작업을 수행할 권한이 없습니다.", 404: "대상을 찾을 수 없습니다.",
    409: "이미 처리되었거나 다른 변경과 겹쳤습니다. 내역을 확인해 주세요.",
    422: "입력값 형식을 확인해 주세요.", 429: "요청이 너무 많습니다. 잠시 후 다시 시도하세요."
  };
  const error = new Error(typeof json?.detail === "string" ? json.detail : (fallback[res.status] || "요청을 처리하지 못했습니다. 잠시 후 다시 시도하세요."));
  error.status = res.status;
  if (res.status === 401 && state.me && !path.startsWith("auth/")) {
    resetSession();
    message("auth-error", "로그인이 만료됐습니다. 다시 로그인해 주세요.");
  }
  throw error;
}
function showAuth() {
  shown("loading", false); shown("workspace", false); shown("main-nav", false); shown("logout", false); shown("auth", true);
}
function resetSession() {
  state.session++; state.fetchId++; state.me = null; state.entries = []; state.categories = [];
  state.month = today().slice(0, 7); state.view = "list"; state.section = "ledger"; state.filterDate = ""; state.filterCategory = "";
  state.edit = null; state.clientId = null;
  $("entry-list").replaceChildren(); $("category-list").replaceChildren(); $("calendar-grid").replaceChildren(); $("members").replaceChildren();
  $("invite-code").value = ""; shown("invite-panel", false); $("entry-form").reset();
  if ($("entry-dialog").open) $("entry-dialog").close();
  $("auth-form").reset(); setRegistration(false); showAuth();
}
function setRegistration(on) {
  state.registration = on;
  text("auth-title", on ? "계정 만들기" : "로그인");
  text("auth-intro", on ? "새 장부를 만들거나 가족의 초대로 참여하세요." : "가족과 함께 쓰는 가계부에 로그인하세요.");
  text("auth-submit", on ? "계정 만들기" : "로그인");
  text("auth-switch", on ? "이미 계정이 있나요? 로그인" : "처음이신가요? 계정 만들기");
  $("password").autocomplete = on ? "new-password" : "current-password";
  $("password").minLength = on ? 8 : 1;
  shown("registration", on);
  $("person-name").disabled = !on; $("person-name").required = on;
  updateJoinFields(); message("auth-error", "");
}
function updateJoinFields() {
  const invite = $("join-type").value === "invite";
  for (const [id, field, selected] of [["house-name", "house-name-field", !invite], ["join-code", "join-code-field", invite]]) {
    $(id).disabled = !state.registration || !selected; $(id).required = !$(id).disabled; shown(field, selected);
  }
}
async function enter(me) {
  state.me = me; const session = ++state.session;
  $("password").value = ""; $("join-code").value = "";
  text("house-title", me.household_name);
  shown("auth", false); shown("loading", false); shown("workspace", true); shown("main-nav", true); shown("logout", true); shown("tools-nav", true);
  showLedgerNav(true);
  $("kind-filter").value = ""; $("search").value = ""; setView("list"); message("notice", "");
  api("categories").then(value => { if (session === state.session && Array.isArray(value)) { state.categories = value; entryFields(); } }).catch(() => {});
  await loadMonth();
  if (session === state.session) await openLinkedPreset(session);
}
$("auth-switch").addEventListener("click", () => setRegistration(!state.registration));
$("join-type").addEventListener("change", updateJoinFields);
$("auth-form").addEventListener("submit", async (e) => {
  e.preventDefault(); message("auth-error", "");
  $("auth-submit").disabled = true; $("auth-switch").disabled = true;
  const body = { email: $("email").value.trim(), password: $("password").value };
  if (state.registration) {
    body.name = $("person-name").value.trim();
    if ($("join-type").value === "invite") body.invite_code = $("join-code").value.trim();
    else body.household_name = $("house-name").value.trim();
  }
  try {
    const me = await api(state.registration ? "auth/register" : "auth/login", { method: "POST", body });
    await enter(me);
  } catch (err) { message("auth-error", err.message); }
  finally { $("auth-submit").disabled = false; $("auth-switch").disabled = false; }
});
$("logout").addEventListener("click", async () => {
  try { await api("auth/logout", { method: "POST", body: {} }); resetSession(); }
  catch (err) { message("workspace-error", err.message); }
});
function setPeriodLabel() {
  const [y, m] = state.month.split("-");
  text("period", y + "년 " + Number(m) + "월"); $("month").value = state.month;
}
function changeMonth(month) {
  if (!/^[1-9]\d{3}-(0[1-9]|1[0-2])$/.test(month) || month === state.month) { setPeriodLabel(); return; }
  state.month = month; clearFocus(); message("notice", ""); loadMonth();
}
function nudge(step) {
  const [year, month] = state.month.split("-").map(Number);
  const d = new Date(Date.UTC(year, month - 1 + step, 1));
  changeMonth(d.getUTCFullYear() + "-" + String(d.getUTCMonth()+1).padStart(2, "0"));
}
$("month").addEventListener("change", () => changeMonth($("month").value));
$("prev-month").addEventListener("click", () => nudge(-1));
$("next-month").addEventListener("click", () => nudge(1));
$("current-month").addEventListener("click", () => changeMonth(today().slice(0, 7)));
$("refresh").addEventListener("click", loadMonth);
function clearFocus() { state.filterDate = ""; state.filterCategory = ""; }
async function loadMonth() {
  const id = ++state.fetchId;
  setPeriodLabel(); message("workspace-error", "");
  state.entries = []; renderViews(true);
  for (const key of ["out-total","in-total","transfer-total"]) text(key, "—");
  try {
    const qs = "?month=" + encodeURIComponent(state.month);
    const [entries, summary] = await Promise.all([api("entries" + qs), api("summary" + qs)]);
    if (id !== state.fetchId) return;
    state.entries = entries.slice().sort((a,b) => b.transaction_date.localeCompare(a.transaction_date));
    text("out-total", won(summary.net_expense_krw)); text("in-total", won(summary.income_krw)); text("transfer-total", won(summary.transfers_krw));
    renderViews(false);
  } catch(err) {
    if (id === state.fetchId && state.me) {
      renderViews(true); text("entry-list","거래를 불러오지 못했습니다."); message("workspace-error", err.message);
    }
  }
}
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
  shown("ledger-list", list);
  shown("list-filters", state.view === "list");
  if (loading) {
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
function entryRow(item) {
  const editable = item.author_id === state.me?.id;
  const row = el(editable ? "button" : "div", undefined, `entry-row ${item.kind}${editable ? " edit" : ""}`);
  const kind = el("span", kindNames[item.kind], "entry-kind");
  const details = el("span",undefined,"entry-details");
  const route = transfer(item.kind) ? [item.account, item.counter_account].filter(Boolean).join(" → ") : item.account;
  const title = item.memo || item.category || route || kindNames[item.kind];
  const meta = el("span", [item.memo && item.category, route, item.author_name].filter(Boolean).join(" · "), "entry-meta");
  const amount = el("span", won(item.amount_krw), "entry-value");
  details.append(el("span", title, "entry-title"), meta);
  row.append(kind, details, amount);
  if (editable) {
    row.type = "button";
    row.setAttribute("aria-label", `${title} 수정`);
    for (const [suffix, part] of [["kind", kind], ["meta", meta], ["amount", amount]]) part.id = `entry-${item.id}-${suffix}`;
    row.setAttribute("aria-describedby", `${kind.id} ${meta.id} ${amount.id}`);
    row.addEventListener("click", () => openEntry(item));
  }
  return row;
}
function renderList() {
  const root = $("entry-list"); root.replaceChildren();
  const kind = $("kind-filter").value, needle = $("search").value.trim().toLocaleLowerCase();
  const focus = state.filterDate || state.filterCategory;
  shown("date-filter", state.view === "list" && Boolean(focus));
  if (focus) text("clear-date", `${state.filterDate ? dateTitle(state.filterDate) : focus} ×`);
  const filtered = state.entries.filter(item => (!kind || item.kind === kind)
    && (!state.filterDate || state.filterDate === item.transaction_date)
    && (!state.filterCategory || ((item.kind === "expense" || item.kind === "refund") && item.category === state.filterCategory))
    && (!needle || [item.category,item.account,item.counter_account,item.memo,item.author_name,item.amount_krw].some(v => String(v??"").toLocaleLowerCase().includes(needle))));
  if (!filtered.length) {
    root.append(empty(state.filterDate ? "이날 기록한 거래가 없습니다."
      : focus || kind || needle ? "조건에 맞는 거래가 없습니다." : "이번 달에 기록한 거래가 없습니다."));
    return;
  }
  let lastDay, group;
  for (const item of filtered) {
    if (lastDay !== item.transaction_date) {
      lastDay = item.transaction_date; group = el("section",undefined,"day-group"); group.append(el("h3",dateTitle(lastDay))); root.append(group);
    }
    group.append(entryRow(item));
  }
}
$("search").addEventListener("input",renderList); $("kind-filter").addEventListener("change",renderList);
$("clear-date").addEventListener("click",() => { clearFocus(); renderViews(false); });
function focusCategory(category) {
  state.filterDate = ""; state.filterCategory = category; $("kind-filter").value = ""; $("search").value = ""; setView("list");
}
function chooseCalendarDate(date) {
  state.filterDate = date === state.filterDate ? "" : date;
  state.filterCategory = "";
  $("kind-filter").value = "";
  $("search").value = "";
  renderViews(false);
  $("calendar-grid").querySelector(`time[datetime="${date}"]`)?.parentElement.focus({preventScroll: true});
}
function renderCalendar() {
  const root = $("calendar-grid"); root.replaceChildren();
  const [year,month] = state.month.split("-").map(Number);
  const start = new Date(Date.UTC(year,month-1,1)).getUTCDay(), days = new Date(Date.UTC(year,month,0)).getUTCDate();
  const counts = new Map();
  const currentDate = today();
  for (const item of state.entries) {
    const values = counts.get(item.transaction_date) || { count: 0, expense: 0, income: 0 };
    values.count++;
    if (item.kind==="expense") values.expense += item.amount_krw;
    if (item.kind==="refund") values.expense -= item.amount_krw;
    if (item.kind==="income") values.income += item.amount_krw;
    counts.set(item.transaction_date, values);
  }
  for (const day of ["일","월","화","수","목","금","토"]) root.append(el("div",day,"weekday"));
  for (let i=0; i<start; i++) root.append(el("div","","blank-day"));
  for (let n=1; n<=days; n++) {
    const date = state.month + "-" + String(n).padStart(2,"0"), data = counts.get(date);
    const button = el("button",undefined,"day-button" + (date===currentDate ? " today" : "")); button.type = "button";
    const label = [dateTitle(date), data ? `거래 ${data.count}건` : "거래 없음"];
    if (data?.income) label.push(`수입 ${won(data.income)}`);
    if (data?.expense) label.push(`순지출 ${won(data.expense)}`);
    button.setAttribute("aria-label", label.join(", "));
    button.setAttribute("aria-pressed", String(date === state.filterDate));
    if (date === currentDate) button.setAttribute("aria-current", "date");
    const dt = el("time",String(n)); dt.dateTime=date; button.append(dt);
    if (data?.income) button.append(el("small", formatter.format(data.income), "income"));
    if (data?.expense) button.append(el("small", formatter.format(data.expense), "expense"));
    if (data && !data.income && !data.expense) button.append(el("small", `${data.count}건`));
    button.addEventListener("click",()=>chooseCalendarDate(date)); root.append(button);
  }
  for (let i = (start + days) % 7; i && i < 7; i++) root.append(el("div", "", "blank-day"));
}
function renderCategories() {
  const root = $("category-list"); root.replaceChildren();
  const totals = new Map();
  for (const item of state.entries) {
    if (item.kind !== "expense" && item.kind !== "refund") continue;
    const name = item.category || "기타";
    totals.set(name,(totals.get(name) || 0) + (item.kind==="expense" ? item.amount_krw : -item.amount_krw));
  }
  if (!totals.size) { root.append(empty("집계할 지출이 없습니다.")); return; }
  const max = Math.max(1,...[...totals.values()].map(v=>Math.abs(v)));
  for (const [name, amount] of [...totals].sort((a,b)=>b[1]-a[1])) {
    const button = el("button",undefined,"category-row"); button.type = "button";
    const bar = el("progress"); bar.max=max; bar.value=Math.abs(amount); bar.setAttribute("aria-hidden","true");
    button.append(el("span",name),el("strong",won(amount)),bar); button.addEventListener("click",()=>focusCategory(name)); root.append(button);
  }
}
function options(id, values) {
  const list = $(id); list.replaceChildren();
  for (const value of [...new Set(values.filter(Boolean))]) { const node = el("option"); node.value = value; list.append(node); }
}
function entryFields() {
  const kind = $("entry-kind").value, isTransfer = transfer(kind);
  shown("counter-field", isTransfer); shown("category-field", !isTransfer);
  $("entry-counter").required = isTransfer; $("entry-category").required = !isTransfer;
  text("account-label", isTransfer ? "출금 자산" : "결제수단");
  const familyKind = kind==="income" ? "income" : "expense";
  const configured = state.categories.filter(c=>c.kind===familyKind && !c.archived).map(c=>c.path || c.name);
  options("categories",configured.length ? configured : presets[familyKind]);
  options("accounts", [...state.entries.flatMap(x=>[x.account,x.counter_account]),"현금","생활비 통장","생활비 카드"]);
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

function openEntry(item = null, preset = null) {
  if (!state.me || saving || $("entry-dialog").open) return;
  state.edit = item; state.clientId = item ? null : clientId(); $("entry-form").reset();
  text("dialog-title",item ? "거래 수정" : "거래 입력"); text("save-entry",item ? "변경 저장" : "저장");
  shown("delete-entry", Boolean(item)); message("entry-error","");
  const fields = item || preset;
  $("entry-kind").value = fields?.kind || "expense";
  const date = today();
  $("entry-date").value = item?.transaction_date || state.filterDate || (date.startsWith(state.month) ? date : state.month+"-01");
  $("entry-category").value = fields?.category || "";
  $("entry-amount").value = fields?.amount_krw ?? "";
  $("entry-account").value = fields?.account || "";
  $("entry-counter").value = fields?.counter_account || ""; $("entry-memo").value = fields?.memo || "";
  entryFields(); $("entry-dialog").showModal();
  if (!item) $("entry-amount").focus();
}
$("entry-kind").addEventListener("change",entryFields);
$("new-entry").addEventListener("click",()=>openEntry());
$("close-dialog").addEventListener("click",()=>{ if (!saving) $("entry-dialog").close(); });
$("entry-dialog").addEventListener("cancel",e=>{ if (saving) e.preventDefault(); });
function setSaving(value) {
  saving=value;
  for (const id of ["save-entry","delete-entry","close-dialog"]) $(id).disabled=value;
}
$("entry-form").addEventListener("submit",async e=>{
  e.preventDefault(); if (saving) return; message("entry-error","");
  const kind = $("entry-kind").value, isTransfer = transfer(kind);
  const amount = Number($("entry-amount").value.replaceAll(",",""));
  const account = $("entry-account").value.trim(), counter = $("entry-counter").value.trim();
  if (!Number.isSafeInteger(amount) || amount <= 0) { message("entry-error","금액은 1원 이상의 정수로 입력해 주세요."); return; }
  if (!account || (!isTransfer && !$("entry-category").value.trim()) || (isTransfer && !counter)) { message("entry-error","분류와 결제수단, 이체 자산을 확인해 주세요."); return; }
  if (isTransfer && account===counter) { message("entry-error","서로 다른 두 자산을 선택하세요."); return; }
  const body = {
    transaction_date: $("entry-date").value, kind, amount_krw: amount, category: isTransfer ? kindNames[kind] : $("entry-category").value.trim(),
    account, counter_account: isTransfer ? counter : null, memo: $("entry-memo").value.trim()
  };
  const editing = Boolean(state.edit);
  if (!editing) body.client_id = state.clientId;
  setSaving(true);
  try {
    await api(editing ? "entries/"+encodeURIComponent(state.edit.id) : "entries", {method: editing?"PATCH":"POST",body});
    $("entry-dialog").close(); state.month=body.transaction_date.slice(0,7); clearFocus();
    if (state.view === "calendar") state.filterDate = body.transaction_date;
    $("search").value=""; $("kind-filter").value="";
    message("notice",editing?"거래를 수정했습니다.":"거래를 저장했습니다.");
    await loadMonth();
  } catch(err) { message("entry-error",err.message); }
  finally { setSaving(false); }
});
$("delete-entry").addEventListener("click",async()=>{
  if (!state.edit || saving || !window.confirm("이 거래를 삭제할까요? 가족의 장부와 합계에 바로 반영됩니다.")) return;
  setSaving(true); message("entry-error","");
  try {
    await api("entries/"+encodeURIComponent(state.edit.id),{method:"DELETE"});
    $("entry-dialog").close(); message("notice","거래를 삭제했습니다."); await loadMonth();
  } catch(err) { message("entry-error",err.message); }
  finally { setSaving(false); }
});
function showLedgerNav(ledger) {
  for (const [id, active] of [["ledger-nav", ledger], ["members-nav", !ledger]]) {
    $(id).classList.toggle("active", active);
    if (active) $(id).setAttribute("aria-current", "page");
    else $(id).removeAttribute("aria-current");
  }
  shown("ledger-section", ledger);
  shown("family-section", !ledger);
  shown("ledger-controls", ledger);
}
function switchSection(name) {
  state.section = name;
  const ledger = name === "ledger";
  showLedgerNav(ledger);
  message("notice",""); message("workspace-error","");
  if (ledger) loadMonth(); else loadMembers();
}
$("ledger-nav").addEventListener("click",()=>switchSection("ledger"));
$("members-nav").addEventListener("click",()=>switchSection("family"));
async function loadMembers() {
  const session=state.session;
  shown("create-invite",state.me?.role==="owner"); text("members","불러오는 중…");
  try {
    const members=await api("members");
    if (session!==state.session || state.section!=="family") return;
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
