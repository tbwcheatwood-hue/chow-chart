/* Shared kitchen state, view switching, and the render pass. */

import { $, $$ } from "./api.js";
import { renderToday } from "./today.js";
import { renderPantry } from "./pantry.js";
import { drawLinks, renderDrawer, renderWeek } from "./week.js";
import { renderCook, renderRecipes } from "./recipes.js";
import { renderShop } from "./shop.js";

export const ctx = {
  state: null,
  view: "today",
  drawer: null,
  dayIndex: 0,
  dragKind: null,
  receiveKeys: {},
  cookMealId: null,
  timers: [],
};

export function takeState(payload) {
  if (payload.state) ctx.state = payload.state;
  else if (payload.today_view || payload.version) ctx.state = payload;
  const notice = $("#app-notice");
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
  render();
}

export function showError(error) {
  const message = (error && error.message) || "That did not work.";
  const notice = $("#app-notice");
  if (notice) {
    notice.textContent = message;
    notice.hidden = false;
  }
  const headline = $("#drawer-headline");
  if (ctx.view === "week" && headline) {
    ctx.drawer = { mode: "blocked", result: { headline: message, details: [], blocked: true } };
    renderDrawer();
    return;
  }
  if (!notice) window.alert(message);
}

export function setView(next) {
  ctx.view = next;
  if (next !== "cook") {
    ctx.timers.forEach((handle) => window.clearTimeout(handle));
    ctx.timers = [];
  }
  $$(".tabs button").forEach((button) => {
    button.setAttribute("aria-current", button.dataset.view === next ? "page" : "false");
  });
  $$("[data-screen]").forEach((section) => {
    section.hidden = section.dataset.screen !== next;
  });
  if (next === "week") requestAnimationFrame(drawLinks);
}

export function render() {
  if (!ctx.state) return;
  renderBanner();
  renderToday();
  renderPantry();
  renderWeek();
  renderRecipes();
  renderShop();
  if (ctx.view === "cook" && ctx.cookMealId) renderCook();
  setView(ctx.view);
}

function renderBanner() {
  const banner = $("#sample-banner");
  if (!ctx.state.sample) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  banner.innerHTML = `<p>Sample pantry — these groceries are a demo, not your kitchen.</p>
    <button type="button" id="clear-sample">Clear sample</button>`;
}
