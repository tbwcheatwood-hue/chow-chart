"""Lead-time alerts and the Sunday Prep-Ahead Sheet.

Pure functions over plain dicts (the shapes already used by ``Hearth.state()``
and the recipe catalog). No database connection is required here, so the
orchestrator can call these from any route or service.

Timing rules
------------
Every lead-time rule carries ``lead_hours``. A meal is assumed to be cooked at
18:00 on its scheduled day; the alert date is that moment minus ``lead_hours``.
So a 24-hour thaw for a Wednesday dinner alerts on Tuesday, while an 8-hour
same-day chill alerts on Wednesday.

Duration parsing uses the *lower* bound of a range ("20-25 minutes" -> 20 min,
"8-12 hours" -> 8 hr).
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime, timedelta

from .units import ConversionError, dimension, fmt_qty, sum_compatible

MEAL_ANCHOR_HOUR = 18
WEEK_DAYS = 7


# ---------------------------------------------------------------------------
# Duration parsing (same rules as web/js/cook_mode.js)
# ---------------------------------------------------------------------------

_NUMBER = r"\d+(?:\.\d+)?"
_DURATION_RE = re.compile(
    r"""
    (?P<hrange_low>%(n)s)\s*(?:[–—-]|to)\s*%(n)s\s*(?:hours?|hrs?|h)\b
    |
    (?P<hours>%(n)s)\s*(?:hours?|hrs?|h)\b
    (?:\s*(?:and\s+)?(?P<hmins>%(n)s)\s*(?:minutes?|mins?|m)\b)?
    |
    (?P<range_low>%(n)s)\s*(?:[–—-]|to)\s*%(n)s\s*(?:minutes?|mins?)\b
    |
    (?P<mins>%(n)s)\s*(?:minutes?|mins?)\b
    |
    (?P<secs>%(n)s)\s*(?:seconds?|secs?|s)\b
    """
    % {"n": _NUMBER},
    re.IGNORECASE | re.VERBOSE,
)


def _clean_label(raw: str) -> str:
    return " ".join(str(raw or "").split())


def _duration_label(seconds: float) -> str:
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hr")
    if minutes:
        parts.append(f"{minutes} min")
    if secs and not hours:
        parts.append(f"{secs} sec")
    return " ".join(parts) or "0 sec"


def extract_durations(text: str) -> list[dict]:
    """Return every duration found in ``text`` with a one-tap timer payload.

    Each item is ``{label, seconds, raw, start, end}``. Ranges use the lower
    bound so the cook checks the dish earlier rather than later.
    """
    if not isinstance(text, str) or not text:
        return []
    found: list[dict] = []
    for match in _DURATION_RE.finditer(text):
        raw = match.group(0)
        seconds = 0.0
        if match.group("hrange_low") is not None:
            seconds = float(match.group("hrange_low")) * 3600.0
        elif match.group("hours") is not None:
            seconds = float(match.group("hours")) * 3600.0
            if match.group("hmins") is not None:
                seconds += float(match.group("hmins")) * 60.0
        elif match.group("range_low") is not None:
            seconds = float(match.group("range_low")) * 60.0
        elif match.group("mins") is not None:
            seconds = float(match.group("mins")) * 60.0
        elif match.group("secs") is not None:
            seconds = float(match.group("secs"))
        if seconds <= 0:
            continue
        seconds = int(round(seconds))
        found.append(
            {
                "label": _clean_label(raw) if (match.group("range_low") is not None or match.group("hrange_low") is not None) else _duration_label(seconds),
                "seconds": seconds,
                "raw": raw,
                "start": match.start(),
                "end": match.end(),
            }
        )
    return found


def parse_duration_seconds(text: str) -> list[int]:
    """Seconds only, in the order the durations appear in the text."""
    return [item["seconds"] for item in extract_durations(text)]


# ---------------------------------------------------------------------------
# Lead-time rules
# ---------------------------------------------------------------------------

_PROTEIN_WORDS = (
    "chicken",
    "beef",
    "pork",
    "lamb",
    "turkey",
    "shrimp",
    "prawn",
    "fish",
    "salmon",
    "cod",
    "sausage",
    "mince",
    "meat",
    "steak",
    "duck",
)

_RULES = (
    {
        "action": "Thaw",
        "base_hours": 24,
        "pattern": re.compile(r"\b(thaw|thawing|defrost|defrosting)\b", re.IGNORECASE),
    },
    {
        "action": "Marinate overnight",
        "base_hours": 24,
        "pattern": re.compile(
            r"\bmarinat\w*\b[^.]{0,80}\bovernight\b|\bovernight\b[^.]{0,80}\bmarinat\w*\b",
            re.IGNORECASE,
        ),
    },
    {
        "action": "Soak beans",
        "base_hours": 12,
        "pattern": re.compile(
            r"\bsoak\w*\b[^.]{0,80}\b(overnight|beans?|chickpeas?|lentils?|legumes?)\b"
            r"|\b(beans?|chickpeas?|lentils?|legumes?)\b[^.]{0,80}\bsoak\w*\b",
            re.IGNORECASE,
        ),
    },
    {
        "action": "Brine",
        "base_hours": 12,
        "pattern": re.compile(r"\bbrin(?:e|ed|ing)\b", re.IGNORECASE),
    },
    {
        "action": "Chill dough",
        "base_hours": 8,
        "pattern": re.compile(
            r"\bchill\w*\b[^.]{0,80}\b(dough|pastry|crust)\b"
            r"|\b(dough|pastry|crust)\b[^.]{0,80}\bchill\w*\b"
            r"|\bchill\w*\b[^.]{0,40}\bovernight\b"
            r"|\bovernight\b[^.]{0,40}\bchill\w*\b",
            re.IGNORECASE,
        ),
    },
)

_OVERNIGHT_RE = re.compile(r"\bovernight\b", re.IGNORECASE)
_FROZEN_RE = re.compile(r"\bfrozen\b", re.IGNORECASE)


def _recipe_index(recipes) -> dict:
    if isinstance(recipes, dict):
        return {str(key): value for key, value in recipes.items() if isinstance(value, dict)}
    index = {}
    for recipe in recipes or []:
        if isinstance(recipe, dict) and recipe.get("id") is not None:
            index[str(recipe["id"])] = recipe
    return index


def _steps_text(recipe: dict) -> str:
    steps = recipe.get("steps")
    if steps is None and recipe.get("steps_json"):
        try:
            steps = json.loads(recipe["steps_json"])
        except (TypeError, json.JSONDecodeError):
            steps = []
    parts = []
    for step in steps or []:
        if isinstance(step, str):
            parts.append(step)
        elif isinstance(step, dict) and step.get("text"):
            parts.append(str(step["text"]))
    return " ".join(parts)


def ingredient_names(recipe) -> list[str]:
    """Ingredient labels from either service lines or catalog ingredients."""
    if isinstance(recipe, str):
        return [recipe]
    if not isinstance(recipe, dict):
        return []
    items = recipe.get("ingredients")
    if not items:
        items = recipe.get("lines")
    names = []
    for item in items or []:
        if isinstance(item, str):
            label = item
        elif isinstance(item, dict):
            label = item.get("name") or item.get("raw_text") or item.get("raw") or ""
        else:
            continue
        label = str(label).strip()
        if label:
            names.append(label)
    return names


def _recipe_text(recipe: dict) -> str:
    bits = [
        str(recipe.get("title") or ""),
        str(recipe.get("description") or ""),
        str(recipe.get("summary") or ""),
        str(recipe.get("source_note") or ""),
        _steps_text(recipe),
        " ".join(ingredient_names(recipe)),
        str(recipe.get("tags") or ""),
    ]
    return " ".join(bits)


def _meal_day(meal: dict) -> str | None:
    raw = meal.get("day") or meal.get("meal_day")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return None


def _requests_thaw(recipe: dict, text: str) -> bool:
    if _RULES[0]["pattern"].search(text):
        return True
    frozen = _FROZEN_RE.search(text) is not None
    if not frozen:
        return False
    for name in ingredient_names(recipe):
        lowered = name.lower()
        if "frozen" in lowered and any(word in lowered for word in _PROTEIN_WORDS):
            return True
    # A step that says "thaw the frozen chicken" is already caught above; a
    # recipe whose title says frozen chicken still needs thawing.
    title = str(recipe.get("title") or "").lower()
    return "frozen" in title and any(word in title for word in _PROTEIN_WORDS)


def detect_lead_times(recipe: dict) -> list[dict]:
    """Lead-time tasks a single recipe needs, with hours before the meal."""
    if not isinstance(recipe, dict):
        return []
    text = _recipe_text(recipe)
    tasks = []
    seen = set()
    for rule in _RULES:
        action = rule["action"]
        if action == "Thaw":
            matched = _requests_thaw(recipe, text)
        else:
            matched = rule["pattern"].search(text) is not None
        if not matched or action in seen:
            continue
        seen.add(action)
        hours = rule["base_hours"]
        if action == "Soak beans" and _OVERNIGHT_RE.search(text):
            hours = 24
        if action == "Chill dough" and _OVERNIGHT_RE.search(text):
            hours = 24
        tasks.append({"action": action, "lead_hours": hours})
    return tasks


def _alert_datetime(meal_day: str, lead_hours: int) -> datetime:
    base = datetime.fromisoformat(meal_day).replace(hour=MEAL_ANCHOR_HOUR, minute=0, second=0)
    return base - timedelta(hours=lead_hours)


def scan_lead_times(meals, recipes, today_iso: str | None = None) -> list[dict]:
    """Scan meals in the next 7 days for lead-time steps needing advance work."""
    if today_iso is None:
        today_iso = date.today().isoformat()
    try:
        start = date.fromisoformat(str(today_iso)[:10])
    except ValueError:
        start = date.today()
    end = start + timedelta(days=WEEK_DAYS - 1)
    index = _recipe_index(recipes)
    alerts: list[dict] = []
    seen = set()
    for meal in meals or []:
        if not isinstance(meal, dict):
            continue
        if meal.get("status") in {"skipped", "cooked"}:
            continue
        day = _meal_day(meal)
        if not day:
            continue
        parsed_day = date.fromisoformat(day)
        if parsed_day < start or parsed_day > end:
            continue
        recipe_id = meal.get("recipe_id")
        recipe = index.get(str(recipe_id)) if recipe_id is not None else None
        recipe = recipe or {}
        title = str(meal.get("title") or recipe.get("title") or "Planned meal")
        meal_id = meal.get("meal_id") or meal.get("id")
        slot = str(meal.get("slot") or "dinner")
        tasks = detect_lead_times(recipe)
        if not tasks and meal.get("title"):
            tasks = detect_lead_times({**recipe, "title": meal.get("title")})
        for task in tasks:
            key = (meal_id, day, task["action"])
            if key in seen:
                continue
            seen.add(key)
            when = _alert_datetime(day, task["lead_hours"])
            alert_date = when.date().isoformat()
            alerts.append(
                {
                    "meal_id": meal_id,
                    "recipe_id": recipe_id,
                    "title": title,
                    "meal_day": day,
                    "slot": slot,
                    "action": task["action"],
                    "lead_hours": task["lead_hours"],
                    "alert_date": alert_date,
                    "alert_day": date.fromisoformat(alert_date).strftime("%A"),
                    "message": f"{task['action']}: {title} is planned for {day} ({slot}). Start on {alert_date}.",
                }
            )
    alerts.sort(key=lambda item: (item["alert_date"], item["meal_day"], item["title"], item["action"]))
    return alerts


def alerts_for_day(meals, recipes, day_iso: str) -> list[dict]:
    """Alerts due today or overdue for a meal still on the plan."""
    try:
        day = date.fromisoformat(str(day_iso)[:10]).isoformat()
    except ValueError:
        return []
    due = []
    for alert in scan_lead_times(meals, recipes, day):
        if alert["alert_date"] <= day <= alert["meal_day"]:
            due.append({**alert, "overdue": alert["alert_date"] < day})
    return due


# ---------------------------------------------------------------------------
# Prep-Ahead Sheet
# ---------------------------------------------------------------------------

_PREP_WORDS = {
    "fresh",
    "chopped",
    "diced",
    "minced",
    "sliced",
    "grated",
    "shredded",
    "large",
    "small",
    "medium",
    "ripe",
    "boneless",
    "skinless",
    "cooked",
    "raw",
    "extra",
    "virgin",
    "of",
    "the",
    "a",
}
_KEEP_PLURAL = {"beans", "peas", "greens", "oats", "lentils", "chickpeas", "couscous", "hummus", "molasses"}
_IRREGULAR = {"tomatoes": "tomato", "potatoes": "potato", "chilies": "chili", "chillies": "chili"}

_PRODUCE_WORDS = (
    "onion",
    "garlic",
    "carrot",
    "celery",
    "bell pepper",
    "pepper",
    "tomato",
    "potato",
    "ginger",
    "scallion",
    "leek",
    "shallot",
    "herb",
    "parsley",
    "cilantro",
    "basil",
    "thyme",
    "rosemary",
    "oregano",
    "dill",
    "mint",
    "lemon",
    "lime",
    "mushroom",
    "spinach",
    "kale",
    "cabbage",
    "broccoli",
    "cauliflower",
    "zucchini",
    "eggplant",
    "cucumber",
    "corn",
    "pea",
    "green bean",
    "chili",
    "jalapeno",
    "avocado",
    "apple",
    "fennel",
    "squash",
    "sweet potato",
)

_BATCH_WORDS = (
    "rice",
    "quinoa",
    "barley",
    "couscous",
    "pasta",
    "noodle",
    "bean",
    "chickpea",
    "lentil",
    "chicken",
    "beef",
    "pork",
    "lamb",
    "turkey",
    "tofu",
    "salmon",
    "shrimp",
    "fish",
    "sausage",
    "mince",
    "ground beef",
    "ground turkey",
    "roast",
)


def normalize_ingredient(name: str) -> str:
    text = str(name or "").strip().lower()
    text = re.sub(r"\([^)]*\)", " ", text)
    tokens = [token for token in re.split(r"[^a-z0-9]+", text) if token]
    kept = [token for token in tokens if token not in _PREP_WORDS]
    if not kept:
        kept = tokens
    result = " ".join(kept)
    return result or text


def _singular(name: str) -> str:
    if name in _IRREGULAR:
        return _IRREGULAR[name]
    if name in _KEEP_PLURAL:
        return name
    if len(name) > 3 and name.endswith("s") and not name.endswith("ss") and not name.endswith("us"):
        return name[:-1]
    return name


def ingredient_key(name: str) -> str:
    return _singular(normalize_ingredient(name))


def _matches(name: str, words) -> bool:
    return any(word == name or word in name.split() or f" {word} " in f" {name} " for word in words)


def _is_produce(name: str) -> bool:
    return _matches(name, _PRODUCE_WORDS)


def _is_batch(name: str) -> bool:
    return _matches(name, _BATCH_WORDS)


def _qty_label(entries: list[tuple[float, str]]) -> str:
    """Add compatible quantities. Mixed dimensions stay grouped by dimension."""
    grouped: dict[str, list[tuple[float, str]]] = {}
    unquantified = 0
    for qty, unit in entries:
        if qty is None:
            unquantified += 1
            continue
        try:
            qty_num = float(qty)
        except (TypeError, ValueError):
            unquantified += 1
            continue
        if not math.isfinite(qty_num):
            unquantified += 1
            continue
        unit_name = str(unit or "each").strip().lower()
        kind = dimension(unit_name) or "other"
        grouped.setdefault(kind, []).append((qty_num, unit_name))
    labels = []
    for kind in sorted(grouped):
        pairs = grouped[kind]
        if kind == "other":
            labels.extend(f"{fmt_qty(qty)} {unit}".strip() for qty, unit in pairs)
            continue
        try:
            total, unit = sum_compatible(pairs)
            labels.append(f"{fmt_qty(total)} {unit}".strip())
        except ConversionError:
            labels.extend(f"{fmt_qty(qty)} {unit}".strip() for qty, unit in pairs)
    if labels:
        return " + ".join(labels)
    if unquantified:
        return f"{unquantified} portion{'s' if unquantified != 1 else ''}"
    return ""


def prep_sheet(meals, recipes, day_iso: str | None = None) -> dict:
    """Group shared produce prep and batch-cook tasks across the week."""
    index = _recipe_index(recipes)
    if day_iso is not None:
        try:
            start = date.fromisoformat(str(day_iso)[:10])
            end = start + timedelta(days=WEEK_DAYS - 1)
        except ValueError:
            start = end = None
    else:
        start = end = None

    planned = []
    for meal in meals or []:
        if not isinstance(meal, dict):
            continue
        if meal.get("status") in {"skipped", "cooked"}:
            continue
        if meal.get("consumes_portion_id"):
            continue
        day = _meal_day(meal)
        if not day:
            continue
        if start is not None and not (start.isoformat() <= day <= end.isoformat()):
            continue
        recipe_id = meal.get("recipe_id")
        recipe = index.get(str(recipe_id)) if recipe_id is not None else None
        if recipe is None:
            continue
        planned.append((meal, recipe, day))

    if not planned:
        week_start = start.isoformat() if start else (date.today().isoformat())
        return {"week_start": week_start, "shared_prep": [], "batch_cook": []}

    week_start = start.isoformat() if start else min(day for _meal, _recipe, day in planned)

    # normalized name -> aggregation
    groups: dict[str, dict] = {}
    for meal, recipe, day in planned:
        seen_in_meal: set[str] = set()
        items = recipe.get("ingredients") or recipe.get("lines") or []
        for item in items:
            if isinstance(item, str):
                raw_name, qty, unit = item, None, None
            elif isinstance(item, dict):
                raw_name = item.get("name") or item.get("raw_text") or item.get("raw") or ""
                qty = item.get("quantity")
                unit = item.get("unit")
                if item.get("optional"):
                    continue
            else:
                continue
            if not raw_name:
                continue
            key = ingredient_key(str(raw_name))
            if not key or key in seen_in_meal:
                continue
            seen_in_meal.add(key)
            group = groups.setdefault(
                key,
                {
                    "name": str(raw_name).strip(),
                    "entries": [],
                    "meals": [],
                    "meal_ids": set(),
                    "count": 0,
                },
            )
            if qty is not None:
                try:
                    quantity = float(qty)
                except (TypeError, ValueError):
                    quantity = None
                if quantity is not None and math.isfinite(quantity):
                    group["entries"].append((quantity, unit))
                else:
                    group["entries"].append((None, unit))
            else:
                group["entries"].append((None, unit))
            meal_id = meal.get("meal_id") or meal.get("id")
            if meal_id not in group["meal_ids"]:
                group["meal_ids"].add(meal_id)
                group["count"] += 1
                group["meals"].append(
                    {
                        "meal_id": meal_id,
                        "recipe_id": meal.get("recipe_id"),
                        "title": meal.get("title") or recipe.get("title") or "Planned meal",
                        "day": day,
                    }
                )

    shared_prep = []
    batch_cook = []
    for key in sorted(groups):
        group = groups[key]
        if group["count"] < 2:
            continue
        normalized = key
        label = _qty_label(group["entries"])
        if _is_produce(normalized):
            shared_prep.append(
                {
                    "name": group["name"],
                    "key": normalized,
                    "total_label": label,
                    "count": group["count"],
                    "meals": group["meals"],
                }
            )
        elif _is_batch(normalized):
            batch_cook.append(
                {
                    "task": f"Batch-cook {group['name']}",
                    "name": group["name"],
                    "key": normalized,
                    "total_label": label,
                    "count": group["count"],
                    "meals": group["meals"],
                }
            )
    shared_prep.sort(key=lambda item: (-item["count"], item["name"]))
    batch_cook.sort(key=lambda item: (-item["count"], item["name"]))
    return {"week_start": week_start, "shared_prep": shared_prep, "batch_cook": batch_cook}


def build_prep_payload(meals, recipes, day_iso: str | None = None) -> dict:
    """One payload for Today alerts and the Weekly Prep Sheet."""
    day = str(day_iso)[:10] if day_iso else date.today().isoformat()
    return {
        "day": day,
        "alerts": alerts_for_day(meals, recipes, day),
        "sheet": prep_sheet(meals, recipes, day),
    }
