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

const FRIENDLY = {
  auth: "That PIN did not match. Try again.",
  rate_limited: "Too many PIN attempts. Wait a minute and try again.",
  bad_photo: "That photo could not be used. Choose a clear JPEG, PNG, or WebP image.",
  already_cooked: "This meal is already cooked. The pantry was not charged again.",
  portion_taken: "That leftover portion is already used somewhere else.",
  pinned: "This meal is pinned. Unpin it before moving it.",
  missing_meal: "That meal is no longer on the week.",
  missing_lot: "That pantry item is no longer there.",
  missing_recipe: "That recipe is not in the library.",
  bad_quantity: "Enter a quantity that is zero or more.",
  bad_unit: "That unit does not match the pantry item.",
  not_enough: "There is not enough of that item in the pantry.",
  too_large: "That file is too large to send.",
  bad_json: "The request could not be read. Try again.",
  server: "The server could not finish that action. Your data is safe; try again.",
  network: "The server did not answer. Check that C.H.O.W. Chart is running, or try again when the connection returns.",
};

export function describeError(error) {
  const raw = error && typeof error.message === "string" ? error.message.trim() : "";
  const code = error && error.code;
  if (code === "network" || /failed to fetch|networkerror|load failed|network request failed/i.test(raw)) {
    return FRIENDLY.network;
  }
  const generic = !raw || raw === "That did not work." || raw === "Request failed." || raw === "The server returned an unexpected response.";
  if (code && FRIENDLY[code] && generic) return FRIENDLY[code];
  if (code && FRIENDLY[code] && raw === "Failed to fetch") return FRIENDLY[code];
  return raw || (code && FRIENDLY[code]) || "That did not work.";
}

export function showError(error) {
  const message = describeError(error);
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
