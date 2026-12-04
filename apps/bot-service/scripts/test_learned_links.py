"""Step 4B "Learn in shadow" (K3): the learned links (app/parts/
learned_links.py, models.LearnedLink, intake/cleanup.py's daily step,
app/api/learned_links.py). Plan: plans/2026-11-23-report-and-parts/
4B-plan.md.

    python scripts/test_learned_links.py

Checked:
  1. the Wilson lower bound against known values and the formula; the
     calendar months the decay counts
  2. every threshold at its boundary: 4 vs 5 cases with the trigger, 2 vs 3
     with the companion, 1 vs 2 signers (of the cases WITH the companion),
     the Wilson bound just under / at / over its minimum; a row below them
     still stored, passes false, with its reasons
  3. decay: a case 18 months and a day old counts 0.5, one a day short of
     it 1; "last seen" is the newest
  4. the back-off picks make+model+body, make+body, body+impact end, then
     all cars, by the minimum cases; twins merged in the model key
  5. the echo guard: a part added from a suggestion neither raises a link
     nor counts against it; a prompted trigger is no trigger; kept AI finds
     count; dismissed L1 linked parts are negative evidence (a
     parts-catalogue link's are not); fitting links are counted but never
     pass
  6. seeds: an observation of a seeded component is no evidence, a
     person's component is; nothing reads the components table
  7. the exclusion list: a case whose Our Ref is an imported report's CL
     number, and LEARNED_LINKS_EXCLUDE's ids, are never evidence; only
     confirmed cases count; a bad id stops the start
  8. "as of a date" and "without these cases"; the fingerprint the same for
     the same evidence (any order, any build date), another for another
  9. end to end through the API: signed-off cases, then a delete and a
     reopen -- AT ONCE after each (no sweep, no rebuild asked) the table
     equals the build that left the case out, fingerprint and rows, the
     Other name typed only in that case gone, with no plate, VIN, name or
     case id in the table or its facts
  9b. a case leaving: a case without observations rebuilds nothing; switch
     off, a delete leaves the table empty; a failing rebuild never fails
     the delete or the reopen (the table emptied instead, the next sweep
     builds it again); two rebuilds never interleave -- one already
     running when a case is deleted writes first, the delete's last; the
     sweep rebuilds at once after the retention clean-up's deletes or
     swept observations
  9c. 3C's "remove for privacy" -- a part's texts, one other name, an edit
     with the privacy tick, the copies cleared: the old other:<name> key
     leaves the table at once, no sweep; a failing rebuild still gives the
     decision's answer (the table emptied); a decision that changes no
     observation rebuilds nothing
  10. the rebuild is atomic: a failing write leaves the old table and facts
  11. the daily step in the cleanup sweep: first run, not due, a day later,
      a new version; switch off empties the table and writes nothing more;
      a failure never stops the sweep and logs no value
  12. GET /admin/learned-links: admins only (staff, plain accounts 403,
      signed out 401); the not-built and not-enough-cases states; labels
      only, "[removed]" for a name no observation holds any more
  13. only the admin preview reads the table: no other module uses it; the
      delete and the reopen only ask for a rebuild
  14. an old database gets the table and its indexes from init_db, with no
      one-time data step; the detection profile is unchanged
  and no Gemini call anywhere (keys unset, the client a trap).

Each check fails on code without the feature. Offline and self-contained:
a temporary STORAGE_DIR, SECRETS_DIR and database, the PDF render a stub,
Gemini a trap, every outside connection refused. Only made-up data.
"""
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="learned-links-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
DB_FILE = _tmp / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
for _key in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY"):
    os.environ.pop(_key, None)
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ.pop("LEARNED_LINKS_REBUILD", None)
os.environ.pop("LEARNED_LINKS_EXCLUDE", None)
os.environ.pop("RETENTION_CLEANUP", None)

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

import app.ai.structured as structured  # noqa: E402

GEMINI: list[str] = []


def _no_gemini(key=None):
    GEMINI.append("get_client")
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import inspect, text  # noqa: E402

import app.api.main as main  # noqa: E402
from app import config as config_module  # noqa: E402
from app.ai import profile  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import cleanup  # noqa: E402
from app.parts import learned_links as L  # noqa: E402
from app.parts.history import family_and_side, model_key, normalise_item  # noqa: E402
from app.reports import observations  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AppSetting,
    Component,
    ComponentAlias,
    ComponentCopy,
    LearnedLink,
    PartObservation,
    PastAnnexLine,
    QueueDecision,
    Report,
    User,
    gen_id,
)
from app.reports.schema import SecurityIncidentDraft  # noqa: E402
from app.reports.taxonomy import OTHER_PART  # noqa: E402


def _fake_render(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% test\n%%EOF\n")


main.render_pdf = _fake_render
app = main.app

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"
W = SimpleNamespace()

# A fixed "now" (naive UTC), handed to every build.
NOW = datetime(2026, 11, 30, 12, 0, 0)
DAY = timedelta(days=1)
# Made-up cars and identifiers: none may reach the table or its facts.
MAKE, MODEL_KEY, BODY = "Alphamotors", "modelone", "SUV"
PLATE = "SZZ 4321 K"
VIN = "ZZTESTVIN00000042"
OWNER = "Ignatius Fernsby"
SIGNER = "Rosalind Testsignerson"
REF_BASE = 93000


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


def brief(r) -> str:
    return f"{r.status_code} {r.text[:300]}"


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
    """The rows these checks make, and the build: each section starts clean."""
    db = SessionLocal()
    try:
        for model in (PartObservation, LearnedLink, PastAnnexLine, Component, ComponentAlias, ComponentCopy, QueueDecision):
            db.query(model).delete()
        db.query(Report).delete()
        db.query(AppSetting).filter(AppSetting.key == L.BUILD_KEY).delete()
        db.commit()
    finally:
        db.close()


# ------------------------------------------------------ observation rows
def part(name: str, outcome: str = "kept", *, hit: str | None = None, prompted: bool = False, how: str | None = None,
         other_name: str | None = None, component_key: str | None = None, fittings=()) -> dict:
    """One observation row's part fields, as observations.observe makes them."""
    if how is None:
        how = {"kept": "ai_read", "removed": "ai_read", "added": "suggestion" if prompted else "hand_added",
               "dismissed": "link", "left": "link"}[outcome]
    return {"part": name, "family": None if name == OTHER_PART else family_and_side(name)[0], "outcome": outcome,
            "hit": hit, "prompted": prompted, "how": how, "other_name": other_name, "component_key": component_key,
            "fittings": [{"wording": w, "qty": 1.0, "section": "nett", "necessary": True} for w in fittings]}


_REF = [REF_BASE]


def add_case(parts: list[dict], *, signer: str = "acct-a", signed_at: datetime | None = None, make: str | None = MAKE,
             model: str | None = MODEL_KEY, body: str | None = BODY, end: str | None = "rear",
             vehicle_confirmed: bool = True, impact_confirmed: bool = True, our_ref: str | None = None,
             status: str = "Signed Off") -> str:
    """A signed-off case (a bare Report row) and its observation rows."""
    _REF[0] += 1
    signed_at = signed_at or (NOW - 10 * DAY)
    db = SessionLocal()
    try:
        rep = Report(channel="manual", reporter_chat_id="dashboard", status=status, owner_id=None,
                     data={"report_id": our_ref or f"CL {_REF[0]}", "vehicle_info": {"plate_number": PLATE, "vin": VIN},
                           "sign_off": {"status": status}}, photo_paths=[])
        db.add(rep)
        db.flush()
        for p in parts:
            db.add(PartObservation(
                report_id=rep.id, signed_off_at=signed_at, signed_by=signer, make=make, model_key=model,
                body_type=body, year_band=None, vehicle_confirmed=vehicle_confirmed, impact_confirmed=impact_confirmed,
                impact_end=end, impact_side="centre", ai_drafted=True, side=None, area=None, kind="part",
                condition_words=[], action=None, source=None, link_rule=None, found_by=[], knowledge=None,
                version=observations.VERSION, **p))
        db.commit()
        return rep.id
    finally:
        db.close()


def build(**kw) -> L.Build:
    db = SessionLocal()
    try:
        return L.build(db, now=kw.pop("now", NOW), **kw)
    finally:
        db.close()


def rebuild(**kw) -> dict:
    db = SessionLocal()
    try:
        return L.rebuild(db, now=kw.pop("now", NOW), **kw)
    finally:
        db.close()


def table() -> list[dict]:
    db = SessionLocal()
    try:
        return L.table_rows(db)
    finally:
        db.close()


def meta() -> dict | None:
    db = SessionLocal()
    try:
        return L.last_build(db)
    finally:
        db.close()


def link(rows, trigger: str, companion: str, *, level: str = "all", hit: str = "any", kind: str | None = None):
    for r in rows:
        if (r["level"], r["trigger"], r["companion"], r["hit"]) == (level, trigger, companion, hit) \
                and (kind is None or r["kind"] == kind):
            return r
    return None


def trigger_row(rows, trigger: str, *, level: str = "all", hit: str = "any"):
    return link(rows, trigger, "", level=level, hit=hit, kind=L.TRIGGER)


def cases_with(n: int, extra=(), **kw) -> list[str]:
    """n cases with Rear Bumper (heavy) kept and the extra parts."""
    return [add_case([part("Rear Bumper", hit="heavy"), *extra], **kw) for _ in range(n)]


# ================================================================= setup
def setup() -> None:
    init_db()
    W.admin_id = new_user(SIGNER, role="admin", may_sign_off=True)
    W.admin = signed_in(W.admin_id)
    W.staff_id = new_user("Staff Member", may_sign_off=True, sees_all_cases=True)
    W.plain_id = new_user("Pat Plainuser")
    W.staff, W.plain = signed_in(W.staff_id), signed_in(W.plain_id)
    check(W.admin.get("/auth/me").status_code == 200, "an admin, a staff member and a plain account are signed in")
    check(settings.learned_links_rebuild == "on" and settings.learned_links_exclude == "",
          "the defaults: LEARNED_LINKS_REBUILD on, no case listed in LEARNED_LINKS_EXCLUDE")


# ============================================================ 1. maths
def maths() -> None:
    from statistics import NormalDist

    z = NormalDist().inv_cdf(0.975)
    check(abs(L.Z95 - z) < 1e-12, "Z95 is the 95% two-sided normal quantile", L.Z95)

    def by_formula(k, n):
        p = k / n
        return (p + z * z / (2 * n) - z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)) / (1 + z * z / n)

    known = {(3, 5): 0.2307, (5, 5): 0.5655, (5, 6): 0.4365, (5, 7): 0.3589, (1, 1): 0.2065, (7, 10): 0.3968}
    for (k, n), want in known.items():
        got = L.wilson_lower(k, n)
        check(abs(got - want) < 5e-5 and abs(got - by_formula(k, n)) < 1e-12, f"Wilson lower bound of {k} in {n} is "
              f"{want}", got)
    check(L.wilson_lower(0, 5) == 0.0 and L.wilson_lower(0, 0) == 0.0 and L.wilson_lower(3, 0) == 0.0,
          "0 successes, or no cases: 0")
    check(abs(L.wilson_lower(2.5, 4.5) - by_formula(2.5, 4.5)) < 1e-12, "weighted (decayed) counts work the same way")
    check(L.wilson_lower(1, 1) < 0.4 < L.wilson_lower(5, 6), "'1 of 1' never counts as 100%; 5 of 6 clears 40%")
    check(L.months_before(datetime(2026, 8, 31, 9), 18) == datetime(2025, 2, 28, 9)
          and L.months_before(datetime(2026, 11, 30), 18) == datetime(2025, 5, 30)
          and L.months_before(datetime(2025, 8, 31), 18) == datetime(2024, 2, 29),
          "18 calendar months back, a short month's last day (29 Feb in a leap year)")


# ======================================================= 2. thresholds
def thresholds() -> None:
    wipe()
    # 4 cases, each with the companion, two signers: only the trigger count misses.
    for i in range(4):
        add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    rows = build().rows
    r = link(rows, "Rear Bumper", "Tail Lamp")
    check(r and not r["passes"] and r["why_not"] == ["trigger_cases"] and r["trigger_cases"] == 4,
          "4 cases with the trigger: stored, not passing, only 'trigger_cases' missed", r)
    add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-0")
    rows = build().rows
    r = link(rows, "Rear Bumper", "Tail Lamp")
    check(r and r["passes"] and r["why_not"] is None and (r["trigger_cases"], r["companion_cases"], r["signers"]) == (5, 5, 2),
          "5 of 5, two signers: passes", r)
    check(abs(r["rate"] - 1.0) < 1e-12 and abs(r["wilson_low"] - L.wilson_lower(5, 5)) < 1e-12,
          "its rate and Wilson bound", (r["rate"], r["wilson_low"]))
    check(link(rows, "Tail Lamp", "Rear Bumper")["passes"], "and the other way round (Tail Lamp -> Rear Bumper)")

    # The companion's own count, the Wilson rule set aside to see it alone.
    wipe()
    for i in range(5):
        add_case([part("Rear Bumper", hit="heavy")] + ([part("Boot Lid", "added")] if i < 2 else []), signer=f"acct-{i}")
    lax = replace(L.DEFAULTS, min_wilson=0.0)
    r = link(build(thresholds=lax).rows, "Rear Bumper", "Boot Lid")
    check(r and r["why_not"] == ["companion_cases"] and r["companion_cases"] == 2, "2 cases with the companion: "
          "'companion_cases' missed", r)
    add_case([part("Rear Bumper", hit="heavy"), part("Boot Lid", "added")], signer="acct-9")
    r = link(build(thresholds=lax).rows, "Rear Bumper", "Boot Lid")
    check(r and r["passes"] and r["companion_cases"] == 3, "3 of 6: passes (Wilson rule aside)", r)
    r = link(build().rows, "Rear Bumper", "Boot Lid")
    check(r and r["why_not"] == ["wilson"], "with the Wilson rule, 3 of 6 does not (a lower bound under 40%)", r)

    # Signers: of the cases WITH the companion.
    wipe()
    for i in range(5):
        add_case([part("Rear Bumper", hit="heavy"), part("Bonnet", "added")], signer="acct-solo")
    add_case([part("Rear Bumper", hit="heavy")], signer="acct-other")
    r = link(build(thresholds=lax).rows, "Rear Bumper", "Bonnet")
    check(r and r["signers"] == 1 and r["why_not"] == ["signers"],
          "5 cases with the companion all signed by one person: 'signers' missed -- the trigger case another "
          "person signed doesn't count", r)
    add_case([part("Rear Bumper", hit="heavy"), part("Bonnet", "added")], signer="acct-second")
    r = link(build(thresholds=lax).rows, "Rear Bumper", "Bonnet")
    check(r and r["signers"] == 2 and r["passes"], "a second signer: passes", r)

    # Wilson: 5 of 6 passes, 5 of 7 not; exactly the minimum passes.
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy")] + ([part("Rear Bumper Beam", "added")] if i < 5 else []),
                 signer=f"acct-{i % 2}")
    r = link(build().rows, "Rear Bumper", "Rear Bumper Beam")
    check(r and r["passes"] and abs(r["wilson_low"] - 0.4365) < 5e-5, "5 of 6: Wilson 0.4365, passes", r)
    at = r["wilson_low"]
    check(link(build(thresholds=replace(L.DEFAULTS, min_wilson=at)).rows, "Rear Bumper", "Rear Bumper Beam")["passes"],
          "a minimum exactly at the bound: passes (at least)")
    r2 = link(build(thresholds=replace(L.DEFAULTS, min_wilson=at + 1e-9)).rows, "Rear Bumper", "Rear Bumper Beam")
    check(not r2["passes"] and r2["why_not"] == ["wilson"], "a hair over it: 'wilson' missed", r2)
    add_case([part("Rear Bumper", hit="heavy")], signer="acct-0")
    r = link(build().rows, "Rear Bumper", "Rear Bumper Beam")
    check(r and not r["passes"] and r["why_not"] == ["wilson"] and abs(r["wilson_low"] - 0.3589) < 5e-5,
          "5 of 7: Wilson 0.3589, 'wilson' missed", r)
    check(all(x in L.REASONS for row in build().rows for x in row["why_not"] or []), "every reason is a known one")


# ============================================================ 3. decay
def decay() -> None:
    wipe()
    cutoff = L.months_before(NOW, 18)
    for i in range(4):
        add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    old = add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-0",
                   signed_at=cutoff - DAY)
    b = build()
    r = link(b.rows, "Rear Bumper", "Tail Lamp")
    check(r and r["trigger_weight"] == 4.5 and r["companion_weight"] == 4.5 and r["trigger_cases"] == 5
          and r["why_not"] == ["trigger_cases"], "a case 18 months and a day old counts half: 4.5 of the 5 needed", r)
    check(b.cases["decayed"] == 1, "the build says one case decayed", b.cases)
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.report_id == old).update({"signed_off_at": cutoff + DAY})
        db.commit()
    finally:
        db.close()
    r = link(build().rows, "Rear Bumper", "Tail Lamp")
    check(r and r["trigger_weight"] == 5.0 and r["passes"], "a day short of 18 months: full weight, passes", r)
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.report_id == old).update({"signed_off_at": cutoff})
        db.commit()
    finally:
        db.close()
    check(link(build().rows, "Rear Bumper", "Tail Lamp")["trigger_weight"] == 5.0, "exactly 18 months: still full")
    newest = NOW - 2 * DAY
    add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-1", signed_at=newest)
    r = link(build().rows, "Rear Bumper", "Tail Lamp")
    check(r and r["last_seen"] == newest, "last seen: the newest sign-off with the companion", r and r["last_seen"])


# ========================================================= 4. back-off
def backoff() -> None:
    wipe()
    rb = [part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(5):
        add_case(rb, signer=f"acct-{i % 2}", model="modelone")
    for i in range(2):
        add_case(rb, signer=f"acct-{i % 2}", model="modeltwo")
    add_case(rb, make="Betamotors", model="modelthree")
    for i in range(4):
        add_case(rb, make="Gammamotors", model=f"g{i}", body="Sedan", end="front")
    rows = build().rows

    def pick(**q):
        return L.choose_level(rows, trigger="Rear Bumper", **q)

    check(pick(make=MAKE, model_key="modelone", body_type=BODY, impact_end="rear") == "make_model_body",
          "5 cases of the same make, model and body: make + model + body")
    check(pick(make=MAKE, model_key="modeltwo", body_type=BODY, impact_end="rear") == "make_body",
          "2 of the model, 7 of the make and body: make + body")
    check(pick(make="Betamotors", model_key="modelthree", body_type=BODY, impact_end="rear") == "body_end",
          "1 of the make: body + impact end (8 rear-hit SUVs)")
    check(pick(make="Gammamotors", model_key="g0", body_type="Sedan", impact_end="front") == "all",
          "4 sedans hit at the front, nothing more specific: all cars (12)")
    check(pick(make="Deltamotors", model_key="x", body_type="Van", impact_end="side") == "all",
          "a car nothing is known of: all cars")
    check(L.choose_level(rows, trigger="Bonnet", make=MAKE, model_key="modelone", body_type=BODY, impact_end="rear") is None,
          "a trigger no case has: none")
    check(trigger_row(rows, "Rear Bumper", level="body_end") and trigger_row(rows, "Rear Bumper", level="body_end")["context_cases"] == 8
          and trigger_row(rows, "Rear Bumper")["context_cases"] == 12, "the trigger's own rows hold the context counts")
    check(L.choose_level(rows, trigger="Rear Bumper", hit="heavy", make=MAKE, model_key="modelone", body_type=BODY,
                         impact_end="rear") == "make_model_body"
          and L.choose_level(rows, trigger="Rear Bumper", hit="crush", make=MAKE, model_key="modelone", body_type=BODY,
                             impact_end="rear") is None, "by hit band: heavy or harder yes, crush none")
    lax = replace(L.DEFAULTS, min_trigger_cases=8)
    check(L.choose_level(rows, trigger="Rear Bumper", make=MAKE, model_key="modelone", body_type=BODY,
                         impact_end="rear", thresholds=lax) == "body_end", "with a minimum of 8: body + impact end")
    # The model key is the first word, twins merged, as the observations keep it.
    one = observations.vehicle_fields({"vehicle_info": {"make": "Alphamotors", "model": "Jazz 1.5 RS"}}, None)
    two = observations.vehicle_fields({"vehicle_info": {"make": "Alphamotors", "model": "Fit"}}, None)
    check(one["model_key"] == two["model_key"] == model_key("Fit") == "fit", "twins merged: Jazz and Fit are one model key",
          (one["model_key"], two["model_key"]))


# ========================================================= 5. echo guard
def echo_guard() -> None:
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part("Rear Bumper Beam", "added", prompted=True)], signer=f"acct-{i % 2}")
    rows = build().rows
    r = link(rows, "Rear Bumper", "Rear Bumper Beam")
    check(r and r["companion_cases"] == 0 and r["prompted_cases"] == 6 and r["trigger_cases"] == 0
          and not r["passes"], "added from a suggestion in all 6: never raises the link, nor counts against it", r)
    check(trigger_row(rows, "Rear Bumper Beam") is None, "and a part added from a suggestion is no trigger")
    check(trigger_row(rows, "Rear Bumper")["context_cases"] == 6, "the kept AI find is a trigger in all 6")
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part("Rear Bumper Beam", "added")], signer=f"acct-{i % 2}")
    check(link(build().rows, "Rear Bumper", "Rear Bumper Beam")["passes"], "the same added unprompted: passes")
    # Mixed: 5 unprompted, 2 prompted -> 5 of 5 (the 2 left out), passes.
    for i in range(2):
        add_case([part("Rear Bumper", hit="heavy"), part("Rear Bumper Beam", "added", prompted=True)], signer="acct-0")
    r = link(build().rows, "Rear Bumper", "Rear Bumper Beam")
    check(r and (r["context_cases"], r["trigger_cases"], r["companion_cases"], r["prompted_cases"]) == (8, 6, 6, 2)
          and r["passes"], "6 unprompted and 2 prompted: 6 of 6, the 2 left out of this link only", r)

    wipe()
    for i in range(5):
        add_case([part("Rear Bumper", hit="heavy"), part("Rear Bumper Beam", "kept"),
                  part("Rear End Panel", "dismissed", how="link"),
                  part("Left Rear Wheel Arch Liner", "dismissed", how="catalogue"),
                  part("Boot Lid", "removed"), part("Bonnet", "left", how="link")], signer=f"acct-{i % 2}")
    rows = build().rows
    check(link(rows, "Rear Bumper", "Rear Bumper Beam")["passes"], "kept AI finds count")
    r = link(rows, "Rear Bumper", "Rear End Panel")
    check(r and r["dismissed_cases"] == 5 and r["companion_cases"] == 0 and r["trigger_cases"] == 5,
          "an L1 linked part marked Not damaged: negative evidence (5), counted as absent", r)
    check(link(rows, "Rear Bumper", "Rear Wheel Arch Liner") is None, "a parts-catalogue link's dismissal: not L1, not counted")
    check(link(rows, "Rear Bumper", "Boot Lid") is None and link(rows, "Rear Bumper", "Bonnet") is None,
          "a part people removed, a suggestion left undecided: nothing")
    check(trigger_row(rows, "Boot Lid") is None, "a removed part is no trigger")

    # Fittings: renewed with the trigger part; counted, never passing.
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy", fittings=("rear bumper clip", "rear bumper side retainer")),
                  part("Right Tail Lamp", "added", fittings=("tail lamp gasket",))], signer=f"acct-{i % 2}")
    rows = build().rows
    r = link(rows, "Rear Bumper", "fitting:rear bumper clip", kind=L.FITTING)
    check(r and r["companion_cases"] == 6 and not r["passes"] and r["why_not"] == ["fitting_unguarded"],
          "a fitting renewed with the trigger: counted 6 of 6, never passing (no echo guard for a checklist pick)", r)
    check(link(rows, "Rear Bumper", "fitting:tail lamp gasket") is None
          and link(rows, "Tail Lamp", "fitting:tail lamp gasket", kind=L.FITTING),
          "a fitting belongs to its own part: the tail lamp's gasket is not the bumper's")
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"),
                  part("Right Tail Lamp", "added", prompted=True, fittings=("tail lamp gasket",))], signer=f"acct-{i % 2}")
    check(trigger_row(build().rows, "Tail Lamp") is None and not any(r["kind"] == L.FITTING for r in build().rows),
          "a prompted part's fittings: nothing")


# ============================================================== 6. seeds
def seeds() -> None:
    wipe()
    db = SessionLocal()
    try:
        db.add(Component(key="c-seeded", name="Rear Bumper Side Retainer", wording_key="rear bumper side retainer",
                         firm_wording="Rear bumper side retainer", status="approved", source="seed"))
        db.add(Component(key="c-person", name="Rear Diffuser Fin", wording_key="rear diffuser fin",
                         firm_wording="Rear diffuser fin", status="approved", source="person"))
        db.add(QueueDecision(component_key="c-seeded", action="seeded", detail={"seed": "0" * 16, "reports": 4}))
        db.commit()
    finally:
        db.close()
    rows = build().rows
    check(rows == [], "seed components and their seeded decision (reports 4) alone: no learned row")
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"),
                  part(OTHER_PART, "added", other_name="rear bumper side retainer", component_key="c-seeded"),
                  part(OTHER_PART, "added", other_name="rear diffuser fin", component_key="c-person")],
                 signer=f"acct-{i % 2}")
    rows = build().rows
    check(link(rows, "Rear Bumper", "component:c-seeded") is None and trigger_row(rows, "component:c-seeded") is None,
          "an observation of a SEEDED component: no evidence either way")
    r = link(rows, "Rear Bumper", "component:c-person")
    check(r and r["companion_cases"] == 6 and r["passes"], "a person's component: counted, passes", r)
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part(OTHER_PART, "added", other_name="rear air vent")],
                 signer=f"acct-{i % 2}")
    add_case([part("Rear Bumper", hit="heavy"), part(OTHER_PART, "added", other_name="[removed]"),
              part(OTHER_PART, "added")])
    rows = build().rows
    check(link(rows, "Rear Bumper", "other:rear air vent")["companion_cases"] == 6
          and not any("removed" in r["companion"] or r["companion"] == "other:" for r in rows),
          "a named Other by its scrubbed name; a name removed for privacy, or none, is no evidence")


# ========================================================= 7. exclusions
def exclusions() -> None:
    wipe()
    good = [add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
            for i in range(5)]
    practice = add_case([part("Rear Bumper", hit="heavy"), part("Bonnet", "added")], our_ref="CL-70001 (re-entry)")
    listed = add_case([part("Rear Bumper", hit="heavy"), part("Roof", "added")])
    unconfirmed = add_case([part("Rear Bumper", hit="heavy"), part("Front Bumper", "added")], impact_confirmed=False)
    no_vehicle = add_case([part("Rear Bumper", hit="heavy"), part("Front Bumper", "added")], vehicle_confirmed=False)
    reopened = add_case([part("Rear Bumper", hit="heavy"), part("Front Bumper", "added")], status="Draft")
    b = build()
    check(b.cases["counted"] == 7 and link(b.rows, "Rear Bumper", "Bonnet"),
          "no imported report yet: the would-be practice case counts", b.cases)
    db = SessionLocal()
    try:
        db.add(PastAnnexLine(case_ref="CL70001", source_file="CL 70001", make=MAKE, model="Modelone", line_no=1,
                             section="list", item="Rear bumper", item_key="rear bumper", qty=1.0, workshop_est=100.0,
                             adjusted_cost=80.0, origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()
    settings.learned_links_exclude = listed
    try:
        b = build()
    finally:
        settings.learned_links_exclude = ""
    check(link(b.rows, "Rear Bumper", "Bonnet") is None and b.cases["left_out"]["practice"] == 2,
          "a case whose Our Ref is an imported report's CL number (any spelling), and one in "
          "LEARNED_LINKS_EXCLUDE: never evidence", b.cases)
    check(link(b.rows, "Rear Bumper", "Roof") is None, "the listed case's part: gone")
    check(link(b.rows, "Rear Bumper", "Front Bumper") is None and b.cases["left_out"]["not_confirmed"] == 2,
          "impact or make/model not confirmed by a person: never evidence", b.cases)
    check(b.cases["signed_off"] == 9 and b.cases["counted"] == 5, "a case no longer signed off is not even looked at",
          b.cases)
    check(link(b.rows, "Rear Bumper", "Tail Lamp")["passes"], "the 5 good ones still pass")
    db = SessionLocal()
    try:
        check(L.practice_case_ids(db) == {practice}, "practice_case_ids: by Our Ref, only that case")
        db.add(PastAnnexLine(case_ref=f"carlink:{good[0]}", source_file=f"CL {REF_BASE + 1}", make=MAKE,
                             model="Modelone", line_no=1, section="list", item="Rear bumper", item_key="rear bumper",
                             qty=1.0, workshop_est=100.0, adjusted_cost=80.0, origin="carlink", confirmed=False))
        db.commit()
        check(L.practice_case_ids(db) == {practice}, "a Carlink case's own learned lines never make another a practice case")
    finally:
        db.close()
    check(config_module.case_ids(" a1b2c3d4e5f6, x-1 ,a1b2c3d4e5f6,") == ["a1b2c3d4e5f6", "x-1"],
          "LEARNED_LINKS_EXCLUDE: ids, each once")
    for bad in ("SZZ 4321 K", "a;b", "../x", "id@x"):
        try:
            config_module.Settings(learned_links_exclude=bad)
            ok = False
        except ValueError:
            ok = True
        check(ok, f"a bad id stops the start: {bad!r}")
    try:
        config_module.Settings(learned_links_rebuild="maybe")
        ok = False
    except ValueError:
        ok = True
    check(ok and config_module.Settings(learned_links_rebuild="").learned_links_rebuild == "on"
          and config_module.Settings(learned_links_rebuild="OFF").learned_links_rebuild == "off",
          "LEARNED_LINKS_REBUILD: on / off (blank on); a typo stops the start")
    _ = (unconfirmed, no_vehicle, reopened)


# ===================================================== 8. fair test, fingerprint
def fair_test() -> None:
    wipe()
    early = [add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}",
                      signed_at=NOW - (100 + i) * DAY) for i in range(5)]
    late = [add_case([part("Rear Bumper", hit="heavy"), part("Boot Lid", "added")], signer=f"acct-{i % 2}",
                     signed_at=NOW - (10 + i) * DAY) for i in range(3)]
    d = NOW - 50 * DAY
    b = build(as_of=d)
    check(b.cases["counted"] == 5 and b.cases["left_out"]["after_as_of"] == 3 and link(b.rows, "Rear Bumper", "Boot Lid") is None
          and link(b.rows, "Rear Bumper", "Tail Lamp")["passes"], "as of a date: only the cases signed off before it", b.cases)
    check(b.as_of == d and b.meta()["as_of"].startswith(d.isoformat()), "the build says its as-of date")
    later_now = NOW + 600 * DAY
    check(build(now=later_now).cases["decayed"] == 8 and build(as_of=d, now=later_now).cases["decayed"] == 0,
          "decay is counted from the as-of date, not from the day the build runs")
    full = build()
    without = build(exclude_ids=late)
    check(without.cases["left_out"]["asked"] == 3 and without.cases["counted"] == 5
          and link(without.rows, "Rear Bumper", "Boot Lid") is None, "without these cases: left out", without.cases)
    check(without.fingerprint == b.fingerprint and without.rows == b.rows,
          "the same evidence, asked two ways (as of D / without the later ones): the same rows and fingerprint")
    check(build().fingerprint == full.fingerprint and build(now=NOW + 3 * DAY).fingerprint == full.fingerprint,
          "same inputs: the same fingerprint, whatever the build date")
    check(re.fullmatch(r"[0-9a-f]{16}", full.fingerprint), "16 hex", full.fingerprint)
    check(build(thresholds=replace(L.DEFAULTS, min_signers=3)).fingerprint != full.fingerprint, "other thresholds: another")
    check(build(exclude_ids=[late[0]]).fingerprint != full.fingerprint, "one case fewer: another")
    # The same rows written again in another order (new ids, captured later): the same.
    db = SessionLocal()
    try:
        rows = db.query(PartObservation).order_by(PartObservation.id.desc()).all()
        copies = [{c.key: getattr(r, c.key) for c in PartObservation.__table__.columns if c.key not in ("id", "captured_at")}
                  for r in rows]
        db.query(PartObservation).delete()
        db.add_all(PartObservation(**c) for c in copies)
        db.commit()
    finally:
        db.close()
    check(build().fingerprint == full.fingerprint, "the same rows stored again in another order: the same")
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.report_id == early[0], PartObservation.part == "Right Tail Lamp") \
            .update({"prompted": True, "how": "suggestion"})
        db.commit()
    finally:
        db.close()
    check(build().fingerprint != full.fingerprint, "a part now added from a suggestion: another")
    check(build(now=NOW + 500 * DAY).fingerprint != build().fingerprint, "a case crossing 18 months (its weight): another")


# ========================================== 9. end to end: delete, reopen
OTHER_TYPED = "Rear spoiler endcap"


def blank() -> dict:
    return SecurityIncidentDraft(description="Made-up test case.", category=["Vehicle Collision or Damage"]).model_dump()


def annex_row(name: str, est: float, **extra) -> dict:
    out = {"part_name": name, "condition": "", "action": "", "qty": 1.0, "qty_text": None, "workshop_est": est,
           "discount_pct": 0.2, "adjusted_cost": round(est * 0.8, 2), "is_net_item": False, "prefilled": False,
           "origin": "typed", "source_part": None, "stale": False}
    out.update(extra)
    return out


def real_case(n: int, *, boot_lid: bool = False, own_other: str | None = None) -> str:
    final = [
        {"part": "Rear Bumper", "remarks": "Replace", "condition_tokens": ["Deformed"], "condition": "Deformed",
         "human_verified": True, "found_by": ["overall"]},
        {"part": "Right Tail Lamp", "remarks": "Replace", "condition_tokens": ["Cracked"], "condition": "Cracked",
         "human_verified": True},
        {"part": OTHER_PART, "other_part_name": OTHER_TYPED, "remarks": "Replace", "human_verified": True},
    ] + ([{"part": "Boot Lid", "condition_tokens": ["Dented"], "condition": "Dented", "human_verified": True}]
         if boot_lid else []) + ([{"part": OTHER_PART, "other_part_name": own_other, "remarks": "Replace",
                                   "human_verified": True}] if own_other else [])
    data = blank()
    data["report_id"] = f"CL {REF_BASE + 500 + n}"
    data["reporter_name"] = OWNER
    data["vehicle_info"].update(plate_number=PLATE, make="Alphamotors", model="Modelone Turbo", vin=VIN,
                                driver_name=OWNER, date_of_registration="12th January 2021", body_type="SUV",
                                point_of_impact="Rear centre")
    data["damage_summary"] = final
    data["damaged_parts"] = [it["part"] for it in final]
    data["annex_a"] = {"items": [annex_row("Rear bumper fascia", 900.0, source_part="Rear Bumper", main=True),
                                 annex_row("Rear bumper clips", 50.0, condition="Necessary", qty=10.0,
                                           source_part="Rear Bumper"),
                                 annex_row("Tail lamp RH", 400.0, source_part="Right Tail Lamp", main=True)]}
    ai = blank()
    ai["vehicle_info"].update(plate_number=PLATE, make="Alphamotors", model="Modelone Turbo", point_of_impact="Rear centre")
    ai["damage_summary"] = [{"part": "Rear Bumper", "remarks": "Replace", "condition_tokens": ["Deformed"],
                             "condition": "Deformed", "found_by": ["overall"]}]
    ai["damaged_parts"] = ["Rear Bumper"]
    db = SessionLocal()
    try:
        r = Report(channel="manual", reporter_chat_id="dashboard", status="confirmed", owner_id=W.admin_id, data=data,
                   photo_paths=[], ai_draft=ai)
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def sign_off(report_id: str):
    from auth_helpers import mark_must_haves_na

    keys = ("vehicle_info.make", "vehicle_info.model", "vehicle_info.point_of_impact")
    r = W.admin.put(f"/reports/{report_id}/checked", json={"set": {k: {"na": False} for k in keys}})
    assert r.status_code == 200, r.text
    mark_must_haves_na(W.admin, report_id)
    return W.admin.post(f"/reports/{report_id}/sign-off", json={"terms_accepted": True, "open_items_ack": True})


def no_trace(rows, meta_, ids) -> list[str]:
    blob = json.dumps([rows, meta_], default=str).lower()
    words = [PLATE.lower(), PLATE.replace(" ", "").lower(), VIN.lower(), *OWNER.lower().split(), *SIGNER.lower().split(),
             *(i.lower() for i in ids), W.admin_id.lower()]
    return [w for w in words if w in blob]


# Made-up part names, each typed in one case only.
OWN_OTHER = ("rear towing hook cover", "rear wiper cowl")


def strip(rows) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in ("fingerprint", "built_at")} for r in rows]


def names_in(rows, meta_) -> set[str]:
    blob = json.dumps([rows, meta_], default=str).lower()
    return {name for name in OWN_OTHER if name in blob}


def end_to_end() -> None:
    wipe()
    ids = [real_case(i, boot_lid=(i == 0), own_other=OWN_OTHER[i] if i < 2 else None) for i in range(3)]
    for rid in ids:
        r = sign_off(rid)
        check(r.status_code == 200, f"case {ids.index(rid) + 1} signs off", brief(r))
    db = SessionLocal()
    try:
        confirmed = {rid for (rid,) in db.query(PartObservation.report_id).filter(
            PartObservation.vehicle_confirmed.is_(True), PartObservation.impact_confirmed.is_(True)).distinct()}
    finally:
        db.close()
    check(confirmed == set(ids), "their observations say impact, make and model were confirmed by a person")
    first = rebuild()
    rows = table()
    check(first["cases"]["counted"] == 3 and link(rows, "Rear Bumper", "Boot Lid", kind=L.PART)
          and link(rows, "Rear Bumper", "Tail Lamp")["companion_cases"] == 3
          and link(rows, "Rear Bumper", "other:rear spoiler endcap")["companion_cases"] == 3,
          "rebuilt from the 3 signed-off cases (Boot Lid only on the first)", first["cases"])
    check(link(rows, "Rear Bumper", "fitting:rear bumper clips", kind=L.FITTING)["companion_cases"] == 3,
          "the bumper's fitting line counted under it")
    check(link(rows, "Rear Bumper", "Tail Lamp", level="make_model_body")["model_key"] == "modelone",
          "the context keeps the price book's model key")
    check(link(rows, "Rear Bumper", f"other:{OWN_OTHER[0]}") and link(rows, "Rear Bumper", f"other:{OWN_OTHER[1]}"),
          "the Other names typed in one case each are in the table")
    check(not no_trace(rows, first, ids), "no plate, VIN, name, account or case id in the table or its facts",
          no_trace(rows, first, ids))
    cols = {c.key for c in LearnedLink.__table__.columns}
    check(not (cols & {"report_id", "plate", "vin", "name", "signed_by", "note", "price", "workshop_est", "photo"}),
          "and no column for one", cols)

    # No rebuild is asked for below: the delete and the reopen do it.
    want = build(exclude_ids=[ids[0]])
    r = W.admin.delete(f"/reports/{ids[0]}")
    check(r.status_code == 200, "the first case is deleted", brief(r))
    rows, after = table(), meta()
    check(after and after["fingerprint"] == want.fingerprint and strip(rows) == want.rows,
          "at once after the delete, no sweep: the same rows and fingerprint as the build without that case", after)
    check(link(rows, "Rear Bumper", "Boot Lid") is None and after["cases"]["counted"] == 2
          and link(rows, "Rear Bumper", "Tail Lamp")["companion_cases"] == 2, "its counts are gone")
    check(names_in(rows, after) == {OWN_OTHER[1]}, "the Other name typed only in it is gone from the table and its facts",
          names_in(rows, after))
    check(not no_trace(rows, after, ids), "no trace of it in the table or its facts")

    want = build(exclude_ids=[ids[0], ids[1]])
    r = W.admin.post(f"/reports/{ids[1]}/reopen")
    check(r.status_code == 200, "the second case is reopened", brief(r))
    rows, after = table(), meta()
    check(after and after["fingerprint"] == want.fingerprint and strip(rows) == want.rows
          and after["cases"]["counted"] == 1, "at once after the reopen: as the build without it", after and after["cases"])
    check(names_in(rows, after) == set(), "its own Other name gone too", names_in(rows, after))
    W.e2e_ids = ids


# ================================================ 9b. a case leaving
def _add_bare_case() -> str:
    db = SessionLocal()
    try:
        r = Report(channel="manual", reporter_chat_id="dashboard", status="confirmed", data={"report_id": "CL 99901"},
                   photo_paths=[])
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def _report_exists(report_id: str) -> bool:
    db = SessionLocal()
    try:
        return db.get(Report, report_id) is not None
    finally:
        db.close()


def case_leaves() -> None:
    wipe()
    base = [part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    rebuild()
    before = meta()
    r = W.admin.delete(f"/reports/{_add_bare_case()}")
    check(r.status_code == 200 and meta() == before,
          "a case with no observations deleted: nothing of it was counted, nothing rebuilt", brief(r))

    # Switch off: the delete answers, the table is left empty.
    gone = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[0])])
    rebuild()
    check(link(table(), "Rear Bumper", f"other:{OWN_OTHER[0]}"), "(a build holding the case's Other name)")
    settings.learned_links_rebuild = "off"
    try:
        r = W.admin.delete(f"/reports/{gone}")
        check(r.status_code == 200 and not _report_exists(gone) and table() == [] and meta() is None,
              "switch off: the delete answers 200 and leaves the table and its facts empty", brief(r))
    finally:
        settings.learned_links_rebuild = "on"

    # A failing rebuild: the delete and the reopen still answer; the table
    # is emptied rather than left holding the case; logged by kind only.
    victim = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[1])])
    reopened = real_case(40)
    check(sign_off(reopened).status_code == 200, "(a case signed off through the API, to reopen)")
    rebuild()
    check(link(table(), "Rear Bumper", f"other:{OWN_OTHER[1]}"), "(a build holding the victim's Other name)")
    saved = L.build

    def broken(*_a, **_kw):
        raise RuntimeError(f"broken with {PLATE}")

    L.build = broken
    cap = _Capture()
    logging.getLogger("app.parts.learned_links").addHandler(cap)
    try:
        r1 = W.admin.delete(f"/reports/{victim}")
        r2 = W.admin.post(f"/reports/{reopened}/reopen")
    finally:
        L.build = saved
        logging.getLogger("app.parts.learned_links").removeHandler(cap)
    check(r1.status_code == 200 and not _report_exists(victim), "a failing rebuild: the delete still answers 200, the "
          "case is gone", brief(r1))
    check(r2.status_code == 200, "and the reopen still answers 200", brief(r2))
    check(table() == [] and meta() is None, "the table and its facts emptied instead of keeping the case's counts")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines) and not any(PLATE in line for line in cap.lines),
          "the failure logged by its kind only, never a value", cap.lines)
    out = cleanup.sweep(datetime.now(timezone.utc))
    check(out.get("learned_links") and table() and not names_in(table(), meta()),
          "the next sweep builds it again (no build facts: due), without the deleted case")

    # Two rebuilds at once: the sweep's, its reads taken before a delete,
    # and the delete's. One at a time; the delete's writes last.
    wipe()
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    target = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[0])])
    rebuild()
    events: list[str] = []
    read = threading.Event()
    real = L.build

    def slow(*a, **kw):
        events.append("in")
        out_ = real(*a, **kw)
        if not read.is_set():
            read.set()
            time.sleep(0.6)
        events.append("out")
        return out_

    L.build = slow
    try:
        sweep_like = threading.Thread(target=rebuild)
        sweep_like.start()
        read.wait(10)
        r = W.admin.delete(f"/reports/{target}")
        sweep_like.join(30)
    finally:
        L.build = real
    rows, after = table(), meta()
    check(r.status_code == 200 and events == ["in", "out", "in", "out"],
          "a delete while a rebuild runs: the two rebuilds one after the other, never interleaved", events)
    check(link(rows, "Rear Bumper", f"other:{OWN_OTHER[0]}") is None and after
          and after["fingerprint"] == build(exclude_ids=[target]).fingerprint,
          "the one begun before the delete wrote first, the delete's last: nothing of the case is put back")

    # The sweep: observations of a case no longer signed off swept, or the
    # retention clean-up's deletes -- rebuilt at once, not a day later.
    wipe()
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    odd = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[1])])
    t0 = datetime.now(timezone.utc)
    check(cleanup.sweep(t0).get("learned_links") and link(table(), "Rear Bumper", f"other:{OWN_OTHER[1]}"),
          "(the sweep's first build)")
    db = SessionLocal()
    try:
        db.query(Report).filter(Report.id == odd).update({"status": "confirmed"})
        db.commit()
    finally:
        db.close()
    out = cleanup.sweep(t0 + timedelta(hours=1))
    check(out.get("part_observations") and out.get("learned_links")
          and link(table(), "Rear Bumper", f"other:{OWN_OTHER[1]}") is None,
          "observations of a case no longer signed off swept: rebuilt in the same sweep, an hour after the last build")
    check(cleanup.sweep(t0 + timedelta(hours=2)).get("learned_links", "absent") is None, "nothing swept: not due")
    check(cleanup._cases_deleted({"mode": "on", "cases": {"this_run": 2}})
          and not cleanup._cases_deleted({"mode": "on", "cases": {"this_run": 0}})
          and not cleanup._cases_deleted({"mode": "dry_run", "cases": {"this_run": 3}})
          and not cleanup._cases_deleted(None), "the retention clean-up's run: a rebuild when it deleted a case "
          "('on', not a dry run)")


# ================================= 9c. 3C: remove for privacy
# Made-up part names a person typed; each removed for privacy below.
PRIVATE = ("rear spoiler blade trim", "rear diffuser vane", "rear bumper corner moulding", "tailgate garnish strip",
           "rear valance finisher")


def _component(key: str, name: str, *, status: str = "approved") -> None:
    db = SessionLocal()
    try:
        db.add(Component(key=key, name=name, wording_key=normalise_item(name), firm_wording=name, status=status,
                         source="person"))
        db.commit()
    finally:
        db.close()


def _privacy_texts(key: str) -> list[str]:
    queue = W.admin.get("/admin/components").json()
    for group in ("pending", "approved", "others"):
        for c in queue.get(group) or []:
            if c["key"] == key:
                return [t["text"] for t in c.get("privacy_texts") or []]
    return []


def _own_case(key: str, typed: str) -> str:
    """A signed-off case of the component (an observation with its key), in
    which the same name was also typed as a plain Other."""
    return add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added"),
                     part(OTHER_PART, "added", other_name=typed, component_key=key),
                     part(OTHER_PART, "added", other_name=typed)])


def _holds(name: str) -> bool:
    return name in json.dumps([table(), meta()], default=str).lower()


def _fresh() -> bool:
    m = meta()
    return bool(m) and m["fingerprint"] == build().fingerprint


def privacy_actions() -> None:
    wipe()
    base = [part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    _component("c-priv-1", "Rear spoiler blade trim")
    _own_case("c-priv-1", PRIVATE[0])
    _component("c-priv-2", "Rear diffuser blade")
    _own_case("c-priv-2", PRIVATE[1])
    _component("c-priv-3", "Rear bumper corner moulding")
    _own_case("c-priv-3", PRIVATE[2])
    _component("c-priv-4", "Tailgate garnish strip")
    add_case([*base, part(OTHER_PART, "added", other_name=PRIVATE[3], component_key="c-priv-4")])
    elsewhere = add_case([*base, part(OTHER_PART, "added", other_name=PRIVATE[3])])
    _component("c-priv-5", "Rear valance finisher")
    _own_case("c-priv-5", PRIVATE[4])
    _component("c-pending", "Rear wheel arch flare", status="pending")
    rebuild()
    check(all(link(table(), "Rear Bumper", f"other:{n}") for n in PRIVATE), "(a build holding the five typed names)")

    # A decision that changes no observation: nothing rebuilt.
    before = meta()
    r = W.admin.post("/admin/components/c-pending/approve")
    check(r.status_code == 200 and meta() == before, "approving a part changes no observation: nothing rebuilt",
          brief(r))

    r = W.admin.post("/admin/components/c-priv-1/redact", json={"texts": _privacy_texts("c-priv-1")})
    check(r.status_code == 200 and "decided" in r.json() and not _holds(PRIVATE[0]) and _fresh(),
          "remove for privacy (a part's texts): its name typed as an Other gone from the table at once, no sweep",
          brief(r))

    r = W.admin.post("/admin/components/aliases", json={"target_key": "c-priv-2", "text": "Rear diffuser vane"})
    check(r.status_code == 200, "(an other name added)", brief(r))
    db = SessionLocal()
    try:
        alias = db.query(ComponentAlias).filter(ComponentAlias.target_key == "c-priv-2").one().id
    finally:
        db.close()
    check(_holds(PRIVATE[1]), "(still there before its removal)")
    r = W.admin.post(f"/admin/components/aliases/{alias}/redact")
    check(r.status_code == 200 and "decided" in r.json() and not _holds(PRIVATE[1]) and _fresh(),
          "remove one other name for privacy: gone from the table at once", brief(r))

    r = W.admin.post("/admin/components/c-priv-3/edit",
                     json={"name": "Rear bumper corner trim", "prints_as": "Rear bumper corner trim", "redact_old": True})
    check(r.status_code == 200 and "decided" in r.json() and not _holds(PRIVATE[2]) and _fresh(),
          "an edit with the privacy tick: the old name gone from the table at once", brief(r))

    r = W.admin.post("/admin/components/c-priv-4/redact", json={"texts": _privacy_texts("c-priv-4")})
    check(r.status_code == 200 and _holds(PRIVATE[3]) and _fresh(),
          "a removal whose name is also typed in another case: that copy waits for the admin (still counted)", brief(r))
    groups = W.admin.get("/admin/components").json().get("copies") or []
    group = next((g for g in groups if any(i["kind"] == "observation" for i in g["items"])), None)
    ids = [i["id"] for i in group["items"] if i["kind"] == "observation"] if group else []
    check(group and ids, "(the copy is listed)", groups)
    r = W.admin.post("/admin/components/copies/clear", json={"version": group["version"] if group else 0, "ids": ids})
    check(r.status_code == 200 and "decided" in r.json() and not _holds(PRIVATE[3]) and _fresh(),
          "the copies cleared: the name gone from the table at once", brief(r))
    db = SessionLocal()
    try:
        names = {n for (n,) in db.query(PartObservation.other_name).filter(PartObservation.report_id == elsewhere)}
    finally:
        db.close()
    check("[removed]" in names, "(the copy in the other case is '[removed]' in its observation)", names)

    # A failing rebuild: the decision's own answer; the table emptied.
    saved = L.build

    def broken(*_a, **_kw):
        raise RuntimeError(f"broken with {PRIVATE[4]}")

    L.build = broken
    cap = _Capture()
    logging.getLogger("app.parts.learned_links").addHandler(cap)
    try:
        texts = _privacy_texts("c-priv-5")
        r = W.admin.post("/admin/components/c-priv-5/redact", json={"texts": texts})
    finally:
        L.build = saved
        logging.getLogger("app.parts.learned_links").removeHandler(cap)
    check(r.status_code == 200 and "decided" in r.json() and "approved" in r.json(),
          "a failing rebuild: the removal still gives its normal answer", brief(r))
    check(table() == [] and meta() is None, "and the table and its facts are emptied rather than keep the name")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines)
          and not any(PRIVATE[4] in line for line in cap.lines), "logged by its kind only", cap.lines)


# ========================================================= 10. atomicity
def atomicity() -> None:
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    before_meta = rebuild()
    before = table()
    check(before and before_meta["links"] > 0, "a build in the table", before_meta)
    add_case([part("Rear Bumper", hit="heavy"), part("Bonnet", "added")])

    saved = L._save_meta

    def boom(*_a, **_kw):
        raise RuntimeError("the write failed half-way")

    L._save_meta = boom
    try:
        rebuild()
        raised = False
    except RuntimeError:
        raised = True
    finally:
        L._save_meta = saved
    check(raised and table() == before and meta() == before_meta,
          "the rows deleted and written, then a failure: rolled back -- the old rows and facts as they were")

    saved_count = L._count

    def bad_rows(cases, th):
        rows = saved_count(cases, th)
        return rows + [{**rows[-1], "trigger": None}]

    L._count = bad_rows
    try:
        rebuild()
        raised = False
    except Exception:
        raised = True
    finally:
        L._count = saved_count
    check(raised and table() == before and meta() == before_meta, "a row the database refuses: nothing changes either")
    after = rebuild()
    check(after["fingerprint"] != before_meta["fingerprint"] and link(table(), "Rear Bumper", "Bonnet"),
          "the next good rebuild replaces it whole")
    check({r["fingerprint"] for r in table()} == {after["fingerprint"]}, "every row carries the one build's fingerprint")


# ======================================================== 11. the sweep
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def the_sweep() -> None:
    wipe()
    for i in range(5):
        add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    t0 = datetime.now(timezone.utc)
    out = cleanup.sweep(t0)
    got = out.get("learned_links")
    check(got and got["cases"]["counted"] == 5 and table(), "the first sweep builds it (switch on by default)", got)
    check(cleanup.sweep(t0 + timedelta(hours=6)).get("learned_links", "absent") is None, "6 hours later: not due (None)")
    later = cleanup.sweep(t0 + timedelta(hours=24, minutes=1)).get("learned_links")
    check(later and later["built_at"] > got["built_at"], "a day later: rebuilt")
    db = SessionLocal()
    try:
        row = db.get(AppSetting, L.BUILD_KEY)
        old = json.loads(row.value)
        row.value = json.dumps({**old, "version": L.VERSION - 1})
        db.commit()
    finally:
        db.close()
    check(cleanup.sweep(t0 + timedelta(hours=25)).get("learned_links"), "a build by another version: rebuilt at once")
    rebuild(as_of=NOW - 30 * DAY)
    check(cleanup.sweep(t0 + timedelta(hours=26)).get("learned_links", {}).get("as_of") is None,
          "an 'as of' build written by hand: replaced by the next sweep")

    saved = L.build

    def broken(*_a, **_kw):
        raise RuntimeError(f"broken with {PLATE}")

    L.build = broken
    cap = _Capture()
    logging.getLogger("app.parts.learned_links").addHandler(cap)
    try:
        out = cleanup.sweep(t0 + timedelta(days=3))
    finally:
        L.build = saved
        logging.getLogger("app.parts.learned_links").removeHandler(cap)
    check("drafts" in out and out.get("learned_links", "absent") is None, "a failing rebuild: the sweep still answers")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines) and not any(PLATE in line for line in cap.lines),
          "and logs the failure by its kind only, never a value", cap.lines)

    settings.learned_links_rebuild = "off"
    try:
        out = cleanup.sweep(t0 + timedelta(days=4))
        check("learned_links" not in out and table() == [] and meta() is None,
              "switch off: no key in the sweep's answer, the table and its facts emptied")
        db = SessionLocal()
        try:
            before = db.execute(text("SELECT count(*) FROM app_settings")).scalar()
        finally:
            db.close()
        out = cleanup.sweep(t0 + timedelta(days=5))
        db = SessionLocal()
        try:
            after = db.execute(text("SELECT count(*) FROM app_settings")).scalar()
        finally:
            db.close()
        check("learned_links" not in out and table() == [] and before == after, "off again: nothing written")
    finally:
        settings.learned_links_rebuild = "on"
    check(cleanup.sweep(t0 + timedelta(days=6)).get("learned_links"), "on again: built at the next sweep")


# ===================================================== 12. the admin API
def admin_api() -> None:
    # The sweeps above ran days ahead, so they ended these sign-ins as idle.
    W.admin, W.staff, W.plain = (signed_in(i) for i in (W.admin_id, W.staff_id, W.plain_id))
    wipe()
    r = W.admin.get("/admin/learned-links")
    body = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and body.get("state") == "not_built" and body.get("build") is None and body.get("top") == []
          and body.get("shadow") is True and body.get("switch") == "on", "nothing built yet: 'not_built'", brief(r))
    add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added")])
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    check(body.get("state") == "not_enough_cases" and body.get("needed_cases") == 5
          and body["build"]["cases"]["counted"] == 1, "one confirmed case: 'not_enough_cases' (1 of 5)", body.get("state"))
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part("Right Tail Lamp", "added"),
                  part(OTHER_PART, "added", other_name="rear air vent")], signer=f"acct-{i % 2}")
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    top = body.get("top") or []
    check(body.get("state") == "ready" and top and top[0]["passes"], "enough: 'ready', passing links first", body.get("state"))
    first = top[0]
    check(set(first) == {"level", "context", "trigger", "hit", "companion", "kind", "trigger_cases", "companion_cases",
                         "trigger_weight", "companion_weight", "prompted_cases", "dismissed_cases", "signers", "rate",
                         "wilson_low", "passes", "why_not", "last_seen"}, "each link: labels, counts, rate, bound, pass",
          sorted(first))
    check(re.fullmatch(r"\d{4}-\d{2}-\d{2}", first["last_seen"] or ""), "last seen as a date", first["last_seen"])
    labels = {t["companion"] for t in top} | {t["trigger"] for t in top}
    check(f"{OTHER_PART}: rear air vent" in labels and not any(x.startswith("other:") for x in labels),
          "an Other shown by its name, never its key")
    check(len(W.admin.get("/admin/learned-links?top=3").json()["top"]) == 3
          and W.admin.get("/admin/learned-links?top=0").status_code == 422
          and W.admin.get("/admin/learned-links?top=201").status_code == 422, "?top=1..200")
    # 3C removes the name for privacy in the observations: the preview stops naming it at once.
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.other_name == "rear air vent").update({"other_name": "[removed]"})
        db.commit()
    finally:
        db.close()
    labels = {t["companion"] for t in W.admin.get("/admin/learned-links").json()["top"]}
    check(f"{OTHER_PART}: [removed]" in labels and f"{OTHER_PART}: rear air vent" not in labels,
          "a name no observation holds any more: '[removed]' before the next rebuild", labels)
    wipe()
    for i in range(6):
        add_case([part("Rear Bumper", hit="heavy"), part("Bonnet", "dismissed", how="link")], signer=f"acct-{i % 2}")
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    check(body["state"] == "none_pass" and body["top"] == [], "cases enough, no link: 'none_pass', nothing listed")
    for client, who in ((W.staff, "staff (sees all cases, may sign off)"), (W.plain, "a plain account")):
        r = client.get("/admin/learned-links")
        check(r.status_code == 403, f"403 for {who}", brief(r))
    r = TestClient(app, base_url=BASE).get("/admin/learned-links")
    check(r.status_code == 401, "401 signed out", brief(r))


# ================================================ 13. nothing else reads it
def only_the_preview() -> None:
    allowed = {"app/parts/learned_links.py", "app/api/learned_links.py", "app/api/main.py", "app/intake/cleanup.py",
               "app/reports/models.py", "app/reports/db.py", "app/config.py", "app/ai/profile.py",
               "app/api/component_queue.py"}
    users = set()
    for path in (ROOT / "app").rglob("*.py"):
        body = path.read_text(encoding="utf-8")
        if re.search(r"learned_links|LearnedLink", body):
            users.add(path.relative_to(ROOT).as_posix())
    check(users <= allowed, "only the builder, its API, the sweep, the model and settings name it: no suggestion, "
          "AI, intake or case code reads the table", sorted(users - allowed))
    main_src = (ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    allowed_lines = (
        "from app.api.learned_links import router as learned_links_router",
        "app.include_router(learned_links_router)",
        "from app.parts import learn, learned_links",
        "counted = learned_links.has_observations(db, r.id)",
        "background_tasks.add_task(learned_links.after_case_left)",
    )
    used = [x.strip() for x in main_src.splitlines() if "learned_links" in x]
    check(all(any(x.startswith(a) for a in allowed_lines) for x in used)
          and sum("add_task(learned_links.after_case_left)" in x for x in used) == 2,
          "main.py: the router, and the delete and the reopen asking for a rebuild -- nothing reads the table", used)
    queue_src = (ROOT / "app" / "api" / "component_queue.py").read_text(encoding="utf-8")
    used = [x.strip() for x in queue_src.splitlines() if "learned_links" in x]
    check(all(x == "from app.parts import learned_links" or "learned_links.after_knowledge_redacted" in x for x in used)
          and sum(x == "background_tasks.add_task(learned_links.after_knowledge_redacted)" for x in used) == 1
          and len(re.findall(r", background_tasks\)$", queue_src, re.M)) == 5,
          "component_queue.py: only asks for a rebuild, from merge, edit, redact, redact_alias and clear_copies", used)
    sweep_src = (ROOT / "app" / "intake" / "cleanup.py").read_text(encoding="utf-8")
    check("learned_links.run_due(now)" in sweep_src and "learned_links.after_case_left(now)" in sweep_src
          and "learned_links.log_failure(exc)" in sweep_src, "the sweep calls the daily step in its own try")


# ===================================================== 14. old database
def old_database() -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE learned_links"))
        marks_before = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    gone = "learned_links" not in inspect(engine).get_table_names()
    init_db()
    insp = inspect(engine)
    indexes = {i["name"] for i in insp.get_indexes("learned_links")} if "learned_links" in insp.get_table_names() else set()
    check(gone and {"ix_learned_links_trigger_hit", "ix_learned_links_context"} <= indexes,
          "a database from before: init_db makes the table and its indexes", indexes)
    with engine.connect() as conn:
        marks_after = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    check(marks_after == marks_before, "no one-time data step (an older release still rolls back)",
          marks_after - marks_before)
    check(profile.profile_id() == "4d84295c6eb2", "the detection profile is unchanged by the two new settings",
          profile.profile_id())
    check({"learned_links_rebuild", "learned_links_exclude"} <= set(profile.EXCLUDED)
          and not ({"learned_links_rebuild", "learned_links_exclude"} & set(profile.INCLUDED)),
          "both are in profile.EXCLUDED, with their reason")


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("1. the maths: Wilson, months", maths),
        ("2. the thresholds at their boundaries", thresholds),
        ("3. decay at 18 months; last seen", decay),
        ("4. the back-off", backoff),
        ("5. the echo guard, negative evidence, fittings", echo_guard),
        ("6. seeds", seeds),
        ("7. exclusions and confirmed sources", exclusions),
        ("8. as of a date, without these cases, the fingerprint", fair_test),
        ("9. end to end: delete and reopen leave no trace", end_to_end),
        ("9b. a case leaving: rebuilt at once, never failing the delete", case_leaves),
        ("9c. 3C remove for privacy: rebuilt at once", privacy_actions),
        ("10. the rebuild is atomic", atomicity),
        ("11. the daily step in the cleanup sweep", the_sweep),
        ("12. GET /admin/learned-links", admin_api),
        ("13. nothing else reads the table", only_the_preview),
        ("14. an old database; the detection profile", old_database),
    ):
        run_section(name, fn)
    _section["name"] = "end"
    check(not GEMINI, "no Gemini call anywhere (keys unset)", GEMINI)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    raise SystemExit(main_())
