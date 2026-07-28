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
| Calories | ~2,100 |
| Protein | 175 g |
| Fiber | 40–45 g |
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
  recipes.json      all recipes, keyed by slug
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

---

## Adding a week

1. Copy `data/week-01.json` to `data/week-02.json` and edit it.
2. Add any new recipes to `data/recipes.json`.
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
      "snack": "S1 Yogurt bowl",     // free text, links to the snacks page
      "dinner": "recipe-slug",
      "kcal": 2090, "protein": 170, "fiber": 47, "satfat": 13.3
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
    "macros": { "kcal": 550, "protein": 41, "carb": 40, "fat": 22, "fiber": 12, "satfat": 4 },
    "ingredients": ["..."],
    "method": ["..."],
    "note": "optional — the why behind the technique"
  }
}
```

---

## Printing

Every week sheet is laid out to fit one Letter page. Open the sheet and print;
navigation and buttons are hidden automatically. Turn on "Background graphics"
if you want the shaded panels.

---

General nutrition information. Not medical advice — talk to a clinician before
making changes that matter.
