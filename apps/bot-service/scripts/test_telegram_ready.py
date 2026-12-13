"""The Telegram bot's "report ready" and /myreports (owner, 4 Dec 2026, which
replaces decision D8), behind settings.telegram_pdf_in_chat
(TELEGRAM_PDF_IN_CHAT: off | on, default off).

    python scripts/test_telegram_ready.py
    python scripts/test_telegram_ready.py --print-golden   # the off transcript, to re-baseline

Off: the chat is byte for byte as the GOLDEN transcript below -- the same
texts, buttons and parse modes, no file sent, /myreports reaching the
catch-all handler and a "pdf:" tap doing nothing, as before the switch --
except P2's re-wording of the staff chat (P2_TEXTS, P2_BUTTONS, P2_HINTS),
which is the same with the switch on or off and checked on its own too, the
to-fill reminder (TO_FILL_TEXTS) and the "saving" note before a save
(SAVING_BEFORE).

Offline: fake Telegram updates and downloads, no AI call (a fake draft), a
fake PDF, a temporary database and storage folder. Made-up people, plates
and cars only.
"""
import asyncio
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-ready-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456:fake-token-for-ready-tests"
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402
from telegram import Chat, Message, MessageEntity, Update  # noqa: E402
from telegram import User as TgUser  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
import app.channels.telegram_public as tg_public  # noqa: E402
from app.channels import tg_pdf  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import state  # noqa: E402
from app.conversation.flow import DraftResult, summarize  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, Report, User  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft, VehicleInfo  # noqa: E402

BASE = "https://carlink.test"
ANN_TG = 4401
P = SimpleNamespace()
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (30, 120, 200)).save(_photo, "JPEG")
FAILS: list = []


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# --- people ---------------------------------------------------------------------

def make_user(name: str, username: str, **ticks) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{username}@example.com", username=username, name=name, role=ticks.pop("role", "user"),
                    password_hash="!", **ticks)
        db.add(user)
        db.commit()
        return user.id
    finally:
        db.close()


def link_tg(user_id: str, tg_id: int) -> None:
    db = SessionLocal()
    try:
        db.add(ChatLink(channel="telegram", external_id=str(tg_id), user_id=user_id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


# --- fake Telegram --------------------------------------------------------------

class Outbox:
    def __init__(self):
        self.sent: list[dict] = []  # {"text", "markup", "kw"} per message
        self.documents: list[tuple[str, bytes]] = []
        self.downloads: list[str] = []

    @property
    def texts(self) -> list[str]:
        return [m["text"] for m in self.sent]


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, caption=None, photo=False, document=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto(outbox)] if photo else []
        self.document = document
        self.forward_origin = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.sent.append({"text": text, "markup": kw.get("reply_markup"), "kw": kw})

    async def reply_document(self, document=None, filename=None, **kw):
        await asyncio.sleep(0)
        self.outbox.documents.append((filename, document.read()))


class FakeFile:
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    async def download_to_drive(self, path):
        Path(path).write_bytes(_photo.read_bytes())
        self.outbox.downloads.append(path)


class FakePhoto:
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    async def get_file(self):
        return FakeFile(self.outbox)


class FakeDocument(FakePhoto):
    def __init__(self, outbox: Outbox, mime_type: str, file_name: str):
        super().__init__(outbox)
        self.mime_type = mime_type
        self.file_name = file_name


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message
        self.answers: list = []

    async def answer(self, text=None, **_kw):
        await asyncio.sleep(0)
        self.answers.append(text)

    async def edit_message_reply_markup(self, reply_markup=None, **_kw):
        pass


def sender(user_id: int):
    return SimpleNamespace(id=user_id, username=f"tg{user_id}", full_name=f"Phone {user_id}", first_name="Phone")


def message_update(chat_id: int, outbox: Outbox, user_id=None, chat_type="private", **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=sender(user_id or chat_id),
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_message=msg, message=msg, callback_query=None,
    )


def tap_update(chat_id: int, outbox: Outbox, data: str, user_id=None, chat_type="private"):
    query = FakeQuery(data, FakeMessage(outbox))
    return SimpleNamespace(
        effective_user=sender(user_id or chat_id),
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_message=query.message, message=None, callback_query=query,
    )


async def send_photo(chat_id: int, out: Outbox, **kw):
    await tg.handle_photo(message_update(chat_id, out, photo=True, **kw), None)


async def send_text(chat_id: int, out: Outbox, text: str, **kw):
    await tg.handle_text(message_update(chat_id, out, text=text, **kw), None)


async def tap(chat_id: int, out: Outbox, data: str, **kw):
    update = tap_update(chat_id, out, data, **kw)
    await tg.handle_callback(update, None)
    return update.callback_query


async def command(handler, chat_id: int, out: Outbox, text: str, *args: str, **kw):
    await handler(message_update(chat_id, out, text=text, **kw), SimpleNamespace(args=list(args)))


# --- the fake AI and PDF ----------------------------------------------------------

def fake_build_draft(description, photo_paths, session=None, **kw):
    """A draft with a part whose side isn't known and no body type, so the
    summary carries both rows of buttons. The side and body taps go to the
    session; the redraft keeps them, as the real merge does."""
    side = getattr(session, "damaged_side", None)
    body = getattr(session, "vehicle_body_type", None)
    part = f"Front Door {side.title()}" if side else "Front Door (side undetermined)"
    draft = SecurityIncidentDraft(
        description=description,
        vehicle_info=VehicleInfo(plate_number="TST 1234", make="Honda", model="Zentra", body_type=body),
        damage_summary=[DamageSummaryItem(part=part, severity="Moderate", damage_type="Dent")],
    )
    return DraftResult(draft=draft, summary_text=summarize(draft), ai_draft=draft.model_dump())


def fake_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 fake report\n%%EOF\n")


# --- transcripts ------------------------------------------------------------------

_ID = re.compile(r"(?<=/reports/)[0-9a-f]{12}|(?<=pdf:)[0-9a-f]{12}|(?<=pub:)[0-9a-f]{8}(?=:)")


def _sub(value):
    return _ID.sub("<ID>", value) if value else value


def _buttons(markup) -> list:
    """[[text, callback data, url], ...] per row: case ids and the public
    form's nonces as <ID> (lists, as the stored JSON reads back)."""
    rows = getattr(markup, "inline_keyboard", None) or ()
    return [[[b.text, _sub(b.callback_data), _sub(b.url)] for b in row] for row in rows]


def transcript(out: Outbox) -> list:
    """What the chat showed: each message's text (case ids as <ID>), its
    inline buttons (text, callback data, url) and its parse mode."""
    return [[_ID.sub("<ID>", m["text"]), _buttons(m["markup"]), m["kw"].get("parse_mode")] for m in out.sent]


def handler_for(app, text: str):
    """The callback build_app's handlers give a new private message `text`
    from Ann (the first that matches, as PTB picks)."""
    user = TgUser(id=ANN_TG, first_name="Tester", is_bot=False)
    msg = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=ANN_TG, type="private"),
                  from_user=user, text=text,
                  entities=[MessageEntity(type="bot_command", offset=0, length=len(text.split()[0]))])
    msg.set_bot(SimpleNamespace(username="carlink_test_bot"))
    update = Update(update_id=1, message=msg)
    for handler in app.handlers[0]:
        if handler.check_update(update):
            return handler.callback
    return None


async def off_scenario() -> list:
    """Ann's whole quick-path report with the switch off, and the two things
    the switch adds (a "pdf:" tap, /myreports) sent anyway."""
    out = Outbox()
    chat = ANN_TG
    state.reset_session(str(chat))
    await command(tg.start, chat, out, "/start")
    await command(tg.help_command, chat, out, "/help")
    await send_photo(chat, out)
    await tg.handle_document(message_update(chat, out, document=FakeDocument(out, "image/png", "scan.png")), None)
    await send_text(chat, out, "Rear-ended at a junction")
    await tap(chat, out, "side_left")
    await tap(chat, out, "body_SUV")
    await send_photo(chat, out)
    await tap(chat, out, "confirm")
    case_id = next(r.id for r in cases_of(P.ann))
    await tap(chat, out, f"pdf:{case_id}")
    await command(tg.cancel_command, chat, out, "/cancel")
    await send_text(chat, out, "the plate is TST 1234")
    check(out.documents == [], "off: no file is ever sent")
    return transcript(out)


def cases_of(user_id: str) -> list[Report]:
    db = SessionLocal()
    try:
        return db.query(Report).filter(Report.owner_id == user_id).order_by(Report.created_at.desc()).all()
    finally:
        db.close()


def make_people() -> None:
    P.ann = make_user("Ann Lim", "ann", ai_company_key_allowed=True)
    P.ben = make_user("Ben Tan", "ben", ai_company_key_allowed=True, may_sign_off=True)
    P.cal = make_user("Cal Ong", "cal", ai_company_key_allowed=True)
    P.sal = make_user("Sal Teo", "sal", ai_company_key_allowed=True, sees_all_cases=True)
    P.dot = make_user("Dot Lee", "dot", ai_company_key_allowed=True)
    P.eve = make_user("Eve Sim", "eve", ai_company_key_allowed=True, must_change_password=True)
    P.ivy = make_user("Ivy Tay", "ivy", ai_company_key_allowed=True)
    for user_id, tg_id in ((P.ann, ANN_TG), (P.ben, BEN_TG), (P.cal, CAL_TG), (P.sal, SAL_TG), (P.dot, DOT_TG),
                           (P.eve, EVE_TG), (P.ivy, IVY_TG)):
        link_tg(user_id, tg_id)


BEN_TG, CAL_TG, SAL_TG, DOT_TG, EVE_TG, IVY_TG = 4402, 4403, 4404, 4405, 4406, 4407
STRANGER = 4499
KIM_TG = 4408
FAKE_PDF = b"%PDF-1.4 fake report\n%%EOF\n"
# What a case filed here still needs on Carlink (owner, 10 Dec 2026).
READY_TO_FILL_BOTH = ("⚠️ Still to fill in on Carlink:\n• Annex B – labour & spray painting\n"
                      "• Annex C – contract lump sum & working days")
CAPTION_BOTH = ("⚠️ Still to fill in on Carlink: Annex B (labour & spray painting), "
                "Annex C (contract lump sum & working days).")


def set_user(user_id: str, **values) -> None:
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == user_id).update(values)
        db.commit()
    finally:
        db.close()


def add_case(owner_id, *, status="confirmed", plate="TST 1234", make="Honda", model="Zentra", our_ref=None,
             pdf=True, created=None, extra=None) -> str:
    """A made-up case, with a fake stored PDF unless pdf=False; extra: more
    of its data (annex_b, annex_c, checked, sign_off)."""
    from app.reports.models import gen_id
    from app.storage.files import report_pdf_path

    rid = gen_id()
    path = None
    if pdf:
        path = report_pdf_path(rid)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(FAKE_PDF)
    db = SessionLocal()
    try:
        db.add(Report(id=rid, channel="manual", reporter_chat_id="dashboard", status=status, owner_id=owner_id,
                      pdf_path=path, created_at=created or utc_now(),
                      data={"report_id": our_ref, "vehicle_info": {"plate_number": plate, "make": make, "model": model},
                            **(extra or {})}))
        db.commit()
    finally:
        db.close()
    return rid


def update_case(rid: str, **values) -> None:
    db = SessionLocal()
    try:
        db.query(Report).filter(Report.id == rid).update(values)
        db.commit()
    finally:
        db.close()


def history(rid: str) -> list:
    from app.reports.models import AuditEntry

    db = SessionLocal()
    try:
        return [(e.action, e.user_id, e.user_name, e.detail)
                for e in db.query(AuditEntry).filter(AuditEntry.report_id == rid).order_by(AuditEntry.id)]
    finally:
        db.close()


def buttons_of(out: Outbox, index: int = -1) -> list:
    return [tuple(b) for row in _buttons(out.sent[index]["markup"]) for b in row]


def on():
    return mock.patch.object(settings, "telegram_pdf_in_chat", "on")


# --- off: as before --------------------------------------------------------------

# Master 221f33e's chat, taken before this branch changed anything. Keep it:
# --print-golden prints today's chat (P2's words), which is not this.
GOLDEN = Path(__file__).resolve().parent / "fixtures" / "telegram_off_today.json"

# P2 (4 Dec 2026) re-words the staff chat on purpose, switch or no switch.
# These are the only changes from 221f33e's transcript: index -> (the text
# there, P2's text, P2's parse mode). None for the guide: its old text is
# long; it is checked by its first line, its new one by test_user_fields.
P2_TEXTS = {
    0: (None, None, "Markdown"),
    1: (None, "Send photos of the damage, then tell me what happened. I'll draft the report for you to check.\n\n"
              "/new – start a new report\n/cancel – stop this report\n/whoami – your Carlink account\n"
              "/unlink – disconnect this Telegram", None),
    2: ("Got it -- 1 photo(s) received. Send more or describe what happened.",
        "📸 Got 1 photo. Send more, or tell me what happened.", None),
    4: ("📄 Evidence document received: scan.png. Added to case.",
        "📄 Got scan.png: added to this report as a photo.", None),
    5: ("Drafting your report...", "✍️ Reading 2 photos… about 1 min", None),
    7: ("Redrafting with your changes...", "✍️ Updating the draft (2 photos)… about 1 min", None),
    9: ("Redrafting with your changes...", "✍️ Updating the draft (2 photos)… about 1 min", None),
    11: ("📸 Additional photo received (3 total). Updating draft...", "📸 Photo added (3 in all).", None),
    12: ("Redrafting with your changes...", "✍️ Updating the draft (3 photos)… about 1 min", None),
    15: ("🔄 Current report session cancelled and reset. Send /new or a photo to start a fresh report.",
         "🔄 Cancelled. Send a photo to start a new report.", None),
    16: ("Please send at least one incident photo or document first, then describe what happened.",
         "Send a photo of the damage first, then tell me what happened.", None),
}
P2_BUTTONS = {
    "✅ Confirm & save to my cases": "✅ Confirm & save",
    "⬅️ Left Side": "⬅ Left", "➡️ Right Side": "➡ Right", "⬆️ Front": "⬆ Front", "⬇️ Rear": "⬇ Rear",
    "🚙 SUV": "SUV", "🚗 Sedan": "Sedan", "🚐 Van": "Van", "🚐 MPV": "MPV", "🚗 Hatch": "Hatchback",
}
# A draft with the side row, or the car-type row, now says what the row is.
P2_HINTS = (("side_", "\n👇 Damage on: tap a side below."), ("body_", "\n👇 Car type: tap one below."))
# Owner, 10 Dec 2026: a case filed here says what is still to fill in on
# Carlink (Annex B, the Annex C figures), and its link opens the first such
# tab -- switch or no switch. index -> (the text there, the text now).
TO_FILL_TEXTS = {
    14: ("✅ Report saved to your cases in Carlink.\n\nOpen it (sign in to see the PDF):\n"
         "https://carlink.test/reports/<ID>\n\nSend /new or a photo to file another report.",
         "✅ Report saved to your cases in Carlink.\n\n⚠️ Still to fill in on Carlink:\n"
         "• Annex B – labour & spray painting\n• Annex C – contract lump sum & working days\n\n"
         "Open it (sign in to see the PDF):\nhttps://carlink.test/reports/<ID>?tab=annexB\n\n"
         "Send /new or a photo to file another report."),
}

# Small batch 9 (staging, 13 Dec 2026): a Confirm that saves says so first
# (tg.SAVING), switch or no switch -- one message more, just before the
# saved answer (index 14 there); nothing else moves.
SAVING_BEFORE = 14


def p2_worded(today: list) -> list:
    """221f33e's transcript with exactly P2's changes, the to-fill reminder
    (TO_FILL_TEXTS) and the "saving" note (SAVING_BEFORE); every other byte
    (the draft summaries, the template) as it was."""
    worded = []
    for i, (text, rows, mode) in enumerate(today):
        if i == SAVING_BEFORE:
            assert text.startswith("✅ Report saved to your cases in Carlink."), (i, text)
            worded.append([tg.SAVING, [], None])
        if i in TO_FILL_TEXTS:
            old, new = TO_FILL_TEXTS[i]
            assert text == old, (i, text)
            text = new
        if i in P2_TEXTS:
            old, new, mode = P2_TEXTS[i]
            if i == 0:
                assert text.startswith("🚨 *Carlink AI Incident Reporting System* 🚨"), text[:60]
                new = tg.welcome_guide()
            elif i == 1:
                assert text == today[0][0], "221f33e's /help sent the guide"
            else:
                assert text == old, (i, text)
            text = new
        rows = [[[P2_BUTTONS.get(label, label), data, url] for label, data, url in row] for row in rows]
        datas = [data or "" for row in rows for _label, data, _url in row]
        text += "".join(hint for prefix, hint in P2_HINTS if any(d.startswith(prefix) for d in datas))
        worded.append([text, rows, mode])
    return worded


async def check_off_is_today() -> None:
    print("switch off: byte for byte as before (with P2's words)")
    check(settings.telegram_pdf_in_chat == "off", "TELEGRAM_PDF_IN_CHAT is off by default")
    import json

    want = p2_worded(json.loads(GOLDEN.read_text(encoding="utf-8")))
    got = await off_scenario()
    same = got == want
    detail = None
    if not same:
        first = next((i for i, (a, b) in enumerate(zip(got, want)) if a != b), min(len(got), len(want)))
        detail = (first, got[first] if first < len(got) else None, want[first] if first < len(want) else None)
    check(same, f"off: Ann's whole report ({len(want)} messages: texts, buttons, parse modes) is the stored "
                "transcript of master 221f33e with only P2's listed re-wording, the to-fill reminder and the "
                "'saving' note; the 'pdf:' tap does nothing", detail)

    # The full path's answer with the switch off: today's text, no buttons.
    from app.intake import telegram_bridge as bridge

    out = Outbox()
    user = tg.Linked(id=P.ann, label="Ann Lim (@ann)", staff=False, unvetted=False, filing_label="@ann (Ann Lim)")
    result = bridge.Outcome(state="ready", photos=2, vehicle={"make": "Honda", "model": "Zentra"})
    with mock.patch.object(bridge, "running", lambda _rid: False), mock.patch.object(bridge, "outcome", lambda _rid: result):
        await tg._watch_detection(str(ANN_TG), "abc123def456", FakeMessage(out), user)
    check(out.texts == ["✅ Finished reading your 2 photos.\n👤 Draft for @ann (Ann Lim)\n\n🚗 Honda Zentra\n"
                        "🔧 No damaged parts on the list yet\n\nOpen the draft to check it, decide the suggestions "
                        "and file the case:\nhttps://carlink.test/reports/abc123def456"]
          and out.sent[0]["markup"] is None, "off: the full path's 'Finished reading' answer as before, link in the text, "
                                             "no buttons", out.texts)

    bot = mock.AsyncMock()
    bot.username = "carlink_test_bot"
    await tg._post_init(SimpleNamespace(bot=bot))
    commands = [c[0] for c in bot.set_my_commands.call_args.args[0]]
    check(commands == ["start", "help", "cancel", "withdraw", "new", "link", "whoami", "unlink"],
          "off: the bot's command list as before (no /myreports)", commands)


async def check_p2_words() -> None:
    print("P2: the staff chat's shorter words")
    line = tg._progress_line
    check(line(12, False, 0.0) == "✍️ Reading 12 photos… about 1 min"
          and line(1, False, 0.0) == "✍️ Reading 1 photo… about 1 min"
          and line(40, False, 0.0) == "✍️ Reading 40 photos… about 2 min"
          and line(3, True, 0.0) == "✍️ Updating the draft (3 photos)… about 1 min",
          "the progress line: what's read and about how long (rounded up to whole minutes)",
          [line(12, False, 0.0), line(40, False, 0.0), line(3, True, 0.0)])
    check(line(2, False, 4.9) == "✍️ Reading 2 photos… about 1 min"
          and line(2, False, 90.0) == "✍️ Reading 2 photos… about 2 min (the AI is busy right now)",
          "a queue of 5 s or more: counted in the minutes and said", line(2, False, 90.0))

    out = Outbox()
    with on():
        await command(tg.help_command, ANN_TG, out, "/help")
    check(out.texts[-1].split("\n")[3:5] == ["/cancel – stop this report", "/myreports – your last 5 reports"]
          and out.sent[-1]["kw"].get("parse_mode") is None, "/help: plain text; /myreports listed only with the switch on",
          out.texts[-1])

    chat = CAL_TG
    state.reset_session(str(chat))
    out = Outbox()
    await tap(chat, out, "confirm")
    check(out.texts == ["Nothing to confirm yet. Send photos to start."], "[Confirm] with no draft: short and plain",
          out.texts)

    await send_photo(chat, out)
    session = state.get_session(str(chat))
    session.last_active -= tg.SESSION_MAX_IDLE_SECONDS + 1
    await send_text(chat, out, "Scraped at a carpark")
    check(out.texts[-1] == "⌛ Your last draft expired after 24 hours idle and was discarded. Send your photos to "
          "start again." and state.get_session(str(chat)).photo_paths == [],
          "a draft idle 24 hours: the shorter expiry message, the draft gone", out.texts[-2:])

    def failing_draft(*_a, **_kw):
        raise RuntimeError("made-up drafting failure")

    out = Outbox()
    with mock.patch.object(tg, "build_draft", failing_draft):
        await send_photo(chat, out)
        await send_text(chat, out, "Scraped at a carpark")
    session = state.get_session(str(chat))
    check(out.texts[-1] == "Sorry, I couldn't make the draft. Your photos are kept: send your message again to retry."
          and len(session.photo_paths) == 1, "a failed draft: says the photos are kept, and they are", out.texts[-1])
    await send_text(chat, out, "Scraped at a carpark")
    check(out.texts[-1].startswith("👤 Filing as") and state.get_session(str(chat)).draft is not None,
          "...and sending the message again drafts it", out.texts[-1][:40])

    keyboard = [[b.text for b in row] for row in out.sent[-1]["markup"].inline_keyboard]
    check(keyboard == [["✅ Confirm & save"], ["⬅ Left", "➡ Right", "⬆ Front", "⬇ Rear"],
                       ["SUV", "Sedan", "Van", "MPV", "Hatchback"]]
          and out.texts[-1].endswith("\n👇 Damage on: tap a side below.\n👇 Car type: tap one below."),
          "the draft's buttons: short labels, each row named in the message", (keyboard, out.texts[-1][-80:]))
    state.reset_session(str(chat))


# --- on: the ready message ----------------------------------------------------------

async def check_ready_quick_path() -> None:
    print("switch on: 'Your report is ready' (quick path)")
    out = Outbox()
    chat = ANN_TG
    state.reset_session(str(chat))
    with on():
        await send_photo(chat, out)
        await send_text(chat, out, "Rear-ended at a junction")
        await tap(chat, out, "confirm")
    case = cases_of(P.ann)[0]
    ref = f"REF-{case.id[:6].upper()}"
    # A case filed here has no Annex B lines and no Annex C figures yet: the
    # message says so (owner, 10 Dec 2026; check_still_to_fill).
    check(out.texts[-1] == f"✅ Your report is ready\n{ref} · saved to your cases.\n\n{READY_TO_FILL_BOTH}\n\n"
                           "Send a photo to start another.",
          "the ready message names the case's reference, no plate, and what is still to fill in", out.texts[-1])
    check(buttons_of(out) == [("📄 Get PDF here", "pdf:<ID>", None),
                              ("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>?tab=annexB")],
          "...with [📄 Get PDF here] (pdf:<case id>) and [🔗 Open in Carlink] (the case's Annex B tab)", buttons_of(out))
    data = out.sent[-1]["markup"].inline_keyboard[0][0].callback_data
    check(data == f"pdf:{case.id}" and len(data.encode()) <= 64, "callback_data is pdf:<case id>, within 64 bytes", data)
    check(out.documents == [] and "TST" not in out.texts[-1], "no file until a tap; no plate in the message")

    # Ben (may sign off) keeps his Our Ref: the ready message and the file use it.
    out = Outbox()
    state.reset_session(str(BEN_TG))
    with on():
        await send_photo(BEN_TG, out)
        await send_text(BEN_TG, out, "Scraped at a car park")
        state.get_session(str(BEN_TG)).draft.report_id = "CL 10001"
        await tap(BEN_TG, out, "confirm")
        ben_case = cases_of(P.ben)[0]
        await tap(BEN_TG, out, f"pdf:{ben_case.id}")
    check(out.texts[-1].startswith("✅ Your report is ready\nCL 10001 · saved") and out.documents[-1][0] == "CL 10001.pdf",
          "a staff member's Our Ref names the case and its file", (out.texts[-1], out.documents))

    # The PDF couldn't be made at Confirm: the link, as before.
    out = Outbox()
    state.reset_session(str(chat))

    def broken_render(*_a, **_kw):
        raise RuntimeError("no browser")

    with on(), mock.patch.object(tg, "render_pdf", broken_render):
        await send_photo(chat, out)
        await send_text(chat, out, "Rear-ended at a junction")
        await tap(chat, out, "confirm")
    case = cases_of(P.ann)[0]
    check(out.texts[-1] == f"✅ Report saved to your cases in Carlink.\n\n{READY_TO_FILL_BOTH}\n\n"
                           f"Open it (sign in to see the PDF):\n{BASE}/reports/{case.id}?tab=annexB\n\n"
                           "Send /new or a photo to file another report."
          and out.sent[-1]["markup"] is None,
          "no PDF made at Confirm: the link message as before, with what is still to fill in and the Annex B tab, "
          "no buttons", out.texts[-1])

    # Telegram refuses the Open button's address: the link goes in the text.
    out = Outbox()
    state.reset_session(str(chat))
    with on(), mock.patch.object(FakeMessage, "reply_text", refusing_url_buttons):
        await send_photo(chat, out)
        await send_text(chat, out, "Rear-ended at a junction")
        await tap(chat, out, "confirm")
    case = cases_of(P.ann)[0]
    check(out.texts[-1].endswith(f"\n{BASE}/reports/{case.id}?tab=annexB")
          and buttons_of(out) == [("📄 Get PDF here", "pdf:<ID>", None)],
          "Open button refused: the same message with the link (to the Annex B tab) in its text and [Get PDF here] "
          "only", out.texts[-1])


_real_reply_text = FakeMessage.reply_text


async def refusing_url_buttons(self, text, **kw):
    from telegram.error import BadRequest

    markup = kw.get("reply_markup")
    if any(b.url for row in (getattr(markup, "inline_keyboard", None) or ()) for b in row):
        raise BadRequest("Wrong http url")
    await _real_reply_text(self, text, **kw)


async def check_ready_full_path() -> None:
    print("switch on: 'Your report is ready' (full path)")
    from app.intake import telegram_bridge as bridge

    user = tg.Linked(id=P.ann, label="Ann Lim (@ann)", staff=False, unvetted=False, filing_label="@ann (Ann Lim)")
    rid = add_case(P.ann, status="intake", pdf=False)
    for result, head, tail in (
        (bridge.Outcome(state="ready", photos=2, vehicle={"make": "Honda", "model": "Zentra"}),
         "✅ Your report is ready to check (2 photos read)",
         "Check it in Carlink, decide the suggestions and file it. Then tap 📄 Get PDF here."),
        (bridge.Outcome(state="ready", photos=1, vehicle={}, read_notice="Made from the area reads."),
         "⚠️ Made from the area reads.", "Check it in Carlink, then Re-read when ready."),
    ):
        out = Outbox()
        with on(), mock.patch.object(bridge, "running", lambda _rid: False), \
                mock.patch.object(bridge, "outcome", lambda _rid, r=result: r):
            await tg._watch_detection(str(ANN_TG), rid, FakeMessage(out), user)
        text = out.texts[-1]
        check(text.startswith(f"{head}\n👤 Draft for @ann (Ann Lim)\n\n") and text.endswith(f"\n\n{tail}")
              and buttons_of(out) == [("📄 Get PDF here", "pdf:<ID>", None),
                                      ("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")],
              f"full path: '{head[:30]}...' with the two buttons", text)

    out = Outbox()
    failed = bridge.Outcome(state="failed", photos=2, error="The AI is busy.")
    with on(), mock.patch.object(bridge, "running", lambda _rid: False), mock.patch.object(bridge, "outcome", lambda _rid: failed):
        await tg._watch_detection(str(ANN_TG), rid, FakeMessage(out), user)
    check(out.texts[-1].startswith("⚠️ I couldn't finish reading the photos.") and out.sent[-1]["markup"] is None,
          "full path, a failed reading: the answer as before (no PDF buttons)", out.texts[-1])

    # The draft's button, tapped before it is filed: "still in progress".
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{rid}")
    check(out.texts == [tg.PDF_DRAFT] and out.documents == [] and buttons_of(out)[0][0] == "🔗 Open in Carlink",
          "its [Get PDF here] before the draft is filed: 'still in progress', with [Open in Carlink]", out.texts)


# --- on: the tap ---------------------------------------------------------------------

async def check_tap_sends_the_pdf(log) -> None:
    print("tapping [📄 Get PDF here]")
    tg_pdf.sends.reset()
    rid = add_case(P.ann, plate="TST 1234", model="Zentra")
    out = Outbox()
    with on():
        query = await tap(ANN_TG, out, f"pdf:{rid}")
    name, body = out.documents[-1] if out.documents else (None, None)
    check(name == f"REF-{rid[:6].upper()}.pdf" and body == FAKE_PDF and out.texts == [],
          "linked owner, private chat, filed case with a PDF: the PDF itself, named by its reference", (name, out.texts))
    check("TST" not in name and "1234" not in name, "no plate in the file name", name)
    check(query.answers == [None], "the tap is answered once (the spinner stops)", query.answers)
    entries = history(rid)
    check(entries == [("exported", P.ann, "Ann Lim (@ann)", "pdf, sent to Telegram")],
          "one history entry: 'exported', by the account, 'pdf, sent to Telegram'", entries)
    # Leave out the account id (field 1): it is a random hex id, which can
    # contain "4401" or "1234" by chance (a CI flake, 5 Dec 2026).
    blob = repr([e[:1] + e[2:] for e in entries])
    check(str(ANN_TG) not in blob and "TST" not in blob and "1234" not in blob and "+65" not in blob,
          "the entry has no chat id, phone or plate")
    # The chat id as a number of its own (not part of a longer token): the
    # log names random hex ids (case and account ids), which can hold
    # "4401" by chance too (a CI flake again, 13 Dec 2026). A chat id logged
    # in any form ("chat 4401", "id=4401", "(4401)") is still found.
    chat_id = re.compile(rf"(?<![0-9A-Za-z-]){ANN_TG}(?![0-9A-Za-z-])")
    logged = [m for m in log.messages() if "TST 1234" in m or chat_id.search(m)]
    check(not logged, "nothing of it logged", logged)

    # The website's rule: "see all cases" and admins may; the owner's state
    # of the draft, a deleted case, an outsider may not.
    out = Outbox()
    with on():
        await tap(SAL_TG, out, f"pdf:{rid}")
    check(len(out.documents) == 1, "a 'see all cases' account gets it too (the website's rule)")

    out = Outbox()
    with on():
        await tap(CAL_TG, out, f"pdf:{rid}")
    check(out.documents == [] and out.texts == [tg.PDF_MISSING],
          "another plain account's case: 'I can't find that report', no file", out.texts)
    check(history(rid)[-1][1] == P.sal and len(history(rid)) == 2, "...and no history entry for the refusal")


async def confirm_quick(chat: int, out: Outbox) -> None:
    state.reset_session(str(chat))
    await send_photo(chat, out)
    await send_text(chat, out, "Rear-ended at a junction")
    await tap(chat, out, "confirm")


async def check_still_to_fill() -> None:
    """Owner, 10 Dec 2026: Annex B and the Annex C figures are only ever
    filled in on the case page. The ready message lists what is still to
    fill in and its [Open in Carlink] opens the first such tab; the PDF
    sent on a tap says the same in its caption. Nothing extra once both
    are done."""
    print("what is still to fill in on Carlink")
    from app.reports.review import still_to_fill

    # Kim's own account: Ann has filed most of her day's cases by now
    # (api/limits.MAX_NEW_CASES_PER_DAY).
    P.kim = make_user("Kim Goh", "kim", ai_company_key_allowed=True)
    link_tg(P.kim, KIM_TG)

    ready = "✅ Your report is ready\nREF-1A2B3C · saved to your cases."
    check(tg._ready_text("REF-1A2B3C", []) == f"{ready}\nSend a photo to start another.",
          "nothing to fill: the ready message exactly as before", tg._ready_text("REF-1A2B3C", []))
    check(tg._ready_text("REF-1A2B3C", ["annex_b", "annex_c"])
          == f"{ready}\n\n{READY_TO_FILL_BOTH}\n\nSend a photo to start another.", "both: a line each, in tab order")
    check(tg._ready_text("REF-1A2B3C", ["annex_c"]) == f"{ready}\n\n⚠️ Still to fill in on Carlink:\n"
                                                      "• Annex C – contract lump sum & working days\n\n"
                                                      "Send a photo to start another.",
          "Annex C only: its line alone", tg._ready_text("REF-1A2B3C", ["annex_c"]))
    check(tg._pdf_caption(()) is None and tg._pdf_caption(("annex_b", "annex_c")) == CAPTION_BOTH
          and tg._pdf_caption(("annex_c",)) == "⚠️ Still to fill in on Carlink: Annex C (contract lump sum & working days).",
          "the PDF's caption: none with nothing to fill, else one line", tg._pdf_caption(("annex_c",)))
    urls = [b.url for row in tg._ready_keyboard("abc123def456", "annexC").inline_keyboard for b in row if b.url]
    check(urls == [f"{BASE}/reports/abc123def456?tab=annexC"] and tg._case_link("abc123def456") == f"{BASE}/reports/abc123def456",
          "[Open in Carlink] opens the tab asked for; with none, the case page as before", urls)

    # A case filed here: both, as review.still_to_fill reads the stored case.
    out = Outbox()
    with on():
        await confirm_quick(KIM_TG, out)
    case = cases_of(P.kim)[0]
    check(still_to_fill(case.data) == ["annex_b", "annex_c"] and READY_TO_FILL_BOTH in out.texts[-1],
          "a case filed here: Annex B and Annex C still to fill in, as stored", still_to_fill(case.data))

    # Nothing to fill (a case filed here always has some: mocked): as before.
    out = Outbox()
    with on(), mock.patch.object(tg, "still_to_fill", lambda _data: []):
        await confirm_quick(KIM_TG, out)
    case = cases_of(P.kim)[0]
    check(out.texts[-1] == f"✅ Your report is ready\nREF-{case.id[:6].upper()} · saved to your cases.\n"
                           "Send a photo to start another."
          and buttons_of(out) == [("📄 Get PDF here", "pdf:<ID>", None),
                                  ("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")],
          "nothing to fill: the ready message and its buttons exactly as before", (out.texts[-1], buttons_of(out)))
    out = Outbox()
    with mock.patch.object(tg, "still_to_fill", lambda _data: []):
        await confirm_quick(KIM_TG, out)
    case = cases_of(P.kim)[0]
    check(out.texts[-1] == f"✅ Report saved to your cases in Carlink.\n\nOpen it (sign in to see the PDF):\n"
                           f"{BASE}/reports/{case.id}\n\nSend /new or a photo to file another report.",
          "switch off, nothing to fill: the link message exactly as before", out.texts[-1])

    # Only Annex C: its line, and the link opens its tab.
    out = Outbox()
    with on(), mock.patch.object(tg, "still_to_fill", lambda _data: ["annex_c"]):
        await confirm_quick(KIM_TG, out)
    check("• Annex C – contract lump sum & working days" in out.texts[-1] and "Annex B" not in out.texts[-1]
          and buttons_of(out)[1] == ("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>?tab=annexC"),
          "Annex C only: its line, and [Open in Carlink] opens the Annex C tab", (out.texts[-1], buttons_of(out)))
    out = Outbox()
    with mock.patch.object(tg, "still_to_fill", lambda _data: ["annex_c"]):
        await confirm_quick(KIM_TG, out)
    case = cases_of(P.kim)[0]
    check(f"{BASE}/reports/{case.id}?tab=annexC\n" in out.texts[-1] and "• Annex C" in out.texts[-1],
          "switch off, Annex C only: the link opens the Annex C tab", out.texts[-1])

    # The PDF on a tap: its caption, computed at tap time from the case.
    captions: list = []

    async def recording(self, document=None, filename=None, **kw):
        await asyncio.sleep(0)
        self.outbox.documents.append((filename, document.read()))
        captions.append(kw.get("caption"))

    line = {"item_no": "1.0", "description": "Made-up respray of the front panel", "workshop_est": 200.0,
            "adjusted_cost": 180.0}
    figures = {"agreed_lump_sum": 500.0, "repair_days": 4}
    no_labour = {"annex_b": {"by": "Kim Goh", "by_id": P.kim, "at": "2026-12-10T00:00:00+00:00", "na": True}}
    cases = (
        ("empty", {}, CAPTION_BOTH, ("annex_b", "annex_c")),
        ("Annex B and C filled", {"annex_b": {"items": [line]}, "annex_c": figures}, None, ()),
        ("No labour, Annex C filled", {"checked": no_labour, "annex_c": figures}, None, ()),
        ("Annex B filled only", {"annex_b": {"items": [line]}},
         "⚠️ Still to fill in on Carlink: Annex C (contract lump sum & working days).", ("annex_c",)),
        ("signed off (by its sign-off record)", {"sign_off": {"status": "Signed Off"}}, None, ()),
    )
    tg_pdf.sends.reset()
    for label, extra, caption, to_fill in cases:
        rid = add_case(P.kim, extra=extra)
        found = tg_pdf.find_pdf(str(KIM_TG), P.kim, rid)
        out = Outbox()
        with on(), mock.patch.object(FakeMessage, "reply_document", recording):
            await tap(KIM_TG, out, f"pdf:{rid}")
        check(found.outcome == "send" and found.to_fill == to_fill and len(out.documents) == 1 and out.texts == []
              and captions[-1] == caption and history(rid)[-1][3] == "pdf, sent to Telegram",
              f"Get PDF, {label}: the PDF sent, caption {caption!r}", (found, captions[-1:], out.texts))
    signed = add_case(P.kim, status="Signed Off")
    check(tg_pdf.find_pdf(str(KIM_TG), P.kim, signed).to_fill == (), "a case signed off (by status): nothing to fill")
    check(tg_pdf.find_pdf(str(KIM_TG), P.kim, add_case(P.kim, pdf=False)).to_fill == (),
          "a case with no PDF yet: no to_fill (nothing is sent)")


async def check_tap_refusals() -> None:
    print("the tap's checks")
    tg_pdf.sends.reset()
    rid = add_case(P.ann)

    # A group chat: the private-chat notice at most, never the file.
    out = Outbox()
    with on():
        await tap(-7700, out, f"pdf:{rid}", user_id=ANN_TG, chat_type="group")
    check(out.documents == [] and all("private chat" in t for t in out.texts), "a group chat: no file", out.texts)

    # Not linked (the public reporter): the public flow's answer, as any
    # staff button from them -- never a file.
    with_on, without = Outbox(), Outbox()
    with on():
        await tap(STRANGER, with_on, f"pdf:{rid}")
    state._sessions.pop(str(STRANGER), None)
    tg._told_at.clear()
    await tap(STRANGER, without, f"pdf:{rid}")
    check(with_on.documents == [] and transcript(with_on) == transcript(without),
          "not linked: no file; the same answer as with the switch off (the public flow's)", transcript(with_on))

    # A disabled account is no link.
    set_user(P.dot, active=False)
    dot_case = add_case(P.dot)
    out = Outbox()
    with on():
        await tap(DOT_TG, out, f"pdf:{dot_case}")
    check(out.documents == [], "a disabled account: no file", out.texts)
    set_user(P.dot, active=True)

    # A temporary password not changed yet: as the website, nothing else first.
    eve_case = add_case(P.eve)
    out = Outbox()
    with on():
        await tap(EVE_TG, out, f"pdf:{eve_case}")
    check(out.documents == [] and out.texts == [tg.PDF_PASSWORD], "a temporary password: told to change it first",
          out.texts)

    # Forged callback data.
    for forged in ("pdf:", "pdf:../../carlink.db", "pdf:" + "f" * 12, f"pdf:{rid} ", "pdf:" + "a" * 61):
        out = Outbox()
        with on():
            await tap(CAL_TG, out, forged)
        check(out.documents == [] and out.texts == [tg.PDF_MISSING], f"forged {forged[:20]!r}: 'can't find', no file",
              out.texts)

    # A deleted case.
    gone = add_case(P.ann)
    db = SessionLocal()
    try:
        db.query(Report).filter(Report.id == gone).delete()
        db.commit()
    finally:
        db.close()
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{gone}")
    check(out.texts == [tg.PDF_MISSING] and out.documents == [], "a deleted case: 'can't find', no file", out.texts)

    # A draft.
    draft = add_case(P.ann, status="intake", pdf=False)
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{draft}")
    check(out.texts == [tg.PDF_DRAFT] and out.documents == [], "a draft: 'still in progress'", out.texts)

    # No current PDF: changed since (pdf_path cleared), or the file gone.
    changed = add_case(P.ann)
    update_case(changed, pdf_path=None)
    missing = add_case(P.ann)
    db = SessionLocal()
    try:
        Path(db.get(Report, missing).pdf_path).unlink()
    finally:
        db.close()
    outside = add_case(P.ann, pdf=False)
    stray = Path(_tmp).parent / f"stray-{outside}.pdf"
    stray.write_bytes(FAKE_PDF)
    update_case(outside, pdf_path=str(stray))
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{changed}")
    check(out.texts == ["The PDF isn't ready yet. Open it in Carlink."] and out.documents == []
          and buttons_of(out) == [("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")],
          "no PDF made since it changed (no PDF path): 'isn't ready yet; open in Carlink' (review L4), no file",
          out.texts)
    for rid_, why in ((missing, "its file gone"), (outside, "a path outside storage")):
        out = Outbox()
        with on():
            await tap(ANN_TG, out, f"pdf:{rid_}")
        check(out.texts == [tg.PDF_STALE] and out.documents == []
              and buttons_of(out) == [("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")],
              f"{why}: 'changed; open in Carlink' (not rendered here), no file", out.texts)
    stray.unlink()

    # Not a whole PDF (a render cut off).
    half = add_case(P.ann)
    db = SessionLocal()
    try:
        Path(db.get(Report, half).pdf_path).write_bytes(b"<html>")
    finally:
        db.close()
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{half}")
    check(out.texts == [tg.PDF_NOT_SENT] and out.documents == [], "not a PDF on disk: the link instead", out.texts)

    # Over the size limit.
    big = add_case(P.ann)
    out = Outbox()
    with on(), mock.patch.object(tg_pdf, "MAX_PDF_BYTES", 10):
        await tap(ANN_TG, out, f"pdf:{big}")
    check(out.texts == [tg.PDF_TOO_BIG] and out.documents == [] and buttons_of(out)[0][0] == "🔗 Open in Carlink",
          "over 45 MB: the link instead", out.texts)

    # A send that fails: the link instead, and not counted.
    tg_pdf.sends.reset()

    async def failing_document(self, document=None, filename=None, **kw):
        from telegram.error import NetworkError

        raise NetworkError("connection reset")

    out = Outbox()
    with on(), mock.patch.object(FakeMessage, "reply_document", failing_document):
        await tap(ANN_TG, out, f"pdf:{rid}")
    check(out.texts == [tg.PDF_NOT_SENT] and out.documents == [] and history(rid) == [],
          "a send error: 'couldn't send', the link, no history entry", out.texts)
    check(tg_pdf.sends.take(P.ann, tg_pdf.PDFS_PER_HOUR), "...and it doesn't count toward the hour's 10")
    tg_pdf.sends.reset()

    # The hourly limit.
    out = Outbox()
    with on():
        for _ in range(tg_pdf.PDFS_PER_HOUR + 1):
            later_than_a_repeat()
            await tap(ANN_TG, out, f"pdf:{rid}")
    check(len(out.documents) == tg_pdf.PDFS_PER_HOUR and out.texts == [tg.PDF_RATE],
          f"{tg_pdf.PDFS_PER_HOUR} PDFs an hour per account, then the link instead", (len(out.documents), out.texts))
    out = Outbox()
    with on():
        await tap(SAL_TG, out, f"pdf:{rid}")
    check(len(out.documents) == 1, "...per account: another account still gets one")
    tg_pdf.sends.reset()

    # Off again: a tap does nothing, even on a button sent while it was on.
    out = Outbox()
    await tap(ANN_TG, out, f"pdf:{rid}")
    check(out.texts == [] and out.documents == [], "switched off later: a 'pdf:' tap does nothing", out.texts)


def later_than_a_repeat() -> None:
    """As if every PDF sent so far went more than REPEAT_SECONDS ago."""
    recent = getattr(tg_pdf, "_recent", {})
    for key in list(recent):
        recent[key] -= getattr(tg_pdf, "REPEAT_SECONDS", 30) + 1


# --- the review's fixes (4 Dec 2026) --------------------------------------------------

STAGING_LINE = "This is a test bot for Carlink staff only. It doesn't take reports."


def staging():
    return mock.patch.dict(os.environ, {"CARLINK_STACK": "staging"})


async def check_m1_staging_bot() -> None:
    print("review M1: staging's test bot is never the live bot")
    bot = mock.AsyncMock()
    bot.username = "carlink_test_bot"
    with staging(), on():
        await tg._post_init(SimpleNamespace(bot=bot))
    said = [c.args[0] for m in (bot.set_my_name, bot.set_my_description, bot.set_my_short_description)
            for c in m.call_args_list]
    commands = bot.set_my_commands.call_args.args[0] if bot.set_my_commands.call_args else []
    check(said == ["Carlink STAGING (test only)", "Test bot for Carlink staff. Not for real reports.",
                   "Test bot for Carlink staff. Not for real reports."]
          and not any(name == "withdraw" or "accident" in what for name, what in commands)
          and ("myreports", "Staff: your last 5 reports") in commands,
          "staging: a test-only name and description; staff commands only (no public invitation)", (said, commands))
    live = mock.AsyncMock()
    live.username = "carlink_test_bot"
    await tg._post_init(SimpleNamespace(bot=live))
    live_commands = [c[0] for c in live.set_my_commands.call_args.args[0]]
    check(live.set_my_name.call_args.args[0] == "Carlink Car Incident Reporter"
          and live.set_my_description.call_args.args[0].startswith("Carlink, vehicle damage surveyors.")
          and live.set_my_short_description.call_args.args[0] == "Send Carlink a car accident or damage report"
          and live_commands == ["start", "help", "cancel", "withdraw", "new", "link", "whoami", "unlink"],
          "production: the live bot's name, description and commands as before", live_commands)

    # A member of the public on staging: one line, no form, nothing kept.
    state._sessions.pop(str(STRANGER), None)
    tg._told_at.clear()
    welcomes = dict(tg_public._welcomes)
    out = Outbox()
    with staging():
        for step in ("start", "photo", "text", "help", "pub"):
            tg._told_at.clear()
            if step == "start":
                await command(tg.start, STRANGER, out, "/start")
            elif step == "photo":
                await send_photo(STRANGER, out)
            elif step == "text":
                await send_text(STRANGER, out, "Test User here, my car TST 1234 was hit at a junction")
            elif step == "help":
                await command(tg.help_command, STRANGER, out, "/help")
            else:
                await tap(STRANGER, out, "pub:0123abcd:agree")  # a forged consent tap: nothing
        await send_text(STRANGER, out, "hello again")
        await send_text(STRANGER, out, "and again")  # within 5 s of the last line: none
    session = state.find_session(str(STRANGER))
    check(out.texts == [STAGING_LINE] * 5 and all(m["markup"] is None for m in out.sent)
          and out.downloads == [] and (session is None or session.public is None)
          and tg_public._welcomes == welcomes,
          "staging: the public get one short line (at most every 5 s), no consent, no form; nothing downloaded or kept",
          out.texts)

    # Staff still link and file on staging.
    offered = []

    async def offer(update, code, user):
        offered.append(code)

    out = Outbox()
    with staging(), mock.patch.object(tg, "_offer_link", offer):
        await send_text(STRANGER, out, "K7M4-QX9P")
    check(len(offered) == 1 and out.texts == [], "staging: a link code is still read (staff connect as before)",
          (offered, out.texts))
    out = Outbox()
    state.reset_session(str(CAL_TG))
    with staging():
        await send_photo(CAL_TG, out)
    check(out.texts[:1] == ["📸 Got 1 photo. Send more, or tell me what happened."],
          "staging: a linked staff member files as before", out.texts)
    state.reset_session(str(CAL_TG))
    state._sessions.pop(str(STRANGER), None)
    tg._told_at.clear()


def timed_out_by(cause: Exception):
    """A reply_document that fails as python-telegram-bot 22.8 does on an
    httpx timeout (request/_httpxrequest.py: `raise TimedOut from err`)."""
    from telegram.error import TimedOut

    seen: dict = {}

    async def reply_document(self, document=None, filename=None, **kw):
        seen.update(kw)
        try:
            raise cause
        except Exception as err:
            raise TimedOut() from err

    return reply_document, seen


async def check_m2_send_timeout() -> None:
    print("review M2: a send whose answer timed out")
    import httpx

    rid = add_case(P.ann, model="City")
    tg_pdf.sends.reset()
    # Telegram's answer didn't come back in time: the file went.
    slow_answer, seen = timed_out_by(httpx.ReadTimeout("read"))

    out = Outbox()
    with on(), mock.patch.object(FakeMessage, "reply_document", slow_answer):
        await tap(ANN_TG, out, f"pdf:{rid}")
    check(seen.get("read_timeout") == 60 and seen.get("write_timeout") == 120,
          "the send waits up to 60 s for Telegram's answer (read_timeout), 120 s for the upload", seen)
    check(out.texts == ["If the PDF didn't arrive, open it in Carlink:"]
          and buttons_of(out) == [("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")],
          "TimedOut: 'If the PDF didn't arrive, open it in Carlink' with the button", out.texts)
    check(history(rid) == [("exported", P.ann, "Ann Lim (@ann)", "pdf, sent to Telegram (no confirmation)")],
          "...recorded as sent (no confirmation)", history(rid))
    check(not tg_pdf.sends.take(P.ann, tg_pdf.PDFS_PER_HOUR) and tg_pdf.sends.take(P.ann, tg_pdf.PDFS_PER_HOUR - 1),
          "...and counted toward the hour's 10")
    tg_pdf.sends.reset()

    # Any other timeout (re-review): nothing, or not all of it, reached
    # Telegram -- as any send error: refunded, the repeat claim freed,
    # "couldn't send" with the button, no history entry.
    for cause in (httpx.ConnectTimeout("connect"), httpx.PoolTimeout("pool"), httpx.WriteTimeout("write")):
        tg_pdf.sends.reset()
        rid = add_case(P.ann, model="Jazz")
        failing, _ = timed_out_by(cause)
        out = Outbox()
        with on(), mock.patch.object(FakeMessage, "reply_document", failing):
            await tap(ANN_TG, out, f"pdf:{rid}")
        name = type(cause).__name__
        check(out.texts == ["I couldn't send the PDF here. Open it in Carlink:"]
              and buttons_of(out) == [("🔗 Open in Carlink", None, "https://carlink.test/reports/<ID>")]
              and history(rid) == [] and tg_pdf.sends.take(P.ann, tg_pdf.PDFS_PER_HOUR),
              f"TimedOut from {name}: 'couldn't send', the button, no history entry, not counted",
              (out.texts, history(rid)))
        tg_pdf.sends.reset()
        out = Outbox()
        with on():
            await tap(ANN_TG, out, f"pdf:{rid}")
        check(len(out.documents) == 1 and out.texts == [], f"...tapping again at once sends it ({name})", out.texts)
    # A TimedOut with no httpx cause (raised some other way): not "probably sent".
    async def bare_timeout(self, document=None, filename=None, **kw):
        from telegram.error import TimedOut

        raise TimedOut()

    rid = add_case(P.ann, model="Brio")
    out = Outbox()
    with on(), mock.patch.object(FakeMessage, "reply_document", bare_timeout):
        await tap(ANN_TG, out, f"pdf:{rid}")
    check(out.texts == [tg.PDF_NOT_SENT] and history(rid) == [], "a TimedOut with no read timeout behind it: 'couldn't send'",
          out.texts)
    tg_pdf.sends.reset()

    # Read timeouts count toward the hour like sends: the 11th tap is refused.
    slow_answer, _ = timed_out_by(httpx.ReadTimeout("read"))
    out = Outbox()
    with on(), mock.patch.object(FakeMessage, "reply_document", slow_answer):
        for _ in range(tg_pdf.PDFS_PER_HOUR):
            await tap(ANN_TG, out, f"pdf:{add_case(P.ann, model='Jazz')}")
    with on():
        await tap(ANN_TG, out, f"pdf:{add_case(P.ann, model='Jazz')}")
    check(out.texts[-1] == tg.PDF_RATE and out.documents == [],
          f"{tg_pdf.PDFS_PER_HOUR} read timeouts: the hour's limit holds (the next tap gets the link)", out.texts[-1:])
    tg_pdf.sends.reset()


async def check_l1_myreports_password() -> None:
    print("review L1: /myreports and a temporary password")
    add_case(P.eve, model="Civic")
    out = Outbox()
    with on():
        await command(tg.myreports_command, EVE_TG, out, "/myreports")
    check(out.texts == ["Sign in to Carlink and change your temporary password first."]
          and out.sent[-1]["markup"] is None, "a temporary password: told to change it, nothing listed", out.texts)


async def check_l2_double_tap() -> None:
    print("review L2: a double tap")
    rid = add_case(P.ann, model="Brio")
    tg_pdf.sends.reset()
    out = Outbox()
    with on():
        first, second = tap_update(ANN_TG, out, f"pdf:{rid}"), tap_update(ANN_TG, out, f"pdf:{rid}")
        await asyncio.gather(tg.handle_callback(first, None), tg.handle_callback(second, None))
    check(len(out.documents) == 1 and out.texts == ["Already sent above."] and len(history(rid)) == 1,
          "two taps at once: one PDF, 'Already sent above.', one history entry", (len(out.documents), out.texts))
    other = add_case(P.ann, model="Jazz")
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{other}")
    check(len(out.documents) == 1, "...another case right after: sent")
    later_than_a_repeat()
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{rid}")
    check(len(out.documents) == 1 and len(history(rid)) == 2, "...the same case 30 s later: sent again")

    async def failing_document(self, document=None, filename=None, **kw):
        from telegram.error import NetworkError

        raise NetworkError("connection reset")

    failed = add_case(P.ann, model="Zentra")
    out = Outbox()
    with on(), mock.patch.object(FakeMessage, "reply_document", failing_document):
        await tap(ANN_TG, out, f"pdf:{failed}")
    with on():
        await tap(ANN_TG, out, f"pdf:{failed}")
    check(out.texts == [tg.PDF_NOT_SENT] and len(out.documents) == 1,
          "...a send that failed: tapping again at once sends it", out.texts)
    tg_pdf.sends.reset()


async def check_l3_own_chat() -> None:
    print("review L3: the person is the private chat's own")
    cal_case = add_case(P.cal, model="Jazz")
    tg_pdf.sends.reset()
    out = Outbox()
    with on():
        await tap(ANN_TG, out, f"pdf:{cal_case}", user_id=CAL_TG)
        await command(tg.myreports_command, ANN_TG, out, "/myreports", user_id=CAL_TG)
    check(out.documents == [] and out.texts == [] and history(cal_case) == [],
          "a tap or /myreports from a user who isn't the chat's: nothing sent or listed", out.texts)


async def check_l5_fallback_words() -> None:
    print("review L5: the full path's ready words under F1")
    from app.intake import pipeline
    from app.intake import telegram_bridge as bridge

    user = tg.Linked(id=P.ann, label="Ann Lim (@ann)", staff=False, unvetted=False, filing_label="@ann (Ann Lim)")
    fell = bridge.Outcome(state="ready", photos=2, vehicle={"make": "Honda", "model": "Zentra"},
                          read_notice=pipeline.MAIN_READ_FAILED_NOTE, main_read_fallback=True)
    text = tg._detection_ready_text(fell, user)
    check(text.count("Re-read when ready") == 1 and text.endswith("Check it in Carlink."),
          "F1 (the overall read failed): 'Re-read when ready' once, the note's", text[-120:])
    areas = bridge.Outcome(state="ready", photos=2, vehicle={"make": "Honda", "model": "Zentra"},
                           read_notice="Made from the area reads.")
    check(tg._detection_ready_text(areas, user).endswith("Check it in Carlink, then Re-read when ready."),
          "...another notice: the closing line says it, as before")


# --- on: /myreports ----------------------------------------------------------------

async def check_myreports() -> None:
    print("/myreports")
    from datetime import timedelta

    base = utc_now() - timedelta(days=30)
    made = [add_case(P.ivy, created=base + timedelta(days=i), model=m, plate=pl)
            for i, (m, pl) in enumerate((("Zentra", "TST 1001"), ("Zentra TST1002", "TST 1002"),
                                         ("Civic", "TST 1003"), ("Jazz", "TST 1004"), ("City", "TST 1005")))]
    draft = add_case(P.ivy, status="intake", pdf=False, created=base + timedelta(days=10), model="Brio",
                     plate="TST 1006")
    oldest = add_case(P.ivy, created=base - timedelta(days=5))
    other = add_case(P.cal, created=base + timedelta(days=20))
    out = Outbox()
    with on():
        await command(tg.myreports_command, IVY_TG, out, "/myreports")
    listed = buttons_of(out)
    ids = [data.split(":", 1)[1] if data else None for _, data, _ in
           [b for row in (out.sent[-1]["markup"].inline_keyboard) for b in [(b.text, b.callback_data, b.url) for b in row]]]
    want = [draft, made[4], made[3], made[2], made[1]]
    check(out.texts[-1] == "Your last 5 reports, newest first. Tap one for its PDF:", "the heading", out.texts[-1])
    check(ids == want, "the last 5 of the account's own cases, newest first (draft included; older one and another "
                       "account's left out)", (ids, want))
    check(other not in ids and oldest not in ids, "never another account's case")
    labels = [text for text, _, _ in listed]
    check(not any("TST" in lab or "100" in lab.split("·")[-1] for lab in labels), "no plate in any button", labels)
    check(labels[0].startswith(f"REF-{draft[:6].upper()} · ") and labels[0].endswith(" · Honda Brio · draft"),
          "a draft is labelled '· draft'", labels[0])
    check(labels[3] == f"REF-{made[2][:6].upper()} · {_day(base + timedelta(days=2))} · Honda Civic",
          "'REF-xxxxxx · <date> · <make model>'", labels[3])
    check(labels[4] == f"REF-{made[1][:6].upper()} · {_day(base + timedelta(days=1))}",
          "a model with the plate in it is left out", labels[4])

    out = Outbox()
    with on():
        await tap(IVY_TG, out, f"pdf:{draft}")
        await tap(IVY_TG, out, f"pdf:{made[4]}")
    check(out.texts == [tg.PDF_DRAFT] and len(out.documents) == 1,
          "tapping a draft: 'still in progress'; a filed one: its PDF (same checks)", out.texts)

    out = Outbox()
    with on():
        await command(tg.myreports_command, STRANGER, out, "/myreports")
    check(out.texts == [tg.MY_REPORTS_NOT_LINKED.format(url=f"{BASE}/settings#my-telegram")]
          and out.sent[-1]["markup"] is None, "not linked: told how to link, nothing listed", out.texts)

    nobody = make_user("Kim Wu", "kimwu", ai_company_key_allowed=True)
    link_tg(nobody, 4410)
    out = Outbox()
    with on():
        await command(tg.myreports_command, 4410, out, "/myreports")
    check(out.texts == [tg.MY_REPORTS_NONE], "no cases yet: says so", out.texts)

    out = Outbox()
    with on():
        await command(tg.myreports_command, -7701, out, "/myreports", user_id=IVY_TG, chat_type="group")
    check(all("private chat" in t for t in out.texts) and not any(b for m in out.sent for b in _buttons(m["markup"])),
          "a group chat: nothing listed", out.texts)

    out = Outbox()
    await command(tg.myreports_command, IVY_TG, out, "/myreports")
    check(out.texts == [], "switch off: /myreports lists nothing (and build_app doesn't route it here)")

    with on():
        app = tg.build_app()
        check(handler_for(app, "/myreports") is tg.myreports_command, "on: build_app routes /myreports to it")
        bot = mock.AsyncMock()
        bot.username = "carlink_test_bot"
        await tg._post_init(SimpleNamespace(bot=bot))
    commands = [c[0] for c in bot.set_my_commands.call_args.args[0]]
    check(commands == ["start", "help", "cancel", "withdraw", "new", "myreports", "link", "whoami", "unlink"],
          "on: /myreports in the bot's command list", commands)


def _day(when) -> str:
    local = when.astimezone(tg_pdf.SG_TIME)
    return f"{local.day} {local:%b}" + (f" {local.year}" if local.year != utc_now().astimezone(tg_pdf.SG_TIME).year else "")


async def check_public_unchanged() -> None:
    print("the public reporter")

    async def stranger_script() -> list:
        out = Outbox()
        state._sessions.pop(str(STRANGER), None)
        tg._told_at.clear()
        await command(tg.start, STRANGER, out, "/start")
        await command(tg.help_command, STRANGER, out, "/help")
        tg._told_at.clear()
        await send_photo(STRANGER, out)
        await send_text(STRANGER, out, "my car was hit at a junction")
        check(out.documents == [] and out.downloads == [], "the public reporter: no file, nothing downloaded before consent")
        return transcript(out)

    off = await stranger_script()
    with on():
        with_on = await stranger_script()
    check(with_on == off and len(off) >= 2, "the public flow's messages and buttons are the same with the switch on",
          (with_on, off))


class LogCapture:
    def __init__(self):
        import logging

        self.records = []
        handler = logging.Handler()
        handler.emit = self.records.append
        handler.setLevel(logging.DEBUG)
        for name in ("app.channels.telegram", "app.channels.telegram_public"):
            logging.getLogger(name).addHandler(handler)
            logging.getLogger(name).setLevel(logging.DEBUG)

    def messages(self) -> list[str]:
        return [r.getMessage() for r in self.records]


async def run_all(print_golden: bool) -> None:
    log = LogCapture()
    with mock.patch.object(tg, "build_draft", fake_build_draft), mock.patch.object(tg, "render_pdf", fake_render_pdf), \
            mock.patch.object(tg, "estimate_wait", lambda _key=None: 0.0), \
            mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6):
        if print_golden:
            import json

            print(json.dumps(await off_scenario(), ensure_ascii=False, indent=1))
            return
        await check_off_is_today()
        await check_p2_words()
        await check_ready_quick_path()
        await check_ready_full_path()
        await check_tap_sends_the_pdf(log)
        await check_still_to_fill()
        await check_tap_refusals()
        await check_myreports()
        await check_public_unchanged()
        await check_m1_staging_bot()
        await check_m2_send_timeout()
        await check_l1_myreports_password()
        await check_l2_double_tap()
        await check_l3_own_chat()
        await check_l5_fallback_words()
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    check(not any(token in m or token.split(":")[1] in m for m in log.messages()), "the bot's token is in no log line")


def main() -> int:
    init_db()
    make_people()
    print_golden = "--print-golden" in sys.argv
    asyncio.run(run_all(print_golden))
    if print_golden:
        return 0
    app = tg.build_app()
    check(handler_for(app, "/myreports") is tg.handle_other, "off: build_app sends /myreports to the catch-all, as before")
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM READY CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
