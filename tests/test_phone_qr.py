import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import qr_code  # noqa: E402


class FakeServer:
    def __init__(self, host="127.0.0.1", port=8766, public_url=None):
        self.server_address = (host, port)
        self.public_url = public_url


class FakeHandler:
    def __init__(self, host="127.0.0.1", port=8766, *, pin=None, method="GET", path="/", server=None):
        self.server = server or FakeServer(host, port)
        self.pin = pin
        self.command = method
        self.path = path
        self.headers = {}
        self.client_address = ("127.0.0.1", 12345)
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = []

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.sent_headers.append((name, value))

    def end_headers(self):
        pass

    def header(self, name):
        for key, value in self.sent_headers:
            if key.lower() == name.lower():
                return value
        return None

    def payload(self):
        return json.loads(self.wfile.getvalue().decode("utf-8"))


ENV_CLEAN = {"CHOW_PUBLIC_URL": "", "CHOW_TAILSCALE_HOST": ""}


class QrSvgTests(unittest.TestCase):
    def test_svg_has_white_background_black_modules_and_quiet_zone(self):
        url = "http://192.168.1.20:8766/?pair=" + "a" * 32 + "&view=meal-plan"
        svg = qr_code.qr_svg(url)
        self.assertTrue(svg.startswith("<svg "))
        self.assertIn('xmlns="http://www.w3.org/2000/svg"', svg)
        self.assertIn('shape-rendering="crispEdges"', svg)
        self.assertIn('fill="#FFFFFF"', svg)
        self.assertIn('fill="#000000"', svg)
        modules = qr_code.encode_qr(url)
        size = len(modules)
        span = size + 8
        self.assertIn(f'viewBox="0 0 {span} {span}"', svg)
        self.assertIn(f'width="{span}" height="{span}"', svg)
        self.assertEqual(svg.count('fill="#000000"'), sum(sum(1 for cell in row if cell) for row in modules))
        # Every dark module sits inside the quiet zone (coordinates 4..size+3).
        import re

        coords = [(int(x), int(y)) for x, y in re.findall(r'x="(\d+)" y="(\d+)" width="1"', svg)]
        self.assertEqual(len(coords), sum(sum(1 for cell in row if cell) for row in modules))
        self.assertTrue(all(4 <= x <= size + 3 and 4 <= y <= size + 3 for x, y in coords))
        self.assertIn((4, 4), coords)
        self.assertEqual(modules[0][0], True)

    def test_qr_svg_handles_long_urls_within_version_limit(self):
        url = "http://10.0.0.5:8766/?view=shop&pair=" + "x" * 24
        self.assertGreater(len(qr_code.qr_svg(url)), 500)
        with self.assertRaises(ValueError):
            qr_code.qr_svg("http://example.com/" + "a" * 400)


class AddressTests(unittest.TestCase):
    def test_classify_ip(self):
        self.assertEqual(qr_code.classify_ip("192.168.1.20"), "wifi_lan")
        self.assertEqual(qr_code.classify_ip("10.2.3.4"), "wifi_lan")
        self.assertEqual(qr_code.classify_ip("172.16.0.9"), "wifi_lan")
        self.assertEqual(qr_code.classify_ip("172.31.255.1"), "wifi_lan")
        self.assertEqual(qr_code.classify_ip("100.64.0.1"), "tailscale")
        self.assertEqual(qr_code.classify_ip("100.127.255.254"), "tailscale")
        for bad in ("127.0.0.1", "localhost", "169.254.1.2", "0.0.0.0", "8.8.8.8", "100.128.0.1", "not-an-ip", "::1"):
            self.assertIsNone(qr_code.classify_ip(bad), bad)

    def test_detect_addresses_orders_and_dedupes(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value="box.tail123.ts.net"
        ):
            entries = qr_code.detect_addresses(
                "0.0.0.0",
                8766,
                probe_addresses=[
                    ("tailscale0", "100.101.102.103"),
                    ("wlan0", "192.168.1.20"),
                    ("lo", "127.0.0.1"),
                    ("wlan0", "192.168.1.20"),
                ],
            )
        hosts = [entry["host"] for entry in entries]
        self.assertEqual(hosts[0], "192.168.1.20")
        self.assertEqual(entries[0]["kind"], "wifi_lan")
        self.assertEqual(entries[0]["label"], "Wi-Fi / LAN")
        self.assertEqual(entries[0]["url"], "http://192.168.1.20:8766/")
        self.assertTrue(any(entry["host"] == "100.101.102.103" and entry["kind"] == "tailscale" for entry in entries))
        self.assertTrue(any(entry["host"] == "box.tail123.ts.net" and entry["kind"] == "tailscale" for entry in entries))
        self.assertEqual(len({entry["url"] for entry in entries}), len(entries))
        self.assertNotIn("127.0.0.1", hosts)

    def test_custom_public_url_comes_first(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value=None
        ):
            entries = qr_code.detect_addresses(
                "127.0.0.1",
                8766,
                public_url="https://kitchen.example.com/",
                probe_addresses=[("wlan0", "192.168.1.20")],
            )
        self.assertEqual(entries[0]["kind"], "custom")
        self.assertEqual(entries[0]["url"], "https://kitchen.example.com/")
        reachable, warning = qr_code.reachability("127.0.0.1", "https://kitchen.example.com/")
        self.assertTrue(reachable)
        self.assertIsNone(warning)

    def test_loopback_bind_reports_warning_and_exact_flag(self):
        reachable, warning = qr_code.reachability("127.0.0.1")
        self.assertFalse(reachable)
        self.assertIn("--host 0.0.0.0", warning)
        reachable, warning = qr_code.reachability("0.0.0.0")
        self.assertTrue(reachable)
        self.assertIsNone(warning)

    def test_tailscale_env_hostname(self):
        with mock.patch.dict(os.environ, {"CHOW_TAILSCALE_HOST": "mybox.tail99.ts.net"}, clear=False):
            self.assertEqual(qr_code._tailscale_hostname(), "mybox.tail99.ts.net")
        with mock.patch.dict(os.environ, {"CHOW_TAILSCALE_HOST": "https://bad.example.com"}, clear=False), mock.patch.object(
            qr_code.socket, "gethostname", return_value="desktop"
        ), mock.patch.object(qr_code.socket, "getfqdn", return_value="desktop"):
            self.assertIsNone(qr_code._tailscale_hostname())


class TokenTests(unittest.TestCase):
    def setUp(self):
        qr_code.reset_pair_tokens()

    def tearDown(self):
        qr_code.reset_pair_tokens()

    def test_mint_and_single_use_consume(self):
        token = qr_code.mint_pair_token("shop")
        self.assertGreaterEqual(len(token), 24)
        self.assertEqual(qr_code.consume_pair_token(token), "shop")
        self.assertIsNone(qr_code.consume_pair_token(token))
        self.assertIsNone(qr_code.consume_pair_token("unknown"))
        self.assertIsNone(qr_code.consume_pair_token(""))
        self.assertIsNone(qr_code.consume_pair_token(None))

    def test_expired_token_rejected_and_pruned(self):
        with mock.patch.object(qr_code.time, "time", return_value=1000.0):
            token = qr_code.mint_pair_token("week")
            self.assertEqual(qr_code.pair_token_count(), 1)
        with mock.patch.object(qr_code.time, "time", return_value=1299.9):
            self.assertEqual(qr_code.consume_pair_token(token), "week")
        with mock.patch.object(qr_code.time, "time", return_value=1000.0):
            expired = qr_code.mint_pair_token("meal-plan")
        with mock.patch.object(qr_code.time, "time", return_value=1300.0):
            self.assertIsNone(qr_code.consume_pair_token(expired))
            self.assertEqual(qr_code.pair_token_count(), 0)

    def test_invalid_view_rejected(self):
        with self.assertRaises(Exception):
            qr_code.mint_pair_token("bogus")


class PayloadTests(unittest.TestCase):
    def setUp(self):
        qr_code.reset_pair_tokens()

    def tearDown(self):
        qr_code.reset_pair_tokens()

    def _handler(self, host="0.0.0.0", port=8766, *, pin=None, public_url=None):
        return FakeHandler(host, port, pin=pin, server=FakeServer(host, port, public_url))

    def test_payload_shape_view_switching_and_svg(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value=None
        ), mock.patch.object(qr_code, "_probe_addresses", return_value=[("wlan0", "192.168.1.20")]):
            handler = self._handler()
            data = qr_code.phone_qr_payload(handler, {"view": ["meal-plan"]})
            self.assertTrue(data["lan_reachable"])
            self.assertIsNone(data["warning"])
            self.assertFalse(data["auth_enabled"])
            self.assertIsNone(data["expires_in"])
            self.assertIsNone(data["pair_url"])
            self.assertEqual(data["view"], "meal-plan")
            self.assertEqual(len(data["urls"]), 1)
            self.assertEqual(data["selected_url"], "http://192.168.1.20:8766/?view=meal-plan")
            self.assertIn("<svg", data["svg"])
            self.assertIn("#FFFFFF", data["svg"])
            self.assertIn("#000000", data["svg"])

            shop = qr_code.phone_qr_payload(handler, {"view": ["shop"]})
            self.assertEqual(shop["selected_url"], "http://192.168.1.20:8766/?view=shop")
            self.assertNotEqual(shop["svg"], data["svg"])

            # pair=1 is ignored while auth is disabled.
            plain = qr_code.phone_qr_payload(handler, {"pair": ["1"]})
            self.assertNotIn("pair=", plain["selected_url"])
            self.assertIsNone(plain["pair_url"])

            # Bound strictly to loopback: warning and backward-compatible payload.
            loop_handler = self._handler("127.0.0.1")
            loop = qr_code.phone_qr_payload(loop_handler, {})
            self.assertFalse(loop["lan_reachable"])
            self.assertIn("--host 0.0.0.0", loop["warning"])
            self.assertEqual(loop["selected_url"], "http://192.168.1.20:8766/?view=meal-plan")

    def test_host_selection_and_strict_origin_validation(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value=None
        ), mock.patch.object(
            qr_code, "_probe_addresses", return_value=[("wlan0", "192.168.1.20"), ("tailscale0", "100.101.102.103")]
        ):
            handler = self._handler()
            picked = qr_code.phone_qr_payload(handler, {"host": ["100.101.102.103"]})
            self.assertEqual(len(picked["urls"]), 1)
            self.assertEqual(picked["selected_url"], "http://100.101.102.103:8766/?view=meal-plan")
            for bad in ("evil.com", "http://evil.com", "http://user@192.168.1.20", "192.168.1.20\r\nX: y", "127.0.0.1", "192.168.1.99"):
                with self.assertRaises(Exception) as caught:
                    qr_code.phone_qr_payload(handler, {"host": [bad]})
                self.assertEqual(getattr(caught.exception, "code", None), "bad_request", bad)

    def test_handle_phone_qr_http_responses(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value=None
        ), mock.patch.object(qr_code, "_probe_addresses", return_value=[("wlan0", "192.168.1.20")]):
            ok = self._handler()
            self.assertTrue(qr_code.handle_phone_qr(ok, {"view": ["today"]}))
            self.assertEqual(ok.status, 200)
            self.assertEqual(ok.payload()["selected_url"], "http://192.168.1.20:8766/?view=today")

            bad_view = self._handler()
            qr_code.handle_phone_qr(bad_view, {"view": ["nonsense"]})
            self.assertEqual(bad_view.status, 400)
            self.assertEqual(bad_view.payload()["error"]["code"], "bad_query")

            bad_host = self._handler()
            qr_code.handle_phone_qr(bad_host, {"host": ["evil.com"]})
            self.assertEqual(bad_host.status, 400)
            self.assertEqual(bad_host.payload()["error"]["code"], "bad_request")

    def test_auth_pair_payload_and_exchange_flow(self):
        with mock.patch.dict(os.environ, ENV_CLEAN, clear=False), mock.patch.object(
            qr_code, "_tailscale_hostname", return_value=None
        ), mock.patch.object(qr_code, "_probe_addresses", return_value=[("wlan0", "192.168.1.20")]):
            desktop = self._handler(pin="2468")
            data = qr_code.phone_qr_payload(desktop, {"view": ["shop"], "pair": ["1"]})
            self.assertTrue(data["auth_enabled"])
            self.assertEqual(data["expires_in"], 300)
            self.assertEqual(data["pair_url"], data["selected_url"])
            self.assertIn("pair=", data["selected_url"])
            query = parse_qs(urlparse(data["selected_url"]).query)
            token = query["pair"][0]
            self.assertEqual(query["view"][0], "shop")

            phone = self._handler(pin="2468")
            self.assertTrue(qr_code.handle_pair_exchange(phone, {"pair": [token], "view": ["meal-plan"]}))
            self.assertEqual(phone.status, 302)
            self.assertEqual(phone.header("Location"), "/?view=shop")
            cookie = phone.header("Set-Cookie")
            self.assertIn("chow_pin=", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)
            self.assertIn("Max-Age=", cookie)
            self.assertNotIn(token, phone.header("Location"))
            sessions = phone.server._chow_sessions
            self.assertEqual(len(sessions), 1)
            entry = next(iter(sessions.values()))
            self.assertEqual(entry["pin"], "2468")

            # Second use of the same token is rejected.
            replay = self._handler(pin="2468")
            qr_code.handle_pair_exchange(replay, {"pair": [token]})
            self.assertEqual(replay.status, 400)
            self.assertEqual(replay.payload()["error"]["code"], "bad_pair")

            # Expired token is rejected.
            with mock.patch.object(qr_code.time, "time", return_value=5000.0):
                old = qr_code.mint_pair_token("today")
            with mock.patch.object(qr_code.time, "time", return_value=5300.0):
                stale = self._handler(pin="2468")
                qr_code.handle_pair_exchange(stale, {"pair": [old]})
                self.assertEqual(stale.status, 400)

            # No pair param at all: not handled.
            normal = self._handler(pin="2468")
            self.assertFalse(qr_code.handle_pair_exchange(normal, {"view": ["shop"]}))
            self.assertIsNone(normal.status)


if __name__ == "__main__":
    unittest.main()
