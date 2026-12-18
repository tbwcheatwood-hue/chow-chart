/* Inline illustrated stand-in art when a recipe has no photo. No image request. */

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

function foodIcon(meal) {
  const leaf = `fill="currentColor" opacity="0.5"`;
  const stroke = `fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"`;
  const herbs = `<path d="M18 24c4-7 11-9 16-8-3 6-8 9-16 8z" ${leaf}/><path d="M78 30c-3-7-10-10-15-9 2 6 7 10 15 9z" ${leaf}/><path d="M24 84c7 2 12 0 16-4-6-4-11-3-16 4z" ${leaf}/><circle cx="82" cy="86" r="4" ${leaf}/><circle cx="88" cy="78" r="2.5" ${leaf}/>`;
  const icons = {
    breakfast: `<circle cx="48" cy="48" r="15" ${stroke}/><path d="M48 25v6M48 65v6M25 48h6M65 48h6M32 32l4 4M60 60l4 4M64 32l-4 4M36 60l-4 4" ${stroke}/>`,
    lunch: `<path d="M30 44h36c-2 12-8 20-18 20s-16-8-18-20z" ${stroke}/><path d="M34 44c3-9 8-13 14-13s11 4 14 13" ${stroke}/><path d="M40 58c4 3 12 3 16 0" ${stroke}/>`,
    dinner: `<circle cx="48" cy="52" r="15" ${stroke}/><path d="M28 27v12M68 24v15M68 24c4 1 5 5 4 8" ${stroke}/><path d="M40 52c4-5 12-5 16 0" ${stroke}/>`,
    side: `<path d="M48 70c-9-11-16-19-16-28a9 9 0 0 1 16-6 9 9 0 0 1 16 6c0 9-7 17-16 28z" ${stroke}/><path d="M48 38v28" ${stroke}/>`,
    snack: `<path d="M48 30c7 0 13 7 13 16 0 11-6 20-13 20s-13-9-13-20c0-9 6-16 13-16z" ${stroke}/><path d="M48 30c2-7 8-9 11-9" ${stroke}/>`,
    sauce: `<path d="M32 38h32l-3 22H35z" ${stroke}/><path d="M37 38c0-9 22-9 22 0M43 28v-5M53 28v-5" ${stroke}/>`,
  };
  return herbs + (icons[meal] || icons.dinner);
}

export function recipeArt(recipe) {
  const meal = String(recipe.meal_type || "").toLowerCase();
  const cuisine = String(recipe.cuisine || "").trim();
  const label = cuisine || MEAL_LABEL[meal] || "Recipe";
  const tone = toneFor(recipe);
  return `<div class="recipe-art tone-${tone}" role="img" aria-label="${esc(recipe.title || label)}"><svg viewBox="0 0 100 100" aria-hidden="true">${foodIcon(meal)}</svg><span class="recipe-art-label">${esc(label)}</span></div>`;
}

