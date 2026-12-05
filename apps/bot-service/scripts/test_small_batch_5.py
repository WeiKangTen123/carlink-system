"""Small batch 5 -- offline: TestClient, a scratch database and storage, no
AI call.

Fix 1, review-sb4 N4 and review-sb3 N1: the last five order-dependent
Annex A results in the sb4 reviewer's 30-case matrix. Two car map brackets
with one bumper kit line between them printed one line or two, depending on
the order things were filed in -- and in some orders one line stood for two
damaged brackets:
  - N4 (a kit line with no side, "Front bumper side bracket" 58): a
    confirmed left bracket and one placed right, filed with the bumper or
    the bumper first -- ONE line for both (the sync's fold, prefill._covered,
    let a line stand for any number of car map parts); the brackets priced
    first, two;
  - sb3 N1 (no bumper yet): a confirmed or placed bracket's own row with no
    side stood for a second bracket too, so the brackets priced before the
    bumper came printed one row, filed with it two.
Now (prefill.sync_annex_a) a line stands for as many car map parts as its
qty -- one, unless the line is priced for two (review-sb5 M1) --
(_line_standing_for: never a car map part's own row, never a line other
parts already fill -- `taken`, _has_room; the line on the part's own side
first, review-sb5 L2), parts with the surest side claim first (_fold_rank:
confirmed, then placed, then "(side undetermined)"; among equals by name),
so neither the filing order nor the damage list's order changes the lines
or the units charged. When in doubt, two parts get two lines: a visible
"needs price" row, never a hidden one. The rows still print in the damage
list's order, as on master (review-sb5 M2, CI on PR #93).

  1. the five cases, in the three orders and with the brackets listed both
     ways: two lines and two units, every order (was 1 or 2);
  2. no bumper: two brackets, two rows (was one -- review-sb3 N1, probe q2
     (a), q6 (h1)/(h2));
  3. a kit line with no side and two brackets of no confirmed side (Duna
     right + left, right + undetermined, left + undetermined): two lines (was
     one in every order); which bracket the kit line stands for, whatever
     the list's order;
  4. the damage list's order: the kit line stands for the part with the
     surest side (probe q2 (g)/(g2));
  5. a person's hand line with no side stands for one bracket, not two --
     one typed qty 2 for both (review-sb5 M1); the line on a part's own
     side first (review-sb5 L2);
  6. the rules kept: a single bracket as before in every order; no priced,
     typed or looked-up row deleted or re-priced at any step (by line id);
     a staff sync after an admin one changes nothing; a waiting (stale)
     line never stands for a part (review-sb5 N2); the case page;
  7. what a saved case sees on its next sync: the second bracket's own
     "needs price" row, nothing else touched;
  8. the rows still print in the damage list's order (as on master): only
     which line a part claims follows _fold_rank -- checked on every sync
     in this file (CI on PR #93: test_carmap_names; review-sb5 M2);
  9. a kit line priced for two (Pira's bracket line x2, Vexa's "Boot lid
     gas stay" x2): the same UNITS in every order, every listing (review-sb5
     M1: 32e05b1 added a third strut's row);
  10. a line whose qty is no finite number ("inf", 1e999, a 310-digit qty
      text) beside a bracket: the sync runs, the rows as with a finite qty
      (review-sb5 L4: 999e2c8 raised OverflowError on every sync).

    python scripts/test_small_batch_5.py

Makes, models, references, plates and names are made up.
"""

import sys
from itertools import permutations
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
from app.reports.annex_lines import ensure_line_ids  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastAnnexLine  # noqa: E402

T = S.T
check = T.check
TARSA, BUMPER, LBRACKET, RBRACKET = S.TARSA, S.BUMPER, S.LBRACKET, S.RBRACKET
LH_LINE, RH_LINE, UNSIDED_LINE = S.LH_LINE, S.RH_LINE, S.UNSIDED_LINE
UNDET = "Front Bumper Bracket (side undetermined)"
# Two more made-up Zentoro books (2 past cases each): Kivo's bumper kit has
# the right side bracket only ("... RH", 62), Duna's a bracket line with no
# side (58). Tarsa (test_small_batch_2) has "... LH" only (60).
KIVO, DUNA = "Kivo", "Duna"
KIT = {TARSA: (LH_LINE, 60.0), KIVO: (RH_LINE, 62.0), DUNA: (UNSIDED_LINE, 58.0)}
PRICES = {RBRACKET: 50.0, LBRACKET: 45.0, UNDET: 40.0}
# And two with a line priced for TWO (qty 2, review-sb5 M1): Pira's bumper
# kit "Front bumper side bracket" x2 (58 each), Vexa's boot lid kit "Boot
# lid gas stay" x2 (35 each) -- one line for both brackets / both struts.
PIRA, VEXA = "Pira", "Vexa"
BOOT_LID, LSTRUT, RSTRUT = "Boot Lid", "Left Boot Lid Strut", "Right Boot Lid Strut"
USTRUT, STAY_LINE = "Boot Lid Strut (side undetermined)", "Boot lid gas stay"
BOOKS = {
    KIVO: (("Front bumper", "Torn", 1, 400.0), (RH_LINE, "Necessary", 1, 62.0)),
    DUNA: (("Front bumper", "Torn", 1, 400.0), (UNSIDED_LINE, "Necessary", 1, 58.0)),
    PIRA: (("Front bumper", "Torn", 1, 400.0), (UNSIDED_LINE, "Necessary", 2, 58.0)),
    VEXA: (("Boot lid", "Torn", 1, 500.0), (STAY_LINE, "Necessary", 2, 35.0)),
}


def add_books() -> None:
    db = SessionLocal()
    try:
        for model, book in BOOKS.items():
            if db.query(PastAnnexLine).filter(PastAnnexLine.make == S.MAKE, PastAnnexLine.model == model).first():
                continue
            for ref in (f"CL 99{model[:1]}01", f"CL 99{model[:1]}02"):
                for item, cond, qty, est in book:
                    db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=S.MAKE, model=model,
                                         make_model_raw=f"{S.MAKE} {model}", item=item, item_key=normalise_item(item),
                                         family=family_of(item), condition=cond, qty=qty, section="list",
                                         workshop_est=est * qty, adjusted_cost=round(est * qty * 0.8, 2),
                                         origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def unconfirmed(part: str, condition: str = "Cracked") -> dict:
    """A bracket whose side the pipeline inferred and no person confirmed
    (prefill.side_unconfirmed): its own row is worded with no side."""
    return {**S.item(part, condition), "side_inferred": True, "human_verified": False}


# Ru / Lu: placed right / left by the AI, not confirmed; Rc / Lc: confirmed;
# U: "(side undetermined)".
BRACKET = {"Ru": lambda: unconfirmed(RBRACKET), "Lu": lambda: unconfirmed(LBRACKET),
           "Rc": lambda: S.item(RBRACKET), "Lc": lambda: S.item(LBRACKET), "U": lambda: S.item(UNDET)}
PART = {"Ru": RBRACKET, "Lu": LBRACKET, "Rc": RBRACKET, "Lc": LBRACKET, "U": UNDET}
STRUT = {"Ru": lambda: unconfirmed(RSTRUT), "Lu": lambda: unconfirmed(LSTRUT),
         "Rc": lambda: S.item(RSTRUT), "Lc": lambda: S.item(LSTRUT), "U": lambda: S.item(USTRUT)}
STRUT_PART = {"Ru": RSTRUT, "Lu": LSTRUT, "Rc": RSTRUT, "Lc": LSTRUT, "U": USTRUT}
# family: (its panel, filed "Torn"; the parts' makers; their names)
FAMILY = {"bracket": (lambda: S.item(BUMPER, "Torn"), BRACKET, PART),
          "strut": (lambda: S.item(BOOT_LID, "Torn"), STRUT, STRUT_PART)}
ORDERS = ("priced first", "bumper first", "together")


def in_order(rows) -> list[tuple]:
    """Sorted, a hand line's source part (None) first."""
    return sorted(rows, key=lambda b: tuple("" if v is None else str(v) for v in b))


def brackets(items) -> list[tuple]:
    """(wording, source part, estimate) of every LIVE bracket line, any side
    or none, sorted."""
    return in_order((r["part_name"], r.get("source_part"), r.get("workshop_est")) for r in items
                    if not r.get("stale") and prefill.line_key(r.get("part_name") or "")[0]
                    == prefill.line_key(UNSIDED_LINE)[0])


def lines(items) -> list[tuple]:
    """(wording, source part) of every live bracket line."""
    return in_order(b[:2] for b in brackets(items))


def units(items, wording: str = UNSIDED_LINE) -> float:
    """The units charged for `wording`'s family (any side or none): the
    qty of every live line of it, summed -- one line x2 is two brackets
    (review-sb5 M1: the order checks counted lines, not units)."""
    norm = prefill.line_key(wording)[0]
    return sum(float(r.get("qty") or 1) for r in items
               if not r.get("stale") and prefill.line_key(r.get("part_name") or "")[0] == norm)


def price_own(case: "S.Case", parts) -> None:
    """A person types the price on each listed part's own unpriced row."""
    changed = False
    for r in case.items:
        src = r.get("source_part")
        if src in parts and not r.get("stale") and not float(r.get("workshop_est") or 0):
            r.update(workshop_est=PRICES.get(src, 44.0), origin="typed", price_source="typed", prefilled=False)
            changed = True
    if changed:
        case.sync()


def filed(model: str, combo, order: str, family: str = "bracket") -> "S.Case":
    """The panel and the parts `combo` (keys of BRACKET / STRUT), in
    `order`; each part's own row priced by a person, if it has one."""
    panel, make, part_of = FAMILY[family]
    parts = [part_of[c] for c in combo]
    if order == "priced first":
        case = S.Case(model, [make[c]() for c in combo])
        price_own(case, parts)
        case.add(panel())
    elif order == "bumper first":
        case = S.Case(model, [panel()])
        for c in combo:
            case.add(make[c]())
        price_own(case, parts)
    else:
        case = S.Case(model, [panel()] + [make[c]() for c in combo])
        price_own(case, parts)
    return case


def every_order(model: str, combo, family: str = "bracket", every_list: bool = False) -> dict:
    """{order: the case} for the three orders, and again with the parts
    listed the other way round (every_list: in every order)."""
    out = {}
    listings = list(dict.fromkeys(permutations(combo))) if every_list else [tuple(combo), tuple(reversed(combo))]
    for listed in listings:
        for order in ORDERS:
            key = (order, listed) if every_list else (order, listed != tuple(combo))
            out[key] = filed(model, listed, order, family)
    return out


def out_of_list_order(before: list[dict], case: "S.Case") -> list | None:
    """None if the table the last sync made from `before` is in the
    order master printed it: the rows kept from `before` first, as they
    were, then the new rows -- List, then S/Nett -- by their part's place:
    canonical parts, then car map parts, each in the damage list's order
    (prefill.sync_annex_a, _in_list_order). Which line a car map part
    claims follows _fold_rank; where its row prints must not (CI on PR
    #93: test_carmap_names). Else what is out of order."""
    names = [d["part"] for d in case.damage]
    kept = [r["line_id"] for r in ensure_line_ids([dict(r) for r in before])
            if not prefill._machine_owned(r, set(names))]
    ids = [r.get("line_id") for r in case.items]
    if ids[:len(kept)] != kept:
        return ["kept rows moved", kept, ids]

    def place(r: dict) -> tuple:
        part = r.get("source_part")
        return (bool(r.get("is_net_item")), part not in names, part in prefill.CAR_MAP_PARTS,
                names.index(part) if part in names else 0)

    new = case.items[len(kept):]
    if [place(r) for r in new] != sorted(place(r) for r in new):
        return [(r["part_name"], r.get("source_part")) for r in new]
    return None


SYNCS = {"checked": 0, "out of order": []}
_sync = S.Case.sync


def _checked_sync(self, price_book: bool = True) -> list[dict]:
    """S.Case.sync, every one in this file checked by out_of_list_order."""
    before = [dict(r) for r in self.items]
    out = _sync(self, price_book)
    SYNCS["checked"] += 1
    wrong = out_of_list_order(before, self)
    if wrong:
        SYNCS["out of order"].append((self.model, [d["part"] for d in self.damage], price_book, wrong))
    return out


S.Case.sync = _checked_sync


def kit(model: str) -> tuple:
    return (KIT[model][0], BUMPER, KIT[model][1])


def own(part: str, wording: str = UNSIDED_LINE) -> tuple:
    return (wording, part, PRICES[part])


# ============================================================ 1 (the five)


FIVE = [
    # (model, brackets, what the review saw, filed together: the two lines)
    (TARSA, ("Lu", "U"), "sb3 N1", [kit(TARSA), own(UNDET)]),
    (KIVO, ("Ru", "Lu"), "sb3 N1", [kit(KIVO), own(LBRACKET)]),
    (KIVO, ("Ru", "U"), "sb3 N1", [kit(KIVO), own(UNDET)]),
    (DUNA, ("Lc", "Ru"), "sb4 N4", [kit(DUNA), own(RBRACKET)]),
    (DUNA, ("Rc", "Lu"), "sb4 N4", [kit(DUNA), own(LBRACKET)]),
]


def section_five() -> None:
    print("\n1. the five order-dependent results (review-sb4 N4, review-sb3 N1): two brackets, one bumper kit line")
    for model, combo, finding, together in FIVE:
        cases = every_order(model, combo)
        counts = {f"{o}{' (listed the other way)' if rev else ''}": len(brackets(c.items))
                  for (o, rev), c in cases.items()}
        check(set(counts.values()) == {2},
              f"{finding}, {model} {'+'.join(combo)}: two bracket lines in all six orders (filed together, the "
              "bumper first, priced first; each with the brackets listed both ways)", counts)
        check({units(c.items) for c in cases.values()} == {2},
              f"{finding}, {model} {'+'.join(combo)}: two bracket UNITS in all six orders (review-sb5 M1)",
              {k: units(c.items) for k, c in cases.items()})
        check(brackets(cases[("together", False)].items) == in_order(together)
              == brackets(cases[("bumper first", False)].items),
              f"{finding}, {model} {'+'.join(combo)}: filed together or the bumper first -- the kit line stands for "
              "the bracket whose side is surest, the other has its own row (the person's price on it)",
              (brackets(cases[("together", False)].items), brackets(cases[("bumper first", False)].items)))
        priced = brackets(cases[("priced first", False)].items)
        check(len(priced) == 2 and all(b[1] in {PART[c] for c in combo} for b in priced),
              f"{finding}, {model} {'+'.join(combo)}: priced first -- each bracket's own priced row, and the kit's "
              "line held (not printed beside them)", priced)


# ============================================================ 2 (no bumper)


def section_no_bumper() -> None:
    print("\n2. no bumper: two brackets, two rows (review-sb3 N1; probes q2 (a)/(a2), q6 (h1)/(h2))")
    for combo, want in (
        (("Lu", "Rc"), [(UNSIDED_LINE, LBRACKET), (RH_LINE, RBRACKET)]),
        (("Ru", "U"), [(UNSIDED_LINE, UNDET), (UNSIDED_LINE, RBRACKET)]),
        (("Ru", "Lu"), [(UNSIDED_LINE, LBRACKET), (UNSIDED_LINE, RBRACKET)]),
    ):
        one_way = S.Case(TARSA, [BRACKET[c]() for c in combo])
        other_way = S.Case(TARSA, [BRACKET[c]() for c in reversed(combo)])
        check(lines(one_way.items) == lines(other_way.items) == sorted(want),
              f"{'+'.join(combo)} with no bumper, listed both ways: each bracket's own row (was: one row for both "
              "when the bracket with the row worded with no side came first)",
              (lines(one_way.items), lines(other_way.items)))


# ============================================================ 3 (a line for one part)


def section_one_part() -> None:
    print("\n3. a kit line with no side (Duna) and two brackets of no confirmed side: one line each")
    for combo, kit_for in ((("Ru", "Lu"), LBRACKET), (("Ru", "U"), RBRACKET), (("Lu", "U"), LBRACKET)):
        cases = every_order(DUNA, combo)
        counts = {k: len(brackets(c.items)) for k, c in cases.items()}
        check(set(counts.values()) == {2} and {units(c.items) for c in cases.values()} == {2},
              f"Duna {'+'.join(combo)}: two lines, two units, in every order (was: one line for two brackets, every "
              "order)", (counts, {k: units(c.items) for k, c in cases.items()}))
        others = {k: [b[1] for b in brackets(c.items) if b[1] != BUMPER] for k, c in cases.items() if k[0] != ORDERS[0]}
        rest = sorted({PART[c] for c in combo} - {kit_for})
        check(all(v == rest for v in others.values()),
              f"Duna {'+'.join(combo)}: the kit line stands for the {kit_for} whichever is listed first -- the other "
              "bracket's own row beside it", others)


# ============================================================ 4 (list order)


def section_list_order() -> None:
    print("\n4. the damage list's order never decides which bracket the kit line stands for")
    a = S.Case(TARSA, [S.item(BUMPER, "Torn"), S.item(UNDET), unconfirmed(LBRACKET)])
    b = S.Case(TARSA, [S.item(BUMPER, "Torn"), unconfirmed(LBRACKET), S.item(UNDET)])
    check(lines(a.items) == lines(b.items) == sorted([(LH_LINE, BUMPER), (UNSIDED_LINE, UNDET)]),
          "Tarsa, the undetermined bracket listed before or after one placed LEFT: the kit's LH stands for the one "
          "placed left, the undetermined one has its own row (probe q2 (g)/(g2); was: whichever came first)",
          (lines(a.items), lines(b.items)))
    a = S.Case(DUNA, [S.item(BUMPER, "Torn"), unconfirmed(RBRACKET), S.item(LBRACKET)])
    b = S.Case(DUNA, [S.item(BUMPER, "Torn"), S.item(LBRACKET), unconfirmed(RBRACKET)])
    check(lines(a.items) == lines(b.items) == sorted([(UNSIDED_LINE, BUMPER), (UNSIDED_LINE, RBRACKET)]),
          "Duna, a bracket placed right listed before or after a confirmed left: the kit line stands for the "
          "confirmed one, the other has its own row", (lines(a.items), lines(b.items)))
    a = S.Case(DUNA, [S.item(BUMPER, "Torn"), S.item(RBRACKET), S.item(LBRACKET)])
    b = S.Case(DUNA, [S.item(BUMPER, "Torn"), S.item(LBRACKET), S.item(RBRACKET)])
    check(lines(a.items) == lines(b.items) == sorted([(UNSIDED_LINE, BUMPER), (RH_LINE, RBRACKET)]),
          "Duna, two CONFIRMED brackets listed either way: the kit line stands for one (the left, by name), the "
          "right has its own '... RH' row (was: the kit line for both)", (lines(a.items), lines(b.items)))


# ============================================================ 5 (a hand line)


def hand_line(wording: str, est: float, qty: float = 1.0) -> dict:
    return {"part_name": wording, "condition": "", "action": "", "qty": qty, "workshop_est": est,
            "discount_pct": 0.2, "is_net_item": False, "origin": "typed", "source_part": None, "stale": False}


def section_hand_line() -> None:
    print("\n5. a person's hand line stands for one bracket only")
    case = S.Case(TARSA, [S.item(LBRACKET), unconfirmed(RBRACKET)])
    case.items = [hand_line(UNSIDED_LINE, 55.0)]
    rows = case.sync()
    check(lines(rows) == in_order([(UNSIDED_LINE, None), (UNSIDED_LINE, RBRACKET)])
          and brackets(rows)[0][2] == 55.0,
          "a hand line 'Front bumper side bracket' (55.00) with a confirmed left and a right bracket: it stands for "
          "the confirmed one, the right one has its own row (was: the hand line for both)", brackets(rows))
    case = S.Case(TARSA, [unconfirmed(LBRACKET), S.item(UNDET)])
    case.items = [hand_line(LH_LINE, 55.0)]
    rows = case.sync()
    check(lines(rows) == in_order([(LH_LINE, None), (UNSIDED_LINE, UNDET)]),
          "a hand line '... LH' with a bracket placed left and an undetermined one: it stands for the one placed "
          "left; the undetermined one its own row (as before)", brackets(rows))
    # A hand line typed qty 2 for both brackets (review-sb5 M1): it stands
    # for both -- no "needs price" row beside it, sync after sync.
    for listed in (("Lc", "Ru"), ("Ru", "Lc"), ("Lu", "U"), ("U", "Lu")):
        case = S.Case(TARSA, [BRACKET[c]() for c in listed])
        case.items = [hand_line(UNSIDED_LINE, 110.0, qty=2.0)]
        rows = case.sync()
        again = case.sync(price_book=False)
        check(lines(rows) == [(UNSIDED_LINE, None)] and units(rows) == 2 and lines(again) == lines(rows),
              f"a hand line 'Front bumper side bracket' typed qty 2 (110.00) with {'+'.join(listed)} and no bumper: "
              "it stands for both, no 'needs price' row beside it, the next (staff) sync the same (32e05b1: a row "
              "for the second bracket, every sync)", (brackets(rows), brackets(again)))
    # The line on a part's own side first (review-sb5 L2): the bumper kit's
    # "Front bumper side bracket" (no side) and a person's "... LH" -- the
    # confirmed left bracket has the LH line, the right one the kit's.
    for hand_first in (False, True):
        case = S.Case(DUNA, [S.item(BUMPER, "Torn")])
        hand = hand_line(LH_LINE, 55.0)
        case.items = [hand] + case.items if hand_first else case.items + [hand]
        case.damage += [S.item(LBRACKET), unconfirmed(RBRACKET)]
        rows = case.sync()
        first = "the hand line first" if hand_first else "the kit line first"
        check(lines(rows) == in_order([(UNSIDED_LINE, BUMPER), (LH_LINE, None)]),
              f"Duna, the kit's no-side line and a hand line '... LH' ({first}), a confirmed left and a bracket "
              "placed right: two lines, no 'needs price' row (32e05b1, the kit line first: the left took the first "
              "that fit, the kit's, and the right got a row of its own -- three)", brackets(rows))


# ============================================================ 6 (rules kept)


def priced_rows(items) -> dict:
    return {r.get("line_id"): (r["part_name"], float(r.get("workshop_est") or 0)) for r in items
            if float(r.get("workshop_est") or 0) > 0}


def section_rules() -> None:
    print("\n6. the rules kept")
    for model, combo, want in ((TARSA, ("Lu",), 1), (KIVO, ("Ru",), 1), (DUNA, ("Rc",), 1), (TARSA, ("Ru",), 2),
                               (KIVO, ("Lu",), 2), (TARSA, ("U",), 1)):
        counts = {o: len(brackets(filed(model, combo, o).items)) for o in ORDERS}
        check(set(counts.values()) == {want},
              f"a single bracket ({model} {combo[0]}): {want} line(s) in every order, as before", counts)

    lost, staff_moved = [], []
    for model, combo, _f, _t in FIVE:
        for order in ORDERS:
            case = filed(model, combo, order)
            for label, step in (("prefill again", lambda: case.sync()),
                                ("staff sync", lambda: case.sync(price_book=False)),
                                ("admin sync", lambda: case.sync()),
                                ("bracket removed", lambda: case.remove(PART[combo[0]])),
                                ("bracket back", lambda: case.add(BRACKET[combo[0]]())),
                                ("bumper removed", lambda: case.remove(BUMPER)),
                                ("bumper back", lambda: case.add(S.item(BUMPER, "Torn")))):
                before, admin_lines = priced_rows(case.items), brackets(case.items)
                step()
                after = priced_rows(case.items)
                gone = {k: v for k, v in before.items() if after.get(k) != v}
                if gone:
                    lost.append((model, combo, order, label, gone))
                if label == "staff sync" and brackets(case.items) != admin_lines:
                    staff_moved.append((model, combo, order))
    check(not lost, "no priced, typed or looked-up row deleted, re-priced or re-worded at any step of any order "
                    "(by line id): filed, Prefill, staff and admin syncs, a bracket and the bumper removed and back",
          lost)
    check(not staff_moved, "a sync without the price book after an admin one keeps the same bracket lines",
          staff_moved)
    # The bumper removed: its priced kit line, waiting (stale), never stands
    # for a bracket -- it moves under the bracket it stood for as that
    # bracket's own row, live (batch 2's move, as on master; review-sb5 N2).
    case = filed(DUNA, ("Lu",), "together")
    case.remove(BUMPER)
    check(brackets(case.items) == [(UNSIDED_LINE, LBRACKET, 58.0)],
          "Duna, the bumper removed: the kit's 58.00 line is the bracket placed left's own row, live -- a waiting "
          "line never stands for a part", (brackets(case.items), [(r["part_name"], r.get("stale"))
                                                                  for r in case.items]))


def section_case_page(admin) -> None:
    print("\n6b. through the case page")
    rid = S.filed(admin, DUNA, [S.item(BUMPER, "Torn"), S.item(LBRACKET), unconfirmed(RBRACKET)])
    rows = T.annex(admin, rid)
    check(lines(rows) == sorted([(UNSIDED_LINE, BUMPER), (UNSIDED_LINE, RBRACKET)]),
          "Duna filed with the bumper, a confirmed left and a bracket placed right: the kit line and the right "
          "bracket's own row (was: one line)", brackets(rows))
    admin.post(f"/reports/{rid}/annex-a/prefill")
    check(lines(T.annex(admin, rid)) == lines(rows), "Prefill: the same two lines", brackets(T.annex(admin, rid)))


# ============================================================ 7 (saved cases)


def section_saved() -> None:
    print("\n7. a case saved before this fix, synced once")
    # Kivo, no bumper: the right bracket's own row (typed 50) stood for the
    # left one too. Stored as before: that row only.
    case = S.Case(KIVO, [unconfirmed(RBRACKET)])
    price_own(case, [RBRACKET])
    saved = [dict(r) for r in case.items]
    case.damage.append(unconfirmed(LBRACKET))  # what the old sync left: no row for it
    before_total = case.annex.get("total_adjusted_cost")
    rows = case.sync()
    new = [r for r in rows if r.get("line_id") not in {s.get("line_id") for s in saved}]
    kept_same = all(any(r.get("line_id") == s["line_id"] and r.get("workshop_est") == s.get("workshop_est")
                        and r.get("part_name") == s["part_name"] for r in rows) for s in saved)
    check(kept_same and len(new) == 1 and new[0]["source_part"] == LBRACKET and not new[0].get("workshop_est")
          and S.state(case, new[0]) == "needs" and case.annex.get("total_adjusted_cost") == before_total,
          "no bumper, one row standing for two brackets: the left bracket's own row comes, 'needs price'; the "
          "right's 50.00 untouched; the total unchanged", (brackets(rows), before_total,
                                                           case.annex.get("total_adjusted_cost")))
    # Duna, the bumper first: its kit line (book price 58) stood for a
    # confirmed left bracket AND one placed right.
    case = S.Case(DUNA, [S.item(BUMPER, "Torn"), S.item(LBRACKET)])
    saved = [dict(r) for r in case.items]
    case.damage.append(unconfirmed(RBRACKET))
    before_total = case.annex.get("total_adjusted_cost")
    rows = case.sync()
    new = [r for r in rows if r.get("line_id") not in {s.get("line_id") for s in saved}]
    kept_same = all(any(r.get("line_id") == s["line_id"] and r.get("workshop_est") == s.get("workshop_est")
                        for r in rows) for s in saved)
    check(kept_same and [(r["part_name"], r["source_part"]) for r in new] == [(UNSIDED_LINE, RBRACKET)]
          and S.state(case, new[0]) == "needs" and case.annex.get("total_adjusted_cost") == before_total,
          "the bumper's kit line standing for two brackets: it stays the confirmed left one's; the right bracket "
          "gets its own row, 'needs price'; every saved row kept as it was; the total unchanged",
          (brackets(rows), before_total, case.annex.get("total_adjusted_cost")))
    again = case.sync()
    check(brackets(again) == brackets(rows), "the next sync: the same", brackets(again))


# ============================================================ 8 (row order)


def section_row_order() -> None:
    print("\n8. the rows print in the damage list's order; only which line a part claims follows the surest side")
    def sources(rows) -> list:
        return [r.get("source_part") for r in rows]

    def shown(rows) -> list[tuple]:
        return [(r["part_name"], r.get("source_part")) for r in rows]

    def staff_sync(damage: list[dict]) -> list[dict]:
        """A first sync without the price book: every row new, none priced."""
        case = S.Case(TARSA, [])
        case.damage = damage
        return case.sync(price_book=False)

    # Shapes master printed a row for each part in: the same order as master.
    strut = "Right Boot Lid Strut"
    for listed in ((RBRACKET, LBRACKET), (LBRACKET, RBRACKET)):
        case = S.Case(TARSA, [S.item(p) for p in listed])
        check(sources(case.items) == list(listed),
              f"no bumper, two confirmed brackets, {' then '.join(listed)}: each row where the list has it, as on "
              "master (32e05b1: by name)", shown(case.items))
    for first, then in ((unconfirmed(LBRACKET), S.item(strut)), (S.item(strut), unconfirmed(LBRACKET))):
        rows = staff_sync([S.item(BUMPER, "Torn"), first, then])
        check(sources(rows) == [BUMPER, first["part"], then["part"]],
              f"staff sync: the bumper, then {first['part']}, then {then['part']} (the bracket placed, not "
              "confirmed): the damage list's order, as on master (the shape test_carmap_names caught on PR #93: "
              "the strut's RH row first)", shown(rows))
    rows = staff_sync([unconfirmed(LBRACKET), S.item(BUMPER, "Torn"), S.item(S.ABSORBER)])
    check(sources(rows) == [BUMPER, LBRACKET, S.ABSORBER],
          "staff sync, a bracket placed left listed before the bumper, the absorber after: the bumper's row first "
          "(canonical parts before car map parts), then the bracket, then the absorber, as on master (32e05b1: the "
          "absorber before the bracket)", shown(rows))
    # Shapes master gave one row for two (fix 1): each row where the list has it.
    for listed in (("Lu", "Rc"), ("Rc", "Lu"), ("Ru", "U"), ("U", "Ru")):
        case = S.Case(TARSA, [BRACKET[c]() for c in listed])
        check(sources(case.items) == [PART[c] for c in listed],
              f"no bumper, {'+'.join(listed)}: each bracket's row where the list has it (32e05b1: the surer side's "
              "first; master: one row)", shown(case.items))
    check(SYNCS["checked"] > 300 and not SYNCS["out of order"],
          f"every sync in this file ({SYNCS['checked']}: every order of sections 1-7, each step): kept rows first "
          "as they were, then the new rows by their part's place in the damage list", SYNCS["out of order"][:3])


# ============================================================ 9 (a line for two)


def section_qty_two() -> None:
    print("\n9. a kit line priced for two (qty 2) stands for two parts: the same UNITS in every order "
          "(review-sb5 M1)")
    for model, family, wording, combos in (
        (PIRA, "bracket", UNSIDED_LINE, (("Lc", "Rc"), ("Lu", "Rc"), ("Lc", "Ru"), ("Ru", "Lu"), ("Lc", "U"),
                                         ("Ru", "U"), ("Lu", "U"), ("Lc", "Rc", "U"), ("Lu", "Ru", "U"))),
        (VEXA, "strut", STAY_LINE, (("Lc", "Rc"), ("Lu", "Ru"), ("Lc", "Ru"), ("Lc", "U"), ("Lc", "Rc", "U"))),
    ):
        for combo in combos:
            cases = every_order(model, combo, family, every_list=True)
            got = {f"{o}, {'+'.join(listed)}": units(c.items, wording) for (o, listed), c in cases.items()}
            check(set(got.values()) == {len(combo)},
                  f"{model} {'+'.join(combo)}: {len(combo)} units of '{wording}' in all {len(cases)} orders (filed "
                  "together, the panel first, priced first; the parts listed every way)", got)
    case = filed(VEXA, ("Lc", "Rc"), "together", "strut")
    stays = [(r["part_name"], r.get("source_part"), r.get("qty"), r.get("workshop_est")) for r in case.items
             if prefill.line_key(r["part_name"])[0] == prefill.line_key(STAY_LINE)[0]]
    check(stays == [(STAY_LINE, BOOT_LID, 2.0, 70.0)] and case.annex.get("total_adjusted_cost") == 456.0,
          "Vexa, the boot lid and both struts (confirmed) filed together: the kit's 'Boot lid gas stay' x2 (70.00) "
          "stands for both -- no 'Boot lid gas stay RH' row beside it, the total 456.00 as on master (32e05b1: a "
          "third strut's row; 482.40 with an own price)", (stays, case.annex.get("total_adjusted_cost")))
    case = filed(PIRA, ("Lc", "Rc", "U"), "together")
    check(lines(case.items) == in_order([(UNSIDED_LINE, BUMPER), (UNSIDED_LINE, UNDET)]),
          "Pira, three brackets filed together: the kit's line x2 stands for the two confirmed ones (the surest "
          "sides), the undetermined one has its own row -- never more parts than the line's qty", brackets(case.items))


# ============================================================ 10 (a qty that is no number)


def section_qty_infinite() -> None:
    print("\n10. a line whose qty is no finite number never stops a sync (review-sb5 L4)")
    from app.api.parts import _qty_fields

    def clips(qty, qty_text=None) -> dict:
        row = {"part_name": "Front bumper clips", "condition": "Necessary", "action": "", "qty": qty,
               "qty_text": qty_text, "workshop_est": 18.0, "discount_pct": 0.0, "is_net_item": True,
               "origin": "typed", "source_part": BUMPER, "stale": False}
        if qty_text:
            _qty_fields(row)  # as the Annex A editor saves it: an all-digit text is the qty
        return row

    def synced(row: dict, damage: list[dict]):
        case = S.Case(TARSA, [])
        case.damage, case.items = damage, [row]
        try:
            return case.sync(), case.sync(price_book=False)
        except Exception as exc:  # noqa: BLE001 -- the check reports it
            return exc, None

    def shape(rows) -> list[tuple]:
        """Every row but its qty: the clips' qty is the one thing that differs."""
        return [(r.get("item_no"), r.get("line_id"), r["part_name"], r.get("source_part"), r.get("workshop_est"),
                 r.get("condition"), r.get("discount_pct"), bool(r.get("stale"))) for r in rows]

    damage = [S.item(BUMPER, "Torn"), S.item(RBRACKET)]
    finite, _ = synced(clips(6.0), damage)
    for label, row in (("float('inf')", clips(float("inf"))), ("'inf'", clips("inf")), ("1e999", clips(1e999)),
                       ("a 310-digit qty text", clips(1.0, "9" * 310))):
        rows, staff = synced(row, damage)
        ran = not isinstance(rows, Exception)
        check(ran and shape(rows) == shape(finite) == shape(staff) and (RH_LINE, RBRACKET) in lines(rows),
              f"Tarsa, the bumper and a confirmed right bracket beside a typed 'Front bumper clips' of qty {label}: "
              "the sync and the next (staff) one run, the rows as with qty 6 -- the bracket's own row, as on master "
              "(999e2c8: OverflowError, every sync of the case)", (shape(rows), shape(finite)) if ran else rows)
    # The same wording, qty infinite: the line stands for the bracket (room
    # for one), as on master.
    rows, staff = synced(hand_line(UNSIDED_LINE, 55.0, qty=float("inf")), [unconfirmed(LBRACKET)])
    ran = not isinstance(rows, Exception)
    check(ran and lines(rows) == lines(staff) == [(UNSIDED_LINE, None)],
          "a hand line 'Front bumper side bracket' of qty inf and a bracket placed left (no bumper): it stands for "
          "the bracket, no 'needs price' row, as on master", brackets(rows) if ran else rows)


def main() -> int:
    from app.api import limits

    limits.MAX_NEW_CASES_PER_DAY = 1000
    T.add_book()
    S.add_books()
    add_books()
    with TestClient(app) as admin:
        sign_in(admin, role="admin", name="Ada Admin")
        for name, fn in (("1", section_five), ("2", section_no_bumper), ("3", section_one_part),
                         ("4", section_list_order), ("5", section_hand_line), ("6", section_rules),
                         ("6b", lambda: section_case_page(admin)), ("7", section_saved), ("9", section_qty_two),
                         ("10", section_qty_infinite), ("8", section_row_order)):
            with T._section(name):
                fn()
    check(not T.GEMINI, "no Gemini call in the whole run", T.GEMINI)
    print(f"\n{T.PASSED[0]} passed, {len(T.FAILURES)} failed")
    for f in T.FAILURES:
        print(f"  FAILED: {f}")
    return 1 if T.FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
