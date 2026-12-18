import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.server import make_server  # noqa: E402


class HttpTests(unittest.TestCase):
    def test_state_and_page_come_from_the_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = make_server(Path(tmp), "127.0.0.1", 0)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as page:
                    html = page.read().decode("utf-8")
                self.assertIn("C.H.O.W. Chart", html)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state") as api:
                    state = json.load(api)
                self.assertEqual(state["today_view"]["recommendation"]["title"], "Lemon chickpea skillet")
                self.assertTrue(state["sample"])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
