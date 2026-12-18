/* Optional local AI sous-chef UI. Hidden completely when no local model is online. */
import { api } from "./api.js";

const state = { status: null, probe: null, initialized: false };

export function getAiStatus() {
  return state.status;
}

export async function refreshAiStatus() {
  try {
    const status = await api("/api/ai/status");
    state.status = status && typeof status === "object" ? status : { available: false };
  } catch (error) {
    state.status = { available: false };
  }
  return state.status;
}

export async function initAiSouschef() {
  if (state.initialized && state.status !== null) return state.status;
  if (!state.probe) {
    state.initialized = true;
    state.probe = refreshAiStatus().finally(() => {
      state.probe = null;
    });
  }
  return state.probe;
}

function isAvailable() {
  return Boolean(state.status && state.status.available);
}

function clearHook(container) {
  if (!container) return;
  for (const node of container.querySelectorAll('[data-ai-hook="souschef"]')) {
    node.remove();
  }
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = String(text);
  return node;
}

function hook(container, className) {
  const box = make("div", `ai-souschef ${className || ""}`.trim());
  box.dataset.aiHook = "souschef";
  container.appendChild(box);
  return box;
}

async function ensureStatus() {
  if (state.status === null) await initAiSouschef();
  return isAvailable();
}

/* One button per missing ingredient. Renders inline substitution results. */
export async function renderSubstitutionButtons(container, recipeId, missingIngredients = []) {
  if (!container) return null;
  clearHook(container);
  if (!(await ensureStatus())) return null;
  const names = (Array.isArray(missingIngredients) ? missingIngredients : [])
    .map((item) => (typeof item === "string" ? item : item && (item.name || item.raw_text || item.ingredient)))
    .map((name) => String(name || "").trim())
    .filter(Boolean);
  if (!names.length) return null;
  const box = hook(container, "ai-substitutions");
  box.appendChild(make("p", "ai-label", "Local AI swaps"));
  const row = make("div", "ai-actions");
  box.appendChild(row);
  const result = make("div", "ai-result");
  result.hidden = true;
  box.appendChild(result);
  for (const name of names) {
    const button = make("button", "ai-button", `Substitute ${name}`);
    button.type = "button";
    button.addEventListener("click", async () => {
      button.disabled = true;
      result.hidden = false;
      result.textContent = "Asking the local model…";
      try {
        const data = await api("/api/ai/substitute", { recipe_id: recipeId, missing_ingredient: name });
        if (!data || data.available === false) {
          result.textContent = "The local AI server is not available.";
          return;
        }
        result.replaceChildren();
        const list = make("ul", "ai-swap-list");
        const swaps = Array.isArray(data.substitutions) ? data.substitutions : [];
        for (const swap of swaps) {
          const item = make("li", "ai-swap");
          item.appendChild(make("strong", "", swap.ingredient || "Swap"));
          if (swap.ratio) item.appendChild(make("span", "ai-ratio", ` · ${swap.ratio}`));
          if (swap.notes) item.appendChild(make("p", "ai-notes", swap.notes));
          list.appendChild(item);
        }
        result.appendChild(list);
      } catch (error) {
        result.textContent = (error && error.message) || "The local model could not answer.";
      } finally {
        button.disabled = false;
      }
    });
    row.appendChild(button);
  }
  return box;
}

/* Expiring-pantry remix trigger. Calls onRecipeReady with a validated recipe. */
export async function renderRemixTrigger(container, expiringItems = [], onRecipeReady) {
  if (!container) return null;
  clearHook(container);
  if (!(await ensureStatus())) return null;
  const items = (Array.isArray(expiringItems) ? expiringItems : [])
    .map((item) => (typeof item === "string" ? item : item && (item.name || item.ingredient || item.label)))
    .map((name) => String(name || "").trim())
    .filter(Boolean);
  const box = hook(container, "ai-remix");
  const button = make("button", "ai-button primary", "Remix expiring items");
  button.type = "button";
  const result = make("p", "ai-result");
  box.appendChild(button);
  box.appendChild(result);
  button.addEventListener("click", async () => {
    button.disabled = true;
    result.textContent = "Building a recipe from what is on hand…";
    try {
      const data = await api("/api/ai/remix", { pantry_items: items });
      if (!data || data.available === false || !data.recipe) {
        result.textContent = "The local AI server is not available.";
        return;
      }
      result.textContent = `Ready: ${data.recipe.title}`;
      if (typeof onRecipeReady === "function") onRecipeReady(data.recipe);
    } catch (error) {
      result.textContent = (error && error.message) || "The local model could not answer.";
    } finally {
      button.disabled = false;
    }
  });
  return box;
}

/* Importer cleanup button. Calls applyCallback with a clean recipe shape. */
export async function renderCleanupButton(textarea, applyCallback) {
  if (!textarea || !textarea.parentNode) return null;
  const host = textarea.parentNode;
  clearHook(host);
  if (!(await ensureStatus())) return null;
  const box = hook(host, "ai-cleanup");
  const button = make("button", "ai-button", "Clean Up with Local AI");
  button.type = "button";
  const result = make("p", "ai-result");
  box.appendChild(button);
  box.appendChild(result);
  button.addEventListener("click", async () => {
    const text = String(textarea.value || "").trim();
    if (!text) {
      result.textContent = "Paste a recipe first.";
      return;
    }
    button.disabled = true;
    result.textContent = "Cleaning up with the local model…";
    try {
      const data = await api("/api/ai/cleanup", { text });
      if (!data || data.available === false || !data.recipe) {
        result.textContent = "The local AI server is not available.";
        return;
      }
      result.textContent = `Cleaned: ${data.recipe.title}`;
      if (typeof applyCallback === "function") applyCallback(data.recipe);
    } catch (error) {
      result.textContent = (error && error.message) || "The local model could not answer.";
    } finally {
      button.disabled = false;
    }
  });
  return box;
}
