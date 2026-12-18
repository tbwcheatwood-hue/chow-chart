/* Queue kitchen writes on this device and send them when the network returns. */

import { ctx, takeState } from "./store.js";

const DB_NAME = "chow-chart";
const STORE = "outbox";

const originalFetch = window.fetch.bind(window);
let replaying = false;
let started = false;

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

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "id", autoIncrement: true });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function addItem(item) {
  const db = await openDb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).add(item);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

async function listItems() {
  const db = await openDb();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readonly");
    const request = tx.objectStore(STORE).getAll();
    request.onsuccess = () => resolve(request.result || []);
    request.onerror = () => reject(request.error);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

async function removeItem(id) {
  const db = await openDb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    tx.objectStore(STORE).delete(id);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

function markHeld(id) {
  return openDb().then((db) => new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, "readwrite");
    const store = tx.objectStore(STORE);
    const getRequest = store.get(id);
    getRequest.onsuccess = () => {
      const row = getRequest.result;
      if (row) {
        row.held = true;
        store.put(row);
      }
    };
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  }));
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
  await addItem({ path, body, held: false });
  applyOptimistic(path, body);
  await refreshIndicator();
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
  if (items.some((item) => item.held)) {
    node.textContent = "needs a look";
    return;
  }
  if (replaying) {
    node.textContent = "Sending";
    return;
  }
  if (items.length) {
    node.textContent = "Saved, not sent";
    return;
  }
  node.textContent = "On this device";
}

async function replay() {
  if (replaying) return;
  let items = [];
  try {
    items = await listItems();
  } catch (error) {
    await refreshIndicator();
    return;
  }
  if (!items.length || items[0].held || navigator.onLine === false) {
    await refreshIndicator();
    return;
  }
  replaying = true;
  try {
    await refreshIndicator();
    for (const item of items) {
      if (item.held) break;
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
      if (response.status === 409) {
        await markHeld(item.id);
        break;
      }
      if (!response.ok) break;
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      await removeItem(item.id);
      if (data && (data.state || data.today_view || data.version)) takeState(data);
    }
  } finally {
    replaying = false;
    await refreshIndicator();
  }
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
  window.addEventListener("online", () => {
    replay();
  });
  replay();
}
