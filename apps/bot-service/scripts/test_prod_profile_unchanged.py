"""Production's switches, end to end, pinned (plans/2026-11-26-system-check
A7: "no test runs production's set together"; chore/retire-dead-switches,
Dec 2026) -- offline: Gemini is the fake of scripts/test_c10_integration.py,
a scratch database and storage folder, made-up cases only, no AI call.

  1. the profile: PRODUCTION below -- production's switches as the deploy
     notes give them (the server's infra/.env is git-ignored and was not
     read) -- parses as the server's .env lines do and makes the detection
     profile id production logged after its last switch change on 6 Dec
     2026 (PRODUCTION_ID), so the list is production's detection set;
  2. the routes end to end under PRODUCTION, under the code defaults
     (DEFAULTS), with every switch production's compose can pass turned
     away from its default (ALL_ON), and ALL_ON with the main read busy on
     every model so the zone reads stand in for it ("fallback", C3): a case
     read (the sort, the main read, the zone reads, the linked parts, the
     linked check), read again (the re-read: a "redraft" run and
     pipeline.merge_redraft), a suggestion added and one dismissed, the
     case filed and signed off. Every Gemini request,
     GET /intake/{id}, the stored draft and AI draft, the run log with its
     knowledge stamps, the AI-accuracy row and the detection profile --
     normalised (ids, times, durations, image bytes as their sha256) -- is
     hashed and compared with the hashes taken on master 40b57df (GOLDEN,
     scripts/goldens.py), the tree before the dead switch families (grid
     marks, side from sorter, the re-check, the second look's AI call, the
     redetect run kind) were retired. On a mismatch the scenarios run on a
     git archive of 40b57df too, and the first difference is named.

Not covered here (each has its own tests): the Telegram lane -- the bot's
draft and redraft (production's TELEGRAM_FULL_DETECTION=false; test_
detection_profile's read_bot request goldens, test_c10_integration's bot
bridge); the catalogue look-up after a reading (production's CATALOGUE_
ENABLED=true is not a profile switch and is left off: slow and
test-hostile; test_catalogue); and 3 of the 5 zones -- the made-up case's
photos make zone calls for the rear and the left side only, so the front,
right and close-up prompts and schemas are pinned by test_detection_
profile's per-zone goldens instead. The sort runs once (no re-sort).

    python scripts/test_prod_profile_unchanged.py
    python scripts/test_prod_profile_unchanged.py --probe OUT.json   (the
        scenarios alone; C10_TEST_ROOT=<a bot-service checkout> runs them
        on that tree)
    python scripts/test_prod_profile_unchanged.py --golden   (their hashes,
        printed only when this tree and 40b57df agree)

Makes, plates and parts are made up; the photos are coloured rectangles.
"""
import hashlib
import json
import os
import re
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(1, str(HERE))
# No switch from the calling shell: each scenario sets its own.
for _name in list(os.environ):
    if _name.startswith(("INTAKE_", "GEMINI_")) or _name in (
            "SECOND_LOOK_ENABLED", "TELEGRAM_FULL_DETECTION", "PHOTO_STORE_COMPRESS", "L1_RULE_SWITCHES",
            "CARLINK_RELEASE", "CATALOGUE_ENABLED", "LEARN_FROM_SIGNED_OFF"):
        os.environ.pop(_name, None)

# The fake Gemini, the scratch database and the routes' helpers (C10_TEST_ROOT
# picks the tree the app is imported from).
import test_c10_integration as t  # noqa: E402

ROOT = t.ROOT
SCRIPT = HERE / "test_prod_profile_unchanged.py"
PINNED = "40b57df"

# Production's switches, written as its infra/.env writes them: from the
# deploy notes (contract 9 and 10 on 16-18 Nov, R1 and the user fields on
# 26 Nov, the photo store on 24 Nov, firm words and the L1 rule switches on
# 6 Dec 2026), never read from the server. Only switches that change what
# the AI is asked or what becomes of its answer, and no key, token or
# address. INTAKE_CHECK_MODE=off is still in production's .env; a setting
# the app no longer has is ignored (apply()).
PRODUCTION = {
    "GEMINI_MODEL_CHAIN": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "INTAKE_READ_MODE": "zones",
    "INTAKE_ZONE_ONLY": "suggest",
    "INTAKE_ZONE_EVIDENCE": "reason_box",
    "INTAKE_CHECK_MODE": "off",
    "INTAKE_LINKS": "on",
    "INTAKE_LINK_CHECK": "lite",
    "INTAKE_LINKS_MAX": "12",
    "INTAKE_LINKS_CATALOGUE": "false",
    "INTAKE_LINKS_STRIPDOWN_CAP": "out",
    "INTAKE_SORTER_HINTS": "on",
    "INTAKE_INTACT_RULE": "strict",
    "INTAKE_USER_FIELDS": "on",
    "INTAKE_FIRM_WORDS": "on",
    "PHOTO_STORE_COMPRESS": "on",
    "L1_RULE_SWITCHES": "on",
    "TELEGRAM_FULL_DETECTION": "false",
}
# The id `python -m app.ai.profile` printed on production after its last
# switch change (6 Dec 2026, firm words and the L1 rule switches on).
PRODUCTION_ID = "e1a0385a9c65"

# Every switch infra/docker-compose.prod.yml passes that changes what the
# AI is asked or what becomes of its answer (profile.INCLUDED), away from
# its default: the code paths beside the ones retired run too. Left as they
# are: the catalogue's look-up (CATALOGUE_ENABLED: not a profile switch;
# slow and test-hostile), the sort's pacing (INTAKE_SORT_WORKERS: the same
# requests), the learned-links table steps (LEARNED_LINKS_*: shadow, no
# request reads them), the retention clean-up, key sealing, the Telegram
# PDF in chat, and every key, token, address and release name.
ALL_ON = {
    **PRODUCTION,
    "INTAKE_READ_PACKS": "orient,cues,small",
    "INTAKE_READ_PROMPT": "v2",
    "INTAKE_READ_ANCHOR": "true",
    "INTAKE_ZONE_PACKS": "orient,cues,small,intact",
    "INTAKE_ZONE_PHOTO_HALF": "true",
    "GEMINI_THINKING_LEVEL_SORT": "low",
    "GEMINI_THINKING_LEVEL_LINK": "low",
    "INTAKE_LINK_SKILL": "L2",
    "INTAKE_LINK_PROMPT": "v2",
    "INTAKE_LINK_SIGNS": "true",
    "INTAKE_LINK_ORDER": "photos_first",
    "INTAKE_CAR_MAP": "on",
    "INTAKE_CAR_MAP_NAMES": "on",
    "INTAKE_ASSEMBLY_WALK": "on",
    "INTAKE_WALK_RAISE": "full",
    "INTAKE_LINK_HOPS": "2",
    "INTAKE_LINKS_ORDER": "prior",
    "INTAKE_LINKS_ASSEMBLY_MAX": "3",
    "INTAKE_LINKS_STRIPDOWN_MAX": "6",
    "INTAKE_KEEP_CUT": "on",
    "INTAKE_KEEP_OTHER_SIDE": "on",
    "INTAKE_LINK_HIDDEN_NO": "cannot_tell",
    "INTAKE_SORT_RETRY_SKIPPED": "on",
    "INTAKE_LINK_CHECK_PARALLEL": "on",
    "INTAKE_KEEP_SORT_LABEL": "on",
    "INTAKE_SORT_RESCUE": "on",
    "INTAKE_MAX_READ_PHOTOS": "40",
    "GEMINI_IMAGE_RESOLUTION_MAIN_READ": "*=medium",
    "INTAKE_SIDE_GEOMETRY": "vote",
    "INTAKE_ZONE_WRONG_END": "keep",
    "INTAKE_LINK_CHECK_MAX_CALLS": "3",
    "INTAKE_SORT_PROMPT": "v3",
    # C3, on trial in staging: the zone reads alongside the main read,
    # standing in for it when it fails.
    "INTAKE_MAIN_READ_FALLBACK": "zones",
    "INTAKE_PARALLEL_READS": "on",
}
PROFILES = {"production": PRODUCTION, "defaults": {}, "all_on": ALL_ON, "fallback": ALL_ON}
# The scenarios whose main read is busy (503) on every model, every try:
# with ALL_ON's C3 pair the zone reads stand in for it (pipeline.
# fallback_worthy, ai_draft["main_read"]).
MAIN_READ_BUSY = {"fallback"}


class _Busy(Exception):
    """Google's 503 "busy" (structured.is_overloaded)."""
    status_code = 503

    def __init__(self):
        super().__init__("503 UNAVAILABLE: the model is overloaded, high demand")


def _busy(kwargs, labels):
    raise _Busy()


def fields_of(env: dict) -> dict:
    """The profile's .env lines as the app reads them: validated by app.
    config.Settings (a typo raises), as {field: value}, for the fields this
    tree has -- a line for a setting it doesn't have is ignored, as the
    server's container ignores it."""
    from app import config

    parsed = config.Settings(_env_file=None, **{k.lower(): v for k, v in env.items()})
    return {name: getattr(parsed, name) for name in (k.lower() for k in env) if name in config.Settings.model_fields}


def _steady(o):
    """o without its durations: a sort key that is the same on every run
    (the zone reads and the linked check's calls end in any order)."""
    if isinstance(o, dict):
        return {k: _steady(v) for k, v in o.items() if k not in t._DURATIONS}
    if isinstance(o, (list, tuple)):
        return [_steady(v) for v in o]
    return o


def _key(o) -> str:
    return json.dumps(_steady(o), sort_keys=True, default=str)


def _run_rows(rid: str) -> list[dict]:
    """The run log's rows of the case, as t._run_rows, with their knowledge
    stamps."""
    rows = []
    for r in t.runs_of(rid):
        row = {c: getattr(r, c) for c in ("kind", "channel", "status", "error_code", "error_text", "attempts",
                                         "model_used", "photos_sent", "input_bytes", "prompt_tokens",
                                         "output_tokens", "knowledge")}
        row["attempts"] = sorted(row["attempts"] or [], key=_key)
        rows.append(row)
    return sorted(rows, key=lambda r: (r["kind"], _key(r)))


_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\b[0-9a-f]{32}\b")


def normalised(obj, ids: dict[str, str]):
    """obj as JSON with the case's ids as placeholders, any other id the
    server made numbered in order, times as "<t>", durations as null and
    image bytes as their sha256 -- what is the same on every run of the
    same case. Unlike t.normalised nothing is left out: the knowledge
    stamps and Phase 1's additions are compared too."""
    def walk(o):
        if isinstance(o, dict):
            return {k: (None if k in t._DURATIONS else hashlib.sha256(v.encode()).hexdigest()
                        if k == "data" and isinstance(v, str) and len(v) > 200 else walk(v))
                    for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [walk(v) for v in o]
        return o
    text = json.dumps(walk(obj), sort_keys=True, default=str)
    for real, alias in sorted(ids.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(real, alias)
    text = text.replace(Path(t._tmp).as_posix(), "<tmp>").replace(str(Path(t._tmp)).replace("\\", "\\\\"), "<tmp>")
    seen: dict[str, str] = {}
    text = _UUID.sub(lambda m: seen.setdefault(m.group(0), f"<id{len(seen) + 1}>"), text)
    return json.loads(t._TIME.sub("<t>", text))


def scenario(name: str) -> dict:
    """One case through the routes under PROFILES[name]: (what was asked and
    kept, normalised). In MAIN_READ_BUSY's, every main read is busy."""
    real_draft = t.ANSWERS["draft"]
    if name in MAIN_READ_BUSY:
        t.ANSWERS["draft"] = _busy
    try:
        return _scenario(name)
    finally:
        t.ANSWERS["draft"] = real_draft


def _scenario(name: str) -> dict:
    from fastapi.testclient import TestClient

    from app.ai import profile
    from app.reports.models import AiAccuracy, IntakeSession, Report, User
    from auth_helpers import sign_in

    t.REQUESTS.clear()
    out: dict = {}
    with t.Settings(**fields_of(PROFILES[name])), TestClient(t._app()) as client:
        uid = sign_in(client, role="admin", may_sign_off=True)
        rid, pids = t.new_draft(client)
        ids = {rid: "<rid>", uid: "<uid>", t.db_row(User, uid).email: "<email>",
               **{pid: f"<p{i + 1:02d}>" for i, pid in enumerate(pids)}}
        out["profile"] = profile.profile()
        state = t.read(client, rid)
        session = t.db_row(IntakeSession, rid)
        out["read"] = {"state": state, "data": t.db_row(Report, rid).data, "ai_draft": session.ai_draft,
                       "read_photo_ids": session.read_photo_ids, "runs": _run_rows(rid)}
        out["requests"] = sorted((normalised(t._request(r), ids) for r in t.REQUESTS),
                                 key=lambda r: json.dumps(r, sort_keys=True))
        out["calls"] = sorted(t.kind_of(r) for r in t.REQUESTS)
        # The re-read: the same case read again, as the wizard's Re-read.
        before = len(t.REQUESTS)
        status = client.post(f"/intake/{rid}/process", json={"mode": "read"}).status_code
        state = t.wait_done(client, rid)
        session = t.db_row(IntakeSession, rid)
        again = t.REQUESTS[before:]
        out["reread"] = {"status": status, "state": state, "data": t.db_row(Report, rid).data,
                         "ai_draft": session.ai_draft, "read_photo_ids": session.read_photo_ids,
                         "runs": _run_rows(rid),
                         "requests": sorted((normalised(t._request(r), ids) for r in again),
                                            key=lambda r: json.dumps(r, sort_keys=True)),
                         "calls": sorted(t.kind_of(r) for r in again)}
        data = state["data"]
        open_items = [it for it in (data.get("second_look") or {}).get("items") or []
                      if not it.get("hidden")]
        if open_items:
            r = client.post(f"/intake/{rid}/suggestions", json={"key": open_items[0]["key"], "action": "add"})
            out["add"] = r.json()
        if len(open_items) > 1:
            out["dismiss"] = client.post(f"/intake/{rid}/suggestions",
                                         json={"key": open_items[1]["key"], "action": "dismiss"}).json()
        state = client.get(f"/intake/{rid}").json()
        out["before_filing"] = state
        out["finalize"] = client.post(f"/intake/{rid}/finalize", json={"data": state["data"]}).json()
        filed = t.db_row(Report, rid)
        out["filed"] = {"data": filed.data, "ai_draft": filed.ai_draft, "status": filed.status, "runs": _run_rows(rid)}
        out["sign_off"] = t.sign_off(client, rid).status_code
        row = t.db_row(AiAccuracy, rid)
        out["accuracy"] = ({"version": row.version, "metrics": row.metrics, "models": row.models,
                            "knowledge": row.knowledge} if row else None)
        out["case"] = t.db_row(Report, rid).data
        return normalised(out, ids)


def probe(path: Path) -> int:
    """The scenarios on whichever tree the app came from."""
    t.init_db()
    import app

    result = {"_tree": {"app": str(Path(app.__file__).resolve().parent)}}
    for name in PROFILES:
        result[name] = scenario(name)
    path.write_text(json.dumps(result, sort_keys=True, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__" and "--probe" in sys.argv:
    sys.exit(probe(Path(sys.argv[sys.argv.index("--probe") + 1])))

# ------------------------------------------------------------- this tree only

import goldens  # noqa: E402

PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith(("INTAKE_", "GEMINI_")) or k in ("C10_TEST_ROOT", "DATABASE_URL", "STORAGE_DIR",
                                                                 "SECRETS_DIR", "BENCHMARK_SCRATCH"))}
    env.update(PYTHONIOENCODING="utf-8", **extra)
    return env


def golden_env(root: Path) -> dict:
    """The probe's environment on a bot-service tree (this one, or the pinned
    commit's git archive for --golden and a mismatch's first difference)."""
    return clean_env(C10_TEST_ROOT=str(root))


# The scenarios on master 40b57df's tree, hashed (goldens.digest): taken
# with --golden, which prints them only when this tree and 40b57df agree
# (re-taken with the re-read, ALL_ON's C3 pair and sort prompt, and the
# fallback scenario: both trees probed afresh).
GOLDEN = {
    "production": "3dd3c651937e9bb3162185ac2da32857d0b49e8614abf86b9026acca0775b86c",
    "defaults": "8ddfd19ddf4d460712b8963975bc45982e46c5d0a4e1b62e7a1b23b8b0c5121f",
    "all_on": "62c74b83c3c168e2464f60962caa61c43da335df6709a5d17e3b4fc95cbcd7a9",
    "fallback": "1186bf9b720161608ee946c7d84e1bff065a117899190b8e45e92e86720eb9a9",
}


def profile_section() -> None:
    from app.ai import profile
    from app.config import Settings

    values = fields_of(PRODUCTION)
    check(set(values) <= set(Settings.model_fields) and len(values) >= len(PRODUCTION) - 1,
          "PRODUCTION's lines parse as the app's settings (a setting it no longer has ignored)", sorted(values))
    got = profile.profile_id(Settings(_env_file=None, **{k.lower(): v for k, v in PRODUCTION.items()}))
    check(got == PRODUCTION_ID, f"PRODUCTION makes production's detection profile id ({PRODUCTION_ID}): the list is "
          "production's detection set", got)
    # Each retired switch (profile.RETIRED) still set in the environment, at
    # a value it never had: ignored -- no error, no attribute, the frozen
    # value in the profile, production's id unchanged.
    retired = dict(getattr(profile, "RETIRED", {}))
    saved = {name.upper(): os.environ.get(name.upper()) for name in retired}
    os.environ.update({name: "leftover" for name in saved})
    try:
        left = Settings(_env_file=None, **{k.lower(): v for k, v in PRODUCTION.items()})
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    shown = profile.values(left)
    check(retired and not set(retired) & set(Settings.model_fields) and not any(hasattr(left, n) for n in retired)
          and all(shown[n] == v for n, v in retired.items()) and profile.profile_id(left) == PRODUCTION_ID,
          f"a leftover line for each of the {len(retired)} retired switches is ignored: production's id unchanged",
          sorted(retired))


def pinned_section() -> None:
    here, where = goldens.probe(SCRIPT, ROOT, golden_env(ROOT))
    if not check(here is not None, "the scenarios ran on this tree", where):
        return
    check(Path(here["_tree"]["app"]).parent == ROOT.resolve(), "... with this tree's own app", here["_tree"])
    for name in PROFILES:
        got = here[name]
        check(got["read"]["state"]["stage"] == "ready" and got["sign_off"] == 200 and got["accuracy"],
              f"{name}: read, filed and signed off", (got["read"]["state"].get("stage"), got["sign_off"]))
        check(goldens.digest(got) == GOLDEN[name],
              f"{name}: every request, the stored draft, the run log, the stamps and the AI-accuracy row as "
              f"{PINNED}'s (its stored hash)",
              goldens.mismatch(name, here, GOLDEN, where, SCRIPT, PINNED, golden_env))
    prod = here["production"]
    check(prod["profile"]["id"] == PRODUCTION_ID, f"production: the run's own profile is {PRODUCTION_ID}",
          prod["profile"]["id"])
    calls = prod["calls"]
    check(set(calls) == {"sort", "draft", "zone", "link"} and calls.count("draft") == 1,
          "production: the sort, one main read, the zone reads and the linked check, nothing else", calls)
    again = prod["reread"]
    check(again["status"] == 200 and again["state"]["stage"] == "ready" and set(again["calls"]) == {"draft", "zone", "link"}
          and again["calls"].count("draft") == 1 and "redraft" in [r["kind"] for r in again["runs"]],
          "production's re-read: one main read, the zone reads and the linked check (no sort), a redraft run",
          (again["status"], again["calls"]))
    fell = here["fallback"]
    first = (fell["read"]["ai_draft"] or {}).get("main_read") or {}
    check(first.get("fallback") == "zones" and set(fell["calls"]) == {"sort", "draft", "zone", "link"}
          and fell["read"]["data"].get("damage_summary"),
          "fallback: the main read busy on every model, the zone reads stand in for it (a list all the same)",
          (first, fell["calls"]))


def main() -> int:
    if "--golden" in sys.argv:
        return goldens.print_golden(SCRIPT, PINNED, golden_env, list(PROFILES))
    for name, fn in (("1. the production profile", profile_section),
                     (f"2. end to end under each profile: as {PINNED}", pinned_section)):
        _section["name"] = name
        print(f"\n{name}")
        try:
            fn()
        except Exception as exc:
            FAILURES.append((name, f"crashed: {type(exc).__name__}"))
            print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
