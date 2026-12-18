"""Recipe library and serving scale."""

from __future__ import annotations

import json
from uuid import uuid4

from ..importer import preview_recipe
from ..photos import prepare, safe_name, upload_file
from ..units import tidy
from .common import HearthError, _nid, _now


class RecipeMixin:

    def add_recipe(
        self,
        title: str,
        servings: int,
        minutes: int,
        lines: list[dict],
        steps: list[dict] | None = None,
        *,
        source_name: str | None = None,
        source_note: str | None = None,
        summary: str | None = None,
    ) -> dict:
        with self.lock:
            recipe_id = _nid("recipe")
            now = _now()
            source = source_name.strip() if isinstance(source_name, str) and source_name.strip() else "Your kitchen"
            note = source_note.strip() if isinstance(source_note, str) and source_note.strip() else "Added in C.H.O.W. Chart."
            blurb = summary.strip() if isinstance(summary, str) and summary.strip() else "A recipe you added."
            self.conn.execute(
                """INSERT INTO recipes (
                    id, title, spoken, summary, source_name, source_note, servings, minutes,
                    steps_json, tags, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', 'user', ?)""",
                (
                    recipe_id,
                    title,
                    title,
                    blurb,
                    source,
                    note,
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
                if line.get("match_status") == "unmatched":
                    ingredient_id = None
                    match = "unmatched"
                elif ingredient_id is None and name:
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

    def preview_import(self, source: str, body: str = "", url: str | None = None) -> dict:
        """Read-only parse. A confirm flag cannot write from here."""
        return {"preview": preview_recipe(source, body, url=url), "saved": False}

    def set_recipe_photo(self, recipe_id: str, data: bytes) -> dict:
        with self.lock:
            recipe = self.conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            encoded, ext = prepare(data)
            filename = f"{recipe_id}-{uuid4().hex[:12]}{ext}"
            if not safe_name(filename):
                raise HearthError("bad_photo", "That photo could not be named.")
            path = upload_file(self.home, filename)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(encoded)
            url = f"/api/uploads/{filename}"
            try:
                credit = "Uploaded in this kitchen."
                alt = recipe["photo_alt"] or recipe["title"]
                self.conn.execute(
                    "UPDATE recipes SET photo = ?, photo_credit = ?, photo_alt = ? WHERE id = ?",
                    (url, credit, alt, recipe_id),
                )
                self.conn.commit()
            except Exception:
                path.unlink(missing_ok=True)
                raise
            previous = recipe["photo"] or ""
            if previous.startswith("/api/uploads/"):
                old_name = previous.rsplit("/", 1)[-1]
                if safe_name(old_name) and old_name != filename:
                    upload_file(self.home, old_name).unlink(missing_ok=True)
            return {"photo": url, "state": self._state()}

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
