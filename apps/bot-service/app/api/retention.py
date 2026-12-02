"""The data retention clean-up, for admins (app/reports/retention.py).

    GET /admin/retention
        {mode: off | dry_run | on, periods: {case_years, public_reporter_years,
         disabled_account_years, history_years}, max_per_run,
         max_history_per_run, run_every_hours, last_run}
        last_run: the last run's counts (dry run or real), never an id, plate
        or name; null before the first. Settings > Company > Data retention.

    PUT /reports/{id}/retention-hold   {hold: true | false}
        An admin's "keep this case": the clean-up never deletes nor
        anonymises a held case. A history entry (retention_hold_on / _off)
        when it changes. Answers {id, retention} -- the case's retention
        block as GET /reports/{id} sends it (null while the clean-up is off).
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth.core import CurrentUser, audit
from app.auth.deps import CASE_NOT_FOUND, ApiError, require_admin
from app.reports import retention
from app.reports.db import SessionLocal
from app.reports.models import Report

router = APIRouter(tags=["retention"])


@router.get("/admin/retention")
def retention_status(admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        return retention.status(db)
    finally:
        db.close()


class HoldRequest(BaseModel):
    hold: bool


@router.put("/reports/{report_id}/retention-hold")
def set_retention_hold(report_id: str, body: HoldRequest, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        if report is None:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        if report.status == "intake":
            # Drafts go after 7 idle days whatever this says (intake/cleanup.py).
            raise ApiError(409, "An unfinished draft can't be held: file it as a case first.", "retention_hold_draft")
        if bool(report.retention_hold) != body.hold:
            report.retention_hold = body.hold
            audit(db, admin, "retention_hold_on" if body.hold else "retention_hold_off", report.id)
            db.commit()
        return {"id": report.id, "retention": retention.case_fields(report, admin).get("retention")}
    finally:
        db.close()
