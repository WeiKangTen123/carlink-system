"""Small batch 3, fix 1: review-sb2 P3 -- a car map part whose side nobody
confirmed, filed with its panel, printed its line twice -- offline:
TestClient, a scratch database and storage, no AI call.

Before: the bumper filed together with a bracket whose side was never
confirmed printed two bracket lines: the bumper kit's "Front bumper side
bracket LH" (60.00, from the book) and the bracket's own unpriced "Front
bumper side bracket" (no side). The second showed "needs price"; priced,
the bracket was charged twice. The other way, #87's rule already held it:
the bracket's own row with no side, priced first, holds the kit's sided
line (prefill.car_map_holds, _covered; review-sb2 M2). Now the same rule
the other way (prefill.sync_annex_a, _kit_line_for_unsided): the panel's
kit line of the part's wording, on the side the AI placed the part, stands
for a car map part whose side nobody confirmed -- once, for one part only.
A line on the other side never does (review-sb3 M1, L1): the part keeps
its own row, "needs price", as production prints it.

  1. the review's case (the sync): filed together, one bracket line, the
     kit's 60.00; the total and the "needs price" count as for the bumper
     alone; a person's price on it stays; the side confirmed later (left:
     still that line; right: the right bracket's own RH row beside it);
  2. other orders: the bumper first, then the bracket; the bracket first
     (unpriced), then the bumper; a sync without the price book; a bracket
     placed on the other side (right) keeps its own row beside the kit's
     LH, also once confirmed (review-sb3 L1, the strict option);
  3. a person's price and edits kept: M2 (the bracket's own row priced
     first) as before; the kit line unticked under the bumper: the
     bracket's own row, once; a case saved in the old doubled state -- the
     bracket's row untouched: it goes, the total unchanged; priced by a
     person: both kept, never deleted; the bumper removed afterwards: its
     line waits ("check") beside the bracket's own row, as before;
  4. two brackets, one kit line: a confirmed left and an unconfirmed right
     bracket, and two unconfirmed ones: two lines, never one; another car
     map part's own row is never taken, even worded like the line
     (review-sb3 N4);
  5. end to end through the case page: filed, priced, Prefill: one line;
     the bumper's checklist doesn't offer it again;
  6. review-sb3 M1 and L1: the left fog lamp's own "Fog lamp cover LH"
     stands for its cover placed left, never for one placed right (that
     cover keeps its own row); a person's hand line likewise, only on the
     side the part was placed.
  7. review-sb3 L2: a car map part named "(side undetermined)" -- the
     bumper's bracket: the kit's line on either side stands for it (one
     line); with another bracket, two; never a sided panel's own line (the
     left fog lamp's cover line), as before.

    python scripts/test_small_batch_3.py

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
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402

T = S.T
check = T.check
TARSA, BUMPER, LBRACKET, RBRACKET = S.TARSA, S.BUMPER, S.LBRACKET, S.RBRACKET
LH_LINE, RH_LINE, UNSIDED_LINE = S.LH_LINE, S.RH_LINE, S.UNSIDED_LINE
held, live, one, waiting, state, terms = S.held, S.live, S.one, S.waiting, S.state, S.terms


def unconfirmed(part: str = LBRACKET, condition: str = "Cracked") -> dict:
    """A bracket whose side the pipeline inferred and no person confirmed
    (prefill.side_unconfirmed): its own row is worded with no side."""
    return {**S.item(part, condition), "side_inferred": True, "human_verified": False}


def brackets(items) -> list[tuple]:
    """(wording, source part, estimate, stale) of every bracket line, any
    side or none."""
    return [(r["part_name"], r.get("source_part"), r.get("workshop_est"), bool(r.get("stale"))) for r in items
            if prefill.line_key(r.get("part_name") or "")[0] == prefill.line_key(UNSIDED_LINE)[0]]


def live_brackets(items) -> list[tuple]:
    return [b for b in brackets(items) if not b[3]]


def total(case: "S.Case"):
    return case.annex.get("total_adjusted_cost")


def needs_price(case: "S.Case") -> int:
    return prefill.unpriced_rows({"annex_a": {"items": case.items}})


KIT_LH = (LH_LINE, BUMPER, 60.0, False)


# ============================================================ 1


def section_review_case() -> None:
    print("\n1. the review's case: the bumper and a bracket whose side nobody confirmed, filed together")
    control = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed()])
    check(brackets(case.items) == [KIT_LH],
          "one bracket line: the bumper kit's 'Front bumper side bracket LH', 60.00 from the book (was that and an "
          "unpriced 'Front bumper side bracket' of the bracket's own)", brackets(case.items))
    check(total(case) == total(control) and needs_price(case) == needs_price(control),
          "... the Annex A total and the 'needs price' count are the bumper alone's", (total(case), total(control),
                                                                                       needs_price(case),
                                                                                       needs_price(control)))
    rows = case.sync()
    check(brackets(rows) == [KIT_LH], "... the next sync (Prefill): the same one line", brackets(rows))

    rows = case.type_price(LH_LINE, 70.0)
    line_id = one(rows, LH_LINE).get("line_id")
    check(brackets(rows) == [(LH_LINE, BUMPER, 70.0, False)] and one(rows, LH_LINE).get("origin") == "typed",
          "a person prices it 70.00: one line, theirs (was: their price beside a second bracket line)", brackets(rows))

    for d in case.damage:
        if d["part"] == LBRACKET:
            d.update(human_verified=True, side_inferred=False)
    rows = case.sync()
    check(brackets(rows) == [(LH_LINE, BUMPER, 70.0, False)] and one(rows, LH_LINE).get("line_id") == line_id,
          "the side confirmed later (left): still that one line, the person's 70.00", brackets(rows))

    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed()])
    case.damage = [S.item(BUMPER, "Torn", "Replace"), S.item(RBRACKET)]  # a person: no, it's the right one
    rows = case.sync()
    check(brackets(rows) == [KIT_LH, (RH_LINE, RBRACKET, 0.0, False)],
          "confirmed as the RIGHT bracket instead: its own RH row beside the kit's LH, as when filed so",
          brackets(rows))


# ============================================================ 2


def section_orders() -> None:
    print("\n2. other orders")
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    check(brackets(case.items) == [KIT_LH], "(the bumper alone: the kit's LH line, 60.00)", brackets(case.items))
    rows = case.add(unconfirmed())
    check(brackets(rows) == [KIT_LH], "the bumper first, the bracket (side not confirmed) added: one line, the kit's",
          brackets(rows))

    case = S.Case(TARSA, [unconfirmed()])
    check(brackets(case.items) == [(UNSIDED_LINE, LBRACKET, 0.0, False)],
          "(the bracket alone: its own unpriced row, no side)", brackets(case.items))
    rows = case.add(S.item(BUMPER, "Torn", "Replace"))
    check(brackets(rows) == [KIT_LH],
          "the bracket first (unpriced), the bumper added: one line, the kit's 60.00 (the bracket's unpriced row goes)",
          brackets(rows))

    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed()])
    rows = case.sync(price_book=False)
    check(brackets(rows) == [KIT_LH], "a sync without the price book (staff): the same one line", brackets(rows))

    # The AI placed it on the right, and the kit's only bracket line is LH:
    # that line doesn't stand for it (review-sb3 L1, the strict option). Its
    # own row stays, "needs price", as production prints it today: a row a
    # person sees is safer than a line that prints the wrong side without a
    # word. Confirmed right, the same two lines (its own row then says RH).
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed(RBRACKET)])
    check(brackets(case.items) == [KIT_LH, (UNSIDED_LINE, RBRACKET, 0.0, False)],
          "a bracket the AI placed on the other side (right), not confirmed: the kit's LH line and its own row, "
          "'needs price' (as production) -- never folded into the LH line (review-sb3 L1)", brackets(case.items))
    for d in case.damage:
        if d["part"] == RBRACKET:
            d.update(human_verified=True, side_inferred=False)
    rows = case.sync()
    check(brackets(rows) == [KIT_LH, (RH_LINE, RBRACKET, 0.0, False)],
          "... confirmed as right: still two lines, its own now RH", brackets(rows))


# ============================================================ 3


def old_doubled_state(est: float = 0.0, origin: str = "detection") -> "S.Case":
    """A case saved before this fix, filed with the bumper and a bracket
    whose side nobody confirmed: the kit's LH line and the bracket's own
    row with no side (as master printed it), that row priced `est`."""
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    part = {"part": LBRACKET, "source": LBRACKET, "condition": "Cracked", "remarks": "", "oem_part_number": None}
    row = prefill._unpriced_row(part, UNSIDED_LINE)
    row.update(workshop_est=est, origin=origin, **({"price_source": "typed"} if est else {}))
    case.items.append(row)
    case.damage.append(unconfirmed())
    return case


def section_kept() -> None:
    print("\n3. a person's price and edits kept")
    # M2 (#87): the bracket's own row priced first holds the kit's line.
    case = S.Case(TARSA, [unconfirmed()])
    case.type_price(UNSIDED_LINE, 50.0)
    rows = case.add(S.item(BUMPER, "Torn", "Replace"))
    check(brackets(rows) == [(UNSIDED_LINE, LBRACKET, 50.0, False)],
          "M2 as before: the bracket's own row priced 50.00 first, the bumper added -- that row, once", brackets(rows))

    # The kit's line unticked under the bumper (step 4A's checklist,
    # fittings.set_part_lines: the row goes, the line is remembered).
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed()])
    case.items = [r for r in case.items if r["part_name"] != LH_LINE]
    case.extra = {prefill.DISMISSED_LINES: [[BUMPER, *prefill.line_key(LH_LINE)]]}
    rows = case.sync()
    check(brackets(rows) == [(UNSIDED_LINE, LBRACKET, 0.0, False)],
          "the kit's LH line unticked under the bumper: the bracket's own row with no side, once", brackets(rows))

    # Saved before this fix, the bracket's row untouched.
    case = old_doubled_state()
    check(len(brackets(case.items)) == 2, "(a case saved before: two bracket lines)", brackets(case.items))
    control = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    rows = case.sync()
    check(brackets(rows) == [KIT_LH] and total(case) == total(control),
          "saved before, the bracket's row untouched (unpriced): its next sync drops that row -- one line, the "
          "kit's 60.00, the total unchanged", (brackets(rows), total(case), total(control)))

    # Saved before, and a person priced the bracket's row.
    case = old_doubled_state(50.0, "typed")
    rows = case.sync()
    check(sorted(brackets(rows)) == sorted([KIT_LH, (UNSIDED_LINE, LBRACKET, 50.0, False)]),
          "saved before, a person priced the bracket's row: both lines kept as they are (a sync never deletes a "
          "priced line; a person removes one)", brackets(rows))

    # The bumper removed afterwards: as before this fix.
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed()])
    rows = case.remove(BUMPER)
    row = waiting(rows, LH_LINE)
    check(sorted(brackets(rows)) == sorted([(LH_LINE, BUMPER, 60.0, True), (UNSIDED_LINE, LBRACKET, 0.0, False)])
          and state(case, row) == "check",
          "the bumper removed afterwards: its LH line waits, stale ('check'); the bracket gets its own row with no "
          "side -- never the LH wording for a side nobody confirmed (as before)", (brackets(rows), terms(row)))
    rows = case.add(S.item(BUMPER, "Torn", "Replace"))
    check(brackets(rows) == [KIT_LH], "... the bumper back: one line again, the kit's", brackets(rows))


# ============================================================ 4


def section_two_brackets() -> None:
    print("\n4. two brackets, one kit line")
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), S.item(LBRACKET), unconfirmed(RBRACKET)])
    check(brackets(case.items) == [KIT_LH, (UNSIDED_LINE, RBRACKET, 0.0, False)],
          "a confirmed left bracket and an unconfirmed right one: the kit's LH line is the left one's; the right "
          "one keeps its own row -- two lines for two brackets", brackets(case.items))

    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), unconfirmed(), unconfirmed(RBRACKET, "Scratched")])
    check(len(live_brackets(case.items)) == 2 and KIT_LH in brackets(case.items),
          "two brackets, neither side confirmed: the kit's LH line stands for one, the other its own row -- two "
          "lines, never one", brackets(case.items))

    # Another car map part's own row is never taken (review-sb3 N4), even
    # one worded like the line: the right bracket's own row, which a person
    # retyped as "... LH" (55.00), and a bracket the AI placed on the left.
    case = S.Case(TARSA, [S.item(RBRACKET)])
    for r in case.items:
        if r["part_name"] == RH_LINE:
            r.update(part_name=LH_LINE, workshop_est=55.0, origin="typed", price_source="typed")
    case.sync()
    rows = case.add(unconfirmed())
    check(sorted(brackets(rows)) == sorted([(LH_LINE, RBRACKET, 55.0, False), (UNSIDED_LINE, LBRACKET, 0.0, False)]),
          "N4: the right bracket's own row retyped '... LH' and a bracket placed left: that row is never taken for "
          "the left one, which keeps its own -- two lines for two brackets", brackets(rows))


# ============================================================ 5


def section_api(admin) -> None:
    print("\n5. end to end through the case page")
    rid = S.filed(admin, TARSA, [S.item(BUMPER, "Torn"), unconfirmed()])
    steps = [("filed", live_brackets(T.annex(admin, rid)))]
    names = S.offered(admin, rid)
    steps.append(("priced 70", live_brackets(S.api_price(admin, rid, LH_LINE, 70.0))))
    admin.post(f"/reports/{rid}/annex-a/prefill")
    steps.append(("Prefill", live_brackets(T.annex(admin, rid))))
    check([len(s[1]) for s in steps] == [1, 1, 1] and steps[0][1][0][:3] == (LH_LINE, BUMPER, 60.0)
          and steps[-1][1][0][:3] == (LH_LINE, BUMPER, 70.0),
          "filed together, priced, Prefill: one bracket line at every step -- the kit's, then the person's 70.00",
          steps)
    check(LH_LINE not in names and UNSIDED_LINE not in names and len(names) > 0,
          "... the bumper's checklist doesn't offer the bracket line again; its other lines still", names)


# ============================================================ 6 (review-sb3 M1, L1)

CORVI = "Corvi"
LAMP, LCOVER, RCOVER = "Left Fog Lamp", "Left Fog Lamp Cover", "Right Fog Lamp Cover"
COVER_LH, COVER_RH, COVER = "Fog lamp cover LH", "Fog lamp cover RH", "Fog lamp cover"


def add_fog_book() -> None:
    """A made-up Zentoro Corvi book, 2 past cases: the left fog lamp's kit
    holds its own cover's line, "Fog lamp cover LH"."""
    db = SessionLocal()
    try:
        if db.query(PastAnnexLine).filter(PastAnnexLine.model == CORVI).first() is not None:
            return
        for ref in ("CL 97601", "CL 97602"):
            for item, cond, est in (("Fog lamp LH", "Cracked", 150.0), (COVER_LH, "Necessary", 40.0)):
                db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=S.MAKE, model=CORVI,
                                     make_model_raw=f"{S.MAKE} {CORVI}", item=item, item_key=normalise_item(item),
                                     family=family_of(item), condition=cond, qty=1, section="list",
                                     workshop_est=est, adjusted_cost=round(est * 0.8, 2), origin="import",
                                     confirmed=True))
        db.commit()
    finally:
        db.close()


def covers(items) -> list[tuple]:
    """(wording, source part, stale) of every fog lamp cover line."""
    return [(r["part_name"], r.get("source_part"), bool(r.get("stale"))) for r in items
            if prefill.line_key(r.get("part_name") or "")[0] == prefill.line_key(COVER)[0]]


def hand_line(wording: str, est: float) -> dict:
    """A line a person typed in Annex A, for no part."""
    return {"part_name": wording, "condition": "", "action": "", "qty": 1.0, "workshop_est": est,
            "discount_pct": 0.2, "adjusted_cost": 0.0, "is_net_item": False, "origin": "typed",
            "source_part": None, "stale": False}


def section_other_side() -> None:
    print("\n6. review-sb3 M1 and L1: a line on the other side never stands for a part the AI placed")
    add_fog_book()
    case = S.Case(CORVI, [S.item(LAMP), unconfirmed(LCOVER)])
    check(covers(case.items) == [(COVER_LH, LAMP, False)],
          "the left fog lamp and its cover placed LEFT (not confirmed): one cover line, the lamp kit's LH (P3 on a "
          "sided panel)", covers(case.items))

    case = S.Case(CORVI, [S.item(LAMP), unconfirmed(RCOVER)])
    check(covers(case.items) == [(COVER_LH, LAMP, False), (COVER, RCOVER, False)],
          "M1: the left fog lamp and a cover the AI placed RIGHT: the left lamp's own 'Fog lamp cover LH' and the "
          "right cover's own row, 'needs price' (was: the right cover had no line)", covers(case.items))
    for d in case.damage:
        if d["part"] == RCOVER:
            d.update(human_verified=True, side_inferred=False)
    rows = case.sync()
    check(covers(rows) == [(COVER_LH, LAMP, False), (COVER_RH, RCOVER, False)],
          "... confirmed as right: its own row says RH, the left lamp's line stays", covers(rows))

    # A person's hand line (no part): only on the side the AI placed it.
    case = S.Case(TARSA, [unconfirmed()])
    case.items = [hand_line(RH_LINE, 55.0)]
    rows = case.sync()
    check(sorted(brackets(rows)) == sorted([(RH_LINE, None, 55.0, False), (UNSIDED_LINE, LBRACKET, 0.0, False)]),
          "L1: a person's hand line 'Front bumper side bracket RH' 55.00 and a bracket placed LEFT, no bumper: the "
          "hand line and the bracket's own row (was: the left bracket had no line)", brackets(rows))
    case = S.Case(TARSA, [unconfirmed()])
    case.items = [hand_line(LH_LINE, 55.0)]
    rows = case.sync()
    check(brackets(rows) == [(LH_LINE, None, 55.0, False)],
          "... a hand line 'Front bumper side bracket LH' (the side it was placed on): that line stands for it, once",
          brackets(rows))


# ============================================================ 7 (review-sb3 L2)

UNDET_BRACKET, UNDET_COVER = "Front Bumper Bracket (side undetermined)", "Fog Lamp Cover (side undetermined)"


def placed(item: dict) -> str:
    return item["part"] + (" placed, not confirmed" if item.get("side_inferred") else "")


def section_undetermined() -> None:
    print("\n7. review-sb3 L2: a car map part named '(side undetermined)'")
    control = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace"), S.item(UNDET_BRACKET)])
    check(brackets(case.items) == [KIT_LH] and total(case) == total(control)
          and needs_price(case) == needs_price(control),
          "the bumper and 'Front Bumper Bracket (side undetermined)': one bracket line, the kit's LH 60.00; the total "
          "and 'needs price' as the bumper alone's (was: that and an unpriced 'Front bumper side bracket')",
          (brackets(case.items), total(case), total(control)))
    rows = case.type_price(LH_LINE, 70.0)
    check(brackets(rows) == [(LH_LINE, BUMPER, 70.0, False)], "... priced 70.00: one line, the person's", brackets(rows))

    for damage in ([S.item(BUMPER, "Torn"), S.item(UNDET_BRACKET), unconfirmed()],
                   [S.item(BUMPER, "Torn"), unconfirmed(), S.item(UNDET_BRACKET)],
                   [S.item(BUMPER, "Torn"), S.item(UNDET_BRACKET), S.item(LBRACKET)]):
        case = S.Case(TARSA, damage)
        check(len(live_brackets(case.items)) == 2 and KIT_LH in brackets(case.items),
              f"with another bracket ({', '.join(placed(d) for d in damage[1:])}): two lines, the kit's LH for one",
              brackets(case.items))

    case = S.Case(TARSA, [S.item(UNDET_BRACKET)])
    case.items = [hand_line(RH_LINE, 55.0)]
    rows = case.sync()
    check(brackets(rows) == [(RH_LINE, None, 55.0, False)],
          "no bumper, a person's hand line '... RH' 55.00: it stands for the bracket of no side, once", brackets(rows))

    add_fog_book()
    case = S.Case(CORVI, [S.item(LAMP), S.item(UNDET_COVER)])
    check(covers(case.items) == [(COVER_LH, LAMP, False), (COVER, UNDET_COVER, False)],
          "the left fog lamp and 'Fog Lamp Cover (side undetermined)': the left lamp's own cover line is never "
          "taken for a cover of no side -- it keeps its own row, 'needs price', as before", covers(case.items))

    # Saved before, its row untouched.
    case = S.Case(TARSA, [S.item(BUMPER, "Torn", "Replace")])
    part = {"part": UNDET_BRACKET, "source": UNDET_BRACKET, "condition": "Cracked", "remarks": "",
            "oem_part_number": None}
    case.items.append(prefill._unpriced_row(part, UNSIDED_LINE))
    case.damage.append(S.item(UNDET_BRACKET))
    rows = case.sync()
    check(brackets(rows) == [KIT_LH] and total(case) == total(control),
          "saved before with both lines, the bracket's row untouched: its next sync drops it, the total unchanged",
          brackets(rows))


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    S.add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_review_case), ("2", section_orders), ("3", section_kept),
                         ("4", section_two_brackets), ("5", lambda: section_api(admin)),
                         ("6", section_other_side), ("7", section_undetermined)):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
