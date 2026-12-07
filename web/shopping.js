const ITEMS = "shopping/items";
const NOTIFICATIONS = "shopping/notifications";
const DEFAULT_LIST = "장보기";
const ITEM_REFRESH_MS = 5000;
const NOTIFICATION_REFRESH_MS = 10000;

function node(tag, value, className) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function setMessage(element, value) {
  element.textContent = value;
  element.hidden = !value;
}

// Cancel obsolete reads before writes and discard any response from a prior session.
function createFeed({api, path, key, delay, active, render, loadFailed}) {
  let timer = 0;
  let reader = null;
  let writer = null;
  let snapshot = null;

  function stop() {
    clearTimeout(timer);
    timer = 0;
    reader?.abort();
    reader = null;
  }

  function schedule() {
    if (!active()) return;
    timer = setTimeout(() => {
      timer = 0;
      refresh();
    }, delay);
  }

  async function refresh() {
    if (!active() || reader || writer || timer) return;
    if (document.body.hasAttribute("data-ledger-suspended")) {
      schedule();
      return;
    }
    const request = new AbortController();
    reader = request;
    const timeout = setTimeout(() => request.abort(), 15000);
    try {
      const result = (await api(path, {signal: request.signal}))?.[key];
      if (reader !== request || !active()) return;
      if (!Array.isArray(result)) throw new Error("Invalid shopping response");
      const value = JSON.stringify(result);
      if (value !== snapshot) {
        render(result);
        snapshot = value;
      }
    } catch {
      if (reader === request && active() && snapshot === null) loadFailed?.();
    } finally {
      clearTimeout(timeout);
      if (reader === request) {
        reader = null;
        schedule();
      }
    }
  }

  async function write(target, body, {busy, success, failure}) {
    if (!active() || writer || document.body.hasAttribute("data-ledger-suspended")) return;
    stop();
    const request = new AbortController();
    writer = request;
    const timeout = setTimeout(() => request.abort(), 15000);
    busy(true);
    try {
      await api(target, {method: "POST", body, signal: request.signal});
      if (writer === request) success?.();
    } catch (error) {
      if (writer === request) failure(error);
    } finally {
      clearTimeout(timeout);
      if (writer === request) {
        writer = null;
        busy(false);
        await refresh();
      }
    }
  }

  return {
    refresh, stop, write,
    reset() {
      stop();
      writer?.abort();
      writer = null;
      snapshot = null;
    }
  };
}

function mountNotifications(container, api, active, fallbackFocus, openList) {
  const panel = node("section", undefined, "shopping-notifications");
  panel.setAttribute("aria-label", "장보기 알림");
  panel.hidden = true;
  const header = node("div", undefined, "shopping-notification-head");
  const title = node("h2", "장보기 알림");
  const acknowledge = node("button", "알림 확인", "shopping-action");
  acknowledge.type = "button";
  const link = node("a", "목록 보기");
  link.href = "/#shopping";
  if (openList) link.addEventListener("click", event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openList();
  });
  header.append(title, link, acknowledge);
  const list = node("ul");
  list.tabIndex = 0;
  list.setAttribute("aria-label", "확인하지 않은 장보기 알림");
  list.setAttribute("role", "list");
  const error = node("p", "", "shopping-error");
  error.setAttribute("role", "alert");
  error.hidden = true;
  const status = node("p", "", "shopping-announcement");
  status.setAttribute("role", "status");
  panel.append(header, list, error);
  container.append(status, panel);
  let ids = [];
  let restoreFocus = false;
  const feed = createFeed({api, path: NOTIFICATIONS, key: "notifications", delay: NOTIFICATION_REFRESH_MS, active,
    render(notifications) {
      const previouslyUnread = new Set(ids);
      ids = notifications.map(({item_id}) => item_id);
      const focusInPanel = panel.contains(document.activeElement);
      list.replaceChildren(...notifications.map(({name, list_name, author_name}) =>
        node("li", `${author_name}님이 ${list_name}에 ‘${name}’ 품목을 추가했어요.`)));
      panel.hidden = !ids.length;
      const added = ids.filter(id => !previouslyUnread.has(id)).length;
      status.textContent = added ? `새 장보기 알림 ${added}건` : "";
      if ((!ids.length && focusInPanel) || (restoreFocus && document.activeElement === document.body)) {
        (ids.length ? acknowledge : fallbackFocus())?.focus({preventScroll: true});
      }
      restoreFocus = false;
    }
  });
  acknowledge.addEventListener("click", () => {
    setMessage(error, "");
    restoreFocus = document.activeElement === acknowledge;
    feed.write(`${NOTIFICATIONS}/read`, {item_ids: ids}, {
      busy: value => { acknowledge.disabled = value; },
      failure(err) {
        setMessage(error, err.message);
        restoreFocus = false;
        requestAnimationFrame(() => { if (!panel.hidden && document.activeElement === document.body) acknowledge.focus(); });
      }
    });
  });
  return {...feed, reset() {
    feed.reset();
    ids = [];
    restoreFocus = false;
    acknowledge.disabled = false;
    panel.hidden = true;
    list.replaceChildren();
    status.textContent = "";
    setMessage(error, "");
  }};
}

function mountItems(api, active, clientId, section) {
  const query = selector => section.querySelector(selector);
  const form = query("#shopping-form");
  const fields = query("#shopping-fields");
  const nameField = query("#shopping-name");
  const listField = query("#shopping-list-name");
  const status = query("#shopping-status");
  const error = query("#shopping-error");
  const feedback = query("#shopping-feedback");
  const lists = query("#shopping-lists");
  const choices = query("#shopping-list-names");
  let pendingDraft = null;
  let restoreItem = null;

  function setBusy(value) {
    fields.disabled = value;
    for (const button of lists.querySelectorAll("button")) button.disabled = value;
  }

  const feed = createFeed({api, path: ITEMS, key: "items", delay: ITEM_REFRESH_MS, active,
    loadFailed: () => setMessage(status, "장보기 목록을 불러오지 못했어요. 잠시 후 다시 확인합니다."),
    render(items) {
      const groups = new Map();
      for (const item of items) {
        if (!groups.has(item.list_name)) groups.set(item.list_name, []);
        groups.get(item.list_name).push(item);
      }
      const orderedNames = [...groups.keys()].filter(name => name !== DEFAULT_LIST).sort((a, b) => a.localeCompare(b, "ko"));
      if (groups.has(DEFAULT_LIST)) orderedNames.unshift(DEFAULT_LIST);
      const options = new Set([DEFAULT_LIST, ...orderedNames]);
      choices.replaceChildren(...[...options].map(name => new Option(name, name)));
      const previous = document.activeElement;
      const focusedItem = previous?.dataset.shoppingItem || (previous === document.body ? restoreItem : null);
      let nextFocus;
      lists.replaceChildren(...orderedNames.map(listName => {
        const group = node("section", undefined, "shopping-group");
        group.setAttribute("aria-label", listName === DEFAULT_LIST ? "장보기 목록" : listName);
        const list = node("ul");
        list.setAttribute("role", "list");
        list.append(...groups.get(listName).map(item => {
          const row = node("li");
          const button = node("button", "구매 완료", "shopping-action");
          button.type = "button";
          button.dataset.shoppingItem = item.id;
          button.setAttribute("aria-label", `${item.name} 구매 완료`);
          button.addEventListener("click", () => purchase(item, button));
          if (String(item.id) === focusedItem) nextFocus = button;
          row.append(node("span", item.name), button);
          return row;
        }));
        group.append(node("h3", listName), list);
        return group;
      }));
      restoreItem = null;
      if (focusedItem) (nextFocus || nameField).focus({preventScroll: true});
      setMessage(status, items.length ? "" : "구매할 품목이 없어요.");
    }
  });

  function purchase(item, button) {
    setMessage(error, "");
    feedback.textContent = "";
    restoreItem = document.activeElement === button ? String(item.id) : null;
    feed.write(`${ITEMS}/${encodeURIComponent(item.id)}/purchase`, {}, {
      busy: setBusy,
      success() { feedback.textContent = `‘${item.name}’ 구매를 완료했어요.`; },
      failure(err) {
        setMessage(error, err.message);
        if (restoreItem) requestAnimationFrame(() => {
          if (active() && button.isConnected && document.activeElement === document.body) button.focus();
        });
        restoreItem = null;
      }
    });
  }

  form.addEventListener("submit", event => {
    event.preventDefault();
    const name = nameField.value.trim();
    const list_name = listField.value.trim() || DEFAULT_LIST;
    if (!name) {
      setMessage(error, "구매할 품목을 입력해 주세요.");
      nameField.focus();
      return;
    }
    const signature = JSON.stringify([name, list_name]);
    if (pendingDraft?.signature !== signature) pendingDraft = {signature, id: clientId()};
    setMessage(error, "");
    feedback.textContent = "";
    const formHadFocus = document.activeElement === document.body || form.contains(document.activeElement);
    function restoreFormFocus() {
      if (formHadFocus && active() && (document.activeElement === document.body || form.contains(document.activeElement))) {
        fields.disabled = false;
        nameField.focus({preventScroll: true});
      }
    }
    feed.write(ITEMS, {name, list_name, client_id: pendingDraft.id}, {
      busy: setBusy,
      success() {
        pendingDraft = null;
        nameField.value = "";
        listField.value = list_name;
        feedback.textContent = `‘${name}’ 품목을 ${list_name} 목록에 추가했어요.`;
        restoreFormFocus();
      },
      failure(err) {
        setMessage(error, err.message);
        restoreFormFocus();
      }
    });
  });
  return {...feed, reset() {
    feed.reset();
    pendingDraft = null;
    restoreItem = null;
    setBusy(false);
    form.reset();
    lists.replaceChildren();
    choices.replaceChildren();
    setMessage(error, "");
    feedback.textContent = "";
    setMessage(status, "장보기 목록을 불러오는 중…");
  }};
}

export function mountShopping({api, container, fallbackFocus, section, clientId, openList}) {
  let enabled = false;
  let open = false;
  let paused = false;
  let pageHidden = false;
  const active = () => enabled && !paused && !pageHidden && document.visibilityState === "visible";
  const notifications = mountNotifications(container, api, active, fallbackFocus, openList);
  const items = section && mountItems(api, () => active() && open, clientId, section);
  function sync() {
    if (active()) notifications.refresh();
    else notifications.stop();
    if (active() && open) items?.refresh();
    else items?.stop();
  }
  document.addEventListener("visibilitychange", sync);
  window.addEventListener("pagehide", () => { pageHidden = true; sync(); });
  window.addEventListener("pageshow", () => { pageHidden = false; sync(); });
  return {
    setEnabled(value) {
      enabled = value;
      if (!value) {
        open = false;
        notifications.reset();
        items?.reset();
      }
      sync();
    },
    setPaused(value) { paused = value; sync(); },
    setOpen(value) { open = value; sync(); }
  };
}
