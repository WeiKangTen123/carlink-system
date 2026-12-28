"""Telegram adapter. Runs in polling mode -- no public URL/webhook needed,
which is what makes it the fastest channel to stand up (see docs/proposal.md
section B). Get a token from @BotFather, put it in .env, and this runs.

Staff file cases here from a Telegram connected to an active Carlink
account (app/auth/chat_links.py: Settings > My Telegram, confirmed on both
sides). Anyone else can send a public report (P6: channels/
telegram_public.py), which lands in the dashboard's inbox; no AI runs and
no PDF is made for them here. Only in a private chat. Every update goes
through the same checks, in this order:

  1. Private chats only. A group gets "I only work in a private chat" at
     most once an hour, and nothing from it is kept (_private_only).
  2. The gate, before the lock (review H1: PTB holds one of its
     concurrent_updates slots while a handler waits for the chat lock, so
     a stranger's flood could stall staff): a token bucket per Telegram
     user (burst BURST, BURST_LINKED for staff, refilled REFILL_PER_SECOND),
     at most CHAT_IN_FLIGHT updates in flight per chat, then an early look
     at linked_user(), and for someone not connected at most
     PUBLIC_CHAT_IN_FLIGHT updates in flight per chat and PUBLIC_IN_FLIGHT
     from everyone. Over a limit the update is dropped; "please slow down"
     at most every 10 minutes, within the public reply budget. The early
     answer only picks these limits and budgets (_seen).
  3. The chat's lock, held by every handler (_lock_for), then linked_user()
     read again under it (_who: once per update), as before P6: an update
     can wait there a long time, and a link made or ended meanwhile counts.
  4. The linking commands, which need no link: /start link-CODE (the deep
     link from Settings), /link CODE, a bare code (strict, and only with no
     draft or public form open: _handle_text), the [Yes, that's me]/
     [Cancel] taps, /unlink, /whoami and /help. Every answer to someone not
     connected comes out of the public reply budget (_tell), and their
     /whoami, /link and /unlink are answered at most every 5 seconds
     (_too_soon), a code notice that changes nothing at most every minute.
  4b. Nobody linked -> telegram_public, which never reaches steps 5-8.
  5. A draft started for another account is thrown away, and so is a
     public form from before this Telegram was connected, with its photos
     (_current_session).
  6. A draft's first photo: the photo cap, the disk guard, then AI on for
     this person (ensure_ai_ready); every photo: the dashboard's hourly
     photo budget for unvetted accounts; and only then the download.
  7. Drafting on this person's AI (Linked.actor), one request at a time
     for unvetted accounts, as on the dashboard; the summary starts
     "Filing as Name". With settings.telegram_full_detection (contract
     10), the report becomes a website intake draft instead and the
     website's pipeline reads it (_detect_and_reply); it is filed there.
  8. Confirm, under the lock with the finalizing flag: the case row takes
     SQLite's write lock, then the link and the daily case cap are checked
     again in that transaction, and the case is saved as theirs. The chat
     gets its link -- not the PDF, which stays behind sign-in (agent6 D8) --
     unless settings.telegram_pdf_in_chat is on (owner, 4 Dec 2026): then
     "Your report is ready" with [Get PDF here] [Open in Carlink], and the
     PDF comes on a tap, after tg_pdf's checks at tap time. /myreports (on
     only) lists the account's last cases the same way.

"Unvetted": no admin role and none of the three ticks, a fresh self-signup
(api/limits._unvetted). Their prompts and drafts say so, and their
/start, /help, /whoami and /link get an answer at most every 5 seconds.
"""
import asyncio
import copy
import functools
import html
import io
import logging
import math
import re
import secrets
import time
import traceback
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters
from telegram.helpers import escape_markdown

from app.config import settings
from app.ai import allowance, quota_guard, runs
# The drafting call's model chain (flow.build_draft -> extraction.draft_report).
from app.ai.extraction import _model_chain as drafting_models
from app.ai.keys import AI_KEY_MISSING, AiActor, AiUnavailable, ensure_ai_ready, resolve_keys
from app.ai.rate_limit import estimate_wait
from app.api import limits
from app.channels import telegram_public as tg_public
from app.channels import tg_pdf
# Shared with the public flow; re-exported here, where they used to live.
from app.channels.tg_common import (  # noqa: F401
    MAX_ENTRIES,
    NO_PREVIEW,
    REPLY_EVERY_SECONDS,
    SESSION_MAX_IDLE_SECONDS,
    _chat_locks,
    _discard_temp_files,
    _drop,
    _first_in,
    _forget_open,
    _forwarded,
    _keep_temp_files,
    _lock_for,
    _mark_open,
    _new_temp_path,
    _reply_target,
    _stop_public,
    _stopped_by_restart,
    _telegram_name,
    _told_at,
    _unmark_open,
    prune_open_markers,
)
from app.auth.chat_links import (
    CHANNEL,
    CODE_TTL,
    DEEP_LINK_PREFIX,
    clean_name,
    code_from_start_payload,
    contest_code,
    linked_user,
    looks_like_code,
    masked_email,
    normalize_code,
    peek_code,
    telegram_said_yes,
    unlink,
    withdraw_yes,
    wrong_codes,
)
from app.auth.core import audit
from app.auth.deps import ApiError
from app.auth.permissions import is_staff
from app.conversation.flow import (
    MAX_REMOVAL_ASKS,
    MAX_SUGGESTION_NAMES,
    build_draft,
    build_template_prompt,
    caption_answers_fix,
    check_plate,
    combined_description,
    confirm_plate,
    correction_workshop,
    detection_facts,
    detection_notes,
    fix_plate,
    is_plate_given,
    parse_template_reply,
    pin_caption_details,
    plate_after_fix,
    plate_check_on,
    plate_only,
    plate_question_live,
    plate_question_open,
    put_back,
    summarize,
    summarize_detection,
    take_typed_plate,
    take_off,
    words_plate_taken,
)
from app.conversation.state import Stage, find_session, get_session, reset_session
from app.intake.photos import is_readable_image, photo_label
from app.parts.prefill import item_key, item_source
from app.reports.db import SessionLocal, init_db
from app.reports.filing import file_case_data
from app.reports.models import ChatLink, ChatLinkCode, Report, User, gen_id
from app.reports.review import still_to_fill
from app.reports.schema import SecurityIncidentDraft, SignOffInfo
from app.rendering.renderer import BOT_RENDER_SLOT_WAIT_SECONDS, render_pdf
from app.storage.files import (
    PHOTO_RESIZED,
    PHOTO_TOO_LARGE,
    PhotoNotStored,
    disk_space_low,
    mark_saving,
    photo_bomb,
    remove_incident_dirs,
    report_pdf_path,
    save_intact,
    save_photo,
    shrink_oversized,
    unmark_saving,
)
from app.storage.photo_metadata import strip_metadata

logger = logging.getLogger(__name__)

# /start and /new for staff (P2, 4 Dec 2026: was a 20-line "Security
# Incident Report" guide with the commands in it; /help has those now).
WELCOME_GUIDE = (
    "👋 *Carlink car damage report*\n\n"
    "1️⃣ Send photos of the damage (up to 40).\n"
    "2️⃣ Fill in the template I send back, or just type what happened"
    " (e.g. 'TST1001A rear ended at PIE, Insurer Tokio Marine, Workshop XYZ Auto').\n"
    "3️⃣ Check the draft, then tap ✅ Confirm & save.\n\n"
    "Send /help for the commands. Send your first photo to start."
)
# INTAKE_USER_FIELDS on (app/reports/user_fields.py): the AI never fills the
# workshop, so a workshop typed in free text would be lost -- the guide sends
# it to the template's "Workshop:" line, which the bot reads itself
# (flow.parse_template_reply).
_FREE_TEXT_LINE = " (e.g. 'TST1001A rear ended at PIE, Insurer Tokio Marine, Workshop XYZ Auto').\n"
_FREE_TEXT_LINE_USER_FIELDS = (
    " (e.g. 'TST1001A rear ended at PIE, Insurer Tokio Marine'), "
    "and put the workshop on the template's 'Workshop:' line.\n"
)


def welcome_guide() -> str:
    """The guide /start and /new send: WELCOME_GUIDE itself while
    INTAKE_USER_FIELDS is off; on, its free-text example without a
    workshop, which goes on the template's "Workshop:" line instead."""
    from app.reports import user_fields

    if not user_fields.on():
        return WELCOME_GUIDE
    if WELCOME_GUIDE.count(_FREE_TEXT_LINE) != 1:
        raise ValueError("WELCOME_GUIDE: its free-text line is not there once")
    return WELCOME_GUIDE.replace(_FREE_TEXT_LINE, _FREE_TEXT_LINE_USER_FIELDS)


def staff_help() -> str:
    """/help for staff: what to do, then the commands, plain text (P2).
    /myreports only while settings.telegram_pdf_in_chat is on."""
    lines = [
        "Send photos of the damage, then tell me what happened. I'll draft the report for you to check.",
        "",
        "/new – start a new report",
        "/cancel – stop this report",
    ]
    if tg_pdf.on():
        lines.append(f"/myreports – your last {tg_pdf.MY_REPORTS} reports")
    lines += ["/whoami – your Carlink account", "/unlink – disconnect this Telegram"]
    return "\n".join(lines)


CONFIRM_WORDS = {"confirm", "yes", "y", "ok", "okay", "looks good"}

# "AI is off": an album's photos arrive as separate updates.
AI_OFF_EVERY_SECONDS = 60
# /start, /help, /whoami and /link from an unvetted account; /whoami, /link
# and /unlink from someone not connected.
COMMAND_EVERY_SECONDS = 5
# To someone not connected, a code notice that changes nothing (forwarded,
# not a code, "too many wrong codes" while blocked).
CODE_NOTICE_EVERY_SECONDS = 60
MAX_PHOTOS_PER_DRAFT = 40
# An album's photos arrive as separate updates sharing a media_group_id
# (Telegram sends up to 10 per album, so 40 photos are 4 albums): they get
# one "Got N photos" between them, this long after the last one; each new
# album photo starts the wait again (_album_ack_later). Image files sent
# together share one too, and are answered the same way. On a draft under
# review an album gets one "Photos added" and ONE redraft (one AI call),
# not one per photo. A photo or file on its own is answered at once, as
# before.
ALBUM_SECONDS = 2.0
# An album added to a draft under review whose redraft couldn't be made
# before a Confirm (_ready_to_confirm), or couldn't start (_album_redraft).
ALBUM_NOT_IN_DRAFT = ("The draft couldn't be updated with the new photos. Tap Confirm again to save it as it is, "
                      "or send a message to try again.")
ALBUM_NOT_DRAFTED_YET = ("I couldn't update the draft with them just now. Send a message to try again; "
                         "Confirm updates it first.")
NOT_A_PHOTO = ("Sorry, I couldn't read that as a photo. Please send it again, as a photo or a JPG, PNG, WebP "
               "or HEIC file.")
# Documents the drafting flow can use: they go to Gemini as images and into
# the PDF's photo pages, so only image types both handle (the dashboard's
# ALLOWED_PHOTO_EXTENSIONS). A PDF used to be passed along as an "image".
DOCUMENT_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
}
# The case history's "created" entry for a case filed here (auth/core.
# report_history shows the same words, unnamed, for cases from before P5).
FILED_VIA_TELEGRAM = "Filed through the Telegram bot"

# Linking (app/auth/chat_links.py). Names and emails go out as escaped
# HTML or plain text: a "_" in a username breaks Telegram's Markdown.
LINK_YES = "link_yes:"
LINK_NO = "link_no:"
NOT_A_CODE = (
    "That doesn't look like a link code. It's 8 letters and numbers, like K7M4-QX9P: "
    "make one in Carlink → Settings → My Telegram."
)
CODE_GONE = (
    "That code can't be used any more: it expired, was used, or a newer one was made. "
    "Make a new one in Carlink → Settings → My Telegram."
)
FORWARDED_CODE = (
    "I don't take codes from forwarded messages. If it's your own code, type it in yourself, "
    "or tap Open Telegram in Carlink → Settings → My Telegram."
)
CODE_CONTESTED = (
    "This code was already answered by another Telegram, so it has been cancelled to keep your account safe. "
    "Make a new code in Carlink → Settings → My Telegram."
)
PROMPT_EXPIRED = "That question has expired. Please send the code again."
LINK_CANCELLED = "Cancelled: nothing was connected."
YES_WITHDRAWN = "Your earlier Yes is withdrawn."
NO_LONGER_CONNECTED = "This Telegram isn't connected to that Carlink account any more, so the report wasn't saved."
# On the link prompt and the draft, for an unvetted account (review M2): a
# look-alike signup is how someone would be talked into connecting to it.
UNVETTED_WARNING = "⚠ This is a self-registered account that Carlink hasn't checked. Only continue if it's yours."
STILL_DRAFTING = "Your earlier report is still being drafted. Wait for it to finish, then try again."
# The staff chat's everyday words (P2, 4 Dec 2026: shorter, plain English;
# the plans' inventory.md has each one before and after).
CANCELLED = "🔄 Cancelled. Send a photo to start a new report."
DRAFT_EXPIRED = "⌛ Your last draft expired after 24 hours idle and was discarded. Send your photos to start again."
PHOTO_FIRST = "Send a photo of the damage first, then tell me what happened."
DRAFT_FAILED = "Sorry, I couldn't make the draft. Your photos are kept: send your message again to retry."
NOTHING_TO_CONFIRM = "Nothing to confirm yet. Send photos to start."
CONFIRM_BUTTON = "✅ Confirm & save"
# Said once a Confirm has passed its checks, before the slow part (the
# photos, the PDF, the case row: 1-2 minutes on staging, 13 Dec 2026; up to
# a few more when the PDF waits for a render slot, BOT_RENDER_SLOT_WAIT_
# SECONDS, and then renders to its limit), where the chat used to show
# nothing and people tapped again. Once per save: a second tap meanwhile is
# only answered (_claim_tap).
SAVING = "💾 Saving your report… this can take a few minutes. I'll send it here when it's ready."
# A light draft's save that failed after SAVING (a locked database, a disk
# error): nothing was filed, and the draft is kept for another Confirm --
# said, rather than leave the promise above unanswered (review M1).
NOT_SAVED = "⚠️ Sorry, the report wasn't saved. Your draft is kept: tap ✅ Confirm & save again."
# An old summary's side, insurer or car-type button with no draft under
# review (after a save, /cancel or a restart; QA-G2-5): answered with no AI
# call. It used to redraft from no photos at all, on the shared day
# allowance, and show a draft made of nothing.
NOTHING_OPEN = "Nothing open to change. Send photos to start a report."
BUTTON_FROM_EARLIER = ("That button is from an earlier report, so nothing was changed. "
                       "Tell me what happened, and I'll draft this one.")
# Today's free AI allowance used up on every key and model the draft could
# use (QA-G3-3): said when a report's first photo arrives, with nothing
# sent (_day_spent_until), and when a draft fails for it -- with when it
# comes back in Malaysia time (Google's reset at midnight Pacific: 4 pm, or
# 3 pm from mid-March to early November; allowance.next_reset). {photos}:
# that the photos are kept only when they will be (review L4 of PR #151): a
# report's photos go after SESSION_MAX_IDLE_SECONDS without a message, so
# with the reset further off than that less PHOTOS_KEEP_MARGIN, it says
# so instead (_day_used_up_text).
DAY_USED_UP_AHEAD = ("⏳ Today's free AI allowance is used up, so I can't draft reports until {when} "
                     "(Malaysia time), when Google resets it. {photos}")
DAY_USED_UP = ("⏳ Today's free AI allowance is used up, so I couldn't make the draft. It works again after {when} "
               "(Malaysia time), when Google resets it. {photos}")
PHOTOS_KEPT_AHEAD = "I'll keep your photos: send the details after that."
PHOTOS_KEPT = "Your photos are kept: send your message again then."
PHOTOS_FOR_A_DAY = ("I keep photos for a day after your last message, so if that has passed by then, "
                    "send them again with the details.")
PHOTOS_KEEP_MARGIN = timedelta(hours=6)
MYT = timezone(timedelta(hours=8))
SIDE_BUTTONS = (("⬅ Left", "side_left"), ("➡ Right", "side_right"), ("⬆ Front", "side_front"), ("⬇ Rear", "side_rear"))
BODY_BUTTONS = (("SUV", "body_SUV"), ("Sedan", "body_Sedan"), ("Van", "body_Van"), ("MPV", "body_MPV"),
                ("Hatchback", "body_Hatchback"))
SIDE_HINT = "👇 Damage on: tap a side below."
BODY_HINT = "👇 Car type: tap one below."
# A part the AI kept though the reporter's words firmly said it's out
# (flow._removal_asks, PR #122 round 2): asked, never taken off on words
# alone. A button's data is REMOVE_TAP, the draft's round, the question's
# place and the answer ("rm:1a2b3c4d:0:y", far under Telegram's 64 bytes):
# never the part's name.
REMOVE_TAP = "rm:"
REMOVE_ASK = "Take {part} off the list?"
REMOVE_YES = "✅ Yes, remove"
REMOVE_NO = "No, keep it"
# An answered question, edited in place (round 3 L1); Undo after a Yes.
REMOVE_DONE = "Removed: {part}"
REMOVE_KEPT = "Kept: {part}"
REMOVE_UNDO = "↩ Undo"
REMOVE_UNDONE = "Put back: {part}"
REMOVE_ANSWERED = "Already answered."
# A part a tap took off that new words seem to put back (round 4 H1): asked,
# never put back on words alone ("b" Yes, "k" No).
RETURN_ASK = "Put {part} back on the list?"
RETURN_YES = "✅ Yes, put back"
RETURN_NO = "No, leave it off"
RETURN_LEFT = "Left off: {part}"
# After the questions, when the reporter's words asked about more parts
# than they hold (session.asks_cut, flow.MAX_REMOVAL_ASKS; small batch 11).
# Which parts are asked is unchanged; the note names none of the rest.
ASKS_CUT = "I can only ask about {count} parts at a time. Send the rest again after these."
REMOVE_STALE = "That list has changed – send it again if needed."
# A typed Yes or No while one of the draft's list questions is open
# (QA-G2-3): its answer, as a tap is -- "yes" and "ok" are Confirm words
# too, and used to file the report with the part still listed. A Yes is
# PLATE_YES_WORDS (below), a No LIST_NO_WORDS; "confirm" still files. More
# than one question open: which one is meant isn't known, nothing is done.
LIST_NO_WORDS = frozenset({"no", "n", "nope", "nah", "tak", "tidak", "bukan"})
# A No to "Take X off the list?" only: to "Put X back on the list?" a
# "keep it" could mean either, so it is asked to be tapped (review L3).
LIST_KEEP_WORDS = frozenset({"keep", "keep it", "no keep it"})
LIST_ANSWERED = "{answer}\nTap ✅ Confirm & save when you're ready to file the report."
LIST_TAP_IT = "Tap Yes or No on each question above, or tap ✅ Confirm & save to file the report as it is."
# settings.telegram_plate_check on (M4, owner decision 20 Dec 2026): the plate
# the reporter gave differs from the plate the AI read off the photos
# (flow.check_plate). Asked once per (given, read) pair, neutral, plain
# text, never naming the plate read; never blocks Confirm & save. A
# button's data is PLATE_TAP, the question's token and the answer
# ("pl:1a2b3c4d:y" Yes, ":f" Fix the plate): never the plate.
PLATE_TAP = "pl:"
PLATE_ASK = "The number plate in your photos looks different from the one you gave ({plate}). Is {plate} right?"
PLATE_YES = "✅ Yes, it's right"
PLATE_FIX = "Fix the plate"
# The question, edited in place once answered.
PLATE_NOTED = "Noted: {plate} is right."
PLATE_TYPE_IT = "Please type the correct number plate and send it here."
# A typed answer while the question is open and the bot's latest (review
# M1, R2-M1, R2-L2): a Yes ("yes" / "ok" answer the question, never file
# the report -- CONFIRM_WORDS has them too), or a No (Fix the plate). The
# message as _said_plainly writes it.
PLATE_YES_WORDS = frozenset({
    "yes", "y", "ya", "yup", "yep", "ok", "okay", "betul", "correct", "right", "yes right", "yes correct",
    "yes betul", "ya betul", "it's right", "its right", "yes it's right", "yes its right", "that's right",
    "thats right", "yes that's right", "yes thats right",
})
PLATE_NO_WORDS = frozenset({
    "no", "n", "nope", "nah", "salah", "wrong", "tak", "tidak", "bukan", "not right", "no wrong", "no salah",
    "tak betul", "tidak betul", "it's wrong", "its wrong", "no it's wrong", "no its wrong", "wrong plate",
    "salah plate", "plate salah", "plat salah", "no it's not", "no its not",
})
PLATE_NOTED_TYPED = "Noted: {plate} is right. Tap ✅ Confirm & save when you're ready to file the report."
# A typed Yes while the question is open but a newer summary or question
# came after it: which one it answers isn't known -- nothing done.
PLATE_TAP_IT = "Tap Yes or Fix on the plate question, or tap ✅ Confirm & save."
# The plate a message after "Fix the plate" gave (flow.plate_typed).
PLATE_SET = "Plate set to: {plate}"
# After "Fix the plate": a bare "yes" / "ok" (said once, still waiting);
# words without a plate (read as words, as always, with this line).
PLATE_JUST_PLATE = "Please send just the plate, e.g. ABC 1234, or tap ✅ Confirm & save to keep it as it is."
PLATE_IF_FIX = "(If you meant to fix the plate, send just the plate.)"
PLATE_STALE = "That question is out of date – nothing was changed."
# At most this much of the plate given is shown in the question: it is the
# reporter's own typing (a template line), not checked for length.
PLATE_SHOWN_MAX = 30
# What one quick draft takes, for the progress line: a base and a little
# per photo (one AI call with every photo), rounded up to whole minutes.
DRAFT_BASE_SECONDS = 20
DRAFT_SECONDS_PER_PHOTO = 2

# settings.telegram_pdf_in_chat on (app/channels/tg_pdf.py): the ready
# report, its buttons and what a tap on [Get PDF here] can answer.
GET_PDF = "📄 Get PDF here"
OPEN_IN_CARLINK = "🔗 Open in Carlink"
REPORT_READY = "✅ Your report is ready\n{ref} · saved to your cases.\nSend a photo to start another."
# What a filed case still needs on the website (owner, 10 Dec 2026): Annex
# B and the Annex C figures are only ever filled in on the case page, and
# a surveyor filing here used to get a PDF with an empty Annex B and no word
# of it (review.still_to_fill). Annex C's words are its tab's own labels.
STILL_TO_FILL_HEAD = "⚠️ Still to fill in on Carlink:"
TO_FILL_LINES = {
    "annex_b": "• Annex B – labour & spray painting",
    "annex_c": "• Annex C – contract lump sum & working days",
}
# The same, in one line, for the PDF's caption.
TO_FILL_NAMES = {
    "annex_b": "Annex B (labour & spray painting)",
    "annex_c": "Annex C (contract lump sum & working days)",
}
# The case page's tab for each (the dashboard's ?tab=, StudioApp CaseTab).
TO_FILL_TABS = {"annex_b": "annexB", "annex_c": "annexC"}
REPORT_READY_TO_FILL = "✅ Your report is ready\n{ref} · saved to your cases.\n\n{to_fill}\n\nSend a photo to start another."
PDF_DRAFT = "⏳ This report is still in progress. Open it in Carlink to finish it, then tap 📄 Get PDF here again."
PDF_MISSING = "I can't find that report. It may have been deleted, or it isn't one you can open."
PDF_STALE = "This report has changed since its PDF was made. Open it in Carlink to get the latest."
# No PDF made since the case last changed (review L4).
PDF_NOT_READY = "The PDF isn't ready yet. Open it in Carlink."
# The upload went but Telegram's answer timed out: it most likely arrived
# (review M2).
PDF_UNCONFIRMED = "If the PDF didn't arrive, open it in Carlink:"
# The same case again within tg_pdf.REPEAT_SECONDS (review L2).
PDF_ALREADY_SENT = "Already sent above."
PDF_TOO_BIG = "This PDF is too big to send here. Open it in Carlink:"
PDF_NOT_SENT = "I couldn't send the PDF here. Open it in Carlink:"
PDF_RATE = (f"You've had {tg_pdf.PDFS_PER_HOUR} PDFs here in the last hour. "
            "Open it in Carlink, or try again later.")
PDF_PASSWORD = "Sign in to Carlink and change your temporary password first."
PDF_UNLINKED = "This Telegram isn't connected to that Carlink account any more."
MY_REPORTS = "Your last {n} report{s}, newest first. Tap one for its PDF:"
MY_REPORTS_NONE = "You have no reports in Carlink yet. Send a photo to start one."
MY_REPORTS_NOT_LINKED = (
    "/myreports is for Carlink staff. To connect this Telegram, open Carlink → Settings → My Telegram:\n{url}"
)


def _base_url() -> str:
    return settings.public_base_url.rstrip("/")


def _settings_url(card: str = "my-telegram") -> str:
    return f"{_base_url()}/settings#{card}"


def _ai_off_text(exc: AiUnavailable) -> str:
    if exc.code == AI_KEY_MISSING:
        text = (
            "AI is off for your account – add your key in Carlink → Settings → My AI key, "
            "or ask an admin to allow the company key."
        )
    else:
        text = exc.message
    return f"{text}\n{_settings_url('my-ai-key')}"


@dataclass(frozen=True)
class Linked:
    """The Carlink account a Telegram user files as, read fresh for every
    update (_who). Plain values, so no database session is held across an
    await or an AI call."""
    id: str
    label: str  # "Name (@username)", cleaned (_account_names)
    staff: bool  # an admin or "May sign off": their PDFs carry no unverified banner
    unvetted: bool  # no admin role and no ticks: the dashboard's limits apply
    # "@username (Name)" for "Filing as": the unique @username first, as in
    # the link prompt (review M2). Empty falls back to label.
    filing_label: str = ""

    @property
    def actor(self) -> AiActor:
        return AiActor.for_user(self.id, "telegram")


def _account_names(user) -> tuple[str | None, str | None]:
    """(name, @username without the "@") of a Carlink account, cleaned the
    way Telegram names are (chat_links.clean_name): signup lets anyone type
    a name, look-alike and invisible characters included (review L6)."""
    return clean_name(user.name), clean_name(getattr(user, "username", None), 64)


def _filing_label(user) -> str:
    """"Name (@username)", as /whoami and "Filing as" say it."""
    name, username = _account_names(user)
    if name and username:
        return f"{name} (@{username})"
    return name or (f"@{username}" if username else "a Carlink account")


def _prompt_label(user) -> str:
    """"@username (Name)" for the link prompt: the @username, which is
    unique, first (review M2); the name anyone can copy after it."""
    name, username = _account_names(user)
    if name and username:
        return f"@{username} ({name})"
    return f"@{username}" if username else (name or "a Carlink account")


@dataclass
class _LinkPrompt:
    """An open "Connect this Telegram to ...?" prompt, in memory only: the
    code never goes into a button. nonce ties a tap to the prompt it was
    on, so [Yes] on an older prompt can't say Yes to a newer code."""
    code: str
    nonce: str
    at: float


# Telegram user id -> their open prompt (one each; a new one replaces it).
_prompts: dict[str, _LinkPrompt] = {}
PROMPT_SECONDS = CODE_TTL.total_seconds()


def _args(context) -> list[str]:
    return list(getattr(context, "args", None) or [])


# ------------------------------------------------- database (in threads)


def _commit_quietly(db) -> None:
    """linked_user's only write is a last_used_at stamp: on a busy database
    it is skipped, never the answer."""
    try:
        db.commit()
    except OperationalError:
        db.rollback()
        logger.debug("Busy database: a Telegram link's last-used time wasn't saved this time")


def _lookup(external_id, username, name) -> Linked | None:
    db = SessionLocal()
    try:
        user = linked_user(db, external_id, username=username, name=name)
        found = None
        if user is not None:
            found = Linked(id=user.id, label=_filing_label(user), staff=is_staff(user), unvetted=limits._unvetted(user),
                           filing_label=_prompt_label(user))
        _commit_quietly(db)
        return found
    finally:
        db.close()


def _peek(code: str) -> tuple[str, str, bool] | None:
    """(the account's "@username (Name)", its masked email, whether it is
    unvetted) for an open code."""
    db = SessionLocal()
    try:
        user = peek_code(db, code)
        if user is None:
            return None
        return _prompt_label(user), masked_email(user.email), limits._unvetted(user)
    finally:
        db.close()


def _contest(code: str, external_id: str) -> bool:
    db = SessionLocal()
    try:
        contested = contest_code(db, code, external_id)
        db.commit()
        return contested
    finally:
        db.close()


def _said_yes(code: str, external_id: str, username, name) -> bool:
    db = SessionLocal()
    try:
        user = telegram_said_yes(db, code, external_id, username, name)
        db.commit()
        return user is not None
    finally:
        db.close()


def _yes_standing(db, external_id: str) -> bool:
    """Whether this Telegram said Yes to a code that is neither used nor
    revoked: what withdraw_yes would revoke, and expired ones too, so it
    never misses one. Read first, so a Telegram with none writes nothing."""
    return db.query(ChatLinkCode.id).filter(
        ChatLinkCode.channel == CHANNEL,
        ChatLinkCode.used_by_external_id == str(external_id),
        ChatLinkCode.linked_at.is_(None),
        ChatLinkCode.revoked_at.is_(None),
    ).first() is not None


def _withdraw(external_id: str) -> int:
    db = SessionLocal()
    try:
        if not _yes_standing(db, external_id):
            return 0
        withdrawn = withdraw_yes(db, external_id)
        db.commit()
        return withdrawn
    finally:
        db.close()


def _unlink_telegram(external_id: str) -> tuple[bool, str | None, int]:
    """/unlink: (whether a link was removed, the account it was to, how many
    Yes answers to open codes were withdrawn). With no link and no Yes
    standing -- anyone not connected -- it only reads: no write, no commit."""
    db = SessionLocal()
    try:
        has_link = db.query(ChatLink.id).filter(
            ChatLink.channel == CHANNEL, ChatLink.external_id == str(external_id)
        ).first() is not None
        if not has_link and not _yes_standing(db, external_id):
            return False, None, 0
        user = linked_user(db, external_id)
        label = _filing_label(user) if user is not None else None
        gone = unlink(db, external_id=external_id, actor=user, reason="with /unlink in Telegram")
        withdrawn = withdraw_yes(db, external_id)
        db.commit()
        return gone, label, withdrawn
    finally:
        db.close()


def _may_file(db, external_id: str, user_id: str):
    """Step 8: (the account, None) when this Telegram may file a case as
    user_id now. Else (the account or None, why not): None when it isn't
    connected to that account any more; the account when it is, but has
    filed its day's worth of cases (api/limits.py, as on the dashboard)."""
    user = linked_user(db, external_id)
    if user is None or user.id != user_id:
        return None, NO_LONGER_CONNECTED
    try:
        limits.check_new_cases_today(db, user)
    except ApiError as exc:
        return user, exc.detail
    return user, None


def _check_filing(external_id: str, user_id: str) -> tuple[bool, str | None]:
    db = SessionLocal()
    try:
        user, problem = _may_file(db, external_id, user_id)
        _commit_quietly(db)
        return user is not None, problem
    finally:
        db.close()


def _file_draft(user_id: str, data: dict, n_photos: int, ai_draft: dict | None, report_id: str) -> dict:
    """The filing step every channel shares (app/reports/filing.py), as the
    linked account: Annex A rows priced when it may see the price book,
    photo_index with kind None (bot photos are never sorted). Reads only;
    the case row comes later (_save_case)."""
    db = SessionLocal()
    try:
        return file_case_data(db, data, db.get(User, user_id), ai_draft=ai_draft,
                              photo_kinds=[{} for _ in range(n_photos)], report_id=report_id)
    finally:
        db.close()


def _save_case(report_id: str, external_id: str, user_id: str, data: dict, photos: list[str], pdf_path,
               ai_draft: dict | None = None) -> tuple[bool, str | None]:
    """Saves the case as this person's, with step 8's check made once more
    inside the same transaction: a long render could outlast the link.

    The row goes in first, which takes SQLite's write lock (as api/auth.
    recipient_still_active relies on): nothing -- a disable, an unlink,
    another case -- can commit between the check and this commit (review
    L3). It goes in as a draft ("intake"), so the daily cap counts only the
    cases before it, and is filed once the check passes."""
    db = SessionLocal()
    try:
        report = Report(
            id=report_id,
            channel="telegram",
            # The Telegram USER id, which is what links name (in a private
            # chat it is also the chat id).
            reporter_chat_id=str(external_id),
            data=data,
            status="intake",
            photo_paths=photos,
            pdf_path=pdf_path,
            owner_id=user_id,
            ai_draft=ai_draft,  # what the AI said, before anyone's edits (GET /reports/{id} ai_read)
        )
        db.add(report)
        db.flush()
        owner, problem = _may_file(db, external_id, user_id)
        if problem:
            db.rollback()
            return owner is not None, problem
        report.status = "confirmed"
        audit(db, owner, "created", report_id, detail=FILED_VIA_TELEGRAM)
        db.commit()
        return True, None
    finally:
        db.close()


@dataclass
class _Seen:
    """Who an update's sender is: the gate's early answer, for its limits
    and budgets only, and then the one read under the chat lock (_who),
    which every decision about them uses."""
    update: object
    early: Linked | None
    now: Linked | None = None
    looked: bool = False  # whether _who has read it under the lock


# The update the gate is running, and who its sender was found to be.
_gate_seen: ContextVar = ContextVar("telegram_gate_seen", default=None)


async def _lookup_who(update: Update) -> Linked | None:
    tg_user = update.effective_user
    if tg_user is None:
        return None
    return await asyncio.to_thread(_lookup, tg_user.id, getattr(tg_user, "username", None), _telegram_name(tg_user))


async def _who(update: Update) -> Linked | None:
    """Step 3: who this Telegram user files as, read from the database under
    the chat lock -- the only check of who someone is, as before P6. The
    gate's early answer can be stale by then: an update may wait behind
    the lock a long time (a draft being written), while a link is made or
    an admin ends one. Asked again for the same update, the same answer,
    without another read."""
    seen = _gate_seen.get()
    mine = seen is not None and seen.update is update
    if mine and seen.looked:
        return seen.now
    user = await _lookup_who(update)
    if mine:
        seen.now, seen.looked = user, True
    return user


def _seen(update: Update) -> tuple[bool, Linked | None]:
    """(whether the gate looked this update's sender up, who it found),
    without waiting: only for which limits and budgets apply, before the
    chat lock. Who they are is _who's answer."""
    seen = _gate_seen.get()
    if seen is not None and seen.update is update:
        return True, seen.early
    return False, None


# ------------------------------------------------------------ the checks

# Step 2, the gate (review H1). Per Telegram user: a token bucket.
# Every photo in an album is its own update, and these limits are checked
# before the gate knows whether the sender is staff -- so both sit above a
# staff draft's MAX_PHOTOS_PER_DRAFT (40), or a staff member's first big
# send after a restart would lose photos. Strangers are held tighter once
# known (PUBLIC_CHAT_IN_FLIGHT, PUBLIC_IN_FLIGHT, the public budgets).
BURST = 45
BURST_LINKED = 60  # a staff member's few albums at once
REFILL_PER_SECOND = 1.0
# In flight (handled now, or waiting for the chat lock): per chat, and
# public updates from everyone, out of the 64 PTB runs at once
# (build_app), so staff always find a free one. One stranger gets at most
# half the public ones, so a single sender can't hold them all. Telegram
# sends at most 10 photos in an album, so one album always fits; a second
# sent straight after it may be partly dropped with "please slow down",
# and the form's "Got N photos" reply tells them what arrived, so they can
# send the rest again.
CHAT_IN_FLIGHT = 48
PUBLIC_CHAT_IN_FLIGHT = 12
PUBLIC_IN_FLIGHT = 24
CONCURRENT_UPDATES = 64
DEFAULT_THREADS = 32
SLOW_DOWN_EVERY_SECONDS = 10 * 60


class _Buckets:
    """Token buckets per Telegram user, in memory. One not seen as linked
    yet gets BURST; once _who finds them linked, BURST_LINKED (topped up
    by the difference, so staff have it from their first update on)."""

    def __init__(self):
        self._b: dict[str, tuple[float, float, int]] = {}  # id -> (tokens, at, burst)

    def _now(self, key: str, now: float) -> tuple[float, int]:
        tokens, at, burst = self._b.get(key, (BURST, now, BURST))
        return min(burst, tokens + (now - at) * REFILL_PER_SECOND), burst

    def take(self, key: str) -> bool:
        now = time.monotonic()
        tokens, burst = self._now(key, now)
        taken = tokens >= 1
        if key not in self._b and len(self._b) >= MAX_ENTRIES:
            # Full buckets are the same as none.
            for old in [k for k in self._b if self._now(k, now)[0] >= self._b[k][2]]:
                del self._b[old]
        self._b[key] = (tokens - 1 if taken else tokens, now, burst)
        return taken

    def linked(self, key: str, linked: bool) -> None:
        if key not in self._b:
            return
        tokens, at, burst = self._b[key]
        new = BURST_LINKED if linked else BURST
        if new != burst:
            self._b[key] = (min(new, tokens + max(new - burst, 0)), at, new)

    def reset(self) -> None:
        self._b.clear()


_buckets = _Buckets()
_in_flight: dict[str, int] = {}  # chat id -> updates in flight
_public_in_flight = [0]


async def _slow_down(update: Update, chat_id: str) -> None:
    """An update the gate dropped: "please slow down", at most every 10
    minutes a chat, and only if the public reply budget has room."""
    said = _told_at.get(f"slow:{chat_id}")
    if said is not None and time.monotonic() - said < SLOW_DOWN_EVERY_SECONDS:
        return
    if not tg_public.replies.try_take():
        return
    _first_in(f"slow:{chat_id}", SLOW_DOWN_EVERY_SECONDS)
    logger.info("Telegram chat %s sent updates too fast: some were dropped", chat_id)
    target = _reply_target(update)
    if target:
        await target.reply_text(tg_public.SLOW_DOWN)


async def _gated(handler, update: Update, context, claim=None) -> None:
    chat_id = str(update.effective_chat.id)
    ext = str(update.effective_user.id)
    if _in_flight.get(chat_id, 0) >= CHAT_IN_FLIGHT or not _buckets.take(ext):
        await _slow_down(update, chat_id)
        return
    # Before the first await, so a second tap can't slip in (_claim_tap).
    busy, release = claim(update) if claim is not None else (None, None)
    if busy is not None:
        await _answer_quietly(update.callback_query, busy)
        return
    _in_flight[chat_id] = _in_flight.get(chat_id, 0) + 1
    public = False
    seen = None
    try:
        user = await _lookup_who(update)
        _buckets.linked(ext, user is not None)
        if user is None:
            if _public_in_flight[0] >= PUBLIC_IN_FLIGHT or _in_flight.get(chat_id, 0) > PUBLIC_CHAT_IN_FLIGHT:
                await _slow_down(update, chat_id)
                return
            _public_in_flight[0] += 1
            public = True
        seen = _gate_seen.set(_Seen(update, user))
        await handler(update, context)
    finally:
        if release is not None:
            release()
        if seen is not None:
            _gate_seen.reset(seen)
        if public:
            _public_in_flight[0] -= 1
        left = _in_flight.get(chat_id, 1) - 1
        if left > 0:
            _in_flight[chat_id] = left
        else:
            _in_flight.pop(chat_id, None)


def _private_only(handler=None, *, claim=None):
    """Steps 1 and 2: runs handler only in a private chat, through the gate.
    A group or channel gets "I only work in a private chat" at most once an
    hour, and nothing more: no lock, no session, no download, no code
    looked at. claim(update) -> (busy answer or None, release or None)
    runs before the gate's first await (_claim_tap)."""
    if handler is None:
        return functools.partial(_private_only, claim=claim)

    @functools.wraps(handler)
    async def guarded(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        if chat is not None and chat.type == ChatType.PRIVATE and update.effective_user is not None:
            await _gated(handler, update, context, claim)
            return
        if update.callback_query is not None:
            try:
                await update.callback_query.answer()
            except Exception:
                pass
        if chat is None:
            return
        said = _told_at.get(f"group:{chat.id}")
        if said is not None and time.monotonic() - said < REPLY_EVERY_SECONDS:
            return
        # A group is nobody's linked chat: its notice comes out of the public
        # reply budget, and while that is spent, the group's next message
        # tries again.
        if update.effective_message and not tg_public.replies.try_take():
            return
        _first_in(f"group:{chat.id}", REPLY_EVERY_SECONDS)
        logger.info("Ignored %s chat %s: the bot works in private chats only", chat.type, chat.id)
        if update.effective_message:
            bot_name = getattr(getattr(context, "bot", None), "username", None)
            await update.effective_message.reply_text(
                "I only work in a private chat." + (f" Message me directly: @{bot_name}" if bot_name else "")
            )

    return guarded


def _reset(chat_id: str) -> None:
    session = get_session(chat_id)
    _stop_public(session)
    _stop_album_ack(session)
    _forget_full_draft(session)
    _discard_temp_files(session)
    reset_session(chat_id)
    # A report a restart stopped: nothing to tell now, a new one starts.
    _forget_open(chat_id)


async def _current_session(update: Update, chat_id: str, user: Linked):
    """The chat's session for this account, and whether the update was meant
    for a draft that was just thrown away: one started for another Carlink
    account (the Telegram was connected to someone else meanwhile, step 5),
    or one idle past SESSION_MAX_IDLE_SECONDS, since confirming it could
    find its photos already deleted.

    A public report form from before this Telegram was connected is thrown
    away first, with its photos: they never join a staff draft (P6).

    A chat with no state in memory had its report stopped by a restart
    when its open-report marker says so (tg_common._stopped_by_restart,
    QA-G2-4): told once, CHAT_FULL_RESTARTED_DROPPED, and the update is
    stale as for an expired draft -- words and taps meant for the report
    the restart forgot do nothing more; a photo starts the new report."""
    restarted = find_session(chat_id) is None and await asyncio.to_thread(_stopped_by_restart, chat_id)
    session = get_session(chat_id)
    now = time.monotonic()
    if session.public is not None:
        started = session.public.name is not None or bool(session.photo_paths)
        _reset(chat_id)
        session = get_session(chat_id)
        logger.info("Telegram user %s is connected now: their public report form was discarded", update.effective_user.id)
        if started and update.effective_message:
            await update.effective_message.reply_text(
                "This Telegram is connected to Carlink now, so the public report form you'd started here was "
                "discarded. You can file it as staff instead."
            )
    has_draft = bool(session.photo_paths) or session.draft is not None
    stale = False
    if session.carlink_user_id not in (None, user.id):
        _stop_album_ack(session)
        # A chat-owned draft stays the other account's, on the website.
        _release_full_draft(session)
        _discard_temp_files(session)
        session = reset_session(chat_id)
        stale = has_draft
        if has_draft and update.effective_message:
            await update.effective_message.reply_text(
                f"This Telegram now files reports as {user.label}, so the draft you had open for another "
                "account was discarded. Please start again: send /new or your photos."
            )
    elif has_draft and now - session.last_active > SESSION_MAX_IDLE_SECONDS:
        _stop_album_ack(session)
        _forget_full_draft(session)
        _discard_temp_files(session)
        session = reset_session(chat_id)
        stale = True
        if update.effective_message:
            await update.effective_message.reply_text(DRAFT_EXPIRED)
    else:
        _keep_temp_files(session)
    if restarted:
        stale = True
        if update.effective_message:
            await update.effective_message.reply_text(CHAT_FULL_RESTARTED_DROPPED)
    session.carlink_user_id = user.id
    session.last_active = now
    return session, stale


async def _photo_limit_reached(update: Update, session, limit: int = MAX_PHOTOS_PER_DRAFT) -> bool:
    if len(session.photo_paths) < limit:
        return False
    await update.message.reply_text(
        f"{limit} photos is the limit for one report, so this one wasn't added. "
        "Please confirm the report as it is, or send /new to start again."
    )
    return True


async def _disk_full(update: Update) -> bool:
    """Before a download: the dashboard refuses uploads too once the server's
    disk is nearly full (storage/files.disk_space_low)."""
    if not disk_space_low():
        return False
    await update.message.reply_text(
        "Sorry, the server is low on storage, so I can't take photos right now. Please tell your Carlink admin."
    )
    return True


async def _ai_ready(update: Update, chat_id: str, user: Linked) -> bool:
    """Step 6, before a draft's first download: whether AI can run for this
    person (their own key, or the company's if they may use it). If not,
    they're told how to turn it on, and nothing is downloaded."""
    try:
        await asyncio.to_thread(ensure_ai_ready, user.actor)
        return True
    except AiUnavailable as exc:
        if _first_in(f"ai-off:{chat_id}", AI_OFF_EVERY_SECONDS):
            await update.message.reply_text(_ai_off_text(exc), link_preview_options=NO_PREVIEW)
        return False


def _reset_words(until: datetime, now: datetime | None = None) -> str:
    """When the AI allowance comes back, as someone in Malaysia reads it:
    "4 pm today", "4 pm tomorrow" (3 pm while the US keeps summer time),
    or "4 pm on Fri 25 Dec" further off."""
    local = until.astimezone(MYT)
    today = (now or datetime.now(timezone.utc)).astimezone(MYT).date()
    hour = local.hour % 12 or 12
    clock = (f"{hour}:{local.minute:02d}" if local.minute else f"{hour}") + (" am" if local.hour < 12 else " pm")
    if local.date() == today:
        return f"{clock} today"
    if local.date() == today + timedelta(days=1):
        return f"{clock} tomorrow"
    return f"{clock} on {local.strftime('%a %d %b')}"


def _day_spent_until(actor: AiActor) -> datetime | None:
    """When today's AI allowance comes back, if a draft could send nothing
    now: every key the person's AI may use (keys.resolve_keys) used up for
    the day on every model of the drafting chain (ai/allowance.py), or held
    back by the staging lane's cap (quota_guard.lane_stop) -- each try
    call_structured would skip with nothing sent. None when any try could
    be sent, or when it can't tell (nothing is said then, as before).
    Blocking (reads the stores); never raises."""
    try:
        keys = resolve_keys(actor)
    except Exception:
        return None  # no key at all: _ai_ready says so
    try:
        back = []
        for key in keys:
            for model in drafting_models():
                until = allowance.spent_until(key.fingerprint, model)
                if until is None and quota_guard.lane_stop(key.rate_limit_id, model, key.fingerprint):
                    until = allowance.next_reset()
                if until is None:
                    return None
                back.append(until)
        return min(back) if back else None
    except Exception as exc:
        logger.warning("Telegram: today's AI allowance couldn't be read (%s)", type(exc).__name__)
        return None


def _day_used_up_text(template: str, until: datetime, now: datetime | None = None) -> str:
    """DAY_USED_UP_AHEAD or DAY_USED_UP for a reset at `until`: its time in
    Malaysia, and the photos promised kept only when they will be -- a
    reply soon after the reset still inside SESSION_MAX_IDLE_SECONDS
    (PHOTOS_KEEP_MARGIN to spare); else PHOTOS_FOR_A_DAY (review L4)."""
    now = now or datetime.now(timezone.utc)
    near = until - now <= timedelta(seconds=SESSION_MAX_IDLE_SECONDS) - PHOTOS_KEEP_MARGIN
    kept = PHOTOS_KEPT_AHEAD if template == DAY_USED_UP_AHEAD else PHOTOS_KEPT
    return template.format(when=_reset_words(until, now), photos=kept if near else PHOTOS_FOR_A_DAY)


def _draft_failed_text(exc: BaseException, actor: AiActor) -> str:
    """A draft that failed: DAY_USED_UP when today's AI allowance is why
    (allowance.day_spent_error: a resend can't work before the reset,
    QA-G3-3) and the allowance store says until when (_day_spent_until --
    not a staging set-up stop, which no reset ends: review L5); else
    DRAFT_FAILED. Blocking (reads the stores); never raises."""
    if allowance.day_spent_error(exc):
        until = _day_spent_until(actor)
        if until is not None:
            return _day_used_up_text(DAY_USED_UP, until)
    return DRAFT_FAILED


async def _first_photo_in(update: Update, chat_id: str, session, user: Linked) -> None:
    """A staff report's photo is kept. On its first: the report's open
    marker (tg_common._mark_open: a restart tells the chat, QA-G2-4), and,
    when today's AI allowance is used up already, that said now with when
    it comes back -- before anything is sent, not after the details
    (QA-G3-3). The photo is kept either way."""
    if len(session.photo_paths) != 1:
        return
    _mark_open(chat_id, session)
    until = await asyncio.to_thread(_day_spent_until, user.actor)
    if until is not None:
        await update.message.reply_text(_day_used_up_text(DAY_USED_UP_AHEAD, until))


async def _photo_budget_spent(update: Update, user: Linked) -> bool:
    """Before each download from an unvetted account: the dashboard's
    hourly photo budget (api/limits.charge_photo_uploads; this process's
    own count). Counted here, given back if the download fails."""
    if not user.unvetted or limits.photo_uploads.take(user.id):
        return False
    await update.message.reply_text(limits.PHOTO_LIMIT)
    return True


async def _download(source, dest: Path, user: Linked) -> None:
    """source: the message's PhotoSize or Document."""
    try:
        file = await source.get_file()
        await file.download_to_drive(str(dest))
    except BaseException:
        if user.unvetted:
            limits.photo_uploads.refund(user.id)
        raise


async def _not_a_photo(update: Update, dest: Path, user: Linked, text: str = NOT_A_PHOTO) -> None:
    """A download that isn't a picture Pillow can open (or can't be checked
    now: text says busy): dropped, given back to the hourly count as a
    failed download is, and the sender told."""
    dest.unlink(missing_ok=True)
    if user.unvetted:
        limits.photo_uploads.refund(user.id)
    await update.message.reply_text(text)


def _too_soon(chat_id: str, user: Linked | None) -> bool:
    """/start, /help, /whoami and /link from an unvetted account, and
    /whoami, /link and /unlink from someone not connected (user None: a few
    free accounts flooding them could use up the send limit staff need):
    answered at most every COMMAND_EVERY_SECONDS per chat; anything sooner
    is dropped. A stranger's /start link-CODE and bare code aren't held to
    it, so a staff member's first one always gets its prompt: _offer_link
    has their limits."""
    if user is None:
        return not _first_in(f"pub-command:{chat_id}", COMMAND_EVERY_SECONDS)
    return user.unvetted and not _first_in(f"command:{chat_id}", COMMAND_EVERY_SECONDS)


async def _tell(target, user: Linked | None, text: str, **kw) -> None:
    """A reply. To someone not connected (user None), from the public reply
    budget (tg_public._say, review M3: the bot's Telegram send limit is
    shared with staff); to staff, at once."""
    if user is None:
        await tg_public._say(target, text, **kw)
    elif target is not None:
        await target.reply_text(text, **kw)


# --------------------------------------------------------------- linking


async def _code_notice(message, chat_id: str, user: Linked | None, text: str, **kw) -> None:
    """A reply about a code that changes nothing: forwarded, not a code, or
    "too many wrong codes" while blocked. Someone not connected gets it at
    most every CODE_NOTICE_EVERY_SECONDS: sending again only repeated it."""
    if user is None and not _first_in(f"pub-code:{chat_id}", CODE_NOTICE_EVERY_SECONDS):
        return
    await _tell(message, user, text, **kw)


async def _offer_link(update: Update, code: str | None, user: Linked | None) -> None:
    """A code sent from Telegram (/start link-CODE, /link CODE, a bare
    code): the "Is this you?" prompt for its account, which [Yes, that's
    me] answers (_link_tap). user is who this Telegram files as already;
    someone not connected is answered from the public reply budget. Wrong
    codes are limited by wrong_codes (a block after MAX_WRONG), notices
    that change nothing by _code_notice."""
    message = update.effective_message
    chat_id = str(update.effective_chat.id)
    ext = str(update.effective_user.id)
    if _forwarded(message):
        # Someone else's code passed along is how a link gets phished (H2).
        await _code_notice(message, chat_id, user, FORWARDED_CODE, link_preview_options=NO_PREVIEW)
        return
    if user is not None:
        await message.reply_text(
            f"This Telegram is already connected to {user.label}. To connect a different account, send /unlink first."
        )
        return
    blocked = wrong_codes.blocked_for(ext)
    if blocked:
        await _code_notice(message, chat_id, None, f"Too many wrong codes. Try again in {math.ceil(blocked / 60)} minutes.")
        return
    if code is None:
        await _code_notice(message, chat_id, None, NOT_A_CODE)
        return
    owner = await asyncio.to_thread(_peek, code)
    if owner is None:
        if await asyncio.to_thread(_contest, code, ext):
            # Another Telegram said Yes to it first (review M1). Not a
            # wrong code: this one had it too.
            logger.info("Telegram user %s sent a code another Telegram had said Yes to: the code is cancelled", ext)
            await _tell(message, None, CODE_CONTESTED, link_preview_options=NO_PREVIEW)
            return
        left = wrong_codes.wrong(ext)
        if left == 0:
            logger.info("Telegram user %s is blocked for a while after too many wrong link codes", ext)
            _first_in(f"pub-code:{chat_id}", 0)  # said now: the blocked notice waits its turn
            await _tell(message, None, f"Too many wrong codes. Try again in {wrong_codes.BLOCK // 60} minutes.")
        else:
            await _tell(
                message, None,
                "That code didn't work. Codes work once and only for 10 minutes, and a new one replaces the last: "
                f"make a new one in Carlink → Settings → My Telegram. ({left} {'try' if left == 1 else 'tries'} left)",
            )
        return
    # The wrong-code count starts again only once a Yes goes through
    # (_link_tap), not here: a stranger mixing their own good code in with
    # guesses would never be blocked otherwise (review L1).
    label, masked, unvetted = owner
    now = time.monotonic()
    for old in [k for k, p in _prompts.items() if now - p.at > PROMPT_SECONDS]:
        del _prompts[old]
    _prompts.pop(ext, None)
    while len(_prompts) >= MAX_ENTRIES:
        del _prompts[next(iter(_prompts))]
    prompt = _prompts[ext] = _LinkPrompt(code=code, nonce=secrets.token_hex(4), at=now)
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Yes, that's me", callback_data=LINK_YES + prompt.nonce),
        InlineKeyboardButton("Cancel", callback_data=LINK_NO + prompt.nonce),
    ]])
    await _tell(
        message, None,
        f"Connect this Telegram to <b>{html.escape(label)}</b>, {html.escape(masked)}?\n\n"
        + (f"{UNVETTED_WARNING}\n\n" if unvetted else "")
        + "Only tap Yes if this is your own Carlink account. If someone sent you this code, tap Cancel.",
        parse_mode="HTML",
        reply_markup=keyboard,
    )


async def _remove_buttons(query) -> None:
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass  # too old to edit, or already without them: only tidying


async def _link_tap(update: Update, data: str) -> None:
    """[Yes, that's me] / [Cancel] on a link prompt. Yes marks the code
    "waiting for Carlink" (telegram_said_yes, atomic); the link is made
    only once the person confirms in Settings too (agent6 H2). Cancel, on
    any prompt however old, also takes back a Yes this Telegram gave to a
    code that is still open (review L2). Someone not connected is answered
    from the public reply budget."""
    query = update.callback_query
    tg_user = update.effective_user
    ext = str(tg_user.id)
    target = _reply_target(update)
    nonce = data.split(":", 1)[1]
    prompt = _prompts.get(ext)
    current = prompt is not None and prompt.nonce == nonce and time.monotonic() - prompt.at <= PROMPT_SECONDS
    user = await _who(update)
    await _remove_buttons(query)
    if data.startswith(LINK_NO):
        if current:
            del _prompts[ext]
        withdrawn = await asyncio.to_thread(_withdraw, ext)
        await _tell(target, user, LINK_CANCELLED + (f" {YES_WITHDRAWN}" if withdrawn else ""))
        return
    if not current:
        await _tell(target, user, PROMPT_EXPIRED)
        return
    del _prompts[ext]
    if user is not None:
        await target.reply_text(
            f"This Telegram is already connected to {user.label}. To connect a different account, send /unlink first."
        )
        return
    if not await asyncio.to_thread(_said_yes, prompt.code, ext, getattr(tg_user, "username", None), _telegram_name(tg_user)):
        await _tell(target, None, CODE_GONE)
        return
    wrong_codes.right(ext)
    await _tell(
        target, None,
        f"Almost done: confirm in Carlink → Settings → My Telegram.\n{_settings_url()}", link_preview_options=NO_PREVIEW,
    )


# ---------------------------------------------------------------- commands


@_private_only
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        args = _args(context)
        user = await _who(update)
        # Not for someone not connected: the welcome has its own 5 s, and a
        # deep link's prompt must always come (_too_soon).
        if user is not None and _too_soon(chat_id, user):
            return
        if args and args[0].startswith(DEEP_LINK_PREFIX):
            # The deep link from Settings: t.me/<bot>?start=link-K7M4QX9P.
            await _offer_link(update, code_from_start_payload(args[0]), user)
            return
        if user is None:
            await tg_public.on_start(update, context)
            return
        _reset(chat_id)
        await update.message.reply_text(welcome_guide(), parse_mode="Markdown")


@_private_only
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        user = await _who(update)
        if user is None:
            await tg_public.on_help(update, context)
            return
        if _too_soon(chat_id, user):
            return
        await update.message.reply_text(staff_help())


@_private_only
async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        if await _who(update) is None:
            await tg_public.on_cancel(update, context)
            return
        _reset(chat_id)
        await update.message.reply_text(CANCELLED)


@_private_only
async def withdraw_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/withdraw: a public sender takes back a report they sent (P6)."""
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        if await _who(update) is None:
            await tg_public.on_withdraw(update, context)
            return
        await update.message.reply_text(
            "/withdraw is for reports sent by the public. Your cases are in Carlink, where you can delete a draft."
        )


@_private_only
async def link_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        typed = " ".join(_args(context)).strip()
        user = await _who(update)
        if _too_soon(chat_id, user):
            return
        if not typed and user is None:
            await _tell(
                update.message, None,
                "Send me your code like this: /link K7M4-QX9P\n"
                f"Make one in Carlink → Settings → My Telegram:\n{_settings_url()}",
                link_preview_options=NO_PREVIEW,
            )
            return
        await _offer_link(update, normalize_code(typed) if typed else None, user)


@_private_only
async def unlink_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        # Someone not connected, as the gate found: at most every 5 s,
        # before the database is asked anything.
        _, early = _seen(update)
        if early is None and _too_soon(chat_id, None):
            return
        # Also takes back a Yes to a code still waiting for Carlink (L2).
        gone, label, withdrawn = await asyncio.to_thread(_unlink_telegram, str(update.effective_user.id))
        # A staff draft was that account's; a public form someone not
        # connected is filling in isn't, and stays.
        session = find_session(chat_id)
        if gone or (session is not None and session.public is None):
            if session is not None:
                _release_full_draft(session)  # stays the account's draft, on the website
            _drop(chat_id)
        withdrawn_note = f"\n{YES_WITHDRAWN}" if withdrawn else ""
        if not gone:
            await _tell(update.message, None, "This Telegram isn't connected to a Carlink account." + withdrawn_note)
            return
        await update.message.reply_text(
            f"Disconnected: this Telegram no longer files reports{f' as {label}' if label else ''}.{withdrawn_note}\n"
            f"To connect again, open Carlink → Settings → My Telegram:\n{_settings_url()}",
            link_preview_options=NO_PREVIEW,
        )


@_private_only
async def whoami_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        user = await _who(update)
        if _too_soon(chat_id, user):
            return
        if user is None:
            await _tell(
                update.message, None,
                f"Not connected to a Carlink account.\nTo connect, open Carlink → Settings → My Telegram:\n{_settings_url()}",
                link_preview_options=NO_PREVIEW,
            )
            return
        await update.message.reply_text(f"Connected as {user.label}.\nSend /unlink to disconnect this Telegram.")


def _side_row(session) -> bool:
    """The side buttons: a part whose side the draft couldn't tell."""
    return bool(session.draft) and any("(side undetermined)" in (item.part or "")
                                       for item in (session.draft.damage_summary or []))


def _body_row(session) -> bool:
    """The car-type buttons: the draft has a vehicle but no body type."""
    return bool(session.draft and session.draft.vehicle_info
                and not getattr(session.draft.vehicle_info, "body_type", None))


def _build_inline_keyboard(session) -> InlineKeyboardMarkup:
    """[✅ Confirm & save], then the side row and the car-type row when the
    draft needs them (_button_hints labels them in the message)."""
    buttons = [[InlineKeyboardButton(CONFIRM_BUTTON, callback_data="confirm")]]
    if _side_row(session):
        buttons.append([InlineKeyboardButton(label, callback_data=data) for label, data in SIDE_BUTTONS])
    if _body_row(session):
        buttons.append([InlineKeyboardButton(label, callback_data=data) for label, data in BODY_BUTTONS])
    return InlineKeyboardMarkup(buttons)


def _button_hints(session) -> str:
    """The lines under the draft that say what its button rows are."""
    hints = [hint for shown, hint in ((_side_row(session), SIDE_HINT), (_body_row(session), BODY_HINT)) if shown]
    return "".join(f"\n{hint}" for hint in hints)


# ------------------------------------------------------- photos and text


@_private_only
async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    async with _lock_for(str(update.effective_chat.id)):
        await _handle_photo(update, context)


async def _handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    user = await _who(update)
    if user is None:
        await tg_public.on_photo(update, context)
        return
    # A photo that finds an expired draft starts the new one, so the rest of
    # an album sent with it isn't split across two drafts.
    session, _ = await _current_session(update, chat_id, user)
    if len(session.photo_paths) >= MAX_PHOTOS_PER_DRAFT:
        # An album that reached the cap: its reply (which says so) goes
        # before the refusals of the photos past it, never after them --
        # under review, with its redraft: this photo makes none.
        await _flush_album_ack(session, update.message, redraft=(update, user))
    if await _photo_limit_reached(update, session) or await _disk_full(update):
        return
    if not session.photo_paths and not await _ai_ready(update, chat_id, user):
        return
    if await _photo_budget_spent(update, user):
        return

    dest = _new_temp_path(".jpg")
    await _download(update.message.photo[-1], dest, user)
    try:
        readable = await asyncio.to_thread(is_readable_image, dest)
    except PhotoNotStored as exc:  # busy: the words, and the count back
        await _not_a_photo(update, dest, user, exc.message)
        return
    if not readable:
        await _not_a_photo(update, dest, user)
        return
    # Its location and other metadata removed, the date kept (owner decision
    # D7, review M4): this file is what Gemini reads and what is filed.
    dest = await asyncio.to_thread(strip_metadata, dest)
    session.photo_paths.append(str(dest))
    await _first_photo_in(update, chat_id, session, user)

    caption = (update.message.caption or "").strip()
    if caption:
        parsed = parse_template_reply(caption)
        if parsed:
            if parsed.get("location"): session.location = parsed["location"]
            if parsed.get("incident_datetime"): session.incident_datetime = parsed["incident_datetime"]
            if parsed.get("requested_by"): session.requested_by = parsed["requested_by"]
            if parsed.get("claim_type"): session.claim_type = parsed["claim_type"]
            if parsed.get("vehicle_plate"): session.vehicle_plate = parsed["vehicle_plate"]
            if parsed.get("vehicle_plate") and plate_check_on():
                # After "Fix the plate", a "Vehicle Plate:" caption is its
                # answer, as a typed plate is (flow.caption_answers_fix:
                # review of #129 L3).
                caption_answers_fix(session, parsed["vehicle_plate"])
            if parsed.get("insurer_name"): session.insurer_name = parsed["insurer_name"]
            if parsed.get("workshop_name"): session.workshop_name = parsed["workshop_name"]
            if parsed.get("damaged_side"): session.damaged_side = parsed["damaged_side"]
            # What happened: from a "What happened:" line (parse_template_reply
            # gives the whole caption when there is none); a caption without
            # one ("Vehicle Plate: TST 5555" in review) leaves the story typed
            # before as it is, and only a first one is the caption itself.
            story = parsed.get("description") or caption
            if story != caption or not session.description:
                session.description = story
            # Typed details just now: they win over the AI's reading until
            # the reporter types something after them (flow.build_draft) --
            # in review, only the fields this caption carries
            # (flow.pin_caption_details).
            pin_caption_details(session, parsed)
        else:
            # Words, as typed ones are. After the details (the template sent
            # as an earlier photo's caption) they are a correction, so from
            # then on the AI's reading of the details wins over the typed
            # values, on the first draft too (second review L6, decided:
            # d43619c).
            session.pending_edits.append(caption)
            if settings.telegram_plate_from_words == "on":
                # F4: a caption is never the reporter's typed plate for the
                # plate check (flow.words_plate_taken, review of #139 L1).
                session.caption_edits.add(len(session.pending_edits) - 1)

    _stop_album_ack(session)
    if getattr(update.message, "media_group_id", None) or _chat_full_review(session):
        # One photo of an album: the album gets one reply, once its last
        # photo is in (ALBUM_SECONDS), not one per photo -- and on a draft
        # under review, ONE redraft with every photo, not one AI call each.
        # A chat-owned draft under review takes a photo on its own the same
        # way: photos sent one by one make one more full reading, not one
        # each.
        _album_later(chat_id, session, update)
        return
    if session.stage == Stage.AWAITING_CONFIRMATION:
        # A photo on its own, as before: added and redrafted at once, any
        # album just before it counted in (its redraft, still waiting, was
        # dropped above: this one has every photo).
        await update.message.reply_text(_photos_added_line(session, one=True))
        session.album_resized = 0
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
        return
    # A photo on its own: answered at once, any album just before it
    # counted in (its own reply, still waiting, was dropped above).
    await _photos_received(update.message, session)


def _photos_line(count: int) -> str:
    """"📸 Got N photos": "send more", or at the cap, only the words."""
    if count >= MAX_PHOTOS_PER_DRAFT:
        return f"📸 Got {_photos(count)}. That's the {MAX_PHOTOS_PER_DRAFT}-photo limit; now tell me what happened."
    return f"📸 Got {_photos(count)}. Send more, or tell me what happened."


def _resized_note(session) -> str:
    """How many image files of a batch were replaced by a smaller copy
    (handle_document), on a line of its own; "" when none. A file on its
    own says so in its own reply."""
    n = getattr(session, "album_resized", 0)
    if not n:
        return ""
    return f"\n{n} large photo{' was' if n == 1 else 's were'} resized to save space."


def _photos_added_line(session, one: bool = False) -> str:
    """On a draft under review: "📸 Photo added (N in all)." for a photo
    on its own, as before; "📸 Photos added (N in all)." for an album."""
    what = "Photo added" if one else "Photos added"
    return f"📸 {what} ({len(session.photo_paths)} in all).{_resized_note(session)}"


async def _photos_received(target, session, quietly: bool = False) -> None:
    """"📸 Got N photos", and the template after a draft's first.

    quietly (an album's reply, sent apart from the photo it answers): each
    through _send_quietly -- one more try after a network error, a failure
    logged with its type only, never raised, so a message that flushed it
    still goes on to the draft -- and the template only once "Got N" is
    out, counted as sent only once it is."""
    line = _photos_line(len(session.photo_paths)) + _resized_note(session)
    if not quietly:
        await target.reply_text(line)
        session.album_resized = 0
        if not session.template_sent:
            session.template_sent = True
            await target.reply_text(build_template_prompt(), parse_mode="Markdown")
        return
    if not await _send_quietly(target, line, about="an album's photos"):
        return
    session.album_resized = 0
    if not session.template_sent and await _send_quietly(
        target, build_template_prompt(), about="the report template", parse_mode="Markdown"
    ):
        session.template_sent = True


def _stop_album_ack(session) -> None:
    """Drops the session's album reply that is still waiting, if any. Run
    under the chat lock, so that reply is never half sent."""
    task, session.album_ack = getattr(session, "album_ack", None), None
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()


async def _album_wait() -> None:
    """How long an album's reply waits for its next photo (tests replace
    this, so no test waits on the clock)."""
    await asyncio.sleep(ALBUM_SECONDS)


def _album_later(chat_id: str, session, update: Update) -> None:
    """Starts the wait for an album's one reply (the caller has stopped the
    one before): one photo of an album, or one image file of a batch sent
    together -- both share message.media_group_id. On a draft under review
    the draft now lacks the album's photos until a redraft has them
    (album_redraft_owed): a Confirm makes that redraft first."""
    if session.stage == Stage.AWAITING_CONFIRMATION:
        session.album_redraft_owed = True
    session.album_ack = asyncio.create_task(_album_ack_later(chat_id, session, update))


def _reading_photos_line(session) -> str:
    """An album's reply while a full reading is under way: "Photos added",
    and that they are read after it only when it doesn't have them -- a
    photo sent as one reading ended went to the next one at once (second
    review N4)."""
    line = _photos_added_line(session)
    return f"{line} {CHAT_FULL_BUSY_PHOTOS}" if len(session.photo_paths) > session.full_photos else line


async def _album_ack_later(chat_id: str, session, update: Update) -> None:
    """An album's one reply: ALBUM_SECONDS after its last photo (each one
    cancels the wait before it and starts this again), under the chat lock,
    if the draft is still this one -- a message sent meanwhile has had it
    sent first (_flush_album_ack). Waiting for photos: "Got N photos". On a
    draft under review: "Photos added" and ONE redraft with every photo
    (_album_redraft), where each photo used to make its own AI call."""
    try:
        await _album_wait()
    except asyncio.CancelledError:
        return
    async with _lock_for(chat_id):
        if session.album_ack is not asyncio.current_task():
            return
        session.album_ack = None
        if find_session(chat_id) is not session or not session.photo_paths:
            return
        if _chat_full_reading(session):
            # A full reading is under way: these are read after it
            # (_chat_full_after_read), not now -- unless it has them.
            if await _send_quietly(update.message, _reading_photos_line(session), about="an album's photos"):
                session.album_resized = 0
        elif session.stage == Stage.AWAITING_PHOTOS:
            # Quietly: one reply stands for the whole album now, so a
            # network blip gets one more try; a failure is logged, never
            # raised.
            await _photos_received(update.message, session, quietly=True)
        elif session.stage == Stage.AWAITING_CONFIRMATION:
            await _album_redraft(chat_id, session, update)


async def _album_redraft(chat_id: str, session, update: Update) -> None:
    """An album added to a draft under review, from its timer (under the
    chat lock): "Photos added" and the one redraft, as the album's last
    photo would have had them. Who the sender files as is read again now
    (_who's rule: the database, under the chat lock), so nothing is drafted
    for a Telegram no longer connected to the draft's account. No handler
    is there to catch an error: each is logged with its type only (never
    the request, which names the bot's token), never raised.

    A lookup that fails (a busy database) leaves the redraft owed
    (album_redraft_owed): the person is told, and their next message that
    redrafts (words, a photo or file, a side, insurer or car type tap), or
    a Confirm, makes it. A redraft that fails is owed too (it said why)."""
    try:
        user = await _lookup_who(update)
    except Exception as exc:
        logger.warning("An album's redraft didn't run (%s)", type(exc).__name__)
        if await _send_quietly(update.message, f"{_photos_added_line(session)}\n{ALBUM_NOT_DRAFTED_YET}",
                               about="an album's photos"):
            session.album_resized = 0
        return
    if user is None or user.id != session.carlink_user_id:
        return
    if await _send_quietly(update.message, _photos_added_line(session), about="an album's photos"):
        session.album_resized = 0
    try:
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
    except Exception as exc:
        logger.warning("An album's redraft failed (%s)", type(exc).__name__)


async def _flush_album_ack(session, target, redraft: tuple | None = None) -> bool:
    """An album's reply still waiting, sent now: a message sent after the
    album is answered after the album's reply, as when every photo had one.
    Quietly: if it can't be sent, the message is still handled (its words
    still reach the draft). Whether a reply was waiting (and is stopped).

    On a draft under review: its "Photos added" now, and with redraft (the
    message's (update, user)) the album's redraft too, before the message
    is handled, as the album's timer would have made it. A message that
    redrafts anyway (words for the draft; a side, insurer or car type tap;
    a file that is added) passes none: its own redraft has every photo. A
    Confirm passes none either: _ready_to_confirm makes it, and doesn't
    save without it.

    Only for a reply that was waiting: a redraft still owed with none
    waiting (the timer's failed, or couldn't run) is left to a Confirm or
    a message that redrafts anyway, as the person was told -- never tried
    again by each message that changes nothing (a photo past the cap, a
    button that does nothing), one AI call each."""
    if getattr(session, "album_ack", None) is None:
        return False
    _stop_album_ack(session)
    reading = _chat_full_reading(session)
    if reading and session.photo_paths:
        if await _send_quietly(target, _reading_photos_line(session), about="an album's photos"):
            session.album_resized = 0
    elif session.stage == Stage.AWAITING_PHOTOS and session.photo_paths:
        await _photos_received(target, session, quietly=True)
    elif session.stage == Stage.AWAITING_CONFIRMATION and session.photo_paths:
        if await _send_quietly(target, _photos_added_line(session), about="an album's photos"):
            session.album_resized = 0
    if redraft is not None and not reading:
        update, user = redraft
        await _owed_redraft(session, update, user)
    return True


async def _owed_redraft(session, update: Update, user: Linked) -> None:
    """An album's redraft still owed on the draft under review
    (album_redraft_owed), made now."""
    if session.album_redraft_owed and session.stage == Stage.AWAITING_CONFIRMATION and session.photo_paths:
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)


async def _ready_to_confirm(session, target, update: Update, user: Linked) -> bool:
    """Before a Confirm saves the draft under review: whether the draft has
    every photo an album added. A redraft still owed (album_redraft_owed:
    the album's timer still waiting, or its redraft failed or couldn't run)
    is made now. If it can't be (the AI failing or off, an account's one AI
    turn busy), nothing is saved: the person is told, and the redraft is no
    longer owed -- a second Confirm saves the draft as it is, as they were
    told; a message tries the update again.

    A chat-owned draft: never while its reading is under way (answered at
    once); with new photos, their reading first (it answers by itself, or
    a light correction shows them) and nothing saved -- the person sees the
    draft with them, then Confirms again (review L1)."""
    if getattr(session, "full_draft_id", None):
        if _chat_full_reading(session):
            if target is not None:
                await target.reply_text(CHAT_FULL_BUSY)
            return False
        if len(session.photo_paths) > session.full_photos:
            await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
            return False
        session.album_redraft_owed = False
        return True
    if not getattr(session, "album_redraft_owed", False):
        return True
    if await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user):
        return True
    session.album_redraft_owed = False
    if target is not None:
        await target.reply_text(ALBUM_NOT_IN_DRAFT)
    return False


@_private_only
async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    async with _lock_for(str(update.effective_chat.id)):
        chat_id = str(update.effective_chat.id)
        user = await _who(update)
        if user is None:
            await tg_public.on_document(update, context)  # files: never from the public
            return
        session, _ = await _current_session(update, chat_id, user)
        doc = update.message.document
        if not doc:
            return
        # Image files sent together share media_group_id, as an album's
        # photos do, and are answered as an album is (_album_later). On a
        # chat-owned draft under review or being read, a file on its own
        # waits the same way: files picked one at a time make one more
        # reading, not one each (review M2).
        batch = getattr(update.message, "media_group_id", None) or _chat_full_review(session)
        at_cap = len(session.photo_paths) >= MAX_PHOTOS_PER_DRAFT
        flushed = False
        if not batch or at_cap:
            # A file on its own: any album's reply still waiting goes first
            # -- under review without its redraft: the file's own covers
            # both, and only a file refused makes the album's (below). One
            # of a batch that reached the cap: its reply (which says so)
            # before the refusals of the files past it, and its redraft.
            flushed = await _flush_album_ack(session, update.message, redraft=(update, user) if at_cap else None)
        resized = await _add_document(update, session, chat_id, user, doc)
        if resized is None:
            # Refused: the redraft of the album whose reply was just sent
            # (at the cap, the flush made it).
            if flushed and not at_cap:
                await _owed_redraft(session, update, user)
            return

        if batch:
            # One file of a batch: the batch gets one "Got N photos" -- under
            # review, one "Photos added" and ONE redraft -- once its last
            # file is in, not a reply (and an AI call) per file.
            if resized:
                session.album_resized += 1
            _stop_album_ack(session)
            _album_later(chat_id, session, update)
            return
        note = f" ({PHOTO_RESIZED[0].lower()}{PHOTO_RESIZED[1:]}.)" if resized else ""
        await update.message.reply_text(f"📄 Got {doc.file_name or 'your file'}: added to this report as a photo.{note}")
        if session.stage == Stage.AWAITING_CONFIRMATION:
            await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
        elif not session.template_sent:
            session.template_sent = True
            await update.message.reply_text(build_template_prompt(), parse_mode="Markdown")


async def _add_document(update: Update, session, chat_id: str, user: Linked, doc) -> bool | None:
    """An image file into the chat's draft (under the chat lock): whether it
    was made smaller to be kept, or None when it was refused -- not an
    image, the draft or the disk full, no AI, the hourly count spent, or a
    file that can't be read or kept -- each said to the person."""
    ext = DOCUMENT_EXTENSIONS.get((doc.mime_type or "").lower())
    if not ext:
        await update.message.reply_text(
            "Sorry, I can only use photos (JPG, PNG, WebP or HEIC). Please send this as a photo or an image file."
        )
        return None
    if await _photo_limit_reached(update, session) or await _disk_full(update):
        return None
    if not session.photo_paths and not await _ai_ready(update, chat_id, user):
        return None
    if await _photo_budget_spent(update, user):
        return None
    dest = _new_temp_path(ext)
    await _download(doc, dest, user)
    # An image FILE keeps its full size (a Telegram "photo" is scaled
    # down to 2560 px). A bomb (storage/files.photo_bomb, by its header)
    # is dropped before anything decodes it (review H1); a photo over
    # MAX_PHOTO_PIXELS is replaced by its smaller copy (owner, 29 Nov). One
    # dropped, or that can't be made smaller now, is given back to the
    # hourly count as a failed download is.
    try:
        refusal = PHOTO_TOO_LARGE if await asyncio.to_thread(photo_bomb, dest) else None
        # A picture Pillow can open (Pillow's and libheif's own limits
        # first) before anything else reads it (review D2).
        if refusal is None and not await asyncio.to_thread(is_readable_image, dest):
            refusal = NOT_A_PHOTO
    except PhotoNotStored as exc:  # no open slot in time: busy
        refusal = exc.message
    shrunk = None
    if refusal is None:
        try:
            shrunk = await asyncio.to_thread(shrink_oversized, dest)
        except PhotoNotStored as exc:
            refusal = exc.message
    if refusal is not None:
        dest.unlink(missing_ok=True)
        if user.unvetted:
            limits.photo_uploads.refund(user.id)
        await update.message.reply_text(refusal)
        return None
    if shrunk is not None:
        dest = shrunk
    # An image FILE keeps its EXIF (a Telegram "photo" has none): its
    # location and the rest removed, the date kept (owner decision D7,
    # review M4) -- this file is what Gemini reads and what is filed.
    dest = await asyncio.to_thread(strip_metadata, dest)
    session.photo_paths.append(str(dest))
    await _first_photo_in(update, chat_id, session, user)

    caption = (update.message.caption or "").strip()
    if caption:
        session.pending_edits.append(caption)
        if settings.telegram_plate_from_words == "on":
            # F4: an image file's caption, words as it is, is never the
            # reporter's typed plate for the plate check (flow.
            # words_plate_taken, review of #139 L1).
            session.caption_edits.add(len(session.pending_edits) - 1)
    return shrunk is not None


@_private_only
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    async with _lock_for(str(update.effective_chat.id)):
        await _handle_text(update, context)


def _public_only(public_handler):
    """A message only the public form takes (a contact card, a location
    pin, anything else that isn't text, a photo or a file): from staff it is
    ignored, as before P6."""

    @_private_only
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        async with _lock_for(str(update.effective_chat.id)):
            if await _who(update) is None:
                await public_handler(update, context)

    handler.__name__ = handler.__qualname__ = f"handle_{public_handler.__name__.removeprefix('on_')}"
    return handler


handle_contact = _public_only(tg_public.on_contact)
handle_location = _public_only(tg_public.on_location)
handle_other = _public_only(tg_public.on_other)


async def _handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = str(update.effective_chat.id)
    text = (update.message.text or "").strip()
    user = await _who(update)
    if user is None:
        # A bare code, only in the exact XXXX-XXXX shape -- a plate
        # (SJB8762M) or a word (STANDARD) never is one (agent6 M6) -- only
        # from a Telegram with no account, no staff draft and no public form
        # open, and never in a forwarded message (H2).
        existing = find_session(chat_id)
        drafting = existing is not None and (
            existing.public is not None or bool(existing.photo_paths) or existing.draft is not None
        )
        if looks_like_code(text) and not _forwarded(update.message) and not drafting:
            await _offer_link(update, normalize_code(text), None)
            return
        await tg_public.on_text(update, context)
        return
    session, stale = await _current_session(update, chat_id, user)
    if stale:
        return  # meant for the draft just thrown away
    # Under review, words for the draft redraft below with every photo; a
    # Confirm saves only a draft that has an album's photos
    # (_ready_to_confirm).
    await _flush_album_ack(session, update.message)
    if _chat_full_reading(session):
        # Answered at once (review M5): words laid over a draft about to
        # change would be lost; the reading replies when it's done.
        await update.message.reply_text(CHAT_FULL_BUSY)
        return

    if session.stage == Stage.AWAITING_CONFIRMATION:
        if plate_check_on() and await _plate_text(update, session, text, user):
            return  # the plate question's (M4): a typed Yes, or the plate after "Fix the plate"
        if await _list_text(update, session, text, user):
            return  # a typed Yes or No to the open list question (QA-G2-3), never a Confirm
        if text.lower() in CONFIRM_WORDS:
            if await _ready_to_confirm(session, update.message, update, user):
                await finalize_report(update, session, chat_id, user)
            return
        # INTAKE_USER_FIELDS on: a "Workshop:" line is applied as typed and
        # said back, or the hint to send one (flow.correction_workshop);
        # off: nothing.
        reply = correction_workshop(session, text)
        if reply:
            await update.message.reply_text(reply)
        session.pending_edits.append(text)
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
        return

    if not session.photo_paths:
        if settings.telegram_full_detection and chat_id in _detecting:
            # Words meant for the report being read: it's on the website now.
            await update.message.reply_text(STILL_READING, link_preview_options=NO_PREVIEW)
            return
        await update.message.reply_text(PHOTO_FIRST)
        return

    parsed = parse_template_reply(text)
    if parsed:
        if parsed.get("location"): session.location = parsed["location"]
        if parsed.get("incident_datetime"): session.incident_datetime = parsed["incident_datetime"]
        # The template's printed facts (flow.TEMPLATE_PROMPT): requested by
        # and type of claim go to the cover page / insurance details.
        if parsed.get("requested_by"): session.requested_by = parsed["requested_by"]
        if parsed.get("claim_type"): session.claim_type = parsed["claim_type"]
        if parsed.get("vehicle_plate"): session.vehicle_plate = parsed["vehicle_plate"]
        if parsed.get("damaged_side"): session.damaged_side = parsed["damaged_side"]
        if parsed.get("insurer_name"): session.insurer_name = parsed["insurer_name"]
        if parsed.get("workshop_name"): session.workshop_name = parsed["workshop_name"]
        description = parsed.get("description") or text
        # The typed details, now: a caption sent before them can't correct
        # them, so they win over a plate or date the AI reads off a photo
        # (flow.build_draft). One sent after them (after a template sent as
        # a caption) is a correction the AI applies: only the template moves
        # this, never words alone.
        session.edits_before_details = len(session.pending_edits)
    else:
        description = text

    session.description = description
    # With the photos' captions, as every redraft has them
    # (combined_description): a caption sent after the template caption
    # ("sorry plate is TST 9999") is applied on the first draft too. With
    # no caption, the description alone, as before.
    await draft_and_reply(update, session, combined_description(session), user=user)


def _case_id_for(session) -> str:
    """The id this chat's case will be saved under, made with its first
    draft, so the AI run log's rows for the draft (_draft_logged) are the
    case's once Confirm saves it -- as a wizard draft and its case share
    one id. Kept on the session object itself, which is the chat's whole
    draft: a new one (after a save, /cancel, a stale draft) starts again."""
    case_id = getattr(session, "ai_case_id", None)
    if not case_id:
        case_id = gen_id()
        session.ai_case_id = case_id
    return case_id


def _draft_logged(description: str, session, actor: AiActor, report_id: str, photos: list | None = None,
                  kind: str = "redraft"):
    """build_draft as one run of the AI run log (ai/runs.py), kind
    "redraft" on every call -- the first draft too: each is a whole draft
    from every photo and the words so far. Runs in the worker thread, so
    the log's collector sees the call's tries and its writes stay off the
    event loop. photos: [(the case's label, the file)] to read instead of
    the chat's own, and kind runs.CHAT_CORRECTION_KIND (a chat-owned
    draft's correction: _chat_full_correct, not a reading of the case)."""
    with runs.recorded(report_id, kind, actor) as run:
        if photos is not None:
            run.photos_sent = [label for label, _ in photos]
            result = build_draft(description, [path for _, path in photos], session, actor=actor)
            run.parts_found = len(result.draft.damage_summary or [])
            return result
        # Every photo goes, labelled P01, P02... in order (extraction._build_input).
        run.photos_sent = [photo_label(i) for i in range(len(session.photo_paths))]
        result = build_draft(description, session.photo_paths, session, actor=actor)
        run.parts_found = len(result.draft.damage_summary or [])
    return result


def _photos(n: int) -> str:
    return f"{n} photo{'' if n == 1 else 's'}"


def _progress_line(photos: int, redrafting: bool, queued: float) -> str:
    """"✍️ Reading 12 photos… about 1 min" (P2): what the draft is doing and
    about how long it takes, the AI's queue included."""
    seconds = DRAFT_BASE_SECONDS + DRAFT_SECONDS_PER_PHOTO * photos + max(queued, 0.0)
    what = f"Updating the draft ({_photos(photos)})" if redrafting else f"Reading {_photos(photos)}"
    busy = " (the AI is busy right now)" if queued >= 5 else ""
    return f"✍️ {what}… about {max(1, math.ceil(seconds / 60))} min{busy}"


async def draft_and_reply(update: Update, session, description: str, redrafting: bool = False, *, user: Linked) -> bool:
    """Step 7: drafts on this person's AI (user.actor: their own key, or the
    company's if they may use it). An unvetted account gets one AI request
    at a time, as on the dashboard (api/limits.ai_running, this process's
    own record: the chat lock already keeps one Telegram to one at a time).

    With settings.telegram_full_detection (contract 10), the report goes to
    the website's intake pipeline instead (_detect_and_reply). With
    settings.telegram_chat_full_detection (only while that is off), the
    pipeline reads it and the chat keeps it (_chat_full_draft).

    True only when session.draft was updated (it then has every photo and
    word so far: no album's redraft is owed any more); False when it wasn't
    -- the AI busy, off or failing, or the report handed to the website --
    each said to the person."""
    if settings.telegram_full_detection:
        await _detect_and_reply(update, session, user=user)
        return False
    if _chat_full_for(session):
        return await _chat_full_draft(update, session, description, redrafting, user=user)
    return await _light_draft_and_reply(update, session, description, redrafting, user=user)


def _log_draft_failure(exc: BaseException) -> None:
    """A drafting call that failed, logged with its type and where, never
    its text: an error's text can carry a request, and with it a key (as
    _on_error). Today's AI allowance used up, or the staging lane's cap
    (quota_guard.day_stopped), is an expected stop, not a fault: a WARNING
    with no traceback (QA-G3-5), so a "0 ERROR lines" check stays clean;
    every other failure is still an ERROR -- a staging lane refused for its
    set-up (no shared folder) too (review R2 of #155)."""
    if quota_guard.day_stopped(exc):
        logger.warning("AI drafting stopped: today's AI allowance is used up (%s)", type(exc).__name__)
        return
    logger.error("AI drafting failed (%s)\n%s", type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)))


async def _light_draft_and_reply(update: Update, session, description: str, redrafting: bool = False, *,
                                 user: Linked, claim: bool = True) -> bool:
    """draft_and_reply's own drafting: one drafting call (flow.build_draft).
    claim False: an unvetted account's one AI request at a time is already
    held for it (a full reading it fell back from, still running)."""
    msg_target = _reply_target(update)
    actor = user.actor
    # The reporter's plate before this draft, and whether build_draft tells
    # the AI it (as a known fact: once there are messages) -- the plate
    # check's: a read equal to the plate it was told is the plate given
    # back, never counted (flow.check_plate).
    plate_before = session.vehicle_plate
    plate_told = bool(session.pending_edits)
    claimed = claim and user.unvetted
    if claimed and not limits.ai_running.claim(user.id):
        if msg_target:
            await msg_target.reply_text(STILL_DRAFTING)
        return False

    def _queued_seconds() -> float:
        try:
            first = resolve_keys(actor)[0]
        except AiUnavailable:
            return 0.0  # no key at all: the drafting call below says so
        return estimate_wait(first.rate_limit_id)

    try:
        queued = await asyncio.to_thread(_queued_seconds)
        # Today's AI allowance known used up already (the stores, no AI call:
        # _day_spent_until): no "✍️ Reading 1 photo… about 1 min" just before
        # the "used up" note this draft's failure brings (#151's staging C1).
        # The drafting call still runs -- it sends nothing, every try skipped
        # -- so its run log, log line and reply are as before.
        if msg_target and await asyncio.to_thread(_day_spent_until, actor) is None:
            await msg_target.reply_text(_progress_line(len(session.photo_paths), redrafting, queued))
        result = await asyncio.to_thread(_draft_logged, description, session, actor, _case_id_for(session))
    except AiUnavailable as exc:
        # Their AI went off mid-draft (key removed or failing, tick taken
        # away): said plainly, and the draft and photos stay for a retry.
        if msg_target:
            await msg_target.reply_text(_ai_off_text(exc), link_preview_options=NO_PREVIEW)
        return False
    except Exception as exc:
        # Its type and where, never its text: an error's text can carry a
        # request, and with it a key (as _on_error).
        _log_draft_failure(exc)
        if msg_target:
            await msg_target.reply_text(await asyncio.to_thread(_draft_failed_text, exc, user.actor))
        return False
    finally:
        if claimed:
            limits.ai_running.release(user.id)

    session.draft = result.draft
    session.ai_draft = result.ai_draft
    session.stage = Stage.AWAITING_CONFIRMATION
    session.album_redraft_owed = False
    session.summary_message = {"new": list(getattr(result, "new_from_photos", None) or [])}
    # settings.telegram_plate_from_words on (F4): the plate the reporter's
    # typed words just gave, said before the new draft as after "Fix the
    # plate" (flow.words_plate_taken, review of #139 L2). Off: None.
    words_plate = getattr(result, "words_plate", None)
    plate_set = (words_plate_taken(session, plate_before, words_plate)
                 if settings.telegram_plate_from_words == "on" else None)
    # settings.telegram_plate_check on (M4): the plate given against the
    # plate the AI read, on the draft (its PDF line) and asked once per pair
    # after the summary (flow.check_plate). Off: nothing, as before.
    plate_ask = check_plate(session, result.ai_draft, plate_before, plate_told,
                            words_plate=words_plate) if plate_check_on() else None
    if msg_target:
        if plate_set:
            # Quietly (review of #139 R2-L1): a failed send costs only this
            # line, never the summary and plate question below.
            await _send_quietly(msg_target, PLATE_SET.format(plate=_shown_plate(plate_set)),
                                about="the plate set from words")
        await _send_draft(msg_target, session, user, result.summary_text)
        await _ask_removals(msg_target, session)
        if plate_ask:
            await _ask_plate(msg_target, session, plate_ask)
    return True


def _draft_text(session, user: Linked, summary_text: str, plain: bool = False) -> str:
    """The draft's message: who it files as, the summary, the button hints.
    The account is named, and an unchecked one said to be so (M2): filing
    into a look-alike signup is what a phished link is for."""
    warning = f"\n{UNVETTED_WARNING}" if user.unvetted else ""
    filing_as = user.filing_label or user.label
    if not plain:
        filing_as = escape_markdown(filing_as)
    return f"👤 Filing as {filing_as}{warning}\n\n{summary_text}{_button_hints(session)}"


async def _send_draft(msg_target, session, user: Linked, summary_text: str) -> None:
    """The draft's summary with its buttons (Confirm, a side, a car type).
    Which message it is is kept (session.summary_message): a tap on a
    question edits it in place (_refresh_summary)."""
    if plate_check_on():
        session.plate_check.latest = False  # a newer summary than the plate question (M4)
    keyboard = _build_inline_keyboard(session)
    try:
        sent = await msg_target.reply_text(_draft_text(session, user, summary_text), parse_mode="Markdown",
                                           reply_markup=keyboard)
    except BadRequest:
        logger.warning("Draft summary failed to parse as Markdown; sending unformatted")
        sent = await msg_target.reply_text(_draft_text(session, user, summary_text, plain=True), reply_markup=keyboard)
    session.summary_message = {**(getattr(session, "summary_message", None) or {}),
                               "chat_id": getattr(sent, "chat_id", None), "message_id": getattr(sent, "message_id", None)}


async def _refresh_summary(query, msg_target, session, user: Linked) -> None:
    """The draft's summary after a tap changed the list (round 4 L1): the
    message with the Confirm keyboard edited in place, its text and its
    keyboard, the "New from your photos" line kept for the parts still
    listed; one new summary when it can't be edited."""
    shown = getattr(session, "summary_message", None) or {}
    listed = {item_source(item.model_dump()) for item in session.draft.damage_summary or []}
    summary = summarize(session.draft, [name for name in shown.get("new") or [] if name in listed])
    keyboard = _build_inline_keyboard(session)
    if shown.get("chat_id") is not None and shown.get("message_id") is not None:
        for plain in (False, True):
            try:
                await query.get_bot().edit_message_text(
                    _draft_text(session, user, summary, plain), chat_id=shown["chat_id"],
                    message_id=shown["message_id"], parse_mode=None if plain else "Markdown", reply_markup=keyboard,
                )
                return
            except BadRequest as exc:
                if "not modified" in str(exc).lower():
                    return
                logger.warning("The draft summary wasn't edited (%s)", type(exc).__name__)
            except Exception as exc:
                logger.warning("The draft summary wasn't edited (%s)", type(exc).__name__)
                break
    if msg_target:
        await _send_draft(msg_target, session, user, summary)


def _asked_part(session, key: str) -> str:
    """The part a question is about, as the summary names it (or named it,
    for one a tap took off)."""
    for item in getattr(session.draft, "damage_summary", None) or []:
        data = item.model_dump()
        if item_key(data) == key:
            return item_source(data)
    record = (getattr(session, "removed_by_tap", None) or {}).get(key)
    if record and record.get("item"):
        return item_source(record["item"])
    return key


def _questions(session) -> list[tuple[str, str]]:
    """This draft's questions in order, (kind, key): "off" -- "Take <part>
    off the list?" (flow._removal_asks) -- then "back" -- "Put <part> back
    on the list?", for a part a tap took off that words seem to put back
    (build_draft, round 4 H1)."""
    return ([("off", key) for key in getattr(session, "removal_asks", None) or []]
            + [("back", key) for key in getattr(session, "return_asks", None) or []])


async def _ask_removals(msg_target, session) -> None:
    """The draft's questions (_questions, at most flow.MAX_REMOVAL_ASKS),
    each with Yes / No (_removal_tap). Plain text: a part's name is the
    AI's, and may hold Markdown. A question that can't be sent is logged
    (its error's type only) and counts as answered No: the draft is stored
    either way, and the list stays as it is. Words that asked about more
    parts than that (session.asks_cut): a plain note after them, ASKS_CUT
    (small batch 11). Each question's message is kept
    (session.removal_asked_in): a typed answer edits it (_list_text)."""
    if plate_check_on() and _questions(session):
        session.plate_check.latest = False  # a newer question than the plate question (M4)
    session.removal_asked_in = {}
    for index, (kind, key) in enumerate(_questions(session)):
        tap = f"{REMOVE_TAP}{session.removal_round}:{index}:"
        if kind == "off":
            ask, yes, no = REMOVE_ASK, (REMOVE_YES, "y"), (REMOVE_NO, "n")
        else:
            ask, yes, no = RETURN_ASK, (RETURN_YES, "b"), (RETURN_NO, "k")
        markup = InlineKeyboardMarkup([[InlineKeyboardButton(yes[0], callback_data=tap + yes[1]),
                                        InlineKeyboardButton(no[0], callback_data=tap + no[1])]])
        try:
            sent = await msg_target.reply_text(ask.format(part=_asked_part(session, key)), reply_markup=markup)
            where = (getattr(sent, "chat_id", None), getattr(sent, "message_id", None))
            if None not in where:
                session.removal_asked_in[index] = where
        except Exception as exc:
            logger.warning("A question about the list wasn't sent (%s)", type(exc).__name__)
            session.removal_answers = {**(getattr(session, "removal_answers", None) or {}), index: no[1]}
    if getattr(session, "asks_cut", False) and _questions(session):
        try:
            await msg_target.reply_text(ASKS_CUT.format(count=MAX_REMOVAL_ASKS))
        except Exception as exc:
            logger.warning("The note after the questions wasn't sent (%s)", type(exc).__name__)


# A tap's data: REMOVE_TAP, the round (8 hex), the question's place (one or
# two ASCII digits) and the answer -- y (Yes), n (No) or u (Undo) to "Take
# ... off", b (Yes) or k (No) to "Put ... back" -- anything else is no
# question of this draft's (round 3 L2: "²" is a digit to str.isdigit).
_REMOVE_DATA = re.compile(re.escape(REMOVE_TAP) + r"([0-9a-f]{8}):([0-9]{1,2}):([ynubk])")
_ANSWERS = {"off": "ynu", "back": "bk"}
# The answers a tap can give, by the question's state: open (None) -> y or
# n, or b or k; taken off (y) -> u (Undo). Anything else: answered already.
_REMOVE_MOVES = {(None, "y"), (None, "n"), ("y", "u"), (None, "b"), (None, "k")}


def _removal_question(session, data: str):
    """(index, kind, key, answer) of a tap on one of this draft's
    questions, or None (an earlier draft's, a chat-owned draft's, an answer
    that isn't one to that question, or not one at all)."""
    found = _REMOVE_DATA.fullmatch(data or "")
    if session is None or found is None or session.draft is None or getattr(session, "full_draft_id", None):
        return None
    questions = _questions(session)
    index, answer = int(found.group(2)), found.group(3)
    if found.group(1) != getattr(session, "removal_round", "") or index >= len(questions):
        return None
    kind, key = questions[index]
    if answer not in _ANSWERS[kind]:
        return None
    return index, kind, key, answer


def _removal_toast(chat_id: str, data: str) -> str | None:
    """The tap's quick answer, before the chat lock: "Already answered." for
    a second tap on a question of this draft (round 3 L1); None otherwise
    (_removal_tap says the rest under the lock)."""
    session = find_session(chat_id)
    question = _removal_question(session, data)
    if question is None:
        return None
    index, _, _, answer = question
    state = (getattr(session, "removal_answers", None) or {}).get(index)
    return None if (state, answer) in _REMOVE_MOVES else REMOVE_ANSWERED


async def _edit_question(query, text: str, markup=None) -> None:
    """The question's message, in place: its answer, and Undo after a Yes
    (round 3 L1). Said as a reply when it can't be edited (too old)."""
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except Exception:
        if query.message is not None:
            await query.message.reply_text(text, reply_markup=markup)


async def _removal_tap(update: Update, session, data: str, user: Linked) -> None:
    """A tap on one of the draft's questions (_ask_removals).

    "Take <part> off the list?":
    * Yes: the part off the draft under review (flow.take_off: no AI call,
      kept off after new photos and words too), and the question becomes
      "Removed: <part>" with one button, ↩ Undo;
    * No: it stays, and the question becomes "Kept: <part>" (not asked again
      unless new words say it's out);
    * Undo: the part back as it was (flow.put_back), "Put back: <part>".

    "Put <part> back on the list?" (round 4 H1):
    * Yes: back as it was (flow.put_back), "Put back: <part>";
    * No: it stays off, "Left off: <part>".

    A tap that changes the list edits the summary with the Confirm keyboard
    in place (_refresh_summary, round 4 L1). A tap on an earlier draft's
    question, or a chat-owned draft's (its words never take a part off),
    changes nothing and says so; a second tap on an answered one was told
    "Already answered." before the lock (_removal_toast) and changes
    nothing."""
    query = update.callback_query
    msg_target = _reply_target(update)
    question = _removal_question(session, data)
    if question is None:
        if msg_target:
            await msg_target.reply_text(REMOVE_STALE)
        return

    async def edit(text: str, markup=None) -> None:
        await _edit_question(query, text, markup)

    await _answer_question(session, question, edit, query, msg_target, user)


async def _answer_question(session, question, edit, bot_from, msg_target, user: Linked) -> None:
    """One answer to one of the draft's questions, (index, kind, key,
    answer) as _removal_question gives it, by _removal_tap's rules: the
    answer said through edit(text, markup); the summary edited in place
    through bot_from's bot (a tap, or the typed message: _list_text)."""
    index, _, key, answer = question
    answers = session.removal_answers = dict(getattr(session, "removal_answers", None) or {})
    if (answers.get(index), answer) not in _REMOVE_MOVES:
        return  # answered already: the toast said so
    part = _asked_part(session, key)
    if answer == "y":
        if not take_off(session, key):
            await edit(REMOVE_STALE)
            return
        answers[index] = answer
        undo = f"{REMOVE_TAP}{session.removal_round}:{index}:u"
        await edit(REMOVE_DONE.format(part=part),
                   InlineKeyboardMarkup([[InlineKeyboardButton(REMOVE_UNDO, callback_data=undo)]]))
    elif answer in ("u", "b"):
        if not put_back(session, key):
            await edit(REMOVE_STALE)
            return
        answers[index] = answer
        await edit(REMOVE_UNDONE.format(part=part))
    else:
        answers[index] = answer
        await edit((REMOVE_KEPT if answer == "n" else RETURN_LEFT).format(part=part))
        return  # the list is as the summary shows it
    await _refresh_summary(bot_from, msg_target, session, user)


async def _list_text(update: Update, session, text: str, user: Linked) -> bool:
    """A message under review, after the plate question's (_plate_text) and
    before a Confirm word: True when it was a typed Yes or No while the
    draft's list questions are open, and was taken here (QA-G2-3) -- "yes"
    and "ok" are Confirm words too, and used to file the report with the
    part still listed.
    * one question open: its answer, as its tap would be (_answer_question):
      the question edited in place, its buttons gone, and the answer said
      again below with how to file (Undo on it, after a Yes);
    * more than one open: LIST_TAP_IT, nothing else -- which one is meant
      isn't known; the same for "keep it" to a "Put X back?" question,
      which could mean either (LIST_KEEP_WORDS).
    "confirm" (not a Yes here) still files, as does the button. The words
    are read as the plate question reads them (lower case, marks as
    spaces), by its own code here: M4's runs only while its switch is on."""
    if session.draft is None or getattr(session, "full_draft_id", None):
        return False
    questions = _questions(session)
    answers = getattr(session, "removal_answers", None) or {}
    open_now = [index for index in range(len(questions)) if answers.get(index) is None]
    if not open_now:
        return False
    said = " ".join(re.sub(r"[.!,;:]+", " ", (text or "").lower().replace("’", "'")).split())
    yes = said in PLATE_YES_WORDS
    keep = said in LIST_KEEP_WORDS
    if not yes and not keep and said not in LIST_NO_WORDS:
        return False
    index = open_now[0]
    kind, key = questions[index]
    # "keep it" is a No to "Take X off?" only; to "Put X back?" it could
    # mean either (review L3 of PR #151).
    if len(open_now) > 1 or (keep and kind != "off"):
        await update.message.reply_text(LIST_TAP_IT)
        return True
    answer = ("y" if yes else "n") if kind == "off" else ("b" if yes else "k")
    asked_in = (getattr(session, "removal_asked_in", None) or {}).get(index)
    said_back: dict = {}

    async def edit(words: str, markup=None) -> None:
        said_back.update(words=words, markup=markup)
        if not asked_in:
            return
        try:
            await update.message.get_bot().edit_message_text(words, chat_id=asked_in[0], message_id=asked_in[1],
                                                             reply_markup=None)
        except Exception as exc:
            logger.warning("A question about the list wasn't edited (%s)", type(exc).__name__)

    await _answer_question(session, (index, kind, key, answer), edit, update.message, update.message, user)
    if said_back:
        words = said_back["words"]
        await update.message.reply_text(words if words == REMOVE_STALE else LIST_ANSWERED.format(answer=words),
                                        reply_markup=said_back["markup"])
    return True


def _shown_plate(plate) -> str:
    text = " ".join(str(plate or "").split())
    return text if len(text) <= PLATE_SHOWN_MAX else text[:PLATE_SHOWN_MAX - 1] + "…"


async def _ask_plate(msg_target, session, plate) -> None:
    """The plate question (settings.telegram_plate_check on; flow.
    check_plate): "... Is <plate> right?" [✅ Yes, it's right] [Fix the
    plate] (_plate_tap), plain text -- the plate is the reporter's own
    typing. One that can't be sent is logged (its error's type only); the
    draft and its PDF line stand either way."""
    tap = f"{PLATE_TAP}{session.plate_check.round}:"
    markup = InlineKeyboardMarkup([[InlineKeyboardButton(PLATE_YES, callback_data=tap + "y"),
                                    InlineKeyboardButton(PLATE_FIX, callback_data=tap + "f")]])
    try:
        sent = await msg_target.reply_text(PLATE_ASK.format(plate=_shown_plate(plate)), reply_markup=markup)
    except Exception as exc:
        logger.warning("The plate question wasn't sent (%s)", type(exc).__name__)
        return
    check = session.plate_check
    check.asked_in = (getattr(sent, "chat_id", None), getattr(sent, "message_id", None))
    check.latest = True


async def _edit_plate_question(update: Update, session, text: str) -> None:
    """The plate question's message, in place, after a typed answer (review
    R2-L4): its answer, the buttons gone -- as a tap leaves it. One that
    can't be edited stays as it was (a tap on it is "Already answered.")."""
    chat_id, message_id = session.plate_check.asked_in or (None, None)
    if chat_id is None or message_id is None:
        return
    try:
        await update.message.get_bot().edit_message_text(text, chat_id=chat_id, message_id=message_id,
                                                         reply_markup=None)
    except Exception as exc:
        logger.warning("The plate question wasn't edited (%s)", type(exc).__name__)


def _said_plainly(text: str) -> str:
    """A short message as PLATE_YES_WORDS has it: lower case, marks as
    spaces, one space between words ("Yes, it's right!" -> "yes it's
    right")."""
    text = (text or "").lower().replace("’", "'")
    return " ".join(re.sub(r"[.!,;:]+", " ", text).split())


async def _plate_text(update: Update, session, text: str, user: Linked) -> bool:
    """A message under review, settings.telegram_plate_check on, before
    anything else reads it; True when this took it (the plate question's),
    False when it is read as before -- after the PLATE_IF_FIX line, if any.

    The question open and unanswered (flow.plate_question_open):
    * a bare "yes" / "ok" / "betul" ... (PLATE_YES_WORDS), the question the
      bot's latest (PlateCheck.latest: no summary or list question after
      it): its Yes -- the plate confirmed (flow.confirm_plate), the question
      edited in place, said so with how to file. Never a Confirm (review
      M1). Not the latest: PLATE_TAP_IT, nothing else (review R2-M1: it may
      answer the newer question or the summary -- never a made-up "reporter
      confirmed");
    * a bare "no" / "salah" / "wrong" ... (PLATE_NO_WORDS), the latest: its
      "Fix the plate" (review R2-L2); not the latest: words, as before.
    After "Fix the plate" (fix_waiting; "confirm" and the Confirm & save
    button still file):
    * a message with a plate given as theirs (flow.plate_after_fix): the
      plate given again -- its Yes, no AI call (review R2-L3); another --
      set at once, also on the draft under review (flow.take_typed_plate),
      "Plate set to", and one redraft -- the plate typed counts as
      confirmed: no question for it after the redraft (trial 20 Dec
      2026). A message with more than the plate
      (flow.plate_only: "TST 9999, also the left wing mirror is broken", a
      template with a "Workshop:" line) is words too, kept before the
      plate's pin so the plate typed still wins (review R2-M3);
    * a bare "yes" / "ok": PLATE_JUST_PLATE, still waiting (once);
    * any other message: words, as always, with PLATE_IF_FIX (once) -- the
      next message with a plate is still taken; after it, none."""
    check = session.plate_check
    said = _said_plainly(text)
    if said in PLATE_YES_WORDS | PLATE_NO_WORDS and plate_question_open(session):
        if not check.latest:
            if said in PLATE_YES_WORDS:
                await update.message.reply_text(PLATE_TAP_IT)
                return True
            return False
        if said in PLATE_YES_WORDS:
            confirm_plate(session)
            await _edit_plate_question(update, session, PLATE_NOTED.format(plate=_shown_plate(check.asked_plate)))
            await update.message.reply_text(PLATE_NOTED_TYPED.format(plate=_shown_plate(check.asked_plate)))
        else:
            fix_plate(session)
            await _edit_plate_question(update, session, PLATE_TYPE_IT)
            await update.message.reply_text(PLATE_TYPE_IT)
        return True
    if not check.fix_waiting or (text.lower() in CONFIRM_WORDS and said not in PLATE_YES_WORDS):
        return False
    plate = plate_after_fix(session, text)
    if plate:
        check.fix_waiting = False
        words = not plate_only(text, plate)
        same = is_plate_given(session, plate)
        if same:
            confirm_plate(session)
            await update.message.reply_text(PLATE_NOTED_TYPED.format(plate=_shown_plate(check.asked_plate)))
            if not words:
                return True
        if words:
            # As any message under review (below in _handle_text), before
            # the plate's pin: the plate typed wins over these words.
            reply = correction_workshop(session, text)
            if reply:
                await update.message.reply_text(reply)
            session.pending_edits.append(text)
        if not same:
            take_typed_plate(session, plate)
            await update.message.reply_text(PLATE_SET.format(plate=_shown_plate(plate)))
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
        return True
    if check.fix_reminded:
        check.fix_waiting = False
        return False
    check.fix_reminded = True
    if said in PLATE_YES_WORDS:
        await update.message.reply_text(PLATE_JUST_PLATE)
        return True
    await update.message.reply_text(PLATE_IF_FIX)
    return False


# A plate question's tap: PLATE_TAP, its token (8 hex) and the answer.
_PLATE_DATA = re.compile(re.escape(PLATE_TAP) + r"([0-9a-f]{8}):([yf])")


def _plate_answer(session, data: str) -> str | None:
    """The answer ("y" or "f") of a tap on the chat's live plate question
    (flow.plate_question_live), or None: an older question's, one about a
    plate since changed, a draft saved or thrown away, not one at all."""
    found = _PLATE_DATA.fullmatch(data or "")
    if found is None or not plate_question_live(session, found.group(1)):
        return None
    return found.group(2)


def _plate_toast(chat_id: str, data: str) -> str | None:
    """The tap's quick answer, before the chat lock: "Already answered."
    for a second tap on the live plate question; None otherwise."""
    session = find_session(chat_id)
    if _plate_answer(session, data) is None:
        return None
    return REMOVE_ANSWERED if session.plate_check.answer is not None else None


async def _plate_tap(update: Update, session, data: str, user: Linked) -> None:
    """A tap on the plate question (_ask_plate). No AI call.
    * Yes: the plate given is confirmed (flow.confirm_plate): the draft's
      PDF line adds "(reporter confirmed the plate given)", and the
      question becomes "Noted: <plate> is right.";
    * Fix the plate: the question becomes "Please type the correct number
      plate ..." (flow.fix_plate), and the next message that is just a plate
      is taken as the typed plate (_handle_text).
    An older question's tap, or one about a plate since changed, changes
    nothing and says so (PLATE_STALE); a second tap was told "Already
    answered." before the lock (_plate_toast)."""
    query = update.callback_query
    msg_target = _reply_target(update)
    answer = _plate_answer(session, data)
    if answer is None:
        if msg_target:
            await msg_target.reply_text(PLATE_STALE)
        return
    if session.plate_check.answer is not None:
        return  # answered already: the toast said so
    # The plate the question asked about, never the draft's (review L3).
    plate = _shown_plate(session.plate_check.asked_plate)
    if answer == "y":
        confirm_plate(session)
        await _edit_question(query, PLATE_NOTED.format(plate=plate))
    else:
        fix_plate(session)
        await _edit_question(query, PLATE_TYPE_IT)


# ------------------------------------------ full detection (contract 10, T)
#
# settings.telegram_full_detection: instead of one drafting call, the chat's
# photos and words become an intake draft -- the New Intake wizard's rows --
# and the website's pipeline reads it (intake/telegram_bridge.py): sort,
# main read, zone reads, the second look with the linked parts, re-check.
# The chat lock is held only while the draft is saved; the reading runs in
# its own thread, and _watch_detection sends the summary and the link when
# it ends. The person finishes the case on the website (the suggestions
# are decided there), so there is no Confirm in the chat. A failure keeps
# the photos: before the draft is saved they stay in the chat's session;
# after, they are the draft's, and the website's Retry reads them again.

# How often the watcher looks whether the run has ended, and how often it
# tells the api's process the run is alive (telegram_bridge.heartbeat).
DETECTION_POLL_SECONDS = 2.0
DETECTION_HEARTBEAT_SECONDS = 30.0
# One "still reading" note if it takes this long (free-tier models answer
# "busy" and the chain waits), and the watcher gives up after the last: the
# draft is on the website either way.
DETECTION_NUDGE_SECONDS = 5 * 60
DETECTION_WAIT_SECONDS = 20 * 60
# What a reading takes, as told before it starts: two minutes, one more for
# a big case (more than two waves of sorting), one for the zone reads and
# one for the linked check (contract 10: up to two calls of at most
# link_check.TIME_BOX each, when it runs).
DETECTION_BIG_CASE_PHOTOS = 24

STILL_READING = (
    "⏳ I'm still reading your last report and will message you here when it's done. "
    "Changes to it go on the website; to start another report, send its photos."
)
STILL_READING_NUDGE = "⏳ Still reading – the AI is busy right now. I'll message you here when it's done."
EARLIER_STILL_READING = (
    "Your earlier report is still being read. When I message you that it's done, send this report's "
    "description again and I'll read it. Its photos are kept."
)
DRAFT_NOT_SAVED = (
    "Sorry, I couldn't save this report as a draft just now. Your photos are kept here: "
    "send the description again to try again."
)

# Chat id -> the draft its last report became, while that reading runs.
_detecting: dict[str, str] = {}
# The running watchers, kept so none is garbage-collected mid-wait.
_watchers: set = set()


def _case_link(report_id: str, tab: str | None = None) -> str:
    """The case page; with tab ("annexB"), that tab opened."""
    link = f"{_base_url()}/reports/{report_id}"
    return f"{link}?tab={tab}" if tab else link


def _detection_minutes(photos: int) -> int:
    from app.ai import link_check
    from app.intake import zones

    return 2 + (photos > DETECTION_BIG_CASE_PHOTOS) + bool(zones.zones_on()) + (link_check.active_mode() is not None)


# _send_quietly's wait before its one more try (tests set it to 0).
QUIET_RETRY_SECONDS = 3


async def _send_quietly(target, text: str, *, about: str = "a Telegram reading", **kw) -> bool:
    """A message sent outside the handler that was asked (the watcher, an
    album's reply), so a failure is logged, never raised: one more try
    after a network error, then given up -- the draft is on the website
    whatever happens here. Only the error's type is logged: never the
    request, which names the bot's token. Whether it was sent."""
    if target is None:
        return False
    for attempt in range(2):
        try:
            await target.reply_text(text, **kw)
            return True
        except NetworkError as exc:
            if attempt:
                logger.warning("A message about %s wasn't sent (%s)", about, type(exc).__name__)
                return False
            await asyncio.sleep(QUIET_RETRY_SECONDS)
        except Exception as exc:
            logger.warning("A message about %s wasn't sent (%s)", about, type(exc).__name__)
            return False
    return False


async def _detect_and_reply(update: Update, session, *, user: Linked) -> None:
    """Hands the chat's report over to the website's intake pipeline (under
    the chat lock): one reading at a time for each person, as on the
    website (api/limits.ai_turn: the run holds it to its end); AI on for
    them; the draft saved as theirs (telegram_bridge.create_draft, with step
    8's check under its write lock and the website's draft caps); then the
    chat starts afresh, the run starts on their AI (Linked.actor: own key,
    else the company's), and _watch_detection reports back. Anything that
    stops it before the draft is saved leaves the session -- photos and
    words -- as it was, for another try."""
    from app.intake import telegram_bridge as bridge

    msg_target = _reply_target(update)
    chat_id = str(update.effective_chat.id)
    external_id = str(update.effective_user.id)

    async def say(text: str, **kw) -> None:
        if msg_target:
            await msg_target.reply_text(text, **kw)

    if not session.photo_paths:
        await say(PHOTO_FIRST)
        return
    # As at Confirm: _keep_temp_files keeps a live draft's photos from the
    # api's day-old cleanup, but if some are gone anyway, read what's left.
    present = [p for p in session.photo_paths if Path(p).exists()]
    if not present:
        _unmark_open(session)  # nothing left for a restart to tell of (review L2)
        session.photo_paths = []
        await say("The photos for this report are no longer on the server. Please send them again.")
        return
    if not limits.ai_running.claim(user.id):
        await say(EARLIER_STILL_READING)
        return
    started = False
    try:
        try:
            await asyncio.to_thread(ensure_ai_ready, user.actor)
        except AiUnavailable as exc:
            await say(_ai_off_text(exc), link_preview_options=NO_PREVIEW)
            return
        try:
            created = await asyncio.to_thread(
                bridge.create_draft,
                external_id=external_id,
                photo_paths=present,
                facts=detection_facts(session),
                notes=detection_notes(session),
                who=lambda db: _may_file(db, external_id, user.id),
            )
        except Exception:
            logger.exception("A Telegram report couldn't be saved as a draft")
            await say(DRAFT_NOT_SAVED)
            return
        if created.problem:
            if not created.linked:
                _drop(chat_id)  # the photos were for an account this Telegram no longer files as
            await say(created.problem)
            return
        report_id = created.report_id
        # The photos are the draft's now (copied): the chat starts afresh.
        _discard_temp_files(session)
        reset_session(chat_id)
        _detecting[chat_id] = report_id
        try:
            started = await asyncio.to_thread(
                bridge.start, report_id, user.actor, lambda: limits.ai_running.release(user.id)
            )
        except Exception:
            logger.exception("Telegram draft %s: the reading didn't start", report_id)
        if not started:
            _detecting.pop(chat_id, None)
            one = created.photos == 1
            await say(
                f"Your {created.photos} photo{' is' if one else 's are'} saved in Carlink as a draft, but I couldn't "
                f"start reading {'it' if one else 'them'}. Open the draft and press Retry:\n{_case_link(report_id)}",
                link_preview_options=NO_PREVIEW,
            )
            return
    finally:
        if not started:
            limits.ai_running.release(user.id)

    warning = f"\n{UNVETTED_WARNING}" if user.unvetted else ""
    skipped = (f"\n{created.skipped} photo{'' if created.skipped == 1 else 's'} couldn't be read and "
               f"{'was' if created.skipped == 1 else 'were'} left out.") if created.skipped else ""
    await _send_quietly(
        msg_target,
        f"📸 Reading {created.photos} photo{'' if created.photos == 1 else 's'}… "
        f"(about {_detection_minutes(created.photos)} min)\n"
        f"👤 Draft for {user.filing_label or user.label}{warning}{skipped}\n"
        "I'll message you here when it's done.",
    )
    task = asyncio.create_task(_watch_detection(chat_id, report_id, msg_target, user))
    _watchers.add(task)
    task.add_done_callback(_watchers.discard)


async def _watch_detection(chat_id: str, report_id: str, target, user: Linked) -> None:
    """Waits for the draft's run to end, keeping its heartbeat, then sends
    the summary and the link (_detection_text). Gives up after
    DETECTION_WAIT_SECONDS with the link alone."""
    from app.intake import telegram_bridge as bridge

    link = _case_link(report_id)
    begun = last_beat = time.monotonic()
    nudged = False
    try:
        while bridge.running(report_id):
            await asyncio.sleep(DETECTION_POLL_SECONDS)
            now = time.monotonic()
            if now - last_beat >= DETECTION_HEARTBEAT_SECONDS:
                last_beat = now
                await asyncio.to_thread(bridge.heartbeat, report_id)
            if not nudged and now - begun >= DETECTION_NUDGE_SECONDS and bridge.running(report_id):
                nudged = True
                await _send_quietly(target, STILL_READING_NUDGE)
            if now - begun >= DETECTION_WAIT_SECONDS and bridge.running(report_id):
                await _send_quietly(
                    target, f"⏳ The reading is taking longer than usual. It will be on the website when it's done:\n{link}",
                    link_preview_options=NO_PREVIEW,
                )
                return
        result = await asyncio.to_thread(bridge.outcome, report_id)
        if tg_pdf.on() and result.state == "ready":
            await _send_ready_quietly(target, _detection_ready_text(result, user), report_id)
        else:
            await _send_quietly(target, _detection_text(result, link, user), link_preview_options=NO_PREVIEW)
    except Exception:
        logger.exception("Telegram draft %s: couldn't report the reading", report_id)
        await _send_quietly(
            target, f"Something went wrong while I waited for the reading. Your photos are saved in Carlink:\n{link}",
            link_preview_options=NO_PREVIEW,
        )
    finally:
        if _detecting.get(chat_id) == report_id:
            del _detecting[chat_id]


def _detection_text(result, link: str, user: Linked) -> str:
    """The chat's answer once the run has ended (telegram_bridge.Outcome)."""
    if result.state == "ready" and getattr(result, "read_notice", None):
        # F1: the list came from the area reads -- never "Finished reading".
        # F1's note already says "Re-read when ready" (C3 review L4): the
        # closing line then only points to the draft.
        closing = ("Open the draft to check it:" if getattr(result, "main_read_fallback", False)
                   else "Open the draft to check it, then Re-read when ready:")
        return (
            f"⚠️ {result.read_notice}\n"
            f"👤 Draft for {user.filing_label or user.label}\n\n"
            f"{summarize_detection(result)}\n\n"
            f"{closing}\n{link}"
        )
    if result.state == "ready":
        return (
            f"✅ Finished reading your {result.photos} photo{'' if result.photos == 1 else 's'}.\n"
            f"👤 Draft for {user.filing_label or user.label}\n\n"
            f"{summarize_detection(result)}\n\n"
            f"Open the draft to check it, decide the suggestions and file the case:\n{link}"
        )
    if result.state == "filed":
        return f"This report was filed in Carlink before the reading finished:\n{link}"
    if result.state == "gone":
        return "The draft for this report was deleted in Carlink before the reading finished."
    if result.state == "running":
        return f"⏳ The reading is taking longer than usual. It will be on the website when it's done:\n{link}"
    # The pipeline's own words say what went wrong and what to do (the
    # wizard shows the same); the photos are the draft's whatever it was.
    text = (
        f"⚠️ I couldn't finish reading the photos.\n{result.error}\n\n"
        f"Your {result.photos} photo{' is' if result.photos == 1 else 's are'} in the draft, with Retry on its page:\n{link}"
    )
    if result.error_code:
        # The person's AI isn't available (ai/keys.AiUnavailable): where to fix it.
        text += f"\n\nYour AI settings: {_settings_url('my-ai-key')}"
    return text


def _detection_ready_text(result, user: Linked) -> str:
    """settings.telegram_pdf_in_chat on: _detection_text's "ready" answers,
    which go with [Get PDF here] [Open in Carlink] instead of the link. The
    draft is filed on the website, so its PDF comes once it is: the same
    button then sends it (tg_pdf checks at tap time)."""
    if getattr(result, "read_notice", None):
        head = f"⚠️ {result.read_notice}"
        # F1's note already says "Re-read when ready" (as _detection_text).
        tail = ("Check it in Carlink." if getattr(result, "main_read_fallback", False)
                else "Check it in Carlink, then Re-read when ready.")
    else:
        head = f"✅ Your report is ready to check ({result.photos} photo{'' if result.photos == 1 else 's'} read)"
        tail = "Check it in Carlink, decide the suggestions and file it. Then tap 📄 Get PDF here."
    return (
        f"{head}\n"
        f"👤 Draft for {user.filing_label or user.label}\n\n"
        f"{summarize_detection(result)}\n\n"
        f"{tail}"
    )


# -------------------------- full detection, the chat flow kept (switch)
#
# settings.telegram_chat_full_detection (plans/2026-12-11-telegram-full-in-
# chat.md), only while settings.telegram_full_detection is off: a staff
# report's photos and words become an intake draft, as above, and the
# website's pipeline reads it -- but the chat keeps the report. One line
# says it reads; the wait for the run is a background task (_chat_full_
# watch), so the chat lock isn't held for those minutes (review M5): words,
# taps and Confirm meanwhile get a quick "still reading", photos are kept
# for after it, and /cancel drops the report at once. Then the draft for
# Confirm as the light path shows it, with how many suggestions wait on the
# website and an [Open in Carlink] button to tick them. More photos (an
# album, photos or image files one by one: debounced as an album) make one
# more full reading -- one per report, and none while the day's AI
# allowance runs low (review M2): past that a light read takes the new
# photos, said in plain words. Typed words are made as the light path makes
# them (one drafting call, flow.build_draft's rules) and laid over the
# draft field by field, only what the words are about, never a part off
# the full reading's list (review H1, M3); a side, insurer or car-type tap
# is applied at once with no AI call. Confirm files it as the wizard's File
# case does. A first reading that fails or takes too long gives the light
# read instead, said only in the logs. A public report is never one of
# these.

# How often the chat looks whether the run has ended, and how long it waits
# (tests set them small): past it, the light read drafts a new report, and
# a later reading's draft is shown at Confirm.
CHAT_FULL_POLL_SECONDS = 2.0
CHAT_FULL_WAIT_SECONDS = 10 * 60
# Full readings of new photos per report, after the first (review M2: each
# is about 8 AI calls at production's settings, on a free day allowance the
# website shares). Past it, a light read takes new photos.
CHAT_FULL_MAX_RERUNS = 1
# Telegram's message cap is 4096 characters; kept under, with room for
# characters Telegram counts as two.
CHAT_FULL_MAX_CHARS = 4000
CHAT_FULL_STILL_READING = (
    "⏳ I'm still reading this report's photos with the full check. "
    "Try again in a minute: send your change again, or tap ✅ Confirm & save."
)
CHAT_FULL_BUSY = "⏳ I'm still reading your photos – I'll reply here when it's done. Send your change after that."
CHAT_FULL_BUSY_PHOTOS = "I'm still reading the earlier ones; I'll read these after that."
CHAT_FULL_SLOW = (
    "⏳ The full check of the new photos is taking longer than usual. When it's done, tap ✅ Confirm & save "
    "and I'll show you the updated draft first."
)
CHAT_FULL_UPDATED = "🔄 The full check of your new photos has finished. Here is the updated draft:\n\n"
CHAT_FULL_NOT_UPDATED = ("⚠️ The full check of your new photos didn't finish, so they aren't read in this draft. "
                         "Tap ✅ Confirm & save to save it as it is, or send /new to start again.\n\n")
CHAT_FULL_CHANGED = ("🔄 This draft was changed in Carlink since I last showed it. Here it is now: "
                     "tap ✅ Confirm & save to save it.\n\n")
CHAT_FULL_RERUN_CAP_NOTE = ("ℹ️ This report has had its full check of new photos already, so I read these with the "
                            "quick check. For a full check of every photo, open it in Carlink and press Re-read.\n\n")
CHAT_FULL_DAY_NOTE = ("ℹ️ Today's AI allowance is nearly used up, so I read {what} with the quick check "
                      "instead of the full one.")
CHAT_FULL_CAP_NOTE = ("ℹ️ You have {n} unfinished drafts in Carlink, so I read this report with the quick check. "
                      "Finish or delete one there to get the full check again.")
CHAT_FULL_SHARED_CAP_NOTE = ("ℹ️ Carlink has too many unfinished drafts right now, so I read this report with the "
                             "quick check.")
CHAT_FULL_KEPT_NOTE = "ℹ️ I kept {parts} on the list. To take a part off, open the draft in Carlink.\n\n"
CHAT_FULL_SAME_PHOTOS = "📸 Those photos are in this report already."
CHAT_FULL_NOT_FILED = ("Sorry, I couldn't save this report just now. Your draft is kept: tap ✅ Confirm & save to "
                       "try again, or open it in Carlink.")
CHAT_FULL_RESTARTED_DROPPED = ("🔄 The Carlink bot was restarted, so the report you were working on here was "
                               "stopped. Please send its photos again to start over.")
CHAT_FULL_RESTARTED_KEPT = ("🔄 The Carlink bot was restarted. The report you were working on here is kept as "
                            "a draft in Carlink:\n{link}")
INSURER_TAPS = {
    "ins_tokio": "Tokio Marine Insurance Singapore",
    "ins_income": "NTUC Income Insurance Co-operative",
    "ins_aig": "AIG Asia Pacific Insurance",
}


def _chat_full_for(session) -> bool:
    """settings.telegram_chat_full_detection, for this chat's report: one
    whose draft the pipeline reads already, or a new one -- not a light
    draft under review, nor one that fell back to the light read."""
    if not getattr(settings, "telegram_chat_full_detection", False):
        return False
    from app.intake import telegram_bridge as bridge

    if not bridge.chat_full_on():
        return False
    if getattr(session, "full_draft_id", None):
        return True
    return session.draft is None and not getattr(session, "full_fallback", False)


def _chat_full_reading(session) -> bool:
    """A full reading of this chat's draft is under way (its watcher waits)."""
    task = getattr(session, "full_watch", None)
    return task is not None and not task.done()


def _chat_full_review(session) -> bool:
    """A chat-owned draft under review or being read: a photo or an image
    file on its own waits as an album's does (_handle_photo,
    handle_document), so photos sent one by one make one more reading."""
    if _chat_full_reading(session):
        return True
    return bool(getattr(session, "full_draft_id", None)) and session.stage == Stage.AWAITING_CONFIRMATION


def _chat_full_minutes(photos: int) -> tuple[int, int]:
    """About how long a full reading takes (_detection_minutes), as a range."""
    most = _detection_minutes(photos)
    least = max(2, most - 1)
    return least, max(least + 1, most)


def _suggestions_line(n: int) -> str:
    return f"🔎 {n} more possible part{'' if n == 1 else 's'} to check — tick them on Carlink"


def _chat_words(session) -> str:
    """The words typed since the chat's last correction (or the reading):
    what this correction is about."""
    return "\n".join(session.pending_edits[getattr(session, "full_edits", 0):])


async def _chat_full_draft(update: Update, session, description: str, redrafting: bool, *, user: Linked) -> bool:
    """draft_and_reply for a chat-owned draft: the first full reading; one
    more for new photos; else the words as a light correction. False when
    the draft wasn't updated now -- a reading answers later, by itself."""
    if not getattr(session, "full_draft_id", None):
        return await _chat_full_first(update, session, description, redrafting, user=user)
    if _chat_full_reading(session):
        await _send_quietly(_reply_target(update), CHAT_FULL_BUSY)
        return False
    if len(session.photo_paths) > session.full_photos:
        return await _chat_full_rerun(update, session, user=user)
    return await _chat_full_correct(update, session, user=user)


async def _chat_full_start(update: Update, session, *, user: Linked):
    """Saves the chat's report as the person's intake draft (under the
    chat's case id) and starts the website's run on it, on their AI, as
    _detect_and_reply does -- but the chat keeps its photos and words.
    (draft id, photos, skipped, None, None) when it runs; (None, 0, 0, why,
    note) to fall back to the light read, note: what to tell the person
    first (or None: said only in the logs); (None, 0, 0, None, None) when
    it was said why not (the AI off, the Telegram no longer connected)."""
    from app.conversation.state import full_drafts
    from app.intake import telegram_bridge as bridge

    msg_target = _reply_target(update)
    chat_id = str(update.effective_chat.id)
    external_id = str(update.effective_user.id)
    present = [p for p in session.photo_paths if Path(p).exists()]
    if not present:
        return None, 0, 0, "no photos", None
    # One reading at a time for each person, as on the website (api/limits.
    # ai_turn); the run holds it to its end.
    if not limits.ai_running.claim(user.id):
        return None, 0, 0, "busy", None
    started = False
    try:
        try:
            await asyncio.to_thread(ensure_ai_ready, user.actor)
        except AiUnavailable as exc:
            if msg_target:
                await msg_target.reply_text(_ai_off_text(exc), link_preview_options=NO_PREVIEW)
            return None, 0, 0, None, None
        # About 8 calls, where the light read is 1: not when the day's
        # allowance the website shares is nearly gone (review M2).
        low = await asyncio.to_thread(bridge.day_room, user.actor)
        if low:
            return None, 0, 0, low, CHAT_FULL_DAY_NOTE.format(what="your photos")
        # This person's drafts that a chat here held before a restart and
        # no chat reaches now: let go first, so they don't stand in for a
        # report nobody can finish (review M1; the start-up sweep takes
        # them too, this is the back-up).
        try:
            await asyncio.to_thread(bridge.sweep_orphans, full_drafts(), owner_id=user.id)
        except Exception as exc:
            logger.warning("Telegram drafts left by a restart weren't checked (%s)", type(exc).__name__)
        try:
            created = await asyncio.to_thread(
                bridge.create_draft,
                external_id=external_id,
                photo_paths=present,
                facts=detection_facts(session),
                notes=detection_notes(session),
                who=lambda db: _may_file(db, external_id, user.id),
                report_id=_case_id_for(session),
                detail=bridge.CHAT_CREATED_DETAIL,
                chat=True,
            )
        except Exception as exc:
            return None, 0, 0, f"not saved: {type(exc).__name__}", None
        if created.problem:
            if not created.linked:
                _drop(chat_id)  # the photos were for an account this Telegram no longer files as
                if msg_target:
                    await msg_target.reply_text(created.problem)
                return None, 0, 0, None, None
            # The disk, no readable photo: in the logs. A draft cap: said,
            # the person's own so they know how to get the full check back,
            # the one everyone shares never as theirs (second review N2).
            note = {
                "draft_limit": CHAT_FULL_CAP_NOTE.format(n=limits.MAX_OPEN_DRAFTS_PER_PERSON),
                bridge.SHARED_DRAFT_LIMIT: CHAT_FULL_SHARED_CAP_NOTE,
            }.get(created.code)
            return None, 0, 0, f"refused: {created.code or 'no code'}", note
        session.full_draft_id = created.report_id
        session.full_photos = len(session.photo_paths)
        try:
            started = await asyncio.to_thread(
                bridge.start_chat_run, created.report_id, user.actor, lambda: limits.ai_running.release(user.id)
            )
        except Exception as exc:
            return None, 0, 0, f"not started: {type(exc).__name__}", None
        if not started:
            return None, 0, 0, "not started", None
        return created.report_id, created.photos, created.skipped, None, None
    finally:
        if not started:
            limits.ai_running.release(user.id)


async def _chat_full_wait(report_id: str, target):
    """Waits for the draft's run to end (its beat is the run's own:
    telegram_bridge.start). The draft as it then stands, or None past
    CHAT_FULL_WAIT_SECONDS. One "still reading" note if it is slow."""
    from app.intake import telegram_bridge as bridge

    begun = time.monotonic()
    nudged = False
    while bridge.running(report_id):
        await asyncio.sleep(CHAT_FULL_POLL_SECONDS)
        waited = time.monotonic() - begun
        if not bridge.running(report_id):
            break
        if waited >= CHAT_FULL_WAIT_SECONDS:
            return None
        if not nudged and waited >= DETECTION_NUDGE_SECONDS:
            nudged = True
            await _send_quietly(target, STILL_READING_NUDGE)
    return await asyncio.to_thread(bridge.view, report_id)


def _chat_full_watch_later(update: Update, session, report_id: str, user: Linked, *, first: bool,
                           description: str = "", redrafting: bool = False) -> None:
    """Starts the wait for the draft's reading in the background (kept in
    _watchers and as session.full_watch): the handler returns at once, so
    the chat lock and PTB's update slot aren't held for minutes."""
    task = asyncio.create_task(_chat_full_watch(update, session, report_id, user, first=first,
                                                description=description, redrafting=redrafting))
    session.full_watch = task
    _watchers.add(task)
    task.add_done_callback(_watchers.discard)


async def _chat_full_watch(update: Update, session, report_id: str, user: Linked, *, first: bool,
                           description: str, redrafting: bool) -> None:
    """The reading's answer, once its run ends: under the chat lock, only
    while the chat's report is still this one (/cancel, /start, expiry
    cancel this task). Who the sender files as is read again now. No
    handler is there to catch an error: each is logged with its type and
    answered (review L10)."""
    chat_id = str(update.effective_chat.id)
    target = _reply_target(update)
    try:
        view = await _chat_full_wait(report_id, target)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("Telegram draft %s: waiting for its reading failed (%s)", report_id, type(exc).__name__)
        view = None
    async with _lock_for(chat_id):
        if (session.full_watch is not asyncio.current_task() or find_session(chat_id) is not session
                or session.full_draft_id != report_id):
            return
        session.full_watch = None
        try:
            who = await _lookup_who(update)
        except Exception as exc:
            logger.warning("Telegram draft %s: who files it wasn't read again (%s)", report_id, type(exc).__name__)
            who = user
        if who is None or who.id != user.id:
            # This Telegram files as nobody, or someone else, now: the
            # draft stays the account's, on the website.
            _release_full_draft(session)
            return
        try:
            await _chat_full_after_read(update, session, view, user=who, first=first, description=description,
                                        redrafting=redrafting)
        except Exception as exc:
            logger.warning("Telegram draft %s: the reading's answer failed (%s)", report_id, type(exc).__name__)
            await _send_quietly(target, DRAFT_FAILED)


async def _chat_full_after_read(update: Update, session, view, *, user: Linked, first: bool, description: str,
                                redrafting: bool) -> None:
    from app.intake import telegram_bridge as bridge

    target = _reply_target(update)
    report_id = session.full_draft_id
    if view is None:
        if first:
            await _chat_full_fallback(update, session, description, redrafting, user=user, why="timed out")
            return
        # The photos are in the draft and the reading goes on: Confirm
        # shows its draft first (full_unseen).
        session.full_unseen = True
        session.album_redraft_owed = False
        await _send_quietly(target, CHAT_FULL_SLOW)
        return
    if view.state in ("filed", "gone", "finalizing"):
        # Deleted or filed on the website meanwhile (review L5: "gone" on a
        # first reading too, never a light draft of a deleted report).
        await _chat_full_left(update, session, view.state)
        return
    if view.state != "ready" or not _apply_view(session, view):
        why = f"{view.state}: {view.error_code or 'no code'}"
        if first:
            await _chat_full_fallback(update, session, description, redrafting, user=user, why=why)
            return
        logger.warning("Telegram draft %s: the full reading of new photos gave no draft (%s); "
                       "a light correction reads them", report_id, why)
        await _chat_full_correct(update, session, user=user, new_photos=getattr(session, "full_new", []))
        return
    await asyncio.to_thread(bridge.mark_left, report_id, view.seen)
    # The next correction is laid over this reading: the light read before
    # it says nothing about it.
    session.full_light = None
    await _show_chat_full(target, session, view, user, note="" if first else CHAT_FULL_UPDATED)
    if len(session.photo_paths) > session.full_photos:
        # Photos sent while it read: theirs now.
        await _chat_full_rerun(update, session, user=user)


async def _chat_full_first(update: Update, session, description: str, redrafting: bool, *, user: Linked) -> bool:
    msg_target = _reply_target(update)
    report_id, photos, skipped, why, note = await _chat_full_start(update, session, user=user)
    if report_id is None:
        if why is None:
            return False
        if note:
            await _send_quietly(msg_target, note)
        return await _chat_full_fallback(update, session, description, redrafting, user=user, why=why)
    least, most = _chat_full_minutes(photos)
    left_out = (f"\n{skipped} photo{'' if skipped == 1 else 's'} couldn't be read and "
                f"{'was' if skipped == 1 else 'were'} left out.") if skipped else ""
    await _send_quietly(
        msg_target,
        f"🔎 Reading {_photos(photos)} with the full check… about {least}–{most} min. "
        f"I'll send the draft here.{left_out}",
    )
    # The words so far went to the reading as the reporter's notes: the
    # first correction's words are the ones after.
    session.full_edits = len(session.pending_edits)
    session.full_notes = detection_notes(session)
    session.full_reruns = 0
    session.full_light = None
    _chat_full_watch_later(update, session, report_id, user, first=True, description=description,
                           redrafting=redrafting)
    return False


async def _chat_full_fallback(update: Update, session, description: str, redrafting: bool, *, user: Linked,
                              why: str) -> bool:
    """The light read instead (flow.build_draft), for the rest of this
    report: said in the logs only -- the draft's id and why, never its
    contents. A draft made for the reading is deleted at once, even while
    its run goes on (the run stops at its next step; the call in flight is
    still paid for): the person never saw it, and it mustn't sit half read
    on the website (review L4). The light draft's AI runs are logged under
    a case id of its own."""
    from app.intake import telegram_bridge as bridge

    report_id = getattr(session, "full_draft_id", None)
    logger.warning("Telegram staff report: the full reading gave no draft (%s)%s; the light read drafts it",
                   why, f", draft {report_id}" if report_id else "")
    session.full_fallback = True
    session.full_draft_id = None
    session.full_photos = 0
    still_running = False
    if report_id:
        session.ai_case_id = None
        still_running = bridge.running(report_id)
        _let_go_later(report_id, user.id, force=True)
    # An unvetted account's one AI request at a time is still the run's.
    return await _light_draft_and_reply(update, session, description, redrafting, user=user, claim=not still_running)


async def _chat_full_rerun(update: Update, session, *, user: Linked) -> bool:
    """New photos on a chat-owned draft: into the draft, and one more full
    reading of it (pipeline mode "all": the new ones sorted, then read with
    the rest; what the person changed kept, as the wizard's Re-read) --
    once per report, and not while the day's AI allowance is low (review
    M2): then, or when it can't run, a light correction reads them (said
    why). Its answer comes from _chat_full_watch."""
    from app.intake import telegram_bridge as bridge

    msg_target = _reply_target(update)
    report_id = session.full_draft_id
    fresh = [p for p in session.photo_paths[session.full_photos:] if Path(p).exists()]
    added, problem = await asyncio.to_thread(bridge.add_photos, report_id, user.id, fresh)
    if problem in ("gone", "filed", "finalizing"):
        await _chat_full_left(update, session, problem)
        return False
    if problem:
        # Not in the draft (the disk): out of the chat's list too, so the
        # next words correct the draft rather than try these again (review
        # L9). The person was told; they send them again later.
        _discard_temp_files_of(session.photo_paths[session.full_photos:])
        del session.photo_paths[session.full_photos:]
        session.album_redraft_owed = False
        if msg_target:
            await msg_target.reply_text(problem)
        return False
    session.full_photos = len(session.photo_paths)
    session.album_redraft_owed = False
    session.full_new = list(added)
    if not added:
        if _chat_words(session):
            return await _chat_full_correct(update, session, user=user)
        await _send_quietly(msg_target, CHAT_FULL_SAME_PHOTOS)
        return False
    note = None
    if session.full_reruns >= CHAT_FULL_MAX_RERUNS:
        note = CHAT_FULL_RERUN_CAP_NOTE
    elif await asyncio.to_thread(bridge.day_room, user.actor):
        note = CHAT_FULL_DAY_NOTE.format(what="the new photos") + "\n\n"
    if note is not None:
        logger.info("Telegram draft %s: new photos read with the light read (%s)", report_id,
                    "rerun cap" if session.full_reruns >= CHAT_FULL_MAX_RERUNS else "day allowance")
        return await _chat_full_correct(update, session, user=user, new_photos=added, note=note)
    if not limits.ai_running.claim(user.id):
        logger.info("Telegram draft %s: this person's AI turn is busy; a light correction reads the new photos",
                    report_id)
        return await _chat_full_correct(update, session, user=user, new_photos=added)
    started, notes = False, None
    try:
        started, notes = await asyncio.to_thread(
            functools.partial(bridge.rerun, report_id, user.id, user.actor, detection_notes(session),
                              lambda: limits.ai_running.release(user.id), written=session.full_notes))
    except Exception as exc:
        logger.warning("Telegram draft %s: the full reading didn't start again (%s)", report_id, type(exc).__name__)
    finally:
        if not started:
            limits.ai_running.release(user.id)
    if not started:
        return await _chat_full_correct(update, session, user=user, new_photos=added)
    session.full_reruns += 1
    session.full_notes = notes
    session.full_edits = len(session.pending_edits)
    view = await asyncio.to_thread(bridge.view, report_id)
    least, most = _chat_full_minutes(view.photos)
    await _send_quietly(
        msg_target,
        f"🔎 Reading the new photo{'' if len(added) == 1 else 's'} with the full check ({_photos(view.photos)} "
        f"in all)… about {least}–{most} min. I'll send the draft here.",
    )
    _chat_full_watch_later(update, session, report_id, user, first=False)
    return False


def _discard_temp_files_of(paths) -> None:
    for raw in paths:
        try:
            Path(raw).unlink(missing_ok=True)
        except OSError:
            pass


async def _chat_full_correct(update: Update, session, *, user: Linked, new_photos=(), note: str = "") -> bool:
    """Words typed for a chat-owned draft -- or new photos a full reading
    doesn't take (new_photos: their ids) -- made as the light path makes
    them: one drafting call on every photo of the draft, given the draft as
    it stands (flow.build_draft's rules), logged as a chat correction (not
    a reading: review M3), laid over the draft field by field
    (telegram_bridge.corrected: only what the words are about, never a
    part off the list, never over what the person changed on the website
    since) and saved as the wizard's autosave saves it, on the draft as
    stored then (review M4)."""
    from app.intake import telegram_bridge as bridge
    from app.reports import user_fields

    msg_target = _reply_target(update)
    report_id = session.full_draft_id
    view = await asyncio.to_thread(bridge.view, report_id)
    if view.state in ("filed", "gone", "finalizing") or view.owner_id != user.id:
        await _chat_full_left(update, session, view.state if view.state in ("filed", "finalizing") else "gone")
        return False
    if view.state == "running":
        if msg_target:
            await msg_target.reply_text(CHAT_FULL_STILL_READING)
        return False
    words = _chat_words(session)
    actor = user.actor
    claimed = user.unvetted
    if claimed and not limits.ai_running.claim(user.id):
        if msg_target:
            await msg_target.reply_text(STILL_DRAFTING)
        return False

    def _queued_seconds() -> float:
        try:
            first = resolve_keys(actor)[0]
        except AiUnavailable:
            return 0.0  # no key at all: the drafting call below says so
        return estimate_wait(first.rate_limit_id)

    try:
        try:
            session.draft = SecurityIncidentDraft.model_validate(view.data)
        except ValidationError:
            logger.error("Telegram draft %s: its data doesn't read as a draft", report_id)
            if msg_target:
                await msg_target.reply_text(DRAFT_FAILED)
            return False
        queued = await asyncio.to_thread(_queued_seconds)
        if note:
            await _send_quietly(msg_target, note.rstrip("\n"))
        if msg_target:
            await msg_target.reply_text(_progress_line(len(view.inputs), True, queued))
        photos = [(label, path) for label, _, path in view.inputs]
        reading = session
        if new_photos and not words:
            # New photos, no words: read as a first draft is (no earlier
            # findings carried over whole), so what the new photos show
            # can come back; only their parts are added (corrected). No
            # draft on it either: flow.build_draft carries the draft under
            # review over when photos were added, with no words too.
            reading = copy.copy(session)
            reading.pending_edits = []
            reading.draft = None
        result = await asyncio.to_thread(_draft_logged, combined_description(session), reading, actor, report_id,
                                         photos, kind=runs.CHAT_CORRECTION_KIND)
        # Words never take a part off a chat-owned draft (corrected, below):
        # nothing to ask (flow._removal_asks).
        session.removal_asks = []
        session.return_asks = []
        session.asks_cut = False
    except AiUnavailable as exc:
        if msg_target:
            await msg_target.reply_text(_ai_off_text(exc), link_preview_options=NO_PREVIEW)
        return False
    except Exception as exc:
        # Its type and where, never its text (as the light path).
        _log_draft_failure(exc)
        if msg_target:
            await msg_target.reply_text(await asyncio.to_thread(_draft_failed_text, exc, user.actor))
        return False
    finally:
        if claimed:
            limits.ai_running.release(user.id)

    ids = {photo_label(i): photo_id for i, (_, photo_id, _) in enumerate(view.inputs)}
    light = result.draft.model_dump()
    base = session.full_base or view.data
    previous = getattr(session, "full_light", None)
    workshop = getattr(session, "workshop_name", None) if user_fields.on() else bridge.KEEP
    kept: list = []

    def change(stored: dict) -> dict:
        data, kept[:] = bridge.corrected(stored, base, light, ids, words=words, previous=previous,
                                         new_photos=frozenset(new_photos), workshop=workshop)
        return data

    state, problem, notes = await asyncio.to_thread(
        bridge.save_edit, report_id, user.id, change, detection_notes(session), session.full_notes)
    if state != "saved":
        if state in ("filed", "gone", "finalizing"):
            await _chat_full_left(update, session, state)
        elif msg_target:
            await msg_target.reply_text(CHAT_FULL_STILL_READING if state == "running" else problem)
        return False
    session.full_light = light
    session.full_edits = len(session.pending_edits)
    session.full_notes = notes
    view = await asyncio.to_thread(bridge.view, report_id)
    if view.state in ("filed", "gone", "finalizing"):
        await _chat_full_left(update, session, view.state)
        return False
    if not _apply_view(session, view):
        if msg_target:
            await msg_target.reply_text(DRAFT_FAILED)
        return False
    await asyncio.to_thread(bridge.mark_left, report_id, view.seen)
    said = CHAT_FULL_KEPT_NOTE.format(parts=", ".join(kept)) if kept else ""
    await _show_chat_full(msg_target, session, view, user, note=said)
    return True


async def _chat_full_tap(update: Update, session, data: str, *, user: Linked) -> None:
    """A side, insurer or car-type tap on a chat-owned draft: applied to
    the draft at once, as the tap says, with no AI call (review H1: a
    light call there used to take the full reading's parts off). A side
    puts the "(side undetermined)" parts nobody checked on it (a front or
    rear tap before it gives a wheel's end: telegram_bridge.place_side);
    every other part stays."""
    from app.intake import telegram_bridge as bridge

    msg_target = _reply_target(update)
    report_id = session.full_draft_id
    if data.startswith("side_"):
        tapped = data.removeprefix("side_")
        before = str(getattr(session, "damaged_side", None) or "").lower()
        session.damaged_side = tapped
        session.pending_edits.append(f"the damage is on the {tapped} side")
        if tapped in ("left", "right"):
            side, end = tapped.title(), (before.title() if before in ("front", "rear") else None)
        else:
            side, end = (before.title() if before in ("left", "right") else None), tapped.title()

        def change(stored: dict) -> dict:
            return bridge.place_side(stored, side, end)[0] if side in ("Left", "Right") else stored
    elif data.startswith("ins_"):
        name = INSURER_TAPS.get(data)
        if not name:
            return  # unknown button: don't record an insurer nobody chose
        session.insurer_name = name
        session.pending_edits.append(f"insurer is {name}")

        def change(stored: dict) -> dict:
            return bridge.set_fact(stored, "insurance_details", "insurer_name", name)
    else:
        b_type = data.removeprefix("body_")
        session.vehicle_body_type = b_type
        session.pending_edits.append(f"vehicle body type is {b_type}")

        def change(stored: dict) -> dict:
            return bridge.set_fact(stored, "vehicle_info", "body_type", b_type)

    # The tap's words are in the notes, not for the next correction.
    session.full_edits = len(session.pending_edits)
    state, problem, notes = await asyncio.to_thread(
        bridge.save_edit, report_id, user.id, change, detection_notes(session), session.full_notes)
    if state != "saved":
        if state in ("filed", "gone", "finalizing"):
            await _chat_full_left(update, session, state)
        elif msg_target:
            await msg_target.reply_text(CHAT_FULL_STILL_READING if state == "running" else problem)
        return
    session.full_notes = notes
    view = await asyncio.to_thread(bridge.view, report_id)
    if view.state in ("filed", "gone", "finalizing"):
        await _chat_full_left(update, session, view.state)
        return
    if not _apply_view(session, view):
        if msg_target:
            await msg_target.reply_text(DRAFT_FAILED)
        return
    await asyncio.to_thread(bridge.mark_left, report_id, view.seen)
    await _show_chat_full(msg_target, session, view, user)
    if len(session.photo_paths) > session.full_photos:
        # An album sent just before the tap: its reading now.
        await _chat_full_rerun(update, session, user=user)


def _apply_view(session, view) -> bool:
    """The chat's draft as the website's draft now stands (False if its data
    doesn't read as a draft): what Confirm files and the next correction is
    laid over."""
    try:
        session.draft = SecurityIncidentDraft.model_validate(view.data)
    except ValidationError:
        logger.error("Telegram draft %s: its data doesn't read as a draft", getattr(session, "full_draft_id", None))
        return False
    session.full_base = view.data
    session.full_seen = view.seen
    session.full_unseen = False
    session.stage = Stage.AWAITING_CONFIRMATION
    session.album_redraft_owed = False
    return True


def _fit_summary(summary: str, room: int) -> str:
    """summarize's text within room characters: its "What happened" made
    shorter (or left out), never the damage list."""
    if len(summary) <= room:
        return summary
    head, mark, rest = summary.partition("\n\n📝 *What Happened*\n")
    if not mark:
        return summary[: max(room - 1, 0)] + "…"
    description, foot_mark, foot = rest.partition("\n\n━━━━━━━━━━━━━━")
    keep = room - len(head) - len(mark) - len(foot_mark) - len(foot) - 1
    if keep < 40:
        return f"{head}{foot_mark}{foot}"[:room]
    return f"{head}{mark}{description[:keep].rstrip()}…{foot_mark}{foot}"


_PRESS_REREAD = re.compile(r"\b([Pp])ress Re-read")


def _chat_notice(notice: str) -> str:
    """The reading's notice as the chat says it: Re-read is a button in
    Carlink, not here (review L7)."""
    return _PRESS_REREAD.sub(lambda m: f"{'O' if m.group(1) == 'P' else 'o'}pen it in Carlink and press Re-read",
                             notice or "")


def _chat_full_text(session, view, user: Linked, *, plain: bool, note: str = "") -> str:
    """The light path's draft message (_light_draft_and_reply), with the
    reading's notice when it has one and the suggestions still open."""
    warning = f"\n{UNVETTED_WARNING}" if user.unvetted else ""
    filing_as = user.filing_label or user.label
    notice = _chat_notice(view.read_notice or "")
    if not plain:
        filing_as, notice, note = escape_markdown(filing_as), escape_markdown(notice), escape_markdown(note)
    head = f"{note}👤 Filing as {filing_as}{warning}" + (f"\n⚠️ {notice}" if notice else "")
    block = ""
    if view.suggestions:
        n = len(view.suggestions)
        names = [str(it.get("name") or it.get("part")) for it in view.suggestions[:MAX_SUGGESTION_NAMES]]
        if not plain:
            names = [escape_markdown(name) for name in names]
        more = n - len(names)
        block = f"\n\n{_suggestions_line(n)}\n" + ", ".join(names) + (f" +{more} more" if more else "")
    hints = _button_hints(session)
    summary = summarize(session.draft)
    room = CHAT_FULL_MAX_CHARS - len(head) - len(block) - len(hints) - 2
    if len(summary) > room and block:
        block = f"\n\n{_suggestions_line(len(view.suggestions))}"
        room = CHAT_FULL_MAX_CHARS - len(head) - len(block) - len(hints) - 2
    return f"{head}\n\n{_fit_summary(summary, room)}{block}{hints}"


def _chat_full_keyboard(session, report_id: str, suggestions: int, notice: bool = False) -> InlineKeyboardMarkup:
    """The light path's buttons, and [Open in Carlink] when suggestions
    wait to be ticked there, or a notice says to press Re-read there."""
    markup = _build_inline_keyboard(session)
    if not (suggestions or notice):
        return markup
    return InlineKeyboardMarkup([*markup.inline_keyboard,
                                 [InlineKeyboardButton(OPEN_IN_CARLINK, url=_case_link(report_id))]])


async def _show_chat_full(target, session, view, user: Linked, note: str = "") -> None:
    if target is None:
        return
    report_id = session.full_draft_id
    linked = bool(view.suggestions or view.read_notice)
    markup = _chat_full_keyboard(session, report_id, len(view.suggestions), bool(view.read_notice))
    try:
        await target.reply_text(_chat_full_text(session, view, user, plain=False, note=note), parse_mode="Markdown",
                                reply_markup=markup, link_preview_options=NO_PREVIEW)
    except BadRequest as exc:
        # Markdown it won't parse, or a button's address it won't take: as
        # plain text, the link in it.
        logger.warning("A full-reading draft was refused as sent (%s); sending it plainly", type(exc).__name__)
        text = _chat_full_text(session, view, user, plain=True, note=note)
        if linked:
            text += f"\n{_case_link(report_id)}"
        await target.reply_text(text, reply_markup=_without_links(markup), link_preview_options=NO_PREVIEW)


async def _chat_full_left(update: Update, session, state: str) -> None:
    """The draft became a case, is being filed, or was deleted on the
    website: the chat's report ends (its draft is left as it is)."""
    from app.intake import telegram_bridge as bridge

    target = _reply_target(update)
    chat_id = str(update.effective_chat.id)
    report_id = getattr(session, "full_draft_id", None)
    session.full_draft_id = None
    _stop_full_watch(session)
    _stop_album_ack(session)
    _discard_temp_files(session)
    if find_session(chat_id) is session:
        reset_session(chat_id)
    if report_id and state == "finalizing":
        # Filed on the website now: no chat holds it.
        await asyncio.to_thread(bridge.release, report_id)
    if target is None:
        return
    if state == "filed":
        text = f"This report was already filed in Carlink:\n{_case_link(report_id)}"
    elif state == "finalizing":
        text = f"This report is being filed in Carlink right now:\n{_case_link(report_id)}"
    else:
        text = "The draft for this report was deleted in Carlink. Send your photos to start a new report."
    await _send_quietly(target, text, link_preview_options=NO_PREVIEW)


async def _finalize_chat_full(update: Update, session, chat_id: str, user: Linked) -> None:
    """Confirm on a chat-owned draft: step 8's checks as for a light draft,
    then the draft as it stands filed as the wizard's File case files it
    (telegram_bridge.file_draft), and the answer a light draft's filing
    gets, with the suggestions still open on the case. A draft the person
    hasn't seen as it now stands -- a full reading that ended unseen, an
    edit on the website since the chat showed it (review L2) -- is shown
    first, not filed: the next Confirm files it."""
    from app.intake import telegram_bridge as bridge

    msg_target = _reply_target(update)
    external_id = str(update.effective_user.id)
    still_linked, problem = await asyncio.to_thread(_check_filing, external_id, user.id)
    if problem:
        if not still_linked:
            _release_full_draft(session)  # stays the account's draft, on the website
            _drop(chat_id)  # the draft was for an account this Telegram no longer files as
        if msg_target:
            await msg_target.reply_text(problem)
        return
    report_id = session.full_draft_id
    if _chat_full_reading(session):
        if msg_target:
            await msg_target.reply_text(CHAT_FULL_BUSY)
        return
    view = await asyncio.to_thread(bridge.view, report_id)
    if view.state == "running":
        if msg_target:
            await msg_target.reply_text(CHAT_FULL_STILL_READING)
        return
    if view.state in ("filed", "gone", "finalizing"):
        await _chat_full_left(update, session, view.state)
        return
    if session.full_unseen or view.seen != session.full_seen:
        if session.full_unseen:
            note = CHAT_FULL_UPDATED if view.state == "ready" else CHAT_FULL_NOT_UPDATED
        else:
            note = CHAT_FULL_CHANGED
        if _apply_view(session, view):
            await asyncio.to_thread(bridge.mark_left, report_id, view.seen)
            await _show_chat_full(msg_target, session, view, user, note=note)
            return
    # Filed now (the PDF with it): the slow part, as a light draft's save.
    await _say_saving(msg_target)
    try:
        filed = await asyncio.to_thread(bridge.file_draft, report_id, user.id)
    except Exception as exc:
        # Not one of the website's refusals (a file that couldn't be
        # copied, stored data that doesn't read): the draft is as it was
        # (filing puts it back), and the person is told (review L10).
        logger.error("Telegram draft %s: filing failed (%s)", report_id, type(exc).__name__)
        if msg_target:
            await msg_target.reply_text(CHAT_FULL_NOT_FILED)
        return
    if filed.state == "filed":
        # Saved: the chat's report ends before the reply (as a light one).
        session.full_draft_id = None
        _discard_temp_files(session)
        reset_session(chat_id)
        await _say_saved(msg_target, report_id, filed.data, filed.pdf_path,
                         suggestions=len(bridge.open_suggestions(filed.data)))
        return
    if filed.state in ("already", "gone", "finalizing"):
        await _chat_full_left(update, session, "filed" if filed.state == "already" else filed.state)
    elif msg_target:
        await msg_target.reply_text(CHAT_FULL_STILL_READING if filed.state == "running" else filed.problem)


def _stop_full_watch(session) -> bool:
    """Stops the wait for the draft's reading, if any (its answer is never
    sent). Whether a reading was under way."""
    task, session.full_watch = getattr(session, "full_watch", None), None
    if task is None or task.done():
        return False
    if task is not asyncio.current_task():
        task.cancel()
    return True


def _forget_full_draft(session) -> None:
    """The chat's report dropped (/cancel, /start, expiry): its chat-owned
    draft goes too -- at once while its first reading is still under way
    (the person never saw it; the run stops at its next step), else once
    no run of the chat's reads it, and only if nobody changed it on the
    website since the chat left it, where it then stays (let_go)."""
    reading = _stop_full_watch(session)
    report_id = getattr(session, "full_draft_id", None)
    if not report_id:
        return
    session.full_draft_id = None
    _let_go_later(report_id, getattr(session, "carlink_user_id", None), force=reading and session.draft is None)


def _release_full_draft(session) -> None:
    """The Telegram files as another account now, or none: the chat's
    draft stays the account's, as an ordinary website draft (it counts
    toward their open drafts from now)."""
    from app.intake import telegram_bridge as bridge

    _stop_full_watch(session)
    report_id = getattr(session, "full_draft_id", None)
    if not report_id:
        return
    session.full_draft_id = None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(asyncio.to_thread(bridge.release, report_id))
    _watchers.add(task)
    task.add_done_callback(_watchers.discard)


def _let_go_later(report_id: str, owner_id, *, force: bool) -> None:
    """telegram_bridge.let_go in the background (kept in _watchers): at
    once with force, else once the chat's run on it (if any) has ended."""
    if not owner_id:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.info("Telegram draft %s: left for the next sweep (no loop to let it go)", report_id)
        return
    task = loop.create_task(_let_go_when_done(report_id, owner_id, force))
    _watchers.add(task)
    task.add_done_callback(_watchers.discard)


async def _let_go_when_done(report_id: str, owner_id: str, force: bool) -> None:
    from app.intake import telegram_bridge as bridge

    try:
        begun = time.monotonic()
        while True:
            outcome = await asyncio.to_thread(bridge.let_go, report_id, owner_id=owner_id, force=force)
            if outcome != "running":
                return
            if time.monotonic() - begun >= DETECTION_WAIT_SECONDS:
                logger.info("Telegram draft %s: still being read, so left for the next sweep", report_id)
                return
            await asyncio.sleep(CHAT_FULL_POLL_SECONDS)
    except Exception as exc:
        logger.warning("Telegram draft %s: not let go (%s)", report_id, type(exc).__name__)


async def _sweep_chat_drafts(bot) -> None:
    """At start-up: the chats' state went with the restart, so each draft a
    chat held is let go -- deleted if nobody changed it since the chat left
    it (or its reading was cut off before anyone saw it), else kept as the
    person's website draft -- and its person told, so they don't wait for
    an answer that won't come (review M1)."""
    from app.intake import telegram_bridge as bridge

    swept = await asyncio.to_thread(bridge.sweep_orphans, frozenset(), startup=True)
    for report_id, outcome, chat in swept:
        if not chat:
            continue
        text = (CHAT_FULL_RESTARTED_DROPPED if outcome == "dropped"
                else CHAT_FULL_RESTARTED_KEPT.format(link=_case_link(report_id)))
        try:
            await bot.send_message(chat_id=chat, text=text, link_preview_options=NO_PREVIEW)
        except Exception as exc:
            logger.warning("Telegram draft %s: its person wasn't told about the restart (%s)", report_id,
                           type(exc).__name__)
            continue
        _forget_open(str(chat))  # told now: not again at their next message (QA-G2-4)


async def _after_restart(bot) -> None:
    """At start-up, what a restart left of the chats: the chat-owned drafts
    (_sweep_chat_drafts: let go, their people told), then the open-report
    markers with nothing left to tell (tg_common.prune_open_markers). The
    other markers tell their chat at its next message (QA-G2-4)."""
    try:
        await _sweep_chat_drafts(bot)
    except Exception as exc:
        logger.warning("Telegram drafts left by the restart weren't checked (%s)", type(exc).__name__)
    try:
        pruned = await asyncio.to_thread(prune_open_markers)
    except Exception as exc:
        logger.warning("Telegram: the open-report markers weren't checked (%s)", type(exc).__name__)
        return
    if pruned:
        logger.info("Telegram: %d open-report marker(s) with nothing left to tell removed", pruned)


# ------------------------------------------- the PDF in the chat (tg_pdf)


def _ready_keyboard(report_id: str, tab: str | None = None) -> InlineKeyboardMarkup:
    """[Get PDF here] [Open in Carlink]; tab: the tab the link opens."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(GET_PDF, callback_data=tg_pdf.tap_data(report_id)),
        InlineKeyboardButton(OPEN_IN_CARLINK, url=_case_link(report_id, tab)),
    ]])


def _to_fill_tab(to_fill) -> str | None:
    """The case page's tab of the first thing still to fill in, if any."""
    return TO_FILL_TABS[to_fill[0]] if to_fill else None


def _to_fill_lines(to_fill) -> str:
    """"⚠️ Still to fill in on Carlink:" and a line for each."""
    return "\n".join([STILL_TO_FILL_HEAD, *(TO_FILL_LINES[key] for key in to_fill)])


def _ready_text(ref: str, to_fill) -> str:
    """REPORT_READY, with what is still to fill in on Carlink when anything
    is (review.still_to_fill)."""
    if not to_fill:
        return REPORT_READY.format(ref=ref)
    return REPORT_READY_TO_FILL.format(ref=ref, to_fill=_to_fill_lines(to_fill))


def _pdf_caption(to_fill) -> str | None:
    """The sent PDF's caption while anything is still to fill in: "⚠️ Still
    to fill in on Carlink: Annex B (...), Annex C (...)."; None otherwise."""
    if not to_fill:
        return None
    return f"{STILL_TO_FILL_HEAD} " + ", ".join(TO_FILL_NAMES[key] for key in to_fill) + "."


def _open_keyboard(report_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(OPEN_IN_CARLINK, url=_case_link(report_id))]])


def _without_links(markup: InlineKeyboardMarkup):
    rows = [[b for b in row if not b.url] for row in markup.inline_keyboard]
    rows = [row for row in rows if row]
    return InlineKeyboardMarkup(rows) if rows else None


async def _say_with_buttons(target, text: str, markup: InlineKeyboardMarkup, report_id: str,
                            tab: str | None = None) -> None:
    """A message with an [Open in Carlink] button. If Telegram refuses the
    button's address (BadRequest: an address it won't take), the same
    message again with the link in its text and the other buttons. tab:
    the tab the button opens, which the link in the text then opens too."""
    try:
        await target.reply_text(text, reply_markup=markup, link_preview_options=NO_PREVIEW)
    except BadRequest as exc:
        logger.warning("A message with an Open in Carlink button was refused (%s): the link goes in its text",
                       type(exc).__name__)
        await target.reply_text(f"{text}\n{_case_link(report_id, tab)}", reply_markup=_without_links(markup),
                                link_preview_options=NO_PREVIEW)


async def _send_ready_quietly(target, text: str, report_id: str) -> None:
    """The full path's ready answer from the watcher (never raises, as
    _send_quietly): with its buttons, else plain with the link."""
    if target is None:
        return
    try:
        await _say_with_buttons(target, text, _ready_keyboard(report_id), report_id)
    except Exception as exc:
        logger.warning("A ready report's buttons weren't sent (%s): sending its link", type(exc).__name__)
        await _send_quietly(target, f"{text}\n{_case_link(report_id)}", link_preview_options=NO_PREVIEW)


async def _pdf_tap(update: Update, user: Linked, data: str) -> None:
    """[Get PDF here] (settings.telegram_pdf_in_chat on), from a linked
    person in a private chat (the gate and _handle_callback saw to both).
    Everything else is checked now, at tap time (tg_pdf.find_pdf): the link
    again, the account's right to see the case, a filed case with a current
    PDF, the size; then the hourly count. The PDF goes as a document named
    by the case's reference, captioned with what is still to fill in on
    Carlink while anything is (owner, 10 Dec 2026; found.to_fill);
    anything that stops it gets the link instead."""
    target = _reply_target(update)
    if target is None or not _own_private_chat(update):
        return
    report_id = tg_pdf.case_from_tap(data)
    found = await asyncio.to_thread(tg_pdf.find_pdf, str(update.effective_user.id), user.id, report_id)
    words = {"unlinked": PDF_UNLINKED, "password": PDF_PASSWORD, "missing": PDF_MISSING}
    if found.outcome in words:
        await target.reply_text(words[found.outcome])
        return
    linked_words = {"draft": PDF_DRAFT, "not_ready": PDF_NOT_READY, "stale": PDF_STALE, "too_big": PDF_TOO_BIG}
    if found.outcome in linked_words:
        await _say_with_buttons(target, linked_words[found.outcome], _open_keyboard(report_id), report_id)
        return
    if not tg_pdf.claim_send(user.id, report_id):
        await target.reply_text(PDF_ALREADY_SENT)
        return
    if not tg_pdf.sends.take(user.id):
        tg_pdf.release_send(user.id, report_id)
        await _say_with_buttons(target, PDF_RATE, _open_keyboard(report_id), report_id)
        return
    pdf = await asyncio.to_thread(tg_pdf.read_pdf, found.path)
    try:
        if pdf is None:
            raise ValueError("not a whole PDF under the size limit")
        await target.reply_document(document=io.BytesIO(pdf), filename=tg_pdf.file_name(found.ref),
                                    caption=_pdf_caption(found.to_fill), write_timeout=120, read_timeout=60)
    except Exception as exc:
        if _answer_timed_out(exc):
            # The file went up; Telegram's answer didn't come in time: it
            # most likely arrived (review M2). Recorded and counted as sent,
            # and the chat says where it is if it didn't.
            logger.warning("A report PDF's send wasn't confirmed in Telegram (read timeout): recorded as sent")
            await asyncio.to_thread(tg_pdf.record_sent, user.id, report_id, tg_pdf.UNCONFIRMED_DETAIL)
            try:
                await _say_with_buttons(target, PDF_UNCONFIRMED, _open_keyboard(report_id), report_id)
            except Exception as again:
                logger.warning("...nor its link (%s)", type(again).__name__)
            return
        tg_pdf.sends.refund(user.id)
        tg_pdf.release_send(user.id, report_id)
        # Only the error's type: a request's text can name the bot's token.
        logger.warning("A report PDF wasn't sent in Telegram (%s): sending its link", type(exc).__name__)
        try:
            await _say_with_buttons(target, PDF_NOT_SENT, _open_keyboard(report_id), report_id)
        except Exception as again:
            logger.warning("...nor its link (%s)", type(again).__name__)
        return
    await asyncio.to_thread(tg_pdf.record_sent, user.id, report_id)


def _answer_timed_out(exc: BaseException) -> bool:
    """Only a READ timeout means the file reached Telegram: python-telegram-
    bot 22.8 raises TimedOut from httpx's timeout (request/_httpxrequest.py,
    `raise TimedOut from err`); a connect, pool or write timeout means
    nothing, or not all of it, was sent (re-review of review M2)."""
    return isinstance(exc, TimedOut) and isinstance(exc.__cause__, httpx.ReadTimeout)


def _own_private_chat(update: Update) -> bool:
    """The person is the private chat's own (review L3): a private chat's
    id is its user's, so a PDF or a list never goes to someone else's chat
    -- Telegram already makes that so; checked here too."""
    return update.effective_user is not None and update.effective_chat is not None \
        and update.effective_user.id == update.effective_chat.id


@_private_only
async def myreports_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/myreports (settings.telegram_pdf_in_chat on; build_app adds it only
    then): the linked account's own last cases, newest first, one button
    each for its PDF -- the case's reference, date and car, never a plate.
    Someone not connected is told how to connect, from the public reply
    budget; nothing of a case is looked up for them."""
    chat_id = str(update.effective_chat.id)
    async with _lock_for(chat_id):
        if not tg_pdf.on() or not _own_private_chat(update):
            return
        user = await _who(update)
        if _too_soon(chat_id, user):
            return
        if user is None:
            await _tell(update.message, None, MY_REPORTS_NOT_LINKED.format(url=_settings_url()),
                        link_preview_options=NO_PREVIEW)
            return
        mine = await asyncio.to_thread(tg_pdf.my_reports, str(update.effective_user.id), user.id)
        if not mine.linked:
            await update.message.reply_text(PDF_UNLINKED)
            return
        if mine.password:
            await update.message.reply_text(PDF_PASSWORD)
            return
        if not mine.items:
            await update.message.reply_text(MY_REPORTS_NONE)
            return
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(item.label, callback_data=tg_pdf.tap_data(item.report_id))] for item in mine.items
        ])
        n = len(mine.items)
        await update.message.reply_text(MY_REPORTS.format(n=n, s="" if n == 1 else "s"), reply_markup=keyboard)


# ------------------------------------------------------- buttons and Confirm


async def _answer_quietly(query, text: str | None = None) -> None:
    try:
        await query.answer(text)
    except Exception:
        pass  # too old to answer: only tidying


def _claim_tap(update: Update):
    """Run by the gate before its first await: a Confirm tap (staff) claims
    the chat's draft with its finalizing flag, a Submit tap (public) its
    form with submitting, so a second tap, even a near-simultaneous one, is
    only answered -- here, rather than queued behind the chat lock -- and
    saves nothing. (busy answer or None, release or None)."""
    data = update.callback_query.data or ""
    if data.startswith(tg_public.CALLBACK_PREFIX):
        return tg_public.claim_submit(update)
    if data != "confirm":
        return None, None
    claimed = find_session(str(update.effective_chat.id))
    if claimed is None:
        return None, None
    if claimed.finalizing:
        return "Already saving this report -- one moment.", None
    claimed.finalizing = True

    def release() -> None:
        claimed.finalizing = False

    return None, release


@_private_only(claim=_claim_tap)
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat_id = str(update.effective_chat.id)
    data = query.data or ""
    looked, early = _seen(update)
    public = looked and early is None
    # Buttons are untrusted: a public form's (pub:...) do something only for
    # someone not connected, and staff drafts' only for staff -- as _who
    # finds under the chat lock. The gate's early answer only picks whose
    # budget answers the tap, before the lock.
    if data.startswith(tg_public.CALLBACK_PREFIX):
        if not public:
            await _answer_quietly(query)
            return
        await tg_public.answer_callback(update)
        async with _lock_for(chat_id):
            if await _who(update) is None:
                await tg_public.on_callback(update, context)
        return
    if public:
        await tg_public.answer_tap(query)
    elif data.startswith(REMOVE_TAP):
        await _answer_quietly(query, _removal_toast(chat_id, data))
    elif plate_check_on() and data.startswith(PLATE_TAP):
        await _answer_quietly(query, _plate_toast(chat_id, data))
    else:
        await query.answer()
    async with _lock_for(chat_id):
        await _handle_callback(update, context)


async def _handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    chat_id = str(update.effective_chat.id)
    data = query.data or ""
    if data.startswith((LINK_YES, LINK_NO)):
        await _link_tap(update, data)
        return
    user = await _who(update)
    if user is None:
        await tg_public.on_staff_button(update, context)
        return
    if tg_pdf.on() and data.startswith(tg_pdf.PDF_TAP):
        # Not about the chat's draft: it is left as it is (off, a "pdf:"
        # tap goes on below and does nothing, as any unknown button).
        await _pdf_tap(update, user, data)
        return
    session, stale = await _current_session(update, chat_id, user)
    if stale:
        return  # a tap on the draft just thrown away
    if data.startswith(REMOVE_TAP):
        # No AI call, and the draft's round decides whether it still
        # applies. An album's reply still waiting goes on as it would: its
        # redraft keeps a part taken off here off.
        await _removal_tap(update, session, data, user)
        return
    if plate_check_on() and data.startswith(PLATE_TAP):
        # The plate question (M4): no AI call, and its token decides
        # whether it still applies.
        await _plate_tap(update, session, data, user)
        return
    # As a message is (_handle_text): an album's reply still waiting goes
    # first -- under review with its redraft, unless the tap redraws the
    # draft anyway (a side, an insurer, a car type) or is a Confirm, which
    # saves only a draft that has the album's photos (_ready_to_confirm).
    redraws = data.startswith(("side_", "ins_", "body_"))
    confirming = data == "confirm"
    await _flush_album_ack(session, query.message, redraft=None if redraws or confirming else (update, user))
    if (redraws or confirming) and _chat_full_reading(session):
        await query.message.reply_text(CHAT_FULL_BUSY)
        return
    if redraws and getattr(session, "full_draft_id", None) and session.draft is not None:
        # A chat-owned draft: the tap is applied at once, no AI call.
        await _chat_full_tap(update, session, data, user=user)
        return
    if redraws and session.draft is None:
        # An old summary's button with no draft under review -- after a
        # save, /cancel or a restart (QA-G2-5): said so, no AI call. It used
        # to redraft from no photos, on the shared day allowance.
        await query.message.reply_text(BUTTON_FROM_EARLIER if session.photo_paths else NOTHING_OPEN)
        return

    if confirming:
        if not session.draft:
            await query.message.reply_text(NOTHING_TO_CONFIRM)
        elif await _ready_to_confirm(session, query.message, update, user):
            await finalize_report(update, session, chat_id, user)
        return
    elif data.startswith("side_"):
        side = data.replace("side_", "")
        session.damaged_side = side
        session.pending_edits.append(f"the damage is on the {side} side")
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
    elif data.startswith("ins_"):
        ins_name = INSURER_TAPS.get(data)
        if not ins_name:
            return  # unknown button: don't record an insurer nobody chose
        session.insurer_name = ins_name
        session.pending_edits.append(f"insurer is {ins_name}")
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)
    elif data.startswith("body_"):
        b_type = data.replace("body_", "")
        session.vehicle_body_type = b_type
        if session.draft and session.draft.vehicle_info:
            session.draft.vehicle_info.body_type = b_type
        session.pending_edits.append(f"vehicle body type is {b_type}")
        await draft_and_reply(update, session, combined_description(session), redrafting=True, user=user)


def _save_photos(report_id: str, photo_paths: list[str]) -> list[str]:
    """The chat's photos into the case as photo_01, photo_02... in order
    (storage/files.save_photo), the case's folder marked first as a save
    under way (storage/files.mark_saving): a restart before its row leaves
    the marker, and the clean-up removes those files (QA-G2-6) -- touched
    again once they are in: the clean-up counts its age from the last sign
    of life (review M1 of PR #151). Blocking: run in a thread."""
    mark_saving(report_id)
    stored = [save_photo(report_id, p, i) for i, p in enumerate(photo_paths, start=1)]
    mark_saving(report_id)
    return stored


async def _say_saving(msg_target) -> None:
    """SAVING, said once a Confirm will save, before the slow part. One
    try, never raised: the save goes on whether or not it reached the chat
    (only the error's type is logged: a request's text can name the bot's
    token)."""
    if msg_target is None:
        return
    try:
        await msg_target.reply_text(SAVING)
    except Exception as exc:
        logger.warning("The 'saving your report' note wasn't sent (%s); saving anyway", type(exc).__name__)


async def finalize_report(update: Update, session, chat_id: str, user: Linked) -> None:
    # While this runs a second Confirm tap is answered, not saved (see
    # handle_callback). Cleared on failure too, so the user can retry.
    session.finalizing = True
    try:
        await _finalize_report(update, session, chat_id, user)
    finally:
        session.finalizing = False


async def _finalize_report(update: Update, session, chat_id: str, user: Linked) -> None:
    if getattr(session, "full_draft_id", None):
        # A chat-owned draft is filed as the wizard files one.
        await _finalize_chat_full(update, session, chat_id, user)
        return
    msg_target = _reply_target(update)
    external_id = str(update.effective_user.id)

    # Step 8, before anything is written: still this person's Telegram, and
    # inside the daily case cap for accounts without staff ticks.
    still_linked, problem = await asyncio.to_thread(_check_filing, external_id, user.id)
    if problem:
        if not still_linked:
            _drop(chat_id)  # the draft was for an account this Telegram no longer files as
        if msg_target:
            await msg_target.reply_text(problem)
        return

    # Backstop: _keep_temp_files keeps a live draft's photos from the api's
    # day-old cleanup, but if any are gone anyway, save what's left rather
    # than crash.
    present = [p for p in session.photo_paths if Path(p).exists()]
    if len(present) < len(session.photo_paths):
        logger.warning(
            "Confirm in chat %s: %d of %d temp photos are gone; saving without them",
            chat_id, len(session.photo_paths) - len(present), len(session.photo_paths),
        )
        session.photo_paths = present
        _mark_open(chat_id, session)  # by a photo that is there (review L2 of PR #151)
    if not present:
        if msg_target:
            await msg_target.reply_text(
                "The photos for this draft are no longer on the server. Please send them again, then confirm."
            )
        return
    # Every check passed: the save starts, and takes a while.
    await _say_saving(msg_target)
    try:
        # Photos and PDF before the database row, so no SQLite write lock is held
        # while Chromium renders: flushing the row first held it for the whole
        # render, and every other writer (dashboard uploads, autosaves) failed
        # with "database is locked" meanwhile.
        data = session.draft.model_dump()
        # As POST /reports does (api/main.blank_sign_off, limits.checked_our_ref):
        # filing signs nothing off, and Our Ref is staff's to set (review L4).
        data["sign_off"] = SignOffInfo().model_dump()
        if not user.staff:
            data["report_id"] = None
        # The id the draft's AI runs were logged under (_case_id_for).
        report_id = _case_id_for(session)
        # Filed like a wizard case (app/reports/filing.py) before any file is
        # written -- a failure here leaves nothing behind -- and before the
        # render, so the PDF carries the Annex A rows. ai_draft is the AI's own
        # reading (flow.DraftResult), not the draft with the template merged.
        ai_draft = session.ai_draft
        data = await asyncio.to_thread(_file_draft, user.id, data, len(session.photo_paths), ai_draft, report_id)
        # Off the event loop (review M2, 24 Nov 2026): each photo's thumbnail,
        # preview and -- settings.photo_store_compress -- full-size re-save
        # take up to seconds for a camera original sent as a file, and the bot
        # answers nobody meanwhile. The same photos, in the same order, as the
        # list stands now.
        stored_photos = await asyncio.to_thread(_save_photos, report_id, list(session.photo_paths))
        pdf_path: str | None = report_pdf_path(report_id)
        try:
            # The long wait for a Chromium slot (renderer.py): the bot renders
            # seldom, on its own threads. Not saved yet, so the renderer can't
            # look the owner up: told whether their PDF needs the unverified
            # banner (as POST /reports does).
            await asyncio.to_thread(
                render_pdf, data, stored_photos, pdf_path,
                report_id=report_id, unverified=not user.staff, slot_wait=BOT_RENDER_SLOT_WAIT_SECONDS,
            )
        except Exception as exc:
            logger.error("Failed to render PDF for report %s in Telegram: %s", report_id, exc)
            pdf_path = None

        # Everything the row will name still there, the marker touched (files.
        # save_intact): a clean-up that took this save for a cut-off one (it
        # outlived cleanup.UNFINISHED_SAVE_AGE) leaves it not saved -- said,
        # the draft kept for another Confirm, which copies the photos again
        # -- never a case without its photos (review M1 of PR #151).
        if not await asyncio.to_thread(save_intact, report_id, [*stored_photos, pdf_path]):
            logger.error("Telegram save %s: its files went before its row (a clean-up took it for a cut-off "
                         "save); not saved, the draft kept", report_id)
            await asyncio.to_thread(remove_incident_dirs, report_id)
            await _send_quietly(msg_target, NOT_SAVED, about="a Confirm whose files went")
            return
        try:
            still_linked, problem = await asyncio.to_thread(
                _save_case, report_id, external_id, user.id, data, stored_photos, pdf_path, ai_draft
            )
        except Exception:
            remove_incident_dirs(report_id)  # no case row, so no files for one
            raise
    except Exception:
        # Nothing filed (a failure in _save_case removes what was
        # written), the draft kept (finalize_report clears the flag): said,
        # since SAVING promised an answer, then raised for _on_error's log
        # as before (review M1).
        await _send_quietly(msg_target, NOT_SAVED, about="a Confirm's failed save")
        raise
    if problem:
        remove_incident_dirs(report_id)
        if not still_linked:
            _drop(chat_id)
        if msg_target:
            await msg_target.reply_text(problem)
        return
    # Saved: drop the draft before replying, so a reply that fails can't
    # leave it there to be confirmed a second time -- and before anything
    # else, with its open-report marker, so a restart from here on can't
    # say the saved report was stopped (review L1 of PR #151).
    _discard_temp_files(session)
    reset_session(chat_id)
    # The case row is saved: its files are a case's now (QA-G2-6).
    await asyncio.to_thread(unmark_saving, report_id)
    await _say_saved(msg_target, report_id, data, pdf_path)


async def _say_saved(msg_target, report_id: str, data: dict, pdf_path, suggestions: int = 0) -> None:
    """The answer to a Confirm that filed the case. suggestions: how many
    are still open on it (a chat-owned draft's), with where to tick them."""
    # What the case as filed still needs on the website (owner, 10 Dec
    # 2026): said in the answer, and its link opens the first such tab.
    to_fill = still_to_fill(data)
    tab = _to_fill_tab(to_fill)
    if msg_target and tg_pdf.on() and pdf_path is not None:
        # Owner, 4 Dec 2026 (replaces D8): ready, and the PDF on a tap
        # (_pdf_tap checks again then). Without a PDF, the link as before.
        ref = tg_pdf.case_ref(report_id, data)
        text, markup = _ready_text(ref, to_fill), _ready_keyboard(report_id, tab)
        if suggestions:
            head, _, last = text.rpartition("\n")
            text = f"{head}\n\n{_suggestions_line(suggestions)}\n\n{last}"
            markup = InlineKeyboardMarkup([*markup.inline_keyboard, [InlineKeyboardButton(
                f"🔎 Tick {suggestions} suggestion{'' if suggestions == 1 else 's'} on Carlink",
                url=_case_link(report_id, "detection"))]])
        await _say_with_buttons(msg_target, text, markup, report_id, tab)
    elif msg_target:
        # The link, not the PDF file: the PDF stays behind sign-in (D8). No
        # CIR- code: the firm's reference (Our Ref) is issued on the case
        # page, and a made-up one read as if it were.
        reminder = f"{_to_fill_lines(to_fill)}\n\n" if to_fill else ""
        tick = (f"{_suggestions_line(suggestions)}:\n{_case_link(report_id, 'detection')}\n\n"
                if suggestions else "")
        await msg_target.reply_text(
            "✅ Report saved to your cases in Carlink.\n\n"
            f"{reminder}{tick}"
            f"Open it (sign in to see the PDF):\n{_case_link(report_id, tab)}\n\n"
            "Send /new or a photo to file another report.",
            link_preview_options=NO_PREVIEW,
        )


# ------------------------------------------------------------- the app


def _save_bot_username(username: str | None) -> None:
    from app.auth.chat_links import save_bot_username

    db = SessionLocal()
    try:
        save_bot_username(db, username)
        db.commit()
    finally:
        db.close()


# Staging's test bot (CARLINK_STACK=staging; review M1, 4 Dec 2026): never
# the live bot's name or its invitation to the public, whose reports it
# doesn't take (telegram_public.STAGING_ONLY).
STAGING_BOT_NAME = "Carlink STAGING (test only)"
STAGING_BOT_DESCRIPTION = "Test bot for Carlink staff. Not for real reports."


def _staff_commands() -> list:
    return [
        ("start", "Staff: start a new report"),
        ("help", "What I can do"),
        ("cancel", "Staff: stop this report"),
        ("new", "Staff: start a new report"),
        *([("myreports", "Staff: your last 5 reports")] if tg_pdf.on() else []),
        ("link", "Staff: connect this Telegram with a code from Carlink"),
        ("whoami", "Staff: the Carlink account this Telegram files as"),
        ("unlink", "Staff: disconnect this Telegram from Carlink"),
    ]


async def _post_init(app: Application) -> None:
    # The default threads serve every _who lookup and staff's AI drafts and
    # renders; asyncio's own default (cpu + 4) ran out first under load. The
    # public form has its own two (telegram_public._executor).
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=DEFAULT_THREADS, thread_name_prefix="telegram")
    )
    # Public forms idle past a day are closed every hour, even if their
    # sender never writes again; stopped by _post_shutdown.
    tg_public.start_pruning()
    # Drafts the chats held before this start (settings.
    # telegram_chat_full_detection; none while it was off): let go, and
    # their people told; the reports a restart stopped, kept for their
    # chat's next message (QA-G2-4).
    await _after_restart(app.bot)
    # Settings > My Telegram's "Open Telegram" deep link needs the bot's
    # @username, which only the bot knows (initialize() ran getMe).
    try:
        await asyncio.to_thread(_save_bot_username, app.bot.username)
    except Exception as exc:
        logger.warning("Could not save the bot's @username for Settings (%s)", type(exc).__name__)
    steps: list = []
    try:
        steps = _profile_steps(app.bot)
        await _set_profile(steps)
    except RetryAfter as exc:
        # Telegram's flood control: once more after the wait it asks for, in
        # the background (start-up never waits), from the call it refused.
        wait = _retry_after_seconds(exc)
        if wait is None or wait > PROFILE_RETRY_MAX_SECONDS:
            logger.warning("Failed to set bot profile info (%s)", _profile_failure(exc))
            return
        logger.info("Telegram asked to wait %.0f s before setting the bot profile info: trying again then", wait)
        _profile_retry["task"] = asyncio.create_task(_retry_profile(steps, wait))
    except Exception as exc:
        logger.warning("Failed to set bot profile info (%s)", type(exc).__name__)


# The bot's name and descriptions, refused for flood control (RetryAfter):
# tried once more after Telegram's wait, if that wait is at most this long.
# A longer one is given up at once, as before: a try before it ends is only
# refused again. Staging's test bot kept the live bot's name when start-up
# gave up at the first RetryAfter (6 Dec 2026).
PROFILE_RETRY_MAX_SECONDS = 60
_profile_retry: dict = {}  # "task": the retry waiting, cancelled at shutdown


def _profile_steps(bot) -> list:
    """The calls that set the bot's name, descriptions and command list,
    in order, not made yet."""
    if tg_public.staging():
        return [
            functools.partial(_set_name, bot, STAGING_BOT_NAME),
            functools.partial(bot.set_my_description, STAGING_BOT_DESCRIPTION),
            functools.partial(bot.set_my_short_description, STAGING_BOT_DESCRIPTION),
            functools.partial(bot.set_my_commands, _staff_commands()),
        ]
    return [
        functools.partial(_set_name, bot, "Carlink Car Incident Reporter"),
        # What anyone sees before the first message: the public form first.
        functools.partial(
            bot.set_my_description,
            "Carlink, vehicle damage surveyors.\n\n"
            "Had a car accident or damage? Send us a report here: your name, your phone number, the car plate, "
            "what happened and photos. It takes about 3 minutes.\n\n"
            "Carlink staff: connect your account with /link (Carlink → Settings → My Telegram).",
        ),
        functools.partial(bot.set_my_short_description, "Send Carlink a car accident or damage report"),
        functools.partial(bot.set_my_commands, [
            ("start", "Send a car accident or damage report"),
            ("help", "What I can do"),
            ("cancel", "Stop the report you're filling in"),
            ("withdraw", "Take back a report you've sent"),
            ("new", "Staff: start a new report"),
            *([("myreports", "Staff: your last 5 reports")] if tg_pdf.on() else []),
            ("link", "Staff: connect this Telegram with a code from Carlink"),
            ("whoami", "Staff: the Carlink account this Telegram files as"),
            ("unlink", "Staff: disconnect this Telegram from Carlink"),
        ]),
    ]


async def _set_name(bot, name: str) -> None:
    """set_my_name, skipped when the bot is already called that: Telegram's
    flood limit on renaming is tight, and a restart seldom changes the
    name. If the name can't be read, it is set as before."""
    try:
        current = getattr(await bot.get_my_name(), "name", None)
    except Exception:
        current = None
    if current != name:
        await bot.set_my_name(name)


def _profile_failure(exc: Exception) -> str:
    """For the warning: the error's type, and for flood control the wait
    Telegram asked for ("RetryAfter, wait 3600 s"), so the log shows
    whether PROFILE_RETRY_MAX_SECONDS mattered."""
    wait = _retry_after_seconds(exc) if isinstance(exc, RetryAfter) else None
    return f"{type(exc).__name__}, wait {wait:.0f} s" if wait is not None else type(exc).__name__


async def _set_profile(steps: list) -> None:
    """Makes the calls in order. Each one done is taken off `steps`, so a
    retry starts at the one Telegram refused."""
    while steps:
        await steps[0]()
        steps.pop(0)


def _retry_after_seconds(exc: RetryAfter) -> float | None:
    """The wait a RetryAfter asks for, in seconds (python-telegram-bot 22
    gives an int or a timedelta, and warns about the int)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        value = getattr(exc, "retry_after", None)
    if isinstance(value, timedelta):
        return value.total_seconds()
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


async def _profile_wait(seconds: float) -> None:
    """The retry's wait (tests replace this, so no test waits on the clock)."""
    await asyncio.sleep(seconds)


async def _retry_profile(steps: list, wait: float) -> None:
    """The profile's calls left, once more after Telegram's wait (a second
    to spare); then given up with the same warning as before."""
    try:
        await _profile_wait(wait + 1)
        await _set_profile(steps)
    except asyncio.CancelledError:
        return  # shutting down
    except Exception as exc:
        logger.warning("Failed to set bot profile info (%s)", _profile_failure(exc))
    else:
        logger.info("Set the bot profile info on the second try")
    finally:
        if _profile_retry.get("task") is asyncio.current_task():
            _profile_retry.pop("task", None)


async def _post_shutdown(app: Application) -> None:
    tg_public.stop_pruning()
    task = _profile_retry.pop("task", None)
    if task is not None and not task.done():
        task.cancel()


def _update_kind(update) -> str:
    for kind in ("message", "edited_message", "callback_query", "channel_post", "edited_channel_post",
                 "business_message", "my_chat_member", "chat_member", "inline_query"):
        if getattr(update, kind, None) is not None:
            return kind
    return type(update).__name__


def _polling_blip(update, error) -> bool:
    """A network error fetching updates (no update): python-telegram-bot
    tries again by itself and nothing is lost. A BadRequest is Telegram
    refusing the request, never a blip."""
    return update is None and isinstance(error, (NetworkError, TimedOut)) and not isinstance(error, BadRequest)


# A bot token as Telegram writes it (digits, a colon, then 35 letters,
# digits, "_" or "-"; 20+ here, to be safe), and a Bot API path carrying one.
_TOKEN_LIKE = re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}|/bot[^/\s]+")
MAX_BLIP_WORDS = 160


def _blip_words(error) -> str:
    """The error's own words for the log: one line, short, never the bot
    token (a network error's text can repeat the request's URL)."""
    words = " ".join(str(error).split())
    token = settings.telegram_bot_token
    if token:
        words = words.replace(token, "<token>")
    return _TOKEN_LIKE.sub("<token>", words)[:MAX_BLIP_WORDS]


async def _on_error(update, context) -> None:
    """A handler raised. Logged with the update's id and kind and where it
    happened -- never the update itself, which holds names, phone numbers
    and what people typed (review L3), nor the error's text.

    A network blip while fetching updates is one WARNING line instead (its
    type and short words, no traceback): it happens a few times a day, the
    library tries again by itself, and the ERROR tripped the health checks'
    error lines."""
    error = getattr(context, "error", None)
    if _polling_blip(update, error):
        logger.warning("Telegram polling network error (%s: %s); retrying", type(error).__name__, _blip_words(error))
        return
    where = "".join(traceback.format_tb(error.__traceback__)) if error is not None else ""
    logger.error(
        "Telegram update %s (%s) failed: %s\n%s",
        getattr(update, "update_id", None), _update_kind(update), type(error).__name__, where,
    )


def build_app() -> Application:
    init_db()
    # Own AI keys: the bot only reads the secret the api makes, and checks
    # the canary (ai/secretbox.py). Each draft runs on the linked person's
    # key, or the company's if they may use it (Linked.actor).
    from app.ai import secretbox

    secretbox.startup(create=False)
    # PTB's own DEBUG lines print whole updates -- names, phone numbers,
    # contact cards (review L3): never below INFO.
    ptb_log = logging.getLogger("telegram")
    if ptb_log.getEffectiveLevel() < logging.INFO:
        ptb_log.setLevel(logging.INFO)
    application = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .concurrent_updates(CONCURRENT_UPDATES)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    # New messages only. Edited messages and channel posts matched these
    # too, and with no update.message they crashed the handlers.
    new_message = filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler(["start", "new"], start, filters=new_message))
    application.add_handler(CommandHandler("help", help_command, filters=new_message))
    application.add_handler(CommandHandler("cancel", cancel_command, filters=new_message))
    application.add_handler(CommandHandler("link", link_command, filters=new_message))
    application.add_handler(CommandHandler("unlink", unlink_command, filters=new_message))
    application.add_handler(CommandHandler("whoami", whoami_command, filters=new_message))
    application.add_handler(CommandHandler("withdraw", withdraw_command, filters=new_message))
    if tg_pdf.on():
        # Off, /myreports is a command this bot doesn't have (handle_other).
        application.add_handler(CommandHandler("myreports", myreports_command, filters=new_message))
    application.add_handler(CallbackQueryHandler(handle_callback))
    application.add_handler(MessageHandler(filters.PHOTO & new_message, handle_photo))
    application.add_handler(MessageHandler(filters.Document.ALL & new_message, handle_document))
    application.add_handler(MessageHandler(filters.CONTACT & new_message, handle_contact))
    application.add_handler(MessageHandler(filters.LOCATION & new_message, handle_location))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & new_message, handle_text))
    # Last: anything else in a new message (video, voice, a sticker, a
    # command this bot doesn't have). One handler per update, the first
    # that matches.
    application.add_handler(MessageHandler(new_message, handle_other))
    application.add_error_handler(_on_error)
    return application
