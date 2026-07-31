#!/usr/bin/env python3
"""
Build the static site from data/.

  python3 scripts/build.py

Reads   data/recipes.json  and  data/week-*.json
Writes  index.html, weeks/week-NN/{index,grocery}.html, recipes/*.html

To add a new week: copy data/week-01.json to data/week-02.json, edit it,
re-run this script, commit. Nothing else needs touching.
"""

import json
import pathlib
import re
import html

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

KEYS = ("kcal", "protein", "carb", "fat", "fiber", "satfat", "sodium")


def _config():
    """Site title, tagline, and the per-day ceilings the build enforces.

    Lives in data/config.json so this script is not specific to one person's
    plan. The limits are what makes a bad portion change fail loudly instead
    of quietly shipping -- main() exits 1 on any breach.
    """
    path = DATA / "config.json"
    cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg.setdefault("site_title", "Weekly Meal Plans")
    cfg.setdefault("tagline", "One sheet per week, recipes behind every link.")
    # nutrient -> (limit, direction). "max" flags at or above; "min" flags below.
    cfg.setdefault("limits", {"satfat": [16, "max"], "sodium": [2300, "max"]})

    # Validate now, loudly. An unrecognised nutrient key used to fall through
    # `c.get(nutrient) is None -> continue`, so a single typo ("sat_fat",
    # "Sodium", "maximum") silently disabled the guard this whole build is
    # built around -- in the one file every new user is told to hand-edit.
    if not isinstance(cfg["limits"], dict):
        raise SystemExit('config.json: "limits" must be an object')
    for k, spec in cfg["limits"].items():
        if k not in KEYS:
            raise SystemExit(
                f"config.json: unknown limit nutrient {k!r}.\n"
                f"  valid: {', '.join(KEYS)}")
        if not (isinstance(spec, (list, tuple)) and len(spec) == 2
                and isinstance(spec[0], (int, float)) and spec[1] in ("min", "max")):
            raise SystemExit(
                f'config.json: limits[{k!r}] must be [number, "min"|"max"], got {spec!r}')
    return cfg


CONFIG = _config()
SITE_TITLE = CONFIG["site_title"]
TAGLINE = CONFIG["tagline"]


def read(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))




# --------------------------------------------------------------------------
# nutrition engine — macros are COMPUTED from data/ingredients.json,
# never hand-entered. This is the fix for the round-1 review finding that
# the macro tables were not derived from the ingredient lists.
# --------------------------------------------------------------------------

def zero():
    return {k: 0.0 for k in KEYS}


def add(into, other, mult=1.0):
    for k in KEYS:
        into[k] += other.get(k, 0.0) * mult
    return into


def macros_from_qty(qty, ING, servings=1):
    """Sum a list of {ref, g} against the per-100 g ingredient table."""
    total = zero()
    for line in qty or []:
        ref = line["ref"]
        if ref not in ING:
            raise KeyError(f"unknown ingredient ref: {ref}")
        add(total, ING[ref], line["g"] / 100.0)
    if servings and servings != 1:
        for k in KEYS:
            total[k] /= servings
    return total


def macros_for_recipe(r, ING, override=None):
    """Compute a recipe's macros. `override` maps ref -> replacement grams."""
    qty = r.get("qty")
    if qty is None:
        return zero()
    if override:
        qty = [dict(line, g=override.get(line["ref"], line["g"])) for line in qty]
    return macros_from_qty(qty, ING, r.get("servings", 1))


def rounded(m):
    return {
        "kcal": int(round(m["kcal"])),
        "protein": round(m["protein"], 1),
        "carb": round(m["carb"], 1),
        "fat": round(m["fat"], 1),
        "fiber": round(m["fiber"], 1),
        "satfat": round(m["satfat"], 1),
        "sodium": int(round(m["sodium"])),
    }


def attach_macros(recipes, ING):
    """Populate .macros on every recipe and every snack variant."""
    for slug, r in recipes.items():
        if r.get("isVariantSet"):
            for v in r["variants"]:
                v["macros"] = rounded(macros_from_qty(v["qty"], ING))
            r["macros"] = r["variants"][0]["macros"]
        else:
            r["macros"] = rounded(macros_for_recipe(r, ING))
    return recipes


def snack_lookup(recipes):
    """code -> variant, across every variant set in recipes.json.

    Any entry with isVariantSet works; there is no required entry named
    "snacks". Hardcoding that name meant a project without one died on a bare
    KeyError before rendering a single page.
    """
    out = {}
    for r in recipes.values():
        if r.get("isVariantSet"):
            for v in r.get("variants", []):
                out[v["code"]] = v
    return out


def compute_day(d, recipes, ING):
    """Sum a day from its four component meals. Totals are never hand-entered.

    A meal naming something that is not a known recipe slug is an error here,
    not a fallback: a day that silently drops a meal reports a total that is
    wrong in the direction of looking achievable. references/data-model.md must
    not promise that unknown slugs "render as plain text" -- meal_cell does
    that, but compute_day runs first.
    """
    snacks = snack_lookup(recipes)
    total = zero()
    parts = []
    where = f'week day {d.get("day", "?")!r}'

    def meal(kind, override=None):
        slug = d.get(kind)
        if slug is None:
            raise SystemExit(f"{where}: missing {kind!r}")
        if slug not in recipes:
            raise SystemExit(
                f"{where}: {kind} {slug!r} is not a recipe slug in recipes.json.\n"
                f"  Day totals are summed from the four meals, so every meal must "
                f"resolve. Add the recipe, or fix the slug.")
        m = macros_for_recipe(recipes[slug], ING, override)
        add(total, m); parts.append((kind, m))

    meal("breakfast", d.get("breakfastOverride"))
    meal("lunch")

    code = d.get("snack")
    if code is not None:
        if code not in snacks:
            raise SystemExit(
                f"{where}: snack {code!r} is not a variant code in recipes.json.\n"
                f"  known codes: {', '.join(sorted(snacks)) or '(none defined)'}")
        sm = macros_from_qty(snacks[code]["qty"], ING)
        add(total, sm); parts.append(("snack", sm))

    meal("dinner")

    d["computed"] = rounded(total)
    d["exact"] = dict(total)      # limits compare against this, not the rounded copy
    d["_parts"] = parts
    return d["computed"]


def page(title, body, depth, description="", extra_head=""):
    """Wrap body content in the full HTML shell. `depth` = folders below root."""
    up = "../" * depth
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(description or TAGLINE)}">
<link rel="stylesheet" href="{up}assets/style.css">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>&#127859;</text></svg>">
{extra_head}</head>
<body>
<div class="sheet">
{body}
</div>
</body>
</html>
"""


def footer(depth, left=""):
    up = "../" * depth
    left = left or f'<a href="{up}index.html">All weeks</a> · <a href="{up}recipes/index.html">All recipes</a>'
    return f"""  <footer>
    <span>{left}</span>
    <span>General nutrition information — not medical advice.</span>
  </footer>"""


# --------------------------------------------------------------------------
# recipe pages
# --------------------------------------------------------------------------

def recipe_page(slug, r):
    m = r["macros"]
    macro_bits = [
        f'<span><b>{m["kcal"]}</b> kcal</span>',
        f'<span><b>{m["protein"]} g</b> protein</span>',
        f'<span><b>{m["carb"]} g</b> carb</span>',
        f'<span><b>{m["fat"]} g</b> fat</span>',
        f'<span><b>{m["fiber"]} g</b> fiber</span>',
        f'<span><b>{m["satfat"]} g</b> sat fat</span>',
        f'<span><b>{m["sodium"]:,} mg</b> sodium</span>',
    ]

    if r.get("variants"):
        def vm(v):
            x = v["macros"]
            return (f'{x["kcal"]} kcal · {x["protein"]} g protein · '
                    f'{x["fiber"]} g fiber · {x["satfat"]} g sat fat · '
                    f'{x["sodium"]:,} mg sodium')
        variants = "".join(
            f'<div class="variant"><div class="vh">{v["code"]} — {v["name"]}</div>'
            f'<div class="vm">{vm(v)}</div><div>{v["detail"]}</div></div>'
            for v in r["variants"]
        )
        main = f'<div class="sec"><h2>Options</h2>{variants}</div>'
        if r.get("extra"):
            main += f'<div class="note">{r["extra"]}</div>'
    else:
        ing = "".join(f'<li>{q["display"]}</li>' for q in r.get("qty", []))
        met = "".join(f"<li>{s}</li>" for s in r["method"])
        main = f"""  <div class="cols">
    <div><h2>Ingredients</h2><ul>{ing}</ul></div>
    <div><h2>Method</h2><ol>{met}</ol></div>
  </div>"""
        if r.get("variantNote"):
            main += f'\n  <div class="note">{r["variantNote"]}</div>'
        if r.get("note"):
            main += f'\n  <div class="note">{r["note"]}</div>'

    body = f"""  <a class="crumb" href="../recipes/index.html">&larr; All recipes</a>
  <header>
    <h1>{html.escape(r["name"])}</h1>
    <div class="sub">{r["code"]} · {r["category"]} · {r["time"]}</div>
  </header>
  <div class="macrobar">{"".join(macro_bits)}</div>
{main}
{footer(1)}"""
    return page(f'{r["name"]} — {SITE_TITLE}', body, depth=1,
                description=f'{r["name"]}: {m["kcal"]} kcal, {m["protein"]} g protein.')


def recipe_index(recipes):
    order = ["Breakfast", "Lunch", "Dinner", "Snack"]
    secs = []
    for cat in order:
        cards = []
        for slug, r in recipes.items():
            if r["category"] != cat:
                continue
            m = r["macros"]
            meta = (f'{m["kcal"]} kcal · {m["protein"]} g protein'
                    if not r.get("variants") else f'{len(r["variants"])} options')
            cards.append(
                f'<a class="card" href="{slug}.html">'
                f'<div class="code">{r["code"]}</div>'
                f'<div class="title">{html.escape(r["name"])}</div>'
                f'<div class="meta">{meta} · {r["time"]}</div></a>'
            )
        if cards:
            secs.append(f'<div class="sec"><h2>{cat}</h2><div class="grid">{"".join(cards)}</div></div>')

    body = f"""  <a class="crumb" href="../index.html">&larr; All weeks</a>
  <header>
    <h1>Recipes</h1>
    <div class="sub">Every recipe in the rotation</div>
  </header>
{"".join(secs)}
{footer(1, '<a href="../index.html">All weeks</a>')}"""
    return page(f"Recipes — {SITE_TITLE}", body, depth=1,
                description="All recipes in the weekly meal plan rotation.")


# --------------------------------------------------------------------------
# week pages
# --------------------------------------------------------------------------

def meal_cell(recipes, slug, note=None):
    if slug not in recipes:
        return html.escape(slug)
    name = recipes[slug]["name"]
    extra = f' <em>({note})</em>' if note else ""
    return f'<a href="../../recipes/{slug}.html">{html.escape(name)}</a>{extra}'


def week_sheet(w, recipes):
    n = w["week"]
    pdf_name = f"week-{n:02d}.pdf"
    pdf_btn = (f'\n    <a class="btn" href="{pdf_name}">Download PDF</a>'
               if (ROOT / "weeks" / f"week-{n:02d}" / pdf_name).exists() else "")
    chips = "".join(
        f'<div class="chip"><span class="n">{t["value"]}</span><span class="l">{t["label"]}</span></div>'
        for t in w["targets"]
    )

    rows = []
    for d in w["days"]:
        cls = ' class="strength"' if d.get("strength") else ""
        sv = snack_lookup(recipes)[d["snack"]]
        snack_html = (f'<a href="../../recipes/snacks.html">'
                      f'{html.escape(sv["code"])} {html.escape(sv["name"])}</a>')
        c = d["computed"]
        rows.append(f"""      <tr{cls}>
        <td class="day">{d["day"]}<span class="train">{d["training"]}</span></td>
        <td>{meal_cell(recipes, d["breakfast"], d.get("breakfastNote"))}</td>
        <td>{meal_cell(recipes, d["lunch"], d.get("lunchNote"))}</td>
        <td>{snack_html}</td>
        <td>{meal_cell(recipes, d["dinner"], d.get("dinnerNote"))}</td>
        <td class="macros"><b>{c["protein"]:.0f} g</b><br>{c["kcal"]:,} kcal<br>
          <span style="font-size:.85em">{c["fiber"]:.0f} fib · {c["satfat"]:.1f} sat · {c["sodium"]:,} Na</span></td>
      </tr>""")

    panels = []
    for p in w["panels"]:
        inner = f'<h2>{p["title"]}</h2>'
        if p.get("highlight"):
            inner += f'<div class="rule-big">{p["highlight"]}</div>'
        if p.get("items"):
            inner += "<ul>" + "".join(f"<li>{i}</li>" for i in p["items"]) + "</ul>"
        if p.get("subtitle"):
            inner += f'<h2 style="margin-top:10px">{p["subtitle"]}</h2>'
            inner += "<ul>" + "".join(f"<li>{i}</li>" for i in p.get("subitems", [])) + "</ul>"
        panels.append(f"<div>{inner}</div>")

    body = f"""  <a class="crumb" href="../../index.html">&larr; All weeks</a>
  <div class="noprint-actions">
    <a class="btn" href="grocery.html">Grocery list</a>
    <a class="btn" href="../../recipes/index.html">All recipes</a>
    <a class="btn" href="javascript:window.print()">Print this sheet</a>{pdf_btn}
  </div>
  <header>
    <h1>Week {n}</h1>
    <div class="sub">{w.get("sheetNote", "")}</div>
  </header>

  <div class="targets">{chips}</div>

  <div class="tablewrap">
  <table>
    <thead>
      <tr><th>Day</th><th>Breakfast</th><th>Lunch</th><th>Snack</th><th>Dinner</th><th class="macros">Protein</th></tr>
    </thead>
    <tbody>
{chr(10).join(rows)}
    </tbody>
  </table>
  </div>

  <div class="panels">
{chr(10).join(panels)}
  </div>
{footer(2, f'<a href="../../index.html">All weeks</a> · <a href="grocery.html">Grocery list</a>')}"""
    return page(f"Week {n} — {SITE_TITLE}", body, depth=2,
                description=f"Week {n} meal plan: 7 days, macros and recipe links.")


# Ingredients that are pantry staples or seasoning: real, counted in the
# macros, but not worth a gram figure on a shopping list.
PANTRY = {"salt-added", "spices-dry", "cornstarch", "garlic", "ginger",
          "lemon-juice", "vinegar", "mustard-dijon", "cocoa-powder", "honey"}


def week_ingredients(w, recipes, ING):
    """Total grams of each ingredient the week actually consumes.

    This is what makes the grocery page's "computed from the recipes" subtitle
    true. It was a hand-typed list making that claim, which is exactly the
    drift this project's whole data model exists to prevent -- the quantities
    could disagree with the recipes and nothing would notice.
    """
    snacks = snack_lookup(recipes)
    totals = {}

    def take(qty, servings=1, override=None):
        for line in qty or []:
            g = (override or {}).get(line["ref"], line["g"])
            totals[line["ref"]] = totals.get(line["ref"], 0.0) + g / (servings or 1)

    for d in w["days"]:
        for kind in ("breakfast", "lunch", "dinner"):
            slug = d.get(kind)
            if slug in recipes:
                r = recipes[slug]
                take(r.get("qty"), r.get("servings", 1),
                     d.get("breakfastOverride") if kind == "breakfast" else None)
        if d.get("snack") in snacks:
            take(snacks[d["snack"]]["qty"])

    return {ref: g for ref, g in sorted(
        totals.items(), key=lambda kv: -kv[1]) if ref not in PANTRY}


def amount(grams):
    """A gram figure plus a shopping-friendly approximation."""
    if grams >= 1000:
        return f"{grams / 1000:.2f} kg <span class=\"approx\">({grams / 454:.1f} lb)</span>"
    if grams >= 100:
        return f"{grams:,.0f} g <span class=\"approx\">({grams / 28.35:.1f} oz)</span>"
    return f"{grams:,.0f} g"


def week_grocery(w, recipes=None, ING=None):
    n = w["week"]
    secs = []

    if recipes is not None:
        used = week_ingredients(w, recipes, ING)
        rows = "".join(
            f'<tr><td>{html.escape(ING[ref]["name"])}</td>'
            f'<td class="qty">{amount(g)}</td></tr>'
            for ref, g in used.items())
        secs.append(
            '<div class="sec"><h2>What the week needs</h2>'
            '<table class="grocery-computed"><tbody>' + rows + '</tbody></table>'
            '<div class="note">Summed from the recipes on this week\'s sheet — '
            'buy a little over. Seasonings and pantry staples are not listed.</div>'
            '</div>')
    for title, items in w.get("grocery", {}).items():
        lis = "".join(f"<li>{i}</li>" for i in items)
        secs.append(f'<div class="sec"><h2>{html.escape(title)}</h2><ul>{lis}</ul></div>')
    swaps = "".join(f"<li>{s}</li>" for s in w.get("swaps", []))
    if swaps:
        secs.append(f'<div class="sec"><h2>Swaps</h2><ul>{swaps}</ul></div>')

    body = f"""  <a class="crumb" href="index.html">&larr; Week {n}</a>
  <div class="noprint-actions">
    <a class="btn" href="index.html">Week {n} sheet</a>
    <a class="btn" href="javascript:window.print()">Print</a>
  </div>
  <header>
    <h1>Week {n} — Grocery List</h1>
    <div class="sub">Computed from the week's recipes</div>
  </header>
{"".join(secs)}
{f'  <div class="note">{w["groceryNote"]}</div>' + chr(10) if w.get("groceryNote") else ""}{footer(2, f'<a href="../../index.html">All weeks</a> · <a href="index.html">Week {n} sheet</a>')}"""
    return page(f"Week {n} Grocery List — {SITE_TITLE}", body, depth=2,
                description=f"Grocery list for week {n}.")


# --------------------------------------------------------------------------
# landing
# --------------------------------------------------------------------------

def landing(weeks, recipes):
    if not weeks:
        raise SystemExit(
            "no data/week-*.json found.\n"
            "  Copy assets/week-01.seed.json to data/week-01.json and edit it; "
            "see references/data-model.md.")
    if not weeks[-1].get("days"):
        raise SystemExit(f'week {weeks[-1].get("week", "?")} has no "days" entries')
    latest = weeks[-1]
    # Copy below quotes real figures for the current week, so it can never drift
    # from what the sheet says the way a hand-written summary does.
    _days = latest["days"]
    avg = {k: sum(d["computed"][k] for d in _days) / len(_days) for k in KEYS}
    mx = {k: max(d["computed"][k] for d in _days) for k in KEYS}
    _ln = latest["week"]
    _pn = f"week-{_ln:02d}.pdf"
    latest_pdf = (f'\n      <a class="btn" href="weeks/week-{_ln:02d}/{_pn}">Download PDF</a>'
                  if (ROOT / "weeks" / f"week-{_ln:02d}" / _pn).exists() else "")
    cards = []
    for w in reversed(weeks):
        n = w["week"]
        tag = " · current" if w is latest else ""
        cards.append(
            f'<a class="card" href="weeks/week-{n:02d}/index.html">'
            f'<div class="code">Week {n}{tag}</div>'
            f'<div class="title">{html.escape(w.get("subtitle", "Meal plan"))}</div>'
            f'<div class="meta">7 days · sheet + grocery list</div></a>'
        )

    body = f"""  <header>
    <h1>{SITE_TITLE}</h1>
    <div class="sub">{TAGLINE}</div>
  </header>

  <div class="sec">
    <h2>Current — Week {latest["week"]}</h2>
    <div class="noprint-actions">
      <a class="btn" href="weeks/week-{latest['week']:02d}/index.html">Week {latest['week']} sheet</a>
      <a class="btn" href="weeks/week-{latest['week']:02d}/grocery.html">Grocery list</a>
      <a class="btn" href="recipes/index.html">All recipes</a>{latest_pdf}
    </div>
  </div>

  <div class="sec">
    <h2>All weeks</h2>
    <div class="grid">{"".join(cards)}</div>
  </div>

  <div class="sec">
    <h2>How it works</h2>
    <ul>
      <li>Each week is one printable sheet: seven days, macros per day, every meal linked to its recipe.</li>
      <li>Days are labelled by weekday for training alignment, but the plan itself is tracked by <strong>week number</strong> — Week 1, Week 2, and so on.</li>
      <li>Days flagged <code>strength</code> in the week file are marked with a rule down the left edge.</li>
      <li>Targets sit at the top of every sheet. Week {latest["week"]} computes out at {avg["kcal"]:,.0f} kcal, {avg["protein"]:.0f} g protein and {avg["fiber"]:.0f} g fiber a day; its heaviest day is {mx["satfat"]:.1f} g saturated fat and {mx["sodium"]:,} mg sodium.</li>
      <li>Every macro figure — per meal, per day, sodium included — is computed from ingredient weights at build time, never typed. The target chips at the top of each sheet are the exception: they are hand-written labels describing what the week aims at, so read the computed row beneath them for what it actually delivers.</li>
    </ul>
  </div>

  <div class="sec">
    <h2>Adding a week</h2>
    <ul>
      <li>Copy <code>data/week-01.json</code> to <code>data/week-02.json</code> and edit it.</li>
      <li>Add any new recipes to <code>data/recipes.json</code>.</li>
      <li>Run <code>python3 scripts/build.py</code> and commit. The new week becomes current automatically.</li>
    </ul>
  </div>

{plugin_section()}
  <footer>
    <span><a href="recipes/index.html">All recipes</a></span>
    <span>General nutrition information — not medical advice.</span>
  </footer>"""
    return page(SITE_TITLE, body, depth=0)


def plugin_section():
    """Optional 'build one of these yourself' block, from config.json.

    Configure with a "plugin" object holding heading, body, install and href.
    Omit it and the landing page renders exactly as before.
    """
    p = CONFIG.get("plugin")
    if not p:
        return ""
    install = (f'      <li><code>{html.escape(p["install"])}</code></li>\n'
               if p.get("install") else "")
    return f"""
  <div class="sec">
    <h2>{html.escape(p.get("heading", "Build one of these"))}</h2>
    <ul>
      <li>{p.get("body", "")}</li>
{install}    </ul>
  </div>
"""


# --------------------------------------------------------------------------

def main():
    ING = read("ingredients.json")
    ING = {k: v for k, v in ING.items() if not k.startswith("_")}

    # A missing nutrient would otherwise sum as a silent zero, which is exactly
    # how sodium went untracked while the site still claimed a sodium target.
    gaps = {k: [f for f in KEYS if f not in v] for k, v in ING.items()}
    gaps = {k: v for k, v in gaps.items() if v}
    if gaps:
        lines = "\n".join(f"    {k}: missing {', '.join(v)}" for k, v in gaps.items())
        raise SystemExit(f"ingredients.json is incomplete:\n{lines}")

    recipes = read("recipes.json")
    # Underscore keys are comments, same convention as ingredients.json.
    recipes = {k: v for k, v in recipes.items() if not k.startswith("_")}

    # A slug becomes both a filename and an href. pathlib does not normalise
    # "..", the OS does: a slug of "../index" writes over the landing page and
    # "../../x" escapes the project entirely. A slug containing a quote breaks
    # out of the href attribute it is interpolated into. recipes.json is
    # agent-generated and gets shared, so refuse rather than sanitise.
    bad = [k for k in recipes if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", k)]
    if bad:
        raise SystemExit(
            "recipes.json: invalid recipe slug(s): " + ", ".join(map(repr, bad)) +
            "\n  Slugs become filenames and links. Use lowercase letters, "
            "digits and hyphens only.")

    attach_macros(recipes, ING)

    week_files = sorted(DATA.glob("week-*.json"))
    weeks = [json.loads(f.read_text(encoding="utf-8")) for f in week_files]
    weeks.sort(key=lambda w: w["week"])
    for w in weeks:
        for d in w["days"]:
            compute_day(d, recipes, ING)

    written = 0
    breached = []

    (ROOT / "recipes").mkdir(exist_ok=True)
    for slug, r in recipes.items():
        (ROOT / "recipes" / f"{slug}.html").write_text(recipe_page(slug, r), encoding="utf-8")
        written += 1
    (ROOT / "recipes" / "index.html").write_text(recipe_index(recipes), encoding="utf-8")
    written += 1

    for w in weeks:
        d = ROOT / "weeks" / f"week-{w['week']:02d}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(week_sheet(w, recipes), encoding="utf-8")
        (d / "grocery.html").write_text(week_grocery(w, recipes, ING), encoding="utf-8")
        written += 2

    (ROOT / "index.html").write_text(landing(weeks, recipes), encoding="utf-8")
    written += 1

    for w in weeks:
        ds = w["days"]
        n = len(ds)
        print(f"\n  Week {w['week']} — computed daily means:")
        print(f"    kcal    {sum(d['computed']['kcal'] for d in ds)/n:7.0f}")
        print(f"    protein {sum(d['computed']['protein'] for d in ds)/n:7.1f} g")
        print(f"    fiber   {sum(d['computed']['fiber'] for d in ds)/n:7.1f} g")
        print(f"    satfat  {sum(d['computed']['satfat'] for d in ds)/n:7.1f} g  "
              f"(max day {max(d['computed']['satfat'] for d in ds):.1f})")
        print(f"    sodium  {sum(d['computed']['sodium'] for d in ds)/n:7.0f} mg "
              f"(max day {max(d['computed']['sodium'] for d in ds):,})")
        for d in ds:
            c = d["computed"]
            flags = ""
            exact = d.get("exact", c)
            for nutrient, (limit, direction) in CONFIG["limits"].items():
                # Compare the unrounded total: a day at 15.951 g satfat displays
                # as 16.0 and would otherwise fail a [16,"max"] limit it does
                # not actually breach, sending someone to "fix" a correct portion.
                v = exact.get(nutrient)
                if v is None:
                    continue
                if direction == "max" and v >= limit:
                    flags += f"  <-- OVER {limit:,} {nutrient.upper()}"
                elif direction == "min" and v < limit:
                    flags += f"  <-- UNDER {limit:,} {nutrient.upper()}"
            if flags:
                breached.append(f"week {w['week']} {d['day']}:{flags}")
            print(f"    {d['day']}  {c['kcal']:5} kcal  {c['protein']:6.1f} P  "
                  f"{c['fiber']:5.1f} fib  {c['satfat']:5.1f} sat  "
                  f"{c['sodium']:5,} Na{flags}")
    print(f"\nbuilt {written} pages · {len(recipes)} recipes · {len(weeks)} week(s)")

    # A portion change that breaks a target must fail the build, not merely
    # scroll past in the log. Pages are already written, so the site stays
    # inspectable -- but CI and anyone watching the exit code will notice.
    if breached:
        raise SystemExit(
            "\nFAILED: {} day(s) breached a configured limit:\n  {}\n"
            "Fix the portions in the week file, or change the limit in "
            "data/config.json if the target itself was wrong.".format(
                len(breached), "\n  ".join(breached)))


if __name__ == "__main__":
    main()
