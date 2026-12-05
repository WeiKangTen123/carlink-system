"""Settings > AI accuracy > "Measure" (step 4C, K5; plans/2026-11-23-report-
and-parts/4C-plan.md): per-link and per-component hit rates, the learned
links' off switches and the auto-pause, and the AI's accuracy grouped by
knowledge stamp ("versions side by side"). Admins only: anyone else 403,
signed out 401.

    GET  /admin/ai-accuracy/measure
    POST /admin/link-switches  {trigger, companion, state: off|on, reason}

GET answers {learned_links, components, versions}:
  learned_links  app/parts/link_switches.measure: the 4B switch, the build's
                 date and fingerprint, its links at the level the back-off
                 uses with showings, hits, hit rate, weak (the auto-pause's
                 rule), switchable and the switch; every pair switched off
                 now; the latest changes (by "admin" or "auto_pause", the
                 day, a reason code); the auto-pause's switch, rule, last run
                 and what it would pause now. In shadow: nobody sees learned
                 links yet.
  components     app/reports/measure.component_rates: per family or library
                 component, the AI right when listed, the share of the final
                 list it found, suggestions taken.
  versions       app/reports/measure.versions: the accuracy rows grouped by
                 the stamp's AI-facing keys, newest group first.

POST switches one pair (link_switches.set_switch): one link_switches row
when the state changes, never a delete; 400 bad_state / bad_reason /
not_switchable, 404 unknown_link. Answers {pair, state, changed,
learned_links}.

Counts, part and library names, keys and version strings only: no case id,
Our Ref, plate, VIN, anyone's name, typed text or photo. Nothing here
changes an AI request, a prompt, a list, a detection result or a case.
"""
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.core import CurrentUser
from app.auth.deps import ApiError, require_admin
from app.parts import link_switches
from app.reports import measure
from app.reports.db import SessionLocal

router = APIRouter(tags=["measure"])


class SwitchBody(BaseModel):
    trigger: str = Field(min_length=1, max_length=link_switches.MAX_KEY)
    companion: str = Field(min_length=1, max_length=link_switches.MAX_KEY)
    state: Literal["off", "on"]
    reason: str = Field(min_length=1, max_length=40)


@router.get("/admin/ai-accuracy/measure")
def measure_page(admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        return {
            "learned_links": link_switches.measure(db),
            "components": measure.component_rates(db),
            "versions": measure.versions(db),
        }
    finally:
        # Reads only: nothing to keep.
        db.rollback()
        db.close()


@router.post("/admin/link-switches")
def switch_link(body: SwitchBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        try:
            done = link_switches.set_switch(db, admin, body.trigger, body.companion, body.state, body.reason)
        except link_switches.Refused as exc:
            raise ApiError(exc.status, exc.message, exc.code)
        out = {**done, "learned_links": link_switches.measure(db)}
        db.rollback()
        return out
    finally:
        db.close()
