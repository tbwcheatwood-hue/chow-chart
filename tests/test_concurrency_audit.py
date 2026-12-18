import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import events  # noqa: E402
from chow_chart.db import connect  # noqa: E402
from chow_chart.server import make_server  # noqa: E402


def call(port, path, body=None, headers=None, method=None, timeout=10):
    data = None
    if body is not None:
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
            raise AssertionError("SSE stream did not send the connected comment")
        chunk = sock.recv(4096)
        if not chunk:
            sock.close()
            raise AssertionError("SSE stream closed before connecting")
        data += chunk
    return sock, data.decode("utf-8", errors="replace")


def read_sse_until(sock, needle: bytes, timeout=5.0) -> bytes:
    sock.settimeout(timeout)
    data = b""
    deadline = time.monotonic() + timeout
    while needle not in data:
        if time.monotonic() > deadline:
            raise AssertionError(f"SSE stream did not deliver {needle!r}")
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class BusLifecycleTests(unittest.TestCase):
    def test_stop_event_and_disconnect_cleanup(self):
        bus = events.EventBus()
        stop = threading.Event()
        stream = bus.stream(heartbeat_seconds=30.0, stop_event=stop)
        self.assertEqual(next(stream), ": connected\n\n")
        self.assertEqual(bus.listener_count(), 1)
        stop.set()
        started = time.monotonic()
        with self.assertRaises(StopIteration):
            next(stream)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(bus.listener_count(), 0)

        closed = {"value": False}
        stream = bus.stream(heartbeat_seconds=30.0, is_disconnected=lambda: closed["value"])
        self.assertEqual(next(stream), ": connected\n\n")
        closed["value"] = True
        with self.assertRaises(StopIteration):
            next(stream)
        self.assertEqual(bus.listener_count(), 0)

    def test_long_heartbeat_still_wakes_for_disconnect(self):
        bus = events.EventBus()
        closed = {"value": False}
        stream = bus.stream(heartbeat_seconds=60.0, is_disconnected=lambda: closed["value"])
        next(stream)
        thread = threading.Thread(target=lambda: (time.sleep(0.15), closed.__setitem__("value", True)))
        thread.start()
        started = time.monotonic()
        # The generator must notice the disconnect on a slice boundary, not wait 60s.
        with self.assertRaises(StopIteration):
            while True:
                next(stream)
        thread.join()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(bus.listener_count(), 0)

    def test_slow_client_evicted_without_blocking_publishers(self):
        bus = events.EventBus(max_queue_size=3)
        slow = bus.subscribe(maxsize=2)
        fast = bus.subscribe(maxsize=20)
        for index in range(10):
            self.assertEqual(bus.publish("media_progress", {"n": index}), 2 if index < 2 else 1)
        self.assertFalse(slow.alive)
        self.assertEqual(bus.listener_count(), 1)
        items = []
        while True:
            item = fast.next_event(timeout=0.01)
            if not item:
                break
            items.append(item[1]["n"])
        self.assertEqual(items, list(range(10)))
        bus.close()
        self.assertEqual(bus.listener_count(), 0)


class SqlitePragmaTests(unittest.TestCase):
    def test_every_connection_has_wal_normal_foreign_keys_and_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "kitchen.db")
            try:
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 1)  # NORMAL
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertGreaterEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
            finally:
                conn.close()


class ServerConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server = make_server(Path(self.tmp.name), "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_server_is_threaded_and_sse_clients_do_not_block(self):
        self.assertIsInstance(self.server, ThreadingHTTPServer)
        self.assertTrue(self.server.daemon_threads)
        baseline = events.BUS.listener_count()
        sock, text = open_sse(self.port)
        try:
            self.assertIn("text/event-stream", text)
            self.assertIn("no-cache", text)
            self.assertIn("no-transform", text)
            self.assertIn("X-Accel-Buffering: no", text)
            self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline + 1))
            # A normal API request answers while the SSE client stays connected.
            status, _headers, raw = call(self.port, "/api/state", timeout=5)
            self.assertEqual(status, 200)
            self.assertIn("today_view", json.loads(raw))
            status, _headers, _raw = call(self.port, "/api/shop", {"label": "sse probe", "aisle": "Other"})
            self.assertEqual(status, 200)
            stream = read_sse_until(sock, b"shopping_updated")
            self.assertIn(b"event: shopping_updated", stream)
        finally:
            sock.close()
        # Disconnect is noticed quickly and the queue is removed.
        self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline, timeout=3.0))

    def test_concurrent_reads_writes_and_two_sse_clients(self):
        baseline = events.BUS.listener_count()
        clients = [open_sse(self.port) for _ in range(2)]
        try:
            self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline + 2))
            failures = []
            lock = threading.Lock()

            def worker(index):
                try:
                    for step in range(6):
                        calls = [
                            ("GET", "/api/state", None),
                            ("GET", "/api/recipes?q=" + urllib.parse.quote("chicken or tofu AND (") + "&limit=5", None),
                            ("GET", "/api/prep/week", None),
                            ("GET", "/api/week/nutrition", None),
                            ("GET", "/api/recipes/recipe-skillet/nutrition", None),
                            ("POST", "/api/shop", {"label": f"audit item {index}-{step}", "aisle": "Other"}),
                            ("POST", "/api/pantry/quick", {"line": f"audit herb {index}-{step} 1 g cupboard"}),
                            ("GET", "/api/staples", None),
                        ]
                        method, path, body = calls[(index + step) % len(calls)]
                        status, _headers, raw = call(self.port, path, body, method=method)
                        if status != 200:
                            raise AssertionError(f"{method} {path} -> {status} {raw[:200]!r}")
                        text = raw.decode("utf-8", errors="replace").lower()
                        if "database is locked" in text or "operationalerror" in text:
                            raise AssertionError(f"lock error on {path}: {text[:200]}")
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        failures.append(f"worker {index}: {exc}")

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
                self.assertFalse(thread.is_alive(), "request worker deadlocked")
            self.assertEqual(failures, [])

            # Both SSE clients receive mutation events while all work ran.
            status, _headers, _raw = call(self.port, "/api/shop", {"label": "broadcast marker", "aisle": "Other"})
            self.assertEqual(status, 200)
            for sock, _text in clients:
                stream = read_sse_until(sock, b"shopping_updated")
                self.assertIn(b"event: shopping_updated", stream)
        finally:
            for sock, _text in clients:
                sock.close()
        self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline, timeout=3.0))

    def test_malformed_fts_queries_return_results_not_500(self):
        bad_queries = [
            '"',
            '"unclosed',
            "AND OR NOT",
            "NEAR(",
            "foo* -bar +baz",
            "(title:chicken)",
            "chicken:",
            "^",
            "%_[]{}",
            '"" AND ""',
            "a" * 2000,
            "'; DROP TABLE recipes; --",
        ]
        for query in bad_queries:
            path = "/api/recipes?q=" + urllib.parse.quote(query) + "&limit=3"
            status, _headers, raw = call(self.port, path)
            self.assertEqual(status, 200, query[:40])
            payload = json.loads(raw)
            self.assertIsInstance(payload, dict, query[:40])

    def test_shutdown_closes_live_sse_promptly(self):
        baseline = events.BUS.listener_count()
        sock, _text = open_sse(self.port)
        try:
            self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline + 1))
            started = time.monotonic()
            self.server.shutdown()
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertTrue(wait_for(lambda: events.BUS.listener_count() == baseline, timeout=2.0))
        finally:
            sock.close()
        # tearDown calls shutdown/server_close again; they must be idempotent enough.
        self.server.server_close()
        self.server = make_server(Path(self.tmp.name), "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()


if __name__ == "__main__":
    unittest.main()
