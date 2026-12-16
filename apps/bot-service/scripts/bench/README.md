# Intake benchmark: running it on the server

`scripts/benchmark_intake.py` runs the real intake pipeline (sorting, then reading, with real
Gemini calls) on the example cases and scores the result against what the surveyors wrote. This
folder holds what runs it on the server and compares two runs:

| file | what it does |
|---|---|
| `run_bench.sh` | on the server, as user `weika`: runs the benchmark for one git ref inside staging's `carlink_staging_api` container, in the staging lane of the shared quota guard, on a scratch database, with a per-run call cap (`BENCH_MAX_CALLS`, 100) and the C3 runner's day check before it starts (both for `benchmark_intake` runs only); copies the result out (any container but staging's `carlink_staging_*` only with `--allow-prod-bench "<why>"`) |
| `compare.py` | before/after table of two result files, with ranges and a noise verdict |
| `consistency.py` | offline: how steady K repeat runs of one setting are -- parts found, each key part's hit rate (all / some / no runs), the list's pairwise Jaccard without and with sides, side flips, extras, suggestions real / wrong by source -- per case ("case 1".., never a plate) and in total, over the complete runs only, beside a baseline set; a table and `--json` |
| `probe_boxes.py` | contract 9: N random evidence boxes of a result drawn on their photos, with an `index.csv` for a person to mark on / off target (run R3) |
| `probe_crops.py` | contract 8 D1: only the sorter, with its damage box, on a few photos of one case; writes the boxes and the close-ups cut from them, to judge the light sorter's boxes before a `--read-crops` run (its docstring has the command) |
| `gate.py` | the owner's gate: PASS or FAIL for each candidate result file against a baseline |
| `replay_sorter_hints.py` | Detection Round 1, offline, 0 calls: what A1 (the sorter's finds as suggestions) and A2 (the strict intact rule) would add on stored case "trails" -- the pipeline's own `app/intake/sorter_hints.find` -- and what A2 does to the linked parts (`links_diff`: old vs strict, rebuilt with `second_look.build_links`, checked against the stored ones); its docstring has the trail format and the flags; made-up fixture: `../fixtures/sorter_hints_sample.json` |
| `replay_zone_scope.py` | offline, 0 calls: `intake_zone_suggest_scope=impact` (only the zone suggestions in the reading's impact area) on stored result files, decided by the pipeline's own `app/intake/zone_scope.py`; per file, live and replayed runs apart, the means per case-run of the zone suggestions kept / dropped / still shown, real / wrong (their stored `truth`) and the net change, per case by number; counts only, no case name (section "Zone suggestions' scope" below) |
| `../test_zone_suggest_scope.py` | offline tests of the switch, the rule, the pipeline end to end (fake Gemini), the profile, the benchmark's record and `replay_zone_scope.py` (made-up files) |
| `../test_benchmark_scoring.py` | offline tests of the scoring (synthetic data, no Gemini) |
| `fallback_trial.py` | C3: the benchmark with each run's `f1` record (what the main read's fallback did) and the forced arm (`--force-main-read-fail both` or `first`: the main read made to fail in the harness, nothing sent); run through `run_bench.sh` with `BENCH_SCRIPT=fallback_trial` |
| `run_fallback_trial.sh` | C3, on the server: the trial's rounds over the evening, each only while the day's quota leaves room (staging lane only) |
| `fallback_report.py` | C3, offline: the trial's outcomes, quality and cost, and its verdict by the pass rule in its header (written before the trial) |
| `../test_fallback_trial.py` | offline tests of the three C3 files (fake Gemini, shims for the server tools) |
| `../test_bench_consistency.py` | offline tests of `consistency.py` and `gate.py --steadiness` (synthetic results; no case name in the output), of `--max-calls` and the seed's record in `ai_settings` (fake Gemini), of the cap reserved at the slot, and of `run_bench.sh`'s cap, day check and container guard (shims) |

## Rules

- **The Gemini key is never handled.** The api container already has it in its environment and
  `docker exec` inherits it. Never `docker inspect`, `printenv` or copy it anywhere.
- **The quota is shared, not bypassed, and never production's.** Production and staging share
  one Gemini key. A run goes in the STAGING lane of the shared quota guard
  (`app/ai/quota_guard.py`: at most 2 requests a minute, only while production keeps 6 of the
  minute free, none once staging has sent 300 that day, production 400, or a light model has
  fewer than 300 left). The benchmark's `STORAGE_DIR/.ratelimit` is a symlink to the container's
  own `/app/storage/.ratelimit`, so its calls count in the same per-minute window as that app's.
- **Every benchmark_intake run has a call cap.** `run_bench.sh` gives the benchmark
  (`BENCH_SCRIPT=benchmark_intake`, the default) `--max-calls BENCH_MAX_CALLS` (100): each try
  is counted at its rate-limit slot before it is sent, and once the run has counted that many,
  every further try is refused there and no new case starts -- tries in parallel threads can't
  pass the cap together (the C3 trial's round cap, `fallback_trial.py --round-cost`, reused).
  Before any code is fetched it reads today's counts with the C3 runner's own check
  (`run_fallback_trial.sh`'s `quota_check`) and refuses to start unless staging's requests so
  far plus the cap fit in `BENCH_DAY_BUDGET` (200), production has sent under
  `BENCH_PROD_QUIET` (250), and every light model of the main, zone, sort (the rescue sort's
  too) and link chains has room for the cap above production's reserve. The other scripts get
  neither: `fallback_trial` has its own cap (`--round-cost`) and its runner's day check,
  `replay_links` sends nothing, and `replay_link_check` is live, bounded only by its
  `--link-check-max-calls` a case (times the stored runs and `--repeat`) and the staging lane's
  own guard. A case-run the cap cut short or never started is an error `stopped: ...`, left out of
  the scores; the result's `call_cap` says what was sent. Never put `--max-calls` in the options:
  a bigger run asks with `BENCH_MAX_CALLS=N`, and the day check needs room for N.
- **Nothing live is written.** The code comes from `git archive` (the checkout in
  `/opt/carlink-staging` is never switched); the database and storage are scratch folders under
  `/tmp/bench/LABEL` in the container.
- **PII stays out of git and backups.** The photos, `key.json`, the report spreadsheets, the
  results and logs hold real plates and chassis numbers. They live only in `~/carlink-bench`
  (mode 0700) and in the container's `/tmp/bench` (0700).

## One-time setup

`~/carlink-bench` on the server:

```
~/carlink-bench/
  cases/<folder>/...   1600 px copies of each case's photos; <folder> = the case's "folder" in key.json
  key.json             the answer key (example_case/_benchmark/key.json on the owner's PC)
  reports/             the CL report spreadsheets (any layout; matched to a case by plate, else by folder name)
  run_bench.sh         this script (see "Get the runner")
  code/ out/ *.log     written by run_bench.sh
```

`cases/` and `key.json` have been there since the 2026-11-05 run. Copy the reports up from the
PC once (the names have spaces: quote them), then `chmod 600 ~/carlink-bench/reports/*`.

Copy the inputs into the container. A deploy that recreates `carlink_staging_api` empties its
`/tmp`, so this must be done again after a staging deploy. `run_bench.sh` checks for the inputs and
prints these lines if any is missing:

```
docker exec carlink_staging_api sh -c 'mkdir -p /tmp/bench && chmod 700 /tmp/bench'
docker cp ~/carlink-bench/cases    carlink_staging_api:/tmp/bench/cases
docker cp ~/carlink-bench/key.json carlink_staging_api:/tmp/bench/key.json
docker cp ~/carlink-bench/reports  carlink_staging_api:/tmp/bench/reports
```

## Get the runner

```
git -C /opt/carlink-staging fetch origin master
git -C /opt/carlink-staging show FETCH_HEAD:apps/bot-service/scripts/bench/run_bench.sh > ~/carlink-bench/run_bench.sh
chmod 700 ~/carlink-bench/run_bench.sh
```

## Run

```
tmux new -s bench          # an SSH drop would kill the copy-out step (the run itself carries on in the container)
bash ~/carlink-bench/run_bench.sh LABEL GIT_REF [benchmark_intake.py options]
```

- `LABEL`: the run's name (letters, digits, `.` `_` `-`; not `cases`, `reports`, `out`...). It
  names `~/carlink-bench/out/LABEL.json` and `LABEL.log`. Reusing a label replaces its scratch
  folder and result.
- `GIT_REF`: a branch, tag or commit on `origin`. The result records it with the commit
  (`--ref "GIT_REF@sha"`).
- Options go on to the benchmark: `--repeat N`, `--only "<case name>"` (repeatable),
  `--models CHAIN`, `--triage-models CHAIN`, `--keep-photos`, and the model settings
  (below): `--thinking-level-read`, `--thinking-level-sort`, `--image-resolution`,
  `--read-tools`.

Examples:

```
# baseline: master's pipeline (this branch is master + the harness), 3 runs per case
bash ~/carlink-bench/run_bench.sh baseline-3x feat/bench-harness --repeat 3

# a branch that doesn't carry the harness: overlay it from feat/bench-harness
BENCH_HARNESS_REF=feat/bench-harness bash ~/carlink-bench/run_bench.sh a1-3x feat/detection-wording --repeat 3

# reading model A/B on the same frozen sort
bash ~/carlink-bench/run_bench.sh read-36 feat/bench-harness --repeat 3 --models gemini-3.6-flash

# the lite reader thinking more, its close-ups at 2240 tokens
bash ~/carlink-bench/run_bench.sh lite-medium master --repeat 3 --models gemini-3.5-flash-lite \
    --thinking-level-read medium --image-resolution 'damage=ultra_high,tyre=ultra_high,overview=medium'
```

Environment overrides: `BENCH_HARNESS_REF` (above), `BENCH_NO_SORT_CACHE=1` (sort afresh every
run, to measure sorting itself), `BENCH_REPO` (`/opt/carlink-staging`), `BENCH_CONTAINER`
(`carlink_staging_api`), `BENCH_LANE` (`staging`), `BENCH_HOME` (`~/carlink-bench`),
`BENCH_MIN_FREE_GB` (5), `BENCH_MAX_CALLS` (100: the run's call cap), `BENCH_DAY_BUDGET` (200:
staging's requests today at most, the cap included), `BENCH_PROD_QUIET` (250: no run once
production has sent that many today). The staging lane stays the default (since review M5):
it is the only lane where a benchmark can't take production's share of the one key, and the
only one the day check can read. Any `BENCH_CONTAINER` that is not staging's (`carlink_staging_*`:
`carlink_api`, `carlink_telegram_bot` and production's others) or `BENCH_LANE=prod` is refused
unless the first option is `--allow-prod-bench "<why>"`; there the cap alone applies.

What `run_bench.sh` does, in order:

1. Checks the label, the ref and the cap, that it isn't root, that no other run is going (a lock:
   two runs would share one quota window), that the container is running and has the shared
   quota folder (the staging lane), that Docker's disk has 5 GB free (the app refuses uploads
   under 3 GB), and that the inputs are in the container; then (the benchmark, staging lane)
   today's quota: no room for the cap, no run.
2. `git fetch origin GIT_REF` and `git archive` of `apps/bot-service` into
   `~/carlink-bench/code/LABEL` (umask 077); with `BENCH_HARNESS_REF`, `benchmark_intake.py`
   and `scripts/bench/` from that ref on top. A `benchmark_intake.py` without `--max-calls` is
   refused (overlay the harness from master).
3. Empties `/tmp/bench/LABEL` and `/tmp/bench/code/LABEL` in the container, `docker cp`s the
   code in, and links `/tmp/bench/LABEL/storage/.ratelimit` to `/app/storage/.ratelimit`.
4. `docker exec -e BENCHMARK_SCRATCH=1 -e GEMINI_QUOTA_LANE=staging
   -e DATABASE_URL=sqlite:////tmp/bench/LABEL/run.db -e STORAGE_DIR=/tmp/bench/LABEL/storage
   carlink_staging_api python .../benchmark_intake.py --cases /tmp/bench/cases
   --key /tmp/bench/key.json --reports /tmp/bench/reports --sort-cache /tmp/bench/sortcache
   --out /tmp/bench/out/LABEL.json --label LABEL --ref ... [options] --max-calls 100`,
   the output also going to `~/carlink-bench/LABEL.log`. Ctrl-C stops the process inside the
   container too (`docker exec` alone would leave it running).
5. Copies `/tmp/bench/out/LABEL.json` to `~/carlink-bench/out/` (0600), even after a failed or
   stopped run: the benchmark rewrites the file after every case run.

Cost and time, from the 2026-11-05 numbers: one round of the four cases is about 26 Gemini calls
without the sort cache (22 sorting batches of 12 photos, 4 reading calls) and 5-6 minutes;
with the cache filled, 4 calls and about 2 minutes. `--repeat 3` from an empty cache: about 34
calls, 10 minutes, plus waits when the live app is busy. Zone mode (production's) costs more: the
C3 trial measured about 30-40 requests a round of the four cases with the cache filled, so the
default cap of 100 holds about `--repeat 2`; for more repeats raise `BENCH_MAX_CALLS` (the day
check must have room) or run a round a day and pool the files (`consistency.py` and
`join_runs.py` take several).

## The model settings

`app/config.py` has one setting per kind of reading call, all unset by default. Unset, a
setting sends nothing: the request is byte for byte what it was before they existed, so a run
without these flags measures what production does today. Each flag sets one for the run, and
the result file keeps them under `ai_settings` (compare.py prints them beside each label).

| flag | setting | what it sends |
|---|---|---|
| `--thinking-level-read LEVEL` | `gemini_thinking_level_read` | `generation_config: {thinking_level}` on the reading call (and the Telegram bot's drafting, the same call) |
| `--thinking-level-sort LEVEL` | `gemini_thinking_level_sort` | the same on the sorting calls; a sort cache folder of its own |
| `--image-resolution SPEC` | `gemini_image_resolution` | `"resolution"` on each image of the reading call, by the photo's kind |
| `--read-tools code_execution` | `gemini_read_tools` | `tools: [{type: code_execution}]` on the reading call (Agentic Vision trial) |

- LEVEL: `minimal`, `low`, `medium` or `high` for every model of the chain, or per model:
  `gemini-3.5-flash-lite=medium`, or `low,gemini-3-flash-preview=high` (the bare level for the
  models not named). A model given a level it refuses (gemini-3.8-flash has no `minimal`)
  fails that try with a 400 and the chain moves on, as on any other error. Defaults per
  Google: gemini-3.5-flash-lite `minimal`, gemini-3-flash-preview `high`.
- SPEC: `kind=resolution` pairs, `*` for every other kind, e.g.
  `damage=ultra_high,tyre=ultra_high,overview=medium`. Kinds are the sorter's
  (`app/ai/triage.PHOTO_KINDS`) plus `unsorted`; resolutions `low`, `medium`, `high`,
  `ultra_high` (280, 560, 1120, 2240 tokens a photo on Gemini 3; unset is Gemini's default,
  1120). It reaches the request only where the reading's image builder passes each photo's
  kind (`structured.image_part(path, kind=...)`); each call's `images` in the result shows it.
- `code_execution` with a JSON schema is a preview feature on Gemini 3 and Google documents
  image zoom/crop for Gemini 3 Flash only: try it on each model with `smoke_schemas.py --live
  --read-tools code_execution` first. A try that used it counts `code runs`.

Each run's `ai_calls` lists every Gemini call: purpose, the model that answered, seconds,
tries, prompt / output / thinking tokens (when Google reports them), code runs, and the
images it sent by resolution. The log prints one line per reading call.

## The fair score

The strict `parts` score is unchanged. Next to it, `parts_fair`:

- **neighbour, half a part**: a drafted part on the same side next to a key part the strict
  score missed -- front fender, front door, rear door, rear quarter in a row; the sill and
  either door; the wheel-arch liner or trim and the fender (front) or quarter (rear); the
  arch liner and the wheel at the same end; and, for the parts contract 6 splits out, the
  arch trim and the liner, the tyre and the wheel. Not an extra. One neighbour per key part.
- **Other named like a key part**: an "Other / Not Listed" item whose name
  (`other_part_name`) shares a word of five letters or more (not front, right, upper, lower,
  inner, outer, centre) with a key part's surveyor wording is not an extra.
- **contradicted** (with `--reports`): a drafted part whose every line in the held-out report
  (same family, side and end of the car) says Serviceable -- the surveyor looked and passed
  it. A flag; no number changes.

`fair_found`, `fair_visible_found`, `fair_extra`, `neighbour`, `other_named` and
`contradicted` are metrics like the others (summary, compare.py).

### Rescore a stored result

```
python scripts/benchmark_intake.py --rescore out/a1-3x.json --key key.json [--reports reports/] [--out a1-3x-rescored.json]
```

Scores every run of a result file again -- strict and fair -- from the drafted items it
kept, against the key (and each case's report). No Gemini call, no database, no
`BENCHMARK_SCRATCH`; the stored file is never written (`--out` must be another file). Runs
from before `drafted_items` existed are scored from `drafted_parts`; their Other items have no
name, so they stay extras. A run whose strict score comes out different was scored with an
older key: the console says how many.

It also scores the found parts' detail again (sides, zones, and Replace / Repair with
`--reports`: see below). Conditions and Annex A are kept as stored -- except Annex A when
`--reports` comes with a scratch database: `--scratch DIR` (or `BENCHMARK_SCRATCH=1` with
`DATABASE_URL` pointing at one). Then prefill builds Annex A again from each run's drafted
items, the history being the other reports as in a run, and its lines and prices are scored
as a run scores them -- still no Gemini call. Files from before the prices existed get them
this way:

```
python scripts/benchmark_intake.py --rescore out/l3-lite.json --key key.json --reports reports/ \
    --scratch /tmp/rescore-l3 --out l3-lite-rescored.json
```

## The found parts in detail (contract 8)

Each run carries, beside the strict and fair scores:

- **`part_sides`**: every key part with a side (Left / Right in its name) that the strict
  score placed -- right (drafted on its side), undetermined (found by a "(side undetermined)"
  name) or wrong (the strict `wrong_side`) -- and whether the drafted side was *inferred*:
  placed by the pipeline from the sorter's photo areas (`side_inferred`), not read.
- **`part_remarks`** (with `--reports`): Replace or Repair on every key part found, the
  drafted `remarks` against the surveyor's: agree, disagree, or unsure (left null). The firm
  writes a part it repairs rather than renews with the *condition* "Repair" (the line
  disallowed at 100%); its Remarks column says "Replace" on those lines too, or is blank on a
  whole report. So the surveyor's verdict is the condition of the part's first damage line
  (`surveyor_condition`): Repair, else Replace. A key part may say `"remarks"` itself (key v2
  doesn't); that comes first.
- **`part_zones`**: found, wrong side and missed key parts by where each sits -- front,
  rear, left, right, other, one zone a part so the zones add up to the score: a flank part
  (door, fender, quarter panel, sill, mirror, wheel, tyre, arch) is its side's even at a
  corner; any other part its end's (a headlamp front, a tail lamp rear); a part at both ends
  or neither (a parking sensor, the roof, the underbody) other. Extras by where they would sit.
- **`annex_a` prices** (with `--reports`): the W/shop Est and adjusted totals of the Annex A
  built from the drafted parts against the surveyor's, for the whole sheet (a missed or an
  extra line shows in them), and of the matched lines how many have a price and how many are
  within 10% of the surveyor's W/shop Est -- the column prefill writes; the adjusted cost is
  the surveyor's decision on it. Lines that share a wording (LH and RH) are added up.

## The gate

```
python3 scripts/bench/gate.py ~/carlink-bench/out/BASE.json ~/carlink-bench/out/CAND.json [CAND2.json ...] [--key key.json] [--steadiness]
```

A setting is turned on only when its candidate passes, against the baseline, on the
summary's TOTAL (each run the sum over the cases, the mean over the complete runs):

- parts found, mean, above the baseline's mean;
- wrong sides, mean, at most the higher of the baseline's and 2.5;
- extras, mean, at most the baseline's + 2.

The measure is the **strict** parts score -- the one the numbers in contract 8 were taken
with (rescored on key v2: light 14 [13-15] / 2.5 / 2, strong 25 / 0 / 5; the fair score would
give the strong one 25.5 / 0 / 4). gate.py prints one table -- runs (complete/all), found,
wrong sides, extras, calls, seconds and prompt tokens per case -- then for each candidate
PASS or FAIL with its three checks and compare.py's noise verdict on each: a PASS whose found
is "inside noise" has not shown a real gain. A measure missing on either side (no complete
run) fails, and so do files scored on keys of a different size: `--key` scores every run's
strict parts again on one key first. Exit status 0 when every candidate passes. It prints no
case names.

`--steadiness` (off by default; without it the gate is the three checks above) adds two
checks from `consistency.py`: the damage list's steadiness over repeat runs, without sides and
with sides (for each pair of complete runs, the mean over the cases of the two lists' Jaccard).
A candidate FAILS one when its range over its pairs of runs lies wholly below the baseline's --
it dropped by more than the noise, compare.py's rule -- or when either file has fewer than 3
complete runs (one pair: the noise unknown).

## Consistency: the same photos, the same answer?

```
python3 scripts/bench/consistency.py ~/carlink-bench/out/RUN-1.json [RUN-2.json ...] \
    [--baseline ~/carlink-bench/out/BASE.json [BASE-2.json ...]] [--key ~/carlink-bench/key.json] [--json OUT.json]
```

The files given first are ONE setting run K times (one file with `--repeat K`, or a file a
round, pooled as `join_runs.py` pools them: files of different git refs, model chains or
`ai_settings` are refused unless `--force`); `--baseline` takes another set the same way and
shows it beside. Seeded and unseeded runs are two settings: a result records `gemini_seed` in
its `ai_settings` while `GEMINI_SEED` is on (from the container's env or `--set gemini_seed=...`),
so they are refused as one set too. Offline, 0 Gemini calls. Per case and in TOTAL, every
measure is over the **complete runs only** (the runs in which every case scored): a case's
scored run in a run where another case errored or was stopped (the call cap stops the last
cases of the last run) is left out, counted, and warned about -- a case scored once in three
runs can't count as "found in all runs" on that one run.

- parts found, wrong sides, extras: mean [min-max] over the runs (the strict score);
- each key part's hit rate: found in all runs, in some, in none (as the strict score matched
  it; a wrong side is shown, not counted);
- steadiness: the mean Jaccard over every pair of runs of the damage list (the drafted parts:
  the list the AI puts on the report, not the suggestions), without sides and with sides --
  1 is the same list every run; TOTAL per pair of complete runs, the mean over the cases;
- side flips: a part drafted Left in one run and Right in another; and parts whose side was
  "(side undetermined)" in some runs and placed in others (a coarser undetermined name counts
  for each placed part it stands for, as the strict score matches it: "Door (side
  undetermined)" for "Left Front Door");
- the extras that came back, and in how many runs;
- suggestions, as far as the result records them: real against wrong, and the precision of
  each source. A run since contract 9 keeps each suggestion with its `truth` (real, wrong side,
  extra against the key) and the item's `source` (`zone`, `other_side`, `sorter`; the linked
  parts, `link`, in `link_suggestions` since contract 10). A file from before keeps only the
  second look's counts (`parts_with_second_look`): real and wrong, no source. A row with no
  source is counted under "(source not recorded)", and the output says when no row has one.

With a baseline it also says whether the steadiness moved beyond the noise (the same rule as
`gate.py --steadiness`). **No case name is printed**: the names in a result are plates, so the
cases are "case 1".."case N" in the sorted order of their names, the same numbers in both sets
(the output says so); nor are error texts, file names, VINs or people's names. `--json OUT.json`
writes the same summary as JSON (`--json -` prints it instead of the table).

## Zone suggestions' scope

```
python3 scripts/bench/replay_zone_scope.py ~/carlink-bench/out/RUN.json [MORE.json ...] [--json OUT.json | --json -]
```

Offline, 0 Gemini calls (it refuses to import the Gemini client or open a connection). What
`INTAKE_ZONE_SUGGEST_SCOPE=impact` does to the zone-only suggestions (option B): a zone suggestion
is offered only when a zone read that found it also found a part on the reading's list as drafted,
before the side resolver (the impact area); with no impact area at all, every zone suggestion is
kept. Each is judged by `app/intake/zone_scope.py`, the function the pipeline decides with. Every
option B run keeps its impact zones as the rule takes them (`zone_impact`); an older file's are
rebuilt from its stored list (after the side resolver; counted, `impact_rebuilt`).

Live and replayed runs are summed apart, never pooled:

- **replayed** (a run made at "all"): each stored zone suggestion -- what "all" showed -- judged
  again. One dropped is "still shown" only with the run's linked parts "on" (a link joined to it, or
  a shown linked part naming it or its twin).
- **live** (made with `--set intake_zone_suggest_scope=impact`): read from the AI draft's
  `zone_scope` record, each suggestion not offered judged by the benchmark after everything the run
  shows (`truth`: real, wrong_side, extra; `still_shown` when a shown suggestion, sorter's find or
  linked part names it or its twin; `listed`, `joined`, `past_cap` when "all" would not have
  offered it either -- those are counted apart, `dropped_not_in_all`, not as zone suggestions). A
  record that disagrees with the rule is counted (`disagree`, should be 0).

The net change leaves the still-shown out. Per file and mode: the means per case-run of the zone
suggestions judged, kept (inside / no impact area), dropped, their real and wrong, the
precisions, and the net change (offered, real, wrong), with a table per case ("case 1".."case
N"). Counts only: no case name, photo, part or error text. Limits: a dropped suggestion frees a
place under the 16-suggestion cap and may come back as a sorter's find (a live run sees both); a
linked part joined to a dropped one shows as its own, against the linked parts' caps, and can push
another off (compare `link_shown` / `link_real` between arms); with `intake_zone_wrong_end=keep`
an E11 twin hidden behind a dropped one shows. The switch stays off on both stacks until a staging
arm measures it.

## C3: the main read's fallback trial

F1 (`intake_main_read_fallback=zones`): when the main read fails because Google is busy (503)
or slow (timeout), the zone reads' finds become the list (every row "Check") instead of a
failed run. The trial measures it in the staging lane, without touching the staging stack's
settings (each round passes `--set intake_main_read_fallback=zones --set intake_parallel_reads=off`):

- **live rounds**: real busy failures. With B2 off, a run is the same with F1 off up to the
  main read's failure, so the same runs give the failures with F1 off and on.
- **forced rounds**: the main read fails in the harness (nothing sent), so every case gets the
  zones-only list, scored against the live rounds' normal reads.

The app code must have C3's fixes (the second try asks each model of the chain once; a skipped
last model doesn't stop F1; the run log marks a zones-only list): `fallback_trial.py` checks
and stops the first round before any case otherwise. Until they are merged and deployed to
staging (F1 off there), pass `--code-ref feat/c3-fallback-trial`.

```
# get the runner and the round script from the branch (once, or after a change)
git -C /opt/carlink-staging fetch origin feat/c3-fallback-trial
git -C /opt/carlink-staging show FETCH_HEAD:apps/bot-service/scripts/bench/run_bench.sh > ~/carlink-bench/run_bench.sh
git -C /opt/carlink-staging show FETCH_HEAD:apps/bot-service/scripts/bench/run_fallback_trial.sh > ~/carlink-bench/run_fallback_trial.sh

# the checks and the plan, then an evening in tmux
bash ~/carlink-bench/run_fallback_trial.sh --harness-ref feat/c3-fallback-trial --code-ref feat/c3-fallback-trial --forced-rounds 4 --dry-run
bash ~/carlink-bench/run_fallback_trial.sh --harness-ref feat/c3-fallback-trial --code-ref feat/c3-fallback-trial --forced-rounds 4

# the verdict (exit 0 only on PASS)
python3 ~/carlink-bench/code/LABEL/apps/bot-service/scripts/bench/fallback_report.py ~/carlink-bench/out/c3-*.json --key ~/carlink-bench/key.json
```

The pass rule is in `fallback_report.py`'s header; it may be made stricter before the first
round, never looser after it. Nothing to switch back afterwards.

**One version** (review H1). The runner resolves `--code-ref` and `--harness-ref` to full commit
hashes once, at the start (the dry run too: a ref that doesn't resolve stops it there), and every
round runs those hashes, never a branch name fetched again. Each result file records them, with
the detection profile's id and values, in its `c3` record. `fallback_report.py` refuses (exit 2,
saying which files differ and how) to pool files whose code, harness or settings differ, or that
have no hashes; the verdict line names the code and harness it is for. A trial on new code starts
with a new `--tag` (or the old files moved away).

**Cost** (review M3). A round costs about 30-40 requests in quiet hours; that is an estimate, not
a limit. The limit is `--round-cost` (60): `fallback_trial.py` counts every request at its
rate-limit slot, before it is sent, and once the round has counted that many, starts no new case
and refuses every further try there, nothing sent -- tries in parallel threads can't pass it
together. (A slot whose call then gives up at its deadline before sending stays counted: the
count can be one high there, never low.) A case cut short or never
started is "stopped", counted in the report; above 10% of the case-runs the verdict is NOT PROVEN
(rule S2). The cap stops the costliest runs first, and a busy failure F1 can't rescue costs the
most, so a stopped run is never simply dropped (re-review R2-H1): a live one stopped after its
main read failed busy counts as a busy event F1 did NOT make ready, a stopped forced one as a
forced run without a list (Q0). Only a stopped run with no busy failure yet is left out. If that
makes the trial fail or NOT PROVEN for want of room, raise `--round-cost`; don't drop the runs.
Before each round the runner reads the day's real counts (`--trial-budget`, `--prod-quiet`,
every light model's room above production's reserve) and keeps room for `--round-cost` or the
most a round has really sent (staging's day count before and after it), whichever is more; a
round that really sent more than twice `--round-cost` stops the trial, logging the round's own
count beside staging's. Any other use of staging during a round (an acceptance check, another
bench) counts in staging's day count as the round's: the checks keep more room and the trial may
stop early -- the safe side, never an overspend; run the trial when nothing else uses staging.
A recreated staging container loses its sort cache: the next round sends about 22 more requests
for the sort.

**Quota-limited runs** (review M1). A run is left out as quota-limited only when a light model the
trial depends on was refused or spent for the day. A skip of a model the staging lane never sends
to (no known daily limit: the strong model, whose day production may have used up) does not
count.

**Forced runs without a list** (review M2). Every forced run is counted: one where F1 made no
list counts against rule Q0 (more than 10% of the forced runs: FAIL), not left out.

**Known limit** (review L11). S1's "acted on a failure that wasn't busy or a timeout" reads the
app's own `busy` flag on each try (`is_overloaded`: status 503, or the words of Google's busy
error). The trial shows F1 acts consistently with that flag, not that the flag itself is right: a
non-503 error whose text says "UNAVAILABLE" would count as busy. `scripts/test_enh_fixes.py`
covers the classification offline.

## On a PC

The same script runs on Windows. Nothing is shared with the server: the rate-limit window is
the scratch folder's own, so with the company key the live app's per-minute quota is not
counted -- run outside working hours, or with your own key. PowerShell, from
`apps/bot-service`, with the venv:

```
$env:GEMINI_API_KEY = "<the key>"          # this process only; never in a file
$env:PYTHONIOENCODING = "utf-8"
$ex = "C:/Users/weika/OneDrive/Desktop/carlink-system-master/example_case"
python scripts/benchmark_intake.py --scratch C:/bench/lite-medium `
    --cases $ex --key $ex/_benchmark/key.json --reports $ex --sort-cache C:/bench/sortcache `
    --out C:/bench/out/lite-medium.json --repeat 3 --models gemini-3.5-flash-lite --thinking-level-read medium
```

- `--scratch DIR` puts the run's database (`DIR/run.db`) and storage in DIR and stands for
  `BENCHMARK_SCRATCH=1`; it refuses when the app is already loaded on another database.
- `BENCH_CASES`, `BENCH_KEY`, `BENCH_REPORTS`, `BENCH_SORT_CACHE` give the defaults of
  `--cases`, `--key`, `--reports`, `--sort-cache`.
- `example_case` holds each case's photo folder under the key's `folder` names, and their
  CL reports beside the photos: `--reports` finds them by plate. The photos there are the
  camera originals; the app reads the 1600 px previews it makes of them, as on the server.
- The sort cache starts empty on a PC: the first run sorts every photo (about 22 calls).

## The sort cache

`/tmp/bench/sortcache` keeps each photo's sorting result by its sha256, in a folder per sorting
setup: the triage model chain, `app.ai.triage.SORT_PROMPT_VERSION` ("v0" when the module has
none), a fingerprint of the sorting prompt and schema, and the sorting thinking level when
one is set (unset, the folder is the one filled before the setting existed). The first run of a setup sorts and
fills it; every later run with the same setup -- any label, any branch whose sorting is
unchanged -- takes the same sort and makes no sorting call. Reading changes are then measured
without sorting's variance, and the run is much cheaper. A branch that changes the sorting
prompt or its area list gets a new folder automatically (the fingerprint), so it is never
handed sorts made by the old prompt. Note that the frozen sort is whichever models answered
on the first run (see its `accounting`).

## Compare

```
python3 ~/carlink-bench/code/LABEL/apps/bot-service/scripts/bench/compare.py \
    ~/carlink-bench/out/BEFORE.json ~/carlink-bench/out/AFTER.json [--all] [--total-only]
```

For each metric: before and after as `mean [min-max]` over the runs, the change in the mean,
and a verdict. Gemini varies from run to run, so ranges that overlap are **inside noise**;
ranges that don't are **UP** or **DOWN**, marked better or worse where the metric has a
direction. With one run on either side there is no range: the verdict says
`1 run: noise unknown`. Older result files (`{"results", "totals"}`, e.g. the 2026-11-05
baseline) are read too. The per-case tables name the cases (plates): `--total-only` leaves them
out when the output is to be pasted anywhere.

## The result file

```
{
  "label": "baseline-3x",
  "git_ref": "feat/bench-harness@<sha>",
  "args": {...the command line...},
  "models": {"model_chain": "...", "triage_model_chain": "..."},
  "ai_settings": {"thinking_level_read", "thinking_level_sort",
                  "image_resolution", "read_tools",           # null: unset, nothing sent
                  "gemini_seed"},                             # only while GEMINI_SEED is on (env or --set)
  "sort_cache": {"dir", "triage_model_chain", "sort_prompt_version", "prompt_fingerprint"} | null,
  "call_cap": {"max_calls", "sent", "refused", "stopped"},     # only with --max-calls
  "started": "...", "finished": "...",
  "runs": [ one per case per repetition: everything the earlier versions wrote per case
            (parts, parts_with_checklist, checklist, vehicle, calls, answered_by, photos, read,
            kinds, read_kinds, damage_photos_read, sorted_photos, drafted_parts, sort_seconds,
            read_seconds, error) plus
            rep, drafted_items (part, damage_type, condition, condition_tokens, remarks,
            severity, ai_confidence, side_inferred when present),
            parts.matched / parts.side_undetermined,
            accounting {purpose: {calls, failed_calls, seconds, attempts, outcomes, slot_wait_s,
                                  n_429, wait_429_s, by_model {model: {attempts, answered,
                                  seconds, outcomes, [tokens]}}, [tokens]}},
                       [tokens] = prompt_tokens, output_tokens, thought_tokens, tool_calls
                       when Google reported them,
            ai_calls [{purpose, model, ok, seconds, attempts, [tokens], images {resolution: n}}],
            parts_fair {expected, visible_expected, found, visible_found, fair_found,
                        fair_visible_found, neighbour [[drafted, key part]],
                        other_named [[name, key part]], strict_extra, extra, fair_extra,
                        contradicted [[drafted, report wording]] | null},
            sort_cache {hits, misses, stored},
            sorter {tagged_photos, tagged_in_key, label_precision, key_parts,
                    key_parts_photographed, photographed_recall, key_photos, key_photos_read,
                    selection_coverage, not_photographed, photographed_not_read, ...},
            conditions {scored, exact, first_token, token_hits, tokens, token_recall,
                        drafted_conditions, firm_words_only, firm_words_share,
                        words_not_in_firm_reports, details [...]},
            annex_a {real_lines, rows, priced, unpriced, covered, coverage, extra,
                     canonical_rows, canonical_names, perfect_rows, perfect_covered,
                     perfect_coverage, price_total, report_price_total, price_diff,
                     adjusted_total, report_adjusted_total, adjusted_diff, matched_priced,
                     within_10pct, matched_abs_diff, perfect_price_diff, perfect_within_10pct},
            part_sides {sided_found, right, wrong, undetermined, right_inferred,
                        wrong_inferred, details [{part, drafted_as, side, inferred}]},
            part_remarks {scored, agree, disagree, unsure, surveyor_repair, repair_agree,
                          details [{part, drafted_as, surveyor, drafted, verdict}]},
            part_zones {front|rear|left|right|other: {expected, found, wrong_side, missed,
                                                      extra, missed_parts}},
            zone_impact [zone:...],                                   # option B runs
            zone_scope {scope, impact, inside, no_impact, outside,       # only with
                        dropped [{part, key, confidence, found_by,       # intake_zone_suggest_scope
                                  verdict, truth}]} ],                   # impact
  "summary": {
    "cases_n", "reps", "complete_reps": [1, 2, 3],
    "cases": {"<case>": {"runs", "errors", "metrics": {metric: {mean, min, max, n}}}},
    "total": {metric: {mean, min, max, n}},     # per complete repetition, the sum over cases
    "errors": [{case, rep, error}],
    "accounting": {...merged over every run...},
    "sort_cache": {hits, misses}
  }
}
```

## What the numbers mean

| metric | meaning |
|---|---|
| `found`, `visible_found` | key parts the drafted damage list names (a "(side undetermined)" name counts for its family); visible = the key's non-hidden parts |
| `extra`, `wrong_side` | drafted parts not in the key; a key part named on the wrong side (not counted as found) |
| `fair_found`, `fair_visible_found`, `fair_extra` | the fair score (above): found plus half a part per neighbour; extras less neighbours and Other items named like a key part |
| `neighbour`, `other_named`, `contradicted` | neighbours credited; Other items not counted as extra; drafted parts the report passed as Serviceable |
| `read_tok_in`, `read_tok_out`, `read_tok_think`, `read_code_runs` | the reading call's prompt, output and thinking tokens and code runs (also `sort_tok_*`, `look_tok_*`) |
| `side_undetermined` | drafted "(side undetermined)" names |
| `facts_ok` | vehicle facts read right, of 7 (none of the four photo sets has a log card: 5 is the ceiling) |
| `photos_read`, `sort_s`, `read_s` | photos sent to the reading call; seconds of each stage |
| `calls`, `attempts`, `n_429`, `wait_429_s`, `slot_wait_s` | Gemini calls and model tries; 429s and the seconds waited on the delay Google asked for; seconds waited for a slot in the rate-limit window. Per purpose and model in `accounting` |
| `label_precision` | photos the sorter tagged with a part, whose part is in the key |
| `photographed_recall` | key parts at least one photo is tagged with |
| `selection_coverage` | key-part photos that reached the reading call |
| `cond_exact_rate`, `cond_first_token_rate`, `cond_token_recall` | for found key parts with a surveyor condition (the held-out report's Annex A line of the part's `surveyor` wordings; the first one not Necessary/Serviceable): the drafted `condition` (else `damage_type`) is the same "/" words; has the same first word; contains the surveyor's words |
| `cond_firm_share` | drafted conditions that use only words found in the firm's reports' Condition column |
| `annex_coverage` | the held-out report's Annex A lines covered by the Annex A that prefill (`prefill_annex_a`) builds from the drafted list, with the other reports as history (leave-one-out, matched as `eval_parts_kits._matched`) |
| `annex_extra`, `annex_unpriced`, `annex_canonical` | row wordings that match no real line; rows without a price; rows named exactly like a taxonomy part, which the firm never writes (target 0) |
| `annex_perfect_coverage` | the same with the report's own damaged parts as the damage list: the ceiling that history allows |
| `annex_price_diff`, `annex_price_diff_rate`, `annex_adjusted_diff` | the Annex A's W/shop Est total less the surveyor's (and as a share of it), and the same of the adjusted totals: below 0 when lines are missed or unpriced |
| `annex_matched_priced`, `annex_within_10`, `annex_within_10_rate`, `annex_price_abs_diff` | matched lines with a price; within 10% of the surveyor's W/shop Est (and the share of the matched lines); the sum of the matched lines' differences either way |
| `annex_perfect_within_10` | matched lines within 10% with the report's own damaged parts as the damage list |
| `sided_found`, `side_right`, `side_undetermined_found`, `side_right_rate` | found key parts with a side; drafted on the right side; found by a "(side undetermined)" name; right of those with a side (wrong ones: `wrong_side`) |
| `side_right_inferred`, `side_wrong_inferred` | of those, the side placed from the sorter's areas, not read |
| `remarks_scored`, `remarks_agree`, `remarks_disagree`, `remarks_unsure`, `remarks_agree_rate` | found key parts the surveyor's Replace / Repair is known for; the drafted remarks the same, the other, or null |
| `remarks_repair`, `remarks_repair_agree` | of them, the surveyor's Repairs, and those drafted Repair |
| `zone_<zone>_found`, `zone_<zone>_expected`, `zone_<zone>_extra`, `zone_<zone>_recall` | per zone (front, rear, left, right, other): key parts found, in the key, extras there, found of expected |
| `tok_in`, `total_s` | prompt tokens of every kind of call; the case's seconds (sorting + reading + second look) |

Totals add the cases up within each complete repetition (a repetition in which some case
errored is left out of the totals and listed under `errors`); ratios are worked out from the
summed counts, not averaged over cases. With `--reports`, the history (past report lines) in
the scratch database is set to "every report but this case's own" before each case is read as
well as before it is scored, so a reading step that consults past cases is leave-one-out too.

## Contract 9: the evidence and the re-check

The flag (in the result's `ai_settings` only while it acts; the default sends today's
requests):

| flag | setting | what it does |
|---|---|---|
| `--zone-evidence reason\|reason_box` | `intake_zone_evidence` | the zone reads also give each find's reason (and box); needs `--read-mode zones` |

The re-check of the suggestions (the Decisions API and its lite fallback: `--check` and its
tuning flags, and `replay_check.py`, runs R4 / R5) was retired in Dec 2026, after its runs
failed. A result file from before keeps its verdicts, and the `chk_*` metrics below still
score them.

Every run keeps its suggestions in detail (`suggestions`: part, reads, photos by case label,
evidence boxes and reasons, the re-check's verdict and p, and `truth` -- `real`, `wrong_side`
or `extra` against the key, as `score_second_look` counts them) and the re-check's step
(`second_look.check`). New metrics:

| metric | what |
|---|---|
| `sug_n`, `sug_real`, `sug_wrong` | suggestions; those that find a key part the list missed; the rest (wrong side or extra) |
| `sug_box`, `sug_sort_box`, `sug_any_box`, `sug_box_fill`, `sug_any_box_fill` | suggestions with an AI box, a sorter's box, either; the AI's and either's share (R2: box fill >= 60%) |
| `sug_reason`, `sug_reason_fill` | suggestions with a reason (theirs or an evidence entry's); the share (R2: >= 90%) |
| `list_box_fill`, `list_reason_fill` | the same for the damage list's items (an item's `bbox_2d` counts as its AI box) |
| `chk_<real\|wrong>_<yes\|unsure\|no\|none>` | the re-check's verdicts on the real and the wrong suggestions |
| `chk_real_kept_rate`, `chk_wrong_no_rate`, `sug_checked_rate` | real ones kept (yes or unsure; R4/R5 >= 85%), wrong ones said no (>= 40%), suggestions answered |
| `dec_calls`, `dec_s`, `check_calls`, `check_s`, `recheck_s` | the Decisions API's requests and seconds, the lite re-check's, the whole step's (in `total_s`, out of `read_s`) |
| `n_503` | Google's "busy" tries, beside `n_429` (files from before it: absent) |

The summary's `by_model` (and the console's last line) gives every kind of call's tries per
model: answered, tries, 429s, 503s.

### R3: the box probe (`probe_boxes.py`)

```
docker exec -w /tmp/bench/code/c9-zBev-35/apps/bot-service carlink_api python scripts/bench/probe_boxes.py \
    /tmp/bench/out/c9-zBev-35.json --cases /tmp/bench/cases --key /tmp/bench/key.json --n 20 --out-dir /tmp/bench/probe-r3
docker cp carlink_api:/tmp/bench/probe-r3 ~/carlink-bench/probe-r3
```

Offline (no Gemini call): 20 random AI boxes of the suggestions and the list (`--from`,
`--kind ai|sort|any`, `--seed`), each drawn in red on its upright photo under a caption, as
`box01.jpg`...; mark `on_target` in `index.csv` -- R3 passes at 14 of 20.

## Offline

```
python scripts/test_benchmark_scoring.py          # from apps/bot-service, any venv with the app's requirements
python scripts/test_bench_consistency.py
python scripts/benchmark_intake.py --help
python scripts/bench/gate.py --help
python scripts/bench/consistency.py --help
```
