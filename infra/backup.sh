#!/bin/bash
# ==============================================================================
# CARLINK BACKUP -- PRODUCTION ONLY. Run as root:
#
#   sudo -n bash /usr/local/lib/carlink/backup.sh                  # a nightly copy (the cron line)
#   sudo bash /opt/carlink-system/infra/backup.sh                  # one by hand (also nightly)
#   sudo bash <clone>/infra/backup.sh --kind predeploy             # deploy.sh, before every production deploy
#
# /usr/local/lib/carlink/backup.sh is a copy deploy.sh installs after each
# production deploy (from the release now running, never an older one), so
# the nightly copy doesn't depend on which commit production's clone has
# checked out (an older checkout's backup.sh pruned by other rules).
#
# Never for staging: it refuses any Docker volume that is not production's
# (infra_bot_data of compose project "infra").
#
#   1. SQLite online backup of the live database (safe while the app writes;
#      a plain `cp carlink.db` misses whatever is still in the -wal file) to
#      /root/.carlink-backup/local/v2/<kind>/carlink-<kind>-<UTC timestamp>.db,
#      then checked (PRAGMA integrity_check: every page, and every index
#      against its table -- QA-G10-5; about 4 ms per MB, so milliseconds for
#      today's database). This local copy is the must-have: any failure here
#      exits non-zero, so a deploy stops. A copy that fails the check is
#      moved to /root/.carlink-backup/local/v2/failed/ (the newest 3 kept;
#      nothing else reads that folder), not deleted, and nothing is recorded.
#   2. Retention, three kinds in their own folders, so deploys never push
#      the nightly copies out (they did when all shared one pool of 14):
#        v2/nightly/carlink-nightly-<UTC>.db     the newest 30 (BACKUP_KEEP_NIGHTLY)
#        v2/weekly/carlink-weekly-<UTC>.db       one per ISO week: a copy of the
#                                                week's first nightly, the newest
#                                                12 weeks (BACKUP_KEEP_WEEKLY)
#        v2/predeploy/carlink-predeploy-<UTC>.db the newest 20 (BACKUP_KEEP_PREDEPLOY)
#      ~60 copies of a database under 1 MB. The pools are in v2/ because a
#      backup.sh from before 26 Nov 2026 keeps only the newest 14
#      local/carlink-*.db and deletes the rest: it never looks into a
#      subfolder, so it can't touch these. Never deleted here, whatever the
#      clock says: the copy just made, and the newest copy of each kind (by
#      its name and by the file's time). Anything else -- the older
#      local/carlink-<UTC>.db copies (left where they are), restore.sh's
#      v2/prerestore/ safety copies, other files, links, names that aren't a
#      real time -- is never touched.
#   3. OPTIONAL offsite copy, only when a bucket is configured (BACKUP_BUCKET,
#      see below): the database to gs://$BUCKET/db/ and the case photos and
#      PDFs (storage/incidents/) mirrored to gs://$BUCKET/incidents/ (copy,
#      never sync: nothing is ever deleted from the mirror).
#      - BACKUP_BUCKET not set: prints "offsite copy skipped: BACKUP_BUCKET
#        not set" and exits 0 (local copy only -- today's setup).
#      - BACKUP_BUCKET set but no credentials, or the upload fails: exits 1
#        with the reason (deploy.sh then refuses to deploy).
#   4. A record in the data volume, $VOL/.last_backup (JSON: at, reports,
#      local_path, uploaded, bucket), which Settings > Company shows (GET
#      /system/info last_backup). Written once the local copy is checked and
#      the retention has run, and only if the copy is still there (it never
#      names a file that isn't), then again after an upload. --kind
#      predeploy also writes the same to $VOL/.last_predeploy (deploy.sh
#      reads that one: a nightly at the same moment can't take its place).
#   The nightly run waits (up to 30 minutes) while a deploy or a restore
#   holds the deploy lock (~weika/.carlink-deploy.lock; CARLINK_DEPLOY_LOCK),
#   then lets go of it at once (it never holds it while it copies);
#   deploy.sh's own --kind predeploy run doesn't wait (deploy.sh holds it).
#
# Output goes to stdout/stderr only; the cron line decides where it is kept.
#
# Settings (environment first, then /root/.carlink-backup/backup.env, a
# root-only file of KEY=value lines; sudo drops most of the caller's
# environment, so the file is the usual place):
#   BACKUP_BUCKET       bucket name for the offsite copy (no gs://). Unset =
#                       local copy only. There is deliberately no default.
#   BACKUP_KEEP_NIGHTLY / BACKUP_KEEP_WEEKLY / BACKUP_KEEP_PREDEPLOY
#                       how many of each kind to keep (30 / 12 / 20; each >= 1).
#                       BACKUP_KEEP_LOCAL (the single pool before 26 Nov 2026)
#                       is no longer read.
#
# Offsite credentials (only with BACKUP_BUCKET): an HMAC key of a service
# account that can only write to that bucket, in /root/.carlink-backup/
# hmac.env (root-only, 0600): RCLONE_CONFIG_GCS_ACCESS_KEY_ID=... and
# RCLONE_CONFIG_GCS_SECRET_ACCESS_KEY=... Never in the repo. Uploads use
# rclone (pinned Docker image), which speaks Cloud Storage's S3 API.
# Setting it up: infra/README.md "Backups".
#
# Restore: infra/restore.sh (infra/RUNBOOK-rollback-restore.md). The test
# restore that changes nothing: infra/restore_test.sh.
#
# People's own AI keys (Settings > My AI key), and the company AI keys added
# in Settings > Company since they are sealed too (app/ai/company_seal.py),
# are in the database sealed
# with ai-keys.secret, which lives in its own volume (infra_ai_secrets,
# mounted at /app/secrets) and is NOT in these backups -- on purpose: a copy
# that leaves the server would otherwise carry the keys and the means to
# open them together. Restoring on the same server needs nothing more. When
# MOVING to another server, copy the secret yourself, as root:
#   old:  cat "$(docker volume inspect infra_ai_secrets --format '{{.Mountpoint}}')/ai-keys.secret"
#   new:  restore the database as in infra/README.md and start the containers
#         (the api makes no new secret for a database that already has keys:
#         System info says "lost"), then put the file at
#         "$(docker volume inspect infra_ai_secrets --format '{{.Mountpoint}}')/ai-keys.secret"
#         (chmod 600; and chown 10002:10002 when the stack runs as the carlink
#         user, CARLINK_RUN_AS=carlink -- or start it with deploy.sh /
#         compose.sh up, whose ownership step does it). The api and the bot
#         pick it up at their next use.
# Without the old file, start over instead (every saved own key is deleted;
# people add theirs again; sealed company keys are kept but show "needs
# re-entering" in Settings > Company until an admin adds them again, and
# GEMINI_API_KEY works throughout):
#   docker exec carlink_api python -m app.ai.secretbox reset --confirm
# ==============================================================================
set -euo pipefail

PROD_VOLUME=infra_bot_data
PROD_PROJECT=infra
# CARLINK_BACKUP_HOME is for infra/tests/test_backup_restore.py only (sudo and
# the cron line's `sudo -n` drop it, so the server always uses /root/...).
HOME_DIR=${CARLINK_BACKUP_HOME:-/root/.carlink-backup}
LOCAL_DIR="$HOME_DIR/local"
# The pools' folder. deploy.sh installs and prefers a backup.sh with this
# line (an older one doesn't know the pools).
BACKUP_LAYOUT=v2
POOLS="$LOCAL_DIR/$BACKUP_LAYOUT"
CONFIG="$HOME_DIR/backup.env"
CREDS="$HOME_DIR/hmac.env"
RCLONE_IMAGE="rclone/rclone:1.68.2"

die() { echo "backup: ERROR: $*" >&2; exit 1; }

# What made this copy: nightly (the cron line, and a run by hand) or
# predeploy (deploy.sh). An older deploy.sh passes nothing: nightly.
KIND=nightly
while [ "$#" -gt 0 ]; do
    case "$1" in
        --kind) [ "$#" -ge 2 ] || die "--kind needs nightly or predeploy"; KIND=$2; shift 2 ;;
        --kind=*) KIND=${1#--kind=}; shift ;;
        *) die "unknown option: $1 (usage: sudo bash $0 [--kind nightly|predeploy])" ;;
    esac
done
case "$KIND" in
    nightly | predeploy) ;;
    *) die "--kind must be nightly or predeploy, not '$KIND'" ;;
esac

TS=$(date -u +%Y%m%d-%H%M%S)
[[ "$TS" =~ ^[0-9]{8}-[0-9]{6}$ ]] || die "date gave '$TS', not a UTC timestamp"
# The same moment in ISO 8601 (UTC), for the record.
AT="${TS:0:4}-${TS:4:2}-${TS:6:2}T${TS:9:2}:${TS:11:2}:${TS:13:2}Z"
echo "backup: start $AT ($KIND)"

[ "$(id -u)" = 0 ] || die "run as root: sudo bash $0"

# Review L7: the nightly copy waits while a deploy or a restore runs (they
# hold the deploy lock; deploy.sh runs --kind predeploy itself while holding
# it). Opened read-only, and only when it exists: root must never create
# weika's lock file (deploy.sh, as weika, couldn't open it then).
if [ "$KIND" = nightly ]; then
    LOCK=${CARLINK_DEPLOY_LOCK:-}
    if [ -z "$LOCK" ] && [ -n "${SUDO_USER:-}" ] && command -v getent >/dev/null 2>&1; then
        LOCK="$(getent passwd "$SUDO_USER" | cut -d: -f6)/.carlink-deploy.lock"
    fi
    if [ -n "$LOCK" ] && [ -f "$LOCK" ]; then
        exec 8<"$LOCK"
        if ! flock -n 8; then
            echo "backup: a deploy or a restore is running: waiting for it (up to 30 minutes)"
            flock -w 1800 8 || die "the deploy lock ($LOCK) was held for 30 minutes: no copy made (run it again later)"
        fi
        # Second review N8: only waited for, never held -- a deploy that
        # starts during the copy is harmless (an online backup; pre-deploy
        # copies have their own folder), and mustn't be refused.
        flock -u 8
        exec 8<&-
    fi
fi

# A setting from the environment, else from $CONFIG (KEY=value; quotes and
# spaces around the value are dropped). Read, never sourced.
setting() {
    local name="$1" value="${!1:-}"
    if [ -z "$value" ] && [ -f "$CONFIG" ]; then
        value=$(sed -n "s/^[[:space:]]*${name}[[:space:]]*=[[:space:]]*//p" "$CONFIG" | tail -n 1 | tr -d "\"'[:space:]")
    fi
    printf '%s' "$value"
}

# --- Production's volume only ---------------------------------------------
# CARLINK_VOLUME exists only so a wrong value is refused loudly: a staging
# stack (compose project carlink-staging) must never write to the backup
# folder or bucket.
VOLUME="${CARLINK_VOLUME:-$PROD_VOLUME}"
if [ "$VOLUME" != "$PROD_VOLUME" ]; then
    die "refusing to back up volume '$VOLUME': backup.sh is for production's $PROD_VOLUME only (staging is never backed up)"
fi
PROJECT=$(docker volume inspect "$VOLUME" --format '{{ index .Labels "com.docker.compose.project" }}') ||
    die "docker volume $VOLUME not found"
if [ -n "$PROJECT" ] && [ "$PROJECT" != "<no value>" ] && [ "$PROJECT" != "$PROD_PROJECT" ]; then
    die "refusing: volume $VOLUME belongs to compose project '$PROJECT', not production's '$PROD_PROJECT'"
fi
VOL=$(docker volume inspect "$VOLUME" --format '{{.Mountpoint}}')
[ -f "$VOL/carlink.db" ] || die "no database at $VOL/carlink.db"

BUCKET=$(setting BACKUP_BUCKET)
BUCKET="${BUCKET#gs://}"
BUCKET="${BUCKET%/}"
if [ -n "$BUCKET" ] && ! [[ "$BUCKET" =~ ^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$ ]]; then
    die "BACKUP_BUCKET '$BUCKET' is not a valid bucket name"
fi
keep_setting() {
    local value
    value=$(setting "$1")
    value=${value:-$2}
    [[ "$value" =~ ^[0-9]+$ ]] && [ "$value" -ge 1 ] || die "$1 must be a whole number >= 1"
    printf '%s' "$value"
}
KEEP_NIGHTLY=$(keep_setting BACKUP_KEEP_NIGHTLY 30)
KEEP_WEEKLY=$(keep_setting BACKUP_KEEP_WEEKLY 12)
KEEP_PREDEPLOY=$(keep_setting BACKUP_KEEP_PREDEPLOY 20)
[ -z "$(setting BACKUP_KEEP_LOCAL)" ] ||
    echo "backup: note: BACKUP_KEEP_LOCAL is no longer read (30 nightly + 12 weekly + 20 pre-deploy are kept)"

mkdir -p "$POOLS/nightly" "$POOLS/weekly" "$POOLS/predeploy"
chmod 700 "$HOME_DIR" "$LOCAL_DIR" "$POOLS" "$POOLS/nightly" "$POOLS/weekly" "$POOLS/predeploy"
NAME="carlink-$KIND-$TS.db"
DEST="$POOLS/$KIND/$NAME"
# Two runs in the same second (a deploy straight after the cron): never
# overwrite a copy.
[ ! -e "$DEST" ] || die "$DEST already exists (two backups in one second?): run it again"

# --- 1. Local copy ----------------------------------------------------------
# Prints the number of cases, for the record. A failure here stops the
# script before anything is recorded: the last record stays, and ages.
# Exit 3 = the copy was made but integrity_check found damage (its first
# messages on stderr: table, index and row numbers, never a row's values).
rc=0
REPORTS=$(python3 - "$VOL/carlink.db" "$DEST" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
src.close()
# integrity_check, not quick_check (QA-G10-5): quick_check never compares an
# index with its table, so such damage was found only at restore time.
rows = dst.execute("pragma integrity_check").fetchall()
if rows != [("ok",)]:
    dst.close()
    print("backup: ERROR: integrity_check of the new copy says: "
          + "; ".join(str(r[0]) for r in rows[:3])[:300], file=sys.stderr)
    sys.exit(3)
n = dst.execute("select count(*) from reports").fetchone()[0]
dst.close()
print(n)
PY
) || rc=$?
if [ "$rc" = 3 ]; then
    # Review M1: a copy that fails integrity_check is kept, not deleted --
    # the live database's rows are usually still readable (index damage), and
    # this may be the only copy of what was written since. It goes to
    # v2/failed/, which retention, restore_test.sh, migration_check.sh and
    # deploy.sh's nightly check never look in (restore.sh refuses it: it
    # fails integrity_check); the newest 3 are kept there.
    FAILED="$POOLS/failed"
    mkdir -p "$FAILED"
    chmod 700 "$FAILED"
    if mv -f "$DEST" "$FAILED/$NAME" && chmod 600 "$FAILED/$NAME"; then
        find "$FAILED" -maxdepth 1 -type f -name 'carlink-*.db' -printf '%f\n' |
            sed -nE 's#^carlink-(nightly|predeploy)-([0-9]{8}-[0-9]{6})\.db$#\2 &#p' | sort -r |
            tail -n +4 | cut -d' ' -f2 | while read -r old; do
                [ "$old" = "$NAME" ] || rm -f "$FAILED/$old"
            done || true
        kept="kept for a look in $FAILED/$NAME (never restored or counted; the newest 3 are kept)"
    else
        rm -f "$DEST"
        kept="it could not be kept in $FAILED (removed)"
    fi
    die "INTEGRITY CHECK FAILED on the new copy: the live database is damaged (the check's first lines: the line above); $kept. Nothing recorded; the previous record stays. Every nightly and pre-deploy copy fails the same way until the live database is repaired: tell the owner (infra/README.md, Backups)"
elif [ "$rc" != 0 ]; then
    rm -f "$DEST"
    die "the local copy failed (nothing recorded; the previous record stays)"
fi
chmod 600 "$DEST"
echo "backup: database copied and checked ($REPORTS reports) -> $DEST"

# $VOL/.last_backup, read by the api as STORAGE_DIR/.last_backup. Written to
# a temp file and renamed over the old one, so the api never reads half a
# record; world-readable, as the api doesn't run as root. Third review P7:
# the temp name is this process's own (a nightly and a deploy's own run can
# write at the same moment), and --kind predeploy also writes its own
# $VOL/.last_predeploy, which deploy.sh reads first (.last_backup may then
# name the nightly's copy).
record() {
    python3 - "$VOL/.last_backup" "$AT" "$REPORTS" "$DEST" "$1" "$BUCKET" "$KIND" <<'PY'
import json, os, sys
path, at, reports, local_path, uploaded, bucket, kind = sys.argv[1:8]
record = {"at": at, "reports": int(reports), "local_path": local_path,
          "uploaded": uploaded == "true", "bucket": bucket or None}
paths = [path] + ([os.path.join(os.path.dirname(path), ".last_predeploy")] if kind == "predeploy" else [])
for target in paths:
    tmp = f"{target}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(record, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)
PY
}

# --- 2. Local retention, per kind -----------------------------------------
# Runs before the upload, so a failing upload can't make copies pile up and
# fill the disk. A nightly copy also becomes the week's weekly copy when the
# week has none yet. A failure here is reported, but the checked copy stays
# and the run still counts (exit 0 unless the upload fails).
if ! python3 - "$POOLS" "$NAME" "$KEEP_NIGHTLY" "$KEEP_WEEKLY" "$KEEP_PREDEPLOY" <<'PY'
import datetime, os, re, shutil, sys

pools, made = sys.argv[1], sys.argv[2]
keep = {"nightly": int(sys.argv[3]), "weekly": int(sys.argv[4]), "predeploy": int(sys.argv[5])}
NAME = re.compile(r"^carlink-(nightly|weekly|predeploy)-(\d{8}-\d{6})\.db$")


def when_of(name):
    m = NAME.match(name)
    if not m:
        return None, None
    try:
        return m.group(1), datetime.datetime.strptime(m.group(2), "%Y%m%d-%H%M%S")
    except ValueError:  # 20261399-...: not a real time, left alone
        return None, None


def scan():
    """Each kind's copies, in its own folder only."""
    copies = {k: [] for k in keep}
    for kind in keep:
        for entry in os.scandir(os.path.join(pools, kind)):
            k, when = when_of(entry.name)
            # Only plain files of this folder's kind; never a link or a folder.
            if k != kind or not entry.is_file(follow_symlinks=False):
                continue
            copies[kind].append((when, entry.name, entry.stat(follow_symlinks=False).st_mtime))
    return copies


kind_made, when_made = when_of(made)
copies = scan()
if kind_made == "nightly":
    week = when_made.isocalendar()[:2]
    if not any(w.isocalendar()[:2] == week for w, _, _ in copies["weekly"]):
        weekly = "carlink-weekly-" + made[len("carlink-nightly-"):]
        tmp = os.path.join(pools, "weekly", "." + weekly + ".tmp")
        shutil.copyfile(os.path.join(pools, "nightly", made), tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, os.path.join(pools, "weekly", weekly))
        print(f"backup: also kept as this ISO week's weekly copy: {weekly}")
        copies = scan()

removed = []
for kind, items in copies.items():
    if not items:
        continue
    newest_first = sorted(items, key=lambda x: (x[0], x[1]), reverse=True)
    # Whatever the clock did: the copy just made, the newest by name and the
    # newest by file time are never deleted.
    protected = {made, newest_first[0][1], max(items, key=lambda x: (x[2], x[1]))[1]}
    if kind == "weekly":
        # One per ISO week (the newest of a week), for the newest N weeks.
        kept, weeks = set(), set()
        for when, name, _ in newest_first:
            week = when.isocalendar()[:2]
            if week not in weeks and len(weeks) < keep[kind]:
                weeks.add(week)
                kept.add(name)
    else:
        kept = {name for _, name, _ in newest_first[:keep[kind]]}
    for _, name, _ in newest_first:
        if name not in kept and name not in protected:
            os.remove(os.path.join(pools, kind, name))
            removed.append(name)
if removed:
    print(f"backup: removed {len(removed)} old local copies (keeping {keep['nightly']} nightly, "
          f"{keep['weekly']} weekly, {keep['predeploy']} pre-deploy): " + " ".join(sorted(removed)))
PY
then
    echo "backup: WARNING: the clean-up of old copies failed (above); this copy is kept and checked" >&2
fi

# The record never names a copy that isn't there.
[ -s "$DEST" ] || die "the new copy $DEST is gone after the clean-up (nothing recorded; the previous record stays)"
# Not uploaded until the upload below says so: if it never finishes (no
# bucket, no credentials, a crash), that is what the record keeps saying.
record false

# --- 3. Optional offsite copy -----------------------------------------------
if [ -z "$BUCKET" ]; then
    echo "backup: offsite copy skipped: BACKUP_BUCKET not set (local copy only: $DEST)"
    exit 0
fi
if [ ! -f "$CREDS" ]; then
    echo "backup: ERROR: BACKUP_BUCKET is set ($BUCKET) but there are no credentials at $CREDS -- NOTHING UPLOADED; local copy kept at $DEST" >&2
    exit 1
fi

rclone() {
    docker run --rm --env-file "$CREDS" \
        -e RCLONE_CONFIG_GCS_TYPE=s3 -e RCLONE_CONFIG_GCS_PROVIDER=GCS \
        -e RCLONE_CONFIG_GCS_ENDPOINT=https://storage.googleapis.com \
        -e RCLONE_CONFIG_GCS_NO_CHECK_BUCKET=true \
        -v "$LOCAL_DIR:/db:ro" -v "$VOL/incidents:/incidents:ro" \
        "$RCLONE_IMAGE" "$@"
}
# Inside an if, so a failing upload doesn't end the script (set -e) before
# the record says so; uploaded only when both steps worked.
uploaded=false
if rclone copyto "/db/$BACKUP_LAYOUT/$KIND/$NAME" "gcs:$BUCKET/db/$NAME" &&
    # copy, not sync: never deletes from the backup.
    rclone copy /incidents "gcs:$BUCKET/incidents" --transfers 4; then
    uploaded=true
fi
record "$uploaded"

if [ "$uploaded" != true ]; then
    echo "backup: ERROR: UPLOAD TO gs://$BUCKET FAILED -- local copy kept at $DEST" >&2
    exit 1
fi
echo "backup: done $TS -> local $DEST and gs://$BUCKET"
