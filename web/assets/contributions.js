import {ledgerContext, ledgerScope, ledgerUrl, validLedgerMonth} from "/session.js";

const endpoint = "/api/contributions";
const control = name => document.getElementById(`contribution-${name}`);
const putText = (name, value) => { control(name).textContent = value; };
const confirmations = {create: "분담금 기록", correct: "정정 기록", cancel: "분담금 취소 확정"};
const actions = {create: "새 분담금", correct: "분담금 정정", cancel: "분담금 취소"};
const amountLimit = 9_000_000_000_000_000;

export function mountContributions({api, refreshBalances, won}) {
  const section = document.getElementById("contributions");
  const form = control("form");
  const month = control("month");
  const history = control("history");
  const review = control("review");
  const source = control("source");
  const target = control("target");
  const date = control("date");
  const amount = control("amount");
  let state = null;
  let proposal = null;

  function reset({discardPending = false} = {}) {
    if (discardPending && state?.pending) setPending(null);
    state = null;
    proposal = null;
    if (review.open) review.close();
    section.hidden = true;
    control("link").hidden = true;
    form.hidden = true;
    form.reset();
    source.replaceChildren();
    target.replaceChildren();
    history.replaceChildren();
    control("public").replaceChildren();
    for (const name of ["error", "status", "form-error", "pending-message", "options-message", "history-message"]) {
      putText(name, "");
    }
  }

  function storedRequest(key) {
    try {
      const request = JSON.parse(sessionStorage.getItem(key));
      if (Object.hasOwn(actions, request?.action) && typeof request.body?.client_id === "string") return request;
    } catch { /* The current tab can still retry when session storage is unavailable. */ }
    return null;
  }

  function setPending(request) {
    state.pending = request;
    try {
      if (request) sessionStorage.setItem(state.key, JSON.stringify(request));
      else sessionStorage.removeItem(state.key);
    } catch { /* Keep the current request available in memory. */ }
  }

  function load(profile, baseDate) {
    reset();
    const personal = ledgerScope(profile) === "personal";
    const key = `family-ledger.pending-contribution.${ledgerContext(profile)}`;
    const pending = personal && profile.shared_available ? storedRequest(key) : null;
    state = {profile, personal, key, baseDate, pending, busy: false, options: null, edit: null,
      rows: [], optionsRequest: 0, historyRequest: 0};
    control("personal").hidden = !personal;
    control("shared").hidden = personal;
    control("open-personal").href = ledgerUrl("personal", {month: baseDate.slice(0, 7)});
    control("reload-options").hidden = true;
    month.value = (pending?.date || baseDate).slice(0, 7);
    date.value = baseDate;
    section.hidden = false;
    control("link").hidden = false;
    syncPending();
    refreshOptions();
    loadHistory();
  }

  function syncPending() {
    const {busy, pending} = state;
    control("fields").disabled = busy || Boolean(pending);
    control("pending").hidden = !pending;
    control("retry").disabled = busy;
    if (pending) {
      putText("pending-message", `${actions[pending.action]} · ${pending.summary}. ` +
        (busy ? "기록 결과를 확인하고 있습니다." : "같은 요청으로 기록 결과를 확인하세요."));
    } else {
      putText("pending-message", "");
    }
    for (const button of history.querySelectorAll("button")) button.disabled = busy || Boolean(pending);
  }

  function fillAccounts(field, accounts) {
    const selected = field.value;
    field.replaceChildren(new Option("통장을 선택하세요", ""), ...accounts.map(name => new Option(name, name)));
    if (accounts.includes(selected)) field.value = selected;
  }

  async function refreshOptions() {
    const subject = state;
    if (!subject?.personal) return;
    if (!subject.profile.shared_available) {
      putText("options-message", "분담금을 기록하려면 공동 장부에 참여해야 합니다.");
      return;
    }
    const request = ++subject.optionsRequest;
    control("reload-options").hidden = true;
    try {
      const options = await api(`${endpoint}/options`);
      if (state !== subject || request !== subject.optionsRequest) return;
      subject.options = options;
      fillAccounts(source, options.personal_accounts);
      fillAccounts(target, options.shared_accounts);
      form.hidden = !(options.personal_accounts.length && options.shared_accounts.length);
      let message = "";
      if (!options.personal_accounts.length) message = "자산 추가에서 내 은행 계좌를 먼저 등록하세요.";
      else if (!options.shared_accounts.length) message = "공동 장부 관리자가 입금할 은행 계좌를 먼저 등록해야 합니다.";
      putText("options-message", message);
    } catch (error) {
      if (state !== subject || request !== subject.optionsRequest) return;
      subject.options = null;
      form.hidden = true;
      putText("options-message", error.status === 403 ? "분담금을 기록하려면 공동 장부에 참여해야 합니다."
        : "통장 목록을 불러오지 못했습니다.");
      control("reload-options").hidden = error.status === 403;
    }
    renderHistory();
  }

  function historyRow(record) {
    const row = document.createElement("li");
    const details = document.createElement("div");
    const occurred = document.createElement("time");
    const accounts = document.createElement("span");
    const value = document.createElement("strong");
    details.className = "contribution-record";
    occurred.dateTime = occurred.textContent = record.transaction_date;
    accounts.textContent = state.personal ? `${record.personal_account} → ${record.shared_account}` : record.shared_account;
    value.textContent = (state.personal ? "−" : "+") + won(record.amount_krw);
    details.append(occurred, accounts, value);
    row.append(details);

    if (state.personal && state.options?.shared_household_id === record.shared_household_id) {
      const buttons = document.createElement("div");
      buttons.className = "contribution-actions";
      function addAction(label, action) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "text-button";
        button.textContent = label;
        button.disabled = state.busy || Boolean(state.pending);
        button.setAttribute("aria-label", `${label} ${record.transaction_date} ${won(record.amount_krw)}`);
        button.addEventListener("click", action);
        buttons.append(button);
      }
      if (!form.hidden) addAction("정정", () => editRecord(record));
      addAction("기록 취소", () => showReview("cancel", record, record));
      row.append(buttons);
    }
    return row;
  }

  function renderHistory() {
    history.replaceChildren(...state.rows.map(historyRow));
  }

  async function loadHistory() {
    const subject = state;
    if (!subject) return;
    const request = ++subject.historyRequest;
    const dateMonth = month.value;
    subject.rows = [];
    renderHistory();
    control("reload-history").hidden = true;
    if (!validLedgerMonth(dateMonth)) {
      putText("history-message", "분담금 내역을 볼 월을 선택하세요.");
      return;
    }
    putText("history-message", "분담금 내역을 불러오고 있습니다.");
    try {
      const rows = await api(`${endpoint}?${new URLSearchParams({month: dateMonth})}`);
      if (state !== subject || request !== subject.historyRequest) return;
      if (!Array.isArray(rows)) throw new Error("Invalid contribution history");
      subject.rows = rows;
      renderHistory();
      putText("history-message", rows.length ? "" : "이달에 기록된 분담금이 없습니다.");
    } catch {
      if (state !== subject || request !== subject.historyRequest) return;
      putText("history-message", "분담금 내역을 불러오지 못했습니다.");
      control("reload-history").hidden = false;
    }
  }

  function editRecord(record) {
    if (!state?.options || state.busy || state.pending) return;
    state.edit = record;
    source.value = record.personal_account;
    target.value = record.shared_account;
    date.value = record.transaction_date;
    amount.value = record.amount_krw;
    amount.removeAttribute("aria-invalid");
    putText("form-error", "");
    putText("form-title", actions.correct);
    control("back").hidden = false;
    amount.focus();
  }

  function resetDraft() {
    state.edit = null;
    form.reset();
    amount.removeAttribute("aria-invalid");
    date.value = state.baseDate;
    putText("form-title", actions.create);
    putText("form-error", "");
    control("back").hidden = true;
  }

  function showReview(action, values, record) {
    if (!state?.options || state.busy || state.pending || review.open) return;
    const shared = state.options;
    proposal = {action, date: values.transaction_date, record, values, householdId: shared.shared_household_id};
    const headline = action === "cancel" ? "공동 분담금 기록 취소" : "공동에 표시할 내용";
    putText("review-title", headline);
    putText("review-message", action === "cancel" ? "이 분담금을 취소하면 두 장부의 잔액이 함께 되돌아갑니다."
      : "아래 내용이 공동 장부에서 가족 구성원에게 표시됩니다.");
    control("review-privacy").hidden = action === "cancel";
    putText("confirm", confirmations[action]);
    const summary = control("public");
    summary.replaceChildren();
    for (const [label, value] of [
      ["공동 장부", shared.shared_household_name], ["공동 입금 통장", values.shared_account],
      ["기록 날짜", values.transaction_date], ["금액", won(values.amount_krw)], ["구분", "분담금"],
    ]) {
      const term = document.createElement("dt");
      const detail = document.createElement("dd");
      term.textContent = label;
      detail.textContent = value;
      summary.append(term, detail);
    }
    review.showModal();
  }

  async function sendPending() {
    const subject = state;
    if (!subject?.personal || !subject.pending || subject.busy) return;
    const {action, id, body, date: operationDate} = subject.pending;
    const path = action === "create" ? endpoint : `${endpoint}/${encodeURIComponent(id)}${action === "cancel" ? "/cancel" : ""}`;
    subject.busy = true;
    putText("error", "");
    putText("status", "");
    syncPending();
    try {
      const record = await api(path, {
        method: action === "correct" ? "PUT" : "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(15000),
      });
      if (state !== subject) return;
      setPending(null);
      resetDraft();
      month.value = (record.transaction_date || operationDate).slice(0, 7);
      putText("status", record.cancelled ? "분담금을 취소했습니다." : "분담금 기록을 확인했습니다.");
      await Promise.all([loadHistory(), refreshBalances()]);
    } catch (error) {
      if (state !== subject) return;
      if (!error.status || error.status >= 500 || error.status === 408 || error.status === 429) {
        putText("error", "기록 결과를 받지 못했습니다. 같은 요청으로 다시 확인하세요.");
      } else {
        setPending(null);
        putText("error", error.status === 409 ? "장부 정보가 바뀌었습니다. 새로 불러온 내역을 확인해 주세요."
          : error.status === 422 ? "기록 날짜, 금액, 통장 정보를 확인해 주세요." : error.message);
        if (error.status === 409) resetDraft();
        refreshOptions();
        loadHistory();
        refreshBalances();
      }
    } finally {
      if (state === subject) {
        subject.busy = false;
        syncPending();
        if (subject.pending) control("retry").focus();
      }
    }
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!state?.options || state.busy || state.pending) return;
    const text = amount.value.trim();
    const value = /^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text) ? Number(text.replaceAll(",", "")) : NaN;
    if (!Number.isSafeInteger(value) || value < 1 || value > amountLimit) {
      putText("form-error", "금액은 1원부터 9,000조 원까지 원 단위 정수로 입력하세요.");
      amount.setAttribute("aria-invalid", "true");
      amount.focus();
      return;
    }
    const record = state.edit;
    showReview(record ? "correct" : "create", {
      transaction_date: date.value, amount_krw: value, personal_account: source.value, shared_account: target.value,
    }, record);
  });

  control("review-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!state?.options || !proposal || !review.open || state.busy || state.pending) return;
    const {action, date, record, values, householdId} = proposal;
    const clientId = [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, "0")).join("");
    const body = {client_id: clientId, confirmed: true};
    if (record) body.expected_revision = record.revision;
    if (action !== "cancel") Object.assign(body, values, {shared_household_id: householdId});
    const summary = [date, won(values.amount_krw), values.shared_account].join(" · ");
    setPending({action, id: record?.id, date, summary, body});
    review.close();
    sendPending();
  });

  review.addEventListener("close", () => {
    proposal = null;
    control("public").replaceChildren();
  });
  control("review-back").addEventListener("click", () => review.close());
  amount.addEventListener("input", () => {
    amount.removeAttribute("aria-invalid");
    putText("form-error", "");
  });
  month.addEventListener("change", loadHistory);
  control("retry").addEventListener("click", sendPending);
  control("reload-options").addEventListener("click", refreshOptions);
  control("reload-history").addEventListener("click", loadHistory);
  control("back").addEventListener("click", () => { resetDraft(); source.focus(); });
  return {load, reset, refreshOptions};
}
