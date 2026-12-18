/* Offline "Open on Phone" QR widget and deep-link view parsing.
   No dependencies, no external QR APIs. The server renders the SVG. */

const VIEW_MAP = {
  "meal-plan": "today",
  meal_plan: "today",
  mealplan: "today",
  today: "today",
  week: "week",
  shop: "shop",
  "shopping-list": "shop",
  shopping: "shop",
  "grocery-list": "shop",
  recipes: "recipes",
  pantry: "pantry",
};

const VIEW_PILLS = [
  ["meal-plan", "Meal Plan"],
  ["shop", "Shopping List"],
  ["today", "Today"],
];

const STYLE_ID = "phone-qr-style";

/* Only the server's minimal QR SVG is inserted as markup. Reject anything
   with active content or external references. */
export function isSafeQrSvg(svg) {
  if (typeof svg !== "string") return false;
  const text = svg.trim();
  if (!/^<svg[\s>]/i.test(text)) return false;
  if (/<\s*(script|foreignObject|iframe|object|embed|link|style|image|use|animate|set)\b/i.test(text)) return false;
  if (/\son[a-z]+\s*=/i.test(text)) return false;
  if (/(?:href|xlink:href)\s*=\s*["']\s*(?:javascript:|data:|https?:|\/\/)/i.test(text)) return false;
  if (/javascript:/i.test(text)) return false;
  return true;
}

export function getInitialViewFromUrl(locationObj) {
  const loc = locationObj || (typeof window !== "undefined" ? window.location : null);
  if (!loc) return null;
  const candidates = [];
  try {
    const search = typeof loc.search === "string" ? loc.search : "";
    if (search) candidates.push(search);
  } catch (error) { /* ignore */ }
  try {
    const hash = typeof loc.hash === "string" ? loc.hash : "";
    if (hash) {
      const body = hash.replace(/^#+/, "");
      if (body.toLowerCase().startsWith("view=")) {
        candidates.push(`?${body}`);
      } else if (body.startsWith("?")) {
        candidates.push(body);
      } else if (body && !body.startsWith("/")) {
        const single = body.split(/[?&]/)[0].trim();
        if (single) candidates.push(`?view=${encodeURIComponent(single)}`);
      }
    }
  } catch (error) { /* ignore */ }
  for (const query of candidates) {
    try {
      const params = new URLSearchParams(query);
      const raw = params.get("view");
      if (!raw) continue;
      const mapped = VIEW_MAP[String(raw).trim().toLowerCase()];
      if (mapped) return mapped;
    } catch (error) { /* ignore */ }
  }
  return null;
}

function ensureStyle() {
  if (typeof document === "undefined") return;
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = `
.phone-qr-trigger { display: inline-flex; align-items: center; gap: 0.4rem; cursor: pointer; }
.phone-qr-trigger svg { width: 1rem; height: 1rem; flex: none; }
.phone-qr-backdrop { position: fixed; inset: 0; z-index: 1100; background: rgba(20, 16, 12, 0.48); display: grid; place-items: center; padding: 1rem; }
.phone-qr-popover { position: relative; width: min(26rem, 100%); max-height: 92vh; overflow: auto; background: var(--paper, #fffaf2); color: var(--ink, #2b2520); border: 1px solid var(--line, #e7dac8); border-radius: 18px; box-shadow: 0 18px 50px rgba(0, 0, 0, 0.28); padding: 1rem 1.1rem 1.1rem; font-family: "Source Sans 3", "Liberation Sans", sans-serif; }
.phone-qr-popover header { display: flex; align-items: center; justify-content: space-between; gap: 0.6rem; margin-bottom: 0.6rem; }
.phone-qr-popover h2 { margin: 0; font-family: "Fraunces", Georgia, serif; font-size: 1.3rem; }
.phone-qr-close { width: 2.25rem; height: 2.25rem; padding: 0; border-radius: 999px; font-size: 1.2rem; line-height: 1; }
.phone-qr-pills, .phone-qr-networks { display: flex; flex-wrap: wrap; gap: 0.35rem; margin: 0.45rem 0; }
.phone-qr-pill { border-radius: 999px; padding: 0.3rem 0.7rem; font-size: 0.85rem; min-height: 2rem; }
.phone-qr-pill[aria-pressed="true"] { background: #4c5a34; border-color: #4c5a34; color: #ffffff; }
.phone-qr-popover button:focus-visible { outline: 3px solid #e8b54a; outline-offset: 2px; }
.phone-qr-popover button { background: var(--paper, #fffaf2); border: 1px solid var(--line, #e7dac8); color: var(--ink, #2b2520); border-radius: 10px; padding: 0.4rem 0.75rem; font: inherit; cursor: pointer; }
.phone-qr-popover button:disabled { opacity: 0.55; cursor: default; }
.phone-qr-frame { background: #ffffff !important; padding: 12px; border-radius: 12px; display: grid; place-items: center; margin: 0.6rem auto; width: fit-content; max-width: 100%; }
.phone-qr-frame .phone-qr-svg { display: grid; place-items: center; width: min(240px, 68vw); }
.phone-qr-frame svg { width: 100%; height: auto; display: block; background: #ffffff; }
.phone-qr-url { margin: 0.4rem 0; font-size: 0.9rem; word-break: break-all; color: var(--muted, #736a60); }
.phone-qr-network-text { font-size: 0.85rem; color: var(--muted, #736a60); margin: 0.35rem 0; }
.phone-qr-pair { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; margin: 0.4rem 0; font-size: 0.88rem; }
.phone-qr-pair[hidden] { display: none; }
.phone-qr-pair label { flex-direction: row; align-items: center; gap: 0.4rem; color: var(--ink, #2b2520); font-weight: 400; }
.phone-qr-countdown { font-variant-numeric: tabular-nums; color: var(--muted, #736a60); }
.phone-qr-warning { background: var(--peach, #f7d9c7); border: 1px solid var(--line, #e7dac8); border-radius: 10px; padding: 0.5rem 0.7rem; font-size: 0.86rem; margin: 0.5rem 0; }
.phone-qr-error { color: var(--burgundy, #7c2430); font-size: 0.9rem; margin: 0.4rem 0; }
.phone-qr-actions { display: flex; justify-content: flex-end; gap: 0.5rem; margin-top: 0.5rem; }
.phone-qr-fallback { padding: 1.5rem; text-align: center; color: #2b2520; }
.phone-qr-popover [hidden] { display: none !important; }
@media (max-width: 720px) {
  .phone-qr-trigger .phone-qr-label { display: none; }
  .phone-qr-trigger { padding: 0.45rem; }
}
`;
  document.head.appendChild(style);
}

let active = null;
let idCounter = 0;

function qrIcon() {
  return `<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><rect x="2" y="2" width="7" height="7" fill="none" stroke="currentColor" stroke-width="2"/><rect x="15" y="2" width="7" height="7" fill="none" stroke="currentColor" stroke-width="2"/><rect x="2" y="15" width="7" height="7" fill="none" stroke="currentColor" stroke-width="2"/><rect x="5" y="5" width="1.5" height="1.5" fill="currentColor"/><rect x="18" y="5" width="1.5" height="1.5" fill="currentColor"/><rect x="5" y="18" width="1.5" height="1.5" fill="currentColor"/><rect x="12" y="12" width="2" height="2" fill="currentColor"/><rect x="16" y="13" width="2" height="2" fill="currentColor"/><rect x="13" y="17" width="2" height="2" fill="currentColor"/><rect x="18" y="18" width="3" height="3" fill="currentColor"/></svg>`;
}

async function copyText(text) {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) { /* fall through */ }
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch (error) {
    return false;
  }
}

export function openPhoneQr(trigger) {
  ensureStyle();
  if (active) closePhoneQr();
  const uid = ++idCounter;
  const state = {
    view: "meal-plan",
    host: "",
    pair: false,
    data: null,
    requestId: 0,
    loading: false,
    error: "",
    deadline: 0,
    countdownHandle: null,
    copyTimer: null,
    trigger: trigger || (typeof document !== "undefined" ? document.activeElement : null),
    uid,
  };

  const backdrop = document.createElement("div");
  backdrop.className = "phone-qr-backdrop";
  backdrop.dataset.phoneQrBackdrop = "";
  backdrop.innerHTML = `
    <section class="phone-qr-popover" role="dialog" aria-modal="true" aria-labelledby="phone-qr-title-${uid}" data-phone-qr-popover>
      <header>
        <h2 id="phone-qr-title-${uid}">Open on Phone</h2>
        <button type="button" class="phone-qr-close" aria-label="Close" data-qr-close>×</button>
      </header>
      <div class="phone-qr-pills" role="group" aria-label="Target view" data-qr-views></div>
      <div class="phone-qr-networks" role="group" aria-label="Network" data-qr-networks></div>
      <div class="phone-qr-frame">
        <div class="phone-qr-svg" data-qr-svg><p class="phone-qr-fallback">Loading QR code…</p></div>
      </div>
      <p class="phone-qr-url" data-qr-url></p>
      <div class="phone-qr-pair" data-qr-pair hidden>
        <label><input type="checkbox" data-qr-pair-toggle> Auto-login for 5 minutes</label>
        <span class="phone-qr-countdown" data-qr-countdown></span>
        <button type="button" data-qr-regenerate hidden>New code</button>
      </div>
      <p class="phone-qr-warning" data-qr-warning hidden></p>
      <p class="phone-qr-error" role="alert" data-qr-error hidden></p>
      <div class="phone-qr-actions">
        <button type="button" data-qr-copy>Copy URL</button>
      </div>
    </section>`;

  const overlay = backdrop;
  const popover = overlay.querySelector("[data-phone-qr-popover]");
  const viewsEl = overlay.querySelector("[data-qr-views]");
  const networksEl = overlay.querySelector("[data-qr-networks]");
  const svgEl = overlay.querySelector("[data-qr-svg]");
  const urlEl = overlay.querySelector("[data-qr-url]");
  const pairBox = overlay.querySelector("[data-qr-pair]");
  const pairToggle = overlay.querySelector("[data-qr-pair-toggle]");
  const countdownEl = overlay.querySelector("[data-qr-countdown]");
  const regenBtn = overlay.querySelector("[data-qr-regenerate]");
  const warningEl = overlay.querySelector("[data-qr-warning]");
  const errorEl = overlay.querySelector("[data-qr-error]");
  const copyBtn = overlay.querySelector("[data-qr-copy]");
  const closeBtn = overlay.querySelector("[data-qr-close]");

  for (const [value, label] of VIEW_PILLS) {
    const pill = document.createElement("button");
    pill.type = "button";
    pill.className = "phone-qr-pill";
    pill.dataset.qrView = value;
    pill.textContent = label;
    pill.addEventListener("click", () => {
      if (state.view === value) return;
      state.view = value;
      load();
    });
    viewsEl.appendChild(pill);
  }

  function clearCountdown() {
    if (state.countdownHandle) {
      clearInterval(state.countdownHandle);
      state.countdownHandle = null;
    }
  }

  function paintCountdown() {
    if (!state.data || !state.data.auth_enabled || !state.pair) {
      countdownEl.textContent = "";
      regenBtn.hidden = true;
      return;
    }
    if (!state.deadline) {
      countdownEl.textContent = "";
      return;
    }
    const left = Math.max(0, Math.round((state.deadline - Date.now()) / 1000));
    if (left <= 0) {
      countdownEl.textContent = "Code expired";
      regenBtn.hidden = false;
      clearCountdown();
      return;
    }
    const minutes = Math.floor(left / 60);
    const seconds = left % 60;
    countdownEl.textContent = `${minutes}:${String(seconds).padStart(2, "0")} left`;
    regenBtn.hidden = true;
  }

  function startCountdown(seconds) {
    clearCountdown();
    const ttl = Number(seconds);
    if (!Number.isFinite(ttl) || ttl <= 0) {
      state.deadline = 0;
      paintCountdown();
      return;
    }
    state.deadline = Date.now() + ttl * 1000;
    paintCountdown();
    state.countdownHandle = setInterval(paintCountdown, 1000);
  }

  function hostOf(entry) {
    if (!entry) return "";
    if (typeof entry.host === "string" && entry.host) return entry.host;
    try {
      return new URL(entry.url).hostname;
    } catch (error) {
      return "";
    }
  }

  function activeHost() {
    const data = state.data;
    if (!data) return "";
    const urls = Array.isArray(data.urls) ? data.urls : [];
    if (state.host) {
      const match = urls.find((entry) => hostOf(entry) === state.host);
      if (match) return state.host;
    }
    if (data.selected_url) {
      const found = urls.find((entry) => entry.url === data.selected_url);
      if (found) return hostOf(found);
      try {
        const wanted = new URL(data.selected_url).hostname;
        const byHost = urls.find((entry) => hostOf(entry) === wanted);
        if (byHost) return hostOf(byHost);
      } catch (error) { /* ignore */ }
    }
    return urls.length ? hostOf(urls[0]) : "";
  }

  function selectedUrl() {
    const data = state.data;
    if (!data) return "";
    if (data.selected_url) return data.selected_url;
    const urls = Array.isArray(data.urls) ? data.urls : [];
    const current = activeHost();
    const match = urls.find((entry) => hostOf(entry) === current) || urls[0];
    return match ? match.url || "" : "";
  }

  function render() {
    const data = state.data;
    const loading = state.loading;
    popover.dataset.loading = loading ? "1" : "0";
    popover.setAttribute("aria-busy", loading ? "true" : "false");

    viewsEl.querySelectorAll("[data-qr-view]").forEach((pill) => {
      pill.setAttribute("aria-pressed", pill.dataset.qrView === state.view ? "true" : "false");
      pill.disabled = loading;
    });

    const urls = data && Array.isArray(data.urls) ? data.urls : [];
    networksEl.innerHTML = "";
    if (urls.length > 1) {
      const current = activeHost();
      for (const entry of urls) {
        const host = hostOf(entry);
        const button = document.createElement("button");
        button.type = "button";
        button.className = "phone-qr-pill phone-qr-network";
        button.dataset.qrHost = host;
        const kind = String(entry.kind || "").toLowerCase();
        const fallbackLabel = kind === "tailscale" ? "Tailscale" : kind === "custom" ? "Custom" : "Wi-Fi / LAN";
        button.textContent = `${entry.label || fallbackLabel} · ${host}`;
        button.setAttribute("aria-pressed", host === current ? "true" : "false");
        button.disabled = loading;
        button.addEventListener("click", () => {
          if (host === current) return;
          state.host = host;
          load();
        });
        networksEl.appendChild(button);
      }
    } else if (urls.length === 1) {
      const entry = urls[0];
      const kind = String(entry.kind || "").toLowerCase();
      const fallbackLabel = kind === "tailscale" ? "Tailscale" : kind === "custom" ? "Custom" : "Wi-Fi / LAN";
      const p = document.createElement("p");
      p.className = "phone-qr-network-text";
      p.textContent = `${entry.label || fallbackLabel} · ${hostOf(entry)}`;
      networksEl.appendChild(p);
    }

    if (!data) {
      svgEl.innerHTML = loading
        ? `<p class="phone-qr-fallback">Loading QR code…</p>`
        : `<p class="phone-qr-fallback">No QR code yet.</p>`;
    } else if (urls.length === 0) {
      svgEl.innerHTML = `<p class="phone-qr-fallback">No reachable network address was found.</p>`;
    } else {
      const svg = typeof data.svg === "string" ? data.svg.trim() : "";
      if (isSafeQrSvg(svg)) {
        svgEl.innerHTML = svg;
      } else {
        svgEl.innerHTML = `<p class="phone-qr-fallback">The QR code could not be drawn.</p>`;
      }
    }

    const url = selectedUrl();
    urlEl.textContent = url || "";
    urlEl.hidden = !url;

    pairBox.hidden = !(data && data.auth_enabled);
    pairToggle.checked = Boolean(data && data.auth_enabled && state.pair);
    pairToggle.disabled = loading || !(data && data.auth_enabled);
    paintCountdown();
    regenBtn.disabled = loading;

    const warning = data && data.lan_reachable === false ? String(data.warning || "This server is only reachable on this computer. Restart it with --host 0.0.0.0 to open it on a phone.") : "";
    warningEl.hidden = !warning;
    warningEl.textContent = warning;

    const error = state.error || "";
    errorEl.hidden = !error;
    errorEl.textContent = error;

    copyBtn.disabled = loading || !url;
  }

  async function load() {
    const token = ++state.requestId;
    state.loading = true;
    state.error = "";
    render();
    const params = new URLSearchParams();
    params.set("view", state.view);
    if (state.host) params.set("host", state.host);
    if (state.pair) params.set("pair", "1");
    try {
      const response = await fetch(`/api/phone-qr?${params.toString()}`, {
        cache: "no-store",
        credentials: "same-origin",
      });
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (token !== state.requestId) return;
      if (!response.ok) {
        throw (data && data.error) || { message: "Could not build the QR code." };
      }
      state.data = data || {};
      if (!state.data.auth_enabled) {
        state.pair = false;
        state.deadline = 0;
        clearCountdown();
      } else if (state.pair) {
        startCountdown(state.data.expires_in != null ? state.data.expires_in : 300);
      } else {
        state.deadline = 0;
        clearCountdown();
      }
      state.loading = false;
      render();
    } catch (error) {
      if (token !== state.requestId) return;
      state.loading = false;
      state.error = (error && error.message) || "Could not build the QR code.";
      render();
    }
  }

  pairToggle.addEventListener("change", () => {
    state.pair = Boolean(pairToggle.checked);
    state.deadline = 0;
    clearCountdown();
    load();
  });

  regenBtn.addEventListener("click", () => {
    state.pair = true;
    load();
  });

  copyBtn.addEventListener("click", async () => {
    const text = selectedUrl();
    if (!text) return;
    const ok = await copyText(text);
    if (state.copyTimer) clearTimeout(state.copyTimer);
    copyBtn.textContent = ok ? "Copied" : "Copy failed";
    state.copyTimer = setTimeout(() => {
      if (copyBtn && copyBtn.isConnected) copyBtn.textContent = "Copy URL";
    }, 1500);
  });

  closeBtn.addEventListener("click", () => closePhoneQr());

  function onKeyDown(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      closePhoneQr();
    }
  }
  function onBackdrop(event) {
    if (event.target === overlay) closePhoneQr();
  }

  document.addEventListener("keydown", onKeyDown);
  overlay.addEventListener("click", onBackdrop);
  document.body.appendChild(overlay);
  active = {
    overlay,
    state,
    cleanup() {
      state.requestId += 1;
      document.removeEventListener("keydown", onKeyDown);
      clearCountdown();
      if (state.copyTimer) clearTimeout(state.copyTimer);
    },
  };
  closeBtn.focus();
  load();
  return popover;
}

export function closePhoneQr() {
  if (!active) return;
  const current = active;
  active = null;
  try { current.cleanup(); } catch (error) { /* ignore */ }
  if (current.overlay && current.overlay.parentNode) current.overlay.parentNode.removeChild(current.overlay);
  const trigger = current.state && current.state.trigger;
  if (trigger && trigger.isConnected && typeof trigger.focus === "function") {
    try { trigger.focus(); } catch (error) { /* ignore */ }
  }
}

export function mountMealPlanQr(container) {
  if (typeof document === "undefined") return null;
  ensureStyle();
  const host = typeof container === "string" ? document.querySelector(container) : container;
  if (!host) return null;
  const existing = host.querySelector(".phone-qr-trigger");
  if (existing) return existing;
  const button = document.createElement("button");
  button.type = "button";
  button.className = "phone-qr-trigger no-print";
  button.dataset.phoneQrTrigger = "";
  button.setAttribute("aria-haspopup", "dialog");
  button.setAttribute("aria-label", "Open Meal Plan on phone");
  button.innerHTML = `${qrIcon()}<span class="phone-qr-label">Open on Phone</span>`;
  button.addEventListener("click", () => openPhoneQr(button));
  host.appendChild(button);
  return button;
}

export function initPhoneQr() {
  if (typeof document === "undefined") return;
  ensureStyle();
  document.querySelectorAll("[data-open-phone-qr]").forEach((node) => {
    if (node.dataset.phoneQrBound === "1") return;
    node.dataset.phoneQrBound = "1";
    node.addEventListener("click", () => openPhoneQr(node));
  });
  document.querySelectorAll("[data-meal-plan-qr]").forEach((node) => {
    if (node.querySelector(".phone-qr-trigger") || node.dataset.phoneQrMounted === "1") return;
    node.dataset.phoneQrMounted = "1";
    mountMealPlanQr(node);
  });
}
