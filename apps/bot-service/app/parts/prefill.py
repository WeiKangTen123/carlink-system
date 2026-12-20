"""Keeps a case's Annex A in step with its damage list, pricing what the
firm's past reports can (app/parts/history.py).

The owner's rule (2026-11-01): every broken part carries a price as soon as
it is detected. The damage found names the parts; the imported CL reports
say which Annex A lines a surveyor wrote for each such part on the same
make and model, how many, and what one unit was adjusted to. This writes
those lines into the case, priced from the usual unit price and tagged
`prefilled`, for the surveyor to check and correct -- never a finding:
`suggested_from` says how many past cases each row rests on.

The handover rule (2026-11-04, contract2 section 1): damage_summary says
what is damaged; annex_a.items says what the report lists and at what
price. Flow is one way, through sync_annex_a: rows the machine made and
nobody priced (origin detection/history, estimate 0) are rebuilt from the
current damage list; rows a person priced, typed or looked up are kept as
they are, and flagged stale when the part they were made for is no longer
damaged -- never deleted by the machine. Parts the surveyor dismissed
(data["dismissed_parts"]) get no rows back.

Deterministic and local: no Gemini call, nothing read but the case's own
data and the past_annex_lines table (never public_submissions). A damaged
part no past case covers stays as one unpriced row, as before.
"""
import math
import re

from sqlalchemy.orm import Session

from typing import Iterable

from app.config import settings
from app.parts.history import (
    END_FALLBACK,
    FITTING_CONDITIONS,
    _without_side,
    canonical_part,
    family_and_side,
    family_of,
    firm_wording,
    normalise_item,
    side_of,
    suggest,
)
from app.parts.prices import MIN_BOOK_CASES, choose_prices
from app.reports.annex_lines import ensure_line_ids
from app.reports.synthesize_annexes import (
    DEFAULT_DISCOUNT,
    REPAIR_CONDITION,
    REPAIR_DISCOUNT,
    synthesize_annexes_for_report,
)
from app.reports.taxonomy import (
    CAR_MAP_PARTS,
    OTHER_PART,
    SIDE_CODES,
    UNDETERMINED_SUFFIX,
    annex_condition,
    body_type_for,
    clean_part_name,
    firm_part_name,
    known_part,
    other_part_name,
    unsided_part,
)

ORIGINS = ("detection", "history", "lookup", "typed")
# How protected a row is: a client may raise a row's origin, never lower it.
# lookup and typed are both a person's (sync keeps either), so one may
# become the other: [Use] on a lookup price, or overtyping that price.
ORIGIN_RANK = {"detection": 0, "history": 1, "lookup": 2, "typed": 2}


def _damaged(data: dict) -> list[dict]:
    """The damaged parts, each once, with what the main Annex A row says
    about them: the condition in the firm's words (taxonomy.annex_condition:
    the item's condition, else the firm word for its damage type, else the
    type as written) and the remarks (Replace / Repair): from
    damage_summary, else the older damaged_parts list. An "Other / Not
    Listed" item with a name is a part of its own (item_key): "other" is
    its name, "key" and "source" what its rows are found by."""
    seen: set[str] = set()
    out = []
    items = [it for it in (data.get("damage_summary") or []) if it.get("part")]
    if not items:
        items = [{"part": p} for p in (data.get("damaged_parts") or []) if p]
    for it in items:
        part = str(it["part"]).strip()
        other = other_part_name(it)
        # Two unlisted parts were one: both were "Other / Not Listed".
        ident = item_source(it) if other else part
        if part and ident not in seen:
            seen.add(ident)
            out.append({
                "part": part,
                "other": other,
                "key": item_key(it),
                "source": ident,
                "damage_type": (it.get("damage_type") or "").strip(),
                "condition": annex_condition(it),
                "remarks": (it.get("remarks") or "").strip(),
                "oem_part_number": it.get("oem_part_number"),
                "unsided": side_unconfirmed(it),
                # Step 3B: a learned component's key (a named Other only).
                "component_key": (it.get("component_key") or None) if other else None,
                # Step 3C: the revision of its texts the row prints.
                # (a row saved before 3C: 0 -- review-3c-fixes L1).
                "component_rev": (
                    it["component_rev"] if isinstance(it.get("component_rev"), int) else 0
                ) if other and it.get("component_key") else None,
            })
    return out


def _learned(db: Session | None, damaged: list[dict]) -> dict[str, dict]:
    """{key: component} for the learned components among the damaged parts
    (step 3B, app/parts/components.py): how each prints. Nothing without a
    database, or when none is used -- every other case reads no table."""
    keys = [p["component_key"] for p in damaged if p.get("component_key")]
    if db is None or not keys:
        return {}
    from app.parts.components import case_components

    return case_components(db, {"damage_summary": [
        {"component_key": p["component_key"], "component_rev": p.get("component_rev")} for p in damaged
        if p.get("component_key")
    ]})


def side_unconfirmed(item: dict) -> bool:
    """A side the pipeline inferred (intake/pipeline.resolve_sides) and no
    person has confirmed yet. Its Annex A rows are worded and looked up as
    "(side undetermined)": the report the firm signs never states a side
    nobody established (owner decision, 2026-11-08). The rows still name
    the sided part as their source_part, so they aren't stale and tab 1's
    cross-reference finds them; once a person confirms the part (ticks it,
    or any edit, which clears side_inferred) the next sync rebuilds the
    unpriced rows with LH / RH."""
    return bool(item.get("side_inferred")) and not item.get("human_verified")


def _main_row_terms(part: dict) -> dict:
    """The fields a damaged part's own row takes from the damage item, and
    the `main` mark that lets a later sync find that row again
    (_refresh_kept). Condition "Repair" is the firm's "repair, don't
    renew": the line stays priced (the workshop asked for it) and is
    disallowed at 100%, as in the firm's sheets -- a list item, since a
    S/Nett line takes no discount."""
    terms = {"condition": part["condition"], "action": part["remarks"], "main": True}
    if part["condition"] == REPAIR_CONDITION:
        terms.update(discount_pct=REPAIR_DISCOUNT, is_net_item=False)
    return terms


def _follow_main(row: dict, part: dict) -> None:
    """The part's own row (main) takes the item's condition and remarks;
    Repair disallows it at 100%, and leaving Repair puts back the standard
    discount. Its price, qty and wording are left as they are."""
    was_repair = row.get("condition") == REPAIR_CONDITION
    row["condition"], row["action"] = part["condition"], part["remarks"]
    if part["condition"] == REPAIR_CONDITION:
        row["discount_pct"], row["is_net_item"] = REPAIR_DISCOUNT, False
    elif was_repair and float(row.get("discount_pct") or 0) == REPAIR_DISCOUNT:
        row["discount_pct"] = DEFAULT_DISCOUNT


def _take_as_own(row: dict, part: dict) -> None:
    """A stale row moved under `part` as the part's own row (main): live
    again, its line id, price, qty and wording kept; it takes the part's
    condition, remarks and Repair rule (_follow_main, as review-sb1 M1)."""
    row["source_part"], row["stale"], row["main"] = part.get("source") or part["part"], False, True
    _follow_main(row, part)


def _take_stale(rows: list[dict], name: str) -> dict | None:
    """The first of `rows` still stale that is the line `name` -- the same
    wording on the same side (line_key, as stale_family keys it: a row with
    no side, of a part whose side nobody confirmed, never becomes one
    side's line) -- taken out of the list; None when there is none. Still
    stale: a row moved once this sync never moves again."""
    key = line_key(name)
    for i, row in enumerate(rows):
        if row.get("stale") and line_key(row.get("part_name") or "") == key:
            return rows.pop(i)
    return None


def _refresh_kept(row: dict, part: dict, sided_name) -> None:
    """A kept row made for `part` follows what a person changed on tab 1,
    its price left as it is -- unless the row is theirs (origin "typed": a
    person edited it in Annex A, and that stands).
      - The part's own row (main) takes the item's condition and remarks,
        and the Repair rule (_follow_main; owner decision via review,
        2026-11-08: before this a tab-1 change never reached a priced row,
        so the report could print one condition while tab 1 showed
        another).
      - Once an inferred side is confirmed, a row worded without the side
        while it was unconfirmed takes the sided wording (sided_name maps a
        wording to it; None when the part isn't sided now)."""
    if row.get("origin") == "typed":
        return
    if row.get("main"):
        _follow_main(row, part)
    if sided_name is not None and row.get("origin") in ("history", "detection") and side_of(row.get("part_name") or "") is None:
        row["part_name"] = sided_name(row.get("part_name") or "")


def _est(row: dict) -> float:
    return float(row.get("workshop_est") or 0)


def origin_of(row: dict, damaged_parts: Iterable[str] = ()) -> str:
    """The row's origin, derived for rows saved before the field existed:
    prefilled -> history; an estimate -> a person typed it; an unpriced
    row named exactly like a current damaged part is the detection
    scaffold (synthesize_annexes._annex_a_rows wrote it so); any other
    unpriced row is a line a person typed -- the safe reading, since a
    "detection" row is the one kind a sync may drop."""
    origin = row.get("origin")
    if origin in ORIGINS:
        return origin
    if row.get("prefilled"):
        return "history"
    if _est(row) > 0:
        return "typed"
    return "detection" if (row.get("part_name") or "").strip() in set(damaged_parts) else "typed"


def _is_typed(row: dict) -> bool:
    """A row a person wrote or priced: tagged typed (the dashboard sends
    origin "typed" on an edit), or an estimate this didn't put there."""
    return row.get("origin") == "typed" or (_est(row) > 0 and not row.get("prefilled"))


def _machine_owned(row: dict, damaged_parts: Iterable[str]) -> bool:
    """A row sync may rebuild: the machine made it and nobody priced it.
    Everything else -- priced (from anywhere), typed even when unpriced,
    looked up, or picked by a person from the suggestions panel (it says
    suggested_from but was never prefilled), or one a person put a
    parts-catalogue row on (catalogue_ref, even an unpriced detection row)
    -- is a person's and is kept as it is, its catalogue_ref with it."""
    if row.get("catalogue_ref"):
        return False
    if row.get("suggested_from") and not row.get("prefilled"):
        return False
    return origin_of(row, damaged_parts) in ("detection", "history") and _est(row) <= 0


def line_key(name: str) -> tuple[str, str | None]:
    """One key per Annex A wording AND side: normalise_item strips LH/RH,
    so on its own a kept "Tail lamp LH" would stand for "Tail lamp RH" too."""
    return normalise_item(name or ""), side_of(name or "")


def _covered(name: str, kept_keys: set) -> bool:
    """Whether a kept row already stands for this line: the same wording on
    the same side, or the same wording with no side at all."""
    norm, side = line_key(name)
    return (norm, side) in kept_keys or (norm, None) in kept_keys


# In car_map_holds: a row holding its wording's line on either side.
EITHER_SIDE = "either"


def car_map_holds(rows: list[dict]) -> set:
    """The lines a car map part's rows hold (taxonomy.CAR_MAP_PARTS: "Front
    Bumper Absorber", its line in the bumper's kit), live or stale -- its
    part removed, the row waits for a person (Keep or Remove) and is the
    part's own again when the part is back. The panel's kit prints none of
    them again (sync_annex_a) and the panel's fittings checklist offers none
    (fittings.suggestions, review-sb2 N1). Test a line with car_map_covers.
    Each rule mirrors the sync's fold the other way (a kit line already in
    the table standing for the car map part), so the order things were
    filed in never changes the lines:
      - A row with a side holds that side's line (line_key) and the line
        with no side -- as a live line with no side stands for the part on
        a confirmed side (_covered). It held its side's line only, so a
        confirmed right bracket priced before the bumper came printed the
        kit's "Front bumper side bracket" beside it, charged twice; the
        bumper first, or both filed together, printed one line (review-sb4
        L2).
      - A row with no side (its side never confirmed, or a person's
        wording) of a part placed on a side ("Right Front Bumper Bracket"):
        that side's line and the line with no side -- never the other
        side's (review-sb3 N5). It held both sides' line before, so batch
        3's rule (a line on the other side never stands for a part placed
        on a side: _kit_line_for_unsided) held one way only: the right
        bracket's row priced before the bumper came held the kit's "...
        LH" line (one line); the bumper first, or both filed together,
        printed it beside the row (two).
      - A row with no side of a part with no side ("Front Bumper Bracket
        (side undetermined)", "Front Bumper Absorber"): its wording's line
        on either side (EITHER_SIDE) -- but never a sided panel's own line
        on a side (car_map_covers' panel_side): the left fog lamp's "Fog
        lamp cover LH" is the left lamp's cover, never an undetermined
        one's (_kit_line_for_unsided). Held, the undetermined cover's row
        priced before the left lamp came hid it (one line); the lamp
        first, or both filed together, printed two (review-sb4 L1).
    A line a sided panel's past cases wrote with no side is that panel's
    side all the same (car_map_covers, _panel_key): the right fog lamp's
    "Fog lamp cover" is the right lamp's cover, held by a cover's row on
    the right only (review-sb4 R-L1)."""
    car_map = set(CAR_MAP_PARTS)
    held = set()
    for r in rows:
        source = r.get("source_part")
        if source not in car_map:
            continue
        norm, side = line_key(r.get("part_name") or "")
        side = side or side_of(source)  # the row's own side, else where its part was placed
        if side is not None:
            held.update({(norm, side), (norm, None)})
        else:
            held.add((norm, EITHER_SIDE))
    return held


def car_map_covers(name: str, held: set, panel_side: str | None = None) -> bool:
    """Whether a car map part's row already holds the line `name`, a line
    of the panel whose side is `panel_side` (side_of its part; None for a
    panel with no side, or a hand line) -- car_map_holds: its wording on
    its side, or with no side; or on either side, a panel with no side
    only. A sided panel's line worded with no side is on the panel's side
    (as the fold reads it, _panel_key): a left cover's row held the right
    fog lamp's "Fog lamp cover" -- priced before the lamp came, one line
    for two covers; the lamp first, or both together, master printed two
    (review-sb4 R-L1)."""
    norm, side = line_key(name)
    side = side or panel_side
    return (norm, side) in held or ((norm, EITHER_SIDE) in held and panel_side is None)


def _panel_key(row: dict, car_map) -> tuple:
    """line_key of a line in the table -- but a line with no side in a
    sided panel's kit (its source_part a part with a side, not a car map
    part: never a car map part's own row, nor a hand line) on that panel's
    side: the right fog lamp's "Fog lamp cover" stands for the right
    lamp's cover only, never a left one's (review-sb4 R-L1; sb3 M1: a
    sided panel's kit is that side's kit). The hold the same way:
    car_map_covers."""
    norm, side = line_key(row.get("part_name") or "")
    source = row.get("source_part")
    if side is None and source and source not in car_map:
        side = side_of(source)
    return norm, side


def _row_has_no_side(part: dict) -> bool:
    """A damaged part (_damaged) whose own row is worded with no side: its
    side never confirmed (side_unconfirmed), or a "(side undetermined)"
    name -- the AI's when it couldn't place the side, or a person's pick
    (review-sb3 L2)."""
    return bool(part["unsided"]) or part["part"].endswith(UNDETERMINED_SUFFIX)


def _fold_rank(part: dict) -> tuple:
    """The order car map parts claim a line in the table (sync_annex_a): a
    part on a confirmed side (or with no side to have, the absorber) first,
    then one the AI placed on a side, then a "(side undetermined)" one --
    the one with the surest side has the line its side names -- and among
    equals by name, so the damage list's order never decides (review-sb4
    N4)."""
    if not _row_has_no_side(part):
        return 0, part["part"]
    return (1 if side_of(part["part"]) else 2), part["part"]


def _in_list_order(rows: list[dict], turns: list[tuple[int, tuple]]) -> list[dict]:
    """sync_annex_a's new rows, made part by part in the order the parts
    claim their lines (_fold_rank), put back in the order the parts take
    on Annex A -- canonical parts, then car map parts, then named
    unlisted ones, each in the damage list's order -- each part's rows in
    the order made. turns: per part, in the order taken, (rows made
    before its turn, its place). Which line a part claims follows the
    rank; where its row prints does not (CI, PR #93)."""
    place = []
    for i, (start, at) in enumerate(turns):
        end = turns[i + 1][0] if i + 1 < len(turns) else len(rows)
        place += [at] * (end - start)
    return [row for _, row in sorted(zip(place, rows), key=lambda pr: pr[0])]


def _has_room(row: dict, taken: dict) -> bool:
    """Whether a line in the table can stand for one more car map part this
    sync: as many as its qty, at least one (taken: id -> the parts it
    stands for already). A past kit's "Boot lid gas stay" x2, or a hand
    line typed qty 2 for both brackets, stands for both: one each, the
    second part got a row of its own beside it -- three struts charged
    (review-sb5 M1). Never more than its qty (review-sb4 N4: one line for
    two brackets). A qty that is no number, or no finite one ("inf",
    1e999, a 310-digit qty text: the schema takes them), is room for one:
    int() of infinity raised, and every sync of the case crashed
    (review-sb5 L4)."""
    try:
        qty = float(row.get("qty") or 1)
    except (TypeError, ValueError, OverflowError):
        qty = 1.0
    room = max(1, int(qty)) if math.isfinite(qty) else 1
    return taken.get(id(row), 0) < room


def _line_standing_for(name: str, part_name: str, rows: list[dict], car_map: set, taken: dict) -> dict | None:
    """For a car map part with no row of its own whose row would be `name`:
    a live row already in the table that is its line -- the same wording
    on its side, or with no side (_covered; a sided panel's line with no
    side on the panel's side: _panel_key; a hand line also by the part's
    own name) -- else None (sync_annex_a). The first on its own side, else
    the first with no side: a confirmed left bracket took the bumper kit's
    "Front bumper side bracket" before a person's "... LH" line, and the
    right one, which the LH line can't stand for, got a row of its own --
    three lines for two brackets (review-sb5 L2). A panel's kit line, a
    hand line or another part's own row; never a car map part's own row
    (two brackets with no bumper are two lines, not one: review-sb3 N1),
    nor a row with no room left in `taken` (_has_room: as many car map
    parts as its qty -- review-sb4 N4, review-sb5 M1)."""
    no_side = None
    for row in rows:
        if row.get("stale") or row.get("source_part") in car_map or not _has_room(row, taken):
            continue
        key = _panel_key(row, car_map)
        if _covered(name, {key}) or (not row.get("source_part") and _covered(part_name, {key})):
            if key[1] is not None or side_of(name) is None:
                return row
            if no_side is None:
                no_side = row
    return no_side


def _kit_line_for_unsided(name: str, side: str | None, rows: list[dict], car_map: set, skip_keys: set,
                          taken: dict) -> dict | None:
    """For a car map part whose row `name` has no side (_row_has_no_side):
    the first live row of its wording that is a panel's kit line or a hand
    line, on a side that contradicts nothing -- else None (sync_annex_a,
    review-sb2 P3):
      - `side`, the side the AI placed the part on: only a line on that
        side (review-sb3 M1, L1). The left fog lamp's "Fog lamp cover LH"
        never stands for a cover placed on the right, nor the bumper kit's
        "... LH" (or a person's hand line) for a bracket placed on the
        right: that part keeps its own row, "needs price", where a line on
        the other side would print the wrong side without a word;
      - no side at all: a line on either side, but never a sided panel's
        own line (the left lamp's cover line is the left lamp's cover).
    A sided panel's line worded with no side is on the panel's side
    (_panel_key, review-sb4 R-L1). Never a car map part's own row, a line in `skip_keys` (the line a
    listed car map part on a confirmed side is) or a row with no room left
    in `taken` (_has_room: as many car map parts as its qty, counting
    _line_standing_for's)."""
    norm = normalise_item(name)
    for row in rows:
        key = line_key(row.get("part_name") or "")
        if key[0] != norm or row.get("stale") or row.get("source_part") in car_map:
            continue
        if key in skip_keys or not _has_room(row, taken):
            continue
        key = _panel_key(row, car_map)
        if key[1] is not None and key[1] != side and (side is not None or side_of(row.get("source_part") or "")):
            continue
        return row
    return None


def is_fitting_row(row: dict) -> bool:
    """A small fitting's line under its part, never the part's own line
    (review-4a H1): kind "fitting" (step 4A, and 3B's add-component line
    since 4A); a 3B fitting line written before 4A (a learned component's
    key on a row that isn't the part's main row: a main row made from a
    component carries main); or a past kit's line with the firm's fitting
    condition (Necessary / Serviceable) that isn't the main row."""
    if row.get("main"):
        return False
    if row.get("kind") == "fitting" or row.get("component_key"):
        return True
    return str(row.get("condition") or "").strip().lower() in FITTING_CONDITIONS


# data["dismissed_lines"]: [part key, wording key, side] per kit line a
# person unticked under its part (app/parts/fittings.set_part_lines).
DISMISSED_LINES = "dismissed_lines"


def dismissed_lines_of(data: dict) -> list[tuple]:
    """The well-formed entries, in order (oldest first)."""
    return [tuple(e) for e in data.get(DISMISSED_LINES) or []
            if isinstance(e, (list, tuple)) and len(e) == 3 and all(v is None or isinstance(v, str) for v in e)]


def dismissed_line_keys(data: dict) -> set[tuple]:
    return set(dismissed_lines_of(data))


def _held_family(family: str) -> str:
    """The family an end-less past line is held under: a rim or tyre line
    with no front/rear ("Sport rim") is drawn from "Wheel"/"Tyre"
    (history.END_FALLBACK) whichever wheel asked for it, so a kept row's
    "Rear Wheel" and the line's "Wheel" must compare equal, or the next sync
    prints it again (review, 2026-11-10)."""
    return END_FALLBACK.get(family, family)


def _family(part: str) -> str:
    """The past-case family of a damaged part: "Left Tail Lamp" and "Right
    Tail Lamp" are both "Tail Lamp". A named unlisted part is its own."""
    if _is_other_source(part):
        return _part_key(part)
    return family_and_side(canonical_part(part) or part)[0]


def _other_source(name: str) -> str:
    """The source_part of a named "Other / Not Listed" item's rows: "Other
    / Not Listed: Rear air vent" -- the part, and which unlisted part."""
    return f"{OTHER_PART}: {name}"


def _is_other_source(name: str | None) -> bool:
    return (name or "").startswith(OTHER_PART + ":")


def _part_key(name: str | None) -> str | None:
    """One key per vehicle part, so "Tail gate" in an old row and "Tail
    Gate" in damage_summary are the same part; a named unlisted part's
    source (_other_source) keys by its name in any case."""
    if not name:
        return None
    if _is_other_source(name):
        return f"{OTHER_PART}: {' '.join(name[len(OTHER_PART) + 1:].lower().split())}"
    return canonical_part(name) or name.strip()


def item_key(item: dict) -> str | None:
    """The part a damage item stands for, as sync_annex_a keys it: its
    canonical part, or for a named "Other / Not Listed" item that name (two
    unlisted parts are two parts). For callers that compare damage items
    (a re-read keeping a ticked one, dismissing a removed one)."""
    other = other_part_name(item)
    return _part_key(_other_source(other) if other else str(item.get("part") or "").strip())


def row_name(db: Session | None, part: str, vehicle: dict, unsided: bool = False) -> str:
    """The Annex A wording for a damaged part's row when no past line is
    priced for it, never the canonical name itself ("Boot Lid" was printed
    in the firm's report until 2026-11-06): for a canonical name, the floor
    (taxonomy.FIRM_PART_NAMES) whenever it has one -- a family's past
    wording often names a different sub-part (history.firm_wording) -- else
    the same make's past wording (when `db` is given). A pre-taxonomy case's
    free text ("Tail gate lock striker") is kept as written: its family's
    wording would only be coarser. A car map part (taxonomy.CAR_MAP_PARTS)
    has its floor too, whatever settings.intake_car_map_names says now.
    unsided: worded without LH / RH (side_unconfirmed)."""
    if not known_part(part):
        return part
    make, model = vehicle.get("make"), vehicle.get("model")
    body = vehicle.get("body_type") or body_type_for(make, model)
    floor = firm_part_name(part, body, unsided=unsided)
    if floor:
        return floor
    lookup = (unsided_part(part) or part) if unsided else part
    return (firm_wording(db, lookup, make, model) if db is not None else None) or part


def _other_wording(name: str) -> str:
    """A named unlisted part as the firm would print it: the side last as
    LH / RH ("Left rear air vent" -> "Rear air vent LH")."""
    side = side_of(name)
    base = clean_part_name(_without_side(name)) or name
    return f"{base} {SIDE_CODES[side]}" if side else base


def item_source(item: dict) -> str:
    """The source_part an item's Annex A rows carry: its part, or for a
    named unlisted part "Other / Not Listed: <name>". A row made with the
    bare "Other / Not Listed" stands for every unnamed one instead."""
    other = other_part_name(item)
    return _other_source(other) if other else str(item.get("part") or "").strip()


def item_row_name(item: dict, vehicle: dict, unsided: bool = False) -> str:
    """An item's Annex A wording without past cases (the floor): a named
    unlisted part by its name, anything else as row_name(None, ...). For
    synthesize_annexes' scaffold, which has no database."""
    other = other_part_name(item)
    if other:
        return _other_wording(other)
    return row_name(None, str(item.get("part") or "").strip(), vehicle, unsided=unsided)


# Words that say where or on what, not what: "window regulator" is the
# "front door glass regulator mechanism".
_NOT_WHAT = {"front", "rear", "door", "glass", "window", "with", "and", "the", "of", "c", "w", "set", "pcs"}
# A last word that names no part of its own: the head is the word before.
_NOT_HEAD = {"mechanism", "unit", "set", "pcs"}


def _words(text: str) -> list[str]:
    """The words of a line's wording, plurals as singular ("clips" ->
    "clip")."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
            for w in normalise_item(text).split()]


def _head(words: list[str]) -> str | None:
    """The thing a wording names: its last word ("motor" in "... regulator
    mechanism motor", "regulator" in "... regulator mechanism")."""
    rest = list(words)
    while len(rest) > 1 and rest[-1] in _NOT_HEAD:
        rest.pop()
    return rest[-1] if rest else None


def _matching_line(name: str, lines: list[dict]) -> dict | None:
    """The past line a named unlisted part is: the one naming the same
    thing (_head: "motor", "garnish", "vent") with most of its other words,
    the closest first. None when no line does -- a "Rear bumper bracket" is
    not the "Rear bumper fascia", nor "Door glass" the "door outer glass
    moulding"."""
    words = _words(name)
    if not words:
        return None
    head, wanted = _head(words), set(words) - _NOT_WHAT or set(words)
    best, best_score = None, None
    for ln in lines:
        line_words = _words(ln["name"])
        have = set(line_words)
        if _head(line_words) != head:
            continue
        overlap = len(wanted & have) / len(wanted)
        if overlap < 0.6:
            continue
        # Most of the name found, then the fewest words beside it.
        score = (overlap, -len(have - set(words)), -len(ln["name"]))
        if best_score is None or score > best_score:
            best, best_score = ln, score
    return best


def _unpriced_row(part: dict, name: str) -> dict:
    row = {
        "part_name": name,
        "condition": "",
        "action": "",
        "qty": 1.0,
        "qty_text": None,
        "workshop_est": 0.0,
        "discount_pct": DEFAULT_DISCOUNT,
        "adjusted_cost": 0.0,
        "is_net_item": False,
        "oem_part_number": part.get("oem_part_number"),
        "suggested_from": None,
        "usual_unit_price": None,
        "prefilled": False,
        "origin": "detection",
        "source_part": part.get("source") or part["part"],
        "stale": False,
    }
    row.update(_main_row_terms(part))
    return row


def _scope_vehicle(scope: str) -> str:
    """"Honda Vezel" from suggest's scope label ("past Honda Vezel cases"),
    "Honda" when only the make matched, "all makes" otherwise."""
    if scope.startswith("past ") and scope.endswith(" cases"):
        return scope[len("past "):-len(" cases")]
    return "all makes"


def _scope_of(group: dict | None, suggestion: dict) -> str:
    """Where a group's lines came from: its own scope when suggest() fell
    back to the make's cases for that part alone (contract 8 L review), else
    the answer's."""
    return (group or {}).get("scope") or suggestion.get("scope") or ""


def _rows_for(part: dict, suggestion: dict, group: dict, floor: str | None = None, is_main=None) -> list[dict]:
    """The past cases' lines for one damaged part, as priced Annex A rows.
    floor: the part's own wording (row_name without past cases). is_main
    (wording -> bool): only such a line is the part's own row, never a
    sub-part (c3: _sensor_main_lines, review R3-M1); none of them: no row
    is (the caller adds the part's own). None: any part line."""
    vehicle = _scope_vehicle(_scope_of(group, suggestion))
    lines = group["lines"]
    # The damaged part itself, which alone takes the item's condition and
    # remarks (_main_row_terms): the line worded as the part is ("Front
    # wheel rim" for a front wheel), else the shortest wording among the
    # lines that are parts rather than fittings ("tailgate" before
    # "tailgate stopper"). Shortest alone made another model's "Sport rim"
    # the main row of a front wheel the same make's "Front wheel rim" was
    # also priced for.
    # Chosen from the whole kit: the lines already in this Annex A as well
    # (group["held"], suggest(held=True)). Among the rest only, a bumper
    # whose own "Front bumper" row was kept made its "Front bumper
    # absorber" its own row, which took the bumper's Repair and was
    # disallowed in full (review-sb1 P2). When the part's own line is held,
    # no new row is its own row.
    parts_only = [ln for ln in lines + list(group.get("held") or [])
                  if ln["kind"] != "fitting" and (is_main is None or is_main(ln["name"]))]
    floor_key = normalise_item(floor) if floor else None
    main = next((ln for ln in parts_only if floor_key and normalise_item(ln["name"]) == floor_key), None)
    if main is None and parts_only:
        main = min(parts_only, key=lambda ln: (len(normalise_item(ln["name"])), ln["name"]))
    rows = []
    for ln in lines:
        qty = float(ln.get("qty") or 1.0)
        price = ln.get("usual_unit_price")
        # The W/shop Est column is the workshop's line total. Past cases give
        # two figures per unit: what the workshop asked (usual_unit_est) and
        # what it was adjusted to (usual_unit_price). Putting the adjusted
        # figure in the estimate column discounted it twice (a bumper the
        # firm took from 1,020 to 816 came out as 816 -> 652.80).
        est_unit = ln.get("usual_unit_est")
        if ln is main:
            condition = part["condition"]  # _main_row_terms below
        elif ln["kind"] == "fitting" and ln.get("conditions"):
            # Every past case said Necessary / Serviceable: a fitting label,
            # not a damage finding, so it carries over.
            conds = [c for c in ln["conditions"] if c.strip().lower() in FITTING_CONDITIONS]
            condition = max(sorted(conds), key=conds.count) if conds else ""
        else:
            condition = ""
        nett = bool(ln.get("nett_majority"))
        if price and not est_unit:
            est_unit = price if nett else round(float(price) / (1.0 - DEFAULT_DISCOUNT), 2)
        cases = int(ln.get("cases") or 0)
        # The book prices a line only from 2+ distinct imported past cases
        # (owner K0 and final model, 24 Nov 2026; history.price_usable:
        # never a case signed off here): a one-off or a mistyped line is
        # listed, unpriced, never copied into every later case of the car.
        price_cases = int(ln.get("price_from_cases") or 0)
        priced = bool(price and est_unit) and price_cases >= MIN_BOOK_CASES
        row = {
            "part_name": ln["name"],
            "condition": condition,
            "action": "",
            "qty": qty,
            "qty_text": ln.get("qty_text"),
            # The line total the workshop usually asked for this many.
            "workshop_est": round(float(est_unit) * qty, 2) if priced else 0.0,
            "discount_pct": 0.0 if nett else DEFAULT_DISCOUNT,
            "adjusted_cost": 0.0,  # synthesize_annexes works it out
            "is_net_item": nett,
            "oem_part_number": None,
            "suggested_from": f"{cases} past case{'s' if cases != 1 else ''} ({vehicle})",
            "usual_unit_price": price,
            "prefilled": True,
            "origin": "history",
            "source_part": part.get("source") or part["part"],
            "stale": False,
        }
        if priced:
            # Waits for a person (Confirm all prices, or typing over it).
            # An unpriced row has no price fields at all: no price, nothing
            # to confirm (schema.AnnexAPartItem.price_source).
            row.update(price_source="book", price_confirmed=False, book_price=round(float(est_unit), 2),
                       price_date=ln.get("price_last_seen"), price_cases=price_cases)
        if ln is main:
            row.update(_main_row_terms(part))
        rows.append(row)
    return rows


def _sided_namer(db: Session | None, part: dict, vehicle: dict):
    """For a part on a confirmed side: wording -> the same line's sided
    wording ("Tail lamp" -> "Tail lamp LH", "Tail lamp clips" -> the past
    cases' own form of it), found by line key among the lines the same
    make's history would write for the sided part, and the floor. Built on
    first use (most syncs rename nothing). None when the part has no
    confirmed side."""
    if part["unsided"] or part.get("other") or not known_part(part["part"]) or side_of(part["part"]) is None:
        return None
    cache: dict[str, str] | None = None

    def build() -> dict[str, str]:
        names: dict[str, str] = {}
        if db is not None:
            make, model = vehicle.get("make"), vehicle.get("model")
            suggestion = suggest(db, make=make, model=model, damaged_parts=[part["part"]], existing_items=[],
                                 body_type=vehicle.get("body_type"))
            for group in suggestion["groups"]:
                if group["reason"] == "damaged" and _scope_of(group, suggestion) != "all imported cases":
                    for ln in group["lines"]:
                        names.setdefault(normalise_item(ln["name"]), ln["name"])
        names.setdefault(normalise_item(row_name(None, part["part"], vehicle, unsided=True)), row_name(None, part["part"], vehicle))
        return names

    def sided(wording: str) -> str:
        nonlocal cache
        if cache is None:
            cache = build()
        return cache.get(normalise_item(wording), wording)

    return sided


def _other_rows(db: Session | None, part: dict, vehicle: dict, price_book: bool,
                learned: dict | None = None) -> list[dict]:
    """The row for a named "Other / Not Listed" part: when its name reads
    as a known family (history.family_of: "window regulator motor") and the
    same make's past cases wrote a line that is this part (_matching_line),
    that line, priced, with the item's condition; else one unpriced row by
    its own name. Never the family's whole kit: the part is one line of it,
    and the rest is for the listed parts to bring. A learned component
    (step 3B: `learned`, by the item's component_key) prints in its own
    wording, LH / RH last, and its row carries the key."""
    rows = _other_rows_by_name(db, part, vehicle, price_book)
    entry = (learned or {}).get(part.get("component_key") or "")
    if entry:
        from app.parts.components import prints_as

        side = side_of(part["other"])
        body = vehicle.get("body_type") or body_type_for(vehicle.get("make"), vehicle.get("model"))
        wording = prints_as(entry, side.lower() if side else None, body, part.get("component_rev"))
        for row in rows:
            if wording:
                row["part_name"] = wording
            row["component_key"] = entry["key"]
    return rows


def _other_rows_by_name(db: Session | None, part: dict, vehicle: dict, price_book: bool) -> list[dict]:
    name = part["other"]
    family_part = canonical_part(name) if price_book and db is not None else None
    if family_part:
        make, model = vehicle.get("make"), vehicle.get("model")
        suggestion = suggest(db, make=make, model=model, damaged_parts=[family_part], existing_items=[], unsided=True,
                             body_type=vehicle.get("body_type"))
        group = next((g for g in suggestion["groups"] if g["reason"] == "damaged" and g["lines"]), None)
        line = _matching_line(name, group["lines"]) if group and _scope_of(group, suggestion) != "all imported cases" else None
        if line is not None:
            row = _rows_for(part, suggestion, {"lines": [line], "scope": group.get("scope")})[0]
            row.update(_main_row_terms(part))
            side = side_of(name)
            if side:
                row["part_name"] = f"{row['part_name']} {SIDE_CODES[side]}"
            return [row]
    return [_unpriced_row(part, _other_wording(name))]


# ------------------------------------------- a parking sensor's end (c3)
#
# The AI names a parking sensor only "Parking Sensor", from the front of the
# car too, and the firm's wording for that is "Reverse sensor" -- the rear
# one -- so a front-end case printed a reverse sensor (owner decision c3, 20
# Dec 2026). With settings.annex_sensor_end on, its Annex A row takes the end
# the case shows (sensor_end): worded "Front parking sensor" (the car map's
# Front Parking Sensor's floor) and priced from the past front-sensor lines
# only, or "Reverse sensor" without them. The damage item keeps its name:
# the 3D map, links, accuracy and detection read it. Off, or no end: as
# before, byte for byte.
PLAIN_SENSOR = "Parking Sensor"
FRONT_SENSOR = "Front Parking Sensor"
# The end a sensor line's wording names (sensor_line_end): a front word
# anywhere and no rear word, or a rear word and no front word. Both ("Front
# & rear parking sensors", "RR/FR parking sensor", "Front parking sensor &
# rear parking sensor") or neither ("Parking sensor bracket") name no one
# end (review L1, R2-L2). Plain word searches: linear on any length.
_FRONT_WORD = re.compile(r"\b(?:front|frt|fr|fore)\b", re.I)
_REAR_WORD = re.compile(r"\b(?:rear|rr|reverse|reversing)\b", re.I)
# A line or row about the sensor: its family (history.family_of), or the
# sensor's own words under another family's rule ("Front bumper parking
# sensor" is a Front Bumper line by master's rules).
_SENSOR_WORDS = re.compile(r"\b(?:parking|reverse|reversing)\s+sensor", re.I)
# A sensor's sub-part, not the sensor itself: with no end named, the same
# part at either end ("Parking sensor bracket", "Parking sensor holder"),
# so suggested for both (review R2-L2).
_SENSOR_SUB_PART = re.compile(
    r"\b(?:brackets?|holders?|retainers?|clips?|covers?|bezels?|rings?|grommets?|seals?|mounts?|mounting|"
    r"wiring|wires?|harness|harnesses|sockets?|connectors?|caps?|collars?|gaskets?|rubbers?|screws?|bolts?|"
    r"nuts?|tapes?|cushions?|spacers?|washers?|pads?|cables?)\b",
    re.I,
)
# Work on the sensor, not the sensor itself ("Parking sensor calibration",
# "Paint parking sensor", "Labour - fit parking sensor"): a kept row of it
# never stands for the sensor's own row (review R5-L1).
_SENSOR_SERVICE = re.compile(
    r"\b(?:calibrat(?:e|ed|es|ing|ion)|re-?program(?:me|med|ming)?|program(?:me|med|ming)?|coding|"
    r"initiali[sz](?:e|ed|ing|ation)|reset|set-?up|align(?:ed|ing|ment)?|aiming|paint(?:ed|ing|work)?|"
    r"re-?spray(?:ed|ing)?|spray(?:ed|ing)?|labou?r|install(?:ed|ing|ation)?|fit|fitting|refit|remove|removal|"
    r"diagnos(?:e|is|tic|tics)|scan(?:ned|ning)?|test(?:ed|ing)?|check(?:ed|ing)?)\b",
    re.I,
)
# The end a person's point of impact names ("Front LH quarter", "Rear
# centre"); both or neither: none.
_IMPACT_FRONT = re.compile(r"\bfront\b", re.I)
_IMPACT_REAR = re.compile(r"\b(?:rear|back)\b", re.I)


def sensor_line_end(name: str | None) -> str | None:
    """"front" | "rear" | None: the end a parking sensor line's wording
    names. "front": a front word ("front", "frt", "fr", "fore") anywhere and
    no rear word -- "Front parking sensor", "Fr. parking sensor bracket",
    "Parking sensor (front)", "Front bumper parking sensor" (review R2-L2).
    "rear": a rear word ("rear", "rr", "reverse", "reversing") and no front
    word -- "Reverse sensor", "Rear parking sensor". Else None: both ends
    or neither -- "Parking sensor", "Parking sensor bracket"."""
    text = str(name or "")
    front, rear = bool(_FRONT_WORD.search(text)), bool(_REAR_WORD.search(text))
    if front == rear:
        return None
    return "front" if front else "rear"


def front_sensor_line(name: str | None) -> bool:
    """Whether a past parking sensor line is worded for the front sensor
    (sensor_line_end)."""
    return sensor_line_end(name) == "front"


def _sensor_line(name: str | None) -> bool:
    """A line about the parking sensor: its family is the sensor's, or it
    says "parking / reverse sensor" under another family's rule."""
    text = str(name or "")
    return family_of(text) == PLAIN_SENSOR or bool(_SENSOR_WORDS.search(text))


def sensor_end(data: dict, damaged: list[dict] | None = None) -> str | None:
    """"front" | "rear" | None: the end of the car a plain Parking Sensor on
    this case is at, from what the case shows (settings.annex_sensor_end):

      1. the other parts listed (not dismissed) that sit at one end
         (links.end_of: links.FRONT_END / REAR_END; doors, sills and the
         roof at neither) -- all at the front: front; all at the rear:
         rear. The sensor sits in a bumper, so it follows the damaged end
         a person reviews; never a fresh AI guess about the sensor.
      2. Both ends, or no end part: the point of impact, only once a person
         has ticked it (data["checked"]; an AI guess is not used) and only
         when it names one end.
      3. Else None: unknown, worded and priced as before.

    The reporter's front / rear tap in the Telegram chat is not used: it
    lives in the chat's session only and never reaches the case, whose
    Annex A is synced later on the website."""
    from app.intake.links import end_of
    from app.reports.review import checked_of

    damaged = _damaged(data) if damaged is None else damaged
    dismissed = {_part_key(p) for p in (data.get("dismissed_parts") or []) if p}
    ends = {end_of(p["key"]) for p in damaged
            if p["key"] and p["key"] != PLAIN_SENSOR and p["key"] not in dismissed and not p["other"]}
    ends.discard(None)
    if len(ends) == 1:
        return ends.pop()
    mark = checked_of(data).get("vehicle_info.point_of_impact")
    impact = str(((data.get("vehicle_info") or {}).get("point_of_impact")) or "")
    if isinstance(mark, dict) and not mark.get("na") and impact.strip():
        front, rear = bool(_IMPACT_FRONT.search(impact)), bool(_IMPACT_REAR.search(impact))
        if front != rear:
            return "front" if front else "rear"
    return None


def _sensor_own_row(row: dict) -> bool:
    """A kept row under the plain sensor (source_part) that stands for the
    sensor itself: not a fitting, a sub-part (_SENSOR_SUB_PART) or work on
    it (_SENSOR_SERVICE). Any wording else -- a person's "PDC sensor", a
    plain "Parking sensor" (review R4-L1); not "Parking sensor
    calibration" or "Paint parking sensor" (review R5-L1). By wording, not
    the row's `main` mark: rows saved before it have none."""
    name = str(row.get("part_name") or "")
    return (bool(row.get("source_part")) and _part_key(row["source_part"]) == PLAIN_SENSOR
            and not is_fitting_row(row) and not _SENSOR_SUB_PART.search(name)
            and not _SENSOR_SERVICE.search(name))


def _sensor_row(row: dict) -> bool:
    """A kept row made for the plain sensor (source_part) about the sensor
    (_sensor_line)."""
    return (bool(row.get("source_part")) and _part_key(row["source_part"]) == PLAIN_SENSOR
            and _sensor_line(row.get("part_name")))


def _other_end_rows(kept: list[dict], end: str | None) -> set[int]:
    """The kept sensor rows (_sensor_row; a person's too) whose wording
    names the end the case does NOT show (review R2-L1) -- filed as
    "Front parking sensor 240", then the bumper corrected to Rear Bumper;
    or a case priced before c3 whose "Reverse sensor" is on a front case.
    The sync flags them stale: printed until a person Keeps (then it is
    their own line) or Removes them, as a row whose part is gone. None
    when the end is unknown."""
    if end is None:
        return set()
    return {id(r) for r in kept
            if not r["stale"] and _sensor_row(r) and sensor_line_end(r.get("part_name")) not in (None, end)}


def _kept_sensor_end(own: list[dict]) -> str | None:
    """The end the plain sensor's own kept rows already name, when they
    agree (a case synced before: "Front parking sensor", priced or a
    person's) -- else None. That row is the sensor's line: the sync prices
    no other end's line beside it (review H2). With the case's end known,
    rows naming the other end are flagged first (_other_end_rows) and are
    not in `own`: the case's end is used."""
    ends = {sensor_line_end(r.get("part_name")) for r in own
            if not is_fitting_row(r) and _sensor_row(r)}
    ends.discard(None)
    return ends.pop() if len(ends) == 1 else None


def _sensor_lines(end: str):
    """suggest()'s keep_line for a plain sensor at `end`: every past line
    but the sensor lines of the other end. A sensor line naming no end:
    a sub-part ("Parking sensor bracket") for both ends (review R2-L2);
    the sensor itself ("Parking sensor", "Front & rear parking sensors")
    for the rear only -- the firm's "Reverse sensor", as every sensor
    printed before c3."""
    def keep(item: str) -> bool:
        if family_of(item) != PLAIN_SENSOR:
            return True
        named = sensor_line_end(item)
        if named is not None:
            return named == end
        return end == "rear" or bool(_SENSOR_SUB_PART.search(item))
    return keep


def _sensor_main_lines(end: str):
    """suggest()'s main_line and _rows_for's is_main for a plain sensor at
    `end`: the lines that are the sensor itself at that end -- a sensor
    line (_sensor_line), no sub-part, naming `end` (or naming none, for the
    rear: "Parking sensor", as _sensor_lines). The scope and the part's own
    row are chosen on these alone: a rear kit's "Parking sensor bracket"
    kept for a front case never stands for the sensor, nor decides that the
    model covers it (review R3-M1)."""
    def main(item: str) -> bool:
        if not _sensor_line(item) or _SENSOR_SUB_PART.search(item):
            return False
        named = sensor_line_end(item)
        return named == end if named is not None else end == "rear"
    return main


def sync_annex_a(db: Session, data: dict, price_book: bool, user_id: str | None = None) -> dict:
    """Returns the case data with Annex A following its damage list and
    the annex totals worked out (synthesize_annexes_for_report).

    The rows it makes are priced by the Stage 1 price choice (app/parts/
    prices.py): this person's own price (user_id; None: nobody's), then
    an admin-approved price, then the book's median of 2+ confirmed past
    cases -- the last two only with price_book -- each waiting for a
    person (price_confirmed False).

    Kept as they are: every row a person priced, typed (origin "typed",
    even unpriced) or looked up, rows carrying a parts-catalogue row
    (catalogue_ref, with it), and rows from past cases that carry a
    price. A kept row made for a part that is no longer damaged gets
    stale = True (and loses it when the part is damaged again); a line
    with no source_part is a hand-added one and is never stale.

    Rebuilt from the current damage list: the unpriced detection/history
    rows. For a price-book user (api/parts._sees_price_book) each damaged
    part gets the rows past cases wrote for it: one row per past line, qty
    the past median (and "1set" when past cases wrote it so), workshop_est
    = usual unit price x qty, the past section's majority for List /
    S/Nett, 20% discount on list items, tagged prefilled with
    `suggested_from` and `usual_unit_price`. The damaged part itself takes
    the item's condition in the firm's words and its remarks as the
    Remarks (condition "Repair": disallowed at 100%); a fitting (clips,
    seals) keeps the past cases' "Necessary"; anything else is left blank.
    A part with no same-make history -- or anyone else's case, where the
    price book is hidden -- gets one unpriced row, named in the firm's
    words (row_name), never by its canonical name; a part whose side is
    undetermined never takes a past case's LH / RH. A named "Other / Not
    Listed" part gets one row of its own (_other_rows), after the listed
    parts' rows and only when none of them is already that line. Parts in
    data["dismissed_parts"] get no rows. Kept rows first in their order,
    then the new List items, then S/Nett, numbered "1.0"... in that order.
    With settings.annex_sensor_end on, a plain Parking Sensor at a known
    end (sensor_end) is worded and priced for that end (c3), and its kept
    rows worded for the other end are flagged stale (_other_end_rows).
    """
    data = dict(data)
    vehicle = data.get("vehicle_info") or {}
    make, model = vehicle.get("make"), vehicle.get("model")
    damaged = _damaged(data)
    learned = _learned(db, damaged)
    damaged_names = {p["part"] for p in damaged}
    damaged_keys = {p["key"] for p in damaged}
    dismissed = {_part_key(p) for p in (data.get("dismissed_parts") or []) if p}
    # Kit lines a person unticked under a part (step 4A's checklist,
    # review-4a M1): never put back by a sync.
    dismissed_lines = dismissed_line_keys(data)
    # A line no past case gave a side is held once per FAMILY (below): one
    # unticked under the left lamp stays off under the right lamp too, not
    # moved there (re-review R1).
    dismissed_family = {(_held_family(_family(part_key)), (norm, side))
                        for part_key, norm, side in dismissed_lines if part_key}

    # A row made for an unnamed "Other / Not Listed" (before other_part_name,
    # or before the surveyor named it) goes with the one named Other on the
    # list once the unnamed one is gone: naming it must not leave its priced
    # row stale and add a second, unpriced one (review, 2026-11-10).
    named_others = [p for p in damaged if p["other"]]
    adopt = named_others[0]["source"] if len(named_others) == 1 and OTHER_PART not in damaged_keys else None

    kept = []
    # Each stored line's id first, from its place in the stored list (Stage
    # 1 review H2; annex_lines): a kept line from before ids keeps the one
    # a page already holds for it.
    stored = ensure_line_ids([dict(it) for it in ((data.get("annex_a") or {}).get("items") or []) if isinstance(it, dict)])
    for row in stored:
        if _machine_owned(row, damaged_names):
            continue
        row = dict(row)
        row["origin"] = origin_of(row, damaged_names)  # written back, so old rows are derived once
        row.setdefault("source_part", None)
        if adopt and row["source_part"] and _part_key(row["source_part"]) == OTHER_PART:
            row["source_part"] = adopt
        row["stale"] = bool(row["source_part"]) and _part_key(row["source_part"]) not in damaged_keys
        kept.append(row)
    # c3: the end a plain Parking Sensor is at (sensor_end), once per sync;
    # its kept rows worded for the other end are flagged stale, Keep or
    # Remove (_other_end_rows, review R2-L1). Off: none.
    sensors_on = settings.annex_sensor_end == "on" and any(p["key"] == PLAIN_SENSOR for p in damaged)
    case_sensor_end = sensor_end(data, damaged) if sensors_on else None
    other_end = _other_end_rows(kept, case_sensor_end)
    for row in kept:
        if id(row) in other_end:
            row["stale"] = True

    # Kept rows follow tab-1 changes (_refresh_kept): a main row's condition
    # and remarks, and the sided wording once an inferred side is confirmed.
    by_key = {}
    for part in damaged:
        by_key.setdefault(part["key"], part)
    namers: dict = {}
    for row in kept:
        part = by_key.get(_part_key(row["source_part"])) if row["source_part"] and not row["stale"] else None
        if part is not None:
            if part["part"] not in namers:
                namers[part["part"]] = _sided_namer(db, part, vehicle)
            _refresh_kept(row, part, namers[part["part"]])

    new_rows: list[dict] = []
    # Per damaged part (by _part_key): two parts may share a wording ("Tail
    # lamp" for a left and a right lamp whose sides are both still
    # unconfirmed), and each keeps its own rows and prices. Two entries of
    # the damage list that name ONE part ("Rear bumper fascia" and "Rear
    # bumper side LH" are both Rear Bumper) share its rows: keyed by the
    # entry's own name, each pulled the whole past kit and every line was
    # priced twice (live check of 2026-11-09).
    seen: set[tuple] = set()
    # A past line no past case gave a side ("Taillamps assy" x2) stands for
    # its family: held once, by whichever damaged side's row has it.
    family_held = {(_held_family(_family(r["source_part"])), line_key(r.get("part_name", "")))
                   for r in kept if r.get("source_part") and not r["stale"]}
    # Such a line kept under a part no longer damaged (stale) moves under
    # the family's damaged part that asks for it (below), instead of that
    # part getting a fresh copy: left stale, the other lamp got its own
    # line, and adding the first lamp back un-staled the old row -- the
    # line printed twice, priced twice (review-4a re-review 3). The first
    # such row in the table, with its price and values.
    stale_family: dict[tuple, dict] = {}
    for r in kept:
        if r.get("source_part") and r["stale"]:
            stale_family.setdefault((_held_family(_family(r["source_part"])), line_key(r.get("part_name", ""))), r)
    # A car map part (taxonomy.CAR_MAP_PARTS) has no past family of its own:
    # its line sits in the kit of the panel it is fitted to ("Front bumper
    # absorber" is a front bumper line). The lines its own kept rows hold
    # are not printed again from that kit, and it goes after the canonical
    # parts (below) so its one unpriced row isn't added beside the kit's.
    # Its rows hold their lines stale too (its part removed): the row waits
    # for a person (Keep or Remove) and is the part's own again when the part
    # is added back. A fresh copy from the kit beside it printed the line
    # twice once the part came back (review-sb1 P1); moved into the kit, it
    # kept the removed part's condition (a Repair 0.00 under a panel on
    # Replace) and never followed the part again (review-sb2 M1). A row with
    # no side (the part's side never confirmed) holds the sided kit line as
    # a live one does (review-sb2 M2) -- on the side the part was placed, or
    # either side for a part with no side, never a sided panel's own line
    # (car_map_holds, review-sb3 N5, review-sb4 L1, L2).
    car_map = set(CAR_MAP_PARTS)
    car_map_held = car_map_holds(kept)
    # The other way, a line kept under a part no longer damaged (stale) moves
    # under the listed car map part with no row of its own whose line it is
    # (the bumper removed, the absorber listed), as that part's own row
    # (_take_as_own), instead of the part getting a fresh one beside it.
    # The first such row in the table; another car map part's row never
    # (review-sb2 L1: two brackets whose sides nobody confirmed are worded
    # alike, and one's price is no answer for the other: it stays stale).
    stale_rows = [r for r in kept if r.get("source_part") and r["stale"] and r["source_part"] not in car_map]
    # And the same rule the other way for a car map part whose side nobody
    # confirmed (its one row worded with no side): the panel's kit line of
    # its wording on the side the AI placed it stands for it, as its own row
    # with no side holds the kit's line on its side (car_map_holds:
    # review-sb2 M2). Filed with the bumper, the bracket placed left printed
    # the kit's "Front bumper side bracket LH" (60.00, from the book) and an
    # unpriced "Front bumper side bracket" of its own: priced, the bracket
    # was charged twice (review-sb2 P3). A line on the other side never
    # stands for it (review-sb3 M1, L1: _kit_line_for_unsided). A kit line
    # stands for one part only: never the line of a listed car map part on
    # a confirmed side (its own side's line, above), nor one another part
    # whose side nobody confirmed took first. The same for a car map part
    # with a "(side undetermined)" name (_row_has_no_side: no side to keep
    # to, so a line on either side, but never a sided panel's own line):
    # filed with the bumper, "Front Bumper Bracket (side undetermined)" also
    # printed the kit's LH line and an unpriced one of its own (review-sb3
    # L2).
    # Every line a car map part stands on this sync is counted in `taken`
    # (id -> parts), so it stands for no more parts than its qty
    # (_has_room): the bumper kit's "Front bumper side bracket" (no side,
    # qty 1) stood for a confirmed left bracket AND a right one, one line
    # for two, when filed together or the bumper first; the brackets priced
    # first, two (review-sb4 N4); a "Boot lid gas stay" x2 stands for both
    # struts (review-sb5 M1). Parts with the surest side claim first
    # (_fold_rank), so the damage list's order never decides which.
    taken: dict[int, int] = {}
    sided_car_map_lines = set()
    if any(p["part"] in car_map and _row_has_no_side(p) and p["key"] not in dismissed for p in damaged):
        sided_car_map_lines = {line_key(row_name(db, p["part"], vehicle)) for p in damaged
                               if p["part"] in car_map and not _row_has_no_side(p) and p["key"] not in dismissed}
    # Named unlisted parts last, so one that a listed part's past lines
    # already hold (a "Rear air vent" in the Civic's bumper kit) isn't
    # printed twice; car map parts just before them (above), the surest
    # side first (_fold_rank) -- only for which line each claims: the new
    # rows still print in that order with the damage list's order within
    # (_in_list_order, after the loop).
    places = {n: (p["other"] is not None, p["part"] in car_map, n) for n, p in enumerate(damaged)}
    turns: list[tuple[int, tuple]] = []  # (new rows made before the part's turn, its place)
    for n in sorted(places, key=lambda n: (*places[n][:2], _fold_rank(damaged[n]) if places[n][1] else (), n)):
        part = damaged[n]
        turns.append((len(new_rows), places[n]))
        key = part["key"]
        if key in dismissed:
            continue
        # The kept rows that may stand for this part's lines: its own, and
        # hand lines (no source_part). Another part's rows never do -- the
        # other lamp's "Tail lamp" is not this one's. Nor a sensor row
        # flagged for naming the other end (other_end, c3).
        own = [r for r in kept if (not r.get("source_part") or _part_key(r["source_part"]) == key)
               and id(r) not in other_end]
        own_names = [r.get("part_name", "") for r in own]
        own_keys = {line_key(n) for n in own_names}
        # A kept row already made for this part -- typed, priced, or a case
        # filed before 2026-11-06 whose row says "Boot Lid" where the
        # firm's wording now says "Tail gate assy" -- stands for it: no
        # second, unpriced row (review, 2026-11-08).
        # A fitting under the part (ticked on the checklist, 3B's "Add new
        # component", a kit's clips) is never the part's own line: with
        # only fittings kept, the part's own row is made again (review-4a
        # H1 -- before, the bumper's line went and only its clips printed).
        has_own_row = any(r.get("source_part") and _part_key(r["source_part"]) == key and not is_fitting_row(r)
                          and id(r) not in other_end for r in kept)
        if part["other"]:
            if not has_own_row:
                every_line = {line_key(r.get("part_name", "")) for r in kept + new_rows}
                for row in _other_rows(db if price_book else None, part, vehicle, price_book, learned):
                    if not _covered(row["part_name"], every_line):
                        new_rows.append(row)
            continue
        # An unconfirmed inferred side is looked up without its side: the
        # family's lines with no LH / RH, at its end of the car (suggest's
        # unsided). The rows' source_part stays part["part"], the sided name
        # (side_unconfirmed).
        name = canonical_part(part["part"])
        side = None if part["unsided"] else side_of(part["part"])
        # c3: a plain Parking Sensor at a known end -- the case's
        # (sensor_end; its rows for the other end flagged above), else its
        # own kept rows' (a row already printed is the sensor's line; review
        # H2) -- is worded as that end's sensor (worded_as) and priced from
        # that end's past lines only (keep_line).
        # Its own kept row is any but a sub-part or work on it
        # (_sensor_own_row): a kept sub-part alone (a priced "Parking sensor
        # bracket") or a "Parking sensor calibration" is not the sensor's
        # row, and the sensor's own is made beside it (review R3-M1,
        # R5-L1); a person's "PDC sensor" or a plain "Parking sensor" is
        # (review R4-L1).
        worded_as, keep_line, main_line = part["part"], None, None
        if sensors_on and key == PLAIN_SENSOR:
            end = case_sensor_end or _kept_sensor_end(own)
            if end is not None:
                keep_line, main_line = _sensor_lines(end), _sensor_main_lines(end)
                if end == "front":
                    worded_as = FRONT_SENSOR
                has_own_row = any(_sensor_own_row(r) for r in own)
        # Kept lines that stand for this part's side (or no side): suggest()
        # strips LH/RH when it leaves out lines already in the table, so a
        # kept "Tail lamp LH" must not hide the lines for Right Tail Lamp.
        existing = [n for n in own_names if side_of(n) in (None, side)]
        found = None
        if price_book and name and name != "Other / Not Listed":
            # Per part, so two sides of one family ("Left Tail Lamp" and
            # "Right Tail Lamp") each get their own lines; lines already
            # typed into this Annex A are not repeated.
            # held: the kit's lines already here too, for _rows_for's choice
            # of the part's own row.
            suggestion = suggest(db, make=make, model=model, damaged_parts=[name], existing_items=existing,
                                 unsided=part["unsided"], body_type=vehicle.get("body_type"), held=True,
                                 **({"keep_line": keep_line, "main_line": main_line} if keep_line is not None else {}))
            found = next((g for g in suggestion["groups"] if g["reason"] == "damaged" and g["lines"]), None)
            # Another make's prices are no estimate for this car: with no
            # same-make history the part stays unpriced (the suggestions
            # panel still offers those lines, labelled, for a person to pick).
            if found and _scope_of(found, suggestion) == "all imported cases":
                found = None
        if not found:
            # No past case covers it (or its lines are all typed already):
            # one unpriced row, worded as the firm would (row_name).
            row_part_name = row_name(db, worded_as, vehicle, unsided=part["unsided"])
            if part["part"] not in car_map:
                covered = has_own_row or _covered(row_part_name, own_keys) or _covered(part["part"], own_keys)
            else:
                # Its own rows by wording (its fittings: has_own_row counts
                # none); a hand line as any line in the table, below -- once.
                mine = {line_key(r.get("part_name") or "") for r in own if r.get("source_part")}
                covered = has_own_row or _covered(row_part_name, mine) or _covered(part["part"], mine)
                if not covered:
                    # Its line from another part's past kit, or a hand line,
                    # already in the table and no other car map part's line
                    # (_line_standing_for; a sided panel's line with no side
                    # on the panel's side: _panel_key, review-sb4 R-L1).
                    line = _line_standing_for(row_part_name, part["part"], kept + new_rows, car_map, taken)
                    if line is None and _row_has_no_side(part):
                        # Its side never confirmed, or a "(side undetermined)"
                        # name: that kit line on the side the AI placed it, if
                        # it did (sided_car_map_lines above).
                        line = _kit_line_for_unsided(row_part_name, side_of(part["part"]), kept + new_rows, car_map,
                                                     sided_car_map_lines, taken)
                    if line is not None:
                        # Known limit (c1; small batch 11 documents it, no
                        # change): the line standing for this part keeps the
                        # condition and Repair rule of the part whose kit it
                        # is -- this part's own condition never reaches it.
                        # A bumper on Replace with its absorber on Repair:
                        # filed together (or the bumper first), the absorber
                        # is charged on the bumper kit's line, 90.00 less 20%
                        # = 72.00; its own row priced first (car_map_holds
                        # then keeps the kit's line out), Repair is
                        # disallowed at 100% = 0.00. So the order decides.
                        # Changing it changes saved cases' amounts: an owner
                        # decision (bot-service README, "Known limits").
                        taken[id(line)] = taken.get(id(line), 0) + 1
                        covered = True
                # Or kept under a part no longer damaged: that row, as this
                # part's own (stale_rows above). Also in a sync without the
                # price book: the row and its price are on the case already.
                moved = None if covered else _take_stale(stale_rows, row_part_name)
                if moved is not None:
                    _take_as_own(moved, part)
                    if part["part"] not in namers:
                        namers[part["part"]] = _sided_namer(db, part, vehicle)
                    _refresh_kept(moved, part, namers[part["part"]])
                    covered = True
            # c3: nor the sensor's own row a person unticked, as below (its
            # kit's lines all kept, the next sync comes here; review R4-L1).
            if main_line is not None and (key, *line_key(row_part_name)) in dismissed_lines:
                covered = True
            if not covered and (key, row_part_name) not in seen:
                seen.add((key, row_part_name))
                new_rows.append(_unpriced_row(part, row_part_name))
            continue
        # c3: the past lines found hold no main sensor line (its sub-parts
        # only, e.g. a rear kit's bracket on a front case, no front sensor
        # line in the make's cases either): the sensor's own row, unpriced,
        # first -- the bracket beside it, never instead (review R3-M1). Not
        # when a kept row stands for it, as on the not-found path above, nor
        # when a person unticked it (dismissed_lines, as the kit's lines;
        # review R4-L1).
        if main_line is not None and not has_own_row and not any(
                main_line(ln["name"]) for ln in found["lines"] + list(found.get("held") or [])):
            row_part_name = row_name(db, worded_as, vehicle, unsided=part["unsided"])
            stands = _covered(row_part_name, own_keys) or _covered(part["part"], own_keys)
            if (not stands and (key, *line_key(row_part_name)) not in dismissed_lines
                    and (key, row_part_name) not in seen):
                seen.add((key, row_part_name))
                new_rows.append(_unpriced_row(part, row_part_name))
        # _rows_for gives one row per past line, in order.
        floor = row_name(None, worded_as, vehicle, unsided=part["unsided"])
        for ln, row in zip(found["lines"], _rows_for(part, suggestion, found, floor, main_line)):
            if _covered(row["part_name"], own_keys) or car_map_covers(row["part_name"], car_map_held,
                                                                       side_of(part["part"])):
                continue
            if (key, *line_key(row["part_name"])) in dismissed_lines:
                continue
            if ln.get("sided"):
                # A past case wrote it for one side: this side's own row (a
                # left and a right lamp each get "Tail lamp LH" / "RH").
                owner = (key, row["part_name"])
            else:
                # No past case gave it a side: the past case's both-lamps
                # "Taillamps assy" x2 printed once per lamp priced four
                # lamps (live check, 2026-11-09). Once per family -- also
                # when another side's kept row already has it.
                fam_line = (_held_family(ln.get("family") or _family(part["part"])), line_key(row["part_name"]))
                if fam_line in family_held or fam_line in dismissed_family:
                    continue
                owner = ("family",) + fam_line
                moved = stale_family.pop(fam_line, None)
                if moved is not None and owner not in seen:
                    # The family's own line, under a part gone from the
                    # list: it moves under this one (stale_family above).
                    moved["source_part"], moved["stale"] = part.get("source") or part["part"], False
                    if moved.get("main"):
                        # Now this part's own row: its condition, remarks
                        # and Repair rule, even on a row a person edited
                        # (their price, qty and wording stay). Kept, it
                        # printed the removed lamp's "Replace" at 20% off
                        # under a lamp marked Repair (review-sb1 M1).
                        _follow_main(moved, part)
                    if part["part"] not in namers:
                        namers[part["part"]] = _sided_namer(db, part, vehicle)
                    _refresh_kept(moved, part, namers[part["part"]])
                    family_held.add(fam_line)
                    seen.add(owner)
                    continue
            if owner in seen:
                continue
            seen.add(owner)
            new_rows.append(row)
    new_rows = _in_list_order(new_rows, turns)

    # The new rows' prices: the person's own first, then an approved one
    # (prices.choose_prices); the book's are on them already (_rows_for).
    # Kept rows -- a person's, or priced before -- are never touched.
    if db is not None and new_rows and (user_id or price_book):
        choose_prices(db, new_rows, vehicle, user_id=user_id, price_book=price_book)

    items = kept + [r for r in new_rows if not r["is_net_item"]] + [r for r in new_rows if r["is_net_item"]]
    for i, row in enumerate(items, start=1):
        row["item_no"] = f"{i}.0"
    data["annex_a"] = {"items": items}
    # The rows are decided here: an empty table stays empty (no scaffold
    # for a part the surveyor dismissed).
    return synthesize_annexes_for_report(data, scaffold_annex_a=False)


def prefill_annex_a(db: Session, data: dict, user_id: str | None = None) -> dict:
    """sync_annex_a for someone who may see the price book: the name
    older callers use."""
    return sync_annex_a(db, data, price_book=True, user_id=user_id)


def prefill_counts(data: dict) -> tuple[int, int]:
    """(rows priced from past cases, rows still unpriced) in Annex A."""
    items = (data.get("annex_a") or {}).get("items") or []
    filled = sum(1 for r in items if r.get("prefilled") and float(r.get("workshop_est") or 0) > 0)
    unpriced = sum(1 for r in items if float(r.get("workshop_est") or 0) <= 0)
    return filled, unpriced


def unpriced_rows(data: dict) -> int:
    """Annex A lines still without a workshop estimate, counted as the
    Annex A tab counts "N lines unpriced" (a line with a description and
    no estimate), stale lines left out: their part is no longer damaged,
    so they wait on Keep or Remove, not on a price. From the rows as
    stored (no sync_annex_a): GET /reports counts every case with it, so
    a value that isn't a number counts as no estimate rather than failing
    the whole list."""
    annex = data.get("annex_a")
    items = annex.get("items") if isinstance(annex, dict) else None

    def unpriced(row) -> bool:
        if not isinstance(row, dict) or row.get("stale") or not str(row.get("part_name") or "").strip():
            return False
        try:
            return float(row.get("workshop_est") or 0) <= 0
        except (TypeError, ValueError):
            return True

    return sum(1 for row in items or [] if unpriced(row))
