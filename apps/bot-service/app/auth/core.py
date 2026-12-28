"""Accounts, sessions and the case history.

A session is a random token in an HttpOnly cookie; the server keeps only its
SHA-256 (models.AuthSession). It ends after AUTH_SESSION_IDLE_HOURS without
use, AUTH_SESSION_MAX_DAYS after signing in, on sign-out, and when the
user's password is changed or reset or the account is disabled.
"""
import hashlib
import logging
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, delete, func, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.auth.permissions import can_view_all_cases, is_staff
from app.config import settings
from app.reports.models import AuditEntry, AuthSession, Report, User, iso_utc

logger = logging.getLogger(__name__)

# "__Host-": the browser only accepts this cookie from this exact host, over
# HTTPS, for the whole site -- so a page on some other *.sslip.io host (they
# can count as one "site") can't plant its own session cookie over ours.
# The prefix needs Secure, so plain-HTTP setups (AUTH_COOKIE_SECURE=false)
# use the bare name. The dashboard forwards either (lib/api.ts).
SESSION_COOKIE = "__Host-carlink_session" if settings.auth_cookie_secure else "carlink_session"
# "user" was called "surveyor" until 2026-10-25 (reports/db._DATA_FIXES).
ROLES = ("admin", "user")

# Wrong passwords before a 15-minute lock: at sign-in per account AND
# network (app/api/auth.py, in memory; S-L4), and per account for a
# signed-in session guessing its own current password (record_failed_login).
MAX_FAILED_LOGINS = 5
LOCKOUT = timedelta(minutes=15)
# last_seen_at is written at most this often, so a page loading 80
# thumbnails (one request each) doesn't turn every read into a write.
_TOUCH_EVERY = timedelta(minutes=1)
# Repeated edits of one case by one person within this window are one
# "edited" entry in its history, not one per save.
_EDIT_COALESCE = timedelta(minutes=30)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite hands DateTime columns back naive; they are written in UTC."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def idle_limit() -> timedelta:
    return timedelta(hours=settings.auth_session_idle_hours)


def max_age() -> timedelta:
    return timedelta(days=settings.auth_session_max_days)


# 3-30 characters: letters, numbers, dots, dashes, underscores, starting and
# ending with a letter or number. Stored lower-cased; "Wei.Kang" and
# "wei.kang" are one username.
_USERNAME = re.compile(r"[a-z0-9](?:[a-z0-9._-]{1,28})[a-z0-9]")
USERNAME_RULE = "Use 3-30 letters, numbers, dots, dashes or underscores, starting and ending with a letter or number."
# Names that would let a new account pass itself off as the system or the
# admins in the history and the top bar.
_RESERVED_USERNAMES = {
    "admin", "administrator", "root", "system", "support", "help", "staff", "owner",
    "carlink", "carlinkstudio", "security", "noreply", "no-reply", "info", "null", "undefined",
    # The deploy's smoke account (app/ops/smoke.py): nobody else may hold it.
    "deploy-smoke",
}
# The smoke account's email domain, and every ".invalid" address (RFC 2606:
# never a real mailbox): no signup, invite or admin edit may use one.
RESERVED_EMAIL = "That email address is reserved. Use another."


def reserved_email(email: str) -> bool:
    """An address no account but the deploy's smoke account may have."""
    return email.strip().lower().endswith(".invalid")
# Anywhere inside a name someone chooses for themselves ("sysadmin",
# "carlink.support"): only an admin can give out names like these.
_RESERVED_STEMS = ("admin", "carlink", "support", "staff", "owner", "system", "root", "security")
RESERVED_NAME = "That name is reserved. Choose another."


def normalize_username(username: str) -> str:
    return username.strip().lower()


def username_problem(username: str, *, self_chosen: bool = False) -> str | None:
    """Why a username (already normalized) is refused, or None. Doesn't
    check whether it's taken. self_chosen: also refuse the reserved words
    inside it (signup, invites, My account); an admin may still set them."""
    if not _USERNAME.fullmatch(username):
        return USERNAME_RULE
    if username in _RESERVED_USERNAMES:
        return "That username is reserved. Choose another."
    if self_chosen and any(stem in username for stem in _RESERVED_STEMS):
        return "That username is reserved. Choose another."
    return None


def _name_key(name: str) -> str:
    """Two names that look the same compare equal: compatibility forms,
    case and spacing folded, invisible characters dropped."""
    folded = unicodedata.normalize("NFKC", name).casefold()
    visible = "".join(ch for ch in folded if unicodedata.category(ch)[0] != "C")
    return " ".join(visible.split())


# Cyrillic and Greek letters that look like Latin ones, so "Wеi Kang" with
# a Cyrillic "е" reads as "Wei Kang" to the duplicate check. Upper and lower
# case are kept apart because they differ (Greek capital Eta looks like H,
# small eta like n). The common look-alikes only, not Unicode's whole
# confusables table (agent6 H2, L6).
_LOOKALIKES = str.maketrans({
    # Cyrillic
    "А": "A", "а": "a", "В": "B", "Е": "E", "е": "e", "К": "K", "к": "k", "М": "M", "Н": "H",
    "О": "O", "о": "o", "Р": "P", "р": "p", "С": "C", "с": "c", "Т": "T", "У": "Y", "у": "y",
    "Х": "X", "х": "x", "Ѕ": "S", "ѕ": "s", "І": "I", "і": "i", "Ј": "J", "ј": "j", "Ԁ": "D",
    "ԁ": "d", "Ԛ": "Q", "ԛ": "q", "Ԝ": "W", "ԝ": "w", "Һ": "H", "һ": "h", "Ӏ": "I", "ӏ": "l",
    "Ү": "Y", "ү": "y", "ь": "b",
    # Greek
    "Α": "A", "α": "a", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "ι": "i", "Κ": "K",
    "κ": "k", "Μ": "M", "Ν": "N", "ν": "v", "Ο": "O", "ο": "o", "Ρ": "P", "ρ": "p", "Τ": "T",
    "Υ": "Y", "υ": "u", "Χ": "X", "χ": "x", "Ϲ": "C", "ϲ": "c", "Ϳ": "J", "ϳ": "j",
    # Latin dotless i and j
    "ı": "i", "ȷ": "j",
})


# Characters that show as nothing: Unicode's Default_Ignorable_Code_Point
# list (zero-width spaces and joiners, direction marks and overrides,
# variation selectors, the Hangul fillers, tags...) plus the blank Braille
# pattern. Format (Cf) and control (Cc) characters are caught by category.
_INVISIBLE_RANGES = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x2800, 0x2800),
    (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)


def is_invisible(ch: str) -> bool:
    """A character a reader can't see (whitespace aside): a format or
    control character, or one of _INVISIBLE_RANGES."""
    if ch.isspace():
        return False
    if unicodedata.category(ch) in ("Cf", "Cc"):
        return True
    code = ord(ch)
    return any(lo <= code <= hi for lo, hi in _INVISIBLE_RANGES)


def _clash_key(name: str) -> str:
    """_name_key, with invisible characters dropped and Cyrillic and Greek
    look-alikes read as the Latin letters they look like: two names with
    the same key can't be told apart on screen."""
    text = unicodedata.normalize("NFKC", name)
    text = "".join(ch for ch in text if not is_invisible(ch)).translate(_LOOKALIKES)
    return _name_key(text)


def full_name_problem(db: Session, name: str, exclude_id: str) -> str | None:
    """Why someone can't give themselves this full name: it reads as the
    system or the admins, or it is another account's name. The name is
    printed on sign-offs and shown in the history, so it mustn't let one
    account pass for another -- by look-alike letters or invisible
    characters either (_clash_key). (Admins can still set any name.)"""
    key = _clash_key(name)
    words = re.split(r"[^a-z0-9]+", key)
    if any(stem in word for word in words for stem in _RESERVED_STEMS):
        return RESERVED_NAME
    for other_id, other_name in db.query(User.id, User.name).filter(User.id != exclude_id).all():
        if _clash_key(other_name or "") == key:
            return "Another account already uses that name. If it really is yours, ask an admin to set it."
    return None


def display_name(user) -> str:
    """How an account is named in the history: the full name, and the
    username when that differs -- the username is unique, the name isn't."""
    name = (user.name or "").strip()
    username = (getattr(user, "username", "") or "").strip()
    if username and name and _name_key(name) != username:
        return f"{name} (@{username})"
    return name or username


def anonymised_email(user_id: str) -> str:
    """What the retention clean-up leaves of an account's email
    (reports/retention.anonymise_account): no address at all."""
    return f"deleted user #{user_id}"


def anonymised_name(user_id: str) -> str:
    return f"Deleted user #{user_id}"


def is_anonymised(user) -> bool:
    """An account the retention clean-up anonymised (users.anonymised_at,
    which nothing else writes): never changed, enabled or given a password
    again (api/auth.refuse_anonymised)."""
    if user is None:
        return False
    return getattr(user, "anonymised_at", None) is not None or (getattr(user, "email", "") or "") == anonymised_email(user.id)


def username_taken(db: Session, username: str, exclude_id: str | None = None) -> bool:
    query = db.query(User).filter(User.username == username)
    if exclude_id:
        query = query.filter(User.id != exclude_id)
    return query.first() is not None


def username_from_email(db: Session, email: str) -> str:
    """A free, valid username made from an email's local part, for accounts
    that didn't choose one (from before usernames, or made by an admin)."""
    local = re.sub(r"[^a-z0-9._-]+", "", email.split("@", 1)[0].lower()).strip("._-")[:26]
    base = local if len(local) >= 3 and username_problem(local) is None else f"user{local}"[:26].strip("._-")
    if len(base) < 3:
        base = "user"
    candidate, n = base, 1
    # Not self_chosen: the reserved stems would never let "useradmin" through.
    while username_problem(candidate) is not None or username_taken(db, candidate):
        n += 1
        candidate = f"{base}{n}"
    return candidate


def normalize_email(email: str) -> str:
    return email.strip().lower()


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CurrentUser:
    """The signed-in user for one request. A plain copy rather than the ORM
    row, which is detached once the lookup's database session closes."""
    id: str
    email: str
    username: str
    name: str
    role: str
    must_change_password: bool
    qualifications: str
    license_number: str
    firm_name: str
    session_hash: str
    # The ticks an admin sets (models.User); read fresh on every request,
    # so a change applies at once. app/auth/permissions.py says what they do.
    sees_all_cases: bool = False
    ai_company_key_allowed: bool = False
    may_sign_off: bool = False

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def _current(user: User, session_hash: str) -> CurrentUser:
    return CurrentUser(
        id=user.id,
        email=user.email,
        username=user.username or "",
        name=user.name,
        role=user.role,
        must_change_password=bool(user.must_change_password),
        qualifications=user.qualifications or "",
        license_number=user.license_number or "",
        firm_name=user.firm_name or "",
        session_hash=session_hash,
        sees_all_cases=bool(user.sees_all_cases),
        ai_company_key_allowed=bool(user.ai_company_key_allowed),
        may_sign_off=bool(user.may_sign_off),
    )


def create_session(db: Session, user: User, ip: str = "", user_agent: str = "") -> str:
    """Adds the session row (the caller commits) and returns the cookie value."""
    token = secrets.token_urlsafe(32)
    now = utc_now()
    db.add(AuthSession(
        token_hash=token_hash(token),
        user_id=user.id,
        created_at=now,
        last_seen_at=now,
        expires_at=now + max_age(),
        ip=ip[:64],
        user_agent=user_agent[:256],
    ))
    return token


def resolve_session(db: Session, token: str | None) -> CurrentUser | None:
    if not token:
        return None
    session = db.get(AuthSession, token_hash(token))
    if session is None:
        return None
    now = utc_now()
    user = db.get(User, session.user_id)
    expired = as_utc(session.expires_at) <= now or as_utc(session.last_seen_at) + idle_limit() <= now
    if expired or user is None or not user.active:
        try:
            db.execute(delete(AuthSession).where(AuthSession.token_hash == session.token_hash))
            db.commit()
        except OperationalError:
            db.rollback()  # busy database; the sweep removes it later
        return None
    current = _current(user, session.token_hash)
    if now - as_utc(session.last_seen_at) >= _TOUCH_EVERY:
        # A plain UPDATE, not via the loaded row: if the session was ended
        # meanwhile (sign-out in another tab), this matches nothing instead
        # of failing the request.
        try:
            db.execute(update(AuthSession).where(AuthSession.token_hash == session.token_hash).values(last_seen_at=now))
            db.commit()
        except OperationalError:
            # Busy database (a long write elsewhere): the request still
            # counts as signed in; the next one records the activity.
            db.rollback()
    return current


def end_session(db: Session, session_hash: str) -> None:
    db.query(AuthSession).filter(AuthSession.token_hash == session_hash).delete()


def end_user_sessions(db: Session, user_id: str, keep_hash: str | None = None) -> None:
    query = db.query(AuthSession).filter(AuthSession.user_id == user_id)
    if keep_hash:
        query = query.filter(AuthSession.token_hash != keep_hash)
    query.delete()


def sweep_sessions(db: Session, now: datetime | None = None) -> int:
    """Deletes sessions that can no longer be used. Returns how many."""
    now = now or utc_now()
    stale = [
        s for s in db.query(AuthSession).all()
        if as_utc(s.expires_at) <= now or as_utc(s.last_seen_at) + idle_limit() <= now
    ]
    for s in stale:
        db.delete(s)
    db.commit()
    return len(stale)


def locked_for(user: User, now: datetime | None = None) -> timedelta | None:
    """How much longer the account is locked after too many wrong
    passwords, or None if it isn't."""
    now = now or utc_now()
    until = as_utc(user.locked_until)
    if until and until > now:
        return until - now
    return None


def record_failed_login(user: User, now: datetime | None = None) -> None:
    now = now or utc_now()
    user.failed_logins = (user.failed_logins or 0) + 1
    if user.failed_logins >= MAX_FAILED_LOGINS:
        user.locked_until = now + LOCKOUT
        user.failed_logins = 0


def record_login(user: User, now: datetime | None = None) -> None:
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now or utc_now()


def audit(
    db: Session,
    actor: CurrentUser | User | None,
    action: str,
    report_id: str | None = None,
    detail: str = "",
) -> None:
    """Adds a history entry (the caller commits)."""
    now = utc_now()
    if action == "edited" and actor and report_id:
        last = (
            db.query(AuditEntry)
            .filter(AuditEntry.report_id == report_id)
            .order_by(AuditEntry.id.desc())
            .first()
        )
        if last and last.action == "edited" and last.user_id == actor.id and now - as_utc(last.created_at) < _EDIT_COALESCE:
            last.created_at = now
            return
    db.add(AuditEntry(
        report_id=report_id,
        user_id=actor.id if actor else None,
        user_name=display_name(actor) if actor else "",
        action=action,
        detail=detail[:500],
        created_at=now,
    ))


def report_history(db: Session, report: Report) -> list[dict]:
    """The case's history, oldest first. Cases filed before sign-in existed,
    or through the Telegram bot, have no "created" entry; one is shown from
    the case itself, without a name rather than with a guessed one."""
    rows = (
        db.query(AuditEntry)
        .filter(AuditEntry.report_id == report.id)
        .order_by(AuditEntry.created_at, AuditEntry.id)
        .all()
    )
    history = [
        {"action": e.action, "user_name": e.user_name or None, "detail": e.detail or None, "at": iso_utc(e.created_at)}
        for e in rows
    ]
    if not any(e["action"] == "created" for e in history):
        via = {
            "telegram": "Filed through the Telegram bot",
            "telegram_public": "Sent by the public through the Telegram bot",
            "whatsapp": "Filed through WhatsApp",
        }.get(report.channel)
        history.insert(0, {
            "action": "created",
            "user_name": None,
            "detail": via or "Filed before sign-in was required",
            "at": iso_utc(report.created_at),
        })
    return history


def reopened_cases(db: Session, report_ids) -> set[str]:
    """Those of these cases that were signed off, reopened since, and not
    signed off again: the newer of their last "signed_off" and last
    "reopened" history entries is the reopen. A reopen with no sign-off
    before it doesn't count (POST /reports/{id}/reopen also takes a case
    nobody signed). In one query, for GET /reports' reopened. Newer by
    id: entries are numbered in the order they were written, while a
    sign-off and a reopen in the same second tie on created_at."""
    ids = [i for i in report_ids if i]
    if not ids:
        return set()
    rows = (
        db.query(
            AuditEntry.report_id,
            func.max(case((AuditEntry.action == "signed_off", AuditEntry.id))),
            func.max(case((AuditEntry.action == "reopened", AuditEntry.id))),
        )
        .filter(AuditEntry.report_id.in_(ids), AuditEntry.action.in_(("signed_off", "reopened")))
        .group_by(AuditEntry.report_id)
        .all()
    )
    return {
        report_id for report_id, signed, reopened in rows
        if signed is not None and reopened is not None and reopened > signed
    }


def user_dict(user: User) -> dict:
    """Everything the dashboard shows about an account -- never the hash."""
    return {
        "id": user.id,
        "email": user.email,
        "username": user.username or "",
        "name": user.name,
        "role": user.role,
        "active": bool(user.active),
        "must_change_password": bool(user.must_change_password),
        "qualifications": user.qualifications or "",
        "license_number": user.license_number or "",
        "firm_name": user.firm_name or "",
        "locked": locked_for(user) is not None,
        "last_login_at": iso_utc(user.last_login_at) if user.last_login_at else None,
        "created_at": iso_utc(user.created_at),
        # The ticks as set, not what they add up to (an admin has all of it
        # whatever they say).
        "sees_all_cases": bool(user.sees_all_cases),
        "ai_company_key_allowed": bool(user.ai_company_key_allowed),
        "may_sign_off": bool(user.may_sign_off),
    }


def user_dicts(db: Session, users: list[User]) -> list[dict]:
    """user_dict plus each account's case counts (open, signed off,
    drafts), own AI key ({has_key, last4, status, added_at} or None, never
    the key) and connected Telegram ({username, name, linked_at} or None),
    for the admin's Users screen -- one query each for all of them, never
    one per account."""
    from app.ai.keys import keys_by_user  # P3 "My AI key"
    from app.auth.chat_links import links_by_user  # P5 "Telegram connect"
    from app.reports.owners import case_counts

    ids = [u.id for u in users]
    counts = case_counts(db, ids)
    ai_keys = keys_by_user(db, ids)  # P3
    telegrams = links_by_user(db, ids)  # P5
    return [
        {**user_dict(u), "cases": counts[u.id], "ai_key": ai_keys.get(u.id), "telegram": telegrams.get(u.id)}
        for u in users
    ]


def me_dict(user: CurrentUser | User) -> dict:
    """What the signed-in user sees about themselves (GET /auth/me). The
    last three are what the ticks add up to, admins having all of it;
    ai_allowed also counts a working own AI key (ai/keys.ai_allowed).
    user_fields: true while INTAKE_USER_FIELDS is on (app/reports/
    user_fields.py) -- the workshop and the odometer reading are the user's
    to type in -- so the New Report wizard words its tip so before any draft
    exists; absent while off (the answer as before)."""
    from app.ai.keys import ai_allowed  # ai/keys.py imports this module
    from app.reports import user_fields

    return {
        "id": user.id,
        "email": user.email,
        "username": user.username or "",
        "name": user.name,
        "role": user.role,
        "must_change_password": bool(user.must_change_password),
        "qualifications": user.qualifications or "",
        "license_number": user.license_number or "",
        "firm_name": user.firm_name or "",
        "can_view_all_cases": can_view_all_cases(user),
        "may_sign_off": is_staff(user),
        "ai_allowed": ai_allowed(user),
        **({"user_fields": True} if user_fields.on() else {}),
    }


def active_admin_count(db: Session) -> int:
    return db.query(User).filter(User.role == "admin", User.active.is_(True)).count()
