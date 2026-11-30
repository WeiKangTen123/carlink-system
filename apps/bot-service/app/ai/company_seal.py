"""Company AI keys (models.ApiKey, Settings > Company) sealed at rest with the
same secret as people's own keys (ai/secretbox.py). Security review L2: the
nightly backup copies carlink.db off the server, and the secret file is kept
out of it on purpose, so a backup no longer holds a usable company key.

    python -m app.ai.company_seal status
    python -m app.ai.company_seal seal [--confirm]      seal the plain rows now
    python -m app.ai.company_seal unseal [--confirm]    before a rollback (below)

What ApiKey.key holds:

    AIza...                               plain: saved before this release, or
                                          while the secret couldn't be used
    sealed:v1:<last 4>:<Fernet token>     sealed (the last 4 stay readable,
                                          as UserAiKey.last4 does, so Settings
                                          can name a key it can't open)

Reading takes both, so nothing breaks before, during or after the change.

Writing: POST /setup/llm-keys seals the key whenever the secret works in this
process. When it doesn't (secretbox.state() isn't "ok"), the key is stored
plain, as before this release: the company key is the backup while own keys
are off, so adding one never waits on the secret. Adding a key that is
already there as a plain row seals that row ("re-saving seals it").

Rows already there are rewritten only on purpose -- real data, the owner's
call: SEAL_COMPANY_KEYS=on seals the plain ones at api start-up (idempotent,
counts only in the log), or the `seal --confirm` command does it once.

A sealed row this server can't open (a database restored onto a server
without its ai-keys.secret, a wrong secret file, `secretbox reset`) is never
an error for anyone: the AI skips it (GEMINI_API_KEY and the other company
keys still work), and Settings > Company lists it as needing re-entering.
The fixes are own keys' (secretbox FIX_LOST / FIX_WRONG): put the right
ai-keys.secret back, which mends every row at once, or remove the key and
add it again.

Rollback: a release older than this one would send a sealed row to Google as
if it were the key (Google refuses it; the next company key is tried). So
before rolling back past this release, `unseal --confirm` in the api
container writes the rows back plain -- after SEAL_COMPANY_KEYS=off (with it
on, the next api start seals them again), and with no company key added in
Settings until the rollback is done (a new key is sealed whatever the switch
says). The steps: infra/README.md, "Roll back".

The key itself is never logged, printed or returned: counts, row ids and the
last 4 at most.
"""
import hmac
import logging
import sys
import threading
from contextlib import contextmanager

from sqlalchemy import update

from app.ai import secretbox
from app.config import settings
from app.reports.models import ApiKey

logger = logging.getLogger(__name__)

PREFIX = "sealed:v1:"
# Settings > Company's words for a sealed row this server can't open.
NEEDS_REENTRY = (
    "This company key needs re-entering: this server can't open it (its AI key secret is missing or "
    "different, as after a restore onto a new server). Remove it and add the key again, or put the "
    "right ai-keys.secret back."
)

# Row ids already warned about in this process: company_keys() runs on every
# AI call, and one line per row is enough.
_warned: set[str] = set()
_warned_lock = threading.Lock()


def is_sealed(stored: str | None) -> bool:
    return bool(stored) and stored.startswith(PREFIX)


def _last4_of_key(key: str) -> str:
    # The API's own mask (api/main.py _mask): exactly 4 characters.
    return key[-4:] if len(key) >= 4 else "****"


def last4(stored: str | None) -> str:
    """The last 4 characters of the key a row holds, sealed or plain,
    without opening it."""
    stored = stored or ""
    if is_sealed(stored):
        return stored[len(PREFIX):len(PREFIX) + 4]
    return _last4_of_key(stored)


def _token(stored: str) -> str:
    rest = stored[len(PREFIX):]
    if len(rest) < 6 or rest[4] != ":":
        raise secretbox.Unreadable("not a sealed company key")
    return rest[5:]


def seal(key: str, snap: "secretbox.Snapshot | None" = None) -> str:
    """The sealed form of a key, with this snapshot of the secret (else the
    current one). Raises secretbox.Unreadable when the secret can't be used
    here."""
    token = snap.seal(key) if snap is not None else secretbox.seal(key)
    return f"{PREFIX}{_last4_of_key(key)}:{token}"


def looks_sealed(text: str) -> bool:
    """A value that would be read as a sealed row (any case): never stored
    as a key (POST /setup/llm-keys refuses it)."""
    return text[:len(PREFIX)].lower() == PREFIX


def for_storage(key: str) -> tuple[str, "secretbox.Snapshot | None"]:
    """What a newly added company key is stored as, and the snapshot of the
    secret it was sealed with (checked under the write lock with
    Snapshot.still_current): sealed when the secret works here, else plain
    (as before; None), to be sealed later."""
    try:
        snap = secretbox.snapshot()
        return seal(key, snap), snap
    except secretbox.Unreadable:
        pass
    logger.warning(
        "A company AI key was saved unsealed: the AI key secret can't be used here (%s). It is sealed later "
        "(SEAL_COMPANY_KEYS=on at the next start, or adding the same key again).", secretbox.state(),
    )
    return key, None


def open_stored(stored: str | None) -> str:
    """The key a row holds. Raises secretbox.Unreadable for a sealed row
    this process can't open. Never put it in a response or a log."""
    stored = stored or ""
    if not is_sealed(stored):
        return stored
    return secretbox.unseal(_token(stored))


def readable(stored: str | None) -> bool:
    try:
        open_stored(stored)
        return True
    except secretbox.Unreadable:
        return False


def value_or_none(row_id: str | None, stored: str | None) -> str | None:
    """open_stored for the AI and the checks that compare keys: None for a
    row that can't be opened here (warned once per row per process)."""
    try:
        return open_stored(stored) or None
    except secretbox.Unreadable:
        key = row_id or "?"
        with _warned_lock:
            first = key not in _warned
            if first:
                if len(_warned) > 1000:
                    _warned.clear()
                _warned.add(key)
        if first:
            logger.warning(
                "Company AI key %s (...%s) can't be opened here (AI key secret %s): skipped. It needs "
                "re-entering in Settings > Company, or the right ai-keys.secret put back.",
                row_id, last4(stored), secretbox.state(),
            )
        return None


def matching_row(rows, key: str):
    """The row (of these ApiKey rows) that holds this key, or None. Rows that
    can't be opened here can't be compared, and don't match."""
    sent = key.encode("utf-8")
    for row in rows:
        value = value_or_none(row.id, row.key)
        if value is not None and hmac.compare_digest(value.strip().encode("utf-8"), sent):
            return row
    return None


def describe(stored: str | None) -> dict:
    """For GET /setup/llm-keys: {last4, sealed, readable, problem}. Never
    the key."""
    is_readable = readable(stored)
    return {
        "last4": last4(stored),
        "sealed": is_sealed(stored),
        "readable": is_readable,
        "problem": None if is_readable else NEEDS_REENTRY,
    }


def forget_warnings() -> None:
    """Tests: warn about each row again."""
    with _warned_lock:
        _warned.clear()


@contextmanager
def zeroing(db):
    """SQLite's secure_delete on this session's connection while a plain row
    is rewritten sealed: the space the plain key leaves behind in the page is
    zeroed, not left in the file's free space -- which the nightly backup
    (sqlite3's backup API) copies page by page. Set back afterwards; nothing
    on other databases."""
    conn = db.connection()
    if conn.dialect.name != "sqlite":
        yield
        return
    before = conn.exec_driver_sql("PRAGMA secure_delete").scalar()
    conn.exec_driver_sql("PRAGMA secure_delete = 1")
    try:
        yield
    finally:
        # The pragma takes ON/OFF/FAST; it reads back as 1/0/2.
        conn.exec_driver_sql(f"PRAGMA secure_delete = {({0: 'OFF', 1: 'ON', 2: 'FAST'}).get(before, 'FAST')}")


# ------------------------------------------------------- the one-time step


def counts(db=None) -> dict:
    """{plain, sealed, unreadable} over every api_keys row (empty ones not
    counted). unreadable is among sealed."""
    from app.reports.db import SessionLocal

    own = db is None
    if own:
        db = SessionLocal()
    try:
        out = {"plain": 0, "sealed": 0, "unreadable": 0}
        for (stored,) in db.query(ApiKey.key).all():
            if not stored:
                continue
            if is_sealed(stored):
                out["sealed"] += 1
                if not readable(stored):
                    out["unreadable"] += 1
            else:
                out["plain"] += 1
        return out
    finally:
        if own:
            db.close()


def _rewrite(direction: str, actor=None) -> dict:
    """Seals every plain row ("seal") or opens every sealed one it can
    ("unseal"). Each row is written only if it still holds what was read
    (another process doing the same meanwhile writes nothing twice), all in
    one commit, and only while the secret is still the one this process
    read (a reset or a restore meanwhile: nothing written). Returns
    {done, already, left, secret_state}; never a key."""
    from app.auth.core import audit
    from app.reports.db import SessionLocal

    state = secretbox.state()
    result = {"done": 0, "already": 0, "left": 0, "secret_state": state}
    # One snapshot for the whole step: every row is sealed with the secret
    # whose canary is checked at the end, whatever another thread loads.
    try:
        snap = secretbox.snapshot() if state == secretbox.OK else None
    except secretbox.Unreadable:
        snap = None
    db = SessionLocal()
    try:
        rows = db.query(ApiKey.id, ApiKey.key).all()
        with zeroing(db):
            for row_id, stored in rows:
                if not stored:
                    continue
                sealed = is_sealed(stored)
                if (direction == "seal" and sealed) or (direction == "unseal" and not sealed):
                    result["already"] += 1
                    continue
                if snap is None:
                    result["left"] += 1
                    continue
                try:
                    new = seal(stored, snap) if direction == "seal" else open_stored(stored)
                except secretbox.Unreadable:
                    result["left"] += 1
                    continue
                changed = db.execute(
                    update(ApiKey)
                    .where(ApiKey.id == row_id, ApiKey.key == stored)
                    .values(key=new)
                    .execution_options(synchronize_session=False)
                ).rowcount
                if changed:
                    result["done"] += 1
                else:
                    result["already"] += 1
        if not result["done"]:
            db.rollback()
            return result
        # Holding SQLite's write lock: the canary must still be the one this
        # process's secret opened, or what was sealed couldn't be read later.
        db.flush()
        if not snap.still_current(db):
            db.rollback()
            result["left"] += result["done"]
            result["done"] = 0
            result["secret_state"] = "changed"
            return result
        what = "sealed" if direction == "seal" else "written back plain (unsealed)"
        audit(db, actor, f"company_keys_{direction}ed", detail=f"{result['done']} company AI key(s) {what}")
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def seal_existing(actor=None) -> dict:
    return _rewrite("seal", actor)


def unseal_existing(actor=None) -> dict:
    return _rewrite("unseal", actor)


def startup() -> dict | None:
    """At api start-up, after secretbox.startup: with SEAL_COMPANY_KEYS=on,
    seals the plain rows. Never stops the start: a problem is a warning, and
    the next start tries again. None when the switch is off."""
    if settings.seal_company_keys != "on":
        return None
    try:
        result = seal_existing()
    except Exception as exc:
        logger.warning("Company AI keys: couldn't seal the plain ones (%s); the next start tries again",
                       type(exc).__name__)
        return None
    if result["left"]:
        logger.warning(
            "Company AI keys (SEAL_COMPANY_KEYS=on): %d sealed now, %d already sealed, %d left plain (AI key "
            "secret %s); the next start tries again", result["done"], result["already"], result["left"],
            result["secret_state"],
        )
    else:
        logger.info("Company AI keys (SEAL_COMPANY_KEYS=on): %d sealed now, %d already sealed",
                    result["done"], result["already"])
    return result


def _main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m app.ai.company_seal",
        description="Company AI keys (Settings > Company) sealed with the AI key secret.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="how many company keys are plain, sealed, or can't be opened here")
    for name, what in (("seal", "seal the plain rows now"),
                       ("unseal", "write the sealed rows back plain (before rolling back past this release)")):
        cmd = commands.add_parser(name, help=what)
        cmd.add_argument("--confirm", action="store_true", help="really do it (without it, only says what it would do)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    logger.setLevel(logging.CRITICAL)

    try:
        return _run(args)
    except Exception as exc:
        # Never the error's text: a database error can carry the statement
        # and its values (the engine hides them as well: hide_parameters).
        print(f"\nStopped: {type(exc).__name__}. If the database was busy (another process writing), nothing "
              "was changed: try again in a moment.")
        return 1


def _run(args) -> int:
    from app.reports.db import init_db

    init_db()
    # As a reader: looking never makes a secret.
    state = secretbox.state()
    found = counts()
    print(f"AI key secret: {state}")
    print(f"Company AI keys: {found['plain']} plain, {found['sealed']} sealed"
          f" ({found['unreadable']} of them can't be opened here)")
    if args.command == "status":
        return 0 if not found["unreadable"] else 1
    todo = found["plain"] if args.command == "seal" else found["sealed"] - found["unreadable"]
    if not args.confirm:
        print(f"\n`{args.command} --confirm` would rewrite {todo} row(s) of api_keys"
              + (" (sealed with the AI key secret)." if args.command == "seal" else " (back to plain text)."))
        if args.command == "unseal":
            print("Only for rolling back past the release that seals company keys: afterwards the keys are in "
                  "plain text in the database and its backups again. First set SEAL_COMPANY_KEYS=off (with it "
                  "on, the next api start seals them again), and add no company key in Settings until the "
                  "rollback is done (a new one is sealed whatever the switch says). infra/README.md, \"Roll back\".")
        print("Nothing was changed. Run again with --confirm to do it.")
        return 1
    result = seal_existing() if args.command == "seal" else unseal_existing()
    print(f"\nDone: {result['done']} rewritten, {result['already']} already so, {result['left']} left as they were"
          f" (AI key secret {result['secret_state']}).")
    return 0 if not result["left"] else 1


if __name__ == "__main__":
    sys.exit(_main())
