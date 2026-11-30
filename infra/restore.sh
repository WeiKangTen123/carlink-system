#!/bin/bash
# ==============================================================================
# CARLINK RESTORE -- put a database copy back into one stack. Run as user
# weika (never root: sudo is used for the root-only files), from any clone:
#
#   bash infra/restore.sh --env staging --snapshot                   # a checked copy of staging's database, now
#   bash infra/restore.sh --env staging --from <copy.db>             # staging's database = that copy
#   bash infra/restore.sh --env prod --from <copy.db> --yes-really   # PRODUCTION's database = that copy
#
# When and how, in plain words: infra/RUNBOOK-rollback-restore.md.
#
#   1. Before anything changes: the copy is read (never changed) into a
#      private work folder, with its -wal if one sits next to it; there it
#      must pass PRAGMA integrity_check and have Carlink's reports table.
#      Whose copy it is comes from INSIDE it first: the stack the api marks
#      in its database (app_settings "ops:origin", written once, else
#      "ops:stack"; app/ops/stack.py), then its name and folder. Staging refuses
#      production's copies (staging never holds real data: owner's rule,
#      PDPA) and any copy it can't place unless it is in staging's own
#      folder; production refuses staging's. Never a file inside a Docker
#      volume (a live stack's files). Production needs --yes-really.
#   2. Takes the deploy lock (no deploy meanwhile), then stops the stack's
#      api and Telegram bot (the two that open the database).
#   3. A safety copy of the database as it is now (SQLite online backup,
#      what is in its -wal included): production
#      /root/.carlink-backup/local/v2/prerestore/carlink-prerestore-<UTC>.db, staging
#      /root/.carlink-backup/staging/carlink-staging-prerestore-<UTC>.db
#      (never deleted by backup.sh). If the current database is too damaged
#      to read, its raw files are kept instead (<that name>.raw/).
#   4. The restore: SQLite's online backup API writes the copy into the
#      stack's carlink.db (all or nothing; SQLite handles the WAL, which is
#      then checkpointed and truncated). If the current file is too damaged
#      for that, the copy replaces it: its -wal and -shm removed first, then
#      an atomic rename. A busy ("locked") database is not damaged: then it
#      stops, nothing restored (something still has it open). The file keeps its owner and mode. Then
#      integrity_check must say ok and the case count must be the copy's.
#   5. Starts what it stopped (also after a failure), restarts nginx (the
#      containers may have new addresses), and runs
#      deploy.sh --env <env> --smoke-only --since <the restart>.
#   6. A line in ~/carlink-deploy.log and <clone>/.restored.
#
# The undo of a restore is a restore from the safety copy (its name is
# printed). Run it inside tmux: if it is killed hard after the stop, start
# them again by hand (the runbook): docker start <name>_api
# <name>_telegram_bot; docker restart <name>_nginx. Everything written to the database after the copy was made is
# lost: for production that is the owner's call.
#
# exit: 0 restored, smoke PASS -- or PASS with warnings (log lines), said
# loudly -- (or --snapshot made); 1 refused, or failed
# (read the message: nothing restored unless it says so); 2 restored, but the
# smoke failed.
#
# Settings for odd setups and the tests (infra/tests/test_backup_restore.py):
# CARLINK_PROD_DIR, CARLINK_STAGING_DIR, CARLINK_DEPLOY_LOG,
# CARLINK_BACKUP_HOME (/root/.carlink-backup).
# ==============================================================================
set -euo pipefail

PROD_DIR=${CARLINK_PROD_DIR:-/opt/carlink-system}
STAGING_DIR=${CARLINK_STAGING_DIR:-/opt/carlink-staging}
DEPLOY_LOG=${CARLINK_DEPLOY_LOG:-$HOME/carlink-deploy.log}
BACKUP_HOME=${CARLINK_BACKUP_HOME:-/root/.carlink-backup}
HERE=$(cd "$(dirname "$0")" && pwd)

say() { printf 'restore: %s\n' "$*"; }
warn() { printf 'restore: WARNING: %s\n' "$*" >&2; }
die() { printf 'restore: REFUSED: %s\n' "$*" >&2; exit 1; }
now_utc() { date -u +%Y-%m-%dT%H:%M:%SZ; }

usage() {
    sed -n '3,9p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 1
}

ENV_NAME=
FROM=
SNAPSHOT=0
YES=0
[ "$#" -gt 0 ] || usage
while [ "$#" -gt 0 ]; do
    case "$1" in
        --env) [ "$#" -ge 2 ] || die "--env needs prod or staging"; ENV_NAME=$2; shift 2 ;;
        --env=*) ENV_NAME=${1#--env=}; shift ;;
        --from) [ "$#" -ge 2 ] || die "--from needs the copy's path"; FROM=$2; shift 2 ;;
        --from=*) FROM=${1#--from=}; shift ;;
        --snapshot) SNAPSHOT=1; shift ;;
        --yes-really) YES=1; shift ;;
        -h | --help) usage ;;
        *) die "unknown option: $1 (see: bash infra/restore.sh --help)" ;;
    esac
done

case "$ENV_NAME" in
    prod)
        DIR=$PROD_DIR; NAME=carlink; PROJECT=infra; VOLUME=infra_bot_data
        OTHER_VOLUME=carlink-staging_bot_data
        SAFE_DIR="$BACKUP_HOME/local/v2/prerestore"; SAFE_PREFIX=carlink-prerestore ;;
    staging)
        DIR=$STAGING_DIR; NAME=carlink_staging; PROJECT=carlink-staging; VOLUME=carlink-staging_bot_data
        OTHER_VOLUME=infra_bot_data
        SAFE_DIR="$BACKUP_HOME/staging"; SAFE_PREFIX=carlink-staging-prerestore ;;
    "") die "--env prod|staging is required" ;;
    *) die "--env must be prod or staging, not '$ENV_NAME'" ;;
esac
if [ "$SNAPSHOT" = 1 ]; then
    [ -z "$FROM" ] || die "--snapshot or --from, not both"
    [ "$ENV_NAME" = staging ] || die "production's copies are made by backup.sh: sudo bash infra/backup.sh"
else
    [ -n "$FROM" ] || die "--from <copy.db> is required (or --snapshot, for staging)"
    if [ "$ENV_NAME" = prod ] && [ "$YES" != 1 ]; then
        die "this replaces PRODUCTION's database with $FROM: everything written since that copy is lost (the owner's call). Run again with --yes-really"
    fi
fi

[ "$(id -u)" != 0 ] || die "run as user weika, not root (sudo is used for the root-only files)"
for tool in docker sudo python3 flock; do
    command -v "$tool" >/dev/null 2>&1 || die "$tool is not installed"
done
[ -d "$DIR/.git" ] || die "no git clone at $DIR"

# The same lock as deploy.sh: no deploy, and no second restore, meanwhile.
exec 9>"$HOME/.carlink-deploy.lock"
flock -n 9 || die "a deploy.sh or restore.sh is running"

# The stack's data volume, and only that stack's.
VOL=$(docker volume inspect "$VOLUME" --format '{{.Mountpoint}}' 2>/dev/null) || die "docker volume $VOLUME not found"
owner=$(docker volume inspect "$VOLUME" --format '{{ index .Labels "com.docker.compose.project" }}' 2>/dev/null || true)
if [ -n "$owner" ] && [ "$owner" != "<no value>" ] && [ "$owner" != "$PROJECT" ]; then
    die "volume $VOLUME belongs to compose project '$owner', not $ENV_NAME's '$PROJECT'"
fi
DB="$VOL/carlink.db"
TS=$(date -u +%Y%m%d-%H%M%S)
[[ "$TS" =~ ^[0-9]{8}-[0-9]{6}$ ]] || die "date gave '$TS', not a UTC timestamp"
AT="${TS:0:4}-${TS:4:2}-${TS:6:2}T${TS:9:2}:${TS:11:2}:${TS:13:2}Z"
BY=${USER:-$(id -un)}

# The file work, as root, in one Python program (the host's python3 and its
# sqlite3, as backup.sh). Commands: snapshot, verify, swap, cleanup.
read -r -d '' DBTOOL <<'PY' || true
import os, shutil, sqlite3, stat, sys, tempfile

def fail(msg):
    print(f"restore: {msg}", file=sys.stderr)
    sys.exit(1)

def checked(path):
    """(integrity, reports) of a database file."""
    con = sqlite3.connect(path, timeout=10)
    try:
        rows = con.execute("pragma integrity_check").fetchall()
        integrity = "ok" if rows == [("ok",)] else "; ".join(str(r[0]) for r in rows[:3])
        has = con.execute("select 1 from sqlite_master where type = 'table' and name = 'reports'").fetchone()
        reports = con.execute("select count(*) from reports").fetchone()[0] if has else None
        return integrity, reports
    finally:
        con.close()

def online_copy(src, dst):
    s = sqlite3.connect(src, timeout=10)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    os.chmod(dst, 0o600)

cmd = sys.argv[1]
if cmd == "snapshot":
    live, folder, name = sys.argv[2:5]
    if not os.path.isfile(live):
        fail(f"no database at {live}")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    out = os.path.join(folder, name)
    if os.path.exists(out):
        fail(f"{out} already exists")
    online_copy(live, out)
    integrity, reports = checked(out)
    if integrity != "ok":
        os.remove(out)
        fail(f"the copy's integrity_check says: {integrity}")
    print(f"copy={out}")
    print(f"reports={reports}")
elif cmd == "verify":
    given, live, other, home = sys.argv[2:6]
    src = os.path.realpath(given)
    if not os.path.isfile(src):
        fail(f"no such file: {given}")
    if os.path.exists(live) and os.path.samefile(src, live):
        fail("that is the live database itself")
    work = tempfile.mkdtemp(prefix="carlink-restore-")  # 0700
    try:
        copy = os.path.join(work, "restore.db")
        shutil.copyfile(src, copy)
        if os.path.isfile(src + "-wal") and os.path.getsize(src + "-wal") > 0:
            # A copy taken with its WAL beside it: SQLite applies it here.
            shutil.copyfile(src + "-wal", copy + "-wal")
        con = sqlite3.connect(copy)
        try:
            con.execute("pragma wal_checkpoint(TRUNCATE)")
        except sqlite3.DatabaseError as exc:
            fail(f"{given} is not a SQLite database ({exc})")
        finally:
            con.close()
        try:
            integrity, reports = checked(copy)
        except sqlite3.DatabaseError as exc:
            fail(f"{given} can't be read as a database ({exc})")
        if integrity != "ok":
            fail(f"{given}: integrity_check says {integrity}")
        if reports is None:
            fail(f"{given} is not a Carlink database (no reports table)")
        con = sqlite3.connect(copy)
        try:
            has = con.execute("select 1 from sqlite_master where type = 'table' and name = 'app_settings'").fetchone()
            # Where its data came from (ops:origin, never re-marked) first;
            # else where it last ran (ops:stack).
            row = (con.execute("select value from app_settings where key = 'ops:origin'").fetchone()
                   or con.execute("select value from app_settings where key = 'ops:stack'").fetchone()) if has else None
        finally:
            con.close()
        stack = (row[0] if row else "") or "none"
    except SystemExit:
        shutil.rmtree(work, ignore_errors=True)
        raise

    def under(path, folder):
        try:
            return os.path.commonpath([path, os.path.realpath(folder)]) == os.path.realpath(folder)
        except ValueError:  # another drive (Windows)
            return False

    inside = "none"
    if other and os.path.isdir(other) and under(src, other):
        inside = "other"
    elif "/docker/volumes/" in src.replace(os.sep, "/"):
        inside = "docker"
    folder = "other"
    if under(src, os.path.join(home, "staging")):
        folder = "staging"
    elif under(src, os.path.join(home, "local")):
        folder = "prod"
    print(f"real={src}")
    print(f"folder={folder}")
    print(f"work={work}")
    print(f"reports={reports}")
    print(f"stack={stack}")
    print(f"inside={inside}")
elif cmd == "swap":
    live, src, folder, name = sys.argv[2:6]
    if not os.path.isfile(live):
        fail(f"no database at {live}")
    st = os.stat(live)
    # Busy (something still has it open)? Then stop before anything changes:
    # Python's backup() would wait for ever on a held lock.
    try:
        probe = sqlite3.connect(live, timeout=10, isolation_level=None)
        try:
            probe.execute("begin immediate")
            probe.execute("rollback")
        finally:
            probe.close()
    except sqlite3.DatabaseError as exc:
        words = str(exc).lower()
        if "locked" in words or "busy" in words:
            fail(f"the live database is busy ({exc}): something still has it open. Nothing restored")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    safe = os.path.join(folder, name)
    try:
        online_copy(live, safe)
        if checked(safe)[0] != "ok":
            raise sqlite3.DatabaseError("the safety copy fails integrity_check")
        print(f"safety={safe}")
    except sqlite3.DatabaseError as exc:
        # Too damaged to read: keep its raw files instead.
        if os.path.exists(safe):
            os.remove(safe)
        raw = safe + ".raw"
        os.makedirs(raw, mode=0o700)
        for ext in ("", "-wal", "-shm"):
            if os.path.exists(live + ext):
                shutil.copy2(live + ext, os.path.join(raw, os.path.basename(live) + ext))
        print(f"safety={raw}")
        print(f"safety_note=the live database couldn't be copied ({exc}); its raw files are kept")
    method = "online-backup"
    try:
        s = sqlite3.connect(src)
        d = sqlite3.connect(live, timeout=10)
        try:
            s.backup(d)
            d.execute("pragma wal_checkpoint(TRUNCATE)")
        finally:
            d.close()
            s.close()
    except sqlite3.DatabaseError as exc:
        words = str(exc).lower()
        if "locked" in words or "busy" in words:
            fail(f"the live database is busy ({exc}): something still has it open. Nothing restored")
        method = "file-replace"
        print(f"method_note=the online backup into the live file failed ({exc}); the file is replaced instead")
        tmp = live + ".restoring"
        shutil.copyfile(src, tmp)
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        for ext in ("-wal", "-shm"):
            try:
                os.remove(live + ext)
            except FileNotFoundError:
                pass
        os.replace(tmp, live)
    for ext in ("", "-wal", "-shm"):
        path = live + ext
        if os.path.exists(path):
            try:
                os.chmod(path, stat.S_IMODE(st.st_mode))
                if hasattr(os, "chown"):
                    os.chown(path, st.st_uid, st.st_gid)
            except OSError:
                pass
    integrity, reports = checked(live)
    print(f"method={method}")
    print(f"integrity={integrity}")
    print(f"reports={reports}")
    if integrity != "ok":
        sys.exit(1)
elif cmd == "cleanup":
    shutil.rmtree(sys.argv[2], ignore_errors=True)
PY

dbtool() { sudo python3 -c "$DBTOOL" "$@"; }
field() { printf '%s\n' "$1" | sed -n "s/^$2=//p" | head -n 1; }

log_line() {
    printf '%s env=%s %s by=%s\n' "$AT" "$ENV_NAME" "$*" "$BY" >>"$DEPLOY_LOG"
}

# ------------------------------------------------------------------ --snapshot
if [ "$SNAPSHOT" = 1 ]; then
    out=$(dbtool snapshot "$DB" "$BACKUP_HOME/staging" "carlink-staging-$TS.db") ||
        die "the copy of staging's database failed (above)"
    copy=$(field "$out" copy)
    say "staging's database copied and checked ($(field "$out" reports) cases): $copy"
    say "restore it with: bash infra/restore.sh --env staging --from $copy"
    log_line "snapshot=$copy reports=$(field "$out" reports)"
    exit 0
fi

# ------------------------------------------------------------------ 1. the copy
# Whose copy it is, by its name (backup.sh's and this script's names) and,
# below, by its folder.
case "$(basename -- "$FROM")" in
    carlink-staging-*) KIND_OF_COPY=staging ;;
    carlink-nightly-* | carlink-weekly-* | carlink-predeploy-* | carlink-prerestore-* | carlink-[0-9]*) KIND_OF_COPY=prod ;;
    *) KIND_OF_COPY=unknown ;;
esac
# The other stack's data volume: never a source (its live files).
OTHER_VOL=$(docker volume inspect "$OTHER_VOLUME" --format '{{.Mountpoint}}' 2>/dev/null || true)
out=$(dbtool verify "$FROM" "$DB" "$OTHER_VOL" "$BACKUP_HOME") || die "nothing changed: the copy isn't usable (above)"
REAL=$(field "$out" real)
WORK=$(field "$out" work)
WANT=$(field "$out" reports)
STACK_OF_COPY=$(field "$out" stack)
INSIDE=$(field "$out" inside)
cleanup_work() { [ -z "${WORK:-}" ] || dbtool cleanup "$WORK" || true; }
trap cleanup_work EXIT
IN_STAGING_FOLDER=0
case "$(field "$out" folder)" in
    prod) KIND_OF_COPY=prod ;;
    staging) KIND_OF_COPY=staging; IN_STAGING_FOLDER=1 ;;
esac
[ "$INSIDE" != other ] || die "$REAL is inside the other stack's Docker volume (its live files): never a source"
[ "$INSIDE" != docker ] || die "$REAL is inside a Docker volume (a stack's live files): copy it out with backup.sh or --snapshot first"
# What the copy says about itself wins over its name (review M7).
case "$STACK_OF_COPY" in
    production) KIND_OF_COPY=prod ;;
    staging) KIND_OF_COPY=staging ;;
esac
if [ "$ENV_NAME" = staging ]; then
    if [ "$KIND_OF_COPY" = prod ]; then
        how="by its name or folder"
        [ "$STACK_OF_COPY" != production ] || how="it says so inside"
        die "$REAL is production's ($how): staging never holds real data (owner's rule). Use a staging copy (restore.sh --env staging --snapshot)"
    fi
    [ "$STACK_OF_COPY" = staging ] || [ "$IN_STAGING_FOLDER" = 1 ] ||
        die "can't tell whose copy $REAL is (no stack mark inside, not in $BACKUP_HOME/staging/): staging takes only its own copies"
fi
if [ "$ENV_NAME" = prod ] && [ "$KIND_OF_COPY" = staging ]; then
    die "$REAL is one of STAGING's copies: never into production"
fi
say "the copy: $REAL ($WANT cases, integrity_check ok, made in: ${STACK_OF_COPY/none/no stack mark (older than 26 Nov 2026)})"

# ------------------------------------------------------------------ 2. stop
STOPPED=()
STARTED=0
for c in "${NAME}_api" "${NAME}_telegram_bot"; do
    state=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || true)
    [ "${state%% *}" != true ] || STOPPED+=("$c")
done
start_again() {
    [ "$STARTED" = 0 ] || return 0
    STARTED=1
    if [ "${#STOPPED[@]}" -gt 0 ]; then
        docker start "${STOPPED[@]}" >/dev/null || warn "docker start ${STOPPED[*]} failed: start them by hand"
    fi
    if docker inspect "${NAME}_nginx" >/dev/null 2>&1; then
        docker restart "${NAME}_nginx" >/dev/null || warn "docker restart ${NAME}_nginx failed"
    fi
}
on_exit() { start_again; cleanup_work; }
trap on_exit EXIT
if [ "${#STOPPED[@]}" -gt 0 ]; then
    say "stopping ${STOPPED[*]} (they open the database)"
    docker stop "${STOPPED[@]}" >/dev/null || die "docker stop failed: nothing restored"
fi

# ------------------------------------------------------------------ 3 + 4. safety copy, restore
if ! out=$(dbtool swap "$DB" "$WORK/restore.db" "$SAFE_DIR" "$SAFE_PREFIX-$TS.db"); then
    SAFETY=$(field "$out" safety)
    log_line "restore=failed from=$REAL safety_copy=${SAFETY:-none}"
    printf 'restore: FAILED: the database step failed (above). The stack is started again.\n' >&2
    [ -z "$SAFETY" ] || printf 'restore: the database as it was before: %s\n' "$SAFETY" >&2
    exit 1
fi
SAFETY=$(field "$out" safety)
METHOD=$(field "$out" method)
GOT=$(field "$out" reports)
[ -z "$(field "$out" safety_note)" ] || warn "$(field "$out" safety_note)"
[ -z "$(field "$out" method_note)" ] || warn "$(field "$out" method_note)"
say "safety copy of the database as it was: $SAFETY"
say "restored ($METHOD): integrity_check ok, $GOT cases"
# Fourth review R8: deploy.sh's kept data fingerprints (.data-before-*.json,
# what a deploy of another release compares with) described the database
# before this restore: removed (that check then warns instead of refusing).
kept_fps=()
for f in "$DIR"/.data-before-*.json; do
    if [ -e "$f" ]; then kept_fps+=("$f"); fi
done
if [ "${#kept_fps[@]}" -gt 0 ]; then
    if rm -f "${kept_fps[@]}"; then
        say "removed deploy.sh's kept data fingerprints (they were of the database before)"
    else
        warn "couldn't remove $DIR/.data-before-*.json: a deploy of another release may wrongly refuse; remove them by hand"
    fi
fi
COUNT_NOTE=
if [ "$GOT" != "$WANT" ]; then
    warn "the restored database has $GOT cases, the copy had $WANT"
    COUNT_NOTE=" count_mismatch=$GOT/$WANT"
fi

# ------------------------------------------------------------------ 5. start + smoke
SINCE=$(now_utc)
start_again
say "started again: ${STOPPED[*]:-nothing, none was running}; nginx restarted"
# deploy.sh takes the same lock.
flock -u 9
exec 9>&-
say "smoke checks (deploy.sh --env $ENV_NAME --smoke-only --since $SINCE)"
src=0
bash "$HERE/deploy.sh" --env "$ENV_NAME" --smoke-only --since "$SINCE" || src=$?
# 2: every hard check passed, with warnings (log lines) for a person to read.
case "$src" in 0) SMOKE=pass ;; 2) SMOKE=logs ;; *) SMOKE=fail ;; esac

# ------------------------------------------------------------------ 6. record
log_line "restore from=$REAL safety_copy=$SAFETY method=$METHOD reports=$GOT integrity=ok smoke=$SMOKE$COUNT_NOTE"
{
    echo "# The last database restore of this stack (infra/restore.sh)."
    echo "env=$ENV_NAME"
    echo "at=$AT"
    echo "from=$REAL"
    echo "safety_copy=$SAFETY"
    echo "method=$METHOD"
    echo "reports=$GOT"
    echo "smoke=$SMOKE"
    echo "by=$BY"
} >"$DIR/.restored.tmp.$$"
mv "$DIR/.restored.tmp.$$" "$DIR/.restored"

undo="bash infra/restore.sh --env $ENV_NAME --from $SAFETY"
[ "$ENV_NAME" != prod ] || undo+=" --yes-really"
if [ "$SMOKE" = pass ]; then
    say "DONE: $ENV_NAME's database is $REAL ($GOT cases), smoke PASS. Undo: $undo"
    exit 0
fi
if [ "$SMOKE" = logs ]; then
    say "DONE: $ENV_NAME's database is $REAL ($GOT cases), smoke PASS WITH WARNINGS (above: read them). Undo: $undo"
    exit 0
fi
say "RESTORED, BUT THE SMOKE FAILED (above). Look now. Undo: $undo"
exit 2
