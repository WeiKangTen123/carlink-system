"""Which stack a database belongs to, written into it: app_settings
"ops:stack" = "staging" or "production".

The api writes it at every start (app/api/main.py lifespan), from
CARLINK_STACK (infra/docker-compose.staging.yml sets "staging"; production
leaves it unset). So every backup and copy carries the stack it came from,
and infra/restore.sh refuses to put a production copy into staging (staging
never holds real data: owner's rule, PDPA) or a staging copy into
production -- whatever the file is called or wherever it lies.
"""
from __future__ import annotations

import logging
import os

STACK_KEY = "ops:stack"
log = logging.getLogger(__name__)


def stack_name() -> str:
    return "staging" if os.environ.get("CARLINK_STACK", "").strip().lower() == "staging" else "production"


def record_stack() -> None:
    """Writes this process's stack into its database. Never stops a start:
    a busy database only logs a warning (the next start writes it)."""
    from app.reports.db import SessionLocal
    from app.reports.models import AppSetting

    db = SessionLocal()
    try:
        name = stack_name()
        row = db.get(AppSetting, STACK_KEY)
        if row is None:
            db.add(AppSetting(key=STACK_KEY, value=name))
        elif row.value != name:
            log.warning("This database was marked as %s's; it now runs in %s", row.value or "no stack", name)
            row.value = name
        else:
            return
        db.commit()
    except Exception as exc:  # noqa: BLE001 - never stops the api starting
        db.rollback()
        log.warning("Couldn't record the stack in the database (%s); the next start tries again", type(exc).__name__)
    finally:
        db.close()
