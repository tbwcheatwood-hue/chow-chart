"""Shopping list and idempotent receipts."""

from __future__ import annotations

import json

from ..engine import project
from ..units import KNOWN_UNITS, tidy
from .common import HearthError, LOCATIONS, _nid, _now, _on_hand_note


class ShoppingMixin:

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
