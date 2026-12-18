import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chow_chart import prep  # noqa: E402


def meal(meal_id, recipe_id, day, title="", slot="dinner", status="planned"):
    return {"id": meal_id, "recipe_id": recipe_id, "day": day, "title": title, "slot": slot, "status": status}


class DurationParsingTests(unittest.TestCase):
    def test_single_units(self):
        self.assertEqual(prep.parse_duration_seconds("Simmer 15 min."), [900])
        self.assertEqual(prep.parse_duration_seconds("Bake for 20 minutes."), [1200])
        self.assertEqual(prep.extract_durations("Rest 45 sec.")[0]["seconds"], 45)
        self.assertEqual(prep.parse_duration_seconds("Chill 1.5 hours."), [5400])

    def test_combined_hours_and_minutes(self):
        items = prep.extract_durations("Braise for 1 hr 30 min, then rest.")
        self.assertEqual([i["seconds"] for i in items], [5400])
        self.assertEqual(items[0]["label"], "1 hr 30 min")
        self.assertEqual(prep.parse_duration_seconds("Roast 2 hours 10 minutes."), [7800])

    def test_range_uses_lower_bound(self):
        items = prep.extract_durations("Bake 20–25 minutes until golden.")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["seconds"], 1200)
        self.assertEqual(prep.parse_duration_seconds("Simmer 10 to 12 minutes."), [600])
        self.assertEqual(prep.parse_duration_seconds("Roast 25-30 min."), [1500])

    def test_multiple_durations_and_plain_text(self):
        self.assertEqual(prep.parse_duration_seconds("Bake 20 minutes. Rest 5 min. Serve."), [1200, 300])
        self.assertEqual(prep.parse_duration_seconds("Season with salt and serve."), [])
        self.assertEqual(prep.parse_duration_seconds(""), [])


class LeadTimeTests(unittest.TestCase):
    def recipe_book(self):
        return {
            "r-thaw": {
                "id": "r-thaw",
                "title": "Chicken traybake",
                "steps": ["Thaw the chicken completely before roasting."],
                "ingredients": [{"name": "chicken thighs", "quantity": 600, "unit": "g"}],
            },
            "r-frozen": {
                "id": "r-frozen",
                "title": "Prawn pasta",
                "steps": ["Boil the pasta and toss with the sauce."],
                "ingredients": [{"name": "frozen prawns", "quantity": 300, "unit": "g"}],
            },
            "r-marinade": {
                "id": "r-marinade",
                "title": "Skirt steak",
                "steps": ["Marinate the steak overnight in the fridge.", "Sear hot and slice."],
                "ingredients": [{"name": "steak"}],
            },
            "r-beans": {
                "id": "r-beans",
                "title": "Black bean stew",
                "steps": ["Soak the dried beans overnight.", "Simmer with onion until tender."],
                "ingredients": [{"name": "black beans"}],
            },
            "r-brine": {
                "id": "r-brine",
                "title": "Pork chops",
                "steps": ["Brine the pork chops for two hours.", "Pan fry."],
                "ingredients": [{"name": "pork chops"}],
            },
            "r-dough": {
                "id": "r-dough",
                "title": "Pizza night",
                "steps": ["Chill the dough overnight before stretching.", "Bake hot."],
                "ingredients": [{"name": "flour"}, {"name": "yeast"}],
            },
            "r-plain": {
                "id": "r-plain",
                "title": "Lemon rice",
                "steps": ["Cook the rice for 15 minutes.", "Rest 5 minutes and season."],
                "ingredients": [{"name": "rice"}, {"name": "lemon"}],
            },
        }

    def test_detects_each_lead_time_kind(self):
        book = self.recipe_book()
        self.assertEqual(prep.detect_lead_times(book["r-thaw"]), [{"action": "Thaw", "lead_hours": 24}])
        self.assertEqual(prep.detect_lead_times(book["r-frozen"]), [{"action": "Thaw", "lead_hours": 24}])
        self.assertEqual(
            prep.detect_lead_times(book["r-marinade"]),
            [{"action": "Marinate overnight", "lead_hours": 24}],
        )
        self.assertEqual(prep.detect_lead_times(book["r-beans"]), [{"action": "Soak beans", "lead_hours": 24}])
        self.assertEqual(prep.detect_lead_times(book["r-brine"]), [{"action": "Brine", "lead_hours": 12}])
        self.assertEqual(prep.detect_lead_times(book["r-dough"]), [{"action": "Chill dough", "lead_hours": 24}])

    def test_no_false_positives(self):
        book = self.recipe_book()
        self.assertEqual(prep.detect_lead_times(book["r-plain"]), [])
        self.assertEqual(prep.detect_lead_times({"title": "Green salad", "steps": ["Toss and serve."]}), [])

    def test_scan_is_date_anchored_and_skips_skipped_meals(self):
        book = self.recipe_book()
        meals = [
            meal("m1", "r-thaw", "2026-12-16", "Chicken traybake"),
            meal("m2", "r-plain", "2026-12-16", "Lemon rice"),
            meal("m3", "r-thaw", "2026-12-20", "Chicken traybake", status="skipped"),
            meal("m4", "r-dough", "2026-12-30", "Pizza night"),
        ]
        alerts = prep.scan_lead_times(meals, list(book.values()), "2026-12-15")
        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert["actions"] if "actions" in alert else alert["action"], "Thaw")
        self.assertEqual(alert["meal_id"], "m1")
        self.assertEqual(alert["recipe_id"], "r-thaw")
        self.assertEqual(alert["meal_day"], "2026-12-16")
        self.assertEqual(alert["lead_hours"], 24)
        self.assertEqual(alert["alert_date"], "2026-12-15")
        self.assertEqual(alert["alert_day"], "Tuesday")
        self.assertIn("Chicken traybake", alert["message"])

    def test_same_day_lead_time(self):
        book = self.recipe_book()
        meals = [meal("m1", "r-brine", "2026-12-16", "Pork chops")]
        alerts = prep.scan_lead_times(meals, book, "2026-12-16")
        self.assertEqual(len(alerts), 1)
        # 12 hours before a 18:00 meal is 06:00 on the same day.
        self.assertEqual(alerts[0]["alert_date"], "2026-12-16")
        self.assertEqual(alerts[0]["action"], "Brine")

    def test_alerts_for_day_includes_due_and_overdue(self):
        book = self.recipe_book()
        meals = [meal("m1", "r-thaw", "2026-12-16", "Chicken traybake")]
        self.assertEqual(prep.alerts_for_day(meals, book, "2026-12-14"), [])
        due = prep.alerts_for_day(meals, book, "2026-12-15")
        self.assertEqual(len(due), 1)
        self.assertFalse(due[0]["overdue"])
        overdue = prep.alerts_for_day(meals, book, "2026-12-16")
        self.assertEqual(len(overdue), 1)
        self.assertTrue(overdue[0]["overdue"])
        self.assertEqual(prep.alerts_for_day(meals, book, "2026-12-17"), [])


class PrepSheetTests(unittest.TestCase):
    def recipes(self):
        return {
            "r1": {
                "id": "r1",
                "title": "Lemon chicken",
                "ingredients": [
                    {"name": "onion", "quantity": 1, "unit": "each"},
                    {"name": "garlic", "quantity": 2, "unit": "clove"},
                    {"name": "long-grain rice", "quantity": 200, "unit": "g"},
                    {"name": "chicken thighs", "quantity": 500, "unit": "g"},
                ],
            },
            "r2": {
                "id": "r2",
                "title": "Beef stir fry",
                "ingredients": [
                    {"name": "onions", "quantity": 1, "unit": "each"},
                    {"name": "fresh garlic", "quantity": 1, "unit": "clove"},
                    {"name": "long-grain rice", "quantity": 300, "unit": "g"},
                    {"name": "beef strips", "quantity": 400, "unit": "g"},
                ],
            },
            "r3": {
                "id": "r3",
                "title": "Garlic soup",
                "ingredients": [
                    {"name": "garlic", "quantity": 3, "unit": "clove"},
                    {"name": "onion", "quantity": 100, "unit": "g"},
                ],
            },
            "r4": {
                "id": "r4",
                "title": "Plain toast",
                "ingredients": [{"name": "bread", "quantity": 2, "unit": "slice"}],
            },
        }

    def test_shared_prep_and_batch_cook(self):
        recipes = self.recipes()
        meals = [
            meal("m1", "r1", "2026-12-14", "Lemon chicken"),
            meal("m2", "r2", "2026-12-15", "Beef stir fry"),
            meal("m3", "r3", "2026-12-16", "Garlic soup"),
            meal("m4", "r4", "2026-12-17", "Plain toast"),
            meal("m5", "r1", "2026-12-25", "Next week chicken"),
        ]
        sheet = prep.prep_sheet(meals, recipes, "2026-12-14")
        self.assertEqual(sheet["week_start"], "2026-12-14")
        shared = {item["key"]: item for item in sheet["shared_prep"]}
        self.assertIn("onion", shared)
        self.assertEqual(shared["onion"]["count"], 3)
        # Mixed count and weight dimensions stay separate and never crash.
        self.assertIn("2 each", shared["onion"]["total_label"])
        self.assertIn("100 g", shared["onion"]["total_label"])
        self.assertIn("garlic", shared)
        self.assertEqual(shared["garlic"]["count"], 3)
        self.assertEqual(shared["garlic"]["total_label"], "6 clove")
        # Next week's meal is outside the requested window.
        self.assertEqual(len(shared["onion"]["meals"]), 3)
        self.assertNotIn("bread", shared)

        batch = {item["key"]: item for item in sheet["batch_cook"]}
        self.assertIn("long grain rice", batch)
        self.assertEqual(batch["long grain rice"]["total_label"], "500 g")
        self.assertEqual(batch["long grain rice"]["count"], 2)
        self.assertIn("Batch-cook", batch["long grain rice"]["task"])

    def test_single_meal_has_no_shared_groups(self):
        recipes = self.recipes()
        sheet = prep.prep_sheet([meal("m1", "r1", "2026-12-14", "Lemon chicken")], recipes, "2026-12-14")
        self.assertEqual(sheet["shared_prep"], [])
        self.assertEqual(sheet["batch_cook"], [])

    def test_build_payload(self):
        recipes = self.recipes()
        recipes["r1"]["steps"] = ["Thaw the chicken before roasting."]
        meals = [meal("m1", "r1", "2026-12-16", "Lemon chicken"), meal("m2", "r2", "2026-12-17", "Beef stir fry")]
        payload = prep.build_prep_payload(meals, recipes, "2026-12-15")
        self.assertEqual(payload["day"], "2026-12-15")
        self.assertEqual([a["action"] for a in payload["alerts"]], ["Thaw"])
        self.assertIn("shared_prep", payload["sheet"])
        self.assertIn("batch_cook", payload["sheet"])


class CookModeModuleTests(unittest.TestCase):
    JS = ROOT / "web" / "js" / "cook_mode.js"

    def test_cook_mode_parses_and_parses_durations(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        check = subprocess.run([node, "--check", str(self.JS)], capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        script = (
            "import { parseDurations, formatClock } from "
            + json.dumps(self.JS.as_uri())
            + ";"
            "const found = parseDurations('Bake 20–25 minutes, rest 1 hr 30 min, cool 45 sec or 1.5 hours.');"
            "console.log(JSON.stringify({seconds: found.map(x => x.seconds), clock: formatClock(3725)}));"
        )
        run = subprocess.run(
            [node, "--input-type=module", "-e", script], capture_output=True, text=True
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout.strip())
        self.assertEqual(data["seconds"], [1200, 5400, 45, 5400])
        self.assertEqual(data["clock"], "1:02:05")

    def test_print_stylesheet_exists_with_media_print(self):
        css = (ROOT / "web" / "print.css").read_text(encoding="utf-8")
        self.assertIn("@media print", css)
        for selector in ("#view-week", "#view-shop", "#recipe-detail", "#prep-sheet", ".no-print"):
            self.assertIn(selector, css)


if __name__ == "__main__":
    unittest.main()
