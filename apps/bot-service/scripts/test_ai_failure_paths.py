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
     nothing sent (QA-G3-3); the reset in Malaysia time;
  3. the website's message for each way Google can fail a reading -- busy
     (503) on every model, the day's allowance used up (429 per day), every
     model timing out, the first model busy and the last one's day spent,
     a 500 on every model -- each with the photos kept and Retry working
     once Google answers again.

Findings (KNOWN below) are printed, not failed: each is the behaviour today,
written down for its fix (plans/2026-12-20-qa/results/Q8.md). A fix turns
its KNOWN line into a check here.

    python scripts/test_ai_failure_paths.py

Makes, plates and parts are made up; the photos are coloured rectangles.
"""
import asyncio
import os
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(1, str(HERE))
for _name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_PDF_IN_CHAT", "CARLINK_STACK"):
    os.environ.pop(_name, None)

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

        settings.gemini_staging_day_max = 300
        said = len(out.sent)
        await tg.handle_text(update(out, text=TEMPLATE), None)
        session = state.find_session(str(CHAT))
        check(session is not None and session.stage == state.Stage.AWAITING_CONFIRMATION and session.draft is not None
              and session.draft.damage_summary and len(t.REQUESTS) > before and filed_count() == filed,
              "the cap back: the same words again make the draft (under review, nothing filed)",
              (session and session.stage, out.sent[said:]))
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
                bad=None) -> str:
    """A case read while Google fails as `how` says: its message (`words`),
    the run log's error code (`code`), the photos kept; then Google answers
    again (and `before` undone) and Retry reads it. Each case its own
    surveyor (at most 5 open drafts a person)."""
    from auth_helpers import sign_in

    sign_in(client, role="admin", may_sign_off=True)
    if before:
        before()
    fails, real = failing(how)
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
        check(all(w in error for w in words) and plain(error), f"{label}: the message says {' / '.join(words)}", error)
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
        one_failure(client, "busy (503) on every model, every try", lambda m: Busy(),
                    words=("busy", "photos are saved", "Retry in a few minutes"))
        one_failure(client, "the day's allowance used up (429 per day) on every model", lambda m: day_429(),
                    words=DAY_WORDS, code="day_allowance_used")
        one_failure(client, "every model timing out (our time box)", lambda m: TimeoutError("no answer within 60s"),
                    code="timeout", finding="QA-G3-1", bad=lambda e: "Retrying won't help" in e,
                    finding_label="a time-out on every model says 'The AI rejected the request on every model ... "
                                  "Retrying won't help; please report this.' -- Retry is what helps")
        one_failure(client, "every model timing out (the SDK's time-out)", lambda m: APITimeoutError("Request timed out."),
                    code="timeout", finding="QA-G3-1", bad=lambda e: "Retrying won't help" in e,
                    finding_label="the same for the SDK's own time-out")
        spent = company_fingerprint()
        one_failure(client, "the first model busy, the last one's day spent", lambda m: Busy() if m == LITE5 else None,
                    before=lambda: allowance.mark_spent(spent, LITE1, 500),
                    finding="QA-G3-2", bad=lambda e: "used up on every model" in e,
                    finding_label="one model busy and the other's day spent says the day is used up on EVERY model "
                                  "(until 4 pm) -- the busy one may answer in minutes (the message reads the LAST "
                                  "model's error only; pipeline.fallback_worthy was fixed for this, _friendly_error "
                                  "was not)")
        one_failure(client, "a 500 from Google on every model",
                    lambda m: google_error(500, "INTERNAL", "An internal error has occurred."),
                    finding="QA-G3-4", bad=lambda e: "Retrying won't help" in e,
                    finding_label="Google's own 500 INTERNAL says 'Retrying won't help; please report this.' -- "
                                  "Google's 500s are usually brief")


def main() -> int:
    t.init_db()
    for name, fn in (("1. the website on the staging lane at its day cap", website_day_cap),
                     ("2. the bot's light draft on the staging lane at its day cap", bot_day_cap),
                     ("2b. the bot's words for the reset, in Malaysia time", reset_words),
                     ("3. the website's message for each way Google fails a reading", website_messages)):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(KNOWN)} known findings")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    for finding, label, _ in KNOWN:
        print(f"  KNOWN {finding}: {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
