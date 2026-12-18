import json
import sys
import uuid
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chow_chart import events, store_checkout as sc  # noqa: E402
from chow_chart.db import connect  # noqa: E402


class EventBusTests(unittest.TestCase):
    def test_fanout_and_format(self):
        bus = events.EventBus(max_queue_size=5)
        one = bus.subscribe()
        two = bus.subscribe()
        self.assertEqual(bus.listener_count(), 2)
        delivered = bus.publish("shopping_updated", {"item": "spinach"})
        self.assertEqual(delivered, 2)
        for sub in (one, two):
            event_type, payload = sub.next_event(timeout=0.1)
            self.assertEqual(event_type, "shopping_updated")
            self.assertEqual(payload, {"item": "spinach"})
        frame = events.format_sse("week_updated", {"day": "2026-12-14"})
        self.assertTrue(frame.startswith("event: week_updated\ndata: "))
        self.assertTrue(frame.endswith("\n\n"))
        self.assertEqual(json.loads(frame.split("data: ", 1)[1]), {"day": "2026-12-14"})
        self.assertEqual(events.keepalive(), ": ping\n\n")
        bus.close()
        self.assertEqual(bus.listener_count(), 0)

    def test_slow_subscriber_is_dropped_without_blocking(self):
        bus = events.EventBus()
        slow = bus.subscribe(maxsize=2)
        fast = bus.subscribe(maxsize=10)
        for index in range(5):
            bus.publish("media_progress", {"n": index})
        self.assertEqual(bus.listener_count(), 1)
        self.assertFalse(slow.alive)
        self.assertEqual(slow.dropped, 1)
        received = []
        while True:
            item = fast.next_event(timeout=0.01)
            if item is None or item is False:
                break
            received.append(item[1]["n"])
        self.assertEqual(received, [0, 1, 2, 3, 4])
        bus.close()

    def test_unsubscribe_and_stream(self):
        bus = events.EventBus()
        sub = bus.subscribe()
        self.assertTrue(bus.unsubscribe(sub))
        self.assertEqual(bus.listener_count(), 0)
        self.assertFalse(bus.unsubscribe(sub))

        stream = bus.stream(heartbeat_seconds=0.05)
        self.assertEqual(next(stream), ": connected\n\n")
        self.assertEqual(bus.listener_count(), 1)
        bus.publish("pantry_updated", {"lot": 1})
        frame = next(stream)
        self.assertIn("event: pantry_updated", frame)
        self.assertEqual(next(stream), ": ping\n\n")
        stream.close()
        self.assertEqual(bus.listener_count(), 0)

    def test_module_bus_emit(self):
        sub = events.BUS.subscribe()
        try:
            events.emit("recipe_updated", {"id": "r1"})
            event_type, payload = sub.next_event(timeout=0.1)
            self.assertEqual(event_type, "recipe_updated")
            self.assertEqual(payload, {"id": "r1"})
        finally:
            events.BUS.unsubscribe(sub)


class StoreCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = connect(Path(self.tmp.name) / "kitchen.db")
        sc.ensure_tables(self.conn)
        now = "2026-12-18T10:00:00+00:00"
        for ingredient_id, name, aisle, gpm, gpe in (
            ("ing-spinach", "spinach", "Produce", 0.1, None),
            ("ing-peas", "peas", "Frozen", None, None),
            ("ing-rice", "rice", "Dry goods", 0.85, None),
            ("ing-oats", "oats", "Dry goods", 0.4, None),
        ):
            self.conn.execute(
                "INSERT INTO ingredients (id, name, aisle, grams_per_ml, grams_per_each, created_by) VALUES (?, ?, ?, ?, ?, 'catalog')",
                (ingredient_id, name, aisle, gpm, gpe),
            )
        self.now = now
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _lot(self, ingredient_id, qty, unit, location="fridge", now="2026-12-10T10:00:00+00:00"):
        lot_id = f"lot-{uuid.uuid4().hex[:12]}"
        self.conn.execute(
            """INSERT INTO lots (
                id, ingredient_id, location, quantity, unit, certainty, use_first,
                label, acquired_on, pack_date, note, sample, active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'known', 0, 'test', '2026-12-10', NULL, NULL, 0, 1, ?, ?)""",
            (lot_id, ingredient_id, location, qty, unit, now, now),
        )
        self.conn.commit()
        return lot_id

    def _shop(self, item_id, label, aisle="Other", ingredient_id=None, qty=None, unit=None, checked=1):
        self.conn.execute(
            """INSERT INTO shop_items (
                id, origin, ingredient_id, unit, label, aisle, amount_needed, causes_json, checked, created_at
            ) VALUES (?, 'manual', ?, ?, ?, ?, ?, '[]', ?, '2026-12-18T09:00:00+00:00')""",
            (item_id, ingredient_id, unit, label, aisle, qty, checked),
        )
        self.conn.commit()

    def test_store_profiles_and_filtering(self):
        market = sc.upsert_store(self.conn, {"name": "Corner Market", "kind": "Market", "aisle_tags": ["Produce"]})
        butcher = sc.upsert_store(self.conn, {"name": "The Butcher", "kind": "Butcher"})
        self.assertEqual(len(sc.list_stores(self.conn)), 2)
        self.assertEqual(market["aisle_tags"], ["Produce"])
        updated = sc.upsert_store(self.conn, {"id": market["id"], "name": "Corner Market", "kind": "Market", "aisle_tags": ["Produce", "Bakery"]})
        self.assertEqual(updated["aisle_tags"], ["Produce", "Bakery"])

        self._shop("shop-produce", "spinach", "Produce", "ing-spinach", 200, "g")
        self._shop("shop-oats", "oats", "Dry goods", "ing-oats", 500, "g")
        self._shop("shop-bread", "bread", "Bakery", None, 1, "each")
        sc.set_aisle_store(self.conn, "Produce", market["id"])
        sc.set_item_store(self.conn, "shop-bread", butcher["id"])
        sc.set_item_store(self.conn, "shop-oats", market["id"])

        market_items = {item["id"] for item in sc.filter_shop_for_store(self.conn, market["id"])}
        self.assertEqual(market_items, {"shop-produce", "shop-oats"})
        butcher_items = {item["id"] for item in sc.filter_shop_for_store(self.conn, butcher["id"])}
        self.assertEqual(butcher_items, {"shop-bread"})
        strict = {item["id"] for item in sc.filter_shop_for_store(self.conn, butcher["id"], include_untagged=False)}
        self.assertEqual(strict, {"shop-bread"})

        # Explicit item tag overrides the aisle tag for its own store.
        sc.set_item_store(self.conn, "shop-oats", butcher["id"])
        market_items = {item["id"] for item in sc.filter_shop_for_store(self.conn, market["id"])}
        self.assertEqual(market_items, {"shop-produce"})

        sc.delete_store(self.conn, butcher["id"])
        self.assertEqual(len(sc.list_stores(self.conn)), 1)
        self.assertEqual({item["id"] for item in sc.filter_shop_for_store(self.conn, market["id"])}, {"shop-produce", "shop-oats", "shop-bread"})

    def test_par_level_staples_and_shopping_dedupe(self):
        store = sc.upsert_store(self.conn, {"name": "Bulk Barn", "kind": "Warehouse/Bulk"})
        sc.upsert_staple(self.conn, {"ingredient_id": "ing-spinach", "min_qty": 500, "unit": "g", "store_id": store["id"]})
        sc.upsert_staple(self.conn, {"name": "oats", "min_qty": 1, "unit": "kg"})
        sc.upsert_staple(self.conn, {"ingredient_id": "ing-rice", "min_qty": 2, "unit": "kg"})

        self._lot("ing-spinach", 300, "g")
        self._lot("ing-rice", 1500, "g", location="cupboard")
        self._lot("ing-oats", 500, "g", location="cupboard")
        self.conn.commit()

        low = {item["ingredient_id"]: item for item in sc.detect_low_staples(self.conn)}
        self.assertEqual(set(low), {"ing-spinach", "ing-oats", "ing-rice"})
        self.assertEqual(low["ing-spinach"]["shortfall"], 200)
        self.assertEqual(low["ing-oats"]["shortfall"], 0.5)
        self.assertEqual(low["ing-oats"]["unit"], "kg")
        self.assertEqual(low["ing-rice"]["shortfall"], 0.5)

        result = sc.add_low_staples_to_shopping(self.conn, store_id=store["id"])
        self.assertEqual(result["count"], 3)
        added = {item["ingredient_id"]: item for item in result["added"]}
        self.assertEqual(added["ing-spinach"]["quantity"], 200)
        self.assertEqual(added["ing-spinach"]["unit"], "g")
        rows = self.conn.execute("SELECT * FROM shop_items").fetchall()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["origin"] == "manual" for row in rows))

        again = sc.add_low_staples_to_shopping(self.conn, store_id=store["id"])
        self.assertEqual(again["count"], 0)
        self.assertEqual(len(again["existing"]), 3)

        # Restock the staple above par: it drops off the low list.
        self._lot("ing-spinach", 300, "g")
        low = {item["ingredient_id"] for item in sc.detect_low_staples(self.conn)}
        self.assertNotIn("ing-spinach", low)

        sc.delete_staple(self.conn, "ing-spinach")
        self.assertNotIn("ing-spinach", {item["ingredient_id"] for item in sc.list_staples(self.conn)})

    def test_checkout_merges_units_and_sets_expiry(self):
        existing_rice = self._lot("ing-rice", 1, "kg", location="cupboard")
        self._shop("shop-rice", "rice", "Dry goods", "ing-rice", 500, "g")
        self._shop("shop-peas", "peas", "Frozen", "ing-peas", 1, "kg")
        self._shop("shop-spinach", "spinach", "Produce", "ing-spinach", 200, "g")
        self._shop("shop-unknown", "wonky doodle", "Other", None, 1, "each")
        self._shop("shop-note", "oats", "Dairy", "ing-oats", None, None)
        self._shop("shop-unchecked", "spinach", "Produce", "ing-spinach", 100, "g", checked=0)

        result = sc.checkout_checked_items(self.conn, now="2026-12-18T12:00:00+00:00")
        self.assertEqual(result["count"], 3)
        reasons = {item["shop_item_id"]: item["reason"] for item in result["skipped"]}
        self.assertEqual(reasons["shop-unknown"], "unmatched_ingredient")
        self.assertEqual(reasons["shop-note"], "no_known_amount")

        moved = {item["shop_item_id"]: item for item in result["moved"]}
        self.assertEqual(moved["shop-rice"]["expires_on"], "2027-12-18")
        self.assertEqual(moved["shop-peas"]["location"], "freezer")
        self.assertEqual(moved["shop-peas"]["expires_on"], "2027-06-16")
        self.assertEqual(moved["shop-spinach"]["location"], "fridge")
        self.assertEqual(moved["shop-spinach"]["expires_on"], "2026-12-25")

        # 1 kg existing rice + 500 g purchase merged into the same lot.
        rice = self.conn.execute("SELECT * FROM lots WHERE id = ?", (existing_rice,)).fetchone()
        self.assertEqual(rice["quantity"], 1.5)
        self.assertEqual(rice["unit"], "kg")
        lot_count = self.conn.execute("SELECT COUNT(*) FROM lots WHERE ingredient_id = 'ing-rice'").fetchone()[0]
        self.assertEqual(lot_count, 1)

        peas = self.conn.execute("SELECT * FROM lots WHERE id = ?", (moved["shop-peas"]["lot_id"],)).fetchone()
        self.assertEqual(peas["location"], "freezer")
        self.assertIn("Use by 2027-06-16", peas["note"])

        # Converted and skipped rows: only unchecked item remains on the list.
        left = {row["id"] for row in self.conn.execute("SELECT id FROM shop_items")}
        self.assertEqual(left, {"shop-unchecked", "shop-unknown", "shop-note"})

        # An explicit location overrides the aisle default for fresh items.
        self._shop("shop-dairy", "oats", "Dairy", "ing-oats", 500, "g")
        result = sc.checkout_checked_items(self.conn, location="cupboard", now="2026-12-18T12:00:00+00:00")
        self.assertEqual(result["moved"][0]["ingredient_id"], "ing-oats")
        oats_lot = self.conn.execute("SELECT location FROM lots WHERE id = ?", (result["moved"][0]["lot_id"],)).fetchone()
        self.assertEqual(oats_lot["location"], "cupboard")


if __name__ == "__main__":
    unittest.main()
