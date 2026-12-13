"""Full detection for staff Telegram reports with the chat flow kept
(settings.telegram_chat_full_detection; plans/2026-12-11-telegram-full-in-
chat.md; app/intake/telegram_bridge.py "a chat-owned draft" and
channels/telegram._chat_full_draft).

    python scripts/test_telegram_full_chat.py

Off (the default): the chat drafts and files exactly as before, and none
of the new path runs. On: a staff report's photos and words become an
intake draft that the website's pipeline reads (sort, main read, second
look with the linked parts) -- one line saying so, then the draft in the
chat for Confirm with how many suggestions wait on the website and an
[Open in Carlink] button to tick them. The wait is in the background: the
chat answers "still reading" meanwhile, and /cancel drops it at once. An
album, or photos or image files sent one by one, during review make ONE
more full reading -- one per report, none on a low day allowance: past
that a light read takes them, said why. Typed words are made as the light
path makes them, laid over the draft field by field (only what the words
are about; never a part off the list; never over a website edit, also one
made during the call), and survive a later reading; a side, insurer or
car-type tap is applied with no AI call. Confirm files the case as the
wizard does -- never a draft the person hasn't seen as it stands -- its
suggestions kept for the website's "tick to add" panel. A reading that
fails or takes too long gives the light read instead (said in the logs
only), and its draft is deleted at once. A restart lets go of the drafts
the chats held (they never count toward the draft caps). Public reports
keep their own path.

Offline: fake Telegram updates and downloads; Gemini is the fake
interactions client (as scripts/test_telegram_full.py); a temporary
database and storage folder; no PDF render. Made-up plates only.
"""
import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(Path(__file__).resolve().parent))
_tmp = tempfile.mkdtemp(prefix="telegram-full-chat-test-")
for _var in ("GEMINI_API_KEYS", "GOOGLE_API_KEY", "TELEGRAM_PDF_IN_CHAT", "TELEGRAM_FULL_DETECTION",
             "TELEGRAM_CHAT_FULL_DETECTION", "CARLINK_STACK", "INTAKE_LINKS", "INTAKE_USER_FIELDS"):
    os.environ.pop(_var, None)
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake-company-key"
TOKEN = fake_telegram_token("123456", "fake-token-for-full-chat-tests")
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"

from PIL import Image  # noqa: E402

import app.ai.structured as structured  # noqa: E402

# --- the fake Gemini (create(**settings), as test_telegram_full.py) -----------

CALLS = {"sort": 0, "read": 0, "light": 0, "zone": 0, "link": 0, "check": 0, "fail": None, "gate": None}
# The light path's drafting call says what the reporter already gave
# (extraction._build_input's known facts: every report here states the
# damaged side, so every light call has it); the pipeline's read never
# does. The failures and the gate are for the chain's calls only.
LIGHT_MARK = "Already established by the reporter"


class FakeInteractions:
    def __init__(self, key):
        self.key = key

    def create(self, *, model, system_instruction, input, response_format, timeout, **settings):
        text = "\n".join(p["text"] for p in input if p.get("type") == "text")
        light = LIGHT_MARK in text
        if not light:
            gate = CALLS["gate"]
            if gate is not None:
                assert gate.wait(30), "the test never let the reading go on"
            if CALLS["fail"]:
                raise RuntimeError(CALLS["fail"])
        labels = [m.group(1) for part in input if part.get("type") == "text"
                  for m in [re.match(r"Photo (P\d+):", part["text"])] if m]
        props = response_format["schema"].get("properties", {})
        if "photos" in props:
            CALLS["sort"] += 1
            out = [{"label": label, "kind": "damage", "angle": None, "area": "rear", "quality": "good",
                    "shows_damage": True, "part": "Rear Bumper", "note": f"photo {label}"} for label in labels]
            return SimpleNamespace(output_text=json.dumps({"batch_sides": None, "photos": out}))
        # Production's settings (check_production_settings): the zone
        # reads, the linked parts' check and the re-check, each answering
        # "nothing more".
        if "zone_side_seen" in props:
            CALLS["zone"] += 1
            return SimpleNamespace(output_text=json.dumps(
                {"zone_side_seen": "unclear", "damage": [], "checked_intact": []}))
        if "answers" in props:
            CALLS["link"] += 1
            refs = re.findall(r"^- (C\d+):", input[0]["text"], re.M)
            return SimpleNamespace(output_text=json.dumps({"answers": [
                {"id": ref, "cue": "cannot_see", "verdict": "cannot_tell", "photo": None, "box_2d": None,
                 "reason": "Not visible."} for ref in refs]}))
        if "findings" in props:
            CALLS["check"] += 1
            refs = props["findings"]["items"]["properties"]["ref"].get("enum") or []
            return SimpleNamespace(output_text=json.dumps(
                {"findings": [{"ref": r, "damaged": "unsure", "reason": "?"} for r in refs]}))
        CALLS["light" if light else "read"] += 1
        parts = [("Rear Bumper", "Severe", "Crumpled"), ("Boot Lid", "Moderate", None)]
        if not light and "six parts" in text:
            # A chain list with parts whose side it couldn't tell (H1).
            parts += [("Tail Lamp (side undetermined)", "Moderate", None), ("Wheel (side undetermined)", "Minor", None),
                      ("Door (side undetermined)", "Minor", None),
                      ("Quarter Panel (side undetermined)", "Moderate", None)]
        draft = {
            "description": "The insured car was hit at the rear.",
            "category": ["Vehicle Collision or Damage"],
            "damaged_parts": [p for p, _, _ in parts],
            "damage_summary": [
                {"part": p, "severity": sev, "damage_type": "Dent", **({"condition": cond} if cond else {}),
                 "photo_reference": (labels[0] if i == 0 else labels[-1]) if labels else None,
                 **({"ai_confidence": "High"} if i == 0 else {})}
                for i, (p, sev, cond) in enumerate(parts)
            ],
            "vehicle_info": {"make": "Honda", "model": "Vezel", "plate_number": "SNA1234B"},
        }
        if light:
            # The light read's own facts: a place it reads, its own words and
            # make (review M3: never over the chain's unless the person's
            # words are about them), and a corrected time when the
            # reporter's words correct it; an established plate kept
            # "exactly as-is", as its prompt says.
            draft["location"] = "Place the light read saw"
            draft["description"] = "Light read words."
            draft["vehicle_info"]["make"] = "Lightmake"
            if "17:30" in text:
                draft["incident_datetime"] = "3 Nov 2026 17:30"
            plate = re.search(r"- vehicle plate: (\S+)", text)
            if plate:
                draft["vehicle_info"]["plate_number"] = plate.group(1)
        return SimpleNamespace(output_text=json.dumps(draft))


structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions(key))
structured.acquire = lambda key=None: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

from fastapi.testclient import TestClient  # noqa: E402

import app.api.intake as api_intake  # noqa: E402
import app.api.main as api_main  # noqa: E402
import app.channels.telegram as tg  # noqa: E402
from app.ai import profile, runs  # noqa: E402
from app.api import limits  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session, utc_now  # noqa: E402
from app import config  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import state  # noqa: E402
from app.conversation.flow import TEMPLATE_PROMPT, DraftResult  # noqa: E402
from app.conversation.state import Stage  # noqa: E402
from app.intake import telegram_bridge as bridge  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AiRun, AuditEntry, ChatLink, IntakePhoto, IntakeSession, Report, User  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402

BASE = "https://carlink.test"
ANN_TG, BEN_TG, CAL_TG, DOT_TG, URI_TG, EVE_TG, GUS_TG = 3001, 3002, 3003, 3004, 3005, 3006, 3007
HAL_TG, IVY_TG, JON_TG, KIM_TG, LEE_TG, MAX_TG, NED_TG, OLA_TG, PAM_TG = range(3008, 3017)
QUI_TG, RAY_TG, SAL_TG = range(3017, 3020)
STRANGER = 7777
P = SimpleNamespace()
REAL_BUILD_DRAFT = tg.build_draft
LIGHT_CALLS: list = []

TEMPLATE_REPLY = (
    "Vehicle Plate: SKA1234X\n"
    "Requested by (insurer / company): Acme Insurance\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: XYZ Auto\n"
    "Date/time of accident: 3 Nov 2026 16:45\n"
    "Damaged Side (Left / Right / Front / Rear): Rear\n"
    "What happened: Rear-ended at a junction"
)
SIX_PARTS_REPLY = TEMPLATE_REPLY.replace("Rear-ended at a junction", "Rear-ended at a junction, six parts")
PROGRESS_3 = "🔎 Reading 3 photos with the full check… about 2–3 min. I'll send the draft here."


def ok(label: str) -> None:
    print(f"    ok   {label}")


def counting_build_draft(*a, **kw):
    LIGHT_CALLS.append(a[0] if a else kw.get("description"))
    return REAL_BUILD_DRAFT(*a, **kw)


# --- people ---------------------------------------------------------------------

def make_user(name: str, username: str, **ticks) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{username}@example.com", username=username, name=name, role="user", password_hash="!",
                    **ticks)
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


def make_people() -> None:
    P.ann = make_user("Ann Lim", "ann", ai_company_key_allowed=True)
    P.ben = make_user("Ben Tan", "ben", ai_company_key_allowed=True)
    P.cal = make_user("Cal Ong", "cal", ai_company_key_allowed=True)
    P.dot = make_user("Dot Lee", "dot", ai_company_key_allowed=True)
    P.uri = make_user("Uri Goh", "uri", ai_company_key_allowed=True)
    P.eve = make_user("Eve Koh", "eve", ai_company_key_allowed=True)
    P.gus = make_user("Gus Ho", "gus", ai_company_key_allowed=True)
    for user_id, tg_id in ((P.ann, ANN_TG), (P.ben, BEN_TG), (P.cal, CAL_TG), (P.dot, DOT_TG), (P.uri, URI_TG),
                           (P.eve, EVE_TG), (P.gus, GUS_TG)):
        link_tg(user_id, tg_id)
    for name, tg_id in (("hal", HAL_TG), ("ivy", IVY_TG), ("jon", JON_TG), ("kim", KIM_TG), ("lee", LEE_TG),
                        ("max", MAX_TG), ("ned", NED_TG), ("ola", OLA_TG), ("pam", PAM_TG), ("qui", QUI_TG),
                        ("ray", RAY_TG), ("sal", SAL_TG)):
        setattr(P, name, make_user(f"{name.title()} Test", name, ai_company_key_allowed=True))
        link_tg(getattr(P, name), tg_id)


def client_for(user_id: str) -> TestClient:
    """The website, signed in as that person (their own session cookie)."""
    client = TestClient(api_main.app)
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user_id))
        db.commit()
    finally:
        db.close()
    client.cookies.set(SESSION_COOKIE, token)
    return client


# --- fake Telegram (as scripts/test_telegram_full.py) ---------------------------

class Outbox:
    def __init__(self):
        self.texts: list[str] = []
        self.kw: list[dict] = []


_shade = [0]


class FakeFile:
    async def download_to_drive(self, path):
        _shade[0] += 1  # a different picture each time
        Image.new("RGB", (64, 48), ((_shade[0] * 37) % 256, (_shade[0] * 91) % 256, 120)).save(path, "JPEG")


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeDocument(FakePhoto):
    """An image sent as a file (handle_document)."""
    mime_type = "image/jpeg"
    file_name = "photo.jpg"


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, caption=None, photo=False, media_group_id=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto()] if photo else []
        self.document = None
        self.forward_origin = None
        self.media_group_id = media_group_id

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.texts.append(text)
        self.outbox.kw.append(kw)


def message_update(chat_id: int, outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=chat_id, username=f"tg{chat_id}", full_name=f"Phone {chat_id}",
                                       first_name="P"),
        effective_chat=SimpleNamespace(id=chat_id, type="private"),
        effective_message=msg,
        message=msg,
        callback_query=None,
    )


async def send_photo(chat_id: int, out: Outbox, album: str | None = None) -> None:
    await tg.handle_photo(message_update(chat_id, out, photo=True, media_group_id=album), None)


async def send_file(chat_id: int, out: Outbox) -> None:
    update = message_update(chat_id, out)
    update.message.document = FakeDocument()
    await tg.handle_document(update, None)


async def send_text(chat_id: int, out: Outbox, text: str) -> None:
    await tg.handle_text(message_update(chat_id, out, text=text), None)


async def tap(chat_id: int, out: Outbox, data: str) -> None:
    await tg.handle_callback(SimpleNamespace(
        effective_user=SimpleNamespace(id=chat_id, username=f"tg{chat_id}", full_name="Phone", first_name="P"),
        effective_chat=SimpleNamespace(id=chat_id, type="private"),
        effective_message=None, message=None,
        callback_query=SimpleNamespace(data=data, message=FakeMessage(out), answer=mock.AsyncMock()),
    ), None)


async def cancel(chat_id: int, out: Outbox) -> None:
    await tg.cancel_command(message_update(chat_id, out, text="/cancel"), None)


async def hand_over(chat_id: int, out: Outbox, photos: int = 3, text: str = TEMPLATE_REPLY, wait: bool = True) -> None:
    """Photos and the template's answers; wait: until the reading has
    answered (it does in the background)."""
    for _ in range(photos):
        await send_photo(chat_id, out)
    await send_text(chat_id, out, text)
    if wait:
        await settle()


async def settle(timeout: float = 30) -> None:
    """Until nothing of the chat's runs in the background: readings'
    watchers (and what they start), let-gos, album replies."""
    end = time.monotonic() + timeout
    while True:
        pending = [t for t in list(tg._watchers) if not t.done()]
        pending += [s.album_ack for s in list(state._sessions.values())
                    if getattr(s, "album_ack", None) is not None and not s.album_ack.done()]
        if not pending:
            return
        assert time.monotonic() < end, "timed out waiting for the chat's background work"
        await asyncio.wait(pending, timeout=max(0.01, end - time.monotonic()))


async def until(check, timeout: float = 30) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out waiting"
        await asyncio.sleep(0.01)


async def watchers_done(timeout: float = 30) -> None:
    if tg._watchers:
        await asyncio.wait_for(asyncio.gather(*list(tg._watchers)), timeout)


async def fast_album_wait() -> None:
    await asyncio.sleep(0.05)


def drafts_of(user_id: str) -> list[Report]:
    db = SessionLocal()
    try:
        return db.query(Report).filter(Report.owner_id == user_id, Report.status == "intake").all()
    finally:
        db.close()


def cases_of(user_id: str) -> list[Report]:
    db = SessionLocal()
    try:
        return db.query(Report).filter(Report.owner_id == user_id, Report.status == "confirmed").all()
    finally:
        db.close()


def stored(report_id: str) -> dict:
    db = SessionLocal()
    try:
        return dict(db.get(Report, report_id).data)
    finally:
        db.close()


def parts_of(report_id: str) -> list[str]:
    return [it["part"] for it in stored(report_id)["damage_summary"]]


def session_row(report_id: str):
    db = SessionLocal()
    try:
        return db.get(IntakeSession, report_id)
    finally:
        db.close()


def set_row(report_id: str, **values) -> None:
    db = SessionLocal()
    try:
        row = db.get(IntakeSession, report_id)
        for key, value in values.items():
            setattr(row, key, value)
        db.commit()
    finally:
        db.close()


def photo_rows(report_id: str) -> list[IntakePhoto]:
    db = SessionLocal()
    try:
        return db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).order_by(IntakePhoto.position).all()
    finally:
        db.close()


def set_data(report_id: str, **values) -> None:
    """A change made on the website (as its autosave stores one)."""
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        report.data = {**report.data, **values}
        db.commit()
    finally:
        db.close()


def buttons(kw: dict) -> list:
    markup = kw.get("reply_markup")
    return [b for row in (markup.inline_keyboard if markup else ()) for b in row]


RENDER_WAITS: list = []


def fake_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
    RENDER_WAITS.append(slot_wait)
    Path(output_path).write_bytes(b"%PDF-1.4 fake")


def must_not_run(*_a, **_kw):
    raise AssertionError("the chat's full reading ran where it must not")


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)

    def text(self) -> str:
        out = []
        for r in self.records:
            out.append(r.getMessage())
            if r.exc_info:
                out.append(logging.Formatter().formatException(r.exc_info))
        return "\n".join(out)


# --- the checks -----------------------------------------------------------------

def check_switch() -> None:
    print("the switch")
    assert config.Settings().telegram_chat_full_detection is False
    assert settings.telegram_chat_full_detection is False and not bridge.chat_full_on()
    with mock.patch.object(settings, "telegram_chat_full_detection", True):
        assert bridge.chat_full_on()
        with mock.patch.object(settings, "telegram_full_detection", True):
            assert not bridge.chat_full_on()
    ok("TELEGRAM_CHAT_FULL_DETECTION: false by default; on only while TELEGRAM_FULL_DETECTION is off")
    assert profile.INCLUDED_WHEN_ON.get("telegram_chat_full_detection") is False
    ok("in the detection profile once on (INCLUDED_WHEN_ON), so its readings are told apart")


async def check_off_is_today() -> None:
    print("setting off: today's chat, byte for byte")
    out = Outbox()

    def fake_build_draft(description, photo_paths, session=None, **kw):
        LIGHT_CALLS.append(description)
        draft = SecurityIncidentDraft(description=description)
        return DraftResult(draft=draft, summary_text="Draft summary", ai_draft=draft.model_dump())

    calls = dict(CALLS)
    with mock.patch.object(tg, "build_draft", fake_build_draft), \
            mock.patch.object(tg, "_chat_full_draft", must_not_run), \
            mock.patch.object(tg, "_finalize_chat_full", must_not_run), \
            mock.patch.object(bridge, "create_draft", must_not_run), mock.patch.object(bridge, "view", must_not_run), \
            mock.patch.object(bridge, "start", must_not_run), mock.patch.object(bridge, "rerun", must_not_run):
        await send_photo(EVE_TG, out)
        await send_text(EVE_TG, out, "Rear-ended at the junction")
        assert out.texts == [
            "📸 Got 1 photo. Send more, or tell me what happened.",
            TEMPLATE_PROMPT,
            "✍️ Reading 1 photo… about 1 min",
            "👤 Filing as @eve (Eve Koh)\n\nDraft summary\n👇 Car type: tap one below.",
        ], out.texts
        assert out.kw[-1].get("parse_mode") == "Markdown" and "link_preview_options" not in out.kw[-1]
        assert [b.text for b in buttons(out.kw[-1])][0] == tg.CONFIRM_BUTTON
        assert not any(b.url for b in buttons(out.kw[-1]))
        await tap(EVE_TG, out, "confirm")
    [case] = cases_of(P.eve)
    assert out.texts[-1] == (
        "✅ Report saved to your cases in Carlink.\n\n"
        f"{tg._to_fill_lines(tg.still_to_fill(case.data))}\n\n"
        f"Open it (sign in to see the PDF):\n{BASE}/reports/{case.id}?tab=annexB\n\n"
        "Send /new or a photo to file another report."
    ), out.texts[-1]
    assert drafts_of(P.eve) == [] and LIGHT_CALLS == ["Rear-ended at the junction"]
    assert {k: CALLS[k] for k in ("sort", "read")} == {k: calls[k] for k in ("sort", "read")}
    session = state.get_session(str(EVE_TG))
    assert session.full_draft_id is None and session.draft is None
    ok("off: the same four replies, one drafting call, no intake draft, no pipeline; Confirm files as before")
    LIGHT_CALLS.clear()


async def check_on_reads_with_the_chain() -> str:
    print("setting on: the website's chain, the chat's review")
    out = Outbox()
    calls = dict(CALLS)
    await hand_over(ANN_TG, out)
    assert out.texts[:2] == ["📸 Got 1 photo. Send more, or tell me what happened.", TEMPLATE_PROMPT]
    after = out.texts[4:]
    assert len(after) == 2, after
    assert after[0] == PROGRESS_3, after[0]
    ok("one progress line ('Reading 3 photos … about 2–3 min'), then the draft: no other message meanwhile")

    session = state.get_session(str(ANN_TG))
    [draft] = drafts_of(P.ann)
    assert session.full_draft_id == draft.id == session.ai_case_id
    assert session.stage == Stage.AWAITING_CONFIRMATION and session.draft is not None
    assert len(session.photo_paths) == 3 and session.full_photos == 3
    assert LIGHT_CALLS == [] and CALLS["light"] == calls["light"]
    assert CALLS["sort"] - calls["sort"] == 1 and CALLS["read"] - calls["read"] == 1, CALLS
    ok("the pipeline read it (one sort, one main read), never the single drafting call; the draft id is the case's")

    db = SessionLocal()
    try:
        report = db.get(Report, draft.id)
        row = db.get(IntakeSession, draft.id)
        photos = db.query(IntakePhoto).filter(IntakePhoto.report_id == draft.id).all()
        created = db.query(AuditEntry).filter(AuditEntry.report_id == draft.id, AuditEntry.action == "created").one()
        runs_ = db.query(AiRun).filter(AiRun.report_id == draft.id).all()
        assert report.channel == "telegram" and report.owner_id == P.ann and row.stage == "ready"
        assert len(photos) == 3 and created.detail == bridge.CHAT_CREATED_DETAIL
        assert runs_, "the reading is in the AI run log under the case's id"
        data = report.data
    finally:
        db.close()
    assert data["vehicle_info"]["plate_number"] == "SKA1234X" and data["incident_datetime"] == "3 Nov 2026 16:45"
    assert [it["part"] for it in data["damage_summary"]] == ["Rear Bumper", "Boot Lid"]
    open_items = bridge.open_suggestions(data)
    assert open_items, data.get("second_look")
    n = len(open_items)

    text, kw = out.texts[-1], out.kw[-1]
    assert text.startswith("👤 Filing as @ann (Ann Lim)\n\n🚗 *SKA1234X* · Honda Vezel"), text
    assert "🔧 *Damage Found*" in text and "Rear Bumper" in text and "Boot Lid" in text, text
    line = f"🔎 {n} more possible part{'' if n == 1 else 's'} to check — tick them on Carlink"
    assert line in text, text
    names = text.split(line + "\n", 1)[1].split("\n", 1)[0]
    first = str(open_items[0].get("name") or open_items[0]["part"])
    assert names.startswith(tg.escape_markdown(first)), (names, first)
    assert kw.get("parse_mode") == "Markdown"
    [confirm, *rest] = buttons(kw)
    assert confirm.text == tg.CONFIRM_BUTTON and confirm.callback_data == "confirm"
    links = [b for b in rest if b.url]
    assert [(b.text, b.url) for b in links] == [(tg.OPEN_IN_CARLINK, f"{BASE}/reports/{draft.id}")], links
    ok(f"the chat shows the parts, '{line}' with the first names, and [Open in Carlink] to the draft")

    # The link works for the person: the draft, its suggestions with it.
    client = client_for(P.ann)
    got = client.get(f"/intake/{draft.id}")
    assert got.status_code == 200, got.text
    look = got.json()["data"]["second_look"]
    assert {it["key"] for it in look["items"]} >= {it["key"] for it in open_items}
    ok("the website gives the person their draft with the suggestions (the wizard's tick-to-add panel)")
    return draft.id


async def check_album_reruns_once(report_id: str) -> None:
    print("an album during review: one more full reading")
    out = Outbox()
    calls = dict(CALLS)
    session = state.get_session(str(ANN_TG))
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        for _ in range(3):
            await send_photo(ANN_TG, out, album="album-1")
        await settle()
    assert out.texts[0] == "📸 Photos added (6 in all).", out.texts
    assert out.texts[1] == ("🔎 Reading the new photos with the full check (6 photos in all)… about 2–3 min. "
                            "I'll send the draft here."), out.texts
    assert len(out.texts) == 3 and out.texts[2].startswith(tg.CHAT_FULL_UPDATED + "👤 Filing as"), out.texts
    assert CALLS["sort"] - calls["sort"] == 1 and CALLS["read"] - calls["read"] == 1, CALLS
    assert LIGHT_CALLS == [] and session.full_photos == 6 and not session.album_redraft_owed
    db = SessionLocal()
    try:
        photos = db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).order_by(IntakePhoto.position).all()
        assert [p.position for p in photos] == list(range(6)) and all(p.kind == "damage" for p in photos)
        assert len(db.get(IntakeSession, report_id).read_photo_ids) == 6
    finally:
        db.close()
    ok("3 album photos: 'Photos added', one progress line, ONE sort and ONE read of all 6, then the draft")

    calls = dict(CALLS)
    LIGHT_CALLS.clear()
    out2 = Outbox()
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        await send_photo(ANN_TG, out2)
        await send_photo(ANN_TG, out2)
        await settle()
    assert CALLS["read"] == calls["read"] and CALLS["sort"] == calls["sort"], CALLS
    assert CALLS["light"] - calls["light"] == 1 and len(LIGHT_CALLS) == 1 and session.full_photos == 8
    assert out2.texts[0] == "📸 Photos added (8 in all).", out2.texts
    assert out2.texts[1] == tg.CHAT_FULL_RERUN_CAP_NOTE.rstrip("\n"), out2.texts
    assert out2.texts[-1].startswith("👤 Filing as") and len(parts_of(report_id)) == 2, out2.texts
    db = SessionLocal()
    try:
        assert db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count() == 8
    finally:
        db.close()
    ok("2 photos sent one by one under review: waited for as an album -- past the one more full reading a "
       "report gets, read with ONE light call, said why (review M2)")
    LIGHT_CALLS.clear()


async def check_typed_correction(report_id: str) -> None:
    print("typed corrections: the light path's rules, kept on the draft")
    LIGHT_CALLS.clear()
    out = Outbox()
    calls = dict(CALLS)
    before = stored(report_id)
    await send_text(ANN_TG, out, "The accident was at 17:30, not 16:45")
    assert len(LIGHT_CALLS) == 1 and CALLS["light"] - calls["light"] == 1 and CALLS["read"] == calls["read"], \
        (LIGHT_CALLS, CALLS, calls, out.texts)
    assert out.texts[0].startswith("✍️ Updating the draft (8 photos)"), out.texts
    data = stored(report_id)
    assert data["incident_datetime"] == "3 Nov 2026 17:30", data["incident_datetime"]
    assert [it["part"] for it in data["damage_summary"]] == [it["part"] for it in before["damage_summary"]]
    assert data["damage_summary"][0].get("photo_reference") == before["damage_summary"][0].get("photo_reference")
    assert data["second_look"] == before["second_look"]
    assert data.get("location") == before.get("location") != "Place the light read saw", data.get("location")
    assert "17:30" in out.texts[-1] and out.texts[-1].startswith("👤 Filing as"), out.texts[-1]
    ok("one drafting call: the time corrected on the draft, the parts and suggestions as they were, shown again; "
       "the place the full reading left empty stays empty (second review N5)")
    assert data["vehicle_info"]["make"] == before["vehicle_info"]["make"] == "Honda", data["vehicle_info"]
    assert data["description"] == before["description"] != "Light read words.", data["description"]
    ok("a time-only correction changes the time: the full reading's make and description stay (review M3)")
    db = SessionLocal()
    try:
        assert "17:30" in db.get(IntakeSession, report_id).reporter_notes
        kinds = [r.kind for r in db.query(AiRun).filter(AiRun.report_id == report_id).all()]
        assert runs.CHAT_CORRECTION_KIND in kinds and "redraft" not in kinds, kinds
    finally:
        db.close()
    assert runs.CHAT_CORRECTION_KIND not in runs.READ_KINDS and runs.CHAT_CORRECTION_KIND in runs.KINDS
    ok("logged as a chat correction, not a reading (relabel_last_read, read_by, the stamp stay the chain's)")

    # Something changed on the website since: a correction never overwrites it.
    set_data(report_id, location="Set on the website")
    await send_text(ANN_TG, out, "It was raining")
    assert stored(report_id)["location"] == "Set on the website"
    assert stored(report_id)["incident_datetime"] == "3 Nov 2026 17:30"
    assert stored(report_id)["vehicle_info"]["make"] == "Honda"
    ok("a field changed on the website since the chat showed the draft keeps the website's value")

    # ... and one changed on the website WHILE the chat's call ran (review M4).
    def racing_build_draft(*a, **kw):
        set_data(report_id, location="Typed on the website during the call")
        return counting_build_draft(*a, **kw)

    with mock.patch.object(tg, "build_draft", racing_build_draft):
        await send_text(ANN_TG, out, "The road was wet")
    assert stored(report_id)["location"] == "Typed on the website during the call", stored(report_id)["location"]
    assert stored(report_id)["incident_datetime"] == "3 Nov 2026 17:30"
    ok("an edit made on the website during the correction's AI call is kept: the change is laid over the draft "
       "as stored at the save")
    set_data(report_id, location="Set on the website")

    # ... and the correction survives a later full reading.
    with mock.patch.object(tg, "_album_wait", fast_album_wait), mock.patch.object(tg, "CHAT_FULL_MAX_RERUNS", 5):
        out3 = Outbox()
        await send_photo(ANN_TG, out3, album="album-2")
        await settle()
    assert any(t.startswith(tg.CHAT_FULL_UPDATED) for t in out3.texts), out3.texts
    data = stored(report_id)
    assert data["incident_datetime"] == "3 Nov 2026 17:30" and data["location"] == "Set on the website", data
    ok("a later full reading (an album) keeps the corrected time and the website's place")


async def check_confirm_files(report_id: str) -> None:
    print("Confirm files the case, its suggestions kept")
    out = Outbox()
    open_before = bridge.open_suggestions(stored(report_id))
    RENDER_WAITS.clear()
    with mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        await tap(ANN_TG, out, "confirm")
    assert RENDER_WAITS == [tg.BOT_RENDER_SLOT_WAIT_SECONDS], RENDER_WAITS
    assert out.texts[0] == tg.SAVING and len(out.texts) == 2, out.texts
    ok("Confirm says 'Saving your report… this can take a few minutes' once, before the filing (small batch 9)")
    ok(f"its PDF waits for a render slot as the light path's does ({tg.BOT_RENDER_SLOT_WAIT_SECONDS} s, review L6)")
    db = SessionLocal()
    try:
        case = db.get(Report, report_id)
        assert case.status == "confirmed" and case.owner_id == P.ann and case.pdf_path
        assert db.get(IntakeSession, report_id) is None
        assert db.query(AuditEntry).filter(AuditEntry.report_id == report_id,
                                           AuditEntry.action == "finalized").count() == 1
        data = case.data
        photos = list(case.photo_paths)
    finally:
        db.close()
    assert len(photos) == 9 and all(Path(_tmp, p).is_file() or Path(p).is_file() for p in photos)
    assert data["incident_datetime"] == "3 Nov 2026 17:30"
    still_open = bridge.open_suggestions(data)
    assert len(still_open) == len(open_before) and still_open, data.get("second_look")
    n = len(still_open)
    text = out.texts[-1]
    tick = f"🔎 {n} more possible part{'' if n == 1 else 's'} to check — tick them on Carlink"
    assert text.startswith("✅ Report saved to your cases in Carlink.\n\n"), text
    assert f"{tick}:\n{BASE}/reports/{report_id}?tab=detection\n\n" in text, text
    session = state.get_session(str(ANN_TG))
    assert session.full_draft_id is None and session.draft is None and session.photo_paths == []
    ok("filed as the wizard files it (photos, PDF, history); the reply names the suggestions and where to tick them")

    client = client_for(P.ann)
    got = client.get(f"/reports/{report_id}")
    assert got.status_code == 200, got.text
    items = got.json()["data"]["second_look"]["items"]
    assert {it["key"] for it in still_open} <= {it["key"] for it in items}
    r = client.post(f"/reports/{report_id}/suggestions", json={"key": still_open[0]["key"], "action": "add"})
    assert r.status_code == 200 and r.json().get("item"), r.text
    assert len(bridge.open_suggestions(stored(report_id))) == n - 1
    ok("the case's suggestions endpoint: the person ticks one onto the filed case")


async def check_pdf_in_chat() -> None:
    print("Confirm with the PDF in the chat on")
    out = Outbox()
    with mock.patch.object(settings, "telegram_pdf_in_chat", "on"), \
            mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        await hand_over(BEN_TG, out, photos=2)
        report_id = state.get_session(str(BEN_TG)).full_draft_id
        await tap(BEN_TG, out, "confirm")
    n = len(bridge.open_suggestions(stored(report_id)))
    assert out.texts[-1].startswith("✅ Your report is ready\n"), out.texts[-1]
    assert f"🔎 {n} more possible part" in out.texts[-1] and out.texts[-1].endswith("Send a photo to start another.")
    texts = [(b.text, b.url) for b in buttons(out.kw[-1])]
    assert texts[0][0] == tg.GET_PDF and (f"🔎 Tick {n} suggestion{'' if n == 1 else 's'} on Carlink",
                                          f"{BASE}/reports/{report_id}?tab=detection") in texts, texts
    ok("ready with [Get PDF here] [Open in Carlink] and [Tick N suggestions on Carlink]")


async def check_cancel() -> None:
    print("/cancel drops the draft -- not one changed on the website")
    out = Outbox()
    await hand_over(BEN_TG, out, photos=1)
    report_id = state.get_session(str(BEN_TG)).full_draft_id
    await cancel(BEN_TG, out)
    await watchers_done()
    assert out.texts[-1] == tg.CANCELLED and not any(r.id == report_id for r in drafts_of(P.ben))
    db = SessionLocal()
    try:
        entry = db.query(AuditEntry).filter(AuditEntry.report_id == report_id, AuditEntry.action == "deleted").one()
        assert entry.detail == bridge.CHAT_DISCARDED_DETAIL
        assert db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count() == 0
    finally:
        db.close()
    assert not Path(_tmp, "intake", report_id).exists()
    ok("/cancel: the draft, its photos and folder deleted, with a history entry")

    await hand_over(BEN_TG, out, photos=1)
    report_id = state.get_session(str(BEN_TG)).full_draft_id
    key = bridge.open_suggestions(stored(report_id))[0]["key"]
    r = client_for(P.ben).post(f"/intake/{report_id}/suggestions", json={"key": key, "action": "dismiss"})
    assert r.status_code == 200, r.text
    await cancel(BEN_TG, out)
    await watchers_done()
    assert any(r.id == report_id for r in drafts_of(P.ben)) and session_row(report_id).chat_seen is None
    ok("/cancel after the person worked on it on the website: the draft stays there, theirs (it counts now)")


async def check_failure_falls_back(log: LogCapture) -> None:
    print("a failing chain: the light read instead")
    LIGHT_CALLS.clear()
    out = Outbox()
    CALLS["fail"] = "503 UNAVAILABLE high demand"
    try:
        await hand_over(CAL_TG, out)
    finally:
        CALLS["fail"] = None
    await watchers_done()
    after = out.texts[4:]
    assert after[0] == PROGRESS_3 and after[1] == "✍️ Reading 3 photos… about 1 min", after
    assert after[2].startswith("👤 Filing as @cal (Cal Ong)\n\n"), after
    assert "🔎" not in after[2] and not any(b.url for b in buttons(out.kw[-1]))
    session = state.get_session(str(CAL_TG))
    assert session.full_fallback and session.full_draft_id is None and session.draft is not None
    assert len(LIGHT_CALLS) == 1 and drafts_of(P.cal) == []
    words = log.text()
    assert "the full reading gave no draft (failed" in words and "the light read drafts it" in words, words[-800:]
    assert "SKA1234X" not in words and "Rear-ended" not in words
    ok("the run failed: the light read drafts it (said in the logs, no plate or words), the draft deleted")
    LIGHT_CALLS.clear()

    await send_text(CAL_TG, out, "The accident was at 17:30, not 16:45")
    assert len(LIGHT_CALLS) == 1 and drafts_of(P.cal) == []
    await tap(CAL_TG, out, "confirm")
    [case] = cases_of(P.cal)
    assert case.id == session.ai_case_id and out.texts[-1].startswith("✅ Report saved")
    ok("the rest of that report stays light: a correction is one drafting call, Confirm files it as before")
    LIGHT_CALLS.clear()


async def check_timeout_falls_back() -> None:
    print("a chain past the wait: the light read, the draft deleted when its run ends")
    LIGHT_CALLS.clear()
    out = Outbox()
    gate = threading.Event()
    CALLS["gate"] = gate
    try:
        with mock.patch.object(tg, "CHAT_FULL_WAIT_SECONDS", 0.3):
            await hand_over(URI_TG, out, wait=False)
            report_id = state.get_session(str(URI_TG)).full_draft_id
            await until(lambda: out.texts[-1].startswith("👤 Filing as @uri (Uri Goh)"))
            assert len(LIGHT_CALLS) == 1, out.texts
            # Deleted while its run still waits on the AI (review L4): no
            # half-read draft sits on the website meanwhile.
            await until(lambda: drafts_of(P.uri) == [])
            assert bridge.running(report_id)
    finally:
        CALLS["gate"] = None
        gate.set()
    await until(lambda: not bridge.running(report_id))
    await settle()
    assert drafts_of(P.uri) == [] and not cases_of(P.uri)
    ok("past CHAT_FULL_WAIT_SECONDS: the light draft, and the reading's draft deleted at once, its run stopped")
    LIGHT_CALLS.clear()


async def check_slow_rerun_and_filed_elsewhere() -> None:
    print("a slow reading of new photos, and a draft filed on the website meanwhile")
    out = Outbox()
    await hand_over(GUS_TG, out, photos=2)
    session = state.get_session(str(GUS_TG))
    report_id = session.full_draft_id
    gate = threading.Event()
    CALLS["gate"] = gate
    try:
        with mock.patch.object(tg, "_album_wait", fast_album_wait), mock.patch.object(tg, "CHAT_FULL_WAIT_SECONDS", 0.3):
            await send_photo(GUS_TG, out, album="album-slow")
            await until(lambda: out.texts[-1] == tg.CHAT_FULL_SLOW)
    finally:
        CALLS["gate"] = None
        gate.set()
    assert session.full_unseen and not session.album_redraft_owed
    await until(lambda: not bridge.running(report_id))
    with mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        await tap(GUS_TG, out, "confirm")
        assert out.texts[-1].startswith(tg.CHAT_FULL_UPDATED + "👤 Filing as @gus (Gus Ho)"), out.texts[-1]
        assert drafts_of(P.gus) and not cases_of(P.gus) and not session.full_unseen
        ok("past the wait: 'taking longer', and the first Confirm after shows the new reading's draft, not filed")
        await tap(GUS_TG, out, "confirm")
    assert [c.id for c in cases_of(P.gus)] == [report_id] and out.texts[-1].startswith("✅ Report saved")
    ok("the next Confirm files it")

    await hand_over(GUS_TG, out, photos=1)
    report_id = state.get_session(str(GUS_TG)).full_draft_id
    with mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        r = client_for(P.gus).post(f"/intake/{report_id}/finalize", json={"data": stored(report_id)})
        assert r.status_code == 200, r.text
        await tap(GUS_TG, out, "confirm")
    assert out.texts[-1] == f"This report was already filed in Carlink:\n{BASE}/reports/{report_id}", out.texts[-1]
    assert state.get_session(str(GUS_TG)).full_draft_id is None and len(cases_of(P.gus)) == 2
    ok("filed on the website first: Confirm says so with the link, files nothing twice, and the chat starts afresh")


async def check_busy_turn() -> None:
    print("one AI reading at a time for each person")
    LIGHT_CALLS.clear()
    out = Outbox()
    assert limits.ai_running.claim(P.dot)
    try:
        with mock.patch.object(bridge, "create_draft", must_not_run):
            await hand_over(DOT_TG, out, photos=1)
    finally:
        limits.ai_running.release(P.dot)
    assert out.texts[-1].startswith("👤 Filing as @dot (Dot Lee)") and len(LIGHT_CALLS) == 1
    ok("their reading already running: this report is read light (as today's chat), no second chain")
    LIGHT_CALLS.clear()


async def check_public_untouched() -> None:
    print("public reports")
    out = Outbox()
    with mock.patch.object(bridge, "create_draft", must_not_run), mock.patch.object(tg, "_chat_full_draft", must_not_run):
        await send_photo(STRANGER, out)
        await send_text(STRANGER, out, "my car was hit")
    assert str(STRANGER) not in state._sessions or state._sessions[str(STRANGER)].full_draft_id is None
    db = SessionLocal()
    try:
        assert db.query(Report).filter(Report.reporter_chat_id == str(STRANGER)).count() == 0
    finally:
        db.close()
    ok("someone not connected keeps the public form's path: no draft, no chain")


def check_corrected_rules() -> None:
    print("the correction laid over the draft (telegram_bridge.corrected)")
    ids = {"P01": "ph1", "P02": "ph2", "P03": "ph3"}
    current = {
        "location": "Website place", "incident_datetime": "1 Dec 2026 09:00", "description": "Chain words",
        "vehicle_info": {"make": "Honda", "plate_number": "SKA1234X", "colour": "Red"},
        "insurance_details": {"workshop_assigned": "XYZ Auto", "insurer_name": None},
        "damage_summary": [
            {"part": "Rear Bumper", "condition": "Dented", "photo_reference": "@ph1", "evidence": ["zone"]},
            {"part": "Boot Lid", "condition": "Scratched", "photo_reference": "@ph2"},
            {"part": "Tail Lamp (side undetermined)", "condition": "Cracked", "evidence": ["main"]},
            {"part": "Left Headlamp", "condition": "Cracked", "human_verified": True},
        ],
        "second_look": {"items": [{"part": "Rear Panel", "key": "rear panel"}]},
        "checked": {"location": {"by": "x"}}, "report_id": "OUR-1",
    }
    base = {**current, "location": "Chain place"}
    new = {
        "location": "Light place", "incident_datetime": "1 Dec 2026 17:30", "description": "Light words",
        "vehicle_info": {"make": "Toyota", "plate_number": "SKA1234X", "colour": None},
        "insurance_details": {"workshop_assigned": None, "insurer_name": "Light Insurer"},
        "damage_summary": [
            {"part": "Rear Bumper", "condition": "Torn", "condition_tokens": ["Torn"], "photo_reference": "P02",
             "bbox_2d": [1, 2, 3, 4]},
            {"part": "Rear Panel", "condition": "Dented", "photo_reference": "P03"},
            {"part": "Left Tail Lamp", "condition": "Cracked", "photo_reference": "P01"},
        ],
        "second_look": None, "checked": None, "report_id": None,
    }
    out, kept = bridge.corrected(current, base, new, ids, words="The accident was at 17:30, not 09:00")
    assert out["location"] == "Website place" and out["incident_datetime"] == "1 Dec 2026 17:30", out
    assert out["description"] == "Chain words" and out["vehicle_info"]["make"] == "Honda", out
    assert out["vehicle_info"]["colour"] == "Red" and out["insurance_details"]["workshop_assigned"] == "XYZ Auto"
    assert out["insurance_details"]["insurer_name"] is None, "an empty fact the words aren't about stays empty"
    assert out["second_look"] == current["second_look"] and out["checked"] == current["checked"]
    assert out["report_id"] == "OUR-1" and kept == []
    parts = [it["part"] for it in out["damage_summary"]]
    assert parts == [it["part"] for it in current["damage_summary"]], parts
    assert out["damage_summary"][0]["condition"] == "Dented" and out["damaged_parts"] == parts
    ok("a time correction: the time taken; the make and words stay the full reading's (M3); an empty fact left "
       "empty (second review N5); a website change kept; the parts as they were; the server's parts untouched")

    out, _ = bridge.corrected(current, current, new, ids, words="The insurer is Light Insurer")
    assert out["insurance_details"]["insurer_name"] == "Light Insurer" and out["incident_datetime"] == "1 Dec 2026 09:00"
    ok("an empty fact the words are about: filled (the person's own words, so a person's at sign-off)")

    people = {
        "people_involved": [{"name": "Driver A", "role": "driver", "contact": "-"}],
        "witnesses": [{"name": "Wit One", "contact": "-"}],
        "timeline": [{"time": "09:00", "event": "Collision at the junction"}],
    }
    guesses = {
        "people_involved": [{"name": "Guessed Person", "role": "passenger", "contact": "012"}],
        "witnesses": [{"name": "Guessed Witness", "contact": "013"}],
        "timeline": [{"time": "17:30", "event": "The accident"}],
    }
    with_people = {**current, **people}
    for words in ("please fix the contact name", "the time was 17:30, the accident was at the junction"):
        out, _ = bridge.corrected(with_people, with_people, {**new, **guesses}, ids, words=words)
        assert all(out[key] == people[key] for key in people), (words, out)
    assert out["incident_datetime"] == "1 Dec 2026 17:30"
    out, _ = bridge.corrected(with_people, with_people, {**new, **guesses}, ids, words="the driver was someone else")
    assert out["people_involved"] == guesses["people_involved"] and out["witnesses"] == people["witnesses"]
    ok("the people, witnesses and timeline: replaced only for words about them, never for a field name a "
       "word shares ('contact name', 'time'; second review N5)")

    out, kept = bridge.corrected(current, current, new, ids,
                                 words="it's a toyota. The rear bumper is torn, the tail lamp is on the left, "
                                       "and the boot lid is fine: take it off")
    parts = [it["part"] for it in out["damage_summary"]]
    assert out["vehicle_info"]["make"] == "Toyota" and out["description"] == "Chain words", out
    assert parts == ["Rear Bumper", "Boot Lid", "Left Tail Lamp", "Left Headlamp"], parts
    bumper, lamp = out["damage_summary"][0], out["damage_summary"][2]
    assert bumper["condition"] == "Torn" and bumper["photo_reference"] == "@ph2" and bumper["evidence"] == ["zone"]
    assert lamp["evidence"] == ["main"], "placed on its side, its evidence kept"
    assert kept == ["Boot Lid"], kept
    ok("words about the parts: a named part takes the light read's findings (its evidence kept), an undetermined "
       "twin is put on the side; a part the words want off is KEPT (H1) and named back to the person")

    for words in ("the damage is on the left side", "remove all the other parts", ""):
        out, _ = bridge.corrected(current, current, {**new, "damage_summary": new["damage_summary"][:1]}, ids,
                                  words=words)
        assert len(out["damage_summary"]) == 4, (words, out["damage_summary"])
    ok("no correction ever takes a part off the full reading's list, whatever the words")

    out, _ = bridge.corrected(current, current, new, ids, words="", new_photos=frozenset({"ph3"}))
    parts = [it["part"] for it in out["damage_summary"]]
    assert parts[-1] == "Rear Panel" and out["damage_summary"][-1]["photo_reference"] == "@ph3", parts
    assert "Left Tail Lamp" not in parts and out["vehicle_info"]["make"] == "Honda"
    ok("new photos with no words: only a part seen on one of THEM is added")

    out, _ = bridge.corrected(current, current, new, ids, words="the location is right, but it was 17:30",
                              previous={"location": "Light place", "incident_datetime": "1 Dec 2026 16:00"})
    assert out["location"] == "Website place" and out["incident_datetime"] == "1 Dec 2026 17:30", out
    ok("a fact the light read says as it did last time is its standing view, not a correction")

    cleared, _ = bridge.corrected(current, current, new, ids, words="", workshop=None)
    assert cleared["insurance_details"]["workshop_assigned"] is None
    narrative, _ = bridge.corrected(current, current, new, ids,
                                    words="A van reversed into us while we were parked outside the shop")
    assert narrative["description"] == "Light words"
    assert current["damage_summary"][0]["condition"] == "Dented", "the draft itself is never changed in place"
    ok("the workshop as the chat has it; words that tell what happened rewrite the description")

    data = {"damage_summary": [
        {"part": "Tail Lamp (side undetermined)", "evidence": ["x"]}, {"part": "Wheel (side undetermined)"},
        {"part": "Door (side undetermined)"}, {"part": "Quarter Panel (side undetermined)", "human_verified": True},
        {"part": "Rear Bumper"}]}
    placed, names = bridge.place_side(data, "Left", "Rear")
    assert [it["part"] for it in placed["damage_summary"]] == [
        "Left Tail Lamp", "Left Rear Wheel", "Door (side undetermined)", "Quarter Panel (side undetermined)",
        "Rear Bumper"], placed
    assert names == ["Left Tail Lamp", "Left Rear Wheel"] and placed["damage_summary"][0]["evidence"] == ["x"]
    nowhere, _ = bridge.place_side(data, "Left", None)
    assert [it["part"] for it in nowhere["damage_summary"]][1] == "Wheel (side undetermined)"
    ok("a side tap: undetermined parts put on the side (a wheel needs its end; doors and checked parts stay)")

    assert bridge.chat_notes("", "a\nb") == "a\nb"
    assert bridge.chat_notes("a", "a\nb", "a") == "a\nb"
    assert bridge.chat_notes("Typed on the website", "a\nb", "a") == "Typed on the website\na\nb"
    assert bridge.chat_notes("Typed on the website\na", "a\nb", "a") == "Typed on the website\na\nb"
    ok("the reporter's notes: the chat's words, after any typed on the website (review L8)")


def check_day_room() -> None:
    print("the day's AI allowance (telegram_bridge.day_room)")
    from datetime import datetime, timedelta, timezone

    from app.ai import allowance, quota_guard
    from app.ai.keys import AiActor

    actor = AiActor.for_user(P.ann, "telegram")
    with mock.patch.object(quota_guard, "extras_state", lambda **kw: {"known": False, "tier": "RICH"}):
        assert bridge.day_room(actor) is None
    with mock.patch.object(quota_guard, "extras_state", lambda **kw: {"known": True, "tier": "LEAN"}):
        assert bridge.day_room(actor) == "day_low"
    with mock.patch.object(quota_guard, "extras_state", lambda **kw: {"known": True, "tier": "NORMAL"}):
        assert bridge.day_room(actor) is None
    with mock.patch.object(allowance, "spent_until",
                           lambda *a: datetime.now(timezone.utc) + timedelta(hours=3)):
        assert bridge.day_room(actor) == "day_spent"
    with mock.patch.object(quota_guard, "extras_state", mock.Mock(side_effect=OSError("disk"))):
        assert bridge.day_room(actor) is None
    ok("room unless the key's day is spent or under a quarter is left (quota_guard's LEAN); unknown: room")


def check_long_message() -> None:
    print("a long draft stays within Telegram's message cap")
    session = state.Session()
    session.full_draft_id = "x"
    session.draft = SecurityIncidentDraft(
        description="Long words. " * 600,
        damage_summary=[{"part": f"Part {i}", "severity": "Minor"} for i in range(20)],
    )
    view = bridge.ChatView(state="ready", suggestions=[{"part": f"Suggested part number {i}" * 3} for i in range(9)])
    user = SimpleNamespace(unvetted=True, filing_label="@someone (Some One)", label="Some One")
    for plain in (False, True):
        text = tg._chat_full_text(session, view, user, plain=plain)
        assert len(text) <= tg.CHAT_FULL_MAX_CHARS and "Part 19" in text and "🔎 9 more possible parts" in text, \
            len(text)
    ok(f"{len(text)} characters with 20 parts and 9 suggestions: the description shortened, never the parts")


async def check_taps_keep_parts() -> None:
    print("a side tap and damage words on a six-part reading (review H1)")
    LIGHT_CALLS.clear()
    out = Outbox()
    await hand_over(HAL_TG, out, text=SIX_PARTS_REPLY)
    session = state.get_session(str(HAL_TG))
    report_id = session.full_draft_id
    before = parts_of(report_id)
    assert len(before) == 6 and "Tail Lamp (side undetermined)" in before, before
    calls = dict(CALLS)
    await tap(HAL_TG, out, "side_left")
    after = parts_of(report_id)
    assert len(after) == 6 and {"Left Tail Lamp", "Left Rear Wheel", "Left Rear Quarter Panel",
                                "Door (side undetermined)", "Rear Bumper", "Boot Lid"} == set(after), after
    assert CALLS == calls and LIGHT_CALLS == [], "a tap makes no AI call"
    assert out.texts[-1].startswith("👤 Filing as @hal"), out.texts[-1]
    assert "left" in (session_row(report_id).reporter_notes or "").lower()
    ok("side tap: 6 parts stay 6, the undetermined ones put on the left (a rear tap before gave the wheel its "
       "end), the door left as it is; no AI call; the side in the reporter's notes")

    await tap(HAL_TG, out, "body_SUV")
    await tap(HAL_TG, out, "ins_aig")
    data = stored(report_id)
    assert data["vehicle_info"]["body_type"] == "SUV" and data["insurance_details"]["insurer_name"] == \
        "AIG Asia Pacific Insurance" and len(data["damage_summary"]) == 6 and CALLS == calls
    ok("car type and insurer taps: set at once, no AI call, the list untouched")

    await send_text(HAL_TG, out, "The rear bumper is badly dented on the right side")
    assert len(LIGHT_CALLS) == 1 and len(parts_of(report_id)) == 6, parts_of(report_id)
    await send_text(HAL_TG, out, "The door is not damaged, take it off")
    assert len(LIGHT_CALLS) == 2 and "Door (side undetermined)" in parts_of(report_id)
    assert "I kept Door (side undetermined) on the list" in out.texts[-1].replace("\\", ""), out.texts[-1]
    assert "open the draft in Carlink" in out.texts[-1], out.texts[-1]
    ok("words about the damage: one light call each, no part of the reading dropped; a part the words want off "
       "is kept and the chat says where to take it off")
    LIGHT_CALLS.clear()


async def check_restart_sweep() -> None:
    print("drafts left by a restart (review M1)")
    out = Outbox()
    with mock.patch.object(bridge, "sweep_orphans", lambda *a, **kw: []):
        for _ in range(5):
            await hand_over(IVY_TG, out, photos=1)
            assert state.get_session(str(IVY_TG)).full_draft_id
            state.drop_session(str(IVY_TG))  # the restart forgets the chat, not its draft
        orphans = [r.id for r in drafts_of(P.ivy)]
        assert len(orphans) == 5 and all(session_row(rid).chat_seen for rid in orphans)
        r = client_for(P.ivy).post("/intake")
        assert r.status_code == 200, r.text
        website_draft = r.json()["id"]
        calls = dict(CALLS)
        await hand_over(IVY_TG, out, photos=1)
        assert CALLS["read"] - calls["read"] == 1 and state.get_session(str(IVY_TG)).full_draft_id
        state.drop_session(str(IVY_TG))
    ok("5 drafts no chat reaches don't count: the website's New Intake works and the 6th report gets the full "
       "reading")

    orphans = [r.id for r in drafts_of(P.ivy) if r.id != website_draft]
    set_data(orphans[0], location="Fixed on the website")
    bot = SimpleNamespace(send_message=mock.AsyncMock())
    await tg._sweep_chat_drafts(bot)
    left = {r.id for r in drafts_of(P.ivy)}
    assert left == {orphans[0], website_draft}, (left, orphans)
    assert session_row(orphans[0]).chat_seen is None
    sent = [(c.kwargs["chat_id"], c.kwargs["text"]) for c in bot.send_message.await_args_list]
    assert len(sent) == 6 and all(chat == str(IVY_TG) for chat, _ in sent), sent
    assert sum(text == tg.CHAT_FULL_RESTARTED_DROPPED for _, text in sent) == 5
    assert (str(IVY_TG), tg.CHAT_FULL_RESTARTED_KEPT.format(link=f"{BASE}/reports/{orphans[0]}")) in sent
    ok("at start-up: each unchanged one deleted, one changed on the website kept as theirs (it counts now), "
       "and the person told either way")

    with mock.patch.object(bridge, "sweep_orphans", lambda *a, **kw: []):
        await hand_over(IVY_TG, out, photos=1)
    orphan = state.get_session(str(IVY_TG)).full_draft_id
    state.drop_session(str(IVY_TG))
    await hand_over(IVY_TG, out, photos=1)
    assert orphan not in {r.id for r in drafts_of(P.ivy)}
    ok("the back-up: a person's next chat report lets go of their own such draft first")

    current = state.get_session(str(IVY_TG)).full_draft_id
    state.drop_session(str(IVY_TG))
    set_row(current, chat_seen=bridge.CHAT_RUN)
    assert bridge.sweep_orphans(frozenset(), owner_id=P.ivy) == [(current, "kept", str(IVY_TG))]
    await hand_over(IVY_TG, out, photos=1)
    cut = state.get_session(str(IVY_TG)).full_draft_id
    state.drop_session(str(IVY_TG))
    set_row(cut, chat_seen=bridge.CHAT_RUN)
    assert bridge.sweep_orphans(frozenset(), startup=True) == [(cut, "dropped", str(IVY_TG))]
    ok("a reading a restart cut off: dropped at start-up (nobody saw it); kept by a later sweep")


async def check_restart_keeps_website_work() -> None:
    print("a restart keeps a draft whose only change on the website was its photos or notes (second review N1)")
    out = Outbox()
    drafts = []
    with mock.patch.object(bridge, "sweep_orphans", lambda *a, **kw: []):
        for _ in range(4):
            await hand_over(QUI_TG, out, photos=2)
            drafts.append(state.get_session(str(QUI_TG)).full_draft_id)
            state.drop_session(str(QUI_TG))  # the restart forgets the chat, not its draft
    excluded, regrouped, noted, untouched = drafts
    assert all(session_row(rid).chat_seen not in (None, bridge.CHAT_RUN) for rid in drafts)
    before = {rid: stored(rid) for rid in drafts}
    website = client_for(P.qui)
    photo = photo_rows(excluded)[0]
    r = website.patch(f"/intake/{excluded}/photos/{photo.id}", json={"excluded": True})
    assert r.status_code == 200, r.text
    photo = photo_rows(regrouped)[0]
    r = website.patch(f"/intake/{regrouped}/photos/{photo.id}",
                      json={"kind": "scene" if photo.kind != "scene" else "overview"})
    assert r.status_code == 200, r.text
    r = website.put(f"/intake/{noted}/data", json={"data": stored(noted),
                                                  "reporter_notes": "Towed to the yard, keys with the guard"})
    assert r.status_code == 200, r.text
    assert all(stored(rid) == before[rid] for rid in drafts)  # the draft's data itself: as the chat left it

    bot = SimpleNamespace(send_message=mock.AsyncMock())
    await tg._sweep_chat_drafts(bot)
    left = {r.id for r in drafts_of(P.qui)}
    assert left == {excluded, regrouped, noted}, (left, drafts)
    assert all(session_row(rid).chat_seen is None for rid in left)
    assert photo_rows(excluded)[0].excluded and "keys with the guard" in session_row(noted).reporter_notes
    sent = [c.kwargs["text"] for c in bot.send_message.await_args_list if c.kwargs["chat_id"] == str(QUI_TG)]
    for rid in (excluded, regrouped, noted):
        assert tg.CHAT_FULL_RESTARTED_KEPT.format(link=f"{BASE}/reports/{rid}") in sent, (rid, sent)
    assert sent.count(tg.CHAT_FULL_RESTARTED_DROPPED) == 1, sent
    ok("a photo excluded, a photo regrouped, notes typed on the website: each draft kept as theirs and the "
       "person told; the untouched one deleted")


async def check_cap_notes() -> None:
    print("which draft cap the chat names (second review N2)")
    LIGHT_CALLS.clear()
    calls = dict(CALLS)
    out = Outbox()
    with mock.patch.object(api_intake, "MAX_OPEN_DRAFTS", 0):
        await hand_over(RAY_TG, out, photos=1)
    assert drafts_of(P.ray) == [] and len(LIGHT_CALLS) == 1 and CALLS["read"] == calls["read"], CALLS
    assert tg.CHAT_FULL_SHARED_CAP_NOTE in out.texts, out.texts
    assert not any("unfinished drafts in Carlink" in t for t in out.texts), out.texts
    ok("the drafts everyone shares at their cap, this person with none: the light read, and the chat says "
       "Carlink has too many, never that they have five")
    state.drop_session(str(RAY_TG))

    LIGHT_CALLS.clear()
    out = Outbox()
    with mock.patch.object(limits, "MAX_OPEN_DRAFTS_PER_PERSON", 0):
        await hand_over(RAY_TG, out, photos=1)
    assert drafts_of(P.ray) == [] and len(LIGHT_CALLS) == 1
    assert tg.CHAT_FULL_CAP_NOTE.format(n=0) in out.texts and tg.CHAT_FULL_SHARED_CAP_NOTE not in out.texts
    ok("the person's own cap: said as theirs, with how to get the full check back")
    state.drop_session(str(RAY_TG))
    LIGHT_CALLS.clear()


async def check_photo_as_reading_ends() -> None:
    print("a photo sent as the first reading ends (second review N4)")
    LIGHT_CALLS.clear()
    out = Outbox()
    session = None

    class Turnstile:
        """The fake AI's gate: the first reading waits for first, the
        second (its photos handed over: full_photos past the first's 2)
        for second."""
        first, second = threading.Event(), threading.Event()

        def wait(self, timeout):
            return (self.second if session is not None and session.full_photos > 2 else self.first).wait(timeout)

    gates = Turnstile()
    CALLS["gate"] = gates
    try:
        await hand_over(SAL_TG, out, photos=2, wait=False)
        session = state.get_session(str(SAL_TG))

        async def album_reply_after_the_hand_over():
            # The album's reply comes after the first reading ended and
            # the second one took the photo: sent in the first's last
            # seconds.
            await until(lambda: session.full_photos == 3 and tg._chat_full_reading(session))

        with mock.patch.object(tg, "_album_wait", album_reply_after_the_hand_over):
            await send_photo(SAL_TG, out, album="album-n4")
            gates.first.set()
            await until(lambda: any(t.startswith("📸 Photos added") for t in out.texts))
        assert tg._chat_full_reading(session) and session.full_reruns == 1
        assert "📸 Photos added (3 in all)." in out.texts, out.texts
        assert not any(tg.CHAT_FULL_BUSY_PHOTOS in t for t in out.texts), out.texts
    finally:
        CALLS["gate"] = None
        gates.first.set()
        gates.second.set()
    await settle()
    assert out.texts[-1].startswith(tg.CHAT_FULL_UPDATED + "👤 Filing as @sal") and LIGHT_CALLS == [], out.texts[-1]
    ok("a photo the next reading already has: 'Photos added', never 'I'll read these after that'")


async def check_reading_in_background() -> None:
    print("the reading waits in the background (review M5)")
    LIGHT_CALLS.clear()
    out = Outbox()
    gate = threading.Event()
    CALLS["gate"] = gate
    try:
        begun = time.monotonic()
        await hand_over(JON_TG, out, photos=2, wait=False)
        assert time.monotonic() - begun < 5 and out.texts[-1].startswith("🔎 Reading 2 photos"), out.texts
        session = state.get_session(str(JON_TG))
        report_id = session.full_draft_id
        assert tg._chat_full_reading(session) and not tg._lock_for(str(JON_TG)).locked()
        ok("the handler returns after the progress line; the chat lock is free while it reads")

        begun = time.monotonic()
        await send_text(JON_TG, out, "It was at 17:30")
        await tap(JON_TG, out, "confirm")
        assert out.texts[-2:] == [tg.CHAT_FULL_BUSY, tg.CHAT_FULL_BUSY], out.texts
        assert time.monotonic() - begun < 5 and not cases_of(P.jon)
        with mock.patch.object(tg, "_album_wait", fast_album_wait):
            await send_photo(JON_TG, out)
            await until(lambda: out.texts[-1] == f"📸 Photos added (3 in all). {tg.CHAT_FULL_BUSY_PHOTOS}")
        ok("words and Confirm meanwhile get 'still reading' at once (nothing filed); a photo is kept for after it")

        other = Outbox()
        begun = time.monotonic()
        await tg.start(message_update(PAM_TG, other, text="/start"), None)
        assert time.monotonic() - begun < 5 and other.texts and "Carlink" in other.texts[-1], other.texts
        ok("another person's /start is answered at once")

        begun = time.monotonic()
        await cancel(JON_TG, out)
        assert out.texts[-1] == tg.CANCELLED and time.monotonic() - begun < 5
        await until(lambda: drafts_of(P.jon) == [])
        assert bridge.running(report_id)
        ok("/cancel answers at once and deletes the draft while the reading still waits on the AI")
    finally:
        CALLS["gate"] = None
        gate.set()
    await until(lambda: not bridge.running(report_id))
    await settle()
    shown = [t for t in out.texts if "Filing as" in t]
    assert shown == [] and LIGHT_CALLS == [] and drafts_of(P.jon) == [] and not cases_of(P.jon), out.texts
    assert limits.ai_running.claim(P.jon)
    limits.ai_running.release(P.jon)
    ok("its run stops; nothing is shown after the /cancel, no light read; the person's AI turn is free again")


async def check_deleted_during_first_read() -> None:
    print("the draft deleted on the website during the first reading (review L5)")
    LIGHT_CALLS.clear()
    out = Outbox()
    gate = threading.Event()
    CALLS["gate"] = gate
    try:
        await hand_over(KIM_TG, out, photos=1, wait=False)
        report_id = state.get_session(str(KIM_TG)).full_draft_id
        r = client_for(P.kim).delete(f"/reports/{report_id}")
        assert r.status_code == 200, r.text
    finally:
        CALLS["gate"] = None
        gate.set()
    await until(lambda: not bridge.running(report_id))
    await settle()
    assert out.texts[-1] == "The draft for this report was deleted in Carlink. Send your photos to start a new report."
    assert LIGHT_CALLS == [] and state.get_session(str(KIM_TG)).draft is None
    ok("said it was deleted -- no light draft of a report the person deleted")


async def check_confirm_guards() -> None:
    print("Confirm files only a draft the person has seen as it stands (L1, L2, L3), notes kept (L8)")
    out = Outbox()
    await hand_over(LEE_TG, out, photos=2)
    session = state.get_session(str(LEE_TG))
    report_id = session.full_draft_id

    async def slow_album_wait():
        await asyncio.sleep(60)  # the album's own reply never comes first

    with mock.patch.object(tg, "_album_wait", slow_album_wait):
        await send_photo(LEE_TG, out, album="album-l1")
        await tap(LEE_TG, out, "confirm")
    await settle()
    assert not cases_of(P.lee), "Confirm with photos still owed filed the draft"
    assert any(t.startswith("🔎 Reading the new photo with the full check (3 photos in all)") for t in out.texts)
    assert out.texts[-1].startswith(tg.CHAT_FULL_UPDATED + "👤 Filing as @lee"), out.texts[-1]
    assert tg.SAVING not in out.texts, out.texts
    ok("Confirm with an album's photos not read yet: their reading first, shown, nothing filed (L1), no 'saving' note")

    client = client_for(P.lee)
    r = client.put(f"/intake/{report_id}/data", json={"data": stored(report_id),
                                                     "reporter_notes": "Customer called: towed to the yard"})
    assert r.status_code == 200, r.text
    await send_text(LEE_TG, out, "It was at 17:30")
    notes = session_row(report_id).reporter_notes
    assert notes.startswith("Customer called: towed to the yard") and "It was at 17:30" in notes, notes
    ok("notes typed on the website stay, the chat's new words added after them (L8)")

    set_row(report_id, stage="reading", stage_started_at=utc_now(), run_heartbeat_at=None)
    try:
        start = len(out.texts)
        await tap(LEE_TG, out, "confirm")
        assert out.texts[start:] == [tg.CHAT_FULL_STILL_READING] and not cases_of(P.lee), out.texts[start:]
    finally:
        set_row(report_id, stage="ready")
    ok("Confirm while the website re-reads it: 'still reading' (no 'saving' note), nothing filed (L3)")

    start = len(out.texts)
    with mock.patch.object(bridge, "file_draft", mock.Mock(side_effect=OSError("disk"))):
        await tap(LEE_TG, out, "confirm")
    assert out.texts[start:] == [tg.SAVING, tg.CHAT_FULL_NOT_FILED], out.texts[start:]
    assert not cases_of(P.lee) and drafts_of(P.lee)
    ok("an unexpected error while filing: 'saving', then the person is told, the draft kept for another try (L10)")

    set_data(report_id, location="Changed on the website")
    with mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        start = len(out.texts)
        await tap(LEE_TG, out, "confirm")
        assert out.texts[-1].startswith(tg.CHAT_FULL_CHANGED + "👤 Filing as"), out.texts[-1]
        assert "Changed on the website" in out.texts[-1] and not cases_of(P.lee)
        assert tg.SAVING not in out.texts[start:], out.texts[start:]
        start = len(out.texts)
        await tap(LEE_TG, out, "confirm")
    assert [c.id for c in cases_of(P.lee)] == [report_id] and out.texts[-1].startswith("✅ Report saved")
    assert out.texts[start:-1] == [tg.SAVING], out.texts[start:]
    ok("changed on the website since the chat showed it: shown first (no 'saving' note), the next Confirm says "
       "'saving' and files it (L2)")


async def check_photo_costs() -> None:
    print("what new photos cost (review M2)")
    LIGHT_CALLS.clear()
    out = Outbox()
    await hand_over(MAX_TG, out, photos=2)
    session = state.get_session(str(MAX_TG))
    report_id = session.full_draft_id
    calls = dict(CALLS)
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        for _ in range(3):
            await send_file(MAX_TG, out)
        await settle()
    assert CALLS["read"] - calls["read"] == 1 and CALLS["sort"] - calls["sort"] == 1, CALLS
    assert sum(t.startswith("🔎 Reading the new photos") for t in out.texts) == 1, out.texts
    assert session.full_photos == 5 and session.full_reruns == 1 and LIGHT_CALLS == []
    assert session.full_draft_id == report_id and len(drafts_of(P.max)) == 1
    ok("3 image files sent one by one: waited for as one batch, ONE more full reading")

    calls = dict(CALLS)
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        await send_photo(MAX_TG, out, album="album-m2")
        await settle()
    assert CALLS["read"] == calls["read"] and len(LIGHT_CALLS) == 1 and session.full_photos == 6
    assert tg.CHAT_FULL_RERUN_CAP_NOTE.rstrip("\n") in out.texts, out.texts[-4:]
    ok("past one more full reading per report: a light read takes the new photos, and the chat says why")
    LIGHT_CALLS.clear()

    from app.ai import quota_guard

    out = Outbox()
    calls = dict(CALLS)
    with mock.patch.object(quota_guard, "extras_state",
                           lambda **kw: {"known": True, "tier": "LEAN", "left": 40, "limit": 500}):
        await hand_over(NED_TG, out, photos=2)
    assert CALLS["read"] == calls["read"] and CALLS["sort"] == calls["sort"] and len(LIGHT_CALLS) == 1
    assert tg.CHAT_FULL_DAY_NOTE.format(what="your photos") in out.texts, out.texts
    assert drafts_of(P.ned) == [] and out.texts[-1].startswith("👤 Filing as @ned")
    ok("the day's shared AI allowance under a quarter: the light read, said in plain words, no draft made")
    LIGHT_CALLS.clear()


async def check_production_settings() -> None:
    print("production's settings: zones, linked parts, the lite check, sorter hints")
    LIGHT_CALLS.clear()
    out = Outbox()
    calls = dict(CALLS)
    with mock.patch.object(settings, "intake_read_mode", "zones"), \
            mock.patch.object(settings, "intake_links", "on"), \
            mock.patch.object(settings, "intake_link_check", "lite"), \
            mock.patch.object(settings, "intake_sorter_hints", "on"), \
            mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        await hand_over(OLA_TG, out, photos=4, text=SIX_PARTS_REPLY)
        session = state.get_session(str(OLA_TG))
        report_id = session.full_draft_id
        assert report_id and out.texts[-1].startswith("👤 Filing as @ola"), out.texts[-3:]
        assert CALLS["zone"] > calls["zone"] and CALLS["read"] - calls["read"] == 1, CALLS
        before = parts_of(report_id)
        assert len(before) >= 6, before
        await tap(OLA_TG, out, "side_right")
        await send_text(OLA_TG, out, "The accident was at 17:30, not 16:45")
        data = stored(report_id)
        assert len(data["damage_summary"]) == len(before) and "Right Tail Lamp" in parts_of(report_id)
        assert data["incident_datetime"] == "3 Nov 2026 17:30" and data["vehicle_info"]["make"] == "Honda"
        await tap(OLA_TG, out, "confirm")
    [case] = cases_of(P.ola)
    assert case.id == report_id and len(case.data["damage_summary"]) == len(before)
    ok(f"read with the zone reads ({CALLS['zone'] - calls['zone']} call(s)); a side tap and a time fix keep every "
       "part; Confirm files them all")
    LIGHT_CALLS.clear()


async def check_unlink_keeps_draft() -> None:
    print("/unlink while a chat holds a draft")
    out = Outbox()
    await hand_over(PAM_TG, out, photos=1)
    report_id = state.get_session(str(PAM_TG)).full_draft_id
    await tg.unlink_command(message_update(PAM_TG, out, text="/unlink"), None)
    await settle()
    assert out.texts[-1].startswith("Disconnected"), out.texts[-1]
    assert [r.id for r in drafts_of(P.pam)] == [report_id] and session_row(report_id).chat_seen is None
    ok("the draft stays the account's website draft (no chat holds it now, so it counts and no sweep takes it)")


def check_chat_wording() -> None:
    print("the reading's notices, as the chat says them (review L7)")
    session = state.Session()
    session.full_draft_id = "draft1"
    session.draft = SecurityIncidentDraft(description="Words.")
    view = bridge.ChatView(state="ready", read_notice="The overall read failed. Press Re-read when ready.\n"
                                                      "Areas not checked: rear. Check those areas yourself, or press "
                                                      "Re-read to read the whole case again.")
    user = SimpleNamespace(unvetted=False, filing_label="@someone (Some One)", label="Some One")
    text = tg._chat_full_text(session, view, user, plain=True)
    assert "Open it in Carlink and press Re-read when ready" in text, text
    assert "or open it in Carlink and press Re-read to read" in text and "Press Re-read" not in text, text
    markup = tg._chat_full_keyboard(session, "draft1", 0, notice=True)
    assert [b.url for row in markup.inline_keyboard for b in row if b.url] == [f"{BASE}/reports/draft1"]
    assert not [b for row in tg._chat_full_keyboard(session, "draft1", 0).inline_keyboard for b in row if b.url]
    ok("'press Re-read' says where (Carlink), and [Open in Carlink] is there with a notice, suggestions or not")


async def run_checks() -> None:
    log = LogCapture()
    root = logging.getLogger()
    root.addHandler(log)
    root.setLevel(logging.DEBUG)
    check_switch()
    check_corrected_rules()
    check_long_message()
    check_chat_wording()
    with mock.patch.object(tg, "render_pdf", fake_render_pdf), \
            mock.patch.object(tg, "estimate_wait", lambda _key=None: 0.0), \
            mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0):
        await check_off_is_today()
        with mock.patch.object(settings, "telegram_chat_full_detection", True), \
                mock.patch.object(settings, "intake_links", "on"), \
                mock.patch.object(tg, "CHAT_FULL_POLL_SECONDS", 0.01), \
                mock.patch.object(tg, "build_draft", counting_build_draft):
            report_id = await check_on_reads_with_the_chain()
            await check_album_reruns_once(report_id)
            await check_typed_correction(report_id)
            await check_confirm_files(report_id)
            await check_pdf_in_chat()
            await check_cancel()
            await check_failure_falls_back(log)
            await check_timeout_falls_back()
            await check_slow_rerun_and_filed_elsewhere()
            await check_busy_turn()
            await check_public_untouched()
            # With no other chat holding a draft: the start-up sweep takes
            # every draft held (a restart forgets every chat).
            await check_restart_sweep()
            await check_restart_keeps_website_work()
            await check_cap_notes()
            await check_photo_as_reading_ends()
            check_day_room()
            await check_taps_keep_parts()
            await check_reading_in_background()
            await check_deleted_during_first_read()
            await check_confirm_guards()
            await check_photo_costs()
            await check_production_settings()
            await check_unlink_keeps_draft()
    assert TOKEN not in log.text()
    ok("the bot's token is in no log line")


def main() -> int:
    init_db()
    make_people()
    asyncio.run(run_checks())
    print("\nALL TELEGRAM FULL-IN-CHAT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
