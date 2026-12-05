"""Knowledge > "Promotion candidates" (step 4D; app/parts/promotion.py):
which learned links and learned components already have the evidence for
the next rung of the promotion ladder (P2 learned suggestions, P3 the link
table, P4 the AI's lists), and what each still misses. Admins only.

    GET /admin/promotion-candidates

Answer: {read_only, state, sign_offs, learned_links, thresholds, summary,
approved_unused, components, components_total, links}.
  state          not_enough_cases | none_qualify | ready
  sign_offs      the real sign-offs (counts only) and the ~30 needed
  learned_links  step 4B's build as used here: off | not_built | built
  thresholds     P2 (agreed), P3 and P4 (proposed: "proposed": true)
  components     approved learned components people used: name, kind,
                 main part, and per rung a status (qualifies | waiting |
                 not_yet | never | not_counted), what is missing, counts
  links          4B's top learned links with their P2 status

Read only: no write, no switch, no AI call; nothing here changes a
suggestion, a link, detection or Annex A. Counts, keys and the library's
own names only: no case id, Our Ref, plate, VIN, name or price.

One run at a time (promotion.OneAtATime, review-4d L3): Reload clicks
during a run share the next run instead of each starting their own.
"""
from fastapi import APIRouter, Depends

from app.auth.core import CurrentUser
from app.auth.deps import require_admin
from app.parts import promotion
from app.reports.db import SessionLocal

router = APIRouter(tags=["promotion"])


def _report() -> dict:
    db = SessionLocal()
    try:
        return promotion.candidates(db)
    finally:
        # Reads only: nothing to keep.
        db.rollback()
        db.close()


# This report's own runs (review-sb4 N2: never another report's).
_one_report = promotion.OneAtATime(_report)


@router.get("/admin/promotion-candidates")
def promotion_candidates(admin: CurrentUser = Depends(require_admin)) -> dict:
    # Admins only, each request checked (require_admin) before it waits.
    return _one_report()
