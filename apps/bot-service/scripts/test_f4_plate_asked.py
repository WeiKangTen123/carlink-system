"""F4 + M4: a plate the reporter's own words give counts as asked.

Staging trial of 23 Dec 2026 (TELEGRAM_PLATE_FROM_WORDS, F4, with
TELEGRAM_PLATE_CHECK, M4, both on): the reporter tapped "Yes, it's right" on
the plate question, then typed "sorry, plate salah, should be TST 4231". F4
made TST 4231 the plate, and the redraft asked "... Is TST 4231 right?"
AGAIN: M4 asks once per plate given, the words had given a new one, and the
photos still differed. A plate typed after "Fix the plate" is never asked
about again (flow.take_typed_plate, trial 20 Dec 2026). Now, with F4 on, a
plate the reporter's own typed words give by F4's rules on a redraft, after
the chat asked about their plate and the photos differed from it, is their
answer the same way (flow.check_plate, flow._words_answer): asked and
confirmed -- no second question; the draft's plate check and the PDF's
neutral "Please verify" line stay. The chat says "Plate set to: <plate>"
with the new draft, as after "Fix the plate" (flow.words_plate_taken).
Review of #139: a plate only the AI picked out of the words (M1), a
caption's plate (L1), and a move away from a plate the photos agreed with
(L3) are asked about, as on master.

Checked here through the real handlers, draft_and_reply, build_draft and
check_plate, with a fake Gemini and fake Telegram (no AI call, no Telegram):

  1. F4 off (production): every chat below gives the same transcript as
     master 2fe68d9 did before this change -- each message and its buttons,
     each edit and toast, what the AI was sent, the plate check after each
     step, what was filed (scripts/fixtures/f4_plate_asked_master.json) --
     and the new code never runs;
  2. F4 on: Yes, then "sorry, plate salah, should be TST 4231": TST 4231,
     no second question; the other car's plate in words changes nothing;
     another plate in words later: taken, still no question;
  3. F4 on: Yes, then "TST 2232" alone: TST 2232, no second question;
  4. F4 on: the question left open, then words with a plate: no second
     question (the words are the answer);
  5. F4 on: a plate change by "Fix the plate", by a "Vehicle Plate:"
     caption, and new photos: as master did, step for step, up to the
     words; a caption after the words is asked about, as on master;
  6. F4 on: no question yet (the typed plate the photos show), then words
     with another plate: asked once, as master -- the case's one question;
     a later plate in words: not asked again;
  7. F4 on: the AI picking the plate out of the words itself (F4 then leaves
     it the AI's value): the same, no second question;
  8. each case filed with the plate check master files for that plate once
     its second question is answered Yes: {plate, confirmed: True}, the PDF
     line "(reporter confirmed the plate given)"; an old question's buttons
     tapped later: "That question is out of date", nothing changed;
  9. (review of #139 M1) F4 on, the AI taking a plate from words F4 itself
     turns down -- "WXY 5678 plate" after a lorry story, "check plate WXY
     5678" -- asked about and filed unconfirmed, exactly as master;
 10. (L1) a photo captioned just "WXY 5678", an image file captioned
     "Vehicle Plate: TST 5235": asked about, exactly as master;
 11. (L3) "Fix the plate" set to the photos' plate, then words with another
     plate; words back to the photos' plate, then a new photo read
     differently: asked about, as master (only "Plate set to" added);
 12. (L2) F4 on, every plate F4 takes from typed words: "Plate set to:
     <plate>" (the Fix path's line, word for word) just before the new
     draft; none for captions or a plate only the AI picked; a typed "yes"
     after it files, as after the Fix path's line.

Offline: fake Telegram updates and downloads, a temporary database and
storage folder. Made-up TST plates only.

    python scripts/test_f4_plate_asked.py
    python scripts/test_f4_plate_asked.py --print-golden   # today's transcripts (master's are the fixture)
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="f4-plate-asked-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = fake_telegram_token("123456789", "fake-token-for-f4-asked-tests-abcdefgh")
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION", "CARLINK_STACK",
             "TELEGRAM_CHAT_FULL_DETECTION", "TELEGRAM_KEEP_UNNAMED_PARTS", "TELEGRAM_PLATE_FROM_WORDS",
             "TELEGRAM_STORY_CLEAN", "TELEGRAM_PLATE_CHECK"):
    os.environ.pop(_var, None)

from PIL import Image  # noqa: E402
from telegram.error import NetworkError  # noqa: E402

import app.channels.telegram as tg  # noqa: E402
import app.conversation.flow as flow  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.conversation import state  # noqa: E402
from app.rendering import renderer  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, Report, User  # noqa: E402
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft  # noqa: E402

CHAT = 6704
GOLDEN = Path(__file__).resolve().parent / "fixtures" / "f4_plate_asked_master.json"
_photo = Path(_tmp, "sample.jpg")
Image.new("RGB", (64, 48), (40, 90, 160)).save(_photo, "JPEG")
FAILS: list = []


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# --- the fake Gemini -------------------------------------------------------------

# The plate the fake reads off the photos (made up), and how it reads on a
# redraft: "told" gives back the plate build_draft told it as a known fact
# (what the model did on staging), "photos" reads the photos' plate every
# time, "words" picks the plate out of "the plate is actually ..." in the
# words (else as "told"), "newest" takes the newest plate in the words as
# the car's, whatever is said about it (else as "told": review of #139 M1).
AI = {"photo_plate": "WXY 1234", "read": "told"}
READS: list = []
REAR = ("Boot Lid", "Rear Bumper")
# The session's captions noted for F4 (state.Session.caption_edits) after
# each step: none with F4 off. Not in the transcript (master has no field).
CAPTION_NOTES: list = []


def fake_gemini(description, photo_paths, known_facts=None, **_kw):
    READS.append([len(photo_paths), dict(known_facts or {}), description])
    told = (known_facts or {}).get("vehicle plate")
    plate = AI["photo_plate"]
    if AI["read"] == "words":
        said = re.findall(r"plate is actually ([A-Z]{3} \d{4})", description)
        plate = said[-1] if said else told or plate
    elif AI["read"] == "newest" and told:
        said = re.findall(r"\b([A-Z]{3} \d{4})\b", description)
        plate = said[-1] if said else told
    elif AI["read"] == "told" and told:
        plate = told
    items = [DamageSummaryItem(part=part, damage_type="Dent", severity="Moderate", photo_reference=f"P{n + 1:02d}",
                               ai_confidence="High") for n, part in enumerate(REAR)]
    return SecurityIncidentDraft(description="(fake read)", damage_summary=items, damaged_parts=list(REAR),
                                 severity_level="Moderate", vehicle_info={"plate_number": plate},
                                 insurance_details={"claim_type": "Own damage"})


# --- fake Telegram ----------------------------------------------------------------

class Outbox:
    def __init__(self):
        self.markups: list = []  # (text, reply_markup) per message sent
        self.edits: list = []  # (text, reply_markup) per question edited in place
        self.summary_edits: list = []  # (message_id, text, reply_markup) per summary edited
        self.toasts: list = []
        self.ids: list[int] = []


class FakeFile:
    async def download_to_drive(self, path):
        Path(path).write_bytes(_photo.read_bytes())


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeBot:
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **_kw):
        await asyncio.sleep(0)
        if chat_id != CHAT:
            raise RuntimeError("fake Telegram: not edited")
        self.outbox.summary_edits.append((message_id, text, reply_markup))


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False, caption=None, document=False):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto()] if photo else []
        self.document = SimpleNamespace(mime_type="image/jpeg", file_name="rear.jpg", file_size=1000,
                                        get_file=FakePhoto().get_file) if document else None
        self.media_group_id = None
        self.forward_origin = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.markups.append((text, kw.get("reply_markup")))
        self.outbox.ids.append(1000 + len(self.outbox.ids))
        return SimpleNamespace(message_id=self.outbox.ids[-1], chat_id=CHAT)

    def get_bot(self):
        return FakeBot(self.outbox)


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage):
        self.data = data
        self.message = message

    def get_bot(self):
        return FakeBot(self.message.outbox)

    async def answer(self, text=None, **_kw):
        await asyncio.sleep(0)
        if text:
            self.message.outbox.toasts.append(text)

    async def edit_message_text(self, text, reply_markup=None, **_kw):
        await asyncio.sleep(0)
        self.message.outbox.edits.append((text, reply_markup))


def _person():
    return SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test")


def message_update(outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(effective_user=_person(), effective_chat=SimpleNamespace(id=CHAT, type="private"),
                           effective_message=msg, message=msg, callback_query=None)


async def send_photo(out: Outbox, caption: str | None = None) -> None:
    await tg.handle_photo(message_update(out, photo=True, caption=caption), None)


async def send_file(out: Outbox, caption: str | None = None) -> None:
    """An image sent as a FILE (a document), with a caption or None."""
    await tg.handle_document(message_update(out, document=True, caption=caption), None)


async def send_text(out: Outbox, words: str) -> None:
    await tg.handle_text(message_update(out, text=words), None)


async def send_tap(out: Outbox, data: str) -> None:
    query = FakeQuery(data, FakeMessage(out))
    await tg.handle_callback(SimpleNamespace(effective_user=_person(),
                                             effective_chat=SimpleNamespace(id=CHAT, type="private"),
                                             effective_message=query.message, message=None, callback_query=query),
                             None)


def session():
    return state.find_session(str(CHAT))


def fake_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 fake report\n%%EOF\n")


def filed() -> list:
    db = SessionLocal()
    try:
        return [report.data for report in db.query(Report).order_by(Report.created_at).all()]
    finally:
        db.close()


# --- the chats --------------------------------------------------------------------

def template(plate: str, story: str) -> str:
    return (f"Vehicle Plate: {plate}\n"
            "Requested by (insurer / company): Staging test (not a real insurer)\n"
            "Type of claim (Own damage / Third party): Own damage\n"
            "Workshop: Test Workshop\n"
            "Date/time of accident: 22/12/2026 18:10\n"
            "Damaged Side (Left / Right / Front / Rear): Rear\n"
            f"What happened: {story}")


# The trial's two stories: T1 names another car (so a bare plate is not
# taken: F4's _bare_plate_ok), T2 none.
HIT = "Hit from behind by another car while stopped at a traffic light."
POLE = "Reversed into a pole at the car park."
LORRY = "A lorry hit our boot lid while we were parked."

# A chat: (its plate typed, story, the fake's settings, steps). A step:
#   ("text", words)         -- a message; ("words", words) is one whose
#                              plate F4 takes (the words give the plate);
#   ("photo", caption)      -- one photo, with a caption or None;
#   ("file", caption)       -- one image sent as a file, with a caption;
#   ("ai", settings)        -- the fake AI's settings from here on;
#   ("tap", n, answer)      -- the n-th plate question's "y" or "f" button
#                              (0: the first; -1: the latest);
#   ("yes_if_asked",)       -- Yes on a plate question the step before sent,
#                              if it sent one (master's second question);
#   ("confirm",)            -- "confirm": Confirm & save.
CHATS = {
    # The trial's T1 (staging 23 Dec 2026), then another car's plate and a
    # later correction.
    "yes_then_words": ("TST 1231", HIT, {}, [
        ("tap", 0, "y"), ("words", "sorry, plate salah, should be TST 4231"), ("yes_if_asked",),
        ("tap", 0, "y"), ("tap", 0, "f"), ("text", "the other car's plate is WXY 5678"), ("yes_if_asked",),
        ("words", "plate salah lagi, should be TST 6231"), ("yes_if_asked",), ("confirm",)]),
    # The same, the AI reading the photos' plate on every redraft.
    "yes_then_words_photo_read": ("TST 1239", HIT, {"read": "photos"}, [
        ("tap", 0, "y"), ("words", "sorry, plate salah, should be TST 4239"), ("yes_if_asked",),
        ("text", "the boot lid is dented"), ("yes_if_asked",), ("confirm",)]),
    # The trial's T2: a plate alone.
    "yes_then_plate_alone": ("TST 1232", POLE, {}, [
        ("tap", 0, "y"), ("words", "TST 2232"), ("yes_if_asked",), ("tap", 0, "y"), ("confirm",)]),
    # The question left open, then words with a plate.
    "open_then_words": ("TST 1233", HIT, {}, [
        ("words", "sorry, plate salah, should be TST 4233"), ("yes_if_asked",), ("tap", 0, "y"), ("tap", 0, "f"),
        ("confirm",)]),
    # Fix the plate (as master), then words with a plate.
    "fix_then_words": ("TST 1234", HIT, {}, [
        ("tap", 0, "f"), ("text", "should be TST 2234"), ("yes_if_asked",),
        ("words", "sorry, plate salah, should be TST 7234"), ("yes_if_asked",), ("tap", 0, "y"), ("confirm",)]),
    # A caption's plate (asked about, as master), then words with a plate,
    # then a caption's plate again (asked about, as master).
    "caption_then_words": ("TST 1235", HIT, {}, [
        ("tap", 0, "y"), ("photo", "Vehicle Plate: TST 8235"), ("yes_if_asked",),
        ("words", "sorry, plate salah, should be TST 9235"), ("yes_if_asked",),
        ("photo", "Vehicle Plate: TST 5235"), ("yes_if_asked",), ("tap", 1, "y"), ("confirm",)]),
    # New photos (as master), then words with a plate, then new photos.
    "photos_then_words": ("TST 1236", HIT, {}, [
        ("tap", 0, "y"), ("photo", None), ("yes_if_asked",), ("words", "sorry, plate salah, should be TST 4236"),
        ("yes_if_asked",), ("photo", None), ("yes_if_asked",), ("confirm",)]),
    # No question yet (the photos show the typed plate), then words with
    # another: the case's one question, as master; then another plate.
    "no_question_first": ("TST 1237", HIT, {"photo_plate": "TST 1237"}, [
        ("words", "sorry, plate salah, should be TST 4237"), ("yes_if_asked",),
        ("words", "plate salah lagi, should be TST 6237"), ("yes_if_asked",), ("confirm",)]),
    # The AI picking the plate out of the words itself.
    "ai_reads_words": ("TST 1238", POLE, {"read": "words"}, [
        ("tap", 0, "y"), ("words", "the plate is actually TST 4238"), ("yes_if_asked",), ("confirm",)]),
    # Review of #139 M1: the AI taking a plate from words F4 turns down -- a
    # bare plate after a lorry story (trial prep M1), "check plate ..." (no
    # correction) -- left unanswered, Confirm.
    "ai_only_after_lorry": ("TST 1301", LORRY, {"read": "newest"}, [
        ("tap", 0, "y"), ("text", "WXY 5678 plate"), ("confirm",)]),
    "ai_only_check_plate": ("TST 1302", POLE, {"read": "newest"}, [
        ("tap", 0, "y"), ("text", "check plate WXY 5678"), ("confirm",)]),
    # L1: captions taken as words -- a photo's plain plate, an image file's
    # "Vehicle Plate:" line.
    "photo_caption_plate": ("TST 1305", POLE, {}, [
        ("tap", 0, "y"), ("photo", "WXY 5678"), ("confirm",)]),
    "file_caption_plate": ("TST 1310", POLE, {}, [
        ("tap", 0, "y"), ("file", "Vehicle Plate: TST 5235"), ("confirm",)]),
    # L3: Fix set the photos' plate, then words move away from it.
    "fix_to_photos_then_words": ("TST 1303", POLE, {}, [
        ("tap", 0, "f"), ("text", "WXY 1234"), ("words", "sorry, plate salah, should be TST 4303"),
        ("confirm",)]),
    # Words back to the photos' plate, then a new photo read differently.
    "words_to_photos_then_misread": ("TST 1306", POLE, {}, [
        ("tap", 0, "y"), ("words", "sorry, plate salah, should be WXY 1234"),
        ("ai", {"photo_plate": "WXY 1284", "read": "photos"}), ("photo", None), ("confirm",)]),
    # L2: the question open, words with a plate, then a typed "yes".
    "open_words_then_yes": ("TST 1304", POLE, {}, [
        ("words", "sorry, plate salah, should be TST 4304"), ("text", "yes"), ("confirm",)]),
}


def _buttons(markup) -> list:
    return [[[b.text, b.callback_data] for b in row] for row in markup.inline_keyboard] if markup else []


class Tokens:
    """A chat's tokens (a question's round, in its buttons) as T1, T2, ... in
    the order they first show: secrets.token_hex differs on every run."""

    def __init__(self):
        self.seen: dict[str, str] = {}

    def name(self, token: str) -> str:
        if not token:
            return token
        return self.seen.setdefault(token, f"T{len(self.seen) + 1}")

    def text(self, value):
        if isinstance(value, str):
            value = re.sub(r"(?<=:)[0-9a-f]{8}(?=:)", lambda m: self.name(m.group(0)), value)
            return re.sub(r"/reports/[0-9A-Za-z_-]+", "/reports/<ID>", value)
        if isinstance(value, list):
            return [self.text(v) for v in value]
        if isinstance(value, dict):
            return {k: self.text(v) for k, v in value.items()}
        return value


def snapshot(tokens: Tokens) -> dict | None:
    s = session()
    if s is None or s.draft is None:
        return None
    c = s.plate_check
    vehicle = s.draft.vehicle_info
    return {"stage": s.stage.name, "vehicle_plate": s.vehicle_plate,
            "draft_plate": vehicle.plate_number if vehicle else None, "draft_check": s.draft.plate_check,
            "reads": sorted(c.reads), "given": sorted(c.given), "asked": sorted(c.asked),
            "confirmed": sorted(c.confirmed), "round": tokens.name(c.round), "asked_for": c.asked_for,
            "asked_plate": c.asked_plate, "asked_in": list(c.asked_in) if c.asked_in else None, "answer": c.answer,
            "latest": c.latest, "fix_waiting": c.fix_waiting, "fix_reminded": c.fix_reminded}


def plate_questions(sent: list) -> list:
    """The plate questions among messages (text, buttons) sent: their
    buttons' data, [yes, fix]."""
    return [[b[1] for row in buttons for b in row] for said, buttons in sent if said.startswith("The number plate in")]


async def run_chat(name: str) -> dict:
    """The chat, step by step: per step what the bot sent, edited and
    toasted, what the AI was sent, and the plate check after it; and what
    was filed."""
    plate, story, ai, steps = CHATS[name]
    state.reset_session(str(CHAT))
    AI.update(photo_plate="WXY 1234", read="told")
    AI.update(ai)
    READS.clear()
    tokens, out, done = Tokens(), Outbox(), len(filed())
    record: list = []
    asked: list = []  # every plate question's [yes, fix], in order

    async def step(label, run) -> None:
        sent, edits, summary_edits, toasts, reads = (len(out.markups), len(out.edits), len(out.summary_edits),
                                                     len(out.toasts), len(READS))
        await run()
        if session() is not None:
            CAPTION_NOTES.append(set(getattr(session(), "caption_edits", None) or ()))
        new = [[said, _buttons(markup)] for said, markup in out.markups[sent:]]
        asked.extend(plate_questions(new))
        record.append(tokens.text({
            "step": label, "sent": new,
            "edits": [[said, _buttons(markup)] for said, markup in out.edits[edits:]],
            "summary_edits": [[at, said, _buttons(markup)] for at, said, markup in out.summary_edits[summary_edits:]],
            "toasts": out.toasts[toasts:], "reads": READS[reads:], "state": snapshot(tokens)}))

    async def first() -> None:
        for _ in range(3):
            await send_photo(out)
        await send_text(out, template(plate, story))

    await step(["first draft", plate], first)
    for item in steps:
        kind = item[0]
        if kind in ("text", "words"):
            await step(list(item), lambda words=item[1]: send_text(out, words))
        elif kind == "photo":
            await step(list(item), lambda caption=item[1]: send_photo(out, caption))
        elif kind == "file":
            await step(list(item), lambda caption=item[1]: send_file(out, caption))
        elif kind == "ai":
            AI.update(item[1])
            record.append({"step": list(item), "skipped": True})
        elif kind == "tap":
            data = asked[item[1]][0 if item[2] == "y" else 1]
            await step(list(item), lambda data=data: send_tap(out, data))
        elif kind == "yes_if_asked":
            new = plate_questions(record[-1]["sent"])
            if new:
                await step(list(item), lambda data=asked[-1][0]: send_tap(out, data))
            else:
                record.append({"step": list(item), "skipped": True})
        elif kind == "confirm":
            await step(list(item), lambda: send_text(out, "confirm"))
    cases = filed()[done:]
    return {"steps": record, "filed": [{"plate": (data.get("vehicle_info") or {}).get("plate_number"),
                                        "plate_check": data.get("plate_check"),
                                        "line": renderer.plate_check_line(data)} for data in cases]}


def switches(f4: str):
    """The trial's switches (staging, 23 Dec 2026): M4 on, F6 on and F5 off as
    in production; F4 as given."""
    return mock.patch.multiple(flow.settings, telegram_plate_check="on", telegram_plate_from_words=f4,
                               telegram_keep_unnamed_parts="on", telegram_story_clean="off")


async def transcripts(f4: str) -> dict:
    with switches(f4):
        return {name: await run_chat(name) for name in CHATS}


# --- the checks -------------------------------------------------------------------

def _steps(chat: dict, kind: str) -> list:
    return [s for s in chat["steps"] if s["step"][0] == kind]


def _questions_in(steps: list) -> int:
    return sum(len(plate_questions(s.get("sent") or [])) for s in steps)


def _first_words(name: str) -> int:
    """The index (in a chat's record) of its first step whose words give a
    plate: master and this branch differ only from there, F4 on (the whole
    chat when none does)."""
    steps = CHATS[name][3]
    return 1 + next((i for i, item in enumerate(steps) if item[0] == "words"), len(steps))


def _plate_changes(chat: dict) -> list:
    """A chat's steps whose words gave the reporter a new plate."""
    found, last = [], None
    for step in chat["steps"]:
        now = step.get("state")
        if now is None:
            continue
        if step["step"][0] == "words" and now["vehicle_plate"] != last:
            found.append(step)
        last = now["vehicle_plate"]
    return found


def _without_ids(steps: list) -> list:
    """Steps without Telegram's message ids (the question's asked_in, a
    summary edit's id): one more message sent moves every later id."""
    def plain(step):
        if step.get("skipped"):
            return step
        state_ = step["state"] and {k: v for k, v in step["state"].items() if k != "asked_in"}
        return {**step, "state": state_, "summary_edits": [edit[1:] for edit in step["summary_edits"]]}
    return [plain(step) for step in steps]


def _without_plate_set(chat: dict) -> list:
    """A chat's steps without the "Plate set to" line the steps whose words
    give a plate now have (review of #139 L2), and without message ids (the
    line moves them): master's, if nothing else changed."""
    return _without_ids([{**s, "sent": [m for m in s["sent"] if not m[0].startswith("Plate set to: ")]}
                         if s["step"][0] == "words" else s for s in chat["steps"]])


async def check_off(golden: dict) -> None:
    print("1. F4 off (production): every chat as master 2fe68d9 had it, byte for byte; the new code never runs")
    ran: list = []

    def never(name):
        def run(*_args, **_kw):
            ran.append(name)
            raise AssertionError(f"{name} ran with F4 off")
        return run

    CAPTION_NOTES.clear()
    with mock.patch.object(flow, "words_plate_taken", never("words_plate_taken")), \
            mock.patch.object(flow, "_words_answer", never("_words_answer")), \
            mock.patch.object(tg, "words_plate_taken", never("tg.words_plate_taken")):
        today = await transcripts("off")
    for name in CHATS:
        same = today[name] == golden["off"][name]
        detail = None
        if not same:
            mine, theirs = today[name]["steps"], golden["off"][name]["steps"]
            at = next((i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs)))
            detail = (at, mine[at] if at < len(mine) else None, theirs[at] if at < len(theirs) else None,
                      today[name]["filed"], golden["off"][name]["filed"])
        check(same, f"{name}: the same messages, buttons, edits, AI input, plate check and filing as master", detail)
    check(ran == [] and CAPTION_NOTES and all(notes == set() for notes in CAPTION_NOTES),
          "...and the new code (words_plate_taken, _words_answer, the captions noted) never ran", ran)


async def check_on(golden: dict) -> None:
    print("2-13. F4 on: a plate the reporter's typed words give, after the plate question, counts as asked")
    today = await transcripts("on")
    master = golden["on"]
    confirmed = renderer.PLATE_CHECK_LINE + renderer.PLATE_CHECK_CONFIRMED
    for name in CHATS:
        chat, then = today[name], master[name]
        cut = _first_words(name)
        check(chat["steps"][:cut] == then["steps"][:cut],
              f"{name}: up to the first words with a plate, every step as master (F4 on)",
              next(((i, a, b) for i, (a, b) in enumerate(zip(chat["steps"][:cut], then["steps"][:cut])) if a != b),
                   None))
        check(chat["filed"] == then["filed"] and len(chat["filed"]) == 1,
              f"{name}: filed with the plate check master files (its extra question, if the chat answers it, "
              "answered Yes)", (chat["filed"], then["filed"]))
        changed = _plate_changes(chat)
        said = [[m[0] for m in s["sent"]] for s in changed]
        check(changed and all(
            texts.count(tg.PLATE_SET.format(plate=s["state"]["vehicle_plate"])) == 1
            and texts.index(tg.PLATE_SET.format(plate=s["state"]["vehicle_plate"])) + 1
            == next(i for i, t in enumerate(texts) if t.startswith("👤 Filing as"))
            and texts[0].startswith("✍️ Updating the draft") for s, texts in zip(changed, said))
              if any(item[0] == "words" for item in CHATS[name][3]) else not changed,
              f"{name}: each plate F4 takes from typed words says 'Plate set to: <plate>' (the Fix path's line) "
              "just before the new draft (review of #139 L2)", said)
        check(all(sum(m[0].startswith("Plate set to: ") for m in s.get("sent") or [])
                  == sum(m[0].startswith("Plate set to: ") for m in t.get("sent") or [])
                  for s, t in zip(chat["steps"], then["steps"]) if s["step"][0] != "words"),
              f"{name}: no other step says 'Plate set to' unless master did (the Fix path's own)")
    # Review of #139: master's chat, step for step, but for the line.
    for name in ("ai_only_after_lorry", "ai_only_check_plate", "photo_caption_plate", "file_caption_plate",
                 "fix_to_photos_then_words", "words_to_photos_then_misread"):
        mine, then = _without_plate_set(today[name]), _without_ids(master[name]["steps"])
        check(mine == then, f"{name}: every step as master (F4 on), but for the 'Plate set to' line (and the "
              "message ids it moves)", next(((i, a, b) for i, (a, b) in enumerate(zip(mine, then)) if a != b), None))

    def words_steps(name):
        return [s for s in today[name]["steps"] if s["step"][0] == "words"]

    # 2. The trial's T1.
    chat = today["yes_then_words"]
    first_words, later_words = words_steps("yes_then_words")
    check(first_words["state"]["draft_plate"] == "TST 4231" == first_words["state"]["vehicle_plate"]
          and not plate_questions(first_words["sent"])
          and first_words["state"]["draft_check"] == {"plate": "TST 4231", "confirmed": True},
          "Yes, then 'sorry, plate salah, should be TST 4231': TST 4231, no second question, the check confirmed",
          first_words)
    check(_questions_in(_steps(master["yes_then_words"], "words")) == 2,
          "...(master asked about TST 4231 and TST 6231 again: the trial's miss)",
          _questions_in(_steps(master["yes_then_words"], "words")))
    taps = [s for s in chat["steps"] if s["step"][0] == "tap"][1:]
    check(len(taps) == 2 and all(s["sent"] == [[tg.PLATE_STALE, []]] and not s["edits"] for s in taps)
          and all(s["state"] == first_words["state"] for s in taps),
          "...the old question's Yes and Fix, tapped then: 'That question is out of date', nothing changed",
          [s["sent"] for s in taps])
    other = next(s for s in chat["steps"] if s["step"] == ["text", "the other car's plate is WXY 5678"])
    check(other["state"]["draft_plate"] == "TST 4231" and not plate_questions(other["sent"]),
          "...'the other car's plate is WXY 5678': the plate stays TST 4231, nothing asked", other["state"])
    check(later_words["state"]["draft_plate"] == "TST 6231" and not plate_questions(later_words["sent"])
          and later_words["state"]["draft_check"] == {"plate": "TST 6231", "confirmed": True},
          "...a later 'plate salah lagi, should be TST 6231': taken, still no question", later_words)
    check(_questions_in(chat["steps"]) == 1 and chat["filed"][0]["plate_check"] == {"plate": "TST 6231",
                                                                                   "confirmed": True}
          and chat["filed"][0]["line"] == confirmed,
          "...one plate question in the whole chat; filed {TST 6231, confirmed}, the PDF line '(reporter confirmed "
          "the plate given)'", chat["filed"])
    chat = today["yes_then_words_photo_read"]
    (words,) = words_steps("yes_then_words_photo_read")
    check(words["state"]["draft_plate"] == "TST 4239" and _questions_in(chat["steps"]) == 1
          and chat["filed"][0]["plate_check"] == {"plate": "TST 4239", "confirmed": True},
          "...the same, the AI reading the photos' plate on every redraft: no second question", chat["filed"])

    # 3. The trial's T2.
    chat = today["yes_then_plate_alone"]
    (words,) = words_steps("yes_then_plate_alone")
    stale = [s for s in chat["steps"] if s["step"][0] == "tap"][1]
    check(words["state"]["draft_plate"] == "TST 2232" and not plate_questions(words["sent"])
          and _questions_in(chat["steps"]) == 1 and stale["sent"] == [[tg.PLATE_STALE, []]]
          and chat["filed"][0]["plate_check"] == {"plate": "TST 2232", "confirmed": True},
          "Yes, then 'TST 2232' alone: TST 2232, no second question; the old Yes out of date; filed confirmed",
          (words["state"], chat["filed"]))

    # 4. The question left open.
    chat = today["open_then_words"]
    (words,) = words_steps("open_then_words")
    taps = [s for s in chat["steps"] if s["step"][0] == "tap"]
    check(words["state"]["draft_plate"] == "TST 4233" and not plate_questions(words["sent"])
          and _questions_in(chat["steps"]) == 1 and all(s["sent"] == [[tg.PLATE_STALE, []]] for s in taps)
          and chat["filed"][0]["plate_check"] == {"plate": "TST 4233", "confirmed": True},
          "the question left open, then words with a plate: no second question; its buttons out of date; filed "
          "confirmed", (words["state"], [s["sent"] for s in taps], chat["filed"]))

    # 5. Fix, a caption, new photos: as master (checked above, step for step
    # up to the words); after the words, as master too where nothing came
    # from words.
    chat = today["fix_then_words"]
    fixed = next(s for s in chat["steps"] if s["step"] == ["text", "should be TST 2234"])
    (words,) = words_steps("fix_then_words")
    check(tg.PLATE_SET.format(plate="TST 2234") in [said for said, _ in fixed["sent"]]
          and not plate_questions(fixed["sent"]) and words["state"]["draft_plate"] == "TST 7234"
          and not plate_questions(words["sent"]) and _questions_in(chat["steps"]) == 1,
          "Fix, then 'should be TST 2234': 'Plate set to', no question (as master); then words with TST 7234: none",
          (fixed["sent"], words["state"]))
    chat = today["caption_then_words"]
    captions = _steps(chat, "photo")
    (words,) = words_steps("caption_then_words")
    later, then = captions[1], _steps(master["caption_then_words"], "photo")[1]
    check(len(plate_questions(captions[0]["sent"])) == 1 and not plate_questions(words["sent"])
          and len(plate_questions(later["sent"])) == 1,
          "a caption 'Vehicle Plate: TST 8235': asked, as master; then words with a plate: none; then a caption "
          "'Vehicle Plate: TST 5235': asked", [plate_questions(s["sent"]) for s in captions])
    check([said for said, _ in later["sent"]] == [said for said, _ in then["sent"]]
          and later["state"]["draft_check"] == then["state"]["draft_check"] == {"plate": "TST 5235",
                                                                              "confirmed": False},
          "...the caption after the words: the same messages and check as master's", (later["sent"], then["sent"]))
    chat = today["photos_then_words"]
    photos = _steps(chat, "photo")
    (words,) = words_steps("photos_then_words")
    check(not any(plate_questions(s["sent"]) for s in photos) and not plate_questions(words["sent"])
          and photos[1]["state"]["draft_check"] == {"plate": "TST 4236", "confirmed": True}
          and _questions_in(chat["steps"]) == 1,
          "new photos before and after words with a plate: nothing asked, the check stays", photos[1]["state"])

    # 6. No question yet.
    chat = today["no_question_first"]
    first_words, later_words = words_steps("no_question_first")
    check(len(plate_questions(first_words["sent"])) == 1
          and first_words["state"]["draft_check"] == {"plate": "TST 4237", "confirmed": False}
          and not plate_questions(later_words["sent"])
          and later_words["state"]["draft_check"] == {"plate": "TST 6237", "confirmed": True}
          and _questions_in(chat["steps"]) == 1,
          "no question yet, then words with another plate: asked once (the case's one question, as master); a "
          "later plate in words: not asked again, confirmed", (first_words["state"], later_words["state"]))

    # 7. The AI picking it out itself.
    chat = today["ai_reads_words"]
    (words,) = words_steps("ai_reads_words")
    check(words["state"]["draft_plate"] == "TST 4238" and words["reads"][-1][2].endswith("TST 4238")
          and not plate_questions(words["sent"]) and _questions_in(chat["steps"]) == 1
          and chat["filed"][0]["plate_check"] == {"plate": "TST 4238", "confirmed": True},
          "the AI picking 'the plate is actually TST 4238' out of the words: no second question, filed confirmed",
          (words["state"], chat["filed"]))
    check(_questions_in(_steps(master["ai_reads_words"], "words")) == 1,
          "...(master asked about it again)", _questions_in(_steps(master["ai_reads_words"], "words")))

    # 9. Review of #139 M1: a plate only the AI took from the words.
    for name, words in (("ai_only_after_lorry", "WXY 5678 plate"), ("ai_only_check_plate", "check plate WXY 5678")):
        chat = today[name]
        (step,) = [s for s in chat["steps"] if s["step"] == ["text", words]]
        check(step["state"]["vehicle_plate"] == "WXY 5678" and len(plate_questions(step["sent"])) == 1
              and not any(m[0].startswith("Plate set to") for m in step["sent"])
              and chat["filed"][0]["plate_check"] == {"plate": "WXY 5678", "confirmed": False}
              and chat["filed"][0]["line"] == renderer.PLATE_CHECK_LINE,
              f"{words!r} (F4 turns it down), the AI taking WXY 5678 as the car's: asked about, no 'Plate set to', "
              "filed unconfirmed -- the PDF line never says the reporter confirmed it", (step["sent"], chat["filed"]))

    # 10. L1: captions.
    for name, kind in (("photo_caption_plate", "photo"), ("file_caption_plate", "file")):
        chat = today[name]
        (step,) = _steps(chat, kind)
        check(len(plate_questions(step["sent"])) == 1 and not any(m[0].startswith("Plate set to") for m in step["sent"])
              and chat["filed"][0]["plate_check"]["confirmed"] is False,
              f"{name}: {step['step'][1]!r} as a {kind}'s caption -- asked about, filed unconfirmed (a caption is "
              "never the reporter's typed answer)", (step["sent"], chat["filed"]))

    # 11. L3: the photos' plate before the words.
    chat = today["fix_to_photos_then_words"]
    (words,) = words_steps("fix_to_photos_then_words")
    check(words["state"]["draft_plate"] == "TST 4303" and len(plate_questions(words["sent"])) == 1
          and chat["filed"][0]["plate_check"] == {"plate": "TST 4303", "confirmed": False},
          "Fix set the photos' plate (WXY 1234), then words with TST 4303: asked about, filed unconfirmed (the "
          "reporter had agreed with the photos)", (words["state"], chat["filed"]))
    chat = today["words_to_photos_then_misread"]
    (photo,) = _steps(chat, "photo")
    check(len(plate_questions(photo["sent"])) == 1 and chat["filed"][0]["plate_check"] == {"plate": "WXY 1234",
                                                                                       "confirmed": False},
          "words back to the photos' plate (no check), then a new photo read differently: asked about, filed "
          "unconfirmed", (photo["state"], chat["filed"]))

    # 12. L2: "yes" after the line.
    chat = today["open_words_then_yes"]
    (words,) = words_steps("open_words_then_yes")
    yes = next(s for s in chat["steps"] if s["step"] == ["text", "yes"])
    then = next(s for s in master["open_words_then_yes"]["steps"] if s["step"] == ["text", "yes"])
    check(tg.PLATE_SET.format(plate="TST 4304") in [m[0] for m in words["sent"]] and not plate_questions(words["sent"])
          and any(m[0].startswith("✅ Report saved") for m in yes["sent"])
          and chat["filed"][0]["plate_check"] == {"plate": "TST 4304", "confirmed": True}
          and not any(m[0].startswith("✅ Report saved") for m in then["sent"]),
          "the question open, 'sorry, plate salah, should be TST 4304': 'Plate set to: TST 4304', no question; a "
          "typed 'yes' then files (as after the Fix path's line; master's 'yes' answered its second question)",
          ([m[0][:40] for m in words["sent"]], [m[0][:40] for m in yes["sent"]]))

    # 13. Review round 2 (R2-L1): the "Plate set to" line failing to send (a
    # network error, both tries) costs only that line: the summary and the
    # rest of the chat go out as when it is sent, and the case files the same.
    real_reply = FakeMessage.reply_text

    async def flaky_reply(self, text, **kw):
        if text.startswith("Plate set to: "):
            raise NetworkError("fake Telegram: not sent")
        return await real_reply(self, text, **kw)

    with mock.patch.object(FakeMessage, "reply_text", flaky_reply), switches("on"):
        lost = await run_chat("open_words_then_yes")
    (lost_words,) = [s for s in lost["steps"] if s["step"][0] == "words"]
    check(not any(m[0].startswith("Plate set to: ") for m in lost_words["sent"]) and lost_words["sent"]
          and _without_plate_set(lost) == _without_plate_set(chat) and lost["filed"] == chat["filed"],
          "the 'Plate set to' line not sent (a network error, twice): the summary and the rest of the chat as when "
          "it is sent; filed the same", [m[0][:40] for m in lost_words["sent"]])


def make_person() -> None:
    db = SessionLocal()
    try:
        user = User(email="f4.asked.tester@example.com", username="f4askedtester", name="F4 Asked Tester",
                    role="user", password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(CHAT), user_id=user.id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


def golden_text(data: dict) -> str:
    """The fixture's form: JSON, a chat's steps one per line, so a diff
    names the step that changed."""
    lines = ["{"]
    for m, (mode, chats) in enumerate(data.items()):
        lines.append(f" {json.dumps(mode)}: {{")
        for c, (name, chat) in enumerate(chats.items()):
            lines.append(f'  {json.dumps(name)}: {{"steps": [')
            lines.append(",\n".join("   " + json.dumps(step, ensure_ascii=False) for step in chat["steps"]))
            lines.append(f'  ], "filed": {json.dumps(chat["filed"], ensure_ascii=False)}}}'
                         + ("," if c < len(chats) - 1 else ""))
        lines.append(" }" + ("," if m < len(data) - 1 else ""))
    lines.append("}")
    return "\n".join(lines) + "\n"


def patched():
    return [mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6),
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(flow, "draft_report", fake_gemini),
            mock.patch.object(tg, "render_pdf", fake_render_pdf)]


async def run_all(print_golden: bool) -> None:
    patches = patched()
    for patch in patches:
        patch.start()
    try:
        if print_golden:
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
            sys.stdout.write(golden_text({"off": await transcripts("off"), "on": await transcripts("on")}))
            return
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        await check_off(golden)
        await check_on(golden)
    finally:
        for patch in reversed(patches):
            patch.stop()


def main() -> int:
    init_db()
    make_person()
    logging.getLogger("app").setLevel(logging.CRITICAL)
    print_golden = "--print-golden" in sys.argv[1:]
    asyncio.run(run_all(print_golden))
    if print_golden:
        return 0
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL F4 PLATE-ASKED CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
