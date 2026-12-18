"""Static and Node-backed regression tests for frontend contracts and safety."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
JS = WEB / "js"
PKG = ROOT / "chow_chart"


class FrontendStandardsTests(unittest.TestCase):
    def test_every_script_passes_node_syntax_check(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        files = sorted(JS.glob("*.js")) + sorted(WEB.glob("*.js"))
        self.assertTrue(files)
        for path in files:
            result = subprocess.run(
                [node, "--check", str(path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, f"{path.name}: {result.stderr}")

    def test_index_head_paints_saved_theme_before_stylesheet(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        head = html.split("</head>", 1)[0]
        self.assertIn("chow-theme", head)
        self.assertIn("data-theme", head)
        script_at = head.find("localStorage.getItem")
        css_at = head.find('href="styles.css"')
        self.assertGreater(script_at, -1)
        self.assertGreater(css_at, -1)
        self.assertLess(script_at, css_at, "theme must be applied before the stylesheet loads")
        for asset in ("styles.css", "print.css", "js/main.js"):
            self.assertIn(asset, html)
            self.assertTrue((WEB / asset).is_file(), asset)

    def test_dark_mode_contrast_rules_and_print_overrides_exist(self):
        css = (WEB / "styles.css").read_text(encoding="utf-8")
        self.assertIn('[data-theme="dark"]', css)
        self.assertIn('html[data-theme="dark"] { background: #15130f; }', css)
        self.assertIn('[data-theme="dark"] .recipe-search-card input', css)
        self.assertIn('[data-theme="dark"] .topbar', css)
        print_css = (WEB / "print.css").read_text(encoding="utf-8")
        self.assertIn("@media print", print_css)
        self.assertIn('html[data-theme="dark"] body *', print_css)
        self.assertIn("background-color: transparent !important", print_css)
        self.assertRegex(print_css, r"\.week-side\s*\{\s*display:\s*block\s*!important;")
        for selector in (".phone-qr-backdrop", ".phone-qr-trigger", ".meal-plan-toolbar", ".modal", ".media-panel"):
            self.assertIn(selector, print_css, selector)

    def test_untrusted_values_are_escaped_in_html_templates(self):
        shop = (JS / "shop.js").read_text(encoding="utf-8")
        self.assertIn('value="${esc(item.amount_needed ?? "")}"', shop)
        self.assertNotIn('value="${item.amount_needed ||', shop)
        pantry = (JS / "pantry.js").read_text(encoding="utf-8")
        self.assertIn('value="${esc(lot.quantity ?? "")}"', pantry)
        self.assertNotIn('value="${lot.quantity ??', pantry)
        for name in ("ai_souschef.js", "nutrition_ui.js"):
            source = (JS / name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", source, f"{name} should build DOM with textContent")
        ai = (JS / "ai_souschef.js").read_text(encoding="utf-8")
        self.assertIn("Array.isArray(data.substitutions)", ai)
        phone = (JS / "phone_qr.js").read_text(encoding="utf-8")
        self.assertIn("textContent", phone)
        self.assertNotIn("warningEl.innerHTML", phone)
        self.assertNotIn("errorEl.innerHTML", phone)

    def test_phone_qr_svg_sanitizer_and_view_routing(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        source = (JS / "phone_qr.js").read_text(encoding="utf-8")
        self.assertIn("export function isSafeQrSvg", source)
        self.assertIn("isSafeQrSvg(svg)", source)
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "phone_qr.mjs"
            module.write_text(source.replace('"./api.js"', '"./api.mjs"'), encoding="utf-8")
            script = Path(tmp) / "check.mjs"
            script.write_text(
                f"""
import {{ getInitialViewFromUrl, isSafeQrSvg }} from {module.as_uri()!r};
const ok = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 33 33"><rect width="33" height="33" fill="#FFFFFF"/></svg>';
const bad = [
  '<svg><script>alert(1)</script></svg>',
  '<svg onload="alert(1)"></svg>',
  '<svg><foreignObject></foreignObject></svg>',
  '<svg><a href="javascript:alert(1)"></a></svg>',
  '<img src="x">',
];
if (!isSafeQrSvg(ok)) throw new Error('safe svg rejected');
for (const item of bad) if (isSafeQrSvg(item)) throw new Error('unsafe svg accepted: ' + item);
const cases = [
  ['?view=meal-plan', 'today'],
  ['?view=today', 'today'],
  ['?view=shop', 'shop'],
  ['?view=week', 'week'],
  ['#shop', 'shop'],
  ['#view=meal-plan', 'today'],
  ['', null],
  ['?view=bogus', null],
];
for (const [search, expected] of cases) {{
  const hashAt = search.indexOf('#');
  const value = getInitialViewFromUrl(hashAt >= 0 ? {{ search: '', hash: search }} : {{ search, hash: '' }});
  if (value !== expected) throw new Error(search + ' -> ' + value + ' expected ' + expected);
}}
""",
                encoding="utf-8",
            )
            result = subprocess.run(
                [node, str(script)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_cook_mode_cleans_up_resources_and_handles_wake_lock_races(self):
        source = (JS / "cook_mode.js").read_text(encoding="utf-8")
        self.assertIn("clearInterval(state.ticker)", source)
        self.assertIn('removeEventListener("keydown", onKeyDown)', source)
        self.assertIn('removeEventListener("visibilitychange", onVisibilityChange)', source)
        self.assertIn("const currentState = state;", source)
        self.assertIn("state !== currentState", source)
        self.assertIn("if (wakeLock === lock) wakeLock = null;", source)
        self.assertIn("closing.close()", source)
        self.assertIn('new CustomEvent("chow:error"', source)
        self.assertNotIn("console.error(error)", source)
        self.assertIn("catch(() => {})", source)

    def test_sse_refresh_defers_while_user_is_interacting(self):
        source = (JS / "main.js").read_text(encoding="utf-8")
        self.assertIn("function interactionBusy()", source)
        self.assertIn('classList.contains("cook-mode-open")', source)
        self.assertIn('classList.contains("drawer-open")', source)
        self.assertIn(".phone-qr-backdrop", source)
        self.assertIn("pendingStateRefresh", source)
        self.assertIn("retryStateRefreshWhileBusy", source)
        self.assertIn('addEventListener("chow:error"', source)
        self.assertNotIn(".catch(() => {});\n}\n\nrefreshLan", source)

    def test_frontend_api_prefixes_have_backend_routes(self):
        backend = "\n".join(path.read_text(encoding="utf-8") for path in PKG.rglob("*.py"))
        used = set()
        for path in JS.glob("*.js"):
            text = path.read_text(encoding="utf-8")
            for match in re.findall(r"/api/([A-Za-z0-9_-]+)", text):
                used.add(match)
        self.assertTrue(used)
        # Every top-level API namespace used by the browser must appear in the Python backend.
        missing = sorted(prefix for prefix in used if prefix not in backend)
        self.assertEqual(missing, [], f"frontend calls unknown API namespaces: {missing}")
        for route in ("phone-qr", "shop/checkout", "staples/add-low", "nutrition/prices", "week/nutrition"):
            self.assertIn(route.split("/")[0], backend, route)
        server = (PKG / "server.py").read_text(encoding="utf-8")
        self.assertIn('["phone-qr"]', server)
        self.assertIn('["shop", "checkout"]', server)
        self.assertIn('["nutrition", "prices"]', server)
        self.assertIn('["week", "nutrition"]', server)

    def test_today_and_week_escape_server_strings(self):
        for name in ("today.js", "week.js", "shop.js", "pantry.js", "recipes.js", "media_ui.js"):
            source = (JS / name).read_text(encoding="utf-8")
            for line_no, line in enumerate(source.splitlines(), 1):
                if "innerHTML" not in line:
                    continue
                # Template lines that interpolate raw user/server fields must not skip esc().
                for var in ("alert.action", "alert.title", "alert.message", "meal.title", "item.label"):
                    if f"${{{var}}}" in line:
                        self.fail(f"{name}:{line_no} interpolates {var} without esc()")

    def test_phone_qr_white_frame_and_contrast_in_dark_mode(self):
        source = (JS / "phone_qr.js").read_text(encoding="utf-8")
        self.assertIn("background: #ffffff", source)
        self.assertIn("padding: 12px", source)
        self.assertIn("background: #4c5a34", source)
        self.assertIn("color: #ffffff", source)


if __name__ == "__main__":
    unittest.main()
