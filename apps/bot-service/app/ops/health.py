"""Health checks: does the database answer, and can storage be written?

    GET /health                 the old answer, {"status": "ok"}: the process is up
                                (deploy.sh's smoke and the host's checks use it)
    GET /health/deep            these checks, for the api's own container
                                healthcheck: local only (404 through nginx),
                                cached for a few seconds, 503 when one fails
    python -m app.ops.health    the same checks without HTTP (the Telegram
                                bot's container healthcheck)
    python -m app.ops.health --http http://127.0.0.1:8000/health/deep
                                asks the api (the api container's healthcheck:
                                proves the server answers, not only the files)

What is checked, cheaply (one trivial query, one tiny file):
  database  the file opens read-write, its schema can be read, and the write
            lock can be taken within 2 s (BEGIN IMMEDIATE, then ROLLBACK:
            nothing is written). A damaged header, a read-only file or a lock
            held for longer than that fails.
  storage   a few bytes written to STORAGE_DIR, read back and removed.

Each check's result names no path and no secret: "ok", or "fail: <the
error's short text>" (the CLI prints these). /health/deep answers only "ok"
or "fail" per check; the api logs the short text as a WARNING ("Deep health
check failed"), so an error's own words never leave the container (CodeQL
#55). PRAGMA quick_check, a signed-in round trip and a PDF render are the
deploy's deeper smoke (app/ops/smoke.py), not run on every probe.

Only the standard library is used here, so the probe stays light.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

DB_TIMEOUT_SECONDS = 2.0
# /health/deep answers from the last result for this long, so a burst of
# requests can't turn into a burst of database connections.
CACHE_SECONDS = 5.0
HTTP_TIMEOUT_SECONDS = 8.0
LOOPBACK = {"127.0.0.1", "::1"}


def _short(exc: BaseException) -> str:
    if isinstance(exc, OSError) and exc.strerror:
        text = exc.strerror  # never the file name
    else:
        text = str(exc) or type(exc).__name__
    return "fail: " + " ".join(text.split())[:120]


def sqlite_path(database_url: str) -> str | None:
    """The file of a sqlite:/// URL; None for anything else."""
    if database_url.startswith("sqlite:///") and not database_url.startswith("sqlite:///:memory:"):
        return database_url[len("sqlite:///"):].split("?", 1)[0]
    return None


def check_database(path: str | None, timeout: float = DB_TIMEOUT_SECONDS) -> str:
    if path is None:
        return "ok (not SQLite: not checked here)"
    p = Path(path)
    if not p.is_file():
        # Opened read-write, never created: a missing file is a failure.
        return "fail: no database file"
    try:
        con = sqlite3.connect(p.resolve().as_uri() + "?mode=rw", uri=True, timeout=timeout, isolation_level=None)
    except sqlite3.Error as exc:
        return _short(exc)
    try:
        con.execute("select count(*) from sqlite_master").fetchone()
        con.execute("begin immediate")
        con.execute("rollback")
        return "ok"
    except sqlite3.Error as exc:
        return _short(exc)
    finally:
        con.close()


def check_storage(directory: str | None) -> str:
    if not directory:
        return "fail: no storage folder set"
    d = Path(directory)
    if not d.is_dir():
        return "fail: no storage folder"
    probe = d / f".health-{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp"
    try:
        probe.write_bytes(b"ok")
        if probe.read_bytes() != b"ok":
            return "fail: what was written didn't read back"
        return "ok"
    except OSError as exc:
        return _short(exc)
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def run_checks(db_path: str | None, storage_dir: str | None) -> dict:
    checks = {"database": check_database(db_path), "storage": check_storage(storage_dir)}
    ok = all(v.startswith("ok") for v in checks.values())
    return {"status": "ok" if ok else "fail", "checks": checks}


_lock = threading.Lock()
_last: tuple[float, dict] | None = None


def deep_status(db_path: str | None, storage_dir: str | None, max_age: float = CACHE_SECONDS) -> dict:
    """run_checks, at most once per max_age seconds (one at a time: callers
    that arrive meanwhile wait for it and share its answer)."""
    global _last
    with _lock:
        now = time.monotonic()
        if _last is not None and now - _last[0] < max_age:
            return _last[1]
        result = run_checks(db_path, storage_dir)
        _last = (time.monotonic(), result)
        return result


def is_local(client_host: str | None, headers) -> bool:
    """A request made inside the container (the healthcheck), not one that
    came through nginx: nginx always sets X-Real-IP and X-Forwarded-For, and
    connects from its own address on the compose network."""
    return (client_host or "") in LOOPBACK and not headers.get("x-real-ip") and not headers.get("x-forwarded-for")


def _env_paths() -> tuple[str | None, str | None]:
    url = os.environ.get("DATABASE_URL")
    storage = os.environ.get("STORAGE_DIR")
    if url is None or storage is None:
        # Outside a container: the app's own defaults (heavier imports).
        from app.config import settings
        from app.reports.db import db_url

        url = url if url is not None else db_url
        storage = storage if storage is not None else settings.storage_dir
    return sqlite_path(url), storage


def ask(url: str, timeout: float = HTTP_TIMEOUT_SECONDS) -> tuple[int, dict | None]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        body = json.loads(raw.decode("utf-8") or "null")
    except ValueError:
        body = None
    return status, body if isinstance(body, dict) else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ops.health", description="Carlink health checks.")
    ap.add_argument("--http", metavar="URL", help="ask this /health/deep instead of checking here")
    args = ap.parse_args(argv)
    if args.http:
        try:
            status, body = ask(args.http)
        except (OSError, urllib.error.URLError) as exc:
            print(f"health: no answer from the api ({_short(exc)[6:]})")
            return 1
        print(f"health: HTTP {status} {json.dumps((body or {}).get('checks') or {})}")
        return 0 if status == 200 and (body or {}).get("status") == "ok" else 1
    result = run_checks(*_env_paths())
    print(f"health: {result['status']} {json.dumps(result['checks'])}")
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
