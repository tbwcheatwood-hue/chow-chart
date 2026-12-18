/* C.H.O.W. Chart UI. Shortages, leftovers, and the list come from the server. */

import { startOffline } from "./offline.js";
import { $, $$, api, esc } from "./api.js";
import { cookLines, ensureLibrary, openRecipe, renderCook } from "./recipes.js";
import { ctx, render, setView, showError, takeState } from "./store.js";
import { drawLinks, renderDrawer, renderWeek } from "./week.js";
import { renderPantry } from "./pantry.js";
import { initMediaUi } from "./media_ui.js";
import { initCookMode } from "./cook_mode.js";
import { initSync } from "./sync.js";
import { renderPriceOverrides, renderWeekNutritionBar } from "./nutrition_ui.js";
import { initAiSouschef, renderCleanupButton, renderRemixTrigger } from "./ai_souschef.js";
import { getInitialViewFromUrl, initPhoneQr, mountMealPlanQr } from "./phone_qr.js";

function isoShift(iso, days) {
  const [year, month, day] = iso.split("-").map(Number);
  const next = new Date(year, month - 1, day);
  next.setDate(next.getDate() + days);
  const m = String(next.getMonth() + 1).padStart(2, "0");
  const d = String(next.getDate()).padStart(2, "0");
  return `${next.getFullYear()}-${m}-${d}`;
}

function shiftDay(by) {
  return isoShift(ctx.state.week_start, by * 7);
}

function nextDate(iso) {
  return isoShift(iso, 1);
}

async function planRecipe(recipeId, day, savePortion) {
  const body = { recipe_id: recipeId, day, slot: "dinner" };
  if (savePortion) {
    body.leftover_servings = 1;
    body.leftover_day = nextDate(day);
    body.leftover_slot = "lunch";
  }
  takeState(await api("/api/plan", body));
  setView("week");
}

document.addEventListener("click", async (event) => {
  const tab = event.target.closest(".tabs button");
  if (tab) {
    setView(tab.dataset.view);
    if (tab.dataset.view === "recipes") ensureLibrary();
    return;
  }
  if (event.target.id === "clear-sample") {
    takeState(await api("/api/sample/clear", {}));
    return;
  }
  if (event.target.id === "plan-today" || event.target.id === "plan-monday") {
    const rec = ctx.state.today_view.recommendation;
    const day = event.target.id === "plan-monday"
      ? ctx.state.week.days.find((item) => item.label === "Monday")
      : ctx.state.week.days.find((item) => item.is_today) || ctx.state.week.days[0];
    const button = event.target;
    button.disabled = true;
    try {
      await planRecipe(rec.recipe_id, day.date, $("#save-portion") && $("#save-portion").checked);
    } catch (error) { showError(error); }
    finally { if (button.isConnected) button.disabled = false; }
    return;
  }
  const open = event.target.closest("[data-open-recipe]");
  if (open) {
    setView("recipes");
    openRecipe(open.dataset.openRecipe);
    return;
  }
  const plan = event.target.closest("[data-plan-recipe]");
  if (plan) {
    const day = ($("#plan-day") && $("#plan-day").value) || (ctx.state.week.days.find((item) => item.is_today) || ctx.state.week.days[0]).date;
    try { await planRecipe(plan.dataset.planRecipe, day, false); } catch (error) { showError(error); }
    return;
  }
  if (event.target.classList.contains("move-toggle")) {
    const fields = event.target.parentElement.querySelector(".move-fields");
    fields.hidden = !fields.hidden;
    return;
  }
  const pin = event.target.closest("[data-pin]");
  if (pin) {
    const meal = ctx.state.week.days.flatMap((day) => day.meals).find((item) => item.id === pin.dataset.pin);
    try { takeState(await api(`/api/meals/${pin.dataset.pin}`, { pinned: !meal.pinned })); } catch (error) { showError(error); }
    return;
  }
  const cook = event.target.closest("[data-cook]");
  if (cook) {
    ctx.cookMealId = cook.dataset.cook;
    setView("cook");
    renderCook();
    return;
  }
  const reverse = event.target.closest("[data-reverse]");
  if (reverse) {
    try { takeState(await api(`/api/events/${reverse.dataset.reverse}/reverse`, {})); } catch (error) { showError(error); }
    return;
  }
  const useUp = event.target.closest("[data-use-up]");
  if (useUp) {
    try { takeState(await api(`/api/pantry/lots/${useUp.dataset.useUp}/use-up`, {})); } catch (error) { showError(error); }
    return;
  }
  const freeze = event.target.closest("[data-freeze]");
  if (freeze) {
    try { takeState(await api(`/api/pantry/lots/${freeze.dataset.freeze}/move`, { location: "freezer" })); } catch (error) { showError(error); }
    return;
  }
  if (event.target.id === "week-prev" || event.target.id === "week-next") {
    try { takeState(await api("/api/week", { start: shiftDay(event.target.id === "week-next" ? 1 : -1) })); } catch (error) { showError(error); }
    return;
  }
  if (event.target.id === "day-prev" || event.target.id === "day-next") {
    ctx.dayIndex = Math.min(6, Math.max(0, ctx.dayIndex + (event.target.id === "day-next" ? 1 : -1)));
    renderWeek();
    return;
  }
  if (event.target.id === "accept-move" && ctx.drawer) {
    try {
      const result = await api("/api/plan/apply", {
        meal_id: ctx.drawer.mealId, day: ctx.drawer.day, slot: ctx.drawer.slot, before_meal_id: ctx.drawer.before,
      });
      ctx.state = result.state;
      ctx.drawer = { mode: "accepted", result: result.explanation };
      render();
      $("#drawer-headline").focus();
    } catch (error) { showError(error); }
    return;
  }
  if (event.target.id === "cancel-move") {
    ctx.drawer = null;
    renderDrawer();
    return;
  }
  if (event.target.id === "undo-move") {
    try {
      takeState(await api("/api/undo", {}));
      ctx.drawer = { mode: "idle", result: { headline: "The move was undone.", details: ["The shortage is back where it was. Physical stock was never touched."] } };
      render();
    } catch (error) { showError(error); }
    return;
  }
  if (event.target.id === "show-shop") {
    setView("shop");
    return;
  }
  if (event.target.id === "show-sub") {
    $("#sub-box").hidden = false;
    return;
  }
  if (event.target.id === "print-week") {
    setView("week");
    document.body.classList.add("print-week");
    document.body.classList.remove("print-shop");
    window.print();
    return;
  }
  if (event.target.id === "print-shop") {
    setView("shop");
    document.body.classList.add("print-shop");
    document.body.classList.remove("print-week");
    window.print();
    return;
  }
  if (event.target.id === "print-prep") {
    setView("week");
    document.body.classList.add("print-week");
    document.body.classList.remove("print-shop");
    window.print();
    return;
  }
  if (event.target.id === "theme-toggle") {
    const dark = document.documentElement.dataset.theme === "dark";
    setTheme(dark ? "light" : "dark", true);
    return;
  }
  if (event.target.id === "shop-checkout") {
    event.target.disabled = true;
    try {
      const result = await api("/api/shop/checkout", { location: "fridge" });
      takeState(result);
    } catch (error) {
      showError(error);
      event.target.disabled = false;
    }
    return;
  }
  if (event.target.id === "add-low-staples") {
    event.target.disabled = true;
    try {
      takeState(await api("/api/staples/add-low", {}));
    } catch (error) {
      showError(error);
      event.target.disabled = false;
    }
    return;
  }
  if (event.target.id === "close-cook") {
    setView("week");
  }
});

document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (form.id === "quick-add") {
    event.preventDefault();
    try {
      const result = await api("/api/pantry/quick", { line: $("#quick-line").value });
      $("#quick-note").textContent = result.warning || "Added.";
      $("#quick-line").value = "";
      takeState(result);
    } catch (error) {
      $("#quick-note").textContent = error.message;
    }
    return;
  }
  if (form.classList.contains("lot-edit")) {
    event.preventDefault();
    const data = new FormData(form);
    const certainty = data.get("certainty");
    const body = {
      unit: data.get("unit"),
      certainty,
      use_first: data.get("use_first") === "on",
    };
    if (certainty === "unknown") body.quantity = null;
    else body.quantity = Number(data.get("quantity"));
    try { takeState(await api(`/api/pantry/lots/${form.dataset.lot}`, body)); } catch (error) { showError(error); }
    return;
  }
  if (form.classList.contains("move") || form.dataset.move) {
    event.preventDefault();
    const data = new FormData(form);
    ctx.drawer = null;
    try {
      const result = await api("/api/plan/preview", {
        meal_id: form.dataset.move,
        day: data.get("day"),
        slot: data.get("slot"),
        before_meal_id: data.get("before") || null,
      });
      ctx.drawer = { mode: result.blocked ? "blocked" : "preview", result, mealId: form.dataset.move, day: data.get("day"), slot: data.get("slot"), before: data.get("before") || null };
      renderDrawer();
      $("#drawer-headline").focus();
    } catch (error) { showError(error); }
    return;
  }
  if (form.id === "manual-add") {
    event.preventDefault();
    try {
      takeState(await api("/api/shop", { label: $("#manual-label").value, aisle: "Other" }));
      $("#manual-label").value = "";
    } catch (error) { showError(error); }
    return;
  }
  if (form.dataset.scale) {
    event.preventDefault();
    openRecipe(form.dataset.scale, new FormData(form).get("servings"));
    return;
  }
  if (form.dataset.receive) {
    event.preventDefault();
    const quantity = Number(new FormData(form).get("quantity"));
    if (!ctx.receiveKeys[form.dataset.receive]) ctx.receiveKeys[form.dataset.receive] = crypto.randomUUID();
    try {
      const result = await api("/api/shop/receive", {
        quantity,
        unit: form.dataset.unit,
        idempotency_key: ctx.receiveKeys[form.dataset.receive],
        ingredient_id: form.dataset.ingredient,
        shop_item_id: form.dataset.receive,
        location: "fridge",
      });
      takeState(result);
      const note = $("#quick-note");
      if (note) note.textContent = result.replayed ? "That receipt was already recorded. Stock was not added again." : "Groceries are in the pantry.";
    } catch (error) { showError(error); }
    return;
  }
  if (form.id === "cook-form") {
    event.preventDefault();
    const lines = cookLines(form);
    const leftover = form.querySelector("[name=leftover]");
    try {
      takeState(await api("/api/cook", {
        meal_id: ctx.cookMealId,
        lines,
        leftover_servings: leftover ? Number(leftover.value) : undefined,
      }));
      setView("week");
    } catch (error) { showError(error); }
  }
});

document.addEventListener("change", async (event) => {
  const check = event.target.closest("[data-check-item]");
  if (check) {
    try { takeState(await api(`/api/shop/${check.dataset.checkItem}/check`, { checked: check.checked })); } catch (error) { showError(error); }
    return;
  }
  const pack = event.target.closest("[data-package]");
  if (pack) {
    try { await api(`/api/shop/${pack.dataset.package}/package`, { note: pack.value }); } catch (error) { showError(error); }
    return;
  }
  const servings = event.target.closest("[data-servings]");
  if (servings) {
    try { takeState(await api(`/api/meals/${servings.dataset.servings}`, { servings: Number(servings.value) })); } catch (error) { showError(error); }
  }
});

document.addEventListener("input", (event) => {
  if (event.target.id === "pantry-search") renderPantry();
});

document.addEventListener("dragstart", (event) => {
  const host = event.target.closest("[data-drag]");
  if (!host) return;
  ctx.dragKind = host.dataset.drag;
  event.dataTransfer.setData("text/plain", ctx.dragKind);
  event.dataTransfer.effectAllowed = "move";
});

document.addEventListener("dragover", (event) => {
  const zone = event.target.closest(".day-drop, .meal");
  if (!zone) return;
  event.preventDefault();
  const drop = zone.classList.contains("day-drop") ? zone : zone.closest(".day-drop");
  if (drop) drop.classList.add("over");
});

document.addEventListener("dragleave", (event) => {
  const drop = event.target.closest(".day-drop");
  if (drop) drop.classList.remove("over");
});

document.addEventListener("drop", async (event) => {
  const zone = event.target.closest(".day-drop, .meal");
  if (!zone) return;
  event.preventDefault();
  $$(".day-drop").forEach((drop) => drop.classList.remove("over"));
  const token = event.dataTransfer.getData("text/plain") || ctx.dragKind;
  const drop = zone.classList.contains("day-drop") ? zone : zone.closest(".day-drop");
  const day = (zone.closest("[data-day]") || drop).dataset.day;
  const slot = zone.dataset.slot || drop.dataset.slot || "dinner";
  try {
    if (token.startsWith("recipe:")) {
      await planRecipe(token.slice(7), day, false);
      return;
    }
    if (token.startsWith("meal:")) {
      const mealId = token.slice(5);
      const before = zone.dataset.meal && zone.dataset.meal !== mealId ? zone.dataset.meal : null;
      const result = await api("/api/plan/preview", { meal_id: mealId, day, slot, before_meal_id: before });
      ctx.drawer = { mode: result.blocked ? "blocked" : "preview", result, mealId, day, slot, before };
      setView("week");
      renderDrawer();
      $("#drawer-headline").focus();
    }
  } catch (error) { showError(error); }
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-timer]");
  if (!button) return;
  const index = button.dataset.index;
  let left = Number(button.dataset.timer);
  const label = $(`#timer-${index}`);
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const tick = () => {
    const minutes = Math.floor(left / 60);
    const seconds = left % 60;
    label.textContent = `${minutes}:${String(seconds).padStart(2, "0")}`;
    if (left <= 0) {
      label.textContent = "Timer done.";
      return;
    }
    left -= 1;
    const handle = window.setTimeout(tick, reduce ? 0 : 1000);
    ctx.timers.push(handle);
    if (reduce && left > 0) {
      left = 0;
    }
  };
  tick();
});

$("#restore").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    const bytes = await file.arrayBuffer();
    event.target.value = "";
    const response = await fetch("/api/restore", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-CHOW-Restore": "replace" },
      body: bytes,
    });
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      throw { message: "The server returned an unexpected response." };
    }
    if (!response.ok) showError((data && data.error) || { message: "Restore failed." });
    else takeState(data);
  } catch (error) {
    showError(error);
  }
});

window.addEventListener("resize", drawLinks);

async function refreshLan() {
  const meta = document.querySelector('meta[name="chow-lan"]');
  const wanted = (meta && meta.content === "1") || Boolean(ctx.state && ctx.state.lan);
  const pair = $("#lan-pair-panel");
  const phone = $("#lan-panel");
  if (!pair || !phone || !wanted) return;
  try {
    const info = await api("/api/lan");
    pair.hidden = true;
    if (info.enabled) {
      phone.hidden = false;
      $("#lan-url").textContent = info.url;
      const img = $("#lan-qr");
      img.src = "/api/lan/qr";
      img.hidden = false;
    }
  } catch (error) {
    if (error && error.code === "auth") pair.hidden = false;
  }
}

const lanPair = $("#lan-pair");
if (lanPair) {
  lanPair.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await api("/api/auth", { pin: $("#lan-pin").value });
      $("#lan-pair-note").textContent = "Paired.";
      const data = await api("/api/state");
      ctx.state = data;
      const today = ctx.state.week.days.findIndex((day) => day.is_today);
      ctx.dayIndex = today >= 0 ? today : 0;
      render();
      refreshLan();
    } catch (error) {
      $("#lan-pair-note").textContent = error.message || "That PIN does not match.";
    }
  });
}

function setTheme(theme, persist) {
  const value = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = value;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", value === "dark" ? "#15130f" : "#fbf6ee");
  const button = $("#theme-toggle");
  if (button) {
    button.setAttribute("aria-pressed", value === "dark" ? "true" : "false");
    button.textContent = value === "dark" ? "Light kitchen" : "Dark kitchen";
  }
  if (persist) {
    try { localStorage.setItem("chow-theme", value); } catch (error) { /* private mode */ }
    api("/api/settings", undefined, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ theme: value }),
    }).catch(() => {});
  }
}

try {
  const savedTheme = localStorage.getItem("chow-theme");
  if (savedTheme) setTheme(savedTheme, false);
} catch (error) { /* ignore */ }

let pendingStateRefresh = false;
let stateRefreshInFlight = false;

function interactionBusy() {
  if (ctx.view === "cook") return true;
  if (document.body.classList.contains("cook-mode-open")) return true;
  if (document.body.classList.contains("drawer-open")) return true;
  if (document.querySelector(".phone-qr-backdrop, #cook-mode-overlay")) return true;
  if (document.querySelector(".move-fields:not([hidden]) input:focus, .move-fields:not([hidden]) select:focus")) return true;
  const active = document.activeElement;
  if (active && active.matches) {
    const tag = active.tagName ? active.tagName.toLowerCase() : "";
    if ((tag === "textarea" || tag === "select") && !active.disabled) return true;
    if (tag === "input" && !active.disabled && !["checkbox", "radio", "file", "button", "submit"].includes((active.type || "text").toLowerCase())) return true;
  }
  return false;
}

function scheduleStateRefresh() {
  window.clearTimeout(scheduleStateRefresh.timer);
  scheduleStateRefresh.timer = window.setTimeout(() => {
    if (interactionBusy()) {
      pendingStateRefresh = true;
      retryStateRefreshWhileBusy();
      return;
    }
    runStateRefresh();
  }, 220);
}

function retryStateRefreshWhileBusy() {
  window.clearTimeout(retryStateRefreshWhileBusy.timer);
  retryStateRefreshWhileBusy.timer = window.setTimeout(() => {
    if (!pendingStateRefresh) return;
    if (interactionBusy()) {
      retryStateRefreshWhileBusy();
      return;
    }
    pendingStateRefresh = false;
    scheduleStateRefresh();
  }, 900);
}

async function runStateRefresh() {
  if (stateRefreshInFlight) {
    pendingStateRefresh = true;
    return;
  }
  stateRefreshInFlight = true;
  try {
    const data = await api("/api/state");
    if (interactionBusy()) {
      pendingStateRefresh = true;
      retryStateRefreshWhileBusy();
      return;
    }
    ctx.state = data;
    render();
  } catch (error) {
    if (!navigator.onLine) return;
    if (error && error.code === "auth") showError(error);
    else showError({ message: (error && error.message) || "The live update could not be read." });
  } finally {
    stateRefreshInFlight = false;
    if (pendingStateRefresh && !interactionBusy()) {
      pendingStateRefresh = false;
      scheduleStateRefresh();
    }
  }
}

let extrasTimer = null;
let extrasToken = 0;
let pricesLoaded = false;

async function refreshExtras() {
  const token = ++extrasToken;
  const weekHost = $("#week-nutrition");
  if (weekHost && weekHost.dataset.loading !== "1") {
    weekHost.dataset.loading = "1";
    try {
      const data = await api("/api/week/nutrition");
      if (token === extrasToken) renderWeekNutritionBar(weekHost, data);
    } catch (error) {
      weekHost.hidden = false;
      weekHost.textContent = "Weekly nutrition summary is unavailable.";
    }
    weekHost.dataset.loading = "";
  }
  const priceHost = $("#price-overrides");
  if (priceHost && !pricesLoaded) {
    pricesLoaded = true;
    try {
      const data = await api("/api/nutrition/prices");
      renderPriceOverrides(priceHost, data.overrides || data, null, { apiBase: "/api", onChange: () => scheduleStateRefresh() });
    } catch (error) {
      pricesLoaded = false;
      priceHost.textContent = "Local grocery prices could not be read. Reload to try again.";
    }
  }
  const remixHost = $("#pantry-remix");
  if (remixHost && ctx.state) {
    const expiring = ((ctx.state.today_view && ctx.state.today_view.use_first) || []).map((item) => item.name);
    renderRemixTrigger(remixHost, expiring, async (recipe) => {
      try {
        const result = await api("/api/recipes", {
          title: recipe.title,
          servings: recipe.servings || 2,
          minutes: recipe.minutes || 30,
          lines: (recipe.lines || []).map((line) => ({ name: line.name, quantity: line.quantity, unit: line.unit, raw: line.raw || line.name })),
          steps: recipe.steps || [],
          summary: recipe.summary,
        });
        takeState(result);
        setView("recipes");
        ensureLibrary();
      } catch (error) { showError(error); }
    });
  }
}

function ensurePhoneQr() {
  const host = $("#meal-plan-qr");
  if (host && !host.querySelector(".phone-qr-trigger")) mountMealPlanQr(host);
}

document.addEventListener("chow:rendered", () => {
  ensurePhoneQr();
  window.clearTimeout(extrasTimer);
  extrasTimer = window.setTimeout(refreshExtras, 120);
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
  const target = event.target;
  const tag = (target && target.tagName ? target.tagName : "").toLowerCase();
  if (tag === "input" || tag === "textarea" || tag === "select" || (target && target.isContentEditable)) return;
  event.preventDefault();
  setView("recipes");
  ensureLibrary();
  const input = $("#recipe-search");
  if (input) input.focus();
});

initCookMode();
initMediaUi();
initAiSouschef();
initPhoneQr();
initSync({
  handlers: {
    shopping_updated: scheduleStateRefresh,
    week_updated: scheduleStateRefresh,
    pantry_updated: scheduleStateRefresh,
    recipe_updated: scheduleStateRefresh,
    media_progress: () => {},
  },
  onStatus: (status) => {
    const live = $("#sync-live");
    if (!live) return;
    live.hidden = status !== "connected";
    live.textContent = status === "connected" ? "Live sync" : "";
  },
});

setTheme(document.documentElement.dataset.theme === "dark" ? "dark" : "light", false);

window.addEventListener("chow:error", (event) => {
  showError({ message: event.detail || "That action did not work." });
});

api("/api/settings").then((settings) => {
  if (settings && settings.theme) {
    let local = null;
    try { local = localStorage.getItem("chow-theme"); } catch (error) { local = null; }
    if (!local) setTheme(settings.theme, false);
  }
}).catch((error) => {
  if (error && error.code === "auth") showError(error);
});

try {
  startOffline();
} catch (error) {
  /* The chart still reads the kitchen if the outbox cannot start. */
}
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {
    /* The chart still works when the worker cannot register. */
  });
}

const cleanHost = $("#import-body");
if (cleanHost) {
  renderCleanupButton(cleanHost, (recipe) => {
    const lines = (recipe.lines || []).map((line) => [line.quantity, line.unit, line.name].filter((part) => part !== null && part !== undefined && part !== "").join(" "));
    const steps = (recipe.steps || []).map((step) => (typeof step === "string" ? step : step.text || "")).filter(Boolean);
    cleanHost.value = [recipe.title || "", "", ...lines, "", ...steps].join("\n");
    const note = $("#import-note");
    if (note) note.textContent = "Cleaned by local AI. Choose Preview import to review it.";
  }).catch((error) => showError(error));
}

refreshLan();

api("/api/state").then((data) => {
  ctx.state = data;
  const today = ctx.state.week.days.findIndex((day) => day.is_today);
  ctx.dayIndex = today >= 0 ? today : 0;
  const initialView = getInitialViewFromUrl();
  if (initialView) {
    ctx.view = initialView;
    if (initialView === "recipes") ensureLibrary();
  }
  render();
  ensurePhoneQr();
  refreshLan();
}).catch((error) => {
  $("#view-today").innerHTML = `<p class="empty">${esc(error.message || "C.H.O.W. Chart could not read the kitchen.")}</p>`;
});
