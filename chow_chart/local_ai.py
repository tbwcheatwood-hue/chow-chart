"""Optional local AI sous-chef. Zero cloud, zero dependencies.

Talks only to a loopback or local-network LLM server: Ollama (``/api/chat``)
or an OpenAI-compatible server such as LM Studio (``/v1/chat/completions``).
Every call is wrapped so a missing or slow server leaves the rest of the
kitchen untouched: status checks return ``available: False`` instead of raising.
"""

from __future__ import annotations

import ast
import ipaddress
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .services.common import HearthError
from .units import KNOWN_UNITS, tidy

DEFAULT_LMSTUDIO_URL = "http://127.0.0.1:1234/v1"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
STATUS_TIMEOUT = 1.5
CHAT_TIMEOUT = 20.0
MAX_AI_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_QUANTITY = 1_000_000.0
MAX_RECIPE_LINES = 100
MAX_RECIPE_STEPS = 100

__all__ = [
    "DEFAULT_LMSTUDIO_URL",
    "DEFAULT_OLLAMA_URL",
    "ai_status",
    "cleanup_recipe_text",
    "normalize_generated_recipe",
    "remix_from_pantry",
    "suggest_substitutions",
    "validate_local_url",
]


class _Unavailable(Exception):
    """The local model server could not be reached or gave no useful answer."""


# --- URL safety -------------------------------------------------------------

def validate_local_url(url: str) -> str:
    """Accept only http(s) addresses on loopback, private, or .local networks."""
    if not isinstance(url, str) or not url.strip():
        raise HearthError("bad_request", "A local AI address is required.")
    cleaned = url.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
        raise HearthError("bad_request", "That local AI address could not be read.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HearthError("bad_request", "Use an http:// or https:// local address.")
    if parsed.username or parsed.password:
        raise HearthError("bad_request", "A local AI address must not contain a username or password.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise HearthError("bad_request", "That local AI address could not be read.")
    if host in {"localhost", "::1"} or host.endswith(".localhost") or host.endswith(".local"):
        return cleaned
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise HearthError(
            "bad_request",
            "Only a localhost or local-network AI address is allowed.",
        ) from exc
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_link_local:
        raise HearthError(
            "bad_request",
            "Only a localhost or local-network AI address is allowed.",
        )
    if not (ip.is_loopback or ip.is_private):
        raise HearthError(
            "bad_request",
            "Only a localhost or local-network AI address is allowed.",
        )
    return cleaned


def _trim(url: str) -> str:
    return url.strip().rstrip("/")


def _openai_base(url: str) -> str:
    base = _trim(url)
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")].rstrip("/")
    if not base.endswith("/v1"):
        base = base + "/v1"
    return base


def _chat_url(url: str, backend: str) -> str:
    if backend == "openai":
        base = _openai_base(url)
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"
    base = _trim(url)
    if base.endswith("/api/chat"):
        return base
    if base.endswith("/api"):
        return base + "/chat"
    return base + "/api/chat"


def _models_url(url: str, backend: str) -> str:
    if backend == "openai":
        return _openai_base(url) + "/models"
    base = _trim(url)
    if base.endswith("/api"):
        return base + "/tags"
    return base + "/api/tags"


def _candidate_backends(url: str, backend: str | None = None) -> list[str]:
    chosen = (backend or os.environ.get("CHOW_AI_BACKEND") or "").strip().lower()
    if chosen in {"openai", "lmstudio", "lm-studio"}:
        return ["openai"]
    if chosen == "ollama":
        return ["ollama"]
    parsed = urllib.parse.urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port == 1234 or parsed.path.rstrip("/").endswith("/v1"):
        return ["openai"]
    if port == 11434:
        return ["ollama"]
    return ["ollama", "openai"]


def _default_model(backend: str) -> str:
    return "local-model" if backend == "openai" else "llama3.2"


# --- HTTP -------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a local endpoint must never send the app to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _default_transport(method: str, url: str, body: bytes | None, headers: dict, timeout: float):
    """Return ``(status, raw_bytes)``. No proxy and no redirects, so localhost stays local."""
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_AI_RESPONSE_BYTES + 1)
            if len(raw) > MAX_AI_RESPONSE_BYTES:
                raise _Unavailable("The local AI server returned too much data.")
            return response.status, raw
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_AI_RESPONSE_BYTES)
        except Exception:  # noqa: BLE001 — a broken error body is still an error status
            raw = b""
        return exc.code, raw


def _request_json(method: str, url: str, payload, timeout: float, transport):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        status, raw = (transport or _default_transport)(method, url, body, headers, timeout)
    except HearthError:
        raise
    except Exception as exc:  # noqa: BLE001 — network errors become a clean unavailable state
        raise _Unavailable(f"The local AI server did not answer: {exc}") from exc
    if not isinstance(status, int) or status < 200 or status >= 300:
        raise _Unavailable(f"The local AI server answered {status}.")
    try:
        if isinstance(raw, (dict, list)):
            return raw
        return json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise _Unavailable("The local AI server returned unreadable JSON.") from exc


def _discover_models(url: str, backend: str, timeout: float, transport) -> list[str]:
    data = _request_json("GET", _models_url(url, backend), None, timeout, transport)
    found: list[str] = []
    if backend == "openai":
        for item in (data.get("data") if isinstance(data, dict) else None) or []:
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                found.append(item["id"].strip())
    else:
        for item in (data.get("models") if isinstance(data, dict) else None) or []:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if isinstance(name, str) and name.strip():
                    found.append(name.strip())
    return found


# --- JSON recovery ----------------------------------------------------------

_FENCE = re.compile(r"```(?:[A-Za-z0-9_-]+)?\s*\n?(.*?)```", re.DOTALL)


def _strip_trailing_commas(text: str) -> str:
    return re.sub(r",(\s*[}\]])", r"\1", text)


def _balanced_slice(text: str) -> str | None:
    """Return the first balanced {...} or [...] block, string-aware."""
    start = None
    opener = None
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if start is None:
            if char in "{[":
                start = index
                opener = char
                depth = 1
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def extract_json(text) -> dict | list:
    """Pull one JSON object or array out of model text. Raise bad_ai if hopeless."""
    if isinstance(text, (dict, list)):
        return text
    if not isinstance(text, str):
        raise HearthError("bad_ai", "The local model did not return any text.")
    raw = text.strip()
    if not raw:
        raise HearthError("bad_ai", "The local model returned an empty answer.")
    candidates: list[str] = [raw]
    for match in _FENCE.finditer(raw):
        inner = match.group(1).strip()
        if inner:
            candidates.insert(0, inner)
    block = _balanced_slice(raw)
    if block:
        candidates.append(block)
    for candidate in candidates:
        for attempt in (candidate, _strip_trailing_commas(candidate)):
            try:
                parsed = json.loads(attempt)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(parsed, (dict, list)):
                return parsed
    # Last resort: Python-style single quotes in a dict/list literal.
    for candidate in candidates:
        cleaned = _strip_trailing_commas(candidate)
        if not cleaned or cleaned[0] not in "{[":
            continue
        try:
            parsed = ast.literal_eval(cleaned)
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            continue
        if isinstance(parsed, (dict, list)):
            return parsed
    raise HearthError("bad_ai", "The local model did not return valid JSON.")


# --- Model calls ------------------------------------------------------------

def _chat_messages_json(messages: list[dict], *, url=None, model=None, backend=None, transport=None, timeout=None):
    raw_url = url or os.environ.get("CHOW_AI_URL") or DEFAULT_LMSTUDIO_URL
    validate_local_url(raw_url)
    limit = float(timeout if timeout is not None else CHAT_TIMEOUT)
    last_error = "The local AI server is not running."
    for candidate in _candidate_backends(raw_url, backend):
        model_name = model or os.environ.get("CHOW_AI_MODEL")
        try:
            if not model_name:
                try:
                    models = _discover_models(raw_url, candidate, STATUS_TIMEOUT, transport)
                except _Unavailable:
                    models = []
                model_name = models[0] if models else _default_model(candidate)
            if candidate == "openai":
                payload = {"model": model_name, "messages": messages, "temperature": 0.3, "stream": False}
            else:
                payload = {"model": model_name, "messages": messages, "stream": False, "format": "json"}
            data = _request_json("POST", _chat_url(raw_url, candidate), payload, limit, transport)
            content = _chat_content(candidate, data)
        except _Unavailable as exc:
            last_error = str(exc)
            continue
        return extract_json(content)
    raise _Unavailable(last_error)


def _chat_content(backend: str, data) -> str:
    if not isinstance(data, dict):
        raise _Unavailable("The local AI server returned an unexpected shape.")
    if backend == "openai":
        choices = data.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                return message["content"]
        raise _Unavailable("The local AI server returned no message.")
    message = data.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str):
        return message["content"]
    if isinstance(data.get("response"), str):
        return data["response"]
    raise _Unavailable("The local AI server returned no message.")


def ai_status(url: str | None = None, *, backend: str | None = None, model: str | None = None, transport=None, timeout: float = STATUS_TIMEOUT) -> dict:
    """Probe the local server quickly. Never raises for an unreachable server."""
    chosen_urls = _status_urls(url, backend)
    explicit_model = model or os.environ.get("CHOW_AI_MODEL")
    last_error = "No local AI server answered."
    deadline = time.monotonic() + max(0.05, float(timeout))
    for candidate_url in chosen_urls:
        try:
            validate_local_url(candidate_url)
        except HearthError as exc:
            last_error = exc.message
            continue
        for candidate in _candidate_backends(candidate_url, backend):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                last_error = last_error if last_error != "No local AI server answered." else "The local AI server did not answer in time."
                break
            try:
                models = _discover_models(candidate_url, candidate, min(float(timeout), remaining), transport)
            except _Unavailable as exc:
                last_error = str(exc)
                continue
            selected = explicit_model or (models[0] if models else _default_model(candidate))
            return {
                "available": True,
                "backend": candidate,
                "url": _trim(candidate_url),
                "model": selected,
                "models": models,
            }
    return {
        "available": False,
        "backend": (backend or "").lower() or None,
        "url": _trim(chosen_urls[0]) if chosen_urls else None,
        "model": None,
        "models": [],
        "error": last_error,
    }


def _status_urls(url: str | None, backend: str | None) -> list[str]:
    if url:
        return [url]
    env_url = os.environ.get("CHOW_AI_URL")
    if env_url:
        return [env_url]
    chosen = (backend or os.environ.get("CHOW_AI_BACKEND") or "").strip().lower()
    if chosen in {"openai", "lmstudio", "lm-studio"}:
        return [DEFAULT_LMSTUDIO_URL]
    if chosen == "ollama":
        return [DEFAULT_OLLAMA_URL]
    return [DEFAULT_LMSTUDIO_URL, DEFAULT_OLLAMA_URL]


# --- Recipe context helpers -------------------------------------------------

def _line_text(line) -> str:
    if isinstance(line, str):
        return line.strip()
    if isinstance(line, dict):
        for key in ("name", "raw_text", "raw", "label", "ingredient"):
            value = line.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _recipe_context(conn_or_data, recipe_id_or_recipe) -> tuple[str, list[str]]:
    if isinstance(recipe_id_or_recipe, dict):
        recipe = recipe_id_or_recipe
    elif hasattr(conn_or_data, "execute"):
        recipe_id = str(recipe_id_or_recipe or "")
        recipe = {}
        try:
            row = conn_or_data.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if row is not None:
                recipe = dict(row)
            lines = conn_or_data.execute(
                """SELECT COALESCE(i.name, ri.raw_text) AS label
                   FROM recipe_ingredients ri
                   LEFT JOIN ingredients i ON i.id = ri.ingredient_id
                   WHERE ri.recipe_id = ?
                   ORDER BY ri.sort_index""",
                (recipe_id,),
            ).fetchall()
        except Exception:  # noqa: BLE001 — a missing table just means no context
            lines = []
    elif isinstance(conn_or_data, dict):
        recipe = conn_or_data
        lines = recipe.get("lines") or []
    else:
        recipe = {}
        lines = []
    title = str(recipe.get("title") or recipe.get("name") or "this recipe").strip() or "this recipe"
    ingredients: list[str] = []
    if isinstance(lines, list):
        for row in lines:
            if hasattr(row, "keys"):
                row = dict(row)
            text = _line_text(row)
            if text:
                ingredients.append(text)
    if not ingredients:
        for row in recipe.get("lines") or []:
            text = _line_text(row)
            if text:
                ingredients.append(text)
    return title, ingredients


def _pantry_from_conn(conn) -> list[str]:
    try:
        rows = conn.execute(
            """SELECT DISTINCT i.name AS name
               FROM lots l JOIN ingredients i ON i.id = l.ingredient_id
               WHERE l.active = 1 ORDER BY i.name"""
        ).fetchall()
    except Exception:  # noqa: BLE001
        return []
    return [str(row["name"]) for row in rows if row["name"]]


# --- 1. Substitutions -------------------------------------------------------

_UNSET = object()


def suggest_substitutions(
    conn_or_data,
    recipe_id_or_recipe,
    missing_ingredient=_UNSET,
    *,
    pantry=None,
    url=None,
    model=None,
    backend=None,
    transport=None,
    timeout=None,
) -> dict:
    """Return 2-3 pantry-aware swaps for one missing ingredient."""
    if missing_ingredient is _UNSET:
        # Also accept the short form: (recipe_or_conn, "missing ingredient").
        missing_ingredient = recipe_id_or_recipe
        recipe_id_or_recipe = None
    if not isinstance(missing_ingredient, str) or not missing_ingredient.strip():
        raise HearthError("bad_request", "Say which ingredient is missing.")
    missing = missing_ingredient.strip()
    title, ingredients = _recipe_context(conn_or_data, recipe_id_or_recipe)
    pantry_items = pantry if isinstance(pantry, list) else _pantry_from_conn(conn_or_data) if hasattr(conn_or_data, "execute") else []
    pantry_names = [str(item.get("name") if isinstance(item, dict) else item).strip() for item in (pantry_items or [])]
    pantry_names = [name for name in pantry_names if name]
    messages = [
        {
            "role": "system",
            "content": (
                "You are a practical home-cooking assistant. Reply with strict JSON only, no prose. "
                'Shape: {"substitutions": [{"ingredient": "swap name", "ratio": "1 tbsp per 1 cup", '
                '"notes": "how to use it", "reason": "why it works"}]}. Give 2 or 3 realistic swaps.'
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "task": "Suggest substitutes for one missing ingredient in this recipe.",
                    "recipe": title,
                    "ingredients": ingredients,
                    "missing_ingredient": missing,
                    "pantry_items": pantry_names,
                },
                ensure_ascii=False,
            ),
        },
    ]
    try:
        raw = _chat_messages_json(messages, url=url, model=model, backend=backend, transport=transport, timeout=timeout)
    except _Unavailable as exc:
        return {"available": False, "missing_ingredient": missing, "substitutions": [], "error": str(exc)}
    items = raw.get("substitutions") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise HearthError("bad_ai", "The local model did not return any substitutions.")
    cleaned = []
    for item in items:
        if isinstance(item, str):
            item = {"ingredient": item}
        if not isinstance(item, dict):
            continue
        name = item.get("ingredient") or item.get("name") or item.get("swap") or item.get("use")
        if not isinstance(name, str) or not name.strip():
            continue
        ratio = item.get("ratio") or item.get("adjustment") or item.get("amount") or ""
        notes = item.get("notes") or item.get("note") or ""
        reason = item.get("reason") or item.get("why") or ""
        cleaned.append(
            {
                "ingredient": name.strip(),
                "ratio": str(ratio).strip(),
                "notes": str(notes).strip(),
                "reason": str(reason).strip(),
            }
        )
        if len(cleaned) == 3:
            break
    if not cleaned:
        raise HearthError("bad_ai", "The local model did not return any substitutions.")
    return {
        "available": True,
        "missing_ingredient": missing,
        "recipe": title,
        "substitutions": cleaned,
    }


# --- 2. Recipe normalization ------------------------------------------------

_UNIT_ALIASES = {
    "g": "g",
    "gram": "g",
    "grams": "g",
    "kg": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "oz": "oz",
    "ounce": "oz",
    "ounces": "oz",
    "lb": "lb",
    "lbs": "lb",
    "pound": "lb",
    "pounds": "lb",
    "ml": "ml",
    "millilitre": "ml",
    "milliliter": "ml",
    "millilitres": "ml",
    "milliliters": "ml",
    "l": "l",
    "litre": "l",
    "liter": "l",
    "litres": "l",
    "liters": "l",
    "cup": "cup",
    "cups": "cup",
    "tbsp": "tbsp",
    "tbs": "tbsp",
    "tablespoon": "tbsp",
    "tablespoons": "tbsp",
    "tsp": "tsp",
    "teaspoon": "tsp",
    "teaspoons": "tsp",
    "each": "each",
    "can": "can",
    "cans": "can",
    "clove": "clove",
    "cloves": "clove",
    "loaf": "loaf",
    "loaves": "loaf",
    "head": "head",
    "heads": "head",
    "bunch": "bunch",
    "bunches": "bunch",
    "slice": "slice",
    "slices": "slice",
    "jar": "jar",
    "jars": "jar",
    "block": "block",
    "blocks": "block",
}


def _as_int(value, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        value = match.group(0) if match else None
    try:
        number = float(value)
        if not math.isfinite(number):
            return default
        number = int(round(number))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, number))


def _as_quantity(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if number > MAX_QUANTITY:
        return None
    return tidy(max(number, 0.0))


def _as_seconds(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return min(int(number), 48 * 60 * 60)


def normalize_generated_recipe(raw) -> dict:
    """Coerce model text into the exact shape Hearth.add_recipe accepts."""
    if isinstance(raw, dict) and isinstance(raw.get("recipe"), dict):
        raw = raw["recipe"]
    if isinstance(raw, dict) and isinstance(raw.get("title"), str) is False and isinstance(raw.get("name"), str):
        raw = {**raw, "title": raw["name"]}
    if not isinstance(raw, dict):
        raise HearthError("bad_ai", "The local model did not return a recipe object.")
    title = raw.get("title") or raw.get("name")
    title = title.strip()[:200] if isinstance(title, str) and title.strip() else "Pantry remix"
    summary = raw.get("summary") or raw.get("description") or ""
    summary = summary.strip()[:2000] if isinstance(summary, str) and summary.strip() else "A recipe made from what is on hand."
    servings = _as_int(raw.get("servings"), 2, 1, 99)
    minutes = _as_int(raw.get("minutes") if raw.get("minutes") is not None else raw.get("total_minutes"), 25, 0, 1440)

    lines_in = raw.get("lines")
    if lines_in is None:
        lines_in = raw.get("ingredients")
    if isinstance(lines_in, str):
        lines_in = [part for part in lines_in.splitlines() if part.strip()]
    if not isinstance(lines_in, list):
        lines_in = []
    lines = []
    for item in lines_in[:MAX_RECIPE_LINES]:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("ingredient") or item.get("raw") or item.get("raw_text")
        if not isinstance(name, str) or not name.strip():
            continue
        name = " ".join(name.split())[:200]
        quantity = _as_quantity(item.get("quantity"))
        raw_unit = item.get("unit")
        unit = None
        if isinstance(raw_unit, str) and raw_unit.strip():
            candidate = _UNIT_ALIASES.get(raw_unit.strip().lower().rstrip("."))
            if candidate in KNOWN_UNITS:
                unit = candidate
        if raw_unit and unit is None:
            # A vague unit (pinch, handful) is kept in the raw text, never guessed.
            unit = "each" if quantity is not None else None
        elif quantity is not None and unit is None:
            unit = "each"
        raw_text = item.get("raw") or item.get("raw_text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            amount = ""
            if quantity is not None:
                amount = f"{tidy(quantity):g} " if float(tidy(quantity)).is_integer() else f"{tidy(quantity)} "
            raw_text = f"{amount}{unit + ' ' if unit and unit != 'each' else ''}{name}".strip()
        else:
            raw_text = raw_text.strip()[:500]
        lines.append(
            {
                "name": name,
                "raw": raw_text,
                "quantity": quantity,
                "unit": unit if unit in KNOWN_UNITS else None,
            }
        )
    if not lines:
        raise HearthError("bad_ai", "The local model did not return any ingredients.")

    steps_in = raw.get("steps")
    if steps_in is None:
        steps_in = raw.get("instructions")
    if isinstance(steps_in, str):
        steps_in = [part for part in steps_in.splitlines() if part.strip()]
    if not isinstance(steps_in, list):
        steps_in = []
    steps = []
    for item in steps_in[:MAX_RECIPE_STEPS]:
        if isinstance(item, str):
            text, seconds = item.strip(), None
        elif isinstance(item, dict):
            text = item.get("text") or item.get("instruction") or item.get("step") or ""
            text = text.strip() if isinstance(text, str) else ""
            seconds = _as_seconds(item.get("seconds"))
        else:
            continue
        if text:
            steps.append({"text": text[:2000], "seconds": seconds})
    if not steps:
        steps = [{"text": "Cook it the way you already do.", "seconds": None}]
    return {
        "title": title,
        "summary": summary,
        "servings": servings,
        "minutes": minutes,
        "lines": lines,
        "steps": steps,
    }


# --- 3. Expiring-pantry remix ----------------------------------------------

def remix_from_pantry(
    conn_or_items,
    pantry_items=None,
    *,
    constraints=None,
    url=None,
    model=None,
    backend=None,
    transport=None,
    timeout=None,
) -> dict:
    """Ask the local model for one complete recipe using on-hand ingredients."""
    conn = conn_or_items if hasattr(conn_or_items, "execute") else None
    if pantry_items is None and not hasattr(conn_or_items, "execute"):
        pantry_items = conn_or_items
    if pantry_items is None:
        pantry_items = _pantry_from_conn(conn) if conn is not None else []
    if isinstance(pantry_items, dict):
        pantry_items = list(pantry_items.values()) if not isinstance(pantry_items.get("items"), list) else pantry_items["items"]
    names = []
    for item in pantry_items or []:
        if isinstance(item, dict):
            value = item.get("name") or item.get("ingredient") or item.get("label")
        else:
            value = item
        if isinstance(value, str) and value.strip():
            names.append(value.strip())
    names = names[:60]
    constraint_text = constraints if isinstance(constraints, str) else json.dumps(constraints or {}, ensure_ascii=False)
    messages = [
        {
            "role": "system",
            "content": (
                "You are a practical home-cooking assistant. Reply with strict JSON only, no prose. "
                'Shape: {"title": "Dish name", "summary": "one sentence", "servings": 2, "minutes": 30, '
                '"lines": [{"name": "ingredient", "quantity": 200, "unit": "g"}], '
                '"steps": [{"text": "Do this.", "seconds": null}]}. '
                "Use only units from: " + ", ".join(sorted(KNOWN_UNITS)) + ". Keep steps short and clear."
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {
                    "task": "Create one complete recipe mainly from these on-hand pantry and fridge items.",
                    "pantry_items": names,
                    "constraints": constraint_text,
                },
                ensure_ascii=False,
            ),
        },
    ]
    try:
        raw = _chat_messages_json(messages, url=url, model=model, backend=backend, transport=transport, timeout=timeout)
    except _Unavailable as exc:
        return {"available": False, "recipe": None, "error": str(exc)}
    return {"available": True, "recipe": normalize_generated_recipe(raw)}


# --- 4. Messy recipe cleanup ------------------------------------------------

def cleanup_recipe_text(
    text: str,
    *,
    url=None,
    model=None,
    backend=None,
    transport=None,
    timeout=None,
) -> dict:
    """Turn pasted notes into a clean recipe shape."""
    if not isinstance(text, str) or not text.strip():
        raise HearthError("bad_request", "Paste a recipe first.")
    body = text.strip()
    if len(body) > 20_000:
        body = body[:20_000]
    messages = [
        {
            "role": "system",
            "content": (
                "You clean up messy recipe notes. Reply with strict JSON only, no prose. "
                'Shape: {"title": "Dish name", "summary": "one sentence", "servings": 2, "minutes": 30, '
                '"lines": [{"name": "ingredient", "quantity": 200, "unit": "g"}], '
                '"steps": [{"text": "Do this.", "seconds": null}]}. '
                "Use only units from: " + ", ".join(sorted(KNOWN_UNITS)) + ". Leave out chatter."
            ),
        },
        {"role": "user", "content": json.dumps({"task": "Clean up this recipe.", "text": body}, ensure_ascii=False)},
    ]
    try:
        raw = _chat_messages_json(messages, url=url, model=model, backend=backend, transport=transport, timeout=timeout)
    except _Unavailable as exc:
        return {"available": False, "recipe": None, "error": str(exc)}
    return {"available": True, "recipe": normalize_generated_recipe(raw)}
