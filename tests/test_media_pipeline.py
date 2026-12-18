"""Tests for the resumable recipe media pipeline (mocked network, real Pillow)."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import media_pipeline as mp  # noqa: E402
from chow_chart.db import connect  # noqa: E402
from chow_chart.services.common import HearthError  # noqa: E402

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None


def make_image(width=900, height=700, color=(180, 90, 60), fmt="JPEG") -> bytes:
    buf = io.BytesIO()
    image = Image.new("RGB", (width, height), color)
    # Put EXIF-like metadata and a GPS IFD marker when saving JPEG.
    exif = image.getexif()
    exif[0x010F] = "CameraMake"
    exif[0x0110] = "CameraModel"
    image.save(buf, format=fmt, exif=exif.tobytes())
    return buf.getvalue()


class FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    """Routes requests by URL substring and records calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, request, timeout):
        url = request.full_url
        self.calls.append((url, timeout))
        for needle, handler in self.routes.items():
            if needle in url:
                result = handler(request) if callable(handler) else handler
                if isinstance(result, Exception):
                    raise result
                if isinstance(result, (dict, list)):
                    return FakeResponse(json.dumps(result).encode("utf-8"))
                if isinstance(result, str):
                    return FakeResponse(result.encode("utf-8"))
                return FakeResponse(result)
        raise OSError(f"unmocked url {url}")


def make_db(tmp: Path, recipes: list[dict]) -> Path:
    db_path = tmp / "chow-chart.db"
    conn = connect(db_path)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(recipes)")}
    for recipe in recipes:
        base = {
            "id": recipe["id"],
            "title": recipe.get("title", recipe["id"]),
            "spoken": recipe.get("title", recipe["id"]),
            "summary": "Test recipe.",
            "source_name": "Test",
            "source_note": "Test",
            "servings": 2,
            "minutes": 20,
            "steps_json": json.dumps(["Cook it."]),
            "created_by": "original",
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        if "cuisine" in cols:
            base["cuisine"] = recipe.get("cuisine", "Test")
        if "main_protein" in cols:
            base["main_protein"] = recipe.get("main_protein", "beans")
        if "equipment" in cols:
            base["equipment"] = json.dumps(recipe.get("equipment", ["stovetop"]))
        if "slug" in cols:
            base["slug"] = recipe.get("slug", recipe["id"])
        if "source_type" in cols:
            base["source_type"] = "catalog"
        if "photo" in cols:
            base["photo"] = recipe.get("photo")
        if recipe.get("add_media_columns"):
            for name, decl in (
                ("photo_source", "TEXT"),
                ("photo_attribution", "TEXT"),
                ("photo_license", "TEXT"),
                ("photo_updated_at", "TEXT"),
            ):
                if name not in cols:
                    conn.execute(f"ALTER TABLE recipes ADD COLUMN {name} {decl}")
                    cols.add(name)
        names = [c for c in base if c in cols]
        conn.execute(
            f"INSERT INTO recipes ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            [base[c] for c in names],
        )
    conn.commit()
    return db_path, conn


@unittest.skipIf(Image is None, "Pillow is not installed")
class ImageProcessingTests(unittest.TestCase):
    def test_exif_is_stripped_and_sizes_are_exact(self):
        raw = make_image(1400, 1000)
        self.assertIn(b"CameraMake", raw)
        full, thumb = mp.process_image(raw)
        self.assertTrue(full.startswith(b"RIFF") and full[8:12] == b"WEBP")
        self.assertTrue(thumb.startswith(b"RIFF"))
        for blob, expected in ((full, (1200, 900)), (thumb, (600, 450))):
            with Image.open(io.BytesIO(blob)) as image:
                self.assertEqual(image.size, expected)
                self.assertNotIn("exif", image.info)
                self.assertEqual(len(image.getexif()), 0)
        self.assertNotIn(b"CameraMake", full)
        self.assertNotIn(b"CameraMake", thumb)

    def test_center_crop_produces_four_three(self):
        raw = make_image(2000, 800)  # wider than 4:3
        full, _thumb = mp.process_image(raw)
        with Image.open(io.BytesIO(full)) as image:
            self.assertEqual(image.size, (1200, 900))
        raw = make_image(800, 1400)  # taller than 4:3
        full, _thumb = mp.process_image(raw)
        with Image.open(io.BytesIO(full)) as image:
            self.assertEqual(image.size, (1200, 900))

    def test_bad_bytes_raise_clean_error(self):
        with self.assertRaises(HearthError):
            mp.process_image(b"not an image")


@unittest.skipIf(Image is None, "Pillow is not installed")
class ComfyTests(unittest.TestCase):
    def test_checkpoint_discovery_uses_object_info(self):
        opener = FakeOpener(
            {
                "/object_info/CheckpointLoaderSimple": {
                    "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["dreamshaper.safetensors", "sdxl.safetensors"]]}}}
                }
            }
        )
        names = mp.discover_checkpoints("http://127.0.0.1:8188", opener=opener)
        self.assertEqual(names, ["dreamshaper.safetensors", "sdxl.safetensors"])

    def test_generate_submits_polls_and_downloads(self):
        image_bytes = make_image(1000, 800)
        state = {"history_calls": 0}

        def history(_request):
            state["history_calls"] += 1
            if state["history_calls"] == 1:
                return {"pid-42": {"outputs": {}}}
            return {"pid-42": {"outputs": {"7": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}}}}

        def prompt(request):
            body = json.loads(request.data.decode("utf-8"))
            graph = body["prompt"]
            self.assertEqual(graph["1"]["inputs"]["ckpt_name"], "picked.safetensors")
            self.assertIn("Editorial food photography", graph["2"]["inputs"]["text"])
            self.assertIn("watermark", graph["3"]["inputs"]["text"])
            return {"prompt_id": "pid-42"}

        opener = FakeOpener(
            {
                "/object_info/CheckpointLoaderSimple": {
                    "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["picked.safetensors"]]}}}
                },
                "/prompt": prompt,
                "/history/pid-42": history,
                "/view": image_bytes,
            }
        )
        sleeps = []
        recipe = {
            "id": "r1",
            "title": "Smoky Bean Skillet",
            "cuisine": "Tex-Mex",
            "main_protein": "beans",
            "ingredients": ["black beans", "corn", "chipotle"],
            "equipment": ["stovetop"],
        }
        data, attribution = mp.generate_comfyui_image(recipe, opener=opener, sleep=sleeps.append, poll_interval=0.01, poll_timeout=1)
        self.assertEqual(data, image_bytes)
        self.assertEqual(attribution["provider"], "comfyui")
        self.assertEqual(attribution["checkpoint"], "picked.safetensors")
        self.assertEqual(state["history_calls"], 2)
        self.assertTrue(any("/view?" in url for url, _timeout in opener.calls))

    def test_explicit_checkpoint_skips_discovery(self):
        image_bytes = make_image(900, 700)

        def prompt(request):
            body = json.loads(request.data.decode("utf-8"))
            self.assertEqual(body["prompt"]["1"]["inputs"]["ckpt_name"], "manual.ckpt")
            return {"prompt_id": "p"}

        opener = FakeOpener(
            {
                "/prompt": prompt,
                "/history/p": {"p": {"outputs": {"7": {"images": [{"filename": "o.png"}]}}}},
                "/view": image_bytes,
            }
        )
        data, attribution = mp.generate_comfyui_image({"id": "x", "title": "Soup"}, checkpoint="manual.ckpt", opener=opener, sleep=lambda _: None, poll_timeout=1)
        self.assertEqual(data, image_bytes)
        self.assertFalse(any("object_info" in url for url, _ in opener.calls))

    def test_health_check_offline(self):
        def boom(_request, _timeout):
            raise OSError("connection refused")

        self.assertFalse(mp.comfyui_healthy("http://127.0.0.1:8188", opener=boom))


@unittest.skipIf(Image is None, "Pillow is not installed")
class OpenProviderTests(unittest.TestCase):
    def test_wikimedia_success_records_attribution(self):
        image_bytes = make_image(1000, 800)
        payload = {
            "query": {
                "pages": {
                    "1": {
                        "title": "File:Chana masala bowl.jpg",
                        "imageinfo": [
                            {
                                "mime": "image/jpeg",
                                "thumburl": "https://upload.wikimedia.org/thumb.jpg",
                                "url": "https://upload.wikimedia.org/full.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Chana",
                                "extmetadata": {
                                    "Artist": {"value": "<a href='#'>Simon Law</a>"},
                                    "LicenseShortName": {"value": "CC BY-SA 2.0"},
                                    "DescriptionUrl": {"value": "https://commons.wikimedia.org/wiki/File:Chana"},
                                },
                            }
                        ],
                    }
                }
            }
        }
        opener = FakeOpener(
            {
                "commons.wikimedia.org/w/api.php": payload,
                "upload.wikimedia.org/thumb.jpg": image_bytes,
            }
        )
        data, attribution = mp.fetch_open_image({"id": "r1", "title": "Chana Masala"}, opener=opener, sleep=lambda _: None)
        self.assertEqual(data, image_bytes)
        self.assertEqual(attribution["provider"], "wikimedia")
        self.assertEqual(attribution["author"], "Simon Law")
        self.assertEqual(attribution["license"], "CC BY-SA 2.0")
        self.assertIn("commons.wikimedia.org", attribution["source_url"])

    def test_rejects_small_or_non_image_and_falls_through_to_mealdb(self):
        tiny = make_image(300, 200)
        good = make_image(1000, 800)
        wikimedia = {
            "query": {
                "pages": {
                    "1": {
                        "title": "File:Logo of something.svg",
                        "imageinfo": [{"mime": "image/svg+xml", "url": "https://upload.wikimedia.org/bad.svg"}],
                    },
                    "2": {
                        "title": "File:tiny.jpg",
                        "imageinfo": [{"mime": "image/jpeg", "url": "https://upload.wikimedia.org/tiny.jpg"}],
                    },
                }
            }
        }
        openverse = {"results": [{"title": "random", "url": "https://images.example/small.jpg", "creator": "x", "license": "by"}]}
        mealdb = {"meals": [{"strMeal": "Chana Masala", "strMealThumb": "https://www.themealdb.com/img.jpg", "strSource": ""}]}
        opener = FakeOpener(
            {
                "commons.wikimedia.org/w/api.php": wikimedia,
                "api.openverse.org": openverse,
                "themealdb.com/api": mealdb,
                "upload.wikimedia.org/tiny.jpg": tiny,
                "images.example/small.jpg": b"\x89PNG\r\n\x1a\nnotreally",
                "themealdb.com/img.jpg": good,
            }
        )
        sleeps = []
        data, attribution = mp.fetch_open_image({"id": "r1", "title": "Chana Masala"}, opener=opener, sleep=sleeps.append, rate_delay=0.1)
        self.assertEqual(data, good)
        self.assertEqual(attribution["provider"], "mealdb")
        self.assertEqual(len(sleeps), 2)  # polite delay between the three sources

    def test_all_sources_offline_raises_clean_error(self):
        def boom(_request, _timeout):
            raise OSError("offline")

        with self.assertRaises(HearthError) as ctx:
            mp.fetch_open_image({"id": "r1", "title": "Anything"}, opener=boom, sleep=lambda _: None)
        self.assertEqual(ctx.exception.code, "media_no_image")


@unittest.skipIf(Image is None, "Pillow is not installed")
class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.db_path, self.conn = make_db(
            self.home,
            [
                {"id": "r1", "title": "Bean Skillet", "slug": "bean-skillet", "add_media_columns": True},
                {"id": "r2", "title": "Tofu Bowl", "slug": "tofu-bowl"},
                {"id": "r3", "title": "Bundled", "slug": "bundled", "photo": "photos/chana.jpg"},
            ],
        )

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _open_routes(self):
        return {
            "commons.wikimedia.org/w/api.php": {
                "query": {
                    "pages": {
                        "1": {
                            "title": "File:Food.jpg",
                            "imageinfo": [
                                {
                                    "mime": "image/jpeg",
                                    "thumburl": "https://upload.wikimedia.org/food.jpg",
                                    "extmetadata": {
                                        "Artist": {"value": "Chef"},
                                        "LicenseShortName": {"value": "CC0"},
                                    },
                                }
                            ],
                        }
                    }
                }
            },
            "upload.wikimedia.org/food.jpg": make_image(1000, 800),
        }

    def test_missing_recipes_skip_bundled_photos(self):
        engine = mp.MediaEngine(self.home)
        missing = [r["id"] for r in engine.missing_recipes()]
        self.assertEqual(missing, ["r1", "r2"])

    def test_dry_run_does_not_touch_files_or_network(self):
        engine = mp.MediaEngine(self.home)
        result = engine.backfill(provider="auto", dry_run=True)
        self.assertEqual(result["status"]["total"], 2)
        self.assertEqual([r["id"] for r in result["recipes"]], ["r1", "r2"])
        self.assertFalse((self.home / "media" / "recipes").exists())

    def test_auto_falls_back_to_open_and_writes_files_and_db(self):
        engine = mp.MediaEngine(self.home)
        engine.opener = FakeOpener(self._open_routes())
        engine.health_timeout = 0.01
        engine.sleep = lambda _: None
        engine.rate_delay = 0

        def health_boom(request, timeout):
            if "system_stats" in request.full_url:
                raise OSError("offline")
            return FakeOpener(self._open_routes())(request, timeout)

        engine.opener = FakeOpener(self._open_routes())
        # Make health check fail while open-license routes work.
        routes = self._open_routes()

        def opener(request, timeout):
            if "system_stats" in request.full_url:
                raise OSError("offline")
            return FakeOpener(routes)(request, timeout)

        engine.opener = opener
        engine.start_backfill(provider="auto")
        self.assertTrue(engine.wait(10))
        status = engine.status()
        self.assertEqual(status["provider"], "open")
        self.assertEqual(status["completed"], 2)
        self.assertEqual(status["failed"], 0)
        self.assertFalse(status["running"])
        media = self.home / "media" / "recipes"
        self.assertTrue((media / "bean-skillet-full.webp").is_file())
        self.assertTrue((media / "bean-skillet-thumb.webp").is_file())
        self.assertFalse((media / "bundled-full.webp").exists())
        row = self.conn.execute("SELECT photo, photo_source, photo_license, photo_attribution FROM recipes WHERE id = 'r1'").fetchone()
        self.assertEqual(row["photo"], "/media/recipes/bean-skillet-full.webp")
        self.assertEqual(row["photo_source"], "open")
        self.assertEqual(row["photo_license"], "CC0")
        self.assertIn("Chef", row["photo_attribution"])
        row2 = self.conn.execute("SELECT photo, photo_credit FROM recipes WHERE id = 'r2'").fetchone()
        self.assertEqual(row2["photo"], "/media/recipes/tofu-bowl-full.webp")
        self.assertIn("Chef", row2["photo_credit"])

    def test_resume_skips_completed_recipes(self):
        engine = mp.MediaEngine(self.home)
        routes = self._open_routes()
        engine.opener = FakeOpener(routes)
        engine.sleep = lambda _: None
        engine.rate_delay = 0
        engine.backfill(provider="open", limit=1)
        self.assertEqual(engine.status()["completed"], 1)
        self.assertTrue((self.home / "media" / "recipes" / "bean-skillet-full.webp").is_file())
        # Second run: r1 is complete in DB + progress, only r2 is left.
        calls_before = len(engine.opener.calls)
        engine.backfill(provider="open")
        self.assertEqual(engine.status()["total"], 1)
        self.assertEqual(engine.status()["completed"], 1)
        self.assertTrue((self.home / "media" / "recipes" / "tofu-bowl-full.webp").is_file())
        self.assertGreater(len(engine.opener.calls), calls_before)
        # Third run: nothing missing.
        engine.backfill(provider="open")
        self.assertEqual(engine.status()["total"], 0)

    def test_cancel_stops_batch(self):
        engine = mp.MediaEngine(self.home)
        routes = self._open_routes()
        engine.sleep = lambda _: None
        engine.rate_delay = 0

        def opener(request, timeout):
            if "commons.wikimedia.org" in request.full_url:
                engine.cancel()
                raise OSError("cancelled")
            return FakeOpener(routes)(request, timeout)

        engine.opener = opener
        result = engine.backfill(provider="open")
        self.assertTrue(result["status"]["cancel_requested"])
        self.assertEqual(result["status"]["completed"], 0)
        self.assertEqual(result["status"]["failed"], 1)
        self.assertFalse((self.home / "media" / "recipes" / "bean-skillet-full.webp").exists())
        self.assertFalse((self.home / "media" / "recipes" / "tofu-bowl-full.webp").exists())

    def test_process_recipe_and_attribution_export(self):
        engine = mp.MediaEngine(self.home)
        engine.opener = FakeOpener(self._open_routes())
        engine.sleep = lambda _: None
        engine.rate_delay = 0
        result = engine.process_recipe("r1", provider="open")
        self.assertEqual(result["photo"], "/media/recipes/bean-skillet-full.webp")
        self.assertEqual(result["provider"], "open")
        dest = self.home / "assets.md"
        engine.export_attribution(dest)
        text = dest.read_text(encoding="utf-8")
        self.assertIn("Bean Skillet", text)
        self.assertIn("CC0", text)
        self.assertIn("Chef", text)

    def test_both_offline_never_crashes(self):
        engine = mp.MediaEngine(self.home)

        def offline(_request, _timeout):
            raise OSError("offline")

        engine.opener = offline
        engine.sleep = lambda _: None
        result = engine.backfill(provider="auto")
        self.assertEqual(result["status"]["failed"], 2)
        self.assertEqual(result["status"]["completed"], 0)
        self.assertEqual(result["status"]["provider"], "open")

    def test_missing_recipe_raises(self):
        engine = mp.MediaEngine(self.home)
        with self.assertRaises(HearthError) as ctx:
            engine.process_recipe("nope", provider="open")
        self.assertEqual(ctx.exception.code, "missing_recipe")


@unittest.skipIf(Image is None, "Pillow is not installed")
class MediaHardeningTests(unittest.TestCase):
    def test_atomic_write_leaves_no_temp_and_preserves_old_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "demo-full.webp"
            mp._atomic_write_bytes(target, b"first")
            self.assertEqual(target.read_bytes(), b"first")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["demo-full.webp"])

            original_replace = mp.os.replace

            def fail_replace(_src, _dst):
                raise OSError("disk full")

            mp.os.replace = fail_replace
            try:
                with self.assertRaises(OSError):
                    mp._atomic_write_bytes(target, b"second")
            finally:
                mp.os.replace = original_replace
            self.assertEqual(target.read_bytes(), b"first")
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["demo-full.webp"])

    def test_atomic_pair_writes_both_without_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "media"
            mp._atomic_write_pair(media, [("a-full.webp", b"full"), ("a-thumb.webp", b"thumb")])
            self.assertEqual((media / "a-full.webp").read_bytes(), b"full")
            self.assertEqual((media / "a-thumb.webp").read_bytes(), b"thumb")
            self.assertEqual(sorted(p.name for p in media.iterdir()), ["a-full.webp", "a-thumb.webp"])

    def test_corrupt_or_zero_byte_existing_photo_is_regenerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db_path, conn = make_db(
                home,
                [{"id": "r1", "title": "Bean Skillet", "slug": "bean-skillet", "photo": "/media/recipes/bean-skillet-full.webp"}],
            )
            media = home / "media" / "recipes"
            media.mkdir(parents=True)
            (media / "bean-skillet-full.webp").write_bytes(b"")
            engine = mp.MediaEngine(home)
            self.assertEqual([r["id"] for r in engine.missing_recipes()], ["r1"])
            (media / "bean-skillet-full.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBPgarbage")
            mp._verified_cache.clear()
            self.assertEqual([r["id"] for r in engine.missing_recipes()], ["r1"])
            routes = {
                "commons.wikimedia.org/w/api.php": {
                    "query": {"pages": {"1": {"title": "File:Food.jpg", "imageinfo": [{
                        "mime": "image/jpeg", "thumburl": "https://upload.wikimedia.org/food.jpg",
                        "extmetadata": {"Artist": {"value": "Chef"}, "LicenseShortName": {"value": "CC0"}},
                    }]}}}
                },
                "upload.wikimedia.org/food.jpg": make_image(1000, 800),
            }
            engine.opener = FakeOpener(routes)
            engine.sleep = lambda _: None
            engine.rate_delay = 0
            result = engine.backfill(provider="open")
            self.assertEqual(result["status"]["completed"], 1)
            self.assertTrue(mp._valid_image_file(media / "bean-skillet-full.webp"))
            self.assertTrue(mp._valid_image_file(media / "bean-skillet-thumb.webp"))
            self.assertEqual(sorted(p.name for p in media.iterdir() if p.name.endswith(".tmp")), [])
            conn.close()

    def test_cancel_mid_batch_stops_before_next_recipe_and_leaves_no_corrupt_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            _db_path, conn = make_db(
                home,
                [
                    {"id": "r1", "title": "Bean Skillet", "slug": "bean-skillet"},
                    {"id": "r2", "title": "Tofu Bowl", "slug": "tofu-bowl"},
                ],
            )
            engine = mp.MediaEngine(home)
            engine.opener = FakeOpener({
                "commons.wikimedia.org/w/api.php": {
                    "query": {"pages": {"1": {"title": "File:Food.jpg", "imageinfo": [{
                        "mime": "image/jpeg", "thumburl": "https://upload.wikimedia.org/food.jpg",
                        "extmetadata": {"Artist": {"value": "Chef"}, "LicenseShortName": {"value": "CC0"}},
                    }]}}}
                },
                "upload.wikimedia.org/food.jpg": make_image(1000, 800),
            })
            engine.sleep = lambda _: None
            engine.rate_delay = 0
            original_write = engine._write_recipe

            def write_and_cancel(*args, **kwargs):
                result = original_write(*args, **kwargs)
                engine.cancel()
                return result

            engine._write_recipe = write_and_cancel
            result = engine.backfill(provider="open")
            self.assertEqual(result["status"]["completed"], 1)
            self.assertEqual(result["status"]["failed"], 0)
            self.assertTrue(result["status"]["cancel_requested"])
            media = home / "media" / "recipes"
            self.assertTrue((media / "bean-skillet-full.webp").is_file())
            self.assertFalse((media / "tofu-bowl-full.webp").exists())
            self.assertFalse((media / "tofu-bowl-thumb.webp").exists())
            self.assertFalse(any(p.name.endswith(".tmp") for p in media.iterdir()))
            self.assertTrue(mp._valid_image_file(media / "bean-skillet-full.webp"))
            conn.close()

    def test_comfyui_history_error_fails_fast(self):
        opener = FakeOpener({
            "/prompt": {"prompt_id": "p1"},
            "/history/p1": {"p1": {"status": {"status_str": "error", "messages": [["execution_error", "OOM"]]}, "outputs": {}}},
        })
        with self.assertRaises(HearthError) as ctx:
            mp.generate_comfyui_image({"id": "r1", "title": "Soup"}, checkpoint="m.ckpt", opener=opener, sleep=lambda _: None, poll_timeout=5)
        self.assertEqual(ctx.exception.code, "media_failed")

    def test_comfyui_prompt_error_is_reported(self):
        opener = FakeOpener({"/prompt": {"error": {"message": "invalid checkpoint"}}})
        with self.assertRaises(HearthError) as ctx:
            mp.generate_comfyui_image({"id": "r1", "title": "Soup"}, checkpoint="m.ckpt", opener=opener, sleep=lambda _: None, poll_timeout=5)
        self.assertEqual(ctx.exception.code, "media_failed")

    def test_comfyui_history_timeout_raises_clean_error(self):
        opener = FakeOpener({
            "/prompt": {"prompt_id": "p2"},
            "/history/p2": {},
        })
        with self.assertRaises(HearthError) as ctx:
            mp.generate_comfyui_image({"id": "r2", "title": "Soup"}, checkpoint="m.ckpt", opener=opener, sleep=lambda _: None, poll_interval=0.001, poll_timeout=0.02)
        self.assertEqual(ctx.exception.code, "media_timeout")

    def test_comfyui_cancel_event_interrupts_polling(self):
        import threading as _threading

        stop = _threading.Event()

        def history(_request):
            stop.set()
            return {}

        opener = FakeOpener({"/prompt": {"prompt_id": "p3"}, "/history/p3": history})
        with self.assertRaises(mp._Cancelled):
            mp.generate_comfyui_image({"id": "r3", "title": "Soup"}, checkpoint="m.ckpt", opener=opener, sleep=lambda _: None, poll_timeout=5, cancel_event=stop)

    def test_http_get_rejects_oversized_and_error_responses(self):
        class BigResponse:
            status = 200
            headers = {}

            def read(self, size=-1):
                if size is None or size < 0:
                    return b"x" * 100
                return b"x" * size

        with self.assertRaises(HearthError) as ctx:
            mp.http_get("http://example.invalid/big", opener=lambda _r, _t: BigResponse(), max_bytes=1024)
        self.assertEqual(ctx.exception.code, "media_too_large")

        class ErrorResponse(FakeResponse):
            status = 500

        with self.assertRaises(HearthError) as ctx:
            mp.http_get("http://example.invalid/err", opener=lambda _r, _t: ErrorResponse(b"oops"))
        self.assertEqual(ctx.exception.code, "media_http")

        class DeclaredBig:
            status = 200
            headers = {"Content-Length": "999999999"}

            def read(self, size=-1):
                return b""

        with self.assertRaises(HearthError) as ctx:
            mp.http_get("http://example.invalid/big", opener=lambda _r, _t: DeclaredBig(), max_bytes=1024)
        self.assertEqual(ctx.exception.code, "media_too_large")

    def test_open_fetcher_rejects_html_svg_and_tiny_candidates(self):
        good = make_image(1000, 800)
        wikimedia = {
            "query": {"pages": {
                "1": {"title": "File:One.jpg", "imageinfo": [{"mime": "image/jpeg", "url": "https://upload.wikimedia.org/page.html"}]},
                "2": {"title": "File:Two.jpg", "imageinfo": [{"mime": "image/jpeg", "url": "https://upload.wikimedia.org/icon.svg"}]},
                "3": {"title": "File:Three.jpg", "imageinfo": [{"mime": "image/jpeg", "url": "https://upload.wikimedia.org/tiny.jpg"}]},
            }}
        }
        mealdb = {"meals": [{"strMeal": "Chana Masala", "strMealThumb": "https://www.themealdb.com/good.jpg", "strSource": ""}]}
        opener = FakeOpener({
            "commons.wikimedia.org/w/api.php": wikimedia,
            "api.openverse.org": {"results": []},
            "themealdb.com/api": mealdb,
            "upload.wikimedia.org/page.html": b"<html>not an image</html>",
            "upload.wikimedia.org/icon.svg": b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            "upload.wikimedia.org/tiny.jpg": make_image(300, 200),
            "themealdb.com/good.jpg": good,
        })
        data, attribution = mp.fetch_open_image({"id": "r1", "title": "Chana Masala"}, opener=opener, sleep=lambda _: None, rate_delay=0)
        self.assertEqual(data, good)
        self.assertEqual(attribution["provider"], "mealdb")

    def test_open_fetcher_retries_transient_download_error(self):
        good = make_image(1000, 800)
        state = {"downloads": 0}

        def wikimedia(_request):
            return {
                "query": {"pages": {"1": {"title": "File:Food.jpg", "imageinfo": [{
                    "mime": "image/jpeg", "url": "https://upload.wikimedia.org/flaky.jpg",
                    "extmetadata": {"Artist": {"value": "Chef"}, "LicenseShortName": {"value": "CC0"}},
                }]}}}
            }

        def download(_request):
            state["downloads"] += 1
            if state["downloads"] == 1:
                raise OSError("temporary reset")
            return good

        opener = FakeOpener({
            "commons.wikimedia.org/w/api.php": wikimedia,
            "upload.wikimedia.org/flaky.jpg": download,
        })
        sleeps = []
        data, _attr = mp.fetch_open_image({"id": "r1", "title": "Food"}, opener=opener, sleep=sleeps.append, rate_delay=0.2)
        self.assertEqual(data, good)
        self.assertEqual(state["downloads"], 2)
        self.assertGreaterEqual(len(sleeps), 1)

    def test_process_image_handles_modes_and_exif_rotation(self):
        source = Image.new("RGB", (800, 400), (0, 0, 0))
        left = Image.new("RGB", (400, 400), (220, 20, 20))
        source.paste(left, (0, 0))
        right = Image.new("RGB", (400, 400), (20, 20, 220))
        source.paste(right, (400, 0))
        exif = source.getexif()
        exif[0x0112] = 6  # rotate 90 CW
        exif[0x010F] = "RotateMake"
        buf = io.BytesIO()
        source.save(buf, format="JPEG", exif=exif.tobytes())
        full, thumb = mp.process_image(buf.getvalue())
        for blob in (full, thumb):
            with Image.open(io.BytesIO(blob)) as image:
                self.assertEqual(image.size, (1200, 900) if blob is full else (600, 450))
                self.assertEqual(len(image.getexif()), 0)
        with Image.open(io.BytesIO(full)) as image:
            rgb = image.convert("RGB")
            top = rgb.getpixel((600, 20))
            bottom = rgb.getpixel((600, 880))
            self.assertGreater(top[0], top[2])
            self.assertGreater(bottom[2], bottom[0])
        self.assertNotIn(b"RotateMake", full)

        for mode, color in (("P", 1), ("RGBA", (120, 90, 60, 200)), ("LA", (120, 200)), ("CMYK", (0, 50, 100, 0))):
            img = Image.new("RGB", (900, 700), (180, 90, 60)).convert(mode)
            blob = io.BytesIO()
            img.save(blob, format="PNG" if mode != "CMYK" else "JPEG")
            full, thumb = mp.process_image(blob.getvalue())
            self.assertTrue(mp._candidate_valid(full))
            with Image.open(io.BytesIO(full)) as out:
                self.assertEqual(out.size, (1200, 900))
                self.assertEqual(out.mode, "RGB")

    def test_broken_decoder_is_rejected(self):
        broken = b"\x89PNG\r\n\x1a\n" + b"garbage" * 20
        self.assertFalse(mp._candidate_valid(broken))
        with self.assertRaises(HearthError):
            mp.process_image(broken)


class CliTests(unittest.TestCase):
    def test_help_and_dry_run(self):
        import subprocess

        root = Path(__file__).resolve().parents[1]
        help_run = subprocess.run(
            [sys.executable, "-m", "chow_chart.media_pipeline", "--help"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(help_run.returncode, 0)
        self.assertIn("--comfy-url", help_run.stdout)
        self.assertIn("--export-attribution", help_run.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            make_db(home, [{"id": "r1", "title": "Bean Skillet"}])
            dry = subprocess.run(
                [sys.executable, "-m", "chow_chart.media_pipeline", "--home", str(home), "--dry-run"],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(dry.returncode, 0)
            self.assertIn("Would process", dry.stdout)
            self.assertIn("r1", dry.stdout)


if __name__ == "__main__":
    unittest.main()
