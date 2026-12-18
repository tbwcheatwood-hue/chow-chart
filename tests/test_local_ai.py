import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chow_chart.local_ai import (  # noqa: E402
    ai_status,
    cleanup_recipe_text,
    extract_json,
    normalize_generated_recipe,
    remix_from_pantry,
    suggest_substitutions,
    validate_local_url,
)
from chow_chart.services.common import HearthError  # noqa: E402
from chow_chart.units import KNOWN_UNITS  # noqa: E402


class FakeTransport:
    """Records calls and returns canned responses. Handler raises to mimic a dead server."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, method, url, body, headers, timeout):
        payload = json.loads(body.decode("utf-8")) if body else None
        self.calls.append({"method": method, "url": url, "payload": payload, "timeout": timeout})
        result = self.handler(method, url, payload, timeout)
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
            return result
        return 200, json.dumps(result).encode("utf-8")


def _content(request):
    return request["payload"]["messages"][-1]["content"] if request["payload"] else ""


def lmstudio_handler(chat_content):
    def handle(method, url, payload, timeout):
        if method == "GET" and url.endswith("/v1/models"):
            return {"data": [{"id": "qwen2.5-7b"}]}
        if method == "POST" and url.endswith("/v1/chat/completions"):
            return {"choices": [{"message": {"role": "assistant", "content": chat_content}}]}
        return 404, b"not found"

    return handle


def ollama_handler(chat_content):
    def handle(method, url, payload, timeout):
        if method == "GET" and url.endswith("/api/tags"):
            return {"models": [{"name": "llama3.2:latest"}]}
        if method == "POST" and url.endswith("/api/chat"):
            return {"message": {"role": "assistant", "content": chat_content}}
        return 404, b"not found"

    return handle


class UrlValidationTests(unittest.TestCase):
    def test_accepts_loopback_private_and_local_hosts(self):
        for url in (
            "http://localhost:11434",
            "http://127.0.0.1:1234/v1",
            "http://[::1]:11434",
            "http://192.168.1.50:11434",
            "http://10.0.0.5:1234/v1",
            "http://172.20.0.2:11434",
            "http://kitchen-box.local:1234/v1",
        ):
            self.assertEqual(validate_local_url(url), url)

    def test_rejects_public_and_non_http_addresses(self):
        for url in (
            "http://example.com/v1",
            "https://8.8.8.8/v1",
            "ftp://127.0.0.1:11434",
            "http://user:pass@127.0.0.1:11434",
            "http://0.0.0.0:11434",
            "not a url",
            "",
            None,
        ):
            with self.assertRaises(HearthError):
                validate_local_url(url)

    def test_status_with_public_url_is_unavailable_not_a_crash(self):
        status = ai_status("http://example.com/v1")
        self.assertFalse(status["available"])
        self.assertTrue(status["error"])


class JsonRecoveryTests(unittest.TestCase):
    def test_fenced_json(self):
        text = 'Here you go:\n```json\n{"title": "Soup", "lines": []}\n```\nEnjoy.'
        self.assertEqual(extract_json(text)["title"], "Soup")

    def test_prose_wrapped_object(self):
        text = 'Sure thing! {"a": 1} Hope that helps.'
        self.assertEqual(extract_json(text), {"a": 1})

    def test_trailing_comma(self):
        self.assertEqual(extract_json('{"a": 1, "b": [1, 2,],}'), {"a": 1, "b": [1, 2]})

    def test_single_quoted_fallback(self):
        self.assertEqual(extract_json("{'a': 1, 'b': 'two'}"), {"a": 1, "b": "two"})

    def test_top_level_list(self):
        self.assertEqual(extract_json("notes [1, 2, 3]"), [1, 2, 3])

    def test_unrecoverable_raises_bad_ai(self):
        for text in ("", "no json here", "{broken", 123):
            with self.assertRaises(HearthError) as ctx:
                extract_json(text)
            self.assertEqual(ctx.exception.code, "bad_ai")


class StatusAndTransportTests(unittest.TestCase):
    def test_lmstudio_status_and_short_timeout(self):
        transport = FakeTransport(lmstudio_handler("{}"))
        status = ai_status("http://127.0.0.1:1234/v1", transport=transport)
        self.assertTrue(status["available"])
        self.assertEqual(status["backend"], "openai")
        self.assertEqual(status["model"], "qwen2.5-7b")
        self.assertEqual(status["models"], ["qwen2.5-7b"])
        self.assertTrue(transport.calls)
        self.assertLessEqual(transport.calls[0]["timeout"], 1.5)
        self.assertEqual(transport.calls[0]["method"], "GET")

    def test_ollama_status(self):
        transport = FakeTransport(ollama_handler("{}"))
        status = ai_status("http://127.0.0.1:11434", transport=transport)
        self.assertTrue(status["available"])
        self.assertEqual(status["backend"], "ollama")
        self.assertEqual(status["model"], "llama3.2:latest")
        self.assertTrue(transport.calls[0]["url"].endswith("/api/tags"))

    def test_auto_tries_both_backends_when_port_unknown(self):
        def handler(method, url, payload, timeout):
            if url.endswith("/api/tags"):
                return 503, b"down"
            if url.endswith("/v1/models"):
                return {"data": [{"id": "mistral"}]}
            return 404, b"no"

        transport = FakeTransport(handler)
        status = ai_status("http://127.0.0.1:8080", transport=transport)
        self.assertTrue(status["available"])
        self.assertEqual(status["backend"], "openai")
        self.assertEqual(status["model"], "mistral")

    def test_offline_never_raises(self):
        def dead(method, url, payload, timeout):
            raise OSError("connection refused")

        transport = FakeTransport(dead)
        status = ai_status("http://127.0.0.1:1234/v1", transport=transport)
        self.assertFalse(status["available"])
        self.assertIn("did not answer", status["error"])

        cleaned = cleanup_recipe_text("title\n2 eggs", url="http://127.0.0.1:1234/v1", transport=transport)
        self.assertEqual(cleaned, {"available": False, "recipe": None, "error": cleaned["error"]})

        remix = remix_from_pantry(None, ["eggs"], url="http://127.0.0.1:1234/v1", transport=transport)
        self.assertFalse(remix["available"])
        self.assertIsNone(remix["recipe"])

        swaps = suggest_substitutions(
            {"title": "Toast", "lines": ["2 eggs"]},
            "butter",
            url="http://127.0.0.1:1234/v1",
            transport=transport,
        )
        self.assertFalse(swaps["available"])
        self.assertEqual(swaps["substitutions"], [])

    def test_http_error_is_unavailable(self):
        transport = FakeTransport(lambda m, u, p, t: (500, b"boom"))
        status = ai_status("http://127.0.0.1:1234/v1", transport=transport)
        self.assertFalse(status["available"])
        self.assertIn("500", status["error"])

    def test_public_url_chat_is_rejected(self):
        transport = FakeTransport(lambda m, u, p, t: {})
        with self.assertRaises(HearthError) as ctx:
            cleanup_recipe_text("2 eggs", url="http://example.com/v1", transport=transport)
        self.assertEqual(ctx.exception.code, "bad_request")


class SubstitutionTests(unittest.TestCase):
    def test_substitutions_from_openai_compatible_server(self):
        content = json.dumps(
            {
                "substitutions": [
                    {"ingredient": "olive oil", "ratio": "3/4 the amount", "notes": "Use less.", "reason": "Milder."},
                    {"ingredient": "butter", "ratio": "1:1", "notes": "Melt it.", "reason": "Rich."},
                    {"ingredient": "ghee", "ratio": "1:1", "notes": "Nutty.", "reason": "High smoke point."},
                    {"ingredient": "coconut oil", "ratio": "1:1", "notes": "Sweet.", "reason": "Extra."},
                ]
            }
        )
        transport = FakeTransport(lmstudio_handler(content))
        result = suggest_substitutions(
            {"title": "Lemon chickpea skillet", "lines": ["1 cup chickpeas", "2 tbsp butter", "1 lemon"]},
            "butter",
            url="http://127.0.0.1:1234/v1",
            transport=transport,
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["missing_ingredient"], "butter")
        self.assertEqual(len(result["substitutions"]), 3)
        first = result["substitutions"][0]
        self.assertEqual(first["ingredient"], "olive oil")
        self.assertEqual(first["ratio"], "3/4 the amount")
        self.assertEqual(first["notes"], "Use less.")
        self.assertEqual(first["reason"], "Milder.")
        chat_call = [call for call in transport.calls if call["method"] == "POST"][0]
        self.assertEqual(chat_call["payload"]["model"], "qwen2.5-7b")
        self.assertEqual(chat_call["timeout"], 20.0)
        self.assertIn("Lemon chickpea skillet", _content(chat_call))

    def test_substitutions_with_ollama_and_pantry_list(self):
        content = "```json\n" + json.dumps(
            {
                "substitutions": [
                    {"ingredient": "greek yogurt", "ratio": "1 cup per cup", "notes": "Thin with milk.", "reason": "Similar tang."},
                    {"ingredient": "buttermilk", "ratio": "1 cup per cup", "notes": "Use directly.", "reason": "Close acidity."},
                ]
            }
        ) + "\n```"
        transport = FakeTransport(ollama_handler(content))
        result = suggest_substitutions(
            {"title": "Pancakes", "lines": ["1 cup sour cream", "2 eggs"]},
            "sour cream",
            pantry=["greek yogurt", "buttermilk"],
            url="http://127.0.0.1:11434",
            transport=transport,
        )
        self.assertTrue(result["available"])
        self.assertEqual([item["ingredient"] for item in result["substitutions"]], ["greek yogurt", "buttermilk"])
        chat_call = [call for call in transport.calls if call["method"] == "POST"][0]
        self.assertIn("greek yogurt", _content(chat_call))
        self.assertEqual(chat_call["payload"]["format"], "json")
        self.assertFalse(chat_call["payload"]["stream"])

    def test_empty_or_missing_substitutions_raises_bad_ai(self):
        for content in ("{}", '{"substitutions": []}', '{"substitutions": [{}]}'):
            transport = FakeTransport(ollama_handler(content))
            with self.assertRaises(HearthError) as ctx:
                suggest_substitutions(
                    {"title": "Pancakes", "lines": []},
                    "sour cream",
                    url="http://127.0.0.1:11434",
                    transport=transport,
                )
            self.assertEqual(ctx.exception.code, "bad_ai")


class NormalizeAndWorkflowTests(unittest.TestCase):
    def test_normalize_recipe_fixes_units_and_numbers(self):
        raw = {
            "title": "  Pantry hash  ",
            "summary": "Quick hash.",
            "servings": "4 people",
            "minutes": "about 35 min",
            "lines": [
                {"name": "potatoes", "quantity": "3", "unit": "handfuls"},
                {"name": "olive oil", "quantity": -2, "unit": "tablespoons"},
                {"name": "eggs", "quantity": 4, "unit": "pieces"},
                {"name": "salt", "quantity": "a pinch", "unit": "pinch"},
                {"name": ""},
                "2 cups spinach",
            ],
            "steps": ["Boil the potatoes.", {"text": "Fry everything.", "seconds": -10}, "  ", "Serve."],
        }
        recipe = normalize_generated_recipe(raw)
        self.assertEqual(recipe["title"], "Pantry hash")
        self.assertEqual(recipe["servings"], 4)
        self.assertEqual(recipe["minutes"], 35)
        self.assertEqual(len(recipe["lines"]), 5)
        for line in recipe["lines"]:
            self.assertIn(line["unit"], KNOWN_UNITS | {None})
            self.assertTrue(line["quantity"] is None or line["quantity"] >= 0)
        by_name = {line["name"]: line for line in recipe["lines"]}
        self.assertEqual(by_name["potatoes"]["unit"], "each")
        self.assertEqual(by_name["potatoes"]["quantity"], 3.0)
        self.assertEqual(by_name["olive oil"]["quantity"], 0.0)
        self.assertEqual(by_name["olive oil"]["unit"], "tbsp")
        self.assertEqual(by_name["eggs"]["unit"], "each")
        self.assertEqual(by_name["salt"]["quantity"], None)
        self.assertEqual(by_name["salt"]["unit"], None)
        self.assertEqual(len(recipe["steps"]), 3)
        self.assertIsNone(recipe["steps"][0]["seconds"])
        self.assertIsNone(recipe["steps"][1]["seconds"])

    def test_normalize_wraps_nested_recipe_and_rejects_empty_lines(self):
        wrapped = {"recipe": {"name": "Beans", "ingredients": [{"ingredient": "beans", "quantity": 1, "unit": "can"}], "steps": "Warm beans."}}
        recipe = normalize_generated_recipe(wrapped)
        self.assertEqual(recipe["title"], "Beans")
        self.assertEqual(recipe["lines"][0]["unit"], "can")
        self.assertEqual(recipe["servings"], 2)
        with self.assertRaises(HearthError) as ctx:
            normalize_generated_recipe({"title": "Empty", "lines": []})
        self.assertEqual(ctx.exception.code, "bad_ai")

    def test_generated_recipe_is_accepted_by_add_recipe(self):
        from chow_chart.service import Hearth

        content = json.dumps(
            {
                "title": "Chickpea and spinach skillet",
                "summary": "A fast pantry dinner.",
                "servings": 2,
                "minutes": 20,
                "lines": [
                    {"name": "chickpeas", "quantity": 1, "unit": "can"},
                    {"name": "spinach", "quantity": 200, "unit": "grams"},
                    {"name": "olive oil", "quantity": 2, "unit": "tablespoons"},
                ],
                "steps": [{"text": "Warm the chickpeas.", "seconds": 300}, {"text": "Wilt the spinach.", "seconds": None}],
            }
        )
        transport = FakeTransport(ollama_handler(content))
        result = remix_from_pantry(None, ["chickpeas", "spinach"], url="http://127.0.0.1:11434", transport=transport)
        self.assertTrue(result["available"])
        recipe = result["recipe"]
        self.assertEqual(recipe["lines"][1]["unit"], "g")
        self.assertEqual(recipe["lines"][2]["unit"], "tbsp")
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp), seed_demo=False)
            try:
                saved = hearth.add_recipe(
                    recipe["title"],
                    recipe["servings"],
                    recipe["minutes"],
                    recipe["lines"],
                    recipe["steps"],
                    summary=recipe["summary"],
                    source_name="Local AI",
                )
                self.assertTrue(saved["recipe_id"].startswith("recipe_"))
            finally:
                hearth.close()

    def test_remix_prompt_includes_pantry_and_constraints(self):
        content = json.dumps({"title": "Egg toast", "lines": [{"name": "eggs", "quantity": 2, "unit": "each"}], "steps": ["Fry eggs."]})
        transport = FakeTransport(ollama_handler(content))
        result = remix_from_pantry(
            None,
            ["eggs", "bread"],
            constraints={"max_minutes": 15, "vegetarian": True},
            url="http://127.0.0.1:11434",
            transport=transport,
        )
        self.assertTrue(result["available"])
        chat_call = [call for call in transport.calls if call["method"] == "POST"][0]
        body = json.loads(_content(chat_call))
        self.assertEqual(body["pantry_items"], ["eggs", "bread"])
        self.assertIn("15", body["constraints"])

    def test_cleanup_recipe_text(self):
        content = "Here is the recipe:\n```json\n" + json.dumps(
            {
                "title": "Grandma's stew",
                "summary": "Slow beef stew.",
                "servings": 6,
                "minutes": 120,
                "lines": [{"name": "beef", "quantity": 1, "unit": "kg"}, {"name": "onions", "quantity": 2, "unit": "each"}],
                "steps": [{"text": "Brown the beef.", "seconds": 600}, {"text": "Simmer.", "seconds": None}],
            }
        ) + "\n```"
        transport = FakeTransport(lmstudio_handler(content))
        result = cleanup_recipe_text("grandmas stew ... beef, onions, cook long", url="http://127.0.0.1:1234/v1", transport=transport)
        self.assertTrue(result["available"])
        self.assertEqual(result["recipe"]["title"], "Grandma's stew")
        self.assertEqual(result["recipe"]["lines"][0]["unit"], "kg")

    def test_cleanup_requires_text_and_valid_json(self):
        with self.assertRaises(HearthError) as ctx:
            cleanup_recipe_text("   ", url="http://127.0.0.1:1234/v1", transport=FakeTransport(lmstudio_handler("{}")))
        self.assertEqual(ctx.exception.code, "bad_request")
        transport = FakeTransport(lmstudio_handler("I cannot do that."))
        with self.assertRaises(HearthError) as ctx:
            cleanup_recipe_text("2 eggs", url="http://127.0.0.1:1234/v1", transport=transport)
        self.assertEqual(ctx.exception.code, "bad_ai")


class ClientModuleTests(unittest.TestCase):
    def test_module_passes_node_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "web" / "js" / "ai_souschef.js"
        result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
