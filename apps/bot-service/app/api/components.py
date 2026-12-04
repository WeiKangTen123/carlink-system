"""+ Add new component (plans/2026-11-23-report-and-parts/L-library-cycle.md
B.4, B.5, B.7; step 3B). The logic is app/parts/components.py's.

    POST /reports/{id}/components/preview   what the form shows as the
        person types: the name tidied and its side, why it can't be saved
        or the library entry it already is, the main parts it may belong to
        (with reasons), the kind its words suggest, how it prints
    POST /reports/{id}/components           saves it, pending, on this
        case (and its "added" decision) and answers the pick the form puts
        on the case: a named Other carrying component_key. A small fitting
        on a filed case is put on Annex A under its main part (D4), with
        the Annex A the case then has.

Whoever may edit the case may add one (decision G1 (a): self-signups too;
their case only); a signed-off case is locked (409 signed_off). No AI call:
the person places it (C.2).
"""

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.limits import _RenderBudget
from app.api.parts import own_prices_for_case, price_book_for_case
from app.auth.core import CurrentUser, audit
from app.auth.deps import ApiError, editable_case
from app.parts import components
from app.parts.prefill import item_source, sync_annex_a
from app.reports.db import SessionLocal
from app.reports.models import Report

logger = logging.getLogger(__name__)

router = APIRouter(tags=["components"])

CASE_NOT_FOUND = "Case not found."
SIGNED_OFF = "Report is signed off and locked. Reopen it before editing."


class ComponentPreview(BaseModel):
    name: str = Field(default="", max_length=300)
    # The 3D zone picked on the form's map (lib/vehicleZones ZONE_LABELS).
    zone: Optional[str] = Field(default=None, max_length=40)
    # The core component the person started from (a row, a fitting's part).
    from_key: Optional[str] = Field(default=None, max_length=80)
    kind: Optional[str] = Field(default=None, max_length=20)
    # An edited "prints as": checked and normalised the same way.
    prints_as: Optional[str] = Field(default=None, max_length=300)
    # This case's side (a sided component): the texts checked are then
    # exactly Add's, with LH / RH (components.name_texts, wording_texts).
    side: Optional[Literal["left", "right"]] = None


class FittingLine(BaseModel):
    """A small fitting's Annex A line (D4): under the damage item at
    parent_item_index (null: a line of its own), with the fitting defaults
    the form shows (Necessary, S/Nett)."""

    parent_item_index: Optional[int] = Field(default=None, ge=0, le=999)
    qty: float = Field(default=1.0, gt=0, le=999)
    condition: Literal["Necessary", "Serviceable"] = "Necessary"
    nett: bool = True


class ComponentNew(BaseModel):
    name: str = Field(max_length=300)
    kind: Optional[str] = Field(default=None, max_length=20)
    side_rule: Optional[Literal["sided", "none"]] = None
    # The side of THIS case's part (a sided component): LH / RH last on its
    # name; null for none or not known.
    side: Optional[Literal["left", "right"]] = None
    zone: Optional[str] = Field(default=None, max_length=40)
    parent_key: Optional[str] = Field(default=None, max_length=80)
    prints_as: Optional[str] = Field(default=None, max_length=300)
    prints_as_hatch: Optional[str] = Field(default=None, max_length=300)
    line: Optional[FittingLine] = None


def _case(db, report_id: str) -> Report:
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
    if r.status == "Signed Off" or ((r.data or {}).get("sign_off") or {}).get("status") == "Signed Off":
        raise ApiError(409, SIGNED_OFF, "signed_off")
    return r


# The form asks as the person types (a moment after the last key): a
# generous rolling budget per account, so the preview is no tool for
# trying names in bulk (review M3, L5). In memory: the api is one process.
PREVIEWS_PER_MINUTE = 60
previews = _RenderBudget(PREVIEWS_PER_MINUTE, 60)
PREVIEW_LIMIT = "That's a lot of checks in a minute. Wait a moment, then carry on typing."


@router.post("/reports/{report_id}/components/preview")
def preview_component(report_id: str, body: ComponentPreview, user: CurrentUser = Depends(editable_case)) -> dict:
    """429 rate_limited past PREVIEWS_PER_MINUTE for the account."""
    if not previews.take(user.id):
        raise ApiError(429, PREVIEW_LIMIT, "rate_limited")
    db = SessionLocal()
    try:
        r = _case(db, report_id)
        vehicle = (r.data or {}).get("vehicle_info") or {}
        secrets_, name_words = components.guards_for(r, user)
        return components.preview(
            body.name,
            zone=body.zone,
            from_key=body.from_key,
            kind=body.kind,
            secrets_=secrets_,
            name_words=name_words,
            make=vehicle.get("make"),
            model=vehicle.get("model"),
            prints_as=body.prints_as,
            side=body.side,
        )
    finally:
        db.close()


def _fitting_line(row, body: ComponentNew, data: dict) -> dict:
    """The fitting's Annex A line: a person's (origin "typed", so a re-sync
    keeps it), under the damage item it belongs to when one is given, in
    the component's wording for this car, S/Nett at no discount."""
    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    index = body.line.parent_item_index
    parent = items[index] if index is not None and 0 <= index < len(items) else None
    vehicle = data.get("vehicle_info") or {}
    from app.reports.taxonomy import body_type_for

    body_type = vehicle.get("body_type") or body_type_for(vehicle.get("make"), vehicle.get("model"))
    return {
        "part_name": components.prints_as(components.info(row), body.side, body_type) or row.firm_wording,
        "condition": body.line.condition,
        "action": "",
        "qty": float(body.line.qty),
        "workshop_est": 0.0,
        "discount_pct": 0.0 if body.line.nett else 0.20,
        "adjusted_cost": 0.0,
        "is_net_item": bool(body.line.nett),
        "origin": "typed",
        "source_part": item_source(parent) if parent else None,
        "stale": False,
        "main": False,
        "component_key": row.key,
        # Step 4A (D4, D5): a fitting's line, found by the part's checklist
        # and never counted as a line the machine missed.
        "kind": "fitting",
    }


@router.post("/reports/{report_id}/components")
def add_component(report_id: str, body: ComponentNew, user: CurrentUser = Depends(editable_case)) -> dict:
    """{component, reused, pick} -- and for a fitting put on Annex A,
    annex_a and annex_c as they now are. 400 bad_name / bad_kind /
    bad_zone / bad_parent / bad_wording (the message says why), 409
    component_exists (the library has it: use it), 409
    fitting_after_filing (a draft has no Annex A yet), 429
    component_limit."""
    db = SessionLocal()
    try:
        r = _case(db, report_id)
        kind = body.kind or components.kind_of(components.tidy(body.name)[0])
        if body.line is not None and kind != "fitting":
            raise ApiError(400, "Only a small fitting goes on Annex A on its own line.", "bad_kind")
        if body.line is not None and r.status == "intake":
            raise ApiError(
                409,
                "A small fitting goes on Annex A under its part, which is made when the case is "
                "filed: add it from the case page after filing, or add it here as a part.",
                "fitting_after_filing",
            )
        secrets_, name_words = components.guards_for(r, user)
        try:
            row, reused, changed = components.create(
                db, r, user.id, body.model_dump(), secrets_=secrets_, name_words=name_words,
                # Review-3d H1: a seed is "the library's" only for whom it may go on this case.
                seeds=components.seeds_on_case(db, r.id, user.id),
            )
        except components.Refused as exc:
            raise ApiError(exc.status, exc.message, exc.code)
        out: dict = {
            "component": components.info(row),
            "reused": reused,
            "pick": components.pick_for(row, body.side),
            # What was normalised ("We changed '-' ..."), else None.
            "note": components.change_note(changed),
        }
        if not reused:
            # Its key only, never its name (review L1): the history outlives
            # a deleted case.
            audit(db, user, components.ADDED_ACTION, r.id, detail=f"new component (pending) {row.key}")
        if body.line is not None:
            data = dict(r.data or {})
            annex = dict(data.get("annex_a") or {})
            line = _fitting_line(row, body, data)
            annex["items"] = [*(annex.get("items") or []), line]
            data["annex_a"] = annex
            data = sync_annex_a(
                db,
                data,
                price_book=price_book_for_case(db, r, user),
                user_id=user.id if own_prices_for_case(db, r, user) else None,
            )
            r.data = data
            r.pdf_path = None
            audit(db, user, "annex_line_added", r.id, detail=f"small fitting {row.key}")
            out.update(annex_a=data["annex_a"], annex_c=data.get("annex_c"))
        db.commit()
        return out
    finally:
        db.close()
