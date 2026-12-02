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

Never commits, and never deletes the Report row or the history: the caller
writes its history entry, deletes the row and commits.
"""
import logging

from app.intake import public
from app.intake.photos import remove_intake_dir
from app.parts import catalogue, components, learn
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
    removes them (observations.sweep_old)."""
    for what, forget in (("AI accuracy", accuracy.forget), ("parts history lines", learn.forget),
                         ("part observations", observations.forget)):
        try:
            forget(db, report_id)
        except Exception:
            logger.exception("Could not drop the %s of case %s", what, report_id)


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
    # Its parts-catalogue look-ups and suggestions go with it.
    catalogue.forget_case(db, report_id)
    # Its pending new components (step 3B, L-library B.5: PDPA), unless
    # another case uses one (components.forget_case).
    components.forget_case(db, report_id)
    forget_sign_off(db, report_id)
    return reference
