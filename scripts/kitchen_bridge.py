"""Read and sync kitchen inventory without writing its state file in Python."""

import errno
import json
import os
import re
import shutil
import subprocess
import unicodedata
from datetime import date, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_API_URL = "http://127.0.0.1:3000"
LOCATIONS = ("Pantry", "Fridge", "Cupboards", "Freezer", "Other")
CONFIDENCES = ("clear", "likely", "unknown", "confirmed")
ITEM_STRING_LIMITS = {
    "id": 149, "name": 150, "brand": 2000, "category": 2000, "shelf": 2000,
    "unit": 2000, "notes": 2000, "expiry": 2000,
}
UNIVERSAL_UNITS = {
    "g": 1.0, "gram": 1.0, "grams": 1.0,
    "kg": 1000.0, "kilogram": 1000.0, "kilograms": 1000.0,
    "oz": 28.3495, "ounce": 28.3495, "ounces": 28.3495,
    "lb": 453.592, "lbs": 453.592, "pound": 453.592, "pounds": 453.592,
    "ml": 1.0, "l": 1000.0, "liter": 1000.0, "liters": 1000.0,
}
API_ORIGIN = re.compile(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})")
UPLOAD_ID = re.compile(r"upload-[a-f0-9-]{36}")
SCAN_ID = re.compile(r"[a-f0-9-]{36}")
SYNC_TOKEN = re.compile(r"[a-zA-Z0-9._:-]{1,128}")
RECIPE_TOKEN = re.compile(r"[a-zA-Z0-9._:+-]{1,128}")
ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{3})?Z")


def _valid_timestamp(value):
    if not isinstance(value, str) or not ISO_TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
        return True
    except ValueError:
        return False


class InventoryCorruptError(ValueError):
    """The kitchen returned unreadable or invalid state."""


class ForeignServiceError(RuntimeError):
    """The configured port did not report the kitchen inventory service."""


class KitchenSyncError(RuntimeError):
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.body = body
        detail = body
        if isinstance(body, dict):
            detail = body.get("message") or body.get("error") or body
        super().__init__(f"Kitchen sync failed ({status_code}): {detail}")


def resolve_kitchen_config(kitchen_dir=None, inventory_path=None, api_url=None, env=None):
    env = os.environ if env is None else env
    if kitchen_dir is None:
        kitchen_dir = env.get("KITCHEN_INVENTORY_DIR") or None
    if inventory_path is None:
        inventory_path = env.get("KITCHEN_INVENTORY_PATH") or None
    if api_url is None:
        api_url = env.get("KITCHEN_API_URL") or None
    if api_url is None and kitchen_dir is None and inventory_path is None:
        api_url = DEFAULT_API_URL
    if api_url is not None:
        origin = API_ORIGIN.fullmatch(api_url)
        if origin is None or not 1 <= int(origin[1]) <= 65535:
            raise ValueError("KITCHEN_API_URL must be http://127.0.0.1:<port> or http://localhost:<port>")

    directory = Path(kitchen_dir if kitchen_dir is not None else ROOT.parent.parent / "kitchen-inventory")
    directory = directory.expanduser().resolve()
    if inventory_path is None:
        path = directory / "data" / "inventory.json"
        path_args = ["--data-dir", str(path.parent)]
    else:
        path = Path(inventory_path).expanduser().resolve()
        path_args = ["--inventory", str(path)]
    return {
        "kitchen_dir": directory,
        "inventory_path": path,
        "api_url": api_url,
        "http_enabled": api_url is not None,
        "resolved_path_args": path_args,
    }


def _valid_photo_id(photo_id):
    return (
        (type(photo_id) is int and 2915 <= photo_id <= 2922)
        or (isinstance(photo_id, str) and UPLOAD_ID.fullmatch(photo_id) is not None)
    )


def _valid_item(item, revision, photo_ids):
    if not isinstance(item, dict):
        return False
    if not all(_bounded_string(item.get(key), cap) for key, cap in ITEM_STRING_LIMITS.items()):
        return False
    position = item.get("position")
    photo = item.get("photo")
    item_revision = item.get("itemRevision", 1)
    return (
        bool(item["id"].strip()) and bool(item["name"].strip())
        and type(item.get("quantity")) is int and 0 <= item["quantity"] <= 9999
        and item.get("location") in LOCATIONS
        and item.get("confidence") in CONFIDENCES
        and item.get("status") in ("in", "out")
        and type(item.get("shopping")) is bool
        and type(item.get("lowStock", False)) is bool
        and isinstance(item.get("updatedAt", ""), str)
        and type(item_revision) is int and 1 <= item_revision <= revision
        and "photo" in item and (photo is None or (_valid_photo_id(photo) and (photo_ids is None or photo in photo_ids)))
        and isinstance(position, list) and len(position) == 2
        and all(type(value) in (int, float) and 0 <= value <= 100 for value in position)
    )


def _bounded_string(value, cap):
    return isinstance(value, str) and len(value) <= cap


def _valid_photo(photo):
    return (
        isinstance(photo, dict) and _valid_photo_id(photo.get("id"))
        and _bounded_string(photo.get("title"), 150)
        and _bounded_string(photo.get("description"), 2000)
        and photo.get("location") in LOCATIONS
        and (type(photo["id"]) is int or photo.get("ext") in ("jpg", "png", "webp"))
    )


def _valid_sync_entry(entry, revision, bulk_revision):
    if not isinstance(entry, dict):
        return False
    applied = entry.get("appliedRevision")
    entry_type = entry.get("type")
    undone_at = entry.get("undoneAt")
    if (
        not isinstance(entry.get("undoId"), str) or not SYNC_TOKEN.fullmatch(entry["undoId"])
        or not isinstance(entry.get("syncId"), str) or not SYNC_TOKEN.fullmatch(entry["syncId"])
        or entry_type not in ("scan_apply", "consume", "restock")
        or type(applied) is not int or not 2 <= applied <= revision or applied == bulk_revision
        or "undoneAt" not in entry or (undone_at is not None and not _valid_timestamp(undone_at))
        or not _bounded_string(entry.get("summary"), 2000)
    ):
        return False
    if entry_type == "scan_apply":
        if not isinstance(entry.get("scanId"), str) or not SCAN_ID.fullmatch(entry["scanId"]):
            return False
    elif "scanId" in entry:
        return False
    if "source" in entry and (not isinstance(entry["source"], str) or not SYNC_TOKEN.fullmatch(entry["source"])):
        return False
    if "recipeSlug" in entry and (not isinstance(entry["recipeSlug"], str) or not RECIPE_TOKEN.fullmatch(entry["recipeSlug"])):
        return False
    if "week" in entry and (type(entry["week"]) is not int or not 1 <= entry["week"] <= 999):
        return False
    before_items = entry.get("beforeItems")
    created_ids = entry.get("createdIds")
    added_photos = entry.get("addedPhotoIds")
    if not isinstance(before_items, dict) or not isinstance(created_ids, list) or not isinstance(added_photos, list):
        return False
    for item_id, snapshot in before_items.items():
        if not _valid_item(snapshot, applied - 1, None) or snapshot.get("id") != item_id:
            return False
    if not all(isinstance(cid, str) and bool(cid.strip()) and len(cid) < 150 for cid in created_ids):
        return False
    if len(set(before_items) | set(created_ids)) != len(before_items) + len(created_ids):
        return False
    if not all(isinstance(pid, str) and UPLOAD_ID.fullmatch(pid) is not None for pid in added_photos):
        return False
    return len(set(added_photos)) == len(added_photos)


def validate_inventory_payload(payload, envelope="disk"):
    if envelope not in ("disk", "http"):
        raise ValueError(f"Unknown inventory envelope: {envelope}")
    if (
        not isinstance(payload, dict)
        or type(payload.get("version")) is not int or payload["version"] != 2
        or type(payload.get("revision")) is not int or payload["revision"] < 1
        or not isinstance(payload.get("updatedAt"), str)
        or not isinstance(payload.get("photos"), list)
        or not isinstance(payload.get("items"), list)
        or len(payload["items"]) > 10000
    ):
        raise InventoryCorruptError("Invalid v2 inventory header")
    revision = payload["revision"]
    if envelope == "disk":
        bulk_revision = payload.get("bulkReplaceRevision")
        sync_log = payload.get("syncLog")
        if (
            type(bulk_revision) is not int or not 0 <= bulk_revision <= revision
            or payload.get("source") not in ("seed", "disk")
            or (payload["updatedAt"] != "" and not _valid_timestamp(payload["updatedAt"]))
            or not isinstance(sync_log, list) or len(sync_log) > 100
        ):
            raise InventoryCorruptError("Invalid disk inventory envelope")
        previous = 1
        undo_ids, sync_ids = set(), set()
        for entry in sync_log:
            if not _valid_sync_entry(entry, revision, bulk_revision) or entry["appliedRevision"] <= previous:
                raise InventoryCorruptError("Invalid disk syncLog entry")
            if entry["undoId"] in undo_ids or entry["syncId"] in sync_ids:
                raise InventoryCorruptError("Duplicate syncLog IDs")
            previous = entry["appliedRevision"]
            undo_ids.add(entry["undoId"])
            sync_ids.add(entry["syncId"])
    elif not isinstance(payload.get("source"), str) or not isinstance(payload.get("recentSyncs"), list):
        raise InventoryCorruptError("Invalid HTTP inventory envelope")

    photo_ids = set()
    for photo in payload["photos"]:
        if not _valid_photo(photo) or photo["id"] in photo_ids:
            raise InventoryCorruptError("Invalid or duplicate inventory photo")
        photo_ids.add(photo["id"])
    item_ids = set()
    for item in payload["items"]:
        if not _valid_item(item, revision, photo_ids) or item["id"] in item_ids:
            raise InventoryCorruptError("Invalid or duplicate inventory item")
        item_ids.add(item["id"])
    return payload


def _is_connection_refused(err):
    reason = err.reason if isinstance(err, URLError) else err
    return isinstance(reason, ConnectionRefusedError) or (
        isinstance(reason, OSError) and reason.errno == errno.ECONNREFUSED
    )


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode_json(raw, source):
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise InventoryCorruptError(f"Invalid JSON from {source}") from exc


def _request_json(url, payload=None, timeout=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    request = Request(url, data=data, headers=headers)
    effective_timeout = (15 if payload is not None else 5) if timeout is None else timeout
    with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=effective_timeout) as response:
        return _decode_json(response.read(), url)


def _check_health(api_url):
    message = f"{api_url} did not identify as kitchen-inventory. Set KITCHEN_API_URL or stop the other service."
    try:
        health = _request_json(f"{api_url}/api/health", timeout=2)
    except (HTTPError, InventoryCorruptError) as exc:
        raise ForeignServiceError(message) from exc
    if not isinstance(health, dict) or health.get("ok") is not True or health.get("service") != "kitchen-inventory":
        raise ForeignServiceError(message)


def _cli_path(config):
    path = config["kitchen_dir"] / "scripts" / "inventory-cli.mjs"
    return path if path.is_file() and shutil.which("node") else None


def _run_cli(config, cli_path, action, payload=None):
    try:
        return subprocess.run(
            ["node", str(cli_path), action, *config["resolved_path_args"]],
            input=None if payload is None else json.dumps(payload),
            shell=False, timeout=15, capture_output=True, text=True,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Unable to run kitchen-inventory CLI ({action}): {exc}") from exc


def load_inventory(config):
    if config["http_enabled"]:
        url = config["api_url"]
        try:
            _check_health(url)
            return validate_inventory_payload(_request_json(f"{url}/api/inventory"), envelope="http")
        except OSError as exc:
            if not _is_connection_refused(exc):
                raise

    path = config["inventory_path"]
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        pass
    else:
        state = validate_inventory_payload(_decode_json(raw, path))
        return dict(state, source="disk")

    cli_path = _cli_path(config)
    if cli_path is not None:
        result = _run_cli(config, cli_path, "read")
        if result.returncode:
            raise InventoryCorruptError(f"Kitchen CLI read failed: {result.stderr.strip()}")
        state = _decode_json(result.stdout, "kitchen CLI")
        return dict(validate_inventory_payload(state, envelope="disk"), source="seed_fallback")

    return {
        "source": "unavailable", "revision": 0, "items": [], "photos": [],
        "message": "Kitchen inventory unavailable. Set KITCHEN_INVENTORY_DIR and install Node, or start the kitchen API.",
    }


def sync_inventory(config, action, payload):
    if action not in ("consume", "restock", "undo"):
        raise ValueError(f"Unknown kitchen sync action: {action}")
    if not isinstance(payload, dict):
        raise ValueError("Kitchen sync payload must be an object")
    if config["http_enabled"]:
        url = config["api_url"]
        try:
            _check_health(url)
            return _request_json(f"{url}/api/sync/{action}", payload)
        except HTTPError as exc:
            with exc:
                raw = exc.read()
            try:
                body = json.loads(raw)
            except (ValueError, UnicodeError):
                body = raw.decode("utf-8", errors="replace")
            raise KitchenSyncError(exc.code, body) from exc
        except OSError as exc:
            if not _is_connection_refused(exc):
                raise

    cli_path = _cli_path(config)
    if cli_path is None:
        raise KitchenSyncError(503, "Install Node and set KITCHEN_INVENTORY_DIR to the kitchen-inventory checkout.")
    result = _run_cli(config, cli_path, action, payload)
    if result.returncode:
        raw = result.stderr.strip() or result.stdout.strip()
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw
        status = body.get("status", 500) if isinstance(body, dict) else 500
        raise KitchenSyncError(status, body)
    return _decode_json(result.stdout, "kitchen CLI")


def parse_expiry_date(expiry_str):
    if expiry_str == "":
        return None, False
    if not isinstance(expiry_str, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", expiry_str) is None:
        return None, True
    try:
        return date.fromisoformat(expiry_str), False
    except ValueError:
        return None, True


def normalize(text):
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    without_marks = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", without_marks))


def _contains(text, phrases):
    return any(f" {phrase} " in text for phrase in phrases)


def _item_label(item):
    return f" {normalize(item.get('name', '') + ' ' + item.get('brand', ''))} "


def load_kitchen_map(path=ROOT / "data" / "kitchen-map.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_overrides(overrides_path=ROOT / "private" / "kitchen-overrides.json"):
    try:
        overrides = json.loads(Path(overrides_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(overrides, dict):
        raise ValueError("Kitchen overrides must map ingredient refs to itemIds and ignoreItemIds")
    for ref, entry in overrides.items():
        if not isinstance(entry, dict):
            raise ValueError(f"Kitchen override for {ref!r} must be an object")
        for key in ("itemIds", "ignoreItemIds"):
            ids = entry.get(key, [])
            if not isinstance(ids, list) or not all(isinstance(item_id, str) for item_id in ids):
                raise ValueError(f"Kitchen override {ref!r}.{key} must be a list of item IDs")
    return overrides


def match_ref_items(ref, ref_spec, items, overrides=None):
    """Return inventory rows for a ref. An explicit pin list replaces automatic matching."""
    entry = (overrides or {}).get(ref, {})
    pinned = set(entry.get("itemIds", []))
    ignored = set(entry.get("ignoreItemIds", []))
    aliases = [normalize(alias) for alias in ref_spec["aliases"]]
    exclusions = [normalize(exclusion) for exclusion in ref_spec["exclude"]]
    categories = {normalize(category) for category in ref_spec.get("match_categories", [])}
    matches = []
    for item in items:
        if item.get("id") in ignored:
            continue
        if pinned:
            if item.get("id") in pinned:
                matches.append(item)
            continue
        label = _item_label(item)
        if not _contains(label, exclusions) and (
            _contains(label, aliases) or normalize(item.get("category", "")) in categories
        ):
            matches.append(item)
    return matches


def _is_liquid_egg_white(item, ref_spec):
    return _contains(_item_label(item), ref_spec.get("liquid_aliases", []))


def item_grams_per_unit(item, ref_spec):
    """Estimate quantity per inventory unit, including units on out-of-stock rows."""
    unit = normalize(item.get("unit", ""))
    if unit in UNIVERSAL_UNITS:
        return UNIVERSAL_UNITS[unit]
    if _is_liquid_egg_white(item, ref_spec):
        return ref_spec["liquid_unit_grams"].get(unit)
    return ref_spec["unit_grams"].get(unit)


def item_pool_units_per_unit(item, ref_spec):
    grams = item_grams_per_unit(item, ref_spec)
    if ref_spec.get("pool_unit") == "egg":
        units = ref_spec.get("pool_units_per_unit", {})
        unit = normalize(item.get("unit", ""))
        if not _is_liquid_egg_white(item, ref_spec) and unit in units:
            return units[unit]
        if grams is None:
            return None
        egg_weight = ref_spec["grams_per_pool_unit"] if _is_liquid_egg_white(item, ref_spec) else 50
        return grams / egg_weight
    if grams is not None and _contains(_item_label(item), ref_spec.get("cooked_aliases", [])):
        return grams / ref_spec["grams_per_pool_unit"]
    return grams


def estimate_item_pool_units(item, ref_spec) -> float | None:
    quantity = item["quantity"]
    if item["status"] != "in" or quantity <= 0:
        return None
    units = item_pool_units_per_unit(item, ref_spec)
    return None if units is None else units * quantity
