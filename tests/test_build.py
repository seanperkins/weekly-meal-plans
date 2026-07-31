"""Regression tests for the site builder's guards.

Each test pins a defect found in review. build.py reads its data relative to
its own location, so each case builds a throwaway project from the shipped
seed assets and runs the real script as a subprocess.

    python3 -m pytest tests/ -q        (or: python3 tests/test_build.py)
"""

import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
ASSETS = ROOT / "skills/building-a-meal-plan-site/assets"


def make_project(tmp, **edits):
    """A minimal project from the shipped seeds, with optional data edits."""
    (tmp / "scripts").mkdir()
    (tmp / "assets").mkdir()
    (tmp / "data").mkdir()
    shutil.copy(ASSETS / "build.py", tmp / "scripts/build.py")
    shutil.copy(ASSETS / "style.css", tmp / "assets/style.css")
    shutil.copy(ASSETS / "ingredients.seed.json", tmp / "data/ingredients.json")
    shutil.copy(ASSETS / "recipes.seed.json", tmp / "data/recipes.json")
    shutil.copy(ASSETS / "week-01.seed.json", tmp / "data/week-01.json")
    for name, obj in edits.items():
        path = tmp / "data" / f"{name}.json"
        if obj is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(obj))
    return tmp


def build(tmp):
    r = subprocess.run([sys.executable, "scripts/build.py"], cwd=tmp,
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def with_project(**edits):
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        return build(make_project(d, **edits))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_documented_quickstart_succeeds():
    """The copy-the-assets-and-build path in SKILL.md must actually run.

    It used to die three times over: no recipes.json shipped, a required-but-
    undocumented "snacks" key, then weeks[-1] on an empty list.
    """
    code, out = with_project()
    assert code == 0, f"fresh build failed:\n{out}"
    assert "built" in out


def test_unknown_limit_nutrient_is_rejected():
    """A config typo used to silently disable the build's central guard."""
    code, out = with_project(config={"limits": {"sat_fat": [16, "max"]}})
    assert code != 0
    assert "unknown limit nutrient" in out


def test_bad_limit_direction_is_rejected():
    code, out = with_project(config={"limits": {"satfat": [16, "MAX"]}})
    assert code != 0
    assert 'must be [number, "min"|"max"]' in out


def test_scalar_limit_is_rejected_not_crashed():
    """Used to raise a bare TypeError after writing every page."""
    code, out = with_project(config={"limits": {"sodium": 2300}})
    assert code != 0
    assert "must be [number" in out
    assert "Traceback" not in out


def test_breach_exits_nonzero():
    code, out = with_project(config={"limits": {"satfat": [1, "max"]}})
    assert code == 1
    assert "OVER" in out


def test_min_direction_breach_exits_nonzero():
    code, out = with_project(config={"limits": {"protein": [400, "min"]}})
    assert code == 1
    assert "UNDER" in out


def test_traversal_slug_is_refused():
    """A slug is a filename and an href; '../index' overwrote the landing page."""
    recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
    recipes["../../escaped"] = recipes["protein-oats"]
    code, out = with_project(recipes=recipes)
    assert code != 0
    assert "invalid recipe slug" in out


def test_unknown_meal_slug_names_the_day_and_slug():
    """data-model.md used to promise unknown slugs render as text; they crashed."""
    week = json.loads((ASSETS / "week-01.seed.json").read_text())
    week["days"][2]["lunch"] = "leftovers"
    code, out = with_project(**{"week-01": week})
    assert code != 0
    assert "leftovers" in out and "Wed" in out
    assert "Traceback" not in out


def test_missing_week_file_gives_guidance_not_indexerror():
    code, out = with_project(**{"week-01": None})
    assert code != 0
    assert "no data/week-*.json" in out
    assert "Traceback" not in out


def test_empty_days_is_reported():
    week = json.loads((ASSETS / "week-01.seed.json").read_text())
    week["days"] = []
    code, out = with_project(**{"week-01": week})
    assert code != 0
    assert "no \"days\"" in out


def test_incomplete_ingredient_fails_the_build():
    ing = json.loads((ASSETS / "ingredients.seed.json").read_text())
    del ing["oats-dry"]["sodium"]
    code, out = with_project(ingredients=ing)
    assert code != 0
    assert "incomplete" in out and "sodium" in out


def exact_satfats(d):
    """Per-day unrounded satfat, computed the way build.py does."""
    sys.path.insert(0, str(d / "scripts"))
    for mod in ("build",):
        sys.modules.pop(mod, None)
    import importlib.util
    spec = importlib.util.spec_from_file_location("bld", d / "scripts/build.py")
    b = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(b)
    ING = {k: v for k, v in b.read("ingredients.json").items() if not k.startswith("_")}
    recipes = {k: v for k, v in b.read("recipes.json").items() if not k.startswith("_")}
    b.attach_macros(recipes, ING)
    week = b.read("week-01.json")
    out = []
    for day in week["days"]:
        b.compute_day(day, recipes, ING)
        out.append((day["exact"]["satfat"], day["computed"]["satfat"]))
    sys.path.pop(0)
    return out


def test_limit_compares_unrounded_totals():
    """A day whose exact satfat rounds UP must not trip a ceiling it clears.

    The guard used to read the rounded display copy, failing builds on days
    that were within target — sending someone to "fix" a correct portion.

    The discriminating ceiling has to sit strictly between the exact value and
    its displayed rounding, i.e. L in (exact, displayed]. An earlier version of
    this test used `displayed + 0.4`, which clears BOTH values and therefore
    passed against the buggy code too — a green test that could never fail.
    """
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d)
        pairs = exact_satfats(d)
        # find a day that rounds up: displayed > exact
        rounds_up = [(e, r) for e, r in pairs if r > e]
        assert rounds_up, f"no round-up day in the seed data to test with: {pairs}"
        exact, displayed = max(rounds_up)
        limit = round((exact + displayed) / 2, 6)
        assert exact < limit <= displayed, (exact, limit, displayed)

        (d / "data/config.json").write_text(
            json.dumps({"limits": {"satfat": [limit, "max"]}}))
        code, out = build(d)
        # exact < limit  -> no breach. Comparing the rounded value (>= limit)
        # would report a breach and exit 1.
        assert code == 0, (
            f"limit {limit} tripped on a day whose exact satfat is {exact} "
            f"(displays as {displayed}) — the guard is comparing rounded "
            f"values again:\n{out}")

        # ...and the converse: a ceiling below the exact value MUST breach,
        # so the test cannot pass by the guard simply never firing.
        (d / "data/config.json").write_text(
            json.dumps({"limits": {"satfat": [round(exact - 0.05, 6), "max"]}}))
        code, out = build(d)
        assert code == 1, f"a genuine breach was not caught:\n{out}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_grocery_buys_whole_batches_not_portions():
    """A 4-serving recipe scheduled twice needs ONE full batch, not half of one.

    week_ingredients divided by servings — correct for macros consumed, wrong
    for groceries, because you cook the pot once. The shipped page showed 284 g
    of turkey above a hand-written 1¼ lb (567 g) for the same ingredient.
    """
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
        # make the dinner a 4-serving batch
        recipes["roast-salmon-barley"]["servings"] = 4
        week = json.loads((ASSETS / "week-01.seed.json").read_text())
        for day in week["days"][2:]:          # leave it scheduled on exactly 2 days
            day["dinner"] = "protein-oats"
        make_project(d, recipes=recipes, **{"week-01": week})
        code, out = build(d)
        assert code == 0, out

        html_text = (d / "weeks/week-01/grocery.html").read_text()
        # salmon appears on 2 days, recipe serves 4 -> ceil(2/4) = 1 batch = 150 g
        m = re.search(r"salmon[^<]*</td><td class=\"qty\">([^<]*)", html_text)
        assert m, "salmon row missing from the computed table"
        grams = float(re.sub(r"[^0-9.]", "", m.group(1).split("(")[0]))
        assert abs(grams - 150) < 1, (
            f"expected one full 150 g batch, got {grams} g "
            f"(dividing by servings would give 75)")
        assert "spare servings" in html_text, "leftovers not surfaced"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_grocery_excludes_pantry_and_names_ingredients():
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d)
        code, out = build(d)
        assert code == 0, out
        html_text = (d / "weeks/week-01/grocery.html").read_text()
        assert "rolled oats" in html_text            # a real ingredient name
        assert "salt for the fish" not in html_text  # salt-added is PANTRY
        assert ">salt<" not in html_text
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_optional_snack_renders_instead_of_crashing():
    """data-model.md documents `snack` as optional; week_sheet used to KeyError."""
    week = json.loads((ASSETS / "week-01.seed.json").read_text())
    del week["days"][0]["snack"]
    code, out = with_project(**{"week-01": week})
    assert code == 0, f"a documented three-meal day crashed:\n{out}"
    assert "Traceback" not in out


def test_renamed_variant_set_links_to_its_own_page():
    """The snack href was hardcoded to snacks.html; renaming 404'd every link."""
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
        recipes["quick-bites"] = recipes.pop("snacks")
        make_project(d, recipes=recipes)
        code, out = build(d)
        assert code == 0, out
        sheet = (d / "weeks/week-01/index.html").read_text()
        assert "recipes/quick-bites.html" in sheet
        assert "recipes/snacks.html" not in sheet
        assert (d / "recipes/quick-bites.html").exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_duplicate_variant_codes_are_rejected():
    recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
    dup = json.loads(json.dumps(recipes["snacks"]))
    recipes["more-snacks"] = dup          # same S1/S2 codes
    code, out = with_project(recipes=recipes)
    assert code != 0
    assert "duplicate variant code" in out


def test_reserved_index_slug_is_rejected():
    recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
    recipes["index"] = recipes["protein-oats"]
    code, out = with_project(recipes=recipes)
    assert code != 0 and "reserved" in out


def test_empty_days_on_a_non_latest_week_is_caught():
    """Only weeks[-1] was validated; an earlier empty week divided by zero
    AFTER every page had been written."""
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d)
        w1 = json.loads((ASSETS / "week-01.seed.json").read_text())
        w2 = json.loads(json.dumps(w1)); w2["week"] = 2
        w1["days"] = []
        (d / "data/week-01.json").write_text(json.dumps(w1))
        (d / "data/week-02.json").write_text(json.dumps(w2))
        code, out = build(d)
        assert code != 0
        assert "no \"days\"" in out and "Traceback" not in out
    finally:
        shutil.rmtree(d, ignore_errors=True)


# Every field that reaches a page from data/. Each is checked for real: a
# payload goes in, the built HTML must not contain a live tag.
MARKUP_SINKS = [
    ("recipe note",     lambda r, w: r["protein-oats"].__setitem__("note", PAYLOAD)),
    ("method step",     lambda r, w: r["protein-oats"]["method"].append(PAYLOAD)),
    ("ingredient display", lambda r, w: r["protein-oats"]["qty"][0].__setitem__("display", PAYLOAD)),
    ("variant name",    lambda r, w: r["snacks"]["variants"][0].__setitem__("name", PAYLOAD)),
    ("variant detail",  lambda r, w: r["snacks"]["variants"][0].__setitem__("detail", PAYLOAD)),
    ("variant set extra", lambda r, w: r["snacks"].__setitem__("extra", PAYLOAD)),
    ("recipe category", lambda r, w: r["protein-oats"].__setitem__("category", PAYLOAD)),
    ("recipe time",     lambda r, w: r["protein-oats"].__setitem__("time", PAYLOAD)),
    ("panel item",      lambda r, w: w["panels"][0]["items"].append(PAYLOAD)),
    ("panel title",     lambda r, w: w["panels"][0].__setitem__("title", PAYLOAD)),
    ("grocery item",    lambda r, w: w["grocery"]["Pantry"].append(PAYLOAD)),
    ("swap",            lambda r, w: w["swaps"].append(PAYLOAD)),
    ("sheetNote",       lambda r, w: w.__setitem__("sheetNote", PAYLOAD)),
    ("groceryNote",     lambda r, w: w.__setitem__("groceryNote", PAYLOAD)),
    ("target label",    lambda r, w: w["targets"][0].__setitem__("label", PAYLOAD)),
    ("training",        lambda r, w: w["days"][0].__setitem__("training", PAYLOAD)),
    ("meal note",       lambda r, w: w["days"][0].__setitem__("dinnerNote", PAYLOAD)),
]
PAYLOAD = '<img src=x onerror=alert(1)><script>alert(2)</script>'
# Assert on the payload itself rather than a tag pattern: every page carries an
# inline <svg> favicon data URI, which a generic "no live tags" regex flags.
# The payload is dangerous only if its own "<" survived unescaped. The escaped
# form (&lt;img src=x onerror=…&gt;) legitimately contains "onerror=" as text,
# so matching on the attribute name alone gives a false positive.
FORBIDDEN = ("<img src=x", "<script>alert(2)", "<IMG", "<SCRIPT")


def test_no_data_field_can_inject_live_markup():
    """A shared or agent-generated recipe must not put script on the page.

    This was answered once with documentation, and 10/10 payloads still landed.
    An earlier version of this test asserted only exit==0, so it passed with the
    escaper entirely disabled — check_escaping_is_load_bearing() below pins that.
    """
    for label, mutate in MARKUP_SINKS:
        recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
        week = json.loads((ASSETS / "week-01.seed.json").read_text())
        mutate(recipes, week)
        d = pathlib.Path(tempfile.mkdtemp())
        try:
            make_project(d, recipes=recipes, **{"week-01": week})
            code, out = build(d)
            assert code == 0, f"{label}: build failed\n{out}"
            rendered = any("&lt;img src=x" in pg.read_text() for pg in d.rglob("*.html"))
            assert rendered, f"{label}: payload never rendered — this case proves nothing"
            for page in d.rglob("*.html"):
                text = page.read_text()
                for bad in FORBIDDEN:
                    assert bad not in text, (
                        f"{label}: {bad!r} reached {page.name} live — "
                        f"the payload was not escaped")

        finally:
            shutil.rmtree(d, ignore_errors=True)


def test_inline_formatting_still_renders():
    """The escaping must not break legitimate markup the plan relies on."""
    week = json.loads((ASSETS / "week-01.seed.json").read_text())
    week["panels"][0]["items"].append("<strong>bold</strong> and &mdash; dash")
    week["panels"][0]["items"].append("reduce until <1/4 cup & serve")
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d, **{"week-01": week})
        code, out = build(d)
        assert code == 0, out
        sheet = (d / "weeks/week-01/index.html").read_text()
        assert "<strong>bold</strong>" in sheet
        assert "&mdash;" in sheet
        assert "&lt;1/4 cup" in sheet and "&amp; serve" in sheet
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_seed_ingredients_are_complete_and_cross_cuisine():
    """The seed table is the head start; a malformed entry aborts every build,
    and a Mediterranean-only table quietly pushes every plan Mediterranean."""
    KEYS = ("kcal", "protein", "carb", "fat", "fiber", "satfat", "sodium")
    d = json.loads((ASSETS / "ingredients.seed.json").read_text())
    foods = {k: v for k, v in d.items() if not k.startswith("_")}
    assert len(foods) >= 100, f"seed table shrank to {len(foods)}"
    for k, v in foods.items():
        assert "name" in v, f"{k} has no name (week_ingredients renders it)"
        for f in KEYS:
            assert isinstance(v.get(f), (int, float)) and not isinstance(v.get(f), bool), \
                f"{k}.{f} is missing or non-numeric"
            assert v[f] >= 0, f"{k}.{f} is negative"
    # each cuisine family needs enough to build a plan without starting from empty
    for family, probes in {
        "East/SE Asian": ["soy-sauce", "miso", "gochujang", "fish-sauce", "coconut-milk"],
        "Latin": ["tortilla-corn", "pinto", "jalapeno", "lime-juice"],
        "South Asian": ["basmati", "red-lentils", "chickpea-flour", "curry-powder"],
        "Middle Eastern": ["harissa", "couscous", "bulgur", "preserved-lemon"],
    }.items():
        missing = [p for p in probes if not any(p in k for k in foods)]
        assert not missing, f"{family}: seed table cannot build this cuisine — missing {missing}"


def test_empty_limits_requires_explicit_optout():
    """`limits: {}` validated fine and disabled every guard, so the build could
    never fail on a broken target — the same end state a typo produced."""
    code, out = with_project(config={"limits": {}})
    assert code != 0 and "enforce_limits" in out
    code, out = with_project(config={"limits": {}, "enforce_limits": False})
    assert code == 0, f"explicit opt-out should build:\n{out}"


def test_negative_servings_is_rejected():
    """servings divides every macro, so a negative one flips the whole plan
    sign-negative — which then clears every "max" ceiling and disarms exit 1."""
    for bad in (-2, 0, 1.5, True, "4"):
        recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
        recipes["protein-oats"]["servings"] = bad
        code, out = with_project(recipes=recipes)
        assert code != 0, f"servings={bad!r} was accepted"
        assert "positive integer" in out


def test_grocery_honours_per_occurrence_overrides():
    """A single-serving recipe is one pot per occurrence, so each occurrence
    can be overridden. Honouring only the used-once case made three uses with
    one 50 g override still buy 3 x 100 g."""
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
        # one ingredient, round number, single serving
        recipes["protein-oats"]["qty"] = [
            {"ref": "oats-dry", "g": 100, "display": "100 g oats"}]
        recipes["protein-oats"]["servings"] = 1
        week = json.loads((ASSETS / "week-01.seed.json").read_text())
        for day in week["days"]:
            day["breakfast"] = "protein-oats"
        week["days"][0]["breakfastOverride"] = {"oats-dry": 50}
        make_project(d, recipes=recipes, **{"week-01": week})
        code, out = build(d)
        assert code == 0, out
        html_text = (d / "weeks/week-01/grocery.html").read_text()
        m = re.search(r"rolled oats[^<]*</td><td class=\"qty\">([^<(]*)", html_text)
        assert m, "oats row missing"
        grams = float(re.sub(r"[^0-9.]", "", m.group(1)))
        # 6 days at 100 g + 1 day overridden to 50 g
        assert abs(grams - 650) < 1, f"expected 650 g, got {grams} (no override = 700)"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_batch_recipe_rejects_a_per_day_override():
    """A batch is cooked once, so an override cannot change what you buy —
    the day's macros and the shopping list would disagree."""
    recipes = json.loads((ASSETS / "recipes.seed.json").read_text())
    recipes["protein-oats"]["servings"] = 4
    week = json.loads((ASSETS / "week-01.seed.json").read_text())
    week["days"][0]["breakfastOverride"] = {"oats-dry": 50}
    code, out = with_project(recipes=recipes, **{"week-01": week})
    assert code != 0 and "override" in out


def test_nonfinite_limit_is_rejected():
    code, out = with_project(config={"limits": {"satfat": [float("nan"), "max"]}})
    assert code != 0 and "must be [number" in out


def test_bool_limit_is_rejected():
    code, out = with_project(config={"limits": {"satfat": [True, "max"]}})
    assert code != 0 and "must be [number" in out


def test_malformed_config_exits_cleanly():
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d)
        (d / "data/config.json").write_text("{not json")
        code, out = build(d)
        assert code != 0
        assert "not valid JSON" in out and "Traceback" not in out
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"  FAIL {name}: {e}")
    print(f"\n{'FAILED' if failed else 'all passed'} ({failed} failure(s))")
    sys.exit(1 if failed else 0)
