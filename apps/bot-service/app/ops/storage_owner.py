"""S-M7 (QA-G13-10): the data the api and the bot write, made the carlink
user's, so they can run as it instead of root.

    python -m app.ops.storage_owner            # as root: changes what isn't right yet
    python -m app.ops.storage_owner --check    # any user: counts it, changes nothing

infra/deploy.sh (a deploy, an automatic rollback, and compose.sh's up) runs
it as root in a one-off container of the api's image (the code is the
checkout's, bind-mounted), with the api's own mounts --

    docker compose ... run --rm --no-deps -T --user root api python -m app.ops.storage_owner

-- right before a release whose api and bot run as carlink
(CARLINK_RUN_AS=carlink in the stack's infra/.env) starts, while the old
containers still serve, and once more straight after its up: what a root
api or bot wrote while it was being replaced is the carlink user's too.
Safe to run again and again: only what isn't right yet changes, so a second
run changes nothing ("0 changed"). A release that runs as root (the switch
off, or a rollback to a release from before it) skips it: root reads and
writes the carlink user's files as they are.

What it changes is who owns things and, in the shared AI folder, their
permission bits. Nothing is deleted, moved, opened for writing or rewritten:

  STORAGE_DIR (/app/storage, the bot_data volume: carlink.db and its -wal
  and -shm, incidents/, intake/, ai_derived/, tmp/, the rate-limit window,
  the day memory, backup.sh's .last_backup) and SECRETS_DIR (/app/secrets,
  the ai_secrets volume): everything owned by carlink:carlink
  (10002:10002). Permission bits stay as they are: root's 0644 / 0755 and
  0600 files all open for their owner.

  GEMINI_SHARED_QUOTA_DIR (/app/ai-shared, the host folder both stacks
  share), when it is mounted: the group carlink on everything, folders 2770
  (the setgid bit keeps the group on what is made inside), files 0660,
  nothing for others; the owners stay. So a stack still running as root (the
  switch off, or a rollback) and one running as carlink both read and write
  it -- app/ai/quota_guard.py makes its new files the same way.

Never followed: a symlink (only the link's own owner changes, never its
target's; in the shared folder it is left alone), nor a folder on another
filesystem (a mount inside a volume). Sockets, pipes and devices are left
alone. An entry deleted while it runs (a temp file swept) is skipped.

The code (/app/app: the host checkout's apps/bot-service/app, mounted
read-only) is only looked at: every folder and file must be readable by
all, as git makes them with the usual umask (022 or 002), or the carlink
user can't import the app. Nothing can be changed there from inside (a
read-only mount); an entry that isn't is a failure, so deploy.sh starts
the api and bot as root, as before, and says so.

The host still reads everything as root: infra/backup.sh, the PC copy
(infra/pc-backup/server_part.sh) and deploy.sh's data check use sudo, which
no owner or mode here can stop. SQLite run as root (backup.sh's copy, the
data check) gives a new -wal or -shm the database file's owner by itself.

Before anything changes there, the shared AI folder must look like one
(quota_layout_problem: only day/ window/ locks/ allowance/ and their quota
files, no exec bit, nothing deeper, no symlink). If it doesn't -- a wrong
CARLINK_AI_SHARED_DIR -- nothing there is changed, the line says WARN, and
the exit code is 3: not a failure, so a stack is never sent back to root by
what is in a folder both stacks write.

Everything is reached through its folder's open descriptor (os.fwalk), so
a folder swapped for a symlink while it runs is never gone through.

Exit codes: 0 done -- or, with --check, nothing to change; 1 --check found
something to change; 2 it couldn't (not root, a volume missing, an entry
that couldn't be changed, code the carlink user can't read: each line says
which); 3 done, but the shared AI folder was left alone (above).
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import sys
from dataclasses import dataclass, field

# The image's carlink user (apps/bot-service/Dockerfile: groupadd/useradd
# 10002). Fixed, and the same in both stacks: the shared AI folder is one.
USER_NAME = "carlink"
UID = 10002
GID = 10002
SHARED_DIR_MODE = 0o2770
SHARED_FILE_MODE = 0o660
# Done, but the shared AI folder was left alone: it didn't look like one.
EXIT_LEFT_ALONE = 3


@dataclass
class Tally:
    """One area's count: entries looked at, changed (or, --check, to
    change), left alone (another filesystem, a socket...), and errors."""

    area: str
    path: str
    seen: int = 0
    changed: int = 0
    left: int = 0
    errors: list[str] = field(default_factory=list)
    # Why nothing at all was changed there (share(): not the quota folder).
    skipped: str | None = None

    def line(self, check: bool) -> str:
        verb = "to change" if check else "changed"
        if self.skipped:
            return f"{self.area}: LEFT ALONE, nothing changed there -- {self.skipped}"
        # No path, and no entry's name in an error: the label says which
        # volume (CodeQL: the secrets volume's path is not for a log).
        text = f"{self.area}: {self.seen} entries, {self.changed} {verb}"
        if self.left:
            text += f", {self.left} left alone (another filesystem, a socket or a pipe)"
        if self.errors:
            text += f", {len(self.errors)} FAILED (first: {self.errors[0]})"
        return text


def walk(root: str):
    """(path, lstat) of root and of everything under it -- never through a
    symlink, never into a folder on another filesystem than root's (such a
    folder is yielded with its stat, not entered). Entries gone meanwhile
    are skipped, and so is what's inside a folder this process may not
    list (root lists everything; the smoke, as another user, reports that
    folder itself)."""
    try:
        top = os.lstat(root)
    except FileNotFoundError:
        return
    yield root, top
    if not stat.S_ISDIR(top.st_mode):
        return
    folders = [root]
    while folders:
        here = folders.pop()
        try:
            with os.scandir(here) as it:
                names = [e.path for e in it]
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        for path in sorted(names):
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                continue
            yield path, st
            if stat.S_ISDIR(st.st_mode) and st.st_dev == top.st_dev:
                folders.append(path)


def _why(exc: OSError) -> str:
    """An error line's text: what went wrong, never which entry (a case's or
    a photo's name may carry a plate; the secrets volume's names stay out of
    logs). `--check` and `ls -lnR` as root find it."""
    return exc.strerror or type(exc).__name__


def _kind_ok(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)


def _entry_stat(path: str, at: tuple[int, str] | None) -> os.stat_result:
    """An entry's own stat (never through a symlink): from its folder's
    descriptor when there is one."""
    if at is not None:
        return os.stat(at[1], dir_fd=at[0], follow_symlinks=False)
    return os.lstat(path)


def _entries(root: str):
    """(path, stat, at) of root and of everything under it, as walk() --
    never through a symlink, never into another filesystem -- but on Linux
    by os.fwalk: each entry is reached through its folder's open descriptor
    (at = (dir_fd, name)), so a folder swapped for a symlink while this runs
    is never gone through (review L1). at is None for root itself, and
    everywhere without fwalk (Windows: the tests only)."""
    try:
        top = _entry_stat(root, None)
    except FileNotFoundError:
        return
    yield root, top, None
    if not stat.S_ISDIR(top.st_mode):
        return
    if hasattr(os, "fwalk"):
        for dirpath, dirnames, filenames, dirfd in os.fwalk(root, follow_symlinks=False):
            enter = []
            for name in sorted(dirnames) + sorted(filenames):
                path = os.path.join(dirpath, name)
                try:
                    st = _entry_stat(path, (dirfd, name))
                except FileNotFoundError:
                    continue
                yield path, st, (dirfd, name)
                if stat.S_ISDIR(st.st_mode) and st.st_dev == top.st_dev:
                    enter.append(name)
            dirnames[:] = [d for d in dirnames if d in enter]
        return
    folders = [root]
    while folders:
        here = folders.pop()
        try:
            with os.scandir(here) as it:
                names = sorted(e.path for e in it)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        for path in names:
            try:
                st = _entry_stat(path, None)
            except FileNotFoundError:
                continue
            yield path, st, None
            if stat.S_ISDIR(st.st_mode) and st.st_dev == top.st_dev:
                folders.append(path)


def _chown(path: str, at: tuple[int, str] | None, uid: int, gid: int) -> None:
    """lchown, through the entry's folder descriptor when there is one."""
    if at is not None:
        os.chown(at[1], uid, gid, dir_fd=at[0], follow_symlinks=False)
    else:
        os.chown(path, uid, gid, follow_symlinks=False)


def own(area: str, root: str, uid: int = UID, gid: int = GID, *, check: bool = False) -> Tally:
    """Everything under root owned by uid:gid (lchown; modes unchanged)."""
    tally = Tally(area, root)
    try:
        top_dev = os.lstat(root).st_dev
    except FileNotFoundError:
        tally.errors.append("not there")
        return tally
    for path, st, at in _entries(root):
        tally.seen += 1
        if st.st_dev != top_dev or not _kind_ok(st):
            tally.left += 1
            continue
        if (st.st_uid, st.st_gid) == (uid, gid):
            continue
        tally.changed += 1
        if check:
            continue
        try:
            _chown(path, at, uid, gid)
        except FileNotFoundError:
            tally.changed -= 1
        except OSError as exc:
            tally.errors.append(_why(exc))
    return tally


def _open_nofollow(path: str, at: tuple[int, str] | None, is_dir: bool) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if is_dir:
        flags |= getattr(os, "O_DIRECTORY", 0)
    if at is not None:
        return os.open(at[1], flags, dir_fd=at[0])
    return os.open(path, flags)


# What app/ai/quota_guard.py and app/ai/allowance.py keep in the shared AI
# folder, and nothing else: <tag> is a hex keyed hash, <x> mkstemp's letters.
#   day/v1-<tag>.json  window/v1-<tag>.json  locks/v1-<tag>.lock
#   allowance/days.json  allowance/days.lock  and .<file>.<x>.tmp (a write
#   in progress) in any of them
QUOTA_FOLDERS = ("day", "window", "locks", "allowance")
QUOTA_FILE = re.compile(r"v[0-9]+-[0-9a-f]+\.(?:json|lock)|days\.(?:json|lock)"
                        r"|\.(?:v[0-9]+-[0-9a-f]+\.json|days\.json)\.[A-Za-z0-9_]+\.tmp", re.ASCII)


def quota_layout_problem(root: str) -> str | None:
    """Why root doesn't look like the shared AI quota folder -- so share()
    changes nothing there (review M3: a wrong CARLINK_AI_SHARED_DIR, e.g.
    /opt, would otherwise lose every exec bit under it) -- or None. Only
    QUOTA_FOLDERS at its top, only QUOTA_FILE files in them, no exec bit on
    a file, nothing deeper, no symlink, nothing but folders and regular
    files. Never names an entry (a wrong folder may hold anyone's names)."""
    for path, st in walk(root):
        rel = os.path.relpath(path, root).replace(os.sep, "/")
        if rel == ".":
            if not stat.S_ISDIR(st.st_mode):
                return "it is not a folder"
            continue
        parts = rel.split("/")
        if stat.S_ISLNK(st.st_mode):
            return "it holds a symlink"
        if len(parts) == 1:
            if not stat.S_ISDIR(st.st_mode) or parts[0] not in QUOTA_FOLDERS:
                return f"something at its top that isn't one of {', '.join(f + '/' for f in QUOTA_FOLDERS)}"
        elif len(parts) == 2:
            if not stat.S_ISREG(st.st_mode) or not QUOTA_FILE.fullmatch(parts[1]):
                # A fixed text (CodeQL: nothing taken from a path reaches a log line).
                return "something in one of its folders that isn't a quota file"
            if st.st_mode & 0o111:
                return "a file with an exec bit"
        else:
            return "something deeper than <folder>/<file>"
    return None


def share(area: str, root: str, gid: int = GID, *, check: bool = False) -> Tally:
    """The shared AI folder: group gid on every folder and regular file,
    folders SHARED_DIR_MODE, files SHARED_FILE_MODE; owners unchanged.
    Changed through a descriptor opened without following links, and only
    when it is still the entry that was looked at."""
    tally = Tally(area, root)
    try:
        top_dev = os.lstat(root).st_dev
    except FileNotFoundError:
        tally.errors.append("not there")
        return tally
    tally.skipped = quota_layout_problem(root)
    if tally.skipped:
        return tally
    for path, st, at in _entries(root):
        tally.seen += 1
        is_dir = stat.S_ISDIR(st.st_mode)
        if st.st_dev != top_dev or not (is_dir or stat.S_ISREG(st.st_mode)):
            tally.left += 1
            continue
        want = SHARED_DIR_MODE if is_dir else SHARED_FILE_MODE
        if st.st_gid == gid and stat.S_IMODE(st.st_mode) == want:
            continue
        tally.changed += 1
        if check:
            continue
        try:
            fd = _open_nofollow(path, at, is_dir)
        except FileNotFoundError:
            tally.changed -= 1
            continue
        except OSError as exc:
            tally.errors.append(_why(exc))
            continue
        try:
            now = os.fstat(fd)
            if (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino):
                tally.changed -= 1  # swapped meanwhile: the next run looks again
                continue
            if now.st_gid != gid:
                # Before the mode: a chown by root clears the setgid bit.
                os.fchown(fd, -1, gid)
            os.fchmod(fd, want)
        except OSError as exc:
            tally.errors.append(_why(exc))
        finally:
            os.close(fd)
    return tally


def readable(area: str, root: str) -> Tally:
    """The code mount, only looked at: every folder readable and enterable
    by all (o+rx), every regular file readable by all (o+r) -- else the
    carlink user can't import it. Each entry that isn't is an error (named
    by its path under root: code, never data)."""
    tally = Tally(area, root)
    try:
        top_dev = os.lstat(root).st_dev
    except FileNotFoundError:
        tally.errors.append("not there")
        return tally
    for path, st in walk(root):
        tally.seen += 1
        is_dir = stat.S_ISDIR(st.st_mode)
        if st.st_dev != top_dev or not (is_dir or stat.S_ISREG(st.st_mode)):
            tally.left += 1
            continue
        need = (stat.S_IROTH | stat.S_IXOTH) if is_dir else stat.S_IROTH
        if st.st_mode & need != need:
            tally.errors.append(f"{os.path.relpath(path, root)}: not readable by all "
                                f"({oct(stat.S_IMODE(st.st_mode))})")
    return tally


# The app's own package folder: /app/app in the containers (the bind mount).
CODE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def areas(storage: str | None, secrets: str | None, shared: str | None) -> list[tuple[str, str, str]]:
    """[(kind, label, path)]: the two volumes (always), the shared folder
    when it is set AND there (production without it has none)."""
    out = [("own", "storage", storage or ""), ("own", "secrets", secrets or "")]
    if shared and os.path.isdir(shared):
        out.append(("share", "shared AI folder", shared))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.ops.storage_owner", description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="count what would change; change nothing")
    ap.add_argument("--storage", default=os.environ.get("STORAGE_DIR"), help="default: $STORAGE_DIR")
    ap.add_argument("--secrets", default=os.environ.get("SECRETS_DIR"), help="default: $SECRETS_DIR")
    ap.add_argument("--shared", default=os.environ.get("GEMINI_SHARED_QUOTA_DIR"),
                    help="default: $GEMINI_SHARED_QUOTA_DIR (skipped when not mounted)")
    ap.add_argument("--code", default=CODE_DIR, help="the app's code, only looked at (default: this package's)")
    args = ap.parse_args(argv)
    if not hasattr(os, "geteuid") or not hasattr(os, "fchown"):
        print("storage-owner: FAIL  only on Linux (the containers)")
        return 2
    if not args.check and os.geteuid() != 0:
        print("storage-owner: FAIL  run as root (deploy.sh: docker compose run --user root api ...), "
              "or --check to only count")
        return 2
    failed = pending = 0
    left_alone = False
    for kind, label, path in areas(args.storage, args.secrets, args.shared):
        if not path or not os.path.isdir(path):
            print(f"storage-owner: FAIL  {label}: no such folder (not mounted, or its setting is empty)")
            failed += 1
            continue
        tally = (own(label, path, check=args.check) if kind == "own"
                 else share(label, path, check=args.check))
        if tally.skipped:
            # Not a failure of the step (review M3): a stack running as
            # carlink must not be sent back to root by what is in a folder
            # both stacks write -- the api and bot start as carlink, and the
            # smoke's shared-folder check says what they can't use.
            print(f"storage-owner: WARN  {tally.line(args.check)} (look at what CARLINK_AI_SHARED_DIR "
                  "mounts, on the server, as root)")
            left_alone = True
            continue
        print(f"storage-owner: {'FAIL ' if tally.errors else 'ok   '} {tally.line(args.check)}")
        failed += 1 if tally.errors else 0
        pending += tally.changed
    if args.shared and not os.path.isdir(args.shared):
        print("storage-owner: ok    shared AI folder: not mounted here (skipped)")
    code = readable("code (read-only)", args.code)
    if code.errors:
        print(f"storage-owner: FAIL  code {args.code}: {len(code.errors)} of {code.seen} entries not readable "
              f"by the carlink user (first: {code.errors[0]}) -- the checkout's files must be readable by all "
              "(git with umask 022 or 002; on the host: chmod -R a+rX <checkout>/apps/bot-service/app)")
        failed += 1
    else:
        print(f"storage-owner: ok    code {args.code}: {code.seen} entries, all readable by the carlink user")
    if failed:
        print(f"storage-owner: FAIL ({failed} area(s) above)")
        return 2
    if args.check:
        print(f"storage-owner: {pending} to change" if pending else "storage-owner: nothing to change")
        return 1 if pending else (EXIT_LEFT_ALONE if left_alone else 0)
    print(f"storage-owner: done, the carlink user's ({UID}:{GID}); {pending} changed"
          + ("; the shared AI folder LEFT ALONE (above)" if left_alone else ""))
    return EXIT_LEFT_ALONE if left_alone else 0


if __name__ == "__main__":
    sys.exit(main())
