"""The shared quota guard: production and staging on ONE Gemini key.

Why (plans/2026-11-22-enhance-staging, R-batching.md 3d "B1")
--------------------------------------------------------------
The owner chose one free key for both stacks. Google's limits are per Google
Cloud project, not per key: one daily allowance per model (about 500 a day
on each light model) and one per-minute window, shared. But each stack kept
its rate-limit window (ai/rate_limit.py) and its "day used up" memory
(ai/allowance.py) in its OWN storage volume, so neither saw the other: two
12-a-minute windows add up to 24 on one project, and a staging benchmark
could eat production's day.

So, when settings.gemini_shared_quota_dir names a folder that is there (the
host folder infra/docker-compose.ai-shared.yml mounts into production's api
and bot and staging's api), every Gemini request of every stack goes
through ONE set of files in it, per key (named by a hash of the key, never
the key):

    window/<tag>.json   the last 60 s of requests, each tagged with its lane
    day/<tag>.json      today's requests per model per lane (Pacific day)
    locks/<tag>.lock    flock, so processes in different containers on the
                        host take turns (same kernel, same host folder)
    allowance/days.json ai/allowance.py's "day used up" memory, moved here

Lanes (settings.gemini_quota_lane):

    prod      up to gemini_max_requests_per_minute -- and never more than
              gemini_quota_prod_per_minute -- (12) of its OWN requests in
              any 60 s, spaced gemini_min_call_interval_seconds apart; never
              waits for staging. Its base pipeline is never cut.
    staging   a slot only while the window, WITH its slot, holds at most
              gemini_staging_window_share (6) requests of both lanes, and at
              most staging_minute_cap() (2) of its own; and nothing
              more until the next reset (midnight Pacific) once
                - staging has sent gemini_staging_day_max (300) today, or
                - production has sent gemini_staging_prod_busy (400) today, or
                - the model has fewer than gemini_staging_model_reserve (300)
                  of its day left -- a model with no known daily limit
                  (gemini_quota_day_limits, or Google's own "limit: N") is
                  never used by staging.
              Without the shared folder staging sends nothing at all: it
              could not see production's use.

Every request sent is counted, a 503 "busy" or a 429 included (whether
Google counts those toward the day is unknown; counting them is the safe
side), retries too: call_structured takes a slot for its retry of a busy
model in shared mode (rate_limit.acquire_retry).

Without the folder (gemini_shared_quota_dir blank, the default, or not
mounted yet) and in the production lane, nothing here runs: the old
per-volume files, waits and requests, exactly as before.

A refusal is a LaneRefused, an allowance.DaySpent: call_structured skips the
model with nothing sent, as it skips a model whose free day is used up, and
a call whose every model was skipped ends in allowance.DayUsedUp.

Production's "extras" tiers (extras_tier) are for later features that spend
spare calls (E8 voting, E9a a third link-check area, ...): RICH when the
tier model (gemini_quota_tier_model) has more than half its day left,
NORMAL 25-50%, LEAN under 25%. Nothing calls it yet.

Nothing here may break production's AI: a corrupt file is a fresh one
(logged), a lock that can't be taken is skipped (logged), as rate_limit.py
does. A file this process may not read at all (another user's, S-M7) is
never a fresh one: that call doesn't use the folder (production its own
window, staging refused), so the other stack's counts are never written over.
"""
# Before Python 3.13 (the api image ran 3.11 until Dec 2026) threading.Lock is
# a factory function, so `threading.Lock | None` in a signature fails at
# import without this. Kept: the module still imports on an older Python.
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.ai import allowance
from app.config import day_limits, settings

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60.0
# A stamp further ahead than this is a clock that went back: dropped.
FUTURE_SLACK_SECONDS = 5.0
LANES = ("prod", "staging")
TIERS = ("RICH", "NORMAL", "LEAN")
# The count of a request whose model the caller didn't say.
UNKNOWN_MODEL = "(model not given)"
# The shared files' format version, in their names (review L11): a staged
# change to the format uses new names instead of rewriting production's.
FILE_VERSION = "v1"

# The window's clock: wall time, the same in every container on the host
# (unlike time.monotonic across a reboot). Tests move it; and the sleep.
_now = time.time
_sleep = time.sleep

# Same-process threads; flock covers process to process.
_local_lock = threading.Lock()
_warned: set[str] = set()


class LaneRefused(allowance.DaySpent):
    """The staging lane may not send this request: its share of the shared
    key is used up for today, or there is no shared folder to see
    production's use in. Nothing was sent. A DaySpent, so call_structured
    treats it as the model's free day used up: skipped, on to the next.

    day: whether Google's daily reset ends the stop -- staging's day cap,
    production's day, a model's day reserve (staging_refusal says, where
    the refusal is made). False, the default, for the stack's set-up, which
    no reset ends: no shared folder, the folder failing (rate_limit.
    _guarded), no per-minute share, a model with no known daily limit.
    day_stopped and lane_stop both read it (review R2-3 of #155: they
    matched staging_stop's English apart, and a reworded reason would have
    moved one of them silently)."""

    def __init__(self, model: str | None, why: str, *, day: bool = False):
        Exception.__init__(
            self, f"{model or 'Gemini'}: the staging lane may not send now ({why}); no request sent"
        )
        self.model = model
        self.why = why
        self.day = day


def day_stopped(exc: BaseException | None) -> bool:
    """Whether a failed call ended because the day's allowance is used up,
    as the reset ends it (allowance.day_spent_error) -- an expected stop,
    logged as a WARNING. Not a staging lane refused for its set-up
    (LaneRefused.day False): staging can then send nothing at all, which
    stays an ERROR for a person to look into (review R2 of #155)."""
    if not allowance.day_spent_error(exc):
        return False
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, LaneRefused) and not exc.day:
            return False
        exc, seen = exc.__cause__, seen + 1
    return True


class SlotDeadline(Exception):
    """No rate-limit slot could be had before the caller's deadline (a
    time.monotonic() value): nothing was taken, counted or sent. Raised
    before a wait that would end past it (rate_limit.acquire, this
    module's acquire)."""


# The deadline of the slot this thread is asking for (slot_deadline sets
# it around a call); None = wait as long as it takes, as always.
_deadline = threading.local()


@contextmanager
def slot_deadline(deadline: float | None) -> Iterator[None]:
    """Within this block, a slot this thread asks for gives up (SlotDeadline)
    rather than wait past `deadline` (time.monotonic()). None: no limit --
    today's behaviour. A context rather than an argument, so callers whose
    acquire is replaced in tests (one-argument stand-ins) need no change."""
    previous = getattr(_deadline, "value", None)
    _deadline.value = deadline
    try:
        yield
    finally:
        _deadline.value = previous


def current_deadline(explicit: float | None = None) -> float | None:
    return explicit if explicit is not None else getattr(_deadline, "value", None)


def check_deadline(deadline: float | None, wait: float) -> None:
    """SlotDeadline when a wait of `wait` seconds from now would end at or
    past the deadline (or it has passed already)."""
    if deadline is not None and time.monotonic() + max(0.0, wait) >= deadline:
        raise SlotDeadline(f"no rate-limit slot within the time left (a {wait:.1f}s wait)")


# ------------------------------------------------------------ the mode


def lane() -> str:
    return settings.gemini_quota_lane


def shared_dir() -> Path | None:
    """The shared folder when it is set AND there (mounted, writable); else
    None -- this stack's own files, as before."""
    raw = (settings.gemini_shared_quota_dir or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if path.is_dir() and os.access(path, os.W_OK | os.X_OK):
        return path
    _warn_once(raw, "Shared AI quota folder %s is not there or not writable: this stack uses its own window "
                    "and day memory (the staging lane sends nothing)", raw)
    return None


def mode() -> str:
    """"shared" (the folder is there), "local" (production lane without
    it: the old per-volume files, exactly as before) or "refuse" (staging
    lane without it: nothing is sent)."""
    if shared_dir() is not None:
        return "shared"
    return "refuse" if lane() == "staging" else "local"


# The label of the keyed hash that names a key's files. Not a secret: it
# only keeps a file name from being a plain hash of an API key.
FILE_TAG_LABEL = b"carlink-quota-file"


def key_tag(api_key: str | None) -> str:
    """What a key's files are named after, here and in rate_limit.py: an
    HMAC of the key under a fixed label, truncated -- a file name, never the
    key nor a plain hash of it (and not a password hash: nothing is ever
    checked against it)."""
    return hmac.new(FILE_TAG_LABEL, (api_key or "env-default").encode(), hashlib.sha256).hexdigest()[:16]


def _warn_once(key: str, message: str, *args) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message, *args)


# ------------------------------------------------------------ the files


# The shared folder is written by BOTH stacks, and staging runs code under
# test as root: production treats what it finds there as untrusted (review
# M2). So: no symlink is ever followed -- a sub-folder that isn't a real
# folder is refused, files are opened with O_NOFOLLOW and must be regular
# files, and new contents go to a random temp name (mkstemp, O_EXCL) that
# os.replace swaps in (a rename replaces a symlink, never writes through it).
# And no lock is waited for long (review M1): a lock staging holds and
# doesn't let go of (a frozen or stopped process, a staged change to this
# code) would otherwise stall every production AI call. After
# LOCK_TIMEOUT_SECONDS the caller gets SharedUnavailable: production then
# uses its own window (rate_limit._guarded), staging is refused.

# How long a lock in the shared folder is waited for, at most.
LOCK_TIMEOUT_SECONDS = 2.0
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

# S-M7 (QA-G13-10): the two stacks may run as different users -- root, or
# the image's carlink user (CARLINK_RUN_AS) -- while one is switched over or
# rolled back. So what is made here is the GROUP's too: folders 2770 (the
# setgid bit keeps the folder's group on everything made inside), files
# 0660, nothing for others. app/ops/storage_owner.py gives the folder the
# carlink group, once, as root; from then on root's files (group carlink)
# and carlink's both open for either stack. A file this process may not read
# (another user's 0600 file, from a release before this) is SharedUnreadable
# -- never taken for a fresh one, which would wipe the other stack's counts
# when written back -- so production uses its own window and staging is
# refused, as for any other failure of the folder.
SHARED_DIR_MODE = 0o2770
SHARED_FILE_MODE = 0o660


class SharedUnavailable(OSError):
    """The shared folder can't be used safely right now: a lock not had in
    LOCK_TIMEOUT_SECONDS, or something there that isn't a real folder or
    file (a symlink)."""


class SharedUnreadable(SharedUnavailable):
    """A file in the shared folder this process may not open (another user's,
    made by a release from before S-M7): its counts are unknown, so nothing
    may be written over it."""


def _share(fd: int) -> None:
    """The group's too (SHARED_DIR_MODE / SHARED_FILE_MODE) when this process
    may change it (it owns the entry, or is root); best effort. By fd, so a
    symlink swapped in meanwhile is never followed. Not on Windows (no such
    modes there; Python 3.13 has os.fchmod there, but no owners)."""
    if os.name != "posix":
        return
    try:
        st = os.fstat(fd)
        want = SHARED_DIR_MODE if stat.S_ISDIR(st.st_mode) else SHARED_FILE_MODE
        euid = os.geteuid()
        if stat.S_IMODE(st.st_mode) != want and euid in (0, st.st_uid):
            os.fchmod(fd, want)
    except OSError:
        pass


def safe_dir(root: Path, name: str) -> Path:
    """root/name, made (2770, the group's too) when missing;
    SharedUnavailable when it is anything but a real folder (a symlink to
    elsewhere, a file)."""
    d = root / name
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        try:
            os.mkdir(d, 0o770)
            made = True
        except FileExistsError:
            made = False
        if made and hasattr(os, "O_DIRECTORY"):
            try:
                fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
            except OSError:
                pass
            else:
                try:
                    _share(fd)
                finally:
                    os.close(fd)
        st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise SharedUnavailable(f"{d.name} in the shared quota folder is not a real folder")
    return d


def _open_regular(path: Path, flags: int, mode: int = SHARED_FILE_MODE) -> int:
    """An fd on a REGULAR file at path, never through a symlink."""
    fd = os.open(path, flags | _NOFOLLOW, mode)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SharedUnavailable(f"{path.name} in the shared quota folder is not a regular file")
    except BaseException:
        os.close(fd)
        raise
    return fd


def safe_read_text(path: Path) -> str | None:
    """The file's text; None when it isn't there. SharedUnavailable for a
    symlink or anything but a regular file; SharedUnreadable for a file this
    process may not open."""
    try:
        fd = _open_regular(path, os.O_RDONLY)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if isinstance(exc, SharedUnavailable):
            raise
        if os.path.islink(path):
            raise SharedUnavailable(f"{path.name} in the shared quota folder is a symlink") from None
        if isinstance(exc, PermissionError):
            raise SharedUnreadable(f"{path.name} in the shared quota folder can't be read by this user") from None
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as f:
        return f.read()


def safe_write_text(path: Path, text: str) -> None:
    """Replaces path's contents atomically: a random temp file in the same
    folder (O_EXCL), then os.replace -- which swaps the name, so a symlink
    planted at path is replaced, never written through. The new file is the
    group's too (0660)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        _share(fd)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@contextmanager
def held(lock_path: Path, local_lock: threading.Lock | None = None) -> Iterator[None]:
    """lock_path's lock (a regular file, never a symlink), held for the
    block; SharedUnavailable when it can't be had within
    LOCK_TIMEOUT_SECONDS. With this process's other threads serialized by
    local_lock (this module's by default; bounded the same way)."""
    local_lock = local_lock or _local_lock
    if not local_lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
        raise SharedUnavailable("the shared quota lock is busy in this process")
    try:
        try:
            fd = _open_regular(lock_path, os.O_RDWR | os.O_CREAT)
        except PermissionError:
            # Another user's lock file, made 0600 before S-M7.
            raise SharedUnreadable(f"{lock_path.name} in the shared quota folder can't be opened by this user") from None
        _share(fd)
        handle = os.fdopen(fd, "r+b")
        try:
            locked = _lock(handle)
            try:
                yield
            finally:
                if locked:
                    _unlock(handle)
        finally:
            handle.close()
    finally:
        local_lock.release()


@contextmanager
def _locked(root: Path, tag: str) -> Iterator[None]:
    """One key's window and day files, held exclusively (held): this
    process's threads and every process on the host (any container), by a
    lock on locks/<v>-<tag>.lock. Not the data files themselves: os.replace
    swaps them."""
    with held(safe_dir(root, "locks") / f"{FILE_VERSION}-{tag}.lock"):
        yield


def _lock(handle) -> bool:
    """An exclusive lock on the open file, tried without blocking until
    LOCK_TIMEOUT_SECONDS: True when had; SharedUnavailable when not."""
    give_up = time.monotonic() + LOCK_TIMEOUT_SECONDS
    try:
        import fcntl
    except ImportError:
        fcntl = None
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                # Windows (tests and local runs only; the server is Linux).
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except (BlockingIOError, PermissionError, OSError) as exc:
            if fcntl is not None and not isinstance(exc, (BlockingIOError, PermissionError)):
                raise SharedUnavailable(f"couldn't lock ({type(exc).__name__})") from None
            if time.monotonic() >= give_up:
                raise SharedUnavailable(f"the shared quota lock wasn't free within {LOCK_TIMEOUT_SECONDS:.0f}s") from None
            time.sleep(0.01)


def _unlock(handle) -> None:
    try:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return
    except ImportError:
        pass
    except OSError:
        return
    try:
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except (ImportError, OSError):
        pass


def _read_json(path: Path):
    try:
        raw = (safe_read_text(path) or "").strip()
        return json.loads(raw) if raw else None
    except SharedUnreadable:
        # S-M7: another user's file -- its counts are real, just not ours to
        # read. Never "afresh": the write that follows would wipe them.
        raise
    except SharedUnavailable:
        # A symlink planted in the folder: never followed; the write that
        # follows replaces it with a real file.
        logger.warning("Shared AI quota file %s is not a regular file; starting it afresh", path.name)
        return None
    except Exception:
        # Losing it costs at worst one over-permissive minute or day count.
        logger.warning("Shared AI quota file %s unreadable; starting it afresh", path.name)
        return None


def _write_json(path: Path, data) -> None:
    safe_write_text(path, json.dumps(data, separators=(",", ":")))


def _read_window(path: Path, now: float) -> list[list]:
    """[[stamp, lane], ...] of the last WINDOW_SECONDS."""
    data = _read_json(path)
    stamps = data.get("stamps") if isinstance(data, dict) else None
    out = []
    for item in stamps or []:
        if (isinstance(item, list) and len(item) == 2 and isinstance(item[0], (int, float))
                and not isinstance(item[0], bool) and item[1] in LANES
                and now - WINDOW_SECONDS < item[0] <= now + FUTURE_SLACK_SECONDS):
            out.append([float(item[0]), item[1]])
    return out


def today() -> str:
    """Google's current day (the Pacific date since the last midnight
    there), e.g. "2026-11-22": what the day counts are kept under."""
    return allowance.day_started().astimezone(allowance.RESET_ZONE).date().isoformat()


def _read_day(path: Path) -> dict:
    """{"day": today(), "counts": {model: {lane: n}}}; a file from an
    earlier day reads as a fresh one (the reset)."""
    day = today()
    data = _read_json(path)
    counts: dict[str, dict[str, int]] = {}
    if isinstance(data, dict) and data.get("day") == day and isinstance(data.get("counts"), dict):
        for model, lanes in data["counts"].items():
            if isinstance(lanes, dict):
                kept = {ln: n for ln, n in lanes.items()
                        if ln in LANES and isinstance(n, int) and not isinstance(n, bool) and n >= 0}
                if kept:
                    counts[str(model)] = kept
    return {"day": day, "counts": counts}


def _totals(counts: dict) -> dict[str, int]:
    return {ln: sum(lanes.get(ln, 0) for lanes in counts.values()) for ln in LANES}


# ------------------------------------------------------------ the rules


def model_limit(model: str | None, fingerprint: str | None = None) -> int | None:
    """Requests a day the model allows on this key: what Google itself said
    in a 429 (allowance.limit), else gemini_quota_day_limits; None when
    unknown."""
    if not model:
        return None
    if fingerprint:
        stated = allowance.limit(fingerprint, model)
        if stated is not None:
            return stated
    return day_limits(settings.gemini_quota_day_limits).get(model)


def prod_minute_cap() -> int:
    """The production lane's own requests in any 60 s."""
    return max(1, min(settings.gemini_max_requests_per_minute, settings.gemini_quota_prod_per_minute))


def staging_minute_cap() -> int:
    """The staging lane's own requests in any 60 s (review M6): its setting,
    the stack's pace, and what the minute budget leaves when production uses
    its whole cap. Why the two lanes together never exceed the budget in any
    60 s: before taking a slot at time t, each lane counts its own stamps in
    (t - 60, t] and takes one only while that count is below its cap, so no
    60-s interval holds more than prod_minute_cap() production requests
    (the interval's last production stamp saw all the others in its own
    window) nor more than this many of staging's -- and the sum of the two
    caps is at most gemini_quota_minute_budget. 0 = staging sends nothing."""
    room = settings.gemini_quota_minute_budget - prod_minute_cap()
    return max(0, min(settings.gemini_max_requests_per_minute, settings.gemini_staging_max_per_minute, room))


def staging_refusal(counts: dict, model: str | None, limit: int | None) -> tuple[str, bool] | None:
    """(why, day) when the staging lane may not send a request to `model`
    today, given today's counts; None when it may. day: whether Google's
    daily reset ends it (LaneRefused.day) -- the lane's day cap,
    production's day, the model's reserve; not the per-minute share or a
    model with no known daily limit (the stack's set-up)."""
    totals = _totals(counts)
    if totals["staging"] >= settings.gemini_staging_day_max:
        return (f"staging has sent {totals['staging']} requests today, its cap is {settings.gemini_staging_day_max}",
                True)
    if totals["prod"] >= settings.gemini_staging_prod_busy:
        return (f"production has sent {totals['prod']} requests today; staging stops at "
                f"{settings.gemini_staging_prod_busy}", True)
    if staging_minute_cap() <= 0 or settings.gemini_staging_window_share <= 0:
        return "staging's share of the per-minute window is 0 (gemini_quota_minute_budget leaves no room)", False
    if model:
        if limit is None:
            return f"no known daily limit for {model} (gemini_quota_day_limits): it stays production's", False
        used = sum((counts.get(model) or {}).values())
        left = limit - used
        if left < settings.gemini_staging_model_reserve:
            return (f"{model} has {max(0, left)} of {limit} left today; production keeps "
                    f"{settings.gemini_staging_model_reserve}", True)
    return None


def staging_stop(counts: dict, model: str | None, limit: int | None) -> str | None:
    """Why the staging lane may not send a request to `model` today, given
    today's counts (staging_refusal's why); None when it may."""
    refusal = staging_refusal(counts, model, limit)
    return refusal[0] if refusal else None


def _slot_wait(stamps: list[list], me: str, now: float, *, spacing: bool = True) -> float:
    """Seconds until `me` may take a slot in this window; 0 = now."""
    gap = max(0.0, settings.gemini_min_call_interval_seconds) if spacing else 0.0
    if me == "prod":
        mine = sorted(t for t, ln in stamps if ln == "prod")
        limit = prod_minute_cap()
        if len(mine) >= limit:
            return max(0.05, WINDOW_SECONDS - (now - mine[len(mine) - limit]))
        if mine and gap > 0:
            return max(0.0, gap - (now - mine[-1]))
        return 0.0
    every = sorted(t for t, _ in stamps)
    mine = sorted(t for t, ln in stamps if ln == "staging")
    own_limit = max(1, staging_minute_cap())
    share = max(1, settings.gemini_staging_window_share)
    waits = [0.0]
    if len(mine) >= own_limit:
        waits.append(max(0.05, WINDOW_SECONDS - (now - mine[len(mine) - own_limit])))
    if len(every) + 1 > share:
        # The oldest requests that must age out first for this one to fit.
        waits.append(max(0.05, WINDOW_SECONDS - (now - every[len(every) - share])))
    if every and gap > 0:
        waits.append(max(0.0, gap - (now - every[-1])))
    return max(waits)


# ------------------------------------------------------------ taking a slot


def acquire(api_key: str | None = None, *, model: str | None = None, fingerprint: str | None = None,
            deadline: float | None = None) -> float:
    """Claims one slot in the shared window for one request about to be
    sent, and counts it for today (model, lane). Waits when the lane's
    share of the window is full (the file lock released while it sleeps).
    Returns the seconds waited. Raises LaneRefused for the staging lane
    when it may not send at all (staging_stop, or no shared folder), and
    SlotDeadline -- nothing taken or counted -- when the slot would come
    only at or after `deadline` (time.monotonic(); else the slot_deadline
    context's; None = no limit)."""
    deadline = current_deadline(deadline)
    me = lane()
    root = shared_dir()
    if root is None:
        if me == "staging":
            raise LaneRefused(model, "no shared quota folder, so staging can't see production's use of the key")
        raise RuntimeError("quota_guard.acquire without the shared folder: use rate_limit.acquire")
    tag = key_tag(api_key)
    window_path = safe_dir(root, "window") / f"{FILE_VERSION}-{tag}.json"
    day_path = safe_dir(root, "day") / f"{FILE_VERSION}-{tag}.json"
    limit = model_limit(model, fingerprint) if me == "staging" else None
    waited = 0.0
    while True:
        now = _now()
        with _locked(root, tag):
            stamps = _read_window(window_path, now)
            day = _read_day(day_path)
            if me == "staging":
                refusal = staging_refusal(day["counts"], model, limit)
                if refusal:
                    why, day_stop = refusal
                    raise LaneRefused(model, why, day=day_stop)
            sleep_for = _slot_wait(stamps, me, now)
            check_deadline(deadline, max(0.0, sleep_for))
            if sleep_for <= 0:
                stamps.append([now, me])
                counts = day["counts"].setdefault(model or UNKNOWN_MODEL, {})
                counts[me] = counts.get(me, 0) + 1
                _write_json(window_path, {"stamps": stamps})
                _write_json(day_path, day)
                return waited
        logger.info("Gemini rate limit (%s lane, shared window): waiting %.1fs for a slot", me, sleep_for)
        _sleep(sleep_for)
        waited += sleep_for


def estimate_wait(api_key: str | None = None) -> float:
    """Seconds this lane's next request would wait for the window now (the
    per-minute share only, as rate_limit.estimate_wait), without taking a
    slot. 0 without the shared folder."""
    root = shared_dir()
    if root is None:
        return 0.0
    now = _now()
    tag = key_tag(api_key)
    with _locked(root, tag):
        stamps = _read_window(safe_dir(root, "window") / f"{FILE_VERSION}-{tag}.json", now)
    return _slot_wait(stamps, lane(), now, spacing=False)


# ------------------------------------------------------------ reading it


def day_counts(api_key: str | None = None) -> dict[str, dict[str, int]]:
    """Today's requests on this key, {model: {lane: n}}; {} without the
    shared folder (nothing is counted then)."""
    root = shared_dir()
    if root is None:
        return {}
    return _read_day(safe_dir(root, "day") / f"{FILE_VERSION}-{key_tag(api_key)}.json")["counts"]


def lane_stop(api_key: str | None = None, model: str | None = None, fingerprint: str | None = None) -> str | None:
    """Why acquire() would refuse a request to `model` now for today's
    counts -- staging's day cap, production's day, the model's reserve:
    stops the day's reset ends -- read without taking a slot or counting
    anything; None when it wouldn't, and for the set-up stops no reset ends
    (no shared folder, no per-minute share, no known daily limit: review L5
    of PR #151). The production lane never is. For a word before anything
    is sent (the Telegram bot's "today's AI allowance is used up" when a
    report's photos arrive, QA-G3-3). Never raises: when it can't tell,
    None."""
    if lane() != "staging":
        return None
    try:
        if shared_dir() is None:
            return None
        # The refusal acquire() would raise, with its kind (staging_refusal,
        # in acquire's order: a used-up staging day is said even for a model
        # with no known limit, review R2-L3) -- the same field day_stopped
        # reads (review R2-3 of #155).
        refusal = staging_refusal(day_counts(api_key), model, model_limit(model, fingerprint))
        return refusal[0] if refusal and refusal[1] else None
    except Exception:
        return None


def extras_state(api_key: str | None = None, model: str | None = None, fingerprint: str | None = None) -> dict:
    """Production's extras tier and what it is worked out from:
    {"tier", "model", "limit", "used", "left", "known"}. RICH when the
    tier model has more than half its day left, NORMAL from a quarter to a
    half, LEAN under a quarter. Without the shared folder, or with no known
    limit for the model, nothing is counted: RICH, known False."""
    model = model or settings.gemini_quota_tier_model
    key = api_key if api_key is not None else (settings.gemini_api_key or None)
    limit = model_limit(model, fingerprint)
    if shared_dir() is None or not limit:
        return {"tier": "RICH", "model": model, "limit": limit, "used": None, "left": None, "known": False}
    used = sum((day_counts(key).get(model) or {}).values())
    left = max(0, limit - used)
    share = left / limit
    tier = "RICH" if share > 0.5 else "NORMAL" if share >= 0.25 else "LEAN"
    return {"tier": tier, "model": model, "limit": limit, "used": used, "left": left, "known": True}


def extras_tier(api_key: str | None = None, model: str | None = None, fingerprint: str | None = None) -> str:
    """"RICH", "NORMAL" or "LEAN" (extras_state). For features that spend
    spare calls; the base pipeline never asks."""
    return extras_state(api_key, model, fingerprint)["tier"]


def summary(key_labels: dict[str, str] | None = None) -> dict:
    """For an admin (GET /system/info ai_quota): the mode, this stack's
    lane, the reset, and per key with requests today -- per model per lane,
    the known limit, the last minute's window, and whether staging is
    stopped. Keys by label (key_labels: {key_tag: label}), never a key."""
    root = shared_dir()
    out = {
        "mode": mode(),
        "lane": lane(),
        "day": today(),
        "day_resets_at": allowance.iso(allowance.next_reset()),
        "limits": {
            "minute_budget": settings.gemini_quota_minute_budget,
            "prod_per_minute": prod_minute_cap(),
            "staging_per_minute": staging_minute_cap(),
            "staging_window_share": settings.gemini_staging_window_share,
            "staging_day_max": settings.gemini_staging_day_max,
            "staging_stops_when_prod_sent": settings.gemini_staging_prod_busy,
            "staging_model_reserve": settings.gemini_staging_model_reserve,
            "per_model_day": day_limits(settings.gemini_quota_day_limits),
        },
        "keys": [],
    }
    if root is None:
        return out
    labels = key_labels or {}
    now = _now()
    for path in sorted(safe_dir(root, "day").glob(f"{FILE_VERSION}-*.json")):
        tag = path.stem[len(FILE_VERSION) + 1:]
        counts = _read_day(path)["counts"]
        if not counts:
            continue
        stamps = _read_window(safe_dir(root, "window") / f"{FILE_VERSION}-{tag}.json", now)
        models = {}
        for model, lanes in sorted(counts.items()):
            limit = model_limit(model) if model != UNKNOWN_MODEL else None
            used = sum(lanes.values())
            models[model] = {"prod": lanes.get("prod", 0), "staging": lanes.get("staging", 0),
                             "limit": limit, "left": None if limit is None else max(0, limit - used)}
        out["keys"].append({
            "key": labels.get(tag, f"other key {tag[:6]}"),
            "models": models,
            "totals": _totals(counts),
            "last_minute": {ln: sum(1 for _, x in stamps if x == ln) for ln in LANES},
            "staging_stopped": staging_stop(counts, None, None),
        })
    return out
