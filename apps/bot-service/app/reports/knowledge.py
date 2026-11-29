"""The knowledge stamp (L-library D.3, step 2B): which versions of the
knowledge produced a result -- so results can always be told apart by
what produced them, and "before" and "after" a change sit side by side.

    {"library": None, "links": "L1:06bbebfa", "car_map": None, "prompt": "v1",
     "models": ["gemini-3.5-flash-lite"]}

  library  the parts library's version: None until step 3C keeps one.
  links    the link table's version and the first 8 hex of its sha256 as
           git keeps the file (line endings LF, so a Windows checkout and
           the server agree); None while the linked parts are off
           (settings.intake_links "off") or the table didn't load.
  car_map  the car map's version ("K1.0") while settings.intake_car_map is
           "shadow" or "on" and the map loaded; None while it is off.
  prompt   the reading prompt (settings.intake_read_prompt, "v1" / "v2";
           "v1+user-fields" while settings.intake_user_fields is on), on a
           reading run only (READ_KINDS); None on any other run.
  models   the models that answered.

C1 (plans/2026-11-26-system-check A1, owner 29 Nov 2026) adds two keys:

  profile  the detection profile's id (app/ai/profile.py): every setting
           that can change what the AI finds or suggests, as 12 hex. A
           run's is the settings' when it started.
  prompts  per step (the run's kind: "sort", "read", "read_zones",
           "second_look", "check", "link_check", ...), the hashes its calls
           sent, sorted, each "<prompt_sha>/<schema_sha>" (ai/runs.py
           text_sha / json_sha: the first 8 hex of the exact system
           instruction and response schema; "-" for no schema, the
           Decisions API) -- from the tries that answered, else from those
           sent. Present only once a call has been sent.

    {..., "profile": "09c1a39152b6",
     "prompts": {"sort": ["1f2e3d4c/5a6b7c8d"], "read": ["9e8d7c6b/0a1b2c3d"]}}

Rows and cases from before C1 have neither key, and read back without
them (clean), so they stay as they were; a case filed or signed off since
gains exactly these two keys in data.knowledge, nothing else changes.

Two kinds of stamp:

  stamp()       the versions loaded NOW: what an AI run is working with.
                ai/runs.py writes it on each AiRun row (AiRun.knowledge)
                when the run starts, and its answering models when it ends.
  case_stamp()  what made a CASE's AI draft: taken from the case's own
                runs' stamps -- never from what is live when it is asked
                (a case read under one link table and signed off after a
                release would otherwise carry the new one). The newest
                successful reading run's stamp (READ_KINDS), else the
                newest successful run of the draft's other steps
                (DRAFT_KINDS); with no stamped run (a case read before the
                stamp existed) library, links, car_map and prompt are None.
                models: the reading models (accuracy.reading_models).
                profile: that run's. prompts: each step's own, from its
                newest successful run (DRAFT_KINDS). It is written into the
                case data at filing (filing.file_case_data) and at sign-off
                (data.knowledge), onto the AI-accuracy row (accuracy.record)
                and onto each part_observations row (also by the backfills).

No AI call, no write. stamp() and case_stamp() never raise: a stamp that
can't be made is None, and nothing it is written beside may fail for it.
"""
import hashlib
import logging
from functools import lru_cache
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

# The first hex characters of a file's sha256 kept in the stamp: enough to
# tell two versions of a table apart, short enough to read.
FINGERPRINT = 8
KEYS = ("library", "links", "car_map", "prompt", "models")
MAX_MODELS = 6
# C1's keys, kept only when there (clean): a stamp from before reads back
# as it was.
PROFILE_KEY = "profile"
PROMPTS_KEY = "prompts"
# The hashes kept per step (a zone stage's five zones, a tools try's note,
# the sort's rescue call), and the steps kept.
MAX_PROMPTS = 8
MAX_STEPS = 12
# The runs that read the photos and drafted the case (accuracy.READ_KINDS):
# the only ones whose stamp names the reading prompt.
READ_KINDS = ("read", "redraft", "redetect")
# The other steps that made the AI's draft and its suggestions: the sort,
# the zone reads, the second look, the re-check and the linked check
# (ai/runs.py KINDS).
DRAFT_KINDS = READ_KINDS + ("read_zones", "second_look", "check", "link_check", "sort")


@lru_cache(maxsize=8)
def _lf_sha256(path: str) -> str | None:
    """sha256 of a text file as git keeps it (LF), as car_map.sha256_lf;
    cached: the files ship with the code and never change while it runs."""
    try:
        return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        return None


def links_version() -> str | None:
    """"L1:06bbebfa", or None (see the module's docstring)."""
    from app.intake import links

    if getattr(settings, "intake_links", "off") == "off" or links.TABLE is None or not links.TABLE_VERSION:
        return None
    sha = _lf_sha256(str(links.TABLE_PATH))
    return f"{links.TABLE_VERSION}:{sha[:FINGERPRINT]}" if sha else str(links.TABLE_VERSION)


def car_map_version() -> str | None:
    if getattr(settings, "intake_car_map", "off") not in ("shadow", "on"):
        return None
    from app.intake import car_map

    version = car_map.MAP.get("version") if isinstance(car_map.MAP, dict) else None
    return str(version)[:20] if version else None


def _models(models) -> list[str]:
    out: list[str] = []
    for model in models or []:
        if isinstance(model, str) and model.strip() and model.strip() not in out:
            out.append(model.strip()[:60])
    return out[:MAX_MODELS]


def empty(models=()) -> dict:
    """A stamp with nothing known but the models."""
    return {"library": None, "links": None, "car_map": None, "prompt": None, "models": _models(models)}


def stamp(models=(), kind: str | None = "read") -> dict | None:
    """The versions loaded now, with these models; the reading prompt only
    for a reading run (kind in READ_KINDS); the detection profile's id
    (None when it can't be made). None (logged) if the stamp can't be
    made."""
    try:
        return {
            "library": None,
            "links": links_version(),
            "car_map": car_map_version(),
            "prompt": read_prompt() if kind in READ_KINDS else None,
            "models": _models(models),
            PROFILE_KEY: profile_now(),
        }
    except Exception as exc:
        logger.warning("Knowledge stamp: none this time (%s)", type(exc).__name__)
        return None


def profile_now() -> str | None:
    """The detection profile's id now (app/ai/profile.py); None, logged,
    when it can't be made -- a stamp never fails for it."""
    try:
        from app.ai.profile import profile_id

        return profile_id()
    except Exception as exc:
        logger.warning("Knowledge stamp: no detection profile (%s)", type(exc).__name__)
        return None


def _hash_entry(attempt: dict) -> str | None:
    prompt = attempt.get("prompt_sha")
    if not isinstance(prompt, str) or not prompt:
        return None
    schema = attempt.get("schema_sha")
    return f"{prompt[:16]}/{schema[:16] if isinstance(schema, str) and schema else '-'}"


def sent_prompts(attempts) -> list[str]:
    """C1: the "<prompt_sha>/<schema_sha>" of an AI run's calls, once each,
    sorted (a zone stage's reads run at once): of the tries that answered,
    else of the tries sent (a failed run's). [] when no try was sent."""
    tries = [a for a in attempts or [] if isinstance(a, dict)]
    answered = [e for e in (_hash_entry(a) for a in tries if a.get("outcome") == "ok") if e]
    entries = answered or [e for e in (_hash_entry(a) for a in tries) if e]
    return sorted(set(entries))[:MAX_PROMPTS]


def _prompts(value) -> dict[str, list[str]]:
    """A stored "prompts" read back: {step: [short strings]}, {} when it
    isn't one."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, list[str]] = {}
    for step, entries in list(value.items())[:MAX_STEPS]:
        if not isinstance(step, str) or not step.strip() or not isinstance(entries, list):
            continue
        kept = [e[:40] for e in entries if isinstance(e, str) and e.strip()][:MAX_PROMPTS]
        if kept:
            out[step.strip()[:40]] = kept
    return out


def read_prompt() -> str:
    """The reading prompt now: "v1" / "v2", and "+user-fields" while
    settings.intake_user_fields is on (app/reports/user_fields.py: the read
    is sent without the workshop and the odometer)."""
    from app.reports import user_fields

    version = str(getattr(settings, "intake_read_prompt", "v1") or "v1")
    return f"{version}+{user_fields.TAG}" if user_fields.on() else version


def answered_models(attempts) -> list[str]:
    """The models that answered an AI run's calls (its attempts with
    outcome ok), first answer first."""
    return _models(a.get("model") for a in attempts or [] if isinstance(a, dict) and a.get("outcome") == "ok")


def case_stamp(db, report_id: str | None) -> dict | None:
    """What made the case's AI draft, from its own runs (see the module's
    docstring); None only when it can't be worked out at all (logged)."""
    if not report_id:
        return None
    try:
        from app.reports.accuracy import reading_models
        from app.reports.models import AiRun

        rows = (
            db.query(AiRun.kind, AiRun.knowledge)
            .filter(AiRun.report_id == report_id, AiRun.status == "ok", AiRun.kind.in_(DRAFT_KINDS))
            .order_by(AiRun.started_at.desc(), AiRun.id.desc())
            .all()
        )
        stamped = [(kind, k) for kind, k in rows if isinstance(k, dict)]
        found = next((k for kind, k in stamped if kind in READ_KINDS), None) or next((k for _, k in stamped), None)
        models = reading_models(db, report_id)
        base = clean(found)
        out = {**base, "models": _models(models)} if base else empty(models)
        # C1: each step's hashes from its newest successful run that has
        # them, in DRAFT_KINDS order; none at all (a case from before): no key.
        out.pop(PROMPTS_KEY, None)
        steps: dict[str, list[str]] = {}
        for kind, k in stamped:
            if kind not in steps:
                got = _prompts(k.get(PROMPTS_KEY)).get(kind)
                if got:
                    steps[kind] = got
        if steps:
            out[PROMPTS_KEY] = {kind: steps[kind] for kind in DRAFT_KINDS if kind in steps}
        return out
    except Exception as exc:
        logger.warning("Knowledge stamp of a case: none this time (%s)", type(exc).__name__)
        return None


def clean(value) -> dict | None:
    """A stored stamp read back: the known keys only, short strings; None
    when it isn't one. C1's profile and prompts only when the stamp has
    them, so one from before reads back as it was."""
    if not isinstance(value, dict):
        return None
    out: dict = {}
    for key in KEYS:
        item = value.get(key)
        if key == "models":
            out[key] = _models(item if isinstance(item, list) else [])
        elif isinstance(item, (str, int)) and not isinstance(item, bool):
            out[key] = item if isinstance(item, int) else item[:40]
        else:
            out[key] = None
    profile = value.get(PROFILE_KEY)
    if isinstance(profile, str) and profile.strip():
        out[PROFILE_KEY] = profile.strip()[:40]
    prompts = _prompts(value.get(PROMPTS_KEY))
    if prompts:
        out[PROMPTS_KEY] = prompts
    return out
