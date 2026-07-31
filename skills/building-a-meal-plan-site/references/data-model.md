# Data model reference

Four files under `data/`. Dependency runs one way: `week → recipes →
ingredients`. Nothing points back up, and no file duplicates a number computed
in another.

---

## `config.json`

```jsonc
{
  "site_title": "Weekly Meal Plans",
  "tagline": "Shown under the title on the landing page.",
  "limits": {
    "satfat":  [16, "max"],     // flag any day AT OR ABOVE 16 g
    "sodium":  [2300, "max"],
    "protein": [165, "min"]     // flag any day BELOW 165 g
  }
}
```

Limits come from the person's targets. Any breach prints the offending days and
**exits 1** — the build fails rather than shipping a week that misses a target.
Nutrient keys are any of `kcal protein carb fat fiber satfat sodium`.

Omit the file and the defaults apply (satfat 16, sodium 2300).

Limit keys are **validated at startup** against the seven nutrient names, and
the direction against `min`/`max`. A typo (`"sat_fat"`, `"MAX"`) aborts the
build rather than silently disabling the guard — which is what it used to do.

`sheetNote` and `groceryNote` in the week file carry the one-line reminders
under the week number and the grocery list. They live in data because they are
plan-specific: hardcoding them shipped one person's health directives onto
everybody else's site.

---

## `ingredients.json`

Per 100 g edible portion. One entry per food.

```jsonc
"lentils-cooked": { "name": "lentils, cooked",
  "kcal": 116, "protein": 9.0, "carb": 20.1, "fat": 0.4,
  "fiber": 7.9, "satfat": 0.1, "sodium": 2 }
```

**All seven nutrient fields are required.** A missing field aborts the build —
it would otherwise sum as a silent zero, which is exactly how a sodium target
once went untracked while the site still advertised it.

Keys beginning `_` are treated as comments and skipped. Use them to record
sourcing and the conventions the numbers assume:

```jsonc
"_comment": "Per 100 g. USDA FoodData Central. Meat and fish are RAW unless the key says -cooked.",
"_comment_sodium": "Canned legumes are DRAINED AND RINSED (~60% of drained-only)."
```

### Naming conventions

| Suffix | Meaning |
|---|---|
| `-raw` | Raw weight. **The default for meat and fish.** |
| `-cooked` | Cooked weight. Only for genuinely cooked portions, e.g. from a batch cook. |
| `-dry` | Uncooked weight. The default for grains and legumes is *cooked*, so mark dry explicitly. |
| `-canned` | Canned, drained and rinsed. |

Special ref: **`salt-added`** — sodium only, every other field zero. Every
recipe that seasons with salt carries one, with a gram weight. Without it that
sodium disappears from the totals.

---

## `recipes.json`

```jsonc
"slow-roasted-salmon": {
  "code": "D1",
  "name": "Slow-Roasted Salmon",
  "category": "Breakfast|Lunch|Dinner|Snack",
  "time": "30 min",
  "servings": 1,                 // optional; macros are divided by it
  "qty": [
    { "ref": "salmon-atlantic-raw", "g": 150,
      "display": "5¼ oz salmon fillet, skin on (raw weight)" }
  ],
  "method": ["Heat the oven to 275°F.", "..."],
  "note": "optional — the why behind the technique",
  "variantNote": "optional — an italic line under the ingredients"
}
```

- `ref` must exist in `ingredients.json` or the build raises `KeyError`.
- `g` is the gram weight actually used. `display` is only the human-readable
  line; changing it changes nothing about the numbers.
- **There is no `macros` field.** Macros are derived from `ref × g`.
- Put the doneness endpoint in `method` — see **reviewing-a-meal-plan**.

### Variant sets (snacks)

One entry can hold interchangeable options, each with its own `qty`:

Variant sets carry the **same required fields as any other recipe** — `code`,
`name`, `category`, `time` — plus `variants`. The entry may be named anything;
there is no required `"snacks"` key.

```jsonc
"snacks": {
  "code": "S",
  "name": "Snacks",
  "category": "Snack",
  "time": "2 min",
  "isVariantSet": true,
  "variants": [
    { "code": "S1", "name": "Greek yogurt + berries",
      "detail": "shown on the recipe page",
      "qty": [ { "ref": "greek-yogurt-nonfat", "g": 200 } ] }
  ],
  "extra": "optional footnote under the options"
}
```

A day references a variant by its `code` (`"snack": "S1"`).

---

## `week-NN.json`

```jsonc
{
  "week": 2,
  "subtitle": "shown on the archive card",
  "targets": [ { "value": "2,100", "label": "calories" } ],
  "days": [
    {
      "day": "Mon",
      "training": "Strength A",
      "strength": true,          // draws the accent rule; marks a lift day
      "breakfast": "recipe-slug",
      "lunch": "recipe-slug",
      "snack": "S1",
      "dinner": "recipe-slug",
      "dinnerNote": "optional italic parenthetical",
      "breakfastOverride": { "egg-whole": 50 }   // per-day gram override
    }
  ],
  "panels": [ /* the boxes under the table */ ],
  "grocery": { "Section name": ["item", "item"] },
  "swaps": ["Trout → arctic char"]
}
```

- **A day carries no macro fields.** Totals are computed from its four meals.
- `breakfast`/`lunch`/`dinner` take recipe slugs, and **every one must
  resolve**. Day totals are summed from the four meals, so a meal the build
  cannot price would silently make the day look more achievable than it is;
  an unknown slug aborts with the day and the slug named. (Sketching a week
  with `"leftovers"` does not work — add a recipe, even a stub.)
- `snack` is optional; omit it for a three-meal day. Slugs must match
  `[a-z0-9][a-z0-9-]*` — they become filenames and links.
- `breakfastOverride` maps `ref → replacement grams` for that day only — use it
  for a documented variation rather than duplicating a whole recipe.
- `targets` is display only. The numbers the build *enforces* are in
  `config.json`.

Weeks are tracked by number, never by date. Adding `week-03.json` doesn't
disturb the earlier ones; the highest number becomes "current" on the landing
page and the rest move to the archive.

---

## Grocery lists

The grocery page has two parts.

**"What the week needs" is computed** — the build sums every ingredient across
the week's meals and prints gram totals with an ounce/pound approximation. You
do not write it and you cannot get it wrong. Pantry seasonings (salt, spices,
garlic, acids) are excluded by the `PANTRY` set in `build.py`; they are counted
in the macros, they just aren't worth a gram figure on a shopping list.

**`grocery` in the week file is the optional aisle-organized list** on top of
that — the human shopping view, and the place to record the *product
assumptions the numbers depend on*: "canned chickpeas, **rinsed**",
"no-salt-added crushed tomatoes", "low-sodium broth". The ingredient table
assumes them; the shopping trip is where that assumption is kept or broken.
Quantities here are prose — the computed table above is the authority.

---

## Markup in text fields

**Every string from `data/` is escaped before it reaches the page**, then a
small inline set is restored: `<strong> <b> <em> <i> <sup> <sub> <code>
<small> <br>` and HTML entities like `&mdash;`. Nothing else survives — no
attributes at all, so `<a href>`, `<img onerror>`, `<script>` and inline
handlers become visible text rather than markup.

This matters because recipe and week JSON is agent-generated and gets shared. An
earlier version interpolated about fifteen fields raw and relied on a
documented rule that you must not paste third-party content into them; a scraped
recipe carrying `<img src=x onerror=…>` became executable markup on a published
page. Documentation is not a boundary — the escaping is.

Two consequences for authoring:

- **Write `&lt;` for a literal less-than**, or just write it plainly: `reduce
  until <¼ cup remains` renders correctly because the escaper handles it.
- **`&` and quotes are safe** anywhere now. `salt & pepper` needs no escaping.

If you genuinely need a link in a panel, put it in `config.json`'s
`plugin.body`, which is the one field intended to carry one.

## Grocery lists

The grocery page has two parts.

**"What the week needs" is computed** — the build sums every ingredient across
the week's meals and prints gram totals with an ounce/pound approximation. You
do not write it and you cannot get it wrong. Pantry seasonings (salt, spices,
garlic, acids) are excluded by the `PANTRY` set in `build.py`; they are counted
in the macros, they just aren't worth a gram figure on a shopping list.

**`grocery` in the week file is the optional aisle-organized list** on top of
that — the human shopping view, and the place to record the *product
assumptions the numbers depend on*: "canned chickpeas, **rinsed**",
"no-salt-added crushed tomatoes", "low-sodium broth". The ingredient table
assumes them; the shopping trip is where that assumption is kept or broken.
Quantities here are prose — the computed table above is the authority.

---

## HTML vs text fields

**Some fields are raw HTML sinks and some are escaped.** This is deliberate —
panels and notes legitimately carry `<strong>`, `<em>`, `&mdash;` — but it means
the two tiers are not interchangeable.

| Escaped (safe for any text) | Raw HTML (markup renders) |
|---|---|
| recipe `name`, week `subtitle`, grocery section titles, page titles, snack `code`/`name` on the sheet | `panels` (all fields), `swaps`, `grocery` items, `method` steps, ingredient `display`, `note`, `variantNote`, `extra`, variant `detail`, `targets`, `day`, `training`, `sheetNote`, `groceryNote`, config `tagline` and `plugin.body` |

Two consequences:

- **A literal `<` or `&` in a raw field breaks the page.** Write `reduce until
  &lt;¼ cup remains`, not `< 1/4 cup`.
- **Never populate a raw field from content you did not author.** These pages
  are committed and published; text that arrived from a third party (a shared
  export, a scraped recipe) must not land in one.
