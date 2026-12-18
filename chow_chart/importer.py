"""Turn a pasted recipe into a preview. Nothing here writes the pantry.

JSON-LD is read from a JSON string or from HTML the user pasted. A URL is
fetched only when the caller passes one. Photographs inside that document are
ignored: a picture we cannot attribute is not stored.
"""

from __future__ import annotations

import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import urllib.parse
from fractions import Fraction
from typing import NamedTuple

from .services.common import HearthError
from .units import KNOWN_UNITS, tidy

_FETCH_LIMIT = 2_000_000
_FETCH_TIMEOUT = 8

# Words that mean a unit we will not convert. The line stays raw text.
_UNKNOWN_UNITS = {
    "pinch",
    "pinches",
    "dash",
    "dashes",
    "handful",
    "handfuls",
    "splash",
    "splashes",
    "knob",
    "knobs",
    "stick",
    "sticks",
    "packet",
    "packets",
    "package",
    "packages",
    "bag",
    "bags",
    "box",
    "boxes",
    "piece",
    "pieces",
    "sprig",
    "sprigs",
    "sheet",
    "sheets",
    "drop",
    "drops",
    "clovelet",
}

# Spoken units that already exist in KNOWN_UNITS. No new gram weights.
_UNIT_WORDS = {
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

_FRACTIONS = {
    "½": "1/2",
    "⅓": "1/3",
    "⅔": "2/3",
    "¼": "1/4",
    "¾": "3/4",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
}

_QTY = re.compile(
    r"^(?:(?P<whole>\d+)\s+(?P<num>\d+)\s*/\s*(?P<den>\d+)"
    r"|(?P<num2>\d+)\s*/\s*(?P<den2>\d+)"
    r"|(?P<dec>\d+(?:\.\d+)?))"
    r"(?P<rest>.*)$"
)
_BULLET = re.compile(r"^(?:[-*•+]|\d+[.)])\s+")
_ITEM = re.compile(r"^[-*•+]\s+")
_GLUED = re.compile(r"^([A-Za-z]+)\b\s*(.*)$")
_SCRIPT = re.compile(
    r"<script\b[^>]*type\s*=\s*['\"]application/ld\+json['\"][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_ING_HEAD = re.compile(r"^(?:#{1,6}\s*)?(?:ingredients?|ingredient list)\s*:?\s*$", re.IGNORECASE)
_STEP_HEAD = re.compile(
    r"^(?:#{1,6}\s*)?(?:instructions?|directions?|method|steps|preparation)\s*:?\s*$",
    re.IGNORECASE,
)
_TITLE_HEAD = re.compile(r"^#{1,6}\s+(.+)$")
_ISO = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$",
    re.IGNORECASE,
)
_TAG = re.compile(r"<[^>]+>")


def preview_recipe(source: str, body: str, url: str | None = None) -> dict:
    """Parse a recipe and return the shape POST /api/recipes already accepts."""
    kind = (source or "").strip().lower()
    if kind not in {"jsonld", "text"}:
        raise HearthError("bad_import", "Say whether this is jsonld or text.")
    text = body if isinstance(body, str) else ""
    if isinstance(url, str) and url.strip():
        text = _fetch(url.strip())
    if not text.strip():
        raise HearthError("bad_import", "Paste a recipe first.")
    if _is_url(text.strip()) and not (isinstance(url, str) and url.strip()):
        raise HearthError(
            "bad_import",
            "A pasted address is not fetched. Pass it as url if you want it read.",
        )
    if kind == "jsonld":
        return _from_jsonld(text)
    return _from_text(text)


def _is_url(text: str) -> bool:
    lowered = text.lower()
    return "\n" not in text and (lowered.startswith("http://") or lowered.startswith("https://"))


def _address_is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


class _FetchTarget(NamedTuple):
    scheme: str
    host: str
    port: int
    address: str
    path: str


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii")
    except (UnicodeError, UnicodeEncodeError):
        return host


def _validate_fetch_url(url: str) -> _FetchTarget:
    """Check the scheme and every resolved address. Return one checked public IP to pin."""
    if any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise HearthError("bad_import", "That address could not be read.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HearthError("bad_import", "Only an http or https address can be read.")
    if parsed.username or parsed.password:
        raise HearthError("bad_import", "An address with a username or password cannot be read.")
    host = parsed.hostname
    if not host:
        raise HearthError("bad_import", "Only an http or https address can be read.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise HearthError("bad_import", "That address could not be read.") from exc
    port = port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise HearthError("bad_import", "That address could not be read.") from exc
    if not infos:
        raise HearthError("bad_import", "That address could not be read.")
    addresses = []
    for info in infos:
        address = info[4][0]
        if not _address_is_public(address):
            raise HearthError("bad_import", "That address is on a private or local network, so it was not read.")
        addresses.append(address)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    return _FetchTarget(parsed.scheme, _ascii_host(host), port, addresses[0], path)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a checked IP, but keep the original host name for Host and TLS."""

    def __init__(self, address: str, port: int, hostname: str, timeout: float, context: ssl.SSLContext):
        super().__init__(hostname, port, timeout=timeout, context=context)
        self._pinned_address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_MAX_REDIRECTS = 5


def _open_target(target: _FetchTarget):
    if target.scheme == "https":
        context = ssl.create_default_context()
        return _PinnedHTTPSConnection(target.address, target.port, target.host, _FETCH_TIMEOUT, context)
    return http.client.HTTPConnection(target.address, target.port, timeout=_FETCH_TIMEOUT)


def _request_once(target: _FetchTarget) -> tuple[int, object, bytes]:
    host = f"[{target.host}]" if ":" in target.host and not target.host.startswith("[") else target.host
    default_port = 443 if target.scheme == "https" else 80
    host_header = host if target.port == default_port else f"{host}:{target.port}"
    connection = _open_target(target)
    try:
        connection.request(
            "GET",
            target.path,
            headers={
                "Host": host_header,
                "User-Agent": "CHOW-Chart/import",
                "Accept": "text/html,application/json,application/ld+json;q=0.9,*/*;q=0.5",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        headers = response.headers
        if response.status in _REDIRECT_STATUSES:
            return response.status, headers, b""
        if response.status >= 400:
            raise HearthError("bad_import", "That address could not be read.")
        declared = headers.get("Content-Length")
        if declared:
            try:
                if int(declared) > _FETCH_LIMIT:
                    raise HearthError("too_large", "That page is too large to import.")
            except ValueError:
                pass
        raw = response.read(_FETCH_LIMIT + 1)
        if len(raw) > _FETCH_LIMIT:
            raise HearthError("too_large", "That page is too large to import.")
        return response.status, headers, raw
    finally:
        connection.close()


def _fetch(url: str) -> str:
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        target = _validate_fetch_url(current)
        try:
            status, headers, raw = _request_once(target)
        except HearthError:
            raise
        except (http.client.HTTPException, ssl.SSLError, TimeoutError, ValueError, OSError) as exc:
            raise HearthError("bad_import", "That address could not be read.") from exc
        if status in _REDIRECT_STATUSES:
            location = headers.get("Location") if hasattr(headers, "get") else None
            if not location:
                raise HearthError("bad_import", "That address could not be read.")
            current = urllib.parse.urljoin(current, location)
            continue
        charset = headers.get_content_charset() or "utf-8" if hasattr(headers, "get_content_charset") else "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")
    raise HearthError("bad_import", "That address redirected too many times.")


def _from_jsonld(text: str) -> dict:
    recipes = _recipes_in(text)
    if not recipes:
        raise HearthError("bad_import", "That text did not contain a schema.org Recipe.")
    recipe = recipes[0]
    steps = _instruction_steps(recipe.get("recipeInstructions"))
    lines = []
    for item in recipe.get("recipeIngredient") or []:
        raw = _ingredient_text(item)
        if raw:
            lines.append(_parse_line(raw))
    if not lines and not steps:
        raise HearthError("bad_import", "That Recipe had no ingredients or steps to keep.")
    author = _author_name(recipe.get("author"))
    page = _page_url(recipe)
    if author and page:
        source_name, source_note = author, page
    elif author:
        source_name, source_note = author, "Pasted recipe"
    elif page:
        source_name, source_note = "Pasted recipe", page
    else:
        source_name, source_note = "Pasted recipe", "Pasted recipe"
    title = _plain(recipe.get("name") or "").strip() or "Pasted recipe"
    summary = _plain(recipe.get("description") or "").strip()
    if len(summary) > 500:
        summary = summary[:497].rstrip() + "..."
    return {
        "title": title,
        "servings": _servings(recipe.get("recipeYield")),
        "minutes": _minutes(recipe, steps),
        "summary": summary,
        "source_name": source_name,
        "source_note": source_note,
        "steps": steps or [{"text": "Cook it the way the source describes.", "seconds": None}],
        "lines": lines,
    }


def _from_text(text: str) -> dict:
    title = None
    servings = None
    minutes = None
    mode = None
    ingredient_lines: list[str] = []
    step_lines: list[str] = []
    loose: list[str] = []
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if _ING_HEAD.match(stripped):
            mode = "ingredients"
            continue
        if _STEP_HEAD.match(stripped):
            mode = "steps"
            continue
        heading = _TITLE_HEAD.match(stripped)
        if heading and title is None and mode is None:
            title = heading.group(1).strip()
            continue
        if mode is None and _meta_servings(stripped) is not None:
            servings = _meta_servings(stripped)
            continue
        if mode is None and _meta_minutes(stripped) is not None:
            minutes = _meta_minutes(stripped)
            continue
        if mode == "steps":
            step_lines.append(_strip_bullet(stripped))
        elif mode == "ingredients" or _ITEM.match(stripped) or _looks_like_ingredient(stripped):
            ingredient_lines.append(stripped)
        else:
            loose.append(stripped)
    if title is None and loose:
        title = loose.pop(0)
    step_lines = loose + step_lines
    lines = [_parse_line(line) for line in ingredient_lines if _strip_bullet(line).strip()]
    steps = [{"text": line, "seconds": None} for line in step_lines if line.strip()]
    if not lines and not steps:
        raise HearthError("bad_import", "Paste ingredients or steps to preview a recipe.")
    return {
        "title": title or "Pasted recipe",
        "servings": servings or 1,
        "minutes": minutes or 20,
        "summary": "",
        "source_name": "Pasted recipe",
        "source_note": "Pasted recipe",
        "steps": steps or [{"text": "Cook it the way you already do.", "seconds": None}],
        "lines": lines,
    }


def _meta_servings(text: str) -> int | None:
    if re.fullmatch(r"(?:serves|servings|yield)\s*:?\s*\d+\s*(?:servings|people|portions)?", text, re.IGNORECASE):
        match = re.search(r"\d+", text)
        return int(match.group(0)) if match else None
    return None


def _meta_minutes(text: str) -> int | None:
    if re.fullmatch(r"(?:prep|cook|total)?\s*:?\s*\d+\s*(?:min|minutes)\b", text, re.IGNORECASE):
        match = re.search(r"\d+", text)
        return int(match.group(0)) if match else None
    return None


def _looks_like_ingredient(text: str) -> bool:
    cleaned = _normalize_fractions(_strip_bullet(text))
    return _QTY.match(cleaned) is not None


def _strip_bullet(text: str) -> str:
    return _BULLET.sub("", text.strip(), count=1)


def _parse_line(text: str) -> dict:
    raw = " ".join(_strip_bullet(text).split())
    cleaned = _normalize_fractions(raw)
    match = _QTY.match(cleaned)
    if not match:
        return _unmatched(raw)
    try:
        quantity = _quantity_from(match)
    except (ZeroDivisionError, ValueError):
        return _unmatched(raw)
    rest = (match.group("rest") or "").strip()
    glued = _GLUED.match(rest)
    if not glued:
        if rest:
            return _matched(raw, quantity, "each", rest)
        return _unmatched(raw)
    word = glued.group(1)
    tail = glued.group(2).strip()
    if tail.lower().startswith("of "):
        tail = tail[3:].strip()
    unit = _known_unit(word)
    if unit and tail:
        return _matched(raw, quantity, unit, tail)
    if unit and not tail:
        return _unmatched(raw)
    if _unknown_unit(word):
        return _unmatched(raw)
    name = rest.strip()
    if name.lower().startswith("of "):
        name = name[3:].strip()
    if not name:
        return _unmatched(raw)
    return _matched(raw, quantity, "each", name)


def _matched(raw: str, quantity: float, unit: str, name: str) -> dict:
    if unit not in KNOWN_UNITS:
        return _unmatched(raw)
    return {
        "name": name.strip(),
        "raw": raw,
        "quantity": tidy(quantity),
        "unit": unit,
        "match_status": "parsed",
    }


def _unmatched(raw: str) -> dict:
    return {
        "name": raw,
        "raw": raw,
        "quantity": None,
        "unit": None,
        "match_status": "unmatched",
    }


def _known_unit(word: str) -> str | None:
    token = word.strip().lower().rstrip(".")
    unit = _UNIT_WORDS.get(token)
    if unit in KNOWN_UNITS:
        return unit
    return None


def _unknown_unit(word: str) -> bool:
    return word.strip().lower().rstrip(".") in _UNKNOWN_UNITS


def _normalize_fractions(text: str) -> str:
    for char, repl in _FRACTIONS.items():
        text = text.replace(char, f" {repl} ")
    return " ".join(text.split())


def _quantity_from(match: re.Match) -> float:
    if match.group("whole"):
        whole = int(match.group("whole"))
        denominator = int(match.group("den"))
        if denominator == 0:
            raise ZeroDivisionError("zero denominator")
        frac = Fraction(int(match.group("num")), denominator)
        return float(whole + frac)
    if match.group("num2"):
        denominator = int(match.group("den2"))
        if denominator == 0:
            raise ZeroDivisionError("zero denominator")
        return float(Fraction(int(match.group("num2")), denominator))
    return float(match.group("dec"))


def _recipes_in(text: str) -> list[dict]:
    blobs = _SCRIPT.findall(text)
    candidates = blobs or [text]
    found: list[dict] = []
    for blob in candidates:
        payload = html.unescape(blob).strip()
        if payload.startswith("<!--"):
            payload = re.sub(r"^<!--|-->$", "", payload).strip()
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            continue
        _collect_recipes(data, found)
        if found:
            break
    return found


def _collect_recipes(node, found: list[dict]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_recipes(item, found)
        return
    if not isinstance(node, dict):
        return
    if _is_recipe(node):
        found.append(node)
        return
    for value in node.values():
        if isinstance(value, (dict, list)):
            _collect_recipes(value, found)


def _is_recipe(node: dict) -> bool:
    kind = node.get("@type")
    if isinstance(kind, list):
        return any(_is_recipe({"@type": item}) for item in kind)
    if not isinstance(kind, str):
        return False
    return kind.rstrip("/").rsplit("/", 1)[-1].lower() == "recipe"


def _ingredient_text(item) -> str | None:
    if isinstance(item, str):
        text = _plain(item).strip()
        return text or None
    if isinstance(item, dict):
        for key in ("text", "name", "description"):
            if isinstance(item.get(key), str) and item[key].strip():
                return _plain(item[key]).strip()
    return None


def _instruction_steps(value) -> list[dict]:
    steps: list[dict] = []

    def add(text: str, seconds: int | None) -> None:
        cleaned = _plain(text).strip()
        if cleaned:
            steps.append({"text": cleaned, "seconds": seconds})

    def walk(node) -> None:
        if isinstance(node, str):
            for part in re.split(r"\n+", node):
                add(part, None)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        children = node.get("itemListElement")
        if isinstance(children, list):
            # HowToSection / ItemList: flatten the steps inside. A section heading
            # is not itself a cooking step.
            walk(children)
            return
        text = node.get("text") if isinstance(node.get("text"), str) else None
        if text is None and isinstance(node.get("name"), str):
            text = node["name"]
        seconds = _duration_seconds(node.get("performTime") or node.get("totalTime"))
        if text:
            add(text, seconds)

    walk(value)
    return steps


def _author_name(author) -> str | None:
    if isinstance(author, str) and author.strip():
        return _plain(author).strip()
    if isinstance(author, list):
        for item in author:
            name = _author_name(item)
            if name:
                return name
    if isinstance(author, dict):
        return _author_name(author.get("name"))
    return None


def _page_url(recipe: dict) -> str | None:
    for key in ("url", "mainEntityOfPage", "@id"):
        value = recipe.get(key)
        if isinstance(value, str) and value.startswith(("http://", "https://")):
            return value.strip()
        if isinstance(value, dict):
            for inner in ("@id", "url"):
                page = value.get(inner)
                if isinstance(page, str) and page.startswith(("http://", "https://")):
                    return page.strip()
    return None


def _servings(value) -> int:
    if isinstance(value, list):
        for item in value:
            found = _servings(item)
            if found:
                return found
        return 1
    if isinstance(value, bool):
        return 1
    if isinstance(value, (int, float)) and value > 0:
        return max(int(value), 1)
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return max(int(match.group(0)), 1)
    return 1


def _minutes(recipe: dict, steps: list[dict]) -> int:
    total = _duration_seconds(recipe.get("totalTime"))
    if total is None:
        prep = _duration_seconds(recipe.get("prepTime")) or 0
        cook = _duration_seconds(recipe.get("cookTime")) or 0
        if prep or cook:
            total = prep + cook
    if total is None:
        counted = sum(step.get("seconds") or 0 for step in steps)
        total = counted or None
    if not total:
        return 20
    return max(int(round(total / 60)), 1)


def _duration_seconds(value) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return int(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = _ISO.match(text)
    if match and any(match.group(name) for name in ("days", "hours", "minutes", "seconds")):
        days = int(match.group("days") or 0)
        hours = int(match.group("hours") or 0)
        minutes = int(match.group("minutes") or 0)
        seconds = float(match.group("seconds") or 0)
        return int(days * 86400 + hours * 3600 + minutes * 60 + seconds)
    loose = re.fullmatch(r"(\d+)\s*(?:min|minutes|m)\b", text, re.IGNORECASE)
    if loose:
        return int(loose.group(1)) * 60
    return None


def _plain(value: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", value)).split())
