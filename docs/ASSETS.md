# Assets

C.H.O.W. Chart ships original recipe text and credited photographs of *other* dishes.
A photograph is atmosphere. It is not a picture of the recipe next to it, and
the caption says so.

## Type

Fraunces and Source Sans 3, SIL Open Font License, subset files from
[Fontsource](https://fontsource.org/). Stored in `web/fonts/`. The interface
still falls back to Georgia and Liberation Sans if a file is missing.

## Photographs

All files are in `web/photos/`. Licenses are the ones recorded on Wikimedia
Commons when the files were saved.

| File | Shows | Credit |
| --- | --- | --- |
| `chana.jpg` | Chana masala | Simon Law, CC BY-SA 2.0, via Wikimedia Commons |
| `aglio.jpg` | Spaghetti aglio e olio | matsuyuki, CC BY-SA 2.0, via Wikimedia Commons |
| `lentils.jpg` | Lentil soup | Roland Unger, CC BY-SA 3.0, via Wikimedia Commons |
| `rice.jpg` | Steamed rice | Ocdp, CC0, via Wikimedia Commons |
| `salad.jpg` | Greek salad | Jpatokal, CC BY-SA 4.0, via Wikimedia Commons |
| `braise.jpg` | Home-cooked ratatouille | Jack145945, CC0, via Wikimedia Commons |
| `yogurt.jpg` | Yogurt | Rainer Zenz, CC BY-SA 3.0, via Wikimedia Commons |
| `egg.jpg` | Fried egg | Matthew Murdoch, CC BY 2.0, via Wikimedia Commons |
| `shakshuka.jpg` | Shakshuka | Calliopejen1, CC BY-SA 3.0, via Wikimedia Commons |
| `soup.jpg` | Minestrone | Daniel Ziegener, CC BY-SA 2.0, via Wikimedia Commons |
| `spanakopita.jpg` | Spanakopita | Alpha, CC BY-SA 2.0, via Wikimedia Commons |
| `omelette.jpg` | Omelette | Renee Comet, National Cancer Institute, public domain |

`omelette.jpg` is kept with the set and is not used on a recipe card.
CC BY and CC BY-SA photographs stay under those terms; the attribution above
is also shown in the interface. Recipe wording is original and not taken from
those pages.

`web/favicon.svg` is original.

## Generated and fetched recipe media

Bulk recipe photos are not stored in git. They live in the running profile under
`<profile>/media/recipes/` as `<slug>-full.webp` (1200 px) and `<slug>-thumb.webp`
(600 px), produced by `python -m chow_chart.media_pipeline`. Each recipe's
`photo_credit` column shows the credit line. Open-license hits record source URL,
author, and license; run
`python -m chow_chart.media_pipeline --export-attribution docs/local-media-attributions.md`
to export the full table for the photos currently in a profile.
