"""Small fixes batch 6, fix 1: one "Got N photos" per Telegram album, not
one per photo.

Telegram delivers each photo of an album as its own update, sharing
message.media_group_id. A staff member's 40 photos (4 albums of 10) used to
fill the chat with 40 "📸 Got N photos" lines. Now an album's photos get one
reply, telegram.ALBUM_SECONDS after the last one, with the total; a photo
on its own is answered at once, as before. Checked here:

  1. an album of 5: nothing while it comes in, then exactly one "Got 5
     photos" and the template, and no timer left behind;
  2. two photos on their own: two replies at once, as before;
  3. two albums back to back: one reply with the total;
  4. a message sent before the album's wait is over (words, a file): the
     album's reply goes first, then the message's own answer, as when every
     photo had one; nothing more after the wait;
  5. /cancel before the wait is over: no reply for the album;
  6. a photo on its own straight after an album: one reply with the total,
     the album's own dropped;
  7. the 40-photo cap (review L3): the album's reply first, saying the
     limit is reached (no "Send more"), then the photos past it refused as
     before; a photo on its own that reaches 40 says the same;
  8. the real wait (telegram._album_wait) with ALBUM_SECONDS cut to 0; and
     ALBUM_SECONDS is about 2 s;
  9. races, through the real handlers and the real chat lock, run at once
     as python-telegram-bot runs them (review L5): a whole album at once; a
     timer whose wait ends while the next photo holds the lock; a timer
     queued on the lock behind a message; a message queued behind a timer
     that is sending -- each time one "Got N", one template, then the
     message's answer, nothing twice;
 10. the reply a message flushes can't be sent (review L1): the message is
     still handled (its words reach the draft, the file is added), one
     WARNING with the error's type only;
 11. the timer's reply hits a network blip (review L2): one more try; a
     second failure is one WARNING, and the template waits for the next
     reply.

Small fixes batch 7 (fixes 3 and 4): image FILES sent together share a
media_group_id too, and an album sent while the draft is in review used to
run one full AI redraft per photo (10 photos, 10 Gemini calls). Checked:

 12. image files sent together: one "Got N photos" (no "📄 Got ..." per
     file), a refused one answered at once, the resized ones counted once;
     a file on its own still answered at once;
 13. an album in review: nothing while it comes in, then one "Photos
     added" and ONE redraft with every photo and the album's caption -- the
     draft the last of the old per-photo redrafts made; a photo on its own
     in review as before; one straight after an album: one redraft; files
     sent together in review: the same as an album;
 14. a message before the review album's wait is over: words, a side tap
     or an insurer tap redraft once (their own redraft has every photo);
     "confirm" and the Confirm tap get the album's redraft first, then
     save; a file on its own: its own redraft only (it has the album's
     photos too), and a file refused: the album's redraft after the
     refusal; /cancel: nothing;
 15. races in review through the real handlers and the real chat lock: an
     album at once; a timer whose wait ends while the next photo holds the
     lock; a timer queued behind a message; a Confirm queued behind the
     timer's redraft -- one redraft each time, the report saved after it;
 16. the timer's redraft: not for a Telegram disconnected meanwhile; an
     error in it is one WARNING with its type only, never raised, and a
     Confirm afterwards redrafts first; the sender's lookup failing (a
     busy database): the person is told, the redraft stays owed -- the
     next message that redrafts, or a Confirm, makes it (PR #102 review,
     finding 2); a tap or a file that changes nothing doesn't (no AI
     call each, PR #102 re-check);
 17. the 40-photo cap in review: the album's "Photos added (40 in all)"
     and its redraft first, then the refusals; with the AI failing, ONE
     AI call for an album or files past the cap, not one per refusal;
 18. with the REAL draft_and_reply (build_draft faked: no AI): it says
     whether the draft was updated; a Confirm whose album redraft fails
     (the AI failing, an account's one AI turn busy) saves nothing and
     says so, a second Confirm saves the draft as it is, a message tries
     again; the failure logged with its type and where, never its text
     (PR #102 review, findings 1 and 4).

No test waits on the clock: the album's wait is in the test's hands
(AlbumClock), and so are a download, a reply and a message's lookup
(gates); _send_quietly's retry wait is cut to 0. Offline: fake Telegram
updates and downloads, no AI call, a temporary database and storage folder.
Made-up people only.

    python scripts/test_telegram_album.py
"""
import asyncio
import dataclasses
import logging
import os
import sys
import tempfile
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-album-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
TOKEN = fake_telegram_token("123456789", "fake-token-for-album-tests-abcdefghijk")
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402
from sqlalchemy.exc import OperationalError  # noqa: E402
from telegram.error import NetworkError, RetryAfter  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
from app.api import limits  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.conversation import state  # noqa: E402
from app.conversation.flow import build_template_prompt  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, User  # noqa: E402

CHAT = 6601
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (30, 120, 200)).save(_photo, "JPEG")
FAILS: list = []
CAP = tg.MAX_PHOTOS_PER_DRAFT
WORDS = "Rear ended at a junction, car TST 1234"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def got(n: int) -> str:
    return f"📸 Got {n} photo{'' if n == 1 else 's'}. Send more, or tell me what happened."


GOT_CAP = f"📸 Got {CAP} photos. That's the {CAP}-photo limit; now tell me what happened."
LIMIT = f"{CAP} photos is the limit for one report"
TEMPLATE = build_template_prompt()
FILE_ADDED = "📄 Got scan.png: added to this report as a photo."


def retry_after(seconds: int) -> RetryAfter:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # its own __init__ reads the int and warns
        return RetryAfter(seconds)


# --- fake Telegram --------------------------------------------------------------

class Gate:
    """A point a handler waits at, in the test's hands: `reached` once a
    handler is there, and it goes on once `opened`."""

    def __init__(self):
        self.reached = asyncio.Event()
        self.opened = asyncio.Event()

    async def through(self):
        self.reached.set()
        await self.opened.wait()


# While a Gate is set here, a download, a "📸" reply, a message's lookup
# (under the chat lock) and a draft wait at it. Replies whose words start so
# raise, in order.
GATES: dict = {"download": None, "reply": None, "who": None, "draft": None}
REPLY_FAULTS: list = []  # (start of the words, the error to raise)
TRIED: list = []  # every reply tried, sent or not
DRAFTED: list = []
SEEN: list = []  # per draft: (how many photos it had, redrafting)
FINALIZED: list = []  # per save: (its photos, how many drafts were made before it)
DRAFT_FAULTS: list = []  # errors the next drafts raise, in order
NOT_DRAFTED = [0]  # how many of the next drafts aren't made (returning False, as the real one does)


class Outbox:
    def __init__(self):
        self.sent: list[str] = []

    @property
    def texts(self) -> list[str]:
        return list(self.sent)


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False, document=None, media_group_id=None, caption=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto()] if photo else []
        self.document = document
        self.media_group_id = media_group_id
        self.forward_origin = None

    async def reply_text(self, text, **_kw):
        TRIED.append(text)
        if GATES["reply"] is not None and text.startswith("📸"):
            await GATES["reply"].through()
        await asyncio.sleep(0)
        if REPLY_FAULTS and text.startswith(REPLY_FAULTS[0][0]):
            raise REPLY_FAULTS.pop(0)[1]
        self.outbox.sent.append(text)


class FakeFile:
    async def download_to_drive(self, path):
        if GATES["download"] is not None:
            await GATES["download"].through()
        Path(path).write_bytes(_photo.read_bytes())


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeDocument(FakePhoto):
    def __init__(self, mime_type: str, file_name: str):
        self.mime_type = mime_type
        self.file_name = file_name


def message_update(outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


async def photo(out: Outbox, album: str | None = None, caption: str | None = None) -> None:
    await tg.handle_photo(message_update(out, photo=True, media_group_id=album, caption=caption), None)


async def text(out: Outbox, words: str) -> None:
    await tg.handle_text(message_update(out, text=words), None)


async def document(out: Outbox, batch: str | None = None, mime: str = "image/png", name: str = "scan.png") -> None:
    await tg.handle_document(message_update(out, document=FakeDocument(mime, name), media_group_id=batch), None)


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message

    async def answer(self, *_a, **_kw):
        await asyncio.sleep(0)


async def tap(out: Outbox, data: str) -> None:
    """A button on the draft (Confirm, a side), as the gate and the chat
    lock take it."""
    query = FakeQuery(data, FakeMessage(out))
    await tg.handle_callback(SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=query.message, message=None, callback_query=query,
    ), None)


async def fake_draft(update, sess, description, redrafting=False, *, user):
    """The draft, without AI: its words and photos recorded, the draft
    under review; True as the real one returns it, once the draft is
    updated (no album's redraft owed any more)."""
    if GATES["draft"] is not None:
        await GATES["draft"].through()
    DRAFTED.append(description)
    SEEN.append((len(sess.photo_paths), redrafting))
    if DRAFT_FAULTS:
        raise DRAFT_FAULTS.pop(0)
    if NOT_DRAFTED[0]:
        NOT_DRAFTED[0] -= 1
        await tg._reply_target(update).reply_text("(not drafted)")
        return False
    sess.stage = state.Stage.AWAITING_CONFIRMATION
    sess.draft = sess.draft or SimpleNamespace(vehicle_info=None)
    sess.album_redraft_owed = False
    await tg._reply_target(update).reply_text("(draft)")
    return True


async def fake_finalize(update, sess, chat_id, user):
    """Confirm, without saving anything: what it would have filed."""
    FINALIZED.append((len(sess.photo_paths), len(DRAFTED)))
    await tg._reply_target(update).reply_text("(saved)")


_real_who = tg._who


async def gated_who(update):
    """A message's lookup (under the chat lock) waits for its gate: the
    message then holds the lock as long as the test likes."""
    if GATES["who"] is not None and getattr(update.message, "text", None):
        await GATES["who"].through()
    return await _real_who(update)


async def settle() -> None:
    """Lets every task that can run, run (no clock involved)."""
    for _ in range(30):
        await asyncio.sleep(0)


def session():
    return state.find_session(str(CHAT))


def chat_lock() -> asyncio.Lock:
    return tg._lock_for(str(CHAT))


def queued_on_lock() -> int:
    """How many wait for the chat lock (asyncio.Lock's own queue, as
    tg_common._lock_for reads it)."""
    return len(getattr(chat_lock(), "_waiters", None) or ())


async def until(cond, what: str, seconds: float = 10.0) -> None:
    """Waits for cond() -- a handler's lookups run in threads, so a few
    turns of the loop aren't always enough. Only how long it may take is
    on the clock, never what happens."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while not cond():
        if loop.time() > end:
            raise AssertionError(f"timed out waiting: {what}")
        await asyncio.sleep(0.005)


def fresh() -> Outbox:
    state.reset_session(str(CHAT))
    for gate in GATES:
        GATES[gate] = None
    REPLY_FAULTS.clear()
    TRIED.clear()
    DRAFTED.clear()
    SEEN.clear()
    FINALIZED.clear()
    DRAFT_FAULTS.clear()
    NOT_DRAFTED[0] = 0
    LOG.take()
    return Outbox()


def live_album_tasks() -> list:
    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]


class Log(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)

    def take(self) -> list[str]:
        out, self.records = self.records, []
        return [r.getMessage() for r in out if r.levelno >= logging.WARNING]


LOG = Log()


class AlbumClock:
    """The album's wait (telegram._album_wait) in the test's hands: each
    album photo still cancels the wait before it and starts its own, but no
    wait is over until the test ends it -- however slow a photo's save is.
    waits: each timer whose wait started, with the event that ends it."""

    def __init__(self):
        self.waits: dict[asyncio.Task, asyncio.Event] = {}
        self.all_up = False
        self.patch = mock.patch.object(tg, "_album_wait", self._wait)

    async def _wait(self):
        if self.all_up:
            return
        ev = asyncio.Event()
        self.waits[asyncio.current_task()] = ev
        await ev.wait()

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    async def end(self, timer: asyncio.Task) -> None:
        """That timer's wait is over (it goes on to the lock) -- once it has
        started: a timer just made by a photo may not have run yet."""
        await until(lambda: timer in self.waits, "the album timer's wait to start")
        self.waits[timer].set()

    def end_all(self):
        """Every wait, now and later, is over at once."""
        self.all_up = True
        for ev in self.waits.values():
            ev.set()

    async def time_up(self) -> None:
        """The wait is over: the album's one live timer runs, and this
        returns once it is done."""
        task = session().album_ack
        assert task is not None and not task.done(), "no album timer waiting"
        await self.end(task)
        await task
        await settle()


# --- the checks -------------------------------------------------------------------

async def check_one_album() -> None:
    print("1. an album of 5 photos: one reply, after the last")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(5):
            await photo(out, album="alb-1")
        await settle()
        check(out.texts == [], "nothing while the album comes in", out.texts)
        check(len(session().photo_paths) == 5, "all 5 photos are on the draft", len(session().photo_paths))
        check(len(live_album_tasks()) == 1, "one timer waiting (each photo cancelled the one before)",
              len(live_album_tasks()))
        await clock.time_up()
    check(out.texts == [got(5), TEMPLATE], "then exactly one 'Got 5 photos', and the template once", out.texts)
    check(session().album_ack is None and not live_album_tasks(), "no timer left behind")


async def check_single_photos() -> None:
    print("2. two photos on their own: answered at once, as before")
    out = fresh()
    await photo(out)
    check(out.texts == [got(1), TEMPLATE], "the first: 'Got 1 photo' and the template, at once", out.texts)
    await photo(out)
    check(out.texts == [got(1), TEMPLATE, got(2)], "the second: 'Got 2 photos', at once", out.texts)
    await settle()
    check(session().album_ack is None and not live_album_tasks() and len(out.texts) == 3,
          "no timer, nothing more", out.texts)


async def check_two_albums() -> None:
    print("3. two albums back to back (10 + 5): one reply with the total")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(10):
            await photo(out, album="alb-a")
        for _ in range(5):
            await photo(out, album="alb-b")
        await settle()
        check(out.texts == [], "nothing while they come in", out.texts)
        await clock.time_up()
    check(out.texts == [got(15), TEMPLATE], "one 'Got 15 photos' and the template", out.texts)


async def check_message_first() -> None:
    print("4. a message before the album's wait is over: the album's reply first")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-c")
        await text(out, WORDS)
        check(out.texts == [got(3), TEMPLATE, "(draft)"] and DRAFTED == [WORDS],
              "words: 'Got 3 photos' and the template, then the draft, in that order", out.texts)
        check(session().album_ack is None, "the album's timer is gone")
        clock.end_all()
        await settle()
    check(len(out.texts) == 3, "nothing more once the wait would have ended", out.texts)

    out = fresh()
    with AlbumClock() as clock:
        for _ in range(2):
            await photo(out, album="alb-d")
        await document(out)
        clock.end_all()
        await settle()
    check(out.texts == [got(2), TEMPLATE, FILE_ADDED],
          "a file: the album's reply and the template first, then the file's, once each", out.texts)


async def check_cancel() -> None:
    print("5. /cancel before the wait is over: no reply for the album")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-e")
        task = session().album_ack
        await tg.cancel_command(message_update(out, text="/cancel"), SimpleNamespace(args=[]))
        clock.end_all()
        await settle()
    check(out.texts == [tg.CANCELLED], "only 'Cancelled'", out.texts)
    check(task is not None and task.done() and not live_album_tasks(), "the album's timer is stopped")


async def check_single_after_album() -> None:
    print("6. a photo on its own straight after an album")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-f")
        await photo(out)
        check(out.texts == [got(4), TEMPLATE], "one 'Got 4 photos' (the total) and the template, at once", out.texts)
        clock.end_all()
        await settle()
    check(out.texts == [got(4), TEMPLATE] and not live_album_tasks(), "the album's own reply is dropped", out.texts)


def filled(count: int) -> None:
    """The draft already holds `count` photos, its template sent."""
    filler = Path(_tmp, "filler.jpg")
    filler.write_bytes(_photo.read_bytes())
    session().photo_paths = [str(filler)] * count
    session().template_sent = True


async def check_cap() -> None:
    print("7. the 40-photo cap (review L3)")
    out = fresh()
    filled(CAP - 2)
    with AlbumClock():
        for _ in range(4):
            await photo(out, album="alb-g")
        await settle()
    check(len(out.texts) == 3 and out.texts[0] == GOT_CAP and all(t.startswith(LIMIT) for t in out.texts[1:]),
          "an album past the cap: 'Got 40 photos. That's the 40-photo limit' first, then the 2 refusals", out.texts)
    check(not any("Send more" in t for t in out.texts) and session().album_ack is None and not live_album_tasks()
          and len(session().photo_paths) == CAP, "never 'Send more'; no timer left; 40 photos kept", out.texts)

    out = fresh()
    filled(CAP - 2)
    with AlbumClock() as clock:
        for _ in range(2):
            await photo(out, album="alb-g2")
        await clock.time_up()
    check(out.texts == [GOT_CAP], "an album that ends at exactly 40: its one reply says the limit", out.texts)

    out = fresh()
    filled(CAP - 1)
    await photo(out)
    await photo(out)
    check(out.texts[:1] == [GOT_CAP] and len(out.texts) == 2 and out.texts[1].startswith(LIMIT),
          "a photo on its own that reaches 40 says the limit; the next is refused as before", out.texts)


async def check_real_wait() -> None:
    print("8. the real wait")
    check(1.5 <= tg.ALBUM_SECONDS <= 2.5, f"ALBUM_SECONDS is about 2 s ({tg.ALBUM_SECONDS})")
    out = fresh()
    with mock.patch.object(tg, "ALBUM_SECONDS", 0):
        await photo(out, album="alb-h")
        task = session().album_ack
        check(task is not None and out.texts == [], "an album's photo: a timer, no reply yet", out.texts)
        if task is not None:
            await task
    check(out.texts == [got(1), TEMPLATE], "telegram._album_wait ends and the reply goes", out.texts)


async def check_races() -> None:
    print("9. races through the real handlers and the real chat lock (review L5)")
    out = fresh()
    with AlbumClock() as clock:
        await asyncio.gather(*(photo(out, album="alb-r0") for _ in range(10)))
        await settle()
        check(out.texts == [] and len(live_album_tasks()) == 1, "10 photos handled at once: one timer waiting",
              (out.texts, len(live_album_tasks())))
        await clock.time_up()
    check(out.texts == [got(10), TEMPLATE], "... then one 'Got 10 photos' and the template", out.texts)

    # (a) The first photo's wait ends while the second photo holds the lock.
    out = fresh()
    with AlbumClock() as clock:
        await photo(out, album="alb-r1")
        first = session().album_ack
        GATES["download"] = gate = Gate()
        second = asyncio.create_task(photo(out, album="alb-r1"))
        await gate.reached.wait()  # the second photo holds the lock, in its download
        holding = chat_lock().locked()
        await clock.end(first)  # the first timer's wait is over: it goes for the lock
        await until(lambda: queued_on_lock() == 1, "the first timer queued on the lock")
        queued = not first.done() and out.texts == []
        gate.opened.set()
        await second
        await settle()
        check(holding and queued, "(a) the second photo holds the lock; the first timer waits for it, nothing sent")
        check(first.done() and session().album_ack is not first and len(clock.waits) == 2,
              "(a) the second photo stops the first timer and starts its own", (first.done(), len(clock.waits)))
        await clock.time_up()
    check(out.texts == [got(2), TEMPLATE] and not live_album_tasks(),
          "(a) then exactly one 'Got 2 photos' and one template", out.texts)

    # (b) The timer is queued on the lock behind a message.
    out = fresh()
    with AlbumClock() as clock, mock.patch.object(tg, "_who", gated_who):
        await photo(out, album="alb-r2")
        await photo(out, album="alb-r2")
        timer = session().album_ack
        GATES["who"] = gate = Gate()
        message = asyncio.create_task(text(out, WORDS))
        await gate.reached.wait()  # the message holds the lock
        holding = chat_lock().locked()
        await clock.end(timer)
        await until(lambda: queued_on_lock() == 1, "the timer queued on the lock")
        queued = not timer.done() and out.texts == []
        gate.opened.set()
        await message
        await settle()
    check(holding and queued, "(b) the message holds the lock; the timer waits behind it, nothing sent")
    check(out.texts == [got(2), TEMPLATE, "(draft)"] and DRAFTED == [WORDS] and timer.done()
          and not live_album_tasks(),
          "(b) 'Got 2 photos', the template, then the draft: once each", out.texts)

    # (b2) The other way round: the timer is sending; a message waits behind it.
    out = fresh()
    with AlbumClock() as clock:
        await photo(out, album="alb-r3")
        timer = session().album_ack
        GATES["reply"] = gate = Gate()
        await clock.end(timer)
        await gate.reached.wait()  # the timer holds the lock, sending
        sending = chat_lock().locked() and not timer.done()
        message = asyncio.create_task(text(out, WORDS))
        await until(lambda: queued_on_lock() == 1, "the message queued on the lock")
        waiting = not message.done() and out.texts == []
        gate.opened.set()
        await message
        await settle()
    check(sending and waiting, "(b2) the timer holds the lock while it sends; the message waits for it")
    check(out.texts == [got(1), TEMPLATE, "(draft)"] and DRAFTED == [WORDS] and timer.done(),
          "(b2) 'Got 1 photo', the template, then the draft: once each", out.texts)


async def check_flush_fails() -> None:
    print("10. the reply a message flushes can't be sent (review L1)")
    for label, faults in (("a network error, twice", [("📸", NetworkError("httpx.ReadError: "))] * 2),
                          ("flood control (RetryAfter)", [("📸", retry_after(30))])):
        out = fresh()
        REPLY_FAULTS.extend(faults)
        with AlbumClock() as clock:
            await photo(out, album="alb-f1")
            await photo(out, album="alb-f1")
            raised = None
            try:
                await text(out, WORDS)
            except Exception as exc:  # what the old flush let through
                raised = exc
            clock.end_all()
            await settle()
        warned = LOG.take()
        error = type(faults[0][1]).__name__
        check(raised is None and DRAFTED == [WORDS] and session().description == WORDS and out.texts == ["(draft)"],
              f"{label}: the words still reach the draft", (repr(raised), DRAFTED, out.texts))
        check(warned == [f"A message about an album's photos wasn't sent ({error})"]
              and TRIED.count(got(2)) == len(faults),
              f"{label}: one WARNING, its type only; tried {len(faults)} time(s)", (warned, TRIED))

    out = fresh()
    REPLY_FAULTS.extend([("📸", NetworkError("httpx.ReadError: "))] * 2)
    with AlbumClock() as clock:
        await photo(out, album="alb-f2")
        raised = None
        try:
            await document(out)
        except Exception as exc:
            raised = exc
        clock.end_all()
        await settle()
    LOG.take()
    check(raised is None and FILE_ADDED in out.texts and len(session().photo_paths) == 2,
          "a file: still added to the draft", (repr(raised), out.texts))


async def check_timer_retry() -> None:
    print("11. the timer's reply hits a network blip (review L2)")
    out = fresh()
    REPLY_FAULTS.append(("📸", NetworkError("httpx.ReadError: ")))
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-t1")
        await clock.time_up()
    check(out.texts == [got(3), TEMPLATE] and TRIED.count(got(3)) == 2 and LOG.take() == [],
          "one blip: tried once more, then 'Got 3 photos' and the template; no warning", (out.texts, TRIED))

    out = fresh()
    REPLY_FAULTS.extend([("📸", NetworkError(f"httpx.ConnectError: /bot{TOKEN}/sendMessage"))] * 2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-t2")
        await clock.time_up()
    warned = LOG.take()
    check(out.texts == [] and warned == ["A message about an album's photos wasn't sent (NetworkError)"]
          and not session().template_sent,
          "two blips: nothing sent, one WARNING (its type only), the template not counted as sent", (out.texts, warned))
    await photo(out)
    check(out.texts == [got(4), TEMPLATE], "the next photo: 'Got 4 photos' and the template", out.texts)

    out = fresh()
    REPLY_FAULTS.extend([(TEMPLATE[:20], NetworkError("httpx.ReadError: "))] * 2)
    with AlbumClock() as clock:
        await photo(out, album="alb-t3")
        await clock.time_up()
    LOG.take()
    check(out.texts == [got(1)] and not session().template_sent, "the template can't be sent: not counted as sent",
          out.texts)
    await photo(out)
    check(out.texts == [got(1), got(2), TEMPLATE], "... so the next reply brings it", out.texts)


# --- batch 7: files sent together, and albums in review -----------------------------

def added(n: int) -> str:
    return f"📸 Photos added ({n} in all)."


def one_added(n: int) -> str:
    return f"📸 Photo added ({n} in all)."


ONLY_PHOTOS = "Sorry, I can only use photos"
CAPTION = "Also the rear bumper"


def in_review(count: int = 2) -> None:
    """A draft under review: `count` photos, its first draft made."""
    filled(count)
    s = session()
    s.description = WORDS
    s.stage = state.Stage.AWAITING_CONFIRMATION
    s.draft = SimpleNamespace(vehicle_info=None)


def shrinking(times: int):
    """storage/files.shrink_oversized for the next `times` files: each
    replaced by a smaller copy; the rest left as they are (None)."""
    left = [times]

    def shrink(path):
        if left[0] <= 0:
            return None
        left[0] -= 1
        small = Path(path).with_name(f"{Path(path).stem}-small.jpg")
        small.write_bytes(Path(path).read_bytes())
        return small

    return mock.patch.object(tg, "shrink_oversized", shrink)


async def check_file_batch() -> None:
    print("12. image files sent together: one reply, as an album's")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(4):
            await document(out, batch="files-1")
        await settle()
        check(out.texts == [] and len(session().photo_paths) == 4 and len(live_album_tasks()) == 1,
              "nothing while the 4 files come in; all on the draft; one timer waiting", out.texts)
        await clock.time_up()
    check(out.texts == [got(4), TEMPLATE], "then one 'Got 4 photos' and the template, no '📄 Got ...' per file",
          out.texts)
    check(session().album_ack is None and not live_album_tasks(), "no timer left behind")

    out = fresh()
    with AlbumClock() as clock, shrinking(2):
        await document(out, batch="files-2")
        await document(out, batch="files-2", mime="application/pdf", name="notes.pdf")
        await document(out, batch="files-2")
        await document(out, batch="files-2")
        check(len(out.texts) == 1 and out.texts[0].startswith(ONLY_PHOTOS),
              "a file that isn't an image: refused at once, as before", out.texts)
        await clock.time_up()
    check(out.texts[1:] == [got(3) + "\n2 large photos were resized to save space.", TEMPLATE],
          "then one 'Got 3 photos' saying 2 were made smaller, and the template", out.texts)
    await document(out)
    check(out.texts[-1] == FILE_ADDED, "a file on its own next: answered at once, as before (no resize said twice)",
          out.texts)

    out = fresh()
    with shrinking(1):
        await document(out)
    check(out.texts == [FILE_ADDED + " (large photo resized to save space.)", TEMPLATE],
          "a file on its own made smaller: its own reply says so, as before", out.texts)


async def check_review_album() -> None:
    print("13. an album sent while the draft is in review: one 'Photos added', ONE redraft")
    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        await photo(out, album="rv-1", caption=CAPTION)
        for _ in range(9):
            await photo(out, album="rv-1")
        await settle()
        check(out.texts == [] and DRAFTED == [] and len(session().photo_paths) == 12,
              "nothing while the 10 photos come in: no reply, no AI call; all on the draft", (out.texts, DRAFTED))
        check(len(live_album_tasks()) == 1, "one timer waiting", len(live_album_tasks()))
        await clock.time_up()
    check(out.texts == [added(12), "(draft)"], "then one 'Photos added (12 in all)' and one updated draft", out.texts)
    check(SEEN == [(12, True)] and DRAFTED == [f"{WORDS}\n{CAPTION}"],
          "ONE redraft (was 10), with all 12 photos and the album's caption: what the last per-photo redraft had",
          (SEEN, DRAFTED))
    check(session().album_ack is None and not live_album_tasks(), "no timer left behind")

    out = fresh()
    in_review(2)
    await photo(out)
    check(out.texts == [one_added(3), "(draft)"] and SEEN == [(3, True)],
          "a photo on its own in review: 'Photo added (3 in all)' and its redraft at once, as before", (out.texts, SEEN))

    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-2")
        await photo(out)
        clock.end_all()
        await settle()
    check(out.texts == [one_added(6), "(draft)"] and SEEN == [(6, True)] and not live_album_tasks(),
          "a photo on its own straight after an album: one reply with the total, ONE redraft", (out.texts, SEEN))

    out = fresh()
    in_review(2)
    with AlbumClock() as clock, shrinking(1):
        for _ in range(3):
            await document(out, batch="rv-files")
        await clock.time_up()
    check(out.texts == [added(5) + "\n1 large photo was resized to save space.", "(draft)"] and SEEN == [(5, True)],
          "image files sent together in review: one 'Photos added', ONE redraft (was one per file)", (out.texts, SEEN))


async def check_review_messages() -> None:
    print("14. a message before the review album's wait is over")
    for label, send, replies, seen in (
        ("words", lambda out: text(out, "Bumper cracked too"), ["(draft)"], [(5, True)]),
        ("a side tap", lambda out: tap(out, "side_left"), ["(draft)"], [(5, True)]),
        ("an insurer tap", lambda out: tap(out, "ins_aig"), ["(draft)"], [(5, True)]),
        ("'confirm'", lambda out: text(out, "confirm"), ["(draft)", "(saved)"], [(5, True)]),
        ("the Confirm tap", lambda out: tap(out, "confirm"), ["(draft)", "(saved)"], [(5, True)]),
        # Its own redraft has the album's photos too: one AI call, not two
        # (PR #102 review, finding 3).
        ("a file on its own", lambda out: document(out), [FILE_ADDED, "(draft)"], [(6, True)]),
    ):
        out = fresh()
        in_review(2)
        with AlbumClock() as clock:
            for _ in range(3):
                await photo(out, album="rv-3")
            await send(out)
            check(session().album_ack is None, f"{label}: the album's timer is gone")
            clock.end_all()
            await settle()
        check(out.texts == [added(5), *replies] and SEEN == seen,
              f"{label}: 'Photos added' first, then {len(seen)} redraft(s) in all, nothing after the wait",
              (out.texts, SEEN))
        if label == "words":
            check(DRAFTED[-1].endswith("Bumper cracked too"), "...the words' redraft has them and every photo", DRAFTED)
        if "onfirm" in label:
            check(FINALIZED == [(5, 1)], f"{label}: saved after the album's redraft, with its 5 photos", FINALIZED)
        check(not session().album_redraft_owed, f"{label}: no redraft owed after it")

    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-3f")
        await document(out, mime="application/pdf", name="notes.pdf")
        clock.end_all()
        await settle()
    check(len(out.texts) == 3 and out.texts[0] == added(5) and out.texts[1].startswith(ONLY_PHOTOS)
          and out.texts[2] == "(draft)" and SEEN == [(5, True)] and not session().album_redraft_owed,
          "a file on its own refused: 'Photos added', the refusal, then the album's ONE redraft", (out.texts, SEEN))

    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-3i")
        await tap(out, "ins_unknown")
        owed = session().album_redraft_owed
        await tap(out, "confirm")
        clock.end_all()
        await settle()
    check(owed and out.texts == [added(5), "(draft)", "(saved)"] and SEEN == [(5, True)] and FINALIZED == [(5, 1)],
          "an unknown insurer button: nothing drafted, so the Confirm after it makes the album's redraft first",
          (owed, out.texts, SEEN, FINALIZED))

    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-4")
        await tg.cancel_command(message_update(out, text="/cancel"), SimpleNamespace(args=[]))
        clock.end_all()
        await settle()
    check(out.texts == [tg.CANCELLED] and DRAFTED == [] and not live_album_tasks(),
          "/cancel: only 'Cancelled', no redraft", (out.texts, DRAFTED))


async def check_review_races() -> None:
    print("15. races in review through the real handlers and the real chat lock")
    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        await asyncio.gather(*(photo(out, album="rv-r0") for _ in range(10)))
        await settle()
        check(out.texts == [] and DRAFTED == [] and len(live_album_tasks()) == 1,
              "10 photos handled at once: one timer, no AI call yet", (out.texts, len(live_album_tasks())))
        await clock.time_up()
    check(out.texts == [added(12), "(draft)"] and SEEN == [(12, True)], "... then ONE redraft with all 12",
          (out.texts, SEEN))

    # (a) The first photo's wait ends while the second photo holds the lock.
    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        await photo(out, album="rv-r1")
        first = session().album_ack
        GATES["download"] = gate = Gate()
        second = asyncio.create_task(photo(out, album="rv-r1"))
        await gate.reached.wait()
        await clock.end(first)
        await until(lambda: queued_on_lock() == 1, "the first timer queued on the lock")
        queued = not first.done() and DRAFTED == []
        gate.opened.set()
        await second
        await settle()
        check(queued and first.done() and session().album_ack is not first,
              "(a) the first timer waits for the lock; the second photo stops it and starts its own")
        await clock.time_up()
    check(out.texts == [added(4), "(draft)"] and SEEN == [(4, True)], "(a) then ONE redraft with both photos",
          (out.texts, SEEN))

    # (b) The timer is queued on the lock behind words for the draft.
    out = fresh()
    in_review(2)
    with AlbumClock() as clock, mock.patch.object(tg, "_who", gated_who):
        await photo(out, album="rv-r2")
        await photo(out, album="rv-r2")
        timer = session().album_ack
        GATES["who"] = gate = Gate()
        message = asyncio.create_task(text(out, "Bumper cracked too"))
        await gate.reached.wait()
        await clock.end(timer)
        await until(lambda: queued_on_lock() == 1, "the timer queued on the lock")
        gate.opened.set()
        await message
        await settle()
    check(out.texts == [added(4), "(draft)"] and SEEN == [(4, True)] and timer.done() and not live_album_tasks(),
          "(b) 'Photos added', then the words' redraft only: the timer behind them does nothing", (out.texts, SEEN))

    # (c) A Confirm waits behind the timer's redraft.
    out = fresh()
    in_review(2)
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-r3")
        timer = session().album_ack
        GATES["draft"] = gate = Gate()
        await clock.end(timer)
        await gate.reached.wait()  # the timer holds the lock, redrafting
        redrafting = chat_lock().locked() and not timer.done()
        confirm = asyncio.create_task(tap(out, "confirm"))
        await until(lambda: queued_on_lock() == 1, "the Confirm queued on the lock")
        waiting = not confirm.done() and FINALIZED == []
        gate.opened.set()
        await confirm
        await settle()
    check(redrafting and waiting, "(c) the timer holds the lock while it redrafts; the Confirm waits for it")
    check(out.texts == [added(5), "(draft)", "(saved)"] and SEEN == [(5, True)] and FINALIZED == [(5, 1)],
          "(c) one redraft, then the report saved with it", (out.texts, SEEN, FINALIZED))


async def check_review_timer_safety() -> None:
    print("16. the timer's redraft: who sent it is read again; errors are logged, not raised")
    out = fresh()
    in_review(2)

    async def nobody(_update):
        return None

    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-s1")
        with mock.patch.object(tg, "_lookup_who", nobody):
            await clock.time_up()
    check(out.texts == [] and DRAFTED == [], "this Telegram disconnected meanwhile: no reply, no AI call",
          (out.texts, DRAFTED))

    out = fresh()
    in_review(2)
    DRAFT_FAULTS.append(NetworkError(f"httpx.ConnectError: /bot{TOKEN}/sendMessage"))
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-s2")
        await clock.time_up()
    warned = LOG.take()
    check(out.texts == [added(5)] and SEEN == [(5, True)] and not live_album_tasks(),
          "an error in the redraft: the timer ends, nothing raised", (out.texts, SEEN))
    check(warned == ["An album's redraft failed (NetworkError)"] and TOKEN not in " ".join(warned),
          "...one WARNING with the error's type only (never the token)", warned)
    owed = session().album_redraft_owed
    await text(out, "confirm")
    check(owed and out.texts[1:] == ["(draft)", "(saved)"] and SEEN == [(5, True), (5, True)]
          and FINALIZED == [(5, 2)], "...its redraft stays owed: 'confirm' makes it first, then saves",
          (owed, out.texts, SEEN, FINALIZED))

    # PR #102 review, finding 2: the sender's lookup fails in the timer.
    async def busy_db(_update):
        raise OperationalError("SELECT 1", {}, Exception("database is locked"))

    async def album_lookup_fails(album: str) -> Outbox:
        out = fresh()
        in_review(2)
        with AlbumClock() as clock:
            for _ in range(3):
                await photo(out, album=album)
            with mock.patch.object(tg, "_lookup_who", busy_db):
                await clock.time_up()
        return out

    out = await album_lookup_fails("rv-s3")
    warned = LOG.take()
    check(out.texts == [f"{added(5)}\n{tg.ALBUM_NOT_DRAFTED_YET}"] and DRAFTED == []
          and session().album_redraft_owed and not live_album_tasks(),
          "the sender's lookup fails (a busy database): told the draft isn't updated yet, no AI call, the "
          "redraft owed", (out.texts, DRAFTED))
    check(warned == ["An album's redraft didn't run (OperationalError)"], "...one WARNING with the error's type only",
          warned)
    await text(out, "confirm")
    check(out.texts[1:] == ["(draft)", "(saved)"] and SEEN == [(5, True)] and FINALIZED == [(5, 1)],
          "...then 'confirm' makes the album's redraft first, then saves", (out.texts, SEEN, FINALIZED))

    out = await album_lookup_fails("rv-s4")
    await text(out, "Bumper cracked too")
    await text(out, "confirm")
    check(out.texts[1:] == ["(draft)", "(saved)"] and SEEN == [(5, True)] and FINALIZED == [(5, 1)],
          "...or the next words: their redraft has the album's photos; the Confirm after them saves at once",
          (out.texts, SEEN, FINALIZED))

    # PR #102 re-check: what changes nothing (a PDF tap with PDF-in-chat
    # off, a button nobody knows, a file refused) makes no AI call for it.
    async def nothing_changing(out: Outbox) -> None:
        for data in ("pdf:x", "zz_unknown"):
            await tap(out, data)
        await document(out, mime="application/pdf", name="notes.pdf")

    out = await album_lookup_fails("rv-s5")
    await nothing_changing(out)
    check(len(out.texts) == 2 and out.texts[1].startswith(ONLY_PHOTOS) and SEEN == []
          and session().album_redraft_owed,
          "...taps that change nothing and a refused file: no AI call; still owed", (out.texts, SEEN))

    out = fresh()
    in_review(2)
    NOT_DRAFTED[0] = 1
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="rv-s6")
        await clock.time_up()
    await nothing_changing(out)
    check(len(out.texts) == 3 and out.texts[:2] == [added(5), "(not drafted)"] and out.texts[2].startswith(ONLY_PHOTOS)
          and SEEN == [(5, True)] and session().album_redraft_owed,
          "the timer's redraft not made (the AI failing): taps that change nothing and a refused file make no "
          "AI call; still owed", (out.texts, SEEN))
    await tap(out, "confirm")
    check(out.texts[3:] == ["(draft)", "(saved)"] and SEEN == [(5, True), (5, True)] and FINALIZED == [(5, 2)],
          "...the Confirm makes it, then saves", (out.texts, SEEN, FINALIZED))


async def check_review_cap() -> None:
    print("17. the 40-photo cap in review")
    out = fresh()
    in_review(CAP - 2)
    with AlbumClock():
        for _ in range(4):
            await photo(out, album="rv-cap")
        await settle()
    check(len(out.texts) == 4 and out.texts[:2] == [added(CAP), "(draft)"]
          and all(t.startswith(LIMIT) for t in out.texts[2:]) and SEEN == [(CAP, True)],
          "the album's 'Photos added (40 in all)' and its ONE redraft first, then the 2 refusals", (out.texts, SEEN))
    check(session().album_ack is None and not live_album_tasks(), "no timer left behind")

    out = fresh()
    in_review(CAP - 2)
    NOT_DRAFTED[0] = 1
    with AlbumClock():
        for _ in range(2):
            await photo(out, album="rv-cap2")
        await document(out)
        await settle()
    check(len(out.texts) == 3 and out.texts[:2] == [added(CAP), "(not drafted)"] and out.texts[2].startswith(LIMIT)
          and SEEN == [(CAP, True)] and session().album_redraft_owed,
          "a file on its own past the cap: the album's reply and redraft (not made here), the refusal, no second "
          "try -- still owed for a Confirm", (out.texts, SEEN))

    # PR #102 re-check: 38 photos, then 6 more with the AI failing (a 503).
    for what, send in (("an album of 6", lambda out: photo(out, album="rv-cap3")),
                       ("6 image files together", lambda out: document(out, batch="rv-cap4"))):
        out = fresh()
        in_review(CAP - 2)
        NOT_DRAFTED[0] = 99
        with AlbumClock():
            for _ in range(6):
                await send(out)
            await settle()
        check(SEEN == [(CAP, True)] and out.texts[:2] == [added(CAP), "(not drafted)"] and len(out.texts) == 6
              and all(t.startswith(LIMIT) for t in out.texts[2:]),
              f"{what} past the cap, the AI failing: ONE AI call, then the 4 refusals (not one call each)",
              (out.texts, SEEN))


# --- PR #102 review: the real draft_and_reply ------------------------------------------

REAL_DRAFT = tg.draft_and_reply  # run_all puts fake_draft in its place
BUILT: list = []  # per build: ("built" or "failed", its photos)
BUILD_PLAN: list = []  # "fail" for each of the next builds that fail; the rest are made
# What a failure's text could hold (a request names the bot's token): never logged.
SECRET_WORDS = f"POST https://api.example.test/bot{TOKEN}/sendMessage refused"
FILING = "👤 Filing as "


def fake_build(description, photo_paths, session, actor=None):
    """build_draft without AI (no call, no key used)."""
    if BUILD_PLAN and BUILD_PLAN.pop(0) == "fail":
        BUILT.append(("failed", len(photo_paths)))
        raise RuntimeError(SECRET_WORDS)
    BUILT.append(("built", len(photo_paths)))
    return SimpleNamespace(draft=SimpleNamespace(damage_summary=[], vehicle_info=None), ai_draft={},
                           summary_text="(summary)")


def real_fresh() -> Outbox:
    BUILT.clear()
    BUILD_PLAN.clear()
    return fresh()


async def album_then(out: Outbox, album: str, *sends) -> None:
    """3 photos of an album on the draft under review, then each of sends
    before its wait is over."""
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album=album)
        for send in sends:
            await send(out)
        clock.end_all()
        await settle()


async def check_real_draft() -> None:
    print("18. the real draft_and_reply (no AI): a Confirm saves only a draft with the album's photos")
    with mock.patch.object(tg, "draft_and_reply", REAL_DRAFT), mock.patch.object(tg, "build_draft", fake_build):
        out = real_fresh()
        in_review(2)
        upd = message_update(out, text="Bumper cracked too")
        user = await tg._lookup_who(upd)
        made = await tg.draft_and_reply(upd, session(), WORDS, redrafting=True, user=user)
        BUILD_PLAN.append("fail")
        failed = await tg.draft_and_reply(upd, session(), WORDS, redrafting=True, user=user)

        def ai_off(*_a, **_kw):
            raise tg.AiUnavailable(tg.AI_KEY_MISSING)

        with mock.patch.object(tg, "build_draft", ai_off):
            off = await tg.draft_and_reply(upd, session(), WORDS, redrafting=True, user=user)
        limits.ai_running.claim(user.id)
        try:
            busy = await tg.draft_and_reply(upd, session(), WORDS, redrafting=True,
                                            user=dataclasses.replace(user, unvetted=True))
        finally:
            limits.ai_running.release(user.id)
        check((made, failed, off, busy) == (True, False, False, False),
              "it returns True when the draft was updated; False when the AI failed, was off, or an account's one AI "
              "turn was busy", (made, failed, off, busy))

        for how, again, confirm in (("'confirm'", "a second 'confirm'", lambda out: text(out, "confirm")),
                                    ("the Confirm tap", "a second tap", lambda out: tap(out, "confirm"))):
            out = real_fresh()
            in_review(2)
            BUILD_PLAN.append("fail")
            await album_then(out, f"real-{how}", confirm)
            check(FINALIZED == [] and out.texts[0] == added(5) and out.texts[-2:] == [tg.DRAFT_FAILED,
                  tg.ALBUM_NOT_IN_DRAFT] and BUILT == [("failed", 5)] and not live_album_tasks(),
                  f"{how}, the album's redraft failing: nothing saved; it says the draft couldn't be updated",
                  (out.texts, BUILT, FINALIZED))
            await confirm(out)
            check(FINALIZED == [(5, 0)] and out.texts[-1] == "(saved)" and BUILT == [("failed", 5)],
                  f"...{again} saves the draft as it is, with no other AI call", (out.texts, BUILT, FINALIZED))

        out = real_fresh()
        in_review(2)
        BUILD_PLAN.append("fail")
        await album_then(out, "real-again", lambda out: text(out, "confirm"),
                         lambda out: text(out, "Bumper cracked too"), lambda out: text(out, "confirm"))
        check(BUILT == [("failed", 5), ("built", 5)] and FINALIZED == [(5, 0)] and out.texts[-1] == "(saved)",
              "...or a message after it: its redraft has the album's photos, and the Confirm then saves at once",
              (out.texts, BUILT, FINALIZED))

        out = real_fresh()
        in_review(2)
        await album_then(out, "real-ok", lambda out: tap(out, "confirm"))
        check(BUILT == [("built", 5)] and FINALIZED == [(5, 0)] and out.texts[0] == added(5)
              and out.texts[-2].startswith(FILING) and out.texts[-1] == "(saved)",
              "the album's redraft working: the Confirm redrafts with all 5 photos, then saves",
              (out.texts, BUILT, FINALIZED))

        out = real_fresh()
        in_review(2)
        real_lookup = tg._lookup

        def unvetted(*a, **kw):
            found = real_lookup(*a, **kw)
            return dataclasses.replace(found, unvetted=True) if found else found

        async def confirm_while_busy(out: Outbox) -> None:
            uid = session().carlink_user_id
            limits.ai_running.claim(uid)  # the website is drafting for them
            try:
                await text(out, "confirm")
            finally:
                limits.ai_running.release(uid)

        with mock.patch.object(tg, "_lookup", unvetted):
            await album_then(out, "real-busy", confirm_while_busy)
            check(FINALIZED == [] and out.texts[-2:] == [tg.STILL_DRAFTING, tg.ALBUM_NOT_IN_DRAFT] and BUILT == [],
                  "an unvetted account whose one AI turn is busy: nothing saved, and it says so",
                  (out.texts, BUILT, FINALIZED))
            await text(out, "confirm")
        check(FINALIZED == [(5, 0)], "...a second 'confirm' saves the draft as it is", FINALIZED)

        # PR #102 re-check: at the cap, one try however many photos past it.
        out = real_fresh()
        in_review(CAP - 2)
        BUILD_PLAN.extend(["fail"] * 10)
        with AlbumClock():
            for _ in range(6):
                await photo(out, album="real-cap")
            await settle()
        check(BUILT == [("failed", CAP)] and out.texts.count(tg.DRAFT_FAILED) == 1
              and sum(t.startswith(LIMIT) for t in out.texts) == 4,
              "38 photos and an album of 6, the AI failing: ONE AI call and one 'couldn't make the draft'",
              (BUILT, out.texts))

        out = real_fresh()
        in_review(CAP - 2)
        with AlbumClock(), mock.patch.object(tg, "_lookup", unvetted):
            uid = (await tg._lookup_who(message_update(out, text="x"))).id  # the draft's own isn't set yet
            limits.ai_running.claim(uid)
            try:
                for _ in range(6):
                    await photo(out, album="real-cap-busy")
                await settle()
            finally:
                limits.ai_running.release(uid)
        check(BUILT == [] and out.texts.count(tg.STILL_DRAFTING) == 1,
              "...an unvetted account whose one AI turn is busy: 'still being drafted' once", out.texts)

        # Finding 4: a failure logged with its type and where, never its text.
        out = real_fresh()
        in_review(2)
        BUILD_PLAN.append("fail")
        LOG.take()
        await text(out, "Bumper cracked too")
        records = [r for r in LOG.records if r.levelno >= logging.ERROR]
        logged = LOG.take()
        check(len(logged) == 1 and logged[0].startswith("AI drafting failed (RuntimeError)\n")
              and "fake_build" in logged[0] and records[0].exc_info is None,
              "a drafting failure: one ERROR with the error's type and its traceback frames", logged)
        check(SECRET_WORDS not in " ".join(logged) and TOKEN not in " ".join(logged),
              "...never the error's text (it could name the bot's token)", logged)


def make_person() -> None:
    db = SessionLocal()
    try:
        user = User(email="album.tester@example.com", username="albumtester", name="Album Tester", role="user",
                    password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(CHAT), user_id=user.id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


async def run_all() -> None:
    with mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(tg, "draft_and_reply", fake_draft), \
            mock.patch.object(tg, "finalize_report", fake_finalize):
        await check_one_album()
        await check_single_photos()
        await check_two_albums()
        await check_message_first()
        await check_cancel()
        await check_single_after_album()
        await check_cap()
        await check_real_wait()
        await check_races()
        await check_flush_fails()
        await check_timer_retry()
        await check_file_batch()
        await check_review_album()
        await check_review_messages()
        await check_review_races()
        await check_review_timer_safety()
        await check_review_cap()
        await check_real_draft()


def main() -> int:
    init_db()
    make_person()
    tg.logger.addHandler(LOG)
    tg.logger.setLevel(logging.DEBUG)
    check(tg.QUIET_RETRY_SECONDS == 3, "_send_quietly waits 3 s before its one more try (cut to 0 here)")
    asyncio.run(run_all())
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM ALBUM CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
