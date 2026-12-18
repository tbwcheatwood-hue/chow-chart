import { $, $$, api, esc, photoPicture } from "./api.js";
import { recipeArt } from "./recipe_art.js";
import { ctx, showError, takeState } from "./store.js";
import { recipeMediaControls } from "./media_ui.js";
import { renderRecipeNutrition } from "./nutrition_ui.js";
import { renderSubstitutionButtons } from "./ai_souschef.js";

const PAGE_SIZE = 40;
const SEARCH_MS = 200;

const MEALS = [
  ["", "All"],
  ["breakfast", "Breakfast"],
  ["lunch", "Lunch"],
  ["dinner", "Dinner"],
  ["side", "Side"],
  ["snack", "Snack"],
];

const EQUIPMENT = [
  ["stovetop", "Stovetop"],
  ["oven", "Oven"],
  ["grill", "Grill/Smoker"],
  ["pressure_cooker", "Pressure Cooker"],
  ["slow_cooker", "Slow Cooker"],
  ["air_fryer", "Air Fryer"],
  ["no_cook", "No-Cook"],
];

const filters = {
  meal: "",
  cuisine: "",
  maxTime: "",
  equipment: "",
  diets: [],
  pantry: false,
  page: 1,
};

let importPreview = null;
let opened = false;
let mode = null;
let items = [];
let total = null;
let hasMore = false;
let loading = false;
let requestSerial = 0;
let searchTimer = null;
let opening = null;
let drawerRecipe = null;
let drawerBaseServings = 1;
let returnFocus = null;

function recipePhoto(recipe, kind) {
  const src = typeof recipe.photo === "string" ? recipe.photo.trim() : "";
  if (!src) return recipeArt(recipe);
  if (src.startsWith("/api/")) {
    return `<img data-recipe-photo src="${esc(src)}" alt="${esc(recipe.photo_alt || recipe.title || "")}" width="1200" height="900" loading="lazy">`;
  }
  if (src.startsWith("/media/")) {
    const shown = kind === "thumb" ? src.replace("-full.webp", "-thumb.webp") : src;
    return `<img data-recipe-photo src="${esc(shown)}" alt="${esc(recipe.photo_alt || recipe.title || "")}" width="1200" height="900" loading="lazy">`;
  }
  return photoPicture(src, recipe.photo_alt || recipe.title || "", kind);
}

function minutesOf(recipe) {
  if (recipe.total_minutes != null && recipe.total_minutes !== "") return recipe.total_minutes;
  return recipe.minutes;
}

function pantryCounts(recipe) {
  if (recipe.pantry && recipe.pantry.need != null && recipe.pantry.have != null) {
    return {
      have: recipe.pantry.have,
      need: recipe.pantry.need,
      missing: recipe.pantry.missing || [],
    };
  }
  const lines = (recipe.lines || []).filter((line) => !line.optional);
  const missing = lines.filter((line) => line.status === "missing").map((line) => line.name || line.raw_text);
  return {
    have: lines.filter((line) => line.status === "on_hand").length,
    need: lines.length,
    missing,
  };
}

function showPantryBadge() {
  return filters.pantry;
}

function availabilityLabel(recipe) {
  if (recipe.availability === "can_cook_now") return "Can cook now";
  if (recipe.availability === "planned") return "Already planned";
  if (recipe.availability) return "Missing ingredients";
  return "";
}

function card(recipe) {
  const counts = pantryCounts(recipe);
  const badge = showPantryBadge() && counts.need
    ? `<span class="pantry-badge">${esc(counts.have)}/${esc(counts.need)} in pantry</span>`
    : "";
  const availability = availabilityLabel(recipe);
  const status = availability
    ? `<span class="status ${recipe.availability === "can_cook_now" ? "status-ok" : recipe.availability === "planned" ? "status-plan" : "status-short"}">${esc(availability)}</span>`
    : "";
  const minutes = minutesOf(recipe);
  const meal = labelize(recipe.meal_type || "Recipe");
  const bits = [recipe.cuisine, recipe.difficulty].filter(Boolean);
  return `
    <button type="button" class="recipe" data-open-recipe="${esc(recipe.id)}">
      ${recipePhoto(recipe, "thumb")}
      <span>
        <span class="recipe-meal">${esc(meal)}${minutes != null && minutes !== "" ? ` · ${esc(minutes)} min` : ""}</span>
        ${status || badge ? `<span class="recipe-badges">${status}${badge}</span>` : ""}
        <h3>${esc(recipe.title)}</h3>
        <span class="note">${esc(bits.join(" · "))}</span>
      </span>
    </button>`;
}

function paint(list) {
  const host = $("#recipe-list");
  if (!host) return;
  const count = $("#recipe-count");
  if (count) {
    count.textContent = list.length && mode === "catalog" && total != null
      ? `Showing ${list.length} of ${total}`
      : "";
  }
  const empty = loading ? "Loading recipes…" : "No recipe matches that search.";
  host.innerHTML = list.map(card).join("") || `<p class="empty">${empty}</p>`;
  const more = $("#recipe-more");
  if (more) {
    more.hidden = !hasMore;
    more.disabled = loading;
    more.textContent = loading ? "Loading…" : "Load more";
  }
}

function stateRecipes() {
  return (ctx.state && ctx.state.recipes) || [];
}

function listText(value) {
  if (Array.isArray(value)) return value.join(" ").toLowerCase();
  return String(value || "").toLowerCase();
}

function localMatches(recipe) {
  const query = ($("#recipe-search").value || "").trim().toLowerCase();
  if (query) {
    const hay = `${recipe.title || ""} ${recipe.summary || ""} ${recipe.description || ""} ${(recipe.lines || []).map((line) => line.raw_text || line.name).join(" ")}`.toLowerCase();
    if (!hay.includes(query)) return false;
  }
  if (filters.meal) {
    if (String(recipe.meal_type || "").toLowerCase() !== filters.meal) return false;
  }
  if (filters.cuisine && String(recipe.cuisine || "") !== filters.cuisine) return false;
  if (filters.maxTime) {
    const minutes = Number(minutesOf(recipe));
    if (!Number.isFinite(minutes) || minutes > Number(filters.maxTime)) return false;
  }
  if (filters.equipment) {
    const equipment = listText(recipe.equipment);
    if (!equipment.split(/[\s,]+/).includes(filters.equipment)) return false;
  }
  if (filters.diets.length) {
    const tags = `${listText(recipe.dietary_tags)} ${listText(recipe.tags)}`;
    if (!filters.diets.every((diet) => tags.includes(String(diet).toLowerCase()))) return false;
  }
  if (filters.pantry) {
    if (recipe.pantry && Array.isArray(recipe.pantry.missing)) {
      if (recipe.pantry.missing.length) return false;
    } else if (recipe.availability && recipe.availability !== "can_cook_now") return false;
  }
  return true;
}

function paintLocal() {
  const matched = stateRecipes().filter(localMatches);
  const shown = matched.slice(0, filters.page * PAGE_SIZE);
  total = matched.length;
  hasMore = shown.length < matched.length;
  items = shown;
  paint(shown);
}

export function renderRecipes() {
  if (!opened || !mode) return;
  if (mode === "local") paintLocal();
  else paint(items);
}

function queryPath(page) {
  const params = new URLSearchParams();
  params.set("limit", String(PAGE_SIZE));
  params.set("page", String(page));
  const query = ($("#recipe-search").value || "").trim();
  if (query) params.set("q", query);
  if (filters.meal) params.set("meal_type", filters.meal);
  if (filters.cuisine) params.set("cuisine", filters.cuisine);
  if (filters.maxTime) params.set("max_time", String(filters.maxTime));
  if (filters.equipment) params.set("equipment", filters.equipment);
  filters.diets.forEach((diet) => params.append("diet", diet));
  if (filters.pantry) params.set("pantry_match", "1");
  return `/api/recipes?${params.toString()}`;
}

function legacyListFailure(status, data) {
  if (status === 404) return true;
  const error = data && data.error;
  if (!error) return Boolean(data && data.id && data.title && !Array.isArray(data.items));
  const code = error.code || "";
  if (code === "missing_recipe" || code === "missing" || code === "bad_method" || code === "bad_path") return true;
  return /not in the library|does not exist|not found/i.test(String(error.message || ""));
}

async function readCatalog(page) {
  let response;
  try {
    response = await fetch(queryPath(page), { headers: { Accept: "application/json" }, cache: "no-store" });
  } catch (error) {
    return { fallback: true };
  }
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  if (!response.ok || !data || !Array.isArray(data.items)) {
    if (legacyListFailure(response.status, data)) return { fallback: true };
    return { error: (data && data.error) || { message: "The recipe library could not be read." } };
  }
  return { data };
}

function facetNames(list) {
  return (list || []).map((entry) => (typeof entry === "string" ? entry : entry && entry.name)).filter(Boolean);
}

function labelize(value) {
  return String(value || "").replace(/[_-]+/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

function fillCuisines(names) {
  const select = $("#recipe-cuisine");
  if (!select) return;
  const unique = [...new Set(names.filter(Boolean))];
  if (filters.cuisine && !unique.includes(filters.cuisine)) unique.unshift(filters.cuisine);
  unique.sort((a, b) => a.localeCompare(b));
  select.innerHTML = `<option value="">Any cuisine</option>${unique.map((name) => `<option value="${esc(name)}"${name === filters.cuisine ? " selected" : ""}>${esc(name)}</option>`).join("")}`;
}

function fillDiets(names) {
  const host = $("#diet-toggles");
  if (!host) return;
  const unique = [...new Set([...(names || []), ...filters.diets])];
  host.innerHTML = unique.map((name) => `
    <label class="check diet-toggle"><input type="checkbox" data-diet="${esc(name)}"${filters.diets.includes(name) ? " checked" : ""}> ${esc(labelize(name))}</label>`).join("");
}

function applyFacets(facets) {
  if (!facets) return;
  fillCuisines(facetNames(facets.cuisines));
  fillDiets(facetNames(facets.dietary_tags));
}

function moreFrom(data, page) {
  if (data.pages != null && data.pages !== "") return page < Number(data.pages);
  if (data.total != null && data.total !== "") return page * PAGE_SIZE < Number(data.total);
  return data.items.length === PAGE_SIZE;
}

async function reload({ append = false } = {}) {
  const page = append ? filters.page + 1 : 1;
  const serial = ++requestSerial;
  if (mode === "local") {
    if (!append) filters.page = 1;
    paintLocal();
    return;
  }
  loading = true;
  if (!append) paint(items);
  const result = await readCatalog(page);
  if (serial !== requestSerial) return;
  loading = false;
  if (result.fallback && mode !== "catalog") {
    mode = "local";
    filters.page = append ? page : 1;
    fillCuisines(stateRecipes().map((recipe) => recipe.cuisine));
    paintLocal();
    return;
  }
  if (result.fallback) {
    loading = false;
    showError({ message: "The recipe library could not be read." });
    paint(items);
    return;
  }
  if (result.error) {
    showError(result.error);
    paint(items);
    return;
  }
  mode = "catalog";
  const data = result.data;
  total = data.total != null ? data.total : null;
  if (append) {
    const seen = new Set(items.map((item) => item.id));
    data.items.forEach((item) => {
      if (!seen.has(item.id)) items.push(item);
    });
  } else {
    items = data.items.slice();
  }
  filters.page = page;
  hasMore = moreFrom(data, page);
  applyFacets(data.facets);
  paint(items);
}

export function ensureLibrary() {
  ensureChrome();
  opened = true;
  if (mode) {
    renderRecipes();
    return Promise.resolve();
  }
  if (!opening) {
    opening = reload().finally(() => {
      opening = null;
    });
  }
  return opening;
}

export function onRecipeQuery() {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    filters.page = 1;
    reload();
  }, SEARCH_MS);
}

function syncMealPressed() {
  $$("#meal-tabs [data-meal-type]").forEach((button) => {
    button.setAttribute("aria-pressed", button.dataset.mealType === filters.meal ? "true" : "false");
  });
}

function syncChip(selector, current) {
  $$(selector).forEach((button) => {
    button.setAttribute("aria-pressed", button.dataset.value === current ? "true" : "false");
  });
}

function ensureChrome() {
  if ($("#recipe-filters")) return;
  const list = $("#recipe-list");
  if (!list) return;
  list.insertAdjacentHTML("beforebegin", `
    <div id="recipe-filters" class="recipe-filters">
      <div id="meal-tabs" class="chip-row" role="group" aria-label="Meal type">
        ${MEALS.map(([value, label]) => `<button type="button" data-meal-type="${esc(value)}" aria-pressed="${value === "" ? "true" : "false"}">${esc(label)}</button>`).join("")}
      </div>
      <label>Cuisine
        <select id="recipe-cuisine"><option value="">Any cuisine</option></select>
      </label>
      <div class="chip-row" role="group" aria-label="Time">
        <button type="button" data-max-time="20" data-value="20" aria-pressed="false">≤20m</button>
        <button type="button" data-max-time="40" data-value="40" aria-pressed="false">≤40m</button>
        <button type="button" data-max-time="60" data-value="60" aria-pressed="false">≤60m</button>
      </div>
      <div class="chip-row" role="group" aria-label="Equipment">
        ${EQUIPMENT.map(([value, label]) => `<button type="button" data-equipment="${esc(value)}" data-value="${esc(value)}" aria-pressed="false">${esc(label)}</button>`).join("")}
      </div>
      <div id="diet-toggles" class="diet-toggles"></div>
      <label class="check" for="pantry-match"><input id="pantry-match" type="checkbox"> Cook from pantry</label>
    </div>
    <p id="recipe-count" class="note" role="status"></p>`);
  list.insertAdjacentHTML("afterend", `<p class="recipe-more-wrap"><button type="button" id="recipe-more" hidden>Load more</button></p>`);
  const detail = $("#recipe-detail");
  if (!detail || $("#recipe-drawer-root")) return;
  const root = document.createElement("div");
  root.id = "recipe-drawer-root";
  root.className = "recipe-drawer-root";
  root.hidden = true;
  root.innerHTML = `<button type="button" class="recipe-drawer-scrim" data-close-recipe tabindex="-1" aria-label="Close recipe"></button>`;
  detail.classList.add("recipe-drawer");
  detail.setAttribute("role", "dialog");
  detail.setAttribute("aria-modal", "true");
  detail.setAttribute("aria-labelledby", "recipe-drawer-title");
  root.append(detail);
  document.body.append(root);
}

function findRecipe(id) {
  return items.find((item) => item.id === id) || stateRecipes().find((item) => item.id === id) || null;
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

function ingredientEntries(recipe) {
  const missing = new Set((recipe.pantry && recipe.pantry.missing || []).map((name) => String(name).toLowerCase()));
  const source = Array.isArray(recipe.lines) && recipe.lines.length ? recipe.lines : (recipe.ingredients || []);
  return source.map((line) => {
    const name = line.name || line.raw_text || "";
    let status = line.status || "";
    if (!status && recipe.pantry) {
      status = missing.has(String(line.name || name).toLowerCase()) ? "missing" : "on_hand";
    }
    const quantity = line.quantity != null ? line.quantity : line.need_qty;
    return {
      name,
      quantity,
      unit: line.unit || line.need_unit || "",
      status,
      optional: Boolean(line.optional),
    };
  });
}

function missingNames(recipe) {
  if (recipe.pantry && Array.isArray(recipe.pantry.missing) && recipe.pantry.missing.length) {
    return recipe.pantry.missing.filter(Boolean);
  }
  return ingredientEntries(recipe)
    .filter((line) => line.status === "missing" && !line.optional)
    .map((line) => line.name)
    .filter(Boolean);
}

function trimNum(value) {
  const rounded = Math.round(Number(value) * 100) / 100;
  if (!Number.isFinite(rounded)) return "";
  return String(rounded);
}

function storageHtml(notes) {
  if (!notes) return "";
  if (typeof notes === "string") return `<h3>Storage</h3><p>${esc(notes)}</p>`;
  const rows = Object.entries(notes).map(([key, value]) => {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    return `<li><strong>${esc(labelize(key))}</strong> ${esc(text)}</li>`;
  }).join("");
  return rows ? `<h3>Storage</h3><ul>${rows}</ul>` : "";
}

function stepsHtml(steps) {
  return (steps || []).map((step) => {
    const text = typeof step === "string" ? step : step.text;
    if (!text) return "";
    return `<li>${esc(text)}</li>`;
  }).join("");
}

function metaBits(recipe) {
  const bits = [];
  if (recipe.cuisine) bits.push(recipe.cuisine);
  if (recipe.meal_type) bits.push(labelize(recipe.meal_type));
  const minutes = minutesOf(recipe);
  if (minutes != null && minutes !== "") bits.push(`${minutes} min`);
  if (recipe.difficulty) bits.push(labelize(recipe.difficulty));
  if (recipe.source_name) bits.push(recipe.source_name);
  return bits;
}

function equipmentText(recipe) {
  const raw = recipe.equipment;
  const values = Array.isArray(raw) ? raw : String(raw || "").split(/[\s,]+/).filter(Boolean);
  if (!values.length) return "";
  const labels = values.map((value) => {
    const known = EQUIPMENT.find((item) => item[0] === value);
    return known ? known[1] : labelize(value);
  });
  return labels.join(", ");
}

function closeDrawer() {
  const root = $("#recipe-drawer-root");
  const detail = $("#recipe-detail");
  const closedId = drawerRecipe && drawerRecipe.id;
  if (root) root.hidden = true;
  if (detail) detail.hidden = true;
  document.body.classList.remove("drawer-open");
  drawerRecipe = null;
  const back = returnFocus;
  returnFocus = null;
  const insideDialog = back && detail && detail.contains(back);
  if (back && back.isConnected && !insideDialog && typeof back.focus === "function") {
    back.focus();
    if (document.activeElement === back) return;
  }
  if (closedId) {
    const matches = $$(`[data-open-recipe="${CSS.escape(String(closedId))}"]`);
    const again = matches.find((item) => item.getClientRects().length > 0) || matches[0];
    if (again) again.focus();
  }
}

function focusableIn(root) {
  return $$("button, [href], input, select, textarea", root).filter((el) => !el.disabled && el.getAttribute("tabindex") !== "-1" && !el.hidden);
}

function drawDetail(recipe, servings) {
  drawerRecipe = recipe;
  drawerBaseServings = Number(recipe.servings) || 1;
  const portion = Number(servings) || drawerBaseServings;
  const lines = ingredientEntries(recipe).map((line) => {
    const qty = line.quantity != null && line.quantity !== ""
      ? trimNum(Number(line.quantity) * (portion / drawerBaseServings))
      : "";
    const label = lineLabel(line);
    const statusClass = line.status === "on_hand" ? "status-ok" : line.status === "missing" ? "status-short" : "status-unknown";
    return `<li>
      <span>${esc(line.name)} ${qty ? `<span class="note qty" data-base="${esc(line.quantity)}" data-unit="${esc(line.unit)}">${esc(qty)} ${esc(line.unit)}</span>` : ""}</span>
      ${label ? `<span class="status ${statusClass}">${esc(label)}</span>` : ""}
    </li>`;
  }).join("");
  const missing = missingNames(recipe);
  const steps = stepsHtml(recipe.steps);
  const equipment = equipmentText(recipe);
  const diets = Array.isArray(recipe.dietary_tags) ? recipe.dietary_tags.map(labelize).join(", ") : (recipe.dietary_tags || "");
  const detail = $("#recipe-detail");
  const root = $("#recipe-drawer-root");
  detail.hidden = false;
  if (root) root.hidden = false;
  document.body.classList.add("drawer-open");
  detail.dataset.baseServings = String(drawerBaseServings);
  const pills = [
    ...[recipe.cuisine, recipe.meal_type ? labelize(recipe.meal_type) : "", Number(recipe.servings) ? `Serves ${recipe.servings}` : ""]
      .filter(Boolean).map((text) => `<span class="tag-pill soft">${esc(text)}</span>`),
    ...(Array.isArray(recipe.dietary_tags) ? recipe.dietary_tags : []).slice(0, 4)
      .map((tag) => `<span class="tag-pill">${esc(labelize(tag))}</span>`),
    ...(recipe.difficulty ? [`<span class="tag-pill alt">${esc(labelize(recipe.difficulty))}</span>`] : []),
  ].join("");
  const metaLine = [metaBits(recipe).join(" · "), equipment, diets].filter(Boolean).join(" · ");
  detail.innerHTML = `
    <div class="recipe-drawer-bar">
      <button type="button" id="recipe-drawer-close">‹ All Recipes</button>
      <span class="note">${esc(recipe.source_name || "Recipe library")}</span>
    </div>
    <div class="detail-hero">
      <div class="detail-photo">${recipePhoto(recipe, "detail")}</div>
      <div class="detail-intro">
        <p class="kicker">${esc(recipe.cuisine || recipe.meal_type || "Recipe")}</p>
        <h2 id="recipe-drawer-title" tabindex="-1">${esc(recipe.title)}</h2>
        <p class="detail-summary">${esc(recipe.description || recipe.summary || "")}</p>
        <div class="detail-tags">${pills}</div>
        <p class="note">${esc(metaLine)}</p>
        <div id="recipe-nutrition" class="detail-nutrition" data-recipe-nutrition></div>
        <p class="note">${esc(recipe.source_note || "")}</p>
        <div class="hero-actions">
          <label>Add to day <select id="plan-day">${(ctx.state.week.days || []).map((day) => `<option value="${esc(day.date)}">${esc(day.label)}</option>`).join("")}</select></label>
          <button type="button" class="primary" data-plan-recipe="${esc(recipe.id)}">Add to week</button>
          <button type="button" data-cook-mode="${esc(recipe.id)}">Start Cook Mode</button>
          ${missing.length ? `<button type="button" id="add-missing">Add missing to shop</button>` : ""}
          <label class="button file-button">Photo
            <input id="recipe-photo" type="file" accept="image/jpeg,image/png,image/webp" data-recipe="${esc(recipe.id)}">
          </label>
          <div id="recipe-media" class="recipe-media-host"></div>
        </div>
      </div>
    </div>
    <div class="detail-grid">
      <section class="detail-card original-card">
        <span class="card-tab">Original card</span>
        <p class="original-note">${esc(recipe.summary || recipe.description || recipe.title)}</p>
        <label class="scale">Servings
          <input id="drawer-servings" type="number" min="1" step="1" value="${esc(portion)}">
        </label>
        ${storageHtml(recipe.storage_notes)}
        ${recipe.photo_credit ? `<p class="credit">${esc(recipe.photo_credit)}</p>` : ""}
      </section>
      <section class="detail-card kitchen-card">
        <span class="card-tab olive">Kitchen copy</span>
        <h3>Ingredients</h3>
        <ul class="recipe-lines">${lines}</ul>
        <div id="recipe-ai" class="ai-sub"></div>
        ${steps ? `<h3>Directions</h3><ol class="recipe-steps">${steps}</ol>` : ""}
      </section>
    </div>`;
  const close = $("#recipe-drawer-close");
  if (close) close.focus();
  const mediaHost = $("#recipe-media");
  if (mediaHost && recipe.id) recipeMediaControls(recipe.id, mediaHost, () => {});
  const nutritionHost = $("#recipe-nutrition");
  if (nutritionHost && recipe.id) {
    api(`/api/recipes/${encodeURIComponent(recipe.id)}/nutrition`)
      .then((data) => renderRecipeNutrition(nutritionHost, data))
      .catch((error) => {
        nutritionHost.hidden = false;
        nutritionHost.textContent = (error && error.message) || "Nutrition information is not available.";
      });
  }
  const aiHost = $("#recipe-ai");
  if (aiHost && recipe.id && missing.length) {
    renderSubstitutionButtons(aiHost, recipe.id, missing).catch((error) => {
      aiHost.textContent = (error && error.message) || "Local AI swaps are not available.";
    });
  }
}

export async function openRecipe(id, servings) {
  returnFocus = document.activeElement;
  await ensureLibrary();
  let recipe = findRecipe(id);
  try {
    const full = await api(`/api/recipes/${encodeURIComponent(id)}`);
    if (full && (full.id || full.title || full.lines || full.ingredients)) {
      recipe = { ...(recipe || {}), ...full, id: full.id || id };
    }
  } catch (error) {
    if (!recipe) {
      showError(error);
      return;
    }
  }
  if (!recipe) return;
  drawDetail(recipe, servings || recipe.servings);
}

function rescaleDrawer(servings) {
  const detail = $("#recipe-detail");
  if (!detail || detail.hidden) return;
  const base = Number(detail.dataset.baseServings) || drawerBaseServings || 1;
  const portion = Number(servings);
  if (!Number.isFinite(portion) || portion <= 0) return;
  $$(".qty", detail).forEach((node) => {
    const raw = Number(node.dataset.base);
    if (!Number.isFinite(raw)) return;
    const unit = node.dataset.unit || "";
    node.textContent = `${trimNum(raw * (portion / base))} ${unit}`.trim();
  });
}

export async function renderCook() {
  const root = $("#view-cook");
  ctx.timers.forEach((handle) => window.clearTimeout(handle));
  ctx.timers = [];
  let preview;
  try {
    preview = await api("/api/cook/preview", { meal_id: ctx.cookMealId });
  } catch (error) {
    root.innerHTML = `<p class="empty">${esc(error.message)}</p>`;
    return;
  }
  const meal = ctx.state.week.days.flatMap((day) => day.meals).find((item) => item.id === ctx.cookMealId);
  const recipe = stateRecipes().find((item) => item.id === (meal && meal.recipe_id));
  const steps = (recipe && recipe.steps) || [];
  root.innerHTML = `
    <p class="kicker">Cook</p>
    <h1>${esc(preview.title)}</h1>
    <p class="lede">${esc(preview.basis || preview.note || "")}</p>
    ${steps.map((step, index) => `
      <p class="cook-step">${esc(step.text)}</p>
      ${step.seconds ? `<p><button type="button" class="timer" data-timer="${esc(step.seconds)}" data-index="${index}">Start ${Math.round(step.seconds / 60)} min timer</button> <span id="timer-${index}" class="timer"></span></p>` : ""}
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
    const submit = recipeImport.querySelector("button[type=submit]");
    if (submit) submit.disabled = true;
    try {
      const result = await api("/api/recipes/import", {
        source: $("#import-source").value,
        body: $("#import-body").value,
      });
      renderImportPreview(result.preview);
    } catch (error) {
      note.textContent = error.message || "That recipe could not be read.";
      showError(error);
    } finally {
      if (submit) submit.disabled = false;
    }
  });
}

document.addEventListener("submit", async (event) => {
  if (event.target.id !== "import-save") return;
  event.preventDefault();
  if (!importPreview) return;
  const note = $("#import-note");
  const submit = event.target.querySelector("button[type=submit]");
  if (submit) submit.disabled = true;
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
    mode = null;
    items = [];
    await ensureLibrary();
    openRecipe(saved.recipe_id);
  } catch (error) {
    if (note) note.textContent = error.message || "That recipe was not saved.";
    showError(error);
  } finally {
    if (submit && submit.isConnected) submit.disabled = false;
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
  if (event.target.id === "recipe-cuisine") {
    filters.cuisine = event.target.value;
    filters.page = 1;
    reload();
    return;
  }
  if (event.target.dataset && event.target.dataset.diet != null && event.target.closest("#diet-toggles")) {
    const diet = event.target.dataset.diet;
    if (event.target.checked) {
      if (!filters.diets.includes(diet)) filters.diets.push(diet);
    } else {
      filters.diets = filters.diets.filter((item) => item !== diet);
    }
    filters.page = 1;
    reload();
    return;
  }
  if (event.target.id === "pantry-match") {
    filters.pantry = event.target.checked;
    filters.page = 1;
    reload();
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

document.addEventListener("click", (event) => {
  const meal = event.target.closest("[data-meal-type]");
  if (meal && meal.closest("#meal-tabs")) {
    filters.meal = meal.dataset.mealType || "";
    syncMealPressed();
    filters.page = 1;
    reload();
    return;
  }
  const time = event.target.closest("[data-max-time]");
  if (time && time.closest("#recipe-filters")) {
    filters.maxTime = filters.maxTime === time.dataset.maxTime ? "" : time.dataset.maxTime;
    syncChip("#recipe-filters [data-max-time]", filters.maxTime);
    filters.page = 1;
    reload();
    return;
  }
  const equipment = event.target.closest("[data-equipment]");
  if (equipment && equipment.closest("#recipe-filters")) {
    filters.equipment = filters.equipment === equipment.dataset.equipment ? "" : equipment.dataset.equipment;
    syncChip("#recipe-filters [data-equipment]", filters.equipment);
    filters.page = 1;
    reload();
    return;
  }
  if (event.target.id === "recipe-more") {
    if (mode === "local") {
      filters.page += 1;
      paintLocal();
    } else {
      reload({ append: true });
    }
    return;
  }
  if (event.target.id === "recipe-drawer-close" || event.target.closest("[data-close-recipe]")) {
    closeDrawer();
    return;
  }
  if (event.target.id === "add-missing" && drawerRecipe) {
    const names = [...new Set(missingNames(drawerRecipe).map((name) => String(name).trim()).filter(Boolean))];
    const button = event.target;
    button.disabled = true;
    (async () => {
      let last = null;
      for (const label of names) last = await api("/api/shop", { label, aisle: "Other" });
      if (last) takeState(last);
    })().catch((error) => {
      showError(error);
    }).finally(() => {
      button.disabled = false;
    });
  }
});

document.addEventListener("input", (event) => {
  if (event.target.id === "recipe-search") onRecipeQuery();
  if (event.target.id === "drawer-servings") rescaleDrawer(event.target.value);
});

document.addEventListener("keydown", (event) => {
  const root = $("#recipe-drawer-root");
  const detail = $("#recipe-detail");
  if (!root || root.hidden || !detail || detail.hidden) return;
  if (event.key === "Escape") {
    event.preventDefault();
    closeDrawer();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = focusableIn(detail);
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});

export function cookLines(form) {
  return $$(".cook-line input", form).map((input) => ({
    lot_id: input.dataset.lot || null,
    quantity: Number(input.value),
    unit: input.dataset.unit,
  })).filter((line) => line.lot_id);
}
