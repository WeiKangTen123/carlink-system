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
  7. the 40-photo cap: the photos past it refused as before, then one reply;
  8. the real wait (telegram._album_wait) with ALBUM_SECONDS cut to 0; and
     ALBUM_SECONDS is about 2 s.

No test waits on the clock: the album's wait is in the test's hands
(AlbumClock). Offline: fake Telegram updates and downloads, no AI call, a
temporary database and storage folder. Made-up people only.

    python scripts/test_telegram_album.py
"""
import asyncio
import os
import sys
import tempfile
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
os.environ["TELEGRAM_BOT_TOKEN"] = "123456789:fake-token-for-album-tests-abcdefghijk"
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402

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


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def got(n: int) -> str:
    return f"📸 Got {n} photo{'' if n == 1 else 's'}. Send more, or tell me what happened."


TEMPLATE = build_template_prompt()


# --- fake Telegram --------------------------------------------------------------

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
        await asyncio.sleep(0)
        self.outbox.sent.append(text)


class FakeFile:
    async def download_to_drive(self, path):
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


async def settle() -> None:
    """Lets every task that can run, run (no clock involved)."""
    for _ in range(20):
        await asyncio.sleep(0)


def session():
    return state.find_session(str(CHAT))


def fresh() -> Outbox:
    state.reset_session(str(CHAT))
    return Outbox()


def live_album_tasks() -> list:
    return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]


class AlbumClock:
    """The album's wait (telegram._album_wait) in the test's hands: each
    album photo still cancels the wait before it and starts its own, but no
    wait is over until time_up() -- however slow a photo's save is."""

    def __init__(self):
        self.up = asyncio.Event()
        self.patch = mock.patch.object(tg, "_album_wait", self._wait)

    async def _wait(self):
        await self.up.wait()

    def __enter__(self):
        self.patch.start()
        return self

    def __exit__(self, *exc):
        self.patch.stop()

    async def time_up(self) -> None:
        """The wait is over: the album's one live timer runs, and this
        returns once it is done."""
        task = session().album_ack
        assert task is not None and not task.done(), "no album timer waiting"
        self.up.set()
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
    drafted = []

    async def fake_draft(update, sess, description, redrafting=False, *, user):
        drafted.append(description)
        await update.message.reply_text("(draft)")

    out = fresh()
    with AlbumClock() as clock, mock.patch.object(tg, "draft_and_reply", fake_draft):
        for _ in range(3):
            await photo(out, album="alb-c")
        await text(out, "Rear ended at a junction, car TST 1234")
        check(out.texts == [got(3), TEMPLATE, "(draft)"] and drafted == ["Rear ended at a junction, car TST 1234"],
              "words: 'Got 3 photos' and the template, then the draft, in that order", out.texts)
        check(session().album_ack is None, "the album's timer is gone")
        clock.up.set()
        await settle()
    check(len(out.texts) == 3, "nothing more once the wait would have ended", out.texts)

    out = fresh()
    with AlbumClock() as clock:
        for _ in range(2):
            await photo(out, album="alb-d")
        doc = FakeDocument("image/png", "scan.png")
        await tg.handle_document(message_update(out, document=doc), None)
        clock.up.set()
        await settle()
    check(out.texts == [got(2), TEMPLATE, "📄 Got scan.png: added to this report as a photo."],
          "a file: the album's reply and the template first, then the file's, once each", out.texts)


async def check_cancel() -> None:
    print("5. /cancel before the wait is over: no reply for the album")
    out = fresh()
    with AlbumClock() as clock:
        for _ in range(3):
            await photo(out, album="alb-e")
        task = session().album_ack
        await tg.cancel_command(message_update(out, text="/cancel"), SimpleNamespace(args=[]))
        clock.up.set()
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
        clock.up.set()
        await settle()
    check(out.texts == [got(4), TEMPLATE] and not live_album_tasks(), "the album's own reply is dropped", out.texts)


async def check_cap() -> None:
    print("7. the 40-photo cap")
    out = fresh()
    sess = session()
    filler = Path(_tmp, "filler.jpg")
    filler.write_bytes(_photo.read_bytes())
    sess.photo_paths = [str(filler)] * (tg.MAX_PHOTOS_PER_DRAFT - 2)
    sess.template_sent = True
    with AlbumClock() as clock:
        for _ in range(4):
            await photo(out, album="alb-g")
        limit = [t for t in out.texts if t.startswith(f"{tg.MAX_PHOTOS_PER_DRAFT} photos is the limit")]
        check(len(limit) == 2 and len(out.texts) == 2, "the 2 photos past the cap are refused, as before", out.texts)
        await clock.time_up()
    check(out.texts[2:] == [got(tg.MAX_PHOTOS_PER_DRAFT)] and len(session().photo_paths) == tg.MAX_PHOTOS_PER_DRAFT,
          "then one 'Got 40 photos'", out.texts)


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
    with mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6):
        await check_one_album()
        await check_single_photos()
        await check_two_albums()
        await check_message_first()
        await check_cancel()
        await check_single_after_album()
        await check_cap()
        await check_real_wait()


def main() -> int:
    init_db()
    make_person()
    asyncio.run(run_all())
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM ALBUM CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
