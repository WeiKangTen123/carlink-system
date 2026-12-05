"""Small batch 4 -- offline: TestClient, a scratch database and storage, no
AI call.

Fix 1, review-sb3 N5: #87's hold ignored the side. A car map part's row
with no side held its wording's line on BOTH sides (prefill.car_map_holds,
tested with _covered), while batch 3's strict rule (_kit_line_for_unsided)
says a line on the other side never stands for a part the AI placed on a
side. So it held one way only: a bracket the AI placed on the right, its
own row priced 50.00 by a person --
  - priced before the bumper was added: one line (450.00), the bumper
    kit's "Front bumper side bracket LH" held by the right bracket's row;
  - the bumper first, or both filed together: two lines (498.00).
Now a row with no side of a part placed on a side holds only that side's
line and the line with no side (car_map_covers): 498.00 in every order. A
part with no side at all ("... (side undetermined)", the absorber) still
holds both sides' line.

  1. the review's probe q8, in its three orders: two bracket lines, the
     same total, the person's 50.00 kept; the side confirmed later: the
     same;
  2. what the hold still does: the kit's line on the part's own side (a
     kit with "... RH" only: held, one line) -- and the other way, a
     bracket placed left with that kit: its row and the kit's RH, as when
     filed together; the kit's line with no side; a bracket placed left
     with the "... LH" kit (#87's M2); a "(side undetermined)" bracket and
     the absorber (either side, as before);
  3. the right bracket removed (its row waits, "check") and added back,
     removed before the bumper came, and a confirmed right bracket whose
     row a person worded with no side;
  4. the bumper's fittings checklist through the case page: the kit's LH
     line unticked is offered again (it was never offered while the right
     bracket's row existed) and ticks back once; a bracket placed left
     still holds it; the right bracket's row holds a "... RH" kit line;
  5. car_map_holds / car_map_covers, row by row.

Fix 3, review-4d L3: GET /admin/promotion-candidates.
  6. the answer byte for byte as before (the old code kept here as the
     reference), with and without 4B's build, with merges, and with every
     IN list cut to 3 values (no statement then carries more than 3);
  7. the merged components' statuses read in one statement, not one per
     merge (the statement count doesn't grow with the merges); read only;
  8. one run at a time (promotion.OneAtATime): clicks during a run share
     the next run, never two at once, never an answer from before the
     click; every caller its own copy of the answer, the one who ran it
     too (review-sb4 N1); an error reaches everyone who waited; through
     the endpoint: admins only, and the same answer.

Review-sb4 L1, L2: the hold still disagreed with the sync's fold (a kit
line already in the table standing for the car map part) in two places,
so the order things were filed in changed the lines:
  9. L1, "Fog Lamp Cover (side undetermined)" priced before the left fog
     lamp came: its row held the lamp's own "Fog lamp cover LH" (one line,
     148.00; the lamp first, or both together, two, 180.00) -- now two in
     every order, and the lamp's checklist offers the line again; L2, a
     CONFIRMED bracket priced before the bumper came didn't hold the kit's
     bracket line with no side (the bracket charged twice, 50.00 + 58.00;
     the bumper first, or both together, one line) -- now one line in
     every order, and the bumper's checklist doesn't offer it; R-L1, a
     sided panel's line worded with no side (the RIGHT fog lamp's "Fog
     lamp cover") is on that panel's side: a LEFT cover, confirmed or
     placed, never stands for it, nor its row holds it -- two lines,
     180.00, in every order (was, confirmed: one).
Review-sb4 N2:
 10. two reports, each its own runs: one never gets the other's answer,
     nor waits on its runs.

    python scripts/test_small_batch_4.py

Makes, models, references, plates and names are made up.
"""

import json
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_small_batch_2 as S  # noqa: E402  (the made-up Zentoro books, Case, the case-page helpers)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import event, insert  # noqa: E402

from app.api.main import app  # noqa: E402
from app.config import settings  # noqa: E402
from app.parts import learned_links as LL  # noqa: E402
from app.parts import prefill  # noqa: E402
from app.parts import promotion as P  # noqa: E402
from app.parts.fittings import managed  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports.db import SessionLocal, engine  # noqa: E402
from app.reports.models import Component, ComponentAlias, PartObservation, PastAnnexLine, Report  # noqa: E402
from app.reports.taxonomy import OTHER_PART  # noqa: E402

T = S.T
check = T.check
TARSA, BUMPER, LBRACKET, RBRACKET, ABSORBER = S.TARSA, S.BUMPER, S.LBRACKET, S.RBRACKET, S.ABSORBER
LH_LINE, RH_LINE, UNSIDED_LINE, ABS_LINE = S.LH_LINE, S.RH_LINE, S.UNSIDED_LINE, S.ABS_LINE
UNDET_BRACKET = "Front Bumper Bracket (side undetermined)"
# Four more made-up Zentoro books (2 past cases each): Vira's bumper kit
# has the right side bracket only ("... RH", 62); Oslo's a bracket line with
# no side (58); Fenwa's left fog lamp kit its own cover line ("Fog lamp
# cover LH", 40); Garvo's RIGHT fog lamp kit its cover line worded with no
# side ("Fog lamp cover", 40). (A book with both sides gives the side-less
# bumper ONE line, on the side most cases had: the history merges them --
# review-sb3 L1.)
VIRA, OSLO, FENWA, GARVO = "Vira", "Oslo", "Fenwa", "Garvo"
LAMP, UNDET_COVER, LCOVER = "Left Fog Lamp", "Fog Lamp Cover (side undetermined)", "Left Fog Lamp Cover"
RLAMP = "Right Fog Lamp"
COVER_LINE, COVER_LH = "Fog lamp cover", "Fog lamp cover LH"


def unconfirmed(part: str = RBRACKET, condition: str = "Cracked") -> dict:
    """A bracket whose side the pipeline inferred and no person confirmed
    (prefill.side_unconfirmed): its own row is worded with no side."""
    return {**S.item(part, condition), "side_inferred": True, "human_verified": False}


def brackets(items) -> list[tuple]:
    """(wording, source part, estimate, stale) of every bracket line, any
    side or none, in Annex A order."""
    return [(r["part_name"], r.get("source_part"), r.get("workshop_est"), bool(r.get("stale"))) for r in items
            if prefill.line_key(r.get("part_name") or "")[0] == prefill.line_key(UNSIDED_LINE)[0]]


def live_brackets(items) -> list[tuple]:
    return [b for b in brackets(items) if not b[3]]


def total(case: "S.Case"):
    return case.annex.get("total_adjusted_cost")


def add_more_books() -> None:
    db = SessionLocal()
    try:
        if db.query(PastAnnexLine).filter(PastAnnexLine.model.in_((VIRA, OSLO, FENWA, GARVO))).first() is not None:
            return
        books = {
            VIRA: (("Front bumper", "Torn", 1, "list", 400.0), (RH_LINE, "Necessary", 1, "list", 62.0)),
            OSLO: (("Front bumper", "Torn", 1, "list", 400.0), (UNSIDED_LINE, "Necessary", 1, "list", 58.0)),
            FENWA: (("Fog lamp LH", "Cracked", 1, "list", 150.0), (COVER_LH, "Necessary", 1, "list", 40.0)),
            GARVO: (("Fog lamp RH", "Cracked", 1, "list", 150.0), (COVER_LINE, "Necessary", 1, "list", 40.0)),
        }
        for model, lines in books.items():
            for ref in (f"CL 98{model[:1]}01", f"CL 98{model[:1]}02"):
                for item, cond, qty, sec, est in lines:
                    db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=S.MAKE, model=model,
                                         make_model_raw=f"{S.MAKE} {model}", item=item, item_key=normalise_item(item),
                                         family=family_of(item), condition=cond, qty=qty, section=sec,
                                         workshop_est=est * qty, adjusted_cost=round(est * qty * 0.8, 2),
                                         origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


KIT_LH = (LH_LINE, BUMPER, 60.0, False)
MINE = (UNSIDED_LINE, RBRACKET, 50.0, False)


# ============================================================ 1 (the review's q8)


def section_q8() -> None:
    print("\n1. review-sb3 N5, probe q8: a bracket the AI placed RIGHT, its row priced 50.00, and the bumper "
          "(kit 'Front bumper side bracket LH' only)")
    a = S.Case(TARSA, [unconfirmed()])
    a.type_price(UNSIDED_LINE, 50.0)
    rows = a.add(S.item(BUMPER, "Torn"))
    check(sorted(brackets(rows)) == sorted([MINE, KIT_LH]),
          "A. priced before the bumper was added: the bracket's 50.00 AND the kit's LH 60.00 -- its row with no side "
          "no longer holds the other side's line (was: one line, 450.00)", (brackets(rows), total(a)))

    b = S.Case(TARSA, [S.item(BUMPER, "Torn")])
    b.add(unconfirmed())
    b.type_price(UNSIDED_LINE, 50.0)
    c = S.Case(TARSA, [S.item(BUMPER, "Torn"), unconfirmed()])
    c.type_price(UNSIDED_LINE, 50.0)
    check(sorted(brackets(b.items)) == sorted(brackets(c.items)) == sorted([MINE, KIT_LH]),
          "B. the bumper first, C. filed together: the same two lines, as before", (brackets(b.items),
                                                                                    brackets(c.items)))
    check(total(a) == total(b) == total(c) == 498.0,
          "the same total in every order: 498.00 (was A 450.00, B and C 498.00)", (total(a), total(b), total(c)))
    rows = a.sync()
    check(sorted(brackets(rows)) == sorted([MINE, KIT_LH]) and total(a) == 498.0,
          "A, the next sync (Prefill): the same, nothing deleted or moved", brackets(rows))

    for d in a.damage:
        if d["part"] == RBRACKET:
            d.update(human_verified=True, side_inferred=False)
    rows = a.sync()
    check(sorted(brackets(rows)) == sorted([MINE, KIT_LH]),
          "A, the side then confirmed (right): the same two lines (was: one)", brackets(rows))


# ============================================================ 2 (what the hold still does)


def section_kept() -> None:
    print("\n2. what the hold still does")
    add_more_books()
    vira = S.Case(VIRA, [unconfirmed()])
    vira.type_price(UNSIDED_LINE, 50.0)
    rows = vira.add(S.item(BUMPER, "Torn"))
    together = S.Case(VIRA, [S.item(BUMPER, "Torn"), unconfirmed()])
    check(brackets(rows) == [MINE] and brackets(together.items) == [(RH_LINE, BUMPER, 62.0, False)],
          "the kit's line on the part's own side (Vira: '... RH'): the right bracket's row holds it -- one line, as "
          "before; filed together, the kit's RH stands for it (batch 3): one line too", (brackets(rows),
                                                                                         brackets(together.items)))
    left = S.Case(VIRA, [unconfirmed(LBRACKET)])
    left.type_price(UNSIDED_LINE, 50.0)
    rows = left.add(S.item(BUMPER, "Torn"))
    together = S.Case(VIRA, [S.item(BUMPER, "Torn"), unconfirmed(LBRACKET)])
    check(sorted(brackets(rows)) == sorted([(UNSIDED_LINE, LBRACKET, 50.0, False), (RH_LINE, BUMPER, 62.0, False)])
          and len(live_brackets(together.items)) == 2,
          "the same the other way: a bracket placed LEFT priced first, the Vira bumper added -- its row and the "
          "kit's RH, as when filed together (was: its row alone)", (brackets(rows), brackets(together.items)))

    oslo = S.Case(OSLO, [unconfirmed()])
    oslo.type_price(UNSIDED_LINE, 50.0)
    rows = oslo.add(S.item(BUMPER, "Torn"))
    check(brackets(rows) == [MINE],
          "the kit's bracket line has no side (Oslo): the right bracket's row holds it -- one line, as before",
          brackets(rows))

    left = S.Case(TARSA, [unconfirmed(LBRACKET)])
    left.type_price(UNSIDED_LINE, 50.0)
    rows = left.add(S.item(BUMPER, "Torn"))
    check(brackets(rows) == [(UNSIDED_LINE, LBRACKET, 50.0, False)],
          "a bracket placed LEFT (#87's M2): its row holds the kit's LH line -- one line, as before", brackets(rows))

    undet = S.Case(TARSA, [S.item(UNDET_BRACKET)])
    undet.type_price(UNSIDED_LINE, 50.0)
    rows = undet.add(S.item(BUMPER, "Torn"))
    check(brackets(rows) == [(UNSIDED_LINE, UNDET_BRACKET, 50.0, False)],
          "'Front Bumper Bracket (side undetermined)' (no side to keep to): its row holds the kit's LH line -- one "
          "line, as before", brackets(rows))

    absorber = S.Case(TARSA, [S.item(ABSORBER)])
    absorber.type_price(ABS_LINE, 95.0)
    rows = absorber.add(S.item(BUMPER, "Torn"))
    check(S.held(rows) == [(ABSORBER, 95.0, False)],
          "the absorber (a part with no side): its row holds the kit's absorber line -- one line, as before",
          S.held(rows))


# ============================================================ 3 (removed and back; a confirmed side)


def section_removed() -> None:
    print("\n3. the right bracket removed and added back; a confirmed right bracket worded with no side")
    case = S.Case(TARSA, [unconfirmed()])
    case.type_price(UNSIDED_LINE, 50.0)
    case.add(S.item(BUMPER, "Torn"))
    rows = case.remove(RBRACKET)
    row = S.waiting(rows, UNSIDED_LINE)
    check(sorted(brackets(rows)) == sorted([(UNSIDED_LINE, RBRACKET, 50.0, True), KIT_LH])
          and S.state(case, row) == "check",
          "removed: its 50.00 row waits ('check', never deleted); the kit's LH line stays beside it", brackets(rows))
    rows = case.add(unconfirmed())
    check(sorted(brackets(rows)) == sorted([MINE, KIT_LH]) and total(case) == 498.0,
          "added back: its own row again, the kit's LH -- the same two lines as filed in any order", brackets(rows))

    # Removed BEFORE the bumper came: the waiting row no longer keeps the
    # left bracket's line out of the bumper's kit.
    case = S.Case(TARSA, [unconfirmed()])
    case.type_price(UNSIDED_LINE, 50.0)
    case.remove(RBRACKET)
    rows = case.add(S.item(BUMPER, "Torn"))
    check(sorted(brackets(rows)) == sorted([(UNSIDED_LINE, RBRACKET, 50.0, True), KIT_LH]),
          "removed, then the bumper added: the waiting row and the kit's LH (was: the waiting row alone)",
          brackets(rows))

    case = S.Case(TARSA, [S.item(RBRACKET)])
    for r in case.items:
        if r["part_name"] == RH_LINE:
            r.update(part_name=UNSIDED_LINE, workshop_est=50.0, origin="typed", price_source="typed")
    case.sync()
    rows = case.add(S.item(BUMPER, "Torn"))
    check(sorted(brackets(rows)) == sorted([MINE, KIT_LH]),
          "a CONFIRMED right bracket whose row a person worded with no side (50.00): the kit's LH line prints "
          "beside it (was: held by it)", brackets(rows))


# ============================================================ 4 (the checklist)


def untick(client, rid, wording, part=BUMPER) -> list[dict]:
    """A person unticks `wording` under `part` on its checklist (PUT
    .../fittings/{i}): every other line shown ticked stays."""
    shown = [{"name": x["part_name"], "qty": x.get("qty") or 1, "condition": x.get("condition") or "Necessary",
              "nett": bool(x.get("is_net_item")), "line_id": x.get("line_id")}
             for x in T.annex(client, rid) if managed(x, prefill._part_key(part)) and x["part_name"] != wording]
    r = client.put(f"/reports/{rid}/fittings/{S.index_of(client, rid, part)}", json={"lines": shown})
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def lines(items) -> list[tuple]:
    """(wording, source part) of every live bracket line: through the case
    page a new line takes the person's own price for its wording (Stage 1's
    price choice), so the price isn't what is checked here."""
    return sorted(b[:2] for b in live_brackets(items))


def section_checklist(admin) -> None:
    print("\n4. the bumper's fittings checklist (the case page)")
    rid = S.filed(admin, TARSA, [unconfirmed()])
    S.api_price(admin, rid, UNSIDED_LINE, 50.0)
    rows = S.api_add(admin, rid, BUMPER, "Torn")
    first = S.offered(admin, rid)
    check(lines(rows) == sorted([MINE[:2], KIT_LH[:2]]) and LH_LINE not in first,
          "the bracket placed right priced 50.00, the bumper added: its row and the kit's LH line (on Annex A, so "
          "not offered)", (brackets(rows), first))
    rows = untick(admin, rid, LH_LINE)
    names = S.offered(admin, rid)
    check(lines(rows) == [MINE[:2]] and LH_LINE in names,
          "the LH line unticked under the bumper: it goes, and the checklist offers it again (was: never offered "
          "while the right bracket's row existed, so it could never be ticked back)", (brackets(rows), names))
    S.tick_all(admin, rid, [LH_LINE])
    rows = T.annex(admin, rid)
    check(lines(rows) == sorted([MINE[:2], KIT_LH[:2]]) and MINE in brackets(rows),
          "ticked again: the LH line is back, once, beside the bracket's own 50.00", brackets(rows))

    # A bracket placed LEFT: its row holds the LH line (review-sb2 N1, M2).
    rid = S.filed(admin, TARSA, [unconfirmed(LBRACKET)])
    S.api_price(admin, rid, UNSIDED_LINE, 50.0)
    rows = S.api_add(admin, rid, BUMPER, "Torn")
    names = S.offered(admin, rid)
    check(lines(rows) == [(UNSIDED_LINE, LBRACKET)] and LH_LINE not in names and len(names) > 0,
          "a bracket placed LEFT instead: its row holds the LH line -- one line, and the checklist doesn't offer "
          "it (as before); its other lines still", (brackets(rows), names))

    # Vira (kit '... RH'): the right bracket's row holds the RH line.
    add_more_books()
    rid = S.filed(admin, VIRA, [unconfirmed()])
    S.api_price(admin, rid, UNSIDED_LINE, 50.0)
    rows = S.api_add(admin, rid, BUMPER, "Torn")
    names = S.offered(admin, rid)
    check(lines(rows) == [MINE[:2]] and RH_LINE not in names,
          "Vira, the bracket placed right: its row holds the kit's RH line -- one line, never offered",
          (brackets(rows), names))


# ============================================================ 5 (unit)


def row(part_name: str, source: str | None) -> dict:
    return {"part_name": part_name, "source_part": source}


def section_unit() -> None:
    print("\n5. car_map_holds / car_map_covers, row by row")
    cases = [
        # (row wording, its part, line asked, held?)
        (UNSIDED_LINE, RBRACKET, LH_LINE, False),
        (UNSIDED_LINE, RBRACKET, RH_LINE, True),
        (UNSIDED_LINE, RBRACKET, UNSIDED_LINE, True),
        (UNSIDED_LINE, LBRACKET, LH_LINE, True),
        (UNSIDED_LINE, LBRACKET, RH_LINE, False),
        (UNSIDED_LINE, UNDET_BRACKET, LH_LINE, True),
        (UNSIDED_LINE, UNDET_BRACKET, RH_LINE, True),
        (UNSIDED_LINE, UNDET_BRACKET, UNSIDED_LINE, True),
        (ABS_LINE, ABSORBER, ABS_LINE, True),
        (RH_LINE, RBRACKET, RH_LINE, True),
        (RH_LINE, RBRACKET, LH_LINE, False),
        # review-sb4 L2 (was False): a live line with no side stands for a
        # part on a confirmed side (the sync's fold, _covered), so the
        # part's row with a side holds that line too, or the order filed
        # decides whether the bracket is charged once or twice.
        (RH_LINE, RBRACKET, UNSIDED_LINE, True),
        (LH_LINE, RBRACKET, LH_LINE, True),  # a person's own wording wins (review-sb3 N4's row)
        (UNSIDED_LINE, BUMPER, LH_LINE, False),  # not a car map part's row
        (UNSIDED_LINE, None, LH_LINE, False),  # a hand line
    ]
    wrong = [(w, src, line, want) for w, src, line, want in cases
             if prefill.car_map_covers(line, prefill.car_map_holds([row(w, src)])) is not want]
    check(not wrong, f"{len(cases)} rows: held on the part's side or no side; either side for a part with no side; "
                     "a row with a side, its side and no side; another part's row or a hand line never", wrong)
    # review-sb4 L1: the panel's side (car_map_covers' panel_side). A part
    # with no side holds a line on either side of a panel with no side (the
    # bumper's), never a sided panel's own line on a side. R-L1: a sided
    # panel's line worded with no side is on the panel's side all the same.
    panel = [
        # (row wording, its part, line asked, the panel's side, held?)
        (COVER_LINE, UNDET_COVER, COVER_LH, "Left", False),  # the left lamp's own cover line
        (COVER_LINE, UNDET_COVER, COVER_LH, None, True),  # a panel with no side
        # review-sb4 R-L1 (was True): the left lamp's "Fog lamp cover", no
        # side in its wording, is the left lamp's cover all the same -- the
        # fold never lets an undetermined part take it (_kit_line_for_unsided
        # reads it on the lamp's side: _panel_key), so the hold mustn't.
        (COVER_LINE, UNDET_COVER, COVER_LINE, "Left", False),
        (COVER_LINE, UNDET_COVER, COVER_LINE, None, True),  # a panel with no side: either side
        (UNSIDED_LINE, UNDET_BRACKET, LH_LINE, None, True),  # the bumper's "... LH"
        (COVER_LINE, LCOVER, COVER_LH, "Left", True),  # placed left: its side's line, whatever the panel
        (COVER_LH, LCOVER, COVER_LH, "Left", True),
        (COVER_LH, LCOVER, COVER_LINE, "Left", True),  # the left lamp's line with no side: on the left
        (COVER_LH, LCOVER, COVER_LINE, None, True),  # a panel with no side: the line with no side (L2)
        (COVER_LH, LCOVER, COVER_LINE, "Right", False),  # R-L1: the RIGHT lamp's "Fog lamp cover" is its own
        (COVER_LINE, LCOVER, COVER_LINE, "Right", False),  # ... also for a cover placed left, not confirmed
        (ABS_LINE, ABSORBER, ABS_LINE, None, True),
    ]
    wrong = [(w, src, line, side, want) for w, src, line, side, want in panel
             if prefill.car_map_covers(line, prefill.car_map_holds([row(w, src)]), side) is not want]
    check(not wrong, f"{len(panel)} rows with the panel's side: a part with no side never holds a sided panel's own "
                     "line (review-sb4 L1); a sided panel's line with no side is on its side (R-L1); everything "
                     "else as above", wrong)
    held = prefill.car_map_holds([row(UNSIDED_LINE, RBRACKET), row(UNSIDED_LINE, LBRACKET)])
    check(prefill.car_map_covers(LH_LINE, held) and prefill.car_map_covers(RH_LINE, held),
          "two brackets' rows with no side, left and right: each side's line held by its own", sorted(held, key=str))


# ============================================================ 9 (review-sb4 L1, L2: hold and fold agree)


def covers(items) -> list[tuple]:
    """(wording, source part, estimate, stale) of every fog lamp cover line."""
    return sorted((r["part_name"], r.get("source_part"), r.get("workshop_est"), bool(r.get("stale"))) for r in items
                  if prefill.line_key(r.get("part_name") or "")[0] == prefill.line_key(COVER_LINE)[0])


def section_hold_and_fold(admin) -> None:
    print("\n9. review-sb4 L1, L2, R-L1: the hold mirrors the fold -- the same lines in every order")
    add_more_books()
    # L1: "Fog Lamp Cover (side undetermined)" (a part with no side) and the
    # left fog lamp, whose kit has its own "Fog lamp cover LH" (Fenwa).
    mine = (COVER_LINE, UNDET_COVER, 35.0, False)
    kit = (COVER_LH, LAMP, 40.0, False)
    a = S.Case(FENWA, [S.item(UNDET_COVER)])
    a.type_price(COVER_LINE, 35.0)
    rows = a.add(S.item(LAMP))
    check(covers(rows) == sorted([mine, kit]),
          "L1 A. the undetermined cover priced 35.00, then the left fog lamp: its row AND the lamp's own 'Fog lamp "
          "cover LH' (was: one line, 148.00 -- the undetermined cover's row held the left lamp's cover line)",
          (covers(rows), total(a)))
    b = S.Case(FENWA, [S.item(LAMP)])
    b.add(S.item(UNDET_COVER))
    b.type_price(COVER_LINE, 35.0)
    c = S.Case(FENWA, [S.item(LAMP), S.item(UNDET_COVER)])
    c.type_price(COVER_LINE, 35.0)
    check(covers(b.items) == covers(c.items) == sorted([mine, kit]) and total(a) == total(b) == total(c) == 180.0,
          "L1 B. the lamp first, C. filed together: the same two lines; 180.00 in every order",
          (covers(b.items), covers(c.items), total(a), total(b), total(c)))
    rows = a.sync()
    check(covers(rows) == sorted([mine, kit]) and total(a) == 180.0, "L1 A, the next sync: the same",
          covers(rows))

    # The checklist (the case page): the undetermined cover's row no longer
    # hides the left lamp's cover line.
    rid = S.filed(admin, FENWA, [S.item(UNDET_COVER)])
    S.api_price(admin, rid, COVER_LINE, 35.0)
    rows = S.api_add(admin, rid, LAMP)
    found = sorted(x[:2] for x in covers(rows) if not x[3])
    check(found == sorted([mine[:2], kit[:2]]), "L1 through the case page: the same two lines", covers(rows))
    rows = untick(admin, rid, COVER_LH, part=LAMP)
    names = S.offered(admin, rid, part=LAMP)
    check(sorted(x[:2] for x in covers(rows) if not x[3]) == [mine[:2]] and COVER_LH in names,
          "L1, the lamp's 'Fog lamp cover LH' unticked: offered again on the lamp's checklist (was: hidden while the "
          "undetermined cover's row existed)", (covers(rows), names))

    # L2: a CONFIRMED bracket and the bumper kit's bracket line with no
    # side (Oslo, 58.00): the sync's fold lets that line stand for the
    # bracket, so the bracket's row holds it too.
    for part, wording in ((RBRACKET, RH_LINE), (LBRACKET, LH_LINE)):
        own = (wording, part, 50.0, False)
        kit_line = (UNSIDED_LINE, BUMPER, 58.0, False)
        a = S.Case(OSLO, [S.item(part)])
        a.type_price(wording, 50.0)
        rows_a = a.add(S.item(BUMPER, "Torn"))
        b = S.Case(OSLO, [S.item(BUMPER, "Torn")])
        rows_b = b.add(S.item(part))
        c = S.Case(OSLO, [S.item(BUMPER, "Torn"), S.item(part)])
        check(live_brackets(rows_a) == [own] and live_brackets(rows_b) == live_brackets(c.items) == [kit_line],
              f"L2, {part} confirmed: ONE bracket line in every order -- priced first, its own 50.00 holds the kit's "
              "'Front bumper side bracket' (was: both, the bracket charged twice: 50.00 + 58.00); the bumper first "
              "or filed together, the kit's line stands for it", (brackets(rows_a), brackets(rows_b),
                                                                  brackets(c.items)))
        rows_a = a.sync()
        check(live_brackets(rows_a) == [own], f"L2, {part}: the next sync, the same one line", brackets(rows_a))

    rid = S.filed(admin, OSLO, [S.item(RBRACKET)])
    S.api_price(admin, rid, RH_LINE, 50.0)
    rows = S.api_add(admin, rid, BUMPER, "Torn")
    names = S.offered(admin, rid)
    check(lines(rows) == [(RH_LINE, RBRACKET)] and UNSIDED_LINE not in names and len(names) > 0,
          "L2 through the case page: one bracket line, and the bumper's checklist doesn't offer the kit's bracket "
          "line (ticked, it charged the bracket twice); its other lines still", (brackets(rows), names))

    # R-L1: a sided panel's line worded with no side is that panel's side
    # (_panel_key): the RIGHT fog lamp's kit "Fog lamp cover" (Garvo) is
    # the right lamp's cover, never a LEFT cover's line.
    def price_of(case, part, est):
        row = next((r for r in case.items if r.get("source_part") == part and not r.get("stale")), None)
        if row is not None:
            row.update(workshop_est=est, origin="typed", price_source="typed", prefilled=False)
        return case.sync()

    kit_r = (COVER_LINE, RLAMP, 40.0, False)
    for label, cover, wording in (("confirmed", S.item(LCOVER), COVER_LH),
                                  ("placed left, not confirmed", unconfirmed(LCOVER), COVER_LINE)):
        own = (wording, LCOVER, 35.0, False)
        a = S.Case(GARVO, [dict(cover)])
        price_of(a, LCOVER, 35.0)
        a.add(S.item(RLAMP))
        b = S.Case(GARVO, [S.item(RLAMP)])
        b.add(dict(cover))
        price_of(b, LCOVER, 35.0)
        c = S.Case(GARVO, [S.item(RLAMP), dict(cover)])
        price_of(c, LCOVER, 35.0)
        check(covers(a.items) == covers(b.items) == covers(c.items) == sorted([own, kit_r])
              and total(a) == total(b) == total(c) == 180.0,
              f"R-L1, a LEFT cover {label} and the RIGHT fog lamp (kit 'Fog lamp cover', no side): two lines, 180.00, "
              "in every order -- the cover's own and the right lamp's (was: one line for two covers, 148.00 when "
              "the cover was priced first, else 152.00)", (covers(a.items), covers(b.items), covers(c.items),
                                             total(a), total(b), total(c)))

    rid = S.filed(admin, GARVO, [S.item(LCOVER)])
    S.api_price(admin, rid, COVER_LH, 35.0)
    rows = S.api_add(admin, rid, RLAMP)
    found = sorted(x[:2] for x in covers(rows) if not x[3])
    check(found == sorted([(COVER_LH, LCOVER), kit_r[:2]]), "R-L1 through the case page: the same two lines",
          covers(rows))
    rows = untick(admin, rid, COVER_LINE, part=RLAMP)
    names = S.offered(admin, rid, part=RLAMP)
    check(sorted(x[:2] for x in covers(rows) if not x[3]) == [(COVER_LH, LCOVER)] and COVER_LINE in names,
          "R-L1, the right lamp's 'Fog lamp cover' unticked: offered again on its checklist (the left cover's row "
          "doesn't hold it)", (covers(rows), names))


# ============================================================ fix 3: the old code, as the reference
# app/parts/promotion.py at master 0dc9adb, word for word (review-4d L3:
# one statement per merge in _folds, IN lists not chunked).


def old_cases_with(db, keys):
    signed = P.select(Report.id).where(Report.status == P.SIGNED_OFF)
    holding = P.select(PartObservation.report_id).where(PartObservation.component_key.in_(keys)).distinct()
    rows: list = []
    query = (db.query(*P._COLUMNS)
             .filter(PartObservation.report_id.in_(signed), PartObservation.report_id.in_(holding))
             .order_by(PartObservation.report_id, PartObservation.id).yield_per(LL.READ_CHUNK))
    for row in query:
        if rows and row.report_id != rows[0].report_id:
            yield rows
            rows = []
        rows.append(row)
    if rows:
        yield rows


def old_component_links(db, build_id, keys):
    from app.reports.models import LearnedLink

    if not build_id or not keys:
        return {}
    by_key = {f"component:{k}": k for k in keys}
    rows = (db.query(LearnedLink)
            .filter(LearnedLink.build_id == build_id, LearnedLink.kind == LL.PART, LearnedLink.chosen.is_(True),
                    LearnedLink.companion_cases > 0, LearnedLink.companion.in_(sorted(by_key)))
            .order_by(LearnedLink.passes.desc(), LearnedLink.wilson_low.desc(), LearnedLink.companion_weight.desc(),
                      LearnedLink.trigger_cases.desc(), LearnedLink.id))
    best: dict = {}
    for r in rows:
        best.setdefault(by_key[r.companion], r)
    triggers = {r.trigger for r in best.values()}
    names, wordings = LL._live_texts(db, triggers)
    prints = LL._removed_prints(db) if triggers else set()
    comps = LL._component_names(db, {t[len("component:"):] for t in triggers if t.startswith("component:")})
    return {key: {
        "level": r.level,
        "context": {"make": r.make, "model_key": r.model_key, "body_type": r.body_type, "impact_end": r.impact_end},
        "trigger": LL.label(r.trigger, names, wordings, comps, prints),
        "hit": r.hit,
        "trigger_weight": round(r.trigger_weight, 2),
        "companion_weight": round(r.companion_weight, 2),
        "signers": r.signers,
        "wilson_low": round(r.wilson_low, 4),
        "passes": bool(r.passes),
        "kind": r.kind,
        "why_not": list(r.why_not or []),
    } for key, r in best.items()}


def old_folds(db, keys):
    out = {}
    for source, target in (db.query(ComponentAlias.source_key, ComponentAlias.target_key)
                           .filter(ComponentAlias.kind == "merged", ComponentAlias.active.is_(True),
                                   ComponentAlias.target_key.in_(sorted(keys)), ComponentAlias.source_key.isnot(None))):
        merged = db.query(Component.status).filter(Component.key == source).scalar()
        if merged == P.C.MERGED and source not in keys:
            out[source] = target
    return out


class Patched:
    """Module attributes swapped for the block, put back after."""

    def __init__(self, module, **values):
        self.module, self.values, self.saved = module, values, {}

    def __enter__(self):
        for name, value in self.values.items():
            self.saved[name] = getattr(self.module, name)
            setattr(self.module, name, value)
        return self

    def __exit__(self, *exc):
        for name, value in self.saved.items():
            setattr(self.module, name, value)


OLD = {"_folds": old_folds, "_cases_with": old_cases_with, "component_links": old_component_links}


class Statements:
    """The statements this thread sends while open: how many, the writes,
    and the longest IN (...) list."""

    def __enter__(self):
        self.n, self.writes, self.longest_in, self.tid = 0, [], 0, threading.get_ident()
        event.listen(engine, "before_cursor_execute", self.seen)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self.seen)

    def seen(self, conn, cursor, statement, params, context, many):
        if threading.get_ident() != self.tid:
            return
        self.n += 1
        if statement.lstrip().split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE",
                                                             "DROP", "ALTER"):
            self.writes.append(statement[:80])
        for found in P_IN.findall(statement):
            self.longest_in = max(self.longest_in, found.count("?"))


P_IN = __import__("re").compile(r"\bIN \(((?:\?, )*\?)\)")
NOW = datetime(2026, 11, 30, 12)
AREAS = {"rear": ["Rear Bumper", "Left Tail Lamp", "Right Tail Lamp", "Boot Lid"],
         "front": ["Front Bumper", "Bonnet", "Left Head Lamp", "Right Head Lamp"],
         "side": ["Left Front Door", "Right Front Door", "Left Front Fender", "Right Front Fender"]}


def volume(tag: str, n_cases: int, n_comps: int, n_merged: int, seed: int = 11) -> list[str]:
    """Made-up signed-off cases and learned components, as probe_volume
    makes them (review-4d), plus the merge edges: an inactive merge, a
    merge whose source isn't marked merged, a merge from an approved
    component, a seed. Returns the approved keys."""
    import random

    rng = random.Random(seed)
    comps = [f"c-{tag}{i:014x}" for i in range(n_comps)]
    merged = [f"m-{tag}{i:014x}" for i in range(n_merged)]
    odd = {"inactive": f"m-{tag}inactive00001", "pending": f"m-{tag}pending000001", "seed": f"c-{tag}seed000000001"}
    db = SessionLocal()
    try:
        rows = []
        for i, key in enumerate(comps):
            rows.append({"key": key, "name": f"learned thing {tag} {i}", "wording_key": f"learned thing {tag} {i}",
                         "firm_wording": f"Learned thing {tag} {i}", "kind": ("part", "panel", "fitting")[i % 3],
                         "side_rule": ("none", "sided")[i % 2], "area": ("rear", "side", "front", None)[i % 4],
                         "zones": {}, "parent_key": ("rear-bumper", None)[i % 5 == 4], "status": "approved",
                         "source": "person"})
        for i, key in enumerate(merged):
            rows.append({"key": key, "name": f"merged thing {tag} {i}", "wording_key": f"merged thing {tag} {i}",
                         "firm_wording": f"Merged thing {tag} {i}", "kind": "part", "side_rule": "none", "area": "rear",
                         "zones": {}, "parent_key": "rear-bumper", "status": "merged", "source": "person"})
        for name, key in odd.items():
            rows.append({"key": key, "name": f"{name} thing {tag}", "wording_key": f"{name} thing {tag}",
                         "firm_wording": f"{name} thing {tag}", "kind": "part", "side_rule": "none", "area": "rear",
                         "zones": {}, "parent_key": "rear-bumper",
                         "status": {"inactive": "merged", "pending": "pending", "seed": "approved"}[name],
                         "source": "seed" if name == "seed" else "person"})
        db.execute(insert(Component), rows)
        aliases = [{"source_key": m, "target_key": comps[i % n_comps], "kind": "merged", "active": True,
                    "text": f"merged thing {tag} {i}", "wording_key": f"merged thing {tag} {i}"}
                   for i, m in enumerate(merged)]
        aliases += [{"source_key": odd["inactive"], "target_key": comps[0], "kind": "merged", "active": False,
                     "text": "inactive", "wording_key": "inactive"},
                    {"source_key": odd["pending"], "target_key": comps[1], "kind": "merged", "active": True,
                     "text": "pending", "wording_key": "pending"},
                    {"source_key": comps[2], "target_key": comps[3], "kind": "merged", "active": True,
                     "text": "approved", "wording_key": "approved"}]
        db.execute(insert(ComponentAlias), aliases)
        reports, obs = [], []
        pool = comps + merged + list(odd.values())
        for c in range(n_cases):
            rid = f"sb4{tag}{c:06d}"
            end = rng.choice(list(AREAS))
            signed = NOW - timedelta(days=rng.choice([rng.uniform(2, 500), rng.uniform(600, 900)]))
            reports.append({"id": rid, "status": "Signed Off" if c % 17 else "intake", "reporter_chat_id": "dashboard",
                            "data": {"report_id": f"REF {tag} {c}"}, "photo_paths": []})
            base = {"report_id": rid, "signed_off_at": signed, "signed_by": f"acct-{rng.randint(0, 6)}",
                    "make": f"Make{rng.randint(0, 5)}", "model_key": "m", "body_type": "Sedan", "impact_end": end,
                    "vehicle_confirmed": c % 23 != 0, "impact_confirmed": True, "kind": "part", "version": 2,
                    "captured_at": NOW, "ai_drafted": c % 13 != 0}
            for p in AREAS[end]:
                side = "Left" if p.startswith("Left") else ("Right" if p.startswith("Right") else None)
                obs.append({**base, "part": p, "family": p.replace("Left ", "").replace("Right ", ""),
                            "other_name": None, "hit": None, "outcome": rng.choice(["kept", "kept", "removed"]),
                            "prompted": False, "how": "ai_read", "fittings": [], "area": end, "side": side,
                            "found_by": rng.choice([["overall"], [f"zone:{end}"], ["zone:left"], ["zone:right"]])})
            for _ in range(rng.randint(0, 3)):
                obs.append({**base, "part": OTHER_PART, "family": None, "other_name": "learned thing",
                            # a few common ones, so 4B links them (P2's links)
                            "component_key": rng.choice(pool[:4] if rng.random() < 0.6 else pool), "hit": None,
                            "outcome": "added",
                            "prompted": rng.random() < 0.2, "how": "hand_added", "fittings": [], "area": None,
                            "side": rng.choice([None, "Left", "Right"]), "found_by": []})
        db.execute(insert(Report), reports)
        db.execute(insert(PartObservation), obs)
        db.commit()
    finally:
        db.close()
    return comps


def answer(*, chunk: int | None = None, old: bool = False, **kw) -> tuple[str, "Statements"]:
    """candidates() as JSON text (the API's bytes, key order and all), with
    the old code or IN_CHUNK cut down; and the statements it sent."""
    swaps = {**(OLD if old else {}), **({"IN_CHUNK": chunk} if chunk else {})}
    db = SessionLocal()
    try:
        with Patched(P, **swaps), Statements() as st:
            out = P.candidates(db, now=NOW, **kw)
    finally:
        db.rollback()
        db.close()
    return json.dumps(out, ensure_ascii=False), st


def built() -> None:
    db = SessionLocal()
    try:
        LL.rebuild(db, now=NOW)
    finally:
        db.close()
    LL.wait_idle()


def section_same_answer() -> None:
    print("\n6. GET /admin/promotion-candidates: the same answer, byte for byte, as the old code")
    volume("a", 160, 24, 12)
    was = settings.learned_links_rebuild
    try:
        settings.learned_links_rebuild = "off"
        new, _ = answer()
        old, _ = answer(old=True)
        data = json.loads(new)
        check(new == old and data["components_total"] > 5 and any(c["merged_in"] for c in data["components"]),
              f"4B off: {len(new)} bytes, the same ({data['components_total']} components, merges counted)",
              (len(new), len(old)))
        settings.learned_links_rebuild = "on"
        built()
        new, st = answer()
        old, _ = answer(old=True)
        data = json.loads(new)
        linked = sum(1 for c in data["components"] if c["P2"].get("link"))
        check(new == old and data["learned_links"]["state"] == "built" and linked and data["links"],
              f"4B built: {len(new)} bytes, the same ({linked} components with a learned link, "
              f"{len(data['links'])} links)", (len(new), len(old)))
        check(not st.writes, "read only: not one write statement", st.writes)
        small, st3 = answer(chunk=3, top_links=1)
        ref, st_old = answer(old=True, top_links=1)
        check(small == ref and st3.longest_in <= 3 < st_old.longest_in,
              f"every IN list cut to 3 values: the same answer; no statement holds more than 3 (the old code's "
              f"longest: {st_old.longest_in})", (st3.longest_in, st_old.longest_in, small == ref))
        unchunked, _ = answer(top_links=1)
        check(unchunked == small, "... and the same as with IN lists of up to 500", len(unchunked))
    finally:
        settings.learned_links_rebuild = was


def section_statements() -> None:
    print("\n7. the merged components' statuses: one statement, not one per merge")
    was = settings.learned_links_rebuild
    try:
        settings.learned_links_rebuild = "on"
        built()
        _, before_new = answer()
        _, before_old = answer(old=True)
        volume("b", 40, 6, 30, seed=12)
        built()
        new, after_new = answer()
        old, after_old = answer(old=True)
        check(new == old, "with 30 more merges: still the same answer", (len(new), len(old)))
        check(after_new.n == before_new.n and after_old.n > before_old.n + 30,
              f"statements: {before_new.n} -> {after_new.n} with 30 more merges (the old code: {before_old.n} -> "
              f"{after_old.n}, one more per merge)", (before_new.n, after_new.n, before_old.n, after_old.n))
        check(not after_new.writes, "read only: no write statement", after_new.writes)
    finally:
        settings.learned_links_rebuild = was


def section_one_at_a_time(admin) -> None:
    print("\n8. one run at a time (promotion.OneAtATime)")
    state = {"runs": 0, "now": 0, "most": 0, "version": 0, "locked": []}
    gates: list[threading.Event] = []
    made: list[dict] = []  # each run's own answer, as compute() returned it
    lock = threading.Lock()

    def compute() -> dict:
        with lock:
            state["runs"] += 1
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
            seen = state["version"]
            gate = threading.Event()
            gates.append(gate)
        state["locked"].append(flight.lock.locked())
        gate.wait(10)
        with lock:
            state["now"] -= 1
        if state.get("fail"):
            raise RuntimeError("made-up failure")
        made.append({"version": seen, "run": len(gates)})
        return made[-1]

    flight = P.OneAtATime(compute)

    def started(n: int) -> None:
        deadline = time.monotonic() + 10
        while len(gates) < n and time.monotonic() < deadline:
            time.sleep(0.005)

    def waiting(n: int) -> None:
        """Until n callers wait on the next run (its go / done events)."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with flight.lock:
                nxt = flight.next
            if nxt is not None and len([t for t in callers if t.is_alive()]) >= n:
                return
            time.sleep(0.005)

    answers: dict[str, object] = {}

    def call(name: str) -> None:
        try:
            answers[name] = flight()
        except Exception as exc:
            answers[name] = exc

    first = threading.Thread(target=call, args=("first",), daemon=True)
    first.start()
    started(1)
    state["version"] = 1  # a sign-off saved while the first run goes
    callers = [threading.Thread(target=call, args=(f"click {i}",), daemon=True) for i in range(5)]
    for t in callers:
        t.start()
    waiting(5)
    time.sleep(0.05)
    check(state["runs"] == 1 and state["most"] == 1,
          "5 clicks during a run: no second run starts while it goes", dict(state))
    gates[0].set()
    started(2)
    time.sleep(0.05)
    check(state["runs"] == 2 and state["most"] == 1,
          "the run ends: ONE next run starts, for all 5 clicks (never two at once)", dict(state))
    gates[1].set()
    for t in [first, *callers]:
        t.join(10)
    clicks = [answers[f"click {i}"] for i in range(5)]
    check(answers["first"] == {"version": 0, "run": 1} and all(a == {"version": 1, "run": 2} for a in clicks),
          "the first caller gets its run's answer; the 5 clicks the next run's -- never one older than the click "
          "(it read the sign-off saved during the first run)", answers)
    check(len({id(a) for a in clicks}) == 5, "each click gets its own copy of the shared answer", [id(a) for a in clicks])
    mine = [answers["first"], *clicks]
    made[1]["version"] = 999  # the second run's own answer, changed
    check(not any(a is m for a in mine for m in made) and all(a == {"version": 1, "run": 2} for a in clicks),
          "every caller's answer is its own copy -- the one who ran it too: changing the run's answer changes no "
          "caller's (review-sb4 N1: the caller who ran it got the shared one)", [a is m for a in mine for m in made])
    check(not any(state["locked"]), "the hand-out lock is never held while a run reads", state["locked"])

    t = threading.Thread(target=call, args=("later",), daemon=True)
    t.start()
    started(3)
    gates[2].set()
    t.join(10)
    check(state["runs"] == 3 and answers["later"] == {"version": 1, "run": 3},
          "a click after the run ended: a new run (no cache)", answers["later"])

    state["fail"] = True
    first = threading.Thread(target=call, args=("failing",), daemon=True)
    first.start()
    started(4)
    callers = [threading.Thread(target=call, args=(f"fail {i}",), daemon=True) for i in range(2)]
    for c in callers:
        c.start()
    waiting(2)
    gates[3].set()
    started(5)
    gates[4].set()
    for c in [first, *callers]:
        c.join(10)
    errors = [answers[k] for k in ("failing", "fail 0", "fail 1")]
    check(all(isinstance(e, RuntimeError) for e in errors) and state["runs"] == 5,
          "a run that fails: its caller and everyone who waited on the next one get the error", errors)
    state["fail"] = False
    t = threading.Thread(target=call, args=("after",), daemon=True)
    t.start()
    started(6)
    gates[5].set()
    t.join(10)
    check(answers["after"] == {"version": 1, "run": 6} and flight.running is None and flight.next is None,
          "... and the next click runs again, nothing left waiting", answers["after"])

    # Through the endpoint: the same answer, one run at a time, admins only.
    real = P.candidates
    runs = {"n": 0, "now": 0, "most": 0}
    go = threading.Event()

    def slow(db, **kw):
        with lock:
            runs["n"] += 1
            runs["now"] += 1
            runs["most"] = max(runs["most"], runs["now"])
        if runs["n"] == 1:
            go.wait(10)
        try:
            return real(db, now=NOW, **kw)
        finally:
            with lock:
                runs["now"] -= 1

    bodies: list = []
    with Patched(P, candidates=slow):
        r = admin.get("/admin/promotion-candidates")
        reference = r.content
        runs.update(n=0, most=0)
        threads = [threading.Thread(target=lambda: bodies.append(admin.get("/admin/promotion-candidates")), daemon=True)
                   for _ in range(6)]
        for th in threads:
            th.start()
        deadline = time.monotonic() + 10
        while runs["n"] < 1 and time.monotonic() < deadline:
            time.sleep(0.005)
        time.sleep(0.3)
        go.set()
        for th in threads:
            th.join(30)
    direct, _ = answer()
    check(r.status_code == 200 and json.loads(reference) == json.loads(direct),
          "GET /admin/promotion-candidates: the report as candidates() gives it", r.status_code)
    check(len(bodies) == 6 and all(b.status_code == 200 and b.content == reference for b in bodies)
          and runs["most"] == 1 and runs["n"] <= 2,
          f"6 requests at once: {runs['n']} runs, never two at once; every answer the same bytes",
          (len(bodies), runs, [b.status_code for b in bodies]))
    for who, role in (("a staff account", "staff"), ("a plain account", "user")):
        with TestClient(app) as other:
            sign_in(other, role=role, name="Sam Staffer")
            check(other.get("/admin/promotion-candidates").status_code == 403, f"403 for {who}")
    with TestClient(app) as nobody:
        check(nobody.get("/admin/promotion-candidates").status_code == 401, "401 signed out")


# ============================================================ 10 (review-sb4 N2: each report its own runs)


def section_reports_apart() -> None:
    print("\n10. review-sb4 N2: two reports, each its own runs")
    gate, entered = threading.Event(), threading.Event()
    runs = {"a": 0, "b": 0}

    def report_a() -> dict:
        runs["a"] += 1
        entered.set()
        gate.wait(10)
        return {"report": "A", "run": runs["a"]}

    def report_b() -> dict:
        runs["b"] += 1
        return {"report": "B", "run": runs["b"]}

    a, b = P.OneAtATime(report_a), P.OneAtATime(report_b)
    out: dict[str, object] = {}

    def call(name: str, flight) -> None:
        try:
            out[name] = flight()
        except Exception as exc:
            out[name] = exc

    first = threading.Thread(target=call, args=("A first", a), daemon=True)
    first.start()
    entered.wait(10)
    click = threading.Thread(target=call, args=("A click", a), daemon=True)
    click.start()
    deadline = time.monotonic() + 5
    while a.next is None and time.monotonic() < deadline:  # the click waits on A's next run
        time.sleep(0.005)
    other = threading.Thread(target=call, args=("B", b), daemon=True)
    other.start()
    other.join(5)
    check(not other.is_alive() and out.get("B") == {"report": "B", "run": 1} and runs["a"] == 1,
          "another report called while this one runs, a click waiting on its next run: it runs at once and gets "
          "its own answer -- never this report's, never after this one's runs (was: one queue for every compute)",
          (out, runs, other.is_alive()))
    gate.set()
    for t in (first, click, other):
        t.join(10)
    check(out.get("A first") == {"report": "A", "run": 1} and out.get("A click") == {"report": "A", "run": 2},
          "this report's callers: its own runs' answers", out)
    check(all(f.running is None and f.next is None for f in (a, b)), "both left with nothing running or waiting")


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    S.add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_q8), ("2", section_kept), ("3", section_removed),
                         ("4", lambda: section_checklist(admin)), ("5", section_unit), ("6", section_same_answer),
                         ("7", section_statements), ("8", lambda: section_one_at_a_time(admin)),
                         ("9", lambda: section_hold_and_fold(admin)), ("10", section_reports_apart)):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
