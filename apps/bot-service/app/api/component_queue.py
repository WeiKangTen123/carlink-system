"""The admin queue of new components, and the library's versions
(plans/2026-11-23-report-and-parts/L-library-cycle.md B.6, D.3; step 3C).
Admins only; the logic is app/parts/component_queue.py's.

    GET  /admin/components                       the queue, the library's
                                                 learned parts, other names,
                                                 versions
    POST /admin/components/{key}/approve
    POST /admin/components/{key}/merge           {into}
    POST /admin/components/{key}/edit            {name, prints_as,
                                                 prints_as_hatch, kind,
                                                 side_rule, zone, parent_key}
    POST /admin/components/{key}/reject
    POST /admin/components/{key}/retire
    POST /admin/components/{key}/redact          {texts}: remove for privacy
    POST /admin/components/aliases               {target_key, text, kind}
    DELETE /admin/components/aliases/{alias_id}
    POST /admin/components/aliases/{alias_id}/redact   remove for privacy
    POST /admin/components/copies/clear          {version, ids}: copies elsewhere
    POST /admin/components/rollback              {version}

Each decision answers the page as GET does (with "decided": the version
it made). Refusals: 400 / 404 / 409 with a code and a sentence.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth.core import CurrentUser
from app.auth.deps import ApiError, require_admin
from app.parts import component_queue as Q
from app.reports.db import SessionLocal

router = APIRouter(tags=["component-queue"])


class MergeBody(BaseModel):
    into: str = Field(min_length=1, max_length=80)


class EditBody(BaseModel):
    name: Optional[str] = Field(default=None, max_length=300)
    prints_as: Optional[str] = Field(default=None, max_length=300)
    prints_as_hatch: Optional[str] = Field(default=None, max_length=300)
    kind: Optional[str] = Field(default=None, max_length=20)
    side_rule: Optional[Literal["sided", "none"]] = None
    zone: Optional[str] = Field(default=None, max_length=40)
    parent_key: Optional[str] = Field(default=None, max_length=80)
    # review-3c M5: "the old text held personal data": every earlier text
    # becomes "[removed]" for good.
    redact_old: bool = False
    # Review-3c-collateral-2: with redact_old, other names of this part the
    # admin ticked to remove for privacy too (none is guessed).
    redact_aliases: list[int] = Field(default_factory=list, max_length=200)


class RedactBody(BaseModel):
    # The owner's decision (3 Dec 2026): the texts of the part that hold
    # personal data, ticked by the admin (at least one).
    texts: list[str] = Field(default_factory=list, max_length=200)


class AliasBody(BaseModel):
    target_key: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=300)
    kind: Literal["synonym", "typo"] = "synonym"


class CopiesBody(BaseModel):
    # The removal (its library version) whose "Copies found elsewhere" list
    # this closes, and the copies ticked to clear (none: keep them all).
    version: int = Field(ge=1)
    ids: list[int] = Field(default_factory=list, max_length=5000)


class RollbackBody(BaseModel):
    version: int = Field(ge=0)
    # The latest version the page showed (review-3c L6): refused, 409
    # stale_page, when the library moved since.
    expected_latest: Optional[int] = Field(default=None, ge=0)


def _run(admin: CurrentUser, step) -> dict:
    """One decision in its own transaction, then the page as it now is."""
    db = SessionLocal()
    try:
        try:
            result = step(db)
        except Q.Refused as exc:
            db.rollback()
            raise ApiError(exc.status, exc.message, exc.code)
        db.commit()
        out = Q.overview(db)
        out["decided"] = result
        return out
    finally:
        db.close()


@router.get("/admin/components")
def get_queue(admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        return Q.overview(db)
    finally:
        db.close()


@router.post("/admin/components/{key}/approve")
def approve(key: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.approve(db, admin, key))


@router.post("/admin/components/{key}/merge")
def merge(key: str, body: MergeBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.merge(db, admin, key, body.into))


@router.post("/admin/components/{key}/edit")
def edit(key: str, body: EditBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.edit(db, admin, key, body.model_dump(exclude_unset=True)))


@router.post("/admin/components/{key}/reject")
def reject(key: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.reject(db, admin, key))


@router.post("/admin/components/{key}/retire")
def retire(key: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.retire(db, admin, key))


@router.post("/admin/components/{key}/redact")
def redact(key: str, body: RedactBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    """Review-3c M5: remove for privacy -- every text it had, for good."""
    return _run(admin, lambda db: Q.redact(db, admin, key, body.texts))


@router.post("/admin/components/aliases")
def add_alias(body: AliasBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.add_alias(db, admin, body.target_key, body.text, body.kind))


@router.post("/admin/components/aliases/{alias_id}/redact")
def redact_alias(alias_id: int, admin: CurrentUser = Depends(require_admin)) -> dict:
    """Review-3c-privacy M1: one other name removed for privacy, for good."""
    return _run(admin, lambda db: Q.redact_alias(db, admin, alias_id))


@router.post("/admin/components/copies/clear")
def clear_copies(body: CopiesBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    """Review-3c-collateral-2: clears the ticked copies for good, keeps the
    rest, closes the list."""
    return _run(admin, lambda db: Q.clear_copies(db, admin, body.version, body.ids))


@router.delete("/admin/components/aliases/{alias_id}")
def remove_alias(alias_id: int, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.remove_alias(db, admin, alias_id))


@router.post("/admin/components/rollback")
def rollback(body: RollbackBody, admin: CurrentUser = Depends(require_admin)) -> dict:
    return _run(admin, lambda db: Q.rollback(db, admin, body.version, body.expected_latest))
