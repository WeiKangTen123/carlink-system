#!/bin/bash
# ==============================================================================
# CARLINK DEPLOY -- one script for both stacks on the shared VM. Run as user
# weika (never root), from any folder:
#
#   bash infra/deploy.sh --env staging --ref <commit|branch|tag>
#   bash infra/deploy.sh --env prod    --ref <commit>     # only what staging tested
#   bash infra/deploy.sh --env prod    --ref <commit> --fast-lane "<why>"
#   bash infra/deploy.sh --env prod|staging --ref <x> --dry-run   # every check, no change
#   bash infra/deploy.sh --env prod|staging --ref <x> --rebuild   # build even if <x>'s images are kept
#   bash infra/deploy.sh --env prod --ref <x> --no-auto-rollback  # a failed smoke leaves <x> running
#   bash infra/deploy.sh --env prod --ref <older> --fast-lane "rollback" --data-changed-ok
#                                     # go back over data the running release changed (runbook 1b)
#   bash infra/deploy.sh --env staging --ref <x> --rehearse-rollback  # staging checks its data and
#                                     # rolls back the way production does (a rehearsal; runbook 3)
#   bash infra/deploy.sh --env prod|staging --smoke-only [--since <UTC time>]  # the checks again
#   bash infra/deploy.sh --env prod|staging --compose -- <docker compose args>
#                                     # by hand, right project and files (= infra/compose.sh)
#
#   production  /opt/carlink-system   compose project "infra"            127.0.0.1:8080
#   staging     /opt/carlink-staging  compose project "carlink-staging"  127.0.0.1:8081
#   exit: 0 PASS; 1 refused / nothing started; 2 deployed, a smoke check failed
#   (or production passed with warnings -- log lines, the certificate, the
#   nightly backup: never a rollback);
#   3 production failed its smoke and was ROLLED BACK (the old release passes);
#   4 production failed its smoke and the rollback failed too: look NOW;
#   5 production failed its smoke but the release changed the data: NOT
#   rolled back, a person decides (the runbook).
#   Roll back / restore by hand: infra/RUNBOOK-rollback-restore.md
#
# Each stack has its OWN clone (the bot-service code is bind-mounted into
# its containers, so a shared checkout would change what production runs).
# infra/README.md has the whole process; in short:
#
#   1. git fetch, then `git checkout --detach <ref>` -- never `git pull`,
#      which takes whatever is newest. The clone must have no local edits.
#   2. production only: the TREE CHECK -- the commit's files must be exactly
#      the files staging last deployed and passed its smoke checks with
#      (/opt/carlink-staging/.deployed), or --fast-lane "<why>" (a small
#      urgent non-AI fix, owner's OK in chat), which is logged.
#   3. production only: a backup first (sudo bash backup.sh --kind
#      predeploy: the one beside this deploy.sh when it keeps the v2 pools,
#      else this checkout's, else the release's; local copy at least; never
#      for staging), and its record must be newer than the moment it started
#      -- or --no-backup, loudly. After the deploy, the running release's
#      backup.sh is installed at $OPS_LIB/backup.sh, which the nightly cron
#      line runs (an older checkout's backup.sh never prunes the pools).
#   4. the images the containers run now are kept under the running
#      release's tag. Then, in a COPY of the commit (git archive; the
#      checkout and the running containers untouched), the RENDERED config
#      is checked (docker compose config): project, container names, the one
#      published port, volume names, the AI lane, and -- staging -- that no
#      token is production's; and the images are BUILT there, tagged with
#      the commit (<name>-<service>:<first 12 of the commit>,
#      CARLINK_RELEASE) -- or, when that commit's images are still kept from
#      an earlier deploy (a rollback, a redeploy), used as they are, with no
#      build (--rebuild builds anyway). A failed check or build changes
#      nothing. Then the checkout, and straight after it up -d; nginx -t in
#      a throwaway container of the compose's nginx image, then a restart of
#      nginx (also after a failed up: recreated containers have new
#      addresses). The release images of the stack's last 3 deploys are kept
#      (CARLINK_KEEP_IMAGES), older tags removed. Nothing is pruned host-wide
#      (QA-G11-9: Solv and Xero share this Docker and its build cache): only
#      images that had this stack's own names and were left with no tag are
#      removed; from 70% disk, a warning (the owner decides about the cache).
#   5. smoke checks: health, 401s when signed out, the worker route 404,
#      /login, every container running and not restarted since the deploy,
#      each container's healthcheck "healthy", the in-container smoke
#      (python -m app.ops.smoke: database quick_check, storage, a signed-in
#      /api/auth/me, /api/reports and /reports through nginx as the disabled
#      smoke account, a PDF from a made-up report), no Traceback/ERROR in the
#      logs since `up`, no Telegram token in any log; staging: signups
#      closed, the public address serves the sign-in page, production mounts
#      the shared AI folder. Warnings only, never a rollback or a FAIL
#      (production: WARN, exit 2; staging: a warning): the certificate the
#      host nginx serves for the stack's name ends in under 21 days, isn't
#      for that name, can't be read, or no certbot timer is active
#      (QA-G11-14; a read-only handshake, never certbot); production: the
#      newest NIGHTLY backup copy is over 26 hours old, dated in the future,
#      or missing (QA-G10-3). Then a second look after 2 minutes (restarts,
#      health, logs; CARLINK_SMOKE_RECHECK). Then <clone>/.deployed and a
#      line in ~/carlink-deploy.log, both with the image ids. Both also say
#      the stack's detection profile (profile=<12 hex>, C1): the id of the
#      switches that change what the AI finds, worked out in the running api
#      (python -m app.ai.profile, at most 20 s; the settings themselves:
#      --json) -- only after a start that went up and whose api runs (an
#      automatic rollback records the release running again, never the one
#      that failed). The switches only: the release is beside it. "unknown"
#      from a commit older than it, or no running api; never a failure.
#   6. a failed smoke (or a failed up / nginx -t): staging stops with exit 2.
#      PRODUCTION ROLLS BACK AT ONCE (the owner's rule), to the last release
#      that passed its smoke (.deployed's commit, else its last_good=; none
#      known: exit 2). First the old release's images are readied (kept,
#      else built in a copy); then the new api and bot are STOPPED, whatever
#      their state, and checked to be stopped (a data step still running is
#      cut off: SQLite rolls it back); only then is the database compared
#      with just before the start. Same, or only additions (new tables,
#      columns, plain indexes, views: older code ignores them; listed
#      loudly) -> its code is checked out and started, smoke again, both
#      runs recorded; exit 3 (back, smoke PASS) or 4 (the rollback failed
#      too). A new one-time step ("upgrade:*"), anything dropped or changed,
#      a new UNIQUE index or trigger on a table that was there, a table
#      rebuilt (a CHECK, a UNIQUE, a default), a container that won't stop,
#      or marks that can't be read -> what was running starts again, exit
#      5, a person decides (old code on new data can corrupt it). From the
#      stop to the old release's start, a hang-up or a Ctrl-C doesn't end
#      the run, and any other exit starts the stopped api and bot again
#      (or says loudly how to). The failed release is rolled_back_from=;
#      previous= stays the release before the one running again. The
#      database is never restored: that is infra/restore.sh, by hand. Only
#      hard failures roll back: containers down or restarted, unhealthy, the
#      in-container smoke, the HTTP checks -- never log lines (production:
#      warnings, exit 2). --no-auto-rollback: exit 2 instead. Where it
#      doesn't roll back by itself (exit 2, 4), it prints the data verdict
#      ("data: ...") and, unless that is same / additive, the runbook's 1b
#      advice instead of a bare rollback command.
#   7. production keeps the data fingerprint from just before each start
#      (<clone>/.data-before-<first 12 of the release>.json: the running and
#      the last good release's are never removed, of the others the 2
#      newest stay, once the next start has run). A deploy of any other
#      release compares the data now with its own, when it ran here before,
#      else the running release's: what changed since (a one-time step, a
#      UNIQUE index, a trigger, anything dropped or changed) must be known
#      to the release coming in -- its code names that step, index or
#      trigger (merged, squashed or cherry-picked; a revert doesn't);
#      anything else only when it contains the running release. Going back
#      (it doesn't contain the running one), also with no fingerprint kept:
#      every step, UNIQUE index and trigger in the data that the running
#      release's code names must be named by its code (a release three back
#      too), and one that neither names is unknown to it when its name came
#      or went in the code in between (a step retired since). The automatic
#      rollback past a failed release that stayed checks the same; the last
#      good one's fingerprint not kept -> exit 5. Not known -> REFUSED, unless
#      --data-changed-ok (the runbook's 1b "go back": the restore of the
#      pre-deploy copy follows); not kept, or can't be compared -> a
#      warning. Going back (a release that doesn't contain the running one),
#      or away from one that didn't pass its smoke, its api and bot are
#      stopped right before the checkout and the data checked again (a step
#      still running is cut off first). restore.sh removes the kept
#      fingerprints (they described the database before the restore).
#   8. --rehearse-rollback (staging only): staging does 6 and 7 the way
#      production does -- on its own volume and containers only -- so the
#      rollback paths can be rehearsed (runbook section 3).
#
# Compose runs with a CLEAN environment: every variable the compose files
# read, and COMPOSE_*, are unset first, so nothing exported in the shell
# (a token, a port, a container prefix) can reach a stack. Its values come
# from that stack's infra/.env only -- plus, for production, the two
# secrets: from infra/.env, else the running carlink_api (docker exec
# printenv, into this script's memory, never printed), else the shell (with a
# warning). Staging: its own infra/.env only (0600; staging.env.example) --
# the same Gemini key as production (owner decision 22 Nov), NEVER
# production's Telegram or worker token (compared by hash in the rendered
# config, never shown).
#
# --compose (infra/compose.sh) runs the same clean compose. For production
# only these verbs: ps logs config top images port events exec stats up
# restart start version ls -- no down / rm / kill / stop / volume / build
# (use deploy.sh), no -v / --volumes / --build / -V. After up / restart /
# start it checks the rendered config first and restarts nginx afterwards
# (recreated containers have new addresses; nginx would answer 502). Its
# images are the checked-out commit's (CARLINK_RELEASE = its first 12), so a
# by-hand `up -d` recreates nothing just for the image.
#
# Deployment history: 34.41.243.25 (GCP e2-micro, original) -> 47.84.130.79
# -> 104.154.133.164 (GCP xero-automation; deleted 2026-11-04 with its
# project) -> 34.16.92.98 (GCP instance-20261104-111232, project
# modular-bot-477206-a9, account tenweikan@gmail.com), today's box. It is
# shared with the Solv and Xero apps (host nginx on 80/443, their apps on
# 3000/4000), hence Carlink's nginx on 127.0.0.1:8080 behind the host nginx.
#
# Settings for odd setups and the tests (infra/tests/test_deploy.py):
# CARLINK_PROD_DIR, CARLINK_STAGING_DIR, CARLINK_AI_SHARED_DIR,
# CARLINK_DEPLOY_LOG, CARLINK_START_WAIT (s, 300: a start-up still running;
# the healthchecks' start_period), CARLINK_SMOKE_SETTLE (s, 30),
# CARLINK_SMOKE_RECHECK (s, 120; 0 = no second look), CARLINK_KEEP_IMAGES
# (releases kept per stack, 3), CARLINK_OPS_LIB (/usr/local/lib/carlink),
# CARLINK_REPO_SLUG, CARLINK_CERT_WARN_DAYS (21), CARLINK_NIGHTLY_DIR
# (/root/.carlink-backup/local/v2/nightly).
# ==============================================================================
set -euo pipefail

PROD_DIR=${CARLINK_PROD_DIR:-/opt/carlink-system}
STAGING_DIR=${CARLINK_STAGING_DIR:-/opt/carlink-staging}
AI_SHARED_DIR=${CARLINK_AI_SHARED_DIR:-/opt/carlink-ai-shared}
DEPLOY_LOG=${CARLINK_DEPLOY_LOG:-$HOME/carlink-deploy.log}
SMOKE_SETTLE=${CARLINK_SMOKE_SETTLE:-30}
# How long the smoke waits for a start-up (init_db, a slow one-time data
# step) before /api/health must answer and no healthcheck may still say
# "starting": the healthchecks' own start_period (second review, L8).
START_WAIT=${CARLINK_START_WAIT:-300}
SMOKE_RECHECK=${CARLINK_SMOKE_RECHECK:-120}
KEEP_IMAGES=${CARLINK_KEEP_IMAGES:-3}
# Where deploy.sh installs the running release's backup.sh for the nightly
# cron line (root-owned; never moves with production's checkout).
OPS_LIB=${CARLINK_OPS_LIB:-/usr/local/lib/carlink}
# QA-G11-14: the smoke warns when the certificate has fewer days left
# (certbot renews at 30). QA-G10-3: backup.sh's nightly pool (the cron line's
# copies; never the pre-deploy ones), whose newest copy the smoke dates.
CERT_WARN_DAYS=${CARLINK_CERT_WARN_DAYS:-21}
NIGHTLY_DIR=${CARLINK_NIGHTLY_DIR:-/root/.carlink-backup/local/v2/nightly}
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_SLUG=${CARLINK_REPO_SLUG:-WeiKangTen123/carlink-system}
PROD_URL=https://carlink.34-16-92-98.sslip.io
STAGING_URL=https://carlink-staging.34-16-92-98.sslip.io
# A Telegram bot token's and a Google API key's shapes: never in a log or a printout.
TOKEN_RE='[0-9]{8,10}:[A-Za-z0-9_-]{35}'
GKEY_RE='AIza[0-9A-Za-z_-]{35}'
# Production's verbs for --compose (review M7).
PROD_VERBS=" ps logs config top images port events exec stats up restart start version ls "

# None of these fails on a closed terminal (third review P5: a session that
# drops during a rollback must not end it half-way).
say() { printf 'deploy: %s\n' "$*" || true; }
warn() { printf 'deploy: WARNING: %s\n' "$*" >&2 || true; }
die() { printf 'deploy: REFUSED: %s\n' "$*" >&2 || true; exit 1; }
banner() {
    local line
    {
        printf 'deploy: %s\n' "=========================================================================="
        for line in "$@"; do printf 'deploy: %s\n' "$line"; done
        printf 'deploy: %s\n' "=========================================================================="
    } || true
}

usage() {
    sed -n '3,29p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

# ------------------------------------------------------------------ options
ENV_NAME=
REF=
FAST_LANE=
FAST_LANE_SET=0
NO_BACKUP=0
DRY_RUN=0
SMOKE_ONLY=0
COMPOSE_ONLY=0
ALLOW_UNSHARED_PROD=0
REBUILD=0
AUTO_ROLLBACK=1
NO_AUTO_ROLLBACK_SET=0
DATA_CHANGED_OK=0
REHEARSE=0
SINCE=
RELEASE_TAG=
# C1: the detection profile in the record; read by record_deploy, "unknown"
# until then (set -u: a record written on any path must find it set).
PROFILE=unknown
COMPOSE_ARGS=()
[ "$#" -gt 0 ] || usage
while [ "$#" -gt 0 ]; do
    case "$1" in
        --env) [ "$#" -ge 2 ] || die "--env needs prod or staging"; ENV_NAME=$2; shift 2 ;;
        --env=*) ENV_NAME=${1#--env=}; shift ;;
        --ref) [ "$#" -ge 2 ] || die "--ref needs a commit, branch or tag"; REF=$2; shift 2 ;;
        --ref=*) REF=${1#--ref=}; shift ;;
        --fast-lane) [ "$#" -ge 2 ] || die "--fast-lane needs the reason, in quotes"; FAST_LANE=$2; FAST_LANE_SET=1; shift 2 ;;
        --no-backup) NO_BACKUP=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --smoke-only) SMOKE_ONLY=1; shift ;;
        --allow-unshared-prod) ALLOW_UNSHARED_PROD=1; shift ;;
        --rebuild) REBUILD=1; shift ;;
        --no-auto-rollback) AUTO_ROLLBACK=0; NO_AUTO_ROLLBACK_SET=1; shift ;;
        --data-changed-ok) DATA_CHANGED_OK=1; shift ;;
        --rehearse-rollback) REHEARSE=1; shift ;;
        --since) [ "$#" -ge 2 ] || die "--since needs a UTC time (2026-11-26T10:00:00Z)"; SINCE=$2; shift 2 ;;
        --since=*) SINCE=${1#--since=}; shift ;;
        --compose) COMPOSE_ONLY=1; shift; [ "${1:-}" = "--" ] && shift; COMPOSE_ARGS=("$@"); break ;;
        -h | --help) usage ;;
        # A typo must never quietly deploy something else, or skip a check.
        *) die "unknown option: $1 (see: bash infra/deploy.sh --help)" ;;
    esac
done

case "$ENV_NAME" in
    prod)
        DIR=$PROD_DIR; PROJECT=infra; NAME=carlink; PORT=8080; URL=$PROD_URL; WHO=production ;;
    staging)
        DIR=$STAGING_DIR; PROJECT=carlink-staging; NAME=carlink_staging; PORT=8081; URL=$STAGING_URL; WHO=staging ;;
    "") die "--env prod|staging is required" ;;
    *) die "--env must be prod or staging, not '$ENV_NAME'" ;;
esac
MODES=$((SMOKE_ONLY + COMPOSE_ONLY))
[ "$MODES" -le 1 ] || die "--smoke-only and --compose don't go together"
if [ "$MODES" -eq 0 ]; then
    [ -n "$REF" ] || die "--ref <commit|branch|tag> is required (what to deploy; nothing is taken by default)"
    [[ "$REF" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$ && "$REF" != *..* ]] || die "'$REF' is not a commit, branch or tag name"
else
    [ -z "$REF" ] || die "--ref is for a deploy, not with --smoke-only / --compose"
    [ "$DRY_RUN" = 0 ] || die "--dry-run is for a deploy"
    [ "$FAST_LANE_SET" = 0 ] && [ "$NO_BACKUP" = 0 ] || die "--fast-lane / --no-backup are for a deploy"
    [ "$REBUILD" = 0 ] && [ "$NO_AUTO_ROLLBACK_SET" = 0 ] && [ "$DATA_CHANGED_OK" = 0 ] && [ "$REHEARSE" = 0 ] ||
        die "--rebuild / --no-auto-rollback / --data-changed-ok / --rehearse-rollback are for a deploy"
fi
if [ -n "$SINCE" ]; then
    [ "$SMOKE_ONLY" = 1 ] || die "--since is for --smoke-only (a deploy checks the logs since its own up)"
    [[ "$SINCE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] ||
        die "--since needs a UTC time like 2026-11-26T10:00:00Z, not '$SINCE'"
fi
[ "$REHEARSE" = 0 ] || [ "$ENV_NAME" = staging ] ||
    die "--rehearse-rollback is for staging (production always checks its data and rolls back by itself)"
# Fourth review R4: production -- or staging rehearsing it -- compares its
# data around a start, rolls back by itself, and checks a deploy of another
# release (its own volume and containers only).
CHECKS_DATA=0
if [ "$ENV_NAME" = prod ] || [ "$REHEARSE" = 1 ]; then CHECKS_DATA=1; fi
[ "$NO_AUTO_ROLLBACK_SET" = 0 ] || [ "$CHECKS_DATA" = 1 ] ||
    die "--no-auto-rollback is for production, or staging with --rehearse-rollback (staging never rolls back by itself otherwise)"
[ "$DATA_CHANGED_OK" = 0 ] || [ "$CHECKS_DATA" = 1 ] ||
    die "--data-changed-ok is for production, or staging with --rehearse-rollback (staging's data are never compared otherwise)"
[[ "$SMOKE_RECHECK" =~ ^[0-9]+$ ]] || die "CARLINK_SMOKE_RECHECK must be a number of seconds"
[[ "$START_WAIT" =~ ^[0-9]+$ ]] || die "CARLINK_START_WAIT must be a number of seconds"
[[ "$CERT_WARN_DAYS" =~ ^[0-9]+$ ]] || die "CARLINK_CERT_WARN_DAYS must be a number of days"
[[ "$KEEP_IMAGES" =~ ^[0-9]+$ ]] && [ "$KEEP_IMAGES" -ge 2 ] ||
    die "CARLINK_KEEP_IMAGES must be 2 or more (the running release and the one before it)"
if [ "$FAST_LANE_SET" = 1 ]; then
    [ "$ENV_NAME" = prod ] || die "--fast-lane is for production (staging has no tree check)"
    [ -n "${FAST_LANE// /}" ] || die "--fast-lane needs the reason (it goes in the deploy log)"
fi
[ "$NO_BACKUP" = 0 ] || [ "$ENV_NAME" = prod ] || die "--no-backup is for production (staging is never backed up)"
[ "$ALLOW_UNSHARED_PROD" = 0 ] || [ "$ENV_NAME" = staging ] || die "--allow-unshared-prod is for staging"

[ "$(id -u)" != 0 ] || die "run as user weika, not root (sudo is used only for the backup)"
for tool in git docker curl sha256sum flock python3; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed"
done
docker compose version >/dev/null 2>&1 ||
    die "Docker Compose v2 ('docker compose') is needed; v1 (docker-compose) ignores the memory caps"

# ------------------------------------------------------------------ helpers

# One value from a KEY=value file, read as compose reads its .env (review
# L5): `export ` allowed, spaces round the value trimmed, quotes removed, an
# unquoted value's " #comment" dropped. Never sourced. Empty when the file
# or the key isn't there; the last line for the key wins.
env_value() {
    local file=$1 key=$2 line value= found=
    [ -f "$file" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%$'\r'}
        line="${line#"${line%%[![:space:]]*}"}"
        line=${line#export }
        case "$line" in
            "$key="*) found=${line#"$key="} ;;
            *) continue ;;
        esac
        value="${found#"${found%%[![:space:]]*}"}"
        if [[ "$value" == \"* ]]; then
            value=${value#\"}; value=${value%%\"*}
        elif [[ "$value" == \'* ]]; then
            value=${value#\'}; value=${value%%\'*}
        else
            value=${value%%[[:space:]]#*}
            value="${value%"${value##*[![:space:]]}"}"
        fi
    done <"$file"
    printf '%s' "$value"
}

real_dir() { (cd "$1" 2>/dev/null && pwd -P); }

# The compose files of this stack, relative to its clone.
compose_files() {
    FILES=(-f infra/docker-compose.prod.yml)
    if [ "$ENV_NAME" = staging ]; then
        FILES+=(-f infra/docker-compose.staging.yml -f infra/docker-compose.ai-shared.yml)
    elif [ -d "$AI_SHARED_DIR" ] && [ -f "$DIR/infra/docker-compose.ai-shared.yml" ]; then
        # Production joins the shared AI quota folder once it exists -- and
        # only with a commit that has the override (a rollback to an older
        # one keeps its own window, as that code did).
        FILES+=(-f infra/docker-compose.ai-shared.yml)
    fi
}

# Every variable the stack's compose files read (${NAME...}), as they are in
# the clone now, plus compose's own COMPOSE_* settings.
compose_vars() {
    local f files=()
    for f in "${FILES[@]}"; do
        [ "$f" = -f ] || files+=("$DIR/$f")
    done
    { grep -ohE '\$\{[A-Za-z_][A-Za-z0-9_]*' "${files[@]}" 2>/dev/null | cut -c3- || true
      printf '%s\n' COMPOSE_PROFILES COMPOSE_FILE COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES COMPOSE_PATH_SEPARATOR \
          COMPOSE_IGNORE_ORPHANS COMPOSE_REMOVE_ORPHANS
    } | sort -u
}

# Staging's optional containers (compose profiles): its infra/.env's
# COMPOSE_PROFILES, plus "telegram" whenever a Telegram token is set there.
# The token is staging's bot switch (4 Dec 2026): set (a separate TEST bot's,
# never production's: render_check), staging runs and smoke-checks its own
# bot; empty, no bot, as before. Production has no profiles: it runs all.
stack_profiles() {
    local profiles
    profiles=$(env_value "$ENV_FILE" COMPOSE_PROFILES)
    if [ -n "$(env_value "$ENV_FILE" TELEGRAM_BOT_TOKEN)" ] && [[ ",$profiles," != *",telegram,"* ]]; then
        profiles="${profiles:+$profiles,}telegram"
    fi
    printf '%s' "$profiles"
}

# docker compose for this stack, in a CLEAN environment (review H1, M3):
# whatever the shell exported is unset, so the values come from the stack's
# infra/.env -- and production's two secrets from prod_secrets -- and
# staging's profiles from stack_profiles.
dc() {
    local vars
    vars=$(compose_vars)
    (
        cd "$DIR"
        for v in $vars; do unset "$v"; done
        export CARLINK_AI_SHARED_DIR="$AI_SHARED_DIR"
        # The release tag of the images (the commit's first 12): set here
        # only, never from the shell or infra/.env.
        [ -z "$RELEASE_TAG" ] || export CARLINK_RELEASE="$RELEASE_TAG"
        # S-M7: a start whose ownership step failed runs as root, as before
        # (own_storage, start_release); infra/.env decides otherwise.
        [ -z "${RUN_AS_FALLBACK:-}" ] || export CARLINK_RUN_AS="$RUN_AS_FALLBACK"
        if [ "$ENV_NAME" = prod ]; then
            [ -z "${PROD_GEMINI_API_KEY:-}" ] || export GEMINI_API_KEY="$PROD_GEMINI_API_KEY"
            [ -z "${PROD_TELEGRAM_BOT_TOKEN:-}" ] || export TELEGRAM_BOT_TOKEN="$PROD_TELEGRAM_BOT_TOKEN"
        else
            COMPOSE_PROFILES=$(stack_profiles)
            export COMPOSE_PROFILES
        fi
        docker compose -p "$PROJECT" "${FILES[@]}" "$@"
    )
}

# sha256 of a value, for comparing tokens without showing them.
hash_of() { printf '%s' "$1" | sha256sum | cut -c1-64; }

# A variable from a running container's environment (never printed here;
# the caller keeps it in a variable). Empty when the container isn't there.
container_env() {
    docker exec "$1" printenv "$2" 2>/dev/null || true
}

record_value() { env_value "$1/.deployed" "$2"; }

# The running api's detection profile id (C1, app/ai/profile.py): 12 hex, or
# "unknown" -- a commit from before it, or the api not answering. Never
# fails the deploy; only the id is printed, never a setting's value. At most
# CARLINK_PROFILE_TIMEOUT seconds (20): a wedged api must not hold up the
# deploy record written after it (review L5).
stack_profile() {
    local id wait=${CARLINK_PROFILE_TIMEOUT:-20}
    [[ "$wait" =~ ^[0-9]+$ ]] || wait=20
    id=$(timeout -k 5 "$wait" docker exec "${NAME}_api" python -m app.ai.profile 2>/dev/null | tail -n 1 |
        tr -d '[:space:]' || true)
    if [[ "$id" =~ ^[0-9a-f]{12}$ ]]; then
        printf '%s' "$id"
    else
        warn "couldn't read the detection profile from ${NAME}_api (a commit from before it?): recorded as unknown"
        printf 'unknown'
    fi
}

# Production's two secrets, for the rendered config: production's
# infra/.env (compose reads it there itself), else the running carlink_api,
# else this shell (with a warning) -- kept in this script's memory, never
# printed.
prod_secrets() {
    local var value
    for var in GEMINI_API_KEY TELEGRAM_BOT_TOKEN; do
        [ -z "$(env_value "$ENV_FILE" "$var")" ] || continue
        value=$(container_env carlink_api "$var")
        if [ -z "$value" ] && [ -n "${!var:-}" ]; then
            value=${!var}
            warn "$var taken from this shell (not in $ENV_FILE, no running carlink_api)"
        fi
        [ -n "$value" ] || die "$var is not set ($ENV_FILE or the running carlink_api); production needs it"
        printf -v "PROD_$var" '%s' "$value"
        value=
    done
}

# Production's token hashes, for staging's rendered-config check (empty when
# production has none or can't be read).
prod_token_hash() {
    local value
    value=$(env_value "$PROD_DIR/infra/.env" "$1")
    [ -n "$value" ] || value=$(container_env carlink_api "$1")
    [ -n "$value" ] || value=$(container_env carlink_telegram_bot "$1")
    [ -n "$value" ] || return 0
    hash_of "$value"
}

now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# The RENDERED config's check (review H1, M3): docker compose config as JSON
# on stdin, only problems printed (the JSON holds secrets: never shown).
read -r -d '' RENDER_CHECK <<'PY' || true
import hashlib, json, os, sys
env_name, project, name, port = sys.argv[1:5]
try:
    data = json.load(sys.stdin)
except ValueError:
    print("deploy:   rendered config: docker compose config failed (its message is above)")
    sys.exit(1)
problems = []
if data.get("name") != project:
    problems.append(f"project is {data.get('name')!r}, not {project!r}")
services = data.get("services") or {}
known = {"api", "dashboard", "nginx", "telegram-bot", "parts-worker"}
for need in ("api", "dashboard", "nginx"):
    if need not in services:
        problems.append(f"no {need} service")
for svc, body in services.items():
    if svc not in known:
        problems.append(f"unexpected service {svc!r}")
        continue
    want = f"{name}_{svc.replace('-', '_')}"
    if body.get("container_name") != want:
        problems.append(f"{svc}: container {body.get('container_name')!r}, not {want!r}")
    ports = body.get("ports") or []
    if svc == "nginx":
        shape = [(str(p.get("host_ip")), str(p.get("published")), str(p.get("target"))) for p in ports]
        if shape != [("127.0.0.1", port, "80")]:
            problems.append(f"nginx publishes {shape}, not 127.0.0.1:{port} -> 80")
    elif ports:
        problems.append(f"{svc} publishes a port")
    for vol in body.get("volumes") or []:
        if vol.get("type") == "volume":
            real = ((data.get("volumes") or {}).get(vol.get("source")) or {}).get("name", "")
            if not real.startswith(f"{project}_"):
                problems.append(f"{svc}: volume {real or vol.get('source')!r} isn't {project}'s")
for key, vol in (data.get("volumes") or {}).items():
    if not str((vol or {}).get("name", "")).startswith(f"{project}_"):
        problems.append(f"volume {key}: {(vol or {}).get('name')!r} isn't {project}'s")
for key, net in (data.get("networks") or {}).items():
    if not str((net or {}).get("name", "")).startswith(f"{project}_"):
        problems.append(f"network {key}: {(net or {}).get('name')!r} isn't {project}'s")
def env(svc):
    e = (services.get(svc) or {}).get("environment") or {}
    return e if isinstance(e, dict) else dict(x.split("=", 1) for x in e if "=" in x)
def h(v):
    return hashlib.sha256((v or "").encode()).hexdigest()
for svc in ("api", "telegram-bot"):
    if svc not in services:
        continue
    e = env(svc)
    if not e.get("GEMINI_API_KEY"):
        problems.append(f"{svc}: no GEMINI_API_KEY")
    lane = e.get("GEMINI_QUOTA_LANE") or "prod"
    if env_name == "staging":
        if lane != "staging":
            problems.append(f"{svc}: AI lane {lane!r}, not staging")
        if not e.get("GEMINI_SHARED_QUOTA_DIR"):
            problems.append(f"{svc}: no shared AI quota folder")
        if e.get("CARLINK_STACK") != "staging":
            problems.append(f"{svc}: CARLINK_STACK isn't staging")
        if "carlink.34-16-92-98.sslip.io" in (e.get("PUBLIC_BASE_URL") or ""):
            problems.append(f"{svc}: PUBLIC_BASE_URL is production's address (set staging's in infra/.env)")
        for var, theirs in (("TELEGRAM_BOT_TOKEN", os.environ.get("PROD_BOT_HASH")),
                            ("CATALOGUE_WORKER_TOKEN", os.environ.get("PROD_WORKER_HASH"))):
            mine = e.get(var) or ""
            if mine and theirs and h(mine) == theirs:
                problems.append(f"{svc}: {var} is production's (one poller per token)")
            if mine and var == "TELEGRAM_BOT_TOKEN" and not theirs:
                problems.append(f"{svc}: a Telegram token is set, but production's can't be read to compare")
    else:
        if lane != "prod":
            problems.append(f"{svc}: AI lane {lane!r}, not prod")
        if e.get("CARLINK_STACK"):
            problems.append(f"{svc}: CARLINK_STACK is set ({e.get('CARLINK_STACK')!r})")
        if not e.get("TELEGRAM_BOT_TOKEN"):
            problems.append(f"{svc}: no TELEGRAM_BOT_TOKEN")
# S-M7: the api and the bot run as root or carlink (CARLINK_RUN_AS), the two
# the same -- the volumes and the shared AI folder are owned by that one
# fixed number in both stacks. A release from before the switch names none.
users = {svc: str((services.get(svc) or {}).get("user") or "root") for svc in ("api", "telegram-bot") if svc in services}
for svc, u in users.items():
    if u not in ("root", "carlink"):
        problems.append(f"{svc}: runs as {u!r}; CARLINK_RUN_AS must be root or carlink")
if len(set(users.values())) > 1:
    problems.append("the api and the bot would run as different users")
for p in problems:
    print("deploy:   rendered config: " + p)
sys.exit(1 if problems else 0)
PY

# docker compose config, checked; exit 1 (problems printed) when it isn't
# what this stack must be.
render_check() {
    local bot_hash= worker_hash=
    if [ "$ENV_NAME" = staging ]; then
        bot_hash=$(prod_token_hash TELEGRAM_BOT_TOKEN)
        worker_hash=$(prod_token_hash CATALOGUE_WORKER_TOKEN)
    fi
    dc config --format json |
        PROD_BOT_HASH="$bot_hash" PROD_WORKER_HASH="$worker_hash" python3 -c "$RENDER_CHECK" "$ENV_NAME" "$PROJECT" "$NAME" "$PORT"
}

# S-M7 (QA-G13-10): who the checked-out release's api and bot run as, as
# compose renders `user: ${CARLINK_RUN_AS:-root}` (dc takes the variable from
# this stack's infra/.env only): carlink (the image's fixed user,
# 10002:10002) or root -- the default, a release from before the switch
# (no such line), and a start whose ownership step failed (RUN_AS_FALLBACK).
# Any other value never gets this far: render_check refuses it.
app_user() {
    local value
    if [ -n "${RUN_AS_FALLBACK:-}" ]; then
        printf '%s\n' "$RUN_AS_FALLBACK"
        return 0
    fi
    if ! grep -q 'CARLINK_RUN_AS' "$DIR/infra/docker-compose.prod.yml" 2>/dev/null; then
        printf 'root\n'
        return 0
    fi
    value=$(env_value "$ENV_FILE" CARLINK_RUN_AS)
    printf '%s\n' "${value:-root}"
}

# Who a container runs as (its Config.User; none = root); "" when there is
# no such container.
container_user() {
    local out
    out=$(docker inspect -f '{{.Config.User}}' "$1" 2>/dev/null) || return 0
    out=$(printf '%s' "$out" | tr -d '\r' | head -n 1)
    case "$out" in "" | 0 | 0:0) out=root ;; esac
    printf '%s\n' "$out"
}

# S-M7 review M2: whether a stack's api runs code from before the non-root
# switch -- the code it mounts at /app/app (its clone's, also when it is
# stopped) has no ops/storage_owner.py. Such code writes the shared AI files
# for root only (0600), which a stack running as carlink can't read. True
# also for a container with no code mount (older still); false when there
# is no such container.
runs_pre_switch() {
    local src
    src=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/app"}}{{.Source}}{{end}}{{end}}' "$1" 2>/dev/null) || return 1
    src=$(printf '%s' "$src" | tr -d '\r' | head -n 1)
    [ -n "$src" ] || return 0
    [ ! -f "$src/ops/storage_owner.py" ]
}

# What a release that starts on this stack would need from the other one:
# this release from before the switch (no storage_owner.py at $1, a commit or
# "worktree") writes 0600 shared files; refused on staging while production
# runs as carlink, a warning on production while staging does (production's
# own AI is never affected; a rollback is never blocked). $2 says which
# release ("${SHA:0:12}", "the rollback target ...").
guard_pre_switch() {
    local what=$1 label=$2
    if [ "$what" = worktree ]; then
        [ ! -f "$DIR/apps/bot-service/app/ops/storage_owner.py" ] || return 0
    elif git -C "$DIR" cat-file -e "$what:apps/bot-service/app/ops/storage_owner.py" 2>/dev/null; then
        return 0
    fi
    if [ "$ENV_NAME" = staging ] && [ "$(container_user carlink_api)" = carlink ]; then
        die "production runs as the carlink user and $label is from before the non-root switch: its shared AI files would be unreadable to production. Use a newer release, or put production back to root first (infra/README.md \"Non-root api and bot\")"
    elif [ "$ENV_NAME" = prod ] && [ "$(container_user carlink_staging_api)" = carlink ]; then
        warn "staging runs as the carlink user and $label is from before the non-root switch: staging's AI calls will be refused (production's are not) until production runs a newer release again, or staging is set back to root"
    fi
    return 0
}

# S-M7: before (and right after) the api and bot start as the carlink user,
# the stack's data made theirs: app/ops/storage_owner.py, as root, in a
# one-off container of the api (its own volumes and the shared AI folder;
# the code is the checkout's). It changes owners and, in the shared folder,
# modes -- never a file's contents -- and only what isn't right yet, so it
# is quick after the first time. "before" runs while the old containers
# still serve; "after", once the up has replaced them, catches what a root
# container wrote meanwhile. Nothing to do when the release runs as root.
# 1 when the api and bot can't run as carlink this time -- the step failed,
# or (review M2) the OTHER stack's api runs code from before the switch, or
# (review M3) production's shared folder isn't its usual one: the callers
# then start them as root, as before. Its exit 3 (the shared folder didn't
# look like one, so it was left alone) is not that: they run as carlink.
RUN_AS_FALLBACK=
own_storage() {
    local when=$1 user other rc=0
    user=$(app_user)
    [ "$user" != root ] || return 0
    if [ ! -f "$DIR/apps/bot-service/app/ops/storage_owner.py" ]; then
        warn "the api and bot would run as '$user', but this release has no app/ops/storage_owner.py"
        return 1
    fi
    other=carlink_staging_api
    [ "$ENV_NAME" != staging ] || other=carlink_api
    if runs_pre_switch "$other"; then
        warn "$other runs code from before the non-root switch: its shared AI files are root's only, so $ENV_NAME's api and bot can't run as carlink until it runs this release or newer"
        return 1
    fi
    if [ "$ENV_NAME" = prod ] && [ -d "$AI_SHARED_DIR" ] && [ "$AI_SHARED_DIR" != /opt/carlink-ai-shared ]; then
        warn "CARLINK_AI_SHARED_DIR=$AI_SHARED_DIR is not production's shared AI folder (/opt/carlink-ai-shared): the ownership step would change the modes of what is there. Unset it"
        return 1
    fi
    say "the data made the carlink user's ($when the start; only what isn't yet): python -m app.ops.storage_owner as root"
    dc run --rm --no-deps -T --user root api python -m app.ops.storage_owner || rc=$?
    case "$rc" in
        0) return 0 ;;
        3)
            warn "the shared AI folder was LEFT ALONE (above): it doesn't look like the AI quota folder. The api and bot run as carlink; the smoke says what they can't use there"
            return 0 ;;
    esac
    warn "python -m app.ops.storage_owner failed (above) -- nothing was deleted or rewritten; only owners change"
    return 1
}

# Review L3: whether a compose up may (re)create the api or the bot -- no
# service named, or one that isn't only nginx, the dashboard or the parts
# worker (an unknown word, e.g. a flag's value, counts as maybe).
up_touches_app() {
    local a seen=0 named=0
    for a in "${COMPOSE_ARGS[@]}"; do
        if [ "$seen" = 0 ]; then
            [ "$a" != "$verb" ] || seen=1
            continue
        fi
        case "$a" in -*) continue ;; esac
        named=1
        case "$a" in nginx | dashboard | parts-worker) ;; *) return 0 ;; esac
    done
    [ "$named" = 0 ]
}

# nginx.conf is a single-file bind mount that a checkout replaces (a new
# inode): a reload would keep the old file. (Recreated containers nginx
# finds by itself within 10 s since QA-G11-17, its resolver; before, it
# looked their addresses up only when it started.) So: nginx -t on the new
# file in a throwaway container on the stack's network, then a restart. If the new
# file is broken, the running nginx keeps its config (reloaded, so it finds
# the recreated containers) and this fails.
# The nginx image the checked-out compose files name (pinned there), so
# `nginx -t` checks with the nginx that will run it.
nginx_image() {
    local img
    img=$({ dc config --images 2>/dev/null || true; } | tr -d '\r' | grep -E '(^|/)nginx[:@]' | head -n 1 || true)
    printf '%s' "${img:-nginx:alpine}"
}

restart_nginx() {
    if ! docker run --rm --network "${PROJECT}_default" \
            -v "$DIR/infra/nginx.conf:/etc/nginx/conf.d/default.conf:ro" "$(nginx_image)" nginx -t -q; then
        docker exec "${NAME}_nginx" nginx -s reload || true
        warn "infra/nginx.conf fails nginx -t -- nginx keeps its old config (reloaded, so it finds the recreated containers). Fix it, then: docker restart ${NAME}_nginx"
        return 1
    fi
    if ! docker restart "${NAME}_nginx" >/dev/null; then
        warn "docker restart ${NAME}_nginx failed"
        return 1
    fi
    say "restarted ${NAME}_nginx (it finds the recreated containers)"
}

# ------------------------------------------------------------------ the clone
[ -d "$DIR/.git" ] || die "no git clone at $DIR (first setup: infra/README.md)"
ENV_FILE="$DIR/infra/.env"
compose_files
# The images of what is checked out now (by-hand compose, the checks of the
# current checkout); a deploy sets the new commit's.
RELEASE_TAG=$(git -C "$DIR" rev-parse HEAD 2>/dev/null | cut -c1-12 || true)

if [ "$ENV_NAME" = staging ]; then
    prod_real=$(real_dir "$PROD_DIR" || true)
    [ "$(real_dir "$DIR")" != "$prod_real" ] || die "staging must have its own clone, never production's ($PROD_DIR)"
    PORT=$(env_value "$ENV_FILE" NGINX_PORT)
    PORT=${PORT:-8081}
else
    # Production is always 127.0.0.1:8080 (the host nginx site's upstream);
    # the rendered-config check holds it to that.
    PORT=8080
fi

if [ "$COMPOSE_ONLY" = 1 ]; then
    verb=
    for a in "${COMPOSE_ARGS[@]}"; do
        case "$a" in -*) ;; *) verb=$a; break ;; esac
    done
    [ -n "$verb" ] || die "--compose needs a docker compose command (ps, logs, up -d, ...)"
    if [ "$ENV_NAME" = prod ]; then
        # Review M7: production's live data is one `down -v` away.
        [[ "$PROD_VERBS" == *" $verb "* ]] ||
            die "'$verb' is not allowed on production here (allowed:$PROD_VERBS). Deploys and rebuilds: deploy.sh; anything else: by hand, deliberately."
        for a in "${COMPOSE_ARGS[@]}"; do
            case "$a" in
                -v | --volumes | --volumes=* | -V | --renew-anon-volumes | --build)
                    die "'$a' is not allowed on production here (volumes are the live data; builds go through deploy.sh)" ;;
            esac
        done
        prod_secrets
    else
        [ "$(env_value "$ENV_FILE" CARLINK_NAME)" = carlink_staging ] || die "$ENV_FILE must set CARLINK_NAME=carlink_staging"
    fi
    case "$verb" in
        up | restart | start)
            # Never while a deploy or a restore runs (they hold this lock).
            exec 9>"$HOME/.carlink-deploy.lock"
            flock -n 9 || die "a deploy.sh or restore.sh is running: wait for it, then try again"
            render_check || die "the rendered config isn't $ENV_NAME's (above): nothing started"
            # S-M7: an up that may start the api and bot as carlink makes
            # their data theirs first (restart and start keep each
            # container's user as it is); if it can't, they start as root,
            # as a deploy does (review L3). Review M2: a checkout from before
            # the switch, started by hand, is guarded as a deploy of it is.
            own_app=0
            if [ "$verb" = up ] && up_touches_app; then
                own_app=1
                guard_pre_switch worktree "the checkout in $DIR"
                if ! own_storage before; then
                    RUN_AS_FALLBACK=root
                    warn "STARTING THE API AND BOT AS ROOT (as before), not as carlink (above). Fix it, then bash infra/compose.sh $ENV_NAME up -d again (or set CARLINK_RUN_AS=root in $ENV_FILE)"
                fi
            fi
            args=("${COMPOSE_ARGS[@]}")
            # Production never builds by hand: a missing image is an error,
            # not a build (builds go through deploy.sh).
            if [ "$ENV_NAME" = prod ] && [ "$verb" = up ]; then
                found=0
                for a in "${args[@]}"; do [ "$a" != --no-build ] || found=1; done
                [ "$found" = 1 ] || args+=(--no-build)
            fi
            rc=0
            dc "${args[@]}" || rc=$?
            # S-M7: what a root container wrote while it was replaced.
            if [ "$own_app" = 1 ] && [ -z "$RUN_AS_FALLBACK" ] && [ "$rc" = 0 ]; then
                own_storage after || warn "the second ownership pass failed (above): bash infra/compose.sh $ENV_NAME up -d runs it again"
            fi
            # Review H2: recreated containers have new addresses -- also
            # after a failed up (some may have been recreated).
            restart_nginx || die "nginx wasn't restarted (above)"
            [ "$rc" = 0 ] || die "docker compose $verb failed (above); nginx was restarted anyway"
            ;;
        *) dc "${COMPOSE_ARGS[@]}" ;;
    esac
    exit 0
fi

# One deploy at a time on this box, either stack: two builds at once would
# starve the other apps, and two runs on one clone would mix their commits.
exec 9>"$HOME/.carlink-deploy.lock"
flock -n 9 || die "another deploy.sh, a restore.sh or a nightly backup's wait holds the deploy lock: try again in a minute"

# Temp folders (a copy of the commit holds this stack's infra/.env) go
# whatever happens, a Ctrl-C or a killed run included (second review N10).
TMP_DIRS=()
cleanup_tmp() {
    local d
    for d in "${TMP_DIRS[@]}"; do [ -z "$d" ] || rm -rf "$d"; done
}
# Third review P5: production's api and bot that a rollback stopped
# (decide_rollback) before the old release's up has run. An exit then
# starts again what was running (recover_stopped) and says loudly what is
# still down, and how to bring it back.
RB_PENDING=0
RB_DID_STOP=0
RB_KIND=auto
RB_FROM=
RB_TO=
RB_STOPPED=()
WAS_RUNNING=()
STILL_RUNNING=()
START_FAILED=()
LEFT_STOPPED=()
VERDICT=
on_exit() {
    local lines=() adv=()
    set +e
    if [ "$RB_PENDING" = 1 ]; then
        recover_stopped
        mapfile -t lines < <(down_advice)
        if [ "${#lines[@]}" -eq 0 ]; then
            if on_rb_from; then
                lines=("${RB_FROM:0:12} runs again as it was (its api and bot started again).")
            else
                # Fourth review R6: cut off after the checkout, in or after the
                # up of the release coming in.
                lines=("${RB_TO:0:12} is checked out and its api and bot run, but its start was cut off (nginx maybe not restarted, the record not written)." \
                    "Finish it: $(deploy_cmd "$RB_TO")")
            fi
        fi
        if [ "$RB_KIND" = auto ]; then
            # Fourth review R9: started again, the failed release may have run
            # its cut-off step again; a rollback by hand checks the data again.
            mapfile -t adv < <(go_back_advice "$RB_TO" "${VERDICT:-unknown: not compared}")
            adv=("${RB_FROM:0:12} failed its smoke. A rollback by hand stops its api and bot and checks the data again first:" "${adv[@]}")
        else
            adv=("Nothing was deployed: run it again when ready (it stops them and checks the data again first).")
        fi
        banner "THE RUN ENDED AFTER IT STOPPED THE API AND BOT OF ${RB_FROM:0:12}, BEFORE ${RB_TO:0:12} STARTED." \
            "${lines[@]}" "${adv[@]}" "(infra/RUNBOOK-rollback-restore.md)" >&2
        printf '%s env=%s auto-rollback=interrupted kind=%s from=%s to=%s by=%s\n' "$(now_utc)" "$ENV_NAME" \
            "$RB_KIND" "$RB_FROM" "$RB_TO" "${USER:-$(id -un)}" >>"$DEPLOY_LOG" 2>/dev/null
    fi
    cleanup_tmp
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
# This run's data fingerprints (second review N2, third review P1).
FP_DIR=$(mktemp -d)
TMP_DIRS+=("$FP_DIR")

# ------------------------------------------------------------------ smoke checks
SMOKE_FAILS=0
smoke_fail() { printf 'deploy:   FAIL  %s\n' "$*"; SMOKE_FAILS=$((SMOKE_FAILS + 1)); }
smoke_ok() { printf 'deploy:   ok    %s\n' "$*"; }
# Review M3: what is reported loudly but never rolls production back by
# itself -- log lines (live users cause ERROR lines: a failed PDF, a busy
# AI) and a smoke account someone else holds. Production: a WARN, the
# deploy ends with exit 2 for a person to look. Staging (no live traffic):
# a failure, as before.
SMOKE_SOFT=0
smoke_soft() {
    if [ "$ENV_NAME" = prod ]; then
        printf 'deploy:   WARN  %s\n' "$*"
        SMOKE_SOFT=$((SMOKE_SOFT + 1))
    else
        smoke_fail "$*"
    fi
}
# What is never the release's, so never a FAIL even on staging: the host's
# certificate (QA-G11-14) and the nightly backup (QA-G10-3). Production: a
# WARN (exit 2, never a rollback); staging: a warning only.
smoke_warn() {
    if [ "$ENV_NAME" = prod ]; then
        printf 'deploy:   WARN  %s\n' "$*"
        SMOKE_SOFT=$((SMOKE_SOFT + 1))
    else
        warn "$*"
    fi
}

http_code() { curl -s -o /dev/null -w '%{http_code}' --max-time 20 "http://127.0.0.1:$PORT$1" || true; }

# Masks anything shaped like a token or a key, and indents for the output.
masked() { sed -E "s/$TOKEN_RE/<token>/g; s/$GKEY_RE/<key>/g; s/^/deploy:          /"; }

# A command with a time limit, where `timeout` exists.
limited() {
    local seconds=$1
    shift
    if command -v timeout >/dev/null 2>&1; then timeout "$seconds" "$@"; else "$@"; fi
}

# "name=count ..." of each running container of the stack: the restart
# counts right after the deploy (review L3: RestartCount counts since the
# container was made, so an unchanged container that once restarted would
# fail every smoke).
restart_counts() {
    local svc out=
    for svc in api dashboard nginx telegram_bot parts_worker; do
        out+="${NAME}_$svc=$(docker inspect -f '{{.RestartCount}}' "${NAME}_$svc" 2>/dev/null || echo x) "
    done
    printf '%s' "$out"
}

# The stack's containers that must run.
smoke_services() {
    local services="api dashboard nginx" profiles
    if [ "$ENV_NAME" = prod ]; then
        services="$services telegram_bot parts_worker"
    else
        profiles=$(stack_profiles)
        [[ ",$profiles," != *",telegram,"* ]] || services="$services telegram_bot"
        [[ ",$profiles," != *",catalogue,"* ]] || services="$services parts_worker"
    fi
    printf '%s' "$services"
}

# Each container running, and not restarted since the deploy.
check_containers() {
    local baseline=$1 svc name state running count base
    for svc in $(smoke_services); do
        name="${NAME}_$svc"
        state=$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$name" 2>/dev/null || echo "missing x")
        running=${state%% *}
        count=${state##* }
        base=$(printf '%s\n' $baseline | sed -n "s/^$name=//p")
        [[ "$base" =~ ^[0-9]+$ ]] || base=0
        if [ "$running" = true ] && [[ "$count" =~ ^[0-9]+$ ]] && [ "$count" -le "$base" ]; then
            smoke_ok "$name running, not restarted since the deploy"
        else
            smoke_fail "$name: running=$running, restarts $count (was $base after the deploy)"
        fi
    done
}

# S-M7: the api and the bot run as the user the release renders
# (CARLINK_RUN_AS) -- a container not recreated since it changed fails. A
# start that fell back to root (its ownership step failed) is reported:
# production WARN, staging FAIL.
check_users() {
    local want svc name got
    want=$(app_user)
    for svc in api telegram_bot; do
        [[ " $(smoke_services) " == *" $svc "* ]] || continue
        name="${NAME}_$svc"
        got=$(container_user "$name")
        [ -n "$got" ] || continue  # missing: check_containers fails it
        if [ "$got" = "$want" ]; then
            smoke_ok "$name runs as $got"
        else
            smoke_fail "$name runs as '$got', not '$want' (CARLINK_RUN_AS in $ENV_FILE): bash infra/compose.sh $ENV_NAME up -d"
        fi
    done
    [ -z "$RUN_AS_FALLBACK" ] ||
        smoke_soft "the api and bot started as ROOT, not carlink: the ownership step failed (above). Fix it, then deploy again (or set CARLINK_RUN_AS=root in $ENV_FILE)"
}

# A container's healthcheck state: healthy, unhealthy, starting, or none
# (no healthcheck: a release from before them, or the parts worker).
health_of() {
    docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$1" 2>/dev/null || echo missing
}

# Every container that has a healthcheck must say "healthy" (Docker shows it
# in `docker ps`, but never restarts an unhealthy one). Waits up to
# START_WAIT while one is still "starting" (a slow start-up).
check_health() {
    local svc name st pending waited=0
    while :; do
        pending=
        for svc in $(smoke_services); do
            [ "$(health_of "${NAME}_$svc")" != starting ] || pending+=" $svc"
        done
        { [ -z "$pending" ] || [ "$waited" -ge "$START_WAIT" ]; } && break
        sleep 5
        waited=$((waited + 5))
    done
    for svc in $(smoke_services); do
        name="${NAME}_$svc"
        st=$(health_of "$name")
        case "$st" in
            healthy) smoke_ok "$name healthy (its container healthcheck)" ;;
            none | missing) ;;  # no healthcheck; a missing container fails above
            *)
                smoke_fail "$name: its healthcheck says '$st'$([ "$st" = starting ] && echo " after ${START_WAIT}s")"
                docker inspect -f '{{if .State.Health}}{{range .State.Health.Log}}{{.Output}}{{end}}{{end}}' "$name" 2>/dev/null |
                    tail -n 3 | cut -c1-200 | masked || true
                # /health/deep answers only ok/fail; the why is the api's log line.
                if [ "$svc" = api ]; then say "  the reason: docker logs $name 2>&1 | grep 'Deep health check failed' | tail -n 1"; fi
                ;;
        esac
    done
}

# No Traceback / ERROR line in the logs since `since`, and no Telegram token
# in any log. Soft on production (review M3: reported loudly, never a
# rollback by itself), a failure on staging.
check_logs() {
    local since=$1 svc name n
    for svc in api dashboard telegram_bot; do
        name="${NAME}_$svc"
        docker inspect "$name" >/dev/null 2>&1 || continue
        n=$(docker logs --since "$since" "$name" 2>&1 | grep -cE 'Traceback|(^|[^A-Za-z])ERROR([^A-Za-z]|$)' || true)
        if [ "${n:-0}" = 0 ]; then
            smoke_ok "$name log clean since $since"
        else
            smoke_soft "$name: $n Traceback/ERROR line(s) since $since (first lines below)"
            docker logs --since "$since" "$name" 2>&1 | grep -E 'Traceback|(^|[^A-Za-z])ERROR([^A-Za-z]|$)' |
                head -n 5 | masked || true
        fi
        n=$(docker logs "$name" 2>&1 | grep -cE "$TOKEN_RE" || true)
        if [ "${n:-0}" = 0 ]; then smoke_ok "$name: no Telegram token in its log"; else smoke_soft "$name: a Telegram token is in its log ($n line(s); not shown): rotate the token (BotFather) and clear the log"; fi
    done
}

# The deeper checks, inside the api container (app/ops/smoke.py): database
# quick_check and write lock, storage, a signed-in /api/auth/me, /api/reports
# and /reports through nginx as the disabled smoke account (a session made
# and deleted there, never shown), and a PDF printed by its Chromium from a
# made-up report. No AI, no real case. A release from before the command
# (a rollback to an older commit) skips it. Its exit 3 -- only the smoke
# account can't be used (someone else holds its name) -- is not the
# release's fault: soft.
check_in_container() {
    local name="${NAME}_api" out rc=0
    if [ ! -f "$DIR/apps/bot-service/app/ops/smoke.py" ]; then
        say "  in-container smoke: skipped (this release has no app/ops/smoke.py)"
        return 0
    fi
    out=$(limited 300 docker exec "$name" python -m app.ops.smoke 2>&1) || rc=$?
    [ -z "$out" ] || printf '%s\n' "$out" | head -n 40 | masked
    if [ "$rc" = 0 ]; then
        smoke_ok "in-container smoke: database, storage, signed-in pages, a PDF (python -m app.ops.smoke)"
    elif [ "$rc" = 3 ]; then
        smoke_soft "in-container smoke: the smoke account can't be used (lines above say what to rename); not the release's fault -- but until it is fixed the signed-in checks don't run, so a release that breaks signing in is NOT rolled back"
    elif [ "$rc" = 4 ]; then
        # S-M7 review M1: what the OTHER stack wrote in the shared AI folder
        # (or the folder's modes) never rolls a good release back.
        smoke_soft "in-container smoke: this stack can't use all of the shared AI folder (lines above) -- another stack's files or the folder's modes, not this release: production's AI uses its own window for them, staging's waits. bash infra/compose.sh $ENV_NAME up -d runs the ownership step again"
    else
        smoke_fail "in-container smoke (python -m app.ops.smoke in $name) exited $rc (lines above)"
    fi
}

# QA-G11-14: the certificate browsers get for this stack's name -- a
# read-only TLS handshake to the host nginx (127.0.0.1:443), only its end
# date and whether it is for that name kept -- and a certbot timer to renew
# it. Never certbot (not even --dry-run), never an nginx reload or restart,
# nothing read under /etc/letsencrypt: production's certificate is Solv's
# too, so how it is renewed is the owner's call.
check_cert() {
    local host=${URL#https://} pem end end_s now days left match
    pem=$(echo | limited 10 openssl s_client -connect 127.0.0.1:443 -servername "$host" 2>/dev/null || true)
    end=$(printf '%s\n' "$pem" | openssl x509 -noout -enddate 2>/dev/null | sed -n 's/^notAfter=//p' | head -n 1 || true)
    end_s=
    [ -z "$end" ] || end_s=$(date -u -d "$end" +%s 2>/dev/null || true)
    # Review L4: nginx with no site for the name answers with its default
    # site's certificate (another app's), so it must be for the name.
    match=$(printf '%s\n' "$pem" | openssl x509 -noout -checkhost "$host" 2>/dev/null || true)
    now=$(date -u +%s)
    if ! [[ "$end_s" =~ ^[0-9]+$ ]]; then
        smoke_warn "couldn't read $host's certificate on 127.0.0.1:443: look at it now (the owner decides about a renewal: the certificate is shared with Solv)"
    elif [[ "$match" != *"$host does match certificate"* ]]; then
        smoke_warn "the certificate 127.0.0.1:443 serves for $host is NOT for $host (another site's, or it can't be checked): the host nginx may have no site for $host. Tell the owner, who decides (nginx and the certificate are shared with Solv; never reload nginx from here). Look: curl -sv -o /dev/null https://$host/ 2>&1 | grep -iE 'subject|issuer|expire'"
    else
        days=$(((end_s - now) / 86400))
        if [ "$end_s" -gt "$now" ] && [ "$days" -ge "$CERT_WARN_DAYS" ]; then
            smoke_ok "$host's certificate: $days days left (until $end)"
        else
            left="ends in $days day(s)"
            # Review L3: on the seconds (the days are cut toward 0, so one
            # that ended an hour ago is 0 days).
            [ "$end_s" -gt "$now" ] || left="has ENDED"
            [ "$days" -ge 7 ] || left="$left -- RENEW NOW"
            smoke_warn "$host's certificate $left ($end): certbot renews at 30 days left, so its renewal is failing. Tell the owner, who decides (the certificate is shared with Solv; never certbot from here). Look: systemctl list-timers | grep certbot"
        fi
    fi
    if systemctl is-active --quiet certbot.timer 2>/dev/null || systemctl is-active --quiet snap.certbot.renew.timer 2>/dev/null; then
        smoke_ok "a certbot timer is active (it renews the certificate)"
    else
        smoke_warn "no active certbot timer (certbot.timer, snap.certbot.renew.timer): nothing renews $host's certificate. Tell the owner, who decides (shared with Solv)"
    fi
}

# QA-G10-3: the newest NIGHTLY copy (the cron line, 19:30 UTC), by the UTC
# time in its name, in backup.sh's nightly pool -- never .last_backup, which
# this deploy's own pre-deploy copy has just made new (it would hide a dead
# cron line). Production only (staging has no backups). Read-only: sudo -n
# ls; never the crontab, never backup.sh.
check_nightly() {
    local name ts at_s newest age
    [ "$ENV_NAME" = prod ] || return 0
    at_s=''
    newest=''
    # Review L5: a name that isn't a real date (month 13) is passed over, so
    # it can't hide the good copies older than it.
    while IFS= read -r name; do
        ts=${name#carlink-nightly-}
        at_s=$(date -u -d "${ts:0:4}-${ts:4:2}-${ts:6:2} ${ts:9:2}:${ts:11:2}:${ts:13:2}" +%s 2>/dev/null || true)
        if [[ "$at_s" =~ ^[0-9]+$ ]]; then newest=$name; break; fi
    done < <(sudo -n ls -1 "$NIGHTLY_DIR" 2>/dev/null | tr -d '\r' |
        grep -E '^carlink-nightly-[0-9]{8}-[0-9]{6}\.db$' | sort -r || true)
    if [ -z "$newest" ]; then
        smoke_warn "no nightly backup copy in $NIGHTLY_DIR (or it can't be read): the nightly backup may never have run. Look: crontab -l | grep carlink; tail -n 20 ~/carlink-backup.log"
        return 0
    fi
    age=$(($(date -u +%s) - at_s))
    if [ "$age" -lt -3600 ]; then
        # ... and one dated in the future (a clock step, a copy from another
        # machine) says nothing about whether the cron line still runs.
        smoke_warn "the newest nightly backup copy is dated $((-age / 3600)) hour(s) in the FUTURE ($newest): this VM's clock or that copy is wrong, so whether the nightly backup still runs is unknown. Look: date -u; crontab -l | grep carlink; tail -n 20 ~/carlink-backup.log"
    elif [ "$age" -gt $((26 * 3600)) ]; then
        smoke_warn "the newest nightly backup copy is $((age / 3600)) hours old ($newest; the cron line runs at 19:30 UTC): the nightly backup has stopped. Look: crontab -l | grep carlink; tail -n 20 ~/carlink-backup.log"
    else
        smoke_ok "the newest nightly backup copy is $((age / 3600)) hour(s) old ($newest)"
    fi
}

# Whether the checked-out release has the deep health check (from 26 Nov
# 2026). An older one answers /api/health/deep like any signed-out route
# (401): review M1.
has_deep_health() { [ -f "$DIR/apps/bot-service/app/ops/health.py" ]; }

# Ends a smoke pass: 0 PASS, 1 FAIL, 2 PASS but with soft warnings
# (production only).
smoke_verdict() {
    local what=$1
    if [ "$SMOKE_FAILS" != 0 ]; then say "$what: FAIL ($SMOKE_FAILS)"; return 1; fi
    if [ "$SMOKE_SOFT" != 0 ]; then
        say "$what: PASS, BUT $SMOKE_SOFT WARNING(S) (above) for a person to look at -- warnings never roll production back"
        return 2
    fi
    say "$what: PASS"
}

smoke() {
    local since=$1 baseline=$2 body= code waited=0 mounts robots
    SMOKE_FAILS=0
    SMOKE_SOFT=0
    say "smoke checks on 127.0.0.1:$PORT ($ENV_NAME)"
    while :; do
        body=$(curl -s --max-time 5 "http://127.0.0.1:$PORT/api/health" 2>/dev/null || true)
        [[ "$body" == *'"ok"'* ]] && break
        [ "$waited" -lt "$START_WAIT" ] || break
        sleep 5
        waited=$((waited + 5))
    done
    if [[ "$body" == *'"ok"'* ]]; then smoke_ok "/api/health ok"; else smoke_fail "/api/health not ok after ${START_WAIT}s: ${body:-no answer}"; fi
    if [ "$SMOKE_SETTLE" -gt 0 ]; then
        say "  waiting ${SMOKE_SETTLE}s for any restart to show"
        sleep "$SMOKE_SETTLE"
    fi
    for path in /api/auth/me /api/reports /api/system/info; do
        code=$(http_code "$path")
        if [ "$code" = 401 ]; then smoke_ok "$path 401 signed out"; else smoke_fail "$path answered $code signed out (want 401)"; fi
    done
    code=$(http_code /api/catalogue-worker/claim)
    if [ "$code" = 404 ]; then smoke_ok "worker route 404 from outside"; else smoke_fail "/api/catalogue-worker/claim answered $code (want 404)"; fi
    code=$(http_code /api/health/deep)
    if has_deep_health; then
        if [ "$code" = 404 ]; then smoke_ok "/api/health/deep 404 from outside (inside only)"; else smoke_fail "/api/health/deep answered $code through nginx (want 404: it is the container's own check)"; fi
    elif [ "$code" = 401 ] || [ "$code" = 404 ]; then
        smoke_ok "/api/health/deep $code from outside (a release from before the deep check)"
    else
        smoke_fail "/api/health/deep answered $code through nginx (want 401 or 404 from this older release)"
    fi
    code=$(http_code /login)
    if [ "$code" = 200 ]; then smoke_ok "/login 200"; else smoke_fail "/login answered $code (want 200)"; fi

    check_containers "$baseline"
    check_users
    check_in_container
    check_health
    check_logs "$since"

    body=$(curl -s --max-time 10 "http://127.0.0.1:$PORT/api/auth/signup" || true)
    if [ "$ENV_NAME" = staging ]; then
        if [[ "$body" == *'"open":false'* || "$body" == *'"open": false'* ]]; then
            smoke_ok "signups closed"
        else
            smoke_fail "signups are not closed on staging (${body:-no answer}): docker exec ${NAME}_api python scripts/seed_staging.py --close-signups-only"
        fi
        # Review L9, changed by the owner on 23 Nov: no basic-auth pop-up. The
        # app's own sign-in guards staging, and signups are closed (checked
        # above). https must reach staging's sign-in page through the host
        # site, whose robots.txt keeps search engines out.
        code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$URL/login" || true)
        robots=$(curl -s --max-time 10 "$URL/robots.txt" || true)
        if [ "$code" = 200 ] && [[ "$robots" == *"Disallow: /"* ]]; then
            smoke_ok "$URL/login 200 over https; its robots.txt keeps search engines out"
        else
            smoke_fail "$URL/login answered '$code' (robots.txt: '${robots:0:40}'): the host nginx site with https isn't in place -- don't use staging until it is (README first setup, step 5)"
        fi
        # Review L14: production must still count its AI use in the shared folder.
        mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' carlink_api 2>/dev/null || true)
        if [[ " $mounts " == *" /app/ai-shared "* ]]; then
            smoke_ok "production mounts the shared AI folder"
        elif [ "$ALLOW_UNSHARED_PROD" = 1 ] || [ "$(record_value "$DIR" allow_unshared_prod)" = 1 ]; then
            warn "production doesn't mount the shared AI folder yet (--allow-unshared-prod)"
        else
            smoke_fail "production's carlink_api doesn't mount the shared AI folder (a by-hand compose without it?): bash infra/compose.sh prod up -d"
        fi
    else
        say "  signups: ${body:-no answer} (production's own switch, not checked)"
    fi
    check_cert
    check_nightly
    smoke_verdict smoke
}

# The owner's gate: 0 restarts. Errors that start after the first minutes
# (a crash loop, a background job) show here: restarts, health and the logs
# again, SMOKE_RECHECK seconds later. After a deploy only.
late_check() {
    local since=$1 baseline=$2
    [ "$SMOKE_RECHECK" -gt 0 ] || return 0
    SMOKE_FAILS=0
    SMOKE_SOFT=0
    say "second look in ${SMOKE_RECHECK}s: restarts, health, logs since up"
    sleep "$SMOKE_RECHECK"
    check_containers "$baseline"
    check_health
    check_logs "$since"
    smoke_verdict "second look"
}

write_record() {
    local file="$DIR/.deployed" tmp
    tmp="$file.tmp.$$"
    {
        echo "# What runs in this stack now (infra/deploy.sh). The production tree check reads staging's."
        echo "env=$ENV_NAME"
        echo "ref=$REF"
        echo "commit=$SHA"
        echo "tree=$TREE"
        echo "at=$DEPLOYED_AT"
        echo "up_at=$UP_AT"
        echo "by=${USER:-$(id -un)}"
        # The release that ran before this one (a rollback by hand goes
        # there). After an automatic rollback: the one before the release
        # now running again -- never the release that failed, which is
        # rolled_back_from.
        echo "previous=$ROLLBACK"
        echo "smoke=$SMOKE"
        echo "smoke_at=$(now_utc)"
        echo "fast_lane=$FAST_LANE"
        echo "backup=$BACKUP_NOTE"
        echo "compose=${FILES[*]}"
        echo "allow_unshared_prod=$ALLOW_UNSHARED_PROD"
        echo "restarts=$RESTARTS"
        echo "release=$RELEASE_TAG"
        echo "build=$BUILD"
        echo "up=$UP_STATE"
        echo "nginx=$NGINX_STATE"
        echo "images=$IMAGES"
        echo "rolled_back_from=$ROLLED_BACK_FROM"
        echo "data=$DATA_NOTE"
        # C1: the detection profile record_deploy read (unknown: no running api).
        echo "profile=$PROFILE"
        # The last release that passed its smoke (where the next rollback
        # goes when this one didn't pass: second review N7).
        if [ "$SMOKE" = pass ] || [ "$SMOKE" = logs ]; then
            echo "last_good=$SHA"
            echo "last_good_previous=$ROLLBACK"
        else
            echo "last_good=$CARRY_GOOD"
            echo "last_good_previous=$CARRY_GOOD_PREV"
        fi
    } >"$tmp" && mv "$tmp" "$file"
}

if [ "$SMOKE_ONLY" = 1 ]; then
    since=${SINCE:-$(record_value "$DIR" up_at)}
    since=${since:-$(record_value "$DIR" at)}
    since=${since:-10m}
    rc=0
    smoke "$since" "$(record_value "$DIR" restarts)" || rc=$?
    case "$rc" in 0) SMOKE=pass ;; 2) SMOKE=logs ;; *) SMOKE=fail ;; esac
    # The record says what passed: a later run may clear a first one that
    # failed on something passing (the production tree check reads it).
    if [ -f "$DIR/.deployed" ] && [ "$(record_value "$DIR" commit)" = "$(git -C "$DIR" rev-parse HEAD)" ]; then
        # profile= (C1): the id the running containers have now. docker exec
        # reads the container's environment, fixed when it was created: it
        # differs from the record's only when the stack was recreated with
        # other switches since (an edited infra/.env alone shows nothing).
        { sed -i.bak -e "s/^smoke=.*/smoke=$SMOKE/" -e "s/^smoke_at=.*/smoke_at=$(now_utc)/" "$DIR/.deployed" &&
            rm -f "$DIR/.deployed.bak" &&
            printf '%s env=%s smoke-only=%s commit=%s by=%s profile=%s\n' "$(now_utc)" "$ENV_NAME" "$SMOKE" \
                "$(record_value "$DIR" commit)" "${USER:-$(id -un)}" "$(stack_profile)" >>"$DEPLOY_LOG"; } ||
            warn "couldn't update the record (disk full?)"
    fi
    # 0 PASS, 1 FAIL, 2 (production) PASS with warnings for a person to look at.
    [ "$rc" = 0 ] || [ "$rc" = 2 ] || rc=1
    exit "$rc"
fi

# ------------------------------------------------------------------ checks before any change
say "$ENV_NAME: $REF -> $DIR (compose project $PROJECT)"

origin=$(git -C "$DIR" remote get-url origin 2>/dev/null || true)
[[ "$origin" == *"$REPO_SLUG"* ]] || die "$DIR's origin is '$origin', not $REPO_SLUG"
dirty=$(git -C "$DIR" status --porcelain --untracked-files=no)
[ -z "$dirty" ] || die "$DIR has local edits to tracked files (a checkout would carry or lose them): git -C $DIR status"

file_project=$(env_value "$ENV_FILE" COMPOSE_PROJECT_NAME)
file_name=$(env_value "$ENV_FILE" CARLINK_NAME)
file_port=$(env_value "$ENV_FILE" NGINX_PORT)
[ -z "${COMPOSE_PROJECT_NAME:-}${CARLINK_NAME:-}${NGINX_PORT:-}${TELEGRAM_BOT_TOKEN:-}" ] ||
    say "note: compose variables exported in this shell are ignored (each stack takes them from its own infra/.env)"

if [ "$ENV_NAME" = staging ]; then
    [ -f "$ENV_FILE" ] || die "no $ENV_FILE (cp infra/staging.env.example infra/.env, then fill it: README first setup, step 4)"
    perms=$(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo 600)
    [[ "$perms" =~ ^[0-7]00$ ]] || die "$ENV_FILE holds a key and is mode $perms: chmod 600 $ENV_FILE"
    [ "$file_project" != infra ] || die "staging's compose project would be 'infra' -- production's (it would take over the live containers)"
    [ -z "$file_project" ] || [ "$file_project" = "$PROJECT" ] || die "$ENV_FILE: COMPOSE_PROJECT_NAME must be $PROJECT, not '$file_project'"
    [ "$file_name" = "$NAME" ] || die "$ENV_FILE: CARLINK_NAME must be $NAME (got '${file_name:-unset}': production's names otherwise)"
    { [ -n "$file_port" ] && [ "$file_port" != 8080 ]; } || die "$ENV_FILE: NGINX_PORT must be set, and not 8080 (production's); 8081"
    [ "$file_port" = 8081 ] || warn "$ENV_FILE: NGINX_PORT=$file_port, the host nginx site expects 8081"
    [ -n "$(env_value "$ENV_FILE" GEMINI_API_KEY)" ] || die "$ENV_FILE: GEMINI_API_KEY is empty (README first setup copies production's without showing it)"
    profiles=$(env_value "$ENV_FILE" COMPOSE_PROFILES)
    if [[ ",$profiles," == *",telegram,"* ]] && [ -z "$(env_value "$ENV_FILE" TELEGRAM_BOT_TOKEN)" ]; then
        die "COMPOSE_PROFILES has telegram but TELEGRAM_BOT_TOKEN is empty (a separate TEST bot's token)"
    fi
    if [[ ",$(stack_profiles)," == *",telegram,"* ]]; then
        say "staging's Telegram bot: on (the TEST bot's token in $ENV_FILE; checked below not to be production's)"
    else
        say "staging's Telegram bot: off (no TELEGRAM_BOT_TOKEN in $ENV_FILE)"
    fi
    # The shared AI quota folder: staging sends no AI request without it,
    # and production must count its own requests there too.
    [ -d "$AI_SHARED_DIR" ] || die "no shared AI quota folder $AI_SHARED_DIR (README first setup, step 2: sudo install -d -m 700 $AI_SHARED_DIR)"
    mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' carlink_api 2>/dev/null || true)
    if [[ " $mounts " != *" /app/ai-shared "* ]]; then
        if [ "$ALLOW_UNSHARED_PROD" = 1 ]; then
            warn "production's carlink_api doesn't mount $AI_SHARED_DIR yet: staging can't see production's AI use (--allow-unshared-prod). Its own caps still hold."
        else
            die "production's carlink_api doesn't mount the shared AI folder, so staging can't see production's use of the one key. Deploy production with the folder in place first, or --allow-unshared-prod for the first staging deploy only."
        fi
    fi
    # The flags list for gate D. No secret is ever listed (review L4): names
    # with KEY / TOKEN / SECRET / PASS are left out, and anything shaped like
    # a Google key or a bot token is masked.
    flag_lines() {
        grep -E '^(CARLINK_RUN_AS|GEMINI_|INTAKE_|TELEGRAM_FULL_DETECTION|TELEGRAM_CHAT_FULL_DETECTION|TELEGRAM_PDF_IN_CHAT|TELEGRAM_KEEP_UNNAMED_PARTS|TELEGRAM_PLATE_FROM_WORDS|TELEGRAM_STORY_CLEAN|TELEGRAM_PLATE_CHECK|ANNEX_SENSOR_END|CATALOGUE_ENABLED|PHOTO_|RETENTION_|LEARNED_LINKS_)' "$1" 2>/dev/null |
            grep -vE '^[A-Z0-9_]*(KEY|TOKEN|SECRET|PASS)[A-Z0-9_]*=' |
            sed -E "s/$GKEY_RE/<key>/g; s/$TOKEN_RE/<token>/g" | sort || true
    }
    flags=$(diff <(flag_lines "$PROD_DIR/infra/.env") <(flag_lines "$ENV_FILE") || true)
    if [ -n "$flags" ]; then
        say "flags that differ from production's infra/.env (< production, > staging) -- the gate's D list:"
        printf '%s\n' "$flags" | grep -E '^[<>]' | sed 's/^/deploy:   /' || true
    else
        say "flags: the same as production's"
    fi
else
    [ -z "$file_project" ] || [ "$file_project" = infra ] || die "$ENV_FILE: COMPOSE_PROJECT_NAME=$file_project; production is 'infra'"
    [ -z "$file_name" ] || [ "$file_name" = carlink ] || die "$ENV_FILE: CARLINK_NAME=$file_name; production's containers are carlink_*"
    [ -z "$file_port" ] || [ "$file_port" = 8080 ] || die "$ENV_FILE: NGINX_PORT=$file_port; production is 127.0.0.1:8080 (the host nginx site's upstream)"
    prod_secrets
    if [ -d "$AI_SHARED_DIR" ]; then
        say "the shared AI quota folder $AI_SHARED_DIR is there: production mounts it (docker-compose.ai-shared.yml)"
    else
        say "no shared AI quota folder ($AI_SHARED_DIR): production keeps its own AI window, as before"
    fi
fi

# ------------------------------------------------------------------ the data (production)
# Review H2: what a release's start may change for good in production's
# database -- the one-time data steps' marks (app_settings "upgrade:*",
# reports/db.py _once) and the schema -- every table's SQL, its columns
# (type, NOT NULL, default, primary key) and its indexes (unique or not, the
# autoindexes of UNIQUE constraints included), every index, view and
# trigger with the table it belongs to -- read from the live file (the
# host's python3, read-only), as JSON; {"error": ...} when it can't be read.
read -r -d '' FINGERPRINT_PY <<'PY' || true
import json, pathlib, sqlite3, sys
try:
    con = sqlite3.connect(pathlib.Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        objects, owners, columns, indexes = {}, {}, {}, {}
        for kind, name, table, sql in con.execute(
                "select type, name, tbl_name, sql from sqlite_master where name not like 'sqlite_%'"):
            objects[f"{kind}:{name}"] = sql or ""
            owners[f"{kind}:{name}"] = table
            if kind == "table":
                quoted = name.replace('"', '""')
                columns[name] = {r[1]: [str(r[2] or "").upper(), int(r[3]), r[4], int(r[5])]
                                 for r in con.execute(f'pragma table_info("{quoted}")')}
                indexes[name] = {r[1]: [int(r[2]), r[3]] for r in con.execute(f'pragma index_list("{quoted}")')}
        marks = sorted(r[0] for r in con.execute("select key from app_settings where key like 'upgrade:%'")) \
            if "table:app_settings" in objects else []
    finally:
        con.close()
    print(json.dumps({"v": 1, "marks": marks, "objects": objects, "owners": owners, "columns": columns, "indexes": indexes}))
except Exception as exc:
    print(json.dumps({"error": type(exc).__name__}))
PY

# Second review N1, third review P4, fourth review R1: how two fingerprints
# differ, one line --
#   same | additive <what> | data <new one-time steps> | changed <what> | unknown <why>
# "additive" -- new tables (with whatever they hold), new columns (ALTER
# TABLE ... ADD COLUMN, wherever SQLite puts them in the table's text),
# plain indexes and views; nothing gone or changed, no new step -- still
# rolls back: older code ignores them. "changed" also covers what
# constrains the old code on a table it already uses: a new UNIQUE index (or
# UNIQUE constraint), a new trigger, the table rebuilt with another
# definition (a CHECK, a UNIQUE, a default). An index that already existed
# and is only asserted again (CREATE ... IF NOT EXISTS, as reports/db.py's
# _ADDED_INDEXES do at every start) changes nothing: "same". With --items,
# then what a release must know to run on the new data (fourth review R2).
read -r -d '' COMPARE_PY <<'PY' || true
import json, sys

def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.loads(f.read().strip() or "{}")
    except (OSError, ValueError):
        return None
    # Fourth review R8: a fingerprint of another version can't be compared.
    return data if isinstance(data, dict) and "marks" in data and data.get("v") == 1 else None

def squash(sql):
    return " ".join((sql or "").split())

def top_commas(text):
    """The commas of a column list outside brackets and quotes."""
    depth, quote, count = 0, None, 0
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            count += 1
    return count

def columns_added(old, new, count):
    """Fourth review R1: new is old with `count` column definitions put in at
    one place -- what ALTER TABLE ... ADD COLUMN does: SQLite writes
    ", <column>" after the last column, before a table constraint such as
    SQLAlchemy's "PRIMARY KEY (id)" on its own line; several ALTERs land
    next to each other. Anything else (a CHECK, a UNIQUE, a constraint
    clause) is the table rebuilt."""
    n = len(new) - len(old)
    if n <= 0 or count <= 0:
        return False
    p = 0
    while p < len(old) and old[p] == new[p]:
        p += 1
    s = 0
    while s < len(old) and old[-1 - s] == new[-1 - s]:
        s += 1
    # The common start can run past the place (", x" and the ", PRIMARY
    # KEY" after it both begin with ", "): every place in between is tried.
    return any(new[k:k + n].lstrip().startswith(",") and top_commas(new[k:k + n]) == count
               for k in range(max(0, len(old) - s), p + 1))

before, after = load(sys.argv[1]), load(sys.argv[2])
items = sys.argv[3:4] == ["--items"]
if before is None or after is None:
    print("unknown: the database's marks couldn't be read " + ("before the start" if before is None else "after the start"))
    sys.exit(0)
new_marks = [m[len("upgrade:"):] for m in after["marks"] if m not in before["marks"]]
old_tables = {o.split(":", 1)[1] for o in before["objects"] if o.startswith("table:")}
owners = after.get("owners") or {}
changed, named, added = [], [], []
changed += [f"one-time step mark gone: {m}" for m in before["marks"] if m not in after["marks"]]
for obj, sql in before["objects"].items():
    kind, name = obj.split(":", 1)
    if obj not in after["objects"]:
        changed.append(f"{kind} {name} dropped")
    elif kind == "table":
        new_sql = after["objects"][obj]
        count = len([c for c in (after["columns"].get(name) or {}) if c not in (before["columns"].get(name) or {})])
        if squash(sql) != squash(new_sql) and not columns_added(sql or "", new_sql or "", count):
            changed.append(f"table {name} rebuilt with another definition (a CHECK, UNIQUE or default may constrain the old code)")
    elif squash(after["objects"][obj]) != squash(sql):
        changed.append(f"{kind} {name} changed")
for table, cols in before["columns"].items():
    now = after["columns"].get(table)
    if now is None:
        continue  # reported as dropped above
    for col, shape in cols.items():
        if col not in now:
            changed.append(f"column {table}.{col} dropped")
        elif now[col][:2] != shape[:2]:
            changed.append(f"column {table}.{col} changed ({shape[0] or '?'} -> {now[col][0] or '?'})")
        elif now[col][2:] != shape[2:]:
            changed.append(f"column {table}.{col}: its default or primary key changed")
    added += [f"column {table}.{c}" for c in now if c not in cols]
for table, idx in (before.get("indexes") or {}).items():
    now = (after.get("indexes") or {}).get(table)
    if now is None:
        continue
    for name, (unique, _origin) in idx.items():
        if name not in now:
            changed.append(f"index {name} on {table} dropped")
        elif now[name][0] != unique:
            changed.append(f"index {name} on {table}: unique {bool(unique)} -> {bool(now[name][0])}")
    for name, (unique, _origin) in now.items():
        if name not in idx and unique:
            what = f"a new UNIQUE index {name} on {table} (the old code's writes may fail)"
            if name.startswith("sqlite_"):
                changed.append(what)  # a constraint's own index: the table was rebuilt
            else:
                named.append((name, what))
for obj, sql in after["objects"].items():
    if obj in before["objects"]:
        continue
    kind, name = obj.split(":", 1)
    on_old_table = kind != "table" and owners.get(obj) in old_tables
    if kind == "trigger" and on_old_table:
        named.append((name, f"a new trigger {name} on {owners.get(obj)} (it acts on the old code's writes)"))
    elif kind == "index" and on_old_table and squash(sql).upper().startswith("CREATE UNIQUE INDEX"):
        pass  # reported with the indexes above
    else:
        added.append(f"{kind} {name}")
other = list(dict.fromkeys(changed))
named = list(dict.fromkeys(named))
if new_marks:
    print("data new one-time steps: " + ", ".join(new_marks))
elif other or named:
    print("changed " + "; ".join(other + [what for _name, what in named]))
elif added:
    print("additive " + "; ".join(added))
else:
    print("same")
# Fourth review R2: with --items, what a release must know to run on these
# data, one per line: "mark <step>" and "name <UNIQUE index or trigger>"
# (its code names them), "other <what>" (anything else).
if items:
    for m in new_marks:
        print(f"mark {m}")
    for name, _what in named:
        print(f"name {name}")
    for what in other:
        print(f"other {what}")
PY

# Writes the stack's data fingerprint to $1 (production, or a staging
# rehearsal; an empty file when it can't be read, which compares as
# "unknown", never as "the same").
data_fingerprint() {
    local vol
    : >"$1"
    [ "$CHECKS_DATA" = 1 ] || return 0
    # The stack's own volume: infra_bot_data, or staging's when rehearsing.
    vol=$(docker volume inspect "${PROJECT}_bot_data" --format '{{.Mountpoint}}' 2>/dev/null || true)
    [ -n "$vol" ] || return 0
    sudo python3 -c "$FINGERPRINT_PY" "$vol/carlink.db" 2>/dev/null | tr -d '\r' | head -n 1 >"$1" || true
}

# The commands a person is told (fourth review R4: the stack's own; a
# staging rehearsal's carry --rehearse-rollback). deploy_cmd <release>
# [more options].
deploy_cmd() {
    local ref=$1
    shift
    printf 'bash infra/deploy.sh --env %s --ref %s' "$ENV_NAME" "$ref"
    [ "$ENV_NAME" != prod ] || printf ' --fast-lane "rollback"'
    [ "$REHEARSE" = 0 ] || printf ' --rehearse-rollback'
    [ "$#" = 0 ] || printf ' %s' "$@"
    printf '\n'
}

# The pre-deploy copy a restore would take (the runbook's 1b).
backup_copy() {
    if [ "$ENV_NAME" != prod ]; then
        printf '%s\n' "<a copy of staging's database from before the rehearsal: bash infra/restore.sh --env staging --snapshot>"
    elif [ "${BACKUP_NOTE:-none}" = none ] || [ "$BACKUP_NOTE" = skipped ]; then
        printf '%s\n' "<the copy from before this release: this deploy made none (--no-backup); see the runbook>"
    else
        printf '%s\n' "${BACKUP_NOTE#* }"
    fi
}

# restore_cmd [the copy]: the restore of the runbook's 1b.
restore_cmd() {
    local copy=${1:-$(backup_copy)}
    if [ "$ENV_NAME" = prod ]; then
        printf 'bash infra/restore.sh --env prod --from %s --yes-really\n' "$copy"
    else
        printf 'bash infra/restore.sh --env staging --from %s\n' "$copy"
    fi
}

# The verdict of two fingerprint files: COMPARE_PY's one line.
compare_data() {
    local v
    v=$(python3 -c "$COMPARE_PY" "$1" "$2" 2>/dev/null | tr -d '\r' | head -n 1 || true)
    printf '%s\n' "${v:-unknown: the comparison did not run}"
}

# A verdict as the record's data= note.
data_note() {
    case "$1" in
        same) printf 'same\n' ;;
        additive*) printf 'additive: %s\n' "${1#additive }" ;;
        data*) printf 'changed: %s\n' "${1#data }" ;;
        changed*) printf 'changed: the schema: %s\n' "${1#changed }" ;;
        *) printf '%s\n' "$1" ;;
    esac
}

# Fourth review R2: what release $1's code doesn't know of the changes
# between fingerprints $2 and $3, which release $4 made, one per line. A
# one-time step, a UNIQUE index, a trigger: known when its code names it
# (a squash or a cherry-pick of the release that made it does; a revert of
# it doesn't). Anything else: known only when $1 contains $4.
not_known_by() {
    local sha=$1 made_by=$4 out kind item
    out=$(python3 -c "$COMPARE_PY" "$2" "$3" --items 2>/dev/null | tr -d '\r') || out=
    if [ -z "$out" ]; then
        printf '%s\n' "(the comparison did not run)"
        return 0
    fi
    while read -r kind item; do
        case "$kind" in
            mark | name)
                git -C "$DIR" grep -q -w -F -e "$item" "$sha" -- apps/bot-service/app 2>/dev/null ||
                    printf '%s\n' "$item" ;;
            other)
                git -C "$DIR" merge-base --is-ancestor "$made_by" "$sha" 2>/dev/null || printf '%s\n' "$item" ;;
        esac
    done < <(printf '%s\n' "$out" | tail -n +2)
    return 0
}

# Fifth review F1: the names in a fingerprint that a release's code can
# know -- one-time step marks, UNIQUE indexes (not a constraint's own) and
# triggers -- one per line. Sixth review L-b: exit 1 when the data couldn't
# be read (no file, not JSON, {"error": ...}, another version) -- not the
# same as data with no names.
read -r -d '' NAMES_PY <<'PY' || true
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        d = json.load(f)
except (OSError, ValueError):
    sys.exit(1)
if not (isinstance(d, dict) and "marks" in d and d.get("v") == 1):
    sys.exit(1)
names = [m[len("upgrade:"):] for m in d.get("marks") or [] if m.startswith("upgrade:")]
for idx in (d.get("indexes") or {}).values():
    names += [n for n, (unique, _origin) in idx.items() if unique and not n.startswith("sqlite_")]
names += [o.split(":", 1)[1] for o in d.get("objects") or {} if o.startswith("trigger:")]
print("\n".join(dict.fromkeys(names)))
PY

# Fifth review F1, fix 2: going back, a check that needs no kept
# fingerprint -- every step mark, UNIQUE index and trigger in the data now
# ($2) that the running release's code names must be named by $1's code too.
# Sixth review L-a: one that neither release's code names is unknown to $1
# too when its name came or went in the code between them (a step retired
# after $1; --full-history: also on a branch merged meanwhile). Retired
# before $1 (it came and went before $1): left out. Prints the unknown ones.
names_unknown_to() {
    local sha=$1 out name pick
    out=$(python3 -c "$NAMES_PY" "$2" 2>/dev/null | tr -d '\r') || out=
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        git -C "$DIR" grep -q -w -F -e "$name" "$sha" -- apps/bot-service/app 2>/dev/null && continue
        # The history search matches the whole name, as the greps do: a longer
        # name that contains it (foo_v10 holds foo_v1) isn't it (batch review,
        # 12 Dec). A name that isn't a plain identifier is looked for as text.
        if [[ $name =~ ^[A-Za-z0-9_]+$ ]]; then
            pick=(--pickaxe-regex "-S(^|[^A-Za-z0-9_])${name}([^A-Za-z0-9_]|\$)")
        else
            pick=("-S$name")
        fi
        if git -C "$DIR" grep -q -w -F -e "$name" "$RUNNING" -- apps/bot-service/app 2>/dev/null ||
            [ -n "$(git -C "$DIR" log -1 --format=%H --full-history "${pick[@]}" "$sha..$RUNNING" -- apps/bot-service/app 2>/dev/null)" ]; then
            printf '%s\n' "$name"
        fi
    done <<<"$out"
    return 0
}

# Fourth review R2, fifth review F1: a release other than the running one
# may start only on data it knows. (1) What changed since $BACK_KEPT was
# taken -- just before the start of $BACK_FROM: the release coming in when
# it ran here before, else the running release -- must be known to it
# (not_known_by). (2) Going back (it doesn't contain the running release),
# whatever is kept or pruned: names_unknown_to. $1: the data now; $2: how
# they were read (for the line; empty on the first check). Sets
# BACK_VERDICT; 1 with BACK_WHY when it doesn't know them (and no
# --data-changed-ok).
data_known_check() {
    local now=$1 how=${2:-} missing=() since back=0 checked
    since="since ${BACK_FROM:0:12} $([ "$BACK_FROM" = "$SHA" ] && echo "last started" || echo started)"
    git -C "$DIR" merge-base --is-ancestor "$RUNNING" "$SHA" 2>/dev/null || back=1
    if [ -n "$BACK_KEPT" ]; then
        BACK_VERDICT=$(compare_data "$BACK_KEPT" "$now")
    else
        BACK_VERDICT="unknown: the data from before aren't kept"
    fi
    case "$BACK_VERDICT" in
        same | additive* | unknown*) ;;
        *) mapfile -t missing < <(not_known_by "$SHA" "$BACK_KEPT" "$now" "$RUNNING") ;;
    esac
    [ "$back" = 0 ] || mapfile -t -O "${#missing[@]}" missing < <(names_unknown_to "$SHA" "$now")
    if [ "${#missing[@]}" -eq 0 ]; then
        case "$BACK_VERDICT" in
            same) say "data${how:+ ($how)}: the same as before -- nothing changed $since" ;;
            additive*) say "data${how:+ ($how)}: only additions to the schema $since (${BACK_VERDICT#additive }): any release ignores them" ;;
            unknown*)
                [ -z "$BACK_KEPT" ] ||
                    warn "data${how:+ ($how)}: can't be compared with before -- $since ($BACK_VERDICT). If a one-time data step ran meanwhile, see the runbook (1b) first." ;;
            *) say "data${how:+ ($how)}: changed $since ($(data_note "$BACK_VERDICT")); ${SHA:0:12} knows those changes (its code has them): going on" ;;
        esac
        # Fifth review F1, fix 3: going back with no fingerprint of its own.
        # Sixth review L-b: "Checked" only when the data could be read
        # (NAMES_PY exits 1 when they couldn't: nothing was checked).
        if [ "$back" = 1 ] && [ "$BACK_FROM" != "$SHA" ] && [ -z "$how" ]; then
            if python3 -c "$NAMES_PY" "$now" >/dev/null 2>&1; then
                checked="Checked: the one-time steps, UNIQUE indexes and triggers the code names -- none unknown to it."
            else
                checked="NOT checked: the data couldn't be read -- not even the one-time steps, UNIQUE indexes and triggers in them."
            fi
            banner "WARNING: ${SHA:0:12} doesn't contain ${RUNNING:0:12}, and the data from before ${SHA:0:12} last ran here aren't kept." \
                "$checked" \
                "NOT checked: anything else changed since it ran (a column retyped, a table rebuilt). Look first: the data= of the deploys since it ran (~/carlink-deploy.log)." >&2
        fi
        return 0
    fi
    mapfile -t missing < <(printf '%s\n' "${missing[@]}" | awk '!seen[$0]++')
    if [ "$DATA_CHANGED_OK" = 1 ]; then
        if [ -z "$DATA_BACK_NOTE" ]; then
            banner "STARTING ${SHA:0:12} ON DATA IT DOESN'T KNOW (--data-changed-ok): ${missing[*]}" \
                "(the data $since: $(data_note "$BACK_VERDICT"))." \
                "Only if this is going back: next, as the runbook's 1b says: $(restore_cmd "<the pre-deploy copy from before those changes>")" >&2
        fi
        DATA_BACK_NOTE="started on data it doesn't know (--data-changed-ok): ${missing[*]}"
        return 0
    fi
    BACK_WHY="${SHA:0:12} doesn't know: ${missing[*]} -- in the data now ($since: $(data_note "$BACK_VERDICT")), but its code doesn't have them (a release from before them, or a revert). Old code on such data can corrupt it. Fix forward with a release that keeps them; or go back on purpose (the owner's call; everything since the pre-deploy copy is lost): this with --data-changed-ok, then restore.sh -- infra/RUNBOOK-rollback-restore.md, 1b."
    return 1
}

# Third review P1: the data as they were just before a start (production,
# or a staging rehearsal), kept beside .deployed as
# .data-before-<first 12 of the release>.json, so that a deploy of another
# release later compares with them. The running release started again (a
# redeploy, or the release a failed one rolls back to) keeps the one from
# its first start: all that changed since it last started.
keep_data_before() {
    local sha=$1 from=$2 keep
    [ "$CHECKS_DATA" = 1 ] || return 0
    keep="$DIR/.data-before-${sha:0:12}.json"
    if [ -s "$keep" ] && [ "$sha" = "$RUNNING" ]; then
        touch "$keep" 2>/dev/null || true  # started again: among the newest (prune_data_before)
        return 0
    fi
    if ! { [ -s "$from" ] && cp "$from" "$keep"; }; then
        warn "couldn't keep the data from before this start ($keep): a rollback by hand can't compare them"
    fi
    return 0
}

# ... and older ones only once that start has run (fourth review R8: a start
# that never came leaves the running release's own in place). Never
# removed (fifth review F1): the one just started, the running release's,
# the last good release's (FP_PROTECT); of the others the newest
# $KEEP_IMAGES - 1 stay.
prune_data_before() {
    local f c n=0 protect=" "
    [ "$CHECKS_DATA" = 1 ] || return 0
    for c in "$1" ${FP_PROTECT:-}; do protect+="$DIR/.data-before-${c:0:12}.json "; done
    while IFS= read -r f; do
        [ -n "$f" ] || continue
        [[ "$protect" != *" $f "* ]] || continue
        n=$((n + 1))
        [ "$n" -lt "$KEEP_IMAGES" ] || rm -f "$f" || true
    done < <(ls -1t "$DIR"/.data-before-*.json 2>/dev/null || true)
    return 0
}

# ------------------------------------------------------------------ the commit
git -C "$DIR" fetch --quiet --prune --tags origin || die "git fetch failed in $DIR"
SHA=
for candidate in "origin/$REF" "$REF"; do
    SHA=$(git -C "$DIR" rev-parse --verify --quiet "$candidate^{commit}" 2>/dev/null || true)
    [ -z "$SHA" ] || break
done
if [ -z "$SHA" ] && git -C "$DIR" fetch --quiet origin "$REF" 2>/dev/null; then
    SHA=$(git -C "$DIR" rev-parse --verify --quiet 'FETCH_HEAD^{commit}' || true)
fi
[ -n "$SHA" ] || die "no commit '$REF' in $REPO_SLUG (pushed? spelled right?)"
TREE=$(git -C "$DIR" rev-parse "$SHA^{tree}")
# What runs now (review L4): the release .deployed records -- not the
# clone's HEAD, which a hand may have moved. (ORIG_HEAD: what the running
# containers have bind-mounted.) Where a rollback goes (second review N7):
# the last release that PASSED its smoke -- the running one when it did,
# else the record's last_good= -- never one known to be broken.
ORIG_HEAD=$(git -C "$DIR" rev-parse HEAD)
RUNNING=$ORIG_HEAD
RUNNING_KNOWN=0
ROLLBACK=$ORIG_HEAD
PREV_OF_ROLLBACK=
GOOD_KNOWN=1
valid_commit() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] && git -C "$DIR" rev-parse --verify --quiet "$1^{commit}" >/dev/null; }
recorded=$(record_value "$DIR" commit)
if valid_commit "$recorded"; then
    RUNNING=$recorded
    [ "$(record_value "$DIR" up)" = failed ] || RUNNING_KNOWN=1
    [ "$recorded" = "$ORIG_HEAD" ] ||
        warn "the clone's HEAD ($ORIG_HEAD) isn't what $DIR/.deployed says runs ($recorded): a rollback goes to the recorded releases"
    case "$(record_value "$DIR" smoke)" in
        pass | logs)
            ROLLBACK=$recorded
            PREV_OF_ROLLBACK=$(record_value "$DIR" previous) ;;
        *)
            last_good=$(record_value "$DIR" last_good)
            if valid_commit "$last_good"; then
                ROLLBACK=$last_good
                PREV_OF_ROLLBACK=$(record_value "$DIR" last_good_previous)
                warn "the running release ${recorded:0:12} failed its smoke: a rollback goes to the last one that passed, ${last_good:0:12}"
            else
                ROLLBACK=$recorded
                GOOD_KNOWN=0
                warn "the running release ${recorded:0:12} failed its smoke, and no earlier release is recorded as passing: a failed smoke won't roll back by itself"
            fi ;;
    esac
fi
# Carried into the new record when this deploy doesn't pass.
CARRY_GOOD=; CARRY_GOOD_PREV=
[ "$GOOD_KNOWN" != 1 ] || { CARRY_GOOD=$ROLLBACK; CARRY_GOOD_PREV=$PREV_OF_ROLLBACK; }
# Fifth review F1: kept fingerprints never pruned (prune_data_before).
FP_PROTECT="$RUNNING $ROLLBACK $CARRY_GOOD"
say "commit $SHA (tree $TREE); now running $RUNNING$([ "$ROLLBACK" = "$RUNNING" ] || echo "; a rollback goes to $ROLLBACK")"

if [ "$ENV_NAME" = prod ]; then
    if [ "$FAST_LANE_SET" = 1 ]; then
        warn "FAST LANE: no tree check against staging. Reason (logged): $FAST_LANE"
    else
        [ -f "$STAGING_DIR/.deployed" ] || die "staging has no deploy record ($STAGING_DIR/.deployed): stage the commit first, or --fast-lane \"<why>\""
        staged_tree=$(record_value "$STAGING_DIR" tree)
        staged_commit=$(record_value "$STAGING_DIR" commit)
        staged_smoke=$(record_value "$STAGING_DIR" smoke)
        [ "$staged_tree" = "$TREE" ] ||
            die "tree check: $SHA's files are not what staging tested (staging runs $staged_commit). Bring the branch up to date with master, restage, rerun the smoke checks -- or --fast-lane \"<why>\"."
        [ "$staged_smoke" = pass ] ||
            die "tree check: staging ran these files but its smoke checks say '${staged_smoke:-nothing}' (bash infra/deploy.sh --env staging --smoke-only)"
        say "tree check: the same files as staging's $staged_commit (smoke pass)"
    fi
fi

# S-M7: both stacks write the shared AI folder. A release from before the
# non-root switch (no app/ops/storage_owner.py) writes its files there for
# root only (0600), which a stack running as the carlink user can't read: it
# then stops counting with the other one. Staging (where AI may wait) never
# does that to production -- nor may its rehearsal's rollback (review M2);
# production's own rollback may do it to staging, whose AI calls are then
# refused (production's own are not affected): a warning, never a block.
guard_pre_switch "$SHA" "${SHA:0:12}"
if [ "$CHECKS_DATA" = 1 ] && [ "$AUTO_ROLLBACK" = 1 ] && [ "$ROLLBACK" != "$SHA" ]; then
    guard_pre_switch "$ROLLBACK" "the release a failed smoke would roll back to, ${ROLLBACK:0:12},"
fi

# Third review P1, fourth review R2: a release other than the running one
# (production, or a staging rehearsal). The data now are compared with just
# before the start of the release coming in, when it ran here before, else
# of the running release (.data-before-<first 12>.json, kept at every start,
# the last 3): what changed since must be known to the release coming in
# (data_known_check) -- a release from before it, or a revert of it,
# doesn't; one that carries the same steps does, merged, squashed or
# cherry-picked. Not known -> REFUSED (old code on new data can corrupt
# it), unless --data-changed-ok (the runbook's 1b "go back": the restore of
# the pre-deploy copy follows). Fourth review R3: going back (a release
# that doesn't contain the running one), or away from a release that
# didn't pass its smoke (a one-time step may still be running), its api and
# bot are stopped right before the checkout and the data checked again
# (BACK_STOP, in the deploy below).
BACK_KEPT=
BACK_STOP=0
BACK_VERDICT=
BACK_WHY=
DATA_BACK_NOTE=
BACK_FROM=
if [ "$CHECKS_DATA" = 1 ] && [ "$SHA" != "$RUNNING" ] && valid_commit "$RUNNING"; then
    # The release coming in's own when it ran here before (all that changed
    # since it last ran: a rollback two releases back too); else the
    # running release's.
    BACK_FROM=$SHA
    kept="$DIR/.data-before-${SHA:0:12}.json"
    if [ ! -s "$kept" ]; then
        BACK_FROM=$RUNNING
        kept="$DIR/.data-before-${RUNNING:0:12}.json"
    fi
    if [ -s "$kept" ]; then
        BACK_KEPT=$kept
    else
        warn "the data from before ${RUNNING:0:12} started aren't kept ($kept), so what changed can't be compared. If it ran a one-time data step, see the runbook (1b) first."
    fi
    data_fingerprint "$FP_DIR/now.json"
    data_known_check "$FP_DIR/now.json" || die "$BACK_WHY"
    # Fifth review L6: the stop before the checkout whether or not a
    # fingerprint is kept.
    running_smoke=$(record_value "$DIR" smoke)
    if ! git -C "$DIR" merge-base --is-ancestor "$RUNNING" "$SHA" 2>/dev/null ||
        { [ "$running_smoke" != pass ] && [ "$running_smoke" != logs ]; }; then
        BACK_STOP=1
    fi
fi

# The rendered config of the CURRENT checkout's compose files with this
# .env and a clean environment, before anything changes (the release's own
# files are checked again after the checkout). Skipped when the checkout is
# older than these files (the first deploy of this tooling).
current_ok=1
for f in "${FILES[@]}"; do
    [ "$f" = -f ] || [ -f "$DIR/$f" ] || current_ok=0
done
if [ "$current_ok" = 1 ]; then
    render_check || die "the rendered config (this checkout's compose files, $ENV_FILE) isn't $ENV_NAME's (above): nothing changed"
    say "rendered config ok (this checkout's files, $ENV_FILE, a clean environment)"
else
    say "this checkout lacks some of the compose files: the rendered config is checked after the checkout"
fi

if [ "$DRY_RUN" = 1 ]; then
    say "dry run: every check passed; nothing changed. A real run would now:"
    if [ "$ENV_NAME" = prod ]; then
        if [ "$NO_BACKUP" = 1 ]; then say "  - skip the backup (--no-backup)"; else say "  - sudo bash infra/backup.sh --kind predeploy (this checkout's, else the release's), and check its record is new"; fi
    fi
    say "  - in a copy of $SHA (the checkout untouched): check the rendered config; its kept images,"
    say "    else build them; then git -C $DIR checkout --detach $SHA (a failed check or build changes nothing)"
    say "  - when its api and bot run as carlink (CARLINK_RUN_AS in $ENV_FILE; now: $(env_value "$ENV_FILE" CARLINK_RUN_AS | grep . || echo root)):"
    say "    python -m app.ops.storage_owner as root in a one-off api container (owners only), before the up and after it"
    say "  - docker compose -p $PROJECT ${FILES[*]} up -d; nginx -t; restart ${NAME}_nginx"
    say "  - smoke checks on 127.0.0.1:$PORT and a second look after ${SMOKE_RECHECK}s, then $DIR/.deployed and $DEPLOY_LOG"
    if [ "$ENV_NAME" = prod ] && [ "$AUTO_ROLLBACK" = 1 ]; then
        say "  - if the smoke fails (not log lines alone) and the data wasn't changed: back to $ROLLBACK at once"
        say "    (its kept images), smoke again; if the data was changed: stop, exit 5, a person decides"
    fi
    exit 0
fi

# ------------------------------------------------------------------ backup (production only)
BACKUP_NOTE=none
# A backup.sh that keeps its pools where an older one can't prune them
# (review H1: local/v2/).
v2_backup() { [ -f "$1" ] && grep -q '^BACKUP_LAYOUT=v2' "$1"; }
if [ "$ENV_NAME" = prod ]; then
    if [ "$NO_BACKUP" = 1 ]; then
        warn "--no-backup: DEPLOYING PRODUCTION WITHOUT A BACKUP. If this goes wrong, the database cannot be put back."
        BACKUP_NOTE=skipped
    else
        # backup.sh decides (exit 0 = a checked local copy, and the upload
        # when a bucket is set); then its record must be the one it just
        # wrote (review L8: read from the volume, not through carlink_api,
        # which may be down) and the copy there. Which backup.sh: the one
        # beside this deploy.sh (today's tooling, the same review) when it
        # has the v2 pools; else the checkout's (already running here); if
        # that fails, the release's own (it doesn't depend on where it
        # sits). --kind predeploy keeps these copies in their own pool (an
        # older backup.sh ignores it, and can't see the pools).
        backup_dir=$(mktemp -d)
        TMP_DIRS+=("$backup_dir")
        backup_ok=0
        started_s=$(date -u +%s)
        if [ "$SCRIPT_DIR/backup.sh" != "$DIR/infra/backup.sh" ] && v2_backup "$SCRIPT_DIR/backup.sh"; then
            say "backing up first (the backup.sh beside this deploy.sh; local copy at least)"
            sudo bash "$SCRIPT_DIR/backup.sh" --kind predeploy && backup_ok=1
        fi
        if [ "$backup_ok" = 0 ]; then
            say "backing up first (this checkout's backup.sh; local copy at least)"
            started_s=$(date -u +%s)
            if [ -f "$DIR/infra/backup.sh" ] && sudo bash "$DIR/infra/backup.sh" --kind predeploy; then
                backup_ok=1
            elif git -C "$DIR" show "$SHA:infra/backup.sh" >"$backup_dir/backup.sh" 2>/dev/null; then
                warn "this checkout's backup.sh failed or is missing: trying the release's (backup.sh of $SHA)"
                started_s=$(date -u +%s)
                sudo bash "$backup_dir/backup.sh" --kind predeploy && backup_ok=1
            fi
        fi
        rm -rf "$backup_dir"
        [ "$backup_ok" = 1 ] ||
            die "backup failed -- not deploying. Fix it (Settings > Company shows the last backup), or --no-backup"
        vol_dir=$(docker volume inspect infra_bot_data --format '{{.Mountpoint}}' 2>/dev/null || true)
        record=
        # Third review P7: the pre-deploy copy's own record when this
        # backup.sh writes one (.last_backup may name a nightly copy made at
        # the same time); else .last_backup (an older backup.sh).
        if [ -n "$vol_dir" ]; then
            record=$(sudo cat "$vol_dir/.last_predeploy" 2>/dev/null || true)
            at=$(printf '%s' "$record" | sed -n 's/.*"at": *"\([^"]*\)".*/\1/p')
            at_s=$(date -u -d "$at" +%s 2>/dev/null || echo 0)
            if [ -z "$at" ] || [ "$at_s" -lt $((started_s - 1)) ]; then
                record=$(sudo cat "$vol_dir/.last_backup" 2>/dev/null || true)
            fi
        fi
        at=$(printf '%s' "$record" | sed -n 's/.*"at": *"\([^"]*\)".*/\1/p')
        local_path=$(printf '%s' "$record" | sed -n 's/.*"local_path": *"\([^"]*\)".*/\1/p')
        [ -n "$at" ] || die "backup.sh exited 0 but its .last_backup record can't be read from infra_bot_data: not deploying"
        at_s=$(date -u -d "$at" +%s 2>/dev/null || echo 0)
        [ "$at_s" -ge $((started_s - 1)) ] || die "the backup record ($at) is older than this backup run: backup.sh didn't write a new copy. Not deploying"
        { [ -n "$local_path" ] && sudo test -s "$local_path"; } || die "the backup's local copy (${local_path:-none}) isn't there: not deploying"
        BACKUP_NOTE="$at $local_path"
        say "backup made: $at"
    fi
fi

# The nightly cron line runs $OPS_LIB/backup.sh (README "Nightly cron
# line"): the running release's, installed here after each production
# deploy, so a rollback of production's checkout never brings an older
# backup.sh to the nightly copy (review H1). Only a v2 one: an older
# release leaves the installed copy as it is.
install_backup_script() {
    [ "$ENV_NAME" = prod ] || return 0
    if ! v2_backup "$DIR/infra/backup.sh"; then
        say "this release's backup.sh is older (no v2 pools): $OPS_LIB/backup.sh left as it is"
        return 0
    fi
    if sudo install -D -m 755 "$DIR/infra/backup.sh" "$OPS_LIB/backup.sh"; then
        say "the nightly cron line's backup.sh: $OPS_LIB/backup.sh (this release's)"
    else
        warn "couldn't install $OPS_LIB/backup.sh (the nightly copy keeps the one installed before)"
    fi
}

# ------------------------------------------------------------------ release images (A4)
# Each built image is tagged with its commit (docker-compose.prod.yml:
# image: <CARLINK_NAME>-<service>:${CARLINK_RELEASE}), and the images of the
# stack's last $KEEP_IMAGES deploys are kept, so going back to one of them
# starts its images again: no build, no download, the same packages.

# The release-tagged images the compose files in $DIR name (none for a
# commit from before the tags).
release_images() {
    { dc config --images 2>/dev/null || true; } | tr -d '\r' | grep -E ":${RELEASE_TAG}\$" | sort -u || true
}

# 0 when every image of this release is still here.
images_kept() {
    local imgs img
    mapfile -t imgs < <(release_images)
    [ "${#imgs[@]}" -gt 0 ] || return 1
    for img in "${imgs[@]}"; do
        docker image inspect "$img" >/dev/null 2>&1 || return 1
    done
}

# Whether the compose files in $DIR tag their images per release.
compose_tagged() { grep -q 'CARLINK_RELEASE' "$DIR/infra/docker-compose.prod.yml" 2>/dev/null; }

# The services of the compose files in $DIR that are built here.
built_services() {
    { dc config --services 2>/dev/null || true; } | tr -d '\r' | grep -xE 'api|telegram-bot|dashboard|parts-worker' || true
}

# A commit from before the tags (its compose names the images
# <project>-<service>, :latest): 0 when its images are kept under
# <name>-<service>:<its 12> (adopted when it ran, below). $1 = the 12.
untagged_kept() {
    local svcs svc
    mapfile -t svcs < <(built_services)
    [ "${#svcs[@]}" -gt 0 ] || return 1
    for svc in "${svcs[@]}"; do
        docker image inspect "${NAME}-$svc:$1" >/dev/null 2>&1 || return 1
    done
}

# ... and puts them back under the names that compose starts.
untagged_retag() {
    local svcs svc
    mapfile -t svcs < <(built_services)
    for svc in "${svcs[@]}"; do
        docker tag "${NAME}-$svc:$1" "${PROJECT}-$svc:latest" || return 1
    done
}

# The image ids the stack's containers run: "api=<12> dashboard=<12> ...".
image_ids() {
    local svc id out=
    for svc in api dashboard nginx telegram_bot parts_worker; do
        id=$(docker inspect -f '{{.Image}}' "${NAME}_$svc" 2>/dev/null || true)
        id=${id#sha256:}
        [ -z "$id" ] || out+="$svc=${id:0:12} "
    done
    printf '%s' "${out% }"
}

# Review M2: before anything changes, the images the stack's containers run
# now are kept under the running release's tag (<name>-<service>:<12>),
# whatever compose named them -- so the first rollback after the tags came
# in (to a release that had none) starts them again instead of rebuilding.
# Only when .deployed says which release runs.
adopt_running_images() {
    local svc cname id tag n=0
    if [ "$RUNNING_KNOWN" != 1 ]; then
        say "the running release isn't recorded as started: its images are not kept under its tag"
        return 0
    fi
    for svc in api telegram-bot dashboard parts-worker; do
        cname="${NAME}_${svc//-/_}"
        id=$(docker inspect -f '{{.Image}}' "$cname" 2>/dev/null || true)
        [ -n "$id" ] || continue
        tag="${NAME}-$svc:${RUNNING:0:12}"
        docker image inspect "$tag" >/dev/null 2>&1 && continue
        if docker tag "$id" "$tag"; then n=$((n + 1)); else warn "couldn't tag $cname's image as $tag"; fi
    done
    [ "$n" = 0 ] || say "the running release's images kept as ${NAME}-<service>:${RUNNING:0:12} ($n), for a rollback without a build"
}

# Readies the images of commit $1 WITHOUT touching the checkout or the
# running containers (review M2, and the old "live code changes during the
# build"): a copy of the commit (git archive, with this stack's infra/.env)
# has its rendered config checked, then its kept images are used, or put
# back under the names its older compose wants, or it is built there. Sets
# BUILD (reused | retagged | built) or PREP_ERROR (render | copy | build).
prepare_release() {
    local sha=$1 tmp rc=0
    PREP_ERROR=
    tmp=$(mktemp -d) || { PREP_ERROR=copy; return 1; }
    TMP_DIRS+=("$tmp")
    if ! git -C "$DIR" archive "$sha" | tar -x -C "$tmp"; then
        rm -rf "$tmp"
        PREP_ERROR=copy
        return 1
    fi
    if [ -f "$ENV_FILE" ]; then
        cp "$ENV_FILE" "$tmp/infra/.env" && chmod 600 "$tmp/infra/.env"
    fi
    (
        DIR=$tmp
        compose_files
        RELEASE_TAG=${sha:0:12}
        render_check || exit 3
        if [ "$REBUILD" = 0 ] && images_kept; then exit 10; fi
        if [ "$REBUILD" = 0 ] && ! compose_tagged && untagged_kept "$RELEASE_TAG"; then
            untagged_retag "$RELEASE_TAG" || exit 4
            exit 11
        fi
        say "building ($PROJECT, release $RELEASE_TAG, from a copy of the commit: the checkout is untouched)"
        dc build || exit 4
        exit 0
    ) || rc=$?
    rm -rf "$tmp"
    case "$rc" in
        0) BUILD=built ;;
        10) BUILD=reused; say "the images of ${sha:0:12} are kept from an earlier deploy: starting them, no build (--rebuild to build)" ;;
        11) BUILD=retagged; say "the images ${sha:0:12} ran with are kept: put back under its compose's names, no build" ;;
        3) PREP_ERROR=render; return 1 ;;
        *) PREP_ERROR=build; return 1 ;;
    esac
}

# Keeps the release tags of the running commit, the previous one, and the
# stack's last deploys in the deploy log, up to $KEEP_IMAGES; removes this
# stack's other 12-character release tags. Nothing else is touched: other
# stacks' images, other tags, images a container uses (docker refuses).
keep_release_images() {
    local keep=() c k tag repo svc found removed=0 logged=
    [ ! -f "$DEPLOY_LOG" ] || logged=$(grep -E " env=$ENV_NAME commit=[0-9a-f]{40} " "$DEPLOY_LOG" |
        sed -E 's/.* commit=([0-9a-f]{12}).*/\1/' | tac || true)
    for c in "${SHA:0:12}" "${ROLLBACK:0:12}" "${RUNNING:0:12}" $logged; do
        [ "${#keep[@]}" -lt "$KEEP_IMAGES" ] || break
        found=0
        for k in "${keep[@]}"; do [ "$k" != "$c" ] || found=1; done
        [ "$found" = 1 ] || keep+=("$c")
    done
    for svc in api telegram-bot dashboard parts-worker; do
        repo="${NAME}-$svc"
        while read -r tag; do
            [[ "$tag" =~ ^[0-9a-f]{12}$ ]] || continue
            found=0
            for k in "${keep[@]}"; do [ "$k" != "$tag" ] || found=1; done
            [ "$found" = 0 ] || continue
            if docker image rm "$repo:$tag" >/dev/null 2>&1; then
                removed=$((removed + 1))
            else
                warn "couldn't remove the old image $repo:$tag (in use?): left"
            fi
        done < <(docker image ls --format '{{.Tag}}' "$repo" 2>/dev/null | tr -d '\r' || true)
    done
    say "release images kept: ${keep[*]} (the last $KEEP_IMAGES of $ENV_NAME); $removed older tag(s) removed"
}

# QA-G11-9: this VM's Docker is shared with Solv and Xero, so nothing is
# pruned host-wide (an `image prune` takes every app's untagged images). A
# compose label can't tell Carlink's apart for sure (compose before v2.17
# and its classic builder put none on what they build; "infra" is a common
# project name), so: the ids of the images under this stack's own names,
# taken before this run tags or builds anything ...
#   - <name>-<service> (carlink-*, carlink_staging-*: the release tags);
#   - <project>-<service> (what a commit from before the release tags
#     built) only where the project is a Carlink name (staging's
#     carlink-staging). Production's is "infra", which any app on this VM
#     may have (review L1): an infra-* image counts only when a carlink-*
#     name has it too (then it is listed under that one); one with only
#     infra-* names is left -- a leak is fine, another app's image gone is
#     not.
stack_image_ids() {
    local svc repo repos=$NAME
    [[ "$PROJECT" != *carlink* ]] || repos="$repos $PROJECT"
    for svc in api telegram-bot dashboard parts-worker; do
        for repo in $repos; do
            docker image ls -q --no-trunc "$repo-$svc" 2>/dev/null || true
        done
    done | tr -d '\r' | sort -u
}

# ... and after the deploy, those of them left with no tag at all (a
# --rebuild, a :latest a retag moved) are removed by id. Never a tagged
# image, never one a container uses (docker refuses), never another app's.
remove_untagged_stack_images() {
    local id tags n=0
    for id in $STACK_IMAGE_IDS; do
        tags=$(docker image inspect -f '{{len .RepoTags}}' "$id" 2>/dev/null || true)
        [ "$tags" = 0 ] || continue
        if docker image rm "$id" >/dev/null 2>&1; then
            n=$((n + 1))
        else
            warn "couldn't remove $id (an untagged image of $PROJECT; in use?): left"
        fi
    done
    say "untagged images of $PROJECT removed: $n (only images that had its own names; nothing else on this VM)"
}

# Staging's bot switched off (its token emptied) after an earlier deploy ran
# it: compose leaves a service whose profile is off alone, so its container
# would keep polling. It is removed by its exact name; nothing else.
retire_staging_bot() {
    local bot="${NAME}_telegram_bot" found
    [ "$ENV_NAME" = staging ] || return 0
    [[ ",$(stack_profiles)," != *",telegram,"* ]] || return 0
    found=$({ docker ps -a --filter "name=^/${bot}\$" --format '{{.Names}}' 2>/dev/null || true; } | tr -d '\r' | grep -xF -- "$bot" || true)
    [ -n "$found" ] || return 0
    if docker rm -f "$bot" >/dev/null; then
        say "staging's Telegram bot is off (no TELEGRAM_BOT_TOKEN): its container from an earlier deploy removed ($bot)"
    else
        warn "couldn't remove $bot (staging's Telegram bot, now off): docker rm -f $bot"
    fi
}

# Starts the checked-out release: up, then nginx -- restarted even after a
# failed up (review L1: what was recreated has a new address). Sets UP_STATE,
# NGINX_STATE, UP_AT, RESTARTS, IMAGES.
start_release() {
    UP_STATE=ok
    NGINX_STATE=ok
    RUN_AS_FALLBACK=
    # S-M7: the api and bot to run as carlink: their data made theirs first.
    # If that fails, they start as root, as before (nothing is lost; the
    # smoke says so loudly) rather than as a user that can't write its data.
    if ! own_storage before; then
        RUN_AS_FALLBACK=root
        warn "STARTING THE API AND BOT AS ROOT (as before), not as carlink: the ownership step failed (above)"
    fi
    say "starting ($PROJECT, release $RELEASE_TAG)"
    if ! dc up -d --no-build; then
        UP_STATE=failed
        warn "docker compose up failed (above): the stack may be half-updated"
    fi
    # What a root api or bot wrote while the up replaced it.
    if [ -z "$RUN_AS_FALLBACK" ] && [ "$UP_STATE" = ok ]; then
        own_storage after || warn "the second ownership pass failed (above); the smoke checks the data"
    fi
    retire_staging_bot
    restart_nginx || NGINX_STATE=failed
    UP_AT=$(now_utc)
    RESTARTS=$(restart_counts)
    IMAGES=$(image_ids)
}

# Smoke after a start; SMOKE=pass | logs (production: soft warnings only)
# | fail. Not run when up or nginx failed.
smoke_release() {
    local with_second_look=$1 rc=0 rc2=0
    if [ "$UP_STATE" != ok ] || [ "$NGINX_STATE" != ok ]; then
        SMOKE=fail
        say "smoke: FAIL (not run: up=$UP_STATE, nginx=$NGINX_STATE)"
        return 0
    fi
    smoke "$UP_AT" "$RESTARTS" || rc=$?
    if [ "$rc" != 1 ] && [ "$with_second_look" = 1 ]; then
        late_check "$UP_AT" "$RESTARTS" || rc2=$?
    fi
    if [ "$rc" = 1 ] || [ "$rc2" = 1 ]; then
        SMOKE=fail
    elif [ "$rc" = 2 ] || [ "$rc2" = 2 ]; then
        SMOKE=logs
    else
        SMOKE=pass
    fi
}

# .deployed and a line in the deploy log, whatever happened (review L1).
# Its failure (a full disk) is reported, never stops what comes after
# (review M4: the decision is taken first).
record_deploy() {
    # C1: the detection profile, read here in the running api (stack_profile)
    # each time a record is written -- only when the up went through and
    # this run hasn't stopped the api (RB_PENDING: decide_rollback stopped
    # the failed release's api and bot). So an automatic rollback's record
    # names the release running again (auto_rollback calls this after its
    # start), never the one that failed; a failed start, or a stopped api:
    # unknown.
    if [ "${UP_STATE:-}" = ok ] && [ "$RB_PENDING" = 0 ]; then
        PROFILE=$(stack_profile)
    else
        PROFILE=unknown
    fi
    write_record || return 1
    printf '%s env=%s commit=%s tree=%s ref=%s by=%s previous=%s smoke=%s backup=%s release=%s build=%s up=%s nginx=%s images="%s" profile=%s%s%s%s\n' \
        "$DEPLOYED_AT" "$ENV_NAME" "$SHA" "$TREE" "$REF" "${USER:-$(id -un)}" "$ROLLBACK" "$SMOKE" \
        "${BACKUP_NOTE%% *}" "$RELEASE_TAG" "$BUILD" "$UP_STATE" "$NGINX_STATE" "$IMAGES" "$PROFILE" \
        "${FAST_LANE:+ fast_lane=\"$FAST_LANE\"}" "${ROLLED_BACK_FROM:+ rolled_back_from=$ROLLED_BACK_FROM}" \
        "${DATA_NOTE:+ data=\"$DATA_NOTE\"}" >>"$DEPLOY_LOG"
}

# Third review P1: what a person who may go back by hand is told, one line
# each. $1: the release to go back to; $2: the data verdict. The same, or
# only additions: the rollback command (it checks the data again itself).
# Anything else (changed, or not known): the runbook's 1b -- fix forward,
# or go back AND restore -- never a bare rollback command.
go_back_advice() {
    local target=$1 verdict=$2
    case "$verdict" in
        same | additive*)
            printf '%s\n' "roll back the code: $(deploy_cmd "$target")" ;;
        *)
            printf '%s\n' \
                "THE DATA CHANGED, or can't be compared: do NOT just roll the code back (old code on new data can corrupt it)." \
                "Decide (infra/RUNBOOK-rollback-restore.md, 1b 'When the release changed the data'):" \
                "  - fix forward: a fixed release that keeps the changes, through staging as always (a revert is going back); or" \
                "  - go back (the owner's call; everything since the pre-deploy copy is lost), these two, in this order:" \
                "      $(deploy_cmd "$target" --no-auto-rollback --data-changed-ok)" \
                "      $(restore_cmd)" ;;
    esac
}

# A container's State.Running: true, false, none (no such container) or
# unknown (Docker didn't say).
run_state() {
    local out
    if out=$(docker inspect -f '{{.State.Running}}' "$1" 2>&1); then
        out=${out%%$'\n'*}
        case "${out%% *}" in
            true | false) printf '%s\n' "${out%% *}" ;;
            *) printf 'unknown\n' ;;
        esac
    else
        case "$out" in
            *[Nn]o\ such*) printf 'none\n' ;;
            *) printf 'unknown\n' ;;
        esac
    fi
}

# Third review P1: the data verdict where nothing is stopped (no rollback
# by itself, or it can't be readied). Not final -- the release still runs
# -- but a one-time step already seen is for good. Sets VERDICT and
# DATA_NOTE (the record's data=).
verdict_now() {
    data_fingerprint "$FP_DIR/now.json"
    VERDICT=$(compare_data "$FP_DIR/before.json" "$FP_DIR/now.json")
    DATA_NOTE="$(data_note "$VERDICT") (seen while ${SHA:0:12} ran)"
    say "data: $VERDICT -- compared with just before the start, while ${SHA:0:12} still runs (it may still change; a one-time step seen is for good)"
}

# Third review P2, P5: stops the api and bot (RB_STOPPED) by name whatever
# their state -- one between a crash and its restart too: a stopped
# container stays stopped, its restart policy no longer applies -- and
# checks they are stopped (STILL_RUNNING: not). WAS_RUNNING: what ran. From
# here until the next start, a hang-up, a Ctrl-C or a closed output (HUP,
# INT, PIPE: fourth review R5) doesn't end the run, and any other exit
# starts again what ran (on_exit) or says how.
stop_api_bot() {
    local c st
    RB_STOPPED=()
    WAS_RUNNING=()
    STILL_RUNNING=()
    START_FAILED=()
    LEFT_STOPPED=()
    trap '' HUP INT PIPE
    for c in "${NAME}_api" "${NAME}_telegram_bot"; do
        st=$(run_state "$c")
        [ "$st" != none ] || continue
        RB_STOPPED+=("$c")
        [ "$st" != true ] || WAS_RUNNING+=("$c")
    done
    [ "${#RB_STOPPED[@]}" -gt 0 ] || return 0
    RB_PENDING=1
    RB_DID_STOP=1
    say "stopping ${RB_STOPPED[*]} (a data step still running is cut off before the check)"
    docker stop "${RB_STOPPED[@]}" >/dev/null || warn "docker stop ${RB_STOPPED[*]} failed"
    for c in "${RB_STOPPED[@]}"; do
        [ "$(run_state "$c")" = false ] || STILL_RUNNING+=("$c")
    done
    return 0
}

# Fourth review R7: the checkout is exactly $RB_FROM (a checkout that died
# half-way can leave HEAD as it was and the files mixed).
on_rb_from() {
    [ "$(git -C "$DIR" rev-parse HEAD 2>/dev/null || true)" = "$RB_FROM" ] &&
        [ -z "$(git -C "$DIR" status --porcelain --untracked-files=no 2>/dev/null || echo unknown)" ]
}

# Third review P5: the api / bot this run stopped that aren't running now,
# and how to bring them back; nothing when they run.
down_advice() {
    local c down=()
    [ "$RB_DID_STOP" = 1 ] || return 0
    for c in "${RB_STOPPED[@]}"; do
        [ "$(run_state "$c")" = true ] || down+=("$c")
    done
    [ "${#down[@]}" -gt 0 ] || return 0
    printf '%s\n' "STOPPED NOW: ${down[*]} (the stack answers 502 without its api)."
    if on_rb_from; then
        printf '%s\n' "  start them again (${RB_FROM:0:12}, as it was): docker start ${down[*]}; docker restart ${NAME}_nginx"
    elif [ "$(git -C "$DIR" rev-parse HEAD 2>/dev/null || true)" = "$RB_FROM" ]; then
        printf '%s\n' "  the checkout in $DIR isn't clean (cut off half-way?): git -C $DIR checkout -f --detach $RB_FROM" \
            "  then: docker start ${down[*]}; docker restart ${NAME}_nginx"
    else
        printf '%s\n' "  the code of ${RB_FROM:0:12} isn't checked out any more: finish by hand: $(deploy_cmd "$RB_TO")"
    fi
}

# A by-hand deploy refused after its stop (fourth review R3): what ran runs
# again, and what didn't start, or was left stopped, is said with how
# (fifth review L5). Then REFUSED with $1.
back_refused() {
    start_stopped_again
    [ "${#START_FAILED[@]}" = 0 ] ||
        warn "STOPPED: ${START_FAILED[*]} didn't start again. Start them by hand: docker start ${START_FAILED[*]}; docker restart ${NAME}_nginx"
    [ "${#LEFT_STOPPED[@]}" = 0 ] ||
        warn "${LEFT_STOPPED[*]} wasn't running before the stop (a crash?): left stopped; docker start ${LEFT_STOPPED[*]} brings it back"
    die "$1"
}

# Third review P5: the run ends between the stop and the next start (a
# failed checkout, a kill): what ran is started again while exactly its
# code is still checked out (its containers bind-mount it; fourth review
# R7). down_advice then says what is still down.
recover_stopped() {
    RB_PENDING=0
    [ "${#WAS_RUNNING[@]}" -gt 0 ] || return 0
    if ! on_rb_from; then
        [ "$(git -C "$DIR" rev-parse HEAD 2>/dev/null || true)" != "$RB_FROM" ] ||
            warn "the checkout in $DIR isn't clean (cut off half-way?): ${WAS_RUNNING[*]} NOT started again on mixed code"
        return 0
    fi
    warn "the run ends before the next start: starting ${WAS_RUNNING[*]} again (${RB_FROM:0:12}, as it was)"
    docker start "${WAS_RUNNING[@]}" >/dev/null 2>&1 || warn "docker start ${WAS_RUNNING[*]} failed"
    restart_nginx >/dev/null 2>&1 || warn "nginx wasn't restarted: docker restart ${NAME}_nginx"
    return 0
}

# The data path (third review P2, P6), and a refused rollback by hand: what
# ran before the stop runs again (START_FAILED: what didn't); what wasn't
# running then (between a crash and its restart) is left stopped
# (LEFT_STOPPED); a container that couldn't be stopped still runs.
start_stopped_again() {
    local c again=()
    for c in "${RB_STOPPED[@]}"; do
        if [[ " ${STILL_RUNNING[*]} " == *" $c "* ]]; then
            continue
        elif [[ " ${WAS_RUNNING[*]} " == *" $c "* ]]; then
            again+=("$c")
        else
            LEFT_STOPPED+=("$c")
        fi
    done
    if [ "${#again[@]}" -gt 0 ]; then
        docker start "${again[@]}" >/dev/null || warn "docker start ${again[*]} failed"
        restart_nginx || warn "nginx wasn't restarted (above): docker restart ${NAME}_nginx"
        for c in "${again[@]}"; do
            [ "$(run_state "$c")" = true ] || START_FAILED+=("$c")
        done
    fi
    RB_PENDING=0
    trap 'exit 130' INT
    trap 'exit 129' HUP
    trap - PIPE
}

# The automatic rollback failed: as loud as it gets, a line in the log,
# exit 4. $1: the release it was going to, $2...: why. Third review: what
# this run stopped is started again first, or named with how (P5); the
# data verdict picks the advice (P1).
rollback_failed() {
    local target=$1 down=() adv=()
    shift
    [ "$RB_PENDING" = 0 ] || recover_stopped
    mapfile -t down < <(down_advice)
    mapfile -t adv < <(go_back_advice "$target" "${VERDICT:-unknown: not compared}")
    banner "AUTO-ROLLBACK FAILED: $*" "${down[@]}" "data: ${VERDICT:-not compared}" \
        "${WHO^^} MAY BE BROKEN. By hand:" "${adv[@]}" "(infra/RUNBOOK-rollback-restore.md)" >&2
    printf '%s env=%s auto-rollback=failed from=%s to=%s reason="%s"%s by=%s\n' "$(now_utc)" "$ENV_NAME" \
        "${ROLLED_BACK_FROM:-$SHA}" "$target" "$*" "${VERDICT:+ data=\"$VERDICT\"}" "${USER:-$(id -un)}" >>"$DEPLOY_LOG" || true
    exit 4
}

# Second review N2, third review P2: decides, after a failed smoke
# (production, or a staging rehearsal), whether the rollback may go ahead.
# 1. The previous good release's images are readied (kept, or built in a
# copy) while nothing else changes. 2. The new release's api and bot are
# STOPPED (stop_api_bot) and checked to be stopped: a one-time data step
# still running is cut off, and SQLite rolls its transaction back; nothing
# can commit after the check. 3. Only then the data are compared with
# before the start: the same or only additive (N1) -> ACTION=rollback (the
# new containers stay stopped until the rollback's up); anything else, or a
# container that is still running -> ACTION=data, and what was running is
# started again (it stays as it was).
decide_rollback() {
    local fwd_build=$BUILD
    RB_KIND=auto
    RB_FROM=$SHA
    RB_TO=$ROLLBACK
    say "readying the previous good release ${ROLLBACK:0:12} before anything stops"
    REBUILD=0
    if ! prepare_release "$ROLLBACK"; then
        ACTION=prepfail
        PREP_NOTE=$PREP_ERROR
        BUILD=$fwd_build
        verdict_now
        return 0
    fi
    RB_BUILD=$BUILD
    BUILD=$fwd_build
    stop_api_bot
    data_fingerprint "$FP_DIR/after.json"
    if [ "${#STILL_RUNNING[@]}" -gt 0 ]; then
        VERDICT="unknown: ${STILL_RUNNING[*]} couldn't be stopped (it may still write)"
    else
        VERDICT=$(compare_data "$FP_DIR/before.json" "$FP_DIR/after.json")
    fi
    say "data: $VERDICT -- compared with just before the start, the new api and bot stopped"
    # Fourth review R2, fifth review F1: going back past the release that
    # ran before this deploy (to the last good one, after a failed release
    # that stayed: exit 2 or 5), the data must be known to the last good one,
    # as for a deploy by hand: the names in the data the running release's
    # code names (names_unknown_to), and what changed since it last started
    # (its own kept fingerprint; not kept: unknown -- a person decides).
    local base missing=() v=
    case "$VERDICT" in same | additive*)
        if [ "$ROLLBACK" != "$RUNNING" ]; then
            base="$DIR/.data-before-${ROLLBACK:0:12}.json"
            mapfile -t missing < <(names_unknown_to "$ROLLBACK" "$FP_DIR/after.json")
            if [ ! -s "$base" ]; then
                v="unknown: going back to ${ROLLBACK:0:12} past ${RUNNING:0:12}, but the data from before ${ROLLBACK:0:12} last ran here aren't kept"
            else
                v=$(compare_data "$base" "$FP_DIR/after.json")
                case "$v" in
                    same | additive*) ;;
                    unknown*) v="unknown: going back to ${ROLLBACK:0:12} past ${RUNNING:0:12}: ${v#unknown: }" ;;
                    *) mapfile -t -O "${#missing[@]}" missing < <(not_known_by "$ROLLBACK" "$base" "$FP_DIR/after.json" "$RUNNING") ;;
                esac
            fi
            if [ "${#missing[@]}" -gt 0 ]; then
                VERDICT="past: going back to ${ROLLBACK:0:12} past ${RUNNING:0:12}, it doesn't know: $(printf '%s\n' "${missing[@]}" | awk '!seen[$0]++' | tr '\n' ' ')"
            elif [[ "$v" == unknown* ]]; then
                VERDICT=$v
            fi
            case "$VERDICT" in same | additive*) ;; *) say "data: $VERDICT" ;; esac
        fi ;;
    esac
    case "$VERDICT" in
        same)
            ACTION=rollback ;;
        additive*)
            ACTION=rollback
            DATA_NOTE="additive (rolled back anyway: older code ignores these): ${VERDICT#additive }"
            banner "THE FAILED RELEASE ADDED TO THE SCHEMA: ${VERDICT#additive }" \
                "Only additions (nothing dropped or changed, no one-time step): the old release ignores them, so it rolls back." \
                "They stay in the database: the next release of the fix may rely on them." >&2 ;;
        *)
            ACTION=data
            DATA_NOTE=$(data_note "$VERDICT")
            start_stopped_again ;;
    esac
}

# The owner's rule (gate 7): a stack that fails its smoke goes back to the
# last good release at once (production; staging only when rehearsing it)
# -- when decide_rollback allowed it. Its images are ready; its code is
# checked out and its containers started straight after, so code and
# images never disagree for long (M2). The database is NOT restored.
auto_rollback() {
    local code=3 tail=()
    ROLLED_BACK_FROM=$SHA
    banner "${WHO^^} FAILED ITS SMOKE ON ${SHA:0:12}: ROLLING BACK TO ${ROLLBACK:0:12} NOW" >&2
    SHA=$ROLLBACK
    # Review M5: the record's previous= is the release before the one that
    # runs again, never the one that failed (that is rolled_back_from=).
    ROLLBACK=$PREV_OF_ROLLBACK
    REF=auto-rollback
    FAST_LANE="automatic rollback: the smoke of ${ROLLED_BACK_FROM:0:12} failed"
    DEPLOYED_AT=$(now_utc)
    BUILD=$RB_BUILD
    [ "$BUILD" != built ] || warn "no kept images for ${SHA:0:12}: it was built"
    TREE=$(git -C "$DIR" rev-parse "$SHA^{tree}") || rollback_failed "$SHA" "no tree for $SHA"
    git -C "$DIR" checkout --quiet --detach "$SHA" || rollback_failed "$SHA" "git checkout of $SHA failed"
    compose_files
    RELEASE_TAG=${SHA:0:12}
    # Third review P1: the data this release starts on (the failed one's),
    # for a later deploy of another release to compare with.
    keep_data_before "$SHA" "$FP_DIR/after.json"
    start_release
    # Third review P5: the up has run (what it recreated is this release's):
    # nothing to start again on exit, and Ctrl-C works again. A hang-up or a
    # closed output stays ignored to the end, so a dropped session can't cut
    # the smoke and the record short.
    RB_PENDING=0
    trap 'exit 130' INT
    prune_data_before "$SHA"
    smoke_release 0
    [ "$SMOKE" != fail ] || code=4
    record_deploy || warn "couldn't write the deploy record (disk full?)"
    [ "$code" != 3 ] || install_backup_script
    if [ "$code" = 3 ]; then
        banner "ROLLED BACK: $WHO runs $SHA again, smoke ${SMOKE^^}." \
            "${ROLLED_BACK_FROM} failed its smoke (above): fix it and test again from the start." \
            "The database was NOT restored (${DATA_NOTE:-no one-time data step or schema change was seen})." \
            "Check again in 5 minutes: bash infra/deploy.sh --env $ENV_NAME --smoke-only" >&2
        exit 3
    fi
    [ "$UP_STATE" = ok ] || tail+=("Its docker compose up failed (above): docker ps -a shows what runs now.")
    banner "ROLLED BACK TO $SHA, BUT ITS SMOKE FAILED TOO -- ${WHO^^} NEEDS SOMEONE NOW" \
        "${tail[@]}" "(infra/RUNBOOK-rollback-restore.md)" >&2
    exit 4
}

# ------------------------------------------------------------------ deploy
DEPLOYED_AT=$(now_utc)
ROLLED_BACK_FROM=
DATA_NOTE=$DATA_BACK_NOTE
BUILD=
RB_BUILD=
PREP_NOTE=
# QA-G11-9: before any tag changes (remove_untagged_stack_images).
STACK_IMAGE_IDS=$(stack_image_ids)
adopt_running_images
# Review L9: a build needs room (warn only: the build itself fails loudly).
free_kb=$(df -Pk / 2>/dev/null | awk 'NR == 2 { print $4 }' || true)
if [[ "$free_kb" =~ ^[0-9]+$ ]] && [ "$free_kb" -lt 10485760 ]; then
    warn "only $((free_kb / 1048576)) GB free on /: a build may fail"
fi
# The original audit's M1: the images are readied in a copy of the
# commit; the checkout -- what the running containers have bind-mounted --
# changes only right before up.
if ! prepare_release "$SHA"; then
    case "$PREP_ERROR" in
        render) die "the rendered config of $SHA isn't $ENV_NAME's (above): nothing was started" ;;
        copy) die "couldn't copy $SHA out of $DIR's git: nothing was started" ;;
        *) die "docker compose build failed on $SHA (see above); nothing was started" ;;
    esac
fi
if [ "$BACK_STOP" = 1 ]; then
    # Fourth review R3: going back (or away from a release that didn't pass):
    # its api and bot stop right before the checkout, so a one-time step
    # still running can't commit after the check; the data are checked
    # again. Not known to this release -> they start again, REFUSED.
    RB_KIND=byhand
    RB_FROM=$ORIG_HEAD
    RB_TO=$SHA
    say "the api and bot of ${RUNNING:0:12} stop before the checkout; then the data are checked again"
    stop_api_bot
    data_fingerprint "$FP_DIR/before.json"
    if [ "${#STILL_RUNNING[@]}" -gt 0 ] && [ "$DATA_CHANGED_OK" = 0 ]; then
        back_refused "${STILL_RUNNING[*]} couldn't be stopped (it may still write), so the data can't be checked for sure: nothing deployed (runbook 1b; --data-changed-ok goes on anyway)"
    fi
    data_known_check "$FP_DIR/before.json" "the api and bot stopped" || back_refused "$BACK_WHY"
else
    data_fingerprint "$FP_DIR/before.json"
fi
# Fifth review L6: a --data-changed-ok the second check needed is in the record.
DATA_NOTE=$DATA_BACK_NOTE
if [ "$CHECKS_DATA" = 1 ] && ! grep -q '"marks"' "$FP_DIR/before.json"; then
    banner "WARNING: ${WHO}'s data marks can't be read before the start (sudo / python3 on the volume)." \
        "If this deploy's smoke fails, it will NOT roll back by itself (exit 5): a person decides." >&2
fi
# Third review P1: the data just before this start, kept beside .deployed
# for a deploy of another release later.
keep_data_before "$SHA" "$FP_DIR/before.json"
say "checking out $SHA"
git -C "$DIR" checkout --quiet --detach "$SHA"
# The release's own compose files decide (production: the shared AI override
# only when this commit has it).
compose_files
RELEASE_TAG=${SHA:0:12}
start_release
if [ "$BACK_STOP" = 1 ]; then
    # The up has run: nothing to start again on exit; Ctrl-C works again (a
    # hang-up or a closed output stays ignored to the end of this run).
    RB_PENDING=0
    trap 'exit 130' INT
fi
prune_data_before "$SHA"

if [ "$UP_STATE" = ok ]; then
    if [ "$ENV_NAME" = staging ]; then
        # Staging never takes signups (owner decision D3). The seed script's
        # switch refuses any stack but staging (CARLINK_STACK).
        docker exec "${NAME}_api" python scripts/seed_staging.py --close-signups-only ||
            warn "couldn't close signups on staging (this commit has no scripts/seed_staging.py?)"
    elif ! docker exec "${NAME}_api" python -m app.auth.manage list-users 2>/dev/null | grep -q " admin "; then
        warn "no admin account yet -- create one (it asks for a password):"
        warn "  docker exec -it ${NAME}_api python -m app.auth.manage create-user --email you@example.com --name \"Your Name\" --role admin"
    fi
fi

# QA-G11-9: nothing host-wide. The build cache is Solv's and Xero's too:
# never pruned here; from 70% disk a warning, the owner decides. Release
# images: the last $KEEP_IMAGES of this stack. Then only this stack's own
# images left with no tag. A removal that fails never stops the smoke and
# the record (review L2).
DISK_USE_PCT=$(df --output=pcent / 2>/dev/null | tail -1 | tr -dc '0-9' || true)
if [ "${DISK_USE_PCT:-0}" -ge 70 ]; then
    warn "disk at ${DISK_USE_PCT}%: the Docker build cache is NOT pruned -- it is shared with the other apps on this VM (Solv, Xero), so the owner decides whether to clear it (its size: docker system df)"
fi
keep_release_images || warn "keeping the release images failed (ignored)"
remove_untagged_stack_images || warn "removing $PROJECT's untagged images failed (ignored)"

# ------------------------------------------------------------------ smoke, decision, record
smoke_release 1

# Review M4: decide first, then record (a record that can't be written
# never stops the rollback).
ACTION=done
STOP_WHY=
if [ "$SMOKE" = fail ]; then
    ACTION=stop
    if [ "$CHECKS_DATA" = 1 ] && [ "$AUTO_ROLLBACK" = 1 ] && [ "$ROLLBACK" != "$SHA" ]; then
        if [ "$GOOD_KNOWN" = 1 ]; then
            decide_rollback
        else
            STOP_WHY="no earlier release is recorded as passing its smoke: nothing known to be good to go back to"
        fi
    fi
fi
# Third review P1: where it doesn't roll back by itself and a person may go
# back by hand, the data verdict first (decide_rollback has its own).
if [ "$CHECKS_DATA" = 1 ] && { [ "$ACTION" = stop ] || [ "$SMOKE" = logs ]; }; then
    verdict_now
fi
record_deploy || warn "couldn't write the deploy record (disk full?)"
# The nightly cron line's backup.sh: only from a release that passed
# (second review N10: never a failed one's).
[ "$SMOKE" = fail ] || install_backup_script

# Third review P6: while it is being rolled back, it doesn't "run" any more.
if [ "$ACTION" = rollback ]; then
    say "${SHA:0:12} failed its smoke and its api and bot are stopped: $WHO is being rolled back to ${ROLLBACK:0:12} now. Record: $DIR/.deployed; log: $DEPLOY_LOG"
else
    say "$ENV_NAME now runs $SHA ($URL), detection profile $PROFILE. Record: $DIR/.deployed; log: $DEPLOY_LOG"
fi
case "$ACTION" in
    rollback) auto_rollback ;;
    prepfail) rollback_failed "$ROLLBACK" "readying the images of $ROLLBACK failed ($PREP_NOTE); $WHO still runs ${SHA:0:12}, with its own code" ;;
    data)
        # Third review P6: what runs now, as it is.
        now_lines=()
        [ "${#STILL_RUNNING[@]}" = 0 ] ||
            now_lines+=("${STILL_RUNNING[*]} couldn't be stopped and still runs ${SHA:0:12}: the data couldn't be checked for sure.")
        [ "${#START_FAILED[@]}" = 0 ] ||
            now_lines+=("STOPPED: ${START_FAILED[*]} didn't start again. Start them by hand: docker start ${START_FAILED[*]}; docker restart ${NAME}_nginx")
        [ "${#LEFT_STOPPED[@]}" = 0 ] ||
            now_lines+=("${LEFT_STOPPED[*]} wasn't running when the rollback began (a crash?): left stopped; docker start ${LEFT_STOPPED[*]} brings it back.")
        [ "${#now_lines[@]}" -gt 0 ] || now_lines=("${SHA:0:12} keeps running (its api and bot started again).")
        case "$VERDICT" in
            unknown*) what="BUT WHETHER IT CHANGED THE DATA CAN'T BE TOLD" ;;
            past*) what="AND THE LAST GOOD RELEASE ${ROLLBACK:0:12} DOESN'T KNOW THE DATA" ;;
            *) what="BUT THIS RELEASE CHANGED THE DATA" ;;
        esac
        mapfile -t adv < <(go_back_advice "$ROLLBACK" "$VERDICT")
        banner "${WHO^^} FAILED ITS SMOKE ON ${SHA:0:12}, $what ($DATA_NOTE)." \
            "Rolling the code back could leave data in the new format under the old code: NOT rolled back." \
            "${now_lines[@]}" "${adv[@]}" >&2
        exit 5
        ;;
esac
if [ "$SMOKE" = fail ]; then
    [ -z "$STOP_WHY" ] || warn "not rolled back by itself: $STOP_WHY"
    if [ "$CHECKS_DATA" = 1 ]; then
        # Third review P1: the advice follows the data verdict above.
        mapfile -t adv < <(go_back_advice "$ROLLBACK" "$VERDICT")
        for line in "${adv[@]}"; do say "$line"; done
    else
        say "roll back the code: bash infra/deploy.sh --env $ENV_NAME --ref $ROLLBACK"
    fi
    say "DEPLOYED, BUT A SMOKE CHECK FAILED (above). Look, then: bash infra/deploy.sh --env $ENV_NAME --smoke-only, or go back (above)."
    exit 2
fi
if [ "$SMOKE" = logs ]; then
    mapfile -t adv < <(go_back_advice "$ROLLBACK" "$VERDICT")
    banner "DEPLOYED: every hard check passed, but there are WARNINGS (above: log lines, the smoke account, the certificate or the nightly backup)." \
        "Log lines alone never roll production back. Look at them now; if they come from the release (data: $VERDICT):" \
        "${adv[@]}" \
        "The certificate and the nightly backup are not the release's: never go back for them (runbook 1, 'Other WARN lines')."
    exit 2
fi
say "roll back the code: bash infra/deploy.sh --env $ENV_NAME --ref $ROLLBACK$([ "$ENV_NAME" = prod ] && echo ' --fast-lane "rollback"') (its images are kept: no build)"
