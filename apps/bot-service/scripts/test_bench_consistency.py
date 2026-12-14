"""Offline tests of the detection-consistency tooling:

  1. scripts/bench/consistency.py on made-up result files: parts found,
     each key part's hit rate (all / some / none), the steadiness (pairwise
     Jaccard of the damage list, without and with sides), side flips and
     undetermined sides, the extras that came back, suggestions real /
     wrong by source (and said plainly when a source or the suggestions
     aren't recorded), files pooled as one set (and other settings
     refused -- a seeded file and an unseeded one too), --key, the
     baseline's steadiness verdict, --json; every measure over the
     complete runs only (a case's scored runs beside a stopped case left
     out and warned about); a coarser "(side undetermined)" name matched
     with the sided part it stands for; and the PRIVACY rule: no case name
     (a plate), key folder, VIN, person's name or error text in the table
     or the JSON -- cases are "case N".
  2. scripts/bench/gate.py --steadiness: off by default (the gate as it
     was), on it fails a candidate whose list is less steady than the
     baseline's beyond the noise, and one with too few runs to tell.
  3. scripts/bench/run_bench.sh with shims for docker, git, flock, id and
     df: the staging lane by default, the call cap passed on
     (BENCH_MAX_CALLS), the C3 runner's day check before any code is
     fetched (no room: no run), its Python byte for byte the C3 runner's,
     --max-calls refused in the options, a harness without the cap
     refused, every container but staging's refused without
     --allow-prod-bench, the prod lane (cap only) and fallback_trial left
     as it was.
  4. scripts/benchmark_intake.py --max-calls on the real pipeline with a
     fake Gemini (scripts/test_c10_integration.py's): the requests sent
     counted -- never past the cap -- a case-run the cap cut short
     "stopped" (an error, out of the scores), no new case once the cap is
     reached, and nothing in the result file without the flag; the seed
     (GEMINI_SEED, env or --set) recorded in ai_settings. 4b: the cap
     reserved at the rate-limit slot -- parallel tries can't pass it, a
     failed slot gives its count back.

    python scripts/test_bench_consistency.py

Synthetic data only: no Gemini call, no real case, plate, chassis number
or key file; temporary folders.
"""
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _path in (str(ROOT), str(HERE), str(HERE / "bench")):
    if _path not in sys.path:
        sys.path.insert(0, _path)
for _name in ("BENCH_CASES", "BENCH_KEY", "BENCH_SORT_CACHE", "BENCH_REPORTS", "GEMINI_SHARED_QUOTA_DIR",
              "GEMINI_QUOTA_LANE"):
    os.environ.pop(_name, None)

import benchmark_intake as bi  # noqa: E402
import consistency  # noqa: E402
import gate  # noqa: E402

_tmp = Path(tempfile.mkdtemp(prefix="bench-consistency-test-"))
PASSED = [0]
FAILURES: list[str] = []


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(why)[:1500]}" if why != "" else ""))
    return bool(cond)


# --------------------------------------------------------- made-up results

# Two made-up cases, named the way real ones are (a plate), with key
# folders, a VIN and a person's name that must never reach the output.
CASE_A, CASE_B = "TEST PLATE QA1111", "TEST PLATE QB2222"
FOLDER_A, FOLDER_B = "qa1111_testcar_folder", "qb2222_testcar_folder"
SECRET_WORDS = ("QA1111", "QB2222", "qa1111", "qb2222", "TEST PLATE", "testcar_folder", "TESTVINQA",
                "Alpha Testperson", "photo_0042")
KEY = {
    CASE_A: [{"part": "Rear Bumper"}, {"part": "Left Tail Lamp"}, {"part": "Boot Lid"},
             {"part": "Rear Bumper Beam", "hidden": True}],
    CASE_B: [{"part": "Front Bumper"}, {"part": "Right Headlamp"}],
}


def key_doc(parts: dict | None = None) -> dict:
    parts = parts or KEY
    return {"cases": [
        {"name": name, "folder": FOLDER_A if name == CASE_A else FOLDER_B, "insured_name": "Alpha Testperson",
         "vehicle": {"plate_number": name.split()[-1], "vin": f"TESTVIN{name.split()[-1]}000"},
         "parts": parts[name]} for name in parts]}


def a_run(case: str, rep: int, drafted: list[str], sugg=None, links=None, error=None, key=None) -> dict:
    """One case-run as benchmark_intake.run_case stores it (the fields the
    tools read), scored on the made-up key."""
    if error:
        return {"case": case, "rep": rep, "report_id": None, "error": error}
    parts = (key or KEY)[case]
    run = {"case": case, "rep": rep, "drafted_parts": list(drafted),
           "drafted_items": [{"part": p} for p in drafted], "parts": bi.score_parts(parts, drafted),
           "sorted_photos": [{"n": 1, "file": "photo_0042.jpg"}]}
    if sugg is not None:
        run["suggestions"] = [dict(s) for s in sugg]
        bi.mark_truth(run["suggestions"], parts, run["parts"])
    if links is not None:
        run["link_suggestions"] = [dict(s) for s in links]
        bi.score_links(parts, drafted, [s.get("part") for s in run.get("suggestions") or []], run["link_suggestions"])
    return run


# Set A: three runs that disagree. Case A: the tail lamp flips side in run 2,
# the boot lid is found once, the beam never; Roof an extra twice. Case B:
# the same parts every run, the headlamp's side undetermined once.
SET_A = {
    1: {CASE_A: (["Rear Bumper", "Left Tail Lamp", "Roof"],
                 [{"part": "Boot Lid", "source": "zone"}, {"part": "Bonnet", "source": "zone"}], None),
        CASE_B: (["Front Bumper", "Right Headlamp"], None, None)},
    2: {CASE_A: (["Rear Bumper", "Right Tail Lamp", "Roof"], [{"part": "Boot Lid", "source": "sorter"}], None),
        CASE_B: (["Front Bumper", "Headlamp (side undetermined)"], None, None)},
    3: {CASE_A: (["Rear Bumper", "Left Tail Lamp", "Boot Lid"], [{"part": "Right Tail Lamp"}],
                 [{"part": "Rear Bumper Beam", "source": "link", "bucket": "strip_down"}]),
        CASE_B: (["Front Bumper", "Right Headlamp"], None, None)},
}


def set_runs(spec: dict, reps=None) -> list[dict]:
    return [a_run(case, rep, *spec[rep][case]) for rep in (reps or sorted(spec)) for case in spec[rep]]


def steady(a_parts: list[str], b_parts: list[str], reps: int = 3) -> list[dict]:
    return [a_run(c, rep, parts) for rep in range(1, reps + 1) for c, parts in ((CASE_A, a_parts), (CASE_B, b_parts))]


def saved(name: str, runs: list[dict], **doc) -> Path:
    path = _tmp / "results" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"label": name, "git_ref": doc.pop("git_ref", "feat/test@0000000"),
                                "models": {"model_chain": "fake-model"}, "runs": runs, **doc}), encoding="utf-8")
    return path


def run_main(args: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            code = consistency.main([str(a) for a in args])
        except SystemExit as exc:
            code = exc.code
    return code, buf.getvalue()


def leaks(text: str) -> list[str]:
    return [w for w in SECRET_WORDS if w.lower() in text.lower()]


def near(a, b, tol=0.002) -> bool:
    return a is not None and b is not None and abs(a - b) <= tol


# ------------------------------------------------- 1. consistency.py

def consistency_measures() -> None:
    res = consistency.build([saved("set-a", set_runs(SET_A))])
    t, a, b = res["set"]["total"], res["set"]["cases"]["case 1"], res["set"]["cases"]["case 2"]
    check(sorted(res["set"]["cases"]) == ["case 1", "case 2"] and res["baseline"] is None,
          "cases numbered case 1, case 2 in the sorted order of their names")
    check(t["runs"] == 3 and t["complete_runs"] == 3 and t["found"] == {"mean": 4, "min": 3, "max": 5, "n": 3}
          and t["extra"]["mean"] == 0.667 and (t["extra"]["min"], t["extra"]["max"]) == (0, 1)
          and t["wrong_side"]["mean"] == 0.333,
          "TOTAL: parts found 4 [3-5], extras 0.667 [0-1], wrong sides 0.333 [0-1] over the 3 complete runs", t)
    check(a["found"] == {"mean": 2, "min": 1, "max": 3, "n": 3} and a["extra"]["mean"] == 0.667,
          "per case: parts found 2 [1-3], extras 0.667", a["found"])
    hits = {p["part"]: (p["hits"], p["verdict"], p["wrong_side"]) for p in a["parts"]}
    check(hits == {"Rear Bumper": (3, "all", 0), "Left Tail Lamp": (2, "some", 1), "Boot Lid": (1, "some", 0),
                   "Rear Bumper Beam": (0, "none", 0)}
          and (a["parts_all"], a["parts_some"], a["parts_none"]) == (1, 2, 1),
          "per key part: found in all / some / no runs (as the strict score matched it; a wrong side shown)", hits)
    check((t["parts_all"], t["parts_some"], t["parts_none"], t["key_parts"]) == (3, 2, 1, 6)
          and near(t["part_hit_rate"], 0.667),
          "TOTAL: 3 key parts found in every run, 2 in some, 1 in none; mean hit rate 0.667", t)
    st = a["steadiness"]
    check(st["list"]["mean"] == 0.667 and (st["list"]["min"], st["list"]["max"]) == (0.5, 1.0)
          and st["sides"]["mean"] == 0.4 and (st["sides"]["min"], st["sides"]["max"]) == (0.2, 0.5),
          "steadiness of case 1: the list 0.667 [0.5-1], with sides 0.4 [0.2-0.5] (pairwise Jaccard)", st)
    check(b["steadiness"]["list"]["mean"] == 1.0 and near(b["steadiness"]["sides"]["mean"], 0.556),
          "... case 2: the same parts every run (1), its sides not (0.556)", b["steadiness"])
    tl = t["steadiness"]
    check(tl["list"]["mean"] == 0.833 and (tl["list"]["min"], tl["list"]["max"]) == (0.75, 1.0)
          and tl["list"]["n"] == 3 and near(tl["sides"]["max"], 0.75) and near(tl["sides"]["min"], 0.2665, 0.002),
          "TOTAL steadiness per pair of complete runs (the mean over the cases): 0.833 [0.75-1]", tl)
    check(a["side_flips"] == [{"part": "Tail Lamp", "left": 2, "right": 1, "undetermined": 0, "flip_pairs": 2}]
          and t["side_flip_parts"] == 1 and t["side_flip_pairs"] == 2,
          "side flips: Tail Lamp Left in 2 runs, Right in 1 -- 2 pairs of runs", a["side_flips"])
    check(b["side_flips"] == [] and b["side_unsure"] == [{"part": "Headlamp", "left": 0, "right": 2,
                                                          "undetermined": 1, "flip_pairs": 0}]
          and t["side_unsure_parts"] == 1,
          "... a side undetermined in one run and placed in the others: unsure, not a flip", b["side_unsure"])
    both = consistency.side_flips([{"drafted_parts": ["Left Headlamp", "Right Headlamp"]},
                                   {"drafted_parts": ["Left Headlamp"]}])
    check(both == ([], []), "a part on both sides in one run and on one in another is a part missed, not a flip", both)
    check(a["extras_seen"] == [{"part": "Roof", "runs": 2}], "the extras that came back: Roof in 2 of 3 runs",
          a["extras_seen"])
    s = t["suggestions"]
    check(s["recorded"] == "detail" and (s["n"], s["real"], s["wrong"], s["unmarked"]) == (5, 3, 2, 0)
          and s["precision"] == 0.6 and s["source_recorded"] == 4,
          "suggestions (contract 9 rows and the linked parts): 5, real 3, wrong 2, precision 0.6; 4 with a source", s)
    check(s["by_source"] == {
        "link": {"n": 1, "real": 1, "wrong": 0, "unmarked": 0, "precision": 1.0},
        "sorter": {"n": 1, "real": 1, "wrong": 0, "unmarked": 0, "precision": 1.0},
        "zone": {"n": 2, "real": 1, "wrong": 1, "unmarked": 0, "precision": 0.5},
        consistency.NO_SOURCE: {"n": 1, "real": 0, "wrong": 1, "unmarked": 0, "precision": 0.0}},
          "... the precision of each source; a row without one under '(source not recorded)'", s["by_source"])
    check(b["suggestions"] == {"recorded": "none"}, "a case whose runs keep no suggestions: not recorded",
          b["suggestions"])
    lines = "\n".join(consistency.report_lines(res))
    check("source recorded on 4 of 5" in lines and "zone 2: real 1, wrong 1 (precision 0.5)" in lines
          and "Tail Lamp (Left in 2, Right in 1 run(s))" in lines and "Roof in 2 of 3 run(s)" in lines
          and re.search(r"Rear Bumper Beam +0/3 none", lines) is not None,
          "the table: sources, flips, extras and each key part's runs", lines[-1500:])


def consistency_recording() -> None:
    no_source = [a_run(CASE_A, 1, ["Rear Bumper"], [{"part": "Boot Lid"}, {"part": "Roof"}])]
    res = consistency.build([saved("no-source", no_source)])
    s = res["set"]["total"]["suggestions"]
    line = consistency._sources_line(s)
    check(s["source_recorded"] == 0 and "does not record which source made a suggestion (0 of 2 rows)" in line,
          "suggestion rows with no source: said plainly, nothing guessed", line)
    listed = bi.score_parts(KEY[CASE_A], ["Rear Bumper"])
    # The second look as a file from before the rows keeps it: names only
    # (Boot Lid real, Bonnet extra, Right Tail Lamp the wrong side).
    looked = ["Boot Lid", "Bonnet", "Right Tail Lamp"]
    old = [{"case": CASE_A, "drafted_parts": ["Rear Bumper"], "parts": listed,
            "second_look": {"suggested": looked},
            "parts_with_second_look": bi.score_second_look(KEY[CASE_A], listed, ["Rear Bumper"], looked)}]
    path = _tmp / "results" / "old-format.json"
    path.write_text(json.dumps({"results": old, "totals": {}}), encoding="utf-8")
    s = consistency.build([path])["set"]["total"]["suggestions"]
    check(s["recorded"] == "counts" and (s["n"], s["real"], s["wrong"]) == (3, 1, 2) and s["by_source"] == {}
          and "second look's counts only" in consistency._sources_line(s),
          "a file from before the rows (the old {results} format too): the second look's counts, no source", s)
    bare = consistency.build([saved("bare", [a_run(CASE_A, 1, ["Rear Bumper"])])])
    s = bare["set"]["total"]["suggestions"]
    check(s == {"recorded": "none"} and "not recorded in these results" in consistency._sources_line(s),
          "no suggestions recorded at all: 'not recorded', no zeros made up", s)
    one = consistency.build([saved("one-run", steady(["Rear Bumper"], ["Front Bumper"], reps=1))])
    check(one["set"]["total"]["steadiness"] == {"list": None, "sides": None}
          and one["set"]["cases"]["case 1"]["steadiness"]["list"] is None,
          "one run: no pair, no steadiness (shown '-', not 1)", one["set"]["total"]["steadiness"])


def consistency_files() -> None:
    whole = consistency.build([saved("whole", set_runs(SET_A))])
    first = saved("round-1", set_runs(SET_A, [1]))
    rest = saved("round-2", [dict(r, rep=r["rep"] - 1) for r in set_runs(SET_A, [2, 3])])
    pooled = consistency.build([first, rest])
    check(pooled["set"]["total"] == whole["set"]["total"] and pooled["set"]["cases"] == whole["set"]["cases"]
          and pooled["set"]["files"] == 2,
          "a set from 2 files (a round, then 2 more) pools as join_runs does: the same measures as one file")
    other = saved("other-ref", set_runs(SET_A, [1]), git_ref="feat/other@1111111")
    code, out = run_main([first, other])
    check(code not in (0, None) and "another arm" in str(code) + out,
          "files of different settings (git ref) refused as one set", (code, out[-300:]))
    code, out = run_main([first, other, "--force"])
    check(code == 0 and "2 run(s) of 2 case(s) from 2 file(s)" in out, "... unless --force", out[:400])
    # Review M1: benchmark_intake records GEMINI_SEED in ai_settings while it
    # is on (env or --set); a seeded file is another arm than an unseeded one.
    plain_settings = {"model_chain": "fake-model", "read_mode": "single"}
    unseeded = saved("unseeded", set_runs(SET_A, [1]), ai_settings=plain_settings)
    seeded = saved("seeded", [dict(r, rep=2) for r in set_runs(SET_A, [1])],
                   ai_settings={**plain_settings, "gemini_seed": "photos"})
    code, out = run_main([unseeded, seeded])
    check(code not in (0, None) and "another arm" in str(code) and "ai_settings" in str(code),
          "M1: a seeded file and an unseeded one (ai_settings differ by gemini_seed alone) refused as one set",
          (code, out[-300:]))
    code, out = run_main([unseeded, seeded, "--force"])
    check(code == 0 and "2 run(s) of 2 case(s) from 2 file(s)" in out, "M1: ... unless --force", out[:400])
    docs = [(p.name, json.loads(p.read_text(encoding="utf-8"))) for p in (unseeded, seeded)]
    try:
        consistency.join_runs.join(docs)
        refused = None
    except ValueError as exc:
        refused = str(exc)
    check(refused is not None and "ai_settings" in refused and len(consistency.join_runs.join(docs, force=True)["runs"]) == 4,
          "M1: join_runs.py the same: refused (ai_settings differ), joined with --force", refused)
    other_seed = saved("seeded-7", [dict(r, rep=2) for r in set_runs(SET_A, [1])],
                       ai_settings={**plain_settings, "gemini_seed": "7"})
    code, out = run_main([seeded, other_seed])
    check(code not in (0, None) and "another arm" in str(code), "M1: two different seeds: refused too", code)
    code, out = run_main([seeded, saved("seeded-again", set_runs(SET_A, [2, 3]),
                                        ai_settings={**plain_settings, "gemini_seed": "photos"})])
    check(code == 0, "M1: the same seed in both files: pooled", out[-300:])

    short = {CASE_A: KEY[CASE_A][:3], CASE_B: KEY[CASE_B]}
    old_key = saved("old-key", [a_run(c, rep, parts, key=short) for rep in (1, 2, 3)
                                for c, parts in ((CASE_A, ["Rear Bumper"]), (CASE_B, ["Front Bumper"]))])
    mixed = consistency.build([old_key], [saved("steady-base", steady(["Rear Bumper"], ["Front Bumper"]))])
    check(any("case 1: runs scored on keys of a different size (3, 4 key parts)" in p for p in mixed["problems"]),
          "a set and a baseline scored on keys of a different size: a warning to give --key", mixed["problems"])
    key_path = _tmp / "results" / "made-up-answers.json"
    key_path.write_text(json.dumps(key_doc()), encoding="utf-8")
    again = consistency.build([old_key], [saved("steady-base", steady(["Rear Bumper"], ["Front Bumper"]))],
                              consistency.load_key(key_path))
    parts = [p["part"] for p in again["set"]["cases"]["case 1"]["parts"]]
    check(not again["problems"] and parts == [p["part"] for p in KEY[CASE_A]]
          and again["set"]["cases"]["case 1"]["parts_none"] == 3,
          "--key: every run scored again on one key, its parts in the key's order", (again["problems"], parts))

    out_json = _tmp / "results" / "summary.json"
    code, out = run_main([saved("whole", set_runs(SET_A)), "--json", out_json])
    data = json.loads(out_json.read_text(encoding="utf-8"))
    check(code == 0 and data["kind"] == "consistency" and data["set"]["total"]["steadiness"]["list"]["mean"] == 0.833
          and "JSON summary" in out, "--json writes the same summary as JSON", out[-200:])
    code, out = run_main([saved("whole", set_runs(SET_A)), "--json", "-"])
    check(code == 0 and json.loads(out)["set"]["total"]["found"]["mean"] == 4, "--json - prints the JSON alone")
    code, out = run_main([saved("whole", set_runs(SET_A)), "--json", _tmp / "results" / "whole.json"])
    check(code not in (0, None) and "must be a new file" in str(code), "--json never writes over an input", code)
    proc = subprocess.run([sys.executable, str(HERE / "bench" / "consistency.py"), "--help"], capture_output=True,
                          text=True, cwd=str(ROOT), timeout=120)
    check(proc.returncode == 0 and "--baseline" in proc.stdout, "consistency.py --help", proc.stderr[-300:])


def consistency_baseline() -> None:
    v = consistency.steadiness_verdict
    base = {"mean": 0.9, "min": 0.85, "max": 0.95, "n": 3}
    check(v(base, {"mean": 0.88, "min": 0.8, "max": 0.9, "n": 3}) == ("inside noise", True)
          and v(base, {"mean": 0.7, "min": 0.6, "max": 0.8, "n": 3})[1] is False
          and v(base, {"mean": 0.7, "min": 0.6, "max": 0.8, "n": 3})[0].startswith("DOWN (worse)")
          and v(base, {"mean": 0.98, "min": 0.96, "max": 1.0, "n": 3}) == ("UP (better)", True),
          "the steadiness verdict: overlapping ranges inside noise; wholly below DOWN (not ok); wholly above UP")
    check(v(None, base)[1] is False and "missing in the baseline" in v(None, base)[0]
          and v(base, {"mean": 0.9, "min": 0.9, "max": 0.9, "n": 1})[1] is False
          and "noise unknown" in v(base, {"mean": 0.9, "min": 0.9, "max": 0.9, "n": 1})[0],
          "... missing, or one pair a side (the noise unknown): not ok")
    res = consistency.build([saved("whole", set_runs(SET_A))],
                            [saved("steady-base", steady(["Rear Bumper"], ["Front Bumper", "Right Headlamp"]))])
    checks = {c["label"]: c for c in res["steadiness_vs_baseline"]}
    check(checks["steadiness, list"]["ok"] and checks["steadiness, list"]["noise"] == "inside noise"
          and not checks["steadiness, with sides"]["ok"]
          and checks["steadiness, with sides"]["noise"].startswith("DOWN (worse)"),
          "against a steady baseline: the list inside noise, with sides DOWN (worse)", res["steadiness_vs_baseline"])
    lines = "\n".join(consistency.report_lines(res))
    total_head = next((x for x in lines.splitlines() if x.startswith("TOTAL")), "")
    check("baseline: steady-base" in lines and "steadiness, with sides against the baseline: DOWN (worse)" in lines
          and total_head.split() == ["TOTAL", "this", "set", "baseline"],
          "the table shows the baseline beside the set, and the verdict", lines[:1200])


def consistency_privacy() -> None:
    runs = set_runs(SET_A) + [a_run(CASE_A, 4, [], error=f"FileNotFoundError: /tmp/bench/cases/{FOLDER_A}/photo_0042.jpg"),
                              a_run(CASE_B, 4, ["Front Bumper", "Right Headlamp"])]
    key_path = _tmp / "results" / "made-up-answers.json"
    key_path.write_text(json.dumps(key_doc()), encoding="utf-8")
    cand, base = saved("private-a", runs), saved("private-b", steady(["Rear Bumper"], ["Front Bumper"]))
    out_json = _tmp / "results" / "private-summary.json"
    code, out = run_main([cand, "--baseline", base, "--key", key_path, "--json", out_json])
    text = out + out_json.read_text(encoding="utf-8")
    check(code == 0 and not leaks(text),
          "PRIVACY: no case name (plate), key folder, VIN, person's name, photo file or error text in the table "
          "or the JSON", leaks(text))
    check(consistency.PRIVACY_NOTE in out and out.count(consistency.PRIVACY_NOTE) == 1
          and "case 1" in out and "case 2" in out,
          "... the one-line note says the cases are numbered instead, and they are", out[:600])
    check("1 errored case-run(s)" in out and "3/1" in out,
          "... an errored run is counted (scored/errored), its error text never printed", out[:800])
    for args in ([cand, "--json", "-"], [cand, "--baseline", base]):
        code, out = run_main(args)
        check(code == 0 and not leaks(out), f"PRIVACY: nothing private with {' '.join(map(str, args[1:2])) or 'no flag'}",
              leaks(out))


def consistency_complete_runs() -> None:
    """Review M2 (the reviewer's scenario): 3 runs of 2 cases; the call cap
    stops case 2 in runs 2 and 3, so only run 1 is complete. Every measure
    -- found, the hit rate, all / some / none, side flips, suggestions --
    over run 1 alone; case 1's runs 2 and 3 left out and said."""
    runs = [a_run(CASE_A, 1, ["Rear Bumper", "Left Tail Lamp"], [{"part": "Boot Lid", "source": "zone"}]),
            a_run(CASE_B, 1, ["Front Bumper", "Right Headlamp"]),
            a_run(CASE_A, 2, ["Rear Bumper", "Right Tail Lamp"]),
            a_run(CASE_B, 2, [], error="stopped: the run's call cap (--max-calls) (40 sent) before this case started"),
            a_run(CASE_A, 3, ["Rear Bumper", "Boot Lid"], [{"part": "Bonnet", "source": "zone"}]),
            a_run(CASE_B, 3, [], error="stopped: the run's call cap (--max-calls) (40 sent) before this case started")]
    res = consistency.build([saved("capped-set", runs)])
    t, a, b = res["set"]["total"], res["set"]["cases"]["case 1"], res["set"]["cases"]["case 2"]
    check(t["complete_runs"] == 1 and t["found"]["mean"] == 4 and t["case_runs_left_out"] == 2,
          "M2: one complete run (run 1): TOTAL parts found 4, case 1's 2 other scored runs left out", t)
    check((t["parts_all"], t["parts_some"], t["parts_none"], t["key_parts"]) == (4, 0, 2, 6)
          and near(t["part_hit_rate"], 0.667),
          "M2: TOTAL all / some / none 4/0/2 and hit rate 0.667 over that run -- the same 4 parts as 'found', "
          "never 3/2/1 from case 1's runs that have no case 2 beside them", t)
    check((a["runs"], a["errors"], a["left_out"]) == (1, 0, 2) and (b["runs"], b["errors"], b["left_out"]) == (1, 2, 0)
          and a["found"]["n"] == 1,
          "M2: per case too -- case 1 counted on 1 run (2 left out), case 2 on 1 (2 errored)", (a, b))
    check(t["side_flip_parts"] == 0 and a["side_flips"] == [],
          "M2: side flips over complete runs only (the Right Tail Lamp of run 2 is left out)", a["side_flips"])
    s = t["suggestions"]
    check(s["recorded"] == "detail" and (s["n"], s["real"], s["wrong"]) == (1, 1, 0),
          "M2: suggestions over complete runs only (run 3's Bonnet left out)", s)
    check(any(p.startswith("case 1: 2 scored run(s) of the set left out of every measure") for p in res["problems"]),
          "M2: a warning names the case with scored runs left out", res["problems"])
    lines = "\n".join(consistency.report_lines(res))
    check("WARNING case 1: 2 scored run(s)" in lines and "scored runs left out (not complete)" in lines
          and not leaks(lines),
          "M2: the table shows the warning and the left-out count (and still no case name)", lines[:1500])
    whole = consistency.build([saved("whole-again", set_runs(SET_A))])
    check(whole["set"]["total"]["case_runs_left_out"] == 0 and not whole["problems"]
          and "scored runs left out" not in "\n".join(consistency.report_lines(whole)),
          "M2: every run complete: nothing left out, no warning, no extra row")

    coarse = consistency.side_flips([{"drafted_parts": ["Left Front Door", "Rear Bumper"]},
                                     {"drafted_parts": ["Door (side undetermined)", "Rear Bumper"]},
                                     {"drafted_parts": ["Left Front Door"]}])
    check(coarse == ([], [{"part": "Front Door", "left": 2, "right": 0, "undetermined": 1, "flip_pairs": 0}]),
          "L6: 'Door (side undetermined)' counts for 'Left Front Door' (the strict score's covers): undetermined in "
          "some runs, placed in others", coarse)
    alone = consistency.side_flips([{"drafted_parts": ["Door (side undetermined)"]}, {"drafted_parts": ["Bonnet"]}])
    check(alone == ([], []), "L6: an undetermined name that stands for no placed part: no row", alone)
    run = a_run(CASE_A, 1, ["Rear Bumper", "Door (side undetermined)"])
    res = consistency.build([saved("coarse", [run, a_run(CASE_A, 2, ["Rear Bumper", "Left Rear Door"])])])
    unsure = res["set"]["cases"]["case 1"]["side_unsure"]
    check(res["set"]["total"]["side_unsure_parts"] == 1 and [u["part"] for u in unsure] == ["Rear Door"],
          "L6: ... and the case and the TOTAL count it", unsure)


# ------------------------------------------------- 2. gate.py --steadiness

def gate_runs(name: str, runs: list[dict]) -> Path:
    return saved(name, runs)


def run_gate(args: list) -> tuple[int, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = gate.main([str(a) for a in args])
    return code, buf.getvalue()


def gate_steadiness() -> None:
    base = gate_runs("g-base", steady(["Rear Bumper"], ["Front Bumper", "Right Headlamp"]))
    shaky = gate_runs("g-shaky", set_runs(SET_A))
    calm = gate_runs("g-calm", steady(["Rear Bumper", "Left Tail Lamp"], ["Front Bumper", "Right Headlamp"]))
    code, out = run_gate([base, shaky])
    check(code == 0 and "steadiness" not in out and out.count("PASS") == 2,
          "gate without --steadiness: as before -- the shaky candidate passes on found / sides / extras", out[-600:])
    code, out = run_gate([base, shaky, "--steadiness"])
    check(code == 1 and "FAIL steadiness, with sides" in out and "DOWN (worse)" in out
          and "ok   steadiness, list" in out,
          "--steadiness: the shaky candidate FAILS -- with sides below the baseline beyond the noise", out[-900:])
    code, out = run_gate([base, calm, "--steadiness"])
    check(code == 0 and "ok   steadiness, list" in out and "ok   steadiness, with sides" in out,
          "--steadiness: a candidate as steady as the baseline passes", out[-600:])
    two = gate_runs("g-two", steady(["Rear Bumper", "Left Tail Lamp"], ["Front Bumper", "Right Headlamp"], reps=2))
    code, out = run_gate([base, two, "--steadiness"])
    check(code == 1 and "noise unknown" in out,
          "--steadiness: 2 complete runs (one pair) can't show the noise -- FAIL, never a pass on no number", out[-600:])
    b, c = gate.load(base), gate.load(shaky)
    check(len(gate.judge(b, c)["checks"]) == 3 and len(gate.judge(b, c, steadiness=True)["checks"]) == 5,
          "judge: three checks by default, five with steadiness")
    check(not leaks(out), "gate --steadiness prints no case name", leaks(out))


# ------------------------------------------------- 3. run_bench.sh (shims)

RUN_BENCH = HERE / "bench" / "run_bench.sh"
C3_RUNNER = HERE / "bench" / "run_fallback_trial.sh"
QUOTA_MARK = "<<'PY' 2>/dev/null | tail -n 1\n"


def quota_body(path: Path) -> str:
    text = path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
    start = text.index(QUOTA_MARK) + len(QUOTA_MARK)
    return text[start:text.index("\nPY\n", start)]


def find_bash() -> str:
    override = os.environ.get("CARLINK_TEST_BASH")
    if override:
        return override
    if sys.platform == "win32":
        for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(candidate).exists():
                return candidate
    return shutil.which("bash") or "bash"


def bash_path(path: Path) -> str:
    """A path as Git bash names it (/c/...) on Windows, else as it is."""
    text = Path(path).resolve().as_posix()
    if sys.platform == "win32" and len(text) > 1 and text[1] == ":":
        return f"/{text[0].lower()}{text[2:]}"
    return text


SHIMS = {
    # The quota check (exec -i) answers MOCK_QUOTA; the benchmark's exec
    # (BENCHMARK_SCRATCH) is logged as BENCH; the shared folder is there
    # unless MOCK_UNGUARDED; no result file comes out.
    "docker": r'''#!/usr/bin/env bash
echo "docker $*" >> "$MOCK_LOG"
case "$1" in
  ps) echo "${MOCK_RUNNING-carlink_staging_api}"; exit 0 ;;
  info) echo /; exit 0 ;;
  exec)
    if [ "$2" = -i ]; then
      cat > /dev/null
      [ -z "$MOCK_QUOTA" ] || printf '%s\n' "$MOCK_QUOTA"
      exit 0
    fi
    case "$*" in
      *BENCHMARK_SCRATCH=1*) echo "BENCH $*" >> "$MOCK_LOG"; exit "${MOCK_BENCH_EXIT:-0}" ;;
      *GEMINI_SHARED_QUOTA_DIR*) [ -z "$MOCK_UNGUARDED" ]; exit ;;
      *"test -f /tmp/bench/out/"*) exit 1 ;;
    esac
    exit 0 ;;
esac
exit 0
''',
    "git": r'''#!/usr/bin/env bash
echo "git $*" >> "$MOCK_LOG"
[ "$1" = -C ] && shift 2
case "$1" in
  fetch) exit 0 ;;
  rev-parse) echo 0123456789abcdef0123456789abcdef01234567; exit 0 ;;
  archive) exec tar -c -C "$MOCK_SRC" apps ;;
esac
exit 1
''',
    "flock": "#!/usr/bin/env bash\nexit 0\n",
    "id": '#!/usr/bin/env bash\necho "${MOCK_UID:-1000}"\n',
    "df": '#!/usr/bin/env bash\necho "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
          'echo "/dev/fake 900000000 1 800000000 1% /"\n',
}


def quota_line(verdict: str, why: str = "", staging: int = 10, prod: int = 40) -> str:
    return json.dumps({"verdict": verdict, "why": why, "totals": {"prod": prod, "staging": staging}})


class Runner:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="run-bench-", dir=_tmp))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for name, text in SHIMS.items():
            path = self.bin / name
            path.write_bytes(text.encode("utf-8"))
            path.chmod(0o755)
        self.script = self.root / "run_bench.sh"
        self.script.write_bytes(RUN_BENCH.read_bytes().replace(b"\r\n", b"\n"))
        self.repo = self.root / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.src = self.tree("src", "--sort-cache\nap.add_argument(\"--max-calls\")\n")
        self.old_src = self.tree("old-src", "--sort-cache\n")
        self.bash = find_bash()
        self.n = 0

    def tree(self, name: str, text: str) -> Path:
        """What git archive hands out: a made-up bot-service with the
        benchmark (and fallback_trial.py) whose text the runner greps."""
        src = self.root / name
        bench_dir = src / "apps" / "bot-service" / "scripts" / "bench"
        bench_dir.mkdir(parents=True)
        (src / "apps" / "bot-service" / "scripts" / "benchmark_intake.py").write_text(text, encoding="utf-8")
        (bench_dir / "fallback_trial.py").write_text("# made up\n", encoding="utf-8")
        return src

    def run(self, args: list[str], quota: str | None = None, src: Path | None = None, **env) -> tuple[int, str, list]:
        self.n += 1
        home = self.root / f"home{self.n}"
        log = self.root / f"log{self.n}"
        e = {k: v for k, v in os.environ.items() if not k.startswith(("BENCH_", "MOCK_"))}
        e.update({"BENCH_HOME": bash_path(home), "BENCH_REPO": bash_path(self.repo), "BENCH_MIN_FREE_GB": "0",
                  "MOCK_LOG": bash_path(log), "MOCK_SRC": bash_path(src or self.src),
                  "MOCK_QUOTA": quota_line("go") if quota is None else quota})
        e.update(env)
        if sys.platform == "win32":
            e["CC_SHIM_BIN"] = self.bin.as_posix()
            cmd = [self.bash, "-c", 'PATH="$(cygpath -u "$CC_SHIM_BIN"):$PATH" exec bash "$0" "$@"',
                   self.script.as_posix()]
        else:
            e["PATH"] = f"{self.bin}{os.pathsep}{e.get('PATH', '')}"
            cmd = [self.bash, self.script.as_posix()]
        proc = subprocess.run(cmd + args, env=e, capture_output=True, text=True, timeout=120)
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return proc.returncode, proc.stdout + proc.stderr, lines


def _bench(log: list[str]) -> list[str]:
    return [x for x in log if x.startswith("BENCH ")]


def _quota_asks(log: list[str]) -> list[list[str]]:
    """Each day check's (BUDGET, COST, PROD_QUIET)."""
    out = []
    for line in log:
        if line.startswith("docker exec -i"):
            parts = line.split()
            i = parts.index("python")
            out.append(parts[i + 2:i + 5])
    return out


def run_bench_checks() -> None:
    check(quota_body(RUN_BENCH) == quota_body(C3_RUNNER) and "staging_stop" in quota_body(RUN_BENCH),
          "run_bench.sh's day check is the C3 runner's, its Python byte for byte (test_fallback_trial tests it "
          "on made-up day counts)")
    r = Runner()
    code, out, log = r.run(["base-3x", "master", "--repeat", "3"])
    bench = _bench(log)
    check(code == 0 and len(bench) == 1 and bench[0].rstrip().endswith("--repeat 3 --max-calls 100")
          and "carlink_staging_api" in bench[0] and "GEMINI_QUOTA_LANE=staging" in bench[0]
          and "carlink_api " not in " ".join(log) + " ",
          "by default: staging's container and lane, and the call cap (--max-calls 100) after the options", (out, log))
    asks = _quota_asks(log)
    first_git = next((i for i, x in enumerate(log) if x.startswith("git ")), len(log))
    quota_at = next((i for i, x in enumerate(log) if x.startswith("docker exec -i")), len(log))
    check(asks == [["200", "100", "250"]] and quota_at < first_git
          and any("-e GEMINI_QUOTA_LANE=staging -w /app carlink_staging_api" in x for x in log)
          and "call cap 100" in out,
          "... the day check asked for room for the cap (budget 200, cap 100, production quiet 250) BEFORE any code "
          "is fetched", (asks, log[:6]))

    code, out, log = r.run(["base-3x", "master"], BENCH_MAX_CALLS="40")
    check(code == 0 and _quota_asks(log) == [["200", "40", "250"]] and _bench(log)[0].rstrip().endswith("--max-calls 40"),
          "BENCH_MAX_CALLS=40: the cap passed on and the room the day check asks for", log)
    code, out, log = r.run(["base-3x", "master"], BENCH_DAY_BUDGET="150", BENCH_PROD_QUIET="90")
    check(code == 0 and _quota_asks(log) == [["150", "100", "90"]], "BENCH_DAY_BUDGET / BENCH_PROD_QUIET reach the check",
          _quota_asks(log))

    stop = quota_line("stop", "staging has sent 150 today; a round may take 100 (trial budget 200)", staging=150)
    code, out, log = r.run(["base-3x", "master"], stop)
    check(code != 0 and "no room for a run of up to 100 request(s)" in out and "staging has sent 150 today" in out
          and not _bench(log) and not [x for x in log if x.startswith("git ")],
          "no room today: refused before any code is fetched or anything sent", out[-400:])
    code, out, log = r.run(["base-3x", "master"], "")
    check(code != 0 and "couldn't read today's quota" in out and not _bench(log),
          "no answer from the day check: refused", out[-300:])

    for label, args, env, says in (
            ("--max-calls in the options", ["x", "master", "--max-calls", "500"], {}, "the call cap is BENCH_MAX_CALLS"),
            ("an abbreviated --max-c=5", ["x", "master", "--max-c=5"], {}, "the call cap is BENCH_MAX_CALLS"),
            ("BENCH_MAX_CALLS=0", ["x", "master"], {"BENCH_MAX_CALLS": "0"}, "BENCH_MAX_CALLS"),
            ("BENCH_MAX_CALLS=lots", ["x", "master"], {"BENCH_MAX_CALLS": "lots"}, "BENCH_MAX_CALLS"),
            ("production's api container", ["x", "master"], {"BENCH_CONTAINER": "carlink_api"},
             "carlink_api is not one of staging's containers"),
            # Review L4: every production container, not only the api by name.
            ("production's Telegram bot container (L4)", ["x", "master"],
             {"BENCH_CONTAINER": "carlink_telegram_bot", "MOCK_RUNNING": "carlink_telegram_bot"},
             "carlink_telegram_bot is not one of staging's containers"),
            ("another production container (L4)", ["x", "master"],
             {"BENCH_CONTAINER": "carlink_worker", "MOCK_RUNNING": "carlink_worker"},
             "carlink_worker is not one of staging's containers"),
            ("a name only like staging's (L4)", ["x", "master"],
             {"BENCH_CONTAINER": "carlink_stagingapi", "MOCK_RUNNING": "carlink_stagingapi"},
             "not one of staging's containers")):
        code, out, log = r.run(args, **env)
        check(code != 0 and says in out and not _bench(log) and not _quota_asks(log)
              and not [x for x in log if x.startswith("docker exec")],
              f"refused: {label}, before anything is sent or run in it", out[-300:])
    code, out, log = r.run(["x", "master"], BENCH_CONTAINER="carlink_staging_api2", MOCK_RUNNING="carlink_staging_api2")
    check(code == 0 and len(_bench(log)) == 1 and "carlink_staging_api2" in _bench(log)[0],
          "L4: another staging container (carlink_staging_*) runs as the default does", (out[-300:], log))
    code, out, log = r.run(["--allow-prod-bench", "a made-up reason", "x", "master"],
                           BENCH_CONTAINER="carlink_telegram_bot", MOCK_RUNNING="carlink_telegram_bot")
    check(code == 0 and len(_bench(log)) == 1 and "--allow-prod-bench: a made-up reason" in out,
          "L4: ... a production container only with --allow-prod-bench and its reason (said in the output)",
          out[-300:])

    code, out, log = r.run(["x", "master"], src=r.old_src)
    check(code != 0 and "has no call cap (--max-calls)" in out and not _bench(log),
          "a benchmark_intake.py without --max-calls (an old ref, no harness overlay): refused, never run uncapped",
          out[-300:])

    code, out, log = r.run(["--allow-prod-bench", "a made-up reason", "x", "master"], BENCH_CONTAINER="carlink_api",
                           BENCH_LANE="prod", MOCK_RUNNING="carlink_api", MOCK_UNGUARDED="1")
    bench = _bench(log)
    check(code == 0 and len(bench) == 1 and bench[0].rstrip().endswith("--max-calls 100")
          and "GEMINI_QUOTA_LANE=prod" in bench[0] and not _quota_asks(log) and "only the call cap (100) applies" in out,
          "--allow-prod-bench in the prod lane: no day check there (it is the staging lane's), the cap still on",
          (out[-400:], bench))

    code, out, log = r.run(["c3-x", "master", "--round-cost", "60"], BENCH_SCRIPT="fallback_trial")
    bench = _bench(log)
    check(code == 0 and len(bench) == 1 and "--max-calls" not in bench[0] and bench[0].rstrip().endswith("--round-cost 60")
          and not _quota_asks(log),
          "BENCH_SCRIPT=fallback_trial as before: its own cap (--round-cost) and its runner's day check", bench)


# ------------------------------------------------- 4. --max-calls (fake Gemini)

def cap_case() -> tuple[Path, Path]:
    """A made-up rear-end case of five photos (test_c10_integration's CASE
    P01-P05: a log card, a rear overview, three damage close-ups) and its
    key."""
    from PIL import Image

    cases = _tmp / "cases"
    folder = cases / "case_cap"
    if not folder.exists():
        folder.mkdir(parents=True)
        for i in range(5):
            Image.new("RGB", (320, 240), (30 * i, 100, 210 - 25 * i)).save(folder / f"img_{i + 1:02d}.jpg", "JPEG")
    key = _tmp / "cap-answers.json"
    key.write_text(json.dumps({"cases": [{
        "name": "TEST CASE CAP", "folder": "case_cap",
        "vehicle": {"make": "Gammamotors", "model": "Vezel", "plate_number": "TEST-C", "color": "White",
                    "vin": "TESTVIN0000000007", "engine_number": "TESTENG7", "date_of_registration": "2021-03-05"},
        "parts": [{"part": "Rear Bumper"}, {"part": "Left Tail Lamp"}, {"part": "Boot Lid"}]}]}), encoding="utf-8")
    return cases, key


ZONES = ["--set", "intake_read_mode=zones", "--set", "intake_zone_only=suggest"]


def bench_run(t, name: str, extra: list[str]) -> dict:
    """One benchmark_intake.main run of the made-up case: its result file,
    with "_requests" (what the fake Gemini got) and "_out" (the console)."""
    A = bi._app()
    cases, key = cap_case()
    out = _tmp / "out" / f"{name}.json"
    saved_settings = A.settings.model_dump()
    t.REQUESTS.clear()
    os.environ["BENCHMARK_SCRATCH"] = "1"
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = bi.main(["--cases", str(cases), "--key", str(key), "--out", str(out), "--label", name] + extra)
    finally:
        for field, value in saved_settings.items():
            if getattr(A.settings, field) != value:
                setattr(A.settings, field, value)
        os.environ.pop("BENCHMARK_SCRATCH", None)
        trial = sys.modules.get("fallback_trial")
        if trial is not None:
            trial.ROUND.cap = None  # the cap is this run's, not the next one's
    assert code == 0, buf.getvalue()[-2000:]
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc["_requests"] = len(t.REQUESTS)
    doc["_out"] = buf.getvalue()
    return doc


def max_calls_checks() -> None:
    import test_c10_integration as t  # the fake Gemini and a scratch database (its own temp folder)

    plain = bench_run(t, "cap-none", ZONES)
    full = plain["_requests"]
    check(full >= 3 and "call_cap" not in plain and "max_calls" not in plain["args"]
          and bi.run_ok(plain["runs"][0]),
          f"without --max-calls: the result file as before (no call_cap, nothing in args); the case sends {full}",
          (full, plain.get("call_cap"), sorted(plain["args"])))

    # Review M1: GEMINI_SEED in ai_settings while on, from --set or the
    # container's env (the settings) alike; off: the record as before.
    by_set = bench_run(t, "seed-set", ZONES + ["--set", "gemini_seed=7"])
    A = bi._app()
    A.settings.gemini_seed = "photos"  # as GEMINI_SEED=photos in the container's env
    try:
        by_env = bench_run(t, "seed-env", ZONES)
    finally:
        A.settings.gemini_seed = None
    check("gemini_seed" not in plain["ai_settings"] and by_set["ai_settings"].get("gemini_seed") == "7"
          and (by_set["ai_settings"].get("overrides") or {}).get("gemini_seed") == "7"
          and by_env["ai_settings"].get("gemini_seed") == "photos"
          and "gemini_seed" not in (by_env["ai_settings"].get("overrides") or {}),
          "M1: the seed recorded in ai_settings -- from --set (also under overrides) and from the env -- and not "
          "when off", (plain["ai_settings"].get("gemini_seed"), by_set["ai_settings"].get("gemini_seed"),
                       by_env["ai_settings"].get("gemini_seed")))
    code, out = run_main([_tmp / "out" / "cap-none.json", _tmp / "out" / "seed-env.json"])
    check(code not in (0, None) and "another arm" in str(code) and "ai_settings" in str(code),
          "M1: consistency.py refuses to pool the unseeded run with the env-seeded one", (code, out[-300:]))
    code, out = run_main([_tmp / "out" / "cap-none.json", _tmp / "out" / "seed-env.json", "--force"])
    check(code == 0, "M1: ... unless --force", out[-300:])
    roomy = bench_run(t, "cap-roomy", ZONES + ["--max-calls", "1000"])
    cap = roomy.get("call_cap") or {}
    check(cap == {"max_calls": 1000, "sent": roomy["_requests"], "refused": 0, "stopped": 0}
          and roomy["_requests"] == full and roomy["args"].get("max_calls") == 1000 and bi.run_ok(roomy["runs"][0])
          and f"call cap (--max-calls): {full} request(s) sent of 1000" in roomy["_out"],
          "--max-calls 1000: the requests really sent counted (the fake Gemini's), nothing refused", (cap, full))

    half = max(1, full // 2)
    cut = bench_run(t, "cap-cut", ZONES + ["--max-calls", str(half)])
    cap, run = cut.get("call_cap") or {}, cut["runs"][0]
    check(str(run.get("error", "")).startswith("stopped: the run's call cap (--max-calls) refused")
          and not bi.run_ok(run) and cap.get("refused", 0) >= 1 and cap.get("stopped") == 1,
          f"a cap of {half} (the case sends {full}): further tries refused, the case-run 'stopped' -- an error, out "
          "of the scores", (run.get("error"), cap))
    check(cap.get("sent") == cut["_requests"] == half,
          "... nothing went out past the cap, not even a try in flight (counted at its slot, before it is sent: "
          "review L1): its count is what the fake Gemini got", (cap, cut["_requests"]))
    check(cut["summary"]["errors"] and not cut["summary"]["complete_reps"],
          "... the stopped run is listed as an error, not averaged in as a poor one", cut["summary"]["errors"])

    two = bench_run(t, "cap-two", ZONES + ["--max-calls", str(full), "--repeat", "2"])
    runs, cap = two["runs"], two.get("call_cap") or {}
    second = runs[1] if len(runs) == 2 else {}
    check(len(runs) == 2 and bi.run_ok(runs[0]) and second.get("report_id") is None
          and "before this case started" in str(second.get("error")) and cap.get("sent") == full == two["_requests"]
          and cap.get("stopped") == 1,
          "once the run has sent its cap no new case starts: the next is a stopped stub, nothing sent for it",
          (second, cap))


def cap_race_checks() -> None:
    """Review L1: the cap reserves each request at its rate-limit slot, so
    tries in parallel threads can't pass it together; a slot that fails
    (nothing sent) gives its count back."""
    import fallback_trial as trial
    from app.ai import quota_guard, structured

    one_left = trial.Round()
    one_left.cap, one_left.sent = 5, 4
    start = threading.Barrier(8)
    passed: list[bool] = []

    def try_once():
        start.wait()
        passed.append(one_left.reserve())
    threads = [threading.Thread(target=try_once) for _ in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    check(passed.count(True) == 1 and one_left.sent == 5 and one_left.refused == 7,
          "L1: 8 tries in parallel at one under the cap: exactly 1 counted and let through, 7 refused -- the count "
          "never past the cap", (passed, one_left.sent, one_left.refused))

    A = bi._app()
    saved_slot = structured._slot

    def refusing_slot(key, model_id):
        raise quota_guard.LaneRefused(model_id, "a made-up staging lane refusal")
    trial.ROUND.cap, trial.ROUND.sent, trial.ROUND.refused = 10, 3, 0
    try:
        structured._slot = refusing_slot
        trial.install_round_cap(A)  # wraps the made-up slot as it wraps the real one
        try:
            structured._slot(None, "model-x")
            raised = None
        except quota_guard.LaneRefused as exc:
            raised = exc
        after_fail = trial.ROUND.sent
        trial.ROUND.sent = 10
        try:
            structured._slot(None, "model-x")
            capped = None
        except quota_guard.LaneRefused as exc:
            capped = str(exc)
    finally:
        structured._slot = saved_slot
        trial.ROUND.cap = None
    check(raised is not None and after_fail == 3,
          "L1: a slot that fails (the staging lane's own refusal: nothing sent) gives its count back", after_fail)
    check(capped is not None and trial.ROUND_CAP_TEXT in capped and trial.ROUND.refused == 1,
          "... and at the cap the slot is refused before the made-up slot runs (the cap's refusal)", capped)


def main() -> int:
    for name, fn in (("1. consistency.py: the measures", consistency_measures),
                     ("1b. consistency.py: what a result does and doesn't record", consistency_recording),
                     ("1c. consistency.py: files, --key, --json", consistency_files),
                     ("1d. consistency.py: against a baseline", consistency_baseline),
                     ("1e. consistency.py: PRIVACY (no case names)", consistency_privacy),
                     ("1f. consistency.py: complete runs only (M2), coarse undetermined names (L6)",
                      consistency_complete_runs),
                     ("2. gate.py --steadiness", gate_steadiness),
                     ("3. run_bench.sh: the staging lane, the call cap, the day check (shims)", run_bench_checks),
                     ("4. benchmark_intake.py --max-calls and the seed record (fake Gemini)", max_calls_checks),
                     ("4b. the cap reserved at the slot (L1)", cap_race_checks)):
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
