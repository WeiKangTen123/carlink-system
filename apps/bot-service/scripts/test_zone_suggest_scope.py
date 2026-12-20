"""The zone-only suggestions' scope (settings.intake_zone_suggest_scope;
app/intake/zone_scope.py; detection map 13 Dec 2026, 1.5) -- offline:
Gemini is a fake, made-up cases only, no AI call.

    python scripts/test_zone_suggest_scope.py

  0. the switch: "all" by default; "impact" taken (any case), blank is
     "all", a typo stops the app; passed through docker-compose.prod.yml
     once, in the block both containers share, blank (= "all"); "all" in
     staging.env.example.
  1. the rule: the impact zones (every "zone:..." in the list's found_by);
     a zone suggestion inside, outside, or with no impact area at all
     (kept); link, sorter, other-side and kit suggestions, an E11 wrong-end
     note and one naming no zone read never judged; the suggestions kept
     are the same objects, in order; the inputs never changed; the record
     keeps no photo and no reason; the side resolver dropping (or moving)
     a placed duplicate would shrink the area -- why the rule takes the
     list as drafted.
  2. the pipeline end to end (pipeline._read, the fake's reads): "all"
     unset and set give the same stored draft, AI draft and suggestions,
     byte for byte, without the rule being called at all (it is made to
     raise); "impact" drops only the other-area zone suggestion -- the list,
     the other suggestions and everything else as with "all" -- and keeps
     its decision in ai_draft["zone_scope"]; no impact area: every zone
     suggestion kept; no zone read answered; single mode; a re-read (an
     open dropped one gone, a dismissed one kept as decided); the impact
     area taken before the side resolver (it drops an item: its zone read
     still counts); added, then re-read (the person's add stands, decided,
     as at "all").
  3. the detection profile: off ("all", unset or set) the id and values as
     before; "impact" a new id whose values gain only this switch, last.
  4. the benchmark: ai_settings records it only while it acts; each
     dropped one judged after everything the run shows (the review's 1a-c:
     a linked part with links "on", a shown twin, a sorter's find --
     still_shown; listed, joined, past the cap -- "all" would not offer it
     either), the cap and order the second look's; the metrics; --rescore
     judges again; the harness keeps every option B run's impact zones
     (zone_impact), the live record's own.
  5. the replay (scripts/bench/replay_zone_scope.py, in its own process):
     the counts on two small made-up result files, live and replayed runs
     apart ("all" runs replayed on zone_impact, or the list for an older
     file, still shown only with links "on"; an "impact" run read from its
     record, what "all" would not offer left out, a disagreement caught),
     no case name or part in its output, the same rule object as the
     pipeline's, the guard, a bad file refused.

"all" against TODAY's code: with the rule never called (section 2) the
pipeline is the code before it; scripts/test_prod_profile_unchanged.py
(PRODUCTION and DEFAULTS against master's golden hashes) and
scripts/test_enh_wave2.py section 1 pin the same stored data end to end.
"""
import copy
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="zone-scope-test-")
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")):
        os.environ.pop(_name, None)
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-zone-scope-key"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["MIN_FREE_DISK_GB"] = "0"

import app.ai.structured as structured  # noqa: E402

REQUESTS: list[dict] = []
_requests_lock = threading.Lock()


def _labels(parts: list[dict]) -> list[str]:
    return [m.group(1) for part in parts if part.get("type") == "text"
            for m in [re.match(r"Photo (P\d+):$", part["text"])] if m]


def kind_of(kwargs) -> str:
    props = kwargs["response_format"]["schema"].get("properties", {})
    return "zone" if "zone_side_seen" in props else "draft" if "damage_summary" in props else "other"


HANDLERS: dict = {}


class FakeInteractions:
    def create(self, **kwargs):
        with _requests_lock:
            REQUESTS.append(kwargs)
        out = HANDLERS[kind_of(kwargs)](kwargs, _labels(kwargs["input"]))
        return SimpleNamespace(output_text=out if isinstance(out, str) else json.dumps(out),
                               usage=SimpleNamespace(total_input_tokens=1000, total_output_tokens=100))


structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions())
structured.acquire = lambda key=None: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

from PIL import Image  # noqa: E402

import benchmark_intake as bench  # noqa: E402
from app import config  # noqa: E402
from app.ai import profile  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import pipeline, zone_scope  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import IntakePhoto, IntakeSession, Report  # noqa: E402

REPLAY = ROOT / "scripts" / "bench" / "replay_zone_scope.py"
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
        FAILURES.append((name, f"crashed: {type(exc).__name__}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


class Settings:
    """Sets settings for a block and puts them back."""

    def __init__(self, **values):
        self.values = values

    def __enter__(self):
        self.old = {k: getattr(settings, k) for k in self.values}
        for k, v in self.values.items():
            setattr(settings, k, v)

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(settings, k, v)


# ============================== 0. the switch
def the_switch() -> None:
    check(config.Settings().intake_zone_suggest_scope == "all" and settings.intake_zone_suggest_scope == "all",
          "the default is \"all\" (today's), and this process runs at it")
    taken = {value: config.Settings(intake_zone_suggest_scope=value).intake_zone_suggest_scope
             for value in ("all", "impact", " IMPACT ", "All", "")}
    check(taken == {"all": "all", "impact": "impact", " IMPACT ": "impact", "All": "all", "": "all"},
          "\"all\" and \"impact\" taken in any case; blank is \"all\"", taken)
    refused = []
    for bad in ("impacts", "on", "off", "area", "zone"):
        try:
            config.Settings(intake_zone_suggest_scope=bad)
            refused.append(bad)
        except Exception:
            pass
    check(not refused, "a typo stops the app at start-up", refused)
    check(config.ZONE_SUGGEST_SCOPES == ("all", "impact") and zone_scope.scope() == zone_scope.SCOPE_ALL,
          "the choices, \"all\" first; zone_scope.scope() reads it")
    check(zone_scope.scope(SimpleNamespace(intake_zone_suggest_scope="impact")) == "impact"
          and zone_scope.scope(SimpleNamespace(intake_zone_suggest_scope="junk")) == "all"
          and zone_scope.scope(SimpleNamespace()) == "all",
          "scope(): \"impact\" as set, anything else \"all\"")
    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    anchor, services = compose.index("x-bot-service: &bot-service"), compose.index("\nservices:")
    want = "    - INTAKE_ZONE_SUGGEST_SCOPE=${INTAKE_ZONE_SUGGEST_SCOPE:-}"
    lines = [ln for ln in compose.splitlines() if "INTAKE_ZONE_SUGGEST_SCOPE" in ln and not ln.strip().startswith("#")]
    at = compose.find("- INTAKE_ZONE_SUGGEST_SCOPE=")
    check(lines == [want] and anchor < at < services,
          "docker-compose.prod.yml: once, in the shared x-bot-service block, blank (config's \"all\")", lines)
    staging = (REPO / "infra" / "staging.env.example").read_text(encoding="utf-8")
    check(re.findall(r"^INTAKE_ZONE_SUGGEST_SCOPE=.*$", staging, re.M) == ["INTAKE_ZONE_SUGGEST_SCOPE=all"],
          "staging.env.example: \"all\" (off) until a staging benchmark arm measures it")


# ============================== 1. the rule
def zsug(part: str, *reads: str, source: str = "zone", **extra) -> dict:
    return {"key": part, "part": part, "source": source, "found_by": list(reads), "confidence": "Medium",
            "photo_reference": "@made-up-photo", "reason": "made-up reason", "evidence": [{"photo": "@made-up-photo"}],
            **extra}


def listed(part: str, *reads: str) -> dict:
    return {"part": part, "found_by": ["overall", *reads], "photo_reference": "@made-up-photo"}


def the_rule() -> None:
    items = [listed("Rear Bumper", "zone:rear"), listed("Boot Lid", "zone:rear", "zone:close"), listed("Bonnet"),
             "not an item", {"part": "Odd", "found_by": None}]
    check(zone_scope.impact_zones(items) == {"zone:rear", "zone:close"},
          "impact zones: every zone read in the list's found_by (overall and junk left out)")
    check(zone_scope.impact_zones([]) == set() and zone_scope.impact_zones(None) == set()
          and zone_scope.impact_zones([listed("Bonnet")]) == set(), "no list, or no zone read on it: none")
    impact = {"zone:rear"}
    cases = {
        "inside": (zsug("Boot Lid Lock", "zone:rear"), zone_scope.INSIDE),
        "inside, two reads": (zsug("Tail Lamp", "zone:left", "zone:rear"), zone_scope.INSIDE),
        "outside": (zsug("Left Front Door", "zone:left"), zone_scope.OUTSIDE),
        "link": (zsug("Rear Bumper Beam", "zone:left", source="link"), None),
        "sorter": (zsug("Left Mirror", "sorter_seen", source="sorter"), None),
        "other side": (zsug("Tail Lamp (side undetermined)", "zone:left", source="other_side"), None),
        "kit": (zsug("Front Bumper", source="kit"), None),
        "wrong-end note": (zsug("Headlamp", "zone:left", wrong_end_note="The rear read thought..."), None),
        "no zone read": (zsug("Bonnet", "overall"), None),
        "no found_by": ({"part": "Bonnet", "source": "zone"}, None),
    }
    got = {name: zone_scope.scope_verdict(s, impact) for name, (s, _) in cases.items()}
    check(got == {name: want for name, (_, want) in cases.items()},
          "verdicts: zone suggestions by area; link, sorter, other-side, kit, wrong-end and unplaced never judged",
          got)
    check(zone_scope.scope_verdict(zsug("Left Front Door", "zone:left"), set()) == zone_scope.NO_IMPACT
          and zone_scope.scope_verdict(zsug("Link", "zone:left", source="link"), set()) is None
          and zone_scope.scope_verdict("junk", impact) is None,
          "no impact area: a zone suggestion is NO_IMPACT (kept); others still not judged")

    suggestions = [s for s, _ in cases.values()]
    before_s, before_l = copy.deepcopy(suggestions), copy.deepcopy(items)
    kept, record = zone_scope.scope_suggestions(suggestions, items)
    dropped = [s for s in suggestions if all(s is not k for k in kept)]
    check([s["part"] for s in dropped] == ["Left Front Door"] and all(any(s is k for k in kept) for s in suggestions
                                                                     if s["part"] != "Left Front Door")
          and [s["part"] for s in kept] == [s["part"] for s in suggestions if s["part"] != "Left Front Door"],
          "\"impact\" drops only the other-area zone suggestion; the rest are the same objects, in order",
          [s["part"] for s in kept])
    check(suggestions == before_s and items == before_l, "the inputs are not changed")
    check(record == {"scope": "impact", "impact": ["zone:close", "zone:rear"], "inside": 2, "no_impact": 0,
                     "outside": 1, "dropped": [{"part": "Left Front Door", "key": "Left Front Door",
                                                "confidence": "Medium", "found_by": ["zone:left"],
                                                "verdict": "outside"}]},
          "the record: scope, impact zones (sorted), the counts, each dropped one", record)
    text = json.dumps(record)
    check("@made-up-photo" not in text and "made-up reason" not in text and "evidence" not in text,
          "the record keeps no photo, no reason, no evidence")
    kept_none, record_none = zone_scope.scope_suggestions(suggestions, [listed("Bonnet")])
    check(len(kept_none) == len(suggestions) and record_none["impact"] == [] and record_none["outside"] == 0
          and record_none["no_impact"] == 3 and record_none["dropped"] == [],
          "no impact area: every suggestion kept, the zone ones counted NO_IMPACT", record_none)
    kept_empty, record_empty = zone_scope.scope_suggestions([], [])
    check(kept_empty == [] and record_empty == {"scope": "impact", "impact": [], "inside": 0, "no_impact": 0,
                                                "outside": 0, "dropped": []},
          "no suggestion at all (no zone read answered): an empty record", record_empty)

    # Why the impact area is the list as drafted (the review's probe): the
    # side resolver drops a placed "(side undetermined)" duplicate -- or,
    # with F3, moves it to an "other side?" suggestion -- and with it the
    # only zone read that found a listed part.
    areas = [("p1", "rear"), ("p2", "rear-left"), ("p3", "rear")]
    drafted = [{"part": "Left Tail Lamp", "photo_reference": "@p2", "found_by": ["overall"], "seen_in": ["@p2"]},
               {"part": "Tail Lamp (side undetermined)", "photo_reference": "@p2", "found_by": ["overall", "zone:rear"],
                "seen_in": ["@p2"]}]
    resolved = pipeline.resolve_sides(copy.deepcopy(drafted), areas)
    moved: list[dict] = []
    resolved_f3 = pipeline.resolve_sides(copy.deepcopy(drafted), areas, other_side=moved)
    check(zone_scope.impact_zones(drafted) == {"zone:rear"} and [i["part"] for i in resolved] == ["Left Tail Lamp"]
          and zone_scope.impact_zones(resolved) == set() and zone_scope.impact_zones(resolved_f3) == set(),
          "the side resolver drops the placed duplicate (or moves it, F3): after it the impact area {zone:rear} "
          "would be gone -- so the rule takes the list as drafted", ([i["part"] for i in resolved], moved))


# ============================== 2. the pipeline
def jpeg(i: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (30 * i % 256, 90, (180 - 12 * i) % 256)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


# P01 rear overview, P02 / P03 rear damage, P04 a left close-up.
CASE = [("overview", "rear", None, False), ("damage", "rear-left", "Left Tail Lamp", True),
        ("damage", "rear", "Rear Bumper", True), ("damage", "left", "Left Rear Door", True)]


def make_case(rid: str) -> None:
    folder = Path(_tmp, "photos", rid)
    folder.mkdir(parents=True)
    db = SessionLocal()
    try:
        db.add(Report(id=rid, status="intake", channel="dashboard", reporter_chat_id="test",
                      data={"description": "", "category": [], "damage_summary": []}))
        db.add(IntakeSession(report_id=rid, stage="reading", reporter_notes="Hit from behind."))
        for i, (kind, area, part, damage) in enumerate(CASE):
            path = folder / f"IMG_{i:02d}.jpg"
            path.write_bytes(jpeg(i))
            db.add(IntakePhoto(id=f"{rid}-{i}", report_id=rid, position=i, original_name=path.name, path=str(path),
                               sha256=f"{rid}{i}", kind=kind, area=area, part=part, shows_damage=damage,
                               quality="good"))
        db.commit()
    finally:
        db.close()


def saved(rid: str) -> dict:
    db = SessionLocal()
    try:
        return {"data": copy.deepcopy(db.get(Report, rid).data),
                "ai_draft": copy.deepcopy(db.get(IntakeSession, rid).ai_draft)}
    finally:
        db.close()


def same_text(got: dict, rid: str) -> str:
    """A stored case as text, its id written one way (two cases compare)."""
    return json.dumps(got, sort_keys=True, default=str).replace(rid, "RID")


def draft_answer(kwargs, labels):
    return {"description": "Hit at the rear.", "category": ["Vehicle Collision or Damage"],
            "damage_summary": [{"part": "Left Tail Lamp", "photo_reference": "P02", "ai_confidence": "High"},
                               {"part": "Rear Bumper", "photo_reference": "P03", "ai_confidence": "High"}],
            "vehicle_info": {"make": "Gammamotors", "model": "Testa"}}


def zone_answer(kwargs, labels):
    """The rear zone agrees on the Rear Bumper (so "zone:rear" is the impact
    area) and alone finds the Boot Lid; the left zone alone finds the rear
    door (no listed part of its own: outside)."""
    if "P04" in labels:
        return {"zone_side_seen": "left", "checked_intact": [],
                "damage": [{"photo_reference": "P04", "part": "Rear Door", "ai_confidence": "Medium"}]}
    return {"zone_side_seen": "rear", "checked_intact": [],
            "damage": [{"photo_reference": "P03", "part": "Rear Bumper", "ai_confidence": "High"},
                       {"photo_reference": "P03", "part": "Boot Lid", "ai_confidence": "Medium"}]}


def zone_answer_no_overlap(kwargs, labels):
    """No zone read finds a part the overall reading listed: no impact area."""
    if "P04" in labels:
        return {"zone_side_seen": "left", "checked_intact": [],
                "damage": [{"photo_reference": "P04", "part": "Rear Door", "ai_confidence": "Medium"}]}
    return {"zone_side_seen": "rear", "checked_intact": [],
            "damage": [{"photo_reference": "P03", "part": "Boot Lid", "ai_confidence": "Medium"}]}


ZONES = dict(intake_read_mode="zones", intake_zone_only="suggest")


def read(rid: str, kind: str = "read", **values) -> dict:
    with Settings(**{**ZONES, **values}):
        if kind == "read":
            make_case(rid)
        pipeline._read(rid, AiActor.cli(), kind=kind)
    return saved(rid)


def items_of(got: dict) -> list[str]:
    return [it["part"] for it in (got["data"].get("second_look") or {}).get("items") or []]


def zone_parts(got: dict) -> list[str]:
    return [it["part"] for it in got["ai_draft"].get("zone_suggestions") or []]


def without(got: dict, rid: str, *ai_keys: str) -> dict:
    """The stored case without the scope's own marks: the AI draft's
    zone_suggestions / zone_scope and the suggestions' items."""
    out = json.loads(same_text(got, rid))
    for key in ai_keys:
        out["ai_draft"].pop(key, None)
    (out["data"].get("second_look") or {}).pop("items", None)
    return out


def the_pipeline() -> None:
    init_db()
    HANDLERS.update(draft=draft_answer, zone=zone_answer)
    real_rule = zone_scope.scope_suggestions
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        raise AssertionError("the rule ran at \"all\"")

    zone_scope.scope_suggestions = boom
    try:
        unset = read("zs-unset")
        explicit = read("zs-all", intake_zone_suggest_scope="all")
    finally:
        zone_scope.scope_suggestions = real_rule
    check(not calls, "\"all\" (unset or set): the rule is never called -- the pipeline is the code before it")
    check(same_text(unset, "zs-unset") == same_text(explicit, "zs-all"),
          "\"all\" unset and set: the stored draft, AI draft and suggestions byte for byte the same")
    check(zone_parts(unset) == ["Boot Lid", "Left Rear Door"] and "zone_scope" not in unset["ai_draft"]
          and [it["part"] for it in unset["data"]["damage_summary"]] == ["Left Tail Lamp", "Rear Bumper"],
          "\"all\": both zone-only finds suggested, nothing new kept in the AI draft",
          (zone_parts(unset), sorted(unset["ai_draft"])))
    check(sorted(items_of(unset)) == ["Boot Lid", "Left Rear Door"], "\"all\": both offered", items_of(unset))

    impact = read("zs-impact", intake_zone_suggest_scope="impact")
    check(zone_parts(impact) == ["Boot Lid"] and items_of(impact) == ["Boot Lid"],
          "\"impact\": the left zone's rear door (no listed part of its own) is not offered; the rear zone's "
          "Boot Lid is", (zone_parts(impact), items_of(impact)))
    check(impact["ai_draft"].get("zone_scope") == {
        "scope": "impact", "impact": ["zone:rear"], "inside": 1, "no_impact": 0, "outside": 1,
        "dropped": [{"part": "Left Rear Door", "key": "Left Rear Door", "confidence": "Medium",
                     "found_by": ["zone:left"], "verdict": "outside"}]},
          "the decision kept beside the AI draft (zone_scope), no photo in it", impact["ai_draft"].get("zone_scope"))
    check("zone_scope" not in impact["data"] and "zone_scope" not in (impact["data"].get("second_look") or {}),
          "never in Report.data")
    check(without(impact, "zs-impact", "zone_suggestions", "zone_scope")
          == without(unset, "zs-unset", "zone_suggestions", "zone_scope"),
          "everything else -- the list, the facts, the reads, the second look's record -- as with \"all\"")
    boot = [it for it in impact["data"]["second_look"]["items"] if it["part"] == "Boot Lid"]
    boot_all = [it for it in unset["data"]["second_look"]["items"] if it["part"] == "Boot Lid"]
    check(json.dumps(boot, sort_keys=True).replace("zs-impact", "RID")
          == json.dumps(boot_all, sort_keys=True).replace("zs-unset", "RID"),
          "the Boot Lid suggestion itself is the same as with \"all\"")

    # No impact area: the zone reads agree with no listed part -> all kept.
    HANDLERS["zone"] = zone_answer_no_overlap
    none_all = read("zs-noarea-all")
    none_impact = read("zs-noarea", intake_zone_suggest_scope="impact")
    check(zone_parts(none_impact) == zone_parts(none_all) == ["Boot Lid", "Left Rear Door"]
          and sorted(items_of(none_impact)) == sorted(items_of(none_all)),
          "no impact area (no zone read found a listed part): every zone suggestion kept, as with \"all\"",
          zone_parts(none_impact))
    check(none_impact["ai_draft"].get("zone_scope") == {"scope": "impact", "impact": [], "inside": 0,
                                                        "no_impact": 2, "outside": 0, "dropped": []},
          "... recorded as NO_IMPACT", none_impact["ai_draft"].get("zone_scope"))
    check(without(none_impact, "zs-noarea", "zone_scope") == without(none_all, "zs-noarea-all", "zone_scope"),
          "... and otherwise the same as \"all\"")

    # No zone read answered: no zone suggestion at all.
    HANDLERS["zone"] = lambda kwargs, labels: "not json"
    failed_all = read("zs-failed-all")
    failed = read("zs-failed", intake_zone_suggest_scope="impact")
    check(failed["ai_draft"].get("zone_scope") == {"scope": "impact", "impact": [], "inside": 0, "no_impact": 0,
                                                   "outside": 0, "dropped": []}
          and zone_parts(failed) == [] and [it["part"] for it in failed["data"]["damage_summary"]]
          == ["Left Tail Lamp", "Rear Bumper"],
          "no zone read answered: the overall reading's list, no zone suggestion, an empty record",
          failed["ai_draft"].get("zone_scope"))
    check(without(failed, "zs-failed", "zone_scope") == without(failed_all, "zs-failed-all", "zone_scope"),
          "... otherwise the same as \"all\"")

    # Single mode: no zone read, nothing of the rule.
    HANDLERS["zone"] = zone_answer
    single_all = read("zs-single-all", intake_read_mode="single")
    single = read("zs-single", intake_read_mode="single", intake_zone_suggest_scope="impact")
    check("zone_scope" not in (single["ai_draft"] or {})
          and same_text(single, "zs-single") == same_text(single_all, "zs-single-all"),
          "single mode: nothing recorded, byte for byte as \"all\"")
    # Option B off ("list"): the zone-only finds are on the list; nothing to scope.
    listed_all = read("zs-list-all", intake_zone_only="list")
    listed_impact = read("zs-list", intake_zone_only="list", intake_zone_suggest_scope="impact")
    check("zone_scope" not in listed_impact["ai_draft"]
          and same_text(listed_impact, "zs-list") == same_text(listed_all, "zs-list-all"),
          "intake_zone_only \"list\": nothing to scope, byte for byte as \"all\"")

    # A re-read: read at "all", the person dismisses the rear door; the
    # re-read under "impact" no longer offers it, and it stays decided.
    read("zs-redraft")
    db = SessionLocal()
    try:
        report = db.get(Report, "zs-redraft")
        look = dict(report.data["second_look"])
        look["dismissed"] = ["Left Rear Door"]
        report.data = {**report.data, "second_look": look}
        db.commit()
    finally:
        db.close()
    again = read("zs-redraft", kind="redraft", intake_zone_suggest_scope="impact")
    look = again["data"]["second_look"]
    check(look.get("dismissed") == ["Left Rear Door"]
          and [it["part"] for it in look["items"]] == ["Boot Lid", "Left Rear Door"]
          and zone_parts(again) == ["Boot Lid"] and again["ai_draft"]["zone_scope"]["outside"] == 1,
          "re-read under \"impact\": the dismissed rear door kept as decided (after the open ones), not offered "
          "again; the Boot Lid still open", ([it["part"] for it in look["items"]], look.get("dismissed")))
    read("zs-redraft-open")
    reopen = read("zs-redraft-open", kind="redraft", intake_zone_suggest_scope="impact")
    check(items_of(reopen) == ["Boot Lid"] and reopen["ai_draft"]["zone_scope"]["impact"] == ["zone:rear"],
          "re-read under \"impact\" with nothing decided: the open rear door from the first read is gone; the "
          "impact area is the re-read's own", items_of(reopen))

    # Before the side resolver, not after: here the resolver (wrapped)
    # drops the Rear Bumper -- standing for a duplicate it drops -- and with
    # it the list's only zone read. The impact area stays the list as
    # drafted ({zone:rear}): the Boot Lid inside, the rear door not
    # offered. Taken after the resolver, the area would be empty and both
    # kept (NO_IMPACT).
    real_resolver = pipeline.resolve_sides

    def resolver_drops_bumper(items, *args, **kwargs):
        return [i for i in real_resolver(items, *args, **kwargs) if i.get("part") != "Rear Bumper"]

    pipeline.resolve_sides = resolver_drops_bumper
    try:
        placed = read("zs-before-resolver", intake_zone_suggest_scope="impact")
    finally:
        pipeline.resolve_sides = real_resolver
    record = placed["ai_draft"].get("zone_scope") or {}
    check([it["part"] for it in placed["data"]["damage_summary"]] == ["Left Tail Lamp"]
          and zone_scope.impact_zones(placed["data"]["damage_summary"]) == set()
          and record.get("impact") == ["zone:rear"] and (record.get("inside"), record.get("no_impact"),
                                                         record.get("outside")) == (1, 0, 1)
          and zone_parts(placed) == ["Boot Lid"],
          "the impact area is the list as drafted, before the side resolver: its dropped item's zone read still "
          "counts (after it: no area, both kept)", record)

    # Added, then re-read: a person adds the rear door (a zone suggestion
    # outside the impact area) at "all"; a re-read under "impact" does not
    # offer it again -- it is on the list by their add, which stays, and
    # stays decided ("Show decided", undo) -- just as a re-read at "all".
    from app.reports import suggestions

    person = SimpleNamespace(id="u-made-up", name="Made-up Surveyor", username="madeup")
    for rid in ("zs-added-all", "zs-added"):
        read(rid)
        db = SessionLocal()
        try:
            report = db.get(Report, rid)
            report.data = suggestions.decide(report.data, "Left Rear Door", "add", True, person, "intake").data
            db.commit()
        finally:
            db.close()
    added_all = read("zs-added-all", kind="redraft")
    added = read("zs-added", kind="redraft", intake_zone_suggest_scope="impact")
    door = [it for it in added["data"]["damage_summary"] if it["part"] == "Left Rear Door"]
    look = added["data"]["second_look"]

    def look_text(got: dict, rid: str) -> str:
        return json.dumps({k: v for k, v in got["data"]["second_look"].items() if k != "decisions"},
                          sort_keys=True).replace(rid, "RID")

    check(len(door) == 1 and door[0].get("human_verified")
          and [it["part"] for it in added["data"]["damage_summary"]]
          == [it["part"] for it in added_all["data"]["damage_summary"]]
          and [d["action"] for d in look["decisions"]] == ["added"]
          and look_text(added, "zs-added") == look_text(added_all, "zs-added-all")
          and [it["part"] for it in look["items"]] == ["Boot Lid", "Left Rear Door"],
          "added, then re-read under \"impact\": the added rear door stays on the list once, its decision and "
          "its decided suggestion kept -- the suggestions as a re-read at \"all\"",
          ([it["part"] for it in added["data"]["damage_summary"]], [it["part"] for it in look["items"]]))
    check(zone_parts(added) == ["Boot Lid"] and added["ai_draft"]["zone_scope"]["impact"] == ["zone:rear"]
          and [d["part"] for d in added["ai_draft"]["zone_scope"]["dropped"]] == ["Left Rear Door"],
          "... the re-read's own impact area (the AI's list, not the person's rows): the rear door's zone read "
          "not offered again", added["ai_draft"].get("zone_scope"))

    # A failure in the rule never loses the reading: all offered.
    def broken_rule(*args, **kwargs):
        raise RuntimeError("a made-up failure in the rule (expected in this test)")

    zone_scope.scope_suggestions = broken_rule
    try:
        broken = read("zs-broken", intake_zone_suggest_scope="impact")
    finally:
        zone_scope.scope_suggestions = real_rule
    check(zone_parts(broken) == ["Boot Lid", "Left Rear Door"] and "zone_scope" not in broken["ai_draft"]
          and len(broken["data"]["damage_summary"]) == 2,
          "the rule failing: the reading stands, every suggestion offered (as \"all\")")


# ============================== 3. the detection profile
def the_profile() -> None:
    plain = config.Settings()
    base = profile.values(plain)
    check("intake_zone_suggest_scope" in profile.INCLUDED_WHEN_ON
          and profile.INCLUDED_WHEN_ON["intake_zone_suggest_scope"] == "all"
          and "intake_zone_suggest_scope" not in profile.INCLUDED
          and "intake_zone_suggest_scope" not in profile.EXCLUDED,
          "INCLUDED_WHEN_ON (off: \"all\"), in neither INCLUDED nor EXCLUDED")
    check("intake_zone_suggest_scope" not in base
          and profile.profile_id(config.Settings(intake_zone_suggest_scope="all")) == profile.profile_id(plain)
          and profile.profile_id(config.Settings(intake_zone_suggest_scope="")) == profile.profile_id(plain),
          "off (unset, \"all\", blank): not in the values, the id as before")
    on = config.Settings(intake_zone_suggest_scope="impact")
    values_on = profile.values(on)
    check(profile.profile_id(on) != profile.profile_id(plain)
          and {k: v for k, v in values_on.items() if k != "intake_zone_suggest_scope"} == base
          and values_on.get("intake_zone_suggest_scope") == "impact" and list(values_on)[-1] == "intake_zone_suggest_scope",
          "\"impact\": a new id; its values gain only this switch, last")


# ============================== 4. the benchmark
KEY = [{"part": "Rear Bumper"}, {"part": "Boot Lid"}, {"part": "Left Rear Door"}, {"part": "Right Tail Lamp"}]


def the_benchmark() -> None:
    zones_on = config.Settings(intake_read_mode="zones")
    base = bench.ai_settings(zones_on)
    on = bench.ai_settings(config.Settings(intake_read_mode="zones", intake_zone_suggest_scope="impact"))
    check("intake_zone_suggest_scope" not in base and on.get("intake_zone_suggest_scope") == "impact"
          and {k: v for k, v in on.items() if k != "intake_zone_suggest_scope"} == base,
          "ai_settings: recorded while it acts (zone mode, option B, \"impact\"), the rest as before")
    single = bench.ai_settings(config.Settings(intake_zone_suggest_scope="impact"))
    as_list = bench.ai_settings(config.Settings(intake_read_mode="zones", intake_zone_only="list",
                                                intake_zone_suggest_scope="impact"))
    check("intake_zone_suggest_scope" not in single and "intake_zone_suggest_scope" not in as_list,
          "... not in single mode nor with intake_zone_only \"list\" (it acts on nothing there)")
    check(bench.setting_overrides(["intake_zone_suggest_scope=impact"], config.Settings())
          == {"intake_zone_suggest_scope": "impact"}, "--set intake_zone_suggest_scope=impact is taken (validated)")

    from app.ai import second_look

    check(bench.LOOK_MAX == second_look.MAX_SUGGESTIONS and list(bench.LOOK_CONFIDENCES) == second_look.CONFIDENCES,
          "the benchmark's cap and confidence order are the second look's")
    check(bench.twins("Left Tail Lamp", "Tail Lamp (side undetermined)")
          and bench.twins("Tail Lamp (side undetermined)", "Left Tail Lamp") and bench.twins("Boot Lid", "Boot Lid")
          and not bench.twins("Left Tail Lamp", "Right Tail Lamp") and not bench.twins("Boot Lid", None)
          and bench.twins("Other / Not Listed", "Other / Not Listed", "Other: a", "Other: a")
          and not bench.twins("Other / Not Listed", "Other / Not Listed", "Other: a", "Other: b"),
          "twins: a sided name and its \"(side undetermined)\" one; two named Others by their keys")

    def drop(part, confidence="Medium", **extra) -> dict:
        return {"part": part, "key": part, "confidence": confidence, "found_by": ["zone:left"], "verdict": "outside",
                **extra}

    def judged(dropped, drafted=("Rear Bumper",), shown=(), linked=(), key=KEY) -> list:
        scope = {"dropped": [dict(d) for d in dropped]}
        bench.mark_scope_truth(scope, list(drafted), [dict(r) for r in shown], [dict(r) for r in linked], key)
        return [d["truth"] for d in scope["dropped"]]

    zone_boot = {"part": "Boot Lid", "source": "zone", "confidence": "Medium", "found_by": ["zone:rear"]}
    check(judged([drop("Left Rear Door"), drop("Boot Lid"), drop("Left Tail Lamp", "Low"), drop("Rear Bumper", "Low"),
                  drop("Rear Door (side undetermined)", "Low")], shown=[zone_boot])
          == ["real", "still_shown", "wrong_side", "listed", "joined"],
          "each dropped one judged as \"all\" would have taken it: a part the key holds that nothing shown has "
          "(real), one a shown suggestion names (still_shown), the other side (wrong_side), a listed one, a twin "
          "of one before it (joined)")
    key_bonnet = KEY + [{"part": "Bonnet"}]
    link_bonnet = {"part": "Bonnet", "source": "link", "linked_from": ["Front Bumper"]}
    check(judged([drop("Bonnet")], linked=[link_bonnet], key=key_bonnet) == ["still_shown"]
          and judged([drop("Bonnet")], key=key_bonnet) == ["real"]
          and bench.links_shown([link_bonnet], "on") == [link_bonnet] and bench.links_shown([link_bonnet], "shadow") == []
          and bench.links_shown([link_bonnet], "off") == [] and bench.links_shown(None, "on") == [],
          "review 1(a): a dropped part still shown as a linked part (links \"on\") is still_shown, not real; "
          "\"shadow\"'s linked parts are never shown (links_shown)")
    key_lamp = KEY + [{"part": "Left Tail Lamp"}]
    other_side = {"part": "Tail Lamp (side undetermined)", "source": "other_side", "confidence": "Low",
                  "found_by": ["zone:left"]}
    check(judged([drop("Left Tail Lamp")], shown=[other_side], key=key_lamp) == ["still_shown"],
          "review 1(b): a shown \"Tail Lamp (side undetermined)\" and a dropped \"Left Tail Lamp\" (in the key): "
          "still_shown -- the part was not lost (it was \"real\" before)")
    sorter_boot = {"part": "Boot Lid", "source": "sorter", "found_by": ["sorter_seen"]}
    check(judged([drop("Boot Lid")], shown=[sorter_boot]) == ["still_shown"],
          "review 1(c): a dropped part back as a sorter's find (intake_sorter_hints \"on\") is still_shown, not extra")

    many = [{"part": f"Made-up Part {i}", "source": "zone", "confidence": "High", "found_by": ["zone:rear"]}
            for i in range(bench.LOOK_MAX)]
    sorters = [{"part": f"Made-up Sorter {i}", "source": "sorter", "confidence": "High"} for i in range(3)]
    check(judged([drop("Left Rear Door")], shown=many) == ["past_cap"]
          and judged([drop("Left Rear Door", "High")], shown=many) == ["past_cap"]
          and judged([drop("Left Rear Door", "High")], shown=many[1:] + [dict(many[0], confidence="Low")]) == ["real"]
          and judged([drop("Left Rear Door")], shown=many[1:] + sorters) == ["real"],
          "the cap: after 16 surer (or as sure, shown first) open suggestions a dropped one is past_cap; a less "
          "sure shown one gives way; sorter's finds and linked parts are outside the cap")

    shown = [dict(zone_boot)]
    record = {"scope": "impact", "impact": ["zone:rear"], "inside": 1, "no_impact": 0, "outside": 4,
              "dropped": [drop("Left Rear Door"), drop("Boot Lid"), drop("Left Tail Lamp", "Low"),
                          drop("Rear Bumper", "Low")]}
    rows = bench.zone_scope_rows(record, ["Rear Bumper"], shown, [], KEY)
    check([r.get("truth") for r in rows["dropped"]] == ["real", "still_shown", "wrong_side", "listed"]
          and rows["impact"] == ["zone:rear"] and (rows["inside"], rows["no_impact"], rows["outside"]) == (1, 0, 4),
          "a run keeps the record, each dropped one judged after everything shown", rows)
    check(record["dropped"][0].get("truth") is None and bench.zone_scope_rows(None, [], shown, [], KEY) is None
          and bench.zone_scope_rows("x", [], shown, [], KEY) is None,
          "the AI draft's record is not changed; nothing to keep without one")
    parts = bench.score_parts(KEY, ["Rear Bumper"])
    m = bench.run_metrics({"parts": parts, "vehicle": {}, "zone_scope": rows})
    plain = bench.run_metrics({"parts": parts, "vehicle": {}})
    got = {k: m.get(k) for k in ("zone_scope_dropped", "zone_scope_still_shown", "zone_scope_dropped_real",
                                 "zone_scope_dropped_wrong")}
    check(got == {"zone_scope_dropped": 3, "zone_scope_still_shown": 1, "zone_scope_dropped_real": 1,
                  "zone_scope_dropped_wrong": 1} and not any(k.startswith("zone_scope") for k in plain),
          "metrics: dropped (that \"all\" offers), still shown, real and wrong lost -- only in a run with the "
          "record", got)
    rescored = copy.deepcopy(rows)
    for row in rescored["dropped"]:
        row["truth"] = "junk"
    bench.mark_scope_truth(rescored, ["Rear Bumper"], shown, [], KEY)
    check([r["truth"] for r in rescored["dropped"]] == ["real", "still_shown", "wrong_side", "listed"],
          "mark_scope_truth (--rescore) judges them again the same way")

    # The harness keeps every option B run's impact zones as the rule takes
    # them (zone_impact: KeptImpact, around zones.split_suggestions).
    bench._app()
    HANDLERS.update(draft=draft_answer, zone=zone_answer)
    from app.intake import zones

    check(getattr(zones.split_suggestions, "_bench_wrapped", False), "the harness wraps zones.split_suggestions")
    bench.KEPT_IMPACT.clear()
    at_all = read("zs-bench-all")
    kept_all = bench.KEPT_IMPACT.taken()
    bench.KEPT_IMPACT.clear()
    at_impact = read("zs-bench-impact", intake_zone_suggest_scope="impact")
    kept_impact = bench.KEPT_IMPACT.taken()
    bench.KEPT_IMPACT.clear()
    read("zs-bench-single", intake_read_mode="single")
    check(kept_all == ["zone:rear"] and kept_impact == at_impact["ai_draft"]["zone_scope"]["impact"]
          and bench.KEPT_IMPACT.taken() is None and zone_parts(at_all) == ["Boot Lid", "Left Rear Door"],
          "zone_impact: at \"all\" too (the stored draft as before), the same as the live record's; none in "
          "single mode", (kept_all, kept_impact))


# ============================== 5. the replay
def run_rows(case: str, rep: int, drafted: list[dict], suggestions: list[dict] | None, **extra) -> dict:
    run = {"case": case, "rep": rep, "parts": {"found": 1, "extra": []}, "drafted_items": drafted, **extra}
    if suggestions is not None:
        run["suggestions"] = suggestions
    return run


def s(part, reads, truth, source="zone", **extra) -> dict:
    return {"part": part, "source": source, "found_by": reads, "truth": truth, "photo_reference": "P03", **extra}


def d(part, reads, truth) -> dict:
    return {"part": part, "key": part, "confidence": "Medium", "found_by": reads, "verdict": "outside", "truth": truth}


# Made-up result files: the case names stand for plates and must never be
# printed; nor the parts. Sorted names: PLATE-XX3 is case 1, PLATE-YY2 case
# 2, PLATE-ZZ1 case 3.
ARM_ALL = {"label": "made-up-all", "runs": [
    # Links "on": the Bonnet (joined by a link) and the Right Front Wing (a
    # shown linked part is its twin) would still be shown.
    run_rows("PLATE-ZZ1", 1, [{"part": "Rear Bumper", "found_by": ["overall", "zone:rear"]}], [
        s("Boot Lid", ["zone:rear"], "real"),
        s("Left Rear Door", ["zone:left"], "extra"),
        s("Bonnet", ["zone:front"], "real", linked_from=["Front Bumper"]),
        s("Right Front Wing", ["zone:right"], "extra"),
        s("Left Wing Mirror", ["sorter_seen"], "real", source="sorter"),
        s("Tail Lamp (side undetermined)", ["zone:left"], "extra", source="other_side"),
        s("Headlamp (side undetermined)", ["zone:front"], "extra", wrong_end_note="made-up note"),
    ], zone_impact=["zone:rear"], links={"mode": "on"},
        link_suggestions=[s("Rear Bumper Beam", [], "real", source="link"),
                          s("Front Wing (side undetermined)", [], "extra", source="link")]),
    # A file from before zone_impact: the impact zones rebuilt from the list.
    run_rows("PLATE-ZZ1", 2, [{"part": "Bonnet", "found_by": ["overall"]}], [
        s("Boot Lid", ["zone:rear"], "wrong_side"),
    ]),
    {"case": "PLATE-YY2", "rep": 1, "error": "made-up error PLATE-YY2"},
    run_rows("PLATE-YY2", 2, [{"part": "Rear Bumper", "found_by": ["overall"]}], None),
    # zone_impact (before the side resolver) wins over the stored list; links
    # "shadow": a linked part naming the dropped Boot Lid was never shown.
    run_rows("PLATE-XX3", 1, [{"part": "Left Tail Lamp", "found_by": ["overall"]}], [
        s("Bonnet", ["zone:front"], "real"),
        s("Boot Lid", ["zone:rear"], "real"),
    ], zone_impact=["zone:front"], links={"mode": "shadow"},
        link_suggestions=[s("Boot Lid", [], "real", source="link")]),
]}
ARM_IMPACT = {"label": "made-up-impact", "ai_settings": {"intake_zone_suggest_scope": "impact"}, "runs": [
    run_rows("PLATE-YY2", 1, [{"part": "Rear Bumper", "found_by": ["overall", "zone:rear"]}], [
        s("Boot Lid", ["zone:rear"], "real"),
    ], zone_impact=["zone:rear"],
        zone_scope={"scope": "impact", "impact": ["zone:rear"], "inside": 1, "no_impact": 0, "outside": 5,
                    "dropped": [d("Left Rear Door", ["zone:left"], "extra"), d("Bonnet", ["zone:front"], "real"),
                                d("Left Tail Lamp", ["zone:left"], "still_shown"),
                                d("Rear Bumper", ["zone:left"], "listed"),
                                d("Front Bumper", ["zone:front"], "past_cap")]}),
    # A run whose record disagrees with the rule: other impact zones than
    # the run kept, a zone suggestion offered that the rule would drop, and
    # a dropped one the rule would keep.
    run_rows("PLATE-ZZ1", 1, [{"part": "Rear Bumper", "found_by": ["overall", "zone:rear"]}], [
        s("Left Rear Door", ["zone:left"], "extra"),
        s("Bonnet", ["zone:front"], "real"),
    ], zone_impact=["zone:rear"],
        zone_scope={"scope": "impact", "impact": ["zone:left"], "inside": 1, "no_impact": 0, "outside": 1,
                    "dropped": [d("Right Tail Lamp", ["zone:left"], "real")]}),
]}


def replay(*args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("INTAKE_", "GEMINI_"))}
    env["PYTHONUTF8"] = "1"
    return subprocess.run([sys.executable, str(REPLAY), *args], capture_output=True, text=True, env=env,
                          cwd=str(ROOT), timeout=300)


def the_replay() -> None:
    folder = Path(tempfile.mkdtemp(prefix="zone-scope-replay-"))
    arm_all, arm_impact = folder / "arm-all.json", folder / "arm-impact.json"
    arm_all.write_text(json.dumps(ARM_ALL), encoding="utf-8")
    arm_impact.write_text(json.dumps(ARM_IMPACT), encoding="utf-8")
    before = (arm_all.read_bytes(), arm_impact.read_bytes())

    got = replay(str(arm_all), str(arm_impact), "--json", "-")
    check(got.returncode == 0, "runs, exit 0", got.stderr[-800:])
    result = json.loads(got.stdout)
    a, b = result["files"]
    check(a["file"] == "arm-all.json" and list(a["modes"]) == ["replayed"] and a["case_runs"] == 3
          and a["skipped"] == {"errored": 1, "no_suggestion_detail": 1},
          "the \"all\" file: 3 case-runs replayed; an errored run and one without suggestion detail skipped",
          (list(a["modes"]), a["case_runs"], a["skipped"]))
    ra = a["modes"]["replayed"]
    ta = ra["totals"]
    check({k: ta[k] for k in ("zone", "inside", "no_impact", "outside", "outside_still_shown", "disagree",
                              "impact_rebuilt", "dropped_not_in_all")}
          == {"zone": 7, "inside": 2, "no_impact": 1, "outside": 4, "outside_still_shown": 2, "disagree": 0,
              "impact_rebuilt": 1, "dropped_not_in_all": 0},
          "zone suggestions judged 7 (sorter, other-side, wrong-end note and links not): inside 2 (one by the "
          "kept zone_impact), no impact 1 (rebuilt, an older file), outside 4 of which 2 still shown -- a link "
          "joined to one, a shown linked part its twin -- with links \"on\" only", ta)
    check((ta["today_real"], ta["today_wrong"], ta["kept_real"], ta["kept_wrong"], ta["outside_real"],
           ta["outside_wrong"], ta["outside_still_shown_real"], ta["outside_still_shown_wrong"])
          == (4, 3, 2, 1, 2, 2, 1, 1)
          and (ta["net_offered"], ta["net_real"], ta["net_wrong"]) == (-2, -1, -1),
          "real / wrong today, kept and dropped; net: the still shown left out (the \"shadow\" link's Boot Lid "
          "is lost)", ta)
    pa = ra["per_case_run"]
    check((pa["zone"], pa["kept"], pa["outside"], pa["net_offered"]) == (2.333, 1.0, 1.333, -0.667)
          and ra["precision"] == {"today": 0.571, "kept": 0.667, "dropped": 0.5, "inside": 1.0, "no_impact": 0.0},
          "the means per case-run and the precisions", (pa, ra["precision"]))
    check(list(ra["cases"]) == ["case 1", "case 3"] and ra["cases"]["case 3"]["case_runs"] == 2,
          "per case by number only (sorted names)", list(ra["cases"]))

    check(list(b["modes"]) == ["live"] and b["case_runs"] == 2, "the \"impact\" file: read live", list(b["modes"]))
    tb = b["modes"]["live"]["totals"]
    check({k: tb[k] for k in ("zone", "inside", "outside", "outside_real", "outside_wrong", "outside_unmarked",
                              "outside_still_shown", "dropped_not_in_all")}
          == {"zone": 7, "inside": 3, "outside": 4, "outside_real": 2, "outside_wrong": 1, "outside_unmarked": 1,
              "outside_still_shown": 1, "dropped_not_in_all": 2}
          and (tb["net_offered"], tb["net_real"], tb["net_wrong"]) == (-3, -2, -1),
          "live: the dropped ones with their truth; a still-shown one counted apart; listed and past the cap (what "
          "\"all\" would not offer either) not counted as zone suggestions (review 2)", tb)
    cases_b = b["modes"]["live"]["cases"]
    check(tb["disagree"] == 3 and cases_b["case 3"]["totals"]["disagree"] == 3
          and cases_b["case 2"]["totals"]["disagree"] == 0,
          "a record that disagrees with the rule is caught (other impact zones than the run's zone_impact; an "
          "offered one it would drop; a dropped one it would keep)", tb)
    check(set(result["all_files"]) == {"live", "replayed"} and result["all_files"]["live"]["case_runs"] == 2
          and result["all_files"]["replayed"]["case_runs"] == 3
          and result["all_files"]["replayed"]["totals"]["zone"] == 7 and result["all_files"]["live"]["totals"]["zone"] == 7,
          "all files together, live and replayed apart (never pooled)", result["all_files"])

    text = replay(str(arm_all), str(arm_impact))
    out = text.stdout + got.stdout + text.stderr + got.stderr
    leaks = [w for w in ("PLATE-", "Boot Lid", "Rear Door", "Bonnet", "Mirror", "Headlamp", "Tail Lamp", "P03",
                         "Wing", "Bumper", "made-up error", "made-up note") if w in out]
    check(text.returncode == 0 and not leaks and "case 3" in text.stdout and "arm-all.json" in text.stdout
          and "live (2 case-runs)" in text.stdout and "replayed (3 case-runs)" in text.stdout,
          "the table: counts and case numbers only -- no case name, part, photo, error or note", leaks)
    check(text.stdout == replay(str(arm_all), str(arm_impact)).stdout, "deterministic: the same output twice")
    check((arm_all.read_bytes(), arm_impact.read_bytes()) == before, "the stored files are not changed")
    usage = replay("--help")
    check(usage.returncode == 0 and "RESULT.json" in usage.stdout, "--help: its usage line", usage.stdout[:200])

    out_json = folder / "out.json"
    written = replay(str(arm_all), "--json", str(out_json))
    check(written.returncode == 0
          and json.loads(out_json.read_text(encoding="utf-8"))["files"][0]["modes"]["replayed"]["totals"] == ta,
          "--json OUT writes the same summary")
    same_file = replay(str(arm_all), "--json", str(arm_all))
    check(same_file.returncode == 2 and arm_all.read_bytes() == before[0], "--json onto a result file: refused")
    bad = folder / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    not_runs = folder / "not-runs.json"
    not_runs.write_text(json.dumps({"x": 1}), encoding="utf-8")
    check(replay(str(bad)).returncode == 2 and replay(str(not_runs)).returncode == 2,
          "a file that isn't JSON, or isn't a result file: exit 2")

    env = {**os.environ, "PYTHONUTF8": "1"}
    bench_dir = str(ROOT / "scripts" / "bench")
    same = subprocess.run([sys.executable, "-c", (
        "import sys; sys.path[:0] = [%r, %r, %r]\n"
        "import replay_zone_scope as r\n"
        "from app.intake import zone_scope as z\n"
        "assert r.zone_scope is z and r.zone_scope.scope_verdict is z.scope_verdict\n"
        "assert r.zone_scope.impact_zones is z.impact_zones\n"
        "try:\n    import google.genai\nexcept ImportError as e:\n    print('refused:', e)\n"
        "try:\n    import app.ai.keys\nexcept ImportError as e:\n    print('refused:', e)\n"
        "try:\n    import httpx2\nexcept ImportError as e:\n    print('refused:', e)\n"
        "try:\n    import httpcore2\nexcept ImportError as e:\n    print('refused:', e)\n"
        "import socket\n"
        "try:\n    socket.create_connection(('127.0.0.1', 9))\nexcept r.GuardError:\n    print('network refused')\n"
        "print('same rule')\n") % (str(ROOT), str(ROOT / "scripts"), bench_dir)],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=300)
    # httpx2 / httpcore2 (google-genai 3.x's HTTP client) refused by the
    # guard itself -- not merely missing, which is an ImportError too.
    check(same.returncode == 0 and "same rule" in same.stdout and same.stdout.count("refused:") == 4
          and "importing httpx2 is refused" in same.stdout and "importing httpcore2 is refused" in same.stdout
          and "network refused" in same.stdout,
          "the replay decides with the pipeline's own zone_scope functions; Gemini imports, the HTTP clients "
          "(httpx2 too) and the network refused", same.stdout[-600:] + same.stderr[-600:])
    loaded_first = subprocess.run([sys.executable, "-c", (
        "import sys; sys.path[:0] = [%r, %r, %r]\n"
        "import app.ai.keys\n"
        "import replay_zone_scope\n") % (str(ROOT), str(ROOT / "scripts"), bench_dir)],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=300)
    check(loaded_first.returncode != 0 and "GuardError" in loaded_first.stderr,
          "with a Gemini module already loaded, the replay refuses to start", loaded_first.stderr[-400:])


def main() -> int:
    for name, fn in (
        ("0. the switch", the_switch),
        ("1. the rule", the_rule),
        ("2. the pipeline end to end", the_pipeline),
        ("3. the detection profile", the_profile),
        ("4. the benchmark", the_benchmark),
        ("5. the replay", the_replay),
    ):
        run_section(name, fn)
    print(f"\ntest_zone_suggest_scope: {PASSED[0]} checks passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAILED [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
