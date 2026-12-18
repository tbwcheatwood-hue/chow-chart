import { $, esc, photoPicture } from "./api.js";
import { ctx } from "./store.js";

export function renderPantry() {
  const photo = ctx.state.atmosphere;
  $("#pantry-photo").innerHTML = `
    ${photoPicture(photo.photo, photo.alt, "detail")}
    <figcaption class="credit">${esc(photo.credit)}</figcaption>`;
  const query = ($("#pantry-search").value || "").trim().toLowerCase();
  const root = $("#pantry-groups");
  const names = { fridge: "Fridge", freezer: "Freezer", cupboard: "Cupboard" };
  root.innerHTML = ["fridge", "freezer", "cupboard"].map((place) => {
    const lots = ctx.state.pantry[place].filter((lot) => {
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
            <input name="quantity" inputmode="decimal" value="${esc(lot.quantity ?? "")}" ${lot.certainty === "unknown" ? "disabled" : ""}>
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
  if (!ctx.state.pantry.fridge.length && !ctx.state.pantry.freezer.length && !ctx.state.pantry.cupboard.length) {
    root.innerHTML = `<p class="empty">The cupboard is a blank page. Add one thing you actually have.</p>`;
  }
}
