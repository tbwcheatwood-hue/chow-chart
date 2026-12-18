/* Real-time sync over Server-Sent Events with backoff and echo suppression. */

const EVENT_TYPES = [
  "shopping_updated",
  "week_updated",
  "pantry_updated",
  "media_progress",
  "recipe_updated",
];
const MIN_BACKOFF = 1000;
const MAX_BACKOFF = 30000;
const ECHO_WINDOW_MS = 1500;

let source = null;
let handlers = {};
let statusListener = null;
let status = "idle";
let backoff = MIN_BACKOFF;
let reconnectTimer = null;
let started = false;
let closed = false;
let heartbeatTimer = null;
let lastHeartbeat = 0;
const localMarks = new Map();

function now() {
  return Date.now();
}

export function syncState() {
  return {
    status,
    started,
    closed,
    backoff,
    listeners: EVENT_TYPES.reduce((count, type) => count + (handlers[type] ? 1 : 0), 0),
    localMarks: Object.fromEntries(localMarks),
  };
}

function setStatus(next) {
  if (status === next) return;
  status = next;
  if (typeof statusListener === "function") {
    try {
      statusListener(next);
    } catch (error) {
      /* A bad listener must not break the sync loop. */
    }
  }
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new CustomEvent("chow:sync-status", { detail: { status: next } }));
  }
}

export function markLocalMutation(type, windowMs = ECHO_WINDOW_MS) {
  const key = type || "any";
  const ttl = Number.isFinite(Number(windowMs)) ? Number(windowMs) : ECHO_WINDOW_MS;
  localMarks.set(key, now() + ttl);
  localMarks.set("any", now() + ttl);
}

function isLocalEcho(type) {
  const current = now();
  const own = localMarks.get(type);
  const any = localMarks.get("any");
  let marked = false;
  if (own !== undefined) {
    if (own > current) marked = true;
    else localMarks.delete(type);
  }
  if (any !== undefined) {
    if (any > current) marked = true;
    else localMarks.delete("any");
  }
  return marked;
}

function handleEvent(type, event) {
  let payload = null;
  try {
    payload = event && event.data ? JSON.parse(event.data) : {};
  } catch (error) {
    payload = { raw: event && event.data };
  }
  if (isLocalEcho(type)) return;
  const handler = handlers[type];
  if (typeof handler === "function") {
    try {
      handler(payload, type);
    } catch (error) {
      /* Keep other listeners working. */
    }
  }
  if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
    window.dispatchEvent(new CustomEvent("chow:event", { detail: { type, payload } }));
  }
}

function clearReconnect() {
  if (reconnectTimer !== null) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function stopHeartbeat() {
  if (heartbeatTimer !== null) {
    clearInterval(heartbeatTimer);
    heartbeatTimer = null;
  }
}

function detach() {
  clearReconnect();
  stopHeartbeat();
  if (source) {
    try {
      source.close();
    } catch (error) {
      /* ignore */
    }
    source = null;
  }
}

function scheduleReconnect() {
  if (closed || started === false) return;
  clearReconnect();
  const delay = backoff;
  backoff = Math.min(MAX_BACKOFF, backoff * 2);
  setStatus("reconnecting");
  if (typeof window === "undefined") return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (closed) return;
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      setStatus("offline");
      return;
    }
    connect();
  }, delay);
  if (typeof window !== "undefined" && typeof window.setTimeout === "function" && reconnectTimer && typeof reconnectTimer.unref === "function") {
    reconnectTimer.unref();
  }
}

function connect() {
  if (closed) return;
  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    setStatus("offline");
    return;
  }
  if (typeof EventSource === "undefined") {
    setStatus("unsupported");
    return;
  }
  detach();
  setStatus("connecting");
  try {
    source = new EventSource("/api/events", { withCredentials: true });
  } catch (error) {
    source = null;
    scheduleReconnect();
    return;
  }
  source.onopen = () => {
    backoff = MIN_BACKOFF;
    lastHeartbeat = now();
    setStatus("connected");
  };
  source.onerror = () => {
    if (source) {
      try {
        source.close();
      } catch (error) {
        /* ignore */
      }
      source = null;
    }
    if (closed) return;
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      setStatus("offline");
      return;
    }
    scheduleReconnect();
  };
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (event) => {
      lastHeartbeat = now();
      handleEvent(type, event);
    });
  }
  heartbeatTimer = setInterval(() => {
    if (source && source.readyState !== 2) return;
    scheduleReconnect();
  }, 20000);
  if (heartbeatTimer && typeof heartbeatTimer.unref === "function") heartbeatTimer.unref();
}

function handleOnline() {
  if (closed || !started) return;
  backoff = MIN_BACKOFF;
  clearReconnect();
  connect();
}

function handleOffline() {
  if (closed || !started) return;
  detach();
  setStatus("offline");
}

export function initSync(options = {}) {
  const { handlers: initialHandlers, onStatus } = options;
  if (initialHandlers && typeof initialHandlers === "object") {
    handlers = { ...initialHandlers };
  }
  if (typeof onStatus === "function") statusListener = onStatus;
  if (started && !closed) {
    if (source === null && typeof navigator !== "undefined" && navigator.onLine !== false) connect();
    return syncState();
  }
  closed = false;
  started = true;
  backoff = MIN_BACKOFF;
  if (typeof window !== "undefined") {
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);
  }
  connect();
  return syncState();
}

export function registerHandler(type, handler) {
  if (typeof handler === "function") handlers[type] = handler;
  return syncState();
}

export function closeSync() {
  closed = true;
  started = false;
  detach();
  if (typeof window !== "undefined") {
    window.removeEventListener("online", handleOnline);
    window.removeEventListener("offline", handleOffline);
  }
  setStatus("closed");
  return syncState();
}

export { EVENT_TYPES };
