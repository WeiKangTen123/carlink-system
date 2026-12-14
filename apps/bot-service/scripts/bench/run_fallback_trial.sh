#!/usr/bin/env bash
# C3 (plans/2026-11-26-system-check SUMMARY C3, ai-and-code.md A4): the
# staging trial of F1 -- settings.intake_main_read_fallback "zones", the main
# read's fallback to the zone reads when Google is busy. Runs ON THE SERVER as
# user weika, in tmux, from ~/carlink-bench. Each ROUND is one run_bench.sh
# call (BENCH_SCRIPT=fallback_trial): the practice cases once each, on a
# scratch database in staging's api container, in the STAGING lane of the
# shared quota guard -- never production's container, lane or data, and never
# the staging stack's own data or settings. Rounds are spread over the
# evening (Google's busy hours, production's quiet ones), each only while the
# day's quota leaves room for it.
#
#   bash run_fallback_trial.sh --harness-ref feat/c3-fallback-trial [options]
#
#   --harness-ref REF   the branch with scripts/bench/fallback_trial.py (run_bench.sh's
#                       BENCH_HARNESS_REF); required
#   --code-ref REF      the app code read with (default: the commit staging runs, from
#                       /opt/carlink-staging/.deployed); it must have C3's fixes, or
#                       fallback_trial.py stops the first round before any case.
#                       Both refs are resolved to commit hashes ONCE, at the start,
#                       and every round runs those (a branch that moves meanwhile
#                       doesn't change the trial's code)
#   --nights N          evenings to run (1); between two it sleeps until the window opens
#   --rounds N          rounds an evening, at most (6)
#   --forced-rounds N   forced-arm rounds in all (0): the main read made to fail with
#                       nothing sent, so every case gets the zone reads' list; they
#                       alternate with live rounds from the first evening on
#   --gap MIN           minutes from a round's start to the next one's (100)
#   --window HH-HH      UTC hours a round may start in (12-23: Malaysia's night, the US
#                       day, inside one Pacific quota day); "any": always
#   --trial-budget N    staging requests today at most, a round included (200 of
#                       staging's 300)
#   --round-cost N      requests one round may send (60): its cap (fallback_trial.py
#                       stops the round there), and room for it in the checks
#   --prod-quiet N      no round once production has sent N today (250)
#   --target-events N   stop once the live rounds hold N busy events (0: never)
#   --tag NAME          the labels' prefix (c3)
#   --dry-run           the checks and the plan, no round
#
# Before each round: the window; then today's counts from the quota guard,
# read in the staging api (quota_guard.day_counts: counts only, never a key):
# the staging lane's own stop rules, the trial budget, production quiet, and
# every light model of the main, zone, sort (the rescue sort's too) and link
# chains with room for a whole round above production's reserve (the sort and
# link chains since review L2 of the seed/consistency work) -- a run on which the lane refused a light model is
# quota-limited, its reads weaker, and fallback_report.py leaves it out of the
# verdict's numbers. "A whole round" is the most a round may send: --round-cost,
# or more once a round has really sent more (staging's day count before and
# after it: requests sent, never an estimate). Then run_bench.sh LABEL
# CODE_SHA --set intake_main_read_fallback=zones --set intake_parallel_reads=off
# --round-cost N (and --force-main-read-fail both on a forced round). A round
# that really sent more than twice --round-cost stops the trial (exit 1): the
# cap failed, or something else sends in the staging lane. Once its result is
# copied out the round's scratch folders in the container are removed. A line
# a round in ~/carlink-bench/c3-trial.log; the result files are
# ~/carlink-bench/out/TAG-ARM-YYYYMMDD-HHMM-N.json (N: the round's number in
# this call), read by
# scripts/bench/fallback_report.py.
#
# Stop it with Ctrl-C (run_bench.sh stops the run in the container too).
# Nothing to switch back afterwards: the staging stack's settings are never
# touched (README "C3").
set -euo pipefail

die() {
    printf 'c3-trial: %s\n' "$*" >&2
    exit 1
}

usage() {
    sed -n '13,38p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

HOME_DIR=${BENCH_HOME:-$HOME/carlink-bench}
CONTAINER=${BENCH_CONTAINER:-carlink_staging_api}
STAGING_DIR=${CARLINK_STAGING_DIR:-/opt/carlink-staging}
RUN_BENCH=${C3_RUN_BENCH:-$HOME_DIR/run_bench.sh}
LOG=$HOME_DIR/c3-trial.log
B=/tmp/bench # inside the container

HARNESS_REF=
CODE_REF=
NIGHTS=1
ROUNDS=6
FORCED=0
GAP=100
WINDOW=12-23
BUDGET=200
COST=60
PROD_QUIET=250
TARGET=0
TAG=c3
DRY=0

number() {
    [[ "$2" =~ ^[0-9]+$ ]] || die "$1 needs a whole number, not '$2'"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --harness-ref) HARNESS_REF=${2:-}; shift 2 ;;
        --code-ref) CODE_REF=${2:-}; shift 2 ;;
        --nights) number "$1" "${2:-}"; NIGHTS=$2; shift 2 ;;
        --rounds) number "$1" "${2:-}"; ROUNDS=$2; shift 2 ;;
        --forced-rounds) number "$1" "${2:-}"; FORCED=$2; shift 2 ;;
        --gap) number "$1" "${2:-}"; GAP=$2; shift 2 ;;
        --window) WINDOW=${2:-}; shift 2 ;;
        --trial-budget) number "$1" "${2:-}"; BUDGET=$2; shift 2 ;;
        --round-cost) number "$1" "${2:-}"; COST=$2; shift 2 ;;
        --prod-quiet) number "$1" "${2:-}"; PROD_QUIET=$2; shift 2 ;;
        --target-events) number "$1" "${2:-}"; TARGET=$2; shift 2 ;;
        --tag) TAG=${2:-}; shift 2 ;;
        --dry-run) DRY=1; shift ;;
        -h | --help) usage ;;
        *) die "unknown option '$1' (--help)" ;;
    esac
done

# --- what may run, and where: staging only ----------------------------------
[ -n "$HARNESS_REF" ] || die "--harness-ref is required: the branch with scripts/bench/fallback_trial.py"
[[ "$TAG" =~ ^[a-z0-9][a-z0-9-]{0,15}$ ]] || die "--tag: up to 16 lower-case letters, digits or '-'"
[ "$NIGHTS" -ge 1 ] && [ "$ROUNDS" -ge 1 ] || die "--nights and --rounds: 1 or more"
[ "$COST" -ge 1 ] || die "--round-cost: 1 or more"
case "$CONTAINER" in
    carlink_staging_*) ;;
    *) die "BENCH_CONTAINER '$CONTAINER': the trial runs in a staging container (carlink_staging_*) only, never production's carlink_api" ;;
esac
[ "${BENCH_LANE:-staging}" = staging ] || die "BENCH_LANE: the trial runs in the staging lane only"
if [ "$WINDOW" = any ]; then
    W_START=0 W_END=24
else
    [[ "$WINDOW" =~ ^([0-9]{1,2})-([0-9]{1,2})$ ]] || die "--window: HH-HH in UTC, e.g. 12-23, or any"
    W_START=$((10#${BASH_REMATCH[1]})) W_END=$((10#${BASH_REMATCH[2]}))
    [ "$W_START" -lt "$W_END" ] && [ "$W_END" -le 24 ] || die "--window: the start before the end, inside one UTC day"
fi
[ "$(id -u)" -ne 0 ] || die "run as user weika, not root"
for tool in docker git python3 flock date sed; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
done
[ -f "$RUN_BENCH" ] || die "no run_bench.sh at $RUN_BENCH (README: get the runner)"
grep -q 'fallback_trial)' "$RUN_BENCH" ||
    die "$RUN_BENCH has no BENCH_SCRIPT=fallback_trial: take it from $HARNESS_REF (README \"C3\")"
if [ -z "$CODE_REF" ]; then
    CODE_REF=$(sed -n 's/^commit=//p' "$STAGING_DIR/.deployed" 2>/dev/null | head -n 1) || true
    [ -n "$CODE_REF" ] || die "no --code-ref, and no commit= in $STAGING_DIR/.deployed"
fi
for ref in "$CODE_REF" "$HARNESS_REF"; do
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ && "$ref" != *..* ]] || die "'$ref' is not a branch, tag or commit name"
done

umask 077
mkdir -p "$HOME_DIR/out"
exec 8>"$HOME_DIR/.c3_trial.lock"
flock -n 8 || die "another run_fallback_trial.sh is running"

log() {
    printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%MZ)" "$*" | tee -a "$LOG"
}

in_window() {
    local hour
    hour=$((10#$(date -u +%H)))
    [ "$hour" -ge "$W_START" ] && [ "$hour" -lt "$W_END" ]
}

# Seconds until the window opens next (tomorrow's when today's has begun).
to_window() {
    local now start
    now=$(date -u +%s)
    start=$(date -u -d "$(date -u +%F) $(printf '%02d' "$W_START"):00" +%s)
    [ "$start" -gt "$now" ] || start=$((start + 86400))
    echo $((start - now))
}

# A ref's full commit hash, fetched once (C3 review H1): a commit hash the
# checkout already has as it is; a branch or tag from origin, now.
resolve() {
    local ref=$1
    if [[ "$ref" =~ ^[0-9a-f]{7,40}$ ]] && git -C "$STAGING_DIR" rev-parse --verify --quiet "$ref^{commit}" 2>/dev/null; then
        return 0
    fi
    git -C "$STAGING_DIR" fetch --quiet origin "$ref" &&
        git -C "$STAGING_DIR" rev-parse --verify 'FETCH_HEAD^{commit}'
}
CODE_SHA=$(resolve "$CODE_REF") || CODE_SHA=
[[ "$CODE_SHA" =~ ^[0-9a-f]{40}$ ]] || die "couldn't resolve --code-ref '$CODE_REF' to a commit in $STAGING_DIR"
HARNESS_SHA=$(resolve "$HARNESS_REF") || HARNESS_SHA=
[[ "$HARNESS_SHA" =~ ^[0-9a-f]{40}$ ]] || die "couldn't resolve --harness-ref '$HARNESS_REF' to a commit in $STAGING_DIR"

# Today's quota, read in the staging api: one JSON line {"verdict": "go" or
# "stop", "why", "totals": {"prod", "staging"}}, with room for a round of
# $1 requests. Counts only; the key stays in the container (its tag is worked
# out there and never printed).
quota_check() {
    docker exec -i -w /app "$CONTAINER" python - "$BUDGET" "$1" "$PROD_QUIET" <<'PY' 2>/dev/null | tail -n 1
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

# Staging's requests sent today in quota_check's line ("" when unknown).
staging_sent() {
    python3 -c 'import json, sys; v = json.loads(sys.argv[1]).get("totals", {}).get("staging"); print(v if isinstance(v, int) else "")' "$1" 2>/dev/null ||
        echo ""
}

# Field of quota_check's line, parsed on the host.
field() {
    python3 -c 'import json, sys; d = json.loads(sys.argv[1]); v = d.get(sys.argv[2]); print(json.dumps(v) if isinstance(v, dict) else (v or ""))' "$1" "$2" 2>/dev/null ||
        echo ""
}

sleep_until() {
    local secs=$(($1 - $(date -u +%s)))
    [ "$secs" -le 0 ] || sleep "$secs"
}

running=$(docker ps --filter "name=^${CONTAINER}\$" --format '{{.Names}}')
[ "$running" = "$CONTAINER" ] || die "container $CONTAINER is not running"

first=$(quota_check "$COST") || first=
[ -n "$first" ] || die "couldn't read today's quota in $CONTAINER (is it staging's api, with the shared quota folder?)"
log "C3 trial: code $CODE_REF = $CODE_SHA, harness $HARNESS_REF = $HARNESS_SHA (every round runs these), in" \
    "$CONTAINER (staging lane); $NIGHTS evening(s) of up to $ROUNDS round(s), $FORCED forced in all, every $GAP min" \
    "in $WINDOW UTC; trial budget $BUDGET, a round at most $COST, production quiet under $PROD_QUIET; quota now:" \
    "$(field "$first" verdict) $(field "$first" totals) $(field "$first" why)"
if [ "$DRY" = 1 ]; then
    plan=() left=$FORCED
    for ((i = 0; i < ROUNDS; i++)); do
        if [ "$left" -gt 0 ] && [ $((i % 2)) -eq 0 ]; then plan+=(forced); left=$((left - 1)); else plan+=(live); fi
    done
    log "dry run: the first evening's rounds would be: ${plan[*]}; nothing run"
    exit 0
fi

forced_left=$FORCED
seq=0
previous_code=
latest_code=
done_all=0
failed=0
# Room the checks keep for the next round: --round-cost, or the most a round
# has really sent (staging's day count), whichever is more.
reserve=$COST
for ((night = 1; night <= NIGHTS; night++)); do
    if [ "$night" -gt 1 ] || ! in_window; then
        wait=$(to_window)
        log "evening $night: sleeping $((wait / 60)) min until the window ($WINDOW UTC) opens"
        sleep "$wait"
    fi
    for ((round = 0; round < ROUNDS; round++)); do
        if ! in_window; then
            log "outside the window ($WINDOW UTC): no more rounds this evening"
            break
        fi
        gate=$(quota_check "$reserve") || gate=
        if [ "$(field "$gate" verdict)" != go ]; then
            log "no round: $(field "$gate" why) $(field "$gate" totals)"
            break
        fi
        arm=live
        if [ "$forced_left" -gt 0 ] && [ $((round % 2)) -eq 0 ]; then
            arm=forced
        fi
        seq=$((seq + 1))
        label="$TAG-$arm-$(date -u +%Y%m%d-%H%M)-$seq"
        started=$(date -u +%s)
        extra=(--set intake_main_read_fallback=zones --set intake_parallel_reads=off --round-cost "$COST")
        [ "$arm" = live ] || extra+=(--force-main-read-fail both)
        log "round $((round + 1)) of evening $night: $arm, $label; quota before $(field "$gate" totals)"
        status=0
        BENCH_SCRIPT=fallback_trial BENCH_LANE=staging BENCH_CONTAINER="$CONTAINER" BENCH_HOME="$HOME_DIR" \
            BENCH_REPO="$STAGING_DIR" BENCH_HARNESS_REF="$HARNESS_SHA" \
            bash "$RUN_BENCH" "$label" "$CODE_SHA" "${extra[@]}" || status=$?
        # The scratch database and storage, and the code copy, in the
        # container: the result file is out by now (run_bench.sh copies it
        # even after a failed run).
        docker exec "$CONTAINER" sh -c 'rm -rf -- "$1/$2" "$1/code/$2"' sh "$B" "$label" || true
        after=$(quota_check "$reserve") || after=
        before_n=$(staging_sent "$gate") after_n=$(staging_sent "$after")
        sent=
        if [ -n "$before_n" ] && [ -n "$after_n" ] && [ "$after_n" -ge "$before_n" ]; then
            sent=$((after_n - before_n))
        fi
        own=$(python3 -c 'import json, sys; c = json.load(open(sys.argv[1])).get("c3") or {}; print(c.get("round_sent", "?"), c.get("stopped", "?"))' \
            "$HOME_DIR/out/$label.json" 2>/dev/null) || own="? ?"
        log "round $label ended (run_bench exit $status); it sent ${sent:-an unknown number of} request(s) by" \
            "staging's day count (its own count, case-runs stopped by its cap: ${own:-? ?}); quota after" \
            "$(field "$after" totals)"
        if [ -n "$sent" ] && [ "$sent" -gt "$reserve" ]; then
            reserve=$sent
        fi
        if [ "$status" != 0 ]; then
            log "run_bench.sh failed: the trial stops here (its log: $HOME_DIR/$label.log)"
            failed=1
            done_all=1
            break
        fi
        if [ -n "$sent" ] && [ "$sent" -gt $((2 * COST)) ]; then
            # Staging's day count holds any other staging use during the
            # round too (README "C3"): the round's own count beside it.
            own_sent=${own%% *}
            log "the round sent $sent requests by staging's day count (its own count: ${own_sent:-?}; other staging" \
                "use counts too), more than twice --round-cost ($COST): the trial stops here"
            failed=1
            done_all=1
            break
        fi
        [ "$arm" = live ] || forced_left=$((forced_left - 1))
        # One code copy on the host is enough (the report runs from it).
        [ -z "$previous_code" ] || rm -rf -- "$HOME_DIR/code/$previous_code"
        previous_code=$label
        latest_code=$label
        if [ "$TARGET" -gt 0 ]; then
            if events=$(python3 "$HOME_DIR/code/$label/apps/bot-service/scripts/bench/fallback_report.py" --events \
                "$HOME_DIR"/out/"$TAG"-live-*.json 2>&1); then
                log "live busy events so far: $events (target $TARGET)"
            else
                log "couldn't count the live busy events: ${events##*$'\n'}"
                events=0
            fi
            if [ "${events:-0}" -ge "$TARGET" ]; then
                done_all=1
                break
            fi
        fi
        if [ $((round + 1)) -lt "$ROUNDS" ]; then
            sleep_until $((started + GAP * 60))
        fi
    done
    [ "$done_all" = 0 ] || break
done

log "C3 trial ended$([ "$failed" = 0 ] || echo ' after a failed round'). The report (the pass rule is in its header):"
log "  python3 $HOME_DIR/code/${latest_code:-LABEL}/apps/bot-service/scripts/bench/fallback_report.py" \
    "$HOME_DIR/out/$TAG-*.json --key $HOME_DIR/key.json"
[ "$failed" = 0 ] || exit 1
