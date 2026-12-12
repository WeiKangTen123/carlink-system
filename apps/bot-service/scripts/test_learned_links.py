"""Step 4B "Learn in shadow" (K3): the learned links (app/parts/
learned_links.py, models.LearnedLink, intake/cleanup.py's step,
app/api/learned_links.py). Plans: plans/2026-11-23-report-and-parts/
4B-plan.md, review-4b.md. The volume checks (600 and 2,600 cases) are in
scripts/test_learned_links_volume.py.

    python scripts/test_learned_links.py

Checked:
  1. the Wilson lower bound against known values and the formula; the
     calendar months the decay counts
  2. every threshold at its boundary: 4 vs 5 cases with the trigger (4: no
     pair even counted), 2 vs 3 with the companion, 1 vs 2 signers (of the
     cases WITH the companion), the Wilson bound just under / at / over its
     minimum
  2b. only links near the bar are stored (2 of 5 yes, 1 of 5 or 2 of 6 no;
     negative evidence too), at most ROW_CAP links, passing ones first, the
     same ones each time
  3. decay: a case 18 months and a day old counts 0.5, one a day short of
     it 1; "last seen" is the newest
  4. the back-off picks make+model+body, make+body, body+impact end, then
     all cars, by the minimum cases (none when no level has them); a link
     passing at 4 levels counts once, at the level the back-off uses
  5. the echo guard: a part added from a suggestion neither raises a link
     nor counts against it; a prompted trigger is no trigger; one side kept
     and the other added from a suggestion is on the list, not prompted
     (nor dismissed); kept AI finds count; dismissed L1 linked parts are
     negative evidence; fitting links are counted but never pass
  6. seeds: an observation of a seeded component is no evidence
  7. the practice list: an Our Ref matching an imported report's CL number
     (from its case reference or its file name; "CL10001", "cl/10001",
     "10001", spaces, any case) is never evidence, and stays so after the
     import is deleted (a lasting list of numbers, only added to);
     LEARNED_LINKS_EXCLUDE's ids; only confirmed cases count; the switch
     ships OFF (blank is off); a bad id stops the start
  7b. the practice list is recorded while the switch is off -- at the
     sweep (the start-up pass) and before an imported report is deleted --
     so turning learning on later still leaves those cases out
  8. "as of a date" and "without these cases"; the fingerprint the same for
     the same evidence, another for another
  9. end to end through the API: signed-off cases, then a delete and a
     reopen while the rebuild is held -- the dirty mark written with each,
     the Other name gone AT ONCE when no observation holds it any more (the
     purge), the two rebuild requests merged into ONE rebuild, which equals
     the build without both cases; a name typed in one case is never
     stored; no plate, VIN, name or case id anywhere
  9b. a case leaving: one without observations marks nothing; switch off
     leaves the table empty; a failing rebuild never fails the delete or
     the reopen (the names purged at once, the dirty mark kept, the next
     sweep rebuilds); N deletes while a rebuild runs make one more rebuild;
     a rebuild that read before a delete never puts the case's name back,
     and the next one leaves the case out; the sweep rebuilds at once after
     it swept observations
  9c. 3C's "remove for privacy" -- a part's texts, one other name, an edit
     with the privacy tick, the copies cleared: the old other:<name> key
     leaves the table at once, then the rebuild; a failing rebuild still
     gives the decision's answer; a decision that changes no observation
     marks nothing
  9d. a wording 3C removed (its removed prints) is never stored, shown
     "[removed]" in the preview, and purged -- Other names and fittings
  9e. the dirty mark lasts: written in the delete's own transaction (gone
     with a rollback), it makes the next sweep -- the start-up pass after a
     lost task or a restart -- purge and rebuild; a purge even when that
     rebuild fails
  10. the rebuild is atomic: a failing write (after some batches) leaves
     the old build current and no new row; readers -- the table and the
     preview -- see the old build until the pointer switches, never a row
     of another build
  11. the cleanup sweep: first run, not due, a day later, a new version, a
     dirty mark; switch off empties the table and writes nothing more; a
     failure never stops the sweep and logs no value
  12. GET /admin/learned-links: admins only; the not-built and
     not-enough-cases states; labels only, "[removed]" for a name no
     observation holds any more
  13. only the admin preview reads the table: no other module uses it; the
     delete, the reopen and 3C only mark it dirty and ask for a rebuild
  14. an old database gets the table and its indexes from init_db, with no
     one-time data step; the detection profile is unchanged
  and no Gemini call anywhere (keys unset, the client a trap).

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, the PDF render a stub, Gemini a trap, every outside connection
refused. Only made-up data. The switch ships off; these checks turn it on.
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
from contextlib import contextmanager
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
# The switch ships off (checked in setup); these checks turn it on.
os.environ["LEARNED_LINKS_REBUILD"] = "on"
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
from app.parts import component_queue as CQ  # noqa: E402
from app.parts import learned_links as L  # noqa: E402
from app.parts.history import family_and_side, model_key, normalise_item  # noqa: E402
from app.reports import case_delete, observations  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AppSetting,
    Component,
    ComponentAlias,
    ComponentCopy,
    LearnedLink,
    PartObservation,
    PastAnnexLine,
    PastLabourLine,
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
RB = "Rear Bumper"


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
    """The rows these checks make, the build, its marks and the practice
    list: each section starts clean (no rebuild left running)."""
    L.wait_idle()
    db = SessionLocal()
    try:
        for model in (PartObservation, LearnedLink, PastAnnexLine, PastLabourLine, Component, ComponentAlias,
                      ComponentCopy, QueueDecision):
            db.query(model).delete()
        db.query(Report).delete()
        db.query(AppSetting).filter(AppSetting.key.in_((L.BUILD_KEY, L.DIRTY_KEY, L.PRACTICE_KEY))).delete()
        db.commit()
    finally:
        db.close()


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextmanager
def captured():
    cap = _Capture()
    logging.getLogger("app.parts.learned_links").addHandler(cap)
    try:
        yield cap
    finally:
        logging.getLogger("app.parts.learned_links").removeHandler(cap)


@contextmanager
def worker_held():
    """The rebuild lock held: the worker's rebuild waits (a purge doesn't).
    Never call rebuild() inside."""
    L._LOCK.acquire()
    try:
        yield
    finally:
        L._LOCK.release()


@contextmanager
def build_patched(fn):
    """learned_links.build replaced (the worker and the sweep use it too)
    until every rebuild asked for meanwhile is done."""
    real = L.build
    L.build = fn(real)
    try:
        yield
        L.wait_idle()
    finally:
        L.wait_idle()
        L.build = real


def broken(_real):
    def go(*_a, **_kw):
        raise RuntimeError(f"broken with {PLATE}")

    return go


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


def all_rows() -> int:
    """Every row of the table, of any build."""
    db = SessionLocal()
    try:
        return db.query(LearnedLink).count()
    finally:
        db.close()


def meta() -> dict | None:
    db = SessionLocal()
    try:
        return L.last_build(db)
    finally:
        db.close()


def dirty() -> str | None:
    db = SessionLocal()
    try:
        return L._get(db, L.DIRTY_KEY)
    finally:
        db.close()


def preview() -> dict:
    db = SessionLocal()
    try:
        return L.preview(db)
    finally:
        db.close()


def link(rows, trigger: str, companion: str, *, level: str = "all", hit: str = "any", kind: str | None = None):
    for r in rows:
        if (r["level"], r["trigger"], r["companion"], r["hit"]) == (level, trigger, companion, hit) \
                and (kind is None or r["kind"] == kind):
            return r
    return None


def anywhere(rows, companion: str):
    """A row with this companion or trigger, at any level, context or band."""
    return next((r for r in rows if companion in (r["companion"], r["trigger"])), None)


def trigger_row(rows, trigger: str, *, level: str = "all", hit: str = "any"):
    return link(rows, trigger, "", level=level, hit=hit, kind=L.TRIGGER)


def cases_with(n: int, extra=(), **kw) -> list[str]:
    """n cases with Rear Bumper (heavy) kept and the extra parts."""
    return [add_case([part(RB, hit="heavy"), *extra], **kw) for _ in range(n)]


# ================================================================= setup
def setup() -> None:
    init_db()
    W.admin_id = new_user(SIGNER, role="admin", may_sign_off=True)
    W.admin = signed_in(W.admin_id)
    W.staff_id = new_user("Staff Member", may_sign_off=True, sees_all_cases=True)
    W.plain_id = new_user("Pat Plainuser")
    W.staff, W.plain = signed_in(W.staff_id), signed_in(W.plain_id)
    check(W.admin.get("/auth/me").status_code == 200, "an admin, a staff member and a plain account are signed in")
    check(config_module.Settings.model_fields["learned_links_rebuild"].default == "off",
          "the switch ships OFF: LEARNED_LINKS_REBUILD's default is 'off'")
    check(settings.learned_links_rebuild == "on" and settings.learned_links_exclude == "",
          "(these checks turn it on; no case listed in LEARNED_LINKS_EXCLUDE)")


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
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    b = build()
    check(b.rows == [] and b.totals["trigger_contexts"] > 0 and b.totals["trigger_contexts_kept"] == 0
          and b.totals["pairs"] == 0, "4 cases with the trigger: nothing stored, not one pair even counted (a "
          "trigger under the minimum cases; review-4b H1)", b.totals)
    r = link(build(thresholds=replace(L.DEFAULTS, min_trigger_cases=4)).rows, RB, "Tail Lamp")
    check(r and r["passes"], "(with a minimum of 4 the same cases would pass)", r)
    add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-0")
    rows = build().rows
    r = link(rows, RB, "Tail Lamp")
    check(r and r["passes"] and r["why_not"] is None and (r["trigger_cases"], r["companion_cases"], r["signers"]) == (5, 5, 2),
          "5 of 5, two signers: passes", r)
    check(abs(r["rate"] - 1.0) < 1e-12 and abs(r["wilson_low"] - L.wilson_lower(5, 5)) < 1e-12,
          "its rate and Wilson bound", (r["rate"], r["wilson_low"]))
    check(link(rows, "Tail Lamp", RB)["passes"], "and the other way round (Tail Lamp -> Rear Bumper)")

    # The companion's own count, the Wilson rule set aside to see it alone.
    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy")] + ([part("Boot Lid", "added")] if i < 2 else []), signer=f"acct-{i}")
    lax = replace(L.DEFAULTS, min_wilson=0.0)
    r = link(build(thresholds=lax).rows, RB, "Boot Lid")
    check(r and r["why_not"] == ["companion_cases"] and r["companion_cases"] == 2, "2 cases with the companion: "
          "'companion_cases' missed", r)
    add_case([part(RB, hit="heavy"), part("Boot Lid", "added")], signer="acct-9")
    r = link(build(thresholds=lax).rows, RB, "Boot Lid")
    check(r and r["passes"] and r["companion_cases"] == 3, "3 of 6: passes (Wilson rule aside)", r)
    r = link(build().rows, RB, "Boot Lid")
    check(r and r["why_not"] == ["wilson"], "with the Wilson rule, 3 of 6 does not (a lower bound under 40%)", r)

    # Signers: of the cases WITH the companion.
    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy"), part("Bonnet", "added")], signer="acct-solo")
    add_case([part(RB, hit="heavy")], signer="acct-other")
    r = link(build(thresholds=lax).rows, RB, "Bonnet")
    check(r and r["signers"] == 1 and r["why_not"] == ["signers"],
          "5 cases with the companion all signed by one person: 'signers' missed -- the trigger case another "
          "person signed doesn't count", r)
    add_case([part(RB, hit="heavy"), part("Bonnet", "added")], signer="acct-second")
    r = link(build(thresholds=lax).rows, RB, "Bonnet")
    check(r and r["signers"] == 2 and r["passes"], "a second signer: passes", r)

    # Wilson: 5 of 6 passes, 5 of 7 not; exactly the minimum passes.
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy")] + ([part("Rear Bumper Beam", "added")] if i < 5 else []),
                 signer=f"acct-{i % 2}")
    r = link(build().rows, RB, "Rear Bumper Beam")
    check(r and r["passes"] and abs(r["wilson_low"] - 0.4365) < 5e-5, "5 of 6: Wilson 0.4365, passes", r)
    at = r["wilson_low"]
    check(link(build(thresholds=replace(L.DEFAULTS, min_wilson=at)).rows, RB, "Rear Bumper Beam")["passes"],
          "a minimum exactly at the bound: passes (at least)")
    r2 = link(build(thresholds=replace(L.DEFAULTS, min_wilson=at + 1e-9)).rows, RB, "Rear Bumper Beam")
    check(not r2["passes"] and r2["why_not"] == ["wilson"], "a hair over it: 'wilson' missed", r2)
    add_case([part(RB, hit="heavy")], signer="acct-0")
    r = link(build().rows, RB, "Rear Bumper Beam")
    check(r and not r["passes"] and r["why_not"] == ["wilson"] and abs(r["wilson_low"] - 0.3589) < 5e-5,
          "5 of 7: Wilson 0.3589, 'wilson' missed", r)
    check(all(x in L.REASONS for row in build().rows for x in row["why_not"] or []), "every reason is a known one")


# ================================================ 2b. near the bar, the cap
def near_the_bar() -> None:
    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy")] + ([part("Boot Lid", "added")] if i < 2 else [])
                 + ([part("Bonnet", "added")] if i < 1 else [])
                 + ([part("Rear End Panel", "dismissed", how="link")] if i < 2 else []), signer=f"acct-{i % 2}")
    b = build()
    check(link(b.rows, RB, "Boot Lid") and not link(b.rows, RB, "Boot Lid")["passes"],
          "2 of 5 cases with the companion (40%): stored, near the bar, not passing")
    check(link(b.rows, RB, "Bonnet") is None and b.totals["links_below_bar"] > 0,
          "1 of 5: not stored, only counted in the build's facts", b.totals)
    check(link(b.rows, RB, "Rear End Panel") and link(b.rows, RB, "Rear End Panel")["dismissed_cases"] == 2,
          "2 cases of negative evidence: stored")
    add_case([part(RB, hit="heavy")], signer="acct-0")
    b = build()
    check(link(b.rows, RB, "Boot Lid") is None, "2 of 6 (33%, under the Wilson minimum): not stored")
    check(L.near_bar(2, 5, 0, L.DEFAULTS) and not L.near_bar(1, 1, 0, L.DEFAULTS)
          and not L.near_bar(2, 6, 0, L.DEFAULTS) and L.near_bar(0, 9, 2, L.DEFAULTS),
          "near_bar: 2 of 5 yes; 1 of 1 or 2 of 6 no; 2 dismissed yes")

    # The cap: passing links first, the same ones each time.
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")]
                 + ([part("Boot Lid", "added")] if i < 3 else []), signer=f"acct-{i % 2}")
    full = [r for r in build().rows if r["kind"] != L.TRIGGER]
    saved = L.ROW_CAP
    L.ROW_CAP = 2
    try:
        b1, b2 = build(), build()
    finally:
        L.ROW_CAP = saved
    links = [r for r in b1.rows if r["kind"] != L.TRIGGER]
    check(len(full) > 2 and len(links) == 2 and all(r["passes"] for r in links)
          and b1.totals["links_over_cap"] == len(full) - 2,
          "at most ROW_CAP links (here 2): the passing ones kept, the rest counted as over the cap",
          [(r["level"], r["trigger"], r["companion"]) for r in links])
    check(b1.rows == b2.rows and b1.fingerprint == build().fingerprint,
          "the same links each time; the fingerprint is the evidence's, not the cap's")


# ============================================================ 3. decay
def decay() -> None:
    wipe()
    cutoff = L.months_before(NOW, 18)
    for i in range(4):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    old = add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-0",
                   signed_at=cutoff - DAY)
    b = build()
    check(b.rows == [] and b.cases["decayed"] == 1, "a case 18 months and a day old counts half: 4.5 of the 5 needed, "
          "nothing stored; the build says one case decayed", b.cases)
    r = link(build(thresholds=replace(L.DEFAULTS, min_trigger_cases=4)).rows, RB, "Tail Lamp")
    check(r and r["trigger_weight"] == 4.5 and r["companion_weight"] == 4.5 and r["trigger_cases"] == 5,
          "(with a minimum of 4: weight 4.5 of 5 cases)", r)
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.report_id == old).update({"signed_off_at": cutoff + DAY})
        db.commit()
    finally:
        db.close()
    r = link(build().rows, RB, "Tail Lamp")
    check(r and r["trigger_weight"] == 5.0 and r["passes"], "a day short of 18 months: full weight, passes", r)
    db = SessionLocal()
    try:
        db.query(PartObservation).filter(PartObservation.report_id == old).update({"signed_off_at": cutoff})
        db.commit()
    finally:
        db.close()
    check(link(build().rows, RB, "Tail Lamp")["trigger_weight"] == 5.0, "exactly 18 months: still full")
    newest = NOW - 2 * DAY
    add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer="acct-1", signed_at=newest)
    r = link(build().rows, RB, "Tail Lamp")
    check(r and r["last_seen"] == newest, "last seen: the newest sign-off with the companion", r and r["last_seen"])


# ========================================================= 4. back-off
def backoff() -> None:
    wipe()
    rb = [part(RB, hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(5):
        add_case(rb, signer=f"acct-{i % 2}", model="modelone")
    for i in range(2):
        add_case(rb, signer=f"acct-{i % 2}", model="modeltwo")
    add_case(rb, make="Betamotors", model="modelthree")
    for i in range(4):
        add_case(rb, make="Gammamotors", model=f"g{i}", body="Sedan", end="front")
    rows = build().rows

    def pick(**q):
        return L.choose_level(rows, trigger=RB, **q)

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
    check(trigger_row(rows, RB, level="body_end") and trigger_row(rows, RB, level="body_end")["context_cases"] == 8
          and trigger_row(rows, RB)["context_cases"] == 12, "the trigger's own rows hold the context counts")
    check(L.choose_level(rows, trigger=RB, hit="heavy", make=MAKE, model_key="modelone", body_type=BODY,
                         impact_end="rear") == "make_model_body"
          and L.choose_level(rows, trigger=RB, hit="crush", make=MAKE, model_key="modelone", body_type=BODY,
                             impact_end="rear") is None, "by hit band: heavy or harder yes, crush none")
    lax = replace(L.DEFAULTS, min_trigger_cases=8)
    check(L.choose_level(rows, trigger=RB, make=MAKE, model_key="modelone", body_type=BODY,
                         impact_end="rear", thresholds=lax) == "body_end", "with a minimum of 8: body + impact end")
    check(L.choose_level(rows, trigger=RB, make="Gammamotors", model_key="g0", body_type="Sedan", impact_end="front",
                         thresholds=replace(L.DEFAULTS, min_trigger_cases=13)) is None,
          "no level with the minimum (13): none, not 'all cars' anyway")
    chosen = {r["level"] for r in rows if r["kind"] == L.TRIGGER and r["trigger"] == RB and r["hit"] == "any"
              and r["chosen"]}
    check(chosen == set(L.LEVELS), "each level is the back-off's choice for some of these cars (chosen)", chosen)
    # The model key is the first word, twins merged, as the observations keep it.
    one = observations.vehicle_fields({"vehicle_info": {"make": "Alphamotors", "model": "Jazz 1.5 RS"}}, None)
    two = observations.vehicle_fields({"vehicle_info": {"make": "Alphamotors", "model": "Fit"}}, None)
    check(one["model_key"] == two["model_key"] == model_key("Fit") == "fit", "twins merged: Jazz and Fit are one model key",
          (one["model_key"], two["model_key"]))

    # Review-4b L4: a link passing at 4 levels counts, and is listed, once
    # (no hit said: the "any" band only -- each band is a rule of its own,
    # as the link table's min_hit).
    wipe()
    for i in range(6):
        add_case([part(RB), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    b = build()
    passing = [r for r in b.rows if r["passes"]]
    check({r["level"] for r in passing} == set(L.LEVELS) and len(passing) == 8 and b.passing() == 2,
          "the same 2 links pass at all 4 levels: 2 passing, not 8", (len(passing), b.passing()))
    check(all(r["chosen"] == (r["level"] == "make_model_body") for r in b.rows),
          "only make + model + body is the back-off's choice for these cars")
    rebuild()
    top = preview()["top"]
    check(len(top) == 2 and {t["level"] for t in top} == {"make_model_body"} and meta()["passing"] == 2,
          "the preview lists and counts each link once, at the level the back-off uses",
          [(t["level"], t["trigger"], t["companion"]) for t in top])


# ========================================================= 5. echo guard
def echo_guard() -> None:
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "added", prompted=True)], signer=f"acct-{i % 2}")
    rows = build().rows
    check(link(rows, RB, "Rear Bumper Beam") is None,
          "added from a suggestion in all 6: never raises the link (nothing to store)")
    check(trigger_row(rows, "Rear Bumper Beam") is None, "and a part added from a suggestion is no trigger")
    check(trigger_row(rows, RB)["context_cases"] == 6, "the kept AI find is a trigger in all 6")
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "added")], signer=f"acct-{i % 2}")
    check(link(build().rows, RB, "Rear Bumper Beam")["passes"], "the same added unprompted: passes")
    # Mixed: 6 unprompted, 2 prompted -> 6 of 6 (the 2 left out), passes.
    for i in range(2):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "added", prompted=True)], signer="acct-0")
    r = link(build().rows, RB, "Rear Bumper Beam")
    check(r and (r["context_cases"], r["trigger_cases"], r["companion_cases"], r["prompted_cases"]) == (8, 6, 6, 2)
          and r["passes"], "6 unprompted and 2 prompted: 6 of 6, the 2 left out of this link only", r)
    wipe()
    for i in range(4):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "added")], signer=f"acct-{i % 2}")
    for i in range(2):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "added", prompted=True)], signer="acct-0")
    r = link(build().rows, RB, "Rear Bumper Beam")
    check(r and (r["context_cases"], r["trigger_cases"]) == (6, 4) and r["why_not"] == ["trigger_cases"],
          "4 unprompted and 2 prompted: the trigger has 6 cases, this link only 4 -- 'trigger_cases' missed", r)

    # Review-4b L1: one side kept, the other added from an "other side"
    # suggestion (or marked Not damaged): the family is on the list.
    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy"), part("Left Tail Lamp", "kept"),
                  part("Right Tail Lamp", "added", prompted=True), part("Left Fog Lamp", "kept"),
                  part("Right Fog Lamp", "dismissed", how="link")], signer=f"acct-{i % 2}")
    rows = build().rows
    r = link(rows, RB, "Tail Lamp")
    check(r and (r["trigger_cases"], r["companion_cases"], r["prompted_cases"]) == (5, 5, 0) and r["passes"],
          "Left Tail Lamp kept, Right Tail Lamp added from a suggestion: Tail Lamp on the list, not prompted -- 5 of 5",
          r)
    r = link(rows, RB, "Fog Lamp")
    check(r and (r["companion_cases"], r["dismissed_cases"]) == (5, 0),
          "Left Fog Lamp kept, Right Fog Lamp marked Not damaged: on the list, no negative evidence", r)

    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy"), part("Rear Bumper Beam", "kept"),
                  part("Rear End Panel", "dismissed", how="link"),
                  part("Left Rear Wheel Arch Liner", "dismissed", how="catalogue"),
                  part("Boot Lid", "removed"), part("Bonnet", "left", how="link")], signer=f"acct-{i % 2}")
    rows = build().rows
    check(link(rows, RB, "Rear Bumper Beam")["passes"], "kept AI finds count")
    r = link(rows, RB, "Rear End Panel")
    check(r and r["dismissed_cases"] == 5 and r["companion_cases"] == 0 and r["trigger_cases"] == 5,
          "an L1 linked part marked Not damaged: negative evidence (5), counted as absent", r)
    check(link(rows, RB, "Rear Wheel Arch Liner") is None, "a parts-catalogue link's dismissal: not L1, not counted")
    check(link(rows, RB, "Boot Lid") is None and link(rows, RB, "Bonnet") is None,
          "a part people removed, a suggestion left undecided: nothing")
    check(trigger_row(rows, "Boot Lid") is None, "a removed part is no trigger")

    # Fittings: renewed with the trigger part; counted, never passing.
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy", fittings=("rear bumper clip", "rear bumper side retainer")),
                  part("Right Tail Lamp", "added", fittings=("tail lamp gasket",))], signer=f"acct-{i % 2}")
    rows = build().rows
    r = link(rows, RB, "fitting:rear bumper clip", kind=L.FITTING)
    check(r and r["companion_cases"] == 6 and not r["passes"] and r["why_not"] == ["fitting_unguarded"],
          "a fitting renewed with the trigger: counted 6 of 6, never passing (no echo guard for a checklist pick)", r)
    check(link(rows, RB, "fitting:tail lamp gasket") is None
          and link(rows, "Tail Lamp", "fitting:tail lamp gasket", kind=L.FITTING),
          "a fitting belongs to its own part: the tail lamp's gasket is not the bumper's")
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"),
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
        add_case([part(RB, hit="heavy"),
                  part(OTHER_PART, "added", other_name="rear bumper side retainer", component_key="c-seeded"),
                  part(OTHER_PART, "added", other_name="rear diffuser fin", component_key="c-person")],
                 signer=f"acct-{i % 2}")
    rows = build().rows
    check(link(rows, RB, "component:c-seeded") is None and trigger_row(rows, "component:c-seeded") is None,
          "an observation of a SEEDED component: no evidence either way")
    r = link(rows, RB, "component:c-person")
    check(r and r["companion_cases"] == 6 and r["passes"], "a person's component: counted, passes", r)
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"), part(OTHER_PART, "added", other_name="rear air vent")],
                 signer=f"acct-{i % 2}")
    add_case([part(RB, hit="heavy"), part(OTHER_PART, "added", other_name="[removed]"),
              part(OTHER_PART, "added")])
    rows = build().rows
    check(link(rows, RB, "other:rear air vent")["companion_cases"] == 6
          and not any("removed" in r["companion"] or r["companion"] == "other:" for r in rows),
          "a named Other by its scrubbed name; a name removed for privacy, or none, is no evidence")


# ========================================================= 7. exclusions
def _import_line(model, **kw) -> None:
    db = SessionLocal()
    try:
        if model is PastAnnexLine:
            db.add(PastAnnexLine(make=MAKE, model="Modelone", line_no=1, section="list", item="Rear bumper",
                                 item_key="rear bumper", qty=1.0, workshop_est=100.0, adjusted_cost=80.0,
                                 origin=kw.pop("origin", "import"), confirmed=kw.pop("confirmed", True), **kw))
        else:
            db.add(PastLabourLine(make=MAKE, model="Modelone", line_no=1, description="Labour", desc_key="labour",
                                  workshop_est=50.0, adjusted_cost=40.0, **kw))
        db.commit()
    finally:
        db.close()


def exclusions() -> None:
    wipe()
    # Every link with a case behind it stored, to see each case's part.
    wide = replace(L.DEFAULTS, min_companion_cases=1, min_wilson=0.0)
    good = [add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
            for i in range(5)]
    practice = {
        "dash": add_case([part(RB, hit="heavy"), part("Bonnet", "added")], our_ref="CL-70001 (re-entry)"),
        "slash": add_case([part(RB, hit="heavy"), part("Roof", "added")], our_ref="cl/70002"),
        "bare": add_case([part(RB, hit="heavy"), part("Boot Lid", "added")], our_ref=" 70003 "),
        "file": add_case([part(RB, hit="heavy"), part("Rear Windscreen", "added")], our_ref="CL70004"),
    }
    listed = add_case([part(RB, hit="heavy"), part("Spare Wheel Well", "added")])
    unconfirmed = add_case([part(RB, hit="heavy"), part("Front Bumper", "added")], impact_confirmed=False)
    no_vehicle = add_case([part(RB, hit="heavy"), part("Front Bumper", "added")], vehicle_confirmed=False)
    reopened = add_case([part(RB, hit="heavy"), part("Front Bumper", "added")], status="Draft")
    b = build(thresholds=wide)
    check(b.cases["counted"] == 10 and link(b.rows, RB, "Bonnet"),
          "no imported report yet: the would-be practice cases count", b.cases)
    _import_line(PastAnnexLine, case_ref="CL70001", source_file="CL 70001")
    _import_line(PastAnnexLine, case_ref="CL 70002", source_file="CL 70002")
    _import_line(PastLabourLine, case_ref="CL 70003", source_file="CL 70003")
    # Only its file name says CL 70004 (review-4b L1: not by case_ref alone).
    _import_line(PastLabourLine, case_ref="Q-7", source_file="CL70004 workshop quote.xls")
    settings.learned_links_exclude = listed
    try:
        b = build(thresholds=wide)
    finally:
        settings.learned_links_exclude = ""
    gone = [name for name in ("Bonnet", "Roof", "Boot Lid", "Rear Windscreen", "Spare Wheel Well")
            if link(b.rows, RB, name)]
    check(not gone and b.cases["left_out"]["practice"] == 5,
          "an Our Ref matching an imported report's CL number -- 'CL-70001 (re-entry)', 'cl/70002', ' 70003 ', "
          "and one only a file name names -- and one in LEARNED_LINKS_EXCLUDE: never evidence", (gone, b.cases))
    check(link(b.rows, RB, "Front Bumper") is None and b.cases["left_out"]["not_confirmed"] == 2,
          "impact or make/model not confirmed by a person: never evidence", b.cases)
    check(b.cases["signed_off"] == 12 and b.cases["counted"] == 5, "a case no longer signed off is not even looked at",
          b.cases)
    check(link(b.rows, RB, "Tail Lamp")["passes"], "the 5 good ones still pass")
    check([L.ref_key(x) for x in ("CL10001", "CL/10001", "cl 10001", " 10001 ", "CL-010001 (copy)", "10 001")]
          == ["10001"] * 6 and [L.ref_key(x) for x in (PLATE, "REF 5", "", None, "quote.xls")] == [""] * 5,
          "a reference compared by its CL number, however typed; anything else (a plate) is no reference")

    # Review-4b M4: the list lasts. A rebuild adds the imports' numbers to
    # app_settings; deleting the import from the price book doesn't make the
    # re-entry evidence.
    rebuild()
    db = SessionLocal()
    try:
        stored = json.loads(L._get(db, L.PRACTICE_KEY) or "[]")
        db.query(PastAnnexLine).delete()
        db.query(PastLabourLine).delete()
        db.commit()
    finally:
        db.close()
    check(sorted(stored) == ["70001", "70002", "70003", "70004"] and all(re.fullmatch(r"\d+", x) for x in stored),
          "the lasting practice list: the numbers only, no plate or file name", stored)
    b = build(thresholds=wide)
    check(b.cases["left_out"]["practice"] == 4 and link(b.rows, RB, "Bonnet") is None,
          "the imports deleted: the practice cases are still left out", b.cases)
    rebuild()
    db = SessionLocal()
    try:
        check(sorted(L.stored_practice_refs(db)) == sorted(stored), "a rebuild never takes a number off the list")
        check(L.practice_case_ids(db) == set(practice.values()), "practice_case_ids: by Our Ref, only those cases")
    finally:
        db.close()
    _import_line(PastAnnexLine, case_ref=f"carlink:{good[0]}", source_file=f"CL {REF_BASE + 1}", origin="carlink",
                 confirmed=False)
    db = SessionLocal()
    try:
        check(L.practice_case_ids(db) == set(practice.values()),
              "a Carlink case's own learned lines never make another a practice case")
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
    check(ok and config_module.Settings(learned_links_rebuild="").learned_links_rebuild == "off"
          and config_module.Settings(learned_links_rebuild="ON").learned_links_rebuild == "on",
          "LEARNED_LINKS_REBUILD: on / off (blank is off, as the default); a typo stops the start")
    _ = (unconfirmed, no_vehicle, reopened)


# ================================= 7b. the practice list, switch off
def practice_while_off() -> None:
    """Review-4b R1: the list is recorded whatever the switch -- at each
    sweep (the start-up pass first) and before an imported report is
    deleted -- so turning learning on later still leaves the cases out."""
    from urllib.parse import quote

    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    at_start = add_case([part(RB, hit="heavy"), part("Bonnet", "added")], our_ref="CL 70021")
    at_delete = add_case([part(RB, hit="heavy"), part("Roof", "added")], our_ref="CL/70022")
    wide = replace(L.DEFAULTS, min_companion_cases=1, min_wilson=0.0)
    settings.learned_links_rebuild = "off"
    try:
        _import_line(PastAnnexLine, case_ref="CL 70021", source_file="CL 70021")
        out = cleanup.sweep(datetime.now(timezone.utc))
        db = SessionLocal()
        try:
            stored = L.stored_practice_refs(db)
        finally:
            db.close()
        check("learned_links" not in out and stored == {"70021"} and table() == [] and meta() is None,
              "switch off: the sweep (the start-up pass) records the import's CL number all the same, builds nothing",
              stored)
        _import_line(PastAnnexLine, case_ref="CL 70022", source_file="CL 70022")
        _import_line(PastLabourLine, case_ref="CL 70022", source_file="CL 70022")
        r = W.admin.delete(f"/parts-history/{quote('CL 70022')}")
        db = SessionLocal()
        try:
            stored = L.stored_practice_refs(db)
            left = db.query(PastAnnexLine).count() + db.query(PastLabourLine).count()
        finally:
            db.close()
        check(r.status_code == 200 and stored == {"70021", "70022"} and left == 1,
              "switch off: deleting an imported report records its number first (no sweep between)", (brief(r), stored))
        db = SessionLocal()
        try:
            db.query(PastAnnexLine).delete()
            db.commit()
        finally:
            db.close()
    finally:
        settings.learned_links_rebuild = "on"
    b = build(thresholds=wide)
    check(b.cases["left_out"]["practice"] == 2 and link(b.rows, RB, "Bonnet") is None
          and link(b.rows, RB, "Roof") is None,
          "switch on later, every import gone: both practice cases still left out", (b.cases, at_start, at_delete))
    r = W.admin.delete(f"/parts-history/{quote('CL 79999')}")
    check(r.status_code == 404, "(a reference with no import: 404, as before)", brief(r))


# ===================================================== 8. fair test, fingerprint
def fair_test() -> None:
    wipe()
    early = [add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}",
                      signed_at=NOW - (100 + i) * DAY) for i in range(5)]
    late = [add_case([part(RB, hit="heavy"), part("Boot Lid", "added")], signer=f"acct-{i % 2}",
                     signed_at=NOW - (10 + i) * DAY) for i in range(3)]
    d = NOW - 50 * DAY
    b = build(as_of=d)
    check(b.cases["counted"] == 5 and b.cases["left_out"]["after_as_of"] == 3 and link(b.rows, RB, "Boot Lid") is None
          and link(b.rows, RB, "Tail Lamp")["passes"], "as of a date: only the cases signed off before it", b.cases)
    check(b.as_of == d and b.meta()["as_of"].startswith(d.isoformat()), "the build says its as-of date")
    later_now = NOW + 600 * DAY
    check(build(now=later_now).cases["decayed"] == 8 and build(as_of=d, now=later_now).cases["decayed"] == 0,
          "decay is counted from the as-of date, not from the day the build runs")
    full = build()
    without = build(exclude_ids=late)
    check(without.cases["left_out"]["asked"] == 3 and without.cases["counted"] == 5
          and link(without.rows, RB, "Boot Lid") is None, "without these cases: left out", without.cases)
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
        {"part": RB, "remarks": "Replace", "condition_tokens": ["Deformed"], "condition": "Deformed",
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
    data["annex_a"] = {"items": [annex_row("Rear bumper fascia", 900.0, source_part=RB, main=True),
                                 annex_row("Rear bumper clips", 50.0, condition="Necessary", qty=10.0,
                                           source_part=RB),
                                 annex_row("Tail lamp RH", 400.0, source_part="Right Tail Lamp", main=True)]}
    ai = blank()
    ai["vehicle_info"].update(plate_number=PLATE, make="Alphamotors", model="Modelone Turbo", point_of_impact="Rear centre")
    ai["damage_summary"] = [{"part": RB, "remarks": "Replace", "condition_tokens": ["Deformed"],
                             "condition": "Deformed", "found_by": ["overall"]}]
    ai["damaged_parts"] = [RB]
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


# Made-up part names a person typed.
OWN_OTHER = ("rear towing hook cover", "rear wiper cowl")


def strip(rows) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in ("fingerprint", "built_at")} for r in rows]


def names_in(rows, meta_) -> set[str]:
    blob = json.dumps([rows, meta_], default=str).lower()
    return {name for name in OWN_OTHER if name in blob}


def counting(calls: list):
    def wrap(real):
        def go(*a, **kw):
            calls.append(1)
            return real(*a, **kw)

        return go

    return wrap


def end_to_end() -> None:
    wipe()
    # Cases 1 and 2 have the same typed name, case 3 a name of its own.
    ids = [real_case(i, boot_lid=(i == 0), own_other=OWN_OTHER[0] if i < 2 else OWN_OTHER[1]) for i in range(3)]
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
    # Two more of the same car (no API), so the trigger has its 5 cases.
    for i in range(2):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added"),
                  part(OTHER_PART, "added", other_name=OTHER_TYPED.lower())], signer=f"acct-{i}")
    L.wait_idle()
    first = rebuild()
    rows = table()
    check(first["cases"]["counted"] == 5 and link(rows, RB, "Tail Lamp")["companion_cases"] == 5
          and link(rows, RB, "other:rear spoiler endcap")["companion_cases"] == 5,
          "rebuilt from the 3 signed-off cases and 2 more", first["cases"])
    check(link(rows, RB, "fitting:rear bumper clips", kind=L.FITTING)["companion_cases"] == 3,
          "the bumper's fitting line counted under it")
    check(link(rows, RB, "Tail Lamp", level="make_model_body")["model_key"] == "modelone",
          "the context keeps the price book's model key")
    check(link(rows, RB, f"other:{OWN_OTHER[0]}") and anywhere(rows, f"other:{OWN_OTHER[1]}") is None
          and anywhere(rows, "Boot Lid") is None,
          "a name typed in 2 of the 5 cases is stored; one typed in a single case never is (nor Boot Lid, 1 of 5)")
    check(not no_trace(rows, first, ids), "no plate, VIN, name, account or case id in the table or its facts",
          no_trace(rows, first, ids))
    cols = {c.key for c in LearnedLink.__table__.columns}
    check(not (cols & {"report_id", "plate", "vin", "name", "signed_by", "note", "price", "workshop_est", "photo"}),
          "and no column for one", cols)

    # The delete and the reopen while a rebuild is held: no rebuild is
    # asked for below but theirs.
    want = build(exclude_ids=[ids[0], ids[1]])
    calls: list = []
    with build_patched(counting(calls)):
        with worker_held():
            mark0 = dirty()
            r = W.admin.delete(f"/reports/{ids[0]}")
            check(r.status_code == 200, "the first case is deleted", brief(r))
            mark1 = dirty()
            check(mark1 and mark1 != mark0 and meta()["fingerprint"] == first["fingerprint"]
                  and link(table(), RB, f"other:{OWN_OTHER[0]}"),
                  "the dirty mark written with the delete; the name typed in the other case too stays until the "
                  "rebuild")
            r = W.admin.post(f"/reports/{ids[1]}/reopen")
            check(r.status_code == 200, "the second case is reopened", brief(r))
            rows, now_meta = table(), meta()
            check(dirty() != mark1 and now_meta["fingerprint"] == first["fingerprint"]
                  and names_in(rows, now_meta) == set() and link(rows, RB, "Tail Lamp"),
                  "AT ONCE after the reopen, before any rebuild: the name no observation holds any more is gone "
                  "(the purge); the other rows wait for the rebuild", names_in(rows, now_meta))
    rows, after = table(), meta()
    check(len(calls) == 1, "the two requests made ONE rebuild (the worker)", len(calls))
    check(after and after["fingerprint"] == want.fingerprint and strip(rows) == want.rows
          and after["cases"]["counted"] == 3 and after["dirty"] == dirty(),
          "the worker's rebuild: the same rows and fingerprint as the build without both cases; the mark covered",
          after and after["cases"])
    check(not no_trace(rows, after, ids) and names_in(rows, after) == set(), "no trace of them in the table or its facts")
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
    base = [part(RB, hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    rebuild()
    before, mark = meta(), dirty()
    r = W.admin.delete(f"/reports/{_add_bare_case()}")
    L.wait_idle()
    check(r.status_code == 200 and meta() == before and dirty() == mark,
          "a case with no observations deleted: nothing of it was counted, nothing marked or rebuilt", brief(r))

    # Switch off: the delete answers, the table is left empty, nothing marked.
    gone = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[0])])
    rebuild()
    check(table(), "(a build)")
    settings.learned_links_rebuild = "off"
    try:
        r = W.admin.delete(f"/reports/{gone}")
        L.wait_idle()
        check(r.status_code == 200 and not _report_exists(gone) and table() == [] and all_rows() == 0
              and meta() is None and dirty() is None,
              "switch off: the delete answers 200 and leaves the table, its facts and marks empty", brief(r))
    finally:
        settings.learned_links_rebuild = "on"

    # A failing rebuild: the delete and the reopen still answer; the names
    # only they held go at once; the mark stays for the next sweep.
    wipe()
    for i in range(3):
        add_case(base, signer=f"acct-{i % 2}")
    victim = add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[1])], signer="acct-1")
    reopened = real_case(40, own_other=OWN_OTHER[1])
    check(sign_off(reopened).status_code == 200, "(a case signed off through the API, to reopen)")
    L.wait_idle()
    rebuild()
    check(link(table(), RB, f"other:{OWN_OTHER[1]}"), "(a build holding the name both cases typed)")
    with captured() as cap, build_patched(broken):
        r1 = W.admin.delete(f"/reports/{victim}")
        r2 = W.admin.post(f"/reports/{reopened}/reopen")
    check(r1.status_code == 200 and not _report_exists(victim), "a failing rebuild: the delete still answers 200, the "
          "case is gone", brief(r1))
    check(r2.status_code == 200, "and the reopen still answers 200", brief(r2))
    check(not names_in(table(), meta()) and table() and dirty() != meta()["dirty"],
          "the name they held gone at once (the purge); the dirty mark kept: still due")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines) and not any(PLATE in line for line in cap.lines),
          "the failure logged by its kind only, never a value", cap.lines)
    out = cleanup.sweep(datetime.now(timezone.utc))
    check(out.get("learned_links") and meta()["fingerprint"] == build().fingerprint
          and meta()["dirty"] == dirty() and meta()["cases"]["counted"] == 3,
          "the next sweep rebuilds it, without the two cases", out.get("learned_links"))

    # Review-4b R6: the mark failing never fails the delete, and its log
    # line carries the error's kind only -- no case id, no message.
    doomed = add_case(base, signer="acct-1")
    real_mark = L.mark_dirty_if_counted

    def failing(*_a, **_kw):
        raise RuntimeError(f"broken with {PLATE}")

    cap = _Capture()
    logging.getLogger("app.reports.case_delete").addHandler(cap)
    L.mark_dirty_if_counted = failing
    try:
        r = W.admin.delete(f"/reports/{doomed}")
    finally:
        L.mark_dirty_if_counted = real_mark
        logging.getLogger("app.reports.case_delete").removeHandler(cap)
    L.wait_idle()
    check(r.status_code == 200 and not _report_exists(doomed), "the dirty mark failing: the delete still answers 200",
          brief(r))
    check(any("RuntimeError" in line for line in cap.lines)
          and not any(doomed in line or PLATE in line for line in cap.lines),
          "and its log line names the error's kind only: no case id, no message", cap.lines)

    # CodeQL #70: a forget step failing never fails the delete either, and
    # its log line is the step and the error's kind only -- no case id, no
    # message, no traceback.
    doomed = add_case(base, signer="acct-1")
    real_forget = case_delete.accuracy.forget

    def failing_forget(*_a, **_kw):
        raise RuntimeError(f"broken with {PLATE}")

    cap = _Capture()
    records: list[logging.LogRecord] = []
    cap.emit = lambda rec: (records.append(rec), cap.lines.append(rec.getMessage()))
    logging.getLogger("app.reports.case_delete").addHandler(cap)
    case_delete.accuracy.forget = failing_forget
    try:
        r = W.admin.delete(f"/reports/{doomed}")
    finally:
        case_delete.accuracy.forget = real_forget
        logging.getLogger("app.reports.case_delete").removeHandler(cap)
    L.wait_idle()
    check(r.status_code == 200 and not _report_exists(doomed), "a forget step failing: the delete still answers 200",
          brief(r))
    check(any("AI accuracy" in line and "RuntimeError" in line for line in cap.lines)
          and not any(doomed in line or PLATE in line for line in cap.lines)
          and not any(rec.exc_info for rec in records),
          "and its log line names the step and the error's kind only: no case id, no message, no traceback", cap.lines)

    # Review-4b M1: N deletes while a rebuild is held make one more rebuild.
    wipe()
    for i in range(5):
        add_case(base, signer=f"acct-{i % 2}")
    extra = [add_case(base, signer="acct-2") for _ in range(4)]
    rebuild()
    calls: list = []
    with build_patched(counting(calls)):
        with worker_held():
            codes = [W.admin.delete(f"/reports/{rid}").status_code for rid in extra]
            workers = sum(t.name == "learned-links" for t in threading.enumerate())
    check(codes == [200] * 4 and workers == 1 and len(calls) == 1 and meta()["fingerprint"] == build().fingerprint,
          "4 deletes while a rebuild is held: ONE worker thread, one rebuild after, which leaves all 4 out",
          (codes, workers, len(calls)))

    # A rebuild that read before a delete: it never puts the case's name
    # back, and the delete's rebuild runs after it, never interleaved.
    wipe()
    for i in range(3):
        add_case(base, signer=f"acct-{i % 2}")
    targets = [add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[0])], signer=f"acct-{i}")
               for i in range(2)]
    rebuild()
    check(link(table(), RB, f"other:{OWN_OTHER[0]}"), "(a build holding the name the two cases typed)")
    events: list[str] = []
    read = threading.Event()
    wrote: list = []

    def slow(real):
        def go(*a, **kw):
            events.append("in")
            out_ = real(*a, **kw)
            if not read.is_set():
                read.set()
                time.sleep(0.6)
            events.append("out")
            return out_

        return go

    def sweep_like():
        wrote.append(rebuild())

    with build_patched(slow):
        th = threading.Thread(target=sweep_like)
        th.start()
        read.wait(10)
        codes = [W.admin.delete(f"/reports/{rid}").status_code for rid in targets]
        th.join(30)
    rows, after = table(), meta()
    check(codes == [200, 200] and events == ["in", "out", "in", "out"],
          "deletes while a rebuild runs: the two rebuilds one after the other, never interleaved", events)
    check(wrote and wrote[0]["links"] >= 0 and link(rows, RB, f"other:{OWN_OTHER[0]}") is None and after
          and after["fingerprint"] == build(exclude_ids=targets).fingerprint and after["build_id"] != wrote[0]["build_id"],
          "the one begun before the deletes was purged before it went live, the deletes' rebuild wrote last: nothing "
          "of the cases is put back")

    # The sweep: observations of a case no longer signed off swept -- rebuilt
    # in the same sweep, not a day later.
    wipe()
    for i in range(6):
        add_case(base, signer=f"acct-{i % 2}")
    odd = add_case(base, signer="acct-1")
    t0 = datetime.now(timezone.utc)
    got = cleanup.sweep(t0).get("learned_links")
    check(got and got["cases"]["counted"] == 7, "(the sweep's first build)", got)
    db = SessionLocal()
    try:
        db.query(Report).filter(Report.id == odd).update({"status": "confirmed"})
        db.commit()
    finally:
        db.close()
    out = cleanup.sweep(t0 + timedelta(hours=1))
    check(out.get("part_observations") and out.get("learned_links") and out["learned_links"]["cases"]["counted"] == 6,
          "observations of a case no longer signed off swept: rebuilt in the same sweep, an hour after the last build",
          out.get("learned_links"))
    check(cleanup.sweep(t0 + timedelta(hours=2)).get("learned_links", "absent") is None, "nothing swept: not due")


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


def _group(i: int, typed) -> list[str]:
    """5 signed-off cases of a made-up make of their own (so a name typed in
    2 of them is near the bar in that make's context); typed(n): case n's
    extra parts."""
    base = [part(RB, hit="heavy"), part("Right Tail Lamp", "added")]
    return [add_case([*base, *typed(n)], make=f"Privmotors{i}", signer=f"acct-{n % 2}") for n in range(5)]


def _own(key: str, name: str):
    """Cases 1 and 2 of the group: the component picked, and the same name
    also typed as a plain Other."""
    return lambda n: [part(OTHER_PART, "added", other_name=name, component_key=key),
                      part(OTHER_PART, "added", other_name=name)] if n < 2 else []


def _holds(name: str) -> bool:
    return name in json.dumps([table(), meta()], default=str).lower()


def _fresh() -> bool:
    L.wait_idle()
    m = meta()
    return bool(m) and m["fingerprint"] == build().fingerprint and m["dirty"] == dirty()


def privacy_actions() -> None:
    wipe()
    _component("c-priv-1", "Rear spoiler blade trim")
    _group(1, _own("c-priv-1", PRIVATE[0]))
    _component("c-priv-2", "Rear diffuser blade")
    _group(2, _own("c-priv-2", PRIVATE[1]))
    _component("c-priv-3", "Rear bumper corner moulding")
    _group(3, _own("c-priv-3", PRIVATE[2]))
    _component("c-priv-4", "Tailgate garnish strip")
    elsewhere = _group(4, lambda n: [part(OTHER_PART, "added", other_name=PRIVATE[3], component_key="c-priv-4")]
                       if n == 0 else [part(OTHER_PART, "added", other_name=PRIVATE[3])] if n in (1, 2) else [])
    _component("c-priv-5", "Rear valance finisher")
    _group(5, _own("c-priv-5", PRIVATE[4]))
    _component("c-pending", "Rear wheel arch flare", status="pending")
    rebuild()
    check(all(link(table(), RB, f"other:{n}", level="make_model_body") for n in PRIVATE),
          "(a build holding the five typed names)")

    # A decision that changes no observation: nothing marked or rebuilt.
    before, mark = meta(), dirty()
    r = W.admin.post("/admin/components/c-pending/approve")
    L.wait_idle()
    check(r.status_code == 200 and meta() == before and dirty() == mark,
          "approving a part changes no observation: nothing marked or rebuilt", brief(r))

    with worker_held():
        r = W.admin.post("/admin/components/c-priv-1/redact", json={"texts": _privacy_texts("c-priv-1")})
        held = (not _holds(PRIVATE[0]), dirty() != mark, meta()["fingerprint"] == before["fingerprint"])
    check(r.status_code == 200 and "decided" in r.json() and held == (True, True, True),
          "remove for privacy (a part's texts): its name typed as an Other gone from the table AT ONCE (the purge, "
          "the rebuild still held), the dirty mark written with the decision", (brief(r), held))
    check(_fresh(), "then the worker's rebuild")

    r = W.admin.post("/admin/components/aliases", json={"target_key": "c-priv-2", "text": "Rear diffuser vane"})
    check(r.status_code == 200, "(an other name added)", brief(r))
    L.wait_idle()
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
          "a removal whose name is also typed in other cases: those copies wait for the admin (still counted)",
          brief(r))
    groups = W.admin.get("/admin/components").json().get("copies") or []
    group = next((g for g in groups if any(i["kind"] == "observation" for i in g["items"])), None)
    ids = [i["id"] for i in group["items"] if i["kind"] == "observation"] if group else []
    check(group and len(ids) == 2, "(the two copies are listed)", groups)
    r = W.admin.post("/admin/components/copies/clear", json={"version": group["version"] if group else 0, "ids": ids})
    check(r.status_code == 200 and "decided" in r.json() and not _holds(PRIVATE[3]) and _fresh(),
          "the copies cleared: the name gone from the table at once", brief(r))
    db = SessionLocal()
    try:
        names = {n for (n,) in db.query(PartObservation.other_name).filter(PartObservation.report_id.in_(elsewhere))}
    finally:
        db.close()
    check("[removed]" in names and PRIVATE[3] not in names, "(the copies are '[removed]' in their observations)", names)

    # A failing rebuild: the decision's own answer; the name still goes.
    with captured() as cap, build_patched(broken):
        texts = _privacy_texts("c-priv-5")
        r = W.admin.post("/admin/components/c-priv-5/redact", json={"texts": texts})
    check(r.status_code == 200 and "decided" in r.json() and "approved" in r.json(),
          "a failing rebuild: the removal still gives its normal answer", brief(r))
    check(not _holds(PRIVATE[4]) and dirty() != meta()["dirty"],
          "the name gone all the same (the purge); the dirty mark kept for the next sweep")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines)
          and not any(PRIVATE[4] in line for line in cap.lines), "logged by its kind only", cap.lines)


# =========================================== 9d. wordings 3C removed
def removed_wordings() -> None:
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy", fittings=("rear bumper clip", "rear bumper side retainer")),
                  part(OTHER_PART, "added", other_name="rear spoiler endcap")], signer=f"acct-{i % 2}")
    rebuild()
    rows = table()
    check(anywhere(rows, "fitting:rear bumper clip") and anywhere(rows, "other:rear spoiler endcap"),
          "(a build holding a fitting wording and an Other name)")
    # 3C removes both for privacy as price-book wordings (its removed
    # prints; another spelling) -- the observations still hold the fitting
    # wording (3C's removal doesn't reach observation fittings).
    db = SessionLocal()
    try:
        db.add(QueueDecision(component_key="c-gone", action="redacted",
                             detail={"removed_prints": [CQ._book_print("Rear Bumper Clips"),
                                                        CQ._book_print("REAR SPOILER  ENDCAPS")]}))
        db.commit()
    finally:
        db.close()
    body = W.admin.get("/admin/learned-links").json()
    labels = {t["companion"] for t in body["top"]} | {t["trigger"] for t in body["top"]}
    blob = json.dumps(body).lower()
    check("[removed]" in labels and f"{OTHER_PART}: [removed]" in labels and "rear bumper side retainer" in labels
          and "rear bumper clip" not in blob and "spoiler endcap" not in blob,
          "the preview shows a removed wording, and a removed Other name, as '[removed]' at once", sorted(labels))
    removed = L.purge()
    rows = table()
    check(removed > 0 and not anywhere(rows, "fitting:rear bumper clip") and not anywhere(rows, "other:rear spoiler endcap")
          and anywhere(rows, "fitting:rear bumper side retainer"),
          "the purge deletes their rows (fitting: keys too); the other wording stays", removed)
    b = build()
    check(not anywhere(b.rows, "fitting:rear bumper clip") and not anywhere(b.rows, "other:rear spoiler endcap")
          and anywhere(b.rows, "fitting:rear bumper side retainer"), "and a build never stores them again")


# =========================================== 9e. the dirty mark lasts
def dirty_mark() -> None:
    wipe()
    base = [part(RB, hit="heavy"), part("Right Tail Lamp", "added")]
    for i in range(3):
        add_case(base, signer=f"acct-{i % 2}")
    held = [add_case([*base, part(OTHER_PART, "added", other_name=OWN_OTHER[0])], signer=f"acct-{i}")
            for i in range(2)]
    t0 = datetime.now(timezone.utc)
    cleanup.sweep(t0)
    check(link(table(), RB, f"other:{OWN_OTHER[0]}") and dirty() is None, "(a build; nothing marked)")
    # Written in the delete's own transaction: a rollback takes it back.
    db = SessionLocal()
    try:
        case_delete.delete_case_parts(db, held[0], remove_files=False)
        db.delete(db.get(Report, held[0]))
        check(dirty() is None, "not visible before the delete commits")
        db.rollback()
    finally:
        db.close()
    check(dirty() is None and _report_exists(held[0]), "the delete rolled back: no mark")
    # A lost task (no purge, no rebuild asked): the two cases deleted with
    # their mark committed, nothing else.
    for rid in held:
        db = SessionLocal()
        try:
            case_delete.delete_case_parts(db, rid, remove_files=False)
            db.delete(db.get(Report, rid))
            db.commit()
        finally:
            db.close()
    check(dirty() and dirty() != meta()["dirty"] and link(table(), RB, f"other:{OWN_OTHER[0]}"),
          "deleted with the mark in the same commit; the table still as it was (the task lost)")
    # The next sweep (the start-up pass after a restart): a purge, then a
    # rebuild -- even when that rebuild fails, the names go.
    with captured() as cap, build_patched(broken):
        out = cleanup.sweep(t0 + timedelta(minutes=5))
    check(out.get("learned_links", "absent") is None and not names_in(table(), meta()) and table()
          and dirty() != meta()["dirty"],
          "the next sweep, its rebuild failing: the names no observation holds purged all the same; still due",
          cap.lines)
    out = cleanup.sweep(t0 + timedelta(minutes=10))
    check(out.get("learned_links") and meta()["fingerprint"] == build().fingerprint and meta()["dirty"] == dirty(),
          "the sweep after: rebuilt, the mark covered (not a day later)")
    check(cleanup.sweep(t0 + timedelta(minutes=15)).get("learned_links", "absent") is None, "then not due")
    db = SessionLocal()
    try:
        before = db.execute(text("SELECT count(*) FROM app_settings")).scalar()
        settings.learned_links_rebuild = "off"
        try:
            L.mark_dirty(db)
            check(not L.mark_dirty_if_counted(db, "any-id"), "switch off: nothing marked")
            db.commit()
        finally:
            settings.learned_links_rebuild = "on"
        after = db.execute(text("SELECT count(*) FROM app_settings")).scalar()
    finally:
        db.close()
    check(before == after, "(no row written)")


# ========================================================= 10. atomicity
def atomicity() -> None:
    wipe()
    for i in range(6):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    before_meta = rebuild()
    before = table()
    check(before and before_meta["links"] > 0 and all_rows() == len(before), "a build in the table", before_meta)
    add_case([part(RB, hit="heavy"), part("Bonnet", "added")])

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
    check(raised and table() == before and meta() == before_meta and all_rows() == len(before),
          "the new build's rows written, then a failure before the switch: the old rows and facts as they were, the "
          "new rows gone")

    saved_count, saved_batch = L._count, L.BATCH

    def bad_rows(cases, th, totals=None):
        rows = saved_count(cases, th, totals)
        return rows + [{**rows[-1], "trigger": None}]

    L._count, L.BATCH = bad_rows, 3
    try:
        rebuild()
        raised = False
    except Exception:
        raised = True
    finally:
        L._count, L.BATCH = saved_count, saved_batch
    check(raised and table() == before and meta() == before_meta and all_rows() == len(before),
          "a row the database refuses after some batches went in: nothing changes either")

    # Review-4b R2: the preview reads the current build only -- not a build
    # being written, nor rows a failed delete left of an older one.
    top_before = preview()["top"]
    db = SessionLocal()
    try:
        stray = {**{k: v for k, v in table()[-1].items()}, "build_id": "0" * 16, "passes": True, "chosen": True,
                 "kind": L.PART, "companion": "Roof", "companion_cases": 9, "wilson_low": 0.99}
        db.add(LearnedLink(**stray))
        db.commit()
    finally:
        db.close()
    check(preview()["top"] == top_before and meta()["passing"] == before_meta["passing"],
          "a row of another build (left by a failed delete): not in the preview")
    seen: list = []
    real_purge = L.purge

    def spy(db=None):
        seen.append((table(), preview()["top"]))
        return real_purge(db)

    L.purge = spy
    try:
        after = rebuild()
    finally:
        L.purge = real_purge
    check(seen and seen[0][0] == before and seen[0][1] == top_before,
          "while the new build is written, readers -- the table and the preview -- see the old one",
          seen and (len(seen[0][1]), len(top_before)))
    check(all_rows() == len(table()), "after the switch only the new build is left (the stray rows too gone)")
    check(after["fingerprint"] != before_meta["fingerprint"] and after["cases"]["counted"] == 7,
          "the next good rebuild replaces it whole")
    check({r["fingerprint"] for r in table()} == {after["fingerprint"]}, "every row carries the one build's fingerprint")


# ======================================================== 11. the sweep
def the_sweep() -> None:
    wipe()
    for i in range(5):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")], signer=f"acct-{i % 2}")
    t0 = datetime.now(timezone.utc)
    out = cleanup.sweep(t0)
    got = out.get("learned_links")
    check(got and got["cases"]["counted"] == 5 and table(), "the first sweep builds it (the switch on)", got)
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
    db = SessionLocal()
    try:
        L.mark_dirty(db)
        db.commit()
    finally:
        db.close()
    check(cleanup.sweep(t0 + timedelta(hours=27)).get("learned_links"), "a dirty mark: rebuilt at once")

    with captured() as cap, build_patched(broken):
        out = cleanup.sweep(t0 + timedelta(days=3))
    check("drafts" in out and out.get("learned_links", "absent") is None, "a failing rebuild: the sweep still answers")
    check(any("rebuild failed (RuntimeError)" in line for line in cap.lines) and not any(PLATE in line for line in cap.lines),
          "and logs the failure by its kind only, never a value", cap.lines)

    settings.learned_links_rebuild = "off"
    try:
        out = cleanup.sweep(t0 + timedelta(days=4))
        check("learned_links" not in out and table() == [] and all_rows() == 0 and meta() is None and dirty() is None,
              "switch off: no key in the sweep's answer, the table, its facts and its mark emptied")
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
    add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added")])
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    check(body.get("state") == "not_enough_cases" and body.get("needed_cases") == 5
          and body["build"]["cases"]["counted"] == 1, "one confirmed case: 'not_enough_cases' (1 of 5)", body.get("state"))
    for i in range(6):
        add_case([part(RB, hit="heavy"), part("Right Tail Lamp", "added"),
                  part(OTHER_PART, "added", other_name="rear air vent")], signer=f"acct-{i % 2}")
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    top = body.get("top") or []
    check(body.get("state") == "ready" and top and top[0]["passes"], "enough: 'ready', passing links first", body.get("state"))
    first = top[0]
    check(set(first) == {"level", "context", "trigger", "hit", "companion", "kind", "trigger_cases", "companion_cases",
                         "trigger_weight", "companion_weight", "prompted_cases", "dismissed_cases", "signers", "rate",
                         "wilson_low", "passes", "why_not", "last_seen", "switched_off"},
          "each link: labels, counts, rate, bound, pass (and step 4C's switched_off)",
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
        add_case([part(RB, hit="heavy"), part("Bonnet", "dismissed", how="link")], signer=f"acct-{i % 2}")
    rebuild()
    body = W.admin.get("/admin/learned-links").json()
    check(body["state"] == "none_pass" and body["top"] == [], "cases enough, no link: 'none_pass', nothing listed")
    settings.learned_links_rebuild = "off"
    try:
        body = W.admin.get("/admin/learned-links").json()
    finally:
        settings.learned_links_rebuild = "on"
    check(body.get("switch") == "off", "the switch as it is: 'off'", body.get("switch"))
    for client, who in ((W.staff, "staff (sees all cases, may sign off)"), (W.plain, "a plain account")):
        r = client.get("/admin/learned-links")
        check(r.status_code == 403, f"403 for {who}", brief(r))
    r = TestClient(app, base_url=BASE).get("/admin/learned-links")
    check(r.status_code == 401, "401 signed out", brief(r))


# ================================================ 13. nothing else reads it
def only_the_preview() -> None:
    allowed = {"app/parts/learned_links.py", "app/api/learned_links.py", "app/api/main.py", "app/intake/cleanup.py",
               "app/reports/models.py", "app/reports/db.py", "app/config.py", "app/ai/profile.py",
               "app/api/component_queue.py", "app/reports/case_delete.py", "app/api/parts.py",
               # Step 4D's read-only admin report (promotion candidates) and its
               # API: reads the current build, never writes it, and changes no
               # suggestion.
               "app/parts/promotion.py", "app/api/promotion.py",
               # Step 4C: the learned-link switches and the Measure page (read
               # the current build, write only link_switches rows) -- and the
               # knowledge stamp's "learned_links" key (null: nothing reads
               # the table there).
               "app/parts/link_switches.py", "app/api/measure.py", "app/reports/measure.py",
               "app/reports/knowledge.py"}
    users = set()
    for path in (ROOT / "app").rglob("*.py"):
        body = path.read_text(encoding="utf-8")
        if re.search(r"learned_links|LearnedLink", body):
            users.add(path.relative_to(ROOT).as_posix())
    check(users <= allowed, "only the builder, its API, the sweep, the model, settings and the change paths name it: "
          "no suggestion, AI, intake or case code reads the table", sorted(users - allowed))
    main_src = (ROOT / "app" / "api" / "main.py").read_text(encoding="utf-8")
    allowed_lines = (
        "from app.api.learned_links import router as learned_links_router",
        "app.include_router(learned_links_router)",
        "from app.parts import learn, learned_links",
        "counted = learned_links.has_observations(db, r.id)",
        "background_tasks.add_task(learned_links.after_change)",
    )
    used = [x.strip() for x in main_src.splitlines() if "learned_links" in x and not x.strip().startswith("#")]
    check(all(any(x.startswith(a) for a in allowed_lines) for x in used)
          and sum("add_task(learned_links.after_change)" in x for x in used) == 2,
          "main.py: the router, and the delete and the reopen asking for a purge and a rebuild -- nothing reads the "
          "table", used)
    queue_src = (ROOT / "app" / "api" / "component_queue.py").read_text(encoding="utf-8")
    used = [x.strip() for x in queue_src.splitlines() if "learned_links" in x and not x.strip().startswith("#")]
    check(all(x in ("from app.parts import learned_links", "learned_links.mark_dirty(db)",
                    "background_tasks.add_task(learned_links.after_change)") or x.startswith('"""') or "(learned_links."
                  in x for x in used)
          and sum(x == "background_tasks.add_task(learned_links.after_change)" for x in used) == 1
          and sum(x == "learned_links.mark_dirty(db)" for x in used) == 1
          and len(re.findall(r", background_tasks\)$", queue_src, re.M)) == 5,
          "component_queue.py: only marks it dirty and asks for a purge and a rebuild, from merge, edit, redact, "
          "redact_alias and clear_copies", used)
    sweep_src = (ROOT / "app" / "intake" / "cleanup.py").read_text(encoding="utf-8")
    check("learned_links.run_due(now)" in sweep_src and "learned_links.mark_dirty(db)" in sweep_src
          and "learned_links.log_failure(exc)" in sweep_src and "after_case_left" not in sweep_src,
          "the sweep marks swept observations and runs its step in its own try")
    delete_src = (ROOT / "app" / "reports" / "case_delete.py").read_text(encoding="utf-8")
    used = [x.strip() for x in delete_src.splitlines() if "learned_links" in x and not x.strip().startswith("#")]
    check(sum("learned_links.mark_dirty_if_counted(db, report_id)" in x for x in used) == 1,
          "case_delete.py: only the dirty mark, in the caller's transaction", used)
    parts_src = (ROOT / "app" / "api" / "parts.py").read_text(encoding="utf-8")
    used = [x.strip() for x in parts_src.splitlines() if "learned_links" in x and not x.strip().startswith("#")]
    check(all(x in ("from app.parts import catalogue, learned_links",
                    "learned_links.remember_practice_refs(db, commit=False)") for x in used) and len(used) == 2,
          "api/parts.py: only records the practice list before an imported report is deleted", used)
    check("learned_links.record_practice_refs()" in sweep_src, "the sweep records the practice list, whatever the switch")


# ===================================================== 14. old database
def old_database() -> None:
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE learned_links"))
        marks_before = {k for (k,) in conn.execute(text("SELECT key FROM app_settings WHERE key LIKE 'upgrade:%'"))}
    gone = "learned_links" not in inspect(engine).get_table_names()
    init_db()
    insp = inspect(engine)
    indexes = {i["name"] for i in insp.get_indexes("learned_links")} if "learned_links" in insp.get_table_names() else set()
    check(gone and {"ix_learned_links_build_trigger", "ix_learned_links_build_context"} <= indexes,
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
        ("2b. only links near the bar; the cap", near_the_bar),
        ("3. decay at 18 months; last seen", decay),
        ("4. the back-off; a link counted once", backoff),
        ("5. the echo guard, negative evidence, fittings", echo_guard),
        ("6. seeds", seeds),
        ("7. exclusions, the lasting practice list, confirmed sources", exclusions),
        ("7b. the practice list recorded while the switch is off", practice_while_off),
        ("8. as of a date, without these cases, the fingerprint", fair_test),
        ("9. end to end: delete and reopen leave no trace", end_to_end),
        ("9b. a case leaving: purged at once, rebuilt once, never failing the delete", case_leaves),
        ("9c. 3C remove for privacy: purged at once, then rebuilt", privacy_actions),
        ("9d. wordings 3C removed: never stored, '[removed]', purged", removed_wordings),
        ("9e. the dirty mark lasts", dirty_mark),
        ("10. the rebuild is atomic", atomicity),
        ("11. the cleanup sweep", the_sweep),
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
