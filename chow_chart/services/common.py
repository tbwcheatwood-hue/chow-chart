"""Shared errors and small helpers for the kitchen services."""

from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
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


def _number(value, label: str, *, minimum: float | None = None, strictly_positive: bool = False, allow_none: bool = False):
    """Validate a JSON number. Booleans, NaN, Infinity and strings are rejected."""
    if value is None:
        if allow_none:
            return None
        raise HearthError("bad_quantity", f"{label} must be a number.")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HearthError("bad_quantity", f"{label} must be a number.")
    number = float(value)
    if not math.isfinite(number):
        raise HearthError("bad_quantity", f"{label} must be a finite number.")
    if strictly_positive and number <= 0:
        raise HearthError("bad_quantity", f"{label} must be greater than zero.")
    if minimum is not None and number < minimum:
        raise HearthError("bad_quantity", f"{label} cannot be negative." if minimum == 0 else f"{label} must be at least {minimum}.")
    return number


def _text(value, label: str, *, default: str | None = None) -> str:
    if value is None and default is not None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise HearthError("bad_name", f"{label} must be text.")
    return value.strip()


def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in {"true", "false", "1", "0", "on", "off"}:
        return value.strip().lower() in {"true", "1", "on"}
    raise HearthError("bad_request", f"That flag must be true or false.")


def _parse_day(value, label: str = "day") -> str:
    if not isinstance(value, str) or len(value.strip()) != 10:
        raise HearthError("bad_day", f"{label} must be a date in YYYY-MM-DD form.")
    cleaned = value.strip()
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise HearthError("bad_day", f"{label} must be a date in YYYY-MM-DD form.") from exc
    return parsed.isoformat()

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


_UNICODE_FRACTIONS = {
    "½": "1/2",
    "⅓": "1/3",
    "⅔": "2/3",
    "¼": "1/4",
    "¾": "3/4",
    "⅛": "1/8",
    "⅜": "3/8",
    "⅝": "5/8",
    "⅞": "7/8",
}
_QUICK_QTY = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
_QUICK = re.compile(
    rf"^(?P<name>.+?)(?:\s+(?P<qty>{_QUICK_QTY})\s+(?P<unit>[A-Za-z]+))?(?:\s+(?P<loc>fridge|freezer|cupboard))?$",
    re.IGNORECASE,
)


def _quick_quantity(raw: str) -> float:
    text = " ".join(raw.split())
    try:
        if " " in text:
            whole, frac = text.split(" ", 1)
            value = Fraction(int(whole)) + Fraction(frac)
        else:
            value = Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise HearthError("bad_quantity", "Use a quantity like 100, 1/2, or 1 1/2.") from exc
    number = float(value)
    if number <= 0:
        raise HearthError("bad_quantity", "A known quantity has to be greater than zero.")
    return number


def _parse_quick(line: str) -> dict:
    if not isinstance(line, str):
        raise HearthError("bad_name", "Write an ingredient, a quantity, and a place. Example: spinach 100 g fridge")
    text = line
    for char, repl in _UNICODE_FRACTIONS.items():
        text = text.replace(char, f" {repl} ")
    text = " ".join(text.split())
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
            "quantity": _quick_quantity(qty_raw),
            "unit": unit.lower(),
            "location": loc,
            "certainty": "known",
        }
    return {"name": name, "quantity": None, "unit": "each", "location": loc, "certainty": "unknown"}
