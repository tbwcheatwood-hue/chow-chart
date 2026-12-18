"""LAN pairing URL and QR code regression tests."""

import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import lan  # noqa: E402
from chow_chart.lan import (  # noqa: E402
    advertised_host,
    encode_qr,
    lan_status,
    lan_url,
    qr_svg,
)
from chow_chart.server import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# Verified with the independent zxing-cpp decoder: this matrix reads back as
# exactly "http://192.168.1.100:8766/" (QR version 2, ECC L, mask 0).
REFERENCE = [
    "1111111000100001101111111",
    "1000001001000101001000001",
    "1011101010010001001011101",
    "1011101001001000001011101",
    "1011101001001001101011101",
    "1000001000111101101000001",
    "1111111010101010101111111",
    "0000000010010101000000000",
    "1110111110001110011000100",
    "0111110001011110001100001",
    "0111011100111010101110111",
    "1110100101101100111110010",
    "0011011110111111101101011",
    "0001100001110010011101001",
    "1000011000100110110110111",
    "0111100111001101011101010",
    "1011101010111111111111000",
    "0000000010000010100011111",
    "1111111010001011101010011",
    "1000001010101101100011011",
    "1011101011000110111110000",
    "1011101001100111110010100",
    "1011101010101101110011001",
    "1000001010001110110011010",
    "1111111010000110111100011",
]


def request(port, path, *, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    hdrs = dict(headers or {})
    if body is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=hdrs,
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, dict(exc.headers), exc.read()
        finally:
            exc.close()


def svg_modules(svg: str) -> list[str]:
    size = int(re.search(r'viewBox="0 0 (\d+) \d+"', svg).group(1))
    grid = [["0"] * size for _ in range(size)]
    for match in re.finditer(r'<rect x="(\d+)" y="(\d+)" width="1" height="1"', svg):
        x, y = int(match.group(1)), int(match.group(2))
        grid[y][x] = "1"
    quiet = 4
    return ["".join(row[quiet:-quiet]) for row in grid[quiet:-quiet]]


class QrCodeTests(unittest.TestCase):
    def test_known_url_matrix_is_reference(self):
        modules = encode_qr("http://192.168.1.100:8766/")
        rows = ["".join("1" if cell else "0" for cell in row) for row in modules]
        self.assertEqual(rows, REFERENCE)

    def test_qr_svg_contains_exact_matrix_and_quiet_zone(self):
        url = "http://192.168.1.100:8766/"
        svg = qr_svg(url)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn('fill="#fbf6ee"', svg)
        self.assertEqual(svg_modules(svg), REFERENCE)
        self.assertEqual(REFERENCE[0][:7], "1111111")
        self.assertEqual(REFERENCE[1][:7], "1000001")
        self.assertEqual(REFERENCE[6][:7], "1111111")

    def test_qr_versions_stay_square_and_fit_reasonable_urls(self):
        for length in (1, 20, 60, 120, 200):
            text = "http://192.168.1.100:8766/" + "a" * length
            modules = encode_qr(text)
            self.assertEqual(len(modules), len(modules[0]))
            self.assertEqual((len(modules) - 17) % 4, 0)
        with self.assertRaises(ValueError):
            encode_qr("x" * 400)


class LanAddressTests(unittest.TestCase):
    def test_wildcard_bind_advertises_lan_address_not_zero(self):
        with mock.patch.object(lan, "local_network_ip", return_value="192.168.50.10"):
            self.assertEqual(advertised_host("0.0.0.0"), "192.168.50.10")
            self.assertEqual(advertised_host("::", pin_required=True), "192.168.50.10")
            status = lan_status("0.0.0.0", 8766, True)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["url"], "http://192.168.50.10:8766/")
            self.assertEqual(lan_url("0.0.0.0", 8766, pin_required=True), status["url"])

    def test_loopback_with_pin_is_enabled_and_uses_lan_url(self):
        with mock.patch.object(lan, "local_network_ip", return_value="10.0.0.24"):
            status = lan_status("127.0.0.1", 8766, True)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["url"], "http://10.0.0.24:8766/")
            quiet = lan_status("127.0.0.1", 8766, False)
            self.assertFalse(quiet["enabled"])
            self.assertEqual(quiet["url"], "http://127.0.0.1:8766/")

    def test_loopback_with_pin_falls_back_to_loopback_when_no_lan_ip(self):
        with mock.patch.object(lan, "local_network_ip", return_value=None):
            status = lan_status("127.0.0.1", 8766, True)
            self.assertTrue(status["enabled"])
            self.assertEqual(status["url"], "http://127.0.0.1:8766/")


class LanHttpTests(unittest.TestCase):
    def test_pin_pairing_shows_qr_for_same_advertised_url(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            lan, "local_network_ip", return_value="192.168.50.10"
        ):
            server = make_server(Path(tmp) / "profile", "127.0.0.1", 0)
            server.RequestHandlerClass.pin = "2468"
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, _headers, body = request(port, "/")
                self.assertEqual(status, 200)
                self.assertIn(b'name="chow-lan" content="1"', body)

                status, _headers, _body = request(port, "/api/lan")
                self.assertEqual(status, 401)
                status, _headers, _body = request(port, "/api/lan/qr")
                self.assertEqual(status, 401)

                status, headers, _body = request(port, "/api/auth", body={"pin": "2468"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"].split(";", 1)[0]

                status, _headers, body = request(port, "/api/lan", headers={"Cookie": cookie})
                self.assertEqual(status, 200)
                info = json.loads(body)
                self.assertTrue(info["enabled"])
                self.assertTrue(info["pin_required"])
                self.assertEqual(info["url"], f"http://192.168.50.10:{port}/")
                self.assertEqual(info["qr"], "/api/lan/qr")

                status, headers, body = request(port, "/api/lan/qr", headers={"Cookie": cookie})
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/svg+xml")
                self.assertIn("no-store", headers.get("Cache-Control", ""))
                svg = body.decode("utf-8")
                expected = encode_qr(info["url"])
                rows = ["".join("1" if cell else "0" for cell in row) for row in expected]
                self.assertEqual(svg_modules(svg), rows)
            finally:
                server.shutdown()
                server.server_close()

    def test_wildcard_server_qr_uses_detected_address(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
            lan, "local_network_ip", return_value="192.168.50.10"
        ):
            server = make_server(Path(tmp) / "profile", "0.0.0.0", 0)
            server.RequestHandlerClass.pin = "2468"
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, headers, _body = request(port, "/api/auth", body={"pin": "2468"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"].split(";", 1)[0]
                status, _headers, body = request(port, "/api/lan", headers={"Cookie": cookie})
                self.assertEqual(status, 200)
                info = json.loads(body)
                self.assertNotIn("0.0.0.0", info["url"])
                self.assertEqual(info["url"], f"http://192.168.50.10:{port}/")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
