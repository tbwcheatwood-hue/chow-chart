"""Offline recipe nutrition, macros and grocery budget estimates.

Everything is computed locally from ``data/ingredient_ref.json`` plus the
kitchen's own ingredient densities (``ingredients.grams_per_ml`` /
``grams_per_each`` / ``ingredient_packages``). Coverage is always reported
honestly: an ingredient that cannot be matched or converted is left out of
the totals and listed in ``unmatched``.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from .services.common import HearthError, _now
from .units import ISOLATED_COUNTS, VOLUME_TO_ML, WEIGHT_TO_G, dimension, tidy

PRICE_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS ingredient_price_overrides (
  ingredient TEXT PRIMARY KEY,
  usd_per_unit REAL NOT NULL,
  unit TEXT,
  updated_at TEXT NOT NULL
)
"""

_REF_CANDIDATES = (
    lambda: Path(__file__).resolve().parents[1] / "data" / "ingredient_ref.json",
    lambda: Path(__file__).resolve().parent / "data" / "ingredient_ref.json",
    lambda: Path(sys.prefix) / "share" / "chow-chart" / "data" / "ingredient_ref.json",
)

_TOKEN = re.compile(r"[a-z0-9]+")
_RAW_LINE = re.compile(
    r"^\s*(?P<qty>\d+(?:\.\d+)?|\d+\s*/\s*\d+|\d+\s+\d+\s*/\s*\d+)"
    r"(?:\s*(?P<unit>[A-Za-z]+))?\s+(?P<name>.+?)\s*$"
)
_STOPWORDS = {"fresh", "freshly", "dried", "dry", "raw", "cooked", "ground", "large", "small", "medium", "whole", "boneless", "skinless", "organic", "baby", "plain", "natural", "extra", "virgin", "unsweetened", "light", "dark", "full", "fat", "low", "reduced", "sodium", "free", "of", "the", "a", "an"}


# ---------------------------------------------------------------- reference
def reference_path() -> Path:
    for candidate in _REF_CANDIDATES:
        path = candidate()
        if path.is_file():
            return path
    raise HearthError("missing_reference", "The offline ingredient reference file is missing.")


@lru_cache(maxsize=1)
def load_reference() -> dict[str, dict]:
    path = reference_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HearthError("bad_reference", "The offline ingredient reference file could not be read.") from exc
    if not isinstance(data, dict):
        raise HearthError("bad_reference", "The offline ingredient reference file is not valid.")
    clean: dict[str, dict] = {}
    for name, entry in data.items():
        if not isinstance(name, str) or not name or not isinstance(entry, dict):
            continue
        macros_ok = True
        for field in ("kcal_per_100g", "protein_g", "carbs_g", "fat_g"):
            value = entry.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                macros_ok = False
                break
            number = float(value)
            if not math.isfinite(number) or number < 0:
                macros_ok = False
                break
        if not macros_ok:
            continue
        density_ok = True
        for field in ("grams_per_ml", "grams_per_cup", "grams_per_unit"):
            value = entry.get(field)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                density_ok = False
                break
            number = float(value)
            if not math.isfinite(number) or number <= 0:
                density_ok = False
                break
        if density_ok:
            clean[name] = entry
    return clean


def reference() -> dict[str, dict]:
    return load_reference()


# ---------------------------------------------------------------- names
def normalize_name(value: Any) -> str:
    text = str(value or "").lower().strip()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = text.replace("’", "'").replace("&", " and ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def _singular(token: str) -> str:
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("oes") and len(token) > 4:
        return token[:-2]
    if token.endswith("ches") or token.endswith("shes") or token.endswith("sses") or token.endswith("xes"):
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss") and len(token) > 3:
        return token[:-1]
    return token


def _tokens(value: str) -> list[str]:
    return [_singular(tok) for tok in _TOKEN.findall(normalize_name(value))]


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, str], dict[str, str], list[tuple[tuple[str, ...], str]]]:
    ref = load_reference()
    exact: dict[str, str] = {}
    singular: dict[str, str] = {}
    phrase_list: list[tuple[tuple[str, ...], str]] = []
    for key, entry in ref.items():
        names = [key] + list(entry.get("aliases") or [])
        for raw in names:
            norm = normalize_name(raw)
            if not norm:
                continue
            exact.setdefault(norm, key)
            singular.setdefault(" ".join(_tokens(norm)), key)
        key_tokens = tuple(_tokens(key))
        if key_tokens:
            phrase_list.append((key_tokens, key))
        for alias in entry.get("aliases") or []:
            alias_tokens = tuple(_tokens(alias))
            if alias_tokens:
                phrase_list.append((alias_tokens, key))
    phrase_list.sort(key=lambda pair: (-len(pair[0]), -sum(len(tok) for tok in pair[0]), pair[1]))
    return exact, singular, phrase_list


def match_ingredient(name: Any) -> tuple[str | None, dict | None, str]:
    """Return (canonical_key, entry, confidence). Confidence is high/medium/none."""
    norm = normalize_name(name)
    if not norm:
        return None, None, "none"
    exact, singular, phrase_list = _index()
    key = exact.get(norm) or singular.get(" ".join(_tokens(norm)))
    if key:
        return key, load_reference()[key], "high"
    tokens = set(_tokens(norm)) - _STOPWORDS
    if not tokens:
        tokens = set(_tokens(norm))
    if not tokens:
        return None, None, "none"
    best: tuple[tuple[str, ...], str] | None = None
    for phrase, candidate in phrase_list:
        if set(phrase) <= tokens:
            if best is None or len(phrase) > len(best[0]):
                best = (phrase, candidate)
    if best is not None:
        return best[1], load_reference()[best[1]], "medium"
    return None, None, "none"


# ---------------------------------------------------------------- conversions
def _grams_for_price_unit(price_unit: str, entry: dict) -> float | None:
    u = (price_unit or "").strip().lower()
    if u in {"100g", "100 g"}:
        return 100.0
    if u in WEIGHT_TO_G:
        return WEIGHT_TO_G[u]
    g_ml = entry.get("grams_per_ml")
    if g_ml is None and entry.get("grams_per_cup"):
        g_ml = float(entry["grams_per_cup"]) / 240.0
    if u in VOLUME_TO_ML:
        if g_ml is None:
            return None
        return VOLUME_TO_ML[u] * float(g_ml)
    if u in {"each", "clove", "slice", "bunch", "can", "head", "sprig", "leaf", "bulb", "stalk", "block", "stick", "jar", "sheet", "pack", "packet", "loaf"}:
        counts = entry.get("grams_per_count") or {}
        if u in counts:
            return float(counts[u])
        if u == "each" and entry.get("unit") == "each" and entry.get("grams_per_unit") is not None:
            return float(entry["grams_per_unit"])
        if entry.get("unit") == u and entry.get("grams_per_unit") is not None:
            return float(entry["grams_per_unit"])
        if u in counts:
            return float(counts[u])
        if entry.get("grams_per_unit") is not None and u == "each":
            return float(entry["grams_per_unit"])
    return None


def _finite_positive(value) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _safe_grams(quantity, factor) -> float | None:
    qty = _finite_positive(quantity)
    scale = _finite_positive(factor)
    if qty is None or scale is None:
        return None
    grams = qty * scale
    if not math.isfinite(grams) or grams < 0:
        return None
    return grams


def grams_for_quantity(quantity: float | None, unit: str | None, ingredient: dict | None, entry: dict | None) -> float | None:
    """Convert a recipe line to grams. Return None when no honest path exists."""
    qty = _finite_positive(quantity)
    if qty is None:
        return None
    u = str(unit).strip().lower() if isinstance(unit, str) else ""
    u = u or "each"
    if u in WEIGHT_TO_G:
        return _safe_grams(qty, WEIGHT_TO_G[u])
    ing = ingredient or {}
    entry = entry or {}
    if u in VOLUME_TO_ML:
        ing_density = _finite_positive(ing.get("grams_per_ml"))
        if ing_density is not None:
            return _safe_grams(qty, VOLUME_TO_ML[u] * ing_density)
        density = entry.get("grams_per_ml")
        if density is None and entry.get("grams_per_cup"):
            cup = _finite_positive(entry["grams_per_cup"])
            density = (cup / 240.0) if cup else None
        if density is None:
            return None
        density_f = _finite_positive(density)
        if density_f is None:
            return None
        return _safe_grams(qty, VOLUME_TO_ML[u] * density_f)
    packages = ing.get("packages") or {}
    if u in packages and packages[u]:
        factor = _finite_positive(packages[u])
        return _safe_grams(qty, factor) if factor else None
    if u == "each":
        each = ing.get("grams_per_each")
        if each:
            factor = _finite_positive(each)
            return _safe_grams(qty, factor) if factor else None
        counts = entry.get("grams_per_count") or {}
        if "each" in counts:
            factor = _finite_positive(counts["each"])
            return _safe_grams(qty, factor) if factor else None
        if entry.get("grams_per_unit") is not None and entry.get("unit") in ("each", None, ""):
            factor = _finite_positive(entry["grams_per_unit"])
            return _safe_grams(qty, factor) if factor else None
        # A whole item whose reference is priced/served by another count (e.g. garlic, lemon).
        if entry.get("grams_per_unit") is not None and entry.get("unit") in ISOLATED_COUNTS:
            factor = _finite_positive(entry["grams_per_unit"])
            return _safe_grams(qty, factor) if factor else None
        return None
    counts = entry.get("grams_per_count") or {}
    if u in counts:
        factor = _finite_positive(counts[u])
        return _safe_grams(qty, factor) if factor else None
    if entry.get("unit") == u and entry.get("grams_per_unit") is not None:
        factor = _finite_positive(entry["grams_per_unit"])
        return _safe_grams(qty, factor) if factor else None
    return None


def line_cost_usd(
    quantity: float | None,
    unit: str | None,
    grams: float | None,
    entry: dict,
    override: dict | None = None,
) -> float | None:
    if override is not None:
        price_unit = str(override.get("unit") or entry.get("unit") or "100g").strip().lower()
        price = _finite_positive(override.get("usd_per_unit"))
    else:
        price_unit = str(entry.get("unit") or "100g").strip().lower()
        raw_price = entry.get("usd_per_unit")
        price = 0.0 if raw_price in (None, "") else _finite_positive(raw_price)
    if price is None:
        return None
    grams_f = _finite_positive(grams) if grams is not None else None
    basis = _grams_for_price_unit(price_unit, entry)
    basis_f = _finite_positive(basis) if basis is not None else None
    cost = None
    if grams_f is not None and basis_f is not None:
        cost = grams_f / basis_f * price
    elif quantity is not None and isinstance(unit, str) and unit.strip().lower() == price_unit:
        qty = _finite_positive(quantity)
        if qty is not None:
            cost = qty * price
    if cost is None or not math.isfinite(cost) or cost < 0:
        return None
    return cost


def _parse_raw_line(raw: str) -> tuple[float | None, str | None, str]:
    """Pull quantity/unit/name out of an unmatched raw line such as '200 g spinach'."""
    text = " ".join(str(raw or "").split())
    match = _RAW_LINE.match(text)
    if not match:
        return None, None, text
    qty_text = match.group("qty").replace(" ", "")
    try:
        if "/" in qty_text:
            from fractions import Fraction

            quantity = float(Fraction(qty_text))
        else:
            quantity = float(qty_text)
    except (ValueError, ZeroDivisionError):
        return None, None, text
    unit = (match.group("unit") or "").strip().lower() or None
    if unit and dimension(unit) is None and unit not in {"can", "clove", "slice", "bunch", "head", "sprig", "leaf", "pinch"}:
        # The word after the number was part of the ingredient name.
        return quantity, None, f"{match.group('unit')} {match.group('name')}"
    return quantity, unit, match.group("name")


# ---------------------------------------------------------------- sqlite helpers
def _row_dict(row: Any) -> dict:
    if row is None:
        return {}
    if isinstance(row, dict):
        return row
    try:
        return dict(row)
    except (TypeError, ValueError):
        return {}


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute(PRICE_TABLE_DDL)
    conn.commit()


def get_price_overrides(conn: sqlite3.Connection) -> dict[str, dict]:
    if not _has_table(conn, "ingredient_price_overrides"):
        return {}
    out: dict[str, dict] = {}
    for row in conn.execute(
        "SELECT ingredient, usd_per_unit, unit, updated_at FROM ingredient_price_overrides ORDER BY ingredient"
    ):
        item = _row_dict(row)
        try:
            price = float(item["usd_per_unit"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 0:
            continue
        out[item["ingredient"]] = {
            "usd_per_unit": price,
            "unit": item.get("unit"),
            "updated_at": item.get("updated_at"),
        }
    return out


def list_price_overrides(conn: sqlite3.Connection) -> list[dict]:
    overrides = get_price_overrides(conn)
    return [{"ingredient": name, **values} for name, values in overrides.items()]


def set_price_override(conn: sqlite3.Connection, ingredient: str, usd_per_unit, unit: str | None = None) -> dict:
    if not isinstance(ingredient, str) or not ingredient.strip():
        raise HearthError("bad_request", "An ingredient name is required.")
    if isinstance(usd_per_unit, bool) or not isinstance(usd_per_unit, (int, float)):
        raise HearthError("bad_quantity", "Price must be a number.")
    price = float(usd_per_unit)
    if not math.isfinite(price) or price <= 0:
        raise HearthError("bad_quantity", "Price must be greater than zero.")
    cleaned_unit = None
    if unit is not None and str(unit).strip():
        cleaned_unit = str(unit).strip().lower()
        ref = load_reference()
        allowed = {"100g", "g", "kg", "oz", "lb", "ml", "l", "cup", "tbsp", "tsp", "each", "can", "clove", "slice", "bunch", "head", "sprig", "leaf", "bulb", "block", "stick", "jar"}
        if cleaned_unit not in allowed and not any(cleaned_unit in (e.get("grams_per_count") or {}) for e in ref.values()):
            raise HearthError("bad_unit", f"Unknown price unit “{unit}”.")
    ensure_tables(conn)
    name = normalize_name(ingredient)
    if not name:
        raise HearthError("bad_request", "An ingredient name is required.")
    now = _now()
    conn.execute(
        """INSERT INTO ingredient_price_overrides (ingredient, usd_per_unit, unit, updated_at)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(ingredient) DO UPDATE SET
             usd_per_unit = excluded.usd_per_unit,
             unit = excluded.unit,
             updated_at = excluded.updated_at""",
        (name, price, cleaned_unit, now),
    )
    conn.commit()
    return {"ingredient": name, "usd_per_unit": price, "unit": cleaned_unit, "updated_at": now}


def delete_price_override(conn: sqlite3.Connection, ingredient: str) -> dict:
    ensure_tables(conn)
    name = normalize_name(ingredient)
    conn.execute("DELETE FROM ingredient_price_overrides WHERE ingredient = ?", (name,))
    conn.commit()
    return {"deleted": name}


def _override_for(overrides: dict[str, dict], canonical: str | None, raw_name: str) -> dict | None:
    if not overrides:
        return None
    for candidate in (canonical, normalize_name(raw_name)):
        if candidate and candidate in overrides:
            return overrides[candidate]
    # Try singular token form of the raw name.
    norm = " ".join(_tokens(raw_name))
    return overrides.get(norm)


# ---------------------------------------------------------------- recipe nutrition
def _ingredient_facts(conn: sqlite3.Connection, ingredient_id: str | None) -> dict:
    if not ingredient_id:
        return {}
    row = conn.execute(
        "SELECT id, name, grams_per_ml, grams_per_each FROM ingredients WHERE id = ?",
        (ingredient_id,),
    ).fetchone()
    facts = _row_dict(row)
    if facts:
        packages: dict[str, float] = {}
        for pkg in conn.execute(
            "SELECT unit, grams FROM ingredient_packages WHERE ingredient_id = ?", (ingredient_id,)
        ):
            item = _row_dict(pkg)
            grams = _finite_positive(item.get("grams"))
            if grams is not None:
                packages[str(item.get("unit") or "").lower()] = grams
        facts["packages"] = packages
    return facts


def _round(value: float, places: int = 1) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return round(number, places)


def _nonneg(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0:
        return 0.0
    return number


def _empty_totals() -> dict:
    return {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "cost_usd": 0.0}


def _scale_totals(totals: dict, factor: float) -> dict:
    try:
        ratio = float(factor)
    except (TypeError, ValueError):
        ratio = 0.0
    if not math.isfinite(ratio) or ratio < 0:
        ratio = 0.0
    return {
        "calories": _round(_nonneg(totals.get("calories")) * ratio, 1),
        "protein_g": _round(_nonneg(totals.get("protein_g")) * ratio, 1),
        "carbs_g": _round(_nonneg(totals.get("carbs_g")) * ratio, 1),
        "fat_g": _round(_nonneg(totals.get("fat_g")) * ratio, 1),
        "cost_usd": _round(_nonneg(totals.get("cost_usd")) * ratio, 2),
    }


def nutrition_for_recipe(conn: sqlite3.Connection, recipe_id: str, *, overrides: dict | None = None) -> dict:
    recipe_row = conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
    recipe = _row_dict(recipe_row)
    if not recipe:
        raise HearthError("missing_recipe", "That recipe is not in the library.")
    try:
        servings = float(recipe.get("servings") or 1)
    except (TypeError, ValueError):
        servings = 1.0
    if not math.isfinite(servings) or servings <= 0:
        servings = 1.0
    if overrides is None:
        overrides = get_price_overrides(conn)
    lines = conn.execute(
        "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY sort_index, id",
        (recipe_id,),
    ).fetchall()
    totals = _empty_totals()
    matched = 0
    total = 0
    unmatched: list[str] = []
    details: list[dict] = []
    for line_row in lines:
        line = _row_dict(line_row)
        total += 1
        facts = _ingredient_facts(conn, line.get("ingredient_id"))
        raw_name = facts.get("name") or line.get("raw_text") or ""
        quantity = line.get("quantity")
        unit = line.get("unit")
        if quantity is None or not unit:
            parsed_q, parsed_u, parsed_name = _parse_raw_line(line.get("raw_text") or raw_name)
            if quantity is None:
                quantity = parsed_q
            if not unit:
                unit = parsed_u
            if not facts.get("name") and parsed_name:
                raw_name = parsed_name
        if quantity is not None:
            try:
                quantity_num = float(quantity)
            except (TypeError, ValueError):
                quantity = None
            else:
                quantity = quantity_num if math.isfinite(quantity_num) else None
        if unit is not None and not isinstance(unit, str):
            unit = None
        canonical, entry, confidence = match_ingredient(raw_name)
        grams = None
        cost = None
        if entry is not None:
            grams = grams_for_quantity(quantity, unit, facts, entry)
            if grams is not None:
                cost = line_cost_usd(quantity, unit, grams, entry, _override_for(overrides, canonical, raw_name))
        if entry is None or grams is None:
            unmatched.append(str(facts.get("name") or line.get("raw_text") or "ingredient"))
            details.append(
                {
                    "name": str(facts.get("name") or line.get("raw_text") or ""),
                    "quantity": quantity,
                    "unit": unit,
                    "matched": False,
                }
            )
            continue
        if not math.isfinite(grams) or grams <= 0:
            unmatched.append(str(facts.get("name") or line.get("raw_text") or "ingredient"))
            details.append(
                {
                    "name": str(facts.get("name") or line.get("raw_text") or ""),
                    "quantity": quantity,
                    "unit": unit,
                    "matched": False,
                }
            )
            continue
        matched += 1
        kcal = _nonneg(grams / 100.0 * float(entry.get("kcal_per_100g") or 0.0))
        protein = _nonneg(grams / 100.0 * float(entry.get("protein_g") or 0.0))
        carbs = _nonneg(grams / 100.0 * float(entry.get("carbs_g") or 0.0))
        fat = _nonneg(grams / 100.0 * float(entry.get("fat_g") or 0.0))
        totals["calories"] += kcal
        totals["protein_g"] += protein
        totals["carbs_g"] += carbs
        totals["fat_g"] += fat
        totals["cost_usd"] += _nonneg(cost)
        details.append(
            {
                "name": str(facts.get("name") or line.get("raw_text") or ""),
                "canonical": canonical,
                "matched": True,
                "confidence": confidence,
                "grams": _round(grams, 1),
                "calories": _round(kcal, 1),
                "protein_g": _round(protein, 1),
                "carbs_g": _round(carbs, 1),
                "fat_g": _round(fat, 1),
                "cost_usd": _round(_nonneg(cost), 2),
            }
        )
    coverage_pct = int(round((matched / total) * 100)) if total else 0
    if coverage_pct >= 80:
        confidence_label = "high"
    elif coverage_pct >= 50:
        confidence_label = "medium"
    else:
        confidence_label = "low"
    per_recipe = {
        "calories": _round(_nonneg(totals["calories"]), 1),
        "protein_g": _round(_nonneg(totals["protein_g"]), 1),
        "carbs_g": _round(_nonneg(totals["carbs_g"]), 1),
        "fat_g": _round(_nonneg(totals["fat_g"]), 1),
        "cost_usd": _round(_nonneg(totals["cost_usd"]), 2),
    }
    per_serving = _scale_totals(totals, 1.0 / servings)
    return {
        "recipe_id": recipe_id,
        "title": recipe.get("title") or "",
        "servings": servings,
        "calories": per_recipe["calories"],
        "protein_g": per_recipe["protein_g"],
        "carbs_g": per_recipe["carbs_g"],
        "fat_g": per_recipe["fat_g"],
        "cost_usd": per_recipe["cost_usd"],
        "per_serving": per_serving,
        "matched_ingredients": matched,
        "total_ingredients": total,
        "coverage_pct": coverage_pct,
        "coverage_confidence": confidence_label,
        "unmatched": unmatched,
        "ingredients": details,
    }


def recipe_nutrition_map(conn: sqlite3.Connection, recipe_ids: list[str]) -> dict[str, dict]:
    overrides = get_price_overrides(conn)
    result: dict[str, dict] = {}
    seen: set[str] = set()
    for recipe_id in recipe_ids:
        if not recipe_id or recipe_id in seen:
            continue
        seen.add(recipe_id)
        row = conn.execute("SELECT 1 FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if row is None:
            continue
        result[recipe_id] = nutrition_for_recipe(conn, recipe_id, overrides=overrides)
    return result


# ---------------------------------------------------------------- week rollup
def week_nutrition(conn: sqlite3.Connection, week_start: str, week_end: str) -> dict:
    try:
        start = date.fromisoformat(str(week_start))
        end = date.fromisoformat(str(week_end))
    except ValueError as exc:
        raise HearthError("bad_day", "Week bounds must be dates in YYYY-MM-DD form.") from exc
    if end <= start:
        raise HearthError("bad_day", "The week must end after it starts.")
    overrides = get_price_overrides(conn)
    cached: dict[str, dict] = {}
    meals = conn.execute(
        """SELECT id, recipe_id, day, servings, status FROM meals
           WHERE day >= ? AND day < ? AND COALESCE(status, 'planned') != 'skipped'
             AND recipe_id IS NOT NULL
           ORDER BY day, slot, sort_index""",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    day_buckets: dict[str, dict] = {}
    cursor = start
    while cursor < end:
        day_buckets[cursor.isoformat()] = {
            **_empty_totals(),
            "meals": 0,
            "matched_ingredients": 0,
            "total_ingredients": 0,
        }
        cursor += timedelta(days=1)
    meals_count = 0
    for meal_row in meals:
        meal = _row_dict(meal_row)
        recipe_id = meal.get("recipe_id")
        if recipe_id not in cached:
            row = conn.execute("SELECT 1 FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if row is None:
                continue
            cached[recipe_id] = nutrition_for_recipe(conn, recipe_id, overrides=overrides)
        info = cached[recipe_id]
        base = float(info["servings"] or 1) or 1.0
        try:
            meal_servings = float(meal.get("servings") or base)
        except (TypeError, ValueError):
            meal_servings = base
        if not math.isfinite(meal_servings) or meal_servings <= 0:
            meal_servings = base
        factor = meal_servings / base if base > 0 else 1.0
        if not math.isfinite(factor) or factor <= 0:
            factor = 1.0
        bucket = day_buckets.get(str(meal.get("day")))
        if bucket is None:
            continue
        for key in ("calories", "protein_g", "carbs_g", "fat_g", "cost_usd"):
            bucket[key] += _nonneg(info.get(key)) * factor
        bucket["meals"] += 1
        bucket["matched_ingredients"] += int(info["matched_ingredients"])
        bucket["total_ingredients"] += int(info["total_ingredients"])
        meals_count += 1
    days = []
    totals = _empty_totals()
    matched_total = 0
    lines_total = 0
    for iso, bucket in day_buckets.items():
        totals["calories"] += bucket["calories"]
        totals["protein_g"] += bucket["protein_g"]
        totals["carbs_g"] += bucket["carbs_g"]
        totals["fat_g"] += bucket["fat_g"]
        totals["cost_usd"] += bucket["cost_usd"]
        matched_total += bucket["matched_ingredients"]
        lines_total += bucket["total_ingredients"]
        days.append(
            {
                "date": iso,
                "calories": _round(bucket["calories"], 1),
                "protein_g": _round(bucket["protein_g"], 1),
                "carbs_g": _round(bucket["carbs_g"], 1),
                "fat_g": _round(bucket["fat_g"], 1),
                "cost_usd": _round(bucket["cost_usd"], 2),
                "meals": bucket["meals"],
            }
        )
    day_count = len(days) or 1
    totals_out = {
        "calories": _round(totals["calories"], 1),
        "protein_g": _round(totals["protein_g"], 1),
        "carbs_g": _round(totals["carbs_g"], 1),
        "fat_g": _round(totals["fat_g"], 1),
        "cost_usd": _round(totals["cost_usd"], 2),
    }
    daily_average = {
        "calories": _round(totals["calories"] / day_count, 1),
        "protein_g": _round(totals["protein_g"] / day_count, 1),
        "carbs_g": _round(totals["carbs_g"] / day_count, 1),
        "fat_g": _round(totals["fat_g"] / day_count, 1),
        "cost_usd": _round(totals["cost_usd"] / day_count, 2),
    }
    return {
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "days": days,
        "totals": totals_out,
        "daily_average": daily_average,
        "meals_count": meals_count,
        "coverage_pct": int(round((matched_total / lines_total) * 100)) if lines_total else 0,
    }


# ---------------------------------------------------------------- filters
def filter_recipes(
    conn: sqlite3.Connection,
    *,
    max_cost_per_serving: float | None = None,
    min_protein_g: float | None = None,
    max_calories: float | None = None,
    recipe_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Return recipe nutrition summaries whose per-serving values meet the limits."""
    def _limit(name: str, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
            raise HearthError("bad_query", f"{name} must be a non-negative number.")
        return float(value)

    max_cost = _limit("max_cost_per_serving", max_cost_per_serving)
    min_protein = _limit("min_protein_g", min_protein_g)
    max_cal = _limit("max_calories", max_calories)
    if recipe_ids is None:
        rows = conn.execute(
            "SELECT id FROM recipes WHERE COALESCE(is_archived, 0) = 0 ORDER BY title COLLATE NOCASE, id"
            if _has_archived_column(conn)
            else "SELECT id FROM recipes ORDER BY title COLLATE NOCASE, id"
        ).fetchall()
        ids = [str(_row_dict(row).get("id")) for row in rows]
    else:
        ids = [str(item) for item in recipe_ids if item]
    overrides = get_price_overrides(conn)
    results: list[dict] = []
    for recipe_id in ids:
        row = conn.execute("SELECT id, title FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        if row is None:
            continue
        meta = _row_dict(row)
        info = nutrition_for_recipe(conn, recipe_id, overrides=overrides)
        per = info["per_serving"]
        if max_cost is not None and per["cost_usd"] > max_cost:
            continue
        if min_protein is not None and per["protein_g"] < min_protein:
            continue
        if max_cal is not None and per["calories"] > max_cal:
            continue
        results.append(
            {
                "id": recipe_id,
                "title": meta.get("title") or info["title"],
                "per_serving": per,
                "coverage_pct": info["coverage_pct"],
                "coverage_confidence": info["coverage_confidence"],
            }
        )
        if limit is not None and len(results) >= int(limit):
            break
    return results


def _has_archived_column(conn: sqlite3.Connection) -> bool:
    try:
        return any(_row_dict(row).get("name") == "is_archived" for row in conn.execute("PRAGMA table_info(recipes)"))
    except sqlite3.Error:
        return False
