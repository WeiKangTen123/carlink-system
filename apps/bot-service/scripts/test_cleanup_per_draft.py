"""One draft the clean-up sweep can't remove must not stop it (system check
R-L2; app/intake/cleanup.sweep).

    python scripts/test_cleanup_per_draft.py

Three made-up staff drafts, each idle past DRAFT_MAX_IDLE, and the middle
one breaks while it is being removed (its delete raises, with a made-up
plate in the error, as a database error quotes the values it was given).
Checked: the sweep finishes; the drafts before and after the broken one are
gone (rows, photos, folder) and named in the result; the broken one is
whole (its delete rolled back) and is tried again on the next pass; the
sweeps after the drafts still ran (an old temp file went); the log names
the draft's id and the kind of error only, never the error's text.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, no AI, no network; made-up data only.
"""
import logging
import os
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = Path(tempfile.mkdtemp(prefix="cleanup-per-draft-"))
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["RETENTION_CLEANUP"] = "off"

from app.config import settings  # noqa: E402
from app.intake import cleanup  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import IntakePhoto, IntakeSession, Report  # noqa: E402
from app.storage.files import tmp_dir  # noqa: E402

PASSED = [0]
FAILURES: list[str] = []
# Named so that in either order SQLite may list them (by id or as added),
# the broken one is visited between the other two.
GOOD_FIRST, BROKEN, GOOD_LAST = "sweeptest-a", "sweeptest-b", "sweeptest-c"
MADE_UP_PLATE = "WXY 1234 Z"


def check(cond, label: str, why="") -> None:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))


def idle_draft(report_id: str, idle_days: int = 9) -> None:
    """A staff draft with one photo row and a folder, last touched idle_days ago."""
    then = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=idle_days)
    folder = Path(settings.storage_dir) / "intake" / report_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "p1.jpg").write_bytes(b"made-up bytes")
    db = SessionLocal()
    try:
        db.add(Report(id=report_id, status="intake", channel="dashboard", reporter_chat_id="dashboard",
                      data={"description": "Made-up idle draft."}, created_at=then))
        db.add(IntakeSession(report_id=report_id, stage="ready", updated_at=then))
        db.add(IntakePhoto(report_id=report_id, path=str(folder / "p1.jpg"), sha256=report_id, created_at=then))
        db.commit()
    finally:
        db.close()


def rows_of(report_id: str) -> tuple[bool, bool, int]:
    db = SessionLocal()
    try:
        return (db.get(Report, report_id) is not None, db.get(IntakeSession, report_id) is not None,
                db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count())
    finally:
        db.close()


class Grab(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage() + (self.format(record) if record.exc_info else ""))


def main() -> int:
    init_db()
    for rid in (GOOD_FIRST, BROKEN, GOOD_LAST):
        idle_draft(rid)
    old_tmp = tmp_dir() / "left-over.jpg"
    old_tmp.write_bytes(b"made-up bytes")
    two_days_ago = time.time() - 2 * 86400
    os.utime(old_tmp, (two_days_ago, two_days_ago))

    visited: list[str] = []
    real_forget = cleanup.forget_case_rows

    def forget_or_break(db, report_id):
        visited.append(report_id)
        if report_id == BROKEN:
            raise RuntimeError(f"UNIQUE constraint failed: plate {MADE_UP_PLATE}")
        return real_forget(db, report_id)

    grab = Grab()
    log = logging.getLogger("app.intake.cleanup")
    log.addHandler(grab)
    cleanup.forget_case_rows = forget_or_break
    print("  one pass with a broken draft between two good ones")
    try:
        try:
            result = cleanup.sweep()
        except Exception as exc:
            result = None
            check(False, "the sweep finishes", f"it stopped: {type(exc).__name__}: {exc}")
        if result is not None:
            check(True, "the sweep finishes")
            check(visited.index(GOOD_FIRST) < visited.index(BROKEN) < visited.index(GOOD_LAST)
                  if len(visited) == 3 else False, "(the broken draft was visited between the two good ones)", visited)
            check(GOOD_FIRST in result["drafts"] and GOOD_LAST in result["drafts"] and BROKEN not in result["drafts"],
                  "the good drafts before and after it are removed, and named in the result", result["drafts"])
            check(result["tmp_files"] >= 1 and not old_tmp.exists(), "the sweeps after the drafts still ran: "
                  "the day-old temp file went", result["tmp_files"])
        for rid in (GOOD_FIRST, GOOD_LAST):
            check(rows_of(rid) == (False, False, 0) and not (Path(settings.storage_dir) / "intake" / rid).exists(),
                  f"{rid}: its rows, photo rows and folder are gone", rows_of(rid))
        check(rows_of(BROKEN) == (True, True, 1) and (Path(settings.storage_dir) / "intake" / BROKEN).exists(),
              "the broken draft is whole: its half-done delete rolled back, its folder kept", rows_of(BROKEN))
        said = [line for line in grab.lines if BROKEN in line]
        check(len(said) == 1 and "RuntimeError" in said[0], "the log names the draft's id and the kind of error",
              grab.lines)
        check(not any(MADE_UP_PLATE in line or "UNIQUE" in line for line in grab.lines),
              "...and never the error's text (a database error quotes the values it was given)", grab.lines)
    finally:
        cleanup.forget_case_rows = real_forget
        log.removeHandler(grab)

    print("  the next pass, once the fault has gone")
    result = cleanup.sweep()
    check(result["drafts"] == [BROKEN] and rows_of(BROKEN) == (False, False, 0),
          "the draft left behind is removed then", (result["drafts"], rows_of(BROKEN)))
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        FAILURES.append("unexpected error")
    print(f"\ntest_cleanup_per_draft: {PASSED[0]} passed, {len(FAILURES)} failed")
    sys.exit(1 if FAILURES else 0)
