"""A kitchen created before user_version keeps its rows."""

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart.db import connect  # noqa: E402


class MigrationTests(unittest.TestCase):
    def test_original_schema_is_marked_version_one_without_losing_rows(self):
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

            self.assertEqual(version, 1)
            self.assertEqual(kept, "kept")
            self.assertTrue(list(Path(tmp).glob("chow-chart.db.pre-migrate-0*")))


if __name__ == "__main__":
    unittest.main()
