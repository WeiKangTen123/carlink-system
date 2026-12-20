"""One structured-output Gemini call, walked through every key and model.

Originally the body of extraction.draft_report. Pulled out once dashboard
intake added a second kind of call (photo sorting, see ai/triage.py) that
needs exactly the same fallback, rate-limit and retry behaviour -- two
copies of this loop would drift the first time either was tuned.

Every call is for an AiActor (ai/keys.py), a required keyword: forgetting it
is a crash in the tests, never a call quietly made on the company's key.
"""
import base64
import hashlib
import inspect
import logging
import mimetypes
import re
import threading
import time
from pathlib import Path
from typing import Callable, TypeVar

from app.ai import allowance, runs
from app.ai.client import get_client
from app.ai.keys import (
    AI_KEY_INVALID,
    AI_QUOTA_USED,
    AiActor,
    AiUnavailable,
    last4,
    record_result,
    refusal,
    resolve_keys,
    scrub,
)
from app.ai import quota_guard
from app.ai.quota_guard import LaneRefused
from app.ai.rate_limit import (
    SlotDeadline,
    acquire,
    acquire_retry,
    is_rate_limit_error,
    retry_after_seconds,
    slot_deadline,
)
from app.config import (
    ANY,
    SEED_MAX,
    SEED_PHOTOS,
    image_resolutions,
    read_tools_by_model,
    seed_setting,
    settings,
    thinking_levels,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# refusal()'s verdicts that mean a model's allowance is gone for the day on
# a key: "quota" (used up) and "no_allowance" ("limit: 0", none at all).
DAY_VERDICTS = ("quota", "no_allowance")

# Extra time allowed on top of a call's own timeout before giving up on it.
# The SDK's per-request timeout doesn't always bound a call -- a test call
# to a preview model ran for minutes past timeout=60 -- so the limit is
# enforced here, on the wall clock.
DEADLINE_MARGIN = 15.0


def _create_within(deadline: float, create: Callable[..., T], **kwargs) -> T:
    """Runs one SDK call, giving up after `deadline` seconds.

    A thread can't be killed, so a call that overruns is left to finish on
    its own (daemon thread, result discarded) while the chain moves on to
    the next model. A fresh thread per call rather than a pool, so a few
    stuck calls can never queue up the ones behind them.
    """
    box: dict = {}
    done = threading.Event()

    def run() -> None:
        try:
            box["result"] = create(**kwargs)
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="gemini-call", daemon=True).start()
    if not done.wait(deadline):
        raise TimeoutError(f"no answer within {deadline:.0f}s")
    if "error" in box:
        raise box["error"]
    return box["result"]

# Dashboard intake sends the 1600px WebP previews (storage/files.py) rather
# than full camera originals, and HEIC straight from iPhones. Neither is in
# every platform's mimetypes table, and the image/jpeg fallback below would
# mislabel them.
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/heic", ".heic")


def image_part(path: str, kind: str | None = None, resolutions: str | None = None) -> dict:
    """An inline image input for client.interactions.create.

    kind: the photo's kind as the sorter filed it (ai/triage.PHOTO_KINDS),
    "unsorted" for a photo not sorted, on the reading call. The image then
    carries the resolution settings.gemini_image_resolution names for that
    kind (image_resolution). None -- sorting, the bot, which know no
    kinds -- sends the image as before, at Gemini's default.
    resolutions: another table written like that setting, used in its
    place (E12b: the main read's settings.gemini_image_resolution_main_read);
    None: the setting's.
    """
    media_type, _ = mimetypes.guess_type(path)
    part = {
        "type": "image",
        "data": base64.b64encode(Path(path).read_bytes()).decode("utf-8"),
        "mime_type": media_type or "image/jpeg",
    }
    resolution = image_resolution(kind, resolutions)
    if resolution:
        part["resolution"] = resolution
    return part


def image_resolution(kind: str | None, resolutions: str | None = None) -> str | None:
    """The "resolution" for a reading-call photo of this kind: its entry in
    settings.gemini_image_resolution (or in `resolutions`, when given), else
    the "*" entry, else None (no key sent: Gemini's default, "high" on
    Gemini 3). Per image because the Interactions API has no request-wide
    media resolution, and per kind because a close-up of a dent wants the
    detail an overview doesn't -- ultra_high is 2240 tokens a photo against
    1120, on a 32-photo call."""
    if kind is None:
        return None
    table = image_resolutions(settings.gemini_image_resolution if resolutions is None else resolutions)
    return table.get(kind) or table.get(ANY)


# call_structured's purpose -> the settings that tune that kind of call
# (config.gemini_thinking_level_read / _sort and gemini_read_tools). Keyed
# by the purpose each caller already passes -- extraction.draft_report,
# triage.triage_photos -- so none of them changes; the benchmark keys its
# accounting by them too. The Telegram bot drafts through draft_report, so
# "draft" is its call as well. A purpose not here (annex suggestions) is
# sent as it always was.
CALL_KINDS = {"draft": "read", "photo sort": "sort"}
# Contract 8 D2: a zone call (ai/zone_read.py) is part of the reading.
# Contract 9: on its own light chain (settings.gemini_zone_chain), it takes
# the reading's thinking level for each model -- the lites read at "high"
# -- but never the reading's tools: zoom measured no gain, and a zone call
# isn't asked to use them.
CALL_KINDS["draft_zone"] = "zone"
# Contract 10: the linked check of the linked parts (ai/link_check.py), on
# its own light chain (settings.gemini_link_chain) with its own thinking
# level (settings.gemini_thinking_level_link, unset: none sent).
CALL_KINDS["link"] = "link"
# A kind of call that takes another kind's thinking level setting.
THINKING_OF = {"zone": "read"}
# B9 (R-batching): the rescue sort of the photos about to drop out of every
# read (ai/triage.rescue_photos) always thinks at "low" -- a call that only
# runs with settings.intake_sort_rescue "on".
CALL_KINDS["photo rescue"] = "rescue"
# Kinds with a fixed thinking level, used when no setting names one.
FIXED_THINKING = {"rescue": "low"}


def request_settings(purpose: str, model_id: str, seed: int | None = None) -> dict:
    """The generation settings to add to one try's request: generation_config
    with a thinking_level, and tools on the reading call -- each for this
    model of the chain, or for every model. {} when none is set -- the
    request is then byte for byte what it was before they existed. Field
    names as google-genai's interactions.create takes them (2.22.0 and
    3.7.0: GenerationConfigParam.thinking_level and .seed, the
    code_execution ToolParam).

    seed: call_seed's number for this call (settings.gemini_seed), put in
    generation_config beside the level -- the dict made for it when no
    level is set. None (the switch off): nothing added."""
    kind = CALL_KINDS.get(purpose)
    if kind is None:
        return {}
    extra: dict = {}
    levels = thinking_levels(getattr(settings, f"gemini_thinking_level_{THINKING_OF.get(kind, kind)}", None))
    level = levels.get(model_id) or levels.get(ANY) or FIXED_THINKING.get(kind)
    generation: dict = {}
    if level:
        generation["thinking_level"] = level
    if seed is not None:
        generation["seed"] = seed
    if generation:
        extra["generation_config"] = generation
    if kind == "read":
        table = read_tools_by_model(settings.gemini_read_tools)
        tools = table.get(model_id) or table.get(ANY)
        if tools:
            extra["tools"] = [{"type": name} for name in tools]
    return extra


# The gemini_seed values already warned about (seed_mode): one warning each,
# not one a call.
_SEED_WARNED: set[str] = set()


def seed_mode() -> int | str | None:
    """settings.gemini_seed as config.seed_setting reads it: None (off), a
    number, or "photos". Settings() already turned a bad value into off with
    a warning (config.normal_seed); one assigned past that check (the
    benchmark and the tests set `settings` directly) is off here too,
    warned once -- never an error on a call."""
    value = getattr(settings, "gemini_seed", None)
    try:
        return seed_setting(value)
    except ValueError as exc:
        if str(value) not in _SEED_WARNED:
            _SEED_WARNED.add(str(value))
            logger.warning("%s -- no seed sent", exc)
        return None


def photos_seed(input_parts: list[dict]) -> int:
    """GEMINI_SEED=photos: one number for the call's images -- each image's
    bytes (its base64 decoded) hashed with sha256, those hashes in the order
    sent hashed again, the first 4 bytes as a number 0 to SEED_MAX (Gemini's
    seed is an int32). The same photos in the same order give the same seed;
    another photo, one more or fewer, or the same in another order, another
    (bar a 1 in 2**31 clash). Text parts are not in it. A call with no image
    gets the seed of no photos, one fixed number."""
    whole = hashlib.sha256()
    for part in input_parts:
        if not isinstance(part, dict) or part.get("type") != "image":
            continue
        data = part.get("data") or ""
        try:
            raw = base64.b64decode(data, validate=True)
        except Exception:  # not base64: its text, which is just as stable
            raw = str(data).encode("utf-8")
        whole.update(hashlib.sha256(raw).digest())
    return int.from_bytes(whole.digest()[:4], "big") & SEED_MAX


def call_seed(purpose: str, input_parts: list[dict]) -> int | None:
    """The seed every try of this call sends (request_settings' seed), worked
    out once per call: None for a purpose not in CALL_KINDS (annex
    suggestions, sent as always) or with settings.gemini_seed off; else the
    setting's number, or photos_seed of these inputs."""
    if purpose not in CALL_KINDS:
        return None
    mode = seed_mode()
    if mode == SEED_PHOTOS:
        return photos_seed(input_parts)
    return mode if isinstance(mode, int) else None


def store_setting() -> dict:
    """{"store": False} while settings.gemini_store_off (contract 9, the
    default): Google keeps nothing of the call -- the photos included --
    for later retrieval, which nothing here asks for. {} when off: the
    request as before, with no store field."""
    return {"store": False} if getattr(settings, "gemini_store_off", True) else {}


def continuation_setting(create: Callable) -> dict:
    """{"automatic_continuation": False} when this client's
    interactions.create takes that argument, else {}.

    google-genai 3.7.0 added it, on by default: an answer the server stops
    at its per-request output limit (status "requires_continuation") is
    resumed by the SDK itself, request after request, each sending the
    whole input -- every photo -- again (store=False), with no cap. None of
    those extra requests takes a rate-limit slot or counts in the shared
    quota guard or the day allowance; a 429 on one comes back as
    ContinuationInterruptedError, with no status for refusal() to read; and
    the tokens are summed over them. Off, a try is one request, as on
    2.22.0: the cut-off answer doesn't parse and the try fails as "schema".
    A keyword of create(), not a field of the request JSON. 2.22.0 refuses
    it (TypeError), and the tests' fakes don't name it: neither is given it,
    so this code also runs on an image that still has 2.22.0 (a benchmark
    copied into an older container)."""
    try:
        takes = "automatic_continuation" in inspect.signature(create).parameters
    except (TypeError, ValueError):
        takes = False
    return {"automatic_continuation": False} if takes else {}


def tools_try(extra: dict, timeout: float, system_instruction: str, tools_note: str | None = None) -> tuple[float, str]:
    """(timeout, system instruction) of one try, given its request_settings
    (contract 8 D1). A try carrying tools gets settings.gemini_read_tools_
    timeout when set -- the model runs its code before it answers -- and
    the caller's tools_note on a line of its own after the prompt: a model
    given a tool it isn't asked to use may never use it. A try without
    tools is sent exactly as before, whatever is set."""
    if not extra.get("tools"):
        return timeout, system_instruction
    timeout = settings.gemini_read_tools_timeout or timeout
    if tools_note:
        system_instruction = f"{system_instruction}\n{tools_note}"
    return timeout, system_instruction


# Seconds to wait before asking a busy model (is_overloaded) once more, and
# before asking the whole chain again when every model was busy.
OVERLOADED_RETRY_SECONDS = 8.0
CHAIN_BUSY_RETRY_SECONDS = 20.0

_OVERLOADED = re.compile(r"\b503\b|UNAVAILABLE|overloaded|high demand", re.IGNORECASE)


def is_overloaded(error: Exception) -> bool:
    """Google answered "busy, try again later" (503 UNAVAILABLE, "currently
    experiencing high demand") rather than refusing this request."""
    if isinstance(error, ValueError):
        return False  # an answer that didn't parse, whatever it quotes
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if isinstance(status, int):
        return status == 503
    return bool(_OVERLOADED.search(str(error)))


def call_structured(
    *,
    purpose: str,
    system_instruction: str,
    input_parts: list[dict],
    schema: dict,
    parse: Callable[[str], T],
    models: list[str],
    actor: AiActor,
    timeout: float = 45.0,
    judge_key: bool = True,
    tools_note: str | None = None,
    max_tries: int | None = None,
    deadline: float | None = None,
    once_per_model: bool = False,
    _busy_round: int = 0,
) -> T:
    """Returns parse(raw JSON text) from the first key/model that produces
    output parse() accepts.

    parse runs inside the fallback: a response that fails validation moves
    on to the next model exactly like a transport error does, since a
    malformed answer is no more usable than none.

    actor: who the call is for. Their keys are looked up now, for this
    call (keys.resolve_keys). Google refusing their own key, or its
    allowance running out on every model (or never there: no billing), is
    kept on its row (keys.record_result) and the next key is tried: the
    company's, if they may use it. Raises AiUnavailable when there is no key
    to try, or when their own key was the only one and failed that way.
    Errors are told apart by keys.refusal, which knows both of the SDK's
    error families.

    A model whose free allowance for the day is used up on a key -- any key,
    the company's too -- is remembered until Google's reset (ai/allowance.py)
    and skipped on that key until then, with nothing sent.

    judge_key=False: what this call's chain says about an own key is not
    stored on it (the call still ends in AiUnavailable when that key was all
    there was). The extra calls pass it (the retired second look first):
    their own short chain being used up says nothing about the reading's
    models, and storing "quota" (or "invalid" for "limit: 0") would switch
    the person's key off for every AI call (review, 2026-11-09).

    tools_note: words added to the system prompt on a try whose request
    carries tools (tools_try), e.g. the reading's ZOOM_NOTE; never on any
    other try.

    max_tries: at most this many requests in all -- every key, model and
    retry -- and no second round when every model was busy; a retry's wait
    is skipped when no try is left for it. The linked check's "one retry,
    then unchanged" (contract 10). None (every other call): no cap.

    deadline: a time.monotonic() past which no request starts, and no wait
    begins that would end past it; each request's timeout is cut to the
    time left. A caller's time box that gives up on the call (its thread
    can't be killed) then knows nothing more is sent in the background.
    None (every other call): none.

    once_per_model: each model of the chain asked at most once on a key --
    no wait-and-retry on the same model after a "busy" (503) or a per-minute
    429, and no "all busy" round after the chain -- so a capped call
    (max_tries) reaches the chain's next model instead of spending its tries
    on the first one. F1's second try (intake/pipeline). False (every other
    call): as before.
    """
    # Two nested fallbacks. Inner: each model in the chain, since they have
    # independent per-model quotas. Outer: each key, since every model
    # shares one key's allowance -- once a key is exhausted across the
    # whole chain, only a different key helps. Ordered so a single key's
    # full chain is tried before moving on, rather than burning every key
    # on the first model.
    keys = resolve_keys(actor)
    last_error: Exception | None = None
    # Whether every try so far failed for the day's allowance (a skip, or a
    # 429 per day / "limit: 0"): then the call ends in allowance.DayUsedUp.
    all_day = True
    # Whether every model that was asked answered "busy" (is_overloaded):
    # then the whole chain is asked once more after CHAIN_BUSY_RETRY_SECONDS.
    # None until a model answers; a model skipped for its spent day leaves it
    # as it is -- the strong model is spent most of the day, which is when
    # the light ones being busy matters (review, 2026-11-10).
    all_busy = None
    # The AiUnavailable code of each own key that failed for its own reasons.
    refused: list[str] = []
    # The requests sent so far (max_tries), and whether max_tries or the
    # deadline has ended the call: nothing more is sent, and a key whose
    # chain wasn't all tried is not judged on the part that was.
    tries = 0
    stopped = False

    def no_more(wait: float = 0.0) -> bool:
        return ((max_tries is not None and tries >= max_tries)
                or (deadline is not None and time.monotonic() + wait >= deadline))

    # The run log (ai/runs.py) gets the request's size once, and each try
    # below as it ends, through the calling thread's collector.
    if not _busy_round:
        runs.note_input(_input_size(system_instruction, input_parts))
    # C1: the schema's hash, once (the same on every try); each try sent
    # adds its own system instruction's (a tools try's carries its note).
    schema_sha = runs.json_sha(schema)
    # GEMINI_SEED: the same seed on every try of this call (None: off, none
    # sent -- the request as before).
    seed = call_seed(purpose, input_parts)

    for key in keys:
        client = get_client(key)
        own = key.source == "own"
        # refusal() of each model's last error, for an own key.
        verdicts: list[str | None] = []
        # The last error Google itself sent for this key in this call: the
        # words its row keeps (record_result). None when every model was
        # skipped below.
        key_error: Exception | None = None
        for model_id in models:
            # This model's free day is used up on this key: skipped with no
            # request and no rate-limit slot. Asking anyway would only get
            # the same 429 (whose "retry in 33s" we used to wait out), every
            # call until midnight Pacific. To the key's outcome below it is
            # the 429 it would have been.
            spent_until = allowance.spent_until(key.fingerprint, model_id)
            if spent_until is not None:
                logger.info(
                    "Gemini model %r skipped on %s: its free daily allowance is used up until %s",
                    model_id, key.label, allowance.iso(spent_until),
                )
                _note_attempt(key, model_id, "day_spent", 0.0, time.monotonic(), None, spent_until=spent_until)
                verdicts.append("no_allowance" if allowance.limit(key.fingerprint, model_id) == 0 else "quota")
                last_error = allowance.DaySpent(model_id)
                continue
            if no_more():
                stopped = True
                break
            # Every attempt takes a slot, not just the first. Previously the
            # gate ran once before these loops, so a draft that fell through
            # the chain fired up to five requests back-to-back -- which is
            # what tripped the quota during testing.
            try:
                # Past the call's deadline, no slot is taken (and nothing
                # sent): SlotDeadline. None: no limit, as always.
                with slot_deadline(deadline):
                    waited = _slot(key, model_id)
            except SlotDeadline:
                stopped = True
                break
            except LaneRefused as exc:
                # The staging lane's share of the one shared key is used up
                # (ai/quota_guard.py): skipped with nothing sent, like a
                # spent day -- no fault of the key.
                _lane_refused(key, model_id, exc)
                verdicts.append(None)
                last_error = exc
                continue
            if no_more():
                # The wait for a slot ran past the deadline.
                stopped = True
                break
            verdict = None
            # Per model: a thinking level or a tool may be set for one model
            # of the chain only.
            extra = request_settings(purpose, model_id, seed=seed)
            try_timeout, system = tools_try(extra, timeout, system_instruction, tools_note)
            sent = (runs.text_sha(system), schema_sha)
            # The seed this try sends, as sent (None: none), for the run log.
            sent_seed = (extra.get("generation_config") or {}).get("seed")
            # One retry per model on a per-minute 429, using the delay the
            # server itself supplies. Falling straight through to the next
            # model is pointless: it draws on the same per-key quota and
            # 429s too. (A day's 429 is not retried: see below.)
            for attempt in (1, 2):
                if attempt == 2:
                    # With the shared quota folder every request sent takes
                    # a slot, a retry too (0 and nothing done without it, as
                    # before: rate_limit.acquire_retry).
                    try:
                        with slot_deadline(deadline):
                            extra_wait = _retry_slot(key, model_id)
                    except SlotDeadline:
                        stopped = True
                        break
                    except LaneRefused as exc:
                        _lane_refused(key, model_id, exc)
                        last_error = exc
                        break
                    if extra_wait > 0:
                        waited += extra_wait
                        if no_more():
                            stopped = True
                            break
                started = time.monotonic()
                interaction = None
                tries += 1
                this_timeout = try_timeout if deadline is None else max(1.0, min(try_timeout, deadline - started))
                try:
                    create = client.interactions.create
                    interaction = _create_within(
                        this_timeout + DEADLINE_MARGIN,
                        create,
                        model=model_id,
                        system_instruction=system,
                        input=input_parts,
                        response_format={
                            "type": "text",
                            "mime_type": "application/json",
                            "schema": schema,
                        },
                        # Without this, a stalled call hangs indefinitely
                        # (hit directly while testing model candidates --
                        # one call sat for 100+s with no response and no
                        # error), tying up a worker for no benefit since the
                        # point of the chain is to keep trying other models.
                        timeout=this_timeout,
                        # A model that refuses a setting (a thinking level
                        # it hasn't got) answers 400: that try fails like
                        # any other error and the chain moves on.
                        **extra,
                        **store_setting(),
                        # One request per try: the SDK's own continuation
                        # off (3.7.0+), whose extra requests no guard sees.
                        **continuation_setting(create),
                    )
                    result = _parse_answer(parse, interaction)
                    # Which model actually answered. The fallbacks return
                    # visibly thinner analyses (no photo reference, bounding
                    # box or confidence), and without this line a thin draft
                    # in production is indistinguishable from a bug.
                    logger.info("Gemini %s produced by %r on %s", purpose, model_id, key.label)
                    record_result(actor, key, "ok")
                    _note_attempt(key, model_id, "ok", waited, started, interaction, sent=sent, seed=sent_seed)
                    return result
                except Exception as exc:
                    last_error = key_error = exc
                    said = refusal(exc)
                    all_busy = is_overloaded(exc) and all_busy is not False
                    if said not in DAY_VERDICTS:
                        all_day = False
                    # The day's allowance gone on this model: remembered
                    # until the reset, whoever's key it is -- the company
                    # key's free day runs out just the same.
                    spent_until = None
                    if said in DAY_VERDICTS:
                        spent_until = allowance.mark_spent(key.fingerprint, model_id, allowance.limit_from(exc))
                    _note_attempt(
                        key, model_id, _outcome(exc, interaction), waited, started, interaction, spent_until=spent_until,
                        busy=interaction is None and is_overloaded(exc), sent=sent, seed=sent_seed,
                    )
                    # What it says about the key itself is kept for an own
                    # key only; a company key's row is left as before P4.
                    verdict = said if own else None
                    # A refused key or a spent day's allowance won't come
                    # back in 30 seconds: no wait, straight to the next.
                    # Only a per-minute 429 (no verdict) is waited out.
                    delay = retry_after_seconds(exc) if said is None and is_rate_limit_error(exc) else None
                    # Google "busy" (503, "high demand"): usually gone in
                    # seconds, and the light models -- what most reads run
                    # on -- see it most. One short wait on the same model
                    # beats ending a run whose last models are both busy.
                    if delay is None and said is None and is_overloaded(exc):
                        delay = OVERLOADED_RETRY_SECONDS
                    # No try left for the retry, or it would start past the
                    # deadline (no_more): not waited for -- on to the next
                    # model, if a try is left for it.
                    if delay is not None and attempt == 1 and not once_per_model and not no_more(delay):
                        logger.warning(
                            "Gemini model %r rate-limited or busy on %s; waiting %.1fs before asking again",
                            model_id, key.label, delay,
                        )
                        time.sleep(delay)
                        # The retry's wait is the one the server asked for.
                        waited = delay
                        continue
                    # runs.scrub_error, not only the key scrub: a validation
                    # error quotes the model's answer, which on a public
                    # report can repeat the sender's own words.
                    logger.warning(
                        "Gemini model %r failed on %s, trying next: %s",
                        model_id, key.label, runs.scrub_error(str(exc), (key.value,)),
                    )
                    break
            if stopped:
                # The retry's slot would come past the deadline (shared
                # quota folder only): no more requests in this call.
                break
            verdicts.append(verdict)
            if verdict == "invalid":
                break  # Google refused the key itself: no other model will take it
        if stopped:
            break  # this key's chain not all tried: nothing to say of the key; no other key
        outcome = _key_outcome(verdicts) if own else None
        if outcome:
            # Every model skipped and the key already marked quota (being
            # tried again after QUOTA_RETRY_AFTER): nothing new was learned,
            # and recording it would wipe the row's words from Google.
            if judge_key and (key_error is not None or not key.retrying):
                record_result(actor, key, outcome, key_error)
            refused.append(AI_QUOTA_USED if outcome == "quota" else AI_KEY_INVALID)

    if refused and len(refused) == len(keys):
        # Their own key was all they had: say what's wrong with it rather
        # than "the AI failed". (Not chained: the SDK's error stays in the
        # log lines above, scrubbed.)
        raise AiUnavailable(refused[-1]) from None
    if (all_busy and not _busy_round and max_tries is None and not once_per_model
            and not no_more(CHAIN_BUSY_RETRY_SECONDS)):
        # Every model of the chain said "busy" (each already asked twice):
        # a short pause and one more round, rather than failing a run when
        # the light models -- what most reads run on -- are all busy at once.
        logger.warning("Every Gemini model was busy; asking the chain again in %.0fs", CHAIN_BUSY_RETRY_SECONDS)
        time.sleep(CHAIN_BUSY_RETRY_SECONDS)
        return call_structured(
            purpose=purpose, system_instruction=system_instruction, input_parts=input_parts, schema=schema,
            parse=parse, models=models, actor=actor, timeout=timeout, judge_key=judge_key, tools_note=tools_note,
            deadline=deadline, _busy_round=1,
        )
    raise (allowance.DayUsedUp if all_day and last_error is not None else RuntimeError)(
        f"All Gemini fallback models ({', '.join(models)}) failed "
        f"across {len(keys)} configured API key(s)."
    ) from _scrubbed(last_error, keys)


def _without_fences(text: str | None) -> str:
    """The answer without a ```json ... ``` fence round it."""
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text


def _get(item, name: str):
    """A field of an SDK object, or of the same as a plain dict."""
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def _steps(interaction) -> list:
    steps = _get(interaction, "steps")
    return list(steps) if isinstance(steps, (list, tuple)) else []


def _answer_text(interaction) -> str | None:
    """The text parsed as the answer: the run of text items that ends the
    model's last output, by google-genai 2.22.0's output_text rule
    (_gaos/google_genai.py _output_properties_from_steps) -- what every
    benchmark and gate so far was measured on. 3.0 changed that rule: it
    skips a "thought" step (and a model_output step without a content list)
    inside the run, so text either side of a thought comes back joined
    ("Let me look." + the JSON) and no longer parses. Worked out here from
    the steps, so an SDK upgrade can't change which text is read. An
    interaction with no steps, or no text item in them (the tests' fakes),
    gives the SDK's own output_text, as before; text items that are all
    empty give "", as 2.22.0 did (3.x could still find text past a thought
    there)."""
    parts: list[str] = []
    collecting = False
    for step in reversed(_steps(interaction)):
        kind = _get(step, "type")
        if kind == "user_input":
            break
        content = _get(step, "content") if kind == "model_output" else None
        if not isinstance(content, list):
            if collecting:
                break
            continue
        stop = False
        for item in reversed(content):
            if _get(item, "type") == "text":
                collecting = True
                text = _get(item, "text")
                parts.append(text if isinstance(text, str) else "")
            elif collecting:
                stop = True
                break
        if stop:
            break
    return "".join(reversed(parts)) if parts else _get(interaction, "output_text")


def _code_ran(interaction) -> bool:
    return any(str(_get(step, "type") or "").startswith("code_execution") for step in _steps(interaction))


# How many of the model's last text items are looked through for its JSON
# answer when the SDK's output_text isn't it (_answer_candidates).
ANSWER_TEXTS_TRIED = 6


def _answer_candidates(interaction) -> list[str]:
    """Where else the JSON answer may be once the model ran code (contract 8
    D1). The interaction's steps are then its thoughts, code, the code's
    results, and text; _answer_text (google-genai 2.22.0's output_text
    rule) is the run of text items that ends the last model output after
    the last code step -- the answer, normally. But a run of two items
    ("Here is the JSON:" and the JSON) comes back joined, and an answer
    written before a last code step leaves a closing remark as the answer
    text. So: each text item of the
    model's output since the request, newest first, and the {...} inside
    each."""
    texts: list[str] = []
    for step in reversed(_steps(interaction)):
        kind = _get(step, "type")
        if kind == "user_input":
            break
        if kind != "model_output":
            continue
        for item in reversed(_get(step, "content") or []):
            text = _get(item, "text")
            if _get(item, "type") == "text" and isinstance(text, str) and text.strip():
                texts.append(text)
    out: list[str] = []
    for text in texts[:ANSWER_TEXTS_TRIED]:
        text = _without_fences(text)
        out.append(text)
        start, end = text.find("{"), text.rfind("}")
        if 0 <= start < end:
            out.append(text[start:end + 1])
    return list(dict.fromkeys(out))


def _parse_answer(parse: Callable[[str], T], interaction) -> T:
    """parse() of the answer: _answer_text, google-genai 2.22.0's
    output_text, as always. Only when that fails and the model ran code are
    the other text items tried (_answer_candidates); the first parse()
    accepts is the answer, and when none is, the answer text's own error is
    raised -- the try fails as "schema", as before. A reading without tools
    is parsed exactly as it was."""
    raw_output = _without_fences(_answer_text(interaction))
    try:
        return parse(raw_output)
    except Exception as exc:
        if not _code_ran(interaction):
            raise
        error = exc
    for text in _answer_candidates(interaction):
        if text == raw_output:
            continue
        try:
            return parse(text)
        except Exception:
            continue
    raise error


def _input_size(system_instruction: str, input_parts: list[dict]) -> int:
    """What a call sends, in bytes: the system prompt, the texts and the
    images as sent (base64)."""
    size = len((system_instruction or "").encode("utf-8"))
    for part in input_parts:
        if part.get("type") == "image":
            size += len(part.get("data") or "")
        elif part.get("type") == "text":
            size += len((part.get("text") or "").encode("utf-8"))
    return size


def _outcome(exc: Exception, interaction) -> str:
    """One failed try, for the run log: schema (the model answered, parse()
    refused it), 429, timeout (ours or the SDK's), or error. (A try never
    sent, its model's day used up, is "day_spent".)"""
    if interaction is not None:
        return "schema"
    if is_rate_limit_error(exc):
        return "429"
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    return "error"


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _tokens(interaction) -> tuple[int | None, int | None]:
    """(prompt, output) tokens when the response says: the interactions
    API's usage, or generate_content's usage_metadata. (None, None) when it
    doesn't -- never a made-up 0."""
    usage = getattr(interaction, "usage", None)
    if usage is not None:
        return _count(getattr(usage, "total_input_tokens", None)), _count(getattr(usage, "total_output_tokens", None))
    meta = getattr(interaction, "usage_metadata", None)
    if meta is not None:
        return _count(getattr(meta, "prompt_token_count", None)), _count(getattr(meta, "candidates_token_count", None))
    return None, None


def _thought_tokens(interaction) -> int | None:
    """Thinking tokens, when the response says: billed as output but
    reported apart from it -- what a thinking level costs."""
    usage = getattr(interaction, "usage", None)
    if usage is not None:
        return _count(getattr(usage, "total_thought_tokens", None))
    meta = getattr(interaction, "usage_metadata", None)
    if meta is not None:
        return _count(getattr(meta, "thoughts_token_count", None))
    return None


def _tool_calls(interaction) -> int:
    """Code the model ran on this try (its code_execution_call steps):
    whether a tools trial used the tool at all."""
    return sum(1 for step in _steps(interaction) if _get(step, "type") == "code_execution_call")


def _tool_tokens(interaction) -> int | None:
    """Tokens of what the tools handed back to the model (the code's output,
    the crops it made), when the response says: usage.total_tool_use_tokens
    -- what zooming costs on top of the photos."""
    usage = getattr(interaction, "usage", None)
    return _count(getattr(usage, "total_tool_use_tokens", None)) if usage is not None else None


def _slot(key, model_id: str) -> float:
    """The rate-limit slot for one request. Without the shared quota folder,
    acquire(key) exactly as before; with it (or in the staging lane), the
    model and the key's fingerprint go too, for the day counts and the
    staging rules (ai/quota_guard.py)."""
    if quota_guard.mode() == "local":
        return acquire(key.rate_limit_id)
    return acquire(key.rate_limit_id, model=model_id, fingerprint=key.fingerprint)


def _retry_slot(key, model_id: str) -> float:
    """The slot for asking the same model again: none without the shared
    folder (0, as before), one with it (rate_limit.acquire_retry)."""
    if quota_guard.mode() == "local":
        return 0.0
    return acquire_retry(key.rate_limit_id, model=model_id, fingerprint=key.fingerprint)


def _lane_refused(key, model_id: str, exc: LaneRefused) -> None:
    """A request the shared quota guard's staging lane may not send
    (ai/quota_guard.py): logged, and noted in the run log as a try not sent
    ("day_spent", like a model whose free day is used up, so the run log
    and the benchmark count it as never sent), with the guard's reason."""
    logger.info("Gemini model %r not asked on %s: %s", model_id, key.label, exc.why)
    _note_attempt(key, model_id, "day_spent", 0.0, time.monotonic(), None,
                  spent_until=allowance.next_reset(), lane_stop=exc.why)


def _note_attempt(key, model_id: str, outcome: str, waited, started: float, interaction, *, spent_until=None,
                  busy: bool = False, lane_stop: str | None = None,
                  sent: tuple[str | None, str | None] | None = None, seed: int | None = None) -> None:
    """One try for the run log (ai/runs.py). Never raises: a log that can't
    be kept must not turn an answer into a failure. waited: seconds spent
    before the try was sent (a rate-limit slot, or the delay a 429 asked
    for). spent_until: when the model's free day on this key comes back,
    on a try skipped for it (day_spent) or a 429 that said it was used up
    -- what the review step's "Read by the backup model" notice is told.
    busy: Google said "busy, try again" (503, is_overloaded) -- kept on the
    try (contract 9), so the run log and the benchmark can count 503s apart
    from the other errors. sent (C1): (prompt_sha, schema_sha) of a try that
    was sent -- runs.text_sha of its system instruction, runs.json_sha of its
    schema; None for a try never sent (its model's day used up, the staging
    lane's share), which sent nothing to hash. seed: the generation_config
    seed the try sent (GEMINI_SEED), kept as "seed"; None (none sent, the
    switch off): no key, the entry as before. "cut_off": True on a try whose
    answer Google stopped part-way (status "requires_continuation", not
    resumed: continuation_setting), beside its outcome -- still "schema"
    when the part doesn't parse -- so the run log and the benchmark can
    count cut-off answers; absent otherwise."""
    try:
        attempt = {
            "model": model_id,
            "key_source": key.source,
            "key_last4": last4(key.value) if key.value else None,
            "outcome": outcome,
            "waited_s": round(float(waited), 1) if isinstance(waited, (int, float)) and not isinstance(waited, bool) else 0.0,
            "ms": 0 if outcome == "day_spent" else int((time.monotonic() - started) * 1000),
        }
        if spent_until is not None:
            attempt["spent_until"] = allowance.iso(spent_until)
        if busy:
            attempt["busy"] = True
        if interaction is not None and _get(interaction, "status") == "requires_continuation":
            attempt["cut_off"] = True
        # Why the shared quota guard's staging lane didn't send it.
        if lane_stop:
            attempt["lane_stop"] = lane_stop
        # The prompt version and packs of a call made with a light-model
        # switch on (runs.prompt_tag); none otherwise.
        tag = runs.current_prompt_tag()
        if tag:
            attempt["prompt"] = tag
        # C1: what this try sent, hashed -- every call, packs named or not.
        if sent:
            if sent[0]:
                attempt["prompt_sha"] = sent[0]
            if sent[1]:
                attempt["schema_sha"] = sent[1]
        if seed is not None:
            attempt["seed"] = seed
        prompt_tokens, output_tokens = _tokens(interaction) if interaction is not None else (None, None)
        if prompt_tokens is not None:
            attempt["prompt_tokens"] = prompt_tokens
        if output_tokens is not None:
            attempt["output_tokens"] = output_tokens
        thought_tokens = _thought_tokens(interaction) if interaction is not None else None
        if thought_tokens is not None:
            attempt["thought_tokens"] = thought_tokens
        tool_calls = _tool_calls(interaction) if interaction is not None else 0
        if tool_calls:
            attempt["tool_calls"] = tool_calls
        tool_tokens = _tool_tokens(interaction) if interaction is not None else None
        if tool_tokens is not None:
            attempt["tool_tokens"] = tool_tokens
        runs.note_attempt(attempt)
    except Exception:
        logger.warning("AI run log: couldn't note a Gemini try", exc_info=True)


def _key_outcome(verdicts: list[str | None]) -> str | None:
    """What an own key's models, all failed, say about the key itself
    (keys.record_result's outcomes), or None when it's no fault of the key:
    refused ("invalid", which stops the chain); out of allowance on every
    model -- "no_allowance" when none ever had any (billing off), else
    "quota"."""
    if not verdicts:
        return None
    if verdicts[-1] == "invalid":
        return "invalid"
    if all(v == "no_allowance" for v in verdicts):
        return "no_allowance"
    if all(v in ("quota", "no_allowance") for v in verdicts):
        return "quota"
    return None


def _scrubbed(error: Exception | None, keys) -> Exception | None:
    """A copy of the last error, holding only its scrubbed text, to chain
    the final RuntimeError from: that cause is shown (intake's message) and
    logged (its traceback), and the SDK's own error can quote the key it was
    sent with -- a company key's too. Built-in types (TimeoutError from
    _create_within, ValueError from parse) keep their type."""
    if error is None:
        return None
    if isinstance(error, allowance.DaySpent):
        return error  # our own words (a model name), never Google's: nothing to scrub
    text = str(error)
    for key in keys:
        text = scrub(text, key.value)
    text = scrub(text)
    if type(error).__module__ == "builtins":
        try:
            return type(error)(text)
        except Exception:
            pass
    return RuntimeError(f"{type(error).__name__}: {text}")
