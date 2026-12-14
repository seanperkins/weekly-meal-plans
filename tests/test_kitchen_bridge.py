import errno
import importlib.util
import json
import subprocess
import threading
from contextlib import contextmanager
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import URLError

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load_script("kitchen_bridge")
build = load_script("build")
KITCHEN_MAP = bridge.load_kitchen_map()


def inventory_item(item_id="one", name="Eggs", **fields):
    return {
        "id": item_id, "name": name, "brand": "", "category": "", "shelf": "",
        "quantity": 1, "unit": "carton", "confidence": "confirmed", "notes": "",
        "position": [50, 50], "photo": None, "location": "Fridge", "status": "in",
        "shopping": False, "expiry": "", **fields,
    }


def inventory(envelope):
    core = {"version": 2, "revision": 1, "updatedAt": "", "photos": [], "items": [inventory_item()]}
    if envelope == "disk":
        return dict(core, source="disk", bulkReplaceRevision=0, syncLog=[])
    return dict(core, source="seed", recentSyncs=[])


def test_map_covers_canonical_ingredients():
    ingredients = build.read("ingredients.json")
    assert set(KITCHEN_MAP) == {ref for ref in ingredients if not ref.startswith("_")}
    for spec in KITCHEN_MAP.values():
        assert spec["aliases"] and isinstance(spec["exclude"], list)
        for text in spec["aliases"] + spec["exclude"]:
            assert text and text == bridge.normalize(text)
        assert spec["package_grams"] > 0
        assert spec["consumable_mode"] in ("discrete", "staple")
        assert spec["default_location"] in bridge.LOCATIONS
        assert spec["default_category"]
        assert spec["default_unit"] in spec["unit_grams"]
        for unit, grams in spec["unit_grams"].items():
            assert unit == bridge.normalize(unit) and grams > 0


@pytest.mark.parametrize(("name", "refs", "expected"), [
    ("Powdered peanut butter PB2", ("pb-powdered", "peanut-butter"), "pb-powdered"),
    ("Natural Peanut Butter", ("pb-powdered", "peanut-butter"), "peanut-butter"),
    ("Unsweetened Soy Milk", ("soy-milk-unsweetened", "soy-sauce-low-sodium"), "soy-milk-unsweetened"),
    ("Reduced sodium soy sauce", ("soy-milk-unsweetened", "soy-sauce-low-sodium"), "soy-sauce-low-sodium"),
    ("Whole Peeled Tomatoes", ("tomatoes-crushed", "cherry-tomatoes"), "tomatoes-crushed"),
    ("Cherry Tomatoes", ("tomatoes-crushed", "cherry-tomatoes"), "cherry-tomatoes"),
    ("Olive Oil", ("olive-oil", "neutral-oil", "sesame-oil"), "olive-oil"),
    ("Canola Oil", ("olive-oil", "neutral-oil", "sesame-oil"), "neutral-oil"),
    ("Toasted Sesame Oil", ("olive-oil", "neutral-oil", "sesame-oil"), "sesame-oil"),
    ("Chicken Thighs", ("chicken-thigh-raw", "chicken-breast-raw", "chicken-broth"), "chicken-thigh-raw"),
    ("Chicken Breast", ("chicken-thigh-raw", "chicken-breast-raw", "chicken-broth"), "chicken-breast-raw"),
    ("Chicken Stock", ("chicken-thigh-raw", "chicken-breast-raw", "chicken-broth"), "chicken-broth"),
    ("Rice Wine Vinegar", ("rice-vinegar", "vinegar"), "rice-vinegar"),
    ("Apple Cider Vinegar", ("rice-vinegar", "vinegar"), "vinegar"),
    ("Red Wine Vinegar", ("rice-vinegar", "vinegar"), "vinegar"),
    ("Balsamic Vinegar", ("rice-vinegar", "vinegar"), "vinegar"),
])
def test_map_distinguishes_similar_labels(name, refs, expected):
    item = inventory_item(name=name)
    assert [ref for ref in refs if bridge.match_ref_items(ref, KITCHEN_MAP[ref], [item])] == [expected]


def test_matching_uses_normalized_whole_tokens_and_categories():
    ref = "lemon-juice"
    item = inventory_item(name="Lémon–juice")
    assert bridge.match_ref_items(ref, KITCHEN_MAP[ref], [item]) == [item]
    apple = inventory_item(name="Pineapple")
    assert not bridge.match_ref_items("apple", KITCHEN_MAP["apple"], [apple])
    spice = inventory_item(name="Unlisted Blend", category="Herbs & spices")
    assert bridge.match_ref_items("spices-dry", KITCHEN_MAP["spices-dry"], [spice]) == [spice]


def test_override_pins_replace_aliases_and_ignores_win(tmp_path):
    override_path = tmp_path / "kitchen-overrides.json"
    assert bridge.load_overrides(override_path) == {}
    override_path.write_text(json.dumps({"apple": {"itemIds": ["pinned", "blocked"], "ignoreItemIds": ["blocked"]}}))
    pinned = inventory_item("pinned", "Fruit")
    blocked = inventory_item("blocked", "Apples")
    automatic = inventory_item("auto", "Apple")
    assert bridge.match_ref_items("apple", KITCHEN_MAP["apple"], [automatic, blocked, pinned],
                                  bridge.load_overrides(override_path)) == [pinned]


@pytest.mark.parametrize(("unit", "grams"), [
    ("grams", 2), ("kg", 2000), ("ounces", 56.699), ("lbs", 907.184),
    ("ml", 2), ("liters", 2000), ("cans", 480), ("group", None), ("containers", None),
])
def test_universal_units_and_known_containers(unit, grams):
    spec = KITCHEN_MAP["black-beans-canned"]
    per_unit = bridge.item_grams_per_unit(inventory_item(unit=unit, quantity=2), spec)
    assert (None if per_unit is None else per_unit * 2) == grams
    spec = dict(spec, unit_grams={"g": 500})
    assert bridge.item_grams_per_unit(inventory_item(unit="g", quantity=2), spec) * 2 == 2
    assert bridge.estimate_item_pool_units(inventory_item(unit="can", status="out"), spec) is None
    assert bridge.estimate_item_pool_units(inventory_item(unit="can", quantity=0), spec) is None


def test_shared_pool_handles_shell_eggs_liquid_whites_and_raw_chicken():
    whole, whites = (KITCHEN_MAP[ref] for ref in ("egg-whole", "egg-white"))
    carton = inventory_item()
    assert bridge.estimate_item_pool_units(carton, whole) == bridge.estimate_item_pool_units(carton, whites) == 12
    assert 50 / whole["grams_per_pool_unit"] + 132 / whites["grams_per_pool_unit"] == 5
    shell_eggs_by_weight = inventory_item(unit="g", quantity=600)
    assert bridge.estimate_item_pool_units(shell_eggs_by_weight, whites) == 12
    liquid = inventory_item(name="Liquid Egg Whites", unit="bottle")
    assert bridge.item_grams_per_unit(liquid, whites) == 454
    assert bridge.estimate_item_pool_units(liquid, whites) == pytest.approx(454 / 33)
    assert not bridge.match_ref_items("egg-whole", whole, [liquid])
    cooked = KITCHEN_MAP["chicken-breast-cooked"]
    raw_pack = inventory_item(name="Chicken Breasts", unit="g", quantity=700)
    assert bridge.estimate_item_pool_units(raw_pack, cooked) == 700
    cooked_pack = inventory_item(name="Cooked Chicken Breast", unit="g", quantity=500)
    demand = 500 / cooked["grams_per_pool_unit"]
    assert demand == pytest.approx(675.676, abs=0.001)
    assert bridge.estimate_item_pool_units(cooked_pack, cooked) == pytest.approx(demand)


@pytest.mark.parametrize(("value", "expected"), [
    ("", (None, False)), ("2026-02-31", (None, True)), ("20240229", (None, True)),
    ("2024-02-29", (date(2024, 2, 29), False)),
])
def test_expiry_parser(value, expected):
    assert bridge.parse_expiry_date(value) == expected


@pytest.mark.parametrize("url", [
    "https://evil.com", "http://192.168.1.5:3000", "http://localhost", "http://localhost:0",
    "http://localhost:65536", "http://localhost:3000/", "http://x@localhost:3000",
    "http://localhost:3000?query", "http://[::1]:3000", "http://127.0.0.1:3000#",
])
def test_api_origin_is_strictly_loopback(url):
    with pytest.raises(ValueError, match="KITCHEN_API_URL"):
        bridge.resolve_kitchen_config(api_url=url, env={})


@pytest.mark.parametrize("setting", ["inventory_path", "kitchen_dir", "KITCHEN_INVENTORY_PATH", "KITCHEN_INVENTORY_DIR"])
def test_local_override_isolates_both_transports(setting, tmp_path, monkeypatch):
    target = tmp_path / "custom.json" if "path" in setting.lower() else tmp_path
    values = {setting: str(target)}
    config = bridge.resolve_kitchen_config(env=values) if setting.isupper() else bridge.resolve_kitchen_config(env={}, **values)
    assert config["http_enabled"] is False
    monkeypatch.setattr(bridge, "_check_health", lambda _: pytest.fail("Unexpected HTTP connection"))
    monkeypatch.setattr(bridge, "_cli_path", lambda _: tmp_path / "inventory-cli.mjs")
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, json.dumps(inventory("disk")), "")

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    assert bridge.load_inventory(config)["source"] == "seed_fallback"
    bridge.sync_inventory(config, "consume", {"syncId": "cook-1"})
    expected = ["--inventory", str(target.resolve())] if "path" in setting.lower() else ["--data-dir", str(target.resolve() / "data")]
    assert [(args[2], args[3:]) for args, _ in calls] == [("read", expected), ("consume", expected)]
    assert all(kwargs["shell"] is False and kwargs["timeout"] == 15 for _, kwargs in calls)
    assert json.loads(calls[1][1]["input"]) == {"syncId": "cook-1"}


@contextmanager
def kitchen_http(responses):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            content = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            requests.append((self.command, self.path, self.headers.get("Content-Type"), content))
            status, body = responses[self.path]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        do_GET = do_POST = handle_request

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def test_live_http_read_and_write_preserve_conflicts(tmp_path):
    error = {"error": "revision_conflict", "revision": 3}
    responses = {
        "/api/health": (200, {"ok": True, "service": "kitchen-inventory"}),
        "/api/inventory": (200, inventory("http")),
        "/api/sync/restock": (200, {"undoId": "undo-1"}),
        "/api/sync/consume": (409, error),
    }
    with kitchen_http(responses) as (url, requests):
        config = bridge.resolve_kitchen_config(kitchen_dir=tmp_path, api_url=url, env={})
        assert bridge.load_inventory(config) == inventory("http")
        assert bridge.sync_inventory(config, "restock", {"syncId": "shop-1"}) == {"undoId": "undo-1"}
        with pytest.raises(bridge.KitchenSyncError) as failure:
            bridge.sync_inventory(config, "consume", {"syncId": "cook-1"})
        assert failure.value.status_code == 409 and failure.value.body == error
    assert [(method, path) for method, path, _, _ in requests] == [
        ("GET", "/api/health"), ("GET", "/api/inventory"),
        ("GET", "/api/health"), ("POST", "/api/sync/restock"),
        ("GET", "/api/health"), ("POST", "/api/sync/consume"),
    ]
    assert requests[-1][2] == "application/json"
    assert json.loads(requests[-1][3]) == {"syncId": "cook-1"}


@pytest.mark.parametrize("bad_body", [b"{", {"version": 2}, dict(inventory("http"), recentSyncs={})])
def test_bad_http_inventory_never_reads_disk(bad_body, tmp_path):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory("disk")))
    responses = {"/api/health": (200, {"ok": True, "service": "kitchen-inventory"}),
                 "/api/inventory": (200, bad_body)}
    with kitchen_http(responses) as (url, _):
        config = bridge.resolve_kitchen_config(inventory_path=path, api_url=url, env={})
        with pytest.raises(bridge.InventoryCorruptError):
            bridge.load_inventory(config)


@pytest.mark.parametrize("health", [(200, {"ok": True, "service": "other"}), (503, {})])
def test_foreign_http_health_never_falls_back(health, tmp_path):
    with kitchen_http({"/api/health": health}) as (url, requests):
        config = bridge.resolve_kitchen_config(kitchen_dir=tmp_path, api_url=url, env={})
        with pytest.raises(bridge.ForeignServiceError):
            bridge.load_inventory(config)
        with pytest.raises(bridge.ForeignServiceError):
            bridge.sync_inventory(config, "undo", {"undoId": "undo-1"})
    assert [path for _, path, _, _ in requests] == ["/api/health"] * 2


@pytest.mark.parametrize("inventory_override", [False, True])
def test_offline_http_uses_same_resolved_cli_args_to_read_and_write(inventory_override, tmp_path, monkeypatch):
    cli = tmp_path / "scripts" / "inventory-cli.mjs"
    cli.parent.mkdir()
    cli.touch()
    file = tmp_path / "alternate.json" if inventory_override else None
    config = bridge.resolve_kitchen_config(kitchen_dir=tmp_path, inventory_path=file,
                                           env={"KITCHEN_API_URL": "http://localhost:3001"})

    def refused(*_, **__):
        raise URLError(ConnectionRefusedError(errno.ECONNREFUSED, "offline"))

    monkeypatch.setattr(bridge, "_request_json", refused)
    monkeypatch.setattr(bridge.shutil, "which", lambda _: "node")
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        output = inventory("disk") if args[2] == "read" else {"undone": True}
        return subprocess.CompletedProcess(args, 0, json.dumps(output), "")

    monkeypatch.setattr(bridge.subprocess, "run", fake_run)
    assert bridge.load_inventory(config)["source"] == "seed_fallback"
    assert bridge.sync_inventory(config, "undo", {"undoId": "undo-1"}) == {"undone": True}
    expected = ["--inventory", str(file.resolve())] if file else ["--data-dir", str(tmp_path.resolve() / "data")]
    assert [(args, kwargs["shell"]) for args, kwargs in calls] == [
        (["node", str(cli.resolve()), "read", *expected], False),
        (["node", str(cli.resolve()), "undo", *expected], False),
    ]
    assert not config["inventory_path"].exists()


@pytest.mark.parametrize("body", [b"{", b'{"version": 2}', json.dumps(dict(inventory("disk"), items=[{}])).encode()])
def test_corrupt_disk_fails_closed(body, tmp_path, monkeypatch):
    config = bridge.resolve_kitchen_config(kitchen_dir=tmp_path, env={})
    config["inventory_path"].parent.mkdir()
    config["inventory_path"].write_bytes(body)
    monkeypatch.setattr(bridge, "_cli_path", lambda _: pytest.fail("Corrupt state must never use the CLI fallback"))
    with pytest.raises(bridge.InventoryCorruptError):
        bridge.load_inventory(config)


def test_disk_accepts_legacy_expiry_and_out_quantity(tmp_path):
    path = tmp_path / "inventory.json"
    state = inventory("disk")
    state["items"][0].update(status="out", quantity=5, expiry="2026-02-31")
    path.write_text(json.dumps(state))
    config = bridge.resolve_kitchen_config(inventory_path=path, env={})
    assert bridge.load_inventory(config) == dict(state, source="disk")


@pytest.mark.parametrize("mutator", [
    lambda s: s.update(syncLog=[None]),
    lambda s: s.update(source="http"),
    lambda s: s.update(revision=3, syncLog=[
        {"undoId": "u1", "syncId": "s1", "type": "consume", "appliedRevision": 2, "undoneAt": None,
         "summary": "x", "beforeItems": {}, "createdIds": [], "addedPhotoIds": []},
        {"undoId": "u2", "syncId": "s2", "type": "consume", "appliedRevision": 2, "undoneAt": None,
         "summary": "y", "beforeItems": {}, "createdIds": [], "addedPhotoIds": []},
    ]),
    lambda s: s.update(revision=2, syncLog=[
        {"undoId": "u1", "syncId": "s1", "type": "consume", "appliedRevision": 2, "undoneAt": None,
         "summary": "x", "beforeItems": {"bad": {"id": "other"}}, "createdIds": [], "addedPhotoIds": []},
    ]),
    lambda s: s.update(revision=2, syncLog=[
        {"undoId": "u1", "syncId": "s1", "type": "consume", "appliedRevision": 2, "undoneAt": "not-a-date",
         "summary": "x", "beforeItems": {}, "createdIds": [], "addedPhotoIds": []},
    ]),
    lambda s: s.update(revision=2, syncLog=[
        {"undoId": "u1", "syncId": "s1", "type": "consume", "appliedRevision": 2,
         "summary": "x", "beforeItems": {}, "createdIds": [], "addedPhotoIds": []},
    ]),
    lambda s: s.update(updatedAt="not-a-date"),
])
def test_disk_validation_rejects_corrupt_sync_log_matching_node_contract(tmp_path, mutator):
    path = tmp_path / "inventory.json"
    state = inventory("disk")
    mutator(state)
    path.write_text(json.dumps(state))
    config = bridge.resolve_kitchen_config(inventory_path=path, env={})
    with pytest.raises(bridge.InventoryCorruptError):
        bridge.load_inventory(config)


def test_disk_validation_accepts_valid_undone_timestamp(tmp_path):
    path = tmp_path / "inventory.json"
    state = inventory("disk")
    state.update(revision=3, updatedAt="2026-12-13T21:00:00.000Z", syncLog=[
        {"undoId": "u1", "syncId": "s1", "type": "consume", "appliedRevision": 2,
         "undoneAt": "2026-12-13T21:00:00.000Z", "summary": "x", "beforeItems": {},
         "createdIds": [], "addedPhotoIds": []},
    ])
    path.write_text(json.dumps(state))
    config = bridge.resolve_kitchen_config(inventory_path=path, env={})
    loaded = bridge.load_inventory(config)
    assert loaded["revision"] == 3 and loaded["syncLog"][0]["undoneAt"] == "2026-12-13T21:00:00.000Z"


def test_missing_inventory_is_actionable_and_side_effect_free(tmp_path):
    config = bridge.resolve_kitchen_config(kitchen_dir=tmp_path / "missing", env={})
    state = bridge.load_inventory(config)
    assert state["source"] == "unavailable" and state["items"] == [] and state["message"]
    assert not config["kitchen_dir"].exists()
    with pytest.raises(bridge.KitchenSyncError) as failure:
        bridge.sync_inventory(config, "undo", {"undoId": "undo-1"})
    assert failure.value.status_code == 503


def test_week_ingredients_can_include_pantry():
    recipes = build.read("recipes.json")
    week = build.read("week-01.json")
    public, leftovers = build.week_ingredients(week, recipes)
    all_refs, private_leftovers = build.week_ingredients(week, recipes, include_pantry=True)
    assert private_leftovers == leftovers
    assert {ref: grams for ref, grams in all_refs.items() if ref not in build.PANTRY} == public
    assert all_refs.keys() & build.PANTRY


def test_week_limit_helper_uses_exact_totals_and_keeps_input_unchanged():
    recipes = build.read("recipes.json")
    ingredients = build.read("ingredients.json")
    day = build.read("week-01.json")["days"][0]
    computed = dict(day)
    build.compute_day(computed, recipes, ingredients)
    exact = computed["exact"]["protein"]
    week = {"days": [day]}
    original = json.loads(json.dumps(week))
    assert build.validate_week_limits(week, recipes, ingredients, {"protein": (exact, "min")}) == []
    assert build.validate_week_limits(week, recipes, ingredients, {"protein": (exact + 0.00001, "max")}) == []
    assert build.validate_week_limits(week, recipes, ingredients, {"protein": (exact, "max")}) == [
        {"day": day["day"], "nutrient": "protein", "value": exact, "limit": exact, "direction": "max"},
    ]
    assert build.validate_week_limits(week, recipes, ingredients, {"protein": (exact + 0.00001, "min")})[0]["direction"] == "min"
    assert week == original
