#!/bin/bash
# Carlink PC copy: the server's half (infra/pc-backup/README.md).
# pull_backup.sh sends this file over `gcloud compute ssh` each run (CRs
# stripped) and deletes it after; it is never installed on the server. It
# runs as the login user and uses `sudo -n` only to READ the data volume and
# the nightly copies. It writes only to its own work folder under
# ~/.carlink-pc-work/ (on disk: the server's /tmp is in memory), which
# `clean` removes; a run cut off half-way is swept after a day.
#
#   bash server_part.sh prepare prod|staging       -> WORK= DB= DB_AGE_S= DB_SHA256= MANIFEST_SHA256= FILES= BYTES= SKIPPED=
#   bash server_part.sh pack prod|staging <WORK>   -> <WORK>/files.tar of the paths in <WORK>/want.txt: TAR_SHA256= PACKED= VANISHED=
#   bash server_part.sh clean <WORK>
set -euo pipefail
umask 077

WORK_ROOT="$HOME/.carlink-pc-work"
NIGHTLY_DIR=${CARLINK_PC_NIGHTLY_DIR:-/root/.carlink-backup/local/v2/nightly}
# The apps on this VM refuse uploads below 3-5 GB free: never take them there.
MIN_FREE_GB=${CARLINK_PC_MIN_FREE_GB:-6}

die() { echo "server: $*" >&2; exit 1; }
PREP_WORK=  # prepare's folder until it has finished (its EXIT trap removes it)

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
sha() { sha256sum "$1" | cut -d' ' -f1; }
gentle() {  # gentle <command...>: as root, at low CPU and disk priority
    if command -v ionice >/dev/null 2>&1; then sudo -n nice -n 10 ionice -c3 "$@"; else sudo -n nice -n 10 "$@"; fi
}

need_space() {  # need_space <bytes about to be written>
    local free
    free=$(($(df -Pk "$WORK_ROOT" | awk 'NR == 2 { print $4 }') * 1024))
    [ $((free - $1)) -ge $((MIN_FREE_GB * 1024 * 1024 * 1024)) ] ||
        die "only $((free / 1024 / 1024)) MB free on the server: not writing $(($1 / 1024 / 1024)) MB (at least $MIN_FREE_GB GB stays free for the apps)"
}

prepare() {
    local env=$1 vol w db age
    vol=$(volume_dir "$env")
    mkdir -p "$WORK_ROOT" && chmod 700 "$WORK_ROOT"
    # What a run cut off half-way (the PC switched off, the link dropped) left: gone after a day.
    find "$WORK_ROOT" -mindepth 1 -maxdepth 1 \( -type d -name 'carlink-pc-??????' -o -type f -name 'part-*.sh' \) \
        -mmin +1440 -exec rm -rf {} + 2>/dev/null || true
    w=$(mktemp -d "$WORK_ROOT/carlink-pc-XXXXXX")
    # Any failure below leaves no copy behind. A global, not $w: bash 5 runs an
    # EXIT trap that set -e fires after the function's locals are gone.
    PREP_WORK=$w
    trap '[ -z "$PREP_WORK" ] || rm -rf -- "$PREP_WORK"' EXIT
    if [ "$env" = prod ]; then
        # The newest nightly copy (backup.sh) at least 10 minutes old: backup.sh
        # writes under the final name and checks after, so a younger one may
        # still be on its way. No new load on the live database.
        db=$(sudo -n find "$NIGHTLY_DIR" -maxdepth 1 -type f -name 'carlink-nightly-????????-??????.db' -mmin +10 \
            -printf '%f\n' | sort | tail -n 1)
        [ -n "$db" ] || die "no nightly copy in $NIGHTLY_DIR"
        need_space "$(sudo -n stat -c %s "$NIGHTLY_DIR/$db")"
        sudo -n cat "$NIGHTLY_DIR/$db" >"$w/db"
        age=$(($(date +%s) - $(sudo -n stat -c %Y "$NIGHTLY_DIR/$db")))
    else
        # Staging has no nightly copies: an online backup of its live file
        # (SQLite's backup API: safe while the app writes).
        db="carlink-staging-$(date -u +%Y%m%d-%H%M%S).db"
        need_space "$(sudo -n stat -c %s "$vol/carlink.db")"
        gentle python3 -c 'import sqlite3, sys
src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()' "$vol/carlink.db" "$w/db"
        mine "$w/db"
        age=0
    fi
    chmod 600 "$w/db"
    # The list: the filed cases' photos and PDFs (incidents/, as backup.sh's
    # offsite mirror), "path<TAB>size<TAB>mtime" lines. Left out: the app's
    # own state and temp files (names starting with ".", *.tmp, *.part,
    # *.part.pdf); links; a name a PC can't hold or a list line can't carry
    # (only letters, digits, space and _ . @ + = , ( ) - are kept; one of two
    # names that differ only in case): counted as SKIPPED. A folder that
    # can't be read fails the run (it must not look like deleted files).
    gentle python3 - "$vol" "$w/manifest.tsv" <<'PY'
import os, re, stat, sys
vol, out = sys.argv[1], sys.argv[2]
SAFE = re.compile(r"[A-Za-z0-9_.@+=,() -]+", re.ASCII)
def ok_name(n):
    return bool(SAFE.fullmatch(n)) and n not in (".", "..") and not n.endswith((" ", "."))
def unreadable(err):
    if not isinstance(err, FileNotFoundError):  # a case deleted while listing: just gone
        raise err
rows, skipped, total, seen, folders = [], 0, 0, set(), {}
def one_spelling(parts):
    # Two folders that differ only in case are one folder on a PC: keep the first spelling.
    for i in range(1, len(parts)):
        here = "/".join(parts[:i])
        if folders.setdefault(here.lower(), here) != here:
            return False
    return True
root = os.path.join(vol, "incidents")
if os.path.isdir(root):
    for top, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(top, d)))
        for f in sorted(files):
            if f.startswith(".") or f.endswith((".tmp", ".part", ".part.pdf")):
                continue
            full = os.path.join(top, f)
            try:
                st = os.lstat(full)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            rel = os.path.relpath(full, vol).replace(os.sep, "/")
            parts = rel.split("/")
            if not all(ok_name(p) for p in parts) or rel.lower() in seen or not one_spelling(parts):
                skipped += 1
                continue
            seen.add(rel.lower())
            rows.append(f"{rel}\t{st.st_size}\t{int(st.st_mtime)}\n")
            total += st.st_size
rows.sort()
with open(out, "w", encoding="utf-8", newline="\n") as fh:
    fh.writelines(rows)
print(f"FILES={len(rows)}\nBYTES={total}\nSKIPPED={skipped}")
PY
    mine "$w/manifest.tsv"
    echo "DB=$db"
    echo "DB_AGE_S=$age"
    echo "DB_SHA256=$(sha "$w/db")"
    echo "MANIFEST_SHA256=$(sha "$w/manifest.tsv")"
    echo "WORK=$w"
    trap - EXIT
    PREP_WORK=
}

pack() {
    local env=$1 w=$2 vol bytes out
    vol=$(volume_dir "$env")
    check_work "$w"
    [ -f "$w/want.txt" ] || die "no want.txt in $w"
    rm -f "$w/files.tar"
    # Only paths this run's list named leave the volume (nothing else, no
    # "..", no absolute path); and only with room to spare on the disk.
    bytes=$(python3 - "$w/manifest.tsv" "$w/want.txt" <<'PY'
import sys
sizes = {}
for line in open(sys.argv[1], encoding="utf-8").read().split("\n"):
    if line:
        path, size, _ = line.split("\t")
        sizes[path] = int(size)
want = [p for p in open(sys.argv[2], encoding="utf-8").read().split("\n") if p]
bad = [p for p in want if p not in sizes or p.startswith("/") or ".." in p.split("/")]
if bad:
    sys.exit(f"server: {len(bad)} wanted path(s) not in this run's list, e.g. {bad[0]!r}")
print(sum(sizes[p] for p in want))
PY
)
    need_space "$bytes"
    # Each file is opened without following links, folder by folder (a folder
    # swapped for a link after the list was made is not followed out of the
    # volume) and read whole; one that has gone or is no longer a plain file
    # is left out (VANISHED: the PC fetches it next run if it is back).
    out=$(gentle python3 - "$vol" "$w/want.txt" "$w/files.tar" <<'PY'
import io, os, stat, sys, tarfile
vol, want_file, out = sys.argv[1], sys.argv[2], sys.argv[3]
want = [p for p in open(want_file, encoding="utf-8").read().split("\n") if p]
safe = hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd
nofollow = getattr(os, "O_NOFOLLOW", 0)
nonblock = getattr(os, "O_NONBLOCK", 0)  # a named pipe in a file's place must not hang the pack
vol_fd = os.open(vol, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)) if safe else None
packed = vanished = 0
with tarfile.open(out, "w", format=tarfile.GNU_FORMAT) as tar:
    for rel in want:
        opened = []
        try:
            if safe:
                fd = vol_fd
                parts = rel.split("/")
                for d in parts[:-1]:
                    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=fd)
                    opened.append(fd)
                ffd = os.open(parts[-1], os.O_RDONLY | nofollow | nonblock, dir_fd=fd)
            else:  # a PC running the tests: no dir_fd there
                ffd = os.open(os.path.join(vol, rel), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        except OSError:
            vanished += 1
            continue
        finally:
            for o in opened:
                os.close(o)
        with os.fdopen(ffd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode):
                vanished += 1
                continue
            data = fh.read()
        info = tarfile.TarInfo(rel)
        info.size, info.mtime, info.mode = len(data), int(st.st_mtime), 0o600
        tar.addfile(info, io.BytesIO(data))
        packed += 1
print(f"PACKED={packed}\nVANISHED={vanished}")
PY
)
    mine "$w/files.tar"
    echo "$out"
    echo "TAR_SHA256=$(sha "$w/files.tar")"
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
