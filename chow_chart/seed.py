"""Sample kitchen and twelve original recipes.

The pantry is marked sample. It is not the household's real groceries.
Recipe wording is written for C.H.O.W. Chart. Photographs are other dishes,
credited in place, and are not pictures of these recipes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

ATMOSPHERE = {
    "photo": "photos/spanakopita.jpg",
    "alt": "Spanakopita on a plate, a spinach pie cut into squares.",
    "credit": "Alpha, CC BY-SA 2.0, via Wikimedia Commons. The photograph shows spanakopita, not a C.H.O.W. Chart recipe.",
}

INGREDIENTS = [
    ("spinach", "spinach", "Produce"),
    ("feta", "feta", "Dairy"),
    ("lemon", "lemon", "Produce"),
    ("chickpeas", "chickpeas", "Tins"),
    ("garlic", "garlic", "Produce"),
    ("olive-oil", "olive oil", "Dry goods"),
    ("pasta", "pasta", "Dry goods"),
    ("onion", "onion", "Produce"),
    ("lentils", "lentils", "Dry goods"),
    ("rice", "rice", "Dry goods"),
    ("oats", "oats", "Dry goods"),
    ("yogurt", "yogurt", "Dairy"),
    ("egg", "egg", "Dairy"),
    ("peas", "peas", "Frozen"),
    ("butter", "butter", "Dairy"),
    ("tomatoes", "tomatoes", "Tins"),
    ("cumin", "cumin", "Spices"),
]

ALIASES = [
    ("alias-garbanzo", "chickpeas", "garbanzo beans", "confirmed"),
    ("alias-garbanzo-short", "chickpeas", "garbanzo", "confirmed"),
    ("alias-greens", "spinach", "greens", "guessed"),
]


def _steps(*pairs: tuple[str, int | None]) -> str:
    return json.dumps([{"text": text, "seconds": seconds} for text, seconds in pairs])


RECIPES = [
    {
        "id": "recipe-skillet",
        "title": "Lemon chickpea skillet",
        "spoken": "The skillet",
        "summary": "A single pan of chickpeas, greens, and feta, brightened with lemon.",
        "minutes": 25,
        "servings": 2,
        "photo": "photos/chana.jpg",
        "photo_alt": "Chana masala in a dark pan, photographed from above.",
        "photo_credit": "Simon Law, CC BY-SA 2.0, via Wikimedia Commons. The photograph shows chana masala, not this recipe.",
        "tags": "dinner,pan",
        "steps": _steps(
            ("Warm the olive oil in a wide pan over medium heat.", 60),
            ("Cook the garlic for about a minute, until it smells sweet rather than sharp.", 60),
            ("Add the chickpeas and spinach with a pinch of salt. Stir until the leaves collapse.", 180),
            ("Break the feta over the top, squeeze the lemon, and eat from the pan or a warm plate.", None),
        ),
        "lines": [
            ("150 g spinach", "spinach", 150, "g", "confirmed", 0),
            ("240 g chickpeas", "chickpeas", 240, "g", "confirmed", 0),
            ("1 lemon", "lemon", 1, "each", "confirmed", 0),
            ("80 g feta", "feta", 80, "g", "confirmed", 0),
            ("2 cloves garlic", "garlic", 2, "clove", "confirmed", 0),
            ("1 tbsp olive oil", "olive-oil", 15, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-pasta",
        "title": "Spinach pasta",
        "spoken": "Pasta",
        "summary": "Pasta tossed with a pan of spinach, garlic, and a little lemon.",
        "minutes": 20,
        "servings": 2,
        "photo": "photos/aglio.jpg",
        "photo_alt": "Spaghetti with garlic and oil in a white bowl.",
        "photo_credit": "matsuyuki, CC BY-SA 2.0, via Wikimedia Commons. The photograph shows aglio e olio, not this recipe.",
        "tags": "dinner,pasta",
        "steps": _steps(
            ("Boil the pasta in well-salted water until just tender.", 480),
            ("Meanwhile wilt the spinach with the garlic and olive oil.", 180),
            ("Toss the drained pasta with the greens and a squeeze of lemon.", None),
            ("Taste for salt. Serve at once; the greens dull if they wait.", None),
        ),
        "lines": [
            ("200 g spinach", "spinach", 200, "g", "confirmed", 0),
            ("200 g pasta", "pasta", 200, "g", "confirmed", 0),
            ("1 clove garlic", "garlic", 1, "clove", "confirmed", 0),
            ("1 tbsp olive oil", "olive-oil", 15, "ml", "confirmed", 0),
            ("1/2 lemon", "lemon", 0.5, "each", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-lentils",
        "title": "Lemony lentil soup",
        "spoken": "The lentil soup",
        "summary": "A quiet pot of lentils, onion, and lemon. Cumin is optional and unmeasured here.",
        "minutes": 40,
        "servings": 4,
        "photo": "photos/lentils.jpg",
        "photo_alt": "A bowl of lentil soup with a spoon.",
        "photo_credit": "Roland Unger, CC BY-SA 3.0, via Wikimedia Commons.",
        "tags": "dinner,soup",
        "steps": _steps(
            ("Soften the onion and garlic in the oil.", 300),
            ("Add the lentils and enough water to cover them by a few centimetres. Simmer until the lentils are soft.", 1500),
            ("Stir in the lemon. Add a pinch of cumin only if you want it.", None),
            ("Salt at the end. The soup thickens as it stands.", None),
        ),
        "lines": [
            ("200 g lentils", "lentils", 200, "g", "confirmed", 0),
            ("1 onion", "onion", 1, "each", "confirmed", 0),
            ("2 cloves garlic", "garlic", 2, "clove", "confirmed", 0),
            ("1 tbsp olive oil", "olive-oil", 15, "ml", "confirmed", 0),
            ("1 lemon", "lemon", 1, "each", "confirmed", 0),
            ("a pinch of cumin, if you like", "cumin", None, None, "confirmed", 1),
        ],
    },
    {
        "id": "recipe-rice",
        "title": "Herbed rice and eggs",
        "spoken": "The rice and eggs",
        "summary": "Rice cooked plainly, with eggs fried in the same kitchen minute.",
        "minutes": 30,
        "servings": 2,
        "photo": "photos/rice.jpg",
        "photo_alt": "A bowl of plain steamed rice.",
        "photo_credit": "Ocdp, CC0, via Wikimedia Commons. The photograph shows steamed rice.",
        "tags": "dinner",
        "steps": _steps(
            ("Rinse the rice, then simmer it in twice its volume of water until the surface looks dry.", 900),
            ("Rest it off the heat, covered.", 300),
            ("Fry the eggs in a little oil.", 180),
            ("Salt both. Eat the eggs on the rice.", None),
        ),
        "lines": [
            ("160 g rice", "rice", 160, "g", "confirmed", 0),
            ("2 eggs", "egg", 2, "each", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-salad",
        "title": "Warm chickpea salad",
        "spoken": "The chickpea salad",
        "summary": "Chickpeas warmed through, then dressed with lemon, oil, and feta.",
        "minutes": 15,
        "servings": 2,
        "photo": "photos/salad.jpg",
        "photo_alt": "A Greek salad with tomato, cucumber, and feta.",
        "photo_credit": "Jpatokal, CC BY-SA 4.0, via Wikimedia Commons. The photograph shows a Greek salad, not this recipe.",
        "tags": "lunch,dinner",
        "steps": _steps(
            ("Warm the chickpeas in a pan with the oil, just until they steam.", 180),
            ("Take them off the heat. Add lemon and salt.", None),
            ("Crumble the feta on top.", None),
            ("Eat warm or at room temperature the same day.", None),
        ),
        "lines": [
            ("200 g chickpeas", "chickpeas", 200, "g", "confirmed", 0),
            ("1 lemon", "lemon", 1, "each", "confirmed", 0),
            ("40 g feta", "feta", 40, "g", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-beans",
        "title": "Tomato braised chickpeas",
        "spoken": "The braise",
        "summary": "Chickpeas simmered with tinned tomatoes and onion until the sauce is thick.",
        "minutes": 35,
        "servings": 3,
        "photo": "photos/braise.jpg",
        "photo_alt": "A dish of home-cooked ratatouille in a small pan.",
        "photo_credit": "Jack145945, CC0, via Wikimedia Commons. The photograph shows ratatouille, not this recipe.",
        "tags": "dinner",
        "steps": _steps(
            ("Cook the onion in the oil until soft.", 300),
            ("Add the tomatoes and chickpeas. Simmer until the sauce sits up.", 1200),
            ("Salt, and stop while it still looks glossy.", None),
            ("Rest five minutes before serving.", 300),
        ),
        "lines": [
            ("240 g chickpeas", "chickpeas", 240, "g", "confirmed", 0),
            ("200 g tomatoes", "tomatoes", 200, "g", "confirmed", 0),
            ("1 onion", "onion", 1, "each", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-oats",
        "title": "Oat bowl",
        "spoken": "The oat bowl",
        "summary": "Oats stirred with yogurt. No sugar is required for the plan to count it.",
        "minutes": 10,
        "servings": 1,
        "photo": "photos/yogurt.jpg",
        "photo_alt": "White yogurt in a glass bowl.",
        "photo_credit": "Rainer Zenz, CC BY-SA 3.0, via Wikimedia Commons. The photograph shows yogurt.",
        "tags": "breakfast",
        "steps": _steps(
            ("Stir the oats into the yogurt.", None),
            ("Let them sit while you set the table.", 180),
            ("Salt a pinch, or leave it plain.", None),
            ("Eat cold.", None),
        ),
        "lines": [
            ("80 g oats", "oats", 80, "g", "confirmed", 0),
            ("150 g yogurt", "yogurt", 150, "g", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-yogurt",
        "title": "Garlic yogurt plate",
        "spoken": "The yogurt plate",
        "summary": "Yogurt beaten with a little garlic and oil, for bread or vegetables you already have.",
        "minutes": 10,
        "servings": 2,
        "photo": "photos/yogurt.jpg",
        "photo_alt": "White yogurt in a glass bowl.",
        "photo_credit": "Rainer Zenz, CC BY-SA 3.0, via Wikimedia Commons. The photograph shows yogurt.",
        "tags": "lunch",
        "steps": _steps(
            ("Stir the garlic into the yogurt with a pinch of salt.", None),
            ("Spoon the oil on top.", None),
            ("Taste. Raw garlic gets stronger as it sits.", None),
            ("Serve the same day.", None),
        ),
        "lines": [
            ("200 g yogurt", "yogurt", 200, "g", "confirmed", 0),
            ("1 clove garlic", "garlic", 1, "clove", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-peas",
        "title": "Pea and egg skillet",
        "spoken": "The pea skillet",
        "summary": "Frozen peas warmed in oil, with eggs set on top.",
        "minutes": 20,
        "servings": 2,
        "photo": "photos/egg.jpg",
        "photo_alt": "A fried egg in a pan.",
        "photo_credit": "Matthew Murdoch, CC BY 2.0, via Wikimedia Commons. The photograph shows a fried egg.",
        "tags": "dinner",
        "steps": _steps(
            ("Warm the peas in the oil until they are hot through.", 240),
            ("Make two spaces and crack in the eggs.", None),
            ("Cover until the whites set.", 180),
            ("Salt, and eat from the pan.", None),
        ),
        "lines": [
            ("200 g peas", "peas", 200, "g", "confirmed", 0),
            ("2 eggs", "egg", 2, "each", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-garlic-rice",
        "title": "Garlic butter rice",
        "spoken": "The garlic rice",
        "summary": "Rice finished with butter and garlic. Nothing else is required.",
        "minutes": 25,
        "servings": 3,
        "photo": "photos/rice.jpg",
        "photo_alt": "A bowl of plain steamed rice.",
        "photo_credit": "Ocdp, CC0, via Wikimedia Commons. The photograph shows steamed rice.",
        "tags": "dinner,side",
        "steps": _steps(
            ("Simmer the rice until just tender.", 800),
            ("Melt the butter with the garlic in a small pan.", 60),
            ("Fold the garlic butter through the rice.", None),
            ("Salt and serve.", None),
        ),
        "lines": [
            ("180 g rice", "rice", 180, "g", "confirmed", 0),
            ("20 g butter", "butter", 20, "g", "confirmed", 0),
            ("2 cloves garlic", "garlic", 2, "clove", "confirmed", 0),
        ],
    },
    {
        "id": "recipe-eggs",
        "title": "Cupboard tomato eggs",
        "spoken": "The tomato eggs",
        "summary": "Eggs poached in tomatoes. Herbs stay in the recipe's own words until you match them.",
        "minutes": 15,
        "servings": 2,
        "photo": "photos/shakshuka.jpg",
        "photo_alt": "Eggs cooked in a pepper and tomato sauce.",
        "photo_credit": "Calliopejen1, CC BY-SA 3.0, via Wikimedia Commons. The photograph shows shakshuka, not this recipe.",
        "tags": "dinner,breakfast",
        "steps": _steps(
            ("Simmer the tomatoes with the oil and a pinch of salt until slightly thick.", 300),
            ("Make two wells and add the eggs.", None),
            ("Cover until the whites set and the yolks are still soft.", 180),
            ("Add herbs only if you have them. The line is not matched for you.", None),
        ),
        "lines": [
            ("2 eggs", "egg", 2, "each", "confirmed", 0),
            ("150 g tomatoes", "tomatoes", 150, "g", "confirmed", 0),
            ("2 tsp olive oil", "olive-oil", 10, "ml", "confirmed", 0),
            ("a handful of soft herbs", None, None, None, "unmatched", 1),
        ],
    },
    {
        "id": "recipe-soup",
        "title": "Freezer greens soup",
        "spoken": "The greens soup",
        "summary": "Spinach and peas simmered with onion. A blender is optional, not assumed.",
        "minutes": 30,
        "servings": 3,
        "photo": "photos/soup.jpg",
        "photo_alt": "A bowl of minestrone with visible vegetables.",
        "photo_credit": "Daniel Ziegener, CC BY-SA 2.0, via Wikimedia Commons. The photograph shows minestrone, not this recipe.",
        "tags": "dinner,soup",
        "steps": _steps(
            ("Soften the onion in the oil.", 300),
            ("Add the peas, spinach, and water to barely cover. Simmer.", 600),
            ("Salt. Mash a few peas against the pot if you want it thicker.", None),
            ("Eat the day you cook it, or chill a portion and call that the leftover yourself.", None),
        ),
        "lines": [
            ("150 g spinach", "spinach", 150, "g", "confirmed", 0),
            ("150 g peas", "peas", 150, "g", "confirmed", 0),
            ("1 onion", "onion", 1, "each", "confirmed", 0),
            ("1 tbsp olive oil", "olive-oil", 15, "ml", "confirmed", 0),
        ],
    },
]


LOTS = [
    ("lot-spinach", "spinach", "fridge", 250, "g", "known", 1, "2026-12-12", "2026-12-12", "Sample bag. Flagged to use first.", 1),
    ("lot-feta", "feta", "fridge", 150, "g", "known", 1, "2026-12-11", None, "Sample block. Flagged to use first.", 1),
    ("lot-lemon", "lemon", "fridge", 2, "each", "known", 0, "2026-12-11", None, None, 1),
    ("lot-yogurt", "yogurt", "fridge", 400, "g", "known", 0, "2026-12-10", None, None, 1),
    ("lot-egg", "egg", "fridge", 6, "each", "known", 0, "2026-12-10", None, None, 1),
    ("lot-butter", "butter", "fridge", 200, "g", "known", 0, "2026-12-01", None, None, 1),
    ("lot-peas", "peas", "freezer", 300, "g", "known", 0, "2026-12-01", None, "Sample freezer bag.", 1),
    ("lot-chickpeas", "chickpeas", "cupboard", 400, "g", "known", 0, "2026-12-01", None, "Weight is known, so this can be used in grams.", 1),
    ("lot-chickpeas-can", "chickpeas", "cupboard", 1, "can", "known", 0, "2026-12-10", None, "Package weight is not recorded, so this can is not converted to grams.", 1),
    ("lot-garlic", "garlic", "cupboard", 8, "clove", "known", 0, "2026-12-08", None, None, 1),
    ("lot-oil", "olive-oil", "cupboard", 250, "ml", "known", 0, "2026-11-01", None, None, 1),
    ("lot-pasta", "pasta", "cupboard", 500, "g", "known", 0, "2026-11-01", None, None, 1),
    ("lot-onion", "onion", "cupboard", 2, "each", "known", 0, "2026-12-09", None, None, 1),
    ("lot-lentils", "lentils", "cupboard", 300, "g", "known", 0, "2026-11-01", None, None, 1),
    ("lot-rice", "rice", "cupboard", 800, "g", "known", 0, "2026-11-01", None, None, 1),
    ("lot-oats", "oats", "cupboard", 500, "g", "known", 0, "2026-11-01", None, None, 1),
    ("lot-tomatoes", "tomatoes", "cupboard", 400, "g", "known", 0, "2026-11-15", None, "Drained weight from the label, stored as grams.", 1),
    ("lot-cumin", "cumin", "cupboard", None, "g", "unknown", 0, "2026-10-01", None, "The jar is here. The amount is not.", 1),
]


def seed(conn) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    for ident, name, aisle in INGREDIENTS:
        conn.execute(
            "INSERT INTO ingredients (id, name, aisle, created_by) VALUES (?, ?, ?, 'seed')",
            (ident, name, aisle),
        )
    for ident, ingredient_id, alias, status in ALIASES:
        conn.execute(
            "INSERT INTO aliases (id, ingredient_id, alias, status) VALUES (?, ?, ?, ?)",
            (ident, ingredient_id, alias, status),
        )
    for lot in LOTS:
        ident, ingredient_id, location, qty, unit, certainty, use_first, acquired, pack, note, _sample = lot
        conn.execute(
            """INSERT INTO lots (
                id, ingredient_id, location, quantity, unit, certainty, use_first,
                acquired_on, pack_date, note, sample, active, created_at, updated_at, label
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?)""",
            (
                ident,
                ingredient_id,
                location,
                qty,
                unit,
                certainty,
                use_first,
                acquired,
                pack,
                note,
                now,
                now,
                "Sample",
            ),
        )
    for recipe in RECIPES:
        conn.execute(
            """INSERT INTO recipes (
                id, title, spoken, summary, source_name, source_note, servings, minutes,
                steps_json, photo, photo_credit, photo_alt, tags, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'original', ?)""",
            (
                recipe["id"],
                recipe["title"],
                recipe["spoken"],
                recipe["summary"],
                "C.H.O.W. Chart kitchen",
                "Written for C.H.O.W. Chart. Original wording, not a copied cookbook entry.",
                recipe["servings"],
                recipe["minutes"],
                recipe["steps"],
                recipe["photo"],
                recipe["photo_credit"],
                recipe["photo_alt"],
                recipe["tags"],
                now,
            ),
        )
        for index, line in enumerate(recipe["lines"]):
            raw, ingredient_id, qty, unit, match, optional = line
            conn.execute(
                """INSERT INTO recipe_ingredients (
                    id, recipe_id, ingredient_id, raw_text, quantity, unit, match_status, optional, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    f"{recipe['id']}-l{index}",
                    recipe["id"],
                    ingredient_id,
                    raw,
                    qty,
                    unit,
                    match,
                    optional,
                    index,
                ),
            )
    conn.execute("INSERT INTO meta (key, value) VALUES ('initialized', '1')")
    conn.execute("INSERT INTO meta (key, value) VALUES ('sample', '1')")
