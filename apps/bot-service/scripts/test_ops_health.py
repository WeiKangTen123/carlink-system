"""app/ops: the deep health check (GET /health/deep, python -m app.ops.health)
and the deploy's in-container smoke (python -m app.ops.smoke).

    python scripts/test_ops_health.py

1. The checks: a good database and storage pass; a missing database (never
   created), a file that isn't a database, a write lock held elsewhere, a
   missing or unwritable storage folder fail -- with no path in the words;
   the probe file is removed; results are cached; "local" means the
   container itself, never a request through nginx.
2. GET /health is unchanged; GET /health/deep answers 404 unless asked from
   127.0.0.1 without proxy headers, needs no session, 200 / 503; the access
   log drops passing probes only.
3. python -m app.ops.health: exit 0 / 1, here and over --http.
4. The smoke, against the real api (uvicorn) behind a small stand-in for
   nginx and the dashboard: signed-in /api/auth/me, /api/reports and
   /reports pass; the smoke account is made once (one history entry),
   disabled, with no password that works, no session left, whatever someone
   changed by hand; no token in the output; a redirect to /login or a
   front door that doesn't answer fails it and still cleans up; the PDF
   is a real Chromium print, removed after. Review M6/L1: the account is
   found by its stored id, never taken over -- an older account holding its
   name makes the smoke exit 3 (not the release's fault); signup, invites
   and admins can't use "deploy-smoke" or a ".invalid" email; a run first
   ends the sessions a killed run left, and its own session lasts 5 min.
5. Review M7: the api marks its database with its stack (app_settings
   "ops:stack") at start-up.
No AI call, no network beyond 127.0.0.1.
"""
import contextlib
import io
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = Path(tempfile.mkdtemp(prefix="ops-health-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str(_tmp / "storage")
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'ops.db').as_posix()}"
os.environ["SECRETS_DIR"] = str(_tmp / "secrets")
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.api import main as api_main  # noqa: E402
from app.api.main import app  # noqa: E402
from app.auth.passwords import verify_password  # noqa: E402
from app.ops import health, smoke  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AppSetting, AuditEntry, AuthSession, User  # noqa: E402

init_db()
DB_PATH = str(_tmp / "ops.db")
FAILURES: list[str] = []
PASSED = [0]


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(detail)[-1200:]}" if detail else ""))
    return bool(cond)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- 1. checks

def checks() -> None:
    print("\n1. the checks")
    check(health.check_database(DB_PATH) == "ok", "a good database: ok")
    missing = _tmp / "missing.db"
    got = health.check_database(str(missing))
    check(got == "fail: no database file" and not missing.exists(), "a missing database fails, and is never created", got)
    garbage = _tmp / "garbage.db"
    garbage.write_bytes(b"not a database " * 400)
    got = health.check_database(str(garbage))
    check(got.startswith("fail:") and str(_tmp) not in got and "garbage" not in got,
          "a file that isn't a database fails, without its path in the words", got)
    holder = sqlite3.connect(DB_PATH, isolation_level=None)
    holder.execute("begin immediate")
    try:
        started = time.monotonic()
        got = health.check_database(DB_PATH, timeout=0.3)
        took = time.monotonic() - started
    finally:
        holder.execute("rollback")
        holder.close()
    check(got.startswith("fail:") and "locked" in got and took < 3,
          "the write lock held elsewhere: fails within its time limit", f"{got} ({took:.1f}s)")
    check(health.check_database(None).startswith("ok"), "not SQLite: not checked here (ok)")
    storage = _tmp / "storage"
    check(health.check_storage(str(storage)) == "ok" and not list(storage.glob(".health-*")),
          "storage writable: ok, and the probe file is gone")
    check(health.check_storage(str(_tmp / "nope")) == "fail: no storage folder", "a missing storage folder fails")
    check(health.check_storage(str(garbage)) == "fail: no storage folder", "a file instead of the folder fails")
    check(health.check_storage("").startswith("fail"), "no storage folder set fails")
    r = health.run_checks(DB_PATH, str(storage))
    check(r == {"status": "ok", "checks": {"database": "ok", "storage": "ok"}}, "run_checks: ok", r)
    r = health.run_checks(str(missing), str(storage))
    check(r["status"] == "fail" and r["checks"]["storage"] == "ok", "one failing check: status fail", r)
    check(health.sqlite_path("sqlite:////app/storage/carlink.db") == "/app/storage/carlink.db"
          and health.sqlite_path("sqlite:///C:/x/y.db") == "C:/x/y.db"
          and health.sqlite_path("sqlite:///:memory:") is None and health.sqlite_path("postgresql://x") is None,
          "sqlite_path reads the compose file's URL")

    calls = []
    real = health.run_checks
    health.run_checks = lambda db, st: calls.append(1) or {"status": "ok", "checks": {}}
    try:
        health._last = None
        health.deep_status(DB_PATH, str(storage))
        health.deep_status(DB_PATH, str(storage))
        cached = len(calls)
        health.deep_status(DB_PATH, str(storage), max_age=0)
    finally:
        health.run_checks = real
        health._last = None
    check(cached == 1 and len(calls) == 2, "deep_status: one run per few seconds (cached), then again", repr(calls))
    for host, headers, want in (("127.0.0.1", {}, True), ("::1", {}, True), ("172.18.0.5", {}, False),
                                ("127.0.0.1", {"x-real-ip": "203.0.113.9"}, False),
                                ("127.0.0.1", {"x-forwarded-for": "203.0.113.9"}, False), (None, {}, False),
                                ("testclient", {}, False)):
        check(health.is_local(host, headers) is want, f"is_local({host!r}, {sorted(headers)}) is {want}")


# ---------------------------------------------------------------- 2. the route

def route() -> None:
    print("\n2. GET /health and GET /health/deep")
    health._last = None
    with TestClient(app) as outside:
        r = outside.get("/health")
        check(r.status_code == 200 and r.json() == {"status": "ok"}, "GET /health: unchanged", r.text)
        r = outside.get("/health/deep")
        check(r.status_code == 404, "GET /health/deep from anywhere but the container: 404 (no session asked)", r.text)
    with TestClient(app, client=("127.0.0.1", 50000)) as inside:
        r = inside.get("/health/deep")
        body = r.json()
        check(r.status_code == 200 and body == {"status": "ok", "checks": {"database": "ok", "storage": "ok"}},
              "from 127.0.0.1: 200, database and storage ok, no session needed", r.text)
        check(str(_tmp) not in r.text, "no path in the answer")
        r = inside.get("/health/deep", headers={"X-Real-IP": "203.0.113.9", "X-Forwarded-For": "203.0.113.9"})
        check(r.status_code == 404, "through nginx (its X-Real-IP / X-Forwarded-For): 404", r.text)
        health._last = None
        real = api_main.ops_health.run_checks
        api_main.ops_health.run_checks = lambda db, st: {"status": "fail", "checks": {"database": "fail: disk I/O error", "storage": "ok"}}
        seen = []
        handler = logging.Handler()
        handler.emit = lambda rec: seen.append(rec.getMessage())
        logging.getLogger("app.api.main").addHandler(handler)
        try:
            r = inside.get("/health/deep")
        finally:
            api_main.ops_health.run_checks = real
            logging.getLogger("app.api.main").removeHandler(handler)
            health._last = None
        check(r.status_code == 503 and r.json()["status"] == "fail", "a failing check: 503", r.text)
        check(r.json()["checks"] == {"database": "fail", "storage": "ok"} and "I/O" not in r.text,
              "... the answer names the failing check only, never the error's text (CodeQL #55)", r.text)
        check(any("Deep health check failed" in m and "disk I/O error" in m for m in seen),
              "... and a warning in the log (not an ERROR) keeps the why", repr(seen))
    quiet = api_main._QuietHealthProbes()

    def rec(path, status):
        return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                                 ("127.0.0.1:5", "GET", path, "1.1", status), None)
    check(not quiet.filter(rec("/health/deep", 200)) and not quiet.filter(rec("/health", 200)),
          "the access log drops passing health probes")
    check(quiet.filter(rec("/health/deep", 503)) and quiet.filter(rec("/reports", 200)),
          "... but keeps a failing probe and every other request")
    check(any(isinstance(f, api_main._QuietHealthProbes) for f in logging.getLogger("uvicorn.access").filters),
          "the filter is on uvicorn's access logger")


# ---------------------------------------------------------------- 3. the CLI

class _Stub(BaseHTTPRequestHandler):
    status = 200
    body = b'{"status": "ok", "checks": {"database": "ok", "storage": "ok"}}'

    def do_GET(self):  # noqa: N802
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *args):
        pass


def cli() -> None:
    print("\n3. python -m app.ops.health")
    env = dict(os.environ)

    def run(*args, **extra):
        e = dict(env, **extra)
        return subprocess.run([sys.executable, "-m", "app.ops.health", *args], cwd=ROOT, env=e,
                              capture_output=True, text=True, timeout=60)
    r = run()
    check(r.returncode == 0 and r.stdout.startswith("health: ok"), "here: exit 0 (the bot's healthcheck)", r.stdout + r.stderr)
    r = run(STORAGE_DIR=str(_tmp / "nope"))
    check(r.returncode == 1 and "health: fail" in r.stdout, "storage missing: exit 1", r.stdout + r.stderr)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/health/deep"
    try:
        r = run("--http", url)
        check(r.returncode == 0 and "HTTP 200" in r.stdout, "--http: 200 ok -> exit 0 (the api's healthcheck)", r.stdout + r.stderr)
        _Stub.status, _Stub.body = 503, b'{"status": "fail", "checks": {"database": "fail: locked"}}'
        r = run("--http", url)
        check(r.returncode == 1 and "HTTP 503" in r.stdout and "locked" in r.stdout, "--http: 503 -> exit 1", r.stdout)
    finally:
        server.shutdown()
    r = run("--http", f"http://127.0.0.1:{free_port()}/health/deep")
    check(r.returncode == 1 and "no answer" in r.stdout, "--http: nothing listening -> exit 1", r.stdout + r.stderr)


# ---------------------------------------------------------------- 4. the smoke

API_PORT = [0]
PAGE_MODE = ["ok"]
SEEN_COOKIES: list[str] = []
# The smoke account's sessions while the check runs (count, longest life in s).
SESSIONS_SEEN: list[tuple[int, float]] = []


def smoke_sessions_now() -> tuple[int, float]:
    from datetime import datetime, timezone
    db = SessionLocal()
    try:
        users = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).all()
        if not users:
            return (0, 0.0)
        rows = db.query(AuthSession).filter(AuthSession.user_id == users[0].id).all()
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return (len(rows), max(((r.expires_at - now).total_seconds() for r in rows), default=0.0))
    finally:
        db.close()


class _FrontDoor(BaseHTTPRequestHandler):
    """nginx + the dashboard, in small: /api/* goes to the api with the
    prefix taken off; /reports asks the api who is signed in and renders a
    page, or sends the browser to /login."""

    def do_GET(self):  # noqa: N802
        cookie = self.headers.get("Cookie", "")
        SEEN_COOKIES.append(cookie)
        if self.path == "/api/auth/me":
            SESSIONS_SEEN.append(smoke_sessions_now())
        api = f"http://127.0.0.1:{API_PORT[0]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if self.path.startswith("/api/"):
            req = urllib.request.Request(api + self.path[len("/api"):], headers={"Cookie": cookie, "X-Real-IP": "127.0.0.1"})
            try:
                with opener.open(req, timeout=20) as resp:
                    status, body = resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                status, body = exc.code, exc.read()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/reports":
            try:
                with opener.open(urllib.request.Request(api + "/auth/me", headers={"Cookie": cookie}), timeout=20) as resp:
                    signed_in = resp.status == 200
            except urllib.error.HTTPError:
                signed_in = False
            if signed_in and PAGE_MODE[0] == "ok":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<!DOCTYPE html><html><body>Cases</body></html>")
            else:
                self.send_response(307)
                self.send_header("Location", "/login?next=%2Freports")
                self.end_headers()
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


def smoke_account_state() -> dict:
    db = SessionLocal()
    try:
        users = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).all()
        u = users[0] if users else None
        sessions = db.query(AuthSession).filter(AuthSession.user_id == u.id).count() if u else None
        audits = db.query(AuditEntry).filter(AuditEntry.action == "user_created",
                                             AuditEntry.detail.contains(smoke.SMOKE_EMAIL)).count()
        return {"n": len(users), "active": u.active if u else None, "role": u.role if u else None,
                "hash": u.password_hash if u else None, "sessions": sessions, "audits": audits,
                "username": u.username if u else None, "ticks": (u.sees_all_cases, u.may_sign_off, u.ai_company_key_allowed) if u else None}
    finally:
        db.close()


def run_smoke(*args) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = smoke.main(list(args))
    return code, buf.getvalue()


def smoke_command() -> None:
    print("\n4. python -m app.ops.smoke against the real api behind a stand-in front door")
    API_PORT[0] = free_port()
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1",
                             "--port", str(API_PORT[0])], cwd=str(ROOT), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines: list[str] = []
    threading.Thread(target=lambda: lines.extend(iter(proc.stdout.readline, "")), daemon=True).start()
    door = ThreadingHTTPServer(("127.0.0.1", 0), _FrontDoor)
    threading.Thread(target=door.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{door.server_address[1]}"
    try:
        # "Uvicorn running on" is logged once the port is open; "Application
        # startup complete" comes before that (scripts/test_ai_keys.py
        # uvicorn_logging says more).
        deadline = time.time() + 90
        while time.time() < deadline and not any("Uvicorn running on" in x for x in lines):
            time.sleep(0.2)
        if not check(any("Uvicorn running on" in x for x in lines), "uvicorn starts the api", "".join(lines)[-500:]):
            return
        # A smoke account made by the first version (no stored id): adopted.
        db = SessionLocal()
        try:
            first = User(email=smoke.SMOKE_EMAIL, username=smoke.SMOKE_USERNAME, name=smoke.SMOKE_NAME, role="user",
                         password_hash=smoke.NO_PASSWORD, active=False)
            db.add(first)
            db.commit()
            first_id = first.id
        finally:
            db.close()
        code, out = run_smoke("--base", base, "--skip-pdf")
        db = SessionLocal()
        try:
            mark = db.get(AppSetting, smoke.SMOKE_ID_KEY)
            n = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).count()
            check(code == 0 and mark is not None and mark.value == first_id and n == 1,
                  "a smoke account made by the first version (no stored id, its unmatchable password): adopted, "
                  "its id stored, no second account (second review N5)", out)
            # Back to a fresh start for the clash test below.
            db.delete(db.get(AppSetting, smoke.SMOKE_ID_KEY))
            for s in db.query(AuthSession).filter(AuthSession.user_id == first_id).all():
                db.delete(s)
            db.delete(db.get(User, first_id))
            db.commit()
        finally:
            db.close()
        # An account made before this release holds the smoke account's username.
        from app.auth.passwords import hash_password
        db = SessionLocal()
        try:
            other = User(email="someone@example.com", username="deploy-smoke", name="Someone", role="user",
                         password_hash=hash_password("a long enough test password 42"), active=True)
            db.add(other)
            db.commit()
            other_id, other_hash = other.id, other.password_hash
        finally:
            db.close()
        code, out = run_smoke("--base", base, "--skip-pdf")
        db = SessionLocal()
        try:
            o = db.get(User, other_id)
            kept = (o.active, o.password_hash == other_hash, o.email, o.username)
            made = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).count()
        finally:
            db.close()
        check(code == smoke.EXIT_ACCOUNT and "can't be used" in out and "not the release's" in out
              and "change its username" in out and "NOT rolled back" in out,
              "an older account holds the username: the smoke exits 3, says what to rename and what that leaves unchecked",
              out)
        check(kept == (True, True, "someone@example.com", "deploy-smoke") and made == 0,
              "... and never takes that account over, nor makes a second one", repr((kept, made)))
        db = SessionLocal()
        try:
            o = db.get(User, other_id)
            o.username = "someone-else"
            db.commit()
        finally:
            db.close()
        code, out = run_smoke("--base", base, "--skip-pdf")
        check(code == 0 and "smoke: PASS" in out, "signed in through the stack: PASS", out)
        for words in ("ok    sign-in: GET /api/auth/me through nginx: 200, the smoke account",
                      "ok    sign-in: GET /api/reports through nginx: 200, 0 case(s) of its own",
                      "ok    sign-in: the /reports page through nginx and the dashboard: 200, the page rendered",
                      "ok    database: quick_check ok", "ok    storage"):
            check(words in out, f"... {words.split(': ', 1)[0].replace('ok    ', '')}", out)
        check(any("carlink_session=" in c for c in SEEN_COOKIES), "the session went as the cookie the app reads")
        state = smoke_account_state()
        check(state["n"] == 1 and state["active"] is False and state["role"] == "user" and state["username"] == "deploy-smoke"
              and state["ticks"] == (False, False, False), "the smoke account: one plain user, disabled at rest", repr(state))
        check(state["sessions"] == 0, "... with no session left", repr(state))
        check(state["hash"] == smoke.NO_PASSWORD and not verify_password("anything at all", state["hash"])
              and not verify_password(smoke.NO_PASSWORD, state["hash"]),
              "... and no password that works", repr(state["hash"]))
        check(state["audits"] == 1, "... made once, with one history entry", repr(state))
        db = SessionLocal()
        try:
            mark = db.get(AppSetting, smoke.SMOKE_ID_KEY)
            u = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).first()
            check(mark is not None and u is not None and mark.value == u.id,
                  "... known from then on by its stored id (app_settings ops:smoke_account_id), not its name")
        finally:
            db.close()
        check(SESSIONS_SEEN and SESSIONS_SEEN[-1][0] == 1 and 0 < SESSIONS_SEEN[-1][1] <= 5 * 60 + 5,
              "during the check: one session, which expires within 5 minutes", repr(SESSIONS_SEEN[-3:]))
        check(not re.search(r"[A-Za-z0-9_-]{40,}", out), "no token-like string in the output", out)
        with TestClient(app) as anon:
            r = anon.post("/auth/login", json={"email": "deploy-smoke", "password": "anything at all"})
            r2 = anon.post("/auth/login", json={"email": smoke.SMOKE_EMAIL, "password": smoke.NO_PASSWORD})
            jar = dict(anon.cookies)
        check(r.status_code in (401, 403) and r2.status_code in (401, 403) and not jar,
              "signing in as the smoke account is refused (by username or email, any password)",
              f"{r.status_code} {r.text[:120]} / {r2.status_code} {r2.text[:120]}")

        # A run killed half-way left the account on, with a session.
        from app.auth.core import create_session
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).first()
            u.active = True
            create_session(db, u, ip="", user_agent="left by a killed run")
            db.commit()
        finally:
            db.close()
        SESSIONS_SEEN.clear()
        code, out = run_smoke("--base", base, "--skip-pdf")
        state = smoke_account_state()
        check(code == 0 and state["n"] == 1 and state["audits"] == 1 and state["active"] is False,
              "a second run: the same account, no new history entry", repr(state))
        check(SESSIONS_SEEN and SESSIONS_SEEN[0][0] == 1 and state["sessions"] == 0,
              "... a killed run's leftover session is gone before the check's own one starts, and none is left after",
              repr((SESSIONS_SEEN, state)))

        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == smoke.SMOKE_EMAIL).first()
            u.role, u.may_sign_off, u.must_change_password, u.active = "admin", True, True, True
            u.password_hash = "scrypt$16384$8$1$c2FsdA==$ZGlnZXN0"
            db.commit()
        finally:
            db.close()
        code, out = run_smoke("--base", base, "--skip-pdf")
        state = smoke_account_state()
        check(code == 0 and state["role"] == "user" and state["active"] is False and state["hash"] == smoke.NO_PASSWORD
              and state["ticks"] == (False, False, False),
              "made an admin with a password by hand: the next run puts it back (plain user, disabled, no password)", repr(state))

        PAGE_MODE[0] = "redirect"
        code, out = run_smoke("--base", base, "--skip-pdf")
        PAGE_MODE[0] = "ok"
        state = smoke_account_state()
        check(code == 1 and "FAIL  sign-in: the /reports page" in out and "sent to /login" in out
              and state["active"] is False and state["sessions"] == 0,
              "the page sends the signed-in account to /login: FAIL; still cleaned up", out + repr(state))
        code, out = run_smoke("--base", f"http://127.0.0.1:{free_port()}", "--skip-pdf")
        state = smoke_account_state()
        check(code == 1 and "no answer" in out and state["active"] is False and state["sessions"] == 0,
              "the front door doesn't answer: FAIL; still cleaned up", out + repr(state))

        before = set(Path(tempfile.gettempdir()).glob("carlink-smoke-*"))
        code, out = run_smoke("--base", base)
        check(code == 0 and "ok    pdf: a made-up report printed by Chromium" in out and "smoke: PASS (6 of 6 ok)" in out,
              "the whole smoke, the PDF printed by Chromium included: PASS", out)
        check(set(Path(tempfile.gettempdir()).glob("carlink-smoke-*")) == before, "... the PDF's temp folder removed")
    finally:
        door.shutdown()
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
    # Windows' asyncio prints a traceback when a client drops a kept-alive
    # connection (ConnectionResetError, WinError 10054): the event loop's
    # noise on this OS, not the app's. Any other traceback fails.
    text = "".join(lines)
    real = [chunk for chunk in text.split("Traceback")[1:]
            if "ConnectionResetError" not in chunk.split("\nINFO:", 1)[0]]
    check(not real, "the api logged no Traceback (Windows' connection-reset noise aside)", text[-800:])


def reserved_and_stack() -> None:
    print("\n5. the smoke account's name is reserved; the database knows its stack")
    from app.auth.core import reserved_email, username_problem
    from app.ops import stack

    check(username_problem("deploy-smoke") is not None and username_problem("deploy-smoke", self_chosen=True) is not None,
          "the username deploy-smoke is reserved (for signups and admins alike)")
    check(reserved_email("x@carlink.invalid") and reserved_email("Deploy-Smoke@Carlink.Invalid ")
          and reserved_email("a@b.invalid") and not reserved_email("a@example.com"),
          "every .invalid email is reserved")
    with TestClient(app) as anon:
        r = anon.post("/auth/signup", json={"username": "deploy-smoke", "email": "new1@example.com",
                                             "password": "a long enough test password 42"})
        check(r.status_code in (400, 409, 422) and "reserved" in r.text.lower(), "signup refuses the username deploy-smoke", r.text)
        r = anon.post("/auth/signup", json={"username": "newperson1", "email": "me@carlink.invalid",
                                             "password": "a long enough test password 42"})
        check(r.status_code == 400 and "reserved" in r.text.lower(), "signup refuses a .invalid email", r.text)
    from fastapi import HTTPException
    from app.api.auth import _checked_email
    db = SessionLocal()
    try:
        try:
            _checked_email(db, "someone@carlink.invalid")
            check(False, "an admin (and an invite) can't give out a .invalid email")
        except HTTPException as exc:
            check(exc.status_code == 400 and "reserved" in str(exc.detail).lower(),
                  "an admin (and an invite) can't give out a .invalid email", repr(exc.detail))
        row = db.get(AppSetting, stack.STACK_KEY)
        check(row is not None and row.value == "production", "the api marked its database: ops:stack = production",
              repr(row and row.value))
    finally:
        db.close()
    db = SessionLocal()
    try:
        origin = db.get(AppSetting, stack.ORIGIN_KEY)
        check(origin is not None and origin.value == "production", "... and its origin, once: ops:origin = production",
              repr(origin and origin.value))
    finally:
        db.close()
    # Second review N9: this production database started in staging refuses to start there.
    os.environ["CARLINK_STACK"] = "staging"
    try:
        try:
            stack.record_stack()
            check(False, "a production database started in staging refuses to start (StackMismatch)")
        except stack.StackMismatch as exc:
            check("came from production" in str(exc) and "refusing to start" in str(exc),
                  "a production database started in staging refuses to start, saying why (N9)", str(exc))
        refused = False
        try:
            with TestClient(app):
                pass
        except stack.StackMismatch:
            refused = True
        check(refused, "... the api itself doesn't come up (its start-up raises)")
    finally:
        os.environ.pop("CARLINK_STACK", None)
    db = SessionLocal()
    try:
        check(db.get(AppSetting, stack.STACK_KEY).value == "production" and db.get(AppSetting, stack.ORIGIN_KEY).value == "production",
              "... and nothing was re-marked (never quietly made a staging database)")
    finally:
        db.close()
    # A fresh staging database is marked staging, both marks.
    import sqlite3
    other = _tmp / "staging-fresh.db"
    con = sqlite3.connect(other)
    con.execute("create table app_settings (key varchar primary key, value varchar, updated_at datetime)")
    con.commit()
    con.close()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import app.reports.db as dbmod
    real_session = dbmod.SessionLocal
    dbmod.SessionLocal = sessionmaker(bind=create_engine(f"sqlite:///{other.as_posix()}"))
    os.environ["CARLINK_STACK"] = "staging"
    try:
        stack.record_stack()
        con = sqlite3.connect(other)
        marks = dict(con.execute("select key, value from app_settings").fetchall())
        con.close()
        check(marks.get(stack.ORIGIN_KEY) == "staging" and marks.get(stack.STACK_KEY) == "staging",
              "a staging database is marked staging (origin and stack): what restore.sh reads", repr(marks))
    finally:
        os.environ.pop("CARLINK_STACK", None)
        dbmod.SessionLocal = real_session


def main() -> int:
    for section in (checks, route, cli, smoke_command, reserved_and_stack):
        try:
            section()
        except Exception as exc:  # a crash is a failure
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
