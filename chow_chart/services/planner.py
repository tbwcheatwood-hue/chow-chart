"""Week plan, portions, cooking, and undo."""

from __future__ import annotations

import json
from datetime import date, timedelta

from ..engine import PlanError, explain_move, place_meals, project
from ..units import fmt_qty, tidy
from .common import HearthError, _flag, _nid, _now, _number, _parse_day

_SLOTS = {"prep", "breakfast", "lunch", "dinner"}


def _slot(value, default: str = "dinner") -> str:
    if value is None:
        return default
    if not isinstance(value, str) or value not in _SLOTS:
        raise HearthError("bad_slot", "Choose prep, breakfast, lunch, or dinner.")
    return value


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
            if not isinstance(recipe_id, str) or not recipe_id.strip():
                raise HearthError("bad_request", "Choose a recipe to plan.")
            recipe = self.conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            recipe = dict(recipe)
            day = _parse_day(day)
            slot = _slot(slot, "dinner")
            selected = _number(servings, "Servings", allow_none=True) if servings is not None else recipe["servings"]
            batch = _number(selected, "Servings", strictly_positive=True)
            leftover_servings = _number(leftover_servings if leftover_servings is not None else 0, "Leftover", minimum=0)
            if leftover_servings > batch:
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
                    consumer_day = _parse_day(leftover_day, "Leftover day")
                    consumer_slot = _slot(leftover_slot, "lunch")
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
            if not isinstance(meal_id, str) or not meal_id.strip():
                raise HearthError("missing_meal", "That meal is not on this week.")
            day = _parse_day(day)
            slot = _slot(slot, "dinner")
            if before_meal_id is not None and not isinstance(before_meal_id, str):
                raise HearthError("bad_move", "Put it before a meal that is already in that slot.")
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
            if not isinstance(meal_id, str) or not meal_id.strip():
                raise HearthError("missing_meal", "That meal is not on this week.")
            day = _parse_day(day)
            slot = _slot(slot, "dinner")
            if before_meal_id is not None and not isinstance(before_meal_id, str):
                raise HearthError("bad_move", "Put it before a meal that is already in that slot.")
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
            if "day" in fields or "slot" in fields:
                raise HearthError("bad_request", "Use the move action to change the day or slot.")
            if meal["status"] != "planned" and "servings" in fields:
                raise HearthError("not_planned", "Change a cooked meal by reversing the cook, not by editing the plan.")
            servings = None
            if "servings" in fields:
                servings = _number(fields["servings"], "Servings", strictly_positive=True)
                if meal["leftover_servings"] and servings < meal["leftover_servings"]:
                    raise HearthError("bad_servings", "The batch cannot be smaller than the portion you already set aside.")
            pinned = _flag(fields["pinned"]) if "pinned" in fields else None
            notes = fields.get("notes") if "notes" in fields else None
            if "notes" in fields and notes is not None and not isinstance(notes, str):
                raise HearthError("bad_request", "Notes must be text.")
            self._save_undo(f"Edit {meal['spoken']}")
            if pinned is not None:
                self.conn.execute("UPDATE meals SET pinned = ? WHERE id = ?", (1 if pinned else 0, meal_id))
            if servings is not None:
                self.conn.execute("UPDATE meals SET servings = ? WHERE id = ?", (servings, meal_id))
            if "notes" in fields:
                self.conn.execute("UPDATE meals SET notes = ? WHERE id = ?", (notes, meal_id))
            self._reconcile()
            self.conn.commit()
            return {"state": self._state()}

    def assign_portion(self, portion_id: str, day: str, slot: str = "lunch") -> dict:
        with self.lock:
            day = _parse_day(day)
            slot = _slot(slot, "lunch")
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
            start = _parse_day(start, "Week start")
            self._set_meta("week_start", start)
            self.conn.commit()
            return {"state": self._state()}

    def set_exclusion(self, ingredient_id: str, excluded: bool) -> dict:
        with self.lock:
            if not isinstance(ingredient_id, str) or not ingredient_id.strip():
                raise HearthError("bad_request", "Choose an ingredient to exclude.")
            if not self.conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone():
                raise HearthError("missing_ingredient", "That ingredient does not exist.")
            excluded = _flag(excluded)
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

    def _remember_request(self, key: str | None, kind: str, target: str, event_id: str, now: str) -> None:
        if not key:
            return
        self.conn.execute(
            "INSERT INTO idempotency (key, kind, target, event_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (key, kind, target, event_id, now),
        )

    def _replay_request(self, key: str | None, kind: str, target: str) -> dict | None:
        if not key:
            return None
        row = self.conn.execute("SELECT * FROM idempotency WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        if row["kind"] != kind or row["target"] != target:
            raise HearthError("conflict", "That request key was already used for a different action.")
        return {"event_id": row["event_id"], "state": self._state(), "replayed": True}

    def cook(
        self,
        meal_id: str,
        lines: list[dict],
        leftover_servings: float | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        with self.lock:
            if idempotency_key is not None:
                if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
                    raise HearthError("bad_key", "A cook request needs a short idempotency key so a retry cannot deduct twice.")
                idempotency_key = idempotency_key.strip()
            cached = self._replay_request(idempotency_key, "cook", meal_id)
            if cached is not None:
                return cached
            meal = self._require_meal(meal_id)
            if meal["status"] == "cooked":
                raise HearthError("already_cooked", "This meal is already cooked.")
            if not isinstance(lines, (list, tuple)):
                raise HearthError("bad_request", "The deduction lines must be a list.")
            for line in lines:
                if not isinstance(line, dict):
                    raise HearthError("bad_request", "Each deduction line must be an object.")
            if leftover_servings is not None:
                leftover_servings = _number(leftover_servings, "Leftover", minimum=0)
                if leftover_servings > float(meal["servings"]) + 1e-9:
                    raise HearthError("bad_leftover", "The leftover has to be part of the batch.")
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
                self._remember_request(idempotency_key, "cook", meal_id, event_id, now)
                self.conn.commit()
                return {"event_id": event_id, "state": self._state()}

            deductions = []
            for line in lines:
                if not line.get("lot_id"):
                    continue
                lot = self._require_lot(line["lot_id"])
                if lot["certainty"] == "unknown" or lot["quantity"] is None:
                    raise HearthError("unknown_lot", "Set a quantity on this item before cooking deducts it.")
                unit = line.get("unit") or lot["unit"]
                if not isinstance(unit, str):
                    raise HearthError("bad_unit", "Confirm the deduction in the lot's own unit.")
                unit = unit.strip().lower()
                if unit != str(lot["unit"]).strip().lower():
                    raise HearthError("bad_unit", "Confirm the deduction in the lot's own unit.")
                quantity = tidy(_number(line.get("quantity"), "Deduction quantity", minimum=0))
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
            if actual_left > float(meal["servings"]) + 1e-9:
                raise HearthError("bad_leftover", "The leftover has to be part of the batch.")
            portion_notes = []
            portions = self._rows("SELECT * FROM portions WHERE source_meal_id = ?", (meal_id,))
            if not portions and actual_left > 0:
                portion_id = _nid("por")
                self.conn.execute(
                    """INSERT INTO portions (
                        id, source_meal_id, kind, servings, status, allocated_meal_id, label
                    ) VALUES (?, ?, 'actual', ?, 'open', NULL, ?)""",
                    (portion_id, meal_id, actual_left, f"From {meal['spoken']}"),
                )
                portion_notes.append({"id": portion_id, "action": "actual", "created": True, "allocated_meal_id": None})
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
            self._remember_request(idempotency_key, "cook", meal_id, event_id, now)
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
                portion = self.conn.execute("SELECT * FROM portions WHERE id = ?", (note["id"],)).fetchone()
                if portion is None:
                    continue
                if note.get("created"):
                    if not portion["allocated_meal_id"] and portion["status"] == "open":
                        self.conn.execute("DELETE FROM portions WHERE id = ?", (note["id"],))
                        continue
                    self.conn.execute("UPDATE portions SET kind = 'projected' WHERE id = ?", (note["id"],))
                else:
                    restored_status = "allocated" if portion["allocated_meal_id"] else "open"
                    self.conn.execute(
                        "UPDATE portions SET status = ?, kind = 'projected' WHERE id = ?",
                        (restored_status, note["id"],),
                    )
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
