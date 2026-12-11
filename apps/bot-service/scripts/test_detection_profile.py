"""C1, the detection profile stamp (plans/2026-11-26-system-check A1; owner
29 Nov 2026) -- offline: Gemini is a fake client.interactions.create and
the Decisions API an httpx.MockTransport; a scratch database and storage
folder; no AI call.

  1. the profile: the same settings give the same id (12 hex), whatever
     the order; each INCLUDED name, and no EXCLUDED one, is read into it
     (no typo or duplicate -- section 2 checks the split itself); a model
     chain with spaces or an empty entry is the same profile; a URL- or
     key-shaped value is masked but still moves the id; the lane and the
     release sit beside the id, not in it; `python -m app.ai.profile`
     prints the id alone, --json the id, the values, the lane and the
     release, and never a key or token;
  2. the classification guard: every setting is INCLUDED or EXCLUDED (with
     a reason) -- a new switch that is neither fails here -- and nothing
     secret-, URL- or folder-shaped is INCLUDED;
  3. every kind of call -- the sort, the rescue sort, the main read (the
     dashboard's and the bot's), each zone read, the linked check, the lite
     re-check, the second look, the Decisions API -- carries prompt_sha
     and schema_sha in the run log: the hashes of exactly what it sent
     (a tools try's system prompt with its note), packs named or not, and
     a chain that fails on every model too;
  4. the stamps: each AiRun row's knowledge has the profile, the lane, the
     release and its kind's hashes (a failed run's from the tries sent);
     the case's stamp (knowledge.case_stamp, data.knowledge) has the newest
     reading run's profile, lane and release and each step's hashes; a
     stamp from before reads back as it was (clean); the AI-accuracy row
     and the part observations keep it; GET /system/info shows the profile
     (no secret), GET /admin/ai-accuracy groups (with each group's reading
     models, lanes and releases) and filters by it, the filter before the
     cap on cases; an old database gains ai_accuracy.knowledge on start-up
     and its rows read as no profile;
  5. the requests are byte for byte origin/master's: every call above, at
     the defaults and with the light-model switches on, its whole request
     (model, system prompt, input with the images' sha256, schema, thinking,
     tools, store, timeout) against goldens taken on origin/master
     (94532da) with this file.

What C1 changes in a stored case is only metadata: each run-log try gains
prompt_sha / schema_sha, and a knowledge stamp (AiRun.knowledge, data.
knowledge, AiAccuracy.knowledge, PartObservation.knowledge) gains
"profile", "lane", "release" and "prompts". scripts/test_c10_integration.py and
scripts/test_user_fields.py take exactly those keys out and still match
their masters' goldens.

    python scripts/test_detection_profile.py
    python scripts/test_detection_profile.py --golden   (prints section 5's
        goldens; DP_TEST_ROOT=<a bot-service checkout> takes them there,
        e.g. a git archive of origin/master)

Makes, parts and photos are made up; a photo is a few fixed bytes.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

GOLDEN_MODE = "--golden" in sys.argv
HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("DP_TEST_ROOT") or HERE.parent)
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(HERE))
_tmp = tempfile.mkdtemp(prefix="detection-profile-test-")
FAKE_KEY = "AIzaFAKEdetectionPROFILEkey000000000001"
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")) or _name in ("SECOND_LOOK_ENABLED", "TELEGRAM_FULL_DETECTION",
                                                             "PHOTO_STORE_COMPRESS", "LEARN_FROM_SIGNED_OFF",
                                                             "CARLINK_RELEASE"):
        os.environ.pop(_name, None)
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = FAKE_KEY
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["MIN_FREE_DISK_GB"] = "0"

import httpx  # noqa: E402

import app.ai.structured as structured  # noqa: E402

# ------------------------------------------------------------- the fakes

REQUESTS: list[dict] = []
HTTP: list[dict] = []
_lock = threading.Lock()
FAIL = {"on": False}


def _labels(parts) -> list[str]:
    return [m.group(1) for part in parts or [] if part.get("type") == "text"
            for m in [re.match(r"Photo (P\d+):$", part.get("text") or "")] if m]


def _fill(schema: dict):
    """The least answer a schema takes: its required fields, the first of
    each enum, empty lists."""
    if "anyOf" in schema:
        return None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        required = schema.get("required") or []
        return {k: _fill(v) for k, v in (schema.get("properties") or {}).items() if k in required}
    return {"array": [], "string": "x", "integer": 0, "number": 0.0, "boolean": False}.get(kind)


def _answer(kwargs) -> dict:
    schema = kwargs["response_format"]["schema"]
    props = schema.get("properties") or {}
    if "damage_summary" in props:
        return {"description": "x", "category": [], "damage_summary": [], "damaged_parts": []}
    out = _fill(schema)
    if "photos" in props:  # the sort: every photo sorted, or the batch fails
        out["photos"] = [{"label": label, "kind": "overview"} for label in _labels(kwargs["input"])]
    return out


class FakeInteractions:
    def create(self, **kwargs):
        with _lock:
            REQUESTS.append(kwargs)
        if FAIL["on"]:
            raise RuntimeError("Error code: 400 - a made-up refusal")
        return SimpleNamespace(output_text=json.dumps(_answer(kwargs)),
                               usage=SimpleNamespace(total_input_tokens=100, total_output_tokens=10))


structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions())
structured.acquire = lambda *a, **k: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

from app.ai import check as recheck, decisions, extraction, link_check as lc, runs, second_look, triage, zone_read  # noqa: E402,I001
from app.ai.keys import AiActor  # noqa: E402
from app.config import settings  # noqa: E402

decisions.acquire = lambda *a, **k: 0.0


def _decide(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    with _lock:
        HTTP.append(body)
    return httpx.Response(200, json={"answers": {k: {"noul": 0.9} for k in body["questions"]},
                                     "usage": {"total_input_tokens": 500, "total_output_tokens": 0}})


decisions.TRANSPORT = httpx.MockTransport(_decide)
ACTOR = AiActor.cli()

# Each kind of call on a chain of its own, so a request names its call.
CHAINS = dict(gemini_model_chain="fake-strong", gemini_triage_model_chain="fake-sort", gemini_zone_chain="fake-zone",
              gemini_link_chain="fake-link", gemini_check_chain="fake-check", gemini_second_look_chain="fake-look")
for _k, _v in CHAINS.items():
    setattr(settings, _k, _v)


class Settings:
    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.old = {k: getattr(settings, k) for k in self.values}
        for k, v in self.values.items():
            setattr(settings, k, v)

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(settings, k, v)


def photo(i: int) -> str:
    """A photo file: fixed bytes (nothing on these paths decodes them), so
    its sha256 is the same on any machine and any Pillow."""
    path = Path(_tmp, f"photo{i}.jpg")
    if not path.exists():
        path.write_bytes(b"\xff\xd8\xff\xe0detection-profile test photo %d\xff\xd9" % i)
    return str(path)


# ------------------------------------------------------------- the calls

# The light-model switches and the request settings on, as far as each
# call takes them (P-prompts.md's packs and versions, contract 8 D1's tools
# and zoom note, E7's geometry, intake_user_fields): a pack named, a tag on
# the run log -- the requests must still be master's.
SWITCHES_ON = dict(
    intake_sort_prompt="v3", intake_sort_damage_box=True, intake_side_geometry="shadow",
    intake_read_packs="orient,cues", intake_read_prompt="v2", intake_read_anchor=True, intake_user_fields="on",
    gemini_read_tools="code_execution", gemini_read_zoom_hint=True, gemini_thinking_level_sort="low",
    gemini_thinking_level_check="low", gemini_thinking_level_link="low", gemini_thinking_level_second_look="low",
    gemini_image_resolution="damage=ultra_high,*=medium",
    intake_link_skill="L2", intake_link_prompt="v2", intake_link_signs=True, intake_link_order="photos_first",
    intake_check_resolution="high",
)
ZONE_ON = dict(evidence_mode="reason_box", packs=["orient", "small", "intact"], photo_half=True)
ZONE_PHOTOS = [("P02", 1, "overview"), ("P05", 2, "damage"), ("P09", 3, "damage")]


def link_group() -> "lc.Group":
    group = lc.Group(area="rear", skill="rear")
    group.photos = [lc.Photo("ph-a", "P02", photo(1), True), lc.Photo("ph-b", "P05", photo(2), True)]
    group.parent_lines = ["- Rear Bumper: hit heavy (Dented, Cracked; Severe; Replace) -- photo P05"]
    group.candidates = [lc.Candidate("C1", "Rear Bumper Beam",
                                     "- C1: Rear Bumper Beam -- behind the Rear Bumper; hidden; confirm at strip-down"),
                        lc.Candidate("C2", "Parking Sensor", "- C2: Parking Sensor -- mounted on the Rear Bumper")]
    return group


def check_inputs():
    asks = [recheck.Ask("k1", "rear bumper beam", ["ph-a", "ph-b"]), recheck.Ask("k2", "parking sensor", ["ph-b"])]
    photos = {"ph-a": recheck.Photo("ph-a", "P02", photo(1), False),
              "ph-b": recheck.Photo("ph-b", "P05", photo(2), False)}
    return asks, photos


def calls(on: bool) -> dict:
    """name -> fn(attempts): every kind of AI call, as its caller makes it."""
    zone_opts = ZONE_ON if on else {}
    out = {
        "sort": lambda a: triage.triage_photos([("P01", photo(1)), ("P02", photo(2))], actor=ACTOR),
        "rescue": lambda a: triage.rescue_photos([("P03", photo(3)), ("P04", photo(4))], actor=ACTOR),
        "read": lambda a: extraction.draft_report(
            "A grey car was hit at the rear while parked.", [photo(1), photo(2), photo(3)],
            photo_labels=["P03", "P07", "P12"],
            photo_hints=[{"kind": "overview", "area": "rear"},
                         {"kind": "damage", "area": "rear-left", "part": "Rear Bumper", "note": "crack"}, None],
            timeout=120.0, actor=ACTOR),
        "read_bot": lambda a: extraction.draft_report("Scratched my front bumper.", [photo(1)],
                                                      {"vehicle_info.make": "Honda"}, actor=ACTOR),
        "link": lambda a: lc.ask(link_group(), ACTOR, a, [] if on else None),
        "check": lambda a: recheck.ask_lite(*check_inputs(), ACTOR, a, recheck._Calls()),
        "second_look": lambda a: second_look.look(
            actor=ACTOR, vehicle={"make": "Honda", "model": "Civic", "body_type": "Sedan"}, listed={"Rear Bumper"},
            cands=[second_look.Candidate("Rear Bumper Beam", "kit", "often renewed with the Rear Bumper")],
            sent=[second_look.SentPhoto("P02", "ph-a", photo(1), area="rear", part="Rear Bumper", note="crack")]),
        "decision": lambda a: _decision(),
    }
    for zone in zone_read.ZONE_NAMES:
        out[f"zone_{zone}"] = (lambda z: lambda a: zone_read.read_zone(
            z, [(label, photo(i), kind) for label, i, kind in ZONE_PHOTOS], actor=ACTOR, models=["fake-zone"],
            **zone_opts))(zone)
    return out


def _decision():
    asks, photos = check_inputs()
    for n, ask in enumerate(asks, 1):
        ask.ref = f"F{n}"
    parts, questions = recheck.decision_input(asks, photos)
    return decisions.decide(purpose=decisions.PURPOSE, input_parts=parts, questions=questions, actor=ACTOR,
                            model=settings.gemini_decision_model)


def run_call(fn) -> tuple[list[dict], list[dict], list[dict]]:
    """(the create() requests, the Decisions API bodies, the run log's
    tries) of one call."""
    with _lock:
        REQUESTS.clear()
        HTTP.clear()
    attempts = runs.Attempts()
    with runs.collecting(attempts):
        fn(attempts)
    with _lock:
        return list(REQUESTS), list(HTTP), attempts.snapshot()


def _image_free(o):
    """A request with each image's base64 as its sha256 (the photos are
    fixed bytes: the same hash everywhere)."""
    if isinstance(o, dict):
        return {k: (hashlib.sha256(v.encode()).hexdigest() if k == "data" and isinstance(v, str) else _image_free(v))
                for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_image_free(v) for v in o]
    return o


def sent(name: str, requests: list[dict], bodies: list[dict]) -> list:
    """What a call sent, as compared with master: each request whole, in
    the order its keys were given, the images hashed -- but the linked
    check's timeout, cut to what is left of its time box (a clock)."""
    out = []
    for kwargs in requests:
        kept = {k: v for k, v in kwargs.items() if not (k == "timeout" and name == "link")}
        out.append(_image_free(kept))
    return out + [_image_free(b) for b in bodies]


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()


def snapshot() -> dict[str, str]:
    """Every call's request, at the defaults ("off:<call>") and with
    SWITCHES_ON ("on:<call>"), as digests."""
    out: dict[str, str] = {}
    for label, values in (("off", {}), ("on", SWITCHES_ON)):
        with Settings(**values):
            for name, fn in calls(label == "on").items():
                requests, bodies, _ = run_call(fn)
                out[f"{label}:{name}"] = digest(sent(name, requests, bodies))
    return out


# Taken on origin/master 94532da with this file (DP_TEST_ROOT=<git archive of
# 94532da>/apps/bot-service python scripts/test_detection_profile.py --golden).
GOLDEN: dict[str, str] = {
    "off:check": "190dace510ca4ed88fe2cb3d5caaed3e174d86f68f8b7dace815bff2559b7954",
    "off:decision": "ac3276a4b7f0027d0d9766b7f6ca800ac01930e4ebb33b7da60a471bedff666e",
    "off:link": "ce662477f96f3114f5b2dd8df9edcf5b205a15b1cf296358dec5fb014f2ce985",
    "off:read": "ef35daded7d1566796faed0204854a0b4aae3435642dd07fa574065ef61baf03",
    "off:read_bot": "ad6c2e835ebb7a6bee4c799154c4222b33176808a4b8ebf155e9af4b3ddb5350",
    "off:rescue": "457e8976a527e0afb4f59c7e9eab125db75fd26bc867196f990f6c739f7f0ce5",
    "off:second_look": "ef88ca546a1f0a7291d0a4b598faa86b4a391140f2a7f5dbb5116a387c9e202f",
    "off:sort": "8e3e37db42550d28f763ebd885fa07190ca08f2ae63067ad3737a57ef28956c8",
    "off:zone_close": "42761e6fd56a78fc7e93a92a8bda9fdc54591805b32c41b090684424830460de",
    "off:zone_front": "b926ed3aed9ad817216649977d95605d1af3e17c22ae89ed9df1fc7a06f8b2df",
    "off:zone_left": "94eec0ae22e993af7325b9b1b3274217658d3b0ebbe23beb0d77c48de5e14fc1",
    "off:zone_rear": "ad9bbeccf7627c94f02c11c4fc49f0c97609e110286bf3a0007b7817bffadbac",
    "off:zone_right": "94eec0ae22e993af7325b9b1b3274217658d3b0ebbe23beb0d77c48de5e14fc1",
    "on:check": "391a335d4c261df91132c43727db62844b5849ddb3b6af0d197e4f5f8342166b",
    "on:decision": "320eddf77204937694fe0c9d2e719a2cbc47278e914f187e47600443d6984c2b",
    "on:link": "7cc6f7e125f5dd434316547a9fea59902303894cabbc27667d0e64b111b10db2",
    "on:read": "214bfef448e6abb9e6993fc67460b108cfd670b9bda025beb26ebc0067c8c1f0",
    "on:read_bot": "6eec009f6fe17a2364ba584df07fd048b4fdf3a973842009bdea64da111b1a0d",
    "on:rescue": "457e8976a527e0afb4f59c7e9eab125db75fd26bc867196f990f6c739f7f0ce5",
    "on:second_look": "8a17831074c39709bf565841b24709b47d118b13f6f575217d76d6687d23f886",
    "on:sort": "22cd409efc55b733321844a86022e0d5ce198b79e6dabddbf1402dc1df4c3610",
    "on:zone_close": "269084a9b14321319384cecf78e7f7491f43205bd4c360f9b3ad26c6866e6684",
    "on:zone_front": "f0233eb24717a7f01debf515d1c5430001913012afd49c2affb1772910ad6045",
    "on:zone_left": "b87ef3a1f2258e65dc5faaa09fdb97200ab3215ad9b53fd7c6ef06f15262fc35",
    "on:zone_rear": "68e22c99efb07218a5851dc7d26c0fcb80662f5f03e76abb1eb5d2dc4d527d80",
    "on:zone_right": "b87ef3a1f2258e65dc5faaa09fdb97200ab3215ad9b53fd7c6ef06f15262fc35",
}

# ------------------------------------------------------------- checks

PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n{name}")
    try:
        fn()
    except Exception as exc:
        FAILURES.append((name, f"crashed: {type(exc).__name__}: {exc}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


def _changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, float):
        return value + 0.125
    if isinstance(value, str):
        return value + ",x" if value else "x"
    return "x"


def profile_ids() -> None:
    from app import config
    from app.ai import profile as prof

    first, second = prof.profile(config.Settings()), prof.profile(config.Settings())
    check(first == second and re.fullmatch(r"[0-9a-f]{12}", first["id"]),
          "the same settings give the same profile: id 12 hex", first["id"])
    check(list(first["values"]) == list(prof.INCLUDED), "its values are the INCLUDED settings, in that order")
    reordered = dict(reversed(list(first["values"].items())))
    check(prof.id_of(reordered) == first["id"], "the id doesn't depend on the order of the values")
    check(prof.id_of({"a": 1}) == hashlib.sha256(
        f'{{"v":{prof.VERSION},"values":{{"a":1}}}}'.encode()).hexdigest()[:12],
          "the id is the sha256 of {v, values} written one way (sorted keys, no spaces), its first 12 hex")
    check(json.loads(json.dumps(first["values"])) == first["values"], "the values are plain JSON")

    # True by construction (values() reads exactly INCLUDED): this proves no
    # name is misspelt or listed twice, not that the split is right -- that
    # is section 2's guard and the reasons written in EXCLUDED.
    base = prof.profile_id(settings)
    every = {n: getattr(settings, n) for n in config.Settings.model_fields}
    retired = dict(getattr(prof, "RETIRED", {}))
    live = [n for n in prof.INCLUDED if n not in retired]
    moved = [n for n in live if prof.profile_id(SimpleNamespace(**{**every, n: _changed(every[n])})) == base]
    check(not moved, f"each of the {len(live)} live INCLUDED names is read into the id (no typo, none twice)",
          moved)
    # RETIRED: a removed setting's name stays in the values at its frozen
    # value, whatever a leftover attribute says -- so no id moves.
    frozen = [n for n, v in retired.items()
              if prof.values(SimpleNamespace(**{**every, n: _changed(v)}))[n] != v
              or prof.profile_id(SimpleNamespace(**{**every, n: _changed(v)})) != base]
    check(not frozen and set(retired) <= set(prof.INCLUDED),
          f"each of the {len(retired)} RETIRED names keeps its frozen value in the values, and never moves the id",
          frozen)
    still = [n for n in prof.EXCLUDED
             if prof.profile_id(SimpleNamespace(**{**every, n: _changed(every[n])})) != base]
    check(not still, f"none of the {len(prof.EXCLUDED)} EXCLUDED names is read into it", still)
    # INCLUDED_WHEN_ON (a setting in the profile only once it isn't off):
    # off, it is not in the values (the id as before); turned on, it moves
    # the id -- each name, as each INCLUDED one above.
    when_on = dict(getattr(prof, "INCLUDED_WHEN_ON", {}))
    unread = [n for n, off in when_on.items()
              if prof.profile_id(SimpleNamespace(**{**every, n: "on" if off != "on" else _changed(off)})) == base]
    leaked = [n for n in when_on if n in prof.values(SimpleNamespace(**{**every, n: when_on[n]}))]
    check(not unread and not leaked, f"each of the {len(when_on)} INCLUDED_WHEN_ON names moves the id once on, and "
          "is not in the values while off", unread + leaked)
    # Real settings, validated: Round 1's code-side switches now leave a mark.
    plain = prof.profile_id(config.Settings())
    check(prof.profile_id(config.Settings(intake_sorter_hints="on", intake_intact_rule="strict")) != plain
          and prof.profile_id(config.Settings(intake_links="shadow")) != plain
          and prof.profile_id(config.Settings(gemini_model_chain="gemini-x,gemini-y")) != plain,
          "Detection Round 1's switches, the linked parts, the model chain: each a new profile")
    check(prof.profile_id(config.Settings(auth_session_idle_hours=1, gemini_api_key="AIzaANOTHERkey",
                                          storage_dir=_tmp + "/x")) == plain,
          "sign-in, the key and the folders: the same profile")

    # M1: the lane beside the id, not in it -- the same switches on staging
    # share the id, and the stamp says which lane read.
    staged, prod = prof.profile(config.Settings(gemini_quota_lane="staging")), prof.profile(config.Settings())
    check(staged["id"] == prod["id"] == plain and staged["lane"] == "staging" and prod["lane"] == "prod",
          "the lane is stamped beside the id, not in it: staging's own lane, the same switches' id", (staged, prod))
    # M2: the release beside it too, from CARLINK_RELEASE, else unknown.
    seen = {}
    for label, value in (("set", "0123abcd4567"), ("a tag", "v2026.11.29"), ("odd", "x y;rm"), ("blank", "")):
        os.environ[prof.RELEASE_ENV] = value
        try:
            seen[label] = (prof.release(), prof.profile_id(config.Settings()))
        finally:
            os.environ.pop(prof.RELEASE_ENV, None)
    check(seen == {"set": ("0123abcd4567", plain), "a tag": ("v2026.11.29", plain), "odd": ("unknown", plain),
                   "blank": ("unknown", plain)} and prof.release() == "unknown",
          "the release: CARLINK_RELEASE when it looks like one, else unknown -- never in the id", seen)

    # L3: a chain written with spaces or an empty entry is the same chain to
    # every caller, so the same profile; a model named twice stays as written.
    spaced = config.Settings(gemini_model_chain=" gemini-3-flash-preview, gemini-3.6-flash ,gemini-3.7-flash,,"
                                                "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
                             gemini_triage_model_chain="gemini-3.5-flash-lite , gemini-3.1-flash-lite")
    check(prof.profile_id(spaced) == plain and prof.values(spaced)["gemini_model_chain"]
          == config.Settings().gemini_model_chain,
          "a model chain with spaces or an empty entry: the same profile, its value written one way",
          prof.values(spaced)["gemini_model_chain"])
    check(prof.profile_id(config.Settings(gemini_model_chain="a,a,b")) != prof.profile_id(
        config.Settings(gemini_model_chain="a,b")), "... but a model named twice is kept as written")

    # L11: a value shaped like a URL or a key is never shown, yet still
    # moves the id (no INCLUDED setting should hold one; names can't promise).
    url = prof.values(SimpleNamespace(**{**every, "gemini_decision_model": "https://x.example/model",
                                         "intake_read_packs": "orient,AIzaFAKEkeyFAKEkey"}))
    other = prof.values(SimpleNamespace(**{**every, "gemini_decision_model": "https://y.example/model",
                                           "intake_read_packs": "orient,AIzaFAKEkeyFAKEkey"}))
    shown_text = json.dumps(url)
    check(url["gemini_decision_model"].startswith(prof.MASKED) and url["intake_read_packs"].startswith(prof.MASKED)
          and "x.example" not in shown_text and "AIza" not in shown_text and prof.id_of(url) != prof.id_of(other),
          "a URL- or key-shaped value is masked in the values, and a change to it still moves the id",
          (url["gemini_decision_model"], url["intake_read_packs"]))
    check(not any(isinstance(v, str) and v.startswith(prof.MASKED) for v in prof.values(config.Settings()).values()),
          "... no default value is masked")

    env = {**os.environ, "GEMINI_API_KEY": FAKE_KEY,
           "TELEGRAM_BOT_TOKEN": "1234567890:AAfaketokenfaketokenfaketokenfake1",
           "CATALOGUE_WORKER_TOKEN": "worker-token-never-shown", "TWILIO_AUTH_TOKEN": "twilio-never-shown"}
    env.pop(prof.RELEASE_ENV, None)
    r = subprocess.run([sys.executable, "-m", "app.ai.profile"], cwd=str(ROOT), env=env, capture_output=True,
                       text=True, timeout=120)
    check(r.returncode == 0 and r.stdout.strip() == plain and len(r.stdout.strip().splitlines()) == 1,
          "python -m app.ai.profile prints the id alone, one line (what infra/deploy.sh records)", r.stdout + r.stderr)
    r = subprocess.run([sys.executable, "-m", "app.ai.profile", "--json"], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, timeout=120)
    shown = json.loads(r.stdout) if r.returncode == 0 else {}
    check(shown.get("id") == plain and list(shown.get("values") or {}) == sorted(prof.INCLUDED)
          and shown.get("lane") == "prod" and shown.get("release") == "unknown",
          "--json prints the id, the values, the lane and the release", r.stdout[:300] + r.stderr)
    check(all(s not in r.stdout + r.stderr for s in (FAKE_KEY, "faketoken", "worker-token-never-shown",
                                                     "twilio-never-shown")),
          "... and never a key or a token")


def classification() -> None:
    from app import config
    from app.ai import profile as prof

    names = set(config.Settings.model_fields)
    inc, exc = set(prof.INCLUDED), set(prof.EXCLUDED)
    # INCLUDED_WHEN_ON: in the profile once on (scripts/test_l1_switch.py
    # checks off keeps the id and on moves it).
    when_on = set(getattr(prof, "INCLUDED_WHEN_ON", {}))
    check(not when_on & (inc | exc) and not when_on - names
          and all(getattr(config.Settings(), n) == off for n, off in getattr(prof, "INCLUDED_WHEN_ON", {}).items()),
          "INCLUDED_WHEN_ON: settings of their own, each off by default", sorted(when_on))
    unclassified = sorted(names - inc - exc - when_on)
    check(not unclassified,
          "every setting is in app/ai/profile.py's INCLUDED (it can change what the AI finds or suggests) or EXCLUDED "
          "(with the reason it can't): put each new one in one of them", unclassified)
    check(not inc & exc, "none in both", sorted(inc & exc))
    retired = set(getattr(prof, "RETIRED", {}))
    check(not (inc | exc) - names - retired, "no stale name in either (bar RETIRED's)", sorted((inc | exc) - names - retired))
    check(retired <= inc and not retired & names and not retired & exc,
          "RETIRED: INCLUDED names whose settings are gone", sorted(retired))
    check(len(prof.INCLUDED) == len(inc), "INCLUDED names each setting once")
    check(all(isinstance(r, str) and r.strip() for r in prof.EXCLUDED.values()), "every EXCLUDED one says why")
    unsafe = {"key", "token", "secret", "password", "pass", "url", "dir", "path", "sid"}
    risky = sorted(n for n in inc | when_on if unsafe & set(n.split("_")))
    # Names only; a value shaped like a URL or a key is masked (section 1).
    check(not risky, "nothing key-, token-, secret-, URL- or folder-named is INCLUDED (or INCLUDED_WHEN_ON)", risky)
    for name in ("intake_sorter_hints", "intake_intact_rule", "gemini_model_chain", "gemini_thinking_level_read",
                 "gemini_image_resolution", "gemini_image_resolution_main_read", "intake_check_mode", "intake_links"):
        check(name in inc, f"{name} is in the profile")


def call_hashes() -> None:
    for label, values in (("defaults", {}), ("switches on", SWITCHES_ON)):
        with Settings(**values):
            for name, fn in calls(label == "switches on").items():
                requests, bodies, tried = run_call(fn)
                sent_tries = [a for a in tried if a.get("outcome") != "day_spent"]
                if name == "decision":
                    want = [runs.json_sha(b["questions"]) for b in bodies]
                    check(bodies and [a.get("prompt_sha") for a in sent_tries] == want
                          and not any("schema_sha" in a for a in sent_tries),
                          f"{label}: {name}: each try carries the hash of the questions it sent, no schema hash",
                          sent_tries)
                    continue
                want = [(runs.text_sha(r["system_instruction"]), runs.json_sha(r["response_format"]["schema"]))
                        for r in requests]
                got = [(a.get("prompt_sha"), a.get("schema_sha")) for a in sent_tries]
                check(requests and got == want and all(re.fullmatch(r"[0-9a-f]{8}", h) for pair in got for h in pair),
                      f"{label}: {name}: each try carries prompt_sha / schema_sha of exactly what it sent", (got, want))
    with Settings(**SWITCHES_ON):
        requests, _, tried = run_call(calls(True)["read"])
    note = extraction.ZOOM_NOTE
    check(requests and requests[0]["system_instruction"].endswith(note)
          and tried[0]["prompt_sha"] == runs.text_sha(requests[0]["system_instruction"])
          and tried[0]["prompt_sha"] != runs.text_sha(requests[0]["system_instruction"][:-len(note) - 1]),
          "a try with tools hashes its system prompt with the zoom note it was sent")
    _, _, tried = run_call(calls(False)["read"])
    check(tried and "prompt" not in tried[0] and tried[0].get("prompt_sha"),
          "at the defaults no pack is named, so no prompt tag (as before) -- but the hash is there")
    # A chain that fails on every model: each try sent still carries the
    # hashes of what it sent (the failed run's stamp: section 4).
    attempts = runs.Attempts()
    with _lock:
        REQUESTS.clear()
    with Settings(gemini_model_chain="fake-strong,fake-strong-2"):
        FAIL["on"] = True
        try:
            with runs.collecting(attempts):
                calls(False)["read"](attempts)
        except Exception:
            pass
        finally:
            FAIL["on"] = False
    with _lock:
        sent_now = list(REQUESTS)
    tried = [a for a in attempts.snapshot() if a.get("outcome") != "day_spent"]
    want = [(runs.text_sha(r["system_instruction"]), runs.json_sha(r["response_format"]["schema"])) for r in sent_now]
    check({r["model"] for r in sent_now} == {"fake-strong", "fake-strong-2"}
          and [(a.get("prompt_sha"), a.get("schema_sha")) for a in tried] == want
          and not any(a.get("outcome") == "ok" for a in tried),
          "a chain that fails on every model: each try sent carries prompt_sha / schema_sha all the same",
          (tried, want))


def _db():
    from app.reports.db import SessionLocal

    return SessionLocal()


def stamps() -> None:
    from app.ai.profile import profile_id
    from app.reports import knowledge
    from app.reports.db import init_db
    from app.reports.models import AiRun

    init_db()
    rid = "dp-case-1"
    kinds = {"sort": calls(False)["sort"], "read": calls(False)["read"], "read_zones": calls(False)["zone_rear"],
             "second_look": calls(False)["second_look"], "check": calls(False)["check"],
             "link_check": calls(False)["link"]}
    want: dict[str, list[str]] = {}
    for kind, fn in kinds.items():
        with runs.recorded(rid, kind, ACTOR) as run:
            REQUESTS.clear()
            fn(run.attempts)
            sent_now = list(REQUESTS)
        want[kind] = sorted({f"{runs.text_sha(r['system_instruction'])}/{runs.json_sha(r['response_format']['schema'])}"
                             for r in sent_now})
    db = _db()
    try:
        rows = {r.kind: r for r in db.query(AiRun).filter(AiRun.report_id == rid)}
        check(all(r.knowledge.get("profile") == profile_id() for r in rows.values()),
              "every AiRun row's knowledge names the profile it ran under", {k: r.knowledge for k, r in rows.items()})
        check(all(rows[k].knowledge.get("prompts") == {k: want[k]} for k in kinds),
              "... and its own kind's prompt/schema hashes", {k: rows[k].knowledge.get("prompts") for k in kinds})
        check(all(r.knowledge.get("lane") == "prod" and r.knowledge.get("release") == "unknown"
                  for r in rows.values()),
              "... with the lane and the release beside it (no CARLINK_RELEASE here: unknown)",
              {k: (r.knowledge.get("lane"), r.knowledge.get("release")) for k, r in rows.items()})
        stamp = knowledge.case_stamp(db, rid)
    finally:
        db.close()
    check(stamp.get("profile") == profile_id() and stamp.get("prompts") == {
        k: want[k] for k in knowledge.DRAFT_KINDS if k in want}
        and stamp.get("lane") == "prod" and stamp.get("release") == "unknown",
        "the case's stamp: the reading run's profile, lane and release, and every step's hashes (DRAFT_KINDS "
        "order)", stamp)
    check({k: stamp[k] for k in knowledge.KEYS} == {"library": None, "links": None, "car_map": None, "prompt": "v1",
                                                     "models": ["fake-strong"]},
          "... its step-2B keys as before", stamp)

    # A switch changed, on a new release in the staging lane: the next
    # reading's run says so, and the case's stamp follows the newest reading.
    os.environ["CARLINK_RELEASE"] = "feedc0ffee12"
    try:
        with Settings(intake_sorter_hints="on", gemini_quota_lane="staging"):
            changed = profile_id()
            with runs.recorded(rid, "read", ACTOR) as run:
                calls(False)["read"](run.attempts)
    finally:
        os.environ.pop("CARLINK_RELEASE", None)
    db = _db()
    try:
        stamp = knowledge.case_stamp(db, rid)
    finally:
        db.close()
    check(stamp.get("profile") == changed and changed != profile_id(),
          "a switch changed (Round 1's sorter hints): the newest reading's run, and the case, carry the new profile",
          stamp.get("profile"))
    check(stamp.get("lane") == "staging" and stamp.get("release") == "feedc0ffee12",
          "... and that run's lane and release (CARLINK_RELEASE)", stamp)

    # A failed run: the hashes of the tries it sent.
    FAIL["on"] = True
    try:
        with runs.recorded("dp-case-2", "read", ACTOR):
            calls(False)["read"](None)
    except Exception:
        pass
    finally:
        FAIL["on"] = False
    db = _db()
    try:
        failed = db.query(AiRun).filter(AiRun.report_id == "dp-case-2").one()
    finally:
        db.close()
    check(failed.status == "failed" and failed.knowledge.get("prompts", {}).get("read")
          and all(a.get("prompt_sha") for a in failed.attempts),
          "a failed run keeps the hashes of the tries it sent", failed.knowledge)

    old = {"library": None, "links": "L1:abc", "car_map": None, "prompt": "v1", "models": ["m"]}
    check(knowledge.clean(old) == old, "a stamp from before C1 reads back as it was (no new key)")
    check(knowledge.clean({**old, "profile": "0123456789ab", "lane": " staging ", "release": 7,
                           "prompts": {"read": ["aa/bb", 3], "x": "y", 4: ["z"]}})
          == {**old, "profile": "0123456789ab", "lane": "staging", "prompts": {"read": ["aa/bb"]}},
          "profile, lane, release and prompts are kept, short strings only")
    check(knowledge.sent_prompts([{"outcome": "day_spent"}]) == [] and knowledge.sent_prompts(
        [{"outcome": "error", "prompt_sha": "aa", "schema_sha": "bb"}, {"outcome": "ok", "prompt_sha": "cc"}])
        == ["cc/-"], "sent_prompts: the answering tries', '-' for no schema; none when nothing was sent")


def _signed_case(rid: str, profile_runs: bool = True) -> None:
    from app.reports.models import Report

    item = {"part": "Rear Bumper", "condition": "Dented", "condition_tokens": ["Dented"], "remarks": "Replace"}
    data = {"vehicle_info": {"make": "Honda", "model": "Civic"}, "damage_summary": [item],
            "damaged_parts": ["Rear Bumper"],
            "sign_off": {"status": "Signed Off", "signature_date": "2026-11-29T03:00:00+00:00"}}
    db = _db()
    try:
        db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="Signed Off", data=data,
                      photo_paths=[], ai_draft={"damage_summary": [dict(item)], "damaged_parts": ["Rear Bumper"]}))
        db.commit()
    finally:
        db.close()
    if profile_runs:
        with runs.recorded(rid, "read", ACTOR) as run:
            calls(False)["read"](run.attempts)


def records() -> None:
    from app.ai.profile import profile_id
    from app.reports import accuracy, knowledge, observations
    from app.reports.models import AiAccuracy, PartObservation

    rid = "dp-signed-1"
    _signed_case(rid)
    db = _db()
    try:
        accuracy.record(db, rid)
        observations.capture(db, rid)
        row = db.get(AiAccuracy, rid)
        obs = db.query(PartObservation).filter(PartObservation.report_id == rid).all()
        stamp = knowledge.case_stamp(db, rid)
    finally:
        db.close()
    check(row is not None and row.knowledge == stamp and row.knowledge.get("profile") == profile_id(),
          "the AI-accuracy row written at sign-off keeps the case's stamp, with its profile",
          row.knowledge if row else None)
    check(obs and all((o.knowledge or {}).get("profile") == profile_id() and (o.knowledge or {}).get("prompts")
                      for o in obs), "the part observations keep the profile and the prompt hashes",
          [o.knowledge for o in obs])


def pages() -> None:
    from fastapi.testclient import TestClient

    from app.ai import profile as prof
    from app.api import ai_accuracy as acc_api
    from app.api.main import app
    from app.reports.models import AiAccuracy, Report
    from auth_helpers import sign_in

    _signed_case("dp-old", profile_runs=False)
    _signed_case("dp-other", profile_runs=False)
    db = _db()
    try:
        signed = datetime(2026, 11, 20, tzinfo=timezone.utc).replace(tzinfo=None)
        db.add(AiAccuracy(report_id="dp-old", signed_off_at=signed, models=["m"], metrics={}, version=3,
                          knowledge=None))
        db.add(AiAccuracy(report_id="dp-other", signed_off_at=signed.replace(day=25), models=["m"], metrics={},
                          version=3, knowledge={"profile": "abcdefabcdef", "models": ["m"]}))
        db.commit()
        assert db.get(Report, "dp-signed-1") is not None
    finally:
        db.close()
    secrets = {"gemini_api_key": FAKE_KEY, "telegram_bot_token": "1234567890:AAfaketokenfaketokenfaketokenfake1",
               "catalogue_worker_token": "worker-token-never-shown"}
    with Settings(**secrets), TestClient(app) as client:
        sign_in(client, role="admin")
        info = client.get("/system/info")
        shown = info.json().get("detection_profile") if info.status_code == 200 else None
        check(shown == prof.profile(), "GET /system/info shows the profile: its id and every setting's value", shown)
        check(all(v not in info.text for v in secrets.values()), "... and no key or token anywhere in it")
        r = client.get("/admin/ai-accuracy")
        body = r.json() if r.status_code == 200 else {}
        groups = {g["profile"]: g for g in body.get("profiles") or []}
        by_case = {c["report_id"]: c.get("profile") for c in body.get("cases") or []}
        now = prof.profile_id()
        check(r.status_code == 200 and by_case == {"dp-signed-1": now, "dp-other": "abcdefabcdef", "dp-old": None},
              "GET /admin/ai-accuracy: each case's profile (none for a row from before)", by_case)
        check(set(groups) == {now, "abcdefabcdef", None} and all(g["cases"] == 1 for g in groups.values())
              and [g["profile"] for g in body["profiles"]][0] == now and body.get("profile_now") == now
              and body.get("profile") is None and "rates" in groups[now],
              "... the sums per profile, the most recently used first, and the running profile", body.get("profiles"))
        # M1/M2: one profile can read with other models (the staging lane),
        # so each group names its reading models, lanes and releases.
        check(set(groups) == {now, "abcdefabcdef", None}
              and (groups[now]["models"], groups[now]["lanes"], groups[now]["releases"])
              == ([{"model": "fake-strong", "cases": 1}], ["prod"], ["unknown"])
              and (groups["abcdefabcdef"]["models"], groups["abcdefabcdef"]["lanes"],
                   groups["abcdefabcdef"]["releases"]) == ([{"model": "m", "cases": 1}], [], [])
              and {c["report_id"]: (c.get("lane"), c.get("release")) for c in body["cases"]}
              == {"dp-signed-1": ("prod", "unknown"), "dp-other": (None, None), "dp-old": (None, None)},
              "... each group with its reading models (and how many cases), lanes and releases; each case its own",
              body.get("profiles"))
        one = client.get(f"/admin/ai-accuracy?profile={now}").json()
        check([c["report_id"] for c in one["cases"]] == ["dp-signed-1"] and one["totals"]["cases"] == 1
              and one["profile"] == now and len(one["profiles"]) == 3,
              "?profile=<id>: that profile's cases and sums; the list of profiles stays whole", one.get("cases"))
        none = client.get("/admin/ai-accuracy?profile=none").json()
        check([c["report_id"] for c in none["cases"]] == ["dp-old"], "?profile=none: the cases from before C1")
        check(client.get("/admin/ai-accuracy?profile=x;drop").status_code == 400, "?profile= that isn't an id: 400")
        # L6: the profile is picked in the database, before the cap on
        # cases: with a cap of 1, the newest case is another profile's, and
        # the older profile's case is still found.
        old_cap = acc_api.MAX_CASES
        acc_api.MAX_CASES = 1
        try:
            capped = {p: [c["report_id"] for c in client.get(f"/admin/ai-accuracy{q}").json()["cases"]]
                      for p, q in (("all", ""), ("other", "?profile=abcdefabcdef"), ("none", "?profile=none"))}
        finally:
            acc_api.MAX_CASES = old_cap
        check(capped == {"all": ["dp-signed-1"], "other": ["dp-other"], "none": ["dp-old"]},
              "?profile= picks before the cap: an older profile's cases are found past the newest ones", capped)


def old_database() -> None:
    """M4: production's path -- an ai_accuracy table from before C1 (no
    knowledge column) with a row written then; start-up (init_db) adds the
    column; the old rows read back with no stamp, listed under no profile.
    Runs after 4c: dropping the column takes every row's stamp with it."""
    from fastapi.testclient import TestClient
    from sqlalchemy import inspect, text

    from app.api.main import app
    from app.reports import db as db_module
    from app.reports.models import AiAccuracy
    from auth_helpers import sign_in

    check(("ai_accuracy", "knowledge", "JSON") in db_module._ADDED_COLUMNS,
          "ai_accuracy.knowledge is in db._ADDED_COLUMNS (added at start-up to a table from before)")
    engine = db_module.engine
    _signed_case("dp-before-c1", profile_runs=False)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE ai_accuracy DROP COLUMN knowledge"))
        # Written as the code before C1 wrote it: no knowledge column at all.
        conn.execute(text(
            "INSERT INTO ai_accuracy (report_id, signed_off_at, models, metrics, version, computed_at) VALUES "
            "('dp-before-c1', '2026-11-18 03:00:00.000000', '[\"m-old\"]', '{}', 3, '2026-11-18 03:00:00.000000')"))
    gone = "knowledge" not in {c["name"] for c in inspect(engine).get_columns("ai_accuracy")}
    db_module.init_db()
    back = "knowledge" in {c["name"] for c in inspect(engine).get_columns("ai_accuracy")}
    check(gone and back, "an ai_accuracy table without the column: init_db adds it", (gone, back))
    db = _db()
    try:
        row = db.get(AiAccuracy, "dp-before-c1")
        rows = db.query(AiAccuracy).count()
    finally:
        db.close()
    check(row is not None and row.knowledge is None and row.models == ["m-old"],
          "... the row written before it reads back, with no stamp", row and row.knowledge)
    with TestClient(app) as client:
        sign_in(client, role="admin")
        body = client.get("/admin/ai-accuracy").json()
        none = client.get("/admin/ai-accuracy?profile=none").json()
    by_case = {c["report_id"]: c.get("profile") for c in body.get("cases") or []}
    groups = {g["profile"]: g["cases"] for g in body.get("profiles") or []}
    check("dp-before-c1" in by_case and set(by_case.values()) == {None} and groups == {None: rows},
          "GET /admin/ai-accuracy lists it under no profile (and every other row, whose stamp went with the column)",
          (by_case, groups))
    check("dp-before-c1" in [c["report_id"] for c in none.get("cases") or []] and len(none["cases"]) == rows,
          "... and ?profile=none finds them all", none.get("cases"))


def byte_for_byte() -> None:
    got = snapshot()
    check(set(got) == set(GOLDEN), "every call of the snapshot has a golden", sorted(set(got) ^ set(GOLDEN)))
    for name in sorted(got):
        check(got[name] == GOLDEN.get(name), f"{name}: the request is byte for byte origin/master's", got[name])


def main() -> int:
    for name, fn in (
        ("1. the profile: deterministic, made of the INCLUDED names only; lane and release beside it", profile_ids),
        ("2. the classification guard", classification),
        ("3. prompt and schema hashes on every kind of call", call_hashes),
        ("4. the stamps: AI runs, the case", stamps),
        ("4b. the AI-accuracy row and the part observations", records),
        ("4c. System info and the AI-accuracy page", pages),
        ("4d. an old database: ai_accuracy.knowledge added, old rows read as no profile", old_database),
        ("5. the requests byte for byte as origin/master's", byte_for_byte),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    if GOLDEN_MODE:
        print(json.dumps(snapshot(), indent=4, sort_keys=True))
        sys.exit(0)
    sys.exit(main())
