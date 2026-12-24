"""A whole staff Telegram chat under production's settings of 23 Dec 2026,
and a restart in the middle of a chat (QA Phase 1, agent Q4: plans/
2026-12-20-qa, groups G2 and G11; offline, no AI call, no Telegram).

    python scripts/test_telegram_prod_chat.py

Production's settings: the detection profile production runs since 20 Dec
2026 (PROD_PROFILE: read off the deployed stack by the QA lead as id
12f2cc41edcb, release 24abbe1bd829, v2026.12.20.1; with
TELEGRAM_PLATE_FROM_WORDS=on (F4) added for v2026.12.23.1, which makes its
id f4820b3b0b5b), put in the environment as the server's .env lines are,
before the app is imported -- among them TELEGRAM_KEEP_UNNAMED_PARTS=on
(F6), TELEGRAM_PLATE_CHECK=on (M4), F4 on, GEMINI_SEED=photos,
INTAKE_ZONE_SUGGEST_SCOPE=impact; F5 (TELEGRAM_STORY_CLEAN) off -- plus
TELEGRAM_PDF_IN_CHAT=on (not a profile switch) and the light path
(TELEGRAM_FULL_DETECTION=false). The test first checks that the app's own
profile id is production's, so the rest really runs production's set.

  1. the chat: /start; three photos; the template's details; the draft
     (one AI request: the first model of production's chain, thinking
     "high", the photos' seed, nothing stored at Google); the plate
     question (the plate typed differs from the plate read, which is never
     shown); "Fix the plate" and a typed plate (a redraft, no second
     question); words about one part, whose re-read drops another part
     (F6 keeps it); Confirm & save; the "ready" answer with [Get PDF here];
     the PDF in the chat, named by its reference, its plate check line
     "confirmed". No case exists before the Confirm; every step answers;
     no ERROR line; every AI run and the filed case carry production's
     profile id; the story is the AI's own (F5 off).
  2. typed words that look like a Confirm in the wrong state: "yes" while
     the plate question is open answers it (no case); "yes" typed while
     only a "Take ... off the list?" question is open answers that question
     -- the part off, nothing filed (QA-G2-3, fixed; it used to file the
     case at once, the part still listed); "no" keeps the part; two open:
     which one is meant isn't known, nothing is done; "keep it" to a "Put
     ... back on the list?" question could mean either: asked to tap.
  3. a restart (the bot's process ends; its chats' state is in memory
     only) after the draft is shown, while the AI reads, while Confirm &
     save renders, and after the save but before the answer: no half-filed
     case ever; what the person is told; what is left on disk. Fixed:
     QA-G2-4 (the chat's next message after a restart is told once that
     the bot restarted and to send the photos again; it used to get
     "nothing to confirm" / "send a photo first"), QA-G2-5 (an old
     car-type button -- after a restart, or on a draft already saved --
     says nothing is open, with no AI call; it used to read no photos) and
     QA-G2-6 (a Confirm cut off in the render left the case's photo copies
     on disk with no case row for ever: the clean-up now removes them, 12
     hours on, never a saved case's).
  4. the fixes' edges: no restart note after a report ended normally
     (/cancel, /start, saved); a marker for a chat told at start-up goes;
     the clean-up keeps a folder it didn't mark and a saved case's; an old
     button on photos with no draft yet; the photos of a draft gone from
     the server (F3), or only its first (the marker follows the photos
     left); today's AI allowance used up on the company key, said when the
     photos come (QA-G3-3); a save that outlives the clean-up's age (a
     clean-up in the render deletes nothing; forced, the save says it
     wasn't saved, never files a case without its photos); a photo copy
     slow enough to age the marker (it is touched once they are in); a bot
     killed right after the case row is saved (no "stopped" note after
     it); the clean-up's last look before each delete, a case folder that
     is a link (never walked into), and a relative STORAGE_DIR.

"Pinned" checks (none left since the fixes of QA-G2-3 to -6) print
"FINDING" and pass while the behaviour is as found; when a fix changes the
behaviour they fail, so the fix's PR updates them.

Offline: fake Telegram updates (the handlers are called as the dispatcher
calls them), Gemini replaced by a fake client at app/ai/structured's
get_client (the real drafting, request settings, run log and filing run),
Chromium's part of the PDF replaced (the template's HTML kept); a temporary
database and storage folder. Made-up people and TST plates only; the
photos are coloured rectangles.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fake_secrets import fake_telegram_token

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = tempfile.mkdtemp(prefix="telegram-prod-chat-")

# Production's detection profile, 23 Dec 2026 (`python -m app.ai.profile
# --json` on the production stack; values only, no key, token or address).
PROD_PROFILE_ID = "f4820b3b0b5b"
PROD_PROFILE = {
    "gemini_check_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "gemini_decision_model": "gemini-decision-1",
    "gemini_image_resolution": None,
    "gemini_image_resolution_main_read": None,
    "gemini_link_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "gemini_model_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "gemini_read_tools": None,
    "gemini_read_tools_timeout": None,
    "gemini_read_zoom_hint": False,
    "gemini_second_look_chain": "gemini-3.5-flash,gemini-3.6-flash",
    "gemini_seed": "photos",
    "gemini_store_off": True,
    "gemini_thinking_level_check": None,
    "gemini_thinking_level_link": None,
    "gemini_thinking_level_read": "gemini-3.5-flash-lite=high,gemini-3.1-flash-lite=high",
    "gemini_thinking_level_second_look": None,
    "gemini_thinking_level_sort": None,
    "gemini_triage_model_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "gemini_zone_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "intake_assembly_walk": "off",
    "intake_car_map": "off",
    "intake_car_map_names": "off",
    "intake_check_mode": "off",
    "intake_check_no": 0.3,
    "intake_check_resolution": "medium",
    "intake_check_yes": 0.7,
    "intake_firm_words": "on",
    "intake_grid_marks": False,
    "intake_intact_rule": "strict",
    "intake_keep_cut": "off",
    "intake_keep_other_side": "off",
    "intake_link_check": "lite",
    "intake_link_check_max_calls": 2,
    "intake_link_check_parallel": "off",
    "intake_link_hidden_no": "keep",
    "intake_link_hops": 1,
    "intake_link_order": "candidates_first",
    "intake_link_prompt": "v1",
    "intake_link_signs": False,
    "intake_link_skill": "L1",
    "intake_links": "on",
    "intake_links_assembly_max": 4,
    "intake_links_catalogue": False,
    "intake_links_intact": "demote",
    "intake_links_max": 12,
    "intake_links_order": "table",
    "intake_links_side": "firm",
    "intake_links_stripdown_cap": "out",
    "intake_links_stripdown_max": 12,
    "intake_links_types": "attached,opens_with,behind,crush",
    "intake_links_unknown_hit": "medium",
    "intake_main_read_fallback": "off",
    "intake_max_read_photos": None,
    "intake_parallel_reads": "off",
    "intake_read_anchor": False,
    "intake_read_crops": False,
    "intake_read_crops_max": 8,
    "intake_read_mode": "zones",
    "intake_read_packs": "",
    "intake_read_prompt": "v1",
    "intake_side_from_sorter": False,
    "intake_side_geometry": "off",
    "intake_sort_damage_box": False,
    "intake_sort_prompt": "v2",
    "intake_sort_rescue": "off",
    "intake_sort_retry_skipped": "off",
    "intake_sorter_hints": "on",
    "intake_user_fields": "on",
    "intake_walk_raise": "one",
    "intake_zone_evidence": "reason_box",
    "intake_zone_only": "suggest",
    "intake_zone_packs": "",
    "intake_zone_photo_half": False,
    "intake_zone_suggest_scope": "impact",
    "intake_zone_wrong_end": "drop",
    "l1_rule_switches": "on",
    "learn_from_signed_off": True,
    "photo_store_compress": "on",
    "second_look_enabled": False,
    "telegram_full_detection": False,
    "telegram_keep_unnamed_parts": "on",
    "telegram_plate_from_words": "on",
    "telegram_plate_check": "on",
}
# Production's other Telegram switches (not in the profile, or in it only
# once on): the PDF in the chat on; F5 and the chat-owned full reading off;
# production's stack (not staging's test bot). F4 is on since v2026.12.23.1
# (in the profile above, which it joins once on).
PROD_EXTRA = {"TELEGRAM_PDF_IN_CHAT": "on", "TELEGRAM_STORY_CLEAN": "off", "TELEGRAM_CHAT_FULL_DETECTION": "false"}

# No switch from the calling shell: production's, as its .env writes them.
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_", "TELEGRAM_")) or _name in (
            "SECOND_LOOK_ENABLED", "PHOTO_STORE_COMPRESS", "L1_RULE_SWITCHES", "LEARN_FROM_SIGNED_OFF",
            "CARLINK_STACK", "CARLINK_RELEASE", "CATALOGUE_ENABLED", "GOOGLE_API_KEY", "ANNEX_SENSOR_END"):
        os.environ.pop(_name, None)
for _name, _value in PROD_PROFILE.items():
    if _value is not None:
        os.environ[_name.upper()] = ("true" if _value else "false") if isinstance(_value, bool) else str(_value)
os.environ.update(PROD_EXTRA)
os.environ.update({
    "STORAGE_DIR": _tmp,
    "SECRETS_DIR": str(Path(_tmp, "secrets")),
    "DATABASE_URL": f"sqlite:///{Path(_tmp, 'test.db').as_posix()}",
    "GEMINI_API_KEY": "fake-company-key",
    "TELEGRAM_BOT_TOKEN": fake_telegram_token("123456", "fake-token-for-prod-chat-tests"),
    "PUBLIC_BASE_URL": "https://carlink.test/",
    "MIN_FREE_DISK_GB": "0",
    "RUN_BACKGROUND_CLEANUP": "false",
})

from PIL import Image  # noqa: E402

import app.ai.structured as structured  # noqa: E402
import app.channels.telegram as tg  # noqa: E402
from app.ai import profile  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.channels import tg_common, tg_pdf  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import flow, state  # noqa: E402
from app.intake import cleanup  # noqa: E402
from app.rendering import renderer  # noqa: E402
from app.storage import files  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AiRun, AuditEntry, ChatLink, Report, User  # noqa: E402

FAILS: list = []
FINDINGS: list = []
TYPED_PLATE, READ_PLATE, FIXED_PLATE = "TST 4321", "TST 9876", "TST 4312"
TEMPLATE_REPLY = (
    f"Vehicle Plate: {TYPED_PLATE}\n"
    "Requested by (insurer / company): Leakville Insurance\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: Leakville Motor Works\n"
    "Date/time of accident: 2026-12-21 08:30\n"
    "Damaged Side (Left / Right / Front / Rear): Rear\n"
    "What happened: Rear-ended while waiting at a junction"
)
AI_STORY = "The insured vehicle was hit from behind while it waited at a junction."
SEVERITY = {"Rear Bumper": "Severe", "Boot Lid": "Moderate", "Left Tail Lamp": "Minor"}


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def pinned(cond: bool, finding: str, label: str, detail=None) -> None:
    """A finding, pinned as it is today: passes while the behaviour is as
    found (printed FINDING); fails once a fix changes it, so the fix's PR
    updates this check."""
    if cond:
        FINDINGS.append(finding)
        print(f"    FINDING {finding}: {label}")
    else:
        FAILS.append(f"{finding} changed: {label}")
        print(f"    FAIL {finding} no longer as found (a fix? update this check): {label}"
              + (f"\n         {detail!r}" if detail is not None else ""))


# --- the fake Gemini -------------------------------------------------------------

class Gemini:
    """What every request asked, and what the reads answer: the parts in
    SEVERITY (`drop`: one this read leaves out), the plate READ_PLATE,
    AI_STORY. `gate`: an Event the next read waits on (a read still under
    way)."""
    requests: list[dict] = []
    drop: str | None = None
    gate = None
    entered = None


class FakeInteractions:
    def __init__(self, key):
        self.key = key

    def create(self, *, model, system_instruction, input, response_format, timeout, **extra):
        images = [p for p in input if p.get("type") == "image"]
        text = "\n".join(p["text"] for p in input if p.get("type") == "text")
        Gemini.requests.append({"model": model, "extra": extra, "images": len(images), "text": text,
                                "photos_seed": structured.photos_seed(input), "system": system_instruction})
        if Gemini.gate is not None:
            gate, Gemini.gate = Gemini.gate, None
            Gemini.entered.set()
            assert gate.wait(30), "the test never let the read go on"
        labels = [m.group(1) for p in input if p.get("type") == "text"
                  for m in [re.match(r"Photo (P\d+):", p["text"])] if m]
        parts = [p for p in SEVERITY if p != Gemini.drop]
        draft = {
            "description": AI_STORY,
            "category": ["Vehicle Collision or Damage"],
            "damaged_parts": parts,
            "severity_level": max((SEVERITY[p] for p in parts), key=["Minor", "Moderate", "Severe"].index),
            "damage_summary": [{"part": p, "severity": SEVERITY[p], "damage_type": "Dent",
                                "photo_reference": labels[i % len(labels)] if labels else None,
                                "ai_confidence": "High"} for i, p in enumerate(parts)],
            "vehicle_info": {"make": "Leakville", "model": "Roadster", "plate_number": READ_PLATE},
        }
        return SimpleNamespace(output_text=json.dumps(draft))


structured.get_client = lambda key=None: SimpleNamespace(interactions=FakeInteractions(key))
structured.acquire = lambda key=None: 0.0
structured.OVERLOADED_RETRY_SECONDS = 0.0
structured.CHAIN_BUSY_RETRY_SECONDS = 0.0

# Chromium's part of the PDF: the HTML kept, a stub PDF written.
PDF_HTML: list[str] = []


def keep_html(html, output_path, slot_wait=None):
    PDF_HTML.append(html)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 fake report\n%%EOF\n")


renderer.html_to_pdf = keep_html


# --- fake Telegram -----------------------------------------------------------------

class Outbox:
    def __init__(self, chat: int):
        self.chat = chat
        self.sent: list[str] = []
        self.markups: list = []
        self.edits: list = []      # (text, markup) a tapped message edited in place
        self.summary_edits: list = []  # (message_id, text, markup) edited by id
        self.toasts: list = []
        self.documents: list = []  # (file name, bytes, caption)
        self.ids: list[int] = []

    def count(self) -> int:
        return len(self.sent) + len(self.edits) + len(self.summary_edits) + len(self.documents)

    def buttons(self, since: int = 0) -> dict:
        """{label: callback data} of the inline buttons sent after the first
        `since` messages, the newest winning."""
        out = {}
        for markup in self.markups[since:]:
            for row in getattr(markup, "inline_keyboard", None) or ():
                for b in row:
                    out[b.text] = b.callback_data or b.url
        return out


class FakeBot:
    def __init__(self, outbox: Outbox):
        self.outbox = outbox

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **_kw):
        await asyncio.sleep(0)
        self.outbox.summary_edits.append((message_id, text, reply_markup))


class FakeFile:
    def __init__(self, shade: int):
        self.shade = shade

    async def download_to_drive(self, path):
        Image.new("RGB", (64, 48), ((self.shade * 37) % 256, (self.shade * 91) % 256, 120)).save(path, "JPEG")


class FakePhoto:
    def __init__(self, shade: int):
        self.shade = shade

    async def get_file(self):
        return FakeFile(self.shade)


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=None, caption=None):
        self.outbox = outbox
        self.text = text
        self.caption = caption
        self.photo = [FakePhoto(photo)] if photo is not None else []
        self.document = None
        self.media_group_id = None
        self.forward_origin = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.sent.append(text)
        self.outbox.markups.append(kw.get("reply_markup"))
        self.outbox.ids.append(1000 + len(self.outbox.ids))
        return SimpleNamespace(message_id=self.outbox.ids[-1], chat_id=self.outbox.chat)

    async def reply_document(self, document=None, filename=None, caption=None, **_kw):
        await asyncio.sleep(0)
        self.outbox.documents.append((filename, document.read(), caption))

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

    async def edit_message_reply_markup(self, reply_markup=None, **_kw):
        pass


def _who(chat: int):
    return SimpleNamespace(id=chat, username=f"tg{chat}", full_name="Test Phone", first_name="Test")


def _update(out: Outbox, **message_kw):
    msg = FakeMessage(out, **message_kw)
    return SimpleNamespace(effective_user=_who(out.chat), effective_chat=SimpleNamespace(id=out.chat, type="private"),
                           effective_message=msg, message=msg, callback_query=None)


_shades = iter(range(1, 10**6))


async def photo(out: Outbox) -> None:
    await tg.handle_photo(_update(out, photo=next(_shades)), None)


async def text(out: Outbox, words: str) -> None:
    await tg.handle_text(_update(out, text=words), None)


async def command(out: Outbox, handler, words: str) -> None:
    await handler(_update(out, text=words), SimpleNamespace(args=words.split()[1:]))


async def tap(out: Outbox, data: str) -> None:
    query = FakeQuery(data, FakeMessage(out))
    await tg.handle_callback(SimpleNamespace(
        effective_user=_who(out.chat), effective_chat=SimpleNamespace(id=out.chat, type="private"),
        effective_message=query.message, message=None, callback_query=query), None)


# --- people, cases, the clock -------------------------------------------------------

def make_person(name: str, username: str, chat: int) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{username}@example.com", username=username, name=name, role="user",
                    password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(chat), user_id=user.id, linked_at=utc_now()))
        db.commit()
        return user.id
    finally:
        db.close()


def cases(user_id: str) -> list[Report]:
    """Every case row of the person's, whatever its status."""
    db = SessionLocal()
    try:
        return db.query(Report).filter(Report.owner_id == user_id).all()
    finally:
        db.close()


def runs_of(report_id: str) -> list[AiRun]:
    db = SessionLocal()
    try:
        return db.query(AiRun).filter(AiRun.report_id == report_id).all()
    finally:
        db.close()


def audit_of(report_id: str) -> list[AuditEntry]:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.report_id == report_id).all()
    finally:
        db.close()


def incident_folders(report_id: str) -> list[Path]:
    root = Path(settings.storage_dir, "incidents")
    return [p for p in root.glob(f"*/*/{report_id}") if p.is_dir()] if root.is_dir() else []


class ErrorLines(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(f"{record.name}: {record.getMessage()[:160]}")


async def step(out: Outbox, label: str, action) -> float:
    """One step of the chat: it must answer (a message, an edit or a file)
    within 2 minutes. Returns how long it took."""
    before, started = out.count(), time.monotonic()
    await asyncio.wait_for(action, timeout=120)
    took = time.monotonic() - started
    check(out.count() > before, f"{label}: answered ({took:.2f} s)", out.sent[-1:])
    return took


def plate_question(out: Outbox, since: int = 0) -> dict:
    """The plate question's buttons sent after `since` messages."""
    for i in range(len(out.sent) - 1, since - 1, -1):
        if out.sent[i].startswith("The number plate in your photos"):
            return {b.text: b.callback_data for row in out.markups[i].inline_keyboard for b in row}
    return {}


def summary_parts(session) -> list[str]:
    return [item.part for item in (session.draft.damage_summary or [])]


# --- 0. the settings are production's -----------------------------------------------

def check_profile() -> None:
    print("0. the app runs production's detection profile of 23 Dec 2026")
    values = profile.values()
    differ = {k: (values.get(k), v) for k, v in PROD_PROFILE.items() if values.get(k) != v}
    extra = sorted(set(values) - set(PROD_PROFILE))
    check(not differ and not extra, "every profile value as production's", (differ, extra))
    check(profile.profile_id() == PROD_PROFILE_ID, f"the profile id: {PROD_PROFILE_ID} (production's)",
          profile.profile_id())
    check(tg_pdf.on() and flow.settings.telegram_plate_check == "on" and settings.telegram_keep_unnamed_parts == "on"
          and settings.telegram_plate_from_words == "on" and settings.telegram_story_clean == "off"
          and not settings.telegram_full_detection and not settings.telegram_chat_full_detection,
          "the chat's switches: PDF in chat on, M4 on, F6 on, F4 on, F5 off, the light path")


# --- 1. the whole chat ----------------------------------------------------------------

ANN_CHAT = 5101


async def whole_chat() -> None:
    print("1. a whole staff chat under production's settings")
    ann = make_person("Ann Leakville", "annqa", ANN_CHAT)
    out = Outbox(ANN_CHAT)
    errors = ErrorLines()
    logging.getLogger("app").addHandler(errors)
    try:
        await whole_chat_steps(ann, out)
    finally:
        logging.getLogger("app").removeHandler(errors)
    check(not errors.lines, "no ERROR line in the whole chat", errors.lines)


async def whole_chat_steps(ann: str, out: Outbox) -> None:
    filed = lambda: [c for c in cases(ann) if c.status != "intake"]  # noqa: E731

    await step(out, "/start", command(out, tg.start, "/start"))
    check(out.sent[-1].startswith("👋 *Carlink car damage report*"), "...the welcome guide", out.sent[-1][:60])

    await step(out, "photo 1", photo(out))
    check(out.sent[-1] == flow.TEMPLATE_PROMPT, "...the template to fill in", out.sent[-1][:60])
    await step(out, "photo 2", photo(out))
    await step(out, "photo 3", photo(out))
    check(out.sent[-1] == "📸 Got 3 photos. Send more, or tell me what happened.", "...'Got 3 photos'", out.sent[-1])
    check(not Gemini.requests and not filed(), "no AI request and no case before the details")

    sent = len(out.sent)
    await step(out, "the template's details", text(out, TEMPLATE_REPLY))
    said = out.sent[sent:]
    check(said[0] == "✍️ Reading 3 photos… about 1 min", "...the progress line first", said[:1])
    check(any(s.startswith("👤 Filing as @annqa (Ann Leakville)") for s in said) and tg.CONFIRM_BUTTON in out.buttons(sent),
          "...the draft, 'Filing as @annqa (Ann Leakville)', with [✅ Confirm & save]", said)
    check(len(Gemini.requests) == 1, "...one AI request", len(Gemini.requests))
    first = Gemini.requests[0]
    check(first["model"] == "gemini-3.5-flash-lite" and first["images"] == 3
          and first["extra"].get("generation_config") == {"thinking_level": "high", "seed": first["photos_seed"]}
          and first["extra"].get("store") is False,
          "...production's request: gemini-3.5-flash-lite, thinking 'high', the photos' seed (GEMINI_SEED=photos), "
          "store off", {k: first[k] for k in ("model", "images", "extra")})
    asked = plate_question(out, sent)
    check(out.sent[-1] == tg.PLATE_ASK.format(plate=TYPED_PLATE) and set(asked) == {tg.PLATE_YES, tg.PLATE_FIX},
          f"...then the plate question: 'Is {TYPED_PLATE} right?' [Yes, it's right] [Fix the plate]", out.sent[-1])
    check(not any(READ_PLATE in s for s in out.sent) and not any(READ_PLATE in str(e) for e in out.summary_edits),
          "...the plate read off the photos is never shown in the chat")
    session = state.find_session(str(ANN_CHAT))
    check(session.draft.vehicle_info.plate_number == TYPED_PLATE
          and session.draft.plate_check == {"plate": TYPED_PLATE, "confirmed": False},
          "...the draft keeps the typed plate and carries the plate check", session.draft.plate_check)
    check(not filed() and not cases(ann), "...no case yet (not even a draft row)")

    await step(out, "tap Fix the plate", tap(out, asked[tg.PLATE_FIX]))
    check(out.edits[-1] == (tg.PLATE_TYPE_IT, None), "...'Please type the correct number plate'", out.edits[-1:])
    sent = len(out.sent)
    await step(out, f"type {FIXED_PLATE!r}", text(out, FIXED_PLATE.lower().replace(" ", "")))
    said = out.sent[sent:]
    check(said[:2] == [tg.PLATE_SET.format(plate=FIXED_PLATE), "✍️ Updating the draft (3 photos)… about 1 min"]
          and len(Gemini.requests) == 2 and not plate_question(out, sent),
          f"...'Plate set to: {FIXED_PLATE}', one redraft, no second question", said)
    session = state.find_session(str(ANN_CHAT))
    check(session.draft.vehicle_info.plate_number == FIXED_PLATE
          and session.draft.plate_check == {"plate": FIXED_PLATE, "confirmed": True},
          "...the draft: the plate typed, its check confirmed (the photos still differ)", session.draft.plate_check)
    check(Gemini.requests[1]["extra"]["generation_config"]["seed"] == first["photos_seed"],
          "...the same photos: the same seed", Gemini.requests[1]["extra"])

    Gemini.drop = "Left Tail Lamp"
    sent = len(out.sent)
    await step(out, "words about the boot lid (the re-read drops the tail lamp)", text(out, "the boot lid dent is deep"))
    Gemini.drop = None
    session = state.find_session(str(ANN_CHAT))
    check(len(Gemini.requests) == 3 and summary_parts(session) == ["Rear Bumper", "Boot Lid", "Left Tail Lamp"]
          and "Left Tail Lamp" in out.sent[-1],
          "...F6 on: the tail lamp the words don't name is kept, in the draft and the summary", summary_parts(session))
    check(session.draft.description == AI_STORY, "...F5 off: the story is the AI's own, word for word",
          session.draft.description)
    check(not filed() and not cases(ann), "...still no case")

    PDF_HTML.clear()
    sent = len(out.sent)
    await step(out, "tap Confirm & save", tap(out, "confirm"))
    said = out.sent[sent:]
    rows = cases(ann)
    check(len(rows) == 1 and rows[0].status == "confirmed" and len(rows[0].photo_paths) == 3 and rows[0].pdf_path,
          "...one case filed, with its 3 photos and its PDF", [(r.status, len(r.photo_paths)) for r in rows])
    case = rows[0] if rows else None
    check(said[0] == tg.SAVING and said[-1].startswith("✅ Your report is ready\nREF-")
          and set(out.buttons(sent)) >= {tg.GET_PDF, tg.OPEN_IN_CARLINK},
          "...'Saving your report…', then 'Your report is ready' with [📄 Get PDF here] [🔗 Open in Carlink]", said)
    if case is None:
        return
    data = case.data
    check(data["vehicle_info"]["plate_number"] == FIXED_PLATE
          and data.get("plate_check") == {"plate": FIXED_PLATE, "confirmed": True}
          and [d["part"] for d in data["damage_summary"]] == ["Rear Bumper", "Boot Lid", "Left Tail Lamp"]
          and data["description"] == AI_STORY,
          "...filed as shown: the plate typed and its confirmed check, the 3 parts, the AI's story",
          (data["vehicle_info"].get("plate_number"), data.get("plate_check")))
    check((data.get("knowledge") or {}).get("profile") == PROD_PROFILE_ID,
          "...the filed case's knowledge stamp: production's profile id", data.get("knowledge"))
    runs = runs_of(case.id)
    check(len(runs) == 3 and all((r.knowledge or {}).get("profile") == PROD_PROFILE_ID for r in runs)
          and all(r.channel == "telegram" and r.status == "ok" for r in runs),
          "...its 3 AI runs (draft, redraft, redraft): logged, each stamped with production's profile id",
          [(r.kind, r.status, (r.knowledge or {}).get("profile")) for r in runs])
    html = PDF_HTML[-1] if PDF_HTML else ""
    check(html.count("Plate check:") == 1 and renderer.PLATE_CHECK_LINE + renderer.PLATE_CHECK_CONFIRMED in html
          and READ_PLATE not in html,
          "...its PDF: one plate check line, '(reporter confirmed the plate given)', never the plate read")
    check(state.find_session(str(ANN_CHAT)).draft is None, "...the chat's draft is gone (it can't be filed twice)")

    pdf_tap = out.buttons(sent)[tg.GET_PDF]
    await step(out, "tap Get PDF here", tap(out, pdf_tap))
    check(len(out.documents) == 1 and out.documents[0][0] == tg_pdf.file_name(tg_pdf.case_ref(case.id, data))
          and out.documents[0][1].startswith(b"%PDF-") and "TST" not in out.documents[0][0],
          "...the PDF in the chat, named by its reference (never the plate)", out.documents[:1] and out.documents[0][0])
    check(any(e.action == "exported" for e in audit_of(case.id)), "...recorded on the case's history as sent")
    await step(out, "tap Confirm again on the old summary", tap(out, "confirm"))
    check(out.sent[-1] == tg.NOTHING_TO_CONFIRM and len(cases(ann)) == 1,
          "...'Nothing to confirm yet' -- the case is not filed twice", out.sent[-1])
    reads, sent = len(Gemini.requests), len(out.sent)
    await tap(out, "body_SUV")
    check(len(Gemini.requests) == reads and out.sent[sent:] == [tg.NOTHING_OPEN] and len(cases(ann)) == 1
          and state.find_session(str(ANN_CHAT)).draft is None,
          "QA-G2-5 fixed: the filed draft's old [SUV] button, tapped after the save: 'Nothing open to change. Send "
          "photos to start a report.' -- no AI request, no draft made of nothing", out.sent[sent:])
    await command(out, tg.cancel_command, "/cancel")


# --- 2. words that look like a Confirm ----------------------------------------------

BEN_CHAT = 5102


async def draft_for(out: Outbox, plate: str = TYPED_PLATE) -> None:
    await command(out, tg.start, "/start")
    for _ in range(3):
        await photo(out)
    await text(out, TEMPLATE_REPLY.replace(TYPED_PLATE, plate))


async def confirm_words() -> None:
    print("2. typed words that look like a Confirm, in the wrong state")
    ben = make_person("Ben Leakville", "benqa", BEN_CHAT)
    out = Outbox(BEN_CHAT)
    await draft_for(out)
    check(plate_question(out) and not cases(ben), "(the plate question is open; no case)")
    await text(out, "yes")
    check(out.sent[-1] == tg.PLATE_NOTED_TYPED.format(plate=TYPED_PLATE) and not cases(ben),
          "'yes' while the plate question is open: it answers the question, nothing filed", out.sent[-1])

    # FINDING QA-G2-3: "Take ... off the list?" asked (the words firmly say a
    # part is out, the re-read kept it); "yes" typed: a Confirm, filed now.
    tg._told_at.clear()
    out = Outbox(BEN_CHAT)
    await draft_for(out, plate=READ_PLATE)  # the plate read is the plate typed: no plate question
    check(not plate_question(out), "(the plate typed is the plate read: no plate question)")
    sent = len(out.sent)
    await text(out, "the boot lid is not damaged")
    asked = [s for s in out.sent[sent:] if s == tg.REMOVE_ASK.format(part="Boot Lid")]
    check(asked and "Boot Lid" in summary_parts(state.find_session(str(BEN_CHAT))),
          "'the boot lid is not damaged', the re-read keeping it: 'Take Boot Lid off the list?'", out.sent[sent:])
    question_id = out.ids[out.sent.index(tg.REMOVE_ASK.format(part="Boot Lid"), sent)]
    before, sent, reads = len(cases(ben)), len(out.sent), len(Gemini.requests)
    await text(out, "yes")
    session = state.find_session(str(BEN_CHAT))
    check(len(cases(ben)) == before and "Boot Lid" not in summary_parts(session) and len(Gemini.requests) == reads,
          "QA-G2-3 fixed: 'yes' typed while 'Take Boot Lid off the list?' is open (no plate question) answers the "
          "question -- the Boot Lid off the draft, nothing filed, no AI call", [r.status for r in cases(ben)])
    undo = out.buttons(sent)
    check(out.sent[sent:] == [tg.LIST_ANSWERED.format(answer=tg.REMOVE_DONE.format(part="Boot Lid"))]
          and list(undo) == [tg.REMOVE_UNDO],
          "...said below: 'Removed: Boot Lid', how to file, and [↩ Undo]", out.sent[sent:])
    edits = {mid: (words, markup) for mid, words, markup in out.summary_edits}
    check(edits.get(question_id) == (tg.REMOVE_DONE.format(part="Boot Lid"), None)
          and any("Boot Lid" not in words and "Rear Bumper" in words for _, words, _ in out.summary_edits),
          "...the question edited in place (its buttons gone, as a tap leaves it) and the summary without the Boot Lid",
          out.summary_edits[-2:])
    await tap(out, undo[tg.REMOVE_UNDO])
    check("Boot Lid" in summary_parts(state.find_session(str(BEN_CHAT))), "...[↩ Undo] puts it back")
    sent = len(out.sent)
    await text(out, "yes")
    check(len(cases(ben)) == before + 1 and out.sent[sent] == tg.SAVING,
          "...answered, a 'yes' is a Confirm again, as before: the case is filed", out.sent[sent:sent + 1])

    # "no" to the one open question: kept, nothing filed, no AI call.
    tg._told_at.clear()
    out = Outbox(BEN_CHAT)
    await draft_for(out, plate=READ_PLATE)
    await text(out, "the boot lid is not damaged")
    before, sent, reads = len(cases(ben)), len(out.sent), len(Gemini.requests)
    await text(out, "No")
    check(out.sent[sent:] == [tg.LIST_ANSWERED.format(answer=tg.REMOVE_KEPT.format(part="Boot Lid"))]
          and "Boot Lid" in summary_parts(state.find_session(str(BEN_CHAT))) and len(cases(ben)) == before
          and len(Gemini.requests) == reads,
          "'No' typed to the open question: 'Kept: Boot Lid' -- not read as words (no redraft), nothing filed",
          out.sent[sent:])
    await command(out, tg.cancel_command, "/cancel")

    # "keep it" to "Put Boot Lid back on the list?": either meaning (review
    # L3 of PR #151) -- asked to tap, nothing changed.
    out = Outbox(BEN_CHAT)
    await draft_for(out, plate=READ_PLATE)
    await text(out, "the boot lid is not damaged")
    await text(out, "yes")
    sent = len(out.sent)
    await text(out, "put back the boot lid")
    check(tg.RETURN_ASK.format(part="Boot Lid") in out.sent[sent:]
          and "Boot Lid" not in summary_parts(state.find_session(str(BEN_CHAT))),
          "(the Boot Lid taken off, words that seem to put it back: 'Put Boot Lid back on the list?')", out.sent[sent:])
    before, sent, reads = len(cases(ben)), len(out.sent), len(Gemini.requests)
    await text(out, "keep it")
    check(out.sent[sent:] == [tg.LIST_TAP_IT] and "Boot Lid" not in summary_parts(state.find_session(str(BEN_CHAT)))
          and len(cases(ben)) == before and len(Gemini.requests) == reads,
          "'keep it' to 'Put Boot Lid back on the list?': 'Tap Yes or No...' -- not 'Left off' (it could mean "
          "either), nothing changed, nothing filed, no AI call", out.sent[sent:])
    sent = len(out.sent)
    await text(out, "yes")
    check(out.sent[sent:sent + 1] == [tg.LIST_ANSWERED.format(answer=tg.REMOVE_UNDONE.format(part="Boot Lid"))]
          and "Boot Lid" in summary_parts(state.find_session(str(BEN_CHAT))) and len(cases(ben)) == before,
          "...'yes' to it: put back, nothing filed", out.sent[sent:])
    await command(out, tg.cancel_command, "/cancel")

    # Two questions open: which one a "yes" answers isn't known.
    out = Outbox(BEN_CHAT)
    await draft_for(out, plate=READ_PLATE)
    sent = len(out.sent)
    await text(out, "the boot lid is not damaged and the left tail lamp is not damaged")
    asked = [s for s in out.sent[sent:] if s.startswith("Take ")]
    before, sent = len(cases(ben)), len(out.sent)
    await text(out, "ok")
    session = state.find_session(str(BEN_CHAT))
    check(len(asked) == 2 and out.sent[sent:] == [tg.LIST_TAP_IT] and len(cases(ben)) == before
          and {"Boot Lid", "Left Tail Lamp"} <= set(summary_parts(session)),
          "two questions open, 'ok' typed: 'Tap Yes or No on each question above...' -- nothing changed, nothing "
          "filed", (asked, out.sent[sent:]))
    sent = len(out.sent)
    await text(out, "confirm")
    check(len(cases(ben)) == before + 1 and out.sent[sent] == tg.SAVING,
          "...while 'confirm' still files it as it is", out.sent[sent:sent + 1])


# --- 3. a restart in the middle of a chat ---------------------------------------------

class Killed(BaseException):
    """The process ends here: no `except Exception` runs (a real kill runs
    no handler at all; `finally` blocks running here is kinder than that)."""


class StartupBot:
    """The bot at start-up: what it sends by itself (_after_restart)."""

    def __init__(self):
        self.sent: list = []

    async def send_message(self, chat_id=None, text=None, **_kw):
        self.sent.append((chat_id, text))


async def restart() -> StartupBot:
    """What a restart leaves: the database and the storage folder (the
    server's volumes); every chat's state, lock, timer and budget in memory
    gone. Then the bot's own start-up step for the chats
    (telegram._post_init's _after_restart)."""
    for session in list(state._sessions.values()):
        task = getattr(session, "album_ack", None)
        if task is not None and not task.done():
            task.cancel()
    state._sessions.clear()
    tg_common._chat_locks.clear()
    tg_common._told_at.clear()
    tg._watchers.clear()
    tg._detecting.clear()
    tg._buckets.reset()
    tg_pdf._recent.clear()
    bot = StartupBot()
    await tg._after_restart(bot)
    return bot


def marker(chat: int) -> Path:
    """The chat's open-report marker (tg_common._mark_open, QA-G2-4)."""
    return Path(settings.storage_dir, "tmp", tg_common.OPEN_FOLDER, str(chat))


CAL_CHAT, DOT_CHAT, EVE_CHAT, FAY_CHAT = 5103, 5104, 5105, 5106


async def restart_after_draft() -> None:
    print("3a. a restart after the draft is shown (the plate question open)")
    cal = make_person("Cal Leakville", "calqa", CAL_CHAT)
    out = Outbox(CAL_CHAT)
    await draft_for(out)
    session = state.find_session(str(CAL_CHAT))
    temp_photos = list(session.photo_paths)
    old = out.buttons()
    check(tg.CONFIRM_BUTTON in old and tg.PLATE_YES in old and "SUV" in old,
          "(the draft's [Confirm & save], its car-type row and the plate question's buttons are in the chat)", list(old))
    reads = len(Gemini.requests)
    check(marker(CAL_CHAT).is_file() and marker(CAL_CHAT).read_text() == Path(temp_photos[0]).name,
          "(the open report's marker: the chat's id, holding only its first photo's random temp name)",
          marker(CAL_CHAT).is_file() and marker(CAL_CHAT).read_text())
    bot = await restart()
    check(bot.sent == [] and marker(CAL_CHAT).is_file(),
          "at start-up: nothing sent (the light path tells the chat at its next message, QA-G2-4); its marker kept",
          bot.sent)

    sent = len(out.sent)
    await tap(out, "confirm")
    check(out.sent[sent:] == [tg.CHAT_FULL_RESTARTED_DROPPED] and not cases(cal) and not marker(CAL_CHAT).exists(),
          "QA-G2-4 fixed: the old [Confirm & save], the chat's first update since the restart: 'The Carlink bot was "
          "restarted, so the report you were working on here was stopped. Please send its photos again' -- nothing "
          "filed, the marker gone", out.sent[sent:])
    await tap(out, old[tg.PLATE_YES])
    check(out.sent[-1] == tg.PLATE_STALE and not cases(cal),
          "the old plate question's Yes: 'That question is out of date – nothing was changed.'", out.sent[-1])
    await text(out, "the boot lid is dented too")
    check(out.sent[-1] == tg.PHOTO_FIRST and not cases(cal) and len(Gemini.requests) == reads,
          "a correction typed after that: 'Send a photo of the damage first...' -- no AI request", out.sent[-1])
    check(out.sent.count(tg.CHAT_FULL_RESTARTED_DROPPED) == 1, "...the restart said once, not at every message")

    sent = len(out.sent)
    await tap(out, old["SUV"])
    check(len(Gemini.requests) == reads and out.sent[sent:] == [tg.NOTHING_OPEN],
          "QA-G2-5 fixed: the old [SUV] button after the restart: 'Nothing open to change...' -- no AI request, no "
          "draft made of nothing", out.sent[sent:])
    await tap(out, "confirm")
    check(not cases(cal) and out.sent[-1] == tg.NOTHING_TO_CONFIRM,
          "...and [Confirm & save]: 'Nothing to confirm yet' -- nothing filed", out.sent[-1])

    await tap(out, "noop")  # an unknown button: nothing
    sent = len(out.sent)
    await command(out, tg.cancel_command, "/cancel")
    await photo(out)
    check(out.sent[sent:] == [tg.CANCELLED, "📸 Got 1 photo. Send more, or tell me what happened.", flow.TEMPLATE_PROMPT],
          "/cancel, then a photo: a new report starts plainly ('Got 1 photo', the template)", out.sent[sent:])
    check(all(Path(p).exists() for p in temp_photos), "the lost draft's 3 photos are still in the temp folder ...")
    cleanup.sweep(datetime.now(timezone.utc) + timedelta(days=2))
    check(not any(Path(p).exists() for p in temp_photos),
          "...and the clean-up sweep removes them after a day (storage/tmp, by age)")


async def restart_while_reading() -> None:
    print("3b. a restart while the AI reads the photos")
    dot = make_person("Dot Leakville", "dotqa", DOT_CHAT)
    out = Outbox(DOT_CHAT)
    await command(out, tg.start, "/start")
    for _ in range(3):
        await photo(out)
    gate, Gemini.entered = threading.Event(), threading.Event()
    Gemini.gate = gate
    report_id = tg._case_id_for(state.find_session(str(DOT_CHAT)))
    task = asyncio.create_task(text(out, TEMPLATE_REPLY))
    end = time.monotonic() + 30
    while not Gemini.entered.is_set():
        assert time.monotonic() < end and not task.done(), "the read never started"
        await asyncio.sleep(0.01)
    check(out.sent[-1] == "✍️ Reading 3 photos… about 1 min", "the progress line is out; the read is under way",
          out.sent[-1])
    task.cancel()  # the process ends with the read under way
    try:
        await task
    except asyncio.CancelledError:
        pass
    shown = len(out.sent)
    bot = await restart()
    gate.set()  # the old read's thread ends (its answer has nowhere to go)
    end = time.monotonic() + 30
    while not runs_of(report_id) or any(r.status == "running" for r in runs_of(report_id)):
        assert time.monotonic() < end, "the old read's thread never ended"
        await asyncio.sleep(0.01)
    check(not cases(dot) and len(out.sent) == shown and bot.sent == [],
          "no case, and no draft ever reaches the chat (the last thing shown: 'Reading 3 photos…')")
    await text(out, "hello? is it done")
    check(out.sent[shown:] == [tg.CHAT_FULL_RESTARTED_DROPPED] and not cases(dot),
          "QA-G2-4 fixed: their next message is told the bot was restarted and to send the photos again (it used to "
          "get 'Send a photo of the damage first', the wait unexplained)", out.sent[shown:])
    await text(out, "ok")
    check(out.sent[-1] == tg.PHOTO_FIRST and not cases(dot), "...and the one after: 'Send a photo of the damage first'",
          out.sent[-1])


async def restart_in_render() -> None:
    print("3c. a restart while Confirm & save renders the PDF")
    eve = make_person("Eve Leakville", "eveqa", EVE_CHAT)
    out = Outbox(EVE_CHAT)
    await draft_for(out)
    report_id = tg._case_id_for(state.find_session(str(EVE_CHAT)))

    def killed_in_render(html, output_path, slot_wait=None):
        raise Killed()

    sent = len(out.sent)
    with mock.patch.object(renderer, "html_to_pdf", killed_in_render):
        try:
            await tap(out, "confirm")
        except Killed:
            pass
    check(out.sent[sent:] == [tg.SAVING], "the person saw 'Saving your report… I'll send it here when it's ready.'",
          out.sent[sent:])
    await restart()
    check(not cases(eve) and not [e for e in audit_of(report_id) if e.action == "created"],
          "no case row (not even a half-filed 'intake' one) and no 'created' history entry")
    left = incident_folders(report_id)
    photos_left = [p for f in left for p in (f / "photos").glob("photo_*")]
    check(left and photos_left and all((f / files.SAVING_MARKER).is_file() for f in left),
          f"the cut-off save left its photo copies ({len(photos_left)} files) and its marker, no case row",
          [str(p.relative_to(settings.storage_dir)) for p in photos_left])
    cleanup.sweep(datetime.now(timezone.utc) + timedelta(hours=2))
    check(all(p.exists() for p in photos_left),
          "...a clean-up within 12 hours keeps them: a save may still be under way")
    cleanup.sweep(datetime.now(timezone.utc) + timedelta(hours=13))
    check(not any(p.exists() for p in photos_left) and not incident_folders(report_id) and not cases(eve),
          "QA-G2-6 fixed: the clean-up 12 hours on removes the cut-off save's folder, photos and all (they used "
          "to stay for ever: nothing removed them, and retention starts from case rows)",
          [str(p.relative_to(settings.storage_dir)) for p in photos_left if p.exists()])
    sent = len(out.sent)
    await tap(out, "confirm")
    check(out.sent[sent:] == [tg.CHAT_FULL_RESTARTED_DROPPED] and not cases(eve),
          "after the restart, [Confirm & save]: told the bot was restarted -- the report must be sent again "
          "(QA-G2-4; nothing filed)", out.sent[sent:])
    await tap(out, "confirm")
    check(out.sent[-1] == tg.NOTHING_TO_CONFIRM and not cases(eve), "...and again: 'Nothing to confirm yet'",
          out.sent[-1])


async def restart_after_save() -> None:
    print("3d. a restart after the case is saved, before the answer")
    fay = make_person("Fay Leakville", "fayqa", FAY_CHAT)
    out = Outbox(FAY_CHAT)
    await draft_for(out)

    async def killed_before_answer(*_a, **_kw):
        raise Killed()

    sent = len(out.sent)
    with mock.patch.object(tg, "_say_saved", killed_before_answer):
        try:
            await tap(out, "confirm")
        except Killed:
            pass
    await restart()
    rows = cases(fay)
    check(len(rows) == 1 and rows[0].status == "confirmed" and len(rows[0].photo_paths) == 3 and rows[0].pdf_path
          and Path(rows[0].pdf_path).exists(),
          "the case is filed whole: confirmed, its 3 photos and its PDF (never half)", [r.status for r in rows])
    check(out.sent[sent:] == [tg.SAVING], "the person saw only 'Saving your report…'", out.sent[sent:])
    folders = incident_folders(rows[0].id) if rows else []
    kept = [p for f in folders for p in f.rglob("*") if p.is_file()]
    cleanup.sweep(datetime.now(timezone.utc) + timedelta(days=2))
    check(folders and not any((f / files.SAVING_MARKER).exists() for f in folders) and kept
          and all(p.exists() for p in kept),
          "its folder: no saving marker once the row is saved, and every file kept by the clean-up (QA-G2-6 never "
          "touches a saved case)", len(kept))
    await tap(out, "confirm")
    check(out.sent[-1] == tg.NOTHING_TO_CONFIRM and len(cases(fay)) == 1,
          "the old [Confirm & save]: 'Nothing to confirm yet' -- not filed twice (it was saved: no restart note)",
          out.sent[-1])
    await command(out, tg.myreports_command, "/myreports")
    listed = out.buttons(len(out.sent) - 1)
    check(out.sent[-1].startswith("Your last 1 report") and any(d == tg_pdf.tap_data(rows[0].id) for d in listed.values()),
          "/myreports lists it with its PDF button: the person can find what was saved", out.sent[-1])


# --- 4. the fixes' edges -----------------------------------------------------------

GIL_CHAT = 5107
F3 = "The photos for this draft are no longer on the server. Please send them again, then confirm."


async def restart_markers() -> None:
    print("4a. the restart note: only for a report a restart stopped (QA-G2-4)")
    make_person("Gil Leakville", "gilqa", GIL_CHAT)
    out = Outbox(GIL_CHAT)
    await command(out, tg.start, "/start")
    await photo(out)
    check(marker(GIL_CHAT).is_file(), "(one photo sent: the report's marker)")
    await command(out, tg.cancel_command, "/cancel")
    check(not marker(GIL_CHAT).exists(), "/cancel: the report ends, and its marker with its photos")
    await restart()
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.PHOTO_FIRST], "a restart after /cancel: no restart note, as before", out.sent[sent:])

    await photo(out)
    await restart()
    await command(out, tg.start, "/start")
    check(not marker(GIL_CHAT).exists(), "a restart, then /start first: the stopped report's marker goes")
    await restart()
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.PHOTO_FIRST], "...so a later restart tells nothing", out.sent[sent:])

    await photo(out)
    await restart()
    sent = len(out.sent)
    await photo(out)
    check(out.sent[sent:] == [tg.CHAT_FULL_RESTARTED_DROPPED, "📸 Got 1 photo. Send more, or tell me what happened.",
                              flow.TEMPLATE_PROMPT] and marker(GIL_CHAT).is_file(),
          "a photo first after a restart: told, then it starts the new report, with its own marker", out.sent[sent:])

    Path(state.find_session(str(GIL_CHAT)).photo_paths[0]).unlink()  # as the api's day-old clean-up does
    await restart()
    check(not marker(GIL_CHAT).exists(), "a marker whose photo has gone: removed at start-up, nothing left to tell")
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.PHOTO_FIRST], "...and the chat isn't told", out.sent[sent:])

    await photo(out)
    with mock.patch("app.intake.telegram_bridge.sweep_orphans",
                    return_value=[("made-up-draft", "dropped", str(GIL_CHAT))]):
        bot = await restart()
    check(bot.sent == [(str(GIL_CHAT), tg.CHAT_FULL_RESTARTED_DROPPED)] and not marker(GIL_CHAT).exists(),
          "a chat told at start-up (a chat-owned draft let go): its marker goes", bot.sent)
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.PHOTO_FIRST], "...so it isn't told twice", out.sent[sent:])


async def old_buttons_and_gone_photos() -> None:
    print("4b. an old button on photos with no draft yet (QA-G2-5); a draft's photos gone (F3)")
    gil = cases_owner(GIL_CHAT)
    out = Outbox(GIL_CHAT)
    await command(out, tg.start, "/start")
    await photo(out)
    reads = len(Gemini.requests)
    for data in ("side_left", "ins_aig", "body_Van"):
        sent = len(out.sent)
        await tap(out, data)
        check(out.sent[sent:] == [tg.BUTTON_FROM_EARLIER] and len(Gemini.requests) == reads,
              f"photos, no draft yet, an old [{data}]: 'That button is from an earlier report...' -- no AI request",
              out.sent[sent:])
    session = state.find_session(str(GIL_CHAT))
    check(session.vehicle_body_type is None and session.damaged_side is None and session.insurer_name is None
          and not session.pending_edits, "...and nothing of it kept for the new report")
    await text(out, TEMPLATE_REPLY)
    session = state.find_session(str(GIL_CHAT))
    check(session.draft is not None and len(Gemini.requests) == reads + 1, "(the details: the draft, one request)")
    for path in session.photo_paths:
        Path(path).unlink()
    await tap(out, "confirm")
    check(out.sent[-1] == F3 and not cases(gil),
          "a draft whose photos are gone from the server: 'The photos for this draft are no longer on the server...'",
          out.sent[-1])
    await command(out, tg.cancel_command, "/cancel")

    # Only the first photo gone at Confirm (review L2 of PR #151): the save
    # goes on with the rest, and the report's marker follows them -- it
    # named the photo that's gone, so a restart then told no one.
    await photo(out)
    await photo(out)
    await text(out, TEMPLATE_REPLY)
    session = state.find_session(str(GIL_CHAT))
    gone, left = session.photo_paths
    Path(gone).unlink()

    def killed_in_render(html, output_path, slot_wait=None):
        raise Killed()

    with mock.patch.object(renderer, "html_to_pdf", killed_in_render):
        try:
            await tap(out, "confirm")
        except Killed:
            pass
    check(marker(GIL_CHAT).read_text(encoding="utf-8") == Path(left).name,
          "the first photo gone at Confirm: the report's marker names the photo left", marker(GIL_CHAT).read_text())
    await restart()
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.CHAT_FULL_RESTARTED_DROPPED] and not cases(gil),
          "...so a restart in that save is told at the next message (it used to tell no one)", out.sent[sent:])
    await command(out, tg.cancel_command, "/cancel")


async def day_used_up_company_key() -> None:
    print("4c. today's AI allowance used up on the company key's drafting models (QA-G3-3)")
    from app.ai import allowance
    from app.ai.keys import AiActor, resolve_keys

    gil = cases_owner(GIL_CHAT)
    out = Outbox(GIL_CHAT)
    fingerprint = resolve_keys(AiActor.cli())[0].fingerprint
    for model in PROD_PROFILE["gemini_model_chain"].split(","):
        allowance.mark_spent(fingerprint, model)
    try:
        when = tg._reset_words(allowance.next_reset())
        await command(out, tg.start, "/start")
        reads, sent = len(Gemini.requests), len(out.sent)
        await photo(out)
        check(out.sent[sent] == tg._day_used_up_text(tg.DAY_USED_UP_AHEAD, allowance.next_reset())
              and len(Gemini.requests) == reads,
              f"the report's first photo: 'Today's free AI allowance is used up... until {when} (Malaysia time)' -- "
              "nothing sent", out.sent[sent:])
        sent = len(out.sent)
        await text(out, TEMPLATE_REPLY)
        session = state.find_session(str(GIL_CHAT))
        check(out.sent[-1] == tg._day_used_up_text(tg.DAY_USED_UP, allowance.next_reset())
              and len(Gemini.requests) == reads
              and session.draft is None and len(session.photo_paths) == 1 and not cases(gil),
              "the details anyway: 'used up, so I couldn't make the draft... works again after ...' -- nothing sent, "
              "the photo kept, nothing filed", out.sent[sent:])
    finally:
        allowance.clear()
    await text(out, TEMPLATE_REPLY)
    check(state.find_session(str(GIL_CHAT)).draft is not None and len(Gemini.requests) == reads + 1,
          "the allowance back: the same words make the draft")
    await command(out, tg.cancel_command, "/cancel")


HAL_CHAT = 5108


async def slow_save() -> None:
    print("4e. a save that outlives the clean-up's age (review M1 of PR #151)")
    hal = make_person("Hal Leakville", "halqa", HAL_CHAT)
    out = Outbox(HAL_CHAT)

    def swept_in_render(hours: int):
        def render(html, output_path, slot_wait=None):
            cleanup.sweep(datetime.now(timezone.utc) + timedelta(hours=hours))
            keep_html(html, output_path, slot_wait)
        return render

    def on_disk(row) -> list:
        return [p for p in row.photo_paths if Path(settings.storage_dir, p).is_file()]

    await draft_for(out)
    with mock.patch.object(renderer, "html_to_pdf", swept_in_render(2)):
        await tap(out, "confirm")
    rows = cases(hal)
    check(len(rows) == 1 and rows[0].status == "confirmed" and len(rows[0].photo_paths) == 3
          and len(on_disk(rows[0])) == 3 and rows[0].pdf_path and Path(rows[0].pdf_path).exists()
          and out.sent[-1].startswith("✅ Your report is ready"),
          "a clean-up 2 hours on, while the PDF renders (a render past the old 1-hour age): nothing deleted -- the "
          "case filed with its 3 photos and its PDF", [(r.status, len(r.photo_paths), len(on_disk(r))) for r in rows])

    await draft_for(out)
    session = state.find_session(str(HAL_CHAT))
    report_id = tg._case_id_for(session)
    sent = len(out.sent)
    with mock.patch.object(renderer, "html_to_pdf", swept_in_render(13)):
        await tap(out, "confirm")
    session = state.find_session(str(HAL_CHAT))
    check(len(cases(hal)) == 1 and out.sent[sent:] == [tg.SAVING, tg.NOT_SAVED] and session.draft is not None
          and len(session.photo_paths) == 3 and all(Path(p).exists() for p in session.photo_paths)
          and not incident_folders(report_id),
          "forced, a clean-up 13 hours on takes the save's files in the render: 'Sorry, the report wasn't saved. "
          "Your draft is kept...' -- no case filed without its photos, the draft and its photos kept, nothing left "
          "on disk", out.sent[sent:])
    await tap(out, "confirm")
    rows = [r for r in cases(hal) if r.id == report_id]
    check(len(cases(hal)) == 2 and rows and len(on_disk(rows[0])) == 3 and out.sent[-1].startswith("✅ Your report"),
          "...[Confirm & save] again: filed, its 3 photos copied again", [(r.status, len(on_disk(r))) for r in rows])


async def slow_photo_copy() -> None:
    print("4g. the saving marker touched once the photos are in (review R2-L2 of PR #151)")
    hal = cases_owner(HAL_CHAT)
    out = Outbox(HAL_CHAT)
    await draft_for(out)
    report_id = tg._case_id_for(state.find_session(str(HAL_CHAT)))
    before = len(cases(hal))
    real_save_photo = tg.save_photo

    def slow_save_photo(report_id, source, index):
        stored = real_save_photo(report_id, source, index)
        if index == 1:  # a copy that took 14 hours, as the marker's clock sees it
            old = (datetime.now(timezone.utc) - timedelta(hours=14)).timestamp()
            os.utime(files.incident_dir(report_id) / files.SAVING_MARKER, (old, old))
        return stored

    def swept_in_render(html, output_path, slot_wait=None):
        cleanup.sweep()
        keep_html(html, output_path, slot_wait)

    with mock.patch.object(tg, "save_photo", slow_save_photo), \
            mock.patch.object(renderer, "html_to_pdf", swept_in_render):
        await tap(out, "confirm")
    rows = cases(hal)
    newest = next((r for r in rows if r.id == report_id), None)
    check(len(rows) == before + 1 and newest and len(
        [p for p in newest.photo_paths if Path(settings.storage_dir, p).is_file()]) == 3
          and out.sent[-1].startswith("✅ Your report"),
          "photos that took 14 hours to copy (the marker's clock): the marker is touched once they are in, so a "
          "clean-up in the render keeps them -- the case filed with its 3 photos", out.sent[-2:])


async def killed_after_row() -> None:
    print("4f. the bot killed right after the case row is saved (review L1 of PR #151)")
    hal = cases_owner(HAL_CHAT)
    out = Outbox(HAL_CHAT)
    await draft_for(out)
    before = len(cases(hal))

    def killed(*_a, **_kw):
        raise Killed()

    with mock.patch.object(tg, "unmark_saving", killed):
        try:
            await tap(out, "confirm")
        except Killed:
            pass
    await restart()
    check(len(cases(hal)) == before + 1 and not marker(HAL_CHAT).exists(),
          "the case saved, the chat's open-report marker gone with its photos before anything else")
    sent = len(out.sent)
    await text(out, "hello")
    check(out.sent[sent:] == [tg.PHOTO_FIRST],
          "the next message: no 'the report you were working on was stopped' -- it was saved", out.sent[sent:])


def sweep_safety() -> None:
    print("4d. the clean-up of cut-off saves never touches what it didn't mark, nor a saved case (QA-G2-6)")
    later = datetime.now(timezone.utc) + timedelta(days=40)
    stranger = files.incident_dir("made-up-unmarked-case")
    (stranger / "photos" / "photo_01.jpg").write_bytes(b"not ours")
    saved = cases(cases_owner(ANN_CHAT))[0]
    files.mark_saving(saved.id)
    kept = [p for f in incident_folders(saved.id) for p in f.rglob("*") if p.is_file() and p.name != files.SAVING_MARKER]
    cleanup.sweep(later)
    check((stranger / "photos" / "photo_01.jpg").exists(), "a folder with no case row and no marker: kept")
    check(kept and all(p.exists() for p in kept) and not any(
        (f / files.SAVING_MARKER).exists() for f in incident_folders(saved.id)),
        "a marker left in a saved case's folder: the marker goes, every file kept")
    files.mark_saving(saved.id)
    removed = cleanup.sweep_unfinished_saves(later)
    check(removed == 0 and kept and all(p.exists() for p in kept),
          "...and the clean-up counts nothing removed for it", removed)
    # A failed save, an hour and more ago, in an earlier month's folder, and
    # a Confirm again under way now, in this month's: the same id, no row.
    now = datetime.now(timezone.utc)
    retried = "made-up-retried-save"
    first_month = 1 if now.month != 1 else 2
    earlier = Path(settings.storage_dir) / "incidents" / f"{now.year:04d}" / f"{first_month:02d}" / retried
    (earlier / "photos").mkdir(parents=True)
    (earlier / "photos" / "photo_01.jpg").write_bytes(b"first try")
    (earlier / files.SAVING_MARKER).touch()
    hours_ago = (now - timedelta(hours=14)).timestamp()
    os.utime(earlier / files.SAVING_MARKER, (hours_ago, hours_ago))
    files.mark_saving(retried)
    (files.incident_dir(retried) / "photos" / "photo_01.jpg").write_bytes(b"second try")
    both = [p for f in incident_folders(retried) for p in (f / "photos").glob("photo_*")]
    removed = cleanup.sweep_unfinished_saves(now)
    check(len(both) == 2 and all(p.exists() for p in both) and removed == 0,
          "a save under way now in this month's folder: neither month's files are touched, though the "
          "earlier month's marker is hours old", (removed, [str(p.relative_to(settings.storage_dir)) for p in both]))
    removed = cleanup.sweep_unfinished_saves(now + timedelta(hours=13))
    check(removed == 1 and not incident_folders(retried),
          "...and 12 hours after the last try, still no case row: both folders go", removed)

    # A delete that fails part-way (review L6 of PR #151): the photos can't
    # go this time, the rest can -- the marker must stay for the next pass.
    stuck = "made-up-stuck-save"
    files.mark_saving(stuck)
    folder = files.incident_dir(stuck)
    (folder / "photos" / "photo_01.jpg").write_bytes(b"stuck")
    (folder / "report_v1.pdf").write_bytes(b"%PDF-1.4 stub")
    os.utime(folder / files.SAVING_MARKER, (hours_ago, hours_ago))

    def photos_stuck(path, ignore_errors=False, **kw):
        # Deletes in directory order -- the marker and the PDF -- but not the photos.
        for entry in sorted(Path(path).rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if "photos" in entry.parts[len(Path(path).parts) - 1:]:
                continue
            if entry.is_file():
                entry.unlink()
        if not ignore_errors:
            raise PermissionError("photos stuck")

    with mock.patch.object(shutil, "rmtree", photos_stuck):
        cleanup.sweep_unfinished_saves(now)
    left = [p for f in incident_folders(stuck) for p in f.rglob("*") if p.is_file()]
    check((folder / "photos" / "photo_01.jpg").exists() and (folder / files.SAVING_MARKER).exists(),
          "a delete that fails part-way: the photos stay, and so does the marker", [p.name for p in left])
    removed = cleanup.sweep_unfinished_saves(now)
    check(removed == 1 and not incident_folders(stuck), "...so the next clean-up removes them", removed)


def sweep_edges() -> None:
    print("4h. the clean-up's last look before a delete, links, a relative STORAGE_DIR (review round 2 of PR #151)")
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=14)).timestamp()

    # A Confirm again landing between the sweep's first look and its delete.
    late = "made-up-late-confirm"
    files.mark_saving(late)
    (files.incident_dir(late) / "photos" / "photo_01.jpg").write_bytes(b"retry")
    os.utime(files.incident_dir(late) / files.SAVING_MARKER, (old, old))
    real_session = cleanup.SessionLocal

    class ConfirmAgainMeanwhile:
        def __init__(self):
            self.db = real_session()

        def __getattr__(self, name):
            return getattr(self.db, name)

        def get(self, model, key):
            files.mark_saving(key)  # the save marks its folder again, as it starts
            return self.db.get(model, key)

    with mock.patch.object(cleanup, "SessionLocal", ConfirmAgainMeanwhile):
        removed = cleanup.sweep_unfinished_saves(now)
    check(removed == 0 and (files.incident_dir(late) / "photos" / "photo_01.jpg").exists(),
          "a Confirm again marking the folder between the clean-up's first look and its delete: kept (the markers "
          "are looked at again right before)", removed)
    files.remove_incident_dirs(late)

    # A case folder that is a link (review R2-L1): never walked into.
    outside = Path(tempfile.mkdtemp(prefix="outside-storage-"))
    (outside / "keep.txt").write_bytes(b"not storage's")
    linkd = "made-up-linked-case"
    files.mark_saving(linkd)
    os.utime(files.incident_dir(linkd) / files.SAVING_MARKER, (old, old))
    other_month = Path(settings.storage_dir, "incidents", f"{now.year:04d}", "01" if now.month != 1 else "02")
    other_month.mkdir(parents=True, exist_ok=True)
    link = other_month / linkd
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        else:
            os.symlink(outside, link, target_is_directory=True)
    except (OSError, ImportError, AttributeError) as exc:
        print(f"    skip a linked case folder: no link could be made here ({type(exc).__name__})")
    else:
        removed = cleanup.sweep_unfinished_saves(now)
        check((outside / "keep.txt").exists() and files.linked(link),
              "a cut-off save with a case folder in another month that is a link: what it points to is untouched",
              (removed, sorted(p.name for p in outside.iterdir())))
        try:
            os.rmdir(link) if os.name == "nt" else link.unlink()
        except FileNotFoundError:
            pass
    files.remove_incident_dirs(linkd)
    shutil.rmtree(outside, ignore_errors=True)

    # A relative STORAGE_DIR (review R2-L4): the save's own paths have it in them already.
    base = Path(settings.storage_dir)
    here = os.getcwd()
    os.chdir(base.parent)
    try:
        with mock.patch.object(settings, "storage_dir", base.name):
            rel = "made-up-relative-save"
            files.mark_saving(rel)
            photo_path = files.incident_dir(rel) / "photos" / "photo_01.jpg"
            photo_path.write_bytes(b"relative")
            pdf = files.report_pdf_path(rel)
            Path(pdf).write_bytes(b"%PDF-1.4 stub")
            intact = files.save_intact(rel, [str(photo_path), pdf])
            check(intact and not photo_path.is_absolute(),
                  "a relative STORAGE_DIR: a save's files are found where they are (it used to answer 'not saved' to "
                  "every save)", (intact, str(photo_path)))
            files.remove_incident_dirs(rel)
    finally:
        os.chdir(here)


def cases_owner(chat: int) -> str:
    db = SessionLocal()
    try:
        return db.query(ChatLink).filter(ChatLink.external_id == str(chat)).one().user_id
    finally:
        db.close()


def make_ready() -> None:
    init_db()
    logging.getLogger("app").setLevel(logging.WARNING)


async def run_all() -> None:
    with mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
            mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0), mock.patch.object(tg, "COMMAND_EVERY_SECONDS", 0):
        await whole_chat()
        await confirm_words()
        await restart_after_draft()
        await restart_while_reading()
        await restart_in_render()
        await restart_after_save()
        await restart_markers()
        await old_buttons_and_gone_photos()
        await day_used_up_company_key()
        await slow_save()
        await slow_photo_copy()
        await killed_after_row()
    sweep_safety()
    sweep_edges()


def main() -> int:
    make_ready()
    check_profile()
    asyncio.run(run_all())
    if FINDINGS:
        print(f"\n{len(set(FINDINGS))} finding(s) pinned as found: {', '.join(sorted(set(FINDINGS)))}")
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL TELEGRAM PRODUCTION-SETTINGS CHAT CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
