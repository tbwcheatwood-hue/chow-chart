"""Regression tests for offline ComfyUI photo fallback and LAN QR default bind."""

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import __main__ as entry  # noqa: E402
from chow_chart import media_pipeline as mp  # noqa: E402
from chow_chart.server import make_server  # noqa: E402
from chow_chart.service import Hearth  # noqa: E402
from chow_chart.services.common import HearthError  # noqa: E402


def call(port, path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method or ("POST" if data is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read()
        finally:
            exc.close()


class FakeMediaEngine:
    def __init__(self, *, open_result=None, open_error=None, comfy_error=None):
        self.calls = []
        self.open_result = open_result
        self.open_error = open_error
        self.comfy_error = comfy_error or HearthError(
            "media_unavailable",
            "ComfyUI is not reachable at http://127.0.0.1:8188.",
        )

    def process_recipe(self, recipe_id, **kwargs):
        self.calls.append((recipe_id, kwargs.get("provider")))
        if kwargs.get("provider") == "comfyui":
            raise self.comfy_error
        if self.open_error is not None:
            raise self.open_error
        return dict(self.open_result or {"recipe_id": recipe_id, "photo": "/media/recipes/fallback-full.webp", "provider": "open"})


class ComfyOfflineTests(unittest.TestCase):
    def test_missing_comfyui_becomes_clear_hearth_error(self):
        def offline(_request, _timeout):
            raise urllib.error.URLError(ConnectionRefusedError("Connection refused"))

        with self.assertRaises(HearthError) as caught:
            mp.generate_comfyui_image(
                {"id": "r1", "title": "Bean Skillet"},
                url="http://127.0.0.1:8188",
                opener=offline,
                sleep=lambda _: None,
            )
        self.assertEqual(caught.exception.code, "media_unavailable")
        self.assertIn("not reachable", caught.exception.message)
        self.assertIn("Fetch Photo", caught.exception.message)

    def test_generate_falls_back_to_open_photo_and_reports_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "profile", seed_demo=True)
            try:
                engine = FakeMediaEngine(open_result={"recipe_id": "recipe-skillet", "photo": "/media/recipes/fallback-full.webp", "provider": "open"})
                hearth._media_engine = engine
                result = hearth.media_recipe_photo("recipe-skillet", "generate")
                self.assertEqual(result["photo"], "/media/recipes/fallback-full.webp")
                self.assertEqual(result["provider"], "open")
                self.assertEqual(result["fallback_from"], "comfyui")
                self.assertIn("state", result)
                self.assertEqual(engine.calls, [("recipe-skillet", "comfyui"), ("recipe-skillet", "open")])
            finally:
                hearth.close()

    def test_fetch_does_not_try_comfyui(self):
        with tempfile.TemporaryDirectory() as tmp:
            hearth = Hearth(Path(tmp) / "profile", seed_demo=True)
            try:
                engine = FakeMediaEngine()
                hearth._media_engine = engine
                result = hearth.media_recipe_photo("recipe-skillet", "fetch")
                self.assertEqual(result["provider"], "open")
                self.assertNotIn("fallback_from", result)
                self.assertEqual(engine.calls, [("recipe-skillet", "open")])
            finally:
                hearth.close()

    def test_generate_http_route_returns_fallback_not_server_500(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            server.hearth._media_engine = FakeMediaEngine()
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, raw = call(port, "/api/recipes/recipe-skillet/photo/generate", {})
                self.assertEqual(status, 200, raw)
                payload = json.loads(raw)
                self.assertEqual(payload["provider"], "open")
                self.assertEqual(payload["fallback_from"], "comfyui")
                self.assertIn("state", payload)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_generate_reports_both_failures_without_generic_server_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            server.hearth._media_engine = FakeMediaEngine(
                open_error=HearthError("media_no_image", "No suitable open-license image was found.")
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, raw = call(port, "/api/recipes/recipe-skillet/photo/generate", {})
                self.assertEqual(status, 400, raw)
                error = json.loads(raw)["error"]
                self.assertEqual(error["code"], "media_no_image")
                self.assertIn("ComfyUI is not reachable", error["message"])
                self.assertIn("No suitable open-license image", error["message"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class QrDefaultBindTests(unittest.TestCase):
    def test_cli_defaults_to_lan_bind_and_allows_loopback_opt_out(self):
        with mock.patch.dict("os.environ", {"CHOW_HOST": ""}, clear=False):
            parser = entry.build_parser()
            default = parser.parse_args([])
            self.assertEqual(default.host, "0.0.0.0")
            local = parser.parse_args(["--host", "127.0.0.1"])
            self.assertEqual(local.host, "127.0.0.1")

    def test_cli_host_env_override(self):
        with mock.patch.dict("os.environ", {"CHOW_HOST": "127.0.0.1"}, clear=False):
            parser = entry.build_parser()
            self.assertEqual(parser.parse_args([]).host, "127.0.0.1")

    def test_lan_bind_always_gets_a_pin(self):
        pin, generated = entry.resolve_pin("0.0.0.0", None)
        self.assertTrue(generated)
        self.assertEqual(len(pin), 6)
        self.assertTrue(pin.isdigit())
        self.assertEqual(entry.resolve_pin("0.0.0.0", "2468"), ("2468", False))
        self.assertEqual(entry.resolve_pin("192.168.1.20", None)[1], True)
        self.assertEqual(entry.resolve_pin("127.0.0.1", None), (None, False))

    def test_lan_bind_pin_blocks_api_without_pairing(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp) / "profile", "127.0.0.1", 0)
            pin, _generated = entry.resolve_pin("0.0.0.0", None)
            server.RequestHandlerClass.pin = pin
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, raw = call(port, "/api/state")
                self.assertEqual(status, 401, raw)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
