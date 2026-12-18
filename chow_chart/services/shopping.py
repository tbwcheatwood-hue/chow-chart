"""Shopping list and idempotent receipts."""

from __future__ import annotations

import json

from ..engine import project
from ..units import KNOWN_UNITS, ConversionError, convert, sum_compatible, tidy
from .common import HearthError, LOCATIONS, _flag, _nid, _now, _number, _on_hand_note

# Display order for the shop. Aisles already in the kitchen come first.
DEFAULT_AISLE_ORDER = ["Produce", "Dairy", "Tins", "Dry goods", "Frozen", "Spices", "Other"]


def _collapse_shortages(rows: list[dict]) -> list[dict]:
    """One suggestion per ingredient when the units share a dimension."""
    buckets: list[list[dict]] = []
    for row in rows:
        placed = False
        if row.get("short_qty") is not None:
            for bucket in buckets:
                if bucket[0].get("ingredient_id") != row.get("ingredient_id"):
                    continue
                trial = [(item["short_qty"], item["unit"]) for item in bucket]
                trial.append((row["short_qty"], row["unit"]))
                try:
                    sum_compatible(trial)
                except ConversionError:
                    continue
                bucket.append(row)
                placed = True
                break
        if not placed:
            buckets.append([row])
    merged = []
    for bucket in buckets:
        if len(bucket) == 1:
            merged.append(bucket[0])
            continue
        total, unit = sum_compatible([(item["short_qty"], item["unit"]) for item in bucket])
        base = dict(bucket[0])
        causes = []
        estimate = False
        physical_unknown = False
        for item in bucket:
            estimate = estimate or bool(item.get("estimate"))
            physical_unknown = physical_unknown or bool(item.get("physical_unknown"))
            for cause in item.get("causes") or []:
                copied = dict(cause)
                qty = copied.get("short_qty")
                if qty is not None and item["unit"] != unit:
                    copied["short_qty"] = tidy(convert(float(qty), item["unit"], unit))
                causes.append(copied)
        physical_source = next((item for item in bucket if item["unit"] == unit), bucket[0])
        physical = physical_source.get("physical_qty") or 0
        if physical_source["unit"] != unit:
            physical = tidy(convert(float(physical), physical_source["unit"], unit))
        base["unit"] = unit
        base["short_qty"] = total
        base["causes"] = causes
        base["estimate"] = estimate
        base["physical_unknown"] = physical_unknown
        base["physical_qty"] = physical
        merged.append(base)
    return merged


class ShoppingMixin:
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        original = cls.__dict__.get("_state")
        if original is None or getattr(original, "_aisle_wrapped", False):
            return

        def _state(self, *args, **kwargs):
            payload = original(self, *args, **kwargs)
            shop = payload.get("shop") if isinstance(payload, dict) else None
            if isinstance(shop, dict):
                shop["aisle_order"] = list(DEFAULT_AISLE_ORDER)
            return payload

        _state._aisle_wrapped = True
        cls._state = _state

    def _reconcile(self, proj: dict | None = None) -> None:
        if proj is None:
            proj = project(self._world())
        wanted = {}
        for row in _collapse_shortages(proj["shop"]):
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
            if not isinstance(label, str) or not label.strip():
                raise HearthError("bad_name", "Write what you want to buy.")
            if aisle is None:
                aisle = "Other"
            if not isinstance(aisle, str) or not aisle.strip():
                raise HearthError("bad_request", "Aisle must be text.")
            amount = _number(amount, "Amount", minimum=0, allow_none=True)
            if unit is not None:
                if not isinstance(unit, str) or unit.strip().lower() not in KNOWN_UNITS:
                    raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
                unit = unit.strip().lower()
            if amount is None:
                unit = None
            self.conn.execute(
                """INSERT INTO shop_items (
                    id, origin, label, aisle, amount_needed, unit, causes_json, checked, created_at
                ) VALUES (?, 'manual', ?, ?, ?, ?, '[]', 0, ?)""",
                (_nid("shop"), label.strip(), aisle.strip(), amount, unit, _now()),
            )
            self.conn.commit()
            return {"state": self._state()}

    def check_shop(self, item_id: str, checked: bool) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT id FROM shop_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise HearthError("missing_item", "That list item is gone.")
            checked = _flag(checked)
            self.conn.execute("UPDATE shop_items SET checked = ? WHERE id = ?", (1 if checked else 0, item_id))
            self.conn.commit()
            # Checking never touches lots. Return stock alongside state for tests.
            return {"state": self._state(), "lots": self._lots(active_only=True)}

    def set_package_note(self, item_id: str, note: str) -> dict:
        with self.lock:
            if not self.conn.execute("SELECT 1 FROM shop_items WHERE id = ?", (item_id,)).fetchone():
                raise HearthError("missing_item", "That list item is gone.")
            if note is None:
                note = ""
            if not isinstance(note, str):
                raise HearthError("bad_request", "The package note must be text.")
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
            if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
                raise HearthError("bad_key", "A receipt needs an idempotency key so a double tap cannot add stock twice.")
            idempotency_key = idempotency_key.strip()
            existing = self.conn.execute(
                "SELECT * FROM receipts WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing:
                return {"replayed": True, "receipt_id": existing["id"], "lot_id": existing["lot_id"], "state": self._state()}
            if not isinstance(unit, str) or unit.strip().lower() not in KNOWN_UNITS:
                raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
            if location not in LOCATIONS:
                raise HearthError("bad_location", "Location is fridge, freezer, or cupboard.")
            quantity = tidy(_number(quantity, "Quantity", strictly_positive=True))
            if shop_item_id is not None and not isinstance(shop_item_id, str):
                raise HearthError("bad_request", "That list item does not exist.")
            if ingredient_id is not None and not isinstance(ingredient_id, str):
                raise HearthError("bad_request", "Say which ingredient arrived.")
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
            if not self.conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone():
                raise HearthError("unmatched", "Say which ingredient arrived.")
            unit = unit.strip().lower()
            lot_id = self._insert_lot(ingredient_id, location, quantity, unit, "known", sample=0)
            receipt_id = _nid("rcp")
            now = _now()
            self.conn.execute(
                """INSERT INTO receipts (
                    id, idempotency_key, shop_item_id, ingredient_id, lot_id, quantity, unit, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (receipt_id, idempotency_key, shop_item_id, ingredient_id, lot_id, quantity, unit, now),
            )
            self.conn.execute(
                "INSERT INTO events (id, kind, payload_json, created_at) VALUES (?, 'restock', ?, ?)",
                ( _nid("evt"), json.dumps({"receipt_id": receipt_id, "lot_id": lot_id}), now),
            )
            self._reconcile()
            self.conn.commit()
            return {"replayed": False, "receipt_id": receipt_id, "lot_id": lot_id, "state": self._state()}
