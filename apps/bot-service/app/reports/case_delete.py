"""What goes when a filed case is deleted: the one path DELETE /reports/{id}
(api/main.delete_report) and the retention clean-up (reports/retention.py)
both take, so a case's photos, PDFs, observations and the rest always go
together.

    delete_case_parts   its intake rows and folder, a public report's
                        submission row, every incidents/ month folder (photos,
                        thumbnails, previews, PDFs), its parts-catalogue
                        look-ups and suggestions, and its sign-off records
                        (forget_sign_off); the folders left to the caller
                        with remove_files=False

    forget_case_rows    every row of the case's kept outside the Report row
                        and its intake rows: its parts-catalogue look-ups,
                        its pending new components (step 3B) and its
                        sign-off records. EVERY way a case or a draft is
                        deleted calls it -- DELETE /reports (delete_case_parts),
                        the retention clean-up (the same), the idle-draft
                        sweep (intake/cleanup.py) and a public draft's
                        delete (intake/public._delete) -- so a table added
                        later is forgotten on all of them by adding it here
                        (review-3b H2; scripts/test_add_component.py checks
                        no other place calls the forget steps).

Never commits, and never deletes the Report row or the history: the caller
writes its history entry, deletes the row and commits.
"""
import logging

from app.intake import public
from app.intake.photos import remove_intake_dir
from app.parts import catalogue, components, learn, learned_links
from app.reports import accuracy, observations
from app.reports.models import IntakePhoto, IntakeSession
from app.storage.files import remove_incident_dirs

logger = logging.getLogger(__name__)


def forget_sign_off(db, report_id: str) -> None:
    """A case reopened or deleted is no longer a signed-off answer: its AI
    accuracy row, its lines in the parts history and its part observations
    go, in the caller's transaction. Never fails the reopen or the delete:
    should it not get done, history.past_lines still leaves out the lines
    of a case that isn't signed off, GET /admin/ai-accuracy its row, GET
    /admin/observations/summary its observations, and the cleanup sweep
    removes them (observations.sweep_old). Step 4B: when it had
    observations, the learned links' dirty mark is written in the same
    transaction (learned_links.mark_dirty_if_counted; switch off: nothing),
    so its counts go at the next rebuild even if nothing else follows."""
    try:
        learned_links.mark_dirty_if_counted(db, report_id)
    except Exception as exc:
        # The error's kind only -- no case id, no message (a database
        # error's message can carry values). The purge and the daily
        # rebuild still follow the observations (review-4b R6, CodeQL #71).
        logger.error("Learned links: could not mark a case leaving (%s)", type(exc).__name__)
    for what, forget in (("AI accuracy", accuracy.forget), ("parts history lines", learn.forget),
                         ("part observations", observations.forget)):
        try:
            forget(db, report_id)
        except Exception as exc:
            # The error's kind only, as above -- no case id, no message, no
            # traceback (a database error's text can carry values; CodeQL #70).
            logger.error("Could not drop the %s of a case leaving (%s)", what, type(exc).__name__)


def forget_case_rows(db, report_id: str) -> None:
    """Everything of a case kept in other tables, in the caller's
    transaction (see the module's docstring): its parts-catalogue look-ups
    and suggestions, its pending new components and their decisions
    (components.forget_case; B.5, PDPA) and its sign-off records."""
    catalogue.forget_case(db, report_id)
    components.forget_case(db, report_id)
    forget_sign_off(db, report_id)


def delete_intake_files(db, report_id: str, *, remove_files: bool = True) -> str | None:
    """Called by DELETE /reports/{id} for a draft, whose photos live under
    storage/intake/ rather than the incident folder that route removes.
    Also deletes a public report's submission row (the sender's details);
    returns its reference for the history entry, else None. (A taken public
    draft goes through public.delete_submission instead.) remove_files
    False: the caller removes the folder itself, after its commit."""
    db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).delete()
    session = db.get(IntakeSession, report_id)
    if session:
        db.delete(session)
    reference = public.delete_row(db, report_id)
    if remove_files:
        remove_intake_dir(report_id)
    return reference


def delete_case_parts(db, report_id: str, *, remove_files: bool = True) -> str | None:
    """Everything of a case but its Report row and its history, in the
    caller's transaction (the folders go at once, as DELETE /reports/{id}
    always did). Returns a public report's reference (TG-...) for the
    history entry, else None. remove_files False: the rows only -- the
    retention clean-up removes the folders after its commit, so SQLite's
    write lock isn't held while the disk works (retention.delete_case)."""
    # Unconditional (and a no-op for ordinary cases): a draft that was
    # turned into a case some other way would otherwise leak its folder.
    reference = delete_intake_files(db, report_id, remove_files=remove_files)
    # Every month folder the case has files in, not only the PDF's.
    if remove_files:
        remove_incident_dirs(report_id)
    # Its look-ups, pending new components and sign-off records.
    forget_case_rows(db, report_id)
    return reference
