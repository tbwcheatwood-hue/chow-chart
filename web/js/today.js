import { $, esc, photoPicture } from "./api.js";
import { recipeArt } from "./recipe_art.js";
import { ctx } from "./store.js";

export function renderToday() {
  const today = ctx.state.today_view;
  const root = $("#view-today");
  const rec = today.recommendation;
  const monday = ctx.state.week.days.find((day) => day.label === "Monday");
  const todayDay = ctx.state.week.days.find((day) => day.is_today) || ctx.state.week.days[0];
  const when = todayDay ? todayDay.label : "Tonight";
  let hero = "";
  if (rec) {
    hero = `
      <article class="hero" draggable="true" data-drag="recipe:${esc(rec.recipe_id)}">
        <div class="hero-photo">
          ${rec.photo ? photoPicture(rec.photo, rec.photo_alt || rec.title, "detail") : recipeArt(rec)}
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
            <button type="button" data-cook-mode="${esc(rec.recipe_id)}">Cook Mode</button>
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
  const alerts = today.prep_alerts || [];
  const alertHtml = alerts.length
    ? `<section class="prep-alerts card no-print">
        <p class="kicker">Start now for later</p>
        <h2>Advance prep alerts</h2>
        <ul>${alerts.map((alert) => `<li><strong>${esc(alert.action)}</strong> · ${esc(alert.title)} <span class="note">(${esc(alert.meal_day)} ${esc(alert.slot)})</span>${alert.overdue ? ` <span class="status status-short">Overdue</span>` : ""}<p class="note">${esc(alert.message)}</p></li>`).join("")}</ul>
      </section>`
    : "";
  root.innerHTML = `
    <div class="meal-plan-toolbar no-print">
      <div id="meal-plan-qr" data-meal-plan-qr></div>
    </div>
    ${hero}
    ${alertHtml}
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
