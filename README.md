# Weekly Meal Plans

A high-protein Mediterranean meal-plan rotation. Each week is a single printable
sheet — seven days, macros per day, every meal linked to its recipe.

**→ [View the site](https://seanperkins.github.io/weekly-meal-plans/)**

Plans are tracked by **week number**, not by date. Week 1, Week 2, and so on.
Adding a new week doesn't disturb the old ones.

---

## Targets

Each day is built to land near:

| | |
|---|---|
| Calories | ~2,000 |
| Protein | 170 g |
| Fiber | 45–58 g |
| Saturated fat | under 16 g |
| Added sugar | under 25 g |
| Sodium | under 2,300 mg |

The pattern is Mediterranean with "portfolio" additions layered on — oats and
barley for beta-glucan, soy foods, legumes daily, nuts daily, oily fish three
times a week.

---

## Structure

```
data/
  ingredients.json  nutrition per 100 g, one entry per food
  recipes.json      all recipes, with ingredient refs + gram weights
  week-01.json      one file per week
scripts/
  build.py          generates the HTML
assets/
  style.css         shared stylesheet (screen, print, light, dark)
index.html          landing page — generated
weeks/week-NN/      sheet + grocery list — generated
recipes/            one page per recipe — generated
```

Generated HTML is committed so GitHub Pages can serve it directly with no build
step.

## How the numbers work

**Every macro on this site is computed, never typed.** `data/ingredients.json`
holds per-100 g values for each food; each recipe lists its ingredients as
`{ref, grams}`; the build sums them. Day totals are the sum of their four meals,
computed at build time.

This is deliberate. An earlier version of this plan had hand-entered macro tables,
and a review found they had drifted badly from the ingredient lists — day totals
that didn't equal their meals, protein figures that assumed cooked weights against
recipes using raw ones, and a snack line claiming 0 g carb for a bowl of yogurt and
berries. Deriving the numbers makes that class of error impossible.

Four conventions worth knowing:

- **Meat and fish weights are raw** unless a line says otherwise. The one exception
  is the salad chicken, which is a cooked weight taken from the prep-day batch and
  is labelled as such. Protein is conserved through cooking; water is not, so 6 oz
  raw and 6 oz cooked are materially different portions.
- **Sodium assumes you rinse.** Canned legumes carry drained-*and-rinsed* values,
  about 40% below drained-only. Every recipe says to rinse and the grocery list
  repeats it; skip it and each day runs roughly 300 mg higher than the sheet says.
  Crushed tomatoes assume no-salt-added and broth assumes low-sodium, both as
  specified on the grocery list.
- **Salt added in cooking is weighed, not hand-waved.** Recipes that season with
  salt carry an explicit `salt-added` line, so that sodium lands in the totals
  instead of vanishing. It contributes nothing but sodium.
- **The build prints the week's computed means** and flags any day at or above
  16 g saturated fat or 2,300 mg sodium, so a portion change that breaks a target
  fails loudly. An ingredient missing any nutrient field fails the build outright
  rather than summing as a silent zero.

---

## Adding a week

1. Copy `data/week-01.json` to `data/week-02.json` and edit it.
2. Add any new recipes to `data/recipes.json`, and any new foods to
   `data/ingredients.json`. An unknown ingredient ref fails the build loudly
   rather than silently scoring zero.
3. Run the build and commit:

```sh
python3 scripts/build.py
git add -A && git commit -m "Add week 2" && git push
```

The newest week automatically becomes "current" on the landing page. Older weeks
stay reachable in the archive.

### Week file shape

```jsonc
{
  "week": 2,
  "subtitle": "shown on the archive card",
  "targets": [ { "value": "2,100", "label": "calories" } ],
  "days": [
    {
      "day": "Mon",
      "training": "Strength A",
      "strength": true,              // draws the accent rule + marks it a lift day
      "breakfast": "recipe-slug",
      "lunch": "recipe-slug",
      "snack": "S1",                 // a snack variant code from recipes.json
      "dinner": "recipe-slug"
      // no macro fields — day totals are computed from the four meals
    }
  ],
  "panels": [ /* the three boxes under the table */ ],
  "grocery": { "Section name": ["item", "item"] },
  "swaps": ["Trout → arctic char"]
}
```

`breakfast`, `lunch` and `dinner` take recipe slugs — the keys in
`recipes.json`. Anything that isn't a known slug renders as plain text, so
partial weeks are fine. Optional `breakfastNote` / `lunchNote` / `dinnerNote`
add an italic parenthetical.

### Recipe shape

```jsonc
{
  "recipe-slug": {
    "code": "D1",
    "name": "Slow-Roasted Salmon",
    "category": "Breakfast|Lunch|Dinner|Snack",
    "time": "30 min",
    "servings": 1,                       // optional; macros are divided by it
    "qty": [
      { "ref": "salmon-atlantic-raw", "g": 150,
        "display": "5¼ oz salmon fillet, skin on (raw weight)" },
      { "ref": "salt-added", "g": 0.8,
        "display": "salt for the fish (about ⅛ tsp)" }
    ],
    "method": ["..."],
    "note": "optional — the why behind the technique"
  }
}
```

`ref` points at a key in `ingredients.json`; `g` is the gram weight; `display` is
the human-readable line shown on the page. Macros are derived from `ref` × `g` —
there is no `macros` field to get out of sync.

---

## Printing and PDFs

Every week sheet is laid out to fit one Letter page. Open the sheet and print;
navigation and buttons are hidden automatically. Turn on "Background graphics"
if you want the shaded panels.

To generate a PDF instead:

```sh
scripts/pdf.sh          # newest week
scripts/pdf.sh 2        # a specific week
scripts/pdf.sh 2 --open # render and open it
```

It writes `weeks/week-NN/week-NN.pdf`, verifies the result is genuinely one page,
and rebuilds the HTML so the sheet's "Download PDF" button appears. **Commit the
PDF** — the published sheet links to it.

The script uses a throwaway Chrome profile and reaps strays from interrupted
runs, because a leftover headless Chrome holds the profile lock and makes every
later run hang. If it warns that the output ran to two pages, either trim the
panel text in that week's JSON or adjust the `@media print` block in
`assets/style.css` — the font sizes there are tuned to just fit.

---

## Private kitchen loop

Local tools that plan and shop against a `kitchen-inventory` checkout. Reports
and drafts land in the gitignored `private/` folder, and `build.py` reads
neither that folder nor the inventory.

```sh
python3 scripts/kitchen_loop.py grocery --week 2       # buy / check shelf / already have
python3 scripts/kitchen_loop.py readiness              # recipes ranked by what is on hand
python3 scripts/kitchen_loop.py plan-week --week 3     # draft in private/ (--style varied)
python3 scripts/kitchen_loop.py promote-week --week 3  # write data/week-03.json
python3 scripts/kitchen_loop.py cook S4+ --dry-run     # drop --dry-run to apply
python3 scripts/kitchen_loop.py shop --week 2 --all-buy --dry-run  # or --refs a,b
python3 scripts/kitchen_loop.py undo <undoId>
python3 scripts/kitchen_server.py                      # dashboard at http://127.0.0.1:3001
```

The kitchen is expected at `../../kitchen-inventory` relative to this repo; set
`KITCHEN_INVENTORY_DIR` or pass `--kitchen-dir` otherwise. Stock changes need
Node, either through the running kitchen server or its command-line tool.

`promote-week` keeps only the draft's recipe slugs and snack codes and
regenerates the rest of the week file. It never runs git, so review the file,
build and commit yourself.

---

## Building one of these for someone else

This repo doubles as a Claude Code plugin. The five skills in [`skills/`](skills/)
cover the whole pipeline — reading a health export, deriving targets, comparing
plan options, building the plan so its macros are computed rather than typed,
and reviewing it before it ships.

```
/plugin marketplace add seanperkins/weekly-meal-plans
/plugin install health-plan@weekly-meal-plans
```

The build tooling in `scripts/` ships with the plugin as reusable assets, along
with ~65 foods of USDA seed data.

---

General nutrition information. Not medical advice — talk to a clinician before
making changes that matter.
