"""A public report from the Telegram bot to the website's Inbox, end to end
(QA Phase 1, agent Q4: plans/2026-12-20-qa, group G7; offline, no AI call,
no Telegram).

    python scripts/test_public_inbox_journey.py

Each piece has its own tests (test_telegram_public: the form; test_public_
inbox: the routes, with seeded rows; test_public_e2e: one stranger's
journey). This one runs the pieces together, with production's Telegram
switches of 23 Dec 2026 (TELEGRAM_PDF_IN_CHAT=on, TELEGRAM_PLATE_CHECK=on,
TELEGRAM_KEEP_UNNAMED_PARTS=on, GEMINI_SEED=photos, INTAKE_ZONE_SUGGEST_
SCOPE=impact):

  1. a stranger (no Carlink account) sends a report through the bot's form:
     its reference in the chat; in GET /inbox at once, listed exactly once,
     the phone masked; a plain user can't see the Inbox;
  2. two staff take it at the same moment (two threads released together):
     exactly one wins; the other gets 409 inbox_taken with the plain words
     "Taken by <the winner's name> just now." (no phone, plate or
     statement in them) and the report shows as taken, with nothing it may
     do;
  3. the stranger sends the same report again; staff discard the second as
     a duplicate of the first: gone from the Inbox, its rows, photos and
     the sender's details deleted, the history saying "Duplicate of TG-..."
     with no name or phone; /withdraw no longer offers it;
  4. /withdraw: an untaken report from another stranger is deleted at once
     (gone from the Inbox, rows and photos); on the taken one it only
     records the request, which the Inbox shows;
  5. a restart while a stranger's form is open (forms are in memory only):
     the old Submit gets "That button has expired. Send /start to begin.",
     nothing reaches the Inbox, and the form's photos leave the temp folder
     at the next clean-up after a day;
  6. no AI call anywhere (nobody pressed "Process") and no AI run logged.

Offline: fake Telegram updates (the handlers called as the dispatcher calls
them), the website through TestClient with session cookies, the fake Gemini
client recording any call; a temporary database and storage folder.
Made-up people, numbers and TST plates only; photos are coloured squares.
"""
import asyncio
import io
import itertools
import json
import logging
import os
import re
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="public-inbox-journey-")
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_", "TELEGRAM_")) or _name in ("CARLINK_STACK", "GOOGLE_API_KEY"):
        os.environ.pop(_name, None)
os.environ.update({
    "STORAGE_DIR": _tmp,
    "SECRETS_DIR": str(Path(_tmp, "secrets")),
    "DATABASE_URL": f"sqlite:///{Path(_tmp, 'test.db').as_posix()}",
    "GEMINI_API_KEY": "fake-company-key",
    "TELEGRAM_BOT_TOKEN": fake_telegram_token("123456", "fake-token-for-inbox-journey-tests"),
    "PUBLIC_BASE_URL": "https://carlink.test/",
    "MIN_FREE_DISK_GB": "0",
    "RUN_BACKGROUND_CLEANUP": "false",
    # Production's Telegram switches (23 Dec 2026).
    "TELEGRAM_PDF_IN_CHAT": "on",
    "TELEGRAM_PLATE_CHECK": "on",
    "TELEGRAM_KEEP_UNNAMED_PARTS": "on",
    "TELEGRAM_FULL_DETECTION": "false",
    "GEMINI_SEED": "photos",
    "INTAKE_ZONE_SUGGEST_SCOPE": "impact",
})

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app.ai.structured as structured  # noqa: E402
import app.api.main as api_main  # noqa: E402
import app.channels.telegram as tg  # noqa: E402
import app.channels.telegram_public as tp  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.channels import tg_common  # noqa: E402
from app.conversation import state  # noqa: E402
from app.conversation.state import PublicStep  # noqa: E402
from app.intake import cleanup, public  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AiRun, AuditEntry, IntakePhoto, IntakeSession, PublicSubmission, Report, User  # noqa: E402
from app.storage.files import tmp_dir  # noqa: E402

FAILS: list = []
REF = re.compile(r"\bTG-\d{6}-[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{4}\b")
AI_CALLS: list = []
# Every name, number and statement a stranger gives here: none may show up
# where it shouldn't (the Inbox list's phone, a refusal, the history).
PERSONAL: set[str] = set()
_ids = itertools.count(1)


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


class NoAI:
    """Gemini's client: any call is recorded, and fails."""

    class interactions:  # noqa: N801  (the SDK's attribute name)
        @staticmethod
        def create(**kw):
            AI_CALLS.append(kw.get("model"))
            raise AssertionError("an AI call in the public journey")


structured.get_client = lambda key=None: NoAI


# --- the website ------------------------------------------------------------------

class Staff:
    def __init__(self, name: str, username: str, role: str = "user", **ticks):
        db = SessionLocal()
        try:
            user = User(email=f"{username}@example.com", username=username, name=name, role=role, password_hash="!",
                        must_change_password=False, **ticks)
            db.add(user)
            db.commit()
            self.id, self.name = user.id, name
            self.token = create_session(db, db.get(User, user.id))
            db.commit()
        finally:
            db.close()
        self.c = self.tab()

    def tab(self) -> TestClient:
        """A browser tab on this sign-in (one per thread)."""
        c = TestClient(api_main.app, base_url="https://carlink.test")
        c.cookies.set(SESSION_COOKIE, self.token)
        return c


def race(a, b) -> tuple:
    """a() and b() in two threads released together."""
    gate = threading.Barrier(2)
    out = [None, None]

    def run(i, fn):
        gate.wait(timeout=10)
        out[i] = fn()

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate((a, b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return out[0], out[1]


def inbox(who: Staff, view: str = "new") -> dict:
    r = who.c.get("/inbox", params={"view": view})
    assert r.status_code == 200, r.text
    return r.json()


def held(rid: str) -> list[str]:
    """Where a public report is still kept: its 4 tables and its folder."""
    db = SessionLocal()
    try:
        left = [name for name, model in (("reports", Report), ("intake_sessions", IntakeSession),
                                          ("intake_photos", IntakePhoto), ("public_submissions", PublicSubmission))
                if db.query(model).filter(model.report_id == rid if model is not Report else model.id == rid).count()]
    finally:
        db.close()
    folder = Path(_tmp, "intake", rid)
    return left + (["folder"] if folder.exists() else [])


def history(rid: str) -> list[AuditEntry]:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.report_id == rid).all()
    finally:
        db.close()


def rid_of(ref: str) -> str | None:
    db = SessionLocal()
    try:
        row = db.query(PublicSubmission).filter(PublicSubmission.reference == ref).first()
        return row.report_id if row else None
    finally:
        db.close()


# --- fake Telegram -------------------------------------------------------------------

def jpeg(seed: int) -> bytes:
    img = Image.new("RGB", (64, 48), (seed * 37 % 256, seed * 91 % 256, seed * 53 % 256))
    img.putpixel((seed % 64, seed % 48), (255 - seed % 256, 0, 0))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class Outbox:
    def __init__(self):
        self.texts: list[str] = []
        self.markups: list = []
        self.toasts: list = []

    def data_for(self, label: str) -> str:
        for markup in reversed(self.markups):
            for row in getattr(markup, "inline_keyboard", None) or ():
                for b in row:
                    if b.text == label or b.text.startswith(label):
                        return b.callback_data
        raise AssertionError(f"no [{label}] button was sent; last: {self.texts[-2:]}")

    def labels(self) -> list[str]:
        markup = self.markups[-1] if self.markups else None
        return [b.text for row in (getattr(markup, "inline_keyboard", None) or ()) for b in row]


class FakeFile:
    def __init__(self, data: bytes):
        self.data = data

    async def download_to_drive(self, path):
        Path(path).write_bytes(self.data)


class FakeSize:
    def __init__(self, data: bytes):
        self.data = data
        self.file_unique_id = f"u{next(_ids)}"
        self.file_size = len(data)
        self.width, self.height = 1280, 960

    async def get_file(self):
        return FakeFile(self.data)


class FakeMessage:
    def __init__(self, outbox: Outbox, chat_id: int, text=None, photo=None, contact=None):
        self.outbox = outbox
        self.chat_id = chat_id
        self.text = text
        self.caption = None
        self.photo = photo or []
        self.document = None
        self.contact = contact
        self.location = None
        self.forward_origin = None
        self.via_bot = None
        self.business_connection_id = None
        self.media_group_id = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.texts.append(text)
        self.outbox.markups.append(kw.get("reply_markup"))


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message

    async def answer(self, text=None, **_kw):
        await asyncio.sleep(0)
        if text:
            self.message.outbox.toasts.append(text)

    async def edit_message_reply_markup(self, reply_markup=None, **_kw):
        pass


class Stranger:
    """Someone with no Carlink account, in a private chat with the bot."""

    def __init__(self, name: str, phone: str, statement: str, uid: int):
        self.uid, self.out = uid, Outbox()
        self.name, self.phone, self.statement = name, phone, statement
        PERSONAL.update({name, phone, phone.lstrip("+"), phone[-8:], statement})

    def _update(self, **kw):
        msg = FakeMessage(self.out, self.uid, **kw)
        return SimpleNamespace(update_id=next(_ids), effective_user=self._who(),
                               effective_chat=SimpleNamespace(id=self.uid, type="private"),
                               effective_message=msg, message=msg, callback_query=None)

    def _who(self):
        return SimpleNamespace(id=self.uid, username=f"tg{self.uid}", full_name="Test Phone", first_name="Test")

    @property
    def form(self):
        session = state.find_session(str(self.uid))
        return session.public if session else None

    async def text(self, words: str) -> None:
        await tg.handle_text(self._update(text=words), None)

    async def command(self, handler, words: str) -> None:
        await handler(self._update(text=words), SimpleNamespace(args=[]))

    async def photo(self) -> None:
        await tg.handle_photo(self._update(photo=[FakeSize(jpeg(next(_ids)))]), None)

    async def contact(self) -> None:
        card = SimpleNamespace(phone_number=self.phone, user_id=self.uid, first_name="X", last_name=None, vcard=None)
        await tg.handle_contact(self._update(contact=card), None)

    async def tap(self, label: str | None = None, data: str | None = None) -> None:
        query = FakeQuery(data or self.out.data_for(label), FakeMessage(self.out, self.uid))
        await tg.handle_callback(SimpleNamespace(
            update_id=next(_ids), effective_user=self._who(),
            effective_chat=SimpleNamespace(id=self.uid, type="private"),
            effective_message=query.message, message=None, callback_query=query), None)

    async def fill(self, photos: int = 2, plate: str = "TST 1234") -> None:
        """Consent and the form's steps, to its review."""
        tg._buckets.reset()
        tp.reset_limits()
        tp.replies.rate, tp.replies.burst = 10**6, 10**6
        await self.command(tg.start, "/start")
        await self.tap("I agree, start")
        assert self.form is not None and self.form.step == PublicStep.NAME, self.out.texts[-1:]
        await self.text(self.name)
        await self.tap("Driver")
        await self.contact()
        await self.text(plate)
        await self.text("Yesterday 6pm, Leakville Road")
        await self.text(self.statement)
        for _ in range(photos):
            await self.photo()
        await asyncio.sleep(0.2)  # the album's reply (ALBUM_SECONDS cut short)
        await self.tap("Done")
        assert self.form is not None and self.form.step == PublicStep.REVIEW, self.out.texts[-3:]

    async def submit(self) -> str | None:
        await self.tap("Submit")
        found = REF.search(self.out.texts[-1])
        return found.group(0) if found else None

    async def withdraw(self, ref: str | None, yes: str) -> None:
        tp.reset_limits()
        tp.replies.rate, tp.replies.burst = 10**6, 10**6
        await self.command(tg.withdraw_command, "/withdraw")
        if ref and any(label.startswith(ref) for label in self.out.labels()):
            await self.tap(ref)
        if yes in self.out.labels():
            await self.tap(yes)


def leaks(blob: str) -> list[str]:
    return sorted(p for p in PERSONAL if p and p in blob)


# --- the journey -----------------------------------------------------------------------

class W:
    pass


async def report_reaches_inbox() -> None:
    print("1. a stranger's report from the bot reaches the Inbox, once")
    W.rin = Stranger("Rin Leakville", "+6590000101", "A van reversed into my parked car at Leakville Road, rear "
                     "bumper cracked.", 880001)
    await W.rin.fill(photos=2)
    W.ref1 = await W.rin.submit()
    check(W.ref1 is not None and "/reports/" not in W.rin.out.texts[-1],
          "Submit: the reply holds a TG- reference, no case link", W.rin.out.texts[-1][:120])
    W.rid1 = rid_of(W.ref1) if W.ref1 else None
    body = inbox(W.sam)
    mine = [i for i in body["items"] if i["reference"] == W.ref1]
    check(len(mine) == 1 and mine[0]["id"] == W.rid1 and mine[0]["photo_count"] == 2 and body["counts"]["new"] == 1,
          "GET /inbox (see-all staff): listed exactly once, its 2 photos, 1 new", body["counts"])
    check(mine and W.rin.phone not in json.dumps(body) and mine[0]["sender"]["phone_masked"] != W.rin.phone,
          "...the phone masked in the list", mine and mine[0]["sender"])
    check(W.uma.c.get("/inbox").status_code == 403 and W.uma.c.get(f"/inbox/{W.rid1}").status_code in (403, 404),
          "a plain user: 403 on the Inbox, no way into the report")
    check(not state.find_session(str(W.rin.uid)) or state.find_session(str(W.rin.uid)).public is None,
          "the stranger's form is closed after Submit (nothing kept in the chat)")


def two_take_at_once() -> None:
    print("2. two staff take it at the same moment")
    ra, rb = race(lambda: W.sam.tab().post(f"/inbox/{W.rid1}/take"), lambda: W.vera.tab().post(f"/inbox/{W.rid1}/take"))
    codes = sorted([ra.status_code, rb.status_code])
    check(codes == [200, 409], "exactly one take wins (200), the other is refused (409)", codes)
    winner, loser = (W.sam, rb) if ra.status_code == 200 else (W.vera, ra)
    W.taker = winner
    body = loser.json() if loser.status_code == 409 else {}
    words = body.get("detail") or ""
    check(body.get("code") == "inbox_taken" and words == public.TAKEN.format(name=winner.name),
          f"...the other: inbox_taken, 'Taken by {winner.name} just now.'", body)
    check(not leaks(words) and W.ref1 not in words, "...the words hold no phone, plate, statement or sender name",
          leaks(words))
    db = SessionLocal()
    try:
        owner = db.get(Report, W.rid1).owner_id
        taken_entries = [e for e in db.query(AuditEntry).filter(AuditEntry.report_id == W.rid1)
                         if e.action == "taken"]
    finally:
        db.close()
    check(owner == winner.id and len(taken_entries) == 1, "the winner owns it; one 'taken' history entry")
    other = W.vera if winner is W.sam else W.sam
    item = other.c.get(f"/inbox/{W.rid1}").json()
    check(item.get("state") == "taken" and item.get("permissions") == {"take": False, "assign": False,
                                                                       "release": False, "discard": False},
          "...to the other: shown as taken, with nothing they may do", item.get("permissions"))
    check(not [i for i in inbox(W.sam)["items"] if i["id"] == W.rid1]
          and [i for i in inbox(W.sam, "taken")["items"] if i["id"] == W.rid1],
          "it leaves the 'new' list for the 'taken' list")


async def duplicate_discarded() -> None:
    print("3. the same report sent again: discarded as a duplicate")
    await W.rin.fill(photos=1)
    W.ref2 = await W.rin.submit()
    W.rid2 = rid_of(W.ref2) if W.ref2 else None
    check(W.ref2 and W.ref2 != W.ref1 and [i for i in inbox(W.sam)["items"] if i["id"] == W.rid2],
          "the second report: its own reference, in the Inbox")
    item = W.sam.c.get(f"/inbox/{W.rid2}").json()
    check(W.ref1 in json.dumps(item.get("same_sender")), "...the Inbox shows the sender's earlier report beside it",
          item.get("same_sender"))
    r = W.sam.c.post(f"/inbox/{W.rid2}/discard", json={"reason": "duplicate", "duplicate_of": W.ref1})
    check(r.status_code == 200, "discard as a duplicate of the first: 200", r.text[:200])
    check(not held(W.rid2) and not [i for i in inbox(W.sam)["items"] if i["id"] == W.rid2],
          "...gone: the report, its draft, photos, the sender's details and its folder; not in the Inbox", held(W.rid2))
    gone = W.sam.c.get(f"/inbox/{W.rid2}")
    check(gone.status_code == 404 and W.sam.c.post(f"/inbox/{W.rid2}/take").status_code == 404,
          "...opening or taking it now: 404 (the website's 'Case not found')", gone.text[:160])
    entries = [e for e in history(W.rid2) if e.action == "discarded"]
    check(len(entries) == 1 and f"Duplicate of {W.ref1}" in (entries[0].detail or "")
          and not leaks(entries[0].detail or ""),
          "...history: 'discarded', 'Duplicate of TG-...', no name or phone", entries and entries[0].detail)
    W.rin.out.texts.clear()
    await W.rin.withdraw(None, yes="__none__")
    check(W.ref2 not in "\n".join(W.rin.out.texts) and W.ref1 in "\n".join(W.rin.out.texts),
          "...the stranger's /withdraw no longer offers it (only the first, taken one)", W.rin.out.texts[-1:])


async def withdraw_removes() -> None:
    print("4. /withdraw")
    W.kai = Stranger("Kai Leakville", "+6590000202", "My car door was scratched by a trolley at Leakville Mall.",
                     880002)
    await W.kai.fill(photos=1, plate="TST 5678")
    ref = await W.kai.submit()
    rid = rid_of(ref) if ref else None
    check(rid and [i for i in inbox(W.sam)["items"] if i["id"] == rid], "another stranger's report is in the Inbox")
    await W.kai.withdraw(ref, yes="Yes, delete it")
    check(W.kai.out.texts[-1] == f"Done. Report {ref} and its photos have been deleted.",
          "/withdraw on an untaken report: 'Done. Report TG-... and its photos have been deleted.'", W.kai.out.texts[-1])
    check(rid and not held(rid) and not [i for i in inbox(W.sam)["items"] if i["id"] == rid]
          and W.sam.c.get(f"/inbox/{rid}").status_code == 404,
          "...gone from the Inbox and from every table and folder", rid and held(rid))
    await W.rin.withdraw(W.ref1, yes="Yes, tell them")
    check(W.rin.out.texts[-1].startswith(f"Our staff have already started on {W.ref1}, so I can't delete it here."),
          "/withdraw on the taken one: not deleted, the staff told", W.rin.out.texts[-1])
    item = W.taker.c.get(f"/inbox/{W.rid1}").json()
    check(held(W.rid1) and item.get("withdraw_requested_at"), "...it stays, with the request shown to its taker",
          item.get("withdraw_requested_at"))


async def restart_mid_form() -> None:
    print("5. a restart while a stranger's form is open")
    W.lim = Stranger("Lim Leakville", "+6590000303", "Someone hit my side mirror at a Leakville junction.", 880003)
    await W.lim.fill(photos=2, plate="TST 9012")
    photos = list(state.find_session(str(W.lim.uid)).photo_paths)
    submit = W.lim.out.data_for("Submit")
    before = inbox(W.sam)["counts"]["new"]
    # The restart: every chat's state and budget in memory gone.
    state._sessions.clear()
    tg_common._chat_locks.clear()
    tg_common._told_at.clear()
    tg._buckets.reset()
    tp.reset_limits()
    tp.replies.rate, tp.replies.burst = 10**6, 10**6
    sent = len(W.lim.out.texts)
    await W.lim.tap(data=submit)
    check(W.lim.out.toasts[-1:] == [tp.BUTTON_EXPIRED] and len(W.lim.out.texts) == sent,
          "the old [Submit]: 'That button has expired. Send /start to begin.' (its toast), nothing else",
          (W.lim.out.toasts[-1:], W.lim.out.texts[sent:]))
    check(inbox(W.sam)["counts"]["new"] == before, "...nothing reached the Inbox")
    await W.lim.text("hello?")
    check(len(W.lim.out.texts) > sent and not REF.search(W.lim.out.texts[-1]),
          "...words after it get an answer (the welcome again), no report sent", W.lim.out.texts[-1][:80])
    check(all(Path(p).exists() for p in photos), "the open form's photos are still in the temp folder ...")
    cleanup.sweep(datetime.now(timezone.utc) + timedelta(days=2))
    check(not any(Path(p).exists() for p in photos) and not list(tmp_dir().glob("tg-*")),
          "...and the clean-up sweep removes them after a day")


def no_ai() -> None:
    print("6. no AI anywhere")
    db = SessionLocal()
    try:
        runs = db.query(AiRun).count()
    finally:
        db.close()
    check(not AI_CALLS and runs == 0, "no AI call and no AI run logged: nobody pressed Process", (AI_CALLS, runs))


async def run_async() -> None:
    with mock.patch.object(tp, "ALBUM_SECONDS", 0.05), mock.patch.object(tp, "disk_space_low", lambda extra_gb=0.0: False), \
            mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6):
        await report_reaches_inbox()
        two_take_at_once()
        await duplicate_discarded()
        await withdraw_removes()
        await restart_mid_form()


def main() -> int:
    logging.getLogger("app").setLevel(logging.WARNING)
    init_db()
    W.sam = Staff("Sam Leakville", "samqa", sees_all_cases=True)
    W.vera = Staff("Vera Leakville", "veraqa", sees_all_cases=True)
    W.uma = Staff("Uma Leakville", "umaqa")
    asyncio.run(run_async())
    no_ai()
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL PUBLIC INBOX JOURNEY CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
