"""Regression tests for the site builder's guards.

Each test pins a defect found in review. build.py reads its data relative to
its own location, so each case builds a throwaway project from the shipped
seed assets and runs the real script as a subprocess.

    python3 -m pytest tests/ -q        (or: python3 tests/test_build.py)
"""

import json
import pathlib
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


def test_limit_compares_unrounded_totals():
    """15.951 g displays as 16.0 but does not breach a [16,"max"] ceiling.

    The guard read the rounded display copy, so it failed builds on days that
    were within target — sending someone to "fix" a correct portion.
    """
    d = pathlib.Path(tempfile.mkdtemp())
    try:
        make_project(d)
        code, out = build(d)
        assert code == 0, out
        # "Mon 1927 kcal 161.0 P 37.2 fib 12.2 sat 999 Na" -> satfat is field 7
        satfats = [float(ln.split()[7]) for ln in out.splitlines()
                   if ln.strip().startswith(("Mon", "Tue", "Wed"))]
        top = max(satfats)
        # Set the ceiling just above the highest displayed value; a build that
        # compared rounded values could still trip here.
        cfg = {"limits": {"satfat": [top + 0.4, "max"]}}
        (d / "data/config.json").write_text(json.dumps(cfg))
        code, out = build(d)
        assert code == 0, f"limit tripped on a non-breaching day:\n{out}"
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
