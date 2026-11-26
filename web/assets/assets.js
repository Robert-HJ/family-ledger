const byId = id => document.getElementById(id);
const kinds = { cash: "현금", bank: "은행 계좌", savings: "저축", credit_card: "신용카드" };
const formatter = new Intl.NumberFormat("ko-KR");
const won = amount => formatter.format(amount) + "원";

const dialog = byId("settings");
const settings = byId("settings-form");
const dateField = byId("as-of");
let isOwner = false;
let selectedDate = null;
let requestNumber = 0;
let displayedAssets = [];

async function api(path, options) {
  const response = await fetch(path, options);
  const result = JSON.parse(await response.text(), (_key, value, context) => {
    if (typeof value === "number" && !Number.isSafeInteger(value) && context?.source) {
      return BigInt(context.source);
    }
    return value;
  });
  if (!response.ok) {
    const error = new Error(result.detail || "요청을 처리하지 못했습니다.");
    error.status = response.status;
    throw error;
  }
  return result;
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
  details.append(node("h3", asset.name), node("p", kinds[asset.kind] ?? "종류 미설정", "asset-kind"));
  if (isOwner) {
    const edit = node("button", "설정", "text-button edit");
    edit.type = "button";
    edit.setAttribute("aria-label", asset.name + " 설정");
    edit.addEventListener("click", () => showSettings(asset));
    details.append(edit);
  }

  const movements = node("dl", undefined, "movements");
  movements.append(
    movement("들어온 금액", asset.inflow_krw, "+", "incoming"),
    movement("나간 금액", asset.outflow_krw, "−", "outgoing"),
  );
  const total = node("div", undefined, "asset-total");
  total.append(
    node("small", "잔액"),
    node("strong", won(asset.balance_krw), asset.balance_krw < 0 ? "debt" : ""),
  );
  if (asset.unpaid_krw !== null) {
    total.append(node("p", "미납액 " + won(asset.unpaid_krw), asset.unpaid_krw > 0 ? "debt" : ""));
  }
  row.append(details, movements, total);
  return row;
}

async function loadBalances(cutoff, message = "") {
  const request = ++requestNumber;
  const query = cutoff ? "?" + new URLSearchParams({ as_of: cutoff }) : "";
  try {
    const result = await api("/api/assets" + query);
    if (request !== requestNumber) return;
    selectedDate = cutoff;
    dateField.value = result.as_of;
    displayedAssets = result.assets;
    byId("asset-list").replaceChildren(...result.assets.map(assetRow));
    byId("empty").hidden = result.assets.length > 0;
    byId("ledger").hidden = false;
    notice(message);
  } catch (error) {
    if (request === requestNumber) showError(error);
  }
}

function showSettings(asset) {
  byId("settings-title").textContent = asset ? "자산 설정" : "자산 추가";
  byId("asset-name").value = asset?.name ?? "";
  byId("asset-name").readOnly = Boolean(asset);
  byId("asset-kind").value = asset?.kind ?? "";
  byId("opening").value = asset?.opening_balance_krw ?? 0;
  byId("settings-error").textContent = "";
  dialog.showModal();
  byId(asset ? "asset-kind" : "asset-name").focus();
}

byId("date-form").addEventListener("submit", event => {
  event.preventDefault();
  loadBalances(dateField.value);
});
byId("today").addEventListener("click", () => loadBalances(null));
byId("add-asset").addEventListener("click", () => showSettings());
byId("cancel-settings").addEventListener("click", () => dialog.close());
settings.addEventListener("submit", async event => {
  event.preventDefault();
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
    await api("/api/assets", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name,
        kind: byId("asset-kind").value,
        opening_balance_krw: Number(byId("opening").value),
      }),
    });
    dialog.close();
    await loadBalances(selectedDate, "자산 설정을 저장했습니다.");
  } catch (error) {
    errorText.textContent = error.message || "자산 설정을 저장하지 못했습니다.";
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  try {
    const user = await api("/api/me");
    isOwner = user.role === "owner";
    byId("household").textContent = user.household_name;
    byId("add-asset").hidden = !isOwner;
    await loadBalances(null);
  } catch (error) {
    showError(error);
  }
}

initialize();
