"""The L1 rule switches (plans/2026-11-23-report-and-parts/L1-switch-plan.md):
an admin switches one rule of the L1 link table off -- or back on -- with a
reason (app/intake/l1_switches.py, models.L1RuleSwitch, app/api/
l1_rules.py), behind settings.l1_rule_switches (L1_RULE_SWITCHES), default
off.

    python scripts/test_l1_switch.py

Checked:
  1. the switch ships OFF (blank is off, a typo stops the start; the
     production compose file defaults it off, the staging example turns it
     on); the detection profile: off, the id made before it (4d84295c6eb2
     at the defaults) and its values exactly INCLUDED; on, a new id whose
     values gain only "l1_rule_switches": "on" -- never the rules off
     (python -m app.ai.profile says the same)
  2. links.without_rules: the table itself when no rule of it is off (a
     rule of another version never matches); else a copy without exactly
     those rules, the table left as it was
  3. OFF is byte for byte: with rules switched off in the table and the
     switch off, a reading's stored suggestions (data.second_look, the AI
     draft), the linked check's requests (a fake client that records them)
     and a hand-add's re-link are those of a database with no switch at
     all; the switch table is never read; no stamp gains a key
  4. ON with no rule off: the same suggestions and requests as off; the
     stamps say l1_off [] and the new profile id
  5. ON with rules off: a reading's linked parts are exactly those built
     from the table without them -- the switched part gone, its slot to the
     next, the same part still there from another rule -- and the linked
     check is never asked about it; the re-link leaves it out; an open item
     of a rule switched off after the store is not asked about; the stamps
     name the rules; switched back on, all as before; a saved case is never
     changed by a switch
  6. the stamp and Measure: knowledge.stamp off/on; clean keeps l1_off only
     when there (an old stamp reads back as it was); the case stamp, the
     accuracy row; versions side by side split on the set, the version
     naming l1_off only when its stamps have it
  7. the switches: 409 while the switch is off (no row); an admin's off and
     on, one row per change (who, when, a reason code), an audit entry,
     never a delete or an update; unchanged twice; refused: a reason for the
     other change, a made-up reason, a rule not in today's table, a
     malformed rule (no row, no audit entry)
  8. GET /admin/l1-rules and POST /admin/l1-rule-switches: admins only
     (staff and plain 403, signed out 401), another site's Origin 403;
     every rule of the table with its counts from the signed-off cases
     (shown and shadow), most suggested first; the rules off now and the
     history by "admin" and the Malaysia day; no case id, plate, VIN, name,
     email or account id anywhere in the output
  9. the migration run twice; an older database (no table): nothing off,
     the page still answers, init_db makes it again, no one-time data step
 10. who reads the table: only the switches' own module (and the model,
     db's index); the AI modules call l1_switches.table_now / off_now
  and no Gemini call anywhere but the fake's (sections 3-5).

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database. Only made-up data.
"""
import copy
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="l1-switch-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")) or _name in ("GOOGLE_API_KEY", "SECOND_LOOK_ENABLED",
                                                             "TELEGRAM_FULL_DETECTION", "PHOTO_STORE_COMPRESS",
                                                             "LEARN_FROM_SIGNED_OFF", "CARLINK_RELEASE",
                                                             "L1_RULE_SWITCHES", "RETENTION_CLEANUP"):
        os.environ.pop(_name, None)
# A made-up key: the client below is a fake that never connects anywhere.
FAKE_KEY = "AIzaFAKEl1RULEswitchTESTkey00000000001"
os.environ["GEMINI_API_KEY"] = FAKE_KEY
os.environ["SECOND_LOOK_ENABLED"] = "false"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from PIL import Image  # noqa: E402

import app.ai.structured as structured  # noqa: E402

# ------------------------------------------------------------- the fake AI
# A fake client.interactions.create that records each request and answers
# the least its schema takes. Anything else reaching for Gemini is a failure.
REQUESTS: list[dict] = []
GEMINI: list[str] = []
FAKE = {"on": False}
_lock = threading.Lock()


def _fill(schema: dict):
    if "anyOf" in schema:
        return None
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        required = schema.get("required") or []
        return {k: _fill(v) for k, v in (schema.get("properties") or {}).items() if k in required}
    return {"array": [], "string": "x", "integer": 0, "number": 0.0, "boolean": False}.get(kind)


class FakeInteractions:
    def create(self, **kwargs):
        with _lock:
            REQUESTS.append(kwargs)
        return SimpleNamespace(output_text=json.dumps(_fill(kwargs["response_format"]["schema"])),
                               usage=SimpleNamespace(total_input_tokens=100, total_output_tokens=10))


def _client(key=None):
    if not FAKE["on"]:
        GEMINI.append("get_client")
        raise AssertionError("Gemini was called")
    return SimpleNamespace(interactions=FakeInteractions())


structured.get_client = _client
structured.acquire = lambda *a, **k: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, inspect, text  # noqa: E402

import app.api.main as main  # noqa: E402
from app import config as config_module  # noqa: E402
from app.ai import allowance, profile  # noqa: E402
from app.ai import check as ck  # noqa: E402
from app.ai import link_check as lc  # noqa: E402
from app.ai import second_look as sl  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import l1_switches as S  # noqa: E402
from app.intake import links  # noqa: E402
from app.reports import accuracy, knowledge, suggestions  # noqa: E402
from app.reports import measure as M  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AiAccuracy,
    AiRun,
    AuditEntry,
    IntakePhoto,
    IntakeSession,
    L1RuleSwitch,
    Report,
    User,
    gen_id,
)
from app.storage.files import generate_preview  # noqa: E402

app = main.app

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"
W = SimpleNamespace()
V = links.TABLE_VERSION
BEAM = f"{V}:rear-bumper>beam"
CAMERA = f"{V}:rear-bumper>reversing-camera"
GRILLE = f"{V}:front-bumper>front-grille"
# Made-up people and identifiers: none may reach the output.
PLATE = "SZZ 9876 Q"
VIN = "ZZL1SWITCHVIN0042"
ADMIN_NAME = "Perpetua Switchworth"
NOW = datetime(2026, 12, 4, 23, 30, 0)  # naive UTC: 5 Dec 07:30 in Malaysia
LINKS_ON = {"intake_links": "on", "intake_link_check": "lite", "gemini_link_chain": "fake-link",
            "intake_link_check_max_calls": 2}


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
    finally:
        allowance.clear()


def brief(r) -> str:
    return f"{r.status_code} {r.text[:300]}"


def code_of(r):
    try:
        return r.json().get("code")
    except ValueError:
        return None


@contextmanager
def flags(**values):
    """settings' values for the block, put back after."""
    old = {k: getattr(settings, k) for k in values}
    for k, v in values.items():
        setattr(settings, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(settings, k, v)


@contextmanager
def table_reads():
    """The SQL statements naming l1_rule_switches run in the block."""
    seen: list[str] = []

    def spy(conn, cursor, statement, params, context, executemany):
        if "l1_rule_switches" in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", spy)


def new_user(name: str, *, role: str = "user", **profile_) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{name.split()[0].lower()}-{gen_id()}@example.com", username=f"u{gen_id()[:8]}",
                    name=name, role=role, password_hash="!", **profile_)
        db.add(user)
        db.commit()
        return user.id
    finally:
        db.close()


def signed_in(user_id: str) -> TestClient:
    c = TestClient(app, base_url=BASE)
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user_id))
        db.commit()
    finally:
        db.close()
    c.cookies.set(SESSION_COOKIE, token)
    return c


def put_switch(rule: str, state: str, reason: str = "wrong_pair", at: datetime = NOW) -> None:
    """A switch row written straight in (as set_switch writes it)."""
    db = SessionLocal()
    try:
        db.add(L1RuleSwitch(rule=rule, state=state, changed_by=W.admin_id, changed_at=at, reason=reason))
        db.commit()
    finally:
        db.close()


def wipe_switches() -> None:
    db = SessionLocal()
    try:
        db.query(L1RuleSwitch).delete()
        db.commit()
    finally:
        db.close()


def switch_rows() -> list[L1RuleSwitch]:
    db = SessionLocal()
    try:
        rows = db.query(L1RuleSwitch).order_by(L1RuleSwitch.id).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def audit_count(action_prefix: str) -> int:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.action.like(f"{action_prefix}%")).count()
    finally:
        db.close()


def setup() -> None:
    init_db()
    W.admin_id = new_user(ADMIN_NAME, role="admin")
    W.staff_id = new_user("Staff Person", role="user", sees_all_cases=True, may_sign_off=True)
    W.plain_id = new_user("Plain Person", role="user")
    db = SessionLocal()
    try:
        W.admin_email = db.get(User, W.admin_id).email
    finally:
        db.close()
    W.admin, W.staff, W.plain = signed_in(W.admin_id), signed_in(W.staff_id), signed_in(W.plain_id)
    W.anon = TestClient(app, base_url=BASE)
    check(V == "L1" and links.TABLE is not None and len(links.TABLE["links"]) == 95,
          "(the L1 link table loaded: 95 rules)", V)


# ============================== 1. the switch and the profile
def switch_and_profile() -> None:
    Settings = config_module.Settings
    check(Settings().l1_rule_switches == "off" and settings.l1_rule_switches == "off", "L1_RULE_SWITCHES ships off")
    check(Settings(l1_rule_switches="").l1_rule_switches == "off" and Settings(l1_rule_switches=" ON ").l1_rule_switches
          == "on", "blank is off; ' ON ' is on")
    refused = []
    for typo in ("yes", "true", "1", "shadow"):
        try:
            Settings(l1_rule_switches=typo)
        except ValueError:
            refused.append(typo)
    check(refused == ["yes", "true", "1", "shadow"], "a typo stops the start", refused)
    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    staging = (REPO / "infra" / "staging.env.example").read_text(encoding="utf-8")
    check("- L1_RULE_SWITCHES=${L1_RULE_SWITCHES:-off}" in compose, "the production compose file defaults it off")
    check(re.search(r"(?m)^L1_RULE_SWITCHES=on$", staging) is not None, "the staging example turns it on")

    off, on = Settings(), Settings(l1_rule_switches="on")
    check(profile.profile_id(off) == "4d84295c6eb2", "off: the detection profile id is the one made before it "
          "(4d84295c6eb2 at the defaults)", profile.profile_id(off))
    check(list(profile.values(off)) == list(profile.INCLUDED), "... its values exactly the INCLUDED settings")
    on_values, off_values = profile.values(on), profile.values(off)
    check(profile.profile_id(on) != profile.profile_id(off)
          and {k: v for k, v in on_values.items() if k != "l1_rule_switches"} == off_values
          and on_values.get("l1_rule_switches") == "on" and list(on_values)[-1] == "l1_rule_switches",
          "on: a new id; its values gain only l1_rule_switches 'on', after INCLUDED's", profile.profile_id(on))
    check("l1_rule_switches" in profile.INCLUDED_WHEN_ON and "l1_rule_switches" not in profile.INCLUDED
          and "l1_rule_switches" not in profile.EXCLUDED, "it is INCLUDED_WHEN_ON (in the profile once on)")
    put_switch(BEAM, "off")
    try:
        check(profile.profile_id(on) == profile.profile_id(Settings(l1_rule_switches="on"))
              and "l1_off" not in json.dumps(profile.profile(on)),
              "the rules switched off are not in the profile (it reads no database; the stamp names them)")
    finally:
        wipe_switches()
    env = {**os.environ}
    env.pop("L1_RULE_SWITCHES", None)
    ids = {}
    for label, value in (("unset", None), ("off", "off"), ("on", "on")):
        run_env = dict(env, **({"L1_RULE_SWITCHES": value} if value else {}))
        r = subprocess.run([sys.executable, "-m", "app.ai.profile"], cwd=str(ROOT), env=run_env, capture_output=True,
                           text=True, timeout=120)
        ids[label] = r.stdout.strip()
    check(ids == {"unset": "4d84295c6eb2", "off": "4d84295c6eb2", "on": profile.profile_id(on)},
          "python -m app.ai.profile (deploy.sh's record): the same id off, the new one on", ids)
    W.on_id = profile.profile_id(on)


# ============================== 2. links.without_rules
def without_rules() -> None:
    table = links.TABLE
    before = json.dumps(table, sort_keys=True)
    check(links.without_rules(table, frozenset()) is table and links.without_rules(table, None) is table,
          "nothing off: the table itself")
    check(links.without_rules(table, {"L9:rear-bumper>beam", "K1.0:rear-bumper>beam", "rear-bumper>beam"}) is table,
          "a rule of another version, or with none, is never matched: the table itself")
    cut = links.without_rules(table, {BEAM, GRILLE, "L1:no-such-rule"})
    ids = [link["id"] for link in cut["links"]]
    check(cut is not table and cut["version"] == V and len(ids) == 93 and "rear-bumper>beam" not in ids
          and "front-bumper>front-grille" not in ids
          and ids == [link["id"] for link in table["links"] if link["id"] not in ("rear-bumper>beam",
                                                                                   "front-bumper>front-grille")],
          "two rules off: a copy without exactly those two, the rest in table order, the same version", len(ids))
    check(json.dumps(table, sort_keys=True) == before and len(table["links"]) == 95, "the table is left as it was")
    check(links.rule_of(table, table["links"][0]) == f"{V}:{table['links'][0]['id']}"
          and set(S.table_rules()) == {f"{V}:{link['id']}" for link in table["links"]},
          "a rule is '<version>:<id>', the link_rule its suggestions carry")


# links.linked_by's branches (review-l1 L6), each case read from a fresh
# build: (listed parts, the rule switched off, the part its item names,
# whether a rule still on links it). Hit hard (Severe), so every gate opens.
LINKED_BY_CASES = (
    # A "{side}" child: the Left Front Fender's own headlamp link names the
    # Left Headlamp once its side is put in (the side expansion).
    (("Front Bumper", "Left Front Fender"), "front-bumper>headlamp", "Left Headlamp", True),
    # Undetermined parents: the door glass's link names the regulator by its
    # "(side undetermined)" name.
    (("Door (side undetermined)", "Door Glass (side undetermined)"), "front-door>front-window-regulator",
     "Window Regulator (side undetermined)", True),
    # Only the parents the item hangs off: the Front Bumper is listed, but the
    # suspension hangs off the fender alone (its linked_from).
    (("Front Bumper", "Left Front Fender"), "front-fender>suspension-front", "Suspension - Front", False),
)


def linked_by_cases() -> None:
    table = links.TABLE
    opts = links.Options(mode="on", max_items=50, assembly_max=50)
    for names, rule_id, part, expected in LINKED_BY_CASES:
        listed = [{"part": p, "condition_tokens": ["Dented", "Cracked", "Crushed"], "severity": "Severe",
                   "photo_reference": "@x-1"} for p in names]
        built, _ = links.build_all(listed, [], [], {}, table, opts)
        rule = f"{V}:{rule_id}"
        item = next((it for it in built if it.get("part") == part), None)
        kept = links.without_rules(table, {rule})
        fresh, _ = links.build_all(listed, [], [], {}, kept, opts)
        fresh_has = any(it.get("part") == part for it in fresh)
        got = links.linked_by(item, listed, kept) if item else None
        check(item is not None and item.get("link_rule") == rule and got is expected and fresh_has is expected,
              f"linked_by: {' + '.join(names)}, {rule_id} off: {part} {'stays' if expected else 'goes'} "
              f"(as a fresh build)", (item and (item.get("link_rule"), item.get("linked_from")), got, fresh_has))


# ============================== 3-5. what the switch changes
def jpeg(i: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (20 * i % 256, 100, (200 - 10 * i) % 256)).save(buf, "JPEG", quality=80)
    return buf.getvalue()


# A rear case: an overview, three damage photos of the rear, a front one.
PHOTOS = [("overview", "rear", None, False), ("damage", "rear", "Rear Bumper", True),
          ("damage", "rear", "Boot Lid", True), ("damage", "rear", None, True), ("damage", "front", None, True)]


def listed(rid: str) -> list[dict]:
    return [{"part": "Rear Bumper", "photo_reference": f"@{rid}-1", "condition_tokens": ["Dented", "Cracked"],
             "severity": "Severe", "remarks": "Replace"},
            {"part": "Boot Lid", "photo_reference": f"@{rid}-2", "condition_tokens": ["Dented"]}]


def make_case(rid: str) -> None:
    folder = STORAGE / "photos" / rid
    folder.mkdir(parents=True)
    db = SessionLocal()
    try:
        db.add(Report(id=rid, status="intake", channel="dashboard", reporter_chat_id="test",
                      data={"description": "", "category": [], "damage_summary": listed(rid),
                            "damaged_parts": [it["part"] for it in listed(rid)],
                            "vehicle_info": {"make": "Alphamotors", "model": "One", "plate_number": PLATE,
                                             "chassis_number": VIN}}))
        db.add(IntakeSession(report_id=rid, stage="review", reporter_notes="Hit from behind.",
                             ai_draft={"damage_summary": listed(rid), "zone_reads": ["overall", "zone:rear"],
                                       "zone_suggestions": [
                                           {"part": "Left Tail Lamp", "source": "zone", "confidence": "Medium",
                                            "photo_reference": f"@{rid}-3"}]}))
        for i, (kind, area, part, damage) in enumerate(PHOTOS):
            path = folder / f"IMG_{i:02d}.jpg"
            path.write_bytes(jpeg(i))
            generate_preview(str(path))
            db.add(IntakePhoto(id=f"{rid}-{i}", report_id=rid, position=i, original_name=path.name, path=str(path),
                               sha256=f"{rid}{i}", kind=kind, area=area, part=part, shows_damage=damage,
                               quality="good"))
        db.commit()
    finally:
        db.close()


def _image_free(o):
    if isinstance(o, dict):
        return {k: (hashlib.sha256(v.encode()).hexdigest() if k == "data" and isinstance(v, str) else _image_free(v))
                for k, v in o.items() if k != "timeout"}
    if isinstance(o, (list, tuple)):
        return [_image_free(v) for v in o]
    return o


def norm(obj, rid: str):
    """A stored value with its case id taken out and the clock's fields
    (seconds, run times) left out: two cases read the same way compare."""
    def strip(o):
        if isinstance(o, dict):
            return {k: strip(v) for k, v in o.items() if k not in ("seconds", "at")}
        if isinstance(o, list):
            return [strip(v) for v in o]
        return o
    return json.loads(json.dumps(strip(obj), sort_keys=True, default=str).replace(rid, "RID"))


def saved(rid: str) -> dict:
    db = SessionLocal()
    try:
        return {"data": copy.deepcopy(db.get(Report, rid).data),
                "ai_draft": copy.deepcopy(db.get(IntakeSession, rid).ai_draft)}
    finally:
        db.close()


def stamps(rid: str) -> dict[str, dict]:
    db = SessionLocal()
    try:
        return {kind: k for kind, k in db.query(AiRun.kind, AiRun.knowledge).filter(AiRun.report_id == rid)}
    finally:
        db.close()


def read(tag: str) -> dict:
    """A case read as after a reading: second_look._store builds and stores
    the linked parts (the second look's own call off: 0 calls), then the
    linked check runs on them (the fake records its requests); then a
    person adds the Front Bumper by hand (the re-link). Returns what was
    stored, sent and stamped."""
    rid = f"l1-{tag}-{gen_id()[:6]}"
    make_case(rid)
    with _lock:
        REQUESTS.clear()
    FAKE["on"] = True
    try:
        sl._store(rid, sl._result("skipped", "The second look is switched off."))
        after_store = saved(rid)
        lc.run_for_intake(rid, AiActor.cli())
    finally:
        FAKE["on"] = False
    with _lock:
        sent = [_image_free(r) for r in REQUESTS]
    state = saved(rid)
    data = state["data"]
    added = {"part": "Front Bumper", "condition_tokens": ["Dented"], "photo_reference": f"@{rid}-4"}
    relinked = suggestions.relinked(added, {**data, "damage_summary": data["damage_summary"] + [added]},
                                    data["second_look"], state["ai_draft"])
    items = after_store["data"]["second_look"]["items"]
    return {"rid": rid, "store": norm(after_store, rid), "items": items, "parts": [it["part"] for it in items],
            "rules": {it.get("link_rule") for it in items if it.get("source") == "link"},
            "final": norm(state, rid), "sent": sent, "relinked": norm(relinked, rid),
            "relinked_parts": [it["part"] for it in relinked], "stamps": stamps(rid)}


def sent_text(r: dict) -> str:
    return json.dumps(r["sent"], ensure_ascii=False)


# A part asked about is a candidate line ("- C1: Rear Bumper Beam -- ...");
# the area's skill notes may name it too, whatever is asked.
ASKED_BEAM = re.compile(r"- C\d+: Rear Bumper Beam\b")


def off_is_byte_for_byte() -> None:
    W.cases = {}
    with flags(**LINKS_ON):
        W.links_id = profile.profile_id()
        with table_reads() as reads_a:
            a = read("a")
        put_switch(BEAM, "off")
        put_switch(GRILLE, "off")
        put_switch(CAMERA, "off")
        with table_reads() as reads_b:
            b = read("b")
    W.a = a
    check(a["sent"] and any("Rear Bumper Beam" in json.dumps(r) for r in a["sent"])
          and BEAM in a["rules"] and CAMERA in a["rules"] and "Front Grille" in a["relinked_parts"],
          "(a reading builds the beam, the camera and, on a hand-add of the Front Bumper, its grille; the linked "
          "check asks about the beam)", (a["parts"], a["relinked_parts"]))
    check(b["store"] == a["store"], "OFF with three rules switched off: the stored suggestions and AI draft are "
          "byte for byte those with no switch at all")
    check(b["sent"] == a["sent"], "... the linked check's requests are byte for byte the same",
          (len(a["sent"]), len(b["sent"])))
    check(b["final"] == a["final"], "... and so is everything the check stored")
    check(b["relinked"] == a["relinked"], "... and the re-link after a hand-add")
    check(not reads_a and not reads_b, "... and the switch table is never read", reads_b[:2])
    check(all("l1_off" not in (k or {}) for k in b["stamps"].values())
          and {kind: {x: y for x, y in (k or {}).items() if x != "release"} for kind, k in b["stamps"].items()}
          == {kind: {x: y for x, y in (k or {}).items() if x != "release"} for kind, k in a["stamps"].items()}
          and all((k or {}).get("profile") == W.links_id for k in b["stamps"].values()),
          "... no stamp gains a key, and the profile is the one made before", b["stamps"])
    wipe_switches()


def on_with_none_off() -> None:
    with flags(**LINKS_ON, l1_rule_switches="on"):
        on_id = profile.profile_id()
        c = read("c")
    a = W.a
    check(on_id != W.links_id, "(on: a profile id of its own)", on_id)
    check(c["store"] == a["store"] and c["sent"] == a["sent"] and c["relinked"] == a["relinked"],
          "ON with no rule off: the same stored suggestions, linked-check requests and re-link as off")
    check(c["stamps"] and all((k or {}).get("l1_off") == [] for k in c["stamps"].values())
          and all((k or {}).get("profile") == on_id for k in c["stamps"].values()),
          "... each AI run's stamp says l1_off [] and the new profile id", c["stamps"])


def on_with_rules_off() -> None:
    a = W.a
    put_switch(BEAM, "off")
    put_switch(CAMERA, "off")
    put_switch(GRILLE, "off")
    put_switch(f"{V}:boot-lid>lock", "off", at=NOW - timedelta(days=2))
    put_switch(f"{V}:boot-lid>lock", "on", reason="checked_fine", at=NOW - timedelta(days=1))
    put_switch("L0:rear-bumper>tail-lamp", "off")  # an older table's rule: not in today's
    off = {BEAM, CAMERA, GRILLE}
    with flags(**LINKS_ON, l1_rule_switches="on"):
        check(S.off_now() == frozenset(off), "off now: the three rules (switched back on: on; another table's: not "
              "in today's)", sorted(S.off_now()))
        d = read("d")
    # The same reading built from the table without those rules, with the
    # switch off: what the switch must give.
    real = links.TABLE
    links.TABLE = links.without_rules(real, off)
    try:
        with flags(**LINKS_ON):
            ref = read("ref")
    finally:
        links.TABLE = real
    check("Rear Bumper Beam" in a["parts"] and "Rear Bumper Beam" not in d["parts"] and BEAM not in d["rules"],
          "a rule switched off: its part is no longer suggested on a new reading", d["parts"])
    check(d["store"] == ref["store"], "the stored suggestions are exactly those built from the table without the "
          "rules switched off (its slot goes to the next part)")
    camera = [it for it in d["items"] if it["part"] == "Reversing Camera"]
    camera_a = [it for it in a["items"] if it["part"] == "Reversing Camera"]
    check(camera and camera[0]["link_rule"] == f"{V}:boot-lid>reversing-camera"
          and camera[0]["linked_from"] == ["Boot Lid"] and "Rear Bumper" in camera_a[0]["linked_from"],
          "a part another rule links stays (the switch stops one rule, not a part): the camera from the Boot Lid",
          camera)
    check(any(it["part"] == "Left Tail Lamp" and it.get("source") == "zone" for it in d["items"]),
          "a zone read's suggestion is untouched")
    check(d["sent"] and not ASKED_BEAM.search(sent_text(d)) and ASKED_BEAM.search(sent_text(a))
          and d["sent"] == ref["sent"], "the linked check is never asked about it (the requests are those of the "
          "table without it)")
    check("Front Grille" not in d["relinked_parts"] and d["relinked"] == ref["relinked"]
          and d["relinked_parts"], "a hand-add's re-link leaves it out too", d["relinked_parts"])
    check(all((k or {}).get("l1_off") == sorted(off) for k in d["stamps"].values()),
          "each AI run's stamp names the rules off now, sorted", d["stamps"].get("link_check"))

    # An open item of a rule switched off after the store: not asked about.
    wipe_switches()
    with flags(**LINKS_ON, l1_rule_switches="on"):
        rid = f"l1-late-{gen_id()[:6]}"
        make_case(rid)
        sl._store(rid, sl._result("skipped", "off"))
        stored = saved(rid)
        put_switch(BEAM, "off")
        with _lock:
            REQUESTS.clear()
        FAKE["on"] = True
        try:
            lc.run_for_intake(rid, AiActor.cli())
        finally:
            FAKE["on"] = False
        late = json.dumps([_image_free(r) for r in REQUESTS], ensure_ascii=False)
    beam_items = [it for it in stored["data"]["second_look"]["items"] if it.get("link_rule") == BEAM]
    check(beam_items and REQUESTS and not ASKED_BEAM.search(late),
          "an open linked part of a rule switched off after the store is not sent in the linked check", len(beam_items))
    after = saved(rid)
    check([it["part"] for it in after["data"]["second_look"]["items"]]
          == [it["part"] for it in stored["data"]["second_look"]["items"]],
          "... and it stays on the case as it was (nothing removed from a saved draft)")

    two_rules_one_part()
    zone_find_joined_by_a_link()

    # A saved case is never changed by a switch.
    before = saved(a["rid"])
    with flags(**LINKS_ON, l1_rule_switches="on"):
        put_switch(CAMERA, "off")
    check(saved(a["rid"]) == before, "a case saved before a switch is unchanged by it")

    # Back on: as before.
    wipe_switches()
    put_switch(BEAM, "off", at=NOW - timedelta(hours=2))
    put_switch(BEAM, "on", reason="checked_fine", at=NOW - timedelta(hours=1))
    with flags(**LINKS_ON, l1_rule_switches="on"):
        e = read("e")
    check(e["store"] == a["store"] and e["sent"] == a["sent"] and "Rear Bumper Beam" in e["parts"],
          "switched back on: suggested and asked about again, byte for byte as before")
    check(all((k or {}).get("l1_off") == [] for k in e["stamps"].values()), "... and the stamps say none is off")
    wipe_switches()


def recheck(rid: str) -> tuple[int, list[str]]:
    """(how many open suggestions the re-check would weigh, the keys it
    would ask or leave unasked) -- check._plan, no call."""
    plan = ck._plan(rid)
    return (plan.total, sorted([x.key for x in plan.asks] + list(plan.unasked))) if plan else (0, [])


def link_lines(rid: str) -> list[str]:
    """The candidate lines the linked check would send (its _plan, no call)."""
    plan = lc._plan(rid, "on", 9)
    return [c.line for g in (plan.groups if plan else []) for c in g.candidates]


def two_rules_one_part() -> None:
    """Two rules link one part: one item keeping the first rule's link_rule
    (links._join; review-l1 L1). One rule switched off between the store and
    the checks: the part is still asked about while the other rule is on --
    by the linked check and the re-check alike, as a fresh build keeps it --
    and a part only the switched rule links is asked about by neither. Off,
    the re-check is the same with or without switches (nothing read)."""
    wipe_switches()
    rid = f"l1-two-{gen_id()[:6]}"
    make_case(rid)
    with flags(**LINKS_ON, l1_rule_switches="on"):
        sl._store(rid, sl._result("skipped", "off"))
    items = saved(rid)["data"]["second_look"]["items"]
    camera = next((it for it in items if it["part"] == "Reversing Camera"), {})
    areas = {rule: link.get("area") for rule, link in S.table_rules().items()}
    lone = next((it for it in items if it.get("source") == "link" and not it.get("hidden")
                 and len(it.get("linked_from") or []) == 1 and areas.get(it.get("link_rule")) == "rear"
                 and it["part"] != "Reversing Camera"), {})
    check(camera.get("link_rule") == CAMERA and set(camera.get("linked_from") or []) >= {"Rear Bumper", "Boot Lid"}
          and lone, "(the camera: one item, the Rear Bumper's rule, linked from the Boot Lid too; a rear part only one "
          "rule links)", (camera.get("link_rule"), camera.get("linked_from"), lone.get("link_rule")))
    with flags(**LINKS_ON):
        off_before = recheck(rid), link_lines(rid)
    with flags(**LINKS_ON, l1_rule_switches="on"):
        on_before = recheck(rid), link_lines(rid)
    put_switch(CAMERA, "off")
    put_switch(lone["link_rule"], "off")
    with flags(**LINKS_ON, l1_rule_switches="on"):
        (total, keys), lines = recheck(rid), link_lines(rid)
    with flags(**LINKS_ON):
        with table_reads() as reads:
            off_after = recheck(rid), link_lines(rid)
    asked_camera = [ln for ln in lines if re.match(r"- C\d+: Reversing Camera\b", ln)]
    asked_lone = [ln for ln in lines if re.match(rf"- C\d+: {re.escape(lone['part'])}\b", ln)]
    check(asked_camera and any(re.match(r"- C\d+: Reversing Camera\b", ln) for ln in on_before[1]),
          "the linked check still asks about a part another rule still on links (the camera from the Boot Lid)",
          lines)
    check(not asked_lone and any(re.match(rf"- C\d+: {re.escape(lone['part'])}\b", ln) for ln in on_before[1]),
          "... and not about a part only the switched rule links", lone["part"])
    check(total == on_before[0][0] - 1 and lone["key"] not in keys and ("Reversing Camera" in keys)
          == ("Reversing Camera" in on_before[0][1]),
          "the re-check the same: the camera still weighed, the lone part not", (on_before[0][0], total))
    check(off_after == off_before and not reads, "off: the re-check and the linked check as with no switch, the table "
          "never read", reads[:1])
    wipe_switches()


def zone_find_joined_by_a_link() -> None:
    """A zone read's find that a link joined (second_look._join_twin: it
    keeps source "zone" and takes the link's link_rule; review-l1 L5): that
    rule switched off between the store and the re-check, the re-check still
    weighs it -- a fresh build keeps it as the read's own find. Off,
    drop_off is the list itself and reads nothing."""
    wipe_switches()
    rid = f"l1-zone-{gen_id()[:6]}"
    make_case(rid)
    with flags(**LINKS_ON, l1_rule_switches="on"):
        sl._store(rid, sl._result("skipped", "off"))
    state = saved(rid)
    items = state["data"]["second_look"]["items"]
    zone = next((it for it in items if it.get("source") == "zone" and it.get("link_rule")), {})
    check(zone.get("part") == "Left Tail Lamp" and zone.get("link_rule") == f"{V}:rear-bumper>tail-lamp",
          "(the zone read's Left Tail Lamp, joined by the Rear Bumper's tail-lamp link)",
          (zone.get("part"), zone.get("source"), zone.get("link_rule")))
    with flags(**LINKS_ON, l1_rule_switches="on"):
        before = recheck(rid)
    put_switch(zone["link_rule"], "off")
    with flags(**LINKS_ON, l1_rule_switches="on"):
        after = recheck(rid)
        kept_items = S.drop_off(items, state["data"])
    check(after == before and zone["key"] in after[1] and any(it is zone for it in kept_items),
          "a zone find a link joined: still weighed by the re-check with that link's rule off", (before, after))
    with flags(**LINKS_ON):
        with table_reads() as reads:
            same = S.drop_off(items, state["data"])
    check(same is items and not reads, "off: drop_off is the list itself, nothing read", reads[:1])
    wipe_switches()


# ============================== 6. the stamp and Measure
def stamp_and_measure() -> None:
    off_stamp = knowledge.stamp(["m-1"], kind="read")
    check(off_stamp is not None and "l1_off" not in off_stamp, "off: the stamp has no l1_off (as before)",
          sorted(off_stamp or {}))
    put_switch(BEAM, "off")
    try:
        with flags(l1_rule_switches="on"):
            on_stamp = knowledge.stamp(["m-1"], kind="read")
        check(on_stamp["l1_off"] == [BEAM] and on_stamp["profile"] == W.on_id
              and {k: v for k, v in on_stamp.items() if k not in ("l1_off", "profile")}
              == {k: v for k, v in off_stamp.items() if k != "profile"},
              "on: the stamp adds l1_off (the rules off now) and the new profile; nothing else changes", on_stamp)
    finally:
        wipe_switches()
    old = {"library": None, "links": "L1:06bbebfa", "car_map": None, "prompt": "v1", "models": ["m-1"],
           "profile": "aaaaaaaaaaaa"}
    check(knowledge.clean(old) == old and "l1_off" not in knowledge.clean(old),
          "a stamp without l1_off reads back as it was", knowledge.clean(old))
    odd = {**old, "l1_off": [BEAM, BEAM, " ", 7, GRILLE]}
    check(knowledge.clean(odd)["l1_off"] == sorted([BEAM, GRILLE]) and knowledge.clean({**old, "l1_off": "x"})["l1_off"]
          == [], "l1_off read back: the rules once each, sorted; anything else none", knowledge.clean(odd))

    # The case stamp and the accuracy row keep it.
    rid = f"l1-stamp-{gen_id()[:6]}"
    stamped = {**old, "l1_off": [BEAM]}
    db = SessionLocal()
    try:
        db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="Signed Off",
                      data={"damage_summary": [{"part": "Rear Bumper"}], "vehicle_info": {"plate_number": PLATE},
                            "sign_off": {"status": "Signed Off", "signature_date": "2026-12-04T03:00:00+00:00"}},
                      photo_paths=[], ai_draft={"damage_summary": [{"part": "Rear Bumper"}]}))
        db.add(AiRun(report_id=rid, kind="read", channel="system", status="ok", knowledge=stamped,
                     attempts=[{"model": "m-1", "outcome": "ok"}]))
        db.commit()
        cs = knowledge.case_stamp(db, rid)
        accuracy.record(db, rid)
        acc = db.get(AiAccuracy, rid)
        acc_k = acc.knowledge if acc else None
    finally:
        db.close()
    check(cs and cs.get("l1_off") == [BEAM], "the case's stamp keeps l1_off", cs)
    check(acc_k == cs, "... and so does the AI-accuracy row", acc_k)
    db = SessionLocal()
    try:
        db.query(AiAccuracy).filter(AiAccuracy.report_id == rid).delete()
        db.commit()
    finally:
        db.close()

    # Versions side by side split on the set.
    ids = []
    for n, l1_off in enumerate((None, [], [BEAM], [BEAM])):
        k = dict(old)
        if l1_off is not None:
            k["l1_off"] = l1_off
        rid = f"l1-ver-{n}-{gen_id()[:4]}"
        db = SessionLocal()
        try:
            db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="Signed Off", data={},
                          photo_paths=[]))
            db.add(AiAccuracy(report_id=rid, signed_off_at=NOW - timedelta(days=10 - n), models=["m-1"],
                              metrics={"damage": {"kept": 1}, "suggestions": {"shown": 1}}, version=1, knowledge=k))
            db.commit()
        finally:
            db.close()
        ids.append(rid)
    db = SessionLocal()
    try:
        groups = [g for g in M.versions(db)["groups"] if g["version"] and g["version"]["profile"] == "aaaaaaaaaaaa"]
    finally:
        db.close()
    fp = hashlib.sha256(BEAM.encode()).hexdigest()[:8]
    labels = [g["version"].get("l1_off", "absent") for g in groups]
    check(labels == [f"1:{fp}", "none", "absent"] and [g["cases"] for g in groups] == [2, 1, 1],
          "versions side by side: one group per set (1 rule off, none off, the switch off), newest first", labels)
    check(set(groups[-1]["version"]) == set(M.VERSION_KEYS), "... a group whose stamps have no l1_off names "
          "exactly the keys it did before", sorted(groups[-1]["version"]))
    check(S.label([BEAM]) == M.l1_off_label([BEAM]) == f"1:{fp}" and S.label([]) == "none" and S.label(None) is None,
          "the label: 'none' or '<n>:<8 hex>'")
    db = SessionLocal()
    try:
        for rid in ids:
            db.query(AiAccuracy).filter(AiAccuracy.report_id == rid).delete()
            db.query(Report).filter(Report.id == rid).delete()
        db.commit()
    finally:
        db.close()


# ============================== 7. the switches
def post(client, rule: str, state: str, reason: str, **kw):
    return client.post("/admin/l1-rule-switches", json={"rule": rule, "state": state, "reason": reason}, **kw)


def switches() -> None:
    wipe_switches()
    audits = audit_count("l1_rule_")
    r = post(W.admin, BEAM, "off", "wrong_pair")
    check(r.status_code == 409 and code_of(r) == "switch_off" and not switch_rows() and audit_count("l1_rule_") == audits,
          "switch off on this server: 409 switch_off, no row, no audit entry", brief(r))
    with flags(l1_rule_switches="on"):
        r = post(W.admin, BEAM, "off", "wrong_pair")
        rows = switch_rows()
        check(r.status_code == 200 and r.json()["changed"] is True and r.json()["state"] == "off"
              and len(rows) == 1 and (rows[0].rule, rows[0].state, rows[0].changed_by, rows[0].reason)
              == (BEAM, "off", W.admin_id, "wrong_pair") and rows[0].changed_at is not None,
              "an admin's off: one row (the rule, off, who as the account id, when, the reason code)", brief(r))
        check(audit_count("l1_rule_off") == 1, "... with an audit entry")
        r = post(W.admin, BEAM, "off", "rarely_right")
        check(r.status_code == 200 and r.json()["changed"] is False and len(switch_rows()) == 1,
              "off again: unchanged, no new row", brief(r))
        for state, reason in (("on", "wrong_pair"), ("on", "rarely_right"), ("on", "checking"), ("off", "checked_fine"),
                              ("on", "auto_pause"), ("on", "OTHER"), ("on", "free text here")):
            r = post(W.admin, BEAM, state, reason)
            check(r.status_code == 400 and code_of(r) == "bad_reason", f"{state} because {reason!r}: 400 bad_reason",
                  brief(r))
        r = W.admin.post("/admin/l1-rule-switches", json={"rule": BEAM, "state": "OFF", "reason": "other"})
        check(r.status_code == 422, "a state other than off / on: 422", brief(r))
        for rule in (f"{V}:no-such-rule", "L0:rear-bumper>beam", "rear-bumper>beam", f" {BEAM}", f"{BEAM};drop",
                     "x" * 90 + ":y"):
            r = post(W.admin, rule, "off", "wrong_pair")
            check(r.status_code in (404, 422) and len(switch_rows()) == 1, f"{rule[:30]!r}: refused, no row", brief(r))
        check(audit_count("l1_rule_") == audits + 1, "no refusal wrote an audit entry")
        r = post(W.admin, BEAM, "on", "checked_fine")
        rows = switch_rows()
        check(r.status_code == 200 and r.json()["changed"] and [x.state for x in rows] == ["off", "on"]
              and rows[1].reason == "checked_fine", "back on: a second row; the first kept (nothing deleted)", brief(r))
        r = post(W.admin, BEAM, "on", "other")
        check(r.status_code == 200 and r.json()["changed"] is False and len(switch_rows()) == 2,
              "on again: unchanged")
        r = post(W.admin, GRILLE, "off", "other")
        check(r.status_code == 200 and r.json()["changed"] and len(switch_rows()) == 3, "'other' fits either change")
        check(S.off_now() == frozenset({GRILLE}), "its state is its newest row", sorted(S.off_now()))
        two_admins_at_once()
    src = (ROOT / "app" / "intake" / "l1_switches.py").read_text(encoding="utf-8")
    deletes = re.findall(r"query\(L1RuleSwitch\)[^\n]*\.delete\(|delete\(L1RuleSwitch\)", src)
    updates = re.findall(r"update\(L1RuleSwitch\)[^\n]*", src)
    check(not deletes and updates == ["update(L1RuleSwitch).where(L1RuleSwitch.id == -1).values(state=L1RuleSwitch.state)"],
          "the switches are never deleted or updated (the one UPDATE is the write lock, matching no row)", updates)


def two_admins_at_once(rounds: int = 10) -> None:
    """Two admins switch the same rule the same way at the same moment
    (a barrier, two sessions), `rounds` times, off then on: each round one
    change and one "unchanged", exactly one row and one audit entry -- the
    write lock (l1_switches._write_lock) makes the second wait and read the
    first's row (review-l1 L4)."""
    rule = f"{V}:rear-bumper>parking-sensor"
    bad = []
    for n in range(rounds):
        state = "off" if n % 2 == 0 else "on"
        reason = "checking" if state == "off" else "checked_fine"
        rows_before, audits_before = len(switch_rows()), audit_count("l1_rule_")
        barrier = threading.Barrier(2)
        results: list = []

        def admin_clicks():
            db = SessionLocal()
            try:
                admin = db.get(User, W.admin_id)
                barrier.wait(timeout=30)
                results.append(S.set_switch(db, admin, rule, state, reason)["changed"])
            except Exception as exc:  # noqa: BLE001 -- reported as a failed round
                results.append(type(exc).__name__)
            finally:
                db.close()

        threads = [threading.Thread(target=admin_clicks) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        rows = [r for r in switch_rows()[rows_before:] if r.rule == rule]
        if (sorted(results, key=str) != [False, True] or len(switch_rows()) - rows_before != 1 or len(rows) != 1
                or rows[0].state != state or audit_count("l1_rule_") - audits_before != 1):
            bad.append((n, state, results, len(switch_rows()) - rows_before))
    check(not bad, f"two admins switching one rule at once, {rounds} rounds: each round one change, one row, one "
          "audit entry (the write lock)", bad[:3])
    # The test's own rows out of the way of the next sections' history.
    db = SessionLocal()
    try:
        db.query(L1RuleSwitch).filter(L1RuleSwitch.rule == rule).delete()
        db.commit()
    finally:
        db.close()


# ============================== 8. the API
def api() -> None:
    url = "/admin/l1-rules"
    r = W.anon.get(url)
    check(r.status_code == 401, "signed out: 401", brief(r))
    r = post(W.anon, BEAM, "off", "wrong_pair")
    check(r.status_code == 401, "signed out: POST 401", brief(r))
    for who, client in (("staff", W.staff), ("plain", W.plain)):
        check(client.get(url).status_code == 403, f"{who}: 403")
        with flags(l1_rule_switches="on"):
            check(post(client, BEAM, "off", "wrong_pair").status_code == 403, f"{who}: POST 403")
    with flags(l1_rule_switches="on"):
        rows_before = len(switch_rows())
        r = post(W.admin, BEAM, "off", "wrong_pair", headers={"Origin": "https://another.example"})
        check(r.status_code == 403 and len(switch_rows()) == rows_before,
              "another site's Origin: 403, no row", brief(r))

    # Made-up accuracy rows with per-rule counts (shown, and in shadow).
    rids = []
    for n, (by_rule, shadow) in enumerate((
            ({BEAM: {"shown": 3, "added": 1, "dismissed": 1, "left": 1}, CAMERA: {"shown": 1, "added": 1}},
             {f"{V}:rear-bumper>parking-sensor": {"predicted": 2, "on_final_list": 1}}),
            ({BEAM: {"shown": 1, "added": 0, "dismissed": 1}},
             {f"{V}:rear-bumper>parking-sensor": {"predicted": 1, "on_final_list": 1}}))):
        rid = f"l1-acc-{n}-{gen_id()[:4]}"
        db = SessionLocal()
        try:
            db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="Signed Off",
                          data={"vehicle_info": {"plate_number": PLATE, "chassis_number": VIN}}, photo_paths=[]))
            db.add(AiAccuracy(report_id=rid, signed_off_at=NOW - timedelta(days=n), models=["m-1"], version=3,
                              metrics={"suggestions": {"shown": 4, "added": 1, "by_rule": by_rule,
                                                       "shadow": {"predicted": 2, "on_final_list": 1,
                                                                  "by_rule": shadow}}}))
            db.commit()
        finally:
            db.close()
        rids.append(rid)
    with flags(intake_links="on"):
        r = W.admin.get(url)
    body = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and body["switch"] == "off" and body["links"] == "on" and body["table"] == V
          and body["rules_total"] == 95 and len(body["rules"]) == 95 and body["stamp"] is None,
          "an admin: 200; the switch off, the table's 95 rules, no stamp while off", brief(r))
    rules = {x["rule"]: x for x in body.get("rules") or []}
    beam = rules.get(BEAM) or {}
    check(body.get("rules", [{}])[0].get("rule") == BEAM
          and (beam.get("suggested"), beam.get("added"), beam.get("dismissed"), beam.get("left"), beam.get("added_rate"))
          == (4, 1, 2, 1, 0.25) and beam.get("parent") == "Rear Bumper" and beam.get("child") == "Rear Bumper Beam"
          and beam.get("type") == "behind" and beam.get("area") == "rear",
          "per rule: suggested, added, not damaged, left and the added rate, from the signed-off cases; most "
          "suggested first", beam)
    sensor = rules.get(f"{V}:rear-bumper>parking-sensor") or {}
    check((sensor.get("shadow_worked_out"), sensor.get("shadow_on_list"), sensor.get("shadow_rate")) == (3, 2, 0.6667)
          and sensor.get("suggested") == 0 and sensor.get("added_rate") is None,
          "in shadow: worked out, on the signed-off list and its rate", sensor)
    lamp = rules.get(f"{V}:rear-bumper>tail-lamp") or {}
    check(lamp.get("child") == "Tail Lamp (left or right)", "a sided part named 'left or right'", lamp.get("child"))
    check(body.get("cases", 0) >= 2 and body["reasons_for"] == {"off": list(S.REASONS_FOR["off"]),
                                                                  "on": list(S.REASONS_FOR["on"])},
          "the cases counted; the reasons per change", body.get("reasons_for"))
    off_now = [x for x in body["off"] if x["rule"] == GRILLE]
    check(off_now and off_now[0]["by"] == "admin" and off_now[0]["reason"] == "other" and off_now[0]["in_table"]
          and re.fullmatch(r"\d{4}-\d{2}-\d{2}", off_now[0]["on"] or "") and rules[GRILLE]["switch"] == "off"
          and rules[GRILLE]["by"] == "admin" and rules[BEAM]["switch"] == "on",
          "the rules off now: by 'admin', the day and the reason; each rule's own switch", off_now)
    check([(x["rule"], x["state"]) for x in body["history"][:3]] == [(GRILLE, "off"), (BEAM, "on"), (BEAM, "off")]
          and all(x["by"] == "admin" for x in body["history"]), "the history, newest first",
          [(x["rule"], x["state"]) for x in body["history"]][:4])
    # The day in Malaysia time.
    wipe_switches()
    put_switch(BEAM, "off", at=datetime(2026, 11, 30, 17, 30))
    put_switch("L0:old-rule", "off", at=datetime(2026, 11, 30, 15, 59))
    with flags(l1_rule_switches="on"):
        body = W.admin.get(url).json()
        r = post(W.admin, GRILLE, "off", "checking")
    offs = {x["rule"]: x for x in body["off"]}
    check(offs[BEAM]["on"] == "2026-12-01" and offs["L0:old-rule"]["on"] == "2026-11-30"
          and offs["L0:old-rule"]["in_table"] is False and offs["L0:old-rule"]["parent"] is None,
          "a switch's day is the Malaysia day; a rule of an older table is listed, 'not in today's table'", offs)
    check(body["switch"] == "on" and body["stamp"] == S.label([BEAM]),
          "on: what a new run's stamp says (the rules of today's table off)", body["stamp"])
    view = r.json().get("l1_rules") if r.status_code == 200 else None
    check(view and any(x["rule"] == GRILLE for x in view["off"]), "the POST answers with the page as it now is",
          brief(r))
    with flags(l1_rule_switches="on", intake_links="on"):
        blob = W.admin.get(url).text + r.text
    leaks = [s for s in (PLATE, VIN, ADMIN_NAME, W.admin_email, W.admin_id, W.staff_id, *rids) if s and s in blob]
    check(not leaks, "no case id, plate, VIN, name, email or account id in any answer", leaks)
    db = SessionLocal()
    try:
        for rid in rids:
            db.query(AiAccuracy).filter(AiAccuracy.report_id == rid).delete()
            db.query(Report).filter(Report.id == rid).delete()
        db.commit()
    finally:
        db.close()
    wipe_switches()


# ============================== 9. the migration, run twice
def migration() -> None:
    put_switch(BEAM, "off")
    with engine.connect() as conn:
        marks_before = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    init_db()
    init_db()
    insp = inspect(engine)
    indexes = {i["name"] for i in insp.get_indexes("l1_rule_switches")}
    check(len(switch_rows()) == 1 and "ix_l1_rule_switches_rule" in indexes,
          "init_db run twice more: no error, the row kept, the index there", indexes)
    cols = {c["name"]: c for c in insp.get_columns("l1_rule_switches")}
    check(set(cols) == {"id", "rule", "state", "changed_by", "changed_at", "reason"} and cols["changed_by"]["nullable"]
          and not cols["rule"]["nullable"] and not cols["reason"]["nullable"], "the table's columns", sorted(cols))
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_l1_rule_switches_rule"))
        conn.execute(text("DROP TABLE l1_rule_switches"))
    check("l1_rule_switches" not in inspect(engine).get_table_names(), "(an older database: no table)")
    with flags(l1_rule_switches="on"):
        none_off = S.off_now()
        table = S.table_now()
        stamp = knowledge.stamp(["m-1"], kind="read")
        r = W.admin.get("/admin/l1-rules")
    check(none_off == frozenset() and table is links.TABLE and stamp and stamp.get("l1_off") == [],
          "with the switch on: nothing off -- today's suggestions -- and the stamp says none; never an error")
    check(r.status_code == 200 and r.json()["history"] == [] and len(r.json()["rules"]) == 95,
          "the page still answers", brief(r))
    init_db()
    insp = inspect(engine)
    check("l1_rule_switches" in insp.get_table_names()
          and "ix_l1_rule_switches_rule" in {i["name"] for i in insp.get_indexes("l1_rule_switches")},
          "init_db makes the table and its index")
    init_db()
    with engine.connect() as conn:
        marks_after = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    check(marks_after == marks_before, "no one-time data step (an older release still rolls back)",
          marks_after - marks_before)
    db_src = (ROOT / "app" / "reports" / "db.py").read_text(encoding="utf-8")
    check("CREATE INDEX IF NOT EXISTS ix_l1_rule_switches_rule ON l1_rule_switches (rule, id)" in db_src
          and "l1_rule_switches" not in db_src.split("_ADDED_INDEXES")[0],
          "the index is in db._ADDED_INDEXES; no column added to an old table")


# ============================== 10. who reads the table
def readers() -> None:
    app_dir = ROOT / "app"
    uses_table = re.compile(r"\bL1RuleSwitch\b")
    table_users = sorted(str(p.relative_to(app_dir)).replace("\\", "/") for p in app_dir.rglob("*.py")
                         if uses_table.search(p.read_text(encoding="utf-8")))
    check(table_users == ["intake/l1_switches.py", "reports/db.py", "reports/models.py"],
          "only the switches' own module (and the model, and db's index) touch the table", table_users)
    uses_module = re.compile(r"(?m)^\s*from\s+app\.intake\s+import\s+.*\bl1_switches\b|app\.intake\.l1_switches\b")
    module_users = sorted(str(p.relative_to(app_dir)).replace("\\", "/") for p in app_dir.rglob("*.py")
                          if uses_module.search(p.read_text(encoding="utf-8")))
    check(module_users == ["ai/check.py", "ai/link_check.py", "ai/second_look.py", "api/l1_rules.py",
                           "reports/knowledge.py", "reports/measure.py", "reports/suggestions.py"],
          "the builds (the store, the re-link), the checks (linked check, re-check), the stamp, Measure and its API "
          "use it", module_users)
    links_src = (app_dir / "intake" / "links.py").read_text(encoding="utf-8")
    imports = "\n".join(re.findall(r"(?m)^\s*(?:from|import)\s+.*$", links_src))
    check(not re.search(r"l1_switches|sqlalchemy|app\.reports\.(db|models)\b|SessionLocal", imports),
          "intake/links.py stays pure: no database, no switch read (without_rules takes the rules in)")
    check(not GEMINI, "no Gemini call anywhere but the fake's", GEMINI)


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("1. the switch ships off; the detection profile", switch_and_profile),
        ("2. links.without_rules", without_rules),
        ("2b. links.linked_by: the side, the undetermined name, linked_from", linked_by_cases),
        ("3. off: byte for byte", off_is_byte_for_byte),
        ("4. on, no rule off: byte for byte but the profile", on_with_none_off),
        ("5. on, rules off: not suggested, not sent, stamped; back on", on_with_rules_off),
        ("6. the stamp and Measure's versions", stamp_and_measure),
        ("7. the switches", switches),
        ("8. GET /admin/l1-rules, POST /admin/l1-rule-switches", api),
        ("9. the migration, run twice", migration),
        ("10. who reads the table", readers),
    ):
        run_section(name, fn)
    _section["name"] = "end"
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main_())
