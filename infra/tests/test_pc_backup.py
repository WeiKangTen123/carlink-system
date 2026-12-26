#!/usr/bin/env python3
"""infra/pc-backup/ (the owner's PC copy of production's backup), end to end
without a server, gcloud, Docker or root.

    python infra/tests/test_pc_backup.py

pull_backup.sh runs for real against a fake server: a folder with a data
"volume" (a real SQLite database, photos, PDFs, the live -wal, tmp/, a
link, a name with a tab) and a nightly folder of real SQLite copies.
Shims in the fake server's PATH: sudo (runs the command), docker (volume
inspect: the folder and its compose label). A fake gcloud runs
`compute ssh --command` with bash in that world and does `compute scp` as
plain copies; it can fail a step or flip a byte on the way. Checked: the
first copy (the newest nightly by name, byte for byte; every file but the
live database, tmp/, links and the unlistable name); a second run fetches
nothing; new, changed and deleted files; removed files kept 30 days, then
deleted; only the newest 30 (CARLINK_PC_KEEP_DB) database copies; a copy
changed on the way, a damaged database, a failed ssh: exit 1 with the
reason in last-failed.txt and nothing saved; no work folder left on the
server or the PC and no lock, after a success or a failure; one run at a
time (a stale lock is taken over); the volume's compose label checked;
staging's online copy; server_part.sh's refusals (a path not in the run's
list, "..", a folder it didn't make); --status.
"""
from __future__ import annotations

import os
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


def make_db(path: Path, reports: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE reports (id TEXT PRIMARY KEY, title TEXT)")
    db.executemany("INSERT INTO reports VALUES (?, ?)", [(f"r{i}", f"Made-up case {i}") for i in range(reports)])
    db.commit()
    db.close()


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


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
echo "$kind ${args[*]}" >>"$FAKE_LOG"
if [ -n "${FAKE_FAIL:-}" ] && [[ "$kind $cmd ${args[*]}" == *"$FAKE_FAIL"* ]]; then
    echo "fake gcloud: failing on purpose ($FAKE_FAIL)" >&2; exit 1
fi
here() { case "$1" in "$FAKE_INSTANCE":*) printf '%s' "${1#*:}" ;; *) printf '%s' "$1" ;; esac; }
case "$kind" in
    "compute ssh")
        [ "${args[0]}" = "$FAKE_INSTANCE" ] || { echo "wrong instance ${args[0]}" >&2; exit 3; }
        env -i PATH="$FAKE_SHIMS:$FAKE_SYS_PATH" HOME="$FAKE_HOME" SYSTEMROOT="${SYSTEMROOT:-}" \
            CARLINK_PC_NIGHTLY_DIR="$FAKE_NIGHTLY" FAKE_SERVER="$FAKE_SERVER" FAKE_PROD_LABEL="${FAKE_PROD_LABEL:-}" \
            bash -c "$cmd"
        ;;
    "compute scp")
        n=${#args[@]}; dest=$(here "${args[$((n - 1))]}")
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
        for d in (self.vol, self.nightly, self.home, self.pc, self.shims):
            d.mkdir(parents=True, exist_ok=True)
        executable(self.shims / "sudo", SUDO_SHIM)
        executable(self.shims / "docker", DOCKER_SHIM)
        # python3 on the fake server is this Python (Windows' python3 is a Store placeholder).
        executable(self.shims / "python3", f'#!/bin/bash\nexec "{sh(sys.executable)}" "$@"\n')
        self.gcloud = base / "gcloud"
        executable(self.gcloud, FAKE_GCLOUD)
        (self.pc / "pc-backup.env").write_text("ACCOUNT=owner@example.invalid\n", encoding="utf-8")
        # The volume.
        make_db(self.vol / "carlink.db", 4)
        write(self.vol / "carlink.db-wal", b"live wal")
        write(self.vol / "incidents" / "c1" / "P01.jpg", os.urandom(3000))
        write(self.vol / "incidents" / "c1" / "report.pdf", b"%PDF-1.4 made-up" * 50)
        write(self.vol / "intake" / "d1" / "P02.jpg", os.urandom(1200))
        write(self.vol / "tmp" / "half-upload.part", b"x" * 10)
        try:
            write(self.vol / "incidents" / "c1" / "bad\tname.jpg", b"tab")
            self.tab_name = True
        except OSError:
            self.tab_name = False  # Windows allows no tab in a name: nothing to skip there
        try:
            os.symlink(self.vol / "incidents" / "c1" / "P01.jpg", self.vol / "incidents" / "link.jpg")
        except OSError:
            pass  # no symlinks for this user (Windows): nothing to check there
        # The nightly copies (the newest by name wins, not by file time).
        make_db(self.nightly / "carlink-nightly-20261225-193001.db", 4)
        make_db(self.nightly / "carlink-nightly-20261224-193001.db", 3)
        os.utime(self.nightly / "carlink-nightly-20261224-193001.db", (time.time() + 60, time.time() + 60))
        write(self.nightly / "carlink-nightly-latest.db", b"not a copy name")

    def env(self, **extra) -> dict:
        e = dict(os.environ)
        sys_path = "/usr/bin:/bin"
        e.update(
            GCLOUD=sh(self.gcloud), CARLINK_PC_BACKUP_DIR=sh(self.pc), CARLINK_PC_PYTHON=sh(sys.executable),
            FAKE_INSTANCE=INSTANCE, FAKE_LOG=sh(self.log), FAKE_SHIMS=sh(self.shims), FAKE_SYS_PATH=sys_path,
            FAKE_HOME=sh(self.home), FAKE_NIGHTLY=sh(self.nightly), FAKE_SERVER=sh(self.server),
        )
        (self.pc / "pc-backup.env").write_text(f"ACCOUNT=owner@example.invalid\nINSTANCE={INSTANCE}\n", encoding="utf-8")
        for k in ("FAKE_FAIL", "FAKE_CORRUPT", "FAKE_PROD_LABEL", "CARLINK_PC_NOW", "CARLINK_PC_KEEP_DB"):
            e.pop(k, None)
        e.update({k: str(v) for k, v in extra.items()})
        return e

    def pull(self, *args: str, **extra) -> subprocess.CompletedProcess:
        self.log.write_text("", encoding="utf-8")
        return subprocess.run([bash(), sh(PULL), *args], env=self.env(**extra), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300)

    def part(self, *args: str) -> subprocess.CompletedProcess:
        env = self.env()
        cmd = (f'export PATH="{sh(self.shims)}:$PATH" HOME="{sh(self.home)}" CARLINK_PC_NIGHTLY_DIR="{sh(self.nightly)}"; '
               f'bash "{sh(PART)}" ' + " ".join(f"'{sh(a) if a.startswith(('/', 'C:', 'c:')) or os.sep in a else a}'"
                                                for a in args))
        return subprocess.run([bash(), "-c", cmd], env=env, capture_output=True, text=True, timeout=120)

    def mirror(self, env: str = "prod") -> dict[str, bytes]:
        root = self.pc / env / "files"
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    def expected(self, vol: Path | None = None) -> dict[str, bytes]:
        vol = vol or self.vol
        out = {}
        for p in vol.rglob("*"):
            rel = p.relative_to(vol).as_posix()
            if p.is_symlink() or not p.is_file() or rel.startswith("tmp/") or rel == "carlink.db" \
                    or rel.startswith("carlink.db-") or "\t" in rel:
                continue
            out[rel] = p.read_bytes()
        return out

    def leftovers(self) -> list[str]:
        work = self.home / ".carlink-pc-work"
        left = [p.name for p in work.iterdir()] if work.exists() else []
        left += [p.name for p in self.home.glob(".carlink-pc-part-*")]
        for env in ("prod", "staging"):
            d = self.pc / env
            if d.exists():
                left += [p.name for p in d.iterdir() if p.name.startswith((".work-", ".lock"))]
        return left

    def status(self, name: str, env: str = "prod") -> str:
        f = self.pc / env / "status" / f"{name}.txt"
        return f.read_text(encoding="utf-8") if f.exists() else ""


def first_and_steady(w: World) -> None:
    print("\n1. first copy, then a run with nothing new")
    r = w.pull()
    check(r.returncode == 0, "first run: exit 0", r.stdout[-1500:] + r.stderr[-800:])
    db = w.pc / "prod" / "db" / "carlink-nightly-20261225-193001.db"
    check(db.exists() and db.read_bytes() == (w.nightly / db.name).read_bytes(),
          "the newest nightly by NAME, byte for byte (not the one with the newer file time)",
          repr([p.name for p in (w.pc / "prod" / "db").iterdir()]))
    check(not (w.pc / "prod" / "db" / "carlink-nightly-latest.db").exists(), "a file not named like a copy is ignored")
    got, want = w.mirror(), w.expected()
    check(got == want, "the files: every one but the live database, tmp/, links and the name with a tab",
          f"got {sorted(got)} want {sorted(want)}")
    check("bad\tname.jpg" not in " ".join(got), "...the name with a tab is left out")
    check("4 cases" in w.status("last-ok") and "3 files" in w.status("last-ok") and "3 fetched" in w.status("last-ok"),
          "last-ok.txt: cases, files, fetched", w.status("last-ok"))
    if w.tab_name:
        check("1 skipped" in r.stdout, "the skipped name is counted", r.stdout[-600:])
    check(w.leftovers() == [], "no work folder on the server or the PC, no lock", repr(w.leftovers()))
    log = w.log.read_text(encoding="utf-8")
    check("flag --account=owner@example.invalid" in log and f"compute ssh {INSTANCE}" in log,
          "gcloud gets the account from pc-backup.env and the instance")
    check(any((w.pc / "prod" / "logs").glob("pull-*.log")), "a log file")

    r = w.pull()
    check(r.returncode == 0 and "0 fetched" in w.status("last-ok"), "second run: exit 0, 0 fetched", w.status("last-ok"))
    log = w.log.read_text(encoding="utf-8")
    check("want.txt" not in log and "files.tar" not in log, "...and nothing packed or uploaded", log[-400:])
    check(len(list((w.pc / "prod" / "db").iterdir())) == 1, "...the same copy is not stored twice")


def changes(w: World) -> None:
    print("\n2. new, changed and deleted files; removed files kept 30 days")
    write(w.vol / "incidents" / "c2" / "P01.jpg", os.urandom(2222))
    write(w.vol / "incidents" / "c1" / "report.pdf", b"%PDF-1.4 changed" * 60)
    (w.vol / "intake" / "d1" / "P02.jpg").unlink()
    make_db(w.nightly / "carlink-nightly-20261226-193001.db", 5)
    now = int(time.time())
    r = w.pull(CARLINK_PC_NOW=now)
    check(r.returncode == 0, "exit 0", r.stdout[-1500:] + r.stderr[-800:])
    check(w.mirror() == w.expected(), "the files match the server again (new and changed fetched)")
    check("2 fetched" in w.status("last-ok") and "1 moved aside" in w.status("last-ok") and "5 cases" in w.status("last-ok"),
          "last-ok.txt: 2 fetched, 1 moved aside, 5 cases", w.status("last-ok"))
    today = time.strftime("%Y%m%d", time.gmtime(now))
    kept = w.pc / "prod" / "removed" / today / "intake" / "d1" / "P02.jpg"
    check(kept.exists(), f"the deleted file is in removed/{today}/, not gone")
    check(not (w.pc / "prod" / "files" / "intake").exists(), "...and its empty folders are tidied away")
    r = w.pull(CARLINK_PC_NOW=now + 29 * 86400)
    check(r.returncode == 0 and kept.exists(), "after 29 days it is still kept")
    r = w.pull(CARLINK_PC_NOW=now + 31 * 86400)
    check(r.returncode == 0 and not kept.parent.parent.parent.exists(), "after 31 days removed/<day> is deleted",
          r.stdout[-500:])
    check(sorted(p.name for p in (w.pc / "prod" / "db").iterdir())
          == ["carlink-nightly-20261225-193001.db", "carlink-nightly-20261226-193001.db"], "two database copies now")
    make_db(w.nightly / "carlink-nightly-20261227-193001.db", 5)
    r = w.pull(CARLINK_PC_KEEP_DB=2)
    check(r.returncode == 0 and sorted(p.name for p in (w.pc / "prod" / "db").iterdir())
          == ["carlink-nightly-20261226-193001.db", "carlink-nightly-20261227-193001.db"],
          "only the newest CARLINK_PC_KEEP_DB copies stay", r.stdout[-500:])


def failures(w: World) -> None:
    print("\n3. failures: exit 1, the reason, nothing saved, nothing left behind")
    make_db(w.nightly / "carlink-nightly-20261228-193001.db", 6)
    before = sorted(p.name for p in (w.pc / "prod" / "db").iterdir())
    r = w.pull(FAKE_CORRUPT="db")
    check(r.returncode == 1 and "checksum" in w.status("last-failed"), "a database copy changed on the way: exit 1, checksum",
          w.status("last-failed") + r.stdout[-500:])
    check(sorted(p.name for p in (w.pc / "prod" / "db").iterdir()) == before, "...nothing saved")
    check(w.leftovers() == [], "...no work folder left (server or PC), no lock", repr(w.leftovers()))

    write(w.vol / "incidents" / "c3" / "P09.jpg", os.urandom(999))
    r = w.pull(FAKE_CORRUPT="files.tar")
    check(r.returncode == 1 and "files changed on the way" in w.status("last-failed"), "a files.tar changed on the way: exit 1",
          w.status("last-failed"))
    check(w.leftovers() == [], "...nothing left behind", repr(w.leftovers()))
    r = w.pull()
    check(r.returncode == 0 and not w.status("last-failed") and w.mirror() == w.expected(),
          "the next good run fetches it and clears last-failed.txt", r.stdout[-500:])

    write(w.nightly / "carlink-nightly-20261229-193001.db", b"SQLite format 3\x00" + os.urandom(4096))
    r = w.pull()
    check(r.returncode == 1 and "failed its check" in w.status("last-failed"), "a damaged database: exit 1",
          w.status("last-failed") + r.stdout[-400:])
    check(not (w.pc / "prod" / "db" / "carlink-nightly-20261229-193001.db").exists(), "...not saved")
    (w.nightly / "carlink-nightly-20261229-193001.db").unlink()

    r = w.pull(FAKE_FAIL="prepare")
    check(r.returncode == 1 and "prepare step failed" in w.status("last-failed"), "ssh fails: exit 1 with the reason",
          w.status("last-failed"))
    r = w.pull(FAKE_PROD_LABEL="solv")
    check(r.returncode == 1 and "belongs to 'solv'" in r.stdout + r.stderr,
          "a volume whose compose label isn't production's is refused", r.stdout[-400:])

    lock = w.pc / "prod" / ".lock"
    lock.mkdir()
    r = w.pull()
    check(r.returncode == 1 and "another copy is running" in r.stdout, "one run at a time")
    check(lock.exists(), "...the other run's lock is left alone")
    old = time.time() - 7 * 3600
    os.utime(lock, (old, old))
    r = w.pull()
    check(r.returncode == 0 and not lock.exists(), "a lock older than 6 hours is taken over", r.stdout[-400:])


def server_refusals(w: World) -> None:
    print("\n4. server_part.sh refusals")
    r = w.part("prepare", "prod")
    work_sh = next((line.split("=", 1)[1] for line in r.stdout.splitlines() if line.startswith("WORK=")), "")
    work = str(unsh(work_sh)) if work_sh else ""
    check(r.returncode == 0 and work, "prepare prints its work folder", r.stdout + r.stderr)
    Path(work, "want.txt").write_text("incidents/c1/P01.jpg\n../../etc/passwd\n", encoding="utf-8")
    r = w.part("pack", "prod", work_sh)
    check(r.returncode != 0 and "not in this run's list" in r.stderr and not Path(work, "files.tar").exists(),
          "pack refuses a path the run's list doesn't name ('..')", r.stderr)
    Path(work, "want.txt").write_text("tmp/half-upload.part\n", encoding="utf-8")
    r = w.part("pack", "prod", work_sh)
    check(r.returncode != 0 and not Path(work, "files.tar").exists(), "...or one it left out (tmp/)", r.stderr)
    other = w.home / ".carlink-pc-work" / "not-mine"
    other.mkdir()
    for target in (str(other), str(w.home), "/etc"):
        r = w.part("clean", target)
        check(r.returncode != 0 and "not a work folder" in r.stderr, f"clean refuses {Path(target).name or target}", r.stderr)
    check(other.exists(), "...and deletes nothing")
    other.rmdir()
    r = w.part("clean", work_sh)
    check(r.returncode == 0 and not Path(work).exists(), "clean removes its own work folder")
    r = w.part("prepare", "solv")
    check(r.returncode != 0 and "prod or staging" in r.stderr, "an env other than prod/staging is refused")


def staging_and_status(w: World) -> None:
    print("\n5. staging (an online copy of the live file) and --status")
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
    r = subprocess.run([bash(), sh(PULL), "--status"], env=w.env(), capture_output=True, text=True, timeout=60)
    check(r.returncode == 0 and "last-ok:" in r.stdout and "last-failed: never" in r.stdout,
          "--status: the last good copy, no failure", r.stdout)


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="pc-backup-test-"))
    try:
        w = World(base)
        for section in (first_and_steady, changes, failures, server_refusals, staging_and_status):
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
