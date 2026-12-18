/* Cache the chart shell. The kitchen record stays on GET /api/state. */

const CACHE = "chow-chart-shell-v6";
const SHELL = [
  "/",
  "/index.html",
  "/styles.css",
  "/print.css",
  "/favicon.svg",
  "/manifest.json",
  "/js/api.js",
  "/js/main.js",
  "/js/offline.js",
  "/js/pantry.js",
  "/js/recipe_art.js",
  "/js/recipes.js",
  "/js/shop.js",
  "/js/store.js",
  "/js/today.js",
  "/js/week.js",
  "/js/media_ui.js",
  "/js/cook_mode.js",
  "/js/sync.js",
  "/js/nutrition_ui.js",
  "/js/ai_souschef.js",
  "/js/phone_qr.js",
  "/fonts/fraunces-500.woff2",
  "/fonts/fraunces-600.woff2",
  "/fonts/source-sans-3-400.woff2",
  "/fonts/source-sans-3-600.woff2",
  "/icons/icon.svg",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

function isShellAsset(url) {
  if (url.pathname === "/sw.js") return false;
  if (url.pathname.startsWith("/api/")) return false;
  return /\.(?:html|css|js|woff2|png|jpe?g|gif|webp|avif|svg|ico)$/i.test(url.pathname);
}

// Routes that must always hit the network and never be stored in Cache Storage.
function bypassesCache(url) {
  if (url.searchParams.has("pair")) return true;
  if (url.pathname.startsWith("/api/")) return true;
  return false;
}

async function cacheFirst(request) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response && response.status === 200 && response.type === "basic") {
    await cache.put(request, response.clone());
  }
  return response;
}

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const response = await fetch(request);
    if (response && response.status === 200 && response.type === "basic") {
      await cache.put(request, response.clone());
    }
    return response;
  } catch (error) {
    const cached = await cache.match(request) || (request.mode === "navigate" ? await cache.match("/") : null);
    if (cached) return cached;
    throw error;
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname === "/api/state") {
    event.respondWith(networkFirst(request));
    return;
  }
  // SSE, phone QR payloads, media backfill/status, local AI, pairing exchanges,
  // and all other API routes bypass Cache Storage completely.
  if (bypassesCache(url)) return;
  if (request.mode === "navigate") {
    event.respondWith(networkFirst(request));
    return;
  }
  // Shell assets and /media/recipes/* are cached after a successful 200 response.
  if (isShellAsset(url)) {
    event.respondWith(cacheFirst(request));
  }
});
