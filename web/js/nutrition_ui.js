/* Offline nutrition, macro and grocery budget UI helpers.
 * Zero-build ES module. Every function accepts an element or a CSS selector.
 */

function resolveElement(target, root) {
  if (!target) return null;
  if (typeof target === "string") {
    const scope = root || (typeof document !== "undefined" ? document : null);
    return scope ? scope.querySelector(target) : null;
  }
  return target;
}

function fmt(value, digits = 0) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  return number.toFixed(digits);
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function badge(label, value, tone) {
  const pill = make("span", `nutri-badge${tone ? ` nutri-${tone}` : ""}`);
  pill.appendChild(make("span", "nutri-badge-label", label));
  pill.appendChild(make("span", "nutri-badge-value", value));
  return pill;
}

export function renderRecipeNutrition(container, nutrition) {
  const host = resolveElement(container);
  if (!host) return null;
  clear(host);
  if (!nutrition || !nutrition.per_serving) {
    host.hidden = true;
    return host;
  }
  host.hidden = false;
  const per = nutrition.per_serving;
  const row = make("div", "nutri-badges");
  row.appendChild(badge("kcal", fmt(per.calories), "calories"));
  row.appendChild(badge("protein", `${fmt(per.protein_g, 1)} g`, "protein"));
  row.appendChild(badge("carbs", `${fmt(per.carbs_g, 1)} g`, "carbs"));
  row.appendChild(badge("fat", `${fmt(per.fat_g, 1)} g`, "fat"));
  if (per.cost_usd != null) {
    row.appendChild(badge("est. cost", `$${fmt(per.cost_usd, 2)}`, "cost"));
  }
  host.appendChild(row);
  const foot = make(
    "p",
    "nutri-note",
    `Per serving · ${nutrition.coverage_pct}% of ingredients matched (${nutrition.coverage_confidence} confidence)`,
  );
  host.appendChild(foot);
  if (Array.isArray(nutrition.unmatched) && nutrition.unmatched.length) {
    host.appendChild(make("p", "nutri-note nutri-missing", `Not counted: ${nutrition.unmatched.join(", ")}`));
  }
  return host;
}

export function renderWeekNutritionBar(container, weekNutrition) {
  const host = resolveElement(container);
  if (!host) return null;
  clear(host);
  if (!weekNutrition || !weekNutrition.totals) {
    host.hidden = true;
    return host;
  }
  host.hidden = false;
  const totals = weekNutrition.totals;
  const bar = make("div", "nutri-week-bar");
  bar.setAttribute("role", "region");
  bar.setAttribute("aria-label", "Weekly budget and macro summary");
  bar.appendChild(make("strong", "nutri-week-title", "This week"));
  const stats = make("div", "nutri-week-stats");
  stats.appendChild(badge("budget", `$${fmt(totals.cost_usd, 2)}`, "cost"));
  stats.appendChild(badge("kcal/day", fmt(weekNutrition.daily_average ? weekNutrition.daily_average.calories : 0), "calories"));
  stats.appendChild(badge("protein/day", `${fmt(weekNutrition.daily_average ? weekNutrition.daily_average.protein_g : 0, 1)} g`, "protein"));
  stats.appendChild(badge("meals", fmt(weekNutrition.meals_count), "meals"));
  bar.appendChild(stats);
  if (weekNutrition.coverage_pct != null) {
    bar.appendChild(make("span", "nutri-note", `${weekNutrition.coverage_pct}% ingredient coverage`));
  }
  host.appendChild(bar);
  return host;
}

async function responseError(response, fallback) {
  try {
    const data = await response.json();
    if (data && data.error && data.error.message) return data.error.message;
  } catch (error) { /* non-JSON error */ }
  return fallback;
}

async function savePriceOverride(apiBase, payload, onSave, onDelete) {
  if (payload.remove) {
    if (typeof onDelete === "function") return onDelete(payload);
    if (typeof onSave === "function") return onSave(payload);
    const response = await fetch(`${apiBase}/nutrition/prices`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remove: true, ingredient: payload.ingredient }),
    });
    if (!response.ok) throw new Error(await responseError(response, "Could not remove the price."));
    return response.json();
  }
  if (typeof onSave === "function") return onSave(payload);
  const response = await fetch(`${apiBase}/nutrition/prices`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(await responseError(response, "Could not save the price."));
  return response.json();
}

export function renderPriceOverrides(container, overrides, onSave, options = {}) {
  const host = resolveElement(container);
  if (!host) return null;
  const apiBase = options.apiBase || "/api";
  const onDelete = options.onDelete;
  clear(host);

  const list = Array.isArray(overrides)
    ? overrides
    : Object.entries(overrides || {}).map(([ingredient, value]) => ({ ingredient, ...value }));
  const form = make("form", "price-override-form");
  const nameLabel = make("label", null, "Ingredient");
  const nameInput = make("input");
  nameInput.name = "ingredient";
  nameInput.type = "text";
  nameInput.placeholder = "chicken breast";
  nameInput.required = true;
  nameLabel.appendChild(nameInput);
  const priceLabel = make("label", null, "Price ($)");
  const priceInput = make("input");
  priceInput.name = "usd_per_unit";
  priceInput.type = "number";
  priceInput.min = "0";
  priceInput.step = "0.01";
  priceInput.placeholder = "0.95";
  priceInput.required = true;
  priceLabel.appendChild(priceInput);
  const unitLabel = make("label", null, "Per unit");
  const unitSelect = make("select");
  unitSelect.name = "unit";
  for (const unit of ["100g", "each", "cup", "tbsp", "tsp", "g", "ml", "bunch", "clove", "slice", "can", "head"]) {
    const option = make("option", null, unit);
    option.value = unit;
    unitSelect.appendChild(option);
  }
  unitLabel.appendChild(unitSelect);
  const submit = make("button", "primary", "Save price");
  submit.type = "submit";
  form.append(nameLabel, priceLabel, unitLabel, submit);

  const status = make("p", "note price-override-status");
  status.setAttribute("role", "status");

  const table = make("ul", "price-override-list");
  if (!list.length) {
    table.appendChild(make("li", "note", "No local price overrides yet. Baseline estimates are used."));
  }
  for (const entry of list) {
    const item = make("li", "price-override-item");
    const text = entry.unit
      ? `${entry.ingredient}: $${fmt(entry.usd_per_unit, 2)} / ${entry.unit}`
      : `${entry.ingredient}: $${fmt(entry.usd_per_unit, 2)}`;
    item.appendChild(make("span", "price-override-text", text));
    const remove = make("button", "price-override-remove", "Remove");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      try {
        await savePriceOverride(apiBase, { ingredient: entry.ingredient, remove: true }, undefined, onDelete);
        entry.remove = true;
        if (typeof options.onChange === "function") options.onChange(entry.ingredient, null);
        item.remove();
        status.textContent = `Removed ${entry.ingredient}.`;
      } catch (error) {
        status.textContent = error && error.message ? error.message : "Could not remove the price.";
      }
    });
    item.appendChild(remove);
    table.appendChild(item);
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const ingredient = nameInput.value.trim();
    const price = Number(priceInput.value);
    const unit = unitSelect.value;
    if (!ingredient || !Number.isFinite(price) || price <= 0) {
      status.textContent = "Enter an ingredient and a price above zero.";
      return;
    }
    submit.disabled = true;
    try {
      const payload = { ingredient, usd_per_unit: price, unit };
      const saved = await savePriceOverride(apiBase, payload, onSave, onDelete);
      status.textContent = `Saved ${ingredient}.`;
      if (typeof options.onChange === "function") options.onChange(ingredient, saved || payload);
      nameInput.value = "";
      priceInput.value = "";
    } catch (error) {
      status.textContent = error && error.message ? error.message : "Could not save the price.";
    } finally {
      submit.disabled = false;
    }
  });

  host.append(form, status, table);
  return host;
}

export function initNutritionUi(options = {}) {
  const apiBase = options.apiBase || "/api";
  const root = options.root || (typeof document !== "undefined" ? document : null);
  if (!root) return { apiBase };
  const recipeHost = root.querySelector("[data-recipe-nutrition]");
  const weekHost = root.querySelector("[data-week-nutrition]");
  return {
    apiBase,
    recipeHost,
    weekHost,
    renderRecipe(container, nutrition) {
      return renderRecipeNutrition(container || recipeHost, nutrition);
    },
    renderWeek(container, weekNutrition) {
      return renderWeekNutritionBar(container || weekHost, weekNutrition);
    },
    renderPrices(container, overrides, onSave, extra = {}) {
      return renderPriceOverrides(container, overrides, onSave, { apiBase, ...extra });
    },
  };
}
