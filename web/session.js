const sessionSignal = "family-ledger.session-change";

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

export function watchLedgerSessionChanges(callback) {
  const listener = event => {
    if (event.key === sessionSignal && event.newValue !== null) callback();
  };
  window.addEventListener("storage", listener);
  return () => window.removeEventListener("storage", listener);
}
