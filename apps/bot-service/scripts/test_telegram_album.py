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

No test waits on the clock: the album's wait is in the test's hands
(AlbumClock), and so are a download, a reply and a message's lookup
(gates); _send_quietly's retry wait is cut to 0. Offline: fake Telegram
updates and downloads, no AI call, a temporary database and storage folder.
Made-up people only.

    python scripts/test_telegram_album.py
"""
import asyncio
import logging
import os
import sys
import tempfile
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-album-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
TOKEN = "123456789:fake-token-for-album-tests-abcdefghijk"
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402
from telegram.error import NetworkError, RetryAfter  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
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


# While a Gate is set here, a download, a "📸" reply and a message's lookup
# (under the chat lock) wait at it. Replies whose words start so raise, in order.
GATES: dict = {"download": None, "reply": None, "who": None}
REPLY_FAULTS: list = []  # (start of the words, the error to raise)
TRIED: list = []  # every reply tried, sent or not
DRAFTED: list = []


class Outbox:
    def __init__(self):
        self.sent: list[str] = []

    @property
    def texts(self) -> list[str]:
        return list(self.sent)


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False, document=None, media_group_id=None):
        self.outbox = outbox
        self.text = text
        self.caption = None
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


async def photo(out: Outbox, album: str | None = None) -> None:
    await tg.handle_photo(message_update(out, photo=True, media_group_id=album), None)


async def text(out: Outbox, words: str) -> None:
    await tg.handle_text(message_update(out, text=words), None)


async def document(out: Outbox) -> None:
    await tg.handle_document(message_update(out, document=FakeDocument("image/png", "scan.png")), None)


async def fake_draft(update, sess, description, redrafting=False, *, user):
    """The draft, without AI: its words recorded, the draft under review."""
    DRAFTED.append(description)
    sess.stage = state.Stage.AWAITING_CONFIRMATION
    await update.message.reply_text("(draft)")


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
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(tg, "draft_and_reply", fake_draft):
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
