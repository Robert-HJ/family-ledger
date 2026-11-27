import "./vendor/zip-native-2.25.0.min.js";

const MAX_FILE = 4 * 1024 * 1024;
const MAX_INFLATED = 16 * 1024 * 1024;
const MAX_ROWS = 3001;
const MAX_COLS = 64;
const MAX_PARTS = 512;
const INVALID_CELL = Symbol("formula or error");
const ZIP_LIMIT = "압축 해제한 엑셀 파일이 너무 큽니다. 시트를 나눠 주세요.";
const SHEET_LIMIT = "한 시트에 거래 3,000행과 64열까지 읽을 수 있습니다.";
const BROKEN_WORKBOOK = "읽을 수 있는 XLSX 파일과 첫 행의 열 제목을 확인하세요.";
const NAME_LIMIT = 100;
const MEMO_LIMIT = 1000;
const INVALID_FIELD = "수식 또는 오류 셀을 값으로 변환한 뒤 다시 시도하세요.";
const CATEGORY_REVIEW = "대분류와 소분류가 한 경로를 가리키는지 확인하세요.";
const TRANSFER_REVIEW = "같은 날짜·금액의 입금·출금 행에 서로의 자산 또는 같은 이체 식별자가 필요합니다.";
const MONEY_MANAGER_TRANSFER_REVIEW = "입금·출금 행의 날짜와 시각, 서로의 자산, 원화 금액, 화폐, 원래 금액을 확인하세요.";
const types = {
  income: "income", 수입: "income", expense: "expense", 지출: "expense",
  refund: "refund", 환불: "refund", transfer: "transfer", 이체: "transfer",
  card_payment: "card_payment", 카드대금납부: "card_payment",
};
const transferLegs = {
  이체출금: "expense", 출금이체: "expense", transfer_out: "expense",
  이체입금: "income", 입금이체: "income", transfer_in: "income",
};
const transferMarkers = new Map([
  ["이체", "transfer"], ["계좌이체", "transfer"], ["자산이체", "transfer"], ["transfer", "transfer"],
  ["카드대금납부", "card_payment"], ["카드납부", "card_payment"], ["card_payment", "card_payment"],
]);
const labels = {
  transaction_date: ["날짜", "거래일", "거래일자", "date"],
  kind: ["종류", "구분", "거래구분", "type"],
  account: ["자산", "결제수단", "계좌", "출금자산"],
  counter_account: ["상대 자산", "입금자산", "상대계좌"],
  category: ["분류", "카테고리", "대분류"],
  subcategory: ["소분류", "하위 분류", "하위 카테고리", "sub_category"],
  amount_krw: ["금액(원)", "금액", "원화금액", "amount"],
  memo: ["메모", "내용", "비고", "note"],
  transfer_reference: ["이체 식별자", "이체 번호", "transfer_id"],
};
const required = ["transaction_date", "account", "amount_krw"];
const moneyManagerHeaders = ["기간", "자산", "분류", "소분류", "내용", "KRW", "수입/지출", "추가입력", "금액", "화폐", "자산"];
const moneyManagerFormat = Object.freeze({
  transaction_date: "기간",
  account: "자산",
  category: "분류",
  subcategory: "소분류",
  memo: "내용",
  amount_krw: "KRW",
  kind: "수입/지출",
});
const nativeAmountColumn = moneyManagerHeaders.indexOf("금액");
const currencyColumn = moneyManagerHeaders.indexOf("화폐");
const currencyCodes = new Set(Intl.supportedValuesOf?.("currency") ?? []);
currencyCodes.delete("XDR");
currencyCodes.delete("XSU");

const children = (parent, name) => [...(parent?.children ?? [])].filter(child => child.localName === name);
const first = (parent, name) => children(parent, name)[0];
const trim = value => {
  if (!value) return "";
  if (typeof value === "boolean") return "True";
  return String(value).trim();
};
const keyOf = value => value.replaceAll(" ", "").toLowerCase();
const isTransfer = kind => kind === "transfer" || kind === "card_payment";

async function readXML(entries, path, rootName) {
  const entry = entries.get(path);
  if (!entry || entry.directory || entry.encrypted) throw new Error(BROKEN_WORKBOOK);
  const decoder = new TextDecoder("utf-8", {fatal: true});
  const chunks = [];
  let size = 0;
  await entry.getData(new WritableStream({
    write(bytes) {
      size += bytes.byteLength;
      if (size > entry.uncompressedSize || size > MAX_INFLATED) throw new Error(ZIP_LIMIT);
      chunks.push(decoder.decode(bytes, {stream: true}));
    },
  }), {useWebWorkers: false, checkSignature: true});
  if (size !== entry.uncompressedSize) throw new Error(BROKEN_WORKBOOK);
  chunks.push(decoder.decode());
  const source = chunks.join("");
  if (/<!DOCTYPE|<!ENTITY/i.test(source)) throw new Error(BROKEN_WORKBOOK);
  const doc = new DOMParser().parseFromString(source, "application/xml");
  if (doc.documentElement.localName !== rootName || doc.querySelector("parsererror")) {
    throw new Error(BROKEN_WORKBOOK);
  }
  return doc.documentElement;
}

function relationshipFile(part) {
  const slash = part.lastIndexOf("/") + 1;
  return part.slice(0, slash) + "_rels/" + part.slice(slash) + ".rels";
}

function internalPath(base, relation) {
  const target = decodeURIComponent(relation.getAttribute("Target") ?? "");
  if (!target || /[:\\?#\x00-\x1f]/.test(target)
      || relation.getAttribute("TargetMode")?.toLowerCase() === "external") {
    throw new Error(BROKEN_WORKBOOK);
  }
  const parts = target.startsWith("/") ? [] : base.split("/").slice(0, -1);
  for (const piece of target.split("/")) {
    if (!piece || piece === ".") continue;
    if (piece === "..") {
      if (!parts.length) throw new Error(BROKEN_WORKBOOK);
      parts.pop();
    } else {
      parts.push(piece);
    }
  }
  return parts.join("/");
}

function richText(parent) {
  return [...(parent?.children ?? [])].map(child => {
    if (child.localName === "t") return child.textContent;
    if (child.localName === "r") return first(child, "t")?.textContent ?? "";
    return "";
  }).join("");
}

function cellValue(cell, strings, keepNumericText, keepDateSerial) {
  const type = cell.getAttribute("t") ?? "n";
  if (first(cell, "f") || type === "e") return INVALID_CELL;
  if (type === "inlineStr") return richText(first(cell, "is"));
  const value = first(cell, "v")?.textContent;
  if (value == null || value === "") return null;
  if (type === "s") {
    if (!/^\d+$/.test(value) || Number(value) >= strings.length) throw new Error(BROKEN_WORKBOOK);
    return strings[Number(value)];
  }
  if (type === "b") return value === "1";
  if (type === "d") return {isoDate: value};
  if (type === "n") {
    if (keepDateSerial) return {dateSerial: value};
    if (!keepNumericText) return Number(value);
  }
  return value;
}

function hasMoneyManagerHeaders(row) {
  return moneyManagerHeaders.every((header, index) => row[index] === header)
    && row.slice(moneyManagerHeaders.length).every(value => value === null || value === "");
}

function coordinates(reference) {
  const match = /^([A-Z]{1,3})([1-9][0-9]{0,6})$/.exec(reference);
  if (!match) throw new Error(BROKEN_WORKBOOK);
  const column = [...match[1]].reduce((total, letter) => total * 26 + letter.charCodeAt(0) - 64, 0);
  const row = Number(match[2]);
  if (row > MAX_ROWS || column > MAX_COLS) throw new Error(SHEET_LIMIT);
  return [row, column];
}

function sheetRows(sheet, strings) {
  const ref = first(sheet, "dimension")?.getAttribute("ref");
  if (ref) ref.split(":").forEach(coordinates);
  const rows = new Map();
  let lastRow = 0;
  let moneyManager = false;
  for (const row of children(first(sheet, "sheetData"), "row")) {
    const number = Number(row.getAttribute("r") ?? lastRow + 1);
    if (!Number.isInteger(number) || number <= lastRow) throw new Error(BROKEN_WORKBOOK);
    if (number > MAX_ROWS) throw new Error(SHEET_LIMIT);
    lastRow = number;
    let lastCol = 0;
    const cells = [];
    for (const cell of children(row, "c")) {
      const reference = cell.getAttribute("r");
      const [cellRow, column] = reference ? coordinates(reference) : [number, lastCol + 1];
      if (column > MAX_COLS) throw new Error(SHEET_LIMIT);
      if (cellRow !== number || column <= lastCol) throw new Error(BROKEN_WORKBOOK);
      lastCol = column;
      cells[column - 1] = cellValue(cell, strings, moneyManager && column - 1 === nativeAmountColumn,
        moneyManager && column === 1);
    }
    if (number === 1) moneyManager = hasMoneyManagerHeaders(cells);
    if (cells.some(value => value !== null && value !== "")) rows.set(number, cells);
  }
  return rows;
}

export async function readWorkbook(file, requestedSheet) {
  if (!file) throw new Error("엑셀 파일을 선택해 주세요.");
  if (!/\.xlsx$/i.test(file.name)) throw new Error("매크로 없는 XLSX 파일을 선택하세요.");
  if (file.size > MAX_FILE) throw new Error("4MB 이하의 XLSX 파일을 선택하세요.");
  const {ZipReader, BlobReader} = globalThis.zip;
  const reader = new ZipReader(new BlobReader(file), {useWebWorkers: false});
  const entries = new Map();
  let inflated = 0;
  try {
    for await (const part of reader.getEntriesGenerator()) {
      inflated += part.uncompressedSize;
      if (entries.size >= MAX_PARTS || inflated > MAX_INFLATED || !Number.isSafeInteger(inflated)) {
        throw new Error(ZIP_LIMIT);
      }
      if (entries.has(part.filename)) throw new Error(BROKEN_WORKBOOK);
      if (part.filename.toLowerCase().endsWith("vbaproject.bin")) {
        throw new Error("매크로 없는 XLSX 파일을 선택하세요.");
      }
      entries.set(part.filename, part);
    }
    const rootLinks = await readXML(entries, "_rels/.rels", "Relationships");
    const office = children(rootLinks, "Relationship").find(link => link.getAttribute("Type")?.endsWith("/officeDocument"));
    if (!office) throw new Error(BROKEN_WORKBOOK);
    const workbookPath = internalPath("", office);
    const book = await readXML(entries, workbookPath, "workbook");
    const worksheetLinks = children(await readXML(entries, relationshipFile(workbookPath), "Relationships"), "Relationship");
    const byId = new Map(worksheetLinks.map(link => [link.getAttribute("Id"), link]));
    const sheets = new Map();
    for (const sheet of children(first(book, "sheets"), "sheet")) {
      if (sheet.getAttribute("state") && sheet.getAttribute("state") !== "visible") continue;
      const id = [...sheet.attributes].find(attribute => attribute.localName === "id")?.value;
      const link = byId.get(id);
      if (link?.getAttribute("Type")?.endsWith("/worksheet")) {
        sheets.set(sheet.getAttribute("name"), internalPath(workbookPath, link));
      }
    }
    const sheet = requestedSheet ?? sheets.keys().next().value;
    if (!sheets.has(sheet)) throw new Error("표시된 시트 중 하나를 선택하세요.");
    const sharedLink = worksheetLinks.find(link => link.getAttribute("Type")?.endsWith("/sharedStrings"));
    let strings = [];
    if (sharedLink) {
      const shared = await readXML(entries, internalPath(workbookPath, sharedLink), "sst");
      const values = children(shared, "si");
      if (values.length > MAX_COLS * MAX_ROWS) throw new Error(ZIP_LIMIT);
      strings = values.map(richText);
    }
    const rows = sheetRows(await readXML(entries, sheets.get(sheet), "worksheet"), strings);
    const date1904 = ["1", "true"].includes(first(book, "workbookPr")?.getAttribute("date1904"));
    return {sheets: [...sheets.keys()], sheet, rows, date1904};
  } catch (error) {
    if (error.message?.endsWith("세요.") || error.message === SHEET_LIMIT) throw error;
    throw new Error(BROKEN_WORKBOOK);
  } finally {
    await reader.close();
  }
}

function dateValue(value, date1904) {
  if (value?.dateSerial !== undefined) value = Number(value.dateSerial);
  let iso = typeof value === "string" ? value.trim().replaceAll(/[./]/g, "-") : value?.isoDate?.slice(0, 10);
  if (typeof value === "number" && Number.isFinite(value)) {
    const milliseconds = Math.round(value * 86_400_000);
    if (value >= 0 && milliseconds < 86_400_000) return null;
    const base = date1904 ? Date.UTC(1904, 0, 1) : Date.UTC(1899, 11, 30);
    const correction = !date1904 && value > 0 && value < 60 ? 86_400_000 : 0;
    const converted = new Date(base + milliseconds + correction);
    if (Number.isFinite(converted.getTime())) iso = converted.toISOString().split("T")[0];
  }
  if (!iso || !/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
  const instant = new Date(iso + "T00:00:00Z");
  return Number.isFinite(instant.getTime()) && instant.toISOString().slice(0, 10) === iso ? iso : null;
}

function exactSourceTime(value) {
  // A date-only value or midnight serial supplies no evidence to break a tie.
  // Compare digits before the calendar conversion can round nearby times together.
  const serial = /^(\d+)\.(\d+)$/.exec(value?.dateSerial ?? "");
  const serialFraction = serial?.[2].replace(/0+$/, "");
  if (serialFraction) return {encoding: "serial", value: `${Number(serial[1])}.${serialFraction}`};
  const iso = /^\d{4}-\d{2}-\d{2}T((?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d)(?:\.(\d+))?$/.exec(value?.isoDate ?? "");
  if (!iso) return null;
  const isoFraction = (iso[2] ?? "").replace(/0+$/, "");
  return iso[1] !== "00:00:00" || isoFraction ? {encoding: "iso", value: `${iso[1]}.${isoFraction}`} : null;
}

function joinedCategory(parent, child) {
  if (!child) return parent;
  const parentParts = parent.split(">").map(part => part.trim());
  const childParts = child.split(">").map(part => part.trim());
  if (parentParts.length > 2 || childParts.length > 2 || [...parentParts, ...childParts].includes("")) {
    throw new Error(CATEGORY_REVIEW);
  }
  if (parentParts.length === 1 && childParts.length === 1) return `${parent} > ${child}`;
  if (parentParts.length === 1 && parent === childParts[0]) return childParts.join(" > ");
  if (parentParts.length === 2 && parentParts[1] === childParts.at(-1)
      && (childParts.length === 1 || parentParts[0] === childParts[0])) return parentParts.join(" > ");
  throw new Error(CATEGORY_REVIEW);
}

function transferMarker(category) {
  return category.split(/[/›>]/).map(part => transferMarkers.get(keyOf(part.trim()))).find(Boolean);
}

function normalize(cells, positions, transaction_date, kindMode, moneyManager) {
  const values = Object.fromEntries(Object.entries(positions).map(([key, index]) => [key, cells[index]]));
  const {transfer_reference, ...fields} = values;
  const signed = kindMode !== "type";
  if (Object.values(fields).includes(INVALID_CELL) || (signed && transfer_reference === INVALID_CELL)) {
    throw new Error(INVALID_FIELD);
  }
  if (!transaction_date) throw new Error("날짜 값을 확인하세요.");
  const rawAmount = typeof values.amount_krw === "string" ? values.amount_krw.trim() : values.amount_krw;
  const amountPattern = signed ? /^[+\-−]?(?:\d+|\d{1,3}(?:,\d{3})+)$/ : /^(?:\d+|\d{1,3}(?:,\d{3})+)$/;
  const amount = typeof rawAmount === "string" && amountPattern.test(rawAmount)
    ? Number(rawAmount.replaceAll(",", "").replace("−", "-")) : rawAmount;
  if (!Number.isInteger(amount) || !amount || (!signed && amount < 0) || Math.abs(amount) > 9_000_000_000_000_000) {
    throw new Error("금액(원) 값을 확인하세요.");
  }
  const typeKey = keyOf(trim(values.kind));
  const typedKind = Object.hasOwn(types, typeKey) ? types[typeKey] : undefined;
  const signedKind = (amount > 0) === (kindMode === "positive-income") ? "income" : "expense";
  const kind = signed ? signedKind : typedKind;
  const legKind = !signed && Object.hasOwn(transferLegs, typeKey) ? transferLegs[typeKey] : undefined;
  if (!kind && !legKind) throw new Error("종류 값을 확인하세요.");
  const officialLeg = moneyManager && (typeKey === "이체출금" || typeKey === "이체입금");
  const account = moneyManager && typeof values.account !== "string" ? "" : trim(values.account);
  const counter_account = officialLeg && typeof values.category === "string" ? trim(values.category) : trim(values.counter_account);
  const originalCategory = trim(values.category);
  const subcategory = trim(values.subcategory);
  const memo = trim(values.memo);
  const reference = typeof transfer_reference === "string" || Number.isSafeInteger(transfer_reference)
    ? String(transfer_reference).trim() : "";
  const markedKind = moneyManager ? undefined : transferMarker(originalCategory);
  const completeTransfer = isTransfer(kind) && Boolean(counter_account);
  const hintedLeg = counter_account || reference || (signed && markedKind);
  const ordinaryKind = kind === "income" || kind === "expense";
  const possibleLeg = !completeTransfer && (legKind || isTransfer(kind) || (ordinaryKind && hintedLeg));
  if (possibleLeg && transfer_reference === INVALID_CELL) throw new Error(INVALID_FIELD);
  const transferKind = isTransfer(kind) ? kind : markedKind ?? "transfer";
  const transfer = completeTransfer || possibleLeg;
  if (!transfer && signed && subcategory && transferMarker(subcategory)) {
    throw new Error("소분류의 이체 표기와 거래 종류를 확인하세요.");
  }
  const category = transfer ? (officialLeg ? "이체" : originalCategory || "이체")
    : joinedCategory(originalCategory, subcategory) || (Object.hasOwn(positions, "category") ? "" : "미분류");
  if (!account || !category || counter_account === account || (counter_account && !completeTransfer && !possibleLeg)) {
    throw new Error("거래 종류와 분류, 출금·입금 자산을 확인하세요.");
  }
  if ([account, counter_account, category].some(value => [...value].length > NAME_LIMIT) || [...memo].length > MEMO_LIMIT) {
    throw new Error("자산·분류는 100자, 메모는 1,000자까지 입력하세요.");
  }
  const entry = {transaction_date, kind: possibleLeg ? transferKind : kind, account, counter_account,
    category, amount_krw: Math.abs(amount), memo};
  return {entry, leg: possibleLeg ? {direction: legKind ?? kind, reference} : null,
    typedMarker: !signed && ordinaryKind && Boolean(markedKind)};
}

function compatibleLegs(left, right) {
  const from = left.entry;
  const to = right.entry;
  if (from.account === to.account
      || (from.counter_account && from.counter_account !== to.account)
      || (to.counter_account && to.counter_account !== from.account)
      || (left.leg.reference && right.leg.reference && left.leg.reference !== right.leg.reference)) return false;
  return (left.leg.reference && left.leg.reference === right.leg.reference)
    || (from.counter_account === to.account && to.counter_account === from.account);
}

function supportedPrincipal(cells) {
  const currency = typeof cells[currencyColumn] === "string" ? cells[currencyColumn].trim().toUpperCase() : "";
  const original = cells[nativeAmountColumn];
  if (!currencyCodes.has(currency) || typeof original !== "string") return null;
  const parts = /^(\d+)(?:\.(\d+))?$/.exec(original.trim());
  if (!parts) return null;
  const whole = parts[1].replace(/^0+(?=\d)/, "");
  const fraction = (parts[2] ?? "").replace(/0+$/, "");
  const digits = (whole + fraction).replace(/^0+/, "");
  if (!digits || digits.length > 15 || fraction.length > 15) return null;
  // Compare the decimal value as text so nearby principals cannot round to the same float.
  return {currency, amount: fraction ? `${whole}.${fraction}` : whole};
}

function samePrincipal(left, right) {
  return left && right && left.currency === right.currency && left.amount === right.amount;
}

function transferCredit(outgoing, credits, debits, matchTime) {
  const candidates = credits.filter(incoming => compatibleLegs(outgoing, incoming));
  const [only] = candidates;
  if (candidates.length === 1 && debits.filter(other => compatibleLegs(other, only)).length === 1) return only;
  const time = outgoing.leg.sourceTime;
  if (!matchTime || !time) return null;
  const incomparable = ({leg}) => leg.sourceTime?.encoding !== time.encoding;
  if (candidates.some(incomparable)) return null;
  const matchesTime = ({leg}) => leg.sourceTime.value === time.value;
  const sameTime = candidates.filter(matchesTime);
  if (sameTime.length !== 1) return null;
  const [incoming] = sameTime;
  const reverse = debits.filter(other => compatibleLegs(other, incoming));
  if (reverse.some(incomparable) || reverse.filter(matchesTime).length !== 1) return null;
  return incoming;
}

function reconcileTransfers(groups, rows, moneyManager, matchTime) {
  for (const {income, expense} of groups.values()) {
    const debits = expense.filter(({leg}) => leg);
    const credits = income.filter(({leg}) => leg);
    const paired = new Set();
    for (const outgoing of debits) {
      const incoming = transferCredit(outgoing, credits, debits, matchTime);
      if (!incoming) continue;
      if (moneyManager && !samePrincipal(outgoing.leg.principal, incoming.leg.principal)) continue;
      const from = outgoing.entry;
      const to = incoming.entry;
      const kind = from.kind === "card_payment" || to.kind === "card_payment" ? "card_payment" : "transfer";
      rows.set(from.row, {...from, kind, counter_account: to.account, status: "ready", message: `입금 ${to.row}행과 연결`});
      rows.set(to.row, {...to, kind, counter_account: from.account, status: "transfer-linked", message: `출금 ${from.row}행에 포함`});
      paired.add(from.row);
      paired.add(to.row);
    }
    for (const [sameDirection, oppositeRows, oppositeLegs] of [[income, expense, debits], [expense, income, credits]]) {
      const pendingAccounts = new Set(oppositeLegs
        .filter(({entry}) => rows.get(entry.row).status === "transfer-review")
        .map(({entry}) => entry.counter_account));
      const markedAccounts = new Set(oppositeRows
        .filter(({entry, typedMarker}) => typedMarker && !paired.has(entry.row))
        .map(({entry}) => entry.account));
      for (const {entry, leg, typedMarker} of sameDirection) {
        const otherMarkedAccounts = markedAccounts.size - (markedAccounts.has(entry.account) ? 1 : 0);
        const markedCounterpart = typedMarker && otherMarkedAccounts > 0;
        if (!leg && (pendingAccounts.has(entry.account) || markedCounterpart)) {
          rows.set(entry.row, {...entry, status: "transfer-review", message: TRANSFER_REVIEW});
        }
      }
    }
  }
}

function canonicalJSON(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonicalJSON(value[key])).join(",") + "}";
}

export async function importFingerprint(rows) {
  if (!globalThis.crypto?.subtle) throw new Error("HTTPS 주소로 가계부를 열어 주세요.");
  const normalized = Object.fromEntries(rows.map(({row, ...fields}) => [String(row), fields]));
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonicalJSON(normalized)));
  return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, "0")).join("");
}

function addTransferCandidate(groups, entry, leg, typedMarker, direction) {
  if (direction !== "income" && direction !== "expense") return;
  const key = `${entry.transaction_date}:${entry.amount_krw}`;
  if (!groups.has(key)) groups.set(key, {income: [], expense: []});
  groups.get(key)[direction].push({entry, leg, typedMarker});
}

function addBlockedMoneyManagerLeg(groups, cells, positions, transaction_date, row) {
  // A bad memo or subcategory still leaves a potential counterpart that blocks automatic pairing.
  const {memo, subcategory, ...pairPositions} = positions;
  try {
    const {entry, leg} = normalize(cells, pairPositions, transaction_date, "type", true);
    if (leg) addTransferCandidate(groups, {row, ...entry}, leg, false, leg.direction);
  } catch { /* The row lacks the fields needed to identify a counterpart. */ }
}

function previewRows(workbook, positions, kindMode, moneyManager, matchTime = false) {
  const rows = new Map();
  const groups = new Map();
  const transferReview = moneyManager ? MONEY_MANAGER_TRANSFER_REVIEW : TRANSFER_REVIEW;
  for (const [number, cells] of workbook.rows) {
    if (number === 1) continue;
    const transaction_date = dateValue(cells[positions.transaction_date], workbook.date1904);
    try {
      const {entry: fields, leg, typedMarker} = normalize(cells, positions, transaction_date, kindMode, moneyManager);
      const entry = {row: number, ...fields};
      rows.set(number, {...entry, status: leg ? "transfer-review" : "ready", message: leg ? transferReview : ""});
      if (leg && moneyManager) {
        leg.principal = supportedPrincipal(cells);
        if (matchTime) leg.sourceTime = exactSourceTime(cells[positions.transaction_date]);
      }
      const direction = leg?.direction ?? (kindMode !== "type" || typedMarker ? entry.kind : null);
      addTransferCandidate(groups, entry, leg, typedMarker, direction);
    } catch (error) {
      rows.set(number, {row: number, transaction_date, status: "error", message: error.message});
      if (moneyManager) addBlockedMoneyManagerLeg(groups, cells, positions, transaction_date, number);
    }
  }
  reconcileTransfers(groups, rows, moneyManager, matchTime);
  return [...rows.values()];
}

function readyRows(rows) {
  return rows.filter(row => row.status === "ready").map(({status, message, ...row}) => row);
}

export async function previewWorkbook(workbook, custom = {}, kindMode = "type") {
  const firstRow = workbook.rows.get(1) ?? [];
  const moneyManager = hasMoneyManagerHeaders(firstRow);
  const fixedFormat = moneyManager ? moneyManagerFormat : null;
  const headers = firstRow.map(value => value === INVALID_CELL ? "" : trim(value));
  const columns = fixedFormat ? Object.values(fixedFormat) : headers.filter(Boolean);
  if (new Set(columns).size !== columns.length) throw new Error("서로 다른 열 제목을 사용해 주세요.");
  if (fixedFormat) kindMode = "type";
  const byName = new Map(columns.map(column => [keyOf(column), column]));
  // Use one projection so a re-import matches the original receipt after a ledger edit.
  const mapping = fixedFormat ? {...fixedFormat} : {};
  for (const [key, choices] of Object.entries(labels)) {
    if (fixedFormat) break;
    if (key === "kind" && kindMode !== "type") continue;
    const column = Object.hasOwn(custom, key)
      ? custom[key] : [...choices, key].map(alias => byName.get(keyOf(alias))).find(Boolean);
    if (!column) continue;
    if (Object.values(mapping).includes(column)) throw new Error("한 열을 두 항목에 연결할 수 없습니다.");
    mapping[key] = column;
  }
  const needed = kindMode === "type" ? [...required, "kind"] : required;
  const missing = needed.filter(key => !Object.hasOwn(mapping, key));
  const result = {sheets: workbook.sheets, sheet: workbook.sheet, columns, mapping, kindMode, fixedFormat, missing, rows: [], legacySource: null};
  if (missing.length) return result;
  // For Money Manager, the second "자산" heading is the balance. indexOf selects the first.
  const positions = Object.fromEntries(Object.entries(mapping).map(([key, column]) => [key, headers.indexOf(column)]));
  result.rows = previewRows(workbook, positions, kindMode, moneyManager, moneyManager);
  const normalized = readyRows(result.rows);
  if (normalized.length) result.legacySource = await importFingerprint(normalized);
  const {subcategory, ...priorPositions} = positions;
  if (fixedFormat || subcategory !== undefined) {
    // Keep older imports recognizable after adding a matching rule or category mapping.
    const rows = readyRows(previewRows(workbook, fixedFormat ? positions : priorPositions, kindMode, moneyManager));
    if (rows.length) {
      const source = await importFingerprint(rows);
      if (source !== result.legacySource) result.priorProjection = {source, rows};
    }
  }
  return result;
}
