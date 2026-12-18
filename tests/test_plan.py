"""Leftover placement and a confirmed cook from the preview."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.service import Hearth  # noqa: E402

MON = "2026-12-14"
TUE = "2026-12-15"


class PlanTests(unittest.TestCase):
    def test_an_unspecified_leftover_lands_at_lunch_the_next_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Hearth(Path(tmp))
            home.set_week("2026-12-13")
            home.plan_meal("recipe-skillet", MON, "dinner", leftover_servings=1)
            state = home.state()
            titles = {
                (meal["day"], meal["slot"], meal["title"])
                for day in state["week"]["days"]
                for meal in day["meals"]
            }
            self.assertIn((MON, "dinner", "Lemon chickpea skillet"), titles)
            self.assertIn((TUE, "lunch", "Leftover Lemon chickpea skillet"), titles)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            shop = [
                item
                for aisle in state["shop"]["aisles"]
                for item in aisle["items"]
                if item["label"] == "spinach"
            ]
            self.assertEqual(shop, [])

    def test_cook_from_preview_deducts_the_physical_lot(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Hearth(Path(tmp))
            home.set_week("2026-12-13")
            home.plan_meal("recipe-skillet", MON, "dinner")
            meal_id = home.conn.execute(
                "SELECT id FROM meals WHERE title = ?",
                ("Lemon chickpea skillet",),
            ).fetchone()["id"]
            home.cook_from_preview(meal_id)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)


if __name__ == "__main__":
    unittest.main()
