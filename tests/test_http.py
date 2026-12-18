import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.server import make_server  # noqa: E402


def call(port, path, body=None, headers=None, method=None):
    if body is None:
        data = None
    elif isinstance(body, (bytes, str)):
        data = body.encode("utf-8") if isinstance(body, str) else body
    else:
        data = json.dumps(body).encode("utf-8")
    hdrs = dict(headers or {})
    if body is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=hdrs,
        method=method or ("POST" if body is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read()
            return response.status, dict(response.headers), raw
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


class HttpTests(unittest.TestCase):
    def test_state_and_page_come_from_the_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, _headers, page = call(port, "/")
                self.assertEqual(status, 200)
                self.assertIn("C.H.O.W. Chart", page.decode("utf-8"))
                status, headers, raw = call(port, "/api/state")
                state = json.loads(raw)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(state["today_view"]["recommendation"]["title"], "Lemon chickpea skillet")
                self.assertTrue(state["sample"])

                status, _headers, raw = call(port, "/api/export")
                exported = json.loads(raw)
                self.assertEqual(status, 200)
                self.assertIn("recipes", exported)

                status, headers, backup = call(port, "/api/backup")
                self.assertEqual(status, 200)
                self.assertTrue(backup.startswith(b"SQLite format 3"))
                self.assertIn("no-store", headers["Cache-Control"])

                status, _headers, raw = call(port, "/api/pantry/quick", {"line": "rice 50 g cupboard"})
                self.assertEqual(status, 200)
                self.assertIn("state", json.loads(raw))

                status, _headers, raw = call(port, "/api/week", {"start": "2026-12-13"})
                self.assertEqual(status, 200)
                status, _headers, raw = call(
                    port,
                    "/api/plan",
                    {"recipe_id": "recipe-skillet", "day": "2026-12-14", "slot": "dinner"},
                )
                self.assertEqual(status, 200)
                planned = json.loads(raw)["state"]
                meals = [meal for day in planned["week"]["days"] for meal in day["meals"]]
                self.assertTrue(any(meal["title"] == "Lemon chickpea skillet" for meal in meals))

                status, _headers, raw = call(port, "/api/shop", {"label": "oat milk", "aisle": "Dairy"})
                shop = json.loads(raw)["state"]["shop"]
                manual = [
                    item
                    for aisle in shop["aisles"]
                    for item in aisle["items"]
                    if item["origin"] == "manual"
                ]
                self.assertEqual(manual[0]["label"], "oat milk")
                status, _headers, raw = call(
                    port,
                    f"/api/shop/{manual[0]['id']}/check",
                    {"checked": True},
                )
                self.assertEqual(status, 200)

                status, _headers, raw = call(port, "/api/plan", "{")
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw)["error"]["code"], "bad_json")

                status, _headers, raw = call(port, "/api/not-a-route", {})
                self.assertEqual(status, 404)

                status, _headers, raw = call(port, "/../packaging/install-linux.sh")
                self.assertEqual(status, 404)

                status, headers, _raw = call(port, "/styles.css")
                self.assertEqual(status, 200)
                self.assertIn("max-age=86400", headers["Cache-Control"])
                etag = headers["ETag"]
                status, _headers, body = call(port, "/styles.css", headers={"If-None-Match": etag})
                self.assertEqual(status, 304)
                self.assertEqual(body, b"")
            finally:
                server.shutdown()
                server.server_close()

    def test_a_bad_photo_is_refused_and_a_pin_gates_the_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            server.RequestHandlerClass.pin = "2468"
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/recipes/recipe-skillet/photo",
                    data=b"not-an-image",
                    headers={"Content-Type": "application/octet-stream"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(request)
                self.assertEqual(caught.exception.code, 401)

                status, _headers, raw = call(port, "/api/auth", {"pin": "0000"})
                self.assertEqual(status, 401)
                status, headers, raw = call(port, "/api/auth", {"pin": "2468"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"].split(";", 1)[0]
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/recipes/recipe-skillet/photo",
                    data=b"not-an-image",
                    headers={"Content-Type": "application/octet-stream", "Cookie": cookie},
                    method="POST",
                )
                try:
                    urllib.request.urlopen(request)
                    status, raw = 200, b""
                except urllib.error.HTTPError as exc:
                    status, raw = exc.code, exc.read()
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(raw)["error"]["code"], "bad_photo")
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
