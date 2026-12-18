"""Import, recipe preview, and photo upload. The sample kitchen stays put."""

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.importer import preview_recipe  # noqa: E402
from chow_chart.photos import prepare  # noqa: E402
from chow_chart.server import make_server  # noqa: E402
from chow_chart.service import Hearth, HearthError  # noqa: E402

WEEK = "2026-12-13"
HTML = """
<html><head>
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@graph": [
    {"@type": "BreadcrumbList", "itemListElement": []},
    {
      "@type": "Recipe",
      "name": "Ada's soup",
      "author": {"@type": "Person", "name": "Ada"},
      "url": "https://example.com/soup",
      "description": "A small pot.",
      "recipeYield": "4 servings",
      "totalTime": "PT40M",
      "image": "https://example.com/secret.jpg",
      "recipeIngredient": ["200 g lentils", "1 lemon", "2 pinches salt", "1/2 onion"],
      "recipeInstructions": [
        {"@type": "HowToStep", "text": "Simmer the lentils.", "performTime": "PT30M"},
        {"@type": "HowToSection", "name": "Finish", "itemListElement": [
          {"@type": "HowToStep", "text": "Add the lemon."}
        ]}
      ]
    }
  ]
}
</script>
</head><body><p>Unattributed page text that must not become the recipe.</p></body></html>
"""


def kitchen(root: Path) -> Hearth:
    home = Hearth(root / "profile")
    home.set_week(WEEK)
    return home


class ParseTests(unittest.TestCase):
    def test_jsonld_attributes_author_and_skips_the_photo(self):
        preview = preview_recipe("jsonld", HTML)
        self.assertEqual(preview["title"], "Ada's soup")
        self.assertEqual(preview["source_name"], "Ada")
        self.assertEqual(preview["source_note"], "https://example.com/soup")
        self.assertEqual(preview["servings"], 4)
        self.assertEqual(preview["minutes"], 40)
        self.assertNotIn("photo", preview)
        self.assertNotIn("secret.jpg", json.dumps(preview))
        self.assertNotIn("Unattributed page text", json.dumps(preview))
        by_raw = {line["raw"]: line for line in preview["lines"]}
        self.assertEqual(by_raw["200 g lentils"]["unit"], "g")
        self.assertEqual(by_raw["200 g lentils"]["quantity"], 200)
        self.assertEqual(by_raw["1 lemon"]["unit"], "each")
        self.assertEqual(by_raw["1/2 onion"]["quantity"], 0.5)
        self.assertEqual(by_raw["1/2 onion"]["unit"], "each")
        salt = by_raw["2 pinches salt"]
        self.assertEqual(salt["match_status"], "unmatched")
        self.assertIsNone(salt["quantity"])
        self.assertIsNone(salt["unit"])
        self.assertEqual([step["text"] for step in preview["steps"]], ["Simmer the lentils.", "Add the lemon."])
        self.assertEqual(preview["steps"][0]["seconds"], 1800)

    def test_plain_text_keeps_known_units_and_refuses_a_pasted_url(self):
        preview = preview_recipe(
            "text",
            "# Week soup\nServes 2\n30 minutes\n\n- 200g spinach\n- 1 tbsp olive oil\n- 2 cloves garlic\n- a handful of soft herbs\n\nWilt the spinach.\n",
        )
        self.assertEqual(preview["title"], "Week soup")
        self.assertEqual(preview["source_name"], "Pasted recipe")
        self.assertEqual(preview["source_note"], "Pasted recipe")
        self.assertEqual(preview["servings"], 2)
        self.assertEqual(preview["minutes"], 30)
        units = {line["raw"]: line for line in preview["lines"]}
        self.assertEqual(units["200g spinach"]["unit"], "g")
        self.assertEqual(units["200g spinach"]["quantity"], 200)
        self.assertEqual(units["1 tbsp olive oil"]["unit"], "tbsp")
        self.assertEqual(units["1 tbsp olive oil"]["name"], "olive oil")
        self.assertEqual(units["2 cloves garlic"]["unit"], "clove")
        herbs = units["a handful of soft herbs"]
        self.assertEqual(herbs["match_status"], "unmatched")
        self.assertIsNone(herbs["unit"])
        self.assertEqual(preview["steps"][0]["text"], "Wilt the spinach.")
        with self.assertRaises(HearthError) as caught:
            preview_recipe("jsonld", "https://example.com/recipe")
        self.assertEqual(caught.exception.code, "bad_import")

    def test_cup_stays_a_cup(self):
        preview = preview_recipe("text", "1 cup flour")
        line = preview["lines"][0]
        self.assertEqual(line["unit"], "cup")
        self.assertEqual(line["quantity"], 1)
        self.assertNotIn("g", (line["unit"],))


class MergeTests(unittest.TestCase):
    def test_import_merges_by_id_and_leaves_meals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = kitchen(root)
            planned = home.plan_meal("recipe-pasta", "2026-12-15", "dinner")
            meal_id = planned["meal_id"]
            before = home.export_document()
            meal_titles = {meal["id"]: meal["title"] for meal in home._meals()}
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 250)
            document = json.loads(json.dumps(before))
            document["meals"] = []
            for lot in document["pantry"]:
                if lot["id"] == "lot-spinach":
                    lot["quantity"] = 180
            document["recipes"].append(
                {
                    "id": "recipe-imported",
                    "title": "Imported toast",
                    "spoken": "Toast",
                    "summary": "From the export shape.",
                    "source_name": "The counter",
                    "source_note": "Merged by id.",
                    "servings": 1,
                    "minutes": 5,
                    "steps_json": json.dumps([{"text": "Toast it.", "seconds": None}]),
                    "tags": "",
                    "created_by": "user",
                    "lines": [
                        {
                            "id": "recipe-imported-l0",
                            "raw_text": "1 slice bread",
                            "quantity": 1,
                            "unit": "slice",
                            "match_status": "unmatched",
                            "optional": 0,
                            "sort_index": 0,
                        }
                    ],
                }
            )
            result = home.import_document(document)
            self.assertEqual(result["imported_lots"] >= 1, True)
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 180)
            self.assertEqual(home._meals() and meal_titles, meal_titles)
            self.assertEqual(home.conn.execute("SELECT title FROM meals WHERE id = ?", (meal_id,)).fetchone()["title"], "Spinach pasta")
            self.assertIsNotNone(home.conn.execute("SELECT 1 FROM recipes WHERE id = 'recipe-skillet'").fetchone())
            self.assertEqual(
                home.conn.execute("SELECT title FROM recipes WHERE id = 'recipe-pasta'").fetchone()["title"],
                "Spinach pasta",
            )
            imported = home.conn.execute("SELECT title, source_name FROM recipes WHERE id = 'recipe-imported'").fetchone()
            self.assertEqual(imported["title"], "Imported toast")
            self.assertEqual(imported["source_name"], "The counter")
            again = home.import_document(document)
            self.assertEqual(again["imported_recipes"], len(document["recipes"]))
            count = home.conn.execute("SELECT COUNT(*) AS n FROM recipes WHERE id = 'recipe-imported'").fetchone()["n"]
            self.assertEqual(count, 1)
            self.assertEqual(len(home._meals()), len(meal_titles))
            home.close()

    def test_preview_does_not_write_even_if_confirm_is_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            before = home.conn.execute("SELECT COUNT(*) AS n FROM recipes").fetchone()["n"]
            result = home.preview_import("text", "150 g spinach\nEat it warm.")
            self.assertFalse(result["saved"])
            self.assertEqual(home.conn.execute("SELECT COUNT(*) AS n FROM recipes").fetchone()["n"], before)
            saved = home.add_recipe(
                result["preview"]["title"],
                result["preview"]["servings"],
                result["preview"]["minutes"],
                result["preview"]["lines"],
                result["preview"]["steps"],
                source_name=result["preview"]["source_name"],
                source_note=result["preview"]["source_note"],
            )
            row = home.conn.execute(
                "SELECT source_name, source_note FROM recipes WHERE id = ?",
                (saved["recipe_id"],),
            ).fetchone()
            self.assertEqual(row["source_name"], "Pasted recipe")
            self.assertEqual(row["source_note"], "Pasted recipe")
            line = home.conn.execute(
                "SELECT ingredient_id, quantity, unit, match_status FROM recipe_ingredients WHERE recipe_id = ?",
                (saved["recipe_id"],),
            ).fetchone()
            self.assertEqual(line["ingredient_id"], "spinach")
            self.assertEqual(line["quantity"], 150)
            self.assertEqual(line["unit"], "g")
            self.assertEqual(line["match_status"], "confirmed")
            home.close()

    def test_non_object_import_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            with self.assertRaises(HearthError) as caught:
                home.import_document(["nope"])  # type: ignore[arg-type]
            self.assertEqual(caught.exception.code, "bad_json")
            home.close()


class PhotoTests(unittest.TestCase):
    def test_photo_is_resized_stripped_and_kept_out_of_web(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = kitchen(root)
            image = Image.new("RGB", (1600, 900), (20, 40, 60))
            exif = Image.Exif()
            exif[271] = "Secret Make"
            buf = io.BytesIO()
            image.save(buf, format="JPEG", exif=exif)
            original = buf.getvalue()
            self.assertIn(b"Secret Make", original)
            result = home.set_recipe_photo("recipe-skillet", original)
            url = result["photo"]
            self.assertTrue(url.startswith("/api/uploads/"))
            name = url.rsplit("/", 1)[-1]
            self.assertNotIn("/", name)
            self.assertNotIn("..", name)
            stored = (home.home / "uploads" / name).read_bytes()
            self.assertTrue(stored.startswith(b"\xff\xd8\xff"))
            self.assertNotIn(b"Secret Make", stored)
            opened = Image.open(io.BytesIO(stored))
            self.assertLessEqual(max(opened.size), 1200)
            self.assertEqual(max(opened.size), 1200)
            self.assertNotIn(271, opened.getexif())
            web = Path(__file__).resolve().parents[1] / "web"
            self.assertFalse((web / "uploads").exists())
            row = home.conn.execute("SELECT photo, photo_credit FROM recipes WHERE id = 'recipe-skillet'").fetchone()
            self.assertEqual(row["photo"], url)
            self.assertIn("Uploaded", row["photo_credit"])
            with self.assertRaises(HearthError):
                home.set_recipe_photo("recipe-skillet", b"not an image")
            with self.assertRaises(HearthError) as missing:
                home.set_recipe_photo("missing-recipe", original)
            self.assertEqual(missing.exception.code, "missing_recipe")
            home.close()

    def test_png_becomes_jpeg_and_missing_pillow_stores_nothing(self):
        from PIL import Image

        png = io.BytesIO()
        Image.new("RGBA", (10, 4), (1, 2, 3, 255)).save(png, format="PNG")
        encoded, ext = prepare(png.getvalue())
        self.assertEqual(ext, ".jpg")
        self.assertTrue(encoded.startswith(b"\xff\xd8\xff"))
        import chow_chart.photos as photos

        def unavailable():
            raise HearthError("needs_pillow", "Pillow is not installed, so the photo was not stored.")

        original = photos._pillow
        photos._pillow = unavailable
        try:
            with tempfile.TemporaryDirectory() as tmp:
                home = kitchen(Path(tmp))
                with self.assertRaises(HearthError) as caught:
                    home.set_recipe_photo("recipe-skillet", png.getvalue())
                self.assertEqual(caught.exception.code, "needs_pillow")
                self.assertEqual(list((home.home / "uploads").glob("*")) if (home.home / "uploads").exists() else [], [])
                photo = home.conn.execute("SELECT photo FROM recipes WHERE id = 'recipe-skillet'").fetchone()["photo"]
                self.assertEqual(photo, "photos/chana.jpg")
                home.close()
        finally:
            photos._pillow = original


class HttpImportTests(unittest.TestCase):
    def test_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(base + "/api/backup") as backup:
                    blob = backup.read(16)
                    disposition = backup.headers.get("Content-Disposition")
                self.assertTrue(blob.startswith(b"SQLite format 3"))
                self.assertIn("chow-chart-backup.sqlite", disposition)
                with urllib.request.urlopen(base + "/api/export") as exported:
                    document = json.load(exported)
                self.assertEqual(document["app"], "chow-chart")
                self.assertTrue(any(lot["id"] == "lot-spinach" and lot["quantity"] == 250 for lot in document["pantry"]))
                body = json.dumps(["nope"]).encode()
                request = urllib.request.Request(base + "/api/import", data=body, headers={"Content-Type": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request)
                self.assertEqual(caught.exception.code, 400)
                payload = json.loads(caught.exception.read().decode())
                self.assertEqual(set(payload["error"]), {"code", "message"})
                self.assertEqual(payload["error"]["code"], "bad_json")
                preview_body = json.dumps({"source": "text", "body": "2 pinches salt\nTaste it.", "confirm": True}).encode()
                preview_request = urllib.request.Request(
                    base + "/api/recipes/import",
                    data=preview_body,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(preview_request) as preview:
                    parsed = json.load(preview)
                self.assertFalse(parsed["saved"])
                self.assertEqual(parsed["preview"]["lines"][0]["match_status"], "unmatched")
                with urllib.request.urlopen(base + "/api/state") as state:
                    titles = [item["title"] for item in json.load(state)["recipes"]]
                self.assertNotIn("Pasted recipe", titles)
                from PIL import Image

                image = io.BytesIO()
                Image.new("RGB", (8, 8), "blue").save(image, format="JPEG")
                photo_request = urllib.request.Request(
                    base + "/api/recipes/recipe-skillet/photo",
                    data=image.getvalue(),
                    headers={"Content-Type": "image/jpeg"},
                )
                with urllib.request.urlopen(photo_request) as response:
                    stored = json.load(response)
                url = stored["photo"]
                with urllib.request.urlopen(base + url) as fetched:
                    served = fetched.read()
                self.assertTrue(served.startswith(b"\xff\xd8\xff"))
                bad = urllib.request.Request(base + "/api/uploads/..%2F..%2Fetc")
                with self.assertRaises(urllib.error.HTTPError) as blocked:
                    urllib.request.urlopen(bad)
                self.assertIn(blocked.exception.code, {400, 404})
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
