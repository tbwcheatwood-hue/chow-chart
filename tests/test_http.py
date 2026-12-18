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
    def test_new_feature_routes_media_sse_prep_checkout_nutrition_ai(self):
        import socket
        from datetime import date, timedelta

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = make_server(root, "127.0.0.1", 0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # Media serving, ETag, cache header, and traversal rejection.
                media_dir = root / "media" / "recipes"
                media_dir.mkdir(parents=True)
                payload = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"0" * 24
                (media_dir / "demo-full.webp").write_bytes(payload)
                status, headers, body = call(port, "/media/recipes/demo-full.webp")
                self.assertEqual(status, 200)
                self.assertEqual(body, payload)
                self.assertEqual(headers["Content-Type"], "image/webp")
                self.assertIn("max-age=86400", headers["Cache-Control"])
                etag = headers["ETag"]
                status, _headers, body = call(port, "/media/recipes/demo-full.webp", headers={"If-None-Match": etag})
                self.assertEqual(status, 304)
                self.assertEqual(body, b"")
                for attack in (
                    "/media/recipes/..%2F..%2Fchow-chart.db",
                    "/media/recipes/%2e%2e%2fsecret.webp",
                    "/media/recipes/missing-full.webp",
                ):
                    status, _headers, _body = call(port, attack)
                    self.assertEqual(status, 404, attack)

                # SSE stream: headers, initial comment, and a live event.
                sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                try:
                    sock.sendall(b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n\r\n")
                    first = b""
                    while b"connected" not in first:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        first += chunk
                    text = first.decode("utf-8", errors="replace")
                    self.assertIn("200", text.splitlines()[0])
                    self.assertIn("text/event-stream", text)
                    self.assertIn(": connected", text)
                    status, _headers, _raw = call(port, "/api/shop", {"label": "sse probe", "aisle": "Other"})
                    self.assertEqual(status, 200)
                    stream = b""
                    while b"shopping_updated" not in stream:
                        chunk = sock.recv(4096)
                        if not chunk:
                            break
                        stream += chunk
                    self.assertIn(b"event: shopping_updated", stream)
                finally:
                    sock.close()

                # Prep week endpoint with an overnight marinade plan.
                tomorrow = (date.today() + timedelta(days=1)).isoformat()
                conn = server.hearth.conn
                conn.execute(
                    """INSERT INTO meals (id, recipe_id, title, spoken, day, slot, sort_index, servings, status, created_at)
                       VALUES ('meal-marinade', NULL, 'Overnight marinated tofu', 'tofu', ?, 'dinner', 0, 2, 'planned', 't')""",
                    (tomorrow,),
                )
                conn.commit()
                status, _headers, raw = call(port, "/api/prep/week")
                self.assertEqual(status, 200)
                prep = json.loads(raw)
                self.assertIn("alerts", prep)
                self.assertIn("today_alerts", prep)
                self.assertIn("sheet", prep)
                self.assertTrue(any("marin" in alert["action"].lower() or "marin" in alert["message"].lower() for alert in prep["alerts"]))

                # Nutrition and price overrides.
                status, _headers, raw = call(port, "/api/recipes/recipe-skillet/nutrition")
                self.assertEqual(status, 200)
                nutrition = json.loads(raw)
                self.assertIn("per_serving", nutrition)
                self.assertIn("coverage_pct", nutrition)
                status, _headers, raw = call(port, "/api/week/nutrition")
                self.assertEqual(status, 200)
                week = json.loads(raw)
                self.assertIn("totals", week)
                self.assertIn("days", week)
                status, _headers, raw = call(
                    port,
                    "/api/nutrition/prices",
                    {"ingredient": "spinach", "usd_per_unit": 2.5, "unit": "100g"},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["override"]["ingredient"], "spinach")
                status, _headers, raw = call(port, "/api/nutrition/prices")
                self.assertEqual(status, 200)
                self.assertTrue(any(item["ingredient"] == "spinach" for item in json.loads(raw)["overrides"]))
                status, _headers, raw = call(
                    port,
                    "/api/nutrition/prices",
                    {"ingredient": "spinach", "usd_per_unit": 0},
                    method="PUT",
                )
                self.assertEqual(status, 400)

                # Stores, staples, and shop-to-pantry checkout.
                status, _headers, raw = call(
                    port,
                    "/api/stores",
                    {"name": "Corner Market", "kind": "Market", "aisle_tags": ["Produce"]},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                store_id = json.loads(raw)["store"]["id"]
                status, _headers, raw = call(port, "/api/stores")
                self.assertEqual(status, 200)
                self.assertTrue(any(store["id"] == store_id for store in json.loads(raw)["stores"]))
                row = conn.execute("SELECT id FROM ingredients WHERE name = 'spinach'").fetchone()
                self.assertIsNotNone(row)
                status, _headers, raw = call(
                    port,
                    "/api/staples",
                    {"ingredient_id": row["id"], "min_qty": 1000, "unit": "g", "store_id": store_id},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                status, _headers, raw = call(port, "/api/staples")
                self.assertEqual(status, 200)
                self.assertTrue(any(item["ingredient_id"] == row["id"] for item in json.loads(raw)["low"]))
                conn.execute(
                    """INSERT INTO shop_items (
                        id, origin, ingredient_id, unit, label, aisle, amount_needed, checked, estimate, created_at
                    ) VALUES ('shop-checkout-test', 'manual', ?, 'g', 'spinach', 'Produce', 250, 1, 0, 't')""",
                    (row["id"],),
                )
                conn.commit()
                status, _headers, raw = call(port, "/api/shop/checkout", {"location": "fridge"})
                self.assertEqual(status, 200)
                result = json.loads(raw)
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["moved"][0]["ingredient_id"], row["id"])
                self.assertIsNone(conn.execute("SELECT 1 FROM shop_items WHERE id = 'shop-checkout-test'").fetchone())

                # Local AI status and validation degrade cleanly.
                status, _headers, raw = call(port, "/api/ai/status?url=http%3A%2F%2F127.0.0.1%3A9")
                self.assertEqual(status, 200)
                self.assertFalse(json.loads(raw)["available"])
                status, _headers, _raw = call(port, "/api/ai/cleanup", {})
                self.assertEqual(status, 400)
                status, _headers, _raw = call(port, "/api/ai/substitute", {"recipe_id": "recipe-skillet"})
                self.assertEqual(status, 400)

                # Media status and settings.
                status, _headers, raw = call(port, "/api/media/status")
                self.assertEqual(status, 200)
                media = json.loads(raw)
                self.assertIn("missing", media)
                self.assertIn("running", media)
                status, _headers, raw = call(port, "/api/settings", {"theme": "dark"}, method="PUT")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["theme"], "dark")
                status, _headers, raw = call(port, "/api/settings")
                self.assertEqual(json.loads(raw)["theme"], "dark")
            finally:
                server.shutdown()
                server.server_close()

    def test_pin_gates_new_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            server.RequestHandlerClass.pin = "2468"
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for path, method, body in (
                    ("/api/events", "GET", None),
                    ("/api/media/status", "GET", None),
                    ("/api/media/backfill", "POST", {}),
                    ("/api/prep/week", "GET", None),
                    ("/api/staples", "GET", None),
                    ("/api/stores", "PUT", {}),
                    ("/api/shop/checkout", "POST", {}),
                    ("/api/week/nutrition", "GET", None),
                    ("/api/ai/status", "GET", None),
                    ("/api/settings", "PUT", {"theme": "dark"}),
                ):
                    status, _headers, raw = call(port, path, body, method=method)
                    self.assertEqual(status, 401, path)
                    self.assertEqual(json.loads(raw)["error"]["code"], "auth", path)
                status, headers, _raw = call(port, "/api/auth", {"pin": "2468"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"].split(";", 1)[0]
                status, _headers, raw = call(port, "/api/media/status", headers={"Cookie": cookie})
                self.assertEqual(status, 200)
                status, _headers, raw = call(port, "/api/ai/status?url=http%3A%2F%2F127.0.0.1%3A9", headers={"Cookie": cookie})
                self.assertEqual(status, 200)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
