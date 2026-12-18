/* Fetch helper and HTML escaping shared by every screen. */

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

export async function api(path, body, extra) {
  const options = body === undefined
    ? { method: "GET" }
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  if (extra) Object.assign(options, extra);
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw data.error || { message: "Request failed." };
  return data;
}

const DETAIL_SIZE = {
  "photos/aglio.jpg": [1200, 1084],
  "photos/braise.jpg": [903, 903],
  "photos/chana.jpg": [1200, 900],
  "photos/egg.jpg": [1200, 745],
  "photos/lentils.jpg": [800, 600],
  "photos/omelette.jpg": [1200, 1134],
  "photos/rice.jpg": [1200, 1142],
  "photos/salad.jpg": [1200, 798],
  "photos/shakshuka.jpg": [1200, 900],
  "photos/soup.jpg": [1200, 961],
  "photos/spanakopita.jpg": [1200, 900],
  "photos/yogurt.jpg": [1200, 1008],
};

const THUMB_SIZE = {
  "photos/aglio.jpg": [600, 542],
  "photos/braise.jpg": [600, 600],
  "photos/chana.jpg": [600, 450],
  "photos/egg.jpg": [600, 372],
  "photos/lentils.jpg": [600, 450],
  "photos/omelette.jpg": [600, 567],
  "photos/rice.jpg": [600, 571],
  "photos/salad.jpg": [600, 399],
  "photos/shakshuka.jpg": [600, 450],
  "photos/soup.jpg": [600, 481],
  "photos/spanakopita.jpg": [600, 450],
  "photos/yogurt.jpg": [600, 504],
};

export function photoPicture(src, alt, kind = "detail") {
  const stem = String(src ?? "").replace(/\.[^.]+$/, "");
  const webp = kind === "thumb" ? `${stem}-thumb.webp` : `${stem}.webp`;
  const jpeg = kind === "thumb" ? `${stem}-thumb.jpg` : src;
  const box = (kind === "thumb" ? THUMB_SIZE : DETAIL_SIZE)[src] || (kind === "thumb" ? [600, 450] : [1200, 900]);
  const [width, height] = box;
  return `<picture><source type="image/webp" srcset="${esc(webp)}"><img src="${esc(jpeg)}" alt="${esc(alt)}" width="${width}" height="${height}" loading="lazy"></picture>`;
}
