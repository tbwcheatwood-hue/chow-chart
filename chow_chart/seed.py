"""Sample kitchen and twelve original recipes.

The pantry is marked sample. It is not the household's real groceries.
Recipe wording is written for C.H.O.W. Chart. Photographs are other dishes,
credited in place, and are not pictures of these recipes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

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
            "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, ?, 'seed')",
            (ident, name, aisle),
        )
    for ident, ingredient_id, alias, status in ALIASES:
        conn.execute(
            "INSERT INTO aliases (id, ingredient_id, alias, status) VALUES (?, ?, ?, ?)",
            (ident, ingredient_id, alias, status),
        )
    for lot in LOTS:
        ident, ingredient_id, location, qty, unit, certainty, use_first, acquired, pack, note, _sample = lot
        conn.execute(
            """INSERT INTO lots (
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
        conn.execute(
            """INSERT INTO recipes (
                id, title, spoken, summary, source_name, source_note, servings, minutes,
                steps_json, photo, photo_credit, photo_alt, tags, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'original', ?)""",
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
            ),
        )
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
    conn.execute("INSERT INTO meta (key, value) VALUES ('initialized', '1')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('sample', '1')")
