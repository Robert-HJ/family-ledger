(() => {
  const preferenceKey = "family-ledger.appearance";
  const defaultTheme = "clear";
  const themeNames = {clear: "클리어", folio: "폴리오"};
  const legacyThemes = {mint: "clear", journal: "folio"};

  function resolveTheme(value) {
    if (typeof value !== "string") return null;
    if (Object.hasOwn(themeNames, value)) return value;
    return Object.hasOwn(legacyThemes, value) ? legacyThemes[value] : null;
  }

  function cookieTheme() {
    try {
      const value = document.cookie.split("; ").find(pair => pair.startsWith(preferenceKey + "="));
      return resolveTheme(value?.slice(preferenceKey.length + 1));
    } catch {
      return null;
    }
  }

  function savedTheme() {
    try {
      const theme = resolveTheme(localStorage.getItem(preferenceKey));
      if (theme) return theme;
    } catch {
      // Embedded previews may be denied access to local storage.
    }
    try {
      return cookieTheme() || resolveTheme(sessionStorage.getItem(preferenceKey));
    } catch {
      return null;
    }
  }

  function saveTheme(theme) {
    try {
      localStorage.setItem(preferenceKey, theme);
      return "local";
    } catch {
      // A first-party cookie can outlast this tab when local storage is unavailable.
      try {
        const secure = location.protocol === "https:" ? "; Secure" : "";
        document.cookie = `${preferenceKey}=${theme}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
        if (cookieTheme() === theme) return "cookie";
      } catch {
        // An isolated iframe can block cookies as well.
      }
    }
    try {
      sessionStorage.setItem(preferenceKey, theme);
      return "session";
    } catch {
      return null;
    }
  }

  const root = document.documentElement;
  const meta = document.querySelector('meta[name="theme-color"]');
  const browserColors = {clear: "#ffffff", folio: "#f6f0e3"};
  let urlTheme = resolveTheme(new URLSearchParams(location.search).get("theme"));
  let picker;

  function applyTheme(theme) {
    root.dataset.theme = theme;
    if (meta) meta.content = browserColors[theme];
    for (const button of picker?.querySelectorAll("[data-appearance-choice]") ?? []) {
      button.setAttribute("aria-pressed", String(button.dataset.appearanceChoice === theme));
    }
  }

  applyTheme(urlTheme || savedTheme() || defaultTheme);

  let channel;
  try {
    channel = new BroadcastChannel(preferenceKey);
    channel.onmessage = ({data}) => {
      const theme = resolveTheme(data);
      if (!theme || urlTheme) return;
      if (savedTheme() !== theme) saveTheme(theme);
      applyTheme(theme);
    };
  } catch {
    // Storage events still synchronize standard browser tabs.
  }

  window.addEventListener("storage", event => {
    if (!urlTheme && (event.key === preferenceKey || event.key === null)) {
      applyTheme(savedTheme() || defaultTheme);
    }
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted && !urlTheme) applyTheme(savedTheme() || defaultTheme);
  });

  function setUrlTheme(url, theme) {
    const fields = url.search.slice(1).split("&").filter(field => field && !new URLSearchParams(field).has("theme"));
    if (theme) fields.push("theme=" + theme);
    url.search = fields.join("&");
  }

  function chooseTheme(theme) {
    const storage = saveTheme(theme);
    urlTheme = storage ? null : theme;
    const url = new URL(location.href);
    setUrlTheme(url, urlTheme);
    if (location.href !== url.href) {
      try {
        history.replaceState(history.state, "", url);
      } catch {
        // The active page can still switch themes in a restricted iframe.
      }
    }
    applyTheme(theme);
    if (storage !== "local") channel?.postMessage(theme);
  }

  // A theme link previews a design without replacing the saved preference.
  // Carry that preview (or the only available preference) through app links.
  function carryTheme(event) {
    if (!urlTheme) return;
    const link = event.target.closest?.("a[href]");
    const href = link?.getAttribute("href");
    if (!href || href.startsWith("#") || link.hasAttribute("download")) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin || !/^\/(?:assets\/?|tools\/?)?$/.test(url.pathname)) return;
    if (resolveTheme(url.searchParams.get("theme"))) return;
    setUrlTheme(url, urlTheme);
    link.href = url;
    setTimeout(() => {
      if (link.href === url.href) link.setAttribute("href", href);
    }, 0);
  }
  document.addEventListener("click", carryTheme, true);
  document.addEventListener("auxclick", carryTheme, true);

  const previews = {
    clear: `
      <span class="appearance-preview preview-clear" aria-hidden="true">
        <span class="preview-clear-rail">
          <span class="preview-clear-brand"><span></span>가족 가계부</span>
          <span class="preview-clear-links"><span></span><span></span><span></span><span></span></span>
        </span>
        <span class="preview-clear-workspace">
          <strong class="preview-clear-title">우리 집 생활비</strong>
          <span class="preview-clear-heading"><b>2026년 12월</b><span>거래 입력 +</span></span>
          <span class="preview-clear-metrics">
            <span><span>월 순지출</span><strong>158,300원</strong></span>
            <span class="preview-chart"></span>
          </span>
          <span class="preview-clear-rows"><span></span><span></span><span></span></span>
        </span>
        <span class="preview-clear-dock"></span>
      </span>`,
    folio: `
      <span class="appearance-preview preview-folio" aria-hidden="true">
        <span class="preview-folio-mast">
          <strong>가족 가계부</strong>
          <span>장부 · 장보기 · 가족</span>
        </span>
        <span class="preview-folio-columns">
          <strong class="preview-folio-title">우리 집 생활비</strong>
          <span class="preview-folio-report">
            <span><span>월 순지출</span><strong>158,300원</strong></span>
            <span class="preview-chart"></span>
          </span>
          <span class="preview-folio-entries">
            <strong>거래 내역</strong>
            <span class="preview-folio-date">12월 7일</span>
            <span class="preview-folio-rows"><span></span><span></span></span>
          </span>
        </span>
      </span>`
  };

  document.addEventListener("DOMContentLoaded", () => {
    const trigger = document.querySelector(".appearance-trigger");
    if (!trigger) return;
    picker = document.createElement("dialog");
    picker.id = "appearance-picker";
    picker.setAttribute("aria-labelledby", "appearance-title");
    picker.innerHTML = `
      <div class="appearance-heading">
        <h2 id="appearance-title">테마 선택</h2>
        <button type="button" class="appearance-close" aria-label="닫기"></button>
      </div>
      <div class="appearance-options">
        ${Object.entries(themeNames).map(([theme, name]) => `
          <button type="button" class="appearance-choice" data-appearance-choice="${theme}">
            ${previews[theme]}
            <span class="appearance-name">${name}<span class="appearance-check" aria-hidden="true"></span></span>
          </button>
        `).join("")}
      </div>`;
    document.body.append(picker);
    applyTheme(root.dataset.theme);
    trigger.setAttribute("aria-controls", picker.id);
    trigger.addEventListener("click", () => {
      picker.showModal();
      picker.querySelector('[aria-pressed="true"]').focus();
    });
    picker.querySelector(".appearance-close").addEventListener("click", () => picker.close());
    picker.addEventListener("close", () => trigger.focus({preventScroll: true}));
    for (const button of picker.querySelectorAll("[data-appearance-choice]")) {
      button.addEventListener("click", () => {
        chooseTheme(button.dataset.appearanceChoice);
        picker.close();
      });
    }
  }, {once: true});
})();
