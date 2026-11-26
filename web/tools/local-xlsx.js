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
const types = {
  income: "income", 수입: "income", expense: "expense", 지출: "expense",
  refund: "refund", 환불: "refund", transfer: "transfer", 이체: "transfer",
  card_payment: "card_payment", 카드대금납부: "card_payment",
};
const labels = {
  transaction_date: ["날짜", "거래일", "거래일자", "date"],
  kind: ["종류", "구분", "거래구분", "type"],
  account: ["자산", "결제수단", "계좌", "출금자산"],
  counter_account: ["상대 자산", "입금자산", "상대계좌"],
  category: ["분류", "카테고리", "대분류"],
  amount_krw: ["금액(원)", "금액", "원화금액", "amount"],
  memo: ["메모", "내용", "비고", "note"],
};
const required = ["transaction_date", "kind", "account", "amount_krw"];

const children = (parent, name) => [...(parent?.children ?? [])].filter(child => child.localName === name);
const first = (parent, name) => children(parent, name)[0];
const trim = value => {
  if (!value) return "";
  if (typeof value === "boolean") return "True";
  return String(value).trim();
};
const keyOf = value => value.replaceAll(" ", "").toLowerCase();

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

function cellValue(cell, strings) {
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
  if (type === "n") return Number(value);
  return value;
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
      cells[column - 1] = cellValue(cell, strings);
    }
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

function normalize(cells, positions, date1904) {
  const values = Object.fromEntries(Object.entries(positions).map(([key, index]) => [key, cells[index]]));
  if (Object.values(values).includes(INVALID_CELL)) {
    throw new Error("수식 또는 오류 셀을 값으로 변환한 뒤 다시 시도하세요.");
  }
  const transaction_date = dateValue(values.transaction_date, date1904);
  if (!transaction_date) throw new Error("날짜 값을 확인하세요.");
  const rawAmount = typeof values.amount_krw === "string" ? values.amount_krw.trim() : values.amount_krw;
  const amount_krw = typeof rawAmount === "string" && /^(?:\d+|\d{1,3}(?:,\d{3})+)$/.test(rawAmount)
    ? Number(rawAmount.replaceAll(",", "")) : rawAmount;
  if (!Number.isInteger(amount_krw) || amount_krw <= 0 || amount_krw > 9_000_000_000_000_000) {
    throw new Error("금액(원) 값을 확인하세요.");
  }
  const typeKey = keyOf(trim(values.kind));
  if (!Object.hasOwn(types, typeKey)) throw new Error("종류 값을 확인하세요.");
  const kind = types[typeKey];
  const transfer = kind === "transfer" || kind === "card_payment";
  const account = trim(values.account);
  const counter_account = trim(values.counter_account);
  const category = trim(values.category) || (transfer ? "이체" : Object.hasOwn(positions, "category") ? "" : "미분류");
  const memo = trim(values.memo);
  if (!account || !category || (transfer ? !counter_account || counter_account === account : counter_account)) {
    throw new Error("거래 종류와 분류, 출금·입금 자산을 확인하세요.");
  }
  if ([account, counter_account, category].some(value => [...value].length > NAME_LIMIT) || [...memo].length > MEMO_LIMIT) {
    throw new Error("자산·분류는 100자, 메모는 1,000자까지 입력하세요.");
  }
  return {transaction_date, kind, account, counter_account, category, amount_krw, memo};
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

export async function previewWorkbook(workbook, custom = {}) {
  const headers = (workbook.rows.get(1) ?? []).map(value => value === INVALID_CELL ? "" : trim(value));
  const columns = headers.filter(Boolean);
  if (new Set(columns).size !== columns.length) throw new Error("서로 다른 열 제목을 사용해 주세요.");
  const byName = new Map(columns.map(column => [keyOf(column), column]));
  const mapping = {};
  for (const [key, choices] of Object.entries(labels)) {
    const column = Object.hasOwn(custom, key)
      ? custom[key] : [...choices, key].map(alias => byName.get(keyOf(alias))).find(Boolean);
    if (!column) continue;
    if (Object.values(mapping).includes(column)) throw new Error("한 열을 두 항목에 연결할 수 없습니다.");
    mapping[key] = column;
  }
  const missing = required.filter(key => !Object.hasOwn(mapping, key));
  const result = {sheets: workbook.sheets, sheet: workbook.sheet, columns, mapping, missing, rows: [], legacySource: null};
  if (missing.length) return result;
  const positions = Object.fromEntries(Object.entries(mapping).map(([key, column]) => [key, headers.indexOf(column)]));
  const normalized = [];
  for (const [number, cells] of workbook.rows) {
    if (number === 1) continue;
    try {
      const row = normalize(cells, positions, workbook.date1904);
      normalized.push({row: number, ...row});
      result.rows.push({row: number, ...row, status: "ready", message: ""});
    } catch (error) {
      result.rows.push({row: number, status: "error", message: error.message});
    }
  }
  if (normalized.length) result.legacySource = await importFingerprint(normalized);
  return result;
}
