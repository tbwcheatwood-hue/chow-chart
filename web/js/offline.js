/* Queue kitchen writes on this device and send them when the network returns. */

import { ctx, takeState } from "./store.js";

const DB_NAME = "chow-chart";
const STORE = "outbox";
const DB_VERSION = 2;

const originalFetch = window.fetch.bind(window);
let replaying = false;
let started = false;
let authPaused = false;
let authMessage = "";
let changedDuringReplay = false;

function jsonResponse(payload) {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function requestPath(input) {
  const raw = typeof input === "string" ? input : input.url;
  return new URL(raw, window.location.origin).pathname;
}

function requestMethod(input, init) {
  const method = (init && init.method) || (typeof input !== "string" ? input.method : "GET");
  return String(method || "GET").toUpperCase();
}

function queuedPath(path) {
  return path === "/api/cook"
    || /^\/api\/shop\/[^/]+\/check$/.test(path)
    || /^\/api\/pantry\/lots\/[^/]+$/.test(path);
}

function readJsonBody(init) {
  const raw = init && init.body;
  if (typeof raw !== "string") return null;
  return JSON.parse(raw);
}

function newRequestKey() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return `q-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function labelFor(path) {
  if (path === "/api/cook") return "Cook a meal";
  if (/^\/api\/shop\/[^/]+\/check$/.test(path)) return "Check off a shop item";
  if (/^\/api\/pantry\/lots\/[^/]+$/.test(path)) return "Edit a pantry item";
  return "Saved action";
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "id", autoIncrement: true });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
    request.onblocked = () => reject(new Error("The offline queue is blocked by another tab."));
  });
}

async function addItem(item) {
  const db = await openDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).add(item);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function listItems() {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readonly");
      const request = tx.objectStore(STORE).getAll();
      request.onsuccess = () => resolve(request.result || []);
      request.onerror = () => reject(request.error);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function removeItem(id) {
  const db = await openDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).delete(id);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function updateItem(id, change) {
  const db = await openDb();
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      const store = tx.objectStore(STORE);
      const getRequest = store.get(id);
      getRequest.onsuccess = () => {
        const row = getRequest.result;
        if (!row) return;
        Object.assign(row, change);
        store.put(row);
      };
      getRequest.onerror = () => reject(getRequest.error);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

function lotDetail(lot) {
  if (lot.certainty === "unknown" || lot.quantity == null || lot.quantity === "") return "Amount unknown";
  const qty = Number(lot.quantity);
  const text = Number.isInteger(qty) ? String(qty) : String(Math.round(qty * 100) / 100);
  const prefix = lot.certainty === "estimate" ? "About " : "";
  return `${prefix}${text} ${lot.unit}`;
}

function eachLot(visit) {
  const pantry = ctx.state && ctx.state.pantry;
  if (!pantry) return;
  for (const place of ["fridge", "freezer", "cupboard"]) {
    for (const lot of pantry[place] || []) visit(lot);
  }
}

function applyOptimistic(path, body) {
  if (!ctx.state || !body) return;
  const shopCheck = path.match(/^\/api\/shop\/([^/]+)\/check$/);
  if (shopCheck) {
    for (const aisle of (ctx.state.shop && ctx.state.shop.aisles) || []) {
      for (const item of aisle.items || []) {
        if (item.id === shopCheck[1]) item.checked = Boolean(body.checked);
      }
    }
    return;
  }
  const lotEdit = path.match(/^\/api\/pantry\/lots\/([^/]+)$/);
  if (lotEdit) {
    eachLot((lot) => {
      if (lot.id !== lotEdit[1]) return;
      if (Object.prototype.hasOwnProperty.call(body, "unit") && body.unit) lot.unit = body.unit;
      if (Object.prototype.hasOwnProperty.call(body, "certainty") && body.certainty) lot.certainty = body.certainty;
      if (Object.prototype.hasOwnProperty.call(body, "use_first")) lot.use_first = Boolean(body.use_first);
      if (body.certainty === "unknown") lot.quantity = null;
      else if (Object.prototype.hasOwnProperty.call(body, "quantity")) lot.quantity = body.quantity;
      lot.detail = lotDetail(lot);
    });
    return;
  }
  if (path !== "/api/cook") return;
  for (const day of (ctx.state.week && ctx.state.week.days) || []) {
    for (const meal of day.meals || []) {
      if (meal.id === body.meal_id) meal.status = "cooked";
    }
  }
  for (const line of body.lines || []) {
    if (!line || !line.lot_id) continue;
    eachLot((lot) => {
      if (lot.id !== line.lot_id || lot.quantity == null) return;
      const next = Number(lot.quantity) - Number(line.quantity || 0);
      lot.quantity = Math.max(0, Math.round(next * 1000) / 1000);
      lot.detail = lotDetail(lot);
    });
  }
}

async function queuedResponse(path, body) {
  const storedBody = path === "/api/cook"
    ? { ...body, idempotency_key: body.idempotency_key || newRequestKey() }
    : body;
  await addItem({
    path,
    body: storedBody,
    held: false,
    error: "",
    label: labelFor(path),
    created_at: Date.now(),
  });
  applyOptimistic(path, storedBody);
  await refreshIndicator();
  await renderPanel();
  const payload = { queued: true };
  if (ctx.state) payload.state = ctx.state;
  return jsonResponse(payload);
}

async function refreshIndicator() {
  const node = document.getElementById("sync-status");
  if (!node) return;
  let items = [];
  try {
    items = await listItems();
  } catch (error) {
    node.textContent = "On this device";
    return;
  }
  const held = items.filter((item) => item.held).length;
  if (authPaused) node.textContent = "Pair again";
  else if (held) node.textContent = `${held} need a look`;
  else if (replaying) node.textContent = "Sending";
  else if (items.length) node.textContent = `${items.length} saved, not sent`;
  else node.textContent = "On this device";
}

async function renderPanel() {
  const panel = document.getElementById("sync-panel");
  const list = document.getElementById("sync-list");
  const note = document.getElementById("sync-panel-note");
  if (!panel || !list) return;
  let items = [];
  try {
    items = await listItems();
  } catch (error) {
    if (note) note.textContent = "This browser could not read the saved queue.";
    return;
  }
  if (note) {
    if (authPaused) {
      note.textContent = `This browser needs to pair again before saved actions can sync. Pair this browser, then press Resume sync.${authMessage ? ` (${authMessage})` : ""}`;
    } else {
      note.textContent = items.length
        ? "These actions were saved on this device. Retry a stuck item or delete it."
        : "Nothing is waiting to be sent.";
    }
  }
  let resume = panel.querySelector("[data-sync-resume]");
  if (authPaused) {
    if (!resume) {
      resume = document.createElement("button");
      resume.type = "button";
      resume.dataset.syncResume = "";
      resume.textContent = "Resume sync";
      if (note && note.parentNode === panel) note.insertAdjacentElement("afterend", resume);
      else panel.prepend(resume);
    }
  } else if (resume) {
    resume.remove();
  }
  const rows = items.map((item) => {
    const row = document.createElement("li");
    row.className = item.held ? "sync-item held" : "sync-item";
    const text = document.createElement("div");
    const heading = document.createElement("strong");
    heading.textContent = item.label || labelFor(item.path);
    const detail = document.createElement("p");
    detail.className = "note";
    detail.textContent = item.held
      ? `Needs a look: ${item.error || "the server did not accept it."}`
      : "Waiting for the connection.";
    text.append(heading, detail);
    const actions = document.createElement("div");
    actions.className = "sync-item-actions";
    if (item.held) {
      const retry = document.createElement("button");
      retry.type = "button";
      retry.dataset.syncRetry = String(item.id);
      retry.textContent = "Retry";
      actions.append(retry);
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.dataset.syncDelete = String(item.id);
    remove.textContent = "Delete";
    actions.append(remove);
    row.append(text, actions);
    return row;
  });
  list.replaceChildren(...rows);
}

let pendingOfflineState = null;
let pendingStateTimer = null;

function interactionBusy() {
  if (document.body.classList.contains("cook-mode-open")) return true;
  if (document.body.classList.contains("drawer-open")) return true;
  if (document.querySelector(".phone-qr-backdrop, #cook-mode-overlay")) return true;
  const active = document.activeElement;
  if (active && active.matches) {
    const tag = active.tagName ? active.tagName.toLowerCase() : "";
    if ((tag === "textarea" || tag === "select") && !active.disabled) return true;
    if (tag === "input" && !active.disabled && !["checkbox", "radio", "file", "button", "submit"].includes((active.type || "text").toLowerCase())) return true;
  }
  return false;
}

function applyOfflineState(data) {
  if (!data || !(data.state || data.today_view || data.version)) return;
  if (interactionBusy()) {
    pendingOfflineState = data;
    if (!pendingStateTimer) {
      pendingStateTimer = window.setInterval(() => {
        if (!pendingOfflineState) {
          window.clearInterval(pendingStateTimer);
          pendingStateTimer = null;
          return;
        }
        if (interactionBusy()) return;
        const next = pendingOfflineState;
        pendingOfflineState = null;
        window.clearInterval(pendingStateTimer);
        pendingStateTimer = null;
        takeState(next);
      }, 900);
    }
    return;
  }
  pendingOfflineState = null;
  takeState(data);
}

async function refreshState() {
  try {
    const response = await originalFetch("/api/state", { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) return;
    const data = await response.json();
    applyOfflineState(data);
  } catch (error) {
    /* The queue stays intact; the next reconnect or reload will refresh. */
  }
}

async function errorMessage(response) {
  try {
    const data = await response.json();
    if (data && data.error && data.error.message) return data.error.message;
  } catch (error) {
    /* Fall back to the generic status text below. */
  }
  return `The server answered ${response.status}.`;
}

async function replay() {
  if (replaying) return;
  if (authPaused) {
    await refreshIndicator();
    await renderPanel();
    return;
  }
  let items = [];
  try {
    items = await listItems();
  } catch (error) {
    await refreshIndicator();
    return;
  }
  if (!items.length || navigator.onLine === false) {
    await refreshIndicator();
    return;
  }
  replaying = true;
  changedDuringReplay = false;
  try {
    await refreshIndicator();
    for (const item of items) {
      if (item.held) continue;
      let response;
      try {
        response = await originalFetch(item.path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(item.body),
        });
      } catch (error) {
        break;
      }
      if (response.status === 401) {
        // The LAN pairing cookie expired. Keep every queued action intact and
        // pause replay until the browser pairs again.
        authPaused = true;
        authMessage = await errorMessage(response);
        const pairPanel = document.getElementById("lan-pair-panel");
        if (pairPanel) pairPanel.hidden = false;
        break;
      }
      if (response.status >= 400 && response.status < 500) {
        // A conflict, missing row, or bad request stays for a person to look at,
        // but later independent queued items still get their chance to sync.
        await updateItem(item.id, { held: true, error: await errorMessage(response) });
        changedDuringReplay = true;
        continue;
      }
      if (!response.ok) break;
      authPaused = false;
      authMessage = "";
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      await removeItem(item.id);
      changedDuringReplay = true;
      applyOfflineState(data);
    }
  } finally {
    replaying = false;
    if (changedDuringReplay && !authPaused) await refreshState();
    await refreshIndicator();
    await renderPanel();
  }
}

async function resumeSync() {
  authPaused = false;
  authMessage = "";
  await refreshIndicator();
  await renderPanel();
  await replay();
}

async function retryOne(id) {
  await updateItem(id, { held: false, error: "" });
  await refreshIndicator();
  await renderPanel();
  await replay();
}

async function deleteOne(id) {
  await removeItem(id);
  await refreshIndicator();
  await renderPanel();
}

function installPanel() {
  const button = document.getElementById("sync-status");
  const panel = document.getElementById("sync-panel");
  if (!button || !panel) return;
  button.setAttribute("aria-controls", "sync-panel");
  button.setAttribute("aria-expanded", panel.hidden ? "false" : "true");
  button.addEventListener("click", () => {
    panel.hidden = !panel.hidden;
    button.setAttribute("aria-expanded", panel.hidden ? "false" : "true");
    renderPanel();
  });
  const close = document.getElementById("sync-close");
  if (close) {
    close.addEventListener("click", () => {
      panel.hidden = true;
      button.setAttribute("aria-expanded", "false");
      button.focus();
    });
  }
  document.addEventListener("click", (event) => {
    const retry = event.target.closest("[data-sync-retry]");
    if (retry) {
      retryOne(Number(retry.dataset.syncRetry)).catch(() => refreshIndicator());
      return;
    }
    const remove = event.target.closest("[data-sync-delete]");
    if (remove) deleteOne(Number(remove.dataset.syncDelete)).catch(() => refreshIndicator());
    const resume = event.target.closest("[data-sync-resume]");
    if (resume) resumeSync().catch(() => refreshIndicator());
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      panel.hidden = true;
      button.setAttribute("aria-expanded", "false");
      button.focus();
    }
  });
}

async function patchedFetch(input, init) {
  const method = requestMethod(input, init);
  const path = requestPath(input);
  if (method !== "POST" || !queuedPath(path)) return originalFetch(input, init);
  let body = null;
  try {
    body = readJsonBody(init);
  } catch (error) {
    return originalFetch(input, init);
  }
  if (body == null) return originalFetch(input, init);
  if (navigator.onLine === false) return queuedResponse(path, body);
  try {
    return await originalFetch(input, init);
  } catch (error) {
    return queuedResponse(path, body);
  }
}

export function startOffline() {
  if (started) return;
  started = true;
  window.fetch = patchedFetch;
  installPanel();
  window.addEventListener("online", () => {
    if (!authPaused) replay();
  });
  window.addEventListener("offline", () => {
    refreshIndicator();
    renderPanel();
  });
  replay();
}
