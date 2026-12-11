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
[Open in Carlink] button to tick them. An album sent during review makes
ONE more full reading; typed words are made as the light path makes them
and survive a later reading; Confirm files the case as the wizard does,
its suggestions kept for the website's "tick to add" panel. A reading that
fails or takes too long gives the light read instead (said in the logs
only), and its draft is deleted. Public reports keep their own path.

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
TOKEN = "123456:fake-token-for-full-chat-tests"
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
os.environ["PUBLIC_BASE_URL"] = "https://carlink.test/"
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"

from PIL import Image  # noqa: E402

import app.ai.structured as structured  # noqa: E402

# --- the fake Gemini (create(**settings), as test_telegram_full.py) -----------

CALLS = {"sort": 0, "read": 0, "light": 0, "fail": None, "gate": None}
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
        if "photos" in response_format["schema"].get("properties", {}):
            CALLS["sort"] += 1
            out = [{"label": label, "kind": "damage", "area": "rear", "quality": "good", "shows_damage": True,
                    "part": "Rear Bumper", "note": f"photo {label}"} for label in labels]
            return SimpleNamespace(output_text=json.dumps({"photos": out}))
        CALLS["light" if light else "read"] += 1
        draft = {
            "description": "The insured car was hit at the rear.",
            "category": ["Vehicle Collision or Damage"],
            "damaged_parts": ["Rear Bumper", "Boot Lid"],
            "damage_summary": [
                {"part": "Rear Bumper", "severity": "Severe", "damage_type": "Dent", "condition": "Crumpled",
                 "photo_reference": labels[0] if labels else None, "ai_confidence": "High"},
                {"part": "Boot Lid", "severity": "Moderate", "damage_type": "Dent",
                 "photo_reference": labels[-1] if labels else None},
            ],
            "vehicle_info": {"make": "Honda", "model": "Vezel", "plate_number": "SNA1234B"},
        }
        if light:
            # The light read's own facts: a place it reads, and a corrected
            # time when the reporter's words correct it; an established
            # plate kept "exactly as-is", as its prompt says.
            draft["location"] = "Place the light read saw"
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
from app.ai import profile  # noqa: E402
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


async def hand_over(chat_id: int, out: Outbox, photos: int = 3, text: str = TEMPLATE_REPLY) -> None:
    for _ in range(photos):
        await send_photo(chat_id, out)
    await send_text(chat_id, out, text)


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


def fake_render_pdf(data, photo_paths, output_path, report_id=None, unverified=None, slot_wait=None):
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
        await until(lambda: any(t.startswith("👤 Filing as") for t in out.texts))
    assert out.texts[0] == "📸 Photos added (6 in all).", out.texts
    assert out.texts[1] == "🔎 Reading the new photos with the full check (6 photos in all)… about 2–3 min.", out.texts
    assert len(out.texts) == 3, out.texts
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
    out2 = Outbox()
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        await send_photo(ANN_TG, out2)
        await send_photo(ANN_TG, out2)
        await until(lambda: any(t.startswith("👤 Filing as") for t in out2.texts))
    assert CALLS["read"] - calls["read"] == 1 and session.full_photos == 8, (CALLS, session.full_photos)
    ok("2 photos sent one by one under review: waited for as an album, one more reading, not one each")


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
    assert data["second_look"] == before["second_look"] and data["location"] == "Place the light read saw"
    assert "17:30" in out.texts[-1] and out.texts[-1].startswith("👤 Filing as"), out.texts[-1]
    db = SessionLocal()
    try:
        assert "17:30" in db.get(IntakeSession, report_id).reporter_notes
        kinds = [r.kind for r in db.query(AiRun).filter(AiRun.report_id == report_id).all()]
        assert "redraft" in kinds, kinds
    finally:
        db.close()
    ok("one drafting call: the time corrected on the draft, the parts and suggestions as they were, shown again")

    # Something changed on the website since: a correction never overwrites it.
    set_data(report_id, location="Set on the website")
    await send_text(ANN_TG, out, "It was raining")
    assert stored(report_id)["location"] == "Set on the website"
    assert stored(report_id)["incident_datetime"] == "3 Nov 2026 17:30"
    ok("a field changed on the website since the chat showed the draft keeps the website's value")

    # ... and the correction survives a later full reading.
    with mock.patch.object(tg, "_album_wait", fast_album_wait):
        out3 = Outbox()
        await send_photo(ANN_TG, out3, album="album-2")
        await until(lambda: any(t.startswith("👤 Filing as") for t in out3.texts))
    data = stored(report_id)
    assert data["incident_datetime"] == "3 Nov 2026 17:30" and data["location"] == "Set on the website", data
    ok("a later full reading (an album) keeps the corrected time and the website's place")


async def check_confirm_files(report_id: str) -> None:
    print("Confirm files the case, its suggestions kept")
    out = Outbox()
    open_before = bridge.open_suggestions(stored(report_id))
    with mock.patch.object(api_intake, "render_pdf", fake_render_pdf):
        await tap(ANN_TG, out, "confirm")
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
    assert any(r.id == report_id for r in drafts_of(P.ben))
    ok("/cancel after the person worked on it on the website: the draft stays there")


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
            await hand_over(URI_TG, out)
    finally:
        CALLS["gate"] = None
        gate.set()
    assert out.texts[-1].startswith("👤 Filing as @uri (Uri Goh)") and len(LIGHT_CALLS) == 1, out.texts
    await watchers_done()
    assert drafts_of(P.uri) == []
    ok("past CHAT_FULL_WAIT_SECONDS: the light draft at once; the reading's draft deleted once it ended")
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
    ids = {"P01": "ph1", "P02": "ph2"}
    current = {
        "location": "Website place", "incident_datetime": "1 Dec 2026 09:00", "description": "Chain words",
        "vehicle_info": {"make": "Honda", "plate_number": "SKA1234X", "colour": "Red"},
        "insurance_details": {"workshop_assigned": "XYZ Auto", "insurer_name": None},
        "damage_summary": [
            {"part": "Rear Bumper", "condition": "Dented", "photo_reference": "@ph1", "evidence": ["zone"]},
            {"part": "Boot Lid", "condition": "Scratched", "photo_reference": "@ph2"},
            {"part": "Tail Lamp LH", "condition": "Cracked", "human_verified": True},
        ],
        "second_look": {"items": [{"part": "Rear Panel", "key": "rear panel"}]},
        "checked": {"location": {"by": "x"}}, "report_id": "OUR-1",
    }
    base = {**current, "location": "Chain place"}
    new = {
        "location": "Light place", "incident_datetime": "1 Dec 2026 17:30", "description": "",
        "vehicle_info": {"make": "Toyota", "plate_number": "SKA1234X", "colour": None},
        "insurance_details": {"workshop_assigned": None},
        "damage_summary": [
            {"part": "Rear Bumper", "condition": "Torn", "condition_tokens": ["Torn"], "photo_reference": "P02",
             "bbox_2d": [1, 2, 3, 4]},
            {"part": "Rear Panel", "condition": "Dented", "photo_reference": "P09"},
        ],
        "second_look": None, "checked": None, "report_id": None,
    }
    out = bridge.corrected(current, base, new, ids, drop=False)
    assert out["location"] == "Website place" and out["incident_datetime"] == "1 Dec 2026 17:30"
    assert out["description"] == "Chain words" and out["vehicle_info"]["make"] == "Toyota"
    assert out["vehicle_info"]["colour"] == "Red" and out["insurance_details"]["workshop_assigned"] == "XYZ Auto"
    assert out["second_look"] == current["second_look"] and out["checked"] == current["checked"]
    assert out["report_id"] == "OUR-1"
    parts = [it["part"] for it in out["damage_summary"]]
    assert parts == ["Rear Bumper", "Boot Lid", "Tail Lamp LH", "Rear Panel"], parts
    bumper = out["damage_summary"][0]
    assert bumper["condition"] == "Torn" and bumper["photo_reference"] == "@ph2" and bumper["evidence"] == ["zone"]
    assert out["damage_summary"][3]["photo_reference"] is None and out["damaged_parts"] == parts
    dropped = bridge.corrected(current, base, new, ids, drop=True)
    assert [it["part"] for it in dropped["damage_summary"]] == ["Rear Bumper", "Tail Lamp LH", "Rear Panel"]
    cleared = bridge.corrected(current, current, new, ids, drop=False, workshop=None)
    assert cleared["insurance_details"]["workshop_assigned"] is None and cleared["location"] == "Light place"
    assert current["damage_summary"][0]["condition"] == "Dented", "the draft itself is never changed in place"
    ok("website changes kept, filled facts taken, sections field by field, the server's parts untouched")
    ok("damage: matched items keep their evidence; others kept unless the words were about damage; checked stay")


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


async def run_checks() -> None:
    log = LogCapture()
    root = logging.getLogger()
    root.addHandler(log)
    root.setLevel(logging.DEBUG)
    check_switch()
    check_corrected_rules()
    check_long_message()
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
