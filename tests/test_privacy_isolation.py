import json
import shutil
import subprocess
import sys

import pytest

from test_kitchen_loop import (
    KITCHEN_CHECKOUT, TODAY, bridge, copy_kitchen, item, loop, make_project, whey, write_inventory,
)


CANARY = "SECRET_CANARY_PANTRY_999"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in ("KITCHEN_INVENTORY_DIR", "KITCHEN_INVENTORY_PATH", "KITCHEN_API_URL"):
        monkeypatch.delenv(name, raising=False)


def build_site(project):
    result = subprocess.run([sys.executable, str(project / "scripts" / "build.py")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    pages = [project / "index.html", *project.glob("weeks/**/*.html"), *project.glob("recipes/*.html")]
    return {str(path.relative_to(project)): path.read_bytes() for path in pages}


def canary_items():
    return [item("canary", f"{CANARY} eggs", 2, brand=CANARY, notes=CANARY, shelf=CANARY),
            whey("canary-whey", name=f"{CANARY} whey isolate", expiry=TODAY.isoformat())]


def private_workspace(tmp_path, project):
    """A project beside a kitchen checkout, both holding canary inventory."""
    kitchen = tmp_path / "sites" / "kitchen-inventory"
    if KITCHEN_CHECKOUT is not None:
        copy_kitchen(tmp_path)
    state = kitchen / "data" / "inventory.json"
    write_inventory(state, canary_items())
    config = bridge.resolve_kitchen_config(str(kitchen), str(state), env={})
    return loop.Workspace(project, config, TODAY)


def test_public_pages_ignore_the_kitchen_and_private_folder(tmp_path):
    project = make_project(tmp_path)
    clean = build_site(project)
    ws = private_workspace(tmp_path, project)
    loop.write_grocery(ws, loop.compute_pantry_grocery(ws, 2))
    loop.write_readiness(ws, loop.compute_readiness(ws))
    loop.plan_next_week(ws, 3)
    if KITCHEN_CHECKOUT is not None and shutil.which("node"):
        loop.cook(ws, "S4+")
        loop.shop(ws, 2)
    else:
        loop.cook(ws, "S4+", dry_run=True)
        loop.shop(ws, 2, dry_run=True)
    assert CANARY in (project / "private" / "week-02-grocery.html").read_text(encoding="utf-8")
    assert build_site(project) == clean


def test_promotion_drops_every_private_field(tmp_path):
    project = make_project(tmp_path)
    ws = private_workspace(tmp_path, project)
    loop.plan_next_week(ws, 3)
    path = project / "private" / "week-03-draft.json"
    draft = json.loads(path.read_text(encoding="utf-8"))
    canaries = [CANARY, "SECRET_CANARY_DAY_999", "SECRET_CANARY_TRAINING_999", "SECRET_CANARY_DINNER_999",
                "SECRET_CANARY_FIELDS_999"]
    draft["days"][0]["day"] = canaries[1]
    draft["days"][0]["training"] = canaries[2]
    draft["days"][0]["dinnerNote"] = canaries[3]
    extra = canaries[4]
    draft.update(subtitle=extra, sheetNote=extra, groceryNote=CANARY, targets=[{"value": extra, "label": extra}],
                 panels=[{"title": extra, "items": [CANARY]}], swaps=[extra], grocery={extra: [CANARY]},
                 _kitchen_meta={"note": CANARY})
    draft["days"][1].update(strength=extra, lunchNote=extra, breakfastOverride={"oats-dry": 1})
    path.write_text(json.dumps(draft), encoding="utf-8")

    published = loop.promote_week_draft(ws, 3).read_text(encoding="utf-8")
    pages = build_site(project)
    assert "weeks/week-03/index.html" in pages and "weeks/week-03/grocery.html" in pages
    for canary in canaries:
        assert canary not in published
        assert not [name for name, body in pages.items() if canary.encode() in body]
    assert "breakfastOverride" not in published
