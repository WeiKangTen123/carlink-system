"""QA Q5: the outside-in checks of scripts/test_qa_outside_in.py, run against
STAGING through its real nginx, as the three seeded accounts. Not a CI test
(CI runs test_*.py and check_*.py only): the lead runs it in a booked
staging slot. 0 AI calls: every request goes through call(), which refuses
any route that could reach Gemini.

    export QA_STAGING_ADMIN_PASSWORD=...   # from the password manager, never typed into chat
    export QA_STAGING_STAFF_PASSWORD=...
    export QA_STAGING_USER_PASSWORD=...
    python scripts/qa_staging_outside_in.py --base https://carlink-staging.34-16-92-98.sslip.io

    # a dry run against the local sandbox api (no nginx, no dashboard):
    python scripts/qa_staging_outside_in.py --base http://127.0.0.1:38080 --api-prefix "" --api-only

Logins default to staging-admin, staging-staff and staging-user
(scripts/seed_staging.py); QA_STAGING_{ADMIN,STAFF,USER}_LOGIN override.
Refuses production's address. Never prints a password, token or cookie.

What it changes on staging (made-up data only): one invited account
qa-stg-<time> (made, made admin and back, reset, then left DISABLED), one
draft of staging-user's (bomb uploads refused, then deleted), one made-up
CSP report in the api log. Signups stay closed (nothing writes them).
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import secrets
import struct
import sys
import time
import zlib
from urllib.parse import urlsplit

import httpx

PROD_HOST = "carlink.34-16-92-98.sslip.io"
COOKIE_NAMES = ("__Host-carlink_session", "carlink_session")
LOCK = "Only admins can open this part of Settings"
WRONG = "Email, username or password is wrong."
# Routes that can call Gemini (or start work that does): never sent.
AI_ROUTES = re.compile(r"/(process|ai-enrich(-all)?|annex-suggestions/ai|ai-key/test|setup/test/[^/]+|catalogue/lookup)$")
ADMIN_GETS = ("/users", "/account-links", "/system/info", "/ai-usage", "/admin/ai-accuracy", "/admin/retention",
              "/admin/components", "/admin/learned-links", "/admin/promotion-candidates",
              "/admin/ai-accuracy/measure", "/admin/l1-rules", "/admin/user-prices", "/setup/llm-keys",
              "/admin/observations/summary", "/admin/components/seed")
ADMIN_WRITES = (("PUT", "/settings"), ("PUT", "/signup-settings"), ("POST", "/users"), ("POST", "/account-links"),
                ("POST", "/reports/reassign"), ("POST", "/admin/components/rollback"), ("POST", "/admin/link-switches"))
SETTINGS_PAGES = ("/settings/users", "/settings/company", "/settings/ai-usage", "/settings/ai-accuracy")

PASSED = [0]
FAILURES: list[str] = []


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"  ok    {label}")
        return True
    FAILURES.append(label + (f" -- {why}" if why else ""))
    print(f"  FAIL  {label}" + (f"  -- {why}" if why else ""))
    return False


def note(text: str) -> None:
    print(f"  note  {text}")


class Target:
    def __init__(self, base: str, api_prefix: str):
        self.base, self.api = base.rstrip("/"), api_prefix
        self.client = httpx.Client(base_url=self.base, timeout=60, trust_env=False, follow_redirects=False)
        self.cookie_name = COOKIE_NAMES[0]

    def call(self, method: str, path: str, token: str | None = None, *, api: bool = True,
             headers: dict | None = None, **kw) -> httpx.Response:
        if AI_ROUTES.search(path.split("?")[0]):
            raise SystemExit(f"refused to send {method} {path}: it can reach the AI")
        h = dict(headers or {})
        if token:
            h["Cookie"] = f"{self.cookie_name}={token}"
        r = self.client.request(method, (self.api if api else "") + path, headers=h, **kw)
        self.client.cookies.clear()
        return r


def js(r):
    try:
        return r.json()
    except ValueError:
        return None


def jd(r) -> dict:
    body = js(r)
    return body if isinstance(body, dict) else {}


def short(r) -> str:
    body = js(r)
    if isinstance(body, dict):
        body = {k: ("***" if "token" in k or "password" in k else v) for k, v in body.items()}
    return f"{r.status_code} {json.dumps(body)[:140] if body is not None else ''}"


def cookie_of(r) -> tuple[str | None, str | None, dict]:
    for raw in r.headers.get_list("set-cookie"):
        first, *attrs = [p.strip() for p in raw.split(";")]
        name, _, value = first.partition("=")
        if name in COOKIE_NAMES:
            parsed = {}
            for a in attrs:
                k, eq, v = a.partition("=")
                parsed[k.strip().lower()] = v.strip() if eq else True
            return name, value.strip('"') or None, parsed
    return None, None, {}


def png_bytes(width: int, height: int, *, body: bool = True) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    if body:
        packer = zlib.compressobj(6)
        idat = b"".join(packer.compress(b"\x00" * (width + 1)) for _ in range(height)) + packer.flush()
    else:
        idat = zlib.compress(b"")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def jpeg_claiming(width: int, height: int) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (120, 60, 30)).save(buf, "JPEG")
    data = bytearray(buf.getvalue())
    i = 2
    while i + 4 <= len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            data[i + 5:i + 7], data[i + 7:i + 9] = height.to_bytes(2, "big"), width.to_bytes(2, "big")
            return bytes(data)
        i += 2 + length
    raise AssertionError("no SOF marker")


# ---------------------------------------------------------------- checks
def headers_and_robots(t: Target) -> None:
    print("\n=== headers, robots and 401s, signed out")
    want = {"strict-transport-security": None, "x-content-type-options": "nosniff", "x-frame-options": "SAMEORIGIN",
            "referrer-policy": None, "permissions-policy": None, "content-security-policy-report-only": None}
    for path in ("/login", "/api/health"):
        r = t.call("GET", path, api=False)
        for name, value in want.items():
            got = r.headers.get_list(name)
            check(got and (value is None or all(v.strip() == value for g in got for v in g.split(","))),
                  f"{path}: {name}" + (f" = {value}" if value else " present"), repr(got))
            if len(got) > 1:
                note(f"{path}: {name} sent {len(got)} times (host nginx and the stack's nginx both add it): {got}")
        check(not r.headers.get("x-powered-by"), f"{path}: no X-Powered-By", repr(r.headers.get("x-powered-by")))
        check("noindex" in (r.headers.get("x-robots-tag") or ""), f"{path}: X-Robots-Tag noindex", repr(r.headers.get("x-robots-tag")))
        server = r.headers.get("server", "")
        check(not re.search(r"\d", server), f"{path}: Server header has no version ({server!r})")
    # The invite page asks for no-referrer and no-store (dashboard
    # next.config.ts). The host nginx adds its own Referrer-Policy on top;
    # with two values a browser uses the LAST one it knows.
    r = t.call("GET", "/invite", api=False)
    policies = [v.strip() for g in r.headers.get_list("referrer-policy") for v in g.split(",") if v.strip()]
    check(policies and policies[-1] == "no-referrer", "/invite: the effective Referrer-Policy is no-referrer", repr(policies))
    check("no-store" in (r.headers.get("cache-control") or ""), "/invite: Cache-Control no-store", repr(r.headers.get("cache-control")))
    r = t.call("GET", "/robots.txt", api=False)
    check(r.status_code == 200 and "Disallow: /" in r.text, "/robots.txt disallows everything", f"{r.status_code} {r.text[:60]!r}")
    for path, ok_codes in (("/auth/me", (401,)), ("/reports", (401,)), ("/users", (401,)), ("/health/deep", (404,)),
                           ("/catalogue-worker/claim", (404, 405)), ("/docs", (401, 404)), ("/openapi.json", (401, 404))):
        r = t.call("GET", path)
        check(r.status_code in ok_codes, f"signed out GET /api{path}: {ok_codes}", str(r.status_code))
    for path in ("/files/carlink.db", "/files/storage/carlink.db", "/files/intake/qa-x.jpg", "/files/incidents/qa/x.jpg"):
        r = t.call("GET", path, api=False)
        check(r.status_code in (401, 404) and b"SQLite format 3" not in r.content, f"signed out GET {path}: 401/404", str(r.status_code))
    r = t.call("GET", "/settings/users", api=False)
    check(r.status_code in (302, 307) and "/login" in r.headers.get("location", ""), "signed out /settings/users: to /login",
          f"{r.status_code} {r.headers.get('location')}")


def cookies(t: Target, logins: dict) -> dict:
    print("\n=== sign-in cookie flags")
    tokens = {}
    for label, (login, password) in logins.items():
        r = t.call("POST", "/auth/login", json={"email": login, "password": password})
        name, token, a = cookie_of(r)
        if not check(r.status_code == 200 and token, f"{label} signs in", str(r.status_code)):
            raise SystemExit(f"{label} could not sign in; check its variables")
        tokens[label] = token
        t.cookie_name = name
        secure_site = t.base.startswith("https://")
        if secure_site:
            check(name == "__Host-carlink_session", f"{label}: cookie name has the __Host- prefix", name)
            check(a.get("secure") is True, f"{label}: Secure", repr(a))
        check(a.get("httponly") is True, f"{label}: HttpOnly", repr(a))
        check(str(a.get("samesite", "")).lower() == "lax", f"{label}: SameSite=Lax", repr(a))
        check(a.get("path") == "/" and "domain" not in a, f"{label}: Path=/, no Domain", repr(a))
        check(str(a.get("max-age")) == "604800", f"{label}: Max-Age 7 days", repr(a.get("max-age")))
    return tokens


def cross_account(t: Target, tok: dict) -> None:
    print("\n=== staging-user on staff's cases, photos, PDFs and Excel")
    r = t.call("GET", "/reports", tok["staff"], params={"scope": "all"})
    rows = js(r) if isinstance(js(r), list) else []
    user_rows = js(t.call("GET", "/reports", tok["user"])) or []
    user_ids = {x.get("id") for x in user_rows if isinstance(x, dict)}
    others = [x["id"] for x in rows if isinstance(x, dict) and x.get("id") and x["id"] not in user_ids][:6]
    if not check(others, "staff sees cases that are not staging-user's", f"{r.status_code}, {len(rows)} rows"):
        return
    urls = []
    for cid in others:
        case = jd(t.call("GET", f"/reports/{cid}", tok["staff"]))
        urls += (case.get("photo_urls") or [])[:1] + (case.get("photo_thumb_urls") or [])[:1]
        if case.get("pdf_url"):
            urls.append(case["pdf_url"])
        made_up = t.call("GET", "/reports/0000deadbeef", tok["user"])
        for path in (f"/reports/{cid}", f"/reports/{cid}/download.xlsx", f"/intake/{cid}"):
            r = t.call("GET", path, tok["user"])
            check(r.status_code == 404 and js(r) == js(made_up), f"user GET /api{path.replace(cid, '<case>')}: 404 like a made-up id",
                  short(r))
        r = t.call("HEAD", f"/reports/{cid}/download", tok["user"])
        check(r.status_code == 404, "user HEAD /api/reports/<case>/download: 404", str(r.status_code))
        for method, path in (("PUT", f"/reports/{cid}/annex-a"), ("POST", f"/reports/{cid}/sign-off"),
                             ("DELETE", f"/reports/{cid}"), ("POST", f"/reports/{cid}/upload-photos")):
            r = t.call(method, path, tok["user"], json={} if method != "DELETE" and "upload" not in path else None)
            check(r.status_code == 404, f"user {method} /api{path.replace(cid, '<case>')}: 404", str(r.status_code))
    for url in urls:
        name = url.split("?")[0].rsplit("/", 1)[-1]
        mine = t.call("GET", url, tok["staff"], api=False)
        theirs = t.call("GET", url, tok["user"], api=False)
        check(mine.status_code == 200, f"staff opens {name}: 200", str(mine.status_code))
        check(theirs.status_code == 404, f"user opens {name}: 404", str(theirs.status_code))
    r = t.call("GET", "/reports", tok["user"], params={"scope": "all"})
    check(r.status_code == 403, "user GET /api/reports?scope=all: 403", str(r.status_code))


def admin_gates(t: Target, tok: dict, api_only: bool) -> None:
    print("\n=== admin data and pages: user and staff refused, admin served")
    for path in ADMIN_GETS:
        codes = {who: t.call("GET", path, tok[who]).status_code for who in ("user", "staff", "admin")}
        check(codes["user"] == 403 and codes["staff"] == 403 and codes["admin"] == 200,
              f"GET /api{path}: user 403, staff 403, admin 200", repr(codes))
    for method, path in ADMIN_WRITES:
        for who in ("user", "staff"):
            r = t.call(method, path, tok[who], json={})
            check(r.status_code == 403, f"{who} {method} /api{path} (empty body): 403", str(r.status_code))
    for path in ("/inbox", "/inbox/count"):
        codes = {who: t.call("GET", path, tok[who]).status_code for who in ("user", "staff")}
        check(codes == {"user": 403, "staff": 200}, f"GET /api{path}: user 403, staff 200", repr(codes))
    if api_only:
        return
    for path in SETTINGS_PAGES:
        for who in ("user", "staff", "admin"):
            r = t.call("GET", path, tok[who], api=False)
            locked = LOCK in r.text
            check(r.status_code == 200 and locked == (who != "admin"),
                  f"page {path} as {who}: {'the admins-only notice' if who != 'admin' else 'the real page'}",
                  f"{r.status_code}, notice shown: {locked}")


def links_disable_roles(t: Target, tok: dict) -> None:
    print("\n=== a made-up invited account: links once, role change, reset, disable")
    stamp = time.strftime("%m%d%H%M")
    email, username = f"qa-stg-{stamp}@example.com", f"qa-stg-{stamp}"
    pw1, pw2 = secrets.token_urlsafe(18), secrets.token_urlsafe(18)  # made at run time, never printed
    r = t.call("POST", "/account-links", tok["admin"], json={"email": email, "role": "user", "name": "QA Staging Invitee",
                                                               "expires_hours": 24})
    if not check(r.status_code == 200 and jd(r).get("token"), "admin invites a made-up account", short(r)):
        return
    link = jd(r)["token"]
    check(link not in t.call("GET", "/account-links", tok["admin"]).text, "the links list never shows the token")
    for i in (1, 2):
        r = t.call("POST", "/auth/links/lookup", json={"token": link})
        check(r.status_code == 200, f"lookup #{i} doesn't use it up", short(r))
    r = t.call("POST", "/auth/links/accept", json={"token": link, "username": username, "password": pw1})
    _, inv, _ = cookie_of(r)
    inv_id = jd(r).get("id")
    if not check(r.status_code == 200 and inv and jd(r).get("username") == username, "the invite is accepted once", short(r)):
        return
    r = t.call("POST", "/auth/links/accept", json={"token": link, "username": username + "x", "password": pw1})
    check(r.status_code == 410 and jd(r).get("code") == "used", "a second accept: 410 used", short(r))

    def patch(body):
        return t.call("PATCH", f"/users/{inv_id}", tok["admin"], json=body)

    check(t.call("GET", "/users", inv).status_code == 403, "the new account: GET /api/users 403")
    check(patch({"role": "admin"}).status_code == 200 and t.call("GET", "/users", inv).status_code == 200,
          "made admin: the same session opens GET /api/users")
    check(patch({"role": "user"}).status_code == 200 and t.call("GET", "/users", inv).status_code == 403,
          "back to user: refused at once")
    r = t.call("POST", f"/users/{inv_id}/reset-link", tok["admin"], json={})
    reset = jd(r).get("token")
    if check(r.status_code == 200 and reset, "admin makes a reset link", short(r)):
        r = t.call("POST", "/auth/links/accept", json={"token": reset, "password": pw2})
        _, inv2, _ = cookie_of(r)
        check(r.status_code == 200 and inv2, "the reset link works once", short(r))
        check(t.call("GET", "/auth/me", inv).status_code == 401, "the session from before the reset is ended")
        r = t.call("POST", "/auth/links/accept", json={"token": reset, "password": pw1})
        check(r.status_code == 410 and jd(r).get("code") == "used", "a second use: 410 used", short(r))
        r = t.call("POST", "/auth/login", json={"email": username, "password": pw1})
        check(r.status_code == 401, "the old password no longer works", short(r))
        inv = inv2 or inv
    r = patch({"active": False})
    check(r.status_code == 200 and jd(r).get("active") is False, "admin disables the made-up account", short(r))
    check(t.call("GET", "/auth/me", inv).status_code == 401, "its session is signed out at once")
    r = t.call("POST", "/auth/login", json={"email": username, "password": pw2})
    check(r.status_code == 401 and jd(r).get("detail") == WRONG, "its right password: the same words as a wrong one", short(r))
    note(f"made-up account {username} is left disabled (staging test data)")


def bombs_csrf_csp(t: Target, tok: dict) -> None:
    print("\n=== image bombs, another site's POST, a CSP report (as staging-user)")
    r = t.call("POST", "/intake", tok["user"], headers={"Origin": "https://evil.example"})
    check(r.status_code == 403, "POST /api/intake from another site's page: 403 (nothing made)", short(r))
    r = t.call("POST", "/intake", tok["user"])
    draft = jd(r).get("id")
    if not check(r.status_code == 200 and draft, "staging-user starts a draft", short(r)):
        return
    try:
        for name, data, mime in (("qa-bomb-header.png", png_bytes(13000, 13000, body=False), "image/png"),
                                 ("qa-bomb-ratio.png", png_bytes(9000, 8000), "image/png"),
                                 ("qa-bomb-claim.jpg", jpeg_claiming(13000, 13000), "image/jpeg")):
            t0 = time.time()
            r = t.call("POST", f"/intake/{draft}/photos", tok["user"], files={"file": (name, data, mime)}, data={"position": "0"})
            took = time.time() - t0
            check(r.status_code == 413 and took < 10, f"{name} ({len(data)} bytes): 413 in {took:.1f} s", short(r))
        r = t.call("GET", f"/intake/{draft}", tok["user"])
        check(r.status_code == 200 and not jd(r).get("photos"), "the draft has no photo", short(r))
        check(t.call("GET", "/health").status_code == 200, "the api is still healthy")
    finally:
        r = t.call("DELETE", f"/reports/{draft}", tok["user"])
        check(r.status_code == 200, "the draft is deleted again", short(r))
    marker = f"qa-csp-{secrets.token_hex(4)}"
    body = {"csp-report": {"document-uri": f"{t.base}/reports/0000deadbeef#{marker}", "violated-directive": "script-src-elem",
                           "blocked-uri": f"https://cdn.qa-example.test/{marker}.js"}}
    r = t.call("POST", "/csp-report", content=json.dumps(body), headers={"Content-Type": "application/csp-report", "Origin": "null"})
    check(r.status_code == 204, "a made-up CSP report: 204", str(r.status_code))
    note(f"in the api log there should now be 'script-src-elem would block https://cdn.qa-example.test' and NOT '{marker}'")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--api-prefix", default="/api")
    ap.add_argument("--api-only", action="store_true", help="no nginx/dashboard checks (a local dry run)")
    args = ap.parse_args()
    host = (urlsplit(args.base).hostname or "").lower()
    if host == PROD_HOST or not ("staging" in host or host in ("127.0.0.1", "localhost")):
        print(f"refused: {host} is not staging or this PC")
        return 2
    logins = {}
    for label in ("admin", "staff", "user"):
        login = os.environ.get(f"QA_STAGING_{label.upper()}_LOGIN", f"staging-{label}")
        password = os.environ.get(f"QA_STAGING_{label.upper()}_PASSWORD")
        if not password:
            print(f"set QA_STAGING_{label.upper()}_PASSWORD (from the password manager)")
            return 2
        logins[label] = (login, password)
    t = Target(args.base, args.api_prefix)
    t0 = time.time()
    if not args.api_only:
        headers_and_robots(t)
    tok = cookies(t, logins)
    cross_account(t, tok)
    admin_gates(t, tok, args.api_only)
    links_disable_roles(t, tok)
    bombs_csrf_csp(t, tok)
    for label in ("admin", "staff", "user"):
        t.call("POST", "/auth/logout", tok[label])
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed in {time.time() - t0:.0f} s (0 AI calls)")
    for f in FAILURES:
        print(f"  FAIL  {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
