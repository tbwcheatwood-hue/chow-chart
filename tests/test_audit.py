"""Regression coverage for the audit fixes: data, security, UX, PWA and scale."""

import http.server
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import importer as importer_module  # noqa: E402
from chow_chart import seed as seed_module  # noqa: E402
from chow_chart.bulk_import import import_path, load_records  # noqa: E402
from chow_chart.db import _backup_database, connect, pre_migration_backups, rollback_database  # noqa: E402
from chow_chart.importer import _fetch, preview_recipe  # noqa: E402
from chow_chart.photos import MAX_PHOTO_PIXELS, prepare  # noqa: E402
from chow_chart.server import make_server  # noqa: E402
from chow_chart.service import Hearth, HearthError  # noqa: E402
from chow_chart.units import ConversionError, convert  # noqa: E402
from chow_chart.validate_catalog import validate_paths, validate_sample  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
MON = "2026-12-14"
TUE = "2026-12-15"
WEEK = "2026-12-13"


def kitchen(root: Path) -> Hearth:
    home = Hearth(root / "profile")
    home.set_week(WEEK)
    return home


def http_call(port, path, body=None, headers=None, method=None):
    if body is None:
        data = None
    elif isinstance(body, (bytes, bytearray)):
        data = bytes(body)
    elif isinstance(body, str):
        data = body.encode("utf-8")
    else:
        data = json.dumps(body).encode("utf-8")
    hdrs = dict(headers or {})
    if body is not None and not isinstance(body, (bytes, bytearray)) and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=hdrs,
        method=method or ("POST" if body is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class RunningServer:
    def __init__(self, home: Path, pin: str | None = None):
        self.server = make_server(home, "127.0.0.1", 0)
        if pin is not None:
            self.server.RequestHandlerClass.pin = pin
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class DatabaseTests(unittest.TestCase):
    def test_pragmas_indexes_and_legacy_migration_keep_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy = root / "legacy.db"
            raw = sqlite3.connect(legacy)
            raw.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            raw.execute("INSERT INTO meta (key, value) VALUES ('initialized', 'kept')")
            raw.execute("PRAGMA user_version = 0")
            raw.commit()
            raw.close()
            home = Hearth(root, seed_demo=False)
            home.conn.close()
            # Replace with the legacy file and reconnect through the migration path.
            legacy.replace(root / "chow-chart.db")
            for suffix in ("-wal", "-shm"):
                Path(f"{root / 'chow-chart.db'}{suffix}").unlink(missing_ok=True)
            conn = sqlite3.connect(root / "chow-chart.db")
            conn.close()
            from chow_chart.db import connect

            conn = connect(root / "chow-chart.db")
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 3)
                self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'initialized'").fetchone()[0], "kept")
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertGreater(conn.execute("PRAGMA busy_timeout").fetchone()[0], 0)
                names = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
                }
                for expected in (
                    "recipe_ingredients_recipe",
                    "recipe_ingredients_ingredient",
                    "lots_ingredient_active",
                    "meals_day_slot",
                    "portions_source",
                    "shop_items_origin_aisle",
                    "aliases_ingredient",
                ):
                    self.assertIn(expected, names)
            finally:
                conn.close()
            self.assertTrue(list(root.glob("legacy.db.pre-migrate-0*")) or list(root.glob("chow-chart.db.pre-migrate-0*")))

    def test_restore_replaces_profile_without_stale_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = kitchen(root)
            source.plan_meal("recipe-pasta", TUE, "dinner")
            backup = source.backup_to(root / "backup.sqlite").read_bytes()
            target = kitchen(root / "target")
            target.add_manual("ghost item", "Other")
            self.assertIn("ghost item", [i["label"] for a in target.state()["shop"]["aisles"] for i in a["items"]])
            target.restore_bytes(backup)
            target.set_week(WEEK)
            labels = [i["label"] for a in target.state()["shop"]["aisles"] for i in a["items"]]
            self.assertNotIn("ghost item", labels)
            self.assertFalse((target.home / "chow-chart.restore").exists())
            self.assertEqual(target.ingredient_quantity("spinach", "g"), 250)
            source.close()
            target.close()

    def test_fts_adversarial_queries_and_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            for query in ("", '""', '"chicken*"', "'a\"b'", "OR AND NOT", "cafe's", "🍕", "NEAR", "-", ":", "   "):
                result = home.search_recipes(q=query)
                self.assertIn("total", result)
            self.assertGreaterEqual(home.search_recipes(q="spinach")["total"], 1)
            home.conn.execute(
                """INSERT INTO recipes (
                    id, title, spoken, summary, source_name, source_note, servings, minutes,
                    steps_json, tags, created_by, created_at
                ) VALUES ('rx', 'Unique Zanzibar stew', 'z', 's', 's', 'n', 1, 5, '[]', '', 'user', 't')"""
            )
            home.conn.commit()
            self.assertEqual(home.search_recipes(q="Zanzibar")["total"], 1)
            home.conn.execute("UPDATE recipes SET title = 'Unique Quokka stew' WHERE id = 'rx'")
            home.conn.commit()
            self.assertEqual(home.search_recipes(q="Zanzibar")["total"], 0)
            self.assertEqual(home.search_recipes(q="Quokka")["total"], 1)
            home.conn.execute("DELETE FROM recipes WHERE id = 'rx'")
            home.conn.commit()
            self.assertEqual(home.search_recipes(q="Quokka")["total"], 0)
            home.close()

    def test_search_performance_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            start = time.perf_counter()
            result = home.search_recipes(q="spinach")
            search_ms = (time.perf_counter() - start) * 1000
            self.assertGreaterEqual(result["total"], 1)
            start = time.perf_counter()
            home.state()
            plan_ms = (time.perf_counter() - start) * 1000
            self.assertLess(search_ms, 50)
            self.assertLess(plan_ms, 250)
            home.close()


class ValidationTests(unittest.TestCase):
    def test_service_rejects_bad_types_and_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            bad_calls = [
                lambda: home.update_lot("lot-spinach", certainty="bogus"),
                lambda: home.update_lot("lot-spinach", quantity=-5),
                lambda: home.plan_meal("recipe-skillet", "not-a-day"),
                lambda: home.plan_meal("recipe-skillet", MON, "bogus"),
                lambda: home.plan_meal("recipe-skillet", MON, "dinner", servings=0),
                lambda: home.plan_meal("recipe-skillet", MON, "dinner", leftover_servings=99),
                lambda: home.assign_portion("missing", MON, "bogus"),
                lambda: home.add_lot(certainty="bogus", name="x", quantity=1, unit="g", location="fridge"),
                lambda: home.add_lot(certainty="known", name="x", quantity=-1, unit="g", location="fridge"),
                lambda: home.add_lot(certainty="known", name="x", quantity=1, unit="bogus", location="fridge"),
                lambda: home.receive(quantity=0, unit="g", idempotency_key="k1", ingredient_id="spinach"),
                lambda: home.receive(quantity=1, unit="g", idempotency_key="k2", ingredient_id="nope"),
                lambda: home.receive(quantity=1, unit="g", idempotency_key="", ingredient_id="spinach"),
                lambda: home.set_package_note("nope", "x"),
                lambda: home.add_manual("x", amount="abc"),
                lambda: home.check_shop("lot-spinach", "yes"),
                lambda: home.set_week("2026-99-99"),
                lambda: home.set_exclusion("nope", True),
            ]
            for call in bad_calls:
                with self.assertRaises(HearthError):
                    call()
            # Valid fraction quick-add still works.
            home.quick_add("milk 1 1/2 cup fridge")
            lot = home.conn.execute("SELECT quantity, unit FROM lots WHERE ingredient_id IN (SELECT id FROM ingredients WHERE name = 'milk')").fetchone()
            self.assertEqual((lot["quantity"], lot["unit"]), (1.5, "cup"))
            home.close()

    def test_cook_is_idempotent_and_validates_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            planned = home.plan_meal("recipe-skillet", MON, "dinner")
            meal_id = planned["meal_id"]
            preview = home.preview_cook(meal_id)
            with self.assertRaises(HearthError) as caught:
                home.cook(meal_id, preview["lines"], leftover_servings=99)
            self.assertEqual(caught.exception.code, "bad_leftover")
            home.cook(meal_id, preview["lines"], leftover_servings=1)
            with self.assertRaises(HearthError) as again:
                home.cook(meal_id, preview["lines"])
            self.assertEqual(again.exception.code, "already_cooked")
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            home.close()

    def test_units_and_importer_hardening(self):
        with self.assertRaises(ConversionError):
            convert(1, "bogus", "bogus")
        self.assertEqual(preview_recipe("text", "1/0 cup flour")["lines"][0]["match_status"], "unmatched")
        for url in (
            "file:///etc/passwd",
            "ftp://example.com/recipe",
            "http://localhost/",
            "http://127.0.0.1:8766/",
            "http://[::1]/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/",
            "http://192.168.1.10/",
        ):
            with self.assertRaises(HearthError) as caught:
                _fetch(url)
            self.assertEqual(caught.exception.code, "bad_import")
        html = """
        <script type="application/ld+json">
        [{"@type": ["Recipe", "NewsArticle"], "name": "Salt &amp; pepper",
          "recipeIngredient": ["1 cup water"],
          "recipeInstructions": [{"@type": "HowToSection", "text": "Sauce",
            "itemListElement": [{"@type": "HowToStep", "text": "Boil &amp; stir."}]}]}]
        </script>
        """
        preview = preview_recipe("jsonld", html)
        self.assertEqual(preview["title"], "Salt & pepper")
        self.assertEqual(preview["steps"][0]["text"], "Boil & stir.")

    def test_photo_pixel_cap(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (20, 20), "red").save(buf, format="JPEG")
        original = MAX_PHOTO_PIXELS
        import chow_chart.photos as photos

        photos.MAX_PHOTO_PIXELS = 100
        try:
            with self.assertRaises(HearthError) as caught:
                prepare(buf.getvalue())
            self.assertEqual(caught.exception.code, "bad_photo")
        finally:
            photos.MAX_PHOTO_PIXELS = original


class SearchContractTests(unittest.TestCase):
    def test_multiple_diets_and_pantry_match_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            home.add_recipe(
                "Unicorn stew",
                1,
                10,
                [{"name": "unicorn tears", "raw": "100 g unicorn tears", "quantity": 100, "unit": "g"}],
            )
            home.conn.execute(
                "UPDATE recipes SET meal_type='dinner', dietary_tags='[\"vegetarian\",\"gluten-free\"]' WHERE id='recipe-skillet'"
            )
            home.conn.execute(
                "UPDATE recipes SET meal_type='dinner', dietary_tags='[\"vegetarian\"]' WHERE id='recipe-pasta'"
            )
            home.conn.commit()
            expected_ids = {
                row[0]
                for row in home.conn.execute(
                    "SELECT id FROM recipes WHERE LOWER(dietary_tags) LIKE '%vegetarian%' "
                    "AND LOWER(dietary_tags) LIKE '%gluten-free%' "
                    "AND (is_archived IS NULL OR is_archived = 0)"
                )
            }
            diet_ids: list[str] = []
            diet_total = None
            page = 1
            while True:
                diet = home.search_recipes(diet=["vegetarian", "gluten-free"], limit=100, page=page)
                diet_total = diet["total"]
                diet_ids.extend(item["id"] for item in diet["items"])
                if page >= diet["pages"]:
                    break
                page += 1
            self.assertIn("recipe-skillet", diet_ids)
            self.assertNotIn("recipe-pasta", diet_ids)
            self.assertEqual(set(diet_ids), expected_ids)
            self.assertEqual(diet_total, len(expected_ids))
            pantry = home.search_recipes(pantry_match="1", limit=100)
            titles = [item["title"] for item in pantry["items"]]
            self.assertNotIn("Unicorn stew", titles)
            self.assertTrue(all(not item["pantry"]["missing"] for item in pantry["items"]))
            self.assertEqual(pantry["total"], len(pantry["items"]))
            # Catalog columns travel on the detail view.
            detail = home.recipe_view("recipe-skillet")
            self.assertIn("dietary_tags", detail)
            self.assertEqual(detail["cuisine"], None)
            home.close()

    def test_default_library_order_is_mixed_and_paginates_stably(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            first = home.search_recipes(limit=40)
            again = home.search_recipes(limit=40)
            self.assertEqual([item["id"] for item in first["items"]], [item["id"] for item in again["items"]])
            cuisines = {item["cuisine"] for item in first["items"] if item["cuisine"]}
            meals = {item["meal_type"] for item in first["items"] if item["meal_type"]}
            self.assertGreaterEqual(len(cuisines), 8)
            self.assertGreaterEqual(len(meals), 4)
            second = home.search_recipes(limit=40, page=2)
            self.assertTrue(set(item["id"] for item in first["items"]).isdisjoint(item["id"] for item in second["items"]))
            home.close()


class CatalogAndBulkTests(unittest.TestCase):
    def _catalog_recipe(self, slug="catalog-toast"):
        return {
            "slug": slug,
            "title": "Catalog toast",
            "description": "A catalog recipe for tests.",
            "cuisine": "Test",
            "meal_type": "breakfast",
            "main_protein": "egg",
            "difficulty": "easy",
            "cost_tier": "low",
            "season": "all",
            "prep_minutes": 2,
            "cook_minutes": 3,
            "servings": 1,
            "equipment": ["stovetop"],
            "dietary_tags": ["vegetarian"],
            "photo": "photos/chana.jpg",
            "steps": ["Step one.", "Step two.", "Step three.", "Step four."],
            "ingredients": [
                {"name": "catalog bread", "quantity": 2, "unit": "slice", "aisle": "bakery"}
            ],
        }

    def test_catalog_validation_catches_duplicates_and_bad_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            good = self._catalog_recipe()
            path = folder / "good.json"
            path.write_text(json.dumps([good]), encoding="utf-8")
            self.assertEqual(validate_paths([path]), [])
            duplicate = folder / "duplicate.json"
            duplicate.write_text(json.dumps([self._catalog_recipe(), self._catalog_recipe()]), encoding="utf-8")
            errors = validate_paths([duplicate])
            self.assertTrue(any("duplicate slug" in error for error in errors))
            missing_photo = self._catalog_recipe("catalog-missing")
            missing_photo["title"] = "Missing photo"
            missing_photo["photo"] = "photos/not-there.jpg"
            bad = folder / "bad-photo.json"
            bad.write_text(json.dumps([missing_photo]), encoding="utf-8")
            self.assertTrue(any("photo file is missing" in error for error in validate_paths([bad])))
            traversal = self._catalog_recipe("catalog-traversal")
            traversal["title"] = "Traversal photo"
            traversal["photo"] = "../chow_chart/db.py"
            escape = folder / "traversal.json"
            escape.write_text(json.dumps([traversal]), encoding="utf-8")
            self.assertTrue(any("photo must stay inside" in error for error in validate_paths([escape])))

    def test_catalog_sync_never_overwrites_user_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = root / "catalog"
            catalog.mkdir()
            recipe = self._catalog_recipe()
            path = catalog / "shard.json"
            path.write_text(json.dumps([recipe]), encoding="utf-8")
            original = seed_module.catalog_directory
            seed_module.catalog_directory = lambda: catalog
            try:
                home = kitchen(root)
                row = home.conn.execute("SELECT id, title, source_type FROM recipes WHERE slug = 'catalog-toast'").fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["source_type"], "catalog")
                home.import_document(
                    {
                        "recipes": [
                            {
                                "id": row["id"],
                                "title": "My edited toast",
                                "servings": 1,
                                "minutes": 5,
                                "lines": [],
                            }
                        ],
                        "pantry": [],
                    }
                )
                edited = home.conn.execute("SELECT title, source_type FROM recipes WHERE id = ?", (row["id"],)).fetchone()
                self.assertEqual(edited["title"], "My edited toast")
                self.assertEqual(edited["source_type"], "user")
                changed = dict(recipe, title="Catalog changed the title")
                path.write_text(json.dumps([changed]), encoding="utf-8")
                seed_module.sync_catalog(home.conn)
                home.conn.commit()
                after = home.conn.execute("SELECT title FROM recipes WHERE id = ?", (row["id"],)).fetchone()
                self.assertEqual(after["title"], "My edited toast")
                home.close()
            finally:
                seed_module.catalog_directory = original

    def test_catalog_sync_prunes_removed_catalog_rows_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = root / "catalog"
            catalog.mkdir()
            keep = self._catalog_recipe("catalog-keep")
            gone = self._catalog_recipe("catalog-gone")
            gone["title"] = "Catalog gone"
            path = catalog / "shard.json"
            path.write_text(json.dumps([keep, gone]), encoding="utf-8")
            original = seed_module.catalog_directory
            seed_module.catalog_directory = lambda: catalog
            try:
                home = kitchen(root)
                self.assertEqual(
                    home.conn.execute("SELECT COUNT(*) FROM recipes WHERE source_type = 'catalog'").fetchone()[0],
                    2,
                )
                path.write_text(json.dumps([keep]), encoding="utf-8")
                seed_module.sync_catalog(home.conn)
                home.conn.commit()
                remaining = {
                    row[0] for row in home.conn.execute("SELECT slug FROM recipes WHERE source_type = 'catalog'")
                }
                self.assertEqual(remaining, {"catalog-keep"})
                self.assertIsNotNone(
                    home.conn.execute("SELECT 1 FROM recipes WHERE id = 'recipe-skillet'").fetchone()
                )
                home.close()
            finally:
                seed_module.catalog_directory = original

    def test_bulk_import_deduplicates_indexes_and_reads_nested_jsonld(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "bulk.json"
            records = [
                {
                    "title": "Audit bulk soup",
                    "ingredients": ["1 onion", "2 cups water"],
                    "steps": ["Chop.", "Simmer."],
                    "servings": 2,
                    "minutes": 25,
                },
                {
                    "title": "Audit bulk soup",
                    "ingredients": ["1 onion", "2 cups water"],
                    "steps": ["Chop.", "Simmer."],
                    "servings": 2,
                    "minutes": 25,
                },
            ]
            source.write_text(json.dumps(records), encoding="utf-8")
            imported, skipped, errors = import_path(source, root / "profile")
            self.assertEqual(errors, [])
            self.assertEqual((imported, skipped), (1, 1))
            again = import_path(source, root / "profile")
            self.assertEqual((again[0], again[1]), (0, 2))
            nested = root / "nested.json"
            nested.write_text(
                json.dumps(
                    {
                        "mainEntity": {
                            "@graph": [
                                {
                                    "@type": "Recipe",
                                    "name": "Audit nested toast",
                                    "recipeIngredient": ["2 slices bread"],
                                    "recipeInstructions": [{"@type": "HowToStep", "text": "Toast it."}],
                                }
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            loaded, errors = load_records(nested)
            self.assertEqual(errors, [])
            self.assertEqual(loaded[0]["title"], "Audit nested toast")
            home = Hearth(root / "profile")
            self.assertGreaterEqual(home.search_recipes(q="Audit bulk soup")["total"], 1)
            self.assertGreaterEqual(home.search_recipes(q="nested toast")["total"], 0)
            home.close()


class HttpSecurityTests(unittest.TestCase):
    def test_static_assets_traversal_and_full_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with RunningServer(root / "profile") as running:
                port = running.port
                status, headers, page = http_call(port, "/")
                self.assertEqual(status, 200)
                self.assertIn("C.H.O.W. Chart", page.decode("utf-8"))
                assets = ["/styles.css", "/manifest.json", "/favicon.svg", "/sw.js"]
                assets += [f"/js/{path.name}" for path in sorted((WEB / "js").glob("*.js"))]
                assets += [f"/fonts/{path.name}" for path in sorted((WEB / "fonts").glob("*.woff2"))]
                assets += [f"/icons/{path.name}" for path in sorted((WEB / "icons").glob("*"))]
                for asset in assets:
                    status, headers, _body = http_call(port, asset)
                    self.assertEqual(status, 200, asset)
                status, headers, _body = http_call(port, "/sw.js")
                self.assertEqual(headers.get("Cache-Control"), "no-cache")
                status, headers, _body = http_call(port, "/styles.css")
                self.assertIn("max-age=86400", headers.get("Cache-Control", ""))
                for attack in ("/%2e%2e/chow_chart/db.py", "/photos/../../etc/passwd", "/..%2f..%2fetc/passwd"):
                    status, _headers, _body = http_call(port, attack)
                    self.assertIn(status, {400, 403, 404}, attack)
                status, _headers, body = http_call(port, "/styles.css", method="PUT")
                self.assertEqual(status, 405)
                self.assertEqual(json.loads(body)["error"]["code"], "bad_method")

                bad_payloads = [
                    ("/api/plan", {}),
                    ("/api/plan", {"recipe_id": "recipe-skillet", "day": "bad"}),
                    ("/api/plan", {"recipe_id": "recipe-skillet", "day": MON, "slot": "bogus"}),
                    ("/api/pantry/lots", {"name": "x", "quantity": 1, "unit": "g", "location": "fridge", "certainty": "bogus"}),
                    ("/api/pantry/lots/lot-spinach", {"quantity": -1}),
                    ("/api/shop/receive", {"quantity": 0, "unit": "g", "idempotency_key": "k", "ingredient_id": "spinach"}),
                    ("/api/recipes", {"title": ""}),
                    ("/api/recipes", {"title": "Bad lines", "lines": [1]}),
                ]
                for path, payload in bad_payloads:
                    status, _headers, body = http_call(port, path, payload)
                    self.assertEqual(status, 400, f"{path} {payload}")
                    parsed = json.loads(body)
                    self.assertIn("code", parsed["error"])
                status, _headers, body = http_call(port, "/api/exclusions", {"ingredient_id": "nope"})
                self.assertIn(status, {400, 404})
                self.assertIn("code", json.loads(body)["error"])
                status, _headers, body = http_call(port, "/api/recipes/recipe-skillet?servings=abc")
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["code"], "bad_query")
                status, _headers, body = http_call(port, "/api/recipes/recipe-skillet?servings=4")
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(body)["scaled"]["lines"])

                # Search and paginate.
                status, _headers, body = http_call(port, "/api/recipes?q=spinach&limit=2&page=1")
                found = json.loads(body)
                self.assertEqual(status, 200)
                self.assertLessEqual(len(found["items"]), 2)
                self.assertGreaterEqual(found["total"], 1)

                # Plan, cook and deduct.
                status, _headers, body = http_call(port, "/api/plan", {"recipe_id": "recipe-skillet", "day": MON, "slot": "dinner"})
                self.assertEqual(status, 200)
                state = json.loads(body)["state"]
                meal_id = next(
                    meal["id"]
                    for day in state["week"]["days"]
                    for meal in day["meals"]
                    if meal["day"] == MON
                )
                status, _headers, body = http_call(port, "/api/cook/preview", {"meal_id": meal_id})
                self.assertEqual(status, 200)
                preview = json.loads(body)
                cook_payload = {"meal_id": meal_id, "lines": preview["lines"], "idempotency_key": "audit-cook-1"}
                status, _headers, body = http_call(port, "/api/cook", cook_payload)
                self.assertEqual(status, 200)
                cooked_state = json.loads(body)["state"]
                spinach = next(
                    lot
                    for lot in cooked_state["pantry"]["fridge"]
                    if lot["ingredient_id"] == "spinach"
                )
                self.assertEqual(spinach["quantity"], 100)
                status, _headers, body = http_call(port, "/api/cook", cook_payload)
                self.assertEqual(status, 200)
                replayed = json.loads(body)["state"]
                spinach = next(
                    lot
                    for lot in replayed["pantry"]["fridge"]
                    if lot["ingredient_id"] == "spinach"
                )
                self.assertEqual(spinach["quantity"], 100)

                # Export and backup.
                status, _headers, body = http_call(port, "/api/export")
                self.assertEqual(status, 200)
                self.assertIn("recipes", json.loads(body))
                status, _headers, backup = http_call(port, "/api/backup")
                self.assertEqual(status, 200)
                self.assertTrue(backup.startswith(b"SQLite format 3"))

                # Valid photo upload and disguised non-image rejection.
                from PIL import Image

                image = io.BytesIO()
                Image.new("RGB", (16, 16), "blue").save(image, format="JPEG")
                status, _headers, body = http_call(
                    port,
                    "/api/recipes/recipe-skillet/photo",
                    image.getvalue(),
                    {"Content-Type": "image/jpeg"},
                )
                self.assertEqual(status, 200)
                photo_url = json.loads(body)["photo"]
                status, _headers, served = http_call(port, photo_url)
                self.assertEqual(status, 200)
                self.assertTrue(served.startswith(b"\xff\xd8\xff"))
                status, _headers, body = http_call(
                    port,
                    "/api/recipes/recipe-skillet/photo",
                    b"this is not an image",
                    {"Content-Type": "image/jpeg"},
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["error"]["code"], "bad_photo")

            with RunningServer(root / "restored") as second:
                status, _headers, _body = http_call(
                    second.port,
                    "/api/restore",
                    backup,
                    {"Content-Type": "application/octet-stream"},
                )
                self.assertEqual(status, 400)
                status, _headers, body = http_call(
                    second.port,
                    "/api/restore",
                    backup,
                    {"Content-Type": "application/octet-stream", "X-CHOW-Restore": "replace"},
                )
                self.assertEqual(status, 200)
                restored = json.loads(body)["state"]
                titles = [meal["title"] for day in restored["week"]["days"] for meal in day["meals"]]
                self.assertIn("Lemon chickpea skillet", titles)

    def test_pin_auth_sessions_cookie_flags_and_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            with RunningServer(Path(tmp) / "profile", pin="2468") as running:
                port = running.port
                for path in ("/api/state", "/api/export", "/api/backup"):
                    status, _headers, _body = http_call(port, path)
                    self.assertEqual(status, 401, path)
                status, _headers, _body = http_call(port, "/api/shop", {"label": "x"})
                self.assertEqual(status, 401)
                status, _headers, _body = http_call(port, "/api/auth", {"pin": "0000"})
                self.assertEqual(status, 401)
                status, headers, _body = http_call(port, "/api/auth", {"pin": "2468"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"]
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Lax", cookie)
                pair = cookie.split(";", 1)[0]
                self.assertNotIn("chow_pin=2468", pair)
                self.assertTrue(pair.startswith("chow_pin="))
                status, _headers, _body = http_call(port, "/api/state", headers={"Cookie": "chow_pin=2468"})
                self.assertEqual(status, 401)
                status, _headers, _body = http_call(port, "/api/state", headers={"Cookie": pair})
                self.assertEqual(status, 200)
                status, _headers, _body = http_call(port, "/api/shop", {"label": "paired item"}, headers={"Cookie": pair})
                self.assertEqual(status, 200)
                status, _headers, _body = http_call(port, "/api/export", headers={"Cookie": pair})
                self.assertEqual(status, 200)

            with RunningServer(Path(tmp) / "limited", pin="2468") as limited:
                for _ in range(5):
                    status, _headers, _body = http_call(limited.port, "/api/auth", {"pin": "0000"})
                    self.assertEqual(status, 401)
                status, headers, body = http_call(limited.port, "/api/auth", {"pin": "2468"})
                self.assertEqual(status, 429)
                self.assertEqual(json.loads(body)["error"]["code"], "rate_limited")
                self.assertIn("Retry-After", headers)


class PwaAssetTests(unittest.TestCase):
    def test_manifest_sw_shell_and_photo_references_resolve(self):
        manifest = json.loads((WEB / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertTrue(manifest["theme_color"])
        self.assertTrue(manifest["background_color"])
        for icon in manifest["icons"]:
            self.assertTrue((WEB / icon["src"]).is_file(), icon["src"])
        sw = (WEB / "sw.js").read_text(encoding="utf-8")
        shell_block = sw.split("const SHELL = [", 1)[1].split("];", 1)[0]
        shell = set(re.findall(r'"([^"]+)"', shell_block))
        for url in shell:
            if url == "/":
                target = WEB / "index.html"
            else:
                target = WEB / url.lstrip("/")
            self.assertTrue(target.is_file(), url)
        for path in (WEB / "js").glob("*.js"):
            self.assertIn(f"/js/{path.name}", shell)
        self.assertIn("/js/recipe_art.js", shell)
        self.assertNotIn("chow-chart-shell-v1", sw)
        recipes = json.loads((ROOT / "chow_chart" / "data" / "recipes.json").read_text(encoding="utf-8"))["recipes"]
        for recipe in recipes:
            photo = recipe.get("photo")
            if photo:
                self.assertTrue((WEB / photo).is_file(), photo)
        atmosphere = json.loads((ROOT / "chow_chart" / "data" / "atmosphere.json").read_text(encoding="utf-8"))
        self.assertTrue((WEB / atmosphere["photo"]).is_file())


class FollowUpBackendTests(unittest.TestCase):
    def test_cook_idempotency_key_replays_without_double_deduction(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            planned = home.plan_meal("recipe-skillet", MON, "dinner")
            other = home.plan_meal("recipe-pasta", TUE, "dinner")
            preview = home.preview_cook(planned["meal_id"])
            first = home.cook(planned["meal_id"], preview["lines"], idempotency_key="offline-1")
            second = home.cook(planned["meal_id"], preview["lines"], idempotency_key="offline-1")
            self.assertEqual(first["event_id"], second["event_id"])
            self.assertTrue(second.get("replayed"))
            self.assertEqual(home.ingredient_quantity("spinach", "g"), 100)
            with self.assertRaises(HearthError) as again:
                home.cook(planned["meal_id"], preview["lines"])
            self.assertEqual(again.exception.code, "already_cooked")
            other_preview = home.preview_cook(other["meal_id"])
            with self.assertRaises(HearthError) as conflict:
                home.cook(other["meal_id"], other_preview["lines"], idempotency_key="offline-1")
            self.assertEqual(conflict.exception.code, "conflict")
            with self.assertRaises(HearthError) as bad:
                home.cook(other["meal_id"], other_preview["lines"], idempotency_key="")
            self.assertEqual(bad.exception.code, "bad_key")
            home.close()

    def test_fetch_pins_checked_ip_and_blocks_private_redirect(self):
        seen = []
        hosts = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                hosts.append(self.headers.get("Host"))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://localhost/secret")
                    self.end_headers()
                    return
                body = b"<html>recipe ok</html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        original_gai = socket.getaddrinfo
        original_connect = socket.create_connection

        def fake_gai(host, port, *args, **kwargs):
            if host == "rebind.test":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
            return original_gai(host, port, *args, **kwargs)

        def fake_connect(address, timeout=object(), *args, **kwargs):
            seen.append(address)
            return original_connect(("127.0.0.1", server.server_address[1]), timeout)

        socket.getaddrinfo = fake_gai
        socket.create_connection = fake_connect
        try:
            self.assertIn("recipe ok", _fetch("http://rebind.test/recipe"))
            self.assertEqual(seen[0][0], "93.184.216.34")
            self.assertEqual(hosts[0], "rebind.test")
            with self.assertRaises(HearthError) as blocked:
                _fetch("http://rebind.test/redirect")
            self.assertEqual(blocked.exception.code, "bad_import")
            self.assertEqual([address[0] for address in seen], ["93.184.216.34", "93.184.216.34"])
            self.assertEqual(hosts, ["rebind.test", "rebind.test"])
        finally:
            socket.getaddrinfo = original_gai
            socket.create_connection = original_connect
            server.shutdown()
            server.server_close()

    def test_sample_dataset_passes_validator(self):
        self.assertEqual(validate_sample(), [])

    def test_bulk_import_streams_chunks_with_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jsonl = root / "many.jsonl"
            with jsonl.open("w", encoding="utf-8") as stream:
                for number in range(450):
                    stream.write(
                        json.dumps(
                            {
                                "title": f"Stream soup {number}",
                                "ingredients": ["1 onion"],
                                "steps": ["Cook it."],
                                "servings": 2,
                                "minutes": 15,
                            }
                        )
                        + "\n"
                    )
                stream.write("{not json\n")
            calls = []
            imported, skipped, errors = import_path(
                jsonl, root / "jsonl-home", progress=lambda i, s, e: calls.append((i, s))
            )
            self.assertEqual(imported, 450)
            self.assertEqual(skipped, 0)
            self.assertEqual(len(errors), 1)
            self.assertGreaterEqual(len(calls), 3)
            self.assertEqual(calls[-1][0], 450)

            # A single-line JSON document is still read as a document, not as one JSONL row.
            doc = root / "single.json"
            doc.write_text(
                json.dumps({"recipes": [{"title": "Single line doc", "ingredients": ["1 onion"], "steps": ["Cook."]}]}),
                encoding="utf-8",
            )
            imported, skipped, errors = import_path(doc, root / "doc-home")
            self.assertEqual((imported, skipped, errors), (1, 0, []))

            array = root / "stream.json"
            array.write_text(
                "[" + ",".join(
                    json.dumps(
                        {
                            "title": f"Array soup {number}",
                            "ingredients": ["1 onion"],
                            "steps": ["Cook it."],
                            "servings": 2,
                            "minutes": 15,
                        }
                    )
                    for number in range(230)
                ) + "]",
                encoding="utf-8",
            )
            array_calls = []
            imported, skipped, errors = import_path(
                array, root / "array-home", progress=lambda i, s, e: array_calls.append((i, s))
            )
            self.assertEqual((imported, skipped, errors), (230, 0, []))
            self.assertEqual([call[0] for call in array_calls], [200, 230])

            csv_path = root / "many.csv"
            lines = ["title,ingredients"] + [f"CSV soup {n},1 onion" for n in range(205)]
            csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            csv_calls = []
            imported, skipped, errors = import_path(
                csv_path, root / "csv-home", progress=lambda i, s, e: csv_calls.append(i)
            )
            self.assertEqual((imported, skipped, errors), (205, 0, []))
            self.assertEqual(csv_calls, [200, 205])

    def test_migration_backup_retention_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "chow-chart.db"
            raw = sqlite3.connect(path)
            raw.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            raw.execute("INSERT INTO meta (key, value) VALUES ('initialized', 'v-1')")
            raw.commit()
            raw.close()
            for number in range(8):
                raw = sqlite3.connect(path)
                raw.execute("UPDATE meta SET value = ? WHERE key = 'initialized'", (f"v{number}",))
                raw.commit()
                raw.close()
                _backup_database(path, 1)
            backups = pre_migration_backups(path)
            self.assertEqual(len(backups), 5)
            self.assertEqual(backups[-1].name, "chow-chart.db.pre-migrate-1-8")

            # The live file changed after the last backup. Roll back to that snapshot.
            raw = sqlite3.connect(path)
            raw.execute("UPDATE meta SET value = 'changed' WHERE key = 'initialized'")
            raw.commit()
            raw.close()
            chosen = rollback_database(path)
            self.assertEqual(chosen.name, backups[-1].name)
            restored = sqlite3.connect(path)
            value = restored.execute("SELECT value FROM meta WHERE key = 'initialized'").fetchone()[0]
            restored.close()
            self.assertEqual(value, "v7")
            junk = root / "not-a-backup.sqlite"
            junk.write_bytes(b"not sqlite")
            with self.assertRaises(ValueError):
                rollback_database(path, junk)

    def test_install_pip_mode_keeps_console_script_and_adds_menu_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            binary = home / ".local" / "bin" / "chow-chart"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\necho pip-installed\n", encoding="utf-8")
            binary.chmod(0o755)
            env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
            result = subprocess.run(
                ["sh", str(ROOT / "packaging" / "install-linux.sh"), "--pip"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("echo pip-installed", binary.read_text(encoding="utf-8"))
            desktop = home / ".local" / "share" / "applications" / "chow-chart.desktop"
            self.assertTrue(desktop.is_file())
            self.assertTrue((home / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "chow-chart.svg").is_file())
            service = (ROOT / "packaging" / "chow-chart.service").read_text(encoding="utf-8")
            self.assertIn("CHOW_HOME", service)
            self.assertIn("CHOW_PORT", service)
            self.assertNotIn(str(home), service)


class ScaleTests(unittest.TestCase):
    def test_large_catalog_search_and_weekly_plan_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = kitchen(Path(tmp))
            conn = home.conn
            now = "2026-01-01T00:00:00"
            for number in range(1200):
                recipe_id = f"bulk-{number:04d}"
                conn.execute(
                    """INSERT INTO recipes (
                        id, title, spoken, summary, source_name, source_note, servings, minutes,
                        steps_json, tags, created_by, created_at, slug, source_type, description, total_minutes
                    ) VALUES (?, ?, ?, ?, 's', 'n', 2, 20, '[]', 'dinner', 'imported', ?, ?, 'imported', ?, 20)""",
                    (
                        recipe_id,
                        f"Bulk dinner {number}",
                        f"Bulk {number}",
                        "A bulk test recipe with spinach and beans.",
                        now,
                        recipe_id,
                        "A bulk test recipe with spinach and beans.",
                    ),
                )
                conn.execute(
                    """INSERT INTO recipe_ingredients (
                        id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                    ) VALUES (?, ?, 'spinach', '200 g spinach', 200, 'g', 'confirmed', 0, 0)""",
                    (f"{recipe_id}-l0", recipe_id),
                )
            conn.commit()
            from chow_chart.db import rebuild_recipe_fts

            rebuild_recipe_fts(conn)
            conn.commit()
            start = time.perf_counter()
            result = home.search_recipes(q="spinach", limit=1000)
            search_ms = (time.perf_counter() - start) * 1000
            self.assertEqual(len(result["items"]), 100)
            self.assertGreaterEqual(result["total"], 1200)
            start = time.perf_counter()
            state = home.state()
            plan_ms = (time.perf_counter() - start) * 1000
            self.assertIn("today", state)
            self.assertLess(search_ms, 50, f"search took {search_ms:.1f}ms")
            self.assertLess(plan_ms, 250, f"weekly plan took {plan_ms:.1f}ms")
            home.close()


if __name__ == "__main__":
    unittest.main()
