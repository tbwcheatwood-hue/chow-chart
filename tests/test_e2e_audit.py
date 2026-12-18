"""End-to-end audit gate: chaos, security round-trips, backup restore and budgets."""

import concurrent.futures
import http.client
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from chow_chart import events  # noqa: E402
from chow_chart.db import connect  # noqa: E402
from chow_chart.media_pipeline import MediaEngine  # noqa: E402
from chow_chart.qr_code import mint_pair_token, reset_pair_tokens  # noqa: E402
from chow_chart.server import make_server  # noqa: E402


def call(port, path, body=None, headers=None, method=None, timeout=15):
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
    if isinstance(body, (dict, list)) or (isinstance(body, str) and "Content-Type" not in hdrs):
        hdrs.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=hdrs,
        method=method or ("POST" if body is not None else "GET"),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def open_sse(port, timeout=5.0):
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    sock.sendall(
        b"GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n\r\n"
    )
    data = b""
    deadline = time.monotonic() + timeout
    while b": connected" not in data:
        if time.monotonic() > deadline:
            sock.close()
            raise AssertionError("SSE stream did not connect")
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise AssertionError("SSE stream closed early")
        data += chunk
    return sock, data.decode("utf-8", errors="replace")


def read_sse_until(sock, needle: bytes, timeout=5.0) -> bytes:
    sock.settimeout(timeout)
    data = b""
    deadline = time.monotonic() + timeout
    while needle not in data:
        if time.monotonic() > deadline:
            raise AssertionError(f"SSE stream did not deliver {needle!r}")
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        data += chunk
    return data


def start_server(home: Path, pin: str | None = None):
    server = make_server(home, "127.0.0.1", 0)
    if pin:
        server.RequestHandlerClass.pin = pin
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, thread


def stop_server(server, thread):
    try:
        server.shutdown()
    finally:
        server.server_close()
        thread.join(timeout=5)


class E2EAuditTests(unittest.TestCase):
    def test_live_multithreaded_chaos_and_two_sse_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            server, port, thread = start_server(Path(tmp))
            sockets = []
            try:
                socket_a, _first_a = open_sse(port)
                socket_b, _first_b = open_sse(port)
                sockets.extend([socket_a, socket_b])

                status, _headers, raw = call(port, "/api/recipes?limit=8")
                self.assertEqual(status, 200)
                recipe_ids = [item["id"] for item in json.loads(raw)["items"]]
                self.assertGreaterEqual(len(recipe_ids), 2)
                status, _headers, raw = call(port, "/api/state")
                self.assertEqual(status, 200)
                state = json.loads(raw)
                week_start = state["week_start"]

                def search(index):
                    q = ("chicken", "tofu", "pasta", "curry", "soup", "")[index % 6]
                    return ("search", call(port, f"/api/recipes?q={urllib.parse.quote(q)}&limit=15"))

                def plan(index):
                    body = {
                        "recipe_id": recipe_ids[index % len(recipe_ids)],
                        "day": week_start,
                        "slot": "dinner" if state["week"]["days"] else "dinner",
                    }
                    return ("plan", call(port, "/api/plan", body))

                def shop(index):
                    status, _headers, raw = call(port, "/api/shop", {"label": f"audit item {index}", "aisle": "Other"})
                    if status != 200:
                        return ("shop", (status, _headers, raw))
                    shop_state = json.loads(raw)["state"]["shop"]
                    items = [
                        item
                        for aisle in shop_state["aisles"]
                        for item in aisle["items"]
                        if item["label"] == f"audit item {index}"
                    ]
                    if items:
                        return ("check", call(port, f"/api/shop/{items[0]['id']}/check", {"checked": True}))
                    return ("shop", (status, _headers, raw))

                def pantry(index):
                    return (
                        "pantry",
                        call(
                            port,
                            "/api/pantry/lots",
                            {
                                "name": "rolled oats",
                                "quantity": 100 + index,
                                "unit": "g",
                                "location": "cupboard",
                                "certainty": "known",
                            },
                        ),
                    )

                def checkout(index):
                    return ("checkout", call(port, "/api/shop/checkout", {"location": "fridge"}))

                def nutrition(index):
                    return ("nutrition", call(port, "/api/week/nutrition"))

                def state_call(index):
                    return ("state", call(port, "/api/state"))

                tasks = []
                for i in range(12):
                    tasks.append((search, i))
                for i in range(2):
                    tasks.append((plan, i))
                for i in range(3):
                    tasks.append((shop, i))
                for i in range(3):
                    tasks.append((pantry, i))
                for i in range(2):
                    tasks.append((checkout, i))
                for i in range(4):
                    tasks.append((nutrition, i))
                for i in range(4):
                    tasks.append((state_call, i))

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    futures = [pool.submit(fn, idx) for fn, idx in tasks]
                    results = [future.result(timeout=20) for future in futures]
                for kind, (status, _headers, body) in results:
                    self.assertEqual(status, 200, f"{kind}: {body[:200]!r}")
                    self.assertNotIn(b"database is locked", body, kind)
                    self.assertNotIn(b'"code":"server"', body, kind)

                # Both SSE clients receive the mutation fan-out before disconnecting.
                for sock in sockets:
                    data = read_sse_until(sock, b"week_updated")
                    for name in (b"shopping_updated", b"pantry_updated", b"week_updated"):
                        data += read_sse_until(sock, name) if name not in data else b""
                    for name in (b"shopping_updated", b"pantry_updated", b"week_updated"):
                        self.assertIn(name, data)
            finally:
                for sock in sockets:
                    try:
                        sock.close()
                    except OSError:
                        pass
                deadline = time.monotonic() + 3.0
                while events.BUS.listener_count() and time.monotonic() < deadline:
                    time.sleep(0.02)
                stop_server(server, thread)
            self.assertEqual(events.BUS.listener_count(), 0)

    def test_security_pairing_qr_ai_media_round_trip(self):
        from PIL import Image

        reset_pair_tokens()
        with tempfile.TemporaryDirectory() as tmp:
            server, port, thread = start_server(Path(tmp), pin="2468")
            try:
                unauth = [
                    ("/api/events", None, None),
                    ("/api/phone-qr?view=meal-plan", None, None),
                    ("/api/media/backfill", {}, "POST"),
                    ("/api/ai/status", None, None),
                    ("/api/shop/checkout", {}, "POST"),
                    ("/media/recipes/any-full.webp", None, None),
                ]
                for path, body, method in unauth:
                    status, _headers, raw = call(port, path, body, method=method)
                    self.assertEqual(status, 401, path)
                    self.assertEqual(json.loads(raw)["error"]["code"], "auth", path)

                token = mint_pair_token("meal-plan")
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    conn.request("GET", f"/?pair={token}&view=meal-plan")
                    response = conn.getresponse()
                    headers = dict(response.getheaders())
                    response.read()
                    self.assertEqual(response.status, 302)
                    self.assertEqual(headers.get("Location"), "/?view=meal-plan")
                    self.assertIn("chow_pin=", headers.get("Set-Cookie", ""))
                    self.assertIn("HttpOnly", headers.get("Set-Cookie", ""))
                    cookie = headers["Set-Cookie"].split(";", 1)[0]
                finally:
                    conn.close()

                # Reusing the same token must fail.
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    conn.request("GET", f"/?pair={token}&view=meal-plan")
                    response = conn.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, 400)
                    self.assertEqual(json.loads(body)["error"]["code"], "bad_pair")
                finally:
                    conn.close()

                auth = {"Cookie": cookie}
                status, _headers, raw = call(port, "/api/phone-qr?view=meal-plan", headers=auth)
                self.assertEqual(status, 200)
                payload = json.loads(raw)
                self.assertEqual(payload["view"], "meal-plan")
                self.assertFalse(payload["lan_reachable"])
                self.assertIn("--host 0.0.0.0", payload["warning"] or "")
                self.assertTrue(payload["auth_enabled"])
                self.assertIsNone(payload["expires_in"])

                # A configured custom origin gives a deterministic QR target.
                server.public_url = f"http://192.168.50.10:{port}"
                status, _headers, raw = call(port, "/api/phone-qr?view=meal-plan&pair=1", headers=auth)
                self.assertEqual(status, 200)
                payload = json.loads(raw)
                self.assertEqual(payload["view"], "meal-plan")
                self.assertTrue(payload["svg"].startswith("<svg"))
                self.assertIn('fill="#FFFFFF"', payload["svg"])
                self.assertIn('fill="#000000"', payload["svg"])
                self.assertIn("view=meal-plan", payload["selected_url"])
                self.assertIn("pair=", payload["selected_url"])
                self.assertEqual(payload["expires_in"], 300)

                status, _headers, raw = call(port, "/api/phone-qr?view=shop&host=192.168.50.10", headers=auth)
                self.assertEqual(status, 200)
                self.assertIn("view=shop", json.loads(raw)["selected_url"])
                for bad in ("?view=bogus", "?host=evil.example", "?host=127.0.0.1"):
                    status, _headers, _raw = call(port, "/api/phone-qr" + bad, headers=auth)
                    self.assertEqual(status, 400, bad)

                # Offline local AI status answers fast.
                started = time.perf_counter()
                status, _headers, raw = call(
                    port,
                    "/api/ai/status?url=http%3A%2F%2F127.0.0.1%3A9",
                    headers=auth,
                    timeout=5,
                )
                elapsed = time.perf_counter() - started
                self.assertEqual(status, 200)
                self.assertFalse(json.loads(raw)["available"])
                self.assertLess(elapsed, 2.0)

                # Media files: valid WebP, caching headers, traversal blocked, auth enforced.
                media_dir = Path(tmp) / "media" / "recipes"
                media_dir.mkdir(parents=True)
                image = Image.new("RGB", (16, 12), (180, 120, 80))
                image.save(media_dir / "audit-full.webp", format="WEBP")
                status, headers, body = call(port, "/media/recipes/audit-full.webp", headers=auth)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/webp")
                self.assertIn("max-age=86400", headers["Cache-Control"])
                self.assertTrue(body.startswith(b"RIFF"))
                etag = headers["ETag"]
                status, _headers, body = call(
                    port,
                    "/media/recipes/audit-full.webp",
                    headers={**auth, "If-None-Match": etag},
                )
                self.assertEqual(status, 304)
                self.assertEqual(body, b"")
                for attack in (
                    "/media/recipes/..%2F..%2Fchow-chart.db",
                    "/media/recipes/%2e%2e%2fsecret.webp",
                    "/media/recipes/missing-full.webp",
                ):
                    status, _headers, _body = call(port, attack, headers=auth)
                    self.assertEqual(status, 404, attack)
            finally:
                reset_pair_tokens()
                stop_server(server, thread)

    def test_backup_export_wipe_restore_preserves_kitchen_state(self):
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            server_a, port_a, thread_a = start_server(Path(tmp_a))
            try:
                status, _headers, raw = call(
                    port_a,
                    "/api/recipes",
                    {
                        "title": "Audit Restore Soup",
                        "servings": 2,
                        "minutes": 15,
                        "lines": [{"name": "spinach", "quantity": 100, "unit": "g"}],
                        "steps": [{"text": "Simmer until tender."}],
                    },
                )
                self.assertEqual(status, 200)
                recipe_id = json.loads(raw)["recipe_id"]

                with server_a.hearth.lock:
                    spinach = server_a.hearth.conn.execute(
                        "SELECT id FROM ingredients WHERE name = 'spinach'"
                    ).fetchone()
                self.assertIsNotNone(spinach)
                ingredient_id = spinach["id"]

                status, _headers, raw = call(
                    port_a,
                    "/api/staples",
                    {"ingredient_id": ingredient_id, "min_qty": 500, "unit": "g"},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                status, _headers, raw = call(
                    port_a,
                    "/api/nutrition/prices",
                    {"ingredient": "spinach", "usd_per_unit": 2.75, "unit": "100g"},
                    method="PUT",
                )
                self.assertEqual(status, 200)
                status, _headers, raw = call(port_a, "/api/state")
                week_start = json.loads(raw)["week_start"]
                status, _headers, raw = call(
                    port_a,
                    "/api/plan",
                    {"recipe_id": recipe_id, "day": week_start, "slot": "dinner"},
                )
                self.assertEqual(status, 200)

                status, _headers, backup = call(port_a, "/api/backup")
                self.assertEqual(status, 200)
                self.assertTrue(backup.startswith(b"SQLite format 3"))
            finally:
                stop_server(server_a, thread_a)

            # Fresh "wiped" profile restores the backup.
            server_b, port_b, thread_b = start_server(Path(tmp_b))
            try:
                status, _headers, raw = call(
                    port_b,
                    "/api/restore",
                    backup,
                    headers={"Content-Type": "application/octet-stream", "X-CHOW-RESTORE": "replace"},
                )
                self.assertEqual(status, 200, raw[:200])

                status, _headers, raw = call(port_b, f"/api/recipes/{urllib.parse.quote(recipe_id)}")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)["title"], "Audit Restore Soup")

                status, _headers, raw = call(port_b, "/api/staples")
                staples = json.loads(raw)["staples"]
                self.assertTrue(any(item["ingredient_id"] == ingredient_id for item in staples))

                status, _headers, raw = call(port_b, "/api/nutrition/prices")
                overrides = json.loads(raw)["overrides"]
                self.assertTrue(any(item["ingredient"] == "spinach" for item in overrides))

                status, _headers, raw = call(port_b, "/api/state")
                state = json.loads(raw)
                planned = [
                    meal
                    for day in state["week"]["days"]
                    for meal in day["meals"]
                    if meal["title"] == "Audit Restore Soup"
                ]
                self.assertTrue(planned)
            finally:
                stop_server(server_b, thread_b)

    def test_performance_gates_full_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            from chow_chart.service import Hearth

            hearth = Hearth(tmp)
            try:
                total = hearth.conn.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]
                self.assertGreaterEqual(total, 600)
                # Warm up FTS and state.
                hearth.search_recipes(q="chicken", limit=20)
                results = hearth.search_recipes(q="", limit=1)
                self.assertGreaterEqual(results["total"], 600)

                started = time.perf_counter()
                for _ in range(5):
                    hearth.search_recipes(
                        q="chicken",
                        cuisine="Thai",
                        diet=["high_protein"],
                        max_time="45",
                        limit=20,
                    )
                search_ms = (time.perf_counter() - started) / 5 * 1000
                self.assertLess(search_ms, 50.0, f"multi-facet FTS search took {search_ms:.1f}ms")

                # Weekly plan generation: place one catalog recipe per day for the week.
                ids = [item["id"] for item in hearth.search_recipes(q="", limit=7)["items"]]
                start, _end = hearth._week_bounds()
                from datetime import date, timedelta

                days = [(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(7)]
                started = time.perf_counter()
                for day, recipe_id in zip(days, ids):
                    hearth.plan_meal(recipe_id, day, "dinner", 2, 0)
                state_started = time.perf_counter()
                state = hearth.state()
                state_ms = (time.perf_counter() - state_started) * 1000
                plan_ms = (time.perf_counter() - started) * 1000
                self.assertEqual(len(state["week"]["days"]), 7)
                self.assertLess(plan_ms, 250.0, f"weekly plan generation took {plan_ms:.1f}ms")
                self.assertLess(state_ms, 250.0, f"state generation took {state_ms:.1f}ms")
            finally:
                hearth.close()

    def test_cross_file_audit_fixes(self):
        # MediaEngine connections use the same lock-safe pragmas as the kitchen.
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chow-chart.db"
            conn = connect(db_path)
            conn.close()
            engine = MediaEngine(tmp)
            c = engine._connect()
            try:
                self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(c.execute("PRAGMA synchronous").fetchone()[0], 1)
                self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertGreaterEqual(c.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            finally:
                c.close()

        # CLI aliases and help stay clean.
        for module in ("chow_chart.media_pipeline", "chow_chart.bulk_import", "chow_chart"):
            result = subprocess.run(
                [sys.executable, "-m", module, "--help"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(result.returncode, 0, module)
            self.assertIn("--data-dir", result.stdout, module)

        # Offline replay defers state updates while a modal or active input is open.
        offline = (ROOT / "web/js/offline.js").read_text(encoding="utf-8")
        self.assertIn("interactionBusy", offline)
        self.assertIn("applyOfflineState", offline)
        self.assertIn("pendingOfflineState", offline)

        # Installed-wheel nutrition reference lookup includes share/chow-chart/data.
        nutrition_src = (ROOT / "chow_chart/nutrition.py").read_text(encoding="utf-8")
        self.assertIn('"share" / "chow-chart" / "data" / "ingredient_ref.json"', nutrition_src)


if __name__ == "__main__":
    unittest.main()
