"""Small batch 2: two Annex A faults from review-sb1 ("pre-existing, outside
this PR") -- offline: TestClient, a scratch database and storage, no AI call.

P1. A car map part's line printed twice. A car map part (taxonomy.
CAR_MAP_PARTS: "Front Bumper Absorber") has no past kit of its own; its
line sits in the kit of the panel it is fitted to ("Front bumper absorber"
in the bumper's). Before: a person priced the absorber's row (95), the
bumper was added, the absorber removed -- its row went stale and the
bumper's kit added a fresh copy (90) -- and the absorber added back:
two live absorber lines, 95 + 90. The other way round too (the bumper
removed while the absorber stays). Now the stale row moves, as #86 moves
a lamp family's line (prefill.sync_annex_a, stale_rows / _move_row).

P2. A part's extra line taken for the part's own row. suggest() leaves out
the lines already in Annex A, the part's own line among them, and the
main row was picked from the rest: the bumper on Repair made a fresh
"Front bumper absorber" its own row, disallowed in full (0.00). Now the
part's own line is chosen from the whole kit (suggest(held=True)).

  1. P1, the review's order: the absorber priced alone, the bumper added,
     the absorber removed (its row moves under the bumper: one line, the
     person's price, line id and terms kept, no longer anyone's own row,
     so the bumper's condition never reaches it) and added back (still
     one line); a Repair absorber's line moves still disallowed, the total
     unchanged by the move; a person's own 10% stays; a looked-up price
     moves the same way;
  2. P1 the other way: the bumper removed while the absorber stays (the
     bumper's line moves under the absorber as its own row, taking its
     condition, remarks and Repair rule), priced, the bumper added back:
     one line; and without a price in between;
  3. P1 in more orders: both removed and added back one at a time, in
     each order; back and forth twice: never more than one line;
  4. a sided car map part ("Left Front Bumper Bracket", the kit's
     "Front bumper side bracket LH"): moved both ways; the right bracket
     never takes the left one's line, nor the left bracket a row with no
     side (a bracket whose side was never confirmed);
  5. the rules kept: a line unticked under the bumper is never moved in;
     a sync without the price book leaves the row stale, the next one
     moves it; a row a person pressed Keep on never moves;
  6. P2: an extra line rebuilt beside the part's kept own row is not the
     part's own (no Repair); a line deleted in Annex A comes back not as
     the part's own; the review's case; H1 (only fittings kept: the part's
     own row is made again, and is its own); a hand line with the part's
     wording; suggest(held=True) and suggest() as before;
  7. end to end through the case page: the review's order and the other
     way, one line at every step.

    python scripts/test_small_batch_2.py

Makes, models, references, plates and names are made up.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import test_fittings_4a as T  # noqa: E402  (the scratch database and storage, check(), no AI)
from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.parts import prefill  # noqa: E402
from app.parts.history import family_of, normalise_item, suggest  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402

check = T.check
MAKE, TARSA, LUMO = "Zentoro", "Tarsa", "Lumo"
BUMPER, ABSORBER = "Front Bumper", "Front Bumper Absorber"
LBRACKET, RBRACKET = "Left Front Bumper Bracket", "Right Front Bumper Bracket"
ABS_LINE, LH_LINE, RH_LINE = "Front bumper absorber", "Front bumper side bracket LH", "Front bumper side bracket RH"
UNSIDED_LINE = "Front bumper side bracket"
OWN_LINE, CLIPS_LINE = "Front bumper", "Front bumper clips"


def add_books() -> None:
    """Two made-up Zentoro books. Tarsa, 2 past cases: the bumper, its
    absorber, its left side bracket (a fitting, one side) and clips, all
    priced. Lumo: the absorber line in one case only, so never priced (a
    row the sync rebuilds every time)."""
    db = SessionLocal()
    try:
        if db.query(PastAnnexLine).filter(PastAnnexLine.make == MAKE).first() is not None:
            return
        books = {
            TARSA: {ref: (("Front bumper", "Torn", 1, "list", 400.0), ("Front bumper absorber", "Cracked", 1, "list", 90.0),
                          ("Front bumper side bracket LH", "Necessary", 1, "list", 60.0),
                          ("Front bumper clips", "Necessary", 6, "nett", 3.0))
                    for ref in ("CL 97401", "CL 97402")},
            LUMO: {"CL 97501": (("Front bumper", "Torn", 1, "list", 400.0), ("Front bumper absorber", "Cracked", 1, "list", 90.0),
                                ("Front bumper clips", "Necessary", 6, "nett", 3.0)),
                   "CL 97502": (("Front bumper", "Torn", 1, "list", 400.0), ("Front bumper clips", "Necessary", 6, "nett", 3.0))},
        }
        for model, cases in books.items():
            for ref, lines in cases.items():
                for item, cond, qty, sec, est in lines:
                    db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=MAKE, model=model,
                                         make_model_raw=f"{MAKE} {model}", item=item, item_key=normalise_item(item),
                                         family=family_of(item), condition=cond, qty=qty, section=sec,
                                         workshop_est=est * qty, adjusted_cost=round(est * qty * 0.8, 2),
                                         origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def item(part: str, condition: str = "Cracked", remarks: str = "") -> dict:
    return {"part": part, "condition": condition, "condition_tokens": [condition], "human_verified": True,
            **({"remarks": remarks} if remarks else {})}


class Case:
    """A case's damage list and Annex A, synced as the case page syncs it:
    a removed part is dismissed (DELETE .../damage-items), an added one
    is not (POST .../damage-items)."""

    def __init__(self, model: str, damage: list[dict]):
        self.model, self.damage, self.items, self.dismissed = model, list(damage), [], []
        self.extra: dict = {}
        self.annex: dict = {}
        self.sync()

    def sync(self, price_book: bool = True) -> list[dict]:
        db = SessionLocal()
        try:
            out = prefill.sync_annex_a(db, {"vehicle_info": {"make": MAKE, "model": self.model},
                                            "damage_summary": [dict(d) for d in self.damage],
                                            "dismissed_parts": list(self.dismissed),
                                            "annex_a": {"items": [dict(r) for r in self.items]}, **self.extra},
                                       price_book=price_book)
        finally:
            db.close()
        self.annex = out["annex_a"]
        self.items = [dict(r) for r in self.annex["items"]]
        return self.items

    def remove(self, part: str, price_book: bool = True) -> list[dict]:
        self.damage = [d for d in self.damage if d["part"] != part]
        self.dismissed.append(part)
        return self.sync(price_book)

    def add(self, it: dict, price_book: bool = True) -> list[dict]:
        self.damage.append(it)
        self.dismissed = [p for p in self.dismissed if p != it["part"]]
        return self.sync(price_book)

    def patch_part(self, part: str, condition: str, remarks: str = "") -> list[dict]:
        """A person changes a listed part on tab 1 (PATCH .../damage-items)."""
        for d in self.damage:
            if d["part"] == part:
                d.update(condition=condition, condition_tokens=[condition], remarks=remarks)
        return self.sync()

    def type_price(self, wording: str, est: float, **values) -> list[dict]:
        """A person types the line's estimate in Annex A (origin typed)."""
        row = next(r for r in self.items if r["part_name"] == wording and not r.get("stale"))
        row.update(workshop_est=est, origin="typed", price_source="typed", prefilled=False, **values)
        return self.sync()


def rows_of(items, wording) -> list[dict]:
    """The rows worded so, on the same side (prefill.line_key)."""
    return [r for r in items if prefill.line_key(r.get("part_name") or "") == prefill.line_key(wording)]


def held(items, wording=ABS_LINE) -> list[tuple]:
    """(source part, estimate, stale) of each row worded so."""
    return [(r.get("source_part"), r.get("workshop_est"), bool(r.get("stale"))) for r in rows_of(items, wording)]


def live(items, wording=ABS_LINE) -> list[tuple]:
    return [h for h in held(items, wording) if not h[2]]


def one(items, wording=ABS_LINE) -> dict:
    found = [r for r in rows_of(items, wording) if not r.get("stale")]
    return found[0] if len(found) == 1 else {}


def mains(items, source=BUMPER) -> list[str]:
    """The part's own rows (main), live."""
    return [r["part_name"] for r in items if r.get("source_part") == source and r.get("main") and not r.get("stale")]


def terms(row) -> dict:
    return {k: row.get(k) for k in ("source_part", "main", "condition", "action", "discount_pct", "is_net_item",
                                    "workshop_est", "adjusted_cost", "origin")}


# ============================================================ 1


def priced_absorber_then_bumper(condition: str = "Cracked", remarks: str = "Replace", **values) -> tuple[Case, str]:
    """The absorber filed alone, a person prices its row 95.00 (values on
    top), then the bumper is added. Answers the case and the row's id."""
    case = Case(TARSA, [item(ABSORBER, condition, remarks)])
    case.type_price(ABS_LINE, 95.0, **values)
    line_id = one(case.items).get("line_id")
    case.add(item(BUMPER, "Torn", "Replace"))
    return case, line_id


def section_forward() -> None:
    print("\n1. P1, the review's order: the absorber priced alone, the bumper added, the absorber removed and added back")
    case, line_id = priced_absorber_then_bumper()
    check(held(case.items) == [(ABSORBER, 95.0, False)],
          "(the bumper added: the absorber's own row stands, the bumper's kit doesn't print it again)", held(case.items))

    rows = case.remove(ABSORBER)
    row = one(rows)
    check(held(rows) == [(BUMPER, 95.0, False)],
          "absorber removed: its line once, under the bumper, live, the person's 95.00 (was: stale 95 + a fresh 90)",
          held(rows))
    check(row.get("line_id") == line_id and row.get("origin") == "typed" and row.get("qty") == 1.0,
          "... the same line (its id), still the person's (origin typed, qty kept): moved, not made again",
          (line_id, row.get("line_id"), row.get("origin")))
    check(not row.get("main") and row.get("condition") == "Cracked" and row.get("action") == "Replace"
          and row.get("discount_pct") == 0.2,
          "... no longer anyone's own row (so the bumper's condition never reaches it); its own terms as the person saw "
          "them", terms(row))
    check(mains(rows) == [OWN_LINE], "... the bumper keeps exactly one own row, its 'Front bumper'", mains(rows))

    rows = case.add(item(ABSORBER))
    check(held(rows) == [(BUMPER, 95.0, False)] and one(rows).get("line_id") == line_id,
          "absorber added back: still one line, 95.00, priced once (was two live lines, 95 + 90)", held(rows))
    rows = case.sync()
    total = sum(r["workshop_est"] for r in rows_of(rows, ABS_LINE))
    check(held(rows) == [(BUMPER, 95.0, False)] and total == 95.0, "... and on the next sync (Prefill): once, counted once",
          (held(rows), total))

    # The absorber on Repair (disallowed in full) when it is removed: the
    # move itself never changes what the line costs.
    case, _ = priced_absorber_then_bumper(condition="Repair", remarks="Repair")
    before = one(case.items)
    check(before.get("discount_pct") == 1.0 and before.get("adjusted_cost") == 0.0,
          "(the absorber on Repair: its own row disallowed at 100%)", terms(before))
    total = case.annex.get("total_adjusted_cost")
    rows = case.remove(ABSORBER)
    row = one(rows)
    check(len(held(rows)) == 1 and row.get("source_part") == BUMPER and not row.get("main")
          and row.get("condition") == "Repair" and row.get("discount_pct") == 1.0 and row.get("adjusted_cost") == 0.0
          and case.annex.get("total_adjusted_cost") == total,
          "a Repair absorber removed: its line moves under the bumper as the person left it, still disallowed (0.00); "
          "the Annex A total unchanged (was: the bumper's fresh copy charged 72.00 beside it)", terms(row))
    rows = case.sync()
    check(one(rows).get("discount_pct") == 1.0 and not one(rows).get("main"),
          "... and the next sync leaves it so (no part's condition reaches it)", terms(one(rows)))

    # A person's own discount stays.
    case, _ = priced_absorber_then_bumper(discount_pct=0.1)
    rows = case.remove(ABSORBER)
    row = one(rows)
    check(len(held(rows)) == 1 and row.get("discount_pct") == 0.1 and row.get("adjusted_cost") == 85.5,
          "a person's own 10% stays on the moved line (85.50)", terms(row))

    # A line that isn't the absorber's own row (non-typed origin): the same.
    case, line_id = priced_absorber_then_bumper()
    for r in case.items:
        if r.get("line_id") == line_id:
            r["origin"] = "lookup"  # a looked-up price: a person's, not typed
    case.sync()
    rows = case.remove(ABSORBER)
    row = one(rows)
    check(held(rows) == [(BUMPER, 95.0, False)] and not row.get("main") and row.get("condition") == "Cracked"
          and row.get("origin") == "lookup",
          "a looked-up price moves the same way, its origin kept", terms(row))
    rows = case.patch_part(BUMPER, condition="Repair", remarks="Repair")
    check(one(rows).get("discount_pct") == 0.2 and one(rows, OWN_LINE).get("discount_pct") == 1.0,
          "... the bumper then put on Repair: its own line is disallowed, the moved absorber line is not (P2)",
          (terms(one(rows)), terms(one(rows, OWN_LINE))))


# ============================================================ 2


def section_reverse() -> None:
    print("\n2. P1 the other way: the bumper removed while the absorber stays, then added back")
    case = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER, "Cracked", "Replace")])
    first = one(case.items)
    check(held(case.items) == [(BUMPER, 90.0, False)] and not first.get("main"),
          "(filed together: the absorber's line is the bumper's kit line, 90.00 from the book, printed once)",
          held(case.items))
    line_id = first.get("line_id")

    rows = case.remove(BUMPER)
    row = one(rows)
    check(held(rows) == [(ABSORBER, 90.0, False)] and row.get("line_id") == line_id,
          "bumper removed: the line moves under the absorber, live, the same line (was: stale + a fresh unpriced copy)",
          held(rows))
    check(row.get("main") and row.get("condition") == "Cracked" and row.get("action") == "Replace",
          "... as the absorber's own row: its condition and remarks", terms(row))
    check(held(rows, OWN_LINE) == [(BUMPER, 400.0, True)], "... the bumper's own line stays its own, stale (never moved)",
          held(rows, OWN_LINE))

    rows = case.type_price(ABS_LINE, 95.0)
    rows = case.add(item(BUMPER, "Torn", "Replace"))
    check(held(rows) == [(ABSORBER, 95.0, False)],
          "the person prices it 95.00, the bumper added back: one line (was two live lines, 90 + 95)", held(rows))
    check(live(rows, OWN_LINE) == [(BUMPER, 400.0, False)] and mains(rows) == [OWN_LINE]
          and mains(rows, ABSORBER) == [ABS_LINE],
          "... the bumper's own line live again; each part has exactly one own row", (mains(rows), mains(rows, ABSORBER)))

    case = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER, "Repair", "Repair")])
    rows = case.remove(BUMPER)
    row = one(rows)
    check(len(held(rows)) == 1 and row.get("condition") == "Repair" and row.get("discount_pct") == 1.0
          and row.get("adjusted_cost") == 0.0,
          "the absorber on Repair: the line it takes over is disallowed in full, as its own row", terms(row))

    case = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER)])
    line_id = one(case.items).get("line_id")
    steps = [held(case.remove(BUMPER)), held(case.add(item(BUMPER, "Torn", "Replace")))]
    check(all(s == [(s[0][0], 90.0, False)] for s in steps) and one(case.items).get("line_id") == line_id,
          "no price in between: the bumper removed and added back -- one line, 90.00, the same line", steps)


# ============================================================ 3


def section_orders() -> None:
    print("\n3. P1 in more orders: never more than one absorber line")
    orders = (
        (("remove", ABSORBER), ("remove", BUMPER), ("add", ABSORBER), ("add", BUMPER)),
        (("remove", ABSORBER), ("remove", BUMPER), ("add", BUMPER), ("add", ABSORBER)),
        (("remove", BUMPER), ("remove", ABSORBER), ("add", BUMPER), ("add", ABSORBER)),
        (("remove", BUMPER), ("remove", ABSORBER), ("add", ABSORBER), ("add", BUMPER)),
        (("remove", ABSORBER), ("add", ABSORBER), ("remove", BUMPER), ("add", BUMPER)) * 2,
        (("remove", BUMPER), ("add", BUMPER), ("remove", ABSORBER), ("add", ABSORBER)) * 2,
    )
    for order in orders:
        case, line_id = priced_absorber_then_bumper()
        steps, ok = [], True
        for act, part in order:
            if act == "remove":
                rows = case.remove(part)
            else:
                rows = case.add(item(BUMPER, "Torn", "Replace") if part == BUMPER else item(ABSORBER))
            listed = {d["part"] for d in case.damage}
            h = held(rows)
            steps.append((act, part, h))
            ids = [r.get("line_id") for r in rows_of(rows, ABS_LINE)]
            # One line at every step, the person's: live while either part
            # is listed, stale (Keep or Remove) when neither is.
            ok = ok and len(h) == 1 and h[0][1] == 95.0 and h[0][2] == (not listed) and ids == [line_id]
        check(ok, " -> ".join(f"{a} {p.split()[-1].lower()}" for a, p in order) + ": one line, 95.00, at every step",
              steps)


# ============================================================ 4


def section_sided() -> None:
    print("\n4. a sided car map part: the left bracket and the kit's 'Front bumper side bracket LH'")
    case = Case(TARSA, [item(LBRACKET)])
    case.type_price(LH_LINE, 55.0)
    line_id = one(case.items, LH_LINE).get("line_id")
    case.add(item(BUMPER, "Torn", "Replace"))
    case.add(item(RBRACKET))
    check(held(case.items, LH_LINE) == [(LBRACKET, 55.0, False)] and live(case.items, RH_LINE) == [(RBRACKET, 0.0, False)],
          "(the left bracket's own priced row; the right bracket its own RH row)",
          (held(case.items, LH_LINE), held(case.items, RH_LINE)))
    rows = case.remove(LBRACKET)
    row = one(rows, LH_LINE)
    check(held(rows, LH_LINE) == [(BUMPER, 55.0, False)] and row.get("line_id") == line_id and not row.get("main")
          and row.get("condition") == "Cracked",
          "left bracket removed: its line moves under the bumper, once, its own terms kept", terms(row))
    check(live(rows, RH_LINE) == [(RBRACKET, 0.0, False)], "... the right bracket's RH row untouched", held(rows, RH_LINE))
    rows = case.add(item(LBRACKET))
    check(held(rows, LH_LINE) == [(BUMPER, 55.0, False)], "left bracket added back: one LH line", held(rows, LH_LINE))

    case = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(LBRACKET), item(RBRACKET)])
    check(held(case.items, LH_LINE) == [(BUMPER, 60.0, False)], "(filed together: the LH line is the bumper's kit's)",
          held(case.items, LH_LINE))
    rows = case.remove(BUMPER)
    check(held(rows, LH_LINE) == [(LBRACKET, 60.0, False)] and one(rows, LH_LINE).get("main")
          and live(rows, RH_LINE) == [(RBRACKET, 0.0, False)],
          "bumper removed: the LH line goes to the left bracket as its own row; the right bracket keeps its RH row",
          (held(rows, LH_LINE), held(rows, RH_LINE)))
    rows = case.remove(LBRACKET)
    check(held(rows, LH_LINE) == [(LBRACKET, 60.0, True)] and live(rows, RH_LINE) == [(RBRACKET, 0.0, False)],
          "left bracket removed too: the LH line waits, stale; the right bracket never takes it",
          (held(rows, LH_LINE), held(rows, RH_LINE)))

    # A bracket whose side nobody confirmed: its row has no side.
    unconfirmed = {**item(RBRACKET), "side_inferred": True, "human_verified": False}
    case = Case(TARSA, [unconfirmed])
    case.type_price(UNSIDED_LINE, 50.0)
    case.remove(RBRACKET)
    rows = case.add(item(LBRACKET))
    check(held(rows, UNSIDED_LINE) == [(RBRACKET, 50.0, True)] and live(rows, LH_LINE) == [(LBRACKET, 0.0, False)],
          "a removed bracket's row with no side (its side never confirmed) is not taken as the left bracket's LH line: "
          "it waits, stale; the left bracket gets its own row", (held(rows, UNSIDED_LINE), held(rows, LH_LINE)))


# ============================================================ 5


def section_rules() -> None:
    print("\n5. the rules kept")
    case, line_id = priced_absorber_then_bumper()
    # Unticked under the bumper on its checklist (fittings.set_part_lines).
    case.extra = {prefill.DISMISSED_LINES: [[BUMPER, normalise_item(ABS_LINE), None]]}
    rows = case.remove(ABSORBER)
    check(held(rows) == [(ABSORBER, 95.0, True)],
          "the line unticked under the bumper: the absorber's row is not moved in -- stale, once (Keep or Remove)",
          held(rows))
    rows = case.add(item(ABSORBER))
    check(held(rows) == [(ABSORBER, 95.0, False)], "... the absorber added back: its own row, once", held(rows))

    case, line_id = priced_absorber_then_bumper()
    rows = case.remove(ABSORBER, price_book=False)
    check(held(rows) == [(ABSORBER, 95.0, True)],
          "a sync without the price book (staff): no kit asked for, the row stays stale, once", held(rows))
    rows = case.sync()
    check(held(rows) == [(BUMPER, 95.0, False)] and one(rows).get("line_id") == line_id,
          "... the next sync with it: the row moves under the bumper, once", held(rows))
    rows = case.add(item(ABSORBER), price_book=False)
    check(held(rows) == [(BUMPER, 95.0, False)], "... the absorber added back (staff): once", held(rows))

    case, line_id = priced_absorber_then_bumper()
    case.remove(ABSORBER, price_book=False)
    for r in case.items:
        if r.get("line_id") == line_id:
            r["source_part"], r["stale"] = None, False  # [Keep]: a hand line now
    rows = case.sync()
    check(held(rows) == [(None, 95.0, False)],
          "a row a person pressed Keep on (a hand line) never moves, and the kit doesn't print it again", held(rows))


# ============================================================ 6


def section_p2() -> None:
    print("\n6. P2: a part's extra line is never taken for the part's own row")
    case = Case(LUMO, [item(BUMPER, "Repair", "Repair")])
    check(mains(case.items) == [OWN_LINE] and not one(case.items).get("main"),
          "(filed: the bumper's own row is 'Front bumper'; the unpriced absorber line is not its own)",
          [terms(r) for r in case.items])
    rows = case.sync()
    row = one(rows)
    check(not row.get("main") and row.get("condition") == "" and row.get("discount_pct") == 0.2,
          "the next sync rebuilds the unpriced absorber line beside the kept 'Front bumper': still not the bumper's own "
          "row, no Repair (was main, Repair, 100%)", terms(row))
    check(mains(rows) == [OWN_LINE] and one(rows, OWN_LINE).get("discount_pct") == 1.0,
          "... the bumper has one own row, disallowed in full (Repair)", mains(rows))
    rows = case.type_price(ABS_LINE, 90.0)
    row = one(rows)
    check(row.get("adjusted_cost") == 72.0 and not row.get("main"),
          "... a person prices it 90.00: charged 72.00 (was disallowed in full, 0.00)", terms(row))

    case = Case(TARSA, [item(BUMPER, "Repair", "Repair")])
    case.items = [r for r in case.items if r["part_name"] != ABS_LINE]  # deleted in Annex A
    rows = case.sync()
    row = one(rows)
    check(row and not row.get("main") and row.get("discount_pct") == 0.2 and row.get("adjusted_cost") == 72.0
          and mains(rows) == [OWN_LINE],
          "a kit line deleted in Annex A comes back from the kit not as the bumper's own row: 20%, 72.00", terms(row))

    case = Case(TARSA, [item(ABSORBER)])
    case.type_price(ABS_LINE, 95.0)
    case.add(item(BUMPER, "Repair", "Repair"))
    rows = case.remove(ABSORBER)
    row = one(rows)
    check(not row.get("main") and row.get("adjusted_cost") == 76.0 and mains(rows) == [OWN_LINE]
          and one(rows, OWN_LINE).get("adjusted_cost") == 0.0,
          "the review's case (the bumper on Repair, the absorber removed): the absorber line charged 76.00, the bumper's "
          "own line alone disallowed (was: the absorber line disallowed, 0.00)", (terms(row), mains(rows)))

    case = Case(TARSA, [item(BUMPER, "Repair", "Repair")])
    case.items = [r for r in case.items if r["part_name"] == CLIPS_LINE]  # only the fitting kept
    rows = case.sync()
    check(mains(rows) == [OWN_LINE] and one(rows, OWN_LINE).get("discount_pct") == 1.0 and not one(rows).get("main"),
          "H1: only a fitting kept -- the bumper's own row is made again, and it is its own row (Repair)", mains(rows))

    hand = {"part_name": OWN_LINE, "condition": "Torn", "action": "", "qty": 1.0, "workshop_est": 380.0,
            "discount_pct": 0.2, "adjusted_cost": 0.0, "is_net_item": False, "origin": "typed", "source_part": None,
            "stale": False}
    case = Case(TARSA, [item(BUMPER, "Repair", "Repair")])
    case.items = [hand]
    rows = case.sync()
    check(held(rows, OWN_LINE) == [(None, 380.0, False)] and not mains(rows) and one(rows).get("discount_pct") == 0.2,
          "a hand line in the bumper's own words: it stands for that line; no kit line becomes the bumper's own row",
          [terms(r) for r in rows])

    db = SessionLocal()
    try:
        ask = {"make": MAKE, "model": TARSA, "damaged_parts": [BUMPER]}
        plain = suggest(db, existing_items=[OWN_LINE], **ask)
        with_held = suggest(db, existing_items=[OWN_LINE], held=True, **ask)
        empty = suggest(db, existing_items=[], held=True, **ask)
    finally:
        db.close()
    group = next(g for g in plain["groups"] if g["reason"] == "damaged")
    group_h = next(g for g in with_held["groups"] if g["reason"] == "damaged")
    check("held" not in group and OWN_LINE not in [ln["name"] for ln in group["lines"]],
          "suggest() as before: the line already in Annex A left out, no 'held'", group)
    check(group_h["lines"] == group["lines"] and [ln["name"] for ln in group_h["held"]] == [OWN_LINE]
          and group_h["held"][0]["kind"] == "part",
          "suggest(held=True): the same lines, and the one left out under 'held'", group_h.get("held"))
    check(next(g for g in empty["groups"] if g["reason"] == "damaged")["held"] == [],
          "... nothing held when nothing is in Annex A")


# ============================================================ 7


def filed(client, model, items) -> str:
    rid, data = T.new_draft(client, make=MAKE, model=model, items=items)
    r = client.post(f"/intake/{rid}/finalize", json={"data": data})
    assert r.status_code == 200, r.text[:300]
    return rid


def index_of(client, rid, part) -> int:
    items = client.get(f"/reports/{rid}").json()["data"]["damage_summary"]
    return next(i for i, it in enumerate(items) if it.get("part") == part)


def api_remove(client, rid, part) -> list[dict]:
    r = client.delete(f"/reports/{rid}/damage-items/{index_of(client, rid, part)}")
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def api_add(client, rid, part, condition="Cracked") -> list[dict]:
    r = client.post(f"/reports/{rid}/damage-items", json={"part": part, "condition": condition})
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def api_price(client, rid, wording, est) -> list[dict]:
    rows = T.annex(client, rid)
    for r in rows:
        if r["part_name"] == wording and not r.get("stale"):
            r["workshop_est"] = est
    r = client.put(f"/reports/{rid}/annex-a", json={"items": rows})
    assert r.status_code == 200, r.text[:300]
    return T.annex(client, rid)


def section_api(admin) -> None:
    print("\n7. end to end through the case page")
    rid = filed(admin, TARSA, [item(ABSORBER)])
    steps = [("priced", held(api_price(admin, rid, ABS_LINE, 95.0)))]
    steps.append(("bumper added", held(api_add(admin, rid, BUMPER, "Torn"))))
    steps.append(("absorber removed", held(api_remove(admin, rid, ABSORBER))))
    steps.append(("absorber added back", held(api_add(admin, rid, ABSORBER))))
    admin.post(f"/reports/{rid}/annex-a/prefill")
    steps.append(("Prefill", held(T.annex(admin, rid))))
    check(all(len(s[1]) == 1 and s[1][0][1] == 95.0 and not s[1][0][2] for s in steps),
          "the review's order: one absorber line, the person's 95.00, at every step", steps)

    rid = filed(admin, TARSA, [item(BUMPER, "Torn"), item(ABSORBER)])
    steps = [("filed", held(T.annex(admin, rid)))]
    steps.append(("bumper removed", held(api_remove(admin, rid, BUMPER))))
    steps.append(("priced", held(api_price(admin, rid, ABS_LINE, 95.0))))
    steps.append(("bumper added back", held(api_add(admin, rid, BUMPER, "Torn"))))
    check(all(len(s[1]) == 1 and not s[1][0][2] for s in steps) and steps[-1][1] == [(ABSORBER, 95.0, False)],
          "the other way (the bumper removed, the absorber priced, the bumper back): one line at every step", steps)


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_forward), ("2", section_reverse), ("3", section_orders), ("4", section_sided),
                         ("5", section_rules), ("6", section_p2), ("7", lambda: section_api(admin))):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
