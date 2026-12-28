#!/usr/bin/env python3
"""infra/deploy.sh: its argument checks, refusals and a whole mocked deploy
of each stack -- without Docker, sudo or the network.

    python infra/tests/test_deploy.py

Real git (a throwaway "origin" with three commits, and a production clone
and a staging clone of it); docker, sudo, curl, flock, id, stat and df are
small shims (in a temp bin folder) that log their calls and answer as the
case needs. Checked: every option refusal; staging can't run as project
"infra", with production's names, port or clone, without its .env (0600),
key, the shared AI folder or (unless --allow-unshared-prod) production
mounting it, or with production's Telegram / worker token -- and no token
or key ever appears in the output; the ref is resolved and checked out
detached; the production tree check (staged files and smoke) and the fast
lane; production's backup (must work, must be fresh) and secrets; the
compose commands of each stack; smoke failures (a Traceback, a token in a
log) give exit 2 and a record that blocks production until --smoke-only
passes; --compose (infra/compose.sh). Also bash -n, and shellcheck -S error
when it is installed (CI has it).

Review fixes (22 Nov): `docker compose` is infra/tests/fake_compose.py,
which renders the real compose files from the environment deploy.sh hands
it -- so a token, port, name or project exported in the shell is shown NOT
to reach either stack (H1, M3), and the rendered-config check refuses
production's token in staging's .env before anything starts; a failed build
puts the previous checkout back (M4); compose.sh restarts nginx after up /
restart / start (H2) and refuses production's destructive verbs (M7); a
failed prune still smokes and records (L2); restart counts from before the
deploy don't fail it (L3); the flags list hides secrets (L4); .env parsed
as compose does (L5); the backup record must be newer than the run, read
from the volume (L8); staging's smoke fails when https doesn't ask for the
password (L9) or production no longer mounts the shared folder (L14).

QA Q7 (23 Dec 2026): sections 15-16 check infra/RUNBOOK-rollback-restore.md's
exit table row by row against what deploy.sh prints, drive the exit paths no
test reached (warnings after a data step, the rollback's own up failing, the
api and bot not starting again, a rollback by hand cut off after its stop),
and look at the shared VM's prunes and --rehearse-rollback against
production's behaviour. Findings not fixed yet are in KNOWN: they print KNOWN
and don't fail the run until they are fixed.

QA fixes (23 Dec 2026): section 16 shows a deploy prunes nothing host-wide
and removes only its own stack's untagged images (QA-G11-9); section 17 the
smoke's certificate check, through an openssl and a systemctl shim
(QA-G11-14), and the nightly backup's age (QA-G10-3). Their review (PR #145,
L1-L5): production lists only carlink-* names (infra is any app's project
name), the shim stops listing an image a build moved (so the ids must be
taken before it), an ended certificate on the seconds, the certificate for
the stack's own name, nightly names that aren't real dates or are dated in
the future.

S-M7 (QA-G13-10), section 18: with CARLINK_RUN_AS=carlink a start runs
app/ops/storage_owner.py as root in a one-off api container before the up
and again after it (none with the switch off); a failed step starts the api
and bot as root (staging's smoke FAILs on it); the smoke checks who each
container runs as; any other value is refused; compose.sh's up runs the
step too (restart doesn't); staging refuses a release from before the
switch while production runs as carlink, production warns the other way.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAILURES: list[str] = []
BACKUP_RAN = None
PASSED = [0]

# AIza + 35, a real key's shape, joined here so no secret scanner takes this
# made-up key for a real one (S-L1; the bot tokens below are built the same way).
GEMINI = "AI" + "za" + "SyTESTKEYvalue-never-printed-000000"
PROD_BOT = "1234567890:AA" + "p" * 33
STAGING_BOT = "9876543210:AA" + "s" * 33
assert re.fullmatch(r"[0-9]{8,10}:[A-Za-z0-9_-]{35}", PROD_BOT) and re.fullmatch(r"[0-9]{8,10}:[A-Za-z0-9_-]{35}", STAGING_BOT)


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail[-1500:]}" if detail else ""))
    return bool(cond)


# QA Q7 (23 Dec 2026): findings this file shows but doesn't fix (QA phase 1 adds tests only;
# plans/2026-12-20-qa/results/Q7.md has each one with its repro). Each is checked the way it SHOULD
# be. While it still isn't, it prints KNOWN and the run doesn't fail. Once it is (fixed), it prints
# FIXED and the run FAILS, so the fix's PR takes its line out of KNOWN in the same change.
KNOWN = {
    "QA-G11-6": "the runbook's 129 / 130 / 143 row quotes a banner deploy.sh doesn't print",
    "QA-G11-7": "a run cut off after the stop by a failed checkout ends with git's exit 128, which the runbook doesn't list",
    "QA-G11-8": "the runbook's exit-5 row doesn't name the banner for 'the last good release doesn't know the data'",
    "QA-G11-10": "after a passing --rehearse-rollback deploy, the printed rollback command drops --rehearse-rollback",
    "QA-G11-11": "a --rehearse-rollback deploy rolls back on log lines alone, where production only warns (exit 2)",
}
KNOWN_SEEN: list[str] = []
KNOWN_FIXED: list[str] = []


def known(should, finding: str, label: str, detail: str = "") -> None:
    """A KNOWN finding, checked the way it should be (see KNOWN)."""
    assert finding in KNOWN, finding
    if should:
        KNOWN_FIXED.append(finding)
        FAILURES.append(f"{finding} looks fixed ({label}): take it out of KNOWN in infra/tests/test_deploy.py")
        print(f"    FIXED {finding}: {label} -- take it out of KNOWN")
    else:
        KNOWN_SEEN.append(finding)
        print(f"    KNOWN {finding}: {label}" + (f"\n         {detail[-800:]}" if detail else ""))


SHIMS = {
    "docker": r'''#!/bin/bash
echo "docker $*" >> "$MOCK_LOG"
case "$1" in
  compose)
    # infra/tests/fake_compose.py: renders the real compose files from the
    # environment it is given (so what deploy.sh scrubbed is really gone).
    # An up recreates the containers: none stays stopped (MOCK_STOPPED).
    case " $* " in *" up "*) rm -f "${MOCK_STOPPED:-/nonexistent}" ;; esac
    shift
    export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL="*"
    exec "$MOCK_PY" "$MOCK_FAKE_COMPOSE" "$@" ;;
  exec)
    shift; [ "$1" = -i ] && shift; name=$1; shift
    case "$*" in
      "printenv GEMINI_API_KEY") [ "$name" = carlink_api ] && [ -n "${MOCK_PROD_GEMINI:-}" ] && { echo "$MOCK_PROD_GEMINI"; exit 0; }; exit 1 ;;
      "printenv TELEGRAM_BOT_TOKEN") [ -n "${MOCK_PROD_BOT:-}" ] && { echo "$MOCK_PROD_BOT"; exit 0; }; exit 1 ;;
      "printenv CATALOGUE_WORKER_TOKEN") exit 1 ;;
      *list-users*) echo "1 owner@example.com admin"; exit 0 ;;
      *"-m app.ai.profile"*)
        # C1. MOCK_PROFILE_HANG: a wedged api, whose read never answers.
        # MOCK_PROFILE_FROM_HEAD: each release its own id -- the first 12 of
        # the commit its clone has checked out (so a record shows whose).
        [ -n "${MOCK_PROFILE_HANG:-}" ] && exec "$MOCK_PY" -c "import time; time.sleep(120)"
        if [ -n "${MOCK_PROFILE_FROM_HEAD:-}" ]; then
            clone=$CARLINK_PROD_DIR; [ "$name" = carlink_staging_api ] && clone=$CARLINK_STAGING_DIR
            git -C "$clone" rev-parse HEAD | cut -c1-12; exit 0
        fi
        printf '%s\n' "${MOCK_PROFILE-0123456789ab}"; exit "${MOCK_PROFILE_EXIT:-0}" ;;
      *app.ops.smoke*)
        # Fails while production's clone has the BROKEN marker (a release
        # whose smoke fails), or with MOCK_INSMOKE_EXIT.
        if { [ "$name" = carlink_api ] && [ -f "$CARLINK_PROD_DIR/BROKEN" ]; } ||
           { [ "$name" = carlink_staging_api ] && [ -f "$CARLINK_STAGING_DIR/BROKEN" ]; }; then
            echo "smoke: FAIL  sign-in: GET /api/auth/me through nginx: answered 502"; exit 1
        fi
        [ -z "${MOCK_INSMOKE_OUT:-}" ] || printf '%s\n' "$MOCK_INSMOKE_OUT"
        exit "${MOCK_INSMOKE_EXIT:-0}" ;;
      *GEMINI_SHARED_QUOTA_DIR*) exit "${MOCK_CONTAINER_SHARED:-0}" ;;
      # run_bench.sh's day check (docker exec -i -e GEMINI_QUOTA_LANE=... -w
      # /app <container> python - BUDGET COST QUIET, its Python on stdin):
      # MOCK_QUOTA_VERDICT go (the default) or stop.
      *"-w /app "*"python - "*)
        cat > /dev/null
        printf '{"verdict": "%s", "why": "%s", "totals": {"prod": 10, "staging": 5}}\n' \
            "${MOCK_QUOTA_VERDICT:-go}" "${MOCK_QUOTA_WHY:-}"
        exit 0 ;;
      *) exit 0 ;;
    esac ;;
  inspect)
    # S-M7 review M2: where a container's code comes from (its /app/app mount): its
    # clone's, or MOCK_CODE_SRC_<name> (a folder without ops/storage_owner.py: older code).
    if [[ "$*" == *'.Source'* ]]; then
        name=${!#}; var="MOCK_CODE_SRC_${name}"
        if [ -n "${!var+x}" ]; then echo "${!var}"; exit 0; fi
        case "$name" in
          carlink_api) echo "$CARLINK_PROD_DIR/apps/bot-service/app" ;;
          carlink_staging_api) echo "$CARLINK_STAGING_DIR/apps/bot-service/app" ;;
        esac
        exit 0
    fi
    if [[ "$*" == *Mounts* ]]; then echo "${MOCK_PROD_MOUNTS-/app/storage /app/app /app/secrets /app/ai-shared}"; exit 0; fi
    late=0; [ -f "${MOCK_SLEPT:-/nonexistent}" ] && late=1
    if [[ "$*" == *'{{.Image}}'* ]]; then echo "sha256:${MOCK_IMAGE_ID:-0123456789abcdef0123456789}"; exit 0; fi
    if [[ "$*" == *State.Health.Log* ]]; then echo "health: HTTP 503 {\"database\": \"fail: database is locked\"}"; exit 0; fi
    if [[ "$*" == *State.Health* ]]; then
        if [ "$late" = 1 ] && [ -n "${MOCK_HEALTH_LATE:-}" ]; then echo "$MOCK_HEALTH_LATE"; else echo "${MOCK_HEALTH:-healthy}"; fi
        exit 0
    fi
    if [[ "$*" == *State.Running* ]]; then
        # Stopped by `docker stop` (MOCK_STOPPED, until a start or an up), or
        # MOCK_CRASHED: that container is between a crash and its restart
        # while the failed release (BROKEN) is checked out.
        name=${!#}
        if grep -qxF -- "$name" "${MOCK_STOPPED:-/nonexistent}" 2>/dev/null; then echo "false 0"; exit 0; fi
        if [ "$name" = "${MOCK_CRASHED:-}" ] && [ -f "$CARLINK_PROD_DIR/BROKEN" ]; then echo "false 1"; exit 0; fi
        if [ "$late" = 1 ] && [ -n "${MOCK_STATE_LATE:-}" ]; then echo "$MOCK_STATE_LATE"; else echo "${MOCK_STATE:-true 0}"; fi
        exit 0
    fi
    if [[ "$*" == *RestartCount* ]]; then echo "${MOCK_RESTARTS:-0}"; exit 0; fi
    # S-M7: who a container runs as -- what fake_compose's up wrote for it
    # (MOCK_USERS_DIR), else MOCK_CONFIG_USER_<name> / nothing (root).
    if [[ "$*" == *Config.User* ]]; then
        name=${!#}
        if [ -n "${MOCK_USERS_DIR:-}" ] && [ -f "$MOCK_USERS_DIR/$name" ]; then cat "$MOCK_USERS_DIR/$name"; echo; exit 0; fi
        var="MOCK_CONFIG_USER_${name}"; echo "${!var:-}"; exit 0
    fi
    exit 0 ;;
  volume)
    [ "${2:-}" = inspect ] || exit 0
    if [[ "$*" == *Labels* ]]; then echo "${MOCK_VOL_PROJECT-infra}"; exit 0; fi
    if [ "${3:-}" = infra_bot_data ] && [ -n "${MOCK_PROD_VOL_DIR:-}" ]; then echo "$MOCK_PROD_VOL_DIR"; exit 0; fi
    if [ "${3:-}" = carlink-staging_bot_data ] && [ -n "${MOCK_STAGING_VOL_DIR:-}" ]; then echo "$MOCK_STAGING_VOL_DIR"; exit 0; fi
    echo "$MOCK_VOL_DIR"
    exit 0 ;;
  stop)
    if [ -n "${MOCK_MARK_ON_STOP:-}" ] && [[ "$*" == *carlink_api* ]]; then
        # A one-time data step of the failed release commits just before the stop.
        "$MOCK_PY" -c "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); c.execute(\"insert or replace into app_settings values ('upgrade:late_step_v1', '1')\"); c.commit()" \
            "${MOCK_PROD_VOL_DIR:-$MOCK_VOL_DIR}/carlink.db"
    fi
    # MOCK_STOP_FAIL: Docker can't stop them (they keep running).
    [ -z "${MOCK_STOP_FAIL:-}" ] || exit 1
    shift
    for c in "$@"; do echo "$c" >> "${MOCK_STOPPED:-/dev/null}"; done
    # MOCK_LOCK_ON_STOP: the next git checkout of production's clone fails.
    [ -z "${MOCK_LOCK_ON_STOP:-}" ] || : > "$CARLINK_PROD_DIR/.git/index.lock"
    # MOCK_DIRTY_ON_STOP: a checkout cut off half-way (a tracked file changed).
    [ -z "${MOCK_DIRTY_ON_STOP:-}" ] || echo "half" >> "$CARLINK_PROD_DIR/README"
    # MOCK_SIGNAL_ON_STOP: deploy.sh gets that signal right after the stop.
    [ -z "${MOCK_SIGNAL_ON_STOP:-}" ] || kill -s "$MOCK_SIGNAL_ON_STOP" "$PPID"
    exit 0 ;;
  start)
    [ -z "${MOCK_START_FAIL:-}" ] || exit 1
    shift
    if [ -f "${MOCK_STOPPED:-/nonexistent}" ]; then
        for c in "$@"; do grep -vxF -- "$c" "$MOCK_STOPPED" > "$MOCK_STOPPED.new" || true; mv "$MOCK_STOPPED.new" "$MOCK_STOPPED"; done
    fi
    exit 0 ;;
  tag)
    # docker tag <src> <name:tag>: the new name stands for the same image.
    [ -z "${MOCK_TAG_FAIL:-}" ] || exit 1
    store=${MOCK_IMAGE_STORE:-/nonexistent}
    grep -qxF -- "$3" "$store" 2>/dev/null || echo "$3" >> "$store"
    exit 0 ;;
  builder) exit "${MOCK_PRUNE_EXIT:-0}" ;;
  image)
    store=${MOCK_IMAGE_STORE:-/nonexistent}; touch "$store" 2>/dev/null || true
    case "${2:-}" in
      prune) exit "${MOCK_PRUNE_EXIT:-0}" ;;
      inspect)
        # QA-G11-9: an image id (`ls -q` gives "id:<name:tag>"): its number of tags -- 0 when
        # MOCK_UNTAGGED names it (a build or a retag moved its tag away), 1 while its name is here.
        if [[ "$*" == *RepoTags* ]]; then
            id=${!#}
            if [[ " ${MOCK_UNTAGGED:-} " == *" $id "* ]]; then echo 0; exit 0; fi
            grep -qxF -- "${id#id:}" "$store" && { echo 1; exit 0; }
            exit 1
        fi
        grep -qxF -- "${!#}" "$store" ;;
      ls)
        repo=${!#}
        if [[ " $* " == *" -q "* ]]; then
            # Review L2: once this run has built or retagged, an image MOCK_UNTAGGED names has lost its
            # tag, so (as in Docker) it is no longer listed under that name: only ids taken BEFORE the
            # build or the tag see it.
            moved=; grep -qE '^docker (tag |compose .* build( |$))' "$MOCK_LOG" && moved=" ${MOCK_UNTAGGED:-} "
            while read -r img; do
                [ -n "$img" ] || continue
                [[ "$moved" == *" id:$img "* ]] || echo "id:$img"
            done < <(grep -E "^${repo}:" "$store" || true)
            exit 0
        fi
        grep -E "^${repo}:" "$store" | sed "s/^${repo}://" || true; exit 0 ;;
      rm)
        # MOCK_RM_FAIL: docker refuses (an image in use).
        [ -z "${MOCK_RM_FAIL:-}" ] || exit 1
        name=${!#}; name=${name#id:}
        grep -vxF -- "$name" "$store" > "$store.new" || true; mv "$store.new" "$store"; exit 0 ;;
      *) exit 0 ;;
    esac ;;
  logs) [ -n "${MOCK_LOGS:-}" ] && printf '%s\n' "$MOCK_LOGS"; exit 0 ;;
  run) exit "${MOCK_NGINX_T_EXIT:-0}" ;;
  ps) echo "${MOCK_PS:-carlink_staging_api}"; exit 0 ;;
  *) exit 0 ;;
esac
''',
    "curl": r'''#!/bin/bash
url=; code_only=0
for a in "$@"; do case "$a" in http*) url=$a ;; '%{http_code}') code_only=1 ;; esac; done
echo "curl $url" >> "$MOCK_LOG"
case "$url" in
  */api/health) code=200; body='{"status":"ok"}' ;;
  */api/health/deep)
    case "$url" in *:8080/*) clone=$CARLINK_PROD_DIR ;; *) clone=$CARLINK_STAGING_DIR ;; esac
    if [ -n "${MOCK_DEEP_CODE:-}" ]; then code=$MOCK_DEEP_CODE
    elif [ -f "$clone/apps/bot-service/app/ops/health.py" ]; then code=404
    else code=401; fi
    body= ;;
  */api/auth/me | */api/reports | */api/system/info) code=401; body='{"detail":"Not signed in."}' ;;
  */api/catalogue-worker/claim) code=404; body= ;;
  https://*/login) code=${MOCK_PUBLIC_CODE:-200}; body='<html>' ;;
  https://*/robots.txt) code=200; body=${MOCK_ROBOTS-$'User-agent: *\nDisallow: /'} ;;
  */login) code=200; body='<html>' ;;
  */api/auth/signup) code=200; body=${MOCK_SIGNUP:-'{"open":false}'} ;;
  https://*) code=${MOCK_PUBLIC_CODE:-401}; body= ;;
  *) code=000; body= ;;
esac
if [ "$code_only" = 1 ]; then printf '%s' "$code"; else printf '%s' "$body"; fi
''',
    "sudo": r'''#!/bin/bash
echo "sudo $*" >> "$MOCK_LOG"
[ "${1:-}" != -n ] || shift
case "$1" in
  bash) [ "${MOCK_BACKUP_EXIT:-0}" = 0 ] || exit "$MOCK_BACKUP_EXIT"; bash "$2"; exit $? ;;
  test) exit 0 ;;
  *) exec "$@" ;;
esac
''',
    "flock": '#!/bin/bash\nexit 0\n',
    "id": '#!/bin/bash\ncase "${1:-}" in -u) echo "${MOCK_UID:-1000}" ;; -un) echo tester ;; *) echo "uid=1000(tester)" ;; esac\n',
    "stat": '#!/bin/bash\necho "${MOCK_PERMS:-600}"\n',
    "df": r'''#!/bin/bash
if [[ "$*" == *-Pk* ]]; then
    printf 'Filesystem 1024-blocks Used Available Capacity Mounted\n/dev/x 100000000 1000 90000000 1%% /\n'
else
    # MOCK_DISK_PCT: how full / is (deploy.sh warns about the build cache from 70%).
    printf 'Use%%\n %s%%\n' "${MOCK_DISK_PCT:-20}"
fi
''',
    "sleep": '#!/bin/bash\n[ "${1:-0}" -lt 60 ] 2>/dev/null || touch "${MOCK_SLEPT:-/dev/null}"\nexit 0\n',
    # QA-G11-14: the certificate the host nginx serves. s_client: a made-up PEM block, for the name
    # MOCK_CERT_HOST (by default the one asked for: review L4). x509, only on that handshake's output
    # (as openssl, which reads the first block): -enddate its end, MOCK_CERT_END (a `date -d` time,
    # review L3) or MOCK_CERT_DAYS (60) days and an hour from now; -checkhost <name> whether it is for
    # that name (openssl's words; exit 0 either way, as openssl). MOCK_CERT_DAYS=none: nothing answers.
    "openssl": r'''#!/bin/bash
echo "openssl $*" >> "$MOCK_LOG"
in=$(cat)
days=${MOCK_CERT_DAYS:-60}
[ "$days" != none ] || { echo "connect:errno=111" >&2; exit 1; }
case "${1:-}" in
  s_client)
    asked=; prev=
    for a in "$@"; do [ "$prev" != -servername ] || asked=$a; prev=$a; done
    printf -- 'CONNECTED(00000003)\n---\nServer certificate\n-----BEGIN CERTIFICATE-----\nMIIBmadeUpForTheTestsOnly\n-----END CERTIFICATE-----\nsubject=CN = %s\n' \
        "${MOCK_CERT_HOST:-$asked}" ;;
  x509)
    [[ "$in" == *MIIBmadeUpForTheTestsOnly* ]] || { echo "unable to load certificate" >&2; exit 1; }
    if [[ " $* " == *" -checkhost "* ]]; then
        cn=$(sed -n 's/^subject=CN = //p' <<< "$in")
        if [ "$cn" = "${!#}" ]; then echo "Hostname ${!#} does match certificate"
        else echo "Hostname ${!#} does NOT match certificate"; fi
    else
        echo "notAfter=$(LC_ALL=C date -u -d "${MOCK_CERT_END:-$days days +1 hour}" '+%b %e %H:%M:%S %Y GMT')"
    fi ;;
  *) exit 1 ;;
esac
''',
    # ... and its renewal timer: `systemctl is-active` says active for a unit MOCK_TIMERS
    # (certbot.timer) names. certbot itself only logs: no test may ever see it run.
    "systemctl": r'''#!/bin/bash
echo "systemctl $*" >> "$MOCK_LOG"
[ "${1:-}" = is-active ] || exit 3
[[ " ${MOCK_TIMERS-certbot.timer} " == *" ${!#} "* ]]
''',
    "certbot": '#!/bin/bash\necho "certbot $*" >> "$MOCK_LOG"\nexit 0\n',
    # Windows Python needs C:/ paths for Git Bash's /tmp/... ones (deploy.sh's
    # mktemp folders); on Linux the paths are passed as they are.
    "python3": r'''#!/bin/bash
args=()
for a in "$@"; do
    if [[ "$a" == /* ]] && [ -e "$a" ] && command -v cygpath >/dev/null 2>&1; then a=$(cygpath -m "$a"); fi
    args+=("$a")
done
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL="*"
exec "$MOCK_PY" "${args[@]}"
''',
}

# The test repo's backup.sh: says which one ran, and writes the record in the
# (mock) production volume, as infra/backup.sh does.
BACKUP_SH = r'''echo __WHICH__ > "$MOCK_BACKUP_RAN"
at=${MOCK_BACKUP_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}
printf '{"at": "%s", "reports": 3, "local_path": "/root/.carlink-backup/local/carlink-x.db", "uploaded": false}' "$at" > "$MOCK_VOL_DIR/.last_backup"
[ -z "${MOCK_WRITE_PREDEPLOY:-}" ] || printf '{"at": "%s", "reports": 3, "local_path": "/root/.carlink-backup/local/v2/predeploy/carlink-predeploy-x.db", "uploaded": false}' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MOCK_VOL_DIR/.last_predeploy"
'''


class World:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="deploy-test-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in SHIMS.items():
            p = self.bin / name
            p.write_text(body, encoding="utf-8", newline="\n")
            p.chmod(0o755)
        self.infra = self.tmp / "script"
        self.infra.mkdir()
        for name in ("deploy.sh", "compose.sh", "restore.sh", "../apps/bot-service/scripts/bench/run_bench.sh"):
            text = (REPO / "infra" / name).read_text(encoding="utf-8").replace("\r\n", "\n")
            name = Path(name).name
            (self.infra / name).write_text(text, encoding="utf-8", newline="\n")
        self.log = self.tmp / "calls.log"
        global BACKUP_RAN
        BACKUP_RAN = self.tmp / "backup-ran"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.shared = self.tmp / "ai-shared"
        self.shared.mkdir()
        self.vol = self.tmp / "infra_bot_data"
        self.vol.mkdir()
        # QA-G10-3: backup.sh's nightly pool (CARLINK_NIGHTLY_DIR), a copy made an hour ago.
        self.nightly = self.tmp / "nightly"
        self.set_nightly(1)
        self.render_out = self.tmp / "rendered.json"
        self._make_repo()

    def set_nightly(self, *hours_old: float | str) -> None:
        """The nightly pool holds one copy per age given (hours before now, by the UTC time in its
        name, as backup.sh names them; below 0: in the future), or per file name given as text;
        none given: an empty pool."""
        shutil.rmtree(self.nightly, ignore_errors=True)
        self.nightly.mkdir()
        for hours in hours_old:
            if isinstance(hours, str):
                name = hours
            else:
                name = f"carlink-nightly-{datetime.now(timezone.utc) - timedelta(hours=hours):%Y%m%d-%H%M%S}.db"
            (self.nightly / name).write_bytes(b"a made-up copy")

    def git(self, *args, cwd=None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.tmp, check=True, capture_output=True, text=True,
                              env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}).stdout.strip()

    def _make_repo(self):
        origin = self.tmp / "carlink-system.git"
        self.git("init", "-q", "--bare", str(origin))
        work = self.tmp / "work"
        self.git("clone", "-q", str(origin), str(work))
        self.git("checkout", "-q", "-b", "master", cwd=work)
        (work / "infra").mkdir()
        (work / "infra" / "nginx.conf").write_text("server {}\n")
        # A's backup.sh is broken, like production's before D1 (it aimed at the
        # deleted bucket), unless MOCK_OLD_BACKUP_BROKEN=0.
        (work / "infra" / "backup.sh").write_text(
            'if [ "${MOCK_OLD_BACKUP_BROKEN:-1}" = 1 ]; then echo "old backup: NoSuchBucket" >&2; exit 1; fi\n'
            + BACKUP_SH.replace("__WHICH__", "old-backup"))
        for name in ("docker-compose.prod.yml", "docker-compose.staging.yml", "docker-compose.ai-shared.yml"):
            text = (REPO / "infra" / name).read_text(encoding="utf-8").replace("\r\n", "\n")
            (work / "infra" / name).write_text(text, encoding="utf-8", newline="\n")
        (work / ".gitignore").write_text("infra/.env\n.deployed\n")
        # The in-container smoke command (its presence is what deploy.sh looks
        # for; the docker shim answers for it).
        ops = work / "apps" / "bot-service" / "app" / "ops"
        ops.mkdir(parents=True)
        (ops / "smoke.py").write_text("# app/ops/smoke.py stand-in\n")
        (ops / "health.py").write_text("# app/ops/health.py stand-in\n")
        # S-M7: a release with the non-root switch (deploy.sh looks for it).
        (ops / "storage_owner.py").write_text("# app/ops/storage_owner.py stand-in\n")
        self.git("add", "-A", cwd=work)
        self.git("commit", "-q", "-m", "A", cwd=work)
        self.A = self.git("rev-parse", "HEAD", cwd=work)
        self.git("push", "-q", "origin", "master", cwd=work)
        self.git("checkout", "-q", "-b", "feat/x", cwd=work)
        (work / "README").write_text("B\n")
        (work / "infra" / "backup.sh").write_text(BACKUP_SH.replace("__WHICH__", "release-backup"))
        self.git("add", "-A", cwd=work)
        self.git("commit", "-q", "-m", "B", cwd=work)
        self.B = self.git("rev-parse", "HEAD", cwd=work)
        self.git("push", "-q", "origin", "feat/x", cwd=work)
        # The merge commit M: another commit, exactly B's files.
        self.M = self.git("commit-tree", f"{self.B}^{{tree}}", "-p", self.A, "-p", self.B, "-m", "merge", cwd=work)
        self.git("push", "-q", "origin", f"{self.M}:refs/heads/master", cwd=work)
        self.tree_B = self.git("rev-parse", f"{self.B}^{{tree}}", cwd=work)
        self.prod = self.tmp / "carlink-system"
        self.staging = self.tmp / "carlink-staging"
        self.git("clone", "-q", str(origin), str(self.prod))
        self.git("-C", str(self.prod), "checkout", "-q", "--detach", self.A)
        self.git("clone", "-q", str(origin), str(self.staging))
        self.git("-C", str(self.staging), "checkout", "-q", "--detach", self.A)
        self.write_env("staging")
        self.write_env("prod", "")

    def write_env(self, which: str, text: str | None = None) -> None:
        if text is None:
            text = ("COMPOSE_PROJECT_NAME=carlink-staging\nCARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n"
                    "PUBLIC_BASE_URL=https://carlink-staging.34-16-92-98.sslip.io\n"
                    f"GEMINI_API_KEY={GEMINI}\nTELEGRAM_BOT_TOKEN=\nCOMPOSE_PROFILES=\nINTAKE_LINKS=on\n"
                    "PHOTO_STORE_COMPRESS=on\nRETENTION_CLEANUP=dry_run\nLEARNED_LINKS_REBUILD=on\n")
        (self.staging if which == "staging" else self.prod).joinpath("infra", ".env").write_text(text, encoding="utf-8")

    def run(self, script: str, *args, **mock) -> tuple[int, str]:
        self.log.write_text("")
        (self.tmp / "slept").unlink(missing_ok=True)
        (self.tmp / "stopped").unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CARLINK_", "MOCK_", "COMPOSE_"))
               and k not in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN")}
        env.update({
            "HOME": str(self.home), "MOCK_LOG": str(self.log), "SHIMS": str(self.bin),
            "CARLINK_PROD_DIR": str(self.prod), "CARLINK_STAGING_DIR": str(self.staging),
            "CARLINK_AI_SHARED_DIR": str(self.shared), "CARLINK_DEPLOY_LOG": str(self.home / "carlink-deploy.log"),
            "CARLINK_START_WAIT": "0", "CARLINK_SMOKE_SETTLE": "0",
            "CARLINK_REPO_SLUG": "carlink-system.git",
            "MOCK_BACKUP_RAN": str(BACKUP_RAN),
            "MOCK_PROD_GEMINI": GEMINI, "MOCK_PROD_BOT": PROD_BOT,
            "MOCK_PY": Path(sys.executable).as_posix(),
            "MOCK_FAKE_COMPOSE": (REPO / "infra" / "tests" / "fake_compose.py").as_posix(),
            "MOCK_VOL_DIR": str(self.vol), "MOCK_RENDER_OUT": str(self.render_out),
            "MOCK_IMAGE_STORE": str(self.tmp / "images.txt"), "MOCK_SLEPT": str(self.tmp / "slept"),
            "MOCK_STOPPED": str(self.tmp / "stopped"), "CARLINK_NIGHTLY_DIR": self.nightly.as_posix(),
        })
        for k, v in mock.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        snippet = ('s="$SHIMS"; command -v cygpath >/dev/null 2>&1 && s=$(cygpath -u "$s"); '
                   'export PATH="$s:$PATH"; exec bash "$0" "$@"')
        r = subprocess.run([BASH, "-c", snippet, str(self.infra / script), *args], env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        return r.returncode, r.stdout + r.stderr

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8")

    def rendered(self) -> dict:
        """The last config the fake compose rendered (what compose would run)."""
        import json
        return json.loads(self.render_out.read_text(encoding="utf-8")) if self.render_out.exists() else {}

    def head(self, which: str) -> str:
        return self.git("-C", str(self.prod if which == "prod" else self.staging), "rev-parse", "HEAD")

    def record(self, which: str) -> dict:
        p = (self.prod if which == "prod" else self.staging) / ".deployed"
        if not p.exists():
            return {}
        return dict(line.split("=", 1) for line in p.read_text().splitlines() if "=" in line and not line.startswith("#"))


def no_secret(out: str) -> bool:
    return GEMINI not in out and PROD_BOT not in out and STAGING_BOT not in out


def options(w: World) -> None:
    print("\n1. options")
    code, out = w.run("deploy.sh")
    check(code == 2 and "--env staging --ref" in out, "no arguments: the usage, exit 2", out)
    for args, words in (
        (["--env", "bogus", "--ref", "x"], "must be prod or staging"),
        (["--env", "staging"], "--ref <commit|branch|tag> is required"),
        (["--ref", "feat/x"], "--env prod|staging is required"),
        (["--env", "staging", "--ref", "feat/x", "--yes"], "unknown option: --yes"),
        (["--env", "staging", "--ref", "feat/x", "--fast-lane", "why"], "--fast-lane is for production"),
        (["--env", "prod", "--ref", "x", "--fast-lane", "  "], "needs the reason"),
        (["--env", "prod", "--ref", "x", "--fast-lane"], "needs the reason"),
        (["--env", "staging", "--ref", "feat/x", "--no-backup"], "--no-backup is for production"),
        (["--env", "prod", "--ref", "x", "--allow-unshared-prod"], "--allow-unshared-prod is for staging"),
        (["--env", "staging", "--ref", "a..b"], "is not a commit, branch or tag name"),
        (["--env", "staging", "--ref", "x;rm"], "is not a commit, branch or tag name"),
        (["--env", "staging", "--smoke-only", "--ref", "x"], "--ref is for a deploy"),
        (["--env", "staging", "--smoke-only", "--compose", "ps"], "don't go together"),
        (["--env", "staging", "--ref", "feat/x", "--no-auto-rollback"], "--no-auto-rollback is for production"),
        (["--env", "staging", "--smoke-only", "--rebuild"], "are for a deploy"),
        (["--env", "prod", "--smoke-only", "--no-auto-rollback"], "are for a deploy"),
        (["--env", "staging", "--ref", "feat/x", "--since", "2026-11-26T10:00:00Z"], "--since is for --smoke-only"),
        (["--env", "staging", "--smoke-only", "--since", "yesterday"], "needs a UTC time"),
    ):
        code, out = w.run("deploy.sh", *args)
        check(code == 1 and words in out, f"refused: {' '.join(args)}", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", CARLINK_KEEP_IMAGES="1")
    check(code == 1 and "CARLINK_KEEP_IMAGES must be 2 or more" in out, "refused: keeping fewer than 2 releases", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_UID="0")
    check(code == 1 and "not root" in out, "refused as root", out)
    check("checkout" not in w.calls() and w.head("staging") == w.A, "  ... nothing ran, nothing checked out")


def staging_refusals(w: World) -> None:
    print("\n2. staging refusals (before any change)")
    dry = ["--env", "staging", "--ref", "feat/x", "--dry-run"]
    code, out = w.run("deploy.sh", *dry)
    check(code == 0 and "dry run: every check passed" in out and w.head("staging") == w.A,
          "a good staging .env passes the dry run; nothing checked out", out)
    check("flags that differ from production" in out and "> INTAKE_LINKS=on" in out,
          "the dry run lists the flags that differ from production's (gate D)", out)
    check("> PHOTO_STORE_COMPRESS=on" in out,
          "... including the photo storage switch (PHOTO_*, owner 23 Nov)", out)
    check("> RETENTION_CLEANUP=dry_run" in out,
          "... and the data retention switch (RETENTION_*, owner 29 Nov)", out)
    check("> LEARNED_LINKS_REBUILD=on" in out,
          "... and step 4B's learned links switch (LEARNED_LINKS_*)", out)
    check("-p carlink-staging -f infra/docker-compose.prod.yml -f infra/docker-compose.staging.yml "
          "-f infra/docker-compose.ai-shared.yml" in out, "... and names staging's project and three files", out)
    cases = [
        ("no .env", None, {}, "no "),
        ("COMPOSE_PROJECT_NAME=infra", "COMPOSE_PROJECT_NAME=infra\nCARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n"
         f"GEMINI_API_KEY={GEMINI}\n", {}, "would be 'infra'"),
        ("CARLINK_NAME=carlink", "CARLINK_NAME=carlink\nNGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n", {},
         "CARLINK_NAME must be carlink_staging"),
        ("no CARLINK_NAME", "NGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n", {}, "CARLINK_NAME must be"),
        ("NGINX_PORT=8080", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8080\n" f"GEMINI_API_KEY={GEMINI}\n", {},
         "NGINX_PORT must be set, and not 8080"),
        ("no key", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\nGEMINI_API_KEY=\n", {}, "GEMINI_API_KEY is empty"),
        ("mode 644", None, {"MOCK_PERMS": "644"}, "chmod 600"),
        ("telegram profile, no token", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n"
         f"GEMINI_API_KEY={GEMINI}\nCOMPOSE_PROFILES=telegram\n", {}, "TELEGRAM_BOT_TOKEN is empty"),
    ]
    for label, text, mock, words in cases:
        env_file = w.staging / "infra" / ".env"
        if label == "no .env":
            env_file.unlink()
        elif text is not None:
            w.write_env("staging", text)
        code, out = w.run("deploy.sh", *dry, **mock)
        check(code == 1 and words in out, f"refused: {label}", out)
        w.write_env("staging")

    w.write_env("staging", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n"
                f"TELEGRAM_BOT_TOKEN={PROD_BOT}\nCOMPOSE_PROFILES=telegram\n")
    code, out = w.run("deploy.sh", *dry)
    check(code == 1 and "is production's" in out and no_secret(out),
          "refused: staging with production's Telegram token (compared by hash; neither shown)", out)
    code, out = w.run("deploy.sh", *dry, MOCK_PROD_BOT=None)
    check(code == 1 and "production's can't be read to compare" in out,
          "refused: a staging token when production's can't be read to compare", out)
    w.write_env("staging", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n"
                "PUBLIC_BASE_URL=https://carlink-staging.34-16-92-98.sslip.io\n"
                f"TELEGRAM_BOT_TOKEN={STAGING_BOT}\nCOMPOSE_PROFILES=telegram\n")
    code, out = w.run("deploy.sh", *dry)
    check(code == 0 and no_secret(out), "a separate test bot's token passes (not shown)", out)
    w.write_env("staging", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n"
                "CATALOGUE_WORKER_TOKEN=same-worker-token\n")
    w.write_env("prod", "CATALOGUE_WORKER_TOKEN=same-worker-token\n")
    code, out = w.run("deploy.sh", *dry)
    check(code == 1 and "CATALOGUE_WORKER_TOKEN is production's" in out and "same-worker-token" not in out,
          "refused: production's parts-worker token", out)
    w.write_env("prod", "")
    w.write_env("staging")

    shutil.rmtree(w.shared)
    code, out = w.run("deploy.sh", *dry)
    check(code == 1 and "no shared AI quota folder" in out, "refused: no shared AI quota folder", out)
    w.shared.mkdir()
    code, out = w.run("deploy.sh", *dry, MOCK_PROD_MOUNTS="/app/storage /app/app")
    check(code == 1 and "doesn't mount the shared AI folder" in out, "refused: production doesn't mount it", out)
    code, out = w.run("deploy.sh", *dry, "--allow-unshared-prod", MOCK_PROD_MOUNTS="/app/storage /app/app")
    check(code == 0 and "--allow-unshared-prod" in out, "--allow-unshared-prod: allowed, with a warning", out)

    # Review H1/M3: what the SHELL exported never reaches a stack -- the
    # rendered config is built from staging's infra/.env alone.
    shell = {"TELEGRAM_BOT_TOKEN": PROD_BOT, "COMPOSE_PROJECT_NAME": "infra", "CARLINK_NAME": "carlink",
             "NGINX_PORT": "8080", "PUBLIC_BASE_URL": "https://carlink.34-16-92-98.sslip.io",
             "COMPOSE_PROFILES": "telegram", "CATALOGUE_WORKER_TOKEN": "prod-worker"}
    code, out = w.run("deploy.sh", *dry, **shell)
    r = w.rendered()
    api = (r.get("services") or {}).get("api") or {}
    env = api.get("environment") or {}
    check(code == 0 and "exported in this shell are ignored" in out and no_secret(out),
          "a shell that exported production's token, project, names, port, profiles: ignored (dry run passes)", out)
    check(r.get("name") == "carlink-staging" and api.get("container_name") == "carlink_staging_api"
          and env.get("TELEGRAM_BOT_TOKEN") == "" and env.get("CATALOGUE_WORKER_TOKEN") == ""
          and env.get("PUBLIC_BASE_URL") != "https://carlink.34-16-92-98.sslip.io"
          and "telegram-bot" not in (r.get("services") or {})
          and (r["services"]["nginx"].get("ports") or [{}])[0].get("published") == "8081",
          "... the rendered config has staging's .env values: no token, carlink_staging_*, 8081, no bot", repr(r)[:400])

    code, out = w.run("deploy.sh", *dry, CARLINK_STAGING_DIR=str(w.prod))
    check(code == 1 and "its own clone" in out, "refused: staging in production's clone", out)
    (w.staging / "infra" / "nginx.conf").write_text("server { edited }\n")
    code, out = w.run("deploy.sh", *dry)
    check(code == 1 and "local edits" in out, "refused: a clone with local edits", out)
    w.git("-C", str(w.staging), "checkout", "-q", "--", "infra/nginx.conf")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "no-such-branch", "--dry-run")
    check(code == 1 and "no commit 'no-such-branch'" in out, "refused: a ref that isn't there", out)
    code, out = w.run("deploy.sh", *dry, CARLINK_REPO_SLUG="someone/else")
    check(code == 1 and "origin is" in out, "refused: a clone of another repository", out)


def staging_deploy(w: World) -> None:
    print("\n3. a staging deploy (mocked docker)")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x")
    calls = w.calls()
    check(code == 0 and "smoke: PASS" in out, "deployed, smoke PASS", out)
    check(w.head("staging") == w.B, "feat/x checked out in the staging clone")
    detached = subprocess.run(["git", "-C", str(w.staging), "symbolic-ref", "-q", "HEAD"], capture_output=True).returncode
    check(detached != 0, "HEAD is detached (no branch to pull)")
    want = ("docker compose -p carlink-staging -f infra/docker-compose.prod.yml -f infra/docker-compose.staging.yml "
            "-f infra/docker-compose.ai-shared.yml up -d --no-build")
    check(want in calls, "compose: -p carlink-staging, the three files, up -d --no-build", calls)
    check("config --format json" in calls and " build" in calls
          and calls.rindex("config --format json") < calls.index(" build") < calls.index("up -d --no-build"),
          "the rendered config is checked, then the images built, then started", calls)
    check("sudo" not in calls, "no backup, no sudo for staging", calls)
    check("--network carlink-staging_default" in calls and "docker restart carlink_staging_nginx" in calls,
          "nginx -t on staging's network, then staging's nginx restarted")
    pinned = re.search(r"^\s*image: (nginx\S+)", (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8"),
                       re.M).group(1)
    check(f" {pinned} nginx -t -q" in calls, f"nginx -t runs with the compose file's pinned nginx ({pinned[:24]}...)", calls)
    check("seed_staging.py --close-signups-only" in calls, "signups closed on every staging deploy")
    check("127.0.0.1:8081/api/health" in calls and "127.0.0.1:8080" not in calls, "smoke checks on 8081 only", calls)
    check("infra" not in re.findall(r"-p (\S+)", calls), "never -p infra")
    rec = w.record("staging")
    check(rec.get("commit") == w.B and rec.get("tree") == w.tree_B and rec.get("smoke") == "pass"
          and rec.get("previous") == w.A, ".deployed: commit, tree, smoke pass, previous", repr(rec))
    log = (w.home / "carlink-deploy.log").read_text()
    check(f"env=staging commit={w.B}" in log and "smoke=pass" in log, "a line in the deploy log", log)
    check(no_secret(out), "no key or token in the output")
    # C1: the deployed stack's detection profile, read in its running api.
    check("docker exec carlink_staging_api python -m app.ai.profile" in calls
          and calls.index("127.0.0.1:8081/api/health") < calls.index("python -m app.ai.profile"),
          "the detection profile is read in staging's api, after the smoke checks", calls)
    check(rec.get("profile") == "0123456789ab", ".deployed: profile=<the api's id>", repr(rec))
    last = log.strip().splitlines()[-1]
    check(f"commit={w.B}" in last and "profile=0123456789ab" in last, "... and the deploy log line names it", last)
    check("detection profile 0123456789ab" in out, "... and the output says it", out)


def staging_test_bot(w: World) -> None:
    print("\n3a. staging's test Telegram bot: its token is its switch (4 Dec 2026)")
    dry = ["--env", "staging", "--ref", "feat/x", "--dry-run"]
    code, out = w.run("deploy.sh", *dry)
    check(code == 0 and "staging's Telegram bot: off (no TELEGRAM_BOT_TOKEN" in out
          and "telegram-bot" not in (w.rendered().get("services") or {}),
          "no token (staging today): the bot is off, not even rendered", out)
    bot_env = ("COMPOSE_PROJECT_NAME=carlink-staging\nCARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n"
               "PUBLIC_BASE_URL=https://carlink-staging.34-16-92-98.sslip.io\n"
               f"GEMINI_API_KEY={GEMINI}\nTELEGRAM_BOT_TOKEN={STAGING_BOT}\nCOMPOSE_PROFILES=\n"
               "TELEGRAM_PDF_IN_CHAT=on\nTELEGRAM_CHAT_FULL_DETECTION=true\nTELEGRAM_KEEP_UNNAMED_PARTS=on\n"
               "TELEGRAM_PLATE_FROM_WORDS=on\nTELEGRAM_STORY_CLEAN=on\nTELEGRAM_PLATE_CHECK=on\n"
               "ANNEX_SENSOR_END=on\n")
    w.write_env("staging", bot_env)
    code, out = w.run("deploy.sh", *dry)
    bot = (w.rendered().get("services") or {}).get("telegram-bot") or {}
    check(code == 0 and "staging's Telegram bot: on" in out and bot.get("container_name") == "carlink_staging_telegram_bot"
          and no_secret(out),
          "a test bot's token and no COMPOSE_PROFILES: the bot is on, in its own container; the token never shown", out)
    check("> TELEGRAM_PDF_IN_CHAT=on" in out, "... and TELEGRAM_PDF_IN_CHAT is in the flags list (gate D)", out)
    check("> TELEGRAM_CHAT_FULL_DETECTION=true" in out,
          "... and TELEGRAM_CHAT_FULL_DETECTION (its trial) is in the flags list too", out)
    for name in ("TELEGRAM_KEEP_UNNAMED_PARTS", "TELEGRAM_PLATE_FROM_WORDS", "TELEGRAM_STORY_CLEAN",
                 "TELEGRAM_PLATE_CHECK", "ANNEX_SENSOR_END"):
        check(f"> {name}=on" in out, f"... and {name} (its trial) is in the flags list too", out)
    w.write_env("staging", bot_env.replace(STAGING_BOT, PROD_BOT))
    code, out = w.run("deploy.sh", *dry)
    check(code == 1 and "TELEGRAM_BOT_TOKEN is production's" in out and no_secret(out),
          "production's token there: refused (by hash, without COMPOSE_PROFILES too), neither shown", out)

    w.write_env("staging", bot_env)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x")
    calls = w.calls()
    check(code == 0 and "smoke: PASS" in out and "carlink_staging_telegram_bot running, not restarted" in out
          and no_secret(out), "deployed with the bot: the smoke checks it runs", out)
    bot = (w.rendered().get("services") or {}).get("telegram-bot") or {}
    check("up -d --no-build" in calls and bot.get("container_name") == "carlink_staging_telegram_bot",
          "... every compose call of the deploy (config, build, up) has the bot's profile", calls)
    check("docker rm" not in calls, "... and nothing removed", calls)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", "--rebuild")
    calls = w.calls()
    check(code == 0 and re.search(r"^docker compose -p carlink-staging .* build$", calls, re.M) is not None
          and f"carlink_staging-telegram-bot:{w.B[:12]}" in images(w),
          "... --rebuild: built, the bot's image tagged for the release", calls)
    down = w.tmp / "bot_down"
    down.write_text("carlink_staging_telegram_bot\n", encoding="utf-8", newline="\n")
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_STOPPED=str(down))
    check(code == 1 and "carlink_staging_telegram_bot: running=false" in out,
          "token set, bot not running: the staging smoke fails", out)

    w.write_env("staging")
    down.write_text("carlink_staging_telegram_bot\n", encoding="utf-8", newline="\n")
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_STOPPED=str(down))
    check(code == 0 and "carlink_staging_telegram_bot running" not in out,
          "token emptied: the bot isn't expected (the smoke passes without it)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_PS="carlink_staging_telegram_bot")
    calls = w.calls()
    check(code == 0 and "docker rm -f carlink_staging_telegram_bot" in calls
          and calls.index("up -d --no-build") < calls.index("docker rm -f carlink_staging_telegram_bot")
          and "its container from an earlier deploy removed" in out,
          "token emptied after a deploy that ran the bot: the next deploy removes that container (by its exact name)",
          calls)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_PS="carlink_staging_telegram_bot_old")
    check(code == 0 and "docker rm" not in w.calls(), "... only that name: nothing else is removed", w.calls())
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x")
    check(code == 0 and "docker rm" not in w.calls() and w.record("staging").get("smoke") == "pass",
          "no bot container there: nothing removed; staging deployed as before", out)


def deploy_profile(w: World) -> None:
    print("\n3b. the detection profile in the deploy record (C1)")
    # A commit from before the profile (a rollback): no module, nothing
    # printed -- recorded as unknown, the deploy still passes.
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_PROFILE="", MOCK_PROFILE_EXIT="1")
    log = (w.home / "carlink-deploy.log").read_text().strip().splitlines()[-1]
    check(code == 0 and "smoke: PASS" in out and w.record("staging").get("profile") == "unknown"
          and "profile=unknown" in log and "couldn't read the detection profile" in out,
          "no profile from the api (an older commit): profile=unknown, a warning, still deployed", out + log)
    # Anything but 12 hex on the last line (a traceback, a key-shaped value)
    # is never written down.
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_PROFILE=f"oops {GEMINI}")
    rec = w.record("staging")
    log = (w.home / "carlink-deploy.log").read_text()
    check(code == 0 and rec.get("profile") == "unknown" and GEMINI not in log and no_secret(out)
          and GEMINI not in (w.staging / ".deployed").read_text(),
          "an answer that isn't an id: unknown, nothing of it in the record, the log or the output", out)
    # A wedged api (the read never answers): the read gives up after
    # CARLINK_PROFILE_TIMEOUT seconds and the record is still written (L5).
    started = time.monotonic()
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_PROFILE_HANG="1",
                      CARLINK_PROFILE_TIMEOUT="2")
    took = time.monotonic() - started
    last = (w.home / "carlink-deploy.log").read_text().strip().splitlines()[-1]
    check(code == 0 and took < 60 and w.record("staging").get("profile") == "unknown" and "profile=unknown" in last
          and f"commit={w.B}" in last,
          f"a wedged api: the profile read times out ({took:.0f} s), recorded as unknown, the record still written",
          out + last)
    check(re.search(r"timeout -k \d+ \"\$wait\" docker exec \"\$\{NAME\}_api\" python -m app\.ai\.profile",
                    (REPO / "infra" / "deploy.sh").read_text(encoding="utf-8")),
          "deploy.sh: the profile read runs under timeout")
    # --smoke-only: the id the running containers have now goes in its log
    # line (it differs from the record's once the stack was recreated with
    # other switches); the record keeps the deployed one.
    w.run("deploy.sh", "--env", "staging", "--ref", "feat/x")
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_PROFILE="ba9876543210")
    last = (w.home / "carlink-deploy.log").read_text().strip().splitlines()[-1]
    check(code == 0 and "smoke-only=pass" in last and "profile=ba9876543210" in last
          and w.record("staging").get("profile") == "0123456789ab",
          "--smoke-only logs the profile running now; the deploy record keeps the deployed one", last)


def prod_checks(w: World) -> None:
    print("\n4. production: tree check, fast lane, secrets")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 0 and "tree check: the same files as staging's" in out,
          "the merge commit (master) has staging's files: passes", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.A, "--dry-run")
    check(code == 1 and "tree check" in out, "a commit with other files: refused", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.A, "--dry-run", "--fast-lane", "urgent typo fix")
    check(code == 0 and "FAST LANE" in out and "urgent typo fix" in out, "--fast-lane skips it, loudly", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run", MOCK_PROD_GEMINI=None)
    check(code == 1 and "GEMINI_API_KEY is not set" in out, "no Gemini key anywhere: refused", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run", MOCK_PROD_BOT=None)
    check(code == 1 and "TELEGRAM_BOT_TOKEN is not set" in out, "no Telegram token anywhere: refused (prod demands it)", out)
    w.write_env("prod", "CARLINK_NAME=carlink_staging\n")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 1 and "production's containers are carlink_*" in out, "production's .env naming other containers: refused", out)
    w.write_env("prod", "COMPOSE_PROJECT_NAME=carlink-staging\n")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 1 and "production is 'infra'" in out, "production's .env naming another project: refused", out)
    w.write_env("prod", "")
    staged = w.staging / ".deployed"
    saved = staged.read_text()
    staged.unlink()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 1 and "staging has no deploy record" in out, "nothing staged: refused", out)
    staged.write_text(saved)


def prod_deploy(w: World) -> None:
    print("\n5. a production deploy (mocked docker, sudo)")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", MOCK_BACKUP_EXIT="1")
    check(code == 1 and "backup failed -- not deploying" in out and w.head("prod") == w.A,
          "backup fails: refused, nothing checked out", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", MOCK_BACKUP_AT="2026-01-01T00:00:00Z")
    check(code == 1 and "older than this backup run" in out and w.head("prod") == w.A,
          "a backup record older than this run (backup.sh wrote none): refused (review L8)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", MOCK_BACKUP_AT="2026-01-01T00:00:00Z",
                      MOCK_WRITE_PREDEPLOY="1", MOCK_BUILD_EXIT="1")
    check(code == 1 and "older than this backup run" not in out and "backup made:" in out and "build failed" in out,
          "a v2 backup.sh's own .last_predeploy is read first (.last_backup may name a nightly copy; third review P7)", out)
    (w.vol / ".last_predeploy").write_text('{"at": "2026-01-01T00:00:00Z", "local_path": "/x"}', encoding="utf-8")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", MOCK_BUILD_EXIT="1")
    check(code == 1 and "older than this backup run" not in out and "backup made:" in out,
          "... an older one left by an earlier deploy (an older backup.sh ran now): .last_backup is read", out)
    (w.vol / ".last_predeploy").unlink()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", MOCK_BUILD_EXIT="1", MOCK_OLD_BACKUP_BROKEN="0")
    calls = w.calls()
    check(code == 1 and "build failed" in out and w.head("prod") == w.A and " up " not in calls,
          "a failed build: refused, the previous checkout put back, nothing started (review M4)", out)
    check(BACKUP_RAN.read_text().strip() == "old-backup" and "trying the release's" not in out,
          "a working backup.sh in the checkout is the one used")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master")
    calls = w.calls()
    check(code == 0 and "smoke: PASS" in out and w.head("prod") == w.M, "deployed the merge commit, smoke PASS", out)
    check("sudo bash" in calls and "/backup.sh" in calls
          and calls.index("/backup.sh") < calls.index("up -d --no-build"), "backup first", calls)
    check("sudo cat" in calls and "docker exec carlink_api cat" not in calls,
          "the backup record is read from the volume, not through carlink_api (review L8)", calls)
    check(BACKUP_RAN.exists() and BACKUP_RAN.read_text().strip() == "release-backup"
          and "trying the release's" in out,
          "the checkout's backup.sh failing (pre-D1), the RELEASE's ran (taken from the commit)", out)
    check("docker compose -p infra -f infra/docker-compose.prod.yml -f infra/docker-compose.ai-shared.yml up -d --no-build" in calls,
          "compose: -p infra, production's file + the shared AI folder (it exists)", calls)
    check("docker restart carlink_nginx" in calls and "127.0.0.1:8080/api/health" in calls, "carlink_nginx, port 8080")
    check(no_secret(out), "no key or token in the output (they came from the running container)")
    rec = w.record("prod")
    check(rec.get("commit") == w.M and rec.get("backup", "").endswith("carlink-x.db"), "production's .deployed", repr(rec))
    log = (w.home / "carlink-deploy.log").read_text().strip().splitlines()[-1]
    check(rec.get("profile") == "0123456789ab" and "env=prod" in log and "profile=0123456789ab" in log
          and "docker exec carlink_api python -m app.ai.profile" in calls,
          "production's record and log line name the detection profile, read in carlink_api (C1)", log)
    shutil.rmtree(w.shared)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 0 and "-f infra/docker-compose.ai-shared.yml" not in out and "keeps its own AI window" in out,
          "without the folder production's compose has no shared AI override (as before)", out)
    w.shared.mkdir()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--no-backup")
    check(code == 0 and "WITHOUT A BACKUP" in out and "sudo bash" not in w.calls(), "--no-backup: loud, no backup run", out)
    # Review M3: a shell set up for staging can't re-render production.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--no-backup",
                      NGINX_PORT="8081", CARLINK_NAME="carlink_staging", COMPOSE_PROJECT_NAME="carlink-staging",
                      TELEGRAM_BOT_TOKEN=STAGING_BOT, GEMINI_QUOTA_LANE="staging")
    r = w.rendered()
    svcs = r.get("services") or {}
    check(code == 0 and r.get("name") == "infra"
          and sorted(b.get("container_name") for b in svcs.values()) ==
          ["carlink_api", "carlink_dashboard", "carlink_nginx", "carlink_parts_worker", "carlink_telegram_bot"]
          and svcs["nginx"]["ports"][0]["published"] == "8080"
          and svcs["api"]["environment"].get("TELEGRAM_BOT_TOKEN") == PROD_BOT
          and "GEMINI_QUOTA_LANE" not in svcs["api"]["environment"] and no_secret(out),
          "production with a staging-flavoured shell: still infra, carlink_*, 8080, its own token, prod lane", repr(r)[:300])
    w.write_env("prod", "NGINX_PORT=8081\n")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 1 and "production is 127.0.0.1:8080" in out, "production's .env with another port: refused", out)
    w.write_env("prod", "")
    # QA-G11-9: no prune any more; an untagged image of this stack that docker won't remove is the same case
    # (carlink-api:latest: a by-hand compose build's name).
    store = w.tmp / "images.txt"
    store.write_text((store.read_text(encoding="utf-8") if store.exists() else "") + "carlink-api:latest\n",
                     encoding="utf-8", newline="\n")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--no-backup",
                      MOCK_UNTAGGED="id:carlink-api:latest", MOCK_RM_FAIL="1")
    check(code == 0 and "couldn't remove id:carlink-api:latest (an untagged image of infra; in use?): left" in out
          and w.record("prod").get("smoke") == "pass",
          "an untagged image docker won't remove: warned; the smoke and the record still happen (review L2)", out)
    drop_images(w, "carlink-api:latest")
    # A rollback to a commit from before this tooling (no shared-AI override
    # in it): production deploys it with its own window.
    work = w.tmp / "work"
    w.git("checkout", "-q", "-b", "pre-tooling", w.A, cwd=work)
    w.git("rm", "-q", "infra/docker-compose.ai-shared.yml", "infra/docker-compose.staging.yml", cwd=work)
    w.git("commit", "-q", "-m", "old", cwd=work)
    w.git("push", "-q", "origin", "pre-tooling", cwd=work)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "pre-tooling", "--fast-lane", "rollback", "--no-backup")
    calls = w.calls()
    check(code == 0 and "docker compose -p infra -f infra/docker-compose.prod.yml up -d --no-build" in calls,
          "a rollback to a commit without the shared-AI override: deployed without it", out + calls)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--fast-lane", "back again", "--no-backup")
    check(code == 0 and w.head("prod") == w.M, "... and forward again", out)


def smoke_failures(w: World) -> None:
    print("\n6. smoke failures block production")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x",
                      MOCK_LOGS="Traceback (most recent call last):\nERROR something broke")
    check(code == 2 and "smoke: FAIL" in out and w.record("staging").get("smoke") == "fail",
          "a Traceback in the logs: exit 2, recorded smoke=fail", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 1 and "smoke checks say 'fail'" in out, "production refuses what failed its smoke", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only")
    check(code == 0 and w.record("staging").get("smoke") == "pass", "--smoke-only passing clears it", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "master", "--dry-run")
    check(code == 0, "... and production may go", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_LOGS=f"sending to bot{STAGING_BOT} ok")
    check(code == 1 and "a Telegram token is in its log" in out and STAGING_BOT not in out,
          "a token in a log fails the smoke, never shown", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_SIGNUP='{"open":true}')
    check(code == 1 and "signups are not closed" in out, "staging with signups open fails the smoke", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_STATE="true 3")
    check(code == 1 and "restarts 3 (was 0 after the deploy)" in out, "a container restarted since the deploy fails the smoke", out)
    # Review L3: a container up's left alone that once restarted is fine...
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_RESTARTS="3", MOCK_STATE="true 3")
    check(code == 0 and w.record("staging").get("restarts", "").count("=3") >= 3,
          "restart counts from before the deploy don't fail it (the baseline is kept in .deployed)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_STATE="true 4")
    check(code == 1 and "restarts 4 (was 3 after the deploy)" in out, "... a restart after it does", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only")
    check(code == 0 and "/login 200 over https; its robots.txt keeps search engines out" in out,
          "the public address reaching staging's sign-in page, no pop-up (owner, 23 Nov): passes", out)
    calls = w.calls()
    check("curl https://carlink-staging.34-16-92-98.sslip.io/login" in calls
          and "curl https://carlink-staging.34-16-92-98.sslip.io/robots.txt" in calls,
          "... checked on the public https address: /login and robots.txt", calls)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_PUBLIC_CODE="502")
    check(code == 1 and "/login answered '502'" in out and "don't use staging until it is" in out,
          "the public address not reaching the sign-in page fails the staging smoke (review L9)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_ROBOTS="")
    check(code == 1 and "don't use staging until it is" in out,
          "no robots.txt that keeps search engines out fails it too (not through the staging host site)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_PROD_MOUNTS="/app/storage /app/app")
    check(code == 1 and "doesn't mount the shared AI folder" in out,
          "production no longer mounting the shared folder fails the staging smoke (review L14)", out)
    w.run("deploy.sh", "--env", "staging", "--ref", "feat/x")


def compose_wrapper(w: World) -> None:
    print("\n7. infra/compose.sh")
    code, out = w.run("compose.sh", "staging", "logs", "--tail", "5", "api")
    calls = w.calls()
    check(code == 0 and "docker compose -p carlink-staging -f infra/docker-compose.prod.yml "
          "-f infra/docker-compose.staging.yml -f infra/docker-compose.ai-shared.yml logs --tail 5 api" in calls,
          "staging: the project and files, then the arguments as given", calls)
    code, out = w.run("compose.sh", "prod", "ps")
    check(code == 0 and "docker compose -p infra -f infra/docker-compose.prod.yml" in w.calls() and no_secret(out),
          "prod: -p infra (secrets from the running api, not shown)", w.calls())
    code, out = w.run("compose.sh")
    check(code == 2, "no arguments: the usage")
    # Review H2: up / restart / start restart nginx afterwards (new addresses).
    for env_name, args in (("prod", ["up", "-d"]), ("staging", ["restart", "api"]), ("prod", ["start"])):
        code, out = w.run("compose.sh", env_name, *args)
        calls = w.calls()
        nginx = "carlink_nginx" if env_name == "prod" else "carlink_staging_nginx"
        check(code == 0 and "config --format json" in calls and f"docker restart {nginx}" in calls
              and calls.index(f"{' '.join(args)}") < calls.index(f"docker restart {nginx}"),
              f"{env_name} {' '.join(args)}: rendered config checked, then nginx restarted after it", calls)
    code, out = w.run("compose.sh", "prod", "up", "-d")
    check(code == 0 and "up -d --no-build" in w.calls(), "prod up by hand never builds (--no-build added; review L3)",
          w.calls())
    code, out = w.run("compose.sh", "staging", "up", "-d", MOCK_UP_EXIT="1")
    calls = w.calls()
    check(code == 1 and "nginx was restarted anyway" in out and "docker restart carlink_staging_nginx" in calls,
          "a failed up by hand: nginx restarted anyway, then the failure reported", out)
    code, out = w.run("compose.sh", "prod", "logs", "api")
    check(code == 0 and "docker restart" not in w.calls(), "prod logs: nothing restarted")
    # Review M7: production's live data is one `down -v` away.
    for args in (["down", "-v"], ["down"], ["rm", "-f"], ["kill"], ["stop"], ["volume", "ls"], ["build"],
                 ["up", "-d", "--build"], ["up", "-V"], ["logs", "-v"]):
        code, out = w.run("compose.sh", "prod", *args)
        check(code == 1 and "not allowed on production" in out and "docker compose -p infra" not in w.calls(),
              f"prod {' '.join(args)}: refused, compose not run", out)
    code, out = w.run("compose.sh", "prod", "exec", "api", "ls")
    check(code == 0 and "exec api ls" in w.calls(), "prod exec: allowed")
    code, out = w.run("compose.sh", "staging", "down", "-v")
    check(code == 0 and "down -v" in w.calls(), "staging down -v: allowed (staging's own volumes)")
    w.write_env("staging", "CARLINK_NAME=carlink_staging\nNGINX_PORT=8081\n" f"GEMINI_API_KEY={GEMINI}\n"
                f"TELEGRAM_BOT_TOKEN={PROD_BOT}\nCOMPOSE_PROFILES=telegram\n")
    code, out = w.run("compose.sh", "staging", "up", "-d")
    check(code == 1 and "is production's" in out and " up -d" not in w.calls() and no_secret(out),
          "staging up with production's token in its .env: refused before anything starts (review H1)", out)
    w.write_env("staging")


def env_parsing(w: World) -> None:
    print("\n9. .env read as compose reads it; the flags list hides secrets (review L4, L5)")
    w.write_env("staging", "COMPOSE_PROJECT_NAME=carlink-staging\nCARLINK_NAME=carlink_staging\n"
                "PUBLIC_BASE_URL='https://carlink-staging.34-16-92-98.sslip.io'\n"
                "export NGINX_PORT=8081   # staging's port\n"
                f"GEMINI_API_KEY=\"{GEMINI}\"\nTELEGRAM_BOT_TOKEN=\nINTAKE_LINKS=on\n"
                f"GEMINI_SPARE_KEY={GEMINI}\nINTAKE_NOTE=uses {GEMINI} here\n")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", "--dry-run")
    check(code == 0 and "127.0.0.1:8081" in out, "export, spaces, quotes and a # comment parse as compose does", out)
    check("GEMINI_SPARE_KEY" not in out and GEMINI not in out and "INTAKE_NOTE=uses <key> here" in out,
          "the flags list leaves out *KEY* names and masks a key-shaped value", out)
    w.write_env("staging")


def bench_lane(w: World) -> None:
    print("\n8. run_bench.sh runs in the staging lane")
    # A benchmark harness in the throwaway repo, so run_bench gets to the run.
    work = w.tmp / "work"
    w.git("checkout", "-q", "feat/x", cwd=work)
    target = work / "apps" / "bot-service" / "scripts"
    target.mkdir(parents=True, exist_ok=True)
    (target / "benchmark_intake.py").write_text('# --sort-cache\n# "--max-calls"\n')
    w.git("add", "-A", cwd=work)
    w.git("commit", "-q", "-m", "bench harness", cwd=work)
    w.git("push", "-q", "origin", "feat/x", cwd=work)
    # A harness without the call cap, on its own branch.
    w.git("checkout", "-q", "-B", "feat/no-cap", "feat/x", cwd=work)
    (target / "benchmark_intake.py").write_text("# --sort-cache\n")
    w.git("commit", "-q", "-am", "harness without the cap", cwd=work)
    w.git("push", "-q", "origin", "feat/no-cap", cwd=work)
    w.git("checkout", "-q", "feat/x", cwd=work)
    bench = {"BENCH_REPO": str(w.staging)}  # the container: the default (review M5: staging's)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_LANE="fast", **bench)
    check(code == 1 and "BENCH_LANE: staging (the default) or prod" in out, "an unknown lane: refused", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", MOCK_CONTAINER_SHARED="1", **bench)
    check(code == 1 and "no shared AI quota folder" in out, "the staging lane without the shared folder: refused", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", **bench)
    calls = w.calls()
    check("AI lane staging" in out and "-e GEMINI_QUOTA_LANE=staging" in calls and "carlink_staging_api" in calls,
          "by default the run is in the staging lane, in the named container", out + calls)
    check("BENCHMARK_SCRATCH=1" in calls and "run.db" in calls and "/tmp/bench/lane-test" in calls,
          "on its scratch database under /tmp/bench (sandbox work), never the stack's own", calls)
    check("docker exec" in calls and "carlink_api" not in calls, "the default container is staging's, never production's")
    # The call cap and the day check (detection plan, step 0).
    check("--max-calls 100" in calls and "today's quota has room" in out and "call cap 100" in out,
          "the run gets the call cap (BENCH_MAX_CALLS, 100) after the day check said go", out + calls)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_MAX_CALLS="40", **bench)
    check("--max-calls 40" in w.calls(), "BENCH_MAX_CALLS=40: a cap of 40", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", MOCK_QUOTA_VERDICT="stop",
                      MOCK_QUOTA_WHY="staging has sent 190 today", **bench)
    check(code == 1 and "no room" in out and "staging has sent 190 today" in out and "BENCHMARK_SCRATCH" not in w.calls(),
          "the day check says stop: refused before any run", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", "--max-calls", "500", **bench)
    check(code == 1 and "BENCH_MAX_CALLS=N" in out and "BENCHMARK_SCRATCH" not in w.calls(),
          "--max-calls in the options: refused (the cap is BENCH_MAX_CALLS)", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_MAX_CALLS="0", **bench)
    check(code == 1 and "BENCH_MAX_CALLS" in out, "BENCH_MAX_CALLS=0: refused", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/no-cap", **bench)
    check(code == 1 and "no call cap" in out and "BENCHMARK_SCRATCH" not in w.calls(),
          "a harness without the call cap: refused", out)
    # Review M5: production's lane where the guard is on, and production's
    # container, only with --allow-prod-bench "<why>".
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_LANE="prod", **bench)
    check(code == 1 and "takes production's share" in out and "GEMINI_QUOTA_LANE" not in w.calls(),
          "BENCH_LANE=prod where the shared guard is on: refused", out)
    code, out = w.run("run_bench.sh", "--allow-prod-bench", "compare with the old numbers", "lane-test", "feat/x",
                      BENCH_LANE="prod", **bench)
    check("-e GEMINI_QUOTA_LANE=prod" in w.calls() and "--allow-prod-bench: compare with the old numbers" in out,
          "... allowed with --allow-prod-bench and a reason (said in the output)", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_CONTAINER="carlink_api", MOCK_PS="carlink_api", **bench)
    check(code == 1 and "is not one of staging's containers" in out, "production's container: refused", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_CONTAINER="carlink_telegram_bot",
                      MOCK_PS="carlink_telegram_bot", **bench)
    check(code == 1 and "is not one of staging's containers" in out and "docker exec" not in w.calls(),
          "production's bot container: refused too (review L4)", out)
    code, out = w.run("run_bench.sh", "--allow-prod-bench", "  ", "lane-test", "feat/x", **bench)
    check(code == 1 and "needs the reason" in out, "--allow-prod-bench without a reason: refused", out)
    code, out = w.run("run_bench.sh", "lane-test", "feat/x", BENCH_LANE="prod", MOCK_CONTAINER_SHARED="1", **bench)
    check("-e GEMINI_QUOTA_LANE=prod" in w.calls(), "BENCH_LANE=prod in a container without the guard: as before",
          out + w.calls())


# ---------------------------------------------------------------- ops safety (26 Nov 2026)

def commit_on(w: World, branch: str, base: str, files: dict | None = None, remove=()) -> str:
    """A commit on a new branch from base, pushed; its sha."""
    work = w.tmp / "work"
    w.git("checkout", "-q", "-B", branch, base, cwd=work)
    for rel, text in (files or {}).items():
        path = work / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    for rel in remove:
        w.git("rm", "-q", rel, cwd=work)
    w.git("add", "-A", cwd=work)
    w.git("commit", "-q", "-m", branch, cwd=work)
    sha = w.git("rev-parse", "HEAD", cwd=work)
    w.git("push", "-q", "-f", "origin", branch, cwd=work)
    return sha


def images(w: World) -> set:
    store = w.tmp / "images.txt"
    return set(store.read_text(encoding="utf-8").split()) if store.exists() else set()


def drop_images(w: World, suffix: str, prefix: str = "") -> None:
    store = w.tmp / "images.txt"
    keep = [i for i in store.read_text(encoding="utf-8").split() if not (i.endswith(suffix) and i.startswith(prefix))]
    store.write_text("".join(f"{i}\n" for i in keep), encoding="utf-8", newline="\n")


def builds(calls: str) -> int:
    """How many `docker compose ... build` ran (not `up --no-build`)."""
    return len(re.findall(r"^docker compose .* build$", calls, re.M))


def last_log_lines(w: World, n: int = 1) -> list[str]:
    return (w.home / "carlink-deploy.log").read_text(encoding="utf-8").strip().splitlines()[-n:]


def release_images(w: World) -> None:
    print("\n10. release images: one tag per commit, the last 3 kept, reused without a build (A4)")
    w.write_env("staging")
    c1 = commit_on(w, "ops/c1", w.A, {"README": "c1\n"})
    c2 = commit_on(w, "ops/c2", w.A, {"README": "c2\n"})
    c3 = commit_on(w, "ops/c3", w.A, {"README": "c3\n"})
    w.C3 = c3
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c1)
    calls, st = w.calls(), images(w)
    check(code == 0 and builds(calls) == 1 and f"carlink_staging-api:{c1[:12]}" in st
          and f"carlink_staging-dashboard:{c1[:12]}" in st,
          "a new commit is built, its images tagged <name>-<service>:<first 12 of the commit>", out + repr(sorted(st)))
    check(f"carlink_staging-telegram-bot:{c1[:12]}" not in st, "... only what staging runs (no bot: its profile is off)")
    check(not any(i.startswith("carlink-") and i.endswith(c1[:12]) for i in st), "... never under production's names")
    rec = w.record("staging")
    check(rec.get("release") == c1[:12] and rec.get("build") == "built" and rec.get("up") == "ok"
          and rec.get("nginx") == "ok" and rec.get("images", "").startswith("api=") and rec.get("rolled_back_from") == "",
          ".deployed: release, build=built, up=ok, nginx=ok, the image ids", repr(rec))
    last = last_log_lines(w)[0]
    check(f"commit={c1}" in last and f"release={c1[:12]}" in last and "build=built" in last and 'images="api=' in last,
          "the deploy log line has the release, the build and the image ids", last)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c2)
    check(code == 0 and builds(w.calls()) == 1, "another commit: built", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c1)
    check(code == 0 and builds(w.calls()) == 0 and "kept from an earlier deploy: starting them, no build" in out
          and w.record("staging").get("build") == "reused",
          "back to a kept commit: its images started, no build (build=reused)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c1, "--rebuild")
    check(code == 0 and builds(w.calls()) == 1 and w.record("staging").get("build") == "built",
          "--rebuild builds even so", out)
    drop_images(w, f"-api:{c1[:12]}")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c2)
    check(code == 0 and f"carlink_staging-api:{c1[:12]}" in images(w),
          "a running release's image tag removed by hand: kept again from its container before the next deploy (M2)", out)
    drop_images(w, f"-api:{c1[:12]}")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c1)
    check(code == 0 and builds(w.calls()) == 1 and f"carlink_staging-api:{c1[:12]}" in images(w),
          "a kept image really gone (not running either): built again, as before", out)
    prod_tags = {i for i in images(w) if i.startswith("carlink-")}
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c3)
    st = images(w)
    check(code == 0 and "release images kept:" in out
          and all(f"carlink_staging-api:{c[:12]}" in st for c in (c1, c2, c3))
          and f"carlink_staging-api:{w.B[:12]}" not in st and f"carlink_staging-dashboard:{w.B[:12]}" not in st,
          "the last 3 releases of staging kept (c3, c1, c2), an older one's tags removed", out + repr(sorted(st)))
    check(prod_tags <= st, "... production's release images untouched by staging's clean-up", repr(sorted(prod_tags - st)))
    calls = w.calls()
    check(" prune" not in calls and "docker image rm" in calls
          and calls.index("docker image rm") < calls.index("docker image inspect -f {{len .RepoTags}}")
          and "untagged images of carlink-staging removed: 0" in out,
          "old tags removed first, then only this stack's untagged images, never a prune (QA-G11-9)", calls)

    # A commit from before the tags (no CARLINK_RELEASE in its compose): always built.
    text = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    untagged = "".join(line for line in text.splitlines(keepends=True) if "CARLINK_RELEASE" not in line)
    u = commit_on(w, "ops/untagged", w.A, {"infra/docker-compose.prod.yml": untagged},
                  remove=["apps/bot-service/app/ops/smoke.py"])
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", u)
    check(code == 0 and builds(w.calls()) == 1 and not any(i.endswith(f":{u[:12]}") for i in images(w)),
          "a commit from before the tags: built under its compose's own names (no release tag)", out)
    code2, out2 = w.run("deploy.sh", "--env", "staging", "--ref", u)
    check(code2 == 0 and builds(w.calls()) == 0 and "put back under its compose's names, no build" in out2
          and f"carlink_staging-api:{u[:12]}" in images(w),
          "... deployed again: the images it ran with were kept under its commit, and are started again (no build)", out2)
    check("in-container smoke: skipped (this release has no app/ops/smoke.py)" in out2,
          "... and a release without app/ops/smoke.py skips the in-container smoke", out2)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", c3)
    check(code == 0 and builds(w.calls()) == 0, "staging back on c3 (kept: no build)", out)


def health_and_inner_smoke(w: World) -> None:
    print("\n11. smoke: container healthchecks, the in-container smoke, the second look (A3)")
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only")
    calls = w.calls()
    check(code == 0 and "carlink_staging_api healthy (its container healthcheck)" in out
          and "carlink_staging_nginx healthy" in out and "carlink_staging_dashboard healthy" in out,
          "each container's healthcheck must say healthy", out)
    check("docker exec carlink_staging_api python -m app.ops.smoke" in calls
          and "in-container smoke: database, storage, signed-in pages, a PDF" in out,
          "the in-container smoke runs in staging's api (python -m app.ops.smoke)", out)
    check("/api/health/deep 404 from outside (inside only)" in out, "/api/health/deep is not reachable through nginx")
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_HEALTH="unhealthy")
    check(code == 1 and "its healthcheck says 'unhealthy'" in out and "database is locked" in out,
          "an unhealthy container fails the smoke, with its last probe's words", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_HEALTH="starting")
    check(code == 1 and "says 'starting' after 0s" in out, "still 'starting' after the wait: fails", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_HEALTH="none")
    check(code == 0 and "healthy (its container healthcheck)" not in out,
          "no healthcheck (an older release): nothing to check, no failure", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_INSMOKE_EXIT="1",
                      MOCK_INSMOKE_OUT=f"smoke: FAIL  pdf: Chromium crashed\nsmoke: noise {STAGING_BOT}")
    check(code == 1 and "python -m app.ops.smoke in carlink_staging_api) exited 1" in out
          and "pdf: Chromium crashed" in out and STAGING_BOT not in out and "<token>" in out,
          "a failing in-container smoke fails the smoke; its lines are shown, a token masked", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_DEEP_CODE="200")
    check(code == 1 and "/api/health/deep answered 200 through nginx" in out,
          "/api/health/deep answering through nginx fails the smoke", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", "--since", "2026-11-26T10:00:00Z")
    check(code == 0 and "logs --since 2026-11-26T10:00:00Z" in w.calls() and "log clean since 2026-11-26T10:00:00Z" in out,
          "--smoke-only --since: the logs from that time (restore.sh uses it)", out)

    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3, MOCK_STATE_LATE="true 1")
    check(code == 2 and "second look in 120s" in out and "second look: FAIL" in out
          and "restarts 1 (was 0 after the deploy)" in out and w.record("staging").get("smoke") == "fail",
          "a restart that shows only in the second look (2 minutes later) fails the deploy", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3, MOCK_HEALTH_LATE="unhealthy")
    check(code == 2 and "second look: FAIL" in out and "says 'unhealthy'" in out,
          "... so does a container that turns unhealthy", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3, CARLINK_SMOKE_RECHECK="0")
    check(code == 0 and "second look" not in out, "CARLINK_SMOKE_RECHECK=0: no second look", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3)
    check(code == 0 and "second look: PASS" in out and w.record("staging").get("smoke") == "pass",
          "a clean deploy passes the second look too", out)


def failed_start_records(w: World) -> None:
    print("\n12. a failed up or nginx -t still restarts nginx and leaves a record (review L1)")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3, MOCK_UP_EXIT="1")
    calls = w.calls()
    rec = w.record("staging")
    check(code == 2 and "docker compose up failed" in out and "smoke: FAIL (not run: up=failed" in out,
          "staging: a failed up is a failed deploy (exit 2), smoke not run", out)
    check("docker restart carlink_staging_nginx" in calls
          and calls.index("up -d --no-build") < calls.index("docker restart carlink_staging_nginx"),
          "... nginx restarted anyway (what was recreated has a new address)", calls)
    check(rec.get("up") == "failed" and rec.get("smoke") == "fail" and rec.get("commit") == w.C3,
          "... .deployed says up=failed, smoke=fail", repr(rec))
    check("up=failed" in last_log_lines(w)[0] and "smoke=fail" in last_log_lines(w)[0], "... and so does the deploy log")
    check(rec.get("profile") == "unknown" and "profile=unknown" in last_log_lines(w)[0]
          and "python -m app.ai.profile" not in calls,
          "C1: a failed up records profile=unknown without asking the api (set -u never trips on it)", calls)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3, MOCK_NGINX_T_EXIT="1")
    check(code == 2 and "fails nginx -t" in out and w.record("staging").get("nginx") == "failed"
          and "nginx=failed" in last_log_lines(w)[0],
          "a new nginx.conf failing nginx -t: recorded (nginx=failed), exit 2 -- no longer a silent stop", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.C3)
    check(code == 0, "staging fine again", out)


def prod_db(w: World, marks=("upgrade:case_owners_v1",)) -> None:
    """A small production database in the (mock) volume, with one-time-step
    marks: what deploy.sh's data check reads (review H2)."""
    import sqlite3
    # The database replaced, as by a restore: deploy.sh's kept fingerprints
    # of the one before go too (fourth review R8, restore.sh does the same).
    for q in w.prod.glob(".data-before-*.json"):
        q.unlink()
    db = w.vol / "carlink.db"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.execute("create table app_settings (key text primary key, value text)")
    # SQLAlchemy's shape (fourth review R1): one column a line, PRIMARY KEY
    # (id) at the end -- SQLite puts an added column before it.
    con.execute("CREATE TABLE reports (\n\tid INTEGER NOT NULL, \n\tnote VARCHAR, \n\tPRIMARY KEY (id)\n)")
    con.execute("create table extra (id integer primary key)")
    con.execute("create index ix_reports_note on reports (note)")
    con.execute("create table tags (id integer primary key, name text)")
    con.execute("create unique index ux_tags_name on tags (name)")
    con.executemany("insert into app_settings values (?, '1')", [(m,) for m in marks])
    con.commit()
    con.close()


def auto_rollback(w: World) -> None:
    print("\n13. production rolls back by itself when its smoke fails (H2, gate 7)")
    lane = ["--fast-lane", "test", "--no-backup"]
    prod_db(w)
    good = commit_on(w, "ops/good", w.M, {"README": "good\n"})
    bad = commit_on(w, "ops/bad", w.M, {"BROKEN": "the in-container smoke fails while this is checked out\n"})
    w.run("deploy.sh", "--env", "prod", "--ref", good, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M and w.record("prod").get("previous") == good,
          "production on M, the release before it recorded as previous", out)
    check("(its images are kept: no build)" in out, "the rollback hint says the old images are kept", out)

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    calls = w.calls()
    rec = w.record("prod")
    check(code == 3 and w.head("prod") == w.M and f"ROLLING BACK TO {w.M[:12]} NOW" in out
          and f"ROLLED BACK: production runs {w.M} again, smoke PASS" in out,
          "a failed smoke: back to the previous commit at once, its smoke passes, exit 3", out)
    check(builds(calls) == 1 and calls.count("up -d --no-build") == 2
          and f"the images of {w.M[:12]} are kept from an earlier deploy" in out,
          "... the old release's kept images started: no build for the rollback", calls)
    check(rec.get("commit") == w.M and rec.get("rolled_back_from") == bad and rec.get("previous") == good
          and rec.get("ref") == "auto-rollback" and rec.get("build") == "reused" and rec.get("smoke") == "pass"
          and rec.get("fast_lane", "").startswith("automatic rollback"),
          ".deployed: M again, rolled_back_from the bad commit, previous= the release BEFORE M (review M5)", repr(rec))
    lines = last_log_lines(w, 2)
    check(f"commit={bad}" in lines[0] and "smoke=fail" in lines[0]
          and f"commit={w.M}" in lines[1] and f"rolled_back_from={bad}" in lines[1] and "smoke=pass" in lines[1]
          and f"previous={good}" in lines[1],
          "the deploy log has both: the failed deploy, then the rollback (previous= the good one)", "\n".join(lines))
    check("The database was NOT restored" in out, "... and says the database was not restored")

    # C1 (review M3 trap B): each release answers its own profile here (its
    # commit's first 12). The failed release's record: unknown (its api was
    # stopped before the record); the rollback's: the release running again
    # -- the failed one's id is never written.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_PROFILE_FROM_HEAD="1")
    rec = w.record("prod")
    lines = last_log_lines(w, 2)
    check(code == 3 and w.head("prod") == w.M and rec.get("commit") == w.M and rec.get("profile") == w.M[:12]
          and f"commit={bad}" in lines[0] and "profile=unknown" in lines[0]
          and f"commit={w.M}" in lines[1] and f"profile={w.M[:12]}" in lines[1]
          and f"profile={bad[:12]}" not in "\n".join(lines) + (w.prod / ".deployed").read_text(),
          "C1: a failed smoke rolled back: the failed release records profile=unknown, the rollback the profile of "
          "the release running again, never the failed one's", "\n".join(lines) + "\n" + repr(rec))

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, "--no-auto-rollback", *lane)
    check(code == 2 and w.head("prod") == bad and "ROLLING BACK" not in out and "DEPLOYED, BUT A SMOKE CHECK FAILED" in out,
          "--no-auto-rollback: the failed release stays, exit 2 (as before)", out)
    check("data: same" in out and f'--ref {w.M} --fast-lane "rollback"\n' in out,
          "... with the data line (same) and the plain rollback command (third review P1)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and builds(w.calls()) == 0 and w.head("prod") == w.M, "a rollback by hand to a kept commit: no build", out)

    drop_images(w, f":{w.M[:12]}", prefix="carlink-")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    check(code == 3 and w.head("prod") == w.M and builds(w.calls()) == 0,
          "the old release's images gone: kept again from its running containers before the deploy (no build)",
          out)
    drop_images(w, f":{w.M[:12]}", prefix="carlink-")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_TAG_FAIL="1")
    check(code == 3 and w.head("prod") == w.M and builds(w.calls()) == 1 and f"no kept images for {w.M[:12]}" in out,
          "... and when they can't be kept either: the rollback builds them in a copy (the fallback), exit 3", out)

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_HEALTH="unhealthy")
    check(code == 4 and "BUT ITS SMOKE FAILED TOO" in out and w.head("prod") == w.M
          and w.record("prod").get("smoke") == "fail",
          "the rolled-back release fails its smoke too: exit 4, as loud as it gets", out)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane, MOCK_STATE_LATE="true 1")
    check(code == 3 and "second look: FAIL" in out and w.head("prod") == w.M,
          "a restart in the second look (2 minutes on) rolls production back too", out)

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane, MOCK_UP_FAIL_RELEASE=good[:12])
    calls = w.calls()
    ups = [m.start() for m in re.finditer("up -d --no-build", calls)]
    check(code == 3 and w.head("prod") == w.M and len(ups) == 2
          and ups[0] < calls.index("docker restart carlink_nginx") < ups[1],
          "a failed up on production: nginx restarted anyway, recorded, rolled back", out + calls)
    check(any(f"commit={good}" in line and "up=failed" in line for line in last_log_lines(w, 3)),
          "... the failed up is in the deploy log", "\n".join(last_log_lines(w, 3)))

    # Review M3: log lines alone never roll production back.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane,
                      MOCK_LOGS="ERROR:app.api.main:Failed to render PDF for report x")
    check(code == 2 and w.head("prod") == good and "ROLLING BACK" not in out
          and "Log lines alone never roll production back" in out and "WARN" in out
          and w.record("prod").get("smoke") == "logs",
          "production with ERROR lines in its logs (live users): warned loudly, exit 2, NOT rolled back", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--smoke-only", MOCK_LOGS="Traceback (most recent call last):")
    check(code == 2 and "WARN" in out, "--smoke-only on production: log lines are warnings (exit 2)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane, MOCK_INSMOKE_EXIT="3",
                      MOCK_INSMOKE_OUT="smoke: FAIL  sign-in: the smoke account can't be used: an account holds deploy-smoke")
    check(code == 2 and "ROLLING BACK" not in out and "not the release's fault" in out,
          "the smoke account held by someone else (smoke exit 3): reported, no rollback", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane, MOCK_INSMOKE_EXIT="4",
                      MOCK_INSMOKE_OUT="smoke: WARN  shared AI folder: this user can't read and write day there")
    check(code == 2 and "ROLLING BACK" not in out and "can't use all of the shared AI folder" in out and "WARN" in out,
          "S-M7 review M1: the shared AI folder not fully usable (smoke exit 4, another stack's files): a WARN, "
          "exit 2, no rollback", out)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    # Review H2: a release that changed the data is never rolled back by itself.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_DATA_STEP_RELEASE=bad[:12])
    rec = w.record("prod")
    check(code == 5 and w.head("prod") == bad and "ROLLING BACK" not in out
          and "CHANGED THE DATA" in out and "new one-time steps: test_step_v1" in out
          and "When the release changed the data" in out and "restore.sh --env prod" in out,
          "a failed release that ran a one-time data step: NOT rolled back, exit 5, the choices named", out)
    check("changed: new one-time steps: test_step_v1" in rec.get("data", "") and rec.get("smoke") == "fail",
          "... recorded (data=changed ...)", repr(rec))
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    (w.vol / "carlink.db").unlink()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    check(code == 5 and "unknown" in out and w.head("prod") == bad,
          "the data marks can't be read: not rolled back either (exit 5)", out)
    check("data marks can't be read before the start" in out and "will NOT roll back by itself" in out,
          "... and it says so loudly before the start, when it can't read them (second review N4)", out)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    # Second review N1: additions to the schema still roll back, loudly.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SCHEMA_RELEASE=bad[:12],
                      MOCK_SCHEMA_CHANGE="additive")
    rec = w.record("prod")
    check(code == 3 and w.head("prod") == w.M and "ADDED TO THE SCHEMA" in out and "table new_thing" in out
          and "column reports.note2" in out and "index ix_new_thing" in out,
          "a failed release that only ADDED tables, columns and indexes: rolled back, the additions listed (N1)", out)
    check(rec.get("commit") == w.M and "additive" in rec.get("data", ""), "... recorded (data=additive ...)", repr(rec))
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SCHEMA_RELEASE=bad[:12],
                      MOCK_SCHEMA_CHANGE="drop")
    check(code == 5 and w.head("prod") == bad and "dropped" in out and "table extra dropped" in out,
          "... one that DROPPED a table or an index: exit 5, not rolled back", out)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SCHEMA_RELEASE=bad[:12],
                      MOCK_SCHEMA_CHANGE="retype")
    check(code == 5 and "column reports.note changed" in out, "... one that CHANGED a column's type: exit 5", out)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    # Second review N2: a one-time step that commits while the rollback is
    # readied is seen: the new api and bot are stopped first, then checked.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_MARK_ON_STOP="1")
    calls = w.calls()
    check(code == 5 and w.head("prod") == bad and "new one-time steps: late_step_v1" in out,
          "a data step that commits during the wait (before the stop): seen after the stop, exit 5 (N2)", out)
    check(calls.index("docker stop carlink_api carlink_telegram_bot")
          < calls.index("docker start carlink_api carlink_telegram_bot"),
          "... the new api and bot stopped for the check, then started again (it keeps running)", calls)
    check(calls.index("docker start carlink_api carlink_telegram_bot") < calls.rindex("docker restart carlink_nginx")
          and "keeps running (its api and bot started again)" in out,
          "... then nginx restarted (it finds them again), and the banner says they run (third review P6)", calls)
    check(calls.count("up -d --no-build") == 1, "... and the old release never started", calls)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    calls = w.calls()
    ups = [m.start() for m in re.finditer("up -d --no-build", calls)]
    stop = calls.index("docker stop carlink_api carlink_telegram_bot")
    check(code == 3 and len(ups) == 2 and ups[0] < stop < ups[1] and "docker start carlink_api" not in calls,
          "a clean rollback: the old release readied, the new api and bot stopped, the data checked, then the old one up", calls)

    # Second review N7: after a failed release stays (exit 5), the next
    # rollback goes to the last release that PASSED, not the failed one.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_DATA_STEP_RELEASE=bad[:12])
    check(code == 5 and w.record("prod").get("last_good") == w.M, "(a failed release kept: last_good= is M)", out)
    drop_mark(w, "upgrade:test_step_v1")
    bad2 = commit_on(w, "ops/bad2", w.M, {"BROKEN": "broken again\n", "README": "bad2\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad2, *lane)
    rec = w.record("prod")
    check(code == 3 and w.head("prod") == w.M and "the last one that passed" in out and rec.get("rolled_back_from") == bad2,
          "the next failed release rolls back to the last GOOD one (M), never the failed one that ran", out)
    deployed = w.prod / ".deployed"
    text = deployed.read_text(encoding="utf-8")
    deployed.write_text("".join(line + "\n" for line in text.splitlines()
                                if not line.startswith(("last_good", "smoke="))) + "smoke=fail\n", encoding="utf-8")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    check(code == 2 and "ROLLING BACK" not in out and "no earlier release is recorded as passing" in out,
          "no release recorded as passing: a failed smoke doesn't roll back by itself (exit 2, says why)", out)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    # Second review N10: the exit-5 commands can be pasted; nothing left of the copy.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_DATA_STEP_RELEASE=bad[:12])
    check(code == 5 and re.search(r'--fast-lane "rollback" --no-auto-rollback --data-changed-ok\n', out) is not None
          and "this deploy made none (--no-backup)" in out,
          "the exit-5 banner's commands end cleanly; with --no-backup it says there is no pre-deploy copy", out)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    tmpd = w.tmp / "tmpd"
    tmpd.mkdir(exist_ok=True)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", bad, MOCK_BUILD_EXIT="1", TMPDIR=str(tmpd))
    check(code == 1 and not list(tmpd.iterdir()), "a failed build: the copy of the commit (with infra/.env) is removed",
          repr(list(tmpd.iterdir())))

    # Review M4: a record that can't be written never stops the rollback.
    logdir = w.tmp / "log-is-a-folder"
    logdir.mkdir(exist_ok=True)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, CARLINK_DEPLOY_LOG=str(logdir))
    check(code == 3 and w.head("prod") == w.M and "couldn't write the deploy record" in out,
          "the deploy log can't be written (a full disk): still rolled back, exit 3", out)

    # Review L4: the rollback goes to the recorded release, not a moved HEAD.
    w.git("-C", str(w.prod), "checkout", "-q", "--detach", good)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    check(code == 3 and w.head("prod") == w.M and "isn't what" in out,
          "HEAD moved by hand: warned, and the rollback goes to the release .deployed records (M)", out)

    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, MOCK_INSMOKE_EXIT="1")
    check(code == 2 and "ROLLING BACK" not in out,
          "a redeploy of the running commit that fails: nothing to go back to, exit 2", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0, "production fine again", out)

    # Review H1: the backup.sh beside the running deploy.sh, and the nightly's installed copy.
    v2 = w.infra / "backup.sh"
    v2.write_text("BACKUP_LAYOUT=v2\n" + BACKUP_SH.replace("__WHICH__", "beside-deploy"), encoding="utf-8", newline="\n")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, "--fast-lane", "test", MOCK_OLD_BACKUP_BROKEN="0",
                      CARLINK_OPS_LIB=str(w.tmp / "ops-lib"))
    check(code == 0 and "backup.sh --kind predeploy" in w.calls() and BACKUP_RAN.read_text().strip() == "beside-deploy",
          "the pre-deploy backup: --kind predeploy, with the backup.sh beside this deploy.sh (v2 pools)", out + w.calls())
    check("left as it is" in out and not (w.tmp / "ops-lib" / "backup.sh").exists(),
          "the release's backup.sh is older (no v2): the nightly's installed copy is left as it is", out)
    v2.unlink()
    v2_commit = commit_on(w, "ops/v2-backup", w.M, {"infra/backup.sh": "BACKUP_LAYOUT=v2\n" + BACKUP_SH.replace("__WHICH__", "v2-release")})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", v2_commit, *lane, CARLINK_OPS_LIB=str(w.tmp / "ops-lib"))
    installed = w.tmp / "ops-lib" / "backup.sh"
    check(code == 0 and installed.exists() and "v2-release" in installed.read_text(encoding="utf-8"),
          "a release with the v2 backup.sh: installed where the nightly cron line runs it", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, CARLINK_OPS_LIB=str(w.tmp / "ops-lib"))
    check(code == 0 and "v2-release" in installed.read_text(encoding="utf-8"),
          "going back to an older release never puts an older backup.sh there", out)
    v2_broken = commit_on(w, "ops/v2-broken", w.M, {
        "infra/backup.sh": "BACKUP_LAYOUT=v2\n" + BACKUP_SH.replace("__WHICH__", "v2-broken"),
        "BROKEN": "fails its smoke\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", v2_broken, *lane, CARLINK_OPS_LIB=str(w.tmp / "ops-lib"))
    check(code == 3 and "v2-release" in installed.read_text(encoding="utf-8"),
          "a release that fails its smoke never installs its backup.sh (second review N10)", out)
    check(w.head("prod") == w.M and no_secret(out), "production back on M; no key or token shown")


def data_compare(w: World) -> None:
    print("\n12b. the data check itself: deploy.sh's FINGERPRINT_PY / COMPARE_PY on real SQLite (third review P4)")
    import sqlite3
    text = (REPO / "infra" / "deploy.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
    fp = re.search(r"read -r -d '' FINGERPRINT_PY <<'PY' \|\| true\n(.*?)\nPY\n", text, re.S).group(1)
    cmp_ = re.search(r"read -r -d '' COMPARE_PY <<'PY' \|\| true\n(.*?)\nPY\n", text, re.S).group(1)
    base = ("create table app_settings (key text primary key, value text);"
            "insert into app_settings values ('upgrade:a', '1');"
            "create table reports (id integer primary key, note text, n integer default 0);"
            "create table tags (id integer primary key, name text);"
            "create unique index ux_tags_name on tags (name);"
            "create index ix_reports_note on reports (note);")
    rebuild = ("create table r2 (id integer primary key, note text{}, n integer default {});"
               "insert into r2 select * from reports; drop table reports; alter table r2 rename to reports;"
               "create index ix_reports_note on reports (note);")
    cases = [
        ("same", "", "nothing changed"),
        ("same", "create unique index if not exists ux_tags_name on tags (name);",
         "a UNIQUE index that is there, asserted again (IF NOT EXISTS, as _ADDED_INDEXES at every start)"),
        ("additive", "create table t2 (id integer primary key); alter table reports add column x text;"
                     "create index ix2 on reports (x); create view v2 as select id from reports;",
         "a new table, column, plain index and view"),
        ("additive", "create table t3 (id integer primary key, k text unique);"
                     "create trigger tr3 before insert on t3 begin select 1; end;",
         "a new table with its own UNIQUE and trigger (the old code never writes it)"),
        ("additive", "alter table reports add column y integer not null default 0;", "a new NOT NULL column with a default"),
        ("changed", "create unique index ux_note on reports (note);", "a new UNIQUE index on a table that was there"),
        ("changed", "create trigger tr before insert on reports begin select raise(abort, 'no'); end;",
         "a new trigger on a table that was there"),
        ("changed", rebuild.format(" check (length(note) < 5)", 0), "the table rebuilt with a CHECK"),
        ("changed", rebuild.format(" unique", 0), "the table rebuilt with a UNIQUE"),
        ("changed", rebuild.format("", 5), "the table rebuilt with another default"),
        ("changed", "drop index ix_reports_note;", "an index dropped"),
        ("changed", "drop index ux_tags_name; create index ux_tags_name on tags (name);", "an index no longer UNIQUE"),
        ("data", "insert into app_settings values ('upgrade:b', '1');", "a new one-time step's mark"),
    ]
    # Fourth review R1: SQLAlchemy's shape -- a column a line, the PRIMARY KEY
    # and FOREIGN KEY clauses at the end (SQLite puts an added column before them).
    sqla = ("CREATE TABLE app_settings (\n\tkey VARCHAR NOT NULL, \n\tvalue VARCHAR, \n\tPRIMARY KEY (key)\n);"
            "insert into app_settings values ('upgrade:a', '1');"
            "CREATE TABLE users (\n\tid VARCHAR NOT NULL, \n\temail VARCHAR NOT NULL, \n\tPRIMARY KEY (id)\n);"
            "CREATE TABLE cases (\n\tid INTEGER NOT NULL, \n\towner_id VARCHAR, \n\tPRIMARY KEY (id), \n\t"
            "FOREIGN KEY(owner_id) REFERENCES users (id)\n);")
    users_rebuilt = ("CREATE TABLE u2 (\n\tid VARCHAR NOT NULL, \n\temail VARCHAR NOT NULL, {}\n\t"
                     "CHECK (length(email) < 200), \n\tPRIMARY KEY (id)\n); insert into u2 (id, email) select id, email"
                     " from users; drop table users; alter table u2 rename to users;")
    cases += [
        ("additive", "alter table users add column may_sign_off BOOLEAN;",
         "SQLAlchemy's table: a column added (SQLite puts it before PRIMARY KEY (id))", sqla),
        ("additive", "alter table users add column a BOOLEAN; alter table users add column b VARCHAR;",
         "... two columns, two ALTERs", sqla),
        ("additive", "alter table cases add column note VARCHAR default 'a, b';",
         "... a column whose default holds a comma, before a FOREIGN KEY clause", sqla),
        ("changed", users_rebuilt.format(""), "... the table rebuilt with a CHECK", sqla),
        ("changed", users_rebuilt.format("\n\tx VARCHAR, "), "... rebuilt with a CHECK and a new column", sqla),
    ]
    for case in cases:
        want, change, label = case[:3]
        start = case[3] if len(case) > 3 else base
        d = Path(tempfile.mkdtemp(prefix="fp-"))
        db = d / "c.db"
        con = sqlite3.connect(db)
        con.executescript(start)
        con.close()
        (d / "b.json").write_text(subprocess.run([sys.executable, "-c", fp, str(db)], capture_output=True,
                                                 text=True).stdout, encoding="utf-8")
        con = sqlite3.connect(db)
        con.executescript(change)
        con.close()
        (d / "a.json").write_text(subprocess.run([sys.executable, "-c", fp, str(db)], capture_output=True,
                                                 text=True).stdout, encoding="utf-8")
        verdict = subprocess.run([sys.executable, "-c", cmp_, str(d / "b.json"), str(d / "a.json")],
                                 capture_output=True, text=True).stdout.strip()
        check(verdict.split(" ", 1)[0].rstrip(":") == want, f"{label}: {want}", verdict)
        shutil.rmtree(d, ignore_errors=True)


def rollback_safety(w: World) -> None:
    print("\n13b. the rollback's stop, its data verdicts, a rollback by hand (third review P1, P2, P4-P6)")
    lane = ["--fast-lane", "test", "--no-backup"]
    prod_db(w)
    bad = commit_on(w, "ops/bad-p", w.M, {"BROKEN": "fails its smoke\n", "README": "bad-p\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    kept = sorted(q.name for q in w.prod.glob(".data-before-*.json"))
    check(code == 0 and kept == [f".data-before-{w.M[:12]}.json"],
          "every production start keeps the data from just before it, beside .deployed (the latest only; P1)",
          repr(kept) + out)

    # P2: a stop that fails, or a container not running at that instant.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_STOP_FAIL="1")
    calls = w.calls()
    check(code == 5 and w.head("prod") == bad and "couldn't be stopped" in out and "ROLLING BACK" not in out
          and calls.count("up -d --no-build") == 1 and "docker start" not in calls,
          "docker stop fails (they still run): NOT rolled back, exit 5, nothing started again (P2)", out + calls)
    check("WHETHER IT CHANGED THE DATA CAN'T BE TOLD" in out and "still runs" in out
          and "keeps running (its api and bot started again)" not in out,
          "... the banner says what really runs (P6)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M and "data: the same as before" in out,
          "(back on M by hand: the data compared with before that release started, the same)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_CRASHED="carlink_telegram_bot")
    calls = w.calls()
    check(code == 3 and w.head("prod") == w.M and "docker stop carlink_api carlink_telegram_bot" in calls,
          "a bot that isn't running at the check (crashed, about to restart) is stopped too, then the rollback (P2)",
          out + calls)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_CRASHED="carlink_telegram_bot",
                      MOCK_DATA_STEP_RELEASE=bad[:12])
    calls = w.calls()
    start = calls.find("docker start carlink_api\n")
    check(code == 5 and start > calls.index("docker stop carlink_api carlink_telegram_bot")
          and "docker start carlink_api carlink_telegram_bot" not in calls
          and "carlink_telegram_bot wasn't running when the rollback began" in out,
          "the data path starts again only what was running; the crashed bot is named, left stopped (P2, P6)",
          out + calls)
    check(0 < start < calls.rindex("docker restart carlink_nginx"),
          "... and nginx is restarted after that start (it finds the api again)", calls)

    # P1: a rollback by hand over data the running release changed.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, "--dry-run")
    check(code == 1 and "doesn't know: test_step_v1" in out and "--data-changed-ok" in out,
          "a rollback by hand over data the running release changed: REFUSED, the way on named -- in a dry run too (P1)",
          out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 1 and w.head("prod") == bad and "new one-time steps: test_step_v1" in out,
          "... and for real: nothing changed", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--data-changed-ok")
    check(code == 1 and "--data-changed-ok is for production" in out, "--data-changed-ok is for production", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, "--data-changed-ok")
    line = last_log_lines(w, 1)[0]
    check(code == 0 and w.head("prod") == w.M and "ON DATA IT DOESN'T KNOW (--data-changed-ok)" in out
          and "restore.sh --env prod" in out and "started on data it doesn't know" in line,
          "... with --data-changed-ok (the runbook's 1b): goes back, says the restore comes next, logs it", out + line)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)

    # P1: where it doesn't roll back by itself, the data verdict picks the advice.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, "--no-auto-rollback",
                      MOCK_DATA_STEP_RELEASE=bad[:12])
    line = last_log_lines(w, 1)[0]
    check(code == 2 and "data: data new one-time steps: test_step_v1" in out and "--data-changed-ok" in out
          and '--fast-lane "rollback"\n' not in out and "restore.sh --env prod" in out,
          "exit 2 (--no-auto-rollback) after a data step: the data line and the 1b advice, no bare rollback (P1)", out)
    check('data="changed: new one-time steps: test_step_v1' in line, "... the verdict in the deploy log", line)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)  # rolled back: bad's images kept
    drop_images(w, f":{w.M[:12]}", prefix="carlink-")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_TAG_FAIL="1", MOCK_BUILD_EXIT="1",
                      MOCK_DATA_STEP_RELEASE=bad[:12])
    line = last_log_lines(w, 1)[0]
    check(code == 4 and "AUTO-ROLLBACK FAILED" in out and "data: data new one-time steps: test_step_v1" in out
          and "--data-changed-ok" in out and '--fast-lane "rollback"\n' not in out and "docker stop" not in w.calls(),
          "the old release can't be readied (exit 4) after a data step: data line, 1b advice, nothing stopped (P1)",
          out)
    check("auto-rollback=failed" in line and 'data="data new one-time steps' in line,
          "... the verdict in the deploy log", line)
    prod_db(w)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M, "(back on M: built again)", out)

    # P4, end to end: a new UNIQUE index is not "additive"; an index asserted again is "same".
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SCHEMA_RELEASE=bad[:12],
                      MOCK_SCHEMA_CHANGE="unique_index")
    check(code == 5 and w.head("prod") == bad and "a new UNIQUE index ux_reports_note on reports" in out,
          "a failed release that added a UNIQUE index to a table the old code writes: exit 5, not rolled back (P4)", out)
    prod_db(w)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SCHEMA_RELEASE=bad[:12],
                      MOCK_SCHEMA_CHANGE="reassert")
    check(code == 3 and w.head("prod") == w.M and "data: same" in out and "ADDED TO THE SCHEMA" not in out,
          "... one that only asserts an existing UNIQUE index again (IF NOT EXISTS): the same, rolled back (P4)", out)

    # P5: an exit between the stop and the old release's up.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_LOCK_ON_STOP="1")
    calls = w.calls()
    (w.prod / ".git" / "index.lock").unlink(missing_ok=True)
    stop = calls.index("docker stop carlink_api carlink_telegram_bot")
    start = calls.find("docker start carlink_api carlink_telegram_bot")
    check(code == 4 and "git checkout of" in out and w.head("prod") == bad
          and stop < start < calls.rindex("docker restart carlink_nginx") and "STOPPED NOW" not in out,
          "the rollback's checkout fails after the stop: the failed release's api and bot started again, nginx "
          "restarted, exit 4 (P5)", out + calls)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SIGNAL_ON_STOP="TERM")
    calls = w.calls()
    line = last_log_lines(w, 1)[0]
    check(code == 143 and w.head("prod") == bad
          and calls.find("docker start carlink_api carlink_telegram_bot") > calls.index("docker stop carlink_api")
          and "THE RUN ENDED AFTER IT STOPPED THE API AND BOT" in out and "auto-rollback=interrupted" in line
          and "runs again as it was" in out,
          "killed between the stop and the rollback's up: the api and bot started again, said loudly, logged (P5)",
          out + calls + line)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SIGNAL_ON_STOP="HUP")
    check(code == 3 and w.head("prod") == w.M and f"being rolled back to {w.M[:12]} now" in out,
          "a hang-up between the stop and the rollback's start doesn't end the run: rolled back, exit 3 (P5, P6)", out)
    kept = sorted(q.name for q in w.prod.glob(".data-before-*.json"))
    newest = max(w.prod.glob(".data-before-*.json"), key=lambda q: q.stat().st_mtime).name
    check(newest == f".data-before-{w.M[:12]}.json" and len(kept) <= 3,
          "... the data kept for the release that runs again (the newest; the last 3 kept)", repr(kept))
    check(no_secret(out), "no key or token shown")


def fresh_prod(w: World) -> None:
    """Production's database as prod_db makes it, on M, with no kept
    fingerprint from before (a test that changed the data by hand)."""
    prod_db(w)
    for q in w.prod.glob(".data-before-*.json"):
        q.unlink()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, "--fast-lane", "test", "--no-backup",
                      "--data-changed-ok")
    check(code == 0 and w.head("prod") == w.M, "(production on M again, its data fresh)", out)


def going_back(w: World) -> None:
    print("\n13c. a deploy of another release: does it know the data, the stop before its checkout"
          " (fourth review R2, R3, R5, R7, R8; sixth review L-a, L-b)")
    lane = ["--fast-lane", "test", "--no-backup"]
    fresh_prod(w)

    # R2: a release with a one-time step; its revert (a descendant); a squash of it (not one).
    db_py = "apps/bot-service/app/reports/db.py"
    step = commit_on(w, "ops/step", w.M, {db_py: '_once("test_step_v1", step)\n', "README": "step\n"})
    revert = commit_on(w, "ops/step-revert", step, {db_py: "# the step reverted\n"})
    squash = commit_on(w, "ops/step-squash", w.M, {db_py: '_once("test_step_v1", step)\n', "README": "squash\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", step, *lane, MOCK_DATA_STEP_RELEASE=step[:12])
    check(code == 0 and w.head("prod") == step, "(a release that runs the one-time step test_step_v1 passes)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", revert, *lane)
    check(code == 1 and w.head("prod") == step and "doesn't know: test_step_v1" in out and "a revert" in out,
          "its revert (a descendant whose code lacks the step): REFUSED -- old code on new data (R2)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", squash, *lane)
    check(code == 0 and w.head("prod") == squash and "knows those changes" in out,
          "a squash of it (not a descendant, the same step in its code): goes on, no flag (R2)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 1 and w.head("prod") == squash and "doesn't know: test_step_v1" in out,
          "going back to M from it: REFUSED", out)
    fresh_prod(w)

    # R2, the automatic rollback too: a failed release that stayed after a data step, then another that fails.
    fbad = commit_on(w, "ops/bad-step", w.M, {db_py: '_once("test_step_v1", step)\n', "BROKEN": "x\n", "README": "f\n"})
    nbad = commit_on(w, "ops/bad-next", w.M, {db_py: '_once("test_step_v1", step)\n', "BROKEN": "x\n", "README": "n\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", fbad, *lane, MOCK_DATA_STEP_RELEASE=fbad[:12])
    check(code == 5 and w.head("prod") == fbad, "(a failed release with a data step stays: exit 5, last good M)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", nbad, *lane)
    check(code == 5 and w.head("prod") == nbad and "ROLLING BACK" not in out
          and "doesn't know: test_step_v1" in out and "past" in out,
          "the next release (it knows the step) fails too: NOT rolled back to M past the data step M doesn't"
          " know, exit 5 (R2, the automatic rollback)", out)
    n3bad = commit_on(w, "ops/bad-third", w.M, {db_py: '_once("test_step_v1", step)\n', "BROKEN": "x\n", "README": "3\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", n3bad, *lane)
    check(code == 5 and w.head("prod") == n3bad and "ROLLING BACK" not in out and "doesn't know: test_step_v1" in out
          and (w.prod / f".data-before-{w.M[:12]}.json").exists(),
          "... and a third failed fix-forward: still exit 5, and the last good release's fingerprint is never"
          " pruned (fifth review F1)", out)
    fresh_prod(w)

    # Fifth review F1: three good releases after the step (M's fingerprint pruned), then back to M by hand.
    s1 = commit_on(w, "ops/s1", w.M, {db_py: '_once("test_step_v1", step)\n', "README": "s1\n"})
    g2 = commit_on(w, "ops/g2", s1, {"README": "g2\n"})
    g3 = commit_on(w, "ops/g3", g2, {"README": "g3\n"})
    g4 = commit_on(w, "ops/g4", g3, {"README": "g4\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", s1, *lane, MOCK_DATA_STEP_RELEASE=s1[:12])
    for g in (g2, g3, g4):
        code2, out2 = w.run("deploy.sh", "--env", "prod", "--ref", g, *lane)
        code, out = max(code, code2), out + out2
    check(code == 0 and w.head("prod") == g4 and not (w.prod / f".data-before-{w.M[:12]}.json").exists(),
          "(a release with the step, then three good ones: M's fingerprint pruned)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 1 and w.head("prod") == g4 and "doesn't know: test_step_v1" in out,
          "back to M by hand, its fingerprint pruned: the step in the data that M's code doesn't name -- REFUSED"
          " (fifth review F1, no kept file needed)", out)
    fresh_prod(w)

    # Sixth review L-a: the same, but a later release (g2) drops the step's name from the code -- neither M's
    # code nor the running release's names it, yet it came (and went) between them: unknown to M.
    s1 = commit_on(w, "ops/la-s1", w.M, {db_py: '_once("test_step_v1", step)\n', "README": "la-s1\n"})
    g1 = commit_on(w, "ops/la-g1", s1, {"README": "la-g1\n"})
    g2 = commit_on(w, "ops/la-g2", g1, {db_py: "# a retired one-time step (its name gone)\n", "README": "la-g2\n"})
    g3 = commit_on(w, "ops/la-g3", g2, {"README": "la-g3\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", s1, *lane, MOCK_DATA_STEP_RELEASE=s1[:12])
    for g in (g1, g2, g3):
        code2, out2 = w.run("deploy.sh", "--env", "prod", "--ref", g, *lane)
        code, out = max(code, code2), out + out2
    check(code == 0 and w.head("prod") == g3 and not (w.prod / f".data-before-{w.M[:12]}.json").exists(),
          "(a release with the step, one more, one that drops its name, one more: M's fingerprint pruned)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 1 and w.head("prod") == g3 and "doesn't know: test_step_v1" in out and "none unknown" not in out,
          "back to M by hand past a step whose name the code has dropped since: REFUSED (sixth review L-a)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, "--data-changed-ok")
    check(code == 0 and w.head("prod") == w.M and "ON DATA IT DOESN'T KNOW (--data-changed-ok): test_step_v1" in out,
          "... with --data-changed-ok (the runbook's 1b go back): back on M, said loudly", out)
    fresh_prod(w)

    # Sixth review L-a, the edge: a step that came AND went before the release going back to (its code was
    # written after the step) is not flagged -- only names that changed between it and the running release.
    old = commit_on(w, "ops/la-old", w.M, {db_py: '_once("old_step_v1", step)\n', "README": "la-old\n"})
    target = commit_on(w, "ops/la-target", old, {db_py: "# a retired one-time step (its name gone)\n",
                                                  "README": "la-target\n"})
    later = commit_on(w, "ops/la-later", target, {"README": "la-later\n"})
    prod_db(w, marks=("upgrade:case_owners_v1", "upgrade:old_step_v1"))  # the step ran when `old` did
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", target, *lane)
    code2, out2 = w.run("deploy.sh", "--env", "prod", "--ref", later, *lane)
    code, out = max(code, code2), out + out2
    (w.prod / f".data-before-{target[:12]}.json").unlink(missing_ok=True)
    check(code == 0 and w.head("prod") == later, "(a release from after the step was retired, then one more)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", target, *lane)
    check(code == 0 and w.head("prod") == target and "old_step_v1" not in out
          and "Checked: the one-time steps" in out and "none unknown to it" in out,
          "back by hand to it, its fingerprint not kept: a step retired before it is not flagged, and the banner"
          " says what was checked (sixth review L-a, the edge)", out)
    fresh_prod(w)

    # Batch review (12 Dec): the history search matches whole names -- a longer name that contains the retired
    # one (old_step_v10 holds old_step_v1), added between them, doesn't make the retired one unknown.
    old = commit_on(w, "ops/lw-old", w.M, {db_py: '_once("old_step_v1", step)\n', "README": "lw-old\n"})
    target = commit_on(w, "ops/lw-target", old, {db_py: "# a retired one-time step (its name gone)\n",
                                                  "README": "lw-target\n"})
    later = commit_on(w, "ops/lw-later", target, {db_py: '_once("old_step_v10", step)\n', "README": "lw-later\n"})
    prod_db(w, marks=("upgrade:case_owners_v1", "upgrade:old_step_v1"))
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", target, *lane)
    code2, out2 = w.run("deploy.sh", "--env", "prod", "--ref", later, *lane)
    code, out = max(code, code2), out + out2
    (w.prod / f".data-before-{target[:12]}.json").unlink(missing_ok=True)
    check(code == 0 and w.head("prod") == later, "(a release after the retired step, then one adding a longer name)",
          out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", target, *lane)
    check(code == 0 and w.head("prod") == target and "doesn't know" not in out and "none unknown to it" in out,
          "back by hand to it: old_step_v1 is not mistaken for old_step_v10 (whole names only)", out)
    fresh_prod(w)

    # Sixth review L-b: the same going back, but the data can't be read -- the banner must not say "Checked".
    good = commit_on(w, "ops/lb-good", w.M, {"README": "lb-good\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane)
    check(code == 0 and w.head("prod") == good, "(a later release deployed)", out)
    (w.prod / f".data-before-{w.M[:12]}.json").unlink(missing_ok=True)
    no_db = w.tmp / "lb-volume-without-db"
    no_db.mkdir(exist_ok=True)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, MOCK_PROD_VOL_DIR=str(no_db))
    check(code == 0 and w.head("prod") == w.M and "NOT checked: the data couldn't be read" in out
          and "Checked: the one-time steps" not in out and "none unknown to it" not in out,
          "back by hand, its fingerprint not kept, the data unreadable: a warning that says NOT checked, and it goes"
          " on as before (sixth review L-b)", out)
    fresh_prod(w)

    # Fifth review F1, fix 3: going back automatically with the last good one's fingerprint not kept: exit 5.
    f1 = commit_on(w, "ops/f1-nostep", w.M, {"BROKEN": "x\n", "README": "f1\n"})
    f2 = commit_on(w, "ops/f2-nostep", w.M, {"BROKEN": "x\n", "README": "f2\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", f1, *lane, "--no-auto-rollback")
    (w.prod / f".data-before-{w.M[:12]}.json").unlink(missing_ok=True)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", f2, *lane)
    check(code == 5 and w.head("prod") == f2 and "ROLLING BACK" not in out and "CAN'T BE TOLD" in out
          and "aren't kept" in out,
          "a failed release after one that stayed, the last good one's fingerprint not kept: exit 5, a person"
          " decides (fifth review F1, fix 3)", out)
    fresh_prod(w)

    # R3: going back by hand while a step of the failed release still runs.
    bad = commit_on(w, "ops/bad-r3", w.M, {"BROKEN": "fails its smoke\n", "README": "bad-r3\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, "--no-auto-rollback")
    check(code == 2 and w.head("prod") == bad and "data: same" in out, "(a failed release left running: exit 2, data same)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane, MOCK_MARK_ON_STOP="1")
    calls = w.calls()
    check(code == 1 and w.head("prod") == bad and "doesn't know: late_step_v1" in out
          and calls.index("docker stop carlink_api carlink_telegram_bot")
          < calls.index("docker start carlink_api carlink_telegram_bot") and "up -d" not in calls,
          "going back by hand: the api and bot stopped before the checkout, a step committed meanwhile is seen,"
          " REFUSED, they start again, nothing else started (R3)", out + calls)
    drop_mark(w, "upgrade:late_step_v1")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    calls = w.calls()
    check(code == 0 and w.head("prod") == w.M and "docker start" not in calls
          and calls.index("docker stop carlink_api carlink_telegram_bot") < calls.index("up -d --no-build")
          and "data (the api and bot stopped): the same" in out,
          "... with nothing in flight: stopped, checked again, then the old release's up (R3)", out + calls)

    # R5, R10: a closed output or a Ctrl-C between the stop and the up ends nothing; no trace of an interruption.
    for sig in ("PIPE", "INT"):
        code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_SIGNAL_ON_STOP=sig)
        check(code == 3 and w.head("prod") == w.M and "THE RUN ENDED" not in out
              and not any("interrupted" in line for line in last_log_lines(w, 3)),
              f"SIG{sig} between the stop and the rollback's up: ignored, rolled back, exit 3, no 'interrupted' (R5, R10)",
              out)

    # R7: the rollback's checkout fails half-way (the tree changed): nothing started on mixed code.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, MOCK_LOCK_ON_STOP="1", MOCK_DIRTY_ON_STOP="1")
    calls = w.calls()
    (w.prod / ".git" / "index.lock").unlink(missing_ok=True)
    w.git("-C", str(w.prod), "checkout", "-q", "--", "README")
    check(code == 4 and "docker start" not in calls and "STOPPED NOW" in out and "isn't clean" in out,
          "the checkout cut off with the files changed: the api and bot NOT started on mixed code, said how (R7)",
          out + calls)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M, "(back on M by hand)", out)

    # R8: the kept fingerprint missing, unreadable, or of another version: a warning, it goes on.
    good = commit_on(w, "ops/good-r8", w.M, {"README": "good-r8\n"})
    for text, label in (("not json", "unreadable"), ('{"v": 2, "marks": []}', "of another version")):
        for q in w.prod.glob(".data-before-*.json"):
            q.write_text(text, encoding="utf-8")
        code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane)
        check(code == 0 and w.head("prod") == good and "can't be compared with before" in out,
              f"the kept fingerprint {label}: a warning, and it goes on (R8)", out)
        code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    for q in w.prod.glob(".data-before-*.json"):
        q.unlink()
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane)
    check(code == 0 and "aren't kept" in out, "... missing: a warning, and it goes on", out)
    # R8: a start that never came leaves the running release's own in place.
    (w.prod / ".git" / "index.lock").write_text("", encoding="utf-8")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    (w.prod / ".git" / "index.lock").unlink(missing_ok=True)
    kept = sorted(q.name for q in w.prod.glob(".data-before-*.json"))
    check(code != 0 and w.head("prod") == good and f".data-before-{good[:12]}.json" in kept,
          "a deploy that dies at its checkout: the running release's kept fingerprint is still there (R8)",
          repr(kept) + out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    kept = sorted(q.name for q in w.prod.glob(".data-before-*.json"))
    newest = max(w.prod.glob(".data-before-*.json"), key=lambda q: q.stat().st_mtime).name
    check(code == 0 and newest == f".data-before-{w.M[:12]}.json" and len(kept) <= 3,
          "... and once a start has run: its own the newest, the last 3 kept (as the release images)", repr(kept))
    check(no_secret(out), "no key or token shown")


def fittings_used(w: World) -> None:
    print("\n13c2. step 4A's used mark (review-4a M4): written by the app on the first saved tick, not by a"
          " start-up step; going back past 4A is refused once it's there")
    lane = ["--fast-lane", "test", "--no-backup"]
    fresh_prod(w)
    # The app's own line (app/parts/fittings.py USED_MARK): what names the mark in a release's code.
    mark_line = {"apps/bot-service/app/parts/fittings.py": 'USED_MARK = "upgrade:4a-fittings-used"\n'}
    a4 = commit_on(w, "ops/4a", w.M, {**mark_line, "README": "4a\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", a4, *lane)
    check(code == 0 and w.head("prod") == a4, "(the 4A release deployed; nobody has ticked yet)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M,
          "before anyone ticks (no mark): going back to the release before 4A works as before", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", a4, *lane)
    check(code == 0 and w.head("prod") == a4, "(4A again)", out)
    add_mark(w, "upgrade:4a-fittings-used")  # the first saved tick (fittings.mark_used)
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
    check(code == 1 and w.head("prod") == a4 and "doesn't know: 4a-fittings-used" in out
          and "--data-changed-ok" in out and "RUNBOOK-rollback-restore.md" in out,
          "once ticked (the mark there): going back to a release whose code doesn't name it -- REFUSED,"
          " with the way on (the runbook)", out)
    bad = commit_on(w, "ops/4a-bad", a4, {"BROKEN": "fails its smoke\n", "README": "4a-bad\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    check(code == 3 and w.head("prod") == a4 and f"ROLLED BACK: production runs {a4} again, smoke PASS" in out,
          "a later release (it names the mark) that fails its smoke: the automatic rollback to 4A still works", out)
    fresh_prod(w)


def add_mark(w: World, key: str) -> None:
    import sqlite3
    con = sqlite3.connect(w.vol / "carlink.db")
    con.execute("insert or ignore into app_settings values (?, '1')", (key,))
    con.commit()
    con.close()


def drop_mark(w: World, key: str) -> None:
    import sqlite3
    con = sqlite3.connect(w.vol / "carlink.db")
    con.execute("delete from app_settings where key = ?", (key,))
    con.commit()
    con.close()


def staging_db(w: World, path: Path) -> None:
    """Staging's database for a rehearsal; like a restore, it voids the kept
    fingerprints of the database before."""
    import sqlite3
    for q in w.staging.glob(".data-before-*.json"):
        q.unlink()
    path.mkdir(exist_ok=True)
    db = path / "carlink.db"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.execute("create table app_settings (key text primary key, value text)")
    con.execute("CREATE TABLE reports (\n\tid INTEGER NOT NULL, \n\tnote VARCHAR, \n\tPRIMARY KEY (id)\n)")
    con.execute("create table extra (id integer primary key)")
    con.execute("insert into app_settings values ('upgrade:case_owners_v1', '1')")
    con.commit()
    con.close()


def rehearsal(w: World) -> None:
    print("\n13d. staging rehearses production's rollback: --rehearse-rollback (fourth review R4)")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, "--fast-lane", "test", "--rehearse-rollback")
    check(code == 1 and "--rehearse-rollback is for staging" in out, "refused on production", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", "--rehearse-rollback")
    check(code == 1 and "are for a deploy" in out, "refused with --smoke-only", out)
    sdir = w.tmp / "staging_bot_data"
    staging_db(w, sdir)
    env = {"MOCK_STAGING_VOL_DIR": str(sdir)}
    prod_bytes = (w.vol / "carlink.db").read_bytes()
    prod_head = w.head("prod")
    seen = ""
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", **env)
    seen += w.calls()
    check(code == 0 and w.head("staging") == w.M and (w.staging / f".data-before-{w.M[:12]}.json").exists(),
          "a rehearsal deploy keeps staging's data from before its start, beside staging's record", out)
    bad = commit_on(w, "ops/bad-staging", w.M, {"BROKEN": "fails its smoke\n", "README": "bad-staging\n"})
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", bad, "--rehearse-rollback", **env,
                      MOCK_SCHEMA_RELEASE=bad[:12], MOCK_SCHEMA_CHANGE="additive")
    calls = w.calls()
    seen += calls
    check(code == 3 and w.head("staging") == w.M and "STAGING FAILED ITS SMOKE" in out
          and "ROLLED BACK: staging runs" in out and "column reports.note2" in out
          and "docker stop carlink_staging_api carlink_staging_telegram_bot" in calls,
          "a release that adds a column fails on staging: stopped, compared (additive), rolled back by itself, exit 3",
          out)
    staging_db(w, sdir)
    w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", **env)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", bad, "--rehearse-rollback", **env,
                      MOCK_DATA_STEP_RELEASE=bad[:12])
    seen += w.calls()
    check(code == 5 and w.head("staging") == bad and "new one-time steps: test_step_v1" in out
          and "--rehearse-rollback --no-auto-rollback --data-changed-ok" in out and "restore.sh --env staging" in out,
          "... one with a one-time step: exit 5, the advice in staging's commands", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", **env)
    seen += w.calls()
    check(code == 1 and w.head("staging") == bad and "doesn't know: test_step_v1" in out,
          "a rollback by hand over it: REFUSED, as production would", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", "--data-changed-ok", **env)
    seen += w.calls()
    check(code == 0 and w.head("staging") == w.M and "ON DATA IT DOESN'T KNOW" in out,
          "... with --data-changed-ok: back on M", out)
    check(w.head("prod") == prod_head and (w.vol / "carlink.db").read_bytes() == prod_bytes
          and not re.search(r"docker (stop|start|restart) carlink_(api|telegram_bot|nginx)\b", seen)
          and "infra_bot_data" not in seen,
          "production untouched by every rehearsal: its checkout, database, volume and containers", seen[-3000:])
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", bad, **env)
    check(code == 2 and w.head("staging") == bad and "ROLLING BACK" not in out,
          "without the switch, staging stops at exit 2 as before", out)
    staging_db(w, sdir)
    w.run("deploy.sh", "--env", "staging", "--ref", w.M, **env)


def first_deploy_rollback(w: World) -> None:
    print("\n14. the first deploy of the tags: production starts from an untagged release (review M1, M2)")
    lane = ["--fast-lane", "test", "--no-backup"]
    prod_db(w)
    text = (REPO / "infra" / "docker-compose.prod.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    untagged = "".join(line for line in text.splitlines(keepends=True) if "CARLINK_RELEASE" not in line)
    old = commit_on(w, "ops/old-prod", w.M, {"infra/docker-compose.prod.yml": untagged},
                    remove=["apps/bot-service/app/ops/smoke.py", "apps/bot-service/app/ops/health.py"])
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", old, *lane)
    check(code == 0 and "/api/health/deep 401 from outside (a release from before the deep check)" in out,
          "an older release (no deep check: /api/health/deep answers 401 there) passes its smoke", out)
    st = images(w)
    check("infra-api" in st and not any(i.endswith(f":{old[:12]}") for i in st),
          "... its compose names its images infra-<service> (no release tag)", repr(sorted(st)))
    bad = commit_on(w, "ops/bad", w.M, {"BROKEN": "the in-container smoke fails while this is checked out\n"})
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane)
    calls = w.calls()
    st = images(w)
    check(f"carlink-api:{old[:12]}" in st and f"carlink-dashboard:{old[:12]}" in st,
          "before the deploy, the running images were kept as carlink-<service>:<the old release>", repr(sorted(st)))
    check(code == 3 and w.head("prod") == old and builds(calls) == 1 and "put back under its compose's names, no build" in out,
          "the failed first deploy rolls back to the untagged release with NO build (only the new release was built)", out)
    check("docker tag carlink-api:" + old[:12] + " infra-api:latest" in calls,
          "... put back under the name its compose starts (infra-api:latest)", calls)
    check("AUTO-ROLLBACK FAILED" not in out and "SMOKE FAILED TOO" not in out,
          "... and its smoke passes (the old release's 401 is accepted)", out)
    code, out = w.run("deploy.sh", "--env", "prod", "--smoke-only")
    check(code == 0, "--smoke-only on the older release passes too (no false alarm)", out)
    w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)


# ---------------------------------------------------------------- QA Q7 (23 Dec 2026): the runbook's exit table

RUNBOOK = REPO / "infra" / "RUNBOOK-rollback-restore.md"


def runbook_exit_rows() -> list[tuple[set, list[str]]]:
    """The runbook's table under "It may already have happened": each row's exit codes, and the screen
    texts its second column quotes (`...`)."""
    text = RUNBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    rows: list[tuple[set, list[str]]] = []
    for line in text[text.index("### It may already have happened"):].splitlines():
        m = re.match(r"\|\s*([0-9][0-9 /]*?)\s*\|([^|]*)\|", line)
        if m:
            rows.append(({int(c) for c in re.findall(r"\d+", m.group(1))}, re.findall(r"`([^`]+)`", m.group(2))))
        elif rows and not line.startswith("|"):
            break
    return rows


def shown(out: str, quoted: str) -> bool:
    """Whether a screen text the runbook quotes is in out: its fixed parts, in order, with the
    runbook's <placeholders> and "..." standing for anything."""
    parts = [p.strip(" .") for p in re.split(r"<[^>]+>|\.\.\.", quoted) if p.strip(" .")]
    return bool(parts) and re.search(".*?".join(re.escape(p) for p in parts), out) is not None


def runbook_exits(w: World) -> None:
    print("\n15. the runbook's exit table (RUNBOOK-rollback-restore.md, section 1): what a deploy ending with each"
          " code prints, and the paths no test drove yet (QA Q7)")
    lane = ["--fast-lane", "test", "--no-backup"]
    db_py = "apps/bot-service/app/reports/db.py"
    fresh_prod(w)
    good = commit_on(w, "qa/good", w.M, {"README": "qa-good\n"})
    bad = commit_on(w, "qa/bad", w.M, {"BROKEN": "fails its smoke\n", "README": "qa-bad\n"})
    seen: dict[int, list[str]] = {}

    def run(*args, **mock) -> tuple[int, str]:
        code, out = w.run("deploy.sh", *args, **mock)
        seen.setdefault(code, []).append(out)
        return code, out

    def back_on_m(label: str) -> None:
        code, out = w.run("deploy.sh", "--env", "prod", "--ref", w.M, *lane)
        check(code == 0 and w.head("prod") == w.M, f"(back on M: {label})", out)

    code, out = run("--env", "prod", "--ref", good, *lane)
    check(code == 0 and "smoke: PASS" in out and w.head("prod") == good, "exit 0: a release that passes", out)
    back_on_m("by hand")

    # Row 2, WARNINGS: "Read the data: line first: same or additive -> by hand; anything else -> 1b (the
    # screen then prints 1b's two commands, not a rollback command)".
    error_line = "ERROR:app.api.main:a made-up error line from a live user"
    code, out = run("--env", "prod", "--ref", good, *lane, MOCK_LOGS=error_line)
    check(code == 2 and w.head("prod") == good and "data: same" in out
          and f'roll back the code: bash infra/deploy.sh --env prod --ref {w.M} --fast-lane "rollback"' in out,
          "exit 2 with WARNINGS, data the same: the data line, then the plain rollback command", out)
    back_on_m("from a release with warnings")
    code, out = run("--env", "prod", "--ref", good, *lane, MOCK_LOGS=error_line, MOCK_DATA_STEP_RELEASE=good[:12])
    check(code == 2 and w.head("prod") == good and "DEPLOYED: every hard check passed, but there are WARNINGS" in out
          and "data: data new one-time steps: test_step_v1" in out
          and "do NOT just roll the code back" in out
          and f'--ref {w.M} --fast-lane "rollback" --no-auto-rollback --data-changed-ok' in out
          and "restore.sh --env prod" in out and f'--ref {w.M} --fast-lane "rollback"\n' not in out,
          "exit 2 with WARNINGS after a one-time data step: 1b's two commands, never a bare rollback (runbook row 2)",
          out)
    fresh_prod(w)

    # Row 2, A SMOKE CHECK FAILED: staging; production with --no-auto-rollback; a redeploy of the same commit.
    code, out = run("--env", "staging", "--ref", bad)
    check(code == 2 and "DEPLOYED, BUT A SMOKE CHECK FAILED" in out
          and "roll back the code: bash infra/deploy.sh --env staging --ref" in out,
          "exit 2 on staging: the screen text, and staging's rollback command", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M)
    check(code == 0 and w.head("staging") == w.M, "(staging back on M)", out)
    code, out = run("--env", "prod", "--ref", bad, *lane, "--no-auto-rollback")
    check(code == 2 and w.head("prod") == bad and "DEPLOYED, BUT A SMOKE CHECK FAILED" in out,
          "exit 2 on production with --no-auto-rollback: the same screen text", out)
    back_on_m("from the failed release left running")
    code, out = run("--env", "prod", "--ref", w.M, *lane, MOCK_INSMOKE_EXIT="1")
    check(code == 2 and "DEPLOYED, BUT A SMOKE CHECK FAILED" in out and "ROLLING BACK" not in out,
          "exit 2 for a redeploy of the running commit that fails (nothing to go back to): the same screen text", out)
    back_on_m("its smoke passing again")

    code, out = run("--env", "prod", "--ref", bad, *lane)
    check(code == 3 and w.head("prod") == w.M, "exit 3: rolled back", out)

    # Row 4: the rollback's own start fails (its docker compose up).
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_UP_FAIL_RELEASE=w.M[:12])
    rec = w.record("prod")
    check(code == 4 and "BUT ITS SMOKE FAILED TOO" in out and "Its docker compose up failed (above)" in out
          and rec.get("commit") == w.M and rec.get("up") == "failed" and rec.get("smoke") == "fail",
          "exit 4 when the rollback's docker compose up fails: said, and recorded (up=failed, smoke=fail)",
          out + repr(rec))
    back_on_m("after the failed rollback")
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_LOCK_ON_STOP="1")
    (w.prod / ".git" / "index.lock").unlink(missing_ok=True)
    check(code == 4 and "AUTO-ROLLBACK FAILED" in out and "data: same" in out, "exit 4: AUTO-ROLLBACK FAILED, its data line", out)
    back_on_m("after AUTO-ROLLBACK FAILED")

    # Row 5: changed data; a container that won't stop; and "the banner says if something didn't start".
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_DATA_STEP_RELEASE=bad[:12])
    check(code == 5 and "keeps running (its api and bot started again)" in out, "exit 5: the release changed the data", out)
    fresh_prod(w)
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_DATA_STEP_RELEASE=bad[:12], MOCK_START_FAIL="1")
    check(code == 5 and w.head("prod") == bad and "STOPPED: carlink_api carlink_telegram_bot didn't start again. "
          "Start them by hand: docker start carlink_api carlink_telegram_bot; docker restart carlink_nginx" in out
          and "keeps running (its api and bot started again)" not in out,
          "exit 5 when the api and bot don't start again: the banner says so, and how to start them (runbook row 5)",
          out)
    fresh_prod(w)
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_STOP_FAIL="1")
    check(code == 5 and "couldn't be stopped" in out, "exit 5: a container that won't stop", out)
    back_on_m("after the container that wouldn't stop")
    fbad = commit_on(w, "qa/bad-step", w.M, {db_py: '_once("test_step_v1", step)\n', "BROKEN": "x\n", "README": "qa-f\n"})
    nbad = commit_on(w, "qa/bad-next", w.M, {db_py: '_once("test_step_v1", step)\n', "BROKEN": "x\n", "README": "qa-n\n"})
    run("--env", "prod", "--ref", fbad, *lane, MOCK_DATA_STEP_RELEASE=fbad[:12])
    code, past_out = run("--env", "prod", "--ref", nbad, *lane)
    check(code == 5 and "DOESN'T KNOW THE DATA" in past_out,
          "exit 5 when the last good release doesn't know the data a failed release left (the banner)", past_out)
    fresh_prod(w)

    # Row 129 / 130 / 143: killed between the stop of the failed release and the rollback's start.
    code, out = run("--env", "prod", "--ref", bad, *lane, MOCK_SIGNAL_ON_STOP="TERM")
    check(code == 143 and "runs again as it was" in out, "exit 143: killed after the stop, its api and bot started again", out)
    back_on_m("after the run that was killed")

    # A rollback BY HAND whose start is cut off after its stop (here: its checkout fails).
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", good, *lane)
    check(code == 0 and w.head("prod") == good, "(production on a later release)", out)
    code, cut_out = run("--env", "prod", "--ref", w.M, *lane, MOCK_LOCK_ON_STOP="1")
    calls = w.calls()
    (w.prod / ".git" / "index.lock").unlink(missing_ok=True)
    line = last_log_lines(w, 1)[0]
    cut_code = code
    check(code != 0 and w.head("prod") == good
          and f"THE RUN ENDED AFTER IT STOPPED THE API AND BOT OF {good[:12]}, BEFORE {w.M[:12]} STARTED" in cut_out
          and f"{good[:12]} runs again as it was" in cut_out and "Nothing was deployed" in cut_out
          and calls.index("docker stop carlink_api carlink_telegram_bot")
          < calls.index("docker start carlink_api carlink_telegram_bot") < calls.rindex("docker restart carlink_nginx")
          and "auto-rollback=interrupted kind=byhand" in line,
          "a rollback by hand cut off after its stop (a failed checkout): what ran starts again, nginx restarted,"
          " said loudly and logged", cut_out + calls + line)
    back_on_m("by hand, the checkout working again")

    # A rollback by hand refused after its stop, whose api and bot then don't start again.
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", bad, *lane, "--no-auto-rollback")
    check(code == 2 and w.head("prod") == bad, "(a failed release left running)", out)
    code, out = run("--env", "prod", "--ref", w.M, *lane, MOCK_MARK_ON_STOP="1", MOCK_START_FAIL="1")
    check(code == 1 and w.head("prod") == bad and "doesn't know: late_step_v1" in out
          and "STOPPED: carlink_api carlink_telegram_bot didn't start again. Start them by hand: "
              "docker start carlink_api carlink_telegram_bot; docker restart carlink_nginx" in out,
          "a rollback by hand refused after its stop, whose api and bot don't start again: said, and how", out)
    fresh_prod(w)

    # The table itself: every screen text a row quotes is printed by a run that ended with that row's code.
    rows = runbook_exit_rows()
    check(len(rows) >= 6 and all(quotes for _codes, quotes in rows), "the runbook's exit table is there (6 rows or more)",
          repr(rows))
    documented = {1}.union(*(codes for codes, _quotes in rows))
    for codes, quotes in rows:
        name = " / ".join(str(c) for c in sorted(codes))
        outs = [out for c in codes for out in seen.get(c, [])]
        if codes & {129, 130, 143}:
            banner_lines = sorted({ln.strip() for out in outs for ln in out.splitlines() if "THE RUN ENDED" in ln})
            known(any(shown(out, q) for out in outs for q in quotes), "QA-G11-6",
                  f"exit {name}: the screen shows the runbook's {quotes}", "deploy.sh prints: " + " | ".join(banner_lines))
            continue
        for q in quotes:
            check(any(shown(out, q) for out in outs), f"exit {name}: the screen shows `{q}`, as the runbook says",
                  f"{len(outs)} run(s) ended with it")
    row5 = [quotes for codes, quotes in rows if 5 in codes]
    banner = next((ln.strip() for ln in past_out.splitlines() if "DOESN'T KNOW THE DATA" in ln), "")
    known(bool(row5) and any(shown(past_out, q) for q in row5[0]), "QA-G11-8",
          "the runbook's exit-5 row names the banner a failed release past the last good one prints", banner)
    known(cut_code in documented, "QA-G11-7",
          f"a run cut off after its stop by a failed checkout ends with an exit the runbook lists ({cut_code})",
          f"the runbook lists {sorted(documented)}")


def shared_host_and_rehearsal(w: World) -> None:
    print("\n16. the shared VM: what deploy.sh prunes; --rehearse-rollback against production's behaviour (QA Q7)")
    # The plan's "prune note" (S3), QA-G11-9 (fixed): Solv and Xero share this Docker. A deploy prunes
    # nothing host-wide -- no image, builder or system prune, whatever the disk -- and from 70% it warns
    # (the owner decides about the shared build cache). Of the untagged images, it removes only those
    # that had this stack's own names before the run (MOCK_UNTAGGED: the run's --rebuild moved their
    # tag away), by id. Review L2: the docker shim stops listing them once the build has run, so only
    # ids taken BEFORE the build find them. Review L1: production's project is "infra", a name any app
    # may have, so there only carlink-* names count: another app's untagged infra-api image is kept,
    # never even looked at.
    store = w.tmp / "images.txt"
    others = ["solv-web:latest", "solv-api:2.0", "xero-app:latest", "infra-solv:latest"]
    fresh_prod(w)
    for env_name, extra, names, mine, theirs in (
            ("staging", [], ("carlink_staging", "carlink-staging"), "carlink-staging-api:latest", others),
            ("prod", ["--fast-lane", "test", "--no-backup"], ("carlink",), "carlink-api:latest",
             [*others, "infra-api:latest", "infra-dashboard:latest"])):
        ours = re.compile(rf"\s(id:)?({'|'.join(map(re.escape, names))})-(api|telegram-bot|dashboard|parts-worker)"
                          rf"(:\S+)?$")
        for pct in ("50", "75"):
            have = store.read_text(encoding="utf-8").split() if store.exists() else []
            store.write_text("".join(f"{i}\n" for i in dict.fromkeys(have + theirs + [mine])), encoding="utf-8",
                             newline="\n")
            code, out = w.run("deploy.sh", "--env", env_name, "--ref", w.M, "--rebuild", *extra, MOCK_DISK_PCT=pct,
                              MOCK_UNTAGGED=" ".join(f"id:{i}" for i in [mine, *theirs]))
            lines = w.calls().splitlines()
            label = f"{env_name}, the disk at {pct}%"
            prunes = [ln for ln in lines if ln.startswith("docker ") and ("prune" in ln or ln.startswith("docker builder"))]
            check(code == 0 and not prunes, f"{label}: no prune of any kind (image, builder, system): nothing host-wide",
                  "\n".join(prunes) + "\n" + out)
            touched = [ln for ln in lines if re.match(r"docker image (ls|inspect|rm) ", ln)]
            check(touched and all(ours.search(ln) for ln in touched),
                  f"{label}: every image it lists, inspects or removes has {' / '.join(names)}'s own names",
                  "\n".join(ln for ln in touched if not ours.search(ln)))
            check(f"docker image rm id:{mine}" in lines and mine not in images(w)
                  and lines.index(f"docker image rm id:{mine}")
                  > max((i for i, ln in enumerate(lines) if re.match(r"docker compose .* build( |$)", ln)),
                        default=len(lines)),
                  f"{label}: its own image the --rebuild left with no tag ({mine}'s old one) is removed, by id",
                  "\n".join(touched))
            if env_name == "prod":
                check(all(t in images(w) for t in theirs) and not any("infra-" in ln for ln in touched),
                      f"{label}: another app's untagged infra-api / infra-dashboard (no carlink-* name on them) "
                      "kept, never even listed (review L1)", "\n".join(touched) + "\n" + repr(sorted(images(w))))
            check(all(o in images(w) for o in others)
                  and not any(ln.startswith("docker ") and ("solv-" in ln or "xero-" in ln) for ln in lines),
                  f"{label}: Solv's and Xero's images untouched, never even looked at", repr(sorted(images(w))))
            if pct == "75":
                check("WARNING: disk at 75%: the Docker build cache is NOT pruned" in out
                      and "the owner decides whether to clear it" in out,
                      f"{label}: a WARNING with the disk's percentage: the shared build cache is the owner's call", out)
            else:
                check("build cache" not in out, f"{label}: no word about the build cache", out)

    sdir = w.tmp / "qa_staging_bot_data"
    staging_db(w, sdir)
    env = {"MOCK_STAGING_VOL_DIR": str(sdir)}
    good = commit_on(w, "qa/good-rehearsal", w.M, {"README": "qa-good-rehearsal\n"})
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", **env)
    check(code == 0 and w.head("staging") == w.M, "(staging on M, rehearsing)", out)
    # Production: ERROR lines alone -> exit 2, not rolled back (section 13). A rehearsal "does what
    # production does" (runbook section 3).
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", good, "--rehearse-rollback", **env,
                      MOCK_LOGS="ERROR:app.api.main:a made-up error line")
    known(code == 2 and "ROLLING BACK" not in out, "QA-G11-11",
          "a rehearsal with ERROR lines in the logs only warns, as production does (exit 2, not rolled back)",
          f"exit {code}; " + " | ".join(ln.strip() for ln in out.splitlines() if "ROLL" in ln)[:600])
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", good, "--rehearse-rollback", **env)
    hint = [ln for ln in out.splitlines() if "roll back the code:" in ln]
    check(code == 0 and w.head("staging") == good and hint, "(a passing rehearsal deploy prints the rollback command)", out)
    known(bool(hint) and "--rehearse-rollback" in hint[-1], "QA-G11-10",
          "its rollback command keeps --rehearse-rollback, as the rehearsal's other commands do", " ".join(hint))
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", w.M, "--rehearse-rollback", **env)
    check(code == 0 and w.head("staging") == w.M, "(staging back on M)", out)
    staging_db(w, sdir)


def cert_and_nightly(w: World) -> None:
    print("\n17. the smoke's warnings that are never the release's: the certificate's end date (QA-G11-14) and the"
          " nightly backup's age (QA-G10-3)")
    lane = ["--fast-lane", "test", "--no-backup"]
    prod_name, staging_name = "carlink.34-16-92-98.sslip.io", "carlink-staging.34-16-92-98.sslip.io"
    outs: list[str] = []
    calls_seen: list[str] = []

    def run(*args, **mock) -> tuple[int, str]:
        code, out = w.run("deploy.sh", *args, **mock)
        outs.append(out)
        calls_seen.append(w.calls())
        return code, out

    fresh_prod(w)
    w.set_nightly(1)
    # 60 days left, certbot.timer active, a nightly copy an hour old: all ok.
    code, out = run("--env", "prod", "--smoke-only")
    calls = w.calls()
    check(code == 0 and f"ok    {prod_name}'s certificate: 60 days left (until " in out
          and "ok    a certbot timer is active" in out and "ok    the newest nightly backup copy is 1 hour(s) old" in out,
          "production: 60 days left, a timer, a nightly copy an hour old -- ok, exit 0", out)
    check(f"openssl s_client -connect 127.0.0.1:443 -servername {prod_name}" in calls
          and "openssl x509 -noout -enddate" in calls and f"openssl x509 -noout -checkhost {prod_name}" in calls
          and "systemctl is-active --quiet certbot.timer" in calls,
          "... a read-only TLS handshake to the host's 127.0.0.1:443 with production's own name, its end date and"
          " whether it is for that name read from it; systemctl is-active", calls)
    check(f"sudo -n ls -1 {w.nightly.as_posix()}" in calls, "... the nightly pool listed with sudo -n (read-only)", calls)
    code, out = run("--env", "staging", "--smoke-only")
    calls = w.calls()
    check(code == 0 and f"ok    {staging_name}'s certificate: 60 days left" in out
          and f"-servername {staging_name}" in calls and "nightly" not in out and "sudo" not in calls,
          "staging: its own certificate's name; no nightly check and no sudo (staging has no backups)", out + calls)

    # Under 21 days (certbot renews at 30): production WARN, exit 2 -- a deploy is NOT rolled back.
    good = commit_on(w, "qa/cert-good", w.M, {"README": "qa-cert-good\n"})
    code, out = run("--env", "prod", "--ref", good, *lane, MOCK_CERT_DAYS="20")
    check(code == 2 and w.head("prod") == good and "ROLLING BACK" not in out
          and f"WARN  {prod_name}'s certificate ends in 20 day(s) (" in out and "the owner" in out
          and "DEPLOYED: every hard check passed, but there are WARNINGS" in out
          and "never go back for them" in out and w.record("prod").get("smoke") == "logs",
          "production, 20 days left: WARN, exit 2, deployed and NOT rolled back (smoke=logs)", out)
    code, out = run("--env", "prod", "--ref", w.M, *lane)
    check(code == 0 and w.head("prod") == w.M, "(production back on M)", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_DAYS="20")
    check(code == 2 and "smoke: PASS, BUT 1 WARNING(S)" in out, "--smoke-only on production, 20 days: exit 2", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_DAYS="3")
    check(code == 2 and "ends in 3 day(s) -- RENEW NOW" in out, "3 days left: RENEW NOW", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_DAYS="-3")
    check(code == 2 and "has ENDED -- RENEW NOW" in out, "a certificate that has ended: said so", out)
    # Review L3: "ENDED" on the seconds -- the days are cut toward 0, so 2 hours ago is "0 days".
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_END="2 hours ago")
    check(code == 2 and f"WARN  {prod_name}'s certificate has ENDED -- RENEW NOW (" in out and "0 day(s)" not in out,
          "a certificate that ended 2 hours ago: has ENDED, not 'ends in 0 day(s)' (review L3)", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_END="2 hours ago", CARLINK_CERT_WARN_DAYS="0")
    check(code == 2 and "has ENDED -- RENEW NOW" in out and f"{prod_name}'s certificate: " not in out,
          "... still a WARN with CARLINK_CERT_WARN_DAYS=0 (never '0 days left')", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_END="2 hours")
    check(code == 2 and "ends in 0 day(s) -- RENEW NOW" in out and "ENDED" not in out,
          "... and one that ends in 2 hours: ends in 0 day(s) -- RENEW NOW", out)
    # Review L4: for the stack's own name (nginx with no site for it answers with its default site's
    # certificate: another app's).
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_HOST="another-app.example")
    calls = w.calls()
    check(code == 2 and f"WARN  the certificate 127.0.0.1:443 serves for {prod_name} is NOT for {prod_name}" in out
          and f"{prod_name}'s certificate: " not in out and f"openssl x509 -noout -checkhost {prod_name}" in calls,
          "production, the certificate served is another name's: WARN, exit 2, its date not taken as ours (review L4)",
          out + calls)
    code, out = run("--env", "staging", "--smoke-only", MOCK_CERT_HOST=prod_name)
    check(code == 0 and f"WARNING: the certificate 127.0.0.1:443 serves for {staging_name} is NOT for {staging_name}"
          in out and "smoke: PASS" in out,
          "staging, production's certificate served for staging's name: a warning only, exit 0", out)
    code, out = run("--env", "prod", "--smoke-only", CARLINK_CERT_WARN_DAYS="90")
    check(code == 2 and "ends in 60 day(s)" in out, "CARLINK_CERT_WARN_DAYS=90: 60 days left is a WARN", out)
    code, out = run("--env", "prod", "--smoke-only", CARLINK_CERT_WARN_DAYS="soon")
    check(code == 1 and "CARLINK_CERT_WARN_DAYS must be a number of days" in out, "CARLINK_CERT_WARN_DAYS=soon: refused", out)
    # Can't be read, or no timer: production WARN.
    code, out = run("--env", "prod", "--smoke-only", MOCK_CERT_DAYS="none")
    check(code == 2 and f"WARN  couldn't read {prod_name}'s certificate on 127.0.0.1:443" in out,
          "production, the certificate can't be read: WARN, exit 2", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_TIMERS="")
    check(code == 2 and "WARN  no active certbot timer" in out and "certificate: 60 days left" in out,
          "production, no certbot timer active: WARN, exit 2", out)
    code, out = run("--env", "prod", "--smoke-only", MOCK_TIMERS="snap.certbot.renew.timer")
    check(code == 0 and "a certbot timer is active" in out, "... the snap one counts too", out)
    # Staging: a warning only, never a FAIL (a certificate never blocks a release).
    code, out = run("--env", "staging", "--ref", w.M, MOCK_CERT_DAYS="20")
    check(code == 0 and f"WARNING: {staging_name}'s certificate ends in 20 day(s)" in out and "smoke: PASS" in out
          and w.record("staging").get("smoke") == "pass",
          "staging, 20 days left: a warning, smoke PASS, exit 0, recorded as pass (the tree check reads it)", out)
    code, out = run("--env", "staging", "--smoke-only", MOCK_CERT_DAYS="none", MOCK_TIMERS="")
    check(code == 0 and "WARNING: couldn't read" in out and "WARNING: no active certbot timer" in out
          and "smoke: PASS" in out, "staging, the certificate unreadable and no timer: warnings only, exit 0", out)

    # QA-G10-3: the newest NIGHTLY copy, by the time in its name.
    w.set_nightly(30)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 2 and "WARN  the newest nightly backup copy is 30 hours old" in out and "19:30 UTC" in out,
          "production, the newest nightly copy 30 hours old: WARN, exit 2", out)
    # The deploy's own pre-deploy copy refreshes .last_backup; that must not hide a dead cron line.
    (w.vol / ".last_predeploy").unlink(missing_ok=True)
    code, out = run("--env", "prod", "--ref", good, "--fast-lane", "test")
    check(code == 2 and "backup made:" in out and "WARN  the newest nightly backup copy is 30 hours old" in out
          and "ROLLING BACK" not in out and w.head("prod") == good,
          "... a deploy's own pre-deploy backup (a fresh .last_backup) doesn't hide it: WARN, exit 2, not rolled back", out)
    code, out = run("--env", "prod", "--ref", w.M, *lane)
    check(code == 2 and w.head("prod") == w.M, "(production back on M)", out)
    w.set_nightly(30, 2)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 0 and "the newest nightly backup copy is 2 hour(s) old" in out, "the newest copy is the one dated", out)
    # Review L5: a newest name that isn't a real date (month 13) doesn't hide the good copies older than it ...
    bad_name = "carlink-nightly-20261399-000000.db"
    w.set_nightly(30, 2, bad_name)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 0 and "the newest nightly backup copy is 2 hour(s) old" in out and bad_name not in out,
          "a newest name that isn't a real date is passed over: the good copy older than it counts (review L5)", out)
    # ... and a copy dated over an hour in the future is a WARN, not "0 hour(s) old".
    w.set_nightly(30, -5)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 2 and "WARN  the newest nightly backup copy is dated " in out and "hour(s) in the FUTURE" in out
          and "0 hour(s) old" not in out,
          "production, the newest nightly copy dated 5 hours ahead: WARN, exit 2 (review L5)", out)
    w.set_nightly(30, -0.5)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 0 and "the newest nightly backup copy is 0 hour(s) old" in out,
          "... half an hour ahead (within an hour: a clock a little off) is still ok", out)
    w.set_nightly(bad_name)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 2 and f"WARN  no nightly backup copy in {w.nightly.as_posix()}" in out,
          "only a name that isn't a real date: no nightly copy, WARN, exit 2", out)
    w.set_nightly()
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 2 and f"WARN  no nightly backup copy in {w.nightly.as_posix()}" in out,
          "no nightly copy at all: WARN, exit 2", out)
    w.set_nightly(1)
    code, out = run("--env", "prod", "--smoke-only")
    check(code == 0, "(a fresh nightly copy again: exit 0)", out)

    # Never certbot (not even --dry-run), never the host nginx, nothing under /etc/letsencrypt, never the
    # crontab or backup.sh from a check; only names and dates shown, never the certificate itself.
    bad = [ln for ln in "\n".join(calls_seen).splitlines()
           if re.match(r"(certbot|crontab|nginx|service|systemctl (?!is-active --quiet ))", ln) or "letsencrypt" in ln
           or re.match(r"sudo (?!-n ls -1 \S+$|bash \S+/backup\.sh --kind predeploy$|cat |test |install |python3 -c )", ln)
           or (ln.startswith("openssl ") and not re.fullmatch(
               r"openssl (s_client -connect 127\.0\.0\.1:443 -servername \S+|x509 -noout -(enddate|checkhost \S+))",
               ln))]
    check(not bad, "never certbot, the host nginx, /etc/letsencrypt or the crontab; openssl only reads; sudo as before",
          "\n".join(bad))
    every = "\n".join(outs)
    check("BEGIN CERTIFICATE" not in every and "MIIB" not in every and "letsencrypt" not in every,
          "the certificate itself is never shown", every[-1500:])


def non_root_deploys(_w: World) -> None:
    print("\n18. the api and bot as the carlink user (S-M7, QA-G13-10): the ownership step, the switch, the guards")
    w = World()  # its own world: the deploys below change the staging clone and its .env
    users = w.tmp / "users"
    step = "run --rm --no-deps -T --user root api python -m app.ops.storage_owner"
    up = " up -d --no-build"
    base_env = (w.staging / "infra" / ".env").read_text(encoding="utf-8")

    def staging_api_user() -> str:
        f = users / "carlink_staging_api"
        return f.read_text(encoding="utf-8").strip() if f.exists() else "(not started)"

    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users))
    calls = w.calls()
    check(code == 0 and "smoke: PASS" in out and step not in calls and staging_api_user() == "root",
          "switch off (no CARLINK_RUN_AS): no ownership step; the api runs as root, as before", out)
    check("ok    carlink_staging_api runs as root" in out, "... the smoke says who it runs as", out)

    w.write_env("staging", base_env + "CARLINK_RUN_AS=carlink\n")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users))
    calls = w.calls()
    check(code == 0 and "smoke: PASS" in out and staging_api_user() == "carlink",
          "CARLINK_RUN_AS=carlink: deployed, smoke PASS, the api runs as carlink", out)
    check(calls.count(step) == 2 and calls.index(step) < calls.index(up) < calls.rindex(step),
          "the ownership step as root in a one-off api container: before the up, and again after it", calls)
    check("ok    carlink_staging_api runs as carlink" in out, "... the smoke checks who runs", out)
    check("> CARLINK_RUN_AS=carlink" in out, "... and the flags list (gate D) shows the switch", out)

    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users), MOCK_RUN_EXIT="2")
    calls = w.calls()
    check(calls.count(step) == 1 and up in calls and staging_api_user() == "root"
          and "STARTING THE API AND BOT AS ROOT" in out,
          "the step fails: the api and bot start as ROOT, as before (not as a user that can't write its data)", out)
    check(code == 2 and "started as ROOT, not carlink" in out and "FAIL" in out,
          "... and staging's smoke FAILS on it (exit 2): someone looks", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_USERS_DIR=str(users))
    check(code == 1 and "carlink_staging_api runs as 'root', not 'carlink'" in out,
          "--smoke-only then: the api runs as root while infra/.env says carlink -- FAIL, says how to fix", out)

    w.write_env("staging", base_env + "CARLINK_RUN_AS=nobody\n")
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users))
    check(code == 1 and "CARLINK_RUN_AS must be root or carlink" in out and up not in w.calls(),
          "CARLINK_RUN_AS=nobody: refused before anything starts (one fixed user in both stacks)", out)

    w.write_env("staging", base_env + "CARLINK_RUN_AS=carlink\n")
    code, out = w.run("compose.sh", "staging", "up", "-d", MOCK_USERS_DIR=str(users))
    calls = w.calls()
    check(code == 0 and calls.count(step) == 2 and calls.index(step) < calls.index(" up -d") < calls.rindex(step),
          "compose.sh staging up -d with the switch on: the step before and after the up", calls)
    code, out = w.run("compose.sh", "staging", "up", "-d", MOCK_USERS_DIR=str(users), MOCK_RUN_EXIT="2")
    calls = w.calls()
    check(code == 0 and "STARTING THE API AND BOT AS ROOT" in out and " up -d" in calls and calls.count(step) == 1
          and staging_api_user() == "root",
          "... the step fails: the api and bot start as ROOT, as a deploy does (review L3), no second pass", out)
    code, out = w.run("compose.sh", "staging", "up", "-d", "nginx", MOCK_USERS_DIR=str(users))
    check(code == 0 and step not in w.calls() and " up -d nginx" in w.calls(),
          "compose.sh up -d nginx: no step (neither the api nor the bot is started; review L3)", w.calls())
    code, out = w.run("compose.sh", "staging", "up", "-d", "-t", "10", MOCK_USERS_DIR=str(users))
    check(code == 0 and w.calls().count(step) == 2,
          "compose.sh up -d -t 10 (a word it can't place): the step runs, to be safe", w.calls())
    code, out = w.run("compose.sh", "staging", "restart", "api", MOCK_USERS_DIR=str(users))
    check(code == 0 and step not in w.calls(), "compose.sh restart: no step (a restart keeps each container's user)")

    # Review M3: the shared folder didn't look like one -- left alone (the step's exit 3): not a failure.
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users), MOCK_RUN_EXIT="3")
    check(code == 0 and "LEFT ALONE" in out and "STARTING THE API AND BOT AS ROOT" not in out
          and staging_api_user() == "carlink" and w.calls().count(step) == 2,
          "the step left the shared folder alone (exit 3): a warning, the api and bot still run as carlink "
          "(what is in a folder both stacks write never sends a stack back to root)", out)

    # Review M2: the OTHER stack's api runs code from before the switch -> this one stays root.
    old_code = w.tmp / "old-code"
    (old_code / "ops").mkdir(parents=True, exist_ok=True)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", MOCK_USERS_DIR=str(users),
                      MOCK_CODE_SRC_carlink_api=str(old_code))
    check("carlink_api runs code from before the non-root switch" in out and "STARTING THE API AND BOT AS ROOT" in out
          and step not in w.calls() and staging_api_user() == "root" and code == 2,
          "staging switched on while production's api runs code from before the switch: staging starts as ROOT "
          "(the step isn't run), and its smoke FAILS on it", out)
    w.write_env("prod", "CARLINK_RUN_AS=carlink\n")
    code, out = w.run("compose.sh", "prod", "up", "-d", MOCK_USERS_DIR=str(users),
                      MOCK_CODE_SRC_carlink_staging_api=str(old_code))
    prod_user = (users / "carlink_api").read_text(encoding="utf-8").strip() if (users / "carlink_api").exists() else ""
    check(code == 0 and "carlink_staging_api runs code from before the non-root switch" in out
          and "STARTING THE API AND BOT AS ROOT" in out and step not in w.calls() and prod_user == "root",
          "production switched on (compose.sh prod up) while staging's api runs code from before the switch: "
          "production starts as ROOT, the step isn't run", out)
    code, out = w.run("compose.sh", "prod", "up", "-d", MOCK_USERS_DIR=str(users))
    prod_user = (users / "carlink_api").read_text(encoding="utf-8").strip() if (users / "carlink_api").exists() else ""
    check(code == 0 and "is not production's shared AI folder" in out and step not in w.calls() and prod_user == "root",
          "production with CARLINK_AI_SHARED_DIR not /opt/carlink-ai-shared: the step refused (review M3), ROOT", out)
    w.write_env("prod", "")

    # Review M1: the in-container smoke's shared-folder WARN (exit 4): a FAIL on staging.
    code, out = w.run("deploy.sh", "--env", "staging", "--smoke-only", MOCK_USERS_DIR=str(users), MOCK_INSMOKE_EXIT="4",
                      MOCK_INSMOKE_OUT="smoke: WARN  shared AI folder: this user can't read and write day there")
    check(code == 1 and "can't use all of the shared AI folder" in out and "FAIL" in out,
          "staging: the shared AI folder not fully usable (smoke exit 4) FAILS (its AI waits)", out)

    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", "--dry-run")
    check(code == 0 and "python -m app.ops.storage_owner as root in a one-off api container" in out
          and "now: carlink" in out, "--dry-run says the step comes, and what infra/.env says now", out)

    # A release from before the switch (no app/ops/storage_owner.py).
    old = commit_on(w, "fix/before-s-m7", w.B, remove=["apps/bot-service/app/ops/storage_owner.py"])
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "fix/before-s-m7", "--dry-run",
                      MOCK_CONFIG_USER_carlink_api="carlink")
    check(code == 1 and "production runs as the carlink user" in out and " build" not in w.calls(),
          "staging, a release from before the switch while production runs as carlink: refused (its 0600 shared "
          "files would stop production counting with staging)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "fix/before-s-m7", "--dry-run")
    check(code == 0 and "production runs as the carlink user" not in out,
          "... while production runs as root: allowed", out)
    w.write_env("prod", "")
    code, out = w.run("deploy.sh", "--env", "prod", "--ref", "fix/before-s-m7", "--fast-lane", "test", "--dry-run",
                      MOCK_CONFIG_USER_carlink_staging_api="carlink")
    check(code == 0 and "staging runs as the carlink user" in out and "staging's AI calls will be refused" in out,
          "production, a release from before the switch while staging runs as carlink: a warning (staging's AI "
          "waits; production's is not affected)", out)
    check(old != w.B, "(the release from before the switch is its own commit)")
    w.write_env("prod", "")

    # Review M2: a rehearsal's rollback target, and a by-hand up of an old checkout, guarded too.
    w.write_env("staging", base_env)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "fix/before-s-m7", MOCK_USERS_DIR=str(users))
    check(code == 0 and w.record("staging").get("commit") == old and w.record("staging").get("smoke") == "pass",
          "(staging runs the release from before the switch, as root, smoke pass)", out)
    code, out = w.run("deploy.sh", "--env", "staging", "--ref", "feat/x", "--rehearse-rollback", "--dry-run",
                      MOCK_CONFIG_USER_carlink_api="carlink")
    check(code == 1 and "the release a failed smoke would roll back to" in out and " build" not in w.calls(),
          "a staging rehearsal whose rollback would go to a release from before the switch, while production runs "
          "as carlink: refused before any change", out)
    (users / "carlink_api").write_text("carlink", encoding="utf-8")  # production runs as carlink
    code, out = w.run("compose.sh", "staging", "up", "-d", MOCK_USERS_DIR=str(users))
    check(code == 1 and "the checkout in" in out and "from before the non-root switch" in out
          and " up -d" not in w.calls(),
          "compose.sh staging up of a checkout from before the switch while production runs as carlink: refused", out)
    w.write_env("staging", base_env)


def static_checks() -> None:
    print("\n0. bash -n, shellcheck")
    for name in ("deploy.sh", "compose.sh", "migration_check.sh", "backup.sh", "restore.sh", "restore_test.sh"):
        path = REPO / "infra" / name
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        r = subprocess.run([BASH, "-n"], input=text, capture_output=True, text=True)
        check(r.returncode == 0, f"bash -n {name}", r.stderr)
        if shutil.which("shellcheck"):
            r = subprocess.run(["shellcheck", "-S", "error", "-s", "bash", "-"], input=text, capture_output=True, text=True)
            check(r.returncode == 0, f"shellcheck -S error {name}", r.stdout)
    if not shutil.which("shellcheck"):
        print("    skip shellcheck (not installed here; CI's ubuntu runner has it)")


def find_bash() -> str:
    override = os.environ.get("CARLINK_TEST_BASH")
    if override:
        return override
    if sys.platform == "win32":
        for candidate in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe"):
            if Path(candidate).exists():
                return candidate
    return shutil.which("bash") or "bash"


BASH = find_bash()


def main() -> int:
    static_checks()
    w = World()
    for section in (options, staging_refusals, staging_deploy, staging_test_bot, deploy_profile, prod_checks, prod_deploy,
                    smoke_failures, compose_wrapper, env_parsing, bench_lane, release_images, health_and_inner_smoke,
                    failed_start_records, data_compare, auto_rollback, rollback_safety, going_back, fittings_used, rehearsal,
                    first_deploy_rollback, runbook_exits, shared_host_and_rehearsal, cert_and_nightly,
                    non_root_deploys):
        try:
            section(w)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    # Every KNOWN finding must still be looked at by a check (none left behind by a section that changed).
    for finding in sorted(set(KNOWN) - set(KNOWN_SEEN) - set(KNOWN_FIXED)):
        FAILURES.append(f"{finding} is in KNOWN but no check looked at it")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(set(KNOWN_SEEN))} known finding(s) still open"
          + (f" ({', '.join(sorted(set(KNOWN_SEEN)))})" if KNOWN_SEEN else ""))
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
