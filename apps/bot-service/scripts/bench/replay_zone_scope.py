"""OFFLINE, 0 Gemini calls: settings.intake_zone_suggest_scope "impact"
(app/intake/zone_scope.py) replayed on stored benchmark result files.

    python scripts/bench/replay_zone_scope.py RESULT.json [MORE.json ...] [--json OUT.json | --json -]

For every case-run of each file that scored (benchmark_intake.run_ok) and
keeps its suggestions in detail (contract 9's "suggestions", each with its
source, found_by and "truth" -- real, wrong_side or extra against the key,
as benchmark_intake.py marked it); an errored run, or one without that
detail, is skipped and counted:

  - the impact zones: zone_scope.impact_zones over the run's drafted_items
    (their found_by) -- the live pipeline's own function;
  - each stored suggestion judged by zone_scope.scope_verdict, the function
    the pipeline decides with, so this replay and the live code cannot
    drift: INSIDE and NO_IMPACT are kept, OUTSIDE is not offered; a link,
    sorter or other-side suggestion is not judged and not counted;
  - a run made with "impact" on (it keeps "zone_scope", benchmark_intake.py)
    is read, not replayed: its stored suggestions are the ones offered, its
    record's dropped rows (with their truth) the ones not. Each is judged
    again all the same, and the record's impact zones compared with the
    rebuilt ones: any difference is "disagree" (should be 0).

An OUTSIDE suggestion a linked part also names -- joined to it (linked_from)
or among the run's link_suggestions -- is counted apart ("dropped, still a
linked part"): live, that linked part is still shown, so the part does not
leave the screen. The net change leaves those out.

Per file, the means per case-run (one case, one repetition):
  zone                     zone suggestions judged (what "all" offers)
  kept / inside / no_impact / dropped / dropped_linked
  real and wrong (wrong_side + extra) of today's, the kept and the dropped
  precision                real / (real + wrong): today's, kept, dropped,
                           and of inside, no_impact
  net                      offered, real and wrong: minus the dropped that
                           are not still a linked part
and a table per case ("case 1".."case N").

Limits (what a replay can't see): live, a dropped zone suggestion frees one
of second_look.MAX_SUGGESTIONS' 16 places (one cut by the cap could show),
and the sorter's finds (intake_sorter_hints) leave out only the parts some
read suggested, so a dropped part may come back as a sorter suggestion.
Stored suggestions are as second_look._store left them: a twin join can
have merged two reads' found_by into one row.

PRIVACY: the case names in a result are car plates. Nothing here prints one
-- nor a photo's name, a part row or an error text: cases are "case 1"..
"case N" in the sorted order of every file's case names, and only counts
are printed (--json too). File names are printed (they are arm labels).

The guard: importing this file refuses any import of the Gemini client
(google.genai, app.ai.client / structured / keys) or of an HTTP library,
and any network connection -- the replay can make no call (exit 4 should
one be loaded all the same). It reads JSON files and app/intake/
zone_scope.py (with app/config.py); no database. Deterministic: the same
files give the same output, byte for byte. Exit 2 on a file that can't be
read as a result file.
"""
import argparse
import importlib.abc
import json
import socket
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
BOT_DIR = SCRIPTS_DIR.parent
for _path in (str(BOT_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

# ---------------------------------------------------------------- the guard

# Modules the replay may never load: the Gemini client and what calls it,
# and the HTTP libraries. A name or anything under it (replay_links.py's).
BLOCKED_MODULES = (
    "google.genai", "google.generativeai", "google.ai", "app.ai.client", "app.ai.structured", "app.ai.keys",
    "httpx", "requests", "urllib3", "aiohttp", "grpc", "websockets",
)


class GuardError(RuntimeError):
    """The replay tried to do what it never may: call Gemini or the web."""


def blocked(name: str) -> bool:
    return any(name == b or name.startswith(b + ".") for b in BLOCKED_MODULES)


class _NoGemini(importlib.abc.MetaPathFinder):
    """Refuses to import a BLOCKED_MODULES module, wherever it is asked for."""

    def find_spec(self, name, path=None, target=None):
        if blocked(name):
            raise ImportError(f"replay_zone_scope: importing {name} is refused -- the replay makes no Gemini call "
                              f"and no web request")
        return None


def _no_network(*args, **kwargs):
    raise GuardError("replay_zone_scope: a network connection was attempted -- the replay is offline")


def install_guard() -> dict:
    """The guard on (once): blocked imports refused, socket connections and
    name look-ups raise GuardError. Refuses to start (GuardError) when a
    blocked module is loaded already."""
    loaded = sorted(m for m in sys.modules if blocked(m))
    if loaded:
        raise GuardError(f"replay_zone_scope: {', '.join(loaded)} already imported; run the replay on its own")
    if not any(isinstance(f, _NoGemini) for f in sys.meta_path):
        sys.meta_path.insert(0, _NoGemini())
    socket.socket.connect = _no_network
    socket.socket.connect_ex = _no_network
    socket.create_connection = _no_network
    socket.getaddrinfo = _no_network
    return {"blocked_imports": list(BLOCKED_MODULES), "network": "refused"}


GUARD = install_guard()

# Only now the app's rule (app.config beside it) and the benchmark's run_ok
# and ratio -- none of them a client.
import benchmark_intake as bench  # noqa: E402
from app.intake import zone_scope  # noqa: E402

VERSION = 1
TOOL = "replay_zone_scope"
PRIVACY_NOTE = ("cases are numbered 1..N in the sorted order of every file's case names; no case name, plate, "
                "photo, part row or error text is printed -- counts only")
WRONG = ("wrong_side", "extra")
# A judged suggestion's truth, as counted.
REAL, WRONG_KEY, UNMARKED = "real", "wrong", "unmarked"
COUNTS = (
    "zone", "inside", "no_impact", "outside", "outside_linked", "disagree",
    "inside_real", "inside_wrong", "inside_unmarked",
    "no_impact_real", "no_impact_wrong", "no_impact_unmarked",
    "outside_real", "outside_wrong", "outside_unmarked",
    "outside_linked_real", "outside_linked_wrong",
)


def truth_of(row: dict) -> str:
    truth = row.get("truth")
    return REAL if truth == "real" else WRONG_KEY if truth in WRONG else UNMARKED


# ---------------------------------------------------------------- loading


def runs_of(doc) -> list | None:
    """A result file's case-runs ({"runs"}, or {"results"} before --repeat);
    None when it isn't a result file."""
    if not isinstance(doc, dict):
        return None
    runs = doc.get("runs") if doc.get("runs") is not None else doc.get("results")
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else None


def load(path: Path) -> list[dict]:
    """The file's case-runs. SystemExit(2) when it can't be read as a
    result file (the message names the file, never its content)."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"{TOOL}: {Path(path).name}: not readable as JSON ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(2) from None
    runs = runs_of(doc)
    if runs is None:
        print(f"{TOOL}: {Path(path).name}: not a benchmark result file (no runs)", file=sys.stderr)
        raise SystemExit(2)
    return runs


# ---------------------------------------------------------------- one case-run


def _link_parts(run: dict) -> set[str]:
    return {str(r.get("part")) for r in run.get("link_suggestions") or [] if isinstance(r, dict) and r.get("part")}


def _tally(counts: dict, verdict: str, row: dict, linked: set[str]) -> None:
    counts["zone"] += 1
    counts[verdict] += 1
    truth = truth_of(row)
    counts[f"{verdict}_{truth}"] += 1
    if verdict == zone_scope.OUTSIDE and (row.get("linked_from") or str(row.get("part")) in linked):
        counts["outside_linked"] += 1
        if truth != UNMARKED:
            counts[f"outside_linked_{truth}"] += 1


def run_counts(run: dict) -> dict:
    """One scored case-run's counts (COUNTS) and how it was read: "replayed"
    (a run made at "all": every stored zone suggestion judged here) or
    "live" (made with "impact" on: its record's dropped rows are the
    OUTSIDE ones)."""
    counts = dict.fromkeys(COUNTS, 0)
    impact = zone_scope.impact_zones(run.get("drafted_items") or [])
    linked = _link_parts(run)
    record = run.get("zone_scope") if isinstance(run.get("zone_scope"), dict) else None
    for row in run.get("suggestions") or []:
        verdict = zone_scope.scope_verdict(row, impact)
        if verdict is None:
            continue
        if record is not None and verdict == zone_scope.OUTSIDE:
            # Offered live, yet the rule says no: the replay and the run
            # disagree. Counted as it was: offered.
            counts["disagree"] += 1
            verdict = zone_scope.INSIDE
        _tally(counts, verdict, row, linked)
    if record is not None:
        if sorted(impact) != sorted(z for z in record.get("impact") or [] if isinstance(z, str)):
            counts["disagree"] += 1
        for row in record.get("dropped") or []:
            if not isinstance(row, dict):
                continue
            if zone_scope.scope_verdict({**row, "source": zone_scope.ZONE_SOURCE}, impact) != zone_scope.OUTSIDE:
                counts["disagree"] += 1
            _tally(counts, zone_scope.OUTSIDE, row, linked)
    return {"mode": "live" if record is not None else "replayed", "counts": counts}


def scored(run: dict) -> bool:
    return bench.run_ok(run) and isinstance(run.get("suggestions"), list)


# ---------------------------------------------------------------- summaries


def _mean(values: list[int]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def derived(counts: dict) -> dict:
    """The sums the output reads, from one case-run's (or many's) counts."""
    c = counts
    real = c["inside_real"] + c["no_impact_real"] + c["outside_real"]
    wrong = c["inside_wrong"] + c["no_impact_wrong"] + c["outside_wrong"]
    return {
        "kept": c["inside"] + c["no_impact"],
        "today_real": real, "today_wrong": wrong,
        "kept_real": c["inside_real"] + c["no_impact_real"], "kept_wrong": c["inside_wrong"] + c["no_impact_wrong"],
        "net_offered": -(c["outside"] - c["outside_linked"]),
        "net_real": -(c["outside_real"] - c["outside_linked_real"]),
        "net_wrong": -(c["outside_wrong"] - c["outside_linked_wrong"]),
    }


def _sum(rows: list[dict]) -> dict:
    return {k: sum(r[k] for r in rows) for k in COUNTS}


def summary(rows: list[dict]) -> dict:
    """Case-runs' counts as the output shows them: totals, the means per
    case-run and the precisions."""
    flat = [{**r, **derived(r)} for r in rows]
    total = {**_sum(rows), **derived(_sum(rows))} if rows else {}
    keys = list(COUNTS) + list(derived(dict.fromkeys(COUNTS, 0)))
    out = {"case_runs": len(rows), "totals": total,
           "per_case_run": {k: _mean([r[k] for r in flat]) for k in keys} if rows else {}}
    if rows:
        t = total
        out["precision"] = {
            "today": bench._ratio(t["today_real"], t["today_real"] + t["today_wrong"]),
            "kept": bench._ratio(t["kept_real"], t["kept_real"] + t["kept_wrong"]),
            "dropped": bench._ratio(t["outside_real"], t["outside_real"] + t["outside_wrong"]),
            "inside": bench._ratio(t["inside_real"], t["inside_real"] + t["inside_wrong"]),
            "no_impact": bench._ratio(t["no_impact_real"], t["no_impact_real"] + t["no_impact_wrong"]),
        }
    return out


def case_numbers(files: list[tuple[str, list[dict]]]) -> dict:
    """{case name: "case N"}: every file's case names together, sorted."""
    names = sorted({str(r.get("case")) for _, runs in files for r in runs})
    return {name: f"case {i}" for i, name in enumerate(names, 1)}


def file_entry(name: str, runs: list[dict], numbers: dict) -> tuple[dict, list[dict]]:
    """One file's entry (no case name in it) and its case-runs' counts."""
    rows, by_case, modes = [], {}, set()
    skipped = {"errored": 0, "no_suggestion_detail": 0}
    for run in runs:
        if not bench.run_ok(run):
            skipped["errored"] += 1
            continue
        if not scored(run):
            skipped["no_suggestion_detail"] += 1
            continue
        got = run_counts(run)
        modes.add(got["mode"])
        rows.append(got["counts"])
        by_case.setdefault(numbers[str(run.get("case"))], []).append(got["counts"])
    entry = {"file": name, "mode": "+".join(sorted(modes)) or "none", "skipped": skipped, **summary(rows),
             "cases": {case: summary(by_case[case]) for case in sorted(by_case, key=_case_order)}}
    return entry, rows


def _case_order(case: str) -> int:
    return int(case.split()[-1])


def build(paths: list[Path]) -> dict:
    files = [(Path(p).name, load(Path(p))) for p in paths]
    numbers = case_numbers(files)
    out = {"tool": TOOL, "version": VERSION, "privacy": PRIVACY_NOTE,
           "rule": "app/intake/zone_scope.py scope_verdict (the pipeline's own)", "files": []}
    pooled: list[dict] = []
    for name, runs in files:
        entry, rows = file_entry(name, runs, numbers)
        out["files"].append(entry)
        pooled.extend(rows)
    if len(files) > 1:
        out["all_files"] = summary(pooled)
    return out


# ---------------------------------------------------------------- printing


def _n(value) -> str:
    return "-" if value is None else f"{value:g}" if isinstance(value, (int, float)) else str(value)


def summary_lines(s: dict, indent: str = "  ") -> list[str]:
    if not s.get("case_runs"):
        return [f"{indent}no case-run with suggestion detail"]
    m, p = s["per_case_run"], s["precision"]
    return [
        f"{indent}per case-run (mean): zone suggestions {_n(m['zone'])}, kept {_n(m['kept'])} (inside "
        f"{_n(m['inside'])}, no impact area {_n(m['no_impact'])}), dropped {_n(m['outside'])} (still a linked "
        f"part {_n(m['outside_linked'])})",
        f"{indent}real / wrong per case-run: today {_n(m['today_real'])} / {_n(m['today_wrong'])}, kept "
        f"{_n(m['kept_real'])} / {_n(m['kept_wrong'])}, dropped {_n(m['outside_real'])} / {_n(m['outside_wrong'])}",
        f"{indent}precision: today {_n(p['today'])}, kept {_n(p['kept'])}, dropped {_n(p['dropped'])} (inside "
        f"{_n(p['inside'])}, no impact area {_n(p['no_impact'])})",
        f"{indent}net per case-run (dropped, not still a linked part): offered {_n(m['net_offered'])}, real "
        f"{_n(m['net_real'])}, wrong {_n(m['net_wrong'])}",
    ]


def report_lines(result: dict) -> list[str]:
    lines = [f"{TOOL} v{VERSION}: intake_zone_suggest_scope \"impact\", offline (0 AI calls); rule: {result['rule']}",
             f"privacy: {result['privacy']}"]
    for entry in result["files"]:
        sk = entry["skipped"]
        lines += ["", f"{entry['file']}  ({entry['mode']}; {entry['case_runs']} case-runs, skipped: errored "
                      f"{sk['errored']}, no suggestion detail {sk['no_suggestion_detail']})"]
        lines += summary_lines(entry)
        if entry.get("case_runs"):
            lines.append(f"  disagree (live runs: the record against the rule): {entry['totals']['disagree']}")
            lines.append("  case       runs  zone  kept  dropped  dropped real  dropped wrong  net real  net wrong")
            for case, s in entry["cases"].items():
                m = s["per_case_run"]
                lines.append(f"  {case:<9} {s['case_runs']:>5} {_n(m['zone']):>5} {_n(m['kept']):>5} "
                             f"{_n(m['outside']):>8} {_n(m['outside_real']):>13} {_n(m['outside_wrong']):>14} "
                             f"{_n(m['net_real']):>9} {_n(m['net_wrong']):>10}")
    if "all_files" in result:
        lines += ["", f"all files together ({result['all_files']['case_runs']} case-runs)"]
        lines += summary_lines(result["all_files"])
    return lines


def parse_args(argv=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="replay_zone_scope.py",
                                 description="Offline, 0 AI calls: intake_zone_suggest_scope 'impact' replayed on "
                                             "stored benchmark result files (counts only, cases by number).")
    ap.add_argument("results", nargs="+", type=Path, metavar="RESULT.json", help="benchmark_intake.py result files")
    ap.add_argument("--json", metavar="OUT.json", help="also write the summary as JSON ('-': print it instead)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.json and args.json != "-" and any(Path(args.json).resolve() == p.resolve() for p in args.results):
        print(f"{TOOL}: --json must be another file: the stored results are kept as they are", file=sys.stderr)
        return 2
    result = build(args.results)
    text = json.dumps(result, indent=2, sort_keys=True)
    if args.json == "-":
        print(text)
    else:
        print("\n".join(report_lines(result)))
        if args.json:
            Path(args.json).write_text(text + "\n", encoding="utf-8")
            print(f"\nwritten {args.json}")
    loaded = sorted(m for m in sys.modules if blocked(m))
    if loaded:
        print(f"{TOOL}: GUARD FAILED, loaded {loaded}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
