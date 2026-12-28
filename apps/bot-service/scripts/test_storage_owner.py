"""S-M7 (QA-G13-10): app/ops/storage_owner.py, the step that makes the api's
and the bot's data the carlink user's before they run as it, and the smoke's
two checks of it (app/ops/smoke.py: "data", "shared AI folder").

    python scripts/test_storage_owner.py

1. own(): everything under a volume -- the database and its -wal / -shm,
   incidents/<case>/ photos and PDFs, intake/, ai_derived/, tmp/,
   .last_backup -- given uid:gid; a second run changes nothing; --check
   counts and changes nothing; a symlink's own owner only (never its
   target, never entered); a folder on another filesystem left alone and
   not entered; a pipe left alone; an entry that can't be changed is an
   error that says what went wrong, never which entry, and no line holds a
   path (no case or photo name). Portable: owners are faked (no root here).
2. share() (POSIX, real modes): the shared AI folder's folders 2770 and
   files 0660 with the group given, owners kept; a symlink there never
   followed (its target's mode unchanged); a second run changes nothing.
3. main(): refuses without root (unless --check), says what it would change
   with --check (exit 1) or that nothing is left (exit 0); only on Linux.
4. The smoke's checks: as root -- ok; as another user -- every folder of the
   volumes written, every file read, the database files written; what isn't
   named by its top folder only (no case's file name); the shared AI folder:
   none set -- ok, set but not mounted -- FAIL, not writable -- FAIL.
6. share() changes nothing in a folder that isn't laid out as the quota
   folder (only day/ window/ locks/ allowance/ with their quota files, no
   exec bit, nothing deeper, no symlink): a wrong CARLINK_AI_SHARED_DIR
   (another app's script with +x, its folder) is LEFT ALONE, every mode as
   it was, nothing named (review M3). The smoke: a .*.tmp write in progress
   and an entry gone meanwhile never count; only the shared folder short is
   a WARN, exit 4 (review M1).
5. The code (the read-only mount of the host checkout) is only looked at:
   git's modes with umask 022 or 002 -- ok; a file or folder others can't
   read (umask 077 / 027) -- a FAIL naming it, with the fix (so deploy.sh
   starts the api and bot as root, as before); nothing there changed.
Offline; temp folders only; no AI, no network.
"""
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_tmp = Path(tempfile.mkdtemp(prefix="storage-owner-test-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str(_tmp / "storage")
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'storage' / 'carlink.db').as_posix()}"
os.environ["SECRETS_DIR"] = str(_tmp / "secrets")
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ.pop("GEMINI_SHARED_QUOTA_DIR", None)

from app.ops import smoke, storage_owner  # noqa: E402

PASSED = [0]
FAILURES: list[str] = []
POSIX = os.name == "posix"


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(detail)[-1200:]}" if detail else ""))
    return bool(cond)


def can_symlink(where: Path) -> bool:
    try:
        os.symlink(where / "nothing", where / "probe-link")
        os.unlink(where / "probe-link")
        return True
    except (OSError, NotImplementedError):
        return False


def volume(base: Path) -> Path:
    """A made-up bot_data volume, as root left it (no real case: TST plates)."""
    v = base / "bot_data"
    for folder in ("incidents/CASE-TST-0001/photos", "intake/session-1", "ai_derived", "tmp", ".ratelimit"):
        (v / folder).mkdir(parents=True)
    for rel, data in (("carlink.db", b"SQLite format 3\x00 made up"), ("carlink.db-wal", b"wal"),
                      ("carlink.db-shm", b"shm"), ("incidents/CASE-TST-0001/photos/front-TST1234.jpg", b"jpeg"),
                      ("incidents/CASE-TST-0001/report.pdf", b"%PDF-1.4"), ("intake/session-1/draft.json", b"{}"),
                      ("ai_derived/x.json", b"{}"), ("tmp/upload.part", b"..."), (".last_backup", b"{}"),
                      (".ratelimit/abc.json", b"[]")):
        (v / rel).write_bytes(data)
    return v


class FakeOwners:
    """Owners without root: storage_owner._entries' stat results carry the
    owners set here (root's, 0:0, until changed); its _chown records each
    change and whether it went through the entry's folder descriptor."""

    def __init__(self):
        self.owner: dict[str, tuple[int, int]] = {}
        self.calls: list[tuple[str, bool]] = []
        self.real_entries = storage_owner._entries
        self.real_chown = storage_owner._chown

    def entries(self, root):
        for path, st, at in self.real_entries(root):
            uid, gid = self.owner.get(path, (0, 0))
            yield path, os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink, uid, gid, st.st_size,
                                        int(st.st_atime), int(st.st_mtime), int(st.st_ctime))), at

    def chown(self, path, at, uid, gid):
        self.calls.append((str(path), at is not None))
        self.owner[str(path)] = (uid, gid)

    def __enter__(self):
        storage_owner._entries = self.entries
        storage_owner._chown = self.chown
        return self

    def __exit__(self, *exc):
        storage_owner._entries = self.real_entries
        storage_owner._chown = self.real_chown


def owning() -> None:
    print("\n1. own(): the volumes made the carlink user's; again: nothing")
    base = Path(tempfile.mkdtemp(prefix="own-", dir=_tmp))
    v = volume(base)
    outside = base / "outside.txt"
    outside.write_bytes(b"not the volume's")
    links = can_symlink(base)
    if links:
        os.symlink(outside, v / "tmp" / "link-out")
        os.symlink(base, v / "tmp" / "dir-link")
    entries = sum(1 for _ in storage_owner.walk(str(v)))
    with FakeOwners() as fake:
        first = storage_owner.own("storage", str(v))
        check(first.changed == first.seen == entries and not first.errors and first.left == 0,
              f"a volume root wrote: all {entries} entries given 10002:10002 (the folder itself too)",
              first.line(False))
        if hasattr(os, "fwalk"):
            check(all(through for p, through in fake.calls if p != str(v)),
                  "every entry under the volume changed through its folder's descriptor (os.fwalk; review L1)")
        else:
            print("    skip the descriptors (no os.fwalk on Windows; CI, Linux, checks them)")
        check(set(fake.owner.values()) == {(storage_owner.UID, storage_owner.GID)} and
              storage_owner.UID == storage_owner.GID == 10002, "... to 10002:10002")
        check(not any(c[0].startswith(str(base / "outside")) for c in fake.calls)
              and not any(Path(c[0]).parent == v / "tmp" / "dir-link" for c in fake.calls),
              "a symlink's target is never changed, a linked folder never entered" if links
              else "nothing outside the volume (no symlinks on this machine)")
        n = len(fake.calls)
        second = storage_owner.own("storage", str(v))
        check(second.changed == 0 and len(fake.calls) == n, "a second run: 0 changed, no chown (idempotent)",
              second.line(False))
        # A rollback's root container wrote new files meanwhile.
        (v / "incidents" / "CASE-TST-0002").mkdir()
        (v / "incidents" / "CASE-TST-0002" / "p.jpg").write_bytes(b"jpeg")
        check(storage_owner.own("storage", str(v), check=True).changed == 2 and len(fake.calls) == n,
              "--check after a root container wrote 2 entries: 2 to change, nothing changed")
        third = storage_owner.own("storage", str(v))
        check(third.changed == 2, "... and the next run changes just those 2", third.line(False))
    before = {p: p.read_bytes() for p in v.rglob("*") if p.is_file() and not p.is_symlink()}
    check(all(p.read_bytes() == b for p, b in before.items()) and outside.read_bytes() == b"not the volume's",
          "no file's contents touched; nothing deleted")

    # An entry that can't be changed: an error -- what, never which.
    photo = str(v / "incidents" / "CASE-TST-0001" / "photos" / "front-TST1234.jpg")

    class Refusing(FakeOwners):
        def chown(self, path, at, uid, gid):
            if str(path) == photo:
                raise PermissionError(1, "Operation not permitted")
            super().chown(path, at, uid, gid)

    with Refusing():
        t = storage_owner.own("storage", str(v))
    check(t.errors == ["Operation not permitted"] and "TST1234" not in t.line(False)
          and "CASE-TST" not in t.line(False) and str(v) not in t.line(False) and "FAILED" in t.line(False),
          "an entry that can't be changed: FAILED, says what went wrong; no path, no case, no photo name",
          t.line(False))

    # Another filesystem mounted inside (a folder whose device differs).
    base2 = Path(tempfile.mkdtemp(prefix="own-dev-", dir=_tmp))
    v2 = volume(base2)
    mounted = str(v2 / "intake")
    real_lstat = os.lstat

    def lstat(path, *a, **k):
        st = real_lstat(path, *a, **k)
        if str(path) == mounted:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, st.st_nlink, st.st_uid, st.st_gid,
                                   st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
        return st

    real_entry_stat = storage_owner._entry_stat

    def entry_stat(path, at):
        st = real_entry_stat(path, at)
        if str(path) == mounted:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, st.st_nlink, st.st_uid, st.st_gid,
                                   st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))
        return st

    os.lstat = lstat
    storage_owner._entry_stat = entry_stat
    try:
        seen = [p for p, _ in storage_owner.walk(str(v2))]
        own_seen = [p for p, _, _ in storage_owner._entries(str(v2))]
        with FakeOwners() as fake:
            t = storage_owner.own("storage", str(v2))
    finally:
        os.lstat = real_lstat
        storage_owner._entry_stat = real_entry_stat
    check(mounted in own_seen and not any(p.startswith(mounted + os.sep) for p in own_seen),
          "own()'s walk too: seen, never entered")
    check(mounted in seen and not any(p.startswith(mounted + os.sep) for p in seen),
          "a folder on another filesystem: seen, never entered")
    check(t.left == 1 and mounted not in fake.owner, "... and left alone (its owner unchanged)", t.line(False))
    if POSIX and hasattr(os, "mkfifo"):
        os.mkfifo(v2 / "tmp" / "a-pipe")
        with FakeOwners() as fake:
            t = storage_owner.own("storage", str(v2))
        check(t.left >= 1 and str(v2 / "tmp" / "a-pipe") not in fake.owner, "a pipe is left alone", t.line(False))

    # Review L1, for real (Linux, no root needed): lchown through os.fwalk's folder descriptors, to a group of
    # this user's own -- every entry (a symlink itself too), never a symlink's target, nothing entered through one.
    others = [g for g in os.getgroups() if g != os.getgid()] if POSIX and hasattr(os, "fwalk") else []
    if others:
        base3 = Path(tempfile.mkdtemp(prefix="own-real-", dir=_tmp))
        v3 = volume(base3)
        target = base3 / "target.txt"
        target.write_bytes(b"outside")
        os.symlink(target, v3 / "tmp" / "link-out")
        os.symlink(base3, v3 / "tmp" / "dir-link")
        t = storage_owner.own("storage", str(v3), uid=os.getuid(), gid=others[0])
        gids = {str(q): os.lstat(q).st_gid for q in [v3, *v3.rglob("*")]}
        check(not t.errors and t.changed == len(gids) and set(gids.values()) == {others[0]},
              "real lchown through fwalk's descriptors: every entry of the volume (the symlinks themselves too)",
              t.line(False) + repr({k: g for k, g in gids.items() if g != others[0]}))
        check(os.stat(target).st_gid == os.getgid() and os.lstat(base3).st_gid == os.getgid(),
              "... never a symlink's target (a file, a folder outside)")
        check(storage_owner.own("storage", str(v3), uid=os.getuid(), gid=others[0]).changed == 0,
              "... a second run: 0 changed")
    else:
        print("    skip the real lchown (needs Linux and a second group of this user's; CI's runner has one)")


def sharing() -> None:
    print("\n2. share(): the shared AI folder the group's (real modes)")
    if not POSIX:
        print("    skip: Windows has no owners or modes (CI, Linux, runs this)")
        return
    gid = os.getgid()
    base = Path(tempfile.mkdtemp(prefix="share-", dir=_tmp))
    shared = base / "ai-shared"
    shared.mkdir(mode=0o700)
    (shared / "day").mkdir(mode=0o700)
    (shared / "locks").mkdir(mode=0o755)
    day = shared / "day" / "v1-abc.json"
    day.write_text('{"day": "2026-12-28", "counts": {}}')
    os.chmod(day, 0o600)
    lock = shared / "locks" / "v1-abc.lock"
    lock.write_text("")
    os.chmod(lock, 0o644)
    victim = base / "victim.txt"
    victim.write_text("elsewhere")
    os.chmod(victim, 0o600)
    planted = shared / "day" / "planted"
    os.symlink(victim, planted)
    before = day.read_bytes()
    t = storage_owner.share("shared AI folder", str(shared), gid)
    check(t.skipped and t.changed == 0 and stat.S_IMODE(os.lstat(day).st_mode) == 0o600
          and stat.S_IMODE(os.lstat(shared).st_mode) == 0o700 and stat.S_IMODE(os.stat(victim).st_mode) == 0o600,
          "a symlink planted there: the whole folder LEFT ALONE by the pre-scan (review M3), nothing changed",
          t.line(False))
    # One planted after the pre-scan looked (a race): still never followed.
    real_layout = storage_owner.quota_layout_problem
    storage_owner.quota_layout_problem = lambda root: None
    try:
        t = storage_owner.share("shared AI folder", str(shared), gid)
    finally:
        storage_owner.quota_layout_problem = real_layout
    modes = {p.relative_to(base).as_posix(): oct(stat.S_IMODE(os.lstat(p).st_mode))
             for p in [shared, shared / "day", shared / "locks", day, lock]}
    check(modes == {"ai-shared": oct(0o2770), "ai-shared/day": oct(0o2770), "ai-shared/locks": oct(0o2770),
                    "ai-shared/day/v1-abc.json": oct(0o660), "ai-shared/locks/v1-abc.lock": oct(0o660)},
          "folders 2770, files 0660 (old 0600 / 0644 / 0700 / 0755 ones too)", repr(modes))
    check(all(os.lstat(p).st_gid == gid and os.lstat(p).st_uid == os.getuid() for p in [shared, day, lock]),
          "the group given; the owners kept")
    check(stat.S_IMODE(os.stat(victim).st_mode) == 0o600 and victim.read_text() == "elsewhere" and t.left == 1,
          "... one planted after the pre-scan looked: never followed (its target's mode unchanged), left alone",
          t.line(False))
    check(day.read_bytes() == before, "no contents touched")
    os.unlink(planted)
    again = storage_owner.share("shared AI folder", str(shared), gid)
    check(again.changed == 0 and not again.errors and not again.skipped, "a second run: 0 changed",
          again.line(False))


def main_cli() -> None:
    print("\n3. python -m app.ops.storage_owner")
    import contextlib
    import io

    def run(*args) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = storage_owner.main(list(args))
        return code, buf.getvalue()

    base = Path(tempfile.mkdtemp(prefix="cli-", dir=_tmp))
    v = volume(base)
    (base / "secrets").mkdir()
    code_dir = made_up_code(base)
    vols = ["--storage", str(v), "--secrets", str(base / "secrets"), "--code", str(code_dir)]
    if not (hasattr(os, "geteuid") and hasattr(os, "fchown")):
        code, out = run(*vols)
        check(code == 2 and "only on Linux" in out, "not Linux: exit 2, says so", out)
        return
    if os.geteuid() != 0:
        code, out = run(*vols)
        check(code == 2 and "run as root" in out, "not root: refused (exit 2), says how", out)
    code, out = run("--check", *vols)
    mine = os.getuid() == storage_owner.UID and os.getgid() == storage_owner.GID
    check((code == 0 and "nothing to change" in out) if mine else (code == 1 and " to change" in out),
          "--check: counts what isn't the carlink user's (exit 1), changes nothing", out)
    check("code " in out and "all readable by the carlink user" in out, "... and the code: all readable, said", out)
    code, out = run("--check", "--storage", str(base / "missing"), "--secrets", str(base / "secrets"),
                    "--code", str(code_dir))
    check(code == 2 and "storage: no such folder" in out, "a volume that isn't there: exit 2", out)
    code, out = run("--check", *vols, "--shared", str(base / "nope"))
    check("not mounted here (skipped)" in out, "a shared folder set but not mounted: skipped, said", out)
    wrong = base / "wrong-shared"
    (wrong / "otherapp").mkdir(parents=True)
    (wrong / "otherapp" / "run.sh").write_text("#!/bin/sh\n")
    os.chmod(wrong / "otherapp" / "run.sh", 0o755)
    code, out = run("--check", *vols, "--shared", str(wrong))
    check("WARN" in out and "LEFT ALONE" in out and "otherapp" not in out
          and stat.S_IMODE(os.stat(wrong / "otherapp" / "run.sh").st_mode) == 0o755,
          "--shared a folder that isn't the quota folder: WARN, LEFT ALONE, nothing changed or named", out)
    # The checkout made with umask 077: a file only its owner reads.
    os.chmod(code_dir / "ops" / "x.py", 0o600)
    try:
        code, out = run("--check", *vols)
    finally:
        os.chmod(code_dir / "ops" / "x.py", 0o644)
    check(code == 2 and "not readable by the carlink user" in out and "ops/x.py" in out
          and "chmod -R a+rX" in out, "code a user can't read (real modes): exit 2, names it, says the fix", out)


def made_up_code(base: Path) -> Path:
    """A tiny code folder as git checks it out with umask 022."""
    code = base / "app"
    (code / "ops").mkdir(parents=True)
    (code / "__init__.py").write_text("")
    (code / "ops" / "x.py").write_text("X = 1\n")
    if POSIX:
        for d in (code, code / "ops"):
            os.chmod(d, 0o755)
        for f in (code / "__init__.py", code / "ops" / "x.py"):
            os.chmod(f, 0o644)
    return code


def code_check() -> None:
    print("\n5. the code (read-only mount): only looked at; readable by all, or a FAIL")
    base = Path(tempfile.mkdtemp(prefix="code-", dir=_tmp))
    code = made_up_code(base)
    modes: dict[str, int] = {}
    real_walk = storage_owner.walk

    def walk(root):
        # Modes as a Linux checkout would have them (Windows has none).
        for path, st in real_walk(root):
            perm = modes.get(path, 0o755 if stat.S_ISDIR(st.st_mode) else 0o644)
            yield path, os.stat_result((stat.S_IFMT(st.st_mode) | perm,) + tuple(st)[1:10])

    before = {p: (p.read_bytes(), p.stat().st_mtime) for p in code.rglob("*") if p.is_file()}
    storage_owner.walk = walk
    try:
        t = storage_owner.readable("code", str(code))
        check(t.seen == 4 and not t.errors, "git's modes with umask 022 (0755 / 0644): readable by all", t.line(False))
        modes.update({str(code / "ops"): 0o775, str(code / "ops" / "x.py"): 0o664})
        t = storage_owner.readable("code", str(code))
        check(not t.errors, "... with umask 002 (0775 / 0664): readable by all", t.line(False))
        modes.update({str(code / "ops" / "x.py"): 0o600})
        t = storage_owner.readable("code", str(code))
        check(len(t.errors) == 1 and t.errors[0].replace(os.sep, "/").startswith("ops/x.py") and "0o600" in t.errors[0],
              "a 0600 file (umask 077): an error naming it", repr(t.errors))
        modes.update({str(code / "ops"): 0o750, str(code / "ops" / "x.py"): 0o640})
        t = storage_owner.readable("code", str(code))
        check([e.split(":")[0].replace(os.sep, "/") for e in t.errors] == ["ops", "ops/x.py"],
              "a 0750 folder and a 0640 file (umask 027): errors naming both", repr(t.errors))
    finally:
        storage_owner.walk = real_walk
    check(storage_owner.readable("code", str(base / "missing")).errors == ["not there"], "no code folder: an error")
    check(all((p.read_bytes(), p.stat().st_mtime) == b for p, b in before.items()), "nothing in the code changed")


def smoke_checks() -> None:
    print("\n4. the smoke's checks (app/ops/smoke.py)")
    storage = Path(os.environ["STORAGE_DIR"])
    secrets = Path(os.environ["SECRETS_DIR"])
    secrets.mkdir(exist_ok=True)
    (storage / "incidents" / "CASE-TST-0003").mkdir(parents=True, exist_ok=True)
    (storage / "incidents" / "CASE-TST-0003" / "front-TST9999.jpg").write_bytes(b"jpeg")
    (storage / "carlink.db").write_bytes(b"made up")
    verdict = smoke._safely(smoke.check_data_owner)
    if not hasattr(os, "geteuid"):
        check(verdict.startswith("ok") and "not Linux" in verdict, "not Linux: ok, not checked", verdict)
    elif os.geteuid() == 0:
        check(verdict.startswith("ok") and "root" in verdict, "as root: ok (root reads and writes everything)", verdict)
    else:
        check(verdict.startswith("ok") and "entries" in verdict, "this user's own volumes: ok", verdict)
        photo_dir = storage / "incidents" / "CASE-TST-0003"
        os.chmod(photo_dir, 0o500)
        try:
            verdict = smoke._safely(smoke.check_data_owner)
        finally:
            os.chmod(photo_dir, 0o755)
        check(verdict.startswith("fail") and "storage/incidents" in verdict and "storage_owner" in verdict
              and "CASE-TST" not in verdict and "TST9999" not in verdict,
              "a case folder it can't write: FAIL, named by its top folder only (no case, no file name), "
              "with what to run", verdict)
        os.chmod(storage / "carlink.db", 0o400)
        try:
            verdict = smoke._safely(smoke.check_data_owner)
        finally:
            os.chmod(storage / "carlink.db", 0o644)
        check(verdict.startswith("fail") and "the database file" in verdict, "a database file it can't write: FAIL",
              verdict)
    os.environ.pop("GEMINI_SHARED_QUOTA_DIR", None)
    check(smoke._safely(smoke.check_shared_quota).startswith("ok"), "no shared AI folder in this stack: ok")
    from app.config import settings

    os.environ["GEMINI_SHARED_QUOTA_DIR"] = str(_tmp / "not-mounted")
    verdict = smoke._safely(smoke.check_shared_quota)
    check(verdict.startswith("fail") and "isn't mounted" in verdict, "set but not mounted: FAIL", verdict)
    shared = _tmp / "ai-shared"
    (shared / "day").mkdir(parents=True)
    (shared / "day" / "v1-x.json").write_text("{}")
    os.environ["GEMINI_SHARED_QUOTA_DIR"] = str(shared)
    old = settings.gemini_shared_quota_dir
    settings.gemini_shared_quota_dir = str(shared)
    try:
        verdict = smoke._safely(smoke.check_shared_quota)
        check(verdict.startswith("ok") and "entries" in verdict, "mounted, and all of it read and written: ok", verdict)
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            os.chmod(shared / "day" / "v1-x.json", 0o400)
            try:
                verdict = smoke._safely(smoke.check_shared_quota)
            finally:
                os.chmod(shared / "day" / "v1-x.json", 0o660)
            check(verdict.startswith("warn") and "day" in verdict and "v1-x" not in verdict,
                  "a file there it can't write: a WARN (review M1: another stack's), named by its top folder", verdict)
            os.chmod(shared, 0o500)
            try:
                verdict = smoke._safely(smoke.check_shared_quota)
            finally:
                os.chmod(shared, 0o700)
            check(verdict.startswith("warn") and "can't write" in verdict, "the folder itself not writable: a WARN",
                  verdict)
        else:
            print("    skip the unwritable cases: Windows, or root (CI runs them as its own user)")
    finally:
        settings.gemini_shared_quota_dir = old
        os.environ.pop("GEMINI_SHARED_QUOTA_DIR", None)

    # Review M1: a write in progress (.<name>.<x>.tmp) is skipped; an entry gone between the look and the
    # test is fine; only one still there and unusable counts (portable: os.access stands in).
    shared2 = _tmp / "ai-shared-2"
    (shared2 / "day").mkdir(parents=True)
    passing = shared2 / "day" / ".v1-abc.json.k2j4_x.tmp"
    passing.write_text("{}")
    gone = shared2 / "day" / "v1-gone.json"
    gone.write_text("{}")
    stuck = shared2 / "day" / "v1-stuck.json"
    real_access = os.access

    def access(path, mode, *a, **k):
        if str(path) == str(passing):
            return False
        if str(path) == str(gone):
            if os.path.lexists(path):
                os.unlink(path)  # removed (renamed over) between the look and the test
            return False
        if str(path) == str(stuck):
            return False
        return real_access(path, mode, *a, **k)

    os.access = access
    try:
        seen, bad = smoke._unusable(str(shared2), os.R_OK | os.W_OK | os.X_OK, os.R_OK | os.W_OK)
        check(bad == [] and seen == 3, "a .*.tmp write in progress skipped, an entry gone meanwhile fine: nothing "
              "unusable", repr((seen, bad)))
        stuck.write_text("{}")
        seen, bad = smoke._unusable(str(shared2), os.R_OK | os.W_OK | os.X_OK, os.R_OK | os.W_OK)
        check(bad == ["day"], "... but one still there and unusable: named by its top folder", repr(bad))
    finally:
        os.access = real_access

    # The smoke's exit codes: a WARN alone is 4 (deploy.sh: production WARN, staging FAIL), a FAIL wins.
    import contextlib
    import io

    saved = {n: getattr(smoke, n) for n in ("check_database", "check_storage", "check_data_owner",
                                            "check_shared_quota")}
    smoke.check_database = smoke.check_storage = smoke.check_data_owner = lambda: "ok"
    smoke.check_shared_quota = lambda: "warn: this user can't read and write day there"
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = smoke.main(["--skip-sign-in", "--skip-pdf"])
        out = buf.getvalue()
        check(code == smoke.EXIT_SHARED == 4 and "smoke: WARN  shared AI folder: this user can't" in out
              and "smoke: WARN (3 of 4 ok, 1 WARN)" in out, "only the shared AI folder short: WARN, exit 4", out)
        smoke.check_database = lambda: "fail: database is locked"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = smoke.main(["--skip-sign-in", "--skip-pdf"])
        check(code == 1 and "smoke: FAIL (2 of 4 ok, 1 WARN)" in buf.getvalue(), "... with a real FAIL too: exit 1",
              buf.getvalue())
    finally:
        for n, f in saved.items():
            setattr(smoke, n, f)


def quota_layout() -> None:
    print("\n6. share() only over a folder laid out as the quota folder (review M3)")
    base = Path(tempfile.mkdtemp(prefix="layout-", dir=_tmp))
    good = base / "ai-shared"
    for folder in storage_owner.QUOTA_FOLDERS:
        (good / folder).mkdir(parents=True)
    tag = "0123456789abcdef"
    for rel in (f"day/v1-{tag}.json", f"window/v1-{tag}.json", f"locks/v1-{tag}.lock", "allowance/days.json",
                "allowance/days.lock", f"day/.v1-{tag}.json.k2j4_x9.tmp", "allowance/.days.json.ab_12cd.tmp"):
        (good / rel).write_text("{}")
    check(storage_owner.quota_layout_problem(str(good)) is None,
          "the folder quota_guard and allowance make (a write in progress too): its layout", "")
    (base / "new").mkdir()
    check(storage_owner.quota_layout_problem(str(base / "new")) is None, "an empty folder (a first start): fine")

    def problem_with(*make) -> str | None:
        d = Path(tempfile.mkdtemp(prefix="bad-", dir=base))
        for folder in storage_owner.QUOTA_FOLDERS:
            (d / folder).mkdir()
        for fn in make:
            fn(d)
        return storage_owner.quota_layout_problem(str(d))

    why = problem_with(lambda d: (d / "notes.txt").write_text("x"))
    check(why and "top" in why and "notes" not in why, "a file at its top: refused (never named)", repr(why))
    why = problem_with(lambda d: (d / "solv").mkdir())
    check(why and "top" in why and "solv" not in why, "an unexpected folder at its top: refused", repr(why))
    why = problem_with(lambda d: (d / "day" / "README.md").write_text("x"))
    check(why and "isn't a quota file" in why and "README" not in why, "an unexpected file in day/: refused",
          repr(why))
    why = problem_with(lambda d: (d / "day" / "sub" / "deeper").mkdir(parents=True))
    check(why is not None, "a folder inside day/ (anything deeper): refused", repr(why))
    if POSIX:
        def exec_file(d):
            f = d / "locks" / f"v1-{tag}.lock"
            f.write_text("")
            os.chmod(f, 0o750)
        why = problem_with(exec_file)
        check(why and "exec" in why, "a quota-named file with an exec bit: refused", repr(why))
    if can_symlink(base):
        why = problem_with(lambda d: os.symlink(base, d / "day" / f"v1-{tag}.json"))
        check(why and "symlink" in why, "a symlink in it: refused", repr(why))

    # A wrong CARLINK_AI_SHARED_DIR (as /opt would be): a script with +x and a folder of another app.
    wrong = base / "opt-like"
    (wrong / "otherapp" / "bin").mkdir(parents=True)
    script = wrong / "otherapp" / "bin" / "run.sh"
    script.write_text("#!/bin/sh\necho made up\n")
    (wrong / "day").mkdir()
    if POSIX:
        os.chmod(script, 0o755)
    entries = [wrong, *wrong.rglob("*")]
    before = {str(q): (os.lstat(q).st_mode, os.lstat(q).st_gid, os.lstat(q).st_uid) for q in entries}
    opened = []
    real_open = storage_owner._open_nofollow

    def spy(*a):
        opened.append(a)
        return real_open(*a)

    storage_owner._open_nofollow = spy
    try:
        t = storage_owner.share("shared AI folder", str(wrong), os.getgid() if POSIX else 10002)
    finally:
        storage_owner._open_nofollow = real_open
    after = {str(q): (os.lstat(q).st_mode, os.lstat(q).st_gid, os.lstat(q).st_uid) for q in entries}
    check(t.skipped and not opened and t.changed == 0 and "LEFT ALONE" in t.line(False)
          and "otherapp" not in t.line(False) and "run.sh" not in t.line(False),
          "a wrong folder (another app's script with +x, its folder): LEFT ALONE -- nothing opened, nothing "
          "changed, nothing named", t.line(False))
    check(after == before and (not POSIX or stat.S_IMODE(os.stat(script).st_mode) == 0o755),
          "... every mode, group and owner as it was (the script keeps its exec bit)", repr((before, after)))


SECTIONS = [owning, sharing, main_cli, smoke_checks, code_check, quota_layout]


def main() -> int:
    for section in SECTIONS:
        try:
            section()
        except Exception as exc:
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
