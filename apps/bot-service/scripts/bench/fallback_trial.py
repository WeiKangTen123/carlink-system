"""C3 (plans/2026-11-26-system-check SUMMARY C3, ai-and-code.md A4): the
staging trial of F1 -- settings.intake_main_read_fallback "zones", the main
read's fallback to the zone reads when Google is busy. Runs
scripts/benchmark_intake.py as it is, with two additions:

  - every run's "f1" record, what F1 did on it: each fallback_worthy verdict
    (the main read's failure and the tries it sent: busy, timeout, other,
    skipped), each main-read call's models asked in order ("calls": the
    second try must ask each once), whether the list came from the zone
    reads alone (ai_draft["main_read"]) and whether the run log's row is
    marked so ("marker": runs.MAIN_READ_FALLBACK_CODE), the areas no zone read
    checked (ai_draft["zones_unread"]), the notice the surveyor would be
    shown (GET /intake/{id}'s read_notice), the quota guard's refusals on
    the case's calls (lane_stops, from the run log's tries), when it ran,
    and its outcome (fallback_report.outcome);
  - --force-main-read-fail both|first, the FORCED arm: the main read's first
    call (first) or both its calls (both) in each reading fail at once as a
    timeout, in the harness, before call_structured -- NOTHING is sent for
    them: no request, no rate-limit slot, no quota counted. The failure is
    call_structured's own shape for a main read that timed out on every
    model (its "All Gemini fallback models ... failed" error, a timeout try
    per model in the run's tries, marked "forced"): the app's
    fallback_worthy needs a try to have been sent and timed out (C3 review
    L3), and the forced tries stand in for those -- in the scratch
    database's run log only, never in the benchmark's request counts. The rest of the
    reading then runs as after a real busy failure: fallback_worthy (a
    timeout is one), the zone reads (real calls), the second try, the list
    from the zone reads alone, the linked check. What it can't show is
    how F1 meets real busy failures: the live arm shows that. Neither arm
    shows that the app classes a failure as busy rightly -- the live arm
    reads the app's own busy flag (is_overloaded), so it shows F1 acts
    consistently with it; scripts/test_enh_fixes.py tests the flag offline
    (C3 review L11, a known limit: README "C3").

It refuses to run on app code without C3's fixes (code_problem: the second
try asking each model once, a skipped last model not blocking F1, the run
log's marker) -- the trial measures F1 as it will ship -- and unless the
run's settings are the trial's, after every --set: F1 "zones", and B2
(intake_parallel_reads) "off" -- with B2 off a run
is the same as with F1 off up to the main read's failure, which is what lets
the live arm count, on the same runs, the failures F1 off would have had --
and, for the forced arm, zone mode (production's). Like run_bench.sh, never in
production's lane where the shared quota guard is on.

The fresh-eyes review's fixes (C3 review H1, M1, M3):

  - the result file's "c3" record: the code's and the harness's commit
    hashes (from run_bench.sh's --ref note, "REF@SHA (harness REF@SHA)"),
    the detection profile's id and values, the round's cap and the
    requests it sent. fallback_report.py refuses to pool files whose
    hashes or settings differ, or that have none;
  - lane_stops tells a skip of a model the staging lane never sends to (no
    known daily limit: the strong model, whose day production may have
    used up) from a skip of a light model the trial depends on: only the
    second makes a run quota-limited;
  - --round-cost N: the round's cap on requests sent (each try counted at
    its rate-limit slot, before it is sent: review L1). Once the round has
    counted N, no new case starts, and no further request goes out -- each
    try is refused at its slot, as the staging lane refuses one, nothing
    sent -- so neither a busy case nor tries in parallel threads can take
    the round past it.
    A case cut short, or never started, is "stopped": fallback_report.py
    shows how many, counts one stopped after a busy failure against F1
    (re-review R2-H1) and leaves the rest out.

    python scripts/bench/fallback_trial.py [--force-main-read-fail both|first] [--round-cost N]
        <benchmark_intake.py options>

On the server it runs through run_bench.sh (BENCH_SCRIPT=fallback_trial),
started round by round by scripts/bench/run_fallback_trial.sh;
scripts/bench/fallback_report.py reads the result files. The cases come from
~/carlink-bench, never from git.
"""
import argparse
import inspect
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (str(HERE.parent), str(HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import benchmark_intake as bench  # noqa: E402
import fallback_report as report  # noqa: E402

# How many of a reading's main-read calls the forced arm makes fail.
FORCE = {"first": 1, "both": 2}
# The forced failure's words (fallback_report tells a forced check by them).
FORCED_TEXT = "C3 forced arm: the main read made to fail in the harness; nothing was sent"
# This process's arm: --force-main-read-fail's value, None for the live arm
# (set by main; the wrappers read it at each call).
ARM: dict = {"force": None}
# The round cap's words: in the guard-style refusal of a try past the cap
# (fallback_report.lane_stop_kind's "round_cap") and in a stopped run's f1.
ROUND_CAP_TEXT = "the C3 trial's round cap (--round-cost) is reached"


class Round:
    """The requests this round -- this process: one run_bench.sh round --
    has sent, and its cap (--round-cost; None: no cap). A try is counted
    when it takes its rate-limit slot, before it is sent (reserve), and
    given back when the slot itself fails and nothing is sent (release): so
    tries in parallel threads can't pass the cap together (review L1), and
    the count never goes past the cap. A slot whose call then gives up at
    its deadline before sending stays counted: the count can be one high
    there, never low."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.cap: int | None = None
        self.sent = 0
        self.refused = 0

    def reserve(self) -> bool:
        """One more request, counted now; False (nothing counted, one more
        refused) once the cap is reached."""
        with self._lock:
            if self.cap is not None and self.sent >= self.cap:
                self.refused += 1
                return False
            self.sent += 1
            return True

    def release(self) -> None:
        """A reserved request that was never sent: given back."""
        with self._lock:
            self.sent = max(0, self.sent - 1)

    def full(self) -> bool:
        with self._lock:
            return self.cap is not None and self.sent >= self.cap


ROUND = Round()


class Record:
    """What F1 did on the reading running now. The benchmark reads its cases
    one after the other; the zone reads' threads never call these."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._checks: list[dict] = []
            self._calls: list[dict] = []
            self._main_calls = 0
            self.injected = 0
            self.stopped: str | None = None

    def stop(self, why: str) -> None:
        """The round's cap refused a request of this reading: it is cut short."""
        with self._lock:
            self.stopped = self.stopped or why

    def add_check(self, check: dict) -> None:
        with self._lock:
            self._checks.append(check)

    def checks(self) -> list[dict]:
        with self._lock:
            return [dict(c) for c in self._checks]

    def add_call(self, call: dict) -> None:
        with self._lock:
            self._calls.append(call)

    def calls(self) -> list[dict]:
        with self._lock:
            return [dict(c) for c in self._calls]

    def next_main_call(self, limit: int) -> tuple[int, bool]:
        """Counts a main-read call: (its number in the reading, whether it is
        one the forced arm fails)."""
        with self._lock:
            self._main_calls += 1
            fail = self._main_calls <= limit
            self.injected += 1 if fail else 0
            return self._main_calls, fail


RECORD = Record()


def tries_summary(tries) -> dict:
    """A failed main read's tries (call_structured's, as fallback_worthy
    gets them): sent, busy (503), timeout, other; skipped = never sent (a
    spent day or the staging lane); forced_tries = the forced arm's
    stand-ins (never sent either); the models asked."""
    tries = [a for a in tries or [] if isinstance(a, dict)]
    forced_tries = [a for a in tries if a.get("forced")]
    sent = [a for a in tries if a.get("outcome") != "day_spent" and not a.get("forced")]
    busy = sum(1 for a in sent if a.get("busy"))
    timeout = sum(1 for a in sent if a.get("outcome") == "timeout" and not a.get("busy"))
    return {"sent": len(sent), "busy": busy, "timeout": timeout, "other": len(sent) - busy - timeout,
            "skipped": len(tries) - len(sent) - len(forced_tries), "forced_tries": len(forced_tries),
            "models": sorted({str(a.get("model")) for a in sent})}


def forced_failure(A, collector) -> RuntimeError:
    """The forced arm's failure of a main-read call, in call_structured's
    own shape for a read that timed out on every model of the chain: its
    "All Gemini fallback models ... failed" error, and a timeout try per
    model added to the run's tries (fallback_worthy reads them), each marked
    "forced" -- nothing was sent. Added to the collector itself, not through
    runs.note_attempt, so the benchmark's request counts never see them."""
    chain = [str(m) for m in A.pipeline.main_read_chain()] or ["gemini"]
    if collector is not None:
        for model in chain:
            collector.add({"model": model, "outcome": "timeout", "busy": False, "forced": True,
                           "key": "c3-forced-arm"})
    return RuntimeError(f"All Gemini fallback models ({', '.join(chain)}) failed across 0 configured API key(s): "
                        f"{FORCED_TEXT}")


def install(A) -> None:
    """The additions on the app the benchmark loaded (A =
    benchmark_intake._app()), once each: fallback_worthy recorded, the main
    read's call made to fail while the arm says so (ARM; the live arm:
    every call goes through untouched), and the round's count and cap
    (install_round_cap)."""
    install_round_cap(A)
    pipeline = A.pipeline
    if not getattr(pipeline.fallback_worthy, "_c3_wrapped", False):
        worthy_of = pipeline.fallback_worthy

        def worthy(exc, tries=None):
            verdict = worthy_of(exc, tries)
            RECORD.add_check({"error": type(exc).__name__, "worthy": bool(verdict),
                              "forced": FORCED_TEXT in str(exc), **tries_summary(tries)})
            return verdict
        worthy._c3_wrapped = True
        worthy.__wrapped__ = worthy_of
        pipeline.fallback_worthy = worthy
    if not getattr(pipeline.draft_report, "_c3_forced", False):
        draft_of = pipeline.draft_report

        def draft(*args, **kwargs):
            # Each main-read call's tries, from the run log's collector on
            # this thread: the models it asked, in order.
            collector = getattr(A.runs._local, "attempts", None)
            before = len(collector.snapshot()) if collector is not None else 0
            n, fail = RECORD.next_main_call(FORCE.get(ARM["force"], 0))
            if fail:
                RECORD.add_call({"n": n, "injected": True, "sent": [], "skipped": 0})
                raise forced_failure(A, collector)
            try:
                return draft_of(*args, **kwargs)
            finally:
                tries = collector.snapshot()[before:] if collector is not None else []
                RECORD.add_call({"n": n, "injected": False, "once_per_model": bool(kwargs.get("once_per_model")),
                                 "sent": [str(a.get("model")) for a in tries if a.get("outcome") != "day_spent"],
                                 "skipped": sum(1 for a in tries if a.get("outcome") == "day_spent")})
        draft._c3_forced = True
        pipeline.draft_report = draft


def install_round_cap(A) -> None:
    """The round's count and cap (C3 review M3), once, at call_structured's
    rate-limit slots -- the first try's and the retry's, the one place every
    request sent passes (a model skipped for its spent day takes none):
    each slot reserves one request of ROUND before the try is sent (review
    L1: parallel tries can't pass the cap together), given back when the
    slot fails (the staging lane's own refusal, a deadline: nothing sent).
    Once ROUND is full, every further try is refused there as the staging
    lane refuses one (LaneRefused: skipped, nothing sent), and the reading
    is marked stopped."""
    from app.ai import quota_guard, structured

    def capped(fn, model_of):
        def gate(*args, **kwargs):
            if not ROUND.reserve():
                RECORD.stop(ROUND_CAP_TEXT)
                raise quota_guard.LaneRefused(model_of(args, kwargs), f"{ROUND_CAP_TEXT}: {ROUND.sent} sent")
            try:
                return fn(*args, **kwargs)
            except BaseException:
                ROUND.release()
                raise
        gate._c3_capped = True
        gate.__wrapped__ = fn
        return gate
    for module, name, model_of in ((structured, "_slot", lambda a, k: a[1] if len(a) > 1 else k.get("model_id")),
                                   (structured, "_retry_slot", lambda a, k: a[1] if len(a) > 1 else k.get("model_id"))):
        if not getattr(getattr(module, name), "_c3_capped", False):
            setattr(module, name, capped(getattr(module, name), model_of))


def unwrapped(fn):
    """fn under any wrappers: functools' __wrapped__, or the benchmark's own
    (benchmark_intake._counting keeps the function it wraps as `fn`)."""
    for _ in range(8):
        inner = getattr(fn, "__wrapped__", None)
        if inner is None and inspect.isfunction(fn):
            inner = inspect.getclosurevars(fn).nonlocals.get("fn")
        if not callable(inner):
            break
        fn = inner
    return fn


def code_problem(A) -> str | None:
    """Why the app code (CODE_REF) is not what the trial measures -- F1 with
    C3's fixes -- or None. Probed, not read from a version: the second try's
    once_per_model (call_structured under the benchmark's wrapper, and
    draft_report); fallback_worthy on call_structured's error shape when the
    chain's last model was skipped (one try busy, the last skipped for its
    day); the run log's marker."""
    from app.ai import allowance, extraction, structured

    if not all("once_per_model" in inspect.signature(unwrapped(fn)).parameters
               for fn in (structured.call_structured, extraction.draft_report)):
        return "the app code has no C3 fix of the second try (call_structured once_per_model): use a ref with C3's fixes"
    exc = RuntimeError("All Gemini fallback models (model-a, model-b) failed across 1 configured API key(s).")
    exc.__cause__ = allowance.DaySpent("model-b")
    worthy = unwrapped(A.pipeline.fallback_worthy)
    if not worthy(exc, [{"model": "model-a", "outcome": "error", "busy": True},
                        {"model": "model-b", "outcome": "day_spent"}]):
        return "the app code has no C3 fix of a skipped last model (fallback_worthy): use a ref with C3's fixes"
    if not getattr(A.runs, "MAIN_READ_FALLBACK_CODE", None):
        return "the app code has no C3 run log marker (runs.MAIN_READ_FALLBACK_CODE): use a ref with C3's fixes"
    return None


def settings_problem(settings, force: str | None, quota_mode: str) -> str | None:
    """Why this run's settings aren't the trial's, or None."""
    if getattr(settings, "intake_main_read_fallback", "off") != "zones":
        return "F1 is not on for this run: give --set intake_main_read_fallback=zones"
    if getattr(settings, "intake_parallel_reads", "off") != "off":
        return ("B2 is on (intake_parallel_reads): the trial measures F1 alone, and with B2 on a run is not the same "
                "as with F1 off before the main read fails -- give --set intake_parallel_reads=off")
    if force and getattr(settings, "intake_read_mode", "single") != "zones":
        return "the forced arm needs zone mode, production's: --set intake_read_mode=zones (or the stack's own)"
    if quota_mode == "shared" and getattr(settings, "gemini_quota_lane", "prod") != "staging":
        return "production's lane with the shared quota guard on: the trial runs in the staging lane only"
    return None


def lane_stops(attempts, limit_of=None) -> dict:
    """The quota guard's refusals and the spent days among a case's tries,
    by kind (fallback_report.lane_stop_kind). C3 review M1: a model skipped
    for its spent day that has no known daily limit (limit_of(model) None:
    quota_guard.model_limit, the strong model) is one the staging lane never
    sends to -- production may have used its day up, in the store both
    share -- so "no_limit_day", like the lane's own "no_limit"; a light
    model's spent day stays "day_spent"."""
    out: dict[str, int] = {}
    for attempt in attempts or []:
        if not isinstance(attempt, dict):
            continue
        if attempt.get("lane_stop"):
            kind = report.lane_stop_kind(attempt["lane_stop"])
        elif attempt.get("outcome") == "day_spent":
            unlimited = limit_of is not None and limit_of(attempt.get("model")) is None
            kind = "no_limit_day" if unlimited else "day_spent"
        else:
            continue
        out[kind] = out.get(kind, 0) + 1
    return out


def f1_facts(A, report_id: str | None, force: str | None, at: str) -> dict:
    """A run's f1 record, after benchmark_intake.run_case (the case's rows
    are still in the scratch database then)."""
    facts = {"at": at, "setting": getattr(A.settings, "intake_main_read_fallback", None),
             "parallel_reads": getattr(A.settings, "intake_parallel_reads", None), "forced": force,
             "injected": RECORD.injected, "checks": RECORD.checks(), "calls": RECORD.calls(), "main_read": None,
             "marker": False, "zones_unread": [], "read_notice": None, "lane_stops": {}, "stopped": RECORD.stopped}
    if not report_id:
        return facts
    db = A.SessionLocal()
    try:
        session = db.get(A.IntakeSession, report_id)
        ai = session.ai_draft if session is not None and isinstance(session.ai_draft, dict) else {}
        look = ai.get("main_read")
        if isinstance(look, dict) and look.get("status") == "failed":
            facts["main_read"] = str(look.get("fallback") or "failed")
        facts["zones_unread"] = [{"zone": str(e.get("zone")), "why": str(e.get("why"))}
                                 for e in ai.get("zones_unread") or [] if isinstance(e, dict)]
        facts["read_notice"] = A.pipeline.read_notice(ai)
        AiRun = A.runs.AiRun
        rows = db.query(AiRun).filter(AiRun.report_id == report_id).all()
        from app.ai import quota_guard

        facts["lane_stops"] = lane_stops([a for row in rows for a in row.attempts or []], quota_guard.model_limit)
        # The run log's marker on the reading's row (C3): set exactly when
        # the list came from the zone reads alone.
        marker = getattr(A.runs, "MAIN_READ_FALLBACK_CODE", None)
        facts["marker"] = bool(marker) and any(row.kind in ("read", "redraft") and row.status == "ok"
                                               and row.error_code == marker for row in rows)
    finally:
        db.close()
    return facts


def with_f1(run_case, A):
    """benchmark_intake.run_case, checking the settings first and adding each
    run's f1 record."""
    def wrapper(case, cases_dir, **kwargs):
        from app.ai import quota_guard

        force = ARM["force"]
        problem = settings_problem(A.settings, force, quota_guard.mode())
        if problem:
            sys.exit(f"fallback_trial: {problem}")
        RECORD.reset()
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if ROUND.full():
            # The round has sent its cap (C3 review M3): this case is not
            # started -- left out, and counted as stopped.
            RECORD.stop(f"{ROUND_CAP_TEXT} before this case started")
            out = {"case": case.get("name"), "report_id": None,
                   "error": f"stopped: {ROUND_CAP_TEXT} ({ROUND.sent} sent) before this case started"}
        else:
            out = run_case(case, cases_dir, **kwargs)
        out["f1"] = f1_facts(A, out.get("report_id"), force, at)
        out["f1"]["outcome"] = report.outcome(out)
        return out
    wrapper._c3_wrapped = True
    return wrapper


def c3_record(A, ref_note: str | None, runs: list) -> dict:
    """The result file's "c3" record (C3 review H1, M3): what fallback_report
    may pool -- the code's and the harness's commit hashes (run_bench.sh's
    --ref note; None when it names none), the detection profile's id and
    values -- and the round's cap, the requests it sent, the tries its cap
    refused and the case-runs stopped."""
    from app.ai import profile as detection_profile

    code, harness = report.pins_of(ref_note)
    return {"code": code, "harness": harness, "profile": detection_profile.profile_id(A.settings),
            "settings": detection_profile.values(A.settings), "round_cost": ROUND.cap, "round_sent": ROUND.sent,
            "round_refused": ROUND.refused,
            "stopped": sum(1 for r in runs if isinstance(r, dict) and (r.get("f1") or {}).get("stopped"))}


# benchmark_intake._write_json as it was before main wrapped it.
WRITE: dict = {}


def with_c3_record(write, A, ref_note: str | None):
    """benchmark_intake._write_json, adding the "c3" record to the result
    file each time it is written (after every run)."""
    def wrapper(path, obj):
        if isinstance(obj, dict) and isinstance(obj.get("runs"), list) and "label" in obj:
            obj = {**obj, "c3": c3_record(A, ref_note, obj["runs"])}
        return write(path, obj)
    return wrapper


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    ap.add_argument("--force-main-read-fail", choices=sorted(FORCE), default=None)
    ap.add_argument("--round-cost", type=int, default=None)
    ours, rest = ap.parse_known_args(argv)
    if "-h" in rest or "--help" in rest:
        print(__doc__)
        return bench.main(["--help"])
    if ours.round_cost is not None and ours.round_cost < 1:
        ap.error("--round-cost: 1 or more")
    # The benchmark's own --ref (run_bench.sh's note of the commits), read
    # here too for the c3 record.
    peek = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    peek.add_argument("--ref", default=None)
    ref_note = peek.parse_known_args(rest)[0].ref
    ARM["force"] = ours.force_main_read_fail
    ROUND.cap, ROUND.sent, ROUND.refused = ours.round_cost, 0, 0
    A = bench._app()
    problem = code_problem(A)
    if problem:
        sys.exit(f"fallback_trial: {problem}")
    install(A)
    if not getattr(bench.run_case, "_c3_wrapped", False):
        bench.run_case = with_f1(bench.run_case, A)
    # The benchmark's own writer, wrapped afresh for this round's --ref.
    WRITE.setdefault("of", bench._write_json)
    bench._write_json = with_c3_record(WRITE["of"], A, ref_note)
    return bench.main(rest)


if __name__ == "__main__":
    sys.exit(main())
