"""QA Q5 (23 Dec 2026): accounts, admin and security, checked from OUTSIDE a
running api -- a real uvicorn process on a real port, spoken to over HTTP
the way a browser or a script would, with made-up people only.

    python scripts/test_qa_outside_in.py                  # a port the system picks
    QA_API_PORT=38080 python scripts/test_qa_outside_in.py

The other tests (test_permissions, test_case_access, test_signup,
test_disable_reassign, test_upload_limits, test_csp_report...) drive the app
in-process with TestClient. This one starts `uvicorn app.api.main:app` as
production does (infra/docker-compose.prod.yml) and reads only what comes
back over the wire: raw Set-Cookie headers, status codes, bodies and the
process's own log. Plan: plans/2026-12-20-qa/plan.md, groups G6, G8, G13.

Sandbox only: a temporary database and storage; Gemini replaced by a fake
that counts calls (there must be none); Chromium by a fake that writes a
tiny PDF; every outside connection refused, in the api process and here.
People: an admin made with the server's own command (app.auth.manage), A, B,
C, D, E who sign themselves up (plain, unvetted), and staff S, invited by the
admin and given the three ticks. Networks are X-Real-IP values from the
documentation ranges (as nginx sets it in production).

Each check prints ok/FAIL and the run goes on; exit 1 if any failed.
"KNOWN-OPEN <id>" lines record findings that are already on the owner's
list (S-M2 and S-L4 were ones until their fixes): they print what was seen
and never fail the run, so the fix that closes one only has to flip its line
here.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import zlib
from datetime import datetime, timedelta, timezone
from itertools import count
from pathlib import Path

import httpx
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent  # apps/bot-service
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

_tmp = Path(tempfile.mkdtemp(prefix="qa-outside-in-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
DB_PATH = (_tmp / "qa.db").resolve()
API_LOG = _tmp / "api.log"
ROUTES_FILE = _tmp / "routes.json"
AI_CALLS_FILE = _tmp / "ai-calls.txt"

# This process talks to 127.0.0.1 only.
_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = int(os.environ.get("QA_API_PORT") or free_port())
BASE = f"http://127.0.0.1:{PORT}"
COOKIE = "__Host-carlink_session"  # AUTH_COOKIE_SECURE=true, production's setting
PASSWORD = "purple tiger lamp bicycle"   # made up, test-only
PASSWORD_2 = "orange river kite window"  # made up, test-only
MADE_UP = "0000deadbeef"  # shaped like a case id (12 hex), nobody's
CASE_NOT_FOUND = "Case not found."
WRONG_CREDENTIALS = "Email, username or password is wrong."
# The paths the sign-in check lets through (app/auth/middleware.py), as the
# owner decided them. A new one fails here until it is added on purpose.
EXPECTED_PUBLIC = {
    "/health", "/health/deep", "/auth/login", "/auth/logout", "/auth/signup",
    "/auth/links/lookup", "/auth/links/accept", "/privacy/contact",
}

# The api process: offline, a fake Gemini that only counts, a fake
# Chromium, then uvicorn on the port, as production starts it. It writes the
# route table (method, path, the dependencies' names) for the probes.
BOOTSTRAP = r"""
import json, os, socket, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, os.environ["QA_ROOT"])
_real = socket.socket.connect
def _offline(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError("api is offline (QA sandbox): %r" % (address,))
    return _real(sock, address)
socket.socket.connect = _offline

_calls = Path(os.environ["QA_AI_CALLS"])
def _count(what):
    with open(_calls, "a", encoding="utf-8") as f:
        f.write(what + "\n")
class _FakeInteractions:
    def create(self, *a, model=None, **k):
        _count("interactions.create %s" % model)
        raise RuntimeError("QA sandbox: no AI")
class _FakeModels:
    def list(self, *a, **k):
        _count("models.list")
        return iter([])
    def generate_content(self, *a, model=None, **k):
        _count("models.generate_content %s" % model)
        raise RuntimeError("QA sandbox: no AI")
class FakeGenaiClient:
    def __init__(self, *a, **k):
        self.interactions = _FakeInteractions()
        self.models = _FakeModels()
import google.genai as _genai
_genai.Client = FakeGenaiClient

FAKE_PDF = b"%PDF-1.4\n% fake PDF written by the QA sandbox renderer\n%%EOF\n"
class _FakePW:
    def __init__(self, state=None):
        self._state = {} if state is None else state
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _FakePW(self._state)
    def __call__(self, *a, **k):
        return _FakePW(self._state)
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def set_content(self, html, *a, **k):
        self._state["html"] = html
    def pdf(self, *a, path=None, **k):
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(FAKE_PDF)
        return FAKE_PDF
def _fake_sync_playwright():
    return _FakePW()
import playwright.sync_api as _pw
_REAL = _pw.sync_playwright
_pw.sync_playwright = _fake_sync_playwright

import app.api.main as m
for _name, _mod in list(sys.modules.items()):
    if _name.startswith("app.") and getattr(_mod, "sync_playwright", None) is _REAL:
        setattr(_mod, "sync_playwright", _fake_sync_playwright)

from fastapi.routing import APIRoute
from app.auth import middleware as mw
def _deps(dependant):
    out = []
    for d in dependant.dependencies:
        if d.call is not None:
            out.append(getattr(d.call, "__name__", repr(d.call)))
        out += _deps(d)
    return out
def _walk(routes, prefix="", extra=()):
    # FastAPI 0.16x keeps an included router as one wrapper route
    # (original_router + include_context) instead of copying its routes.
    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix + r.path, r, list(extra)
        elif hasattr(r, "original_router"):
            ctx = getattr(r, "include_context", None)
            more = [getattr(d.dependency, "__name__", repr(d.dependency)) for d in getattr(ctx, "dependencies", [])]
            yield from _walk(r.original_router.routes, prefix + (getattr(ctx, "prefix", "") or ""), list(extra) + more)
routes = [{"methods": sorted(r.methods), "path": path, "deps": extra + _deps(r.dependant)}
          for path, r, extra in _walk(m.app.routes)]
openapi_ops = sorted("%s %s" % (meth.upper(), p) for p, ops in m.app.openapi()["paths"].items() for meth in ops)
Path(os.environ["QA_ROUTES"]).write_text(json.dumps({
    "routes": routes, "openapi": openapi_ops, "public": sorted(mw.PUBLIC_PATHS),
    "worker_prefix": mw.WORKER_PREFIX, "csp": mw.CSP_REPORT_PATH,
}), encoding="utf-8")

import uvicorn
uvicorn.run(m.app, host="127.0.0.1", port=int(os.environ["QA_PORT"]), log_level="info")
"""

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str, str]] = []
KNOWN_OPEN: list[str] = []
_section = {"name": "setup"}
_SECRET_KEYS = ("token", "temporary_password", "password")


class Stop(Exception):
    """A precondition failed; the rest of the section can't run."""


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"  ok    {label}")
        return True
    FAILURES.append((_section["name"], label, why))
    print(f"  FAIL  {label}" + (f"  -- {why}" if why else ""))
    return False


def need(cond, label: str, why: str = "") -> None:
    if not check(cond, label, why):
        raise Stop(label)


def known_open(item: str, still_open: bool, label: str, seen: str) -> None:
    """A finding already on the owner's list: printed, never a failure."""
    line = f"KNOWN-OPEN {item}: {label} -- {seen}" if still_open else f"NOW-CLOSED? {item}: {label} -- {seen}"
    KNOWN_OPEN.append(line)
    print(f"  {line}")


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n=== {name}")
    try:
        fn()
    except Stop as exc:
        print(f"  (section stopped: {exc})")
    except Exception as exc:  # a bug in the test or an unexpected answer
        FAILURES.append((name, "section crashed", f"{type(exc).__name__}: {exc}"))
        print(f"  FAIL  section crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


def js(r):
    try:
        return r.json()
    except ValueError:
        return None


def jd(r) -> dict:
    body = js(r)
    return body if isinstance(body, dict) else {}


def _masked(value):
    if isinstance(value, dict):
        return {k: ("***" if any(s in k for s in _SECRET_KEYS) else _masked(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value]
    return value


def brief(r) -> str:
    """Status and the start of the body, with any token or password masked
    (they are made up, but a habit is a habit)."""
    body = js(r)
    text = json.dumps(_masked(body)) if body is not None else (r.text or "")
    return f"{r.status_code} {text[:180]}"


class Person:
    def __init__(self, label: str, login: str, ip: str):
        self.label, self.login, self.ip = label, login, ip
        self.token: str | None = None
        self.id: str | None = None
        self.password = PASSWORD


_client = httpx.Client(base_url=BASE, timeout=60, trust_env=False)
_ips = count(10)


def fresh_ip() -> str:
    """A made-up client address (TEST-NET-3), one per caller that must not
    share a per-network count with anyone else."""
    n = next(_ips)
    return f"203.0.113.{n % 250 + 1}" if n < 250 else f"198.51.100.{n % 250 + 1}"


def call(method: str, path: str, who: Person | None = None, *, token: str | None = None,
         ip: str | None = None, headers: dict | None = None, **kw) -> httpx.Response:
    """One request with only the cookie named here: the client keeps none
    (a Secure cookie would not travel over http:// anyway)."""
    h = {"X-Real-IP": ip or (who.ip if who else "192.0.2.1")}
    tok = token if token is not None else (who.token if who else None)
    if tok:
        h["Cookie"] = f"{COOKIE}={tok}"
    h.update(headers or {})
    r = _client.request(method, path, headers=h, **kw)
    _client.cookies.clear()
    return r


def set_cookies(r) -> dict[str, dict]:
    """The response's Set-Cookie headers: name -> {value, attrs (lower-case
    names; flag attributes map to True)}."""
    out = {}
    for raw in r.headers.get_list("set-cookie"):
        first, *attrs = [p.strip() for p in raw.split(";")]
        name, _, value = first.partition("=")
        parsed = {}
        for a in attrs:
            k, eq, v = a.partition("=")
            parsed[k.strip().lower()] = v.strip() if eq else True
        out[name] = {"value": value.strip('"'), "attrs": parsed}
    return out


def session_from(r) -> str | None:
    c = set_cookies(r).get(COOKIE)
    return c["value"] if c and c["value"] else None


def login(p: Person, password: str | None = None, ip: str | None = None) -> httpx.Response:
    return call("POST", "/auth/login", json={"email": p.login, "password": password or p.password}, ip=ip or p.ip)


def sign_in(p: Person) -> None:
    r = login(p)
    need(r.status_code == 200 and session_from(r), f"{p.label} signs in over HTTP", brief(r))
    p.token = session_from(r)
    p.id = jd(r).get("id")


def sign_up(label: str, username: str) -> Person:
    p = Person(label, username, fresh_ip())
    r = call("POST", "/auth/signup", json={"username": username, "email": f"{username}@example.com",
                                           "password": PASSWORD, "website": ""}, ip=p.ip)
    need(r.status_code == 200 and session_from(r), f"{label} signs up (open signups) and is signed in", brief(r))
    p.token, p.id = session_from(r), jd(r).get("id")
    return p


def db_exec(sql: str, args=()) -> int:
    """A direct write to the api's database, standing in for the clock (link
    expiry, idle sessions). The api reads it on the next request."""
    con = sqlite3.connect(DB_PATH, timeout=30)
    try:
        cur = con.execute(sql, args)
        con.commit()
        return cur.rowcount
    finally:
        con.close()


def db_naive_utc(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S.%f")


_colour = count(1)


def jpeg() -> bytes:
    """A small made-up photo, a different colour each time (so never a
    duplicate of the one before)."""
    n = next(_colour)
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), ((n * 53) % 256, (n * 97) % 256, (n * 31 + n // 256) % 256)).save(buf, "JPEG")
    return buf.getvalue()


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_bytes(width: int, height: int, *, body: bool = True) -> bytes:
    """A real 8-bit greyscale all-black PNG (its pixels compress about a
    thousand to one), or with body=False the header alone: a few dozen
    bytes claiming the size."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    if body:
        packer = zlib.compressobj(6)
        row = b"\x00" * (width + 1)
        idat = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    else:
        idat = zlib.compress(b"")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def jpeg_claiming(width: int, height: int) -> bytes:
    """A 16 x 16 JPEG whose frame header claims width x height."""
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (120, 60, 30)).save(buf, "JPEG")
    data = bytearray(buf.getvalue())
    i = 2
    while i + 4 <= len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            data[i + 5:i + 7] = height.to_bytes(2, "big")
            data[i + 7:i + 9] = width.to_bytes(2, "big")
            return bytes(data)
        i += 2 + length
    raise AssertionError("no SOF marker")


def case_data(desc: str, plate: str) -> dict:
    return {
        "description": desc,
        "category": ["Vehicle Collision or Damage"],
        "vehicle_info": {"plate_number": plate, "make": "Honda", "model": "Vezel"},
        "damage_summary": [{"part": "Rear Bumper", "severity": "Moderate"}],
    }


def upload_intake(p: Person, draft: str, data: bytes, name: str, mime: str = "image/jpeg", position: int = 0):
    return call("POST", f"/intake/{draft}/photos", p, files={"file": (name, data, mime)},
                data={"position": str(position)})


def files_under(folder: Path) -> set[str]:
    return {str(x) for x in folder.rglob("*") if x.is_file()} if folder.exists() else set()


def api_log() -> str:
    try:
        return API_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- world
class W:
    proc: subprocess.Popen | None = None
    routes: list[dict] = []
    public: set[str] = set()
    admin = A = B = C = D = E = S = None  # Person
    PF = PD = ""       # A's filed case, A's draft
    pd_photo = ""      # the draft's one photo id
    tokens: list[str] = []   # every session/link token seen, for the log scan
    started = 0.0


def start_api() -> None:
    env = dict(os.environ)
    for var in ("GEMINI_API_KEY", "GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_BOT_TOKEN",
                "CATALOGUE_WORKER_TOKEN", "WHATSAPP_TOKEN", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
                "ENABLE_API_DOCS", "AUTH_COOKIE_SECURE", "CATALOGUE_ENABLED"):
        env.pop(var, None)
    env.update({
        "QA_ROOT": str(ROOT), "QA_PORT": str(PORT), "QA_ROUTES": str(ROUTES_FILE), "QA_AI_CALLS": str(AI_CALLS_FILE),
        "STORAGE_DIR": str(STORAGE), "SECRETS_DIR": str((_tmp / "secrets").resolve()),
        "DATABASE_URL": f"sqlite:///{DB_PATH.as_posix()}", "RUN_BACKGROUND_CLEANUP": "false",
        "PYTHONUNBUFFERED": "1",
    })
    W.started = time.time()
    log = open(API_LOG, "w", encoding="utf-8")
    W.proc = subprocess.Popen([sys.executable, "-c", BOOTSTRAP], cwd=str(ROOT), env=env,
                              stdout=log, stderr=subprocess.STDOUT)
    deadline = time.time() + 120
    up = False
    while time.time() < deadline and W.proc.poll() is None:
        if "Uvicorn running on" in api_log():
            try:
                up = _client.get("/health", headers={"X-Real-IP": "192.0.2.1"}).status_code == 200
            except httpx.HTTPError:
                up = False
            if up:
                break
        time.sleep(0.3)
    need(up, f"uvicorn serves the api on 127.0.0.1:{PORT} (fake AI, fake Chromium, offline)",
         api_log()[-600:])
    table = json.loads(ROUTES_FILE.read_text(encoding="utf-8"))
    W.routes, W.public = table["routes"], set(table["public"])
    walked = {f"{m} {r['path']}" for r in W.routes for m in r["methods"]}
    documented = set(table["openapi"])
    check(len(W.routes) > 100 and documented <= walked,
          f"route table read: {len(W.routes)} routes, every documented operation among them",
          f"missing: {sorted(documented - walked)[:5]}")


def setup_people() -> None:
    # The first admin as on a new server: the command line, password on stdin.
    env = dict(os.environ, STORAGE_DIR=str(STORAGE), SECRETS_DIR=str((_tmp / "secrets").resolve()),
               DATABASE_URL=f"sqlite:///{DB_PATH.as_posix()}", RUN_BACKGROUND_CLEANUP="false")
    r = subprocess.run([sys.executable, "-m", "app.auth.manage", "create-user", "--email", "qa-admin@example.com",
                        "--name", "QA Admin", "--role", "admin", "--username", "qa-boss", "--password-stdin"],
                       cwd=str(ROOT), env=env, input=PASSWORD + "\n", capture_output=True, text=True, timeout=120)
    need(r.returncode == 0, "the first admin is made with app.auth.manage create-user", (r.stderr or r.stdout)[-300:])
    W.admin = Person("admin", "qa-admin@example.com", fresh_ip())
    sign_in(W.admin)
    W.A = sign_up("A", "qa-alpha")
    W.B = sign_up("B", "qa-bravo")
    # Staff S: invited by the admin, then given the three ticks.
    r = call("POST", "/account-links", W.admin, json={"email": "qa-staff@example.com", "role": "user", "name": "QA Staff"})
    need(r.status_code == 200 and jd(r).get("token"), "admin invites S", brief(r))
    tok = jd(r)["token"]
    W.tokens.append(tok)
    W.S = Person("S", "qa-staff@example.com", fresh_ip())
    r = call("POST", "/auth/links/accept", json={"token": tok, "username": "qa-sierra", "password": PASSWORD}, ip=W.S.ip)
    need(r.status_code == 200 and session_from(r), "S accepts the invite and is signed in", brief(r))
    W.S.token, W.S.id = session_from(r), jd(r).get("id")
    r = call("PATCH", f"/users/{W.S.id}", W.admin,
             json={"sees_all_cases": True, "ai_company_key_allowed": True, "may_sign_off": True})
    need(r.status_code == 200, "admin gives S the three ticks", brief(r))
    for p in (W.admin, W.A, W.B, W.S):
        W.tokens.append(p.token)

    # A's filed case (one photo, through New Intake) and A's open draft (one photo).
    r = call("POST", "/intake", W.A)
    need(r.status_code == 200, "A starts a draft", brief(r))
    pf = jd(r)["id"]
    r = upload_intake(W.A, pf, jpeg(), "IMG_0001.jpg")
    need(r.status_code == 200, "A uploads a photo to it", brief(r))
    r = call("POST", f"/intake/{pf}/finalize", W.A, json={"data": case_data("QA probe case, Leakville", "TST1001A")})
    need(r.status_code == 200, "A files it (finalize, no AI)", brief(r))
    W.PF = pf
    r = call("POST", "/intake", W.A)
    need(r.status_code == 200, "A starts a second draft", brief(r))
    W.PD = jd(r)["id"]
    r = upload_intake(W.A, W.PD, jpeg(), "IMG_0002.jpg")
    need(r.status_code == 200 and (jd(r).get("photo") or {}).get("id"), "A uploads a photo to the draft", brief(r))
    W.pd_photo = jd(r)["photo"]["id"]
    # The PDF and the Excel exist once A has downloaded them.
    r = call("GET", f"/reports/{W.PF}/download", W.A)
    need(r.status_code == 200 and r.content.startswith(b"%PDF"), "A downloads the case's PDF", brief(r))
    r = call("GET", f"/reports/{W.PF}/download.xlsx", W.A)
    need(r.status_code == 200 and r.content[:2] == b"PK", "A downloads the case's Excel", brief(r))


# ---------------------------------------------------------------- sections
def cookies_and_sign_out() -> None:
    p = Person("A2", W.A.login, fresh_ip())
    r = login(p)
    c = set_cookies(r).get(COOKIE)
    need(r.status_code == 200 and c, "sign-in sets the session cookie", brief(r))
    a = c["attrs"]
    check(COOKIE.startswith("__Host-") and "domain" not in a and a.get("path") == "/",
          "cookie is __Host- (no Domain, Path=/): no other *.sslip.io host can plant or read it", repr(a))
    check(a.get("httponly") is True, "cookie is HttpOnly (page scripts can't read it)", repr(a))
    check(a.get("secure") is True, "cookie is Secure (HTTPS only)", repr(a))
    check(str(a.get("samesite", "")).lower() == "lax", "cookie is SameSite=Lax", repr(a))
    check(str(a.get("max-age", "")) == str(7 * 24 * 3600), "cookie lives 7 days at most (AUTH_SESSION_MAX_DAYS)", repr(a))
    check(len(c["value"]) >= 40, "session token is long and random-looking (>= 40 characters)", f"{len(c['value'])} chars")
    check(set(set_cookies(r)) == {COOKIE}, "no other cookie is set", repr(sorted(set_cookies(r))))
    body = js(r) or {}
    check(not any(k in json.dumps(body).lower() for k in ("password_hash", '"token"')),
          "the sign-in answer holds no password hash or token")
    tok = c["value"]
    W.tokens.append(tok)
    check(call("GET", "/auth/me", token=tok).status_code == 200, "the cookie works")
    r = call("POST", "/auth/logout", token=tok)
    gone = set_cookies(r).get(COOKIE)
    check(r.status_code == 200 and gone is not None and (gone["value"] == "" or str(gone["attrs"].get("max-age")) == "0"),
          "sign-out clears the cookie", brief(r))
    check(gone is not None and gone["attrs"].get("httponly") is True and gone["attrs"].get("secure") is True,
          "the clearing cookie keeps HttpOnly and Secure", repr(gone))
    check('"cache"' in r.headers.get("clear-site-data", "") and '"storage"' in r.headers.get("clear-site-data", ""),
          "sign-out sends Clear-Site-Data cache + storage (photos cached a year)", r.headers.get("clear-site-data", ""))
    r = call("GET", "/auth/me", token=tok)
    check(r.status_code == 401 and jd(r).get("code") == "signed_out", "the old cookie is dead after sign-out (401)", brief(r))
    check(call("GET", "/auth/me", token="x" * 43).status_code == 401, "a made-up cookie: 401")
    r = call("GET", "/auth/me", token=W.A.token)
    check(r.status_code == 200, "A's other session (another browser) is unaffected by that sign-out", brief(r))


def _fill(path: str, user_id: str, report_id: str) -> str:
    values = {"user_id": user_id, "report_id": report_id, "photo_id": W.pd_photo, "item_index": "0",
              "key": "qa-component", "alias_id": "qa-alias", "price_id": "qa-price", "link_id": "qa-link",
              "key_id": "qa-key", "service": "gemini", "case_ref": "QA-REF-1", "job_id": "qa-job",
              "suggestion_id": "qa-suggestion"}

    def sub(m):
        name = m.group(1).split(":")[0]
        return values.get(name, "qa-x")

    return re.sub(r"\{([^}]+)\}", sub, path)


def _ops():
    for r in W.routes:
        for method in r["methods"]:
            yield method, r["path"], r["deps"]


def signed_out() -> None:
    check(W.public == EXPECTED_PUBLIC, "the public paths are exactly the decided ones",
          f"extra: {sorted(W.public - EXPECTED_PUBLIC)}, missing: {sorted(EXPECTED_PUBLIC - W.public)}")
    bad = []
    n = 0
    for method, path, _deps in _ops():
        if path in W.public or path.startswith("/catalogue-worker/") or path == "/csp-report":
            continue
        n += 1
        url = _fill(path, MADE_UP, MADE_UP)
        r = call(method, url, json={} if method in ("POST", "PUT", "PATCH") else None)
        if r.status_code != 401 or (method != "HEAD" and jd(r).get("code") != "signed_out"):
            bad.append(f"{method} {path}: {r.status_code}")
    check(not bad and n > 100, f"signed out, all {n} non-public operations answer 401 signed_out", "; ".join(bad[:8]))
    case_files = sorted(x for x in files_under(STORAGE / "incidents") | files_under(STORAGE / "intake"))
    need(case_files, "A's case and draft have files on disk")
    some = [Path(f).resolve().relative_to(STORAGE).as_posix() for f in case_files[:6]]
    for rel in some:
        r = call("GET", f"/files/{rel}")
        check(r.status_code == 401 and not r.content.startswith((b"\xff\xd8", b"%PDF")),
              f"signed out, /files/{rel.split('/')[0]}/.../{rel.rsplit('/', 1)[-1]}: 401, no bytes", str(r.status_code))
    for path in ("/docs", "/redoc", "/openapi.json"):
        r = call("GET", path, W.admin)
        check(r.status_code == 404, f"{path} is off (404), even for an admin", str(r.status_code))
    r = call("GET", "/health")
    check(r.status_code == 200 and jd(r) == {"status": "ok"}, "/health says only {status: ok}", brief(r))
    r = call("GET", "/privacy/contact")
    check(r.status_code == 200 and set(jd(r)) <= {"dpo_contact", "public_contact_phone"},
          "/privacy/contact gives its two contacts and nothing else", brief(r))
    r = call("GET", "/auth/signup")
    check(r.status_code == 200 and set(jd(r)) == {"open"}, "GET /auth/signup says only whether signups are open", brief(r))
    r = call("GET", "/nothing-here")
    check(r.status_code in (401, 404), "an unknown path signed out: 401/404, not 500", str(r.status_code))
    # The api's own answers carry no framework banner beyond uvicorn's
    # Server header, which nginx replaces in production.
    r = call("GET", "/auth/me", W.A)
    check("x-powered-by" not in r.headers, "no X-Powered-By header", repr(dict(r.headers)))


def cross_account() -> None:
    A, B = W.A, W.B
    # Every route about one case, as stranger B: A's id gets exactly what a
    # made-up id gets (so B can't even learn the case exists).
    differ, leaked, n = [], [], 0
    for method, path, deps in _ops():
        if "{report_id}" not in path:
            continue
        for target in (W.PF, W.PD):
            n += 1
            kw = {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
            theirs = call(method, _fill(path, B.id, target), B, **kw)
            made_up = call(method, _fill(path, B.id, MADE_UP), B, **kw)
            if theirs.status_code != made_up.status_code or (method != "HEAD" and js(theirs) != js(made_up)):
                differ.append(f"{method} {path} on {'filed' if target == W.PF else 'draft'}: "
                              f"{theirs.status_code} vs made-up {made_up.status_code}")
            if theirs.status_code not in (403, 404):
                leaked.append(f"{method} {path}: {theirs.status_code}")
    check(n > 80 and not differ, f"B on A's case and draft, {n} probes: the same answer as a made-up id", "; ".join(differ[:6]))
    check(not leaked, "and every one is a refusal (403/404)", "; ".join(leaked[:6]))

    for path, what in ((f"/reports/{W.PF}", "the case"), (f"/reports/{W.PF}/download", "the PDF"),
                       (f"/reports/{W.PF}/download.xlsx", "the Excel"), (f"/intake/{W.PD}", "the draft")):
        r = call("GET", path, B)
        check(r.status_code == 404 and jd(r).get("detail") == CASE_NOT_FOUND, f"B GET {what}: 404 '{CASE_NOT_FOUND}'", brief(r))
    r = call("HEAD", f"/reports/{W.PF}/download", B)
    check(r.status_code == 404, "B HEAD the PDF: 404", str(r.status_code))

    # A's own view gives the file addresses; B tries each one.
    case = jd(call("GET", f"/reports/{W.PF}", A))
    draft = jd(call("GET", f"/intake/{W.PD}", A))
    urls = []
    urls += case.get("photo_urls") or []
    urls += case.get("photo_thumb_urls") or []
    urls += case.get("photo_preview_urls") or []
    if case.get("pdf_url"):
        urls.append(case["pdf_url"])
    for ph in draft.get("photos") or []:
        urls += [u for k, u in ph.items() if isinstance(u, str) and u.startswith("/files/")]
    need(len(urls) >= 5, "A's case and draft list their photo, thumbnail, preview and PDF addresses", f"{len(urls)} urls")
    for url in urls:
        short = url.split("?")[0].rsplit("/", 1)[-1]
        mine = call("GET", url, A)
        theirs = call("GET", url, B)
        check(mine.status_code == 200 and len(mine.content) > 0, f"A opens {short}: 200", str(mine.status_code))
        check(theirs.status_code == 404 and theirs.content[:4] not in (b"\xff\xd8\xff\xe0", b"%PDF", b"RIFF"),
              f"B opens {short}: 404, no bytes", str(theirs.status_code))
        cc = mine.headers.get("cache-control", "")
        if short.endswith(".pdf"):
            check(cc == "no-store", f"{short}: Cache-Control no-store", cc)
        else:
            check(cc.startswith("private"), f"{short}: Cache-Control private (no shared caches)", cc)
    r = call("GET", f"/reports/{W.PF}/download.xlsx", A)
    check("spreadsheetml" in r.headers.get("content-type", "") and "attachment" in r.headers.get("content-disposition", ""),
          "the Excel is sent as a spreadsheet attachment", f"{r.headers.get('content-type')} | {r.headers.get('content-disposition')}")

    # Path tricks over a raw socket (httpx would tidy "/../" away): the
    # database and anything outside incidents/ and intake/ stay unreachable,
    # even for an admin.
    for raw in ("/files/qa.db", "/files/intake/../qa.db", "/files/intake/%2e%2e/qa.db",
                "/files/incidents/..%2f..%2fqa.db", "/files/intake/..%5cqa.db", "/files/%2e%2e/%2e%2e/qa.db"):
        status, body = raw_get(raw, W.admin.token)
        check(status in (400, 404) and b"SQLite format 3" not in body, f"admin GET {raw}: {status}, no database bytes", str(status))

    # Lists: nothing of A's shows to B.
    r = call("GET", "/reports", B)
    ids = {row.get("id") for row in (js(r) or []) if isinstance(row, dict)} if isinstance(js(r), list) else None
    check(r.status_code == 200 and ids is not None and W.PF not in ids and W.PD not in ids, "B's case list has none of A's", brief(r))
    r = call("GET", "/reports", B, params={"scope": "all"})
    check(r.status_code == 403, "B asking for scope=all: 403", brief(r))
    r = call("GET", "/reports/same-plate", B, params={"plate": "TST1001A"})
    check(r.status_code == 200 and W.PF not in r.text, "the same-plate warning shows B none of A's cases", brief(r))
    # Staff S (sees all cases) does see it: the refusals above are about B, not a broken case.
    r = call("GET", f"/reports/{W.PF}", W.S)
    check(r.status_code == 200, "staff S (sees all cases) opens A's case", brief(r))
    # Nothing B tried changed A's case or draft.
    case2 = jd(call("GET", f"/reports/{W.PF}", A))
    check((case2.get("data") or {}).get("description") == "QA probe case, Leakville", "A's case is unchanged after B's probes")
    check(((case2.get("data") or {}).get("sign_off") or {}).get("status") != "Signed Off", "and was not signed off by B")
    d2 = jd(call("GET", f"/intake/{W.PD}", A))
    check(len(d2.get("photos") or []) == 1 and d2.get("stage") == "uploading",
          "A's draft still has its one photo and no AI run", f"{len(d2.get('photos') or [])} photos, stage {d2.get('stage')}")


def raw_get(raw_path: str, token: str | None) -> tuple[int, bytes]:
    with socket.create_connection(("127.0.0.1", PORT), timeout=20) as s:
        req = f"GET {raw_path} HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nX-Real-IP: 192.0.2.9\r\nConnection: close\r\n"
        if token:
            req += f"Cookie: {COOKIE}={token}\r\n"
        s.sendall((req + "\r\n").encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    try:
        return int(data.split(b" ", 2)[1]), data
    except (IndexError, ValueError):
        return 0, data


def admin_only() -> None:
    admin_ops = [(m, p) for m, p, deps in _ops() if "require_admin" in deps]
    need(len(admin_ops) >= 40, f"{len(admin_ops)} admin-only operations found (require_admin)")
    users_before = {u["id"]: u for u in js(call("GET", "/users", W.admin)) or []}
    for who in (W.B, W.S):
        bad = []
        for method, path in admin_ops:
            kw = {"json": {}} if method in ("POST", "PUT", "PATCH") else {}
            r = call(method, _fill(path, W.A.id, W.PF), who, **kw)
            if r.status_code not in (403, 404) or (r.status_code == 404 and "{report_id}" not in path):
                bad.append(f"{method} {path}: {r.status_code}")
        check(not bad, f"{who.label} ({'plain user' if who is W.B else 'staff, all three ticks'}): "
                       f"all {len(admin_ops)} admin operations refused 403", "; ".join(bad[:8]))
    users_after = {u["id"]: u for u in js(call("GET", "/users", W.admin)) or []}
    check(users_after.get(W.A.id, {}).get("role") == "user" and users_before.keys() == users_after.keys(),
          "no account was changed or added by those tries")
    # An admin passes the same gates (every admin GET answers, none 403).
    bad = []
    for method, path in admin_ops:
        if method != "GET" or "{" in path:
            continue
        r = call("GET", path, W.admin)
        if r.status_code >= 400:
            bad.append(f"GET {path}: {r.status_code}")
    check(not bad, "the admin opens every admin GET page's data (200)", "; ".join(bad[:6]))
    # The staff-only Inbox: a plain user 403, staff 200.
    for path in ("/inbox", "/inbox/count"):
        r1, r2 = call("GET", path, W.B), call("GET", path, W.S)
        check(r1.status_code == 403 and r2.status_code == 200, f"GET {path}: plain user 403, staff 200",
              f"{r1.status_code} / {r2.status_code}")
    # A temporary password (the admin's "add user") opens nothing until changed.
    r = call("POST", "/users", W.admin, json={"email": "qa-temp@example.com", "role": "user", "name": "QA Temp"})
    need(r.status_code == 200 and jd(r).get("temporary_password"), "admin adds an account with a temporary password", brief(r))
    temp = Person("T", "qa-temp@example.com", fresh_ip())
    temp.password = jd(r)["temporary_password"]
    sign_in(temp)
    W.tokens.append(temp.token)
    for method, path in (("GET", "/reports"), ("POST", "/intake"), ("GET", "/settings"), ("GET", "/users")):
        r = call(method, path, temp)
        check(r.status_code == 403 and jd(r).get("code") == "password_change_required",
              f"temporary-password user {method} {path}: 403 password_change_required", brief(r))
    check(call("GET", "/auth/me", temp).status_code == 200, "but GET /auth/me works (to show the change form)")


def links() -> None:
    adm = W.admin
    # Invite: lookup doesn't use it up; accept works once.
    r = call("POST", "/account-links", adm, json={"email": "qa-invitee@example.com", "role": "user", "name": "QA Invitee"})
    need(r.status_code == 200, "admin makes an invite link", brief(r))
    tok, link_id = jd(r)["token"], jd(r)["link"]["id"]
    W.tokens.append(tok)
    check(len(tok) >= 40, "the link token is long (>= 40 characters)", f"{len(tok)}")
    check("token" not in json.dumps(jd(r)["link"]).lower() or tok not in json.dumps(jd(r)["link"]),
          "the link's listing never holds the token itself")
    listing = call("GET", "/account-links", adm)
    check(listing.status_code == 200 and tok not in listing.text, "GET /account-links never shows a token")
    anon_ip = fresh_ip()
    for i in (1, 2):
        r = call("POST", "/auth/links/lookup", json={"token": tok}, ip=anon_ip)
        check(r.status_code == 200 and jd(r).get("purpose") == "invite", f"lookup #{i} (a link preview, a reload) doesn't use it up", brief(r))
    r = call("POST", "/auth/links/accept", json={"token": tok, "username": "qa-invitee", "password": PASSWORD}, ip=anon_ip)
    need(r.status_code == 200 and session_from(r), "the invite is accepted once: account made, signed in", brief(r))
    invitee = Person("I", "qa-invitee@example.com", anon_ip)
    invitee.token, invitee.id = session_from(r), jd(r).get("id")
    W.tokens.append(invitee.token)
    check(jd(r).get("role") == "user", "with the link's role (user)", brief(r))
    r = call("POST", "/auth/links/accept", json={"token": tok, "username": "qa-invitee2", "password": PASSWORD}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "used", "the same invite a second time: 410 used", brief(r))
    r = call("POST", "/auth/links/lookup", json={"token": tok}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "used", "and its lookup now: 410 used", brief(r))
    r = call("DELETE", f"/account-links/{link_id}", adm)
    check(r.status_code == 409, "a used link can't be revoked (409)", brief(r))

    # Expired and revoked invites.
    r = call("POST", "/account-links", adm, json={"email": "qa-late@example.com", "role": "user", "expires_hours": 24})
    need(r.status_code == 200, "admin makes a second invite", brief(r))
    tok2, id2 = jd(r)["token"], jd(r)["link"]["id"]
    W.tokens.append(tok2)
    need(db_exec("UPDATE account_links SET expires_at=? WHERE id=?", (db_naive_utc(-timedelta(minutes=1)), id2)) == 1,
         "(its expiry moved to a minute ago)")
    for route in ("lookup", "accept"):
        r = call("POST", f"/auth/links/{route}", json={"token": tok2, "username": "qa-late", "password": PASSWORD}, ip=fresh_ip())
        check(r.status_code == 410 and jd(r).get("code") == "expired", f"expired invite {route}: 410 expired", brief(r))
    r = call("POST", "/account-links", adm, json={"email": "qa-revoked@example.com", "role": "admin"})
    need(r.status_code == 200, "admin makes a third invite (as admin)", brief(r))
    tok3, id3 = jd(r)["token"], jd(r)["link"]["id"]
    W.tokens.append(tok3)
    check(call("DELETE", f"/account-links/{id3}", adm).status_code == 200, "and revokes it")
    r = call("POST", "/auth/links/accept", json={"token": tok3, "username": "qa-revoked", "password": PASSWORD}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "invalid", "a revoked invite: 410 invalid (no admin made)", brief(r))
    r = call("POST", "/auth/links/accept", json={"token": "x" * 43, "username": "qa-guess", "password": PASSWORD}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "invalid", "a made-up token: 410 invalid", brief(r))
    # A plain user can't make links.
    r = call("POST", "/account-links", W.B, json={"email": "qa-x@example.com", "role": "admin"})
    check(r.status_code == 403, "plain user B making an (admin) invite: 403", brief(r))

    # Reset link: works once, ends the old sessions, the old password stops.
    r = call("POST", f"/users/{invitee.id}/reset-link", adm, json={})
    need(r.status_code == 200 and jd(r).get("token"), "admin makes a reset link for I", brief(r))
    rtok = jd(r)["token"]
    W.tokens.append(rtok)
    check(call("GET", "/auth/me", invitee).status_code == 200, "I's session still works until the link is used")
    check(login(invitee).status_code == 200, "and so does I's old password")
    r = call("POST", "/auth/links/accept", json={"token": rtok, "password": PASSWORD_2}, ip=fresh_ip())
    need(r.status_code == 200 and session_from(r), "I uses the reset link: new password, signed in", brief(r))
    W.tokens.append(session_from(r))
    r = call("GET", "/auth/me", invitee)
    check(r.status_code == 401, "I's session from before the reset is ended (401)", brief(r))
    check(login(invitee, PASSWORD).status_code == 401, "the old password no longer works")
    invitee.password = PASSWORD_2
    r = login(invitee)
    check(r.status_code == 200, "the new one does", brief(r))
    W.tokens.append(session_from(r) or "")
    r = call("POST", "/auth/links/accept", json={"token": rtok, "password": PASSWORD}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "used", "the reset link a second time: 410 used", brief(r))
    r = call("POST", f"/users/{invitee.id}/reset-link", adm, json={})
    rtok2, rid2 = jd(r).get("token"), (jd(r).get("link") or {}).get("id")
    W.tokens.append(rtok2 or "")
    need(r.status_code == 200 and rid2, "a second reset link", brief(r))
    db_exec("UPDATE account_links SET expires_at=? WHERE id=?", (db_naive_utc(-timedelta(minutes=1)), rid2))
    r = call("POST", "/auth/links/accept", json={"token": rtok2, "password": PASSWORD}, ip=fresh_ip())
    check(r.status_code == 410 and jd(r).get("code") == "expired", "an expired reset link: 410 expired", brief(r))
    check(login(invitee).status_code == 200, "and I's password is unchanged by it")


def disable_and_roles() -> None:
    adm, A, B, S = W.admin, W.A, W.B, W.S
    # Disabling signs out at once.
    second = login(B, ip=fresh_ip())
    b2 = session_from(second)
    W.tokens.append(b2 or "")
    need(second.status_code == 200 and b2, "B signs in on a second browser", brief(second))
    r = call("PATCH", f"/users/{B.id}", adm, json={"active": False})
    need(r.status_code == 200 and jd(r).get("active") is False, "admin disables B", brief(r))
    for label, tok in (("first", B.token), ("second", b2)):
        r = call("GET", "/auth/me", token=tok)
        check(r.status_code == 401 and jd(r).get("code") == "signed_out", f"B's {label} browser is signed out at once (401)", brief(r))
    r = login(B)
    check(r.status_code == 401 and jd(r).get("detail") == WRONG_CREDENTIALS,
          "B's right password: 401 with the same words as a wrong one (no confirmation)", brief(r))
    r = login(B, "not the password at all")
    check(r.status_code == 401 and jd(r).get("detail") == WRONG_CREDENTIALS, "B's wrong password: the same 401", brief(r))
    r = call("PATCH", f"/users/{B.id}", adm, json={"active": True})
    check(r.status_code == 200 and jd(r).get("active") is True, "admin enables B again", brief(r))
    check(call("GET", "/auth/me", token=b2).status_code == 401, "an old session stays dead after re-enabling")
    sign_in(B)
    W.tokens.append(B.token)

    # A role change applies to a live session, both ways.
    check(call("GET", "/users", A).status_code == 403, "A (user) GET /users: 403")
    r = call("PATCH", f"/users/{A.id}", adm, json={"role": "admin"})
    need(r.status_code == 200 and jd(r).get("role") == "admin", "admin makes A an admin", brief(r))
    check(call("GET", "/users", A).status_code == 200, "A's same session now opens GET /users (no new sign-in)")
    r = call("PATCH", f"/users/{A.id}", adm, json={"role": "user"})
    need(r.status_code == 200 and jd(r).get("role") == "user", "admin makes A a user again", brief(r))
    check(call("GET", "/users", A).status_code == 403, "A's same session is refused at once (403)")
    r = call("PATCH", f"/users/{adm.id or ''}", adm, json={"role": "user"}) if adm.id else None
    if r is not None:
        check(r.status_code == 403, "an admin can't change their own role (403)", brief(r))
    r = call("PATCH", f"/users/{A.id}", A, json={"role": "admin"})
    check(r.status_code == 403, "A can't make themself admin (403)", brief(r))
    r = call("PUT", "/auth/me", A, json={"role": "admin", "sees_all_cases": True, "name": "QA Alpha"})
    me = jd(call("GET", "/auth/me", A))
    check(me.get("role") == "user" and not me.get("can_view_all_cases"),
          "PUT /auth/me with role and ticks in the body changes neither", f"{r.status_code} role={me.get('role')}")

    # A tick applies at once, both ways.
    check(call("GET", f"/reports/{W.PF}", B).status_code == 404, "B can't open A's case (404)")
    r = call("PATCH", f"/users/{B.id}", adm, json={"sees_all_cases": True})
    need(r.status_code == 200, "admin ticks 'sees all cases' for B", brief(r))
    check(call("GET", f"/reports/{W.PF}", B).status_code == 200, "B's same session now opens A's case")
    r = call("PATCH", f"/users/{B.id}", adm, json={"sees_all_cases": False})
    need(r.status_code == 200, "admin unticks it", brief(r))
    r = call("GET", f"/reports/{W.PF}", B)
    check(r.status_code == 404 and jd(r).get("detail") == CASE_NOT_FOUND, "B is refused at once again (404)", brief(r))
    case = jd(call("GET", f"/reports/{W.PF}", A))
    url = next(iter(case.get("photo_urls") or []), None)
    if url:
        check(call("GET", url, B).status_code == 404, "and A's photo stops loading for B at once")
    check(call("GET", f"/reports/{W.PF}", S).status_code == 200, "staff S is unaffected")


def sessions() -> None:
    p = Person("C0", W.B.login, fresh_ip())
    sign_in(p)
    W.tokens.append(p.token)
    n = db_exec("UPDATE auth_sessions SET last_seen_at=? WHERE user_id=?", (db_naive_utc(-timedelta(hours=13)), W.B.id))
    need(n >= 1, "(B's sessions last used 13 hours ago)")
    r = call("GET", "/auth/me", p)
    check(r.status_code == 401, "a session idle past 12 hours: 401 (AUTH_SESSION_IDLE_HOURS)", brief(r))
    sign_in(p)
    W.tokens.append(p.token)
    db_exec("UPDATE auth_sessions SET expires_at=? WHERE user_id=?", (db_naive_utc(-timedelta(minutes=1)), W.B.id))
    r = call("GET", "/auth/me", p)
    check(r.status_code == 401, "a session past its 7-day end: 401, however recently used", brief(r))
    sign_in(W.B)
    W.tokens.append(W.B.token)
    # Changing your own password ends your other sessions, keeps this one.
    other = login(W.B, ip=fresh_ip())
    other_tok = session_from(other)
    W.tokens.append(other_tok or "")
    r = call("POST", "/auth/password", W.B, json={"current_password": PASSWORD, "new_password": PASSWORD_2})
    if check(r.status_code == 200, "B changes their own password", brief(r)):
        W.B.password = PASSWORD_2
        check(call("GET", "/auth/me", token=other_tok).status_code == 401, "B's other browser is signed out by it")
        me = call("GET", "/auth/me", W.B)
        check(me.status_code == 200, "the browser that changed it stays signed in", brief(me))
        check(login(W.B, PASSWORD, ip=fresh_ip()).status_code == 401, "the old password no longer works")


def lockout() -> None:
    D = sign_up("D", "qa-delta")
    E = sign_up("E", "qa-echo")
    W.D, W.E = D, E
    W.tokens += [D.token, E.token]
    net_x, net_y = "198.51.100.201", "198.51.100.202"
    codes = [login(D, "wrong guess number %d" % i, ip=net_x).status_code for i in range(5)]
    check(codes[:4] == [401] * 4 and codes[4] == 429, "5 wrong passwords for D from network X: 401 x4, then 429 locked", repr(codes))
    r = login(D, ip=net_y)
    check(r.status_code == 200, "S-L4 closed: D's RIGHT password from another network signs in (the lock is per"
          " account and network, so a stranger can't lock D out)", brief(r))
    W.tokens.append(session_from(r) or "")
    r = login(D, ip=net_x)
    check(r.status_code == 429, "on network X D stays locked, the right password included (429)", brief(r))
    r = login(D, "another wrong one", ip=net_x)
    check(r.status_code == 429, "while locked, a guess says nothing about whether it was right (429)", brief(r))
    # Unknown names answer as real ones (the lockout can't tell who exists):
    # 5 from one network lock that name there; 5 from five networks don't.
    net_q = fresh_ip()
    codes = [call("POST", "/auth/login", json={"email": "qa-nobody@example.com", "password": "guess %d" % i},
                  ip=net_q).status_code for i in range(5)]
    check(codes == [401] * 4 + [429], "an email with no account from one network: the same 401 x4 then 429", repr(codes))
    codes = [call("POST", "/auth/login", json={"email": "qa-nobody-2@example.com", "password": "guess %d" % i},
                  ip=fresh_ip()).status_code for i in range(5)]
    real = [login(E, "wrong guess %d" % i, ip=fresh_ip()).status_code for i in range(5)]
    check(codes == real == [401] * 5, "5 wrong from 5 networks: 401 each, for a real account and for a name with"
          " no account alike", f"no account {codes}, real {real}")
    # Per network: 30 wrong passwords from one address, on different names, block that address only.
    net_z = "198.51.100.203"
    codes = [call("POST", "/auth/login", json={"email": f"qa-spray-{i}", "password": "guess"}, ip=net_z).status_code
             for i in range(30)]
    check(all(c == 401 for c in codes), "30 wrong passwords from network Z on 30 names: 401 each", repr(sorted(set(codes))))
    r = login(E, ip=net_z)
    check(r.status_code == 429, "then network Z is blocked even with E's right password (429)", brief(r))
    r = login(E, ip=fresh_ip())
    check(r.status_code == 200, "E from another network signs in normally", brief(r))
    W.tokens.append(session_from(r) or "")


def bombs() -> None:
    A = W.A
    tmp_dir, intake_dir = STORAGE / "tmp", STORAGE / "intake"
    before = files_under(tmp_dir) | files_under(intake_dir)
    t0 = time.time()
    big = png_bytes(18000, 18000)            # 324 MP, real pixels: decodes to 324 MB
    made = time.time() - t0
    samples = [
        ("bomb-header.png", png_bytes(13000, 13000, body=False), "image/png", "a 65-byte PNG claiming 13,000 x 13,000"),
        ("bomb-ratio.png", png_bytes(9000, 8000), "image/png", "a real all-black 9,000 x 8,000 PNG of ~70 KB"),
        ("bomb-324mp.png", big, "image/png", f"a real 18,000 x 18,000 PNG of {len(big) // 1024} KB (made in {made:.1f} s)"),
        ("bomb-claim.jpg", jpeg_claiming(13000, 13000), "image/jpeg", "a 600-byte JPEG claiming 13,000 x 13,000"),
    ]
    for name, data, mime, what in samples:
        t = time.time()
        r = upload_intake(A, W.PD, data, name, mime)
        took = time.time() - t
        check(r.status_code == 413 and "too large to process" in (jd(r).get("detail") or ""),
              f"New Intake, {what}: 413 'too large to process' in {took:.1f} s", brief(r))
        check(took < 10, f"  answered without decoding it ({took:.1f} s)")
    pf_case = jd(call("GET", f"/reports/{W.PF}", A))
    before_photos = len(pf_case.get("photo_urls") or [])
    files = [("photos", (n, d, m)) for n, d, m, _ in samples[:2]] + [("photos", ("IMG_ok.jpg", jpeg(), "image/jpeg"))]
    r = call("POST", f"/reports/{W.PF}/upload-photos", A, files=files)
    check(r.status_code == 413, "the case form's upload with two bombs and one photo: 413, all or nothing", brief(r))
    r = call("POST", f"/reports/{W.PF}/upload-photos", A, files=[("photos", ("bomb-324mp.png", big, "image/png"))])
    check(r.status_code == 413, "the case form's upload of the 324 MP PNG: 413", brief(r))
    # Not an image at all, under a .jpg name.
    r = upload_intake(A, W.PD, b"this is not a photo, just text pretending" * 20, "fake.jpg")
    check(r.status_code == 400, "a text file named .jpg: 400 not a photo", brief(r))
    r = upload_intake(A, W.PD, b"MZ\x90\x00" + b"\x00" * 200, "tool.exe", "application/octet-stream")
    check(r.status_code == 400, "an .exe: 400 unsupported format", brief(r))
    after = files_under(tmp_dir) | files_under(intake_dir)
    check(after == before, "nothing of the refused files is left on disk", f"{len(after - before)} new files")
    d = jd(call("GET", f"/intake/{W.PD}", A))
    check(len(d.get("photos") or []) == 1, "the draft still has exactly its one photo", f"{len(d.get('photos') or [])}")
    check(len(jd(call("GET", f"/reports/{W.PF}", A)).get("photo_urls") or []) == before_photos,
          "the case's photos are unchanged")
    check(W.proc.poll() is None and call("GET", "/health").status_code == 200, "the api is still up and healthy")
    log = api_log()
    check("Traceback" not in log and "MemoryError" not in log, "no traceback or memory error in the api log")


def same_site() -> None:
    r = call("POST", "/intake", W.B, headers={"Origin": "https://evil.example"})
    check(r.status_code == 403 and "another site" in (jd(r).get("detail") or ""),
          "a POST from another site's page (Origin evil.example), signed in: 403", brief(r))
    r = call("POST", "/intake", W.B, headers={"Origin": "null"})
    check(r.status_code == 403, "Origin null (a sandboxed frame): 403", brief(r))
    r = call("DELETE", f"/reports/{W.PD}", W.A, headers={"Origin": "https://carlink.34-16-92-98.sslip.io.evil.example"})
    check(r.status_code == 403, "an Origin that only starts like ours: 403", brief(r))
    r = call("POST", "/auth/login", json={"email": W.E.login, "password": PASSWORD}, ip=fresh_ip(),
             headers={"Origin": "https://evil.example"})
    check(r.status_code == 403 and not session_from(r), "another site can't sign a visitor in (login from evil.example: 403)", brief(r))
    r = call("GET", "/auth/me", W.B, headers={"Origin": "https://evil.example"})
    check(r.status_code == 200, "a GET is not refused for its Origin (reads are what CORS governs)", brief(r))
    r = call("OPTIONS", "/reports", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    check(r.headers.get("access-control-allow-origin") not in ("*", "https://evil.example"),
          "CORS never allows another site to read answers", repr(r.headers.get("access-control-allow-origin")))
    r = call("OPTIONS", "/reports", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    print(f"  note  CORS for the dev server origin http://localhost:3000: allow-origin={r.headers.get('access-control-allow-origin')!r}, "
          f"allow-credentials={r.headers.get('access-control-allow-credentials')!r}")


def csp_reports() -> None:
    page = f"https://carlink.test/reports/{W.PF}?tab=annex#qa-fragment-not-for-logs"
    body = {"csp-report": {"document-uri": page, "violated-directive": "script-src-elem",
                           "effective-directive": "script-src-elem",
                           "blocked-uri": f"https://cdn.qa-example.test/lib/x.js?case={W.PF}", "source-file": page,
                           "script-sample": "alert('qa sample')", "referrer": page}}
    r = call("POST", "/csp-report", content=json.dumps(body), headers={"Content-Type": "application/csp-report", "Origin": "null"})
    check(r.status_code == 204, "a report-uri report, signed out, Origin null: 204", brief(r))
    batch = [{"type": "csp-violation", "url": page,
              "body": {"documentURL": page, "effectiveDirective": "img-src", "blockedURL": "https://img.qa-example.test/p.png?x=1"}}]
    r = call("POST", "/csp-report", content=json.dumps(batch), headers={"Content-Type": "application/reports+json"})
    check(r.status_code == 204, "a Reporting API batch: 204", brief(r))
    r = call("POST", "/csp-report", content=b"{" * 9000, headers={"Content-Type": "application/csp-report"})
    check(r.status_code == 413, "over 8 KB: 413", brief(r))
    r = call("POST", "/csp-report", content=b"[" * 50 + b"]" * 50, headers={"Content-Type": "application/csp-report"})
    check(r.status_code == 400, "nested 50 deep: 400, no crash", brief(r))
    r = call("POST", "/csp-report", content=b"not json", headers={"Content-Type": "application/json"})
    check(r.status_code == 400, "not JSON: 400", brief(r))
    r = call("POST", "/csp-report", content=b"{}", headers={"Content-Type": "text/plain"})
    check(r.status_code == 415, "another content type: 415", brief(r))
    time.sleep(0.5)
    log = api_log()
    lines = [ln for ln in log.splitlines() if "CSP report-only" in ln]
    check(any("script-src-elem would block https://cdn.qa-example.test" in ln for ln in lines),
          "the api log has one line: directive + blocked origin", repr(lines[:2]))
    check(any("img-src would block https://img.qa-example.test" in ln for ln in lines), "and one for the batch", repr(lines[:3]))
    # The case id is in other requests' access lines (uvicorn logs paths,
    # as nginx does); in the CSP lines it must not be. The rest was only
    # ever in the reports' bodies, so it must be nowhere.
    leaked = [w for w in ("qa-fragment-not-for-logs", "/lib/x.js", "qa sample", "tab=annex", "p.png", "x=1") if w in log]
    leaked += [W.PF for ln in lines if W.PF in ln][:1]
    check(not leaked, "the log holds no page address, case id, path, query, fragment or script sample", repr(leaked))


def intake_budget() -> None:
    C = sign_up("C", "qa-charlie")
    W.C = C
    W.tokens.append(C.token)
    r = call("POST", "/intake", C)
    need(r.status_code == 200, "C (fresh signup, unvetted) starts a draft", brief(r))
    draft = jd(r)["id"]
    t = time.time()
    answers = [upload_intake(C, draft, jpeg(), f"IMG_{i:04d}.jpg", position=i) for i in range(61)]
    took = time.time() - t
    codes = [a.status_code for a in answers]
    # S-M2, closed: New Intake is held to the hourly photo budget the case
    # form has (app/api/limits.charge_photo_uploads), one count for both.
    check(codes[:60] == [200] * 60, f"C's first 60 New Intake photos in an hour: 200 ({took:.0f} s for 61)",
          f"refusals {sorted(set(c for c in codes[:60] if c != 200))}")
    check(codes[60] == 429 and jd(answers[60]).get("code") == "rate_limited",
          "the 61st: 429 rate_limited (S-M2: the unvetted hourly photo budget, 60 an hour)", brief(answers[60]))
    r = call("POST", "/reports", C, json={"draft": case_data("QA budget case", "TST2002B"), "temp_photo_paths": []})
    need(r.status_code == 200 and jd(r).get("id"), "C files a manual case", brief(r))
    case_id = jd(r)["id"]
    r = call("POST", f"/reports/{case_id}/upload-photos", C,
             files=[("photos", (f"IMG_{i:04d}.jpg", jpeg(), "image/jpeg")) for i in range(3)])
    check(r.status_code == 429 and jd(r).get("code") == "rate_limited",
          "the case form shares that hour's count: 3 more photos there -> 429 rate_limited", brief(r))


def logs_and_ai() -> None:
    time.sleep(0.3)
    log = api_log()
    tokens = [t for t in W.tokens if t and len(t) >= 20]
    found = [t[:4] + "..." for t in tokens if t in log]
    check(tokens and not found, f"none of the {len(tokens)} session and link tokens is in the api log", repr(found))
    check(PASSWORD not in log and PASSWORD_2 not in log, "no password in the api log")
    check("Traceback" not in log, "no traceback in the api log", log[log.find("Traceback"):][:300] if "Traceback" in log else "")
    calls = AI_CALLS_FILE.read_text(encoding="utf-8").splitlines() if AI_CALLS_FILE.exists() else []
    check(not calls, "0 Gemini calls in the whole run", repr(calls[:3]))


def stop_api() -> None:
    if W.proc is not None and W.proc.poll() is None:
        W.proc.terminate()
        try:
            W.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            W.proc.kill()


def main() -> int:
    t0 = time.time()
    try:
        run_section("setup: the api as production starts it", start_api)
        if FAILURES:
            return summary(t0)
        run_section("setup: made-up people and a case", setup_people)
        if FAILURES:
            return summary(t0)
        for name, fn in (
            ("cookie flags, sign-out (G13)", cookies_and_sign_out),
            ("signed out: 401 everywhere but the public paths (G13)", signed_out),
            ("two plain users: case, photos, PDF, Excel by id (G6)", cross_account),
            ("admin pages' API: 403 for a plain user and for staff (G6/G8)", admin_only),
            ("invite and reset links: once, expire, revoke (G6)", links),
            ("disable signs out; role and tick changes apply at once (G6)", disable_and_roles),
            ("sessions: idle limit, 7-day end, own password change (G6)", sessions),
            ("wrong passwords: per account and per network (G6, S-L4)", lockout),
            ("image bombs and non-images (G13)", bombs),
            ("requests from another site (G13)", same_site),
            ("CSP reports: what reaches the log (G13)", csp_reports),
            ("New Intake upload budget for unvetted accounts (S-M2)", intake_budget),
            ("the api log and the AI (G13)", logs_and_ai),
        ):
            run_section(name, fn)
    finally:
        stop_api()
    return summary(t0)


def summary(t0: float) -> int:
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed in {time.time() - t0:.0f} s")
    if KNOWN_OPEN:
        print("Known open findings seen (not failures):")
        for line in KNOWN_OPEN:
            print(f"  {line}")
    for section, label, why in FAILURES:
        print(f"  FAIL [{section}] {label}" + (f"  -- {why}" if why else ""))
    if FAILURES:
        print("--- last lines of the api log ---")
        print(api_log()[-1500:])
    return 1 if FAILURES else 0


if __name__ == "__main__":
    code = main()
    # Made-up data only, but no reason to leave it behind (QA_KEEP_TMP=1 keeps it).
    if not os.environ.get("QA_KEEP_TMP"):
        shutil.rmtree(_tmp, ignore_errors=True)
    sys.exit(code)
