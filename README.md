# C.H.O.W. Chart

**Cooking Healthy Options Weekly.**

A pantry-first week planner. You enter what you already bought. The app suggests a dinner you can cook from that, lets you arrange the week, and shows what the arrangement does to the rest of the meals. Moving a card is planning. The fridge changes only when you confirm cooking, or when you put groceries away.

It runs on your computer. There is no account, and the core does not need a network once the files are here.

![Today: one dinner, the lemon chickpea skillet, because the spinach and feta are flagged and nothing else has to be bought](docs/screenshots/today.png)

## Install on Linux

Python 3.10 or newer is the only requirement. The standard library is the whole runtime.

From this directory:

```bash
./packaging/install-linux.sh
```

That writes three things and does not install system packages:

| What | Where |
| --- | --- |
| Command | `~/.local/bin/chow-chart` |
| Application menu entry | `~/.local/share/applications/chow-chart.desktop` |
| Desktop shortcut | `~/Desktop/CHOW-Chart.desktop` |

The menu name is **C.H.O.W. Chart**. The description is **Cooking Healthy Options Weekly**. The shortcut launches the copy of the app that lives in this folder, opens a browser when a display is available, and keeps your kitchen in `~/.local/share/chow-chart`.

If port 8766 is already taken, the launcher uses the next free port and prints the address.

You can also install the Python package with pip. The wheel includes the web files and the `chow-chart` command:

```bash
python3 -m pip install --user .
./packaging/install-linux.sh --pip   # keeps the pip command and adds menu icons
```

To also run it in the background for your user account:

```bash
./packaging/install-linux.sh --user-service
```

That enables a systemd user service. It restarts if the process stops, and its log is the user journal (`journalctl --user -u chow-chart`). The unit sets `CHOW_HOME` and `CHOW_PORT`; edit it with `systemctl --user edit chow-chart` to add `--host`, `--pin`, or another profile. The ordinary install does not enable that service.

Linux is the path that was installed and tested. Android, Windows, and macOS have not been tried.

## Run from a checkout

```bash
./Launch-CHOW-Chart.sh
```

Opens http://127.0.0.1:8766, or the next free port. Useful flags:

```bash
./Launch-CHOW-Chart.sh --no-browser
./Launch-CHOW-Chart.sh --port 8777
./Launch-CHOW-Chart.sh --home ~/some-other-profile   # --data-dir is the same flag
./Launch-CHOW-Chart.sh --restore ~/chow-chart-backup.sqlite
./Launch-CHOW-Chart.sh --rollback              # newest automatic pre-migration backup
./Launch-CHOW-Chart.sh --rollback-backup ~/.local/share/chow-chart/chow-chart.db.pre-migrate-1
./Launch-CHOW-Chart.sh --host 0.0.0.0 --pin 2468 --no-browser
```

`CHOW_HOME` and `CHOW_PORT` override the profile directory and the starting port. The same flags work with the installed `chow-chart` command.

The first empty profile is a **sample pantry** and twelve original recipes, labeled as a sample. Clear it from the banner when you want an empty kitchen. That sample is not your groceries. The app also ships a searchable catalog of 716 recipes in `data/recipes/`; they are added to every profile on launch and updated by slug without touching recipes you wrote or edited.

```bash
python3 -m unittest discover -s tests -v
python3 -m chow_chart.validate_catalog data/recipes --sample   # catalog and sample recipes, units, duplicates, and photos
```

Import many recipes from JSON, JSONL, JSON-LD, or CSV. Chunks commit every 200 records, and `--progress` prints each committed count:

```bash
python3 -m chow_chart.bulk_import recipes.jsonl --home ~/.local/share/chow-chart --progress
```

## What you do with it

**Today.** One dinner recommendation, a short rail of ingredients you flagged to use first, and three lists: Can cook now, Missing ingredients, and Already planned. The reason sits on the card. In the sample kitchen it is the lemon chickpea skillet, because the spinach and feta are flagged and the rest is already on hand.

**Pantry.** Searchable lots in the fridge, freezer, and cupboard. Add one line (`spinach 100 g fridge`). Quantities edit in place. Known amounts, rough estimates, and unknown amounts stay distinct. Used up, Adjust, and Move to freezer are on the lot.

**Week.** Meals with a photograph, servings, and a prep marker when you set one. A leftover says which meal it comes from. Drag a card, or use **Move to…**, which is the same action for a keyboard or a phone. Before the move is kept, **What changed?** explains new shortages, leftover conflicts, and list changes. You can undo the last plan edit. A meal you pin stays where you put it.

**Recipes.** Search the library. Each ingredient is on hand, missing, or an unknown amount. Scale servings, check the list, and open a large-type cook view with a timer on a step. You can paste a Schema.org Recipe (JSON-LD) or a plain ingredient list and review it before it is saved. The paste is not fetched from the web for you, and a guessed unit is not turned into grams. A recipe photo you add is checked, resized, and stored in your profile, not in the app’s web folder.

**Shop.** The list is grouped by aisle, in the order the kitchen uses (Produce, Dairy, Tins, Dry goods, Frozen, Spices, Other, then anything you named). Tablespoons and cups of the same ingredient become one line, and so do ounces and pounds, or grams and kilograms. A can is not added to a gram weight. A suggestion such as “Spinach · 100 g needed” opens to the meals that caused it and how much is still on hand. Items you typed yourself stay in their own group. Checking a line off does not add stock. **Put groceries away** asks for the quantity and adds that stock once, even if the same receipt is sent again.

On a wide screen the week stays up with the change drawer beside it. On a phone the week is one day at a time, and Shop is a large list with a bottom navigation bar.

![The week after pasta is moved ahead of the skillet: the skillet is short 100 g, and Tuesday lunch is still the leftover from Monday](docs/screenshots/week.png)

![Shop at phone width: spinach is a suggestion for 100 g, with 250 g still on hand](docs/screenshots/shop-phone.png)

## Planning is not cooking

The pantry you can open and the pantry the week is counting are kept apart.

- Upcoming meals reserve known stock in calendar order. On the same day the order is prep, breakfast, lunch, then dinner, and then the order you set. An earlier dinner cannot spend Thursday’s leftovers, and it cannot assume a shopping trip already happened.
- A leftover is a portion with a source. Setting a portion aside without naming a day places it at lunch the next day. A planned batch only projects that portion, and that portion is not a second line on the shopping list. Cooking the batch, and confirming the yield, makes it a real portion. The same portion cannot be assigned twice. If you cancel the source, move it, or cook less than you planned, the later meal is flagged and left on the calendar.
- Cups stay cups, and one can stays one can, unless a conversion was reviewed for that ingredient. An unknown amount is not treated as zero.
- The shopping list is rebuilt from numeric shortages. A line you added by hand is not deleted when the plan changes, and a line you already checked is not cleared for you. The amount the week needs is separate from the package you might buy.
- Cook shows the amounts it will deduct and the leftover it will create. You confirm them. Undo puts the last plan edit back. A mistaken cook or restock can be reversed without erasing later history.
- Today’s pick is a short set of rules: cookable from known amounts, then more flagged ingredients, then a shorter time, skipping anything you excluded. It does not decide that a substitute is safe for an allergy, and a date on a package is not a safety verdict.

## One Sunday, with the sample spinach

The sample fridge has 250 g of spinach.

1. Plan the lemon chickpea skillet for Monday dinner, and set one portion aside for Tuesday lunch. The skillet needs 150 g.
2. Plan spinach pasta, which needs 200 g. Together the two dinners are short 100 g, and the shortage is on the pasta because it comes second.
3. Move the pasta ahead of the skillet. The drawer says the pasta now gets the remaining spinach first, and the skillet is short 100 g. The list still needs 100 g. The fridge still holds 250 g.
4. Undo. The shortage moves back to the pasta. The total is still 100 g.
5. Cook the skillet and confirm 150 g. The lot is now 100 g, and the Tuesday lunch is a real leftover. Putting that lunch before the skillet, in a plan where the skillet has not been cooked yet, is a conflict. Assigning the one leftover twice is rejected.
6. Add your own shopping line. Check off the spinach suggestion. Stock does not change. Put 100 g of spinach away. The projected shortage clears, your own line remains, and repeating that receipt does not add another 100 g.

## Where your data lives

Everything for a profile is a SQLite file, `chow-chart.db`, under `~/.local/share/chow-chart`.

- **Export** downloads the pantry and recipes in this profile as JSON. **Import** merges a file of that same shape by id and does not wipe the week.
- **Backup** downloads the database. A database from before the version marker is copied beside itself before it is marked current, and its rows stay. The five newest automatic `chow-chart.db.pre-migrate-*` backups are kept; older ones are removed.
- **Restore** replaces the open profile. It asks for the file on purpose, and the request has to confirm that replacement.
- **Rollback** restores an automatic pre-migration backup. Stop the app first, then run `chow-chart --rollback` (newest backup) or `chow-chart --rollback-backup PATH`. On the next start the app migrates that copy again.
- Close the app and open it again. The plan, the list, and the lots are the same file.

## On a phone

The page can be installed: `web/manifest.json` and `web/sw.js` cache the shell, the fonts, and the pictures. If the network drops, a shopping checkoff, a quantity edit, or a cook confirmation stays in an IndexedDB queue on that device and is sent when the browser is online again. A cook request carries an idempotency key, so a retry after a lost answer cannot deduct the pantry twice. A rejected item stays in the queue; click the status to see it, retry it, or delete it.

The server binds to all interfaces (`0.0.0.0`) by default so the QR code works from a phone on the same Wi-Fi or Tailscale network. Any non-loopback bind requires a PIN: pass `--pin` to choose one, or the server generates one per launch and prints it in the terminal (this computer's browser opens already paired). Pass `--host 127.0.0.1` to keep it on this computer only, with no PIN. The terminal prints a QR code for the address. In the browser, **Meal Plan → Open on Phone** shows an offline QR code for the current Wi-Fi/LAN or Tailscale address, with pills to open directly to Meal Plan, Shopping List, or Today (`/api/phone-qr?view=meal-plan|shop|today`). Scanned links like `/?view=shop` open that tab straight away. `--pin` (or the generated PIN) requires that PIN on `/api/` requests; the page itself stays open so the phone can pair, and the pairing panel can mint a 5-minute, single-use auto-login link (`/?pair=<token>&view=<tab>`) that sets the `HttpOnly` session cookie and redirects without keeping the token in the address bar. When the pairing cookie expires, saved offline actions pause instead of disappearing: pair the browser again and press **Resume sync**. Tailscale is just another address you can pass to `--host`.

## Cooking tools

- **Cook Mode** opens from any recipe card, week meal, or Today suggestion. It is a full-screen, high-contrast step view with swipe and arrow-key navigation, a serving-size multiplier, a checkable ingredient drawer, and inline timers parsed from step text (`15 min`, `1 hr 30 min`, `20–25 minutes`, `45 sec`). It keeps the screen awake with the Screen Wake Lock API when the browser supports it.
- **Prep alerts and the Prep-Ahead Sheet** scan the next seven days for thawing, overnight marinades, bean soaking, brining, and dough chilling. Alerts appear on Today; shared chopped produce and batch-cook tasks appear in the Week rail and print with `Print prep sheet`.
- **Print view** gives clean black-and-white pages for the weekly menu, prep sheet, shopping list, and recipe detail.
- **Live LAN sync** uses Server-Sent Events on `/api/events`. Changes made on a phone or another desktop refresh open pages; the browser retries with backoff and pauses when offline. Self-originated updates are suppressed to avoid flicker.
- **Store profiles, staples, and checkout.** Tag aisles or items to a store, filter the Shop view by the store you are in, keep par-level "always stocked" staples that offer a one-tap refill when low, and use **Move checked items → Pantry** to turn purchased items into pantry lots with resolved units and estimated use-by dates from aisle shelf life.
- **Nutrition and budget.** Per-serving calories, protein, carbs, fat, estimated cost, and coverage confidence come from an offline reference table (`data/ingredient_ref.json`, 390+ ingredients) plus your kitchen's own densities. Override any local price under Settings · local grocery prices. The Week view shows a weekly budget and macro summary.
- **Optional local AI sous-chef.** If Ollama (`http://127.0.0.1:11434`) or LM Studio (`http://127.0.0.1:1234/v1`) is running locally, the app can suggest pantry-aware substitutions, remix expiring items into a recipe, and clean up pasted recipe notes. Only loopback and private-network URLs are accepted. When no local server is running, all AI controls stay hidden.

## Recipe photos

Bundled photos in `web/photos/` stay as they are. Bulk generated or fetched photos are stored as WebP under `<profile>/media/recipes/` (`<slug>-full.webp` at 1200 px and `<slug>-thumb.webp` at 600 px) and served at `/media/recipes/<file>`; the cache path is ignored by git.

```bash
# Check what is missing and what would run, without network or writes
python3 -m chow_chart.media_pipeline --dry-run --limit 10

# Fill missing photos: local ComfyUI first, open-license sources as fallback
python3 -m chow_chart.media_pipeline --provider auto

# Use only local ComfyUI (default http://127.0.0.1:8188) or only open-license sources
python3 -m chow_chart.media_pipeline --provider comfyui --comfy-url http://127.0.0.1:8188 --checkpoint model.safetensors
python3 -m chow_chart.media_pipeline --provider open

# Export attribution metadata for the fetched photos
python3 -m chow_chart.media_pipeline --export-attribution docs/ASSETS.md
```

The same controls are in **Recipes → Fill missing recipe photos**, with live progress, cancel, and per-recipe Generate Photo / Fetch Photo / Upload Photo buttons. **Generate Photo** uses local ComfyUI and falls back to an open-license photo when ComfyUI cannot make a photo. Runs are resumable: finished recipes are recorded in `media/recipes/.progress.json` and skipped next time unless `--force` is given.

## Layout

```
chow_chart/            server, units, planner engine, importer, photo files, LAN PIN
chow_chart/services/   pantry, planner, recipes, search, shopping
chow_chart/data/       the sample kitchen, as JSON
data/recipes/           the shipped recipe catalog, in validated JSON shards
web/                   the page, ES modules, service worker, manifest, pictures
packaging/             Linux launcher install and the optional user service
tests/                 unittest modules
docs/                  photo credits and screenshots
```

Photographs and fonts ship with the app. See [docs/ASSETS.md](docs/ASSETS.md). Recipe wording is original. The pictures are credited photographs of other dishes, not of these recipes.

## What was verified

`python3 -m unittest discover -s tests -v` covers the Sunday loop offline: the shortage shift and undo, cooking and the leftover conflict, a manual shopping item, a receipt that cannot be applied twice, an idempotent cook retry, serving changes, an unknown quantity, a conversion that is refused, backup into a clean profile, migration backup retention and rollback, streamed bulk import, catalog checks, and search/plan budgets against 1,200 recipes. It also covers a leftover that lands at the next lunch, cooking from the preview, adding tablespoons to cups, a pre-version database that keeps its rows, JSON-LD and plain-text recipe previews, pinned-IP URL fetching with redirect checks, photo rejection, static ETag caching, and a PIN that blocks the API until the cookie matches. The HTTP test loads the page from the local server and checks that the state recommendation is the lemon chickpea skillet.

`tests/test_browser.py` drives real headless Firefox through geckodriver when they are installed, and skips otherwise. It checks the service worker shell, friendly error messages, a 360 px viewport with no horizontal overflow, 44 px shopping check targets, the recipe dialog (`Escape`, focus return, scroll lock), and the offline queue: save while offline, sync online, hold a rejected item, show the queue panel, and delete it.

**Move to…** is a real form. Drag-and-drop is also in the week. Print, the restore file picker, and the cook confirmation are covered by unit and HTTP tests rather than a click in the browser.

## Not in this version

Barcode entry. Pasting a recipe link does not fetch that page. No account, no cloud sync, and no grocery ordering. There is no one-click “draft my week.” The local AI features need a model server you run on your own machine. A suggestion never changes the pantry by itself, and it never places a shopping order.
