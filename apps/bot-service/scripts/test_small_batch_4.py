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

    python scripts/test_small_batch_4.py

Makes, models, references, plates and names are made up.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_small_batch_2 as S  # noqa: E402  (the made-up Zentoro books, Case, the case-page helpers)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import prefill  # noqa: E402
from app.parts.fittings import managed  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402

T = S.T
check = T.check
TARSA, BUMPER, LBRACKET, RBRACKET, ABSORBER = S.TARSA, S.BUMPER, S.LBRACKET, S.RBRACKET, S.ABSORBER
LH_LINE, RH_LINE, UNSIDED_LINE, ABS_LINE = S.LH_LINE, S.RH_LINE, S.UNSIDED_LINE, S.ABS_LINE
UNDET_BRACKET = "Front Bumper Bracket (side undetermined)"
# Two more made-up Zentoro books (2 past cases each): Vira's bumper kit has
# the right side bracket only ("... RH", 62); Oslo's a bracket line with no
# side (58). (A book with both sides gives the side-less bumper ONE line, on
# the side most cases had: the history merges them -- review-sb3 L1.)
VIRA, OSLO = "Vira", "Oslo"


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
        if db.query(PastAnnexLine).filter(PastAnnexLine.model.in_((VIRA, OSLO))).first() is not None:
            return
        books = {
            VIRA: (("Front bumper", "Torn", 1, "list", 400.0), (RH_LINE, "Necessary", 1, "list", 62.0)),
            OSLO: (("Front bumper", "Torn", 1, "list", 400.0), (UNSIDED_LINE, "Necessary", 1, "list", 58.0)),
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
        (RH_LINE, RBRACKET, UNSIDED_LINE, False),
        (LH_LINE, RBRACKET, LH_LINE, True),  # a person's own wording wins (review-sb3 N4's row)
        (UNSIDED_LINE, BUMPER, LH_LINE, False),  # not a car map part's row
        (UNSIDED_LINE, None, LH_LINE, False),  # a hand line
    ]
    wrong = [(w, src, line, want) for w, src, line, want in cases
             if prefill.car_map_covers(line, prefill.car_map_holds([row(w, src)])) is not want]
    check(not wrong, f"{len(cases)} rows: held on the part's side or no side; either side for a part with no side; "
                     "a row with a side, its side only; another part's row or a hand line never", wrong)
    held = prefill.car_map_holds([row(UNSIDED_LINE, RBRACKET), row(UNSIDED_LINE, LBRACKET)])
    check(prefill.car_map_covers(LH_LINE, held) and prefill.car_map_covers(RH_LINE, held),
          "two brackets' rows with no side, left and right: each side's line held by its own", sorted(held, key=str))


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    S.add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_q8), ("2", section_kept), ("3", section_removed),
                         ("4", lambda: section_checklist(admin)), ("5", section_unit)):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
