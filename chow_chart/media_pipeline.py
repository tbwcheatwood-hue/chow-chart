"""Resumable recipe image pipeline.

Providers:
  comfyui  Local ComfyUI server (http://127.0.0.1:8188 by default)
  open     Open-license fetcher (Wikimedia Commons, Openverse, TheMealDB)
  auto     ComfyUI when reachable, otherwise open

Generated or fetched images are center-cropped to 4:3, stripped of EXIF/GPS,
and written as two WebP files into <home>/media/recipes/:
  <slug>-full.webp   (1200 wide)
  <slug>-thumb.webp  (600 wide)

The pipeline only writes files and updates the recipes table. It never
touches user uploads or bundled web/photos/ files.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .services.common import HearthError

DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
DEFAULT_HOME = Path.home() / ".local" / "share" / "chow-chart"
THUMB_WIDTH = 600
FULL_WIDTH = 1200
ASPECT = 4 / 3
MIN_DIMENSION = 600
USER_AGENT = "CHOW-Chart/1.0 (local kitchen media pipeline)"
RATE_DELAY = 0.5
POLL_INTERVAL = 1.0
POLL_TIMEOUT = 300.0
HEALTH_TIMEOUT = 1.5
FETCH_TIMEOUT = 10.0
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
READ_CHUNK = 64 * 1024
FETCH_ATTEMPTS = 2

_REJECT_WORDS = (
    "logo",
    "icon",
    "wordmark",
    "emblem",
    "seal of",
    "coat of arms",
    "map of",
    "diagram",
    "portrait of",
    "poster",
    "banner",
    "screenshot",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _web_root() -> Path:
    checkout = Path(__file__).resolve().parents[1] / "web"
    if (checkout / "index.html").is_file():
        return checkout
    installed = Path(sys.prefix) / "share" / "chow-chart" / "web"
    if (installed / "index.html").is_file():
        return installed
    return checkout


def _slugify(value: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", str(value or "").strip().lower()).strip("-")
    return re.sub(r"-{2,}", "-", text)[:96] or "recipe"


# ---------------------------------------------------------------------------
# HTTP helpers (injectable opener for tests)
# ---------------------------------------------------------------------------

def _response_status(response) -> int | None:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(response, "getcode", None)
    if callable(getcode):
        try:
            code = getcode()
        except Exception:  # noqa: BLE001 - a fake response may not expose a code
            return None
        return code if isinstance(code, int) else None
    return None


def _read_limited(response, max_bytes: int | None) -> bytes:
    if max_bytes is None:
        return response.read()
    headers = getattr(response, "headers", None)
    declared = None
    if headers is not None:
        try:
            raw_length = headers.get("Content-Length")
            if raw_length is not None:
                declared = int(raw_length)
        except (TypeError, ValueError, AttributeError):
            declared = None
    if declared is not None and declared > max_bytes:
        raise HearthError("media_too_large", "The remote response was larger than the allowed limit.")
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = response.read(READ_CHUNK)
            if not chunk:
                break
            if not isinstance(chunk, (bytes, bytearray)):
                chunk = bytes(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise HearthError("media_too_large", "The remote response was larger than the allowed limit.")
            chunks.append(bytes(chunk))
        return b"".join(chunks)
    except TypeError:
        data = response.read()
        if not isinstance(data, (bytes, bytearray)):
            data = bytes(data)
        if len(data) > max_bytes:
            raise HearthError("media_too_large", "The remote response was larger than the allowed limit.")
        return bytes(data)


def _read_response(response, max_bytes: int | None = None) -> bytes:
    def _consume(ctx):
        status = _response_status(ctx)
        if status is not None and not (200 <= status < 300):
            raise HearthError("media_http", f"The remote server returned HTTP {status}.")
        return _read_limited(ctx, max_bytes)

    if hasattr(response, "__enter__"):
        with response as ctx:
            return _consume(ctx)
    return _consume(response)


def _default_opener(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout)


def http_get(
    url: str,
    *,
    timeout: float = FETCH_TIMEOUT,
    opener=None,
    headers: dict | None = None,
    max_bytes: int | None = MAX_IMAGE_BYTES,
) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    response = (opener or _default_opener)(request, timeout)
    return _read_response(response, max_bytes=max_bytes)


def _parse_json_bytes(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HearthError("media_bad_response", "The remote server returned invalid JSON.") from exc
    if not isinstance(parsed, (dict, list)):
        raise HearthError("media_bad_response", "The remote server returned an unexpected JSON value.")
    return parsed


def http_get_json(url: str, *, timeout: float = FETCH_TIMEOUT, opener=None, max_bytes: int = MAX_JSON_BYTES) -> dict:
    raw = http_get(
        url,
        timeout=timeout,
        opener=opener,
        headers={"Accept": "application/json"},
        max_bytes=max_bytes,
    )
    return _parse_json_bytes(raw)


def http_post_json(
    url: str,
    payload: dict,
    *,
    timeout: float = FETCH_TIMEOUT,
    opener=None,
    max_bytes: int = MAX_JSON_BYTES,
) -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"},
    )
    response = (opener or _default_opener)(request, timeout)
    raw = _read_response(response, max_bytes=max_bytes)
    return _parse_json_bytes(raw)


# ---------------------------------------------------------------------------
# Image processing
# ---------------------------------------------------------------------------

def _pillow():
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover - Pillow is a declared dependency
        raise HearthError("needs_pillow", "Pillow is not installed, so recipe photos cannot be processed.") from exc
    return Image, ImageOps


def _center_crop_43(image, Image):
    width, height = image.size
    target = ASPECT
    ratio = width / height if height else target
    if ratio > target:
        new_width = max(1, int(round(height * target)))
        left = (width - new_width) // 2
        box = (left, 0, left + new_width, height)
    elif ratio < target:
        new_height = max(1, int(round(width / target)))
        top = (height - new_height) // 2
        box = (0, top, width, top + new_height)
    else:
        box = (0, 0, width, height)
    return image.crop(box)


def process_image(data: bytes) -> tuple[bytes, bytes]:
    """Return (full_webp, thumb_webp) for raw image bytes. EXIF/GPS are stripped."""
    if not data:
        raise HearthError("bad_photo", "The image was empty.")
    Image, ImageOps = _pillow()
    try:
        with Image.open(io.BytesIO(data)) as opened:
            opened.load()
            transposed = ImageOps.exif_transpose(opened)
            image = transposed.copy() if transposed is opened else transposed
    except Exception as exc:  # noqa: BLE001 - PIL raises several unrelated errors
        raise HearthError("bad_photo", "That file could not be read as an image.") from exc
    if image.mode in ("RGBA", "LA", "P"):
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    elif image.mode != "RGB":
        image = image.convert("RGB")
    # Fresh copy carries no EXIF, GPS, ICC, or text chunks from the source.
    clean = Image.new("RGB", image.size)
    clean.paste(image)
    cropped = _center_crop_43(clean, Image)
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    full = cropped.resize((FULL_WIDTH, int(round(FULL_WIDTH / ASPECT))), resample)
    thumb = cropped.resize((THUMB_WIDTH, int(round(THUMB_WIDTH / ASPECT))), resample)
    return _encode_webp(full), _encode_webp(thumb)


def _encode_webp(image) -> bytes:
    buf = io.BytesIO()
    try:
        image.save(buf, format="WEBP", quality=82, method=4)
    except OSError as exc:
        raise HearthError("bad_photo", "That image could not be saved as WebP.") from exc
    return buf.getvalue()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes beside the target then promote with os.replace()."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        if tmp.stat().st_size != len(data):
            raise OSError("short write")
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _atomic_write_pair(media_dir: Path, files: list[tuple[str, bytes]]) -> None:
    """Stage every file in the same directory, then promote all with os.replace()."""
    media_dir.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, Path]] = []
    try:
        for name, data in files:
            target = media_dir / name
            fd, tmp_name = tempfile.mkstemp(prefix=f".{name}.", suffix=".tmp", dir=str(media_dir))
            tmp = Path(tmp_name)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            if tmp.stat().st_size != len(data):
                raise OSError("short write")
            staged.append((tmp, target))
        for tmp, target in staged:
            os.replace(tmp, target)
    except BaseException:
        for tmp, _target in staged:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        raise


_verified_cache: dict[tuple[str, int, int], bool] = {}
_verified_lock = threading.Lock()


def _valid_image_file(path: Path) -> bool:
    """True only when the file exists, is non-empty, and decodes as a real image."""
    from .photos import sniff

    try:
        stat = path.stat()
    except OSError:
        return False
    if not path.is_file() or stat.st_size <= 0:
        return False
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _verified_lock:
        cached = _verified_cache.get(key)
    if cached is not None:
        return cached
    valid = False
    try:
        data = path.read_bytes()
        if sniff(data) in {"jpeg", "png", "webp"}:
            Image, _ops = _pillow()
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                valid = image.size[0] > 0 and image.size[1] > 0
    except Exception:  # noqa: BLE001 - corrupt images must not crash the scan
        valid = False
    with _verified_lock:
        if len(_verified_cache) > 4096:
            _verified_cache.clear()
        _verified_cache[key] = valid
    return valid


def _image_size(data: bytes) -> tuple[int, int]:
    Image, _ops = _pillow()
    try:
        with Image.open(io.BytesIO(data)) as image:
            return image.size
    except Exception as exc:  # noqa: BLE001
        raise HearthError("bad_photo", "That image could not be opened.") from exc


# ---------------------------------------------------------------------------
# Recipe access
# ---------------------------------------------------------------------------

def _recipes_table_columns(conn: sqlite3.Connection) -> set[str]:
    try:
        return {row[1] for row in conn.execute("PRAGMA table_info(recipes)")}
    except sqlite3.Error:
        return set()


def _photo_columns(conn: sqlite3.Connection) -> set[str]:
    columns = _recipes_table_columns(conn)
    return {name for name in ("photo", "photo_credit", "photo_alt", "photo_source", "photo_attribution", "photo_license", "photo_updated_at") if name in columns}


def _recipe_ingredients(conn: sqlite3.Connection, recipe_id: str) -> list[str]:
    try:
        rows = conn.execute(
            """SELECT COALESCE(i.name, ri.raw_text) AS name
               FROM recipe_ingredients AS ri
               LEFT JOIN ingredients AS i ON i.id = ri.ingredient_id
               WHERE ri.recipe_id = ?
               ORDER BY ri.sort_index, ri.id""",
            (recipe_id,),
        ).fetchall()
        return [str(row[0]) for row in rows if row[0]]
    except sqlite3.Error:
        return []


def _recipe_from_row(conn: sqlite3.Connection, row) -> dict:
    columns = set(row.keys())
    recipe = {key: row[key] for key in columns}
    recipe["ingredients"] = _recipe_ingredients(conn, recipe.get("id", ""))
    if not recipe.get("slug"):
        recipe["slug"] = _slugify(recipe.get("title") or recipe.get("id") or "recipe")
    steps = recipe.get("steps_json")
    if isinstance(steps, str):
        try:
            recipe["steps"] = json.loads(steps)
        except json.JSONDecodeError:
            recipe["steps"] = [steps]
    return recipe


def _all_recipes(conn: sqlite3.Connection, recipe_id: str | None = None) -> list[dict]:
    columns = _recipes_table_columns(conn)
    if not columns:
        return []
    sql = "SELECT * FROM recipes"
    args: tuple = ()
    if recipe_id:
        sql += " WHERE id = ?"
        args = (recipe_id,)
    sql += " ORDER BY title COLLATE NOCASE, id"
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [_recipe_from_row(conn, row) for row in rows]


def _media_dir(home: Path) -> Path:
    return Path(home) / "media" / "recipes"


def photo_exists_for_recipe(home: Path, recipe: dict, *, web_root: Path | None = None, force: bool = False) -> bool:
    """True when the recipe already points at a real bundled, uploaded, or generated file."""
    photo = str(recipe.get("photo") or "").strip()
    if not photo:
        return False
    home = Path(home)
    web = web_root or _web_root()
    if photo.startswith("/media/recipes/"):
        name = photo.rsplit("/", 1)[-1]
        return _valid_image_file(_media_dir(home) / name)
    if photo.startswith("/api/uploads/") or photo.startswith("uploads/"):
        name = photo.rsplit("/", 1)[-1]
        return _valid_image_file(home / "uploads" / name)
    if photo.startswith("/api/media/recipes/"):
        name = photo.rsplit("/", 1)[-1]
        return _valid_image_file(_media_dir(home) / name)
    if photo.startswith("http://") or photo.startswith("https://"):
        return False
    if force:
        return False
    candidate = (web / photo.lstrip("/")).resolve()
    try:
        candidate.relative_to(web.resolve())
    except ValueError:
        return False
    return _valid_image_file(candidate)


# ---------------------------------------------------------------------------
# Prompts and providers
# ---------------------------------------------------------------------------

def build_photo_prompt(recipe: dict) -> str:
    title = str(recipe.get("title") or "dish").strip()
    cuisine = str(recipe.get("cuisine") or "").strip()
    protein = str(recipe.get("main_protein") or "").strip()
    ingredients = [str(item).strip() for item in (recipe.get("ingredients") or []) if str(item).strip()]
    equipment = recipe.get("equipment")
    if isinstance(equipment, str):
        try:
            equipment = json.loads(equipment)
        except json.JSONDecodeError:
            equipment = [equipment]
    equipment_list = [str(item).replace("_", " ") for item in (equipment or []) if str(item).strip()]
    method = ", ".join(equipment_list) if equipment_list else "home cooking"
    key_ingredients = ", ".join(ingredients[:6]) if ingredients else (protein or "seasonal ingredients")
    parts = [
        f"Editorial food photography of {title.lower()}",
        f"{cuisine} cuisine" if cuisine else "",
        f"made with {key_ingredients}",
        f"cooked by {method}",
        "plated on a warm ceramic dish, natural window light, 45 degree overhead angle, shallow depth of field, rustic linen and wood table, appetizing, fresh herbs, warm inviting tones, high detail, realistic",
    ]
    return ", ".join(part for part in parts if part)


NEGATIVE_PROMPT = "text, words, letters, watermark, logo, signature, caption, frame, border, blurry, low quality, deformed, people, hands"


def comfyui_healthy(url: str = DEFAULT_COMFY_URL, *, opener=None, timeout: float = HEALTH_TIMEOUT) -> bool:
    base = url.rstrip("/")
    try:
        http_get(f"{base}/system_stats", timeout=timeout, opener=opener)
        return True
    except Exception:  # noqa: BLE001 - any network error means offline
        return False


def _comfy_call(call, url: str):
    """Run one ComfyUI request and turn network failures into a clear HearthError."""
    try:
        return call()
    except HearthError:
        raise
    except urllib.error.HTTPError as exc:
        raise HearthError("media_unavailable", f"ComfyUI returned HTTP {exc.code} at {url}.") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise HearthError(
            "media_unavailable",
            f"ComfyUI is not reachable at {url}. Start ComfyUI, or use Fetch Photo for an open-license image.",
        ) from exc


def discover_checkpoints(url: str = DEFAULT_COMFY_URL, *, opener=None, timeout: float = FETCH_TIMEOUT) -> list[str]:
    base = url.rstrip("/")
    info = _comfy_call(
        lambda: http_get_json(f"{base}/object_info/CheckpointLoaderSimple", timeout=timeout, opener=opener),
        base,
    )
    node = info.get("CheckpointLoaderSimple") if isinstance(info, dict) else None
    try:
        names = node["input"]["required"]["ckpt_name"][0]
    except (KeyError, IndexError, TypeError) as exc:
        raise HearthError("media_no_checkpoint", "ComfyUI did not report any installed checkpoints.") from exc
    if not isinstance(names, list) or not names:
        raise HearthError("media_no_checkpoint", "ComfyUI did not report any installed checkpoints.")
    return [str(name) for name in names]


def build_comfy_workflow(recipe: dict, checkpoint: str, seed: int) -> dict:
    prompt = build_photo_prompt(recipe)
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE_PROMPT, "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage", "inputs": {"width": FULL_WIDTH, "height": int(round(FULL_WIDTH / ASPECT)), "batch_size": 1}},
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": 24,
                "cfg": 7.0,
                "sampler_name": "dpmpp_2m",
                "scheduler": "karras",
                "denoise": 1.0,
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
            },
        },
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": "chow", "images": ["6", 0]}},
    }


def generate_comfyui_image(
    recipe: dict,
    *,
    url: str = DEFAULT_COMFY_URL,
    checkpoint: str | None = None,
    opener=None,
    sleep: Callable[[float], None] = time.sleep,
    poll_interval: float = POLL_INTERVAL,
    poll_timeout: float = POLL_TIMEOUT,
    timeout: float = FETCH_TIMEOUT,
    cancel_event: threading.Event | None = None,
) -> tuple[bytes, dict]:
    def _check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise _Cancelled("The photo run was cancelled.")

    _check_cancel()
    base = (url or DEFAULT_COMFY_URL).rstrip("/")
    chosen = checkpoint
    if not chosen:
        installed = discover_checkpoints(base, opener=opener, timeout=timeout)
        chosen = installed[0]
    seed = int.from_bytes((str(recipe.get("id") or recipe.get("slug") or "chow")).encode("utf-8")[:4][:4].ljust(4, b"\0"), "big") % (2**31 - 1)
    workflow = build_comfy_workflow(recipe, chosen, seed)
    submitted = _comfy_call(
        lambda: http_post_json(
            f"{base}/prompt",
            {"prompt": workflow, "client_id": f"chow-chart-{seed}"},
            timeout=timeout,
            opener=opener,
        ),
        base,
    )
    if isinstance(submitted, dict) and submitted.get("error"):
        error = submitted.get("error")
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise HearthError("media_failed", f"ComfyUI rejected the image prompt: {str(message)[:200]}")
    prompt_id = submitted.get("prompt_id") if isinstance(submitted, dict) else None
    if not prompt_id:
        raise HearthError("media_failed", "ComfyUI did not accept the image prompt.")
    deadline = time.monotonic() + max(0.0, poll_timeout)
    images = None
    while True:
        _check_cancel()
        history = _comfy_call(
            lambda: http_get_json(
                f"{base}/history/{urllib.parse.quote(str(prompt_id))}", timeout=timeout, opener=opener
            ),
            base,
        )
        entry = history.get(str(prompt_id)) if isinstance(history, dict) else None
        if not entry:
            entry = history.get("outputs") and history if isinstance(history, dict) else None
        if isinstance(entry, dict):
            status = entry.get("status")
            if isinstance(status, dict) and str(status.get("status_str") or "").lower() == "error":
                detail = ""
                messages = status.get("messages")
                if isinstance(messages, list) and messages:
                    detail = f" ({str(messages[-1])[:160]})"
                raise HearthError("media_failed", f"ComfyUI could not render the image{detail}.")
            outputs = entry.get("outputs") or {}
            for node in outputs.values():
                found = (node or {}).get("images") if isinstance(node, dict) else None
                if found:
                    images = found
                    break
        if images:
            break
        if time.monotonic() >= deadline:
            raise HearthError("media_timeout", "ComfyUI did not finish the image in time.")
        sleep(poll_interval)
    _check_cancel()
    image_meta = images[0]
    query = urllib.parse.urlencode(
        {
            "filename": image_meta.get("filename", ""),
            "subfolder": image_meta.get("subfolder", ""),
            "type": image_meta.get("type", "output"),
        }
    )
    data = _comfy_call(
        lambda: http_get(f"{base}/view?{query}", timeout=max(timeout, 30.0), opener=opener),
        base,
    )
    if not data:
        raise HearthError("media_failed", "ComfyUI returned an empty image.")
    attribution = {
        "provider": "comfyui",
        "source_url": f"{base}/",
        "author": "Local ComfyUI",
        "license": "Generated locally",
        "checkpoint": chosen,
        "prompt": build_photo_prompt(recipe),
    }
    return data, attribution


def _normalized_query(recipe: dict) -> str:
    title = str(recipe.get("title") or "").strip()
    title = re.sub(r"[\"'“”‘’]", "", title)
    title = re.sub(r"\s+", " ", title).strip()
    return title


def _reject_hit(text: str) -> bool:
    low = str(text or "").lower()
    if low.endswith(".svg") or "image/svg" in low:
        return True
    return any(word in low for word in _REJECT_WORDS)


def _strip_html(value) -> str:
    return re.sub(r"<[^>]+>", "", str(value or "")).strip()


def _candidate_valid(data: bytes) -> bool:
    from .photos import sniff

    if not data or len(data) > MAX_IMAGE_BYTES:
        return False
    try:
        kind = sniff(data)
    except HearthError:
        return False
    if kind not in {"jpeg", "png", "webp"}:
        return False
    Image, _ops = _pillow()
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = image.size
    except Exception:  # noqa: BLE001 - corrupt decoders must be rejected, not crash
        return False
    return width > 0 and height > 0 and min(width, height) >= MIN_DIMENSION


def _wikimedia_candidates(recipe: dict, opener, timeout):
    query = _normalized_query(recipe)
    if not query:
        return []
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": "6",
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": "1200",
        "format": "json",
    }
    url = "https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params)
    payload = http_get_json(url, timeout=timeout, opener=opener)
    pages = ((payload.get("query") or {}).get("pages") or {}) if isinstance(payload, dict) else {}
    out = []
    for page in pages.values():
        title = str(page.get("title") or "")
        infos = page.get("imageinfo") or []
        if not infos or _reject_hit(title):
            continue
        info = infos[0]
        mime = str(info.get("mime") or "").lower()
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            continue
        image_url = info.get("thumburl") or info.get("url")
        if not image_url or _reject_hit(image_url):
            continue
        meta = info.get("extmetadata") or {}
        author = _strip_html((meta.get("Artist") or {}).get("value")) or "Wikimedia Commons contributor"
        license_name = _strip_html((meta.get("LicenseShortName") or {}).get("value")) or "See source"
        source_url = _strip_html((meta.get("DescriptionUrl") or {}).get("value")) or info.get("descriptionurl") or image_url
        out.append(
            {
                "url": image_url,
                "attribution": {
                    "provider": "wikimedia",
                    "source_url": source_url,
                    "author": author,
                    "license": license_name,
                    "query": query,
                },
            }
        )
    return out


def _openverse_candidates(recipe: dict, opener, timeout):
    query = _normalized_query(recipe)
    if not query:
        return []
    params = {"q": query, "license_type": "commercial,modification", "page_size": "6"}
    url = "https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(params)
    payload = http_get_json(url, timeout=timeout, opener=opener)
    results = payload.get("results") if isinstance(payload, dict) else None
    out = []
    for item in results or []:
        if not isinstance(item, dict):
            continue
        title = f"{item.get('title') or ''} {item.get('url') or ''}"
        if _reject_hit(title):
            continue
        image_url = item.get("url")
        if not image_url:
            continue
        out.append(
            {
                "url": image_url,
                "attribution": {
                    "provider": "openverse",
                    "source_url": item.get("foreign_landing_url") or image_url,
                    "author": item.get("creator") or "Openverse contributor",
                    "license": f"CC {str(item.get('license') or '').upper()} {item.get('license_version') or ''}".strip(),
                    "query": query,
                },
            }
        )
    return out


def _mealdb_candidates(recipe: dict, opener, timeout):
    query = _normalized_query(recipe)
    if not query:
        return []
    url = "https://www.themealdb.com/api/json/v1/1/search.php?" + urllib.parse.urlencode({"s": query})
    payload = http_get_json(url, timeout=timeout, opener=opener)
    meals = payload.get("meals") if isinstance(payload, dict) else None
    out = []
    for meal in meals or []:
        if not isinstance(meal, dict):
            continue
        image_url = meal.get("strMealThumb")
        if not image_url or _reject_hit(str(meal.get("strMeal") or "")):
            continue
        out.append(
            {
                "url": image_url,
                "attribution": {
                    "provider": "mealdb",
                    "source_url": meal.get("strSource") or "https://www.themealdb.com/",
                    "author": "TheMealDB",
                    "license": "TheMealDB image; verify rights before redistribution",
                    "query": query,
                },
            }
        )
    return out


OPEN_SOURCES = (_wikimedia_candidates, _openverse_candidates, _mealdb_candidates)


def fetch_open_image(
    recipe: dict,
    *,
    opener=None,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = FETCH_TIMEOUT,
    rate_delay: float = RATE_DELAY,
) -> tuple[bytes, dict]:
    """Query open-license sources and return (image_bytes, attribution)."""
    errors: list[str] = []
    for index, source in enumerate(OPEN_SOURCES):
        if index > 0 and rate_delay > 0:
            sleep(rate_delay)
        try:
            candidates = source(recipe, opener, timeout)
        except Exception as exc:  # noqa: BLE001 - one source failing must not stop the others
            errors.append(f"{source.__name__}: {exc}")
            continue
        for candidate in candidates[:3]:
            data = None
            for attempt in range(FETCH_ATTEMPTS):
                try:
                    data = http_get(candidate["url"], timeout=timeout, opener=opener)
                    break
                except HearthError as exc:
                    errors.append(f"download: {exc}")
                    if exc.code == "media_too_large":
                        break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"download: {exc}")
                if attempt + 1 < FETCH_ATTEMPTS and rate_delay > 0:
                    sleep(rate_delay)
            if not data or not _candidate_valid(data):
                continue
            attribution = dict(candidate["attribution"])
            attribution["source_url"] = attribution.get("source_url") or candidate["url"]
            attribution.setdefault("author", "")
            attribution.setdefault("license", "")
            attribution.setdefault("provider", source.__name__.strip("_").replace("_candidates", ""))
            return data, attribution
    detail = "; ".join(errors[:3]) if errors else "no matching open-license image found"
    raise HearthError("media_no_image", f"No suitable open-license image was found ({detail}).")


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class _Cancelled(Exception):
    """Internal cooperative cancellation marker."""


class MediaEngine:
    def __init__(self, home: str | Path = DEFAULT_HOME, *, db_path: str | Path | None = None, web_root: Path | None = None):
        self.home = Path(home).expanduser()
        self.db_path = Path(db_path).expanduser() if db_path else self.home / "chow-chart.db"
        self.web_root = Path(web_root) if web_root else _web_root()
        self.media_dir = _media_dir(self.home)
        self.progress_path = self.media_dir / ".progress.json"
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = self._fresh_status()
        self.opener = None
        self.sleep = time.sleep
        self.poll_interval = POLL_INTERVAL
        self.poll_timeout = POLL_TIMEOUT
        self.timeout = FETCH_TIMEOUT
        self.rate_delay = RATE_DELAY
        self.health_timeout = HEALTH_TIMEOUT

    def _fresh_status(self) -> dict:
        return {
            "total": 0,
            "completed": 0,
            "failed": 0,
            "skipped": 0,
            "current_recipe": None,
            "provider": None,
            "running": False,
            "cancel_requested": False,
            "errors": [],
            "started_at": None,
            "finished_at": None,
        }

    def status(self) -> dict:
        with self._lock:
            out = dict(self._status)
            out["errors"] = list(self._status["errors"])
            return out

    # -- progress persistence -------------------------------------------------

    def _load_progress(self) -> dict:
        if not self.progress_path.is_file():
            return {}
        try:
            data = json.loads(self.progress_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_progress(self, progress: dict) -> None:
        self.media_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(progress, indent=1, sort_keys=True).encode("utf-8")
        _atomic_write_bytes(self.progress_path, payload)

    # -- connections ----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def missing_recipes(self, *, force: bool = False, recipe_id: str | None = None) -> list[dict]:
        if not self.db_path.exists():
            return []
        conn = self._connect()
        try:
            recipes = _all_recipes(conn, recipe_id)
        finally:
            conn.close()
        return [
            recipe
            for recipe in recipes
            if force or not photo_exists_for_recipe(self.home, recipe, web_root=self.web_root)
        ]

    def missing_count(self, *, force: bool = False) -> int:
        try:
            return len(self.missing_recipes(force=force))
        except sqlite3.Error:
            return 0

    # -- write one recipe -----------------------------------------------------

    def _write_recipe(self, conn: sqlite3.Connection, recipe: dict, image: bytes, attribution: dict, provider: str) -> dict:
        slug = _slugify(recipe.get("slug") or recipe.get("title") or recipe.get("id") or "recipe")
        full_bytes, thumb_bytes = process_image(image)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        full_name = f"{slug}-full.webp"
        thumb_name = f"{slug}-thumb.webp"
        _atomic_write_pair(self.media_dir, [(full_name, full_bytes), (thumb_name, thumb_bytes)])
        photo_url = f"/media/recipes/{full_name}"
        credit = _credit_line(attribution, provider)
        alt = str(recipe.get("title") or "Recipe photo")
        available = _photo_columns(conn)
        updates: dict[str, object] = {}
        if "photo" in available:
            updates["photo"] = photo_url
        if "photo_credit" in available:
            updates["photo_credit"] = credit
        if "photo_alt" in available:
            updates["photo_alt"] = alt
        if "photo_source" in available:
            updates["photo_source"] = provider
        if "photo_attribution" in available:
            updates["photo_attribution"] = json.dumps(attribution, sort_keys=True)
        if "photo_license" in available:
            updates["photo_license"] = str(attribution.get("license") or "")
        if "photo_updated_at" in available:
            updates["photo_updated_at"] = _now()
        if updates:
            assignments = ", ".join(f"{key} = ?" for key in updates)
            conn.execute(
                f"UPDATE recipes SET {assignments} WHERE id = ?",
                (*updates.values(), recipe["id"]),
            )
            conn.commit()
        progress = self._load_progress()
        progress[slug] = {
            "recipe_id": recipe.get("id"),
            "title": recipe.get("title"),
            "file": photo_url,
            "thumb": f"/media/recipes/{thumb_name}",
            "provider": provider,
            "attribution": attribution,
            "updated_at": _now(),
        }
        self._save_progress(progress)
        return {
            "recipe_id": recipe.get("id"),
            "photo": photo_url,
            "thumb": f"/media/recipes/{thumb_name}",
            "credit": credit,
            "provider": provider,
            "attribution": attribution,
        }

    # -- provider dispatch ----------------------------------------------------

    def _resolve_provider(self, provider: str, comfy_url: str, recipe: dict | None = None) -> str:
        choice = (provider or "auto").strip().lower()
        if choice == "auto":
            return "comfyui" if comfyui_healthy(comfy_url, opener=self.opener, timeout=self.health_timeout) else "open"
        if choice not in {"comfyui", "open"}:
            raise HearthError("bad_provider", "Provider must be auto, comfyui, or open.")
        return choice

    def _produce(
        self,
        recipe: dict,
        resolved: str,
        *,
        comfy_url: str,
        checkpoint: str | None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[bytes, dict]:
        if resolved == "comfyui":
            data, attribution = generate_comfyui_image(
                recipe,
                url=comfy_url,
                checkpoint=checkpoint,
                opener=self.opener,
                sleep=self.sleep,
                poll_interval=self.poll_interval,
                poll_timeout=self.poll_timeout,
                timeout=self.timeout,
                cancel_event=cancel_event,
            )
            return data, {"provider": "comfyui", **attribution}
        data, attribution = fetch_open_image(
            recipe,
            opener=self.opener,
            sleep=self.sleep,
            timeout=self.timeout,
            rate_delay=self.rate_delay,
        )
        return data, attribution

    def process_recipe(
        self,
        recipe_id: str,
        *,
        provider: str = "auto",
        comfy_url: str | None = None,
        checkpoint: str | None = None,
    ) -> dict:
        """Generate or fetch one recipe photo synchronously. Returns payload for the API."""
        comfy_url = comfy_url or os.environ.get("CHOW_COMFYUI_URL") or DEFAULT_COMFY_URL
        conn = self._connect()
        try:
            recipe = _pick_recipe(conn, recipe_id)
            if recipe is None:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            resolved = self._resolve_provider(provider, comfy_url, recipe)
            data, attribution = self._produce(recipe, resolved, comfy_url=comfy_url, checkpoint=checkpoint)
            return self._write_recipe(conn, recipe, data, attribution, resolved)
        finally:
            conn.close()

    # -- batch backfill -------------------------------------------------------

    def backfill(
        self,
        *,
        provider: str = "auto",
        comfy_url: str | None = None,
        checkpoint: str | None = None,
        force: bool = False,
        limit: int | None = None,
        recipe_id: str | None = None,
        dry_run: bool = False,
    ) -> dict:
        comfy_url = comfy_url or os.environ.get("CHOW_COMFYUI_URL") or DEFAULT_COMFY_URL
        candidates = self.missing_recipes(force=force, recipe_id=recipe_id)
        if limit is not None and limit >= 0:
            candidates = candidates[: int(limit)]
        with self._lock:
            self._cancel.clear()
            self._status = self._fresh_status()
            self._status["total"] = len(candidates)
            self._status["provider"] = provider
            self._status["started_at"] = _now()
            self._status["running"] = not dry_run
            if dry_run:
                self._status["finished_at"] = _now()
                return {"status": self.status(), "recipes": [_recipe_summary(r) for r in candidates]}
        if dry_run:
            return {"status": self.status(), "recipes": [_recipe_summary(r) for r in candidates]}
        progress = self._load_progress()
        resolved = self._resolve_provider(provider, comfy_url)
        with self._lock:
            self._status["provider"] = resolved
        if resolved == "comfyui" and not checkpoint:
            try:
                installed = discover_checkpoints(comfy_url, opener=self.opener, timeout=self.timeout)
                checkpoint = installed[0]
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._status["errors"].append(str(exc))
                    self._status["failed"] = self._status["total"]
                    self._status["finished_at"] = _now()
                    self._status["running"] = False
                if provider == "comfyui":
                    raise HearthError("media_no_checkpoint", "ComfyUI has no installed checkpoint.") from exc
        conn = self._connect()
        try:
            for recipe in candidates:
                if self._cancel.is_set():
                    break
                slug = _slugify(recipe.get("slug") or recipe.get("title") or recipe.get("id") or "recipe")
                with self._lock:
                    self._status["current_recipe"] = recipe.get("title") or recipe.get("id")
                full_path = self.media_dir / f"{slug}-full.webp"
                if not force and slug in progress and full_path.is_file():
                    with self._lock:
                        self._status["skipped"] += 1
                    continue
                if self._cancel.is_set():
                    break
                try:
                    data, attribution = self._produce(
                        recipe,
                        resolved,
                        comfy_url=comfy_url,
                        checkpoint=checkpoint,
                        cancel_event=self._cancel,
                    )
                    result = self._write_recipe(conn, recipe, data, attribution, resolved)
                    progress = self._load_progress()
                    with self._lock:
                        self._status["completed"] += 1
                        self._last_result = result
                except _Cancelled:
                    break
                except Exception as exc:  # noqa: BLE001 - one failed recipe must not stop the batch
                    with self._lock:
                        self._status["failed"] += 1
                        if len(self._status["errors"]) < 50:
                            self._status["errors"].append(f"{recipe.get('title') or recipe.get('id')}: {exc}")
        finally:
            conn.close()
            with self._lock:
                self._status["current_recipe"] = None
                self._status["running"] = False
                self._status["finished_at"] = _now()
        return {"status": self.status()}

    def start_backfill(self, **kwargs) -> dict:
        with self._lock:
            if self._status["running"]:
                return {"status": self.status(), "already_running": True}
        kwargs["dry_run"] = False
        self._cancel.clear()
        self._thread = threading.Thread(target=self._run_background, kwargs=kwargs, daemon=True)
        self._thread.start()
        return {"status": self.status(), "started": True}

    def _run_background(self, **kwargs) -> None:
        try:
            self.backfill(**kwargs)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._status["errors"].append(str(exc))
                self._status["running"] = False
                self._status["finished_at"] = _now()

    def cancel(self) -> dict:
        self._cancel.set()
        with self._lock:
            self._status["cancel_requested"] = True
        return {"status": self.status()}

    def wait(self, timeout: float | None = None) -> bool:
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    # -- attribution export ---------------------------------------------------

    def export_attribution(self, dest: str | Path) -> Path:
        progress = self._load_progress()
        lines = [
            "# Recipe media attributions",
            "",
            "Generated by `python -m chow_chart.media_pipeline --export-attribution`.",
            "",
            "| Recipe | File | Provider | Author | License | Source |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for slug in sorted(progress):
            item = progress[slug] or {}
            attribution = item.get("attribution") or {}
            lines.append(
                "| {title} | `{file}` | {provider} | {author} | {license} | {source} |".format(
                    title=str(item.get("title") or slug).replace("|", "\\|"),
                    file=str(item.get("file") or "").replace("|", "\\|"),
                    provider=str(item.get("provider") or attribution.get("provider") or "").replace("|", "\\|"),
                    author=str(attribution.get("author") or "").replace("|", "\\|"),
                    license=str(attribution.get("license") or "").replace("|", "\\|"),
                    source=str(attribution.get("source_url") or "").replace("|", "\\|"),
                )
            )
        dest = Path(dest)
        _atomic_write_bytes(dest, ("\n".join(lines) + "\n").encode("utf-8"))
        return dest


def _credit_line(attribution: dict, provider: str) -> str:
    if provider == "comfyui" or attribution.get("provider") == "comfyui":
        return "Generated locally with ComfyUI."
    author = str(attribution.get("author") or "").strip()
    license_name = str(attribution.get("license") or "").strip()
    source = str(attribution.get("provider") or provider or "").strip()
    parts = [part for part in (author, license_name) if part]
    line = ", ".join(parts)
    if source:
        line = f"{line} via {source}" if line else f"via {source}"
    return line or "Open-license photo."


def _pick_recipe(conn: sqlite3.Connection, recipe_id: str) -> dict | None:
    columns = _recipes_table_columns(conn)
    if not columns:
        return None
    row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    if row is None:
        return None
    return _recipe_from_row(conn, row)


def _recipe_summary(recipe: dict) -> dict:
    return {"id": recipe.get("id"), "title": recipe.get("title"), "slug": recipe.get("slug")}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chow_chart.media_pipeline",
        description="Fill missing C.H.O.W. Chart recipe photos from local ComfyUI or open-license sources.",
    )
    parser.add_argument("--home", "--data-dir", dest="home", default=str(DEFAULT_HOME), help="Profile folder (default ~/.local/share/chow-chart).")
    parser.add_argument("--db", default=None, help="SQLite database path (default <home>/chow-chart.db).")
    parser.add_argument("--provider", choices=("auto", "comfyui", "open"), default="auto", help="Image provider (default auto).")
    parser.add_argument("--comfy-url", default=os.environ.get("CHOW_COMFYUI_URL") or DEFAULT_COMFY_URL, help="ComfyUI base URL.")
    parser.add_argument("--checkpoint", default=None, help="ComfyUI checkpoint filename (default: first installed).")
    parser.add_argument("--force", action="store_true", help="Regenerate photos even when one already exists.")
    parser.add_argument("--limit", type=int, default=None, help="Process at most this many recipes.")
    parser.add_argument("--recipe-id", default=None, help="Process only this recipe id.")
    parser.add_argument("--dry-run", action="store_true", help="List recipes that would be processed and exit.")
    parser.add_argument("--export-attribution", default=None, metavar="PATH", help="Write attribution markdown table to PATH.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    engine = MediaEngine(args.home, db_path=args.db)
    if args.export_attribution:
        path = engine.export_attribution(args.export_attribution)
        print(f"Attribution table written to {path}")
        return 0
    result = engine.backfill(
        provider=args.provider,
        comfy_url=args.comfy_url,
        checkpoint=args.checkpoint,
        force=args.force,
        limit=args.limit,
        recipe_id=args.recipe_id,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        print(f"Would process {len(result['recipes'])} recipe(s) with provider {args.provider}:")
        for recipe in result["recipes"]:
            print(f"  - {recipe['id']}: {recipe['title']}")
        return 0
    status = result["status"]
    print(
        f"Provider {status['provider']}: {status['completed']} created, "
        f"{status['skipped']} skipped, {status['failed']} failed of {status['total']}."
    )
    for error in status["errors"]:
        print(f"  ! {error}", file=sys.stderr)
    return 0 if status["failed"] == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
