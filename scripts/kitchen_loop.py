#!/usr/bin/env python3
"""Local, private kitchen loop: grocery split, recipe readiness, planning and stock sync.

  python3 scripts/kitchen_loop.py grocery --week 2
  python3 scripts/kitchen_loop.py readiness
  python3 scripts/kitchen_loop.py plan-week --week 3
  python3 scripts/kitchen_loop.py promote-week --week 3
  python3 scripts/kitchen_loop.py cook S4+ --dry-run
  python3 scripts/kitchen_loop.py shop --week 2 --all-buy --dry-run
  python3 scripts/kitchen_loop.py undo <undoId>

Everything derived from the inventory is written to the gitignored private/ folder.
Only promote-week writes a file the public site is built from.
"""

import argparse
import functools
import hashlib
import html
import importlib.util
import itertools
import json
import math
import os
import re
import sys
import uuid
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))

import kitchen_bridge as bridge  # noqa: E402

FINE_UNITS = {"g", "gram", "grams", "oz", "ounce", "ounces", "ml"}
LOCATION_PRIORITY = ("Fridge", "Pantry", "Cupboards", "Other", "Freezer")
SYNC_TOKEN = re.compile(r"[a-zA-Z0-9._:-]{1,128}")
STATUS_VALUE = {"have": 1.0, "check": 0.5, "buy": 0.0}
EXPIRING_DAYS = 7
EPSILON = 1e-9
DEFAULT_BANDS = {"min_protein": 165, "min_kcal": 1750, "max_kcal": 2250, "min_fiber": 38}
DEFAULT_SKELETON = (
    ("Mon", "Strength A", True), ("Tue", "Zone 2", False), ("Wed", "Rest / walk", False),
    ("Thu", "Strength B", True), ("Fri", "Zone 2", False), ("Sat", "Strength C", True),
    ("Sun", "Long walk", False),
)
MEALS = ("breakfast", "lunch", "snack", "dinner")
LOW_APPETITE = "low-appetite-shake"
SWAPS = (
    ("bulgur-cooked", "Bulgur → couscous, quinoa or farro"),
    ("trout-raw", "Trout → arctic char, or canned wild salmon"),
    ("salmon-atlantic-raw", "Salmon → arctic char or steelhead"),
    ("chicken-breast-raw", "Chicken breast → turkey breast, cod or halibut"),
    ("almonds", "Almonds → walnuts or pistachios"),
    ("whey-isolate", "Whey → soy or pea protein isolate"),
)


class PlannerError(RuntimeError):
    """No publishable week could be produced."""


@functools.lru_cache(maxsize=None)
def _load_build(path):
    name = "kitchen_build_" + hashlib.sha1(str(path).encode()).hexdigest()[:12]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check_week(week):
    if type(week) is not int or not 1 <= week <= 999:
        raise ValueError("week must be an integer from 1 to 999")
    return week


def check_sync_id(sync_id):
    if sync_id is not None and (not isinstance(sync_id, str) or not SYNC_TOKEN.fullmatch(sync_id)):
        raise ValueError("syncId must be 1-128 characters of letters, digits, . _ : -")
    return sync_id


def _without_comments(data):
    return {key: value for key, value in data.items() if not key.startswith("_")}


class Workspace:
    """One checkout of the meal plan plus the kitchen it reads from."""

    def __init__(self, root=None, config=None, today=None, overrides_path=None):
        self.root = Path(root or ROOT).resolve()
        build_path = self.root / "scripts" / "build.py"
        self.build = _load_build(build_path if build_path.is_file() else SCRIPTS / "build.py")
        self.config = config if config is not None else bridge.resolve_kitchen_config()
        self.today = today or date.today()
        self.data = self.root / "data"
        self.private = self.root / "private"
        self.ingredients = _without_comments(self._read("ingredients.json"))
        self.recipes = _without_comments(self._read("recipes.json"))
        self.snacks = self.build.snack_lookup(self.recipes)
        self.kitchen_map = bridge.load_kitchen_map(self.data / "kitchen-map.json")
        self.overrides = bridge.load_overrides(
            overrides_path or self.private / "kitchen-overrides.json")

    def _read(self, name):
        return json.loads((self.data / name).read_text(encoding="utf-8"))

    def week_path(self, week):
        return self.data / f"week-{check_week(week):02d}.json"

    def load_week(self, week):
        path = self.week_path(week)
        if not path.is_file():
            raise FileNotFoundError(f"No data/{path.name} in this meal plan")
        return json.loads(path.read_text(encoding="utf-8"))

    def weeks(self):
        numbers = (re.fullmatch(r"week-([0-9]+)\.json", path.name) for path in self.data.glob("week-*.json"))
        return sorted(int(match[1]) for match in numbers if match)

    def write_private(self, name, text):
        self.private.mkdir(mode=0o700, exist_ok=True)
        _replace_file(self.private / name, text)
        return self.private / name

    def skeleton(self):
        for week in reversed(self.weeks()):
            days = self.load_week(week).get("days", [])
            if len(days) == 7:
                return [(day["day"], day.get("training", ""), bool(day.get("strength"))) for day in days]
        return list(DEFAULT_SKELETON)


def _replace_file(path, text):
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _json_text(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _item_view(item):
    keys = ("id", "name", "brand", "quantity", "unit", "location", "expiry", "confidence")
    return {key: item[key] for key in keys}


def _grams_per_pool_unit(spec):
    return spec["grams_per_pool_unit"] if spec.get("pool_unit") else 1.0


def _is_staple(spec):
    return spec is not None and spec["consumable_mode"] == "staple"


class Stock:
    """Inventory snapshot with expired rows set aside."""

    def __init__(self, workspace, inventory=None):
        self.ws = workspace
        self.inventory = bridge.load_inventory(workspace.config) if inventory is None else inventory
        self.usable, self.expired, self.restockable, self.expiry_warnings = [], [], [], []
        self.days_left = {}
        self._matches = {}
        for item in self.inventory["items"]:
            expiry, malformed = bridge.parse_expiry_date(item["expiry"])
            in_stock = item["status"] == "in" and item["quantity"] > 0
            expired = expiry is not None and expiry < workspace.today
            if malformed and in_stock:
                self.expiry_warnings.append(_item_view(item))
            if expiry is not None:
                self.days_left[item["id"]] = (expiry - workspace.today).days
            if not expired:
                self.restockable.append(item)
            if in_stock:
                (self.expired if expired else self.usable).append(item)

    def match(self, ref, items):
        spec = self.ws.kitchen_map.get(ref)
        return [] if spec is None else bridge.match_ref_items(ref, spec, items, self.ws.overrides)

    def matches(self, ref):
        if ref not in self._matches:
            self._matches[ref] = (self.match(ref, self.usable), self.match(ref, self.expired))
        return self._matches[ref]

    def summary(self):
        data = {"source": self.inventory["source"], "revision": self.inventory["revision"]}
        if self.inventory.get("message"):
            data["message"] = self.inventory["message"]
        return data


def _components(requests):
    groups = []
    for ref, (_, caps) in requests.items():
        refs, items = [ref], set(caps)
        for group in [group for group in groups if group[1] & items]:
            refs += group[0]
            items |= group[1]
            groups.remove(group)
        groups.append((refs, items))
    return [refs for refs, _ in groups]


def _allocate(requests):
    """Split pooled stock between refs. `requests` is ref -> (need, {item_id: capacity}).

    Returns (covered units per ref, refs competing for stock that cannot cover them all).
    """
    covered, short = {}, set()
    for refs in _components(requests):
        holders = {}
        for ref in refs:
            for item_id in requests[ref][1]:
                holders.setdefault(item_id, []).append(ref)
        if len(refs) == 1:
            covered[refs[0]] = sum(requests[refs[0]][1].values())
            continue

        exclusive = {ref: sum(cap for item_id, cap in requests[ref][1].items() if len(holders[item_id]) == 1)
                     for ref in refs}
        unmet = {ref: max(requests[ref][0] - exclusive[ref], 0) for ref in refs}
        share = dict(exclusive)
        for item_id, owners in holders.items():
            if len(owners) == 1:
                continue
            weights = {ref: unmet[ref] for ref in owners}
            if not sum(weights.values()):
                weights = {ref: requests[ref][0] for ref in owners}
            total = sum(weights.values())
            for ref in owners:
                share[ref] += requests[ref][1][item_id] * weights[ref] / total

        if all(share[ref] >= requests[ref][0] - EPSILON for ref in refs):
            covered.update(share)
            continue

        short.update(ref for ref in refs if exclusive[ref] < requests[ref][0])
        free = dict.fromkeys(holders, 1.0)
        for ref in sorted(refs, key=lambda ref: (-requests[ref][0], ref)):
            want, caps = requests[ref][0], requests[ref][1]
            covered[ref] = 0.0
            for item_id in sorted(caps, key=lambda item_id: (len(holders[item_id]), item_id)):
                take = min(want - covered[ref], caps[item_id] * free[item_id])
                if take > EPSILON:
                    covered[ref] += take
                    free[item_id] -= take / caps[item_id]
        covered.update({ref: exclusive[ref] for ref in refs if ref not in short})
    return covered, short


def split_demand(stock, demand):
    """Classify grams needed per ref into buy / check / have."""
    rows, total_requests, confirmed_requests = {}, {}, {}
    for ref, grams in demand.items():
        spec = stock.ws.kitchen_map.get(ref)
        matches = stock.matches(ref)[0]
        row = {"ref": ref, "name": stock.ws.ingredients[ref]["name"], "needed_grams": round(grams, 1),
               "items": [_item_view(item) for item in matches]}
        rows[ref] = row
        if not matches:
            row.update(status="buy", reason="missing", shortfall_grams=round(grams, 1))
            continue
        if _is_staple(spec):
            row.update(status="check", reason="staple_on_hand")
            continue
        caps = {item["id"]: bridge.estimate_item_pool_units(item, spec) for item in matches}
        if None in caps.values():
            row.update(status="check", reason="unknown_unit")
            continue
        need = grams / _grams_per_pool_unit(spec)
        total_requests[ref] = (need, caps)
        confirmed_requests[ref] = (need, {
            item["id"]: caps[item["id"]] for item in matches
            if item["confidence"] == "confirmed" and not item.get("lowStock")})

    total, shared = _allocate(total_requests)
    confirmed, _ = _allocate({ref: request for ref, request in confirmed_requests.items() if request[1]})

    for ref, (need, _) in total_requests.items():
        row, spec = rows[ref], stock.ws.kitchen_map[ref]
        matches = stock.matches(ref)[0]
        if ref in shared:
            row["sharedStock"] = True
        if total[ref] < need * 0.85 - EPSILON:
            row.update(status="buy", reason="insufficient_stock", estimated=True,
                       shortfall_grams=round((need - total[ref]) * _grams_per_pool_unit(spec), 1))
            if any(bridge.normalize(item["unit"]) not in bridge.UNIVERSAL_UNITS for item in matches):
                row["note"] = "Based on default container sizes; the real container may hold more or less."
        elif ref not in shared and confirmed.get(ref, 0) >= need * 1.15 - EPSILON:
            row.update(status="have", reason="confirmed_stock")
        else:
            confidences = {item["confidence"] for item in matches}
            if ref in shared:
                reason = "shared_stock"
            elif total[ref] < need * 1.15 - EPSILON:
                reason = "tight_margin"
            elif any(item.get("lowStock") for item in matches):
                reason = "low_stock"
            elif confidences & {"likely", "unknown"}:
                reason = "uncertain_label"
            else:
                reason = "unconfirmed_photo"
            row.update(status="check", reason=reason)
    return rows


def _expired_matches(stock, refs):
    found = {}
    for ref in refs:
        for item in stock.matches(ref)[1]:
            found.setdefault(item["id"], dict(_item_view(item), refs=[]))["refs"].append(ref)
    return list(found.values())


def _week_demand(ws, week_data):
    return ws.build.week_ingredients(week_data, ws.recipes, include_pantry=True)[0]


def compute_pantry_grocery(ws, week, stock=None):
    week_data = ws.load_week(week)
    stock = stock or Stock(ws)
    demand = _week_demand(ws, week_data)
    rows = split_demand(stock, demand)
    result = {"week": week, "today": ws.today.isoformat(), "inventory": stock.summary(),
              "buy": [], "check": [], "have": [],
              "expired_warnings": _expired_matches(stock, demand),
              "expiry_warnings": stock.expiry_warnings}
    for row in rows.values():
        result[row["status"]].append(row)
    return result


GROCERY_SECTIONS = (("buy", "Buy"), ("check", "Check shelf / low stock"), ("have", "Already in kitchen"))


def _grocery_sections(result):
    escape = html.escape
    sections = []
    for status, title in GROCERY_SECTIONS:
        lines = []
        for row in result[status]:
            stocked = ", ".join(
                escape(f'{item["name"]} ({item["quantity"]} {item["unit"]}, {item["location"]})')
                for item in row["items"])
            detail = f'{row["needed_grams"]:,.0f} g needed · {row["reason"].replace("_", " ")}'
            if "shortfall_grams" in row:
                detail += f' · short {row["shortfall_grams"]:,.0f} g'
            lines.append(f'<li><strong>{escape(row["name"])}</strong> — {escape(detail)}'
                         + (f'<br>{stocked}' if stocked else "")
                         + (f'<br><em>{escape(row["note"])}</em>' if row.get("note") else "")
                         + "</li>")
        sections.append(f'<div class="sec"><h2>{escape(title)}</h2><ul>{"".join(lines)}</ul></div>')
    warnings = [f'{item["name"]}: expired {item["expiry"]}' for item in result["expired_warnings"]]
    warnings += [f'{item["name"]}: unreadable expiry {item["expiry"]!r}' for item in result["expiry_warnings"]]
    if warnings:
        items = "".join(f"<li>{escape(text)}</li>" for text in warnings)
        sections.append(f'<div class="sec"><h2>Warnings</h2><ul>{items}</ul></div>')
    return "".join(sections)


def write_grocery(ws, result):
    week = result["week"]
    body = (f'<header><h1>Week {week} — Kitchen Grocery Check</h1>'
            f'<div class="sub">Private · {html.escape(result["today"])}</div></header>'
            + _grocery_sections(result))
    ws.write_private(f"week-{week:02d}-grocery.json", _json_text(result))
    return ws.write_private(f"week-{week:02d}-grocery.html",
                            ws.build.page(f"Week {week} kitchen grocery", body, depth=1))


def _demand_from_qty(qty, batches=1):
    demand = {}
    for line in qty or []:
        demand[line["ref"]] = demand.get(line["ref"], 0.0) + line["g"] * batches
    return demand


def _dishes(ws):
    for slug, recipe in ws.recipes.items():
        if not recipe.get("isVariantSet"):
            yield slug, slug, "recipe", recipe, recipe.get("qty")
    for code, (slug, variant) in ws.snacks.items():
        yield code, slug, "snack", variant, variant.get("qty")


def compute_readiness(ws, stock=None):
    stock = stock or Stock(ws)
    entries = []
    for dish_id, slug, kind, dish, qty in _dishes(ws):
        rows = split_demand(stock, _demand_from_qty(qty))
        core, staple, expiring = [], [], {}
        for ref, row in rows.items():
            (staple if _is_staple(ws.kitchen_map.get(ref)) else core).append(row)
            for item in stock.matches(ref)[0]:
                days = stock.days_left.get(item["id"])
                if days is not None and 0 <= days <= EXPIRING_DAYS:
                    expiring[item["id"]] = _item_view(item)

        def ratio(group):
            return sum(STATUS_VALUE[row["status"]] for row in group) / len(group) if group else 1.0

        missing_core = [row["ref"] for row in core if row["status"] == "buy"]
        score = round(ratio(core) * 70 + ratio(staple) * 15
                      + min(len(expiring), 3) * 10 - len(missing_core) * 3, 2)
        entries.append({
            "id": dish_id, "slug": slug, "kind": kind, "code": dish["code"], "name": dish["name"],
            "score": score,
            "have": [ref for ref, row in rows.items() if row["status"] == "have"],
            "check": [ref for ref, row in rows.items() if row["status"] == "check"],
            "missing": [ref for ref, row in rows.items() if row["status"] == "buy"],
            "missing_core": missing_core,
            "expiring_soon": list(expiring.values()),
            "expired_warnings": _expired_matches(stock, rows),
        })
    entries.sort(key=lambda entry: (-entry["score"], entry["id"]))
    return {"today": ws.today.isoformat(), "inventory": stock.summary(), "recipes": entries}


def write_readiness(ws, result):
    lines = []
    for entry in result["recipes"]:
        notes = []
        if entry["missing"]:
            notes.append("missing " + ", ".join(entry["missing"]))
        if entry["expiring_soon"]:
            notes.append("use soon: " + ", ".join(item["name"] for item in entry["expiring_soon"]))
        if entry["expired_warnings"]:
            notes.append("expired: " + ", ".join(item["name"] for item in entry["expired_warnings"]))
        lines.append(f'<li><strong>{html.escape(entry["name"])}</strong> — score {entry["score"]}'
                     + (f'<br>{html.escape(" · ".join(notes))}' if notes else "") + "</li>")
    body = ('<header><h1>Recipe readiness</h1>'
            f'<div class="sub">Private · {html.escape(result["today"])}</div></header>'
            f'<div class="sec"><ul>{"".join(lines)}</ul></div>')
    ws.write_private("readiness.json", _json_text(result))
    return ws.write_private("readiness.html", ws.build.page("Recipe readiness", body, depth=1))


def _role(ws, category, letter):
    return [slug for slug, recipe in ws.recipes.items()
            if not recipe.get("isVariantSet") and (
                recipe["category"] == category
                or any(part.strip().startswith(letter) for part in recipe["code"].split("/")))]


def _day_breaches(ws, bands):
    macros = {slug: ws.build.macros_for_recipe(recipe, ws.ingredients)
              for slug, recipe in ws.recipes.items() if not recipe.get("isVariantSet")}
    snacks = {code: ws.build.macros_from_qty(variant["qty"], ws.ingredients)
              for code, (_, variant) in ws.snacks.items()}
    limits = [(key, limit, direction) for key, (limit, direction) in ws.build.CONFIG["limits"].items()]

    @functools.lru_cache(maxsize=None)
    def breaches(breakfast, lunch, dinner, snack):
        total = ws.build.zero()
        for part in (macros[breakfast], macros[lunch], snacks[snack], macros[dinner]):
            ws.build.add(total, part)
        found = [f"{key} {total[key]:.1f} (limit {direction} {limit})" for key, limit, direction in limits
                 if (total[key] < limit if direction == "min" else total[key] >= limit)]
        if total["protein"] < bands["min_protein"]:
            found.append(f'protein {total["protein"]:.1f} < {bands["min_protein"]}')
        if total["kcal"] < bands["min_kcal"]:
            found.append(f'kcal {total["kcal"]:.0f} < {bands["min_kcal"]}')
        if total["kcal"] > bands["max_kcal"]:
            found.append(f'kcal {total["kcal"]:.0f} > {bands["max_kcal"]}')
        if total["fiber"] < bands["min_fiber"]:
            found.append(f'fiber {total["fiber"]:.1f} < {bands["min_fiber"]}')
        return tuple(found)

    return breaches


def _batch_schedules(breakfasts, lunches, dinners, snacks):
    pairs = list(itertools.permutations(dinners, 2))
    for breakfast in breakfasts:
        for la, lb in itertools.permutations(lunches, 2):
            for da, db in pairs:
                for friday in (lb, db):
                    for snack in snacks:
                        yield tuple(
                            (breakfast, lunch, dinner, snack) for lunch, dinner in zip(
                                (la, lb, lb, la, lb, la, la), (da, da, db, da, friday, da, db)))


def _varied_schedules(ws, scores, breakfasts, lunches, dinners, snacks):
    def canonical(slugs):
        return sorted(slugs, key=lambda slug: (-ws.recipes[slug].get("servings", 1), -scores[slug], slug))

    for breakfast in breakfasts:
        for lunch_set in itertools.combinations(lunches, 2):
            a, b = canonical(lunch_set)
            for dinner_set in itertools.combinations(dinners, 3):
                x, y, z = canonical(dinner_set)
                for snack in snacks:
                    yield tuple(
                        (breakfast, lunch, dinner, snack) for lunch, dinner in zip(
                            (a, b, b, a, b, a, a), (x, y, z, x, y, x, z)))


def _search(ws, style, bands, stock, readiness):
    scores = {entry["id"]: entry["score"] for entry in readiness["recipes"]}
    expiring = {entry["id"]: {item["id"] for item in entry["expiring_soon"]} for entry in readiness["recipes"]}
    breaches = _day_breaches(ws, bands)
    lunches, dinners, snacks = _role(ws, "Lunch", "L"), _role(ws, "Dinner", "D"), list(ws.snacks)
    all_breakfasts = _role(ws, "Breakfast", "B")
    preferred = [slug for slug in all_breakfasts if slug != LOW_APPETITE]

    closest = None
    for breakfasts in (preferred, all_breakfasts):
        if style == "batch":
            def schedules(breakfasts=breakfasts):
                return _batch_schedules(breakfasts, lunches, dinners, snacks)
        else:
            def top(pool, count, slot):
                def valid_days(candidate):
                    choices = [breakfasts, lunches, dinners, snacks]
                    choices[slot] = [candidate]
                    return sum(not breaches(*day) for day in itertools.product(*choices))
                return sorted(pool, key=lambda dish: (-scores[dish], -valid_days(dish), dish))[:count]

            pools = (top(breakfasts, 4, 0), top(lunches, 4, 1), top(dinners, 6, 2), top(snacks, 3, 3))

            def schedules(pools=pools):
                return _varied_schedules(ws, scores, *pools)

        checks, valid = 0, []
        for slots in schedules():
            checks += 1
            if any(breaches(*day) for day in slots):
                continue
            used = {dish for day in slots for dish in day}
            bound = sum(scores[dish] for dish in used) + 15 * len(set().union(*(expiring[dish] for dish in used)))
            valid.append((-bound, slots))

        if valid:
            best = None
            for negative_bound, slots in sorted(valid):
                if best and -negative_bound < best[0]:
                    break
                week = {"days": [dict(zip(("breakfast", "lunch", "dinner", "snack"), day)) for day in slots]}
                rows = split_demand(stock, _week_demand(ws, week))
                buy = [ref for ref, row in rows.items() if row["status"] == "buy"]
                score = -negative_bound - 4 * len(buy)
                if best is None or (-score, slots) < (-best[0], best[1]):
                    best = (score, slots, buy)
            return best, {"checks": checks, "valid": len(valid)}

        for slots in schedules():
            found = [(index, text) for index, day in enumerate(slots) for text in breaches(*day)]
            if closest is None or (len(found), slots) < (len(closest[0]), closest[1]):
                closest = (found, slots)

    message = "No valid schedule found within the candidate search space"
    if closest is None:
        raise PlannerError(f"{message}: not enough recipes to fill a week")
    found, slots = closest
    names = [day[0] for day in ws.skeleton()]
    raise PlannerError(
        f"{message}: closest candidate uses {', '.join(sorted({dish for day in slots for dish in day}))}; "
        + "; ".join(f"{names[index]} {text}" for index, text in found))


def _public_week(ws, week, meals):
    """Build a publishable week from meal slugs and snack codes alone."""
    days = [{"day": day, "training": training, "strength": strength, **{kind: meal[kind] for kind in MEALS}}
            for (day, training, strength), meal in zip(ws.skeleton(), meals)]
    computed = [ws.build.compute_day(dict(day), ws.recipes, ws.ingredients) for day in days]

    def spread(key, unit=""):
        values = [day[key] for day in computed]
        return f"{min(values):,.0f}–{max(values):,.0f}{unit}"

    targets = [{"value": spread("kcal"), "label": "calories"},
               {"value": spread("protein", " g"), "label": "protein"},
               {"value": spread("fiber", " g"), "label": "fiber"}]
    labels = {"satfat": ("sat fat", "g"), "sodium": ("sodium", "mg")}
    for key, (limit, direction) in ws.build.CONFIG["limits"].items():
        label, unit = labels.get(key, (key, ""))
        symbol = "&lt;" if direction == "max" else "≥"
        targets.append({"value": f"{symbol}{limit:,} {unit}".strip(), "label": label})

    cooked = {}
    for day in days:
        for kind in ("breakfast", "lunch", "dinner"):
            cooked[day[kind]] = cooked.get(day[kind], 0) + 1
    used = ws.build.week_ingredients({"week": week, "days": days}, ws.recipes, include_pantry=True)[0]
    dinners = list(dict.fromkeys(ws.recipes[day["dinner"]]["name"] for day in days))
    snacks = list(dict.fromkeys(f'{day["snack"]} {ws.snacks[day["snack"]][1]["name"]}' for day in days))
    return {
        "week": week,
        "subtitle": " · ".join(dinners[:3]),
        "sheetNote": "Protein first · macros are computed from ingredient weights",
        "groceryNote": "Rinse every can of beans. The sodium figures assume drained-and-rinsed values.",
        "targets": targets,
        "days": days,
        "panels": [
            {"title": "Cook this week",
             "items": [f'{ws.recipes[slug]["name"]} × {count}' for slug, count in cooked.items()]},
            {"title": "Prep", "items": ["Cook the grains and legumes once for the week.",
                                        "Portion batch recipes into containers the day they are cooked."]},
            {"title": "Snacks", "items": snacks},
        ],
        "swaps": [text for ref, text in SWAPS if ref in used],
    }


def _preview_html(ws, draft, stock):
    escape = html.escape
    rows = []
    for day in draft["days"]:
        computed = ws.build.compute_day(dict(day), ws.recipes, ws.ingredients)
        cells = [f'<td class="day">{escape(day["day"])}<span class="train">{escape(day["training"])}</span></td>']
        for kind in MEALS:
            if kind == "snack":
                slug, variant = ws.snacks[day["snack"]]
                label = f'{variant["code"]} {variant["name"]}'
            else:
                slug, label = day[kind], ws.recipes[day[kind]]["name"]
            cells.append(f'<td><a href="../recipes/{escape(slug)}.html">{escape(label)}</a></td>')
        cells.append(f'<td class="macros"><b>{computed["protein"]:.0f} g</b><br>{computed["kcal"]:,} kcal'
                     f'<br>{computed["fiber"]:.0f} fib · {computed["satfat"]:.1f} sat · {computed["sodium"]:,} Na</td>')
        rows.append(f'<tr{" class=" + chr(34) + "strength" + chr(34) if day["strength"] else ""}>{"".join(cells)}</tr>')

    demand = _week_demand(ws, draft)
    grocery = {"buy": [], "check": [], "have": [], "expired_warnings": _expired_matches(stock, demand),
               "expiry_warnings": stock.expiry_warnings}
    for row in split_demand(stock, demand).values():
        grocery[row["status"]].append(row)

    body = (f'<header><h1>Week {draft["week"]} draft</h1><div class="sub">Private preview</div></header>'
            '<div class="tablewrap"><table><thead><tr><th>Day</th><th>Breakfast</th><th>Lunch</th>'
            '<th>Snack</th><th>Dinner</th><th class="macros">Protein</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>' + _grocery_sections(grocery))
    return ws.build.page(f'Week {draft["week"]} draft', body, depth=1)


def plan_next_week(ws, week, style="batch", bands=None, stock=None):
    """Search for a limit-passing week and write its private draft and preview."""
    check_week(week)
    if style not in ("batch", "varied"):
        raise ValueError("style must be batch or varied")
    bands = {**DEFAULT_BANDS, **(bands or {})}
    stock = stock or Stock(ws)
    readiness = compute_readiness(ws, stock)
    (score, slots, buy), stats = _search(ws, style, bands, stock, readiness)
    meals = [dict(zip(("breakfast", "lunch", "dinner", "snack"), day)) for day in slots]
    draft = _public_week(ws, week, meals)
    breaches = ws.build.validate_week_limits(draft, ws.recipes, ws.ingredients)
    if breaches:
        raise PlannerError(f"Planned week breaches configured limits: {breaches}")
    draft["_kitchen_meta"] = {"style": style, "bands": bands, "today": ws.today.isoformat(),
                              "inventory": stock.summary(), "score": round(score, 2), "buy": buy, **stats}
    ws.write_private(f"week-{week:02d}-draft.json", _json_text(draft))
    ws.write_private(f"week-{week:02d}-preview.html", _preview_html(ws, draft, stock))
    return draft


def promote_week_draft(ws, week, force=False):
    """Publish a draft, carrying over nothing but its week number, meal slugs and snack codes."""
    check_week(week)
    path = ws.private / f"week-{week:02d}-draft.json"
    if not path.is_file():
        raise FileNotFoundError(f"No draft for week {week}; run plan-week first")
    draft = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(draft, dict) or type(draft.get("week")) is not int or draft["week"] != week:
        raise ValueError(f"The draft is not for week {week}")
    days = draft.get("days")
    if not isinstance(days, list) or len(days) != 7 or not all(isinstance(day, dict) for day in days):
        raise ValueError("The draft must contain seven days")
    for number, day in enumerate(days, 1):
        for kind in MEALS:
            value = day.get(kind)
            if kind == "snack":
                known = isinstance(value, str) and value in ws.snacks
            else:
                known = (isinstance(value, str) and value in ws.recipes
                         and not ws.recipes[value].get("isVariantSet"))
            if not known:
                raise ValueError(f"Draft day {number} has an unknown {kind}")

    public = _public_week(ws, week, days)
    breaches = ws.build.validate_week_limits(public, ws.recipes, ws.ingredients)
    if breaches:
        raise PlannerError(f"Draft breaches configured limits: {breaches}")
    target = ws.week_path(week)
    if force:
        _replace_file(target, _json_text(public))
    else:
        try:
            with target.open("x", encoding="utf-8") as handle:
                handle.write(_json_text(public))
        except FileExistsError:
            raise FileExistsError(f"data/{target.name} already exists; pass --force to replace it") from None
    return target


def _require_inventory(stock):
    if stock.inventory["source"] == "unavailable":
        raise bridge.KitchenSyncError(503, stock.inventory["message"])


def _draw_order(stock, item):
    expiry = bridge.parse_expiry_date(item["expiry"])[0]
    return (expiry.isoformat() if expiry else "9999-99-99", not item.get("lowStock", False),
            LOCATION_PRIORITY.index(item["location"]), item["id"])


def _consume_change(item, needed):
    """Turn an amount in the item's own unit into one stock change."""
    if needed is None:
        return {"itemId": item["id"], "action": "mark_low"}
    if bridge.normalize(item["unit"]) not in FINE_UNITS and needed < 0.5:
        if not item.get("lowStock"):
            return {"itemId": item["id"], "action": "mark_low"}
        return {"itemId": item["id"], "action": "decrement", "amount": 1}
    return {"itemId": item["id"], "action": "decrement", "amount": min(9999, max(1, round(needed)))}


def _plan_consume(stock, qty, batches, include_staples):
    needed, used, items = {}, {}, {}
    report = {"shortfalls": {}, "skipped_staples": [], "unmatched": []}
    for ref, grams in _demand_from_qty(qty, batches).items():
        spec = stock.ws.kitchen_map.get(ref)
        if _is_staple(spec) and not include_staples:
            report["skipped_staples"].append(ref)
            continue
        matches = sorted(stock.matches(ref)[0], key=lambda item: _draw_order(stock, item))
        if not matches:
            report["unmatched"].append(ref)
            continue
        if _is_staple(spec):
            matches = matches[:1]
        remaining = grams / _grams_per_pool_unit(spec)
        for item in matches:
            per_unit = bridge.item_pool_units_per_unit(item, spec)
            if per_unit is None:
                items[item["id"]] = item
                needed.setdefault(item["id"], None)
                remaining = 0
                break
            capacity = per_unit * item["quantity"]
            take = min(remaining, capacity * (1 - used.get(item["id"], 0)))
            if take <= EPSILON:
                continue
            items[item["id"]] = item
            used[item["id"]] = used.get(item["id"], 0) + take / capacity
            needed[item["id"]] = (needed.get(item["id"]) or 0) + take / per_unit
            remaining -= take
            if remaining <= EPSILON:
                break
        if remaining > EPSILON:
            report["shortfalls"][ref] = round(remaining * _grams_per_pool_unit(spec), 1)
    changes = [_consume_change(items[item_id], amount) for item_id, amount in needed.items()]
    return changes, report


def _checked_changes(changes):
    if not isinstance(changes, list) or not all(
            isinstance(change, dict) and isinstance(change.get("itemId"), str)
            and change.get("action") in ("decrement", "mark_low") for change in changes):
        raise ValueError("changes must list itemId with a decrement or mark_low action")
    return [{key: change[key] for key in ("itemId", "action", "amount") if key in change} for change in changes]


def _send(ws, stock, action, changes, sync_id, extra):
    """Sync one batch. A caller-supplied syncId is always sent so a retry reports the original result."""
    if not changes and sync_id is None:
        return {"revision": stock.inventory["revision"], "appliedCount": 0, "undoId": None, "duplicate": False,
                "createdIds": []}
    response = bridge.sync_inventory(ws.config, action, {
        "syncId": sync_id or uuid.uuid4().hex, "changes": changes, **extra})
    duplicate = bool(response.get("duplicate"))
    created = []
    if not duplicate:
        known = {item["id"] for item in stock.inventory["items"]}
        created = [item["id"] for item in response.get("items", []) if item["id"] not in known]
    return {"revision": response["revision"], "appliedCount": 0 if duplicate else len(changes),
            "undoId": response.get("undoId"), "duplicate": duplicate, "createdIds": created}


def cook(ws, recipe, batches=1, include_staples=False, dry_run=False, sync_id=None, changes=None,
         source="meal-plan-cli"):
    """Draw one cooked recipe or snack out of stock."""
    check_sync_id(sync_id)
    if type(batches) is not int or not 1 <= batches <= 100:
        raise ValueError("batches must be an integer from 1 to 100")
    if isinstance(recipe, str) and recipe in ws.snacks:
        qty = ws.snacks[recipe][1]["qty"]
    elif isinstance(recipe, str) and recipe in ws.recipes and not ws.recipes[recipe].get("isVariantSet"):
        qty = ws.recipes[recipe]["qty"]
    else:
        raise ValueError(f"Unknown recipe slug or snack code: {recipe!r}")
    stock = Stock(ws)
    _require_inventory(stock)
    planned, report = _plan_consume(stock, qty, batches, include_staples)
    if changes is not None:
        planned = _checked_changes(changes)
    result = {"recipe": recipe, "changes": planned, "dry_run": dry_run, **report}
    if not dry_run:
        sent = _send(ws, stock, "consume", planned, sync_id, {"source": source, "recipeSlug": recipe})
        del sent["createdIds"]
        result.update(sent)
    return result


def _plan_restock(stock, rows, refs):
    wanted, unmapped = {}, []
    for ref in refs:
        spec = stock.ws.kitchen_map.get(ref)
        if spec is None:
            unmapped.append(ref)
            continue
        matches = sorted(stock.match(ref, stock.restockable),
                         key=lambda item: (item["location"] != spec["default_location"], item["id"]))
        if matches:
            item = matches[0]
            key = item["id"]
        else:
            item = {"name": spec["aliases"][0].capitalize(), "brand": "", "category": spec["default_category"],
                    "location": spec["default_location"], "unit": spec["default_unit"]}
            key = (item["name"], item["location"], item["unit"])
        entry = wanted.setdefault(key, {"item": item, "existing": bool(matches), "units": 0.0, "refs": []})
        entry["refs"].append(ref)
        per_unit = bridge.item_pool_units_per_unit(item, spec)
        if per_unit is not None:
            grams = rows[ref].get("shortfall_grams", 0)
            entry["units"] += grams / _grams_per_pool_unit(spec) / per_unit

    changes, lines = [], []
    for entry in wanted.values():
        item = entry["item"]
        amount = min(9999, max(1, math.ceil(entry["units"] - 1e-6)))
        changes.append({"itemId": item["id"], "amount": amount} if entry["existing"]
                       else {"item": item, "amount": amount})
        lines.append({"refs": entry["refs"], "name": item["name"], "amount": amount, "unit": item["unit"],
                      "new": not entry["existing"]})
    return changes, {"lines": lines, "unmapped": unmapped}


def shop(ws, week, refs=None, dry_run=False, sync_id=None, source="meal-plan-cli"):
    """Restock what a grocery trip for this week bought: the given refs, or everything in Buy."""
    check_week(week)
    check_sync_id(sync_id)
    stock = Stock(ws)
    _require_inventory(stock)
    grocery = compute_pantry_grocery(ws, week, stock)
    rows = {row["ref"]: row for status, _ in GROCERY_SECTIONS for row in grocery[status]}
    if refs is None:
        refs = [row["ref"] for row in grocery["buy"]]
    elif not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in rows for ref in refs):
        raise ValueError(f"refs must be ingredient refs used in week {week}")
    changes, report = _plan_restock(stock, rows, list(dict.fromkeys(refs)))
    result = {"week": week, "changes": changes, "dry_run": dry_run, **report}
    if not dry_run:
        result.update(_send(ws, stock, "restock", changes, sync_id, {"source": source, "week": week}))
    return result


def undo(ws, undo_id, force=False):
    if not isinstance(undo_id, str) or not SYNC_TOKEN.fullmatch(undo_id):
        raise ValueError("undoId is not a valid identifier")
    response = bridge.sync_inventory(ws.config, "undo", {"undoId": undo_id, "force": bool(force)})
    return {key: response.get(key) for key in ("revision", "undone", "alreadyUndone")}


def _parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--kitchen-dir")
    common.add_argument("--inventory")
    common.add_argument("--api-url")
    common.add_argument("--today", type=date.fromisoformat)
    common.add_argument("--overrides")

    parser = argparse.ArgumentParser(description="Private kitchen loop for the meal plan.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        return commands.add_parser(name, help=help_text, parents=[common])

    command("grocery", "split a week's ingredients into buy / check / have").add_argument(
        "--week", type=int, required=True)
    command("readiness", "rank recipes by what is on hand")
    plan = command("plan-week", "draft a limit-passing week from the kitchen")
    plan.add_argument("--week", type=int, required=True)
    plan.add_argument("--style", choices=("batch", "varied"), default="batch")
    for band, value in DEFAULT_BANDS.items():
        plan.add_argument("--" + band.replace("_", "-"), type=float, default=value)
    promote = command("promote-week", "publish a draft as data/week-NN.json")
    promote.add_argument("--week", type=int, required=True)
    promote.add_argument("--force", action="store_true")
    cooking = command("cook", "draw a cooked recipe out of stock")
    cooking.add_argument("recipe")
    cooking.add_argument("--batches", type=int, default=1)
    cooking.add_argument("--include-staples", action="store_true")
    cooking.add_argument("--dry-run", action="store_true")
    cooking.add_argument("--sync-id")
    shopping = command("shop", "restock after a grocery trip")
    shopping.add_argument("--week", type=int, required=True)
    which = shopping.add_mutually_exclusive_group(required=True)
    which.add_argument("--refs", type=lambda text: [ref for ref in text.split(",") if ref])
    which.add_argument("--all-buy", action="store_true")
    shopping.add_argument("--dry-run", action="store_true")
    shopping.add_argument("--sync-id")
    undoing = command("undo", "revert one cook or shop")
    undoing.add_argument("undo_id")
    undoing.add_argument("--force", action="store_true")
    return parser


def _run(ws, args):
    if args.command == "grocery":
        result = compute_pantry_grocery(ws, args.week)
        write_grocery(ws, result)
    elif args.command == "readiness":
        result = compute_readiness(ws)
        write_readiness(ws, result)
    elif args.command == "plan-week":
        bands = {band: getattr(args, band) for band in DEFAULT_BANDS}
        result = plan_next_week(ws, args.week, args.style, bands)
    elif args.command == "promote-week":
        result = {"written": str(promote_week_draft(ws, args.week, args.force))}
    elif args.command == "cook":
        result = cook(ws, args.recipe, args.batches, args.include_staples, args.dry_run, args.sync_id)
    elif args.command == "shop":
        result = shop(ws, args.week, args.refs, args.dry_run, args.sync_id)
    else:
        result = undo(ws, args.undo_id, args.force)
    return result


def main(argv=None, root=None):
    args = _parser().parse_args(argv)
    try:
        config = bridge.resolve_kitchen_config(args.kitchen_dir, args.inventory, args.api_url)
        ws = Workspace(root, config, args.today, args.overrides)
        print(_json_text(_run(ws, args)), end="")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
