import json
import threading
from contextlib import contextmanager
from http.client import HTTPConnection

import pytest

from test_kitchen_loop import (
    KITCHEN_CHECKOUT, TODAY, bridge, loop, make_project, needs_node, read_state, stored, whey,
    write_inventory,
)
import kitchen_server


XSS = "<img src=x onerror=alert(1)>"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in ("KITCHEN_INVENTORY_DIR", "KITCHEN_INVENTORY_PATH", "KITCHEN_API_URL"):
        monkeypatch.delenv(name, raising=False)


class Dashboard:
    def __init__(self, server, project, inventory):
        self.port = server.server_address[1]
        self.project = project
        self.inventory = inventory

    def request(self, method, path, body=None, headers=None, raw=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = dict(headers or {})
        if body is not None:
            raw = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        try:
            connection.request(method, path, raw, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def post(self, path, body, headers=None):
        status, _, payload = self.request("POST", path, body, headers)
        return status, json.loads(payload)


@contextmanager
def serve(project, inventory, items):
    write_inventory(inventory, items)
    config = bridge.resolve_kitchen_config(
        str(KITCHEN_CHECKOUT or project / "no-kitchen"), str(inventory), env={})
    server = kitchen_server.create_dashboard_server(0, config, project, TODAY)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield Dashboard(server, project, inventory)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def dashboard(tmp_path):
    project = make_project(tmp_path)
    items = [whey(), whey("xss", name=f"{XSS} whey isolate")]
    with serve(project, tmp_path / "state" / "inventory.json", items) as running:
        yield running


def test_dashboard_binds_loopback_only(tmp_path):
    server = kitchen_server.create_dashboard_server(0, {}, tmp_path)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_served_routes_and_headers(dashboard):
    for path, content_type in (("/", "text/html"), ("/assets/style.css", "text/css"),
                               ("/api/health", "application/json")):
        status, headers, body = dashboard.request("GET", path)
        assert status == 200 and headers["Content-Type"].startswith(content_type) and body
        assert headers["X-Content-Type-Options"] == "nosniff" and headers["Cache-Control"] == "no-store"
        assert "Access-Control-Allow-Origin" not in headers
    assert json.loads(dashboard.request("GET", "/api/health")[2]) == {
        "ok": True, "service": "meal-plan-kitchen-dashboard"}


@pytest.mark.parametrize("path", [
    "/private/week-02-grocery.json", "/private/", "/.git/config", "/data/recipes.json",
    "/scripts/kitchen_server.py", "/assets/../data/recipes.json", "/assets/%2e%2e/data/recipes.json",
    "/index.html", "/api/inventory", "//data/recipes.json",
])
def test_nothing_outside_the_route_table_is_served(dashboard, path):
    assert dashboard.request("GET", path)[0] == 404


def test_unknown_post_routes_and_methods_are_rejected(dashboard):
    assert dashboard.post("/api/inventory", {})[0] == 404
    assert dashboard.request("DELETE", "/api/cook")[0] == 501


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1", "127.0.0.1:1", "[::1]:3001"])
def test_foreign_host_headers_are_forbidden(dashboard, host):
    assert dashboard.request("GET", "/api/state", headers={"Host": host})[0] == 403
    assert dashboard.post("/api/cook", {"recipeSlug": "S4+"}, {"Host": host})[0] == 403


@pytest.mark.parametrize("origin", ["http://evil.example", "http://127.0.0.1:3000", "null"])
def test_cross_origin_posts_are_forbidden(dashboard, origin):
    status, _ = dashboard.post("/api/plan-week", {"week": 3}, {"Origin": origin})
    assert status == 403 and not (dashboard.project / "private").exists()


def test_same_origin_posts_are_accepted(dashboard):
    for host in ("127.0.0.1", "localhost"):
        origin = f"http://{host}:{dashboard.port}"
        status, draft = dashboard.post("/api/plan-week", {"week": 3}, {"Origin": origin})
        assert status == 200 and len(draft["days"]) == 7


@pytest.mark.parametrize("headers", [
    {}, {"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}])
def test_posts_must_be_json(dashboard, headers):
    status, _, _ = dashboard.request("POST", "/api/cook", headers=headers, raw=b'{"recipeSlug":"S4+"}')
    assert status == 415


@pytest.mark.parametrize(("raw", "expected"), [(b"[1]", 400), (b"{", 400), (b"[" * 100000, 400)])
def test_malformed_json_is_rejected(dashboard, raw, expected):
    status, _, _ = dashboard.request("POST", "/api/cook", headers={"Content-Type": "application/json"}, raw=raw)
    assert status == expected


@pytest.mark.parametrize(("headers", "expected"), [
    ({"Content-Length": str(2 * 1024 * 1024)}, 413),
    ({"Transfer-Encoding": "chunked"}, 411),
])
def test_oversized_and_unsized_bodies_are_refused(dashboard, headers, expected):
    connection = HTTPConnection("127.0.0.1", dashboard.port, timeout=10)
    try:
        connection.putrequest("POST", "/api/cook")
        connection.putheader("Content-Type", "application/json")
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        assert connection.getresponse().status == expected
    finally:
        connection.close()


@pytest.mark.parametrize("query", ["abc", "0", "1000", "-1", "1.5", "", "%C2%B2", "2&week=3"])
def test_invalid_week_queries_are_rejected(dashboard, query):
    assert dashboard.request("GET", f"/api/state?week={query}")[0] == 400


@pytest.mark.parametrize("path", ["/api/shop", "/api/plan-week", "/api/promote-week"])
@pytest.mark.parametrize("week", ["2", True, 0, 1000, None, 2.0, "../../x"])
def test_invalid_week_bodies_are_rejected(dashboard, path, week):
    assert dashboard.post(path, {"week": week})[0] == 400


def test_missing_week_and_draft_are_not_found(dashboard):
    assert dashboard.request("GET", "/api/state?week=9")[0] == 404
    assert dashboard.post("/api/promote-week", {"week": 9})[0] == 404


def test_state_and_pages_keep_inventory_markup_inert(dashboard):
    status, headers, body = dashboard.request("GET", "/api/state?week=2")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert b"<img" not in body and b"\\u003cimg" in body
    state = json.loads(body)
    assert state["week"] == 2 and state["weeks"] == [1, 2] and state["inventory"]["source"] == "disk"
    assert state["grocery"]["week"] == 2 and any(r["id"] == "S4+" for r in state["readiness"]["recipes"])
    page = dashboard.request("GET", "/")[2].decode()
    assert "textContent" in page and "innerHTML" not in page and ":3000" not in page
    ws = loop.Workspace(dashboard.project, bridge.resolve_kitchen_config(
        inventory_path=str(dashboard.inventory), env={}), TODAY)
    loop.plan_next_week(ws, 3)
    for path in (loop.write_grocery(ws, loop.compute_pantry_grocery(ws, 2)),
                 dashboard.project / "private" / "week-03-preview.html"):
        assert XSS not in path.read_text(encoding="utf-8")


def test_state_reads_write_nothing(dashboard):
    before = dashboard.inventory.read_bytes()
    assert dashboard.request("GET", "/api/state")[0] == 200
    assert dashboard.inventory.read_bytes() == before and not (dashboard.project / "private").exists()


def test_promote_over_http_guards_existing_weeks(dashboard):
    assert dashboard.post("/api/plan-week", {"week": 3, "style": "varied"})[0] == 200
    assert dashboard.post("/api/promote-week", {"week": 3}) == (200, {"week": 3, "written": "data/week-03.json"})
    assert dashboard.post("/api/promote-week", {"week": 3})[0] == 409
    assert dashboard.post("/api/promote-week", {"week": 3, "force": "yes"})[0] == 409
    assert dashboard.post("/api/promote-week", {"week": 3, "force": True})[0] == 200


@pytest.mark.parametrize("body", [
    {"recipeSlug": "../x"}, {"recipeSlug": "S4+", "syncId": "has space"},
    {"recipeSlug": "S4+", "batches": "1"},
])
def test_bad_cook_requests_change_nothing(dashboard, body):
    before = dashboard.inventory.read_bytes()
    assert dashboard.post("/api/cook", body)[0] == 400
    assert dashboard.inventory.read_bytes() == before


def test_plan_data_errors_answer_instead_of_dropping_the_connection(dashboard):
    path = dashboard.project / "data" / "week-02.json"
    week = json.loads(path.read_text(encoding="utf-8"))
    week["days"][0]["snack"] = "S99"
    path.write_text(json.dumps(week), encoding="utf-8")
    recipes = dashboard.project / "data" / "recipes.json"
    data = json.loads(recipes.read_text(encoding="utf-8"))
    data["snacks"]["variants"][1]["code"] = "S1"
    recipes.write_text(json.dumps(data), encoding="utf-8")
    assert dashboard.request("GET", "/api/state")[0] == 500


@needs_node
def test_cook_undo_and_conflict_through_the_dashboard(dashboard):
    body = {"recipeSlug": "S4+", "syncId": "c0a8-1", "batches": 1}
    status, first = dashboard.post("/api/cook", body)
    assert status == 200 and set(first) == {"revision", "appliedCount", "undoId", "duplicate"}
    assert first["appliedCount"] == 1 and first["duplicate"] is False
    status, again = dashboard.post("/api/cook", body)
    assert status == 200 and again["duplicate"] is True and again["undoId"] == first["undoId"]
    entry = read_state(dashboard.inventory)["syncLog"][0]
    assert entry["recipeSlug"] == "S4+" and entry["source"] == "meal-plan-dashboard"
    assert stored(dashboard.inventory)["whey"]["quantity"] == 455
    assert dashboard.post("/api/cook", {"recipeSlug": "S4+"})[0] == 200
    status, conflict = dashboard.post("/api/undo", {"undoId": first["undoId"]})
    assert status == 409 and conflict["detail"]["error"] == "undo_conflict"
    status, undone = dashboard.post("/api/undo", {"undoId": first["undoId"], "force": True})
    assert status == 200 and undone["undone"] is True


@needs_node
def test_shopping_through_the_dashboard(dashboard):
    status, shopped = dashboard.post("/api/shop", {"week": 2, "refs": ["oats-dry"], "syncId": "trip-2"})
    assert status == 200 and shopped["appliedCount"] == 1 and len(shopped["createdIds"]) == 1
    status, again = dashboard.post("/api/shop", {"week": 2, "refs": ["oats-dry"], "syncId": "trip-2"})
    assert again["duplicate"] is True and again["createdIds"] == []


@needs_node
def test_dashboard_js_retains_sync_id_on_5xx_so_retry_deduplicates(dashboard):
    import re
    import subprocess
    script = re.search(r"<script>([\s\S]*?)</script>", kitchen_server.PAGE).group(1)
    runner = f"""
const vm = require("node:vm");
const sent = [];
let callCount = 0;
const elements = new Map();
const el = () => ({{ textContent: "", value: "", hidden: false, disabled: false, checked: false,
  replaceChildren() {{}}, setAttribute() {{}}, append() {{}}, dataset: {{}} }});
const ctx = vm.createContext({{
  crypto: {{ randomUUID: () => "uuid-" + (sent.length + 1) }},
  Option: function() {{ return {{}}; }},
  document: {{
    getElementById: (id) => (elements.has(id) || elements.set(id, el()), elements.get(id)),
    createElement: () => el(),
    querySelectorAll: () => [],
  }},
  fetch: async (path, init) => {{
    if (path.startsWith("/api/state")) return {{ ok: true, status: 200, json: async () => ({{ inventory: {{ source: "disk", revision: 1 }}, weeks: [2], week: 2, grocery: null, readiness: {{ recipes: [] }} }}) }};
    const body = JSON.parse(init.body);
    sent.push(body.syncId);
    callCount++;
    if (callCount === 1) return {{ ok: false, status: 500, statusText: "Error", json: async () => ({{ error: "timeout" }}) }};
    return {{ ok: true, status: 200, json: async () => ({{ duplicate: true, appliedCount: 0, undoId: "u1" }}) }};
  }},
}});
vm.runInContext({json.dumps(script)}, ctx);
(async () => {{
  await ctx.sync("/api/cook", "cook:S4+:false", {{ recipeSlug: "S4+" }});
  await ctx.sync("/api/cook", "cook:S4+:false", {{ recipeSlug: "S4+" }});
  console.log(JSON.stringify(sent));
}})();
"""
    result = subprocess.run(["node", "-e", runner], capture_output=True, text=True, check=True)
    sent_ids = json.loads(result.stdout)
    assert len(sent_ids) == 2 and sent_ids[0] == sent_ids[1]

    # Simulate commit-then-lost-reply: first cook commits, retry with retained syncId deduplicates.
    retained = sent_ids[0]
    s1, first = dashboard.post("/api/cook", {"recipeSlug": "S4+", "syncId": retained})
    s2, retry = dashboard.post("/api/cook", {"recipeSlug": "S4+", "syncId": retained})
    assert s1 == 200 and first["appliedCount"] == 1
    assert s2 == 200 and retry["duplicate"] is True
    assert stored(dashboard.inventory)["whey"]["quantity"] == 455

    # Permuting checked DOM order after a 500 reload still produces the same canonical shop syncId.
    shop_runner = f"""
const vm = require("node:vm");
const sent = [];
let checkedOrder = ["whey-isolate", "oats-dry"];
const elements = new Map();
const el = (id) => ({{ id, textContent: "", value: id === "week" ? "2" : "", hidden: false, disabled: false,
  checked: false, replaceChildren() {{}}, setAttribute() {{}}, append() {{}}, dataset: {{}} }});
const ctx = vm.createContext({{
  crypto: {{ randomUUID: () => "shop-uuid-" + (sent.length + 1) }},
  Option: function() {{ return {{}}; }},
  document: {{
    getElementById: (id) => (elements.has(id) || elements.set(id, el(id)), elements.get(id)),
    createElement: () => el(""),
    querySelectorAll: (sel) => sel === "#lists input:checked" ? checkedOrder.map(value => ({{ value }})) : [],
  }},
  fetch: async (path, init) => {{
    if (path.startsWith("/api/state")) return {{ ok: true, status: 200, json: async () => ({{ inventory: {{ source: "disk", revision: 1 }}, weeks: [2], week: 2, grocery: null, readiness: {{ recipes: [] }} }}) }};
    const body = JSON.parse(init.body);
    sent.push(body);
    if (sent.length === 1) return {{ ok: false, status: 500, statusText: "Error", json: async () => ({{ error: "timeout" }}) }};
    return {{ ok: true, status: 200, json: async () => ({{ duplicate: true, appliedCount: 0, undoId: "u2" }}) }};
  }},
}});
vm.runInContext({json.dumps(script)}, ctx);
(async () => {{
  await elements.get("shop").onclick();
  checkedOrder = ["oats-dry", "whey-isolate"];
  await elements.get("shop").onclick();
  console.log(JSON.stringify(sent));
}})();
"""
    shop_res = subprocess.run(["node", "-e", shop_runner], capture_output=True, text=True, check=True)
    shop_sent = json.loads(shop_res.stdout)
    assert len(shop_sent) == 2
    assert shop_sent[0]["syncId"] == shop_sent[1]["syncId"]
    assert shop_sent[0]["refs"] == shop_sent[1]["refs"] == ["oats-dry", "whey-isolate"]
