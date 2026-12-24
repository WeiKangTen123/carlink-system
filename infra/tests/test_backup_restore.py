#!/usr/bin/env python3
"""infra/backup.sh's retention and infra/restore.sh, end to end without
Docker or root.

    python infra/tests/test_backup_restore.py

backup.sh runs for real on a real SQLite database in a temp "volume", with
small shims for id (root), docker (the volume's folder and label) and date
(the moment it thinks it is). Checked (A1): the three kinds by name
(nightly, weekly from the week's first nightly, predeploy); 30 / 12 / 20
kept; one weekly per ISO week; older names, other files, folders and names
that aren't a real time never touched; the copy just made and the newest of
each kind kept whatever the clock says; two runs in one second; the
refusals; the settings; the copy checked with integrity_check, which
catches an index that no longer matches its table (QA-G10-5: quick_check
passed it). Also: migration_check.sh picks the newest copy by the time in
its name.

restore.sh runs in test_deploy's World (real git clones; docker, sudo, curl
are shims; python3 is real), on real SQLite files (A7): production refused
without --yes-really; staging refuses production's copies and production
staging's; a damaged copy, one without a reports table, the live file
itself, a missing file: refused before anything stops; a good restore stops
the api and the bot, keeps a safety copy that includes what was only in the
-wal, writes the copy in with the online backup API (still WAL, integrity
ok, the copy's case count), starts them again, restarts nginx, runs
deploy.sh --smoke-only --since, records it, leaves no work copy, never
changes the copy given; a damaged live file is replaced instead; a copy
with its -wal beside it is restored with it; a failed smoke is exit 2; a
failed database step still starts the containers; staging --snapshot and a
staging restore from it.

restore_test.sh runs end to end too (section 3b, QA Q6), with a fake docker
(fake_docker_restore.py: volumes are folders, containers this machine's
Python) and the app's real init_db: a good copy passes with its count
checked against .last_backup; a wrong count and a damaged copy fail; the
live volume's files stay byte for byte the same, the live api is only
exec'd into to read with mode=ro, never stopped or restarted, every
container has no network and runs as root (whatever the image's user), and
the throwaway volume is removed. QA-G10-1: an empty file, a SQLite file
without Carlink's tables, a file that isn't a database, and a copy with
fewer cases than half of live's FAIL (--min-reports sets the minimum).
QA-G10-2: with no copy given it tests the newest NIGHTLY copy (not its
weekly twin, a newer pre-deploy or a restore safety copy). QA-G10-6:
--env staging uses staging's volume, api and snapshot folder; the default
is production's.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_deploy import BASH, FAILURES, PASSED, SHIMS, World, check  # noqa: E402

BACKUP_SHIMS = {
    "id": '#!/bin/bash\ncase "${1:-}" in -u) echo "${MOCK_UID:-0}" ;; -un) echo root ;; *) echo "uid=0(root)" ;; esac\n',
    "docker": r'''#!/bin/bash
echo "docker $*" >> "$MOCK_LOG"
if [ "${1:-} ${2:-}" = "volume inspect" ]; then
    if [[ "$*" == *Labels* ]]; then echo "${MOCK_VOL_PROJECT-infra}"; else echo "$MOCK_VOL_DIR"; fi
    exit 0
fi
exit 0
''',
    "date": r'''#!/bin/bash
if [ "$*" = "-u +%Y%m%d-%H%M%S" ] && [ -n "${MOCK_DATE:-}" ]; then echo "$MOCK_DATE"; exit 0; fi
exec /usr/bin/date "$@"
''',
    "python3": SHIMS["python3"],
    "flock": r'''#!/bin/bash
echo "flock $*" >> "$MOCK_LOG"
case "${1:-}" in -n) exit "${MOCK_FLOCK_N:-0}" ;; -w) exit "${MOCK_FLOCK_W:-0}" ;; esac
exit 0
''',
}


def make_db(path: Path, reports: int, wal: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    if wal:
        con.execute("pragma journal_mode=wal")
    con.execute("create table if not exists reports (id integer primary key, note text)")
    con.execute("create table if not exists users (id integer primary key)")
    con.executemany("insert into reports (note) values (?)", [(f"made-up case {i}",) for i in range(reports)])
    con.commit()
    con.close()


def count(path: Path) -> int:
    con = sqlite3.connect(path)
    try:
        return con.execute("select count(*) from reports").fetchone()[0]
    finally:
        con.close()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ================================================================== backup.sh

OLD_BACKUP_COMMIT = "94532da567ed5d158ad7dc798074740cdfb5e5a6"  # master before 26 Nov 2026: one pool of 14


class BackupWorld:
    def __init__(self, script_text: str | None = None):
        self.tmp = Path(tempfile.mkdtemp(prefix="backup-test-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in BACKUP_SHIMS.items():
            p = self.bin / name
            p.write_text(body, encoding="utf-8", newline="\n")
            p.chmod(0o755)
        self.script = self.tmp / "backup.sh"
        text = script_text if script_text is not None else (REPO / "infra" / "backup.sh").read_text(encoding="utf-8")
        self.script.write_text(text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
        self.vol = self.tmp / "infra_bot_data"
        make_db(self.vol / "carlink.db", 4)
        self.home = self.tmp / "backup-home"
        self.local = self.home / "local"
        self.pools = self.local / "v2"
        self.log = self.tmp / "calls.log"

    def run(self, *args, script: Path | None = None, **mock) -> tuple[int, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "MOCK_", "CARLINK_", "SUDO_"))}
        env.update({"SHIMS": str(self.bin), "MOCK_LOG": str(self.log), "MOCK_VOL_DIR": self.vol.as_posix(),
                    "CARLINK_BACKUP_HOME": self.home.as_posix(), "MOCK_PY": Path(sys.executable).as_posix()})
        for k, v in mock.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        snippet = ('s="$SHIMS"; command -v cygpath >/dev/null 2>&1 && s=$(cygpath -u "$s"); '
                   'export PATH="$s:$PATH"; exec bash "$0" "$@"')
        r = subprocess.run([BASH, "-c", snippet, str(script or self.script), *args], env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=120)
        return r.returncode, r.stdout + r.stderr

    def folder(self, kind: str) -> Path:
        return self.pools / kind

    def names(self, kind: str) -> list[str]:
        f = self.folder(kind)
        return sorted(p.name for p in f.iterdir()) if f.exists() else []

    def plant(self, name: str, folder: Path | None = None) -> Path:
        if folder is None:
            for kind in ("nightly", "weekly", "predeploy"):
                if name.startswith(f"carlink-{kind}-"):
                    folder = self.folder(kind)
                    break
            else:
                folder = self.local
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / name
        p.write_bytes(b"planted copy")
        return p


def real(w: "BackupWorld", kind: str) -> list[str]:
    """The copies of a kind backup.sh manages: a plain file, a real time."""
    out = []
    for n in w.names(kind):
        m = re.fullmatch(rf"carlink-{kind}-(\d{{8}}-\d{{6}})\.db", n)
        if not m or not (w.folder(kind) / n).is_file():
            continue
        try:
            datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        out.append(n)
    return out


def ts(d: datetime) -> str:
    return d.strftime("%Y%m%d-%H%M%S")


def backup_kinds() -> None:
    print("\n1. backup.sh: three kinds, each in its own folder (local/v2/<kind>/)")
    w = BackupWorld()
    w.plant("carlink-20261020-000000.db")  # a copy from before 26 Nov 2026
    mon = datetime(2026, 11, 2, 19, 30, 0)  # ISO week 2026-W45
    code, out = w.run(MOCK_DATE=ts(mon))
    nightly = f"carlink-nightly-{ts(mon)}.db"
    check(code == 0 and w.names("nightly") == [nightly] and w.names("weekly") == [f"carlink-weekly-{ts(mon)}.db"]
          and w.names("predeploy") == [],
          "the first nightly copy of a week is also that week's weekly copy, each in its own folder", out)
    check(count(w.folder("nightly") / nightly) == 4 and count(w.folder("weekly") / f"carlink-weekly-{ts(mon)}.db") == 4,
          "... both real, checked copies (4 cases)")
    check(sorted(p.name for p in w.local.iterdir()) == ["carlink-20261020-000000.db", "v2"],
          "nothing new at the top of local/ (where a backup.sh from before 26 Nov looks); the old copy left there")
    rec = json.loads((w.vol / ".last_backup").read_text(encoding="utf-8"))
    check(rec["local_path"].endswith(f"v2/nightly/{nightly}") and Path(rec["local_path"]).exists() and rec["reports"] == 4,
          "the record names the nightly copy, which exists", repr(rec))
    check(not (w.vol / ".last_predeploy").exists(), "a nightly writes no .last_predeploy (third review P7)")
    # Third review P7: the record's temp file is this run's own -- another
    # writer's (here: the old fixed name, in the way) changes nothing.
    (w.vol / ".last_backup.tmp").mkdir()
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=2)))
    check(code == 0 and len(w.names("weekly")) == 1 and len(w.names("nightly")) == 2,
          "a second nightly in the same ISO week: no second weekly", repr(w.names("nightly")))
    check(f"v2/nightly/carlink-nightly-{ts(mon + timedelta(days=2))}.db" in (w.vol / ".last_backup").read_text(encoding="utf-8"),
          "... its record written although another writer's temp name is in the way (a per-run temp file; P7)", out)
    (w.vol / ".last_backup.tmp").rmdir()
    pre = ts(mon + timedelta(days=2, hours=1))
    code, out = w.run("--kind", "predeploy", MOCK_DATE=pre)
    check(code == 0 and w.names("predeploy") == [f"carlink-predeploy-{pre}.db"] and len(w.names("weekly")) == 1
          and "(predeploy)" in out,
          "--kind predeploy (deploy.sh): its own folder and name, never a weekly", out)
    check(f"v2/predeploy/carlink-predeploy-{pre}.db" in (w.vol / ".last_backup").read_text(encoding="utf-8"),
          "... and the record names it")
    check((w.vol / ".last_predeploy").exists()
          and (w.vol / ".last_predeploy").read_text(encoding="utf-8") == (w.vol / ".last_backup").read_text(encoding="utf-8")
          and not [q.name for q in w.vol.iterdir() if ".tmp" in q.name],
          "... also in its own .last_predeploy, which deploy.sh reads (a nightly can't take its place; P7); no temp left",
          repr(sorted(q.name for q in w.vol.iterdir())))
    code, out = w.run("--kind=predeploy", MOCK_DATE=pre)
    check(code == 1 and "already exists" in out and count(w.folder("predeploy") / f"carlink-predeploy-{pre}.db") == 4,
          "two runs in the same second: the second refused, the first copy kept", out)
    for args, words in ((["--kind", "weekly"], "must be nightly or predeploy"), (["--kind"], "needs nightly or predeploy"),
                        (["--yes"], "unknown option")):
        code, out = w.run(*args, MOCK_DATE=ts(mon + timedelta(days=3)))
        check(code == 1 and words in out, f"refused: {' '.join(args)}", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=3)), MOCK_UID="1000")
    check(code == 1 and "run as root" in out, "refused: not root", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=3)), MOCK_VOL_PROJECT="carlink-staging")
    check(code == 1 and "not production's" in out, "refused: a volume of another compose project (staging)", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=3)), CARLINK_VOLUME="carlink-staging_bot_data")
    check(code == 1 and "staging is never backed up" in out, "refused: CARLINK_VOLUME of staging", out)
    code, out = w.run(MOCK_DATE="garbage")
    check(code == 1 and "not a UTC timestamp" in out, "refused: a date that isn't a timestamp", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=3)), BACKUP_KEEP_NIGHTLY="0")
    check(code == 1 and "BACKUP_KEEP_NIGHTLY must be a whole number >= 1" in out, "refused: keeping 0", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=3)), BACKUP_KEEP_LOCAL="14")
    check(code == 0 and "BACKUP_KEEP_LOCAL is no longer read" in out, "the old single-pool setting: a note, ignored", out)

    # Review L7: the nightly copy waits for the deploy lock; deploy.sh's own run doesn't.
    lock = w.tmp / "deploy.lock"
    lock.write_text("")
    w.log.write_text("")
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=4)), CARLINK_DEPLOY_LOCK=str(lock))
    check(code == 0 and "flock -n 8" in w.log.read_text() and "flock -u 8" in w.log.read_text(),
          "the nightly copy waits for the deploy lock, then lets go at once (it never holds it while copying: N8)",
          w.log.read_text())
    w.log.write_text("")
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=4, hours=1)), CARLINK_DEPLOY_LOCK=str(lock), MOCK_FLOCK_N="1")
    check(code == 0 and "waiting for it" in out and "flock -w 1800 8" in w.log.read_text(),
          "... and waits (up to 30 minutes) while a deploy or a restore holds it", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=4, hours=2)), CARLINK_DEPLOY_LOCK=str(lock),
                      MOCK_FLOCK_N="1", MOCK_FLOCK_W="1")
    check(code == 1 and "held for 30 minutes" in out and not (w.folder("nightly") / f"carlink-nightly-{ts(mon + timedelta(days=4, hours=2))}.db").exists(),
          "... held for 30 minutes: no copy, a clear error", out)
    w.log.write_text("")
    code, out = w.run("--kind", "predeploy", MOCK_DATE=ts(mon + timedelta(days=4, hours=3)), CARLINK_DEPLOY_LOCK=str(lock),
                      MOCK_FLOCK_N="1")
    check(code == 0 and "flock" not in w.log.read_text(), "--kind predeploy (deploy.sh holds the lock): no wait", out)
    code, out = w.run(MOCK_DATE=ts(mon + timedelta(days=5)), CARLINK_DEPLOY_LOCK=str(w.tmp / "no-such.lock"))
    check(code == 0 and not (w.tmp / "no-such.lock").exists(),
          "no lock file yet: no wait, and root never creates weika's lock file", out)


def backup_integrity() -> None:
    print("\n1b. backup.sh checks its copy with integrity_check, not quick_check (QA-G10-5); a failed copy is kept "
          "in v2/failed/ (review M1)")
    w = BackupWorld()
    con = sqlite3.connect(w.vol / "carlink.db")
    con.execute("create index ix_reports_note on reports(note)")
    con.commit()
    con.close()
    day = datetime(2026, 12, 21, 19, 30, 0)
    code, out = w.run(MOCK_DATE=ts(day))
    check(code == 0 and "database copied and checked (4 reports)" in out,
          "a sound database with an index: copied and checked", out)
    record_before = (w.vol / ".last_backup").read_text(encoding="utf-8")
    # Made-up damage: the index's definition now names another column, so
    # its stored entries no longer match the table. quick_check never
    # compares an index with its table and says ok; integrity_check doesn't.
    con = sqlite3.connect(w.vol / "carlink.db")
    con.execute("pragma writable_schema=on")
    con.execute("update sqlite_master set sql = 'CREATE INDEX ix_reports_note on reports(id)' "
                "where name = 'ix_reports_note'")
    con.commit()
    con.close()
    con = sqlite3.connect(w.vol / "carlink.db")
    quick, full = con.execute("pragma quick_check").fetchall(), con.execute("pragma integrity_check").fetchall()
    con.close()
    check(quick == [("ok",)] and full != [("ok",)],
          "(the made-up damage: quick_check says ok, integrity_check finds it)", repr((quick, full[:2])))
    later = day + timedelta(days=1)
    code, out = w.run(MOCK_DATE=ts(later))
    failed = w.pools / "failed"
    kept = failed / f"carlink-nightly-{ts(later)}.db"
    check(code == 1 and "integrity_check of the new copy says: row " in out and "missing from index ix_reports_note" in out
          and "INTEGRITY CHECK FAILED" in out and "kept for a look in " in out and f"/v2/failed/{kept.name} (never" in out,
          "an index that no longer matches its table: exit 1 (a deploy stops; QA-G10-5), loudly, naming the kept copy",
          out)
    # Review M1: the copy is kept (its rows are readable; it may be the only
    # copy of what was written since), out of every pool and record.
    check(kept.is_file() and count(kept) == 4 and not (w.folder("nightly") / kept.name).exists()
          and w.names("weekly") == [f"carlink-weekly-{ts(day)}.db"]
          and (w.vol / ".last_backup").read_text(encoding="utf-8") == record_before,
          "... the copy is kept in v2/failed/ (its 4 cases readable), not in the nightly pool, no weekly made from it; "
          "the previous record stays (review M1)", repr((w.names("failed"), w.names("nightly"), w.names("weekly"))))
    if os.name != "nt":
        check((kept.stat().st_mode & 0o777) == 0o600 and (failed.stat().st_mode & 0o777) == 0o700,
              "... the copy 0600 in a 0700 folder, as the other copies", oct(kept.stat().st_mode))
    for i, args in enumerate(((), (), ("--kind", "predeploy"), ())):
        w.run(*args, MOCK_DATE=ts(later + timedelta(days=1 + i)))
    newest3 = sorted(w.names("failed"))
    check(newest3 == sorted([f"carlink-nightly-{ts(later + timedelta(days=2))}.db",
                             f"carlink-predeploy-{ts(later + timedelta(days=3))}.db",
                             f"carlink-nightly-{ts(later + timedelta(days=4))}.db"]),
          "... five failed runs (one a pre-deploy copy): only the newest 3 are kept in v2/failed/ (the disk can't fill)",
          repr(newest3))
    # Repaired (the index's definition put back): a healthy run, and the
    # retention never touches v2/failed/.
    con = sqlite3.connect(w.vol / "carlink.db")
    con.execute("pragma writable_schema=on")
    con.execute("update sqlite_master set sql = 'CREATE INDEX ix_reports_note on reports(note)' "
                "where name = 'ix_reports_note'")
    con.commit()
    con.close()
    healed = later + timedelta(days=5)
    code, out = w.run(MOCK_DATE=ts(healed), BACKUP_KEEP_NIGHTLY="1", BACKUP_KEEP_PREDEPLOY="1")
    check(code == 0 and f"carlink-nightly-{ts(healed)}.db" in w.names("nightly") and sorted(w.names("failed")) == newest3
          and f"carlink-nightly-{ts(healed)}.db" in (w.vol / ".last_backup").read_text(encoding="utf-8"),
          "repaired: the next copy is made and recorded; the retention never touches v2/failed/", out)
    # Any other failure (here: no reports table to count) leaves nothing.
    w2 = BackupWorld()
    con = sqlite3.connect(w2.vol / "carlink.db")
    con.execute("drop table reports")
    con.commit()
    con.close()
    code, out = w2.run(MOCK_DATE=ts(day))
    check(code == 1 and "the local copy failed" in out and "INTEGRITY" not in out and w2.names("nightly") == []
          and w2.names("failed") == [] and not (w2.vol / ".last_backup").exists(),
          "a copy that fails for another reason (no reports table): removed, nothing kept or recorded", out)


def backup_retention() -> None:
    print("\n2. backup.sh: 30 nightly, 12 weekly (one per ISO week), 20 pre-deploy; nothing else touched")
    w = BackupWorld()
    start = datetime(2026, 6, 1, 19, 30, 0)
    for i in range(40):
        w.plant(f"carlink-nightly-{ts(start + timedelta(days=i))}.db")
    for i in range(25):
        w.plant(f"carlink-predeploy-{ts(start + timedelta(days=i, hours=2))}.db")
    for i in range(16):
        w.plant(f"carlink-weekly-{ts(start + timedelta(weeks=i))}.db")
    # Two weekly copies in one ISO week (an odd clock once): one goes.
    w.plant(f"carlink-weekly-{ts(start + timedelta(weeks=15, days=1))}.db")
    old_names = [w.plant(n) for n in ("carlink-20261020-000000.db", "carlink-20261021-000000.db")]
    nf = w.folder("nightly")
    others = [w.plant(n, nf) for n in ("notes.txt", "carlink-nightly-2026xx.db", "carlink-nightly-20261399-000000.db",
                                       "carlink-nightly-20200101-000000.db.tmp", "carlink-weekly-20200101-000000.db")]
    others.append(w.plant("carlink-prerestore-20200101-000000.db", w.pools / "prerestore"))
    (nf / "carlink-nightly-20190101-000000.db").mkdir()  # a folder with a copy's name
    now = start + timedelta(days=200)
    code, out = w.run(MOCK_DATE=ts(now))
    real_nightly = real(w, "nightly")
    check(code == 0 and len(real_nightly) == 30 and f"carlink-nightly-{ts(now)}.db" in real_nightly
          and f"carlink-nightly-{ts(start + timedelta(days=39))}.db" in real_nightly
          and f"carlink-nightly-{ts(start + timedelta(days=10))}.db" not in real_nightly,
          "the newest 30 nightly copies kept (the new one included), older ones removed", out + repr(real_nightly[:3]))
    check(len(w.names("predeploy")) == 20 and f"carlink-predeploy-{ts(start + timedelta(days=24, hours=2))}.db" in w.names("predeploy"),
          "the newest 20 pre-deploy copies kept", repr(w.names("predeploy")))
    weekly = real(w, "weekly")
    weeks = [datetime.strptime(n[len("carlink-weekly-"):-3], "%Y%m%d-%H%M%S").isocalendar()[:2] for n in weekly]
    check(len(weekly) == 12 and len(set(weeks)) == 12 and f"carlink-weekly-{ts(now)}.db" in weekly,
          "12 weekly copies, one per ISO week, this week's new one included", repr(weekly))
    check(f"carlink-weekly-{ts(start + timedelta(weeks=15, days=1))}.db" in weekly
          and f"carlink-weekly-{ts(start + timedelta(weeks=15))}.db" not in weekly,
          "two copies in one ISO week: the newer kept", repr(weekly))
    check(all(p.exists() for p in others + old_names) and (nf / "carlink-nightly-20190101-000000.db").is_dir(),
          "old-name copies, other files, another kind's name in a folder, bad times, temp files, folders, "
          "the prerestore folder: never touched", repr(w.names("nightly")[:5]))
    check("removed" in out and "keeping 30 nightly, 12 weekly, 20 pre-deploy" in out, "it says what it removed", out)

    newest_by_name = sorted(real_nightly)[-1]
    past = datetime(2020, 1, 6, 3, 0, 0)
    code, out = w.run(MOCK_DATE=ts(past))
    check(code == 0 and (nf / f"carlink-nightly-{ts(past)}.db").exists() and (nf / newest_by_name).exists()
          and count(nf / f"carlink-nightly-{ts(past)}.db") == 4,
          "a clock gone back years: the copy just made is never removed, nor the newest by name", out)
    check((w.folder("weekly") / f"carlink-weekly-{ts(past)}.db").exists(), "... and its weekly copy (newest by file time) stays too")
    future = datetime(2099, 12, 31, 0, 0, 0)
    w.run(MOCK_DATE=ts(future))
    later = now + timedelta(days=1)
    code, out = w.run(MOCK_DATE=ts(later))
    check(code == 0 and (nf / f"carlink-nightly-{ts(later)}.db").exists() and (nf / f"carlink-nightly-{ts(future)}.db").exists(),
          "a copy from a clock that ran ahead doesn't push out the real new one", out)
    check(len(real(w, "nightly")) <= 32, f"... and the pool stays bounded ({len(real(w, 'nightly'))} nightly: 30 + the protected ones)")
    code, out = w.run(MOCK_DATE=ts(later + timedelta(days=1)), BACKUP_KEEP_NIGHTLY="3", BACKUP_KEEP_PREDEPLOY="2",
                      BACKUP_KEEP_WEEKLY="2")
    check(code == 0 and len(real(w, "nightly")) <= 4 and len(w.names("predeploy")) == 2 and len(real(w, "weekly")) <= 3,
          "BACKUP_KEEP_NIGHTLY/WEEKLY/PREDEPLOY change the pools (the newest of each always kept)",
          repr((real(w, "nightly"), w.names("predeploy"), real(w, "weekly"))))


def old_backup_over_new_pools() -> None:
    print("\n2b. review H1: master's old backup.sh (one pool of 14) run over the new layout")
    try:
        old = subprocess.run(["git", "-C", str(REPO), "show", f"{OLD_BACKUP_COMMIT}:infra/backup.sh"], check=True,
                             capture_output=True, text=True, encoding="utf-8").stdout
    except (subprocess.CalledProcessError, OSError):
        if os.environ.get("CI"):
            check(False, "master's old backup.sh (94532da) is in the history (CI checks out with fetch-depth: 0)")
        else:
            print("    skip: this checkout has no history back to 94532da")
        return
    check("HOME_DIR=/root/.carlink-backup" in old and "tail -n +" in old, "(the old script with its one-pool prune)")
    w = BackupWorld()
    old_script = w.tmp / "old-backup.sh"
    # Only its folder moves into the test's: its prune line is as it was.
    old_script.write_text(old.replace("\r\n", "\n").replace("HOME_DIR=/root/.carlink-backup", f"HOME_DIR={w.home.as_posix()}"),
                          encoding="utf-8", newline="\n")
    start = datetime(2026, 11, 1, 19, 30, 0)
    for i in range(30):
        w.plant(f"carlink-nightly-{ts(start + timedelta(days=i))}.db")
    for i in range(12):
        w.plant(f"carlink-predeploy-{ts(start + timedelta(days=i, hours=3))}.db")
    for i in range(4):
        w.plant(f"carlink-weekly-{ts(start + timedelta(weeks=i))}.db")
    w.plant("carlink-prerestore-20261120-000000.db", w.pools / "prerestore")
    for i in range(16):
        w.plant(f"carlink-{ts(start - timedelta(days=30 - i))}.db")
    pools_before = sorted(str(p.relative_to(w.pools)) for p in w.pools.rglob("*.db"))
    code, out = w.run(script=old_script, MOCK_DATE=ts(start + timedelta(days=31)))
    pools_after = sorted(str(p.relative_to(w.pools)) for p in w.pools.rglob("*.db"))
    top = sorted(p.name for p in w.local.glob("carlink-*.db"))
    check(code == 0 and pools_after == pools_before and len(pools_before) == 47,
          "the old script deletes NOTHING in the v2 pools (30 nightly, 12 pre-deploy, 4 weekly, 1 pre-restore)", out)
    check(len(top) == 14 and f"carlink-{ts(start + timedelta(days=31))}.db" in top,
          "... it prunes only its own top-level copies to 14, and keeps the one it just made", repr(top))
    rec = json.loads((w.vol / ".last_backup").read_text(encoding="utf-8"))
    check(Path(rec["local_path"]).exists(), "... and its record names a file that exists", repr(rec))
    code, out = w.run(MOCK_DATE=ts(start + timedelta(days=32)))
    top = sorted(p.name for p in w.local.glob("carlink-*.db"))
    check(code == 0 and len(top) == 14 and len(real(w, "nightly")) == 30,
          "the new script after it: its pools as they were, the old copies left alone", out)


def newest_pick() -> None:
    print("\n3. migration_check.sh: the newest copy by the time in its name (restore_test.sh's own pick: 3b)")
    folder = Path(tempfile.mkdtemp(prefix="newest-"))
    files = {"carlink-20261101-000000.db": folder, "carlink-nightly-20261120-193000.db": folder / "v2" / "nightly",
             "carlink-weekly-20261117-193000.db": folder / "v2" / "weekly",
             "carlink-predeploy-20261126-101500.db": folder / "v2" / "predeploy",
             "carlink-prerestore-20261127-000000.db": folder / "v2" / "prerestore",
             # backup.sh's kept copies that failed integrity_check (review M1): never picked
             "carlink-nightly-20261128-193000.db": folder / "v2" / "failed",
             "carlink-nightly-2026xx.db": folder / "v2" / "nightly"}
    for name, where in files.items():
        where.mkdir(parents=True, exist_ok=True)
        (where / name).write_bytes(b"x")
    for script in ("migration_check.sh",):
        text = (REPO / "infra" / script).read_text(encoding="utf-8").replace("\r\n", "\n")
        m = re.search(r"    FILE=\$\(find \"\$LOCAL_DIR\".*?\n    \[ -z \"\$FILE\" \] \|\| FILE=\"\$LOCAL_DIR/\$FILE\"\n", text, re.S)
        check(m is not None, f"{script}: picks the newest with the name-time selector")
        if not m:
            continue
        snippet = f'set -euo pipefail\nLOCAL_DIR="$1"\n{m.group(0)}printf "%s" "$FILE"\n'
        r = subprocess.run([BASH, "-c", snippet, "x", folder.as_posix()], capture_output=True, text=True)
        check(r.stdout.endswith("/v2/predeploy/carlink-predeploy-20261126-101500.db"),
              f"{script}: the newest is the pre-deploy copy of 26 Nov in its pool (not a weekly by name, "
              "not a pre-restore copy, not a failed copy in v2/failed/)", r.stdout + r.stderr)
        only_old = Path(tempfile.mkdtemp(prefix="newest-old-"))
        (only_old / "carlink-20261101-000000.db").write_bytes(b"x")
        r = subprocess.run([BASH, "-c", snippet, "x", only_old.as_posix()], capture_output=True, text=True)
        check(r.stdout.endswith("/carlink-20261101-000000.db"), f"{script}: only old-name copies: the newest of those",
              r.stdout + r.stderr)
        r = subprocess.run([BASH, "-c", snippet, "x", (folder / "missing").as_posix()], capture_output=True, text=True)
        check(r.returncode == 0 and r.stdout == "", f"{script}: no folder: nothing picked, no crash (its own message follows)")
    shutil.rmtree(folder, ignore_errors=True)


# ================================================================== restore_test.sh, end to end (QA Q6)

FAKE_DOCKER_RESTORE = Path(__file__).resolve().parent / "fake_docker_restore.py"
GAPS: list[str] = []
# restore_test.sh's mounts are "<host path>:<container path>[:ro]"; on Git
# for Windows the host path (pwd, /tmp/...) is turned into one Python can
# open (cygpath -m), as SHIMS["python3"] does for its arguments.
# The clock restore_test.sh reads for the newest copy's age (MOCK_DATE, as
# backup.sh's test); MOCK_DATE_BROKEN makes the throwaway volume's name
# fail, a stop no message of its own covers (review L1: the EXIT trap's).
RESTORE_DATE_SHIM = r'''#!/bin/bash
if [ "$*" = "-u +%Y%m%d-%H%M%S" ] && [ -n "${MOCK_DATE:-}" ]; then echo "$MOCK_DATE"; exit 0; fi
if [ "$*" = "-u +%Y%m%d%H%M%S" ] && [ -n "${MOCK_DATE_BROKEN:-}" ]; then echo "date: broken (test)" >&2; exit 1; fi
exec /usr/bin/date "$@"
'''
FAKE_DOCKER_SHIM = r'''#!/bin/bash
args=()
for a in "$@"; do
    if [[ "$a" == /*:/* ]] && command -v cygpath >/dev/null 2>&1; then
        src=${a%%:/*}
        if [ -e "$src" ]; then a="$(cygpath -m "$src")${a#"$src"}"; fi
    fi
    args+=("$a")
done
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL="*"
exec "$MOCK_PY" "$MOCK_FAKE_DOCKER" "${args[@]}"
'''


def known_gap(gap_present, gap_id: str, label: str, detail: str = "") -> None:
    """A gap QA wrote down (results Q6), not fixed here: passes while it is
    as found, FAILS once it is gone -- then make it a check()."""
    if gap_present:
        PASSED[0] += 1
        GAPS.append(f"{gap_id}: {label}")
        print(f"    gap  {gap_id}: {label} (known; QA results Q6)")
    else:
        FAILURES.append(f"{gap_id} looks fixed: {label}")
        print(f"    FAIL {gap_id} looks fixed: {label} -- make this a check()" + (f"\n         {detail[-800:]}" if detail else ""))


def carlink_db(path: Path, reports: int) -> None:
    """A database with the app's own schema (its init_db, the app's lock as
    CI installs it) and made-up cases."""
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="restore-test-app-"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CARLINK_", "MOCK_", "BACKUP_"))}
    env.update(DATABASE_URL=f"sqlite:///{path.as_posix()}", STORAGE_DIR=str(scratch / "storage"),
               SECRETS_DIR=str(scratch / "secrets"), RUN_BACKGROUND_CLEANUP="false", TELEGRAM_BOT_TOKEN="",
               GEMINI_API_KEY="")
    r = subprocess.run([sys.executable, "-c", "from app.reports.db import init_db; init_db()"],
                       cwd=REPO / "apps" / "bot-service", env=env, capture_output=True, text=True, timeout=300)
    shutil.rmtree(scratch, ignore_errors=True)
    if r.returncode != 0:
        raise RuntimeError(f"init_db for the test database failed: {r.stderr[-800:]}")
    con = sqlite3.connect(path)
    insert_reports(con, [f"qa{i:010d}" for i in range(reports)])
    con.commit()
    con.close()


def insert_reports(con, ids: list[str]) -> None:
    """Made-up cases: every NOT NULL column the ORM fills by default,
    filled here by its type."""
    fill = {"id": None, "status": "Draft", "data": "{}", "photo_paths": "[]"}
    for _cid, name, kind, notnull, default, pk in con.execute("pragma table_info(reports)"):
        if name not in fill and notnull and default is None and not pk:
            kind = (kind or "").upper()
            fill[name] = (0 if "INT" in kind or "BOOL" in kind else "2026-12-01 00:00:00" if "DATE" in kind
                          else "{}" if "JSON" in kind else "")
    columns, marks = ", ".join(fill), ", ".join("?" for _ in fill)
    con.executemany(f"insert into reports ({columns}) values ({marks})",
                    [tuple(rid if k == "id" else v for k, v in fill.items()) for rid in ids])


def online_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    s, d = sqlite3.connect(src), sqlite3.connect(dst)
    s.backup(d)
    d.close()
    s.close()


def tree_hashes(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): sha(p) for p in folder.rglob("*") if p.is_file()}


class RestoreTestWorld:
    """restore_test.sh from a copy of this checkout (its REPO is the copy's
    root: it mounts <repo>/apps/bot-service/app into the init_db
    container), a live volume folder with a real Carlink database, and the
    fake docker (fake_docker_restore.py)."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="restore-test-e2e-"))
        self.repo = self.tmp / "repo"
        (self.repo / "infra").mkdir(parents=True)
        self.script = self.repo / "infra" / "restore_test.sh"
        text = (REPO / "infra" / "restore_test.sh").read_text(encoding="utf-8").replace("\r\n", "\n")
        self.script.write_text(text, encoding="utf-8", newline="\n")
        shutil.copytree(REPO / "apps" / "bot-service" / "app", self.repo / "apps" / "bot-service" / "app",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        shims = {"id": BACKUP_SHIMS["id"], "python3": SHIMS["python3"],
                 "docker": FAKE_DOCKER_SHIM, "date": RESTORE_DATE_SHIM}
        for name, body in shims.items():
            p = self.bin / name
            p.write_text(body, encoding="utf-8", newline="\n")
            p.chmod(0o755)
        self.live = self.tmp / "infra_bot_data"
        self.vols = self.tmp / "volumes"
        self.vols.mkdir()
        self.backups = self.tmp / "backups"
        self.home = self.tmp / "backup-home"  # CARLINK_BACKUP_HOME: never the real /root/.carlink-backup
        self.log = self.tmp / "docker.log"
        carlink_db(self.live / "carlink.db", 5)

    def bash_path(self, p: Path) -> str:
        """The path as restore_test.sh's `readlink -f` prints it."""
        r = subprocess.run([BASH, "-c", 'readlink -f "$1"', "x", p.as_posix()], capture_output=True, text=True)
        return r.stdout.strip()

    def record(self, copy: Path, reports: int) -> None:
        """backup.sh's .last_backup in the live volume, naming this copy."""
        (self.live / ".last_backup").write_text(json.dumps({
            "at": "2026-12-22T19:30:00Z", "reports": reports, "local_path": self.bash_path(copy),
            "uploaded": False, "bucket": None}), encoding="utf-8")

    def run(self, *args, **extra) -> tuple[int, str]:
        self.log.write_text("", encoding="utf-8")
        self.home.mkdir(exist_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("BACKUP_", "MOCK_", "CARLINK_", "SUDO_"))}
        env.update({"SHIMS": str(self.bin), "MOCK_LOG": str(self.log), "MOCK_PY": Path(sys.executable).as_posix(),
                    "MOCK_FAKE_DOCKER": FAKE_DOCKER_RESTORE.as_posix(), "MOCK_VOLS": self.vols.as_posix(),
                    "MOCK_LIVE_VOL": self.live.as_posix(), "CARLINK_BACKUP_HOME": self.bash_path(self.home)})
        env.update(extra)
        snippet = ('s="$SHIMS"; command -v cygpath >/dev/null 2>&1 && s=$(cygpath -u "$s"); '
                   'export PATH="$s:$PATH"; exec bash "$0" "$@"')
        r = subprocess.run([BASH, "-c", snippet, str(self.script), *args], env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
        return r.returncode, r.stdout + r.stderr

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()


def posix(p: Path) -> str:
    return p.as_posix()


def restore_test_e2e() -> None:
    print("\n3b. restore_test.sh end to end (fake docker): it never touches the live database, volume or containers")
    w = RestoreTestWorld()
    # The live api holds the database open, as in production: WAL mode, a
    # write not yet checkpointed, so its -wal and -shm are there.
    holder = sqlite3.connect(w.live / "carlink.db")
    holder.execute("pragma journal_mode=wal")
    insert_reports(holder, ["qa-live-api"])
    holder.commit()

    def live_state() -> dict:
        """The live volume's files, by content; the -shm (SQLite's shared
        index, whose read marks every reader may move) by name only."""
        return {k: (v if not k.endswith("-shm") else "present") for k, v in tree_hashes(w.live).items()}

    try:
        copy = w.backups / "carlink-nightly-20261222-193000.db"
        online_copy(w.live / "carlink.db", copy)
        w.record(copy, 6)
        live_before, copy_before = live_state(), sha(copy)
        code, out = w.run(posix(copy))
        calls = w.calls()
        check(code == 0 and "restore-test: PASS" in out and "reports = 6, as backup.sh recorded" in out,
              "a good copy, the one .last_backup names: PASS, its case count checked against the record", out)
        check(live_state() == live_before and len(live_before) == 4,
              "the live volume: the database, its -wal and the record byte for byte as before, no file added", out)
        check(sha(copy) == copy_before, "the copy under test unchanged")
        check(not any(w.vols.iterdir()), "the throwaway volume removed", str(list(w.vols.iterdir())))
        touched = [c for c in calls if re.search(r"\b(stop|start|restart|kill|rm|pause|update|cp)\b", c)
                   and "carlink_api" in c]
        check(not touched, "never stops, starts, restarts or removes the live api container", "\n".join(touched))
        execs = [c for c in calls if c.startswith("docker exec")]
        check(len(execs) == 1 and execs[0].endswith("python - /app/storage/carlink.db ro"),
              "into the live api only once: python reading the live database with mode=ro", "\n".join(execs))
        runs = [c for c in calls if c.startswith("docker run")]
        check(runs and all("--network none" in c for c in runs), "every container it starts has no network",
              "\n".join(runs))
        # QA-G10-6: the throwaway volume is created root-owned; a non-root
        # image (S-M7) could not write it, so its containers run as root.
        check(len(runs) == 3 and all(" --user 0:0 " in c for c in runs),
              "every throwaway container runs as root (--user 0:0), whatever user the image has (QA-G10-6)",
              "\n".join(runs))
        check(not any(w.live.as_posix() in c or "infra_bot_data:" in c for c in runs),
              "no container mounts the live volume", "\n".join(runs))
        check(all("volume rm" not in c or "carlink_restore_test_" in c for c in calls),
              "the only volume it removes is its own throwaway one", "\n".join(calls))
        check("restore-test: stack prod (volume infra_bot_data, api carlink_api," in out,
              "no --env: production's stack, as before (the cron line's)", out)

        w.record(copy, 7)
        live_before = live_state()
        code, out = w.run(posix(copy))
        check(code == 1 and "FAIL: reports in the copy: 6, but backup.sh recorded 7" in out,
              "the copy's case count differs from backup.sh's record: FAIL (exit 1)", out)
        check(live_state() == live_before, "... the live volume still byte for byte as before")

        w.record(copy, 6)
        live_before = live_state()
        damaged = w.backups / "carlink-nightly-20261221-193000.db"
        blob = bytearray(copy.read_bytes())
        blob[len(blob) // 2:len(blob) // 2 + 4096] = b"\x00" * 4096
        damaged.write_bytes(bytes(blob))
        code, out = w.run(posix(damaged))
        check(code == 1 and "PASS" not in out and out.rstrip().endswith("restore-test: FAIL (the throwaway volume is removed now)"),
              "a damaged copy: FAIL (exit 1), said on its last line", out)
        check(not any(w.vols.iterdir()) and live_state() == live_before,
              "... the throwaway volume removed, the live volume as before")

        # QA-G10-1: a copy that isn't a backup of this stack FAILs, although
        # its integrity is ok and init_db builds a fresh schema on it.
        def fails(path: Path, words: str, label: str) -> None:
            before = live_state()
            code, out = w.run(posix(path))
            check(code == 1 and f"restore-test: FAIL: {words}" in out and "restore-test: PASS" not in out
                  and out.rstrip().endswith("restore-test: FAIL (the throwaway volume is removed now)"),
                  label, out)
            check(not any(w.vols.iterdir()) and live_state() == before,
                  "... the throwaway volume removed, the live volume as before")

        empty = w.backups / "carlink-nightly-20261220-193000.db"
        empty.write_bytes(b"")
        fails(empty, "the copy has no reports table", "an EMPTY (0-byte) copy: FAIL, no reports table (QA-G10-1)")
        other = w.backups / "carlink-nightly-20261219-193000.db"
        con = sqlite3.connect(other)
        con.execute("create table notes (id integer primary key, text text)")
        con.commit()
        con.close()
        fails(other, "the copy has no reports table",
              "a SQLite file with no reports table (not Carlink's): FAIL (QA-G10-1)")
        junk = w.backups / "carlink-nightly-20261218-193000.db"
        junk.write_bytes(b"not a database, made up for the test\n" * 200)
        fails(junk, "the copy is not a readable SQLite database",
              "a file that isn't a database: a FAIL line and exit 1, not a bare traceback (QA-G10-1)")
        # Live has 6 cases: the minimum is 3 (half, rounded up).
        none = w.backups / "carlink-nightly-20261217-193000.db"
        carlink_db(none, 0)
        fails(none, "the copy has 0 cases, fewer than the minimum 3 (half of the 6 cases live has now",
              "Carlink's schema but 0 cases while live has 6: FAIL (QA-G10-1)")
        two = w.backups / "carlink-nightly-20261216-193000.db"
        shutil.copyfile(none, two)
        con = sqlite3.connect(two)
        insert_reports(con, ["qa-copy-1", "qa-copy-2"])
        con.commit()
        con.close()
        fails(two, "the copy has 2 cases, fewer than the minimum 3",
              "2 cases while live has 6: under half, FAIL (QA-G10-1)")
        code, out = w.run("--min-reports", "2", posix(two))
        check(code == 0 and "restore-test: PASS" in out and "reports = 2, at least the minimum 2 (--min-reports)" in out,
              "... --min-reports 2 (an older copy, said by the person running it): PASS", out)
        code, out = w.run("--min-reports=0", posix(none))
        check(code == 0 and "restore-test: PASS" in out, "... --min-reports=0: no minimum, PASS", out)
        three = w.backups / "carlink-nightly-20261215-193000.db"
        shutil.copyfile(two, three)
        con = sqlite3.connect(three)
        insert_reports(con, ["qa-copy-3"])
        con.commit()
        con.close()
        code, out = w.run(posix(three))
        check(code == 0 and "restore-test: PASS" in out
              and "reports = 3, at least the minimum 3 (half of the 6 cases live has now, rounded up)" in out,
              "3 cases while live has 6: the minimum, PASS", out)
        for args, words in ((["--min-reports", "-1"], "--min-reports must be a whole number"),
                            (["--min-reports", "x"], "--min-reports must be a whole number"),
                            (["--env", "test"], "--env must be prod or staging"), (["--env"], "--env needs prod or staging"),
                            (["--yes"], "unknown option"), ([posix(copy), posix(three)], "one copy at a time"),
                            ([posix(w.tmp / "no-such-dir" / "deeper" / "x.db")], "no such file")):
            code, out = w.run(*args)
            check(code == 1 and words in out and out.rstrip().endswith("restore-test: FAIL") and not w.calls(),
                  f"refused before any docker call: {' '.join(a.rsplit('/', 1)[-1] for a in args)}", out)

        # Review L1: whatever stops it, the last line says FAIL.
        code, out = w.run(posix(copy), MOCK_VOLUME_CREATE_FAIL="1")
        check(code == 1 and "could not create the throwaway volume" in out and out.rstrip().endswith("restore-test: FAIL")
              and not any(w.vols.iterdir()), "docker volume create fails: a FAIL line, exit 1 (review L1)", out)
        code, out = w.run(posix(copy), MOCK_DATE_BROKEN="1")
        check(code != 0 and "restore-test: PASS" not in out
              and out.rstrip().endswith("restore-test: FAIL (stopped with exit 1: the lines above say where)")
              and not any(w.vols.iterdir()),
              "a stop no message of its own covers (here: date fails): the EXIT trap's FAIL line (review L1)", out)

        # Review L2: the live api down (as during a restore).
        code, out = w.run(posix(copy), MOCK_EXEC_FAIL="1")
        check(code == 1 and "restore-test: FAIL: the live database's counts could not be read" in out
              and "give --min-reports N" in out,
              "the live database can't be read: FAIL by default (the cron run), saying --min-reports helps", out)
        code, out = w.run("--min-reports", "3", posix(copy), MOCK_EXEC_FAIL="1")
        check(code == 0 and "restore-test: PASS" in out and "(not needed: --min-reports given)" in out
              and "reports = 6, at least the minimum 3 (--min-reports)" in out,
              "... with --min-reports: a note, not a FAIL; the copy judged on its own (review L2)", out)
        empty_live = w.tmp / "empty-live"
        carlink_db(empty_live / "carlink.db", 0)
        code, out = w.run(posix(copy), MOCK_LIVE_VOL=empty_live.as_posix())
        check(code == 0 and "restore-test: PASS" in out
              and "reports = 6, at least the minimum 0 (half of the 0 cases live has now, rounded up)" in out,
              "live has no cases yet: the minimum is 0, PASS", out)

        # QA-G10-2: with no copy given, the newest NIGHTLY copy -- never the
        # week's weekly twin of the same moment (which sorted after it, so
        # the record check was skipped), a newer pre-deploy copy, a
        # restore.sh safety copy, or a copy backup.sh kept in v2/failed/.
        pools = w.home / "local" / "v2"
        newest = pools / "nightly" / "carlink-nightly-20261221-193000.db"
        online_copy(w.live / "carlink.db", newest)
        online_copy(w.live / "carlink.db", pools / "nightly" / "carlink-nightly-20261220-193000.db")
        online_copy(w.live / "carlink.db", pools / "weekly" / "carlink-weekly-20261221-193000.db")
        for planted in (pools / "predeploy" / "carlink-predeploy-20261222-101500.db",
                        pools / "prerestore" / "carlink-prerestore-20261223-000000.db",
                        pools / "failed" / "carlink-nightly-20261222-193000.db",
                        pools / "nightly" / "carlink-nightly-2026xx.db", w.home / "local" / "carlink-20261224-000000.db"):
            planted.parent.mkdir(parents=True, exist_ok=True)
            planted.write_bytes(b"")  # picked, it would FAIL (no reports table)
        w.record(newest, 6)
        code, out = w.run(MOCK_DATE="20261222-120000")
        check(code == 0 and f"copy under test: {w.bash_path(newest)}\n" in out
              and "reports = 6, as backup.sh recorded" in out and "restore-test: PASS" in out
              and "the newest copy is 16 hour(s) old" in out,
              "no copy given: the newest nightly, by the time in its name; its age said; the record check applies "
              "(QA-G10-2)", out)
        # Review L3: a stopped nightly backup leaves an old newest copy.
        code, out = w.run(MOCK_DATE="20261223-203000")
        check(code == 1 and "is 49 hours old (more than 48): the nightly backup may have stopped" in out
              and out.rstrip().endswith("restore-test: FAIL") and not w.calls(),
              "no copy given and the newest nightly is over 48 hours old: FAIL before any docker call (review L3)", out)
        code, out = w.run(posix(newest), MOCK_DATE="20261223-203000")
        check(code == 0 and "restore-test: PASS" in out and "hour(s) old" not in out,
              "... the same copy given by its path: tested whatever its age", out)
        code, out = w.run(MOCK_DATE="20261221-120000")
        check(code == 0 and "WARNING: the newest copy is dated 7 hour(s) in the FUTURE" in out
              and "restore-test: PASS" in out,
              "a newest copy dated in the future: a WARNING (the clock or the name is wrong), still tested", out)
        empty_home = w.tmp / "empty-home"
        empty_home.mkdir()
        code, out = w.run(CARLINK_BACKUP_HOME=w.bash_path(empty_home))
        check(code == 1 and "no carlink-nightly-<UTC time>.db copy in" in out and "/local/v2/nightly" in out
              and out.rstrip().endswith("restore-test: FAIL") and not w.calls(),
              "no nightly copy at all: FAIL, says where it looked (never falls back to another kind)", out)

        # QA-G10-6: --env staging -- staging's volume, api and snapshot folder
        # (restore.sh --env staging --snapshot's copies; staging has no
        # nightly ones). Here the fake docker knows only staging's names.
        (w.live / ".last_backup").unlink()  # backup.sh never writes one for staging
        snaps = w.home / "staging"
        snap = snaps / "carlink-staging-20261222-120000.db"
        online_copy(w.live / "carlink.db", snap)
        online_copy(w.live / "carlink.db", snaps / "carlink-staging-20261221-120000.db")
        (snaps / "carlink-staging-prerestore-20261223-000000.db").write_bytes(b"")  # a safety copy: never picked
        live_before = live_state()
        code, out = w.run("--env", "staging", MOCK_STACK="staging", MOCK_DATE="20261222-123000")
        calls = w.calls()
        check(code == 0 and "restore-test: PASS" in out
              and "restore-test: stack staging (volume carlink-staging_bot_data, api carlink_staging_api," in out
              and f"copy under test: {w.bash_path(snap)}\n" in out,
              "--env staging: staging's newest snapshot (not its pre-restore safety copy), PASS (QA-G10-6)", out)
        execs = [c for c in calls if c.startswith("docker exec")]
        check(len(execs) == 1 and execs[0].startswith("docker exec -i carlink_staging_api python - ")
              and execs[0].endswith(" ro") and not any("carlink_api" in c or "infra_bot_data" in c for c in calls),
              "... reads staging's live database through carlink_staging_api (mode=ro); production's names never used",
              "\n".join(calls))
        runs = [c for c in calls if c.startswith("docker run")]
        check(runs and all("--network none" in c and " --user 0:0 " in c for c in runs)
              and not any("carlink-staging_bot_data" in c for c in runs),
              "... every container without network, as root, and none mounts staging's live volume", "\n".join(runs))
        check(live_state() == live_before and not any(w.vols.iterdir()),
              "... staging's live volume byte for byte as before, the throwaway volume removed")
        code, out = w.run("--env", "staging", MOCK_STACK="staging", MOCK_DATE="20261225-120000")
        check(code == 1 and "is 72 hours old (more than 48): make a fresh one as weika: "
              "bash /opt/carlink-staging/infra/restore.sh --env staging --snapshot" in out and not w.calls(),
              "--env staging with an old newest snapshot: FAIL, saying how to make a fresh one (review L3)", out)
        code, out = w.run(MOCK_STACK="staging", MOCK_DATE="20261222-120000")
        check(code == 1 and "container carlink_api not found" in out,
              "no --env where only staging runs: production's names (the default is unchanged), so it stops", out)
    finally:
        holder.close()
        shutil.rmtree(w.tmp, ignore_errors=True)


# ================================================================== restore.sh

def restore_world() -> World:
    w = World()
    w.backup_home = w.tmp / "backup-home"
    w.tmpdir = w.tmp / "tmp"
    w.tmpdir.mkdir()
    return w


def run_restore(w: World, *args, **mock) -> tuple[int, str]:
    env = dict(CARLINK_BACKUP_HOME=w.backup_home.as_posix(), TMPDIR=str(w.tmpdir), TEMP=str(w.tmpdir), TMP=str(w.tmpdir))
    env.update(mock)
    return w.run("restore.sh", *args, **env)


def live_with_wal(path: Path, base: int, in_wal: int) -> None:
    """A WAL database whose last rows are only in its -wal (a process that
    died before any checkpoint), as a live database can be."""
    make_db(path, base)
    code = ("import os, sqlite3, sys\n"
            "c = sqlite3.connect(sys.argv[1]); c.execute('pragma wal_autocheckpoint=0')\n"
            f"c.executemany('insert into reports (note) values (?)', [('wal only',)] * {in_wal}); c.commit()\n"
            "os._exit(0)\n")
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)


def restore_refusals(w: World) -> None:
    print("\n4. restore.sh: refusals, before anything changes")
    live = w.vol / "carlink.db"
    make_db(live, 5)
    good = w.tmp / "copies" / "carlink-nightly-20261120-193000.db"
    make_db(good, 3)
    before = sha(live)
    cases = [
        ([], "--env prod|staging is required"),
        (["--env", "prod", "--from", str(good)], "Run again with --yes-really"),
        (["--env", "prod", "--snapshot"], "production's copies are made by backup.sh"),
        (["--env", "staging", "--from", str(good), "--snapshot"], "not both"),
        (["--env", "staging"], "--from <copy.db> is required"),
        (["--env", "bogus", "--from", str(good)], "must be prod or staging"),
        (["--env", "prod", "--from", str(good), "--yes-really", "--now"], "unknown option"),
    ]
    for args, words in cases:
        code, out = run_restore(w, *args) if args else w.run("restore.sh", "--yes-really")
        check(code == 1 and words in out, f"refused: {' '.join(args) or '(no --env)'}", out)
    code, out = run_restore(w, "--env", "prod", "--from", str(good), "--yes-really", MOCK_UID="0")
    check(code == 1 and "not root" in out, "refused: as root", out)
    code, out = run_restore(w, "--env", "staging", "--from", str(good), MOCK_VOL_PROJECT="carlink-staging")
    check(code == 1 and "staging never holds real data" in out, "staging refuses production's copies", out)
    st_copy = w.tmp / "copies" / "carlink-staging-20261120-000000.db"
    make_db(st_copy, 2)
    code, out = run_restore(w, "--env", "prod", "--from", str(st_copy), "--yes-really")
    check(code == 1 and "STAGING's copies: never into production" in out, "production refuses staging's copies", out)
    code, out = run_restore(w, "--env", "prod", "--from", str(good), "--yes-really", MOCK_VOL_PROJECT="carlink-staging")
    check(code == 1 and "not prod's 'infra'" in out, "refused: the volume belongs to another stack", out)
    garbage = w.tmp / "copies" / "garbage.db"
    garbage.write_bytes(b"this is not a database at all" * 100)
    no_reports = w.tmp / "copies" / "other.db"
    con = sqlite3.connect(no_reports)
    con.execute("create table things (id integer)")
    con.commit()
    con.close()
    for path, words, label in ((garbage, "not a SQLite database", "a damaged copy"),
                               (no_reports, "no reports table", "a database that isn't Carlink's"),
                               (live, "the live database itself", "the live file itself"),
                               (w.tmp / "copies" / "missing.db", "no such file", "a missing file")):
        code, out = run_restore(w, "--env", "prod", "--from", str(path), "--yes-really")
        calls = w.calls()
        check(code == 1 and words in out and "docker stop" not in calls, f"refused before stopping anything: {label}", out)
    check(sha(live) == before and not (w.backup_home / "local").exists(),
          "... the live database untouched, no safety copy made", repr(list(w.backup_home.glob("**/*"))))
    check(not list(w.tmpdir.iterdir()), "... and no work copy left behind", repr(list(w.tmpdir.iterdir())))


def restore_prod(w: World) -> None:
    print("\n5. restore.sh: production, end to end")
    live = w.vol / "carlink.db"
    for ext in ("", "-wal", "-shm"):
        Path(str(live) + ext).unlink(missing_ok=True)
    live_with_wal(live, 5, 2)
    check(Path(str(live) + "-wal").stat().st_size > 0, "(the live database has rows only in its -wal)")
    copy = w.tmp / "copies" / "carlink-predeploy-20261126-101500.db"
    make_db(copy, 3)
    copy_hash = sha(copy)
    kept = w.prod / ".data-before-0123456789ab.json"
    kept.write_text('{"v": 1, "marks": []}', encoding="utf-8")
    code, out = run_restore(w, "--env", "prod", "--from", str(copy), "--yes-really")
    calls = w.calls()
    check(code == 0 and "DONE: prod's database is" in out and "smoke PASS" in out, "restored, smoke PASS", out)
    check(not kept.exists() and "removed deploy.sh's kept data fingerprints" in out,
          "deploy.sh's kept data fingerprints (of the database before) are removed (fourth review R8)", out)
    check(count(live) == 3, "the live database now holds the copy's 3 cases", str(count(live)))
    con = sqlite3.connect(live)
    mode, integrity = con.execute("pragma journal_mode").fetchone()[0], con.execute("pragma integrity_check").fetchone()[0]
    con.close()
    check(mode == "wal" and integrity == "ok", "... still in WAL mode, integrity ok", f"{mode} {integrity}")
    safety = sorted((w.backup_home / "local" / "v2" / "prerestore").glob("carlink-prerestore-*.db"))
    check(len(safety) == 1 and count(safety[0]) == 7,
          "a safety copy of the database as it was, the -wal's rows included (7 cases)", repr(safety))
    check("method=online-backup" in out or "restored (online-backup)" in out, "written in with SQLite's online backup API", out)
    check(calls.index("docker stop carlink_api carlink_telegram_bot")
          < calls.index("docker start carlink_api carlink_telegram_bot")
          < calls.index("docker restart carlink_nginx")
          < calls.index("curl http://127.0.0.1:8080/api/health"),
          "api and bot stopped, then started, nginx restarted, then deploy.sh's smoke on production's port", calls)
    check(re.search(r"docker logs --since \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", calls) is not None,
          "... the smoke reads the logs since the restart (--since)", calls)
    check(sha(copy) == copy_hash, "the copy given is never changed")
    check(not list(w.tmpdir.iterdir()), "no work copy left behind")
    log = (w.home / "carlink-deploy.log").read_text(encoding="utf-8").strip().splitlines()[-1]
    check("env=prod restore from=" in log and "safety_copy=" in log and "reports=3 integrity=ok smoke=pass" in log,
          "a line in the deploy log", log)
    rec = (w.prod / ".restored").read_text(encoding="utf-8")
    check("smoke=pass" in rec and "reports=3" in rec and str(safety[0].name) in rec, "<clone>/.restored", rec)
    check(f"--from {safety[0].as_posix()}" in out.replace("\\", "/") or "Undo: bash infra/restore.sh --env prod --from" in out,
          "the undo command is printed (a restore from the safety copy)", out)

    # Not running: nothing to stop, still restored.
    copy2 = w.tmp / "copies" / "carlink-nightly-20261125-193000.db"
    make_db(copy2, 6)
    code, out = run_restore(w, "--env", "prod", "--from", str(copy2), "--yes-really", MOCK_STATE="false 0")
    # (The shim keeps saying "not running" after the start too, so the smoke
    # that follows fails: exit 2, as it should.)
    check(code == 2 and "docker stop" not in w.calls() and count(live) == 6 and "restored (" in out,
          "containers not running: nothing stopped, restored all the same", out)

    # A damaged live database: replaced as a file, its raw files kept.
    for ext in ("-wal", "-shm"):
        Path(str(live) + ext).unlink(missing_ok=True)
    live.write_bytes(b"damaged beyond reading" * 500)
    code, out = run_restore(w, "--env", "prod", "--from", str(copy), "--yes-really")
    raws = sorted((w.backup_home / "local" / "v2" / "prerestore").glob("carlink-prerestore-*.db.raw"))
    check(code == 0 and count(live) == 3 and raws and (raws[-1] / "carlink.db").read_bytes().startswith(b"damaged"),
          "a live file too damaged to read: the copy replaces it; its raw files kept as the safety copy", out)

    # A copy with its -wal beside it (taken with cp from a running database).
    walcopy = w.tmp / "copies" / "cp-copy.db"
    live_with_wal(walcopy, 4, 3)
    code, out = run_restore(w, "--env", "prod", "--from", str(walcopy), "--yes-really")
    check(code == 0 and count(live) == 7, "a copy with its -wal beside it: restored with the -wal's rows (7)", out)

    # The smoke after the restore fails: exit 2, recorded.
    code, out = run_restore(w, "--env", "prod", "--from", str(copy), "--yes-really", MOCK_HEALTH="unhealthy")
    check(code == 2 and "RESTORED, BUT THE SMOKE FAILED" in out and "smoke=fail" in (w.prod / ".restored").read_text(),
          "restored but the smoke fails: exit 2, recorded, the undo printed", out)
    code, out = run_restore(w, "--env", "prod", "--from", str(copy), "--yes-really", MOCK_LOGS="ERROR:app:a user's PDF failed")
    check(code == 0 and "PASS WITH WARNINGS" in out and "smoke=logs" in (w.prod / ".restored").read_text(),
          "restored, the smoke passing with warnings (log lines): exit 0, said loudly (second review N10)", out)

    # The database step fails after the stop: the containers start again.
    for ext in ("", "-wal", "-shm"):
        Path(str(live) + ext).unlink(missing_ok=True)
    code, out = run_restore(w, "--env", "prod", "--from", str(copy), "--yes-really")
    calls = w.calls()
    check(code == 1 and "FAILED" in out and "docker start carlink_api carlink_telegram_bot" in calls
          and calls.index("docker stop") < calls.index("docker start"),
          "a failed database step: the stack is started again, exit 1", out)
    check("restore=failed" in (w.home / "carlink-deploy.log").read_text(encoding="utf-8").strip().splitlines()[-1],
          "... and the failure is in the deploy log")
    make_db(live, 1)


def restore_staging(w: World) -> None:
    print("\n6. restore.sh: staging's drill (--snapshot, then a restore from it)")
    st_vol = w.tmp / "carlink-staging_bot_data"
    make_db(st_vol / "carlink.db", 2)
    staging = {"MOCK_VOL_DIR": str(st_vol), "MOCK_VOL_PROJECT": "carlink-staging"}
    code, out = run_restore(w, "--env", "staging", "--snapshot", **staging)
    snaps = sorted((w.backup_home / "staging").glob("carlink-staging-*.db"))
    check(code == 0 and len(snaps) == 1 and count(snaps[0]) == 2 and "restore it with: bash infra/restore.sh --env staging --from" in out,
          "--snapshot: a checked copy of staging's database in its own folder", out)
    check("docker stop" not in w.calls(), "... taken online, nothing stopped")
    make_db(st_vol / "carlink.db", 5)  # "work done since": now 7 cases
    code, out = run_restore(w, "--env", "staging", "--from", str(snaps[0]), **staging)
    calls = w.calls()
    check(code == 0 and count(st_vol / "carlink.db") == 2 and "docker stop carlink_staging_api" in calls
          and "curl http://127.0.0.1:8081/api/health" in calls,
          "staging restored from its own copy, staging's containers and port, smoke PASS",
          " | ".join(line for line in calls.splitlines() if line.startswith(("docker stop", "docker start", "curl")))[-900:]
          + f" || exit {code}, {count(st_vol / 'carlink.db')} cases, stop {'docker stop carlink_staging_api' in calls}, "
          f"port {'curl http://127.0.0.1:8081/api/health' in calls}")
    pre = sorted((w.backup_home / "staging").glob("carlink-staging-prerestore-*.db"))
    check(len(pre) == 1 and count(pre[0]) == 7, "the safety copy goes to staging's folder (7 cases)", repr(pre))
    check("carlink_api" not in calls.replace("carlink_api 2>", "") or "docker stop carlink_api" not in calls,
          "production's containers are never stopped by a staging restore", calls)
    check((w.staging / ".restored").exists() and not (w.prod / ".restored").read_text().count("env=staging"),
          "the record is staging's own")


def marked_db(path: Path, reports: int, stack: str | None) -> Path:
    """A copy with the stack mark the api writes (app/ops/stack.py)."""
    make_db(path, reports, wal=False)
    con = sqlite3.connect(path)
    con.execute("create table if not exists app_settings (key text primary key, value text)")
    if stack:
        con.execute("insert or replace into app_settings values ('ops:stack', ?)", (stack,))
    con.commit()
    con.close()
    return path


def restore_guard(w: World) -> None:
    print("\n7. restore.sh: whose copy it is comes from inside it (review M7), never a live volume")
    st_vol = w.tmp / "carlink-staging_bot_data"
    staging = {"MOCK_VOL_DIR": str(st_vol), "MOCK_VOL_PROJECT": "carlink-staging", "MOCK_PROD_VOL_DIR": str(w.vol)}
    make_db(st_vol / "carlink.db", 2)
    for ext in ("", "-wal", "-shm"):
        Path(str(w.vol / "carlink.db") + ext).unlink(missing_ok=True)
    make_db(w.vol / "carlink.db", 9)
    st_before = sha(st_vol / "carlink.db")
    code, out = run_restore(w, "--env", "staging", "--from", str(w.vol / "carlink.db"), **staging)
    check(code == 1 and "inside the other stack's Docker volume" in out and "docker stop" not in w.calls(),
          "staging --from production's LIVE database (its volume): refused before anything stops (the review's example)", out)
    renamed = marked_db(w.tmp / "copies" / "renamed.db", 3, "production")
    code, out = run_restore(w, "--env", "staging", "--from", str(renamed), **staging)
    check(code == 1 and "it says so inside" in out, "a production copy renamed and moved: staging still refuses it (its mark)", out)
    unmarked = marked_db(w.tmp / "copies" / "someone.db", 3, None)
    code, out = run_restore(w, "--env", "staging", "--from", str(unmarked), **staging)
    check(code == 1 and "can't tell whose copy" in out,
          "an unmarked copy outside staging's own folder: staging refuses it", out)
    remarked = marked_db(w.tmp / "copies" / "remarked.db", 3, "staging")
    con = sqlite3.connect(remarked)
    con.execute("insert or replace into app_settings values ('ops:origin', 'production')")
    con.commit()
    con.close()
    code, out = run_restore(w, "--env", "staging", "--from", str(remarked), **staging)
    check(code == 1 and "it says so inside" in out,
          "a production database once started in staging (re-marked 'staging'): its origin mark still refuses it (N9)", out)
    own = marked_db(w.tmp / "copies" / "staging-elsewhere.db", 4, "staging")
    code, out = run_restore(w, "--env", "staging", "--from", str(own), **staging)
    check(code == 0 and count(st_vol / "carlink.db") == 4 and "made in: staging" in out,
          "a copy marked staging: staging takes it, wherever it lies", out)
    disguised = marked_db(w.tmp / "copies" / "carlink-nightly-20261120-193000.db", 5, "staging")
    code, out = run_restore(w, "--env", "prod", "--from", str(disguised), "--yes-really")
    check(code == 1 and "STAGING's copies: never into production" in out,
          "a staging copy under a production backup's name: production refuses it (its mark wins)", out)
    vol_like = w.tmp / "var" / "lib" / "docker" / "volumes" / "x_bot_data" / "_data"
    in_volume = marked_db(vol_like / "carlink.db", 2, "staging")
    code, out = run_restore(w, "--env", "staging", "--from", str(in_volume), **staging)
    check(code == 1 and "inside a Docker volume" in out, "any file inside a Docker volume: refused", out)
    check(sha(st_vol / "carlink.db") != st_before, "(staging was restored once above, from its own marked copy)")
    old_prod = marked_db(w.tmp / "copies" / "carlink-20261101-000000.db", 6, None)
    code, out = run_restore(w, "--env", "prod", "--from", str(old_prod), "--yes-really")
    check(code == 0 and count(w.vol / "carlink.db") == 6 and "no stack mark (older than 26 Nov 2026)" in out,
          "an old production copy (no mark yet): production takes it", out)
    pre = sorted((w.backup_home / "local" / "v2" / "prerestore").glob("carlink-prerestore-*.db"))
    check(pre and not list((w.backup_home / "local").glob("carlink-prerestore-*.db")),
          "production's safety copies go to local/v2/prerestore/ (out of an older backup.sh's reach)", repr(pre))

    # Review L5: a busy database is not a damaged one -- stop, never replace it.
    live = w.vol / "carlink.db"
    holder = subprocess.Popen([sys.executable, "-c",
                               "import sqlite3, sys, time\n"
                               "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
                               "c.execute('begin exclusive')\n"
                               "print('locked', flush=True)\n"
                               "time.sleep(60)\n", str(live)], stdout=subprocess.PIPE, text=True)
    try:
        holder.stdout.readline()
        before = sha(live)
        code, out = run_restore(w, "--env", "prod", "--from", str(old_prod), "--yes-really")
        calls = w.calls()
    finally:
        holder.kill()
        holder.wait()
    check(code == 1 and "busy" in out and sha(live) == before and "docker start carlink_api" in calls,
          "the live database busy (held open): nothing replaced, the stack started again, exit 1", out)


def main() -> int:
    for section in (backup_kinds, backup_integrity, backup_retention, old_backup_over_new_pools, newest_pick,
                    restore_test_e2e):
        try:
            section()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    w = restore_world()
    for section in (restore_refusals, restore_prod, restore_staging, restore_guard):
        try:
            section(w)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(GAPS)} known gap(s)")
    for g in GAPS:
        print(f"  GAP  {g}")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
