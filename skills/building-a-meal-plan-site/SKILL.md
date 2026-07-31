---
name: building-a-meal-plan-site
description: Use when writing recipes, a weekly meal schedule, a grocery list, or any document that states calories, protein, fiber, sodium or other macros per meal or per day.
---

# Building a meal plan whose numbers are true

## Overview

**Every macro is computed from ingredient weights. None is ever typed by hand.**

Hand-entered macro tables drift. Not might — do. A recipe gets an extra
tablespoon of oil, a portion changes, an optional add-on appears in a day total
but not in the recipe, and nothing catches it because the numbers are prose. A
plan that misstates protein by 8% is worse than no plan: the person believes
they're hitting a target they're missing.

The fix is structural. Nutrition lives in one table keyed per 100 g. Recipes
reference it by ingredient and gram weight. Day totals are the sum of their
meals, computed at build time. **There is no `macros` field anywhere to get out
of sync**, and a portion change that breaks a target fails the build.

## The data model

Three files, one direction of dependency: `week → recipes → ingredients`.

```
data/
  config.json       site title + the per-day limits the build enforces
  ingredients.json  nutrition per 100 g, one entry per food
  recipes.json      recipes as {ref, grams} lines
  week-01.json      one file per week; days name recipes, nothing else
```

```jsonc
// ingredients.json — per 100 g edible portion, every field required
"chicken-breast-raw": { "name": "chicken breast, raw skinless",
  "kcal": 120, "protein": 22.5, "carb": 0, "fat": 2.6,
  "fiber": 0, "satfat": 0.6, "sodium": 45 }

// recipes.json — `display` is what the reader sees, `ref`×`g` is what counts
"slow-roasted-salmon": {
  "code": "D1", "name": "Slow-Roasted Salmon",
  "category": "Dinner", "time": "30 min", "servings": 1,
  "qty": [
    { "ref": "salmon-atlantic-raw", "g": 150,
      "display": "5¼ oz salmon fillet, skin on (raw weight)" },
    { "ref": "salt-added", "g": 0.8, "display": "salt for the fish (⅛ tsp)" }
  ],
  "method": ["..."]
}

// week-NN.json — a day names its meals. It carries NO macro fields.
{ "day": "Mon", "training": "Strength A", "strength": true,
  "breakfast": "recipe-slug", "lunch": "recipe-slug",
  "snack": "S1", "dinner": "recipe-slug" }
```

Full field reference: `references/data-model.md`.

## Setting it up

Copy the assets into the new project and build:

```sh
A="${CLAUDE_PLUGIN_ROOT:?}/skills/building-a-meal-plan-site/assets"
mkdir -p scripts assets data

cp "$A/build.py" "$A/pdf.sh"        scripts/
cp "$A/style.css"                   assets/
cp "$A/ingredients.seed.json"       data/ingredients.json
cp "$A/recipes.seed.json"           data/recipes.json
cp "$A/week-01.seed.json"           data/week-01.json
python3 scripts/build.py
```

Run this from the new project's root. The directories do not exist yet, hence
the `mkdir -p`; the assets live in the installed plugin, not in your project,
hence `$A`.

**Copy all three seeds.** The build needs a recipes file and at least one week
file; without them it aborts. The recipe and week seeds are throwaway
scaffolding — three recipes and a repeating week, there so the first build
succeeds and you can see the shape before replacing them.

`ingredients.seed.json` is ~110 foods with USDA per-100 g values already
entered — the tedious part, done. It deliberately spans cuisines: soy sauce,
miso, gochujang, fish sauce and coconut milk; tortillas, pinto beans and
salsa; basmati, red lentils and chickpea flour; harissa, couscous, bulgur and
preserved lemon. Add to it; don't start from empty.

Note the sodium column on the condiments. Fish sauce is 7,851 mg/100 g and
regular soy sauce 5,493 — a plan built on them needs those numbers visible,
which is exactly why they are entries rather than hand-waved seasoning.

`pdf.sh` wants GNU `timeout`; stock macOS has neither it nor `gtimeout`
(`brew install coreutils`). Without it the script still runs, just unbounded.

Set `data/config.json` to the person's title and their per-day ceilings from
their targets:

```jsonc
{ "site_title": "...", "tagline": "...",
  "limits": { "satfat": [16, "max"], "sodium": [2300, "max"] } }
```

Generated HTML is committed so GitHub Pages serves it with no build step.

## The four conventions that keep numbers honest

These are where computed plans still go wrong. Each one silently moves a day's
totals by 5–15% if you get it wrong.

1. **Meat and fish weights are raw** unless the ref says `-cooked`. Protein is
   conserved through cooking; water is not. 6 oz raw and 6 oz cooked are
   materially different portions, and mixing them is the single most common way
   a plan overstates protein. Where a recipe genuinely uses a cooked weight —
   chicken portioned from a batch cook — use the `-cooked` ref and label the
   display line as such.

2. **Canned legume sodium assumes drained *and rinsed*** — roughly 40% below
   drained-only. Every recipe must then actually say to rinse, and the grocery
   list must repeat it. Skip the rinse and the day runs ~300 mg over.

3. **Salt added in cooking is weighed, not hand-waved.** Any recipe that seasons
   with salt carries an explicit `salt-added` line with a gram weight, so that
   sodium lands in the totals instead of vanishing. It contributes nothing but
   sodium.

4. **Assumptions about a product go in the ingredient entry and on the grocery
   list.** No-salt-added crushed tomatoes and low-sodium broth are different
   foods from the default ones. If the numbers assume it, the shopping list must
   say it. The gram totals on the grocery page are computed from the recipes;
   the aisle list beneath them is where "rinsed", "no-salt-added" and
   "low-sodium" get said.

Document all four in the project README. The person following the plan needs
them as much as the next agent editing it.

## What the build refuses to do

These guards exist because each corresponds to an error that actually shipped:

| Guard | Without it |
|---|---|
| Unknown ingredient `ref` → `KeyError` | A typo'd ref silently scores zero |
| Ingredient missing any nutrient field → build aborts | Sodium summed as 0 while the site advertised a sodium target |
| Unknown `config.json` limit key or direction → build aborts | One typo (`"sat_fat"`) silently disables every limit |
| Recipe slug not `[a-z0-9-]` → build aborts | A slug is a filename: `../index` overwrites the landing page |
| Meal naming an unknown recipe → aborts, naming day and slug | A day silently drops a meal and looks more achievable than it is |
| Day totals computed from meals, never read from the file | Day totals that don't equal their own meals |
| Grocery quantities summed as whole batches | A hand-typed list drifting from the recipes — or a computed one telling you to buy half a pot |
| Every data string escaped, inline formatting restored | A shared recipe putting `<script>` on the published page |
| Any day breaching a configured limit → **exit 1** | A portion change quietly breaks a target |

Limits compare against **unrounded** totals, so a day at 15.951 g doesn't fail a
16 g ceiling just because it displays as 16.0.

**Chain the build with `&&` when committing.** Pages are written before the
limit check runs, so the site stays inspectable on failure — but
`python3 scripts/build.py; git add -A` would happily commit a breaching week.
Use `python3 scripts/build.py && git add -A && git commit`.

Never work around a guard by adding a fallback value. If an ingredient is
missing sodium, find the sodium.

## Optional add-ons must be in or out

If a recipe has an "optional 2 hard-boiled eggs" step, the day either includes
it or it doesn't. A day total computed *with* the eggs against a recipe that
labels them optional is a plan that lies to whoever follows it literally — and
it is undetectable by eye. Fold optional items into the base recipe, or model
them as an explicit variant with its own qty list.

## Printing

Week sheets are laid out to fit one Letter page; `scripts/pdf.sh [week]`
renders and **verifies the result is genuinely one page**. It uses a throwaway
Chrome profile and reaps strays from interrupted runs — a leftover headless
Chrome holds the profile lock and makes every later run hang. If it warns about
a second page, trim panel text in the week JSON or adjust the `@media print`
block in `style.css`; those font sizes are tuned to just fit.

## Common mistakes

| Mistake | Consequence |
|---|---|
| Typing a macro figure anywhere | The drift this whole design prevents |
| Adding a `macros` field to a recipe | Two sources of truth, one of them wrong |
| Putting day totals in the week file | They stop matching their own meals |
| Cooked weight against a raw ref | Overstates protein ~30% on that item |
| Forgetting the `salt-added` line | Sodium target met on paper only |
| Defaulting a missing nutrient to 0 | Silent undercount; defeats the guard |
| Publishing before review | See **reviewing-a-meal-plan** |

## Next

**Do not publish yet.** Run **reviewing-a-meal-plan** first — computed macros
remove one class of error, not all of them, and the remaining classes are the
ones a reader would follow into a bad outcome.
