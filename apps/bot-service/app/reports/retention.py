"""Personal-data retention (Malaysia PDPA): how long Carlink keeps what, by
the owner's periods of 29 Nov 2026 (settings.retention_*_years).

    signed-off cases         deleted 7 years after sign-off, with everything
                             of theirs: report data, photos, PDFs, Excel,
                             part observations, AI runs and accuracy, parts-
                             history lines, catalogue look-ups and their own
                             history entries -- the path DELETE /reports/{id}
                             takes (reports/case_delete.py), plus the runs
                             and the history that route keeps
    a public reporter's      blanked 1 year after their case closed (signed
    name, phone and          off): PublicSubmission's name, phone and pin,
    location pin             and the case's reporter_name / _contact /
                             _email (data and AI draft); the rest of the case
                             stays. A discarded report is already deleted at
                             once (public.delete_submission), so nothing of
                             it is left to blank
    disabled accounts        anonymised 1 year after they were disabled:
                             "Deleted user #<id>", no sign-in possible, no
                             profile, sessions, links or keys; their cases
                             stay theirs, shown as that name
    history entries          a case's go with the case; one not tied to a
                             case still kept (an account's, or a deleted
                             case's), 7 years after it was written

Already automatic elsewhere, unchanged: unfinished drafts after 7 idle days
and untaken public reports after 30 days (intake/cleanup.py,
public.sweep_untaken).

settings.retention_cleanup:
    off       nothing here runs (intake/cleanup.py doesn't call run()).
    dry_run   works out what an "on" run would do now and records the counts
              only -- never an id, plate or name -- in app_settings
              (REPORT_KEY; Settings > Company > Data retention) and one log
              line. Writes nothing else.
    on        acts: at most retention_max_cases_per_run cases, public
              reporters and accounts each, and retention_max_history_per_run
              history entries, oldest first. Each action writes one history
              entry with counts and the case id only (ACTIONS).

Never touched: a case on hold (Report.retention_hold, the admin's tick on
the case record), one not signed off (open, reopened, in progress), one
signed off whose history says it was reopened since, one with an intake
session, one whose sign-off date can't be read. Ages count from the sign-off
(or the disable, for an account), never from creation; a period is over on
its anniversary: a case signed off at 10:00 on 1 Mar 2027 goes from 10:00 on
1 Mar 2034 (due_at). Each case, reporter and account is checked again in its
own transaction, after taking SQLite's write lock, so a reopen or a hold
committed a moment earlier is seen; one that fails is logged and left for the
next run.

Run by the cleanup sweep (intake/cleanup.py) at most once a day (RUN_EVERY),
or at once when the mode changed since the last run.
"""
import copy
import json
import logging
import re
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import exists, or_, update

from app.auth.core import (
    anonymised_email,
    anonymised_name,
    audit,
    end_user_sessions,
    is_anonymised,
    reopened_cases,
    username_taken,
)
from app.auth.permissions import PUBLIC_CHANNEL
from app.config import settings
from app.parts.learn import case_ref, signed_off_as
from app.reports.case_delete import delete_case_parts
from app.reports.db import SessionLocal
from app.reports.models import (
    AccountLink,
    AiAccuracy,
    AiRun,
    AppSetting,
    AuditEntry,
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
    iso_utc,
)
from app.reports.owners import SIGNED_OFF_STATUSES

logger = logging.getLogger(__name__)

# app_settings: the last run's counts (JSON), which also says when it ran.
REPORT_KEY = "retention_last_run"
RUN_EVERY = timedelta(days=1)
# How the public bot stores a shared location (channels/telegram_public.py).
PIN_PREFIX = "Location pin:"
# The case's own copy of who reported it (Report.data, and its AI draft).
REPORTER_KEYS = ("reporter_name", "reporter_contact", "reporter_email")
# Where the AI's reading may have copied a shared pin: it reads "When and
# where: Location pin: lat, lon" (public.reporter_notes_for) and drafts the
# case's location and description from it. Neither is printed on the
# report or its Excel.
PIN_COPY_KEYS = ("location", "description")
# A latitude, longitude pair as a pin gives it ("1.30521, 103.83190").
_COORDS = re.compile(r"(?:Location pin:\s*)?-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}")
PIN_REMOVED = "(location pin removed)"
# The history entries this writes (never a name, plate or phone).
ACTIONS = {
    "case": "retention_deleted",
    "reporter": "retention_reporter_removed",
    "account": "retention_account_anonymised",
    "history": "retention_history_removed",
}


def mode() -> str:
    return settings.retention_cleanup


def periods() -> dict:
    return {
        "case_years": settings.retention_case_years,
        "public_reporter_years": settings.retention_public_reporter_years,
        "disabled_account_years": settings.retention_disabled_account_years,
        "history_years": settings.retention_history_years,
    }


# ------------------------------------------------------------ dates


def naive_utc(value) -> datetime | None:
    """A datetime (or ISO text) as naive UTC, how SQLite hands DateTime
    columns back; None when it isn't one. Naive input is taken as UTC."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def add_years(value: datetime, years: int) -> datetime:
    """The anniversary: the same day and time `years` later; 29 February
    becomes 1 March in a year without one (a full period, never a day
    short)."""
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, month=3, day=1)


def years_before(now: datetime, years: int) -> datetime:
    """The latest moment whose anniversary has come by now (inverse of
    add_years, for a cut-off in a query)."""
    try:
        return now.replace(year=now.year - years)
    except ValueError:  # now is 29 February
        return now.replace(year=now.year - years, day=28)


def is_due(since: datetime | None, years: int, now: datetime) -> bool:
    return since is not None and add_years(since, years) <= now


def signed_off_at(report: Report | None) -> datetime | None:
    """When a signed-off case was signed off (sign_off.signature_date,
    naive timezone.utc); None for one that isn't signed off -- or whose sign-off date
    can't be read, which is never guessed."""
    if not signed_off_as(report, None):
        return None
    return naive_utc((report.data or {}).get("sign_off", {}).get("signature_date"))


def _now(now: datetime | None) -> datetime:
    return naive_utc(now or datetime.now(timezone.utc))


# ------------------------------------------------------------ what is left


def is_pin(when_where) -> bool:
    return isinstance(when_where, str) and when_where.strip().startswith(PIN_PREFIX)


def _filled(value) -> bool:
    return value is not None and str(value).strip() != ""


def reporter_left(report: Report, sub: PublicSubmission | None) -> bool:
    """Anything of a public reporter's name, phone or pin still on the case."""
    if sub is not None and (_filled(sub.submitter_name) or _filled(sub.submitter_phone) or is_pin(sub.when_where)):
        return True
    return any(
        isinstance(d, dict) and any(_filled(d.get(k)) for k in REPORTER_KEYS)
        for d in (report.data, report.ai_draft)
    )


def disabled_since(user: User) -> datetime | None:
    """When the account was disabled: disabled_at, set by api/auth._disable;
    for one disabled before that column, updated_at -- the last change to
    the row, never earlier than the disable."""
    return naive_utc(user.disabled_at) or naive_utc(user.updated_at)


# ------------------------------------------------------------ the plan


@dataclass
class Plan:
    """What a run does now. The id lists are capped and oldest first; the
    *_due counts are everything due. Never leaves this module but as counts."""
    cases: list[str] = field(default_factory=list)
    cases_due: int = 0
    reporters: list[str] = field(default_factory=list)
    reporters_due: int = 0
    accounts: list[str] = field(default_factory=list)
    accounts_due: int = 0
    history: list[int] = field(default_factory=list)
    history_due: int = 0
    held: dict = field(default_factory=lambda: {"cases": 0, "public_reporters": 0})
    skipped: dict = field(default_factory=lambda: {"reopened": 0, "in_progress": 0, "no_sign_off_date": 0})


def _busy_ids(db) -> set[str]:
    """Cases with an intake session: a draft being worked on, or filing."""
    return {rid for (rid,) in db.query(IntakeSession.report_id).all()}


def _case_rule(report: Report, sub: PublicSubmission | None, now: datetime) -> tuple[bool, bool]:
    """(the case is due for deletion, its public reporter for blanking)."""
    signed = signed_off_at(report)
    case_due = is_due(signed, settings.retention_case_years, now)
    reporter_due = (
        report.channel == PUBLIC_CHANNEL
        and is_due(signed, settings.retention_public_reporter_years, now)
        and reporter_left(report, sub)
    )
    return case_due, reporter_due


def make_plan(db, now: datetime | None = None) -> Plan:
    """Reads only."""
    now = _now(now)
    cap = settings.retention_max_cases_per_run
    plan = Plan()

    # The old "signed_off" status too, so such a case is counted (skipped:
    # signed_off_at reads only "Signed Off" with its date), never left unseen.
    rows = db.query(Report).filter(Report.status.in_(SIGNED_OFF_STATUSES)).all()
    reopened = reopened_cases(db, [r.id for r in rows])
    busy = _busy_ids(db)
    subs = {
        s.report_id: s
        for s in db.query(PublicSubmission)
        .join(Report, Report.id == PublicSubmission.report_id)
        .filter(Report.status == "Signed Off", Report.channel == PUBLIC_CHANNEL)
        .all()
    }
    cases: list[tuple[datetime, str]] = []
    reporters: list[tuple[datetime, str]] = []
    for r in rows:
        signed = signed_off_at(r)
        if signed is None:
            plan.skipped["no_sign_off_date"] += 1
            continue
        case_due, reporter_due = _case_rule(r, subs.get(r.id), now)
        if not (case_due or reporter_due):
            continue
        if r.retention_hold:
            plan.held["cases" if case_due else "public_reporters"] += 1
        elif r.id in reopened:
            plan.skipped["reopened"] += 1
        elif r.id in busy:
            plan.skipped["in_progress"] += 1
        elif case_due:
            # Deleting the case takes the reporter's details with it.
            cases.append((signed, r.id))
        else:
            reporters.append((signed, r.id))
    cases.sort()
    reporters.sort()
    plan.cases_due, plan.cases = len(cases), [rid for _, rid in cases[:cap]]
    plan.reporters_due, plan.reporters = len(reporters), [rid for _, rid in reporters[:cap]]

    accounts: list[tuple[datetime, str]] = []
    for u in db.query(User).filter(User.active.is_(False)).all():
        if is_anonymised(u):
            continue
        since = disabled_since(u)
        if is_due(since, settings.retention_disabled_account_years, now):
            accounts.append((since, u.id))
    accounts.sort()
    plan.accounts_due, plan.accounts = len(accounts), [uid for _, uid in accounts[:cap]]

    history = _history_query(db, now)
    plan.history_due = history.count()
    plan.history = [i for (i,) in history.order_by(AuditEntry.id).limit(settings.retention_max_history_per_run)]
    return plan


def _history_query(db, now: datetime):
    """History entries written retention_history_years ago or more, not tied
    to a case still kept: none (an account's), or one that is gone."""
    cutoff = years_before(now, settings.retention_history_years)
    return db.query(AuditEntry.id).filter(
        AuditEntry.created_at <= cutoff,
        or_(AuditEntry.report_id.is_(None), ~exists().where(Report.id == AuditEntry.report_id)),
    )


# ------------------------------------------------------------ counts


def _case_files(report_id: str) -> int:
    """Files a case keeps under storage: incidents/{year}/{month}/{id}/ and
    intake/{id}/ (photos, thumbnails, previews, PDFs, Excel)."""
    root = Path(settings.storage_dir)
    folders = [root / "intake" / report_id]
    incidents = root / "incidents"
    if incidents.is_dir():
        folders += [month / report_id for year in incidents.iterdir() if year.is_dir() for month in year.iterdir()]
    n = 0
    for folder in folders:
        try:
            if folder.is_dir() and not folder.is_symlink():
                n += sum(1 for p in folder.rglob("*") if p.is_file())
        except OSError:
            continue
    return n


CASE_COUNT_KEYS = ("files", "ai_runs", "part_observations", "ai_accuracy", "parts_history_lines",
                   "catalogue_rows", "history_entries")


def case_counts(db, report_id: str) -> dict:
    """What deleting the case removes with it, by kind (counts only)."""
    ref = case_ref(report_id)

    def n(model, column, value) -> int:
        return db.query(model).filter(column == value).count()

    return {
        "files": _case_files(report_id),
        "ai_runs": n(AiRun, AiRun.report_id, report_id),
        "part_observations": n(PartObservation, PartObservation.report_id, report_id),
        "ai_accuracy": n(AiAccuracy, AiAccuracy.report_id, report_id),
        "parts_history_lines": n(PastAnnexLine, PastAnnexLine.case_ref, ref)
        + n(PastLabourLine, PastLabourLine.case_ref, ref),
        "catalogue_rows": n(CatalogueJob, CatalogueJob.report_id, report_id)
        + n(CatalogueSuggestion, CatalogueSuggestion.report_id, report_id),
        "history_entries": n(AuditEntry, AuditEntry.report_id, report_id),
    }


def _sum_counts(parts) -> dict:
    total = dict.fromkeys(CASE_COUNT_KEYS, 0)
    for counts in parts:
        for key in CASE_COUNT_KEYS:
            total[key] += counts.get(key, 0)
    return total


# ------------------------------------------------------------ acting


def _lock_report(db, report_id: str) -> None:
    """The transaction's first write, one that changes nothing (as
    api/intake.hold_write_lock): SQLite's write lock from here to the
    commit, so what is read next is what the commit acts on."""
    db.execute(update(Report).where(Report.id == report_id).values(pdf_path=Report.pdf_path)
               .execution_options(synchronize_session=False))


def _lock_user(db, user_id: str) -> None:
    """As _lock_report; updated_at set to itself, so the column's onupdate
    doesn't move the date disabled_since may count from."""
    db.execute(update(User).where(User.id == user_id).values(updated_at=User.updated_at)
               .execution_options(synchronize_session=False))


def _still_due(db, report: Report | None, now: datetime, *, reporter: bool) -> bool:
    if report is None or report.retention_hold:
        return False
    if report.id in reopened_cases(db, [report.id]) or db.get(IntakeSession, report.id) is not None:
        return False
    case_due, reporter_due = _case_rule(report, db.get(PublicSubmission, report.id), now)
    return reporter_due and not case_due if reporter else case_due


def delete_case(report_id: str, now: datetime) -> dict | None:
    """Deletes one case past its period, with everything of it. Returns
    what went (counts), or None when it was no longer due (reopened, held,
    being worked on) and nothing changed. Commits."""
    db = SessionLocal()
    try:
        _lock_report(db, report_id)
        report = db.get(Report, report_id)
        if not _still_due(db, report, now, reporter=False):
            db.rollback()
            return None
        counts = case_counts(db, report_id)
        delete_case_parts(db, report_id)
        # What DELETE /reports/{id} keeps, the retention rule doesn't: the
        # AI runs, and the history that names who worked on it.
        db.query(AiRun).filter(AiRun.report_id == report_id).delete(synchronize_session=False)
        db.query(AuditEntry).filter(AuditEntry.report_id == report_id).delete(synchronize_session=False)
        audit(db, None, ACTIONS["case"], report_id, detail=(
            f"Deleted {settings.retention_case_years} years after sign-off (data retention): "
            f"{counts['files']} file(s), {counts['ai_runs']} AI run(s), {counts['part_observations']} part "
            f"observation(s), {counts['history_entries']} history entr(ies)"
        ))
        db.delete(report)
        db.commit()
        return counts
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _without_reporter(stored: dict, pin: bool) -> tuple[dict, int]:
    """A copy of a case's data (or AI draft) without the reporter's name,
    contact and email, and -- when they shared a pin -- without its
    coordinates in the location and description. Returns (copy, fields
    changed)."""
    changed = copy.deepcopy(stored)
    n = 0
    for key in REPORTER_KEYS:
        if _filled(changed.get(key)):
            changed[key] = None
            n += 1
    if pin:
        for key in PIN_COPY_KEYS:
            text = changed.get(key)
            if isinstance(text, str) and _COORDS.search(text):
                left = _COORDS.sub(PIN_REMOVED, text)
                changed[key] = None if key == "location" and left.strip(" .,;") == PIN_REMOVED else left
                n += 1
    return changed, n


def blank_reporter(report_id: str, now: datetime) -> int | None:
    """Blanks a closed public report's name, phone and location pin; the
    rest of the case stays. Returns how many fields were blanked, or None
    when it was no longer due. Commits."""
    db = SessionLocal()
    try:
        _lock_report(db, report_id)
        report = db.get(Report, report_id)
        if not _still_due(db, report, now, reporter=True):
            db.rollback()
            return None
        fields = 0
        sub = db.get(PublicSubmission, report_id)
        pin = sub is not None and is_pin(sub.when_where)
        if sub is not None:
            for attr in ("submitter_name", "submitter_phone"):
                if _filled(getattr(sub, attr)):
                    setattr(sub, attr, "")  # NOT NULL columns
                    fields += 1
            if pin:
                sub.when_where = None
                fields += 1
        for attr in ("data", "ai_draft"):
            stored = getattr(report, attr)
            if not isinstance(stored, dict):
                continue
            changed, n = _without_reporter(stored, pin)
            if n:
                setattr(report, attr, changed)  # a new dict: the JSON column sees the change
                fields += n
        audit(db, None, ACTIONS["reporter"], report_id, detail=(
            f"Public reporter's name, phone and location pin removed "
            f"{settings.retention_public_reporter_years} year(s) after the case closed (data retention): "
            f"{fields} field(s)"
        ))
        db.commit()
        return fields
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def anonymise_account(user_id: str, now: datetime) -> bool:
    """Turns a disabled account past its period into "Deleted user #<id>":
    no email, name, profile, password, sessions, Telegram, AI key or links.
    The row stays, so its cases and their history still point at it.
    False when it was no longer due (enabled again meanwhile). Commits."""
    db = SessionLocal()
    try:
        _lock_user(db, user_id)
        user = db.get(User, user_id)
        if (user is None or user.active or is_anonymised(user)
                or not is_due(disabled_since(user), settings.retention_disabled_account_years, now)):
            db.rollback()
            return False
        old_email = user.email
        username = f"deleted-{user_id}"
        user.email = anonymised_email(user_id)
        user.name = anonymised_name(user_id)
        user.username = None if username_taken(db, username, exclude_id=user_id) else username
        # Not a hash of anything: verify_password refuses it for every
        # password (scrypt$... is the only form it takes).
        user.password_hash = "!"
        user.must_change_password = False
        user.qualifications = user.license_number = user.firm_name = ""
        user.sees_all_cases = user.ai_company_key_allowed = user.may_sign_off = False
        user.role = "user"
        user.failed_logins = 0
        user.locked_until = None
        user.last_login_at = None
        user.anonymised_at = naive_utc(datetime.now(timezone.utc))
        end_user_sessions(db, user_id)
        # The name as the history and the catalogue rows copied it at the
        # time: their cases now say who as "Deleted user #<id>". What a
        # signed report printed (its sign-off) stays as signed.
        name = anonymised_name(user_id)
        for model, column, name_column in ((AuditEntry, AuditEntry.user_id, "user_name"),
                                           (CatalogueJob, CatalogueJob.requested_by_id, "requested_by"),
                                           (CatalogueSuggestion, CatalogueSuggestion.decided_by_id, "decided_by"),
                                           (AccountLink, AccountLink.created_by, "created_by_name")):
            db.execute(update(model).where(column == user_id).values({name_column: name})
                       .execution_options(synchronize_session=False))
        for model, column in ((ChatLink, ChatLink.user_id), (ChatLinkCode, ChatLinkCode.user_id),
                              (UserAiKey, UserAiKey.user_id)):
            db.query(model).filter(column == user_id).delete(synchronize_session=False)
        db.query(AccountLink).filter(
            or_(AccountLink.user_id == user_id, AccountLink.email == old_email)
        ).delete(synchronize_session=False)
        audit(db, None, ACTIONS["account"], detail=(
            f"Account #{user_id} anonymised {settings.retention_disabled_account_years} year(s) "
            "after it was disabled (data retention)"
        ))
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def delete_history(ids: list[int], now: datetime) -> int:
    """Deletes these history entries if still due (one statement). Commits."""
    if not ids:
        return 0
    db = SessionLocal()
    try:
        n = 0
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            still = [i for (i,) in _history_query(db, now).filter(AuditEntry.id.in_(chunk))]
            if still:
                n += db.query(AuditEntry).filter(AuditEntry.id.in_(still)).delete(synchronize_session=False)
        if n:
            audit(db, None, ACTIONS["history"], detail=(
                f"{n} history entr(ies) over {settings.retention_history_years} years old removed, "
                "not tied to a case still kept (data retention)"
            ))
        db.commit()
        return n
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def log_failure(what: str, exc: BaseException) -> None:
    """A failure, logged by its kind and where it happened only: a database
    error's message carries the statement's values (a case's data, an old
    email), which must not reach the log."""
    logger.error("Retention: %s failed (%s)\n%s", what, type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)).rstrip())


def _act(plan: Plan, now: datetime) -> tuple[dict, int]:
    """Carries the plan out, one item at a time. Returns (what was done,
    how many failed)."""
    done = {"cases": [], "public_reporters": 0, "accounts": 0, "history": 0}
    failed = 0
    for what, ids, step in (("cases", plan.cases, delete_case), ("public_reporters", plan.reporters, blank_reporter),
                            ("accounts", plan.accounts, anonymise_account)):
        for item in ids:
            try:
                result = step(item, now)
            except Exception as exc:
                failed += 1
                # The id only: it is a random key, never a plate or a name.
                log_failure(f"{what.replace('_', ' ')} item {item}", exc)
                continue
            if result is None or result is False:
                continue
            if what == "cases":
                done["cases"].append(result)
            else:
                done[what] += 1
    try:
        done["history"] = delete_history(plan.history, now)
    except Exception as exc:
        failed += 1
        log_failure("deleting the old history entries", exc)
    return done, failed


# ------------------------------------------------------------ the run


def last_report(db) -> dict | None:
    row = db.get(AppSetting, REPORT_KEY)
    if row is None or not row.value:
        return None
    try:
        report = json.loads(row.value)
    except ValueError:
        return None
    return report if isinstance(report, dict) else None


def _due_to_run(db, now: datetime, current_mode: str) -> bool:
    last = last_report(db)
    if not last or last.get("mode") != current_mode:
        return True
    at = naive_utc(last.get("at"))
    return at is None or now - at >= RUN_EVERY


def _save_report(report: dict) -> None:
    db = SessionLocal()
    try:
        text = json.dumps(report, sort_keys=True)
        row = db.get(AppSetting, REPORT_KEY)
        if row is None:
            db.add(AppSetting(key=REPORT_KEY, value=text))
        else:
            row.value = text
        db.commit()
    finally:
        db.close()


def _report(current_mode: str, now: datetime, plan: Plan, case_parts: dict, *, done: dict | None, failed: int) -> dict:
    """Counts only: never an id, plate or name."""
    acting = done is not None
    return {
        "mode": current_mode,
        "at": iso_utc(now),
        "periods": periods(),
        "max_per_run": settings.retention_max_cases_per_run,
        "max_history_per_run": settings.retention_max_history_per_run,
        "cases": {"due": plan.cases_due, "this_run": len(done["cases"]) if acting else len(plan.cases), **case_parts},
        "public_reporters": {"due": plan.reporters_due,
                             "this_run": done["public_reporters"] if acting else len(plan.reporters)},
        "accounts": {"due": plan.accounts_due, "this_run": done["accounts"] if acting else len(plan.accounts)},
        "history": {"due": plan.history_due, "this_run": done["history"] if acting else len(plan.history)},
        "held": dict(plan.held),
        "skipped": dict(plan.skipped),
        "failed": failed,
    }


def _log(report: dict) -> None:
    verb = "would" if report["mode"] == "dry_run" else "did"
    c, p, a, h = report["cases"], report["public_reporters"], report["accounts"], report["history"]
    logger.info(
        "Retention (%s): %s delete %d of %d case(s) due (%d file(s)), blank %d of %d public reporter(s), "
        "anonymise %d of %d account(s), delete %d of %d history entr(ies); held %d case(s) and %d reporter(s); "
        "skipped %d reopened, %d in progress, %d without a sign-off date; %d failed",
        report["mode"].replace("_", " "), verb, c["this_run"], c["due"], c.get("files", 0), p["this_run"], p["due"],
        a["this_run"], a["due"], h["this_run"], h["due"], report["held"]["cases"], report["held"]["public_reporters"],
        report["skipped"]["reopened"], report["skipped"]["in_progress"], report["skipped"]["no_sign_off_date"],
        report["failed"],
    )


def run(now: datetime | None = None, *, force: bool = False) -> dict | None:
    """One pass, from the cleanup sweep: the report it recorded, or None
    when the mode is off or the last run of this mode was under RUN_EVERY
    ago (force: run anyway). dry_run's only write is the report."""
    current_mode = mode()
    if current_mode == "off":
        return None
    now = _now(now)
    db = SessionLocal()
    try:
        if not force and not _due_to_run(db, now, current_mode):
            return None
        plan = make_plan(db, now)
        would = _sum_counts(case_counts(db, rid) for rid in plan.cases) if current_mode == "dry_run" else None
    finally:
        db.close()
    if current_mode == "dry_run":
        report = _report(current_mode, now, plan, would, done=None, failed=0)
    else:
        done, failed = _act(plan, now)
        report = _report(current_mode, now, plan, _sum_counts(done["cases"]), done=done, failed=failed)
    _save_report(report)
    _log(report)
    return report


# ------------------------------------------------------------ showing


def status(db) -> dict:
    """GET /admin/retention: the mode, the periods, the caps and the last
    run's counts (None before the first)."""
    return {
        "mode": mode(),
        "periods": periods(),
        "max_per_run": settings.retention_max_cases_per_run,
        "max_history_per_run": settings.retention_max_history_per_run,
        "run_every_hours": int(RUN_EVERY.total_seconds() // 3600),
        "last_run": last_report(db),
    }


def case_fields(report: Report, user) -> dict:
    """GET /reports/{id}'s "retention" block, for admins while the clean-up
    isn't off (else {}: the answer as before): the hold, and when the case
    and its public reporter's details are due -- None while it isn't signed
    off (or its date can't be read), or for a reporter not public."""
    if mode() == "off" or not getattr(user, "is_admin", False):
        return {}
    signed = signed_off_at(report)
    case_at = add_years(signed, settings.retention_case_years) if signed else None
    reporter_at = (
        add_years(signed, settings.retention_public_reporter_years)
        if signed and report.channel == PUBLIC_CHANNEL else None
    )
    return {"retention": {
        "hold": bool(report.retention_hold),
        "mode": mode(),
        "case_due_at": iso_utc(case_at) if case_at else None,
        "reporter_due_at": iso_utc(reporter_at) if reporter_at else None,
    }}
