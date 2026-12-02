"""POST /csp-report: browsers' Content-Security-Policy-Report-Only reports
(security review M6; app/api/csp_report.py, infra/nginx.conf).

    python scripts/test_csp_report.py

  1. public: no session, and no same-site check (a browser's report can
     carry Origin "null"), while other POSTs keep that check;
  2. both formats (report-uri's application/csp-report, the Reporting API's
     application/reports+json) are read, and each gives one log line: the
     directive and the blocked origin;
  3. nothing personal or long is ever logged: no page address, path, query,
     fragment, user name or password in a URL, script sample, referrer or
     client address; odd values become "unknown" / "other";
  4. size and type: over 8 KB 413, not JSON 400, another content type 415;
  5. the log is capped: a repeated report once per REPEAT_SECONDS, at most
     LINES_PER_MINUTE lines a minute, the rest counted in one line.

Offline: a temporary database and storage, no network.
"""
import json
import logging
import os
import socket
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="csp-report-test-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

LINES: list[str] = []


class _Keep(logging.Handler):
    def emit(self, record):
        LINES.append(record.getMessage())


from fastapi.testclient import TestClient  # noqa: E402

from app.api import csp_report  # noqa: E402
from app.api.main import app  # noqa: E402
from app.reports.db import init_db  # noqa: E402

init_db()

logging.getLogger("app.api.csp_report").addHandler(_Keep(level=logging.DEBUG))
logging.getLogger("app.api.csp_report").setLevel(logging.INFO)

BASE = "https://carlink.test"
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}

# Things a page or a blocked URL could carry that must never reach the log.
PRIVATE = ("SECRET-TOKEN-123", "Ali bin Abu", "WXY1234", "hunter2", "secret-sample", "/files/incidents",
           "case=abc", "#frag", "testclient", "/intake/xyz")


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
        return True
    FAILURES.append((_section["name"], label + (f"  [{why}]" if why else "")))
    print(f"    FAIL {label}" + (f"\n           got: {why}" if why else ""))
    return False


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n[{name}]")
    csp_report.forget()
    try:
        fn()
    except Exception as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).resolve() == Path(__file__).resolve()]
        msg = f"section stopped by {type(exc).__name__}: {exc} (test line {frames[-1].lineno if frames else -1})"
        FAILURES.append((name, msg))
        print(f"    FAIL {msg}")


C = TestClient(app, base_url=BASE, raise_server_exceptions=False)


def old_style(directive: str, blocked: str, **extra) -> dict:
    """A report as report-uri sends it."""
    return {"csp-report": {
        "document-uri": "https://carlink.test/intake/xyz?case=abc&token=SECRET-TOKEN-123#frag",
        "referrer": "https://carlink.test/files/incidents/2026/x?name=Ali bin Abu",
        "violated-directive": directive, "effective-directive": directive,
        "original-policy": "default-src 'self'", "disposition": "report", "blocked-uri": blocked,
        "status-code": 200, "source-file": "https://carlink.test/_next/static/chunks/a.js?plate=WXY1234",
        "script-sample": "secret-sample", **extra}}


def post(payload, kind: str = "application/csp-report", **headers):
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    return C.post("/csp-report", content=body, headers={"Content-Type": kind, **headers})


def logged_since(mark: int) -> list[str]:
    return LINES[mark:]


# ================================================================= sections
def public() -> None:
    mark = len(LINES)
    r = post(old_style("script-src-elem", "https://cdn.example/lib.js?x=1"))
    check(r.status_code == 204, "signed out: POST /csp-report -> 204", f"{r.status_code} {r.text[:120]}")
    check(logged_since(mark) == ["CSP report-only: script-src-elem would block https://cdn.example"],
          "one line: the directive and the blocked origin", repr(logged_since(mark)))
    for origin in ("null", "https://evil.example"):
        r = post(old_style("img-src", "https://img.example/a.png"), Origin=origin)
        check(r.status_code == 204, f"Origin {origin}: still 204 (the browser sends it, not a page)", str(r.status_code))
    r = C.post("/auth/login", json={"username": "x", "password": "y"}, headers={"Origin": "https://evil.example"})
    check(r.status_code == 403, "...while other POSTs keep the same-site check (/auth/login from another site -> 403)",
          str(r.status_code))
    r = C.post("/csp-report/", content="{}", headers={"Content-Type": "application/csp-report"})
    check(r.status_code in (401, 404, 405, 307), "only the exact path is open (/csp-report/ isn't)", str(r.status_code))
    r = C.get("/csp-report")
    check(r.status_code == 405, "GET -> 405 (POST only)", str(r.status_code))


def formats() -> None:
    mark = len(LINES)
    batch = [
        {"type": "csp-violation", "url": "https://carlink.test/reports/1?token=SECRET-TOKEN-123",
         "body": {"documentURL": "https://carlink.test/x?token=SECRET-TOKEN-123", "effectiveDirective": "connect-src",
                  "blockedURL": "wss://socket.example:8443/live?u=hunter2", "disposition": "report",
                  "sample": "secret-sample"}},
        {"type": "deprecation", "body": {"id": "x"}},
        {"type": "csp-violation", "body": {"effectiveDirective": "script-src-elem", "blockedURL": "inline"}},
    ]
    r = post(batch, kind="application/reports+json")
    check(r.status_code == 204, "the Reporting API's batch -> 204", str(r.status_code))
    check(logged_since(mark) == ["CSP report-only: connect-src would block wss://socket.example:8443",
                                 "CSP report-only: script-src-elem would block inline"],
          "one line per csp-violation (other report types skipped)", repr(logged_since(mark)))
    mark = len(LINES)
    r = post(old_style("style-src-attr", "inline"), kind="application/json")
    check(r.status_code == 204 and logged_since(mark) == ["CSP report-only: style-src-attr would block inline"],
          "application/json is read too", repr(logged_since(mark)))


def nothing_private() -> None:
    o = csp_report.origin_of
    cases = {
        "https://user:hunter2@evil.example:8443/p/WXY1234?q=Ali#frag": "https://evil.example:8443",
        "http://EVIL.example/a": "http://evil.example",
        "https://[2001:db8::1]:444/x?y": "https://[2001:db8::1]:444",
        "data:image/png;base64,AAAA": "data:",
        "blob:https://carlink.test/0b7c-uuid": "blob:",
        "chrome-extension://abcdef/inject.js": "chrome-extension:",
        "inline": "inline",
        "eval": "eval",
        "wasm-eval": "wasm-eval",
        "trusted-types-sink": "trusted-types-sink",
        "": "none",
        None: "none",
        "<script>alert(1)</script>": "other",
        "Ali bin Abu": "other",
        "https://bad host/x": "https:",
        "1ttp://x": "other",
        "javascript:alert(document.cookie)": "javascript:",
        "https://évil.example/": "https:",
    }
    for given, want in cases.items():
        check(o(given) == want, f"blocked {given!r:.48} -> {want}", repr(o(given)))
    d = csp_report.directive_of
    check(d({"violated-directive": "script-src 'self' 'unsafe-inline'"}) == "script-src",
          "an old browser's 'violated-directive' with its sources -> the directive's name only")
    check(d({"effective-directive": "script-src\nINFO:fake log line"}) == "unknown", "a line break in it -> unknown")
    check(d({"effective-directive": "x" * 80}) == "unknown" and d({}) == "unknown", "too long or missing -> unknown")
    mark = len(LINES)
    post(old_style("img-src", "https://user:hunter2@img.example/files/incidents/a.jpg?case=abc#frag"))
    post(old_style("script-src-elem\r\nFORGED", "inline"))
    lines = logged_since(mark)
    check(lines == ["CSP report-only: img-src would block https://img.example",
                    "CSP report-only: unknown would block inline"], "what is logged", repr(lines))
    joined = " ".join(LINES)
    found = [p for p in PRIVATE if p in joined]
    check(not found, f"none of the page addresses, paths, queries, names, samples or the client in any of {len(LINES)} lines",
          repr(found))


def limits() -> None:
    mark = len(LINES)
    big = old_style("img-src", "https://x.example/" + "a" * (csp_report.MAX_BODY + 10))
    r = post(big)
    check(r.status_code == 413 and logged_since(mark) == [], f"a body over {csp_report.MAX_BODY} bytes -> 413, nothing logged",
          str(r.status_code))
    r = post(b"{not json", kind="application/csp-report")
    check(r.status_code == 400, "not JSON -> 400", str(r.status_code))
    r = post(b"[" * 8000)
    check(r.status_code == 400, "8 KB of '[' (json.loads would hit the recursion limit) -> 400, not a 500",
          str(r.status_code))
    deep = {"csp-report": {"effective-directive": "img-src", "blocked-uri": "x"}}
    for _ in range(csp_report.MAX_DEPTH):
        deep = {"a": [deep]}
    r = post(deep)
    check(r.status_code == 400, f"valid JSON nested deeper than {csp_report.MAX_DEPTH} -> 400", str(r.status_code))
    check(not csp_report.too_deep(b'{"csp-report": {"blocked-uri": "[[[[[[[[[[[[[[[[[[[["}}'),
          "brackets inside a string don't count")
    r = post(old_style("img-src", "https://x.example/"), kind="text/plain")
    check(r.status_code == 415, "text/plain -> 415", str(r.status_code))
    r = post("[1, 2, 3]")
    check(r.status_code == 204, "JSON that isn't a report -> 204, nothing logged", str(r.status_code))
    check(logged_since(mark) == [], "nothing logged for any of these", repr(logged_since(mark)))
    many = [{"type": "csp-violation", "body": {"effectiveDirective": "img-src", "blockedURL": f"https://h{i}.example/"}}
            for i in range(50)]
    mark = len(LINES)
    post(many, kind="application/reports+json")
    check(len(logged_since(mark)) == csp_report.MAX_REPORTS, f"at most {csp_report.MAX_REPORTS} reports read from one request",
          str(len(logged_since(mark))))


def capped() -> None:
    mark = len(LINES)
    for _ in range(5):
        post(old_style("font-src", "https://fonts.example/a.woff2"))
    check(len(logged_since(mark)) == 1, f"the same report 5 times -> 1 line (each kind once per {csp_report.REPEAT_SECONDS}s)",
          repr(logged_since(mark)))
    for i in range(csp_report.LINES_PER_MINUTE + 15):
        post(old_style("img-src", f"https://h{i}.example/x.png"))
    lines = logged_since(mark)
    check(len(lines) == csp_report.LINES_PER_MINUTE, f"{csp_report.LINES_PER_MINUTE} lines a minute at most",
          str(len(lines)))
    # A minute on: the next line first says how many weren't logged.
    csp_report._window["start"] -= 61
    mark = len(LINES)
    post(old_style("media-src", "https://m.example/a.mp3"))
    lines = logged_since(mark)
    check(len(lines) == 2 and lines[0] == f"CSP report-only: 16 more report(s) not logged (over {csp_report.LINES_PER_MINUTE}"
          " lines a minute)" and lines[1] == "CSP report-only: media-src would block https://m.example",
          "a minute on: one line counting the rest, then logging again", repr(lines))
    # REPEAT_SECONDS on, the same kind is logged again.
    for kind in list(csp_report._seen):
        csp_report._seen[kind] -= csp_report.REPEAT_SECONDS + 1
    mark = len(LINES)
    post(old_style("font-src", "https://fonts.example/b.woff2"))
    check(len(logged_since(mark)) == 1, "the same kind again after REPEAT_SECONDS -> logged again", repr(logged_since(mark)))


def all_lines() -> None:
    found = [p for p in PRIVATE if any(p in line for line in LINES)]
    check(not found, f"none of the private values in any of the {len(LINES)} lines of the whole run", repr(found))
    check(all(line.startswith("CSP report-only: ") for line in LINES), "every line is one of the route's two shapes")


def main() -> int:
    for name, fn in (
        ("1. public, and only this path", public),
        ("2. both report formats, one line each", formats),
        ("3. nothing personal in the log", nothing_private),
        ("4. size and type limits", limits),
        ("5. the log is capped", capped),
        ("6. the whole run's log", all_lines),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
