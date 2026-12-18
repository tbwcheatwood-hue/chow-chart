/* C.H.O.W. Chart UI. Shortages, leftovers, and the list come from the server. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

let state = null;
let view = "today";
let drawer = null;
let dayIndex = 0;
let dragKind = null;
let receiveKeys = {};
let cookMealId = null;
let timers = [];

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

async function api(path, body, extra) {
  const options = body === undefined
    ? { method: "GET" }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  if (extra) Object.assign(options, extra);
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw data.error || { message: "Request failed." };
  return data;
}

function takeState(payload) {
  if (payload.state) state = payload.state;
  else if (payload.today_view || payload.version) state = payload;
  render();
}

function showError(error) {
  const headline = $("#drawer-headline");
  if (view === "week" && headline) {
    drawer = { mode: "blocked", result: { headline: error.message, details: [], blocked: true } };
    renderDrawer();
    return;
  }
  const note = $("#quick-note");
  if (note) note.textContent = error.message;
  else window.alert(error.message);
}

function statusLabel(code, meal) {
  const map = {
    can_cook: "Can cook now",
    missing: meal && meal.shortages && meal.shortages.length
      ? `Short ${meal.shortages.map((s) => `${s.short_qty} ${s.unit}`).join(", ")}`
      : "Missing ingredients",
    cooked: "Cooked",
    leftover: "Leftover",
    conflict: "Conflict",
    skipped: "Skipped",
    unknown: "Amount unknown",
    incompatible: "Can't compare units",
    unmatched: "Not matched",
    planned: "Already planned",
    note: "Note",
  };
  return map[code] || code;
}

function statusClass(code) {
  if (code === "can_cook" || code === "cooked") return "status-ok";
  if (code === "missing" || code === "conflict") return "status-short";
  if (code === "leftover" || code === "planned") return "status-plan";
  return "status-unknown";
}

function setView(next) {
  view = next;
  $$(".tabs button").forEach((button) => {
    button.setAttribute("aria-current", button.dataset.view === next ? "page" : "false");
  });
  $$("[data-screen]").forEach((section) => {
    section.hidden = section.dataset.screen !== next;
  });
  if (next === "week") requestAnimationFrame(drawLinks);
}

function render() {
  if (!state) return;
  renderBanner();
  renderToday();
  renderPantry();
  renderWeek();
  renderRecipes();
  renderShop();
  if (view === "cook" && cookMealId) renderCook();
  setView(view);
}

function renderBanner() {
  const banner = $("#sample-banner");
  if (!state.sample) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  banner.innerHTML = `<p>Sample pantry — these groceries are a demo, not your kitchen.</p>
    <button type="button" id="clear-sample">Clear sample</button>`;
}

function renderToday() {
  const today = state.today_view;
  const root = $("#view-today");
  const rec = today.recommendation;
  const monday = state.week.days.find((day) => day.label === "Monday");
  const todayDay = state.week.days.find((day) => day.is_today) || state.week.days[0];
  const when = todayDay ? todayDay.label : "Tonight";
  let hero = "";
  if (rec) {
    hero = `
      <article class="hero" draggable="true" data-drag="recipe:${esc(rec.recipe_id)}">
        <div class="hero-photo">
          <img src="${esc(rec.photo)}" alt="${esc(rec.photo_alt || rec.title)}">
        </div>
        <div class="hero-copy">
          <p class="kicker">${esc(when)} evening</p>
          <h1>${esc(rec.title)}</h1>
          <p class="reason">${esc(rec.reason)}</p>
          <p class="meta">${esc(rec.minutes)} minutes · serves ${esc(rec.servings)}</p>
          <label class="check"><input id="save-portion" type="checkbox"> Save one portion for the next day</label>
          <div class="hero-actions">
            <button type="button" class="primary" id="plan-today">Plan for ${esc(todayDay.label)}</button>
            ${monday ? `<button type="button" id="plan-monday">Put it on Monday</button>` : ""}
          </div>
          <p class="rule note">${esc(rec.rule)}</p>
          <p class="credit">${esc(rec.photo_credit || "")}</p>
        </div>
      </article>`;
  } else {
    hero = `<div class="empty"><h1>Tonight is open</h1><p>${esc(today.empty)}</p></div>`;
  }
  const chips = today.use_first.map((item) => `
    <article class="chip">
      <span class="flag">Use first</span>
      <strong>${esc(item.name)}</strong>
      <span>${esc(item.detail)}</span>
      <span class="note">${esc(item.location)}</span>
    </article>`).join("");
  const list = (items, empty) => items.length
    ? `<ul>${items.map((item) => `<li><button type="button" class="quiet" data-open-recipe="${esc(item.recipe_id)}">${esc(item.title)}</button> <span class="note">${esc(item.reason)}</span></li>`).join("")}</ul>`
    : `<p class="note">${empty}</p>`;
  root.innerHTML = `
    ${hero}
    <section class="rail">
      <h2>Use these first</h2>
      <div class="chips">${chips || `<p class="note">Nothing is flagged. Mark an ingredient “use first” in the pantry.</p>`}</div>
    </section>
    <section class="indexes">
      <div class="index">
        <h3><span class="status status-ok">Can cook now</span></h3>
        ${list(today.can_cook_now, "Nothing else is fully covered.")}
      </div>
      <div class="index">
        <h3><span class="status status-short">Missing ingredients</span></h3>
        ${list(today.missing, "No recipe is short, unknown, or unmatched.")}
      </div>
      <div class="index">
        <h3><span class="status status-plan">Already planned</span></h3>
        ${list(today.planned, "The week has no recipes yet.")}
      </div>
    </section>
    ${today.excluded_note ? `<p class="note">${esc(today.excluded_note)}</p>` : ""}`;
}

function renderPantry() {
  const photo = state.atmosphere;
  $("#pantry-photo").innerHTML = `
    <img src="${esc(photo.photo)}" alt="${esc(photo.alt)}">
    <figcaption class="credit">${esc(photo.credit)}</figcaption>`;
  const query = ($("#pantry-search").value || "").trim().toLowerCase();
  const root = $("#pantry-groups");
  const names = { fridge: "Fridge", freezer: "Freezer", cupboard: "Cupboard" };
  root.innerHTML = ["fridge", "freezer", "cupboard"].map((place) => {
    const lots = state.pantry[place].filter((lot) => {
      const hay = `${lot.name} ${lot.detail} ${lot.note || ""} ${lot.certainty}`.toLowerCase();
      return !query || hay.includes(query);
    });
    const cards = lots.map((lot) => `
      <article class="lot" data-lot="${esc(lot.id)}">
        <div>
          <h3>${esc(lot.name)}</h3>
          <p class="meta">${esc(lot.detail)}${lot.sample ? " · Sample" : ""}${lot.use_first ? " · Use first" : ""}</p>
          ${lot.pack_date ? `<p class="note">Pack date ${esc(lot.pack_date)}. A date is not a safety check.</p>` : ""}
          ${lot.note ? `<p class="note">${esc(lot.note)}</p>` : ""}
        </div>
        <form class="lot-edit" data-lot="${esc(lot.id)}">
          <label>Quantity
            <input name="quantity" inputmode="decimal" value="${lot.quantity ?? ""}" ${lot.certainty === "unknown" ? "disabled" : ""}>
          </label>
          <label>Unit
            <input name="unit" value="${esc(lot.unit)}">
          </label>
          <label>Certainty
            <select name="certainty">
              ${["known", "estimate", "unknown"].map((c) => `<option ${c === lot.certainty ? "selected" : ""}>${c}</option>`).join("")}
            </select>
          </label>
          <label class="check"><input name="use_first" type="checkbox" ${lot.use_first ? "checked" : ""}> Use first</label>
          <button type="submit">Adjust</button>
        </form>
        <div class="lot-actions">
          <button type="button" data-use-up="${esc(lot.id)}">Used up</button>
          <button type="button" data-freeze="${esc(lot.id)}">Move to freezer</button>
        </div>
      </article>`).join("");
    return `<section class="group"><h2>${names[place]}</h2>${cards || `<p class="empty">Nothing in the ${place}.</p>`}</section>`;
  }).join("");
  if (!state.pantry.fridge.length && !state.pantry.freezer.length && !state.pantry.cupboard.length) {
    root.innerHTML = `<p class="empty">The cupboard is a blank page. Add one thing you actually have.</p>`;
  }
}

function mealCard(meal) {
  const days = state.week.days.map((day) => `<option value="${esc(day.date)}" ${day.date === meal.day ? "selected" : ""}>${esc(day.short)}</option>`).join("");
  const befores = state.week.days.flatMap((day) => day.meals.map((other) => ({ ...other, dayLabel: day.short })))
    .filter((other) => other.id !== meal.id)
    .map((other) => `<option value="${esc(other.id)}">${esc(other.dayLabel)} · ${esc(other.title)}</option>`);
  return `
    <article class="meal" draggable="true" data-meal="${esc(meal.id)}" data-day="${esc(meal.day)}" data-slot="${esc(meal.slot)}" data-drag="meal:${esc(meal.id)}">
      ${meal.photo ? `<img src="${esc(meal.photo)}" alt="${esc(meal.photo_alt || meal.title)}">` : ""}
      ${meal.from_label ? `<p class="arrow-note">← ${esc(meal.from_label)}</p>` : ""}
      ${meal.produces_label ? `<p class="arrow-note">→ ${esc(meal.produces_label)}</p>` : ""}
      <header>
        <span class="status ${statusClass(meal.projection_status)}">${esc(statusLabel(meal.projection_status, meal))}</span>
        ${meal.pinned ? `<span class="status status-plan">Pinned</span>` : ""}
        ${meal.prep ? `<span class="status status-plan">Prep</span>` : ""}
        <h4>${esc(meal.title)}</h4>
        <p class="meta">${esc(meal.slot)}${meal.leftover_servings ? ` · ${esc(meal.leftover_servings)} set aside` : ""}</p>
        <label class="meta">Serves <input data-servings="${esc(meal.id)}" type="number" min="1" step="1" value="${esc(meal.servings)}"></label>
        <p>${esc(meal.summary)}</p>
        ${meal.photo_credit ? `<p class="credit">${esc(meal.photo_credit)}</p>` : ""}
      </header>
      <form class="move" data-move="${esc(meal.id)}">
        <button type="button" class="move-toggle">Move to…</button>
        <div class="move-fields" hidden>
          <label>Day <select name="day">${days}</select></label>
          <label>Slot
            <select name="slot">
              ${["prep", "breakfast", "lunch", "dinner"].map((slot) => `<option ${slot === meal.slot ? "selected" : ""}>${slot}</option>`).join("")}
            </select>
          </label>
          <label>Before
            <select name="before"><option value="">End of that slot</option>${befores.join("")}</select>
          </label>
          <button type="submit">See what changes</button>
        </div>
        <button type="button" data-pin="${esc(meal.id)}">${meal.pinned ? "Unpin" : "Pin"}</button>
        ${meal.status === "planned" ? `<button type="button" data-cook="${esc(meal.id)}">Cook</button>` : ""}
        ${meal.cook_event_id ? `<button type="button" data-reverse="${esc(meal.cook_event_id)}">Reverse cook</button>` : ""}
      </form>
    </article>`;
}

function renderWeek() {
  const start = state.week.days[0];
  const end = state.week.days[6];
  $("#week-title").textContent = start ? `${start.short} – ${end.short}` : "This week";
  $("#days").innerHTML = state.week.days.map((day) => `
    <section class="day ${day.is_today ? "is-today" : ""}" data-day="${esc(day.date)}">
      <h3>${esc(day.short)}</h3>
      <div class="day-drop" data-day="${esc(day.date)}" data-slot="dinner">
        ${day.meals.map(mealCard).join("") || `<p class="note">Nothing planned.</p>`}
      </div>
    </section>`).join("");
  const day = state.week.days[dayIndex] || state.week.days[0];
  $("#day-pager").innerHTML = day ? `
    <div class="pager-nav">
      <button type="button" id="day-prev">Previous day</button>
      <button type="button" id="day-next">Next day</button>
    </div>
    <article class="pager-card">
      <p class="kicker">${esc(day.label)}</p>
      <h2>${esc(day.short)}</h2>
      ${day.meals.map(mealCard).join("") || `<p class="empty">Nothing planned. Use Move to… on a recipe, or add tonight’s suggestion from Today.</p>`}
    </article>` : "";
  renderDrawer();
  requestAnimationFrame(drawLinks);
}

function renderDrawer() {
  const headline = $("#drawer-headline");
  const body = $("#drawer-body");
  if (!drawer) {
    headline.textContent = "Move a meal to see what it changes.";
    body.innerHTML = `<p>The pantry stays put until you cook. A card on the week is a plan, not a deduction.</p>`;
    return;
  }
  const result = drawer.result || {};
  headline.textContent = result.headline || "What changed?";
  const details = (result.details || []).map((line) => `<p>${esc(line)}</p>`).join("");
  let actions = "";
  if (drawer.mode === "preview" && !result.blocked) {
    actions = `<div class="drawer-actions">
      <button type="button" class="primary" id="accept-move">Accept the move</button>
      <button type="button" id="cancel-move">Leave the week as it is</button>
    </div>
    <p class="note">This has not changed the plan yet.</p>`;
  } else if (drawer.mode === "accepted") {
    actions = `<div class="drawer-actions">
      <button type="button" id="undo-move">Switch the dinners back</button>
      <button type="button" id="show-shop">Show the list</button>
      <button type="button" id="show-sub">Review a substitution</button>
    </div>`;
  }
  const prompt = result.prompt ? `<p>${esc(result.prompt)}</p>` : "";
  body.innerHTML = `${details}${prompt}${actions}
    <div id="sub-box" class="sub-box" hidden><p>${esc(result.substitution || "")}</p></div>`;
}

function drawLinks() {
  // Leftover cards say where they come from. A measured line across a
  // scrolling week was covering the days, so it stays off.
  const svg = $("#links");
  if (svg) svg.innerHTML = "";
}

function renderRecipes() {
  const query = ($("#recipe-search").value || "").trim().toLowerCase();
  const recipes = state.recipes.filter((recipe) => {
    const hay = `${recipe.title} ${recipe.summary} ${recipe.lines.map((line) => line.raw_text || line.name).join(" ")}`.toLowerCase();
    return !query || hay.includes(query);
  });
  $("#recipe-list").innerHTML = recipes.map((recipe) => `
    <button type="button" class="recipe" data-open-recipe="${esc(recipe.id)}">
      <img src="${esc(recipe.photo)}" alt="${esc(recipe.photo_alt || "")}">
      <span>
        <span class="status ${recipe.availability === "can_cook_now" ? "status-ok" : recipe.availability === "planned" ? "status-plan" : "status-short"}">${esc(recipe.availability === "can_cook_now" ? "Can cook now" : recipe.availability === "planned" ? "Already planned" : "Missing ingredients")}</span>
        <h3>${esc(recipe.title)}</h3>
        <span class="note">${esc(recipe.source_name)} · ${esc(recipe.minutes)} min</span>
      </span>
    </button>`).join("") || `<p class="empty">No recipe matches that search.</p>`;
}

function lineLabel(line) {
  if (line.optional && line.status === "unmatched") return "Optional · not matched";
  if (line.status === "on_hand") return "On hand";
  if (line.status === "missing") return "Missing";
  if (line.status === "unknown") return "Amount unknown";
  if (line.status === "incompatible") return "Can't compare units";
  if (line.status === "unmatched") return "Not matched";
  if (line.status === "optional") return "Optional";
  return line.status || "";
}

async function openRecipe(id, servings) {
  const recipe = state.recipes.find((item) => item.id === id);
  if (!recipe) return;
  const portion = servings || recipe.servings;
  let scaled = null;
  try {
    const full = await api(`/api/recipes/${id}?servings=${portion}`);
    scaled = full.scaled;
  } catch (error) {
    showError(error);
  }
  const lines = recipe.lines.map((line, index) => {
    const scaledLine = scaled && scaled.lines[index];
    const qty = scaledLine && scaledLine.scaled_quantity != null ? scaledLine.scaled_quantity : line.need_qty;
    return `<li>
      <label class="check"><input type="checkbox" data-check> ${esc(line.raw_text || line.name)}
        ${qty != null ? `<span class="note">${esc(qty)} ${esc(line.unit || "")}</span>` : ""}
      </label>
      <span class="status ${line.status === "on_hand" ? "status-ok" : "status-unknown"}">${esc(lineLabel(line))}</span>
    </li>`;
  }).join("");
  const detail = $("#recipe-detail");
  detail.hidden = false;
  detail.innerHTML = `
    <p class="kicker">${esc(recipe.source_name)}</p>
    <h2>${esc(recipe.title)}</h2>
    <p>${esc(recipe.summary)}</p>
    <p class="note">${esc(recipe.source_note)}</p>
    <form class="scale" data-scale="${esc(recipe.id)}">
      <label>Servings <input name="servings" type="number" min="1" step="1" value="${esc(portion)}"></label>
      <button type="submit">Scale</button>
    </form>
    <ul>${lines}</ul>
    <p class="credit">${esc(recipe.photo_credit || "")}</p>
    <div class="hero-actions">
      <label>Day <select id="plan-day">${state.week.days.map((day) => `<option value="${esc(day.date)}">${esc(day.label)}</option>`).join("")}</select></label>
      <button type="button" class="primary" data-plan-recipe="${esc(recipe.id)}">Add to that day</button>
    </div>`;
  detail.scrollIntoView({ block: "nearest" });
}

function renderShop() {
  const shop = state.shop;
  const root = $("#shop-list");
  if (shop.empty) {
    root.innerHTML = `<p class="empty">No gaps in this week's plan, and no notes of your own.</p>`;
    return;
  }
  const unresolved = (shop.unresolved || []).map((item) => `<li><strong>${esc(item.title)}</strong> — ${esc(item.summary)}</li>`).join("");
  const aisles = shop.aisles.map((aisle) => `
    <section class="shop-aisle">
      <h2>${esc(aisle.name)}</h2>
      ${aisle.items.map((item) => `
        <article class="shop-item">
          <input type="checkbox" data-check-item="${esc(item.id)}" ${item.checked ? "checked" : ""} aria-label="Check off ${esc(item.label)}">
          <div>
            <p class="origin">${item.manual ? "Added by you" : "Suggested by the plan"}</p>
            <h3>${esc(item.label)}${item.amount_label && item.origin === "suggestion" ? ` · ${esc(item.amount_label)}` : ""}</h3>
            ${item.on_hand_note ? `<p class="note">${esc(item.on_hand_note)}</p>` : ""}
            ${item.manual && item.amount_label ? `<p>${esc(item.amount_label)}</p>` : ""}
            ${item.estimate ? `<p class="note">Part of the amount on hand is an estimate.</p>` : ""}
            ${item.causes && item.causes.length ? `
              <details class="causes">
                <summary>Which meals</summary>
                <ul>${item.causes.map((cause) => `<li>${esc(cause.title)} · ${esc(cause.day)} · ${esc(cause.short_label)}</li>`).join("")}</ul>
              </details>` : ""}
            <label class="note">Package you might buy
              <input data-package="${esc(item.id)}" value="${esc(item.package_note || "")}" placeholder="200 g bag">
            </label>
            ${item.ingredient_id ? `
              <form class="receive" data-receive="${esc(item.id)}" data-ingredient="${esc(item.ingredient_id)}" data-unit="${esc(item.unit || "each")}">
                <label>Received <input name="quantity" inputmode="decimal" value="${item.amount_needed || ""}" required></label>
                <span>${esc(item.unit || "")}</span>
                <button type="submit">Put groceries away</button>
              </form>` : ""}
          </div>
        </article>`).join("")}
    </section>`).join("");
  root.innerHTML = `${unresolved ? `<section><h2>Not on the list</h2><ul>${unresolved}</ul><p class="note">These are unknown amounts, unmatched words, or units that do not convert. They are not guessed into a purchase.</p></section>` : ""}${aisles}`;
}

async function renderCook() {
  const root = $("#view-cook");
  let preview;
  try {
    preview = await api("/api/cook/preview", { meal_id: cookMealId });
  } catch (error) {
    root.innerHTML = `<p class="empty">${esc(error.message)}</p>`;
    return;
  }
  const meal = state.week.days.flatMap((day) => day.meals).find((item) => item.id === cookMealId);
  const recipe = state.recipes.find((item) => item.id === (meal && meal.recipe_id));
  const steps = (recipe && recipe.steps) || [];
  root.innerHTML = `
    <p class="kicker">Cook</p>
    <h1>${esc(preview.title)}</h1>
    <p class="lede">${esc(preview.basis || preview.note || "")}</p>
    ${steps.map((step, index) => `
      <p class="cook-step">${esc(step.text)}</p>
      ${step.seconds ? `<p><button type="button" class="timer" data-timer="${step.seconds}" data-index="${index}">Start ${Math.round(step.seconds / 60)} min timer</button> <span id="timer-${index}" class="timer"></span></p>` : ""}
    `).join("")}
    <form id="cook-form">
      <h2>Confirm what you used</h2>
      ${(preview.lines || []).map((line, index) => `
        <div class="cook-line">
          <label>${esc(line.name)}
            <input name="quantity-${index}" inputmode="decimal" value="${esc(line.quantity)}" data-lot="${esc(line.lot_id || "")}" data-unit="${esc(line.unit)}">
          </label>
          <span>${esc(line.unit)}</span>
          ${line.need_qty != null ? `<span class="note">Recipe asks ${esc(line.need_qty)} ${esc(line.need_unit)}</span>` : ""}
          ${line.warning ? `<span class="note">${esc(line.warning)}</span>` : ""}
        </div>`).join("")}
      ${preview.leftover ? "" : `
        <label class="check">Leftover portions to keep
          <input name="leftover" type="number" min="0" step="1" value="${esc(preview.leftover_servings || 0)}">
        </label>`}
      <div class="hero-actions">
        <button type="submit" class="primary">${preview.leftover ? "Mark the leftover eaten" : "Deduct and save leftovers"}</button>
        <button type="button" id="close-cook">Back to the week</button>
      </div>
    </form>`;
}

function isoShift(iso, days) {
  const [year, month, day] = iso.split("-").map(Number);
  const next = new Date(year, month - 1, day);
  next.setDate(next.getDate() + days);
  const m = String(next.getMonth() + 1).padStart(2, "0");
  const d = String(next.getDate()).padStart(2, "0");
  return `${next.getFullYear()}-${m}-${d}`;
}

function shiftDay(by) {
  return isoShift(state.week_start, by * 7);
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
    return;
  }
  if (event.target.id === "clear-sample") {
    takeState(await api("/api/sample/clear", {}));
    return;
  }
  if (event.target.id === "plan-today" || event.target.id === "plan-monday") {
    const rec = state.today_view.recommendation;
    const day = event.target.id === "plan-monday"
      ? state.week.days.find((item) => item.label === "Monday")
      : state.week.days.find((item) => item.is_today) || state.week.days[0];
    try {
      await planRecipe(rec.recipe_id, day.date, $("#save-portion") && $("#save-portion").checked);
    } catch (error) { showError(error); }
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
    const day = ($("#plan-day") && $("#plan-day").value) || (state.week.days.find((item) => item.is_today) || state.week.days[0]).date;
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
    const meal = state.week.days.flatMap((day) => day.meals).find((item) => item.id === pin.dataset.pin);
    try { takeState(await api(`/api/meals/${pin.dataset.pin}`, { pinned: !meal.pinned })); } catch (error) { showError(error); }
    return;
  }
  const cook = event.target.closest("[data-cook]");
  if (cook) {
    cookMealId = cook.dataset.cook;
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
    dayIndex = Math.min(6, Math.max(0, dayIndex + (event.target.id === "day-next" ? 1 : -1)));
    renderWeek();
    return;
  }
  if (event.target.id === "accept-move" && drawer) {
    try {
      const result = await api("/api/plan/apply", {
        meal_id: drawer.mealId, day: drawer.day, slot: drawer.slot, before_meal_id: drawer.before,
      });
      state = result.state;
      drawer = { mode: "accepted", result: result.explanation };
      render();
      $("#drawer-headline").focus();
    } catch (error) { showError(error); }
    return;
  }
  if (event.target.id === "cancel-move") {
    drawer = null;
    renderDrawer();
    return;
  }
  if (event.target.id === "undo-move") {
    try {
      takeState(await api("/api/undo", {}));
      drawer = { mode: "idle", result: { headline: "The move was undone.", details: ["The shortage is back where it was. Physical stock was never touched."] } };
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
    drawer = null;
    try {
      const result = await api("/api/plan/preview", {
        meal_id: form.dataset.move,
        day: data.get("day"),
        slot: data.get("slot"),
        before_meal_id: data.get("before") || null,
      });
      drawer = { mode: result.blocked ? "blocked" : "preview", result, mealId: form.dataset.move, day: data.get("day"), slot: data.get("slot"), before: data.get("before") || null };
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
    if (!receiveKeys[form.dataset.receive]) receiveKeys[form.dataset.receive] = crypto.randomUUID();
    try {
      const result = await api("/api/shop/receive", {
        quantity,
        unit: form.dataset.unit,
        idempotency_key: receiveKeys[form.dataset.receive],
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
    const lines = $$(".cook-line input", form).map((input) => ({
      lot_id: input.dataset.lot || null,
      quantity: Number(input.value),
      unit: input.dataset.unit,
    })).filter((line) => line.lot_id);
    const leftover = form.querySelector("[name=leftover]");
    try {
      takeState(await api("/api/cook", {
        meal_id: cookMealId,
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
  if (event.target.id === "recipe-search") renderRecipes();
});

document.addEventListener("dragstart", (event) => {
  const host = event.target.closest("[data-drag]");
  if (!host) return;
  dragKind = host.dataset.drag;
  event.dataTransfer.setData("text/plain", dragKind);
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
  const token = event.dataTransfer.getData("text/plain") || dragKind;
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
      drawer = { mode: result.blocked ? "blocked" : "preview", result, mealId, day, slot, before };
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
    timers.push(handle);
    if (reduce && left > 0) {
      left = 0;
    }
  };
  tick();
});

$("#restore").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const bytes = await file.arrayBuffer();
  const response = await fetch("/api/restore", {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream", "X-CHOW-Restore": "replace" },
    body: bytes,
  });
  const data = await response.json();
  if (!response.ok) showError(data.error || { message: "Restore failed." });
  else takeState(data);
});

window.addEventListener("resize", drawLinks);

api("/api/state").then((data) => {
  state = data;
  const today = state.week.days.findIndex((day) => day.is_today);
  dayIndex = today >= 0 ? today : 0;
  render();
}).catch((error) => {
  $("#view-today").innerHTML = `<p class="empty">${esc(error.message || "C.H.O.W. Chart could not read the kitchen.")}</p>`;
});
