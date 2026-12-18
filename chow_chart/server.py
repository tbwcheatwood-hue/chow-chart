"""Local HTTP server. The browser is a view; the database remains the record."""

from __future__ import annotations

import email
import json
import math
import mimetypes
import re
import select
import socket
import sys
from email import policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from .photos import MAX_PHOTO_BYTES, safe_name, upload_file
from .service import Hearth, HearthError


def _web_root() -> Path:
    checkout = Path(__file__).resolve().parents[1] / "web"
    if (checkout / "index.html").is_file():
        return checkout
    installed = Path(sys.prefix) / "share" / "chow-chart" / "web"
    if (installed / "index.html").is_file():
        return installed
    return checkout


WEB = _web_root()
MAX_JSON = 2_000_000
MAX_BACKUP = 40_000_000
MAX_PHOTO = MAX_PHOTO_BYTES
_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_ASSET_SUFFIXES = {
    ".css",
    ".js",
    ".mjs",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".eot",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".ico",
    ".svg",
}
_MISSING = {"missing_lot", "missing_recipe", "missing_meal", "missing_portion", "missing_event", "missing_item", "missing_ingredient", "bad_path", "missing"}
_CONFLICT = {"portion_taken", "pinned", "already_cooked", "conflict"}


def _status_for(code: str) -> int:
    if code == "too_large":
        return 413
    if code == "bad_method":
        return 405
    if code in _CONFLICT:
        return 409
    if code in _MISSING:
        return 404
    return 400


def _decode_path(path: str) -> str:
    decoded = path
    for _ in range(5):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    return decoded


def _unsafe_path(path: str) -> bool:
    if "\\" in path or "\x00" in path:
        return True
    return any(part in {".", ".."} for part in path.split("/"))


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    opaque = etag.strip().strip('"')
    for part in header.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token.strip('"') == opaque:
            return True
    return False


class HearthHandler(BaseHTTPRequestHandler):
    hearth: Hearth

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def _method_not_allowed(self) -> None:
        self._send(405, {"error": {"code": "bad_method", "message": "That method is not allowed."}})

    def _dispatch(self) -> None:
        from .lan import admit

        if not admit(self):
            return
        path = _decode_path(urlparse(self.path).path)
        try:
            if _unsafe_path(path):
                if path.startswith("/api/") or path == "/api":
                    raise HearthError("bad_path", "That action does not exist.")
                self._send(404, {"error": {"code": "missing", "message": "Not found."}})
                return
            if self.command == "GET" and path.startswith("/media/recipes/"):
                self._serve_media(path)
            elif path.startswith("/api/") or path == "/api":
                self._api(path)
                if self.command in ("POST", "PUT"):
                    self._publish(path)
            else:
                if self.command != "GET":
                    raise HearthError("bad_method", "That method is not allowed.")
                self._static(path)
        except HearthError as exc:
            with self.hearth.lock:
                self.hearth.conn.rollback()
            self._send(_status_for(exc.code), {"error": {"code": exc.code, "message": exc.message}})
        except Exception:  # noqa: BLE001 — never leak a traceback through the API
            with self.hearth.lock:
                self.hearth.conn.rollback()
            self._send(500, {"error": {"code": "server", "message": "The server could not complete that request."}})

    def _require_token(self, value: str) -> str:
        if not _TOKEN.fullmatch(value) or ".." in value or "/" in value or "\\" in value:
            raise HearthError("bad_path", "That action does not exist.")
        return value

    def _body(self, limit: int = MAX_JSON) -> bytes:
        raw_length = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise HearthError("bad_json", "The request was not valid JSON.") from exc
        if length < 0:
            raise HearthError("bad_json", "The request was not valid JSON.")
        if length > limit:
            raise HearthError("too_large", "That upload is too large.")
        return self.rfile.read(length) if length else b""

    def _json(self) -> dict:
        raw = self._body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HearthError("bad_json", "The request was not valid JSON.") from exc
        if not isinstance(data, dict):
            raise HearthError("bad_json", "The request must be a JSON object.")
        return data

    def _send(
        self,
        status: int,
        payload,
        content_type: str = "application/json; charset=utf-8",
        *,
        cache_control: str = "no-store",
        etag: str | None = None,
    ) -> None:
        if isinstance(payload, (dict, list)):
            data = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            data = payload.encode("utf-8")
        else:
            data = payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()
        if status != 304:
            self.wfile.write(data)

    def _image_bytes(self) -> bytes:
        ctype = self.headers.get("Content-Type") or ""
        if ctype.lower().startswith("multipart/"):
            raw = self._body(MAX_PHOTO + 65_536)
            return _multipart_image(raw, ctype)
        return self._body(MAX_PHOTO)

    def _serve_media(self, path: str) -> None:
        name = path[len("/media/recipes/"):]
        if "/" in name or "\\" in name or not safe_name(name):
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        root = (self.hearth.home / "media" / "recipes").resolve()
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        if not target.is_file():
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        data = target.read_bytes()
        mime = "image/webp" if target.suffix.lower() == ".webp" else (mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        stat = target.stat()
        etag = f'"{stat.st_size:x}-{stat.st_mtime_ns:x}"'
        cache = "public, max-age=86400"
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            self._send(304, b"", mime, cache_control=cache, etag=etag)
            return
        self._send(200, data, mime, cache_control=cache, etag=etag)

    def _sse_client_gone(self) -> bool:
        """True when the SSE client has closed its socket."""
        sock = getattr(self, "connection", None)
        if sock is None:
            return False
        try:
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            return sock.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def _serve_events(self) -> None:
        from .events import BUS

        stop_event = getattr(self.server, "_chow_stop", None)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
            return
        try:
            for chunk in BUS.stream(
                heartbeat_seconds=15.0,
                stop_event=stop_event,
                is_disconnected=self._sse_client_gone,
            ):
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.close_connection = True

    def _publish(self, path: str) -> None:
        from .events import emit

        if path.startswith("/api/ai") or path.startswith("/api/settings") or path.startswith("/api/auth"):
            return
        if path.startswith("/api/media") or "/photo/" in path:
            emit("media_progress", {"path": path})
        if path.startswith("/api/shop") or path.startswith("/api/staples") or path.startswith("/api/stores"):
            emit("shopping_updated", {"path": path})
        if path == "/api/shop/checkout" or path.startswith("/api/cook"):
            emit("pantry_updated", {"path": path})
        elif path.startswith("/api/pantry") and not path.startswith("/api/pantry/quick"):
            emit("pantry_updated", {"path": path})
        if path.startswith("/api/recipes"):
            emit("recipe_updated", {"path": path})
        if (
            path.startswith("/api/plan")
            or path.startswith("/api/week")
            or path.startswith("/api/meals")
            or path.startswith("/api/cook")
            or path.startswith("/api/undo")
            or path.startswith("/api/portions")
            or path.startswith("/api/events/")
            or path.startswith("/api/exclusions")
        ):
            emit("week_updated", {"path": path})

    def _serve_upload(self, name: str) -> None:
        if not safe_name(name):
            raise HearthError("bad_path", "That action does not exist.")
        path = upload_file(self.hearth.home, name)
        if not path.is_file():
            raise HearthError("missing", "That file is not in this kitchen.")
        suffix = path.suffix.lower()
        if suffix in {".jpg", ".jpeg"}:
            mime = "image/jpeg"
        elif suffix == ".webp":
            mime = "image/webp"
        elif suffix == ".png":
            mime = "image/png"
        else:
            mime = "application/octet-stream"
        self._send(200, path.read_bytes(), mime)

    def _api(self, path: str) -> None:
        hearth = self.hearth
        parts = [part for part in path.split("/") if part]
        # ["api", ...]
        tail = parts[1:]
        if self.command == "GET" and len(tail) == 2 and tail[0] == "uploads":
            self._serve_upload(tail[1])
            return
        for part in tail:
            self._require_token(part)
        if self.command == "GET" and tail == ["state"]:
            self._send(200, hearth.state())
            return
        if self.command == "GET" and tail == ["export"]:
            self._send(200, hearth.export_document())
            return
        if self.command == "GET" and tail == ["backup"]:
            dest = hearth.home / "chow-chart-backup.sqlite"
            hearth.backup_to(dest)
            data = dest.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="chow-chart-backup.sqlite"')
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if self.command == "GET" and tail == ["events"]:
            self._serve_events()
            return
        if self.command == "GET" and tail == ["phone-qr"]:
            from .qr_code import handle_phone_qr

            handle_phone_qr(self)
            return
        if self.command == "GET" and tail == ["recipes", "facets"]:
            self._send(200, hearth.recipe_facets())
            return
        if self.command == "GET" and tail == ["media", "status"]:
            self._send(200, hearth.media_status())
            return
        if self.command == "GET" and tail == ["prep", "week"]:
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)
            day = (query.get("day") or [""])[0] or None
            self._send(200, hearth.prep_week(day))
            return
        if self.command == "GET" and tail == ["staples"]:
            self._send(200, hearth.stores_payload())
            return
        if self.command == "GET" and tail == ["stores"]:
            self._send(200, hearth.stores_payload())
            return
        if self.command == "GET" and tail == ["nutrition", "prices"]:
            self._send(200, hearth.price_overrides())
            return
        if self.command == "GET" and tail == ["week", "nutrition"]:
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)
            start = (query.get("start") or [""])[0] or None
            end = (query.get("end") or [""])[0] or None
            self._send(200, hearth.week_nutrition_payload(start, end))
            return
        if self.command == "GET" and tail == ["settings"]:
            self._send(200, hearth.settings())
            return
        if self.command == "GET" and tail == ["ai", "status"]:
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)
            data = {k: (query.get(k) or [""])[0] for k in ("url", "model")}
            self._send(200, hearth.ai_status(data))
            return
        if self.command == "GET" and len(tail) == 3 and tail[0] == "recipes" and tail[2] == "nutrition":
            self._send(200, hearth.recipe_nutrition(tail[1]))
            return
        if self.command == "GET" and tail == ["recipes"]:
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)

            def _one(name: str) -> str:
                return (query.get(name) or [""])[0]

            self._send(
                200,
                hearth.search_recipes(
                    q=_one("q"),
                    meal_type=_one("meal_type"),
                    cuisine=_one("cuisine"),
                    diet=query.get("diet", []),
                    equipment=query.get("equipment", []),
                    max_time=_one("max_time"),
                    difficulty=_one("difficulty"),
                    cost_tier=_one("cost_tier"),
                    protein=_one("protein"),
                    pantry_match=_one("pantry_match"),
                    sort=_one("sort"),
                    page=_one("page") or 1,
                    limit=_one("limit") or 40,
                ),
            )
            return
        if self.command == "GET" and len(tail) == 2 and tail[0] == "recipes":
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)
            raw_servings = (query.get("servings") or [""])[0]
            servings = None
            if raw_servings != "":
                try:
                    servings = float(raw_servings)
                except ValueError as exc:
                    raise HearthError("bad_query", "Servings must be a number.") from exc
                if not math.isfinite(servings) or servings <= 0:
                    raise HearthError("bad_query", "Servings must be greater than zero.")
            recipe = hearth.recipe_view(tail[1])
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            if servings is not None:
                recipe = {**recipe, "scaled": hearth.scaled_recipe(tail[1], servings)}
            self._send(200, recipe)
            return
        if self.command not in ("POST", "PUT"):
            raise HearthError("bad_method", "That action does not exist.")
        if tail == ["restore"]:
            raw = self._body(MAX_BACKUP)
            if self.headers.get("X-CHOW-Restore") != "replace":
                raise HearthError("confirm", "Restoring replaces this profile. Send the confirm header from the restore button.")
            self._send(200, hearth.restore_bytes(raw))
            return
        if len(tail) == 4 and tail[0] == "recipes" and tail[2] == "photo" and tail[3] in {"generate", "fetch"}:
            if self.command != "POST":
                raise HearthError("bad_method", "That action does not exist.")
            data = self._json()
            self._send(200, hearth.media_recipe_photo(tail[1], tail[3]))
            return
        if len(tail) == 3 and tail[0] == "recipes" and tail[2] == "photo":
            self._send(200, hearth.set_recipe_photo(tail[1], self._image_bytes()))
            return
        data = self._json()

        def required(name: str) -> str:
            value = data.get(name)
            if not isinstance(value, str) or not value.strip():
                raise HearthError("bad_request", f"{name} is required.")
            return value

        if self.command == "PUT" or tail in (
            ["media", "backfill"],
            ["media", "cancel"],
            ["staples"],
            ["staples", "add-low"],
            ["stores"],
            ["nutrition", "prices"],
            ["settings"],
            ["shop", "checkout"],
            ["ai", "substitute"],
            ["ai", "remix"],
            ["ai", "cleanup"],
        ):
            if tail == ["media", "backfill"]:
                self._send(200, hearth.media_backfill(data))
            elif tail == ["media", "cancel"]:
                self._send(200, hearth.media_cancel())
            elif tail == ["staples", "add-low"]:
                self._send(200, hearth.add_low_staples(data.get("store_id") if isinstance(data.get("store_id"), str) else None))
            elif tail == ["staples"]:
                if data.get("add_low"):
                    self._send(200, hearth.add_low_staples(data.get("store_id") if isinstance(data.get("store_id"), str) else None))
                elif data.get("remove") or data.get("delete"):
                    ingredient_id = data.get("ingredient_id") or data.get("delete") or data.get("ingredient")
                    if not isinstance(ingredient_id, str) or not ingredient_id.strip():
                        raise HearthError("bad_request", "ingredient_id is required.")
                    self._send(200, hearth.delete_staple(ingredient_id.strip()))
                else:
                    self._send(200, hearth.save_staple(data))
            elif tail == ["stores"]:
                if data.get("delete"):
                    self._send(200, hearth.delete_store(required("delete")))
                elif data.get("store_id") is not None and data.get("aisle") and not data.get("name"):
                    store_id = data.get("store_id")
                    self._send(200, hearth.tag_aisle_store(required("aisle"), store_id if isinstance(store_id, str) and store_id.strip() else None))
                else:
                    self._send(200, hearth.save_store(data))
            elif tail == ["nutrition", "prices"]:
                self._send(200, hearth.save_price_override(data))
            elif tail == ["settings"]:
                self._send(200, hearth.update_settings(data))
            elif tail == ["shop", "checkout"]:
                location = data.get("location") if isinstance(data.get("location"), str) and data.get("location").strip() else None
                now = data.get("now") if isinstance(data.get("now"), str) else None
                self._send(200, hearth.shop_checkout(location, now))
            elif tail == ["ai", "substitute"]:
                self._send(200, hearth.ai_substitute(data))
            elif tail == ["ai", "remix"]:
                self._send(200, hearth.ai_remix(data))
            elif tail == ["ai", "cleanup"]:
                self._send(200, hearth.ai_cleanup(data))
            else:
                raise HearthError("bad_method", "That action does not exist.")
            return
        if tail == ["pantry", "quick"]:
            self._send(200, hearth.quick_add(data.get("line", "")))
        elif tail == ["pantry", "lots"] and len(tail) == 2:
            self._send(200, hearth.add_lot(**{k: data[k] for k in data if k in {"name", "ingredient_id", "quantity", "unit", "location", "certainty", "use_first"}}))
        elif len(tail) == 4 and tail[:2] == ["pantry", "lots"] and tail[3] == "use-up":
            self._send(200, hearth.use_up(tail[2]))
        elif len(tail) == 4 and tail[:2] == ["pantry", "lots"] and tail[3] == "move":
            self._send(200, hearth.move_lot(tail[2], data.get("location", "")))
        elif len(tail) == 3 and tail[:2] == ["pantry", "lots"]:
            self._send(200, hearth.update_lot(tail[2], **data))
        elif tail == ["plan"]:
            self._send(200, hearth.plan_meal(
                required("recipe_id"),
                required("day"),
                data.get("slot", "dinner"),
                data.get("servings"),
                data.get("leftover_servings") or 0,
                data.get("leftover_day"),
                data.get("leftover_slot", "lunch"),
            ))
        elif tail == ["plan", "preview"]:
            self._send(200, hearth.preview_move(required("meal_id"), required("day"), required("slot"), data.get("before_meal_id")))
        elif tail == ["plan", "apply"]:
            self._send(200, hearth.apply_move(required("meal_id"), required("day"), required("slot"), data.get("before_meal_id")))
        elif tail == ["undo"]:
            self._send(200, hearth.undo())
        elif len(tail) == 2 and tail[0] == "meals":
            self._send(200, hearth.update_meal(tail[1], **data))
        elif len(tail) == 3 and tail[0] == "portions" and tail[2] == "assign":
            self._send(200, hearth.assign_portion(tail[1], required("day"), data.get("slot", "lunch")))
        elif tail == ["cook", "preview"]:
            self._send(200, hearth.preview_cook(required("meal_id")))
        elif tail == ["cook"]:
            self._send(200, hearth.cook(
                required("meal_id"),
                data.get("lines") if data.get("lines") is not None else [],
                data.get("leftover_servings"),
                data.get("idempotency_key"),
            ))
        elif len(tail) == 3 and tail[0] == "events" and tail[2] == "reverse":
            self._send(200, hearth.reverse_event(tail[1]))
        elif tail == ["shop"]:
            self._send(200, hearth.add_manual(data.get("label", ""), data.get("aisle", "Other"), data.get("amount"), data.get("unit")))
        elif len(tail) == 3 and tail[0] == "shop" and tail[2] == "check":
            self._send(200, hearth.check_shop(tail[1], data.get("checked", False)))
        elif len(tail) == 3 and tail[0] == "shop" and tail[2] == "package":
            self._send(200, hearth.set_package_note(tail[1], data.get("note", "")))
        elif tail == ["shop", "receive"]:
            self._send(200, hearth.receive(
                quantity=data.get("quantity"),
                unit=data.get("unit"),
                idempotency_key=data.get("idempotency_key"),
                ingredient_id=data.get("ingredient_id"),
                name=data.get("name"),
                shop_item_id=data.get("shop_item_id"),
                location=data.get("location", "fridge"),
            ))
        elif tail == ["import"]:
            self._send(200, hearth.import_document(data))
        elif tail == ["recipes", "import"]:
            self._send(200, hearth.preview_import(str(data.get("source") or ""), str(data.get("body") or ""), data.get("url") if isinstance(data.get("url"), str) else None))
        elif tail == ["recipes"]:
            minutes = data.get("minutes")
            servings = data.get("servings")
            if servings in (None, ""):
                servings = 1
            if minutes in (None, ""):
                minutes = 20
            if isinstance(servings, bool) or not isinstance(servings, (int, float)) or int(servings) != servings:
                raise HearthError("bad_request", "Servings must be a whole number.")
            if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or int(minutes) != minutes or minutes < 0:
                raise HearthError("bad_request", "Minutes must be a whole number.")
            self._send(200, hearth.add_recipe(
                required("title"),
                int(servings),
                int(minutes),
                data.get("lines") if data.get("lines") is not None else [],
                data.get("steps"),
                source_name=data.get("source_name") if isinstance(data.get("source_name"), str) else None,
                source_note=data.get("source_note") if isinstance(data.get("source_note"), str) else None,
                summary=data.get("summary") if isinstance(data.get("summary"), str) else None,
            ))
        elif tail == ["week"]:
            self._send(200, hearth.set_week(required("start")))
        elif tail == ["exclusions"]:
            self._send(200, hearth.set_exclusion(required("ingredient_id"), data.get("excluded", True)))
        elif tail == ["sample", "clear"]:
            self._send(200, hearth.clear_sample())
        else:
            raise HearthError("bad_path", "That action does not exist.")

    def _static(self, path: str) -> None:
        rel = "index.html" if path in {"", "/"} else path.lstrip("/")
        root = WEB.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        if not target.is_file():
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        data = target.read_bytes()
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".woff2":
            mime = "font/woff2"
        if target.name == "sw.js":
            self._send(200, data, mime, cache_control="no-cache")
            return
        if target.suffix.lower() in _ASSET_SUFFIXES:
            stat = target.stat()
            etag = f'"{stat.st_size:x}-{stat.st_mtime_ns:x}"'
            cache = "public, max-age=86400"
            if _etag_matches(self.headers.get("If-None-Match"), etag):
                self._send(304, b"", mime, cache_control=cache, etag=etag)
                return
            self._send(200, data, mime, cache_control=cache, etag=etag)
            return
        self._send(200, data, mime)


def _multipart_image(body: bytes, content_type: str) -> bytes:
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8", errors="replace")
    message = email.message_from_bytes(header + body, policy=policy.default)
    fallback = None
    for part in message.walk():
        if part.get_content_maintype() == "multipart":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        disposition = part.get_content_disposition()
        filename = part.get_filename()
        if filename or (part.get_content_type() or "").startswith("image/") or disposition == "attachment":
            return payload
        if fallback is None and disposition == "form-data":
            fallback = payload
    if fallback:
        return fallback
    raise HearthError("bad_photo", "Choose a JPEG, PNG, or WebP image.")


class ChowHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def shutdown(self) -> None:
        stop = getattr(self, "_chow_stop", None)
        if stop is not None:
            stop.set()
        super().shutdown()

    def server_close(self) -> None:
        stop = getattr(self, "_chow_stop", None)
        if stop is not None:
            stop.set()
        super().server_close()
        hearth = getattr(self, "hearth", None)
        if hearth is not None:
            with hearth.lock:
                hearth.close()


def make_server(home: Path, host: str = "127.0.0.1", port: int = 8766) -> ThreadingHTTPServer:
    hearth = Hearth(home)
    handler = type("BoundHandler", (HearthHandler,), {"hearth": hearth})
    server = ChowHTTPServer((host, port), handler)
    server.hearth = hearth  # type: ignore[attr-defined]
    import threading

    server._chow_lock = threading.Lock()  # type: ignore[attr-defined]
    server._chow_sessions = {}  # type: ignore[attr-defined]
    server._chow_failures = {}  # type: ignore[attr-defined]
    server._chow_stop = threading.Event()  # type: ignore[attr-defined]
    return server
