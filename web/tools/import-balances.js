const byId = id => document.getElementById(id);
const isTransfer = kind => kind === "transfer" || kind === "card_payment";

function exactWon(value) {
  if (typeof value === "bigint" || Number.isSafeInteger(value)) return BigInt(value);
  throw new Error("Invalid asset balance");
}

function project({first, last, rows}, snapshot) {
  if (snapshot?.from_date !== first || snapshot.through_date !== last ||
      !Array.isArray(snapshot.before) || !Array.isArray(snapshot.through)) {
    throw new Error("Invalid balance dates or assets");
  }
  const before = new Map(snapshot.before.map(asset => [asset.name, asset]));
  const through = new Map(snapshot.through.map(asset => [asset.name, asset]));
  const movements = new Map();
  const debitLinks = [];
  const invalid = [];
  const add = (name, amount) => movements.set(name, (movements.get(name) ?? 0n) + amount);
  for (const row of rows) {
    const linkedBank = through.get(row.account)?.linked_bank_account;
    const inflow = row.kind === "income" || row.kind === "refund";
    if ((linkedBank && row.kind !== "expense" && row.kind !== "refund") ||
        through.get(row.counter_account)?.linked_bank_account) {
      invalid.push(row.row);
      continue;
    }
    const amount = exactWon(row.amount_krw);
    if (linkedBank) debitLinks.push([row.row, linkedBank]);
    add(linkedBank || row.account, inflow ? amount : -amount);
    if (isTransfer(row.kind)) add(row.counter_account, amount);
  }
  const assets = [...movements].sort(([left], [right]) => left.localeCompare(right, "ko")).map(([name, change]) => {
    const asset = through.get(name);
    const opening = asset ? exactWon(asset.opening_balance_krw) : 0n;
    const firstBalance = before.has(name) ? exactWon(before.get(name).balance_krw) : 0n;
    const lastBalance = asset ? exactWon(asset.balance_krw) : 0n;
    return {name, configured: Boolean(asset?.configured), opening, firstBalance, lastBalance,
      change, projected: lastBalance + change};
  });
  return {assets, invalid, signature: JSON.stringify({assets, invalid, debitLinks}, (_, value) =>
    typeof value === "bigint" ? value.toString() : value)};
}

function balanceRow(asset, won, headings) {
  const row = document.createElement("tr");
  row.setAttribute("role", "row");
  const name = document.createElement("th");
  name.scope = "row";
  name.setAttribute("role", "rowheader");
  name.textContent = asset.name;
  row.append(name);
  function makeCell() {
    const cell = row.insertCell();
    cell.setAttribute("role", "cell");
    const caption = document.createElement("span");
    caption.textContent = headings[cell.cellIndex];
    caption.className = "import-balance-label";
    caption.setAttribute("aria-hidden", "true");
    cell.append(caption);
    return cell;
  }
  for (const [label, value] of [["opening", asset.configured ? won(asset.opening) : "미설정 (0원)"],
    ["before", won(asset.firstBalance)], ["through", won(asset.lastBalance)],
    ["change", (asset.change > 0n ? "+" : "") + won(asset.change)], ["after", won(asset.projected)]]) {
    const balance = document.createElement("span");
    balance.className = "import-balance-value";
    balance.dataset[label] = "";
    balance.textContent = value;
    makeCell().append(balance);
  }
  const cell = makeCell();
  const amount = document.createElement("input");
  amount.type = "text";
  amount.maxLength = 36;
  amount.autocomplete = "off";
  amount.setAttribute("aria-label", `${asset.name} 실제 마지막 잔액`);
  amount.placeholder = "원 단위 잔액";
  const difference = document.createElement("small");
  difference.dataset.difference = "";
  difference.setAttribute("role", "status");
  cell.append(amount, difference);
  amount.addEventListener("input", () => {
    const text = amount.value.trim();
    amount.removeAttribute("aria-invalid");
    difference.textContent = "";
    if (!text) return;
    if (!/^-?(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(text)) {
      amount.setAttribute("aria-invalid", "true");
      difference.textContent = "원 단위 정수로 입력하세요.";
      return;
    }
    const change = BigInt(text.replaceAll(",", "")) - asset.projected;
    difference.textContent = (change > 0n ? "+" : "") + won(change);
  });
  return row;
}

export function createImportBalances({lookup, won, onChange}) {
  const panel = byId("import-balances");
  const button = byId("read-import-balances");
  const status = byId("import-balance-status");
  const result = byId("import-balance-result");
  const body = byId("import-balance-rows");
  const headings = [...result.querySelectorAll("thead th")].map(header => header.textContent);
  let selection;
  let projection;
  let reading;
  let needsLookup = false;

  function show(next, message = "") {
    projection = next;
    if (next?.invalid.length) {
      message = `${next.invalid.join(", ")}행 · 체크카드는 지출과 환불에만 쓸 수 있습니다. 해당 행의 선택을 해제하거나 자산 연결을 확인하세요.`;
    }
    status.textContent = message;
    result.hidden = !next || Boolean(next.invalid.length);
    body.replaceChildren(...(result.hidden ? [] : next.assets.map(asset => balanceRow(asset, won, headings))));
    if (next && !result.hidden) {
      byId("import-balance-dates").textContent = `${selection.first} 거래 전부터 ${selection.last} 마감까지 · 차이는 실제 잔액에서 예상 잔액을 뺀 금액입니다.`;
    } else {
      byId("import-balance-dates").textContent = "";
    }
  }

  function read(current) {
    return lookup(new URLSearchParams({from_date: current.first, through_date: current.last})).then(snapshot =>
      project(current, snapshot));
  }

  button.addEventListener("click", async () => {
    if (!selection || reading) return;
    const current = selection;
    reading = current;
    show(null, "장부 잔액을 불러오는 중입니다.");
    onChange();
    try {
      const next = await read(current);
      if (selection === current) {
        needsLookup = false;
        show(next);
      }
    } catch {
      if (selection === current) {
        needsLookup = true;
        show(null, "장부 잔액을 불러오지 못했습니다. 다시 조회해 주세요.");
      }
    } finally {
      if (reading === current) {
        reading = null;
        onChange();
      }
    }
  });

  return {
    update(preview, rows, busy) {
      const key = rows.map(row => row.row).join(",");
      if (key && (preview !== selection?.preview || key !== selection.key)) {
        const dates = rows.map(row => row.transaction_date).sort();
        selection = {preview, key, rows, first: dates[0], last: dates.at(-1)};
        reading = null;
        needsLookup = false;
        show(null);
      } else if (!key && selection) {
        selection = null;
        reading = null;
        needsLookup = false;
        show(null);
      }
      panel.hidden = !selection;
      button.disabled = busy || Boolean(reading);
    },
    get blocked() { return Boolean(reading || needsLookup || projection?.invalid.length); },
    get reviewed() { return Boolean(projection && !projection.invalid.length); },
    async verify() {
      if (!projection) return true;
      const current = selection;
      try {
        const next = await read(current);
        if (selection !== current) return false;
        if (next.signature === projection.signature) return true;
        show(next, "장부가 바뀌었습니다. 새 예상 잔액을 확인한 뒤 가져오기를 다시 눌러 주세요.");
      } catch {
        if (selection === current) {
          needsLookup = true;
          show(null, "장부 잔액을 다시 확인하지 못했습니다. 예상 잔액을 다시 조회해 주세요.");
        }
      }
      return false;
    },
  };
}
