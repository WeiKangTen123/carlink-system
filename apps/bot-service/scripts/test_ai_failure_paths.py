"""The AI's failure paths as a person meets them, end to end (QA Q8, plans/
2026-12-20-qa group G3, 23 Dec 2026) -- offline: Gemini is the fake of
scripts/test_c10_integration.py, Telegram is faked, a scratch database,
storage folder and shared quota folder, made-up cases only, no AI call.
Every case runs under today's production switches
(test_prod_profile_unchanged.PRODUCTION).

test_quota_guard, test_day_allowance, test_busy_retry and test_gemini_
deadline prove call_structured and the guard call by call; nothing ran the
routes and the bot through them. Here:

  1. the website on the staging lane at its day cap (the owner's 30-minute
     "low day cap" staging test, rehearsed): a case read on a fresh day;
     GEMINI_STAGING_DAY_MAX then lowered below today's count -> the next
     case's read stops with nothing sent and nothing counted, its message
     plain (the day's allowance, when it comes back; never "Retrying won't
     help", never a key), its photos kept on the case and on disk, the run
     log naming the cap; the admin summary says staging has stopped; the
     cap back to 300 -> Retry reads the same case, no stale "backup model"
     notice. GEMINI_STAGING_DAY_MAX=0 stops staging on a day with no
     request yet (the 0-call way to run the staging test);
  2. the bot's light draft (production's TELEGRAM_FULL_DETECTION=false) on
     the staging lane at its day cap: the photos and the details -> a reply
     that says the day's allowance is used up and when it comes back, in
     Malaysia time (QA-G3-3, fixed), the photos kept in the chat, nothing
     filed, nothing sent; the cap back -> the same words again make the
     draft. A report's first photo at the cap is told so at once, with
     nothing sent (QA-G3-3); the reset in Malaysia time. A day known used
     up before any AI call gets no "Reading 1 photo... about 1 min" line
     before its "used up" note (#151's staging C1);
  3. the website's message for each way Google can fail a reading -- busy
     (503) on every model, the day's allowance used up (429 per day), every
     model timing out, the first model busy and the last one's day spent,
     a 500 on every model, the company key refused, a photo Google can't
     take, a retired model, no connection, an answer in the wrong shape
     -- each with the photos kept, the message worded by what went wrong
     (QA-G3-1, -2, -4 and review R4 of #155, fixed: "Retrying won't help"
     only for the retired model), the same words in Telegram's full
     reading, and Retry working once Google answers again; an HTML error
     page keeps its status and is never shown; a call stopped before
     sending anything says "press Retry in a few minutes";
  4. the logs: a used-up day, or the staging cap, is a WARNING with no
     traceback in the api and the bot (QA-G3-5, fixed); Google's 500 on
     every model is still an ERROR. Each refusal of the staging lane, made
     by the real guard, carries its kind (LaneRefused.day, review R2-3 of
     #155), and day_stopped and lane_stop read that, not its words.

Findings (KNOWN below) are printed, not failed: each is the behaviour today,
written down for its fix (plans/2026-12-20-qa/results/Q8.md). A fix turns
its KNOWN line into a check here.

    python scripts/test_ai_failure_paths.py

Makes, plates and parts are made up; the photos are coloured rectangles.
"""
import asyncio
import logging
import os
import sys
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(1, str(HERE))
for _name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_PDF_IN_CHAT", "CARLINK_STACK"):
    os.environ.pop(_name, None)
# A failing check's words (an arrow, an emoji) never crash a Windows console.
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(errors="backslashreplace")

# Today's production switches, and through it the fake Gemini, the scratch
# database and the routes' helpers (test_c10_integration as pp.t). Imported
# first: it clears the INTAKE_ / GEMINI_ switches of the calling shell before
# the app's settings are read.
import test_prod_profile_unchanged as pp  # noqa: E402

t = pp.t

from google.genai import errors as genai_errors  # noqa: E402

from app.ai import allowance, quota_guard, rate_limit, structured  # noqa: E402
from app.ai.keys import AiActor, resolve_keys  # noqa: E402
from app.config import settings  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import AiRun, ChatLink, IntakePhoto, Report, User  # noqa: E402

PASSED = [0]
FAILURES: list[tuple[str, str]] = []
KNOWN: list[tuple[str, str, str]] = []
_section = {"name": "setup"}

LITE5, LITE1 = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
# The plain day message's words (pipeline._friendly_error) and words a
# person must never get for a stop that Retry, or the reset, cures.
DAY_WORDS = ("used up", "photos are saved", "4 pm Malaysia time")
NEVER = ("Retrying won't help", "AIza", "Traceback", "fallback models")


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


def known(finding: str, still: bool, label: str, shown="") -> None:
    """A finding written down, not failed: `still` -- it still behaves as
    found. Once fixed, the line says so: make it a check()."""
    if still:
        KNOWN.append((finding, label, str(shown)[:300]))
        print(f"    KNOWN {finding}: {label}" + (f"\n         {str(shown)[:300]}" if shown != "" else ""))
    else:
        print(f"    note  {finding} no longer happens ({label}): turn this line into a check")


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n{name}")
    t.REQUESTS.clear()
    try:
        fn()
    except Exception as exc:
        FAILURES.append((name, f"crashed: {type(exc).__name__}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


# ------------------------------------------------------------ the set-up

_tmp = Path(tempfile.mkdtemp(prefix="ai-failure-paths-"))
SHARED = _tmp / "ai-shared"


def production(**more) -> dict:
    """Today's production switches as settings fields, and `more`."""
    return {**pp.fields_of(pp.PRODUCTION), **more}


def staging_lane(day_max: int) -> dict:
    """The staging lane on the shared folder, its day cap at `day_max`; its
    pace opened up (the per-minute rules have their own tests) so a read
    never waits here."""
    SHARED.mkdir(exist_ok=True)
    return {"gemini_shared_quota_dir": str(SHARED), "gemini_quota_lane": "staging",
            "gemini_staging_day_max": day_max, "gemini_staging_prod_busy": 400,
            "gemini_staging_model_reserve": 300, "gemini_min_call_interval_seconds": 0.0,
            "gemini_max_requests_per_minute": 100, "gemini_staging_max_per_minute": 100,
            "gemini_quota_minute_budget": 200, "gemini_staging_window_share": 200}


def staging_sent() -> int:
    """Staging's requests counted today on every key (the admin summary)."""
    return sum(k["totals"]["staging"] for k in quota_guard.summary()["keys"])


def staging_stopped() -> list:
    return [k["staging_stopped"] for k in quota_guard.summary()["keys"]]


def photos_of(rid: str) -> list[tuple[str, bool]]:
    """(id, its file is there) per photo of the case."""
    db = SessionLocal()
    try:
        rows = db.query(IntakePhoto).filter(IntakePhoto.report_id == rid).order_by(IntakePhoto.position).all()
        out = []
        for row in rows:
            path = Path(row.path)
            if not path.is_absolute():
                path = Path(settings.storage_dir) / path
            out.append((row.id, path.exists()))
        return out
    finally:
        db.close()


def runs_of(rid: str) -> list[AiRun]:
    db = SessionLocal()
    try:
        rows = db.query(AiRun).filter(AiRun.report_id == rid).order_by(AiRun.started_at).all()
        for row in rows:
            db.expunge(row)
        return rows
    finally:
        db.close()


def retry(client, rid: str) -> dict:
    """The wizard's Retry (and "Retry AI processing"): the whole run again."""
    r = client.post(f"/intake/{rid}/process", json={"mode": "all"})
    assert r.status_code == 200, r.text
    return t.wait_done(client, rid)


def plain(text: str | None) -> bool:
    return bool(text) and not any(bad in text for bad in NEVER)


# ------------------------------------------- 1. the website at the day cap


def website_day_cap() -> None:
    from fastapi.testclient import TestClient

    from auth_helpers import sign_in

    real_acquire = structured.acquire
    # The harness's slot stand-in takes no model: the guard's own acquire
    # (rate_limit.acquire -> quota_guard.acquire in the shared folder).
    structured.acquire = rate_limit.acquire
    try:
        with t.Settings(**production(**staging_lane(300))), TestClient(t._app()) as client:
            sign_in(client, role="admin", may_sign_off=True)
            first, _ = t.new_draft(client, 4)
            state = t.read(client, first)
            today = staging_sent()
            check(state["stage"] == "ready" and today == len(t.REQUESTS) > 0,
                  f"a fresh day: a case read on the staging lane, its {len(t.REQUESTS)} requests counted as staging's",
                  (state["stage"], today, len(t.REQUESTS)))

            settings.gemini_staging_day_max = today - 1
            check(staging_stopped() and all(f"its cap is {today - 1}" in (why or "") for why in staging_stopped()),
                  "GEMINI_STAGING_DAY_MAX below today's count: the admin summary says staging has stopped, and why",
                  staging_stopped())
            rid, pids = t.new_draft(client, 4)
            before = len(t.REQUESTS)
            state = t.read(client, rid)
            error = state.get("error") or ""
            check(state["stage"] == "failed" and len(t.REQUESTS) == before and staging_sent() == today,
                  "the next case's read stops with nothing sent to Google and nothing counted",
                  (state["stage"], len(t.REQUESTS) - before, staging_sent() - today))
            check(all(w in error for w in DAY_WORDS) and plain(error) and "few minutes" not in error,
                  "its message is plain: the day's allowance is used up, the photos are saved, back at 4 pm "
                  "Malaysia time", error)
            check(state.get("error_code") is None, "... and it is not an AI-key problem (no 'your AI settings' link)",
                  state.get("error_code"))
            kept = photos_of(rid)
            check([p["id"] for p in state["photos"]] == pids and [pid for pid, _ in kept] == pids
                  and all(there for _, there in kept),
                  "the 4 photos are kept on the case, and their files on disk", (len(state["photos"]), kept))
            runs = runs_of(rid)
            tries = [a for r in runs for a in r.attempts or []]
            check(runs and runs[-1].status == "failed" and runs[-1].error_code == "day_allowance_used"
                  and tries and all(a["outcome"] == "day_spent" and f"its cap is {today - 1}" in a.get("lane_stop", "")
                                    for a in tries),
                  "the run log: failed, day_allowance_used, every try 'not sent' with the cap as the reason",
                  [(r.kind, r.status, r.error_code) for r in runs])
            check(state.get("read_by") is None and not state.get("read_notice"),
                  "no 'read by the backup model' notice for a run nothing read", (state.get("read_by"),
                                                                                   state.get("read_notice")))

            settings.gemini_staging_day_max = 300
            check(staging_stopped() == [None], "the cap back to 300: the summary shows staging going again",
                  staging_stopped())
            before = len(t.REQUESTS)
            state = retry(client, rid)
            check(state["stage"] == "ready" and state["data"].get("damage_summary") and len(t.REQUESTS) > before
                  and staging_sent() == today + len(t.REQUESTS) - before,
                  "Retry on the same case reads it: the list is there, its requests counted",
                  (state["stage"], len(t.REQUESTS) - before))
            check(not state.get("error") and state.get("read_by") is None,
                  "... with no error left and no stale backup-model notice", (state.get("error"), state.get("read_by")))

        # The 0-call way: a cap of 0 stops staging before its first request
        # of the day (nothing counted yet).
        check(quota_guard.staging_stop({}, LITE5, 500) is None, "a fresh day at the usual cap: staging may send")
        with t.Settings(gemini_staging_day_max=0):
            why = quota_guard.staging_stop({}, LITE5, 500)
        check(why is not None and "its cap is 0" in why,
              "GEMINI_STAGING_DAY_MAX=0 stops staging with 0 requests sent today", why)
        check(pp.fields_of({"GEMINI_STAGING_DAY_MAX": "0"}) == {"gemini_staging_day_max": 0},
              "... and the .env line GEMINI_STAGING_DAY_MAX=0 is accepted as written")
    finally:
        structured.acquire = real_acquire


# --------------------------------------------- 2. the bot at the day cap

CHAT = 6731
TEMPLATE = (
    "Vehicle Plate: TST 4321\n"
    "Requested by (insurer / company): Test Requester Co\n"
    "Type of claim (Own damage / Third party): Own damage\n"
    "Workshop: Test Workshop\n"
    "Date/time of accident: 2026-12-01 08:00\n"
    "Damaged Side (Left / Right / Front / Rear): Rear\n"
    "What happened: Reversed into a pole in Leakville"
)


class Outbox:
    def __init__(self):
        self.sent: list[str] = []


class FakeFile:
    async def download_to_drive(self, path):
        Path(path).write_bytes(t.jpeg(3))


class FakePhoto:
    async def get_file(self):
        return FakeFile()


class FakeMessage:
    def __init__(self, outbox: Outbox, text=None, photo=False):
        self.outbox = outbox
        self.text = text
        self.caption = None
        self.photo = [FakePhoto()] if photo else []
        self.document = None
        self.media_group_id = None
        self.forward_origin = None

    async def reply_text(self, text, **kw):
        await asyncio.sleep(0)
        self.outbox.sent.append(text)
        return SimpleNamespace(message_id=1000 + len(self.outbox.sent), chat_id=CHAT)

    def get_bot(self):
        return SimpleNamespace(edit_message_text=self._edit)

    async def _edit(self, *a, **kw):
        await asyncio.sleep(0)


def update(outbox: Outbox, **message_kw):
    msg = FakeMessage(outbox, **message_kw)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=CHAT, username=f"tg{CHAT}", full_name="Test Phone", first_name="Test"),
        effective_chat=SimpleNamespace(id=CHAT, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


def link_staff() -> None:
    from app.auth.core import utc_now

    db = SessionLocal()
    try:
        user = User(email="failure.paths.bot@example.com", username="failurepathsbot", name="Bot Tester",
                    role="user", password_hash="!", ai_company_key_allowed=True)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(CHAT), user_id=user.id, linked_at=utc_now()))
        db.commit()
    finally:
        db.close()


def filed_count() -> int:
    db = SessionLocal()
    try:
        return db.query(Report).filter(Report.status != "draft").count()
    finally:
        db.close()


def reset_words() -> None:
    """The reset as the bot says it (QA-G3-3): Google's day ends at
    midnight Pacific -- 08:00 UTC, 4 pm Malaysia time, in winter; 3 pm
    while the US keeps summer time."""
    from datetime import datetime, timezone

    import app.channels.telegram as tg

    utc = timezone.utc
    at = datetime(2026, 12, 24, 3, 0, tzinfo=utc)  # 11 am in Malaysia
    reset = allowance.next_reset(at)
    check(reset == datetime(2026, 12, 24, 8, 0, tzinfo=utc) and tg._reset_words(reset, at) == "4 pm today",
          "24 Dec, 11 am Malaysia time: the day comes back at 08:00 UTC, said '4 pm today'",
          (reset, tg._reset_words(reset, at)))
    at = datetime(2026, 12, 24, 9, 30, tzinfo=utc)  # 5:30 pm in Malaysia, after the reset
    reset = allowance.next_reset(at)
    check(tg._reset_words(reset, at) == "4 pm tomorrow", "after the reset: '4 pm tomorrow'",
          tg._reset_words(reset, at))
    at = datetime(2026, 7, 1, 2, 0, tzinfo=utc)
    reset = allowance.next_reset(at)
    check(tg._reset_words(reset, at) == "3 pm today", "in July (US summer time): '3 pm today'",
          tg._reset_words(reset, at))
    check(tg._reset_words(datetime(2026, 12, 26, 8, 30, tzinfo=utc), datetime(2026, 12, 24, 3, tzinfo=utc))
          == "4:30 pm on Sat 26 Dec", "further off: the day named, minutes when there are any")

    # The photos promised kept only when they will be (review L4 of PR #151):
    # a report's photos go a day after its last message.
    at = datetime(2026, 12, 24, 3, 0, tzinfo=utc)  # the reset 5 hours on
    reset = allowance.next_reset(at)
    ahead, after = tg._day_used_up_text(tg.DAY_USED_UP_AHEAD, reset, at), tg._day_used_up_text(tg.DAY_USED_UP, reset, at)
    check(ahead.endswith(tg.PHOTOS_KEPT_AHEAD) and after.endswith(tg.PHOTOS_KEPT) and "4 pm today" in ahead,
          "the reset 5 hours on: 'I'll keep your photos: send the details after that.' / 'Your photos are kept: "
          "send your message again then.'", (ahead, after))
    at = datetime(2026, 12, 24, 8, 30, tzinfo=utc)  # just after the reset: the next is 23.5 hours on
    reset = allowance.next_reset(at)
    ahead, after = tg._day_used_up_text(tg.DAY_USED_UP_AHEAD, reset, at), tg._day_used_up_text(tg.DAY_USED_UP, reset, at)
    check(ahead.endswith(tg.PHOTOS_FOR_A_DAY) and after.endswith(tg.PHOTOS_FOR_A_DAY) and "4 pm tomorrow" in ahead
          and "keep your photos:" not in ahead and "photos are kept" not in after,
          "the reset 23.5 hours on, past the day photos are kept: no promise to keep them -- 'I keep photos for a day "
          "after your last message, so if that has passed by then, send them again'", (ahead, after))


def bot_day_cap() -> None:
    import app.channels.telegram as tg
    from app.conversation import state

    link_staff()
    real_acquire = structured.acquire
    structured.acquire = rate_limit.acquire
    filed = filed_count()

    async def chat() -> None:
        out = Outbox()
        state.reset_session(str(CHAT))
        for _ in range(3):
            await tg.handle_photo(update(out, photo=True), None)
        before, said = len(t.REQUESTS), len(out.sent)
        settings.gemini_staging_day_max = 0
        await tg.handle_text(update(out, text=TEMPLATE), None)
        session = state.find_session(str(CHAT))
        reply = out.sent[-1] if len(out.sent) > said else ""
        check(len(t.REQUESTS) == before and staging_sent() == sent_before,
              "the photos and the details at the cap: nothing sent to Google, nothing counted",
              (len(t.REQUESTS) - before, staging_sent() - sent_before))
        when = tg._reset_words(allowance.next_reset())
        check(reply == tg._day_used_up_text(tg.DAY_USED_UP, allowance.next_reset()) and plain(reply)
              and ("photos are kept" in reply or tg.PHOTOS_FOR_A_DAY in reply) and reply != tg.DRAFT_FAILED,
              "the bot answers plainly that it couldn't make the draft and the photos are kept", out.sent[said:])
        check(all(w in reply for w in ("used up", "resets", "Malaysia time")) and when.endswith(("today", "tomorrow"))
              and (" pm " in f"{when} " or " am " in f"{when} "),
              f"QA-G3-3 fixed: ... and that today's AI allowance is used up, back after {when} (Malaysia time) -- "
              "not 'send your message again', which can't work before the reset", reply)
        check(session is not None and len(session.photo_paths) == 3 and all(Path(p).exists() for p in session.photo_paths)
              and session.draft is None and filed_count() == filed,
              "the 3 photos are kept in the chat, no draft is made and nothing is filed",
              (session and len(session.photo_paths), session and session.draft, filed_count() - filed))
        # #151's staging C1: "✍️ Reading 3 photos… about 1 min" came just
        # before the "used up" note -- the day known used up before any AI call.
        check(not any("Reading" in s for s in out.sent[said:]),
              "the day known used up before any AI call: no 'Reading 3 photos... about 1 min' line before the "
              "'used up' note (#151 staging C1)", out.sent[said:])

        settings.gemini_staging_day_max = 300
        said = len(out.sent)
        await tg.handle_text(update(out, text=TEMPLATE), None)
        session = state.find_session(str(CHAT))
        check(session is not None and session.stage == state.Stage.AWAITING_CONFIRMATION and session.draft is not None
              and session.draft.damage_summary and len(t.REQUESTS) > before and filed_count() == filed,
              "the cap back: the same words again make the draft (under review, nothing filed)",
              (session and session.stage, out.sent[said:]))
        check(any(s.startswith("✍️ Reading 3 photos") for s in out.sent[said:]),
              "... and the 'Reading 3 photos' line comes first again", out.sent[said:])
        ahead_head = tg.DAY_USED_UP_AHEAD.split("{when}")[0]
        check(not any(s.startswith(ahead_head) for s in out.sent),
              "the report's photos came while the day had room: no word about the allowance then", out.sent[:3])

        # QA-G3-3: a report's first photo when the day is used up already --
        # said at once, before the details, with nothing sent.
        state.reset_session(str(CHAT))
        settings.gemini_staging_day_max = 0
        before, said, counted = len(t.REQUESTS), len(out.sent), staging_sent()
        await tg.handle_photo(update(out, photo=True), None)
        ahead = tg._day_used_up_text(tg.DAY_USED_UP_AHEAD, allowance.next_reset())
        session = state.find_session(str(CHAT))
        check(out.sent[said:said + 1] == [ahead] and len(t.REQUESTS) == before and staging_sent() == counted
              and session is not None and len(session.photo_paths) == 1,
              "QA-G3-3 fixed: the first photo at the cap is told at once that today's AI allowance is used up and "
              "when it comes back -- nothing sent, the photo kept", out.sent[said:])
        said = len(out.sent)
        await tg.handle_photo(update(out, photo=True), None)
        check(ahead not in out.sent[said:] and len(session.photo_paths) == 2,
              "... once per report: not again for its next photo", out.sent[said:])
        settings.gemini_staging_day_max = 300
        state.reset_session(str(CHAT))
        said = len(out.sent)
        await tg.handle_photo(update(out, photo=True), None)
        check(not any(s.startswith(ahead_head) for s in out.sent[said:]) and len(t.REQUESTS) == before,
              "the cap back: a new report's first photo gets no such word (and sends nothing)", out.sent[said:])

        # Review R2-L3 of PR #151: the day's stops come first, as acquire's
        # do -- a used-up staging day is said even for a model with no known
        # daily limit; with room, no known limit is a set-up stop: quiet.
        made_up = "gemini-made-up-lite"
        settings.gemini_staging_day_max = 0
        stop = quota_guard.lane_stop(settings.gemini_api_key, made_up)
        check(stop is not None and "cap" in stop,
              "a used-up staging day, a model with no known daily limit: the day's stop (said up front)", stop)
        settings.gemini_staging_day_max = 300
        stop = quota_guard.lane_stop(settings.gemini_api_key, made_up)
        check(stop is None, "...with room in the day: no known limit is a set-up stop, nothing said", stop)

        # Review L5 of PR #151: a staging set-up stop (no per-minute share)
        # isn't the day used up -- no reset ends it: no "until 4 pm" word.
        state.reset_session(str(CHAT))
        share = settings.gemini_staging_window_share
        settings.gemini_staging_window_share = 0
        try:
            before, said = len(t.REQUESTS), len(out.sent)
            await tg.handle_photo(update(out, photo=True), None)
            check(not any(s.startswith(ahead_head) for s in out.sent[said:]),
                  "a staging set-up stop (no per-minute share): the first photo gets no 'used up' word",
                  out.sent[said:])
            said = len(out.sent)
            await tg.handle_text(update(out, text=TEMPLATE), None)
            check(out.sent[said:][-1:] == [tg.DRAFT_FAILED] and len(t.REQUESTS) == before,
                  "...and its details: the plain 'couldn't make the draft', not 'used up until 4 pm' -- nothing sent",
                  out.sent[said:])
            check(any(s.startswith("✍️ Reading 1 photo") for s in out.sent[said:]),
                  "...the 'Reading' line still comes first there: no day stop is known before the call",
                  out.sent[said:])
        finally:
            settings.gemini_staging_window_share = share

    try:
        with t.Settings(**production(**staging_lane(300))), \
                mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
                mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0):
            sent_before = staging_sent()
            asyncio.run(chat())
    finally:
        structured.acquire = real_acquire


# ------------------------------------- 3. the website's message per failure


class Busy(Exception):
    """Google's 503 "busy" (structured.is_overloaded)."""
    status_code = 503

    def __init__(self):
        super().__init__("503 UNAVAILABLE: the model is overloaded, high demand")


class APITimeoutError(Exception):
    """An SDK's own time-out (its class name says "timeout"; runs._outcome)."""


def google_error(code: int, status: str, message: str, details=None):
    body = {"error": {"code": code, "status": status, "message": message, "details": details or []}}
    cls = genai_errors.ServerError if code >= 500 else genai_errors.ClientError
    return cls(code, body)


def day_429():
    return google_error(
        429, "RESOURCE_EXHAUSTED",
        "You exceeded your current quota. Quota exceeded for metric: generate_content_free_tier_requests, "
        "limit: 500, model: x. Please retry in 29.5s.",
        [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
            {"quotaMetric": "generate_content_free_tier_requests",
             "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "500"}]}])


def html_502():
    """Google's front end answering with an error page, not JSON: the
    interactions client (google-genai's compat errors) makes the page the
    whole message, with no "Error code: 502"."""
    import httpx
    from google.genai._gaos.lib import compat_errors

    page = "<html><b>502.</b> That's an error. The server encountered a temporary error.</html>"
    response = httpx.Response(502, text=page,
                              request=httpx.Request("POST", "https://generativelanguage.invalid/v1beta/interactions"))
    return compat_errors.InternalServerError(page, response=response, body=None)


def html_404():
    """The same for a 404: an error page as the whole message."""
    import httpx
    from google.genai._gaos.lib import compat_errors

    page = ("<!DOCTYPE html><html lang=en><title>Error 404 (Not Found)</title>"
            "<p><b>404.</b> That's an error.<p>The requested URL was not found on this server.</html>")
    response = httpx.Response(404, text=page,
                              request=httpx.Request("POST", "https://generativelanguage.invalid/v1beta/interactions"))
    return compat_errors.NotFoundError(page, response=response, body=None)


def connection_error():
    """The interactions client's own error when no answer came back on the
    line (google-genai's compat APIConnectionError: "Connection error.")."""
    import httpx
    from google.genai._gaos.lib import compat_errors

    return compat_errors.APIConnectionError(
        request=httpx.Request("POST", "https://generativelanguage.invalid/v1beta/interactions"))


def answering_badly():
    """Every request answered, but not in the shape asked for (a JSON list
    where an object is asked): parse() refuses it on every model -- the
    run log's "schema"."""
    real = dict(t.ANSWERS)
    return {kind: (lambda kwargs, labels: ["not", "the", "shape", "asked", "for"]) for kind in real}, real


def company_fingerprint() -> str:
    return resolve_keys(AiActor.cli())[0].fingerprint


def failing(how):
    """Every request fails as how(model) says (None: answered as usual)."""
    real = dict(t.ANSWERS)

    def for_kind(kind):
        def answer(kwargs, labels):
            exc = how(kwargs["model"])
            if exc is not None:
                raise exc
            return real[kind](kwargs, labels)
        return answer
    return {kind: for_kind(kind) for kind in real}, real


def one_failure(client, label: str, how, *, before=None, words=(), code=None, finding=None, finding_label="",
                bad=None, retry_helps=True, answers=None) -> str:
    """A case read while Google fails as `how` says (or answers as
    `answers`, (fake answers, the real ones), says): its message (`words`;
    plain -- never "Retrying won't help" -- unless retry_helps is False),
    the same words in Telegram's full reading, the run log's error code
    (`code`), the photos kept; then Google answers again (and `before`
    undone) and Retry reads it. Each case its own surveyor (at most 5 open
    drafts a person)."""
    import app.channels.telegram as tg
    from app.intake import telegram_bridge as bridge

    from auth_helpers import sign_in

    sign_in(client, role="admin", may_sign_off=True)
    if before:
        before()
    fails, real = answers if answers is not None else failing(how)
    t.ANSWERS.update(fails)
    try:
        rid, pids = t.new_draft(client, 4)
        state = t.read(client, rid)
    finally:
        t.ANSWERS.update(real)
    error = state.get("error") or ""
    kept = photos_of(rid)
    check(state["stage"] == "failed" and [p["id"] for p in state["photos"]] == pids
          and all(there for _, there in kept) and "AIza" not in error and "Traceback" not in error,
          f"{label}: the read stops, the 4 photos kept, no key or trace in the message", (state["stage"], error))
    if words:
        said = all(w in error for w in words)
        check(said and (plain(error) if retry_helps else "Retrying won't help" in error),
              f"{label}: the message says {' / '.join(words)}"
              + ("" if retry_helps else " -- and that Retrying won't help"), error)
        # Telegram's full reading (TELEGRAM_FULL_DETECTION) relays the
        # wizard's words (telegram._detection_text).
        chat = tg._detection_text(bridge.outcome(rid), "https://carlink.test/x",
                                  SimpleNamespace(filing_label=None, label="Tester"))
        check(error in chat and (plain(chat) or not retry_helps),
              f"{label}: Telegram's full reading says the same words", chat)
    if code:
        failed = [r for r in runs_of(rid) if r.status == "failed"]
        check(failed and failed[-1].error_code == code, f"{label}: the run log's code is {code} (AI usage counts it so)",
              [(r.kind, r.error_code) for r in failed])
    if finding:
        known(finding, bad(error), finding_label, error)
    allowance.clear()
    state = retry(client, rid)
    check(state["stage"] == "ready" and state["data"].get("damage_summary") and not state.get("error"),
          f"{label}: Google answers again -> Retry reads the same case", (state["stage"], state.get("error")))
    return error


def website_messages() -> None:
    from fastapi.testclient import TestClient

    allowance.clear()
    with t.Settings(**production()), TestClient(t._app()) as client:
        retry_soon = ("photos are saved", "press Retry in a few minutes")
        one_failure(client, "busy (503) on every model, every try", lambda m: Busy(),
                    words=("busy", "photos are saved", "Retry in a few minutes"), code="ai_error")
        one_failure(client, "the day's allowance used up (429 per day) on every model", lambda m: day_429(),
                    words=DAY_WORDS, code="day_allowance_used")
        # QA-G3-1 (fixed): a time-out often clears -- it said "The AI rejected
        # the request on every model ... Retrying won't help; please report
        # this.", when Retry is what helps.
        error = one_failure(client, "every model timing out (our time box)",
                            lambda m: TimeoutError("no answer within 60s"),
                            words=("took too long", *retry_soon), code="timeout")
        check("rejected" not in error, "QA-G3-1 fixed: a time-out is not called a rejected request", error)
        one_failure(client, "every model timing out (the SDK's time-out)", lambda m: APITimeoutError("Request timed out."),
                    words=("took too long", *retry_soon), code="timeout")
        # QA-G3-2 (fixed): it said the day is used up on EVERY model (until
        # 4 pm) -- the message, and the run log's code, read the LAST model's
        # error only, its skip; the busy one may answer in minutes.
        spent = company_fingerprint()
        error = one_failure(client, "the first model busy, the last one's day spent",
                            lambda m: Busy() if m == LITE5 else None,
                            before=lambda: allowance.mark_spent(spent, LITE1, 500),
                            words=("busy", *retry_soon), code="ai_error")
        check("used up on every model" not in error and "4 pm" not in error,
              "QA-G3-2 fixed: one model busy, the other's day spent -- not 'used up on every model until 4 pm'; "
              "the run log's code is a busy run's, not day_allowance_used", error)
        # QA-G3-4 (fixed): Google's 500s are usually brief -- it said
        # "Retrying won't help; please report this."
        one_failure(client, "a 500 from Google on every model",
                    lambda m: google_error(500, "INTERNAL", "An internal error has occurred."),
                    words=("Google", "fault on its side", *retry_soon), code="ai_error")
        # Review R4 of #155: a 5xx whose body is an error page, not JSON --
        # the interactions client makes the page the whole message, with no
        # status; it read "rejected ... (<html>...). Retrying won't help".
        error = one_failure(client, "a 502 error page (HTML) from Google on every model", lambda m: html_502(),
                            words=("Google", "fault on its side", *retry_soon), code="ai_error")
        check("<html" not in error and "502." not in error, "... and no HTML in the message", error)
        # Review R4 of #155: a network blip -- the request never got an
        # answer back. It said "rejected ... (APIConnectionError: Connection
        # error.). Retrying won't help", when Retry is the cure.
        error = one_failure(client, "no connection to Google (APIConnectionError) on every model",
                            lambda m: connection_error(),
                            words=("Couldn't reach Google's AI", *retry_soon), code="ai_error")
        check("rejected" not in error, "... not called a rejected request (review R4 of #155)", error)
        # Review R4: an answer that isn't in the shape asked for, on every
        # model -- a new try often parses. It said "rejected ... Retrying won't help".
        error = one_failure(client, "an answer in the wrong shape on every model", None, answers=answering_badly(),
                            words=("answer couldn't be read", "photos are saved", "press Retry"), code="bad_answer")
        check("rejected" not in error and "Retrying won't help" not in error,
              "... not called a rejected request (review R4 of #155)", error)
        # Worded by kind (QA-G3-1's fix): what to change, or who must act.
        one_failure(client, "the company key refused by Google (400 API_KEY_INVALID) on every model",
                    lambda m: google_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key.",
                                           [{"reason": "API_KEY_INVALID"}]),
                    # (No arrow in a label: a Windows console can't print it.)
                    words=("refused the company AI key", "photos are saved", "admin", "Settings", "Company"))
        one_failure(client, "a photo Google can't take (400) on every model",
                    lambda m: google_error(400, "INVALID_ARGUMENT", "Unable to process input image."),
                    words=("couldn't use one of the photos", "photos are saved", "replace", "press Retry"))
        # Kept (the QA note): a retired model or a request Google refuses
        # for a reason nobody at the case can change -- Retry won't help.
        one_failure(client, "a 404 for a retired model on every model",
                    lambda m: google_error(404, "NOT_FOUND", "models/x is not found for API version v1beta."),
                    words=("rejected the request", "please report this"), retry_helps=False)
        # Review R2-2 of #155: a 404 sent as an error page -- the message
        # showed the raw HTML; now its code only.
        error = one_failure(client, "a 404 error page (HTML) on every model", lambda m: html_404(),
                            words=("rejected the request", "(Error code: 404)", "please report this"),
                            retry_helps=False)
        check(not any(w in error.lower() for w in ("<html", "<!doctype", "<p>", "that's an error")),
              "... and no HTML in the message, its code only (review R2-2 of #155)", error)

    # The same words for errors the fake above can't make, as call_structured
    # chains them (structured._scrubbed's copy: the SDK's type name first).
    from app.intake import pipeline

    def every_model(cause):
        exc = RuntimeError("All Gemini fallback models (a, b) failed across 1 configured API key(s).")
        exc.__cause__ = cause
        return exc

    rejected = "Retrying won't help"
    for label, exc, want in (
            ("a 504 DEADLINE_EXCEEDED", every_model(RuntimeError("ServerError: 504 DEADLINE_EXCEEDED. {}")),
             pipeline.TIMEOUT_MESSAGE),
            ("a 502 from the interactions client", every_model(RuntimeError("InternalServerError: Error code: 502 - {}")),
             pipeline.GOOGLE_FAULT_MESSAGE),
            ("a 401 UNAUTHENTICATED", every_model(RuntimeError("ClientError: 401 UNAUTHENTICATED. {}")),
             pipeline.KEY_REFUSED_MESSAGE),
            ("a 403 for the key's project (SERVICE_DISABLED)",
             every_model(RuntimeError("ClientError: 403 PERMISSION_DENIED. SERVICE_DISABLED")), pipeline.KEY_REFUSED_MESSAGE),
            ("a 403 for one model, not the key",
             every_model(RuntimeError("ClientError: 403 PERMISSION_DENIED. No access to model x.")), rejected),
            ("a 400 that names a 'timeout' field (a refused request, not a time-out)",
             every_model(RuntimeError("ClientError: 400 INVALID_ARGUMENT. Invalid value at 'timeout'.")), rejected),
            ("a time box with nothing chained (TimeoutError itself)", TimeoutError("no answer within 300s"),
             pipeline.TIMEOUT_MESSAGE)):
        said = pipeline._friendly_error(exc)
        check(said == want or (want == rejected and rejected in said), f"{label}: worded by its kind", said)
    # Review R2-2 of #155: a 400 or 403 sent as an error page -- its code
    # only, never the page.
    for status, name in ((400, "BadRequestError"), (403, "PermissionDeniedError")):
        page = f"<!DOCTYPE html><html><title>Error {status}</title><p>That's an error.</html>"
        said = pipeline._friendly_error(every_model(RuntimeError(f"{name}: Error code: {status} - {page}")))
        check(said == pipeline.REJECTED_MESSAGE.format(cause=f"Error code: {status}"),
              f"a {status} error page (HTML): 'rejected ... (Error code: {status})', no HTML", said)

    # Review R4 of #155: structured._scrubbed -- the copy the failure is
    # chained from, which the message, the run log's error text and the
    # traceback all show -- keeps the status and never the page.
    for exc, status in ((html_502(), 502), (html_404(), 404)):
        copy = str(structured._scrubbed(exc, []))
        check(f"Error code: {status}" in copy and not any(w in copy.lower() for w in ("<html", "<!doctype", "<b>", "that's an error")),
              f"the chained copy of a {status} error page: its status, no HTML (review R4 of #155)", copy)
    copy = structured._scrubbed(google_error(500, "INTERNAL", "An internal error has occurred."), [])
    check("500" in str(copy) and "An internal error has occurred." in str(copy),
          "... a JSON error keeps Google's words as before", str(copy))

    # Review R4 of #155: a call that stopped before sending anything (its
    # deadline already past, as F1's second try can be) has no cause: it
    # said "rejected ... (no detail). Retrying won't help".
    import time as _time

    # (getattr: on master's code these names don't exist yet -- a failed check, not a crash.)
    unreached = getattr(pipeline, "UNREACHED_MESSAGE", "<no UNREACHED_MESSAGE>")
    not_asked = getattr(pipeline, "NOT_ASKED_MESSAGE", "<no NOT_ASKED_MESSAGE>")
    allowance.clear()
    with t.Settings(**production()):
        try:
            structured.call_structured(purpose="probe", system_instruction="x", input_parts=[], schema={},
                                       parse=lambda s: s, models=[LITE5, LITE1], actor=AiActor.cli(),
                                       deadline=_time.monotonic() - 1)
            stopped = None
        except Exception as exc:
            stopped = exc
    said = pipeline._friendly_error(stopped) if stopped is not None else ""
    check(isinstance(stopped, RuntimeError) and stopped.__cause__ is None and said == not_asked
          and plain(said) and "press Retry in a few minutes" in said and "reach Google" not in said,
          "a call stopped before its first try (deadline past, nothing sent, no cause): 'the AI couldn't be "
          "asked ... press Retry in a few minutes' -- not 'rejected ... Retrying won't help', nor 'couldn't "
          "reach Google' (our own wait, review of #164 L4)", (repr(stopped), said))
    said = pipeline._friendly_error(RuntimeError("All Gemini fallback models () failed across 1 configured API key(s)."))
    check(said == not_asked, "... no model to try (no cause either): the same neutral words", said)
    for label, exc in (("a connection reset (ConnectionResetError)", every_model(ConnectionResetError("reset by peer"))),
                       ("httpx's ConnectError", every_model(RuntimeError("ConnectError: [Errno 111] Connection refused")))):
        said = pipeline._friendly_error(exc)
        check(said == unreached, f"{label}: 'press Retry in a few minutes'", said)
    unreadable = getattr(structured, "UnreadableAnswer", None)
    said = pipeline._friendly_error(every_model(unreadable("ValidationError: 1 validation error"))) if unreadable else ""
    check(said == getattr(pipeline, "UNREADABLE_MESSAGE", None),
          "an unreadable answer's copy: 'the AI's answer couldn't be read'", said)

    # Review R3 of #155: a zone read busy, then its last model skipped for
    # its spent day -- the review step's "Areas not checked" says Google was
    # busy, as the message does (it said "something went wrong").
    from app.intake import zones

    spent_until = "2026-12-25T08:00:00Z"
    busy_then_skip = [{"model": LITE5, "outcome": "error", "busy": True},
                      {"model": LITE5, "outcome": "error", "busy": True},
                      {"model": LITE1, "outcome": "day_spent", "spent_until": spent_until}]
    why = zones.unread_reason(every_model(RuntimeError("Busy: 503 UNAVAILABLE: high demand")), busy_then_skip)
    check(why == zones.UNREAD_BUSY and pipeline.UNREAD_REASON_WORDS.get(why) == "Google was busy",
          "a zone read busy, its last model's day spent: 'Google was busy' (review R3 of #155)", why)
    every_spent = [{"model": m, "outcome": "day_spent", "spent_until": spent_until} for m in (LITE5, LITE1)]
    why = zones.unread_reason(allowance.DayUsedUp("All Gemini fallback models (a, b) failed"), every_spent)
    check(why == "day_allowance_used", "... every model's day spent: still 'today's AI allowance was used up'", why)


# ------------------------------------ 4. what the logs say (QA-G3-5, fixed)


class Captured(logging.Handler):
    """The app's log records, WARNING and up, while it is attached."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)

    def errors(self) -> list[str]:
        return [f"{r.name}: {r.getMessage()[:120]}" for r in self.records if r.levelno >= logging.ERROR]

    def warnings_with(self, words: str) -> list[logging.LogRecord]:
        return [r for r in self.records if r.levelno == logging.WARNING and words in r.getMessage()]


@contextmanager
def captured():
    handler = Captured()
    app_log = logging.getLogger("app")
    app_log.addHandler(handler)
    try:
        yield handler
    finally:
        app_log.removeHandler(handler)


def log_levels() -> None:
    """A used-up day, or the staging lane's cap, is an expected stop: a
    WARNING without a traceback, in the api and in the bot -- it was an
    ERROR with a full traceback ("Intake processing failed", "AI drafting
    failed (DayUsedUp)"), which the staging smoke rule "0 ERROR lines"
    flags. A real failure (Google's 500 on every model) is still an ERROR,
    with where it happened."""
    from fastapi.testclient import TestClient

    import app.channels.telegram as tg
    from app.conversation import state

    from auth_helpers import sign_in

    real_acquire = structured.acquire
    structured.acquire = rate_limit.acquire
    fails, real = failing(lambda m: google_error(500, "INTERNAL", "An internal error has occurred."))
    try:
        with t.Settings(**production(**staging_lane(300))), TestClient(t._app()) as client:
            sign_in(client, role="admin", may_sign_off=True)
            rid, _ = t.new_draft(client, 4)
            settings.gemini_staging_day_max = 0
            with captured() as logs:
                read = t.read(client, rid)
            stopped = logs.warnings_with(f"Intake processing for {rid} stopped: today's AI allowance is used up")
            check(read["stage"] == "failed" and not logs.errors() and len(stopped) == 1 and stopped[0].exc_info is None,
                  "the website at the staging cap: one WARNING 'stopped: today's AI allowance is used up', no "
                  "traceback, no ERROR line", (read["stage"], logs.errors(), [r.getMessage() for r in stopped]))
            settings.gemini_staging_day_max = 300

            sign_in(client, role="admin", may_sign_off=True)
            rid, _ = t.new_draft(client, 4)
            t.ANSWERS.update(fails)
            try:
                with captured() as logs:
                    read = t.read(client, rid)
            finally:
                t.ANSWERS.update(real)
            failed = [r for r in logs.records if r.levelno >= logging.ERROR
                      and r.getMessage() == f"Intake processing failed for {rid}"]
            check(read["stage"] == "failed" and len(failed) == 1 and failed[0].exc_info is not None,
                  "... a 500 from Google on every model: still the ERROR 'Intake processing failed', with its "
                  "traceback", (read["stage"], logs.errors()))

            # Review R2 of #155: the staging lane with no shared quota folder
            # can send nothing at all -- its set-up, no reset ends it: still an
            # ERROR, never "today's AI allowance is used up".
            sign_in(client, role="admin", may_sign_off=True)
            rid, _ = t.new_draft(client, 4)
            settings.gemini_shared_quota_dir = ""
            before = len(t.REQUESTS)
            try:
                with captured() as logs:
                    read = t.read(client, rid)
            finally:
                settings.gemini_shared_quota_dir = str(SHARED)
            failed = [r for r in logs.records if r.levelno >= logging.ERROR
                      and r.getMessage() == f"Intake processing failed for {rid}"]
            check(read["stage"] == "failed" and len(t.REQUESTS) == before and len(failed) == 1
                  and not logs.warnings_with("allowance is used up"),
                  "the website on the staging lane with no shared quota folder (nothing sent): still the ERROR "
                  "'Intake processing failed', no 'allowance is used up' WARNING", (read["stage"], logs.errors()))

        db = SessionLocal()
        try:
            linked = db.query(ChatLink).filter(ChatLink.external_id == str(CHAT)).first() is not None
        finally:
            db.close()
        if not linked:
            link_staff()

        async def chat() -> None:
            out = Outbox()
            state.reset_session(str(CHAT))
            for _ in range(3):
                await tg.handle_photo(update(out, photo=True), None)
            settings.gemini_staging_day_max = 0
            with captured() as logs:
                await tg.handle_text(update(out, text=TEMPLATE), None)
            stopped = logs.warnings_with("AI drafting stopped: today's AI allowance is used up (DayUsedUp)")
            check(not logs.errors() and len(stopped) == 1 and "Traceback" not in stopped[0].getMessage()
                  and stopped[0].exc_info is None,
                  "the bot at the staging cap: one WARNING 'AI drafting stopped: today's AI allowance is used up "
                  "(DayUsedUp)', no traceback, no ERROR line", (logs.errors(), [r.getMessage() for r in stopped]))
            settings.gemini_staging_day_max = 300
            t.ANSWERS.update(fails)
            try:
                with captured() as logs:
                    await tg.handle_text(update(out, text=TEMPLATE), None)
            finally:
                t.ANSWERS.update(real)
            failed = [r.getMessage() for r in logs.records if r.levelno >= logging.ERROR]
            check(len(failed) == 1 and failed[0].startswith("AI drafting failed (RuntimeError)\n")
                  and "Traceback" not in failed[0] and "internal error" not in failed[0],
                  "... a 500 from Google on every model: still the ERROR 'AI drafting failed (RuntimeError)' with "
                  "where it happened, never Google's words", failed)
            # Review R2 of #155: no shared quota folder on the staging lane.
            settings.gemini_shared_quota_dir = ""
            before = len(t.REQUESTS)
            try:
                with captured() as logs:
                    await tg.handle_text(update(out, text=TEMPLATE), None)
            finally:
                settings.gemini_shared_quota_dir = str(SHARED)
            failed = [r.getMessage() for r in logs.records if r.levelno >= logging.ERROR]
            check(len(t.REQUESTS) == before and len(failed) == 1
                  and failed[0].startswith("AI drafting failed (DayUsedUp)\n")
                  and not logs.warnings_with("allowance is used up"),
                  "the bot on the staging lane with no shared quota folder (nothing sent): still the ERROR 'AI "
                  "drafting failed (DayUsedUp)', no 'allowance is used up' WARNING", (failed, len(t.REQUESTS) - before))

        with t.Settings(**production(**staging_lane(300))), \
                mock.patch.object(tg, "BURST", 10**6), mock.patch.object(tg, "BURST_LINKED", 10**6), \
                mock.patch.object(tg, "QUIET_RETRY_SECONDS", 0):
            asyncio.run(chat())
    finally:
        structured.acquire = real_acquire
        t.ANSWERS.update(real)

    # Which lane refusals are a used-up day (a WARNING) and which the
    # stack's set-up (an ERROR): each refusal as the guard itself makes it
    # (quota_guard.acquire, rate_limit._guarded -- staging_stop's real
    # words, not copies of them: review R2-3 of #155), as call_structured
    # chains it (a DayUsedUp from the last skip). day_stopped (the logs) and
    # lane_stop (the bot's word before anything is sent) read the same
    # field, LaneRefused.day, so they agree on every one.
    def every_skipped(refused):
        exc = allowance.DayUsedUp("All Gemini fallback models (a) failed across 1 configured API key(s).")
        exc.__cause__ = refused
        return exc

    key = resolve_keys(AiActor.cli())[0]
    made_up = "gemini-made-up-lite"

    def guard_refusal(model=LITE1, *, folder_fails=False, **over):
        """The LaneRefused the staging lane's guard raises for one request,
        under `over`; None when it would send (nothing is sent here)."""
        with t.Settings(**production(**{**staging_lane(300), **over})):
            try:
                if folder_fails:
                    with mock.patch.object(quota_guard, "acquire", side_effect=OSError("a lost mount (test)")):
                        rate_limit._guarded(key.rate_limit_id, model, key.fingerprint)
                else:
                    quota_guard.acquire(key.rate_limit_id, model=model, fingerprint=key.fingerprint)
                return None, None
            except quota_guard.LaneRefused as exc:
                return exc, quota_guard.lane_stop(key.rate_limit_id, model, key.fingerprint)

    for label, kw, day in (
            ("staging's day cap", {"gemini_staging_day_max": 0}, True),
            ("production's day", {"gemini_staging_prod_busy": 0}, True),
            ("the model's day reserve", {"gemini_staging_model_reserve": 10**9}, True),
            ("no per-minute share", {"gemini_staging_window_share": 0}, False),
            ("a model with no known daily limit", {"model": made_up}, False),
            ("no shared quota folder", {"gemini_shared_quota_dir": ""}, False),
            ("the shared quota folder failing", {"folder_fails": True}, False)):
        refused, said_ahead = guard_refusal(**kw)
        if not check(isinstance(refused, quota_guard.LaneRefused), f"the guard refuses for {label}", refused):
            continue
        check(getattr(refused, "day", None) is day and quota_guard.day_stopped(every_skipped(refused)) is day
              and bool(said_ahead) is day,
              f"{label} ('{refused.why.split(' (')[0][:50]}'): "
              + ("a used-up day -- a WARNING, and said before anything is sent" if day
                 else "its set-up -- an ERROR, and nothing said ahead"),
              (getattr(refused, "day", "<no .day>"), quota_guard.day_stopped(every_skipped(refused)), said_ahead))
    # The kind is the refusal's own, never its words: a day stop worded
    # anew is still one, and a set-up stop that happens to read like a day
    # stop still isn't (a string match moved with the words).
    try:
        reworded = quota_guard.LaneRefused(LITE1, "made-up words for a used-up staging day", day=True)
        lookalike = quota_guard.LaneRefused(LITE1, "staging has sent 3 requests today, its cap is 0")
        same_field = (quota_guard.day_stopped(every_skipped(reworded))
                      and not quota_guard.day_stopped(every_skipped(lookalike)))
    except TypeError as exc:
        same_field = f"TypeError: {exc}"
    check(same_field is True, "day_stopped reads LaneRefused.day, not the reason's words (review R2-3 of #155)",
          same_field)
    check(quota_guard.day_stopped(allowance.DayUsedUp("All Gemini fallback models (a) failed"))
          and not quota_guard.day_stopped(RuntimeError("All Gemini fallback models (a) failed")),
          "... a plain used-up day (no lane) is one; a failure that isn't a day stop is not")
    bot_source = (HERE.parent / "app" / "channels" / "telegram.py").read_text(encoding="utf-8")
    check("from app.ai.quota_guard import" not in bot_source and "quota_guard.day_stopped(" in bot_source,
          "the bot reaches day_stopped one way, quota_guard.day_stopped (review R6 of #155)",
          [line.strip() for line in bot_source.splitlines() if "quota_guard" in line][:4])


def main() -> int:
    t.init_db()
    for name, fn in (("1. the website on the staging lane at its day cap", website_day_cap),
                     ("2. the bot's light draft on the staging lane at its day cap", bot_day_cap),
                     ("2b. the bot's words for the reset, in Malaysia time", reset_words),
                     ("3. the website's message for each way Google fails a reading", website_messages)):
        run_section(name, fn)
    run_section("4. what the logs say: a used-up day is a WARNING, a real failure an ERROR", log_levels)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(KNOWN)} known findings")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    for finding, label, _ in KNOWN:
        print(f"  KNOWN {finding}: {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
