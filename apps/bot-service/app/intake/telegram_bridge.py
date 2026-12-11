"""Staff photos from the Telegram bot through the website's intake pipeline
(contract 10, agent T: settings.telegram_full_detection).

Off (the default), the bot drafts a staff report with one drafting call
(conversation/flow.build_draft) and files it on Confirm, as before. On, a
staff report is handed over instead as an intake draft -- the same rows the
New Intake wizard makes: a Report with status "intake", its IntakeSession
and one IntakePhoto per photo -- and the same pipeline runs on it in the
background (intake/pipeline.py: sort, main read, zone reads, second look
with the linked parts, re-check), so a photo sent to the bot gets the same
detection as one uploaded on the website. The person then finishes it on
the website: checks the list, decides the suggestions, files the case.

The run is in the bot's own process (pipeline.reserve / start_reserved,
whose in-memory "running" set is per process): while it runs, the run's own
beat (pipeline.keep_beating, every 30 s, from start()) keeps the draft's
run_heartbeat_at fresh, which is how the api process tells a live run in
the bot from one a restart cut off (pipeline.is_live: the wizard shows it
reading, Retry / autosave / decisions / File case wait, the sweep leaves it).

settings.telegram_chat_full_detection (only while the setting above is
off; plans/2026-12-11-telegram-full-in-chat.md): the same draft and run,
but the chat keeps the report -- it waits for the run, shows the draft for
Confirm, takes typed corrections and more photos, and files it from the
chat (finalize as the wizard's File case). The draft stays a website
draft meanwhile, so the person can also open it there and tick the
suggestions. "A chat-owned draft" below.

Database and file work only, each call in its own session; run them off
the event loop. The chat side -- replies, the chat lock, who the person
is -- stays in channels/telegram.py.
"""
import copy
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from fastapi import HTTPException
from sqlalchemy import and_, exists, func, or_, update

from app.ai.keys import AiActor
from app.auth.core import audit
from app.config import settings
from app.intake import pipeline
from app.intake.photos import ai_input_path, intake_dir, is_readable_image, ordered_photos, photo_label, remove_intake_dir
from app.parts.prefill import item_key
from app.reports import review
from app.reports.db import SessionLocal
from app.reports.models import IntakePhoto, IntakeSession, Report, User, gen_id
from app.reports.schema import CoverPageInfo, InsuranceDetails, SecurityIncidentDraft, VehicleInfo
from app.storage.files import (
    PhotoNotStored,
    compress_original,
    disk_space_low,
    generate_preview,
    generate_thumbnail,
    photo_bomb,
    photo_taken_at,
    shrink_oversized,
)
from app.storage.photo_metadata import strip_metadata

logger = logging.getLogger(__name__)

CHANNEL = "telegram"
# The draft's "created" history entry (the case keeps it after filing).
CREATED_DETAIL = "Sent from the Telegram bot for a full reading"
# Photos the bot keeps in one draft (channels/telegram.MAX_PHOTOS_PER_DRAFT)
# are well under the website's 150; checked here too, so a caller can't
# hand over more than a draft holds.
MAX_PHOTOS = 150
DISK_LOW = "Sorry, the server is low on storage, so I can't save these photos right now. Please tell your Carlink admin."
NO_PHOTOS = "None of the photos for this report could be read. Please send them again."
NOT_STARTED = "The Telegram bot couldn't start reading these photos. Press Retry."
_CHUNK = 1024 * 1024


@dataclass
class Created:
    """create_draft's answer: the draft's id and how many photos it holds,
    or why there is none. linked False: the Telegram isn't connected to
    that account any more (the caller drops the chat's draft, as Confirm
    does)."""
    report_id: Optional[str] = None
    photos: int = 0
    skipped: int = 0
    problem: Optional[str] = None
    linked: bool = True


@dataclass
class Outcome:
    """What became of a run, for the chat's summary (outcome()).

    state: "ready" (read), "failed" (the run stopped: error and error_code
    as the wizard shows them), "running" (still at it), "gone" (the draft
    was deleted meanwhile), "filed" (it became a case meanwhile)."""
    state: str
    error: Optional[str] = None
    error_code: Optional[str] = None
    photos: int = 0
    read: int = 0
    parts: list = field(default_factory=list)  # the damage list's items
    suggestions: list = field(default_factory=list)  # the open second-look items
    vehicle: dict = field(default_factory=dict)
    # F1 (settings.intake_main_read_fallback): the notice of a list made
    # from the zone reads because the main read failed (pipeline.
    # read_notice), else None. The chat says it instead of "Finished
    # reading".
    read_notice: Optional[str] = None
    # ... and whether it holds F1's note (pipeline.fell_back): that note
    # already says "Re-read when ready" (the chat's closing line doesn't).
    main_read_fallback: bool = False


# ----------------------------------------------------------------- the draft


def initial_data(facts: dict) -> dict:
    """Report.data for a new draft: as the wizard starts one (POST /intake:
    the firm's usual wording for the static check), with the facts the
    reporter typed into the bot's template. The reading's merge keeps them
    (pipeline.merge_redraft: cover page and insurance are the surveyor's
    sections, a typed plate, place or time differs from what the AI said
    before, which was nothing) -- the template wins over the AI, as on the
    bot's first draft (flow.build_draft)."""
    vehicle = VehicleInfo(plate_number=facts.get("vehicle_plate") or None,
                          body_type=facts.get("vehicle_body_type") or None)
    insurance = None
    if facts.get("insurer_name") or facts.get("workshop_name") or facts.get("claim_type"):
        insurance = InsuranceDetails(insurer_name=facts.get("insurer_name") or None,
                                     workshop_assigned=facts.get("workshop_name") or None,
                                     claim_type=facts.get("claim_type") or None)
    cover = CoverPageInfo(requested_by=facts["requested_by"]) if facts.get("requested_by") else None
    draft = SecurityIncidentDraft(
        description="",
        category=["Vehicle Collision or Damage"],
        location=facts.get("location") or None,
        incident_datetime=facts.get("incident_datetime") or None,
        vehicle_info=vehicle,
        insurance_details=insurance,
        cover_page=cover,
    )
    return review.apply_template_defaults(draft.model_dump())


def _copy_hashing(src: Path, dest: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(src, "rb") as inp, open(dest, "wb") as out:
        while chunk := inp.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
            out.write(chunk)
    return digest.hexdigest(), size


def store_photos(report_id: str, photo_paths) -> tuple[list[dict], int]:
    """Copies the chat's photos into intake/{report_id}/ in the order they
    came (the temp files stay the bot's to delete), as a website upload
    keeps them: each one Pillow can read and not a bomb
    (storage/files.photo_bomb, by its header, nothing decoded), one over
    MAX_PHOTO_PIXELS made smaller (shrink_oversized; skipped when it can't
    be), the same photo once (the unique (report_id, sha256) index), with
    its thumbnail and the preview the AI reads (photos.ai_input_path).
    (kept, how many were skipped)."""
    folder = intake_dir(report_id)
    kept: list[dict] = []
    seen: set[str] = set()
    skipped = 0
    for raw in list(photo_paths or ())[:MAX_PHOTOS]:
        src = Path(raw)
        if not src.is_file():
            skipped += 1
            continue
        ext = src.suffix.lower() or ".jpg"
        photo_id = gen_id()
        dest = folder / f"{photo_id}{ext}"
        sha, size = _copy_hashing(src, dest)
        try:
            refused = sha in seen or size <= 0 or photo_bomb(dest) or not is_readable_image(dest)
        except PhotoNotStored:  # no open slot in time: skipped, counted as a photo lost
            refused = True
        if refused:
            dest.unlink(missing_ok=True)
            skipped += sha not in seen  # a repeat isn't a photo lost
            continue
        # As a website upload: when it was taken, read from the file as sent
        # (a photo sent as a Telegram "photo" has none -- Telegram strips
        # it; one sent as a file keeps it).
        taken = photo_taken_at(dest)
        # As a website upload: over MAX_PHOTO_PIXELS, its smaller copy is
        # what is kept (the bot made it already when the file came in).
        try:
            shrunk = shrink_oversized(dest)
        except PhotoNotStored:
            dest.unlink(missing_ok=True)
            skipped += 1
            continue
        if shrunk is not None:
            dest = shrunk
        # As a website upload: its location and other metadata removed, the
        # date kept (owner decision D7, review M4; the bot cleaned it already
        # when it came in), the pixels untouched.
        dest = strip_metadata(dest)
        ext, size = dest.suffix.lower(), dest.stat().st_size
        # As a website upload: the thumbnail and the AI's preview from the
        # file as sent, then settings.photo_store_compress re-saves it
        # smaller -- only when both were made; sha256 stays the sent bytes'
        # hash, size is what is stored.
        thumb = generate_thumbnail(str(dest))
        preview = generate_preview(str(dest))
        if thumb is not None and preview is not None and shrunk is None:
            stored_size = compress_original(str(dest))
            if stored_size is not None:
                size = stored_size
        seen.add(sha)
        kept.append({"id": photo_id, "path": str(dest), "sha256": sha, "size": size, "ext": ext,
                     "taken_at_local": taken.local if taken else None, "taken_at": taken.utc if taken else None})
    return kept, skipped


def _check_can_start(db, owner: User) -> None:
    """The website's checks for a new draft (api/intake.check_can_start):
    the person's open drafts, and the drafts everyone but admins and ticked
    staff share. ApiError / HTTPException with the words to show."""
    from app.api.intake import check_can_start

    check_can_start(db, owner)


def create_draft(*, external_id: str, photo_paths, facts: dict, notes: str,
                 who: Callable[[object], tuple[Optional[User], Optional[str]]],
                 report_id: Optional[str] = None, detail: str = CREATED_DETAIL) -> Created:
    """Saves the chat's report as an intake draft owned by the linked
    person, ready for the pipeline (stage "sorting": start() follows at
    once). who(db) -> (the account, None) when this Telegram may start a
    case as it now, else (the account or None, why not) -- the bot's own
    step 8 check (channels/telegram._may_file). report_id: the id to give
    it (a chat-owned draft takes the chat's case id, so every AI run of the
    case is logged under it); None, a new one. detail: its history entry's.

    As public.save_submission: the files first, with no lock held; then ONE
    transaction -- the Report row goes in first, with no owner yet, which
    takes SQLite's write lock, so who() and the draft caps are checked with
    nothing able to commit in between; then the owner, the session, the
    photo rows and the history entry. Any failure rolls back and removes
    the folder; nothing is written for a refusal."""
    if disk_space_low():
        return Created(problem=DISK_LOW)
    report_id = report_id or gen_id()
    try:
        photos, skipped = store_photos(report_id, photo_paths)
    except BaseException:
        remove_intake_dir(report_id)
        raise
    if not photos:
        remove_intake_dir(report_id)
        return Created(problem=NO_PHOTOS, skipped=skipped)

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        report = Report(
            id=report_id,
            channel=CHANNEL,
            # The Telegram USER id, as a case filed in the chat has it.
            reporter_chat_id=str(external_id),
            status="intake",
            owner_id=None,  # set once the checks pass: not yet one of theirs
            data=initial_data(facts),
            photo_paths=[],
        )
        db.add(report)
        db.flush()  # the write lock, until the commit
        owner, problem = who(db)
        if problem is None:
            try:
                _check_can_start(db, owner)
            except HTTPException as exc:  # ApiError too: the words the website shows
                problem = str(exc.detail)
        if problem:
            db.rollback()
            remove_intake_dir(report_id)
            return Created(problem=problem, linked=owner is not None)
        report.owner_id = owner.id
        db.add(IntakeSession(
            report_id=report_id,
            # Handed to start() at once, which runs the sort first: never
            # "uploading", whose Start button would offer a second run.
            stage="sorting",
            stage_started_at=now,
            # Alive from the start for the api (pipeline.is_live), before
            # start()'s first beat.
            run_heartbeat_at=now,
            reporter_notes=notes or "",
        ))
        for position, photo in enumerate(photos):
            db.add(IntakePhoto(
                id=photo["id"],
                report_id=report_id,
                position=position,
                original_name=f"telegram-{position + 1}{photo['ext']}",
                path=photo["path"],
                sha256=photo["sha256"],
                size_bytes=photo["size"],
                taken_at_local=photo.get("taken_at_local"),
                taken_at=photo.get("taken_at"),
            ))
        audit(db, owner, "created", report_id, detail=detail)
        db.commit()
    except BaseException:
        db.rollback()
        remove_intake_dir(report_id)
        raise
    finally:
        db.close()
    logger.info("Telegram report saved as draft %s with %d photo(s) for a full reading", report_id, len(photos))
    return Created(report_id=report_id, photos=len(photos), skipped=skipped)


# ------------------------------------------------------------------ the run


def start(report_id: str, actor: AiActor, on_done: Callable[[], None] | None = None) -> bool:
    """Starts the website's run on the draft -- sort, then read (pipeline
    mode "all") -- in its own thread, on actor's AI: the person's own key,
    else the company's if they may use it (ai/keys.resolve_keys, for every
    call). on_done runs when the run ends, however it ends. False (and the
    draft marked failed, so the website offers Retry) if it couldn't."""
    if not pipeline.reserve(report_id):
        _mark_not_started(report_id)
        return False
    try:
        pipeline.start_reserved(report_id, "all", actor, on_done=on_done)
    except BaseException:
        pipeline.release(report_id)
        _mark_not_started(report_id)
        raise
    # The api's process can't see this process's run (pipeline._running):
    # it beats for as long as the run lives here, however long the chat
    # waits for it.
    pipeline.keep_beating(report_id)
    return True


def _mark_not_started(report_id: str) -> None:
    db = SessionLocal()
    try:
        db.execute(
            update(IntakeSession)
            .where(IntakeSession.report_id == report_id, IntakeSession.stage.in_(pipeline.RUNNING_STAGES))
            .values(stage="failed", error=NOT_STARTED)
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Telegram draft %s: couldn't mark the run as not started", report_id)
    finally:
        db.close()


def running(report_id: str) -> bool:
    """Whether this process's run on the draft is still going."""
    return pipeline.is_running(report_id)


def heartbeat(report_id: str) -> None:
    """While the bot's run goes on: one beat of the draft's heartbeat
    (pipeline.beat: run_heartbeat_at, and so updated_at, now) -- only while
    its stage is a running one. start()'s pipeline.keep_beating beats
    already; the chat's watcher beating too costs one write. Never raises."""
    pipeline.beat(report_id)


def outcome(report_id: str) -> Outcome:
    """The draft as the run left it, for the chat's summary: its stage (as
    this process sees it: a run here is never mistaken for one a restart
    cut off), the damage list, and the suggestions still open (second
    look, zone reads, linked parts: second_look.split_settled)."""
    from app.ai.second_look import split_settled

    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        if report is None:
            return Outcome(state="gone")
        if report.status != "intake":
            return Outcome(state="filed")
        session = db.get(IntakeSession, report_id)
        if session is None:
            return Outcome(state="gone")
        if session.stage == "finalizing":
            return Outcome(state="filed")  # being filed on the website right now
        photos = db.query(func.count(IntakePhoto.id)).filter(IntakePhoto.report_id == report_id).scalar() or 0
        data = report.data or {}
        stage = session.stage
        if stage in pipeline.RUNNING_STAGES:
            state = "running" if pipeline.is_running(report_id) else "failed"
        elif stage == "ready":
            state = "ready"
        else:
            state = "failed"
        look = data.get("second_look") if isinstance(data.get("second_look"), dict) else {}
        items = [it for it in look.get("items") or [] if isinstance(it, dict) and it.get("part")]
        open_items, _ = split_settled(items, data)
        error = session.error if state == "failed" else None
        if state == "failed" and not error:
            error = pipeline.RUN_INTERRUPTED_MESSAGE
        return Outcome(
            state=state,
            error=error,
            error_code=session.error_code if state == "failed" else None,
            photos=photos,
            read=len(session.read_photo_ids or []),
            parts=[it for it in data.get("damage_summary") or [] if isinstance(it, dict)],
            suggestions=open_items,
            vehicle=data.get("vehicle_info") if isinstance(data.get("vehicle_info"), dict) else {},
            read_notice=pipeline.read_notice(session.ai_draft) if state == "ready" else None,
            main_read_fallback=state == "ready" and pipeline.fell_back(session.ai_draft),
        )
    finally:
        db.close()


# ------------------------------------------------------ a chat-owned draft
#
# settings.telegram_chat_full_detection: the chat's report is an intake
# draft read by the pipeline above, and the chat keeps it to the end. The
# draft is the one copy of the report: the chat reads it again (view)
# before it shows it, corrects it or files it, so whatever the person did
# on the website meanwhile -- a suggestion ticked, a field changed -- is
# kept. A correction typed in the chat is made as the light path makes it
# (one drafting call: conversation/flow.build_draft's rules) and laid over
# the draft (corrected), never over what the person changed on the website
# since the chat last showed it.

CHAT_CREATED_DETAIL = "Sent from the Telegram bot for a full reading, finished in the chat"
CHAT_DISCARDED_DETAIL = "Unfinished intake (dropped in the Telegram chat)"
# Photos a light correction reads at most: the chat's own cap
# (channels/telegram.MAX_PHOTOS_PER_DRAFT).
MAX_CHAT_INPUTS = 40
# A running stage this fresh with no run in this process is the website's
# own run (Re-read pressed there: the api's process doesn't beat), never
# taken for a stopped one; one older is (a restart cut it off).
ELSEWHERE_FRESH = timedelta(minutes=15)
_LABEL_RE = re.compile(r"^P0*(\d+)$")


def chat_full_on() -> bool:
    """Whether a staff report's draft is read by the website's pipeline
    with the chat flow kept: settings.telegram_chat_full_detection, only
    while settings.telegram_full_detection (the website finishes it) is
    off."""
    return bool(getattr(settings, "telegram_chat_full_detection", False)) and not settings.telegram_full_detection


@dataclass
class ChatView:
    """A chat-owned draft as it stands (view()).

    state: "ready" (read), "running" (a run on it now: here, or the
    website's), "failed" (the last run stopped; data is what the draft
    holds), "filed" (a case now), "finalizing" (being filed right now),
    "gone" (deleted). seen: the draft's fingerprint, to tell later whether
    anyone changed it since."""
    state: str
    owner_id: Optional[str] = None
    data: dict = field(default_factory=dict)
    # [(case label, photo id, the file the AI reads)]: the photos a light
    # correction reads, in the case's order, none a person excluded.
    inputs: list = field(default_factory=list)
    suggestions: list = field(default_factory=list)  # the open second-look items
    read_notice: Optional[str] = None
    main_read_fallback: bool = False
    error: Optional[str] = None
    error_code: Optional[str] = None
    photos: int = 0
    seen: Optional[str] = None


def fingerprint(data, photo_ids) -> str:
    """The draft's data and photos, hashed: equal only when neither changed."""
    blob = json.dumps([data or {}, list(photo_ids)], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def open_suggestions(data: dict) -> list[dict]:
    """The suggestions still waiting for a person (second look, zone reads,
    linked parts: second_look.split_settled), as the website lists them."""
    from app.ai.second_look import split_settled

    look = data.get("second_look") if isinstance(data.get("second_look"), dict) else {}
    items = [it for it in look.get("items") or [] if isinstance(it, dict) and it.get("part")]
    return split_settled(items, data)[0]


def _aware(at: Optional[datetime]) -> Optional[datetime]:
    return at if at is None or at.tzinfo else at.replace(tzinfo=timezone.utc)


def _run_state(session: IntakeSession) -> str:
    if session.stage in pipeline.RUNNING_STAGES:
        if pipeline.is_live(session):
            return "running"
        began = _aware(session.stage_started_at or session.updated_at)
        if began is not None and began >= datetime.now(timezone.utc) - ELSEWHERE_FRESH:
            return "running"
        return "failed"
    return "ready" if session.stage == "ready" else "failed"


def _filing_now(session: IntakeSession) -> bool:
    return session.stage == "finalizing" and not pipeline.filing_interrupted(session)


def view(report_id: str) -> ChatView:
    """The draft as it stands now, for the chat."""
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        if report is None:
            return ChatView(state="gone")
        if report.status != "intake":
            return ChatView(state="filed", owner_id=report.owner_id)
        session = db.get(IntakeSession, report_id)
        if session is None:
            return ChatView(state="gone", owner_id=report.owner_id)
        if _filing_now(session):
            return ChatView(state="finalizing", owner_id=report.owner_id)
        photos = ordered_photos(db, report_id)
        data = copy.deepcopy(report.data) if isinstance(report.data, dict) else {}
        state = _run_state(session)
        inputs = [(photo_label(i), p.id, ai_input_path(p.path)) for i, p in enumerate(photos)
                  if not p.excluded and Path(p.path).exists()][:MAX_CHAT_INPUTS]
        return ChatView(
            state=state,
            owner_id=report.owner_id,
            data=data,
            inputs=inputs,
            suggestions=open_suggestions(data),
            read_notice=pipeline.read_notice(session.ai_draft) if state == "ready" else None,
            main_read_fallback=state == "ready" and pipeline.fell_back(session.ai_draft),
            error=(session.error or pipeline.RUN_INTERRUPTED_MESSAGE) if state == "failed" else None,
            error_code=session.error_code if state == "failed" else None,
            photos=len(photos),
            seen=fingerprint(data, [p.id for p in photos]),
        )
    finally:
        db.close()


def add_photos(report_id: str, owner_id: str, photo_paths) -> tuple[int, Optional[str]]:
    """The chat's new photos into its draft, after the ones it has (as a
    website upload stores them: store_photos), each photo once: (how many
    were added, None), or (0, why not): "gone", "filed", "finalizing", or
    the words for a full disk."""
    from app.api.intake import _remove_photo_files

    if disk_space_low():
        return 0, DISK_LOW
    kept, _ = store_photos(report_id, photo_paths)
    added: set[str] = set()
    problem: Optional[str] = None
    no_draft = False
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        session = db.get(IntakeSession, report_id)
        if report is None or session is None or report.status != "intake":
            # store_photos made the folder again: nothing of a draft is in it.
            no_draft = True
            problem = "filed" if report is not None and report.status != "intake" else "gone"
        elif report.owner_id != owner_id:
            problem = "gone"
        elif _filing_now(session):
            problem = "finalizing"
        else:
            rows = db.query(IntakePhoto.sha256, IntakePhoto.position).filter(IntakePhoto.report_id == report_id).all()
            have = {sha for sha, _ in rows}
            position = max((pos for _, pos in rows), default=-1) + 1
            for photo in kept:
                if photo["sha256"] in have or len(rows) + len(added) >= MAX_PHOTOS:
                    continue
                db.add(IntakePhoto(
                    id=photo["id"],
                    report_id=report_id,
                    position=position,
                    original_name=f"telegram-{position + 1}{photo['ext']}",
                    path=photo["path"],
                    sha256=photo["sha256"],
                    size_bytes=photo["size"],
                    taken_at_local=photo.get("taken_at_local"),
                    taken_at=photo.get("taken_at"),
                ))
                have.add(photo["sha256"])
                added.add(photo["id"])
                position += 1
            db.commit()
    except BaseException:
        db.rollback()
        added.clear()
        raise
    finally:
        db.close()
        for photo in kept:
            if photo["id"] not in added:
                _remove_photo_files(photo["path"])
        if no_draft:
            remove_intake_dir(report_id)
    return len(added), problem


def rerun(report_id: str, owner_id: str, actor: AiActor, notes: str,
          on_done: Callable[[], None] | None = None) -> bool:
    """The website's run once more on the chat's draft (pipeline mode
    "all": the new photos sorted, then every photo read; the reading is
    merged into the draft as the wizard's Re-read is: pipeline.
    merge_redraft keeps what a person changed), with the chat's words so
    far as the reporter's notes. False, nothing started, while the draft
    is being read or filed, or isn't the person's open draft any more."""
    if not pipeline.reserve(report_id):
        return False
    claimed = started = False
    try:
        now = datetime.now(timezone.utc)
        began = func.coalesce(IntakeSession.stage_started_at, IntakeSession.updated_at)
        db = SessionLocal()
        try:
            result = db.execute(
                update(IntakeSession)
                .where(
                    IntakeSession.report_id == report_id,
                    or_(
                        IntakeSession.stage.notin_(sorted(pipeline.RUNNING_STAGES | {"finalizing"})),
                        and_(IntakeSession.stage == "finalizing", began < pipeline.finalize_cutoff()),
                        and_(IntakeSession.stage.in_(sorted(pipeline.RUNNING_STAGES)), began < now - ELSEWHERE_FRESH),
                    ),
                    exists().where(Report.id == report_id, Report.owner_id == owner_id, Report.status == "intake"),
                )
                .values(stage="sorting", progress_done=0, progress_total=0, error=None, error_code=None,
                        error_by=None, stage_started_at=now, run_heartbeat_at=now, reporter_notes=notes or "")
                .execution_options(synchronize_session=False)
            )
            db.commit()
            claimed = result.rowcount == 1
        finally:
            db.close()
        if not claimed:
            return False
        pipeline.start_reserved(report_id, "all", actor, on_done=on_done)
        started = True
    finally:
        if not started:
            pipeline.release(report_id)
            if claimed:
                _mark_not_started(report_id)
    pipeline.keep_beating(report_id)
    return True


def _api_state(exc: HTTPException) -> tuple[str, Optional[str]]:
    """An api refusal as the chat's states: (state, the words for "problem")."""
    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    if exc.status_code == 404:
        return "gone", None
    if detail.startswith("This intake has already been turned into a case"):
        return "filed", None
    if "being turned into a case" in detail:
        return "finalizing", None
    if detail.startswith("Wait for"):
        return "running", None
    return "problem", detail


def _acting(report_id: str, user_id: str):
    """The linked account as the api's routes see a signed-in person, with
    the route's own edit check (auth/deps.editable_case)."""
    from app.auth.core import _current
    from app.auth.deps import editable_case

    db = SessionLocal()
    try:
        row = db.get(User, user_id)
        if row is None:
            raise HTTPException(status_code=403, detail="This account can't change this draft.")
        user = _current(row, "")
    finally:
        db.close()
    return editable_case(report_id, user=user)


def save_edit(report_id: str, user_id: str, data: dict, notes: Optional[str]) -> tuple[str, Optional[str]]:
    """The chat's corrected draft saved as the wizard's autosave saves one
    (api/intake.save_intake_data: its checks and the server's own parts --
    the suggestions, the review marks -- kept as stored), with the chat's
    words as the reporter's notes. ("saved", None), else _api_state's."""
    from app.api.intake import IntakeDataRequest, save_intake_data

    try:
        user = _acting(report_id, user_id)
        save_intake_data(report_id, IntakeDataRequest(data=data, reporter_notes=notes), user=user)
    except HTTPException as exc:  # ApiError too
        return _api_state(exc)
    return "saved", None


@dataclass
class Filed:
    """file_draft's answer. state: "filed" (by this call: data and pdf_path
    are the case's), "already" (a case before this call), "gone",
    "running", "finalizing", "problem" (problem: the words)."""
    state: str
    data: dict = field(default_factory=dict)
    pdf_path: Optional[str] = None
    problem: Optional[str] = None


def file_draft(report_id: str, user_id: str) -> Filed:
    """Files the chat's draft as the wizard's File case does (api/intake.
    finalize_intake: the daily cap, the disk, the claim, filing, the
    photos copied, the PDF), as it stands now."""
    from app.api.intake import FinalizeRequest, finalize_intake

    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        if report is None:
            return Filed(state="gone")
        if report.status != "intake":
            return Filed(state="already")
        stored = dict(report.data or {})
    finally:
        db.close()
    try:
        user = _acting(report_id, user_id)
        # The suggestions are the server's: finalize keeps them as stored.
        body = FinalizeRequest(data=SecurityIncidentDraft.model_validate(
            {k: v for k, v in stored.items() if k != "second_look"}))
        finalize_intake(report_id, body, user=user)
    except HTTPException as exc:  # ApiError too
        state, problem = _api_state(exc)
        return Filed(state="already" if state == "filed" else state, problem=problem)
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        return Filed(state="filed", data=dict(report.data or {}), pdf_path=report.pdf_path)
    finally:
        db.close()


def discard_draft(report_id: str, owner_id: str, seen: Optional[str], force: bool = False) -> bool:
    """Deletes the chat's draft when its chat report is dropped (/cancel,
    expiry) or fell back to the light path -- as DELETE /reports deletes a
    draft (reports/case_delete.delete_case_parts and a history entry) --
    only while it is still that person's Telegram draft, nothing reads or
    files it, and (unless force) nobody changed it since the chat last
    showed it (seen): a draft worked on in the website stays there.
    Whether it was deleted. A draft never filed has no part observations
    (they come from signed-off cases), so unlike DELETE /reports there is
    no learned-links purge to ask for; delete_case_parts does the rest."""
    from app.api.intake import hold_write_lock
    from app.reports.case_delete import delete_case_parts

    db = SessionLocal()
    try:
        hold_write_lock(db, report_id)
        report = db.get(Report, report_id)
        session = db.get(IntakeSession, report_id)
        if (report is None or session is None or report.status != "intake" or report.channel != CHANNEL
                or report.owner_id != owner_id or _filing_now(session) or _run_state(session) == "running"):
            db.rollback()
            return False
        if not force and (seen is None or fingerprint(
                report.data if isinstance(report.data, dict) else {},
                [p.id for p in ordered_photos(db, report_id)]) != seen):
            db.rollback()
            return False
        delete_case_parts(db, report_id)
        audit(db, db.get(User, owner_id), "deleted", report_id, detail=CHAT_DISCARDED_DETAIL)
        db.delete(report)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    logger.info("Telegram draft %s: dropped with its chat report", report_id)
    return True


# --- a light correction laid over the draft (corrected)

# The facts the drafting call writes, whole (a list as one).
_LIGHT_FIELDS = (
    "incident_datetime", "location", "weather_condition", "road_condition", "traffic_condition",
    "description", "category", "accident_type", "severity_level", "vehicle_details", "immediate_actions",
    "people_involved", "witnesses", "timeline",
)
# ... and the sections it writes field by field.
_LIGHT_SECTIONS = ("vehicle_info", "insurance_details", "police_report", "third_party_info")
# A damage item's findings a correction may change (the condition and its
# words go together; the photo and its box too).
_ITEM_FINDINGS = ("damage_type", "severity", "remarks", "ai_confidence")
# corrected(workshop=...) not given: the workshop as the sections rule has it.
KEEP = object()


def _filled(value) -> bool:
    if isinstance(value, dict):
        return any(_filled(v) for v in value.values())
    return value not in (None, "", [], False)


def _section(data: dict, key: str) -> dict:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def photo_ref(ref, ids: dict[str, str]) -> Optional[str]:
    """A light reading's photo reference ("P03": the third photo it was
    sent) as the draft keeps one ("@<photo id>", pipeline._read_into); an
    "@" one as it is; anything else, none."""
    text = str(ref or "").strip()
    if text.startswith("@"):
        return text
    match = _LABEL_RE.match(text.upper())
    photo_id = ids.get(photo_label(int(match.group(1)) - 1)) if match else None
    return f"@{photo_id}" if photo_id else None


def merged_items(current: list, new: list, ids: dict[str, str], *, drop: bool) -> list:
    """The damage list after a light correction, by flow's rules: each part
    the correction lists keeps the draft's item (its evidence, fittings,
    links, a person's check) with the correction's findings where it gives
    them -- never on an item a person checked (human_verified); a part
    only the correction lists is added; a part only the draft lists stays,
    unless the correction was about the damage (drop: flow.
    edit_mentions_damage), whose list then stands -- but a checked item
    always stays."""
    items = [it for it in current or [] if isinstance(it, dict)]
    at_key: dict = {}
    for i, item in enumerate(items):
        at_key.setdefault(item_key(item), i)
    updated: dict[int, dict] = {}
    added: list[dict] = []
    for item in new or []:
        if not isinstance(item, dict) or not item.get("part"):
            continue
        ref = photo_ref(item.get("photo_reference"), ids)
        at = at_key.get(item_key(item))
        if at is None or at in updated:
            fresh = dict(item, photo_reference=ref)
            if ref is None:
                fresh["bbox_2d"] = None
            added.append(fresh)
            continue
        merged = dict(items[at])
        if not merged.get("human_verified"):
            for name in _ITEM_FINDINGS:
                if _filled(item.get(name)):
                    merged[name] = item[name]
            if item.get("condition"):
                merged["condition"] = item["condition"]
                merged["condition_tokens"] = list(item.get("condition_tokens") or [])
            if ref:
                merged["photo_reference"] = ref
                merged["bbox_2d"] = item.get("bbox_2d")
        updated[at] = merged
    out = []
    for i, item in enumerate(items):
        if i in updated:
            out.append(updated[i])
        elif not drop or item.get("human_verified"):
            out.append(item)
    return out + added


def corrected(current: dict, base: dict, new: dict, ids: dict[str, str], *, drop: bool,
              workshop=KEEP) -> dict:
    """The draft (current) with a light correction (new: flow.build_draft's
    draft, given the draft as it stood) laid over it: a fact the
    correction gives takes the draft's place unless a person changed it on
    the website since the chat last showed the draft (base); the damage
    list by merged_items. The server's and the person's own parts (Our
    Ref, the suggestions, the marks, the annexes, sign-off) are never
    touched. workshop (INTAKE_USER_FIELDS on): the chat's workshop, set or
    cleared, unless changed on the website."""
    out = copy.deepcopy(current)
    for key in _LIGHT_FIELDS:
        if current.get(key) == base.get(key) and _filled(new.get(key)):
            out[key] = copy.deepcopy(new[key])
    for key in _LIGHT_SECTIONS:
        cur, old, fresh = _section(current, key), _section(base, key), _section(new, key)
        if not (cur or fresh):
            continue
        merged = dict(cur)
        for sub, value in fresh.items():
            if cur.get(sub) == old.get(sub) and _filled(value):
                merged[sub] = copy.deepcopy(value)
        out[key] = merged
    asked = _section(new, "cover_page").get("requested_by")
    if asked and _section(current, "cover_page").get("requested_by") == _section(base, "cover_page").get("requested_by"):
        out["cover_page"] = {**_section(current, "cover_page"), "requested_by": asked}
    if workshop is not KEEP:
        cur_ws = _section(current, "insurance_details").get("workshop_assigned")
        if cur_ws == _section(base, "insurance_details").get("workshop_assigned"):
            out["insurance_details"] = {**_section(out, "insurance_details"), "workshop_assigned": workshop}
    out["damage_summary"] = merged_items(current.get("damage_summary"), new.get("damage_summary"), ids, drop=drop)
    out["damaged_parts"] = [it["part"] for it in out["damage_summary"] if it.get("part")]
    return out
