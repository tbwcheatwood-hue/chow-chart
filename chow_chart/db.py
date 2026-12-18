"""SQLite schema. One file is the pantry, the week, and the list."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = OFF;

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingredients (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  aisle TEXT NOT NULL DEFAULT 'Other',
  grams_per_ml REAL,
  grams_per_each REAL,
  created_by TEXT NOT NULL DEFAULT 'user'
);

CREATE TABLE IF NOT EXISTS ingredient_packages (
  ingredient_id TEXT NOT NULL,
  unit TEXT NOT NULL,
  grams REAL NOT NULL,
  PRIMARY KEY (ingredient_id, unit)
);

CREATE TABLE IF NOT EXISTS aliases (
  id TEXT PRIMARY KEY,
  ingredient_id TEXT NOT NULL,
  alias TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('confirmed', 'guessed'))
);
CREATE UNIQUE INDEX IF NOT EXISTS aliases_alias ON aliases(alias COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS lots (
  id TEXT PRIMARY KEY,
  ingredient_id TEXT NOT NULL,
  location TEXT NOT NULL CHECK (location IN ('fridge', 'freezer', 'cupboard')),
  quantity REAL,
  unit TEXT NOT NULL,
  certainty TEXT NOT NULL CHECK (certainty IN ('known', 'estimate', 'unknown')),
  use_first INTEGER NOT NULL DEFAULT 0,
  label TEXT,
  acquired_on TEXT,
  pack_date TEXT,
  note TEXT,
  sample INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recipes (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  spoken TEXT NOT NULL,
  summary TEXT NOT NULL,
  source_name TEXT NOT NULL,
  source_note TEXT NOT NULL,
  servings INTEGER NOT NULL,
  minutes INTEGER NOT NULL,
  steps_json TEXT NOT NULL,
  photo TEXT,
  photo_credit TEXT,
  photo_alt TEXT,
  tags TEXT NOT NULL DEFAULT '',
  created_by TEXT NOT NULL DEFAULT 'original',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recipe_ingredients (
  id TEXT PRIMARY KEY,
  recipe_id TEXT NOT NULL,
  ingredient_id TEXT,
  raw_text TEXT NOT NULL,
  quantity REAL,
  unit TEXT,
  match_status TEXT NOT NULL CHECK (match_status IN ('confirmed', 'unmatched')),
  optional INTEGER NOT NULL DEFAULT 0,
  sort_index INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meals (
  id TEXT PRIMARY KEY,
  recipe_id TEXT,
  title TEXT NOT NULL,
  spoken TEXT NOT NULL,
  day TEXT NOT NULL,
  slot TEXT NOT NULL CHECK (slot IN ('prep', 'breakfast', 'lunch', 'dinner')),
  sort_index INTEGER NOT NULL,
  servings REAL NOT NULL,
  leftover_servings REAL NOT NULL DEFAULT 0,
  consumes_portion_id TEXT,
  pinned INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK (status IN ('planned', 'cooked', 'skipped')),
  notes TEXT,
  conflict_note TEXT,
  cook_event_id TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS portions (
  id TEXT PRIMARY KEY,
  source_meal_id TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('projected', 'actual')),
  servings REAL NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('open', 'allocated', 'consumed', 'void')),
  allocated_meal_id TEXT,
  label TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shop_items (
  id TEXT PRIMARY KEY,
  origin TEXT NOT NULL CHECK (origin IN ('suggestion', 'manual')),
  ingredient_id TEXT,
  unit TEXT,
  label TEXT NOT NULL,
  aisle TEXT NOT NULL,
  amount_needed REAL,
  on_hand_note TEXT,
  causes_json TEXT NOT NULL DEFAULT '[]',
  checked INTEGER NOT NULL DEFAULT 0,
  package_note TEXT,
  sample_key TEXT,
  estimate INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS shop_suggestion_key
  ON shop_items(sample_key) WHERE origin = 'suggestion' AND sample_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  reversed_at TEXT,
  reverses_event_id TEXT
);

CREATE TABLE IF NOT EXISTS undo_plan (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  label TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts (
  id TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE,
  shop_item_id TEXT,
  ingredient_id TEXT NOT NULL,
  lot_id TEXT NOT NULL,
  quantity REAL NOT NULL,
  unit TEXT NOT NULL,
  created_at TEXT NOT NULL,
  reversed_at TEXT
);
"""


# Version 1 is the schema above. Later versions append steps; nothing here rewrites rows.
LATEST_VERSION = 1


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0 and _is_legacy_schema(path):
        _backup_database(path, 0)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    _apply_pragmas(conn)
    _migrate(conn)
    return conn


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = OFF")


def _is_legacy_schema(path: Path) -> bool:
    """True when this file is the original kitchen: meta exists and user_version is still 0."""
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        peek = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return False
    try:
        row = peek.execute("PRAGMA user_version").fetchone()
        version = int(row[0]) if row else 0
        if version != 0:
            return False
        found = peek.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
        ).fetchone()
        return found is not None
    except sqlite3.Error:
        return False
    finally:
        peek.close()


def _backup_database(path: Path, version: int) -> Path:
    """Copy the database beside itself before a migration changes the header."""
    dest = path.with_name(f"{path.name}.pre-migrate-{version}")
    index = 2
    while dest.exists():
        dest = path.with_name(f"{path.name}.pre-migrate-{version}-{index}")
        index += 1
    shutil.copy2(path, dest)
    for suffix in ("-wal", "-shm"):
        source = Path(f"{path}{suffix}")
        if source.is_file():
            side = Path(f"{dest}{suffix}")
            if not side.exists():
                shutil.copy2(source, side)
    return dest


def _migrate(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version >= LATEST_VERSION:
        return
    if version < 1:
        # CREATE IF NOT EXISTS only. Existing rows stay where they are.
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
