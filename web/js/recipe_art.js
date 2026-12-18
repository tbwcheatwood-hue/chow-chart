/* Inline stand-in art when a recipe has no photo. No image request. */

import { esc } from "./api.js";

const MEAL_LABEL = {
  breakfast: "Breakfast",
  lunch: "Lunch",
  dinner: "Dinner",
  side: "Side",
  snack: "Snack",
  sauce: "Sauce",
};

function toneFor(recipe) {
  const meal = String(recipe.meal_type || "").toLowerCase();
  if (meal === "breakfast" || meal === "snack") return "citrus";
  if (meal === "dinner" || meal === "sauce") return "lavender";
  if (meal === "side") return "oat";
  if (meal === "lunch") return "olive";
  const key = String(recipe.cuisine || recipe.title || "recipe");
  const tones = ["olive", "citrus", "lavender", "oat"];
  let index = 0;
  for (const char of key) index = (index + char.charCodeAt(0)) % tones.length;
  return tones[index];
}

function icon(meal) {
  const common = `fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"`;
  if (meal === "breakfast") {
    return `<circle cx="32" cy="32" r="8" ${common}/><path d="M32 14v6M32 44v6M14 32h6M44 32h6M19 19l4 4M41 41l4 4M41 19l-4 4M23 41l-4 4" ${common}/>`;
  }
  if (meal === "lunch") {
    return `<path d="M16 30h32c-2 10-8 16-16 16s-14-6-16-16z" ${common}/><path d="M20 30c2-8 6-12 12-12s10 4 12 12" ${common}/>`;
  }
  if (meal === "dinner") {
    return `<circle cx="32" cy="34" r="12" ${common}/><path d="M18 18v10M46 16v14M46 16c3 1 4 4 3 7" ${common}/>`;
  }
  if (meal === "side") {
    return `<path d="M32 48c-8-10-14-16-14-24a8 8 0 0 1 14-5 8 8 0 0 1 14 5c0 8-6 14-14 24z" ${common}/>`;
  }
  if (meal === "snack") {
    return `<path d="M32 18c6 0 12 6 12 14 0 10-6 18-12 18s-12-8-12-18 6-14 12-14z" ${common}/><path d="M32 18c2-6 8-8 10-8" ${common}/>`;
  }
  return `<path d="M20 28h24l-2 16H22z" ${common}/><path d="M24 28c0-8 16-8 16 0M28 20v-4M36 20v-4" ${common}/>`;
}

export function recipeArt(recipe) {
  const meal = String(recipe.meal_type || "").toLowerCase();
  const cuisine = String(recipe.cuisine || "").trim();
  const label = cuisine || MEAL_LABEL[meal] || "Recipe";
  const tone = toneFor(recipe);
  return `<div class="recipe-art tone-${tone}" role="img" aria-label="${esc(label)}"><svg viewBox="0 0 64 64" aria-hidden="true">${icon(meal)}</svg><span class="recipe-art-label">${esc(label)}</span></div>`;
}
