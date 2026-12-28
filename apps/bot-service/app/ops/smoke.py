"""The deploy's deeper smoke check, run INSIDE a stack's api container
(infra/deploy.sh runs it after every deploy and with --smoke-only):

    docker exec carlink_api python -m app.ops.smoke
    docker exec carlink_staging_api python -m app.ops.smoke

  database  PRAGMA quick_check, the schema read and the write lock taken and
            given back (nothing written)
  storage   a few bytes written to STORAGE_DIR and removed
  data      (S-M7) who this process runs as; when not root, every folder of
            STORAGE_DIR and SECRETS_DIR writable by it, every file readable,
            the database's files written too (app/ops/storage_owner.py's work)
  shared AI folder  when the stack has one: every folder and file there read
            and written by this user (both stacks share it). Only a WARN
            (exit 4) when it isn't: what the OTHER stack wrote there, or the
            folder's modes, are not this release's fault (review M1)
  sign-in   through the stack, signed in: GET /api/auth/me and /api/reports
            (nginx -> api) and the /reports page (nginx -> dashboard -> api),
            as the smoke account (below), with a session made here and
            deleted straight after, whatever happens
  pdf       a made-up one-page report printed by the container's Chromium to
            a temp file; the file is checked to be a PDF, then removed

None of it calls the AI or reads or writes a real case; no session token and
no password is ever printed. One line per check ("smoke: ok ...",
"smoke: WARN ..." or "smoke: FAIL ..."), then PASS, WARN or FAIL.

exit 0: every check passed. 1: a check failed (the release's problem).
3: only the smoke account can't be used -- another account, made before
this check reserved the name, holds its username or email -- which is not
the release's fault: deploy.sh reports it loudly and never rolls back for it.
4: every check passed but the shared AI folder (a WARN): the same -- a
WARN in production (no rollback), a FAIL on staging (its AI waits).

The smoke account, deploy-smoke@carlink.invalid (username deploy-smoke,
"Deploy smoke check (automatic)"), is made here the first time it is needed
and known after that by its id, kept in app_settings "ops:smoke_account_id"
(never by its name: signup, invites and admins can't use "deploy-smoke" or a
".invalid" address, app/auth/core.py, but an account from before that might).
It is a plain "user" with no ticks, owning no case, whose stored password is
not a password hash, so no password ever signs it in. It is DISABLED except
during this check: each run first disables it and deletes its sessions (a
run that was killed may have left them), then enables it with one session
that expires in 5 minutes, and in the end deletes that and disables it again
(retried once if the database is busy). It shows in Settings > Users as a
disabled account.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

from app.ops import health

SMOKE_EMAIL = "deploy-smoke@carlink.invalid"
SMOKE_USERNAME = "deploy-smoke"
SMOKE_NAME = "Deploy smoke check (automatic)"
# The account's id, once made: how it is found (never by name or email).
SMOKE_ID_KEY = "ops:smoke_account_id"
SESSION_MINUTES = 5
EXIT_ACCOUNT = 3
EXIT_SHARED = 4
# Not a password hash (app/auth/passwords.verify_password answers False for
# anything that isn't "scrypt$..."), so no password matches it.
NO_PASSWORD = "!no-password: the deploy smoke account never signs in"
USER_AGENT = "carlink-deploy-smoke"
HTTP_TIMEOUT = 30

# A made-up report: no real person, car or case.
PDF_FIXTURE = {
    "report_id": "SMOKE-TEST",
    "category": ["Vehicle Collision or Damage"],
    "description": "Deploy smoke check: a made-up report, never saved.",
    "incident_datetime": "2026-01-01 00:00",
    "location": "Nowhere (test)",
    "vehicle_info": {"plate_number": "TEST 0000", "make": "Test", "model": "Smoke", "year": "2026"},
    "damage_summary": [
        {"part": "Front Bumper", "damage_type": "Scratch", "severity": "Minor", "repair_required": True},
    ],
    "damaged_parts": ["Front Bumper"],
    "annex_a": {"items": [
        {"part_name": "Front Bumper", "condition": "Scratch", "action": "Repair", "qty": 1, "workshop_est": 100},
    ]},
}


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib's hook
        return None


def _opener():
    # No proxies (the stack's own network), no redirects (a signed-in page
    # that sends you to /login is a failure, not a pass).
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())


def fetch(url: str, cookie: str) -> tuple[int, str, bytes]:
    """(status, Location, body) of a GET with the session cookie."""
    req = urllib.request.Request(url, headers={"Cookie": cookie, "User-Agent": USER_AGENT})
    try:
        with _opener().open(req, timeout=HTTP_TIMEOUT) as resp:
            return resp.status, resp.headers.get("Location") or "", resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Location") or "", exc.read()


# --------------------------------------------------------------------- checks

def check_database() -> str:
    path, _ = health._env_paths()
    first = health.check_database(path)
    if not first.startswith("ok") or path is None:
        return first
    import sqlite3

    con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
    try:
        rows = con.execute("pragma quick_check").fetchall()
    except sqlite3.Error as exc:
        return health._short(exc)
    finally:
        con.close()
    if rows != [("ok",)]:
        return "fail: quick_check says " + "; ".join(str(r[0]) for r in rows[:3])[:200]
    return "ok (quick_check ok, write lock taken and given back)"


def check_storage() -> str:
    _, storage = health._env_paths()
    return health.check_storage(storage)


def _safely(check) -> str:
    """A check's verdict; an error in it is its failure, never a crash."""
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 - reported as the check's failure
        return health._short(exc)


def _passing(path: str) -> bool:
    """A write in progress, made and renamed or removed in an instant:
    quota_guard's / allowance's .<name>.<x>.tmp."""
    name = os.path.basename(path)
    return name.startswith(".") and name.endswith(".tmp")


def _unusable(root: str, need_dir: int, need_file: int) -> tuple[int, list[str]]:
    """(entries looked at, the top-level names under root holding one this
    process can't use: a folder without need_dir, a file without need_file).
    Never through a symlink nor onto another filesystem (storage_owner.walk).
    Only top-level names are kept, never a file's own name. A write in
    progress (.*.tmp) is skipped, and so is an entry gone between the look
    and the test (review M1: a temp upload or a quota file's swap)."""
    import stat

    from app.ops.storage_owner import walk

    seen, bad = 0, []
    for path, st in walk(root):
        if _passing(path):
            continue
        seen += 1
        if stat.S_ISDIR(st.st_mode):
            ok = os.access(path, need_dir)
        elif stat.S_ISREG(st.st_mode):
            ok = os.access(path, need_file)
        else:
            continue
        if not ok and not os.path.lexists(path):
            continue
        if not ok:
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            top = "(the folder itself)" if rel == "." else rel.split("/", 1)[0]
            if top not in bad:
                bad.append(top)
    return seen, bad


def check_data_owner() -> str:
    """S-M7: the user this process runs as and, when it isn't root, that it
    can use everything in its volumes: every folder written, every file read,
    the database and its -wal / -shm written too."""
    if not hasattr(os, "geteuid"):
        return "ok (not Linux: not checked)"
    uid = os.geteuid()
    if uid == 0:
        return "ok (runs as root, which reads and writes everything)"
    db, storage = health._env_paths()
    total, bad = 0, []
    for label, root in (("storage", storage), ("secrets", os.environ.get("SECRETS_DIR"))):
        if root and os.path.isdir(root):
            seen, names = _unusable(root, os.R_OK | os.W_OK | os.X_OK, os.R_OK)
            total += seen
            bad += [f"{label}/{n}" for n in names]
    for suffix in ("", "-wal", "-shm"):
        # A -wal / -shm SQLite removes as the last connection closes: gone is fine.
        if (db and os.path.exists(db + suffix) and not os.access(db + suffix, os.R_OK | os.W_OK)
                and os.path.lexists(db + suffix)):
            bad.append(f"the database{suffix or ''} file")
    if bad:
        return (f"fail: uid {uid} can't use some of its data: {', '.join(bad[:4])}"
                f"{' ...' if len(bad) > 4 else ''} -- run python -m app.ops.storage_owner as root (deploy.sh does)")
    return f"ok (uid {uid}; every one of {total} entries of its volumes usable)"


def check_shared_quota() -> str:
    """S-M7: the shared AI folder, when the stack has one: this user reads
    and writes all of it (both stacks write the same files, maybe as two
    users). Not mounted when it is set: a FAIL (this stack's own config).
    Not usable: only a WARN (review M1) -- what the other stack wrote, or
    the folder's modes, never roll a good release back; meanwhile
    production uses its own window for what it can't read, staging waits."""
    raw = (os.environ.get("GEMINI_SHARED_QUOTA_DIR") or "").strip()
    if not raw:
        return "ok (this stack has no shared AI folder)"
    if not os.path.isdir(raw):
        return "fail: GEMINI_SHARED_QUOTA_DIR is set but the folder isn't mounted"
    from app.ai import quota_guard

    if quota_guard.shared_dir() is None:
        return ("warn: the folder is there but this user can't write it -- production uses its own AI window, "
                "staging's AI waits (python -m app.ops.storage_owner as root; deploy.sh does)")
    rw = os.R_OK | os.W_OK
    seen, bad = _unusable(raw, rw | os.X_OK, rw)
    if bad:
        return (f"warn: this user can't read and write {', '.join(bad[:4])} there (another stack's files?) -- "
                "python -m app.ops.storage_owner as root (deploy.sh does)")
    return f"ok ({seen} entries, all read and written by this user)"


class SmokeAccountProblem(RuntimeError):
    """The smoke account can't be made or used: not the release's fault."""


def _remember(db, mark, user) -> None:
    from app.reports.models import AppSetting

    if mark is None:
        db.add(AppSetting(key=SMOKE_ID_KEY, value=user.id))
    else:
        mark.value = user.id


def _find_account(db):
    """The smoke account by its stored id; made (disabled) when there is none
    yet. An account holding its email or username is taken as it only when
    its stored password is NO_PASSWORD -- only this code ever stores that
    (signup and admins always store a scrypt hash), so it was made here, by
    a first version that didn't keep the id. Any other holder is never
    taken over: SmokeAccountProblem, naming what to rename."""
    from sqlalchemy import or_

    from app.auth.core import audit
    from app.reports.models import AppSetting, User

    mark = db.get(AppSetting, SMOKE_ID_KEY)
    user = db.get(User, mark.value) if mark is not None and mark.value else None
    if user is not None:
        return user
    holders = db.query(User).filter(or_(User.email == SMOKE_EMAIL, User.username == SMOKE_USERNAME)).all()
    ours = [u for u in holders if u.password_hash == NO_PASSWORD]
    others = [u for u in holders if u.password_hash != NO_PASSWORD]
    if others:
        clash = "; ".join(
            (f"the account with the email {SMOKE_EMAIL}: change its email" if u.email == SMOKE_EMAIL else "")
            + (" and " if u.email == SMOKE_EMAIL and u.username == SMOKE_USERNAME else "")
            + (f"the account with the username {SMOKE_USERNAME}: change its username" if u.username == SMOKE_USERNAME else "")
            for u in others)
        raise SmokeAccountProblem(
            f"in Settings > Users, {clash} (it was made before 26 Nov 2026 reserved these); then run the smoke "
            "again. Until then the signed-in checks don't run, so a release that breaks signing in is NOT rolled back")
    if ours:
        user = ours[0]
        _remember(db, mark, user)
        audit(db, None, "user_updated",
              detail=f"{SMOKE_EMAIL}: the deploy smoke check's own account (made by its first version), now known by its id")
        db.commit()
        return user
    user = User(email=SMOKE_EMAIL, username=SMOKE_USERNAME, name=SMOKE_NAME, role="user",
                password_hash=NO_PASSWORD, active=False, must_change_password=False,
                sees_all_cases=False, ai_company_key_allowed=False, may_sign_off=False)
    db.add(user)
    db.flush()
    _remember(db, mark, user)
    audit(db, None, "user_created",
          detail=f"{SMOKE_EMAIL} (user, disabled): the deploy smoke check's own account; no password signs it in")
    db.commit()
    return user


def _switch(db, user, on: bool) -> None:
    # Whatever someone changed by hand, it stays a plain user that no
    # password opens, and is enabled only while the check runs.
    user.role = "user"
    user.password_hash = NO_PASSWORD
    user.must_change_password = False
    user.sees_all_cases = False
    user.ai_company_key_allowed = False
    user.may_sign_off = False
    user.active = on


def _switch_off(db, user) -> None:
    """Its sessions deleted, the account disabled: at the start (a killed
    run may have left it on) and at the end. Retried once when busy."""
    from sqlalchemy.exc import OperationalError

    from app.auth.core import end_user_sessions

    for attempt in (1, 2):
        try:
            end_user_sessions(db, user.id)
            _switch(db, user, False)
            db.commit()
            return
        except OperationalError:
            db.rollback()
            if attempt == 2:
                raise
            import time

            time.sleep(2)


def check_signed_in(base: str, api_prefix: str, page: str) -> list[tuple[str, str]]:
    """[(what, "ok ..." | "fail: ...")] for the signed-in requests. Raises
    SmokeAccountProblem when the account can't be used (not the release)."""
    from datetime import timedelta

    from app.auth.core import SESSION_COOKIE, create_session, token_hash, utc_now
    from app.reports.db import SessionLocal
    from app.reports.models import AuthSession

    results: list[tuple[str, str]] = []
    db = SessionLocal()
    user = None
    try:
        try:
            user = _find_account(db)
            _switch_off(db, user)
            _switch(db, user, True)
            token = create_session(db, user, ip="", user_agent=USER_AGENT)
            db.flush()
            session = db.get(AuthSession, token_hash(token))
            session.expires_at = utc_now() + timedelta(minutes=SESSION_MINUTES)
            db.commit()
        except SmokeAccountProblem:
            db.rollback()
            raise
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            db.rollback()
            return [("sign-in: a session for the smoke account", health._short(exc))]
        cookie = f"{SESSION_COOKIE}={token}"
        token = None
        base = base.rstrip("/")
        api = base + api_prefix.rstrip("/")

        def one(what: str, url: str, judge) -> None:
            try:
                status, location, body = fetch(url, cookie)
            except Exception as exc:  # noqa: BLE001 - refused, timed out, a broken answer
                results.append((what, f"fail: no answer ({health._short(exc)[6:]})"))
                return
            if 300 <= status < 400:
                results.append((what, f"fail: {status}, sent to {location[:80] or '?'}"))
            elif status != 200:
                results.append((what, f"fail: answered {status}"))
            else:
                results.append((what, judge(body)))

        def me(body: bytes) -> str:
            try:
                data = json.loads(body)
            except ValueError:
                return "fail: not JSON"
            return "ok (200, the smoke account)" if data.get("id") == user.id else "fail: another account answered"

        def reports(body: bytes) -> str:
            try:
                data = json.loads(body)
            except ValueError:
                return "fail: not JSON"
            return f"ok (200, {len(data)} case(s) of its own)" if isinstance(data, list) else "fail: not a list"

        def html(body: bytes) -> str:
            return "ok (200, the page rendered)" if b"<html" in body[:4096].lower() else "fail: 200 but no HTML page"

        one("sign-in: GET /api/auth/me through nginx", api + "/auth/me", me)
        one("sign-in: GET /api/reports through nginx", api + "/reports", reports)
        if page:
            one(f"sign-in: the {page} page through nginx and the dashboard", base + page, html)
        return results
    finally:
        if user is not None:
            try:
                _switch_off(db, user)
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                results.append(("sign-in: clean-up (session deleted, account disabled)", health._short(exc)))
        db.close()


def check_pdf() -> str:
    from app.rendering.renderer import render_pdf

    with tempfile.TemporaryDirectory(prefix="carlink-smoke-") as folder:
        out = Path(folder) / "smoke.pdf"
        try:
            render_pdf(PDF_FIXTURE, [], str(out), report_id=None, unverified=False, slot_wait=60,
                       include_photos=False)
        except Exception as exc:  # noqa: BLE001
            return health._short(exc)
        data = out.read_bytes() if out.exists() else b""
    if not data.startswith(b"%PDF-") or len(data) < 1000:
        return f"fail: not a PDF ({len(data)} bytes)"
    return f"ok (Chromium printed {len(data) // 1024} KB)"


# ----------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ops.smoke", description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="http://nginx", help="the stack's front door, from this container (default http://nginx)")
    ap.add_argument("--api-prefix", default="/api", help="where nginx serves the api (default /api)")
    ap.add_argument("--page", default="/reports", help="the dashboard page to load signed in ('' = none)")
    ap.add_argument("--skip-sign-in", action="store_true")
    ap.add_argument("--skip-pdf", action="store_true")
    args = ap.parse_args(argv)

    results: list[tuple[str, str]] = [("database", check_database()), ("storage", check_storage()),
                                      ("data: who runs, and its volumes usable", _safely(check_data_owner)),
                                      ("shared AI folder", _safely(check_shared_quota))]
    account_problem = None
    if not args.skip_sign_in:
        try:
            results += check_signed_in(args.base, args.api_prefix, args.page)
        except SmokeAccountProblem as exc:
            account_problem = str(exc)
    if not args.skip_pdf:
        results.append(("pdf: a made-up report printed by Chromium", check_pdf()))
    failed = warned = 0
    for what, verdict in results:
        if verdict.startswith("ok"):
            print(f"smoke: ok    {what}: {verdict[3:].strip(' ()') or 'ok'}")
        elif verdict.startswith("warn: "):
            warned += 1
            print(f"smoke: WARN  {what}: {verdict[6:]}")
        else:
            failed += 1
            print(f"smoke: FAIL  {what}: {verdict[6:] if verdict.startswith('fail: ') else verdict}")
    if account_problem:
        print(f"smoke: FAIL  sign-in: the smoke account can't be used: {account_problem} "
              "(an infrastructure problem, not the release's)")
    total = len(results) + (1 if account_problem else 0)
    bad = failed + (1 if account_problem else 0)
    status = "FAIL" if bad else ("WARN" if warned else "PASS")
    print(f"smoke: {status} ({total - bad - warned} of {total} ok{f', {warned} WARN' if warned else ''})")
    if failed:
        return 1
    if account_problem:
        return EXIT_ACCOUNT
    return EXIT_SHARED if warned else 0


if __name__ == "__main__":
    sys.exit(main())
