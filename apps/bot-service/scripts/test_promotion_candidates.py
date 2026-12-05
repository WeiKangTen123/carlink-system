"""Step 4D "Promotion candidates": the read-only admin report of which
learned links and learned components have the evidence for P2 / P3 / P4
(app/parts/promotion.py, app/api/promotion.py). Plan: plans/2026-11-23-
report-and-parts/L-library-cycle.md C.4 and F "4D".

    python scripts/test_promotion_candidates.py

Checked:
  1. the maths: cases still needed at and around a bar (whole and half
     weights); "more cases with both" agrees with 4B's own why-not on a
     grid of counts, and is the fewest (one less fails)
  2. P2 at each bar (4B's thresholds): 4 vs 5 cases with the trigger, 2 vs
     3 with both, 1 vs 2 signers, the Wilson bound just under / at, 29 vs 30
     real sign-offs; a fitting link never passes; 4B's word wins
  3. P3 (proposed) at each bar: 9.5 / 10 cases, 2 / 3 signers; no main
     part; a fitting not counted; met = "waiting" (the dismiss rate can't
     be measured before 5A); under 30 real sign-offs, "waiting" on them too
  4. P4 (proposed) at each bar: 14.5 / 15 cases, 2 / 3 signers, 1 / 2
     makes; never a fitting, a mechanical part or a hidden one; area unknown
     (that alone missing); hidden not known: no main part = "not yet", a
     visible main part = at best "waiting" (its visibility can't be recorded
     yet: checked by eye); under 30 real sign-offs at most "waiting"; the
     same side read on the car's side, both sides for a part with no side
     (and its Sides to set); at most 5 marked for a first release,
     "qualifies" only
  5. empty data: an honest "not enough signed-off cases yet", empty lists,
     4B "off" (the switch ships off) or "not built", never a failure
  6. counting from observations by 4B's source rules: next to the main
     part, the AI read its area (AI finds, zone reads, no AI draft), the
     echo guard, practice and unconfirmed cases, seeds, pending / removed /
     rejected components, decay, a merged component counted for its target,
     no first release while visibility isn't known; with it known, at most 5
  7. P2 from 4B's build (switch on): a component's best link, the ~30
     sign-offs, the links list with what is missing; switch off: "not
     built yet", the table's leftovers unused
  8. GET /admin/promotion-candidates: admins only (403 staff and a plain
     account, 401 signed out)
  9. no personal data in the answer: no plate, VIN, name, account id, case
     id, Our Ref, removed name or wording
  10. read only: not one INSERT / UPDATE / DELETE while it runs; the module
     reads no AI, suggestion or detection code; the detection profile is
     unchanged
  11. the review's findings (review-4d), end to end: no main part / a
     visible main part never "qualifies" for P4 (M1); a right-side read
     doesn't count for a left-side part, a part of unknown side not at all
     (M2), a part with no side counted where both sides were read and its
     Sides named as what is missing (re-review R-L2), a wheels-area part
     read by a wheel / tyre find or a zone read of its side (C-L1); under
     30 sign-offs
     nothing "qualifies" (L1); and the edges a
     mutation slipped past: the exact 18-month boundary, a learned link at
     a level 4B wouldn't use, a seed merged into a person's component, a
     merge whose source isn't marked merged; 4B's build read once (L4);
     only the link fields the tab shows (L6)
  and no Gemini call anywhere (keys unset, the client a trap).

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, every outside connection refused. Only made-up data.
"""
import json
import os
import re
import socket
import sys
import tempfile
import traceback
from datetime import datetime, timedelta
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
_tmp = Path(tempfile.mkdtemp(prefix="promotion-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
for _key in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY"):
    os.environ.pop(_key, None)
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"
# As production: the 4B switch off (its default). Section 7 turns it on.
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
from sqlalchemy import event  # noqa: E402

import app.api.main as main  # noqa: E402
from app.ai import profile  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.config import settings  # noqa: E402
from app.parts import learned_links as L  # noqa: E402
from app.parts import promotion as P  # noqa: E402
from app.parts.history import family_and_side, side_of  # noqa: E402
from app.reports import observations  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AppSetting,
    Component,
    ComponentAlias,
    LearnedLink,
    PartObservation,
    PastAnnexLine,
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

NOW = datetime(2026, 11, 30, 12, 0, 0)
DAY = timedelta(days=1)
# Made-up cars and identifiers: none may reach the answer.
MAKES = ("Alphamotors", "Betacars", "Gammaworks")
PLATE = "SZZ 4321 K"
VIN = "ZZTESTVIN00000042"
OWNER = "Ignatius Fernsby"
SIGNER = "Rosalind Testsignerson"
REF_BASE = 94000
RB = "Rear Bumper"
RETAINER, FIN, STRIP, BOLT, PUMP, BRACKET = (
    "c-0a1b2c3d4e5f6a01", "c-0a1b2c3d4e5f6a02", "c-0a1b2c3d4e5f6a03", "c-0a1b2c3d4e5f6a04", "c-0a1b2c3d4e5f6a05",
    "c-0a1b2c3d4e5f6a06")
TH = L.DEFAULTS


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
    L.wait_idle()
    db = SessionLocal()
    try:
        for model in (PartObservation, LearnedLink, PastAnnexLine, Component, ComponentAlias, QueueDecision):
            db.query(model).delete()
        db.query(Report).delete()
        db.query(AppSetting).filter(AppSetting.key.in_((L.BUILD_KEY, L.DIRTY_KEY, L.PRACTICE_KEY))).delete()
        db.commit()
    finally:
        db.close()


def component(key: str, name: str, *, kind: str = "part", parent: str | None = "rear-bumper", area: str | None = "rear",
              status: str = "approved", source: str = "person", removed: bool = False, side_rule: str = "none") -> None:
    db = SessionLocal()
    try:
        db.add(Component(key=key, name=name, wording_key=name.lower(), firm_wording=name.capitalize(), kind=kind,
                         side_rule=side_rule, area=area, zones={"plain": "rear_bumper"} if area else {"plain": None},
                         parent_key=parent, status=status, source=source, created_case_id="case-that-made-it",
                         created_by="acct-maker", removed_at=NOW if removed else None))
        db.commit()
    finally:
        db.close()


_AUTO = object()


def part(name: str, outcome: str = "kept", *, prompted: bool = False, other_name: str | None = None,
         component_key: str | None = None, area: str | None = None, found_by=(), hit: str | None = None,
         side=_AUTO) -> dict:
    """One observation row's part fields, as observations.observe makes them
    (the side: the part's own, or an Other's typed "lh" / "rh")."""
    how = {"kept": "ai_read", "removed": "ai_read", "added": "suggestion" if prompted else "hand_added",
           "dismissed": "link", "left": "link"}[outcome]
    if area is None and name != OTHER_PART:
        area = observations.area_of(name)
    if side is _AUTO:
        side = (side_of(other_name) if other_name else None) if name == OTHER_PART else family_and_side(name)[1]
    return {"part": name, "family": None if name == OTHER_PART else family_and_side(name)[0], "outcome": outcome,
            "hit": hit, "prompted": prompted, "how": how, "other_name": other_name, "component_key": component_key,
            "area": area, "side": side, "found_by": list(found_by), "fittings": []}


def comp(key: str, *, prompted: bool = False, name: str = "rear bumper side retainer", outcome: str = "added") -> dict:
    """A learned component added on the case (a named Other with its key)."""
    return part(OTHER_PART, outcome, prompted=prompted, other_name=name, component_key=key, area=None)


_REF = [REF_BASE]
CASE_IDS: list[str] = []
REFS: list[str] = []


def add_case(parts: list[dict], *, signer: str = "acct-a", make: str | None = MAKES[0], ai_drafted: bool = True,
             signed_at: datetime | None = None, vehicle_confirmed: bool = True, impact_confirmed: bool = True,
             our_ref: str | None = None, status: str = "Signed Off") -> str:
    """A signed-off case (a bare Report row, with a made-up plate, VIN and
    owner) and its observation rows."""
    _REF[0] += 1
    ref = our_ref or f"CL {_REF[0]}"
    signed_at = signed_at or (NOW - 10 * DAY)
    db = SessionLocal()
    try:
        rep = Report(channel="manual", reporter_chat_id="dashboard", status=status, owner_id=None,
                     data={"report_id": ref, "reporter_name": OWNER,
                           "vehicle_info": {"plate_number": PLATE, "vin": VIN, "make": make},
                           "sign_off": {"status": status, "signed_by_username": SIGNER}}, photo_paths=[])
        db.add(rep)
        db.flush()
        for p in parts:
            db.add(PartObservation(
                report_id=rep.id, signed_off_at=signed_at, signed_by=signer, make=make, model_key="modelone",
                body_type="SUV", year_band=None, vehicle_confirmed=vehicle_confirmed, impact_confirmed=impact_confirmed,
                impact_end="rear", impact_side="centre", ai_drafted=ai_drafted, kind="part",
                condition_words=[], action=None, source=None, link_rule=None, knowledge=None,
                version=observations.VERSION, **{"side": None, **p}))
        db.commit()
        CASE_IDS.append(rep.id)
        REFS.append(ref)
        return rep.id
    finally:
        db.close()


def report(**kw) -> dict:
    db = SessionLocal()
    try:
        return P.candidates(db, now=kw.pop("now", NOW), **kw)
    finally:
        db.close()


def report_known_visible(**kw) -> dict:
    """The report as if the library could record a new component as seen
    without strip-down (it can't yet: review-4d M1) -- simulated."""
    real = P._parent_label

    def visible(key, core):
        label, hidden = real(key, core)
        return label, (True if hidden else (False if label else None))

    P._parent_label = visible
    try:
        return report(**kw)
    finally:
        P._parent_label = real


def row_of(answer: dict, key: str) -> dict | None:
    return next((c for c in answer["components"] if c["key"] == key), None)


def codes(level: dict) -> dict:
    return {m["code"]: m["need"] for m in level.get("missing") or []}


def filler(n: int, **kw) -> None:
    """n confirmed signed-off cases with no learned component."""
    for i in range(n):
        add_case([part("Bonnet", "kept")], signer=f"acct-f{i % 3}", **kw)


def setup() -> None:
    init_db()
    W.admin_id = new_user(SIGNER, role="admin", may_sign_off=True)
    W.admin = signed_in(W.admin_id)
    W.staff_id = new_user("Staff Member", may_sign_off=True, sees_all_cases=True)
    W.plain_id = new_user("Pat Plainuser")
    W.staff, W.plain = signed_in(W.staff_id), signed_in(W.plain_id)
    check(W.admin.get("/auth/me").status_code == 200, "an admin, a staff member and a plain account are signed in")
    check(settings.learned_links_rebuild == "off", "as in production: LEARNED_LINKS_REBUILD off (its default)",
          settings.learned_links_rebuild)


# ============================================================ 1. maths
def maths() -> None:
    check([P.need(h, 5) for h in (0, 4, 4.5, 5, 5.5, 9)] == [5, 1, 1, 0, 0, 0],
          "cases needed for a bar of 5: 0 -> 5, 4 -> 1, 4.5 -> 1 (a whole case), 5 -> 0, over it -> 0")
    check([P.need(h, 10) for h in (9, 9.5, 10, 0.5)] == [1, 1, 0, 10], "a bar of 10: 9 and 9.5 need 1, 0.5 needs 10")
    check(P.more_cases_with_both(0, 0) == 5 and P.more_cases_with_both(5, 5) == 0,
          "nothing yet: 5 cases with both (5 with the trigger, Wilson of 5 of 5 = 57%); 5 of 5: none")
    agree, fewest = [], []
    for n2 in range(0, 25):
        for k2 in range(0, n2 + 1):
            n, k = n2 / 2, k2 / 2
            m = P.more_cases_with_both(k, n)
            reasons = set(L.why_not(L.PART, n, k, 2, L.wilson_lower(k, n), TH)) - {"signers"}
            if (m == 0) != (not reasons):
                agree.append((k, n, m, reasons))
            if m:
                passes_m = not set(L.why_not(L.PART, n + m, k + m, 2, L.wilson_lower(k + m, n + m), TH))
                fails_less = bool(L.why_not(L.PART, n + m - 1, k + m - 1, 2, L.wilson_lower(k + m - 1, n + m - 1), TH))
                if not (passes_m and fails_less):
                    fewest.append((k, n, m))
    check(not agree, "on a grid of weighted counts (0-12, halves): 0 more cases exactly when 4B's counts pass", agree[:5])
    check(not fewest, "'needs N more' is the fewest: N more with both passes, N - 1 doesn't", fewest[:5])
    check(P.more_cases_with_both(1, 400, cap=10) is None, "far past the look-ahead: None, never a hang")


# ============================================================ 2. P2
def link_row(n=5.0, k=5.0, signers=2, kind=L.PART) -> dict:
    low = L.wilson_lower(k, n)
    why = L.why_not(kind, n, k, signers, low, TH)
    return {"trigger_weight": n, "companion_weight": k, "signers": signers, "kind": kind, "wilson_low": low,
            "passes": not why, "why_not": why}


def p2_bars() -> None:
    ok = P.p2_link(link_row(), sign_offs=30)
    check(ok == {"status": "qualifies", "missing": []}, "5 with the trigger, 5 with both, 2 signers, 30 sign-offs: qualifies",
          ok)
    r = P.p2_link(link_row(), sign_offs=29)
    check(r["status"] == "not_yet" and codes(r) == {"sign_offs": 1}, "29 real sign-offs: needs 1 more overall", r)
    r = P.p2_link(link_row(n=4, k=4), sign_offs=30)
    check(r["status"] == "not_yet" and codes(r) == {"cases": 1}, "4 with the trigger (4 of 4): needs 1 more case", r)
    r = P.p2_link(link_row(n=5, k=2), sign_offs=30)
    m = P.more_cases_with_both(2, 5)
    check(r["status"] == "not_yet" and codes(r) == {"cases": m} and m >= 1,
          f"2 with both of 5: not yet, needs {m} more with both", r)
    r = P.p2_link(link_row(n=3, k=3), sign_offs=30)
    check(codes(r) == {"cases": 2}, "3 of 3: 2 more (5 with the trigger)", r)
    r = P.p2_link(link_row(signers=1), sign_offs=30)
    check(r["status"] == "not_yet" and codes(r) == {"signers": 1} and "1 more person" in r["missing"][0]["text"],
          "1 signer: needs 1 more person", r)
    # The Wilson bar: 7 with both of n -- find the n where it just passes.
    n_pass = max(n for n in range(7, 30) if L.wilson_lower(7, n) >= TH.min_wilson)
    under = P.p2_link(link_row(n=n_pass + 1, k=7), sign_offs=30)
    at = P.p2_link(link_row(n=n_pass, k=7), sign_offs=30)
    check(at["status"] == "qualifies" and under["status"] == "not_yet" and codes(under) == {"cases": 1},
          f"the Wilson bound: 7 of {n_pass} qualifies, 7 of {n_pass + 1} needs 1 more with both",
          (L.wilson_lower(7, n_pass), L.wilson_lower(7, n_pass + 1), under))
    r = P.p2_link(link_row(n=9, k=9, signers=4, kind=L.FITTING), sign_offs=99)
    check(r["status"] == "not_yet" and "fitting_unguarded" in codes(r), "a fitting link never qualifies", r)
    r = P.p2_link({**link_row(), "passes": False, "why_not": ["something_new"]}, sign_offs=30)
    check(r["status"] == "not_yet" and "rules" in codes(r) and "something_new" in r["missing"][0]["text"],
          "4B's 'no' wins, with its reason, even when the counts look enough", r)
    r = P.p2_link(link_row(n=4, k=4, signers=1), sign_offs=10)
    check([m["code"] for m in r["missing"]] == ["cases", "signers", "sign_offs"] and codes(r)["sign_offs"] == 20,
          "several things missing: each said once, with how many", r)


# ============================================================ 3. P3
def waits(level: dict) -> list:
    return [m["code"] for m in level.get("waiting") or []]


def p3_bars() -> None:
    r = P.p3_check(10, 3, kind="part", parent=RB, sign_offs=30)
    check(r["status"] == "waiting" and not r["missing"] and waits(r) == ["dismiss_rate"],
          "10 cases, 3 signers: the counts are met; 'waiting' on the dismiss rate (needs 5A's shadow)", r)
    r = P.p3_check(9.5, 3, kind="part", parent=RB, sign_offs=30)
    check(r["status"] == "not_yet" and codes(r) == {"cases": 1} and "next to Rear Bumper" in r["missing"][0]["text"],
          "9.5 weighted cases: needs 1 more next to its main part", r)
    r = P.p3_check(9, 2, kind="panel", parent=RB, sign_offs=30)
    check(codes(r) == {"cases": 1, "signers": 1}, "9 cases, 2 signers: 1 more case and 1 more person", r)
    r = P.p3_check(0, 0, kind="part", parent=RB, sign_offs=30)
    check(codes(r) == {"cases": 10, "signers": 3} and "needs 10 more signed-off cases" in r["missing"][0]["text"],
          "nothing yet: 10 cases and 3 people", r)
    r = P.p3_check(12, 4, kind="part", parent=None, sign_offs=30)
    check(r["status"] == "not_yet" and codes(r) == {"no_parent": None}, "no main part set: says an admin sets one", r)
    r = P.p3_check(50, 9, kind="fitting", parent=RB, sign_offs=30)
    check(r["status"] == "not_counted" and waits(r) == ["fitting_unguarded"],
          "a fitting: not counted (checklist picks aren't recorded apart)", r)
    # review-4d L1: the ~30 real sign-offs come first.
    r = P.p3_check(10, 3, kind="part", parent=RB, sign_offs=29)
    check(r["status"] == "waiting" and waits(r) == ["sign_offs", "dismiss_rate"] and r["waiting"][0]["need"] == 1
          and "about 30" in r["waiting"][0]["text"],
          "29 real sign-offs: 'waiting' on 1 more sign-off too", r)


# ============================================================ 4. P4
def p4(weight, signers, makes, *, kind="part", parent=RB, hidden=False, area="rear", sign_offs=30, sided=True) -> dict:
    return P.p4_check(weight, signers, makes, kind=kind, parent=parent, hidden=hidden, area=area, sign_offs=sign_offs,
                      sided=sided)


def p4_bars() -> None:
    r = p4(15, 3, 2)
    check(r == {"status": "qualifies", "missing": [], "waiting": []},
          "known visible, 15 cases, 3 signers, 2 makes, 30 sign-offs: qualifies", r)
    r = p4(14.5, 3, 2, kind="panel")
    check(codes(r) == {"cases": 1} and "the AI read a photo of its area" in r["missing"][0]["text"],
          "14.5 weighted cases: 1 more where the AI read its area", r)
    r = p4(15, 2, 1)
    check(codes(r) == {"signers": 1, "makes": 1}, "2 signers, 1 make: 1 more person, 1 more make", r)
    for kind in ("fitting", "mechanical", "electrical", "interior"):
        r = p4(99, 9, 9, kind=kind)
        check(r["status"] == "never", f"a {kind}: never into the AI's lists, however much evidence", r)
    r = p4(99, 9, 9, hidden=True)
    check(r["status"] == "never" and codes(r) == {"hidden": None}, "a hidden part: never", r)
    r = p4(99, 9, 9, area=None)
    check(r["status"] == "not_yet" and codes(r) == {"area": None}, "area unknown: can't count, says how to fix", r)
    # review-4d L5: no area -- the area is the one thing missing, not people or makes.
    r = p4(0, 0, 0, hidden=None, area=None)
    check(r["status"] == "not_yet" and codes(r) == {"area": None} and "people" not in str(r),
          "no area and nothing counted: only the area is missing (no 'needs 3 more people / 2 more makes')", r)
    # review-4d M1: whether it is hidden isn't known.
    r = p4(99, 9, 9, parent=None, hidden=None)
    check(r["status"] == "not_yet" and codes(r) == {"no_parent": None} and "main part isn't set" in str(r),
          "no main part: 'not yet: main part not set', however much evidence", r)
    r = p4(15, 3, 2, hidden=None)
    check(r["status"] == "waiting" and not r["missing"] and waits(r) == ["visible"]
          and "can't be recorded yet" in r["waiting"][0]["text"] and "check it by eye" in r["waiting"][0]["text"],
          "a visible main part, the counts met: 'waiting' -- its visibility can't be recorded yet (a later step), "
          "checked by eye; never 'qualifies'", r)
    # Re-review R-L2: on the side of the car, a part with no LH / RH says how to fix it.
    r = p4(15, 3, 2, area="side", sided=False)
    check(r["status"] == "not_yet" and codes(r) == {"side": None} and '"LH and RH"' in r["missing"][0]["text"],
          "a side part with no LH / RH, the counts met: not yet, its Sides to set (Edit)", r)
    r = p4(0, 0, 0, area="wheel", sided=False)
    check(list(codes(r)) == ["side", "cases", "signers", "makes"], "a wheel part too, the side first", r)
    r = p4(15, 3, 2, area="side", sided=True)
    check(r["status"] == "qualifies", "with LH and RH: no side line", r)
    r = p4(15, 3, 2, area="rear", sided=False)
    check(r["status"] == "qualifies", "at an end no side is needed", r)
    r = p4(10, 3, 2, hidden=None)
    check(r["status"] == "not_yet" and codes(r) == {"cases": 5} and waits(r) == ["visible"],
          "and short of cases: not yet, still waiting on the visibility", r)
    # review-4d L1: under ~30 real sign-offs, at most "waiting".
    r = p4(15, 3, 2, sign_offs=29)
    check(r["status"] == "waiting" and waits(r) == ["sign_offs"] and r["waiting"][0]["need"] == 1,
          "known visible, the counts met, 29 sign-offs: 'waiting', never 'qualifies'", r)
    r = p4(15, 3, 2, hidden=None, sign_offs=0)
    check(r["status"] == "waiting" and waits(r) == ["sign_offs", "visible"], "both waits said", r)

    # At most about 5 a release, "qualifies" only (review-4d M1, L1).
    def cand(n, status, weight):
        return {"key": f"k{n}", "name": f"Part {n}",
                "P4": {"status": status, "weight": weight, "signers": 3, "makes": 2, "first_release": False}}
    rows = [cand(n, "qualifies", 15 + n % 3) for n in range(7)] + [cand(7, "waiting", 99), cand(8, "not_yet", 99)]
    ready = P.mark_first_release(rows, 5)
    marked = [c["key"] for c in rows if c["P4"]["first_release"]]
    check(len(ready) == 7 and len(marked) == 5 and set(marked) == {"k2", "k5", "k1", "k4", "k0"}
          and not rows[7]["P4"]["first_release"] and not rows[8]["P4"]["first_release"],
          "7 qualify: the 5 with the most evidence marked (ties by name); 'waiting' or 'not yet' never", marked)
    check([c["key"] for c in ready][:2] == ["k2", "k5"], "in order of evidence", [c["key"] for c in ready])

    # review-4d M2: on the car's side the read must be of the same side.
    def row(area, side, outcome="kept", found_by=(), family=None):
        return SimpleNamespace(ai_drafted=True, area=area, side=side, outcome=outcome, found_by=list(found_by),
                               family=family)
    read = P.areas_read([row("side", "Right", found_by=["zone:right"])])
    check(read == {("side", "right"), ("wheel", "right")},
          "a right door found, a right zone read: the right side read (and its wheels)", read)
    # Check 5c6a835 C-L1: a wheel or tyre names the end as its area; found on a side, it reads that wheel.
    wheels = P.areas_read([row("front", "Left", family="Front Wheel"), row("rear", "Right", family="Rear Tyre")])
    check(wheels == {("front", "left"), ("rear", "right"), ("wheel", "left"), ("wheel", "right")},
          "C-L1: a left front wheel and a right rear tyre found: both wheels read", wheels)
    wheels = P.areas_read([row("front", "Left", family="Front Wheel Arch Liner"),
                           row("front", None, found_by=["zone:front"], family="Front Wheel")])
    check(not any(a == "wheel" for a, _ in wheels),
          "C-L1: an arch liner, a wheel of unknown side, a front zone read: no wheel read (stricter)", wheels)
    check(not P.area_was_read(read, "side", {"left"}), "a right-side read: no chance at a left-side part")
    check(P.area_was_read(read, "side", {"right"}), "the same side: counts")
    check(not P.area_was_read(read, "side", {None}), "a part added with no side, one side read: not counted")
    both = P.areas_read([row("side", "Left"), row("side", "Right")])
    check(P.area_was_read(both, "side", {None}) and P.area_was_read({("wheel", "left"), ("wheel", "right")}, "wheel",
                                                                    {None}),
          "re-review R-L2: a part added with no side, both sides read: counted", both)
    check(not P.area_was_read({("side", None)}, "side", {"left"}), "a side find whose side isn't known: not counted")
    check(P.area_was_read(P.areas_read([row("rear", None, "dismissed", ["zone:left"])]), "side", {"left"}),
          "a left zone read: counts for a left-side part")
    check(not P.area_was_read({("wheel", "right")}, "wheel", {"left"})
          and P.area_was_read({("wheel", "left")}, "wheel", {"left"}), "the wheels too: the same side only")
    check(P.area_was_read({("rear", "left")}, "rear", {None}) and P.area_was_read({("rear", None)}, "rear", {"right"}),
          "at an end the side doesn't matter (an end read shows both corners)")
    no_draft = SimpleNamespace(ai_drafted=False, area="rear", side=None, outcome="kept", found_by=[])
    check(P.areas_read([row("rear", None), no_draft]) == set(), "no AI draft on the case: nothing read")


# ============================================================ 5. empty
def empty() -> None:
    wipe()
    a = report()
    check(a["state"] == "not_enough_cases" and a["components"] == [] and a["links"] == []
          and a["sign_offs"] == {"signed_off": 0, "counted": 0, "left_out": {"not_confirmed": 0, "practice": 0},
                                 "needed": 30},
          "no data: 'not_enough_cases' (0 of 30), empty lists, no error", a)
    check(a["learned_links"]["state"] == "off" and a["learned_links"]["switch"] == "off",
          "the 4B switch off (production): learned links 'off'", a["learned_links"])
    check(a["read_only"] is True and a["thresholds"]["P2"]["proposed"] is False
          and a["thresholds"]["P3"]["proposed"] is True and a["thresholds"]["P4"]["proposed"] is True
          and a["thresholds"]["P2"]["min_trigger_cases"] == 5 and a["thresholds"]["P3"]["min_cases"] == 10
          and a["thresholds"]["P4"]["min_cases"] == 15 and a["thresholds"]["P4"]["per_release"] == 5,
          "the bars: P2 agreed (4B's), P3 and P4 marked proposed", a["thresholds"])
    settings.learned_links_rebuild = "on"
    try:
        a = report()
    finally:
        settings.learned_links_rebuild = "off"
    check(a["learned_links"]["state"] == "not_built", "switch on, nothing built: 'not_built'", a["learned_links"])
    component(RETAINER, "Rear Bumper Retainer Plate")
    a = report()
    check(a["components"] == [] and a["approved_unused"] == 1, "an approved part nobody used yet: counted, not listed", a)


# ============================================================ 6. counting
def counting() -> None:
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")                       # part, under Rear Bumper, rear
    component(FIN, "Rear Diffuser Fin", parent=None, area="rear")           # no main part
    component(STRIP, "Rear Bumper Edge Strip", status="pending")            # P0: not a candidate
    component(BOLT, "Rear Bumper Side Bolt", kind="fitting")                # a fitting
    component(PUMP, "Washer Pump Mount", source="seed")                     # a seed: never evidence
    component(BRACKET, "Rear Beam Bracket Cover", parent="rear-bumper-beam")  # its main part hidden
    rb_seen = part(RB, "kept", area="rear")
    # 10 cases: the retainer added unprompted next to Rear Bumper, the AI found the bumper (rear read).
    for i in range(10):
        add_case([rb_seen, comp(RETAINER), comp(FIN, name="rear diffuser fin"), comp(STRIP, name="edge strip"),
                  comp(PUMP, name="washer pump mount"), comp(BRACKET, name="beam bracket cover")],
                 signer=f"acct-{i % 3}", make=MAKES[i % 2])
    a = report()
    r = row_of(a, RETAINER)
    check(r and r["added"] == {"cases": 10, "weight": 10.0, "signers": 3} and r["now"] == "P1",
          "10 confirmed cases with it added unprompted", r and r["added"])
    check(r["P3"]["status"] == "waiting" and r["P3"]["cases"] == 10 and r["P3"]["signers"] == 3,
          "P3: 10 next to Rear Bumper, 3 signers: counts met, waiting on the dismiss rate", r["P3"])
    check(r["P4"]["status"] == "not_yet" and codes(r["P4"]) == {"cases": 5} and r["P4"]["makes"] == 2,
          "P4: 10 where the AI read the rear: needs 5 more", r["P4"])
    check(r["P2"]["status"] == "not_counted" and "LEARNED_LINKS_REBUILD is off" in r["P2"]["missing"][0]["text"],
          "P2 with the switch off: 'learned-link counts aren't built yet', not a failure", r["P2"])
    check(waits(r["P4"]) == ["sign_offs", "visible"], "P4 also waits on the sign-offs and on its visibility",
          r["P4"])
    f = row_of(a, FIN)
    check(f and codes(f["P3"]) == {"no_parent": None} and f["P3"]["cases"] == 0 and f["P4"]["cases"] == 10
          and f["P4"]["status"] == "not_yet" and codes(f["P4"]) == {"no_parent": None},
          "no main part: P3 can't count; P4 counts its area's cases but is 'not yet: main part not set'", f)
    check(row_of(a, STRIP) is None and row_of(a, PUMP) is None, "a pending component and a seed are not candidates")
    b = row_of(a, BRACKET)
    check(b and b["P4"]["status"] == "never" and codes(b["P4"]) == {"hidden": None}, "its main part hidden: P4 never", b)
    check(a["state"] == "not_enough_cases" and a["sign_offs"]["counted"] == 10,
          "10 real sign-offs: still 'not enough signed-off cases yet' (about 30)", a["sign_offs"])

    # The AI's chance: no AI draft, the AI only at the front, a zone read of the rear.
    add_case([part("Bonnet", "kept"), comp(RETAINER)], signer="acct-0", ai_drafted=False)
    add_case([part("Bonnet", "kept"), comp(RETAINER)], signer="acct-1")
    add_case([part("Bonnet", "kept", found_by=["overall"]), part("Tail Lamp", "dismissed", found_by=["zone:rear"]),
              comp(RETAINER)], signer="acct-2")
    r = row_of(report(), RETAINER)
    check(r["added"]["cases"] == 13 and r["P4"]["cases"] == 11 and r["P3"]["cases"] == 10,
          "no AI draft, or the AI read only the front: not P4 evidence; a rear zone read is; none next to the bumper",
          (r["added"], r["P3"], r["P4"]))

    # The echo guard, a practice case, an unconfirmed case, a reopened case, decay.
    add_case([rb_seen, comp(RETAINER, prompted=True)], signer="acct-0")
    add_case([rb_seen, comp(RETAINER)], signer="acct-0", vehicle_confirmed=False)
    add_case([rb_seen, comp(RETAINER)], signer="acct-0", status="Draft")
    db = SessionLocal()
    try:
        db.add(PastAnnexLine(make=MAKES[0], model="Modelone", line_no=1, section="list", item="Rear bumper",
                             item_key="rear bumper", qty=1.0, workshop_est=100.0, adjusted_cost=80.0, origin="import",
                             confirmed=True, case_ref="CL 94999", source_file="CL94999.xls"))
        db.commit()
    finally:
        db.close()
    add_case([rb_seen, comp(RETAINER)], signer="acct-0", our_ref="CL/94999")
    r = row_of(report(), RETAINER)
    check(r["added"]["cases"] == 13, "added from a suggestion, unconfirmed, not signed off or a practice case: "
                                     "none counts", r["added"])
    a = report()
    check(a["sign_offs"]["left_out"] == {"not_confirmed": 1, "practice": 1},
          "the sign-offs left out are counted apart", a["sign_offs"])
    add_case([rb_seen, comp(RETAINER)], signer="acct-0", signed_at=NOW - timedelta(days=19 * 31))
    r = row_of(report(), RETAINER)
    check(r["added"]["cases"] == 14 and r["added"]["weight"] == 13.5 and r["P4"]["weight"] == 11.5,
          "a case older than 18 months counts half", r["added"])

    # A pending part merged into the retainer counts for it; a rolled-back merge doesn't.
    merged = "c-0a1b2c3d4e5f6a07"
    component(merged, "Rr Bumper Retaining Plate", status="merged")
    db = SessionLocal()
    try:
        db.add(ComponentAlias(text="Rr Bumper Retaining Plate", wording_key="rr bumper retaining plate",
                              target_key=RETAINER, kind="merged", source_key=merged, active=True))
        db.commit()
    finally:
        db.close()
    for i in range(3):
        add_case([rb_seen, comp(merged, name="rr bumper retaining plate")], signer="acct-9", make=MAKES[2])
    r = row_of(report(), RETAINER)
    check(r["P4"]["cases"] == 15 and r["P4"]["weight"] == 14.5 and r["P4"]["signers"] == 4 and r["P4"]["makes"] == 3
          and r["merged_in"] == 1 and row_of(report(), merged) is None,
          "a merged part's cases count for the part it was merged into (12 + 3)", r["P4"])
    db = SessionLocal()
    try:
        db.query(ComponentAlias).update({"active": False})
        db.commit()
    finally:
        db.close()
    r = row_of(report(), RETAINER)
    check(r["P4"]["cases"] == 12 and r["merged_in"] == 0, "a merge rolled back (its other name off): no longer", r["P4"])

    # A removed or rejected component: never listed.
    db = SessionLocal()
    try:
        db.query(Component).filter(Component.key == FIN).update({"removed_at": NOW, "status": "retired"})
        db.commit()
    finally:
        db.close()
    a = report()
    check(row_of(a, FIN) is None, "a component removed for privacy is left out")

    # The P4 counts met under a visible main part: nobody knows whether the
    # part itself is visible, so no first release (review-4d M1).
    wipe()
    keys = [f"c-0a1b2c3d4e5f6b{n:02d}" for n in range(7)]
    for n, key in enumerate(keys):
        component(key, f"Rear Test Part {chr(65 + n)}")
    for i in range(16):
        add_case([rb_seen] + [comp(k, name=f"rear test part {chr(97 + n)}") for n, k in enumerate(keys)
                              if i < 15 or n < 2], signer=f"acct-{i % 3}", make=MAKES[i % 2])
    filler(14)
    a = report()
    check(all(c["P4"]["status"] == "waiting" and waits(c["P4"]) == ["visible"] and not c["P4"]["first_release"]
              for c in a["components"]) and len(a["components"]) == 7,
          "7 meet the P4 counts under Rear Bumper: all 'waiting' (visibility can't be recorded yet), none marked",
          [(c["P4"]["status"], waits(c["P4"])) for c in a["components"]])
    check(a["summary"]["P4"] == {"qualify": 0, "waiting": 7, "first_release": 0} and a["summary"]["P3"]["waiting"] == 7
          and a["state"] == "none_qualify" and a["sign_offs"]["counted"] == 30,
          "30 real sign-offs, nothing qualifies: 'none_qualify', never 'ready'", (a["summary"], a["state"]))
    # Were the library to record them as visible (simulated): at most 5 marked.
    a = report_known_visible()
    ready = [c for c in a["components"] if c["P4"]["status"] == "qualifies"]
    first = [c["key"] for c in a["components"] if c["P4"]["first_release"]]
    check(len(ready) == 7 and len(first) == 5 and set(keys[:2]) <= set(first),
          "known visible: 7 qualify for P4, 5 marked for the first release, the most evidence first",
          (len(ready), first))
    check(a["summary"]["P4"] == {"qualify": 7, "waiting": 0, "first_release": 5} and a["state"] == "ready",
          "30 real sign-offs and P4 candidates: 'ready'", (a["summary"], a["state"]))
    check(a["components"][0]["P4"]["status"] == "qualifies", "the candidates come first")


# ============================================================ 7. P2 from 4B
def p2_from_4b() -> None:
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    component(BOLT, "Rear Bumper Side Bolt", kind="fitting")
    for i in range(6):
        add_case([part(RB, "kept", hit="heavy"), comp(RETAINER)], signer=f"acct-{i % 2}")
    settings.learned_links_rebuild = "on"
    try:
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
        finally:
            db.close()
        a = report()
        r = row_of(a, RETAINER)
        link = r["P2"]["link"]
        check(a["learned_links"]["state"] == "built" and link and link["trigger"] == RB and link["passes"],
              "4B built: its best link as the companion, Rear Bumper -> it, passing", r["P2"])
        check(r["P2"]["status"] == "not_yet" and codes(r["P2"]) == {"sign_offs": 24},
              "passes 4B's rules, but 6 real sign-offs: needs 24 more overall", r["P2"])
        check(a["links"] and a["links"][0]["status"] == "not_yet"
              and a["links"][0]["companion"] == f"{OTHER_PART}: Rear Bumper Retainer Plate",
              "the links list: 4B's labels, each with its P2 status", a["links"][:1])
        check(row_of(a, BOLT) is None, "a fitting not added as a part: not listed")
        filler(24)
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
        finally:
            db.close()
        a = report()
        r = row_of(a, RETAINER)
        check(r["P2"]["status"] == "qualifies" and r["P2"]["missing"] == [] and a["summary"]["P2"]["components"] == 1
              and a["summary"]["P2"]["links"] >= 1 and a["state"] == "ready",
              "30 real sign-offs: it qualifies for P2, and so does its link", (r["P2"], a["summary"]))
        check(all(set(x) >= {"status", "missing", "trigger", "companion", "wilson_low", "passes"} for x in a["links"]),
              "every listed link has its status and what is missing")
        shown = {"level", "context", "trigger", "hit", "companion", "kind", "trigger_weight", "companion_weight",
                 "signers", "wilson_low", "passes", "status", "missing"}
        extra = [sorted(set(x) - shown) for x in a["links"] if set(x) - shown]
        extra += [sorted(set(c["P2"]["link"]) - shown) for c in a["components"]
                  if c["P2"]["link"] and set(c["P2"]["link"]) - shown]
        check(not extra, "review-4d L6: only the link fields the tab shows (no last seen, prompted / dismissed "
                         "counts, rate or 4B's reasons)", extra)
    finally:
        settings.learned_links_rebuild = "off"
    a = report()
    r = row_of(a, RETAINER)
    check(a["learned_links"]["state"] == "off" and a["links"] == [] and r["P2"]["status"] == "not_counted",
          "switch off again: the table's leftovers are not used, 'not built yet'", (a["learned_links"], r["P2"]))
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    add_case([part(RB, "kept"), comp(RETAINER)])
    settings.learned_links_rebuild = "on"
    try:
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
        finally:
            db.close()
        r = row_of(report(), RETAINER)
    finally:
        settings.learned_links_rebuild = "off"
    check(r["P2"]["status"] == "not_yet" and "no_link" in codes(r["P2"]),
          "built, but no link near the bar: says it needs more cases", r["P2"])


# ============================================================ 8. API
def admin_api() -> None:
    wipe()
    r = W.admin.get("/admin/promotion-candidates")
    body = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and body.get("state") == "not_enough_cases" and body.get("read_only") is True,
          "an admin: 200, 'not_enough_cases' on an empty database", brief(r))
    for client, who in ((W.staff, "staff (sees all cases, may sign off)"), (W.plain, "a plain account")):
        r = client.get("/admin/promotion-candidates")
        check(r.status_code == 403, f"403 for {who}", brief(r))
    r = TestClient(app, base_url=BASE).get("/admin/promotion-candidates")
    check(r.status_code == 401, "401 signed out", brief(r))


# ============================================================ 9. privacy
def privacy() -> None:
    wipe()
    CASE_IDS.clear()
    REFS.clear()
    component(RETAINER, "Rear Bumper Retainer Plate")
    component(FIN, "Tan Ah Kow Special Fin", removed=True, status="retired")
    for i in range(12):
        add_case([part(RB, "kept", hit="heavy"), comp(RETAINER), comp(FIN, name="tan ah kow special fin"),
                  part(OTHER_PART, "added", other_name="rear air vent")], signer=f"acct-secret{i % 3}")
    filler(20)
    settings.learned_links_rebuild = "on"
    try:
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
        finally:
            db.close()
        text = W.admin.get("/admin/promotion-candidates").text
    finally:
        settings.learned_links_rebuild = "off"
    body = json.loads(text)
    check(row_of(body, RETAINER) and body["links"], "(a full answer: components and links)")
    leaks = [s for s in [PLATE, VIN, OWNER, SIGNER, "acct-secret", "case-that-made-it", "acct-maker", "Tan Ah Kow",
                         "tan ah kow", "created_case_id", "report_id", "signed_by"] + CASE_IDS + REFS
             if s.lower() in text.lower()]
    check(not leaks, "no plate, VIN, name, account id, case id, Our Ref or removed name anywhere", leaks)
    check(not re.search(r"\b\d{5,}\b", text.replace(body["learned_links"]["fingerprint"] or "-", "")),
          "no long numbers (references) in the answer")
    labels = {x["companion"] for x in body["links"]} | {x["trigger"] for x in body["links"]}
    check(f"{OTHER_PART}: [removed]" in labels and not any(x.startswith(("other:", "component:")) for x in labels),
          "a removed component's name shows as '[removed]' (4B's labels), never a raw key", sorted(labels))


# ============================================================ 10. read only
def read_only() -> None:
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    for i in range(6):
        add_case([part(RB, "kept"), comp(RETAINER)], signer=f"acct-{i % 2}")
    settings.learned_links_rebuild = "on"
    try:
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
        finally:
            db.close()
        writes: list[str] = []

        def spy(conn, cursor, statement, params, context, executemany):
            if re.match(r"\s*(INSERT|UPDATE|DELETE|REPLACE|CREATE|DROP|ALTER)\b", statement, re.I):
                writes.append(statement.split()[0] + " " + " ".join(statement.split()[1:3]))

        event.listen(engine, "before_cursor_execute", spy)
        try:
            report()
            sessions_before = len(writes)
            r = W.admin.get("/admin/promotion-candidates")
        finally:
            event.remove(engine, "before_cursor_execute", spy)
    finally:
        settings.learned_links_rebuild = "off"
    check(sessions_before == 0, "the report itself: not one INSERT / UPDATE / DELETE", writes)
    # The request's own sign-in may touch its session row; the report adds nothing.
    others = [w for w in writes if "auth_sessions" not in w and "audit" not in w]
    check(r.status_code == 200 and not others, "through the API: no write but the sign-in's own", writes)
    src = (ROOT / "app" / "parts" / "promotion.py").read_text(encoding="utf-8")
    imports = set(re.findall(r"^\s*(?:from|import) (app\.[\w.]+)", src, re.M))
    import_lines = "\n".join(re.findall(r"^\s*(?:from|import) .*$", src, re.M))
    check(imports <= {"app.config", "app.parts", "app.parts.history", "app.reports.models"}
          and not re.search(r"\bai\b|gemini|genai|suggestion|intake|second_look|prefill|annex", import_lines, re.I),
          "the module imports no AI, suggestion, intake or Annex A code", sorted(imports))
    check(not re.search(r"\bdb\.(add|add_all|delete|commit|merge|execute|flush|bulk_\w+)\(|\.delete\(|\binsert\(|"
                        r"\bupdate\(|\.update\(\{", src),
          "and calls no add, delete, update, commit or execute")
    check(profile.profile_id() == "4d84295c6eb2", "the detection profile is unchanged", profile.profile_id())


# ============================================================ 11. review-4d
def review_fixes() -> None:
    rb_seen = part(RB, "kept", area="rear")
    clip = "c-0a1b2c3d4e5f6c01"

    # M1, the reviewer's probe: no main part, the P4 counts met, 30 sign-offs.
    wipe()
    component(clip, "Rear Under Cover Clip", parent=None, area="rear")
    component(RETAINER, "Rear Bumper Retainer Plate")                     # under Rear Bumper (visible)
    for i in range(15):
        add_case([rb_seen, comp(clip, name="rear under cover clip"), comp(RETAINER)], signer=f"acct-{i % 3}",
                 make=MAKES[i % 2])
    filler(15)
    a = report()
    c, r = row_of(a, clip), row_of(a, RETAINER)
    check(c and c["P4"]["cases"] == 15 and c["P4"]["status"] == "not_yet" and codes(c["P4"]) == {"no_parent": None}
          and not c["P4"]["first_release"],
          "M1: no main part, 15 cases, 3 signers, 2 makes: P4 'not yet: main part not set'", c and c["P4"])
    check(r and r["P4"]["cases"] == 15 and r["P4"]["status"] == "waiting" and waits(r["P4"]) == ["visible"]
          and not r["P4"]["first_release"],
          "M1: a clip under a visible bumper, the counts met: P4 'waiting' (visibility can't be recorded yet)",
          r and r["P4"])
    check(a["summary"]["P4"] == {"qualify": 0, "waiting": 1, "first_release": 0} and a["state"] != "ready",
          "M1: nothing 'qualifies', no first release", (a["summary"], a["state"]))

    # L1: under ~30 real sign-offs, even a part known to be visible only waits.
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    for i in range(15):
        add_case([rb_seen, comp(RETAINER)], signer=f"acct-{i % 3}", make=MAKES[i % 2])
    a = report_known_visible()
    r = row_of(a, RETAINER)
    check(a["state"] == "not_enough_cases" and a["sign_offs"]["counted"] == 15
          and r["P4"]["status"] == "waiting" and waits(r["P4"]) == ["sign_offs"] and r["P4"]["waiting"][0]["need"] == 15
          and not r["P4"]["first_release"],
          "L1: 15 sign-offs, P4 counts met (visible): 'waiting' on 15 more sign-offs, not 'qualifies'", r["P4"])
    check(r["P3"]["status"] == "waiting" and waits(r["P3"]) == ["sign_offs", "dismiss_rate"],
          "L1: P3 waits on the sign-offs too", r["P3"])
    check(not any(c[level]["status"] == "qualifies" for c in a["components"] for level in ("P3", "P4"))
          and a["summary"]["P4"]["qualify"] == 0 and a["summary"]["P4"]["first_release"] == 0,
          "L1: the header says 'not enough signed-off cases yet' and nothing below says 'qualifies'", a["summary"])

    # L5: no area known -- that is what is missing, not 3 more people / 2 more makes.
    wipe()
    no_area = "c-0a1b2c3d4e5f6c05"
    component(no_area, "Rear Bumper Inner Plate", area=None)
    add_case([rb_seen, comp(no_area, name="rear bumper inner plate")])
    r = row_of(report(), no_area)
    check(r and r["P4"]["status"] == "not_yet" and codes(r["P4"]) == {"area": None},
          "L5: a part with no area, 1 case, 1 signer, 1 make: P4 shows only its area as missing", r and r["P4"])

    # M2, the reviewer's probe: the AI read the right side; people added a left-side part.
    wipe()
    moulding = "c-0a1b2c3d4e5f6c02"
    component(moulding, "Door Lower Moulding", parent="front-door", area="side", side_rule="sided")
    right = part("Right Front Door", "kept", found_by=["zone:right"])
    lh = comp(moulding, name="door lower moulding lh")
    check(right["side"] == "Right" and right["area"] == "side" and lh["side"] == "Left",
          "(the rows as observe makes them: the door on the right, the typed 'lh' on the left)", (right, lh))
    for i in range(15):
        add_case([right, lh], signer=f"acct-{i % 3}", make=MAKES[i % 2])
    filler(15)
    r = row_of(report(), moulding)
    check(r and r["added"]["cases"] == 15 and r["P4"]["cases"] == 0,
          "M2: a right-side read is no chance at a left-side part: 0 P4 cases of 15", r and r["P4"])
    for i in range(3):
        add_case([part("Left Front Door", "kept"), lh], signer=f"acct-{i}")
    for i in range(2):
        add_case([part("Left Rear Door", "dismissed", found_by=["zone:left"]), lh], signer=f"acct-{i}")
    r = row_of(report(), moulding)
    check(r["P4"]["cases"] == 5, "M2: a left door found (3) or a left zone read (2): counted", r["P4"])
    add_case([part("Left Front Door", "kept"), comp(moulding, name="door lower moulding")], signer="acct-0")
    r = row_of(report(), moulding)
    check(r["added"]["cases"] == 21 and r["P4"]["cases"] == 5,
          "M2: added with no side said, only the left read: not counted", (r["added"], r["P4"]))
    for i in range(2):
        add_case([part("Left Front Door", "kept"), right, comp(moulding, name="door lower moulding")],
                 signer="acct-0")
    r = row_of(report(), moulding)
    check(r["added"]["cases"] == 23 and r["P4"]["cases"] == 7 and "side" not in codes(r["P4"]),
          "R-L2: added with no side said, both sides read: counted (LH and RH set: no side line)",
          (r["added"], r["P4"]))

    # Check 5c6a835 C-L1: a wheels-area part. Wheel and tyre finds name the end
    # as their area, so only a wheel / tyre found on its side or that side's
    # zone read is a chance at it.
    wipe()
    cap = "c-0a1b2c3d4e5f6c07"
    component(cap, "Wheel Centre Cap", parent="front-wheel", area="wheels", side_rule="sided")
    lh_cap = comp(cap, name="wheel centre cap lh")
    check(lh_cap["side"] == "Left" and part("Left Front Wheel")["area"] == "front",
          "(as observe makes them: the cap on the left, a wheel's area is its end)")
    for i in range(3):
        add_case([part("Left Front Wheel", "kept"), lh_cap], signer=f"acct-{i}", make=MAKES[i % 2])
    for i in range(2):
        add_case([part("Left Front Door", "dismissed", found_by=["zone:left"]), lh_cap], signer=f"acct-{i}")
    add_case([part("Right Front Wheel", "kept"), lh_cap])                              # the other side
    add_case([part("Bonnet", "kept", found_by=["zone:front"]), lh_cap])               # an end read
    add_case([part("Left Front Wheel Arch Liner", "kept"), lh_cap])                   # its arch, not the wheel
    add_case([part("Left Front Wheel", "kept"), part("Right Rear Tyre", "kept"),
              comp(cap, name="wheel centre cap")])                                    # no side, both wheels read
    add_case([part("Left Front Wheel", "kept"), comp(cap, name="wheel centre cap")])  # no side, one wheel read
    r = row_of(report(), cap)
    check(r and r["added"]["cases"] == 10 and r["P4"]["cases"] == 6 and codes(r["P4"]) == {"cases": 9},
          "C-L1: a wheel part counts a same-side wheel / tyre find (3) or zone read (2), both wheels for no side "
          "(1); not the other side, an end read, its arch or one wheel for no side", r and (r["added"], r["P4"]))

    # Re-review R-L2, the reviewer's probe: a door moulding with no LH / RH
    # (capture writes its name with no side), 15 cases where the AI read both sides.
    wipe()
    unsided = "c-0a1b2c3d4e5f6c06"
    component(unsided, "Door Lower Moulding", parent="front-door", area="side")       # Sides "no side"
    for i in range(15):
        add_case([part("Left Front Door", "kept", found_by=["zone:left"]),
                  part("Right Front Door", "kept", found_by=["zone:right"]),
                  comp(unsided, name="door lower moulding")], signer=f"acct-{i % 3}", make=MAKES[i % 2])
    filler(15)
    r = row_of(report(), unsided)
    check(r and r["P4"]["cases"] == 15 and r["P4"]["status"] == "not_yet" and codes(r["P4"]) == {"side": None}
          and '"LH and RH"' in r["P4"]["missing"][0]["text"],
          "R-L2: no LH / RH, both sides read in 15 cases: 15 counted; what is missing is its Sides, not 15 more cases",
          r and r["P4"])
    db = SessionLocal()
    try:
        db.query(Component).filter(Component.key == unsided).update({"side_rule": "sided"})
        db.commit()
    finally:
        db.close()
    r = row_of(report(), unsided)
    check(r["P4"]["cases"] == 15 and r["P4"]["status"] == "waiting" and not r["P4"]["missing"],
          "R-L2: once an admin sets LH and RH: the counts met, 'waiting'", r["P4"])

    # The 18-month boundary: exactly 18 months is full weight, a second more is half.
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    cutoff = L.months_before(NOW, TH.decay_after_months)
    add_case([rb_seen, comp(RETAINER)], signed_at=cutoff)
    r = row_of(report(), RETAINER)
    check(r["added"]["weight"] == 1.0 and r["P4"]["weight"] == 1.0, "signed off exactly 18 months ago: full weight",
          r["added"])
    add_case([rb_seen, comp(RETAINER)], signed_at=cutoff - timedelta(seconds=1))
    r = row_of(report(), RETAINER)
    check(r["added"] == {"cases": 2, "weight": 1.5, "signers": 1}, "a second earlier: half", r["added"])

    # A seed merged into a person's component: its cases never count; nor a
    # merge whose source isn't marked merged.
    wipe()
    seed, pending = "c-0a1b2c3d4e5f6c03", "c-0a1b2c3d4e5f6c04"
    component(RETAINER, "Rear Bumper Retainer Plate")
    component(seed, "Rr Bumper Retainer", source="seed", status="merged")
    component(pending, "Rr Bmpr Retainer", status="pending")
    db = SessionLocal()
    try:
        for source, text in ((seed, "Rr Bumper Retainer"), (pending, "Rr Bmpr Retainer")):
            db.add(ComponentAlias(text=text, wording_key=text.lower(), target_key=RETAINER, kind="merged",
                                  source_key=source, active=True))
        db.commit()
    finally:
        db.close()
    add_case([rb_seen, comp(RETAINER)])
    for i in range(3):
        add_case([rb_seen, comp(seed, name="rr bumper retainer"), comp(pending, name="rr bmpr retainer")],
                 signer=f"acct-{i}")
    r = row_of(report(), RETAINER)
    check(r["added"]["cases"] == 1 and r["P4"]["cases"] == 1,
          "a seed merged into it, and a pending part with an active merge name: neither counts for it", r["added"])

    # A learned link at a level 4B wouldn't use (not chosen) is never the component's.
    wipe()
    component(RETAINER, "Rear Bumper Retainer Plate")
    for i in range(6):
        add_case([part(RB, "kept", hit="heavy"), comp(RETAINER)], signer=f"acct-{i % 2}")
    calls = []
    real_preview = L.preview

    def counted_preview(*args, **kw):
        calls.append(1)
        return real_preview(*args, **kw)

    companion = f"component:{RETAINER}"
    settings.learned_links_rebuild = "on"
    try:
        db = SessionLocal()
        try:
            L.rebuild(db, now=NOW)
            others = db.query(LearnedLink).filter(LearnedLink.companion == companion, LearnedLink.chosen.is_(False),
                                                  LearnedLink.passes.is_(True)).count()
        finally:
            db.close()
        L.preview = counted_preview
        try:
            before = row_of(report(), RETAINER)
        finally:
            L.preview = real_preview
        check(len(calls) == 1, "L4: 4B's build read once a report (one preview)", len(calls))
        db = SessionLocal()
        try:
            db.query(LearnedLink).filter(LearnedLink.companion == companion).update({"chosen": False})
            db.commit()
        finally:
            db.close()
        a = report()
    finally:
        settings.learned_links_rebuild = "off"
    r = row_of(a, RETAINER)
    check(before["P2"]["link"] and others >= 1 and r["P2"]["link"] is None and "no_link" in codes(r["P2"]),
          "its links at levels the back-off doesn't use (passing ones too): not its link", (others, r["P2"]))


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("1. the maths", maths),
        ("2. P2 at each bar", p2_bars),
        ("3. P3 at each bar", p3_bars),
        ("4. P4 at each bar", p4_bars),
        ("5. empty data", empty),
        ("6. counting from the observations", counting),
        ("7. P2 from 4B's build", p2_from_4b),
        ("8. GET /admin/promotion-candidates", admin_api),
        ("9. no personal data", privacy),
        ("10. read only", read_only),
        ("11. the review's findings (review-4d)", review_fixes),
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
