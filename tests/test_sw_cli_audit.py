"""Regression tests for service worker cache boundaries, offline queue, CLI, and packaging."""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


class ServiceWorkerAuditTests(unittest.TestCase):
    def test_shell_precaches_every_module_and_stylesheet(self):
        sw = (WEB / "sw.js").read_text(encoding="utf-8")
        shell_block = sw.split("const SHELL = [", 1)[1].split("];", 1)[0]
        shell = set(re.findall(r'"([^"]+)"', shell_block))
        for path in (WEB / "js").glob("*.js"):
            self.assertIn(f"/js/{path.name}", shell, path.name)
        for asset in ("/styles.css", "/print.css", "/index.html", "/manifest.json", "/sw.js"):
            if asset == "/sw.js":
                continue
            self.assertIn(asset, shell)
        manifest = json.loads((WEB / "manifest.json").read_text(encoding="utf-8"))
        for icon in manifest["icons"]:
            self.assertIn(f"/{icon['src']}", shell, icon["src"])
            self.assertTrue((WEB / icon["src"]).is_file(), icon["src"])
        for url in shell:
            if url == "/":
                continue
            self.assertTrue((WEB / url.lstrip("/")).is_file(), url)

    def test_dynamic_and_sensitive_routes_bypass_cache(self):
        sw = (WEB / "sw.js").read_text(encoding="utf-8")
        self.assertIn('url.searchParams.has("pair")', sw)
        self.assertIn('url.pathname.startsWith("/api/")', sw)
        self.assertIn('url.pathname === "/api/state"', sw)
        # To be explicit about the sensitive routes the bypass covers, all API paths
        # return before cache logic; assert the order places the bypass before caching.
        fetch_body = sw.split('self.addEventListener("fetch"', 1)[1]
        self.assertLess(fetch_body.index("bypassesCache(url)"), fetch_body.index("cacheFirst(request)"))
        self.assertGreater(fetch_body.rindex("networkFirst(request)"), fetch_body.index("bypassesCache(url)"))
        # Every API route shares the same bypass prefix, so SSE, phone QR, media,
        # local AI, checkout, staples, stores, and price endpoints never cache.
        self.assertIn("url.pathname.startsWith(\"/api/\")", sw)

    def test_only_successful_200_responses_are_cached(self):
        sw = (WEB / "sw.js").read_text(encoding="utf-8")
        self.assertGreaterEqual(sw.count("response.status === 200"), 2)
        self.assertNotIn("response.ok && response.type", sw)
        self.assertIn('response.type === "basic"', sw)


class OfflineQueueAuditTests(unittest.TestCase):
    def test_auth_expiry_pauses_and_quarantines_poison_items(self):
        source = (WEB / "js" / "offline.js").read_text(encoding="utf-8")
        self.assertIn("response.status === 401", source)
        self.assertIn("authPaused = true", source)
        self.assertIn("lan-pair-panel", source)
        self.assertIn("authPaused = false", source)
        self.assertIn("data-sync-resume", source)
        self.assertIn("Resume sync", source)
        self.assertIn("response.status >= 400 && response.status < 500", source)
        self.assertIn("held: true", source)
        self.assertIn("continue;", source)
        self.assertIn("changedDuringReplay", source)
        self.assertIn("await refreshState()", source)
        # Cook retries must reuse the queued idempotency key.
        self.assertIn("idempotency_key: body.idempotency_key || newRequestKey()", source)
        self.assertIn("if (replaying) return;", source)
        self.assertIn("if (!authPaused) replay();", source)


class PackagingCliAuditTests(unittest.TestCase):
    def _run(self, args, **kwargs):
        return subprocess.run(
            args,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            **kwargs,
        )

    def test_pyproject_and_manifest_include_runtime_data(self):
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        for needle in (
            "web/print.css",
            "web/js/*.js",
            "web/fonts/*.woff2",
            "web/icons/*",
            "web/photos/*",
            "data/ingredient_ref.json",
            "data/recipes/*.json",
            'chow_chart = ["data/*.json"]',
        ):
            self.assertIn(needle, pyproject, needle)
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("recursive-include data *.json", manifest)
        self.assertIn("recursive-include web *", manifest)
        self.assertTrue((ROOT / "data" / "ingredient_ref.json").is_file())
        self.assertTrue((ROOT / "web" / "print.css").is_file())
        self.assertTrue((ROOT / "packaging" / "chow-chart.service").is_file())

    def test_all_cli_entry_points_show_help_cleanly(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        for module in (
            "chow_chart",
            "chow_chart.media_pipeline",
            "chow_chart.validate_catalog",
            "chow_chart.bulk_import",
        ):
            result = self._run([sys.executable, "-m", module, "--help"], env=env)
            self.assertEqual(result.returncode, 0, f"{module}: {result.stderr}")
            self.assertIn("usage", result.stdout.lower(), module)
        main_help = self._run([sys.executable, "-m", "chow_chart", "--help"], env=env).stdout
        self.assertIn("--data-dir", main_help)
        self.assertIn("--home", main_help)
        media_help = self._run([sys.executable, "-m", "chow_chart.media_pipeline", "--help"], env=env).stdout
        self.assertIn("--home", media_help)
        self.assertIn("--provider", media_help)

    def test_shell_scripts_parse_and_pip_install_is_idempotent(self):
        scripts = [ROOT / "Launch-CHOW-Chart.sh", ROOT / "packaging" / "install-linux.sh"]
        for script in scripts:
            result = self._run(["bash", "-n", str(script)])
            self.assertEqual(result.returncode, 0, script.name)
            if os.access(script, os.X_OK):
                result = self._run(["sh", "-n", str(script)])
                self.assertEqual(result.returncode, 0, script.name)

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            fakebin = Path(tmp) / "fakebin"
            fakebin.mkdir(parents=True)
            pip_cmd = fakebin / "chow-chart"
            pip_cmd.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            pip_cmd.chmod(pip_cmd.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            (home / "Desktop").mkdir(parents=True)
            env = {"HOME": str(home), "PATH": f"{fakebin}:/usr/bin:/bin", "PYTHONPATH": str(ROOT)}
            install = ROOT / "packaging" / "install-linux.sh"
            first = self._run(["sh", str(install), "--pip"], env=env)
            self.assertEqual(first.returncode, 0, first.stderr)
            launcher = home / ".local" / "bin" / "chow-chart"
            self.assertTrue(launcher.is_file())
            self.assertTrue(os.access(launcher, os.X_OK))
            body = launcher.read_text(encoding="utf-8")
            self.assertIn(str(pip_cmd), body)
            desktop = home / ".local" / "share" / "applications" / "chow-chart.desktop"
            self.assertTrue(desktop.is_file())
            self.assertIn(f'Exec="{home / ".local" / "bin" / "chow-chart"}"', desktop.read_text(encoding="utf-8"))
            # A second run must not fail or corrupt the launcher.
            second = self._run(["sh", str(install), "--pip"], env=env)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(launcher.read_text(encoding="utf-8"), body)

        # Missing pip command fails clearly and does not write a desktop entry.
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
            result = self._run(["sh", str(ROOT / "packaging" / "install-linux.sh"), "--pip"], env=env)
            self.assertEqual(result.returncode, 1)
            self.assertIn("pip install --user", result.stderr)
            self.assertFalse((home / ".local" / "share" / "applications" / "chow-chart.desktop").exists())

    def test_readme_documents_the_real_features_and_flags(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in (
            "--host 0.0.0.0",
            "--pin",
            "--data-dir",
            "Open on Phone",
            "/api/phone-qr",
            "Resume sync",
            "media_pipeline",
            "Cook Mode",
            "/api/events",
            "ingredient_ref",
            "IndexedDB",
            "Ollama",
        ):
            self.assertIn(needle, readme, needle)


if __name__ == "__main__":
    unittest.main()
