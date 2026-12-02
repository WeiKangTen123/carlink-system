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
                             _email (data and AI draft), and the pin's
                             coordinates wherever the case's texts copied
                             them (pin_pattern); the rest of the case
                             stays. A discarded report is already deleted at
                             once (public.delete_submission), so nothing of
                             it is left to blank
    disabled accounts        anonymised 1 year after they were last
                             disabled (changed_since_disable): "Deleted
                             user #<id>",
                             no sign-in possible, no profile, sessions,
                             links or keys, and its emails, usernames,
                             names and Telegram gone from the history's
                             texts and the case data (but for what a signed
                             report printed); their cases stay theirs,
                             shown as that name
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
              entry with counts and the case id only (ACTIONS). Also sweeps
              what an overlapping render or download left of the cases it
              deleted in the last LEFTOVER_DAYS (sweep_leftovers).

Never touched: the deploy smoke check's own account (smoke_account_ids); a
case on hold (Report.retention_hold, the admin's tick on the case record),
one not signed off (open, reopened, in progress), one
signed off whose history says it was reopened since, one with an intake
session, one whose sign-off date can't be read. Ages count from the sign-off
(or the disable, for an account), never from creation; a period is over on
its anniversary: a case signed off at 10:00 on 1 Mar 2027 goes from 10:00 on
1 Mar 2034 (due_at). Each case, reporter and account is checked again in its
own transaction, after taking SQLite's write lock, so a reopen or a hold
committed a moment earlier is seen; one that fails is logged and left for the
next run. The lock is held for the rows only: a case's files are counted
before it and removed after the commit.

Run by the cleanup sweep (intake/cleanup.py) at most once a day (RUN_EVERY),
or at once when the mode changed since the last run.
"""
import ast
import calendar
import copy
import json
import logging
import re
import shutil
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import String, and_, exists, func, or_, type_coerce, update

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
# report or its Excel. Any latitude, longitude pair there goes.
PIN_COPY_KEYS = ("location", "description")
# A latitude, longitude pair as a pin gives it ("1.30521, 103.83190").
_COORDS = re.compile(r"(?:Location pin:\s*)?-?\d{1,3}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}")
# The shared pin's own coordinates are also taken out of every other text
# of the case (people involved, witnesses, a statement staff copied in),
# however many decimals the AI or a person kept: 2 to 5, rounded or cut.
PIN_DECIMALS = range(2, 6)
# What may stand between the latitude and the longitude: only a separator,
# so the two numbers are copied as a pair ("1.31, 103.83", "1.31 103.83",
# "1.31;103.83", "lat 1.3052 lon 103.8319", "lat=1.3052&lon=103.8319").
# Never any words: a pin typed as "Location pin: 1.00000, 2.00000" must not
# take "Labour 1.00 hr, paint 2.00 hr" for its copy (review L3).
_PIN_GAP = r"°?(?:[ \t]*[,;/&][ \t]*|[ \t]+)(?:(?:longitude|long|lon|lng)\b[ \t]*(?:[:=][ \t]*)?)?"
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
    add_years, for a cut-off in a query; see _late_leap_day for the one
    day it can't say alone)."""
    try:
        return now.replace(year=now.year - years)
    except ValueError:
        # now is 29 February, and that year has none: every moment of its
        # 28 February has had its anniversary (28 February) by now.
        return now.replace(year=now.year - years, month=3, day=1, hour=0, minute=0, second=0,
                           microsecond=0) - timedelta(microseconds=1)


def _late_leap_day(now: datetime, years: int) -> tuple[datetime, datetime] | None:
    """On 1 March of a year without a 29 February, (after, before): the part
    of the 29 February `years` before whose anniversary (add_years: 1 March,
    the same time) is still to come today -- later in the day than now --
    though years_before's cut-off (1 March then, at now's time) passes it.
    None on every other day."""
    if (now.month, now.day) != (3, 1) or calendar.isleap(now.year):
        return None
    then = years_before(now, years)
    if not calendar.isleap(then.year):
        return None
    return then - timedelta(days=1), then.replace(hour=0, minute=0, second=0, microsecond=0)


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


# The bot's own pin, exactly as channels/telegram_public writes it
# (f"{lat:.5f}, {lon:.5f}"). The when/where answer is free text, so a typed
# "Location pin: 1, 2" is blanked as a pin but never becomes a pattern:
# "1...2" would match all sorts of numbers in the case.
_PIN_VALUES = re.compile(re.escape(PIN_PREFIX) + r" (-?\d{1,3}\.\d{5}), (-?\d{1,3}\.\d{5})")
# Never scrubbed for a pin's copies: the sign-off as signed (the drawn
# signature is a data: URL) and the photo list.
_SCRUB_SKIP_KEYS = ("sign_off", "photo_index")
# A data: URL or a stored file's path: never a place someone wrote.
_NOT_TEXT = re.compile(r"^(?:data:|\S+\.(?:jpe?g|png|webp|heic|gif|pdf|xlsx)$)", re.IGNORECASE)


def _number_forms(text: str) -> list[str]:
    """A coordinate as it may have been copied: as the pin gave it, and
    rounded (either way at a half) or cut to PIN_DECIMALS decimals --
    "1.30521": 1.30521, 1.3052, 1.305, 1.31, 1.30 and so on. Longest first."""
    from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

    sign = "-" if text.startswith("-") else ""
    whole, _, frac = text.lstrip("-").partition(".")
    forms = {text}
    for n in PIN_DECIMALS:
        if len(frac) > n:
            forms.add(f"{sign}{whole}.{frac[:n]}")
            step = Decimal(1).scaleb(-n)
            forms.update(str(Decimal(text).quantize(step, rounding=r)) for r in (ROUND_HALF_UP, ROUND_HALF_EVEN))
    return sorted(forms, key=len, reverse=True)


def pin_pattern(when_where) -> re.Pattern | None:
    """The shared pin's own coordinates in any text, at 2 or more decimals
    (_number_forms), the latitude then the longitude with only a separator
    between them (_PIN_GAP); None when when_where
    isn't the bot's own pin (_PIN_VALUES: 5 decimals each)."""
    found = _PIN_VALUES.fullmatch(when_where.strip()) if is_pin(when_where) else None
    if found is None:
        return None
    lat, lon = ("|".join(re.escape(f) for f in _number_forms(v)) for v in found.groups())
    return re.compile(rf"(?:{re.escape(PIN_PREFIX)}\s*)?(?<![\d.])(?:{lat})(?!\d){_PIN_GAP}(?:{lon})(?!\d)")


def _scrub_strings(value, pattern: re.Pattern):
    """value (a case's data, its AI draft, or any part of them) with every
    match of pattern in its texts replaced by PIN_REMOVED. Returns (value,
    texts changed); keys are never changed, nor the sign-off, the photo
    list, a data: URL or a file's path (_SCRUB_SKIP_KEYS, _NOT_TEXT)."""
    if isinstance(value, str):
        if _NOT_TEXT.match(value):
            return value, 0
        new = pattern.sub(PIN_REMOVED, value)
        return new, int(new != value)
    if isinstance(value, dict):
        n = 0
        for key, item in value.items():
            if key in _SCRUB_SKIP_KEYS:
                continue
            value[key], m = _scrub_strings(item, pattern)
            n += m
        return value, n
    if isinstance(value, list):
        n = 0
        for i, item in enumerate(value):
            value[i], m = _scrub_strings(item, pattern)
            n += m
        return value, n
    return value, 0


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


# A history entry this soon after disabled_at is the disable's own
# (api/auth._disable stamps disabled_at, then writes "user_disabled").
DISABLE_SLACK = timedelta(minutes=1)
# What every version writes when an admin enables or disables an account:
# "<email>" or "<email>; <what happened to its open cases>".
_ENABLE_DISABLE = ("user_disabled", "user_enabled")


def changed_since_disable(db, user: User) -> datetime | None:
    """When the account was last enabled or disabled after its disabled_at,
    by the history; None when it wasn't. A version without disabled_at
    (master, after a rollback) may have enabled it and disabled it again
    without moving the date: the year then counts from that later entry
    (restamp) -- later, never earlier. Only an enable or a disable counts:
    nothing else written to the row (a wrong password typed for it, an
    admin's edit) moves the date, so no one can put the anonymising off.
    Matched by the account's email now, which only it can have held since
    disabled_at (an email changed since then is itself in the history as a
    change, not as a disable)."""
    at = naive_utc(user.disabled_at)
    if at is None or not user.email:
        return None
    latest = db.query(func.max(AuditEntry.created_at)).filter(
        AuditEntry.action.in_(_ENABLE_DISABLE),
        or_(AuditEntry.detail == user.email, AuditEntry.detail.like(f"{_like(user.email)};%", escape="\\")),
        AuditEntry.created_at > at + DISABLE_SLACK,
    ).scalar()
    return naive_utc(latest)


def smoke_account_ids(db) -> set[str]:
    """The deploy smoke check's own account (app/ops/smoke.py): kept
    disabled, enabled for a few seconds by every deploy -- never a person's,
    and never anonymised or counted here. By the id the smoke stores
    (app_settings SMOKE_ID_KEY), and by its reserved .invalid address too,
    so a missing setting changes nothing. (Its toggling writes neither
    disabled_at nor an enable or disable entry; the start-up data fix dates
    it like any disabled account, which is why it is skipped by name.)"""
    from app.ops.smoke import SMOKE_EMAIL, SMOKE_ID_KEY

    row = db.get(AppSetting, SMOKE_ID_KEY)
    ids = {row.value.strip()} if row is not None and (row.value or "").strip() else set()
    return ids | {uid for (uid,) in db.query(User.id).filter(User.email == SMOKE_EMAIL)}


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
    # Due by a disabled_at the history has a later enable or disable for
    # (changed_since_disable): skipped, and an "on" run dates the year from
    # that.
    restamp: list[str] = field(default_factory=list)
    history: list[int] = field(default_factory=list)
    history_due: int = 0
    held: dict = field(default_factory=lambda: {"cases": 0, "public_reporters": 0})
    skipped: dict = field(default_factory=lambda: {"reopened": 0, "in_progress": 0, "no_sign_off_date": 0,
                                                   "account_changed": 0})


@dataclass
class _Case:
    """What the plan reads of a signed-off case: its columns, and of its
    data and AI draft only the sign-off's status and date and the
    reporter's fields (json_extract) -- never the whole JSON, which holds
    every Annex line and the drawn signature. Enough for signed_off_at,
    _case_rule and reporter_left."""
    id: str
    status: str
    channel: str | None
    retention_hold: bool | None
    data: dict
    ai_draft: dict


def _plan_cases(db) -> list[_Case]:
    """Every case under a signed-off status word (the old "signed_off" too,
    so such a case is counted -- skipped: signed_off_at reads only "Signed
    Off" with its date -- never left unseen)."""
    j = func.json_extract
    columns = [Report.id, Report.status, Report.channel, Report.retention_hold,
               j(Report.data, "$.sign_off.status"), j(Report.data, "$.sign_off.signature_date"),
               *(j(Report.data, f"$.{k}") for k in REPORTER_KEYS), *(j(Report.ai_draft, f"$.{k}") for k in REPORTER_KEYS)]
    n = len(REPORTER_KEYS)
    out = []
    for rid, status, channel, hold, sign_status, sign_date, *who in (
            db.query(*columns).filter(Report.status.in_(SIGNED_OFF_STATUSES))):
        out.append(_Case(
            id=rid, status=status, channel=channel, retention_hold=hold,
            data={"sign_off": {"status": sign_status, "signature_date": sign_date}, **dict(zip(REPORTER_KEYS, who[:n]))},
            ai_draft=dict(zip(REPORTER_KEYS, who[n:])),
        ))
    return out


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

    rows = _plan_cases(db)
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
    restamp: list[tuple[datetime, str]] = []
    smoke = smoke_account_ids(db)
    for u in db.query(User).filter(User.active.is_(False)).all():
        if is_anonymised(u) or u.id in smoke:
            continue
        since = disabled_since(u)
        if not is_due(since, settings.retention_disabled_account_years, now):
            continue
        if changed_since_disable(db, u):
            plan.skipped["account_changed"] += 1
            restamp.append((since, u.id))
        else:
            accounts.append((since, u.id))
    accounts.sort()
    restamp.sort()
    plan.accounts_due, plan.accounts = len(accounts), [uid for _, uid in accounts[:cap]]
    plan.restamp = [uid for _, uid in restamp[:cap]]

    history = _history_query(db, now)
    plan.history_due = history.count()
    plan.history = [i for (i,) in history.order_by(AuditEntry.id).limit(settings.retention_max_history_per_run)]
    return plan


def _history_query(db, now: datetime):
    """History entries written retention_history_years ago or more, not tied
    to a case still kept: none (an account's), or one that is gone."""
    years = settings.retention_history_years
    query = db.query(AuditEntry.id).filter(
        AuditEntry.created_at <= years_before(now, years),
        or_(AuditEntry.report_id.is_(None), ~exists().where(Report.id == AuditEntry.report_id)),
    )
    late = _late_leap_day(now, years)
    if late is not None:
        query = query.filter(~and_(AuditEntry.created_at > late[0], AuditEntry.created_at < late[1]))
    return query


# ------------------------------------------------------------ counts


def _case_folders(report_id: str) -> list[Path]:
    """Where a case keeps files under storage: intake/{id}/ and every
    incidents/{year}/{month}/{id}/ (photos, thumbnails, previews, PDFs,
    Excel). None for an id that isn't one plain name (as storage/files.
    remove_incident_dirs and intake/photos.remove_intake_dir refuse)."""
    if not report_id or report_id in (".", "..") or any(c in report_id for c in "/\\:\0"):
        return []
    root = Path(settings.storage_dir)
    folders = [root / "intake" / report_id]
    incidents = root / "incidents"
    try:
        if incidents.is_dir():
            folders += [month / report_id for year in incidents.iterdir() if year.is_dir()
                        for month in year.iterdir() if month.is_dir()]
    except OSError:
        pass
    return folders


def _case_files(report_id: str) -> int:
    """How many files the case keeps (_case_folders)."""
    n = 0
    for folder in _case_folders(report_id):
        try:
            if folder.is_dir() and not folder.is_symlink():
                n += sum(1 for p in folder.rglob("*") if p.is_file())
        except OSError:
            continue
    return n


def remove_case_files(report_id: str) -> int:
    """Removes the folders of a case whose rows are already deleted and
    committed (delete_case, the leftover sweep). Never under the write
    lock: removing every photo of 50 cases can take a while on a slow disk.
    A link is never followed. Returns how many folders are left; each one
    is logged by its kind of failure (log_failure), and the leftover sweep
    tries again on the next runs."""
    left = 0
    for folder in _case_folders(report_id):
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            shutil.rmtree(folder)
        except OSError as exc:
            left += 1
            log_failure("removing a deleted case's folder", exc)
    return left


CASE_COUNT_KEYS = ("files", "ai_runs", "part_observations", "ai_accuracy", "parts_history_lines",
                   "catalogue_rows", "history_entries")


def case_counts(db, report_id: str, *, files: int | None = None) -> dict:
    """What deleting the case removes with it, by kind (counts only).
    files: counted already (delete_case counts them before the lock)."""
    ref = case_ref(report_id)

    def n(model, column, value) -> int:
        return db.query(model).filter(column == value).count()

    return {
        "files": _case_files(report_id) if files is None else files,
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
    what went (counts; "folders_left": folders that couldn't be removed),
    or None when it was no longer due (reopened, held, being worked on) and
    nothing changed. Commits.

    SQLite's write lock is held for the rows only: the files are counted
    before it (the re-check under it decides) and removed after the commit,
    so other writers never wait on the disk, and a commit that fails leaves
    the files with their rows."""
    files = _case_files(report_id)
    db = SessionLocal()
    try:
        _lock_report(db, report_id)
        report = db.get(Report, report_id)
        if not _still_due(db, report, now, reporter=False):
            db.rollback()
            return None
        counts = case_counts(db, report_id, files=files)
        delete_case_parts(db, report_id, remove_files=False)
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
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    counts["folders_left"] = remove_case_files(report_id)
    return counts


def _without_reporter(stored: dict, pin: bool, own_pin: re.Pattern | None = None) -> tuple[dict, int]:
    """A copy of a case's data (or AI draft) without the reporter's name,
    contact and email, and -- when they shared a pin -- without coordinates
    in the location and description, and without the pin's own
    coordinates (own_pin, pin_pattern) in any other text. Returns (copy,
    fields changed)."""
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
                changed[key] = _COORDS.sub(PIN_REMOVED, text)
                n += 1
        if own_pin is not None:
            changed, m = _scrub_strings(changed, own_pin)
            n += m
        location = changed.get("location")
        if isinstance(location, str) and location.strip(" .,;") == PIN_REMOVED:
            changed["location"] = None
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
        own_pin = pin_pattern(sub.when_where) if pin else None
        if sub is not None:
            for attr in ("submitter_name", "submitter_phone"):
                if _filled(getattr(sub, attr)):
                    setattr(sub, attr, "")  # NOT NULL columns
                    fields += 1
            if pin:
                sub.when_where = None
                fields += 1
            if own_pin is not None and isinstance(sub.statement, str):
                statement, n = _scrub_strings(sub.statement, own_pin)
                if n:
                    sub.statement = statement
                    fields += n
        for attr in ("data", "ai_draft"):
            stored = getattr(report, attr)
            if not isinstance(stored, dict):
                continue
            changed, n = _without_reporter(stored, pin, own_pin)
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


# ------------------------------------------------------------ an account's traces

# The profile fields a history entry about an account quotes, old and new
# ("name: 'Ada Tan' -> 'Ada Lim'": api/auth._describe_changes, Python's repr).
_PROFILE_FIELDS = ("email", "username", "name", "qualifications", "license_number", "firm_name")
_REPR = r"(?:'(?:[^'\\\n]|\\.)*'|\"(?:[^\"\\\n]|\\.)*\"|None)"
_CHANGE = re.compile(rf"\b({'|'.join(_PROFILE_FIELDS)}): ({_REPR}) -> ({_REPR})")
# Where an account's email starts the entry (user_updated, profile_updated).
_ACCOUNT_CHANGES = ("user_updated", "profile_updated")
TELEGRAM_REMOVED = "Telegram details removed (data retention)"


def _like(text: str) -> str:
    """text for a LIKE pattern, its wildcards escaped (ESCAPE '\\')."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _literal(token: str) -> str | None:
    try:
        value = ast.literal_eval(token)
    except (ValueError, SyntaxError):
        return None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _email_re(emails) -> re.Pattern | None:
    """Any of these emails as a whole address, any case: never inside a
    longer one ("ob@x.com" in "bob@x.com")."""
    if not emails:
        return None
    alts = "|".join(re.escape(e) for e in sorted(emails, key=len, reverse=True))
    return re.compile(rf"(?<![\w.+-])(?:{alts})(?![\w-]|\.\w)", re.IGNORECASE)


# An invite is written before the account exists: links last at most 7 days
# (auth/links.EXPIRY_CHOICES), so the address an account was made with is
# the account's from up to that long before.
INVITE_BEFORE = timedelta(days=7, minutes=1)
Windows = dict[str, list[tuple[datetime, datetime | None]]]


@dataclass
class Held:
    """What an account was called, and when: each email, username and name
    with the times it had it ([from, to]; to None: until now). An address
    or a username is one account's only for a time: before and after, the
    same text is someone else's."""
    emails: Windows
    usernames: Windows
    names: Windows


def _held_then(windows: list, at: datetime | None) -> bool:
    return at is not None and any(start <= at and (end is None or at <= end) for start, end in windows)


def _taken(db, column, value: str, user_id: str) -> bool:
    return db.query(User.id).filter(column == value, User.id != user_id).first() is not None


def _account_changes(db, email: str, since: datetime, until: datetime | None) -> list[tuple[datetime, str]]:
    """The profile changes recorded while this email was the account's: they
    start with it ("ada@x.com: name: 'A' -> 'B'")."""
    query = db.query(AuditEntry.created_at, AuditEntry.detail).filter(
        AuditEntry.action.in_(_ACCOUNT_CHANGES), AuditEntry.detail.like(f"{_like(email)}: %", escape="\\"),
        AuditEntry.created_at >= since)
    if until is not None:
        query = query.filter(AuditEntry.created_at <= until)
    return [(naive_utc(at), detail or "") for at, detail in query]


def _first_start(db, email: str, created: datetime) -> datetime:
    """Since when the address the account was made with is its own: up to
    INVITE_BEFORE before the account (its invite), but never before the
    moment someone else's change moved them off that address -- a move up
    to the account's own creation (a handover done in one sitting)."""
    start = created - INVITE_BEFORE
    left = db.query(func.max(AuditEntry.created_at)).filter(
        AuditEntry.action.in_(_ACCOUNT_CHANGES), AuditEntry.detail.like(f"%email: '{_like(email)}' -> %", escape="\\"),
        AuditEntry.created_at >= start, AuditEntry.created_at <= created).scalar()
    # Exclusive: the entry that moved the other holder off is theirs.
    return max(start, naive_utc(left) + timedelta(microseconds=1)) if left is not None else start


def _timeline(current: str | None, changes: list[tuple[datetime, str, str]], start: datetime) -> Windows:
    """The values a field had and when, walking its recorded changes back
    from the value it has now; a change that doesn't lead to the value then
    held is someone else's and is skipped."""
    windows: Windows = {}
    value, end = current, None
    for at, before, after in sorted(changes, key=lambda c: c[0], reverse=True):
        if after != value:
            continue
        if value:
            windows.setdefault(value, []).append((at, end))
        value, end = before, at
    if value:
        windows.setdefault(value, []).append((start, end))
    return windows


def _identity(db, user: User) -> Held:
    """What the account was called, and when (Held), from its row and the
    history. Its emails go back along the recorded changes that moved it
    from one address to the next ("new: email: 'old' -> 'new'"), each one
    its own only between those changes; an address someone else holds now
    is not followed (nor scrubbed). Its usernames and names come from the
    changes recorded while one of its addresses was its own; a username
    someone else holds now is left out."""
    created = naive_utc(user.created_at) or datetime(1970, 1, 1)
    emails: Windows = {}
    email, end = (user.email or "").lower(), None
    for _ in range(50):
        if not email:
            break
        arrived = None
        for at, detail in sorted(_account_changes(db, email, created - DISABLE_SLACK, end), key=lambda c: c[0],
                                 reverse=True):
            for field_name, before, after in _CHANGE.findall(detail):
                if field_name == "email" and (_literal(after) or "").lower() == email and _literal(before):
                    arrived = (at, _literal(before).lower())
                    break
            if arrived:
                break
        if arrived is None:
            emails.setdefault(email, []).append((_first_start(db, email, created), end))
            break
        emails.setdefault(email, []).append((arrived[0], end))
        email, end = arrived[1], arrived[0]
        if _taken(db, User.email, email, user.id):
            break
    usernames, names = [], []
    for address, windows in emails.items():
        for start, until in windows:
            for at, detail in _account_changes(db, address, start, until):
                for field_name, before, after in _CHANGE.findall(detail):
                    into = {"username": usernames, "name": names}.get(field_name)
                    if into is not None:
                        into.append((at, _literal(before), _literal(after)))
    start = created - DISABLE_SLACK
    held_usernames = {u: w for u, w in _timeline(user.username, usernames, start).items()
                      if not _taken(db, User.username, u, user.id)}
    return Held(emails, held_usernames, _timeline((user.name or "").strip() or None, names, start))


def _scrub_history(db, user_id: str, held: Held) -> int:
    """The account's emails, usernames, names and Telegram as the history
    entries' texts copied them, replaced with "deleted user #<id>" /
    "Deleted user #<id>" (the name column is renamed by anonymise_account),
    each only in an entry written while the account had it (Held):

        an entry about the account (one of its addresses in it): the
            address; the values of a profile change ("name changed"); a
            Telegram entry's whole text (its @username, name and id)
        any entry: "Assigned to <name> (@<username>)" (reports/owners.
            assigned_detail), "(@<username>)" and "@<username>'s own key"
            (the AI key refusals); "Assigned to <name>" and "invited by
            <name>" when no other account has that name now

    Other people's names, emails and handles stay (whole addresses and
    @usernames only). Returns how many entries changed."""
    anon_email, anon_name = anonymised_email(user_id), anonymised_name(user_id)
    by_email = {e: _email_re([e]) for e in held.emails}
    alone = {n for n in held.names if not _taken(db, User.name, n, user_id)}
    wanted = [AuditEntry.detail.like(f"%{_like(e)}%", escape="\\") for e in held.emails]
    wanted += [AuditEntry.detail.like(f"%@{_like(u)}%", escape="\\") for u in held.usernames]
    wanted += [AuditEntry.detail.like(f"%{what} {_like(n)}%", escape="\\") for n in alone
               for what in ("invited by", "Assigned to")]
    if not wanted:
        return 0
    changed = 0
    for entry in db.query(AuditEntry).filter(or_(*wanted)):
        at = naive_utc(entry.created_at)
        before = entry.detail or ""
        mine = [e for e, pattern in by_email.items() if _held_then(held.emails[e], at) and pattern.search(before)]
        usernames = [u for u, w in held.usernames.items() if _held_then(w, at)]
        names = sorted((n for n, w in held.names.items() if _held_then(w, at)), key=len, reverse=True)
        if mine and (entry.action or "").startswith("telegram_"):
            after = f"{anon_email}: {TELEGRAM_REMOVED}"
        else:
            after = before
            if mine:
                after = _CHANGE.sub(lambda m: f"{m.group(1)} changed", after)
                after = _email_re(mine).sub(anon_email, after)
            for u in usernames:
                for n in names:
                    after = after.replace(f"Assigned to {n} (@{u})", f"Assigned to {anon_name}")
                after = after.replace(f"(@{u})", f"({anon_name})").replace(f" @{u}'s own key", f" {anon_name}'s own key")
            for n in names:
                if n in alone:
                    after = re.sub(rf"(Assigned to |invited by ){re.escape(n)}(?=$| from the public inbox)",
                                   lambda m: m.group(1) + anon_name, after)
        if after != before:
            entry.detail = after
            changed += 1
    return changed


def _cases_naming(user_id: str) -> list[str]:
    """Cases whose data holds the account's id (its sign-offs, its review
    marks): found before the write lock, as it reads every case's data;
    anonymise_account re-reads them under the lock."""
    db = SessionLocal()
    try:
        return [rid for (rid,) in db.query(Report.id).filter(func.instr(type_coerce(Report.data, String), user_id) > 0)]
    finally:
        db.close()


def _rename_marks(value, user_id: str, name: str) -> bool:
    """Review marks this account made ({by, by_id, at}: reports/review.
    checked_mark), anywhere in a case's data, renamed. In place."""
    hit = False
    if isinstance(value, dict):
        if value.get("by_id") == user_id and "by" in value and value["by"] != name:
            value["by"] = name
            hit = True
        for item in value.values():
            hit = _rename_marks(item, user_id, name) or hit
    elif isinstance(value, list):
        for item in value:
            hit = _rename_marks(item, user_id, name) or hit
    return hit


def _scrub_cases(db, user_id: str, case_ids: list[str], username: str | None) -> int:
    """In these cases' data: a sign-off by the account keeps what the
    report printed (surveyor_name, licence, firm, the drawn signature) and
    loses the rest of who signed (signed_by_email, signed_by_username); its
    review marks name it "Deleted user #<id>". Returns cases changed."""
    anon_email, anon_name = anonymised_email(user_id), anonymised_name(user_id)
    changed = 0
    for start in range(0, len(case_ids), 500):
        for report in db.query(Report).filter(Report.id.in_(case_ids[start:start + 500])):
            if not isinstance(report.data, dict):
                continue
            data = copy.deepcopy(report.data)
            hit = False
            sign_off = data.get("sign_off")
            if isinstance(sign_off, dict) and sign_off.get("signed_by_user_id") == user_id:
                for key, value in (("signed_by_email", anon_email), ("signed_by_username", username)):
                    if key in sign_off and sign_off[key] != value:
                        sign_off[key] = value
                        hit = True
            hit = _rename_marks(data, user_id, anon_name) or hit
            if hit:
                report.data = data
                changed += 1
    return changed


def _restamp(db, user_id: str, when: datetime) -> None:
    """disabled_at becomes the later enable or disable (changed_since_disable),
    updated_at set to itself so its onupdate doesn't move."""
    db.execute(update(User).where(User.id == user_id).values(disabled_at=when, updated_at=User.updated_at)
               .execution_options(synchronize_session=False))


def restamp_disabled(user_id: str, now: datetime) -> bool:
    """An "on" run's answer to an account enabled or disabled again after
    its disabled_at (Plan.restamp): its year counts from that. False when
    it no longer applies (enabled, anonymised, or nothing later). Commits."""
    db = SessionLocal()
    try:
        _lock_user(db, user_id)
        user = db.get(User, user_id)
        later = (None if user is None or user.active or is_anonymised(user) or user_id in smoke_account_ids(db)
                 else changed_since_disable(db, user))
        if later is None:
            db.rollback()
            return False
        _restamp(db, user_id, later)
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def anonymise_account(user_id: str, now: datetime) -> bool:
    """Turns a disabled account past its period into "Deleted user #<id>":
    no email, name, profile, password, sessions, Telegram, AI key or links,
    and none of them left in the history's texts or the case data
    (_scrub_history, _scrub_cases) -- but for what a signed report printed.
    The row stays, so its cases and their history still point at it.
    False when it was no longer due (enabled again meanwhile, or enabled
    and disabled again since its disabled_at: its year then counts from
    that). Commits."""
    case_ids = _cases_naming(user_id)
    db = SessionLocal()
    try:
        _lock_user(db, user_id)
        user = db.get(User, user_id)
        if (user is None or user.active or is_anonymised(user) or user_id in smoke_account_ids(db)
                or not is_due(disabled_since(user), settings.retention_disabled_account_years, now)):
            db.rollback()
            return False
        later = changed_since_disable(db, user)
        if later is not None:
            _restamp(db, user_id, later)
            db.commit()
            return False
        held = _identity(db, user)
        current_email = user.email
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
        # Its email, username, name and Telegram in the history's texts, and
        # who signed and checked in its cases' data. What a signed report
        # printed (its sign-off's name, licence and signature) stays.
        _scrub_history(db, user_id, held)
        _scrub_cases(db, user_id, case_ids, user.username)
        # The name as the history and the catalogue rows copied it at the
        # time: their cases now say who as "Deleted user #<id>".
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
            # Its own, never an address it gave up: that may be someone else's now.
            or_(AccountLink.user_id == user_id, AccountLink.email == current_email)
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
                # The id is kept (review L8): a random key (models.gen_id),
                # never a plate or a name -- the same one the access log has
                # in every /reports/{id} -- and what finds the item to fix.
                log_failure(f"{what.replace('_', ' ')} item {item}", exc)
                continue
            if result is None or result is False:
                continue
            if what == "cases":
                # Deleted; a folder that wouldn't go is a failure too (the
                # leftover sweep tries again).
                failed += 1 if result.pop("folders_left", 0) else 0
                done["cases"].append(result)
            else:
                done[what] += 1
    for item in plan.restamp:
        try:
            restamp_disabled(item, now)
        except Exception as exc:
            failed += 1
            log_failure(f"accounts item {item} (dating its last change)", exc)
    try:
        done["history"] = delete_history(plan.history, now)
    except Exception as exc:
        failed += 1
        log_failure("deleting the old history entries", exc)
    return done, failed


# How long the leftover sweep keeps looking at a case this deleted.
LEFTOVER_DAYS = 7


def sweep_leftovers(now: datetime) -> int:
    """What came back after a case this clean-up deleted, or wouldn't go:
    a render or a download that overlapped the delete (it had read the case
    before) writes into the current month's folder, and an "exported"
    history entry after it; a folder delete_case couldn't remove. For the
    cases with a retention_deleted entry from the last LEFTOVER_DAYS and no
    Report row -- only ids this module deleted, so a case being made now is
    never touched: their history entries other than that one go, then their
    folders. The ids come from those entries (random keys, already kept 7
    years as the record of the deletion), so nothing more is stored.
    Returns how many folders are still left (each logged)."""
    db = SessionLocal()
    try:
        ids = {rid for (rid,) in db.query(AuditEntry.report_id).filter(
            AuditEntry.action == ACTIONS["case"], AuditEntry.report_id.isnot(None),
            AuditEntry.created_at >= now - timedelta(days=LEFTOVER_DAYS))}
        kept = {rid for (rid,) in db.query(Report.id).filter(Report.id.in_(sorted(ids)))} if ids else set()
        gone = sorted(ids - kept)
        if gone:
            db.query(AuditEntry).filter(AuditEntry.report_id.in_(gone), AuditEntry.action != ACTIONS["case"]).delete(
                synchronize_session=False)
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return sum(remove_case_files(rid) for rid in gone)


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
        "skipped %d reopened, %d in progress, %d without a sign-off date, %d account(s) changed since disabled; "
        "%d failed",
        report["mode"].replace("_", " "), verb, c["this_run"], c["due"], c.get("files", 0), p["this_run"], p["due"],
        a["this_run"], a["due"], h["this_run"], h["due"], report["held"]["cases"], report["held"]["public_reporters"],
        report["skipped"]["reopened"], report["skipped"]["in_progress"], report["skipped"]["no_sign_off_date"],
        report["skipped"].get("account_changed", 0), report["failed"],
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
        # Before acting: the cases deleted on earlier runs (today's are
        # looked at tomorrow, once anything overlapping them has finished).
        failed = 0
        try:
            failed += 1 if sweep_leftovers(now) else 0
        except Exception as exc:
            failed += 1
            log_failure("removing what was left of deleted cases", exc)
        done, act_failed = _act(plan, now)
        failed += act_failed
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
