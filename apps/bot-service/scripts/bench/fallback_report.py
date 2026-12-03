"""C3 (plans/2026-11-26-system-check SUMMARY C3, ai-and-code.md A4): what the
staging trial of F1 found -- settings.intake_main_read_fallback "zones", the
main read's fallback to the zone reads when Google is busy -- and its verdict
by the pass rule below, written BEFORE the trial's first round.

    python3 scripts/bench/fallback_report.py RESULT.json [RESULT.json ...] [--key KEY] [--names]
    python3 scripts/bench/fallback_report.py --events RESULT.json ...   # live busy events so far: a number

The files are scripts/bench/fallback_trial.py's results (benchmark_intake.py
result files whose runs carry an "f1" record), one round of the practice
cases each, from scripts/bench/run_fallback_trial.sh. A file without f1
records is left out, and said. --key scores every run's strict parts again on
one key first (as gate.py --key). Offline: reads JSON, imports no app code;
prints "case 1".. in the key's order (the names are plates) unless --names.

One verdict is for one version (C3 review H1): every file must carry the
same code and harness commit hashes (its "c3" record, and run_bench.sh's
--ref note "REF@SHA (harness REF@SHA)" saying the same) and the same
settings (the detection profile's id and values, the benchmark's
ai_settings; the arm's --force-main-read-fail is in neither). Files without
them, or that differ, are refused -- exit 2, saying which -- never pooled.

Each case-run is one of (outcome()):

  normal        the main read answered on its first call: F1 never acted
  busy_retry    the main read failed busy/timeout; F1's second try answered
                (the list is a normal read's)
  busy_zones    ... and failed again, or no time was left: the list is the
                zone reads' finds, every row "Check", with the notice
  busy_failed   ... and the zone reads found nothing: the run failed anyway
  failed_other  the main read failed for a reason F1 is not for (a refused
                key, a spent day, a 400, a bad answer): it fails with F1 off too
  failed        failed elsewhere (the sort, nothing to read, a crash)
  stopped       cut short, or never started, by the round's request cap
                (fallback_trial --round-cost; C3 review M3). Never simply
                dropped where it could flatter F1 (R2-H1, below): a live run
                stopped after F1 judged its failure busy counts in R1 as a
                busy event F1 did NOT make ready, a stopped forced run in
                Q0 as a run without a list; any other (no busy failure seen
                yet) is left out of every number below. All are counted (S2)

With B2 (intake_parallel_reads) off -- fallback_trial.py refuses to run
otherwise -- a run is the same with F1 off up to the main read's failure. So,
on the SAME live runs:

  failures with F1 off = busy_retry + busy_zones + busy_failed + failed_other + failed
  failures with F1 on  =                           busy_failed + failed_other + failed

A run on which the staging lane refused a light model, or a light model's
free day was used up, is quota-limited: counted, and left out of every
number below -- its weaker reads say nothing about F1. A skip of a model the
staging lane never sends to is not (C3 review M1): the lane's "no known
daily limit" ("no_limit") and a spent day of a model with no known limit
("no_limit_day": the strong model, whose day production may have used up in
the store both lanes share). (The C3 report's second finding, that a skipped
LAST model of the chain made a busy failure "not worthy", is fixed in the
app since; quota-limited runs are still left out, for their weaker reads,
and S1 still judges them.)

THE PASS RULE (written 4 Dec 2026, before any trial round; it may be made
stricter before the first round, never looser after it):

  R1  live: at least MIN_EVENTS live busy events (busy_*); F1 makes a ready
      case of at least RESCUE_SHARE of them (busy_retry + busy_zones); and
      failures with F1 on are fewer than with F1 off.
  Q1  forced arm, the zone reads' list alone: wrong sides per round (the
      cases together), mean, at most the higher of the baseline's and 2.5;
  Q2  ... extras per round, mean, at most the baseline's + 2  (Q1, Q2: the
      owner's gate, scripts/bench/gate.py, on its strict score);
  Q3  ... parts found per round, mean, at least FOUND_SHARE of the baseline's.
      Q1-Q3 need MIN_ROUNDS complete forced rounds (every case a zones-only
      list) and MIN_ROUNDS complete baseline rounds (live rounds in which
      every case read normally), none quota-limited.
  S1  no harm: F1 never acted on a live failure that wasn't busy or a
      timeout; no run ended ready with an empty list from the fallback;
      every run had F1 "zones" and B2 "off". Made stricter on 4 Dec 2026,
      still before any round, with C3's fixes (the bugs the trial's review
      found): every run's f1 record has C3's "calls" and "marker" (the
      app code had the fixes); F1's second try (a main-read call after the
      first, not one the forced arm failed) asked each model once
      (once_per_model, no model twice); every zones-only list's run log row
      is marked as one (runs.MAIN_READ_FALLBACK_CODE), and no other run is.

  Made stricter again on 4 Dec 2026 after the fresh-eyes review
  (review-c3.md), still before any round:
  H1  files of different code, harness or settings are never pooled, and a
      file without its hashes is refused (above) -- one verdict, one version;
  Q0  forced arm: of the forced runs (none quota-limited; a stopped one
      counts as a miss, R2-H1 below), at most MAX_FORCED_MISS end without
      a list from F1 (not busy_zones or busy_retry): those used to be
      dropped with their round, and Q1-Q3 judged on the rounds that
      survived (M2). A separate check, not an
      empty list scored in Q1-Q3: an empty list has no wrong sides or
      extras, so it would make Q1 and Q2 easier, not harder;
  S2  at most MAX_STOPPED_SHARE of the case-runs stopped by the round's cap
      (M3), else NOT PROVEN: the stopped are the costliest -- the busiest
      -- runs, so the rest could flatter F1. Skips of models staging never
      sends to no longer make a run quota-limited (M1, above): more runs
      are judged, none is let off a check.
  R1, Q0 and the stopped runs (the re-review's R2-H1, 4 Dec 2026, still
      before any round): a run the round's cap stopped is never simply
      dropped from R1 or Q0. The cap stops the costliest runs first, and a
      busy failure F1 can't rescue costs the most, so dropping them would
      flatter F1 (the re-review's probe turned a FAIL into a PASS). A live
      run stopped after a worthy fallback_worthy verdict counts as a busy
      event F1 did NOT make ready -- a failure with F1 on, as with it off
      -- and a stopped forced run as a Q0 miss: the worst case, since how
      they would have ended is unknown (quota-limited or not). Only a
      stopped run with no busy failure seen yet (a normal read cut short,
      a case never started) is left out, and S2 bounds those.

  PASS: every check passes. FAIL: a check fails on enough data. NOT PROVEN:
  a minimum isn't reached and nothing failed -- the switch stays off.
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _path in (str(HERE.parent), str(HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import benchmark_intake as bench  # noqa: E402
import gate  # noqa: E402

# The pass rule's numbers (the module docstring). Wrong sides and extras are
# gate.py's own (WRONG_SIDE_FLOOR, EXTRA_ALLOWANCE).
MIN_EVENTS = 5
RESCUE_SHARE = 0.5
FOUND_SHARE = 0.5
MIN_ROUNDS = 3
# The review's additions (the docstring's Q0 and S2).
MAX_FORCED_MISS = 0.1
MAX_STOPPED_SHARE = 0.1

BUSY = ("busy_retry", "busy_zones", "busy_failed")
RESCUED = ("busy_retry", "busy_zones")
OUTCOMES = ("normal",) + BUSY + ("failed_other", "failed", "stopped")
OK, FAIL, NOT_PROVEN = "ok", "FAIL", "not proven"

# The quota guard's reasons (app/ai/quota_guard.staging_stop and the shared
# folder's), as short kinds; a try skipped for a model's spent free day
# without one is "day_spent" (fallback_trial.f1_facts).
_LANE_WORDS = (
    ("no known daily limit", "no_limit"),
    ("staging has sent", "staging_day"),
    ("production has sent", "prod_day"),
    ("production keeps", "reserve"),
    ("per-minute window", "window"),
    ("shared quota folder", "folder"),
    ("C3 trial's round cap", "round_cap"),
)
# Skips that don't make a run quota-limited: of a model staging never sends
# to (no known daily limit: the lane's refusal, or its day spent by
# production -- the review's M1), and the round cap's (the run is "stopped"
# for that instead).
EXPECTED_STOPS = ("no_limit", "no_limit_day", "round_cap")


def lane_stop_kind(why: str) -> str:
    """A quota guard refusal's reason as a short kind."""
    text = str(why or "")
    return next((kind for words, kind in _LANE_WORDS if words in text), "other")


def f1_of(run: dict) -> dict:
    return run.get("f1") if isinstance(run.get("f1"), dict) else {}


_PINS = re.compile(r"\S+@([0-9a-f]{40})(?: \(harness \S+@([0-9a-f]{40})\))?")


def pins_of(note) -> tuple[str | None, str | None]:
    """(code, harness): the full commit hashes in run_bench.sh's --ref note,
    "REF@SHA" and, with BENCH_HARNESS_REF, " (harness REF@SHA)" (the harness
    is the code's own without one); (None, None) when it names none."""
    m = _PINS.fullmatch(str(note or "").strip())
    if not m:
        return None, None
    return m.group(1), m.group(2) or m.group(1)


class PoolError(ValueError):
    """Result files that may not be pooled into one verdict (the H1 rule)."""


def pool_key(doc: dict) -> dict | None:
    """What a result file must share with every other one pooled: the code's
    and harness's commit hashes (its c3 record, agreeing with its --ref
    note), the detection profile's id and values, the benchmark's
    ai_settings. None: the file has no hashes (or they disagree)."""
    c3 = doc.get("c3") if isinstance(doc.get("c3"), dict) else {}
    code, harness = c3.get("code"), c3.get("harness")
    if not code or not harness or pins_of(doc.get("git_ref")) != (code, harness):
        return None
    return {"code": code, "harness": harness, "profile": c3.get("profile"), "settings": c3.get("settings"),
            "ai_settings": doc.get("ai_settings")}


def _differ(keys: dict[str, dict]) -> str:
    """Says how the files' pool keys differ, field by field."""
    out = []
    for field in ("code", "harness", "profile", "settings", "ai_settings"):
        groups: dict[str, list[str]] = {}
        for name, key in keys.items():
            groups.setdefault(json.dumps(key.get(field), sort_keys=True, default=str), []).append(name)
        if len(groups) < 2:
            continue
        if field in ("settings", "ai_settings"):
            values = [json.loads(v) or {} for v in groups]
            names = sorted({k for v in values if isinstance(v, dict) for k in v
                            if len({json.dumps(w.get(k), sort_keys=True, default=str) for w in values
                                    if isinstance(w, dict)}) > 1})
            out.append(f"{field} differ ({', '.join(names[:8]) or 'their shape'}) between "
                       + " | ".join(", ".join(files) for files in groups.values()))
        else:
            out.append(f"{field}: " + "; ".join(f"{json.loads(v)} in {', '.join(files)}"
                                                for v, files in groups.items()))
    return "; ".join(out)


def stopped(run: dict) -> bool:
    """Cut short, or never started, by the round's request cap."""
    return bool(f1_of(run).get("stopped"))


def judged_busy(run: dict) -> bool:
    """fallback_worthy said yes on the run: its main read failed busy or
    timed out (a forced run's always does)."""
    return any(isinstance(c, dict) and c.get("worthy") for c in f1_of(run).get("checks") or [])


def outcome(run: dict) -> str:
    """One case-run's outcome (the module docstring), from its f1 record:
    each fallback_worthy verdict (pipeline._read_into asks once, when the
    main read's first call fails), the run's error, and whether the list
    came from the zone reads alone (ai_draft["main_read"])."""
    f1 = f1_of(run)
    if stopped(run):
        return "stopped"
    checks = [c for c in f1.get("checks") or [] if isinstance(c, dict)]
    failed = bool(run.get("error")) or "parts" not in run
    if not checks:
        return "failed" if failed else "normal"
    if not any(c.get("worthy") for c in checks):
        return "failed_other"
    if failed:
        return "busy_failed"
    return "busy_zones" if f1.get("main_read") else "busy_retry"


def second_tries(run: dict) -> list[dict]:
    """F1's second tries on the run (fallback_trial's "calls"): the main-read
    calls after the first that went to call_structured (not ones the forced
    arm failed in the harness)."""
    calls = f1_of(run).get("calls")
    return [c for c in calls if isinstance(c, dict) and not c.get("injected") and int(c.get("n") or 0) >= 2
            ] if isinstance(calls, list) else []


def forced(run: dict) -> bool:
    return bool(f1_of(run).get("forced"))


def quota_limited(run: dict) -> bool:
    stops = f1_of(run).get("lane_stops") or {}
    return any(n for kind, n in stops.items() if kind not in EXPECTED_STOPS)


def strict(run: dict) -> tuple[int, int, int]:
    """(found, wrong sides, extras): the strict parts score gate.py judges."""
    p = run["parts"]
    return p["found"], len(p["wrong_side"]), len(p["extra"])


def requests_sent(run: dict) -> int:
    """Gemini requests the run sent: every try but those never sent (a
    model skipped for its spent day or by the staging lane)."""
    total = 0
    for stage in (run.get("accounting") or {}).values():
        total += stage.get("attempts", 0) - (stage.get("outcomes") or {}).get("day_spent", 0)
    return total


def _rescore(runs: list[dict], key: dict) -> None:
    for run in runs:
        case = key.get(run.get("case"))
        if case is None or "parts" not in run:
            continue
        items = run.get("drafted_items") or []
        drafted = [p for p in run.get("drafted_parts") or [i.get("part") for i in items] if p]
        run["parts"] = bench.score_parts(case["parts"], drafted)


def load(paths: list[Path], key_path: Path | None = None) -> tuple[list[dict], list[str], list[str]]:
    """(rounds, case names in order, notes). A round is one file's runs of
    one repetition: {"file", "rep", "arm" (forced, live or mixed), "runs",
    "pin" (pool_key)}. Raises PoolError when the files may not be pooled
    (the H1 rule: a file without its hashes, or files that differ)."""
    key = None
    names: list[str] = []
    if key_path is not None:
        cases = json.loads(Path(key_path).read_text(encoding="utf-8"))["cases"]
        key = {c["name"]: c for c in cases}
        names = [c["name"] for c in cases]
    rounds, notes = [], []
    keys: dict[str, dict] = {}
    for path in paths:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        runs = doc.get("runs") or []
        if not runs or not all(isinstance(r.get("f1"), dict) for r in runs):
            notes.append(f"{Path(path).name}: no f1 records (not a fallback_trial.py result): left out")
            continue
        pin = pool_key(doc)
        if pin is None:
            raise PoolError(f"{Path(path).name} has no code and harness commit hashes, or its c3 record's don't "
                            f"agree with its --ref note: not a pinned round of run_fallback_trial.sh; refused")
        keys[Path(path).name] = pin
        if key is not None:
            _rescore(runs, key)
        for rep in sorted({int(r.get("rep") or 1) for r in runs}):
            mine = [r for r in runs if int(r.get("rep") or 1) == rep]
            arms = {"forced" if forced(r) else "live" for r in mine}
            rounds.append({"file": doc.get("label") or Path(path).stem, "rep": rep,
                           "arm": arms.pop() if len(arms) == 1 else "mixed", "runs": mine, "pin": pin})
        for r in runs:
            if r.get("case") not in names:
                names.append(r.get("case"))
    if len({json.dumps(k, sort_keys=True, default=str) for k in keys.values()}) > 1:
        raise PoolError("these files come from different code or settings and may not be pooled into one verdict: "
                        + _differ(keys))
    return rounds, names, notes


def _complete(rnd: dict, names: list[str], want: str) -> bool:
    """Every case once, each with outcome `want`, none quota-limited."""
    cases = sorted(str(r.get("case")) for r in rnd["runs"])
    return (cases == sorted(str(n) for n in names)
            and all(outcome(r) == want and not quota_limited(r) and "parts" in r for r in rnd["runs"]))


def _totals(rounds: list[dict]) -> dict:
    """{found, wrong_side, extra}: stats over the rounds of each round's sum."""
    sums = [[sum(strict(r)[i] for r in rnd["runs"]) for i in range(3)] for rnd in rounds]
    return {m: bench.stats([s[i] for s in sums]) for i, m in enumerate(("found", "wrong_side", "extra"))}


def _mean(values) -> float | None:
    vals = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(vals) / len(vals), 2) if vals else None


def analyse(rounds: list[dict], names: list[str]) -> dict:
    """Every number of the report and the verdict (the pass rule)."""
    runs = [r for rnd in rounds for r in rnd["runs"]]
    # Stopped by the round's cap (M3): left out of every number, counted.
    cut = [r for r in runs if stopped(r)]
    live = [r for r in runs if not forced(r) and not stopped(r)]
    forced_runs = [r for r in runs if forced(r) and not stopped(r)]
    live_ok = [r for r in live if not quota_limited(r)]
    # R2-H1: the cap stops the costliest runs first -- a busy failure F1
    # can't rescue costs the most -- so a stopped run is never simply
    # dropped from R1 or Q0. A live one stopped after a worthy verdict is a
    # busy event F1 did NOT make ready (a failure with F1 on, and off); a
    # stopped forced run is a Q0 miss. The worst case: how they would have
    # ended is unknown (quota-limited or not, they count).
    cut_busy = [r for r in cut if not forced(r) and judged_busy(r)]
    cut_forced = [r for r in cut if forced(r)]
    count = Counter(outcome(r) for r in live_ok)
    events = sum(count[o] for o in BUSY) + len(cut_busy)
    rescued = sum(count[o] for o in RESCUED)
    off_fail = events + count["failed_other"] + count["failed"]
    on_fail = count["busy_failed"] + count["failed_other"] + count["failed"] + len(cut_busy)

    base_rounds = [rnd for rnd in rounds if rnd["arm"] == "live" and _complete(rnd, names, "normal")]
    forced_rounds = [rnd for rnd in rounds if rnd["arm"] == "forced" and _complete(rnd, names, "busy_zones")]
    base, cand = _totals(base_rounds), _totals(forced_rounds)

    checks: dict[str, dict] = {}
    # Q0 (M2): the forced runs F1 made no list for count, not only the
    # rounds that survived them.
    # A stopped forced run counts as a miss (R2-H1).
    forced_ok = [r for r in forced_runs if not quota_limited(r)]
    forced_judged = forced_ok + cut_forced
    missed = [r for r in forced_ok if outcome(r) not in RESCUED] + cut_forced
    if not forced_judged:
        checks["Q0"] = {"status": NOT_PROVEN, "says": "no forced run (none but quota-limited ones)"}
    else:
        share = len(missed) / len(forced_judged)
        checks["Q0"] = {"status": OK if share <= MAX_FORCED_MISS else FAIL,
                        "says": f"F1 made no list on {len(missed)} of {len(forced_judged)} forced runs ({share:.0%}, "
                                f"rule <= {MAX_FORCED_MISS:.0%})"
                                + (f"; {len(cut_forced)} of them stopped by the round's cap, counted as without a "
                                   f"list" if cut_forced else "")}
    if events < MIN_EVENTS:
        checks["R1"] = {"status": NOT_PROVEN, "says": f"{events} live busy event(s), the rule needs {MIN_EVENTS}"}
    else:
        share = rescued / events
        good = share >= RESCUE_SHARE and on_fail < off_fail
        checks["R1"] = {"status": OK if good else FAIL,
                        "says": f"F1 made a ready case of {rescued} of {events} busy events ({share:.0%}, rule >= "
                                f"{RESCUE_SHARE:.0%}); failures {off_fail} with F1 off -> {on_fail} with it on"
                                + (f"; {len(cut_busy)} of the events stopped by the round's cap, counted as not "
                                   f"made ready" if cut_busy else "")}
    if len(forced_rounds) < MIN_ROUNDS or len(base_rounds) < MIN_ROUNDS:
        why = (f"{len(forced_rounds)} complete forced round(s) and {len(base_rounds)} complete baseline round(s); "
               f"the rule needs {MIN_ROUNDS} of each")
        for name in ("Q1", "Q2", "Q3"):
            checks[name] = {"status": NOT_PROVEN, "says": why}
    else:
        judged = {c["metric"]: c for c in gate.checks(base, cand)}
        for name, metric in (("Q1", "wrong_side"), ("Q2", "extra")):
            c = judged[metric]
            noise = f" -- {c['noise']}" if c["noise"] else ""
            checks[name] = {"status": OK if c["ok"] else FAIL, "says": c["says"] + noise}
        floor = round(FOUND_SHARE * base["found"]["mean"], 3)
        good = cand["found"]["mean"] >= floor
        checks["Q3"] = {"status": OK if good else FAIL,
                        "says": f"parts found {cand['found']['mean']:g} {'>=' if good else 'not >='} {floor:g} "
                                f"({FOUND_SHARE:.0%} of the baseline's {base['found']['mean']:g})"}
    harm = []
    for r in runs:
        for c in f1_of(r).get("checks") or []:
            if c.get("worthy") and not c.get("forced") and c.get("sent", 0) > c.get("busy", 0) + c.get("timeout", 0):
                harm.append("F1 acted on a failure that wasn't busy or a timeout")
    harm += ["a run ended ready with an empty list from the fallback" for r in runs
             if outcome(r) == "busy_zones" and not [p for p in r.get("drafted_parts") or [] if p]]
    harm += ["a run without F1 'zones' and B2 'off'" for r in runs
             if f1_of(r).get("setting") != "zones" or f1_of(r).get("parallel_reads") != "off"]
    # Made stricter on 4 Dec 2026, before any round (the docstring's S1).
    harm += ["a run recorded without C3's fixes (no calls or marker in its f1 record)" for r in runs
             if not isinstance(f1_of(r).get("calls"), list) or not isinstance(f1_of(r).get("marker"), bool)]
    for r in runs:
        for call in second_tries(r):
            if not call.get("once_per_model"):
                harm.append("F1's second try wasn't once per model")
            sent = [str(m) for m in call.get("sent") or []]
            if len(sent) != len(set(sent)):
                harm.append("F1's second try asked a model twice")
    harm += ["a zones-only list the run log doesn't mark as one" for r in runs
             if outcome(r) == "busy_zones" and f1_of(r).get("marker") is False]
    harm += ["a run the run log marks as a zones-only list whose list wasn't one" for r in runs
             if f1_of(r).get("marker") is True and outcome(r) not in ("busy_zones", "stopped")]
    checks["S1"] = ({"status": OK, "says": "no harm seen"} if not harm else
                    {"status": FAIL, "says": "; ".join(f"{n} x {why}" for why, n in Counter(harm).items())})
    # S2 (M3): the runs the round's cap stopped are the costliest ones.
    cut_share = len(cut) / len(runs) if runs else 0.0
    checks["S2"] = {"status": OK if cut_share <= MAX_STOPPED_SHARE else NOT_PROVEN,
                    "says": f"{len(cut)} of {len(runs)} case-runs stopped by the round's request cap "
                            f"({cut_share:.0%}, rule <= {MAX_STOPPED_SHARE:.0%})"}
    checks = {name: checks[name] for name in ("R1", "Q0", "Q1", "Q2", "Q3", "S1", "S2")}
    statuses = [c["status"] for c in checks.values()]
    verdict = "FAIL" if FAIL in statuses else "NOT PROVEN" if NOT_PROVEN in statuses else "PASS"

    by_hour: dict[str, list[int]] = {}
    for r in live_ok:
        hour = str(f1_of(r).get("at") or "")[11:13] or "??"
        cell = by_hour.setdefault(hour, [0, 0])
        cell[0] += 1
        cell[1] += outcome(r) in BUSY
    costs = {}
    for name in OUTCOMES:
        mine = [r for r in runs if outcome(r) == name and not quota_limited(r)]
        for arm, group in (("live", [r for r in mine if not forced(r)]), ("forced", [r for r in mine if forced(r)])):
            if group:
                costs[f"{name} ({arm})"] = {
                    "runs": len(group), "requests": _mean(requests_sent(r) for r in group),
                    "main_read_tries": _mean(((r.get("accounting") or {}).get("draft") or {}).get("attempts", 0)
                                             for r in group),
                    "read_s": _mean(r.get("read_seconds") for r in group)}
    return {
        "runs": len(runs), "live": len(live), "forced": len(forced_runs),
        "quota_limited": sum(1 for r in runs if quota_limited(r) and not stopped(r)),
        "stopped": len(cut), "stopped_live": sum(1 for r in cut if not forced(r)),
        "stopped_after_busy": len(cut_busy), "stopped_forced": len(cut_forced),
        "pin": next((rnd.get("pin") for rnd in rounds if rnd.get("pin")), None),
        "live_outcomes": dict(count), "forced_outcomes": dict(Counter(outcome(r) for r in forced_runs
                                                                       if not quota_limited(r))),
        "events": events, "rescued": rescued, "failures_off": off_fail, "failures_on": on_fail,
        "base_rounds": len(base_rounds), "forced_rounds": len(forced_rounds), "base": base, "cand": cand,
        "per_case": _per_case(runs, base_rounds, names),
        "by_hour": dict(sorted(by_hour.items())), "costs": costs,
        "notices": dict(Counter(str(f1_of(r).get("read_notice")) for r in runs if outcome(r) == "busy_zones")),
        "unread": dict(Counter(f"{u.get('zone')} ({u.get('why')})" for r in runs if outcome(r) in BUSY
                               for u in f1_of(r).get("zones_unread") or [])),
        "checks": checks, "verdict": verdict,
    }


def _means(group: list[dict]) -> list | None:
    return [_mean(strict(r)[i] for r in group) for i in range(3)] if group else None


def _per_case(runs: list[dict], base_rounds: list[dict], names: list[str]) -> list[dict]:
    """Per case: the normal reads' strict means (the baseline rounds' runs),
    the forced arm's, and each natural zones-only rescue's numbers."""
    out = []
    base_runs = [r for rnd in base_rounds for r in rnd["runs"]]
    for name in names:
        normal = [r for r in base_runs if r.get("case") == name]
        zones = [r for r in runs if r.get("case") == name and outcome(r) == "busy_zones" and not quota_limited(r)]
        out.append({"case": name, "normal": _means(normal), "normal_n": len(normal),
                    "forced": _means([r for r in zones if forced(r)]), "forced_n": sum(1 for r in zones if forced(r)),
                    "natural": [list(strict(r)) for r in zones if not forced(r)]})
    return out


def _triple(values) -> str:
    return "-" if values is None else " / ".join("-" if v is None else f"{v:g}" for v in values)


def lines(result: dict, show_names: bool = False) -> list[str]:
    out = [f"C3 F1 trial: {result['runs']} case-runs ({result['live']} live, {result['forced']} forced), "
           f"{result['quota_limited']} quota-limited (left out), {result['stopped']} stopped by the round's request "
           f"cap ({result['stopped_after_busy']} live after a busy failure: busy events F1 did not make ready; "
           f"{result['stopped_forced']} forced: runs without a list; "
           f"{result['stopped'] - result['stopped_after_busy'] - result['stopped_forced']} left out)"]
    pin = result.get("pin") or {}
    if pin:
        out.append(f"one version: code {str(pin.get('code'))[:12]}, harness {str(pin.get('harness'))[:12]}, "
                   f"detection profile {pin.get('profile')}")
    out.append("")
    out.append("live outcomes:   " + ", ".join(f"{o} {result['live_outcomes'].get(o, 0)}" for o in OUTCOMES))
    out.append("forced outcomes: " + ", ".join(f"{o} {result['forced_outcomes'].get(o, 0)}" for o in OUTCOMES))
    out.append(f"live busy events {result['events']}"
               + (f" ({result['stopped_after_busy']} stopped by the cap)" if result["stopped_after_busy"] else "")
               + f", made ready by F1 {result['rescued']}; "
               f"failures with F1 off {result['failures_off']} -> with F1 on {result['failures_on']}")
    out.append("")
    out.append(f"quality, strict score per round (found / wrong sides / extras), mean [min-max]: "
               f"baseline {result['base_rounds']} round(s), forced {result['forced_rounds']} round(s)")
    for label, totals in (("baseline (normal reads)", result["base"]), ("forced (zones-only lists)", result["cand"])):
        out.append(f"   {label:<26} " + " / ".join(bench._fmt(totals.get(m)) for m in ("found", "wrong_side", "extra")))
    out.append("per case (found / wrong sides / extras, means; natural = each live zones-only rescue):")
    for i, row in enumerate(result["per_case"], 1):
        name = row["case"] if show_names else f"case {i}"
        natural = "; ".join(_triple(v) for v in row["natural"]) or "-"
        out.append(f"   {name:<12} normal {_triple(row['normal'])} (n {row['normal_n']}) | forced "
                   f"{_triple(row['forced'])} (n {row['forced_n']}) | natural {natural}")
    out.append("")
    out.append("live runs and busy events by UTC hour: " + (", ".join(
        f"{h}h {n}/{b}" for h, (n, b) in result["by_hour"].items()) or "-") + "   (runs/busy)")
    out.append("cost per run (mean): requests sent, main-read tries, read seconds")
    for name, c in result["costs"].items():
        out.append(f"   {name:<24} n {c['runs']:<3} requests {c['requests']}  main-read tries {c['main_read_tries']}  "
                   f"read {c['read_s']} s")
    if result["notices"]:
        out.append("what the surveyor was shown on a zones-only list (read_notice):")
        out += [f"   x{n}: {text}" for text, n in result["notices"].items()]
    if result["unread"]:
        out.append("areas no zone read checked on busy runs: "
                   + ", ".join(f"{k} x{n}" for k, n in result["unread"].items()))
    out.append("")
    out.append(f"VERDICT (the rule written before the trial): {result['verdict']}"
               + (f" -- for code {pin.get('code')}, harness {pin.get('harness')}" if pin else ""))
    for name, c in result["checks"].items():
        out.append(f"   {name} {c['status']:<10} {c['says']}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="+", type=Path, help="fallback_trial.py result files (one round each)")
    ap.add_argument("--key", type=Path, help="score every run's strict parts again on this key first")
    ap.add_argument("--names", action="store_true", help="print the case names (plates) instead of case 1..")
    ap.add_argument("--events", action="store_true", help="print only the live busy events so far (a number)")
    args = ap.parse_args(argv)
    try:
        rounds, names, notes = load(args.files, args.key)
    except PoolError as refused:
        print(f"fallback_report: {refused}", file=sys.stderr)
        return 2
    result = analyse(rounds, names)
    if args.events:
        print(result["events"])
        return 0
    for note in notes:
        print(f"note: {note}")
    print("\n".join(lines(result, args.names)))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
