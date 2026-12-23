"""A fake Gemini for the browser smoke (tools/browser_smoke/smoke.py): every
AI call the api makes is answered here, in-process, from the request's own
JSON schema. Nothing is sent anywhere and no key is used.

    import fake_gemini
    fake_gemini.install()          # before the first request; patches the api's client
    fake_gemini.CALLS              # {"photo sort": 2, "draft": 1, ...}: calls answered, by kind
                                   # (also in FAKE_GEMINI_CALLS_FILE when that is set)

How it answers (app/ai/structured.call_structured hands the client a JSON
schema with every call):
- the photo sort (a "photos" array): every photo labelled, P01 an overview,
  the rest damage photos of the rear;
- the main read (a "damage_summary" array): a made-up rear hit on a made-up
  car (plate TST 2412, "Testmake Testmodel", a sedan), two parts;
- anything else (zone reads, linked-part checks, suggestions, the rescue
  sort): the smallest answer the schema allows -- required fields only,
  enums' first value, empty lists -- so those steps finish with nothing new.

Made-up data only: no plate, name or photo of a real case.
"""
from __future__ import annotations

import json
import os
import re
import threading
from types import SimpleNamespace

CALLS: dict[str, int] = {}
_lock = threading.Lock()

# The made-up car and hit the main read "sees". Not TST 1001 A: that plate
# switches app/reports to its benchmark annex.
PLATE = "TST 2412"
VEHICLE = {"plate_number": PLATE, "make": "Testmake", "model": "Testmodel", "year": "2020",
           "color": "Grey", "body_type": "Sedan"}
PARTS = [("Rear Bumper", "Dent", "Moderate"), ("Boot Lid", "Scratch", "Minor")]


def _count(kind: str) -> None:
    """One call answered. With FAKE_GEMINI_CALLS_FILE set (stack.py runs the
    api in its own process), the counts are also written there."""
    with _lock:
        CALLS[kind] = CALLS.get(kind, 0) + 1
        path = os.environ.get("FAKE_GEMINI_CALLS_FILE")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(CALLS, f)


def read_counts(path) -> dict[str, int]:
    """The counts another process wrote (FAKE_GEMINI_CALLS_FILE); {} if none."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _resolve(node: dict, root: dict) -> dict:
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        return _resolve(root.get("$defs", {}).get(ref.split("/")[-1], {}), root)
    return node


def minimal(node: dict, root: dict, depth: int = 0):
    """The smallest value `node` (a JSON-schema node of `root`) allows."""
    node = _resolve(node or {}, root)
    if depth > 12:
        return None
    for key in ("anyOf", "oneOf"):
        if key in node:
            branches = [_resolve(b, root) for b in node[key]]
            if any(b.get("type") == "null" for b in branches):
                return None
            return minimal(branches[0], root, depth + 1)
    if "enum" in node and node["enum"]:
        return node["enum"][0]
    kind = node.get("type")
    if isinstance(kind, list):
        if "null" in kind:
            return None
        kind = kind[0]
    if kind == "object" or "properties" in node:
        props = node.get("properties", {})
        return {name: minimal(props.get(name, {}), root, depth + 1) for name in node.get("required", [])}
    if kind == "array":
        return [minimal(node.get("items", {}), root, depth + 1) for _ in range(int(node.get("minItems") or 0))]
    if kind == "string":
        return ""
    if kind in ("integer", "number"):
        return node.get("minimum", 0)
    if kind == "boolean":
        return False
    return None


def _enum_values(node: dict, root: dict) -> list:
    node = _resolve(node or {}, root)
    if "enum" in node:
        return list(node["enum"])
    for key in ("anyOf", "oneOf"):
        for branch in node.get(key, []):
            values = _enum_values(branch, root)
            if values:
                return values
    if node.get("type") == "array":
        return _enum_values(node.get("items", {}), root)
    return []


def _pick(node: dict, root: dict, wanted, fallback=None):
    """`wanted` if the field allows it (or has no enum), else its first allowed value."""
    values = _enum_values(node, root)
    if not values or wanted in values:
        return wanted
    return values[0] if fallback is None else fallback


def _labels(input_parts: list[dict]) -> list[str]:
    out = []
    for part in input_parts or []:
        if part.get("type") == "text":
            m = re.match(r"(?:Photo|Close-up of photo) (P\d+):", part.get("text") or "")
            if m and m.group(1) not in out:
                out.append(m.group(1))
    return out


def sort_answer(schema: dict, labels: list[str]) -> dict:
    item = _resolve(schema["properties"]["photos"].get("items", {}), schema)
    props = item.get("properties", {})
    photos = []
    for label in labels:
        n = int(label[1:])
        entry = minimal(item, schema)
        entry["label"] = label
        kind = "overview" if n == 1 else "damage"
        wanted = {"kind": kind, "area": "rear", "quality": "good", "shows_damage": kind == "damage",
                  "note": f"made-up photo {label}"}
        for name, value in wanted.items():
            if name in props:
                entry[name] = _pick(props[name], schema, value)
        photos.append(entry)
    out = minimal(schema, schema)
    out["photos"] = photos
    return out


def draft_answer(schema: dict, labels: list[str]) -> dict:
    out = minimal(schema, schema)
    props = schema.get("properties", {})
    out["description"] = "Made-up smoke-test case: the insured car was hit from behind in Leakville."
    if "category" in props:
        out["category"] = [_pick(props["category"], schema, "Vehicle Collision or Damage")]
    item_node = _resolve(props.get("damage_summary", {}).get("items", {}), schema)
    item_props = item_node.get("properties", {})
    summary, names = [], []
    for i, (part, damage, severity) in enumerate(PARTS):
        entry = minimal(item_node, schema)
        entry["part"] = _pick(item_props.get("part", {}), schema, part)
        if "damage_type" in item_props:
            entry["damage_type"] = _pick(item_props["damage_type"], schema, damage)
        if "severity" in item_props:
            entry["severity"] = _pick(item_props["severity"], schema, severity)
        if "photo_reference" in item_props and labels:
            entry["photo_reference"] = labels[min(i + 1, len(labels) - 1)]
        summary.append(entry)
        names.append(entry["part"])
    out["damage_summary"] = summary
    if "damaged_parts" in props:
        out["damaged_parts"] = names
    if "severity_level" in props:
        out["severity_level"] = _pick(props["severity_level"], schema, "Moderate")
    if "vehicle_info" in props:
        vehicle = dict(VEHICLE)
        info = _resolve(next((b for b in props["vehicle_info"].get("anyOf", []) if "$ref" in b), {}), schema)
        if info.get("properties", {}).get("body_type"):
            vehicle["body_type"] = _pick(info["properties"]["body_type"], schema, "Sedan")
        out["vehicle_info"] = vehicle
    if "location" in props:
        out["location"] = "1 Test Street, Leakville"
    return out


class _Interactions:
    def create(self, *, model, system_instruction, input, response_format, timeout, **settings):  # noqa: A002
        schema = (response_format or {}).get("schema") or {}
        props = schema.get("properties", {})
        labels = _labels(input)
        if "photos" in props:
            _count("photo sort")
            answer = sort_answer(schema, labels)
        elif "damage_summary" in props:
            _count("draft")
            answer = draft_answer(schema, labels)
        else:
            _count("other (" + ",".join(sorted(props)[:3]) + ")")
            answer = minimal(schema, schema)
        return SimpleNamespace(output_text=json.dumps(answer), outputs=[], usage=None, steps=[])


class _Models:
    def list(self):
        return iter([SimpleNamespace(name="models/fake-smoke-model")])


class FakeClient:
    def __init__(self):
        self.interactions = _Interactions()
        self.models = _Models()


_CLIENT = FakeClient()


def fake_get_client(key=None):
    return _CLIENT


def install() -> None:
    """Points every place the api builds a Gemini client at the fake, and
    takes the waits out of the rate limiter. Import after the environment
    (DATABASE_URL, STORAGE_DIR, ...) is set: this imports the app."""
    import app.ai.client as client_module
    import app.ai.structured as structured
    import app.api.main as api_main

    client_module.get_client = fake_get_client
    structured.get_client = fake_get_client
    api_main.get_client = fake_get_client
    structured.acquire = lambda key=None, *a, **k: 0.0
    structured.acquire_retry = lambda key=None, *a, **k: 0.0
    structured.OVERLOADED_RETRY_SECONDS = 0.0
    structured.CHAIN_BUSY_RETRY_SECONDS = 0.0
