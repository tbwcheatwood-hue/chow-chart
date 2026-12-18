"""Feature mixin: prep engine, media pipeline, stores/stables, nutrition, local AI."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta

from .. import local_ai, nutrition, prep, store_checkout
from ..services.common import HearthError, _now
from ..units import KNOWN_UNITS


class FeatureMixin:
    # -- settings -------------------------------------------------------------

    def _setting(self, key: str, default: str | None = None) -> str | None:
        try:
            row = self.conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        except Exception:  # noqa: BLE001 — an older kitchen may not have the table yet
            return default
        return row["value"] if row else default

    def settings(self) -> dict:
        with self.lock:
            stored = {}
            try:
                stored = {row["key"]: row["value"] for row in self.conn.execute("SELECT key, value FROM app_settings")}
            except Exception:  # noqa: BLE001
                stored = {}
            comfy_default = os.environ.get("CHOW_COMFYUI_URL") or "http://127.0.0.1:8188"
            return {
                "theme": stored.get("theme") or "light",
                "comfy_url": stored.get("comfy_url") or comfy_default,
                "comfy_checkpoint": stored.get("comfy_checkpoint") or "",
                "ai_url": stored.get("ai_url") or os.environ.get("CHOW_AI_URL") or "",
                "ai_model": stored.get("ai_model") or os.environ.get("CHOW_AI_MODEL") or "",
            }

    def update_settings(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise HearthError("bad_request", "Settings must be an object.")
        allowed = {"theme", "comfy_url", "comfy_checkpoint", "ai_url", "ai_model"}
        cleaned: dict[str, str] = {}
        # Validate every key before writing any of them, so a rejected request
        # cannot leave a half-applied settings change in an open transaction.
        for key, value in data.items():
            if key not in allowed:
                continue
            if value is None:
                value = ""
            if not isinstance(value, str):
                raise HearthError("bad_request", f"{key} must be text.")
            value = value.strip()
            if key == "theme" and value not in {"light", "dark"}:
                raise HearthError("bad_request", "Theme must be light or dark.")
            if key == "ai_url" and value:
                value = local_ai.validate_local_url(value)
            if key == "comfy_url" and value and not (value.startswith("http://") or value.startswith("https://")):
                raise HearthError("bad_request", "Use an http:// or https:// address for ComfyUI.")
            cleaned[key] = value
        with self.lock:
            for key, value in cleaned.items():
                self.conn.execute(
                    "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
            self.conn.commit()
            return self.settings()

    # -- prep engine ----------------------------------------------------------

    def _prep_recipes(self, recipe_ids: list[str]) -> list[dict]:
        recipes: list[dict] = []
        for rid in recipe_ids:
            row = self.conn.execute(
                "SELECT id, title, steps_json, summary, description FROM recipes WHERE id = ?",
                (rid,),
            ).fetchone()
            if row is None:
                continue
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except (TypeError, json.JSONDecodeError):
                steps = []
            step_texts = []
            for step in steps if isinstance(steps, list) else []:
                if isinstance(step, dict):
                    step_texts.append(str(step.get("text") or ""))
                elif step is not None:
                    step_texts.append(str(step))
            lines = []
            for line in self.conn.execute(
                """SELECT ri.raw_text, ri.quantity, ri.unit, ri.optional, i.name AS name
                   FROM recipe_ingredients ri
                   LEFT JOIN ingredients i ON i.id = ri.ingredient_id
                   WHERE ri.recipe_id = ?
                   ORDER BY ri.sort_index, ri.id""",
                (rid,),
            ):
                item = dict(line)
                item["name"] = item.get("name") or item.get("raw_text") or ""
                lines.append(item)
            recipes.append(
                {
                    "id": rid,
                    "title": row["title"],
                    "summary": row["summary"],
                    "description": row["description"],
                    "steps": step_texts,
                    "steps_json": row["steps_json"],
                    "lines": lines,
                    "ingredients": lines,
                }
            )
        return recipes

    def prep_week(self, day_iso: str | None = None) -> dict:
        with self.lock:
            try:
                today = date.fromisoformat(str(day_iso)[:10]) if day_iso else date.today()
            except ValueError as exc:
                raise HearthError("bad_day", "day must be a date in YYYY-MM-DD form.") from exc
            end = today + timedelta(days=6)
            meals = [
                dict(row)
                for row in self.conn.execute(
                    "SELECT id, recipe_id, title, day, slot, status FROM meals WHERE day >= ? AND day <= ?",
                    (today.isoformat(), end.isoformat()),
                )
            ]
            recipe_ids = sorted({str(meal["recipe_id"]) for meal in meals if meal.get("recipe_id")})
            recipes = self._prep_recipes(recipe_ids)
            alerts = prep.scan_lead_times(meals, recipes, today.isoformat())
            today_alerts = prep.alerts_for_day(meals, recipes, today.isoformat())
            sheet = prep.prep_sheet(meals, recipes, today.isoformat())
            return {
                "day": today.isoformat(),
                "alerts": alerts,
                "today_alerts": today_alerts,
                "sheet": sheet,
            }

    def prep_alerts_today(self, day_iso: str | None = None) -> list[dict]:
        with self.lock:
            try:
                day = date.fromisoformat(str(day_iso)[:10]).isoformat() if day_iso else date.today().isoformat()
            except ValueError as exc:
                raise HearthError("bad_day", "day must be a date in YYYY-MM-DD form.") from exc
            start = date.fromisoformat(day)
            end = start + timedelta(days=6)
            meals = [
                dict(row)
                for row in self.conn.execute(
                    "SELECT id, recipe_id, title, day, slot, status FROM meals WHERE day >= ? AND day <= ?",
                    (start.isoformat(), end.isoformat()),
                )
            ]
            recipe_ids = sorted({str(meal["recipe_id"]) for meal in meals if meal.get("recipe_id")})
            return prep.alerts_for_day(meals, self._prep_recipes(recipe_ids), day)

    # -- media pipeline -------------------------------------------------------

    def media_engine(self):
        with self.lock:
            engine = getattr(self, "_media_engine", None)
            if engine is None:
                from ..media_pipeline import MediaEngine

                engine = MediaEngine(self.home, db_path=self.db_path)
                self._media_engine = engine
            return engine

    def _comfy_config(self, data: dict | None = None) -> tuple[str, str | None]:
        data = data if isinstance(data, dict) else {}
        from ..media_pipeline import DEFAULT_COMFY_URL

        stored = self.settings()
        comfy_url = (
            (data.get("comfy_url") if isinstance(data.get("comfy_url"), str) and data.get("comfy_url").strip() else "")
            or stored.get("comfy_url")
            or os.environ.get("CHOW_COMFYUI_URL")
            or DEFAULT_COMFY_URL
        )
        checkpoint = (
            data.get("checkpoint") if isinstance(data.get("checkpoint"), str) and data.get("checkpoint").strip() else ""
        ) or stored.get("comfy_checkpoint") or os.environ.get("CHOW_COMFY_CHECKPOINT") or None
        return comfy_url, checkpoint

    def _remember_media_settings(self, data: dict) -> None:
        updates = {}
        for src, key in (("comfy_url", "comfy_url"), ("checkpoint", "comfy_checkpoint")):
            value = data.get(src)
            if isinstance(value, str) and value.strip():
                updates[key] = value.strip()
        if updates:
            self.update_settings(updates)

    def media_status(self) -> dict:
        with self.lock:
            engine = self.media_engine()
            status = engine.status()
            comfy_url, checkpoint = self._comfy_config()
            try:
                missing = engine.missing_count()
            except Exception:  # noqa: BLE001
                missing = 0
        status["missing"] = missing
        status["comfy_url"] = comfy_url
        status["checkpoint"] = checkpoint or ""
        status["comfy_reachable"] = False
        # Never hold the kitchen lock across a network health check.
        try:
            from ..media_pipeline import comfyui_healthy

            status["comfy_reachable"] = comfyui_healthy(comfy_url, timeout=0.4)
        except Exception:  # noqa: BLE001
            pass
        return status

    def media_backfill(self, data: dict | None = None) -> dict:
        data = data if isinstance(data, dict) else {}
        provider = str(data.get("provider") or "auto").strip().lower()
        if provider not in {"auto", "comfyui", "open"}:
            raise HearthError("bad_request", "Provider must be auto, comfyui, or open.")
        limit = data.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or int(limit) != limit or limit < 0:
                raise HearthError("bad_request", "Limit must be a whole number.")
            limit = int(limit)
        recipe_id = data.get("recipe_id") if isinstance(data.get("recipe_id"), str) else None
        with self.lock:
            self._remember_media_settings(data)
            comfy_url, checkpoint = self._comfy_config(data)
            engine = self.media_engine()
            return engine.start_backfill(
                provider=provider,
                comfy_url=comfy_url,
                checkpoint=checkpoint,
                force=bool(data.get("force")),
                limit=limit,
                recipe_id=recipe_id,
            )

    def media_cancel(self) -> dict:
        with self.lock:
            return self.media_engine().cancel()

    def media_recipe_photo(self, recipe_id: str, kind: str) -> dict:
        with self.lock:
            if not self.conn.execute("SELECT 1 FROM recipes WHERE id = ?", (recipe_id,)).fetchone():
                raise HearthError("missing_recipe", "That recipe is not in the library.")
            comfy_url, checkpoint = self._comfy_config()
            engine = self.media_engine()
        # Network image generation/fetch happens outside the kitchen lock and
        # without an open write transaction on the shared connection. A missing
        # or broken ComfyUI falls back to an open-license photo so the button
        # still produces an image instead of an opaque server error.
        if kind == "generate":
            try:
                result = engine.process_recipe(
                    recipe_id,
                    provider="comfyui",
                    comfy_url=comfy_url,
                    checkpoint=checkpoint,
                )
            except HearthError as exc:
                try:
                    result = engine.process_recipe(
                        recipe_id,
                        provider="open",
                        comfy_url=comfy_url,
                        checkpoint=checkpoint,
                    )
                except HearthError as fallback:
                    raise HearthError(
                        fallback.code,
                        f"{exc.message} Fetching an open-license photo also failed: {fallback.message}",
                    ) from fallback
                result = {**result, "fallback_from": "comfyui"}
        else:
            result = engine.process_recipe(
                recipe_id,
                provider="open",
                comfy_url=comfy_url,
                checkpoint=checkpoint,
            )
        with self.lock:
            self.conn.commit()
            return {**result, "state": self._state()}

    # -- stores, staples, checkout -------------------------------------------

    def stores_payload(self) -> dict:
        with self.lock:
            store_checkout.ensure_tables(self.conn)
            return {
                "stores": store_checkout.list_stores(self.conn),
                "aisles": [
                    dict(row)
                    for row in self.conn.execute("SELECT aisle, store_id FROM aisle_store ORDER BY aisle")
                ],
                "staples": store_checkout.list_staples(self.conn),
                "low": store_checkout.detect_low_staples(self.conn),
            }

    def save_store(self, data: dict) -> dict:
        with self.lock:
            store = store_checkout.upsert_store(self.conn, data)
            return {"store": store, "state": self._state()}

    def delete_store(self, store_id: str) -> dict:
        with self.lock:
            result = store_checkout.delete_store(self.conn, store_id)
            return {**result, "state": self._state()}

    def tag_aisle_store(self, aisle: str, store_id: str | None) -> dict:
        with self.lock:
            result = store_checkout.set_aisle_store(self.conn, aisle, store_id)
            return {**result, "state": self._state()}

    def save_staple(self, data: dict) -> dict:
        with self.lock:
            store_checkout.ensure_tables(self.conn)
            staple = store_checkout.upsert_staple(self.conn, data)
            return {"staple": staple, "state": self._state()}

    def delete_staple(self, ingredient_id: str) -> dict:
        with self.lock:
            result = store_checkout.delete_staple(self.conn, ingredient_id)
            return {**result, "state": self._state()}

    def add_low_staples(self, store_id: str | None = None) -> dict:
        with self.lock:
            result = store_checkout.add_low_staples_to_shopping(self.conn, store_id=store_id)
            return {**result, "state": self._state()}

    def shop_checkout(self, location: str | None = None, now: str | None = None) -> dict:
        with self.lock:
            result = store_checkout.checkout_checked_items(self.conn, location=location, now=now)
            return {**result, "state": self._state()}

    def shop_for_store(self, store_id: str | None) -> dict:
        with self.lock:
            rows = store_checkout.filter_shop_for_store(self.conn, store_id)
            return {"store_id": store_id, "items": rows}

    # -- nutrition ------------------------------------------------------------

    def recipe_nutrition(self, recipe_id: str) -> dict:
        with self.lock:
            return nutrition.nutrition_for_recipe(self.conn, recipe_id)

    def week_nutrition_payload(self, start: str | None = None, end: str | None = None) -> dict:
        with self.lock:
            if not start or not end:
                default_start, default_end = self._week_bounds()
                start = start or default_start
                end = end or default_end
            return nutrition.week_nutrition(self.conn, start, end)

    def price_overrides(self) -> dict:
        with self.lock:
            nutrition.ensure_tables(self.conn)
            return {"overrides": nutrition.list_price_overrides(self.conn)}

    def save_price_override(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise HearthError("bad_request", "Price data must be an object.")
        with self.lock:
            if data.get("remove") or data.get("delete"):
                ingredient = data.get("ingredient")
                if not isinstance(ingredient, str) or not ingredient.strip():
                    raise HearthError("bad_request", "An ingredient name is required.")
                result = nutrition.delete_price_override(self.conn, ingredient)
                return {"deleted": result.get("deleted"), "overrides": nutrition.list_price_overrides(self.conn)}
            saved = nutrition.set_price_override(self.conn, data.get("ingredient"), data.get("usd_per_unit"), data.get("unit"))
            return {"override": saved, "overrides": nutrition.list_price_overrides(self.conn)}

    # -- local AI -------------------------------------------------------------

    def _ai_config(self, data: dict | None = None) -> tuple[str | None, str | None]:
        data = data if isinstance(data, dict) else {}
        stored = self.settings()
        url = (data.get("url") if isinstance(data.get("url"), str) and data.get("url").strip() else "") or stored.get("ai_url") or os.environ.get("CHOW_AI_URL") or None
        model = (data.get("model") if isinstance(data.get("model"), str) and data.get("model").strip() else "") or stored.get("ai_model") or os.environ.get("CHOW_AI_MODEL") or None
        return url, model

    def ai_status(self, data: dict | None = None) -> dict:
        url, model = self._ai_config(data)
        return local_ai.ai_status(url=url or None, model=model)

    def ai_substitute(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise HearthError("bad_request", "Substitution data must be an object.")
        recipe_id = data.get("recipe_id")
        if not isinstance(recipe_id, str) or not recipe_id.strip():
            raise HearthError("bad_request", "recipe_id is required.")
        missing = data.get("missing_ingredient") or data.get("ingredient")
        if not isinstance(missing, str) or not missing.strip():
            raise HearthError("bad_request", "missing_ingredient is required.")
        url, model = self._ai_config(data)
        with self.lock:
            row = self.conn.execute("SELECT title FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            lines = [
                {"name": r["name"]}
                for r in self.conn.execute(
                    """SELECT COALESCE(i.name, ri.raw_text) AS name
                       FROM recipe_ingredients ri
                       LEFT JOIN ingredients i ON i.id = ri.ingredient_id
                       WHERE ri.recipe_id = ? ORDER BY ri.sort_index""",
                    (recipe_id,),
                )
            ]
            recipe_snapshot = {"title": row["title"] if row else "this recipe", "lines": lines}
            if isinstance(data.get("pantry"), list):
                pantry_snapshot = data["pantry"]
            else:
                pantry_snapshot = [
                    r["name"]
                    for r in self.conn.execute(
                        """SELECT DISTINCT i.name AS name
                           FROM lots l JOIN ingredients i ON i.id = l.ingredient_id
                           WHERE l.active = 1 ORDER BY i.name"""
                    )
                ]
        # The model call can take seconds. Release the kitchen lock first.
        return local_ai.suggest_substitutions(
            recipe_snapshot,
            None,
            missing,
            pantry=pantry_snapshot,
            url=url,
            model=model,
        )

    def ai_remix(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise HearthError("bad_request", "Remix data must be an object.")
        url, model = self._ai_config(data)
        items = data.get("pantry_items")
        if not isinstance(items, list):
            with self.lock:
                items = [
                    dict(row)["name"]
                    for row in self.conn.execute(
                        """SELECT DISTINCT i.name FROM lots l JOIN ingredients i ON i.id = l.ingredient_id
                           WHERE l.active = 1"""
                    )
                ]
        # The model call can take seconds. Release the kitchen lock first.
        return local_ai.remix_from_pantry(
            items,
            constraints=data.get("constraints"),
            url=url,
            model=model,
        )

    def ai_cleanup(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise HearthError("bad_request", "Cleanup data must be an object.")
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise HearthError("bad_request", "Paste a recipe first.")
        url, model = self._ai_config(data)
        return local_ai.cleanup_recipe_text(text, url=url, model=model)
