"""Check catalog recipe files before they are allowed into a kitchen.

One error is printed per line. The process exits 0 only when every recipe passes.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .units import KNOWN_UNITS

MEAL_TYPES = frozenset({"breakfast", "lunch", "dinner", "side", "snack", "sauce"})
DIFFICULTIES = frozenset({"easy", "medium", "hard"})
COST_TIERS = frozenset({"low", "medium", "high"})
EQUIPMENT = frozenset(
    {
        "stovetop",
        "oven",
        "grill",
        "smoker",
        "pressure_cooker",
        "slow_cooker",
        "air_fryer",
        "no_cook",
    }
)
AISLES = frozenset(
    {
        "produce",
        "meat_seafood",
        "dairy_eggs",
        "pantry",
        "spices",
        "bakery",
        "frozen",
        "canned_jarred",
        "grains_pasta",
    }
)
SEASONS = frozenset({"spring", "summer", "fall", "winter", "all"})

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_title(title: str) -> str:
    """Casefold, turn punctuation into spaces, and collapse whitespace."""
    text = _PUNCT.sub(" ", str(title).casefold()).replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def validate_paths(paths) -> list[str]:
    """Return one error string per problem. An empty list means every recipe passed."""
    files, errors = _expand(paths)
    seen_slugs: dict[str, tuple[str, Path]] = {}
    seen_titles: dict[str, tuple[str, Path]] = {}
    for path in files:
        errors.extend(_validate_file(path, seen_slugs, seen_titles))
    return errors


def validate_sample() -> list[str]:
    """Validate the shipped sample kitchen with the same duplicate, unit, and photo checks."""
    data_dir = Path(__file__).resolve().parent / "data"
    errors: list[str] = []
    try:
        ingredients = json.loads((data_dir / "ingredients.json").read_text(encoding="utf-8"))
        recipes_doc = json.loads((data_dir / "recipes.json").read_text(encoding="utf-8"))
        atmosphere = json.loads((data_dir / "atmosphere.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return [f"sample data: could not be read: {exc}"]
    known_ingredients: set[str] = set()
    seen_names: dict[str, str] = {}
    for index, row in enumerate(ingredients, start=1):
        if not isinstance(row, (list, tuple)) or len(row) < 3 or not all(isinstance(value, str) and value.strip() for value in row[:3]):
            errors.append(f"sample ingredients row {index}: expected id, name, and aisle")
            continue
        ident, name, _aisle = row[:3]
        if ident in known_ingredients:
            errors.append(f"sample ingredients: duplicate id {ident}")
        known_ingredients.add(ident)
        normalized = normalize_title(name)
        if normalized in seen_names:
            errors.append(f"sample ingredients: duplicate name {name!r} (also {seen_names[normalized]})")
        else:
            seen_names[normalized] = ident
    recipes = recipes_doc.get("recipes") if isinstance(recipes_doc, dict) else None
    if not isinstance(recipes, list) or not recipes:
        errors.append("sample recipes: expected a non-empty recipes array")
        recipes = []
    seen_ids: set[str] = set()
    seen_titles: dict[str, str] = {}
    for index, recipe in enumerate(recipes, start=1):
        if not isinstance(recipe, dict):
            errors.append(f"sample recipe {index}: must be an object")
            continue
        locator = f"sample recipe {recipe.get('id') or index}"
        ident = recipe.get("id")
        if not isinstance(ident, str) or not ident.strip():
            errors.append(f"{locator}: id is required")
        elif ident in seen_ids:
            errors.append(f"{locator}: duplicate id")
        else:
            seen_ids.add(ident)
        title = recipe.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"{locator}: title is required")
        else:
            normalized = normalize_title(title)
            if normalized in seen_titles:
                errors.append(f"{locator}: duplicate title {title!r} (also {seen_titles[normalized]})")
            else:
                seen_titles[normalized] = locator
        for field in ("summary", "spoken", "source_name", "source_note"):
            if field in recipe and not isinstance(recipe.get(field), str):
                errors.append(f"{locator}: {field} must be text")
        if not _positive_number(recipe.get("servings")):
            errors.append(f"{locator}: servings must be a positive number")
        if not _positive_number(recipe.get("minutes")):
            errors.append(f"{locator}: minutes must be a positive number")
        steps = recipe.get("steps")
        if not isinstance(steps, list) or not steps:
            errors.append(f"{locator}: steps must be a non-empty list")
        else:
            for step_index, step in enumerate(steps, start=1):
                if not isinstance(step, dict) or not isinstance(step.get("text"), str) or not step["text"].strip():
                    errors.append(f"{locator}: step {step_index} needs text")
        photo = recipe.get("photo")
        if photo is not None:
            if not isinstance(photo, str) or not photo.strip():
                errors.append(f"{locator}: photo must be a non-empty string")
            else:
                _photo(photo.strip(), locator, errors)
        lines = recipe.get("lines")
        if not isinstance(lines, list) or not lines:
            errors.append(f"{locator}: lines must be a non-empty list")
            continue
        for line_index, line in enumerate(lines, start=1):
            where = f"{locator}: line {line_index}"
            if not isinstance(line, dict):
                errors.append(f"{where} must be an object")
                continue
            if not isinstance(line.get("raw"), str) or not line["raw"].strip():
                errors.append(f"{where} needs raw text")
            match = line.get("match")
            if match not in {"confirmed", "unmatched"}:
                errors.append(f"{where}: match must be confirmed or unmatched")
            ingredient_id = line.get("ingredient_id")
            if ingredient_id is not None:
                if not isinstance(ingredient_id, str) or ingredient_id not in known_ingredients:
                    errors.append(f"{where}: unknown ingredient id {ingredient_id!r}")
            elif match == "confirmed":
                errors.append(f"{where}: a confirmed line needs an ingredient id")
            optional = line.get("optional") in (True, 1)
            quantity = line.get("quantity")
            unit = line.get("unit")
            if quantity is not None and not _positive_number(quantity):
                errors.append(f"{where}: quantity must be a positive number or null")
            if unit is not None and (not isinstance(unit, str) or unit.strip().lower() not in KNOWN_UNITS):
                errors.append(f"{where}: unit must be one of the known kitchen units or null")
            if match == "confirmed" and not optional:
                if quantity is None:
                    errors.append(f"{where}: a confirmed line needs a positive quantity")
                if unit is None:
                    errors.append(f"{where}: a confirmed line needs a known unit")
    photo = atmosphere.get("photo") if isinstance(atmosphere, dict) else None
    if not isinstance(photo, str) or not photo.strip():
        errors.append("sample atmosphere: photo is required")
    else:
        _photo(photo.strip(), "sample atmosphere", errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check catalog recipe JSON files and the sample kitchen.")
    parser.add_argument("paths", nargs="*", help="Catalog JSON files or a directory of them")
    parser.add_argument("--sample", action="store_true", help="Also validate the bundled sample recipes and photos")
    args = parser.parse_args(argv)
    errors: list[str] = []
    if args.sample or not args.paths:
        errors.extend(validate_sample())
    if args.paths:
        errors.extend(validate_paths(args.paths))
    for error in errors:
        print(error)
    return 1 if errors else 0


def _expand(paths) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    errors: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            errors.append(f"{path}: path not found")
            continue
        if path.is_dir():
            candidates = sorted(
                item for item in path.iterdir() if item.is_file() and item.suffix.lower() == ".json"
            )
        elif path.is_file():
            candidates = [path]
        else:
            errors.append(f"{path}: path is not a file or directory")
            continue
        for item in candidates:
            key = str(item.resolve())
            if key in seen:
                continue
            seen.add(key)
            files.append(item)
    return files, errors


def _validate_file(path: Path, seen_slugs: dict, seen_titles: dict) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return [f"{path}: file is not valid JSON"]
    if isinstance(data, list):
        recipes = data
    elif isinstance(data, dict) and isinstance(data.get("recipes"), list):
        recipes = data["recipes"]
    else:
        return [f"{path}: expected a JSON array or an object with a recipes array"]
    errors: list[str] = []
    for index, recipe in enumerate(recipes, start=1):
        errors.extend(_validate_recipe(path, recipe, index, seen_slugs, seen_titles))
    return errors


def _validate_recipe(path: Path, recipe, index: int, seen_slugs: dict, seen_titles: dict) -> list[str]:
    if not isinstance(recipe, dict):
        return [f"{path}: recipe {index} must be an object"]
    locator = _locator(path, recipe, index)
    errors: list[str] = []
    slug = recipe.get("slug")
    slug_key = ""
    if not isinstance(slug, str) or not slug.strip() or any(char.isspace() for char in slug):
        errors.append(f"{locator}: slug is required and cannot contain whitespace")
    else:
        slug_key = slug.strip().casefold()
        previous = seen_slugs.get(slug_key)
        if previous:
            errors.append(f"{locator}: duplicate slug (also in {previous[1]})")
        else:
            seen_slugs[slug_key] = (slug.strip(), path)

    title = recipe.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append(f"{locator}: title is required")
    else:
        normalized = normalize_title(title)
        if not normalized:
            errors.append(f"{locator}: title is required")
        else:
            previous = seen_titles.get(normalized)
            if previous:
                errors.append(
                    f"{locator}: title collides with {previous[0]} ({previous[1]}) after normalization"
                )
            else:
                seen_titles[normalized] = (slug.strip() if isinstance(slug, str) else f"recipe {index}", path)

    _require_text(recipe, "description", locator, errors)
    _require_text(recipe, "cuisine", locator, errors)
    _require_text(recipe, "main_protein", locator, errors)
    _enum(recipe, "meal_type", MEAL_TYPES, locator, errors)
    _enum(recipe, "difficulty", DIFFICULTIES, locator, errors)
    _enum(recipe, "cost_tier", COST_TIERS, locator, errors)
    _enum(recipe, "season", SEASONS, locator, errors)
    _equipment(recipe, locator, errors)
    _string_list(recipe.get("dietary_tags"), "dietary_tags", locator, errors)
    _minutes(recipe, locator, errors)
    servings = recipe.get("servings")
    if isinstance(servings, bool) or not isinstance(servings, int) or not 1 <= servings <= 12:
        errors.append(f"{locator}: servings must be an integer from 1 to 12")
    _steps(recipe.get("steps"), locator, errors)
    _ingredients(recipe.get("ingredients"), locator, errors)
    if "storage_notes" in recipe and recipe["storage_notes"] is not None:
        if not isinstance(recipe["storage_notes"], (str, dict)):
            errors.append(f"{locator}: storage_notes must be a string or an object")
    if "photo" in recipe and recipe["photo"] is not None:
        photo = recipe["photo"]
        if not isinstance(photo, str) or not photo.strip():
            errors.append(f"{locator}: photo must be a non-empty string")
        else:
            _photo(photo.strip(), locator, errors)
    return errors


def _web_root() -> Path:
    checkout = Path(__file__).resolve().parents[1] / "web"
    if (checkout / "index.html").is_file():
        return checkout
    return Path(sys.prefix) / "share" / "chow-chart" / "web"


def _photo(photo: str, locator: str, errors: list[str]) -> None:
    if photo.startswith(("/", "\\")) or "\\" in photo or ".." in photo.split("/"):
        errors.append(f"{locator}: photo must stay inside the web folder")
        return
    root = _web_root()
    target = (root / photo).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        errors.append(f"{locator}: photo must stay inside the web folder")
        return
    if not target.is_file():
        errors.append(f"{locator}: photo file is missing: {photo}")


def _locator(path: Path, recipe: dict, index: int) -> str:
    slug = recipe.get("slug")
    if isinstance(slug, str) and slug.strip():
        return f"{path}: {slug.strip()}"
    return f"{path}: recipe {index}"


def _require_text(recipe: dict, field: str, locator: str, errors: list[str]) -> None:
    value = recipe.get(field)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{locator}: {field} is required")


def _enum(recipe: dict, field: str, allowed: frozenset[str], locator: str, errors: list[str]) -> None:
    if recipe.get(field) not in allowed:
        errors.append(f"{locator}: {field} must be one of {', '.join(sorted(allowed))}")


def _equipment(recipe: dict, locator: str, errors: list[str]) -> None:
    value = recipe.get("equipment")
    if not isinstance(value, list) or not value:
        errors.append(f"{locator}: equipment must list at least one known tool")
        return
    for item in value:
        if item not in EQUIPMENT:
            errors.append(f"{locator}: equipment has unknown value {item!r}")


def _string_list(value, field: str, locator: str, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append(f"{locator}: {field} must be a list")
        return
    for item in value:
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{locator}: {field} must contain only non-empty strings")
            return


def _minutes(recipe: dict, locator: str, errors: list[str]) -> None:
    prep = recipe.get("prep_minutes")
    cook = recipe.get("cook_minutes")
    prep_ok = _nonneg_int(prep)
    cook_ok = _nonneg_int(cook)
    if not prep_ok:
        errors.append(f"{locator}: prep_minutes must be an integer >= 0")
    if not cook_ok:
        errors.append(f"{locator}: cook_minutes must be an integer >= 0")
    if prep_ok and cook_ok and prep + cook < 1:
        errors.append(f"{locator}: prep_minutes and cook_minutes must add up to at least 1")


def _nonneg_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _steps(value, locator: str, errors: list[str]) -> None:
    if not isinstance(value, list) or not 4 <= len(value) <= 8:
        errors.append(f"{locator}: steps must contain 4 to 8 entries")
        if not isinstance(value, list):
            return
    for index, step in enumerate(value, start=1):
        if not isinstance(step, str) or not step.strip():
            errors.append(f"{locator}: step {index} must be a non-empty string")


def _ingredients(value, locator: str, errors: list[str]) -> None:
    if not isinstance(value, list) or not value:
        errors.append(f"{locator}: ingredients must be a non-empty list")
        return
    for index, item in enumerate(value, start=1):
        where = f"{locator}: ingredient {index}"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{where} needs a name")
        if not _positive_number(item.get("quantity")):
            errors.append(f"{where} quantity must be a positive number")
        unit = item.get("unit")
        if not isinstance(unit, str) or unit.strip().lower() not in KNOWN_UNITS:
            errors.append(f"{where} unit must be one of the known kitchen units")
        if item.get("aisle") not in AISLES:
            errors.append(f"{where} aisle must be one of {', '.join(sorted(AISLES))}")
        if "optional" in item and item["optional"] not in (True, False, 0, 1):
            errors.append(f"{where} optional must be true or false")


def _positive_number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if value != value or value in (float("inf"), float("-inf")):
        return False
    return value > 0


if __name__ == "__main__":
    sys.exit(main())
