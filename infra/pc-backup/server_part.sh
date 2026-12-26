#!/bin/bash
# Carlink PC copy: the server's half (infra/pc-backup/README.md).
# pull_backup.sh sends this file over `gcloud compute ssh` each time and
# deletes it after; it is never installed on the server. It runs as the
# login user and uses `sudo -n` only to READ the data volume and the
# nightly copies. It writes only to its own work folder under
# ~/.carlink-pc-work/ (on disk: the server's /tmp is in memory), which
# `clean` removes.
#
#   bash server_part.sh prepare prod|staging       -> prints WORK= DB= DB_AGE_S= FILES= BYTES= SKIPPED=
#   bash server_part.sh pack prod|staging <WORK>   -> <WORK>/files.tar of the paths in <WORK>/want.txt
#   bash server_part.sh clean <WORK>
set -euo pipefail
umask 077

WORK_ROOT="$HOME/.carlink-pc-work"
NIGHTLY_DIR=${CARLINK_PC_NIGHTLY_DIR:-/root/.carlink-backup/local/v2/nightly}

die() { echo "server: $*" >&2; exit 1; }

volume_dir() {
    local name project label dir
    case "$1" in
        prod) name=infra_bot_data project=infra ;;
        staging) name=carlink-staging_bot_data project=carlink-staging ;;
        *) die "the env is prod or staging, not '$1'" ;;
    esac
    label=$(docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "$name") ||
        die "no volume $name"
    [ "$label" = "$project" ] || die "volume $name belongs to '$label', not $project"
    dir=$(docker volume inspect -f '{{.Mountpoint}}' "$name")
    [ -n "$dir" ] || die "volume $name has no mount point"
    printf '%s' "$dir"
}

# A work folder is one this script made: ~/.carlink-pc-work/carlink-pc-XXXXXX,
# a real folder (not a link) owned by this user.
check_work() {
    [[ "$1" =~ ^"$WORK_ROOT"/carlink-pc-[A-Za-z0-9]{6}$ ]] || die "not a work folder: $1"
    [ -d "$1" ] && [ ! -L "$1" ] && [ -O "$1" ] || die "not this user's work folder: $1"
}

mine() { sudo -n chown "$(id -u):$(id -g)" "$@" && chmod 600 "$@"; }

prepare() {
    local env=$1 vol w db age
    vol=$(volume_dir "$env")
    mkdir -p "$WORK_ROOT" && chmod 700 "$WORK_ROOT"
    # A run cut off half-way (the PC switched off) leaves its folder: gone after a day.
    find "$WORK_ROOT" -mindepth 1 -maxdepth 1 -type d -name 'carlink-pc-??????' -mmin +1440 \
        -exec rm -rf {} + 2>/dev/null || true
    w=$(mktemp -d "$WORK_ROOT/carlink-pc-XXXXXX")
    if [ "$env" = prod ]; then
        # The newest checked nightly copy (backup.sh): no new load on the live database.
        db=$(sudo -n find "$NIGHTLY_DIR" -maxdepth 1 -type f -name 'carlink-nightly-????????-??????.db' \
            -printf '%f\n' | sort | tail -n 1)
        [ -n "$db" ] || die "no nightly copy in $NIGHTLY_DIR"
        sudo -n cat "$NIGHTLY_DIR/$db" >"$w/db"
        age=$(($(date +%s) - $(sudo -n stat -c %Y "$NIGHTLY_DIR/$db")))
    else
        # Staging has no nightly copies: an online backup of its live file
        # (SQLite's backup API: safe while the app writes).
        db="carlink-staging-$(date -u +%Y%m%d-%H%M%S).db"
        sudo -n python3 -c 'import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()' "$vol/carlink.db" "$w/db"
        mine "$w/db"
        age=0
    fi
    chmod 600 "$w/db"
    (cd "$w" && sha256sum db >db.sha256)
    # What is in the volume, as "path<TAB>size" lines: everything but the live
    # database and tmp/. A name with a tab, a newline or bytes that aren't
    # UTF-8 can't travel in that list: it is counted (SKIPPED) and left out.
    sudo -n python3 - "$vol" "$w/manifest.tsv" <<'PY'
import os, sys
vol, out = sys.argv[1], sys.argv[2]
rows, skipped, total = [], 0, 0
for top, dirs, files in os.walk(vol):
    rel_top = os.path.relpath(top, vol)
    if rel_top == "tmp" or rel_top.startswith("tmp" + os.sep):
        dirs[:] = []
        continue
    dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(top, d))]
    for f in files:
        full = os.path.join(top, f)
        rel = os.path.relpath(full, vol).replace(os.sep, "/")
        if rel == "carlink.db" or rel.startswith("carlink.db-") or not os.path.isfile(full) or os.path.islink(full):
            continue
        try:
            rel.encode("utf-8")
        except UnicodeEncodeError:
            skipped += 1
            continue
        if "\t" in rel or "\n" in rel or "\r" in rel:
            skipped += 1
            continue
        size = os.path.getsize(full)
        rows.append(f"{rel}\t{size}\n")
        total += size
rows.sort()
with open(out, "w", encoding="utf-8", newline="\n") as fh:
    fh.writelines(rows)
print(f"FILES={len(rows)}\nBYTES={total}\nSKIPPED={skipped}")
PY
    mine "$w/manifest.tsv"
    echo "WORK=$w"
    echo "DB=$db"
    echo "DB_AGE_S=$age"
}

pack() {
    local env=$1 w=$2 vol
    vol=$(volume_dir "$env")
    check_work "$w"
    [ -f "$w/want.txt" ] || die "no want.txt in $w"
    # Only paths this run's manifest named leave the volume: no "..", no
    # absolute path, nothing else.
    python3 - "$w/manifest.tsv" "$w/want.txt" "$w/want0" <<'PY'
import sys
listed = {line.split("\t", 1)[0] for line in open(sys.argv[1], encoding="utf-8").read().splitlines() if line}
want = [p for p in open(sys.argv[2], encoding="utf-8").read().splitlines() if p]
bad = [p for p in want if p not in listed or p.startswith("/") or ".." in p.split("/")]
if bad:
    sys.exit(f"server: {len(bad)} wanted path(s) not in this run's list, e.g. {bad[0]!r}")
open(sys.argv[3], "wb").write(b"".join(p.encode("utf-8") + b"\0" for p in want))
print(f"PACKED={len(want)}")
PY
    sudo -n tar -cf "$w/files.tar" -C "$vol" --no-recursion --null -T "$w/want0"
    mine "$w/files.tar"
    (cd "$w" && sha256sum files.tar >files.sha256)
}

clean() {
    check_work "$1"
    rm -rf -- "$1"
    echo "CLEANED=1"
}

case "${1:-}" in
    prepare) [ $# -eq 2 ] || die "usage: prepare prod|staging"; prepare "$2" ;;
    pack) [ $# -eq 3 ] || die "usage: pack prod|staging <work folder>"; pack "$2" "$3" ;;
    clean) [ $# -eq 2 ] || die "usage: clean <work folder>"; clean "$2" ;;
    *) die "usage: prepare|pack|clean" ;;
esac
