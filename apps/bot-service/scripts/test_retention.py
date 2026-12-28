"""The personal-data retention clean-up (app/reports/retention.py; Malaysia
PDPA, the owner's periods of 29 Nov 2026), with made-up data and a frozen
"now" handed to every rule.

    python scripts/test_retention.py

Checked:
  0. the defaults: RETENTION_CLEANUP off (as infra/docker-compose.prod.yml
     passes it), 7 / 1 / 1 / 7 years, 50 a run; a typo refuses to start;
     the anniversary rule (29 February too)
  1. OFF is master: cleanup.sweep() on the same data gives the same answer,
     the same rows and the same files as master's sweep (94532da, run here
     on a copy); run() does nothing; GET /reports/{id} has no retention key
  2. every rule at its boundaries -- exactly the period, one day short, one
     day over -- for cases, public reporters, accounts and history entries;
     ages from the sign-off or the disable, never from creation
  3. never touched: held, reopened (status, and a sign-off whose history says
     reopened), in progress (an intake session), no sign-off date, open
  4. DRY RUN: nothing written but its report (every table and file the
     same), and the counts right; counts only (no id, plate or name)
  5. ON: exactly the right rows and files deleted or blanked, every other row
     as it was; the history entries it writes (counts and the case id only)
  6. the per-run cap, oldest first, the rest on the next run
  7. re-checked in its own transaction: a reopen or a hold after the plan wins
  8. at most once a day; a mode change runs at once; the sweep calls it in
     its own try
  9. anonymised accounts: no sign-in, no PATCH, no password reset; their
     cases still theirs, shown as "Deleted user #id"; disabled_at recorded
  10. the admin API: GET /admin/retention, PUT /reports/{id}/retention-hold,
      GET /reports/{id}'s retention block (admins, mode not off)
  11. the privacy text: the bot's consent states the periods (from config),
      a new consent version; the dashboard's notice states them too, and
      the exceptions (reopened, held, no closing date)
  12. a reopen whose render overlaps the run: a blanked reporter stays
      blank; a case deleted meanwhile answers 404, its new PDF removed
  13. what an overlapping download leaves is swept on the next run (only
      the ids it deleted); files counted and removed outside the write lock
  14. anonymising scrubs the account's emails, usernames, names and Telegram
      from the history's texts and the case data, never other people's
  15. a disable date the history shows a later enable or disable for is not
      trusted (a rollback); a wrong password typed for it moves nothing
  16. a shared pin's coordinates at 2-5 decimals, in every text of the case
  17. 29 February history cut-offs, a non-UTC sign-off, the plan's columns
  18. an address that changed hands: another person who holds (or held) one
      of the leaver's addresses keeps their history and links untouched
  19. the deploy smoke check's account (app/ops/smoke.py) is never anonymised
      nor counted, by its stored id or its reserved address

Offline: a temporary STORAGE_DIR and database, the PDF render a stub, no AI
(nothing here calls it), every outside connection refused.
"""
import calendar
import copy
import importlib.util
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

_tmp = Path(tempfile.mkdtemp(prefix="retention-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
DB_FILE = (_tmp / "test.db").resolve()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ.pop("RETENTION_CLEANUP", None)
# Step 4B's daily learned-links rebuild runs in the same sweep (on by
# default): off here, so "OFF is master" compares the retention step alone.
# scripts/test_learned_links.py tests that step, and the sweep with it on.
os.environ["LEARNED_LINKS_REBUILD"] = "off"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, or_, select  # noqa: E402

import app.api.main as main  # noqa: E402
from app import config as config_module  # noqa: E402
from app.api import auth as auth_api  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session, utc_now  # noqa: E402
from app.auth.passwords import hash_password, verify_password  # noqa: E402
from app.auth.deps import ApiError  # noqa: E402
from app.channels import telegram_public  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import cleanup, public  # noqa: E402
from app.parts.learn import case_ref  # noqa: E402
from app.reports import retention  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.storage.files import report_pdf_path  # noqa: E402
from app.reports.models import (  # noqa: E402
    AccountLink,
    AiAccuracy,
    AiRun,
    AppSetting,
    AuditEntry,
    Base,
    CatalogueJob,
    CatalogueSuggestion,
    ChatLink,
    ChatLinkCode,
    IntakeSession,
    PartObservation,
    PastAnnexLine,
    PastLabourLine,
    PublicSubmission,
    Report,
    User,
    UserAiKey,
    gen_id,
)


def _fake_render(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% test\n%%EOF\n")


main.render_pdf = _fake_render

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"
MASTER = "94532da"  # master when this work started: its cleanup.py is "off"


def section(name: str) -> None:
    _section["name"] = name
    print(f"\n{name}")


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why else ""))
    return bool(cond)


# A frozen "now": the rules are handed it, never the clock. Not on a 29
# February, so "exactly N years before" is a real date.
_real = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
NOW = _real if not (_real.month == 2 and _real.day == 29) else _real + timedelta(days=1)
DAY = timedelta(days=1)


def years_ago(n: int, now: datetime = NOW) -> datetime:
    """The moment exactly n years before `now` (its anniversary is now)."""
    then = now.replace(year=now.year - n)
    assert retention.add_years(then, n) == now
    return then


def set_mode(mode: str) -> None:
    settings.retention_cleanup = mode


# ---------------------------------------------------------------- fixtures
_N = [0]


def _next() -> int:
    _N[0] += 1
    return _N[0]


def wipe() -> None:
    """Every row of every table, and every stored file."""
    db = SessionLocal()
    try:
        for table in reversed(Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()
    finally:
        db.close()
    for child in STORAGE.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


# A real password: what the checks of "no password left" and "no sign-in"
# can fail on (hashed once; scrypt is slow on purpose).
PASSWORD = "Correct-Horse-Battery-9"
PASSWORD_HASH = hash_password(PASSWORD)


def add_user(*, name="Surveyor Lim", role="user", active=True, disabled_at=None, updated_at=None,
             license_number="LIC-1234", email=None, created_at=None) -> str:
    """updated_at: the row's last change; by default the disable's, as
    api/auth._disable leaves it. created_at: 10 years ago unless given (the
    history's account entries count only from then: retention._identity)."""
    db = SessionLocal()
    try:
        n = _next()
        u = User(email=email or f"person{n}@example.com", username=f"person{n}", name=f"{name} {n}", role=role,
                 password_hash=PASSWORD_HASH, active=active, disabled_at=disabled_at, license_number=license_number,
                 qualifications="BEng", firm_name="Example Adjusters", may_sign_off=True)
        u.created_at = created_at or years_ago(10)
        if updated_at is None and disabled_at is not None:
            updated_at = disabled_at
        if updated_at is not None:
            u.updated_at = updated_at
        db.add(u)
        db.commit()
        return u.id
    finally:
        db.close()


PIN_COORDS = "1.30521, 103.83190"
PIN_TEXT = f"Location pin: {PIN_COORDS}"


def add_case(*, signed_at: datetime | None, status: str = "Signed Off", sign_status: str = "Signed Off",
             channel: str = "dashboard", hold=None, owner_id=None, created_at: datetime | None = None,
             pin: bool = True, files: bool = True, reopened_after: bool = False, signature: str | None = None) -> str:
    """A filed case with everything a signed-off case has: data with a plate
    and a reporter, files in two month folders and intake/, an AI run, part
    observations, the AI accuracy row, learned price-book lines, a catalogue
    look-up and history entries that name the surveyor. A public one also
    has its submission row (name, phone, a pin or typed text) and an AI
    draft with the reporter's name."""
    n = _next()
    rid = gen_id()
    # signature: the stored sign-off date as given (another offset).
    signature = signature or (signed_at.replace(tzinfo=timezone.utc).isoformat() if signed_at else None)
    data = {
        "vehicle_info": {"plate_number": f"SXX{n:04d}Z", "make": "Honda", "model": "Vezel"},
        "reporter_name": f"Reporter Person {n}",
        "reporter_contact": f"+65 9{n:03d} 1234",
        "reporter_role": "Driver",
        "location": PIN_TEXT if channel == public.PUBLIC_CHANNEL and pin else "Orchard Road",
        "description": f"Rear-ended at the lights near {PIN_COORDS}." if channel == public.PUBLIC_CHANNEL and pin
        else "Rear-ended at the lights.",
        "sign_off": {"status": sign_status, "signature_date": signature, "signed_by_email": "lim@example.com",
                     "surveyor_name": "Surveyor Lim"},
    }
    db = SessionLocal()
    try:
        db.add(Report(
            id=rid, status=status, channel=channel, reporter_chat_id="public" if channel == public.PUBLIC_CHANNEL else "1",
            data=data, photo_paths=[], owner_id=owner_id, retention_hold=hold,
            created_at=created_at or (signed_at - timedelta(days=3) if signed_at else NOW - DAY),
            ai_draft={"reporter_name": data["reporter_name"], "description": "Rear-ended.", "location": data["location"]}
            if channel == public.PUBLIC_CHANNEL else {"description": "Rear-ended."},
        ))
        at = signed_at or NOW - DAY
        db.add(AiRun(report_id=rid, kind="read", channel="dashboard", status="ok", started_at=at))
        db.add(PartObservation(report_id=rid, signed_off_at=at, part="Rear Bumper", how="ai_read", outcome="kept"))
        db.add(AiAccuracy(report_id=rid, signed_off_at=at, models=[], metrics={}))
        db.add(PastAnnexLine(case_ref=case_ref(rid), item="Rear bumper", item_key="rear bumper", origin="carlink"))
        db.add(PastLabourLine(case_ref=case_ref(rid), description="Spray rear bumper", desc_key="spray rear bumper"))
        job = CatalogueJob(report_id=rid, payload={"make": "Honda"}, status="done")
        db.add(job)
        db.flush()
        db.add(CatalogueSuggestion(report_id=rid, job_id=job.id, source_part="Rear Bumper"))
        db.add(AuditEntry(report_id=rid, user_id="u-lim", user_name="Surveyor Lim (@lim)", action="created",
                          detail="", created_at=at - DAY))
        db.add(AuditEntry(report_id=rid, user_id="u-lim", user_name="Surveyor Lim (@lim)", action="signed_off",
                          detail="lim@example.com; no items open", created_at=at))
        if reopened_after:
            db.add(AuditEntry(report_id=rid, user_id="u-lim", user_name="Surveyor Lim (@lim)", action="reopened",
                              detail="", created_at=at + DAY))
        if channel == public.PUBLIC_CHANNEL:
            db.add(PublicSubmission(
                report_id=rid, reference=f"TG-270301-{n:04d}", submitted_at=at - DAY * 5, expires_at=at + DAY * 25,
                consent_at=at - DAY * 5, consent_version="2026-10-30", submitter_name=f"Reporter Person {n}",
                submitter_role="driver", submitter_phone=f"+659{n:03d}1234", phone_kind="sg_mobile",
                plate=f"SXX{n:04d}Z", when_where=PIN_TEXT if pin else "Yesterday 3pm, Orchard Rd",
                statement="A car hit mine from behind.", photo_count_sent=2, filed_at=at - DAY * 4,
            ))
        db.commit()
    finally:
        db.close()
    if files:
        for month in ("2027/03", "2027/04"):
            folder = STORAGE / "incidents" / month / rid / "photos"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "photo_00.jpg").write_bytes(b"jpeg")
            (folder / "photo_00_thumb.jpg").write_bytes(b"jpeg")
        (STORAGE / "incidents" / "2027" / "04" / rid / "report_v1.pdf").write_bytes(b"%PDF")
        (STORAGE / "incidents" / "2027" / "04" / rid / f"{rid}.xlsx").write_bytes(b"xlsx")
    return rid


CASE_FILES = 6  # 2 photos x 2 month folders, the PDF and the Excel


def add_history(*, created_at: datetime, report_id=None, action="user_disabled", detail="someone@example.com") -> int:
    db = SessionLocal()
    try:
        e = AuditEntry(report_id=report_id, user_id="u-admin", user_name="Admin Tan", action=action,
                       detail=detail, created_at=created_at)
        db.add(e)
        db.commit()
        return e.id
    finally:
        db.close()


# ---------------------------------------------------------------- snapshots


def dump() -> dict:
    """Every row of every table, keyed by its primary key, and every file."""
    out: dict = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            pk = [c.name for c in table.primary_key.columns]
            rows = {}
            for row in conn.execute(select(table)).mappings():
                rows[tuple(row[k] for k in pk)] = {k: (json.dumps(v, sort_keys=True, default=str)
                                                       if isinstance(v, (dict, list)) else v) for k, v in row.items()}
            out[table.name] = rows
    out["_files"] = {str(p.relative_to(STORAGE)).replace("\\", "/"): p.read_bytes()
                     for p in STORAGE.rglob("*") if p.is_file()}
    return out


def diff(before: dict, after: dict) -> dict:
    """{table: {"removed": {pk}, "added": {pk}, "changed": {pk: {column: (old, new)}}}}, only tables that differ."""
    out = {}
    for name in sorted(set(before) | set(after)):
        b, a = before.get(name, {}), after.get(name, {})
        removed, added = set(b) - set(a), set(a) - set(b)
        changed = {}
        for key in set(a) & set(b):
            if name == "_files":
                if a[key] != b[key]:
                    changed[key] = {"bytes": (len(b[key]), len(a[key]))}
                continue
            cols = {c: (b[key].get(c), a[key].get(c)) for c in set(a[key]) | set(b[key]) if a[key].get(c) != b[key].get(c)}
            if cols:
                changed[key] = cols
        if removed or added or changed:
            out[name] = {"removed": removed, "added": added, "changed": changed}
    return out


def files_of(rid: str, snapshot: dict) -> set[str]:
    return {f for f in snapshot["_files"] if f"/{rid}/" in f"/{f}"}


def history_of(rid: str) -> list[AuditEntry]:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.report_id == rid).order_by(AuditEntry.id).all()
    finally:
        db.close()


def get(model, key):
    db = SessionLocal()
    try:
        return db.get(model, key)
    finally:
        db.close()


def client_for(user_id: str) -> TestClient:
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user_id))
        db.commit()
    finally:
        db.close()
    c = TestClient(main.app, base_url=BASE)
    c.cookies.set(SESSION_COOKIE, token)
    return c


# ---------------------------------------------------------------- 0. defaults


def check_defaults() -> None:
    section("0. defaults and dates")
    fresh = config_module.Settings(_env_file=None)
    check(fresh.retention_cleanup == "off", "RETENTION_CLEANUP defaults to off")
    check((fresh.retention_case_years, fresh.retention_public_reporter_years, fresh.retention_disabled_account_years,
           fresh.retention_history_years) == (7, 1, 1, 7), "periods 7 / 1 / 1 / 7 years (the owner's, 29 Nov 2026)")
    check(fresh.retention_max_cases_per_run == 50, "at most 50 of each kind a run")
    compose = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    check("- RETENTION_CLEANUP=${RETENTION_CLEANUP:-off}" in compose,
          "production's compose passes RETENTION_CLEANUP with config.py's default, off")
    for value, want in (("dry_run", "dry_run"), ("dry-run", "dry_run"), ("ON", "on"), ("", "off")):
        check(config_module.Settings(_env_file=None, retention_cleanup=value).retention_cleanup == want,
              f"RETENTION_CLEANUP={value!r} reads as {want}")
    try:
        config_module.Settings(_env_file=None, retention_cleanup="yes")
        check(False, "a typo (yes) stops the app at start-up")
    except Exception:
        check(True, "a typo (yes) stops the app at start-up")
    try:
        config_module.Settings(_env_file=None, retention_case_years=0)
        check(False, "a period of 0 years is refused")
    except Exception:
        check(True, "a period of 0 years is refused")
    leap = datetime(2028, 2, 29, 10, 0)
    check(retention.add_years(leap, 7) == datetime(2035, 3, 1, 10, 0), "29 Feb 2028 + 7 years = 1 Mar 2035 (never a day short)")
    check(retention.add_years(datetime(2027, 3, 1, 10, 0), 7) == datetime(2034, 3, 1, 10, 0), "1 Mar 2027 10:00 + 7 years = 1 Mar 2034 10:00")
    check(retention.is_due(datetime(2027, 3, 1, 10, 0), 7, datetime(2034, 3, 1, 10, 0)), "due on the anniversary itself")
    check(not retention.is_due(datetime(2027, 3, 1, 10, 0), 7, datetime(2034, 3, 1, 9, 59)), "not a minute before")
    check(not retention.is_due(None, 7, NOW), "no date: never due")


# ---------------------------------------------------------------- 1. off is master


def _load_master_cleanup():
    try:
        source = subprocess.run(["git", "-C", str(REPO), "show", f"{MASTER}:apps/bot-service/app/intake/cleanup.py"],
                                capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"git show {MASTER} failed (a full clone is needed): {exc}") from exc
    path = _tmp / "master_cleanup.py"
    path.write_bytes(source)
    spec = importlib.util.spec_from_file_location("master_cleanup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _save_state(where: Path) -> None:
    engine.dispose()
    if where.exists():
        shutil.rmtree(where)
    where.mkdir(parents=True)
    shutil.copy2(DB_FILE, where / "test.db")
    shutil.copytree(STORAGE, where / "storage")


def _restore_state(where: Path) -> None:
    engine.dispose()
    for suffix in ("-wal", "-shm"):
        Path(str(DB_FILE) + suffix).unlink(missing_ok=True)
    shutil.copy2(where / "test.db", DB_FILE)
    shutil.rmtree(STORAGE)
    shutil.copytree(where / "storage", STORAGE)


def build_mixed() -> dict:
    """One of everything the rules look at, every one of them due."""
    old_admin = add_user(name="Old Staff", active=False, disabled_at=years_ago(2))
    ids = {
        "old_case": add_case(signed_at=years_ago(8)),
        "old_public": add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL),
        "held": add_case(signed_at=years_ago(8), hold=True),
        "open": add_case(signed_at=None, status="confirmed", sign_status="Draft", created_at=years_ago(9)),
        "old_user": old_admin,
        "old_history": add_history(created_at=years_ago(8)),
    }
    return ids


def check_off_is_master() -> None:
    section("1. RETENTION_CLEANUP off: byte-identical to master")
    wipe()
    set_mode("off")
    ids = build_mixed()
    before = dump()
    check(retention.run(NOW) is None and retention.run(NOW, force=True) is None, "run() does nothing while off, forced or not")
    check(dump() == before, "... and writes nothing")

    master_cleanup = _load_master_cleanup()
    check("retention" not in master_cleanup.__dict__, f"master's cleanup.py ({MASTER}) has no retention step")
    state = _tmp / "state-off"
    _save_state(state)
    master_result = master_cleanup.sweep(NOW)
    master_after = dump()
    _restore_state(state)
    check(dump() == before, "the copy restored for the second run")
    result = cleanup.sweep(NOW)
    after = dump()
    check(result == master_result, "cleanup.sweep() answers exactly as master's", f"{result} vs {master_result}")
    check("retention" not in result, "... with no retention key")
    check(after == master_after, "every row and every file the same as after master's sweep",
          str(diff(master_after, after))[:600])
    check(get(Report, ids["old_case"]) is not None and get(User, ids["old_user"]).email.startswith("person"),
          "a case signed off 8 years ago and an account disabled 2 years ago are untouched")
    check(get(AppSetting, retention.REPORT_KEY) is None, "no retention report is written")

    admin = add_user(role="admin", name="Admin")
    body = client_for(admin).get(f"/reports/{ids['old_case']}").json()
    check("retention" not in body and "id" in body, "GET /reports/{id} for an admin: no retention key (the answer as before)")
    sub_info = client_for(admin).get(f"/reports/{ids['old_public']}").json().get("public_submission") or {}
    check("personal_removed" not in sub_info and sub_info.get("sender", {}).get("name"),
          "a public case's sender block as before (no personal_removed)")


# ---------------------------------------------------------------- 2/3. rules


def check_rules() -> None:
    section("2. every rule at its boundaries; 3. what is never touched")
    wipe()
    set_mode("dry_run")
    owner = add_user(role="admin", name="Admin Owner")
    c = {
        # Cases: 7 years after sign-off.
        "case_exact": add_case(signed_at=years_ago(7)),
        "case_day_short": add_case(signed_at=years_ago(7) + DAY),
        "case_day_over": add_case(signed_at=years_ago(7) - DAY),
        # Ages from the sign-off, never from creation.
        "created_old_signed_new": add_case(signed_at=years_ago(1) + DAY, created_at=years_ago(12)),
        # Public reporters: 1 year after the case closed (signed off).
        "pub_exact": add_case(signed_at=years_ago(1), channel=public.PUBLIC_CHANNEL),
        "pub_day_short": add_case(signed_at=years_ago(1) + DAY, channel=public.PUBLIC_CHANNEL),
        "pub_day_over": add_case(signed_at=years_ago(1) - DAY, channel=public.PUBLIC_CHANNEL, pin=False),
        # Never touched.
        "held_case": add_case(signed_at=years_ago(9), hold=True),
        "held_pub": add_case(signed_at=years_ago(3), channel=public.PUBLIC_CHANNEL, hold=True),
        "reopened_status": add_case(signed_at=None, status="confirmed", sign_status="Draft", created_at=years_ago(9)),
        "reopened_history": add_case(signed_at=years_ago(9), reopened_after=True),
        "in_progress": add_case(signed_at=years_ago(9)),
        "no_date": add_case(signed_at=None, status="Signed Off", sign_status="Signed Off"),
        # The old status word: never touched, but counted.
        "legacy_status": add_case(signed_at=years_ago(9), status="signed_off"),
        "open_public": add_case(signed_at=None, status="confirmed", sign_status="Draft", channel=public.PUBLIC_CHANNEL),
    }
    db = SessionLocal()
    try:
        db.add(IntakeSession(report_id=c["in_progress"], stage="ready"))
        db.commit()
    finally:
        db.close()
    u = {
        "acct_exact": add_user(active=False, disabled_at=years_ago(1)),
        "acct_day_short": add_user(active=False, disabled_at=years_ago(1) + DAY),
        "acct_day_over": add_user(active=False, disabled_at=years_ago(1) - DAY),
        # Disabled before disabled_at existed: counted from updated_at.
        "acct_legacy_old": add_user(active=False, disabled_at=None, updated_at=years_ago(2)),
        "acct_legacy_new": add_user(active=False, disabled_at=None, updated_at=NOW - DAY * 30),
        "acct_active": add_user(active=True, updated_at=years_ago(5)),
    }
    h = {
        "hist_exact": add_history(created_at=years_ago(7)),
        "hist_day_short": add_history(created_at=years_ago(7) + DAY),
        "hist_day_over": add_history(created_at=years_ago(7) - DAY),
        # Tied to a case still kept: it goes with the case, not before.
        "hist_kept_case": add_history(created_at=years_ago(9), report_id=c["case_day_short"], action="edited", detail=""),
        # Tied to a case already deleted: as one tied to none.
        "hist_gone_case": add_history(created_at=years_ago(8), report_id="gone12345678", action="deleted", detail="SXX0001Z"),
    }
    db = SessionLocal()
    try:
        plan = retention.make_plan(db, NOW)
    finally:
        db.close()
    check(set(plan.cases) == {c["case_exact"], c["case_day_over"]},
          "cases: exactly 7 years and 1 day over are due; 1 day short is not",
          str(plan.cases))
    check(c["created_old_signed_new"] not in plan.cases + plan.reporters,
          "a case created 12 years ago but signed off under a year ago: not due (ages from sign-off)")
    check(set(plan.reporters) == {c["pub_exact"], c["pub_day_over"]},
          "public reporters: exactly 1 year and 1 day over after closing are due; 1 day short is not", str(plan.reporters))
    check(set(plan.accounts) == {u["acct_exact"], u["acct_day_over"], u["acct_legacy_old"]},
          "accounts: exactly 1 year and 1 day over after the disable are due (an older one from updated_at); "
          "1 day short, a recent legacy one and an active one are not", str(plan.accounts))
    check(set(plan.history) == {h["hist_exact"], h["hist_day_over"], h["hist_gone_case"]},
          "history: 7 years and 1 day over, not tied to a kept case, are due; 1 day short and a kept case's are not",
          str(plan.history))
    every_touched = set(plan.cases) | set(plan.reporters)
    check(not every_touched & {c["held_case"], c["held_pub"]}, "held cases (case and public reporter) are left")
    check(plan.held == {"cases": 1, "public_reporters": 1}, "... and counted as held", str(plan.held))
    check(not every_touched & {c["reopened_status"], c["reopened_history"], c["open_public"]},
          "reopened (status, or a history newer than the sign-off) and open cases are left")
    check(c["in_progress"] not in every_touched, "a case with an intake session (in progress) is left")
    check(c["no_date"] not in every_touched and c["legacy_status"] not in every_touched,
          "a sign-off without a readable date, or under the old status word, is left, never guessed")
    check(plan.skipped == {"reopened": 1, "in_progress": 1, "no_sign_off_date": 2, "account_changed": 0},
          "... each counted as skipped",
          str(plan.skipped))
    check((plan.cases_due, plan.reporters_due, plan.accounts_due, plan.history_due) == (2, 2, 3, 3),
          "the due counts", str((plan.cases_due, plan.reporters_due, plan.accounts_due, plan.history_due)))
    check(not retention.case_fields(get(Report, c["case_exact"]), None), "case_fields: nothing for a non-admin")
    fields = retention.case_fields(get(Report, c["pub_exact"]), type("A", (), {"is_admin": True})())["retention"]
    check(fields["hold"] is False and fields["case_due_at"].startswith(str(years_ago(1).replace(year=years_ago(1).year + 7).date()))
          and fields["reporter_due_at"].startswith(str(NOW.date())), "case_fields: the due dates from the sign-off", str(fields))
    _ = owner


# ---------------------------------------------------------------- 4. dry run


def check_dry_run() -> dict:
    section("4. dry run: counts only, nothing else written")
    wipe()
    set_mode("dry_run")
    ids = build_mixed()
    extra_case = add_case(signed_at=years_ago(9))
    before = dump()
    report = retention.run(NOW)
    after = dump()
    changes = diff(before, after)
    check(set(changes) == {"app_settings"} and changes["app_settings"]["added"] == {(retention.REPORT_KEY,)}
          and not changes["app_settings"]["removed"] and not changes["app_settings"]["changed"],
          "the one write is its report (app_settings); every other row and every file the same", str(changes)[:600])
    check(report["mode"] == "dry_run" and report["cases"]["due"] == 2 and report["cases"]["this_run"] == 2,
          "cases: 2 due, 2 in this run", str(report["cases"]))
    check(report["cases"]["files"] == 2 * CASE_FILES and report["cases"]["ai_runs"] == 2
          and report["cases"]["part_observations"] == 2 and report["cases"]["history_entries"] == 4
          and report["cases"]["parts_history_lines"] == 4 and report["cases"]["catalogue_rows"] == 4
          and report["cases"]["ai_accuracy"] == 2, "... and what would go with them", str(report["cases"]))
    check(report["public_reporters"] == {"due": 1, "this_run": 1}, "public reporters: 1", str(report["public_reporters"]))
    check(report["accounts"] == {"due": 1, "this_run": 1}, "accounts: 1", str(report["accounts"]))
    check(report["history"] == {"due": 1, "this_run": 1}, "history entries: 1", str(report["history"]))
    check(report["held"] == {"cases": 1, "public_reporters": 0}, "held: 1 case", str(report["held"]))
    text = json.dumps(report)
    # Said by kind only: the check's own output never repeats a value.
    probes = {"a case or account id": [*ids.values(), extra_case], "a plate": ["SXX"],
              "a reporter's name": ["Reporter Person"], "a phone": ["+659"], "an email or username": ["person", "@example"],
              "a surveyor's name": ["Lim"]}
    kinds_found = sorted(kind for kind, probe in probes.items() if any(isinstance(v, str) and v in text for v in probe))
    check(not kinds_found, "the report holds no id, plate, name, phone or email", "found: " + ", ".join(kinds_found))
    stored = json.loads(get(AppSetting, retention.REPORT_KEY).value)
    check(stored == report, "the stored report is the one returned")
    check(retention.run(NOW + timedelta(hours=6)) is None and dump()["app_settings"] == after["app_settings"],
          "the next sweep the same day doesn't run again")
    return ids


# ---------------------------------------------------------------- 5. on


def check_on() -> None:
    section("5. on: exactly the right rows and files")
    wipe()
    set_mode("on")
    admin = add_user(role="admin", name="Admin")
    old_user = add_user(name="Old Staff", role="admin", active=False, disabled_at=years_ago(2))
    kept_user = add_user(name="Recent Leaver", active=False, disabled_at=NOW - DAY * 100)
    old_case = add_case(signed_at=years_ago(8), owner_id=old_user)
    old_public = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, owner_id=old_user)
    typed_public = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, pin=False)
    held = add_case(signed_at=years_ago(8), hold=True)
    young = add_case(signed_at=years_ago(3))
    old_hist = add_history(created_at=years_ago(8))
    new_hist = add_history(created_at=NOW - DAY)
    db = SessionLocal()
    try:
        old_name = db.get(User, old_user).name
        by_them = AuditEntry(report_id=young, user_id=old_user, user_name=f"{old_name} (@x)", action="edited",
                             created_at=NOW - DAY * 400)
        db.add(by_them)
        db.add(CatalogueJob(report_id=young, payload={}, status="done", requested_by_id=old_user, requested_by=old_name))
        db.flush()
        by_them_id = by_them.id
        create_session(db, db.get(User, old_user))
        db.add(ChatLink(channel="telegram", external_id="777", user_id=old_user))
        db.add(UserAiKey(user_id=old_user, key_enc="x", last4="abcd", fingerprint="f" * 64))
        old_email = db.get(User, old_user).email
        db.add(AccountLink(purpose="reset", token_hash="t1", email=old_email, user_id=old_user, created_by=admin,
                           expires_at=NOW + DAY))
        db.commit()
    finally:
        db.close()
    before = dump()
    report = retention.run(NOW)
    after = dump()
    changes = diff(before, after)

    check(report["mode"] == "on" and report["failed"] == 0, "the run reports no failure", str(report)[:300])
    check(changes["reports"]["removed"] == {(old_case,)} and not changes["reports"]["added"],
          "reports: only the case signed off 8 years ago is deleted")
    check(set(changes["reports"]["changed"]) == {(old_public,), (typed_public,)},
          "... and only the two closed public cases changed", str(changes["reports"]["changed"].keys()))
    for rid, pinned in ((old_public, True), (typed_public, False)):
        cols = changes["reports"]["changed"][(rid,)]
        new_data = json.loads(cols["data"][1])
        old_data = json.loads(cols["data"][0])
        blanked = ("reporter_name", "reporter_contact") + (("location", "description") if pinned else ())
        check(set(cols) == {"data", "ai_draft"} and new_data["reporter_name"] is None and new_data["reporter_contact"] is None
              and {k: v for k, v in new_data.items() if k not in blanked}
              == {k: v for k, v in old_data.items() if k not in blanked}
              and json.loads(cols["ai_draft"][1])["reporter_name"] is None,
              f"  {'pin' if pinned else 'typed'}: its reporter's name and contact blanked in the data and the AI draft; "
              "the rest of the case as it was")
    pinned_data = json.loads(changes["reports"]["changed"][(old_public,)]["data"][1])
    pinned_draft = json.loads(changes["reports"]["changed"][(old_public,)]["ai_draft"][1])
    check(pinned_data["location"] is None and pinned_draft["location"] is None
          and PIN_COORDS not in pinned_data["description"] and "(location pin removed)" in pinned_data["description"]
          and pinned_data["description"].startswith("Rear-ended at the lights near"),
          "  the pin's copies the AI made: the location blanked, the coordinates taken out of the description",
          json.dumps({k: pinned_data[k] for k in ("location", "description")}))
    typed_data = json.loads(changes["reports"]["changed"][(typed_public,)]["data"][1])
    check(typed_data["location"] == "Orchard Road", "  a typed location (no pin shared) stays")
    subs = changes["public_submissions"]
    check(not subs["removed"] and not subs["added"] and set(subs["changed"]) == {(old_public,), (typed_public,)},
          "public_submissions: the two rows kept, changed")
    check(set(subs["changed"][(old_public,)]) == {"submitter_name", "submitter_phone", "when_where"}
          and subs["changed"][(old_public,)]["when_where"][1] is None
          and subs["changed"][(old_public,)]["submitter_name"][1] == ""
          and subs["changed"][(old_public,)]["submitter_phone"][1] == "",
          "  the pin one: name, phone and the location pin blanked (statement, plate, reference kept)",
          str(subs["changed"][(old_public,)]))
    check(set(subs["changed"][(typed_public,)]) == {"submitter_name", "submitter_phone"},
          "  the typed one: name and phone; typed 'when and where' text is not a pin and stays")
    for table in ("ai_runs", "part_observations", "ai_accuracy", "catalogue_jobs", "catalogue_suggestions"):
        removed_rows = changes.get(table, {}).get("removed", set())
        report_ids = {before[table][k]["report_id"] for k in removed_rows}
        # catalogue_jobs: also the anonymised account's look-up, renamed (below).
        renamed = {k for k, cols in changes[table]["changed"].items() if set(cols) == {"requested_by"}}
        check(report_ids == {old_case} and not changes[table]["added"] and set(changes[table]["changed"]) == renamed,
              f"{table}: only the deleted case's", str(report_ids))
    for table in ("past_annex_lines", "past_labour_lines"):
        refs = {before[table][k]["case_ref"] for k in changes[table]["removed"]}
        check(refs == {case_ref(old_case)} and not changes[table]["added"], f"{table}: only the deleted case's learned lines")
    check(set(changes["_files"]["removed"]) == files_of(old_case, before) and len(files_of(old_case, before)) == CASE_FILES
          and not changes["_files"]["added"] and not changes["_files"]["changed"],
          "files: exactly the deleted case's 6 (photos and thumbnails in both month folders, the PDF, the Excel)")
    check(all(files_of(r, after) == files_of(r, before) for r in (old_public, typed_public, held, young)),
          "  every other case's files still there")

    audit_changes = changes["audit_log"]
    removed_entries = {k: before["audit_log"][k] for k in audit_changes["removed"]}
    check(set(audit_changes["changed"]) == {(by_them_id,)}
          and audit_changes["changed"][(by_them_id,)] == {"user_name": (f"{old_name} (@x)", f"Deleted user #{old_user}")},
          "history: the anonymised account's own entries now name it 'Deleted user #id' (nothing else changed)",
          str(audit_changes["changed"]))
    jobs = changes["catalogue_jobs"]["changed"]
    check(len(jobs) == 1 and next(iter(jobs.values())) == {"requested_by": (old_name, f"Deleted user #{old_user}")},
          "  and the catalogue look-up it asked for", str(jobs))
    check({e["report_id"] for e in removed_entries.values()} == {old_case, None}
          and sum(1 for e in removed_entries.values() if e["report_id"] == old_case) == 2
          and (old_hist,) in audit_changes["removed"] and (new_hist,) not in audit_changes["removed"],
          "history: the deleted case's own entries and the old case-less one go; a recent one stays")
    added = [after["audit_log"][k] for k in audit_changes["added"]]
    by_action = {}
    for e in added:
        by_action.setdefault(e["action"], []).append(e)
    check(sorted(by_action) == sorted(retention.ACTIONS.values()), "one entry for each kind of action", str(sorted(by_action)))
    case_entry = by_action["retention_deleted"][0]
    check(len(by_action["retention_deleted"]) == 1 and case_entry["report_id"] == old_case and case_entry["user_id"] is None
          and case_entry["user_name"] == "" and f"{CASE_FILES} file(s)" in case_entry["detail"]
          and "1 AI run(s)" in case_entry["detail"] and "2 history" in case_entry["detail"],
          "  the case's: its id, no account, the counts", case_entry["detail"])
    reporter_entries = by_action["retention_reporter_removed"]
    check({e["report_id"] for e in reporter_entries} == {old_public, typed_public}
          and all("field(s)" in e["detail"] for e in reporter_entries), "  each public case's: its id and a count")
    account_entry = by_action["retention_account_anonymised"][0]
    check(len(by_action["retention_account_anonymised"]) == 1 and account_entry["report_id"] is None
          and f"#{old_user}" in account_entry["detail"], "  the account's: its random id only", account_entry["detail"])
    check(by_action["retention_history_removed"][0]["detail"].startswith("1 history"), "  the history's: a count")
    leaks = [e["detail"] for e in added if any(s in e["detail"] for s in ("SXX", "Reporter Person", "+659", "@example", "Lim", old_email))]
    check(not leaks, "no entry holds a plate, a name, a phone or an email", str(leaks))

    users = changes["users"]
    check(set(users["changed"]) == {(old_user,)} and not users["removed"] and not users["added"],
          "users: only the account disabled 2 years ago changed (the row kept)")
    row = get(User, old_user)
    check(row.email == f"deleted user #{old_user}" and row.name == f"Deleted user #{old_user}" and row.active is False
          and row.password_hash == "!" and row.license_number == "" and row.qualifications == "" and row.firm_name == ""
          and not row.may_sign_off and row.last_login_at is None and row.username == f"deleted-{old_user}"
          and row.role == "user" and row.anonymised_at is not None,
          "  anonymised: 'deleted user #id', no password, no profile, no ticks, no admin role, anonymised_at set")
    for table in ("auth_sessions", "chat_links", "user_ai_keys", "account_links"):
        gone = {before[table][k].get("user_id") for k in changes[table]["removed"]}
        check(gone == {old_user} and not changes[table]["added"], f"  its {table} deleted")
    check(get(User, kept_user).email.startswith("person"), "an account disabled 100 days ago is untouched")
    check(get(Report, old_public).owner_id == old_user, "their cases are still theirs (owner kept)")
    check(get(Report, held) is not None and get(Report, young) is not None, "the held case and a 3-year-old case stay")

    again_before = dump()
    second = retention.run(NOW + timedelta(days=1))
    check(second["cases"]["due"] == 0 and second["public_reporters"]["due"] == 0 and second["accounts"]["due"] == 0
          and second["history"]["due"] == 0, "the next day: nothing left due (blanking and anonymising are not repeated)",
          str(second)[:300])
    check(set(diff(again_before, dump())) == {"app_settings"}, "... and nothing changed but the report")


# ---------------------------------------------------------------- 6. cap


def check_cap() -> None:
    section("6. the per-run cap, oldest first")
    wipe()
    set_mode("on")
    cap_before = settings.retention_max_cases_per_run
    settings.retention_max_cases_per_run = 2
    try:
        oldest = add_case(signed_at=years_ago(10), files=False)
        middle = add_case(signed_at=years_ago(9), files=False)
        newest = add_case(signed_at=years_ago(8), files=False)
        users = [add_user(active=False, disabled_at=years_ago(y)) for y in (4, 3, 2)]
        report = retention.run(NOW)
        check(report["cases"] == {**report["cases"], "due": 3, "this_run": 2}, "3 cases due, 2 deleted", str(report["cases"]))
        check(get(Report, oldest) is None and get(Report, middle) is None and get(Report, newest) is not None,
              "the two oldest sign-offs go first")
        check(report["accounts"] == {"due": 3, "this_run": 2}
              and [retention.is_anonymised(get(User, u)) for u in users] == [True, True, False],
              "accounts: the same cap, the longest disabled first")
        report = retention.run(NOW + DAY)
        check(report["cases"]["this_run"] == 1 and get(Report, newest) is None
              and retention.is_anonymised(get(User, users[2])), "the rest on the next day's run")
    finally:
        settings.retention_max_cases_per_run = cap_before
    settings.retention_max_history_per_run, hist_before = 3, settings.retention_max_history_per_run
    try:
        for _ in range(5):
            add_history(created_at=years_ago(8))
        report = retention.run(NOW + DAY * 2)
        check(report["history"] == {"due": 5, "this_run": 3}, "history entries: their own cap", str(report["history"]))
    finally:
        settings.retention_max_history_per_run = hist_before


# ---------------------------------------------------------------- 7. re-check


def check_recheck() -> None:
    section("7. checked again in its own transaction")
    wipe()
    set_mode("on")
    reopened = add_case(signed_at=years_ago(8), files=False)
    held_later = add_case(signed_at=years_ago(8), files=False)
    public_reopened = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, files=False)
    busy_later = add_case(signed_at=years_ago(8), files=False)
    enabled = add_user(active=False, disabled_at=years_ago(2))
    db = SessionLocal()
    try:
        plan = retention.make_plan(db, NOW)
    finally:
        db.close()
    check(set(plan.cases) == {reopened, held_later, busy_later} and plan.reporters == [public_reopened]
          and plan.accounts == [enabled], "the plan has them all")
    db = SessionLocal()
    try:
        for rid in (reopened, public_reopened):
            r = db.get(Report, rid)
            r.status = "confirmed"
            r.data = {**r.data, "sign_off": {**r.data["sign_off"], "status": "Draft"}}
        db.get(Report, held_later).retention_hold = True
        # An intake session that appeared after the plan (being worked on).
        db.add(IntakeSession(report_id=busy_later, stage="ready"))
        db.get(User, enabled).active = True
        db.commit()
    finally:
        db.close()
    before = dump()
    done, failed = retention._act(plan, NOW)
    check(failed == 0 and done["cases"] == [] and done["public_reporters"] == 0 and done["accounts"] == 0,
          "a reopen, a hold, an intake session and an enable after the plan win: nothing done", str(done))
    check(diff(before, dump()) == {}, "... and nothing written")


# ---------------------------------------------------------------- 8. once a day, own try


def check_schedule() -> None:
    section("8. once a day; a mode change runs at once; its own try in the sweep")
    wipe()
    set_mode("dry_run")
    first = retention.run(NOW)
    check(first is not None, "the first dry run runs")
    check(retention.run(NOW + timedelta(hours=23)) is None, "23 hours later: not again")
    check(retention.run(NOW + timedelta(hours=24)) is not None, "24 hours later: again")
    set_mode("on")
    check(retention.run(NOW + timedelta(hours=25)) is not None, "dry_run -> on: runs at once")
    set_mode("dry_run")
    result = cleanup.sweep(NOW + timedelta(hours=26))
    check(isinstance(result.get("retention"), dict) and result["retention"]["mode"] == "dry_run",
          "cleanup.sweep() runs it (on -> dry_run) and says what it found")
    check(cleanup.sweep(NOW + timedelta(hours=27))["retention"] is None, "the next sweep: retention None (not due)")

    real_run = retention.run

    def broken(*_a, **_kw):
        raise RuntimeError("boom")

    retention.run = broken
    try:
        result = cleanup.sweep(NOW + timedelta(days=3))
        check(result["retention"] is None and "drafts" in result and "part_observations" in result,
              "a failure in it is logged; the other sweeps' answer is all there")
    finally:
        retention.run = real_run

    # A failing step is logged by its kind only: a database error's message
    # quotes the statement's values (a name, a phone), never the log's.
    wipe()
    set_mode("on")
    add_case(signed_at=years_ago(8), files=False)
    lines: list[str] = []

    class Catch(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage() + (self.formatter.formatException(record.exc_info) if record.exc_info else ""))

    catch = Catch()
    catch.setFormatter(logging.Formatter())
    logging.getLogger("app.reports.retention").addHandler(catch)
    real_delete = retention.delete_case

    quoted = "UPDATE reports SET data='Reporter Person SECRET, +6591234567'"

    def leaky(*_a, **_kw):
        raise RuntimeError(quoted)  # as a database error quotes its values

    retention.delete_case = leaky
    try:
        report = retention.run(NOW + timedelta(days=5), force=True)
    finally:
        retention.delete_case = real_delete
        logging.getLogger("app.reports.retention").removeHandler(catch)
    failures = [line for line in lines if line.startswith("Retention: ")]
    check(report["failed"] == 1 and report["cases"]["this_run"] == 0 and failures
          and all("RuntimeError" in line and "SECRET" not in line and "+659" not in line for line in failures),
          "a failed item: counted, logged as 'RuntimeError' with where, never the values", str(failures)[:300])
    check(not any("SECRET" in line or "+659" in line for line in lines), "... nor in the run's summary line")


# ---------------------------------------------------------------- 9. accounts


def check_accounts() -> None:
    section("9. anonymised accounts, and when an account was disabled")
    wipe()
    set_mode("on")
    admin = add_user(role="admin", name="Admin")
    target = add_user(name="Leaving Soon")
    ac = client_for(admin)
    r = ac.patch(f"/users/{target}", json={"active": False})
    check(r.status_code == 200, "an admin disables an account", r.text[:200])
    disabled_at = get(User, target).disabled_at
    check(disabled_at is not None and abs((retention.naive_utc(disabled_at) - retention.naive_utc(utc_now())).total_seconds()) < 60,
          "disabled_at is recorded at the disable")
    r = ac.patch(f"/users/{target}", json={"active": True})
    check(r.status_code == 200 and get(User, target).disabled_at is None, "enabling it again clears it")
    ac.patch(f"/users/{target}", json={"active": False})
    db = SessionLocal()
    try:
        # Disabled 2 years ago (its enables and disables in the history with
        # it), and not written to since.
        db.get(User, target).disabled_at = db.get(User, target).updated_at = years_ago(2)
        db.query(AuditEntry).filter(AuditEntry.action.in_(("user_disabled", "user_enabled"))).update(
            {"created_at": years_ago(2)}, synchronize_session=False)
        db.commit()
    finally:
        db.close()
    case_id = add_case(signed_at=years_ago(3), owner_id=target, files=False)
    before = get(User, target)
    check(verify_password(PASSWORD, before.password_hash), "  (it has a real password before)")
    retention.run(NOW, force=True)
    row = get(User, target)
    check(retention.is_anonymised(row), "a year on, the clean-up anonymises it")
    check(row.password_hash == "!" and not verify_password(PASSWORD, row.password_hash), "its password is gone")
    # Even enabled behind the API's back (master can, after a rollback:
    # review L7), nothing signs in with its old email or username, or what
    # it is called now, with the password it had.
    with engine.begin() as conn:
        conn.execute(User.__table__.update().where(User.__table__.c.id == target).values(active=True))
    try:
        anyone = TestClient(main.app, base_url=BASE)
        codes = [anyone.post("/auth/login", json={"email": who, "password": PASSWORD}).status_code
                 for who in (before.email, before.username, row.username, row.email)]
    finally:
        with engine.begin() as conn:
            conn.execute(User.__table__.update().where(User.__table__.c.id == target).values(active=False))
    check(all(c in (401, 422) for c in codes), "no sign-in with its old email, old username, new username or new "
          "email and its real password, even enabled")
    r = ac.patch(f"/users/{target}", json={"active": True})
    check(r.status_code == 409 and r.json().get("code") == "account_anonymised" and not get(User, target).active,
          "PATCH to enable it: 409 account_anonymised, still disabled", r.text[:200])
    r = ac.patch(f"/users/{target}", json={"email": "back@example.com"})
    check(r.status_code == 409 and get(User, target).email == row.email, "PATCH of its email: refused too")
    r = ac.post(f"/users/{target}/reset-password")
    check(r.status_code == 409 and get(User, target).password_hash == "!", "no password reset: 409")
    body = ac.get(f"/reports/{case_id}").json()
    check((body.get("owner") or {}).get("id") == target and "Deleted user" in json.dumps(body.get("owner")),
          "the case is still theirs, shown as 'Deleted user #id'", json.dumps(body.get("owner"))[:200])
    users = ac.get("/users").json()
    shown = next(u for u in users if u["id"] == target)
    check(shown["email"] == f"deleted user #{target}" and shown["name"] == f"Deleted user #{target}",
          "the Users list shows 'deleted user #id'")
    r = ac.post(f"/users/{target}/reset-link", json={})
    check(r.status_code == 409 and r.json().get("code") == "account_anonymised", "no reset link either: 409", r.text[:200])

    # The race: the clean-up anonymises an account between an admin's read
    # of it and the write (PATCH enable, with the old email).
    other = add_user(active=False, disabled_at=years_ago(2))
    db = SessionLocal()
    try:
        stale = db.get(User, other)
        check(retention.anonymise_account(other, NOW), "  (the clean-up anonymises it meanwhile)")
        stale.active = True
        stale.email = "revived@example.com"
        db.flush()
        try:
            auth_api.anonymised_meanwhile(db, stale)
            check(False, "the write under the lock sees it: 409")
        except ApiError as exc:
            check(exc.status_code == 409, "the write under the lock sees it: 409")
    finally:
        db.close()
    row = get(User, other)
    check(not row.active and row.email == f"deleted user #{other}" and retention.is_anonymised(row),
          "... rolled back: still disabled and anonymised")

    legacy = add_user(active=False, disabled_at=None, updated_at=years_ago(3))
    active_one = add_user(active=True, disabled_at=None)
    init_db()
    check(retention.naive_utc(get(User, legacy).disabled_at) == years_ago(3) and get(User, active_one).disabled_at is None,
          "start-up: an account disabled before disabled_at existed gets its last change as the date (an active one none)")


# ---------------------------------------------------------------- 10. admin API


def check_api() -> None:
    section("10. the admin API")
    wipe()
    set_mode("dry_run")
    admin = add_user(role="admin", name="Admin")
    staff = add_user(role="user", name="Staff")
    case_id = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, owner_id=staff, files=False)
    draft = gen_id()
    db = SessionLocal()
    try:
        db.add(Report(id=draft, status="intake", channel="dashboard", reporter_chat_id="1", data={}, photo_paths=[], owner_id=staff))
        db.commit()
    finally:
        db.close()
    ac, sc = client_for(admin), client_for(staff)
    r = ac.get("/admin/retention")
    body = r.json()
    check(r.status_code == 200 and body["mode"] == "dry_run" and body["periods"] == retention.periods()
          and body["max_per_run"] == 50 and body["last_run"] is None, "GET /admin/retention: mode, periods, cap, no run yet",
          r.text[:300])
    check(sc.get("/admin/retention").status_code == 403, "... 403 for anyone else")
    retention.run(NOW)
    check(ac.get("/admin/retention").json()["last_run"]["public_reporters"]["due"] == 1, "... then the last run's counts")

    detail = ac.get(f"/reports/{case_id}").json()
    check(detail.get("retention", {}).get("hold") is False and detail["retention"]["mode"] == "dry_run"
          and detail["retention"]["reporter_due_at"], "GET /reports/{id}: the retention block for an admin", str(detail.get("retention")))
    check("retention" not in sc.get(f"/reports/{case_id}").json(), "... not for staff")
    check(sc.put(f"/reports/{case_id}/retention-hold", json={"hold": True}).status_code == 403, "PUT hold: 403 for staff")
    check(ac.put("/reports/nosuchcase12/retention-hold", json={"hold": True}).status_code == 404, "... 404 for no case")
    r = ac.put(f"/reports/{draft}/retention-hold", json={"hold": True})
    check(r.status_code == 409 and r.json().get("code") == "retention_hold_draft", "... 409 for a draft")
    r = ac.put(f"/reports/{case_id}/retention-hold", json={"hold": True})
    check(r.status_code == 200 and r.json()["retention"]["hold"] is True and get(Report, case_id).retention_hold is True,
          "an admin holds the case", r.text[:200])
    ac.put(f"/reports/{case_id}/retention-hold", json={"hold": True})
    actions = [e.action for e in history_of(case_id)]
    check(actions.count("retention_hold_on") == 1, "one history entry (a repeat changes nothing)", str(actions))
    db = SessionLocal()
    try:
        plan = retention.make_plan(db, NOW)
    finally:
        db.close()
    check(case_id not in plan.reporters and plan.held["public_reporters"] == 1, "a held case is left by the clean-up")
    r = ac.put(f"/reports/{case_id}/retention-hold", json={"hold": False})
    check(r.status_code == 200 and not get(Report, case_id).retention_hold
          and [e.action for e in history_of(case_id)][-1] == "retention_hold_off", "lifting the hold, in the history too")

    set_mode("on")
    retention.run(NOW, force=True)
    sub = ac.get(f"/reports/{case_id}").json()["public_submission"]
    check(sub.get("personal_removed") is True and sub["sender"]["name"] == "" and sub["sender"]["phone"] == ""
          and sub["when_where"] is None and sub["statement"], "after blanking: personal_removed, the statement kept",
          json.dumps(sub)[:300])
    other = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, files=False)
    retention.run(NOW + DAY, force=True)
    inbox = ac.get(f"/inbox/{case_id}").json()
    check(inbox.get("same_sender") == [], "two blanked reports are not 'the same sender' (an empty phone matches no one)",
          str(inbox.get("same_sender")))
    _ = other


# ---------------------------------------------------------------- 11. privacy text


def _sent_form():
    return public.Form(telegram_user_id="4242", name="Tan Ah Kow", role="driver", phone="+6591234567",
                       statement="A car hit mine from behind.", consent_at=utc_now())


def check_privacy_text() -> None:
    section("11. the privacy notice states the periods while the clean-up is on")
    anyone = TestClient(main.app, base_url=BASE)
    set_mode("off")
    off_text = telegram_public._consent_text(False)
    check("location pin" not in off_text and public.consent_version() == public.CONSENT_VERSION == "2026-12-12"
          and public._cleaned(_sent_form())["consent_version"] == "2026-12-12",
          "off: the consent text and the version saved as before (no period promised while nothing is deleted)")
    check(set(anyone.get("/privacy/contact").json()) == {"dpo_contact", "public_contact_phone"},
          "off: GET /privacy/contact as before")
    set_mode("dry_run")
    check(telegram_public._consent_text(False) == off_text and public.consent_version() == "2026-12-12"
          and "retention" not in anyone.get("/privacy/contact").json(), "dry run: the same (it only counts)")
    set_mode("on")
    try:
        text = telegram_public._consent_text(False)
        check("name, phone number and location pin for 1 year" in text and "7 years after the case is signed off" in text,
              "on: the bot's consent says name, phone and pin go 1 year after closing; the case 7 years after sign-off")
        check("We keep them longer only while the case is reopened or held for a claim or dispute, or if our "
              "records don't show when it was closed." in text,
              "... and when they are kept longer (reopened, held, no closing date: the clean-up's exceptions)")
        check(text.replace(telegram_public.retention_line(), "") == off_text and len(text) < 4096,
              "... that line is the only change, within one Telegram message")
        check(public.consent_version() == public.CONSENT_VERSION_RETENTION == "2026-12-12-retention"
              and public._cleaned(_sent_form())["consent_version"] == "2026-12-12-retention",
              "... with a new consent version, saved with the report")
        check(anyone.get("/privacy/contact").json().get("retention") == retention.periods(),
              "on: GET /privacy/contact sends the periods for /privacy")
        before = settings.retention_public_reporter_years, settings.retention_case_years
        settings.retention_public_reporter_years, settings.retention_case_years = 2, 10
        try:
            changed = telegram_public._consent_text(False)
            check("for 2 years" in changed and "10 years after" in changed, "the wording follows config.py's periods")
        finally:
            settings.retention_public_reporter_years, settings.retention_case_years = before
    finally:
        set_mode("off")
    page = " ".join((REPO / "apps" / "dashboard" / "app" / "privacy" / "page.tsx").read_text(encoding="utf-8").split())
    check("const kept = contact.retention;" in page and "{kept ? (" in page
          and "we keep your name, phone number and location pin for{\" \"} {years(kept.public_reporter_years)}" in page
          and "{years(kept.case_years)} after the case is signed off" in page
          and "it is kept like our other case files, with your name, phone number and what you wrote." in page,
          "the dashboard's /privacy states the public reporter periods when the API sends them, the old text otherwise")
    check("{years(kept.disabled_account_years)} after an account was last disabled" in page
          and "another account has the same name" in page
          and "in place of them and of its Telegram, unless that email address or username now belongs to someone else"
          in page and "an email address or username it once used belongs to another account now" in page,
          "... and for disabled accounts (from the last disable), with what stays (review L1: an address or username "
          "someone else has now)")
    check(page.count("reopened or held for a claim or dispute") == 2 and "if our records don&apos;t show when it was closed"
          in page and "keep the name, licence and signature as printed" in page,
          "... with the exceptions: reopened, held, no closing date; what a signed report printed")


# ---------------------------------------------------------------- 12. reopen races (review M1)


def files_for(rid: str) -> list[str]:
    out = []
    for p in STORAGE.rglob("*"):
        rel = str(p.relative_to(STORAGE)).replace("\\", "/")
        if p.is_file() and f"/{rid}/" in "/" + rel:
            out.append(rel)
    return sorted(out)


def _quiet_client(user_id: str) -> TestClient:
    """client_for, answering a server error with a 500 rather than raising."""
    quiet = TestClient(main.app, base_url=BASE, raise_server_exceptions=False)
    quiet.cookies = client_for(user_id).cookies
    return quiet


def check_reopen_races() -> None:
    section("12. a reopen whose render overlaps the clean-up: what the clean-up did stands")
    wipe()
    set_mode("on")
    admin = add_user(role="admin", name="Admin")
    rid = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, owner_id=admin, files=False)
    real = main._render_after_change
    seen = {}

    def render_while_blanking(user, r, what):
        # The daily run blanks the reporter while Chromium renders the reopen.
        seen["blanked"] = retention.blank_reporter(rid, NOW)
        return r.pdf_path

    main._render_after_change = render_while_blanking
    try:
        resp = _quiet_client(admin).post(f"/reports/{rid}/reopen")
    finally:
        main._render_after_change = real
    r = get(Report, rid)
    check(seen.get("blanked") and resp.status_code == 200 and r.status == "confirmed"
          and r.data["sign_off"]["status"] == "Draft", "the reopen goes through", f"{resp.status_code} {resp.text[:200]}")
    check(r.data.get("reporter_name") is None and r.data.get("reporter_contact") is None and r.data.get("location") is None
          and PIN_COORDS not in json.dumps(r.data) and r.data["vehicle_info"]["plate_number"].startswith("SXX"),
          "... and the reporter blanked during its render stays blanked: not written back from the copy it read first",
          json.dumps({k: r.data.get(k) for k in ("reporter_name", "reporter_contact", "location")}))
    check([e.action for e in history_of(rid)][-2:] == ["retention_reporter_removed", "reopened"],
          "... both in the history", str([e.action for e in history_of(rid)]))

    rid = add_case(signed_at=years_ago(8), owner_id=admin)

    def render_while_deleting(user, r, what):
        seen["deleted"] = retention.delete_case(rid, NOW)
        path = report_pdf_path(r.id)  # this month's folder, as a render writes it
        _fake_render({}, [], path)
        return path

    main._render_after_change = render_while_deleting
    try:
        resp = _quiet_client(admin).post(f"/reports/{rid}/reopen")
    finally:
        main._render_after_change = real
    check(seen.get("deleted") and resp.status_code == 404, "a reopen of a case deleted during its render: 404, not 500",
          f"{resp.status_code} {resp.text[:200]}")
    check(get(Report, rid) is None and not files_for(rid),
          "... and the PDF it had just rendered goes with its folder: nothing of the case left on disk", str(files_for(rid)))
    check([e.action for e in history_of(rid)] == ["retention_deleted"], "... no 'reopened' entry for the gone case",
          str([e.action for e in history_of(rid)]))


# ---------------------------------------------------------------- 13. leftovers and the write lock (L1, L3)


def _write_locked() -> bool:
    """Whether another connection holds SQLite's write lock now."""
    con = sqlite3.connect(str(DB_FILE), timeout=0)
    try:
        con.execute("BEGIN IMMEDIATE")
        con.rollback()
        return False
    except sqlite3.OperationalError:
        return True
    finally:
        con.close()


def check_leftovers() -> None:
    section("13. what an overlapping download leaves is swept; files never under the write lock")
    wipe()
    set_mode("on")
    admin = add_user(role="admin", name="Admin")
    rid = add_case(signed_at=years_ago(8), owner_id=admin, files=False)
    keep = add_case(signed_at=years_ago(3))
    from app.rendering import xlsx_export
    real_xlsx = xlsx_export.render_xlsx

    def render_while_deleting(data, out, report_id=None, **_kw):
        retention.delete_case(rid, NOW)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"xlsx with the plate")

    xlsx_export.render_xlsx = render_while_deleting
    try:
        _quiet_client(admin).get(f"/reports/{rid}/download.xlsx")
    finally:
        xlsx_export.render_xlsx = real_xlsx
    check(get(Report, rid) is None and files_for(rid) and "exported" in [e.action for e in history_of(rid)],
          "  (an Excel download overlapping the deletion leaves its file and an 'exported' entry)",
          f"{files_for(rid)} {[e.action for e in history_of(rid)]}")
    # Not this module's to sweep: a folder of a case it never deleted, and
    # one of a case it deleted longer ago than the sweep looks.
    stranger = STORAGE / "incidents" / "2027" / "05" / "orphan123456"
    stranger.mkdir(parents=True)
    (stranger / "report_v1.pdf").write_bytes(b"%PDF")
    old = STORAGE / "incidents" / "2027" / "05" / "oldgone12345"
    old.mkdir(parents=True)
    (old / "report_v1.pdf").write_bytes(b"%PDF")
    add_history(created_at=NOW - DAY * (retention.LEFTOVER_DAYS + 1), report_id="oldgone12345",
                action=retention.ACTIONS["case"], detail="Deleted")
    report = retention.run(NOW + DAY, force=True)
    check(report["failed"] == 0 and not files_for(rid), "the next run's sweep removes the deleted case's left-over file",
          str(files_for(rid)))
    check([e.action for e in history_of(rid)] == ["retention_deleted"], "... and the history entry written after the delete",
          str([e.action for e in history_of(rid)]))
    check(len(files_for(keep)) == CASE_FILES and (stranger / "report_v1.pdf").exists() and (old / "report_v1.pdf").exists(),
          "... never a kept case's files, a folder it didn't delete, or one from before its last "
          f"{retention.LEFTOVER_DAYS} days")

    # The write lock: held for the rows only.
    rid = add_case(signed_at=years_ago(8))
    seen: list[tuple[str, bool]] = []
    real_count, real_remove = retention._case_files, retention.remove_case_files

    def counting(report_id):
        seen.append(("count", _write_locked()))
        return real_count(report_id)

    def removing(report_id):
        seen.append(("remove", _write_locked()))
        return real_remove(report_id)

    retention._case_files, retention.remove_case_files = counting, removing
    try:
        counts = retention.delete_case(rid, NOW)
    finally:
        retention._case_files, retention.remove_case_files = real_count, real_remove
    check(counts and counts["files"] == CASE_FILES and counts["folders_left"] == 0 and not files_for(rid)
          and seen == [("count", False), ("remove", False)],
          "files counted before SQLite's write lock and removed after the commit, never under it", f"{seen} {counts}")

    # A folder that won't go: the rows are deleted, the run counts one
    # failure (by its kind, no path), the next run's sweep removes it.
    rid = add_case(signed_at=years_ago(8))
    lines: list[str] = []

    class Catch(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    catch = Catch()
    logging.getLogger("app.reports.retention").addHandler(catch)

    def stuck(path, *_a, **_kw):
        raise PermissionError(f"in use: {path}")

    retention.shutil = SimpleNamespace(rmtree=stuck)
    try:
        report = retention.run(NOW + DAY * 2, force=True)
    finally:
        retention.shutil = shutil
        logging.getLogger("app.reports.retention").removeHandler(catch)
    failures = [line for line in lines if line.startswith("Retention: removing")]
    check(report["failed"] == 1 and report["cases"]["this_run"] == 1 and get(Report, rid) is None and files_for(rid)
          and failures and all("PermissionError" in line and rid not in line for line in failures),
          "a folder that won't go: the case's rows deleted, one failure counted and logged by its kind (no path)",
          f"{report['failed']} {failures[:1]}")
    report = retention.run(NOW + DAY * 3, force=True)
    check(report["failed"] == 0 and not files_for(rid), "... the next run's sweep removes it", str(files_for(rid)))

    # A case the clean-up deleted yesterday whose row is back (restored
    # from a backup): the sweep leaves its folders and its history alone.
    back = add_case(signed_at=years_ago(3))
    add_history(created_at=NOW + DAY * 3, report_id=back, action=retention.ACTIONS["case"], detail="Deleted")
    entries = [(e.id, e.action) for e in history_of(back)]
    report = retention.run(NOW + DAY * 4, force=True)
    check(report["failed"] == 0 and len(files_for(back)) == CASE_FILES and [(e.id, e.action) for e in history_of(back)]
          == entries and len(entries) >= 3, "a deleted case whose row is back: its files and history untouched by the sweep",
          f"{len(files_for(back))} files, {len(history_of(back))} entries")


# ---------------------------------------------------------------- 14. an account's traces (M2)


def check_account_traces() -> None:
    section("14. anonymised: no email, username, name or Telegram left in the history or the case data")
    wipe()
    set_mode("on")
    admin = add_user(role="admin", name="Admin")
    leaver = add_user(name="Ada Leaver", active=False, disabled_at=years_ago(2))
    other = add_user(name="Bob Other")
    # Someone else is called what the leaver used to be called.
    namesake = add_user(name="Namesake")
    db = SessionLocal()
    try:
        db.get(User, namesake).name = "Ada Old"
        db.commit()
    finally:
        db.close()
    lv, ot = get(User, leaver), get(User, other)
    email, uname, name = lv.email, lv.username, lv.name
    anon_email, anon_name = f"deleted user #{leaver}", f"Deleted user #{leaver}"
    old_email = "ada.old@example.com"
    rid = add_case(signed_at=years_ago(3), owner_id=leaver, files=False)
    other_case = add_case(signed_at=years_ago(3), owner_id=other, files=False)
    db = SessionLocal()
    try:
        r = db.get(Report, rid)
        data = copy.deepcopy(r.data)
        data["sign_off"].update(signed_by_user_id=leaver, signed_by_email=email, signed_by_username=uname,
                                surveyor_name=name, license_number="LIC-1234", signature_data_url="data:image/png;base64,AA")
        data["checked"] = {"plate_number": {"by": f"{name} (@{uname})", "by_id": leaver, "at": "2027-01-01T00:00:00Z"},
                           "make": {"by": ot.name, "by_id": other, "at": "2027-01-01T00:00:00Z"}}
        r.data = data
        rows = {
            # Its own: each comes out as the last value.
            "signed_off": (rid, leaver, "signed_off", f"{email}; no items open", f"{anon_email}; no items open"),
            "disabled": (None, admin, "user_disabled", f"{email}; 2 open cases: Assigned to {ot.name} (@{ot.username})",
                         f"{anon_email}; 2 open cases: Assigned to {ot.name} (@{ot.username})"),
            "profile": (None, leaver, "profile_updated", f"{email}: username: 'ada_old' -> '{uname}'; name: 'Ada Old' -> "
                        f"'{name}'; license_number: '' -> 'LIC-1234'", f"{anon_email}: username changed; name changed; "
                        "license_number changed"),
            "email_change": (None, admin, "user_updated", f"{email}: email: '{old_email}' -> '{email}'; role: 'admin' -> "
                             "'user'", f"{anon_email}: email changed; role: 'admin' -> 'user'"),
            "old_email": (None, None, "account_locked", old_email.upper(), anon_email),
            "telegram": (None, leaver, "telegram_linked", f"{email}: Telegram @ada_tg · Ada T, id 777001",
                         f"{anon_email}: {retention.TELEGRAM_REMOVED}"),
            "assigned": (other_case, admin, "assigned", f"Assigned to {name} (@{uname})", f"Assigned to {anon_name}"),
            "assigned_old": (other_case, admin, "assigned", "Assigned to Ada Old (@ada_old)", f"Assigned to {anon_name}"),
            "inbox": (other_case, admin, "assigned", f"Assigned to {name} (@{uname}) from the public inbox · TG-270301-0001",
                      f"Assigned to {anon_name} from the public inbox · TG-270301-0001"),
            "invited": (None, other, "invite_accepted", f"{ot.email} (user), invited by {name}",
                        f"{ot.email} (user), invited by {anon_name}"),
            "assigned_plain": (other_case, admin, "assigned", f"Assigned to {name}", f"Assigned to {anon_name}"),
            "assigned_plain_inbox": (other_case, admin, "assigned", f"Assigned to {name} from the public inbox · TG-1",
                                     f"Assigned to {anon_name} from the public inbox · TG-1"),
            "company_key": (None, admin, "ai_key_refused", f"company key ...1234 is @{uname}'s own key",
                            f"company key ...1234 is {anon_name}'s own key"),
            "own_key": (None, other, "ai_key_refused", f"key ...5678 is another account's key (@{uname})",
                        f"key ...5678 is another account's key ({anon_name})"),
            "long": (None, admin, "user_disabled", f"{email}; " + "z" * 600, f"{anon_email}; " + "z" * 600),
            # Other people's: as they were.
            "longer_email": (None, admin, "user_updated", f"x{email}: role: 'user' -> 'admin'", None),
            "theirs": (other_case, admin, "assigned", f"Assigned to {ot.name} (@{ot.username})", None),
            "their_telegram": (None, other, "telegram_linked", f"{ot.email}: Telegram @ada_tg2 · Someone, id 888", None),
            # A name another account has now, without a username: whose it is can't be told.
            "namesake": (other_case, admin, "assigned", "Assigned to Ada Old", None),
        }
        ids = {}
        for key, (report_id, by, action, detail, _) in rows.items():
            e = AuditEntry(report_id=report_id, user_id=by, user_name="Ada Leaver (@x)" if by == leaver else "Admin",
                           action=action, detail=detail, created_at=years_ago(2))
            db.add(e)
            db.flush()
            ids[key] = e.id
        db.add(ChatLinkCode(user_id=leaver, code_hash="h" * 64, expires_at=NOW + DAY))
        db.add(AccountLink(purpose="invite", token_hash="t-inv", email="newbie@example.com", user_id=None, created_by=leaver,
                           created_by_name=name, expires_at=NOW + DAY))
        db.add(AccountLink(purpose="reset", token_hash="t-old", email=old_email, user_id=leaver, created_by=admin,
                           expires_at=NOW + DAY))
        job = CatalogueJob(report_id=other_case, payload={}, status="done")
        db.add(job)
        db.flush()
        db.add(CatalogueSuggestion(report_id=other_case, job_id=job.id, source_part="Bonnet", decided_by_id=leaver,
                                   decided_by=name))
        db.commit()
    finally:
        db.close()

    report = retention.run(NOW)
    check(report["accounts"]["this_run"] == 1 and retention.is_anonymised(get(User, leaver)), "the account is anonymised")
    db = SessionLocal()
    try:
        for key, (_, _by, _, before, after) in rows.items():
            e = db.get(AuditEntry, ids[key])
            want = before if after is None else after
            check(e.detail == want, f"  history '{key}': {'as it was' if after is None else repr(want)}", repr(e.detail))
        check({e.user_name for e in db.query(AuditEntry).filter(AuditEntry.user_id == leaver)} == {anon_name},
              "  the entries it wrote name it 'Deleted user #id'")
        details = " ".join(e.detail or "" for e in db.query(AuditEntry) if e.id not in (ids["longer_email"], ids["namesake"]))
        check(email not in details and old_email not in details.lower() and "ada_tg " not in details and "777001" not in details
              and f"@{uname})" not in details and "Ada Old" not in details and name not in details,
              "  no history entry holds its emails, usernames, names or Telegram any more")
        stored = db.get(Report, rid).data
        so = stored["sign_off"]
        check(so["signed_by_email"] == anon_email and so["signed_by_username"] == f"deleted-{leaver}"
              and so["signed_by_user_id"] == leaver, "its sign-off: who signed as 'deleted user #id' (its id kept)", str(so))
        check(so["surveyor_name"] == name and so["license_number"] == "LIC-1234" and so["signature_data_url"]
              and so["signature_date"], "... what the report printed kept: the name, licence and signature as signed")
        check(stored["checked"]["plate_number"]["by"] == anon_name and stored["checked"]["make"]["by"] == ot.name,
              "its review marks renamed; another person's as they were", str(stored["checked"]))
        check(not db.query(ChatLinkCode).filter(ChatLinkCode.user_id == leaver).count(), "its Telegram codes deleted")
        links = {link.token_hash: link for link in db.query(AccountLink)}
        check(set(links) == {"t-inv"} and links["t-inv"].created_by_name == anon_name,
              "its own links deleted (by its id); an invite it made kept, made by 'Deleted user #id'", str(sorted(links)))
        check(db.query(CatalogueSuggestion).filter(CatalogueSuggestion.decided_by_id == leaver).one().decided_by == anon_name,
              "a catalogue suggestion it decided: renamed")
    finally:
        db.close()
    body = json.dumps(client_for(admin).get(f"/reports/{rid}").json())
    check(email not in body and f"@{uname}" not in body, "GET /reports/{id}: its email and username nowhere on the case")


# ---------------------------------------------------------------- 15. a disable date written to since (L2)


def _enable_disable(user_id: str, action: str, at: datetime) -> None:
    """A "user_disabled" / "user_enabled" history entry for the account, as
    every version writes it ("<email>" or "<email>; ...")."""
    email = get(User, user_id).email
    add_history(created_at=at, action=action, detail=email if action == "user_enabled" else f"{email}; 0 open cases")


def check_disable_date() -> None:
    section("15. a disable date the history shows a later enable or disable for (a rollback to master)")
    wipe()
    set_mode("dry_run")
    # Re-enabled and disabled again on master after a rollback: disabled_at
    # still says 2 years, the history says 30 days.
    again = add_user(active=False, disabled_at=years_ago(2))
    _enable_disable(again, "user_enabled", NOW - DAY * 31)
    _enable_disable(again, "user_disabled", NOW - DAY * 30)
    same = add_user(active=False, disabled_at=years_ago(2))
    _enable_disable(same, "user_disabled", years_ago(2) + timedelta(seconds=5))  # the disable's own entry
    # Written to since, but never enabled or disabled again: an admin's edit,
    # a wrong password typed for it. Neither moves its year.
    edited = add_user(active=False, disabled_at=years_ago(2), updated_at=NOW - DAY * 10)
    add_history(created_at=NOW - DAY * 10, action="user_updated",
                detail=f"{get(User, edited).email}: name: 'Edited Person' -> 'Edited Person 2'")
    before = dump()
    report = retention.run(NOW)
    check(report["accounts"] == {"due": 2, "this_run": 2} and report["skipped"]["account_changed"] == 1,
          "dry run: disabled again 30 days ago: skipped and counted; the disable's own entry (5 s later) and an "
          "edit are not", str((report["accounts"], report["skipped"])))
    check(set(diff(before, dump())) == {"app_settings"}, "... and nothing written but the report")
    set_mode("on")
    retention.run(NOW, force=True)
    row = get(User, again)
    check(not retention.is_anonymised(row) and retention.naive_utc(row.disabled_at) == NOW - DAY * 30
          and retention.naive_utc(row.updated_at) == years_ago(2),
          "on: not anonymised; its year counts from the later disable (updated_at unmoved)",
          f"{row.disabled_at} {row.updated_at}")
    check(retention.is_anonymised(get(User, same)) and retention.is_anonymised(get(User, edited)),
          "... the others anonymised, the edited one too")
    report = retention.run(NOW + DAY, force=True)
    check(report["skipped"]["account_changed"] == 0 and report["accounts"]["due"] == 0
          and not retention.is_anonymised(get(User, again)), "the next day: not due (counted from the later disable)")
    retention.run(retention.add_years(NOW - DAY * 30, 1), force=True)
    check(retention.is_anonymised(get(User, again)), "a year after that disable: anonymised")

    # Sign-in writes nothing for a wrong password since S-L4 (its counts are
    # in memory); its one write left, the lock after 50 wrong across
    # networks (locked_until, app/api/auth.py), between the plan and the act
    # writes the row but puts nothing off: no one can delay it.
    late = add_user(active=False, disabled_at=years_ago(2))
    db = SessionLocal()
    try:
        plan = retention.make_plan(db, NOW)
    finally:
        db.close()
    check(plan.accounts == [late], "  (the plan has it)")
    stamp = get(User, late).updated_at
    TestClient(main.app, base_url=BASE).post("/auth/login", json={"email": get(User, late).email, "password": "wrong"})
    check(get(User, late).updated_at == stamp, "  (a wrong password no longer writes the row)")
    db = SessionLocal()
    try:
        db.get(User, late).locked_until = utc_now() + timedelta(minutes=15)
        db.commit()
    finally:
        db.close()
    check(get(User, late).updated_at != stamp, "  (the sign-in lock wrote the row)")
    done, failed = retention._act(plan, NOW)
    check(failed == 0 and done["accounts"] == 1 and retention.is_anonymised(get(User, late)),
          "a sign-in lock written to it doesn't put the anonymising off")

    # Disabled again between the plan and the act: re-checked under the lock.
    racing = add_user(active=False, disabled_at=years_ago(2))
    db = SessionLocal()
    try:
        plan = retention.make_plan(db, NOW)
    finally:
        db.close()
    check(plan.accounts == [racing], "  (the plan has it)")
    _enable_disable(racing, "user_disabled", NOW - DAY)
    done, failed = retention._act(plan, NOW)
    row = get(User, racing)
    check(failed == 0 and done["accounts"] == 0 and not retention.is_anonymised(row)
          and retention.naive_utc(row.disabled_at) == NOW - DAY,
          "disabled again after the plan: not anonymised, its year counts from then", str(row.disabled_at))

    stale = add_user(active=True, disabled_at=years_ago(3))
    init_db()
    check(get(User, stale).disabled_at is None, "start-up: an account enabled by a version without disabled_at loses the date")


# ---------------------------------------------------------------- 16. the pin's copies (L4)


def check_pin_copies() -> None:
    section("16. the shared pin's coordinates, however rounded, wherever copied")
    pattern = retention.pin_pattern(PIN_TEXT)  # 1.30521, 103.83190
    for text in ("Near 1.31, 103.83 (Orchard)", "at 1.305, 103.832", "1.3052,103.8319", "lat 1.30521 lon 103.8319",
                 "1.30, 103.83", "Location pin: 1.30521, 103.83190", "maps?q=1.3052,103.8319", "1.3052 103.8319",
                 "1.31;103.83", "1.31 / 103.83", "lat: 1.3052, lon: 103.8319", "?lat=1.3052&lng=103.8319"):
        check(pattern.search(text), f"found at 2-5 decimals, rounded or cut: {text!r}")
    for text in ("Paid 12.50, 30.00", "1.4, 103.9", "11.31, 103.83", "1.31, 1103.83", "1.31, 103.8", "2.11, 104.55",
                 "1.31 km from 103.83", "1.31\n103.83"):
        check(not pattern.search(text), f"not another number pair, nor the two apart: {text!r}")
    # Review L3: a pin typed in the bot's exact format. Its numbers are found
    # only as a pair, never with words between ("1.00 hr, paint 2.00").
    typed_pin = retention.pin_pattern("Location pin: 1.00000, 2.00000")
    check(typed_pin is not None and typed_pin.search("Near 1.00, 2.00") and typed_pin.search("1.0000 2.0000")
          and not typed_pin.search("Labour 1.00 hr, paint 2.00 hr agreed"),
          "a typed pin in the bot's format: found as a pair, never 'Labour 1.00 hr, paint 2.00 hr'")
    check(retention.pin_pattern("Yesterday 3pm, Orchard Rd") is None and retention.pin_pattern(None) is None,
          "no pin, no pattern")
    check(all(retention.pin_pattern(typed) is None for typed in ("Location pin: 1, 2", "Location pin: 1.3, 103.8",
                                                                 "Location pin: 1.3052, 103.8319 near the MRT")),
          "a typed 'Location pin: ...' that isn't the bot's own (5 decimals each, nothing more): no pattern")

    wipe()
    set_mode("on")
    rid = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, files=False)
    db = SessionLocal()
    try:
        r = db.get(Report, rid)
        data = copy.deepcopy(r.data)
        data.update(location="Near 1.31, 103.83", people_involved=[{"name": "Driver B", "notes": "stood at 1.3052, 103.8319"}],
                    witnesses="Seen near 1.305, 103.832; another at 2.11, 104.55",
                    annex_a=[{"item": "Bumper", "amount": "1.31"}],
                    photo_index=[{"part": "seen at 1.31, 103.83"}], evidence="incidents/2027/04/x/1.31,103.83.jpg")
        # Never touched: the sign-off as signed, and a data: URL.
        data["sign_off"].update(remarks="Inspected at 1.31, 103.83", signature_data_url="data:image/png;base64,1.31,103.83")
        r.data = data
        r.ai_draft = {**r.ai_draft, "witnesses": "near 1.31, 103.83"}
        db.get(PublicSubmission, rid).statement = "I was at 1.3052, 103.8319 when it hit me."
        db.commit()
    finally:
        db.close()
    retention.run(NOW, force=True)
    r, sub = get(Report, rid), get(PublicSubmission, rid)
    kept_as_is = {k: r.data[k] for k in ("sign_off", "photo_index", "evidence")}
    every = json.dumps({k: v for k, v in r.data.items() if k not in kept_as_is}) + json.dumps(r.ai_draft) + (sub.statement or "")
    check(not any(s in every for s in ("1.31, 103.83", "1.3052, 103.8319", "1.305, 103.832", PIN_COORDS)),
          "the pin's coordinates gone from the location, people involved, witnesses, AI draft and statement",
          every[:400])
    check(r.data["location"] == "Near (location pin removed)" and r.data["witnesses"].endswith("another at 2.11, 104.55")
          and r.data["annex_a"][0]["amount"] == "1.31" and sub.statement.startswith("I was at (location pin removed)"),
          "... the rest of each text, another place's coordinates and a lone number kept",
          json.dumps({"location": r.data["location"], "witnesses": r.data["witnesses"], "statement": sub.statement}))
    check(kept_as_is["sign_off"]["remarks"] == "Inspected at 1.31, 103.83"
          and kept_as_is["sign_off"]["signature_data_url"] == "data:image/png;base64,1.31,103.83"
          and kept_as_is["photo_index"] == [{"part": "seen at 1.31, 103.83"}]
          and kept_as_is["evidence"] == "incidents/2027/04/x/1.31,103.83.jpg",
          "... never the sign-off as signed (its drawn signature), the photo list or a file's path", json.dumps(kept_as_is))

    # A reporter who typed "Location pin: 1, 2": blanked as a pin, but no
    # "1...2" in the case is taken for it.
    rid = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, pin=False, files=False)
    db = SessionLocal()
    try:
        sub = db.get(PublicSubmission, rid)
        sub.when_where = "Location pin: 1, 2"
        sub.statement = "Car 1 hit car 2 at the lights."
        r = db.get(Report, rid)
        data = copy.deepcopy(r.data)
        data.update(description="Vehicle 1 rear-ended vehicle 2 at the junction.",
                    remarks="Annex A item 1, item 2 and item 3 agreed.", annex_a=[{"item": "Clip x 1, bolt x 2"}])
        data["sign_off"]["signature_data_url"] = "data:image/png;base64,iVBORw0KGgo1AAb+2Cc"
        r.data = data
        db.commit()
        typed = copy.deepcopy(data)
    finally:
        db.close()
    retention.run(NOW + DAY, force=True)
    r, sub = get(Report, rid), get(PublicSubmission, rid)
    same = {k: r.data[k] == typed[k] for k in ("description", "remarks", "annex_a", "sign_off")}
    check(all(same.values()) and sub.statement == "Car 1 hit car 2 at the lights." and sub.when_where is None
          and r.data["reporter_name"] is None, "a typed 'Location pin: 1, 2': blanked with the name and phone, and every "
          "other number in the case, the statement and the signature as they were", str(same))

    # Review L3, through a run: "Location pin: 1.00000, 2.00000" typed in the
    # bot's exact format. Its pair goes; the labour hours stay.
    rid = add_case(signed_at=years_ago(2), channel=public.PUBLIC_CHANNEL, pin=False, files=False)
    db = SessionLocal()
    try:
        db.get(PublicSubmission, rid).when_where = "Location pin: 1.00000, 2.00000"
        r = db.get(Report, rid)
        data = copy.deepcopy(r.data)
        data.update(location="Near 1.00, 2.00", remarks="Labour 1.00 hr, paint 2.00 hr agreed",
                    annex_a=[{"item": "Paint", "hours": "1.00", "rate": "2.00"}])
        r.data = data
        db.commit()
    finally:
        db.close()
    retention.run(NOW + DAY * 2, force=True)
    r = get(Report, rid)
    check(r.data["location"] == "Near (location pin removed)"
          and r.data["remarks"] == "Labour 1.00 hr, paint 2.00 hr agreed" and r.data["annex_a"] == [{"item": "Paint", "hours": "1.00", "rate": "2.00"}],
          "a typed pin in the bot's format: its pair removed, 'Labour 1.00 hr, paint 2.00 hr agreed' kept",
          json.dumps({k: r.data[k] for k in ("location", "remarks", "annex_a")}))


# ---------------------------------------------------------------- 17. dates, and what the plan loads (L9, L10)


def check_dates_and_plan() -> None:
    section("17. 29 February, another offset, and what the plan reads")
    years = settings.retention_history_years
    for now in (datetime(2032, 2, 29, 10, 0), datetime(2031, 3, 1, 5, 0), datetime(2033, 3, 1, 5, 0)):
        wipe()
        then = now.year - years
        ats = [datetime(then, 2, 28, h) for h in (4, 23)] + [datetime(then, 3, 1, h) for h in (0, 5, 6)]
        if calendar.isleap(then):
            ats += [datetime(then, 2, 29, h) for h in (4, 5, 6)]
        entries = {add_history(created_at=at): at for at in ats}
        db = SessionLocal()
        try:
            due = {i for (i,) in retention._history_query(db, now)}
        finally:
            db.close()
        want = {i for i, at in entries.items() if retention.add_years(at, years) <= now}
        check(due == want, f"history on {now:%d %b %Y %H:%M}: exactly the entries whose anniversary has come "
              "(29 February counts to 1 March, never a day early or late)",
              str(sorted((entries[i], i in due, i in want) for i in entries)))

    wipe()
    rid = add_case(signed_at=None, signature="2019-03-01T18:00:00+08:00", files=False)
    check(retention.signed_off_at(get(Report, rid)) == datetime(2019, 3, 1, 10, 0),
          "a sign-off stored at +08:00 is read in UTC (18:00 SGT = 10:00 UTC)")
    statements: list[str] = []

    def grab(_conn, _cursor, statement, *_a):
        statements.append(statement)

    for now, want in ((datetime(2026, 3, 1, 9, 59), False), (datetime(2026, 3, 1, 10, 0), True)):
        db = SessionLocal()
        event.listen(engine, "before_cursor_execute", grab)
        try:
            plan = retention.make_plan(db, now)
        finally:
            event.remove(engine, "before_cursor_execute", grab)
            db.close()
        check((rid in plan.cases) == want,
              f"... due 7 years on at 10:00 UTC: {'due' if want else 'not yet'} at {now:%H:%M}")
    check(statements and not any(re.search(r"reports\.(data|ai_draft) AS", s) for s in statements)
          and any("json_extract" in s for s in statements),
          "the plan reads the few JSON values it needs (json_extract), never a case's whole data or AI draft")


# ---------------------------------------------------------------- 18. an address that changed hands (N-M1)


def check_address_changed_hands() -> None:
    section("18. anonymising a leaver never touches who holds, or held, one of its addresses at another time")
    wipe()
    set_mode("on")
    # The review's case, through the API: Ada's address corrected by an
    # admin, the old one given to Bob, who is still here.
    admin = add_user(role="admin", name="Admin")
    ac = client_for(admin)
    ada = add_user(name="Ada Tan")
    old = get(User, ada).email
    check(ac.patch(f"/users/{ada}", json={"email": "ada.new@example.com"}).status_code == 200, "  (Ada's address corrected)")
    r = ac.post("/users", json={"email": old, "role": "user", "username": "boblee", "name": "Bob Lim"})
    check(r.status_code == 200, "  (Bob made with the address Ada gave up)", r.text[:200])
    bob = r.json()["user"]["id"]
    check(ac.patch(f"/users/{bob}", json={"name": "Bob Lee"}).status_code == 200, "  (Bob renamed)")
    case = add_case(signed_at=NOW - DAY * 10, owner_id=bob, files=False)
    db = SessionLocal()
    try:
        db.add(AuditEntry(report_id=case, user_id=bob, user_name="Bob Lee (@boblee)", action="signed_off",
                          detail=f"{old}; no items open", created_at=NOW - DAY * 10))
        db.add(AuditEntry(report_id=case, user_id=admin, user_name="Admin", action="assigned",
                          detail="Assigned to Bob Lee (@boblee)", created_at=NOW - DAY * 11))
        db.add(AuditEntry(user_id=bob, user_name="Bob Lee (@boblee)", action="telegram_linked",
                          detail=f"{old}: Telegram @bob_tg · Bob, id 999001", created_at=NOW - DAY * 9))
        db.add(AuditEntry(user_id=bob, user_name="Bob Lee (@boblee)", action="invite_accepted",
                          detail="carol@example.com (user), invited by Bob Lee", created_at=NOW - DAY * 8))
        db.add(AccountLink(purpose="reset", token_hash="bob-reset", email=old, user_id=bob, created_by=admin,
                           created_by_name="Admin", expires_at=NOW + DAY))
        db.commit()
    finally:
        db.close()
    check(ac.patch(f"/users/{ada}", json={"active": False}).status_code == 200, "  (Ada leaves)")
    with engine.begin() as conn:  # ... and is past her year (her disable's entry with it)
        conn.execute(User.__table__.update().where(User.__table__.c.id == ada)
                     .values(disabled_at=years_ago(2), updated_at=years_ago(2)))
        conn.execute(AuditEntry.__table__.update().where(AuditEntry.__table__.c.action == "user_disabled")
                     .values(created_at=years_ago(2)))
    db = SessionLocal()
    try:
        bobs = {e.id: e.detail for e in db.query(AuditEntry).filter(
            or_(AuditEntry.user_id == bob, AuditEntry.detail.contains(old), AuditEntry.detail.contains("boblee")))}
        ada_change = db.query(AuditEntry).filter(AuditEntry.detail.like("ada.new@example.com: email:%")).one().id
    finally:
        db.close()
    report = retention.run(NOW, force=True)
    check(report["accounts"]["this_run"] == 1 and retention.is_anonymised(get(User, ada)), "Ada is anonymised")
    db = SessionLocal()
    try:
        after = {i: db.get(AuditEntry, i).detail for i in bobs}
        changed = [i for i in bobs if after[i] != bobs[i] and i != ada_change]
        check(len(bobs) >= 6 and not changed,
              "Bob's history (his account, sign-off, Telegram, renames, invite, assignment) exactly as it was",
              f"{len(changed)} of {len(bobs)} entries changed")
        check(db.get(AuditEntry, ada_change).detail == f"deleted user #{ada}: email changed",
              "Ada's own change of address: 'email changed' (neither address shown)", db.get(AuditEntry, ada_change).detail)
        check(db.query(AccountLink).filter(AccountLink.token_hash == "bob-reset").count() == 1, "Bob's reset link kept")
        bob_row = db.get(User, bob)
        check(bob_row.email == old and bob_row.name == "Bob Lee" and bob_row.active, "Bob's account untouched")
    finally:
        db.close()

    # Time-boxed: a shared mailbox Carol gave up, then Ada had, then gave up
    # too (nobody holds it now). Only the entries from Ada's own time with
    # it are hers.
    wipe()
    set_mode("on")
    shared = "surveyor@example.com"
    carol = add_user(name="Carol Lim", email="carol.now@example.com", created_at=years_ago(6))
    ada = add_user(name="Ada Tan", email="ada.final@example.com", active=False, disabled_at=years_ago(2),
                   created_at=years_ago(6))
    rows = {
        # Carol's time with the mailbox (as it was afterwards).
        "carol_arrives": (years_ago(6) + DAY * 10, "user_updated", f"{shared}: email: 'carol.first@example.com' -> '{shared}'",
                          None),
        "carol_signs": (years_ago(5), "signed_off", f"{shared}; no items open", None),
        "carol_leaves": (years_ago(5) + DAY * 100, "user_updated", f"carol.now@example.com: email: '{shared}' -> "
                         "'carol.now@example.com'; name: 'Carol L' -> 'Carol Lim'", None),
        # Ada's.
        "ada_first": (years_ago(6) + DAY * 20, "account_locked", "ada.first@example.com",
                      f"deleted user #{ada}"),
        "ada_arrives": (years_ago(4), "user_updated", f"{shared}: email: 'ada.first@example.com' -> '{shared}'",
                        f"deleted user #{ada}: email changed"),
        "ada_signs": (years_ago(4) + DAY * 100, "signed_off", f"{shared}; no items open", f"deleted user #{ada}; no items open"),
        "ada_leaves": (years_ago(3), "user_updated", f"ada.final@example.com: email: '{shared}' -> 'ada.final@example.com'",
                       f"deleted user #{ada}: email changed"),
        # After Ada: an invite to the mailbox for someone new, never taken up.
        "next_invite": (years_ago(2) - DAY * 30, "invite_created", f"{shared} as user", None),
    }
    ids = {key: add_history(created_at=at, action=action, detail=detail) for key, (at, action, detail, _) in rows.items()}
    db = SessionLocal()
    try:
        # The mailbox's open invite for the next person, and one for Ada's
        # address now (never taken up).
        db.add(AccountLink(purpose="invite", token_hash="next-invite", email=shared, user_id=None, created_by="u-admin",
                           created_by_name="Admin", expires_at=NOW + DAY))
        db.add(AccountLink(purpose="invite", token_hash="ada-invite", email="ada.final@example.com", user_id=None,
                           created_by="u-admin", created_by_name="Admin", expires_at=NOW + DAY))
        db.commit()
    finally:
        db.close()
    retention.run(NOW, force=True)
    check(retention.is_anonymised(get(User, ada)), "Ada is anonymised")
    db = SessionLocal()
    try:
        links = sorted(link.token_hash for link in db.query(AccountLink))
    finally:
        db.close()
    check(links == ["next-invite"], "links: the one to its address now deleted; one to an address it gave up kept",
          str(links))
    for key, (_, _, before, want) in rows.items():
        got = get(AuditEntry, ids[key]).detail
        check(got == (before if want is None else want),
              f"  '{key}': {'as it was (not Ada' + chr(39) + 's time with the address)' if want is None else 'scrubbed'}",
              repr(got))
    check(get(User, carol).email == "carol.now@example.com", "Carol untouched")

    # A mailbox handed over in one sitting (review M1): Carol, still here,
    # is moved off desk@ moments before Ada is made with it. Ada's time
    # with the address starts just after that move, never up to 7 days
    # before it: everything Carol wrote with it stays hers.
    desk = "desk@example.com"
    for gap, label in ((timedelta(seconds=30), "30 seconds"), (2 * DAY, "2 days")):
        wipe()
        set_mode("on")
        handover = years_ago(3)
        moved = handover - gap
        carol = add_user(name="Carol Lim", email="carol.now@example.com", created_at=years_ago(6))
        ada = add_user(name="Ada Tan", email=desk, active=False, disabled_at=years_ago(2), created_at=handover)
        case = add_case(signed_at=moved - DAY * 3, owner_id=carol, files=False)
        carol_as = f"Carol Lim (@{get(User, carol).username})"
        db = SessionLocal()
        try:
            entries = [
                AuditEntry(report_id=case, user_id=carol, user_name=carol_as, action="signed_off",
                           detail=f"{desk}; no items open", created_at=moved - DAY * 3),
                AuditEntry(user_id=carol, user_name=carol_as, action="telegram_linked",
                           detail=f"{desk}: Telegram @carol_tg · Carol, id 999002", created_at=moved - DAY * 2),
                AuditEntry(user_id="u-admin", user_name="Admin", action="user_updated",
                           detail=f"carol.now@example.com: email: '{desk}' -> 'carol.now@example.com'; "
                                  "name: 'Carol L' -> 'Carol Lim'", created_at=moved),
            ]
            ada_signs = AuditEntry(report_id=case, user_id=ada, user_name="Ada Tan", action="signed_off",
                                   detail=f"{desk}; no items open", created_at=handover + DAY * 10)
            db.add_all([*entries, ada_signs])
            db.commit()
            carols = {e.id: e.detail for e in entries}
            ada_signs = ada_signs.id
        finally:
            db.close()
        retention.run(NOW, force=True)
        check(retention.is_anonymised(get(User, ada)), f"handover {label} apart: Ada is anonymised")
        changed = {i: get(AuditEntry, i).detail for i in carols if get(AuditEntry, i).detail != carols[i]}
        check(not changed, "... Carol's sign-off, Telegram and the move off desk@ exactly as they were", repr(changed))
        check(get(AuditEntry, ada_signs).detail == f"deleted user #{ada}; no items open",
              "... Ada's own sign-off with desk@ scrubbed", get(AuditEntry, ada_signs).detail)


# ---------------------------------------------------------------- 19. the deploy smoke account


def check_smoke_account() -> None:
    from app.ops.smoke import SMOKE_EMAIL, SMOKE_ID_KEY

    section("19. the deploy smoke check's own account is never anonymised nor counted")
    for stored in (True, False):
        how = "its id stored" if stored else "no id stored (its reserved address)"
        wipe()
        set_mode("dry_run")
        # Disabled 3 years ago, as the start-up data fix would date it.
        smoke = add_user(name="Deploy smoke check (automatic)", email=SMOKE_EMAIL, active=False,
                         disabled_at=years_ago(3))
        leaver = add_user(active=False, disabled_at=years_ago(2))
        if stored:
            db = SessionLocal()
            try:
                db.add(AppSetting(key=SMOKE_ID_KEY, value=smoke))
                db.commit()
            finally:
                db.close()
        report = retention.run(NOW, force=True)
        check(report["accounts"] == {"due": 1, "this_run": 1} and report["skipped"]["account_changed"] == 0,
              f"{how}: dry run counts only the real leaver", str(report["accounts"]))
        set_mode("on")
        report = retention.run(NOW, force=True)
        row = get(User, smoke)
        check(report["accounts"]["this_run"] == 1 and retention.is_anonymised(get(User, leaver))
              and not retention.is_anonymised(row) and row.email == SMOKE_EMAIL and row.anonymised_at is None,
              f"{how}: on: the leaver anonymised, the smoke account untouched though disabled over a year")
        check(retention.anonymise_account(smoke, NOW) is False and not retention.is_anonymised(get(User, smoke)),
              f"{how}: ... refused under the lock too")
    # By its stored id even with another address.
    wipe()
    set_mode("on")
    smoke = add_user(email="renamed-smoke@example.com", active=False, disabled_at=years_ago(3))
    db = SessionLocal()
    try:
        db.add(AppSetting(key=SMOKE_ID_KEY, value=smoke))
        db.commit()
    finally:
        db.close()
    retention.run(NOW, force=True)
    check(not retention.is_anonymised(get(User, smoke)), "the stored id is enough, whatever its address")


def main_() -> int:
    init_db()
    steps = (check_defaults, check_off_is_master, check_rules, check_dry_run, check_on, check_cap, check_recheck,
             check_schedule, check_accounts, check_api, check_privacy_text, check_reopen_races, check_leftovers,
             check_account_traces, check_disable_date, check_pin_copies, check_dates_and_plan,
             check_address_changed_hands, check_smoke_account)
    for step in steps:
        try:
            step()
        except Exception:
            FAILURES.append((_section["name"], f"{step.__name__} crashed"))
            traceback.print_exc()
    set_mode("off")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for name, label in FAILURES:
        print(f"  FAIL [{name}] {label}")
    engine.dispose()
    shutil.rmtree(_tmp, ignore_errors=True)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main_())
