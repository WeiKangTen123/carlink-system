#!/bin/bash
# Carlink PC copy: pulls production's newest nightly database copy and the
# filed cases' photos and PDFs down to this PC (infra/pc-backup/README.md).
# Runs in Git Bash on the owner's PC, by hand or from the scheduled task that
# install_task.ps1 makes. Reads the server only (server_part.sh).
#
#   bash pull_backup.sh                  # production (the daily run)
#   bash pull_backup.sh --env staging    # staging's made-up data (a rehearsal)
#   bash pull_backup.sh --max-mb 100     # fetch at most ~100 MB of files this run (the rest next run)
#   bash pull_backup.sh --allow-shrink   # the server really has far fewer files / cases (see README)
#   bash pull_backup.sh --status         # when the last copy worked or failed
#
# Folder (CARLINK_PC_BACKUP_DIR, default ~/carlink-backups; never inside
# OneDrive -- Desktop, Documents and Pictures sync to Microsoft's cloud):
#   pc-backup.env              ACCOUNT=<the gcloud account> (+ optional PROJECT/ZONE/INSTANCE)
#   <env>/db/                  the newest 30 database copies, checked (integrity_check)
#   <env>/files/               the photos and PDFs (the server's incidents/)
#   <env>/removed/<YYYYMMDD>/  files the server no longer has, and changed files' older versions: kept 30 days
#   <env>/status/last-ok.txt, last-failed.txt, hold.txt (after a safety stop for far fewer cases or files)
#   <env>/logs/pull-YYYY-MM.log
# Exit: 0 copied and checked; 1 failed (last-failed.txt says why) or another
# run holds the lock.
set -euo pipefail
umask 077

usage() { echo "usage: pull_backup.sh [--env prod|staging] [--max-mb N] [--allow-shrink] [--status]" >&2; exit 1; }
ENV_NAME=prod STATUS_ONLY=0 ALLOW_SHRINK=0 MAX_MB=""
while [ $# -gt 0 ]; do
    case "$1" in
        --env) [ $# -ge 2 ] || usage; ENV_NAME=$2; shift 2 ;;
        --max-mb) [ $# -ge 2 ] || usage; MAX_MB=$2; shift 2 ;;
        --allow-shrink) ALLOW_SHRINK=1; shift ;;
        --status) STATUS_ONLY=1; shift ;;
        *) usage ;;
    esac
done
case "$ENV_NAME" in prod | staging) ;; *) usage ;; esac
[ -z "$MAX_MB" ] || [[ "$MAX_MB" =~ ^[1-9][0-9]*$ ]] || usage

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=${CARLINK_PC_BACKUP_DIR:-$HOME/carlink-backups}
case "${ROOT,,}" in *onedrive*) echo "refused: $ROOT is inside OneDrive (it would upload customers' data to Microsoft)" >&2; exit 1 ;; esac
DIR="$ROOT/$ENV_NAME"
KEEP_DB=${CARLINK_PC_KEEP_DB:-30}
KEEP_REMOVED_DAYS=${CARLINK_PC_KEEP_REMOVED_DAYS:-30}
BATCH_BYTES=${CARLINK_PC_BATCH_BYTES:-$((200 * 1024 * 1024))}
MAX_BYTES=${CARLINK_PC_MAX_BYTES:-}
[ -z "$MAX_MB" ] || MAX_BYTES=$((MAX_MB * 1024 * 1024))
NOW=${CARLINK_PC_NOW:-$(date -u +%s)}
GCLOUD=${GCLOUD:-gcloud}

stamp() { date -u -d "@$NOW" '+%Y-%m-%d %H:%M:%S UTC'; }

if [ "$STATUS_ONLY" = 1 ]; then
    for f in last-ok last-failed; do
        if [ -f "$DIR/status/$f.txt" ]; then echo "$f: $(cat "$DIR/status/$f.txt")"; else echo "$f: never"; fi
    done
    [ ! -f "$DIR/status/hold.txt" ] || echo "ON HOLD (every run stops until one with --allow-shrink): $(cat "$DIR/status/hold.txt")"
    [ ! -f "$DIR/status/hold-cleared.txt" ] ||
        echo "a hold was cleared at $(date -u -d "@$(tr -d '\r\n' <"$DIR/status/hold-cleared.txt")" '+%Y-%m-%d %H:%M UTC' 2>/dev/null): old copies are kept for $KEEP_REMOVED_DAYS days from then"
    if [ -f "$DIR/status/last-ok.txt" ]; then
        age_h=$(((NOW - $(date -u -r "$DIR/status/last-ok.txt" +%s)) / 3600))
        [ "$age_h" -le 72 ] || echo "WARNING: the last good copy is $age_h hours old"
    fi
    exit 0
fi

mkdir -p "$DIR/db" "$DIR/files" "$DIR/removed" "$DIR/status" "$DIR/logs"
LOG="$DIR/logs/pull-$(date -u -d "@$NOW" +%Y-%m).log"
exec > >(tee -a "$LOG") 2>&1
echo "== $(stamp) pull_backup.sh --env $ENV_NAME${MAX_BYTES:+ (at most $MAX_BYTES bytes of files)}"

WORK="" LOCAL_WORK="" LOCKED=0 RECORD=1
SHRINKS=()  # far fewer cases or files than here: put on hold (hold.txt)
STOPS=()    # this run's other safety stops
HOLD="$DIR/status/hold.txt"
GRACE="$DIR/status/hold-cleared.txt"  # when --allow-shrink cleared a hold: no old copy deleted for 30 days
TODAY=$(date -u -d "@$NOW" +%Y%m%d)
REASON="the set-up failed"
LOCK="$DIR/.lock"
finish() {
    local rc=$?
    set +e
    if [ -n "$WORK" ]; then
        remote clean "$WORK" >/dev/null || echo "note: the server's work folder is left; the next run removes it after a day"
    fi
    [ -z "$LOCAL_WORK" ] || rm -rf "$LOCAL_WORK"
    [ "$LOCKED" = 0 ] || rmdir "$LOCK" 2>/dev/null
    if [ "$rc" != 0 ]; then
        [ "$RECORD" = 0 ] || echo "$(stamp) FAILED: $REASON" >"$DIR/status/last-failed.txt"
        echo "FAILED: $REASON"
        exit 1
    fi
    exit 0
}
trap finish EXIT

setting() { sed -n "s/^$1=//p" "$ROOT/pc-backup.env" | tr -d '\r' | tail -n 1; }
REASON="missing $ROOT/pc-backup.env (ACCOUNT=...)"
[ -f "$ROOT/pc-backup.env" ]
ACCOUNT=$(setting ACCOUNT)
PROJECT=$(setting PROJECT)
ZONE=$(setting ZONE)
INSTANCE=$(setting INSTANCE)
PROJECT=${PROJECT:-modular-bot-477206-a9}
ZONE=${ZONE:-us-central1-c}
INSTANCE=${INSTANCE:-instance-20261104-111232}
REASON="no ACCOUNT= in $ROOT/pc-backup.env"
[ -n "$ACCOUNT" ]
REASON="$HERE/server_part.sh is missing"
[ -f "$HERE/server_part.sh" ]

# (Windows' "python3" in WindowsApps is a Store placeholder, not Python: skipped.)
PYTHON=""
cands=(python python3)
[ -z "${CARLINK_PC_PYTHON:-}" ] || cands=("$CARLINK_PC_PYTHON" "${cands[@]}")
for p in "${cands[@]}"; do
    w=$(command -v "$p" 2>/dev/null || true)
    [ -n "$w" ] || continue
    case "$w" in *WindowsApps*) continue ;; esac
    if "$p" -c 'import sqlite3' >/dev/null 2>&1; then PYTHON=$p; break; fi
done
REASON="no Python with sqlite3 on this PC (needed to check the copy)"
[ -n "$PYTHON" ]

# One run at a time. A lock older than 6 hours is a run that died: it is
# moved aside (one mv, so only one run wins) and checked again before it goes.
take_lock() {
    local stale="$DIR/.lock-stale-$$"
    if mkdir "$LOCK" 2>/dev/null; then LOCKED=1; return 0; fi
    [ -n "$(find "$LOCK" -maxdepth 0 -mmin +360 2>/dev/null)" ] || return 1
    mv "$LOCK" "$stale" 2>/dev/null || return 1
    if [ -z "$(find "$stale" -maxdepth 0 -mmin +360 2>/dev/null)" ]; then
        mv -T "$stale" "$LOCK" 2>/dev/null || true # another run's new lock: give it back
        return 1
    fi
    rm -rf "$stale"
    mkdir "$LOCK" 2>/dev/null && LOCKED=1
}
if ! take_lock; then
    RECORD=0 REASON="another copy is running (lock $LOCK)"
    exit 1
fi
# A run killed hard (power off, the task's time limit) left its work folder:
# it may hold a database copy, so it goes now.
REASON="preparing this PC's work folder failed"
rm -rf "$DIR"/.work-* "$DIR"/.lock-stale-*
LOCAL_WORK=$(mktemp -d "$DIR/.work-XXXXXX")
if [ -f "$HOLD" ] && [ "$ALLOW_SHRINK" = 0 ]; then
    SHRINKS+=("on hold since $(tr -d '\r\n' <"$HOLD")")
fi
# Far fewer cases or files: a safety stop, put on hold at once (a run that
# then fails or is cut off must not let the next one take the small copy
# as the new normal).
hold_on() {
    SHRINKS+=("$1")
    [ -f "$HOLD" ] || echo "$(stamp): $1" >"$HOLD"
}
B64=$(tr -d '\r' <"$HERE/server_part.sh" | gzip -9c | base64 | tr -d '\n\r')

# gcloud on Windows copies with PuTTY: one remote file per `compute scp`.
# Git Bash rewrites arguments that look like paths for Windows programs;
# MSYS2_ARG_CONV_EXCL spares only "instance:/path" and the ssh command ("d=...").
# (Not MSYS_NO_PATHCONV: gcloud's own launcher needs its path rewritten.)
remote() {  # remote <args of server_part.sh>: its output on stdout
    MSYS2_ARG_CONV_EXCL="$INSTANCE:;d=" "$GCLOUD" compute ssh "$INSTANCE" --project="$PROJECT" --zone="$ZONE" --account="$ACCOUNT" \
        --quiet --command "d=\$HOME/.carlink-pc-work; mkdir -p \$d && chmod 700 \$d && f=\$d/part-\$\$.sh && echo $B64 | base64 -d | gunzip >\$f && bash \$f $*; rc=\$?; rm -f \$f; exit \$rc" \
        </dev/null | tr -d '\r'
}
quiet_progress() { { tr '\r' '\n' | grep -v -e 'ETA: ' -e '^[[:space:]]*$' || true; }; }  # PuTTY's progress bars: not for the log
scp_get() {  # scp_get <local folder> <remote file>
    (cd "$1" && MSYS2_ARG_CONV_EXCL="$INSTANCE:;d=" "$GCLOUD" compute scp --project="$PROJECT" --zone="$ZONE" --account="$ACCOUNT" \
        --quiet "$INSTANCE:$2" . </dev/null) 2>&1 | quiet_progress
}
scp_put() {  # scp_put <local file> <remote file>
    (cd "$(dirname -- "$1")" && MSYS2_ARG_CONV_EXCL="$INSTANCE:;d=" "$GCLOUD" compute scp --project="$PROJECT" --zone="$ZONE" \
        --account="$ACCOUNT" --quiet "$(basename -- "$1")" "$INSTANCE:$2" </dev/null) 2>&1 | quiet_progress
}
value() { sed -n "s/^$1=//p" <<<"$2" | tail -n 1; }
sha_ok() { [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ]; }
count_cases() {  # count_cases <copy> [check]: the case count; with "check", integrity_check first
    "$PYTHON" - "$1" "${2:-}" <<'PY' | tr -d '\r'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])  # this PC's own copy: nothing else has it open
if sys.argv[2] == "check":
    ok = db.execute("PRAGMA integrity_check").fetchone()[0]
    if ok != "ok":
        sys.exit(f"integrity_check: {ok}")
print(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0])
db.close()
PY
}
listing() {  # this PC's files: "path<TAB>size<TAB>mtime" (whole seconds)
    (cd "$DIR/files" && find . -type f -printf '%P\t%s\t%T@\n') | awk -F'\t' '{ split($3, t, "."); print $1 "\t" $2 "\t" t[1] }' | sort
}

# 1. The server gets the newest nightly copy and lists the files.
REASON="the server's prepare step failed (is this PC online and gcloud signed in?)"
out=$(remote prepare "$ENV_NAME")
WORK=$(value WORK "$out")
DBNAME=$(value DB "$out")
DB_AGE_S=$(value DB_AGE_S "$out")
DB_SHA=$(value DB_SHA256 "$out")
MANIFEST_SHA=$(value MANIFEST_SHA256 "$out")
FILES=$(value FILES "$out")
BYTES=$(value BYTES "$out")
SKIPPED=$(value SKIPPED "$out")
{ [ -n "$WORK" ] && [ -n "$DBNAME" ] && [ -n "$FILES" ] && [ -n "$DB_SHA" ] && [ -n "$MANIFEST_SHA" ]; } || exit 1
REASON="odd copy name '$DBNAME'"
[[ "$DBNAME" =~ ^carlink-(nightly|staging)-[0-9]{8}-[0-9]{6}\.db$ ]]
echo "server: $DBNAME ($((DB_AGE_S / 3600)) h old), $FILES files, $BYTES bytes, $SKIPPED skipped"

REASON="downloading the file list failed"
scp_get "$LOCAL_WORK" "$WORK/manifest.tsv"
REASON="the file list changed on the way (checksum)"
sha_ok "$LOCAL_WORK/manifest.tsv" "$MANIFEST_SHA"
tr -d '\r' <"$LOCAL_WORK/manifest.tsv" >"$LOCAL_WORK/server.tsv"

# 2. The database copy: same bytes as on the server, and a sound database.
# Far fewer cases than the last copy here (a lost or replaced database) is
# a safety stop (see the end); the copy is still kept.
PREV=$({ ls -1 "$DIR/db" | grep -E '^carlink-(nightly|staging)-[0-9]{8}-[0-9]{6}\.db$' || true; } | sort | tail -n 1)
if [ -f "$DIR/db/$DBNAME" ]; then
    REASON="the copy already here failed its check"
    REPORTS=$(count_cases "$DIR/db/$DBNAME")
    echo "database: $DBNAME already here ($REPORTS cases)"
else
    REASON="downloading the database copy failed"
    scp_get "$LOCAL_WORK" "$WORK/db"
    REASON="the database copy changed on the way (checksum)"
    sha_ok "$LOCAL_WORK/db" "$DB_SHA"
    REASON="the database copy failed its check"
    REPORTS=$(count_cases "$LOCAL_WORK/db" check)
    if [ -n "$PREV" ] && [ "$ALLOW_SHRINK" = 0 ]; then
        PREV_REPORTS=$(count_cases "$DIR/db/$PREV")
        if [ "$PREV_REPORTS" -ge 10 ] && [ $((REPORTS * 2)) -lt "$PREV_REPORTS" ]; then
            hold_on "the server's copy has $REPORTS cases, the last one here $PREV_REPORTS"
        fi
    fi
    mv "$LOCAL_WORK/db" "$DIR/db/$DBNAME"
    echo "database: $DBNAME saved ($REPORTS cases, integrity ok)"
fi

# 3. Compare the lists. (Each awk reads two lists; FILENAME == ARGV[1], not
# NR == FNR, marks the first: an empty first list -- the very first run --
# must not swallow the second.) A file is fetched when it is new or its size
# or time differs. Paths compare without case: a PC's folders are one folder
# whatever their case.
REASON="comparing the file lists failed"
listing >"$LOCAL_WORK/here.tsv"
awk -F'\t' 'FILENAME == ARGV[1] { have[tolower($1)] = $2 "\t" $3; next } have[tolower($1)] != $2 "\t" $3 { print }' \
    "$LOCAL_WORK/here.tsv" "$LOCAL_WORK/server.tsv" >"$LOCAL_WORK/want.tsv"
awk -F'\t' 'FILENAME == ARGV[1] { keep[tolower($1)] = 1; next } !(tolower($1) in keep) { print $1 }' \
    "$LOCAL_WORK/server.tsv" "$LOCAL_WORK/here.tsv" >"$LOCAL_WORK/gone.txt"
HAVE=$(grep -c . "$LOCAL_WORK/here.tsv" || true)
GONE=$(grep -c . "$LOCAL_WORK/gone.txt" || true)
# A server that suddenly lists far fewer files (a lost or empty volume, a
# folder it can't read) must not empty this copy: a safety stop.
LIMIT=$((HAVE / 10)); [ "$LIMIT" -ge 20 ] || LIMIT=20
if [ "$ALLOW_SHRINK" = 0 ] && { [ "$GONE" -gt "$LIMIT" ] || { [ "$FILES" = 0 ] && [ "$HAVE" -gt 0 ]; }; }; then
    hold_on "the server lists $FILES files, $GONE fewer than here ($HAVE)"
fi

# 4. Fetch: at most MAX_BYTES this run (always at least one file), in batches
# of about BATCH_BYTES (the server writes each batch to its disk first). A
# changed file's version here moves to removed/<today>/ first (a damaged
# file on the server must not wipe out the good one here at once).
awk -F'\t' -v max="${MAX_BYTES:-0}" '{ if (max > 0 && n > 0 && sum + $2 > max) exit; sum += $2; n++; print }' \
    "$LOCAL_WORK/want.tsv" >"$LOCAL_WORK/take.tsv"
WANT=$(grep -c . "$LOCAL_WORK/want.tsv" || true)
TAKE=$(grep -c . "$LOCAL_WORK/take.tsv" || true)
LEFT=$((WANT - TAKE))
awk -F'\t' -v max="$BATCH_BYTES" -v dir="$LOCAL_WORK" '
    { if (n > 0 && sum + $2 > max) { b++; sum = 0; n = 0 } sum += $2; n++; print $1 > (dir "/batch-" b+0 ".txt") }' \
    "$LOCAL_WORK/take.tsv"
BATCHES=0 KEPT=0
for list in "$LOCAL_WORK"/batch-*.txt; do
    [ -f "$list" ] || continue
    BATCHES=$((BATCHES + 1))
    REASON="fetching the files failed (batch $BATCHES)"
    cp "$list" "$LOCAL_WORK/want.txt"
    scp_put "$LOCAL_WORK/want.txt" "$WORK/want.txt"
    packed=$(remote pack "$ENV_NAME" "$WORK")
    tar_sha=$(value TAR_SHA256 "$packed")
    [ -n "$tar_sha" ] || exit 1
    scp_get "$LOCAL_WORK" "$WORK/files.tar"
    REASON="the files changed on the way (checksum, batch $BATCHES)"
    sha_ok "$LOCAL_WORK/files.tar" "$tar_sha"
    REASON="keeping the older versions of changed files failed (batch $BATCHES)"
    while IFS= read -r p; do
        [ -e "$DIR/files/$p" ] || continue
        mkdir -p "$DIR/removed/$TODAY/$(dirname -- "$p")"
        mv --backup=numbered -- "$DIR/files/$p" "$DIR/removed/$TODAY/$p"
        KEPT=$((KEPT + 1))
    done <"$list"
    REASON="unpacking the files failed (batch $BATCHES)"
    tar -xf "$LOCAL_WORK/files.tar" -C "$DIR/files" --no-same-owner --no-same-permissions
    rm -f "$LOCAL_WORK/files.tar"
done
# What still differs (it changed or went while being copied): next run.
REASON="checking the fetched files failed"
listing >"$LOCAL_WORK/here.tsv"
RETRY=$(awk -F'\t' 'FILENAME == ARGV[1] { have[tolower($1)] = $2 "\t" $3; next } have[tolower($1)] != $2 "\t" $3 { n++ } END { print n + 0 }' \
    "$LOCAL_WORK/here.tsv" "$LOCAL_WORK/take.tsv")
echo "files: $((TAKE - RETRY)) fetched in $BATCHES batch(es) ($KEPT older versions kept in removed/$TODAY), $RETRY changed or went on the server while copying (next run), $LEFT still to fetch; $FILES on the server"
# Many fetched files that still don't match the list: a problem that would
# otherwise look fine forever.
if [ "$RETRY" -gt 5 ] && [ $((RETRY * 10)) -gt "$TAKE" ]; then
    STOPS+=("$RETRY of $TAKE fetched files still differ from the server's list (the next run fetches them again)")
fi

# 5. A safety stop: nothing below runs (no database copy deleted, files the
# server no longer lists left in place, no removed/ day purged), and the run
# is exit 1. A hold (hold.txt) stops every run until one with --allow-shrink
# says it was expected.
if [ $((${#SHRINKS[@]} + ${#STOPS[@]})) -gt 0 ]; then
    msg=""
    [ ${#SHRINKS[@]} = 0 ] || for s in "${SHRINKS[@]}"; do msg="${msg:+$msg; }$s"; done
    [ ${#SHRINKS[@]} = 0 ] || msg="$msg. On hold until a run with --allow-shrink (run one only if the server really lost them on purpose)"
    [ ${#STOPS[@]} = 0 ] || for s in "${STOPS[@]}"; do msg="${msg:+$msg; }$s"; done
    kept=""
    [ "$KEPT" = 0 ] || kept=" ($KEPT changed files' older versions are in removed/$TODAY)"
    echo "database: every older copy kept; files: nothing deleted, files the server no longer lists left in place (safety stop)"
    REASON="safety stop: $msg. New data was still saved. Nothing here was deleted, and files the server no longer lists were left in place$kept."
    exit 1
fi

# 6. The clean-up. Files the server no longer has (deleted by a user or by
# the retention rule) move to removed/<today>/; after KEEP_REMOVED_DAYS
# days they go. The newest KEEP_DB database copies stay (their names sort
# by time). For KEEP_REMOVED_DAYS days after --allow-shrink cleared a hold,
# nothing is deleted: a mistaken --allow-shrink must not at once delete
# the copies the hold kept.
CLEANUP=1
if [ -f "$HOLD" ]; then  # only a run with --allow-shrink gets here with a hold
    rm -f "$HOLD"
    echo "$NOW" >"$GRACE"
    echo "hold cleared (--allow-shrink): for $KEEP_REMOVED_DAYS days no database copy or removed/ day is deleted"
fi
if [ -f "$GRACE" ]; then
    since=$(tr -d '\r\n' <"$GRACE")
    if [[ "$since" =~ ^[0-9]+$ ]] && [ $((NOW - since)) -lt $((KEEP_REMOVED_DAYS * 86400)) ]; then
        CLEANUP=0
    else
        rm -f "$GRACE"
    fi
fi
REASON="deleting old database copies failed"
[ "$CLEANUP" = 0 ] || { ls -1 "$DIR/db" | grep -E '^carlink-(nightly|staging)-[0-9]{8}-[0-9]{6}\.db$' || true; } |
    sort | head -n "-$KEEP_DB" |
    while read -r old; do rm -f -- "$DIR/db/$old"; echo "database: $old deleted (only the newest $KEEP_DB kept)"; done
REASON="moving removed files aside failed"
while IFS= read -r p; do
    [ -n "$p" ] || continue
    mkdir -p "$DIR/removed/$TODAY/$(dirname -- "$p")"
    mv --backup=numbered -- "$DIR/files/$p" "$DIR/removed/$TODAY/$p"
done <"$LOCAL_WORK/gone.txt"
find "$DIR/files" -mindepth 1 -type d -empty -delete
echo "files: $GONE no longer on the server, moved to removed/$TODAY"
CUTOFF=$(date -u -d "@$((NOW - KEEP_REMOVED_DAYS * 86400))" +%Y%m%d)
[ "$CLEANUP" = 1 ] || CUTOFF=0
for d in "$DIR"/removed/*/; do
    [ -d "$d" ] || continue
    name=$(basename -- "$d")
    if [[ "$name" =~ ^[0-9]{8}$ ]] && [ "$name" -lt "$CUTOFF" ]; then
        rm -rf -- "$d"
        echo "removed/$name deleted (older than $KEEP_REMOVED_DAYS days)"
    fi
done

NOTE=""
[ "$CLEANUP" = 1 ] || NOTE="$NOTE Old copies kept (a hold was cleared on $(date -u -d "@$(tr -d '\r\n' <"$GRACE")" +%Y-%m-%d))."
[ "$ENV_NAME" != prod ] || [ "$DB_AGE_S" -le 172800 ] || NOTE="$NOTE WARNING: the server's newest nightly copy is $((DB_AGE_S / 3600)) h old."
[ "$LEFT" = 0 ] || NOTE="$NOTE $LEFT still to fetch (next run)."
[ "$RETRY" = 0 ] || NOTE="$NOTE $RETRY to fetch again next run."
[ "$KEPT" = 0 ] || NOTE="$NOTE $KEPT changed files' older versions kept in removed/$TODAY."
[ "${SKIPPED:-0}" = 0 ] || NOTE="$NOTE $SKIPPED skipped (names a PC can't hold)."
echo "$(stamp) ok: $DBNAME, $REPORTS cases, $FILES files ($BYTES bytes), $((TAKE - RETRY)) fetched, $GONE moved aside.$NOTE" \
    >"$DIR/status/last-ok.txt"
rm -f "$DIR/status/last-failed.txt"
cat "$DIR/status/last-ok.txt"
