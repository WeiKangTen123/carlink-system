#!/usr/bin/env python3
"""deploy.sh's data check against the app's REAL schema (fourth review R1).

    python infra/tests/test_data_check.py      (needs the app's requirements:
                                                 CI runs it in the backend job)

deploy.sh decides whether a failed release may be rolled back, and whether a
deploy of another release may start, by comparing two fingerprints of the
database (FINGERPRINT_PY / COMPARE_PY, taken from deploy.sh itself). Toy
one-line tables hid R1: SQLAlchemy writes every table over several lines with
"PRIMARY KEY (id)" at the end, and SQLite puts an added column before it. So
here the database is made by the app's own init_db (apps/bot-service,
app/reports/db.py) on a scratch SQLite file, put back to what an older
release left, and init_db run again, as a release's start does:

    a plain restart                         -> same
    one added _ADDED_COLUMNS entry          -> additive (rolls back)
    two, in two tables                      -> additive
    a new table (with its indexes)          -> additive
    a plain index (_ADDED_INDEXES)          -> additive
    a UNIQUE index on an existing table     -> changed (exit 5)
    a one-time _once step                   -> data    (exit 5)

and, for R2, that what "--items" names (the step, the UNIQUE index) is in the
app's code, word for word, which is how deploy.sh tells whether a release
knows it. No network, no key, no .env: the scratch folder is the working
directory and the settings come from the environment.
"""
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "apps" / "bot-service"
FAILURES: list[str] = []
PASSED = [0]


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail[-1500:]}" if detail else ""))
    return bool(cond)


TEXT = (REPO / "infra" / "deploy.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
FINGERPRINT_PY = re.search(r"read -r -d '' FINGERPRINT_PY <<'PY' \|\| true\n(.*?)\nPY\n", TEXT, re.S).group(1)
COMPARE_PY = re.search(r"read -r -d '' COMPARE_PY <<'PY' \|\| true\n(.*?)\nPY\n", TEXT, re.S).group(1)

INIT_DB = ("import logging, sys; logging.disable(logging.CRITICAL); sys.path.insert(0, sys.argv[1]);"
           "from app.reports.db import init_db; init_db()")


def run_init_db(tmp: Path) -> None:
    """One release start: the app's init_db on tmp/carlink.db, in a process
    of its own (a fresh engine, as each container has)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CARLINK_", "GEMINI", "TELEGRAM"))}
    env.update({
        "DATABASE_URL": f"sqlite:///{(tmp / 'carlink.db').as_posix()}",
        "STORAGE_DIR": str(tmp / "storage"),
        "SECRETS_DIR": str(tmp / "secrets"),
        "RUN_BACKGROUND_CLEANUP": "false",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    r = subprocess.run([sys.executable, "-c", INIT_DB, str(APP)], cwd=tmp, env=env, capture_output=True, text=True,
                       timeout=300)
    if r.returncode != 0:
        raise RuntimeError(f"init_db failed: {r.stderr[-2000:]}")


def fingerprint(tmp: Path, name: str) -> Path:
    out = tmp / name
    r = subprocess.run([sys.executable, "-c", FINGERPRINT_PY, str(tmp / "carlink.db")], capture_output=True, text=True)
    out.write_text(r.stdout, encoding="utf-8")
    return out


def compare(before: Path, after: Path) -> tuple[str, list[str]]:
    r = subprocess.run([sys.executable, "-c", COMPARE_PY, str(before), str(after), "--items"],
                       capture_output=True, text=True)
    lines = r.stdout.strip().splitlines() or ["(nothing)"]
    return lines[0], lines[1:]


def in_app_code(word: str) -> bool:
    pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])")
    return any(pattern.search(p.read_text(encoding="utf-8", errors="replace"))
               for p in (APP / "app").rglob("*.py"))


def main() -> int:
    print("\nthe data check on the app's real schema (init_db), fourth review R1 / R2")
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:
        print("FAIL: the app's requirements aren't installed (SQLAlchemy): pip install -r apps/bot-service/requirements.txt")
        return 1
    check(sqlite3.sqlite_version_info >= (3, 35), f"SQLite {sqlite3.sqlite_version} can DROP COLUMN (an older release's table)")
    cases = [
        ("same", [], "a plain restart (every IF NOT EXISTS index asserted again, the data fixes run again)"),
        ("additive", ["alter table ai_runs drop column knowledge"],
         "a release that adds one _ADDED_COLUMNS column (ai_runs.knowledge, before the table's PRIMARY KEY clause)"),
        ("additive", ["alter table ai_runs drop column knowledge", "alter table intake_photos drop column part"],
         "... two, in two tables"),
        ("additive", ["drop table ai_accuracy"], "a release that adds a table, with its index"),
        ("additive", ["drop index ix_reports_owner_id"], "a release that adds a plain index (_ADDED_INDEXES)"),
        ("changed", ["drop index ux_user_prices_key"], "a release that adds a UNIQUE index on a table that was there"),
        ("data", ["delete from app_settings where key = 'upgrade:staff_ticks_v1'"],
         "a release with a one-time _once step"),
    ]
    first = Path(tempfile.mkdtemp(prefix="datacheck-"))
    try:
        run_init_db(first)  # today's schema, all steps done
        for want, older, label in cases:
            tmp = Path(tempfile.mkdtemp(prefix="datacheck-"))
            try:
                shutil.copy(first / "carlink.db", tmp / "carlink.db")
                con = sqlite3.connect(tmp / "carlink.db")
                for statement in older:  # what an older release left
                    con.execute(statement)
                con.commit()
                con.close()
                before = fingerprint(tmp, "before.json")
                run_init_db(tmp)  # the release's start
                verdict, items = compare(before, fingerprint(tmp, "after.json"))
                check(verdict.split(" ", 1)[0].rstrip(":") == want, f"{label}: {want}", verdict + "\n" + "\n".join(items))
                if label.startswith("a release that adds one"):
                    check("column ai_runs.knowledge" in verdict, "... named: column ai_runs.knowledge", verdict)
                if want == "changed":
                    check(items == ["name ux_user_prices_key"] and in_app_code("ux_user_prices_key"),
                          "... --items names the index, which the app's code has (a release knows it: R2)", repr(items))
                if want == "data":
                    check(items == ["mark staff_ticks_v1"] and in_app_code("staff_ticks_v1"),
                          "... --items names the step, which the app's code has (a release knows it: R2)", repr(items))
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:  # a crash is a failure, not a pass
        import traceback
        traceback.print_exc()
        FAILURES.append(f"crashed: {type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(first, ignore_errors=True)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
