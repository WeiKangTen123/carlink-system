"""A5 and A6 of plans/2026-11-26-system-check (ai-and-code.md) -- offline:
Gemini is the fake of scripts/test_c10_integration.py, no server, made-up
cases only, no AI call.

  1. A6, Settings > AI usage (GET /ai-usage): the requests sent (a try
     skipped for a used-up day is none), Google's "busy" (503) share, per
     case (average, most, the cases that sent the most -- by id, capped,
     never a plate) and per stage (runs, requests, busy, average and
     longest seconds; a run with no end has none); admins only; still one
     query of the run log;
  2. A5, the words: read_notice's "Areas not checked" line for each reason
     a zone read gives no answer, the areas in the car's order; none when
     every area answered or the draft is older; with an F1 list, the F1
     note first, a line each;
  3. A5, the zone stage (zones.zone_reads' missed): busy, a 429, today's
     allowance used up (and the zones after it skipped), a key refused,
     a timeout, an answer that didn't parse, a missing photo, out of the
     time box, cancelled, a broken stage -- each zone's reason; nothing
     when every zone answered;
  4. A5, end to end: a zone read busy -> ai_draft["zones_unread"] and GET
     /intake/{id}'s read_notice say so; with an F1 list, both lines; a
     re-read that reads every area clears it; the Telegram answer says it;
  5. nothing sent changes: single mode, zone mode, B2 + F1 and a busy zone
     read -- every request byte for byte as master 75b9bb6's, and the run
     log, the photos and the stored case too; the AI draft too but for
     the new zones_unread, which a clean read never has.

    python scripts/test_zone_notice.py
    python scripts/test_zone_notice.py --probe OUT.json   (section 5's
        scenarios alone; C10_TEST_ROOT=<a bot-service checkout> runs them
        on that tree, as section 5 does with master's)
"""
import contextlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(1, str(HERE))
for _name in ("INTAKE_MAIN_READ_FALLBACK", "INTAKE_PARALLEL_READS", "INTAKE_CAR_MAP", "INTAKE_ASSEMBLY_WALK",
              "INTAKE_READ_PACKS", "INTAKE_ZONE_PACKS", "INTAKE_SORT_PROMPT", "INTAKE_LINK_SKILL"):
    os.environ.pop(_name, None)

# The fake Gemini, the scratch database and the routes' helpers (C10_TEST_ROOT
# picks the tree the app is imported from).
import test_c10_integration as t  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import IntakeSession, Report, User  # noqa: E402
from auth_helpers import sign_in  # noqa: E402
from waiting import ai_idle, wait_until  # noqa: E402

ZONES = dict(intake_read_mode="zones", intake_zone_only="suggest", intake_zone_evidence="reason")


class Busy(Exception):
    """Google's 503 "busy" (structured.is_overloaded)."""
    status_code = 503

    def __init__(self):
        super().__init__("503 UNAVAILABLE: the model is overloaded, high demand")


def busy_left(kwargs, labels):
    """The zone answer, but a side's zone read is always busy -- the case's
    only side zone is the left (its photos are all "left"; a side zone's
    request doesn't name its side)."""
    if "sorted as one side of the car" in kwargs["system_instruction"]:
        raise Busy()
    return t._zone_answer(kwargs, labels)


def busy_main(kwargs, labels):
    raise Busy()


# Section 5's reads: (settings, the fake's answers).
SCENARIOS = {
    "single": ({}, {}),
    "zones": (dict(ZONES, intake_check_mode="lite"), {}),
    "b2_f1": (dict(ZONES, intake_parallel_reads="on", intake_main_read_fallback="zones"), {}),
    "zone_busy": (dict(ZONES), {"zone": busy_left}),
}


@contextlib.contextmanager
def fakes(answers: dict | None = None):
    old = dict(t.ANSWERS)
    t.ANSWERS.update(answers or {})
    try:
        yield
    finally:
        t.ANSWERS.clear()
        t.ANSWERS.update(old)


@contextlib.contextmanager
def a_case(values: dict, answers: dict | None = None):
    """A new draft read once: yields (client, rid, pids, uid, state).

    The state is GET /intake/{id} once the run has ended in this process
    (no AI thread left, not pipeline.is_running), never the first look that
    t.read stopped at. Section 5 reads on master 75b9bb6's tree too, which
    still has the finished-run race 84d3684 fixed in the product
    (pipeline.ended_lately): a GET that loaded the row while the run said
    "reading" and asked after the run had left _running read "failed: ...
    the server restarted", and t.read stops at "failed". Under load that
    flaked section 5 now and then ("$.error: NoneType vs str", mostly the
    parallel-read b2_f1 read). The run had finished; only that look was
    wrong. This tree's own reads are unchanged: they never show it."""
    t.REQUESTS.clear()
    with t.Settings(**values), fakes(answers), TestClient(t._app()) as client:
        uid = sign_in(client, role="admin", may_sign_off=True)
        rid, pids = t.new_draft(client, len(t.CASE))
        t.read(client, rid)
        if not (ai_idle(120) and wait_until(lambda: not t.pipeline.is_running(rid), 120)):
            raise AssertionError("the reading's threads did not end")
        state = client.get(f"/intake/{rid}").json()
        yield client, rid, pids, uid, state


def scenario(name: str) -> dict:
    """One read, normalised: what was asked and what was kept."""
    values, answers = SCENARIOS[name]
    with a_case(values, answers) as (client, rid, pids, uid, state):
        ids = {rid: "<rid>", uid: "<uid>", t.db_row(User, uid).email: "<email>",
               **{pid: f"<p{i + 1:02d}>" for i, pid in enumerate(pids)}}
        session = t.db_row(IntakeSession, rid)
        out = {
            "stage": state["stage"], "error": state["error"], "error_code": state["error_code"],
            "data": t.db_row(Report, rid).data, "ai_draft": session.ai_draft,
            "read_photo_ids": session.read_photo_ids, "runs": t._run_rows(rid),
            "requests": sorted((t.normalised(t._request(r), ids) for r in t.REQUESTS),
                               key=lambda r: json.dumps(r, sort_keys=True)),
        }
        return t.normalised(out, ids)


def probe(out: Path) -> int:
    """Section 5's scenarios on whichever tree the app came from."""
    t.init_db()
    import app

    result = {"_tree": {"app": str(Path(app.__file__).resolve().parent)}}
    for name in SCENARIOS:
        result[name] = scenario(name)
    out.write_text(json.dumps(result, sort_keys=True, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__" and "--probe" in sys.argv:
    sys.exit(probe(Path(sys.argv[sys.argv.index("--probe") + 1])))

# ------------------------------------------------------------- this tree only

from sqlalchemy import event  # noqa: E402

from app.ai import allowance, runs  # noqa: E402
from app.ai.keys import AiActor, AiUnavailable  # noqa: E402
from app.api import ai_runs  # noqa: E402
from app.channels import telegram  # noqa: E402
from app.intake import pipeline, zones  # noqa: E402
from app.reports.db import engine  # noqa: E402
from app.reports.models import AiRun  # noqa: E402

ROOT = HERE.parent
REPO = ROOT.parent.parent
MASTER = "75b9bb6"
PY = sys.executable
HINT = pipeline.UNREAD_HINT

PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {str(why)[:1500]}" if why != "" else ""))
    return bool(cond)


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


# ------------------------------------------------------------- 1. A6: AI usage

# Naive UTC, as the run log keeps it.
T0 = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0) - timedelta(hours=2)


def _run(report_id, kind, attempts, seconds=None, status="ok", at=0):
    start = T0 + timedelta(minutes=at)
    return AiRun(report_id=report_id, kind=kind, channel="dashboard", key_source="company", key_last4="1234",
                 started_at=start, finished_at=start + timedelta(seconds=seconds) if seconds is not None else None,
                 status=status, attempts=attempts)


def _try(outcome="ok", busy=False):
    out = {"model": "fake-light", "key_source": "company", "key_last4": "1234", "outcome": outcome, "waited_s": 0.0,
           "ms": 10}
    if busy:
        out["busy"] = True
    return out


def usage_section() -> None:
    db = SessionLocal()
    try:
        report = Report(id="case-a6-one", status="intake", channel="dashboard", reporter_chat_id="dashboard",
                        data={"vehicle_info": {"plate_number": "SZZ9876Q"}, "report_id": "OUR-REF-1"})
        db.add(report)
        db.add_all([
            # Case one: the sort (2 sent), the main read (two busy, then
            # ok), the zone reads (2 sent, one skipped for a used-up day).
            _run("case-a6-one", "sort", [_try(), _try()], seconds=8, at=0),
            _run("case-a6-one", "read", [_try("error", busy=True), _try("error", busy=True), _try()], seconds=40, at=1),
            _run("case-a6-one", runs.ZONES_KIND, [_try(), _try(), _try("day_spent")], seconds=30, at=2),
            # Case two: one sort, and a reading with no end yet (no seconds).
            _run("case-a6-two", "sort", [_try()], seconds=4, at=3),
            _run("case-a6-two", "read", [_try("429"), _try()], seconds=None, status="running", at=4),
            # No case: a parts look-up (a stage, not a case).
            _run(None, "lookup", [_try()], seconds=2, at=5),
        ] + [_run(f"case-a6-many-{n:02d}", "sort", [_try()], seconds=1, at=6) for n in range(11)])
        db.commit()
    finally:
        db.close()
    statements: list[str] = []

    def count(conn, cursor, statement, *a):
        statements.append(statement)

    with TestClient(t._app()) as admin, TestClient(t._app()) as plain:
        sign_in(admin, role="admin")
        sign_in(plain, role="user")
        check(plain.get("/ai-usage").status_code == 403, "a user gets 403 (admins only, as before)")
        event.listen(engine, "before_cursor_execute", count)
        try:
            usage = admin.get("/ai-usage?days=7").json()
        finally:
            event.remove(engine, "before_cursor_execute", count)
    run_queries = [s for s in statements if "FROM ai_runs" in s]
    check(len(run_queries) == 1, "still one query of the run log (the new figures from the same rows)", run_queries)
    # 2 + 3 + 2 + 1 + 2 + 1 + 11: the day_spent try is no request.
    check(usage["requests"] == 22 and usage["busy"] == 2 and usage["busy_share"] == round(2 / 22, 3),
          "requests sent (a used-up day's skip is none) and the busy (503) share",
          {k: usage[k] for k in ("requests", "busy", "busy_share")})
    per = usage["per_case"]
    check(per["cases"] == 13 and per["requests_max"] == 7 and per["requests_avg"] == round(21 / 13, 1),
          "per case: how many, the most, the average (a run with no case is in no case)", per)
    # Seconds: case one 78, case two 4 (its open run has none), 11 x 1.
    check(per["seconds_avg"] == round((78 + 4 + 11) / 13, 1), "per case: the average seconds (start to end, summed)",
          per["seconds_avg"])
    top = per["top"]
    check(len(top) == ai_runs.MAX_TOP_CASES and [c["report_id"] for c in top[:2]] == ["case-a6-one", "case-a6-two"],
          f"the cases that sent the most, most first, capped at {ai_runs.MAX_TOP_CASES}", top[:3])
    check(top[0] == {"report_id": "case-a6-one", "runs": 3, "requests": 7, "busy": 2, "busy_share": round(2 / 7, 3),
                     "seconds": 78.0}, "a case's row: runs, requests, busy, share, seconds -- by id only", top[0])
    check(top[1]["seconds"] == 4.0 and top[1]["requests"] == 3, "a run with no end adds no seconds", top[1])
    text = json.dumps({k: usage[k] for k in ("per_case", "by_stage", "requests", "busy", "busy_share")})
    check("SZZ9876Q" not in text and "OUR-REF-1" not in text and "plate" not in text,
          "no plate or reference in the new figures")
    stages = {s["kind"]: s for s in usage["by_stage"]}
    check([s["kind"] for s in usage["by_stage"]] == ["sort", "read", runs.ZONES_KIND, "lookup"],
          "per stage, in a reading's order, then the rest", [s["kind"] for s in usage["by_stage"]])
    check(stages["read"] == {"kind": "read", "runs": 2, "requests": 5, "busy": 2, "busy_share": 0.4,
                             "seconds_avg": 40.0, "seconds_max": 40.0},
          "the main read: runs, requests, busy share, seconds (the open run has none)", stages["read"])
    check(stages["sort"]["runs"] == 13 and stages["sort"]["requests"] == 14 and stages["sort"]["seconds_max"] == 8.0
          and stages["sort"]["seconds_avg"] == round((8 + 4 + 11) / 13, 1), "the sort", stages["sort"])
    check(stages[runs.ZONES_KIND]["requests"] == 2 and stages[runs.ZONES_KIND]["seconds_avg"] == 30.0,
          "the zone reads", stages[runs.ZONES_KIND])
    check(usage["runs"] == 17 and usage["by_kind"]["sort"] == 13 and usage["waits_429"] == 1,
          "the figures from before unchanged beside them")
    db = SessionLocal()
    try:
        db.query(AiRun).delete()
        db.query(Report).filter(Report.id == "case-a6-one").delete()
        db.commit()
    finally:
        db.close()
    with TestClient(t._app()) as admin:
        sign_in(admin, role="admin")
        empty = admin.get("/ai-usage").json()
    check(empty["requests"] == 0 and empty["busy_share"] is None and empty["by_stage"] == []
          and empty["per_case"] == {"cases": 0, "requests_avg": None, "requests_max": None, "seconds_avg": None,
                                    "top": []}, "no runs: zeros and nones, never a made-up share",
          {k: empty[k] for k in ("requests", "busy_share", "per_case", "by_stage")})


# ------------------------------------------------------------- 2. A5: the words


def words_section() -> None:
    line = pipeline.unread_line
    expect = {
        "busy": "Google was busy", "out_of_time": "time ran out", "timeout": "time ran out",
        "no_allowance": "no AI allowance left", "day_allowance_used": "today's AI allowance was used up",
        "rate_limited": "Google's request limit was reached", "ai_quota_used": "the AI key's allowance was used up",
        "ai_key_invalid": "the AI key was refused", "ai_key_missing": "no AI key to use",
        "bad_answer": "the AI's answer couldn't be read", "photo_missing": "a photo was removed",
        "cancelled": "the reading was stopped", "ai_error": "something went wrong", "error": "something went wrong",
        "something_new": "something went wrong",
    }
    got = {why: line({"zones_unread": [{"zone": "rear", "why": why}]}) for why in expect}
    want = {why: f"Areas not checked: rear ({words}). {HINT}" for why, words in expect.items()}
    check(got == want, "each reason in plain words (one not listed: \"something went wrong\")",
          {k: v for k, v in got.items() if v != want[k]})
    every = [{"zone": z, "why": "busy"} for z in ("close", "right", "left", "rear", "front")]
    check(line({"zones_unread": every}) == "Areas not checked: front (Google was busy), rear (Google was busy), "
          f"left side (Google was busy), right side (Google was busy), close-ups (Google was busy). {HINT}",
          "every area by its name, in the car's order", line({"zones_unread": every}))
    two = {"zones_unread": [{"zone": "close", "why": "out_of_time"}, {"zone": "rear", "why": "busy"}]}
    check(pipeline.read_notice(two) == f"Areas not checked: rear (Google was busy), close-ups (time ran out). {HINT}",
          "the owner's example: rear (Google was busy), close-ups (time ran out)", pipeline.read_notice(two))
    check(all(pipeline.read_notice(d) is None for d in (None, {}, {"zones_unread": []}, {"zones_unread": "x"},
                                                         {"zones_unread": [{"why": "busy"}]},
                                                         {"zone_reads": ["overall", "zone:rear"]})),
          "every area answered, or an older draft: no line")
    f1 = {"main_read": dict(pipeline.MAIN_READ_FALLBACK), **two}
    check(pipeline.read_notice(f1) == pipeline.MAIN_READ_FAILED_NOTE + "\n" + pipeline.read_notice(two),
          "with an F1 list: the F1 note, then the areas, a line each", pipeline.read_notice(f1))
    check(pipeline.read_notice({"main_read": dict(pipeline.MAIN_READ_FALLBACK)}) == pipeline.MAIN_READ_FAILED_NOTE,
          "an F1 list with every area read: the F1 note alone, as before")


# ------------------------------------------------------------- 3. A5: the zone stage

ACTOR = AiActor.cli()


def _jobs(*names):
    return [zones.ZoneJob(zone=name, photos=[("P01", f"ph-{name}", "unused.jpg", "damage")]) for name in names]


def _stage(behaviour: dict, names=("front", "rear", "left"), workers=2, **kw) -> list[dict]:
    """zones.zone_reads with read_zone faked: behaviour[zone](), raising or
    not; returns the missed list."""
    def fake(zone, photos, **_kwargs):
        do = behaviour.get(zone)
        if do is not None:
            do()
        return zones.ZoneAnswer(zone=zone, side_seen="unclear", items=[], intact=[])
    old = zones.read_zone, zones.ZONE_WORKERS
    zones.read_zone, zones.ZONE_WORKERS = fake, workers
    try:
        missed: list[dict] = []
        zones.zone_reads("zone-notice-stage", ACTOR, _jobs(*names), missed=missed, **kw)
        return missed
    finally:
        zones.read_zone, zones.ZONE_WORKERS = old


def _tried(outcome, busy=False, raise_=None):
    def do():
        attempt = {"model": "fake-zone", "outcome": outcome, "waited_s": 0.0, "ms": 1}
        if busy:
            attempt["busy"] = True
        runs.note_attempt(attempt)
        raise (raise_ or RuntimeError("All Gemini fallback models failed"))
    return do


def stage_section() -> None:
    check(_stage({}) == [], "every zone answered: nothing missed")
    check(_stage({"rear": _tried("error", busy=True)}) == [{"zone": "rear", "why": "busy"}],
          "busy (503) on its last try: busy")
    check(_stage({"rear": _tried("429")}) == [{"zone": "rear", "why": "rate_limited"}], "a 429: rate_limited")
    check(_stage({"left": _tried("timeout")}) == [{"zone": "left", "why": "timeout"}], "a timeout: timeout")
    check(_stage({"left": _tried("schema")}) == [{"zone": "left", "why": "bad_answer"}],
          "an answer that didn't parse: bad_answer")

    def no_photo():
        raise FileNotFoundError("gone")
    check(_stage({"front": no_photo}) == [{"zone": "front", "why": "photo_missing"}], "a photo removed: photo_missing")
    day = _tried("day_spent", raise_=allowance.DayUsedUp("All Gemini fallback models failed"))
    got = _stage({"front": day}, workers=1)
    check(got == [{"zone": "front", "why": runs.DAY_ALLOWANCE_USED}, {"zone": "rear", "why": "no_allowance"},
                  {"zone": "left", "why": "no_allowance"}],
          "today's allowance used up: that zone, and the ones after it skipped (no allowance left)", got)

    def refused():
        raise AiUnavailable("ai_key_invalid")
    got = _stage({"front": refused}, workers=1)
    check(got[0] == {"zone": "front", "why": "ai_key_invalid"} and all(m["why"] == "no_allowance" for m in got[1:]),
          "the AI key refused: its code", got)
    old_box = zones.TIME_BOX
    zones.TIME_BOX = -1.0
    try:
        got = _stage({})
    finally:
        zones.TIME_BOX = old_box
    check(got == [{"zone": z, "why": "out_of_time"} for z in ("front", "rear", "left")],
          "out of the time box: out_of_time, every zone", got)
    stop = threading.Event()
    stop.set()
    check(_stage({}, cancel=stop) == [{"zone": z, "why": "cancelled"} for z in ("front", "rear", "left")],
          "cancelled (B2): cancelled")
    old = zones._read_zones

    def broken(*a, **k):
        raise RuntimeError("the stage broke")
    zones._read_zones = broken
    try:
        got = _stage({})
    finally:
        zones._read_zones = old
    check(got == [{"zone": z, "why": "error"} for z in ("front", "rear", "left")],
          "the stage itself broke: every zone, error", got)
    check(_stage({"rear": _tried("error", busy=True)}, names=()) == [], "no zone to read: nothing missed")


# ------------------------------------------------------------- 4. A5: end to end


def end_to_end_section() -> None:
    line = f"Areas not checked: left side (Google was busy). {HINT}"
    with a_case(dict(ZONES), {"zone": busy_left}) as (client, rid, pids, uid, state):
        session = t.db_row(IntakeSession, rid)
        check(state["stage"] == "ready" and session.ai_draft.get("zones_unread") == [{"zone": "left", "why": "busy"}],
              "a zone read busy: the reading is ready, ai_draft[\"zones_unread\"] says which and why",
              (state["stage"], session.ai_draft.get("zones_unread")))
        check(state.get("read_notice") == line, "GET /intake/{id}: read_notice says it in plain words",
              state.get("read_notice"))
        check("zones_unread" not in (t.db_row(Report, rid).data or {}), "never in the case's own data")
        text = telegram._detection_text(SimpleNamespace(state="ready", read_notice=state["read_notice"], photos=10,
                                                        vehicle={}, parts=[], suggestions=[]),
                                        "https://carlink.test/x", SimpleNamespace(filing_label="Ada", label="Ada"))
        check(text.startswith(f"⚠️ {line}\n"), "the Telegram answer says it too (as an F1 list's)", text[:200])
        t.REQUESTS.clear()
        with fakes({"zone": t._zone_answer}):
            again = t.read(client, rid)
        check(again["stage"] == "ready" and again.get("read_notice") is None
              and "zones_unread" not in (t.db_row(IntakeSession, rid).ai_draft or {}),
              "a re-read that reads every area clears it", again.get("read_notice"))
    with a_case(dict(ZONES), {}) as (client, rid, pids, uid, state):
        check(state["stage"] == "ready" and state.get("read_notice") is None
              and "zones_unread" not in (t.db_row(IntakeSession, rid).ai_draft or {}),
              "every area read: no notice, no zones_unread")
    with a_case(dict(ZONES, intake_main_read_fallback="zones"), {"draft": busy_main, "zone": busy_left}) as (
            client, rid, pids, uid, state):
        check(state["stage"] == "ready" and state.get("read_notice") == pipeline.MAIN_READ_FAILED_NOTE + "\n" + line,
              "F1 (main read failed) and a zone busy: the F1 note, then the areas", state.get("read_notice"))


# ------------------------------------------------------------- 5. as master


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if not (k.startswith("INTAKE_") or k.startswith("GEMINI_")
                                                       or k in ("C10_TEST_ROOT", "DATABASE_URL", "STORAGE_DIR",
                                                                "SECRETS_DIR"))}
    env.update(PYTHONIOENCODING="utf-8", **extra)
    return env


def _first_diff(a, b, path="$") -> str:
    if type(a) is not type(b):
        return f"{path}: {type(a).__name__} vs {type(b).__name__}"
    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}.{k}: only in {'here' if k in a else 'master'}"
            if a[k] != b[k]:
                return _first_diff(a[k], b[k], f"{path}.{k}")
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(a)} vs {len(b)} entries"
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return _first_diff(x, y, f"{path}[{i}]")
    return f"{path}: {json.dumps(a, default=str)[:300]} vs {json.dumps(b, default=str)[:300]}"


def master_equal() -> None:
    work = Path(tempfile.mkdtemp(prefix="zone-notice-master-"))
    tar = work / "master.tar"
    made = subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(tar), MASTER,
                           "apps/bot-service"], capture_output=True, text=True)
    if not check(made.returncode == 0, f"master {MASTER}'s bot-service from git (archive)", made.stderr[-300:]):
        return
    with tarfile.open(tar) as archive:
        archive.extractall(work / "tree", filter="data")
    master_root = work / "tree" / "apps" / "bot-service"
    outs = {}
    for name, root in (("master", master_root), ("here", ROOT)):
        out = work / f"{name}.json"
        proc = subprocess.run([PY, str(HERE / "test_zone_notice.py"), "--probe", str(out)], capture_output=True,
                              text=True, encoding="utf-8", cwd=str(root), env=clean_env(C10_TEST_ROOT=str(root)),
                              timeout=900)
        if not check(proc.returncode == 0 and out.exists(), f"the scenarios ran on {name}'s tree",
                     (proc.stdout + proc.stderr)[-1500:]):
            return
        outs[name] = json.loads(out.read_text(encoding="utf-8"))
        check(Path(outs[name]["_tree"]["app"]).parent == root.resolve(), f"... with {name}'s own app",
              outs[name]["_tree"])
    for name, (values, _) in SCENARIOS.items():
        mine, theirs = outs["here"][name], outs["master"][name]
        label = f"{name} ({', '.join(f'{k}={v}' for k, v in values.items()) or 'the defaults'})"
        check(mine["stage"] == "ready", f"{label}: read")
        check(mine["requests"] == theirs["requests"] and mine["requests"],
              f"{label}: every request byte for byte as master {MASTER}'s ({len(mine['requests'])})",
              _first_diff(mine["requests"], theirs["requests"]))
        unread = (mine.get("ai_draft") or {}).pop("zones_unread", None)
        check(mine == theirs, f"{label}: the run log, the photos, the case and the AI draft as master's"
                              + (" (but zones_unread)" if unread else ""), _first_diff(mine, theirs))
        if name == "zone_busy":
            check(unread == [{"zone": "left", "why": "busy"}], "... the busy zone read's zones_unread", unread)
        else:
            check(unread is None, "... a clean read has no zones_unread", unread)


def main() -> int:
    t.init_db()
    for name, fn in (
        ("1. A6: AI usage per case and per stage", usage_section),
        ("2. A5: the notice's words", words_section),
        ("3. A5: the zone stage's reasons", stage_section),
        ("4. A5: end to end (API, re-read, F1, Telegram)", end_to_end_section),
        (f"5. nothing sent changes: as master {MASTER}", master_equal),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
