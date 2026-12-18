/* Recipe image controls: per-recipe generate/fetch/upload and the batch backfill panel.
   Pure DOM, no dependencies. The orchestrator calls initMediaUi() and
   recipeMediaControls(id, container, onUpdated) from recipe views. */

const POLL_MS = 1500;
const POLL_KEY = "chow-media-poll";

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function bust(url) {
  const raw = String(url ?? "").trim();
  if (!raw) return "";
  const sep = raw.includes("?") ? "&" : "?";
  return `${raw}${sep}v=${Date.now()}`;
}

async function requestJson(path, options) {
  const response = await fetch(path, options);
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    throw { code: "bad_response", message: "The server returned an unexpected response." };
  }
  if (!response.ok) throw (data && data.error) || { message: "Request failed." };
  return data;
}

function postJson(path, body) {
  return requestJson(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
}

/* Single-recipe popover: Generate (ComfyUI), Fetch (open license), Upload. */
export function recipeMediaControls(recipeId, container, onUpdated) {
  if (!container || !recipeId) return null;
  const id = encodeURIComponent(String(recipeId));
  const wrap = document.createElement("div");
  wrap.className = "media-controls no-print";
  wrap.dataset.mediaFor = String(recipeId);
  wrap.innerHTML = `
    <div class="media-buttons">
      <button type="button" class="media-generate" title="Render with local ComfyUI">Generate Photo</button>
      <button type="button" class="media-fetch" title="Fetch an open-license photo">Fetch Photo</button>
      <label class="button file-button media-upload">Upload Photo
        <input type="file" accept="image/jpeg,image/png,image/webp" hidden>
      </label>
    </div>
    <p class="note media-status" role="status"></p>
  `;
  const status = wrap.querySelector(".media-status");
  const buttons = [wrap.querySelector(".media-generate"), wrap.querySelector(".media-fetch")];
  const fileInput = wrap.querySelector("input[type=file]");
  const setBusy = (busy, label) => {
    buttons.forEach((btn) => { btn.disabled = busy; });
    if (label) status.textContent = label;
  };
  const finish = (payload, label) => {
    const photo = payload && (payload.photo || (payload.recipe && payload.recipe.photo));
    if (photo) {
      const full = bust(photo);
      container.querySelectorAll("img[data-recipe-photo], .detail-photo img, .recipe img").forEach((img) => {
        img.src = full;
      });
    }
    let shown = label;
    if (payload && payload.fallback_from === "comfyui") {
      shown = "ComfyUI could not make a photo. Fetched an open-license photo instead.";
    }
    if (payload && payload.credit) status.textContent = `${shown} ${payload.credit}`;
    else status.textContent = shown;
    if (typeof onUpdated === "function") onUpdated(payload);
  };
  const run = async (kind) => {
    setBusy(true, kind === "generate" ? "Generating with local ComfyUI…" : "Fetching an open-license photo…");
    try {
      const payload = await postJson(`/api/recipes/${id}/photo/${kind}`, {});
      finish(payload, kind === "generate" ? "Photo generated." : "Photo fetched.");
    } catch (error) {
      status.textContent = error.message || "That photo could not be made.";
    } finally {
      setBusy(false);
    }
  };
  wrap.querySelector(".media-generate").addEventListener("click", () => run("generate"));
  wrap.querySelector(".media-fetch").addEventListener("click", () => run("fetch"));
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files && fileInput.files[0];
    fileInput.value = "";
    if (!file) return;
    setBusy(true, "Uploading…");
    try {
      const payload = await requestJson(`/api/recipes/${id}/photo`, {
        method: "POST",
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body: await file.arrayBuffer(),
      });
      finish(payload, "Photo uploaded.");
    } catch (error) {
      status.textContent = error.message || "That photo was not stored.";
    } finally {
      setBusy(false);
    }
  });
  container.append(wrap);
  return wrap;
}

/* Settings/Library panel: fill all missing photos with live progress. */
export function renderMediaPanel(container) {
  if (!container) return null;
  const root = document.createElement("section");
  root.className = "media-panel card no-print";
  root.innerHTML = `
    <p class="kicker">Recipe photos</p>
    <h2>Fill missing recipe photos</h2>
    <p class="note media-missing" role="status">Checking recipe library…</p>
    <div class="media-fields">
      <label>Provider
        <select class="media-provider">
          <option value="auto">Auto (ComfyUI, then open license)</option>
          <option value="comfyui">Local ComfyUI</option>
          <option value="open">Open License</option>
        </select>
      </label>
      <label>ComfyUI URL
        <input class="media-comfy-url" type="url" placeholder="http://127.0.0.1:8188" autocomplete="off">
      </label>
      <label>Checkpoint (optional)
        <input class="media-checkpoint" type="text" placeholder="first installed checkpoint" autocomplete="off">
      </label>
    </div>
    <div class="media-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
      <div class="media-progress-bar" style="width:0%"></div>
    </div>
    <p class="note media-progress-text" role="status"></p>
    <div class="mast-actions">
      <button type="button" class="primary media-start">Fill All Missing Recipe Photos</button>
      <button type="button" class="media-cancel" disabled>Cancel</button>
    </div>
  `;
  const missingEl = root.querySelector(".media-missing");
  const providerEl = root.querySelector(".media-provider");
  const urlEl = root.querySelector(".media-comfy-url");
  const checkpointEl = root.querySelector(".media-checkpoint");
  const bar = root.querySelector(".media-progress-bar");
  const progressEl = root.querySelector(".media-progress");
  const textEl = root.querySelector(".media-progress-text");
  const startBtn = root.querySelector(".media-start");
  const cancelBtn = root.querySelector(".media-cancel");
  let timer = null;
  let settings = null;

  const paintStatus = (status) => {
    if (!status) return;
    const total = Number(status.total) || 0;
    const done = (Number(status.completed) || 0) + (Number(status.failed) || 0) + (Number(status.skipped) || 0);
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
    bar.style.width = `${pct}%`;
    progressEl.setAttribute("aria-valuenow", String(pct));
    const parts = [];
    if (status.running) parts.push(`Working on ${status.current_recipe || "…"}`);
    else if (total && done >= total) parts.push("Backfill finished.");
    if (status.provider) parts.push(`Provider: ${status.provider}`);
    if (total) parts.push(`${done} of ${total}`);
    if (status.failed) parts.push(`${status.failed} failed`);
    if (status.cancel_requested && status.running) parts.push("Cancelling…");
    textEl.textContent = parts.join(" · ");
    startBtn.disabled = Boolean(status.running);
    cancelBtn.disabled = !status.running;
  };

  const stopPolling = () => {
    if (timer) window.clearInterval(timer);
    timer = null;
    try { window.sessionStorage.removeItem(POLL_KEY); } catch (error) { /* private mode */ }
  };

  const poll = async () => {
    try {
      const status = await requestJson("/api/media/status");
      paintStatus(status);
      if (!status.running) stopPolling();
    } catch (error) {
      textEl.textContent = error.message || "Status is not available.";
    }
  };

  const beginPolling = () => {
    if (timer) return;
    try { window.sessionStorage.setItem(POLL_KEY, "1"); } catch (error) { /* ignore */ }
    timer = window.setInterval(poll, POLL_MS);
    poll();
  };

  const refreshMissing = async () => {
    try {
      const data = await requestJson("/api/media/status");
      settings = data;
      const missing = data.missing != null ? Number(data.missing) : null;
      missingEl.textContent = missing == null
        ? "Photo status is available."
        : missing === 0
          ? "Every recipe already has a photo."
          : `${missing} recipe${missing === 1 ? "" : "s"} still need a photo.`;
      if (data.comfy_url) urlEl.value = data.comfy_url;
      if (data.checkpoint) checkpointEl.value = data.checkpoint;
      paintStatus(data);
      if (data.running) beginPolling();
    } catch (error) {
      missingEl.textContent = "Could not read photo status.";
    }
  };

  startBtn.addEventListener("click", async () => {
    startBtn.disabled = true;
    try {
      const body = {
        provider: providerEl.value,
        comfy_url: urlEl.value.trim(),
        checkpoint: checkpointEl.value.trim(),
      };
      const data = await postJson("/api/media/backfill", body);
      paintStatus(data.status || data);
      beginPolling();
    } catch (error) {
      textEl.textContent = error.message || "The backfill could not start.";
      startBtn.disabled = false;
    }
  });
  cancelBtn.addEventListener("click", async () => {
    try {
      const data = await postJson("/api/media/cancel", {});
      paintStatus(data.status || data);
    } catch (error) {
      textEl.textContent = error.message || "The backfill could not be cancelled.";
    }
  });

  container.append(root);
  refreshMissing();
  return root;
}

let initialized = false;

export function initMediaUi() {
  if (initialized) return;
  initialized = true;
  const host = document.querySelector("[data-media-panel], #media-panel");
  if (host) renderMediaPanel(host);
  if (window.navigator && window.navigator.onLine) {
    try {
      if (window.sessionStorage.getItem(POLL_KEY) === "1") {
        const hostEl = document.querySelector("[data-media-panel], #media-panel");
        if (hostEl && !hostEl.querySelector(".media-panel")) renderMediaPanel(hostEl);
      }
    } catch (error) { /* ignore */ }
  }
}

export { bust as mediaBust };
