"""Import a batch of recipes into a local kitchen. Nothing here uses the network.

Accepted shapes: a JSON array, JSONL, a JSON-LD @graph of Schema.org Recipes,
or a CSV with title and ingredients columns. Rows are stored as source_type
'imported' and never replace a user recipe.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from .db import connect, rebuild_recipe_fts
from .importer import _duration_seconds, _instruction_steps, _is_recipe, _parse_line
from .units import KNOWN_UNITS, fmt_qty
from .validate_catalog import normalize_title

CHUNK = 200

_AISLE_PATTERNS = (
    ("frozen", re.compile(r"\bfrozen\b", re.IGNORECASE)),
    (
        "meat_seafood",
        re.compile(
            r"\b(chicken|beef|pork|lamb|turkey|fish|salmon|shrimp|prawns?|tuna|bacon|sausage|cod|meat|steak|mince)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "dairy_eggs",
        re.compile(
            r"\b(milk|cheese|yogurt|yoghurt|butter|eggs?|cream|feta|parmesan|mozzarella|ghee)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "bakery",
        re.compile(r"\b(bread|tortillas?|buns?|rolls?|pita|baguette|naan)\b", re.IGNORECASE),
    ),
    (
        "grains_pasta",
        re.compile(
            r"\b(rice|pasta|noodles?|oats?|quinoa|flour|couscous|barley|spaghetti|macaroni|breadcrumbs?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "canned_jarred",
        re.compile(r"\b(broth|stock|canned|passata|jam|pickle|olives|tomato sauce)\b", re.IGNORECASE),
    ),
    (
        "spices",
        re.compile(
            r"\b(salt|black pepper|white pepper|peppercorns?|cumin|paprika|oregano|cinnamon|turmeric|"
            r"chili flakes?|chilli flakes?|spice|sesame|thyme|rosemary|nutmeg|cayenne)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "produce",
        re.compile(
            r"\b(lettuce|spinach|onions?|garlic|lemons?|limes?|tomatoes?|potatoes?|carrots?|apples?|"
            r"cilantro|parsley|ginger|cucumbers?|kale|broccoli|mushrooms?|avocados?|celery|zucchini|"
            r"cabbage|peppers?|scallions?|shallots?|herbs?|eggplant)\b",
            re.IGNORECASE,
        ),
    ),
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import recipes into a C.H.O.W. Chart profile.")
    parser.add_argument("file", type=Path, help="JSON, JSONL, JSON-LD, or CSV")
    parser.add_argument("--home", type=Path, required=True, help="Profile directory")
    parser.add_argument("--progress", action="store_true", help="Print a count after each committed chunk")
    args = parser.parse_args(argv)

    def report(imported_count: int, skipped_count: int, _errors: list[str]) -> None:
        print(f"progress: imported {imported_count}, skipped {skipped_count}", file=sys.stderr)

    try:
        imported, skipped, errors = import_path(args.file, args.home, progress=report if args.progress else None)
    except (OSError, UnicodeError, ValueError, csv.Error, json.JSONDecodeError) as exc:
        print(exc)
        return 1
    for error in errors:
        print(error)
    print(f"imported {imported}, skipped {skipped}")
    return 1 if errors else 0


def import_path(path: Path, home: Path, progress=None) -> tuple[int, int, list[str]]:
    conn = connect(Path(home) / "chow-chart.db")
    imported = 0
    skipped = 0
    pending = 0
    errors: list[str] = []
    try:
        catalog_slugs, all_slugs, ids, keys = _existing_index(conn)
        seen_keys: set[tuple[str, str]] = set()
        now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        for record in iter_records(Path(path)):
            if record.get("error"):
                errors.append(record["error"])
                continue
            decision = _place(record, catalog_slugs, all_slugs, ids, keys, seen_keys)
            if decision is None:
                skipped += 1
                continue
            slug, recipe_id = decision
            _insert_imported(conn, recipe_id, slug, record, now)
            all_slugs.add(slug)
            ids.add(recipe_id)
            seen_keys.add(_key(record))
            keys.add(_key(record))
            imported += 1
            pending += 1
            if pending >= CHUNK:
                rebuild_recipe_fts(conn)
                conn.commit()
                pending = 0
                if progress:
                    progress(imported, skipped, list(errors))
        if pending:
            rebuild_recipe_fts(conn)
            conn.commit()
            if progress:
                progress(imported, skipped, list(errors))
    finally:
        conn.close()
    return imported, skipped, errors


def iter_records(path: Path):
    """Yield records one at a time so large JSONL, CSV, and JSON arrays stay bounded."""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            yield from _iter_csv(stream)
        return
    with path.open(encoding="utf-8-sig") as stream:
        prefix = stream.read(4096)
        stripped = prefix.lstrip()
        if not stripped:
            return
        first = stripped[0]
        stream.seek(0)
        if first == "[":
            for item in _stream_json_array(stream):
                yield _coerce(item, "record")
            return
        if first != "{":
            yield from _iter_jsonl(stream)
            return
        first_line = stream.readline()
        looks_like_line = False
        if first_line.strip():
            try:
                parsed_line = json.loads(first_line)
                looks_like_line = isinstance(parsed_line, dict)
            except json.JSONDecodeError:
                looks_like_line = False
        if looks_like_line:
            rest = stream.read()
            if not rest.strip():
                yield from _from_json_document(parsed_line)
                return
            stream.seek(0)
            yield from _iter_jsonl(stream)
            return
        text = prefix + stream.read()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            yield from _iter_jsonl(io.StringIO(text))
            return
        yield from _from_json_document(data)


def _stream_json_array(stream):
    decoder = json.JSONDecoder()
    buf = ""
    index = 0
    eof = False

    def more() -> bool:
        nonlocal buf, index, eof
        chunk = stream.read(65536)
        if not chunk:
            eof = True
            return False
        buf = buf[index:] + chunk
        index = 0
        return True

    def skip_space() -> None:
        nonlocal index
        while True:
            while index < len(buf) and buf[index].isspace():
                index += 1
            if index < len(buf) or not more():
                return

    skip_space()
    if index >= len(buf) or buf[index] != "[":
        raise ValueError("Expected a JSON array.")
    index += 1
    first = True
    while True:
        skip_space()
        if index < len(buf) and buf[index] == "]":
            index += 1
            break
        if not first:
            if index >= len(buf) or buf[index] != ",":
                raise ValueError("Expected a comma between JSON array items.")
            index += 1
            skip_space()
        while True:
            try:
                value, end = decoder.raw_decode(buf, index)
            except json.JSONDecodeError:
                if more():
                    continue
                raise ValueError("The JSON array is not complete or is not valid JSON.") from None
            index = end
            break
        yield value
        first = False
    skip_space()
    if index < len(buf):
        raise ValueError("Unexpected text after the JSON array.")


def _iter_jsonl(stream):
    for number, line in enumerate(stream, start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            yield {"error": f"line {number}: invalid JSON"}
            continue
        if isinstance(item, dict) and isinstance(item.get("@graph"), list):
            found: list[dict] = []
            _collect_schema(item, found)
            for recipe in found:
                yield _from_schema(recipe)
            continue
        yield _coerce(item, f"line {number}")


def load_records(path: Path) -> tuple[list[dict], list[str]]:
    records: list[dict] = []
    errors: list[str] = []
    for item in iter_records(Path(path)):
        if item.get("error"):
            errors.append(item["error"])
        else:
            records.append(item)
    return records, errors


def aisle_for(name: str) -> str:
    text = name or ""
    for aisle, pattern in _AISLE_PATTERNS:
        if pattern.search(text):
            return aisle
    return "pantry"


def ingredient_fingerprint(names: list[str]) -> str:
    return "|".join(sorted(token for token in (normalize_title(name) for name in names) if token))


def _from_json_document(data) -> list[dict]:
    if isinstance(data, list):
        return [_coerce(item, "record") for item in data]
    if isinstance(data, dict) and isinstance(data.get("recipes"), list) and not _is_recipe(data):
        return [_coerce(item, "record") for item in data["recipes"]]
    found: list[dict] = []
    _collect_schema(data, found)
    if found:
        return [_from_schema(item) for item in found]
    if isinstance(data, dict):
        return [_coerce(data, "record")]
    return [{"error": "That file did not contain recipes."}]


def _from_jsonl(text: str) -> tuple[list[dict], list[str]]:
    records = []
    errors = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            errors.append(f"line {number}: invalid JSON")
            continue
        if isinstance(item, dict) and isinstance(item.get("@graph"), list):
            found: list[dict] = []
            _collect_schema(item, found)
            records.extend(_from_schema(recipe) for recipe in found)
            continue
        records.append(_coerce(item, f"line {number}"))
    return records, errors


def _from_csv(text: str) -> list[dict]:
    return list(_iter_csv(io.StringIO(text)))


def _iter_csv(stream):
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise ValueError("CSV needs a header row with title and ingredients columns.")
    title_key = _column(reader.fieldnames, "title", "name")
    ingredient_key = _column(reader.fieldnames, "ingredients", "ingredient")
    if not title_key or not ingredient_key:
        raise ValueError("CSV needs a header row with title and ingredients columns.")
    description_key = _column(reader.fieldnames, "description", "summary")
    steps_key = _column(reader.fieldnames, "steps", "instructions", "directions")
    servings_key = _column(reader.fieldnames, "servings", "yield")
    for number, row in enumerate(reader, start=2):
        title = (row.get(title_key) or "").strip()
        blob = row.get(ingredient_key) or ""
        yield _plain_record(
            title,
            _split_ingredients(blob),
            description=(row.get(description_key) or "").strip() if description_key else "",
            steps=_split_steps(row.get(steps_key) or "") if steps_key else [],
            servings=_servings_value(row.get(servings_key)) if servings_key else 4,
            locator=f"row {number}",
        )


def _coerce(item, locator: str) -> dict:
    if not isinstance(item, dict):
        return {"error": f"{locator}: recipe must be an object"}
    if _is_recipe(item) or "recipeIngredient" in item:
        return _from_schema(item)
    title = item.get("title") or item.get("name") or ""
    raw_ingredients = item.get("ingredients") or item.get("recipeIngredient") or []
    if isinstance(raw_ingredients, str):
        ingredients = _split_ingredients(raw_ingredients)
    elif isinstance(raw_ingredients, list):
        ingredients = raw_ingredients
    else:
        ingredients = []
    steps = item.get("steps") or item.get("instructions") or item.get("recipeInstructions") or []
    return _plain_record(
        str(title).strip(),
        ingredients,
        description=str(item.get("description") or item.get("summary") or "").strip(),
        steps=steps,
        servings=_servings_value(item.get("servings") if item.get("servings") is not None else item.get("recipeYield")),
        prep=_optional_int(item.get("prep_minutes")),
        cook=_optional_int(item.get("cook_minutes")),
        minutes=_optional_int(item.get("minutes") if item.get("minutes") is not None else item.get("total_minutes")),
        locator=locator,
    )


def _from_schema(recipe: dict) -> dict:
    steps = [step["text"] for step in _instruction_steps(recipe.get("recipeInstructions")) if step.get("text")]
    parsed_steps = _instruction_steps(recipe.get("recipeInstructions"))
    prep = _minutes_of(recipe.get("prepTime"))
    cook = _minutes_of(recipe.get("cookTime"))
    total = None
    if prep or cook:
        total = (prep or 0) + (cook or 0)
    if not total:
        seconds = _duration_seconds(recipe.get("totalTime"))
        if seconds:
            total = max(int(round(seconds / 60)), 1)
    if not total:
        counted = sum(step.get("seconds") or 0 for step in parsed_steps)
        total = max(int(round(counted / 60)), 1) if counted else None
    author = recipe.get("author")
    source = author if isinstance(author, str) and author.strip() else "Imported recipe"
    if isinstance(author, dict) and isinstance(author.get("name"), str):
        source = author["name"].strip() or source
    if isinstance(author, list):
        for item in author:
            if isinstance(item, str) and item.strip():
                source = item.strip()
                break
            if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                source = item["name"].strip()
                break
    return _plain_record(
        str(recipe.get("name") or "").strip(),
        list(recipe.get("recipeIngredient") or []),
        description=str(recipe.get("description") or "").strip(),
        steps=steps,
        servings=_servings_value(recipe.get("recipeYield")),
        prep=prep,
        cook=cook,
        minutes=total,
        source_name=source,
        locator=str(recipe.get("name") or "recipe"),
    )


def _plain_record(
    title: str,
    ingredients,
    *,
    description: str,
    steps,
    servings: int,
    locator: str,
    prep: int | None = None,
    cook: int | None = None,
    minutes: int | None = None,
    source_name: str = "Imported recipe",
) -> dict:
    if not title:
        return {"error": f"{locator}: title is required"}
    parsed = [_ingredient(item) for item in ingredients]
    parsed = [item for item in parsed if item["name"]]
    step_text = _step_strings(steps)
    total = minutes if isinstance(minutes, int) and minutes > 0 else None
    if total is None and ((prep or 0) + (cook or 0)) > 0:
        total = (prep or 0) + (cook or 0)
    if total is None:
        total = 20
    return {
        "title": title,
        "description": description,
        "ingredients": parsed,
        "steps": step_text,
        "servings": servings if isinstance(servings, int) and servings > 0 else 4,
        "prep_minutes": prep,
        "cook_minutes": cook,
        "minutes": total,
        "source_name": source_name or "Imported recipe",
    }


def _ingredient(item) -> dict:
    if isinstance(item, str):
        parsed = _parse_line(item)
        name = str(parsed.get("name") or "").strip()
        unit = parsed.get("unit")
        quantity = parsed.get("quantity")
        matched = (
            parsed.get("match_status") == "parsed"
            and isinstance(unit, str)
            and unit in KNOWN_UNITS
            and isinstance(quantity, (int, float))
            and not isinstance(quantity, bool)
            and quantity > 0
        )
        return {
            "name": name,
            "raw": parsed.get("raw") or item.strip(),
            "quantity": float(quantity) if matched else None,
            "unit": unit if matched else None,
            "optional": False,
        }
    if isinstance(item, dict):
        name = str(item.get("name") or item.get("text") or "").strip()
        unit = item.get("unit")
        unit_name = unit.strip().lower() if isinstance(unit, str) else ""
        quantity = _positive(item.get("quantity"))
        matched = bool(quantity and unit_name in KNOWN_UNITS)
        raw = str(item.get("raw") or "").strip()
        if not raw:
            raw = f"{fmt_qty(quantity)} {unit_name} {name}".strip() if matched else name
        return {
            "name": name,
            "raw": raw,
            "quantity": quantity if matched else None,
            "unit": unit_name if matched else None,
            "optional": item.get("optional") in (True, 1),
        }
    return {"name": "", "raw": "", "quantity": None, "unit": None, "optional": False}


def _positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str):
        try:
            number = float(Fraction(value.strip()))
        except (ValueError, ZeroDivisionError):
            return None
        return number if number > 0 else None
    return None


def _step_strings(steps) -> list[str]:
    if isinstance(steps, str):
        return [part.strip() for part in re.split(r"\n+", steps) if part.strip()]
    if not isinstance(steps, list):
        return []
    texts = []
    for step in steps:
        if isinstance(step, str) and step.strip():
            texts.append(step.strip())
        elif isinstance(step, dict):
            text = step.get("text") or step.get("name")
            if isinstance(text, str) and text.strip():
                texts.append(text.strip())
    return texts


def _split_ingredients(blob: str) -> list[str]:
    text = blob.replace("\r\n", "\n").strip()
    if not text:
        return []
    if "\n" in text:
        parts = text.splitlines()
    elif "|" in text:
        parts = text.split("|")
    elif ";" in text:
        parts = text.split(";")
    else:
        parts = text.split(",")
    return [part.strip() for part in parts if part.strip()]


def _split_steps(blob: str) -> list[str]:
    text = blob.replace("\r\n", "\n").strip()
    if not text:
        return []
    if "\n" in text:
        parts = text.splitlines()
    elif "|" in text:
        parts = text.split("|")
    else:
        parts = text.split(";")
    return [part.strip() for part in parts if part.strip()]


def _servings_value(value) -> int:
    if isinstance(value, bool) or value is None or value == "":
        return 4
    if isinstance(value, (int, float)) and value > 0:
        return max(int(value), 1)
    if isinstance(value, list):
        for item in value:
            found = _servings_value(item)
            if found:
                return found
        return 4
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            return max(int(match.group(0)), 1)
    return 4


def _optional_int(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _minutes_of(value) -> int | None:
    seconds = _duration_seconds(value)
    if seconds is None:
        return None
    return max(int(round(seconds / 60)), 0)


def _collect_schema(node, found: list[dict]) -> None:
    if isinstance(node, list):
        for item in node:
            _collect_schema(item, found)
        return
    if not isinstance(node, dict):
        return
    if _is_recipe(node):
        found.append(node)
        return
    for value in node.values():
        if isinstance(value, (dict, list)):
            _collect_schema(value, found)


def _column(fieldnames, *options: str) -> str | None:
    lookup = {(name or "").strip().lower(): name for name in fieldnames if name}
    for option in options:
        if option in lookup:
            return lookup[option]
    return None


def _existing_index(conn):
    catalog_slugs: set[str] = set()
    all_slugs: set[str] = set()
    ids: set[str] = set()
    names: dict[str, list[str]] = {}
    rows = conn.execute(
        """SELECT recipes.id, recipes.slug, recipes.title, recipes.source_type,
                  COALESCE(ingredients.name, recipe_ingredients.raw_text) AS ingredient_name
           FROM recipes
           LEFT JOIN recipe_ingredients ON recipe_ingredients.recipe_id = recipes.id
           LEFT JOIN ingredients ON ingredients.id = recipe_ingredients.ingredient_id
           ORDER BY recipes.id, recipe_ingredients.sort_index, recipe_ingredients.id"""
    )
    meta: dict[str, tuple] = {}
    for row in rows:
        meta[row["id"]] = (row["slug"], row["title"], row["source_type"])
        ids.add(row["id"])
        if row["slug"]:
            all_slugs.add(row["slug"])
        if row["source_type"] == "catalog" and row["slug"]:
            catalog_slugs.add(row["slug"])
        if row["ingredient_name"]:
            names.setdefault(row["id"], []).append(row["ingredient_name"])
        else:
            names.setdefault(row["id"], [])
    keys: set[tuple[str, str]] = set()
    for recipe_id, (slug, title, source_type) in meta.items():
        if source_type in {"catalog", "imported"}:
            keys.add((normalize_title(title or ""), ingredient_fingerprint(names.get(recipe_id, []))))
    return catalog_slugs, all_slugs, ids, keys


def _key(record: dict) -> tuple[str, str]:
    return (
        normalize_title(record["title"]),
        ingredient_fingerprint([item["name"] for item in record["ingredients"]]),
    )


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalize_title(title)).strip("-")
    return (slug or "recipe")[:80]


def _place(record, catalog_slugs, all_slugs, ids, keys, seen_keys):
    key = _key(record)
    base = _slugify(record["title"])
    if key in seen_keys or key in keys or base in catalog_slugs:
        return None
    slug = base
    if slug in all_slugs:
        suffix = hashlib.sha256(key[1].encode("utf-8")).hexdigest()[:8]
        slug = f"{base}-{suffix}"[:80]
        if slug in all_slugs or slug in catalog_slugs:
            return None
    recipe_id = slug if slug not in ids else f"imported-{slug}"
    if recipe_id in ids:
        return None
    return slug, recipe_id


def _insert_imported(conn, recipe_id: str, slug: str, record: dict, now: str) -> None:
    steps = record["steps"] or ["Cook it the way the source describes."]
    steps_json = json.dumps([{"text": step, "seconds": None} for step in steps], ensure_ascii=False)
    description = record["description"] or "Imported recipe."
    digest = hashlib.sha256(
        json.dumps(
            {
                "title": record["title"],
                "ingredients": [
                    {"name": item["name"], "quantity": item["quantity"], "unit": item["unit"]}
                    for item in record["ingredients"]
                ],
                "steps": steps,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    conn.execute(
        """INSERT INTO recipes (
            id, title, spoken, summary, source_name, source_note, servings, minutes,
            steps_json, tags, created_by, created_at,
            slug, source_type, content_hash, description, prep_minutes, cook_minutes, total_minutes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', 'imported', ?, ?, 'imported', ?, ?, ?, ?, ?)""",
        (
            recipe_id,
            record["title"],
            record["title"],
            description,
            record["source_name"],
            "Imported from a file.",
            int(record["servings"]),
            int(record["minutes"]),
            steps_json,
            now,
            slug,
            digest,
            description,
            record["prep_minutes"],
            record["cook_minutes"],
            int(record["minutes"]),
        ),
    )
    for index, item in enumerate(record["ingredients"]):
        name = item["name"]
        # Known units keep their quantity. Anything else stays unmatched and is not turned into grams.
        matched = bool(item["unit"] in KNOWN_UNITS and item["quantity"])
        ingredient_id = _ensure_ingredient(conn, name, aisle_for(name))
        raw = item["raw"] or name
        conn.execute(
            """INSERT INTO recipe_ingredients (
                id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                f"{recipe_id}-l{index}",
                recipe_id,
                ingredient_id,
                raw,
                item["quantity"] if matched else None,
                item["unit"] if matched else None,
                "confirmed" if matched else "unmatched",
                1 if item["optional"] else 0,
                index,
            ),
        )


def _ensure_ingredient(conn, name: str, aisle: str) -> str:
    cleaned = " ".join(name.split())
    found = conn.execute(
        "SELECT id FROM ingredients WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (cleaned,),
    ).fetchone()
    if found:
        return found["id"]
    base = re.sub(r"[^a-z0-9]+", "-", normalize_title(cleaned)).strip("-") or "ingredient"
    candidate = base
    number = 2
    while True:
        taken = conn.execute("SELECT name FROM ingredients WHERE id = ?", (candidate,)).fetchone()
        if taken is None:
            break
        if taken["name"].casefold() == cleaned.casefold():
            return candidate
        candidate = f"{base}-{number}"
        number += 1
    conn.execute(
        "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, ?, 'import')",
        (candidate, cleaned, aisle),
    )
    return candidate


if __name__ == "__main__":
    sys.exit(main())
