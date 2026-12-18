"""Pantry lots and quick-add."""

from __future__ import annotations

from datetime import date

from ..units import KNOWN_UNITS
from .common import HearthError, LOCATIONS, _nid, _now, _parse_quick


class PantryMixin:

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
