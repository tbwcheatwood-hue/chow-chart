import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import nutrition  # noqa: E402
from chow_chart.db import connect  # noqa: E402
from chow_chart.services.common import HearthError  # noqa: E402


class NutritionBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "kitchen.db")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add_ingredient(self, ingredient_id, name, aisle="Other", grams_per_ml=None, grams_per_each=None, packages=None):
        self.conn.execute(
            "INSERT INTO ingredients (id, name, aisle, grams_per_ml, grams_per_each) VALUES (?, ?, ?, ?, ?)",
            (ingredient_id, name, aisle, grams_per_ml, grams_per_each),
        )
        for unit, grams in (packages or {}).items():
            self.conn.execute(
                "INSERT INTO ingredient_packages (ingredient_id, unit, grams) VALUES (?, ?, ?)",
                (ingredient_id, unit, grams),
            )

    def add_recipe(self, recipe_id, title, servings, lines):
        self.conn.execute(
            """INSERT INTO recipes (
                id, title, spoken, summary, source_name, source_note, servings, minutes,
                steps_json, created_by, created_at
            ) VALUES (?, ?, ?, 'test', 'test', 'test', ?, 15, '[]', 'user', '2026-01-01T00:00:00+00:00')""",
            (recipe_id, title, title, servings),
        )
        for index, (name, quantity, unit, ingredient_id, raw) in enumerate(lines):
            self.conn.execute(
                """INSERT INTO recipe_ingredients (
                    id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)""",
                (
                    f"{recipe_id}-l{index}",
                    recipe_id,
                    ingredient_id,
                    raw if raw is not None else f"{quantity} {unit} {name}".strip(),
                    quantity,
                    unit,
                    "confirmed" if ingredient_id else "unmatched",
                    index,
                ),
            )
        self.conn.commit()

    def add_meal(self, meal_id, recipe_id, day, servings, status="planned", slot="dinner", sort_index=0):
        self.conn.execute(
            """INSERT INTO meals (
                id, recipe_id, title, spoken, day, slot, sort_index, servings, status, created_at
            ) VALUES (?, ?, 'meal', 'meal', ?, ?, ?, ?, ?, '2026-01-01T00:00:00+00:00')""",
            (meal_id, recipe_id, day, slot, sort_index, servings, status),
        )
        self.conn.commit()


class ReferenceTests(unittest.TestCase):
    def test_reference_has_250_plus_entries_with_required_fields(self):
        ref = nutrition.reference()
        self.assertGreaterEqual(len(ref), 250)
        for name, entry in ref.items():
            for field in ("kcal_per_100g", "protein_g", "carbs_g", "fat_g", "unit", "usd_per_unit"):
                self.assertIn(field, entry, f"{name} missing {field}")
            self.assertGreater(entry["usd_per_unit"], 0, name)
            self.assertGreaterEqual(entry["kcal_per_100g"], 0, name)

    def test_every_catalog_ingredient_matches_high_confidence(self):
        catalog = Path(__file__).resolve().parents[1] / "data" / "recipes"
        names = set()
        for path in sorted(catalog.glob("catalog-*.json")):
            for recipe in json.loads(path.read_text(encoding="utf-8"))["recipes"]:
                for line in recipe["ingredients"]:
                    names.add(line["name"].lower().strip())
        self.assertGreater(len(names), 100)
        for name in sorted(names):
            key, entry, confidence = nutrition.match_ingredient(name)
            self.assertIsNotNone(key, name)
            self.assertEqual(confidence, "high", name)

    def test_name_matching_fallback(self):
        key, _entry, confidence = nutrition.match_ingredient("boneless skinless chicken thighs")
        self.assertEqual(key, "chicken thighs")
        self.assertIn(confidence, {"high", "medium"})
        key, _entry, confidence = nutrition.match_ingredient("freshly chopped cilantro")
        self.assertEqual(key, "fresh cilantro")
        self.assertEqual(confidence, "medium")
        key, _entry, confidence = nutrition.match_ingredient("galactic moon dust")
        self.assertIsNone(key)
        self.assertEqual(confidence, "none")


class ConversionTests(NutritionBase):
    def test_density_and_count_conversions(self):
        ref = nutrition.reference()
        self.assertAlmostEqual(nutrition.grams_for_quantity(200, "g", None, ref["chicken breast"]), 200.0)
        self.assertAlmostEqual(nutrition.grams_for_quantity(1, "tbsp", None, ref["olive oil"]), 13.5, places=3)
        self.assertAlmostEqual(nutrition.grams_for_quantity(1, "cup", None, ref["rolled oats"]), 80.0, places=3)
        self.assertAlmostEqual(nutrition.grams_for_quantity(2, "each", None, ref["eggs"]), 100.0, places=3)
        self.assertAlmostEqual(nutrition.grams_for_quantity(2, "clove", None, ref["garlic"]), 6.0, places=3)
        self.assertIsNone(nutrition.grams_for_quantity(1, "can", None, ref["eggs"]))
        self.add_ingredient("spinach", "spinach", grams_per_ml=0.5, packages={"bunch": 200})
        facts = {"grams_per_ml": 0.5, "packages": {"bunch": 200}}
        self.assertAlmostEqual(nutrition.grams_for_quantity(1, "ml", facts, ref["baby spinach"]), 0.5)
        self.assertAlmostEqual(nutrition.grams_for_quantity(1, "bunch", facts, ref["baby spinach"]), 200.0)

    def test_line_cost_uses_price_unit(self):
        ref = nutrition.reference()
        self.assertAlmostEqual(nutrition.line_cost_usd(200, "g", 200, ref["chicken breast"]), 1.90, places=4)
        self.assertAlmostEqual(nutrition.line_cost_usd(1, "tbsp", 13.5, ref["olive oil"]), 0.16, places=4)
        override = {"usd_per_unit": 2.5, "unit": "100g"}
        self.assertAlmostEqual(nutrition.line_cost_usd(200, "g", 200, ref["chicken breast"], override), 5.0, places=4)


class RecipeNutritionTests(NutritionBase):
    def test_per_serving_math(self):
        self.add_ingredient("chicken", "chicken breast", grams_per_each=174)
        self.add_ingredient("rice", "long-grain rice")
        self.add_recipe(
            "r1",
            "Chicken and rice",
            2,
            [
                ("chicken breast", 200, "g", "chicken", None),
                ("long-grain rice", 1, "cup", "rice", None),
            ],
        )
        info = nutrition.nutrition_for_recipe(self.conn, "r1")
        # 200 g chicken (165 kcal, 31 p /100g) + 1 cup rice (185 g: 365 kcal, 7 p /100g)
        expected_kcal = (2 * 165 + 1.85 * 365) / 2
        expected_protein = (2 * 31 + 1.85 * 7) / 2
        self.assertAlmostEqual(info["calories"], expected_kcal * 2, places=1)
        self.assertAlmostEqual(info["per_serving"]["calories"], expected_kcal, delta=0.2)
        self.assertAlmostEqual(info["per_serving"]["protein_g"], expected_protein, delta=0.2)
        self.assertEqual(info["matched_ingredients"], 2)
        self.assertEqual(info["total_ingredients"], 2)
        self.assertEqual(info["coverage_pct"], 100)
        self.assertEqual(info["coverage_confidence"], "high")
        self.assertGreater(info["per_serving"]["cost_usd"], 0)

    def test_partial_match_coverage_confidence(self):
        self.add_ingredient("chicken", "chicken breast")
        self.add_ingredient("rice", "long-grain rice")
        self.add_recipe(
            "r2",
            "Mostly matched",
            4,
            [
                ("chicken breast", 300, "g", "chicken", None),
                ("long-grain rice", 200, "g", "rice", None),
                ("mystery powder", 10, "g", None, "10 g mystery powder"),
            ],
        )
        info = nutrition.nutrition_for_recipe(self.conn, "r2")
        self.assertEqual(info["matched_ingredients"], 2)
        self.assertEqual(info["total_ingredients"], 3)
        self.assertEqual(info["coverage_pct"], 67)
        self.assertEqual(info["coverage_confidence"], "medium")
        self.assertEqual(info["unmatched"], ["10 g mystery powder"])

        self.add_recipe(
            "r3",
            "Barely matched",
            2,
            [
                ("chicken breast", 100, "g", "chicken", None),
                ("moon dust", 5, "g", None, "5 g moon dust"),
                ("star sand", 5, "g", None, "5 g star sand"),
            ],
        )
        low = nutrition.nutrition_for_recipe(self.conn, "r3")
        self.assertEqual(low["coverage_pct"], 33)
        self.assertEqual(low["coverage_confidence"], "low")

    def test_raw_text_fallback_and_missing_recipe(self):
        self.add_ingredient("rice", "long-grain rice")
        self.add_recipe("r4", "Raw line", 2, [("long-grain rice", None, None, "rice", "100 g long-grain rice")])
        info = nutrition.nutrition_for_recipe(self.conn, "r4")
        self.assertEqual(info["coverage_pct"], 100)
        self.assertAlmostEqual(info["calories"], 365, delta=0.5)
        with self.assertRaises(HearthError) as caught:
            nutrition.nutrition_for_recipe(self.conn, "nope")
        self.assertEqual(caught.exception.code, "missing_recipe")

    def test_price_overrides_validation_and_effect(self):
        self.add_ingredient("chicken", "chicken breast")
        self.add_recipe("r5", "Chicken", 1, [("chicken breast", 200, "g", "chicken", None)])
        before = nutrition.nutrition_for_recipe(self.conn, "r5")["cost_usd"]
        self.assertAlmostEqual(before, 1.90, places=2)
        saved = nutrition.set_price_override(self.conn, "chicken breast", 2.0, "100g")
        self.assertEqual(saved["ingredient"], "chicken breast")
        after = nutrition.nutrition_for_recipe(self.conn, "r5")["cost_usd"]
        self.assertAlmostEqual(after, 4.00, places=2)
        self.assertEqual(len(nutrition.get_price_overrides(self.conn)), 1)
        self.assertEqual(nutrition.list_price_overrides(self.conn)[0]["usd_per_unit"], 2.0)
        # Validation
        with self.assertRaises(HearthError):
            nutrition.set_price_override(self.conn, "chicken breast", -1)
        with self.assertRaises(HearthError):
            nutrition.set_price_override(self.conn, "chicken breast", True)
        with self.assertRaises(HearthError):
            nutrition.set_price_override(self.conn, "chicken breast", "cheap")
        with self.assertRaises(HearthError):
            nutrition.set_price_override(self.conn, "", 1.0)
        with self.assertRaises(HearthError):
            nutrition.set_price_override(self.conn, "chicken breast", 1.0, "spaceship")
        nutrition.delete_price_override(self.conn, "chicken breast")
        self.assertEqual(nutrition.get_price_overrides(self.conn), {})
        # Overrides passed directly
        direct = nutrition.nutrition_for_recipe(
            self.conn, "r5", overrides={"chicken breast": {"usd_per_unit": 3.0, "unit": "100g"}}
        )
        self.assertAlmostEqual(direct["cost_usd"], 6.00, places=2)

    def test_ensure_tables_is_idempotent(self):
        nutrition.ensure_tables(self.conn)
        nutrition.ensure_tables(self.conn)
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ingredient_price_overrides'"
        ).fetchone()
        self.assertIsNotNone(row)


class WeekRollupTests(NutritionBase):
    def test_week_totals_scaling_skip_and_average(self):
        self.add_ingredient("chicken", "chicken breast")
        self.add_recipe("r1", "Chicken", 2, [("chicken breast", 200, "g", "chicken", None)])
        self.add_meal("m1", "r1", "2026-01-04", 2)  # full recipe: 330 kcal
        self.add_meal("m2", "r1", "2026-01-05", 4)  # double: 660 kcal
        self.add_meal("m3", "r1", "2026-01-05", 2, status="skipped")  # ignored
        self.add_meal("m4", "r1", "2026-01-06", 1, slot="lunch")  # half: 165 kcal
        week = nutrition.week_nutrition(self.conn, "2026-01-04", "2026-01-11")
        self.assertEqual(len(week["days"]), 7)
        self.assertEqual(week["meals_count"], 3)
        self.assertAlmostEqual(week["totals"]["calories"], 1155.0, delta=0.5)
        self.assertAlmostEqual(week["totals"]["protein_g"], 62 + 124 + 31, delta=0.6)
        self.assertAlmostEqual(week["days"][1]["calories"], 660.0, delta=0.5)
        self.assertEqual(week["days"][0]["meals"], 1)
        self.assertEqual(week["days"][2]["meals"], 1)
        self.assertAlmostEqual(week["daily_average"]["calories"], 1155.0 / 7, delta=0.2)
        self.assertAlmostEqual(week["totals"]["cost_usd"], 1.90 * 3.5, places=2)
        self.assertEqual(week["coverage_pct"], 100)

    def test_week_bounds_validation(self):
        with self.assertRaises(HearthError):
            nutrition.week_nutrition(self.conn, "bad", "2026-01-11")
        with self.assertRaises(HearthError):
            nutrition.week_nutrition(self.conn, "2026-01-11", "2026-01-04")


class FilterTests(NutritionBase):
    def test_filter_helpers_thresholds(self):
        self.add_ingredient("chicken", "chicken breast")
        self.add_ingredient("lentils", "green lentils")
        self.add_recipe("high", "High protein", 1, [("chicken breast", 200, "g", "chicken", None)])
        self.add_recipe("cheap", "Cheap lentils", 1, [("green lentils", 100, "g", "lentils", None)])
        ids = {item["id"] for item in nutrition.filter_recipes(self.conn)}
        self.assertEqual(ids, {"high", "cheap"})
        protein = nutrition.filter_recipes(self.conn, min_protein_g=40)
        self.assertEqual([item["id"] for item in protein], ["high"])
        cheap = nutrition.filter_recipes(self.conn, max_cost_per_serving=0.5)
        self.assertEqual([item["id"] for item in cheap], ["cheap"])
        low_cal = nutrition.filter_recipes(self.conn, max_calories=100)
        self.assertEqual(low_cal, [])
        limited = nutrition.filter_recipes(self.conn, recipe_ids=["cheap", "high"], limit=1)
        self.assertEqual(len(limited), 1)
        self.assertEqual(limited[0]["per_serving"]["calories"] > 0, True)
        with self.assertRaises(HearthError):
            nutrition.filter_recipes(self.conn, min_protein_g=-2)
        with self.assertRaises(HearthError):
            nutrition.filter_recipes(self.conn, max_cost_per_serving="cheap")

    def test_recipe_nutrition_map_skips_missing_ids(self):
        self.add_ingredient("chicken", "chicken breast")
        self.add_recipe("r1", "Chicken", 1, [("chicken breast", 100, "g", "chicken", None)])
        mapping = nutrition.recipe_nutrition_map(self.conn, ["r1", "missing", "r1"])
        self.assertEqual(list(mapping.keys()), ["r1"])
        self.assertAlmostEqual(mapping["r1"]["calories"], 165.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
