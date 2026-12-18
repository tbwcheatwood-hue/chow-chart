"""Local HTTP server. The browser is a view; the database remains the record."""

from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .service import Hearth, HearthError

WEB = Path(__file__).resolve().parents[1] / "web"
MAX_JSON = 2_000_000
MAX_BACKUP = 40_000_000


class HearthHandler(BaseHTTPRequestHandler):
    hearth: Hearth

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch()

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch()

    def _dispatch(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/"):
                self._api(path)
            else:
                self._static(path)
        except HearthError as exc:
            self.hearth.conn.rollback()
            self._send(400 if exc.code not in {"portion_taken", "pinned"} else 409, {"error": {"code": exc.code, "message": exc.message}})
        except Exception as exc:  # noqa: BLE001 — local app, surface the message
            self.hearth.conn.rollback()
            self._send(500, {"error": {"code": "server", "message": str(exc)}})

    def _body(self, limit: int = MAX_JSON) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise HearthError("too_large", "That upload is too large.")
        return self.rfile.read(length) if length else b""

    def _json(self) -> dict:
        raw = self._body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise HearthError("bad_json", "The request was not valid JSON.") from exc
        if not isinstance(data, dict):
            raise HearthError("bad_json", "The request must be a JSON object.")
        return data

    def _send(self, status: int, payload, content_type: str = "application/json; charset=utf-8") -> None:
        if isinstance(payload, (dict, list)):
            data = json.dumps(payload).encode("utf-8")
        elif isinstance(payload, str):
            data = payload.encode("utf-8")
        else:
            data = payload
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _api(self, path: str) -> None:
        hearth = self.hearth
        parts = [part for part in path.split("/") if part]
        # ["api", ...]
        tail = parts[1:]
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
            self.end_headers()
            self.wfile.write(data)
            return
        if self.command == "GET" and len(tail) == 3 and tail[:2] == ["recipes", "scaled"]:
            # unused
            pass
        if self.command == "GET" and len(tail) == 2 and tail[0] == "recipes":
            from urllib.parse import parse_qs

            query = parse_qs(urlparse(self.path).query)
            servings = float(query.get("servings", ["0"])[0] or 0)
            recipe = next((item for item in hearth.state()["recipes"] if item["id"] == tail[1]), None)
            if not recipe:
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            if servings:
                recipe = {**recipe, "scaled": hearth.scaled_recipe(tail[1], servings)}
            self._send(200, recipe)
            return
        if self.command != "POST":
            raise HearthError("bad_method", "That action does not exist.")
        if tail == ["restore"]:
            if self.headers.get("X-CHOW-Restore") != "replace":
                raise HearthError("confirm", "Restoring replaces this profile. Send the confirm header from the restore button.")
            self._send(200, hearth.restore_bytes(self._body(MAX_BACKUP)))
            return
        data = self._json()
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
                data["recipe_id"],
                data["day"],
                data.get("slot", "dinner"),
                data.get("servings"),
                data.get("leftover_servings") or 0,
                data.get("leftover_day"),
                data.get("leftover_slot", "lunch"),
            ))
        elif tail == ["plan", "preview"]:
            self._send(200, hearth.preview_move(data["meal_id"], data["day"], data["slot"], data.get("before_meal_id")))
        elif tail == ["plan", "apply"]:
            self._send(200, hearth.apply_move(data["meal_id"], data["day"], data["slot"], data.get("before_meal_id")))
        elif tail == ["undo"]:
            self._send(200, hearth.undo())
        elif len(tail) == 2 and tail[0] == "meals":
            self._send(200, hearth.update_meal(tail[1], **data))
        elif len(tail) == 3 and tail[0] == "portions" and tail[2] == "assign":
            self._send(200, hearth.assign_portion(tail[1], data["day"], data.get("slot", "lunch")))
        elif tail == ["cook", "preview"]:
            self._send(200, hearth.preview_cook(data["meal_id"]))
        elif tail == ["cook"]:
            self._send(200, hearth.cook(data["meal_id"], data.get("lines") or [], data.get("leftover_servings")))
        elif len(tail) == 3 and tail[0] == "events" and tail[2] == "reverse":
            self._send(200, hearth.reverse_event(tail[1]))
        elif tail == ["shop"]:
            self._send(200, hearth.add_manual(data.get("label", ""), data.get("aisle", "Other"), data.get("amount"), data.get("unit")))
        elif len(tail) == 3 and tail[0] == "shop" and tail[2] == "check":
            self._send(200, hearth.check_shop(tail[1], bool(data.get("checked"))))
        elif len(tail) == 3 and tail[0] == "shop" and tail[2] == "package":
            self._send(200, hearth.set_package_note(tail[1], data.get("note", "")))
        elif tail == ["shop", "receive"]:
            self._send(200, hearth.receive(
                quantity=data["quantity"],
                unit=data["unit"],
                idempotency_key=data["idempotency_key"],
                ingredient_id=data.get("ingredient_id"),
                name=data.get("name"),
                shop_item_id=data.get("shop_item_id"),
                location=data.get("location", "fridge"),
            ))
        elif tail == ["recipes"]:
            self._send(200, hearth.add_recipe(data["title"], int(data.get("servings") or 1), int(data.get("minutes") or 20), data.get("lines") or [], data.get("steps")))
        elif tail == ["week"]:
            self._send(200, hearth.set_week(data["start"]))
        elif tail == ["exclusions"]:
            self._send(200, hearth.set_exclusion(data["ingredient_id"], bool(data.get("excluded", True))))
        elif tail == ["sample", "clear"]:
            self._send(200, hearth.clear_sample())
        else:
            raise HearthError("bad_path", "That action does not exist.")

    def _static(self, path: str) -> None:
        rel = "index.html" if path in {"", "/"} else path.lstrip("/")
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents and target != WEB.resolve():
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        if not target.is_file():
            self._send(404, {"error": {"code": "missing", "message": "Not found."}})
            return
        data = target.read_bytes()
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".woff2":
            mime = "font/woff2"
        self._send(200, data, mime)


def make_server(home: Path, host: str = "127.0.0.1", port: int = 8766) -> ThreadingHTTPServer:
    hearth = Hearth(home)
    handler = type("BoundHandler", (HearthHandler,), {"hearth": hearth})
    server = ThreadingHTTPServer((host, port), handler)
    server.hearth = hearth  # type: ignore[attr-defined]
    return server
