"""Housekeeping for storage that nothing else ever frees.

- Intake drafts nobody has touched for DRAFT_MAX_IDLE: each can hold up to
  api/intake.MAX_DRAFT_BYTES of photos, and every folder dropped on New
  Intake creates one, so abandoned drafts would otherwise fill the disk of
  a VM shared with other apps. Public reports nobody has taken are not
  idle drafts: they go at their expires_at instead (30 days after they
  were sent, intake/public.sweep_untaken); once taken, the idle rule holds.
- storage/tmp files older than TMP_MAX_AGE: /reports/{id}/upload-photos
  leaves its uploads there until the report is saved, which it may never be.
- Expired and idle sign-in sessions (app/auth/core.py).
- Telegram link codes a day after they expired (app/auth/chat_links.py).
- Public reports' leftovers: submission rows whose report is gone, spam
  blocks that have run out, and intake/ folders with no draft behind them
  (a finalize or save stopped half-way) once ORPHAN_FOLDER_AGE old.
- A Telegram Confirm & save a restart cut off after its photos were copied
  into the case's incidents/ folder and before its case row (QA-G2-6):
  those folders, marked while the save ran, once UNFINISHED_SAVE_AGE old.
- STORAGE_DIR/ai_derived/ files (the reading's close-ups; the zone calls'
  grid copies of before their retirement, Dec 2026) unchanged for
  DRAFT_MAX_IDLE (contract 9).
- Part observations (step 2B) signed off over 7 years ago, and any left
  behind by a case gone or no longer signed off (reports/observations.py
  sweep_old; the owner's retention rule, 24 Nov 2026).
- Personal-data retention (reports/retention.py; the owner's periods, 29
  Nov 2026), only while RETENTION_CLEANUP is dry_run or on, at most once a
  day, in its own try: signed-off cases after 7 years, a public reporter's
  details a year after the case closed, disabled accounts after a year, old
  history entries.
- The learned links (step 4B, parts/learned_links.py; shadow: nothing reads
  them but an admin preview) while LEARNED_LINKS_REBUILD is on (default
  off): a purge of names no observation holds, then a rebuild from the part
  observations once a day or at once after a change marked dirty, in its
  own try; off, a table built before is emptied.
- The learned-link auto-pause (step 4C, parts/link_switches.py) while
  LEARNED_LINKS_AUTO_PAUSE is on (default off): once per learned-links
  build, the weak links switched off; in its own try, last.

Runs in the api process (started from main.py's lifespan), every
SWEEP_EVERY. The telegram-bot process doesn't run it.
"""
import logging
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, update

from app.auth.chat_links import sweep_codes
from app.auth.core import audit, sweep_sessions
from app.auth.links import sweep_links
from app.auth.permissions import in_inbox, is_public
from app.config import settings
from app.intake import pipeline, public
from app.intake.photos import remove_intake_dir
from app.parts import learned_links, link_switches
from app.reports import observations, retention
from app.reports.case_delete import forget_case_rows
from app.reports.db import SessionLocal
from app.reports.models import IntakePhoto, IntakeSession, Report
from app.storage.files import SAVING_MARKER, incident_folders, linked, tmp_dir, unmark_saving

logger = logging.getLogger(__name__)

DRAFT_MAX_IDLE = timedelta(days=7)
TMP_MAX_AGE = timedelta(hours=24)
SWEEP_EVERY = timedelta(hours=6)
# An intake/ folder with no draft is left this long: public.save_submission
# writes the files before the rows that go with them.
ORPHAN_FOLDER_AGE = timedelta(hours=24)
# A Telegram Confirm & save's files with no case row are left this long
# after their marker (storage/files.SAVING_MARKER) last showed life: a save
# takes minutes (photos, up to a 2-minute wait for a render slot, then the
# render), and touches its marker once the photos are in and again right
# before its row. 12 hours is the margin for a render with no time limit
# (renderer: when Chromium's processes can't be listed) -- and a save that
# outlives it anyway finds its files gone and says it wasn't saved, never
# files a case without them (files.save_intact; review M1 of PR #151).
UNFINISHED_SAVE_AGE = timedelta(hours=12)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def last_photo_at(db, report_ids) -> dict[str, datetime]:
    """{draft id: when its newest photo was uploaded}, in one query; drafts
    with no photo are left out."""
    ids = [i for i in report_ids if i]
    if not ids:
        return {}
    rows = (
        db.query(IntakePhoto.report_id, func.max(IntakePhoto.created_at))
        .filter(IntakePhoto.report_id.in_(ids))
        .group_by(IntakePhoto.report_id)
        .all()
    )
    return {report_id: newest for report_id, newest in rows}


def draft_deletes_at(
    session: IntakeSession, report: Report | None, last_photo: datetime | None, now: datetime | None = None
) -> datetime | None:
    """When sweep() deletes this draft if nobody works on it: its last
    activity + DRAFT_MAX_IDLE. None when the idle rule doesn't apply to it
    at all. The one rule for the sweep and GET /reports' draft_deletes_at
    (the Overview's "deleted in 2 days unless worked on"). last_photo: its
    newest IntakePhoto.created_at (last_photo_at)."""
    now = now or datetime.now(timezone.utc)
    # Untaken public reports keep the date promised at consent
    # (public.sweep_untaken), not this one (review H3).
    if report is not None and in_inbox(report):
        return None
    # A filing a restart cut off (pipeline.filing_interrupted) is a failed
    # draft like any other: skipped for good it was a leak. Likewise an AI
    # run a restart cut off: the stage still says "sorting"/"reading" but
    # no thread here runs it (the wizard already shows it as failed,
    # pipeline.is_running); left out it was skipped forever, the same leak.
    # A run in the Telegram bot's process that keeps beating is alive too
    # (contract 10, pipeline.is_live).
    busy = (session.stage in pipeline.RUNNING_STAGES and pipeline.is_live(session, now)) or (
        session.stage == "finalizing" and not pipeline.filing_interrupted(session, now)
    )
    if busy:
        return None
    # Last activity is the latest of: draft created, session row changed
    # (autosave, AI run, a public report taken), newest photo uploaded. The
    # session row alone isn't enough -- uploads don't touch it.
    candidates = [_as_utc(session.updated_at), _as_utc(last_photo)]
    if report is not None:
        candidates.append(_as_utc(report.created_at))
    return max(c for c in candidates if c is not None) + DRAFT_MAX_IDLE


def _sweep_intake_folders(now: datetime) -> int:
    """intake/{id}/ folders with no IntakeSession, last changed over
    ORPHAN_FOLDER_AGE ago. Returns how many were removed."""
    root = Path(settings.storage_dir) / "intake"
    if not root.is_dir():
        return 0
    cutoff = (now - ORPHAN_FOLDER_AGE).timestamp()
    db = SessionLocal()
    try:
        live = {rid for (rid,) in db.query(IntakeSession.report_id).all()}
        removed = 0
        for folder in root.iterdir():
            try:
                if folder.is_symlink() or not folder.is_dir() or folder.name in live or folder.stat().st_mtime >= cutoff:
                    continue
                # Asked again: a draft may have been made since the list.
                if db.get(IntakeSession, folder.name) is not None:
                    continue
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
            except OSError:
                continue
        return removed
    finally:
        db.close()


def sweep_unfinished_saves(now: datetime | None = None) -> int:
    """incidents/{year}/{month}/{id}/ folders holding SAVING_MARKER -- the
    files a Telegram Confirm & save wrote before its case row -- whose row
    never came: a restart cut the save off (QA-G2-6). Those folders (every
    month's of that id) are removed, the photos with them: there is no case
    to keep them for, and retention starts from case rows, so nothing else
    ever would. Never a folder without the marker, never one whose id has a
    case row (whatever its status; a marker left there just goes), and
    never an id with a marker touched in the last UNFINISHED_SAVE_AGE in
    any month's folder: a save may still be under way (a Confirm again
    after a failed save, in a new month, marks the new month's folder) --
    looked at again right before each id's delete. Each marked folder's
    marker goes last (_remove_cut_off_save). Returns how many cases'
    folders were removed in full."""
    now = now or datetime.now(timezone.utc)
    root = Path(settings.storage_dir) / "incidents"
    if not root.is_dir():
        return 0
    cutoff = (now - UNFINISHED_SAVE_AGE).timestamp()
    found: set[str] = set()
    young: set[str] = set()
    try:
        markers = list(root.glob(f"*/*/*/{SAVING_MARKER}"))
    except OSError:
        return 0
    for marker in markers:
        try:
            # Nothing through a link: the marker, its case, month or year folder (review R2-L1).
            if marker.is_symlink() or any(linked(folder) for folder in marker.parents[:3]):
                continue
            (young if marker.stat().st_mtime >= cutoff else found).add(marker.parent.name)
        except OSError:
            young.add(marker.parent.name)  # can't tell its age: left alone
    found -= young
    if not found:
        return 0
    db = SessionLocal()
    try:
        saved = {rid for (rid,) in db.query(Report.id).filter(Report.id.in_(sorted(found)))}
        removed = 0
        for report_id in sorted(found):
            # Asked again, one by one, right before: never a saved case's.
            if report_id in saved or db.get(Report, report_id) is not None:
                unmark_saving(report_id)
                continue
            # A Confirm again may have marked it since the look above.
            if not _all_markers_older(report_id, cutoff):
                continue
            if _remove_cut_off_save(report_id):
                removed += 1
        return removed
    finally:
        db.close()


def _all_markers_older(report_id: str, cutoff: float) -> bool:
    """Whether the id has a saving marker, and every one of its markers is
    older than cutoff (a timestamp). False when it can't tell."""
    try:
        times = [(f / SAVING_MARKER).stat().st_mtime for f in incident_folders(report_id)
                 if (f / SAVING_MARKER).is_file()]
    except OSError:
        return False
    return bool(times) and max(times) < cutoff


def _remove_cut_off_save(report_id: str) -> bool:
    """Every folder of a cut-off save: those without its marker first (a
    later month's, the PDF's), then the marked ones, each one's marker last
    (review L6 of PR #151) -- a delete that fails part-way, or an api
    stopped in the middle, leaves the marker, and the next sweep tries
    again. Never through a link: a case folder that is one is never listed
    (files.incident_folders) and is checked again here, and a link inside
    is deleted as a link (review R2-L1 of PR #151). True when every folder
    is gone."""
    folders = sorted(incident_folders(report_id), key=lambda f: (f / SAVING_MARKER).is_file())
    for folder in folders:
        if linked(folder):
            continue
        marker = folder / SAVING_MARKER
        marked = marker.is_file()
        try:
            for entry in folder.iterdir():
                if marked and entry.name == SAVING_MARKER:
                    continue
                if entry.is_dir() and not linked(entry):
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            marker.unlink(missing_ok=True)
            folder.rmdir()
        except OSError as exc:
            # Its kind only; the marker stays (if it was there), so the next pass tries again.
            logger.warning("Cleanup: a cut-off save's folder wasn't removed in full (%s)", type(exc).__name__)
            return False
    return True


def _sweep_ai_derived(now: datetime) -> int:
    """Files under STORAGE_DIR/ai_derived/ -- the reading's close-ups
    (intake/crops.py), and any grid copy left from the zone calls' grid marks
    (retired, Dec 2026) -- last changed
    over DRAFT_MAX_IDLE ago. Named by their photo's content, they outlive
    the draft and nothing else removes them; one a reading needs again is
    made again from its photo. Returns how many were removed."""
    root = Path(settings.storage_dir) / "ai_derived"
    if not root.is_dir():
        return 0
    cutoff = (now - DRAFT_MAX_IDLE).timestamp()
    removed = 0
    for path in root.rglob("*"):
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_mtime >= cutoff:
                continue
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def _idle_draft(db, report_id: str, now: datetime):
    """(session, report) of a draft idle past its time (draft_deletes_at),
    as the database holds them now; None when it isn't, or is gone."""
    session = db.get(IntakeSession, report_id)
    if session is None:
        return None
    report = db.get(Report, report_id)
    # Not for untaken public reports (public.sweep_untaken, below)
    # nor while a run or filing is under way: draft_deletes_at.
    due = draft_deletes_at(session, report, last_photo_at(db, [report_id]).get(report_id), now)
    if due is None or now < due:
        return None
    return session, report


def _sweep_draft(db, report_id: str, now: datetime) -> bool:
    """One draft: deleted if it has been idle past its time. True when it was."""
    # Fresh each time, not one list of rows: a public delete that is
    # refused rolls back, which would expire them all.
    if _idle_draft(db, report_id, now) is None:
        return False
    # Looked at again under the write lock, before anything is deleted. The
    # look above is a few separate reads, and a write can commit between
    # them: a staff take of a public report past its 30 days (owner and the
    # session's clock set in one commit) landing after the session was read
    # and before the report was made it look like a taken draft idle since
    # it was sent -- deleted the instant it was taken (seen in CI on PR
    # #160). An autosave or a photo landing there did the same to a staff
    # draft. A no-op write takes the lock (SQLite: the database's; else the
    # session row's): from here nothing else commits until this does, and
    # what is read now is what is deleted -- else nothing is. (updated_at
    # named, so its onupdate doesn't restart the very clock read below.)
    db.execute(
        update(IntakeSession)
        .where(IntakeSession.report_id == report_id)
        .values(stage=IntakeSession.stage, updated_at=IntakeSession.updated_at)
        .execution_options(synchronize_session=False)
    )
    db.expire_all()
    idle = _idle_draft(db, report_id, now)
    if idle is None:
        db.rollback()
        return False
    session, report = idle
    if report is not None and is_public(report):
        # A taken public draft: deleted with its submission row, and
        # only while it is still that owner's (a release meanwhile
        # puts it back on the 30-day clock).
        if public.delete_submission(
            db, report_id, seen_owner=report.owner_id, actor=None, action="expired",
            detail=f"Not worked on for {DRAFT_MAX_IDLE.days} days", now=now,
        ):
            db.commit()
            remove_intake_dir(report_id)
            return True
        return False
    db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).delete()
    if report is not None and report.status == "intake":
        db.delete(report)
        # The history keeps that it went, and why, as it does for a
        # public draft (public.delete_submission): before this a
        # staff draft vanished after a week with no trace.
        audit(db, None, "expired", report_id, detail=f"Not worked on for {DRAFT_MAX_IDLE.days} days")
        # Its parts-catalogue look-up (queued after the AI reading),
        # pending new components and the rest, as every delete does.
        forget_case_rows(db, report_id)
    db.delete(session)
    db.commit()
    remove_intake_dir(report_id)
    return True


def sweep(now: datetime | None = None) -> dict:
    """One pass. Returns what it removed, for logging and tests."""
    now = now or datetime.now(timezone.utc)
    removed_drafts: list[str] = []
    db = SessionLocal()
    try:
        for (report_id,) in db.query(IntakeSession.report_id).all():
            # Each draft in its own try (system check R-L2): before, one draft
            # that couldn't be swept -- a damaged row, a database error --
            # stopped the whole pass, so every idle draft after it and every
            # sweep below it waited, pass after pass. Now that one is rolled
            # back, logged and tried again next pass; the rest go on.
            try:
                if _sweep_draft(db, report_id, now):
                    removed_drafts.append(report_id)
            except Exception as exc:
                db.rollback()
                # The kind of error and the draft's id only: a database error
                # quotes the values it was given, which can be personal data.
                logger.error("Cleanup: couldn't sweep intake draft %s (%s); left for the next pass",
                             report_id, type(exc).__name__)
    finally:
        db.close()
    removed_derived = _sweep_ai_derived(now)

    # Public reports nobody took within 30 days, and their leftovers.
    db = SessionLocal()
    try:
        expired_public = public.sweep_untaken(db, now)
        orphan_public = public.sweep_orphans(db)
        expired_blocks = public.sweep_blocks(db, now)
        db.commit()
    finally:
        db.close()
    orphan_folders = _sweep_intake_folders(now)
    unfinished_saves = 0
    try:
        unfinished_saves = sweep_unfinished_saves(now)
    except Exception as exc:
        # Its kind only; the next pass tries again.
        logger.error("Cleanup: couldn't sweep the unfinished Telegram saves (%s)", type(exc).__name__)
    if unfinished_saves:
        logger.info("Cleanup removed the files of %d Telegram save(s) a restart cut off (no case row)",
                    unfinished_saves)

    removed_tmp = 0
    cutoff = (now - TMP_MAX_AGE).timestamp()
    for path in tmp_dir().iterdir():
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed_tmp += 1
        except OSError:
            continue

    # Sign-in sessions that have expired or gone idle (app/auth/core.py).
    db = SessionLocal()
    try:
        removed_sessions = sweep_sessions(db, now)
        # Old invite/reset links (PDPA retention).
        removed_links = sweep_links(db, now)
        # Telegram link codes (only their hashes), a day after expiry.
        removed_codes = sweep_codes(db, now)
        db.commit()
    finally:
        db.close()

    # Part observations past the retention limit, or whose case is gone or
    # no longer signed off (counts only in the log). Its own session: a
    # failure here never undoes the sweeps above.
    db = SessionLocal()
    removed_observations = 0
    try:
        removed_observations = observations.sweep_old(db, now)
        if removed_observations:
            # Step 4B: the learned links follow at this sweep (switch off:
            # nothing written).
            learned_links.mark_dirty(db)
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Cleanup: couldn't sweep the part observations")
    finally:
        db.close()
    if removed_observations:
        logger.info("Cleanup removed %d part observation(s) (over %d years old, or their case no longer signed off)",
                    removed_observations, observations.RETAIN_YEARS)

    if removed_drafts or removed_tmp or removed_sessions or removed_links or removed_codes or removed_derived:
        logger.info(
            "Cleanup removed %d idle intake draft(s) %s, %d tmp file(s), %d AI-derived file(s), "
            "%d expired session(s), %d old account link(s) and %d old Telegram code(s)",
            len(removed_drafts), removed_drafts, removed_tmp, removed_derived, removed_sessions, removed_links,
            removed_codes,
        )
    if expired_public or orphan_public or expired_blocks or orphan_folders:
        # Ids and counts only: never who sent them.
        logger.info(
            "Cleanup removed %d untaken public report(s) after %d days %s, %d orphan public row(s), "
            "%d expired spam block(s) and %d orphan intake folder(s)",
            len(expired_public), public.UNTAKEN_MAX_AGE.days, expired_public, orphan_public, expired_blocks, orphan_folders,
        )

    # Personal-data retention: nothing at all while RETENTION_CLEANUP is off
    # (the default). Else at most once a day (retention.RUN_EVERY), and its
    # own try: a failure there never undoes nor stops the sweeps above. It
    # logs its own counts.
    retention_report = None
    if settings.retention_cleanup != "off":
        try:
            retention_report = retention.run(now)
        except Exception as exc:
            # Its kind and where only (retention.log_failure): never the
            # values a database error would quote.
            retention.log_failure("the clean-up", exc)

    result = {
        "drafts": removed_drafts,
        "tmp_files": removed_tmp,
        "sessions": removed_sessions,
        "links": removed_links,
        "telegram_codes": removed_codes,
        # P6: untaken public reports past expires_at (ids), submission rows
        # with no report, spam blocks run out, intake/ folders with no draft.
        "public_expired": expired_public,
        "public_orphans": orphan_public,
        "public_blocks": expired_blocks,
        "intake_folders": orphan_folders,
        # Contract 9: grid copies and close-ups past DRAFT_MAX_IDLE.
        "ai_derived": removed_derived,
        # Step 2B: part observations past 7 years or without a signed-off case.
        "part_observations": removed_observations,
    }
    if settings.retention_cleanup != "off":
        # The run's counts, or None: not due yet, or it failed.
        result["retention"] = retention_report

    # Step 4B: the learned links (shadow; parts/learned_links.py) while
    # LEARNED_LINKS_REBUILD is on (default off): a purge of names no
    # observation holds any more, then a rebuild when due -- once a day, or
    # at once after a change marked dirty (a case deleted or reopened, the
    # retention clean-up's deletes, observations swept above, a text removed
    # for privacy), however long ago. This is also the start-up pass. Off, a
    # table built before is emptied. Its own try, after everything above: a
    # failure never undoes nor stops the sweeps. It logs its own counts.
    try:
        # Whatever the switch (review-4b R1): the imported reports' CL
        # numbers on the lasting practice list (numbers only, only added to).
        learned_links.record_practice_refs()
    except Exception as exc:
        logger.error("Cleanup: couldn't record the learned links' practice list (%s)", type(exc).__name__)
    learned = None
    try:
        learned = learned_links.run_due(now)
    except Exception as exc:
        learned_links.log_failure(exc)
    if settings.learned_links_rebuild == "on":
        # The build's facts (counts only), or None: not due yet, or it failed.
        result["learned_links"] = learned

    # Step 4C: the auto-pause (parts/link_switches.py) while
    # LEARNED_LINKS_AUTO_PAUSE is on (default off) -- after the rebuild
    # above, once per learned-links build: the weak learned links switched
    # off, recorded as an admin's off is. Off: nothing at all. Its own try,
    # last: a failure never undoes nor stops the sweeps; it logs counts only.
    paused = None
    try:
        paused = link_switches.run_due(now)
    except Exception as exc:
        link_switches.log_failure(exc)
    if settings.learned_links_auto_pause == "on":
        # The run's counts, or None: no build yet, already run on it, or it failed.
        result["auto_pause"] = paused
    return result


def _loop() -> None:
    while True:
        try:
            sweep()
        except Exception:
            logger.exception("Cleanup sweep failed")
        time.sleep(SWEEP_EVERY.total_seconds())


def start_background_cleanup() -> None:
    threading.Thread(target=_loop, name="intake-cleanup", daemon=True).start()
