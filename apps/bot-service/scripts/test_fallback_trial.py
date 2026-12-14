"""Offline tests of C3's trial tooling (plans/2026-11-26-system-check SUMMARY
C3): the staging trial of F1, settings.intake_main_read_fallback "zones".

  1. scripts/bench/fallback_report.py: each case-run's outcome, the quota-
     limited runs left out, the pass rule's verdicts (PASS, FAIL per check,
     NOT PROVEN), --events, no case names unless --names, --key; the
     fresh-eyes review's stricter rules (review-c3.md): files of other code,
     harness or settings refused (H1), a forced run without a list (Q0, the
     reviewer's probe A), stopped runs (S2), a stopped run never simply
     dropped from R1 or Q0 (the re-review's R2-H1 and its probe B), the
     strong model's spent day not quota-limiting (M1).
  2. scripts/bench/fallback_trial.py on the real pipeline with a fake Gemini
     (scripts/test_c10_integration.py's): a normal read, a busy main read
     (every try 503), the forced arm (both calls, first call), a refused key
     (a 400, not for F1) -- each with its main-read calls' models and the run
     log's fallback marker -- the settings it refuses to run on, and app code
     without C3's fixes (code_problem); the review's fixes: the result
     file's c3 record (H1), the round's cap and a case not started (M3), the
     strong and a light model spent for the day (M1).
  3. scripts/bench/run_fallback_trial.sh with shims for docker, flock, git,
     id, sleep, python3 and a fake run_bench.sh: what it refuses, the dry
     run's plan, an evening's rounds (the arms, the flags, staging only, the
     clean-up), the quota stop, a failed round, the target of busy events;
     the review's fixes: the refs resolved once (H1), the cap passed on, the
     room from real counts, the stop above twice the cap (M3), the report's
     refusal logged; and its embedded quota check on made-up day counts
     (L7).

    python scripts/test_fallback_trial.py

Synthetic data only: no Gemini call, no real case, plate or chassis number;
a temporary database and storage folder (BENCHMARK_SCRATCH=1).
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (str(HERE), str(HERE / "bench")):
    if _path not in sys.path:
        sys.path.insert(1, _path)
for _name in ("INTAKE_MAIN_READ_FALLBACK", "INTAKE_PARALLEL_READS", "GEMINI_SHARED_QUOTA_DIR", "GEMINI_QUOTA_LANE",
              "BENCH_CASES", "BENCH_KEY", "BENCH_SORT_CACHE", "BENCH_REPORTS"):
    os.environ.pop(_name, None)

# The fake Gemini and the scratch database (its own temporary folder).
import test_c10_integration as t  # noqa: E402

from PIL import Image  # noqa: E402

import fallback_report as report  # noqa: E402
import fallback_trial as trial  # noqa: E402

bench = trial.bench
_tmp = Path(tempfile.mkdtemp(prefix="c3-trial-test-"))
PASSED = [0]
FAILURES: list[str] = []


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {why}" if why != "" else ""))
    return bool(cond)


# ------------------------------------------------------- 1. the report

NAMES = ("TEST CASE A", "TEST CASE B")
BUSY_KINDS = ("busy_retry", "busy_zones", "busy_failed")


def a_run(case: str, kind: str, *, found=3, wrong=0, extra=0, forced=False, stops=None, rep=1,
          at="2026-12-04T14:05:00+00:00", setting="zones", parallel="off") -> dict:
    """A made-up case-run of the given outcome, as fallback_trial.py writes it."""
    checks = []
    if kind != "normal" and kind != "failed":
        busy = kind != "failed_other"
        checks.append({"error": "RuntimeError", "worthy": busy, "forced": forced,
                       "sent": 0 if forced else 4, "busy": 4 if busy and not forced else 0, "timeout": 0,
                       "other": 0 if busy or forced else 4, "skipped": 0, "forced_tries": 2 if forced else 0,
                       "models": []})
    # Each main-read call's models (fallback_trial's "calls"): the first
    # call tries each model twice, F1's second try asks each once.
    calls = [{"n": 1, "injected": False, "once_per_model": False,
              "sent": ["m1"] if not checks else ["m1", "m1", "m2", "m2"], "skipped": 0}]
    if forced:
        calls = [{"n": n, "injected": True, "sent": [], "skipped": 0} for n in (1, 2)]
    elif kind in BUSY_KINDS:
        calls.append({"n": 2, "injected": False, "once_per_model": True,
                      "sent": ["m1"] if kind == "busy_retry" else ["m1", "m2"], "skipped": 0})
    run = {"case": case, "rep": rep, "read_seconds": 50.0,
           "accounting": {"draft": {"attempts": 4 if checks else 1, "outcomes": {}},
                          "draft_zone": {"attempts": 3, "outcomes": {"day_spent": 1} if stops else {}}},
           "f1": {"at": at, "setting": setting, "parallel_reads": parallel, "forced": "both" if forced else None,
                  "injected": 2 if forced else 0, "checks": checks, "calls": calls,
                  "main_read": "zones" if kind == "busy_zones" else None, "marker": kind == "busy_zones",
                  "zones_unread": [], "read_notice": "notice" if kind == "busy_zones" else None,
                  "lane_stops": stops or {}}}
    if kind not in ("busy_failed", "failed_other", "failed"):
        run["parts"] = {"found": found, "wrong_side": ["x"] * wrong, "extra": ["y"] * extra}
        run["drafted_parts"] = ["Rear Bumper"]
    else:
        run["error"] = "RuntimeError: made up"
    return run


_FILES = [0]
# A made-up version: the code's and the harness's commit hashes, as
# run_bench.sh notes them (--ref) and fallback_trial.py records them (c3).
CODE_SHA = "c3" + "0" * 37 + "1"
HARNESS_SHA = "c3" + "0" * 37 + "2"
OTHER_SHA = "c3" + "0" * 37 + "9"


def ref_note(code=CODE_SHA, harness=HARNESS_SHA) -> str:
    return f"feat/c3-fallback-trial@{code} (harness feat/c3-fallback-trial@{harness})"


C3_RECORD = {"code": CODE_SHA, "harness": HARNESS_SHA, "profile": "0123456789ab",
             "settings": {"intake_main_read_fallback": "zones", "intake_parallel_reads": "off",
                          "intake_read_mode": "zones"},
             "round_cost": 60, "round_sent": 30, "round_refused": 0, "stopped": 0}
AI_SETTINGS = {"model_chain": "test-lite-a,test-lite-b",
               "overrides": {"intake_main_read_fallback": "zones", "intake_parallel_reads": "off"}}


def a_file(name: str, runs: list[dict], **doc) -> Path:
    """A result file of its own (never one an earlier check wrote), of the
    made-up version unless `doc` says otherwise (c3=None: no c3 record)."""
    _FILES[0] += 1
    path = _tmp / "report" / f"{name}-{_FILES[0]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"label": name, "git_ref": ref_note(), "ai_settings": AI_SETTINGS, "c3": dict(C3_RECORD), "runs": runs}
    body.update(doc)
    if body["c3"] is None:
        del body["c3"]
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


def a_stopped(case: str, kind="normal", forced=False) -> dict:
    """A made-up case-run the round's cap stopped (after `kind` had begun)."""
    run = a_run(case, kind, forced=forced)
    run["f1"]["stopped"] = "the C3 trial's round cap (--round-cost) is reached"
    run.pop("parts", None)
    run["error"] = "RuntimeError: stopped"
    return run


def base_rounds(n=3, found=3, wrong=0, extra=1) -> list[Path]:
    return [a_file(f"c3-live-base-{i}", [a_run(c, "normal", found=found, wrong=wrong, extra=extra) for c in NAMES])
            for i in range(n)]


def forced_rounds(n=3, found=2, wrong=0, extra=1) -> list[Path]:
    return [a_file(f"c3-forced-{i}", [a_run(c, "busy_zones", found=found, wrong=wrong, extra=extra, forced=True)
                                      for c in NAMES]) for i in range(n)]


def event_rounds(kinds=(("busy_zones", "busy_retry"), ("busy_retry", "busy_failed"), ("busy_zones", "normal"))):
    return [a_file(f"c3-live-ev-{i}", [a_run(c, k) for c, k in zip(NAMES, pair)]) for i, pair in enumerate(kinds)]


def verdict_of(files: list[Path], *more) -> tuple[int, str, dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = report.main([str(f) for f in files] + list(more))
    rounds, names, _notes = report.load(files)
    return code, buf.getvalue(), report.analyse(rounds, names)


def report_outcomes() -> None:
    for kind in report.OUTCOMES:
        run = a_stopped("TEST CASE A") if kind == "stopped" else a_run("TEST CASE A", kind)
        check(report.outcome(run) == kind, f"outcome: a made-up {kind} run reads as {kind}", report.outcome(run))
    check(report.outcome(a_stopped("TEST CASE A", "busy_zones")) == "stopped"
          and report.outcome(a_stopped("TEST CASE A", "busy_zones", forced=True)) == "stopped",
          "a run the round's cap stopped is 'stopped', whatever it had done (M3)")
    check(report.outcome(a_run("TEST CASE A", "busy_zones", forced=True)) == "busy_zones"
          and report.forced(a_run("TEST CASE A", "busy_zones", forced=True)),
          "a forced run is told apart (its f1 record), with its own outcome")
    check([report.lane_stop_kind(w) for w in (
        "no known daily limit for gemini-x (gemini_quota_day_limits): it stays production's",
        "staging has sent 300 requests today, its cap is 300", "production has sent 400 requests today; staging stops",
        "gemini-y has 150 of 500 left today; production keeps 300", "something new")]
          == ["no_limit", "staging_day", "prod_day", "reserve", "other"],
          "lane_stop_kind: the quota guard's reasons as short kinds")
    check(not report.quota_limited(a_run("A", "normal", stops={"no_limit": 2}))
          and report.quota_limited(a_run("A", "normal", stops={"reserve": 1}))
          and report.quota_limited(a_run("A", "normal", stops={"day_spent": 1})),
          "quota-limited: a light model refused or spent; the strong model staging never sends to is not")
    check(not report.quota_limited(a_run("A", "normal", stops={"no_limit_day": 3}))
          and not report.quota_limited(a_run("A", "normal", stops={"no_limit_day": 2, "no_limit": 1}))
          and report.quota_limited(a_run("A", "normal", stops={"no_limit_day": 2, "day_spent": 1}))
          and not report.quota_limited(a_run("A", "normal", stops={"round_cap": 2})),
          "C3 review M1: the strong model's day spent by production (no known limit) doesn't make a run "
          "quota-limited; a light model's spent day does; the round cap's refusals are 'stopped' instead")
    limits = {"gemini-light": 500}.get
    tries = [{"model": "gemini-strong", "outcome": "day_spent", "spent_until": "x"},
             {"model": "gemini-light", "outcome": "day_spent", "spent_until": "x"},
             {"model": "gemini-light", "outcome": "day_spent",
              "lane_stop": f"{trial.ROUND_CAP_TEXT}: 60 sent"},
             {"model": "gemini-strong", "outcome": "day_spent", "lane_stop": "no known daily limit for gemini-strong"}]
    check(trial.lane_stops(tries, limits) == {"no_limit_day": 1, "day_spent": 1, "round_cap": 1, "no_limit": 1}
          and trial.lane_stops(tries) == {"day_spent": 2, "round_cap": 1, "no_limit": 1},
          "fallback_trial.lane_stops: a spent day of a model with no known limit is 'no_limit_day', of a light "
          "model 'day_spent'; the round cap's refusals 'round_cap'", trial.lane_stops(tries, limits))
    check(report.requests_sent(a_run("A", "busy_zones", stops={"reserve": 1})) == 4 + 3 - 1,
          "requests sent: every try but those never sent")
    trial_tries = [{"model": "m1", "outcome": "error", "busy": True}, {"model": "m1", "outcome": "timeout"},
                   {"model": "m2", "outcome": "error"}, {"model": "m3", "outcome": "day_spent"}, "junk"]
    trial_tries.append({"model": "m4", "outcome": "timeout", "forced": True})
    check(trial.tries_summary(trial_tries) == {"sent": 3, "busy": 1, "timeout": 1, "other": 1, "skipped": 1,
                                               "forced_tries": 1, "models": ["m1", "m2"]},
          "fallback_trial.tries_summary: sent / busy / timeout / other / skipped / the forced arm's stand-ins, "
          "the models asked",
          trial.tries_summary(trial_tries))
    check(trial.lane_stops([{"lane_stop": "staging has sent 300 requests today"}, {"outcome": "day_spent"},
                            {"outcome": "ok"}, None]) == {"staging_day": 1, "day_spent": 1},
          "fallback_trial.lane_stops: the lane's refusals and the spent days, by kind")


def report_verdicts() -> None:
    good = base_rounds() + forced_rounds() + event_rounds() + event_rounds(
        (("busy_zones", "normal"), ("normal", "busy_retry")))
    code, text, result = verdict_of(good)
    check(code == 0 and result["verdict"] == "PASS" and "VERDICT (the rule written before the trial): PASS" in text,
          "PASS: enough busy events, most made ready, fewer failures; the zones-only lists inside the gate",
          (code, result["verdict"], result["checks"]))
    check((result["events"], result["rescued"], result["failures_off"], result["failures_on"]) == (7, 6, 7, 1),
          "the counterfactual on the same live runs: failures with F1 off vs on",
          (result["events"], result["rescued"], result["failures_off"], result["failures_on"]))
    check((result["base_rounds"], result["forced_rounds"]) == (3, 3),
          "baseline rounds = live rounds every case read normally; forced rounds = every case a zones-only list")
    check("TEST CASE" not in text and "case 1" in text and "TEST CASE A" in verdict_of(good, "--names")[1],
          "no case names in the report unless --names")

    _c, _t, few = verdict_of(base_rounds() + forced_rounds() + event_rounds((("busy_zones", "busy_retry"),)))
    check(few["verdict"] == "NOT PROVEN" and few["checks"]["R1"]["status"] == report.NOT_PROVEN,
          "NOT PROVEN: fewer busy events than the rule needs (the switch stays off)", few["checks"]["R1"])
    _c, _t, bad = verdict_of(base_rounds() + forced_rounds() + event_rounds(
        (("busy_failed", "busy_failed"), ("busy_failed", "busy_zones"), ("busy_retry", "normal"))))
    check(bad["verdict"] == "FAIL" and bad["checks"]["R1"]["status"] == report.FAIL,
          "R1 FAIL: F1 made a ready case of fewer than half the busy events", bad["checks"]["R1"])
    for name, rounds, why in (
            ("Q1", forced_rounds(wrong=2), "wrong sides 4 a round, over 2.5"),
            ("Q2", forced_rounds(extra=3), "extras 6 a round, over the baseline's 2 + 2"),
            ("Q3", forced_rounds(found=1), "parts found 2 a round, under half the baseline's 6")):
        _c, _t, res = verdict_of(base_rounds() + rounds + event_rounds() + event_rounds(
            (("busy_zones", "normal"), ("normal", "busy_retry"))))
        check(res["verdict"] == "FAIL" and res["checks"][name]["status"] == report.FAIL,
              f"{name} FAIL: {why}", res["checks"][name])
    _c, _t, short = verdict_of(base_rounds(2) + forced_rounds() + event_rounds() + event_rounds(
        (("busy_zones", "normal"), ("normal", "busy_retry"))))
    check(short["verdict"] == "NOT PROVEN" and short["checks"]["Q1"]["status"] == report.NOT_PROVEN,
          "NOT PROVEN: fewer than 3 complete baseline rounds", short["checks"]["Q1"])

    harm_worthy = a_run("TEST CASE A", "busy_retry")
    harm_worthy["f1"]["checks"][0].update(busy=0, other=4)
    empty = a_run("TEST CASE B", "busy_zones")
    empty["drafted_parts"] = []
    off = a_run("TEST CASE A", "normal", setting="off")
    # Made stricter on 4 Dec 2026 (C3's fixes): the second try's models, the
    # run log's marker, and records from app code without the fixes.
    twice = a_run("TEST CASE A", "busy_zones")
    twice["f1"]["calls"][1]["sent"] = ["m1", "m1"]
    not_once = a_run("TEST CASE A", "busy_retry")
    not_once["f1"]["calls"][1]["once_per_model"] = False
    unmarked = a_run("TEST CASE A", "busy_zones")
    unmarked["f1"]["marker"] = False
    forced_unmarked = a_run("TEST CASE A", "busy_zones", forced=True)
    forced_unmarked["f1"]["marker"] = False
    marked = a_run("TEST CASE A", "busy_retry")
    marked["f1"]["marker"] = True
    unfixed = a_run("TEST CASE A", "normal")
    del unfixed["f1"]["calls"], unfixed["f1"]["marker"]
    for label, runs in (("F1 acted on a failure that wasn't busy or a timeout",
                         [harm_worthy, a_run("TEST CASE B", "normal")]),
                        ("an empty list from the fallback", [a_run("TEST CASE A", "normal"), empty]),
                        ("a run without F1 'zones' and B2 'off'", [off, a_run("TEST CASE B", "normal")]),
                        ("F1's second try asked a model twice", [twice, a_run("TEST CASE B", "normal")]),
                        ("F1's second try wasn't once per model", [not_once, a_run("TEST CASE B", "normal")]),
                        ("a zones-only list the run log doesn't mark", [unmarked, a_run("TEST CASE B", "normal")]),
                        ("... nor in the forced arm", [forced_unmarked, a_run("TEST CASE B", "busy_zones",
                                                                               forced=True)]),
                        ("a run marked as a zones-only list whose list wasn't one",
                         [marked, a_run("TEST CASE B", "normal")]),
                        ("a run recorded without C3's fixes", [unfixed, a_run("TEST CASE B", "normal")])):
        _c, _t, res = verdict_of(good + [a_file("c3-live-harm", runs)])
        check(res["verdict"] == "FAIL" and res["checks"]["S1"]["status"] == report.FAIL,
              f"S1 FAIL: {label}", res["checks"]["S1"])
    sound = a_run("TEST CASE A", "busy_zones")
    sound["f1"]["calls"][1].update(sent=["m1"], skipped=1)
    retry_sound = a_run("TEST CASE B", "busy_retry")
    _c, _t, res = verdict_of(good + [a_file("c3-live-sound", [sound, retry_sound])])
    check(res["checks"]["S1"]["status"] == report.OK and report.second_tries(sound) == [sound["f1"]["calls"][1]]
          and report.second_tries(a_run("A", "busy_zones", forced=True)) == [],
          "S1 ok: a second try that asked each model once (one skipped for its day), marked lists only on "
          "zones-only runs; the forced arm's failed calls are no second try", res["checks"]["S1"])

    limited = [a_file(f"c3-live-lim-{i}", [a_run(c, "busy_zones", stops={"reserve": 1}) for c in NAMES])
               for i in range(4)]
    _c, _t, res = verdict_of(base_rounds() + forced_rounds() + limited)
    check(res["events"] == 0 and res["quota_limited"] == 8 and res["verdict"] == "NOT PROVEN",
          "quota-limited runs are counted and left out of every number", (res["events"], res["quota_limited"]))
    strong_only = [a_file(f"c3-live-strong-{i}", [a_run(c, "busy_zones", stops={"no_limit": 2}) for c in NAMES])
                   for i in range(3)]
    _c, _t, res = verdict_of(base_rounds() + forced_rounds() + strong_only)
    check(res["events"] == 6 and res["quota_limited"] == 0,
          "a run that only skipped the strong model (no known limit) still counts", res["events"])

    plain = _tmp / "report" / "plain.json"
    plain.write_text(json.dumps({"label": "plain", "runs": [{"case": "TEST CASE A", "parts": {}}]}), encoding="utf-8")
    code, text, _res = verdict_of(base_rounds(1) + [plain])
    check("plain.json: no f1 records" in text and code == 1, "a file without f1 records is left out, and said")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = report.main([str(f) for f in event_rounds()] + ["--events"])
    check(code == 0 and buf.getvalue().strip() == "5", "--events: the live busy events so far, a number",
          buf.getvalue())

    key = _tmp / "report" / "key.json"
    key.write_text(json.dumps({"cases": [{"name": n, "parts": [{"part": "Rear Bumper"}, {"part": "Boot Lid"}]}
                                         for n in NAMES]}), encoding="utf-8")
    rounds, names, _n = report.load(base_rounds(1), key)
    parts = rounds[0]["runs"][0]["parts"]
    check(names == list(NAMES) and parts["found"] == 1 and parts["extra"] == [],
          "--key: every run's strict parts scored again on the key (names in its order)", parts)


def refused_of(files: list[Path], *more) -> tuple[int, str]:
    """report.main's exit code and what it said on stderr and stdout."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = report.main([str(f) for f in files] + list(more))
    return code, err.getvalue() + out.getvalue()


def report_review_rules() -> None:
    """The pass rule made stricter after the fresh-eyes review (review-c3.md),
    before any round: H1 one version, Q0 the forced runs without a list, S2
    the runs the round's cap stopped, and (the re-review's R2-H1) those
    stopped after a busy failure counted against F1 in R1 and Q0."""
    live_ok = event_rounds() + event_rounds((("busy_zones", "normal"), ("normal", "busy_retry")))
    good = base_rounds() + forced_rounds() + live_ok
    code, text, result = verdict_of(good)
    check(code == 0 and result["pin"]["code"] == CODE_SHA and f"for code {CODE_SHA}, harness {HARNESS_SHA}" in text,
          "H1: one version's files pool; the verdict names its code and harness commits", text[-300:])

    # H1: files of different versions or settings are never pooled.
    normal = [a_run(c, "normal") for c in NAMES]
    for label, doc, says in (
            ("a different code commit", {"c3": dict(C3_RECORD, code=OTHER_SHA), "git_ref": ref_note(code=OTHER_SHA)},
             "code: "),
            ("a different harness commit", {"c3": dict(C3_RECORD, harness=OTHER_SHA),
                                            "git_ref": ref_note(harness=OTHER_SHA)}, "harness: "),
            ("different settings (the detection profile's values)",
             {"c3": dict(C3_RECORD, profile="ffffffffffff",
                         settings=dict(C3_RECORD["settings"], intake_read_mode="single"))}, "intake_read_mode"),
            ("different benchmark ai_settings", {"ai_settings": dict(AI_SETTINGS, model_chain="test-lite-b")},
             "model_chain")):
        code, said = refused_of(good + [a_file("c3-live-odd", normal, **doc)])
        check(code == 2 and "may not be pooled" in said and says in said,
              f"H1: refuses to pool a file of {label} -- exit 2, saying which", said[-400:])
    for label, doc in (("without a c3 record (not pinned)", {"c3": None}),
                       ("whose --ref note doesn't name its commits (the reviewer's probe B)",
                        {"git_ref": "feat/c3@aaaa"}),
                       ("whose --ref note names other commits than its c3 record",
                        {"git_ref": ref_note(code=OTHER_SHA)})):
        code, said = refused_of(good + [a_file("c3-live-odd", normal, **doc)])
        check(code == 2 and "has no code and harness commit hashes" in said,
              f"H1: refuses a file {label}", said[-300:])
    code, said = refused_of(event_rounds() + [a_file("c3-live-odd", normal, c3=dict(C3_RECORD, code=OTHER_SHA),
                                                     git_ref=ref_note(code=OTHER_SHA))], "--events")
    check(code == 2 and "may not be pooled" in said, "H1: --events refuses to count mixed files too", said[-200:])
    check(report.pins_of(ref_note()) == (CODE_SHA, HARNESS_SHA)
          and report.pins_of(f"feat/x@{CODE_SHA}") == (CODE_SHA, CODE_SHA)
          and report.pins_of("feat/c3@aaaa") == (None, None) and report.pins_of(None) == (None, None),
          "pins_of: the commit hashes in run_bench.sh's --ref note (the harness the code's own without one)")

    # M2 / Q0: the reviewer's probe A -- 3 complete forced rounds plus 3
    # where one case's zone reads found nothing (3 of 12 forced runs) --
    # used to PASS on the surviving rounds.
    bad_forced = [a_file(f"c3-forced-bad-{i}", [a_run(NAMES[0], "busy_zones", forced=True),
                                                 a_run(NAMES[1], "busy_failed", forced=True)]) for i in range(3)]
    _c, _t, res = verdict_of(base_rounds() + forced_rounds() + bad_forced + live_ok)
    check(res["verdict"] == "FAIL" and res["checks"]["Q0"]["status"] == report.FAIL
          and "3 of 12 forced runs" in res["checks"]["Q0"]["says"],
          "M2 / Q0 FAIL: F1 made no list on 3 of 12 forced runs (the reviewer's probe A no longer passes)",
          res["checks"]["Q0"])
    one_miss = [a_file("c3-forced-one", [a_run(NAMES[0], "busy_zones", forced=True),
                                         a_run(NAMES[1], "busy_failed", forced=True)])]
    _c, _t, res = verdict_of(base_rounds() + forced_rounds(6) + one_miss + live_ok)
    check(res["checks"]["Q0"]["status"] == report.OK and res["verdict"] == "PASS",
          "Q0 ok: 1 of 14 forced runs without a list (7%, the rule allows 10%)", res["checks"]["Q0"])
    _c, _t, res = verdict_of(base_rounds() + live_ok)
    check(res["checks"]["Q0"]["status"] == report.NOT_PROVEN and res["verdict"] == "NOT PROVEN",
          "Q0 NOT PROVEN: no forced run", res["checks"]["Q0"])

    # M3 / S2: the runs the round's cap stopped -- counted; one with no
    # busy failure seen yet left out of every other number.
    one_cut = [a_file("c3-live-cut", [a_stopped(NAMES[0], "normal"), a_run(NAMES[1], "normal")])]
    _c, text, res = verdict_of(good + one_cut)
    check(res["stopped"] == 1 and res["stopped_after_busy"] == 0 and res["events"] == result["events"]
          and (res["rescued"], res["failures_off"], res["failures_on"])
          == (result["rescued"], result["failures_off"], result["failures_on"])
          and res["checks"]["Q0"] == result["checks"]["Q0"] and res["checks"]["S2"]["status"] == report.OK
          and res["verdict"] == "PASS" and "1 stopped by the round's request cap" in text and "1 left out" in text,
          "S2 ok: one run stopped before any busy failure (4%): counted toward S2 only -- R1 and Q0 as without "
          "it, said in the report", (res["stopped"], res["events"], res["checks"]["S2"]))
    many_cut = [a_file(f"c3-live-cut-{i}", [a_stopped(NAMES[0]), a_stopped(NAMES[1])]) for i in range(2)]
    _c, _t, res = verdict_of(good + many_cut)
    check(res["checks"]["S2"]["status"] == report.NOT_PROVEN and res["verdict"] == "NOT PROVEN"
          and res["events"] == result["events"],
          "S2 NOT PROVEN: 4 of 26 case-runs stopped (15%, the rule allows 10%): the rest could flatter F1",
          res["checks"]["S2"])

    # R2-H1 (re-review): a stopped run is never simply dropped from R1 or
    # Q0 -- the cap stops the costliest runs, the failing busy reads first.
    busy_cut = [a_file("c3-live-busycut", [a_stopped(NAMES[0], "busy_zones"), a_run(NAMES[1], "normal")])]
    _c, text, res = verdict_of(good + busy_cut)
    check(res["stopped_after_busy"] == 1 and res["events"] == result["events"] + 1
          and res["rescued"] == result["rescued"] and res["failures_on"] == result["failures_on"] + 1
          and res["failures_off"] == result["failures_off"] + 1 and res["checks"]["S1"]["status"] == report.OK
          and "1 of the events stopped by the round's cap, counted as not made ready" in res["checks"]["R1"]["says"]
          and "1 live after a busy failure: busy events F1 did not make ready" in text,
          "R2-H1: a live run stopped after its main read failed busy is a busy event F1 did NOT make ready (a "
          "failure with F1 on, as off) -- whatever it had done; its marker no harm",
          (res["events"], res["rescued"], res["failures_on"], res["checks"]["R1"]))
    forced_cut = [a_file("c3-forced-cut", [a_stopped(NAMES[0], "busy_zones", forced=True)])]
    _c, _t, res = verdict_of(good + forced_cut)
    check(res["checks"]["Q0"]["status"] == report.FAIL and res["verdict"] == "FAIL"
          and "1 of 7 forced runs" in res["checks"]["Q0"]["says"]
          and "1 of them stopped by the round's cap, counted as without a list" in res["checks"]["Q0"]["says"],
          "R2-H1: a stopped forced run is a Q0 miss (1 of 7, 14%: FAIL) -- not left out", res["checks"]["Q0"])

    # The re-review's probe (probe_stopped_bias.py): 50 case-runs, 10 busy
    # events of which F1 rescues 4. A: every failure finished. B: the same
    # evenings with 5 of the 6 failures stopped by the cap -- it used to
    # read "4 of 5" and PASS.
    common = base_rounds() + forced_rounds()
    filler = [a_file(f"c3-live-fill-{i}", [a_run(c, "normal") for c in NAMES]) for i in range(14)]
    rescues = [a_file(f"c3-live-res-{i}", [a_run(NAMES[0], "busy_zones"), a_run(NAMES[1], "busy_retry")])
               for i in range(2)]
    fails_all = [a_file(f"c3-live-fail-{i}", [a_run(NAMES[0], "busy_failed"), a_run(NAMES[1], "busy_failed")])
                 for i in range(3)]
    _c, _t, res = verdict_of(common + filler + rescues + fails_all)
    check(res["verdict"] == "FAIL" and res["checks"]["R1"]["status"] == report.FAIL
          and "4 of 10 busy events" in res["checks"]["R1"]["says"],
          "the re-review's probe A: every busy failure finished -- 4 of 10 made ready, R1 FAIL", res["checks"]["R1"])
    fails_cut = [a_file(f"c3-live-failcut-{i}", [a_stopped(NAMES[0], "busy_failed"),
                                                  a_stopped(NAMES[1], "busy_failed")]) for i in range(2)]
    fails_cut.append(a_file("c3-live-failcut-2", [a_stopped(NAMES[0], "busy_failed"),
                                                   a_run(NAMES[1], "busy_failed")]))
    files = common + filler + rescues + fails_cut
    _c, _t, res = verdict_of(files)
    events_code, said = refused_of(files, "--events")
    check(res["verdict"] != "PASS" and res["verdict"] == "FAIL" and res["checks"]["R1"]["status"] == report.FAIL
          and "4 of 10 busy events" in res["checks"]["R1"]["says"] and res["stopped_after_busy"] == 5
          and events_code == 0 and said.strip() == "10",
          "the re-review's probe B (5 of the 6 failures stopped by the cap) does NOT pass: still 4 of 10, R1 FAIL "
          "(it read 4 of 5 and PASS before); --events counts the 10", (res["verdict"], res["checks"]["R1"], said))


# --------------------------------------------- 2. the wrapper, real pipeline

class Busy(Exception):
    """Google's 503 "busy" (structured.is_overloaded)."""
    status_code = 503

    def __init__(self):
        super().__init__("503 UNAVAILABLE: the model is overloaded, high demand")


class Refused(Exception):
    """A 400 that is not "busy": Google refused the request itself."""
    status_code = 400

    def __init__(self):
        super().__init__("400 INVALID_ARGUMENT: request contains an invalid argument")


def _raise(exc_type):
    def answer(kwargs, labels):
        raise exc_type()
    return answer


TRIAL_SET = ["--set", "intake_main_read_fallback=zones", "--set", "intake_parallel_reads=off",
             "--set", "intake_read_mode=zones", "--set", "intake_zone_only=suggest"]


def the_case() -> tuple[Path, Path]:
    """A made-up rear-end case of five photos (test_c10_integration's CASE,
    P01-P05) and its key."""
    cases = _tmp / "cases"
    folder = cases / "case_t"
    if not folder.exists():
        folder.mkdir(parents=True)
        for i in range(5):
            Image.new("RGB", (320, 240), (40 * i, 110, 200 - 30 * i)).save(folder / f"img_{i + 1:02d}.jpg", "JPEG")
    key = _tmp / "trial-key.json"
    key.write_text(json.dumps({"cases": [{
        "name": "TEST CASE T", "folder": "case_t",
        "vehicle": {"make": "Gammamotors", "model": "Vezel", "plate_number": "TEST-T", "color": "White",
                    "vin": "TESTVIN0000000009", "engine_number": "TESTENG9", "date_of_registration": "2021-03-05"},
        "parts": [{"part": "Rear Bumper"}, {"part": "Left Tail Lamp"}, {"part": "Boot Lid"}]}]}), encoding="utf-8")
    return cases, key


def trial_run(name: str, extra: list[str], answers: dict | None = None, whole: bool = False) -> dict:
    """One fallback_trial.main run of the case; its one run's record (whole:
    the result file itself, its runs each with "_kinds" too)."""
    A = bench._app()
    cases, key = the_case()
    out = _tmp / "out" / f"{name}.json"
    saved_settings = A.settings.model_dump()
    saved_answers = dict(t.ANSWERS)
    t.ANSWERS.update(answers or {})
    t.REQUESTS.clear()
    os.environ["BENCHMARK_SCRATCH"] = "1"
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = trial.main(["--cases", str(cases), "--key", str(key), "--out", str(out), "--label", name] + extra)
    finally:
        t.ANSWERS.clear()
        t.ANSWERS.update(saved_answers)
        for field, value in saved_settings.items():
            if getattr(A.settings, field) != value:
                setattr(A.settings, field, value)
        os.environ.pop("BENCHMARK_SCRATCH", None)
    assert code == 0, buf.getvalue()[-2000:]
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc["_requests"] = len(t.REQUESTS)
    if whole:
        return doc
    assert len(doc["runs"]) == 1, doc["runs"]
    run = doc["runs"][0]
    run["_kinds"] = [t.kind_of(r) for r in t.REQUESTS]
    run["_c3"] = doc.get("c3")
    run["_requests"] = doc["_requests"]
    return run


def wrapper_runs() -> None:
    from app.intake import pipeline

    normal = trial_run("t-normal", TRIAL_SET)
    f1 = normal["f1"]
    check(f1["outcome"] == "normal" and f1["checks"] == [] and f1["injected"] == 0 and f1["main_read"] is None
          and f1["read_notice"] is None and f1["setting"] == "zones" and f1["parallel_reads"] == "off"
          and f1["forced"] is None and "error" not in normal,
          "a normal read: outcome normal, F1 never asked, the settings recorded", f1)
    check(report.outcome(normal) == "normal" and normal["_kinds"].count("draft") == 1,
          "... one main-read request, as with F1 off")
    chain = list(pipeline.main_read_chain())
    check(len(f1["calls"]) == 1 and f1["calls"][0]["n"] == 1 and f1["calls"][0]["once_per_model"] is False
          and f1["calls"][0]["sent"] == chain[:1] and f1["marker"] is False,
          "... its one main-read call recorded (the chain's first model answered); no fallback marker",
          (f1["calls"], f1["marker"]))

    busy = trial_run("t-busy", TRIAL_SET, {"draft": _raise(Busy)})
    f1 = busy["f1"]
    first = (f1["checks"] or [{}])[0]
    check(f1["outcome"] == "busy_zones" and len(f1["checks"]) == 1 and first.get("worthy") is True
          and first.get("busy") == first.get("sent") and first.get("sent", 0) > 0 and not first.get("forced"),
          "every main-read try busy: one fallback check, worthy, every sent try busy; outcome busy_zones", f1)
    check(f1["main_read"] == "zones" and str(f1["read_notice"]).startswith(pipeline.MAIN_READ_FAILED_NOTE)
          and sorted(busy.get("drafted_parts") or []) == ["Left Tail Lamp", "Rear Bumper"] and "error" not in busy,
          "... the list is the zone reads' finds, with the notice the surveyor sees", (f1, busy.get("drafted_parts")))
    check(f1["lane_stops"] == {} and busy["parts"]["found"] == 2,
          "... scored like any run (2 of the key's 3 parts); no lane stops on the local quota")
    calls = f1["calls"]
    check(len(chain) >= 2 and len(calls) == 2 and calls[0]["once_per_model"] is False
          and sorted(set(calls[0]["sent"])) == sorted(chain) and calls[1]["n"] == 2
          and calls[1]["once_per_model"] is True and calls[1]["sent"] == chain and calls[1]["skipped"] == 0
          and report.second_tries(busy) == [calls[1]],
          "... the calls recorded: the second try asked each model of the chain once, in order", (chain, calls))
    check(f1["marker"] is True and report.analyse(
              [{"file": "x", "rep": 1, "arm": "live", "runs": [busy]}], ["TEST CASE T"])["checks"]["S1"]["status"]
          == report.OK,
          "... the run log's row is marked as a zones-only list; the report's S1 sees no harm", f1["marker"])

    forced = trial_run("t-forced", TRIAL_SET + ["--force-main-read-fail", "both"])
    f1 = forced["f1"]
    first = (f1["checks"] or [{}])[0]
    check(f1["outcome"] == "busy_zones" and f1["injected"] == 2 and f1["forced"] == "both" and first.get("forced")
          and first.get("worthy") and first.get("sent") == 0 and "draft" not in forced["_kinds"]
          and forced["_kinds"].count("zone") >= 1,
          "forced both: both main-read calls fail in the harness, NOTHING sent for them; the zone reads are real",
          (f1, forced["_kinds"]))
    check(sorted(forced.get("drafted_parts") or []) == ["Left Tail Lamp", "Rear Bumper"]
          and report.forced(forced) and report.outcome(forced) == "busy_zones",
          "... the list is the zone reads' alone, counted in the forced arm")
    check(first.get("error") == "RuntimeError" and first.get("forced_tries") == len(chain)
          and not ((forced.get("accounting") or {}).get("draft") or {}).get("attempts"),
          "... in call_structured's own shape (C3 review L3: fallback_worthy needs a sent try): a timeout try per "
          "model, marked forced -- none in the benchmark's request counts", (first, forced.get("accounting")))
    check([(c["n"], c["injected"], c["sent"]) for c in f1["calls"]] == [(1, True, []), (2, True, [])]
          and f1["marker"] is True and report.second_tries(forced) == [],
          "... both calls recorded as failed in the harness (nothing sent); the run log's row marked",
          (f1["calls"], f1["marker"]))

    retry = trial_run("t-forced-first", TRIAL_SET + ["--force-main-read-fail", "first"])
    f1 = retry["f1"]
    check(f1["outcome"] == "busy_retry" and f1["injected"] == 1 and retry["_kinds"].count("draft") == 1
          and f1["main_read"] is None and "Boot Lid" in (retry.get("drafted_parts") or []),
          "forced first: F1's second try answers -- a normal read's list (busy_retry)",
          (f1, retry.get("drafted_parts")))
    check([(c["n"], c["injected"]) for c in f1["calls"]] == [(1, True), (2, False)]
          and f1["calls"][1]["once_per_model"] is True and f1["calls"][1]["sent"] == chain[:1]
          and f1["marker"] is False,
          "... the second try recorded (once per model, the first model answered); no fallback marker",
          (f1["calls"], f1["marker"]))

    again = trial_run("t-live-after", TRIAL_SET)
    check(again["f1"]["outcome"] == "normal" and again["f1"]["injected"] == 0 and again["f1"]["forced"] is None,
          "the next live run in the same process forces nothing (the arm is per call)", again["f1"])

    refused = trial_run("t-refused", TRIAL_SET, {"draft": _raise(Refused)})
    f1 = refused["f1"]
    first = (f1["checks"] or [{}])[0]
    check(f1["outcome"] == "failed_other" and first.get("worthy") is False and first.get("other") == first.get("sent")
          and "error" in refused and "zone" not in [k for k in refused["_kinds"][refused["_kinds"].index("draft"):]],
          "a refused request (400): not for F1 -- failed_other, as with F1 off, no zone read after it",
          (f1, refused["_kinds"]))
    check(len(f1["calls"]) == 1 and f1["marker"] is False, "... one main-read call, no fallback marker",
          (f1["calls"], f1["marker"]))


def wrapper_refusals() -> None:
    for label, extra, says in (
            ("F1 off", ["--set", "intake_read_mode=zones"], "F1 is not on"),
            ("B2 on", TRIAL_SET + ["--set", "intake_parallel_reads=on"], "B2 is on"),
            ("the forced arm in single mode", TRIAL_SET + ["--set", "intake_read_mode=single",
                                                           "--force-main-read-fail", "both"], "zone mode")):
        try:
            trial_run(f"t-refuse-{len(says)}", extra)
            check(False, f"refuses to run: {label}", "it ran")
        except SystemExit as exc:
            check(says in str(exc.code), f"refuses to run: {label}", exc.code)
        except AssertionError as exc:
            check(False, f"refuses to run: {label}", str(exc)[-300:])
    shared_prod = trial.settings_problem(type("S", (), {"intake_main_read_fallback": "zones",
                                                        "intake_parallel_reads": "off",
                                                        "gemini_quota_lane": "prod"})(), None, "shared")
    check(shared_prod and "staging lane only" in shared_prod,
          "refuses production's lane where the shared quota guard is on", shared_prod)
    try:
        trial.main(["--force-main-read-fail", "sometimes"])
        check(False, "--force-main-read-fail takes first or both only", "it ran")
    except SystemExit as exc:
        check(exc.code == 2, "--force-main-read-fail takes first or both only")
    code_refusals()


def code_refusals() -> None:
    """fallback_trial.code_problem: the trial runs only on app code with
    C3's fixes (the second try once per model, a skipped last model not
    blocking F1, the run log's marker)."""
    from types import SimpleNamespace

    from app.ai import runs, structured
    from app.intake import pipeline

    from app.ai import extraction

    A = bench._app()
    check(trial.code_problem(A) is None and getattr(structured.call_structured, "_bench_wrapped", False),
          "code_problem: this branch's app code has C3's fixes (seen under the benchmark's own wrapper)",
          trial.code_problem(A))
    real_call, real_draft = structured.call_structured, extraction.draft_report

    def old_call(*, purpose, system_instruction, input_parts, schema, parse, models, actor, max_tries=None):
        raise AssertionError("never called")

    def old_draft(photos, *, actor, deadline=None, max_tries=None):
        raise AssertionError("never called")
    problems = []
    try:
        for call, draft in ((bench._counting(old_call), real_draft), (real_call, old_draft)):
            structured.call_structured, extraction.draft_report = call, draft
            problems.append(trial.code_problem(A))
    finally:
        structured.call_structured, extraction.draft_report = real_call, real_draft
    check(all(p and "once_per_model" in p for p in problems),
          "code_problem: refuses a second try without once_per_model (call_structured, under the benchmark's "
          "wrapper too, or draft_report)", problems)
    old = SimpleNamespace(pipeline=SimpleNamespace(fallback_worthy=lambda exc, tries=None: False), runs=runs)
    problem = trial.code_problem(old)
    check(problem and "skipped last model" in problem,
          "code_problem: refuses a fallback_worthy that a skipped last model blocks", problem)
    wrapped = SimpleNamespace(pipeline=SimpleNamespace(fallback_worthy=pipeline.fallback_worthy), runs=runs)
    check(trial.code_problem(wrapped) is None and getattr(pipeline.fallback_worthy, "_c3_wrapped", False),
          "code_problem: probes the app's own fallback_worthy under the trial's recording wrapper")
    marker = runs.MAIN_READ_FALLBACK_CODE
    del runs.MAIN_READ_FALLBACK_CODE
    try:
        problem = trial.code_problem(A)
        try:
            trial_run("t-refuse-unfixed", TRIAL_SET)
            ran = "it ran"
        except SystemExit as exc:
            ran = exc.code
    finally:
        runs.MAIN_READ_FALLBACK_CODE = marker
    check(problem and "marker" in problem and "C3 run log marker" in str(ran),
          "code_problem: refuses app code without the run log's marker -- and main stops before any case",
          (problem, ran))


def wrapper_review() -> None:
    """The wrapper's fixes from the fresh-eyes review on the real pipeline:
    the result file's c3 record (H1), the round's cap (M3), a spent day of a
    model the staging lane never sends to (M1)."""
    from app.ai import allowance, quota_guard, structured
    from app.ai.keys import AiActor

    whole = trial_run("t-pinned", TRIAL_SET + ["--ref", ref_note(), "--round-cost", "1000"], whole=True)
    c3 = whole.get("c3") or {}
    run = (whole.get("runs") or [{}])[0]
    settings = c3.get("settings") or {}
    check(c3.get("code") == CODE_SHA and c3.get("harness") == HARNESS_SHA and len(str(c3.get("profile"))) == 12
          and settings.get("intake_main_read_fallback") == "zones" and settings.get("intake_parallel_reads") == "off"
          and report.pool_key(whole) is not None,
          "H1: the result file's c3 record -- the code's and harness's commit hashes from the --ref note, the "
          "detection profile's id and its values (F1 zones, B2 off): fallback_report can pool it", c3)
    check(c3.get("round_cost") == 1000 and c3.get("round_sent") == whole["_requests"] > 0
          and c3.get("round_refused") == 0 and c3.get("stopped") == 0 and report.outcome(run) == "normal",
          "M3: the round's own count is the requests really sent (the fake Gemini's), under its cap nothing "
          "refused or stopped", (c3, whole["_requests"]))
    full = whole["_requests"]

    loose = trial_run("t-unpinned", TRIAL_SET)
    check((loose["_c3"] or {}).get("code") is None and (loose["_c3"] or {}).get("round_cost") is None
          and report.pool_key({"git_ref": None, "c3": loose["_c3"]}) is None,
          "H1: a run with no --ref note has no hashes: fallback_report won't pool its file", loose["_c3"])

    cap = max(1, full // 2)
    cut = trial_run("t-capped", TRIAL_SET + ["--round-cost", str(cap)])
    c3, f1 = cut["_c3"] or {}, cut["f1"]
    check(trial.ROUND_CAP_TEXT in str(f1.get("stopped")) and report.outcome(cut) == "stopped"
          and c3.get("stopped") == 1 and c3.get("round_refused", 0) >= 1,
          f"M3: a cap of {cap} (the case sends {full}): the round's further tries refused at their slot, the "
          "case-run stopped -- left out of every number", (f1.get("stopped"), report.outcome(cut), c3))
    check(c3.get("round_sent") == cut["_requests"] == cap,
          "... nothing went out past the cap, not even a try in flight (each counted at its slot, before it is "
          "sent: review L1): the round's count is what the fake Gemini got", (c3, cut["_requests"]))

    two = trial_run("t-capped-two", TRIAL_SET + ["--round-cost", str(full), "--repeat", "2"], whole=True)
    runs = two.get("runs") or []
    c3 = two.get("c3") or {}
    second = runs[1] if len(runs) == 2 else {}
    check(len(runs) == 2 and report.outcome(runs[0]) == "normal" and second.get("report_id") is None
          and str(second.get("error", "")).startswith("stopped:") and report.outcome(second) == "stopped"
          and c3.get("round_sent") == two["_requests"] == full and c3.get("stopped") == 1,
          "M3: once the round has sent its cap no new case starts -- the next is a stopped stub, nothing sent "
          "for it", (len(runs), second, c3))

    fingerprint = structured.resolve_keys(AiActor.cli())[0].fingerprint
    from app.intake import pipeline

    chain = list(pipeline.main_read_chain())
    strong = next((m for m in chain if quota_guard.model_limit(m) is None), None)
    light = next((m for m in chain if quota_guard.model_limit(m) is not None), None)
    try:
        allowance.mark_spent(fingerprint, strong)
        spent = trial_run("t-strong-spent", TRIAL_SET)
        stops = spent["f1"]["lane_stops"]
        check(stops.get("no_limit_day", 0) >= 1 and "day_spent" not in stops and not report.quota_limited(spent)
              and report.outcome(spent) == "normal",
              f"M1: the strong model ({strong}, no known daily limit) spent for the day -- production's doing, the "
              "staging lane never sends to it: no_limit_day, the run NOT quota-limited", stops)
        allowance.forget(fingerprint, limits=True)
        allowance.mark_spent(fingerprint, light)
        lean = trial_run("t-light-spent", TRIAL_SET, {"draft": _raise(Busy)})
        stops = lean["f1"]["lane_stops"]
        check(stops.get("day_spent", 0) >= 1 and report.quota_limited(lean),
              f"M1: a light model ({light}) the trial depends on spent for the day: day_spent, the run "
              "quota-limited (left out of the verdict's numbers)", stops)
    finally:
        allowance.forget(fingerprint, limits=True)


# --------------------------------------------------- 3. the server runner

RUNNER_SRC = HERE / "bench" / "run_fallback_trial.sh"


def find_bash() -> str:
    override = os.environ.get("CARLINK_TEST_BASH")
    if override:
        return override
    if sys.platform == "win32":
        for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(candidate).exists():
                return candidate
    return shutil.which("bash") or "bash"


SHIMS = {
    "docker": r'''#!/usr/bin/env bash
echo "docker $*" >> "$MOCK_LOG"
case "$1" in
  ps) echo "${MOCK_RUNNING-carlink_staging_api}"; exit 0 ;;
  exec)
    if [ "$2" = -i ]; then
      cat > /dev/null
      n=$(( $(cat "$MOCK_QN" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$MOCK_QN"
      line=$(sed -n "${n}p" "$MOCK_QUOTA"); [ -n "$line" ] || line=$(tail -n 1 "$MOCK_QUOTA")
      printf '%s\n' "$line"; exit 0
    fi
    exit 0 ;;
esac
exit 0
''',
    # git -C STAGING_DIR: a fetch records the ref and the fetch's number;
    # FETCH_HEAD is then sha1("REF#N") -- a ref that moved between two
    # fetches would name another commit. A hash the checkout has
    # (MOCK_GIT_LOCAL) is sha1("local:REF"). MOCK_GIT_FAIL: every call fails.
    "git": r'''#!/usr/bin/env bash
echo "git $*" >> "$MOCK_LOG"
[ -z "$MOCK_GIT_FAIL" ] || exit 128
[ "$1" = -C ] && shift 2
last=${@: -1}
case "$1" in
  fetch)
    n=$(( $(cat "$MOCK_GITN" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$MOCK_GITN"
    printf '%s#%s' "$last" "$n" > "$MOCK_GITHEAD"; exit 0 ;;
  rev-parse)
    if [ "$last" = 'FETCH_HEAD^{commit}' ]; then
      sha1sum < "$MOCK_GITHEAD" | cut -c1-40; exit 0
    fi
    if [ -n "$MOCK_GIT_LOCAL" ]; then
      printf 'local:%s' "${last%^\{commit\}}" | sha1sum | cut -c1-40; exit 0
    fi
    exit 1 ;;
esac
exit 1
''',
    "flock": "#!/usr/bin/env bash\nexit 0\n",
    "id": '#!/usr/bin/env bash\necho "${MOCK_UID:-1000}"\n',
    "sleep": '#!/usr/bin/env bash\necho "sleep $*" >> "$MOCK_LOG"\n',
    "python3": r'''#!/usr/bin/env bash
args=()
for a in "$@"; do
    if [[ "$a" == /* ]] && [ -e "$a" ] && command -v cygpath >/dev/null 2>&1; then a=$(cygpath -m "$a"); fi
    args+=("$a")
done
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL="*"
exec "$MOCK_PY" "${args[@]}"
''',
}

FAKE_RUN_BENCH = r'''#!/usr/bin/env bash
# A fake run_bench.sh (it knows BENCH_SCRIPT=fallback_trial) case: fallback_trial) ;;
label=$1
n=$(( $(cat "$MOCK_RBN" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$MOCK_RBN"
echo "run_bench $* | script=$BENCH_SCRIPT lane=$BENCH_LANE container=$BENCH_CONTAINER harness=$BENCH_HARNESS_REF repo=$BENCH_REPO" >> "$MOCK_LOG"
mkdir -p "$BENCH_HOME/code/$label/apps/bot-service/scripts/bench" "$BENCH_HOME/out"
if [ -n "$MOCK_EVENTS_REFUSED" ]; then
  echo 'import sys; sys.exit("fallback_report: these files can not be pooled")' \
    > "$BENCH_HOME/code/$label/apps/bot-service/scripts/bench/fallback_report.py"
else
  echo "print($n * ${MOCK_EVENTS_PER_ROUND:-0})" > "$BENCH_HOME/code/$label/apps/bot-service/scripts/bench/fallback_report.py"
fi
if [ -n "$MOCK_RESULT" ]; then printf '%s\n' "$MOCK_RESULT"; else echo '{}'; fi > "$BENCH_HOME/out/$label.json"
[ "$n" != "${MOCK_RB_FAIL_AT:-0}" ] || exit 3
exit 0
'''

GO = json.dumps({"verdict": "go", "why": "", "totals": {"prod": 40, "staging": 10}})


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


# The git shim's hashes: .deployed's commit fetched first, the harness
# branch second (C3 review H1: each fetched once, at the start).
RUN_CODE = sha1("abc1234def#1")
RUN_HARNESS = sha1("feat/c3-fallback-trial#2")


def go(staging: int, prod: int = 40) -> str:
    return json.dumps({"verdict": "go", "why": "", "totals": {"prod": prod, "staging": staging}})


class Runner:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="runner-", dir=_tmp))
        self.bin = self.root / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        for name, text in SHIMS.items():
            path = self.bin / name
            path.write_bytes(text.encode("utf-8"))
            path.chmod(0o755)
        self.staging = self.root / "staging"
        self.staging.mkdir(exist_ok=True)
        (self.staging / ".deployed").write_text("commit=abc1234def\nprofile=0123456789ab\n", encoding="utf-8")
        self.fake = self.root / "run_bench.sh"
        self.fake.write_bytes(FAKE_RUN_BENCH.encode("utf-8"))
        self.old = self.root / "old_run_bench.sh"
        self.old.write_bytes(b"#!/usr/bin/env bash\necho 'a run_bench.sh from before C3'\n")
        # The runner as the server gets it (git stores LF; a Windows checkout
        # may hold CRLF).
        self.script = self.root / "run_fallback_trial.sh"
        self.script.write_bytes(RUNNER_SRC.read_bytes().replace(b"\r\n", b"\n"))
        self.bash = find_bash()
        self.n = 0

    def run(self, args: list[str], quota: list[str] | None = None, **env) -> tuple[int, str, list[str], Path]:
        self.n += 1
        home = self.root / f"home{self.n}"
        home.mkdir()
        state = self.root / f"state{self.n}"
        state.mkdir()
        (state / "quota").write_text("\n".join(quota if quota is not None else [GO]) + "\n", encoding="utf-8")
        e = dict(os.environ)
        e.update({
            "BENCH_HOME": home.as_posix(), "CARLINK_STAGING_DIR": self.staging.as_posix(),
            "C3_RUN_BENCH": self.fake.as_posix(), "MOCK_LOG": (state / "log").as_posix(),
            "MOCK_QN": (state / "qn").as_posix(), "MOCK_QUOTA": (state / "quota").as_posix(),
            "MOCK_RBN": (state / "rbn").as_posix(), "MOCK_PY": Path(sys.executable).as_posix(),
            "MOCK_GITN": (state / "gitn").as_posix(), "MOCK_GITHEAD": (state / "githead").as_posix(),
        })
        for name in ("BENCH_CONTAINER", "BENCH_LANE"):
            e.pop(name, None)
        e.update(env)
        if sys.platform == "win32":
            # Git bash: the shims' folder in front, as a bash path.
            e["C3_SHIM_BIN"] = self.bin.as_posix()
            cmd = [self.bash, "-c", 'PATH="$(cygpath -u "$C3_SHIM_BIN"):$PATH" exec bash "$0" "$@"',
                   self.script.as_posix()]
        else:
            e["PATH"] = f"{self.bin}{os.pathsep}{e.get('PATH', '')}"
            cmd = [self.bash, self.script.as_posix()]
        proc = subprocess.run(cmd + args, env=e, capture_output=True, text=True, timeout=120)
        log = (state / "log").read_text(encoding="utf-8").splitlines() if (state / "log").exists() else []
        return proc.returncode, proc.stdout + proc.stderr, log, home


def runner_checks() -> None:
    r = Runner()
    base = ["--harness-ref", "feat/c3-fallback-trial", "--window", "any", "--gap", "0"]
    for label, args, env, says in (
            ("without --harness-ref", ["--window", "any"], {}, "--harness-ref is required"),
            ("production's container", base, {"BENCH_CONTAINER": "carlink_api"}, "staging container"),
            ("production's lane", base, {"BENCH_LANE": "prod"}, "staging lane only"),
            ("as root", base, {"MOCK_UID": "0"}, "not root"),
            ("a run_bench.sh without fallback_trial", base, {"C3_RUN_BENCH": r.old.as_posix()},
             "has no BENCH_SCRIPT=fallback_trial"),
            ("a bad tag", base + ["--tag", "Bad Tag"], {}, "--tag"),
            ("a window across midnight", base[:2] + ["--window", "23-12"], {}, "--window"),
            ("no code ref and no deploy record", base, {"CARLINK_STAGING_DIR": (r.root / "nowhere").as_posix()},
             "no commit="),
            ("a stopped container", base, {"MOCK_RUNNING": ""}, "is not running"),
            ("no quota answer", base + ["--rounds", "1"], {"MOCK_QUOTA_EMPTY": "1"}, "couldn't read today's quota")):
        quota = [""] if env.pop("MOCK_QUOTA_EMPTY", None) else None
        code, out, log, _home = r.run(args, quota, **env)
        check(code != 0 and says in out and not [x for x in log if x.startswith("run_bench")],
              f"runner refuses {label}, before any round", (code, out[-400:]))

    code, out, log, _home = r.run(base + ["--dry-run", "--rounds", "5", "--forced-rounds", "2"])
    check(code == 0 and "would be: forced live forced live live; nothing run" in out
          and f"code abc1234def = {RUN_CODE}, harness feat/c3-fallback-trial = {RUN_HARNESS}" in out
          and not [x for x in log if x.startswith("run_bench")],
          "--dry-run: the checks, the code staging runs (.deployed) and the harness, each resolved to its "
          "commit hash; the evening's plan; no round", out[-600:])

    code, out, log, home = r.run(base + ["--rounds", "3", "--forced-rounds", "1"], [GO] * 7)
    rb = [x for x in log if x.startswith("run_bench")]
    labels = [x.split()[1] for x in rb]
    check(code == 0 and len(rb) == 3 and [lb.split("-")[1] for lb in labels] == ["forced", "live", "live"]
          and [lb.rsplit("-", 1)[1] for lb in labels] == ["1", "2", "3"] and len(set(labels)) == 3,
          "an evening: 3 rounds, the forced one first, each its own label", (code, rb, out[-500:]))
    check(all(f"{RUN_CODE} --set intake_main_read_fallback=zones --set intake_parallel_reads=off --round-cost 60"
              in x and f"script=fallback_trial lane=staging container=carlink_staging_api harness={RUN_HARNESS}"
              in x for x in rb)
          and "--force-main-read-fail both" in rb[0] and not [x for x in rb[1:] if "--force-main-read-fail" in x],
          "... every round F1 zones and B2 off on the deployed code, staging's container and lane, its cap "
          "(--round-cost 60); forced only where planned", rb)
    fetches = [i for i, x in enumerate(log) if x.startswith("git ") and " fetch " in x]
    check(len(fetches) == 2 and fetches[-1] < log.index(rb[0]) and "origin abc1234def" in log[fetches[0]]
          and "origin feat/c3-fallback-trial" in log[fetches[1]],
          "... (C3 review H1) both refs fetched ONCE, before the first round: every round runs the same two "
          "commit hashes, never a branch's name", [x for x in log if x.startswith("git ")])
    cleanups = [x for x in log if x.startswith("docker exec carlink_staging_api sh -c")]
    check(len(cleanups) == 3 and all(lb in c for lb, c in zip(labels, cleanups))
          and not [x for x in log if "carlink_api " in x + " "],
          "... each round's scratch folders removed in staging's container; production's never named", cleanups)
    kept = sorted(p.name for p in (home / "code").iterdir())
    check(kept == [labels[-1]] and f"code/{labels[-1]}/apps/bot-service/scripts/bench/fallback_report.py" in out,
          "... one code copy kept on the host (the last), and the report's command", kept)

    stop = json.dumps({"verdict": "stop", "why": "staging has sent 190 today; a round may take 40 (trial budget 200)",
                       "totals": {"prod": 40, "staging": 190}})
    code, out, log, _home = r.run(base + ["--rounds", "4"], [GO, GO, GO, stop])
    check(code == 0 and len([x for x in log if x.startswith("run_bench")]) == 1
          and "no round: staging has sent 190 today" in out,
          "the quota check stops the evening before a round it has no room for", out[-500:])

    code, out, log, _home = r.run(base + ["--rounds", "4"], [GO] * 9, MOCK_RB_FAIL_AT="2")
    check(code == 1 and len([x for x in log if x.startswith("run_bench")]) == 2
          and "run_bench.sh failed: the trial stops here" in out
          and len([x for x in log if x.startswith("docker exec carlink_staging_api sh -c")]) == 2,
          "a failed round stops the trial (exit 1), its scratch folders still removed", out[-500:])

    code, out, log, _home = r.run(base + ["--rounds", "5", "--target-events", "2"], [GO] * 11,
                                  MOCK_EVENTS_PER_ROUND="1")
    check(code == 0 and len([x for x in log if x.startswith("run_bench")]) == 2
          and "live busy events so far: 2 (target 2)" in out,
          "--target-events: stops once the live rounds hold enough busy events", out[-500:])

    code, out, log, _home = r.run(base + ["--rounds", "1", "--nights", "2"], [GO] * 5)
    check(code == 0 and len([x for x in log if x.startswith("run_bench")]) == 2
          and [x for x in log if x.startswith("sleep ")] and "evening 2: sleeping" in out,
          "--nights 2: the second evening after a sleep until the window opens", out[-500:])


def quota_costs(log: list[str]) -> list[int]:
    """The round size each quota check was asked to find room for (its
    docker exec's second number: python - BUDGET COST PROD_QUIET)."""
    out = []
    for line in log:
        parts = line.split()
        if line.startswith("docker exec -i") and "python" in parts and len(parts) > parts.index("python") + 3:
            out.append(int(parts[parts.index("python") + 3]))
    return out


def runner_review_checks() -> None:
    """The runner's fixes from the fresh-eyes review: the refs resolved once
    (H1), the round's cap passed on, the checks' room from the real counts,
    the stop when a round sent too much (M3), the events count refused."""
    r = Runner()
    base = ["--harness-ref", "feat/c3-fallback-trial", "--window", "any", "--gap", "0"]

    code, out, log, _home = r.run(base + ["--rounds", "1"], MOCK_GIT_FAIL="1")
    check(code != 0 and "couldn't resolve --code-ref 'abc1234def'" in out
          and not [x for x in log if x.startswith("run_bench") or x.startswith("docker exec")],
          "H1: a ref that can't be resolved to a commit stops the runner before any check or round", out[-400:])

    code, out, log, _home = r.run(base + ["--code-ref", "0123abcd", "--dry-run"], MOCK_GIT_LOCAL="1")
    fetched = [x for x in log if x.startswith("git ") and " fetch " in x]
    check(code == 0 and f"code 0123abcd = {sha1('local:0123abcd')}" in out
          and f"harness feat/c3-fallback-trial = {sha1('feat/c3-fallback-trial#1')}" in out
          and len(fetched) == 1 and "origin feat/c3-fallback-trial" in fetched[0],
          "H1: a commit hash the checkout has is taken as it is (its full hash), a branch is fetched",
          (out[-400:], fetched))

    code, out, _log, _home = r.run(base + ["--round-cost", "0", "--dry-run"])
    check(code != 0 and "--round-cost: 1 or more" in out, "--round-cost 0 is refused", out[-300:])

    code, out, log, _home = r.run(base + ["--rounds", "1", "--round-cost", "40"], [GO] * 3)
    rb = [x for x in log if x.startswith("run_bench")]
    check(code == 0 and len(rb) == 1 and "--round-cost 40" in rb[0] and quota_costs(log) == [40, 40, 40]
          and "a round at most 40" in out,
          "--round-cost 40: the round's cap passed on to fallback_trial.py, and the room the checks ask for",
          (rb, quota_costs(log)))

    # Staging's day count: 10, then 80 after round 1 (it sent 70, above the
    # cap of 60: in-flight tries), 100 after round 2, 110 after round 3.
    quota = [go(10), go(10), go(80), go(80), go(100), go(100), go(110)]
    code, out, log, _home = r.run(base + ["--rounds", "3"], quota,
                                  MOCK_RESULT=json.dumps({"c3": {"round_sent": 70, "stopped": 1}}))
    check(code == 0 and len([x for x in log if x.startswith("run_bench")]) == 3
          and quota_costs(log) == [60, 60, 60, 70, 70, 70, 70],
          "M3: once a round really sent 70 (staging's day count before and after it), the checks keep room for "
          "70 from then on -- never the estimate alone", quota_costs(log))
    check("it sent 70 request(s) by staging's day count (its own count, case-runs stopped by its cap: 70 1)" in out
          and "it sent 20 request(s)" in out,
          "... each round's real count logged, with the round's own count and its stopped case-runs", out[-900:])

    code, out, log, _home = r.run(base + ["--rounds", "3"], [go(10), go(10), go(140), go(140)],
                                  MOCK_RESULT=json.dumps({"c3": {"round_sent": 61, "stopped": 2}}))
    check(code == 1 and len([x for x in log if x.startswith("run_bench")]) == 1
          and "the round sent 130 requests by staging's day count (its own count: 61; other staging use counts "
              "too), more than twice --round-cost (60): the trial stops here" in out,
          "M3: a round that really sent more than twice its cap stops the trial (exit 1) -- the round's own count "
          "beside staging's, so other staging use shows (re-review R2-L2)", out[-500:])
    code, out, _log, _home = r.run(base + ["--rounds", "3"], [go(10), go(10), go(140), go(140)])
    check(code == 1 and "(its own count: ?; other staging use counts too)" in out,
          "... a result file without a c3 record: its own count shown as unknown", out[-400:])

    code, out, log, _home = r.run(base + ["--rounds", "2", "--target-events", "3"], [GO] * 5,
                                  MOCK_EVENTS_REFUSED="1")
    check(code == 0 and len([x for x in log if x.startswith("run_bench")]) == 2
          and "couldn't count the live busy events: fallback_report: these files can not be pooled" in out,
          "the report's refusal to count the busy events (files it won't pool) is logged, not taken as 0 silently",
          out[-500:])


# The runner's quota check: the Python it runs in staging's api container.
QUOTA_DRIVER = """import json, os, sys
from app.ai import quota_guard as q
counts = json.loads(os.environ["C3_TEST_COUNTS"])
q.day_counts = lambda api_key=None: counts
body = open(sys.argv[1], encoding="utf-8").read()
sys.argv = ["-"] + sys.argv[2:]
exec(compile(body, "quota_check", "exec"), {"__name__": "__main__"})
"""


def quota_body_checks() -> None:
    """C3 review L7: the runner's embedded quota check (quota_check's
    heredoc) run as the container runs it, on made-up day counts:
    quota_guard.day_counts replaced, nothing else."""
    text = RUNNER_SRC.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
    start = text.index("<<'PY' 2>/dev/null | tail -n 1\n") + len("<<'PY' 2>/dev/null | tail -n 1\n")
    body = text[start:text.index("\nPY\n", start)]
    folder = _tmp / "quota-body"
    (folder / "shared").mkdir(parents=True, exist_ok=True)
    (folder / "body.py").write_text(body, encoding="utf-8")
    (folder / "driver.py").write_text(QUOTA_DRIVER, encoding="utf-8")

    def ask(counts: dict, cost=60, budget=200, prod_quiet=250, lane="staging", chains=None) -> dict:
        env = dict(os.environ)
        for name in list(env):
            if name.startswith("GEMINI_") or name.startswith("INTAKE_"):
                env.pop(name)
        env.update({"GEMINI_QUOTA_LANE": lane, "GEMINI_SHARED_QUOTA_DIR": str(folder / "shared"),
                    "C3_TEST_COUNTS": json.dumps(counts), "PYTHONPATH": str(HERE.parent)})
        env.update(chains or {})
        proc = subprocess.run([sys.executable, str(folder / "driver.py"), str(folder / "body.py"), str(budget),
                               str(cost), str(prod_quiet)], cwd=str(HERE.parent), env=env, capture_output=True,
                              text=True, timeout=120)
        lines = [x for x in proc.stdout.splitlines() if x.strip()]
        try:
            return json.loads(lines[-1])
        except (IndexError, ValueError):
            return {"verdict": None, "why": (proc.stdout + proc.stderr)[-600:]}

    strong, lite = "gemini-3-flash-preview", "gemini-3.5-flash-lite"
    for label, counts, kw, verdict, says in (
            ("no requests yet today", {}, {}, "go", ""),
            ("staging has sent 150: 150 + 60 is over the trial budget of 200", {strong: {"staging": 150}}, {},
             "stop", "staging has sent 150 today; a round may take 60 (trial budget 200)"),
            ("production has sent 260: over production quiet (250)", {strong: {"prod": 260}}, {},
             "stop", "production has sent 260 today (the trial pauses at 250)"),
            ("production has sent 400: the staging lane's own stop", {strong: {"prod": 400}}, {},
             "stop", "the staging lane is stopped for today: production has sent 400"),
            ("the light model used 170: room 30 above production's 300, under a round's 60", {lite: {"prod": 170}},
             {}, "stop", "gemini-3.5-flash-lite has room for 30 more staging requests today"),
            ("the light model used 140: room 60, a whole round", {lite: {"prod": 140}}, {}, "go", ""),
            ("... but a round that may take 70 (the reserve after a costly round)", {lite: {"prod": 140}},
             {"cost": 70}, "stop", "gemini-3.5-flash-lite has room for 60 more staging requests today above "
                                   "production's reserve; a round may take 70"),
            ("the strong model's day used up: no known limit, never the staging lane's (M1)",
             {strong: {"prod": 240}}, {}, "go", ""),
            ("production's lane", {}, {"lane": "prod"}, "stop", "not in the staging lane")):
        got = ask(counts, **kw)
        check(got.get("verdict") == verdict and says in str(got.get("why")),
              f"the quota check (L7): {label} -> {verdict}", got)
    got = ask({strong: {"prod": 30, "staging": 5}, lite: {"prod": 10, "staging": 7}})
    check(got.get("totals") == {"prod": 40, "staging": 12},
          "... its totals: today's requests by lane, every model (the runner's real count of a round)", got)
    # Review L2 (seed/consistency): the sort's chain (the rescue sort's too)
    # and the linked check's chain are checked for room as well -- here the
    # main and zone chains don't hold the light model that is short.
    other = "gemini-3.1-flash-lite"
    narrow = {"GEMINI_MODEL_CHAIN": strong, "GEMINI_ZONE_CHAIN": other}
    for label, chains in (("the sort's chain", {**narrow, "GEMINI_TRIAGE_MODEL_CHAIN": lite,
                                                 "GEMINI_LINK_CHAIN": other}),
                          ("the linked check's chain", {**narrow, "GEMINI_TRIAGE_MODEL_CHAIN": other,
                                                         "GEMINI_LINK_CHAIN": lite})):
        got = ask({lite: {"prod": 170}}, chains=chains)
        check(got.get("verdict") == "stop" and "gemini-3.5-flash-lite has room for 30" in str(got.get("why")),
              f"the quota check (L2): a light model short of room on {label} alone -> stop", got)
    got = ask({lite: {"prod": 170}}, chains={**narrow, "GEMINI_TRIAGE_MODEL_CHAIN": other, "GEMINI_LINK_CHAIN": other})
    check(got.get("verdict") == "go", "... and on no chain of the run -> go", got)


def main() -> int:
    for name, fn in (("1. the report: outcomes and kinds", report_outcomes),
                     ("1b. the report: the pass rule's verdicts", report_verdicts),
                     ("1c. the report: the review's stricter rules (H1, Q0, S2, R2-H1)", report_review_rules),
                     ("2. the wrapper on the real pipeline (fake Gemini)", wrapper_runs),
                     ("2b. the wrapper's refusals", wrapper_refusals),
                     ("2c. the wrapper: the review's fixes (H1 record, M1, M3 cap)", wrapper_review),
                     ("3. the server runner (shims)", runner_checks),
                     ("3b. the server runner: the review's fixes (H1, M3)", runner_review_checks),
                     ("3c. the runner's quota check on made-up counts (L7)", quota_body_checks)):
        print(f"\n{name}")
        try:
            fn()
        except Exception as exc:
            FAILURES.append(f"{name}: crashed")
            print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for label in FAILURES:
        print(f"  FAIL {label}")
    shutil.rmtree(_tmp, ignore_errors=True)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
