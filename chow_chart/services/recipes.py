"""Recipe library and serving scale."""

from __future__ import annotations

import json

from ..units import tidy
from .common import HearthError, _nid, _now


class RecipeMixin:

    def add_recipe(self, title: str, servings: int, minutes: int, lines: list[dict], steps: list[dict] | None = None) -> dict:
        with self.lock:
            recipe_id = _nid("recipe")
            now = _now()
            self.conn.execute(
                """INSERT INTO recipes (
                    id, title, spoken, summary, source_name, source_note, servings, minutes,
                    steps_json, tags, created_by, created_at
                ) VALUES (?, ?, ?, ?, 'Your kitchen', 'Added in C.H.O.W. Chart.', ?, ?, ?, '', 'user', ?)""",
                (
                    recipe_id,
                    title,
                    title,
                    "A recipe you added.",
                    servings,
                    minutes,
                    json.dumps(steps or [{"text": "Cook it the way you already do.", "seconds": None}]),
                    now,
                ),
            )
            for index, line in enumerate(lines):
                name = line.get("name")
                ingredient_id = line.get("ingredient_id")
                match = "confirmed"
                if ingredient_id is None and name:
                    ingredient_id, how = self._resolve_name(name)
                    if how == "guessed":
                        ingredient_id = None
                        match = "unmatched"
                    elif ingredient_id is None:
                        match = "unmatched"
                elif ingredient_id is None:
                    match = "unmatched"
                self.conn.execute(
                    """INSERT INTO recipe_ingredients (
                        id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                    (
                        _nid("line"),
                        recipe_id,
                        ingredient_id,
                        line.get("raw") or name or "unspecified",
                        line.get("quantity"),
                        line.get("unit"),
                        match if ingredient_id else "unmatched",
                        index,
                    ),
                )
            self.conn.commit()
            return {"recipe_id": recipe_id, "state": self._state()}

    def scaled_recipe(self, recipe_id: str, servings: float) -> dict:
        with self.lock:
            recipe = self.conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            lines = []
            for line in self._rows(
                "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY sort_index",
                (recipe_id,),
            ):
                scaled = None
                if line["quantity"] is not None and recipe["servings"]:
                    scaled = tidy(float(line["quantity"]) * (float(servings) / float(recipe["servings"])))
                lines.append(
                    {
                        "raw_text": line["raw_text"],
                        "quantity": line["quantity"],
                        "scaled_quantity": scaled,
                        "unit": line["unit"],
                        "match_status": line["match_status"],
                        "optional": bool(line["optional"]),
                    }
                )
            return {"title": recipe["title"], "servings": servings, "base_servings": recipe["servings"], "lines": lines}
