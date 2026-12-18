"""Use cases over one database. Screens call this; they do not keep a second pantry."""

from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from . import __version__
from .db import connect
from .engine import PlanError, classify_recipe, explain_move, meal_key, place_meals, project, rank_today
from .seed import ATMOSPHERE, seed
from .units import KNOWN_UNITS, fmt_qty, tidy

LOCATIONS = {"fridge", "freezer", "cupboard"}
AISLE_ORDER = ["Produce", "Dairy", "Frozen", "Tins", "Dry goods", "Spices", "Bakery", "Other"]


class HearthError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _nid(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def sunday_on_or_before(day: date) -> date:
    return day - timedelta(days=(day.weekday() + 1) % 7)


class Hearth:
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

    # --- reads -------------------------------------------------------------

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

    def _recipes(self) -> list[dict]:
        return self._rows("SELECT * FROM recipes ORDER BY title")

    def _recipe_ingredients(self) -> list[dict]:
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

    # --- projection helpers ------------------------------------------------

    def _project_current(self) -> tuple[dict, dict]:
        world = self._world()
        return world, project(world)

    def _save_undo(self, label: str) -> None:
        payload = {"meals": self._meals(), "portions": self._portions()}
        self.conn.execute("DELETE FROM undo_plan")
        self.conn.execute(
            "INSERT INTO undo_plan (id, label, payload_json, created_at) VALUES (1, ?, ?, ?)",
            (label, json.dumps(payload), _now()),
        )

    def _restore_undo_payload(self, payload: dict) -> None:
        self.conn.execute("DELETE FROM meals")
        self.conn.execute("DELETE FROM portions")
        for meal in payload["meals"]:
            columns = list(meal.keys())
            self.conn.execute(
                f"INSERT INTO meals ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                [meal[column] for column in columns],
            )
        for portion in payload["portions"]:
            columns = list(portion.keys())
            self.conn.execute(
                f"INSERT INTO portions ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                [portion[column] for column in columns],
            )

    def _reconcile(self, proj: dict | None = None) -> None:
        if proj is None:
            proj = project(self._world())
        wanted = {}
        for row in proj["shop"]:
            wanted[f"{row['ingredient_id']}|{row['unit']}"] = row
        existing = self._rows("SELECT * FROM shop_items WHERE origin = 'suggestion'")
        seen = set()
        now = _now()
        for item in existing:
            key = item["sample_key"]
            if key in wanted:
                row = wanted[key]
                on_hand = _on_hand_note(row)
                self.conn.execute(
                    """UPDATE shop_items
                       SET amount_needed = ?, on_hand_note = ?, causes_json = ?, estimate = ?,
                           label = ?, aisle = ?, unit = ?, ingredient_id = ?
                       WHERE id = ?""",
                    (
                        row["short_qty"],
                        on_hand,
                        json.dumps(row["causes"]),
                        1 if row["estimate"] else 0,
                        row["name"],
                        row["aisle"],
                        row["unit"],
                        row["ingredient_id"],
                        item["id"],
                    ),
                )
                seen.add(key)
            elif item["checked"]:
                self.conn.execute(
                    """UPDATE shop_items
                       SET amount_needed = 0, causes_json = '[]',
                           on_hand_note = 'No longer short. Left here because it was checked.'
                       WHERE id = ?""",
                    (item["id"],),
                )
            else:
                self.conn.execute("DELETE FROM shop_items WHERE id = ?", (item["id"],))
        for key, row in wanted.items():
            if key in seen:
                continue
            self.conn.execute(
                """INSERT INTO shop_items (
                    id, origin, ingredient_id, unit, label, aisle, amount_needed, on_hand_note,
                    causes_json, checked, sample_key, estimate, created_at
                ) VALUES (?, 'suggestion', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)""",
                (
                    _nid("shop"),
                    row["ingredient_id"],
                    row["unit"],
                    row["name"],
                    row["aisle"],
                    row["short_qty"],
                    _on_hand_note(row),
                    json.dumps(row["causes"]),
                    key,
                    1 if row["estimate"] else 0,
                    now,
                ),
            )

    def _write_meal_placement(self, meals: list[dict]) -> None:
        for meal in meals:
            self.conn.execute(
                "UPDATE meals SET day = ?, slot = ?, sort_index = ? WHERE id = ?",
                (meal["day"], meal["slot"], meal["sort_index"], meal["id"]),
            )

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
        ranked = rank_today(world, exclusions, planned_ids)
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
            info = classified[recipe["id"]]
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

    # --- pantry ------------------------------------------------------------

    def quick_add(self, line: str) -> dict:
        with self.lock:
            parsed = _parse_quick(line)
            ingredient_id, how = self._resolve_name(parsed["name"])
            warning = None
            if how == "guessed":
                warning = (
                    f"“{parsed['name']}” is only a guessed alias, so it was not matched. "
                    "It is its own ingredient until you say otherwise."
                )
                ingredient_id = None
                how = "new"
            created = False
            if ingredient_id is None:
                ingredient_id = _nid("ing")
                self.conn.execute(
                    "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, 'Other', 'user')",
                    (ingredient_id, parsed["name"].strip().lower()),
                )
                created = True
            lot_id = self._insert_lot(
                ingredient_id,
                parsed["location"],
                parsed["quantity"],
                parsed["unit"],
                parsed["certainty"],
                sample=0,
            )
            self.conn.commit()
            return {
                "lot_id": lot_id,
                "ingredient_id": ingredient_id,
                "matched": how in {"name", "alias"},
                "match": how,
                "created_ingredient": created,
                "warning": warning,
                "state": self._state(),
            }

    def add_lot(
        self,
        *,
        name: str | None = None,
        ingredient_id: str | None = None,
        quantity: float | None = None,
        unit: str = "each",
        location: str = "cupboard",
        certainty: str = "known",
        use_first: bool = False,
    ) -> dict:
        with self.lock:
            if location not in LOCATIONS:
                raise HearthError("bad_location", "Location is fridge, freezer, or cupboard.")
            if unit.lower() not in KNOWN_UNITS:
                raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
            if ingredient_id is None:
                if not name:
                    raise HearthError("bad_name", "Name the ingredient.")
                ingredient_id, how = self._resolve_name(name)
                if how == "guessed" or ingredient_id is None:
                    ingredient_id = _nid("ing")
                    self.conn.execute(
                        "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, 'Other', 'user')",
                        (ingredient_id, name.strip().lower()),
                    )
            if certainty == "unknown":
                quantity = None
            lot_id = self._insert_lot(ingredient_id, location, quantity, unit.lower(), certainty, sample=0, use_first=use_first)
            self.conn.commit()
            return {"lot_id": lot_id, "state": self._state()}

    def _insert_lot(self, ingredient_id, location, quantity, unit, certainty, sample=0, use_first=False) -> str:
        lot_id = _nid("lot")
        now = _now()
        self.conn.execute(
            """INSERT INTO lots (
                id, ingredient_id, location, quantity, unit, certainty, use_first,
                sample, active, created_at, updated_at, acquired_on, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
            (
                lot_id,
                ingredient_id,
                location,
                quantity,
                unit,
                certainty,
                1 if use_first else 0,
                sample,
                now,
                now,
                date.today().isoformat(),
                None if sample else "Added by you",
            ),
        )
        return lot_id

    def update_lot(self, lot_id: str, **fields) -> dict:
        with self.lock:
            lot = self._require_lot(lot_id)
            allowed = {"quantity", "unit", "certainty", "use_first", "location", "note", "pack_date"}
            sets = []
            values = []
            for key, value in fields.items():
                if key not in allowed or value is None and key not in {"quantity", "note", "pack_date"}:
                    continue
                if key == "location" and value not in LOCATIONS:
                    raise HearthError("bad_location", "Location is fridge, freezer, or cupboard.")
                if key == "unit" and str(value).lower() not in KNOWN_UNITS:
                    raise HearthError("bad_unit", f"Unknown unit “{value}”.")
                if key == "use_first":
                    value = 1 if value else 0
                if key == "unit":
                    value = str(value).lower()
                sets.append(f"{key} = ?")
                values.append(value)
            if "certainty" in fields and fields["certainty"] == "unknown":
                sets.append("quantity = ?")
                values.append(None)
            if not sets:
                return {"state": self._state()}
            sets.append("updated_at = ?")
            values.append(_now())
            values.append(lot["id"])
            self.conn.execute(f"UPDATE lots SET {', '.join(sets)} WHERE id = ?", values)
            self.conn.commit()
            return {"state": self._state()}

    def use_up(self, lot_id: str) -> dict:
        with self.lock:
            self._require_lot(lot_id)
            self.conn.execute(
                "UPDATE lots SET active = 0, quantity = 0, certainty = 'known', updated_at = ? WHERE id = ?",
                (_now(), lot_id),
            )
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    def move_lot(self, lot_id: str, location: str) -> dict:
        return self.update_lot(lot_id, location=location)

    def _require_lot(self, lot_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
        if not row:
            raise HearthError("missing_lot", "That pantry item is gone.")
        return dict(row)

    def clear_sample(self) -> dict:
        with self.lock:
            self.conn.execute("UPDATE lots SET active = 0, updated_at = ? WHERE sample = 1", (_now(),))
            self._set_meta("sample", "0")
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    # --- planning ----------------------------------------------------------

    def plan_meal(
        self,
        recipe_id: str,
        day: str,
        slot: str = "dinner",
        servings: float | None = None,
        leftover_servings: float = 0,
        leftover_day: str | None = None,
        leftover_slot: str = "lunch",
    ) -> dict:
        with self.lock:
            recipe = self.conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            recipe = dict(recipe)
            if slot not in {"prep", "breakfast", "lunch", "dinner"}:
                raise HearthError("bad_slot", "Choose prep, breakfast, lunch, or dinner.")
            batch = float(servings if servings is not None else recipe["servings"])
            if batch <= 0:
                raise HearthError("bad_servings", "Servings have to be greater than zero.")
            leftover_servings = float(leftover_servings or 0)
            if leftover_servings < 0 or leftover_servings > batch:
                raise HearthError("bad_leftover", "The leftover has to be part of the batch, not an extra ghost portion.")
            self._save_undo(f"Plan {recipe['spoken']}")
            meal_id = _nid("meal")
            sort = self._next_sort(day, slot)
            now = _now()
            self.conn.execute(
                """INSERT INTO meals (
                    id, recipe_id, title, spoken, day, slot, sort_index, servings, leftover_servings,
                    pinned, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'planned', ?)""",
                (meal_id, recipe_id, recipe["title"], recipe["spoken"], day, slot, sort, batch, leftover_servings, now),
            )
            if leftover_servings > 0:
                portion_id = _nid("por")
                consumer_day = leftover_day or (date.fromisoformat(day) + timedelta(days=1)).isoformat()
                consumer_id = _nid("meal")
                consumer_sort = self._next_sort(consumer_day, leftover_slot)
                self.conn.execute(
                    """INSERT INTO portions (
                        id, source_meal_id, kind, servings, status, allocated_meal_id, label
                    ) VALUES (?, ?, 'projected', ?, 'allocated', ?, ?)""",
                    (portion_id, meal_id, leftover_servings, consumer_id, f"From {recipe['spoken']}"),
                )
                self.conn.execute(
                    """INSERT INTO meals (
                        id, recipe_id, title, spoken, day, slot, sort_index, servings, leftover_servings,
                        consumes_portion_id, pinned, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 0, 'planned', ?)""",
                    (
                        consumer_id,
                        recipe_id,
                        f"Leftover {recipe['title']}",
                        "The leftover",
                        consumer_day,
                        leftover_slot,
                        consumer_sort,
                        leftover_servings,
                        portion_id,
                        now,
                    ),
                )
            self._reconcile()
            self.conn.commit()
            return {"meal_id": meal_id, "state": self._state()}

    def _next_sort(self, day: str, slot: str) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(sort_index), -1) + 1 AS n FROM meals WHERE day = ? AND slot = ?",
            (day, slot),
        ).fetchone()
        return int(row["n"])

    def preview_move(self, meal_id: str, day: str, slot: str, before_meal_id: str | None = None) -> dict:
        with self.lock:
            world = self._world()
            moved = next((meal for meal in world["meals"] if meal["id"] == meal_id), None)
            if moved is None:
                raise HearthError("missing_meal", "That meal is not on this week.")
            try:
                moved_meals = place_meals(world["meals"], meal_id, day, slot, before_meal_id)
            except PlanError as exc:
                return {"blocked": True, "headline": exc.message, "details": [], "prompt": "", "substitution": "", "code": exc.code}
            before = project(world)
            after_world = dict(world)
            after_world["meals"] = moved_meals
            after = project(after_world)
            moved_after = next(meal for meal in moved_meals if meal["id"] == meal_id)
            explanation = explain_move(before, after, moved_meals, world["ingredients"], moved_after)
            explanation["meal_id"] = meal_id
            explanation["day"] = day
            explanation["slot"] = slot
            explanation["before_meal_id"] = before_meal_id
            return explanation

    def apply_move(self, meal_id: str, day: str, slot: str, before_meal_id: str | None = None) -> dict:
        with self.lock:
            world = self._world()
            all_meals = self._meals()
            # Placement must see every meal in the destination slot, including ones outside a filter.
            # The week filter already holds the visible week; moves stay inside it.
            try:
                moved_meals = place_meals(world["meals"], meal_id, day, slot, before_meal_id)
            except PlanError as exc:
                raise HearthError(exc.code, exc.message) from exc
            before = project(world)
            moved = next(meal for meal in moved_meals if meal["id"] == meal_id)
            self._save_undo(f"Move {moved['spoken']} to {day} {slot}")
            self._write_meal_placement(moved_meals)
            after_world = dict(world)
            after_world["meals"] = moved_meals
            after = project(after_world)
            explanation = explain_move(before, after, moved_meals, world["ingredients"], moved)
            self._reconcile(after)
            self.conn.commit()
            return {"explanation": explanation, "state": self._state()}

    def update_meal(self, meal_id: str, **fields) -> dict:
        with self.lock:
            meal = self._require_meal(meal_id)
            if meal["status"] != "planned" and any(key in fields for key in ("servings", "day", "slot")):
                raise HearthError("not_planned", "Change a cooked meal by reversing the cook, not by editing the plan.")
            if "servings" in fields:
                servings = float(fields["servings"])
                if servings <= 0:
                    raise HearthError("bad_servings", "Servings have to be greater than zero.")
                if meal["leftover_servings"] and servings < meal["leftover_servings"]:
                    raise HearthError("bad_servings", "The batch cannot be smaller than the portion you already set aside.")
            self._save_undo(f"Edit {meal['spoken']}")
            if "pinned" in fields:
                self.conn.execute("UPDATE meals SET pinned = ? WHERE id = ?", (1 if fields["pinned"] else 0, meal_id))
            if "servings" in fields:
                self.conn.execute("UPDATE meals SET servings = ? WHERE id = ?", (float(fields["servings"]), meal_id))
            if "notes" in fields:
                self.conn.execute("UPDATE meals SET notes = ? WHERE id = ?", (fields["notes"], meal_id))
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    def assign_portion(self, portion_id: str, day: str, slot: str = "lunch") -> dict:
        with self.lock:
            portion = self.conn.execute("SELECT * FROM portions WHERE id = ?", (portion_id,)).fetchone()
            if not portion:
                raise HearthError("missing_portion", "That portion does not exist.")
            portion = dict(portion)
            if portion["status"] in {"void", "consumed"}:
                raise HearthError("portion_closed", "That portion is already gone.")
            if portion["allocated_meal_id"]:
                other = self.conn.execute("SELECT title, day FROM meals WHERE id = ?", (portion["allocated_meal_id"],)).fetchone()
                where = f"{other['title']} on {other['day']}" if other else "another meal"
                raise HearthError("portion_taken", f"That leftover portion is already planned for {where}.")
            source = self._require_meal(portion["source_meal_id"])
            self._save_undo("Place a leftover")
            meal_id = _nid("meal")
            now = _now()
            self.conn.execute(
                """INSERT INTO meals (
                    id, recipe_id, title, spoken, day, slot, sort_index, servings, leftover_servings,
                    consumes_portion_id, pinned, status, created_at
                ) VALUES (?, ?, ?, 'The leftover', ?, ?, ?, ?, 0, ?, 0, 'planned', ?)""",
                (
                    meal_id,
                    source.get("recipe_id"),
                    f"Leftover {source['title']}",
                    day,
                    slot,
                    self._next_sort(day, slot),
                    portion["servings"],
                    portion_id,
                    now,
                ),
            )
            self.conn.execute(
                "UPDATE portions SET status = 'allocated', allocated_meal_id = ? WHERE id = ?",
                (meal_id, portion_id),
            )
            self._reconcile()
            self.conn.commit()
            return {"meal_id": meal_id, "state": self._state()}

    def undo(self) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT * FROM undo_plan WHERE id = 1").fetchone()
            if not row:
                raise HearthError("nothing_to_undo", "There is no plan edit to undo.")
            later = self.conn.execute(
                """SELECT id FROM events
                   WHERE kind IN ('cook', 'restock') AND reversed_at IS NULL AND created_at > ?""",
                (row["created_at"],),
            ).fetchone()
            if later:
                raise HearthError(
                    "undo_blocked",
                    "A cook or a grocery receipt happened after that edit. Reverse that event first. Planning undo will not rewrite it.",
                )
            self._restore_undo_payload(json.loads(row["payload_json"]))
            self.conn.execute("DELETE FROM undo_plan")
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    def set_week(self, start: str) -> dict:
        with self.lock:
            date.fromisoformat(start)
            self._set_meta("week_start", start)
            self.conn.commit()
            return {"state": self._state()}

    def set_exclusion(self, ingredient_id: str, excluded: bool) -> dict:
        with self.lock:
            current = self._exclusions()
            if excluded and ingredient_id not in current:
                current.append(ingredient_id)
            if not excluded:
                current = [item for item in current if item != ingredient_id]
            self._set_meta("exclusions", json.dumps(current))
            self.conn.commit()
            return {"state": self._state()}

    def _require_meal(self, meal_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM meals WHERE id = ?", (meal_id,)).fetchone()
        if not row:
            raise HearthError("missing_meal", "That meal is not on the week.")
        return dict(row)

    # --- cooking -----------------------------------------------------------

    def preview_cook(self, meal_id: str) -> dict:
        with self.lock:
            return self._preview_cook(meal_id)

    def _preview_cook(self, meal_id: str) -> dict:
        meal = self._require_meal(meal_id)
        if meal["status"] == "cooked":
            raise HearthError("already_cooked", "This meal is already cooked.")
        if meal.get("consumes_portion_id"):
            portion = self.conn.execute("SELECT * FROM portions WHERE id = ?", (meal["consumes_portion_id"],)).fetchone()
            ready = bool(portion and portion["kind"] == "actual" and portion["status"] != "void")
            return {
                "meal_id": meal_id,
                "title": meal["title"],
                "leftover": True,
                "portion_ready": ready,
                "lines": [],
                "leftover_servings": meal["servings"],
                "note": "This is a leftover portion. Cooking it does not deduct ingredients again."
                if ready
                else "This leftover is still only a plan. Cook the batch that makes it first.",
                "basis": "A leftover does not spend the pantry a second time.",
            }
        world = self._world(week_only=False)
        # Physical allocation for this meal alone.
        solo = dict(world)
        solo["meals"] = [meal]
        solo["portions"] = []
        projected = project(solo)["by_meal"][meal_id]
        lines = []
        for line in projected["lines"]:
            if line.get("optional") or line.get("status") in {"unmatched", "optional"}:
                continue
            for chunk in line.get("allocated") or []:
                lines.append(
                    {
                        "lot_id": chunk["lot_id"],
                        "ingredient_id": line.get("ingredient_id"),
                        "name": line.get("name"),
                        "quantity": chunk["quantity"],
                        "unit": chunk["unit"],
                        "certainty": chunk["certainty"],
                        "need_qty": line.get("need_qty"),
                        "need_unit": line.get("need_unit"),
                    }
                )
            if line.get("status") == "short" and not line.get("allocated"):
                lines.append(
                    {
                        "lot_id": None,
                        "ingredient_id": line.get("ingredient_id"),
                        "name": line.get("name"),
                        "quantity": 0,
                        "unit": line.get("need_unit"),
                        "certainty": "known",
                        "need_qty": line.get("need_qty"),
                        "need_unit": line.get("need_unit"),
                        "warning": line.get("note"),
                    }
                )
        return {
            "meal_id": meal_id,
            "title": meal["title"],
            "leftover": False,
            "lines": lines,
            "projection": {"status": projected["status"], "summary": projected["summary"], "shortages": projected["shortages"]},
            "leftover_servings": meal["leftover_servings"],
            "basis": "These amounts come from the physical pantry, not from the rest of the plan. Nothing is deducted until you confirm.",
        }

    def cook(self, meal_id: str, lines: list[dict], leftover_servings: float | None = None) -> dict:
        with self.lock:
            meal = self._require_meal(meal_id)
            if meal["status"] == "cooked":
                raise HearthError("already_cooked", "This meal is already cooked.")
            now = _now()
            event_id = _nid("evt")
            if meal.get("consumes_portion_id"):
                portion = self.conn.execute("SELECT * FROM portions WHERE id = ?", (meal["consumes_portion_id"],)).fetchone()
                if not portion or portion["kind"] != "actual" or portion["status"] == "void":
                    raise HearthError("portion_not_real", "That leftover is not in the kitchen yet. Cook its source meal first.")
                self.conn.execute(
                    "UPDATE portions SET status = 'consumed' WHERE id = ?",
                    (portion["id"],),
                )
                self.conn.execute(
                    "UPDATE meals SET status = 'cooked', cook_event_id = ? WHERE id = ?",
                    (event_id, meal_id),
                )
                payload = {"meal_id": meal_id, "leftover": True, "portion_id": portion["id"], "prev_status": portion["status"]}
                self.conn.execute(
                    "INSERT INTO events (id, kind, payload_json, created_at) VALUES (?, 'cook', ?, ?)",
                    (event_id, json.dumps(payload), now),
                )
                self.conn.commit()
                return {"event_id": event_id, "state": self._state()}

            deductions = []
            for line in lines:
                if not line.get("lot_id"):
                    continue
                lot = self._require_lot(line["lot_id"])
                if lot["certainty"] == "unknown" or lot["quantity"] is None:
                    raise HearthError("unknown_lot", "Set a quantity on this item before cooking deducts it.")
                unit = (line.get("unit") or lot["unit"]).lower()
                if unit != lot["unit"]:
                    raise HearthError("bad_unit", "Confirm the deduction in the lot's own unit.")
                quantity = tidy(float(line["quantity"]))
                if quantity < 0:
                    raise HearthError("bad_quantity", "A deduction cannot be negative.")
                if quantity - float(lot["quantity"]) > 1e-6:
                    raise HearthError(
                        "not_enough",
                        f"That lot only has {fmt_qty(lot['quantity'])} {lot['unit']}.",
                    )
                remaining = tidy(float(lot["quantity"]) - quantity)
                self.conn.execute(
                    "UPDATE lots SET quantity = ?, updated_at = ? WHERE id = ?",
                    (remaining, now, lot["id"]),
                )
                deductions.append({"lot_id": lot["id"], "quantity": quantity, "unit": lot["unit"], "before": lot["quantity"]})

            planned_left = float(meal["leftover_servings"] or 0)
            actual_left = planned_left if leftover_servings is None else float(leftover_servings)
            portion_notes = []
            portions = self._rows("SELECT * FROM portions WHERE source_meal_id = ?", (meal_id,))
            for portion in portions:
                if actual_left <= 0:
                    self.conn.execute("UPDATE portions SET status = 'void', kind = 'actual' WHERE id = ?", (portion["id"],))
                    if portion.get("allocated_meal_id"):
                        self.conn.execute(
                            "UPDATE meals SET conflict_note = ? WHERE id = ?",
                            (
                                "The batch that was supposed to feed this meal yielded no leftover. Nothing was substituted.",
                                portion["allocated_meal_id"],
                            ),
                        )
                    portion_notes.append({"id": portion["id"], "action": "void", "allocated_meal_id": portion.get("allocated_meal_id")})
                else:
                    self.conn.execute(
                        "UPDATE portions SET kind = 'actual', servings = ?, status = ? WHERE id = ?",
                        (
                            actual_left,
                            "allocated" if portion.get("allocated_meal_id") else "open",
                            portion["id"],
                        ),
                    )
                    portion_notes.append({"id": portion["id"], "action": "actual"})
            self.conn.execute(
                "UPDATE meals SET status = 'cooked', leftover_servings = ?, cook_event_id = ? WHERE id = ?",
                (actual_left, event_id, meal_id),
            )
            payload = {
                "meal_id": meal_id,
                "leftover": False,
                "deductions": deductions,
                "portions": portion_notes,
                "prev_status": meal["status"],
                "prev_leftover": planned_left,
            }
            self.conn.execute(
                "INSERT INTO events (id, kind, payload_json, created_at) VALUES (?, 'cook', ?, ?)",
                (event_id, json.dumps(payload), now),
            )
            self._reconcile()
            self.conn.commit()
            return {"event_id": event_id, "state": self._state(), "deductions": deductions}

    def reverse_event(self, event_id: str) -> dict:
        with self.lock:
            event = self.conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            if not event:
                raise HearthError("missing_event", "That event is not in the history.")
            if event["reversed_at"]:
                raise HearthError("already_reversed", "That event was already reversed.")
            payload = json.loads(event["payload_json"])
            now = _now()
            if event["kind"] == "cook":
                self._reverse_cook(payload, now)
            elif event["kind"] == "restock":
                self._reverse_restock(payload, now)
            else:
                raise HearthError("bad_event", "This event cannot be reversed here.")
            self.conn.execute("UPDATE events SET reversed_at = ? WHERE id = ?", (now, event_id))
            self.conn.execute(
                "INSERT INTO events (id, kind, payload_json, created_at, reverses_event_id) VALUES (?, 'reversal', ?, ?, ?)",
                (_nid("evt"), json.dumps({"reverses": event_id}), now, event_id),
            )
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    def _reverse_cook(self, payload: dict, now: str) -> None:
        meal = self._require_meal(payload["meal_id"])
        if payload.get("leftover"):
            self.conn.execute(
                "UPDATE portions SET status = ? WHERE id = ?",
                (payload.get("prev_status") or "allocated", payload["portion_id"]),
            )
        else:
            for deduction in payload.get("deductions") or []:
                lot = self.conn.execute("SELECT * FROM lots WHERE id = ?", (deduction["lot_id"],)).fetchone()
                if not lot:
                    continue
                restored = tidy(float(lot["quantity"] or 0) + float(deduction["quantity"]))
                self.conn.execute(
                    "UPDATE lots SET quantity = ?, active = 1, updated_at = ? WHERE id = ?",
                    (restored, now, lot["id"]),
                )
            for note in payload.get("portions") or []:
                if note["action"] == "void":
                    self.conn.execute(
                        "UPDATE portions SET status = 'allocated', kind = 'projected' WHERE id = ?",
                        (note["id"],),
                    )
                else:
                    self.conn.execute("UPDATE portions SET kind = 'projected' WHERE id = ?", (note["id"],))
                if note.get("allocated_meal_id"):
                    consumer = self.conn.execute(
                        "SELECT status FROM meals WHERE id = ?",
                        (note["allocated_meal_id"],),
                    ).fetchone()
                    if consumer and consumer["status"] == "cooked":
                        self.conn.execute(
                            "UPDATE meals SET conflict_note = ? WHERE id = ?",
                            (
                                "The batch this leftover came from was reversed. This meal was left on the week.",
                                note["allocated_meal_id"],
                            ),
                        )
        self.conn.execute(
            "UPDATE meals SET status = 'planned', cook_event_id = NULL, leftover_servings = ? WHERE id = ?",
            (payload.get("prev_leftover", meal["leftover_servings"]), meal["id"]),
        )

    def _reverse_restock(self, payload: dict, now: str) -> None:
        receipt = self.conn.execute("SELECT * FROM receipts WHERE id = ?", (payload["receipt_id"],)).fetchone()
        if not receipt or receipt["reversed_at"]:
            raise HearthError("already_reversed", "That receipt was already reversed.")
        lot = self._require_lot(receipt["lot_id"])
        if lot["quantity"] is None or float(lot["quantity"]) + 1e-9 < float(receipt["quantity"]):
            raise HearthError(
                "already_used",
                "Some of that delivery has already been used. Reverse the cook first. The receipt stays in the history.",
            )
        remaining = tidy(float(lot["quantity"]) - float(receipt["quantity"]))
        active = 0 if remaining == 0 else 1
        self.conn.execute(
            "UPDATE lots SET quantity = ?, active = ?, updated_at = ? WHERE id = ?",
            (remaining, active, now, lot["id"]),
        )
        self.conn.execute("UPDATE receipts SET reversed_at = ? WHERE id = ?", (now, receipt["id"]))

    # --- shop --------------------------------------------------------------

    def add_manual(self, label: str, aisle: str = "Other", amount: float | None = None, unit: str | None = None) -> dict:
        with self.lock:
            if not label.strip():
                raise HearthError("bad_name", "Write what you want to buy.")
            self.conn.execute(
                """INSERT INTO shop_items (
                    id, origin, label, aisle, amount_needed, unit, causes_json, checked, created_at
                ) VALUES (?, 'manual', ?, ?, ?, ?, '[]', 0, ?)""",
                (_nid("shop"), label.strip(), aisle or "Other", amount, unit, _now()),
            )
            self.conn.commit()
            return {"state": self._state()}

    def check_shop(self, item_id: str, checked: bool) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT id FROM shop_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise HearthError("missing_item", "That list item is gone.")
            self.conn.execute("UPDATE shop_items SET checked = ? WHERE id = ?", (1 if checked else 0, item_id))
            self.conn.commit()
            # Checking never touches lots. Return stock alongside state for tests.
            return {"state": self._state(), "lots": self._lots(active_only=True)}

    def set_package_note(self, item_id: str, note: str) -> dict:
        with self.lock:
            self.conn.execute("UPDATE shop_items SET package_note = ? WHERE id = ?", (note, item_id))
            self.conn.commit()
            return {"state": self._state()}

    def receive(
        self,
        *,
        quantity: float,
        unit: str,
        idempotency_key: str,
        ingredient_id: str | None = None,
        name: str | None = None,
        shop_item_id: str | None = None,
        location: str = "fridge",
    ) -> dict:
        with self.lock:
            if not idempotency_key:
                raise HearthError("bad_key", "A receipt needs an idempotency key so a double tap cannot add stock twice.")
            existing = self.conn.execute(
                "SELECT * FROM receipts WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                return {"replayed": True, "receipt_id": existing["id"], "lot_id": existing["lot_id"], "state": self._state()}
            if unit.lower() not in KNOWN_UNITS:
                raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
            if location not in LOCATIONS:
                raise HearthError("bad_location", "Location is fridge, freezer, or cupboard.")
            if ingredient_id is None and shop_item_id:
                item = self.conn.execute("SELECT * FROM shop_items WHERE id = ?", (shop_item_id,)).fetchone()
                if item and item["ingredient_id"]:
                    ingredient_id = item["ingredient_id"]
            if ingredient_id is None and name:
                ingredient_id, how = self._resolve_name(name)
                if how == "guessed" or ingredient_id is None:
                    raise HearthError("unmatched", "Name the ingredient exactly. A guessed alias will not receive stock.")
            if ingredient_id is None:
                raise HearthError("unmatched", "Say which ingredient arrived.")
            quantity = tidy(float(quantity))
            if quantity is None or quantity <= 0:
                raise HearthError("bad_quantity", "Receive a quantity greater than zero.")
            lot_id = self._insert_lot(ingredient_id, location, quantity, unit.lower(), "known", sample=0)
            receipt_id = _nid("rcp")
            now = _now()
            self.conn.execute(
                """INSERT INTO receipts (
                    id, idempotency_key, shop_item_id, ingredient_id, lot_id, quantity, unit, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (receipt_id, idempotency_key, shop_item_id, ingredient_id, lot_id, quantity, unit.lower(), now),
            )
            self.conn.execute(
                "INSERT INTO events (id, kind, payload_json, created_at) VALUES (?, 'restock', ?, ?)",
                ( _nid("evt"), json.dumps({"receipt_id": receipt_id, "lot_id": lot_id}), now),
            )
            self._reconcile()
            self.conn.commit()
            return {"replayed": False, "receipt_id": receipt_id, "lot_id": lot_id, "state": self._state()}

    # --- recipes, backup ---------------------------------------------------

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
                    for recipe in self._recipes()
                ],
                "meals": self._meals(),
                "manual_shopping": self._rows("SELECT * FROM shop_items WHERE origin = 'manual'"),
            }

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


def _on_hand_note(row: dict) -> str:
    unknown = " An unknown amount is also on hand." if row.get("physical_unknown") else ""
    estimate = " Part of this is an estimate." if row.get("estimate") else ""
    return f"{fmt_qty(row.get('physical_qty'))} {row['unit']} on hand.{unknown}{estimate}".strip()


def _amount_label(item: dict) -> str:
    if item["origin"] == "manual" and item["amount_needed"] is None:
        return item["label"]
    if item["amount_needed"] is None:
        return item["label"]
    unit = item.get("unit") or ""
    needed = f"{fmt_qty(item['amount_needed'])} {unit}".strip()
    if item["origin"] == "suggestion":
        return f"{needed} needed"
    return f"{item['label']} · {needed}" if unit else item["label"]


_QUICK = re.compile(
    r"^(?P<name>.+?)(?:\s+(?P<qty>\d+(?:\.\d+)?)\s+(?P<unit>[A-Za-z]+))?(?:\s+(?P<loc>fridge|freezer|cupboard))?$",
    re.IGNORECASE,
)


def _parse_quick(line: str) -> dict:
    text = " ".join(line.strip().split())
    if not text:
        raise HearthError("bad_name", "Write an ingredient, a quantity, and a place. Example: spinach 100 g fridge")
    match = _QUICK.match(text)
    if not match:
        raise HearthError("bad_name", "Use a line like “spinach 100 g fridge”.")
    name = match.group("name").strip()
    unit = match.group("unit")
    loc = (match.group("loc") or "cupboard").lower()
    qty_raw = match.group("qty")
    if unit and unit.lower() not in KNOWN_UNITS:
        raise HearthError(
            "bad_unit",
            f"Unknown unit “{unit}”. Use g, kg, ml, l, cup, tbsp, tsp, each, can, or clove — or leave the amount off.",
        )
    if qty_raw and unit:
        return {
            "name": name,
            "quantity": float(qty_raw),
            "unit": unit.lower(),
            "location": loc,
            "certainty": "known",
        }
    return {"name": name, "quantity": None, "unit": "each", "location": loc, "certainty": "unknown"}
