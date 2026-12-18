"""Security and concurrency regressions for QR, local AI, importer and auth."""

import http.server
import json
import math
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import importer, local_ai, qr_code  # noqa: E402
from chow_chart.services.common import HearthError  # noqa: E402


class QrNetworkTests(unittest.TestCase):
    def setUp(self):
        qr_code.reset_pair_tokens()

    def test_virtual_interfaces_and_docker_bridge_are_not_default(self):
        probes = [
            ("docker0", "172.17.0.1"),
            ("br-abc", "172.18.0.1"),
            ("veth123", "10.0.0.5"),
            ("virbr0", "192.168.122.1"),
            ("tailscale0", "100.101.102.103"),
            ("wlan0", "192.168.1.42"),
        ]
        with mock.patch.object(qr_code, "_tailscale_hostname", return_value=None):
            entries = qr_code.detect_addresses(
                "127.0.0.1", 8766, probe_addresses=probes
            )
        hosts = [entry["host"] for entry in entries]
        self.assertEqual(entries[0]["host"], "192.168.1.42")
        self.assertEqual(entries[0]["kind"], "wifi_lan")
        self.assertNotIn("172.17.0.1", hosts)
        self.assertNotIn("172.18.0.1", hosts)
        self.assertNotIn("10.0.0.5", hosts)
        self.assertNotIn("192.168.122.1", hosts)
        self.assertIn("100.101.102.103", hosts)

    def test_docker_route_probe_is_deprioritized_behind_tailscale(self):
        with mock.patch.object(qr_code, "_tailscale_hostname", return_value=None):
            entries = qr_code.detect_addresses(
                "127.0.0.1",
                8766,
                probe_addresses=[("route", "172.17.0.1"), ("tailscale0", "100.100.1.2")],
            )
        self.assertEqual(entries[0]["kind"], "tailscale")
        self.assertEqual(entries[0]["host"], "100.100.1.2")
        if len(entries) > 1:
            self.assertEqual(entries[1]["host"], "172.17.0.1")

    def test_concurrent_pair_consumption_allows_exactly_one_winner(self):
        token = qr_code.mint_pair_token("shop")
        barrier = threading.Barrier(16)
        results = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            winner = qr_code.consume_pair_token(token)
            with lock:
                results.append(winner)

        threads = [threading.Thread(target=worker) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        winners = [item for item in results if item is not None]
        self.assertEqual(winners, ["shop"])
        self.assertIsNone(qr_code.consume_pair_token(token))


class LocalAiHardeningTests(unittest.TestCase):
    def test_link_local_and_metadata_hosts_are_rejected(self):
        for url in (
            "http://169.254.169.254/v1",
            "http://169.254.10.10:11434",
            "http://[::ffff:169.254.169.254]:11434",
            "http://[fe80::1]:11434",
        ):
            with self.assertRaises(HearthError, msg=url):
                local_ai.validate_local_url(url)
        self.assertEqual(local_ai.validate_local_url("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        self.assertEqual(local_ai.validate_local_url("http://192.168.1.5:1234/v1"), "http://192.168.1.5:1234/v1")
        self.assertEqual(local_ai.validate_local_url("http://box.local:11434"), "http://box.local:11434")

    def test_transport_does_not_follow_redirects(self):
        hits = {"target": 0}

        class Target(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                hits["target"] += 1
                body = b'{"data": []}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        class Redirector(http.server.BaseHTTPRequestHandler):
            target_port = 0

            def do_GET(self):  # noqa: N802
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.target_port}/stolen")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                return

        target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)
        redirector = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        Redirector.target_port = target.server_address[1]
        threads = [
            threading.Thread(target=server.serve_forever, daemon=True)
            for server in (target, redirector)
        ]
        for thread in threads:
            thread.start()
        try:
            url = f"http://127.0.0.1:{redirector.server_address[1]}/start"
            status, _raw = local_ai._default_transport("GET", url, None, {}, 1.0)
            self.assertEqual(status, 302)
            self.assertEqual(hits["target"], 0)
        finally:
            redirector.shutdown()
            target.shutdown()
            redirector.server_close()
            target.server_close()

    def test_status_deadline_bounds_multiple_unreachable_backends(self):
        calls = []

        def slow_status(url, backend, timeout, transport):
            calls.append(timeout)
            raise local_ai._Unavailable("nope")

        with mock.patch.object(local_ai, "_discover_models", side_effect=slow_status):
            with mock.patch.object(local_ai.time, "monotonic", side_effect=[0.0, 0.0, 0.2, 0.9, 1.6]):
                status = local_ai.ai_status(url="http://127.0.0.1:9", timeout=1.5)
        self.assertFalse(status["available"])
        self.assertLessEqual(max(calls), 1.5)

    def test_normalize_recipe_rejects_non_finite_and_huge_values(self):
        raw = {
            "title": "T" * 500,
            "summary": "S" * 5000,
            "servings": float("inf"),
            "minutes": float("nan"),
            "lines": [
                {"name": "salt", "quantity": float("inf"), "unit": "g"},
                {"name": "water", "quantity": 1e300, "unit": "ml"},
                {"name": "ok", "quantity": 2, "unit": "g"},
            ],
            "steps": [
                {"text": "wait", "seconds": float("inf")},
                {"text": "stir", "seconds": float("nan")},
                {"text": "simmer", "seconds": 1e300},
            ],
        }
        recipe = local_ai.normalize_generated_recipe(raw)
        # Must always serialize as strict JSON without NaN/Infinity.
        encoded = json.dumps(recipe, allow_nan=False)
        self.assertIn("ok", encoded)
        self.assertEqual(recipe["servings"], 2)
        self.assertEqual(recipe["minutes"], 25)
        self.assertLessEqual(len(recipe["title"]), 200)
        self.assertLessEqual(len(recipe["summary"]), 2000)
        quantities = {line["name"]: line["quantity"] for line in recipe["lines"]}
        self.assertIsNone(quantities["salt"])
        self.assertIsNone(quantities["water"])
        self.assertEqual(quantities["ok"], 2)
        self.assertIsNone(recipe["steps"][0]["seconds"])
        self.assertIsNone(recipe["steps"][1]["seconds"])
        self.assertEqual(recipe["steps"][2]["seconds"], 48 * 60 * 60)
        for value in quantities.values():
            if value is not None:
                self.assertTrue(math.isfinite(value))

    def test_normalize_recipe_caps_size_and_keeps_known_units_only(self):
        raw = {
            "title": "Big",
            "lines": [
                {"name": f"item {i}", "quantity": 1, "unit": "handful" if i % 2 else "g"}
                for i in range(300)
            ],
            "steps": [{"text": f"step {i}"} for i in range(300)],
        }
        recipe = local_ai.normalize_generated_recipe(raw)
        self.assertEqual(len(recipe["lines"]), 100)
        self.assertEqual(len(recipe["steps"]), 100)
        for line in recipe["lines"]:
            if line["unit"] is not None:
                self.assertIn(line["unit"], local_ai.KNOWN_UNITS)

    def test_truncated_llm_json_raises_clean_error(self):
        with self.assertRaises(HearthError) as caught:
            local_ai.extract_json('```json\n{"title": "Cut off", "lines": [')
        self.assertEqual(caught.exception.code, "bad_ai")


class ImporterSsrfTests(unittest.TestCase):
    def test_direct_private_metadata_and_file_urls_are_rejected(self):
        for url in (
            "http://127.0.0.1:8766/api/state",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/recipe",
            "http://192.168.1.1/recipe",
            "http://[::1]/recipe",
            "file:///etc/passwd",
            "ftp://example.com/recipe",
            "http://user:pass@example.com/recipe",
        ):
            with self.assertRaises(HearthError, msg=url) as caught:
                importer.preview_recipe("jsonld", "", url=url)
            self.assertEqual(caught.exception.code, "bad_import", url)

    def test_mixed_public_and_private_dns_answers_are_all_rejected(self):
        answers = [
            (2, 1, 6, "", ("93.184.216.34", 80)),
            (2, 1, 6, "", ("127.0.0.1", 80)),
        ]
        with mock.patch.object(importer.socket, "getaddrinfo", return_value=answers):
            with self.assertRaises(HearthError) as caught:
                importer._validate_fetch_url("http://example.com/recipe")
        self.assertEqual(caught.exception.code, "bad_import")

    def test_redirect_to_loopback_is_rejected_before_second_request(self):
        answers = [(2, 1, 6, "", ("93.184.216.34", 80))]

        class RedirectResponse:
            status = 302
            headers = {"Location": "http://127.0.0.1:8766/api/state"}

        calls = []

        def fake_request(target):
            calls.append(target.host)
            return RedirectResponse.status, RedirectResponse.headers, b""

        def fake_dns(host, port, *args, **kwargs):
            if host == "example.com":
                return answers
            if host == "127.0.0.1":
                return [(2, 1, 6, "", ("127.0.0.1", port))]
            raise AssertionError(f"unexpected DNS query: {host}")

        with mock.patch.object(importer.socket, "getaddrinfo", side_effect=fake_dns):
            with mock.patch.object(importer, "_request_once", side_effect=fake_request):
                with self.assertRaises(HearthError) as caught:
                    importer._fetch("http://example.com/start")
        self.assertEqual(caught.exception.code, "bad_import")
        self.assertEqual(calls, ["example.com"])

    def test_metadata_redirect_with_real_getaddrinfo_is_rejected(self):
        def fake_request(target):
            return 302, {"Location": "http://169.254.169.254/latest/meta-data/"}, b""

        with mock.patch.object(importer.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 80))]):
            with mock.patch.object(importer, "_request_once", side_effect=fake_request):
                with self.assertRaises(HearthError):
                    importer._fetch("http://example.com/start")


def _http_get(port, path, headers=None):
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET"
    )
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class AuthBoundaryTests(unittest.TestCase):
    def test_all_sensitive_api_routes_require_pairing_cookie_when_pin_enabled(self):
        from chow_chart.server import make_server

        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            server.RequestHandlerClass.pin = "2468"
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path, method in (
                    ("/api/phone-qr", "GET"),
                    ("/api/events", "GET"),
                    ("/api/media/status", "GET"),
                    ("/api/media/backfill", "POST"),
                    ("/api/ai/status", "GET"),
                    ("/api/shop/checkout", "POST"),
                    ("/api/staples", "GET"),
                    ("/api/stores", "GET"),
                    ("/api/nutrition/prices", "GET"),
                    ("/api/settings", "GET"),
                    ("/api/prep/week", "GET"),
                    ("/api/week/nutrition", "GET"),
                ):
                    import urllib.error
                    import urllib.request

                    data = b"{}" if method == "POST" else None
                    request = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}",
                        data=data,
                        headers={"Content-Type": "application/json"} if data else {},
                        method=method,
                    )
                    try:
                        with urllib.request.urlopen(request) as response:
                            status = response.status
                            raw = response.read()
                    except urllib.error.HTTPError as exc:
                        status = exc.code
                        raw = exc.read()
                    self.assertEqual(status, 401, path)
                    self.assertEqual(json.loads(raw)["error"]["code"], "auth", path)

                import urllib.parse

                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/auth",
                    data=json.dumps({"pin": "2468"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(request) as response:
                    cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                status, _headers, raw = _http_get(port, "/api/phone-qr?view=meal-plan", {"Cookie": cookie})
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(raw)["auth_enabled"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
