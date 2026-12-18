"""Week plan, portions, cooking, and undo."""

from __future__ import annotations

import json
from datetime import date, timedelta

from ..engine import PlanError, explain_move, place_meals, project
from ..units import fmt_qty, tidy
from .common import HearthError, _nid, _now


class PlannerMixin:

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

    def _write_meal_placement(self, meals: list[dict]) -> None:
        for meal in meals:
            self.conn.execute(
                "UPDATE meals SET day = ?, slot = ?, sort_index = ? WHERE id = ?",
                (meal["day"], meal["slot"], meal["sort_index"], meal["id"]),
            )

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
                if leftover_day:
                    consumer_day = leftover_day
                    consumer_slot = leftover_slot
                else:
                    # The portion is part of this batch. It is not a second shop.
                    consumer_day = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
                    consumer_slot = "lunch"
                consumer_id = _nid("meal")
                consumer_sort = self._next_sort(consumer_day, consumer_slot)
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
                        consumer_slot,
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

    def cook_from_preview(self, meal_id: str) -> dict:
        """Cook from the preview lines. Still a deliberate action, not an automatic deduction."""
        with self.lock:
            preview = self._preview_cook(meal_id)
            return self.cook(meal_id, preview["lines"])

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
