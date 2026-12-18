"""Honest unit conversion.

Weight converts within weight, volume within volume, and "each" only to
itself. Cups become grams only with a reviewed ingredient density. A can
stays a can unless that package's weight was recorded on purpose.
"""

from __future__ import annotations

WEIGHT_TO_G = {
    "g": 1.0,
    "kg": 1000.0,
    "oz": 28.349523125,
    "lb": 453.59237,
}
VOLUME_TO_ML = {
    "ml": 1.0,
    "l": 1000.0,
    "cup": 240.0,
    "tbsp": 15.0,
    "tsp": 5.0,
}
# Counts that are not interchangeable. "1 can" is not "1 each".
ISOLATED_COUNTS = ("can", "clove", "loaf", "head", "bunch", "slice", "jar", "block")
KNOWN_UNITS = set(WEIGHT_TO_G) | set(VOLUME_TO_ML) | {"each"} | set(ISOLATED_COUNTS)


class ConversionError(Exception):
    """No reviewed path between these units for this ingredient."""


def dimension(unit: str) -> str | None:
    u = (unit or "").strip().lower()
    if u in WEIGHT_TO_G:
        return "weight"
    if u in VOLUME_TO_ML:
        return "volume"
    if u == "each" or u in ISOLATED_COUNTS:
        return "count"
    return None


def _packages(ingredient: dict | None) -> dict:
    if not ingredient:
        return {}
    return dict(ingredient.get("packages") or {})


def to_grams(qty: float, unit: str, ingredient: dict | None) -> float:
    """Convert a quantity into grams when a reviewed path exists."""
    u = unit.strip().lower()
    if u in WEIGHT_TO_G:
        return float(qty) * WEIGHT_TO_G[u]
    if u in VOLUME_TO_ML:
        density = ingredient.get("grams_per_ml") if ingredient else None
        if not density:
            raise ConversionError(
                "No reviewed grams-per-millilitre for this ingredient, so cups and millilitres stay off the scale."
            )
        return float(qty) * VOLUME_TO_ML[u] * float(density)
    if u == "each":
        each = ingredient.get("grams_per_each") if ingredient else None
        if not each:
            raise ConversionError("No reviewed weight for one of these, so a count stays a count.")
        return float(qty) * float(each)
    packages = _packages(ingredient)
    if u in packages:
        return float(qty) * float(packages[u])
    raise ConversionError(f"No reviewed conversion for “{u}”.")


def from_grams(grams: float, unit: str, ingredient: dict | None) -> float:
    u = unit.strip().lower()
    if u in WEIGHT_TO_G:
        return float(grams) / WEIGHT_TO_G[u]
    if u in VOLUME_TO_ML:
        density = ingredient.get("grams_per_ml") if ingredient else None
        if not density:
            raise ConversionError(
                "No reviewed grams-per-millilitre for this ingredient, so cups and millilitres stay off the scale."
            )
        return float(grams) / (VOLUME_TO_ML[u] * float(density))
    if u == "each":
        each = ingredient.get("grams_per_each") if ingredient else None
        if not each:
            raise ConversionError("No reviewed weight for one of these, so a count stays a count.")
        return float(grams) / float(each)
    packages = _packages(ingredient)
    if u in packages:
        return float(grams) / float(packages[u])
    raise ConversionError(f"No reviewed conversion for “{u}”.")


def convert(qty: float, src: str, dst: str, ingredient: dict | None = None) -> float:
    s = (src or "").strip().lower()
    d = (dst or "").strip().lower()
    if s not in KNOWN_UNITS:
        raise ConversionError(f"Unknown unit “{s}”.")
    if d not in KNOWN_UNITS:
        raise ConversionError(f"Unknown unit “{d}”.")
    if s == d:
        return float(qty)
    # Same family, no ingredient facts required.
    if s in WEIGHT_TO_G and d in WEIGHT_TO_G:
        return float(qty) * WEIGHT_TO_G[s] / WEIGHT_TO_G[d]
    if s in VOLUME_TO_ML and d in VOLUME_TO_ML:
        return float(qty) * VOLUME_TO_ML[s] / VOLUME_TO_ML[d]
    if s == "each" and d == "each":
        return float(qty)
    return from_grams(to_grams(qty, s, ingredient), d, ingredient)


def _sum_unit(units: list[str], kind: str) -> str:
    """One unit for a single dimension. Density is never applied here."""
    present = set(units)
    if kind == "weight":
        metric = present <= {"g", "kg"}
        imperial = present <= {"oz", "lb"}
        if metric:
            return "g"
        if imperial:
            return "lb" if "lb" in present else "oz"
        return "g"
    metric = present <= {"ml", "l"}
    kitchen = present <= {"cup", "tbsp", "tsp"}
    if metric:
        return "ml"
    if kitchen:
        if "cup" in present:
            return "cup"
        if "tbsp" in present:
            return "tbsp"
        return "tsp"
    return "ml"


def sum_compatible(pairs) -> tuple[float, str]:
    """Add quantities that share a dimension. Return one total and one unit.

    g + kg becomes grams. oz + lb becomes pounds (or grams if metric weight
    is in the same sum). tbsp + cup becomes cups, and a mix with millilitres
    becomes millilitres. Identical counts add. A can is not grams, and a can
    is not a clove.
    """
    items = list(pairs)
    if not items:
        raise ConversionError("There is no quantity to add.")
    normalized: list[tuple[float, str, str]] = []
    for qty, unit in items:
        name = (unit or "").strip().lower()
        kind = dimension(name)
        if kind is None:
            raise ConversionError(f"Unknown unit “{name}”.")
        normalized.append((float(qty), name, kind))
    kinds = {kind for _qty, _name, kind in normalized}
    if len(kinds) != 1:
        raise ConversionError(
            "Those units are different kinds of measure, so they are not added together."
        )
    kind = kinds.pop()
    names = [name for _qty, name, _kind in normalized]
    if kind == "count":
        if len(set(names)) != 1:
            raise ConversionError(
                "Those counts are not the same unit, so they are not added together."
            )
        total = sum(qty for qty, _name, _kind in normalized)
        return tidy(total) or 0.0, names[0]
    target = _sum_unit(names, kind)
    if kind == "weight":
        total = sum(qty * WEIGHT_TO_G[name] / WEIGHT_TO_G[target] for qty, name, _kind in normalized)
    else:
        total = sum(qty * VOLUME_TO_ML[name] / VOLUME_TO_ML[target] for qty, name, _kind in normalized)
    return tidy(total) or 0.0, target


def tidy(qty: float | None) -> float | None:
    if qty is None:
        return None
    q = round(float(qty), 4)
    if abs(q - round(q)) < 1e-6:
        return float(int(round(q)))
    return q


def fmt_qty(qty: float | None) -> str:
    q = tidy(qty)
    if q is None:
        return ""
    if float(q).is_integer():
        return str(int(q))
    text = f"{q:.2f}".rstrip("0").rstrip(".")
    return text
