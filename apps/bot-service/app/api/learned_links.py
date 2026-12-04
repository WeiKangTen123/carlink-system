"""Knowledge > "Learned links" (step 4B, shadow; app/parts/learned_links.py):
the current build of what signed-off cases say goes together, for admins
only.

    GET /admin/learned-links?top=50

Answer: {switch, shadow, state, needed_cases, build, top}.
  switch        settings.learned_links_rebuild: "off" (the default) / "on"
  shadow        always true: nothing uses these links yet
  state         not_built | not_enough_cases | none_pass | ready
  needed_cases  the fewest cases with a trigger a link needs
  build         the build's facts (date, fingerprint, thresholds, cases
                counted and left out, links kept near the bar, passing
                at the level the back-off uses, totals), or null
  top           up to `top` (1-200) links at the level the back-off uses
                for some car, each once, passing first: the context,
                trigger and companion as labels, the hit band, the counts,
                rate, Wilson bound, signers (a count), pass / why not, last
                seen (a date)

Counts and part names only: no case id, Our Ref, plate or anyone's name.
Nothing here changes a suggestion, an AI request or a case. Admin only.
"""
from fastapi import APIRouter, Depends, Query

from app.auth.core import CurrentUser
from app.auth.deps import require_admin
from app.parts import learned_links
from app.reports.db import SessionLocal

router = APIRouter(tags=["learned-links"])


@router.get("/admin/learned-links")
def learned_links_preview(
    top: int = Query(learned_links.TOP, ge=1, le=200),
    admin: CurrentUser = Depends(require_admin),
) -> dict:
    db = SessionLocal()
    try:
        return learned_links.preview(db, top=top)
    finally:
        db.close()
