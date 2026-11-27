const sessionSignal = "family-ledger.session-change";

export function ledgerScope(profile) {
  return profile?.ledger_scope === "personal" ? "personal" : "shared";
}

export function requestedLedgerScope() {
  const scope = new URLSearchParams(location.search).get("scope");
  return ["personal", "shared"].includes(scope) ? scope : null;
}

export function ledgerScopeLabel(scope) {
  return scope === "personal" ? "내 장부" : "공동 생활비";
}

export function ledgerScopeVisibility(scope) {
  return scope === "personal" ? "나만 볼 수 있어요." : "가족 구성원 모두 볼 수 있어요.";
}

export function validLedgerMonth(month) {
  return /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month ?? "");
}

export function ledgerUrl(scope, {month, preset} = {}) {
  const params = new URLSearchParams({scope});
  if (month) params.set("month", month);
  if (preset) params.set("preset", preset);
  return "/?" + params;
}

export async function readLedgerAmounts(response) {
  return JSON.parse(await response.text(), function (key, value, context) {
    if (key.endsWith("_krw") && typeof value === "number") {
      const exact = this[key + "_exact"];
      if (typeof exact === "string") return BigInt(exact);
    }
    if (typeof value === "number" && !Number.isSafeInteger(value) && context?.source) {
      return BigInt(context.source);
    }
    return value;
  });
}

export function ledgerContext(profile) {
  return typeof profile?.id === "string" && profile.id && typeof profile.household_id === "string" && profile.household_id
    ? `${profile.id}/${profile.household_id}` : "";
}

export function applyLedgerContext(headers, profile) {
  const context = ledgerContext(profile);
  if (context) {
    if (headers instanceof Headers) headers.set("X-Ledger-Context", context);
    else headers["X-Ledger-Context"] = context;
  }
  return headers;
}

export function ledgerContextChanged(response) {
  return response.status === 409 && response.headers.get("X-Ledger-Context-Changed") === "1";
}

export function signalLedgerSessionChange() {
  try {
    localStorage.setItem(sessionSignal, "changed");
    localStorage.removeItem(sessionSignal);
  } catch {
    // A protected request still checks its identity when storage is unavailable.
  }
}

export function installLedgerRestoreGuard({getProfile, onChanged, onAnonymousSignal}) {
  const style = document.createElement("style");
  style.textContent = `
    body[data-ledger-suspended] > :not(#session-shield) { display: none !important; }
    #session-shield { width: min(440px, calc(100% - 32px)); margin: auto; padding: 24px;
      color: var(--text, #292624); background: var(--surface, white); border: 1px solid var(--line, #ddd6cc);
      border-radius: 8px; }
    #session-shield button { min-height: 44px; margin-top: 12px; padding-inline: 12px;
      border: 1px solid var(--accent, #a64132); border-radius: 5px; font-weight: 650; }
  `;
  document.head.append(style);
  const shield = document.createElement("dialog");
  shield.id = "session-shield";
  shield.hidden = true;
  shield.setAttribute("aria-labelledby", "session-shield-title");
  const title = document.createElement("h2");
  title.id = "session-shield-title";
  title.textContent = "가계부 로그인 확인";
  const status = document.createElement("p");
  status.setAttribute("role", "status");
  const retry = document.createElement("button");
  retry.type = "button";
  retry.textContent = "다시 확인";
  shield.append(title, status, retry);
  document.body.append(shield);
  shield.addEventListener("cancel", event => event.preventDefault());

  let suspended = null;
  function arm() {
    const profile = getProfile();
    if (!ledgerContext(profile)) return false;
    if (!suspended) suspended = {profile, focused: document.activeElement, request: null};
    document.body.dataset.ledgerSuspended = "";
    return true;
  }
  function cancelProbe() {
    const request = suspended?.request;
    if (!request) return;
    suspended.request = null;
    request.abort();
  }
  function reveal() {
    const {focused} = suspended;
    suspended = null;
    delete document.body.dataset.ledgerSuspended;
    if (shield.open) shield.close();
    shield.hidden = true;
    if (focused?.isConnected) focused.focus({preventScroll: true});
  }
  async function verify() {
    if (!suspended || suspended.request) return;
    const cached = suspended;
    const controller = new AbortController();
    cached.request = controller;
    shield.hidden = false;
    if (!shield.open) shield.showModal();
    status.textContent = "로그인 상태를 확인하고 있습니다.";
    retry.hidden = true;
    const timeout = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch("/api/me", {
        credentials: "same-origin", cache: "no-store", signal: controller.signal,
        headers: applyLedgerContext({Accept: "application/json"}, cached.profile),
      });
      let actual = "";
      if (response.status !== 401 && !ledgerContextChanged(response)) {
        if (!response.ok) throw new Error("Session check failed");
        actual = ledgerContext(await response.json());
        if (!actual) throw new Error("Session check returned no identity");
      }
      if (cached.request !== controller) return;
      const expected = ledgerContext(cached.profile);
      if (actual !== expected || ledgerContext(getProfile()) !== expected) onChanged();
      else reveal();
    } catch {
      if (cached.request !== controller) return;
      status.textContent = "연결을 확인한 뒤 다시 시도해 주세요.";
      retry.hidden = false;
      retry.focus();
    } finally {
      clearTimeout(timeout);
      if (cached.request === controller) cached.request = null;
    }
  }
  window.addEventListener("pagehide", event => {
    if (!event.persisted) return;
    arm();
    cancelProbe();
  });
  window.addEventListener("storage", event => {
    if (event.key !== sessionSignal || event.newValue === null) return;
    if (arm()) {
      // A newer login signal may refer to a different shared cookie.
      cancelProbe();
      verify();
    } else {
      onAnonymousSignal?.();
    }
  });
  window.addEventListener("pageshow", event => {
    if (!event.persisted) return;
    arm();
    verify();
  });
  window.addEventListener("online", verify);
  retry.addEventListener("click", verify);
}
