#!/bin/bash
# ==============================================================================
# CARLINK TEST RESTORE -- proves a backup can be restored, and changes nothing
# in the live stack. Run as root on the server, from that stack's checkout:
#
#   sudo bash /opt/carlink-system/infra/restore_test.sh                 # production's newest NIGHTLY copy
#   sudo bash /opt/carlink-system/infra/restore_test.sh <copy.db>       # a given copy, e.g.
#                                                                       # one fetched from the bucket
#   sudo bash /opt/carlink-staging/infra/restore_test.sh --env staging  # staging's newest snapshot
#   sudo bash /opt/carlink-staging/infra/restore_test.sh --env staging <copy.db>
#
# Options: --env prod|staging (default prod: the cron line and the commands
# above with no --env are production's, as before); --min-reports N (below).
#
#   prod     volume infra_bot_data, api carlink_api; with no copy given: the
#            newest local/v2/nightly/carlink-nightly-<UTC>.db, by the time in
#            its name (QA-G10-2: never the weekly twin of the same moment, a
#            pre-deploy copy or a restore.sh safety copy).
#   staging  volume carlink-staging_bot_data, api carlink_staging_api; with no
#            copy given: the newest /root/.carlink-backup/staging/
#            carlink-staging-<UTC>.db (`restore.sh --env staging --snapshot`
#            makes them; staging has no nightly copies: backup.sh refuses
#            staging). Its -prerestore- safety copies are left out.
#
#   1. Copies the backup into a NEW throwaway Docker volume (carlink_restore_
#      test_<time>), inside a container with no network.
#   2. Checks the restored copy (PRAGMA integrity_check) and counts the rows of
#      every table in it.
#   3. Counts the rows of the live database, read-only (sqlite mode=ro, via
#      the running api container; nothing is written).
#   4. Starts the app's own database set-up (init_db) on the restored copy, in
#      a throwaway container with no network and no ports, using the code
#      this checkout runs -- what the api would do after a real restore.
#   5. Prints restored vs live counts per table, removes the volume, and exits
#      0 (PASS) or 1 (FAIL).
#
# The throwaway containers run as root (--user 0:0), whatever user the image
# has: they get only the throwaway volume, the copy (read-only) and the code
# (read-only), and no network (QA-G10-6: a non-root image could not write the
# root-owned throwaway volume).
#
# FAIL (exit 1, and a "restore-test: FAIL" line):
#   - the copy is not a readable SQLite database, or integrity_check is not ok;
#   - the copy has no reports table (an empty file, or not Carlink's database);
#   - the copy has fewer cases than the minimum (QA-G10-1): half of the cases
#     live has now, rounded up -- so at least 1 when live has any. A copy from
#     before most of today's cases may say so: give --min-reports N (0 = no
#     minimum) to set it yourself;
#   - init_db fails on it;
#   - when the copy is the one .last_backup names (production): its case
#     count differs from what backup.sh recorded;
#   - with no copy given: the newest copy is more than 48 hours old (by the
#     time in its name), as a stopped nightly backup would leave it;
#   - the live database's counts can't be read (unless --min-reports is
#     given: during a restore the live api may be down);
#   - anything else that stops it (the last line then says so).
# Other differences from the live counts are listed, not failed: people may
# have worked since the backup.
# ==============================================================================
set -euo pipefail

# CARLINK_BACKUP_HOME is for infra/tests/test_backup_restore.py only (sudo
# drops it, so the server always uses /root/...), as in backup.sh.
HOME_DIR=${CARLINK_BACKUP_HOME:-/root/.carlink-backup}
REPO=$(cd "$(dirname "$0")/.." && pwd)

# Review L1: every way out but a PASS ends with a "restore-test: FAIL" line
# (die's, the verdict's, or this trap's for anything else that stops the
# script); the throwaway volume and work folder go whatever happens.
TMPVOL=
WORK=
VERDICT=
on_exit() {
    local rc=$?
    if [ -n "$TMPVOL" ]; then docker volume rm -f "$TMPVOL" >/dev/null 2>&1 || true; fi
    if [ -n "$WORK" ]; then
        if [ -f "$WORK/verdict" ]; then VERDICT=1; fi
        rm -rf "$WORK"
    fi
    if [ "$rc" != 0 ] && [ -z "$VERDICT" ]; then
        echo "restore-test: FAIL (stopped with exit $rc: the lines above say where)" >&2
    fi
}
trap on_exit EXIT
die() {
    echo "restore-test: ERROR: $*" >&2
    echo "restore-test: FAIL" >&2
    VERDICT=1
    exit 1
}
usage() {
    sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//' >&2
    VERDICT=1
    exit 1
}

ENV_NAME=prod
MIN_REPORTS=
GIVEN=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --env) [ "$#" -ge 2 ] || die "--env needs prod or staging"; ENV_NAME=$2; shift 2 ;;
        --env=*) ENV_NAME=${1#--env=}; shift ;;
        --min-reports) [ "$#" -ge 2 ] || die "--min-reports needs a whole number"; MIN_REPORTS=$2; shift 2 ;;
        --min-reports=*) MIN_REPORTS=${1#--min-reports=}; shift ;;
        -h | --help) usage ;;
        -*) die "unknown option: $1 (see: bash $0 --help)" ;;
        *) [ -z "$GIVEN" ] || die "one copy at a time (got '$GIVEN' and '$1')"; GIVEN=$1; shift ;;
    esac
done
MAX_AGE_HOURS=48
case "$ENV_NAME" in
    prod)
        VOLUME=infra_bot_data; API=carlink_api
        COPY_DIR="$HOME_DIR/local/v2/nightly"; COPY_PREFIX=carlink-nightly-
        NONE_HINT="the nightly cron line makes them: crontab -l | grep carlink; tail -n 20 ~/carlink-backup.log"
        STALE_HINT="the nightly backup may have stopped (crontab -l | grep carlink; tail -n 20 ~/carlink-backup.log)" ;;
    staging)
        VOLUME=carlink-staging_bot_data; API=carlink_staging_api
        COPY_DIR="$HOME_DIR/staging"; COPY_PREFIX=carlink-staging-
        NONE_HINT="make one as weika: bash /opt/carlink-staging/infra/restore.sh --env staging --snapshot"
        STALE_HINT="make a fresh one as weika: bash /opt/carlink-staging/infra/restore.sh --env staging --snapshot" ;;
    *) die "--env must be prod or staging, not '$ENV_NAME'" ;;
esac
[ -z "$MIN_REPORTS" ] || [[ "$MIN_REPORTS" =~ ^[0-9]+$ ]] || die "--min-reports must be a whole number >= 0, not '$MIN_REPORTS'"

[ "$(id -u)" = 0 ] || die "run as root: sudo bash $0"

if [ -n "$GIVEN" ]; then
    FILE=$(readlink -f -- "$GIVEN") || die "no such file: $GIVEN"
else
    # The newest copy in the stack's folder by the time in its NAME
    # (<prefix><UTC>.db; e.g. carlink-staging-prerestore-<UTC>.db is not a
    # match). `|| true`: under pipefail a missing folder made find fail and
    # the script exit silently, before the message below (review L1).
    FILE=$(find "$COPY_DIR" -maxdepth 1 -type f -name "${COPY_PREFIX}*.db" -printf '%f\n' 2>/dev/null |
        sed -nE "s#^${COPY_PREFIX}([0-9]{8}-[0-9]{6})\.db\$#\1 &#p" |
        sort | tail -n 1 | cut -d' ' -f2 || true)
    [ -z "$FILE" ] || FILE="$COPY_DIR/$FILE"
    [ -n "$FILE" ] || die "no ${COPY_PREFIX}<UTC time>.db copy in $COPY_DIR ($NONE_HINT), or give a copy's path"
    # Review L3: the newest copy must be recent, or a stopped nightly backup
    # would still PASS the monthly test on its last, weeks-old copy. A copy
    # given by its path is tested whatever its age.
    stamp=${FILE##*/}
    stamp=${stamp#"$COPY_PREFIX"}
    stamp=${stamp%.db}
    to_epoch() { date -u -d "${1:0:4}-${1:4:2}-${1:6:2} ${1:9:2}:${1:11:2}:${1:13:2}" +%s; }
    copy_s=$(to_epoch "$stamp" 2>/dev/null) || die "the time in the newest copy's name isn't a real time: $FILE"
    now=$(date -u +%Y%m%d-%H%M%S)
    now_s=$(to_epoch "$now") || die "date gave '$now', not a UTC time"
    age_h=$(( (now_s - copy_s) / 3600 ))
    if [ "$copy_s" -gt "$now_s" ]; then
        echo "restore-test: WARNING: the newest copy is dated $(( (copy_s - now_s) / 3600 )) hour(s) in the FUTURE: this VM's clock or that copy's name is wrong"
    elif [ $(( now_s - copy_s )) -gt $(( MAX_AGE_HOURS * 3600 )) ]; then
        die "the newest copy, $FILE, is $age_h hours old (more than $MAX_AGE_HOURS): $STALE_HINT. To test that copy anyway, give its path"
    else
        echo "restore-test: the newest copy is $age_h hour(s) old (by the time in its name; at most $MAX_AGE_HOURS)"
    fi
fi
[ -f "$FILE" ] || die "no such file: $FILE"
echo "restore-test: stack $ENV_NAME (volume $VOLUME, api $API, code from $REPO)"
echo "restore-test: copy under test: $FILE"

# The image the live api runs (already on the server: nothing is pulled).
IMAGE=$(docker inspect -f '{{.Config.Image}}' "$API") || die "container $API not found"
VOL=$(docker volume inspect "$VOLUME" --format '{{.Mountpoint}}') || die "docker volume $VOLUME not found"
# Unique per run (review L7): two runs in one second must not share a volume.
# A run killed hard can leave one behind (it holds real data):
#   docker volume ls -f label=carlink.restore-test=1   then: docker volume rm <name>
TMPVOL="carlink_restore_test_$(date -u +%Y%m%d%H%M%S)_$$_$RANDOM"
WORK=$(mktemp -d) || die "mktemp -d failed (no room in the temp folder?)"

# Per-table row counts + integrity, as JSON on stdout; fed to python on
# stdin. argv: database path inside the container, "ro" to open it read-only.
# A file that isn't a database gives {"error": ...}, not a traceback, so the
# verdict below still says FAIL (QA-G10-1).
cat > "$WORK/count.py" <<'PY'
import json, sqlite3, sys
path, ro = sys.argv[1], sys.argv[2] == "ro"
out = {"integrity": None, "tables": {}, "error": None}
try:
    db = sqlite3.connect(f"file:{path}?mode=ro" if ro else path, uri=ro)
    if not ro:
        rows = db.execute("pragma integrity_check").fetchall()
        out["integrity"] = "ok" if rows == [("ok",)] else "; ".join(str(r[0]) for r in rows[:3])
    names = [r[0] for r in db.execute(
        "select name from sqlite_master where type = 'table' and name not like 'sqlite_%' order by name")]
    for name in names:
        out["tables"][name] = db.execute('select count(*) from "%s"' % name.replace('"', '""')).fetchone()[0]
except sqlite3.Error as exc:
    out["error"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(out))
PY

# 1. Into a throwaway volume.
docker volume create --label carlink.restore-test=1 "$TMPVOL" >/dev/null ||
    die "could not create the throwaway volume $TMPVOL (above)"
docker run --rm --network none --user 0:0 --entrypoint cp \
    -v "$FILE:/backup/carlink.db:ro" -v "$TMPVOL:/restore" \
    "$IMAGE" /backup/carlink.db /restore/carlink.db ||
    die "could not copy $FILE into the throwaway volume (above)"
echo "restore-test: restored into throwaway volume $TMPVOL"

# 2. The restored copy. A failure is judged below (an empty result).
docker run --rm -i --network none --user 0:0 -v "$TMPVOL:/restore" --entrypoint python "$IMAGE" \
    - /restore/carlink.db rw < "$WORK/count.py" > "$WORK/restored.json" || true

# 3. The live database, read-only.
docker exec -i "$API" python - /app/storage/carlink.db ro < "$WORK/count.py" > "$WORK/live.json" || true

# 4. The app's own start-up step on the copy (no network, no ports, code from
#    this checkout, as the stack bind-mounts it).
init_ok=true
docker run --rm --network none --user 0:0 -v "$TMPVOL:/app/storage" \
    -v "$REPO/apps/bot-service/app:/app/app:ro" \
    -e STORAGE_DIR=/app/storage -e DATABASE_URL=sqlite:////app/storage/carlink.db \
    -e SECRETS_DIR=/tmp/secrets -e RUN_BACKGROUND_CLEANUP=false -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint python "$IMAGE" -c '
from app.reports.db import init_db
init_db()
print("init_db ok")
' > "$WORK/init.log" 2>&1 || init_ok=false
sed 's/^/restore-test:   init_db | /' "$WORK/init.log" | tail -n 20

# 5. Compare and decide.
python3 - "$WORK/restored.json" "$WORK/live.json" "$VOL/.last_backup" "$FILE" "$init_ok" "$MIN_REPORTS" \
    "$WORK" <<'PY'
import json, os, sys


def load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


restored, live = load(sys.argv[1]), load(sys.argv[2])
record_path, file, init_ok, min_arg, work = sys.argv[3], sys.argv[4], sys.argv[5] == "true", sys.argv[6], sys.argv[7]
fails, notes = [], []
if restored is None:
    fails.append("the restored copy could not be read (no result from step 2)")
    restored = {"tables": {}}
elif restored.get("error"):
    fails.append(f"the copy is not a readable SQLite database: {restored['error']}")
elif restored["integrity"] != "ok":
    fails.append(f"integrity_check of the restored copy: {restored['integrity']}")
if live is None or live.get("error"):
    why = "the live database's counts could not be read" + (f": {live['error']}" if live else "")
    if min_arg != "":
        # Review L2: during a restore the live api may be down; with
        # --min-reports the live count isn't needed for the verdict.
        notes.append(why + " (not needed: --min-reports given)")
    else:
        fails.append(why + " (when the live api is down, e.g. during a restore: give --min-reports N)")
    live = {"tables": {}}
if not init_ok:
    fails.append("init_db on the restored copy failed (output above)")

# QA-G10-1: a copy with no cases, or far fewer than live, is not a backup
# of this stack. Counted in step 2, before init_db builds any table.
got = restored["tables"].get("reports")
live_reports = live["tables"].get("reports")
if min_arg != "":
    minimum, why = int(min_arg), "--min-reports"
elif live_reports is None:
    minimum, why = 1, "the live count is unknown"
else:
    minimum, why = (live_reports + 1) // 2, f"half of the {live_reports} cases live has now, rounded up"
if got is None:
    if not restored.get("error"):
        fails.append("the copy has no reports table: an empty file, or not Carlink's database")
elif got < minimum:
    fails.append(f"the copy has {got} cases, fewer than the minimum {minimum} ({why}): an empty or wrong copy? "
                 "(A copy from before most of today's cases: --min-reports N sets the minimum.)")
else:
    notes.append(f"reports = {got}, at least the minimum {minimum} ({why})")

record = load(record_path)
if isinstance(record, dict) and record.get("local_path") == file and got is not None:
    if got != record.get("reports"):
        fails.append(f"reports in the copy: {got}, but backup.sh recorded {record.get('reports')}")
    else:
        notes.append(f"reports = {got}, as backup.sh recorded at {record.get('at')}")
names = sorted(set(restored["tables"]) | set(live["tables"]))
width = max([len("table")] + [len(n) for n in names])
print(f"\n{'table'.ljust(width)}  {'restored':>9}  {'live now':>9}")
for n in names:
    r, l = restored["tables"].get(n), live["tables"].get(n)
    mark = "" if r == l else ("  <- not in the copy (added since?)" if r is None else
                              "  <- not live" if l is None else "  <- changed since the backup")
    print(f"{n.ljust(width)}  {'-' if r is None else r:>9}  {'-' if l is None else l:>9}{mark}")
same = sum(1 for n in names if restored["tables"].get(n) == live["tables"].get(n))
print(f"\n{same} of {len(names)} tables have the same row count as live.")
for n in notes:
    print("restore-test: " + n)
for f in fails:
    print("restore-test: FAIL: " + f)
open(os.path.join(work, "verdict"), "w").close()  # for the EXIT trap: a verdict was printed
print("restore-test: " + ("FAIL" if fails else "PASS") + " (the throwaway volume is removed now)")
sys.exit(1 if fails else 0)
PY
