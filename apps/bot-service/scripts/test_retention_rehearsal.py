"""QA rehearsal of the retention clean-up at a realistic size (QA plan
2026-12-20, group G9, card Q6): a made-up database of about 500 back-dated
cases, the way production will look once the first periods run out, put
through the real clean-up sweep -- dry run first, then on -- and compared
row by row and file by file with what the owner's rules say should go.

    python scripts/test_retention_rehearsal.py

The population (every value made up: TST plates, "Leakville" names, +65 80
phones, example.com addresses; no photo is a real picture):

    signed off 7+ years ago            deleted with every row and file
    ... the same, public reports       deleted, submission row included
    ... exactly 7 years ago today      deleted (the anniversary counts)
    ... on hold                        untouched (held)
    ... reopened since (history)       untouched (skipped: reopened)
    ... reopened, now a draft          untouched (not signed off)
    ... with an intake session         untouched (skipped: in progress)
    ... no readable sign-off date      untouched (skipped: no date)
    open for 10 years, never signed    untouched
    public, signed off 1-7 years ago   reporter's name, phone and pin
                                       blanked; the rest of the case stays
    ... the same, on hold              untouched (held)
    ... reporter already blank         untouched (nothing left)
    signed off 1-7 years ago, staff    untouched
    signed off this year               untouched
    signed off 7 years ago less a day  untouched
    drafts being worked on             untouched
    drafts idle 8 days                 deleted with their photos (7-day rule)
    untaken public reports, 31 days    deleted with their photos (30-day rule)
    untaken public reports, 10 days    untouched
    accounts disabled 1+ year          anonymised ("Deleted user #id")
    ... enabled and disabled again     only their disable date moves
    accounts disabled under a year     untouched
    active accounts                    untouched
    the deploy smoke account           untouched (disabled for 3 years)
    history 8 years old, no case       deleted; tied to a kept case: kept

Checked: the dry run writes nothing but its report, and its counts are
right; then "on" (the 6-hourly sweep once, then daily runs, 50 a run)
deletes exactly the expected rows and files and nothing else (every other
row and file byte for byte as before); the logs, the stored report and the
history entries the clean-up writes hold counts and case ids only -- no
plate, name, phone or email; how long each run takes.

Known gap, checked as such (QA-G9-1, owner decision): the part-observation
sweep's own 7-year rule (reports/observations.sweep_old) also removes the
part observations of a case on hold. Flip known_gap() to check() when that
changes.

Offline: a temporary STORAGE_DIR and database, no AI, no network.
"""
import json
import logging
import os
import random
import re
import shutil
import socket
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

_tmp = Path(tempfile.mkdtemp(prefix="retention-rehearsal-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
DB_FILE = (_tmp / "rehearsal.db").resolve()
# Forced, not setdefault: this test deletes case folders.
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ.pop("RETENTION_CLEANUP", None)
os.environ["LEARNED_LINKS_REBUILD"] = "off"
os.environ["LEARNED_LINKS_AUTO_PAUSE"] = "off"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from sqlalchemy import select  # noqa: E402

from app.auth.core import anonymised_email, anonymised_name  # noqa: E402
from app.auth.passwords import hash_password  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import cleanup, public  # noqa: E402
from app.ops.smoke import SMOKE_EMAIL, SMOKE_ID_KEY  # noqa: E402
from app.parts.learn import case_ref  # noqa: E402
from app.reports import retention  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AiAccuracy,
    AiRun,
    AppSetting,
    AuditEntry,
    Base,
    CatalogueJob,
    CatalogueSuggestion,
    IntakePhoto,
    IntakeSession,
    PartObservation,
    PastAnnexLine,
    PastLabourLine,
    PublicSubmission,
    Report,
    User,
    gen_id,
)

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[str] = []
GAPS: list[str] = []


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(why)[:1500]}" if why else ""))
    return bool(cond)


def known_gap(gap_present, gap_id: str, label: str, why="") -> None:
    """A finding written down by QA, not fixed here: passes while the gap is
    as found, FAILS once it is gone -- then turn this into a check()."""
    if gap_present:
        PASSED[0] += 1
        GAPS.append(f"{gap_id}: {label}")
        print(f"    gap  {gap_id}: {label} (known; see the QA results)")
    else:
        FAILURES.append(f"{gap_id} looks fixed: {label}")
        print(f"    FAIL {gap_id} looks fixed: {label} -- make this a check()" + (f"\n         {why}" if why else ""))


def section(name: str) -> None:
    print(f"\n{name}")


# A frozen "now", the real one (the history entries the clean-up writes and
# the leftover sweep use the clock), never a 29 February.
_real = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
NOW = _real if not (_real.month == 2 and _real.day == 29) else _real + timedelta(days=1)
NOW_UTC = NOW.replace(tzinfo=timezone.utc)
DAY = timedelta(days=1)
RNG = random.Random(20261223)


def years_ago(n: int, extra_days: float = 0) -> datetime:
    then = NOW.replace(year=NOW.year - n)
    return then - timedelta(days=extra_days)


# ---------------------------------------------------------------- the made-up world
SECRET_TOKENS: set[str] = set()  # every made-up personal value: never in a log
CASES: dict[str, dict] = {}  # id -> {"kind", "plate", ...}
USERS: dict[str, dict] = {}  # id -> {"kind", "email", "username", "name"}
HISTORY: dict[int, str] = {}  # audit id -> kind
PASSWORD_HASH = hash_password("Leakville-Rehearsal-Password-9")
_n = [0]


def _next() -> int:
    _n[0] += 1
    return _n[0]


def add_user(kind: str, *, active: bool, disabled_at: datetime | None = None,
             created_at: datetime | None = None, email: str | None = None) -> str:
    n = _next()
    uid = gen_id()
    email = email or f"leakville.person{n}@example.com"
    username = f"leakville{n}"
    name = f"Leakville Surveyor {n}"
    db = SessionLocal()
    try:
        u = User(id=uid, email=email, username=username, name=name, role="user", password_hash=PASSWORD_HASH,
                 active=active, disabled_at=disabled_at, license_number=f"LIC-{n:04d}", qualifications="BEng",
                 firm_name="Leakville Adjusters", may_sign_off=True)
        u.created_at = created_at or years_ago(12)
        u.updated_at = disabled_at or (created_at or years_ago(12))
        db.add(u)
        if disabled_at is not None:
            # api/auth._disable writes this entry right after the date.
            db.add(AuditEntry(report_id=None, user_id="u-admin", user_name="Leakville Admin", action="user_disabled",
                              detail=email, created_at=disabled_at))
        db.commit()
    finally:
        db.close()
    USERS[uid] = {"kind": kind, "email": email, "username": username, "name": name}
    if kind != "smoke":
        SECRET_TOKENS.update({email, name})
    return uid


def _files_for(rid: str, first: datetime, later_month: bool) -> list[Path]:
    """Where a filed case keeps files: its photos (original, thumbnail,
    preview, the PDF's copy) in the month it was filed, and a PDF, a
    no-photos PDF and an Excel in a later month (rendered again)."""
    out = []
    month1 = STORAGE / "incidents" / f"{first.year:04d}" / f"{first.month:02d}" / rid
    second = first + timedelta(days=40) if later_month else first
    month2 = STORAGE / "incidents" / f"{second.year:04d}" / f"{second.month:02d}" / rid
    for name in ("photo_00.jpg", "photo_00_thumb.jpg", "photo_00_preview.webp", "photo_00_pdf.jpg"):
        out.append(month1 / "photos" / name)
    for name in ("report_v1.pdf", f"{rid}_nophotos.pdf", f"{rid}.xlsx"):
        out.append(month2 / name)
    for p in out:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"made-up file of a made-up case " + rid.encode())
    return out


def add_case(kind: str, *, signed_at: datetime | None, status: str = "Signed Off", sign_status: str = "Signed Off",
             channel: str = "dashboard", hold: bool = False, owner: str | None = None, signer: str | None = None,
             reopened_after: bool = False, signature: object = "auto", pin: bool = False, reporter: bool = True,
             session: bool = False, files: bool = True, observations: bool = True) -> str:
    n = _next()
    rid = gen_id()
    plate = f"TST {n:04d} Q"
    who = f"Leakville Reporter {n}"
    phone = f"+6580{n:06d}"
    contact = public.phone_display(phone)
    email = f"leakville.reporter{n}@example.com"
    lat, lon = f"3.{RNG.randrange(10**5):05d}", f"101.{RNG.randrange(10**5):05d}"
    pin_text = f"Location pin: {lat}, {lon}"
    is_public = channel == public.PUBLIC_CHANNEL
    if signature == "auto":
        signature = signed_at.replace(tzinfo=timezone.utc).isoformat() if signed_at else None
    signer_info = USERS.get(signer or "", {})
    data = {
        "vehicle_info": {"plate_number": plate, "make": "Perodua", "model": "Myvi"},
        "reporter_name": who if reporter else None,
        "reporter_contact": contact if reporter else None,
        "reporter_email": email if reporter and is_public else None,
        "reporter_role": "Driver",
        "location": pin_text if is_public and pin else "Jalan Leakville 3",
        "description": f"Rear-ended near {lat}, {lon}." if is_public and pin else "Rear-ended at the lights.",
        "sign_off": {"status": sign_status, "signature_date": signature,
                     "signed_by_user_id": signer, "signed_by_email": signer_info.get("email"),
                     "signed_by_username": signer_info.get("username"),
                     "surveyor_name": signer_info.get("name", "Leakville Surveyor")},
    }
    at = signed_at or NOW - DAY * 3
    db = SessionLocal()
    try:
        db.add(Report(
            id=rid, status=status, channel=channel, reporter_chat_id="public" if is_public else "1", data=data,
            photo_paths=[], owner_id=owner, retention_hold=hold or None, created_at=at - DAY * 4,
            ai_draft={"reporter_name": who if reporter else None, "location": data["location"],
                      "description": "Rear-ended."} if is_public else {"description": "Rear-ended."},
        ))
        db.flush()
        db.add(AiRun(report_id=rid, kind="read", channel="dashboard", status="ok", started_at=at - DAY * 4))
        if observations:
            db.add(PartObservation(report_id=rid, signed_off_at=at, part="Rear Bumper", how="ai_read",
                                   outcome="kept"))
            db.add(AiAccuracy(report_id=rid, signed_off_at=at, models=[], metrics={}))
            db.add(PastAnnexLine(case_ref=case_ref(rid), item="Rear bumper", item_key="rear bumper",
                                 origin="carlink"))
            db.add(PastLabourLine(case_ref=case_ref(rid), description="Spray rear bumper",
                                  desc_key="spray rear bumper"))
        job = CatalogueJob(report_id=rid, payload={"make": "Perodua"}, status="done")
        db.add(job)
        db.flush()
        db.add(CatalogueSuggestion(report_id=rid, job_id=job.id, source_part="Rear Bumper"))
        db.add(AuditEntry(report_id=rid, user_id=owner, user_name="Leakville Owner", action="created",
                          detail="", created_at=at - DAY * 4))
        if signed_at is not None:
            db.add(AuditEntry(report_id=rid, user_id=signer, user_name="Leakville Signer", action="signed_off",
                              detail="no items open", created_at=signed_at))
        if reopened_after:
            db.add(AuditEntry(report_id=rid, user_id=owner, user_name="Leakville Owner", action="reopened",
                              detail="", created_at=at + DAY))
        if session:
            db.add(IntakeSession(report_id=rid, stage="review", updated_at=NOW - timedelta(hours=1)))
        if is_public:
            db.add(PublicSubmission(
                report_id=rid, reference=f"TG-{n:06d}-QA", submitted_at=at - DAY * 6, expires_at=at + DAY * 24,
                consent_at=at - DAY * 6, consent_version="2026-10-30",
                submitter_name=who if reporter else "", submitter_role="driver",
                submitter_phone=phone if reporter else "", phone_kind="sg_mobile", plate=plate,
                when_where=(pin_text if pin else "Yesterday 3pm, Jalan Leakville") if reporter else None,
                statement=f"Hit from behind at {lat}, {lon}." if pin else "Hit from behind.",
                photo_count_sent=1, filed_at=at - DAY * 5,
            ))
        db.commit()
    finally:
        db.close()
    paths = _files_for(rid, at - DAY * 4, later_month=n % 2 == 0) if files else []
    CASES[rid] = {"kind": kind, "plate": plate, "who": who, "phone": phone, "contact": contact, "email": email,
                  "pin": (lat, lon) if pin else None, "files": paths}
    SECRET_TOKENS.update({plate, who, phone, contact, email})
    return rid


def add_draft(kind: str, *, idle_days: float, public_untaken: bool = False, owner: str | None = None) -> str:
    """A draft with one photo in intake/{id}/: a staff one (status intake,
    session) or an untaken public report (no owner, a submission row)."""
    n = _next()
    rid = gen_id()
    plate = f"TST {n:04d} D"
    at = NOW - timedelta(days=idle_days)
    who, phone = f"Leakville Sender {n}", f"+6580{n:06d}"
    folder = STORAGE / "intake" / rid
    folder.mkdir(parents=True)
    pid = gen_id()
    photo = folder / f"{pid}.jpg"
    paths = [photo, folder / f"{pid}_thumb.jpg", folder / f"{pid}_preview.webp"]
    for p in paths:
        p.write_bytes(b"made-up draft photo " + rid.encode())
    db = SessionLocal()
    try:
        channel = public.PUBLIC_CHANNEL if public_untaken else "dashboard"
        db.add(Report(id=rid, status="intake", channel=channel, reporter_chat_id="public" if public_untaken else "1",
                      data={"vehicle_info": {"plate_number": plate},
                            "reporter_name": who if public_untaken else None},
                      photo_paths=[], owner_id=None if public_untaken else owner, created_at=at))
        db.flush()
        db.add(IntakeSession(report_id=rid, stage="uploading", updated_at=at))
        db.add(IntakePhoto(id=pid, report_id=rid, position=0, original_name="photo.jpg", path=str(photo),
                           sha256="0" * 64, size_bytes=10, created_at=at))
        if public_untaken:
            db.add(PublicSubmission(
                report_id=rid, reference=f"TG-{n:06d}-QD", submitted_at=at, expires_at=at + public.UNTAKEN_MAX_AGE,
                consent_at=at, consent_version="2026-10-30", submitter_name=who, submitter_role="driver",
                submitter_phone=phone, phone_kind="sg_mobile", plate=plate, when_where="Jalan Leakville",
                statement="A made-up report.", photo_count_sent=1, telegram_user_id=f"77{n:08d}",
            ))
        db.add(AuditEntry(report_id=rid, user_id=None, user_name="", action="created", detail="", created_at=at))
        db.commit()
    finally:
        db.close()
    CASES[rid] = {"kind": kind, "plate": plate, "who": who, "phone": phone, "files": paths, "pin": None}
    SECRET_TOKENS.update({plate, who, phone})
    return rid


def add_history(kind: str, *, created_at: datetime, report_id: str | None = None, action: str = "user_disabled",
                detail: str = "") -> int:
    db = SessionLocal()
    try:
        e = AuditEntry(report_id=report_id, user_id="u-admin", user_name="Leakville Admin", action=action,
                       detail=detail, created_at=created_at)
        db.add(e)
        db.commit()
        HISTORY[e.id] = kind
        return e.id
    finally:
        db.close()


def build() -> None:
    staff = [add_user("active", active=True) for _ in range(8)]
    leavers = [add_user("anonymise", active=False, disabled_at=years_ago(1, RNG.uniform(1, 700))) for _ in range(12)]
    for _ in range(5):
        add_user("disabled_recent", active=False, disabled_at=NOW - DAY * RNG.uniform(5, 300))
    for _ in range(3):
        # Disabled 2 years ago, enabled and disabled again 2 months ago:
        # the year counts from the later disable (only the date moves).
        uid = add_user("restamp", active=False, disabled_at=years_ago(2))
        email = USERS[uid]["email"]
        add_history("account_recent", created_at=NOW - DAY * 90, action="user_enabled", detail=email)
        add_history("account_recent", created_at=NOW - DAY * 60, action="user_disabled", detail=email)
    smoke = add_user("smoke", active=False, disabled_at=years_ago(3), created_at=years_ago(3), email=SMOKE_EMAIL)
    db = SessionLocal()
    try:
        db.add(AppSetting(key=SMOKE_ID_KEY, value=smoke))
        db.commit()
    finally:
        db.close()

    def anyone():
        return RNG.choice(staff + leavers)

    def due_old():
        return years_ago(7, RNG.uniform(1, 800))

    for _ in range(120):
        add_case("delete", signed_at=due_old(), owner=anyone(), signer=anyone())
    for _ in range(20):
        add_case("delete", signed_at=due_old(), channel=public.PUBLIC_CHANNEL, pin=RNG.random() < 0.5,
                 owner=anyone(), signer=anyone())
    for _ in range(5):
        add_case("delete", signed_at=years_ago(7), owner=anyone(), signer=anyone())
    for _ in range(25):
        add_case("held", signed_at=due_old(), hold=True, owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(15):
        add_case("reopened", signed_at=due_old(), reopened_after=True, owner=RNG.choice(staff),
                 signer=RNG.choice(staff))
    for _ in range(15):
        # Reopened long ago and still a draft: its sign-off records went at
        # the reopen (case_delete.forget_sign_off), so it has none.
        add_case("open", signed_at=due_old(), status="Draft", sign_status="Draft", reopened_after=True,
                 owner=RNG.choice(staff), observations=False)
    for _ in range(5):
        add_case("in_progress", signed_at=due_old(), session=True, owner=RNG.choice(staff), signer=RNG.choice(staff))
    for sig in (None, "", "not a date", "31/02/2017", None):
        add_case("no_date", signed_at=due_old(), signature=sig, owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(3):
        # An old "signed_off" status word: counted, never acted on.
        add_case("no_date", signed_at=due_old(), status="signed_off", owner=RNG.choice(staff),
                 signer=RNG.choice(staff))
    for _ in range(40):
        add_case("open", signed_at=None, status=RNG.choice(["Draft", "In Review", "Submitted"]),
                 sign_status="Draft", owner=RNG.choice(staff), observations=False)
    for _ in range(60):
        add_case("blank", signed_at=years_ago(1, RNG.uniform(1, 2000)), channel=public.PUBLIC_CHANNEL,
                 pin=RNG.random() < 0.5, owner=anyone(), signer=anyone())
    for _ in range(10):
        add_case("held", signed_at=years_ago(1, RNG.uniform(1, 2000)), channel=public.PUBLIC_CHANNEL, pin=True,
                 hold=True, owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(10):
        add_case("kept", signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, reporter=False,
                 owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(80):
        add_case("kept_signed_by_leaver", signed_at=years_ago(1, RNG.uniform(1, 2000)), owner=anyone(),
                 signer=RNG.choice(leavers))
    for _ in range(60):
        add_case("kept", signed_at=NOW - DAY * RNG.uniform(1, 360), channel=RNG.choice(["dashboard", "telegram"]),
                 owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(5):
        add_case("kept", signed_at=years_ago(7, -1), owner=RNG.choice(staff), signer=RNG.choice(staff))
    for _ in range(10):
        add_draft("kept", idle_days=RNG.uniform(0.1, 5), owner=RNG.choice(staff))
    for _ in range(6):
        add_draft("idle_draft", idle_days=8 + RNG.random(), owner=RNG.choice(staff))
    for _ in range(4):
        add_draft("untaken_expired", idle_days=31 + RNG.random(), public_untaken=True)
    for _ in range(4):
        add_draft("kept", idle_days=10, public_untaken=True)

    # History: 8 years old with no case (an account's), or of a case an
    # admin deleted 8 years ago (its plate in the text): both go. Of a case
    # still kept: kept, however old. Recent ones: kept.
    for i in range(40):
        add_history("old_untied", created_at=years_ago(8, i), detail=f"leakville.former{i}@example.com")
        SECRET_TOKENS.add(f"leakville.former{i}@example.com")
    for i in range(20):
        add_history("old_gone_case", created_at=years_ago(8, i), report_id=gen_id(), action="deleted",
                    detail=f"TST 9{i:03d} G")
        SECRET_TOKENS.add(f"TST 9{i:03d} G")
    kept_cases = [rid for rid, c in CASES.items() if c["kind"] in ("held", "kept")]
    for i in range(15):
        add_history("old_kept_case", created_at=years_ago(8, i), report_id=RNG.choice(kept_cases), action="edited")
    for i in range(10):
        add_history("account_recent", created_at=NOW - DAY * (i + 1), detail="leakville.admin@example.com")


# ---------------------------------------------------------------- snapshots


def dump() -> dict:
    out: dict = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            pk = [c.name for c in table.primary_key.columns]
            rows = {}
            for row in conn.execute(select(table)).mappings():
                rows[tuple(row[k] for k in pk)] = {k: (json.dumps(v, sort_keys=True, default=str)
                                                       if isinstance(v, (dict, list)) else v) for k, v in row.items()}
            out[table.name] = rows
    out["_files"] = {p.relative_to(STORAGE).as_posix(): p.read_bytes() for p in STORAGE.rglob("*") if p.is_file()}
    return out


def diff(before: dict, after: dict) -> dict:
    out = {}
    for name in sorted(set(before) | set(after)):
        b, a = before.get(name, {}), after.get(name, {})
        changed = {}
        for key in set(a) & set(b):
            if name == "_files":
                if a[key] != b[key]:
                    changed[key] = "bytes"
                continue
            cols = {c for c in set(a[key]) | set(b[key]) if a[key].get(c) != b[key].get(c)}
            if cols:
                changed[key] = cols
        removed, added = set(b) - set(a), set(a) - set(b)
        if removed or added or changed:
            out[name] = {"removed": removed, "added": added, "changed": changed}
    return out


def ids_of(*kinds: str) -> set[str]:
    return {rid for rid, c in CASES.items() if c["kind"] in kinds}


def users_of(*kinds: str) -> set[str]:
    return {uid for uid, u in USERS.items() if u["kind"] in kinds}


def history_of(*kinds: str) -> set[int]:
    return {i for i, k in HISTORY.items() if k in kinds}


def rows_naming(snapshot: dict, table: str, column: str, ids: set) -> set:
    return {pk for pk, row in snapshot.get(table, {}).items() if row.get(column) in ids}


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info))
        self.lines.append(f"{record.levelname} {record.name}: {text}")


def _pattern(tokens) -> re.Pattern | None:
    """Any of these values as a whole value ("Reporter 34" is not in
    "Reporter 340"), longest first, in one pattern."""
    tokens = sorted({t for t in tokens if t}, key=len, reverse=True)
    if not tokens:
        return None
    return re.compile(r"(?<![\w.+-])(?:" + "|".join(re.escape(t) for t in tokens) + r")(?![\w])")


def found_in(tokens, texts) -> list[str]:
    """The values of tokens that appear in any of texts (whole values)."""
    pattern = _pattern(tokens)
    if pattern is None:
        return []
    return sorted({m.group(0) for text in texts for m in pattern.finditer(text)})


def leaks(texts) -> list[str]:
    texts = list(texts)
    found = found_in(SECRET_TOKENS, texts)
    if any("leakville" in text.lower() for text in texts):
        found.append("'Leakville'")
    return found[:10]


# ---------------------------------------------------------------- the rehearsal


def rehearse() -> None:
    init_db()
    section("0. the made-up database")
    t0 = time.monotonic()
    build()
    before = dump()
    print(f"    built {len(before['reports'])} cases, {len(before['users'])} accounts, "
          f"{len(before['audit_log'])} history entries, {len(before['_files'])} files in "
          f"{time.monotonic() - t0:.1f} s")
    check(480 <= len(before["reports"]) <= 520, f"about 500 cases ({len(before['reports'])})")

    capture = Capture()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(capture)
    root.setLevel(logging.INFO)
    try:
        _dry_run(before, capture)
        _on(before, capture)
    finally:
        root.removeHandler(capture)
        root.setLevel(old_level)


EXPECT_CASES_DUE = 145
EXPECT_REPORTERS_DUE = 60
EXPECT_ACCOUNTS_DUE = 12
EXPECT_HISTORY_DUE = 60


def _dry_run(before: dict, capture: Capture) -> None:
    section("1. dry run: the counts right, nothing written but its report")
    settings.retention_cleanup = "dry_run"
    t0 = time.monotonic()
    report = retention.run(NOW)
    took = time.monotonic() - t0
    print(f"    dry run took {took:.2f} s")
    after = dump()
    d = diff(before, after)
    check(set(d) == {"app_settings"} and d["app_settings"]["added"] == {(retention.REPORT_KEY,)}
          and not d["app_settings"]["removed"] and not d["app_settings"]["changed"],
          "only its report was written (every case, account, history entry and file as before)",
          {k: {kk: len(vv) for kk, vv in v.items()} for k, v in d.items()})
    check(report is not None and report["mode"] == "dry_run", "it ran in dry_run mode")
    if report is None:
        return
    check(report["cases"]["due"] == EXPECT_CASES_DUE and report["cases"]["this_run"] == 50,
          f"cases: {EXPECT_CASES_DUE} due (7+ years, the anniversary included), 50 this run (the cap)",
          report["cases"])
    check(report["cases"].get("files") == 50 * 7, "the files of the 50 counted (7 each)", report["cases"])
    check(report["cases"].get("ai_runs") == 50 and report["cases"].get("history_entries") == 100,
          "their AI runs and history entries counted", report["cases"])
    check(report["public_reporters"] == {"due": EXPECT_REPORTERS_DUE, "this_run": 50},
          f"public reporters: {EXPECT_REPORTERS_DUE} due, 50 this run", report["public_reporters"])
    check(report["accounts"] == {"due": EXPECT_ACCOUNTS_DUE, "this_run": EXPECT_ACCOUNTS_DUE},
          f"accounts: {EXPECT_ACCOUNTS_DUE} due (not the smoke account, not the re-disabled)", report["accounts"])
    check(report["history"] == {"due": EXPECT_HISTORY_DUE, "this_run": EXPECT_HISTORY_DUE},
          f"history: {EXPECT_HISTORY_DUE} entries due (8 years old, no case kept)", report["history"])
    check(report["held"] == {"cases": 25, "public_reporters": 10}, "held: 25 cases, 10 public reporters",
          report["held"])
    check(report["skipped"] == {"reopened": 15, "in_progress": 5, "no_sign_off_date": 8, "account_changed": 3},
          "skipped: 15 reopened, 5 in progress, 8 without a readable date, 3 accounts re-disabled",
          report["skipped"])
    stored = after["app_settings"][(retention.REPORT_KEY,)]["value"]
    check(not leaks([stored]) and not any(rid in stored for rid in CASES), "the stored report: counts only")
    check(not leaks(capture.lines), "the dry run's log: counts only", leaks(capture.lines))


def _on(before: dict, capture: Capture) -> None:
    section("2. on: the 6-hourly sweep, then daily runs until nothing is due")
    settings.retention_cleanup = "on"
    reports, times = [], []
    t0 = time.monotonic()
    result = cleanup.sweep(NOW_UTC)
    times.append(time.monotonic() - t0)
    reports.append(result.get("retention"))
    check(reports[0] is not None and reports[0]["mode"] == "on",
          "the sweep ran the clean-up at once (the mode changed)", result.get("retention"))
    check(len(result["drafts"]) == 6 and len(result["public_expired"]) == 4,
          "the same sweep: 6 idle drafts and 4 untaken public reports gone",
          {k: result[k] for k in ("drafts", "public_expired")})
    for day in range(1, 6):
        if reports[-1] and reports[-1]["cases"]["due"] <= reports[-1]["cases"]["this_run"] \
                and reports[-1]["public_reporters"]["due"] <= reports[-1]["public_reporters"]["this_run"]:
            break
        t0 = time.monotonic()
        # The next day's run (the same "now": nothing new becomes due).
        reports.append(retention.run(NOW, force=True))
        times.append(time.monotonic() - t0)
    print("    runs: " + "; ".join(
        f"{r['cases']['this_run']}/{r['cases']['due']} cases, {r['public_reporters']['this_run']}/"
        f"{r['public_reporters']['due']} reporters, {r['accounts']['this_run']} accounts, "
        f"{r['history']['this_run']} history, {r['failed']} failed in {t:.2f} s"
        for r, t in zip(reports, times) if r))
    check(len(reports) == 3, "three runs at 50 a run took the 145 cases", len(reports))
    check([r["cases"]["this_run"] for r in reports] == [50, 50, 45]
          and [r["public_reporters"]["this_run"] for r in reports] == [50, 10, 0],
          "50, 50, 45 cases and 50, 10, 0 reporters: the cap, oldest first, the rest the next day",
          [(r["cases"], r["public_reporters"]) for r in reports])
    check(sum(r["accounts"]["this_run"] for r in reports) == 12 and sum(r["history"]["this_run"]
          for r in reports) >= EXPECT_HISTORY_DUE, "12 accounts anonymised; the 60 old history entries gone")
    check(all(r["failed"] == 0 for r in reports), "no run had a failure", [r["failed"] for r in reports])
    last = retention.run(NOW, force=True)
    check(last["cases"]["due"] == 0 and last["public_reporters"]["due"] == 0 and last["accounts"]["due"] == 0
          and last["history"]["due"] == 0, "a run after them: nothing left due", last)

    after = dump()
    d = diff(before, after)
    _check_rows(before, after, d)
    _check_files(before, after, d)
    _check_words(after, capture)


def _check_rows(before: dict, after: dict, d: dict) -> None:
    section("3. exactly the expected rows went, and nothing else changed")
    deleted = ids_of("delete")
    swept = ids_of("idle_draft", "untaken_expired")
    blanked = ids_of("blank")
    gone = deleted | swept
    reports = d.get("reports", {})
    check(reports.get("removed") == {(r,) for r in gone},
          f"reports: the {len(deleted)} cases past 7 years and the {len(swept)} expired drafts went, no other",
          {"missing": len({(r,) for r in gone} - reports.get("removed", set())),
           "extra": sorted(k[0] for k in reports.get("removed", set()) - {(r,) for r in gone})[:5]})
    changed = reports.get("changed", {})
    signed_by_leaver = {rid for rid in ids_of("kept_signed_by_leaver", "blank")}
    unexpected = {k[0]: cols for k, cols in changed.items() if k[0] not in blanked | signed_by_leaver}
    check(not unexpected, "reports changed: only the blanked public cases and those a leaver signed",
          {CASES[k]["kind"]: v for k, v in list(unexpected.items())[:5]})
    check({k[0] for k in changed} >= blanked and all(cols <= {"data", "ai_draft"} for cols in changed.values()),
          "every blanked case changed, in its data and AI draft only")
    for kind in ("held", "reopened", "open", "in_progress", "no_date", "kept"):
        ids = ids_of(kind)
        same = all((r,) in after["reports"] and after["reports"][(r,)] == before["reports"][(r,)] for r in ids)
        check(same, f"{kind}: all {len(ids)} cases byte for byte as before")
    sessions = d.get("intake_sessions", {})
    check(sessions.get("removed", set()) == {(r,) for r in swept} and not sessions.get("changed"),
          "intake sessions: only the expired drafts' (the in-progress cases' kept)")

    # Every other table: only the rows of the deleted cases (and the drafts).
    for table, column, ids in (("ai_runs", "report_id", gone), ("ai_accuracy", "report_id", deleted),
                               ("catalogue_jobs", "report_id", gone), ("catalogue_suggestions", "report_id", gone),
                               ("past_annex_lines", "case_ref", {case_ref(r) for r in deleted}),
                               ("past_labour_lines", "case_ref", {case_ref(r) for r in deleted}),
                               ("public_submissions", "report_id", gone), ("intake_photos", "report_id", swept)):
        t = d.get(table, {})
        want = rows_naming(before, table, column, ids)
        check(t.get("removed", set()) == want and not t.get("added"),
              f"{table}: the {len(want)} rows of the deleted cases went, no other",
              {"extra": len(t.get("removed", set()) - want), "missing": len(want - t.get("removed", set()))})
    subs = d.get("public_submissions", {}).get("changed", {})
    check({k[0] for k in subs} == blanked
          and all(cols <= {"submitter_name", "submitter_phone", "when_where", "statement"} for cols in subs.values()),
          "public submissions changed: the blanked ones only, in name, phone, pin and statement")

    obs = d.get("part_observations", {})
    old_kept = ids_of("held", "reopened", "in_progress", "no_date")
    old_kept = {r for r in old_kept if CASES[r]["kind"] != "held" or before["reports"][(r,)]["channel"] != "telegram_public"}
    want = rows_naming(before, "part_observations", "report_id", deleted)
    removed_obs = obs.get("removed", set())
    check(want <= removed_obs, "part observations: every deleted case's went")
    extra = removed_obs - want
    extra_cases = {before["part_observations"][k]["report_id"] for k in extra}
    check(extra_cases <= old_kept, "no other observations went but those of cases signed off 7+ years ago",
          {CASES.get(r, {}).get("kind") for r in extra_cases - old_kept})
    held_old = {r for r in ids_of("held") if r in extra_cases}
    known_gap(bool(held_old), "QA-G9-1",
              f"the observations of {len(held_old)} cases ON HOLD went too: observations.sweep_old's own 7-year "
              "rule ignores the hold (owner decision: should a hold keep them?)")

    users = d.get("users", {})
    anon, restamp = users_of("anonymise"), users_of("restamp")
    check(not users.get("removed") and not users.get("added"), "accounts: none deleted, none added")
    check({k[0] for k in users.get("changed", {})} == anon | restamp,
          "accounts changed: the 12 leavers and the 3 re-disabled only (not the smoke account)",
          {USERS[k[0]]["kind"] for k in users.get("changed", {})})
    check(all(users["changed"][(u,)] == {"disabled_at"} for u in restamp),
          "the re-disabled: only their disable date moved", [users["changed"].get((u,)) for u in restamp])
    smoke = next(iter(users_of("smoke")))
    check(after["users"][(smoke,)] == before["users"][(smoke,)], "the deploy smoke account: byte for byte as before")
    ok = all(after["users"][(u,)]["email"] == anonymised_email(u) and after["users"][(u,)]["name"] == anonymised_name(u)
             and after["users"][(u,)]["password_hash"] == "!" and after["users"][(u,)]["anonymised_at"]
             for u in anon)
    check(ok, "the leavers: 'Deleted user #id', no email, no password, anonymised_at set")

    audit = d.get("audit_log", {})
    old_gone = history_of("old_untied", "old_gone_case")
    case_entries = rows_naming(before, "audit_log", "report_id", deleted)
    removed = {k[0] for k in audit.get("removed", set())}
    check(removed == old_gone | {k[0] for k in case_entries},
          "history removed: the deleted cases' entries and the 60 old ones without a kept case, no other",
          {"extra": len(removed - old_gone - {k[0] for k in case_entries}),
           "missing": len(old_gone | {k[0] for k in case_entries} - removed)})
    check(history_of("old_kept_case") <= {k[0] for k in after["audit_log"]},
          "8-year-old history of a case still kept: kept")
    added = [after["audit_log"][k] for k in audit.get("added", set())]
    by_action: dict[str, int] = {}
    for row in added:
        by_action[row["action"]] = by_action.get(row["action"], 0) + 1
    check(by_action.get(retention.ACTIONS["case"]) == 145 and by_action.get(retention.ACTIONS["reporter"]) == 60
          and by_action.get(retention.ACTIONS["account"]) == 12 and by_action.get("expired") == 10,
          "history added: 145 deletions, 60 reporters, 12 accounts, 10 expired drafts (one entry each)", by_action)
    deleted_entries = [r for r in added if r["action"] == retention.ACTIONS["case"]]
    check({r["report_id"] for r in deleted_entries} == deleted, "each deletion's entry names its case id")


def _check_files(before: dict, after: dict, d: dict) -> None:
    section("4. exactly the expected files went")
    gone = ids_of("delete", "idle_draft", "untaken_expired")
    files = d.get("_files", {})
    want = {f for f in before["_files"] if any(f"/{rid}/" in f"/{f}" for rid in gone)}
    check(files.get("removed", set()) == want and not files.get("added") and not files.get("changed"),
          f"the {len(want)} files of the deleted cases and drafts went; every other file byte for byte as before",
          {"extra": sorted(files.get("removed", set()) - want)[:3], "missing": len(want - files.get("removed", set())),
           "added": sorted(files.get("added", set()))[:3]})
    left = [p for p in STORAGE.rglob("*") if any(rid in p.name for rid in gone)]
    check(not left, "no folder or file named after a deleted case is left", [p.name for p in left[:3]])
    empty = [p for p in (STORAGE / "incidents").rglob("*") if p.is_dir() and not any(p.iterdir())]
    print(f"    (empty month folders left behind: {len(empty)}; harmless)")


def _check_words(after: dict, capture: Capture) -> None:
    section("5. no plate, name, phone or email in what the clean-up wrote or logged")
    check(capture.lines, f"the runs logged ({len(capture.lines)} lines)")
    check(not leaks(capture.lines), "the log lines: counts and case ids only", leaks(capture.lines))
    written = [r["detail"] or "" for r in after["audit_log"].values() if r["action"] in retention.ACTIONS.values()]
    check(written and not leaks(written), f"the {len(written)} history entries it wrote: counts and ids only",
          leaks(written))
    stored = after["app_settings"][(retention.REPORT_KEY,)]["value"]
    check(not leaks([stored]) and not any(rid in stored for rid in CASES), "the stored last-run report: counts only")
    # The deleted cases, the expired drafts and the blanked reporters: none
    # of their personal values anywhere in the database now.
    text = json.dumps({t: list(rows.values()) for t, rows in after.items() if t != "_files"}, default=str)
    gone_tokens = []
    for rid in ids_of("delete", "idle_draft", "untaken_expired"):
        gone_tokens += [CASES[rid]["plate"], CASES[rid]["who"], CASES[rid]["phone"]]
    for rid in ids_of("blank"):
        c = CASES[rid]
        gone_tokens += [c["who"], c["phone"], c["contact"], c["email"]] + ([", ".join(c["pin"])] if c["pin"] else [])
    for uid in users_of("anonymise"):
        gone_tokens += [USERS[uid]["email"], f"@{USERS[uid]['username']}"]
    for i in range(40):
        gone_tokens.append(f"leakville.former{i}@example.com")
    for i in range(20):
        gone_tokens.append(f"TST 9{i:03d} G")
    still = found_in(gone_tokens, [text])
    check(not still, "nothing of the deleted cases, blanked reporters, leavers or old history is left in any table",
          still[:5])
    deleted = ids_of("delete")
    naming = []
    for table, rows in after.items():
        if table == "_files":
            continue
        for row in rows.values():
            blob = json.dumps(row, default=str)
            hit = [rid for rid in deleted if rid in blob]
            if hit and not (table == "audit_log" and row["action"] == retention.ACTIONS["case"] and len(hit) == 1):
                naming.append(f"{table}: {row.get('action', '')}")
    check(not naming, "a deleted case's id is left only in its own deletion entry", naming[:5])


def main() -> int:
    try:
        rehearse()
    except Exception:
        traceback.print_exc()
        FAILURES.append("crashed")
    finally:
        settings.retention_cleanup = "off"
        engine.dispose()
        shutil.rmtree(_tmp, ignore_errors=True)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(GAPS)} known gap(s)")
    for g in GAPS:
        print(f"  GAP  {g}")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
