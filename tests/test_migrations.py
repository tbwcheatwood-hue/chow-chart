"""A kitchen created before user_version keeps its rows."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.db import SCHEMA, connect  # noqa: E402


class MigrationTests(unittest.TestCase):
    def test_original_schema_is_kept_and_advanced_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chow-chart.db"
            raw = sqlite3.connect(path)
            raw.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            raw.execute("INSERT INTO meta (key, value) VALUES ('initialized', 'kept')")
            raw.execute("PRAGMA user_version = 0")
            raw.commit()
            raw.close()

            conn = connect(path)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                kept = conn.execute("SELECT value FROM meta WHERE key = 'initialized'").fetchone()[0]
            finally:
                conn.close()

            self.assertEqual(version, 2)
            self.assertEqual(kept, "kept")
            self.assertTrue(list(Path(tmp).glob("chow-chart.db.pre-migrate-0*")))

    def test_version_one_database_gains_recipe_fields_without_losing_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chow-chart.db"
            raw = sqlite3.connect(path)
            raw.executescript(SCHEMA)
            raw.execute("PRAGMA user_version = 1")
            raw.execute(
                """INSERT INTO recipes (
                    id, title, spoken, summary, source_name, source_note, servings, minutes,
                    steps_json, tags, created_by, created_at
                ) VALUES (
                    'recipe-skillet', 'Lemon chickpea skillet', 'The skillet', 'A single pan',
                    'Kitchen', 'Note', 2, 25, '[]', 'dinner,pan', 'original', 't'
                )"""
            )
            raw.execute(
                "INSERT INTO ingredients (id, name, aisle) VALUES ('spinach', 'spinach', 'Produce')"
            )
            raw.execute(
                """INSERT INTO recipe_ingredients (
                    id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                ) VALUES (
                    'recipe-skillet-l0', 'recipe-skillet', 'spinach', '150 g spinach', 150, 'g', 'confirmed', 0, 0
                )"""
            )
            raw.commit()
            raw.close()

            conn = connect(path)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                row = conn.execute("SELECT * FROM recipes WHERE id = 'recipe-skillet'").fetchone()
                hit = conn.execute(
                    "SELECT rowid FROM recipes_fts WHERE recipes_fts MATCH 'spinach'"
                ).fetchone()
            finally:
                conn.close()

            self.assertEqual(version, 2)
            self.assertEqual(row["title"], "Lemon chickpea skillet")
            self.assertEqual(row["slug"], "recipe-skillet")
            self.assertEqual(row["description"], "A single pan")
            self.assertEqual(row["total_minutes"], 25)
            self.assertEqual(row["minutes"], 25)
            self.assertEqual(row["source_type"], "user")
            self.assertEqual(row["is_archived"], 0)
            self.assertIsNotNone(hit)
            self.assertTrue(list(Path(tmp).glob("chow-chart.db.pre-migrate-1*")))

    def test_current_version_database_reopens_without_new_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chow-chart.db"
            conn = connect(path)
            conn.execute(
                """INSERT INTO ingredients (id, name, aisle, created_by)
                   VALUES ('audit-salt', 'audit salt', 'pantry', 'user')"""
            )
            conn.commit()
            conn.close()
            before = list(Path(tmp).glob("chow-chart.db.pre-migrate-*"))
            conn = connect(path)
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
                row = conn.execute("SELECT name FROM ingredients WHERE id = 'audit-salt'").fetchone()
                self.assertEqual(row["name"], "audit salt")
            finally:
                conn.close()
            self.assertEqual(list(Path(tmp).glob("chow-chart.db.pre-migrate-*")), before)


if __name__ == "__main__":
    unittest.main()
