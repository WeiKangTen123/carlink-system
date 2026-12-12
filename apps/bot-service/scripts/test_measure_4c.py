"""Step 4C "Measure" (K5): the knowledge stamp's 4C keys (app/reports/
knowledge.py), the learned-link switches and the auto-pause (app/parts/
link_switches.py, models.LinkSwitch), and Settings > AI accuracy > Measure
(app/api/measure.py, app/reports/measure.py). Plan: plans/2026-11-23-report-
and-parts/4C-plan.md.

    python scripts/test_measure_4c.py

Checked:
  1. the switch LEARNED_LINKS_AUTO_PAUSE ships OFF (blank is off, a typo
     stops the start; the production compose file defaults it off, the
     staging example turns it on); the detection profile is unchanged by it
  2. the stamp: the plan's shape (library, links, learned links, car map,
     kits, prompt, models, and C1's profile, lane, release), null for what
     doesn't exist; the library is the 3C version once a decision exists;
     a failing library read is null, never an error; an old stamp reads
     back as it was; written on each AI run, at filing, in the case's
     stamp, the AI-accuracy row and the part observations
  3. the stamp never changes a request: the sort, the main read and the
     linked check send byte for byte the same requests with no library
     version, no switch and the auto-pause off as with a library version,
     a learned link switched off and the auto-pause on -- only the stamp's
     library differs; the L1 link table's builder (intake/links.build)
     gives the same suggestions with a learned link switched off (4C-plan
     FLAG 1: learned links never reach it)
  4. the switches: an admin's off and on, one row per change (who, when, a
     reason code), never a delete or an update, an audit entry; unchanged
     twice; refused: a bad reason, a reason for the other change (review-
     4c L4), a bad state, a typed name, a fitting, a pair not in the build;
     respected by the 4B preview (switched_off, not
     passing), the 4D report (P2 never "qualifies"; a component's best link
     one still on) and off_pairs; nothing of the learned-link table deleted
  5. the auto-pause's maths at and around the bar (under 20% after 10
     showings); the rate shown never rounded up to the bar (review-4c N3);
     a switch's day in Malaysia time (N4)
  6. the auto-pause: off does nothing; on pauses exactly the weak,
     switchable pairs, recorded as an admin's off is (source auto_pause,
     its numbers); once per build; never a pair an admin switched; never
     back on; a typed name or fitting counted, never switched; the cleanup
     sweep runs it after the rebuild, and a failure never stops the sweep
     and logs no value; 6c. a pair that passes at another level or hit
     band is never paused (review-4c L1); 6d. but only passing as 4B
     counts it: a passing row at a level no counted car uses (not chosen,
     R-L1) or from an old build (R-N3) leaves a weak pair to be paused
  7. GET /admin/ai-accuracy/measure and POST /admin/link-switches: admins
     only (staff and plain 403, signed out 401); the honest states (off,
     not built, no showings, ready); per-link and per-component rates;
     versions side by side, split on what the read sent (review-4c L3),
     with their releases; no case id, Our Ref, plate, VIN, name, account
     id or typed text anywhere in the output
  8. the migration run twice: init_db again keeps the rows; an older
     database (no table) gains the table and its index, with no one-time
     data step
  9. nothing else reads the switches: no AI module, not the stamp, not the
     L1 link builder (the 5A tripwire names link_switches.off_pairs)
  and no Gemini call anywhere: the requests in 3 go to a fake client that
  only records them; every outside connection is refused.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database. Only made-up data. The switches ship off; these checks turn them
on where they need them.
"""
import hashlib
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from fake_secrets import fake_google_key

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="measure-4c-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
DB_FILE = _tmp / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")) or _name in ("GOOGLE_API_KEY", "TELEGRAM_FULL_DETECTION",
                                                             "PHOTO_STORE_COMPRESS",
                                                             "LEARN_FROM_SIGNED_OFF", "CARLINK_RELEASE",
                                                             "LEARNED_LINKS_EXCLUDE", "LEARNED_LINKS_AUTO_PAUSE",
                                                             "RETENTION_CLEANUP"):
        os.environ.pop(_name, None)
# A made-up key: the client below is a fake that never connects anywhere.
FAKE_KEY = fake_google_key("FAKEmeasure4CstampTESTkey0000000001")
os.environ["GEMINI_API_KEY"] = FAKE_KEY
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"
# 4B's switch ships off (scripts/test_learned_links.py checks it); the
# Measure page reads its build, so these checks turn it on.
os.environ["LEARNED_LINKS_REBUILD"] = "on"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

import app.ai.structured as structured  # noqa: E402

# ------------------------------------------------------------- the fake AI
# Section 3 only: a fake client.interactions.create that records each
# request and answers the least its schema takes. Anywhere else a call is a
# failure (GEMINI).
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


def _labels(parts) -> list[str]:
    return [m.group(1) for part in parts or [] if part.get("type") == "text"
            for m in [re.match(r"Photo (P\d+):$", part.get("text") or "")] if m]


def _answer(kwargs) -> dict:
    schema = kwargs["response_format"]["schema"]
    props = schema.get("properties") or {}
    if "damage_summary" in props:
        return {"description": "x", "category": [], "damage_summary": [], "damaged_parts": []}
    out = _fill(schema)
    if "photos" in props:
        out["photos"] = [{"label": label, "kind": "overview"} for label in _labels(kwargs["input"])]
    return out


class FakeInteractions:
    def create(self, **kwargs):
        with _lock:
            REQUESTS.append(kwargs)
        return SimpleNamespace(output_text=json.dumps(_answer(kwargs)),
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
from sqlalchemy import inspect, text  # noqa: E402

import app.api.main as main  # noqa: E402
from app import config as config_module  # noqa: E402
from app.ai import extraction, profile, runs, triage  # noqa: E402
from app.ai import link_check as lc  # noqa: E402
from app.ai.keys import AiActor  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import cleanup  # noqa: E402
from app.intake import links as L1  # noqa: E402
from app.parts import component_queue as CQ  # noqa: E402
from app.parts import learned_links as L  # noqa: E402
from app.parts import link_switches as S  # noqa: E402
from app.parts import promotion as P  # noqa: E402
from app.parts.history import family_and_side, normalise_item  # noqa: E402
from app.reports import accuracy, filing, knowledge, observations  # noqa: E402
from app.reports import measure as M  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AiAccuracy,
    AiRun,
    AppSetting,
    AuditEntry,
    Component,
    LearnedLink,
    LinkSwitch,
    PartObservation,
    QueueDecision,
    Report,
    User,
    gen_id,
)
from app.reports.taxonomy import OTHER_PART  # noqa: E402

app = main.app

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"
W = SimpleNamespace()
ACTOR = AiActor.cli()
# Each kind of call on a chain of its own (made-up model names); the
# defaults kept for the profile's check (the chains are in the profile).
CHAINS = dict(gemini_model_chain="fake-strong", gemini_triage_model_chain="fake-sort", gemini_link_chain="fake-link")
DEFAULT_CHAINS = {_k: getattr(settings, _k) for _k in CHAINS}
for _k, _v in CHAINS.items():
    setattr(settings, _k, _v)

# A fixed "now" (naive UTC), handed to every build.
NOW = datetime(2026, 11, 30, 12, 0, 0)
DAY = timedelta(days=1)
# Made-up cars, people and identifiers: none may reach the output.
MAKE, MODEL_KEY, BODY = "Alphamotors", "modelone", "SUV"
PLATE = "SZZ 4321 K"
VIN = "ZZTESTVIN00000042"
OWNER = "Ignatius Fernsby"
ADMIN_NAME = "Rosalind Testsignerson"
REF_BASE = 93000
RB, TAIL, BOOT, BEAM = "Rear Bumper", "Right Tail Lamp", "Boot Lid", "Rear Bumper Beam"
TAIL_FAMILY = family_and_side(TAIL)[0]
# A library component (random key, made-up name) and the texts people typed.
COMP_KEY, COMP_NAME = "c-0a1b2c3d4e5f6a7b", "Made-up Bracket"
COMP2_KEY, COMP2_NAME = "c-7b6a5f4e3d2c1b0a", "Made-up Clip Set"
TYPED = ("made up vent", "made up clip", "rear air vent", "bracket typed by hand")
# Learned links written straight into the current build (counts as 4B
# writes them): (trigger, companion, kind, showings, hits).
EXTRA = [
    ("Bonnet", "Front Bumper", L.PART, 10, 1),          # 10% after 10: weak, at the minimum showings
    ("Bonnet", "Grille", L.PART, 10, 2),                # exactly 20%: not under the bar
    ("Bonnet", "Headlamp", L.PART, 9, 0),               # 9 showings: too few to judge
    ("Bonnet", "Fog Lamp", L.PART, 20, 3),              # 15%: weak
    ("Bonnet", "Wing", L.PART, 20, 4),                  # 20%: not weak
    ("Bonnet", f"component:{COMP_KEY}", L.PART, 10, 1),  # weak, a library component: switchable
    ("Bonnet", f"other:{TYPED[0]}", L.PART, 12, 0),      # weak, a typed name: never switchable
    ("Bonnet", f"fitting:{TYPED[1]}", L.FITTING, 12, 1),  # weak, a fitting's wording: never switchable
]
# The fixture's weak, switchable pairs and its weak rows that can't be.
WEAK_PAIRS = {f"{RB}>{BOOT}", f"{TAIL_FAMILY}>{BOOT}", "Bonnet>Front Bumper", "Bonnet>Fog Lamp",
              f"Bonnet>component:{COMP_KEY}"}
NOT_SWITCHABLE = 2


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
    L.wait_idle()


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


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        msg = record.getMessage()
        if record.exc_info:
            msg += "\n" + "".join(traceback.format_exception(*record.exc_info))
        self.lines.append(msg)


@contextmanager
def captured(name: str):
    cap = _Capture()
    logging.getLogger(name).addHandler(cap)
    try:
        yield cap
    finally:
        logging.getLogger(name).removeHandler(cap)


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


def wipe() -> None:
    """The rows these checks make, the build, its marks, the switches and
    the auto-pause's last run: each section starts clean."""
    L.wait_idle()
    db = SessionLocal()
    try:
        for model in (PartObservation, LearnedLink, LinkSwitch, Component, QueueDecision, AiAccuracy, AiRun):
            db.query(model).delete()
        db.query(Report).delete()
        db.query(AppSetting).filter(AppSetting.key.in_((L.BUILD_KEY, L.DIRTY_KEY, L.PRACTICE_KEY, S.RUN_KEY))).delete()
        db.commit()
    finally:
        db.close()


# ------------------------------------------------------ observation rows
def part(name: str, outcome: str = "kept", *, hit: str | None = None, prompted: bool = False, how: str | None = None,
         other_name: str | None = None, component_key: str | None = None) -> dict:
    """One observation row's part fields, as observations.observe makes them."""
    if how is None:
        how = {"kept": "ai_read", "removed": "ai_read", "added": "suggestion" if prompted else "hand_added",
               "dismissed": "link", "left": "link"}[outcome]
    return {"part": name, "family": None if name == OTHER_PART else family_and_side(name)[0], "outcome": outcome,
            "hit": hit, "prompted": prompted, "how": how, "other_name": other_name, "component_key": component_key,
            "fittings": []}


_REF = [REF_BASE]


def add_case(parts: list[dict], *, signer: str = "acct-a", signed_at: datetime | None = None,
             status: str = "Signed Off") -> str:
    """A signed-off case (a bare Report row, a made-up plate, VIN and
    owner) and its observation rows."""
    _REF[0] += 1
    signed_at = signed_at or (NOW - 10 * DAY)
    db = SessionLocal()
    try:
        rep = Report(channel="manual", reporter_chat_id="dashboard", status=status, owner_id=None,
                     data={"report_id": f"CL {_REF[0]}", "vehicle_info": {"plate_number": PLATE, "vin": VIN,
                                                                         "owner_name": OWNER},
                           "sign_off": {"status": status}}, photo_paths=[])
        db.add(rep)
        db.flush()
        for p in parts:
            db.add(PartObservation(
                report_id=rep.id, signed_off_at=signed_at, signed_by=signer, make=MAKE, model_key=MODEL_KEY,
                body_type=BODY, year_band=None, vehicle_confirmed=True, impact_confirmed=True, impact_end="rear",
                impact_side="centre", ai_drafted=True, side=None, area=None, kind="part", condition_words=[],
                action=None, source=None, link_rule=None, found_by=[], knowledge=None, version=observations.VERSION,
                **p))
        db.commit()
        return rep.id
    finally:
        db.close()


def component(key: str, name: str) -> None:
    db = SessionLocal()
    try:
        db.add(Component(key=key, name=name, wording_key=normalise_item(name), firm_wording=name, status="approved",
                         source="person"))
        db.commit()
    finally:
        db.close()


def decisions(n: int) -> int:
    """n made-up library decisions; the library's version after them."""
    db = SessionLocal()
    try:
        for i in range(n):
            db.add(QueueDecision(component_key=f"c-made-up-{i}", action="approved", detail={"test": True}))
        db.commit()
        return CQ.current_version(db)
    finally:
        db.close()


def rebuild(**kw) -> dict:
    db = SessionLocal()
    try:
        return L.rebuild(db, now=kw.pop("now", NOW), **kw)
    finally:
        db.close()


def meta() -> dict | None:
    db = SessionLocal()
    try:
        return L.last_build(db)
    finally:
        db.close()


def with_db(fn, *args, **kw):
    db = SessionLocal()
    try:
        return fn(db, *args, **kw)
    finally:
        db.rollback()
        db.close()


def add_links(m: dict, rows, *, chosen: bool = True, level: str = "all", build_id: str | None = None,
              make=None, model_key=None, body_type=None) -> None:
    """Learned links written into the build `m` (by default chosen, at all
    cars; `build_id`: another build's): (trigger, companion, kind,
    showings, hits[, passes[, hit band]])."""
    db = SessionLocal()
    try:
        for trig, comp, kind, n, k, *more in rows:
            passes = bool(more and more[0])
            hit = more[1] if len(more) > 1 else "any"
            db.add(LearnedLink(
                build_id=build_id or m["build_id"], level=level, make=make, model_key=model_key,
                body_type=body_type, impact_end=None,
                trigger=trig, hit=hit, companion=comp, kind=kind, context_cases=n, context_weight=float(n),
                trigger_cases=n, trigger_weight=float(n), companion_cases=k, companion_weight=float(k),
                prompted_cases=0, dismissed_cases=2, dismissed_weight=2.0, signers=2, rate=k / n,
                wilson_low=L.wilson_lower(k, n), passes=passes, chosen=chosen, why_not=[] if passes else ["wilson"],
                last_seen=NOW, fingerprint=m["fingerprint"], built_at=NOW))
        db.commit()
    finally:
        db.close()


def fixture() -> dict:
    """12 signed-off cases of one car, two signers: Rear Bumper kept and the
    Tail Lamp added in each (a passing link); the Boot Lid added in 2 and
    dismissed in 3 (2 of 12: weak, kept by its negative evidence); the Rear
    Bumper Beam added in 3 and dismissed in 2 (3 of 12: not weak). Built,
    then EXTRA written into the build. The build's facts."""
    wipe()
    component(COMP_KEY, COMP_NAME)
    for i in range(12):
        extra = [part(TAIL, "added")]
        if i < 2:
            extra.append(part(BOOT, "added"))
        elif i < 5:
            extra.append(part(BOOT, "dismissed"))
        if i < 3:
            extra.append(part(BEAM, "added"))
        elif i < 5:
            extra.append(part(BEAM, "dismissed"))
        add_case([part(RB, hit="heavy"), *extra], signer=f"acct-{i % 2}")
    rebuild()
    m = meta()
    add_links(m, EXTRA)
    return m


def switch_rows() -> list[LinkSwitch]:
    db = SessionLocal()
    try:
        rows = db.query(LinkSwitch).order_by(LinkSwitch.id).all()
        db.expunge_all()
        return rows
    finally:
        db.close()


def state_of(pair: str) -> str:
    db = SessionLocal()
    try:
        row = S.latest(db).get(pair)
        return row.state if row is not None else S.ON
    finally:
        db.close()


def switch(client, trigger: str, companion: str, state: str, reason: str):
    return client.post("/admin/link-switches", json={"trigger": trigger, "companion": companion, "state": state,
                                                      "reason": reason})


def links_of(view: dict, trigger: str, companion: str) -> list[dict]:
    return [r for r in view["links"] if (r["trigger"], r["companion"]) == (trigger, companion)]


def learned_rows() -> int:
    db = SessionLocal()
    try:
        return db.query(LearnedLink).count()
    finally:
        db.close()


# ================================================================= setup
def setup() -> None:
    init_db()
    W.admin_id = new_user(ADMIN_NAME, role="admin", may_sign_off=True)
    W.admin = signed_in(W.admin_id)
    W.staff_id = new_user("Staff Member", may_sign_off=True, sees_all_cases=True)
    W.plain_id = new_user("Pat Plainuser")
    W.staff, W.plain = signed_in(W.staff_id), signed_in(W.plain_id)
    W.out = TestClient(app, base_url=BASE)
    db = SessionLocal()
    try:
        W.admin_email = db.get(User, W.admin_id).email
    finally:
        db.close()
    check(W.admin.get("/auth/me").status_code == 200, "an admin, a staff member and a plain account are signed in")


# ============================================ 1. the switch, the profile
def switch_and_profile() -> None:
    check(config_module.Settings.model_fields["learned_links_auto_pause"].default == "off"
          and settings.learned_links_auto_pause == "off",
          "the auto-pause ships OFF: LEARNED_LINKS_AUTO_PAUSE's default is 'off' (and it is off here)")
    check(config_module.Settings(learned_links_auto_pause="").learned_links_auto_pause == "off"
          and config_module.Settings(learned_links_auto_pause=" ON ").learned_links_auto_pause == "on",
          "blank is off; ' ON ' is on")
    try:
        config_module.Settings(learned_links_auto_pause="maybe")
        stopped = False
    except ValueError:
        stopped = True
    check(stopped, "a typo stops the start (no silent default)")
    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    staging = (REPO / "infra" / "staging.env.example").read_text(encoding="utf-8")
    check("- LEARNED_LINKS_AUTO_PAUSE=${LEARNED_LINKS_AUTO_PAUSE:-off}" in compose,
          "production's compose file passes it, default off")
    check(re.search(r"(?m)^LEARNED_LINKS_AUTO_PAUSE=on$", staging) is not None,
          "the staging example turns it on (staging first)")
    with flags(**DEFAULT_CHAINS):
        off_id = profile.profile_id()
        with flags(learned_links_auto_pause="on"):
            on_id = profile.profile_id()
    check(off_id == "4d84295c6eb2", "the detection profile id is unchanged (at the default model chains)", off_id)
    check(on_id == "4d84295c6eb2", "... and the same with the auto-pause on", on_id)
    check("learned_links_auto_pause" in profile.EXCLUDED and "learned_links_auto_pause" not in profile.INCLUDED
          and profile.EXCLUDED["learned_links_auto_pause"].strip(),
          "the setting is in profile.EXCLUDED, with its reason")


# ======================================================= 2. the stamp
STAMP_KEYS = {"library", "links", "learned_links", "car_map", "kits", "prompt", "models", "profile", "lane", "release"}


def stamp_contents() -> None:
    wipe()
    st = knowledge.stamp(["fake-strong"], kind="read")
    check(set(st) == STAMP_KEYS, "a run's stamp has the plan's shape: library, links, learned links, car map, kits, "
          "prompt, models -- and C1's profile, lane, release", sorted(st))
    check(st["library"] is None and st["learned_links"] is None and st["kits"] is None,
          "null for what doesn't exist: no library decision yet, learned links in shadow, no kits build",
          {k: st[k] for k in ("library", "learned_links", "kits")})
    check(st["profile"] == profile.profile_id() and st["models"] == ["fake-strong"] and st["prompt"],
          "the profile, the models and the reading prompt as before", st)
    version = decisions(3)
    st2 = knowledge.stamp(["fake-strong"], kind="read")
    check(isinstance(version, int) and version > 0 and st2["library"] == version,
          "a library decision exists: the library is the 3C version (the number the queue page shows)",
          (version, st2["library"]))
    check({k: v for k, v in st2.items() if k != "library"} == {k: v for k, v in st.items() if k != "library"},
          "nothing else in the stamp moved with it")
    real = CQ.current_version

    def broken(_db):
        raise RuntimeError(f"broken with {PLATE}")

    CQ.current_version = broken
    try:
        with captured("app.reports.knowledge") as cap:
            st3 = knowledge.stamp(["fake-strong"], kind="read")
    finally:
        CQ.current_version = real
    check(st3 is not None and st3["library"] is None and set(st3) == STAMP_KEYS,
          "the library can't be read: null, the rest of the stamp still made", st3)
    check(cap.lines and not any(PLATE in line for line in cap.lines), "logged by its kind only, no value",
          cap.lines)

    old = {"library": None, "links": "L1:06bbebfa", "car_map": None, "prompt": "v1", "models": ["m-1"],
           "profile": "aaaaaaaaaaaa", "lane": "prod", "release": "v2026.12.01"}
    check(knowledge.clean(old) == old, "a stamp from before 4C reads back as it was (no learned_links, no kits)",
          knowledge.clean(old))
    got = knowledge.clean({**old, "library": 7, "learned_links": "  b-1234  ", "kits": 5})
    check(got["library"] == 7 and got["learned_links"] == "b-1234" and got["kits"] is None,
          "4C's keys read back as short strings or null", got)
    check(knowledge.clean({**old, "learned_links": "x" * 99})["learned_links"] == "x" * 40, "... at most 40 long")


def _signed_case(rid: str) -> None:
    item = {"part": RB, "condition": "Dented", "condition_tokens": ["Dented"], "remarks": "Replace"}
    data = {"vehicle_info": {"make": "Alphamotors", "model": "One", "plate_number": PLATE},
            "damage_summary": [item], "damaged_parts": [RB],
            "sign_off": {"status": "Signed Off", "signature_date": "2026-11-29T03:00:00+00:00"}}
    db = SessionLocal()
    try:
        db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status="Signed Off", data=data,
                      photo_paths=[], ai_draft={"damage_summary": [dict(item)], "damaged_parts": [RB]}))
        db.commit()
    finally:
        db.close()


# ============================== 3. the stamp never changes a request
def link_group() -> "lc.Group":
    group = lc.Group(area="rear", skill="rear")
    group.photos = [lc.Photo("ph-a", "P02", photo(1), True), lc.Photo("ph-b", "P05", photo(2), True)]
    group.parent_lines = ["- Rear Bumper: hit heavy (Dented, Cracked; Severe; Replace) -- photo P05"]
    group.candidates = [lc.Candidate("C1", BEAM, "- C1: Rear Bumper Beam -- behind the Rear Bumper; hidden; confirm "
                                                 "at strip-down"),
                        lc.Candidate("C2", "Parking Sensor", "- C2: Parking Sensor -- mounted on the Rear Bumper")]
    return group


def photo(i: int) -> str:
    """A photo file: fixed bytes (nothing on these paths decodes them)."""
    path = _tmp / f"photo{i}.jpg"
    if not path.exists():
        path.write_bytes(b"\xff\xd8\xff\xe0measure-4c test photo %d\xff\xd9" % i)
    return str(path)


CALLS = {
    "sort": ("sort", lambda a: triage.triage_photos([("P01", photo(1)), ("P02", photo(2))], actor=ACTOR)),
    "read": ("read", lambda a: extraction.draft_report(
        "A grey car was hit at the rear while parked.", [photo(1), photo(2)], photo_labels=["P03", "P07"],
        photo_hints=[{"kind": "overview", "area": "rear"},
                     {"kind": "damage", "area": "rear-left", "part": RB, "note": "crack"}],
        timeout=120.0, actor=ACTOR)),
    "link": ("link_check", lambda a: lc.ask(link_group(), ACTOR, a, None)),
}


def _image_free(o):
    if isinstance(o, dict):
        return {k: (hashlib.sha256(v.encode()).hexdigest() if k == "data" and isinstance(v, str) else _image_free(v))
                for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_image_free(v) for v in o]
    return o


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()


def _sent(tag: str) -> tuple[dict, dict, dict]:
    """Each call run as its caller runs it, inside a run of its kind:
    ({call: the digest of its requests}, {call: the requests}, {call: its
    AiRun row's stamp})."""
    digests, sent, stamps = {}, {}, {}
    FAKE["on"] = True
    try:
        for name, (kind, fn) in CALLS.items():
            rid = f"m4c-{tag}-{name}"
            with _lock:
                REQUESTS.clear()
            with runs.recorded(rid, kind, ACTOR) as run:
                fn(run.attempts)
            with _lock:
                reqs = list(REQUESTS)
            # The linked check's timeout is what is left of its time box (a clock).
            kept = [_image_free({k: v for k, v in r.items() if not (k == "timeout" and name == "link")}) for r in reqs]
            digests[name], sent[name] = _digest(kept), kept
            db = SessionLocal()
            try:
                row = db.query(AiRun).filter(AiRun.report_id == rid).one()
                stamps[name] = row.knowledge
            finally:
                db.close()
    finally:
        FAKE["on"] = False
    return digests, sent, stamps


def requests_unchanged() -> None:
    wipe()
    listed = [{"part": RB, "condition_tokens": ["Deformed"], "ai_confidence": "High"}]
    table = L1.load_table()
    l1_before = L1.build(listed, [], [], {}, table, L1.Options(mode="on"))

    # State A: no library decision, no switch, the auto-pause off.
    a_digests, a_sent, a_stamps = _sent("a")
    # State B: a library version, a learned link switched off (Rear Bumper ->
    # Rear Bumper Beam, the very part the linked check asks about), the
    # auto-pause on.
    version = decisions(4)
    db = SessionLocal()
    try:
        db.add(LinkSwitch(pair=S.pair_key(RB, BEAM), trigger=RB, companion=BEAM, state=S.OFF, source=S.ADMIN,
                          changed_by=W.admin_id, changed_at=NOW, reason="wrong_pair", detail=None))
        db.commit()
        off = S.off_pairs(db)
    finally:
        db.close()
    with flags(learned_links_auto_pause="on"):
        b_digests, b_sent, b_stamps = _sent("b")
        l1_after = L1.build(listed, [], [], {}, table, L1.Options(mode="on"))
    check(off == {(RB, BEAM)}, "(state B: the learned link Rear Bumper -> Rear Bumper Beam is switched off)", off)
    check(all(a_sent[n] for n in CALLS) and all(b_sent[n] for n in CALLS),
          "each call sent its requests to the fake (no outside connection)", {n: len(a_sent[n]) for n in CALLS})
    for name in CALLS:
        check(a_digests[name] == b_digests[name], f"{name}: the request is byte for byte the same with a library "
              "version, a link switched off and the auto-pause on")
    check(BEAM in json.dumps(b_sent["link"]), "the linked check still asks about the Rear Bumper Beam (a switch "
          "changes no AI request, prompt or list)")
    check(all(a_stamps[n]["library"] is None and b_stamps[n]["library"] == version for n in CALLS),
          "the runs' stamps say which library each ran with: none, then the version",
          ({n: a_stamps[n]["library"] for n in CALLS}, {n: b_stamps[n]["library"] for n in CALLS}, version))
    check(all({k: v for k, v in a_stamps[n].items() if k != "library"}
              == {k: v for k, v in b_stamps[n].items() if k != "library"} for n in CALLS),
          "... and nothing else in them differs (the profile, the prompt hashes, the models)")
    check(all(set(b_stamps[n]) >= STAMP_KEYS and b_stamps[n]["learned_links"] is None and b_stamps[n]["kits"] is None
              for n in CALLS), "each AiRun row's stamp has the 4C keys")
    check(l1_before == l1_after and l1_after, "intake/links.build -- the L1 link table's suggestions -- is the same "
          "with the learned link switched off (FLAG 1: learned links never reach it)",
          [it.get("part") for it in l1_after])

    # The case's stamp, at filing, the AI-accuracy row, the part observations.
    rid = "m4c-b-read"
    _signed_case(rid)
    db = SessionLocal()
    try:
        cs = knowledge.case_stamp(db, rid)
        user = db.get(User, W.admin_id)
        filed = filing.file_case_data(db, {"vehicle_info": {"make": "Alphamotors"}, "damage_summary": []}, user,
                                      ai_draft=None, photo_kinds=None, report_id=rid)
        accuracy.record(db, rid)
        observations.capture(db, rid)
        acc = db.get(AiAccuracy, rid)
        obs = db.query(PartObservation).filter(PartObservation.report_id == rid).all()
        acc_k, obs_k = (acc.knowledge if acc else None), [o.knowledge for o in obs]
    finally:
        db.close()
    check(cs and cs["library"] == version and cs.get("learned_links", "absent") is None
          and cs.get("kits", "absent") is None and cs["profile"] == profile.profile_id(),
          "the case's stamp (data.knowledge at sign-off) has the library version and the 4C keys", cs)
    check(filed.get("knowledge") == cs, "the stamp written at filing is the same", filed.get("knowledge"))
    check(acc_k == cs, "the AI-accuracy row keeps it", acc_k)
    check(obs_k and all(k == cs for k in obs_k), "the part observations keep it", obs_k)

    # A case whose run was stamped before 4C: its stamp reads back as it was.
    old = {"library": None, "links": "L1:06bbebfa", "car_map": None, "prompt": "v1", "models": ["m-1"],
           "profile": "aaaaaaaaaaaa", "lane": "prod", "release": "v2026.12.01"}
    db = SessionLocal()
    try:
        db.add(AiRun(report_id="m4c-old", kind="read", channel="system", status="ok", knowledge=old,
                     attempts=[{"model": "m-1", "outcome": "ok"}]))
        db.commit()
        old_cs = knowledge.case_stamp(db, "m4c-old")
    finally:
        db.close()
    check(old_cs is not None and "learned_links" not in old_cs and "kits" not in old_cs
          and old_cs["library"] is None and old_cs["links"] == "L1:06bbebfa",
          "a case whose runs are from before 4C: its stamp gains no key", old_cs)


# =================================================== 4. the switches
def switches() -> None:
    m = fixture()
    rows_before = learned_rows()
    db = SessionLocal()
    try:
        pv = L.preview(db)
    finally:
        db.close()
    check(pv["switched_off"] == 0 and pv["passing"] == m["passing"] and pv["passing"] > 0
          and not any(r["switched_off"] for r in pv["top"]),
          "(nothing switched: the preview's passing links are the build's)", (pv["passing"], m["passing"]))

    r = switch(W.admin, RB, BOOT, "off", "wrong_pair")
    body = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and body.get("changed") is True and body.get("state") == "off"
          and body.get("pair") == f"{RB}>{BOOT}", "an admin switches Rear Bumper -> Boot Lid off", brief(r))
    rows = switch_rows()
    check(len(rows) == 1 and (rows[0].state, rows[0].source, rows[0].reason, rows[0].changed_by)
          == ("off", "admin", "wrong_pair", W.admin_id) and rows[0].changed_at is not None and rows[0].detail is None,
          "one row: off, by an admin (the account id), when, the reason code",
          [(x.state, x.source, x.reason) for x in rows])
    db = SessionLocal()
    try:
        audit = db.query(AuditEntry).filter(AuditEntry.action == "learned_link_off").all()
        audit_detail = [(a.report_id, a.detail) for a in audit]
    finally:
        db.close()
    check(audit_detail == [(None, f"{RB}>{BOOT}: wrong_pair")], "an audit entry, with no case", audit_detail)
    r = switch(W.admin, RB, BOOT, "off", "rarely_right")
    check(r.status_code == 200 and r.json()["changed"] is False and len(switch_rows()) == 1,
          "off again: unchanged, no second row", brief(r))
    check(with_db(S.off_pairs) == {(RB, BOOT)}, "off_pairs has it")
    # Refused.
    r = switch(W.admin, RB, TAIL_FAMILY, "off", "because I said so")
    check(r.status_code == 400 and code_of(r) == "bad_reason", "free text as a reason: 400 bad_reason", brief(r))
    r = switch(W.admin, RB, TAIL_FAMILY, "maybe", "wrong_pair")
    check(r.status_code == 422, "a state other than off / on: 422", brief(r))
    for trig, comp, why in ((f"other:{TYPED[0]}", RB, "a typed Other name"), ("Bonnet", f"fitting:{TYPED[1]}",
                                                                              "a fitting's wording"),
                            (RB, RB, "a part with itself"), (f"{RB}>x", BOOT, "the separator in a key"),
                            ("component:c-bad key", RB, "a component key that isn't one")):
        r = switch(W.admin, trig, comp, "off", "wrong_pair")
        check(r.status_code == 400 and code_of(r) == "not_switchable", f"{why}: 400 not_switchable", brief(r))
    r = switch(W.admin, RB, "Bonnet", "off", "wrong_pair")
    check(r.status_code == 404 and code_of(r) == "unknown_link", "a pair not in the current counts: 404 unknown_link",
          brief(r))
    r = switch(W.admin, RB, "x" * 121, "off", "wrong_pair")
    check(r.status_code == 422, "a key over 120 characters: 422", brief(r))
    # The reason must fit the change (review-4c L4).
    for state, reason in (("on", "wrong_pair"), ("on", "rarely_right"), ("on", "checking"), ("on", "auto_pause"),
                          ("off", "checked_fine"), ("off", "auto_pause")):
        r = switch(W.admin, RB, BOOT, state, reason)
        check(r.status_code == 400 and code_of(r) == "bad_reason",
              f"switching it {state} because '{reason}': 400 bad_reason (a reason for the other change)", brief(r))
    check(S.REASONS_FOR == {"off": ("wrong_pair", "rarely_right", "checking", "other"), "on": ("checked_fine", "other")}
          and set(S.REASONS_FOR["off"]) | set(S.REASONS_FOR["on"]) == set(S.REASONS),
          "the reasons per change: off -- wrong pair, rarely right, checking, other; on -- checked fine, other")
    check(len(switch_rows()) == 1, "no refused switch wrote a row")
    # Back on ("other" fits either change).
    r = switch(W.admin, RB, BOOT, "on", "other")
    check(r.status_code == 200 and r.json()["changed"] is True, "'other' switches it on", brief(r))
    r = switch(W.admin, RB, BOOT, "off", "other")
    check(r.status_code == 200 and r.json()["changed"] is True, "... and off", brief(r))
    r = switch(W.admin, RB, BOOT, "on", "checked_fine")
    check(r.status_code == 200 and r.json()["changed"] is True and state_of(f"{RB}>{BOOT}") == "on",
          "back on, with its reason", brief(r))
    r = switch(W.admin, RB, "Bonnet", "on", "checked_fine")
    check(r.status_code == 200 and r.json()["changed"] is False, "on for a pair never switched: unchanged", brief(r))
    rows = switch_rows()
    check([(x.state, x.reason) for x in rows] == [("off", "wrong_pair"), ("on", "other"), ("off", "other"),
                                                  ("on", "checked_fine")]
          and [x.id for x in rows] == sorted(x.id for x in rows),
          "the history: each row kept as it was, the newest last (never an update, never a delete)",
          [(x.id, x.state, x.reason) for x in rows])
    check(with_db(S.off_pairs) == set() and learned_rows() == rows_before,
          "nothing switched off now; the learned-link table untouched (off only removes suggestions)",
          learned_rows())

    # Respected: the 4B preview and its API.
    passing_pairs = set(with_db(lambda db: db.query(LearnedLink.trigger, LearnedLink.companion).filter(
        LearnedLink.build_id == m["build_id"], LearnedLink.passes.is_(True), LearnedLink.chosen.is_(True),
        LearnedLink.kind != L.TRIGGER).all()))
    check((RB, TAIL_FAMILY) in passing_pairs, f"(the build has passing links: {sorted(passing_pairs)})")
    r = switch(W.admin, RB, TAIL_FAMILY, "off", "checking")
    check(r.status_code == 200 and r.json()["changed"], "an admin switches a passing link off", brief(r))
    n_off = with_db(lambda db: db.query(LearnedLink).filter(
        LearnedLink.build_id == m["build_id"], LearnedLink.passes.is_(True), LearnedLink.chosen.is_(True),
        LearnedLink.trigger == RB, LearnedLink.companion == TAIL_FAMILY).count())
    pv = with_db(L.preview)
    rows_off = [x for x in pv["top"] if (x["trigger"], x["companion"]) == (RB, TAIL_FAMILY)]
    check(rows_off and all(x["switched_off"] for x in rows_off)
          and not any(x["switched_off"] for x in pv["top"] if (x["trigger"], x["companion"]) != (RB, TAIL_FAMILY)),
          "the 4B preview marks that link switched off, and only it", [(x["trigger"], x["companion"]) for x in rows_off])
    check(pv["switched_off"] == n_off and pv["passing"] == m["passing"] - n_off,
          "... and leaves it out of 'passing'", (pv["passing"], pv["switched_off"], m["passing"], n_off))
    api = W.admin.get("/admin/learned-links").json()
    check(api.get("passing") == pv["passing"] and api.get("switched_off") == n_off,
          "GET /admin/learned-links says the same", {k: api.get(k) for k in ("passing", "switched_off", "state")})
    for trig, comp in sorted(passing_pairs - {(RB, TAIL_FAMILY)}):
        switch(W.admin, trig, comp, "off", "checking")
    pv = with_db(L.preview)
    check(pv["passing"] == 0 and pv["state"] == "none_pass", "every passing link off: no link passes (none_pass)",
          (pv["passing"], pv["state"]))

    # Respected: the 4D report.
    row = {"trigger_weight": 5.0, "companion_weight": 5.0, "signers": 2, "kind": L.PART, "passes": True,
           "why_not": []}
    check(P.p2_link(row, sign_offs=30) == {"status": P.QUALIFIES, "missing": []},
          "(a link meeting every P2 bar qualifies)")
    off_r = P.p2_link({**row, "switched_off": True}, sign_offs=30)
    check(off_r["status"] == P.NOT_YET and [x["code"] for x in off_r["missing"]] == ["switched_off"],
          "switched off: P2 never 'qualifies', and says why", off_r)
    rep = W.admin.get("/admin/promotion-candidates")
    links = rep.json().get("links") if rep.status_code == 200 else None
    mine = [x for x in links or [] if (x.get("trigger"), x.get("companion")) == (RB, TAIL_FAMILY)]
    check(mine and all("switched_off" in [y["code"] for y in x["missing"]] for x in mine),
          "GET /admin/promotion-candidates: the switched-off link is 'not yet', switched_off among what is missing",
          mine[:1] or brief(rep))
    # A component's best link: one still on.
    component(COMP2_KEY, COMP2_NAME)
    add_links(m, [("Bonnet", f"component:{COMP2_KEY}", L.PART, 10, 9, True),
                  ("Front Bumper", f"component:{COMP2_KEY}", L.PART, 10, 3, False)])
    best = with_db(P.component_links, m["build_id"], {COMP2_KEY})[COMP2_KEY]
    check(best["trigger"] == "Bonnet" and best["switched_off"] is False, "(a component's best link: the passing one)",
          best)
    switch(W.admin, "Bonnet", f"component:{COMP2_KEY}", "off", "wrong_pair")
    best = with_db(P.component_links, m["build_id"], {COMP2_KEY})[COMP2_KEY]
    check(best["trigger"] == "Front Bumper" and best["switched_off"] is False,
          "that one switched off: the best link is the one still on", best)
    switch(W.admin, "Front Bumper", f"component:{COMP2_KEY}", "off", "wrong_pair")
    best = with_db(P.component_links, m["build_id"], {COMP2_KEY})[COMP2_KEY]
    check(best["trigger"] == "Bonnet" and best["switched_off"] is True,
          "both off: the best of them, marked switched off", best)
    check(learned_rows() == rows_before + 2, "the learned-link table: only the rows these checks wrote, none deleted")


# ======================================== 5. the auto-pause's maths
def maths() -> None:
    check((S.MIN_SHOWINGS, S.MAX_RATE) == (10, 0.20), "the rule: under 20% after 10 showings")
    cases = {(9, 0): False, (9, 1): False, (10, 0): True, (10, 1): True, (10, 2): False, (10, 3): False,
             (11, 2): True, (19, 3): True, (20, 3): True, (20, 4): False, (21, 4): True, (100, 19): True,
             (100, 20): False, (0, 0): False}
    for (n, k), want in cases.items():
        check(S.weak(n, k) is want, f"{k} hits in {n} showings: {'weak' if want else 'not weak'}")
    check(S.hit_rate(0, 0) is None and S.hit_rate(10, 2) == 0.2 and S.hit_rate(10, 12) == 1.0
          and S.hit_rate(10, -1) == 0.0, "the hit rate: none with no showing; hits never above the showings")
    # As the page shows it: never rounded up to the bar (review-4c N3).
    check(S.weak(25000, 4999) and S.rate_shown(25000, 4999) == 0.1999 and S.rate_shown(10, 2) == 0.2
          and S.rate_shown(12, 2) == 0.1667 and S.rate_shown(0, 0) is None,
          "the rate shown: 4,999 of 25,000 (19.996%, weak) is 0.1999, never 0.2; 2 of 10 is 0.2",
          (S.rate_shown(25000, 4999), S.rate_shown(10, 2)))
    # The day a switch was made, in Malaysia time (review-4c N4).
    check(S._day(datetime(2026, 11, 30, 17, 30)) == "2026-12-01" and S._day(datetime(2026, 11, 30, 15, 59)) == "2026-11-30"
          and S._day("2026-11-30T16:00:00+00:00") == "2026-12-01" and S._day(None) is None and S._day("x") is None,
          "a switch's day is the Malaysia day (17:30 UTC on 30 Nov is 1 Dec, 01:30 MYT)")


# ============================================= 6. the auto-pause
def auto_pause() -> None:
    m = fixture()
    # Off (the default): nothing at all.
    check(S.run_due(NOW) is None and S.run_due(NOW, force=True) is None and not switch_rows()
          and with_db(S.last_run) is None, "the switch off: no run, no row, no facts (even forced)")
    view = with_db(S.measure)
    check(view["auto_pause"]["switch"] == "off" and view["auto_pause"]["would_pause"] == len(WEAK_PAIRS)
          and view["auto_pause"]["not_switchable"] == NOT_SWITCHABLE,
          "the page says what it would pause now", view["auto_pause"])
    # An admin set Bonnet -> Fog Lamp (weak) back on: the auto-pause leaves it.
    switch(W.admin, "Bonnet", "Fog Lamp", "off", "checking")
    switch(W.admin, "Bonnet", "Fog Lamp", "on", "checked_fine")
    admin_rows = len(switch_rows())
    with flags(learned_links_auto_pause="on"):
        with flags(learned_links_rebuild="off"):
            check(S.run_due(NOW) is None, "the 4B rebuild off: no run")
        facts = S.run_due(NOW)
        rows = switch_rows()[admin_rows:]
        check(facts and facts["paused"] == len(WEAK_PAIRS) - 1 and facts["admin_set"] == 1
              and facts["already_off"] == 0 and facts["not_switchable"] == NOT_SWITCHABLE
              and facts["weak"] == len(WEAK_PAIRS) + NOT_SWITCHABLE and facts["build_id"] == m["build_id"],
              "on: the weak, switchable pairs paused; the one an admin set left; typed names and fittings counted",
              facts)
        check({x.pair for x in rows} == WEAK_PAIRS - {"Bonnet>Fog Lamp"}, "exactly those pairs",
              sorted(x.pair for x in rows))
        check(all((x.state, x.source, x.reason, x.changed_by) == ("off", "auto_pause", "auto_pause", None)
                  and x.changed_at is not None for x in rows),
              "recorded as an admin's off is: a row each (off, by the auto-pause, when, its reason code)")
        boot = next((x for x in rows if x.pair == f"{RB}>{BOOT}"), None)
        check(boot is not None and boot.detail and set(boot.detail) == {"showings", "hits", "rate", "level", "hit",
                                                                        "min_showings", "max_rate", "fingerprint"}
              and (boot.detail["showings"], boot.detail["hits"], boot.detail["rate"]) == (12, 2, 0.1667)
              and boot.detail["fingerprint"] == m["fingerprint"],
              "with its numbers: 2 hits in 12 showings, the rule, the build -- counts and keys only",
              boot.detail if boot else None)
        off = with_db(S.off_pairs)
        check({S.pair_key(t, c) for t, c in off} == WEAK_PAIRS - {"Bonnet>Fog Lamp"}
              and state_of("Bonnet>Fog Lamp") == "on", "off_pairs has them; the admin's pair stays on")
        not_weak = ["Bonnet>Grille", "Bonnet>Headlamp", "Bonnet>Wing", f"{RB}>{BEAM}", f"{RB}>{TAIL_FAMILY}"]
        check(all(state_of(p) == "on" for p in not_weak), "20% after 10, 9 showings, 20% after 20, 3 of 12 and a "
              "passing link: left on")
        check(not any(x.trigger.startswith(("other:", "fitting:")) or x.companion.startswith(("other:", "fitting:"))
                      for x in switch_rows()), "no row ever holds a typed name or a fitting's wording")
        pv = with_db(L.preview)
        check(all(x["switched_off"] for x in pv["top"] if (x["trigger"], x["companion"]) in off),
              "the 4B preview shows them switched off")
        last = with_db(S.last_run)
        check(last and last["build_id"] == m["build_id"] and last["paused"] == facts["paused"],
              "the run's facts kept (counts only)", last)
        check(S.run_due(NOW) is None and len(switch_rows()) == admin_rows + len(rows),
              "run again on the same build: nothing (once per build)")
        again = S.run_due(NOW, force=True)
        check(again and again["paused"] == 0 and again["already_off"] == len(rows) and again["admin_set"] == 1,
              "forced: the paused ones already off, nothing written twice", again)
        # An admin turns a paused pair back on: the auto-pause never switches it again.
        switch(W.admin, RB, BOOT, "on", "checked_fine")
        again = S.run_due(NOW, force=True)
        check(again and again["paused"] == 0 and again["admin_set"] == 2 and state_of(f"{RB}>{BOOT}") == "on",
              "a pair an admin set back on stays on (only an admin switches it again)", again)
        # A new build: run again.
        rebuild(now=NOW + DAY)
        new = meta()
        facts = S.run_due(NOW + DAY)
        check(new["build_id"] != m["build_id"] and facts and facts["build_id"] == new["build_id"]
              and facts["paused"] == 0 and facts["already_off"] == 1 and facts["admin_set"] == 1,
              "the next build: it runs again (the Tail Lamp's still off, the admin's still on)", facts)
        check(not any(x.state == "on" and x.source == "auto_pause" for x in switch_rows()),
              "the auto-pause never switched a pair on")
        wipe()
        check(S.run_due(NOW) is None, "no build: no run")


# ============== 6c. a pair that passes elsewhere is never paused
def passing_elsewhere() -> None:
    """review-4c L1: one switch stops a pair at every level and hit band
    (FLAG 2), so a weak any-hit row must not stop the same pair's passing
    heavy-hit row. (58758d4 paused the pair.)"""
    m = fixture()
    hinge = "Bonnet>Hinge"
    add_links(m, [("Bonnet", "Hinge", L.PART, 10, 9, True, "heavy"),   # 9 of 10 on a heavy hit: passes
                  ("Bonnet", "Hinge", L.PART, 12, 2, False, "any")])   # 2 of 12 on any hit: weak
    view = with_db(S.measure)
    rows = links_of(view, "Bonnet", "Hinge")
    weak_row = next((x for x in rows if x["hit"] == "any"), None)
    check(weak_row and weak_row["weak"] and weak_row.get("passing_elsewhere") is True
          and all(x.get("passing_elsewhere") for x in rows),
          "the page: the any-hit row is weak, and its pair passes elsewhere", rows)
    check(view["auto_pause"]["would_pause"] == len(WEAK_PAIRS) and view["auto_pause"].get("passing_elsewhere") == 1,
          "it would not pause that pair (counted as passing elsewhere)", view["auto_pause"])
    with flags(learned_links_auto_pause="on"):
        facts = S.run_due(NOW)
    check(facts and facts.get("passing_elsewhere") == 1 and facts["paused"] == len(WEAK_PAIRS)
          and facts["weak"] == len(WEAK_PAIRS) + NOT_SWITCHABLE + 1,
          "the auto-pause leaves it on; the other weak pairs paused", facts)
    check(state_of(hinge) == "on" and (("Bonnet", "Hinge") not in with_db(S.off_pairs))
          and not any(x.pair == hinge for x in switch_rows()), "no row for it: Bonnet -> Hinge stays on")
    pv = with_db(L.preview)
    top = [x for x in pv["top"] if (x["trigger"], x["companion"]) == ("Bonnet", "Hinge")]
    passing_row = next((x for x in top if x["passes"]), None)
    check(passing_row and not passing_row["switched_off"]
          and "switched_off" not in [y["code"] for y in P.p2_link(passing_row, sign_offs=30)["missing"]],
          "the 4B preview still shows its heavy-hit link passing, and the 4D report never says 'switched off'",
          passing_row)
    last = with_db(S.measure)["auto_pause"]["last_run"]
    check(last and last.get("passing_elsewhere") == 1 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", last.get("on") or ""),
          "the run's facts on the page: passing elsewhere 1, its Malaysia day", last)


# ============== 6d. "passes elsewhere" is 4B's passing: a level the cars use, this build
def passing_as_4b_counts() -> None:
    """review-4c R-L1 and R-N3: a pair is "passing elsewhere" only by a row
    4B itself counts as passing -- at a level the back-off uses (chosen),
    in the current build. A passing row at a level no counted car uses, or
    one an interrupted clean-up left from an old build, doesn't keep a weak
    pair on. (5927c27 left the first pair on, saying "passes elsewhere".)"""
    m = fixture()
    unused, old = ("Bonnet", "Windscreen"), ("Bonnet", "Wiper")
    old_build = "old-build-made-up-0001"
    # R-L1: all cars, 9 of 10, passes -- but no counted car uses that level
    # (not chosen); the model's level, the one the cars use: 1 of 15, weak.
    add_links(m, [(*unused, L.PART, 10, 9, True)], chosen=False)
    add_links(m, [(*unused, L.PART, 15, 1, False)], level="make_model_body", make=MAKE, model_key=MODEL_KEY,
              body_type=BODY)
    # R-N3: weak in this build; passing (chosen) only in an old build's row.
    add_links(m, [(*old, L.PART, 12, 1, False)])
    add_links(m, [(*old, L.PART, 10, 9, True)], build_id=old_build)
    pairs = {S.pair_key(*unused), S.pair_key(*old)}
    found = with_db(lambda db: db.query(LearnedLink.id).filter(LearnedLink.build_id == old_build,
                                                               LearnedLink.passes.is_(True)).count())
    check(found == 1 and S.pair_key(*old) in with_db(S._passing_pairs, old_build),
          "the old build's passing row is there (it would count if any build's rows did)", found)
    check(not (pairs & with_db(S._passing_pairs, m["build_id"])),
          "neither pair passes in this build as 4B counts passing", sorted(with_db(S._passing_pairs, m["build_id"])))
    pv = with_db(L.preview)
    check(not any((x["trigger"], x["companion"]) in (unused, old) and x["passes"] for x in pv["top"]),
          "the 4B preview shows no passing row for either", [x for x in pv["top"] if x["trigger"] == "Bonnet"])
    view = with_db(S.measure)
    rows = {pair: links_of(view, *pair) for pair in (unused, old)}
    check(len(rows[unused]) == 1 and rows[unused][0]["level"] == "make_model_body" and rows[unused][0]["weak"]
          and rows[unused][0]["passing_elsewhere"] is False,
          "R-L1: the page shows the level the cars use, weak, and never 'passes elsewhere'", rows[unused])
    check(len(rows[old]) == 1 and rows[old][0]["weak"] and rows[old][0]["passing_elsewhere"] is False,
          "R-N3: an old build's passing row doesn't make it 'pass elsewhere'", rows[old])
    check(view["auto_pause"]["would_pause"] == len(WEAK_PAIRS) + 2 and view["auto_pause"]["passing_elsewhere"] == 0,
          "it would pause both, and counts none as passing elsewhere", view["auto_pause"])
    with flags(learned_links_auto_pause="on"):
        facts = S.run_due(NOW)
    check(facts and facts["paused"] == len(WEAK_PAIRS) + 2 and facts["passing_elsewhere"] == 0
          and facts["weak"] == len(WEAK_PAIRS) + NOT_SWITCHABLE + 2,
          "the auto-pause pauses both with the fixture's weak pairs", facts)
    autos = {x.pair: x for x in switch_rows() if x.source == "auto_pause"}
    check(all(state_of(p) == "off" and p in autos for p in pairs)
          and autos[S.pair_key(*unused)].detail.get("level") == "make_model_body"
          and autos[S.pair_key(*old)].detail.get("level") == "all",
          "both off, each recorded with the weak row it was paused for",
          {p: (state_of(p), autos[p].detail if p in autos else None) for p in pairs})


def the_sweep() -> None:
    wipe()
    for i in range(12):
        extra = [part(TAIL, "added")] + ([part(BOOT, "added")] if i < 2 else [part(BOOT, "dismissed")] if i < 5 else [])
        add_case([part(RB, hit="heavy"), *extra], signer=f"acct-{i % 2}")
    t0 = datetime.now(timezone.utc)
    out = cleanup.sweep(t0)
    check(out.get("learned_links") and "auto_pause" not in out and not switch_rows(),
          "the sweep with the switch off: the rebuild, no auto-pause, no row", sorted(out))
    with flags(learned_links_auto_pause="on"):
        out = cleanup.sweep(t0 + timedelta(minutes=5))
        check(out.get("learned_links") is None and out.get("auto_pause")
              and out["auto_pause"]["paused"] == 2 and out["auto_pause"]["build_id"] == meta()["build_id"],
              "switched on: the next sweep pauses the build's 2 weak links (Boot Lid after the Rear Bumper and after "
              "the Tail Lamp)", out.get("auto_pause"))
        out = cleanup.sweep(t0 + timedelta(minutes=10))
        check("auto_pause" in out and out["auto_pause"] is None, "the next sweep: nothing (the same build)",
              out.get("auto_pause"))
        # A failure never stops the sweep and logs no value.
        real = S.pause_weak

        def broken(*_a, **_kw):
            raise RuntimeError(f"broken with {PLATE}")

        S.pause_weak = broken
        try:
            rebuild(now=NOW + DAY)
            with captured("app.parts.link_switches") as cap:
                out = cleanup.sweep(t0 + timedelta(minutes=15))
        finally:
            S.pause_weak = real
        check(out.get("auto_pause", "absent") is None, "a failing auto-pause: the sweep still ends", out)
        check(cap.lines and "RuntimeError" in cap.lines[0] and not any(PLATE in x for x in cap.lines),
              "logged by its kind and where only, no value", cap.lines)


# ================================== 7. GET /admin/ai-accuracy/measure
# C1's "<prompt_sha>/<schema_sha>" of a read (made up): A, then B -- the
# prompt's text changed in code under the same label "v1".
READ_A = ["1111111111111111/2222222222222222"]
READ_B = ["3333333333333333/2222222222222222"]


def _accuracy_rows() -> dict:
    """Signed-off cases' AI-accuracy rows with made-up stamps: two of
    version A (one from before 4C, one after: the same AI-facing keys and
    read; the sort's hashes differ, which the read hash leaves out), one of
    version B (another link table), one of version C (A's keys and label,
    but the read sent another prompt: review-4c L3), one from before 2B (no
    stamp), and one of a case no longer signed off (not counted)."""
    a_old = {"library": 1, "links": "L1:aaaaaaaa", "car_map": None, "prompt": "v1", "models": ["m-1"],
             "profile": "aaaaaaaaaaaa", "lane": "prod", "release": "v2026.12.01",
             "prompts": {"sort": ["9999999999999999/8888888888888888"], "read": READ_A}}
    a_new = {**a_old, "library": 4, "learned_links": None, "kits": None, "release": "v2026.12.05",
             "prompts": {"read": READ_A, "redraft": READ_A}}
    b = {**a_new, "library": 5, "links": "L1:bbbbbbbb"}
    c = {**a_new, "release": "v2026.12.06", "prompts": {"read": READ_B}}
    out = {}
    for name, stamp, days, damage, sugg, status in (
            ("c", c, 2, {"kept": 4, "removed": 0, "added": 0}, {"shown": 1, "added": 1, "dismissed": 0},
             "Signed Off"),
            ("a_old", a_old, 40, {"kept": 3, "removed": 1, "added": 1}, {"shown": 4, "added": 1, "dismissed": 2},
             "Signed Off"),
            ("a_new", a_new, 5, {"kept": 2, "removed": 0, "added": 2}, {"shown": 2, "added": 1, "dismissed": 1},
             "Signed Off"),
            ("b", b, 3, {"kept": 1, "removed": 1, "added": 0}, {"shown": 0, "added": 0, "dismissed": 0}, "Signed Off"),
            ("none", None, 100, {"kept": 1, "removed": 0, "added": 0}, {}, "Signed Off"),
            ("reopened", a_new, 1, {"kept": 9, "removed": 9, "added": 9}, {}, "confirmed")):
        rid = add_case([], status=status)
        db = SessionLocal()
        try:
            db.add(AiAccuracy(report_id=rid, signed_off_at=NOW - days * DAY, models=["m-1"],
                              metrics={"damage": damage, "suggestions": sugg}, version=1, knowledge=stamp))
            db.commit()
        finally:
            db.close()
        out[name] = rid
    return out


def measure_api() -> None:
    url = "/admin/ai-accuracy/measure"
    r = W.out.get(url)
    check(r.status_code == 401, "signed out: 401", brief(r))
    for who, c in (("a staff member who sees every case", W.staff), ("a plain account", W.plain)):
        r = c.get(url)
        check(r.status_code == 403, f"{who}: 403", brief(r))
        r = switch(c, RB, BOOT, "off", "wrong_pair")
        check(r.status_code == 403, f"{who}: POST /admin/link-switches 403", brief(r))
    r = switch(W.out, RB, BOOT, "off", "wrong_pair")
    check(r.status_code == 401, "signed out: POST /admin/link-switches 401", brief(r))

    # The honest states.
    wipe()
    with flags(learned_links_rebuild="off"):
        ll = W.admin.get(url).json()["learned_links"]
        check(ll["state"] == "off" and ll["switch"] == "off" and ll["links"] == [] and ll["shadow"] is True,
              "4B's switch off: 'off', no links", ll["state"])
    ll = W.admin.get(url).json()["learned_links"]
    check(ll["state"] == "not_built" and ll["links"] == [], "on, never built: 'not_built'", ll["state"])
    rebuild()
    ll = W.admin.get(url).json()["learned_links"]
    check(ll["state"] == "no_showings" and ll["links"] == [] and ll["built_at"], "built from no case: 'no_showings'",
          ll["state"])

    m = fixture()
    # Two more cases for the per-component rates (after the build: the
    # learned links stay the fixture's): a typed Other name kept, a library
    # component added from a suggestion, a Rear Bumper the person removed.
    add_case([part(RB, hit="heavy"), part(OTHER_PART, other_name=TYPED[2]),
              part(OTHER_PART, "added", prompted=True, other_name=TYPED[3], component_key=COMP_KEY)])
    add_case([part(RB, "removed", hit="heavy")])
    ids = _accuracy_rows()
    r = W.admin.get(url)
    check(r.status_code == 200, "an admin: 200", brief(r))
    body = r.json()
    ll, comps, vers = body["learned_links"], body["components"], body["versions"]
    check(ll["state"] == "ready" and ll["fingerprint"] == m["fingerprint"] and ll["counted_cases"] == 12
          and ll["measured"] > 0 and ll["weak"] > 0, "built: 'ready', with the build's fingerprint and cases",
          {k: ll.get(k) for k in ("state", "counted_cases", "measured", "weak")})
    boot = links_of(ll, RB, BOOT)
    check(boot and all((x["showings"], x["hits"], x["hit_rate"], x["weak"], x["switchable"], x["switch"])
                       == (12, 2, 0.1667, True, True, "on") for x in boot)
          and boot[0]["pair"] == f"{RB}>{BOOT}" and boot[0]["dismissed"] == 3,
          "per link: showings, hits, the hit rate, weak, switchable, its switch", boot[:1])
    check(ll["links"][0]["weak"] and [x["weak"] for x in ll["links"]] == sorted((x["weak"] for x in ll["links"]),
                                                                              reverse=True),
          "the weak ones first")
    typed = links_of(ll, "Bonnet", f"{OTHER_PART} (a typed name)")
    fit = links_of(ll, "Bonnet", "A fitting (typed wording)")
    check(typed and fit and all(x["switchable"] is False and x["pair"] is None and x["companion_key"] is None
                                for x in typed + fit),
          "a typed name or a fitting: shown as such, no key, not switchable", (typed, fit))
    comp = links_of(ll, "Bonnet", f"{OTHER_PART}: {COMP_NAME}")
    check(comp and comp[0]["companion_key"] == f"component:{COMP_KEY}" and comp[0]["switchable"],
          "a library component by its library name, switchable by its key", comp[:1])
    check(ll["auto_pause"]["switch"] == "off" and ll["auto_pause"]["rule"] == {"min_showings": 10, "max_rate": 0.2}
          and ll["auto_pause"]["last_run"] is None and ll["auto_pause"]["would_pause"] == len(WEAK_PAIRS),
          "the auto-pause: off, its rule, no run yet, what it would pause", ll["auto_pause"])
    # Switch through the page's own POST: the answer carries the new view.
    r = switch(W.admin, "Bonnet", f"component:{COMP_KEY}", "off", "rarely_right")
    view = r.json().get("learned_links") if r.status_code == 200 else {}
    off = (view or {}).get("off") or []
    check(r.status_code == 200 and off and off[0]["by"] == "admin" and off[0]["reason"] == "rarely_right"
          and off[0]["in_build"] is True and off[0]["companion"] == f"{OTHER_PART}: {COMP_NAME}"
          and re.fullmatch(r"\d{4}-\d{2}-\d{2}", off[0]["on"] or "") is not None,
          "switched off: listed with 'an admin', the day and the reason", off[:1] or brief(r))
    with flags(learned_links_auto_pause="on"):
        S.run_due(NOW)
    ll = W.admin.get(url).json()["learned_links"]
    check(ll["auto_pause"]["last_run"] and "build_id" not in ll["auto_pause"]["last_run"]
          and ll["auto_pause"]["last_run"]["paused"] == len(WEAK_PAIRS) - 1
          and {x["by"] for x in ll["history"]} == {"admin", "auto_pause"},
          "after a run: its counts (no build id), the history by 'an admin' and 'the auto-pause'",
          ll["auto_pause"]["last_run"])

    rows = {x["key"]: x for x in comps["rows"]}
    rbr = rows.get(RB)
    check(rbr and (rbr["kept"], rbr["removed"], rbr["ai_found"], rbr["cases"]) == (13, 1, 14, 14)
          and rbr["hit_rate"] == round(13 / 14, 4) and rbr["found_rate"] == 1.0,
          "per component: the Rear Bumper -- right 13 of 14 times listed, found all it kept", rbr)
    tl = rows.get(TAIL_FAMILY)
    check(tl and tl["missed"] == 12 and tl["hit_rate"] is None and tl["found_rate"] == 0.0,
          "the Tail Lamp: added by hand 12 times, never found", tl)
    bl = rows.get(BOOT)
    check(bl and (bl["missed"], bl["dismissed"], bl["suggested"], bl["suggestion_rate"]) == (2, 3, 3, 0.0),
          "the Boot Lid: suggested 3 times, never taken", bl)
    oth = rows.get(M.OTHER_KEY)
    check(oth and oth["component"] == M.OTHER_LABEL and oth["kept"] == 1, "typed Other names: one row, never named",
          oth)
    cmp_ = rows.get(f"component:{COMP_KEY}")
    check(cmp_ and cmp_["component"] == f"{OTHER_PART}: {COMP_NAME}" and cmp_["from_suggestion"] == 1
          and cmp_["suggestion_rate"] == 1.0, "a library component by its library name", cmp_)
    check(comps["cases"] == 14, "the cases counted: the 14 signed off with observations", comps["cases"])

    groups = vers["groups"]
    check(vers["cases"] == 5 and vers["groups_total"] == 4 and len(groups) == 4,
          "versions: 5 signed-off cases in 4 groups (the reopened case left out)",
          {k: vers[k] for k in ("cases", "groups_total")})
    g_c, g_b, g_a, g_none = groups if len(groups) == 4 else (None, None, None, None)
    hash_a = hashlib.sha256("|".join(READ_A).encode()).hexdigest()[:8]
    hash_b = hashlib.sha256("|".join(READ_B).encode()).hexdigest()[:8]
    check(g_c and g_c["cases"] == 1 and g_c["version"]["prompt"] == "v1" and g_c["version"]["read_hash"] == hash_b
          and g_c["releases"] == ["v2026.12.06"],
          "the newest first: a prompt changed in code under the same label 'v1' is its own version (the read's "
          "hash, 8 hex), with its release", g_c)
    check(g_b and g_b["version"]["links"] == "L1:bbbbbbbb" and g_b["cases"] == 1, "another link table: its own", g_b)
    check(g_a and g_a["cases"] == 2 and g_a["library"] == {"from": 1, "to": 4}
          and g_a["version"] == {"profile": "aaaaaaaaaaaa", "links": "L1:aaaaaaaa", "car_map": None, "prompt": "v1",
                                 "read_hash": hash_a, "learned_links": None, "kits": None}
          and (g_a["first_month"], g_a["last_month"]) == ("2026-10", "2026-11")
          and g_a["releases"] == ["v2026.12.05", "v2026.12.01"],
          "a stamp from before 4C groups with one after it when nothing the AI sees changed (a redraft sending the "
          "same, another sort: the same read); the library a range, the releases listed, neither split on", g_a)
    check(M.read_hash({"prompts": {"read": READ_A + READ_A}}) == hash_a and M.read_hash({}) is None
          and M.read_hash({"prompts": {"sort": READ_B}}) is None,
          "the read hash: the reading steps' entries once each; none from before C1")
    check(g_a and g_a["damage"] == {"kept": 5, "removed": 1, "added": 3} and g_a["rates"]["parts_kept"] == round(5 / 9, 4)
          and g_a["suggestions"] == {"shown": 6, "added": 2, "dismissed": 3, "hit_rate": round(2 / 6, 4)},
          "each group's counts and rates", g_a)
    check(g_none and g_none["stamped"] is False and g_none["version"] is None and g_none["cases"] == 1,
          "a case from before the stamp: its own group", g_none)

    # No personal data anywhere.
    blob = W.admin.get(url).text
    db = SessionLocal()
    try:
        report_ids = [rid for (rid,) in db.query(Report.id)]
    finally:
        db.close()
    leaks = [s for s in (PLATE, VIN, OWNER, ADMIN_NAME, W.admin_email, W.admin_id, "CL 93", *TYPED, *report_ids)
             if s and s in blob]
    check(report_ids and not leaks, "no case id, Our Ref, plate, VIN, name, email, account id or typed text in the "
          "output", leaks)
    blob = json.dumps(with_db(S.last_run)) + json.dumps([x.detail for x in switch_rows()])
    check(not any(s in blob for s in (PLATE, VIN, *report_ids, *TYPED)), "nor in the run's facts or the rows' numbers")
    check(set(ids) == {"a_old", "a_new", "b", "c", "none", "reopened"}, "(the accuracy rows)")


# ================================== 8. the migration, run twice
def migration() -> None:
    wipe()
    db = SessionLocal()
    try:
        db.add(LinkSwitch(pair="Bonnet>Grille", trigger="Bonnet", companion="Grille", state="off", source="admin",
                          changed_by=None, changed_at=NOW, reason="checking", detail=None))
        db.commit()
    finally:
        db.close()
    with engine.connect() as conn:
        marks_before = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    init_db()
    init_db()
    insp = inspect(engine)
    indexes = {i["name"] for i in insp.get_indexes("link_switches")}
    check(len(switch_rows()) == 1 and "ix_link_switches_pair" in indexes,
          "init_db run twice more: no error, the row kept, the index there", indexes)
    cols = {c["name"]: c for c in insp.get_columns("link_switches")}
    check(set(cols) == {"id", "pair", "trigger", "companion", "state", "source", "changed_by", "changed_at", "reason",
                        "detail"} and cols["changed_by"]["nullable"] and cols["detail"]["nullable"],
          "the table's columns", sorted(cols))
    check("knowledge" in {c["name"] for c in insp.get_columns("ai_runs")}, "ai_runs.knowledge is there (step 2B's)")
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_link_switches_pair"))
        conn.execute(text("DROP TABLE link_switches"))
    gone = "link_switches" not in inspect(engine).get_table_names()
    check(gone and with_db(S.off_pairs_safe) == set(), "an older database (no table): off_pairs_safe reads none, "
          "never fails")
    db = SessionLocal()
    try:
        pv = L.preview(db)
    finally:
        db.close()
    check(pv["switched_off"] == 0, "... nor the 4B preview")
    init_db()
    insp = inspect(engine)
    check("link_switches" in insp.get_table_names()
          and "ix_link_switches_pair" in {i["name"] for i in insp.get_indexes("link_switches")},
          "init_db makes the table and its index")
    init_db()
    with engine.connect() as conn:
        marks_after = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    check(marks_after == marks_before, "no one-time data step (an older release still rolls back)",
          marks_after - marks_before)
    db = SessionLocal()
    try:
        db.add(LinkSwitch(pair="Bonnet>Grille", trigger="Bonnet", companion="Grille", state="off", source="admin",
                          changed_by=None, changed_at=NOW, reason="checking", detail=None))
        db.commit()
    finally:
        db.close()
    check(len(switch_rows()) == 1, "the new table takes rows")


# ============================== 9. nothing else reads the switches
def readers() -> None:
    app_dir = ROOT / "app"
    # Code that uses them (an import or the model), not a docstring naming them.
    uses = re.compile(r"(?m)^\s*(?:from\s+\S+\s+)?import\s+.*\blink_switches\b|link_switches import|\bLinkSwitch\b")
    users = sorted(str(p.relative_to(app_dir)).replace("\\", "/") for p in app_dir.rglob("*.py")
                   if uses.search(p.read_text(encoding="utf-8")))
    check(set(users) == {"reports/models.py", "reports/db.py", "parts/link_switches.py", "parts/learned_links.py",
                         "intake/cleanup.py", "api/measure.py"},
          "only the table (models, db's index), the switches' own module, the 4B preview (off_pairs; the 4D report "
          "reads them through it), the sweep and the Measure API use them", users)
    reads = re.compile(r"(?m)^\s*(?:from\s+\S+\s+)?import\s+.*\b(?:link_switches|learned_links|measure)\b"
                       r"|\bLinkSwitch\b|\bLearnedLink\b")
    readers_ = [rel for rel in ("intake/links.py", *(f"ai/{p.name}" for p in sorted((app_dir / "ai").glob("*.py"))))
                if reads.search((app_dir / rel).read_text(encoding="utf-8"))]
    # The 5A tripwire (review-4c L2): when learned links reach suggestions,
    # whatever builds them must leave out the pairs switched off.
    check(not readers_, "no AI module, nor the L1 link builder (intake/links.py), reads a switch, a learned link or "
          "the Measure page -- 5A: whatever builds learned suggestions MUST leave out the pairs switched off by "
          "calling link_switches.off_pairs(db) (test that here before widening this check)", readers_)
    knowledge_src = (app_dir / "reports" / "knowledge.py").read_text(encoding="utf-8")
    check(not re.search(r"link_switches|LinkSwitch|LearnedLink|import learned_links", knowledge_src),
          "the stamp reads no switch and no learned link")
    src = (app_dir / "parts" / "link_switches.py").read_text(encoding="utf-8")
    deletes = re.findall(r"query\(LinkSwitch\)[^\n]*\.delete\(|delete\(LinkSwitch\)", src)
    updates = re.findall(r"update\(LinkSwitch\)[^\n]*", src)
    check(not deletes and updates == ["update(LinkSwitch).where(LinkSwitch.id == -1).values(state=LinkSwitch.state)"],
          "the switches are never deleted or updated (the one UPDATE is the write lock, matching no row)", updates)
    check(not GEMINI, "no Gemini call anywhere", GEMINI)


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("1. the auto-pause ships off; the detection profile", switch_and_profile),
        ("2. the stamp's contents", stamp_contents),
        ("3. the stamp never changes a request; links.build untouched", requests_unchanged),
        ("4. the switches: off, on, refused, respected", switches),
        ("5. the auto-pause's maths", maths),
        ("6. the auto-pause", auto_pause),
        ("6b. the cleanup sweep runs it", the_sweep),
        ("6c. a pair that passes elsewhere is never paused (review-4c L1)", passing_elsewhere),
        ("6d. passing elsewhere is 4B's passing (review-4c R-L1, R-N3)", passing_as_4b_counts),
        ("7. GET /admin/ai-accuracy/measure", measure_api),
        ("8. the migration, run twice", migration),
        ("9. nothing else reads the switches", readers),
    ):
        run_section(name, fn)
    _section["name"] = "end"
    check(not GEMINI, "no Gemini call outside the fake (section 3)", GEMINI)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main_())
