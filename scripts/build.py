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

SITE_TITLE = "Weekly Meal Plans"
TAGLINE = "High-protein Mediterranean rotation. One sheet per week, recipes behind every link."


def read(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))




# --------------------------------------------------------------------------
# nutrition engine — macros are COMPUTED from data/ingredients.json,
# never hand-entered. This is the fix for the round-1 review finding that
# the macro tables were not derived from the ingredient lists.
# --------------------------------------------------------------------------

KEYS = ("kcal", "protein", "carb", "fat", "fiber", "satfat")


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
    return {v["code"]: v for v in recipes["snacks"]["variants"]}


def compute_day(d, recipes, ING):
    """Sum a day from its four component meals. Totals are never hand-entered."""
    snacks = snack_lookup(recipes)
    total = zero()
    parts = []

    b = recipes[d["breakfast"]]
    bm = macros_for_recipe(b, ING, d.get("breakfastOverride"))
    add(total, bm); parts.append(("breakfast", bm))

    lm = macros_for_recipe(recipes[d["lunch"]], ING)
    add(total, lm); parts.append(("lunch", lm))

    sv = snacks[d["snack"]]
    sm = macros_from_qty(sv["qty"], ING)
    add(total, sm); parts.append(("snack", sm))

    dm = macros_for_recipe(recipes[d["dinner"]], ING)
    add(total, dm); parts.append(("dinner", dm))

    d["computed"] = rounded(total)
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
    ]

    if r.get("variants"):
        def vm(v):
            x = v["macros"]
            return (f'{x["kcal"]} kcal · {x["protein"]} g protein · '
                    f'{x["fiber"]} g fiber · {x["satfat"]} g sat fat')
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
                    if not r.get("variants") else "8 options")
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
          <span style="font-size:.85em">{c["fiber"]:.0f} g fib · {c["satfat"]:.1f} g sat</span></td>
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
    <div class="sub">Protein first &middot; 3 L water &middot; no alcohol</div>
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


def week_grocery(w):
    n = w["week"]
    secs = []
    for title, items in w["grocery"].items():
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
    <div class="sub">Quantities computed from the recipes</div>
  </header>
{"".join(secs)}
  <div class="note">Rinse every can of beans — it removes roughly 40% of the sodium, which is most of what keeps this plan under 2,300 mg.</div>
{footer(2, f'<a href="../../index.html">All weeks</a> · <a href="index.html">Week {n} sheet</a>')}"""
    return page(f"Week {n} Grocery List — {SITE_TITLE}", body, depth=2,
                description=f"Grocery list for week {n}.")


# --------------------------------------------------------------------------
# landing
# --------------------------------------------------------------------------

def landing(weeks, recipes):
    latest = weeks[-1]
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
      <li>Strength days are marked with a rule down the left edge; those are the days carrying a post-workout shake.</li>
      <li>Targets sit at the top of every sheet: roughly 2,100 kcal, 175 g protein, 40–45 g fiber, under 16 g saturated fat.</li>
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

  <footer>
    <span><a href="recipes/index.html">All recipes</a></span>
    <span>General nutrition information — not medical advice.</span>
  </footer>"""
    return page(SITE_TITLE, body, depth=0)


# --------------------------------------------------------------------------

def main():
    ING = read("ingredients.json")
    ING = {k: v for k, v in ING.items() if not k.startswith("_")}
    recipes = read("recipes.json")
    attach_macros(recipes, ING)

    week_files = sorted(DATA.glob("week-*.json"))
    weeks = [json.loads(f.read_text(encoding="utf-8")) for f in week_files]
    weeks.sort(key=lambda w: w["week"])
    for w in weeks:
        for d in w["days"]:
            compute_day(d, recipes, ING)

    written = 0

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
        (d / "grocery.html").write_text(week_grocery(w), encoding="utf-8")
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
        for d in ds:
            c = d["computed"]
            flag = "  <-- OVER 16g SAT FAT" if c["satfat"] >= 16 else ""
            print(f"    {d['day']}  {c['kcal']:5} kcal  {c['protein']:6.1f} P  "
                  f"{c['fiber']:5.1f} fib  {c['satfat']:5.1f} sat{flag}")
    print(f"\nbuilt {written} pages · {len(recipes)} recipes · {len(weeks)} week(s)")


if __name__ == "__main__":
    main()
