#!/usr/bin/env python3
"""infra/pc-backup/ (the owner's PC copy of production's backup), end to end
without a server, gcloud, Docker or root.

    python infra/tests/test_pc_backup.py

pull_backup.sh runs for real against a fake server: a folder with a data
"volume" (a real SQLite database; photos and PDFs under incidents/; the
app's own state and temp files; the live -wal, tmp/, intake/; a link; names
a PC can't hold) and a nightly folder of real SQLite copies. Shims in the
fake server's PATH: sudo (runs the command), docker (volume inspect: the
folder and its compose label), python3. A fake gcloud runs
`compute ssh --command` with bash in that world and does `compute scp` as
plain copies, refusing more than one remote source as PuTTY does on
Windows; it can fail a step, flip a byte on the way, or change the server
just before a pack.

Checked:
- the first copy (the newest nightly by name and at least 10 minutes old, byte for byte; only incidents/ and only plain files with names a PC can hold);
- a second run fetches nothing and downloads no database;
- new files, changed files and same-size changes (by time);
- deleted files kept 30 days, then gone;
- only the newest CARLINK_PC_KEEP_DB copies;
- --max-mb and batches;
- the safety stops (far fewer files, far fewer cases): they still copy what is new but move, delete or purge nothing; --allow-shrink;
- a file gone, swapped for a link or for a named pipe between the list and the pack; many such files fail the run;
- two folders that differ only in case;
- failures: a copy changed on the way, a damaged database, a failed ssh, a failure after prepare made its folder, too little disk, early set-up errors. Each exits 1 with the reason in last-failed.txt, saves nothing, and leaves no work folder (server or PC) and no lock;
- one run at a time (a stale lock is taken over);
- a CRLF server_part.sh (a Windows checkout) still runs on the server;
- OneDrive refused;
- the command line stays small;
- server_part.sh's refusals;
- staging's online copy;
- --status.
"""
from __future__ import annotations

import base64
import gzip
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PULL = REPO / "infra" / "pc-backup" / "pull_backup.sh"
PART = REPO / "infra" / "pc-backup" / "server_part.sh"
INSTANCE = "fake-instance"
FAILURES: list[str] = []
PASSED = [0]
SAFE = re.compile(r"[A-Za-z0-9_.@+=,() -]+", re.ASCII)


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def bash() -> str:
    # Git Bash on a Windows PC (never WSL's bash.exe); plain bash elsewhere.
    for cand in (r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash")):
        if cand and Path(cand).exists() and "System32" not in cand:
            return cand
    sys.exit("no bash")


def sh(p) -> str:
    """A path as bash sees it: /c/Users/... in Git Bash (a "C:" would break PATH lists)."""
    s = Path(p).as_posix()
    if os.name == "nt" and len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def unsh(s: str) -> Path:
    """Back from bash's /c/Users/... to a path this Python opens."""
    if os.name == "nt" and len(s) > 2 and s[0] == "/" and s[2] == "/":
        s = s[1].upper() + ":" + s[2:]
    return Path(s)


def make_db(path: Path, reports: int, age_s: int = 3600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, title TEXT)")
    db.executemany("INSERT INTO reports VALUES (?, ?)", [(f"r{i}", f"Made-up case {i}") for i in range(reports)])
    db.commit()
    db.close()
    t = time.time() - age_s
    os.utime(path, (t, t))


def write(path: Path, data: bytes, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


FAKE_GCLOUD = r"""#!/bin/bash
# A fake gcloud: `compute ssh` runs --command in the fake server's world,
# `compute scp` copies (INSTANCE:path = a path in that world).
set -uo pipefail
kind="$1 $2"; shift 2
args=() cmd=""
while [ $# -gt 0 ]; do
    case "$1" in
        --command) cmd=$2; shift 2 ;;
        --project=* | --zone=* | --account=* | --quiet) echo "flag $1" >>"$FAKE_LOG"; shift ;;
        *) args+=("$1"); shift ;;
    esac
done
mode=""
case "$cmd" in *" prepare "*) mode=prepare ;; *" pack "*) mode=pack ;; *" clean "*) mode=clean ;; esac
echo "$kind $mode ${args[*]}" >>"$FAKE_LOG"
[ "$kind" != "compute ssh" ] || echo "cmdlen ${#cmd}" >>"$FAKE_LOG"
if [ -n "${FAKE_FAIL:-}" ] && [[ "$kind $mode ${args[*]}" == *"$FAKE_FAIL"* ]]; then
    echo "fake gcloud: failing on purpose ($FAKE_FAIL)" >&2; exit 1
fi
here() { case "$1" in "$FAKE_INSTANCE":*) printf '%s' "${1#*:}" ;; *) printf '%s' "$1" ;; esac; }
case "$kind" in
    "compute ssh")
        [ "${args[0]}" = "$FAKE_INSTANCE" ] || { echo "wrong instance ${args[0]}" >&2; exit 3; }
        if [ "$mode" = pack ] && [ -n "${FAKE_BEFORE_PACK:-}" ]; then bash -c "$FAKE_BEFORE_PACK"; fi
        env -i PATH="$FAKE_SHIMS:$FAKE_SYS_PATH" HOME="$FAKE_HOME" SYSTEMROOT="${SYSTEMROOT:-}" \
            CARLINK_PC_NIGHTLY_DIR="$FAKE_NIGHTLY" CARLINK_PC_MIN_FREE_GB="${FAKE_MIN_FREE_GB:-0}" \
            FAKE_SERVER="$FAKE_SERVER" FAKE_PROD_LABEL="${FAKE_PROD_LABEL:-}" FAKE_BREAK_LIST="${FAKE_BREAK_LIST:-}" \
            bash -c "$cmd"
        ;;
    "compute scp")
        n=${#args[@]}; dest_arg=${args[$((n - 1))]}; remote_src=0
        for ((i = 0; i < n - 1; i++)); do case "${args[$i]}" in "$FAKE_INSTANCE":*) remote_src=$((remote_src + 1)) ;; esac; done
        if [ "$remote_src" -gt 1 ]; then
            echo "ERROR: (gcloud.compute.scp) Multiple remote sources not supported by PuTTY." >&2; exit 1
        fi
        dest=$(here "$dest_arg")
        for ((i = 0; i < n - 1; i++)); do
            src=$(here "${args[$i]}")
            if [ -d "$dest" ]; then out="$dest/$(basename "$src")"; else out="$dest"; fi
            cp "$src" "$out" || exit 1
            if [ -n "${FAKE_CORRUPT:-}" ] && [ "$(basename "$src")" = "$FAKE_CORRUPT" ]; then
                printf 'X' | dd of="$out" bs=1 seek=100 conv=notrunc 2>/dev/null
            fi
        done
        ;;
    *) echo "fake gcloud: $kind?" >&2; exit 2 ;;
esac
"""

SUDO_SHIM = """#!/bin/bash
[ "${1:-}" = -n ] && shift
exec "$@"
"""

DOCKER_SHIM = """#!/bin/bash
# docker volume inspect -f FORMAT NAME
[ "$1 $2" = "volume inspect" ] || exit 2
fmt=$4 name=$5
case "$name" in
    infra_bot_data) dir="$FAKE_SERVER/prod-vol" label="${FAKE_PROD_LABEL:-infra}" ;;
    carlink-staging_bot_data) dir="$FAKE_SERVER/staging-vol" label=carlink-staging ;;
    *) echo "Error: No such volume: $name" >&2; exit 1 ;;
esac
case "$fmt" in *Mountpoint*) echo "$dir" ;; *Labels*) echo "$label" ;; *) exit 2 ;; esac
"""


class World:
    def __init__(self, base: Path):
        self.base = base
        self.server = base / "server"
        self.vol = self.server / "prod-vol"
        self.nightly = self.server / "root-nightly"
        self.home = self.server / "home"
        self.pc = base / "pc" / "carlink-backups"
        self.shims = base / "shims"
        self.log = base / "gcloud.log"
        self.bin = base / "bin"
        for d in (self.vol, self.nightly, self.home, self.pc, self.shims, self.bin):
            d.mkdir(parents=True, exist_ok=True)
        executable(self.shims / "sudo", SUDO_SHIM)
        executable(self.shims / "docker", DOCKER_SHIM)
        # python3 on the fake server is this Python (Windows' python3 is a Store
        # placeholder); FAKE_BREAK_LIST makes the listing step fail.
        executable(self.shims / "python3", '#!/bin/bash\n'
                   'if [ -n "${FAKE_BREAK_LIST:-}" ] && [ "${1:-}" = - ] && [ $# -eq 3 ]; then exit 7; fi\n'
                   f'exec "{sh(sys.executable)}" "$@"\n')
        self.gcloud = base / "gcloud"
        executable(self.gcloud, FAKE_GCLOUD)
        shutil.copy(PULL, self.bin / "pull_backup.sh")
        shutil.copy(PART, self.bin / "server_part.sh")
        self.symlinks = self.tab_name = False
        # The volume.
        make_db(self.vol / "carlink.db", 4)
        write(self.vol / "carlink.db-wal", b"live wal")
        c1 = self.vol / "incidents" / "c1"
        write(c1 / "P01.jpg", os.urandom(3000))
        write(c1 / "P02.jpg", os.urandom(2500))
        write(c1 / "report.pdf", b"%PDF-1.4 made-up" * 50)
        write(c1 / ".health-12-ab.tmp", b"probe")
        write(c1 / "report.ab12cd.part.pdf", b"half a pdf")
        write(c1 / "photo#1.jpg", b"a name with #")
        write(self.vol / "incidents" / ".cache" / "x.jpg", b"hidden folder")
        write(self.vol / "intake" / "d1" / "P05.jpg", os.urandom(1200))
        write(self.vol / ".ratelimit" / "k.json", b"{}")
        write(self.vol / ".last_backup", b"{}")
        write(self.vol / "ai_derived" / "a.json", b"{}")
        write(self.vol / "tmp" / "half-upload.part", b"x" * 10)
        if os.name != "nt":
            write(c1 / "bad\tname.jpg", b"tab")
            write(c1 / "p01.jpg", b"same name as P01.jpg but for case")
            self.tab_name = True
        try:
            os.symlink(c1 / "P01.jpg", self.vol / "incidents" / "link.jpg")
            self.symlinks = True
        except OSError:
            pass  # no symlinks for this user (Windows): nothing to check there
        # The nightly copies: the newest by NAME wins, if at least 10 minutes old.
        make_db(self.nightly / "carlink-nightly-20261225-193001.db", 4)
        make_db(self.nightly / "carlink-nightly-20261224-193001.db", 3, age_s=60)
        write(self.nightly / "carlink-nightly-latest.db", b"not a copy name")
        make_db(self.nightly / "carlink-nightly-20261226-193001.db", 9, age_s=60)  # still being written
        self.young = self.nightly / "carlink-nightly-20261226-193001.db"

    def env(self, **extra) -> dict:
        e = dict(os.environ)
        for k in list(e):
            if k.startswith(("FAKE_", "CARLINK_PC_")):
                e.pop(k)
        e.update(
            GCLOUD=sh(self.gcloud), CARLINK_PC_BACKUP_DIR=sh(self.pc), CARLINK_PC_PYTHON=sh(sys.executable),
            FAKE_INSTANCE=INSTANCE, FAKE_LOG=sh(self.log), FAKE_SHIMS=sh(self.shims), FAKE_SYS_PATH="/usr/bin:/bin",
            FAKE_HOME=sh(self.home), FAKE_NIGHTLY=sh(self.nightly), FAKE_SERVER=sh(self.server),
        )
        (self.pc / "pc-backup.env").write_text(f"ACCOUNT=owner@example.invalid\nINSTANCE={INSTANCE}\n", encoding="utf-8")
        e.update({k: str(v) for k, v in extra.items()})
        return e

    def pull(self, *args: str, script: Path | None = None, **extra) -> subprocess.CompletedProcess:
        self.log.write_text("", encoding="utf-8")
        return subprocess.run([bash(), sh(script or self.bin / "pull_backup.sh"), *args], env=self.env(**extra),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)

    def part(self, *args: str) -> subprocess.CompletedProcess:
        cmd = (f'export PATH="{sh(self.shims)}:$PATH" HOME="{sh(self.home)}" CARLINK_PC_NIGHTLY_DIR="{sh(self.nightly)}" '
               f'CARLINK_PC_MIN_FREE_GB=0; bash "{sh(PART)}" ' + " ".join(f"'{a}'" for a in args))
        return subprocess.run([bash(), "-c", cmd], env=self.env(), capture_output=True, text=True, timeout=120)

    def mirror(self, env: str = "prod") -> dict[str, bytes]:
        root = self.pc / env / "files"
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def expected(self, vol: Path | None = None) -> dict[str, bytes]:
        """The rule, written out again: incidents/, plain files, no app state or temp names, names a PC holds."""
        vol = vol or self.vol
        out, seen = {}, set()
        for top, dirs, files in os.walk(vol / "incidents"):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(top, d)))
            for f in sorted(files):
                p = Path(top) / f
                rel = p.relative_to(vol).as_posix()
                if f.startswith(".") or f.endswith((".tmp", ".part", ".part.pdf")) or p.is_symlink():
                    continue
                if not all(SAFE.fullmatch(x) for x in rel.split("/")) or rel.lower() in seen:
                    continue
                seen.add(rel.lower())
                out[rel] = p.read_bytes()
        return out

    def leftovers(self) -> list[str]:
        work = self.home / ".carlink-pc-work"
        left = [p.name for p in work.iterdir()] if work.exists() else []
        for env in ("prod", "staging"):
            d = self.pc / env
            if d.exists():
                left += [p.name for p in d.iterdir() if p.name.startswith((".work-", ".lock"))]
        return left

    def status(self, name: str, env: str = "prod") -> str:
        f = self.pc / env / "status" / f"{name}.txt"
        return f.read_text(encoding="utf-8") if f.exists() else ""

    def dbs(self, env: str = "prod") -> list[str]:
        return sorted(p.name for p in (self.pc / env / "db").iterdir())


def first_and_steady(w: World) -> None:
    print("\n1. first copy, then a run with nothing new")
    r = w.pull()
    check(r.returncode == 0, "first run: exit 0", r.stdout[-1500:] + r.stderr[-800:])
    db = w.pc / "prod" / "db" / "carlink-nightly-20261225-193001.db"
    check(w.dbs() == [db.name] and db.read_bytes() == (w.nightly / db.name).read_bytes(),
          "the newest nightly by NAME that is 10+ minutes old, byte for byte (not the one still being written)",
          repr(w.dbs()))
    got, want = w.mirror(), w.expected()
    check(got == want and set(got) == {"incidents/c1/P01.jpg", "incidents/c1/P02.jpg", "incidents/c1/report.pdf"},
          "the files: incidents/ only; no app state, temp files, links or names a PC can't hold", f"got {sorted(got)}")
    skipped = 3 if w.tab_name else 1
    check(f"{skipped} skipped" in w.status("last-ok"), f"...the {skipped} odd name(s) counted as skipped", w.status("last-ok"))
    check("4 cases" in w.status("last-ok") and "3 files" in w.status("last-ok") and "3 fetched" in w.status("last-ok"),
          "last-ok.txt: cases, files, fetched", w.status("last-ok"))
    check(w.leftovers() == [], "no work folder on the server or the PC, no lock", repr(w.leftovers()))
    log = w.log.read_text(encoding="utf-8")
    check("flag --account=owner@example.invalid" in log and f"compute ssh prepare {INSTANCE}" in log,
          "gcloud gets the account from pc-backup.env and the instance")
    lens = [int(x) for x in re.findall(r"cmdlen (\d+)", log)]
    check(lens and max(lens) < 7000, f"the ssh command line stays small ({max(lens or [0])} characters, under 7000)")
    check(any((w.pc / "prod" / "logs").glob("pull-*.log")), "a log file")

    r = w.pull()
    log = w.log.read_text(encoding="utf-8")
    check(r.returncode == 0 and " 0 fetched" in w.status("last-ok"), "second run: exit 0, 0 fetched", w.status("last-ok"))
    check("want.txt" not in log and "files.tar" not in log and not re.search(r"/db\b", log),
          "...nothing packed, uploaded, or downloaded but the list", log[-600:])


def changes(w: World) -> None:
    print("\n2. new, changed (also same size) and deleted files; removed files kept 30 days")
    p01 = w.vol / "incidents" / "c1" / "P01.jpg"
    old_p01 = p01.read_bytes()
    write(w.vol / "incidents" / "c2" / "P01.jpg", os.urandom(2222))
    write(w.vol / "incidents" / "c1" / "report.pdf", b"%PDF-1.4 changed" * 60)
    write(p01, os.urandom(3000), mtime=time.time() + 120)  # same size, new content and time
    (w.vol / "incidents" / "c1" / "P02.jpg").unlink()
    os.utime(w.young, (time.time() - 3600, time.time() - 3600))  # the 26th's copy is finished now
    now = int(time.time())
    r = w.pull(CARLINK_PC_NOW=now)
    check(r.returncode == 0, "exit 0", r.stdout[-1500:] + r.stderr[-800:])
    check(w.mirror() == w.expected(), "the files match the server again: the new, the changed, the same-size change")
    check("3 fetched" in w.status("last-ok") and "1 moved aside" in w.status("last-ok") and "9 cases" in w.status("last-ok"),
          "last-ok.txt: 3 fetched, 1 moved aside, 9 cases", w.status("last-ok"))
    today = time.strftime("%Y%m%d", time.gmtime(now))
    kept = w.pc / "prod" / "removed" / today / "incidents" / "c1" / "P02.jpg"
    check(kept.exists(), f"the deleted file is in removed/{today}/, not gone")
    older = w.pc / "prod" / "removed" / today / "incidents" / "c1" / "P01.jpg"
    check(older.exists() and older.read_bytes() == old_p01 and "2 changed files' older versions kept" in w.status("last-ok"),
          f"a changed file's older version is kept in removed/{today}/ too", w.status("last-ok"))
    r = w.pull(CARLINK_PC_NOW=now + 29 * 86400)
    check(r.returncode == 0 and kept.exists(), "after 29 days it is still kept")
    r = w.pull(CARLINK_PC_NOW=now + 31 * 86400)
    check(r.returncode == 0 and not (w.pc / "prod" / "removed" / today).exists(), "after 31 days removed/<day> is deleted",
          r.stdout[-500:])
    make_db(w.nightly / "carlink-nightly-20261227-193001.db", 9)
    r = w.pull(CARLINK_PC_KEEP_DB=2)
    check(r.returncode == 0 and w.dbs() == ["carlink-nightly-20261226-193001.db", "carlink-nightly-20261227-193001.db"],
          "only the newest CARLINK_PC_KEEP_DB copies stay", r.stdout[-500:])

    print("\n3. --max-mb and batches")
    for i in range(3):
        write(w.vol / "incidents" / "c3" / f"P0{i}.jpg", os.urandom(3000))
    r = w.pull(CARLINK_PC_MAX_BYTES=4000)
    check(r.returncode == 0 and "1 fetched" in w.status("last-ok") and "2 still to fetch" in w.status("last-ok"),
          "a cap fetches part (at least one file) and says how many are left", w.status("last-ok"))
    r = w.pull(CARLINK_PC_BATCH_BYTES=3500)
    log = w.log.read_text(encoding="utf-8")
    check(r.returncode == 0 and w.mirror() == w.expected() and log.count("compute ssh pack") == 2,
          "the next run fetches the rest, in batches (2 packs)", log[-400:])


def shrink(w: World) -> None:
    print("\n4. the safety stops (new data still saved; nothing deleted or moved aside; a hold until --allow-shrink)")
    bulk = w.vol / "incidents" / "bulk"
    for i in range(30):
        write(bulk / f"F{i:02d}.jpg", os.urandom(100))
    check(w.pull().returncode == 0 and w.mirror() == w.expected(), "30 more files copied")
    hold = w.pc / "prod" / "status" / "hold.txt"
    today = time.strftime("%Y%m%d", time.gmtime())
    for i in range(25):
        (bulk / f"F{i:02d}.jpg").unlink()
    write(w.vol / "incidents" / "c8" / "P01.jpg", os.urandom(600))
    p01 = w.vol / "incidents" / "c1" / "P01.jpg"
    good = p01.read_bytes()
    write(p01, b"")  # a failing disk: the file is there but empty
    before = w.mirror()
    r = w.pull()
    got = w.mirror()
    check(r.returncode == 1 and "25 fewer than here" in w.status("last-failed") and "safety stop" in w.status("last-failed")
          and "--allow-shrink" in w.status("last-failed") and hold.exists(),
          "25 files gone at once: exit 1, a safety stop, on hold", w.status("last-failed"))
    check(all(k in got for k in before) and "incidents/c8/P01.jpg" in got,
          "...nothing moved aside, but the new file is still fetched", repr(sorted(set(before) - set(got))))
    older = w.pc / "prod" / "removed" / today / "incidents" / "c1" / "P01.jpg"
    check(older.exists() and older.read_bytes() == good, "...the emptied file's good version is kept in removed/")
    r = w.pull()
    check(r.returncode == 1 and "on hold since" in w.status("last-failed") and all(k in w.mirror() for k in before),
          "the next run (nothing new): still a safety stop, still nothing moved", w.status("last-failed"))
    st = subprocess.run([bash(), sh(w.bin / "pull_backup.sh"), "--status"], env=w.env(), capture_output=True, text=True,
                        timeout=60)
    check("ON HOLD" in st.stdout, "--status says it is on hold", st.stdout)
    r = w.pull("--allow-shrink")
    check(r.returncode == 0 and w.mirror() == w.expected() and "25 moved aside" in w.status("last-ok") and not hold.exists(),
          "--allow-shrink: moved aside, the hold cleared", w.status("last-ok") + r.stdout[-400:])
    check(w.pull().returncode == 0, "...and normal runs again")

    make_db(w.nightly / "carlink-nightly-20261228-193001.db", 20)
    check(w.pull().returncode == 0, "a copy with 20 cases")
    make_db(w.nightly / "carlink-nightly-20261229-193001.db", 3)
    (bulk / "F25.jpg").unlink()  # one file deleted too: it must not move while stopped
    write(w.vol / "incidents" / "c8" / "P02.jpg", os.urandom(500))
    before = w.dbs()
    r = w.pull(FAKE_FAIL="files.tar")
    check(r.returncode == 1 and "fetching the files failed" in w.status("last-failed") and hold.exists(),
          "far fewer cases, then the run fails before its end: still on hold", w.status("last-failed"))
    r = w.pull(CARLINK_PC_KEEP_DB=1)
    check(r.returncode == 1 and "has 3 cases, the last one here 20" in w.status("last-failed") and hold.exists(),
          "...the next run (the small copy is already here): a safety stop, on hold", w.status("last-failed"))
    check(w.dbs() == sorted(before + ["carlink-nightly-20261229-193001.db"]),
          "...the new copy is kept and no older copy deleted (even with KEEP_DB=1)", repr(w.dbs()))
    check("incidents/bulk/F25.jpg" in w.mirror(), "...and the deleted file not moved aside")
    r = w.pull(CARLINK_PC_KEEP_DB=1)
    check(r.returncode == 1 and "on hold since" in w.status("last-failed") and len(w.dbs()) == len(before) + 1,
          "a rerun on the same copy: still stopped (the small copy is no new yardstick)", w.status("last-failed"))
    make_db(w.nightly / "carlink-nightly-20261229-213001.db", 3)
    r = w.pull(CARLINK_PC_KEEP_DB=1)
    check(r.returncode == 1 and "on hold since" in w.status("last-failed") and len(w.dbs()) == len(before) + 2,
          "the next small nightly: still stopped, every copy kept", w.status("last-failed"))
    grace = w.pc / "prod" / "status" / "hold-cleared.txt"
    held = w.dbs()
    r = w.pull("--allow-shrink", CARLINK_PC_KEEP_DB=1)
    check(r.returncode == 0 and "carlink-nightly-20261229-213001.db" in w.dbs() and not hold.exists()
          and "incidents/bulk/F25.jpg" not in w.mirror(), "--allow-shrink: a normal run again", w.status("last-ok"))
    check(w.dbs() == held and grace.exists() and "Old copies kept" in w.status("last-ok"),
          "...but for 30 days after clearing a hold no copy is deleted (a mistaken --allow-shrink)", repr(w.dbs()))
    r = w.pull(CARLINK_PC_KEEP_DB=1, CARLINK_PC_NOW=int(time.time()) + 31 * 86400)
    check(r.returncode == 0 and len(w.dbs()) == 1 and not grace.exists(), "...31 days later the normal clean-up is back",
          repr(w.dbs()) + r.stdout[-300:])
    for i in range(26, 30):
        (bulk / f"F{i:02d}.jpg").unlink()
    for i in range(30):
        write(w.vol / "incidents" / "bulk2" / f"G{i:02d}.jpg", os.urandom(50))
    check(w.pull().returncode == 0, "30 more")
    stamp = w.pc / "prod" / "removed" / "20000101"
    write(stamp / "old.jpg", b"x")
    for i in range(30):
        (w.vol / "incidents" / "bulk2" / f"G{i:02d}.jpg").unlink()
    r = w.pull()
    check(r.returncode == 1 and stamp.exists(), "after a safety stop even old removed/ days are not purged")
    check(w.pull("--allow-shrink").returncode == 0 and stamp.exists(), "...nor on the run that clears the hold")
    r = w.pull(CARLINK_PC_NOW=int(time.time()) + 31 * 86400)
    check(r.returncode == 0 and not stamp.exists(), "...they go 30 days later", r.stdout[-300:])


def races(w: World) -> None:
    print("\n5. the server changes between the list and the pack")
    gone = w.vol / "incidents" / "c4" / "P01.jpg"
    write(gone, os.urandom(800))
    write(w.vol / "incidents" / "c4" / "P02.jpg", os.urandom(900))
    r = w.pull(FAKE_BEFORE_PACK=f'rm -f "{sh(gone)}"')
    check(r.returncode == 0 and "incidents/c4/P02.jpg" in w.mirror() and "incidents/c4/P01.jpg" not in w.mirror(),
          "a file gone before the pack: the run still succeeds with the rest", r.stdout[-600:])
    check("1 to fetch again" in w.status("last-ok"), "...and says 1 to fetch again", w.status("last-ok"))
    r = w.pull()
    check(r.returncode == 0 and " 0 fetched" in w.status("last-ok") and "again" not in w.status("last-ok"),
          "next run: nothing missing any more", w.status("last-ok"))
    many = [w.vol / "incidents" / "c9" / f"P{i:02d}.jpg" for i in range(8)]
    for f in many:
        write(f, os.urandom(300))
    rm_seven = " ; ".join(f'rm -f "{sh(f)}"' for f in many[:7])
    (w.vol / "incidents" / "c4" / "P02.jpg").unlink()  # deleted on the server: must not move while stopped
    stamp = w.pc / "prod" / "removed" / "20000101"
    write(stamp / "old.jpg", b"x")
    make_db(w.nightly / "carlink-nightly-20261229-223001.db", 20)  # a new copy: the older ones must all stay
    dbs = sorted(w.dbs() + ["carlink-nightly-20261229-223001.db"])
    r = w.pull(FAKE_BEFORE_PACK=rm_seven, CARLINK_PC_KEEP_DB=1)
    failed = w.status("last-failed")
    check(r.returncode == 1 and "7 of 8 fetched files still differ" in failed and "--allow-shrink" not in failed
          and not (w.pc / "prod" / "status" / "hold.txt").exists(),
          "many fetched files that don't match the list: exit 1 (not 'ok' forever), no hold", failed)
    check(w.dbs() == dbs and stamp.exists() and "incidents/c4/P02.jpg" in w.mirror(),
          "...the new database copy saved, none deleted, nothing moved aside, no removed/ day purged", repr(w.dbs()))
    check(w.pull().returncode == 0 and not stamp.exists() and "incidents/c4/P02.jpg" not in w.mirror(),
          "...and a normal run after")
    if hasattr(os, "mkfifo"):
        pipe = w.vol / "incidents" / "c10" / "P01.jpg"
        write(pipe, os.urandom(400))
        swap = f'rm -f "{sh(pipe)}" && mkfifo "{sh(pipe)}"'
        try:
            r = w.pull(FAKE_BEFORE_PACK=swap)
            check(r.returncode == 0 and "incidents/c10/P01.jpg" not in w.mirror(),
                  "a named pipe in a listed file's place: no hang, not copied", r.stdout[-400:])
        except subprocess.TimeoutExpired:
            check(False, "a named pipe in a listed file's place: the run hung")
        pipe.unlink()
        check(w.pull().returncode == 0, "...and a normal run after")
    if os.name != "nt":
        write(w.vol / "incidents" / "CaseX" / "P01.jpg", b"upper")
        write(w.vol / "incidents" / "casex" / "P02.jpg", b"lower")
        r = w.pull()
        got = w.mirror()
        check(r.returncode == 0 and "incidents/CaseX/P01.jpg" in got and "incidents/casex/P02.jpg" in got,
              "two folders that differ only in case: both files fetched", repr(sorted(got)[-4:]))
        write(w.vol / "incidents" / "CASEX" / "P03.jpg", b"third spelling")
        r = w.pull()
        check(r.returncode == 0 and " 1 fetched" in w.status("last-ok") and " 0 moved aside" in w.status("last-ok")
              and {"incidents/CaseX/P01.jpg", "incidents/casex/P02.jpg"} <= set(w.mirror()),
              "...a third spelling later: it is fetched and nothing else moves", w.status("last-ok"))
    if w.symlinks and hasattr(os, "O_NOFOLLOW"):
        secret = w.server / "outside"
        write(secret / "P01.jpg", b"NOT CARLINK'S")
        c5 = w.vol / "incidents" / "c5"
        write(c5 / "P01.jpg", b"carlink photo")
        swap = f'mv "{sh(c5)}" "{sh(c5)}.real" && ln -s "{sh(secret)}" "{sh(c5)}"'
        r = w.pull(FAKE_BEFORE_PACK=swap)
        got = w.mirror()
        check(r.returncode == 0 and b"NOT CARLINK'S" not in b"".join(got.values()),
              "a folder swapped for a link before the pack is not followed out of the volume", r.stdout[-400:])
        (w.vol / "incidents" / "c5").unlink()
        shutil.move(str(c5) + ".real", c5)
        check(w.pull().returncode == 0 and w.mirror() == w.expected(), "...and the real file comes next run")


def failures(w: World) -> None:
    print("\n6. failures: exit 1, the reason, nothing saved, nothing left behind")
    make_db(w.nightly / "carlink-nightly-20261230-193001.db", 21)
    before = w.dbs()
    r = w.pull(FAKE_CORRUPT="db")
    check(r.returncode == 1 and "checksum" in w.status("last-failed") and w.dbs() == before,
          "a database copy changed on the way: exit 1, checksum, nothing saved", w.status("last-failed"))
    check(w.leftovers() == [], "...no work folder left (server or PC), no lock", repr(w.leftovers()))
    write(w.vol / "incidents" / "c6" / "P09.jpg", os.urandom(999))
    r = w.pull(FAKE_CORRUPT="files.tar")
    check(r.returncode == 1 and "files changed on the way" in w.status("last-failed"), "a files.tar changed on the way: exit 1",
          w.status("last-failed"))
    r = w.pull(FAKE_CORRUPT="manifest.tsv")
    check(r.returncode == 1 and "file list changed on the way" in w.status("last-failed"),
          "a file list changed on the way: exit 1 (it decides what moves aside)", w.status("last-failed"))
    check(w.leftovers() == [], "...nothing left behind", repr(w.leftovers()))
    r = w.pull()
    check(r.returncode == 0 and not w.status("last-failed") and w.mirror() == w.expected(),
          "the next good run fetches it and clears last-failed.txt", r.stdout[-500:])

    bad_db = w.nightly / "carlink-nightly-20261231-193001.db"
    write(bad_db, b"SQLite format 3\x00" + os.urandom(4096), mtime=time.time() - 3600)
    r = w.pull()
    check(r.returncode == 1 and "failed its check" in w.status("last-failed"), "a damaged database: exit 1",
          w.status("last-failed") + r.stdout[-400:])
    check(bad_db.name not in w.dbs(), "...not saved")
    bad_db.unlink()

    r = w.pull(FAKE_FAIL="compute ssh prepare")
    check(r.returncode == 1 and "prepare step failed" in w.status("last-failed"), "ssh fails: exit 1 with the reason",
          w.status("last-failed"))
    r = w.pull(FAKE_FAIL="manifest.tsv")
    check(r.returncode == 1 and "downloading the file list failed" in w.status("last-failed") and w.leftovers() == [],
          "a download fails (behind the progress filter): exit 1, nothing left behind", w.status("last-failed"))
    r = w.pull(FAKE_BREAK_LIST="1")
    check(r.returncode == 1 and w.leftovers() == [],
          "prepare fails after making its folder: exit 1, and the folder (with its database copy) is gone",
          repr(w.leftovers()))
    r = w.pull(FAKE_MIN_FREE_GB="100000000")
    check(r.returncode == 1 and "free on the server" in r.stdout + r.stderr, "too little disk on the server: refused",
          r.stdout[-400:])
    r = w.pull(FAKE_PROD_LABEL="solv")
    check(r.returncode == 1 and "belongs to 'solv'" in r.stdout + r.stderr,
          "a volume whose compose label isn't production's is refused", r.stdout[-400:])

    env = w.env()
    (w.pc / "pc-backup.env").write_text("PROJECT=x\n", encoding="utf-8")
    r = subprocess.run([bash(), sh(w.bin / "pull_backup.sh")], env=env, capture_output=True, text=True, timeout=60)
    check(r.returncode == 1 and "no ACCOUNT=" in w.status("last-failed") and w.leftovers() == [],
          "no ACCOUNT=: exit 1, recorded, no lock left", w.status("last-failed"))
    r = w.pull(CARLINK_PC_BACKUP_DIR=sh(w.base / "OneDrive" / "carlink-backups"))
    check(r.returncode == 1 and "OneDrive" in r.stderr and not (w.base / "OneDrive").exists(),
          "a folder inside OneDrive is refused (nothing made there)", r.stderr)

    lock = w.pc / "prod" / ".lock"
    lock.mkdir()
    r = w.pull()
    check(r.returncode == 1 and "another copy is running" in r.stdout and lock.exists(),
          "one run at a time; the other run's lock is left alone")
    old = time.time() - 7 * 3600
    os.utime(lock, (old, old))
    r = w.pull()
    check(r.returncode == 0 and not lock.exists(), "a lock older than 6 hours is taken over", r.stdout[-400:])
    stray = w.pc / "prod" / ".work-abc123"
    write(stray / "db", b"a copy left by a run killed half-way")
    r = w.pull()
    check(r.returncode == 0 and not stray.exists(), "a work folder left by a killed run is deleted by the next one")


def crlf_and_refusals(w: World) -> None:
    print("\n7. a CRLF checkout, and server_part.sh's refusals")
    crlf = w.base / "crlf-bin"
    crlf.mkdir()
    shutil.copy(PULL, crlf / "pull_backup.sh")
    (crlf / "server_part.sh").write_bytes(PART.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    write(w.vol / "incidents" / "c7" / "P01.jpg", os.urandom(700))
    r = w.pull(script=crlf / "pull_backup.sh")
    check(r.returncode == 0 and "incidents/c7/P01.jpg" in w.mirror(), "a server_part.sh with CRLF line ends still runs",
          r.stdout[-600:] + r.stderr[-300:])
    check("MSYS_NO_PATHCONV" not in PULL.read_text(encoding="utf-8").replace("Not MSYS_NO_PATHCONV", ""),
          "pull_backup.sh never sets MSYS_NO_PATHCONV (gcloud's launcher needs its own path rewritten)")
    payload = base64.b64encode(gzip.compress(PART.read_bytes().replace(b"\r", b""), 9))
    check(len(payload) < 6500, f"the packed server_part.sh is {len(payload)} characters (under 6500)")
    # bash 5 (the server, CI) runs an EXIT trap fired by set -e after the
    # function's locals are gone, so a trap naming one cleans nothing. Git
    # Bash here is 4.4 and can't show it: check the source instead.
    for script in (PART, PULL):
        text = script.read_text(encoding="utf-8")
        local_names = {n for decl in re.findall(r"^\s*local\s+([^\n;#]+)", text, re.M)
                       for n in re.findall(r"([A-Za-z_]\w*)(?:=\S*)?", decl)}
        traps = re.findall(r"^\s*trap\s+'([^']*)'\s+EXIT", text, re.M)
        traps += [m for fn in re.findall(r"^\s*trap\s+(\w+)\s+EXIT", text, re.M)
                  for m in re.findall(rf"^{fn}\(\) \{{\n(.*?)^\}}", text, re.M | re.S)]
        named = sorted({n for t in traps for n in re.findall(r"\$\{?([A-Za-z_]\w*)", t)} & local_names
                       - {"rc"})
        check(traps and not named, f"{script.name}'s EXIT trap uses no function's local variable", repr(named))

    r = w.part("prepare", "prod")
    work_sh = next((line.split("=", 1)[1] for line in r.stdout.splitlines() if line.startswith("WORK=")), "")
    work = unsh(work_sh) if work_sh else Path("/nonexistent")
    check(r.returncode == 0 and work.is_dir(), "prepare prints its work folder", r.stdout + r.stderr)
    (work / "want.txt").write_text("incidents/c1/P01.jpg\n../../etc/passwd\n", encoding="utf-8")
    r = w.part("pack", "prod", work_sh)
    check(r.returncode != 0 and "not in this run's list" in r.stderr and not (work / "files.tar").exists(),
          "pack refuses a path the run's list doesn't name ('..')", r.stderr)
    for bad in ("tmp/half-upload.part", "intake/d1/P05.jpg", ".last_backup"):
        (work / "want.txt").write_text(bad + "\n", encoding="utf-8")
        r = w.part("pack", "prod", work_sh)
        check(r.returncode != 0 and not (work / "files.tar").exists(), f"...or one it left out ({bad})", r.stderr)
    other = w.home / ".carlink-pc-work" / "not-mine"
    other.mkdir()
    for target in (sh(other), sh(w.home), "/etc"):
        r = w.part("clean", target)
        check(r.returncode != 0 and "not a work folder" in r.stderr, f"clean refuses {target.rsplit('/', 1)[-1] or target}",
              r.stderr)
    check(other.exists(), "...and deletes nothing")
    other.rmdir()
    r = w.part("clean", work_sh)
    check(r.returncode == 0 and not work.exists(), "clean removes its own work folder")
    r = w.part("prepare", "solv")
    check(r.returncode != 0 and "prod or staging" in r.stderr, "an env other than prod/staging is refused")


def staging_and_status(w: World) -> None:
    print("\n8. staging (an online copy of the live file) and --status")
    svol = w.server / "staging-vol"
    make_db(svol / "carlink.db", 2)
    write(svol / "incidents" / "s1" / "P01.jpg", os.urandom(500))
    r = w.pull("--env", "staging")
    check(r.returncode == 0, "staging run: exit 0", r.stdout[-1200:] + r.stderr[-600:])
    copies = list((w.pc / "staging" / "db").glob("carlink-staging-*.db"))
    check(len(copies) == 1 and "2 cases" in w.status("last-ok", "staging"), "one checked staging copy, 2 cases",
          w.status("last-ok", "staging"))
    check(w.mirror("staging") == w.expected(svol), "staging's files, in their own folder")
    check(w.leftovers() == [], "nothing left behind", repr(w.leftovers()))
    r = subprocess.run([bash(), sh(w.bin / "pull_backup.sh"), "--status"], env=w.env(), capture_output=True, text=True,
                       timeout=60)
    check(r.returncode == 0 and "last-ok:" in r.stdout and "last-failed: never" in r.stdout,
          "--status: the last good copy, no failure", r.stdout)
    r = subprocess.run([bash(), sh(w.bin / "pull_backup.sh"), "--env"], env=w.env(), capture_output=True, text=True,
                       timeout=60)
    check(r.returncode == 1 and "usage" in r.stderr, "--env with nothing after it: usage, exit 1")


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="pc-backup-test-"))
    try:
        w = World(base)
        for section in (first_and_steady, changes, shrink, races, failures, crlf_and_refusals, staging_and_status):
            try:
                section(w)
            except Exception as exc:  # a crash is a failure, not a pass
                import traceback

                traceback.print_exc()
                check(False, f"{section.__name__} crashed: {exc}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
