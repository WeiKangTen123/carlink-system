"""Which stack a database belongs to, written into it:

    app_settings "ops:origin"  the stack where this database first ran with
                               this code -- written once, never changed
    app_settings "ops:stack"   the stack it runs in now

both "staging" or "production". The api writes them at every start
(app/api/main.py lifespan), from CARLINK_STACK (infra/docker-compose.staging.yml
sets "staging"; production leaves it unset).

So every backup and copy carries where its data came from: infra/restore.sh
refuses to put a production copy into staging (staging never holds real
data: owner's rule, PDPA) or a staging copy into production, whatever the
file is called or wherever it lies. And a database copied in by hand,
past restore.sh, is caught at the next start: a database whose origin is
the other stack refuses to start here (StackMismatch), with one clear log
line, instead of being quietly re-marked.
"""
from __future__ import annotations

import logging
import os

STACK_KEY = "ops:stack"
ORIGIN_KEY = "ops:origin"
log = logging.getLogger(__name__)


class StackMismatch(RuntimeError):
    """This database came from the other stack: the api must not start."""


def stack_name() -> str:
    return "staging" if os.environ.get("CARLINK_STACK", "").strip().lower() == "staging" else "production"


def record_stack() -> None:
    """Writes the marks; raises StackMismatch when the database's origin is
    the other stack. Anything else (a busy database) only logs a warning --
    the next start tries again -- and never stops the start."""
    from app.reports.db import SessionLocal
    from app.reports.models import AppSetting

    name = stack_name()
    db = SessionLocal()
    try:
        origin = db.get(AppSetting, ORIGIN_KEY)
        if origin is not None and origin.value and origin.value != name:
            why = ("Staging never holds production data" if name == "staging"
                   else "Production never runs a staging database")
            message = (f"This database came from {origin.value} (app_settings {ORIGIN_KEY}), but this is the "
                       f"{name} stack: refusing to start. {why} -- put the right database back "
                       "(infra/restore.sh, infra/RUNBOOK-rollback-restore.md).")
            log.error(message)
            raise StackMismatch(message)
        changed = False
        if origin is None:
            db.add(AppSetting(key=ORIGIN_KEY, value=name))
            changed = True
        row = db.get(AppSetting, STACK_KEY)
        if row is None:
            db.add(AppSetting(key=STACK_KEY, value=name))
            changed = True
        elif row.value != name:
            log.warning("This database was marked as %s's; it now runs in %s", row.value or "no stack", name)
            row.value = name
            changed = True
        if changed:
            db.commit()
    except StackMismatch:
        db.rollback()
        raise
    except Exception as exc:  # noqa: BLE001 - never stops the api starting
        db.rollback()
        log.warning("Couldn't record the stack in the database (%s); the next start tries again", type(exc).__name__)
    finally:
        db.close()
