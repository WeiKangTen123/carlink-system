"""Settings > AI accuracy > Measure > "L1 linked-part rules" (plans/2026-11-
23-report-and-parts/L1-switch-plan.md): every rule of the L1 link table with
its counts from the signed-off cases, and its off switch. Admins only:
anyone else 403, signed out 401; a POST from another site 403 (the
middleware's Origin check, as every POST).

    GET  /admin/l1-rules
    POST /admin/l1-rule-switches  {rule, state: off|on, reason}

GET answers app/intake/l1_switches.page: the switch (L1_RULE_SWITCHES), the
linked parts' mode, the table's version, how many signed-off cases were
counted, what a new run's stamp says (l1_off: "none" or "<n>:<8 hex>"),
each rule (parent, child, kind, area; suggested, added, not damaged, left
and the added rate; in shadow, worked out and on the signed-off list; its
switch, and when off: "admin", the Malaysia day, the reason code), the
rules off now, the latest changes and the reasons per change.

POST switches one rule (l1_switches.set_switch): one l1_rule_switches row
when the state changes, never a delete; 409 switch_off while
L1_RULE_SWITCHES is off, 400 bad_reason, 404 unknown_rule (422 for a state
other than off / on). Answers {rule, state, changed, l1_rules}.

Rules, part names, counts and days only: no case id, Our Ref, plate, VIN,
anyone's name or account id, typed text or photo. With the switch on, a rule
switched off changes what new readings suggest and what the linked check
asks the AI (that is the point); saved cases are never touched.
"""
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.core import CurrentUser
from app.auth.deps import ApiError, require_admin
from app.intake import l1_switches
from app.reports.db import SessionLocal

router = APIRouter(tags=["measure"])


class RuleSwitchBody(BaseModel):
    rule: str = Field(min_length=1, max_length=l1_switches.MAX_RULE)
    state: Literal["off", "on"]
    reason: str = Field(min_length=1, max_length=40)


@router.get("/admin/l1-rules")
def l1_rules_page(admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        return l1_switches.page(db)
    finally:
        # Reads only: nothing to keep.
        db.rollback()
        db.close()


@router.post("/admin/l1-rule-switches")
def switch_l1_rule(body: RuleSwitchBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        try:
            done = l1_switches.set_switch(db, admin, body.rule, body.state, body.reason)
        except l1_switches.Refused as exc:
            raise ApiError(exc.status, exc.message, exc.code)
        out = {**done, "l1_rules": l1_switches.page(db)}
        db.rollback()
        return out
    finally:
        db.close()
