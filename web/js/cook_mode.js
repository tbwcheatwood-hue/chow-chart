/* Hands-free Cook Mode overlay.
 *
 * Exports:
 *   parseDurations(text)          -> [{label, seconds, raw, start, end}]
 *   openCookMode(recipe, options) -> opens the full-screen overlay
 *   closeCookMode()               -> closes it and releases the wake lock
 *   initCookMode()                -> binds launch hooks (data-cook-mode, "chow:open-cook")
 *   registerRecipeLoader(fn)      -> override how a recipe id is fetched
 *
 * Nothing touches the DOM at module load, so parseDurations can be imported
 * and tested in Node.
 */

const DURATION_RE =
  /(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b(?:\s*(?:and\s+)?(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|m)\b)?|(\d+)\s*(?:[–—-]|to)\s*(\d+)\s*(?:minutes?|mins?)\b|(\d+(?:\.\d+)?)\s*(?:minutes?|mins?)\b|(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s)\b/gi;

export function formatDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const parts = [];
  if (hours) parts.push(`${hours} hr`);
  if (minutes) parts.push(`${minutes} min`);
  if (secs && !hours) parts.push(`${secs} sec`);
  return parts.join(" ") || "0 sec";
}

export function formatClock(seconds) {
  const total = Math.max(0, Math.ceil(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  if (hours) return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  return `${minutes}:${String(secs).padStart(2, "0")}`;
}

/* Find every duration in a step. Ranges use the lower bound ("20–25 minutes"
 * -> 20 minutes) so the cook checks early rather than late. */
export function parseDurations(text) {
  if (typeof text !== "string" || !text) return [];
  const found = [];
  DURATION_RE.lastIndex = 0;
  let match;
  while ((match = DURATION_RE.exec(text)) !== null) {
    const raw = match[0];
    let seconds = 0;
    let label = "";
    if (match[1] != null) {
      seconds = Number(match[1]) * 3600 + (match[2] != null ? Number(match[2]) * 60 : 0);
      label = formatDuration(seconds);
    } else if (match[3] != null) {
      seconds = Number(match[3]) * 60;
      label = raw.replace(/\s+/g, " ").trim();
    } else if (match[5] != null) {
      seconds = Number(match[5]) * 60;
      label = formatDuration(seconds);
    } else if (match[6] != null) {
      seconds = Number(match[6]);
      label = formatDuration(seconds);
    }
    seconds = Math.round(seconds);
    if (!Number.isFinite(seconds) || seconds <= 0) continue;
    found.push({ label, seconds, raw, start: match.index, end: match.index + raw.length });
  }
  return found;
}

const STYLE_ID = "cook-mode-styles";
const STYLES = `
#cook-mode-overlay {
  position: fixed; inset: 0; z-index: 1000; display: flex; flex-direction: column;
  background: #12140f; color: #f7f3e8; font-family: "Source Sans 3", "Liberation Sans", sans-serif;
  overflow: hidden;
}
#cook-mode-overlay[hidden] { display: none; }
#cook-mode-overlay .cm-head {
  display: flex; align-items: center; justify-content: space-between; gap: 1rem;
  padding: 0.75rem 1rem; border-bottom: 1px solid rgba(247, 243, 232, 0.18);
  flex-wrap: wrap;
}
#cook-mode-overlay .cm-title { margin: 0; font-family: "Fraunces", Georgia, serif; font-size: 1.25rem; color: #fff8e6; }
#cook-mode-overlay .cm-progress { font-size: 1rem; opacity: 0.8; }
#cook-mode-overlay .cm-head-actions { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
#cook-mode-overlay button, #cook-mode-overlay input, #cook-mode-overlay select {
  min-height: 56px; min-width: 56px; font-size: 1.0625rem; border-radius: 12px;
  border: 1px solid rgba(247, 243, 232, 0.35); background: #23281f; color: #f7f3e8;
  padding: 0.5rem 1rem; cursor: pointer; touch-action: manipulation;
}
#cook-mode-overlay button:focus-visible, #cook-mode-overlay input:focus-visible {
  outline: 3px solid #f2c14e; outline-offset: 2px;
}
#cook-mode-overlay button.cm-primary { background: #e8b54a; color: #1b1a12; border-color: #e8b54a; font-weight: 700; }
#cook-mode-overlay button:disabled { opacity: 0.35; cursor: default; }
#cook-mode-overlay .cm-servings { display: inline-flex; align-items: center; gap: 0.5rem; font-size: 1rem; }
#cook-mode-overlay .cm-servings input { width: 4.5rem; text-align: center; }
#cook-mode-overlay .cm-body { flex: 1; display: flex; min-height: 0; position: relative; }
#cook-mode-overlay .cm-stage {
  flex: 1; display: flex; flex-direction: column; justify-content: center;
  padding: 1.5rem clamp(1rem, 5vw, 4rem); gap: 1.25rem; overflow-y: auto;
}
#cook-mode-overlay .cm-step-text {
  margin: 0; font-family: "Fraunces", Georgia, serif; font-weight: 500;
  font-size: clamp(1.6rem, 4.2vw, 2.75rem); line-height: 1.25; color: #fff8e6;
  max-width: 48ch;
}
#cook-mode-overlay .cm-timer-chips { display: flex; flex-wrap: wrap; gap: 0.625rem; }
#cook-mode-overlay .cm-timer-chip {
  background: #2f3a29; border-color: #e8b54a; color: #fff3cf; font-weight: 600;
  display: inline-flex; align-items: center; gap: 0.5rem;
}
#cook-mode-overlay .cm-timer-chip:hover { background: #3c4a33; }
#cook-mode-overlay .cm-nav { display: flex; justify-content: space-between; gap: 1rem; padding: 1rem; border-top: 1px solid rgba(247, 243, 232, 0.18); }
#cook-mode-overlay .cm-nav button { flex: 1; max-width: 20rem; font-size: 1.15rem; font-weight: 600; }
#cook-mode-overlay .cm-timers {
  display: flex; flex-wrap: wrap; gap: 0.75rem; padding: 0.75rem 1rem;
  border-top: 1px solid rgba(247, 243, 232, 0.18); background: #1a1e16;
}
#cook-mode-overlay .cm-timer-pill {
  display: inline-flex; align-items: center; gap: 0.625rem; padding: 0.375rem 0.375rem 0.375rem 0.875rem;
  border-radius: 999px; background: #2c3526; border: 1px solid #e8b54a;
}
#cook-mode-overlay .cm-timer-pill.done { background: #6b2f2f; animation: cm-pulse 0.9s ease-in-out infinite alternate; }
#cook-mode-overlay .cm-timer-pill .cm-clock { font-variant-numeric: tabular-nums; font-weight: 700; font-size: 1.15rem; min-width: 4ch; }
#cook-mode-overlay .cm-timer-pill button { min-height: 44px; min-width: 44px; padding: 0.25rem 0.6rem; font-size: 0.95rem; }
@keyframes cm-pulse { from { box-shadow: 0 0 0 0 rgba(242, 193, 78, 0.25); } to { box-shadow: 0 0 0 10px rgba(242, 193, 78, 0); } }
#cook-mode-overlay .cm-drawer-toggle { background: #2f3a29; }
#cook-mode-overlay .cm-ingredients {
  position: absolute; top: 0; right: 0; bottom: 0; width: min(24rem, 88vw);
  background: #f7f3e8; color: #1f1d16; padding: 1rem; overflow-y: auto;
  transform: translateX(100%); transition: transform 180ms ease; box-shadow: -12px 0 30px rgba(0, 0, 0, 0.35);
  z-index: 3;
}
#cook-mode-overlay .cm-ingredients.open { transform: translateX(0); }
#cook-mode-overlay .cm-ingredients h2 { margin: 0 0 0.75rem; font-family: "Fraunces", Georgia, serif; }
#cook-mode-overlay .cm-ingredient {
  display: flex; align-items: center; gap: 0.75rem; min-height: 56px; padding: 0.25rem 0;
  border-bottom: 1px solid #ddd3bf; font-size: 1.05rem; cursor: pointer;
}
#cook-mode-overlay .cm-ingredient input { min-height: 28px; min-width: 28px; accent-color: #3d5a2a; }
#cook-mode-overlay .cm-ingredient.checked { text-decoration: line-through; opacity: 0.55; }
#cook-mode-overlay .cm-ingredients .cm-close-drawer { background: #e6dcc8; color: #1f1d16; border-color: #c9bda4; width: 100%; margin-top: 0.75rem; }
#cook-mode-overlay .cm-status { padding: 0 1rem 0.5rem; font-size: 0.875rem; opacity: 0.75; }
@media (prefers-reduced-motion: reduce) {
  #cook-mode-overlay .cm-ingredients { transition: none; }
  #cook-mode-overlay .cm-timer-pill.done { animation: none; }
}
`;

function escHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

let overlay = null;
let state = null;
let loader = null;
let bound = false;
let audioCtx = null;
let wakeLock = null;

function ensureStyles() {
  if (typeof document === "undefined" || document.getElementById(STYLE_ID)) return;
  const style = document.createElement("style");
  style.id = STYLE_ID;
  style.textContent = STYLES;
  document.head.appendChild(style);
}

function normalizeSteps(recipe) {
  let steps = recipe && recipe.steps;
  if (!Array.isArray(steps)) steps = [];
  const cleaned = steps
    .map((step) => (typeof step === "string" ? { text: step } : { text: step && step.text ? String(step.text) : "" }))
    .filter((step) => step.text.trim());
  if (!cleaned.length) cleaned.push({ text: "Cook it the way you already do.", seconds: null });
  return cleaned;
}

function normalizeLines(recipe) {
  const source = recipe && ((Array.isArray(recipe.lines) && recipe.lines.length) ? recipe.lines : (recipe.ingredients || []));
  if (!Array.isArray(source)) return [];
  return source.map((line) => {
    if (typeof line === "string") return { name: line, quantity: null, unit: "", optional: false };
    if (!line || typeof line !== "object") return { name: "", quantity: null, unit: "", optional: false };
    return {
      name: line.name || line.raw_text || line.raw || "",
      quantity: line.quantity != null ? line.quantity : null,
      unit: line.unit || "",
      optional: Boolean(line.optional),
    };
  }).filter((line) => line.name);
}

function trimNum(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "";
  return String(Math.round(n * 100) / 100);
}

function scaledLine(line, scale) {
  if (line.quantity == null || line.quantity === "") return line.unit ? `${line.name} (${line.unit})` : line.name;
  const qty = trimNum(Number(line.quantity) * scale);
  return `${qty}${line.unit ? ` ${line.unit}` : ""} ${line.name}`.trim();
}

function playChime() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    if (!audioCtx) audioCtx = new Ctx();
    if (audioCtx.state === "suspended") {
      const resumed = audioCtx.resume();
      if (resumed && typeof resumed.catch === "function") resumed.catch(() => {});
    }
    const now = audioCtx.currentTime;
    [880, 1320].forEach((freq, index) => {
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, now + index * 0.22);
      gain.gain.exponentialRampToValueAtTime(0.25, now + index * 0.22 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + index * 0.22 + 0.35);
      osc.connect(gain).connect(audioCtx.destination);
      osc.start(now + index * 0.22);
      osc.stop(now + index * 0.22 + 0.4);
    });
  } catch (error) {
    /* Audio is a nicety; the visual pulse still shows. */
  }
}

async function requestWakeLock() {
  if (!state || !state.open) return;
  if (typeof navigator === "undefined" || !navigator.wakeLock || typeof navigator.wakeLock.request !== "function") return;
  const currentState = state;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (!state || state !== currentState || !state.open) {
      if (lock && typeof lock.release === "function") {
        try { const released = lock.release(); if (released && typeof released.catch === "function") released.catch(() => {}); } catch (error) { /* already released */ }
      }
      return;
    }
    wakeLock = lock;
    if (lock && typeof lock.addEventListener === "function") {
      lock.addEventListener("release", () => { if (wakeLock === lock) wakeLock = null; });
    }
    updateStatus("Screen stays awake while cooking.");
  } catch (error) {
    updateStatus("Screen wake lock is not available in this browser.");
  }
}

async function releaseWakeLock() {
  const lock = wakeLock;
  wakeLock = null;
  if (lock && typeof lock.release === "function") {
    try { await lock.release(); } catch (error) { /* already released */ }
  }
}

function updateStatus(message) {
  if (!overlay) return;
  const node = overlay.querySelector(".cm-status");
  if (node) node.textContent = message || "";
}

function stepEls() {
  return overlay ? {
    text: overlay.querySelector(".cm-step-text"),
    chips: overlay.querySelector(".cm-timer-chips"),
    progress: overlay.querySelector(".cm-progress"),
    prev: overlay.querySelector('[data-cm="prev"]'),
    next: overlay.querySelector('[data-cm="next"]'),
    timers: overlay.querySelector(".cm-timers"),
    ingredients: overlay.querySelector(".cm-ingredients"),
    lines: overlay.querySelector(".cm-lines"),
    servings: overlay.querySelector(".cm-servings input"),
    drawerToggle: overlay.querySelector('[data-cm="ingredients"]'),
  } : {};
}

function renderIngredients() {
  if (!overlay || !state) return;
  const els = stepEls();
  const base = Number(state.recipe.servings) || 1;
  const scale = state.servings && base ? state.servings / base : 1;
  const lines = state.lines;
  els.lines.innerHTML = lines.length
    ? lines.map((line, index) => `
        <label class="cm-ingredient${state.checked.has(index) ? " checked" : ""}">
          <input type="checkbox" data-cm-line="${index}"${state.checked.has(index) ? " checked" : ""}>
          <span>${escHtml(scaledLine(line, scale))}${line.optional ? " <em>(optional)</em>" : ""}</span>
        </label>`).join("")
    : `<p>No ingredient list for this recipe.</p>`;
  if (els.drawerToggle) {
    els.drawerToggle.textContent = `Ingredients (${state.checked.size}/${lines.length})`;
  }
}

function renderStep() {
  if (!overlay || !state) return;
  const els = stepEls();
  const step = state.steps[state.index];
  const durations = parseDurations(step.text || "");
  els.text.textContent = step.text || "";
  els.progress.textContent = `Step ${state.index + 1} of ${state.steps.length}`;
  els.prev.disabled = state.index === 0;
  els.next.disabled = state.index >= state.steps.length - 1;
  els.chips.innerHTML = durations.length
    ? durations.map((item, index) => `
        <button type="button" class="cm-timer-chip" data-cm-timer="${index}" data-seconds="${item.seconds}" data-label="${escHtml(item.label)}">
          <span aria-hidden="true">⏱</span> Start ${escHtml(item.label)} timer
        </button>`).join("")
    : "";
  state.durations = durations;
  renderIngredients();
}

function renderTimers() {
  if (!overlay || !state) return;
  const host = stepEls().timers;
  if (!state.timers.length) {
    host.innerHTML = "";
    host.hidden = true;
    return;
  }
  host.hidden = false;
  host.innerHTML = state.timers.map((timer) => `
    <span class="cm-timer-pill${timer.done ? " done" : ""}" data-timer-id="${escHtml(timer.id)}">
      <span>${escHtml(timer.label)}</span>
      <span class="cm-clock">${timer.done ? "Done" : formatClock(timer.remaining)}</span>
      <button type="button" data-cm-cancel-timer="${escHtml(timer.id)}" aria-label="Cancel ${escHtml(timer.label)} timer">✕</button>
    </span>`).join("");
}

function tickTimers() {
  if (!state) return;
  const now = Date.now();
  let changed = false;
  let finished = [];
  for (const timer of state.timers) {
    if (timer.done) continue;
    const remaining = (timer.endsAt - now) / 1000;
    if (remaining <= 0) {
      timer.remaining = 0;
      timer.done = true;
      finished.push(timer);
      changed = true;
    } else if (Math.abs(timer.remaining - remaining) >= 0.5) {
      timer.remaining = remaining;
      changed = true;
    }
  }
  if (changed) renderTimers();
  for (const timer of finished) {
    updateStatus(`${timer.label} timer finished.`);
    playChime();
  }
}

function startTimer(label, seconds) {
  if (!state || !overlay) return;
  const timer = {
    id: `t${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    label: label || formatDuration(seconds),
    total: seconds,
    remaining: seconds,
    endsAt: Date.now() + seconds * 1000,
    done: false,
  };
  state.timers.push(timer);
  renderTimers();
  updateStatus(`${timer.label} timer started.`);
}

function cancelTimer(id) {
  if (!state) return;
  state.timers = state.timers.filter((timer) => timer.id !== id);
  renderTimers();
}

function goTo(index) {
  if (!state) return;
  const next = Math.min(state.steps.length - 1, Math.max(0, index));
  if (next === state.index) return;
  state.index = next;
  if (overlay) overlay.dataset.step = String(next);
  renderStep();
}

function onKeyDown(event) {
  if (!state || !state.open) return;
  if (event.key === "Escape") {
    event.preventDefault();
    closeCookMode();
    return;
  }
  const tag = (event.target && event.target.tagName || "").toLowerCase();
  const typing = tag === "input" || tag === "textarea" || tag === "select";
  if (typing && event.key !== "Escape") return;
  if (event.key === "ArrowRight" || event.key === " ") {
    if (tag === "button" && event.key === " ") return;
    event.preventDefault();
    goTo(state.index + 1);
  } else if (event.key === "ArrowLeft") {
    event.preventDefault();
    goTo(state.index - 1);
  }
}

function onVisibilityChange() {
  if (state && state.open && document.visibilityState === "visible") {
    requestWakeLock();
  }
}

function onTouchStart(event) {
  if (!state || !event.touches || event.touches.length !== 1) return;
  state.touch = { x: event.touches[0].clientX, y: event.touches[0].clientY };
}

function onTouchEnd(event) {
  if (!state || !state.touch || !event.changedTouches || !event.changedTouches.length) return;
  const dx = event.changedTouches[0].clientX - state.touch.x;
  const dy = event.changedTouches[0].clientY - state.touch.y;
  state.touch = null;
  if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
  if (dx < 0) goTo(state.index + 1);
  else goTo(state.index - 1);
}

function buildOverlay(recipe, options) {
  if (overlay) overlay.remove();
  overlay = document.createElement("div");
  overlay.id = "cook-mode-overlay";
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-label", `Cook ${recipe.title || "recipe"}`);
  const baseServings = Math.max(1, Number(options.servings) || Number(recipe.servings) || 1);
  overlay.innerHTML = `
    <header class="cm-head">
      <div>
        <p class="cm-progress" aria-live="polite"></p>
        <h1 class="cm-title">${escHtml(recipe.title || "Cook Mode")}</h1>
      </div>
      <div class="cm-head-actions">
        <label class="cm-servings">Servings
          <input type="number" min="1" step="1" value="${escHtml(baseServings)}" aria-label="Servings">
        </label>
        <button type="button" class="cm-drawer-toggle" data-cm="ingredients" aria-expanded="false">Ingredients</button>
        <button type="button" data-cm="close" aria-label="Exit Cook Mode">Exit</button>
      </div>
    </header>
    <div class="cm-body">
      <div class="cm-stage">
        <p class="cm-step-text"></p>
        <div class="cm-timer-chips" role="group" aria-label="Timers in this step"></div>
      </div>
      <aside class="cm-ingredients" aria-label="Ingredients">
        <h2>Ingredients</h2>
        <div class="cm-lines"></div>
        <button type="button" class="cm-close-drawer" data-cm="close-ingredients">Close ingredients</button>
      </aside>
    </div>
    <div class="cm-timers" aria-live="polite" hidden></div>
    <p class="cm-status" role="status"></p>
    <nav class="cm-nav" aria-label="Steps">
      <button type="button" data-cm="prev">← Back</button>
      <button type="button" class="cm-primary" data-cm="next">Next →</button>
    </nav>`;
  document.body.appendChild(overlay);
  document.body.classList.add("cook-mode-open");

  overlay.addEventListener("click", (event) => {
    if (!state) return;
    const target = event.target.closest("button, [data-cm], [data-cm-timer], [data-cm-cancel-timer]");
    if (!target) return;
    if (target.dataset.cmCancelTimer) {
      cancelTimer(target.dataset.cmCancelTimer);
      return;
    }
    if (target.dataset.cmTimer != null) {
      const chip = state.durations[Number(target.dataset.cmTimer)];
      const seconds = Number(target.dataset.seconds) || (chip && chip.seconds) || 0;
      if (seconds > 0) startTimer(target.dataset.label || (chip && chip.label), seconds);
      return;
    }
    const action = target.dataset.cm;
    if (action === "prev") goTo(state.index - 1);
    else if (action === "next") goTo(state.index + 1);
    else if (action === "close") closeCookMode();
    else if (action === "ingredients" || action === "close-ingredients") {
      const open = action === "ingredients" && !stepEls().ingredients.classList.contains("open");
      stepEls().ingredients.classList.toggle("open", open);
      stepEls().drawerToggle.setAttribute("aria-expanded", String(open));
    }
  });
  overlay.addEventListener("change", (event) => {
    if (!state) return;
    const line = event.target.closest("[data-cm-line]");
    if (line) {
      const index = Number(line.dataset.cmLine);
      if (line.checked) state.checked.add(index);
      else state.checked.delete(index);
      renderIngredients();
      return;
    }
    if (event.target.closest(".cm-servings input")) {
      const value = Math.max(1, Number(event.target.value) || 1);
      state.servings = value;
      renderIngredients();
    }
  });
  overlay.addEventListener("input", (event) => {
    if (!state) return;
    if (event.target.closest(".cm-servings input")) {
      const value = Math.max(1, Number(event.target.value) || 1);
      state.servings = value;
      renderIngredients();
    }
  });
  overlay.addEventListener("touchstart", onTouchStart, { passive: true });
  overlay.addEventListener("touchend", onTouchEnd, { passive: true });
}

export function isCookModeOpen() {
  return Boolean(state && state.open);
}

export function closeCookMode() {
  if (!state) return;
  state.open = false;
  if (state.ticker) window.clearInterval(state.ticker);
  document.removeEventListener("keydown", onKeyDown);
  document.removeEventListener("visibilitychange", onVisibilityChange);
  document.body.classList.remove("cook-mode-open");
  const previousFocus = state.returnFocus;
  overlay && overlay.remove();
  overlay = null;
  state = null;
  releaseWakeLock();
  if (audioCtx) {
    const closing = audioCtx;
    audioCtx = null;
    try {
      const closed = closing.close();
      if (closed && typeof closed.catch === "function") closed.catch(() => {});
    } catch (error) { /* already closed */ }
  }
  if (previousFocus && previousFocus.isConnected && typeof previousFocus.focus === "function") {
    previousFocus.focus();
  }
}

export function openCookMode(recipe, options = {}) {
  if (!recipe || typeof recipe !== "object") return null;
  if (state && state.open) closeCookMode();
  ensureStyles();
  const lines = normalizeLines(recipe);
  state = {
    open: true,
    recipe,
    steps: normalizeSteps(recipe),
    index: 0,
    lines,
    servings: Math.max(1, Number(options.servings) || Number(recipe.servings) || 1),
    checked: new Set(),
    timers: [],
    durations: [],
    returnFocus: typeof document !== "undefined" ? document.activeElement : null,
    ticker: null,
    touch: null,
  };
  buildOverlay(recipe, options);
  renderStep();
  renderTimers();
  document.addEventListener("keydown", onKeyDown);
  document.addEventListener("visibilitychange", onVisibilityChange);
  state.ticker = window.setInterval(tickTimers, 250);
  requestWakeLock();
  const focusTarget = overlay.querySelector('[data-cm="next"]');
  if (focusTarget) focusTarget.focus();
  return { close: closeCookMode };
}

export function registerRecipeLoader(fn) {
  loader = typeof fn === "function" ? fn : null;
}

function defaultLoader(recipeId) {
  return fetch(`/api/recipes/${encodeURIComponent(recipeId)}`, { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error("That recipe could not be loaded.");
      return response.json();
    });
}

export function initCookMode() {
  if (bound || typeof document === "undefined") return;
  bound = true;
  document.addEventListener("click", async (event) => {
    const trigger = event.target.closest("[data-cook-mode]");
    if (!trigger) return;
    event.preventDefault();
    const recipeId = trigger.dataset.cookMode;
    const inline = trigger.dataset.cookMode === "open";
    if (inline) return;
    try {
      const recipe = await (loader || defaultLoader)(recipeId);
      openCookMode(recipe);
    } catch (error) {
      window.dispatchEvent(new CustomEvent("chow:error", {
        detail: (error && error.message) || "That recipe could not be opened in Cook Mode.",
      }));
    }
  });
  window.addEventListener("chow:open-cook", (event) => {
    const detail = event.detail || {};
    if (detail.recipe) openCookMode(detail.recipe, detail);
  });
}
