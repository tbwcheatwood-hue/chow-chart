import { $, esc, photoPicture } from "./api.js";
import { ctx } from "./store.js";
import { recipeArt } from "./recipe_art.js";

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

function mealCard(meal) {
  const days = ctx.state.week.days.map((day) => `<option value="${esc(day.date)}" ${day.date === meal.day ? "selected" : ""}>${esc(day.short)}</option>`).join("");
  const befores = ctx.state.week.days.flatMap((day) => day.meals.map((other) => ({ ...other, dayLabel: day.short })))
    .filter((other) => other.id !== meal.id)
    .map((other) => `<option value="${esc(other.id)}">${esc(other.dayLabel)} · ${esc(other.title)}</option>`);
  const recipe = (ctx.state.recipes || []).find((item) => item.id === meal.recipe_id);
  const art = meal.photo
    ? photoPicture(meal.photo, meal.photo_alt || meal.title, "thumb")
    : recipeArt({ title: meal.title, meal_type: meal.slot, cuisine: recipe && recipe.cuisine });
  return `
    <article class="meal" draggable="true" data-meal="${esc(meal.id)}" data-day="${esc(meal.day)}" data-slot="${esc(meal.slot)}" data-drag="meal:${esc(meal.id)}">
      ${art}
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
        ${meal.recipe_id ? `<button type="button" data-cook-mode="${esc(meal.recipe_id)}">Cook Mode</button>` : ""}
        ${meal.cook_event_id ? `<button type="button" data-reverse="${esc(meal.cook_event_id)}">Reverse cook</button>` : ""}
      </form>
    </article>`;
}

export function renderWeek() {
  const start = ctx.state.week.days[0];
  const end = ctx.state.week.days[6];
  $("#week-title").textContent = start ? `${start.short} – ${end.short}` : "This week";
  $("#days").innerHTML = ctx.state.week.days.map((day) => `
    <section class="day ${day.is_today ? "is-today" : ""}" data-day="${esc(day.date)}">
      <h3>${esc(day.short)}</h3>
      <div class="day-drop" data-day="${esc(day.date)}" data-slot="dinner">
        ${day.meals.map(mealCard).join("") || `<p class="note">Nothing planned.</p>`}
      </div>
    </section>`).join("");
  const day = ctx.state.week.days[ctx.dayIndex] || ctx.state.week.days[0];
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
  renderWeekRail();
  renderDrawer();
  requestAnimationFrame(drawLinks);
}

function renderWeekRail() {
  const rail = $("#week-rail");
  if (!rail) return;
  const meals = ctx.state.week.days.flatMap((day) => day.meals);
  const prep = meals.filter((meal) => meal.slot === "prep" || meal.leftover_servings || meal.produces_label || meal.from_label);
  const prepList = prep.length
    ? prep.map((meal) => {
        const detail = meal.produces_label || meal.from_label || (meal.leftover_servings ? `Set aside ${meal.leftover_servings} portion${meal.leftover_servings === 1 ? "" : "s"}` : "Prep ahead");
        return `<li>${esc(meal.title)} <span class="note">(${esc(detail)})</span></li>`;
      }).join("")
    : `<li>Plan a meal with <strong>Save one portion</strong> to build your prep list.</li>`;
  const prepSheet = (ctx.state.prep && ctx.state.prep.sheet) || { shared_prep: [], batch_cook: [] };
  const shared = prepSheet.shared_prep || [];
  const batch = prepSheet.batch_cook || [];
  const prepSheetHtml = shared.length || batch.length
    ? `<section class="week-rail-card prep-sheet">
        <h2>Sunday Prep-Ahead Sheet</h2>
        ${shared.length ? `<h3>Chop once</h3><ul>${shared.map((item) => `<li>${esc(item.name)} <span class="note">${esc(item.total_label || "")} · used in ${esc(item.count)} meals</span></li>`).join("")}</ul>` : ""}
        ${batch.length ? `<h3>Batch-cook</h3><ul>${batch.map((item) => `<li>${esc(item.task)} <span class="note">${esc(item.total_label || "")} · ${esc(item.count)} meals</span></li>`).join("")}</ul>` : ""}
      </section>`
    : "";
  const shop = ctx.state.shop || {};
  const aisles = shop.aisles || [];
  const total = aisles.reduce((sum, aisle) => sum + aisle.items.length, 0);
  const shopHtml = total
    ? aisles.map((aisle, index) => {
        const items = aisle.items.slice(0, index === 0 ? 6 : 4);
        const more = aisle.items.length - items.length;
        return `<div class="rail-aisle"><h3>${esc(aisle.name)}</h3><ul>${items.map((item) => `<li class="rail-item ${item.checked ? "done" : ""}"><label><input type="checkbox" data-check-item="${esc(item.id)}" ${item.checked ? "checked" : ""}> <span>${esc(item.label)}</span></label></li>`).join("")}${more > 0 ? `<li class="rail-more">+ ${more} more</li>` : ""}</ul></div>`;
      }).join("")
    : `<p class="note">${esc(shop.empty ? "No gaps in this week's plan." : "Nothing on the grocery list yet.")}</p>`;
  rail.innerHTML = `
    <section class="week-rail-card prep">
      <h2>Sunday Batch-Prep Plan</h2>
      <ul>${prepList}</ul>
    </section>
    ${prepSheetHtml}
    <section class="week-rail-card grocery">
      <h2>Grocery List <span class="rail-count">${esc(total)} item${total === 1 ? "" : "s"}</span></h2>
      ${shopHtml}
    </section>`;
}

export function renderDrawer() {
  const headline = $("#drawer-headline");
  const body = $("#drawer-body");
  if (!ctx.drawer) {
    headline.textContent = "Move a meal to see what it changes.";
    body.innerHTML = `<p>The pantry stays put until you cook. A card on the week is a plan, not a deduction.</p>`;
    return;
  }
  const result = ctx.drawer.result || {};
  headline.textContent = result.headline || "What changed?";
  const details = (result.details || []).map((line) => `<p>${esc(line)}</p>`).join("");
  let actions = "";
  if (ctx.drawer.mode === "preview" && !result.blocked) {
    actions = `<div class="drawer-actions">
      <button type="button" class="primary" id="accept-move">Accept the move</button>
      <button type="button" id="cancel-move">Leave the week as it is</button>
    </div>
    <p class="note">This has not changed the plan yet.</p>`;
  } else if (ctx.drawer.mode === "accepted") {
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

export function drawLinks() {
  // Leftover cards say where they come from. A measured line across a
  // scrolling week was covering the days, so it stays off.
  const svg = $("#links");
  if (svg) svg.innerHTML = "";
}
