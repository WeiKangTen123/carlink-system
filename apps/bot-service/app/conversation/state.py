"""In-memory conversation session store, keyed by channel-qualified chat id.

In-memory is a deliberate Phase 0 simplification: it's enough for a single
bot process handling a demo's worth of concurrent conversations, and avoids
standing up Redis before there's a real reason to. docs/proposal.md section D
already calls out Redis-backed session state as the Phase 1 upgrade, needed
once this runs as more than one worker.
"""
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from app.reports.schema import SecurityIncidentDraft


class Stage(str, Enum):
    AWAITING_PHOTOS = "awaiting_photos"
    AWAITING_CONFIRMATION = "awaiting_confirmation"


class PublicStep(str, Enum):
    """Where a public report form is (channels/telegram_public.py): steps
    1-6, then the review and its edit menu."""
    NAME = "name"
    ROLE = "role"
    PHONE = "phone"
    PLATE = "plate"
    WHEN_WHERE = "when_where"
    WHAT = "what"
    PHOTOS = "photos"
    REVIEW = "review"
    EDIT_MENU = "edit_menu"


@dataclass
class PublicForm:
    """A report from someone with no Carlink account, being filled in. Made
    at consent (nothing is kept before it), in memory only: its photos are
    the session's photo_paths (tg-<uuid> temp files), and nothing goes into
    the database until Submit (intake/public.save_submission).

    nonce ties a button tap to this form (pub:<nonce>:<action>[:rev]); rev
    goes up with every change, so a Submit on an older review shows the
    review again instead of sending."""
    nonce: str
    consent_at: datetime
    step: PublicStep = PublicStep.NAME
    rev: int = 0
    name: Optional[str] = None
    role: Optional[str] = None  # a key of intake/public.ROLES
    phone: Optional[str] = None  # E.164, from a contact shared from this Telegram
    plate: Optional[str] = None
    plate_unknown: bool = False
    when_where: Optional[str] = None
    statement: str = ""
    # Telegram file_unique_ids of the kept photos (a repeat isn't fetched
    # again), and their bytes together (MAX_REPORT_BYTES, and the bot's cap
    # on all public temp files).
    photo_ids: list[str] = field(default_factory=list)
    photo_bytes: int = 0
    photo_count_sent: int = 0  # photos sent after consent, kept or not
    forwarded_count: int = 0
    editing: bool = False  # back to the review once this step is answered
    submitting: bool = False  # claimed by the first Submit tap
    # The album's "Got N photos" reply, sent 2 s after the last photo, and
    # what to add to it (a photo refused for its size, the cap...).
    ack_task: Any = None
    ack_notes: list[str] = field(default_factory=list)


@dataclass
class PlateCheck:
    """settings.telegram_plate_check on (M4): a staff Telegram chat's plate
    check (conversation/flow.check_plate), across its drafts. Plates by key
    (flow._check_key: letters and digits, lower case, O as 0 and I as 1),
    the plate read never shown.

    reads: the plates the AI read off the photos for the car, on any draft
    of this chat -- not a read that gave back the plate it was told on
    that draft, nor one the draft took from the reporter's words, nor, on
    a draft it was told the plate, any plate the reporter gave before
    (review of #128 rounds 1 and 2: those are the reporter's own plates,
    not the photos'). given: every plate the reporter's plate has held.
    asked / confirmed: the plates given (keys) asked about once, and the
    ones a "Yes, it's right" answered (a plate typed in answer to "Fix the
    plate" is both: trial 20 Dec 2026; with F4 on, so is a plate the
    reporter's typed words give after the question about a plate the
    photos differed from: trial 23 Dec 2026, flow._words_answer) -- per
    plate given, not per plate
    read (review M3: the question never names the read, so a new misread
    asks nothing new). The live question: its token (round, in its
    buttons), the plate given it asked about (asked_for, a key; asked_plate,
    as the question showed it), its message (asked_in: chat id and message
    id, to edit it in place after a typed answer), its answer ("y" Yes,
    "f" Fix the plate; None: open), and whether it is the bot's latest
    question (latest: no draft summary or list question sent after it --
    only then is a typed "yes" or "no" its answer, review R2-M1).
    fix_waiting: after "Fix the plate", a message with one plate in it is
    taken as the typed plate (flow.plate_typed); fix_reminded: the chat
    said once how to send it, and waits one message more."""
    reads: set = field(default_factory=set)
    given: set = field(default_factory=set)
    asked: set = field(default_factory=set)
    confirmed: set = field(default_factory=set)
    round: str = ""
    asked_for: str = ""
    asked_plate: str = ""
    asked_in: Optional[tuple] = None
    answer: Optional[str] = None
    latest: bool = False
    fix_waiting: bool = False
    fix_reminded: bool = False


@dataclass
class Session:
    stage: Stage = Stage.AWAITING_PHOTOS
    photo_paths: list[str] = field(default_factory=list)
    description: str = ""
    pending_edits: list[str] = field(default_factory=list)
    draft: Optional[SecurityIncidentDraft] = None
    # The AI's own reading behind `draft` (flow.DraftResult.ai_draft):
    # filed as Report.ai_draft, never the merged draft.
    ai_draft: Optional[dict] = None
    # Fields the reporter fills in via the template (flow.build_template_prompt /
    # parse_template_reply) -- kept separate from the AI-derived fields
    # (category, damaged_parts, severity_level, ...) so user-stated ground
    # truth always wins over anything the AI infers.
    template_sent: bool = False
    location: Optional[str] = None
    incident_datetime: Optional[str] = None
    vehicle_plate: Optional[str] = None
    damaged_side: Optional[str] = None
    insurer_name: Optional[str] = None
    workshop_name: Optional[str] = None
    vehicle_body_type: Optional[str] = None
    # The cover page's facts the template asks (2026-11-04): who asked for
    # the report and the type of claim. The reporter's own name, role and
    # contact and "reported to authorities" are no longer asked: the
    # report never printed them.
    claim_type: Optional[str] = None
    requested_by: Optional[str] = None
    clarifying_field: Optional[str] = None
    # How many of pending_edits came before the typed details above took
    # effect (the template, or the first draft's words): a photo caption
    # sent before them can't correct them, so they win outright until the
    # reporter types something after them (flow.build_draft).
    edits_before_details: int = 0
    # In review, a photo caption with template labels ("Workshop: ...") pins
    # only the fields it carries: field (as above: "vehicle_plate",
    # "location"...) -> how many of pending_edits came before it. That
    # field's value wins until the reporter types something after it; the
    # others keep their corrections (flow.pin_caption_details).
    typed_pins: dict = field(default_factory=dict)
    # Which of pending_edits are such a caption's fields put into the words
    # (flow.pin_caption_details): not words about the damage.
    labelled_edits: set = field(default_factory=set)
    # Telegram (staff), settings.telegram_plate_from_words on (F4): which of
    # pending_edits are a caption taken as words (a photo's without template
    # labels, an image file's) -- never the reporter's typed plate for the
    # plate check (flow.words_plate_taken, review of #139 L1).
    caption_edits: set = field(default_factory=set)
    # Telegram (channels/telegram.py): set while a Confirm is being saved, so
    # a second tap saves nothing; and when the chat was last active, so a
    # draft left for over a day expires instead of being confirmed after the
    # api's cleanup has deleted its photos.
    finalizing: bool = False
    last_active: float = field(default_factory=time.monotonic)
    # Telegram (staff): the file that says this chat has a report open, so
    # the chat is told after a restart forgets it (channels/tg_common.
    # _mark_open, QA-G2-4); deleted with the report's photos. And the photo
    # name it was written with: it is deleted only while it still says that.
    open_marker: Optional[str] = None
    open_marker_photo: Optional[str] = None
    # Telegram: the Carlink account the draft is being filed as. A draft
    # started for one account is thrown away, not filed, once the Telegram
    # is connected to another.
    carlink_user_id: Optional[str] = None
    # Telegram (staff): an album's one "Got N photos" reply -- on a draft
    # under review, its "Photos added" and its one redraft -- waiting for
    # the album's last photo (channels/telegram._album_ack_later).
    album_ack: Any = None
    # Telegram (staff): image files of a batch replaced by a smaller copy
    # and not said yet: the next "Got N photos" / "added" says how many.
    album_resized: int = 0
    # Telegram (staff): an album was added to the draft under review and no
    # redraft has had its photos yet (its timer still waiting, or its
    # redraft failed or couldn't run). A Confirm makes that redraft first;
    # any redraft that updates the draft clears it.
    album_redraft_owed: bool = False
    # How many of photo_paths and pending_edits the draft under review was
    # made from (flow.build_draft): a redraft's new photos and new words are
    # the ones after them. damage_taken_out: the parts (prefill.item_key) a
    # redraft for the reporter's damage words took off the list, kept off
    # when photos are added later (flow._carry_over_damage).
    drafted_photos: int = 0
    drafted_edits: int = 0
    damage_taken_out: set = field(default_factory=set)
    # damage_gone: the parts (item_key) that were on the list and went after
    # the reporter's words, however; never re-added from new photos, only by
    # words (flow.build_draft).
    damage_gone: set = field(default_factory=set)
    # The parts (item_key) the draft under review kept though the reporter's
    # words firmly said they're out (flow._removal_asks): Telegram asks
    # "Take ... off the list?" about each. return_asks: the parts a tap took
    # off that new words seem to put back: asked "Put ... back on the
    # list?", after those (PR #122 round 4 H1). removal_answers: question
    # index -> "y" (taken off), "n" (kept), "u" (taken off, then Undo), "b"
    # (put back) or "k" (left off); none yet: open. removal_round: this
    # draft's token, in each question's buttons, so a tap on an earlier
    # draft's question changes nothing. asks_cut: the words asked about more
    # parts than the 3 questions hold (flow.MAX_REMOVAL_ASKS); Telegram
    # tells the reporter to send the rest again (small batch 11).
    removal_asks: list = field(default_factory=list)
    return_asks: list = field(default_factory=list)
    asks_cut: bool = False
    removal_answers: dict = field(default_factory=dict)
    removal_round: str = ""
    # Telegram: each question's message (index -> (chat_id, message_id)),
    # so a typed Yes or No to the one open question edits it in place, as a
    # tap does (channels/telegram._list_text, QA-G2-3).
    removal_asked_in: dict = field(default_factory=dict)
    # Telegram: the message with the draft's summary and Confirm keyboard
    # (chat_id, message_id) and its "New from your photos" parts (new), so
    # a tap that changes the list edits it in place (round 4 L1).
    summary_message: dict = field(default_factory=dict)
    # The parts (item_key) a Yes took off, each with the item as it was, its
    # place in the list and the overall severity before (flow.take_off):
    # words put one back only firmly, and Undo (flow.put_back) restores it.
    removed_by_tap: dict = field(default_factory=dict)
    # settings.telegram_story_clean on (F5): the plates the reporter's words
    # replaced, and the plates the AI read for the car (flow.build_draft):
    # this car's under another value, so the draft's story names the
    # reporter's plate in their place (flow._story_for).
    replaced_plates: set = field(default_factory=set)
    read_plates: set = field(default_factory=set)
    # Telegram (staff), settings.telegram_plate_check on (M4): the plate
    # given against the plate the AI read (PlateCheck, flow.check_plate).
    # Unused while it is off.
    plate_check: PlateCheck = field(default_factory=PlateCheck)
    # Telegram (staff), settings.telegram_chat_full_detection on: the
    # website draft behind this chat's report (its id is the case's), which
    # the website's pipeline reads (intake/telegram_bridge.py "chat-owned
    # drafts"); how many of photo_paths it holds (those after are new);
    # the form as the chat last showed it (full_base) and its fingerprint
    # (full_seen), so a website edit since is kept and a draft nobody
    # touched there is deleted with the chat's; whether a re-run ended
    # unseen; and full_fallback once the full reading failed for this case
    # (today's light path for the rest of it). All unused while it is off.
    full_draft_id: Optional[str] = None
    full_photos: int = 0
    full_base: Optional[dict] = None
    full_seen: Optional[str] = None
    full_unseen: bool = False
    full_fallback: bool = False
    # ... the background task waiting for its reading (none while nothing
    # reads it: the chat lock isn't held meanwhile, review M5); how many
    # more full readings new photos had (capped, review M2); the last light
    # correction's draft (a fact it says again isn't a correction, M3); how
    # many of pending_edits a correction has used (the next one's words are
    # the ones after); and the reporter's notes the chat last saved (L8).
    full_watch: Any = None
    full_reruns: int = 0
    full_light: Optional[dict] = None
    full_edits: int = 0
    full_notes: Optional[str] = None
    # ... and the photos (ids) the last more photos added to the draft.
    full_new: list = field(default_factory=list)
    # Telegram, someone with no account (P6): their public report form,
    # from consent until Submit, cancel or 24 hours idle. Its photos are
    # photo_paths above; it never has a staff draft beside it.
    public: Optional[PublicForm] = None


_sessions: dict[str, Session] = {}


def get_session(chat_id: str) -> Session:
    return _sessions.setdefault(chat_id, Session())


def find_session(chat_id: str) -> Optional[Session]:
    """The chat's session if it has one, without starting one."""
    return _sessions.get(chat_id)


def reset_session(chat_id: str) -> Session:
    session = Session()
    _sessions[chat_id] = session
    return session


def drop_session(chat_id: str) -> Optional[Session]:
    """Forgets the chat's session, leaving none behind (Telegram, for a chat
    that isn't connected to an account). Returns it, for its temp files."""
    return _sessions.pop(chat_id, None)


def full_drafts() -> set[str]:
    """The intake drafts the chats here hold (Telegram, settings.
    telegram_chat_full_detection): any other draft marked held by a chat
    is one a restart left (intake/telegram_bridge.sweep_orphans)."""
    return {s.full_draft_id for s in list(_sessions.values()) if getattr(s, "full_draft_id", None)}


def public_sessions() -> list[tuple[str, Session]]:
    """(chat id, session) of every chat with a public report form open
    (Telegram: the bot's caps on open forms and their temp files)."""
    return [(chat_id, s) for chat_id, s in list(_sessions.items()) if s.public is not None]
