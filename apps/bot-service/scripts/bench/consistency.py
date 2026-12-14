"""OFFLINE: how consistent repeated benchmark runs are -- the same photos and
the same settings, run K times: do they give the same answer?

    python scripts/bench/consistency.py RUN.json [RUN2.json ...] [--baseline BASE.json [BASE2.json ...]]
        [--key KEY] [--json OUT.json | --json -] [--force]

The files of a set are K repeat runs of ONE setting: one file run with
--repeat K, or several files a round each, pooled as join_runs.py pools them
(files of different settings -- git ref, model chains, ai_settings -- are
refused unless --force). Their repetitions are the K runs. The baseline,
when given, is another set pooled the same way, shown beside it.

Per case and in total, every measure over the COMPLETE runs only -- the
repetitions in which every case scored, as benchmark_intake.summarize's
TOTAL counts them (TOTAL: each run the sum over the cases). A case's scored
run in a repetition where another case errored or was stopped (the call
cap stops the last cases of the last run) is left out of every measure and
counted, with a warning (review M2): a case scored in 1 run of 3 must not
count as "found in all runs" on that one run.

  - parts found, wrong sides and extras: mean [min-max] over the runs --
    the strict score (score_parts), as each run stored it (--key: scored
    again on one key first, as gate.py --key does);
  - each key part's hit rate: in how many runs the strict score found it
    -- in all runs, in some, in none;
  - steadiness: the mean Jaccard (shared / either) over every pair of runs
    of each run's damage list -- its drafted parts, the list the AI is sure
    enough to put on the report, not the suggestions to tick -- once by part
    without its side ("the list") and once with it ("with sides"); 1 is the
    same list every time. TOTAL is per pair of complete runs, the mean over
    the cases, with its range over the pairs;
  - side flips: a part drafted on the Left in one run and on the Right in
    another (a pair of runs whose sides for it differ, neither holding the
    other's: Left+Right against Left is a part missed, not a flip); and
    parts whose side was "(side undetermined)" in some runs and placed in
    others -- a coarser undetermined name counts for each placed part it
    stands for, as the strict score matches it ("Door (side undetermined)"
    for "Left Front Door": benchmark_intake.covers; review L6);
  - extras: mean [min-max], and per case which extras came back in how many
    runs;
  - suggestions, when the result records them (contract 9's "suggestions"
    and contract 10's "link_suggestions", each row marked real, wrong_side
    or extra against the key): real against wrong, and the precision
    (real / marked) of each source when the rows record their source
    (second_look items' "source": zone, other_side, sorter, link ...). An
    older file has only the second look's counts (parts_with_second_look:
    added = real, extra + wrong side = wrong) and no sources. What is not
    recorded is said, never guessed.

With a baseline, the steadiness of the two is judged as compare.py judges
any metric: the ranges over the pairs of complete runs overlap -> inside
noise; the set's range wholly below the baseline's -> DOWN (worse). gate.py
--steadiness makes that a gate check (default off).

PRIVACY: the case names in a result (a case's "folder" and name) are car
plates. Nothing here prints them -- nor a run's error text, a photo's file
name, a VIN or a person's name: cases are "case 1".."case N" in the sorted
order of their names (the same numbers in both sets), and the output says
so. Part names and suggestion sources are printed. Reads JSON files only:
no Gemini call, no app import, no database.
"""
import argparse
import itertools
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_intake as bench  # noqa: E402
import join_runs  # noqa: E402

PRIVACY_NOTE = ("cases are numbered 1..N in the sorted order of their names (the same numbers in both sets); "
                "no case name, plate, VIN or person's name is printed")
LIST_NOTE = ("the list = each run's drafted damage list (not the suggestions); steadiness = the mean Jaccard over "
             "every pair of runs of the list without sides and with sides (1 = the same list every run); "
             "every measure is over the complete runs only (every case scored), [min-max] over those runs "
             "(steadiness: over their pairs)")
SIDES = ("Left", "Right")
UNDETERMINED = "undetermined"
NO_SOURCE = "(source not recorded)"
TRUTHS = ("real", "wrong_side", "extra")


# ---------------------------------------------------------------- loading


def _runs_of(doc: dict) -> list:
    runs = doc.get("runs")
    return runs if runs is not None else doc.get("results") or []  # before --repeat: {"results"}


def load_set(paths: list[Path], force: bool = False) -> dict:
    """One set: its files pooled as join_runs pools one arm's rounds (the
    repetitions numbered on). SystemExit when they are not one setting."""
    docs = []
    for path in paths:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        docs.append((Path(path).name, {**doc, "runs": [r for r in _runs_of(doc) if isinstance(r, dict)]}))
    try:
        joined = join_runs.join(docs, force=force)
    except ValueError as exc:
        sys.exit(f"consistency: {exc}")
    labels = list(dict.fromkeys(str(doc.get("label") or Path(name).stem) for name, doc in docs))
    return {"label": ", ".join(labels), "git_ref": docs[0][1].get("git_ref"), "files": len(docs),
            "runs": joined["runs"]}


def load_key(path: Path | None) -> dict | None:
    if path is None:
        return None
    return {c["name"]: c for c in json.loads(Path(path).read_text(encoding="utf-8"))["cases"]}


def drafted(run: dict) -> list[str]:
    items = run.get("drafted_items") or []
    names = run.get("drafted_parts")
    if names is None:
        names = [i.get("part") for i in items if isinstance(i, dict)]
    return [p for p in names if isinstance(p, str) and p]


def rescore(runs: list[dict], key: dict | None) -> None:
    """--key: each run's strict parts scored again on the key (gate.load's
    way), and its suggestions' and linked parts' truth with them. A case not
    in the key, or an errored run, is left as stored."""
    if key is None:
        return
    for run in runs:
        case = key.get(run.get("case"))
        if case is None or "parts" not in run:
            continue
        parts = drafted(run)
        run["parts"] = bench.score_parts(case["parts"], parts)
        if isinstance(run.get("suggestions"), list):
            bench.mark_truth(run["suggestions"], case["parts"], run["parts"])
        if isinstance(run.get("link_suggestions"), list):
            others = [r.get("part") for r in run.get("suggestions") or [] if isinstance(r, dict)]
            bench.score_links(case["parts"], parts, others, run["link_suggestions"])
        look = run.get("second_look")
        if isinstance(look, dict) and isinstance(look.get("suggested"), list):
            run["parts_with_second_look"] = bench.score_second_look(case["parts"], run["parts"], parts,
                                                                    look["suggested"])


def case_numbers(*sets: list[dict]) -> dict:
    """{case name: "case N"}: the names of every set together, sorted."""
    names = sorted({str(r.get("case")) for runs in sets for r in runs})
    return {name: f"case {i}" for i, name in enumerate(names, 1)}


# ---------------------------------------------------------------- measures


def jaccard(a: set, b: set) -> float:
    """Shared over either; two empty lists are the same list (1)."""
    if not a and not b:
        return 1.0
    return round(len(a & b) / len(a | b), 3)


def side_of(name: str) -> str | None:
    if name.endswith(bench.SIDE_UNDETERMINED):
        return UNDETERMINED
    return next((s for s in SIDES if name.startswith(s + " ")), None)


def family(name: str) -> str:
    """The part without its side (Left / Right / "(side undetermined)")."""
    return bench._family(name)


def list_sets(run: dict) -> tuple[set, set]:
    """(the list without sides, with sides) of a run."""
    names = drafted(run)
    return {family(p) for p in names}, set(names)


def _pair_values(runs: list[dict]) -> tuple[list[float], list[float]]:
    lists = [list_sets(r) for r in runs]
    plain = [jaccard(a[0], b[0]) for a, b in itertools.combinations(lists, 2)]
    sided = [jaccard(a[1], b[1]) for a, b in itertools.combinations(lists, 2)]
    return plain, sided


def side_flips(runs: list[dict]) -> tuple[list[dict], list[dict]]:
    """(flipped, unsure): per part (without its side), the runs that drafted
    it Left, Right and "(side undetermined)"; flipped = a pair of runs whose
    Left/Right differ with neither holding the other's, unsure = undetermined
    in some runs and placed in others. An undetermined name marks every
    part placed in any run that it stands for (benchmark_intake.covers:
    "Door (side undetermined)" for "Left Front Door", review L6), or its
    own family when it stands for none."""
    lists = [drafted(run) for run in runs]
    placed_parts = sorted({family(name) for names in lists for name in names if side_of(name) in SIDES})
    per_run = []
    for names in lists:
        sides: dict[str, set] = {}
        for name in names:
            side = side_of(name)
            if side is None:
                continue
            parts = [family(name)]
            if side == UNDETERMINED:
                parts = [p for p in placed_parts if bench.covers(name, p)] or parts
            for part in parts:
                sides.setdefault(part, set()).add(side)
        per_run.append(sides)
    flipped, unsure = [], []
    for part in sorted({p for sides in per_run for p in sides}):
        held = [sides.get(part, set()) for sides in per_run]
        placed = [s & set(SIDES) for s in held]
        pairs = sum(1 for a, b in itertools.combinations(placed, 2) if a and b and not a <= b and not b <= a)
        row = {"part": part, "left": sum(1 for s in held if "Left" in s),
               "right": sum(1 for s in held if "Right" in s),
               "undetermined": sum(1 for s in held if UNDETERMINED in s), "flip_pairs": pairs}
        if pairs:
            flipped.append(row)
        elif row["undetermined"] and (row["left"] or row["right"]):
            unsure.append(row)
    return flipped, unsure


def _rows(run: dict) -> list[dict] | None:
    """A run's suggestion rows (contract 9's and the linked parts), or None
    when the run records neither."""
    if not isinstance(run.get("suggestions"), list) and not isinstance(run.get("link_suggestions"), list):
        return None
    return [r for key in ("suggestions", "link_suggestions") for r in run.get(key) or [] if isinstance(r, dict)]


def _source(row: dict) -> str:
    source = row.get("source")
    return source if isinstance(source, str) and source else NO_SOURCE


def _tally(rows: list[dict]) -> dict:
    out = {"n": len(rows), "real": 0, "wrong": 0, "unmarked": 0}
    for row in rows:
        truth = row.get("truth")
        if truth == "real":
            out["real"] += 1
        elif truth in TRUTHS:
            out["wrong"] += 1
        else:
            out["unmarked"] += 1
    out["precision"] = bench._ratio(out["real"], out["real"] + out["wrong"])
    return out


def suggestions(runs: list[dict]) -> dict:
    """Suggestions over runs: "detail" (rows: real / wrong / by source),
    "counts" (an older file: the second look's counts only, no sources) or
    "none" (not recorded)."""
    detail = [(r, _rows(r)) for r in runs]
    if any(rows is not None for _, rows in detail):
        rows = [row for _, mine in detail if mine is not None for row in mine]
        recorded = [r for r, mine in detail if mine is not None]
        out = {"recorded": "detail", "runs": len(recorded), **_tally(rows),
               "per_run": bench.stats([len(mine) for _, mine in detail if mine is not None]),
               "real_per_run": bench.stats([_tally(mine)["real"] for _, mine in detail if mine is not None]),
               "source_recorded": sum(1 for row in rows if _source(row) != NO_SOURCE)}
        by_source: dict[str, list] = {}
        for row in rows:
            by_source.setdefault(_source(row), []).append(row)
        out["by_source"] = {s: _tally(by_source[s]) for s in sorted(by_source, key=lambda s: (s == NO_SOURCE, s))}
        return out
    looks = [r["parts_with_second_look"] for r in runs if isinstance(r.get("parts_with_second_look"), dict)]
    if looks:
        real = sum(int(x.get("added") or 0) for x in looks)
        wrong = sum(int(x.get("extra") or 0) + int(x.get("wrong_side") or 0) for x in looks)
        return {"recorded": "counts", "runs": len(looks), "n": real + wrong, "real": real, "wrong": wrong,
                "unmarked": 0, "precision": bench._ratio(real, real + wrong),
                "per_run": bench.stats([int(x.get("suggested") or 0) for x in looks]),
                "real_per_run": bench.stats([int(x.get("added") or 0) for x in looks]), "source_recorded": 0,
                "by_source": {}}
    return {"recorded": "none"}


def _rep(run: dict) -> int:
    return int(run.get("rep") or 1)


def analyse_case(runs: list[dict], key_parts: list[str] | None, complete: list[int] | None = None) -> dict:
    """One case's runs (every repetition, errored ones too), measured over
    the complete runs only: `complete`, the set's complete repetitions
    (benchmark_intake.summarize's complete_reps; None: every scored run of
    the case). A scored run outside them is left out of every measure and
    counted in "left_out" (review M2)."""
    scored = [r for r in runs if bench.run_ok(r)]
    ok = sorted([r for r in scored if complete is None or _rep(r) in complete], key=_rep)
    n = len(ok)
    out = {"runs": n, "errors": len(runs) - len(scored), "left_out": len(scored) - n,
           "found": bench.stats([r["parts"]["found"] for r in ok]),
           "wrong_side": bench.stats([len(r["parts"]["wrong_side"]) for r in ok]),
           "extra": bench.stats([len(r["parts"]["extra"]) for r in ok]),
           "expected": sorted({r["parts"].get("expected") for r in ok if isinstance(r["parts"].get("expected"), int)})}
    if key_parts is None:
        # The key's parts as the scored runs name them (every scored run:
        # the list of parts only, no count).
        key_parts = sorted({p for r in scored for p in list(r["parts"].get("found_parts") or {})
                            + list(r["parts"].get("missed") or []) + [w[1] for w in r["parts"].get("wrong_side") or []]})
    parts = []
    for part in key_parts:
        hits = sum(1 for r in ok if part in (r["parts"].get("found_parts") or {}))
        wrong = sum(1 for r in ok if part in [w[1] for w in r["parts"].get("wrong_side") or []])
        verdict = None if not n else "all" if hits == n else "none" if hits == 0 else "some"
        parts.append({"part": part, "hits": hits, "wrong_side": wrong, "runs": n, "verdict": verdict})
    for verdict in ("all", "some", "none"):
        out[f"parts_{verdict}"] = sum(1 for p in parts if p["verdict"] == verdict) if n else None
    out["parts"] = parts
    plain, sided = _pair_values(ok)
    out["steadiness"] = {"list": bench.stats(plain), "sides": bench.stats(sided)}
    flipped, unsure = side_flips(ok)
    out.update(side_flips=flipped, side_flip_parts=len(flipped), side_flip_pairs=sum(f["flip_pairs"] for f in flipped),
               side_unsure=unsure, side_unsure_parts=len(unsure))
    seen = Counter(p for r in ok for p in set(r["parts"].get("extra") or []))
    out["extras_seen"] = [{"part": p, "runs": c} for p, c in sorted(seen.items(), key=lambda x: (-x[1], x[0]))]
    out["suggestions"] = suggestions(ok)
    return out


def steadiness_of(runs: list[dict]) -> dict:
    """TOTAL steadiness: for each pair of complete runs (every case scored),
    the mean over the cases of the pair's Jaccard -- {list, sides}: stats
    over the pairs (None under 2 complete runs)."""
    names = list(dict.fromkeys(r.get("case") for r in runs))
    complete = bench.summarize(runs)["complete_reps"]
    by = {(r.get("case"), _rep(r)): r for r in runs if bench.run_ok(r)}
    plain, sided = [], []
    for a, b in itertools.combinations(complete, 2):
        pairs = [(list_sets(by[(c, a)]), list_sets(by[(c, b)])) for c in names]
        if not pairs:
            continue
        plain.append(round(sum(jaccard(x[0], y[0]) for x, y in pairs) / len(pairs), 3))
        sided.append(round(sum(jaccard(x[1], y[1]) for x, y in pairs) / len(pairs), 3))
    return {"list": bench.stats(plain), "sides": bench.stats(sided), "complete_runs": len(complete)}


def analyse(runs: list[dict], numbers: dict, key: dict | None = None) -> dict:
    """A set's measures: per case ("case N") and TOTAL, every one over the
    complete runs only (review M2)."""
    names = list(dict.fromkeys(r.get("case") for r in runs))
    summary = bench.summarize(runs)
    complete = summary["complete_reps"]
    cases = {}
    for name in sorted(names, key=lambda x: _number(numbers[str(x)])):
        key_parts = [p["part"] for p in key[name]["parts"]] if key and name in key else None
        cases[numbers[str(name)]] = analyse_case([r for r in runs if r.get("case") == name], key_parts, complete)
    total = {"runs": summary["reps"], "complete_runs": len(complete), "cases": len(names),
             "case_runs_errored": len(summary["errors"]),
             "case_runs_left_out": sum(c["left_out"] for c in cases.values())}
    for metric in ("found", "wrong_side", "extra"):
        total[metric] = summary["total"].get(metric)
    for verdict in ("all", "some", "none"):
        total[f"parts_{verdict}"] = sum(c[f"parts_{verdict}"] or 0 for c in cases.values())
    scored = [p for c in cases.values() for p in c["parts"] if p["runs"]]
    total["key_parts"] = len(scored)
    total["part_hit_rate"] = (round(sum(p["hits"] / p["runs"] for p in scored) / len(scored), 3) if scored else None)
    total["steadiness"] = {k: v for k, v in steadiness_of(runs).items() if k != "complete_runs"}
    for k in ("side_flip_parts", "side_flip_pairs", "side_unsure_parts"):
        total[k] = sum(c[k] for c in cases.values())
    total["suggestions"] = suggestions([r for r in runs if bench.run_ok(r) and _rep(r) in complete])
    return {"total": total, "cases": cases}


def steadiness_verdict(base: dict | None, cand: dict | None) -> tuple[str, bool]:
    """(verdict, ok) of one steadiness measure (stats over pairs of complete
    runs) against the baseline's, compare.py's way: overlapping ranges are
    inside noise; the candidate's range wholly below the baseline's is DOWN
    (worse) -- not ok. Missing, or one pair a side (no range: the noise
    unknown), is not ok either: a gate is never passed on a number that
    isn't there."""
    if base is None or cand is None:
        side = "the baseline" if base is None else "the candidate"
        return f"missing in {side} (fewer than 2 complete runs: no pair of runs)", False
    if base["n"] < 2 or cand["n"] < 2:
        return "one pair of runs a side: noise unknown (3 complete runs a side are needed)", False
    if cand["max"] < base["min"]:
        return "DOWN (worse): below the baseline by more than the noise", False
    if cand["min"] > base["max"]:
        return "UP (better)", True
    return "inside noise", True


def steadiness_checks(base: dict, cand: dict) -> list[dict]:
    """gate.py --steadiness: one check per measure (the list, with sides) of
    steadiness_of(candidate runs) against steadiness_of(baseline runs), in
    gate.checks' shape {metric, label, value, limit, ok, says, noise}."""
    out = []
    for metric, label in (("list", "steadiness, list"), ("sides", "steadiness, with sides")):
        b, c = base.get(metric), cand.get(metric)
        verdict, ok = steadiness_verdict(b, c)
        says = f"{label} {bench._fmt(c)} against baseline {bench._fmt(b)} (pairs of complete runs)"
        out.append({"metric": f"steadiness_{metric}", "label": label, "value": c["mean"] if c else None,
                    "limit": b["min"] if b else None, "ok": ok, "says": says, "noise": verdict})
    return out


# ---------------------------------------------------------------- printing


def _cell(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, dict):
        return bench._fmt(value)
    return f"{value:g}" if isinstance(value, float) else str(value)


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return ["  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip() for row in rows]


def _sugg_cell(s: dict | None) -> str:
    if not s:
        return "-"
    if s.get("recorded") == "none":
        return "not recorded"
    return (f"{s['n']}: real {s['real']}, wrong {s['wrong']}" + (f", unmarked {s['unmarked']}" if s["unmarked"] else "")
            + f" (precision {_cell(s['precision'])})")


def _sources_line(s: dict | None) -> str | None:
    if not s or s.get("recorded") == "none":
        return "not recorded in these results (no suggestion rows, no second-look counts)"
    if s["recorded"] == "counts":
        return "the result records the second look's counts only: no rows, so no source"
    if not s["n"]:
        return "none made"
    if not s["source_recorded"]:
        return f"the result does not record which source made a suggestion (0 of {s['n']} rows)"
    parts = [f"{src} {t['n']}: real {t['real']}, wrong {t['wrong']} (precision {_cell(t['precision'])})"
             for src, t in s["by_source"].items()]
    note = "" if s["source_recorded"] == s["n"] else f"; source recorded on {s['source_recorded']} of {s['n']}"
    return "; ".join(parts) + note


METRIC_ROWS = (("parts found", "found"), ("wrong sides", "wrong_side"), ("extras", "extra"))


def _get(d: dict | None, k: str):
    return d.get(k) if d else None


def _metric_rows(a: dict, b: dict | None, total: bool) -> list[list[str]]:
    """[label, this set, baseline] rows of a case's or the TOTAL's measures."""
    def both(fn) -> list[str]:
        return [fn(a), fn(b) if b else "-"]

    if total:
        rows = [["  runs (complete/all)", *both(lambda s: f"{s['complete_runs']}/{s['runs']}")]]
        left_out = "case_runs_left_out"
    else:
        rows = [["  runs (counted/errored)", *both(lambda s: f"{s['runs']}/{s['errors']}")]]
        left_out = "left_out"
    if a.get(left_out) or _get(b, left_out):
        # Review M2: scored, but in a run that isn't complete -- out of
        # every number below.
        rows.append(["  scored runs left out (not complete)", *both(lambda s: _cell(s.get(left_out)))])
    rows += [[f"  {label}", *both(lambda s, k=k: _cell(s.get(k)))] for label, k in METRIC_ROWS]
    rows.append(["  key parts found in all runs / some / none",
                 *both(lambda s: "/".join(_cell(s.get(f"parts_{v}")) for v in ("all", "some", "none")))])
    if total:
        rows.append(["  key part hit rate (mean)", *both(lambda s: _cell(s.get("part_hit_rate")))])
    rows.append(["  steadiness, list", *both(lambda s: _cell(s["steadiness"]["list"]))])
    rows.append(["  steadiness, with sides", *both(lambda s: _cell(s["steadiness"]["sides"]))])
    rows.append(["  side flips: parts / run pairs", *both(lambda s: f"{s['side_flip_parts']}/{s['side_flip_pairs']}")])
    rows.append(["  side undetermined in some runs: parts", *both(lambda s: _cell(s["side_unsure_parts"]))])
    rows.append(["  suggestions", *both(lambda s: _sugg_cell(s["suggestions"]))])
    if (a["suggestions"].get("per_run") or (_get(b, "suggestions") or {}).get("per_run")):
        rows.append(["  suggestions per run / real per run",
                     *both(lambda s: f"{_cell(s['suggestions'].get('per_run'))} / "
                                     f"{_cell(s['suggestions'].get('real_per_run'))}")])
    return rows


def _flip_text(f: dict) -> str:
    sides = [f"{label} in {f[k]}" for label, k in (("Left", "left"), ("Right", "right"),
                                                     ("undetermined", "undetermined")) if f[k]]
    return f"{f['part']} ({', '.join(sides)} run(s))"


def _hit(p: dict | None) -> str:
    if p is None or not p["runs"]:
        return "-"
    return f"{p['hits']}/{p['runs']} {p['verdict']}" + (f" (wrong side {p['wrong_side']})" if p["wrong_side"] else "")


def case_lines(name: str, a: dict | None, b: dict | None, with_base: bool) -> list[str]:
    """One case: its measures, each key part's hit rate, its side flips and
    the extras that came back. a / b: the case in this set / the baseline
    (None: no run there)."""
    if a is None:
        return [f"{name}: no run in this set (the baseline's only)"]
    width = 3 if with_base else 2
    out = _table([row[:width] for row in [[name, "this set", "baseline"]] + _metric_rows(a, b, False)])
    mine = {p["part"]: p for p in a["parts"]}
    theirs = {p["part"]: p for p in (b or {}).get("parts") or []}
    names = list(mine) + [p for p in theirs if p not in mine]
    if names:
        rows = [["  key part", "found in", "baseline"]] + [[f"  {p}", _hit(mine.get(p)), _hit(theirs.get(p))]
                                                          for p in names]
        out += _table([row[:width] for row in rows])
    for label, s in (("this set", a), ("baseline", b)):
        if s is None:
            continue
        if s["side_flips"]:
            out.append(f"  side flips ({label}): " + "; ".join(_flip_text(f) for f in s["side_flips"]))
        if s["side_unsure"]:
            out.append(f"  side undetermined in some runs ({label}): "
                       + "; ".join(_flip_text(f) for f in s["side_unsure"]))
        if s["extras_seen"]:
            out.append(f"  extras ({label}): " + ", ".join(f"{e['part']} in {e['runs']} of {s['runs']} run(s)"
                                                         for e in s["extras_seen"]))
        if s["suggestions"].get("recorded") == "detail" and s["suggestions"]["n"]:
            out.append(f"  suggestions by source ({label}): {_sources_line(s['suggestions'])}")
    return out


def _set_line(name: str, s: dict) -> str:
    t = s["total"]
    ref = f" ({s['git_ref']})" if s.get("git_ref") else ""
    return (f"{name}: {s['label']}{ref} -- {t['runs']} run(s) of {t['cases']} case(s) from {s['files']} file(s), "
            f"{t['complete_runs']} complete, {t['case_runs_errored']} errored case-run(s)")


def _number(name: str) -> int:
    return int(name.split()[1])


def report_lines(result: dict) -> list[str]:
    """The readable report of build()'s result."""
    a, b = result["set"], result.get("baseline")
    width = 3 if b else 2
    out = ["consistency of repeated runs (scripts/bench/consistency.py)", _set_line("this set", a)]
    if b:
        out.append(_set_line("baseline", b))
    out += [PRIVACY_NOTE, LIST_NOTE]
    out += [f"WARNING {p}" for p in result["problems"]]
    out.append("")
    rows = [["TOTAL", "this set", "baseline"]] + _metric_rows(a["total"], b["total"] if b else None, True)
    out += _table([row[:width] for row in rows])
    for label, s in (("this set", a), ("baseline", b)):
        if s:
            out.append(f"  suggestions by source ({label}): {_sources_line(s['total']['suggestions'])}")
    for check in result.get("steadiness_vs_baseline") or []:
        out.append(f"  {check['label']} against the baseline: {check['noise']} -- {check['says']}")
    names = list(dict.fromkeys(list(a["cases"]) + list((b or {}).get("cases") or {})))
    for name in sorted(names, key=_number):
        out.append("")
        out += case_lines(name, a["cases"].get(name), ((b or {}).get("cases") or {}).get(name), bool(b))
    return out


# ---------------------------------------------------------------- main


def build(files: list[Path], baseline: list[Path] | None = None, key: dict | None = None, force: bool = False) -> dict:
    """The JSON summary of a set (and its baseline): what main prints."""
    a = load_set(files, force)
    b = load_set(baseline, force) if baseline else None
    rescore(a["runs"], key)
    if b:
        rescore(b["runs"], key)
    numbers = case_numbers(a["runs"], b["runs"] if b else [])
    problems = []
    for name, number in numbers.items():
        sizes = {r["parts"].get("expected") for s in (a, b) if s for r in s["runs"]
                 if str(r.get("case")) == name and bench.run_ok(r)}
        if len(sizes) > 1:
            problems.append(f"{number}: runs scored on keys of a different size ({', '.join(map(str, sorted(sizes)))} "
                            "key parts): give --key to score them on one key")
    out = {"kind": "consistency", "privacy": PRIVACY_NOTE, "definitions": LIST_NOTE, "problems": problems}
    for name, s in (("set", a), ("baseline", b)):
        if s is None:
            out[name] = None
            continue
        out[name] = {"label": s["label"], "git_ref": s["git_ref"], "files": s["files"],
                     **analyse(s["runs"], numbers, key)}
        for number, case in out[name]["cases"].items():
            if case["left_out"]:
                problems.append(f"{number}: {case['left_out']} scored run(s) of the {'baseline' if s is b else 'set'} "
                                "left out of every measure -- in runs where another case errored or was stopped; "
                                "only complete runs count")
    out["steadiness_vs_baseline"] = (steadiness_checks(steadiness_of(b["runs"]), steadiness_of(a["runs"]))
                                     if b else None)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="consistency.py",
                                 description="How consistent repeated benchmark runs of one setting are (offline).")
    ap.add_argument("files", type=Path, nargs="+",
                    help="the set: result files of ONE setting (benchmark_intake.py --out; each may hold --repeat runs)")
    ap.add_argument("--baseline", type=Path, nargs="+", metavar="FILE",
                    help="another set (the baseline) shown beside it; after the set's files")
    ap.add_argument("--key", type=Path, help="answer key: score every run's strict parts again on it first")
    ap.add_argument("--json", metavar="PATH", help="write the JSON summary to PATH ('-': print it instead of the table)")
    ap.add_argument("--force", action="store_true", help="pool files of different settings all the same")
    args = ap.parse_args(argv)
    inputs = {p.resolve() for p in list(args.files) + list(args.baseline or [])}
    if args.json not in (None, "-") and Path(args.json).resolve() in inputs:
        sys.exit("consistency: --json must be a new file, not one of the inputs")
    result = build(args.files, args.baseline, load_key(args.key), args.force)
    if args.json == "-":
        print(json.dumps(result, indent=1))
        return 0
    for line in report_lines(result):
        print(line)
    if args.json:
        bench._write_json(Path(args.json), result)
        print(f"\nJSON summary: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
