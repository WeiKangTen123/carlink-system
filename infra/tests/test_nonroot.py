#!/usr/bin/env python3
"""S-M7 (QA-G13-10) for real: the api and the bot as the carlink user
(10002:10002) on data root wrote -- real owners, real modes, real SQLite,
and two users in one shared AI folder. On Linux with a passwordless sudo
(CI's runner); it never touches a server, Docker or a real volume.

    python infra/tests/test_nonroot.py

Elsewhere (Windows, macOS, no sudo, no setpriv) it says so and passes --
except in CI (CI=true), where it must run. Everything happens in one temp
folder, removed at the end (as root). The app's code is copied there, so
uid 10002 -- no such user on the runner: setpriv runs a process as a number,
as the image's carlink user -- can read it.

1. A volume as a root api and bot left it (the database, incidents/<case>/
   photos and PDFs, intake/, ai_derived/, tmp/, .last_backup, a root-only
   0600 file, a symlink out of it): python -m app.ops.storage_owner as root
   makes it all 10002:10002, keeps every mode and every byte, never touches
   a symlink's target; a second run changes nothing; --check then: nothing
   to change. A code file only its owner reads (a checkout made with umask
   077): uid 10002 can't import it, and the step fails, naming it.
2. As uid 10002 before the step: the smoke's data check FAILs; after it:
   the database written (WAL), a new case folder and photo, tmp/ -- and the
   smoke's data check passes.
3. The host's readers as root (backup.sh's online copy, deploy.sh's data
   check): the database read and copied; the -wal / -shm SQLite makes as
   root take the database file's owner (10002), so the app keeps writing.
4. A rollback to root: new root files (0755 folders, 0644 and 0600 files)
   -> the smoke's data check as 10002 FAILs -> the step again -> passes;
   no file's contents changed.
5. The shared AI folder as `install -d -m 700` made it: the step gives it
   the carlink group (folders 2770, files 0660, owners kept); a root
   process and a uid-10002 process, both on this release's code, count in
   the one day file: neither loses the other's requests, every file stays
   0660. A day file a release from before this one wrote (root's, 0600):
   the uid-10002 process never writes over it (production lane: its own
   window; staging lane: refused); the step again (deploy.sh runs it at each
   start as carlink): counting goes on from its counts. The smoke's shared
   folder check as uid 10002 all along: ok after the step, a WARN naming
   day/ while the old release's file is there, and a root 0600 write in
   progress (.<name>.<x>.tmp) never counts (review M1, L6). A folder that
   isn't the quota folder (another app's script with +x, its folder): the
   step exits 3, LEFT ALONE, every owner and mode as it was (review M3).
6. A root process holding the database open (WAL; its -wal / -shm root's)
   while the step runs: they become 10002's too, and uid 10002 writes on
   while the root reader still has it open (review L6).
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAILURES: list[str] = []
PASSED = [0]
UID = GID = 10002
KEY = "test-key-value"
MODEL = "gemini-3.5-flash-lite"


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(detail)[-1500:]}" if detail else ""))
    return bool(cond)


# What the root api / bot / host and the carlink api / bot do, run as either.
DRIVER = r'''
import hashlib, json, os, sqlite3, sys
from pathlib import Path
cmd, args = sys.argv[1], sys.argv[2:]
KEY, MODEL = "test-key-value", "gemini-3.5-flash-lite"  # as in the test


def tree(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, root)
            data = None
            if os.path.isfile(p) and not os.path.islink(p):
                with open(p, "rb") as f:
                    data = hashlib.sha256(f.read()).hexdigest()
            out[rel] = [st.st_uid, st.st_gid, oct(st.st_mode & 0o7777), data]
    st = os.lstat(root)
    out["."] = [st.st_uid, st.st_gid, oct(st.st_mode & 0o7777), None]
    return out


if cmd == "make-volume":  # root: what a root api and bot leave
    v, outside = args
    os.umask(0o022)
    for d in ("incidents/CASE-TST-0001/photos", "intake/session-1", "ai_derived", "tmp", ".ratelimit"):
        os.makedirs(os.path.join(v, d), exist_ok=True)
    con = sqlite3.connect(os.path.join(v, "carlink.db"))
    con.execute("pragma journal_mode=wal")
    con.execute("create table reports (id integer primary key, note text)")
    con.execute("insert into reports (note) values ('TST 1234, made up')")
    con.commit()
    con.close()
    for rel, data in (("incidents/CASE-TST-0001/photos/front.jpg", b"jpeg"), ("incidents/CASE-TST-0001/r.pdf", b"%PDF"),
                      ("intake/session-1/draft.json", b"{}"), ("ai_derived/x.json", b"{}"), ("tmp/upload.part", b".."),
                      (".last_backup", b'{"at": "x"}'), (".ratelimit/k.json", b"[]")):
        Path(v, rel).write_bytes(data)
    Path(v, "tmp", "root-only").write_bytes(b"0600")
    os.chmod(os.path.join(v, "tmp", "root-only"), 0o600)
    Path(outside).write_bytes(b"outside the volume")
    os.chmod(outside, 0o600)
    os.symlink(outside, os.path.join(v, "tmp", "link-out"))
elif cmd == "tree":  # root
    print(json.dumps(tree(args[0])))
elif cmd == "app-writes":  # the app: the database, a new case, tmp/
    v = args[0]
    con = sqlite3.connect(os.path.join(v, "carlink.db"), timeout=10)
    con.execute("pragma journal_mode=wal")
    con.execute("insert into reports (note) values ('written by the app')")
    con.commit()
    n = con.execute("select count(*) from reports").fetchone()[0]
    con.close()
    case = os.path.join(v, "incidents", "CASE-TST-%04d" % (n + 10), "photos")
    os.makedirs(case)
    Path(case, "p.jpg").write_bytes(b"jpeg")
    Path(v, "tmp", "upload.part").write_bytes(b"replaced")
    print(json.dumps({"reports": n}))
elif cmd == "root-writes":  # root: a rolled-back release's api
    v = args[0]
    os.umask(0o022)
    os.makedirs(os.path.join(v, "incidents", "CASE-TST-0099", "photos"))
    Path(v, "incidents", "CASE-TST-0099", "photos", "p.jpg").write_bytes(b"jpeg")
    Path(v, "tmp", "root-0600").write_bytes(b"x")
    os.chmod(os.path.join(v, "tmp", "root-0600"), 0o600)
elif cmd == "smoke-data":  # the smoke's data check, as whoever runs it
    from app.ops import smoke
    print(smoke._safely(smoke.check_data_owner))
elif cmd == "root-reads":  # root: backup.sh's online copy, the data check
    db, copy = args
    con = sqlite3.connect(db, timeout=10)
    con.execute("select count(*) from reports").fetchone()
    owners = {ext: [os.stat(db + ext).st_uid, os.stat(db + ext).st_gid] for ext in ("-wal", "-shm")
              if os.path.exists(db + ext)}
    dst = sqlite3.connect(copy)
    con.backup(dst)
    dst.close()
    con.close()
    print(json.dumps({"owners": owners, "copy": os.path.getsize(copy)}))
elif cmd == "mkdir-700":  # root: install -d -m 700
    os.mkdir(args[0], 0o700)
    os.chmod(args[0], 0o700)
elif cmd == "count":  # a stack's AI requests through the shared folder
    lane, n = args[0], int(args[1])
    from app.ai import quota_guard, rate_limit
    quota_guard.LOCK_TIMEOUT_SECONDS = 30
    out = {"sent": 0, "refused": 0, "why": None, "mode": quota_guard.mode()}
    for _ in range(n):
        try:
            rate_limit.acquire(KEY, model=MODEL)
            out["sent"] += 1
        except quota_guard.LaneRefused as exc:
            out["refused"] += 1
            out["why"] = exc.why
    own = Path(os.environ["STORAGE_DIR"]) / ".ratelimit" / (quota_guard.key_tag(KEY) + ".json")
    out["own_window"] = len(json.loads(own.read_text())) if own.exists() else 0
    print(json.dumps(out))
elif cmd == "old-day-file":  # root, a release from before S-M7: mkstemp 0600, replace
    import tempfile
    path, counts, day = args[0], json.loads(args[1]), args[2]
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f:
        json.dump({"day": day, "counts": counts}, f)
    os.replace(tmp, path)
elif cmd == "smoke-shared":  # the smoke's shared AI folder check, as whoever runs it
    from app.ops import smoke
    print(smoke._safely(smoke.check_shared_quota))
elif cmd == "hold-db":  # root: a reader holding the database open (WAL) until its stdin closes
    con = sqlite3.connect(args[0], timeout=10)
    con.execute("pragma journal_mode=wal")
    con.execute("insert into reports (note) values ('held open')")
    con.commit()
    print("held", flush=True)
    sys.stdin.readline()
    con.close()
elif cmd == "root-file":  # root: a 0600 file (a write in progress, as a root release leaves it)
    Path(args[0]).write_bytes(b"{}")
    os.chmod(args[0], 0o600)
elif cmd == "wrong-folder":  # root: a folder that isn't the quota folder (another app's, made up)
    top = args[0]
    os.makedirs(os.path.join(top, "otherapp", "bin"))
    os.makedirs(os.path.join(top, "day"))
    Path(top, "otherapp", "bin", "run.sh").write_text("#!/bin/sh\necho made up\n")
    os.chmod(os.path.join(top, "otherapp", "bin", "run.sh"), 0o755)
elif cmd == "today":
    from app.ai import quota_guard
    print(json.dumps({"day": quota_guard.today(), "tag": quota_guard.key_tag(KEY)}))
else:
    sys.exit("unknown " + cmd)
'''


class Box:
    def __init__(self):
        self.work = Path(tempfile.mkdtemp(prefix="carlink-nonroot-", dir="/tmp"))
        os.chmod(self.work, 0o755)
        code = self.work / "code"
        shutil.copytree(REPO / "apps" / "bot-service" / "app", code / "app",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for dirpath, dirnames, filenames in os.walk(self.work):
            os.chmod(dirpath, 0o755)
            for name in filenames:
                os.chmod(os.path.join(dirpath, name), 0o644)
        self.driver = self.work / "driver.py"
        self.driver.write_text(DRIVER, encoding="utf-8")
        os.chmod(self.driver, 0o644)
        self.code = code
        self.vol = self.work / "bot_data"
        self.secrets = self.work / "ai_secrets"
        self.shared = self.work / "ai-shared"
        self.root_storage = self.work / "root-storage"

    def env(self, storage: Path, **extra) -> list[str]:
        base = {"PYTHONPATH": str(self.code), "PYTHONDONTWRITEBYTECODE": "1", "HOME": "/tmp",
                "PATH": "/usr/bin:/bin", "STORAGE_DIR": str(storage), "SECRETS_DIR": str(self.secrets),
                "DATABASE_URL": f"sqlite:///{storage}/carlink.db", "RUN_BACKGROUND_CLEANUP": "false",
                "GEMINI_MAX_REQUESTS_PER_MINUTE": "100000", "GEMINI_MIN_CALL_INTERVAL_SECONDS": "0",
                "GEMINI_STAGING_MAX_PER_MINUTE": "100000", "GEMINI_QUOTA_MINUTE_BUDGET": "300000",
                "GEMINI_QUOTA_PROD_PER_MINUTE": "100000", "GEMINI_STAGING_WINDOW_SHARE": "100000",
                "GEMINI_STAGING_DAY_MAX": "100000", "GEMINI_STAGING_PROD_BUSY": "100000",
                "GEMINI_STAGING_MODEL_RESERVE": "0", "GEMINI_QUOTA_DAY_LIMITS": f"{MODEL}=1000000"}
        base.update(extra)
        return [f"{k}={v}" for k, v in base.items()]

    def run(self, who: str, args: list[str], storage: Path | None = None, **extra) -> subprocess.CompletedProcess:
        drop = [] if who == "root" else ["setpriv", f"--reuid={UID}", f"--regid={GID}", "--clear-groups"]
        cmd = ["sudo", "-n", "env", *self.env(storage or self.vol, **extra), *drop, sys.executable, *args]
        return subprocess.run(cmd, cwd=self.work, capture_output=True, text=True, timeout=300)

    def driver_run(self, who: str, *args, storage: Path | None = None, **extra) -> subprocess.CompletedProcess:
        return self.run(who, [str(self.driver), *args], storage, **extra)

    def json(self, who: str, *args, **kw):
        r = self.driver_run(who, *args, **kw)
        if r.returncode != 0:
            raise RuntimeError(f"{who} {args[0]} failed: {r.stdout[-400:]} {r.stderr[-800:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])

    def owner_step(self, *extra: str) -> subprocess.CompletedProcess:
        return self.run("root", ["-m", "app.ops.storage_owner", "--storage", str(self.vol), "--secrets",
                                 str(self.secrets), *extra])

    def tree(self, root: Path) -> dict:
        return self.json("root", "tree", str(root))

    def remove(self) -> None:
        subprocess.run(["sudo", "-n", "rm", "-rf", "--one-file-system", str(self.work)], capture_output=True)


def first_step(box: Box) -> None:
    print("\n1. the ownership step on a volume a root api and bot left")
    r = box.driver_run("root", "make-volume", str(box.vol), str(box.work / "outside.txt"))
    check(r.returncode == 0, "a made-up volume, written as root", r.stderr)
    subprocess.run(["sudo", "-n", "mkdir", "-m", "700", str(box.secrets)], check=True)
    subprocess.run(["sudo", "-n", "sh", "-c", f"umask 077; echo made-up > {box.secrets}/ai-keys.secret"], check=True)
    before = box.tree(box.vol)
    check(all(v[0] == 0 for v in before.values()), "every entry root's before the step", repr(list(before.items())[:3]))
    r = box.owner_step()
    after = box.tree(box.vol)
    check(r.returncode == 0 and "changed" in r.stdout, "python -m app.ops.storage_owner as root: exit 0",
          r.stdout + r.stderr)
    check(all(v[:2] == [UID, GID] for v in after.values()), "every entry of the volume 10002:10002 (the folder too)",
          repr({k: v[:2] for k, v in after.items() if v[:2] != [UID, GID]}))
    check(all(after[k][2:] == before[k][2:] for k in before) and set(after) == set(before),
          "every mode and every byte as it was; nothing added or removed")
    outside = os.lstat(box.work / "outside.txt")
    check(outside.st_uid == 0 and stat.S_IMODE(outside.st_mode) == 0o600, "the symlink's target outside: untouched")
    secrets = box.tree(box.secrets)
    check(all(v[:2] == [UID, GID] for v in secrets.values()) and secrets["ai-keys.secret"][2] == oct(0o600),
          "the secrets volume too (ai-keys.secret stays 0600: its owner reads it)", repr(secrets))
    r = box.owner_step()
    check(r.returncode == 0 and "; 0 changed" in r.stdout, "a second run: 0 changed (idempotent)", r.stdout)
    r = box.owner_step("--check")
    check(r.returncode == 0 and "nothing to change" in r.stdout and "all readable by the carlink user" in r.stdout,
          "--check: nothing to change; the code readable by all", r.stdout)
    # The host checkout made with umask 077: uid 10002 can't import that
    # file, so the step fails (deploy.sh then starts the api and bot as root).
    victim = box.code / "app" / "ops" / "health.py"
    os.chmod(victim, 0o600)
    try:
        imp = box.run("carlink", ["-c", "import app.ops.health"])
        r = box.owner_step()
    finally:
        os.chmod(victim, 0o644)
    check(imp.returncode != 0 and r.returncode == 2 and "not readable by the carlink user" in r.stdout
          and "ops/health.py" in r.stdout,
          "a code file only its owner reads: uid 10002 can't import it, and the step fails (exit 2), naming it",
          imp.stderr[-300:] + r.stdout)


def app_as_carlink(box: Box, before_step: Box | None = None) -> None:
    print("\n2. the api and the bot as uid 10002")
    if before_step is not None:
        r = before_step.driver_run("carlink", "smoke-data")
        check(r.returncode == 0 and r.stdout.startswith("fail") and "storage_owner" in r.stdout,
              "before the step: the smoke's data check FAILS for uid 10002 (says what to run)", r.stdout + r.stderr)
    r = box.driver_run("carlink", "app-writes", str(box.vol))
    check(r.returncode == 0 and '"reports": 2' in r.stdout,
          "after it: the database written (WAL), a new case folder and photo, tmp/ replaced", r.stdout + r.stderr)
    r = box.driver_run("carlink", "smoke-data")
    check(r.returncode == 0 and r.stdout.startswith("ok (uid 10002"), "the smoke's data check passes", r.stdout + r.stderr)


def host_readers(box: Box) -> None:
    print("\n3. the host's readers, as root")
    got = box.json("root", "root-reads", str(box.vol / "carlink.db"), str(box.work / "copy.db"))
    check(got["copy"] > 0, "backup.sh's online copy as root: made")
    check(got["owners"] and all(v == [UID, GID] for v in got["owners"].values()),
          "the -wal / -shm SQLite made as root are 10002's (the database file's owner), not root's", repr(got))
    r = box.driver_run("carlink", "app-writes", str(box.vol))
    check(r.returncode == 0, "... so the app writes on after a root reader", r.stdout + r.stderr)


def rollback(box: Box) -> None:
    print("\n4. a rollback to root writes root's files; forward again")
    r = box.driver_run("root", "root-writes", str(box.vol))
    check(r.returncode == 0, "a root api wrote a new case and a 0600 file", r.stderr)
    r = box.driver_run("carlink", "smoke-data")
    check(r.stdout.startswith("fail") and "storage/incidents" in r.stdout and "storage/tmp" in r.stdout
          and "CASE-TST" not in r.stdout,
          "uid 10002 then: the smoke's data check FAILS, naming the top folders only", r.stdout + r.stderr)
    before = box.tree(box.vol)
    r = box.owner_step()
    after = box.tree(box.vol)
    check(r.returncode == 0 and "; 4 changed" in r.stdout,
          "the step again (each start as carlink): just those 4 (2 folders, 2 files)", r.stdout)
    check(all(after[k][2:] == before[k][2:] for k in before), "no mode, no byte changed")
    r = box.driver_run("carlink", "smoke-data")
    check(r.stdout.startswith("ok"), "the smoke's data check passes again", r.stdout)


def shared_folder(box: Box) -> None:
    print("\n5. the shared AI folder, two users")
    r = box.driver_run("root", "mkdir-700", str(box.shared))
    check(r.returncode == 0, "the folder as `install -d -m 700` made it", r.stderr)
    root_storage = box.root_storage
    subprocess.run(["sudo", "-n", "mkdir", "-m", "700", str(root_storage)], check=True)
    env = {"GEMINI_SHARED_QUOTA_DIR": str(box.shared)}
    got = box.json("root", "count", "prod", "3", storage=root_storage, **env)
    check(got["sent"] == 3 and got["mode"] == "shared", "a root production stack counts 3 there", repr(got))
    got = box.json("carlink", "count", "staging", "1", **env, GEMINI_QUOTA_LANE="staging")
    check(got["refused"] == 1 and got["mode"] == "refuse",
          "before the step, uid 10002 can't use it: staging refused (nothing sent)", repr(got))
    r = box.owner_step("--shared", str(box.shared))
    check(r.returncode == 0 and "shared AI folder" in r.stdout, "the step with the shared folder", r.stdout + r.stderr)
    modes = box.tree(box.shared)
    dirs = {k: v for k, v in modes.items() if v[3] is None}
    files = {k: v for k, v in modes.items() if v[3] is not None}
    check(all(v[1] == GID and v[2] == oct(0o2770) and v[0] == 0 for v in dirs.values()),
          "folders: the carlink group, 2770, still root's", repr(dirs))
    check(files and all(v[1] == GID and v[2] == oct(0o660) for v in files.values()),
          "files: the carlink group, 0660", repr(files))
    got = box.json("carlink", "count", "staging", "2", **env, GEMINI_QUOTA_LANE="staging")
    check(got["sent"] == 2 and got["mode"] == "shared", "uid 10002 (staging) counts 2 there", repr(got))
    got = box.json("root", "count", "prod", "1", storage=root_storage, **env)
    check(got["sent"] == 1, "root (production) counts 1 more", repr(got))
    got = box.json("carlink", "count", "prod", "2", **env)
    check(got["sent"] == 2 and got["own_window"] == 0, "uid 10002 (production) counts 2, in the shared window",
          repr(got))
    info = box.json("root", "today", storage=root_storage, **env)
    day_path = box.shared / "day" / f"v1-{info['tag']}.json"
    day = json.loads(subprocess.run(["sudo", "-n", "cat", str(day_path)], capture_output=True, text=True).stdout)
    check(day["counts"] == {MODEL: {"prod": 6, "staging": 2}}, "the one day file: 6 production, 2 staging -- none lost",
          repr(day))
    modes = box.tree(box.shared)
    check(all(v[1] == GID and v[2] in (oct(0o660), oct(0o2770)) for v in modes.values()),
          "every file either stack wrote since: the carlink group, 0660 (folders 2770)",
          repr({k: v for k, v in modes.items() if v[1] != GID or v[2] not in (oct(0o660), oct(0o2770))}))

    # A release from before S-M7 (root, 0600) writes the day file.
    r = box.driver_run("root", "old-day-file", str(day_path), json.dumps({MODEL: {"prod": 50}}), info["day"])
    check(r.returncode == 0, "an old release (root) rewrites the day file 0600", r.stderr)
    old = subprocess.run(["sudo", "-n", "cat", str(day_path)], capture_output=True, text=True).stdout
    got = box.json("carlink", "count", "prod", "1", **env)
    check(got["sent"] == 1 and got["own_window"] >= 1, "uid 10002 (production): its own window, no error", repr(got))
    got = box.json("carlink", "count", "staging", "1", **env, GEMINI_QUOTA_LANE="staging")
    check(got["refused"] == 1 and "SharedUnreadable" in (got["why"] or ""), "uid 10002 (staging): refused", repr(got))
    now = subprocess.run(["sudo", "-n", "cat", str(day_path)], capture_output=True, text=True).stdout
    check(now == old, "the old release's counts are NOT written over", now)
    r = box.driver_run("carlink", "smoke-shared", **env)
    check(r.returncode == 0 and r.stdout.startswith("warn") and "day" in r.stdout and info["tag"] not in r.stdout,
          "the smoke as uid 10002 meanwhile: a WARN (not a FAIL) naming day/ only", r.stdout + r.stderr)
    r = box.owner_step("--shared", str(box.shared))
    got = box.json("carlink", "count", "staging", "1", **env, GEMINI_QUOTA_LANE="staging")
    day = json.loads(subprocess.run(["sudo", "-n", "cat", str(day_path)], capture_output=True, text=True).stdout)
    check(got["sent"] == 1 and day["counts"] == {MODEL: {"prod": 50, "staging": 1}},
          "the step again: counting goes on from the old release's counts", repr((got, day)))
    r = box.driver_run("carlink", "smoke-shared", **env)
    check(r.returncode == 0 and r.stdout.startswith("ok"), "the smoke's shared folder check as uid 10002: ok again",
          r.stdout + r.stderr)

    # A write in progress (mkstemp: .<name>.<x>.tmp, 0600) a root release left: never counts (review M1).
    stray = box.shared / "day" / f".v1-{info['tag']}.json.abc_123.tmp"
    r = box.driver_run("root", "root-file", str(stray))
    check(r.returncode == 0, "a root 0600 write in progress in day/", r.stderr)
    r = box.driver_run("carlink", "smoke-shared", **env)
    check(r.returncode == 0 and r.stdout.startswith("ok"), "the smoke as uid 10002: it doesn't count -- still ok",
          r.stdout + r.stderr)
    r = box.owner_step("--shared", str(box.shared))
    check(r.returncode == 0 and "LEFT ALONE" not in r.stdout,
          "the step: a quota folder with a write in progress is still the quota folder (exit 0)", r.stdout + r.stderr)
    subprocess.run(["sudo", "-n", "rm", "-f", str(stray)], check=True)

    # A wrong CARLINK_AI_SHARED_DIR (review M3): another app's script with +x and its folder.
    wrong = box.work / "wrong-shared"
    r = box.driver_run("root", "wrong-folder", str(wrong))
    check(r.returncode == 0, "a made-up folder of another app's, as root", r.stderr)
    before = box.tree(wrong)
    r = box.owner_step("--shared", str(wrong))
    after = box.tree(wrong)
    check(r.returncode == 3 and "LEFT ALONE" in r.stdout and "otherapp" not in r.stdout and "run.sh" not in r.stdout,
          "the step with it as --shared: exit 3, LEFT ALONE, nothing in it named", r.stdout + r.stderr)
    check(after == before and after["otherapp/bin/run.sh"][2] == oct(0o755),
          "... every owner, group and mode as it was (the script keeps its exec bit)", repr((before, after)))


def wal_during_step(box: Box, before: Box) -> None:
    print("\n6. the step while a root reader holds the database open (WAL)")
    db = before.vol / "carlink.db"
    cmd = ["sudo", "-n", "env", *before.env(before.vol), sys.executable, str(before.driver), "hold-db", str(db)]
    holder = subprocess.Popen(cmd, cwd=before.work, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True)
    try:
        line = holder.stdout.readline().strip()
        if line != "held":
            out, err = holder.communicate(timeout=60)  # closes its stdin
            check(False, "a root process holds the database open, in WAL", line + out + err)
            return
        t = before.tree(before.vol)
        wal = {k: t.get(k) for k in ("carlink.db-wal", "carlink.db-shm")}
        check(all(v and v[0] == 0 for v in wal.values()), "a root process holds it open: its -wal and -shm root's",
              repr(wal))
        r = before.owner_step()
        t = before.tree(before.vol)
        check(r.returncode == 0 and all((t.get(k) or [None, None])[:2] == [UID, GID] for k in wal),
              "the step meanwhile: the -wal and -shm 10002's too", r.stdout + repr({k: t.get(k) for k in wal}))
        r = before.driver_run("carlink", "app-writes", str(before.vol))
        check(r.returncode == 0 and '"reports": 3' in r.stdout,
              "uid 10002 writes the database while the root reader still holds it open", r.stdout + r.stderr)
        r = before.driver_run("carlink", "smoke-data")
        check(r.returncode == 0 and r.stdout.startswith("ok"), "the smoke's data check passes", r.stdout + r.stderr)
    finally:
        if holder.poll() is None:
            holder.communicate(timeout=60)  # closes its stdin: it closes the database and exits
    check(holder.returncode == 0, "the root reader closes cleanly", str(holder.returncode))


def can_run() -> str | None:
    """Why this can't run here, or None."""
    if not sys.platform.startswith("linux"):
        return f"not Linux ({sys.platform})"
    if shutil.which("sudo") is None or subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
        return "no passwordless sudo"
    if shutil.which("setpriv") is None:
        return "no setpriv (util-linux)"
    return None


def main() -> int:
    why = can_run()
    if why:
        if os.environ.get("CI") == "true":
            print(f"FAIL: CI must run this, but {why}")
            return 1
        print(f"skip: {why} -- CI's Linux runner runs these (sudo, setpriv)")
        return 0
    box = Box()
    try:
        r = box.run("carlink", ["-c", "import app.ai.quota_guard, app.ops.smoke, app.ops.storage_owner; print('ok')"])
        if not check(r.returncode == 0 and "ok" in r.stdout, "uid 10002 runs this Python and imports the app",
                     r.stdout + r.stderr):
            return 1
        sections = [first_step, app_as_carlink, host_readers, rollback, shared_folder, wal_during_step]
        before = Box()
        try:
            before.driver_run("root", "make-volume", str(before.vol), str(before.work / "outside.txt"))
            subprocess.run(["sudo", "-n", "mkdir", "-m", "700", str(before.secrets)], check=True)
            for section in sections:
                try:
                    if section in (app_as_carlink, wal_during_step):
                        section(box, before)
                    else:
                        section(box)
                except Exception as exc:
                    import traceback
                    traceback.print_exc()
                    FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
        finally:
            before.remove()
    finally:
        box.remove()
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
