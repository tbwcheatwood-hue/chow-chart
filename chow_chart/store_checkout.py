"""Store profiles, par-level staples, and shop-to-pantry checkout.

Self-contained service functions over an existing sqlite connection
(``row_factory = sqlite3.Row``). It creates the tables it needs with
``CREATE TABLE IF NOT EXISTS`` via ``ensure_tables(conn)``, so it is safe to
call before or after the orchestrator's schema migration.

DDL (also available as ``DDL``)::

    CREATE TABLE IF NOT EXISTS store_profiles (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      kind TEXT NOT NULL DEFAULT 'Supermarket',
      aisle_tags TEXT NOT NULL DEFAULT '[]',
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS aisle_store (
      aisle TEXT PRIMARY KEY,
      store_id TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS item_store (
      shop_item_id TEXT PRIMARY KEY,
      store_id TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS pantry_staples (
      ingredient_id TEXT PRIMARY KEY,
      min_qty REAL NOT NULL DEFAULT 0,
      unit TEXT NOT NULL DEFAULT 'each',
      store_id TEXT,
      created_at TEXT NOT NULL
    );

Wire-up hooks for the HTTP layer::

    from . import store_checkout as sc

    sc.ensure_tables(hearth.conn)
    sc.list_stores(hearth.conn) / sc.upsert_store(conn, data)
    sc.detect_low_staples(conn) / sc.add_low_staples_to_shopping(conn)
    sc.checkout_checked_items(conn, location=None)
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import date, datetime, timedelta, timezone

from .services.common import HearthError
from .units import KNOWN_UNITS, ConversionError, convert, sum_compatible, tidy

DDL = (
    """CREATE TABLE IF NOT EXISTS store_profiles (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL DEFAULT 'Supermarket',
        aisle_tags TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS aisle_store (
        aisle TEXT PRIMARY KEY,
        store_id TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS item_store (
        shop_item_id TEXT PRIMARY KEY,
        store_id TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS pantry_staples (
        ingredient_id TEXT PRIMARY KEY,
        min_qty REAL NOT NULL DEFAULT 0,
        unit TEXT NOT NULL DEFAULT 'each',
        store_id TEXT,
        created_at TEXT NOT NULL
    )""",
)

STORE_KINDS = ("Supermarket", "Warehouse/Bulk", "Butcher", "Market")

# (days until estimated use-by, default pantry location) by aisle or category.
SHELF_LIFE = {
    "Produce": (7, "fridge"),
    "Dairy": (10, "fridge"),
    "Frozen": (180, "freezer"),
    "Tins": (365, "cupboard"),
    "Dry goods": (365, "cupboard"),
    "Spices": (540, "cupboard"),
    "Bakery": (4, "fridge"),
    "Meat": (3, "fridge"),
    "Butcher": (3, "fridge"),
    "Protein": (3, "fridge"),
    "Seafood": (2, "fridge"),
    "Other": (14, "cupboard"),
}

_FROZEN_HINTS = ("frozen", "freezer", "ice cream")
_PRODUCE_HINTS = ("produce", "vegetable", "fruit", "greens", "herb")
_DAIRY_HINTS = ("dairy", "milk", "cheese", "yogurt", "egg")
_MEAT_HINTS = ("meat", "butcher", "poultry", "chicken", "beef", "pork", "fish", "seafood", "protein")
_BAKERY_HINTS = ("bakery", "bread", "bun")
_PANTRY_HINTS = ("tin", "can", "dry", "spice", "grain", "pasta", "rice", "baking", "cupboard")


def _now(now: str | None = None) -> str:
    if now:
        return str(now)
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _nid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HearthError("bad_name", f"{label} must be text.")
    return value.strip()


def _store_exists(conn, store_id: str) -> bool:
    return conn.execute("SELECT 1 FROM store_profiles WHERE id = ?", (store_id,)).fetchone() is not None


def _tags(raw) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except json.JSONDecodeError:
            raw = []
    if not isinstance(raw, (list, tuple)):
        return []
    seen: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item.strip() not in seen:
            seen.append(item.strip())
    return seen


def ensure_tables(conn) -> None:
    for statement in DDL:
        conn.execute(statement)


def _store_row(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "aisle_tags": _tags(row["aisle_tags"]),
        "created_at": row["created_at"],
    }


def list_stores(conn) -> list[dict]:
    ensure_tables(conn)
    rows = conn.execute("SELECT * FROM store_profiles ORDER BY name COLLATE NOCASE, id").fetchall()
    return [_store_row(row) for row in rows]


def upsert_store(conn, data: dict) -> dict:
    ensure_tables(conn)
    if not isinstance(data, dict):
        raise HearthError("bad_request", "Store data must be an object.")
    name = _text(data.get("name"), "Store name")
    kind = data.get("kind") if isinstance(data.get("kind"), str) and data.get("kind").strip() else "Supermarket"
    kind = kind.strip()
    if kind not in STORE_KINDS:
        # Keep the list friendly; an unknown kind is still stored as text.
        kind = kind[:60]
    tags = _tags(data.get("aisle_tags"))
    store_id = data.get("id")
    if store_id is not None:
        if not isinstance(store_id, str) or not store_id.strip():
            raise HearthError("bad_request", "Store id must be text.")
        store_id = store_id.strip()
    now = _now()
    if store_id and _store_exists(conn, store_id):
        conn.execute(
            "UPDATE store_profiles SET name = ?, kind = ?, aisle_tags = ? WHERE id = ?",
            (name, kind, json.dumps(tags), store_id),
        )
    else:
        if not store_id:
            store_id = _nid("store")
        conn.execute(
            "INSERT INTO store_profiles (id, name, kind, aisle_tags, created_at) VALUES (?, ?, ?, ?, ?)",
            (store_id, name, kind, json.dumps(tags), now),
        )
    conn.commit()
    row = conn.execute("SELECT * FROM store_profiles WHERE id = ?", (store_id,)).fetchone()
    return _store_row(row)


def delete_store(conn, store_id: str) -> dict:
    ensure_tables(conn)
    if not isinstance(store_id, str) or not store_id.strip():
        raise HearthError("bad_request", "Store id is required.")
    found = _store_exists(conn, store_id)
    conn.execute("DELETE FROM store_profiles WHERE id = ?", (store_id,))
    conn.execute("DELETE FROM aisle_store WHERE store_id = ?", (store_id,))
    conn.execute("DELETE FROM item_store WHERE store_id = ?", (store_id,))
    conn.execute("UPDATE pantry_staples SET store_id = NULL WHERE store_id = ?", (store_id,))
    conn.commit()
    return {"deleted": found, "store_id": store_id}


def set_item_store(conn, shop_item_id: str, store_id: str | None) -> dict:
    ensure_tables(conn)
    if not isinstance(shop_item_id, str) or not shop_item_id.strip():
        raise HearthError("bad_request", "Shop item id is required.")
    if not conn.execute("SELECT 1 FROM shop_items WHERE id = ?", (shop_item_id,)).fetchone():
        raise HearthError("missing_item", "That list item is gone.")
    if store_id is None or (isinstance(store_id, str) and not store_id.strip()):
        conn.execute("DELETE FROM item_store WHERE shop_item_id = ?", (shop_item_id,))
        conn.commit()
        return {"shop_item_id": shop_item_id, "store_id": None}
    if not isinstance(store_id, str) or not _store_exists(conn, store_id):
        raise HearthError("missing_store", "That store does not exist.")
    conn.execute(
        "INSERT INTO item_store (shop_item_id, store_id) VALUES (?, ?) "
        "ON CONFLICT(shop_item_id) DO UPDATE SET store_id = excluded.store_id",
        (shop_item_id, store_id),
    )
    conn.commit()
    return {"shop_item_id": shop_item_id, "store_id": store_id}


def set_aisle_store(conn, aisle: str, store_id: str | None) -> dict:
    ensure_tables(conn)
    aisle_name = _text(aisle, "Aisle")
    if store_id is None or (isinstance(store_id, str) and not store_id.strip()):
        conn.execute("DELETE FROM aisle_store WHERE aisle = ?", (aisle_name,))
        conn.commit()
        return {"aisle": aisle_name, "store_id": None}
    if not isinstance(store_id, str) or not _store_exists(conn, store_id):
        raise HearthError("missing_store", "That store does not exist.")
    conn.execute(
        "INSERT INTO aisle_store (aisle, store_id) VALUES (?, ?) "
        "ON CONFLICT(aisle) DO UPDATE SET store_id = excluded.store_id",
        (aisle_name, store_id),
    )
    conn.commit()
    return {"aisle": aisle_name, "store_id": store_id}


def store_for_item(conn, item: dict, aisle_index: dict[str, str], item_index: dict[str, str]) -> str | None:
    item_id = item.get("id")
    if item_id in item_index:
        return item_index[item_id]
    aisle = item.get("aisle") or "Other"
    return aisle_index.get(aisle)


def filter_shop_for_store(conn, store_id: str | None, *, include_untagged: bool = True) -> list[dict]:
    """Return shop items that belong to one store.

    An explicit item tag wins over the aisle tag. With ``include_untagged`` the
    items with no tag at all stay visible so the list is never mysteriously empty.
    """
    ensure_tables(conn)
    if store_id is not None and (not isinstance(store_id, str) or not _store_exists(conn, store_id)):
        raise HearthError("missing_store", "That store does not exist.")
    item_index = {
        row["shop_item_id"]: row["store_id"]
        for row in conn.execute("SELECT shop_item_id, store_id FROM item_store")
    }
    aisle_index = {
        row["aisle"]: row["store_id"]
        for row in conn.execute("SELECT aisle, store_id FROM aisle_store")
    }
    rows = [dict(row) for row in conn.execute("SELECT * FROM shop_items ORDER BY aisle, origin, label")]
    if store_id is None:
        for item in rows:
            item["store_id"] = store_for_item(conn, item, aisle_index, item_index)
        return rows
    picked = []
    for item in rows:
        owner = store_for_item(conn, item, aisle_index, item_index)
        item["store_id"] = owner
        if owner == store_id or (owner is None and include_untagged):
            picked.append(item)
    return picked


def _ingredient_facts(conn, ingredient_id: str) -> dict:
    row = conn.execute("SELECT * FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
    if not row:
        return {}
    facts = dict(row)
    packages = {
        item["unit"]: item["grams"]
        for item in conn.execute("SELECT unit, grams FROM ingredient_packages WHERE ingredient_id = ?", (ingredient_id,))
    }
    facts["packages"] = packages
    return facts


def list_staples(conn) -> list[dict]:
    ensure_tables(conn)
    rows = conn.execute(
        """SELECT s.*, i.name AS name, i.aisle AS aisle
           FROM pantry_staples s
           LEFT JOIN ingredients i ON i.id = s.ingredient_id
           ORDER BY COALESCE(i.name, s.ingredient_id) COLLATE NOCASE"""
    ).fetchall()
    return [
        {
            "ingredient_id": row["ingredient_id"],
            "name": row["name"] or row["ingredient_id"],
            "aisle": row["aisle"] or "Other",
            "min_qty": row["min_qty"],
            "unit": row["unit"],
            "store_id": row["store_id"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def upsert_staple(conn, data: dict) -> dict:
    ensure_tables(conn)
    if not isinstance(data, dict):
        raise HearthError("bad_request", "Staple data must be an object.")
    ingredient_id = data.get("ingredient_id")
    if not isinstance(ingredient_id, str) or not ingredient_id.strip():
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HearthError("bad_name", "Choose an ingredient for the staple.")
        row = conn.execute(
            "SELECT id FROM ingredients WHERE lower(name) = lower(?)", (name.strip(),)
        ).fetchone()
        if not row:
            raise HearthError("missing_ingredient", "That ingredient does not exist.")
        ingredient_id = row["id"]
    ingredient_id = ingredient_id.strip()
    if not conn.execute("SELECT 1 FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone():
        raise HearthError("missing_ingredient", "That ingredient does not exist.")
    min_qty = data.get("min_qty", 0)
    if isinstance(min_qty, bool) or not isinstance(min_qty, (int, float)):
        raise HearthError("bad_quantity", "Minimum quantity must be a number.")
    min_qty = float(min_qty)
    if not math.isfinite(min_qty) or min_qty < 0:
        raise HearthError("bad_quantity", "Minimum quantity cannot be negative.")
    unit = data.get("unit", "each")
    if not isinstance(unit, str) or unit.strip().lower() not in KNOWN_UNITS:
        raise HearthError("bad_unit", f"Unknown unit “{unit}”.")
    unit = unit.strip().lower()
    store_id = data.get("store_id")
    if store_id is not None:
        if not isinstance(store_id, str) or not store_id.strip():
            store_id = None
        elif not _store_exists(conn, store_id):
            raise HearthError("missing_store", "That store does not exist.")
    now = _now()
    conn.execute(
        """INSERT INTO pantry_staples (ingredient_id, min_qty, unit, store_id, created_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(ingredient_id) DO UPDATE SET
             min_qty = excluded.min_qty,
             unit = excluded.unit,
             store_id = excluded.store_id""",
        (ingredient_id, min_qty, unit, store_id, now),
    )
    conn.commit()
    for staple in list_staples(conn):
        if staple["ingredient_id"] == ingredient_id:
            return staple
    raise HearthError("missing_ingredient", "That ingredient does not exist.")


def delete_staple(conn, ingredient_id: str) -> dict:
    ensure_tables(conn)
    if not isinstance(ingredient_id, str) or not ingredient_id.strip():
        raise HearthError("bad_request", "Ingredient id is required.")
    found = conn.execute("SELECT 1 FROM pantry_staples WHERE ingredient_id = ?", (ingredient_id,)).fetchone() is not None
    conn.execute("DELETE FROM pantry_staples WHERE ingredient_id = ?", (ingredient_id,))
    conn.commit()
    return {"deleted": found, "ingredient_id": ingredient_id}


def _on_hand(conn, ingredient_id: str, target_unit: str, facts: dict) -> tuple[float, str]:
    lots = conn.execute(
        """SELECT quantity, unit FROM lots
           WHERE ingredient_id = ? AND active = 1 AND certainty IN ('known', 'estimate')
             AND quantity IS NOT NULL""",
        (ingredient_id,),
    ).fetchall()
    if not lots:
        return 0.0, target_unit
    pairs = []
    for row in lots:
        try:
            qty = float(row["quantity"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(qty) or qty < 0:
            continue
        pairs.append((qty, str(row["unit"] or "").strip().lower()))
    if not pairs:
        return 0.0, target_unit
    total, unit = 0.0, target_unit
    try:
        total, unit = sum_compatible(pairs)
    except ConversionError:
        direct = [(qty, u) for qty, u in pairs if u == target_unit]
        if not direct:
            direct = [(qty, u) for qty, u in pairs if u == pairs[0][1]]
        if not direct:
            return 0.0, target_unit
        try:
            total, unit = sum_compatible(direct)
        except ConversionError:
            return 0.0, target_unit
    if unit != target_unit:
        try:
            total = tidy(convert(total, unit, target_unit, facts)) or 0.0
            unit = target_unit
        except ConversionError:
            pass
    return float(total), unit


def detect_low_staples(conn) -> list[dict]:
    """Staples whose active pantry stock is below the par level."""
    ensure_tables(conn)
    low: list[dict] = []
    for staple in list_staples(conn):
        facts = _ingredient_facts(conn, staple["ingredient_id"])
        try:
            min_qty = float(staple["min_qty"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(min_qty) or min_qty < 0:
            continue
        on_hand, on_hand_unit = _on_hand(conn, staple["ingredient_id"], staple["unit"], facts)
        shortfall = tidy(max(0.0, min_qty - on_hand)) or 0.0
        if shortfall <= 0:
            continue
        low.append(
            {
                "ingredient_id": staple["ingredient_id"],
                "name": staple["name"],
                "aisle": staple["aisle"],
                "min_qty": staple["min_qty"],
                "unit": staple["unit"],
                "on_hand_qty": on_hand,
                "on_hand_unit": on_hand_unit,
                "shortfall": shortfall,
                "store_id": staple["store_id"],
            }
        )
    return low


def add_low_staples_to_shopping(conn, store_id: str | None = None, now: str | None = None) -> dict:
    """Add one manual list item per low staple. Does not duplicate open items."""
    ensure_tables(conn)
    if store_id is not None and not _store_exists(conn, store_id):
        raise HearthError("missing_store", "That store does not exist.")
    now = _now(now)
    added = []
    existing = []
    for low in detect_low_staples(conn):
        if store_id is not None and low["store_id"] not in (None, store_id):
            continue
        duplicate = conn.execute(
            """SELECT id FROM shop_items
               WHERE origin = 'manual' AND checked = 0
                 AND (ingredient_id = ? OR lower(label) = lower(?))""",
            (low["ingredient_id"], low["name"]),
        ).fetchone()
        if duplicate:
            existing.append({"ingredient_id": low["ingredient_id"], "shop_item_id": duplicate["id"]})
            continue
        item_id = _nid("shop")
        conn.execute(
            """INSERT INTO shop_items (
                id, origin, ingredient_id, unit, label, aisle, amount_needed, on_hand_note,
                causes_json, checked, created_at
            ) VALUES (?, 'manual', ?, ?, ?, ?, ?, ?, '[]', 0, ?)""",
            (
                item_id,
                low["ingredient_id"],
                low["unit"],
                low["name"],
                low["aisle"] or "Other",
                low["shortfall"],
                f"Below par: {tidy(low['on_hand_qty'])} {low['on_hand_unit']} on hand.",
                now,
            ),
        )
        added.append(
            {
                "ingredient_id": low["ingredient_id"],
                "shop_item_id": item_id,
                "label": low["name"],
                "quantity": low["shortfall"],
                "unit": low["unit"],
            }
        )
    if added:
        conn.commit()
    return {"added": added, "existing": existing, "count": len(added)}


def _category_for_aisle(aisle: str | None) -> str:
    name = (aisle or "Other").strip()
    if name in SHELF_LIFE:
        return name
    lowered = name.lower()
    for hints, category in (
        (_FROZEN_HINTS, "Frozen"),
        (_PRODUCE_HINTS, "Produce"),
        (_DAIRY_HINTS, "Dairy"),
        (_MEAT_HINTS, "Meat"),
        (_BAKERY_HINTS, "Bakery"),
        (_PANTRY_HINTS, "Tins"),
    ):
        if any(hint in lowered for hint in hints):
            return category
    return "Other"


def shelf_life_for(aisle: str | None) -> tuple[int, str]:
    """Return ``(days, default_location)`` for an aisle or category name."""
    category = _category_for_aisle(aisle)
    return SHELF_LIFE.get(category, SHELF_LIFE["Other"])


def _resolve_checkout_ingredient(conn, item: dict) -> str | None:
    ingredient_id = item.get("ingredient_id")
    if isinstance(ingredient_id, str) and ingredient_id.strip():
        row = conn.execute("SELECT id FROM ingredients WHERE id = ?", (ingredient_id,)).fetchone()
        if row:
            return row["id"]
    label = (item.get("label") or "").strip().lower()
    if not label:
        return None
    row = conn.execute("SELECT id FROM ingredients WHERE lower(name) = ?", (label,)).fetchone()
    if row:
        return row["id"]
    alias = conn.execute(
        "SELECT ingredient_id FROM aliases WHERE lower(alias) = ? AND status = 'confirmed'", (label,)
    ).fetchone()
    if alias:
        return alias["ingredient_id"]
    return None


def _merge_into_lot(conn, ingredient_id: str, location: str, quantity: float, unit: str, now: str) -> str | None:
    """Fold a purchase into an existing active lot when units convert. Returns lot id."""
    facts = _ingredient_facts(conn, ingredient_id)
    lots = conn.execute(
        """SELECT * FROM lots
           WHERE ingredient_id = ? AND location = ? AND active = 1 AND sample = 0
             AND certainty = 'known' AND quantity IS NOT NULL
           ORDER BY acquired_on DESC, id LIMIT 20""",
        (ingredient_id, location),
    ).fetchall()
    for lot in lots:
        try:
            existing = float(lot["quantity"])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(existing) or existing < 0:
            continue
        lot_unit = str(lot["unit"] or "").lower()
        if lot_unit == unit:
            extra = float(quantity)
        else:
            try:
                extra = convert(quantity, unit, lot_unit, facts)
            except ConversionError:
                continue
            if not math.isfinite(extra):
                continue
        merged = tidy(existing + extra)
        if merged is None or merged < 0:
            continue
        conn.execute(
            "UPDATE lots SET quantity = ?, updated_at = ? WHERE id = ?",
            (merged, now, lot["id"]),
        )
        return lot["id"]
    return None


def checkout_checked_items(
    conn,
    *,
    location: str | None = None,
    now: str | None = None,
) -> dict:
    """Turn checked shop items into pantry lots.

    ``location=None`` picks a sensible place per aisle (frozen goes to the
    freezer, dry goods to the cupboard, fresh food to the fridge). An explicit
    location wins, except that frozen aisles still go to the freezer.

    Replay-safe: each shop item is claimed with a conditional DELETE inside an
    immediate transaction before any stock is written, so a double tap or two
    concurrent requests can never add the same purchase twice.
    """
    ensure_tables(conn)
    now_text = _now(now)
    try:
        acquired = date.fromisoformat(now_text[:10])
    except ValueError:
        acquired = date.today()
    started = False
    if not conn.in_transaction:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except Exception:  # noqa: BLE001 — a driver without explicit BEGIN still gets atomic claims
            started = False
        else:
            started = True
    moved = []
    skipped = []
    try:
        rows = conn.execute(
            "SELECT * FROM shop_items WHERE checked = 1 ORDER BY aisle, label"
        ).fetchall()
        for row in rows:
            item = dict(row)
            aisle = item.get("aisle") or "Other"
            days, aisle_location = shelf_life_for(aisle)
            category = _category_for_aisle(aisle)
            if category == "Frozen":
                place = "freezer"
            elif location in ("fridge", "freezer", "cupboard"):
                place = location
            else:
                place = aisle_location
            ingredient_id = _resolve_checkout_ingredient(conn, item)
            if ingredient_id is None:
                skipped.append({"shop_item_id": item["id"], "label": item["label"], "reason": "unmatched_ingredient"})
                continue
            raw_quantity = item.get("amount_needed")
            unit = str(item.get("unit") or "").strip().lower()
            try:
                qty_num = float(raw_quantity) if raw_quantity is not None else None
            except (TypeError, ValueError):
                qty_num = None
            if qty_num is None or not math.isfinite(qty_num) or qty_num <= 0 or unit not in KNOWN_UNITS:
                skipped.append({"shop_item_id": item["id"], "label": item["label"], "reason": "no_known_amount"})
                continue
            quantity = tidy(qty_num)
            if quantity is None or quantity <= 0:
                skipped.append({"shop_item_id": item["id"], "label": item["label"], "reason": "no_known_amount"})
                continue
            # Claim this row atomically. A replay or concurrent request that
            # already consumed it sees rowcount 0 and skips without restocking.
            claimed = conn.execute(
                "DELETE FROM shop_items WHERE id = ? AND checked = 1",
                (item["id"],),
            )
            if claimed.rowcount != 1:
                continue
            conn.execute("DELETE FROM item_store WHERE shop_item_id = ?", (item["id"],))
            expires_on = (acquired + timedelta(days=days)).isoformat()
            note = f"Use by {expires_on}"
            lot_id = _merge_into_lot(conn, ingredient_id, place, quantity, unit, now_text)
            if lot_id is None:
                lot_id = _nid("lot")
                conn.execute(
                    """INSERT INTO lots (
                        id, ingredient_id, location, quantity, unit, certainty, use_first,
                        label, acquired_on, pack_date, note, sample, active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'known', 0, ?, ?, NULL, ?, 0, 1, ?, ?)""",
                    (
                        lot_id,
                        ingredient_id,
                        place,
                        quantity,
                        unit,
                        "Bought at checkout",
                        acquired.isoformat(),
                        note,
                        now_text,
                        now_text,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE lots SET note = COALESCE(NULLIF(note, ''), ?) WHERE id = ?",
                    (note, lot_id),
                )
            moved.append(
                {
                    "shop_item_id": item["id"],
                    "lot_id": lot_id,
                    "ingredient_id": ingredient_id,
                    "name": item["label"],
                    "quantity": quantity,
                    "unit": unit,
                    "location": place,
                    "expires_on": expires_on,
                }
            )
        if moved or started:
            conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    return {"moved": moved, "skipped": skipped, "count": len(moved)}


def low_staples_summary(conn) -> dict:
    """Small helper for GET responses: staples, low list, and store filter data."""
    ensure_tables(conn)
    return {
        "staples": list_staples(conn),
        "low": detect_low_staples(conn),
        "stores": list_stores(conn),
    }
