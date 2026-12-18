"""Project a week without touching the pantry.

Meals walk in calendar order. Same-day ties break by slot (prep, breakfast,
lunch, dinner), then sort index, then id. Known lots are reserved as the walk
proceeds. Lots marked use-first go before the others. Unknown amounts are
never treated as zero, and a leftover exists only after its source meal in
that order — unless the portion was voided.

Planning mutates a copy of the numbers. Cooking is a different operation.
"""

from __future__ import annotations

import sqlite3
from copy import deepcopy

from .units import ConversionError, convert, fmt_qty, tidy

SLOT_ORDER = {"prep": 0, "breakfast": 1, "lunch": 2, "dinner": 3}


class PlanError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)
        self.message = message


def meal_key(meal: dict):
    return (meal["day"], SLOT_ORDER[meal["slot"]], meal["sort_index"], meal["id"])


def ordered_meals(meals: list[dict]) -> list[dict]:
    return sorted(meals, key=meal_key)


def place_meals(meals: list[dict], meal_id: str, day: str, slot: str, before_id: str | None) -> list[dict]:
    """Return a new meal list with one planned meal moved. Pinned meals refuse."""
    if slot not in SLOT_ORDER:
        raise PlanError("bad_slot", "Choose prep, breakfast, lunch, or dinner.")
    meals = deepcopy(meals)
    meal = next((m for m in meals if m["id"] == meal_id), None)
    if meal is None:
        raise PlanError("missing_meal", "That meal is not on the week.")
    if meal["status"] != "planned":
        raise PlanError("not_planned", "Cooked meals stay where they happened. Reverse the cook to change that.")
    if meal.get("pinned"):
        raise PlanError("pinned", "This meal is pinned. Unpin it before moving it.")
    if before_id == meal_id:
        raise PlanError("bad_move", "A meal cannot be placed before itself.")
    old = (meal["day"], meal["slot"])
    meal["day"] = day
    meal["slot"] = slot
    dest = [m for m in meals if m["day"] == day and m["slot"] == slot and m["id"] != meal_id]
    dest.sort(key=meal_key)
    if before_id:
        ids = [m["id"] for m in dest]
        if before_id not in ids:
            raise PlanError("bad_move", "Put it before a meal that is already in that slot.")
        dest.insert(ids.index(before_id), meal)
    else:
        dest.append(meal)
    for i, item in enumerate(dest):
        item["day"] = day
        item["slot"] = slot
        item["sort_index"] = i
    if old != (day, slot):
        leftover = [m for m in meals if m["day"] == old[0] and m["slot"] == old[1]]
        leftover.sort(key=meal_key)
        for i, item in enumerate(leftover):
            item["sort_index"] = i
    return meals


def _ingredient_map(world: dict) -> dict:
    return {i["id"]: i for i in world["ingredients"]}


class LotPool:
    def __init__(self, lots: list[dict]):
        self.lots = []
        self._by_ingredient: dict[str, list[dict]] = {}
        for lot in lots:
            if not lot.get("active", 1):
                continue
            copy = dict(lot)
            copy["remaining"] = lot.get("quantity")
            self.lots.append(copy)
        self.lots.sort(key=lambda lot: (0 if lot.get("use_first") else 1, lot.get("acquired_on") or "9999-99-99", lot["id"]))
        for lot in self.lots:
            self._by_ingredient.setdefault(lot["ingredient_id"], []).append(lot)

    def for_ingredient(self, ingredient_id: str) -> list[dict]:
        return self._by_ingredient.get(ingredient_id, [])


def physical_amount(lots: list[dict], ingredient: dict, unit: str) -> tuple[float, bool, bool]:
    """Known+estimate amount in `unit`, plus unknown and incompatible flags."""
    total = 0.0
    any_numeric = False
    unknown = False
    incompatible = False
    for lot in lots:
        if lot["ingredient_id"] != ingredient["id"] or not lot.get("active", 1):
            continue
        if lot.get("certainty") == "unknown" or lot.get("quantity") is None:
            unknown = True
            continue
        try:
            total += convert(lot["quantity"], lot["unit"], unit, ingredient)
            any_numeric = True
        except ConversionError:
            incompatible = True
    return (tidy(total) or 0.0) if any_numeric else 0.0, unknown, incompatible


def allocate(pool: LotPool, ingredient: dict, need_qty: float, need_unit: str) -> dict:
    """Reserve known stock for one line. Mutates pool remaining amounts only."""
    lots = pool.for_ingredient(ingredient["id"])
    unknown_lots = []
    incompatible_lots = []
    numeric = []
    available = 0.0
    estimate = False
    for lot in lots:
        if lot.get("certainty") == "unknown" or lot.get("remaining") is None:
            unknown_lots.append(lot["id"])
            continue
        try:
            have = convert(lot["remaining"], lot["unit"], need_unit, ingredient)
        except ConversionError:
            incompatible_lots.append(lot["id"])
            continue
        numeric.append((lot, have))
        available += have
        if lot.get("certainty") == "estimate":
            estimate = True
    result = {
        "status": "ok",
        "need_qty": tidy(need_qty),
        "need_unit": need_unit,
        "short_qty": 0.0,
        "available_qty": tidy(available) or 0.0,
        "allocated": [],
        "unknown": bool(unknown_lots),
        "incompatible": bool(incompatible_lots),
        "estimate": estimate,
        "note": "",
    }
    if not numeric and unknown_lots and not incompatible_lots:
        result["status"] = "unknown"
        result["short_qty"] = None
        result["note"] = "An amount is on hand, and it is unknown — not counted as zero or as enough."
        return result
    if not numeric and incompatible_lots and not unknown_lots:
        result["status"] = "incompatible"
        result["short_qty"] = None
        result["note"] = "The pantry unit and the recipe unit cannot be compared without a reviewed conversion."
        return result
    if not numeric and unknown_lots and incompatible_lots:
        result["status"] = "unknown"
        result["short_qty"] = None
        result["note"] = "What you have is an unknown amount, and another lot uses a unit that does not convert."
        return result
    if not numeric:
        result["status"] = "short"
        result["short_qty"] = tidy(need_qty)
        result["note"] = "None on hand in a unit this line can use."
        return result

    remaining_need = float(need_qty)
    for lot, have in numeric:
        if remaining_need <= 1e-9:
            break
        if have <= 1e-9:
            continue
        take = min(have, remaining_need)
        if take >= have - 1e-9:
            take_lot = lot["remaining"]
        else:
            take_lot = convert(take, need_unit, lot["unit"], ingredient)
        take_lot = tidy(take_lot)
        lot["remaining"] = tidy((lot["remaining"] or 0) - take_lot)
        if lot["remaining"] is not None and lot["remaining"] <= 1e-9:
            lot["remaining"] = 0.0
        result["allocated"].append(
            {
                "lot_id": lot["id"],
                "quantity": take_lot,
                "unit": lot["unit"],
                "certainty": lot.get("certainty") or "known",
            }
        )
        remaining_need -= take
    if remaining_need > 1e-6:
        result["status"] = "short"
        result["short_qty"] = tidy(remaining_need)
        if unknown_lots:
            result["note"] = "Known stock is short. An unknown amount is also on hand and was not counted."
        elif estimate:
            result["note"] = "Short, and part of what you have is only an estimate."
        else:
            result["note"] = "Short of what the recipe asks."
    else:
        result["short_qty"] = 0.0
        result["status"] = "ok"
        if estimate:
            result["note"] = "Covered, using an estimate."
        elif unknown_lots:
            result["note"] = "Covered by a known amount. An unknown amount is also on hand."
    return result


def _scale(qty: float | None, meal_servings: float, recipe_servings: float) -> float | None:
    if qty is None:
        return None
    if not recipe_servings:
        return qty
    return float(qty) * (float(meal_servings) / float(recipe_servings))


def project(world: dict) -> dict:
    """Project `world` in calendar order. Does not mutate `world`."""
    ingredients = _ingredient_map(world)
    recipes = {r["id"]: r for r in world["recipes"]}
    by_recipe: dict[str, list] = {}
    for line in world["recipe_ingredients"]:
        by_recipe.setdefault(line["recipe_id"], []).append(line)
    for lines in by_recipe.values():
        lines.sort(key=lambda line: line["sort_index"])
    meals = ordered_meals(world["meals"])
    portions = {p["id"]: dict(p) for p in world["portions"]}
    pool = LotPool(world["lots"])
    original_lots = world["lots"]
    physical_by_ingredient: dict[str, list[dict]] = {}
    for lot in original_lots:
        if lot.get("active", 1):
            physical_by_ingredient.setdefault(lot["ingredient_id"], []).append(lot)
    portions_by_source: dict[str, list[dict]] = {}
    for portion in portions.values():
        portions_by_source.setdefault(portion["source_meal_id"], []).append(portion)

    available: set[str] = set()
    taken: set[str] = set()
    by_meal: dict[str, dict] = {}
    shop: dict[tuple, dict] = {}
    unresolved = []
    links = []

    def release(meal_id: str) -> None:
        for portion in portions_by_source.get(meal_id, ()):
            if portion["status"] != "void":
                available.add(portion["id"])

    for meal in meals:
        out = {
            "meal_id": meal["id"],
            "status": meal["status"],
            "conflict": None,
            "summary": "",
            "lines": [],
            "shortages": [],
        }
        if meal["status"] == "skipped":
            out["status"] = "skipped"
            out["summary"] = "Skipped. The pantry projection lets this one go."
            by_meal[meal["id"]] = out
            continue
        if meal["status"] == "cooked":
            out["status"] = "cooked"
            out["summary"] = "Cooked. Stock changed only by the quantities confirmed then."
            release(meal["id"])
            by_meal[meal["id"]] = out
            continue

        portion_id = meal.get("consumes_portion_id")
        if portion_id:
            portion = portions.get(portion_id)
            source = None
            if portion:
                source = next((m for m in meals if m["id"] == portion["source_meal_id"]), None)
            if not portion or portion["status"] == "void":
                out["status"] = "conflict"
                out["conflict"] = "missing_portion"
                out["summary"] = "The leftover this meal was counting on is gone. Nothing was substituted."
            elif portion_id in taken:
                out["status"] = "conflict"
                out["conflict"] = "double_booked"
                out["summary"] = "This leftover portion is already promised to another meal."
            elif portion_id not in available:
                out["status"] = "conflict"
                out["conflict"] = "before_source"
                if source and source["status"] == "cooked":
                    out["summary"] = (
                        f"This is placed before {source['spoken']} on the week. "
                        "The portion was cooked, but an earlier slot cannot borrow it. Move the meal back."
                    )
                elif source:
                    out["summary"] = (
                        f"Planned before {source['spoken']} is cooked ({source['day']}). "
                        "That leftover does not exist yet. Nothing was substituted."
                    )
                else:
                    out["summary"] = "This leftover has no source meal. Nothing was substituted."
            else:
                taken.add(portion_id)
                available.discard(portion_id)
                out["status"] = "leftover"
                label = source["spoken"] if source else "the batch"
                out["summary"] = f"A leftover portion from {label}. No extra ingredients are taken."
            by_meal[meal["id"]] = out
            continue

        recipe = recipes.get(meal.get("recipe_id") or "")
        if not recipe:
            out["status"] = "note"
            out["summary"] = "A note on the week, not a recipe."
            by_meal[meal["id"]] = out
            continue

        any_short = False
        any_unknown = False
        any_incomp = False
        any_unmatched = False
        for line in by_recipe.get(recipe["id"], []):
            raw = {
                "id": line["id"],
                "raw_text": line["raw_text"],
                "optional": bool(line.get("optional")),
                "match_status": line["match_status"],
                "ingredient_id": line.get("ingredient_id"),
            }
            if line["match_status"] != "confirmed" or not line.get("ingredient_id"):
                raw["status"] = "unmatched"
                raw["note"] = "Kept as written. A guessed alias is not treated as a match."
                out["lines"].append(raw)
                if not line.get("optional"):
                    any_unmatched = True
                continue
            ingredient = ingredients[line["ingredient_id"]]
            if line.get("optional"):
                raw["status"] = "optional"
                raw["name"] = ingredient["name"]
                raw["note"] = "Optional. It is not required to cook this."
                out["lines"].append(raw)
                continue
            need = _scale(line.get("quantity"), meal["servings"], recipe["servings"])
            unit = line.get("unit")
            if need is None or not unit:
                raw["status"] = "unspecified"
                raw["name"] = ingredient["name"]
                raw["note"] = "This line has no quantity, so it cannot show a shortage."
                out["lines"].append(raw)
                any_unknown = True
                continue
            taken_line = allocate(pool, ingredient, need, unit)
            physical, phys_unknown, _phys_incomp = physical_amount(
                physical_by_ingredient.get(ingredient["id"], []), ingredient, unit
            )
            raw.update(taken_line)
            raw["name"] = ingredient["name"]
            raw["physical_qty"] = physical
            raw["physical_unknown"] = phys_unknown
            out["lines"].append(raw)
            if taken_line["status"] == "short":
                any_short = True
                shortage = {
                    "ingredient_id": ingredient["id"],
                    "name": ingredient["name"],
                    "unit": unit,
                    "short_qty": taken_line["short_qty"],
                    "available_qty": taken_line["available_qty"],
                    "physical_qty": physical,
                    "physical_unknown": phys_unknown,
                    "estimate": taken_line["estimate"],
                }
                out["shortages"].append(shortage)
                key = (ingredient["id"], unit)
                bucket = shop.get(key)
                if bucket is None:
                    bucket = {
                        "ingredient_id": ingredient["id"],
                        "name": ingredient["name"],
                        "unit": unit,
                        "aisle": ingredient.get("aisle") or "Other",
                        "short_qty": 0.0,
                        "physical_qty": physical,
                        "physical_unknown": phys_unknown,
                        "estimate": False,
                        "causes": [],
                    }
                    shop[key] = bucket
                bucket["short_qty"] = tidy((bucket["short_qty"] or 0) + (taken_line["short_qty"] or 0))
                bucket["estimate"] = bucket["estimate"] or taken_line["estimate"]
                bucket["causes"].append(
                    {
                        "meal_id": meal["id"],
                        "title": meal["title"],
                        "spoken": meal.get("spoken") or meal["title"],
                        "day": meal["day"],
                        "slot": meal["slot"],
                        "short_qty": taken_line["short_qty"],
                    }
                )
            elif taken_line["status"] == "unknown":
                any_unknown = True
            elif taken_line["status"] == "incompatible":
                any_incomp = True

        if any_short:
            bits = [f"{fmt_qty(s['short_qty'])} {s['unit']} {s['name']}" for s in out["shortages"]]
            out["status"] = "missing"
            out["summary"] = "Short " + ", ".join(bits) + "."
        elif any_incomp:
            out["status"] = "incompatible"
            out["summary"] = "A pantry unit cannot be compared with the recipe. Nothing was converted by guess."
            unresolved.append({"meal_id": meal["id"], "title": meal["title"], "kind": "incompatible", "summary": out["summary"]})
        elif any_unknown:
            out["status"] = "unknown"
            out["summary"] = "An amount on hand is unknown, so this is not marked cookable."
            unresolved.append({"meal_id": meal["id"], "title": meal["title"], "kind": "unknown", "summary": out["summary"]})
        elif any_unmatched:
            out["status"] = "unmatched"
            out["summary"] = "An ingredient is still in the recipe's own words. It was not matched for you."
            unresolved.append({"meal_id": meal["id"], "title": meal["title"], "kind": "unmatched", "summary": out["summary"]})
        else:
            out["status"] = "can_cook"
            out["summary"] = "Projected stock covers this meal. The pantry itself is unchanged."
        release(meal["id"])
        by_meal[meal["id"]] = out

    for portion in portions.values():
        if portion["status"] == "void":
            continue
        if portion.get("allocated_meal_id"):
            source = next((m for m in meals if m["id"] == portion["source_meal_id"]), None)
            links.append(
                {
                    "from_meal_id": portion["source_meal_id"],
                    "to_meal_id": portion["allocated_meal_id"],
                    "kind": portion["kind"],
                    "label": f"From {source['spoken']}" if source else "Leftover",
                }
            )

    shop_rows = sorted(shop.values(), key=lambda row: (row["aisle"], row["name"], row["unit"]))
    return {"by_meal": by_meal, "shop": shop_rows, "unresolved": unresolved, "links": links}


def _short_map(proj: dict) -> dict[str, dict[tuple, float]]:
    out: dict[str, dict[tuple, float]] = {}
    for meal_id, meal in proj["by_meal"].items():
        bucket = {}
        for shortage in meal["shortages"]:
            bucket[(shortage["ingredient_id"], shortage["unit"])] = shortage["short_qty"]
        out[meal_id] = bucket
    return out


def _mid_name(spoken: str) -> str:
    if not spoken:
        return spoken
    text = spoken[0].lower() + spoken[1:]
    if not text.startswith("the "):
        text = f"the {text}"
    return text


def explain_move(before: dict, after: dict, meals: list[dict], ingredients: list[dict], moved: dict) -> dict:
    """Say what a move did to shortages, leftovers, and the list."""
    names = {i["id"]: i["name"] for i in ingredients}
    by_id = {m["id"]: m for m in meals}
    bmap = _short_map(before)
    amap = _short_map(after)
    changed = []
    for meal_id in set(bmap) | set(amap):
        if bmap.get(meal_id, {}) != amap.get(meal_id, {}):
            changed.append(meal_id)
    conflict_notes = []
    for meal_id, meal in after["by_meal"].items():
        before_conflict = (before["by_meal"].get(meal_id) or {}).get("conflict")
        if meal.get("conflict") and meal.get("conflict") != before_conflict:
            conflict_notes.append(meal["summary"])

    def totals(proj: dict) -> dict[tuple, float]:
        tot: dict[tuple, float] = {}
        for row in proj["shop"]:
            tot[(row["ingredient_id"], row["unit"])] = row["short_qty"]
        return tot

    tot_b = totals(before)
    tot_a = totals(after)
    keys = set()
    for meal_id in changed:
        keys |= set(bmap.get(meal_id, {})) | set(amap.get(meal_id, {}))

    slot = moved.get("slot") if moved else None
    lead = {"dinner": "Moving dinner", "lunch": "Moving lunch", "breakfast": "Moving breakfast", "prep": "Moving prep"}.get(
        slot, "Moving this meal"
    )

    headline = f"{lead} changed the week."
    details = []
    one_ingredient = False
    if len(keys) == 1 and tot_b == tot_a and len(changed) >= 1 and not conflict_notes:
        ingredient_id, unit = next(iter(keys))
        name = names.get(ingredient_id, "that ingredient")

        def qty(src, meal_id):
            return src.get(meal_id, {}).get((ingredient_id, unit), 0) or 0

        decreased = [meal_id for meal_id in changed if qty(amap, meal_id) < qty(bmap, meal_id)]
        increased = [meal_id for meal_id in changed if qty(amap, meal_id) > qty(bmap, meal_id)]
        if len(decreased) == 1 and len(increased) == 1:
            winner = by_id.get(decreased[0]) or {"spoken": "The earlier meal"}
            loser = by_id.get(increased[0]) or {"spoken": "The later meal"}
            short = qty(amap, increased[0])
            headline = (
                f"{lead} changed one thing: {winner.get('spoken') or winner.get('title')} now gets "
                f"the remaining {name} first. {loser.get('spoken') or loser.get('title')} is short "
                f"{fmt_qty(short)} {unit}."
            )
            one_ingredient = True
            new_for = _mid_name((loser.get("spoken") or loser.get("title")))
            old_for = _mid_name((winner.get("spoken") or winner.get("title")))
            total = tot_a.get((ingredient_id, unit), 0)
            physical = 0
            for row in after["shop"]:
                if row["ingredient_id"] == ingredient_id and row["unit"] == unit:
                    physical = row["physical_qty"]
            details.append(
                f"The list still needs {fmt_qty(total)} {unit} of {name}. It is now for {new_for}, not {old_for}."
            )
            details.append(
                f"The week is still short {fmt_qty(total)} {unit} of {name}. Physical stock stays {fmt_qty(physical)} {unit}."
            )
    if not one_ingredient:
        if tot_b == tot_a and not changed and not conflict_notes:
            headline = f"{lead} does not change the projected pantry."
            details.append("Physical stock stays where it is. Moving a card is planning, not cooking.")
        else:
            # Describe each total that moved.
            seen = set(tot_b) | set(tot_a)
            for key in sorted(seen, key=lambda k: names.get(k[0], "")):
                if tot_b.get(key, 0) == tot_a.get(key, 0) and not any(key in bmap.get(m, {}) or key in amap.get(m, {}) for m in changed):
                    continue
                ingredient_id, unit = key
                name = names.get(ingredient_id, "an ingredient")
                before_q = tot_b.get(key, 0) or 0
                after_q = tot_a.get(key, 0) or 0
                if before_q != after_q:
                    details.append(
                        f"{name} on the list goes from {fmt_qty(before_q)} {unit} to {fmt_qty(after_q)} {unit}."
                    )
                elif after_q:
                    details.append(f"The week is still short {fmt_qty(after_q)} {unit} of {name}.")
            if not details and conflict_notes:
                headline = f"{lead} created a conflict. Nothing was substituted."
            details.append("Physical stock is unchanged. Moving a card is planning, not cooking.")

    for note in conflict_notes:
        details.append(note)

    prompt = ""
    if any(after["shop"]) or one_ingredient:
        # Name the first shortage ingredient in the prompt when we know it.
        focus = None
        if one_ingredient:
            ingredient_id, _unit = next(iter(keys))
            focus = names.get(ingredient_id)
        elif after["shop"]:
            focus = after["shop"][0]["name"]
        if focus:
            prompt = f"Add {focus} to your list, switch the dinners back, or review a substitution."
    substitution = (
        "There is no reviewed substitution. You can change the recipe or the plan yourself. "
        "C.H.O.W. Chart does not decide that a substitute is safe for an allergy, a diet, or a date on a package."
    )
    return {
        "headline": headline,
        "details": details,
        "prompt": prompt,
        "substitution": substitution,
        "blocked": False,
    }


def join_and(items: list[str]) -> str:
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + ", and " + items[-1]


def classify_recipe(world: dict, recipe: dict, exclusions: set[str]) -> dict:
    """How this recipe sits against the physical pantry, cooked as written."""
    ingredients = _ingredient_map(world)
    lines = [ln for ln in world["recipe_ingredients"] if ln["recipe_id"] == recipe["id"]]
    lines.sort(key=lambda ln: ln["sort_index"])
    flagged = []
    missing = []
    labels = []
    uses = []
    state = "can_cook_now"
    pool = LotPool(world["lots"])
    use_first = {
        lot["ingredient_id"]
        for lot in world["lots"]
        if lot.get("use_first") and lot.get("active", 1) and (lot.get("quantity") is None or (lot.get("quantity") or 0) > 0)
    }
    for line in lines:
        ingredient = ingredients.get(line.get("ingredient_id") or "")
        if line["match_status"] != "confirmed" or not ingredient:
            entry = {"raw_text": line["raw_text"], "status": "unmatched", "optional": bool(line.get("optional"))}
            labels.append(entry)
            if not line.get("optional"):
                state = "missing" if state == "can_cook_now" else state
                missing.append(line["raw_text"])
            continue
        if ingredient["id"] in exclusions and not line.get("optional"):
            return {
                "state": "excluded",
                "flagged": [],
                "missing": [ingredient["name"]],
                "lines": [],
                "reason": "",
            }
        if line.get("optional"):
            labels.append({"name": ingredient["name"], "raw_text": line["raw_text"], "status": "optional", "optional": True})
            continue
        need = line.get("quantity")
        unit = line.get("unit")
        if need is None or not unit:
            labels.append({"name": ingredient["name"], "raw_text": line["raw_text"], "status": "unknown", "optional": False})
            if state == "can_cook_now":
                state = "missing"
            missing.append(ingredient["name"])
            continue
        result = allocate(pool, ingredient, float(need), unit)
        status = result["status"]
        if status == "ok":
            show = "on_hand"
        elif status == "short":
            show = "missing"
            state = "missing"
            missing.append(ingredient["name"])
        elif status == "unknown":
            show = "unknown"
            if state == "can_cook_now":
                state = "missing"
            missing.append(ingredient["name"])
        else:
            show = "incompatible"
            if state == "can_cook_now":
                state = "missing"
            missing.append(ingredient["name"])
        if ingredient["id"] in use_first and status == "ok":
            flagged.append(ingredient["name"])
        if ingredient["id"] not in uses:
            uses.append(ingredient["id"])
        labels.append(
            {
                "name": ingredient["name"],
                "raw_text": line["raw_text"],
                "status": show,
                "optional": False,
                "need_qty": result["need_qty"],
                "unit": unit,
                "short_qty": result["short_qty"],
                "note": result["note"],
            }
        )
    reason = ""
    if state == "can_cook_now":
        if flagged:
            reason = f"Uses the {join_and(flagged)} you flagged and needs nothing from the store."
        else:
            reason = "Needs nothing from the store."
    return {
        "state": state,
        "flagged": flagged,
        "missing": missing,
        "lines": labels,
        "reason": reason,
        "uses": uses,
    }


def _shared_ids(classified: list[dict]) -> dict[str, int]:
    """How many cookable recipes use each required ingredient."""
    counts: dict[str, int] = {}
    for info in classified:
        if info["state"] != "can_cook_now":
            continue
        for ingredient_id in info.get("uses") or []:
            counts[ingredient_id] = counts.get(ingredient_id, 0) + 1
    return counts


_HERO_SKIP_SOURCES = {"catalog", "imported"}
_PREFILTER_COLUMNS = {"meal_type", "total_minutes", "is_archived"}


def _recipe_columns(conn) -> set[str]:
    try:
        rows = conn.execute("PRAGMA table_info(recipes)").fetchall()
    except sqlite3.Error:
        return set()
    return {row[1] for row in rows}


def candidate_ids(conn, *, slot, max_minutes, exclude_titles, limit: int = 80) -> list[str] | None:
    """At most `limit` recipe ids for weekly suggestions.

    Filters with meal_type, total_minutes, and is_archived when those columns
    exist. Household recipes sort ahead of catalog and imported rows so the
    cap cannot be filled by the catalog alone. Returns None when none of the
    prefilter columns exist, which tells the caller to rank the loaded kitchen.
    """
    try:
        limit_n = int(limit)
    except (TypeError, ValueError):
        limit_n = 80
    if limit_n < 0:
        limit_n = 0
    cols = _recipe_columns(conn)
    if not (_PREFILTER_COLUMNS & cols):
        return None
    where: list[str] = []
    args: list = []
    if "is_archived" in cols:
        where.append("(is_archived IS NULL OR is_archived = 0)")
    token = str(slot or "").strip().lower()
    if token and "meal_type" in cols:
        where.append(
            "("
            "meal_type IS NULL OR TRIM(meal_type) = ''"
            " OR LOWER(meal_type) = ?"
            " OR INSTR(',' || REPLACE(REPLACE(LOWER(meal_type), ', ', ','), ';', ',') || ',', ',' || ? || ',') > 0"
            " OR INSTR(LOWER(meal_type), '\"' || ? || '\"') > 0"
            ")"
        )
        args.extend([token, token, token])
    cap = None
    if max_minutes is not None and ("total_minutes" in cols or "minutes" in cols):
        try:
            cap = int(max_minutes)
        except (TypeError, ValueError):
            cap = None
    if cap is not None:
        if "total_minutes" in cols:
            where.append("(COALESCE(total_minutes, minutes) IS NULL OR COALESCE(total_minutes, minutes) <= ?)")
        else:
            where.append("(minutes IS NULL OR minutes <= ?)")
        args.append(cap)
    titles: list[str] = []
    seen: set[str] = set()
    for title in exclude_titles or []:
        text = str(title or "").strip().lower()
        if text and text not in seen:
            seen.add(text)
            titles.append(text)
    # Stay under SQLite's bound-variable limit. Recent titles are a short list.
    titles = titles[:400]
    if titles:
        where.append("LOWER(title) NOT IN (" + ",".join("?" * len(titles)) + ")")
        args.extend(titles)
    order = "title COLLATE NOCASE, id"
    if "source_type" in cols:
        order = (
            "CASE WHEN source_type IS NULL OR LOWER(source_type) NOT IN ('catalog', 'imported') THEN 0 ELSE 1 END, "
            + order
        )
    sql = "SELECT id FROM recipes"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY {order} LIMIT ?"
    args.append(limit_n)
    try:
        rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return None
    return [row[0] for row in rows]


def _skip_hero(recipe: dict, planned_recipe_ids: set[str]) -> bool:
    if recipe["id"] in planned_recipe_ids:
        return False
    source = str(recipe.get("source_type") or "").strip().lower()
    if source in _HERO_SKIP_SOURCES:
        return True
    archived = recipe.get("is_archived")
    return archived in (1, True, "1")


def rank_today(
    world: dict,
    exclusions: set[str],
    planned_recipe_ids: set[str],
    *,
    conn=None,
    slot: str = "dinner",
    max_minutes=None,
    exclude_titles=None,
) -> dict:
    """Pick one dinner with rules a person can read. Never a hidden score.

    A lot date is only a date. Ranking talks about ingredients flagged to use
    first, never about a package being safe or unsafe.

    Catalog and imported recipes stay out of the hero pool. When the catalog
    columns exist, only candidate_ids (bounded) plus already planned recipes
    are scored. Without those columns the whole loaded kitchen is scored.
    """
    recipes = list(world["recipes"])
    if conn is not None:
        bounded = candidate_ids(
            conn,
            slot=slot,
            max_minutes=max_minutes,
            exclude_titles=exclude_titles,
            limit=80,
        )
        if bounded is not None:
            chosen = set(bounded)
            chosen.update(recipe_id for recipe_id in planned_recipe_ids if recipe_id)
            recipes = [recipe for recipe in recipes if recipe["id"] in chosen]
    names = {item["id"]: item["name"] for item in world["ingredients"]}
    classified = []
    for recipe in recipes:
        if _skip_hero(recipe, planned_recipe_ids):
            continue
        info = classify_recipe(world, recipe, exclusions)
        info["recipe"] = recipe
        info["planned"] = recipe["id"] in planned_recipe_ids
        classified.append(info)
    counts = _shared_ids(classified)
    for info in classified:
        shared = [ingredient_id for ingredient_id in info.get("uses") or [] if counts.get(ingredient_id, 0) > 1]
        info["shared"] = [names.get(ingredient_id, ingredient_id) for ingredient_id in shared]
    can = [c for c in classified if c["state"] == "can_cook_now" and not c["planned"]]
    can.sort(
        key=lambda c: (
            -len(c["flagged"]),
            -len(c["shared"]),
            c["recipe"]["minutes"],
            c["recipe"]["title"],
        )
    )
    hero = can[0] if can else None
    rule = (
        "Cookable from known amounts, then more ingredients flagged to use first, "
        "then more ingredients shared by other cookable recipes, then shorter time, then title. "
        "Your exclusions hide a recipe. A package date is not a safety verdict, and neither is a substitution."
    )
    recommendation = None
    if hero:
        reason = hero["reason"]
        if not hero["flagged"] and hero["shared"]:
            reason = (
                f"Uses the {join_and(hero['shared'])} shared with another cookable recipe, "
                "and needs nothing from the store."
            )
        recommendation = {
            "recipe_id": hero["recipe"]["id"],
            "title": hero["recipe"]["title"],
            "spoken": hero["recipe"]["spoken"],
            "minutes": hero["recipe"]["minutes"],
            "servings": hero["recipe"]["servings"],
            "summary": hero["recipe"]["summary"],
            "reason": reason,
            "photo": hero["recipe"].get("photo"),
            "photo_credit": hero["recipe"].get("photo_credit"),
            "photo_alt": hero["recipe"].get("photo_alt"),
            "flagged": hero["flagged"],
            "rule": rule,
        }
    return {"recommendation": recommendation, "classified": classified, "rule": rule}
