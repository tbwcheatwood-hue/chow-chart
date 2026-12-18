"""Adversarial regression tests for kitchen math, prep, search, checkout, and locks."""

import json
import math
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from chow_chart import nutrition, prep, store_checkout
from chow_chart import units
from chow_chart.db import connect
from chow_chart.seed import seed, sync_catalog
from chow_chart.service import Hearth
from chow_chart.services.common import HearthError
from chow_chart.services.search import search_recipes

ROOT = Path(__file__).resolve().parents[1]


class ReferenceAndUnitsTests(unittest.TestCase):
    def test_ingredient_reference_is_clean_and_valid(self):
        raw = (ROOT / "data" / "ingredient_ref.json").read_text(encoding="utf-8")
        duplicates = []

        def hook(pairs):
            seen = set()
            for key, _value in pairs:
                if key in seen:
                    duplicates.append(key)
                seen.add(key)
            return dict(pairs)

        data = json.loads(raw, object_pairs_hook=hook)
        self.assertEqual(duplicates, [])
        self.assertGreaterEqual(len(data), 250)
        for name, entry in data.items():
            self.assertIsInstance(entry, dict, name)
            for field in ("kcal_per_100g", "protein_g", "carbs_g", "fat_g"):
                value = entry.get(field)
                self.assertIsInstance(value, (int, float), f"{name}.{field}")
                self.assertEqual(value, value, f"{name}.{field} NaN")
                self.assertGreaterEqual(value, 0, f"{name}.{field}")
                self.assertLessEqual(value, 1000, f"{name}.{field}")
            for field in ("grams_per_ml", "grams_per_cup", "grams_per_unit"):
                value = entry.get(field)
                if value is not None:
                    self.assertGreater(value, 0, f"{name}.{field}")
                    self.assertTrue(math.isfinite(value), f"{name}.{field}")
            price = entry.get("usd_per_unit")
            if price is not None:
                self.assertGreater(price, 0, f"{name}.price")
                self.assertLess(price, 250, f"{name}.price")
            macros = entry["protein_g"] + entry["carbs_g"] + entry["fat_g"]
            self.assertLessEqual(macros, 100.5, name)

    def test_units_reject_nonfinite_and_zero_facts(self):
        with self.assertRaises(units.ConversionError):
            units.to_grams(float("nan"), "g", {"grams_per_ml": 1.0})
        with self.assertRaises(units.ConversionError):
            units.to_grams(1.0, "cup", {"grams_per_ml": 0})
        with self.assertRaises(units.ConversionError):
            units.convert(float("inf"), "g", "kg")
        with self.assertRaises(units.ConversionError):
            units.sum_compatible([(1.0, "g"), (float("nan"), "kg")])
        self.assertIsNone(units.tidy(float("nan")))
        self.assertIsNone(units.tidy(float("inf")))
        self.assertEqual(units.fmt_qty(float("nan")), "")
        self.assertEqual(units.convert(500, "g", "kg"), 0.5)


class NutritionEdgeTests(unittest.TestCase):
    def _db(self, tmp):
        conn = connect(Path(tmp) / "kitchen.db")
        seed(conn)
        return conn

    def test_negative_servings_and_malformed_lines_stay_finite_and_nonnegative(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = self._db(tmp)
            conn.execute(
                """INSERT INTO recipes (id, title, spoken, summary, source_name, source_note,
                   servings, minutes, steps_json, tags, created_by, created_at)
                   VALUES ('bad-recipe', 'Bad recipe', 'Bad', '', 'K', '', -2, 10, '[]', '', 'user', 't')"""
            )
            conn.execute(
                """INSERT INTO ingredients (id, name, aisle, grams_per_ml, grams_per_each)
                   VALUES ('bad-ing', 'bad ingredient', 'Other', -1, 0)"""
            )
            conn.execute(
                """INSERT INTO recipe_ingredients (id, recipe_id, ingredient_id, raw_text, quantity, unit,
                   match_status, optional, sort_index)
                   VALUES ('bl0', 'bad-recipe', NULL, '100 g rice', 100, 'g', 'unmatched', 0, 0)"""
            )
            conn.execute(
                """INSERT INTO recipe_ingredients (id, recipe_id, ingredient_id, raw_text, quantity, unit,
                   match_status, optional, sort_index)
                   VALUES ('bl1', 'bad-recipe', NULL, 'spinach negative', -50, 'g', 'unmatched', 0, 1)"""
            )
            conn.execute(
                """INSERT INTO recipe_ingredients (id, recipe_id, ingredient_id, raw_text, quantity, unit,
                   match_status, optional, sort_index)
                   VALUES ('bl2', 'bad-recipe', 'bad-ing', 'bad cups', 2, 'cup', 'unmatched', 0, 2)"""
            )
            conn.execute(
                """INSERT INTO recipe_ingredients (id, recipe_id, ingredient_id, raw_text, quantity, unit,
                   match_status, optional, sort_index)
                   VALUES ('bl3', 'bad-recipe', NULL, '100 g bad ingredient', 100, 123, 'unmatched', 0, 3)"""
            )
            conn.commit()
            result = nutrition.nutrition_for_recipe(conn, "bad-recipe")
            encoded = json.dumps(result, allow_nan=False)
            self.assertIn("per_serving", json.loads(encoded))
            for field in ("calories", "protein_g", "carbs_g", "fat_g", "cost_usd"):
                self.assertGreaterEqual(result[field], 0)
                self.assertTrue(math.isfinite(result[field]))
                self.assertGreaterEqual(result["per_serving"][field], 0)
                self.assertTrue(math.isfinite(result["per_serving"][field]))
            self.assertEqual(result["servings"], 1.0)
            self.assertGreater(result["coverage_pct"], 0)
            self.assertLess(result["coverage_pct"], 100)
            self.assertTrue(result["unmatched"])

            # Zero servings also behaves as one serving, not a division blow-up.
            conn.execute("UPDATE recipes SET servings = 0 WHERE id = 'bad-recipe'")
            conn.commit()
            zero = nutrition.nutrition_for_recipe(conn, "bad-recipe")
            self.assertEqual(zero["servings"], 1.0)
            json.dumps(zero, allow_nan=False)

            # Corrupted override rows are skipped rather than leaking NaN into totals.
            nutrition.ensure_tables(conn)
            conn.execute(
                "INSERT INTO ingredient_price_overrides (ingredient, usd_per_unit, unit, updated_at) VALUES ('rice', -3, '100g', 't')"
            )
            conn.execute(
                "INSERT INTO ingredient_price_overrides (ingredient, usd_per_unit, unit, updated_at) VALUES ('salt', 'oops', 'g', 't')"
            )
            conn.commit()
            self.assertEqual(nutrition.list_price_overrides(conn), [])

            # Weekly rollup with a negative/NaN-ish meal serving stays finite.
            today = date.today().isoformat()
            conn.execute(
                """INSERT INTO meals (id, recipe_id, title, spoken, day, slot, sort_index, servings,
                   status, created_at) VALUES ('m-bad', 'bad-recipe', 'Bad', 'Bad', ?, 'dinner', 0, -4, 'planned', 't')""",
                (today,),
            )
            conn.commit()
            week = nutrition.week_nutrition(conn, today, (date.today() + timedelta(days=1)).isoformat())
            json.dumps(week, allow_nan=False)
            for field in ("calories", "protein_g", "carbs_g", "fat_g", "cost_usd"):
                self.assertGreaterEqual(week["totals"][field], 0)
                self.assertTrue(math.isfinite(week["totals"][field]))

            empty = nutrition.week_nutrition(conn, "2020-01-05", "2020-01-12")
            self.assertEqual(empty["meals_count"], 0)
            json.dumps(empty, allow_nan=False)
            conn.close()


class PrepEdgeTests(unittest.TestCase):
    def test_ranges_and_false_positives(self):
        self.assertEqual(prep.parse_duration_seconds("Brine 8–12 hours."), [8 * 3600])
        self.assertEqual(prep.parse_duration_seconds("Brine 8 to 12 hours."), [8 * 3600])
        self.assertEqual(prep.parse_duration_seconds("Chill 1.5 hours."), [5400])
        self.assertEqual(prep.parse_duration_seconds("Rest 24h."), [86400])
        self.assertEqual(prep.parse_duration_seconds("Bake at 350°F for 20 min in a 12-inch skillet."), [1200])
        self.assertEqual(prep.parse_duration_seconds("Set oven to 180°C."), [])
        self.assertEqual(prep.parse_duration_seconds("Use 2-3 cloves and a 12-inch pan."), [])
        self.assertEqual(prep.parse_duration_seconds("Simmer 8–12 minutes."), [8 * 60])

    def test_alert_dates_cross_year_boundary_without_off_by_one(self):
        meals = [
            {
                "id": "m-newyear",
                "recipe_id": "r-thaw",
                "day": "2027-01-01",
                "slot": "dinner",
                "status": "planned",
            }
        ]
        recipes = [{"id": "r-thaw", "title": "Thawed chicken", "steps": ["Thaw the chicken in the fridge."], "lines": []}]
        alerts = prep.scan_lead_times(meals, recipes, "2026-12-31")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["alert_date"], "2026-12-31")
        self.assertEqual(alerts[0]["meal_day"], "2027-01-01")
        due = prep.alerts_for_day(meals, recipes, "2027-01-01")
        self.assertEqual(len(due), 1)
        self.assertTrue(due[0]["overdue"])
        # A thaw planned five days out is outside the 7-day window after it moves.
        far = prep.scan_lead_times(
            [{**meals[0], "day": "2027-01-10"}], recipes, "2026-12-31"
        )
        self.assertEqual(far, [])

    def test_prep_sheet_survives_nonfinite_and_mixed_units(self):
        meals = [
            {"id": "m1", "recipe_id": "r1", "day": "2026-12-14", "slot": "dinner", "status": "planned"},
            {"id": "m2", "recipe_id": "r2", "day": "2026-12-15", "slot": "dinner", "status": "planned"},
        ]
        recipes = [
            {
                "id": "r1",
                "title": "Onion soup",
                "ingredients": [
                    {"name": "onion", "quantity": 500, "unit": "g"},
                    {"name": "rice", "quantity": float("nan"), "unit": "g"},
                    {"name": "garlic", "quantity": "bad", "unit": "clove"},
                ],
            },
            {
                "id": "r2",
                "title": "Onion rice",
                "ingredients": [
                    {"name": "onion", "quantity": 1, "unit": "kg"},
                    {"name": "rice", "quantity": 2, "unit": "cup"},
                ],
            },
        ]
        sheet = prep.prep_sheet(meals, recipes, "2026-12-14")
        names = [item["name"] for item in sheet["shared_prep"]]
        self.assertIn("onion", names)
        onion = next(item for item in sheet["shared_prep"] if item["name"] == "onion")
        self.assertIn("1500", onion["total_label"])
        self.assertIn("rice", [item["name"] for item in sheet["batch_cook"]])
        json.dumps(sheet, allow_nan=False)

    def test_invalid_day_in_features_raises_bad_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "p", seed_demo=True)
            try:
                with self.assertRaises(HearthError) as caught:
                    hearth.prep_week("not-a-date")
                self.assertEqual(caught.exception.code, "bad_day")
                with self.assertRaises(HearthError) as caught:
                    hearth.prep_alerts_today("also-bad")
                self.assertEqual(caught.exception.code, "bad_day")
            finally:
                hearth.close()


class SearchSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        conn = connect(Path(cls.tmp.name) / "search.db")
        seed(conn)
        sync_catalog(conn)
        cls.conn = conn
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _conn(self):
        return connect(Path(self.tmp.name) / "search.db")

    def test_adversarial_fts_queries_never_raise(self):
        conn = self._conn()
        try:
            queries = [
                '"',
                "'",
                "NEAR/3",
                "a OR b",
                "NOT",
                "*",
                "-",
                "(",
                ")",
                'foo" OR "bar',
                "-term*",
                "NEAR(",
                "x" * 3000,
                " ".join(["word"] * 2000),
                "\x00",
                "\\",
                "%",
                "_",
                "a AND b OR c NOT d NEAR/2 (e)",
            ]
            for query in queries:
                result = search_recipes(conn, q=query, limit=10)
                self.assertIsInstance(result, dict, query[:30])
                self.assertGreaterEqual(result["total"], 0)
                self.assertLessEqual(len(result["items"]), 10)
        finally:
            conn.close()

    def test_fts_expression_is_bounded(self):
        from chow_chart.services.search import _fts_expr

        expr = _fts_expr(" ".join(f"token{i}" for i in range(100)))
        self.assertEqual(expr.count(" AND "), 31)
        self.assertNotIn("OR", expr)
        self.assertEqual(_fts_expr("* - ( ) \x00"), "")

    def test_multi_facet_search_and_pantry_sort_are_fast(self):
        conn = self._conn()
        try:
            search_recipes(conn, q="chicken", cuisine="Thai", max_time=30)
            start = time.perf_counter()
            result = search_recipes(conn, q="chicken", cuisine="Thai", max_time=30)
            elapsed_ms = (time.perf_counter() - start) * 1000
            self.assertIn("items", result)
            self.assertLess(elapsed_ms, 250, f"facet search took {elapsed_ms:.1f} ms")

            start = time.perf_counter()
            pantry = search_recipes(conn, pantry_match=True, limit=40)
            elapsed_ms = (time.perf_counter() - start) * 1000
            self.assertIn("items", pantry)
            self.assertLess(elapsed_ms, 250, f"pantry search took {elapsed_ms:.1f} ms")
        finally:
            conn.close()


class CheckoutAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "checkout.db"
        conn = connect(self.path)
        seed(conn)
        self.ingredient_id = conn.execute("SELECT id FROM ingredients WHERE name = 'spinach'").fetchone()["id"]
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def _raw(self):
        conn = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _add_item(self, conn, item_id="item-1", qty=250, aisle="Produce"):
        conn.execute(
            """INSERT INTO shop_items (id, origin, ingredient_id, unit, label, aisle, amount_needed,
               checked, estimate, created_at) VALUES (?, 'manual', ?, 'g', 'spinach', ?, ?, 1, 0, 't')""",
            (item_id, self.ingredient_id, aisle, qty),
        )
        conn.commit()

    def _lot_total(self, conn):
        rows = conn.execute(
            "SELECT quantity, unit FROM lots WHERE ingredient_id = ? AND active = 1", (self.ingredient_id,)
        ).fetchall()
        total = 0.0
        for row in rows:
            if row["quantity"] is None:
                continue
            qty = float(row["quantity"])
            total += qty * 1000 if row["unit"] == "kg" else qty
        return total

    def test_sequential_replay_never_double_stocks(self):
        conn = self._raw()
        try:
            before = self._lot_total(conn)
            self._add_item(conn, "replay-1", 250)
            first = store_checkout.checkout_checked_items(conn, now="2026-12-18T12:00:00+00:00")
            self.assertEqual(first["count"], 1)
            after_first = self._lot_total(conn)
            second = store_checkout.checkout_checked_items(conn, now="2026-12-18T12:00:00+00:00")
            self.assertEqual(second["count"], 0)
            self.assertEqual(self._lot_total(conn), after_first)
            self.assertAlmostEqual(after_first - before, 250, places=4)
        finally:
            conn.close()

    def test_concurrent_checkout_claims_each_item_once(self):
        setup = self._raw()
        try:
            before = self._lot_total(setup)
            self._add_item(setup, "race-1", 300)
        finally:
            setup.close()
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            conn = self._raw()
            try:
                barrier.wait(timeout=5)
                results.append(store_checkout.checkout_checked_items(conn, now="2026-12-18T12:00:00+00:00"))
            except Exception as exc:  # noqa: BLE001 — recorded for assertion
                errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(sum(item["count"] for item in results), 1)
        check = self._raw()
        try:
            self.assertAlmostEqual(self._lot_total(check) - before, 300, places=4)
        finally:
            check.close()

    def test_checkout_merges_units_sets_freezer_expiry_and_skips_bad_rows(self):
        conn = self._raw()
        try:
            conn.execute(
                """INSERT INTO lots (id, ingredient_id, location, quantity, unit, certainty, use_first,
                   sample, active, created_at, updated_at)
                   VALUES ('lot-existing', ?, 'fridge', 1, 'kg', 'known', 0, 0, 1, 't', 't')""",
                (self.ingredient_id,),
            )
            conn.commit()
            self._add_item(conn, "merge-1", 500)
            self._add_item(conn, "bad-qty", "not-a-number", aisle="Frozen")
            result = store_checkout.checkout_checked_items(conn, now="not-a-date")
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["skipped"][0]["reason"], "no_known_amount")
            still_there = conn.execute("SELECT id FROM shop_items WHERE id = 'bad-qty'").fetchone()
            self.assertIsNotNone(still_there)
            merged = conn.execute("SELECT quantity, unit FROM lots WHERE id = 'lot-existing'").fetchone()
            self.assertEqual((merged["quantity"], merged["unit"]), (1.5, "kg"))
            # Frozen aisle goes to the freezer with a 180-day shelf life from today.
            conn.execute(
                """INSERT INTO shop_items (id, origin, ingredient_id, unit, label, aisle, amount_needed,
                   checked, estimate, created_at) VALUES ('frozen-1', 'manual', ?, 'g', 'spinach', 'Frozen', 200, 1, 0, 't')""",
                (self.ingredient_id,),
            )
            conn.commit()
            frozen = store_checkout.checkout_checked_items(conn, now="2026-12-18T12:00:00+00:00")
            moved = frozen["moved"][0]
            self.assertEqual(moved["location"], "freezer")
            expected = (date(2026, 12, 18) + timedelta(days=180)).isoformat()
            self.assertEqual(moved["expires_on"], expected)
            lot = conn.execute("SELECT location, note FROM lots WHERE id = ?", (moved["lot_id"],)).fetchone()
            self.assertEqual(lot["location"], "freezer")
            self.assertIn(expected, lot["note"])
        finally:
            conn.close()

    def test_staple_rejects_nonfinite_minimum(self):
        conn = self._raw()
        try:
            for bad in (float("nan"), float("inf"), -1):
                with self.assertRaises(HearthError) as caught:
                    store_checkout.upsert_staple(
                        conn, {"ingredient_id": self.ingredient_id, "min_qty": bad, "unit": "g"}
                    )
                self.assertEqual(caught.exception.code, "bad_quantity")
        finally:
            conn.close()


class LeftoverAndLockAuditTests(unittest.TestCase):
    def test_batch_move_and_undo_keep_leftovers_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "p", seed_demo=True)
            try:
                monday = (date.today() - timedelta(days=date.today().weekday())).isoformat()
                hearth.plan_meal("recipe-skillet", monday, "dinner", leftover_servings=1)
                meals = [
                    meal
                    for day in hearth.state()["week"]["days"]
                    for meal in day["meals"]
                ]
                parent = next(meal for meal in meals if meal["title"] == "Lemon chickpea skillet")
                leftover = next(meal for meal in meals if meal["title"].startswith("Leftover"))
                portions = [dict(row) for row in hearth.conn.execute("SELECT * FROM portions")]
                self.assertEqual(len(portions), 1)
                self.assertEqual(portions[0]["source_meal_id"], parent["id"])
                self.assertEqual(portions[0]["allocated_meal_id"], leftover["id"])

                moved = hearth.apply_move(parent["id"], monday, "lunch", None)
                meal_ids = {m["id"] for day in moved["state"]["week"]["days"] for m in day["meals"]}
                for portion in hearth.conn.execute("SELECT * FROM portions"):
                    self.assertIn(portion["source_meal_id"], meal_ids)
                    self.assertIn(portion["allocated_meal_id"], meal_ids)
                untouched = next(
                    meal
                    for day in moved["state"]["week"]["days"]
                    for meal in day["meals"]
                    if meal["id"] == leftover["id"]
                )
                self.assertTrue(untouched["from_label"])

                hearth.undo()
                restored = hearth.state()
                self.assertTrue(any(
                    meal["id"] == leftover["id"]
                    for day in restored["week"]["days"]
                    for meal in day["meals"]
                ))
                self.assertEqual(len([dict(r) for r in hearth.conn.execute("SELECT * FROM portions")]), 1)
            finally:
                hearth.close()

    def test_network_helpers_do_not_hold_the_kitchen_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "p", seed_demo=True)
            try:
                # media_status: health check must happen outside the lock.
                entered = threading.Event()
                release = threading.Event()

                def blocking_health(*args, **kwargs):
                    entered.set()
                    release.wait(timeout=5)
                    return False

                with mock.patch("chow_chart.media_pipeline.comfyui_healthy", blocking_health):
                    worker = threading.Thread(target=hearth.media_status)
                    worker.start()
                    self.assertTrue(entered.wait(timeout=3))
                    start = time.perf_counter()
                    hearth.state()
                    self.assertLess((time.perf_counter() - start), 0.5)
                    release.set()
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

                # media_recipe_photo: engine work must happen outside the lock.
                entered.clear()
                release.clear()

                class SlowEngine:
                    def process_recipe(self, recipe_id, **kwargs):
                        entered.set()
                        release.wait(timeout=5)
                        return {"recipe_id": recipe_id, "photo": "/media/recipes/x-full.webp"}

                hearth._media_engine = SlowEngine()
                worker = threading.Thread(target=lambda: hearth.media_recipe_photo("recipe-skillet", "fetch"))
                worker.start()
                self.assertTrue(entered.wait(timeout=3))
                start = time.perf_counter()
                hearth.state()
                self.assertLess((time.perf_counter() - start), 0.5)
                release.set()
                worker.join(timeout=5)
                self.assertFalse(worker.is_alive())

                # Local AI calls must happen outside the lock.
                for name in ("suggest_substitutions", "remix_from_pantry"):
                    entered.clear()
                    release.clear()

                    def blocking_ai(*args, **kwargs):
                        entered.set()
                        release.wait(timeout=5)
                        return {"available": False, "recipe": None, "substitutions": []}

                    with mock.patch(f"chow_chart.services.features.local_ai.{name}", blocking_ai):
                        if name == "suggest_substitutions":
                            call = lambda: hearth.ai_substitute({"recipe_id": "recipe-skillet", "missing_ingredient": "spinach"})
                        else:
                            call = lambda: hearth.ai_remix({})
                        worker = threading.Thread(target=call)
                        worker.start()
                        self.assertTrue(entered.wait(timeout=3))
                        start = time.perf_counter()
                        hearth.state()
                        self.assertLess((time.perf_counter() - start), 0.5)
                        release.set()
                        worker.join(timeout=5)
                        self.assertFalse(worker.is_alive())
            finally:
                hearth.close()

    def test_settings_validation_is_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "p", seed_demo=True)
            try:
                hearth.update_settings({"theme": "light"})
                with self.assertRaises(HearthError):
                    hearth.update_settings({"theme": "dark", "ai_url": "http://example.com"})
                self.assertEqual(hearth.settings()["theme"], "light")
                hearth.state()
                self.assertEqual(hearth.settings()["theme"], "light")
            finally:
                hearth.close()


if __name__ == "__main__":
    unittest.main()
