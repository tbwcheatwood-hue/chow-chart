import { $, esc } from "./api.js";
import { ctx } from "./store.js";

let selectedStore = "";

function orderedAisles(shop) {
  const aisles = shop.aisles || [];
  const order = Array.isArray(shop.aisle_order) ? shop.aisle_order : null;
  if (!order || !order.length) return aisles;
  const byName = new Map(aisles.map((aisle) => [aisle.name, aisle]));
  const used = new Set();
  const ranked = [];
  for (const name of order) {
    const aisle = byName.get(name);
    if (aisle && !used.has(name)) {
      ranked.push(aisle);
      used.add(name);
    }
  }
  for (const aisle of aisles) {
    if (!used.has(aisle.name)) ranked.push(aisle);
  }
  return ranked;
}

function itemVisible(item) {
  if (!selectedStore) return true;
  if (!item.store_id) return true;
  return item.store_id === selectedStore;
}

function renderTools(shop) {
  const host = $("#shop-tools");
  if (!host) return;
  const stores = ctx.state.stores || [];
  if (selectedStore && !stores.some((store) => store.id === selectedStore)) selectedStore = "";
  const staples = ctx.state.staples || { low: [] };
  const low = staples.low || [];
  const allItems = (shop.aisles || []).flatMap((aisle) => aisle.items || []);
  const checked = allItems.filter((item) => item.checked).length;
  const storeOptions = [`<option value="">All stores</option>`, ...stores.map((store) => `<option value="${esc(store.id)}" ${store.id === selectedStore ? "selected" : ""}>${esc(store.name)} (${esc(store.kind)})</option>`)].join("");
  const lowHtml = low.length
    ? `<div class="low-staples card"><p class="kicker">Always stocked</p><ul>${low.map((item) => `<li><strong>${esc(item.name || item.ingredient_id)}</strong> <span class="note">need ${esc(item.min_qty)} ${esc(item.unit)}${item.on_hand_qty != null ? ` · have ${esc(item.on_hand_qty)} ${esc(item.on_hand_unit || item.unit)}` : ""}</span></li>`).join("")}</ul><button type="button" id="add-low-staples">Add low staples to list</button></div>`
    : "";
  host.innerHTML = `
    <div class="shop-toolbar card">
      <label>Store
        <select id="shop-store-filter">${storeOptions}</select>
      </label>
      <button type="button" id="shop-checkout" class="primary" ${checked ? "" : "disabled"}>Move checked items → Pantry</button>
      <span class="note">${checked} checked</span>
    </div>
    ${lowHtml}`;
  const select = $("#shop-store-filter");
  if (select) select.addEventListener("change", () => { selectedStore = select.value; renderShop(); });
}

export function renderShop() {
  const shop = ctx.state.shop;
  const root = $("#shop-list");
  if (!root) return;
  renderTools(shop);
  const visibleAisles = orderedAisles(shop)
    .map((aisle) => ({ ...aisle, items: aisle.items.filter(itemVisible) }))
    .filter((aisle) => aisle.items.length);
  const anyVisible = visibleAisles.some((aisle) => aisle.items.length);
  if (shop.empty && !selectedStore) {
    root.innerHTML = `<p class="empty">No gaps in this week's plan, and no notes of your own.</p>`;
    return;
  }
  if (!anyVisible && !(shop.unresolved || []).length) {
    root.innerHTML = `<p class="empty">Nothing on the list for this store. Switch to all stores or add a note below.</p>`;
    return;
  }
  const unresolved = (shop.unresolved || []).map((item) => `<li><strong>${esc(item.title)}</strong> — ${esc(item.summary)}</li>`).join("");
  const aisles = visibleAisles.map((aisle) => `
    <section class="shop-aisle">
      <h2>${esc(aisle.name)}</h2>
      ${aisle.items.map((item) => `
        <article class="shop-item">
          <label class="shop-check"><input type="checkbox" data-check-item="${esc(item.id)}" ${item.checked ? "checked" : ""} aria-label="Check off ${esc(item.label)}"></label>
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
                <label>Received <input name="quantity" inputmode="decimal" value="${esc(item.amount_needed ?? "")}" required></label>
                <span>${esc(item.unit || "")}</span>
                <button type="submit">Put groceries away</button>
              </form>` : ""}
          </div>
        </article>`).join("")}
    </section>`).join("");
  root.innerHTML = `${unresolved ? `<section><h2>Not on the list</h2><ul>${unresolved}</ul><p class="note">These are unknown amounts, unmatched words, or units that do not convert. They are not guessed into a purchase.</p></section>` : ""}${aisles}`;
}
