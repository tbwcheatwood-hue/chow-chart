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

Linux is the path that was installed and tested. Android, Windows, and macOS have not been tried.

## Run from a checkout

```bash
./Launch-CHOW-Chart.sh
```

Opens http://127.0.0.1:8766, or the next free port. Useful flags:

```bash
./Launch-CHOW-Chart.sh --no-browser
./Launch-CHOW-Chart.sh --port 8777
./Launch-CHOW-Chart.sh --home ~/some-other-profile
./Launch-CHOW-Chart.sh --restore ~/chow-chart-backup.sqlite
```

`CHOW_HOME` and `CHOW_PORT` override the profile directory and the starting port.

The first empty profile is a **sample pantry** and twelve original recipes, labeled as a sample. Clear it from the banner when you want an empty kitchen. That sample is not your groceries.

```bash
python3 -m unittest discover -s tests -v
```

## What you do with it

**Today.** One dinner recommendation, a short rail of ingredients you flagged to use first, and three lists: Can cook now, Missing ingredients, and Already planned. The reason sits on the card. In the sample kitchen it is the lemon chickpea skillet, because the spinach and feta are flagged and the rest is already on hand.

**Pantry.** Searchable lots in the fridge, freezer, and cupboard. Add one line (`spinach 100 g fridge`). Quantities edit in place. Known amounts, rough estimates, and unknown amounts stay distinct. Used up, Adjust, and Move to freezer are on the lot.

**Week.** Meals with a photograph, servings, and a prep marker when you set one. A leftover says which meal it comes from. Drag a card, or use **Move to…**, which is the same action for a keyboard or a phone. Before the move is kept, **What changed?** explains new shortages, leftover conflicts, and list changes. You can undo the last plan edit. A meal you pin stays where you put it.

**Recipes.** Search the library. Each ingredient is on hand, missing, or an unknown amount. Scale servings, check the list, and open a large-type cook view with a timer on a step.

**Shop.** The list is grouped by aisle. A suggestion such as “Spinach · 100 g needed” opens to the meals that caused it and how much is still on hand. Items you typed yourself stay in their own group. Checking a line off does not add stock. **Put groceries away** asks for the quantity and adds that stock once, even if the same receipt is sent again.

On a wide screen the week stays up with the change drawer beside it. On a phone the week is one day at a time, and Shop is a large list with a bottom navigation bar.

![The week after pasta is moved ahead of the skillet: the skillet is short 100 g, and Tuesday lunch is still the leftover from Monday](docs/screenshots/week.png)

![Shop at phone width: spinach is a suggestion for 100 g, with 250 g still on hand](docs/screenshots/shop-phone.png)

## Planning is not cooking

The pantry you can open and the pantry the week is counting are kept apart.

- Upcoming meals reserve known stock in calendar order. On the same day the order is prep, breakfast, lunch, then dinner, and then the order you set. An earlier dinner cannot spend Thursday’s leftovers, and it cannot assume a shopping trip already happened.
- A leftover is a portion with a source. A planned batch only projects that portion. Cooking the batch, and confirming the yield, makes it a real portion. The same portion cannot be assigned twice. If you cancel the source, move it, or cook less than you planned, the later meal is flagged and left on the calendar.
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

- **Export** downloads the pantry and recipes in this profile as JSON.
- **Backup** downloads the database.
- **Restore** replaces the open profile. It asks for the file on purpose, and the request has to confirm that replacement.
- Close the app and open it again. The plan, the list, and the lots are the same file.

Photographs and fonts ship with the app. See [docs/ASSETS.md](docs/ASSETS.md). Recipe wording is original. The pictures are credited photographs of other dishes, not of these recipes.

## What was verified

`python3 -m unittest discover -s tests -v` covers the Sunday loop offline: the shortage shift and undo, cooking and the leftover conflict, a manual shopping item, a receipt that cannot be applied twice, serving changes, an unknown quantity, a conversion that is refused, and backup into a clean profile. A separate test loads the page from the local server and checks that Today opens on the lemon chickpea skillet.

In the browser, at desktop width and at phone width:

- Today shows that skillet, the flagged spinach and feta, and the three status headings.
- The week shows pasta moved before the skillet, the 100 g shortage on the skillet, and the leftover lunch still tied to Monday.
- Shop at phone width shows the spinach suggestion, 100 g needed and 250 g on hand, with the bottom navigation.

**Move to…** is a real form. Drag-and-drop is also in the week. Print, the restore file picker, and the cook confirmation were covered by the unit tests rather than a click in the browser.

## Not in this version

Barcode entry, importing a recipe from a link, and an optional local model. No account, no household sync, and no grocery ordering. There is no one-click “draft my week.” A suggestion never changes the pantry by itself, and it never places a shopping order.
