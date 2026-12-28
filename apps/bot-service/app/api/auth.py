"""Sign-in, the signed-in user's own account, and user management.

    POST  /auth/login                  email or username + password -> session cookie
    POST  /auth/logout
    GET   /auth/me                     the signed-in user
    PUT   /auth/me                     own username, name and surveyor profile
    POST  /auth/password               change own password
    GET   /users                       admin: every account, with its case counts
    POST  /users                       admin: add an account (temporary password; API only)
    PATCH /users/{id}                  admin: edit, change role and ticks, disable (saying what
                                       happens to their open cases) / enable
    POST  /users/{id}/reset-password   admin: new temporary password

The first admin is created on the server (python -m app.auth.manage).
Everyone else signs up on /signup or is invited, and a forgotten password
is reset with a one-time link -- see app/api/signup.py. There is no email
service: admins send links themselves.
"""
import hashlib
import ipaddress
import re
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.ai import keys
from app.auth.chat_links import end_chat_links
from app.auth.core import (
    LOCKOUT,
    MAX_FAILED_LOGINS,
    SESSION_COOKIE,
    CurrentUser,
    active_admin_count,
    audit,
    create_session,
    end_session,
    end_user_sessions,
    full_name_problem,
    is_anonymised,
    is_invisible,
    locked_for,
    max_age,
    me_dict,
    normalize_email,
    normalize_username,
    RESERVED_EMAIL,
    record_failed_login,
    record_login,
    reserved_email,
    token_hash,
    user_dicts,
    username_from_email,
    username_problem,
    username_taken,
    utc_now,
)
from app.auth.deps import ApiError, current_user, not_allowed, require_admin
from app.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    burn_time,
    hash_password,
    password_problem,
    temporary_password,
    verify_password,
)
from app.config import settings
from app.reports.db import SessionLocal
from app.reports.models import User
from app.reports.owners import TICKS, assigned_detail, reassign_open_cases

router = APIRouter(tags=["auth"])

WRONG_CREDENTIALS = "Email, username or password is wrong."
# Plain ASCII only, checked after lower-casing. Emails aren't verified, so a
# zero-width space or a Cyrillic look-alike would otherwise make an address
# that reads exactly like someone else's in the users list. Only ever used
# with fullmatch; the ^ says so to readers and scanners (one start position,
# so no retrying from every character).
_EMAIL = re.compile(r"^[a-z0-9._%+'-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}")

# Changing your own username answers "is this one taken?", so it is limited
# per account like signup is per network.
_USERNAME_CHANGES_PER_HOUR = 10
_username_changes: dict[str, deque] = {}

# Wrong passwords at sign-in, counted three ways (S-L4, QA 23 Dec 2026). In
# memory: the API is a single process, and a restart forgetting them is
# harmless. Only wrong passwords count; signing in never does.
#   1. Per network (_ip_failures): 30 in 15 minutes from one address, on any
#      accounts, and that address is refused until they are 15 minutes old
#      -- with a right password too, or the answer would tell which guess
#      was right. 30, not fewer: staff behind one office or phone-network
#      address share it (ten people mistyping three times each in the same
#      quarter-hour stay clear), while one address still gets 2 guesses a
#      minute at most, on top of nginx's 10 sign-in requests a minute per
#      address (infra/nginx.conf). Wrong invite/reset link tokens count here
#      too (app/api/signup.py).
#   2. Per account AND network (_pair_strikes): 5 wrong (MAX_FAILED_LOGINS)
#      lock that account on that network for 15 minutes (LOCKOUT), the right
#      password included. Until 28 Dec this lock was per account only, so
#      anyone who knew a username (an admin's too) could lock its owner out
#      everywhere, again and again (S-L4); now the owner on another network
#      signs in as usual. Signing in from that network starts its count
#      again.
#   3. Per account, all networks together (_account_strikes): 50 wrong in
#      15 minutes lock the account everywhere for 15 minutes, written to the
#      account (locked_until: the users list shows it, an admin's password
#      reset clears it). With 2 capping each network at 5 a quarter-hour,
#      that takes ten networks or more at once -- a spread-out attack on one
#      account, which this still slows to 50 guesses a quarter-hour. Signing
#      in starts this count again too (as the account's failed_logins did).
# A real account's key in 2 and 3 carries a fingerprint of its password hash
# (_account_key), so a new password -- an admin's reset, a reset link, the
# server command line, the owner's own change -- starts both afresh at once,
# in any process, with nothing to clear: a person who locked themselves out
# on the office network signs in there with the new one (review of PR #162,
# M1). Names with no account get 2 and 3 exactly the same (in memory), or
# the answers would tell which emails and usernames exist.
_IP_MAX_FAILURES = 30
_IP_WINDOW_SECONDS = 15 * 60
_ACCOUNT_MAX_FAILURES = 50
_ip_failures: dict[str, deque] = {}
_ip_lock = threading.Lock()
# The clock of these limits; tests move it on instead of waiting.
_clock = time.monotonic

# Where nginx's requests come from: its container on the compose network,
# which Docker numbers from a private range, or this machine itself. The
# api's port is published nowhere (infra/docker-compose.prod.yml), so in
# production every request comes through nginx.
_PROXY_NETWORKS = tuple(ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7"))


def _address(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address((text or "").strip())
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        return ip.ipv4_mapped
    return ip


def client_ip(request: Request) -> str:
    """The visitor's address, which the sign-in and signup limits count
    against. infra/nginx.conf sets X-Real-IP to it on every /api route, over
    whatever a visitor sent: its realip settings take the last address in
    the host nginx's X-Forwarded-For, trusting only this machine and
    Docker's network, so entries a visitor wrote themselves are skipped.
    X-Real-IP is believed only when the request comes from such a proxy: a
    loopback or private address, or no network address at all (in-process,
    as Starlette's test client). A request straight from a public address
    counts against that address, whatever it claims. X-Forwarded-For itself
    is never read here."""
    peer = request.client.host if request.client else ""
    peer_ip = _address(peer)
    if peer_ip is not None and not any(peer_ip in net for net in _PROXY_NETWORKS):
        return str(peer_ip)
    real = _address(request.headers.get("x-real-ip"))
    if real is not None:
        return str(real)
    return str(peer_ip) if peer_ip is not None else peer


def _ip_blocked(ip: str) -> bool:
    now = _clock()
    with _ip_lock:
        failures = _ip_failures.get(ip)
        while failures and now - failures[0] > _IP_WINDOW_SECONDS:
            failures.popleft()
        return bool(failures) and len(failures) >= _IP_MAX_FAILURES


def _note_ip_failure(ip: str) -> None:
    with _ip_lock:
        _ip_failures.setdefault(ip, deque()).append(_clock())


class _Strikes:
    """Wrong passwords per key, in memory: `limit` of them within `window`
    seconds lock the key for `lockout` seconds, and the count starts again.
    At most `max_keys` keys are kept, the longest untouched dropped first."""

    def __init__(self, limit: int, window: float, lockout: float, max_keys: int = 20000):
        self.limit, self.window, self.lockout, self.max_keys = limit, window, lockout, max_keys
        self._keys: OrderedDict = OrderedDict()  # key -> [deque of times, locked until]

    def locked_for(self, key) -> float | None:
        now = _clock()
        with _ip_lock:
            entry = self._keys.get(key)
            if entry and entry[1] > now:
                return entry[1] - now
            return None

    def strike(self, key) -> float | None:
        """Counts one wrong password; the seconds locked if it locks the key."""
        now = _clock()
        with _ip_lock:
            entry = self._keys.pop(key, None) or [deque(), 0.0]
            self._keys[key] = entry
            if len(self._keys) > self.max_keys:
                self._keys.popitem(last=False)
            times = entry[0]
            while times and now - times[0] > self.window:
                times.popleft()
            times.append(now)
            if len(times) < self.limit:
                return None
            times.clear()
            entry[1] = now + self.lockout
            return self.lockout

    def clear(self, key) -> None:
        with _ip_lock:
            self._keys.pop(key, None)


_pair_strikes = _Strikes(MAX_FAILED_LOGINS, LOCKOUT.total_seconds(), LOCKOUT.total_seconds())
_account_strikes = _Strikes(_ACCOUNT_MAX_FAILURES, LOCKOUT.total_seconds(), LOCKOUT.total_seconds())


def _account_key(user: User | None, login_key: str) -> str:
    """The key wrong passwords count under: one per account, by email or
    by username alike, and per password -- a short fingerprint of the hash
    (salted: every new password, even the same one again, gets a new one),
    so a reset starts the counts afresh. A name with no account is a key of
    its own, counted and locked the same way."""
    if user is None:
        return f"name:{login_key}"
    mark = hashlib.sha256((user.password_hash or "").encode()).hexdigest()[:12]
    return f"user:{user.id}:{mark}"


def _profile_changes(row: User, fields: tuple[str, ...]) -> dict:
    return {f: getattr(row, f) for f in fields}


def _describe_changes(before: dict, row: User) -> str:
    """'role: surveyor -> admin; license_number: '' -> 'LIC-9'' for the
    history, so a profile or role change can be traced afterwards."""
    parts = [f"{f}: {before[f]!r} -> {getattr(row, f)!r}" for f in before if before[f] != getattr(row, f)]
    return "; ".join(parts)


_PROFILE_FIELDS = ("username", "name", "qualifications", "license_number", "firm_name")


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(max_age().total_seconds()),
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="lax",
        path="/",
    )


def _minutes(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    return f"{m} minute{'s' if m != 1 else ''}"


def _too_many_wrong(seconds: float) -> HTTPException:
    return HTTPException(status_code=429, detail=f"Too many wrong passwords. Try again in {_minutes(seconds)}.")


class LoginRequest(BaseModel):
    # Email or username: anything with an "@" is taken as an email.
    email: str = Field(max_length=320)
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


def find_by_login(db, login: str) -> tuple[User | None, str]:
    """The account an email or username belongs to, and the normalized
    form (the key unknown names are locked out under)."""
    login = unicodedata.normalize("NFKC", login)
    if "@" in login:
        email = normalize_email(login)
        return db.query(User).filter(User.email == email).first(), email
    username = username_input(login)
    return db.query(User).filter(User.username == username).first(), username


@router.post("/auth/login")
def login(body: LoginRequest, request: Request, response: Response) -> dict:
    ip = client_ip(request)
    if _ip_blocked(ip):
        raise HTTPException(status_code=429, detail="Too many wrong passwords from this network. Try again in 15 minutes.")

    db = SessionLocal()
    try:
        user, login_key = find_by_login(db, body.email)
        key = _account_key(user, login_key)
        pair = (key, ip)

        # Checked before the password, so a locked account says nothing
        # about whether a guess was right.
        if user is not None:
            locked = locked_for(user)
            wait = locked.total_seconds() if locked else None
        else:
            wait = _account_strikes.locked_for(key)
        wait = wait or _pair_strikes.locked_for(pair)
        if wait:
            raise _too_many_wrong(wait)

        if user is None or not verify_password(body.password, user.password_hash):
            if user is None:
                burn_time(body.password)
            _note_ip_failure(ip)
            wait = _pair_strikes.strike(pair)
            if _account_strikes.strike(key):
                wait = LOCKOUT.total_seconds()
                if user is not None:
                    user.locked_until = utc_now() + LOCKOUT
                    audit(db, None, "account_locked", detail=user.email)
                    db.commit()
            if wait:
                raise _too_many_wrong(wait)
            raise HTTPException(status_code=401, detail=WRONG_CREDENTIALS)

        # Same answer as a wrong password: a disabled account mustn't
        # confirm that a guessed password is right.
        if not user.active:
            raise HTTPException(status_code=401, detail=WRONG_CREDENTIALS)

        record_login(user)
        token = create_session(db, user, ip, request.headers.get("user-agent", ""))
        db.commit()
        _pair_strikes.clear(pair)
        _account_strikes.clear(key)
        _set_session_cookie(response, token)
        db.refresh(user)
        return me_dict(user)
    finally:
        db.close()


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict:
    """Public (see AuthMiddleware), so a stale cookie can always be cleared."""
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db = SessionLocal()
        try:
            end_session(db, token_hash(token))
            db.commit()
        finally:
            db.close()
    response.delete_cookie(SESSION_COOKIE, path="/", secure=settings.auth_cookie_secure, httponly=True, samesite="lax")
    # Case photos are cached for a year (/files), and they'd stay readable
    # on a shared computer after signing out. The browser calls this
    # directly (components/UserMenu.tsx), so the header reaches it.
    response.headers["Clear-Site-Data"] = '"cache", "storage"'
    return {"ok": True}


@router.get("/auth/me")
def me(user: CurrentUser = Depends(current_user)) -> dict:
    return me_dict(user)


class ProfileFields(BaseModel):
    username: Optional[str] = Field(default=None, max_length=60)
    name: Optional[str] = Field(default=None, max_length=120)
    qualifications: Optional[str] = Field(default=None, max_length=200)
    license_number: Optional[str] = Field(default=None, max_length=60)
    firm_name: Optional[str] = Field(default=None, max_length=160)


INVISIBLE_NAME = (
    "Names can't have invisible characters in them (such as a right-to-left mark). "
    "Type the name again without them."
)
INVISIBLE_USERNAME = "Usernames can't have invisible characters in them. Type it again without them."


def has_invisible(text: str) -> bool:
    """Whether text holds a character a reader can't see (core.is_invisible):
    a zero-width space, a direction mark or override, a filler letter..."""
    return any(is_invisible(ch) for ch in text)


def username_input(text: str) -> str:
    """A username as typed, in the form it is stored and looked up: NFKC
    (full-width and other compatibility letters become the plain ones),
    trimmed, lower case. Then username_issue decides whether it's allowed."""
    return normalize_username(unicodedata.normalize("NFKC", text))


def clean_full_name(text: str) -> str:
    """A full name as it is saved: NFKC, spaces collapsed. A plain 400 if
    it is empty or holds an invisible character -- a right-to-left mark can
    make one name read as another, in the history, on sign-offs and in the
    Telegram bot's "is this you?" prompt (agent6 L6). Accents, CJK and every
    other visible script are fine."""
    name = " ".join(unicodedata.normalize("NFKC", text).split())
    if has_invisible(name):
        raise HTTPException(status_code=400, detail=INVISIBLE_NAME)
    if not name:
        raise HTTPException(status_code=400, detail="Name can't be empty.")
    return name


def visible_name(text: str) -> str:
    """A name saved before clean_full_name existed (an older invite's), made
    safe without asking anyone: NFKC, invisible characters dropped, spaces
    collapsed."""
    text = unicodedata.normalize("NFKC", text or "")
    return " ".join("".join(ch for ch in text if not is_invisible(ch)).split())


def username_issue(db, username: str, exclude_id: str | None = None, *, self_chosen: bool = True) -> tuple[int, str] | None:
    """(status, message) if a normalized username can't be used, else None.
    self_chosen=False only when an admin sets it."""
    if has_invisible(username):
        return 400, INVISIBLE_USERNAME
    problem = username_problem(username, self_chosen=self_chosen)
    if problem:
        return 400, problem
    if username_taken(db, username, exclude_id):
        return 409, "That username is taken."
    return None


def _commit_or_taken(db, *, flush_only: bool = False) -> None:
    """Commit (or only flush, keeping the transaction open), turning a
    unique-index clash (the same username or email claimed a moment ago by
    someone else) into a 409 rather than a 500."""
    try:
        if flush_only:
            db.flush()
        else:
            db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That username or email was just taken by another account.")


def checked_username(db, username: str, exclude_id: str | None = None, *, self_chosen: bool = True) -> str:
    """The normalized username, or a 400/409 saying why it can't be used."""
    username = username_input(username)
    issue = username_issue(db, username, exclude_id, self_chosen=self_chosen)
    if issue:
        raise HTTPException(status_code=issue[0], detail=issue[1])
    return username


def _username_change_allowed(user_id: str) -> bool:
    now = time.monotonic()
    with _ip_lock:
        times = _username_changes.setdefault(user_id, deque())
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= _USERNAME_CHANGES_PER_HOUR:
            return False
        times.append(now)
        return True


def _apply_profile(db, row: User, body: ProfileFields, *, by_admin: bool) -> None:
    """by_admin: an admin editing an account may use reserved words and
    any full name; people naming themselves may not (core.full_name_problem)."""
    if body.username is not None:
        new = username_input(body.username)
        if new != (row.username or ""):
            if not by_admin and not _username_change_allowed(row.id):
                raise HTTPException(status_code=429, detail="Too many username changes. Try again in an hour.")
            row.username = checked_username(db, new, exclude_id=row.id, self_chosen=not by_admin)
    if body.name is not None:
        name = clean_full_name(body.name)
        if not by_admin and name != row.name:
            problem = full_name_problem(db, name, exclude_id=row.id)
            if problem:
                raise HTTPException(status_code=400, detail=problem)
        row.name = name
    for field in ("qualifications", "license_number", "firm_name"):
        value = getattr(body, field)
        if value is not None:
            setattr(row, field, value.strip())


@router.put("/auth/me")
def update_me(body: ProfileFields, user: CurrentUser = Depends(current_user)) -> dict:
    db = SessionLocal()
    try:
        row = db.get(User, user.id)
        before = _profile_changes(row, _PROFILE_FIELDS)
        _apply_profile(db, row, body, by_admin=False)
        changes = _describe_changes(before, row)
        if changes:
            # Username, name and licence show in the history and on
            # sign-offs; keep a record of every change to them.
            audit(db, user, "profile_updated", detail=f"{row.email}: {changes}")
        _commit_or_taken(db)
        db.refresh(row)
        return me_dict(row)
    finally:
        db.close()


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH)


@router.post("/auth/password")
def change_password(body: PasswordChange, user: CurrentUser = Depends(current_user)) -> dict:
    db = SessionLocal()
    try:
        row = db.get(User, user.id)
        if not verify_password(body.current_password, row.password_hash):
            # Counts toward the lockout, so a borrowed session can't be used
            # to guess the password; locking also ends every session.
            record_failed_login(row)
            if locked_for(row):
                end_user_sessions(db, row.id)
                audit(db, None, "account_locked", detail=row.email)
                db.commit()
                raise HTTPException(
                    status_code=429,
                    detail="Too many wrong passwords. You've been signed out; try again in 15 minutes.",
                )
            db.commit()
            raise HTTPException(status_code=400, detail="Your current password is wrong.")
        problem = password_problem(body.new_password, (row.name, row.username or "", row.email))
        if problem:
            raise HTTPException(status_code=400, detail=problem)
        if body.new_password == body.current_password:
            raise HTTPException(status_code=400, detail="Choose a password different from the current one.")
        row.password_hash = hash_password(body.new_password)
        row.must_change_password = False
        row.failed_logins = 0
        # Signs out every other browser, e.g. one that has the old password.
        end_user_sessions(db, row.id, keep_hash=user.session_hash)
        audit(db, user, "password_changed", detail=row.email)
        # And disconnects Telegram: whoever knew the old password may have
        # connected their own (agent6 H2). Connecting again takes a minute.
        end_chat_links(db, row.id, user, reason="password changed")
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# ---------------------------------------------------------------- admin


class NewUser(ProfileFields):
    email: str = Field(max_length=320)
    name: str = Field(max_length=120)
    role: Literal["admin", "user"] = "user"
    # The ticks, as on PATCH /users/{id}; off unless sent as true. Ignored
    # for an admin, who has all of it anyway.
    sees_all_cases: Optional[bool] = None
    ai_company_key_allowed: Optional[bool] = None
    may_sign_off: Optional[bool] = None


class UserUpdate(ProfileFields):
    email: Optional[str] = Field(default=None, max_length=320)
    role: Optional[Literal["admin", "user"]] = None
    active: Optional[bool] = None
    # The ticks (models.User, app/auth/permissions.py).
    sees_all_cases: Optional[bool] = None
    ai_company_key_allowed: Optional[bool] = None
    may_sign_off: Optional[bool] = None
    # Only with active: false, and used when it disables the account: their
    # open cases stay theirs ("keep"), become Unassigned, or go to the
    # active account open_cases_to ("move"); the response's "moved" says
    # how many. Signed-off cases and unfinished drafts stay theirs
    # whichever is chosen.
    open_cases: Literal["keep", "unassign", "move"] = "keep"
    open_cases_to: Optional[str] = Field(default=None, max_length=64)


def _apply_ticks(row: User, body: UserUpdate | NewUser) -> str:
    """Sets the ticks the request carries; returns what changed, for the
    history. Unset (None) and off read the same, so None -> off is no change."""
    changes = []
    for tick in TICKS:
        value = getattr(body, tick)
        if value is not None and bool(getattr(row, tick)) != value:
            changes.append(f"{tick}: {bool(getattr(row, tick))!r} -> {value!r}")
            setattr(row, tick, value)
    return "; ".join(changes)


def _checked_email(db, email: str, exclude_id: str | None = None) -> str:
    email = normalize_email(email)
    if not _EMAIL.fullmatch(email):
        raise HTTPException(status_code=400, detail="That doesn't look like an email address.")
    if reserved_email(email):
        raise HTTPException(status_code=400, detail=RESERVED_EMAIL)
    clash = db.query(User).filter(User.email == email)
    if exclude_id:
        clash = clash.filter(User.id != exclude_id)
    if clash.first():
        raise HTTPException(status_code=409, detail="There is already an account with that email.")
    return email


LAST_ADMIN = "Keep at least one active admin."
OWNER_INACTIVE = "That account is disabled. Enable it first, or choose someone else."
ANONYMISED = ("This account was anonymised under the data retention rule (a year after it was disabled). "
              "It can't be changed, enabled or given a password again.")


def refuse_anonymised(row: User) -> None:
    """409 account_anonymised for an account the retention clean-up has
    anonymised (auth/core.is_anonymised): no sign-in is possible with it,
    and none is made possible again."""
    if is_anonymised(row):
        raise ApiError(409, ANONYMISED, "account_anonymised")


def anonymised_meanwhile(db, row: User) -> None:
    """refuse_anonymised again once the request holds SQLite's write lock
    (it has written): the clean-up may have anonymised the account since
    the first check, and this request's write must not undo that. A
    column, not the row: anonymised_at is never written here. Refused with
    everything rolled back."""
    if db.query(User.anonymised_at).filter(User.id == row.id).scalar() is not None:
        db.rollback()
        raise ApiError(409, ANONYMISED, "account_anonymised")


def case_recipient(db, user_id: str, from_user_id: str) -> User:
    """The account someone's cases are to go to (disabling them here, POST
    /reports/reassign), or why it can't be: like PATCH /reports/{id}/owner,
    a disabled account is 409 owner_inactive."""
    if user_id == from_user_id:
        raise ApiError(422, "Choose someone else to give the cases to.", "same_owner")
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="The account to give the cases to wasn't found.")
    if not target.active:
        raise ApiError(409, OWNER_INACTIVE, "owner_inactive")
    return target


def recipient_still_active(db, recipient: User | None) -> None:
    """case_recipient again, once the request holds SQLite's write lock (it
    has written): the account may have been disabled since the first check,
    and must not end up owning the cases. Refused with everything rolled
    back, so nothing moves."""
    if recipient is None:
        return
    # A column, not db.get: that would answer from the row loaded earlier.
    if not db.query(User.active).filter(User.id == recipient.id).scalar():
        db.rollback()
        raise ApiError(409, OWNER_INACTIVE, "owner_inactive")


def _disable(db, row: User, admin: CurrentUser, open_cases: str, recipient: User | None) -> int | None:
    """Turns an account off. Everything goes into the caller's one commit,
    so a failure part-way leaves the account, its sessions and its cases
    as they were. Returns how many open cases moved, or None for "keep"."""
    row.active = False
    # What the retention clean-up counts the account's year from
    # (reports/retention.py); cleared when it is enabled again.
    row.disabled_at = utc_now()
    end_user_sessions(db, row.id)
    moved, outcome = None, ""
    if open_cases != "keep":
        # "unassign" has no recipient: the cases become Unassigned.
        moved = reassign_open_cases(db, row.id, recipient, admin)
        outcome = f"{moved} open case{'s' if moved != 1 else ''}: {assigned_detail(recipient)}"
    # Their own AI key goes too, in this same transaction: a disabled
    # account's key is never used, and isn't kept for later.
    keys.delete_user_key(db, row.id, admin, action="ai_key_removed_by_admin", reason="account disabled")
    # So do their Telegram link and any open code: enabling the account
    # again doesn't reconnect it.
    end_chat_links(db, row.id, admin, reason="account disabled")
    audit(db, admin, "user_disabled", detail="; ".join(filter(None, [row.email, outcome])))
    return moved


@router.get("/users")
def list_users(admin: CurrentUser = Depends(require_admin)) -> list[dict]:
    db = SessionLocal()
    try:
        return user_dicts(db, db.query(User).order_by(User.active.desc(), User.username, User.name).all())
    finally:
        db.close()


@router.post("/users")
def create_user(body: NewUser, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        password = temporary_password()
        email = _checked_email(db, body.email)
        row = User(
            email=email,
            username=checked_username(db, body.username, self_chosen=False) if body.username else username_from_email(db, email),
            name="",
            role=body.role,
            password_hash=hash_password(password),
            must_change_password=True,
        )
        body.username = None  # already applied
        _apply_profile(db, row, body, by_admin=True)
        # Recorded the way PATCH records them: "sees_all_cases: False -> True".
        ticks = "" if row.role == "admin" else _apply_ticks(row, body)
        db.add(row)
        audit(db, admin, "user_created", detail="; ".join(filter(None, [f"{row.email} ({row.role})", ticks])))
        _commit_or_taken(db)
        db.refresh(row)
        return {"user": user_dicts(db, [row])[0], "temporary_password": password}
    finally:
        db.close()


@router.patch("/users/{user_id}")
def update_user(user_id: str, body: UserUpdate, admin: CurrentUser = Depends(require_admin)) -> dict:
    """One commit for the whole request, disabling included: a refusal or a
    failure part-way changes nothing. Returns the account as GET /users
    shows it, plus "moved" (how many open cases went) when a disable
    applied an open_cases choice other than keep."""
    db = SessionLocal()
    try:
        row = db.get(User, user_id)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found.")
        refuse_anonymised(row)
        if row.id == admin.id and body.role is not None and body.role != row.role:
            # Even with another admin about: a mistaken click would lock
            # them out of the very screen that could undo it.
            raise not_allowed("You can't change your own role.")
        if body.active is False and row.id == admin.id:
            raise HTTPException(status_code=409, detail="You can't disable your own account.")
        losing_admin = row.role == "admin" and row.active and (body.role == "user" or body.active is False)
        if losing_admin and active_admin_count(db) <= 1:
            raise HTTPException(status_code=409, detail=LAST_ADMIN)
        if body.open_cases != "keep" and body.active is not False:
            raise HTTPException(status_code=422, detail="open_cases goes with disabling the account (active: false).")
        recipient = None
        if body.open_cases == "move" and row.active and body.active is False:
            if not body.open_cases_to:
                raise ApiError(422, "Choose who gets their open cases.", "owner_required")
            recipient = case_recipient(db, body.open_cases_to, row.id)

        before = _profile_changes(row, ("email", "role") + _PROFILE_FIELDS)
        if body.email is not None:
            row.email = _checked_email(db, body.email, exclude_id=row.id)
        if body.role is not None:
            row.role = body.role
        _apply_profile(db, row, body, by_admin=True)
        changes = "; ".join(filter(None, [_describe_changes(before, row), _apply_ticks(row, body)]))
        if changes:
            audit(db, admin, "user_updated", detail=f"{row.email}: {changes}")
        moved = None
        if body.active is not None and body.active != row.active:
            if body.active:
                row.active = True
                row.disabled_at = None
                audit(db, admin, "user_enabled", detail=row.email)
            else:
                moved = _disable(db, row, admin, body.open_cases, recipient)

        # The checks above read before anything was written, so two admins
        # disabling or demoting each other at the same moment would both
        # pass the count, and the recipient may be disabled meanwhile.
        # Flushing takes SQLite's write lock (other writers wait for this
        # commit), so what is read from here on holds until the commit.
        _commit_or_taken(db, flush_only=True)
        anonymised_meanwhile(db, row)
        if losing_admin and active_admin_count(db) < 1:
            db.rollback()
            raise HTTPException(status_code=409, detail=LAST_ADMIN)
        recipient_still_active(db, recipient)
        _commit_or_taken(db)
        db.refresh(row)
        account = user_dicts(db, [row])[0]
        if moved is not None:
            account["moved"] = moved
        return account
    finally:
        db.close()


@router.post("/users/{user_id}/reset-password")
def reset_password(user_id: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        row = db.get(User, user_id)
        if row is None:
            raise HTTPException(status_code=404, detail="User not found.")
        refuse_anonymised(row)
        if row.id == admin.id:
            raise HTTPException(status_code=409, detail="Use Change password for your own account.")
        password = temporary_password()
        row.password_hash = hash_password(password)
        row.must_change_password = True
        row.failed_logins = 0
        row.locked_until = None
        end_user_sessions(db, row.id)
        audit(db, admin, "password_reset", detail=row.email)
        end_chat_links(db, row.id, admin, reason="password reset by an admin")
        db.flush()
        anonymised_meanwhile(db, row)
        db.commit()
        db.refresh(row)
        return {"user": user_dicts(db, [row])[0], "temporary_password": password}
    finally:
        db.close()

