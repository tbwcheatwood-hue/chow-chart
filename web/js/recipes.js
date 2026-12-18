import { $, $$, api, esc, photoPicture } from "./api.js";
import { ctx, showError, takeState } from "./store.js";

let importPreview = null;

function recipePhoto(recipe, kind) {
  const src = recipe.photo || "";
  if (src.startsWith("/api/")) {
    return `<img src="${esc(src)}" alt="${esc(recipe.photo_alt || "")}" loading="lazy">`;
  }
  return photoPicture(src, recipe.photo_alt || "", kind);
}

export function renderRecipes() {
  const query = ($("#recipe-search").value || "").trim().toLowerCase();
  const recipes = ctx.state.recipes.filter((recipe) => {
    const hay = `${recipe.title} ${recipe.summary} ${recipe.lines.map((line) => line.raw_text || line.name).join(" ")}`.toLowerCase();
    return !query || hay.includes(query);
  });
  $("#recipe-list").innerHTML = recipes.map((recipe) => `
    <button type="button" class="recipe" data-open-recipe="${esc(recipe.id)}">
      ${recipePhoto(recipe, "thumb")}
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

export async function openRecipe(id, servings) {
  const recipe = ctx.state.recipes.find((item) => item.id === id);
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
    ${recipePhoto(recipe, "detail")}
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
      <label>Day <select id="plan-day">${ctx.state.week.days.map((day) => `<option value="${esc(day.date)}">${esc(day.label)}</option>`).join("")}</select></label>
      <button type="button" class="primary" data-plan-recipe="${esc(recipe.id)}">Add to that day</button>
      <label class="button file-button">Photo
        <input id="recipe-photo" type="file" accept="image/jpeg,image/png,image/webp" data-recipe="${esc(recipe.id)}">
      </label>
    </div>`;
  detail.scrollIntoView({ block: "nearest" });
}

export async function renderCook() {
  const root = $("#view-cook");
  let preview;
  try {
    preview = await api("/api/cook/preview", { meal_id: ctx.cookMealId });
  } catch (error) {
    root.innerHTML = `<p class="empty">${esc(error.message)}</p>`;
    return;
  }
  const meal = ctx.state.week.days.flatMap((day) => day.meals).find((item) => item.id === ctx.cookMealId);
  const recipe = ctx.state.recipes.find((item) => item.id === (meal && meal.recipe_id));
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

function importLines(lines) {
  return (lines || []).map((line) => {
    const item = {
      name: line.name,
      raw: line.raw,
      quantity: line.quantity,
      unit: line.unit,
    };
    if (line.match_status === "unmatched") item.match_status = "unmatched";
    return item;
  });
}

function renderImportPreview(preview) {
  importPreview = preview;
  const host = $("#import-preview");
  host.hidden = false;
  const lines = (preview.lines || []).map((line) => {
    const parsed = line.quantity != null && line.unit
      ? `${esc(line.quantity)} ${esc(line.unit)}`
      : "Kept as written";
    return `<li>${esc(line.raw)} <span class="note">${parsed}${line.match_status === "unmatched" ? " · not matched" : ""}</span></li>`;
  }).join("");
  host.innerHTML = `
    <p class="kicker">${esc(preview.source_name)}</p>
    <h2>Preview</h2>
    <p class="note">${esc(preview.source_note)}</p>
    <form id="import-save" class="quick">
      <label>Title <input id="import-title" name="title" value="${esc(preview.title)}" required></label>
      <label>Servings <input id="import-servings" name="servings" type="number" min="1" step="1" value="${esc(preview.servings)}"></label>
      <label>Minutes <input id="import-minutes" name="minutes" type="number" min="0" step="1" value="${esc(preview.minutes)}"></label>
      <ul>${lines}</ul>
      <div class="mast-actions">
        <button type="submit" class="primary">Save recipe</button>
      </div>
    </form>`;
}

const recipeImport = $("#recipe-import");
if (recipeImport) {
  recipeImport.addEventListener("submit", async (event) => {
    event.preventDefault();
    const note = $("#import-note");
    note.textContent = "";
    try {
      const result = await api("/api/recipes/import", {
        source: $("#import-source").value,
        body: $("#import-body").value,
      });
      renderImportPreview(result.preview);
    } catch (error) {
      note.textContent = error.message || "That recipe could not be read.";
      showError(error);
    }
  });
}

document.addEventListener("submit", async (event) => {
  if (event.target.id !== "import-save") return;
  event.preventDefault();
  if (!importPreview) return;
  const note = $("#import-note");
  try {
    const saved = await api("/api/recipes", {
      title: $("#import-title").value.trim(),
      servings: Number($("#import-servings").value) || 1,
      minutes: Number($("#import-minutes").value) || 20,
      lines: importLines(importPreview.lines),
      steps: importPreview.steps,
      source_name: importPreview.source_name,
      source_note: importPreview.source_note,
      summary: importPreview.summary,
    });
    takeState(saved);
    if (note) note.textContent = "Saved.";
    openRecipe(saved.recipe_id);
  } catch (error) {
    if (note) note.textContent = error.message || "That recipe was not saved.";
    showError(error);
  }
});

document.addEventListener("change", async (event) => {
  if (event.target.id === "recipe-photo") {
    const file = event.target.files && event.target.files[0];
    const recipeId = event.target.dataset.recipe;
    if (!file || !recipeId) return;
    try {
      const body = await file.arrayBuffer();
      const response = await fetch(`/api/recipes/${recipeId}/photo`, {
        method: "POST",
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body,
      });
      const data = await response.json();
      if (!response.ok) throw data.error || { message: "That photo was not stored." };
      takeState(data);
      openRecipe(recipeId);
    } catch (error) {
      showError(error);
    }
    return;
  }
  if (event.target.id !== "import-kitchen") return;
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const note = $("#import-note");
  try {
    const parsed = JSON.parse(await file.text());
    takeState(await api("/api/import", parsed));
    if (note) note.textContent = "Imported.";
  } catch (error) {
    const message = error.message || "That file could not be imported.";
    if (note) note.textContent = message;
    showError(error instanceof SyntaxError ? { message: "That file is not JSON." } : error);
  }
});

export function cookLines(form) {
  return $$(".cook-line input", form).map((input) => ({
    lot_id: input.dataset.lot || null,
    quantity: Number(input.value),
    unit: input.dataset.unit,
  })).filter((line) => line.lot_id);
}
