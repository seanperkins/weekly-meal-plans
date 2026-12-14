#!/usr/bin/env python3
"""Private kitchen dashboard on 127.0.0.1. The browser talks only to this server.

  python3 scripts/kitchen_server.py            # http://127.0.0.1:3001
"""

import argparse
import json
import sys
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import kitchen_loop as loop

bridge = loop.bridge

MAX_BODY = 1024 * 1024
SOURCE = "meal-plan-dashboard"

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kitchen dashboard</title>
<link rel="stylesheet" href="/assets/style.css">
<style>
nav button[aria-selected="true"] { font-weight: 700; text-decoration: underline; }
[hidden] { display: none; }
#banner, #toast { border: 1px solid; padding: 8px 12px; margin: 10px 0; }
li { margin-bottom: 6px; }
</style>
</head>
<body>
<div class="sheet">
<header><h1>Kitchen</h1><div class="sub" id="status">Loading…</div></header>
<div id="banner" role="alert" hidden></div>
<div id="toast" role="status" hidden></div>
<nav>
  <button type="button" data-tab="grocery" aria-selected="true">Grocery Check-Off</button>
  <button type="button" data-tab="cook" aria-selected="false">Recipe Readiness &amp; Cook</button>
  <button type="button" data-tab="plan" aria-selected="false">Next-Week Planner</button>
</nav>
<section id="grocery">
  <p><label>Week <select id="week"></select></label></p>
  <div id="lists"></div>
  <button type="button" id="shop">Restock checked items</button>
</section>
<section id="cook" hidden><ul id="recipes"></ul></section>
<section id="plan" hidden>
  <p><label>Week <input id="plan-week" type="number" min="1" max="999"></label>
     <label>Style <select id="style"><option>batch</option><option>varied</option></select></label></p>
  <button type="button" id="draft">Generate draft</button>
  <label><input type="checkbox" id="force"> Replace an existing week</label>
  <button type="button" id="promote">Publish draft</button>
  <ul id="days"></ul>
</section>
</div>
<script>
const $ = id => document.getElementById(id);
const syncIds = new Map();
const make = (tag, text) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
};
const show = (id, text, action) => {
  const box = $(id);
  box.textContent = text;
  if (action) box.append(" ", action);
  box.hidden = !text;
};
const button = (text, onclick) => {
  const node = make("button", text);
  node.type = "button";
  node.onclick = async () => {
    node.disabled = true;
    try { await onclick(); } finally { node.disabled = false; }
  };
  return node;
};

async function api(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || response.statusText);
    error.status = response.status;
    throw error;
  }
  return data;
}

function report(error) {
  show("banner", error.status === 409 ? "Conflict (409): " + error.message + ". Reloaded; try again." : error.message);
}

// One syncId per intended action, kept until the server answers, so a double click or retry applies once.
async function sync(path, key, body) {
  if (!syncIds.has(key)) syncIds.set(key, crypto.randomUUID());
  show("banner", "");
  try {
    const result = await api(path, { ...body, syncId: syncIds.get(key) });
    syncIds.delete(key);
    show("toast", result.duplicate ? "Already recorded." : "Inventory rows updated: " + result.appliedCount + ".",
      result.undoId && button("Undo", async () => {
        try {
          await api("/api/undo", { undoId: result.undoId });
          show("toast", "Undone.");
        } catch (error) { report(error); }
        await load();
      }));
  } catch (error) {
    if (error.status) syncIds.delete(key);
    report(error);
  }
  await load();
}

function render(state) {
  $("status").textContent = "Inventory " + state.inventory.source + " · revision " + state.inventory.revision;
  $("week").replaceChildren(...state.weeks.map(week => new Option("Week " + week, week, false, week === state.week)));
  if (!$("plan-week").value) $("plan-week").value = Math.max(0, ...state.weeks) + 1;
  const lists = [];
  for (const [status, title] of [["buy", "Buy"], ["check", "Check shelf / low stock"], ["have", "Already in kitchen"]]) {
    const list = make("ul");
    for (const row of state.grocery ? state.grocery[status] : []) {
      const item = make("li");
      const label = make("label");
      const box = make("input");
      box.type = "checkbox";
      box.value = row.ref;
      const stocked = row.items.map(i => i.name + " (" + i.quantity + " " + i.unit + ")").join(", ");
      label.append(box, " " + row.name + " — " + Math.round(row.needed_grams) + " g · " +
        row.reason.replaceAll("_", " ") + (stocked ? " · " + stocked : ""));
      item.append(label);
      list.append(item);
    }
    lists.push(make("h2", title), list);
  }
  $("lists").replaceChildren(...lists);
  $("recipes").replaceChildren(...state.readiness.recipes.map(recipe => {
    const item = make("li", recipe.name + " — score " + recipe.score +
      (recipe.missing.length ? " · missing " + recipe.missing.join(", ") : "") + " ");
    const staples = make("input");
    staples.type = "checkbox";
    const label = make("label");
    label.append(staples, " include staples ");
    item.append(label, button("Cooked it", () => sync("/api/cook", "cook:" + recipe.id + ":" + staples.checked,
      { recipeSlug: recipe.id, batches: 1, includeStaples: staples.checked })));
    return item;
  }));
}

async function load() {
  const week = $("week").value;
  try {
    render(await api("/api/state" + (week ? "?week=" + encodeURIComponent(week) : "")));
  } catch (error) { report(error); }
}

for (const tab of document.querySelectorAll("nav button")) {
  tab.onclick = () => {
    for (const other of document.querySelectorAll("nav button")) {
      other.setAttribute("aria-selected", String(other === tab));
      $(other.dataset.tab).hidden = other !== tab;
    }
  };
}
$("week").onchange = load;
$("shop").onclick = async () => {
  const refs = [...document.querySelectorAll("#lists input:checked")].map(box => box.value);
  if (!refs.length) return show("banner", "Check the items you bought first.");
  $("shop").disabled = true;
  const week = Number($("week").value);
  try { await sync("/api/shop", "shop:" + week + ":" + refs.join(","), { week, refs }); }
  finally { $("shop").disabled = false; }
};
$("draft").onclick = async () => {
  $("draft").disabled = true;
  show("banner", "");
  try {
    const draft = await api("/api/plan-week", { week: Number($("plan-week").value), style: $("style").value });
    $("days").replaceChildren(...draft.days.map(day =>
      make("li", day.day + ": " + [day.breakfast, day.lunch, day.snack, day.dinner].join(" · "))));
    show("toast", "Draft saved to private/.");
  } catch (error) { report(error); }
  $("draft").disabled = false;
};
$("promote").onclick = async () => {
  show("banner", "");
  try {
    const result = await api("/api/promote-week", { week: Number($("plan-week").value), force: $("force").checked });
    show("toast", "Published " + result.written + ". Build and commit when ready.");
    await load();
  } catch (error) {
    if (error.status !== 409) return report(error);
    show("banner", "That week already exists. Tick “Replace an existing week” to overwrite it.");
  }
};
load();
</script>
</body>
</html>
"""


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "KitchenDashboard"
    timeout = 30

    def log_message(self, format, *args):
        pass

    def _reply(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, data):
        body = json.dumps(data).replace("<", "\\u003c").encode("utf-8")
        self._reply(status, "application/json; charset=utf-8", body)

    def _check_host(self):
        port = self.server.server_address[1]
        allowed = (f"127.0.0.1:{port}", f"localhost:{port}")
        if self.headers.get("Host") not in allowed:
            raise RequestError(403, "Forbidden host")
        return allowed

    def _workspace(self):
        options = self.server.options
        return loop.Workspace(options["root"], options["config"], options["today"], options["overrides_path"])

    def _handle(self, route):
        try:
            route()
        except RequestError as exc:
            self.close_connection = True
            self._json(exc.status, {"error": str(exc)})
        except bridge.KitchenSyncError as exc:
            status = exc.status_code if type(exc.status_code) is int and 400 <= exc.status_code < 600 else 502
            self._json(status, {"error": str(exc), "detail": exc.body})
        except bridge.ForeignServiceError as exc:
            self._json(502, {"error": str(exc)})
        except bridge.InventoryCorruptError as exc:
            self._json(500, {"error": str(exc)})
        except FileNotFoundError as exc:
            self._json(404, {"error": str(exc)})
        except FileExistsError as exc:
            self._json(409, {"error": str(exc)})
        except loop.PlannerError as exc:
            self._json(422, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        # build.py reports bad plan data with SystemExit, which would otherwise end the request silently.
        except (Exception, SystemExit) as exc:
            print(f"dashboard error: {exc!r}", file=sys.stderr)
            self._json(500, {"error": "The dashboard could not complete that request"})

    def do_GET(self):
        self._handle(self._get)

    def do_POST(self):
        self._handle(self._post)

    def _get(self):
        self._check_host()
        url = urlsplit(self.path)
        if url.path == "/":
            self._reply(200, "text/html; charset=utf-8", PAGE.encode("utf-8"))
        elif url.path == "/assets/style.css":
            css = (self.server.options["root"] / "assets" / "style.css").read_bytes()
            self._reply(200, "text/css; charset=utf-8", css)
        elif url.path == "/api/health":
            self._json(200, {"ok": True, "service": "meal-plan-kitchen-dashboard"})
        elif url.path == "/api/state":
            self._state(parse_qs(url.query, keep_blank_values=True).get("week"))
        else:
            raise RequestError(404, "Not found")

    def _state(self, values):
        ws = self._workspace()
        weeks = ws.weeks()
        if values is None:
            week = weeks[-1] if weeks else None
        else:
            text = values[0]
            if len(values) != 1 or not (text.isascii() and text.isdigit() and len(text) <= 3 and int(text)):
                raise RequestError(400, "week must be an integer from 1 to 999")
            week = int(text)
        stock = loop.Stock(ws)
        self._json(200, {
            "week": week, "weeks": weeks,
            "grocery": None if week is None else loop.compute_pantry_grocery(ws, week, stock),
            "readiness": loop.compute_readiness(ws, stock),
            "inventory": stock.summary(),
        })

    def _body(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Content-Type must be application/json")
        length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not (length.isascii() and length.isdigit()):
            raise RequestError(411, "Content-Length is required")
        if int(length) > MAX_BODY:
            raise RequestError(413, "Request body is too large")
        try:
            data = json.loads(self.rfile.read(int(length)))
        except (ValueError, RecursionError):
            raise RequestError(400, "Invalid JSON body") from None
        if not isinstance(data, dict):
            raise RequestError(400, "Expected a JSON object")
        return data

    def _post(self):
        allowed = self._check_host()
        origin = self.headers.get("Origin")
        if origin is not None and origin not in [f"http://{host}" for host in allowed]:
            raise RequestError(403, "Forbidden origin")
        routes = {"/api/cook": self._cook, "/api/shop": self._shop, "/api/undo": self._undo,
                  "/api/plan-week": self._plan, "/api/promote-week": self._promote}
        route = routes.get(urlsplit(self.path).path)
        if route is None:
            raise RequestError(404, "Not found")
        data = self._body()
        self._json(200, route(data))

    def _cook(self, data):
        result = loop.cook(self._workspace(), data.get("recipeSlug"), data.get("batches", 1),
                           data.get("includeStaples") is True, sync_id=data.get("syncId"),
                           changes=data.get("changes"), source=SOURCE)
        return {key: result[key] for key in ("revision", "appliedCount", "undoId", "duplicate")}

    def _shop(self, data):
        result = loop.shop(self._workspace(), data.get("week"), data.get("refs"),
                           sync_id=data.get("syncId"), source=SOURCE)
        return {key: result[key] for key in ("revision", "appliedCount", "createdIds", "undoId", "duplicate")}

    def _undo(self, data):
        return loop.undo(self._workspace(), data.get("undoId"), data.get("force") is True)

    def _plan(self, data):
        return loop.plan_next_week(self._workspace(), data.get("week"), data.get("style", "batch"))

    def _promote(self, data):
        week = data.get("week")
        path = loop.promote_week_draft(self._workspace(), week, data.get("force") is True)
        return {"week": week, "written": f"data/{path.name}"}


def create_dashboard_server(port=3001, config=None, root=None, today=None, overrides_path=None):
    server = ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    server.options = {
        "root": loop.Path(root or loop.ROOT).resolve(),
        "config": config if config is not None else bridge.resolve_kitchen_config(),
        "today": today,
        "overrides_path": overrides_path,
    }
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private kitchen dashboard on 127.0.0.1.")
    parser.add_argument("--port", type=int, default=3001)
    parser.add_argument("--kitchen-dir")
    parser.add_argument("--inventory")
    parser.add_argument("--api-url")
    parser.add_argument("--today", type=date.fromisoformat)
    parser.add_argument("--overrides")
    args = parser.parse_args(argv)
    config = bridge.resolve_kitchen_config(args.kitchen_dir, args.inventory, args.api_url)
    server = create_dashboard_server(args.port, config, today=args.today, overrides_path=args.overrides)
    print(f"Kitchen dashboard at http://127.0.0.1:{server.server_address[1]}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
