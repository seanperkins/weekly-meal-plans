import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import kitchen_loop as loop  # noqa: E402

bridge = loop.bridge
TODAY = date(2026, 12, 13)


def find_kitchen_checkout():
    candidates = [parent / "kitchen-inventory" for parent in ROOT.parents]
    if os.environ.get("KITCHEN_INVENTORY_DIR"):
        candidates.insert(0, Path(os.environ["KITCHEN_INVENTORY_DIR"]))
    return next((path for path in candidates if (path / "scripts" / "inventory-cli.mjs").is_file()), None)


KITCHEN_CHECKOUT = find_kitchen_checkout()
needs_node = pytest.mark.skipif(
    KITCHEN_CHECKOUT is None or not shutil.which("node"),
    reason="needs node and a sibling kitchen-inventory checkout")


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in ("KITCHEN_INVENTORY_DIR", "KITCHEN_INVENTORY_PATH", "KITCHEN_API_URL"):
        monkeypatch.delenv(name, raising=False)


def make_project(base):
    project = base / "sites" / "health" / "meal-plan-site"
    for name in ("scripts", "data", "assets"):
        shutil.copytree(ROOT / name, project / name, ignore=shutil.ignore_patterns("__pycache__"))
    for extra in (project / "data").glob("week-*.json"):
        if extra.name not in ("week-01.json", "week-02.json"):
            extra.unlink()
    return project


def copy_kitchen(base):
    kitchen = base / "sites" / "kitchen-inventory"
    for name in ("scripts", "lib"):
        shutil.copytree(KITCHEN_CHECKOUT / name, kitchen / name)
    for name in ("inventory.js", "inventory-view.js", "package.json"):
        shutil.copy(KITCHEN_CHECKOUT / name, kitchen / name)
    return kitchen


def item(item_id="one", name="Eggs", quantity=1, unit="eggs", **fields):
    return {
        "id": item_id, "name": name, "brand": "", "category": "", "shelf": "",
        "quantity": quantity, "unit": unit, "confidence": "confirmed", "notes": "",
        "position": [50, 50], "photo": None, "location": "Fridge", "status": "in",
        "shopping": False, "expiry": "", "lowStock": False, "updatedAt": "", "itemRevision": 1, **fields,
    }


def write_inventory(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 2, "revision": 1, "updatedAt": "", "source": "disk", "bulkReplaceRevision": 0,
        "photos": [], "items": items, "syncLog": [],
    }), encoding="utf-8")


def read_state(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stored(path):
    return {entry["id"]: entry for entry in read_state(path)["items"]}


@pytest.fixture
def project(tmp_path):
    return make_project(tmp_path)


@pytest.fixture
def inventory_path(tmp_path):
    return tmp_path / "state" / "inventory.json"


@pytest.fixture
def workspace(project, inventory_path, tmp_path):
    def build_workspace(items=None):
        if items is not None:
            write_inventory(inventory_path, items)
        config = bridge.resolve_kitchen_config(
            str(KITCHEN_CHECKOUT or tmp_path / "no-kitchen"), str(inventory_path), env={})
        return loop.Workspace(project, config, TODAY)
    return build_workspace


@pytest.fixture
def classify(workspace):
    ws = workspace([])

    def run(items, demand):
        stock = loop.Stock(ws, {"source": "disk", "revision": 1, "items": items})
        return loop.split_demand(stock, demand)
    return run


CHICKEN = {"chicken-breast-raw": 500}


def chicken(quantity, unit="g", **fields):
    return item("chicken", "Chicken breast", quantity, unit, **fields)


@pytest.mark.parametrize(("stocked", "status", "reason"), [
    ([], "buy", "missing"),
    ([chicken(2000)], "have", "confirmed_stock"),
    ([chicken(575)], "have", "confirmed_stock"),
    ([chicken(574)], "check", "tight_margin"),
    ([chicken(425)], "check", "tight_margin"),
    ([chicken(424)], "buy", "insufficient_stock"),
    ([chicken(2000, confidence="clear")], "check", "unconfirmed_photo"),
    ([chicken(100, confidence="clear")], "buy", "insufficient_stock"),
    ([chicken(2000, confidence="likely")], "check", "uncertain_label"),
    ([chicken(2000, lowStock=True)], "check", "low_stock"),
    ([chicken(1, "containers")], "check", "unknown_unit"),
    ([chicken(2000), item("other", "Chicken breast", 1, "assorted")], "check", "unknown_unit"),
    ([chicken(2000, status="out")], "buy", "missing"),
    ([chicken(0)], "buy", "missing"),
])
def test_classification_order(classify, stocked, status, reason):
    row = classify(stocked, CHICKEN)["chicken-breast-raw"]
    assert (row["status"], row["reason"]) == (status, reason)


def test_estimated_shortfall_reports_grams_and_container_uncertainty(classify):
    exact = classify([chicken(100, confidence="clear")], CHICKEN)["chicken-breast-raw"]
    assert exact["estimated"] is True and exact["shortfall_grams"] == 400 and "note" not in exact
    nominal = classify([chicken(1, "pack")], {"chicken-breast-raw": 900})["chicken-breast-raw"]
    assert nominal["status"] == "buy" and "default container" in nominal["note"]


def test_staple_is_always_a_shelf_check(classify):
    row = classify([item("oil", "Olive oil", 1, "bottle")], {"olive-oil": 5})["olive-oil"]
    assert (row["status"], row["reason"]) == ("check", "staple_on_hand")


def test_expired_stock_is_excluded_and_warned(project, workspace):
    stocked = [chicken(2000, expiry="2026-12-12")]
    stock = loop.Stock(workspace(stocked))
    assert loop.split_demand(stock, CHICKEN)["chicken-breast-raw"]["reason"] == "missing"
    result = loop.compute_pantry_grocery(workspace(), 2, stock)
    assert [entry["id"] for entry in result["expired_warnings"]] == ["chicken"]
    assert "chicken-breast-raw" in result["expired_warnings"][0]["refs"]


def test_expiring_today_still_counts(classify):
    row = classify([chicken(2000, expiry=TODAY.isoformat())], CHICKEN)["chicken-breast-raw"]
    assert row["status"] == "have"


def test_malformed_expiry_is_counted_and_warned(workspace):
    ws = workspace([chicken(2000, expiry="2026-02-31")])
    stock = loop.Stock(ws)
    assert [entry["expiry"] for entry in stock.expiry_warnings] == ["2026-02-31"]
    assert loop.split_demand(stock, CHICKEN)["chicken-breast-raw"]["status"] == "have"
    result = loop.compute_pantry_grocery(ws, 2, stock)
    assert "unreadable expiry" in loop.write_grocery(ws, result).read_text(encoding="utf-8")


EGGS = {"egg-whole": 200, "egg-white": 198}


@pytest.mark.parametrize(("eggs", "expected"), [
    (36, {"egg-whole": ("have", "confirmed_stock"), "egg-white": ("have", "confirmed_stock")}),
    (11, {"egg-whole": ("check", "tight_margin"), "egg-white": ("check", "tight_margin")}),
    (6, {"egg-whole": ("buy", "insufficient_stock"), "egg-white": ("check", "shared_stock")}),
])
def test_eggs_are_shared_in_whole_egg_units(classify, eggs, expected):
    rows = classify([item(quantity=eggs)], EGGS)
    assert {ref: (row["status"], row["reason"]) for ref, row in rows.items()} == expected
    assert all(row.get("sharedStock", False) is (eggs == 6) for row in rows.values())


def test_liquid_whites_never_cover_whole_egg_demand(classify):
    rows = classify([item(quantity=2), item("liquid", "Liquid egg whites", 1, "carton")],
                    {"egg-whole": 250, "egg-white": 132})
    assert rows["egg-whole"]["status"] == "buy"
    assert rows["egg-white"]["status"] == "have"


@pytest.mark.parametrize(("raw_grams", "status"), [(1000, "have"), (600, "check"), (500, "buy")])
def test_cooked_chicken_converts_to_raw_weight(classify, raw_grams, status):
    row = classify([chicken(raw_grams)], {"chicken-breast-cooked": 500})["chicken-breast-cooked"]
    assert row["status"] == status
    if status == "buy":
        assert row["shortfall_grams"] == pytest.approx((500 / 0.74 - 500) * 0.74, abs=0.1)


def test_missing_inventory_override_never_falls_back_to_the_live_file(tmp_path, project):
    if KITCHEN_CHECKOUT is None or not shutil.which("node"):
        pytest.skip("needs node and a sibling kitchen-inventory checkout")
    kitchen = copy_kitchen(tmp_path)
    write_inventory(kitchen / "data" / "inventory.json", [item("live", "LIVE_ONLY_ITEM")])
    config = bridge.resolve_kitchen_config(str(kitchen), str(tmp_path / "absent.json"), env={})
    assert config["http_enabled"] is False
    stock = loop.Stock(loop.Workspace(project, config, TODAY))
    assert stock.summary()["source"] == "seed_fallback"
    assert "LIVE_ONLY_ITEM" not in {entry["name"] for entry in stock.inventory["items"]}
    assert not (tmp_path / "absent.json").exists()


def test_grocery_uses_the_site_engine_and_writes_private_files(workspace, project):
    ws = workspace([item(quantity=36, name="<img onerror=alert(1) src=x> Eggs")])
    week = ws.load_week(2)
    demand = ws.build.week_ingredients(week, ws.recipes, include_pantry=True)[0]
    assert set(ws.build.week_ingredients(week, ws.recipes)[0]) < set(demand)
    assert ws.build.validate_week_limits(week, ws.recipes, ws.ingredients) == []
    result = loop.compute_pantry_grocery(ws, 2)
    assert {row["ref"] for status in ("buy", "check", "have") for row in result[status]} == set(demand)
    page = loop.write_grocery(ws, result).read_text(encoding="utf-8")
    assert "<img" not in page and "&lt;img onerror=alert(1) src=x&gt;" in page
    assert 'href="../assets/style.css"' in page
    assert json.loads((project / "private" / "week-02-grocery.json").read_text())["week"] == 2


@pytest.mark.parametrize("week", [0, 1000, -1, True, "2", 2.0, None])
def test_week_numbers_are_strict_integers(workspace, week):
    with pytest.raises(ValueError):
        loop.compute_pantry_grocery(workspace([]), week)


def readiness_by_id(ws):
    return {entry["id"]: entry for entry in loop.compute_readiness(ws)["recipes"]}


def test_readiness_covers_every_dish_and_snack_variant(workspace):
    entries = readiness_by_id(workspace([]))
    ws = workspace()
    dishes = {slug for slug, recipe in ws.recipes.items() if not recipe.get("isVariantSet")}
    assert set(entries) == dishes | set(ws.build.snack_lookup(ws.recipes))
    assert {"S1", "S4+", "S9"} <= set(entries)
    assert entries["S4+"]["score"] == round(0 * 70 + 1 * 15 - 3, 2)


def test_readiness_boosts_expiring_stock_and_warns_about_expired(workspace):
    def whey(days):
        return [item("whey", "Whey isolate", 500, "g", expiry=(TODAY + timedelta(days=days)).isoformat())]

    later = readiness_by_id(workspace(whey(8)))["S4+"]
    soon = readiness_by_id(workspace(whey(7)))["S4+"]
    assert later["score"] == 85 and soon["score"] == 95
    assert [entry["id"] for entry in soon["expiring_soon"]] == ["whey"]
    expired = readiness_by_id(workspace(whey(-1)))["S4+"]
    assert expired["missing"] == ["whey-isolate"] and expired["expiring_soon"] == []
    assert [entry["id"] for entry in expired["expired_warnings"]] == ["whey"]


def test_readiness_files_escape_inventory_text(workspace, project):
    ws = workspace([item("whey", "<script>x</script> whey isolate", 500, "g", expiry=TODAY.isoformat())])
    page = loop.write_readiness(ws, loop.compute_readiness(ws)).read_text(encoding="utf-8")
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert (project / "private" / "readiness.json").is_file()


def assert_passes_limits_and_bands(ws, draft):
    assert ws.build.validate_week_limits(draft, ws.recipes, ws.ingredients) == []
    for day in draft["days"]:
        computed_day = dict(day)
        ws.build.compute_day(computed_day, ws.recipes, ws.ingredients)
        total = computed_day["exact"]
        assert total["protein"] >= 165 and 1750 <= total["kcal"] <= 2250 and total["fiber"] >= 38


def test_batch_plan_follows_the_cooking_skeleton(workspace, project):
    ws = workspace([])
    draft = loop.plan_next_week(ws, 3)
    assert_passes_limits_and_bands(ws, draft)
    days = draft["days"]
    lunches = [day["lunch"] for day in days]
    dinners = [day["dinner"] for day in days]
    assert len({day["breakfast"] for day in days}) == 1 and len({day["snack"] for day in days}) == 1
    assert len({lunches[i] for i in (0, 3, 5, 6)}) == 1 and len({lunches[i] for i in (1, 2, 4)}) == 1
    assert len({dinners[i] for i in (0, 1, 3, 5)}) == 1 and dinners[2] == dinners[6]
    assert dinners[4] in (lunches[4], dinners[2])
    assert [day["day"] for day in days] == [day["day"] for day in ws.load_week(2)["days"]]
    assert "grocery" not in draft and draft["_kitchen_meta"]["valid"] > 0
    saved = json.loads((project / "private" / "week-03-draft.json").read_text(encoding="utf-8"))
    assert saved == draft
    preview = (project / "private" / "week-03-preview.html").read_text(encoding="utf-8")
    assert 'href="../assets/style.css"' in preview and f'../recipes/{days[0]["lunch"]}.html' in preview
    assert not (project / "data" / "week-03.json").exists()


def test_plan_is_deterministic(workspace):
    assert loop.plan_next_week(workspace([]), 3)["days"] == loop.plan_next_week(workspace(), 3)["days"]


def test_varied_plan_stays_within_the_canonical_bound(workspace):
    ws = workspace([])
    started = time.monotonic()
    draft = loop.plan_next_week(ws, 3, "varied")
    assert time.monotonic() - started < 30
    assert_passes_limits_and_bands(ws, draft)
    assert draft["_kitchen_meta"]["checks"] <= 1440
    days = draft["days"]
    for slots in ((0, 3, 5, 6), (1, 2, 4)):
        assert len({days[i]["lunch"] for i in slots}) == 1
    for slots in ((0, 3, 5), (1, 4), (2, 6)):
        assert len({days[i]["dinner"] for i in slots}) == 1
    assert len({day["dinner"] for day in days}) == 3


def test_impossible_bands_name_the_closest_candidate(workspace):
    with pytest.raises(loop.PlannerError) as error:
        loop.plan_next_week(workspace([]), 3, bands={"min_protein": 10000})
    message = str(error.value)
    assert message.startswith("No valid schedule found within the candidate search space: closest candidate")
    assert "Mon protein" in message and "< 10000" in message


def test_varied_plan_never_exceeds_1440_yields_even_on_total_failure(workspace, monkeypatch):
    yields = 0
    original = loop._varied_schedules

    def counting(*args, **kwargs):
        nonlocal yields
        for schedule in original(*args, **kwargs):
            yields += 1
            yield schedule

    monkeypatch.setattr(loop, "_varied_schedules", counting)
    with pytest.raises(loop.PlannerError):
        loop.plan_next_week(workspace([]), 3, "varied", {"min_protein": 10000})
    assert 0 < yields <= 1440


def synthetic_workspace(project, workspace, breakfast_slug):
    def ingredient(name, **macros):
        return {"name": name, **dict.fromkeys(("kcal", "protein", "carb", "fat", "fiber", "satfat", "sodium"), 0),
                **macros}

    def dish(code, category, grams=50):
        return {"code": code, "name": code, "category": category, "time": "", "method": [],
                "qty": [{"ref": "base", "g": grams, "display": ""}]}

    (project / "data" / "ingredients.json").write_text(json.dumps(
        {"base": ingredient("Base", kcal=400, protein=100, fiber=10)}))
    (project / "data" / "recipes.json").write_text(json.dumps({
        breakfast_slug: dish("B1", "Breakfast"),
        "a-lunch": dish("L1", "Lunch"), "b-lunch": dish("L2", "Lunch"),
        "x-dinner": dish("D1", "Dinner"), "y-dinner": dish("D2", "Dinner"),
        "snacks": {"code": "S", "name": "Snacks", "category": "Snack", "time": "", "isVariantSet": True,
                   "variants": [{"code": "S1", "name": "Bite", "detail": "",
                                 "qty": [{"ref": "base", "g": 25}]}]},
    }))
    return workspace([])


SMALL_BANDS = {"min_protein": 165, "min_kcal": 600, "max_kcal": 800, "min_fiber": 10}


def test_batch_plan_can_reuse_a_lunch_on_friday(project, workspace):
    ws = synthetic_workspace(project, workspace, "porridge")
    draft = loop.plan_next_week(ws, 3, bands=SMALL_BANDS)
    friday = draft["days"][4]
    assert friday["dinner"] == friday["lunch"] and friday["dinner"].endswith("-lunch")
    loop.promote_week_draft(ws, 3)


def test_low_appetite_shake_is_the_fallback_breakfast(project, workspace):
    ws = synthetic_workspace(project, workspace, "low-appetite-shake")
    draft = loop.plan_next_week(ws, 3, bands=SMALL_BANDS)
    assert {day["breakfast"] for day in draft["days"]} == {"low-appetite-shake"}


def test_planner_prefers_other_breakfasts(workspace):
    draft = loop.plan_next_week(workspace([]), 3)
    assert draft["days"][0]["breakfast"] != "low-appetite-shake"


def test_promote_publishes_only_validated_slots(workspace, project):
    ws = workspace([])
    draft = loop.plan_next_week(ws, 3)
    target = loop.promote_week_draft(ws, 3)
    assert target == ws.week_path(3)
    public = json.loads(target.read_text(encoding="utf-8"))
    assert set(public) == {"week", "subtitle", "sheetNote", "groceryNote", "targets", "days", "panels", "swaps"}
    assert public["days"] == draft["days"]
    with pytest.raises(FileExistsError):
        loop.promote_week_draft(ws, 3)
    target.write_text("{}", encoding="utf-8")
    loop.promote_week_draft(ws, 3, force=True)
    assert json.loads(target.read_text(encoding="utf-8")) == public
    result = subprocess.run([sys.executable, str(project / "scripts" / "build.py")], capture_output=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("change", [
    lambda draft: draft.update(week=4),
    lambda draft: draft.update(week="3"),
    lambda draft: draft["days"].pop(),
    lambda draft: draft["days"][0].update(lunch="not-a-recipe"),
    lambda draft: draft["days"][0].update(dinner="snacks"),
    lambda draft: draft["days"][0].update(snack="S99"),
    lambda draft: draft["days"][0].update(breakfast=["protein-oat-pancakes"]),
    lambda draft: draft["days"].__setitem__(0, "Mon"),
])
def test_promote_rejects_tampered_drafts(workspace, project, change):
    ws = workspace([])
    loop.plan_next_week(ws, 3)
    path = project / "private" / "week-03-draft.json"
    draft = json.loads(path.read_text(encoding="utf-8"))
    change(draft)
    path.write_text(json.dumps(draft), encoding="utf-8")
    with pytest.raises(ValueError):
        loop.promote_week_draft(ws, 3)
    assert not (project / "data" / "week-03.json").exists()


def test_promote_refuses_a_week_that_breaches_limits(workspace, project, monkeypatch):
    ws = workspace([])
    loop.plan_next_week(ws, 3)
    monkeypatch.setitem(ws.build.CONFIG, "limits", {"sodium": [1, "max"]})
    with pytest.raises(loop.PlannerError):
        loop.promote_week_draft(ws, 3)
    assert not (project / "data" / "week-03.json").exists()


def whey(item_id="whey", quantity=500, unit="g", **fields):
    return item(item_id, quantity=quantity, unit=unit,
                **{"name": "Whey isolate", "location": "Pantry", **fields})


def test_cook_draws_down_matches_in_a_fixed_order(workspace):
    ws = workspace([
        whey("z-freezer", location="Freezer"),
        whey("b-fridge", 10, location="Fridge"),
        whey("c-low", 5, lowStock=True, location="Freezer"),
        whey("d-expiring", 20, expiry="2026-12-20"),
    ])
    changes = loop.cook(ws, "S4+", dry_run=True)["changes"]
    assert [(change["itemId"], change["amount"]) for change in changes] == [
        ("d-expiring", 20), ("c-low", 5), ("b-fridge", 10), ("z-freezer", 10)]


@pytest.mark.parametrize(("unit", "low", "expected"), [
    ("kg", False, {"action": "mark_low"}),
    ("lb", False, {"action": "mark_low"}),
    ("l", False, {"action": "mark_low"}),
    ("tub", False, {"action": "mark_low"}),
    ("kg", True, {"action": "decrement", "amount": 1}),
    ("tub", True, {"action": "decrement", "amount": 1}),
    ("g", False, {"action": "decrement", "amount": 45}),
    ("oz", False, {"action": "decrement", "amount": 2}),
    ("containers", False, {"action": "mark_low"}),
])
def test_cook_delta_depends_on_the_item_unit(workspace, unit, low, expected):
    ws = workspace([whey(quantity=500, unit=unit, lowStock=low)])
    assert loop.cook(ws, "S4+", dry_run=True)["changes"] == [{"itemId": "whey", **expected}]


def test_cook_pools_eggs_into_one_change(workspace):
    result = loop.cook(workspace([item(quantity=12)]), "savory-cottage-cheese-scramble", dry_run=True)
    assert result["changes"] == [{"itemId": "one", "action": "decrement", "amount": 5}]
    carton = loop.cook(workspace([item(quantity=1, unit="carton")]),
                       "savory-cottage-cheese-scramble", dry_run=True)
    assert carton["changes"] == [{"itemId": "one", "action": "mark_low"}]


def test_cook_pools_raw_and_cooked_chicken(workspace):
    stock = loop.Stock(workspace([chicken(1000)]))
    qty = [{"ref": "chicken-breast-raw", "g": 200}, {"ref": "chicken-breast-cooked", "g": 74}]
    changes, report = loop._plan_consume(stock, qty, 1, False)
    assert changes == [{"itemId": "chicken", "action": "decrement", "amount": 300}]
    assert report["shortfalls"] == {}


def test_cook_reports_shortfall_and_skips_staples(workspace):
    ws = workspace([chicken(50), item("salt", "Salt", 1, "box")])
    result = loop.cook(ws, "tuscan-chicken-white-beans", dry_run=True)
    assert result["shortfalls"]["chicken-breast-raw"] == 150
    assert "salt-added" in result["skipped_staples"] and "cannellini-canned" in result["unmatched"]
    assert [change["itemId"] for change in result["changes"]] == ["chicken"]
    included = loop.cook(ws, "tuscan-chicken-white-beans", include_staples=True, dry_run=True)
    assert "salt" in [change["itemId"] for change in included["changes"]]


@pytest.mark.parametrize(("recipe", "batches"), [
    ("snacks", 1), ("S99", 1), (None, 1), (["S1"], 1), ("S1", 0), ("S1", True), ("S1", 1.5)])
def test_cook_rejects_bad_requests(workspace, recipe, batches):
    with pytest.raises(ValueError):
        loop.cook(workspace([]), recipe, batches, dry_run=True)


def test_sync_refuses_an_unavailable_inventory(project, tmp_path):
    config = bridge.resolve_kitchen_config(str(tmp_path / "none"), str(tmp_path / "none.json"), env={})
    ws = loop.Workspace(project, config, TODAY)
    for action in (lambda: loop.cook(ws, "S4+"), lambda: loop.shop(ws, 2)):
        with pytest.raises(bridge.KitchenSyncError) as error:
            action()
        assert error.value.status_code == 503


@needs_node
def test_second_cook_uses_up_a_low_package_then_undo_restores_it(workspace, inventory_path):
    ws = workspace([whey(quantity=1, unit="tub")])
    first = loop.cook(ws, "S4+")
    assert first["appliedCount"] == 1 and stored(inventory_path)["whey"]["lowStock"] is True
    second = loop.cook(workspace(), "S4+")
    assert stored(inventory_path)["whey"]["status"] == "out"
    with pytest.raises(bridge.KitchenSyncError) as conflict:
        loop.undo(ws, first["undoId"])
    assert conflict.value.status_code == 409
    assert loop.undo(ws, second["undoId"])["undone"] is True
    assert stored(inventory_path)["whey"]["status"] == "in"
    assert loop.undo(ws, second["undoId"])["alreadyUndone"] is True


@needs_node
def test_repeating_a_sync_id_applies_once(workspace, inventory_path):
    ws = workspace([whey(quantity=45)])
    first = loop.cook(ws, "S4+", sync_id="tap-1")
    again = loop.cook(workspace(), "S4+", sync_id="tap-1")
    assert again["duplicate"] is True and again["appliedCount"] == 0 and again["undoId"] == first["undoId"]
    assert len(read_state(inventory_path)["syncLog"]) == 1


@needs_node
def test_cook_s4_plus_from_the_command_line(workspace, project, inventory_path):
    workspace([whey()])
    base = [sys.executable, str(project / "scripts" / "kitchen_loop.py")]
    common = ["--kitchen-dir", str(KITCHEN_CHECKOUT), "--inventory", str(inventory_path),
              "--today", TODAY.isoformat()]
    run = subprocess.run([*base, "cook", "S4+", *common], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    output = json.loads(run.stdout)
    entry = read_state(inventory_path)["syncLog"][0]
    assert entry["recipeSlug"] == "S4+" and entry["source"] == "meal-plan-cli"
    assert len(entry["syncId"]) == 32 and int(entry["syncId"], 16) >= 0
    assert stored(inventory_path)["whey"]["quantity"] == 455
    undone = subprocess.run([*base, "undo", output["undoId"], *common], capture_output=True, text=True)
    assert undone.returncode == 0 and stored(inventory_path)["whey"]["quantity"] == 500
    bad = subprocess.run([*base, "cook", "S99", *common], capture_output=True, text=True)
    assert bad.returncode == 1 and "Unknown recipe" in bad.stderr


def test_command_line_runs_the_read_only_commands(project, inventory_path, capsys):
    write_inventory(inventory_path, [whey()])
    common = ["--inventory", str(inventory_path), "--today", TODAY.isoformat()]
    for argv in (["grocery", "--week", "2"], ["readiness"], ["plan-week", "--week", "3"],
                 ["promote-week", "--week", "3"], ["cook", "S4+", "--dry-run"],
                 ["shop", "--week", "2", "--all-buy", "--dry-run"]):
        assert loop.main([*argv, *common], root=project) == 0
        assert json.loads(capsys.readouterr().out)
    assert loop.main(["promote-week", "--week", "3", *common], root=project) == 1
    assert "--force" in capsys.readouterr().err


@contextmanager
def fake_kitchen(items):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, data):
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/health":
                self._reply({"ok": True, "service": "kitchen-inventory"})
            else:
                self._reply({"version": 2, "revision": 1, "updatedAt": "", "source": "disk",
                             "photos": [], "items": items, "recentSyncs": []})

        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self._reply({"revision": 2, "items": items, "undoId": "undo-1", "duplicate": False})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_cook_s4_plus_posts_to_the_kitchen_api(project):
    with fake_kitchen([whey()]) as (url, received):
        config = bridge.resolve_kitchen_config(api_url=url, env={})
        result = loop.cook(loop.Workspace(project, config, TODAY), "S4+")
    assert result["undoId"] == "undo-1"
    path, payload = received[0]
    assert path == "/api/sync/consume" and payload["recipeSlug"] == "S4+"
    assert payload["changes"] == [{"itemId": "whey", "action": "decrement", "amount": 45}]
    assert len(payload["syncId"]) == 32 and payload["source"] == "meal-plan-cli"


def test_shop_picks_one_target_per_ref(workspace):
    ws = workspace([whey("b-pantry", 1), whey("a-fridge", 1, location="Fridge"), whey("c-pantry", 1)])
    result = loop.shop(ws, 2, ["whey-isolate"], dry_run=True)
    assert len(result["changes"]) == 1 and result["changes"][0]["itemId"] == "b-pantry"


def test_shop_amounts_are_whole_units_of_at_least_one(workspace):
    ws = workspace([whey(quantity=100_0, unit="g"), chicken(1, "pack")])
    result = loop.shop(ws, 2, ["whey-isolate", "chicken-breast-raw"], dry_run=True)
    amounts = {change["itemId"]: change["amount"] for change in result["changes"]}
    needed = loop.compute_pantry_grocery(ws, 2)
    rows = {row["ref"]: row for status in ("buy", "check", "have") for row in needed[status]}
    assert amounts["whey"] == 1
    assert amounts["chicken"] == max(1, math.ceil(rows["chicken-breast-raw"]["shortfall_grams"] / 454))


def test_shop_pools_new_items_shared_by_two_refs(workspace):
    demand = {"egg-whole": 600, "egg-white": 396, "chicken-breast-raw": 300, "chicken-breast-cooked": 500}
    stock = loop.Stock(workspace([]))
    rows = loop.split_demand(stock, demand)
    changes, result = loop._plan_restock(stock, rows, list(demand))
    lines = {line["name"]: line for line in result["lines"]}
    assert len(changes) == 2 and lines["Eggs"]["amount"] == 2
    assert lines["Eggs"]["refs"] == ["egg-whole", "egg-white"] and lines["Eggs"]["unit"] == "cartons"
    assert lines["Chicken breast"]["refs"] == ["chicken-breast-raw", "chicken-breast-cooked"]
    assert lines["Chicken breast"]["amount"] == math.ceil((300 + 500 / 0.74) / 454)


def test_shop_never_tops_up_expired_stock(workspace):
    ws = workspace([whey(expiry="2026-01-01")])
    change = loop.shop(ws, 2, ["whey-isolate"], dry_run=True)["changes"][0]
    assert "itemId" not in change and change["item"]["name"] == "Whey protein isolate"


def test_every_new_shopping_item_matches_the_ref_it_was_bought_for(workspace):
    ws = workspace([])
    for ref, spec in ws.kitchen_map.items():
        new = {"name": spec["aliases"][0].capitalize(), "brand": "", "category": spec["default_category"]}
        assert bridge.match_ref_items(ref, spec, [new]), ref


@pytest.mark.parametrize("refs", [["not-a-ref"], "whey-isolate", [1]])
def test_shop_rejects_refs_outside_the_week(workspace, refs):
    with pytest.raises(ValueError):
        loop.shop(workspace([]), 2, refs, dry_run=True)


@needs_node
def test_shop_restocks_out_rows_from_zero_and_creates_the_rest(workspace, inventory_path):
    ws = workspace([whey(quantity=7, unit="tub", status="out", shopping=True)])
    result = loop.shop(ws, 2, sync_id="trip-1")
    state = stored(inventory_path)
    assert state["whey"]["quantity"] == 1 and state["whey"]["status"] == "in"
    assert state["whey"]["shopping"] is False
    assert len(result["createdIds"]) == len(state) - 1 > 0
    assert read_state(inventory_path)["syncLog"][0]["week"] == 2
    assert loop.shop(workspace(), 2, sync_id="trip-1")["duplicate"] is True
    assert loop.compute_pantry_grocery(workspace(), 2)["buy"] == []
    loop.undo(ws, result["undoId"])
    assert set(stored(inventory_path)) == {"whey"} and stored(inventory_path)["whey"]["quantity"] == 7


@needs_node
def test_cook_and_shop_send_base_revision_and_prevent_stale_or_concurrent_duplication(workspace, inventory_path, monkeypatch):
    ws = workspace([whey(quantity=500, unit="g")])
    original_sync = bridge.sync_inventory

    def mutate_before_sync(config, action, payload):
        assert payload["baseRevision"] == 1
        data = read_state(inventory_path)
        data["revision"] = 2
        data["items"][0].update(quantity=1, unit="kg", itemRevision=2)
        inventory_path.write_text(json.dumps(data), encoding="utf-8")
        return original_sync(config, action, payload)

    monkeypatch.setattr(bridge, "sync_inventory", mutate_before_sync)
    with pytest.raises(bridge.KitchenSyncError) as failure:
        loop.cook(ws, "S4+", sync_id="stale-cook")
    assert failure.value.status_code == 409
    assert stored(inventory_path)["whey"]["quantity"] == 1
    assert stored(inventory_path)["whey"]["unit"] == "kg"

    # Concurrent shop calls planned against the same empty store must not create duplicate rows.
    monkeypatch.setattr(bridge, "sync_inventory", original_sync)
    ws_empty = workspace([])
    barrier = threading.Barrier(2)

    def racing_sync(config, action, payload):
        barrier.wait(timeout=5)
        return original_sync(config, action, payload)

    monkeypatch.setattr(bridge, "sync_inventory", racing_sync)
    outcomes = []

    def runner(sid):
        try:
            outcomes.append(("ok", loop.shop(ws_empty, 2, ["whey-isolate"], sync_id=sid)))
        except bridge.KitchenSyncError as exc:
            outcomes.append(("err", exc.status_code))

    threads = [threading.Thread(target=runner, args=(f"race-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(kind for kind, _ in outcomes) == ["err", "ok"]
    assert [code for kind, code in outcomes if kind == "err"] == [409]
    assert len(read_state(inventory_path)["items"]) == 1
    # Retrying the committed syncId against a newer revision still returns duplicate=True.
    monkeypatch.setattr(bridge, "sync_inventory", original_sync)
    winner_id = next(r for kind, r in outcomes if kind == "ok")
    assert winner_id["appliedCount"] == 1
    sync_id = read_state(inventory_path)["syncLog"][0]["syncId"]
    assert loop.shop(workspace(), 2, ["whey-isolate"], sync_id=sync_id)["duplicate"] is True
