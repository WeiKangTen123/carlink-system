"""POST /csp-report (/api/csp-report from outside): what browsers report the
Content-Security-Policy-Report-Only header (infra/nginx.conf) would have
blocked. Nothing is blocked yet; these reports show what a real policy
would break before it is switched on (security review M6).

One log line per kind of report: the directive and the blocked origin, and
nothing else. Never the page's address, the blocked URL's path or query, a
script sample or the visitor's address: a page address can carry a case id
or a one-time link, a blocked URL anything a page put in it.

    INFO:app.api.csp_report:CSP report-only: script-src-elem would block https://cdn.example

Public on purpose (no session, no same-site check: app/auth/middleware.py),
because the browser sends these itself, without the page, and its Origin can
be "null". It changes nothing but the log, which is capped three ways:
nginx's own rate limit and 8 KB body limit on /api/csp-report, the same
8 KB here, and at most LINES_PER_MINUTE lines a minute in this process, each
kind (directive, origin) at most once every REPEAT_SECONDS.
"""
import json
import logging
import re
import threading
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.auth.middleware import CSP_REPORT_PATH

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_BODY = 8 * 1024
# Reports read from one request (the Reporting API sends a batch).
MAX_REPORTS = 10
# How deeply arrays and objects may nest: a real report is 3 deep. 8 KB of
# "[" would otherwise reach Python's recursion limit in json.loads (a 500
# and a long traceback per request).
MAX_DEPTH = 8
LINES_PER_MINUTE = 20
REPEAT_SECONDS = 600
_CONTENT_TYPES = ("application/csp-report", "application/json", "application/reports+json")
_DIRECTIVE = re.compile(r"[a-z][a-z-]{0,39}")
# What browsers write instead of a URL: 'inline', 'eval', 'wasm-eval',
# 'trusted-types-sink', ...
_KEYWORD = re.compile(r"[a-z][a-z-]{0,39}")
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]{0,19}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\]")
_WEB = ("http", "https", "ws", "wss")

_lock = threading.Lock()
_seen: dict[tuple[str, str], float] = {}
_window = {"start": 0.0, "lines": 0, "dropped": 0}


def directive_of(report: dict) -> str:
    raw = (report.get("effective-directive") or report.get("effectiveDirective")
           or report.get("violated-directive") or report.get("violatedDirective") or "")
    word = str(raw).strip().split(" ", 1)[0].lower()
    return word if _DIRECTIVE.fullmatch(word) else "unknown"


def origin_of(blocked) -> str:
    """The blocked resource reduced to what the log may hold: a keyword
    ("inline", "eval"), a scheme ("data:", "blob:", "chrome-extension:"), or
    an http(s)/ws(s) origin -- never a path, query or fragment."""
    text = str(blocked or "").strip()
    if not text:
        return "none"
    if ":" not in text:
        word = text.lower()
        return word if _KEYWORD.fullmatch(word) else "other"
    scheme = text.split(":", 1)[0].lower()
    if not _SCHEME.fullmatch(scheme):
        return "other"
    if scheme not in _WEB:
        return f"{scheme}:"
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return f"{scheme}:"
    if not host or not _HOST.fullmatch(host if ":" not in host else f"[{host}]"):
        return f"{scheme}:"
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}" + (f":{port}" if port else "")


def _reports(payload) -> list[dict]:
    """The violation bodies in a report-uri ({"csp-report": {...}}) or a
    Reporting API ([{"type": "csp-violation", "body": {...}}]) payload."""
    if isinstance(payload, dict):
        inner = payload.get("csp-report")
        return [inner] if isinstance(inner, dict) else []
    if isinstance(payload, list):
        return [r["body"] for r in payload[:MAX_REPORTS]
                if isinstance(r, dict) and r.get("type") == "csp-violation" and isinstance(r.get("body"), dict)]
    return []


def _log(directive: str, origin: str) -> None:
    now = time.monotonic()
    with _lock:
        if now - _window["start"] >= 60:
            if _window["dropped"]:
                logger.info("CSP report-only: %d more report(s) not logged (over %d lines a minute)",
                            _window["dropped"], LINES_PER_MINUTE)
            _window.update(start=now, lines=0, dropped=0)
        last = _seen.get((directive, origin))
        if last is not None and now - last < REPEAT_SECONDS:
            return
        if _window["lines"] >= LINES_PER_MINUTE:
            _window["dropped"] += 1
            return
        if len(_seen) > 500:
            _seen.clear()
        _seen[(directive, origin)] = now
        _window["lines"] += 1
    logger.info("CSP report-only: %s would block %s", directive, origin)


def too_deep(body: bytes, limit: int = MAX_DEPTH) -> bool:
    """Whether arrays/objects nest deeper than limit (strings skipped), read
    in one pass before any parsing."""
    depth, in_string, escaped = 0, False, False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x5D, 0x7D):  # ] }
            depth -= 1
    return False


def forget() -> None:
    """Tests: start the caps over."""
    with _lock:
        _seen.clear()
        _window.update(start=0.0, lines=0, dropped=0)


@router.post(CSP_REPORT_PATH, status_code=204)
async def csp_report(request: Request) -> Response:
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
        return Response(status_code=413)
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind not in _CONTENT_TYPES:
        return Response(status_code=415)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return Response(status_code=413)
    if too_deep(body):
        return Response(status_code=400)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return Response(status_code=400)
    for report in _reports(payload):
        _log(directive_of(report), origin_of(report.get("blocked-uri", report.get("blockedURL"))))
    return Response(status_code=204)
