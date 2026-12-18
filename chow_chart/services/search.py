"""Recipe search that tolerates a kitchen whose catalog columns are not migrated yet."""

from __future__ import annotations

import json
import re
import sqlite3

_STAPLES = {"water", "salt", "black pepper", "pepper", "oil", "olive oil"}
_TOKEN = re.compile(r"[\w]+", re.UNICODE)
_PAGE_DEFAULT = 40
_PAGE_MAX = 100


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return set()
    return {row[1] for row in rows}


def table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def search_recipes(
    conn: sqlite3.Connection,
    *,
    q: str = "",
    meal_type: str = "",
    cuisine: str = "",
    diet: str = "",
    equipment: str = "",
    max_time=None,
    difficulty: str = "",
    cost_tier: str = "",
    protein: str = "",
    pantry_match=0,
    sort: str = "",
    page=1,
    limit=_PAGE_DEFAULT,
) -> dict:
    """Return one page of recipes plus facet counts. Missing columns are skipped."""
    cols = table_columns(conn, "recipes")
    page_n = max(1, _as_int(page, 1))
    limit_n = min(_PAGE_MAX, max(1, _as_int(limit, _PAGE_DEFAULT)))
    where, args, _text_note = _filters(
        conn,
        cols,
        q=q or "",
        meal_type=meal_type or "",
        cuisine=cuisine or "",
        diet=diet or "",
        equipment=equipment or "",
        max_time=max_time,
        difficulty=difficulty or "",
        cost_tier=cost_tier or "",
        protein=protein or "",
    )
    where_sql = " AND ".join(where) if where else "1=1"
    facets = _facet_payload(conn, cols, where_sql, args)
    filter_pantry = _flag(pantry_match)
    want_pantry_sort = _pantry_sort(pantry_match, sort) or filter_pantry
    selected = _select_list(cols)
    if want_pantry_sort:
        rows = conn.execute(f"SELECT {selected} FROM recipes WHERE {where_sql}", args).fetchall()
        scored = _attach_pantry(conn, rows, cols)
        if filter_pantry:
            scored = [pair for pair in scored if not pair[1]["missing"]]
        scored.sort(key=lambda pair: _pantry_key(pair[0], pair[1]))
        total = len(scored)
        pages = (total + limit_n - 1) // limit_n if total else 0
        start = (page_n - 1) * limit_n
        page_rows = scored[start : start + limit_n]
        items = [_item(row, cols, pantry) for row, pantry in page_rows]
    else:
        total = int(conn.execute(f"SELECT COUNT(*) FROM recipes WHERE {where_sql}", args).fetchone()[0])
        pages = (total + limit_n - 1) // limit_n if total else 0
        offset = (page_n - 1) * limit_n
        order = _order_sql(cols, sort)
        rows = conn.execute(
            f"SELECT {selected} FROM recipes WHERE {where_sql} ORDER BY {order} LIMIT ? OFFSET ?",
            (*args, limit_n, offset),
        ).fetchall()
        # A single page is cheap to score, so pantry travels with every item.
        items = [_item(row, cols, pantry) for row, pantry in _attach_pantry(conn, rows, cols)]
    return {
        "items": items,
        "total": total,
        "page": page_n,
        "pages": pages,
        "facets": facets,
    }


def recipe_facets(conn: sqlite3.Connection) -> dict:
    cols = table_columns(conn, "recipes")
    where, args, _note = _filters(conn, cols, q="", meal_type="", cuisine="", diet="", equipment="", max_time=None, difficulty="", cost_tier="", protein="")
    where_sql = " AND ".join(where) if where else "1=1"
    return _facet_payload(conn, cols, where_sql, args)


def _filters(conn, cols, **fields) -> tuple[list[str], list, str]:
    where: list[str] = []
    args: list = []
    if "is_archived" in cols:
        where.append("(is_archived IS NULL OR is_archived = 0)")
    text_note = "like"
    q = str(fields["q"]).strip()
    if q:
        fts_ids = _fts_ids(conn, q) if table_exists(conn, "recipes_fts") else None
        if fts_ids is not None:
            text_note = "fts"
            if not fts_ids:
                where.append("0")
            else:
                parts = []
                for start in range(0, len(fts_ids), 400):
                    chunk = fts_ids[start : start + 400]
                    parts.append("id IN (" + ",".join("?" * len(chunk)) + ")")
                    args.extend(chunk)
                where.append("(" + " OR ".join(parts) + ")")
        else:
            needle = f"%{_like_escape(q.lower())}%"
            where.append("(LOWER(title) LIKE ? ESCAPE '\\' OR LOWER(summary) LIKE ? ESCAPE '\\')")
            args.extend([needle, needle])
    _eq(where, args, cols, "meal_type", fields["meal_type"], tokens=True)
    _eq(where, args, cols, "cuisine", fields["cuisine"], tokens=True)
    for diet_value in _values(fields["diet"]):
        _eq(where, args, cols, "dietary_tags", diet_value, tokens=True)
    for equipment_value in _values(fields["equipment"]):
        _eq(where, args, cols, "equipment", equipment_value, tokens=True)
    _eq(where, args, cols, "difficulty", fields["difficulty"], tokens=False)
    _eq(where, args, cols, "cost_tier", fields["cost_tier"], tokens=False)
    _eq(where, args, cols, "main_protein", fields["protein"], tokens=True)
    cap = _optional_int(fields["max_time"])
    if cap is not None and ("total_minutes" in cols or "minutes" in cols):
        if "total_minutes" in cols:
            where.append("(COALESCE(total_minutes, minutes) IS NOT NULL AND COALESCE(total_minutes, minutes) <= ?)")
        else:
            where.append("(minutes IS NOT NULL AND minutes <= ?)")
        args.append(cap)
    return where, args, text_note


def _values(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [item for item in raw if str(item or "").strip()]
    text = str(raw).strip()
    return [text] if text else []


def _eq(where: list[str], args: list, cols: set[str], column: str, raw, *, tokens: bool) -> None:
    if column not in cols:
        return
    value = str(raw or "").strip()
    if not value:
        return
    if not tokens:
        where.append(f"LOWER(TRIM({column})) = LOWER(?)")
        args.append(value)
        return
    where.append(
        "("
        f"LOWER(TRIM({column})) = LOWER(?)"
        f" OR INSTR(',' || REPLACE(REPLACE(LOWER({column}), ', ', ','), ';', ',') || ',', ',' || LOWER(?) || ',') > 0"
        f" OR INSTR(LOWER({column}), '\"' || LOWER(?) || '\"') > 0"
        ")"
    )
    args.extend([value, value, value])


def _fts_ids(conn: sqlite3.Connection, q: str) -> list[str] | None:
    match = _fts_expr(q)
    if not match:
        return []
    fts_cols = table_columns(conn, "recipes_fts")
    try:
        if "recipe_id" in fts_cols:
            rows = conn.execute(
                "SELECT recipe_id FROM recipes_fts WHERE recipes_fts MATCH ?",
                (match,),
            ).fetchall()
            return [row[0] for row in rows]
        if "id" in fts_cols:
            rows = conn.execute("SELECT id FROM recipes_fts WHERE recipes_fts MATCH ?", (match,)).fetchall()
            return [row[0] for row in rows]
        rows = conn.execute(
            """SELECT recipes.id
               FROM recipes
               JOIN recipes_fts ON recipes.rowid = recipes_fts.rowid
               WHERE recipes_fts MATCH ?""",
            (match,),
        ).fetchall()
        return [row[0] for row in rows]
    except sqlite3.Error:
        return None


_MAX_FTS_TOKENS = 32
_MAX_FTS_TOKEN_LEN = 64


def _fts_expr(q: str) -> str:
    """Build a safe FTS5 MATCH expression from user text.

    Only word tokens are kept, each wrapped in double quotes, so FTS5 operators
    (NEAR, *, -, parentheses, quotes) never reach the query parser. Token count
    and length are capped so a hostile query cannot build a huge expression.
    """
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in _TOKEN.findall(str(q or "")):
        token = raw[:_MAX_FTS_TOKEN_LEN]
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        tokens.append(token)
        if len(tokens) >= _MAX_FTS_TOKENS:
            break
    if not tokens:
        return ""
    return " AND ".join('"' + token.replace('"', "") + '"' for token in tokens)


def _like_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _select_list(cols: set[str]) -> str:
    wanted = [
        "id",
        "slug",
        "title",
        "summary",
        "description",
        "cuisine",
        "meal_type",
        "minutes",
        "total_minutes",
        "difficulty",
        "photo",
        "dietary_tags",
        "equipment",
        "main_protein",
    ]
    present = [name for name in wanted if name in cols or name in {"id", "title", "summary", "minutes", "photo"}]
    return ", ".join(present)


def _order_sql(cols: set[str], sort: str) -> str:
    kind = (sort or "").strip().lower()
    if kind in {"time", "minutes", "total_minutes"}:
        if "total_minutes" in cols:
            return "COALESCE(total_minutes, minutes), title COLLATE NOCASE, id"
        return "minutes, title COLLATE NOCASE, id"
    if kind == "cuisine" and "cuisine" in cols:
        return "cuisine COLLATE NOCASE, title COLLATE NOCASE, id"
    if kind == "difficulty" and "difficulty" in cols:
        return "difficulty COLLATE NOCASE, title COLLATE NOCASE, id"
    if kind == "title" or kind == "name":
        return "title COLLATE NOCASE, id"
    return "chow_rank(id), title COLLATE NOCASE, id"


def _pantry_sort(pantry_match, sort: str) -> bool:
    kind = (sort or "").strip().lower()
    if kind in {"pantry_match", "pantry"}:
        return True
    if kind:
        return False
    return _flag(pantry_match)


def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes"}


def _facet_payload(conn, cols: set[str], where_sql: str, args: list) -> dict:
    wanted = [name for name in ("cuisine", "equipment", "dietary_tags") if name in cols]
    counts = {"cuisine": {}, "equipment": {}, "dietary_tags": {}}
    if wanted:
        rows = conn.execute(f"SELECT {', '.join(wanted)} FROM recipes WHERE {where_sql}", args).fetchall()
        for row in rows:
            for name in wanted:
                for token in _split_values(row[name]):
                    bucket = counts[name]
                    bucket[token] = bucket.get(token, 0) + 1
    return {
        "cuisines": _facet_list(counts["cuisine"]),
        "equipment": _facet_list(counts["equipment"]),
        "dietary_tags": _facet_list(counts["dietary_tags"]),
    }


def _facet_list(counts: dict[str, int]) -> list[dict]:
    return [
        {"name": name, "count": count}
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _split_values(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        found = []
        for item in value:
            found.extend(_split_values(item))
        return found
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, list):
            return _split_values(data)
    parts = re.split(r"[,;|]", text)
    return [part.strip() for part in parts if part.strip()]


def _attach_pantry(conn, rows, cols: set[str]) -> list[tuple]:
    if not rows:
        return []
    ids = [row["id"] for row in rows]
    lines = _lines_for(conn, ids)
    on_hand = _on_hand(conn)
    names = {row[0]: row[1] for row in conn.execute("SELECT id, name FROM ingredients")}
    attached = []
    for row in rows:
        attached.append((row, _score_lines(lines.get(row["id"], []), names, on_hand)))
    return attached


def _lines_for(conn, ids: list[str]) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"""SELECT recipe_id, ingredient_id, raw_text, match_status, optional, sort_index
                FROM recipe_ingredients
                WHERE recipe_id IN ({marks})
                ORDER BY recipe_id, sort_index""",
            chunk,
        ).fetchall()
        for row in rows:
            grouped.setdefault(row["recipe_id"], []).append(row)
    return grouped


def _on_hand(conn) -> set[str]:
    found = set()
    for row in conn.execute("SELECT ingredient_id, quantity FROM lots WHERE active = 1"):
        quantity = row["quantity"]
        if quantity is None or quantity > 0:
            found.add(row["ingredient_id"])
    return found


def _score_lines(lines, names: dict[str, str], on_hand: set[str]) -> dict:
    seen = set()
    have = 0
    need = 0
    missing: list[str] = []
    for line in lines:
        if line["optional"]:
            continue
        ingredient_id = line["ingredient_id"]
        name = (names.get(ingredient_id) if ingredient_id else None) or line["raw_text"] or ""
        label = str(name).strip()
        if label.lower() in _STAPLES:
            continue
        key = ingredient_id or f"raw:{label.lower()}"
        if key in seen:
            continue
        seen.add(key)
        need += 1
        if ingredient_id and line["match_status"] == "confirmed" and ingredient_id in on_hand:
            have += 1
        else:
            missing.append(label or str(line["raw_text"] or "ingredient"))
    return {"have": have, "need": need, "missing": missing}


def _pantry_key(row, pantry: dict):
    need = pantry["need"] or 0
    ratio = (pantry["have"] / need) if need else 1.0
    return (len(pantry["missing"]), -ratio, str(row["title"]).lower(), row["id"])


def _item(row, cols: set[str], pantry: dict) -> dict:
    description = row["description"] if "description" in cols else None
    if not description:
        description = row["summary"]
    if "total_minutes" in cols and row["total_minutes"] is not None:
        total = row["total_minutes"]
    else:
        total = row["minutes"]
    return {
        "id": row["id"],
        "slug": row["slug"] if "slug" in cols else None,
        "title": row["title"],
        "description": description or "",
        "summary": row["summary"],
        "cuisine": row["cuisine"] if "cuisine" in cols else None,
        "meal_type": row["meal_type"] if "meal_type" in cols else None,
        "total_minutes": total,
        "difficulty": row["difficulty"] if "difficulty" in cols else None,
        "photo": row["photo"],
        "pantry": pantry,
    }


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _optional_int(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
