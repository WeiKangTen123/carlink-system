"""Small batch 2: two Annex A faults from review-sb1 ("pre-existing, outside
this PR") -- offline: TestClient, a scratch database and storage, no AI call.

P1. A car map part's line printed twice. A car map part (taxonomy.
CAR_MAP_PARTS: "Front Bumper Absorber") has no past kit of its own; its
line sits in the kit of the panel it is fitted to ("Front bumper absorber"
in the bumper's). Before: a person priced the absorber's row (95), the
bumper was added, the absorber removed -- its row went stale and the
bumper's kit added a fresh copy (90) -- and the absorber added back:
two live absorber lines, 95 + 90. The other way round too (the bumper
removed while the absorber stays). Now (prefill.sync_annex_a):
  - a removed car map part's row holds its line, stale: the panel's kit
    prints no copy beside it, a person sees "check" (Keep or Remove), and
    the row is the part's own again, following its condition, when the
    part is added back. (A first try moved it into the panel's kit; it
    kept the removed part's condition there -- a Repair 0.00 under a panel
    on Replace, marked "you" -- and never followed the part again:
    review-sb2 M1, sections 1, 3 and 8.)
  - a removed panel's row of a listed car map part's line, that part with
    no row of its own, becomes that part's own row (stale_rows /
    _take_as_own), in any sync.

P2. A part's extra line taken for the part's own row. suggest() leaves out
the lines already in Annex A, the part's own line among them, and the
main row was picked from the rest: the bumper on Repair made a fresh
"Front bumper absorber" its own row, disallowed in full (0.00). Now the
part's own line is chosen from the whole kit (suggest(held=True)).

  1. P1, the review's order: the absorber priced alone, the bumper added,
     the absorber removed (its row waits, stale, "check", the bumper's kit
     printing no copy) and added back (its own row again: one line);
     [Remove] on the waiting row: the kit's line comes, once; a Repair
     absorber's row waits as it was; a person's own 10% stays;
  2. P1 the other way: the bumper removed while the absorber stays (the
     bumper's line becomes the absorber's own row, taking its condition,
     remarks and Repair rule), priced, the bumper added back: one line;
     and without a price in between;
  3. P1 in more orders: both removed and added back one at a time, in
     each order; back and forth twice: never more than one line;
  4. a sided car map part ("Left Front Bumper Bracket", the kit's
     "Front bumper side bracket LH"): held stale by the left bracket's
     row, taken over from the bumper; the right bracket never takes the
     left one's line, nor the left bracket a row with no side;
  5. the rules kept: a line unticked under the bumper; a sync without
     the price book, then with it; a row a person pressed Keep on;
  6. P2: an extra line rebuilt beside the part's kept own row is not the
     part's own (no Repair); a line deleted in Annex A, or [Remove]d off a
     removed absorber, comes back not as the part's own (the review's
     case); H1 (only fittings kept: the part's own row is made again, and
     is its own); a hand line with the part's wording; suggest(held=True)
     and suggest() as before;
  7. end to end through the case page: the review's order and the other
     way, one line at every step;
  8. review-sb2: G2 (no Annex A edit by anyone: the absorber's Repair line
     never ends up disallowed under the bumper as "you"); E and F (a
     looked-up price: the absorber's condition reaches its line again
     after a remove and re-add, the same total as with no cycle); M2 (a
     bracket whose side was never confirmed: one line, not 40 + 48); L1
     (two brackets whose sides nobody confirmed: one's price is never
     taken as the other's own row); L2 (the bumper removed in a sync
     without the price book: the same as with it);
  9. review-sb2 N1, through the case page: the bumper's fittings
     checklist never offers a line a car map part's row holds, waiting
     (stale) or with no side (fittings.suggestions, prefill.car_map_holds):
     ticked, it printed the line twice once the bracket was back.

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
from app.parts.fittings import managed  # noqa: E402
from app.parts.history import family_of, normalise_item, suggest  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402
from app.reports.review import annex_a_state  # noqa: E402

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
                                    "workshop_est", "adjusted_cost", "origin", "stale")}


def waiting(items, wording=ABS_LINE) -> dict:
    """The one stale row worded so, else {}."""
    found = [r for r in rows_of(items, wording) if r.get("stale")]
    return found[0] if len(found) == 1 else {}


def state(case: "Case", row: dict) -> str:
    """The row's state on the Annex A tab (review.annex_a_state): "check"
    asks a person, "you" doesn't."""
    return annex_a_state(row, {d["part"] for d in case.damage}, False)[0]


# ============================================================ 1


def priced_absorber_then_bumper(condition: str = "Cracked", remarks: str = "Replace", **values) -> tuple[Case, str]:
    """The absorber filed alone, a person prices its row 95.00 (values on
    top), then the bumper is added. Answers the case and the row's id."""
    case = Case(TARSA, [item(ABSORBER, condition, remarks)])
    case.type_price(ABS_LINE, 95.0, **values)
    line_id = one(case.items).get("line_id")
    case.add(item(BUMPER, "Torn", "Replace"))
    return case, line_id


def lookup_absorber_then_bumper(condition: str = "Cracked", remarks: str = "Replace") -> tuple[Case, str]:
    """As priced_absorber_then_bumper, the 95.00 a looked-up price (origin
    "lookup": a person's, but not typed, so it follows tab 1)."""
    case, line_id = priced_absorber_then_bumper(condition, remarks)
    for r in case.items:
        if r.get("line_id") == line_id:
            r["origin"] = "lookup"
    case.sync()
    return case, line_id


def section_review_order() -> None:
    print("\n1. P1, the review's order: the absorber priced alone, the bumper added, the absorber removed and added back")
    case, line_id = priced_absorber_then_bumper()
    check(held(case.items) == [(ABSORBER, 95.0, False)],
          "(the bumper added: the absorber's own row stands, the bumper's kit doesn't print it again)", held(case.items))
    total = case.annex.get("total_adjusted_cost")

    rows = case.remove(ABSORBER)
    row = waiting(rows)
    check(held(rows) == [(ABSORBER, 95.0, True)],
          "absorber removed: its line once -- its own row, stale, 95.00; the bumper's kit prints no copy beside it "
          "(was: stale 95 + a fresh 90)", held(rows))
    check(row.get("line_id") == line_id and row.get("origin") == "typed" and row.get("main")
          and (row.get("condition"), row.get("action"), row.get("discount_pct")) == ("Cracked", "Replace", 0.2)
          and state(case, row) == "check",
          "... untouched, and shown as 'check' for a person (Keep or Remove)", terms(row))
    check(mains(rows) == [OWN_LINE] and case.annex.get("total_adjusted_cost") == total,
          "... the bumper keeps exactly one own row; the Annex A total counts the line once, as before", mains(rows))

    rows = case.add(item(ABSORBER))
    check(held(rows) == [(ABSORBER, 95.0, False)] and one(rows).get("line_id") == line_id and one(rows).get("main"),
          "absorber added back: its own row again, once, 95.00 (was two live lines, 95 + 90)", held(rows))
    rows = case.sync()
    total = sum(r["workshop_est"] for r in rows_of(rows, ABS_LINE))
    check(held(rows) == [(ABSORBER, 95.0, False)] and total == 95.0,
          "... and on the next sync (Prefill): once, counted once", (held(rows), total))

    # A person's answer to the "check": [Remove].
    case, line_id = priced_absorber_then_bumper()
    case.remove(ABSORBER)
    case.items = [r for r in case.items if r.get("line_id") != line_id]
    rows = case.sync()
    check(held(rows) == [(BUMPER, 90.0, False)] and not one(rows).get("main"),
          "[Remove] on the waiting row: the bumper's kit line comes from the book, once (90.00), not its own row",
          held(rows))
    rows = case.add(item(ABSORBER))
    check(held(rows) == [(BUMPER, 90.0, False)],
          "... the absorber added back then: still once (the kit's line stands for it)", held(rows))

    # The absorber on Repair (disallowed in full) when it is removed.
    case, _ = priced_absorber_then_bumper(condition="Repair", remarks="Repair")
    total = case.annex.get("total_adjusted_cost")
    rows = case.remove(ABSORBER)
    row = waiting(rows)
    check(held(rows) == [(ABSORBER, 95.0, True)] and row.get("condition") == "Repair" and row.get("adjusted_cost") == 0.0
          and state(case, row) == "check" and case.annex.get("total_adjusted_cost") == total,
          "a Repair absorber removed: its row waits as it was (Repair, 0.00), 'check' -- never put under the bumper",
          terms(row))

    # A person's own discount stays.
    case, _ = priced_absorber_then_bumper(discount_pct=0.1)
    rows = case.remove(ABSORBER)
    check(waiting(rows).get("discount_pct") == 0.1 and waiting(rows).get("adjusted_cost") == 85.5,
          "a person's own 10% stays on the waiting row (85.50)", terms(waiting(rows)))
    rows = case.add(item(ABSORBER))
    check(one(rows).get("discount_pct") == 0.1 and len(held(rows)) == 1, "... and when the absorber is back", held(rows))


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
            # One line at every step, the person's, always the absorber's
            # own row: live while the absorber is listed, stale (Keep or
            # Remove) while it isn't -- the bumper's kit never copies it.
            ok = (ok and len(h) == 1 and h[0][0] == ABSORBER and h[0][1] == 95.0 and h[0][2] == (ABSORBER not in listed)
                  and ids == [line_id])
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
    row = waiting(rows, LH_LINE)
    check(held(rows, LH_LINE) == [(LBRACKET, 55.0, True)] and row.get("line_id") == line_id and row.get("main"),
          "left bracket removed: its LH row waits, stale, once; the bumper's kit prints no LH copy (60.00)", terms(row))
    check(live(rows, RH_LINE) == [(RBRACKET, 0.0, False)], "... the right bracket's RH row untouched", held(rows, RH_LINE))
    rows = case.add(item(LBRACKET))
    check(held(rows, LH_LINE) == [(LBRACKET, 55.0, False)], "left bracket added back: its own LH row, once",
          held(rows, LH_LINE))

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
          "a sync without the price book (staff): the row stays stale, once", held(rows))
    rows = case.sync()
    check(held(rows) == [(ABSORBER, 95.0, True)],
          "... the next sync with it: still the one waiting row, the kit prints no copy", held(rows))
    rows = case.add(item(ABSORBER), price_book=False)
    check(held(rows) == [(ABSORBER, 95.0, False)] and one(rows).get("line_id") == line_id,
          "... the absorber added back (staff): its own row, once", held(rows))

    case, line_id = priced_absorber_then_bumper()
    case.remove(ABSORBER)
    for r in case.items:
        if r.get("line_id") == line_id:
            r["source_part"], r["stale"] = None, False  # [Keep]: a hand line now
    rows = case.sync()
    check(held(rows) == [(None, 95.0, False)],
          "[Keep] on the waiting row (a hand line now): it stands for the kit's line, no copy", held(rows))
    rows = case.add(item(ABSORBER))
    check(held(rows) == [(None, 95.0, False)], "... the absorber added back: still the one hand line", held(rows))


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
    line_id = one(case.items).get("line_id")
    case.add(item(BUMPER, "Repair", "Repair"))
    rows = case.remove(ABSORBER)
    check(waiting(rows).get("adjusted_cost") == 76.0 and mains(rows) == [OWN_LINE]
          and one(rows, OWN_LINE).get("adjusted_cost") == 0.0,
          "the review's case (the bumper on Repair, the absorber removed): the absorber's row waits at 76.00, the "
          "bumper's own line alone disallowed", (terms(waiting(rows)), mains(rows)))
    case.items = [r for r in case.items if r.get("line_id") != line_id]  # [Remove]
    rows = case.sync()
    row = one(rows)
    check(not row.get("main") and row.get("discount_pct") == 0.2 and row.get("adjusted_cost") == 72.0
          and mains(rows) == [OWN_LINE],
          "... [Remove]d: the kit's absorber line comes beside the kept 'Front bumper' -- not the bumper's own row, "
          "charged 72.00 (was main, Repair, 0.00)", terms(row))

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
    check(all(len(s[1]) == 1 and s[1][0][:2] == (ABSORBER, 95.0) and s[1][0][2] == (s[0] == "absorber removed")
              for s in steps),
          "the review's order: one absorber line, the person's 95.00, at every step -- stale only while the absorber "
          "is off the list", steps)

    rid = filed(admin, TARSA, [item(BUMPER, "Torn"), item(ABSORBER)])
    steps = [("filed", held(T.annex(admin, rid)))]
    steps.append(("bumper removed", held(api_remove(admin, rid, BUMPER))))
    steps.append(("priced", held(api_price(admin, rid, ABS_LINE, 95.0))))
    steps.append(("bumper added back", held(api_add(admin, rid, BUMPER, "Torn"))))
    check(all(len(s[1]) == 1 and not s[1][0][2] for s in steps) and steps[-1][1] == [(ABSORBER, 95.0, False)],
          "the other way (the bumper removed, the absorber priced, the bumper back): one line at every step", steps)


# ============================================================ 8 (review-sb2)


def section_sb2() -> None:
    print("\n8. review-sb2")
    # G2: no Annex A edit by anyone (prices confirmed once, at filing).
    case = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER, "Repair", "Repair")])
    for r in case.items:
        if r.get("price_source") == "book":
            r["price_confirmed"] = True
    case.sync()
    steps = [held(case.remove(BUMPER)), held(case.add(item(BUMPER, "Torn", "Replace")))]
    check(steps == [[(ABSORBER, 90.0, False)]] * 2 and one(case.items).get("adjusted_cost") == 0.0,
          "G2: the bumper removed and added back: the line is the absorber's own row (Repair, 0.00), once", steps)
    rows = case.remove(ABSORBER)
    row = waiting(rows)
    check(held(rows) == [(ABSORBER, 90.0, True)] and state(case, row) == "check" and not live(rows),
          "G2: the absorber removed: its row waits, stale, 'check' -- never the bumper's line disallowed as 'you' "
          "(was: 'Repair', 0.00, 'you', under a bumper on Replace)", (terms(row), state(case, row)))
    case.items = [r for r in case.items if r.get("line_id") != row.get("line_id")]  # [Remove]
    rows = case.sync()
    check(held(rows) == [(BUMPER, 90.0, False)] and one(rows).get("adjusted_cost") == 72.0
          and one(rows).get("condition") == "",
          "G2: ... [Remove]d: the bumper's plain kit line, 72.00 (as production charges it)", terms(one(rows)))

    # E: a looked-up price, the absorber removed and added back on Repair.
    control, _ = lookup_absorber_then_bumper()
    control.patch_part(ABSORBER, "Repair", "Repair")
    case, _ = lookup_absorber_then_bumper()
    case.remove(ABSORBER)
    rows = case.add(item(ABSORBER, "Repair", "Repair"))
    row = one(rows)
    check(held(rows) == [(ABSORBER, 95.0, False)] and row.get("condition") == "Repair" and row.get("adjusted_cost") == 0.0
          and case.annex.get("total_adjusted_cost") == control.annex.get("total_adjusted_cost"),
          "E: a looked-up price, the absorber removed and back on Repair: its own row disallowed (0.00), the same "
          "total as with no remove (was 76.00 under the bumper)", (terms(row), case.annex.get("total_adjusted_cost"),
                                                                    control.annex.get("total_adjusted_cost")))

    # F: on Repair when removed, back on Replace.
    control, _ = lookup_absorber_then_bumper()
    case, _ = lookup_absorber_then_bumper("Repair", "Repair")
    rows = case.remove(ABSORBER)
    check(waiting(rows).get("adjusted_cost") == 0.0, "(F: on Repair when removed: its row waits at 0.00)",
          terms(waiting(rows)))
    rows = case.add(item(ABSORBER, "Cracked", "Replace"))
    row = one(rows)
    check(held(rows) == [(ABSORBER, 95.0, False)] and row.get("condition") == "Cracked" and row.get("adjusted_cost") == 76.0
          and case.annex.get("total_adjusted_cost") == control.annex.get("total_adjusted_cost"),
          "F: ... back on Replace: its own row charged again (76.00), the same total as with no remove (was 0.00)",
          terms(row))

    # M2: a bracket whose side was never confirmed.
    unconfirmed = {**item(LBRACKET), "side_inferred": True, "human_verified": False}
    case = Case(TARSA, [dict(unconfirmed)])
    case.type_price(UNSIDED_LINE, 50.0)
    case.add(item(BUMPER, "Torn", "Replace"))
    steps = [("bumper added", held(case.items, UNSIDED_LINE), held(case.items, LH_LINE))]
    case.remove(LBRACKET)
    steps.append(("bracket removed", held(case.items, UNSIDED_LINE), held(case.items, LH_LINE)))
    case.add(dict(unconfirmed))
    steps.append(("bracket back", held(case.items, UNSIDED_LINE), held(case.items, LH_LINE)))
    check([s[1:] for s in steps] == [([(LBRACKET, 50.0, False)], []), ([(LBRACKET, 50.0, True)], []),
                                     ([(LBRACKET, 50.0, False)], [])],
          "M2: the side never confirmed -- its row with no side holds the kit's LH line while removed: one bracket "
          "line at every step (was 40.00 + 48.00)", steps)

    # L1: two brackets whose sides nobody confirmed.
    right = {**item(RBRACKET), "side_inferred": True, "human_verified": False}
    left = {**item(LBRACKET, "Scratched"), "side_inferred": True, "human_verified": False}
    case = Case(TARSA, [right])
    case.type_price(UNSIDED_LINE, 50.0)
    case.remove(RBRACKET)
    rows = case.add(left)
    mine = [r for r in rows_of(rows, UNSIDED_LINE) if r.get("source_part") == LBRACKET]
    check(held(rows, UNSIDED_LINE) == [(RBRACKET, 50.0, True), (LBRACKET, 0.0, False)]
          and state(case, waiting(rows, UNSIDED_LINE)) == "check" and mine and mine[0].get("condition") == "Scratched",
          "L1: the right bracket's 50.00 is never taken as the left bracket's own row: it waits, 'check'; the left "
          "bracket gets its own (unpriced) row", held(rows, UNSIDED_LINE))

    # L2: the other way runs in a sync without the price book too.
    staff = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER, "Repair", "Repair")])
    admin = Case(TARSA, [item(BUMPER, "Torn", "Replace"), item(ABSORBER, "Repair", "Repair")])
    s_rows, a_rows = staff.remove(BUMPER, price_book=False), admin.remove(BUMPER)
    check(held(s_rows) == held(a_rows) == [(ABSORBER, 90.0, False)] and terms(one(s_rows)) == terms(one(a_rows))
          and one(s_rows).get("adjusted_cost") == 0.0,
          "L2: the bumper removed in a sync without the price book: the line becomes the absorber's own row as in "
          "one with it (Repair, 0.00)", (terms(one(s_rows)), terms(one(a_rows))))

# ============================================================ 9 (review-sb2 N1)


def offered(client, rid, part=BUMPER) -> list[str]:
    """The part's fittings checklist on the case page: the lines it offers."""
    r = T.ask(client, rid, [{"part": part}])
    assert r.status_code == 200, r.text[:300]
    return [ln["name"] for ln in r.json()["parts"][0]["lines"]]


def tick_all(client, rid, names, part=BUMPER) -> None:
    """A person ticks every line the checklist offers under `part` and saves
    (PUT .../fittings/{i}): the lines shown ticked, as they stand, and those."""
    shown = [{"name": x["part_name"], "qty": x.get("qty") or 1, "condition": x.get("condition") or "Necessary",
              "nett": bool(x.get("is_net_item")), "line_id": x.get("line_id")}
             for x in T.annex(client, rid) if managed(x, prefill._part_key(part))]
    r = client.put(f"/reports/{rid}/fittings/{index_of(client, rid, part)}",
                   json={"lines": shown + [{"name": n, "qty": 1, "condition": "Necessary"} for n in names]})
    assert r.status_code == 200, r.text[:300]


def section_n1(admin) -> None:
    print("\n9. review-sb2 N1: the bumper's checklist and a removed bracket's waiting row (the case page)")
    rid = filed(admin, TARSA, [item(LBRACKET)])
    api_price(admin, rid, LH_LINE, 55.0)
    api_add(admin, rid, BUMPER, "Torn")
    rows = api_remove(admin, rid, LBRACKET)
    names = offered(admin, rid)
    check(held(rows, LH_LINE) == [(LBRACKET, 55.0, True)] and LH_LINE not in names and len(names) > 0,
          "N1: the bracket removed: the bumper's checklist doesn't offer the LH line its waiting row holds; its "
          "other lines still are (was: 'Front bumper side bracket LH' offered)", (held(rows, LH_LINE), names))
    tick_all(admin, rid, names)
    rows = api_add(admin, rid, LBRACKET)
    check(held(rows, LH_LINE) == [(LBRACKET, 55.0, False)] and all(rows_of(rows, n) for n in names),
          "N1: every offered line ticked, the bracket added back: one LH line, the person's 55.00 (was 55.00 and an "
          "unpriced one under the bumper); the ticked lines are on Annex A", held(rows, LH_LINE))

    # A bracket whose side was never confirmed: its row with no side holds
    # the LH line too, as in the sync's kit (M2) -- listed or removed.
    rid = filed(admin, TARSA, [{**item(LBRACKET), "side_inferred": True, "human_verified": False}])
    api_price(admin, rid, UNSIDED_LINE, 50.0)
    api_add(admin, rid, BUMPER, "Torn")
    steps = [("bracket listed", offered(admin, rid))]
    api_remove(admin, rid, LBRACKET)
    steps.append(("bracket removed", offered(admin, rid)))
    tick_all(admin, rid, steps[-1][1])
    rows = api_add(admin, rid, LBRACKET)
    lines = held(rows, UNSIDED_LINE) + held(rows, LH_LINE)
    check(all(LH_LINE not in s[1] and len(s[1]) > 0 for s in steps) and lines == [(LBRACKET, 50.0, False)],
          "N1: the side never confirmed: the bumper's checklist offers the LH line neither while the bracket is "
          "listed nor while it is removed; the bracket back, one bracket line, 50.00 (was 50.00 and an unpriced LH)",
          (steps, lines))


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_review_order), ("2", section_reverse), ("3", section_orders), ("4", section_sided),
                         ("5", section_rules), ("6", section_p2), ("7", lambda: section_api(admin)),
                         ("8", section_sb2), ("9", lambda: section_n1(admin))):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
