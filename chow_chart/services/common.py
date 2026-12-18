"""Shared errors and small helpers for the kitchen services."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from ..units import KNOWN_UNITS, fmt_qty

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
