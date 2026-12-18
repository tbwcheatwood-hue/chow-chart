"""Use cases over one database. Screens call this; they do not keep a second pantry."""

from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .db import connect
from .engine import classify_recipe, meal_key, project, rank_today
from .services.search import recipe_facets as _recipe_facets
from .services.search import search_recipes as _search_recipes
from .seed import ATMOSPHERE, seed
from .services.common import (
    AISLE_ORDER,
    LOCATIONS,
    HearthError,
    _amount_label,
    _now,
    _on_hand_note,
    sunday_on_or_before,
)
from .services.pantry import PantryMixin
from .services.planner import PlannerMixin
from .services.recipes import RecipeMixin
from .services.shopping import ShoppingMixin
from .units import KNOWN_UNITS, fmt_qty, tidy

__all__ = ["Hearth", "HearthError"]


class Hearth(PantryMixin, RecipeMixin, PlannerMixin, ShoppingMixin):

    def __init__(self, home: str | Path, *, seed_demo: bool = True):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.db_path = self.home / "chow-chart.db"
        self.lock = threading.RLock()
        self.conn = connect(self.db_path)
        if seed_demo:
            with self.lock:
                self._ensure_seed()

    def close(self) -> None:
        self.conn.close()

    def reopen(self) -> None:
        self.conn.close()
        self.conn = connect(self.db_path)

    def _meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _ensure_seed(self) -> None:
        if self._meta("initialized") == "1":
            return
        with self.conn:
            seed(self.conn)
            start = sunday_on_or_before(date.today()).isoformat()
            self._set_meta("week_start", start)
            self._set_meta("exclusions", "[]")

    def _rows(self, sql: str, args=()) -> list[dict]:
        return [dict(row) for row in self.conn.execute(sql, args)]

    def _ingredients(self) -> list[dict]:
        items = self._rows("SELECT * FROM ingredients ORDER BY name")
        packages: dict[str, dict] = {}
        for row in self._rows("SELECT * FROM ingredient_packages"):
            packages.setdefault(row["ingredient_id"], {})[row["unit"]] = row["grams"]
        for item in items:
            item["packages"] = packages.get(item["id"], {})
        return items

    def _lots(self, active_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM lots"
        if active_only:
            sql += " WHERE active = 1"
        return self._rows(sql + " ORDER BY acquired_on, id")

    def _has_column(self, table: str, column: str) -> bool:
        return any(row[1] == column for row in self.conn.execute(f"PRAGMA table_info({table})"))

    def _recipes(self) -> list[dict]:
        # Weekly suggestions and the household library stay off the catalog table scan.
        if self._has_column("recipes", "source_type"):
            return self._rows(
                """SELECT * FROM recipes
                   WHERE COALESCE(LOWER(source_type), '') NOT IN ('catalog', 'imported')
                      OR id IN (SELECT recipe_id FROM meals WHERE recipe_id IS NOT NULL)
                   ORDER BY title"""
            )
        return self._rows("SELECT * FROM recipes ORDER BY title")

    def _recipe_ingredients(self) -> list[dict]:
        if self._has_column("recipes", "source_type"):
            return self._rows(
                """SELECT recipe_ingredients.*
                   FROM recipe_ingredients
                   JOIN recipes ON recipes.id = recipe_ingredients.recipe_id
                   WHERE COALESCE(LOWER(recipes.source_type), '') NOT IN ('catalog', 'imported')
                      OR recipes.id IN (SELECT recipe_id FROM meals WHERE recipe_id IS NOT NULL)
                   ORDER BY recipe_ingredients.recipe_id, recipe_ingredients.sort_index"""
            )
        return self._rows("SELECT * FROM recipe_ingredients ORDER BY recipe_id, sort_index")

    def _meals(self) -> list[dict]:
        return self._rows("SELECT * FROM meals")

    def _portions(self) -> list[dict]:
        return self._rows("SELECT * FROM portions")

    def _week_bounds(self) -> tuple[str, str]:
        start = self._meta("week_start")
        if not start:
            start = sunday_on_or_before(date.today()).isoformat()
            self._set_meta("week_start", start)
        end = (date.fromisoformat(start) + timedelta(days=7)).isoformat()
        return start, end

    def _exclusions(self) -> list[str]:
        raw = self._meta("exclusions") or "[]"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = []
        return [str(item) for item in data]

    def _world(self, *, week_only: bool = True) -> dict:
        meals = self._meals()
        if week_only:
            start, end = self._week_bounds()
            meals = [meal for meal in meals if start <= meal["day"] < end]
        return {
            "ingredients": self._ingredients(),
            "lots": self._lots(active_only=True),
            "recipes": self._recipes(),
            "recipe_ingredients": self._recipe_ingredients(),
            "meals": meals,
            "portions": self._portions(),
        }

    def _resolve_name(self, name: str) -> tuple[str | None, str]:
        cleaned = name.strip().lower()
        row = self.conn.execute("SELECT id FROM ingredients WHERE lower(name) = ?", (cleaned,)).fetchone()
        if row:
            return row["id"], "name"
        alias = self.conn.execute(
            "SELECT ingredient_id, status FROM aliases WHERE lower(alias) = ?",
            (cleaned,),
        ).fetchone()
        if not alias:
            return None, "new"
        if alias["status"] != "confirmed":
            return alias["ingredient_id"], "guessed"
        return alias["ingredient_id"], "alias"

    def _project_current(self) -> tuple[dict, dict]:
        world = self._world()
        return world, project(world)

    def _lot_detail(self, lot: dict, name: str) -> str:
        if lot["certainty"] == "unknown" or lot["quantity"] is None:
            return "Amount unknown"
        prefix = "About " if lot["certainty"] == "estimate" else ""
        return f"{prefix}{fmt_qty(lot['quantity'])} {lot['unit']}"

    def state(self) -> dict:
        with self.lock:
            return self._state()

    def _state(self) -> dict:
        world = self._world()
        proj = project(world)
        self._reconcile(proj)
        self.conn.commit()
        start, end = self._week_bounds()
        exclusions = set(self._exclusions())
        planned_ids = {
            meal["recipe_id"]
            for meal in world["meals"]
            if meal.get("recipe_id") and not meal.get("consumes_portion_id") and meal["status"] != "skipped"
        }
        ranked = rank_today(world, exclusions, planned_ids, conn=self.conn)
        ingredients = {item["id"]: item for item in world["ingredients"]}
        recipes = {item["id"]: item for item in world["recipes"]}
        undo = self.conn.execute("SELECT label FROM undo_plan WHERE id = 1").fetchone()
        today = date.today().isoformat()
        classified = {item["recipe"]["id"]: item for item in ranked["classified"]}

        def recipe_brief(info: dict, detail: str) -> dict:
            recipe = info["recipe"]
            return {
                "recipe_id": recipe["id"],
                "title": recipe["title"],
                "minutes": recipe["minutes"],
                "servings": recipe["servings"],
                "reason": info["reason"] or detail,
                "photo": recipe.get("photo"),
                "photo_alt": recipe.get("photo_alt"),
            }

        can_cook = []
        missing = []
        planned = []
        excluded = 0
        for info in ranked["classified"]:
            if info["state"] == "excluded":
                excluded += 1
                continue
            if info["planned"]:
                planned.append(recipe_brief(info, "Already on this week."))
            elif info["state"] == "can_cook_now":
                can_cook.append(recipe_brief(info, info["reason"]))
            else:
                detail = "Missing ingredients"
                if any(line.get("status") == "unknown" for line in info["lines"]):
                    detail = "Amount unknown"
                elif any(line.get("status") == "incompatible" for line in info["lines"]):
                    detail = "Units cannot be compared"
                elif any(line.get("status") == "unmatched" and not line.get("optional") for line in info["lines"]):
                    detail = "Ingredient not matched"
                missing.append(recipe_brief(info, detail))

        use_first = []
        pantry = {"fridge": [], "freezer": [], "cupboard": []}
        for lot in self._lots(active_only=True):
            ingredient = ingredients.get(lot["ingredient_id"])
            if not ingredient:
                continue
            card = {
                "id": lot["id"],
                "ingredient_id": lot["ingredient_id"],
                "name": ingredient["name"],
                "location": lot["location"],
                "quantity": lot["quantity"],
                "unit": lot["unit"],
                "certainty": lot["certainty"],
                "use_first": bool(lot["use_first"]),
                "sample": bool(lot["sample"]),
                "label": lot.get("label"),
                "detail": self._lot_detail(lot, ingredient["name"]),
                "pack_date": lot.get("pack_date"),
                "note": lot.get("note"),
                "aisle": ingredient["aisle"],
            }
            pantry[lot["location"]].append(card)
            if lot["use_first"] and lot["certainty"] != "unknown" and (lot["quantity"] or 0) > 0 or (
                lot["use_first"] and lot["certainty"] == "unknown"
            ):
                use_first.append(card)
        for group in pantry.values():
            group.sort(key=lambda item: (not item["use_first"], item["name"]))

        portions = {p["id"]: p for p in world["portions"]}
        meals_out = []
        for meal in sorted(world["meals"], key=meal_key):
            recipe = recipes.get(meal.get("recipe_id") or "")
            projected = proj["by_meal"].get(meal["id"], {})
            from_label = None
            if meal.get("consumes_portion_id"):
                portion = portions.get(meal["consumes_portion_id"])
                if portion:
                    source = next((m for m in world["meals"] if m["id"] == portion["source_meal_id"]), None)
                    if source is None:
                        source_row = self.conn.execute("SELECT * FROM meals WHERE id = ?", (portion["source_meal_id"],)).fetchone()
                        source = dict(source_row) if source_row else None
                    if source:
                        from_label = f"From {source['spoken']}"
            produces = []
            for portion in world["portions"]:
                if portion["source_meal_id"] == meal["id"] and portion["status"] != "void":
                    target = next((m for m in world["meals"] if m["id"] == portion.get("allocated_meal_id")), None)
                    produces.append(
                        {
                            "portion_id": portion["id"],
                            "kind": portion["kind"],
                            "servings": portion["servings"],
                            "status": portion["status"],
                            "to_meal_id": portion.get("allocated_meal_id"),
                            "to_label": target["title"] if target else None,
                        }
                    )
            produce_label = None
            if produces and produces[0]["to_label"]:
                produce_label = f"One portion set aside → {produces[0]['to_label']}"
            elif produces:
                produce_label = "One portion set aside, not placed yet"
            meals_out.append(
                {
                    "id": meal["id"],
                    "recipe_id": meal.get("recipe_id"),
                    "title": meal["title"],
                    "spoken": meal["spoken"],
                    "day": meal["day"],
                    "slot": meal["slot"],
                    "sort_index": meal["sort_index"],
                    "servings": meal["servings"],
                    "leftover_servings": meal["leftover_servings"],
                    "pinned": bool(meal["pinned"]),
                    "status": meal["status"],
                    "photo": recipe.get("photo") if recipe else None,
                    "photo_credit": recipe.get("photo_credit") if recipe else None,
                    "photo_alt": recipe.get("photo_alt") if recipe else None,
                    "minutes": recipe.get("minutes") if recipe else None,
                    "projection_status": projected.get("status") or meal["status"],
                    "summary": projected.get("summary") or "",
                    "shortages": projected.get("shortages") or [],
                    "conflict": projected.get("conflict"),
                    "consumes_portion_id": meal.get("consumes_portion_id"),
                    "cook_event_id": meal.get("cook_event_id"),
                    "from_label": from_label,
                    "produces_label": produce_label,
                    "prep": meal["slot"] == "prep",
                }
            )

        days = []
        cursor = date.fromisoformat(start)
        for _ in range(7):
            iso = cursor.isoformat()
            days.append(
                {
                    "date": iso,
                    "label": cursor.strftime("%A"),
                    "short": cursor.strftime("%a %-d") if hasattr(cursor, "strftime") else iso,
                    "day_num": cursor.day,
                    "is_today": iso == today,
                    "meals": [meal for meal in meals_out if meal["day"] == iso],
                }
            )
            cursor += timedelta(days=1)
        # Portable day label without %-d (Windows-incompatible, and we claim Linux, but keep it simple).
        for day in days:
            parsed = date.fromisoformat(day["date"])
            day["short"] = f"{parsed.strftime('%a')} {parsed.day}"

        recipe_cards = []
        for recipe in world["recipes"]:
            info = classified.get(recipe["id"])
            if info is None:
                info = classify_recipe(world, recipe, exclusions)
                info["recipe"] = recipe
                info["planned"] = recipe["id"] in planned_ids
            try:
                steps = json.loads(recipe["steps_json"])
            except json.JSONDecodeError:
                steps = []
            recipe_cards.append(
                {
                    "id": recipe["id"],
                    "title": recipe["title"],
                    "spoken": recipe["spoken"],
                    "summary": recipe["summary"],
                    "source_name": recipe["source_name"],
                    "source_note": recipe["source_note"],
                    "servings": recipe["servings"],
                    "minutes": recipe["minutes"],
                    "photo": recipe.get("photo"),
                    "photo_credit": recipe.get("photo_credit"),
                    "photo_alt": recipe.get("photo_alt"),
                    "tags": recipe.get("tags") or "",
                    "created_by": recipe["created_by"],
                    "steps": steps,
                    "availability": info["state"] if not info["planned"] else "planned",
                    "reason": info["reason"],
                    "lines": info["lines"],
                }
            )

        shop_items = self._rows("SELECT * FROM shop_items ORDER BY aisle, origin, label")
        aisles: dict[str, list] = {}
        for item in shop_items:
            try:
                causes = json.loads(item["causes_json"] or "[]")
            except json.JSONDecodeError:
                causes = []
            card = {
                "id": item["id"],
                "origin": item["origin"],
                "manual": item["origin"] == "manual",
                "ingredient_id": item.get("ingredient_id"),
                "label": item["label"],
                "aisle": item["aisle"],
                "amount_needed": item["amount_needed"],
                "unit": item.get("unit"),
                "amount_label": _amount_label(item),
                "on_hand_note": item.get("on_hand_note") or "",
                "checked": bool(item["checked"]),
                "package_note": item.get("package_note") or "",
                "estimate": bool(item["estimate"]),
                "causes": [
                    {
                        "meal_id": cause.get("meal_id"),
                        "title": cause.get("title"),
                        "day": cause.get("day"),
                        "slot": cause.get("slot"),
                        "short_label": f"{fmt_qty(cause.get('short_qty'))} {item.get('unit') or ''}".strip(),
                    }
                    for cause in causes
                ],
            }
            aisles.setdefault(item["aisle"] or "Other", []).append(card)
        ordered_aisles = []
        for name in AISLE_ORDER:
            if name in aisles:
                ordered_aisles.append({"name": name, "items": aisles.pop(name)})
        for name, items in aisles.items():
            ordered_aisles.append({"name": name, "items": items})

        excluded_names = [ingredients[item]["name"] for item in exclusions if item in ingredients]
        excluded_note = ""
        if excluded:
            focus = excluded_names[0] if excluded_names else "an ingredient"
            excluded_note = (
                f"{excluded} recipe{'s' if excluded != 1 else ''} hidden because you excluded {focus}. "
                "This is not an allergy check, and it does not mean a recipe is safe."
            )

        sample = self._meta("sample") == "1" and any(lot["sample"] for lot in self._lots(active_only=True))
        return {
            "version": __version__,
            "today": today,
            "sample": sample,
            "week_start": start,
            "week_end": end,
            "undo": {"available": bool(undo), "label": undo["label"] if undo else ""},
            "atmosphere": ATMOSPHERE,
            "exclusions": [{"ingredient_id": item, "name": ingredients[item]["name"]} for item in exclusions if item in ingredients],
            "today_view": {
                "recommendation": ranked["recommendation"],
                "empty": None
                if ranked["recommendation"]
                else "Nothing you can cook from known amounts is waiting off the plan. Add groceries, or cook something already on the week.",
                "rule": ranked["rule"],
                "use_first": use_first,
                "can_cook_now": can_cook,
                "missing": missing,
                "planned": planned,
                "excluded_note": excluded_note,
            },
            "pantry": pantry,
            "week": {"days": days, "links": proj["links"]},
            "recipes": recipe_cards,
            "shop": {
                "aisles": ordered_aisles,
                "unresolved": proj["unresolved"],
                "empty": not ordered_aisles and not proj["unresolved"],
            },
        }

    def search_recipes(self, **params) -> dict:
        with self.lock:
            return _search_recipes(self.conn, **params)

    def recipe_facets(self) -> dict:
        with self.lock:
            return _recipe_facets(self.conn)

    def recipe_view(self, recipe_id: str) -> dict | None:
        """One recipe card, including a catalog row the household library does not load."""
        with self.lock:
            row = self.conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if row is None:
                return None
            recipe = dict(row)
            lines = self._rows(
                "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY sort_index",
                (recipe_id,),
            )
            world = {
                "ingredients": self._ingredients(),
                "lots": self._lots(active_only=True),
                "recipes": [recipe],
                "recipe_ingredients": lines,
                "meals": [],
                "portions": [],
            }
            info = classify_recipe(world, recipe, set(self._exclusions()))
            try:
                steps = json.loads(recipe["steps_json"])
            except json.JSONDecodeError:
                steps = []
            return {
                "id": recipe["id"],
                "title": recipe["title"],
                "spoken": recipe["spoken"],
                "summary": recipe["summary"],
                "source_name": recipe["source_name"],
                "source_note": recipe["source_note"],
                "servings": recipe["servings"],
                "minutes": recipe["minutes"],
                "photo": recipe.get("photo"),
                "photo_credit": recipe.get("photo_credit"),
                "photo_alt": recipe.get("photo_alt"),
                "tags": recipe.get("tags") or "",
                "created_by": recipe["created_by"],
                "steps": steps,
                "availability": info["state"],
                "reason": info["reason"],
                "lines": info["lines"],
            }

    def export_document(self) -> dict:
        with self.lock:
            return {
                "app": "chow-chart",
                "version": __version__,
                "exported_at": _now(),
                "note": "Your pantry and the recipes stored in this profile, including the original C.H.O.W. Chart set if it is still here.",
                "pantry": self._rows(
                    """SELECT lots.*, ingredients.name AS ingredient
                       FROM lots JOIN ingredients ON ingredients.id = lots.ingredient_id
                       WHERE lots.active = 1"""
                ),
                "recipes": [
                    {
                        **recipe,
                        "lines": self._rows(
                            "SELECT * FROM recipe_ingredients WHERE recipe_id = ? ORDER BY sort_index",
                            (recipe["id"],),
                        ),
                    }
                    for recipe in self._rows("SELECT * FROM recipes ORDER BY title")
                ],
                "meals": self._meals(),
                "manual_shopping": self._rows("SELECT * FROM shop_items WHERE origin = 'manual'"),
            }

    def import_document(self, document: dict) -> dict:
        """Merge recipes and pantry lots by id. Meals already on the week stay."""
        if not isinstance(document, dict):
            raise HearthError("bad_json", "The request must be a JSON object.")
        recipes = document.get("recipes") or []
        pantry = document.get("pantry") or []
        if not isinstance(recipes, list) or not isinstance(pantry, list):
            raise HearthError("bad_import", "Recipes and pantry lots must be lists.")
        with self.lock:
            with self.conn:
                for recipe in recipes:
                    self._import_recipe(recipe)
                for lot in pantry:
                    self._import_lot(lot)
            return {
                "imported_recipes": len(recipes),
                "imported_lots": len(pantry),
                "state": self._state(),
            }

    def _import_recipe(self, recipe: dict) -> None:
        if not isinstance(recipe, dict) or not recipe.get("id") or not str(recipe.get("title") or "").strip():
            raise HearthError("bad_import", "Each recipe needs an id and a title.")
        recipe_id = str(recipe["id"])
        steps = recipe.get("steps_json")
        if steps is None and "steps" in recipe:
            steps = recipe.get("steps")
        if not isinstance(steps, str):
            steps = json.dumps(steps or [])
        existing = self.conn.execute("SELECT created_at FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
        now = _now()
        fields = (
            recipe_id,
            str(recipe["title"]).strip(),
            str(recipe.get("spoken") or recipe["title"]).strip(),
            str(recipe.get("summary") or ""),
            str(recipe.get("source_name") or "Imported"),
            str(recipe.get("source_note") or "Imported from a C.H.O.W. Chart export."),
            int(recipe.get("servings") or 1),
            int(recipe.get("minutes") or 0),
            steps,
            recipe.get("photo"),
            recipe.get("photo_credit"),
            recipe.get("photo_alt"),
            str(recipe.get("tags") or ""),
            str(recipe.get("created_by") or "user"),
            existing["created_at"] if existing else str(recipe.get("created_at") or now),
        )
        if existing:
            self.conn.execute(
                """UPDATE recipes SET
                    title = ?, spoken = ?, summary = ?, source_name = ?, source_note = ?,
                    servings = ?, minutes = ?, steps_json = ?, photo = ?, photo_credit = ?,
                    photo_alt = ?, tags = ?, created_by = ?
                WHERE id = ?""",
                (*fields[1:14], recipe_id),
            )
        else:
            self.conn.execute(
                """INSERT INTO recipes (
                    id, title, spoken, summary, source_name, source_note, servings, minutes,
                    steps_json, photo, photo_credit, photo_alt, tags, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                fields,
            )
        self.conn.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
        for index, line in enumerate(recipe.get("lines") or []):
            if not isinstance(line, dict):
                raise HearthError("bad_import", "A recipe line was not an object.")
            status = line.get("match_status") or "unmatched"
            if status not in {"confirmed", "unmatched"}:
                status = "unmatched"
            self.conn.execute(
                """INSERT INTO recipe_ingredients (
                    id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(line.get("id") or f"{recipe_id}-l{index}"),
                    recipe_id,
                    line.get("ingredient_id"),
                    str(line.get("raw_text") or line.get("raw") or "unspecified"),
                    line.get("quantity"),
                    line.get("unit"),
                    status,
                    1 if line.get("optional") else 0,
                    int(line.get("sort_index") if line.get("sort_index") is not None else index),
                ),
            )

    def _import_lot(self, lot: dict) -> None:
        if not isinstance(lot, dict) or not lot.get("id") or not lot.get("ingredient_id"):
            raise HearthError("bad_import", "Each pantry lot needs an id and an ingredient.")
        location = str(lot.get("location") or "")
        unit = str(lot.get("unit") or "")
        certainty = str(lot.get("certainty") or "known")
        if location not in LOCATIONS:
            raise HearthError("bad_location", "Location is fridge, freezer, or cupboard.")
        if unit.lower() not in KNOWN_UNITS:
            raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
        if certainty not in {"known", "estimate", "unknown"}:
            raise HearthError("bad_import", "A pantry amount must be known, an estimate, or unknown.")
        ingredient_id = str(lot["ingredient_id"])
        if not self.conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone():
            name = str(lot.get("ingredient") or lot.get("name") or ingredient_id).strip().lower()
            self.conn.execute(
                "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, 'Other', 'import')",
                (ingredient_id, name or ingredient_id),
            )
        quantity = None if certainty == "unknown" else lot.get("quantity")
        now = _now()
        existing = self.conn.execute("SELECT created_at FROM lots WHERE id = ?", (lot["id"],)).fetchone()
        values = (
            ingredient_id,
            location,
            quantity,
            unit.lower(),
            certainty,
            1 if lot.get("use_first") else 0,
            lot.get("label"),
            lot.get("acquired_on"),
            lot.get("pack_date"),
            lot.get("note"),
            1 if lot.get("sample") else 0,
            1,
            now,
        )
        if existing:
            self.conn.execute(
                """UPDATE lots SET
                    ingredient_id = ?, location = ?, quantity = ?, unit = ?, certainty = ?,
                    use_first = ?, label = ?, acquired_on = ?, pack_date = ?, note = ?,
                    sample = ?, active = ?, updated_at = ?
                WHERE id = ?""",
                (*values, lot["id"]),
            )
        else:
            self.conn.execute(
                """INSERT INTO lots (
                    id, ingredient_id, location, quantity, unit, certainty, use_first,
                    label, acquired_on, pack_date, note, sample, active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (lot["id"], *values[:11], values[11], now, now),
            )

    def backup_to(self, dest: Path) -> Path:
        import sqlite3

        with self.lock:
            dest = Path(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest.unlink()
            out = sqlite3.connect(dest)
            try:
                self.conn.backup(out)
            finally:
                out.close()
            return dest

    def restore_bytes(self, data: bytes) -> dict:
        with self.lock:
            if not data.startswith(b"SQLite format 3"):
                raise HearthError("bad_backup", "That file is not a C.H.O.W. Chart backup.")
            tmp = self.db_path.with_suffix(".restore")
            tmp.write_bytes(data)
            import sqlite3

            probe = sqlite3.connect(tmp)
            try:
                row = probe.execute("PRAGMA integrity_check").fetchone()
                if not row or row[0] != "ok":
                    raise HearthError("bad_backup", "That backup did not pass an integrity check.")
                probe.execute("SELECT 1 FROM meta LIMIT 1")
            except HearthError:
                probe.close()
                tmp.unlink(missing_ok=True)
                raise
            except sqlite3.DatabaseError as exc:
                probe.close()
                tmp.unlink(missing_ok=True)
                raise HearthError("bad_backup", "That backup could not be read.") from exc
            else:
                probe.close()
            self.conn.close()
            tmp.replace(self.db_path)
            self.conn = connect(self.db_path)
            return {"state": self._state()}

    def ingredient_quantity(self, name: str, unit: str | None = None) -> float:
        """Sum active known quantities for tests. Same unit only; no silent conversion."""
        with self.lock:
            total = 0.0
            for lot in self._lots(active_only=True):
                ingredient = self.conn.execute("SELECT name FROM ingredients WHERE id = ?", (lot["ingredient_id"],)).fetchone()
                if not ingredient or ingredient["name"] != name:
                    continue
                if unit and lot["unit"] != unit:
                    continue
                if lot["certainty"] == "unknown" or lot["quantity"] is None:
                    continue
                total += float(lot["quantity"])
            return tidy(total) or 0.0
