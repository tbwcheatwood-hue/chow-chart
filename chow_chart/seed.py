"""Sample kitchen and twelve original recipes.

The pantry is marked sample. It is not the household's real groceries.
Recipe wording is written for C.H.O.W. Chart. Photographs are other dishes,
credited in place, and are not pictures of these recipes.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from .units import fmt_qty

_DATA = Path(__file__).resolve().parent / "data"


def _load(name: str):
    return json.loads((_DATA / name).read_text(encoding="utf-8"))


_ATMOSPHERE = _load("atmosphere.json")
# The note stays in the file. The screen only needs the picture and its credit.
ATMOSPHERE = {key: _ATMOSPHERE[key] for key in ("photo", "alt", "credit")}

INGREDIENTS = [tuple(row) for row in _load("ingredients.json")]
ALIASES = [tuple(row) for row in _load("aliases.json")]

_LOTS = _load("lots.json")
LOTS = [
    (
        lot["id"],
        lot["ingredient_id"],
        lot["location"],
        lot["quantity"],
        lot["unit"],
        lot["certainty"],
        lot["use_first"],
        lot["acquired_on"],
        lot["pack_date"],
        lot["note"],
        lot["sample"],
    )
    for lot in _LOTS
]

_RECIPES = _load("recipes.json")
_SOURCE_NAME = _RECIPES["source_name"]
_SOURCE_NOTE = _RECIPES["source_note"]
RECIPES = []
for _recipe in _RECIPES["recipes"]:
    RECIPES.append(
        {
            **{key: _recipe[key] for key in (
                "id",
                "title",
                "spoken",
                "summary",
                "minutes",
                "servings",
                "photo",
                "photo_alt",
                "photo_credit",
                "tags",
            )},
            "steps": json.dumps(_recipe["steps"]),
            "lines": [
                (
                    line["raw"],
                    line["ingredient_id"],
                    line["quantity"],
                    line["unit"],
                    line["match"],
                    line["optional"],
                )
                for line in _recipe["lines"]
            ],
        }
    )


def seed(conn) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    for ident, name, aisle in INGREDIENTS:
        conn.execute(
            "INSERT OR IGNORE INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, ?, 'seed')",
            (ident, name, aisle),
        )
    for ident, ingredient_id, alias, status in ALIASES:
        conn.execute(
            "INSERT OR IGNORE INTO aliases (id, ingredient_id, alias, status) VALUES (?, ?, ?, ?)",
            (ident, ingredient_id, alias, status),
        )
    for lot in LOTS:
        ident, ingredient_id, location, qty, unit, certainty, use_first, acquired, pack, note, _sample = lot
        conn.execute(
            """INSERT OR IGNORE INTO lots (
                id, ingredient_id, location, quantity, unit, certainty, use_first,
                acquired_on, pack_date, note, sample, active, created_at, updated_at, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?)""",
            (
                ident,
                ingredient_id,
                location,
                qty,
                unit,
                certainty,
                use_first,
                acquired,
                pack,
                note,
                now,
                now,
                "Sample",
            ),
        )
    for recipe in RECIPES:
        cursor = conn.execute(
            """INSERT OR IGNORE INTO recipes (
                id, title, spoken, summary, source_name, source_note, servings, minutes,
                steps_json, photo, photo_credit, photo_alt, tags, created_by, created_at,
                slug, description, total_minutes, source_type
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'original', ?, ?, ?, ?, 'user')""",
            (
                recipe["id"],
                recipe["title"],
                recipe["spoken"],
                recipe["summary"],
                _SOURCE_NAME,
                _SOURCE_NOTE,
                recipe["servings"],
                recipe["minutes"],
                recipe["steps"],
                recipe["photo"],
                recipe["photo_credit"],
                recipe["photo_alt"],
                recipe["tags"],
                now,
                recipe["id"],
                recipe["summary"],
                recipe["minutes"],
            ),
        )
        if cursor.rowcount == 0:
            # A recipe imported before the first launch already owns this id.
            continue
        for index, line in enumerate(recipe["lines"]):
            raw, ingredient_id, qty, unit, match, optional = line
            conn.execute(
                """INSERT INTO recipe_ingredients (
                    id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"{recipe['id']}-l{index}",
                    recipe["id"],
                    ingredient_id,
                    raw,
                    qty,
                    unit,
                    match,
                    optional,
                    index,
                ),
            )
    # Catalog files are optional. They never overwrite these twelve user rows.
    sync_catalog(conn, rebuild=False)
    from .db import rebuild_recipe_fts

    rebuild_recipe_fts(conn)
    conn.execute("INSERT INTO meta (key, value) VALUES ('initialized', '1')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('sample', '1')")


def catalog_directory() -> Path:
    """Repo-level catalog, separate from the sample kitchen in chow_chart/data."""
    checkout = Path(__file__).resolve().parents[1] / "data" / "recipes"
    if checkout.is_dir():
        return checkout
    return Path(sys.prefix) / "share" / "chow-chart" / "data" / "recipes"


def content_hash(recipe: dict) -> str:
    """sha256 of the catalog object's canonical JSON."""
    payload = json.dumps(recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sync_catalog(conn, *, rebuild: bool = True) -> None:
    """Upsert data/recipes/*.json by slug. User and imported rows are left untouched."""
    files = _catalog_files()
    if not files:
        return
    from .validate_catalog import validate_paths

    errors = validate_paths(files)
    if errors:
        raise ValueError("Catalog recipes failed validation:\n" + "\n".join(errors))
    changed = False
    kept: set[str] = set()
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    for path in files:
        for recipe in _objects_in(path):
            kept.add(str(recipe["slug"]).strip())
            if _upsert_catalog(conn, recipe, now):
                changed = True
    for row in conn.execute(
        "SELECT id, slug FROM recipes WHERE source_type = 'catalog'"
    ).fetchall():
        if row["slug"] in kept or row["id"] in kept:
            continue
        conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (row["id"],))
        conn.execute("DELETE FROM recipes WHERE id = ? AND source_type = 'catalog'", (row["id"],))
        changed = True
    if changed and rebuild:
        from .db import rebuild_recipe_fts

        rebuild_recipe_fts(conn)


def _catalog_files() -> list[Path]:
    folder = catalog_directory()
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.is_file() and path.suffix.lower() == ".json")


def _objects_in(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        recipes = data
    elif isinstance(data, dict) and isinstance(data.get("recipes"), list):
        recipes = data["recipes"]
    else:
        raise ValueError(f"{path}: expected a JSON array or an object with a recipes array")
    return [recipe for recipe in recipes if isinstance(recipe, dict)]


def _upsert_catalog(conn, recipe: dict, now: str) -> bool:
    slug = str(recipe["slug"]).strip()
    digest = content_hash(recipe)
    row = conn.execute(
        "SELECT id, source_type, content_hash FROM recipes WHERE slug = ?",
        (slug,),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT id, source_type, content_hash FROM recipes WHERE id = ?",
            (slug,),
        ).fetchone()
    if row is not None:
        if (row["source_type"] or "user") != "catalog":
            return False
        if row["content_hash"] == digest:
            return False
        _write_catalog(conn, row["id"], recipe, digest, now, existing=True)
        return True
    _write_catalog(conn, slug, recipe, digest, now, existing=False)
    return True


def _write_catalog(conn, recipe_id: str, recipe: dict, digest: str, now: str, *, existing: bool) -> None:
    description = str(recipe["description"]).strip()
    dietary = [str(tag) for tag in recipe.get("dietary_tags") or []]
    prep = int(recipe["prep_minutes"])
    cook = int(recipe["cook_minutes"])
    total = prep + cook
    photo = recipe.get("photo")
    if not isinstance(photo, str) or not photo.strip():
        photo = None
    steps = json.dumps(
        [{"text": step, "seconds": None} for step in recipe["steps"]],
        ensure_ascii=False,
    )
    storage = recipe.get("storage_notes")
    if isinstance(storage, dict):
        storage_text = json.dumps(storage, sort_keys=True, ensure_ascii=False)
    elif isinstance(storage, str):
        storage_text = storage
    else:
        storage_text = None
    fields = (
        str(recipe["title"]).strip(),
        str(recipe["title"]).strip(),
        description,
        "C.H.O.W. Chart catalog",
        "Catalog recipe",
        int(recipe["servings"]),
        total,
        steps,
        photo,
        ",".join(dietary),
        str(recipe["slug"]).strip(),
        digest,
        str(recipe.get("cuisine") or "").strip() or None,
        recipe.get("meal_type"),
        json.dumps(dietary, ensure_ascii=False),
        json.dumps(list(recipe.get("equipment") or []), ensure_ascii=False),
        prep,
        cook,
        total,
        recipe.get("difficulty"),
        recipe.get("cost_tier"),
        recipe.get("season"),
        str(recipe.get("main_protein") or "").strip() or None,
        storage_text,
        description,
    )
    if existing:
        _replace_lines(conn, recipe_id, recipe["ingredients"])
        conn.execute(
            """UPDATE recipes SET
                title = ?, spoken = ?, summary = ?, source_name = ?, source_note = ?,
                servings = ?, minutes = ?, steps_json = ?, photo = ?, tags = ?,
                slug = ?, content_hash = ?, cuisine = ?, meal_type = ?, dietary_tags = ?,
                equipment = ?, prep_minutes = ?, cook_minutes = ?, total_minutes = ?,
                difficulty = ?, cost_tier = ?, season = ?, main_protein = ?, storage_notes = ?,
                description = ?, source_type = 'catalog'
            WHERE id = ? AND source_type = 'catalog'""",
            (*fields, recipe_id),
        )
        return
    conn.execute(
        """INSERT INTO recipes (
            id, title, spoken, summary, source_name, source_note, servings, minutes,
            steps_json, photo, tags, created_by, created_at,
            slug, content_hash, cuisine, meal_type, dietary_tags, equipment,
            prep_minutes, cook_minutes, total_minutes, difficulty, cost_tier, season,
            main_protein, storage_notes, description, source_type
        ) VALUES (
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'catalog', ?,
            ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'catalog'
        )""",
        (recipe_id, *fields[:10], now, *fields[10:]),
    )
    _replace_lines(conn, recipe_id, recipe["ingredients"])


def _replace_lines(conn, recipe_id: str, ingredients: list[dict]) -> None:
    conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
    for index, line in enumerate(ingredients):
        name = " ".join(str(line["name"]).split())
        unit = str(line["unit"]).strip().lower()
        quantity = float(line["quantity"])
        ingredient_id = _ensure_ingredient(conn, name, str(line["aisle"]), "catalog")
        raw = f"{fmt_qty(quantity)} {unit if unit != 'each' else ''} {name}".strip()
        optional = 1 if line.get("optional") in (True, 1) else 0
        conn.execute(
            """INSERT INTO recipe_ingredients (
                id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
            ) VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?)""",
            (f"{recipe_id}-l{index}", recipe_id, ingredient_id, raw, quantity, unit, optional, index),
        )


def _ensure_ingredient(conn, name: str, aisle: str, created_by: str) -> str:
    found = conn.execute(
        "SELECT id FROM ingredients WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1",
        (name,),
    ).fetchone()
    if found:
        return found["id"]
    base = _ingredient_token(name)
    candidate = base
    number = 2
    while True:
        taken = conn.execute("SELECT name FROM ingredients WHERE id = ?", (candidate,)).fetchone()
        if taken is None:
            break
        if taken["name"].casefold() == name.casefold():
            return candidate
        candidate = f"{base}-{number}"
        number += 1
    conn.execute(
        "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, ?, ?)",
        (candidate, name, aisle, created_by),
    )
    return candidate


def _ingredient_token(name: str) -> str:
    from .validate_catalog import normalize_title

    token = re.sub(r"[^a-z0-9]+", "-", normalize_title(name)).strip("-")
    return token or "ingredient"
