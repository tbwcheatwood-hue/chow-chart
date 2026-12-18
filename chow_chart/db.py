"""SQLite schema. One file is the pantry, the week, and the list."""

from __future__ import annotations

import hashlib
import re
import shutil
import sqlite3
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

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

CREATE TABLE IF NOT EXISTS idempotency (
  key TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  target TEXT NOT NULL,
  event_id TEXT,
  created_at TEXT NOT NULL
);
"""


# Version 1 is the schema above. Version 2 adds catalog columns and the FTS index.
# Version 3 adds recipe photo metadata, store/staples tables, price overrides and settings.
# Later versions append steps. Nothing here drops a table or deletes a kitchen row.
LATEST_VERSION = 3

# Columns added in version 2. Each is nullable or has a default so version 1 rows survive.
_RECIPE_V2_COLUMNS = (
    ("slug", "TEXT"),
    ("source_type", "TEXT NOT NULL DEFAULT 'user'"),
    ("content_hash", "TEXT"),
    ("cuisine", "TEXT"),
    ("meal_type", "TEXT"),
    ("dietary_tags", "TEXT"),
    ("equipment", "TEXT"),
    ("prep_minutes", "INTEGER"),
    ("cook_minutes", "INTEGER"),
    ("total_minutes", "INTEGER"),
    ("difficulty", "TEXT"),
    ("cost_tier", "TEXT"),
    ("season", "TEXT"),
    ("main_protein", "TEXT"),
    ("storage_notes", "TEXT"),
    ("is_archived", "INTEGER NOT NULL DEFAULT 0"),
    ("description", "TEXT"),
)

_FTS_SELECT = """
SELECT
  recipes.rowid,
  recipes.title,
  COALESCE(recipes.description, recipes.summary, ''),
  COALESCE(recipes.cuisine, ''),
  COALESCE(recipes.tags, ''),
  COALESCE((
    SELECT group_concat(label, ' ')
    FROM (
      SELECT COALESCE(ing.name, ri.raw_text) AS label
      FROM recipe_ingredients AS ri
      LEFT JOIN ingredients AS ing ON ing.id = ri.ingredient_id
      WHERE ri.recipe_id = recipes.id
      ORDER BY ri.sort_index, ri.id
    )
  ), '')
FROM recipes
"""


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 0:
        _backup_before_migration(path)
    conn = sqlite3.connect(path, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.create_function("chow_rank", 1, _catalog_rank, deterministic=True)
    _apply_pragmas(conn)
    _migrate(conn)
    _ensure_indexes(conn)
    _sync_ready_catalog(conn)
    return conn


def _catalog_rank(value) -> int:
    """Stable per-recipe shuffle key so the default library mixes cuisines and meal types."""
    digest = hashlib.blake2b(str(value).encode("utf-8"), digest_size=4, person=b"chow-mix-v1").digest()
    return int.from_bytes(digest, "big")


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")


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


BACKUP_KEEP = 5
_BACKUP_RE = re.compile(r"^\d+(?:-\d+)?$")


def pre_migration_backups(path: Path) -> list[Path]:
    """Automatic migration backups, oldest first. Sidecar WAL files are ignored."""
    path = Path(path)
    prefix = f"{path.name}.pre-migrate-"
    found = []
    for item in path.parent.glob(f"{path.name}.pre-migrate-*"):
        suffix = item.name[len(prefix):]
        if item.is_file() and _BACKUP_RE.fullmatch(suffix):
            found.append((tuple(int(part) for part in suffix.split("-")), item))
    return [item for _order, item in sorted(found, key=lambda pair: pair[0])]


def _prune_backups(path: Path, keep: int = BACKUP_KEEP) -> None:
    backups = pre_migration_backups(path)
    for old in backups[:-keep] if keep > 0 else backups:
        old.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm"):
            Path(f"{old}{suffix}").unlink(missing_ok=True)


def rollback_database(path: Path, backup: Path | None = None) -> Path:
    """Put a pre-migration backup back as the live database. Stop the app first."""
    path = Path(path)
    if backup is not None:
        chosen = Path(backup)
    else:
        backups = pre_migration_backups(path)
        chosen = backups[-1] if backups else None
    if chosen is None:
        raise FileNotFoundError("No automatic pre-migration backup was found.")
    if not chosen.is_file():
        raise FileNotFoundError(f"Backup not found: {chosen}")
    if not chosen.read_bytes().startswith(b"SQLite format 3"):
        raise ValueError("That backup is not a SQLite database.")
    tmp = path.with_suffix(".rollback")
    shutil.copy2(chosen, tmp)
    probe = sqlite3.connect(tmp)
    try:
        row = probe.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            raise ValueError("That backup did not pass an integrity check.")
    except sqlite3.DatabaseError as exc:
        raise ValueError("That backup could not be read.") from exc
    finally:
        probe.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    tmp.replace(path)
    return chosen


def _backup_database(path: Path, version: int) -> Path:
    """Copy the database beside itself before a migration changes the header."""
    existing = [
        tuple(int(part) for part in item.name[len(f"{path.name}.pre-migrate-"):].split("-"))
        for item in pre_migration_backups(path)
    ]
    matching = [order[1] if len(order) > 1 else 1 for order in existing if order[0] == version]
    if matching:
        dest = path.with_name(f"{path.name}.pre-migrate-{version}-{max(matching) + 1}")
    else:
        dest = path.with_name(f"{path.name}.pre-migrate-{version}")
    shutil.copy2(path, dest)
    for suffix in ("-wal", "-shm"):
        source = Path(f"{path}{suffix}")
        if source.is_file():
            side = Path(f"{dest}{suffix}")
            if not side.exists():
                shutil.copy2(source, side)
    _prune_backups(path)
    return dest


def _peek_user_version(path: Path) -> int | None:
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        peek = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        return None
    try:
        row = peek.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return None
    finally:
        peek.close()


def _backup_before_migration(path: Path) -> None:
    """Copy a kitchen older than the current schema, using the same backup helper as version 0."""
    if _is_legacy_schema(path):
        _backup_database(path, 0)
        return
    version = _peek_user_version(path)
    if version is None or version <= 0 or version >= LATEST_VERSION:
        return
    _backup_database(path, version)


def _migrate(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version >= LATEST_VERSION:
        return
    if version < 1:
        # CREATE IF NOT EXISTS only. Existing rows stay where they are.
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        version = 1
    if version < 2:
        _migrate_v2(conn)
        version = 2
    if version < 3:
        _migrate_v3(conn)


def _migrate_v2(conn: sqlite3.Connection) -> None:
    present = {row[1] for row in conn.execute("PRAGMA table_info(recipes)")}
    for name, declaration in _RECIPE_V2_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE recipes ADD COLUMN {name} {declaration}")
    # Original rows stay source_type 'user'. Slug, description, and total time are filled in.
    conn.execute(
        """UPDATE recipes SET
            slug = COALESCE(slug, id),
            description = COALESCE(description, summary),
            total_minutes = COALESCE(total_minutes, minutes)"""
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS recipes_slug ON recipes(slug) WHERE slug IS NOT NULL"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS recipes_meal_type ON recipes(meal_type)")
    conn.execute("CREATE INDEX IF NOT EXISTS recipes_cuisine ON recipes(cuisine)")
    conn.execute("CREATE INDEX IF NOT EXISTS recipes_total_minutes ON recipes(total_minutes)")
    conn.execute("CREATE INDEX IF NOT EXISTS recipes_main_protein ON recipes(main_protein)")
    conn.execute("CREATE INDEX IF NOT EXISTS ingredients_name ON ingredients(name)")
    _create_recipe_fts(conn)
    _install_fts_triggers(conn)
    rebuild_recipe_fts(conn)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()


_RECIPE_V3_COLUMNS = (
    ("photo_source", "TEXT"),
    ("photo_attribution", "TEXT"),
    ("photo_license", "TEXT"),
    ("photo_updated_at", "TEXT"),
)


def _migrate_v3(conn: sqlite3.Connection) -> None:
    present = {row[1] for row in conn.execute("PRAGMA table_info(recipes)")}
    for name, declaration in _RECIPE_V3_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE recipes ADD COLUMN {name} {declaration}")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS store_profiles (
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          kind TEXT NOT NULL DEFAULT 'Supermarket',
          aisle_tags TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS aisle_store (
          aisle TEXT PRIMARY KEY,
          store_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS item_store (
          shop_item_id TEXT PRIMARY KEY,
          store_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS pantry_staples (
          ingredient_id TEXT PRIMARY KEY,
          min_qty REAL NOT NULL DEFAULT 0,
          unit TEXT NOT NULL DEFAULT 'each',
          store_id TEXT,
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ingredient_price_overrides (
          ingredient TEXT PRIMARY KEY,
          usd_per_unit REAL NOT NULL,
          unit TEXT,
          updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS app_settings (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );
        """
    )
    conn.execute("PRAGMA user_version = 3")
    conn.commit()


# Hot filter and join columns. Created idempotently on every connect so a kitchen
# migrated before these existed gains them without bumping the schema version.
_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS recipe_ingredients_recipe ON recipe_ingredients(recipe_id)",
    "CREATE INDEX IF NOT EXISTS recipe_ingredients_ingredient ON recipe_ingredients(ingredient_id)",
    "CREATE INDEX IF NOT EXISTS lots_ingredient_active ON lots(ingredient_id, active)",
    "CREATE INDEX IF NOT EXISTS lots_location ON lots(location)",
    "CREATE INDEX IF NOT EXISTS meals_day_slot ON meals(day, slot)",
    "CREATE INDEX IF NOT EXISTS meals_recipe ON meals(recipe_id)",
    "CREATE INDEX IF NOT EXISTS portions_source ON portions(source_meal_id)",
    "CREATE INDEX IF NOT EXISTS shop_items_origin_aisle ON shop_items(origin, aisle)",
    "CREATE INDEX IF NOT EXISTS receipts_shop_item ON receipts(shop_item_id)",
    "CREATE INDEX IF NOT EXISTS aliases_ingredient ON aliases(ingredient_id)",
    """CREATE TABLE IF NOT EXISTS idempotency (
        key TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        target TEXT NOT NULL,
        event_id TEXT,
        created_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS events_kind ON events(kind, created_at)",
)


def _ensure_indexes(conn: sqlite3.Connection) -> None:
    for statement in _INDEX_STATEMENTS:
        try:
            conn.execute(statement)
        except sqlite3.OperationalError:
            # A legacy kitchen may be missing a table; CREATE IF NOT EXISTS above
            # still runs for every table that is present.
            continue
    conn.commit()


def _create_recipe_fts(conn: sqlite3.Connection) -> None:
    try:
        conn.execute(
            """CREATE VIRTUAL TABLE IF NOT EXISTS recipes_fts USING fts5(
                title, description, cuisine, tags, ingredients,
                content='',
                contentless_delete=1,
                tokenize='unicode61'
            )"""
        )
    except sqlite3.OperationalError as exc:
        detail = str(exc).lower()
        if "fts5" in detail or "no such module" in detail or "contentless_delete" in detail:
            raise RuntimeError(
                "SQLite FTS5 is not available in this Python build. "
                "C.H.O.W. Chart needs FTS5 with contentless_delete to index recipes."
            ) from exc
        raise


def _fts_refresh(recipe_id_sql: str) -> str:
    return f"""
        DELETE FROM recipes_fts WHERE rowid = (SELECT rowid FROM recipes WHERE id = {recipe_id_sql});
        INSERT INTO recipes_fts(rowid, title, description, cuisine, tags, ingredients)
        {_FTS_SELECT}
        WHERE recipes.id = {recipe_id_sql};
    """


def _install_fts_triggers(conn: sqlite3.Connection) -> None:
    statements = (
        f"""CREATE TRIGGER IF NOT EXISTS recipes_fts_ai AFTER INSERT ON recipes BEGIN
            {_fts_refresh("new.id")}
        END""",
        f"""CREATE TRIGGER IF NOT EXISTS recipes_fts_au AFTER UPDATE ON recipes BEGIN
            {_fts_refresh("new.id")}
        END""",
        """CREATE TRIGGER IF NOT EXISTS recipes_fts_bd BEFORE DELETE ON recipes BEGIN
            DELETE FROM recipes_fts WHERE rowid = old.rowid;
        END""",
        f"""CREATE TRIGGER IF NOT EXISTS recipe_ingredients_fts_ai AFTER INSERT ON recipe_ingredients BEGIN
            {_fts_refresh("new.recipe_id")}
        END""",
        f"""CREATE TRIGGER IF NOT EXISTS recipe_ingredients_fts_ad AFTER DELETE ON recipe_ingredients BEGIN
            {_fts_refresh("old.recipe_id")}
        END""",
        f"""CREATE TRIGGER IF NOT EXISTS recipe_ingredients_fts_au AFTER UPDATE ON recipe_ingredients BEGIN
            {_fts_refresh("old.recipe_id")}
            {_fts_refresh("new.recipe_id")}
        END""",
    )
    for statement in statements:
        conn.execute(statement)


def rebuild_recipe_fts(conn: sqlite3.Connection) -> None:
    """Replace every FTS row from the current recipes and their ingredient names."""
    conn.execute("DELETE FROM recipes_fts")
    conn.execute(
        "INSERT INTO recipes_fts(rowid, title, description, cuisine, tags, ingredients) " + _FTS_SELECT
    )


def _sync_ready_catalog(conn: sqlite3.Connection) -> None:
    """Pick up catalog files once a kitchen has already been seeded. A first launch seeds inside the caller."""
    try:
        row = conn.execute("SELECT value FROM meta WHERE key = 'initialized'").fetchone()
    except sqlite3.Error:
        return
    if row is None or row[0] != "1":
        return
    from .seed import sync_catalog

    sync_catalog(conn)
    conn.commit()
