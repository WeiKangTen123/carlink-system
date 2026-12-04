"""Step 4A: "Fittings to renew" under each listed part (P-S1) and "Paste
lines" on Annex A (P-S2). The logic is app/parts/fittings.py's; no AI call.

    POST /reports/{id}/fittings/suggestions  the checklist's lines for the
        parts the page lists (past cases first, then the generic table);
        never a price. A draft (intake) too.
    POST /reports/{id}/fittings/check        a paste, or one typed fitting:
        the lines that may go on Annex A, and the ones the name scrub
        refuses (by line number and reason, never their text).
    PUT  /reports/{id}/fittings/{item_index} a filed case: the fittings
        under one damage item as the checklist sends them (the ticked
        lines); Annex A follows (prefill.sync_annex_a) and comes back with
        the damage list, as PATCH .../damage-items answers.

Whoever may edit the case may use them (self-signups too, on their own
case: the generic table only, decision D3 and components.seeds_on_case); a
signed-off case is locked (409 signed_off).
"""
import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.intake import hold_write_lock
from app.api.limits import _RenderBudget
from app.api.parts import own_prices_for_case, price_book_for_case
from app.auth.core import CurrentUser, audit
from app.auth.deps import ApiError, editable_case
from app.parts import components
from app.parts import fittings
from app.parts.prefill import sync_annex_a
from app.reports.db import SessionLocal
from app.reports.models import Report
from app.reports.schema import FITTING_NAME_MAX

logger = logging.getLogger(__name__)

router = APIRouter(tags=["fittings"])

CASE_NOT_FOUND = "Case not found."
SIGNED_OFF = "Report is signed off and locked. Reopen it before editing."
MAX_PARTS = 60

# A page asks once when it opens and once per check of a typed fitting or a
# paste: a generous rolling budget per account, so neither is a tool for
# trying names (or reading the price book) in bulk. In memory: one process.
CHECKS_PER_MINUTE = 60
checks = _RenderBudget(CHECKS_PER_MINUTE, 60)
SUGGESTIONS_PER_MINUTE = 30
asks = _RenderBudget(SUGGESTIONS_PER_MINUTE, 60)
TOO_MANY = "That's a lot of checks in a minute. Wait a moment, then try again."


class PartAsked(BaseModel):
    part: str = Field(max_length=120)
    other_part_name: Optional[str] = Field(default=None, max_length=120)
    # The part's side is not established (prefill.side_unconfirmed): no
    # line keeps a past case's LH / RH.
    unsided: bool = False


class SuggestionsRequest(BaseModel):
    parts: list[PartAsked] = Field(default_factory=list, max_length=MAX_PARTS)


class CheckRequest(BaseModel):
    text: str = Field(default="", max_length=fittings.MAX_PASTE_CHARS)


class FittingLineIn(BaseModel):
    name: str = Field(min_length=1, max_length=FITTING_NAME_MAX)
    qty: float = Field(default=1.0, gt=0, le=fittings.MAX_QTY)
    condition: Literal["Necessary", "Serviceable"] = "Necessary"
    nett: bool = True
    component_key: Optional[str] = Field(default=None, max_length=80)
    # The Annex A line it is, when the page has it (from the line's own id).
    line_id: Optional[str] = Field(default=None, max_length=80)


class PartLinesRequest(BaseModel):
    lines: list[FittingLineIn] = Field(default_factory=list, max_length=fittings.MAX_PICKS)


def _signed_off(r: Report) -> bool:
    return r.status == "Signed Off" or ((r.data or {}).get("sign_off") or {}).get("status") == "Signed Off"


def _case(db, report_id: str) -> Report:
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
    if _signed_off(r):
        raise ApiError(409, SIGNED_OFF, "signed_off")
    return r


@router.post("/reports/{report_id}/fittings/suggestions")
def fitting_suggestions(report_id: str, body: SuggestionsRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    """{"parts": [{"lines", "scope"}] in the order asked, "past"}. 429
    rate_limited past SUGGESTIONS_PER_MINUTE for the account."""
    if not asks.take(user.id):
        raise ApiError(429, TOO_MANY, "rate_limited")
    db = SessionLocal()
    try:
        r = _case(db, report_id)
        return fittings.suggestions(db, r, user, [p.model_dump() for p in body.parts])
    finally:
        db.close()


@router.post("/reports/{report_id}/fittings/check")
def check_lines(report_id: str, body: CheckRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    """{"lines": [{line, name, qty}], "refused": [{line, reason}],
    "max_lines"}. 429 rate_limited past CHECKS_PER_MINUTE."""
    if not checks.take(user.id):
        raise ApiError(429, TOO_MANY, "rate_limited")
    db = SessionLocal()
    try:
        r = _case(db, report_id)
        secrets_, name_words = fittings.guards(r, user)
        return fittings.check_paste(body.text, secrets_, name_words)
    finally:
        db.close()


@router.put("/reports/{report_id}/fittings/{item_index}")
def save_part_fittings(report_id: str, item_index: int, body: PartLinesRequest,
                       user: CurrentUser = Depends(editable_case)) -> dict:
    """The fittings under one damage item of a filed case (D4): Annex A
    lines under it, kind "fitting". 404 for no such item; 409 on an intake
    draft (its ticks ride on the draft until filing) or a signed-off case;
    400 bad_name / duplicate / too_many (the message says which line)."""
    db = SessionLocal()
    try:
        # SQLite's write lock before the case is read (as the damage-item
        # routes): a decision committed in between can't be lost.
        hold_write_lock(db, report_id)
        r = _case(db, report_id)
        if r.status == "intake":
            raise ApiError(409, "This is an unfinished intake: its fittings are saved with the draft.", "intake_draft")
        data = dict(r.data or {})
        damage = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
        if not 0 <= item_index < len(damage) or not damage[item_index].get("part"):
            raise HTTPException(status_code=404, detail=f"Damage item {item_index} not found (report has {len(damage)})")
        secrets_, name_words = fittings.guards(r, user)
        lines = [ln.model_dump() for ln in body.lines]
        book = price_book_for_case(db, r, user)
        own = user.id if own_prices_for_case(db, r, user) else None

        def synced(d: dict) -> dict:
            # Only a learned component this case may carry stays on a line.
            if components.keys_on({"annex_a": d.get("annex_a")}):
                components.check_keys(db, r.id, user.id, {"annex_a": d["annex_a"]}, r.data)
            return sync_annex_a(db, d, price_book=book, user_id=own)

        try:
            data, counts = fittings.set_part_lines(data, item_index, lines, secrets_, name_words)
            data = synced(data)
            if counts.pop(fittings.RESTORING, 0):
                # Unticked kit lines ticked again: the sync just brought them
                # back, priced from the book where this person may see it --
                # the person's values on them, their own line only for one it
                # didn't (re-review 2, N2).
                data, again = fittings.set_part_lines(data, item_index, lines, secrets_, name_words, again=True)
                counts["changed"] += again["changed"]
                data = synced(data)
        except fittings.Refused as exc:
            where = f" (line {exc.line})" if exc.line else ""
            raise ApiError(400, exc.message + where, exc.code)
        r.data = data
        r.pdf_path = None
        # Counts only: the history outlives the case's own words.
        audit(db, user, "fittings_saved", r.id,
              detail=f"item {item_index + 1}: {counts['added']} added, {counts['changed']} changed, "
                     f"{counts['removed']} removed")
        used = fittings.saves_4a_data(data)
        db.commit()
        # deploy.sh's guard (review-4a M4): once, after the commit; it never
        # fails this save.
        if used:
            fittings.mark_used()
        return {"id": r.id, "item_index": item_index, "damage_summary": data["damage_summary"],
                "damaged_parts": data.get("damaged_parts") or [], "annex_a": data["annex_a"],
                "annex_c": data["annex_c"], **counts}
    finally:
        db.close()
