#!/bin/bash
# Carlink PC copy: pulls production's newest nightly database copy and the
# case photos and PDFs down to this PC (infra/pc-backup/README.md). Runs in
# Git Bash on the owner's PC, by hand or from the scheduled task that
# install_task.ps1 makes. Reads the server only (server_part.sh).
#
#   bash pull_backup.sh                 # production (the daily run)
#   bash pull_backup.sh --env staging   # staging's made-up data (a rehearsal)
#   bash pull_backup.sh --status        # when the last copy worked or failed
#
# Folder (CARLINK_PC_BACKUP_DIR, default ~/carlink-backups; keep it OUT of
# OneDrive, Desktop and Documents, which sync to Microsoft's cloud):
#   pc-backup.env            ACCOUNT=<the gcloud account> (+ optional PROJECT/ZONE/INSTANCE)
#   <env>/db/                the newest 30 database copies, checked (integrity_check)
#   <env>/files/             the photos and PDFs: a copy of the server's data volume
#   <env>/removed/<YYYYMMDD>/  files the server no longer has, kept 30 days, then deleted
#   <env>/status/last-ok.txt, last-failed.txt
#   <env>/logs/pull-YYYY-MM.log
# Exit: 0 copied and checked, 1 failed (last-failed.txt says why).
set -euo pipefail
umask 077

ENV_NAME=prod
STATUS_ONLY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --env) ENV_NAME=${2:-}; shift 2 ;;
        --status) STATUS_ONLY=1; shift ;;
        *) echo "usage: pull_backup.sh [--env prod|staging] [--status]" >&2; exit 1 ;;
    esac
done
case "$ENV_NAME" in prod | staging) ;; *) echo "the env is prod or staging" >&2; exit 1 ;; esac

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${CARLINK_PC_BACKUP_DIR:-$HOME/carlink-backups}
DIR="$ROOT/$ENV_NAME"
KEEP_DB=${CARLINK_PC_KEEP_DB:-30}
KEEP_REMOVED_DAYS=${CARLINK_PC_KEEP_REMOVED_DAYS:-30}
NOW=${CARLINK_PC_NOW:-$(date -u +%s)}
GCLOUD=${GCLOUD:-gcloud}

stamp() { date -u -d "@$NOW" '+%Y-%m-%d %H:%M:%S UTC'; }

if [ "$STATUS_ONLY" = 1 ]; then
    for f in last-ok last-failed; do
        if [ -f "$DIR/status/$f.txt" ]; then echo "$f: $(cat "$DIR/status/$f.txt")"; else echo "$f: never"; fi
    done
    if [ -f "$DIR/status/last-ok.txt" ]; then
        age_h=$(((NOW - $(date -u -r "$DIR/status/last-ok.txt" +%s)) / 3600))
        [ "$age_h" -le 72 ] || echo "WARNING: the last good copy is $age_h hours old"
    fi
    exit 0
fi

mkdir -p "$DIR/db" "$DIR/files" "$DIR/removed" "$DIR/status" "$DIR/logs"
LOG="$DIR/logs/pull-$(date -u -d "@$NOW" +%Y-%m).log"
exec > >(tee -a "$LOG") 2>&1
echo "== $(stamp) pull_backup.sh --env $ENV_NAME"

[ -f "$ROOT/pc-backup.env" ] || { echo "missing $ROOT/pc-backup.env (ACCOUNT=...)"; exit 1; }
ACCOUNT=$(sed -n 's/^ACCOUNT=//p' "$ROOT/pc-backup.env" | tr -d '\r' | tail -n 1)
PROJECT=$(sed -n 's/^PROJECT=//p' "$ROOT/pc-backup.env" | tr -d '\r' | tail -n 1)
ZONE=$(sed -n 's/^ZONE=//p' "$ROOT/pc-backup.env" | tr -d '\r' | tail -n 1)
INSTANCE=$(sed -n 's/^INSTANCE=//p' "$ROOT/pc-backup.env" | tr -d '\r' | tail -n 1)
PROJECT=${PROJECT:-modular-bot-477206-a9}
ZONE=${ZONE:-us-central1-c}
INSTANCE=${INSTANCE:-instance-20261104-111232}
[ -n "$ACCOUNT" ] || { echo "no ACCOUNT= in $ROOT/pc-backup.env"; exit 1; }

PYTHON=""
# (Windows' "python3" in WindowsApps is a Store placeholder, not Python: skipped.)
cands=(python python3)
[ -z "${CARLINK_PC_PYTHON:-}" ] || cands=("$CARLINK_PC_PYTHON" "${cands[@]}")
for p in "${cands[@]}"; do
    w=$(command -v "$p" 2>/dev/null || true)
    [ -n "$w" ] || continue
    case "$w" in *WindowsApps*) continue ;; esac
    if "$p" -c 'import sqlite3' >/dev/null 2>&1; then PYTHON=$p; break; fi
done

# One run at a time; a lock older than 6 hours is a run that died.
LOCK="$DIR/.lock"
if ! mkdir "$LOCK" 2>/dev/null; then
    if [ -n "$(find "$LOCK" -maxdepth 0 -mmin +360 2>/dev/null)" ]; then
        rmdir "$LOCK" 2>/dev/null || true
        mkdir "$LOCK"
    else
        echo "another copy is running (lock $LOCK)"
        exit 1
    fi
fi

WORK=""
LOCAL_WORK=$(mktemp -d "$DIR/.work-XXXXXX")
REASON="stopped before the end"
B64=$(gzip -9c "$HERE/server_part.sh" | base64 | tr -d '\n\r')

remote() {  # remote <args of server_part.sh>: its output on stdout
    "$GCLOUD" compute ssh "$INSTANCE" --project="$PROJECT" --zone="$ZONE" --account="$ACCOUNT" --quiet \
        --command "f=\$HOME/.carlink-pc-part-\$\$.sh; echo $B64 | base64 -d | gunzip >\$f && bash \$f $*; rc=\$?; rm -f \$f; exit \$rc" \
        </dev/null | tr -d '\r'
}
scp_down() {  # scp_down <local folder> <remote file>...
    local to=$1 src=() f
    shift
    for f in "$@"; do src+=("$INSTANCE:$f"); done
    (cd "$to" && "$GCLOUD" compute scp --project="$PROJECT" --zone="$ZONE" --account="$ACCOUNT" --quiet \
        "${src[@]}" . </dev/null)
}
scp_up() {  # scp_up <local file> <remote file>
    (cd "$(dirname "$1")" && "$GCLOUD" compute scp --project="$PROJECT" --zone="$ZONE" --account="$ACCOUNT" \
        --quiet "$(basename "$1")" "$INSTANCE:$2" </dev/null)
}
value() { sed -n "s/^$1=//p" <<<"$2" | tail -n 1; }

finish() {
    local rc=$?
    set +e
    if [ -n "$WORK" ]; then
        remote clean "$WORK" >/dev/null || echo "note: the server's work folder $WORK is left; the next run removes it after a day"
    fi
    rm -rf "$LOCAL_WORK"
    rmdir "$LOCK" 2>/dev/null
    if [ "$rc" != 0 ]; then
        echo "$(stamp) FAILED: $REASON" >"$DIR/status/last-failed.txt"
        echo "FAILED: $REASON"
    fi
    exit "$rc"
}
trap finish EXIT

[ -n "$PYTHON" ] || { REASON="no Python with sqlite3 on this PC (needed to check the copy)"; exit 1; }

# 1. The server gets the newest nightly copy and lists the volume.
REASON="the server's prepare step failed (is this PC online and gcloud signed in?)"
out=$(remote prepare "$ENV_NAME")
WORK=$(value WORK "$out")
DBNAME=$(value DB "$out")
DB_AGE_S=$(value DB_AGE_S "$out")
FILES=$(value FILES "$out")
BYTES=$(value BYTES "$out")
SKIPPED=$(value SKIPPED "$out")
[ -n "$WORK" ] && [ -n "$DBNAME" ] && [ -n "$FILES" ] || exit 1
[[ "$DBNAME" =~ ^carlink-(nightly|staging)-[0-9]{8}-[0-9]{6}\.db$ ]] || { REASON="odd copy name '$DBNAME'"; exit 1; }
echo "server: $DBNAME ($((DB_AGE_S / 3600)) h old), $FILES files, $BYTES bytes, $SKIPPED skipped"

# 2. The database copy: same bytes as on the server, and a sound database.
REASON="downloading the database copy failed"
scp_down "$LOCAL_WORK" "$WORK/db" "$WORK/db.sha256" "$WORK/manifest.tsv"
REASON="the database copy changed on the way (checksum)"
(cd "$LOCAL_WORK" && sha256sum -c --quiet db.sha256)
REASON="the database copy failed its check"
REPORTS=$("$PYTHON" - "$LOCAL_WORK/db" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])  # this run's own copy: nothing else has it open
ok = db.execute("PRAGMA integrity_check").fetchone()[0]
if ok != "ok":
    sys.exit(f"integrity_check: {ok}")
print(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0])
db.close()
PY
)
REPORTS=$(tr -d '\r' <<<"$REPORTS")
if [ ! -f "$DIR/db/$DBNAME" ]; then
    mv "$LOCAL_WORK/db" "$DIR/db/$DBNAME"
    echo "database: $DBNAME saved ($REPORTS cases, integrity ok)"
else
    echo "database: $DBNAME already here ($REPORTS cases, integrity ok)"
fi
# The newest KEEP_DB copies stay (their names sort by time).
{ ls -1 "$DIR/db" | grep -E '^carlink-(nightly|staging)-[0-9]{8}-[0-9]{6}\.db$' || true; } | sort | head -n "-$KEEP_DB" |
    while read -r old; do rm -f -- "$DIR/db/$old"; echo "database: $old deleted (only the newest $KEEP_DB kept)"; done

# 3. The photos and PDFs: fetch what is new or changed. (Each awk below reads
# two lists; FILENAME == ARGV[1], not NR == FNR, marks the first: an empty
# first list -- the very first run -- must not swallow the second.)
REASON="comparing the file lists failed"
tr -d '\r' <"$LOCAL_WORK/manifest.tsv" >"$LOCAL_WORK/server.tsv"
(cd "$DIR/files" && find . -type f -printf '%P\t%s\n') | sort >"$LOCAL_WORK/here.tsv"
awk -F'\t' 'FILENAME == ARGV[1] { have[$1] = $2; next } !($1 in have) || have[$1] != $2 { print $1 }' \
    "$LOCAL_WORK/here.tsv" "$LOCAL_WORK/server.tsv" >"$LOCAL_WORK/want.txt"
WANT=$(grep -c . "$LOCAL_WORK/want.txt" || true)
if [ "$WANT" -gt 0 ]; then
    REASON="fetching $WANT new file(s) failed"
    scp_up "$LOCAL_WORK/want.txt" "$WORK/want.txt"
    remote pack "$ENV_NAME" "$WORK" >/dev/null
    scp_down "$LOCAL_WORK" "$WORK/files.tar" "$WORK/files.sha256"
    REASON="the files changed on the way (checksum)"
    (cd "$LOCAL_WORK" && sha256sum -c --quiet files.sha256)
    REASON="unpacking the files failed"
    tar -xf "$LOCAL_WORK/files.tar" -C "$DIR/files" --no-same-owner --no-same-permissions
    REASON="a fetched file has the wrong size"
    (cd "$DIR/files" && find . -type f -printf '%P\t%s\n') | sort >"$LOCAL_WORK/here.tsv"
    awk -F'\t' 'FILENAME == ARGV[1] { have[$1] = $2; next } !($1 in have) || have[$1] != $2 { bad++ } END { exit bad > 0 }' \
        "$LOCAL_WORK/here.tsv" "$LOCAL_WORK/server.tsv"
fi
echo "files: $WANT fetched, $FILES on the server"

# 4. Files the server no longer has (deleted by a user or by the retention
# rule) move to removed/<today>/; after KEEP_REMOVED_DAYS days they go.
REASON="moving removed files aside failed"
TODAY=$(date -u -d "@$NOW" +%Y%m%d)
awk -F'\t' 'FILENAME == ARGV[1] { keep[$1] = 1; next } !($1 in keep) { print $1 }' \
    "$LOCAL_WORK/server.tsv" "$LOCAL_WORK/here.tsv" >"$LOCAL_WORK/gone.txt"
GONE=0
while IFS= read -r p; do
    [ -n "$p" ] || continue
    mkdir -p "$DIR/removed/$TODAY/$(dirname "$p")"
    mv -- "$DIR/files/$p" "$DIR/removed/$TODAY/$p"
    GONE=$((GONE + 1))
done <"$LOCAL_WORK/gone.txt"
find "$DIR/files" -mindepth 1 -type d -empty -delete
CUTOFF=$(date -u -d "@$((NOW - KEEP_REMOVED_DAYS * 86400))" +%Y%m%d)
for d in "$DIR"/removed/*/; do
    [ -d "$d" ] || continue
    name=$(basename "$d")
    if [[ "$name" =~ ^[0-9]{8}$ ]] && [ "$name" -lt "$CUTOFF" ]; then
        rm -rf -- "$d"
        echo "removed/$name deleted (older than $KEEP_REMOVED_DAYS days)"
    fi
done
echo "files: $GONE no longer on the server, moved to removed/$TODAY"

# 5. Done.
NOTE=""
[ "$ENV_NAME" != prod ] || [ "$DB_AGE_S" -le 172800 ] || NOTE=" WARNING: the server's newest nightly copy is $((DB_AGE_S / 3600)) h old"
echo "$(stamp) ok: $DBNAME, $REPORTS cases, $FILES files ($BYTES bytes), $WANT fetched, $GONE moved aside$NOTE" \
    >"$DIR/status/last-ok.txt"
rm -f "$DIR/status/last-failed.txt"
cat "$DIR/status/last-ok.txt"
