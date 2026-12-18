"""Real Firefox smoke tests for the UI, PWA, offline queue, and mobile layout.

Uses geckodriver over its WebDriver HTTP API with only the standard library.
Skipped when Firefox or geckodriver is not installed.
"""

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.server import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _driver_path() -> str | None:
    found = shutil.which("geckodriver")
    if found:
        return found
    snap = Path("/snap/bin/geckodriver")
    if snap.is_file():
        return str(snap)
    return None


class WebDriver:
    def __init__(self, port: int, session_id: str):
        self.port = port
        self.session_id = session_id

    def call(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/session/{self.session_id}{path}",
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                return json.loads(response.read().decode("utf-8")).get("value")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AssertionError(f"WebDriver {method} {path} failed: {detail}") from exc

    def get(self, url: str) -> None:
        self.call("POST", "/url", {"url": url})

    def js(self, script: str, *args):
        return self.call("POST", "/execute/sync", {"script": script, "args": list(args)})

    def js_async(self, script: str, *args):
        return self.call("POST", "/execute/async", {"script": script, "args": list(args)})

    def wait(self, script: str, timeout: float = 10.0, *args):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                value = self.js(script, *args)
                if value:
                    return value
            except AssertionError as exc:
                last = exc
            time.sleep(0.1)
        raise AssertionError(f"Timed out waiting for: {script}\n{last or ''}")

    def click(self, selector: str) -> None:
        result = self.js(
            "const el = document.querySelector(arguments[0]); if (!el) return 'missing'; el.click(); return 'ok';",
            selector,
        )
        if result != "ok":
            raise AssertionError(f"Element not found: {selector}")

    def set_rect(self, width: int, height: int) -> None:
        self.call("POST", "/window/rect", {"width": width, "height": height, "x": 0, "y": 0})

    def set_viewport(self, width: int, height: int) -> bool:
        """Set an exact CSS viewport with WebDriver BiDi. Return False when only a window resize is possible."""
        websocket_url = getattr(self, "websocket_url", None)
        node = shutil.which("node")
        if websocket_url and node:
            script = """
            const ws = new WebSocket(process.argv[1]);
            const width = Number(process.argv[2]);
            const height = Number(process.argv[3]);
            const send = (id, method, params) => ws.send(JSON.stringify({ id, method, params }));
            ws.onopen = () => send(1, "browsingContext.getTree", {});
            ws.onmessage = (event) => {
              const message = JSON.parse(event.data);
              if (message.id === 1) {
                const context = message.result.contexts[0].context;
                send(2, "browsingContext.setViewport", { context, viewport: { width, height } });
              } else if (message.id === 2) {
                ws.close();
                process.exit(message.type === "success" ? 0 : 1);
              }
            };
            setTimeout(() => process.exit(2), 5000);
            """
            subprocess.run(
                [node, "-e", script, websocket_url, str(width), str(height)],
                check=True,
                capture_output=True,
                timeout=10,
            )
            return True
        self.set_rect(max(width, 500), height)
        return False


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        driver = _driver_path()
        firefox = shutil.which("firefox")
        if not driver or not firefox:
            raise unittest.SkipTest("Firefox and geckodriver are needed for browser tests")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.home = Path(cls.tmp.name) / "profile"
        cls.server = make_server(cls.home, "127.0.0.1", 0)
        cls.server_port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        cls.gecko_port = _free_port()
        cls.gecko = subprocess.Popen(
            [driver, "--port", str(cls.gecko_port), "--host", "127.0.0.1"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 12
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.gecko_port}/status", timeout=1)
                break
            except Exception:
                time.sleep(0.15)
        else:
            cls.gecko.terminate()
            cls.server.shutdown()
            cls.server.server_close()
            raise RuntimeError("geckodriver did not start")
        payload = {
            "capabilities": {
                "alwaysMatch": {
                    "browserName": "firefox",
                    "webSocketUrl": True,
                    "moz:firefoxOptions": {"args": ["-headless", "--width=1280", "--height=900"]},
                }
            }
        }
        request = urllib.request.Request(
            f"http://127.0.0.1:{cls.gecko_port}/session",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        data = json.loads(urllib.request.urlopen(request, timeout=40).read())
        cls.driver = WebDriver(cls.gecko_port, data["value"]["sessionId"])
        cls.driver.websocket_url = data["value"]["capabilities"].get("webSocketUrl")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.driver.call("DELETE", "")
        except Exception:
            pass
        cls.gecko.terminate()
        try:
            cls.gecko.wait(timeout=5)
        except Exception:
            cls.gecko.kill()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def open_app(self, path: str = "/"):
        self.driver.set_viewport(1280, 900)
        self.driver.get(f"http://127.0.0.1:{self.server_port}{path}")
        self.driver.wait("return !!document.querySelector('#sync-status') && document.querySelector('#view-today').children.length > 0")

    def test_accessibility_error_mapping_and_pwa_shell(self):
        self.open_app()
        info = self.driver.js_async(
            """
            const done = arguments[arguments.length - 1];
            const timer = setTimeout(() => done({ timeout: true }), 5000);
            if (!('serviceWorker' in navigator)) return done({ unsupported: true });
            navigator.serviceWorker.ready.then(async (registration) => {
              const keys = await caches.keys();
              clearTimeout(timer);
              done({ scope: registration.scope, active: !!registration.active, keys });
            }).catch((error) => {
              clearTimeout(timer);
              done({ error: String(error) });
            });
            """
        )
        self.assertFalse(info.get("unsupported"), info)
        self.assertFalse(info.get("timeout"), info)
        self.assertFalse(info.get("error"), info)
        self.assertTrue(info.get("active"))
        self.assertTrue(any(key.startswith("chow-chart-shell-") for key in info.get("keys", [])), info)

        message = self.driver.js(
            """
            const done = arguments[arguments.length - 1];
            return import('/js/store.js').then((mod) => {
              mod.showError({ code: 'auth', message: '' });
              const notice = document.querySelector('#app-notice');
              return [notice.hidden, notice.textContent];
            });
            """
        )
        self.assertFalse(message[0])
        self.assertIn("PIN", message[1])

        # Layout is free of horizontal overflow on a phone-sized screen.
        exact = self.driver.set_viewport(360, 800)
        if exact:
            self.driver.wait("return window.innerWidth === 360")
        else:
            # Firefox cannot shrink a normal window below 500 px without BiDi.
            self.driver.wait("return window.innerWidth <= 500")
        self.driver.click('[data-view="shop"]')
        self.driver.js(
            """
            const input = document.querySelector('#manual-label');
            input.value = 'Mobile test milk';
            document.querySelector('#manual-add').requestSubmit();
            """
        )
        self.driver.wait("return !!document.querySelector('.shop-item .shop-check')")
        sizes = self.driver.js(
            """
            const label = document.querySelector('.shop-item .shop-check');
            const box = label.getBoundingClientRect();
            return { w: box.width, h: box.height, scroll: document.documentElement.scrollWidth, inner: window.innerWidth };
            """
        )
        self.assertGreaterEqual(sizes["w"], 43.5)
        self.assertGreaterEqual(sizes["h"], 43.5)
        self.assertLessEqual(sizes["scroll"], sizes["inner"] + 1, sizes)

        self.driver.click('[data-view="recipes"]')
        self.driver.wait("return document.querySelectorAll('[data-open-recipe]').length > 0")
        recipes_width = self.driver.js(
            "return { scroll: document.documentElement.scrollWidth, inner: window.innerWidth };"
        )
        self.assertLessEqual(recipes_width["scroll"], recipes_width["inner"] + 1, recipes_width)

    def test_recipe_dialog_focus_escape_and_scroll_lock(self):
        self.open_app()
        self.driver.click('[data-view="recipes"]')
        self.driver.wait("return document.querySelectorAll('#recipe-list [data-open-recipe]').length > 0")
        self.driver.js(
            """
            const trigger = document.querySelector('#recipe-list [data-open-recipe]');
            window.__recipeTriggerId = trigger.dataset.openRecipe;
            trigger.focus();
            trigger.click();
            """
        )
        self.driver.wait("return !document.querySelector('#recipe-drawer-root').hidden")
        state = self.driver.js(
            """
            const detail = document.querySelector('#recipe-detail');
            return {
              role: detail.getAttribute('role'),
              modal: detail.getAttribute('aria-modal'),
              labelled: !!document.querySelector('#recipe-drawer-title'),
              active: document.activeElement && document.activeElement.id,
              locked: document.body.classList.contains('drawer-open'),
              overflow: getComputedStyle(document.body).overflow,
            };
            """
        )
        self.assertEqual(state["role"], "dialog")
        self.assertEqual(state["modal"], "true")
        self.assertTrue(state["labelled"])
        self.assertEqual(state["active"], "recipe-drawer-close")
        self.assertTrue(state["locked"])
        self.assertEqual(state["overflow"], "hidden")
        self.driver.js(
            "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));"
        )
        self.driver.wait("return document.querySelector('#recipe-drawer-root').hidden")
        after = self.driver.js(
            """
            const trigger = document.querySelector('#recipe-list [data-open-recipe]');
            return {
              locked: document.body.classList.contains('drawer-open'),
              same: !!document.activeElement && document.activeElement.dataset.openRecipe === window.__recipeTriggerId,
              triggerId: window.__recipeTriggerId,
              current: trigger ? trigger.dataset.openRecipe : null,
              active: document.activeElement ? [document.activeElement.tagName, document.activeElement.id, document.activeElement.dataset.openRecipe || null] : null,
            };
            """
        )
        self.assertFalse(after["locked"])
        self.assertTrue(after["same"], after)

    def _set_online(self, value: bool):
        self.driver.js(
            """
            if (!window.__fakeOnlineDefined) {
              Object.defineProperty(Navigator.prototype, 'onLine', {
                configurable: true,
                get() { return window.__fakeOnline; },
              });
              window.__fakeOnlineDefined = true;
            }
            window.__fakeOnline = arguments[0];
            window.dispatchEvent(new Event(arguments[0] ? 'online' : 'offline'));
            """,
            value,
        )

    def test_offline_queue_sync_panel_retry_and_delete(self):
        self.open_app()
        lot = self.driver.js(
            """
            const form = document.querySelector('form.lot-edit');
            if (!form) return null;
            const qty = form.querySelector('input[name="quantity"]');
            if (!qty || qty.disabled) return null;
            return { id: form.dataset.lot, raw: qty.value };
            """
        )
        self.assertIsNotNone(lot)
        original = float(lot["raw"])
        updated = original + 2
        self._set_online(False)
        self.driver.js(
            """
            const form = document.querySelector('form.lot-edit');
            const qty = form.querySelector('input[name="quantity"]');
            qty.value = String(arguments[0]);
            form.requestSubmit();
            """,
            updated,
        )
        self.driver.wait("return /saved, not sent/.test(document.querySelector('#sync-status').textContent)")
        queued = self.driver.js(
            """
            return new Promise((resolve) => {
              const request = indexedDB.open('chow-chart');
              request.onsuccess = () => {
                const db = request.result;
                const tx = db.transaction('outbox', 'readonly');
                const get = tx.objectStore('outbox').getAll();
                get.onsuccess = () => { db.close(); resolve(get.result.map((item) => ({ path: item.path, held: item.held }))); };
              };
            });
            """
        )
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["path"], f"/api/pantry/lots/{lot['id']}")
        self._set_online(True)
        self.driver.wait("return document.querySelector('#sync-status').textContent === 'On this device'")
        state = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{self.server_port}/api/state").read()
        )
        fridge = {item["id"]: item for item in state["pantry"]["fridge"]}
        self.assertAlmostEqual(float(fridge[lot["id"]]["quantity"]), updated, places=2)

        # Queue an invalid edit while offline. Replay must hold it and keep it visible.
        self._set_online(False)
        self.driver.js(
            """
            const form = document.querySelector('form.lot-edit');
            const qty = form.querySelector('input[name="quantity"]');
            qty.value = '-5';
            form.requestSubmit();
            """
        )
        self.driver.wait("return /saved, not sent/.test(document.querySelector('#sync-status').textContent)")
        self._set_online(True)
        self.driver.wait("return /need a look/.test(document.querySelector('#sync-status').textContent)", 10)
        self.driver.click("#sync-status")
        self.driver.wait("return !document.querySelector('#sync-panel').hidden")
        panel = self.driver.js(
            """
            return {
              expanded: document.querySelector('#sync-status').getAttribute('aria-expanded'),
              text: document.querySelector('#sync-list').textContent,
              retry: !!document.querySelector('[data-sync-retry]'),
              remove: !!document.querySelector('[data-sync-delete]'),
            };
            """
        )
        self.assertEqual(panel["expanded"], "true")
        self.assertIn("Needs a look", panel["text"])
        self.assertTrue(panel["retry"])
        self.assertTrue(panel["remove"])
        self.driver.click("[data-sync-delete]")
        self.driver.wait("return document.querySelector('#sync-status').textContent === 'On this device'")
        self.assertIn("Nothing is waiting", self.driver.js("return document.querySelector('#sync-panel-note').textContent"))


if __name__ == "__main__":
    unittest.main()
