"""Dashboard case intake (the New Intake wizard).

Replaced the single-request /reports/analyze-photos flow (removed Dec 2026),
which couldn't take a real case: the four sample cases are 41-78 photos and
88-194MB each, against a 25MB request limit and one 45s Gemini call.

    POST   /intake                          create a draft (a Report with status "intake")
    GET    /intake/{id}                     draft, photos and processing progress
    POST   /intake/{id}/photos              upload ONE photo (the browser sends several in parallel)
    PATCH  /intake/{id}/photos/{photo_id}   surveyor regroups / excludes a photo
    DELETE /intake/{id}/photos/{photo_id}
    PUT    /intake/{id}/data                autosave the form
    PUT    /intake/{id}/checked             confirm fields, or mark them N/A (field review)
    POST   /intake/{id}/process             start AI sorting + reading in the background
    POST   /intake/{id}/suggestions         add / dismiss / undo one AI suggestion (contract 9)
    POST   /intake/{id}/finalize            turn the draft into a case

The edit form and the WhatsApp bot keep using draft_report directly; so does
the Telegram bot unless settings.telegram_full_detection is on (contract 10):
then a staff report becomes one of these drafts and this pipeline reads it in
the bot's process (intake/telegram_bridge.py), its run kept alive across the
two processes by a heartbeat (pipeline.is_live).
"""
import copy
import hashlib
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, update
from sqlalchemy.exc import IntegrityError

from app.ai import keys as ai_keys
from app.ai import runs as run_log
from app.ai.keys import AiActor
from app.api import limits
from app.auth.core import CurrentUser, audit
from app.auth.deps import ApiError, current_user, editable_case, not_allowed, visible_case
from app.auth.permissions import PUBLIC_CHANNEL, in_inbox, is_staff
from app.config import settings
from app.intake import pipeline, public
from app.intake.photos import (
    copy_into_case,
    intake_dir,
    is_readable_image,
    ordered_photos,
    photo_label,
    remove_intake_dir,
    serialize_photo,
)
from app.parts import catalogue
from app.parts import components as learned_components
from app.parts import fittings
from app.reports import owners, suggestions
# Moved to reports/case_delete.py (the retention clean-up deletes cases the
# same way); still importable from here.
from app.reports.case_delete import delete_intake_files  # noqa: F401
from app.reports.db import SessionLocal
from app.reports.filing import PHOTO_INDEX_KEYS, ai_read_for, file_case_data, relabel_ai_draft
from app.reports import review, user_fields
from app.reports.models import IntakePhoto, IntakeSession, Report, User, gen_id, iso_utc
from app.reports.schema import SecurityIncidentDraft, SignOffInfo
from app.reports.taxonomy import body_type_for
from app.rendering.renderer import RenderBusy, render_pdf
from app.storage.files import (
    NOT_A_PHOTO,
    PHOTO_RESIZED,
    PHOTO_TOO_LARGE,
    PhotoNotStored,
    compress_original,
    generate_preview,
    generate_thumbnail,
    photo_bomb,
    photo_taken_at,
    report_pdf_path,
    shrink_oversized,
)
from app.storage.photo_metadata import REQUEST_WAIT_SECONDS, strip_metadata

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/intake", tags=["intake"])

ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
MAX_PHOTO_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB, same as /reports/{id}/upload-photos
MAX_PHOTOS_PER_CASE = 150
# Real cases are 90-200MB; this leaves room for a big one while stopping a
# single draft from taking 150 x 25MB = 3.75GB of a shared VM's disk.
MAX_DRAFT_BYTES = 1536 * 1024 * 1024
# Open drafts across everyone but admins and ticked staff (limits.
# counts_toward_shared_drafts); each person also has their own cap
# (limits.MAX_OPEN_DRAFTS_PER_PERSON).
MAX_OPEN_DRAFTS = 30
_CHUNK = 1024 * 1024


def _load_draft(db, report_id: str, *, mutating: bool = False, block_while_running: bool = False) -> tuple[Report, IntakeSession]:
    """mutating: refuse while finalize is turning the draft into a case --
    an upload or autosave landing then would write into a folder finalize
    is about to delete, or overwrite the finished case's data.
    block_while_running: also refuse while the AI is working, whose result
    is merged into the form when it finishes (pipeline.merge_redraft).
    mutating also refuses a public report back in the inbox since the
    route's edit check (released a moment ago): nobody changes those."""
    report = db.get(Report, report_id)
    session = db.get(IntakeSession, report_id)
    # A filed case first: filing deletes the session row, so checking it
    # first answered 404 -- and the wizard, polling a draft being filed (or
    # retrying a finalize whose answer was lost), looks for these words to
    # go to the case page instead.
    if report is not None and report.status != "intake":
        raise HTTPException(status_code=409, detail="This intake has already been turned into a case")
    if report is None or session is None:
        raise HTTPException(status_code=404, detail="Intake draft not found")
    if mutating and in_inbox(report):
        raise not_allowed(BACK_IN_INBOX)
    # A filing cut off by a restart reads as failed (_state), so the draft
    # can be worked on and filed again rather than staying locked for good.
    if mutating and session.stage == "finalizing" and not pipeline.filing_interrupted(session):
        raise HTTPException(status_code=409, detail="This intake is being turned into a case.")
    # is_live: a run here, or one in the Telegram bot's process that keeps
    # beating (contract 10).
    if block_while_running and session.stage in pipeline.RUNNING_STAGES and pipeline.is_live(session):
        raise HTTPException(status_code=409, detail="Wait for the AI to finish reading this case.")
    return report, session


def _claim_stage(db, report_id: str, new_stage: str, seen_owner: str | None) -> bool:
    """Atomically moves the draft to new_stage unless finalize already holds
    it. A plain read-then-write let two finalizes (two tabs, a client retry)
    both proceed; the second then created the case with no photos.

    Also only while the draft is still seen_owner's (as _load_draft read
    it) and not in the Public Inbox: a public draft released (POST
    /inbox/{id}/release) between the route's checks and here gets no AI run
    and isn't filed (review M4). Release refuses once this has committed.

    A "finalizing" left by a filing that a restart cut off
    (pipeline.filing_interrupted) may be claimed again. stage_started_at is
    set on every claim: it is what tells a live filing from a stale one, and
    the moment a claimed run's stage began (the pipeline's own _set_stage
    only stamps a change of stage). A claim also ends any heartbeat another
    process's run left (contract 10, pipeline.is_live): the stage is this
    claim's now."""
    owner_is = Report.owner_id.is_(None) if seen_owner is None else Report.owner_id == seen_owner
    started = func.coalesce(IntakeSession.stage_started_at, IntakeSession.updated_at)
    result = db.execute(
        update(IntakeSession)
        .where(
            IntakeSession.report_id == report_id,
            or_(IntakeSession.stage != "finalizing", started < pipeline.finalize_cutoff()),
            exists().where(Report.id == report_id, owner_is, public.not_untaken_clause()),
        )
        .values(stage=new_stage, progress_done=0, progress_total=0, error=None, error_code=None, error_by=None,
                stage_started_at=datetime.now(timezone.utc), run_heartbeat_at=None)
    )
    db.commit()
    return result.rowcount == 1


# A public draft put back in the inbox (or given to someone else) after the
# route's checks: _load_draft and _claim_refused.
BACK_IN_INBOX = "This report is back in the Public Inbox: take it again to work on it."
CHANGED_HANDS = "This draft changed hands a moment ago. Reload it."


def _claim_refused(db, report_id: str, busy: str) -> HTTPException:
    """Why _claim_stage changed nothing: busy (finalize holds it), 404 (it
    is gone), or 409 inbox_changed (released or taken over meanwhile)."""
    db.rollback()
    # Columns, not the rows _load_draft loaded (one may be gone by now).
    report = db.query(Report.status, Report.channel, Report.owner_id).filter(Report.id == report_id).first()
    session = (
        db.query(IntakeSession.stage, IntakeSession.stage_started_at, IntakeSession.updated_at)
        .filter(IntakeSession.report_id == report_id)
        .first()
    )
    # Filed meanwhile (filing deletes the session row): the wizard's "open
    # the case" answer, not a 404 -- the session check alone said "not found"
    # when a second File case landed as the first one committed.
    if report is not None and report.status != "intake":
        return HTTPException(status_code=409, detail="This intake has already been turned into a case")
    if report is None or session is None:
        return HTTPException(status_code=404, detail="Intake draft not found")
    if (session.stage == "finalizing" and not pipeline.filing_interrupted(session)) or report.status != "intake":
        return HTTPException(status_code=409, detail=busy)
    return ApiError(409, BACK_IN_INBOX if in_inbox(report) else CHANGED_HANDS, "inbox_changed")


def _error_by(db, user_id: str | None) -> dict | None:
    """{id, name, username} of who started the run that failed, or None."""
    if not user_id:
        return None
    who = db.get(User, user_id)
    return {"id": user_id, "name": who.name if who else None, "username": (who.username or None) if who else None}


def _sorted_photos(photos: list[IntakePhoto]) -> list[dict]:
    """The draft's photos as a photo index ({label, kind}), excluded ones
    left out: which photo the AI read a cover field from."""
    return [{"label": photo_label(i), "kind": p.kind} for i, p in enumerate(photos) if not p.excluded]


def _draft_review(report: Report, session: IntakeSession, sorted_photos: list[dict]) -> dict:
    """review.review_state for a draft. Before the AI's first reading every
    value is a person's (or the firm's usual wording), so a draft with no
    AI draft counts as an empty one ({}), not as an old case's unknown."""
    try:
        return review.review_state(report.data, session.ai_draft or {}, sorted_photos, signed_off=False)
    except Exception:
        logger.exception("Could not work out the field review of draft %s", report.id)
        return None


def _state(db, report: Report, session: IntakeSession, user: CurrentUser) -> dict:
    # A run or a filing a restart cut off reads as failed (pipeline.shown_state).
    stage, error, error_code, error_by = pipeline.shown_state(session)
    photos = ordered_photos(db, report.id)
    # The AI's own values for the cover fields and the sorted photo each
    # was read from, so the wizard's cover page can tag them "(P03)";
    # null / {} before a read. From IntakeSession.ai_draft alone (never a
    # public sender's details), like GET /reports/{id} after filing.
    sorted_photos = _sorted_photos(photos)
    ai_read, ai_read_photos = ai_read_for(session.ai_draft, sorted_photos)
    return {
        "id": report.id,
        "status": report.status,
        "created_at": iso_utc(report.created_at),
        "ai_read": ai_read,
        "ai_read_photos": ai_read_photos,
        # Field review (app/reports/review.py): per field whether the AI
        # read it, it is to check, it needs a person, or a person confirmed
        # it (_draft_review).
        "review": _draft_review(report, session, sorted_photos),
        "stage": stage,
        "progress": {"done": session.progress_done, "total": session.progress_total},
        "stage_started_at": iso_utc(session.stage_started_at) if session.stage_started_at else None,
        "error": error,
        # Why the last run stopped when the person's AI wasn't available
        # (ai/keys.AiUnavailable's codes), else None.
        "error_code": error_code,
        # Whose run that was: the error is about THEIR key, so the wizard
        # words it for the viewer ("your AI key" only when error_mine).
        "error_by": _error_by(db, error_by),
        "error_mine": bool(error_by) and error_by == user.id,
        "reporter_notes": session.reporter_notes,
        "read_photo_ids": session.read_photo_ids or [],
        # {model, main_model, main_spent_until} when the newest reading was
        # done by a backup model because the main one's free day was used
        # up (ai/runs.read_by): the review step says so. Else None.
        "read_by": run_log.read_by(db, report.id),
        # F1 (settings.intake_main_read_fallback): "The overall read failed.
        # This list is from the area reads. Press Re-read." when the newest
        # reading's list came from the zone reads alone (ai_draft
        # ["main_read"]); A5: a line "Areas not checked: rear (Google was
        # busy)..." when a zone read gave no answer (ai_draft
        # ["zones_unread"]); else None.
        "read_notice": pipeline.read_notice(session.ai_draft),
        "photos":[serialize_photo(p, photo_label(i)) for i, p in enumerate(photos)],
        "data": report.data or {},
        "limits": {"max_photos": MAX_PHOTOS_PER_CASE, "max_photo_bytes": MAX_PHOTO_SIZE_BYTES},
        # INTAKE_USER_FIELDS on (app/reports/user_fields.py): the workshop and
        # the odometer reading are the user's to type in, so the upload step's
        # tip doesn't say the AI reads the odometer. Absent while off: the
        # answer as before.
        **({"user_fields": True} if user_fields.on() else {}),
        **owners.access_fields(db, report, user),
        # Who sent it, on a report from the public (P6); else None. The
        # wizard sends an untaken one (no owner) to /inbox/{id}.
        "public_submission": public.submission_info(db, report),
        # Step 3B: the learned components the draft uses (key -> wording, 3D
        # zone, status) for "prints as" and the map; absent when none.
        **_learned(db, report),
    }


def _learned(db, report) -> dict:
    try:
        # Review-3d H1: no merge note pointing at a seed on a self-signup's draft.
        found = learned_components.case_components(
            db, report.data, seeds=learned_components.owner_sees_seeds(db, report)
        )
    except Exception:
        logger.exception("Could not read the learned components of a draft")
        return {}
    return {"components": found} if found else {}


def _shared_open_drafts(db) -> int:
    """Open drafts that count toward MAX_OPEN_DRAFTS: all but those owned by
    admins and ticked staff (limits.counts_toward_shared_drafts, in SQL),
    and never public reports nobody has taken: up to public.MAX_OPEN of
    those would otherwise stop every plain user's New Intake (review H2).
    NULL-safe, so an older row with no channel still counts. Nor a draft a
    Telegram chat holds (limits.not_chat_held: IntakeSession.chat_seen)."""
    staff = or_(User.role == "admin", User.sees_all_cases.is_(True), User.may_sign_off.is_(True))
    return (
        db.query(func.count(IntakeSession.report_id))
        .outerjoin(Report, Report.id == IntakeSession.report_id)
        .outerjoin(User, User.id == Report.owner_id)
        .filter(or_(User.id.is_(None), ~staff), public.not_untaken_clause(), IntakeSession.chat_seen.is_(None))
        .scalar()
    )


def check_can_start(db, user, *, shared_code: str = "draft_limit") -> None:
    """The open-draft caps a new draft must pass: the person's own
    (limits.check_open_drafts) and, for all but admins and ticked staff,
    MAX_OPEN_DRAFTS shared. Raises the 409 to show. Here and for a Telegram
    report handed over as a draft (contract 10, intake/telegram_bridge.py).
    shared_code: the shared cap's code. The website's stays "draft_limit"
    (the dashboard's words for it); the Telegram chat asks for its own, so
    it never tells a person with no drafts that they have five (second
    review N2)."""
    limits.check_open_drafts(db, user)
    if limits.counts_toward_shared_drafts(user) and _shared_open_drafts(db) >= MAX_OPEN_DRAFTS:
        raise ApiError(409, f"There are already {MAX_OPEN_DRAFTS} unfinished intakes. Finish or delete some first.",
                       shared_code)


@router.post("")
def create_intake(user: CurrentUser = Depends(current_user)) -> dict:
    limits.require_disk_space()
    db = SessionLocal()
    try:
        # Each draft can hold MAX_DRAFT_BYTES; an unbounded number of them is
        # an unbounded amount of disk on a VM shared with other apps.
        # Abandoned drafts are swept after a week (intake/cleanup.py).
        limits.check_open_drafts(db, user)
        limits.check_new_cases_today(db, user)
        if limits.counts_toward_shared_drafts(user) and _shared_open_drafts(db) >= MAX_OPEN_DRAFTS:
            raise HTTPException(
                status_code=409,
                detail=f"There are already {MAX_OPEN_DRAFTS} unfinished intakes. Finish or delete some first.",
            )
        report = Report(
            channel="manual",
            reporter_chat_id="dashboard",
            status="intake",
            # The draft, and the case it becomes, are the caller's -- also
            # when an admin finishes it for them.
            owner_id=user.id,
            # Full default shape, not a stub: the Cases Repository lists and
            # previews drafts like any other report, and reads nested fields
            # (people_involved, insurance_details...) without guarding.
            # The static check starts with the firm's usual wording, for the
            # surveyor to check (review.apply_template_defaults).
            data=review.apply_template_defaults(
                SecurityIncidentDraft(description="", category=["Vehicle Collision or Damage"]).model_dump()
            ),
        )
        db.add(report)
        db.flush()
        db.add(IntakeSession(report_id=report.id))
        audit(db, user, "created", report.id)
        db.commit()
        return {"id": report.id}
    finally:
        db.close()


@router.get("/{report_id}")
def get_intake(report_id: str, user: CurrentUser = Depends(visible_case)) -> dict:
    db = SessionLocal()
    try:
        report, session = _load_draft(db, report_id)
        return _state(db, report, session, user)
    finally:
        db.close()


def _same_photo(db, report_id: str, sha: str) -> IntakePhoto | None:
    """The draft's photo with these uploaded bytes (IntakePhoto.sha256), if any."""
    return db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id, IntakePhoto.sha256 == sha).first()


@router.post("/{report_id}/photos")
def upload_intake_photo(
    report_id: str,
    file: UploadFile = File(...),
    position: int = Form(0),
    user: CurrentUser = Depends(editable_case),
) -> dict:
    """One photo per request, so a 150-photo case is 150 small requests the
    browser can run a few at a time and retry one by one, rather than one
    request that has to fit every photo at once.

    Plain `def`: FastAPI runs it in its threadpool, which keeps the hashing
    and thumbnail/preview generation off the event loop.

    An account without staff access (limits._unvetted) is held to the
    case form's hourly photo budget (limits.PHOTOS_PER_HOUR; 429
    rate_limited), one count per account for the case form and New Intake
    (the Telegram bot, its own process, keeps its own): counted before
    anything is written -- after a photo the draft already has is answered
    as a duplicate -- and given back for a photo not kept (refused, failed,
    or a duplicate sent at the same time). Before, this route took any
    number an hour, up to 5 drafts x MAX_DRAFT_BYTES of the shared disk
    (system check S-M2).
    """
    ext = Path(file.filename or "").suffix.lower() or ".jpg"
    if ext not in ALLOWED_PHOTO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_PHOTO_EXTENSIONS))}",
        )
    limits.require_disk_space()

    db = SessionLocal()
    counted = kept = False
    # Every photo file this request wrote (the file as sent, a resized or
    # stripped copy), each with its thumbnail and preview: removed if the
    # request fails before its row is in (below).
    written: list[Path] = []
    try:
        _load_draft(db, report_id, mutating=True)
        if db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count() >= MAX_PHOTOS_PER_CASE:
            raise HTTPException(status_code=409, detail=f"A case can hold at most {MAX_PHOTOS_PER_CASE} photos.")
        used = db.query(func.coalesce(func.sum(IntakePhoto.size_bytes), 0)).filter(IntakePhoto.report_id == report_id).scalar()
        if used >= MAX_DRAFT_BYTES:
            raise HTTPException(status_code=409, detail="This intake has reached its storage limit.")
        # Its size and hash first, from the copy FastAPI already holds (the
        # whole body is read before this runs): over 25MB is refused with
        # nothing written, and a photo the draft already has -- a retry of
        # a try that did land, a folder dropped again -- is answered before
        # it is counted, so it never takes one of the hour's slots, not
        # even at the limit (review L1 of PR #148).
        digest = hashlib.sha256()
        size = 0
        while chunk := file.file.read(_CHUNK):
            size += len(chunk)
            if size > MAX_PHOTO_SIZE_BYTES:
                break
            digest.update(chunk)
        if size > MAX_PHOTO_SIZE_BYTES:
            raise HTTPException(status_code=413, detail=f"'{file.filename}' is over the 25MB limit.")
        sha = digest.hexdigest()
        duplicate = _same_photo(db, report_id, sha)
        if duplicate:
            # The same file dropped twice (common when adding a second batch
            # from the same folder). Not an error -- the browser shows it as
            # skipped.
            return {"duplicate_of": duplicate.id}
        # After the checks above (nothing counted for a 409, a 413 or a
        # duplicate), before a byte is written; whoever uploads is charged,
        # not the draft's owner.
        counted = limits.charge_photo_uploads(user, 1)

        photo_id = gen_id()
        dest = intake_dir(report_id) / f"{photo_id}{ext}"
        file.file.seek(0)
        written.append(dest)
        with open(dest, "wb") as out:
            while chunk := file.file.read(_CHUNK):
                out.write(chunk)
        # A bomb (storage/files.photo_bomb: a picture no camera makes, or a
        # tiny file claiming a huge one), by its header, before anything
        # decodes it (review H1). 413: the browser doesn't send it again. A
        # merely big photo is made smaller below instead (owner, 29 Nov).
        try:
            bomb = photo_bomb(dest)
        except PhotoNotStored as exc:  # no open slot in time: busy, the browser sends it again
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=exc.status, detail=f"'{file.filename}': {exc.message}")
        if bomb:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=413, detail=f"'{file.filename}': {PHOTO_TOO_LARGE}")

        # Again: the same file sent at the same time may have landed since
        # (the browser sends a few at once). Given back (finally below).
        duplicate = _same_photo(db, report_id, sha)
        if duplicate:
            dest.unlink(missing_ok=True)
            return {"duplicate_of": duplicate.id}

        # Extension checks alone let anything through under a .jpg name. Only
        # files Pillow can actually decode as an image are kept (HEIC via
        # pillow-heif, registered in storage/files.py).
        try:
            readable = _is_readable_image(dest)
        except PhotoNotStored as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=exc.status, detail=f"'{file.filename}': {exc.message}")
        if not readable:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"'{file.filename}' {NOT_A_PHOTO}")

        # When it was taken (owner decision D7: the date, no location), read
        # from the file as sent, whatever settings.photo_store_compress says.
        taken = photo_taken_at(dest)
        # Over storage/files.MAX_PHOTO_PIXELS (a 108/200 MP mode, a
        # panorama): replaced by a copy of at most that, which is what is
        # stored from now on (owner, 29 Nov 2026). Busy (503: the browser
        # sends it again) or undecodable (400): nothing kept.
        try:
            shrunk = shrink_oversized(dest)
        except PhotoNotStored as exc:
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=exc.status, detail=f"'{file.filename}': {exc.message}")
        if shrunk is not None:
            dest = shrunk
            written.append(dest)
        # Its location and other metadata removed, the date kept, whatever
        # settings.photo_store_compress says (owner decision D7, review M4).
        # The pixels are untouched, so the preview below is the same.
        try:
            dest = strip_metadata(dest, wait=REQUEST_WAIT_SECONDS)
        except PhotoNotStored as exc:  # no slot in time: busy, the browser sends it again
            dest.unlink(missing_ok=True)
            raise HTTPException(status_code=exc.status, detail=f"'{file.filename}': {exc.message}")
        written.append(dest)
        size = dest.stat().st_size
        # The thumbnail and the preview (what the AI reads: intake/photos.
        # ai_input_path) are made from the file AS SENT (or its resized
        # copy), before it is compressed, so the AI sees byte-for-byte the
        # same images whatever settings.photo_store_compress says (owner's
        # accuracy gate, 24 Nov).
        thumb = generate_thumbnail(str(dest))
        preview = generate_preview(str(dest))
        # settings.photo_store_compress: then the stored original re-saved
        # smaller -- only when both were made (one made later would come
        # from the compressed file), and not a resized copy (already at the
        # compressed quality). sha256 stays the UPLOADED bytes' hash, so the
        # same file dropped again is still found above; size_bytes is what
        # is stored (the draft's storage limit).
        if thumb is not None and preview is not None and shrunk is None:
            stored_size = compress_original(str(dest))
            if stored_size is not None:
                size = stored_size
        photo = IntakePhoto(
            id=photo_id,
            report_id=report_id,
            position=position,
            original_name=(file.filename or "")[:255],
            path=str(dest),
            sha256=sha,
            size_bytes=size,
            taken_at_local=taken.local if taken else None,
            taken_at=taken.utc if taken else None,
        )
        db.add(photo)
        try:
            db.commit()
        except IntegrityError:
            # The same file uploaded twice concurrently (the browser sends a
            # few at a time): both passed the query above, and the unique
            # (report_id, sha256) index lets only the first in.
            db.rollback()
            _remove_photo_files(str(dest))
            duplicate = (
                db.query(IntakePhoto)
                .filter(IntakePhoto.report_id == report_id, IntakePhoto.sha256 == sha)
                .first()
            )
            return {"duplicate_of": duplicate.id if duplicate else None}
        kept = True
        # "note" only for a photo made smaller (owner, 29 Nov): the browser
        # may show it; nothing else changes.
        return {"photo": serialize_photo(photo, ""), **({"note": PHOTO_RESIZED} if shrunk is not None else {})}
    except BaseException:
        # A failure after the photo was written and before its row was in --
        # an OSError mid-write, a database error at the commit that isn't
        # the duplicate's IntegrityError, a thumbnail that failed -- leaves
        # no file in the draft folder without a row: the photo, any copy of
        # it and their thumbnails and previews go (review of #148). (The
        # refusals above removed theirs already; a second unlink is a no-op.)
        if not kept:
            for path in dict.fromkeys(written):
                try:
                    _remove_photo_files(str(path))
                except OSError:
                    logger.warning("Intake photo upload: a file of a failed upload wasn't removed")
        raise
    finally:
        # A photo not kept -- refused (400/413/503), a duplicate, an error --
        # goes back to the hourly count, as on the case form.
        if counted and not kept:
            limits.photo_uploads.refund(user.id)
        db.close()


# Moved to intake/photos.py (P6: public Telegram reports use it too).
_is_readable_image = is_readable_image


def _remove_photo_files(photo_path: str) -> None:
    from app.storage.files import pdf_image_path_for, preview_path_for, thumbnail_path_for

    for path in (Path(photo_path), thumbnail_path_for(photo_path), preview_path_for(photo_path), pdf_image_path_for(photo_path)):
        path.unlink(missing_ok=True)


class PhotoUpdateRequest(BaseModel):
    kind: Optional[str] = None
    excluded: Optional[bool] = None


@router.patch("/{report_id}/photos/{photo_id}")
def update_intake_photo(
    report_id: str, photo_id: str, body: PhotoUpdateRequest, user: CurrentUser = Depends(editable_case)
) -> dict:
    from app.ai.triage import PHOTO_KINDS

    db = SessionLocal()
    try:
        _load_draft(db, report_id, mutating=True, block_while_running=True)
        photo = db.get(IntakePhoto, photo_id)
        if photo is None or photo.report_id != report_id:
            raise HTTPException(status_code=404, detail="Photo not found")
        if body.kind is not None:
            if body.kind not in PHOTO_KINDS:
                raise HTTPException(status_code=400, detail=f"Unknown photo group '{body.kind}'")
            if (getattr(settings, "intake_keep_sort_label", "off") == "on" and photo.ai_kind is None
                    and photo.kind_source != "surveyor" and photo.kind):
                # B5: the sorter's own kind, kept from the first regroup on
                # (IntakePhoto.ai_kind), for the AI-accuracy record. A photo
                # the rescue sort put back (B9) is the rescue's label, kept
                # as "rescue:<kind>" so it never counts as the sorter's.
                rescued = (photo.note or "").startswith(pipeline.RESCUE_NOTE_PREFIX)
                photo.ai_kind = f"rescue:{photo.kind}" if rescued else photo.kind
            photo.kind = body.kind
            # Never overwritten by a later sorting run.
            photo.kind_source = "surveyor"
        if body.excluded is not None:
            photo.excluded = body.excluded
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.delete("/{report_id}/photos/{photo_id}")
def delete_intake_photo(report_id: str, photo_id: str, user: CurrentUser = Depends(editable_case)) -> dict:
    db = SessionLocal()
    try:
        _load_draft(db, report_id, mutating=True, block_while_running=True)
        photo = db.get(IntakePhoto, photo_id)
        if photo is None or photo.report_id != report_id:
            raise HTTPException(status_code=404, detail="Photo not found")
        _remove_photo_files(photo.path)
        db.delete(photo)
        db.commit()
        return {"deleted": photo_id}
    finally:
        db.close()


class IntakeDataRequest(BaseModel):
    data: dict
    reporter_notes: Optional[str] = None


@router.put("/{report_id}/data")
def save_intake_data(report_id: str, body: IntakeDataRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    return save_draft(report_id, body, user)


def save_draft(report_id: str, body: IntakeDataRequest, user: CurrentUser, *, rebase=None) -> dict:
    """PUT /intake/{id}/data's save. rebase (the Telegram chat's, intake/
    telegram_bridge.save_edit): rebase(stored data, stored notes) ->
    (data, notes) is called with the draft as stored under this save's
    write lock, and its answer saved instead of body's -- so a change laid
    over the stored copy can't undo an edit made on the website while the
    chat's AI call ran (review M4)."""
    db = SessionLocal()
    try:
        # Before the draft is read: a decision on a suggestion (POST
        # .../suggestions) committing between this save's read and its
        # write would otherwise be overwritten with the copy read before it.
        hold_write_lock(db, report_id)
        report, session = _load_draft(db, report_id, mutating=True, block_while_running=True)
        incoming, notes = body.data, body.reporter_notes
        if rebase is not None:
            incoming, notes = rebase(copy.deepcopy(report.data or {}), session.reporter_notes or "")
        # Validated so a draft always has the shape every other reader of
        # Report.data (list, analytics, PDF) expects. sign_off is never
        # taken from the browser (see main.blank_sign_off), nor the
        # suggestions: left out before validating, so an old tab's copy
        # can't fail the save either.
        data = SecurityIncidentDraft.model_validate({k: v for k, v in incoming.items() if k != "second_look"}).model_dump()
        # The staff chat's plate check (TELEGRAM_PLATE_CHECK) is the light
        # chat's own and never a draft's here: a browser's copy is dropped.
        data.pop("plate_check", None)
        data["sign_off"] = SignOffInfo().model_dump()
        # Step 3B: only a learned component this save may carry stays on a
        # damage item (parts/components.check_keys).
        if learned_components.keys_on(data):
            learned_components.check_keys(db, report_id, user.id, data, report.data)
        # Step 4A: the fittings ticked under each part, as they may be kept
        # (the name scrub, no repeats, the cap; parts/fittings.clean_picks).
        fittings.clean_picks(db, report, user, data)
        data["report_id"] = limits.checked_our_ref(user, data.get("report_id"), (report.data or {}).get("report_id"))
        keep_review_marks(data, report.data, user)
        # Contract 9: the suggestions and the decisions on them are the
        # server's (decide_intake_suggestion), like template_fields: always
        # as stored, whatever the browser's copy says.
        stored = report.data or {}
        data["second_look"] = stored.get("second_look")
        # Contract 10: "Confirm at strip-down" is the server's flag, kept
        # until a person edits the item's condition; and a part put on the
        # list by hand brings its own linked parts (intake_links "on"),
        # answered so the wizard shows them at once.
        before = [it for it in stored.get("damage_summary") or [] if isinstance(it, dict)]
        suggestions.kept_strip_down(data.get("damage_summary"), before)
        relinked = suggestions.with_relinks(data, suggestions.by_hand(before, data.get("damage_summary")),
                                            session.ai_draft)
        if relinked is not None:
            data["second_look"] = relinked
        # Only a ref to one of this draft's own catalogue rows stays on a
        # line (as the stored row has it); a draft save never fails over one.
        report.data = catalogue.without_bad_refs(db, report_id, data)
        if notes is not None:
            session.reporter_notes = notes
        ticked = fittings.saves_4a_data(data)
        db.commit()
        # deploy.sh's guard (review-4a M4): the first tick saved marks 4A as
        # used, after the commit; it never fails this save.
        if ticked:
            fittings.mark_used()
        if relinked is None:
            return {"ok": True}
        # second_look is as stored at this commit (read under the write
        # lock), but a decision committed after it is not in it, and this
        # answer can land after that decision's: "linked" -- the new linked
        # parts only, no decision -- is what the wizard adds to its own
        # copy (review L7). second_look stays for an older wizard.
        return {"ok": True, "second_look": relinked,
                "linked": suggestions.relinks_of(stored.get("second_look"), relinked)}
    finally:
        db.close()


def hold_write_lock(db, report_id: str) -> None:
    """Takes SQLite's write lock for the rest of the transaction with a
    write that changes nothing, before the case is read: a read-modify-
    write of Report.data then can't lose a decision another request
    committed in between (as api/parts.py's Annex A save)."""
    db.execute(
        update(Report).where(Report.id == report_id).values(pdf_path=Report.pdf_path)
        .execution_options(synchronize_session=False)
    )


def keep_review_marks(data: dict, stored: dict | None, user: CurrentUser) -> None:
    """A whole-draft save (autosave, finalize) carries the browser's copy of
    data.checked: the keys it sends are the confirmed ones, stamped by the
    server (review.merged_checked: a mark kept as stored, a new one as
    this person's, now); none sent keeps the stored marks. template_fields
    is the server's: always the stored list."""
    stored = stored or {}
    checked = review.merged_checked(data.get("checked"), stored.get("checked"), user)
    if not is_staff(user):
        # Our Ref's mark is staff's: a non-staff save neither adds nor drops it.
        checked.pop("report_id", None)
        before = review.checked_of(stored).get("report_id")
        if before:
            checked["report_id"] = before
    data["checked"] = checked or None
    data["template_fields"] = stored.get("template_fields") or None


class CheckedMark(BaseModel):
    na: bool = False


class CheckedChange(BaseModel):
    """PUT .../checked (here and api/annexes.py): confirm the `set` keys
    (na: the field rightly stays blank), forget the marks of the `clear`
    keys."""
    set: dict[str, CheckedMark] = Field(default_factory=dict)
    clear: list[str] = Field(default_factory=list, max_length=len(review.CHECKABLE_KEYS))


def checked_change(stored: dict | None, body: CheckedChange, user: CurrentUser) -> tuple[dict, str]:
    """(data.checked after the change, the history detail). 400
    unknown_field for a key that isn't a reviewed field
    (review.CHECKABLE_KEYS: FIELD_RULES, "annex_b", "annex_c.agreed_lump_sum",
    "annex_c.repair_days"), 400 set_and_cleared for one sent in both."""
    unknown = sorted({*body.set, *body.clear} - review.CHECKABLE_KEYS)
    if unknown:
        raise ApiError(400, f"Not a field that can be confirmed: {', '.join(unknown[:5])}", "unknown_field")
    both = sorted(set(body.set) & set(body.clear))
    if both:
        raise ApiError(400, f"Both confirmed and cleared: {', '.join(both[:5])}", "set_and_cleared")
    if ("report_id" in body.set or "report_id" in body.clear) and not is_staff(user):
        raise ApiError(403, "Only staff can confirm Our Ref.", "not_allowed")
    checked = review.changed_checked(review.checked_of(stored), {k: v.na for k, v in body.set.items()}, body.clear, user)
    n, m = len(body.set), len(body.clear)
    # Which must-have facts were marked N/A (review.MUST_HAVE: what gets a
    # case past sign-off's 409 must_have), by their labels, so the history
    # says so (review L4).
    labels = {key: label for label, keys in review.MUST_HAVE for key in keys}
    na = list(dict.fromkeys(labels[key] for key, mark in body.set.items() if mark.na and key in labels))
    detail = ", ".join(p for p in (
        f"confirmed {n} field{'s' if n != 1 else ''}" + (f" (N/A: {', '.join(na)})" if na else "") if n else "",
        f"unconfirmed {m} field{'s' if m != 1 else ''}" if m else "",
    ) if p)
    return checked, detail


@router.put("/{report_id}/checked")
def set_intake_checked(report_id: str, body: CheckedChange, user: CurrentUser = Depends(editable_case)) -> dict:
    """Confirms draft fields (or marks them N/A) for the wizard, as PUT
    /reports/{id}/checked does for a case: the draft's owner or an admin
    (editable_case: "see all" staff only look; nobody touches a public
    report still in the inbox). Refused while the AI reads the draft, like
    the autosave. Answers data.checked and the new review."""
    db = SessionLocal()
    try:
        # Before the draft is read, as the autosave: this writes all of
        # Report.data back, so a decision on a suggestion committing in
        # between would otherwise be lost.
        hold_write_lock(db, report_id)
        report, session = _load_draft(db, report_id, mutating=True, block_while_running=True)
        checked, detail = checked_change(report.data, body, user)
        report.data = {**(report.data or {}), "checked": checked or None}
        audit(db, user, "fields_confirmed", report.id, detail=detail)
        db.commit()
        return {"checked": checked, "review": _draft_review(report, session, _sorted_photos(ordered_photos(db, report.id)))}
    finally:
        db.close()


class ProcessRequest(BaseModel):
    mode: Literal["all", "read"] = "all"


@router.post("/{report_id}/process")
def process_intake(report_id: str, body: ProcessRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    db = SessionLocal()
    try:
        report, session = _load_draft(db, report_id, mutating=True)
        # Whoever presses Start or Retry pays -- not the draft's owner -- and
        # the run keeps who that was, not a key (intake/pipeline.py). On a
        # public report the actor carries the stricter key rule
        # (ai/keys.resolve_keys, public_case) to every call of the run.
        actor = AiActor.for_user(user.id, "dashboard", public_case=report.channel == PUBLIC_CHANNEL)
        if db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count() == 0 and not session.reporter_notes.strip():
            raise HTTPException(status_code=400, detail="Upload photos or describe what happened first.")
        # After the view (404), edit (403) and input (400) checks, before
        # the stage is touched: 409 {detail, code} (api/main.py).
        ai_keys.ensure_ai_ready(actor)
        # Reserved before the stage is committed (so a GET in between never
        # sees a stage with no run behind it), and the stage committed
        # before the thread starts (whose own progress writes would
        # otherwise be overwritten with these zeros).
        # A run in the Telegram bot's process (contract 10) is refused as one
        # here is: the bot reads it now, and a second run would race it.
        if pipeline.running_elsewhere(session) or not pipeline.reserve(report_id):
            raise HTTPException(status_code=409, detail="AI processing is already running for this draft.")
        claimed = False
        try:
            # This person's one AI request at a time (limits.ai_turn), held
            # for the whole run and given back when it ends (on_done).
            limits.claim_ai_turn(user)
            claimed = True
            seen_owner = report.owner_id
            if not _claim_stage(db, report_id, "sorting" if body.mode == "all" else "reading", seen_owner):
                raise _claim_refused(db, report_id, "This intake is being turned into a case.")
            pipeline.start_reserved(report_id, body.mode, actor, on_done=lambda: limits.ai_running.release(user.id))
        except Exception:
            pipeline.release(report_id)
            if claimed:
                limits.ai_running.release(user.id)
            raise
        db.refresh(session)
        return _state(db, report, session, user)
    finally:
        db.close()


class SuggestionDecideRequest(BaseModel):
    """POST .../suggestions, here and on a filed case (api/main.py): the
    suggestion's key (prefill.item_key), what the person did, and whether
    they opened the evidence viewer on it first."""
    key: str = Field(min_length=1, max_length=suggestions.MAX_KEY)
    # Checked in the route: 400 bad_action, not FastAPI's 422.
    action: str
    looked: bool = False


def bad_action(action: str) -> ApiError | None:
    """400 bad_action for anything but add, dismiss or undo; else None."""
    if action in suggestions.ACTIONS:
        return None
    return ApiError(400, f"Not a decision on a suggestion: {str(action)[:40]!r} (add, dismiss or undo).", "bad_action")


UNKNOWN_SUGGESTION = "That suggestion isn't on this case any more. Reload the page."


@router.post("/{report_id}/suggestions")
def decide_intake_suggestion(
    report_id: str, body: SuggestionDecideRequest, user: CurrentUser = Depends(editable_case)
) -> dict:
    """Adds, dismisses or undoes one of the AI's suggestions on a draft
    (app/reports/suggestions.py), stamped with who and when -- the
    autosave never changes data.second_look. An added part is appended to
    the stored damage list and returned: the wizard puts it into its own
    copy of the draft at once (its next autosave carries it). Undoing an
    add takes that item off the stored list and returns it (item,
    item_index), for the wizard to take off its copy. A repeated click
    changes nothing (item null).

    {second_look, item, item_index}. 409 running while the AI reads the
    draft (its result is merged into the form when it ends), 404
    unknown_suggestion, 400 bad_action."""
    refused = bad_action(body.action)
    if refused:
        raise refused
    db = SessionLocal()
    try:
        hold_write_lock(db, report_id)
        report, session = _load_draft(db, report_id, mutating=True)
        if session.stage in pipeline.RUNNING_STAGES and pipeline.is_live(session):
            raise ApiError(409, "Wait for the AI to finish reading this case.", "running")
        try:
            done = suggestions.decide(report.data or {}, body.key, body.action, body.looked, user, where="intake",
                                      ai_draft=session.ai_draft)
        except suggestions.UnknownSuggestion:
            raise ApiError(404, UNKNOWN_SUGGESTION, "unknown_suggestion")
        if done.action:
            report.data = done.data
            audit(db, user, suggestions.HISTORY[done.action], report.id, detail=done.part)
            db.commit()
        return done.answer()
    finally:
        db.close()


class FinalizeRequest(BaseModel):
    data: SecurityIncidentDraft


@router.post("/{report_id}/finalize")
def finalize_intake(report_id: str, body: FinalizeRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    return file_intake(report_id, body, user)


def file_intake(report_id: str, body: FinalizeRequest, user: CurrentUser, *, slot_wait: float | None = None) -> dict:
    """Turns the draft into a case. slot_wait: how long the PDF waits for a
    Chromium slot (renderer.render_pdf; None, the website's short wait --
    the Telegram bot, which renders seldom, waits as its light path does).

    Ordered so a failure at any point leaves either the untouched draft (and
    Retry works) or the finished case -- never a case missing its photos:
      1. claim the draft (stage "finalizing"), so uploads, autosaves and a
         second finalize are refused from here on;
      2. COPY the photos into the case folder -- the originals stay put
         until step 3 has committed;
      3. one short transaction: case data, photo paths, status, intake rows;
      4. only then delete the draft folder and render the PDF, with no
         database write lock held (rendering 70+ photos takes seconds, and
         holding the lock through it made the Telegram bot's writes fail).
    """
    db = SessionLocal()
    try:
        report, session = _load_draft(db, report_id, mutating=True)
        if pipeline.is_live(session):
            raise HTTPException(status_code=409, detail="Wait for AI processing to finish first.")
        body.data.report_id = limits.checked_our_ref(user, body.data.report_id, (report.data or {}).get("report_id"))
        limits.check_new_cases_today(db, user)
        # Finalizing copies every photo into the case folder (up to
        # MAX_DRAFT_BYTES, 1.5 GB): 507 disk_full before the draft is
        # claimed, so it stays as it was and Finish can be tried again.
        limits.require_disk_space()
        # Put back as they were on a failure: the claim stamps
        # stage_started_at, and a retry of an interrupted filing must still
        # read as interrupted afterwards, not as a filing in progress.
        prior_stage, prior_started = session.stage, session.stage_started_at
        seen_owner = report.owner_id
        if not _claim_stage(db, report_id, "finalizing", seen_owner):
            raise _claim_refused(db, report_id, "This intake is already being turned into a case.")
        try:
            ticked = _finalize_claimed(db, report_id, body, user)
        except Exception:
            db.rollback()
            db.execute(
                update(IntakeSession)
                .where(IntakeSession.report_id == report_id)
                .values(stage=prior_stage, stage_started_at=prior_started)
            )
            db.commit()
            raise
    finally:
        db.close()

    # deploy.sh's guard (review-4a M4): ticks filed mark 4A as used (once;
    # after the filing's commit, never failing it).
    if ticked:
        fittings.mark_used()
    remove_intake_dir(report_id)
    _render_case_pdf(report_id, user, slot_wait=slot_wait)
    return {"id": report_id}


def _render_case_pdf(report_id: str, user: CurrentUser, slot_wait: float | None = None) -> None:
    # When this person may not render now (limits.render_turn) or every
    # Chromium slot stays busy, the first download renders it instead.
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        try:
            with limits.render_turn(user):
                pdf_path = report_pdf_path(report_id)
                # The website's call as it always was; the bot's names its wait.
                waits = {} if slot_wait is None else {"slot_wait": slot_wait}
                render_pdf(report.data, report.photo_paths, pdf_path, report_id=report_id, **waits)
        except (limits.RenderRefused, RenderBusy):
            return
        except Exception as exc:
            # The case exists regardless; GET /reports/{id}/download (the
            # preview and the downloads) renders a missing PDF on demand.
            logger.error("Failed to render PDF for finalized intake %s: %s", report_id, exc)
            return
        report.pdf_path = pdf_path
        db.commit()
    finally:
        db.close()


def _with_final_labels(ai_draft: dict | None, index_of: dict) -> dict | None:
    """The AI's draft with its "@<photo id>" references (pipeline.py keeps
    them so until the order is fixed) turned into the case's P-numbers,
    with the same map the data gets -- the IntakePhoto rows are deleted at
    filing, so "@id" would point at nothing.

    The damage list (photo_reference, contract 8's seen_in, contract 9's
    evidence), the parts only zone reads found (contract 9) and, in shadow
    mode, the linked parts (contract 10: ai_draft["link_suggestions"], their
    linked check's photos too) and the car map's (K4:
    ai_draft["car_map_suggestions"]), frozen here as "what the AI suggested":
    filing.relabel_ai_draft (suggestions.relabel_item on each of
    filing.AI_DRAFT_PHOTO_LISTS), a deleted photo's references dropped."""
    return relabel_ai_draft(ai_draft, index_of)


def _finalize_claimed(db, report_id: str, body: "FinalizeRequest", user: CurrentUser) -> bool:
    """Files the claimed draft; True when it carried ticked fittings."""
    report = db.get(Report, report_id)
    session = db.get(IntakeSession, report_id)
    photos = [p for p in ordered_photos(db, report_id) if Path(p.path).exists()]
    index_of = {p.id: i for i, p in enumerate(photos)}
    ai_draft = _with_final_labels(session.ai_draft, index_of)

    draft = body.data
    if draft.vehicle_info:
        v = draft.vehicle_info
        v.body_type = body_type_for(v.make, v.model, v.body_type)
    data = draft.model_dump()
    # As on autosave: no plate check (TELEGRAM_PLATE_CHECK) from a browser.
    data.pop("plate_check", None)
    # Step 3B: as on autosave, only the learned components this filing may
    # carry stay on its damage items.
    if learned_components.keys_on(data):
        learned_components.check_keys(db, report_id, user.id, data, report.data)
    # Step 4A: the ticked fittings as autosave keeps them.
    fittings.clean_picks(db, report, user, data)
    # Contract 10: "Confirm at strip-down" as stored (the server's), against
    # the browser's copy, as on autosave.
    suggestions.kept_strip_down(data["damage_summary"], (report.data or {}).get("damage_summary"))
    # "@<photo id>" -> its final P-number, now that the order is fixed:
    # photo_reference (a deleted photo's box goes with it), seen_in and
    # the evidence (suggestions.relabel_item).
    data["damage_summary"] = [suggestions.relabel_item(item, index_of) for item in data["damage_summary"]]
    if data["damage_summary"]:
        data["damaged_parts"] = [item["part"] for item in data["damage_summary"]]
    # The confirmations as the wizard last sent them, stamped against the
    # stored ones; the template list as stored (review).
    keep_review_marks(data, report.data, user)
    # Contract 9: the suggestions and the decisions on them as stored (the
    # browser's copy is ignored, as on autosave), kept on the case -- the
    # surveyor may still decide on the case page until sign-off -- with
    # their photos as P-numbers.
    data["second_look"] = suggestions.relabel_second_look((report.data or {}).get("second_look"), index_of)
    # The filing step every channel shares (app/reports/filing.py): sign-off
    # blank, annexes rebuilt from the confirmed damage list and Annex A
    # priced for someone who may see the price book, photo_index from the
    # sort step (same order as `photos`, so P-numbers line up).
    # The owner may be someone else when an admin finishes their draft:
    # then the price book goes in only if the owner may see it too.
    owner = db.get(User, report.owner_id) if report.owner_id and report.owner_id != user.id else None
    # Which photos the AI's last reading was sent: read_photo_ids goes with
    # the session row below, so the case keeps it as photo_index[i].read,
    # and the run log names that reading's photos by their final P-numbers.
    read_ids = list(session.read_photo_ids or [])
    # Step 4A (D4): the ticked fittings come off the damage items, and go
    # on Annex A under their parts once filing has rebuilt it.
    picks = fittings.take_picks(data)
    data = file_case_data(
        db, data, user, ai_draft=ai_draft,
        photo_kinds=[{"id": p.id, **{key: getattr(p, key) for key in PHOTO_INDEX_KEYS},
                      **({"ai_kind": p.ai_kind} if getattr(p, "ai_kind", None) else {})} for p in photos],
        owner=owner, report_id=report_id, read_ids=set(read_ids),
    )
    try:
        data = fittings.add_pick_lines(data, picks)
    except Exception:
        # As filing's own sync: the case is filed, without the ticked
        # fittings, rather than not at all -- but never unseen (review-4a
        # L1): they wait on the case (fittings_not_added), shown on Annex A
        # ready to paste, until its next save there; counted in the record.
        logger.exception("Could not put the ticked fittings of case %s on Annex A", report_id)
        data = {**data, fittings.NOT_ADDED: fittings.not_added(picks)}
        audit(db, user, "fittings_not_added", report_id,
              detail=f"{len(data[fittings.NOT_ADDED])} ticked fitting(s) to add on Annex A")
    label_of = {p.id: photo_label(i) for i, p in enumerate(photos)}
    run_log.relabel_last_read(db, report_id, read_ids, label_of)
    # Contract 8 D2: the zone calls' photos, kept as "@<photo id>" until now;
    # contract 9: the re-check's too.
    run_log.relabel_zone_reads(db, report_id, label_of)
    run_log.relabel_check_runs(db, report_id, label_of)
    # file_case_data rebuilds Annex A from the damage list, so no line
    # carries a catalogue_ref now; checked all the same (as every save that
    # carries Annex A), under the claim's write lock: only this case's own
    # rows, never a refusal.
    data = catalogue.without_bad_refs(db, report_id, data)

    new_paths = copy_into_case(report_id, photos)
    report.photo_paths = new_paths
    report.data = data
    # What the AI said, kept apart from the surveyor's version (ai_read).
    report.ai_draft = ai_draft
    report.status = "confirmed"
    report.pdf_path = None
    db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).delete()
    db.delete(session)
    # A public report: filed_at, the sender's Telegram details forgotten,
    # reporter_chat_id "public" (public.on_finalize). None otherwise.
    reference = public.on_finalize(db, report_id)
    audit(db, user, "finalized", report_id, detail=reference or "")
    db.commit()
    return bool(picks)
