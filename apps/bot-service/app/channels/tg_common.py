"""Helpers both Telegram flows use: the staff bot (channels/telegram.py,
which re-exports them, so older code and tests still find them there) and
the public report form (channels/telegram_public.py). Kept here so the
public module never imports telegram.py, which imports it.
"""
import asyncio
import logging
import os
import time
import uuid
from pathlib import Path

from telegram import LinkPreviewOptions, Update

from app.conversation.state import drop_session
from app.storage.files import tmp_dir

logger = logging.getLogger("app.channels.telegram")

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
# "Connect first" and "private chat only": at most this often per chat, so
# a stranger's album (or a busy group) gets one answer, not one per message.
REPLY_EVERY_SECONDS = 60 * 60
# The api's cleanup deletes storage/tmp files after a day (intake/cleanup.py
# TMP_MAX_AGE), so a draft idle longer than that may have lost its photos.
SESSION_MAX_IDLE_SECONDS = 24 * 60 * 60
# In-memory tables keyed by chat or Telegram user (prompts, "said at"
# times, chat locks) are pruned past this many entries.
MAX_ENTRIES = 5000

# "connect:<chat>", "group:<chat>", "ai-off:<chat>", "pub-welcome:<chat>"...
# -> when last said.
_told_at: dict[str, float] = {}


def _first_in(key: str, seconds: float) -> bool:
    """Whether to say the thing keyed `key` now, at most once per `seconds`
    (and if so, it counts as said)."""
    now = time.monotonic()
    last = _told_at.get(key)
    if last is not None and now - last < seconds:
        return False
    if len(_told_at) >= MAX_ENTRIES:
        # Day-long keys (a blocked sender's notice) outlive the hour: kept
        # until a day has passed, everything else after an hour.
        for old in [k for k, at in _told_at.items() if now - at >= max(REPLY_EVERY_SECONDS, _keep_for(k))]:
            del _told_at[old]
    _told_at[key] = now
    return True


def _keep_for(key: str) -> float:
    return SESSION_MAX_IDLE_SECONDS if key.startswith("pub-blocked:") else 0


def _forwarded(message) -> bool:
    return getattr(message, "forward_origin", None) is not None


def _telegram_name(tg_user) -> str | None:
    return getattr(tg_user, "full_name", None) or getattr(tg_user, "first_name", None)


def _reply_target(update: Update):
    return update.message or (update.callback_query.message if update.callback_query else None)


# One per chat, held by every handler, so updates from one chat run one at
# a time: a /cancel can't delete photos a Confirm is still copying.
_chat_locks: dict[str, asyncio.Lock] = {}


def _lock_for(chat_id: str) -> asyncio.Lock:
    """The chat's lock. Past MAX_ENTRIES chats, the locks nobody holds or
    waits for are forgotten first (review L5): a lock is taken in the same
    step as it is looked up here, so a free one is never in use."""
    lock = _chat_locks.get(chat_id)
    if lock is None:
        if len(_chat_locks) >= MAX_ENTRIES:
            for key in [k for k, v in _chat_locks.items() if not v.locked() and not getattr(v, "_waiters", None)]:
                del _chat_locks[key]
        lock = _chat_locks[chat_id] = asyncio.Lock()
    return lock


def _new_temp_path(ext: str) -> Path:
    # Random, not {chat_id}_{n}: the dashboard API takes any storage/tmp
    # file by name (temp_photo_paths), and chat ids are easy to guess.
    return tmp_dir() / f"tg-{uuid.uuid4().hex}{ext}"


def _discard_temp_files(session) -> None:
    """Deletes a session's downloads from storage/tmp once its case is saved
    or its draft is dropped, rather than leaving them there for a day --
    and its open-report marker with them (_mark_open)."""
    for path in session.photo_paths:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not delete temp file %s: %s", path, exc)
    _unmark_open(session)


# A staff chat's open report, marked on disk while it is open (QA-G2-4): a
# chat's state lives in memory, so a restart (every deploy) forgets every
# report people were making, and nothing told them. One small file per chat
# with a report open, in storage/tmp/OPEN_FOLDER, named by the chat's id
# (the bot works in private chats only, so it is the person's Telegram id:
# for staff, what chat_links.external_id holds already), holding only the
# name of the report's first photo in storage/tmp (a random tg-<hex> name).
# Nothing else: no name, plate, words or photo. It counts only while that
# photo is still there. Every normal end of a report -- saved, /cancel,
# /start, expired, filed as another account -- deletes the report's photos
# and this file (_discard_temp_files), so after a restart a file whose
# photo is still there is a report the restart stopped: the chat's next
# message is told so once (telegram._current_session), and the file goes.
# The api's day-old clean-up of storage/tmp takes the photo; the bot's
# start-up deletes files whose photo has gone (prune_open_markers). Not a
# photo the api's temp_photo_paths can take: those must be directly in
# storage/tmp, never in a folder below it.
OPEN_FOLDER = "telegram-open"


def _open_path(chat_id: str) -> Path | None:
    """The chat's marker, or None for an id that isn't a plain number (or
    no storage folder to put it in)."""
    chat_id = str(chat_id)
    if not chat_id.lstrip("-").isdigit():
        return None
    try:
        return tmp_dir() / OPEN_FOLDER / chat_id
    except OSError:
        return None


def _mark_open(chat_id: str, session) -> None:
    """A staff report's first photo is in, or its photo list was replaced:
    its marker (above), written afresh with the first photo's name, always
    (review L2 of PR #151: a marker naming a photo that's gone tells no
    one). Never raises: without it, a restart is only not told, as before."""
    if not session.photo_paths:
        return
    path = _open_path(chat_id)
    if path is None:
        return
    try:
        path.parent.mkdir(exist_ok=True)
        name = Path(session.photo_paths[0]).name
        path.write_text(name, encoding="utf-8")
        session.open_marker, session.open_marker_photo = str(path), name
    except OSError as exc:
        logger.warning("Telegram: the open report's marker wasn't written (%s)", type(exc).__name__)


def _marked_photo(path: Path) -> Path | None:
    """The first photo a marker names, if it is still in storage/tmp."""
    try:
        name = path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None
    if not name.startswith("tg-") or Path(name).name != name:
        return None
    try:
        photo = tmp_dir() / name
        return photo if photo.is_file() else None
    except OSError:
        return None


def _unmark_open(session) -> None:
    """The report's marker, once its photos are gone: only if it still
    names the photo this report wrote it with (a newer report's is never
    touched)."""
    marker = getattr(session, "open_marker", None)
    if not marker:
        return
    name = getattr(session, "open_marker_photo", None)
    session.open_marker = session.open_marker_photo = None
    path = Path(marker)
    try:
        if path.read_text(encoding="utf-8").strip() != name:
            return
        path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        logger.warning("Telegram: the open report's marker wasn't deleted (%s)", type(exc).__name__)


def _forget_open(chat_id: str) -> None:
    """The chat's marker, gone: a new report starts (/start, /cancel), or
    the chat was told at start-up already."""
    path = _open_path(chat_id)
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Telegram: the open report's marker wasn't deleted (%s)", type(exc).__name__)


def _stopped_by_restart(chat_id: str) -> bool:
    """Whether this chat had a report open that a restart stopped (a marker
    whose photo is still there). Asked only when the chat has no state in
    memory; the marker is gone afterwards either way. Never raises."""
    path = _open_path(chat_id)
    if path is None or not path.is_file():
        return False
    stopped = _marked_photo(path) is not None
    _forget_open(chat_id)
    return stopped


def prune_open_markers() -> int:
    """At start-up: the markers whose photo has gone (the report ended, or
    the api's clean-up took it after a day) -- nothing left to tell. Returns
    how many went. Never raises."""
    gone = 0
    try:
        folder = tmp_dir() / OPEN_FOLDER
        markers = [p for p in folder.iterdir() if p.is_file() and not p.is_symlink()] if folder.is_dir() else []
    except OSError:
        return 0
    for path in markers:
        if _marked_photo(path) is None:
            try:
                path.unlink(missing_ok=True)
                gone += 1
            except OSError:
                continue
    return gone


def _keep_temp_files(session) -> None:
    """Marks a live draft's downloads as fresh. The api's cleanup deletes
    storage/tmp files by age (mtime), so a draft worked on for over a day
    would otherwise lose its earliest photos; an idle one expires first."""
    for path in session.photo_paths:
        try:
            os.utime(path)
        except OSError:
            pass


def _stop_public(session) -> None:
    """A public form's pending album reply, so it isn't sent for a form
    that is gone."""
    form = getattr(session, "public", None)
    task = getattr(form, "ack_task", None)
    if task is not None and not task.done():
        task.cancel()


def _drop(chat_id: str) -> None:
    """Forgets the chat's session and its downloads, keeping nothing -- the
    open-report marker of one a restart stopped too (_forget_open)."""
    session = drop_session(chat_id)
    if session is not None:
        _stop_public(session)
        _discard_temp_files(session)
    _forget_open(chat_id)
