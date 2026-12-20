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
from sqlalchemy import func, update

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
    # The website's code for a refusal it has one for (ApiError.code:
    # "draft_limit", SHARED_DRAFT_LIMIT, ...), so the chat can say why it
    # reads lightly instead.
    code: Optional[str] = None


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


# Created.code when the drafts everyone shares are at their cap (the
# website calls that one "draft_limit" too, as it does the person's own).
SHARED_DRAFT_LIMIT = "shared_draft_limit"


def _check_can_start(db, owner: User) -> None:
    """The website's checks for a new draft (api/intake.check_can_start):
    the person's open drafts ("draft_limit"), and the drafts everyone but
    admins and ticked staff share (SHARED_DRAFT_LIMIT). ApiError /
    HTTPException with the words to show."""
    from app.api.intake import check_can_start

    check_can_start(db, owner, shared_code=SHARED_DRAFT_LIMIT)


def create_draft(*, external_id: str, photo_paths, facts: dict, notes: str,
                 who: Callable[[object], tuple[Optional[User], Optional[str]]],
                 report_id: Optional[str] = None, detail: str = CREATED_DETAIL, chat: bool = False) -> Created:
    """Saves the chat's report as an intake draft owned by the linked
    person, ready for the pipeline (stage "sorting": start() follows at
    once). who(db) -> (the account, None) when this Telegram may start a
    case as it now, else (the account or None, why not) -- the bot's own
    step 8 check (channels/telegram._may_file). report_id: the id to give
    it (a chat-owned draft takes the chat's case id, so every AI run of the
    case is logged under it); None, a new one. detail: its history entry's.
    chat: a chat keeps the draft (IntakeSession.chat_seen: its reading
    starts at once, on the draft as made).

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
        code = None
        if problem is None:
            try:
                _check_can_start(db, owner)
            except HTTPException as exc:  # ApiError too: the words the website shows
                problem = str(exc.detail)
                code = getattr(exc, "code", None)
        if problem:
            db.rollback()
            remove_intake_dir(report_id)
            return Created(problem=problem, linked=owner is not None, code=code)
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
            chat_seen=CHAT_RUN if chat else None,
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
# the draft field by field (corrected): only what the person's words are
# about, never over what the person changed on the website since the chat
# last showed the draft, and never a part off the full reading's list.
#
# The chat's state lives in the bot's memory only, so a restart forgets
# it. IntakeSession.chat_seen marks a draft a chat holds (and how the chat
# left it), so the bot can find and let go of the ones no chat reaches any
# more (sweep_orphans), and the open-draft caps don't count them (api/
# limits.not_chat_held).

CHAT_CREATED_DETAIL = "Sent from the Telegram bot for a full reading, finished in the chat"
CHAT_DISCARDED_DETAIL = "Unfinished intake (dropped in the Telegram chat)"
# Photos a light correction reads at most: the chat's own cap
# (channels/telegram.MAX_PHOTOS_PER_DRAFT).
MAX_CHAT_INPUTS = 40
# A running stage this fresh with no run in this process is the website's
# own run (Re-read pressed there: the api's process doesn't beat), never
# taken for a stopped one; one older is (a restart cut it off).
ELSEWHERE_FRESH = timedelta(minutes=15)
# IntakeSession.chat_seen while a reading the chat started on an unchanged
# draft goes on (chat_run_ended puts the fingerprint back when it ends).
CHAT_RUN = "run"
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


def fingerprint(data, photos, notes: Optional[str] = "") -> str:
    """The draft as a person can change it, hashed: equal only when none of
    it changed. Not the data alone: on the website a person also excludes
    or regroups photos and types the reporter's notes, and a draft whose
    only changes are those is still their work, never deleted as unchanged
    (let_go; second review N1). photos: the draft's IntakePhoto rows."""
    marks = [[p.id, bool(p.excluded), p.kind, p.kind_source] for p in photos]
    blob = json.dumps([data or {}, marks, notes or ""], sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _fingerprint_of(db, report: Report, session: IntakeSession) -> str:
    return fingerprint(report.data if isinstance(report.data, dict) else {},
                       ordered_photos(db, report.id), session.reporter_notes)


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
            seen=fingerprint(data, photos, session.reporter_notes),
        )
    finally:
        db.close()


# --- who holds the draft (IntakeSession.chat_seen)


def _set_chat_seen(report_id: str, value: Optional[str], *, only_if: Optional[str] = None) -> None:
    """chat_seen = value on a draft a chat holds (never on one let go:
    chat_seen NULL stays NULL); only_if: only while it is that. Never
    raises: a missed mark only makes a later let-go keep the draft."""
    db = SessionLocal()
    try:
        held = IntakeSession.chat_seen.isnot(None) if only_if is None else IntakeSession.chat_seen == only_if
        db.execute(
            update(IntakeSession)
            .where(IntakeSession.report_id == report_id, held)
            .values(chat_seen=value)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Telegram draft %s: its chat mark wasn't saved (%s)", report_id, type(exc).__name__)
    finally:
        db.close()


def mark_left(report_id: str, seen: Optional[str]) -> None:
    """The chat has just shown the draft (its fingerprint seen): as it then
    stood is how the chat left it -- a let-go deletes it only while it is
    still so (let_go)."""
    if seen:
        _set_chat_seen(report_id, seen)


def chat_run_ended(report_id: str) -> None:
    """A reading the chat started on an unchanged draft has ended (the
    run's on_done, in its thread): the draft as the run left it is how the
    chat left it, so a restart before the chat shows it still finds it
    unchanged and drops it, while an edit on the website after it is kept.
    Never raises."""
    db = SessionLocal()
    try:
        from app.api.intake import hold_write_lock

        hold_write_lock(db, report_id)
        report = db.get(Report, report_id)
        session = db.get(IntakeSession, report_id)
        if report is not None and session is not None and session.chat_seen == CHAT_RUN:
            session.chat_seen = _fingerprint_of(db, report, session)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Telegram draft %s: its chat mark wasn't saved (%s)", report_id, type(exc).__name__)
    finally:
        db.close()


def release(report_id: str) -> None:
    """No chat holds the draft any more, and it stays as the person's
    website draft (it counts toward their open drafts from now): the
    Telegram was disconnected, or connected to another account."""
    _set_chat_seen(report_id, None)


def let_go(report_id: str, *, owner_id: Optional[str] = None, force: bool = False, startup: bool = False) -> str:
    """The chat lets go of its draft (/cancel, /start, expiry, a fall back
    to the light read, a restart's sweep). Deleted -- as DELETE /reports
    deletes a draft (reports/case_delete.delete_case_parts and a history
    entry) -- when force, or when nobody changed it since the chat left it
    (chat_seen); else kept as the person's website draft. A draft never
    filed has no part observations (they come from signed-off cases), so
    there is no learned-links purge to ask for.

    "dropped" (deleted), "kept" (now an ordinary website draft), "gone"
    (no such draft any more), or "running" (this process's run on it goes
    on and force wasn't given: let go when it ends). force deletes it even
    while this process's run reads it (the run stops at its next step,
    pipeline's draft_gone): a reading the person never saw. A run of the
    website's (Re-read pressed there) or a filing under way: kept.
    startup: the bot has just started, so a reading of the chat's that is
    still marked running was cut off by the restart, before anyone saw it:
    dropped."""
    from app.api.intake import hold_write_lock
    from app.reports.case_delete import delete_case_parts

    db = SessionLocal()
    try:
        hold_write_lock(db, report_id)
        report = db.get(Report, report_id)
        session = db.get(IntakeSession, report_id)
        if report is None or session is None or report.status != "intake":
            db.rollback()
            return "gone"
        here = pipeline.is_running(report_id)
        theirs = (session.stage in pipeline.RUNNING_STAGES and not here and session.run_heartbeat_at is None
                  and _run_state(session) == "running")
        if session.chat_seen is None or _filing_now(session) or theirs:
            outcome = "kept"
        elif owner_id is not None and report.owner_id != owner_id:
            outcome = "kept"  # given to someone else meanwhile: theirs now
        elif report.channel != CHANNEL:
            outcome = "kept"
        elif force:
            outcome = "dropped"
        elif here:
            db.rollback()
            return "running"
        elif session.chat_seen == CHAT_RUN:
            outcome = "dropped" if startup else "kept"
        else:
            outcome = "dropped" if _fingerprint_of(db, report, session) == session.chat_seen else "kept"
        if outcome == "dropped":
            delete_case_parts(db, report_id)
            audit(db, db.get(User, report.owner_id) if report.owner_id else None, "deleted", report_id,
                  detail=CHAT_DISCARDED_DETAIL)
            db.delete(report)
        else:
            session.chat_seen = None
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    logger.info("Telegram draft %s: let go by its chat (%s)", report_id, outcome)
    return outcome


def sweep_orphans(held=frozenset(), *, owner_id: Optional[str] = None,
                  startup: bool = False) -> list[tuple[str, str, Optional[str]]]:
    """Lets go of every draft a chat holds but no chat here reaches (held:
    the drafts this process's chats hold): at start-up, every one (a
    restart forgets every chat); before a person's new chat draft, theirs
    (owner_id). [(draft id, "dropped" or "kept", the Telegram it came
    from)], to tell each person. One that can't be let go now is left for
    the next sweep."""
    db = SessionLocal()
    try:
        query = (db.query(Report.id, Report.reporter_chat_id)
                 .join(IntakeSession, IntakeSession.report_id == Report.id)
                 .filter(IntakeSession.chat_seen.isnot(None), Report.status == "intake"))
        if owner_id is not None:
            query = query.filter(Report.owner_id == owner_id)
        rows = [(rid, chat) for rid, chat in query.all() if rid not in held]
    finally:
        db.close()
    out = []
    for report_id, chat in rows:
        try:
            outcome = let_go(report_id, owner_id=owner_id, startup=startup)
        except Exception as exc:
            logger.warning("Telegram draft %s: not let go (%s)", report_id, type(exc).__name__)
            continue
        if outcome in ("dropped", "kept"):
            out.append((report_id, outcome, chat))
    return out


# --- the shared day allowance (review M2)


def day_room(actor: AiActor) -> Optional[str]:
    """Whether today's AI allowance has room for a full reading -- about 8
    calls at production's settings (sort, main read, zone reads, linked
    parts' check), where a light read is 1, on a free tier of about 500 a
    day that the website shares: None when it has; "day_spent" when the
    actor's first key has none left for the tier model; "day_low" when
    under a quarter is left (quota_guard's LEAN tier, known only with the
    shared quota folder). Never raises: when it can't tell, there is room."""
    from app.ai import allowance, quota_guard
    from app.ai.keys import resolve_keys

    try:
        key = resolve_keys(actor)[0]
    except Exception:
        return None  # no key at all: the reading's own checks say so
    try:
        model = settings.gemini_quota_tier_model
        if allowance.spent_until(key.fingerprint, model) is not None:
            return "day_spent"
        state = quota_guard.extras_state(api_key=key.value, model=model, fingerprint=key.fingerprint)
        if state.get("known") and state.get("tier") == "LEAN":
            return "day_low"
    except Exception as exc:
        logger.warning("Telegram: today's AI allowance couldn't be read (%s)", type(exc).__name__)
    return None


# --- photos and runs


def add_photos(report_id: str, owner_id: str, photo_paths) -> tuple[list[str], Optional[str]]:
    """The chat's new photos into its draft, after the ones it has (as a
    website upload stores them: store_photos), each photo once: (the ids
    added, None), or ([], why not): "gone", "filed", "finalizing", or the
    words for a full disk. A draft unchanged since the chat left it stays
    so (chat_seen moves on with the photos the chat itself added)."""
    from app.api.intake import _remove_photo_files, hold_write_lock

    if disk_space_low():
        return [], DISK_LOW
    kept, _ = store_photos(report_id, photo_paths)
    added: list[str] = []
    problem: Optional[str] = None
    no_draft = False
    db = SessionLocal()
    try:
        hold_write_lock(db, report_id)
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
            clean = (session.chat_seen not in (None, CHAT_RUN)
                     and _fingerprint_of(db, report, session) == session.chat_seen)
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
                added.append(photo["id"])
                position += 1
            db.flush()
            if clean and added:
                session.chat_seen = _fingerprint_of(db, report, session)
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
    return added, problem


def chat_notes(stored: Optional[str], words: str, written: Optional[str] = None) -> str:
    """The reporter's notes the chat saves: its words so far (the reading
    takes them as the reporter's) -- but notes typed on the website since
    the chat last wrote them (written) are kept, the chat's new lines added
    after them (review L8)."""
    stored = stored or ""
    words = words or ""
    if not stored.strip() or stored == (written or "") or words.startswith(stored):
        return words
    have = {line.strip() for line in stored.splitlines()}
    extra = [line for line in words.splitlines() if line.strip() and line.strip() not in have]
    return stored.rstrip("\n") + ("\n" + "\n".join(extra) if extra else "")


def rerun(report_id: str, owner_id: str, actor: AiActor, notes: str,
          on_done: Callable[[], None] | None = None, *, written: Optional[str] = None) -> tuple[bool, Optional[str]]:
    """The website's run once more on the chat's draft (pipeline mode
    "all": the new photos sorted, then every photo read; the reading is
    merged into the draft as the wizard's Re-read is: pipeline.
    merge_redraft keeps what a person changed), with the chat's words so
    far as the reporter's notes (chat_notes: written, the notes the chat
    last saved). (whether it started, the notes saved): (False, None),
    nothing started, while the draft is being read or filed, or isn't the
    person's open draft any more."""
    from app.api.intake import hold_write_lock

    if not pipeline.reserve(report_id):
        return False, None
    claimed = started = False
    saved_notes: Optional[str] = None
    try:
        now = datetime.now(timezone.utc)
        db = SessionLocal()
        try:
            hold_write_lock(db, report_id)
            report = db.get(Report, report_id)
            session = db.get(IntakeSession, report_id)
            began = _aware(session.stage_started_at or session.updated_at) if session is not None else None
            free = session is not None and (
                session.stage not in pipeline.RUNNING_STAGES | {"finalizing"}
                or (session.stage == "finalizing" and began is not None
                    and began < _aware(pipeline.finalize_cutoff()))
                or (session.stage in pipeline.RUNNING_STAGES and began is not None and began < now - ELSEWHERE_FRESH)
            )
            if free and report is not None and report.owner_id == owner_id and report.status == "intake":
                saved_notes = chat_notes(session.reporter_notes, notes, written)
                # Before the chat's own notes are written: those aren't a
                # change of the person's on the website.
                if (session.chat_seen not in (None, CHAT_RUN)
                        and _fingerprint_of(db, report, session) == session.chat_seen):
                    session.chat_seen = CHAT_RUN
                session.stage = "sorting"
                session.progress_done = session.progress_total = 0
                session.error = session.error_code = session.error_by = None
                session.stage_started_at = session.run_heartbeat_at = now
                session.reporter_notes = saved_notes
                claimed = True
            db.commit()
        finally:
            db.close()
        if not claimed:
            return False, None
        pipeline.start_reserved(report_id, "all", actor, on_done=_after_chat_run(report_id, on_done))
        started = True
    finally:
        if not started:
            pipeline.release(report_id)
            if claimed:
                _mark_not_started(report_id)
    pipeline.keep_beating(report_id)
    return True, saved_notes


def _after_chat_run(report_id: str, on_done: Callable[[], None] | None) -> Callable[[], None]:
    """on_done for a run the chat started: chat_run_ended first (the run's
    thread, before its last stage is written), then the caller's."""
    def done() -> None:
        try:
            chat_run_ended(report_id)
        finally:
            if on_done is not None:
                on_done()
    return done


def start_chat_run(report_id: str, actor: AiActor, on_done: Callable[[], None] | None = None) -> bool:
    """start() for a chat-owned draft's first reading."""
    return start(report_id, actor, _after_chat_run(report_id, on_done))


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


def save_edit(report_id: str, user_id: str, change: Callable[[dict], dict], words: str,
              written: Optional[str] = None) -> tuple[str, Optional[str], Optional[str]]:
    """The chat's change saved as the wizard's autosave saves a draft
    (api/intake.save_draft: its checks and the server's own parts -- the
    suggestions, the review marks -- kept as stored). change(the draft's
    data as stored) -> the data to save: called under the save's write
    lock with the stored copy, so an edit made on the website while the
    chat's AI call ran is kept (review M4). The chat's words go into the
    reporter's notes (chat_notes). ("saved", None, the notes saved), else
    _api_state's (state, problem, None)."""
    from app.api.intake import IntakeDataRequest, save_draft

    saved: dict = {}

    def rebase(stored: dict, stored_notes: str) -> tuple[dict, str]:
        saved["notes"] = chat_notes(stored_notes, words, written)
        return change(stored), saved["notes"]

    try:
        user = _acting(report_id, user_id)
        save_draft(report_id, IntakeDataRequest(data={}, reporter_notes=words), user, rebase=rebase)
    except HTTPException as exc:  # ApiError too
        state, problem = _api_state(exc)
        return state, problem, None
    return "saved", None, saved.get("notes")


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
    file_intake: the daily cap, the disk, the claim, filing, the photos
    copied, the PDF -- waiting for a Chromium slot as the light path's
    filing does, renderer.BOT_RENDER_SLOT_WAIT_SECONDS), as it stands now.
    Never while a run reads it -- the website's too, which this process
    can't see beating (review L3)."""
    from app.api.intake import FinalizeRequest, file_intake
    from app.rendering.renderer import BOT_RENDER_SLOT_WAIT_SECONDS

    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        if report is None:
            return Filed(state="gone")
        if report.status != "intake":
            return Filed(state="already")
        session = db.get(IntakeSession, report_id)
        if session is None:
            return Filed(state="gone")
        if session.stage in pipeline.RUNNING_STAGES and _run_state(session) == "running":
            return Filed(state="running")
        stored = dict(report.data or {})
    finally:
        db.close()
    try:
        user = _acting(report_id, user_id)
        # The suggestions are the server's: finalize keeps them as stored.
        body = FinalizeRequest(data=SecurityIncidentDraft.model_validate(
            {k: v for k, v in stored.items() if k != "second_look"}))
        file_intake(report_id, body, user, slot_wait=BOT_RENDER_SLOT_WAIT_SECONDS)
    except HTTPException as exc:  # ApiError too
        state, problem = _api_state(exc)
        return Filed(state="already" if state == "filed" else state, problem=problem)
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        return Filed(state="filed", data=dict(report.data or {}), pdf_path=report.pdf_path)
    finally:
        db.close()


# --- a tap, laid over the draft at once (no AI call: review H1)


def place_side(data: dict, side: str, end: Optional[str] = None) -> tuple[dict, list[str]]:
    """A side tap ("Left" / "Right", and the front or rear end a tap
    before it said) on the draft's damage list: each "(side undetermined)"
    part nobody checked is put on that side where the name exists
    (taxonomy.sided_part: doors aren't placed, a wheel needs its end), its
    evidence kept; every other part stays as it is. (the data, the parts
    placed)."""
    from app.reports.taxonomy import sided_part

    out = copy.deepcopy(data)
    items = [it for it in out.get("damage_summary") or [] if isinstance(it, dict)]
    listed = {str(it.get("part") or "") for it in items}
    placed = []
    for item in items:
        part = str(item.get("part") or "")
        if item.get("human_verified"):
            continue
        name = sided_part(part, side, end)
        if name is None or name in listed:
            continue
        item["part"] = name
        listed.add(name)
        placed.append(name)
    out["damage_summary"] = items
    out["damaged_parts"] = [it["part"] for it in items if it.get("part")]
    return out, placed


def set_fact(data: dict, section: str, key: str, value: str) -> dict:
    """A tap's fact (the insurer, the car type) into its section."""
    out = copy.deepcopy(data)
    out[section] = {**_section(out, section), key: value}
    return out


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

# What a person's words must be about for the light read's value of a fact
# to replace the full reading's (review M3: the light model re-reads every
# fact on each call, so a time-only correction used to replace the make and
# the description too). Plain words, lower case.
_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
_DAYS = "mon|tue|wed|thu|fri|sat|sun"
_TOPICS = {
    "incident_datetime": rf"\b(time|date|when|today|yesterday|tonight|morning|afternoon|evening|night|noon|midnight|"
                         rf"o'?clock|am|pm|({_MONTHS})[a-z]*|({_DAYS})[a-z]*day)\b|\d{{1,2}}[:.]\d{{2}}|"
                         r"\d{1,2}\s*(am|pm)\b|\d{1,2}/\d{1,2}",
    "location": r"\b(location|place|where|address|road|street|jalan|jln|lorong|lebuh|highway|expressway|"
                r"car ?park|parking|junction|roundabout|toll|mall|station|plaza|taman|near|outside|opposite)\b",
    "weather_condition": r"\b(weather|rain|raining|rainy|wet|dry|sunny|clear|storm|fog|foggy|haze|hazy|cloudy)\b",
    "road_condition": r"\b(road (was|is)|road condition|wet|dry|slippery|pothole|gravel|surface|flooded)\b",
    "traffic_condition": r"\b(traffic|jam|congest\w*|heavy|light|quiet|busy)\b",
    "severity_level": r"\b(severity|minor|major|severe|serious|moderate|total loss|write[- ]?off)\b",
    "accident_type": r"\b(rear[- ]?end\w*|head[- ]?on|side ?swipe|t[- ]?bone\w*|revers\w*|hit and run|"
                     r"single[- ]vehicle|multi[- ]vehicle|vandal\w*|flood\w*|theft|stolen|fire)\b",
    "vehicle_details": r"\b(vehicle|make|model|colou?r|year|plate|registration|chassis|vin|engine)\b",
    "immediate_actions": r"\b(tow\w*|police|called|reported|ambulance|action)\b",
    "people_involved": r"\b(driver|passenger|injur\w*|hurt|person|people|owner)\b",
    "witnesses": r"\bwitness\w*\b",
}
_SECTION_TOPICS = {
    "vehicle_info": r"\b(vehicle|car|make|model|colou?r|year|plate|registration|chassis|vin|body|suv|sedan|"
                    r"hatch\w*|mpv|van|pickup|wagon|coupe)\b",
    "insurance_details": r"\b(insur\w*|policy|claim|workshop|cover\w*|own damage|third party|od|tp)\b",
    "police_report": r"\b(police|report (no|number)|ipd|balai)\b",
    "third_party_info": r"\b(third party|other (car|driver|vehicle|party)|tp)\b",
}
# Words that say what happened: the description is rewritten only for
# them -- "nothing else to add" or a part's condition never rewrites it.
_NARRATIVE = re.compile(
    r"\b(happen\w*|hit|crash\w*|collid\w*|bump(ed|s|ing)?|scrap(e|ed|ing)|knock\w*|revers\w*|rear[- ]?end\w*|accident|"
    r"swerv\w*|skid\w*|drove|driv\w*|parked|overtak\w*|brak\w*|stopp\w*|turn\w*|cut in|ran|red light|"
    r"description|story)\b")
_SIDE_WORDS = re.compile(r"\b(left|right|lh|rh|driver'?s?|passenger'?s?|near ?side|off ?side)\b")
# Words in a part's name that place it rather than name it.
_PLACE_WORDS = {"left", "right", "front", "rear", "side", "undetermined", "lh", "rh", "upper", "lower",
                "inner", "outer", "assy", "assembly", "other", "not", "listed"}
_STOP = {"the", "and", "was", "were", "with", "for", "not", "but", "that", "this", "from", "its", "has", "had"}


def _tokens(text) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text or "").lower()))


def _value_tokens(value) -> set[str]:
    """The words of a value: its text, a list's items, a dict's values --
    never a dict's keys, which are the draft's own field names ("name",
    "contact", "time"), not anything the AI read (second review N5)."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return set().union(*(_value_tokens(v) for v in value))
    return _tokens(value)


def _value_named(value, words: str) -> bool:
    """Whether the words carry the value itself: a distinctive word of it
    ("Toyota" in "it's a toyota, not a honda")."""
    said = _tokens(words)
    return any(len(t) >= 3 and t not in _STOP and t in said for t in _value_tokens(value))


def _part_words(part: str) -> set[str]:
    """The words that name a part, not place it: "Left Front Fender" ->
    {"fender"}; "Rear Bumper" -> {"bumper"}."""
    from app.reports.taxonomy import split_side

    base, _ = split_side(str(part or ""))
    return {t for t in _tokens(base) if t not in _PLACE_WORDS and not t.isdigit()}


def _names_part(words: str, item: dict) -> bool:
    """Whether the words name this part (each word of its name, a plural
    too: "bumpers", "lamps")."""
    from app.reports.taxonomy import other_part_name

    need = _part_words(other_part_name(item) or item.get("part"))
    if not need:
        return False
    said = _tokens(words)
    return all(any(w == t or w == t + "s" or w == t + "es" for w in said) for t in need)


def _touches(key: str, words: str, value) -> bool:
    topic = _TOPICS.get(key)
    if topic and re.search(topic, words):
        return True
    # A list (the people, the witnesses, the timeline) is the light read's
    # guess as a whole: replaced only for words about its own topic, never
    # for a word one of its entries happens to share ("the accident was at
    # 17:30" and a timeline entry about the accident; second review N5).
    return key != "description" and not isinstance(value, list) and _value_named(value, words)


def _about_description(words: str) -> bool:
    """Words that tell what happened rewrite the description: narrative
    words, in a sentence of its own ("a van reversed into us while we were
    parked at the mall") or about no other fact -- not a short fix of one
    ("the accident was at 17:30, not 16:45" is about the time)."""
    if not _NARRATIVE.search(words):
        return False
    return len(words.split()) >= 8 or not any(re.search(t, words) for t in _TOPICS.values())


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


def merged_items(current: list, base: list, new: list, ids: dict[str, str], *, words: str = "",
                 new_photos=frozenset()) -> tuple[list, list[str]]:
    """The damage list after a light correction. The full reading's list is
    the one that counts (review H1): no part on it is ever taken off by a
    correction -- the light read is one call that sees less, and a part
    silently gone from the printed list is worse than one too many, which
    the person can take off in Carlink (the chat says so: the second
    answer). A part both list takes the light read's findings only where
    the words name that part, never on one a person checked
    (human_verified) or changed on the website since the chat showed it
    (base). A part only the light read lists is added only when the words
    name it, or it was seen on a photo this correction brought (new_photos:
    their ids); and when its "(side undetermined)" twin is listed and the
    words name that part and give a side, that item is put on the side
    instead (its evidence kept). (the list, the parts the words named that the light read left
    out: kept, as above)."""
    from app.reports.taxonomy import UNDETERMINED_SUFFIX, unsided_part

    items = [dict(it) for it in current or [] if isinstance(it, dict)]
    at_key: dict = {}
    for i, item in enumerate(items):
        at_key.setdefault(item_key(item), i)
    before = {}
    for item in base or []:
        if isinstance(item, dict):
            before.setdefault(item_key(item), item)
    matched: set[int] = set()
    added: list[dict] = []
    for item in new or []:
        if not isinstance(item, dict) or not item.get("part"):
            continue
        ref = photo_ref(item.get("photo_reference"), ids)
        at = at_key.get(item_key(item))
        if at is None:
            twin = unsided_part(str(item["part"]))
            twin_at = at_key.get(item_key({"part": twin})) if twin and twin != item["part"] else None
            if (twin_at is not None and twin_at not in matched and _SIDE_WORDS.search(words)
                    and _names_part(words, items[twin_at])
                    and str(items[twin_at].get("part", "")).endswith(UNDETERMINED_SUFFIX)
                    and not items[twin_at].get("human_verified")):
                items[twin_at]["part"] = item["part"]
                matched.add(twin_at)
                continue
            named = _names_part(words, item)
            seen_new = bool(ref) and ref[1:] in new_photos
            if named or seen_new:
                fresh = dict(item, photo_reference=ref)
                if ref is None:
                    fresh["bbox_2d"] = None
                added.append(fresh)
            continue
        if at in matched:
            continue
        matched.add(at)
        mine = items[at]
        if mine.get("human_verified") or not _names_part(words, mine):
            continue
        was = before.get(item_key(mine)) or {}
        for name in _ITEM_FINDINGS:
            if _filled(item.get(name)) and mine.get(name) == was.get(name):
                mine[name] = item[name]
        if item.get("condition") and mine.get("condition") == was.get("condition"):
            mine["condition"] = item["condition"]
            mine["condition_tokens"] = list(item.get("condition_tokens") or [])
        if ref and mine.get("photo_reference") == was.get("photo_reference"):
            mine["photo_reference"] = ref
            mine["bbox_2d"] = item.get("bbox_2d")
    kept = [str(items[i].get("part")) for i in range(len(items))
            if i not in matched and _names_part(words, items[i])]
    listed = {item_key(it) for it in items}
    out = items + [it for it in added if item_key(it) not in listed]
    return out, kept


def corrected(current: dict, base: dict, new: dict, ids: dict[str, str], *, words: str = "",
              previous: Optional[dict] = None, new_photos=frozenset(), workshop=KEEP) -> tuple[dict, list[str]]:
    """The draft (current: as stored now) with a light correction (new:
    flow.build_draft's draft, given the draft as it stood) laid over it,
    field by field (review M3). A fact takes the light read's value only
    when nobody changed it on the website since the chat last showed the
    draft (base), the value is new, and the person's words are about it
    (_TOPICS, or the value itself in the words) -- and, over a value the
    draft has, when the chat made a light read before (previous), only if
    this one says something else than that one did: the light read's
    standing view isn't a correction. A fact the full reading left empty
    stays empty unless the words are about it: the light read's own guess
    there would be counted at sign-off as one a person filled in (reports/
    accuracy._fields; second review N5). The damage list by merged_items. The
    server's and the person's own parts (Our Ref, the suggestions, the
    marks, the annexes, sign-off) are never touched. workshop
    (INTAKE_USER_FIELDS on): the chat's workshop, set or cleared, unless
    changed on the website. (the data, the parts kept though the words
    named them: merged_items)."""
    words = (words or "").lower()
    out = copy.deepcopy(current)
    prev = previous or {}

    def take(cur, old, value, key, touched) -> bool:
        if cur != old or not _filled(value) or value == cur or not touched:
            return False
        return not _filled(cur) or previous is None or value != prev.get(key)

    for key in _LIGHT_FIELDS:
        value = new.get(key)
        touched = _about_description(words) if key == "description" else _touches(key, words, value)
        if take(current.get(key), base.get(key), value, key, touched):
            out[key] = copy.deepcopy(value)
    for key in _LIGHT_SECTIONS:
        cur, old, fresh = _section(current, key), _section(base, key), _section(new, key)
        if not (cur or fresh):
            continue
        merged = dict(cur)
        topic = bool(re.search(_SECTION_TOPICS[key], words))
        prev_section = _section(prev, key)
        for sub, value in fresh.items():
            touched = _value_named(value, words) or (topic and _value_named(sub.replace("_", " "), words))
            if cur.get(sub) == old.get(sub) and _filled(value) and value != cur.get(sub) and touched and (
                    not _filled(cur.get(sub)) or previous is None or value != prev_section.get(sub)):
                if key == "police_report" and sub == "reported_to_police" and cur.get("said_no") != old.get("said_no"):
                    # A person's "No" since (c9: false with said_no, schema.
                    # PoliceReportDetails) is theirs: the AI's answer never
                    # replaces it, as a changed value never is.
                    continue
                merged[sub] = copy.deepcopy(value)
                if key == "police_report" and sub == "reported_to_police" and value is True:
                    merged.pop("said_no", None)  # a Yes is no longer a No
        out[key] = merged
    asked = _section(new, "cover_page").get("requested_by")
    cur_asked = _section(current, "cover_page").get("requested_by")
    if (asked and asked != cur_asked and cur_asked == _section(base, "cover_page").get("requested_by")
            and (not cur_asked or "request" in words or _value_named(asked, words))):
        out["cover_page"] = {**_section(current, "cover_page"), "requested_by": asked}
    if workshop is not KEEP:
        cur_ws = _section(current, "insurance_details").get("workshop_assigned")
        if cur_ws == _section(base, "insurance_details").get("workshop_assigned"):
            out["insurance_details"] = {**_section(out, "insurance_details"), "workshop_assigned": workshop}
    out["damage_summary"], kept = merged_items(current.get("damage_summary"), base.get("damage_summary"),
                                               new.get("damage_summary"), ids, words=words, new_photos=new_photos)
    out["damaged_parts"] = [it["part"] for it in out["damage_summary"] if it.get("part")]
    return out, kept
