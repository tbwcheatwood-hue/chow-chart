"""Sunday to Thursday, through the real service — the release gate."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.service import Hearth, HearthError  # noqa: E402

MON = "2026-12-14"
TUE = "2026-12-15"
SUN = "2026-12-13"
WEEK = "2026-12-13"


def kitchen(root: Path) -> Hearth:
    home = Hearth(root / "profile")
    home.set_week(WEEK)
    return home


def meal_named(state, title):
    for day in state["week"]["days"]:
        for meal in day["meals"]:
            if meal["title"] == title:
                return meal
    raise AssertionError(title)


def shop_spinach(state):
    for aisle in state["shop"]["aisles"]:
        for item in aisle["items"]:
            if item["label"] == "spinach" and item["origin"] == "suggestion":
                return item
    return None


class SundayLoop(unittest.TestCase):
    def test_shortage_shifts_total_stays_and_stock_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            home.plan_meal("recipe-skillet", MON, "dinner", leftover_servings=1, leftover_day=TUE, leftover_slot="lunch")
            home.plan_meal("recipe-pasta", TUE, "dinner")
            state = home.state()
            skillet = meal_named(state, "Lemon chickpea skillet")
            pasta = meal_named(state, "Spinach pasta")
            self.assertEqual(skillet["shortages"], [])
            self.assertEqual(pasta["shortages"][0]["short_qty"], 100)
            self.assertEqual(shop_spinach(state)["amount_needed"], 100)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)

            preview = home.preview_move(pasta["id"], MON, "dinner", before_meal_id=skillet["id"])
            self.assertFalse(preview["blocked"])
            self.assertEqual(
                preview["headline"],
                "Moving dinner changed one thing: Pasta now gets the remaining spinach first. The skillet is short 100 g.",
            )
            self.assertIn("It is now for the skillet, not the pasta.", preview["details"][0])
            self.assertIn("Physical stock stays 250 g.", preview["details"][1])

            applied = home.apply_move(pasta["id"], MON, "dinner", before_meal_id=skillet["id"])
            state = applied["state"]
            self.assertEqual(applied["explanation"]["headline"], preview["headline"])
            skillet = meal_named(state, "Lemon chickpea skillet")
            pasta = meal_named(state, "Spinach pasta")
            self.assertEqual(skillet["shortages"][0]["short_qty"], 100)
            self.assertEqual(pasta["shortages"], [])
            self.assertEqual(shop_spinach(state)["amount_needed"], 100)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            suggestion_id = shop_spinach(state)["id"]

            state = home.undo()["state"]
            skillet = meal_named(state, "Lemon chickpea skillet")
            pasta = meal_named(state, "Spinach pasta")
            self.assertEqual(pasta["shortages"][0]["short_qty"], 100)
            self.assertEqual(skillet["shortages"], [])
            self.assertEqual(shop_spinach(state)["id"], suggestion_id)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            home.close()

    def test_cook_then_leftover_conflict_and_double_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            planned = home.plan_meal(
                "recipe-skillet", MON, "dinner", leftover_servings=1, leftover_day=TUE, leftover_slot="lunch"
            )
            preview = home.preview_cook(planned["meal_id"])
            spinach = [line for line in preview["lines"] if line["name"] == "spinach"]
            self.assertEqual(spinach[0]["quantity"], 150)
            home.cook(planned["meal_id"], preview["lines"], leftover_servings=1)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            state = home.state()
            leftover = meal_named(state, "Leftover Lemon chickpea skillet")
            self.assertEqual(leftover["projection_status"], "leftover")
            portion_id = leftover["consumes_portion_id"]
            moved = home.apply_move(leftover["id"], SUN, "lunch")
            conflicted = meal_named(moved["state"], "Leftover Lemon chickpea skillet")
            self.assertEqual(conflicted["projection_status"], "conflict")
            self.assertIn("before", conflicted["summary"].lower())
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            home.undo()
            with self.assertRaises(HearthError) as caught:
                home.assign_portion(portion_id, "2026-12-16", "dinner")
            self.assertEqual(caught.exception.code, "portion_taken")
            state = home.state()
            self.assertEqual(len([m for day in state["week"]["days"] for m in day["meals"] if m["consumes_portion_id"] == portion_id]), 1)
            home.close()

    def test_shop_checkoff_receive_is_idempotent_and_keeps_manual_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            home.plan_meal("recipe-skillet", MON, "dinner", leftover_servings=1, leftover_day=TUE)
            home.plan_meal("recipe-pasta", TUE, "dinner")
            cooked = home.preview_cook(meal_named(home.state(), "Lemon chickpea skillet")["id"])
            home.cook(meal_named(home.state(), "Lemon chickpea skillet")["id"], cooked["lines"], leftover_servings=1)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            state = home.state()
            suggestion = shop_spinach(state)
            self.assertEqual(suggestion["amount_needed"], 100)
            checked = home.check_shop(suggestion["id"], True)["state"]
            self.assertTrue(shop_spinach(checked)["checked"])
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            home.add_manual("oat milk", "Dairy")
            received = home.receive(
                quantity=100,
                unit="g",
                idempotency_key="spinach-thursday",
                ingredient_id="spinach",
                shop_item_id=suggestion["id"],
                location="fridge",
            )
            self.assertFalse(received["replayed"])
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 200)
            state = received["state"]
            # Checked suggestion remains even though the shortage cleared.
            kept = shop_spinach(state)
            self.assertIsNotNone(kept)
            self.assertTrue(kept["checked"])
            self.assertEqual(kept["amount_needed"], 0)
            manuals = [item for aisle in state["shop"]["aisles"] for item in aisle["items"] if item["manual"]]
            self.assertEqual([item["label"] for item in manuals], ["oat milk"])
            again = home.receive(
                quantity=100,
                unit="g",
                idempotency_key="spinach-thursday",
                ingredient_id="spinach",
                location="fridge",
            )
            self.assertTrue(again["replayed"])
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 200)
            home.close()

    def test_servings_unknown_incompatible_persist_and_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = kitchen(root)
            home.plan_meal("recipe-pasta", TUE, "dinner")
            pasta = meal_named(home.state(), "Spinach pasta")
            home.update_meal(pasta["id"], servings=4)
            state = home.state()
            pasta = meal_named(state, "Spinach pasta")
            self.assertEqual(pasta["servings"], 4)
            self.assertEqual(pasta["shortages"][0]["short_qty"], 150)  # 400 needed, 250 on hand
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)

            home.add_lot(name="flour", quantity=2, unit="cup", location="cupboard", certainty="known")
            added = home.add_recipe(
                "Plain flour paste",
                1,
                5,
                [{"name": "flour", "raw": "100 g flour", "quantity": 100, "unit": "g"}],
            )
            home.plan_meal(added["recipe_id"], "2026-12-16", "dinner")
            flour_meal = meal_named(home.state(), "Plain flour paste")
            self.assertEqual(flour_meal["projection_status"], "incompatible")
            labels = [item["label"] for aisle in home.state()["shop"]["aisles"] for item in aisle["items"]]
            self.assertNotIn("flour", labels)

            cumin = home.add_recipe(
                "Cumin rice",
                1,
                20,
                [
                    {"name": "rice", "raw": "80 g rice", "quantity": 80, "unit": "g"},
                    {"name": "cumin", "raw": "5 g cumin", "quantity": 5, "unit": "g"},
                ],
            )
            home.plan_meal(cumin["recipe_id"], "2026-12-17", "dinner")
            cumin_meal = meal_named(home.state(), "Cumin rice")
            self.assertEqual(cumin_meal["projection_status"], "unknown")
            self.assertNotIn("cumin", [item["label"] for aisle in home.state()["shop"]["aisles"] for item in aisle["items"]])

            home.add_manual("oat milk", "Dairy")
            home.close()

            again = Hearth(root / "profile")
            again.set_week(WEEK)
            self.assertEqual(again.ingredient_quantity("spinach", "g"), 250)
            self.assertEqual(meal_named(again.state(), "Spinach pasta")["servings"], 4)
            manuals = [item["label"] for aisle in again.state()["shop"]["aisles"] for item in aisle["items"] if item["manual"]]
            self.assertIn("oat milk", manuals)
            backup = again.backup_to(root / "backup.sqlite")
            blob = backup.read_bytes()
            again.close()

            fresh = Hearth(root / "clean")
            fresh.restore_bytes(blob)
            fresh.set_week(WEEK)
            self.assertEqual(fresh.ingredient_quantity("spinach", "g"), 250)
            self.assertEqual(meal_named(fresh.state(), "Spinach pasta")["servings"], 4)
            # Still offline: a new plan projects against the restored pantry only.
            fresh.plan_meal("recipe-skillet", MON, "dinner")
            restored = meal_named(fresh.state(), "Lemon chickpea skillet")
            self.assertEqual(restored["projection_status"], "can_cook")
            self.assertEqual(fresh.ingredient_quantity("spinach", "g"), 250)
            fresh.close()

    def test_ranking_names_the_reason_and_pins_block_moves(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            hero = home.state()["today_view"]["recommendation"]
            self.assertEqual(hero["title"], "Lemon chickpea skillet")
            self.assertEqual(hero["reason"], "Uses the spinach and feta you flagged and needs nothing from the store.")
            planned = home.plan_meal("recipe-skillet", MON, "dinner")
            home.update_meal(planned["meal_id"], pinned=True)
            blocked = home.preview_move(planned["meal_id"], TUE, "dinner")
            self.assertTrue(blocked["blocked"])
            self.assertEqual(blocked["code"], "pinned")
            with self.assertRaises(HearthError):
                home.apply_move(planned["meal_id"], TUE, "dinner")
            home.close()

    def test_guessed_alias_does_not_match_and_confirmed_alias_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            guessed = home.quick_add("greens 10 g fridge")
            self.assertFalse(guessed["matched"])
            self.assertTrue(guessed["warning"])
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            home.quick_add("garbanzo beans 50 g cupboard")
            self.assertEqual(home.ingredient_quantity("chickpeas", "g"), 450)
            with self.assertRaises(HearthError):
                home.quick_add("spinach 2 handful fridge")
            home.close()

    def test_exclusion_is_not_described_as_an_allergy_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            state = home.set_exclusion("lemon", True)["state"]
            titles = [item["title"] for item in state["today_view"]["can_cook_now"]]
            self.assertNotIn("Lemon chickpea skillet", titles)
            self.assertIn("not an allergy check", state["today_view"]["excluded_note"])
            home.close()


if __name__ == "__main__":
    unittest.main()
