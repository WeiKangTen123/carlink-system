#!/usr/bin/env bash
# Runs scripts/benchmark_intake.py (or BENCH_SCRIPT's script, below) for one
# git ref inside STAGING's api container (BENCH_CONTAINER, by default
# carlink_staging_api; production's containers are refused), on a scratch
# database and storage, and copies the result JSON out to
# ~/carlink-bench/out/LABEL.json. Runs ON THE SERVER as user weika.
#
#   bash run_bench.sh LABEL GIT_REF [extra benchmark_intake.py options]
#   e.g. bash run_bench.sh baseline-3x feat/bench-harness --repeat 3
#
# The ref's apps/bot-service is taken with git archive -- the checkout in
# BENCH_REPO (by default staging's, /opt/carlink-staging) is never switched,
# so deploys are unaffected -- and copied into the container under
# /tmp/bench/code/LABEL. The stack's own code, database and storage are not
# touched. BENCH_HARNESS_REF=<ref> overlays benchmark_intake.py and
# scripts/bench/ from another ref, to measure a branch that doesn't carry
# this harness yet.
#
# The Gemini key: the container already has it in its environment, and
# docker exec inherits that. This script never reads, prints or writes it
# (no docker inspect, no printenv, no env file).
#
# Quota: the benchmark's STORAGE_DIR/.ratelimit is a symlink to the
# container's own /app/storage/.ratelimit, so its calls count in the same
# per-minute window as that stack's app (app/ai/rate_limit.py) instead of
# bypassing it.
#
# Staging (plans/2026-11-22-enhance-staging, Phase 3): production and staging
# share ONE Gemini key, so a benchmark runs in the STAGING LANE of the shared
# quota guard (app/ai/quota_guard.py): at most 2 requests a minute, only
# while production keeps 6 of the minute free, and none once staging has sent
# 300 that day, production 400, or a light model has fewer than 300 left. It
# is sandbox work: it runs inside a container but only ever on its scratch
# database and storage under /tmp/bench (never the stack's own data).
#   bash run_bench.sh LABEL REF ...       # carlink_staging_api, /opt/carlink-staging
# Since review M5 those are the DEFAULTS (BENCH_CONTAINER, BENCH_REPO).
# BENCH_LANE=staging (the default) needs the shared folder mounted in the
# container (GEMINI_SHARED_QUOTA_DIR): the script refuses otherwise.
# Any container that is not staging's (BENCH_CONTAINER not carlink_staging_*:
# carlink_api, carlink_telegram_bot and production's others have the live
# storage and secrets mounted, and a benchmark would share their memory; review
# L4) and BENCH_LANE=prod where the shared guard is on (production's 12 a
# minute and its whole day for a benchmark) are refused unless the FIRST
# option says so, with the reason:
#   bash run_bench.sh --allow-prod-bench "<why>" LABEL REF ...
#
# The call cap -- for benchmark_intake runs (BENCH_SCRIPT=benchmark_intake,
# the default) only: every such run gets benchmark_intake.py --max-calls
# BENCH_MAX_CALLS (100) -- the C3 trial's round cap reused: each try is
# counted at its rate-limit slot before it is sent, and once the run has
# counted that many, every further try is refused there and no new case
# starts (tries in parallel threads can't pass it together). In the staging
# lane, before any code is fetched, today's quota is read in the container
# with the C3 runner's own check (run_fallback_trial.sh quota_check, the
# same Python): the run starts only while the staging lane may send today,
# staging's requests so far plus the cap stay within BENCH_DAY_BUDGET (200
# of staging's 300), production has sent under BENCH_PROD_QUIET (250), and
# every light model of the main, zone, sort (the rescue sort's too) and link
# chains has room for the cap above production's reserve. A longer run asks
# for more with BENCH_MAX_CALLS=N (the day check then needs room for N);
# never --max-calls in the options. In the prod lane (--allow-prod-bench)
# the day check can't run (it is the staging lane's): the cap alone applies.
# The other scripts get neither this cap nor this day check: fallback_trial
# has its own cap (--round-cost: run_fallback_trial.sh passes it and checks
# the day before each round); replay_links sends nothing; replay_link_check
# is LIVE and bounded only by its --link-check-max-calls a case (times the
# stored runs and --repeat) and the staging lane's own guard.
#
# PII (photos, key.json, reports, results, logs) stays in ~/carlink-bench
# (0700) and the container's /tmp/bench (0700); none of it goes into git.
# See scripts/bench/README.md.
#
# Contract 10: BENCH_SCRIPT=replay_links runs scripts/bench/replay_links.py
# -- the linked parts replayed on stored results, OFFLINE (0 Gemini calls:
# it refuses to import the client) -- the options being the results' paths
# in the container (a group of files is one replay):
#   BENCH_SCRIPT=replay_links bash run_bench.sh c10-replay-lite1 GIT_REF /tmp/bench/out/c9-base-35.json /tmp/bench/out/l3-lite.json --variant all
# It needs no container (any venv with the app's requirements runs it);
# here it runs on the server's copies of the result files.
#
# Wave 2 (plans/2026-11-22-enhance-staging 3c, E9): BENCH_SCRIPT=
# replay_link_check runs scripts/bench/replay_link_check.py -- the linked
# check alone, LIVE (its calls only, through the rate limiter), on a stored
# result's reads -- the first option being that result's path in the
# container, then the arm's flags:
#   BENCH_SCRIPT=replay_link_check bash run_bench.sh w2-lc-e9a GIT_REF /tmp/bench/out/STORED.json --link-check-max-calls 3
#
# C3 (plans/2026-11-26-system-check, the F1 fallback's staging trial):
# BENCH_SCRIPT=fallback_trial runs scripts/bench/fallback_trial.py --
# benchmark_intake.py with each run's "f1" record, and --force-main-read-fail
# for the forced arm -- with the same inputs as benchmark_intake.py.
# scripts/bench/run_fallback_trial.sh calls it round by round:
#   BENCH_SCRIPT=fallback_trial BENCH_HARNESS_REF=feat/c3-fallback-trial bash run_bench.sh c3-live-x GIT_REF \
#       --set intake_main_read_fallback=zones --set intake_parallel_reads=off
set -euo pipefail

usage() {
    echo "usage: bash run_bench.sh [--allow-prod-bench \"<why>\"] LABEL GIT_REF [benchmark_intake.py options, e.g. --repeat 3 --only NAME]" >&2
    exit 2
}

die() {
    printf 'run_bench: %s\n' "$*" >&2
    exit 1
}

ALLOW_PROD=
if [ "${1:-}" = --allow-prod-bench ]; then
    [ "$#" -ge 2 ] && [ -n "${2// /}" ] || die "--allow-prod-bench needs the reason, in quotes"
    ALLOW_PROD=$2
    shift 2
fi
[ "$#" -ge 2 ] || usage
LABEL=$1
GIT_REF=$2
shift 2

REPO=${BENCH_REPO:-/opt/carlink-staging}
CONTAINER=${BENCH_CONTAINER:-carlink_staging_api}
LANE=${BENCH_LANE:-staging}
HOME_DIR=${BENCH_HOME:-$HOME/carlink-bench}
HARNESS_REF=${BENCH_HARNESS_REF:-}
SCRIPT=${BENCH_SCRIPT:-benchmark_intake}
case "$SCRIPT" in
    benchmark_intake) SCRIPT_PATH=scripts/benchmark_intake.py ;;
    fallback_trial) SCRIPT_PATH=scripts/bench/fallback_trial.py ;;
    replay_links) SCRIPT_PATH=scripts/bench/replay_links.py ;;
    replay_link_check) SCRIPT_PATH=scripts/bench/replay_link_check.py ;;
    *) die "BENCH_SCRIPT: benchmark_intake (the default), fallback_trial, replay_links or replay_link_check" ;;
esac
# The app refuses uploads below 3 GB free (settings.min_free_disk_gb); a
# run copies every case's photos into the container's /tmp.
MIN_FREE_GB=${BENCH_MIN_FREE_GB:-5}
# The call cap and the day check (above).
MAX_CALLS=${BENCH_MAX_CALLS:-100}
DAY_BUDGET=${BENCH_DAY_BUDGET:-200}
PROD_QUIET=${BENCH_PROD_QUIET:-250}
B=/tmp/bench # inside the container
# The sort cache freezes sorting so reading changes are measured alone;
# BENCH_NO_SORT_CACHE=1 sorts afresh every run (to measure sorting itself).
SORT_CACHE_ARGS=(--sort-cache "$B/sortcache")
if [ "${BENCH_NO_SORT_CACHE:-0}" = 1 ]; then
    SORT_CACHE_ARGS=()
fi

# LABEL names folders under /tmp/bench that this script empties: plain
# characters only, and never one of the shared inputs.
[[ "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "LABEL: letters, digits, '.', '_' or '-' (up to 64), starting with a letter or digit"
case "$LABEL" in
    cases | reports | key.json | code | out | sortcache | storage | run.db) die "LABEL '$LABEL' is a reserved name under $B" ;;
esac
for ref in "$GIT_REF" ${HARNESS_REF:+"$HARNESS_REF"}; do
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && "$ref" != *..* ]] || die "'$ref' is not a branch, tag or commit name"
done
[[ "$MIN_FREE_GB" =~ ^[0-9]+$ ]] || die "BENCH_MIN_FREE_GB must be a whole number"
[[ "$MAX_CALLS" =~ ^[1-9][0-9]{0,4}$ ]] || die "BENCH_MAX_CALLS: the most requests the run may send, a whole number from 1"
[[ "$DAY_BUDGET" =~ ^[0-9]+$ ]] || die "BENCH_DAY_BUDGET must be a whole number"
[[ "$PROD_QUIET" =~ ^[0-9]+$ ]] || die "BENCH_PROD_QUIET must be a whole number"
for opt in "$@"; do
    case "$opt" in
        --max-c*) die "the call cap is BENCH_MAX_CALLS=N, not '$opt' in the options (the day check is for BENCH_MAX_CALLS)" ;;
    esac
done
case "$LANE" in
    staging | prod) ;;
    *) die "BENCH_LANE: staging (the default) or prod" ;;
esac
# Review L4: every container but staging's -- carlink_api, carlink_telegram_bot
# and production's others, not only the api by name.
case "$CONTAINER" in
    carlink_staging_*) ;;
    *) [ -n "$ALLOW_PROD" ] ||
        die "$CONTAINER is not one of staging's containers (carlink_staging_*): production's (carlink_api, carlink_telegram_bot ...) have the live storage and secrets and their memory. Benchmarks run in staging (the default, carlink_staging_api), or: bash run_bench.sh --allow-prod-bench \"<why>\" ..." ;;
esac

[ "$(id -u)" -ne 0 ] || die "run as user weika, not root (the files in $HOME_DIR must stay theirs)"
for tool in docker git tar flock df awk; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
done
[ -d "$REPO/.git" ] || die "no git checkout at $REPO (set BENCH_REPO)"

umask 077
mkdir -p "$HOME_DIR/code" "$HOME_DIR/out"
chmod 700 "$HOME_DIR"

# One benchmark at a time: two would share one quota window and slow both.
exec 9>"$HOME_DIR/.run_bench.lock"
flock -n 9 || die "another run_bench.sh is running"

running=$(docker ps --filter "name=^${CONTAINER}\$" --format '{{.Names}}')
[ "$running" = "$CONTAINER" ] || die "container $CONTAINER is not running"
# The staging lane sends nothing without the shared quota folder (it can't
# see production's use of the one key): stop here rather than fail every call.
guarded=0
docker exec "$CONTAINER" sh -c 'test -n "${GEMINI_SHARED_QUOTA_DIR:-}" && test -d "$GEMINI_SHARED_QUOTA_DIR"' && guarded=1
if [ "$LANE" = staging ] && [ "$guarded" = 0 ]; then
    die "$CONTAINER has no shared AI quota folder (GEMINI_SHARED_QUOTA_DIR), so the staging lane can't send. Use the staging stack (the default)."
fi
# Review M5: production's lane where the guard is on would spend production's
# 12 a minute and its day on a benchmark.
if [ "$LANE" = prod ] && [ "$guarded" = 1 ] && [ -z "$ALLOW_PROD" ]; then
    die "BENCH_LANE=prod in $CONTAINER, where the shared quota guard is on, takes production's share of the one key. Use the staging lane (the default), or: bash run_bench.sh --allow-prod-bench \"<why>\" ..."
fi
[ -z "$ALLOW_PROD" ] || echo "run_bench: --allow-prod-bench: $ALLOW_PROD" >&2

docker_root=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null) || docker_root=/
[ -n "$docker_root" ] || docker_root=/
avail_kb=$(df -Pk "$docker_root" 2>/dev/null | awk 'NR == 2 { print $4 }') || avail_kb=
if [ -z "$avail_kb" ]; then
    avail_kb=$(df -Pk / | awk 'NR == 2 { print $4 }')
fi
[ "$avail_kb" -ge $((MIN_FREE_GB * 1024 * 1024)) ] ||
    die "only $((avail_kb / 1024 / 1024)) GB free for Docker; need $MIN_FREE_GB (BENCH_MIN_FREE_GB). Free space first: the app stops taking uploads under 3 GB."

# The inputs are copied in by hand once (they hold real plates and chassis
# numbers, so they come from ~/carlink-bench, never from git).
missing=()
docker exec "$CONTAINER" test -d "$B/cases" || missing+=("cases/")
docker exec "$CONTAINER" test -f "$B/key.json" || missing+=("key.json")
docker exec "$CONTAINER" test -d "$B/reports" || missing+=("reports/")
if [ "${#missing[@]}" -gt 0 ]; then
    {
        echo "run_bench: missing in $CONTAINER:$B: ${missing[*]}"
        echo "Copy them in from $HOME_DIR (a container recreate empties /tmp):"
        echo "  docker exec $CONTAINER sh -c 'mkdir -p $B && chmod 700 $B'"
        echo "  docker cp $HOME_DIR/cases $CONTAINER:$B/cases       # one folder per case, 1600 px photos"
        echo "  docker cp $HOME_DIR/key.json $CONTAINER:$B/key.json"
        echo "  docker cp $HOME_DIR/reports $CONTAINER:$B/reports   # the CL report spreadsheets"
        echo "  docker exec -u 0 $CONTAINER chown -R 10002:10002 $B   # docker cp makes them root's; the app's carlink user reads them"
    } >&2
    exit 1
fi

# Today's quota, read in the container's own app (/app): the C3 trial
# runner's check -- run_fallback_trial.sh's quota_check, its Python byte for
# byte (scripts/test_bench_consistency.py holds them equal). One JSON line
# {"verdict": "go" or "stop", "why", "totals": {"prod", "staging"}}, with
# room for a run of $1 requests; its words say "round" and "trial budget":
# here, this run and BENCH_DAY_BUDGET. Counts only; the key stays in the
# container (its tag is worked out there and never printed).
quota_check() {
    docker exec -i -e "GEMINI_QUOTA_LANE=$LANE" -w /app "$CONTAINER" python - "$DAY_BUDGET" "$1" "$PROD_QUIET" <<'PY' 2>/dev/null | tail -n 1
import json
import sys

from app.ai import quota_guard as q
from app.config import settings

budget, cost, prod_quiet = (int(x) for x in sys.argv[1:4])


def say(verdict, why="", totals=None):
    print(json.dumps({"verdict": verdict, "why": why, "totals": totals or {}}))
    sys.exit(0)


if q.mode() != "shared" or q.lane() != "staging":
    say("stop", f"this container is not in the staging lane with the shared quota folder (mode {q.mode()}, "
                f"lane {q.lane()})")
counts = q.day_counts(settings.gemini_api_key or None)
totals = {lane: sum(n.get(lane, 0) for n in counts.values()) for lane in q.LANES}
why = q.staging_stop(counts, None, None)
if why:
    say("stop", f"the staging lane is stopped for today: {why}", totals)
if totals["staging"] + cost > budget:
    say("stop", f"staging has sent {totals['staging']} today; a round may take {cost} (trial budget {budget})", totals)
if totals["prod"] >= prod_quiet:
    say("stop", f"production has sent {totals['prod']} today (the trial pauses at {prod_quiet})", totals)
# The main read's, the zone reads', the sort's (the rescue sort's too) and
# the linked check's chains (review L2).
chains = ",".join((settings.gemini_model_chain, settings.gemini_zone_chain,
                   getattr(settings, "gemini_triage_model_chain", ""), getattr(settings, "gemini_link_chain", "")))
for model in dict.fromkeys(m.strip() for m in chains.split(",") if m.strip()):
    limit = q.model_limit(model)
    if limit is None:
        continue  # no known daily limit: the staging lane never sends to it
    room = limit - sum(counts.get(model, {}).values()) - settings.gemini_staging_model_reserve
    if room < cost:
        say("stop", f"{model} has room for {max(0, room)} more staging requests today above production's "
                    f"reserve; a round may take {cost}", totals)
say("go", "", totals)
PY
}

if [ "$SCRIPT" = benchmark_intake ]; then
    if [ "$LANE" = staging ]; then
        room=$(quota_check "$MAX_CALLS") || room=
        [ -n "$room" ] || die "couldn't read today's quota in $CONTAINER (is it staging's api, with the shared quota folder?)"
        case "$room" in
            *'"verdict": "go"'*) echo "run_bench: today's quota has room for this run's cap of $MAX_CALLS request(s): $room" ;;
            *) die "today's quota has no room for a run of up to $MAX_CALLS request(s) (BENCH_MAX_CALLS; day budget $DAY_BUDGET, production quiet under $PROD_QUIET): $room" ;;
        esac
    else
        echo "run_bench: AI lane $LANE: the day check is the staging lane's; only the call cap ($MAX_CALLS) applies" >&2
    fi
fi

# --- the code: the ref's apps/bot-service, never a checkout of the live repo
fetch_commit() {
    # A full commit hash the checkout already has (run_fallback_trial.sh
    # pins its refs so, once, for every round): taken as it is.
    if [[ "$1" =~ ^[0-9a-f]{40}$ ]] && git -C "$REPO" cat-file -e "$1^{commit}" 2>/dev/null; then
        echo "$1"
        return 0
    fi
    git -C "$REPO" fetch --quiet origin "$1"
    git -C "$REPO" rev-parse --verify 'FETCH_HEAD^{commit}'
}
SHA=$(fetch_commit "$GIT_REF")
REF_NOTE="$GIT_REF@$SHA"
CODE="$HOME_DIR/code/$LABEL"
rm -rf -- "$CODE"
mkdir -p -- "$CODE"
git -C "$REPO" archive --format=tar "$SHA" apps/bot-service | tar -x -C "$CODE"
if [ -n "$HARNESS_REF" ]; then
    HSHA=$(fetch_commit "$HARNESS_REF")
    git -C "$REPO" archive --format=tar "$HSHA" apps/bot-service/scripts/benchmark_intake.py apps/bot-service/scripts/bench |
        tar -x -C "$CODE"
    REF_NOTE="$REF_NOTE (harness $HARNESS_REF@$HSHA)"
fi
[ -f "$CODE/apps/bot-service/scripts/benchmark_intake.py" ] || die "$GIT_REF has no scripts/benchmark_intake.py"
[ -f "$CODE/apps/bot-service/$SCRIPT_PATH" ] || die "$GIT_REF has no $SCRIPT_PATH"
grep -q -- '--sort-cache' "$CODE/apps/bot-service/scripts/benchmark_intake.py" ||
    die "$GIT_REF's benchmark_intake.py predates this harness; set BENCH_HARNESS_REF=feat/bench-harness (or the branch that has it)"
CAP_ARGS=()
CAP_NOTE=
if [ "$SCRIPT" = benchmark_intake ]; then
    # The run's call cap: never a run without it.
    grep -q -- '"--max-calls"' "$CODE/apps/bot-service/scripts/benchmark_intake.py" ||
        die "$GIT_REF's benchmark_intake.py has no call cap (--max-calls); set BENCH_HARNESS_REF=master (or a ref that has it)"
    CAP_ARGS=(--max-calls "$MAX_CALLS")
    CAP_NOTE=", call cap $MAX_CALLS"
fi

# Fresh scratch for this label; the shared inputs and the sort cache stay.
docker exec "$CONTAINER" sh -c 'umask 077 && mkdir -p "$1/code" "$1/out" "$1/sortcache" && chmod 700 "$1" && rm -rf "$1/code/$2" "$1/$2"' sh "$B" "$LABEL"
docker cp "$CODE" "$CONTAINER:$B/code/$LABEL"
# docker cp makes the copy root's, and this script's umask 077 makes it 0600:
# the image's carlink user (S-M7, fixed 10002:10002) must read it when the
# stack runs as carlink (harmless while it runs as root).
docker exec -u 0 "$CONTAINER" chown -R 10002:10002 "$B/code/$LABEL"
# The live storage's rate-limit window, shared through a symlink. mkdir -p
# only creates it when the live app has never made a call (what its first
# call would do). rm -rf of the scratch folder above removes a link, never
# what it points to.
docker exec "$CONTAINER" sh -c 'mkdir -p /app/storage/.ratelimit "$1/storage" && ln -s /app/storage/.ratelimit "$1/storage/.ratelimit" && [ "$(readlink "$1/storage/.ratelimit")" = /app/storage/.ratelimit ]' sh "$B/$LABEL" ||
    die "couldn't link $B/$LABEL/storage/.ratelimit to the live window"

stop_bench() {
    # docker exec doesn't pass Ctrl-C on to the process in the container.
    echo "run_bench: stopping the benchmark in $CONTAINER" >&2
    docker exec "$CONTAINER" sh -c 'p=$(cat "$1/bench.pid" 2>/dev/null) && kill "$p"' sh "$B/$LABEL" || true
}
trap 'stop_bench; exit 130' INT TERM

LOG="$HOME_DIR/$LABEL.log"
echo "run_bench: $LABEL = $REF_NOTE ($SCRIPT) in $CONTAINER, AI lane $LANE$CAP_NOTE; log $LOG"
# The replay reads no reports and sorts nothing: only the photos and the key.
# The linked parts' replay not even the photos.
if [ "$SCRIPT" = benchmark_intake ] || [ "$SCRIPT" = fallback_trial ]; then
    INPUT_ARGS=(--cases "$B/cases" --key "$B/key.json" --reports "$B/reports" ${SORT_CACHE_ARGS[@]+"${SORT_CACHE_ARGS[@]}"})
elif [ "$SCRIPT" = replay_links ]; then
    INPUT_ARGS=(--key "$B/key.json")
else
    INPUT_ARGS=(--cases "$B/cases" --key "$B/key.json")
fi
set +e
docker exec \
    -e BENCHMARK_SCRATCH=1 \
    -e "GEMINI_QUOTA_LANE=$LANE" \
    -e "DATABASE_URL=sqlite:///$B/$LABEL/run.db" \
    -e "STORAGE_DIR=$B/$LABEL/storage" \
    -e PYTHONIOENCODING=utf-8 \
    -e PYTHONDONTWRITEBYTECODE=1 \
    -w "$B/code/$LABEL/apps/bot-service" \
    "$CONTAINER" sh -c 'echo "$$" > "$0/bench.pid" && exec "$@"' "$B/$LABEL" \
    python "$B/code/$LABEL/apps/bot-service/$SCRIPT_PATH" \
    "${INPUT_ARGS[@]}" \
    --out "$B/out/$LABEL.json" --label "$LABEL" --ref "$REF_NOTE" "$@" ${CAP_ARGS[@]+"${CAP_ARGS[@]}"} 2>&1 | tee "$LOG"
status=${PIPESTATUS[0]}
set -e
trap - INT TERM

# The result file is rewritten after every run, so even a run that stopped
# early has one worth keeping.
if docker exec "$CONTAINER" test -f "$B/out/$LABEL.json"; then
    docker cp "$CONTAINER:$B/out/$LABEL.json" "$HOME_DIR/out/$LABEL.json"
    chmod 600 "$HOME_DIR/out/$LABEL.json"
    echo "run_bench: result $HOME_DIR/out/$LABEL.json (benchmark exit $status)"
    if [ "$SCRIPT" = benchmark_intake ]; then
        echo "compare:   python3 $CODE/apps/bot-service/scripts/bench/compare.py $HOME_DIR/out/BEFORE.json $HOME_DIR/out/$LABEL.json"
    elif [ "$SCRIPT" = fallback_trial ]; then
        echo "report:    python3 $CODE/apps/bot-service/scripts/bench/fallback_report.py $HOME_DIR/out/$LABEL.json --key $HOME_DIR/key.json"
    elif [ "$SCRIPT" = replay_links ]; then
        echo "gate:      python3 $CODE/apps/bot-service/scripts/bench/gate.py --suggestions $HOME_DIR/out/$LABEL.json"
    elif [ "$SCRIPT" = replay_link_check ]; then
        echo "compare:   python3 $CODE/apps/bot-service/scripts/bench/compare.py $HOME_DIR/out/BASE.json $HOME_DIR/out/$LABEL.json --all"
        echo "gate:      python3 $CODE/apps/bot-service/scripts/bench/gate.py --suggestions $HOME_DIR/out/$LABEL.json"
    fi
else
    echo "run_bench: no result file was written (benchmark exit $status)" >&2
fi
exit "$status"
