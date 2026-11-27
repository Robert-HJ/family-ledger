const byId = id => document.getElementById(id);
const numberFormat = new Intl.NumberFormat("ko-KR");
const currency = number => numberFormat.format(number) + "원";
const kindNames = {
  expense: "구매", refund: "환불", card_payment: "카드대금 납부", transfer: "이체", income: "수입",
};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const entryTitle = entry => entry.memo || entry.merchant || entry.category || kindNames[entry.kind];
const endpoint = "/api/card-statements";

export function createCardStatements(api) {
  const form = byId("statement-form");
  const fields = byId("statement-fields");
  const card = byId("statement-card");
  const date = byId("statement-date");
  const amount = byId("statement-amount");
  const result = byId("statement-result");
  const dialog = byId("statement-entry");
  const origin = byId("statement-origin");
  const status = byId("statement-status");
  const error = byId("statement-error");
  const savedList = byId("statement-list");
  const refresh = byId("refresh-statement");
  const cancel = byId("delete-statement");
  let asOf = "";
  let selected = null;
  let shownEntry = null;
  let requestNumber = 0;

  function setBusy(busy) {
    fields.disabled = busy;
    refresh.disabled = busy;
    cancel.disabled = busy;
    savedList.querySelectorAll("button").forEach(button => { button.disabled = busy; });
  }

  function clearResult() {
    result.hidden = true;
    selected = null;
    byId("statement-result-title").textContent = "";
    byId("statement-result-date").textContent = "";
    if (dialog.open) dialog.close();
    shownEntry = null;
    byId("statement-entry-title").textContent = "";
    byId("statement-entry-meta").textContent = "";
    byId("statement-entry-amount").textContent = "";
    byId("statement-entry-error").textContent = "";
    for (const key of ["current", "later"]) byId("statement-cohort-" + key).replaceChildren();
    result.querySelectorAll("[data-statement-total]").forEach(node => { node.textContent = ""; });
  }

  function reset() {
    requestNumber++;
    asOf = "";
    clearResult();
    status.textContent = "";
    error.textContent = "";
    savedList.replaceChildren();
    byId("saved-statements").hidden = true;
    byId("statement-empty").hidden = true;
    card.replaceChildren();
    amount.value = "";
    date.value = "";
    form.hidden = true;
    setBusy(true);
  }

  function entryDetail(entry, movement) {
    shownEntry = entry;
    byId("statement-entry-title").textContent = entryTitle(entry);
    const account = entry.counter_account ? entry.account + " → " + entry.counter_account : entry.account;
    byId("statement-entry-meta").textContent = [
      entry.transaction_date, kindNames[entry.kind], account, entry.author_name,
    ].filter(Boolean).join(" · ");
    byId("statement-entry-amount").textContent = movement == null
      ? currency(entry.amount_krw)
      : currency(entry.amount_krw) + " · 카드 미납 변동 " + currency(movement);
    byId("statement-entry-error").textContent = "";
    origin.hidden = !entry.original_entry_id;
    origin.disabled = false;
    if (!dialog.open) dialog.showModal();
  }

  origin.addEventListener("click", async () => {
    const previous = shownEntry;
    origin.disabled = true;
    try {
      const original = await api("/api/entries/" + encodeURIComponent(previous.original_entry_id));
      if (dialog.open && shownEntry === previous) entryDetail(original);
    } catch (failure) {
      if (dialog.open && shownEntry === previous) {
        byId("statement-entry-error").textContent = failure.message;
        origin.disabled = false;
      }
    }
  });

  function renderEntries(key, entries) {
    const list = byId("statement-cohort-" + key);
    list.replaceChildren(...entries.map(({entry, movement_krw: movement}) => {
      const row = element("li");
      const button = element("button", entryTitle(entry), "text-button");
      button.type = "button";
      button.addEventListener("click", () => entryDetail(entry, movement));
      const meta = [entry.transaction_date, kindNames[entry.kind], currency(movement)];
      row.append(button, element("p", meta.join(" · "), "hint"));
      return row;
    }));
    if (!entries.length) list.append(element("li", "해당 거래가 없습니다.", "hint"));
  }

  function renderDetail(detail) {
    byId("statement-result-title").textContent = detail.card + " · " + detail.statement_date;
    byId("statement-result-date").textContent = detail.as_of + " 기준";
    result.querySelectorAll("[data-statement-total]").forEach(node => {
      node.textContent = currency(detail[node.dataset.statementTotal]);
    });
    byId("statement-opening").hidden = !detail.opening_debt_krw;
    byId("statement-credit").hidden = !detail.credit_krw;
    byId("statement-difference-note").hidden = !detail.difference_krw;
    renderEntries("current", detail.entries.filter(item => item.cohort === "statement"));
    renderEntries("later", detail.entries.filter(item => item.cohort === "later"));
    result.hidden = false;
  }

  function key(statement) {
    return new URLSearchParams({card: statement.card, statement_date: statement.statement_date});
  }

  async function show(statement, request) {
    clearResult();
    selected = statement;
    card.value = statement.card;
    date.value = statement.statement_date;
    amount.value = String(statement.statement_amount_krw);
    const query = key(statement);
    query.set("as_of", asOf);
    const detail = await api(endpoint + "/detail?" + query);
    if (request === requestNumber) {
      selected = detail;
      amount.value = String(detail.statement_amount_krw);
      renderDetail(detail);
    }
  }

  async function list(request) {
    const response = await api(endpoint + "?" + new URLSearchParams({as_of: asOf}));
    if (request !== requestNumber) return;
    const previousCard = card.value;
    const cards = [...new Set([...response.cards, ...response.statements.map(statement => statement.card)])];
    card.replaceChildren(new Option("신용카드를 선택하세요", ""), ...cards.map(name => new Option(name, name)));
    card.value = cards.includes(previousCard) ? previousCard : "";
    date.max = asOf;
    byId("statement-empty").hidden = Boolean(cards.length);
    form.hidden = !cards.length;
    byId("saved-statements").hidden = !response.statements.length;
    savedList.replaceChildren(...response.statements.map(statement => {
      const row = element("li");
      const summary = [statement.card, statement.statement_date, currency(statement.statement_amount_krw)];
      const button = element("button", summary.join(" · "), "text-button");
      button.type = "button";
      button.disabled = fields.disabled;
      button.addEventListener("click", () => operate(async id => show(statement, id)));
      row.append(button);
      return row;
    }));
  }

  async function operate(action) {
    const request = ++requestNumber;
    status.textContent = "";
    error.textContent = "";
    setBusy(true);
    try {
      await action(request);
    } catch (failure) {
      if (request === requestNumber) error.textContent = failure.message;
    } finally {
      if (request === requestNumber) setBusy(false);
    }
  }

  form.addEventListener("input", () => {
    clearResult();
    status.textContent = "";
    error.textContent = "";
  });

  form.addEventListener("submit", event => {
    event.preventDefault();
    const text = amount.value.trim();
    if (!/^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text) || BigInt(text.replaceAll(",", "")) > 9000000000000000n) {
      error.textContent = "0원 이상 9,000,000,000,000,000원 이하의 정수로 입력하세요.";
      amount.focus();
      return;
    }
    const body = {
      card: card.value, statement_date: date.value, statement_amount_krw: Number(text.replaceAll(",", "")),
    };
    operate(async request => {
      const saved = await api(endpoint, {
        method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
      });
      if (request !== requestNumber) return;
      await list(request);
      if (request !== requestNumber) return;
      await show(saved, request);
      if (request === requestNumber) status.textContent = "청구서를 저장했습니다.";
    });
  });

  refresh.addEventListener("click", () => {
    if (selected) operate(async request => {
      await list(request);
      if (request === requestNumber) await show(selected, request);
    });
  });

  cancel.addEventListener("click", () => {
    if (!selected || !window.confirm("저장한 청구 대사를 취소할까요? 장부 거래는 유지됩니다.")) return;
    const query = key(selected);
    operate(async request => {
      await api(endpoint + "?" + query, {method: "DELETE"});
      if (request !== requestNumber) return;
      clearResult();
      amount.value = "";
      date.value = "";
      await list(request);
      if (request === requestNumber) status.textContent = "청구 대사를 취소했습니다.";
    });
  });

  return {
    reset,
    async load(cutoff) {
      reset();
      asOf = cutoff;
      await operate(list);
    },
  };
}
