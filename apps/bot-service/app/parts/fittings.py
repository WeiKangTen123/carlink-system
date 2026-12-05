"""Step 4A (plans/2026-11-23-report-and-parts P-parts section 4, P-S1 and
P-S2): "Fittings to renew" under each listed part, and "Paste lines" on
Annex A. No AI call anywhere here.

Decisions (owner, 2026):
  D3  staff without the price book may see past cases' fitting NAMES and
      QTY, never prices. Here: past lines only where the price book's
      wordings may go on this case (components.seeds_on_case: the person
      AND the case's owner see them -- the stricter of D3 and the 3D rule);
      a line learned from a signed-off Carlink case only for whoever sees
      the price book itself, as the Annex A suggestions panel shows them.
      Nobody gets a price from here.
  D4  a fitting is an Annex A line under its parent part (source_part,
      kind "fitting"), never a row on the damaged-parts list.
  D5  fittings are not counted as AI misses (app/reports/accuracy.py).

The checklist's lines: past cases first (history.suggest: the same model,
then the same make, then all imported cases), then a small generic table
per part family (GENERIC, made-up starting points written for Carlink,
never copied from a case). During intake the ticked lines ride on the
damage item (schema.FittingPick, item["fittings"]) and filing turns them
into Annex A lines (take_picks / add_pick_lines); on a filed case they are
Annex A lines from the start (set_part_lines).

Every name a person or a past case brings is checked with the add-component
name scrub (components.problem without the make / model rule: the case's
own line may name its badge): no plate, VIN, e-mail, person's name or title,
no run of 3+ digits, the case's own identifiers at any length.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.parts import components
from app.parts.history import (
    _BOOT_LID,
    _swap_word,
    canonical_part,
    family_and_side,
    is_learned,
    normalise_item,
    restricted,
    suggest,
)
from app.parts.prefill import (
    DISMISSED_LINES,
    _part_key,
    car_map_covers,
    car_map_holds,
    dismissed_lines_of,
    is_fitting_row,
    item_key,
    item_source,
    line_key,
)
from app.reports.db import SessionLocal
from app.reports.models import AppSetting
from app.reports.schema import FITTING_NAME_MAX
from app.reports.synthesize_annexes import DEFAULT_DISCOUNT, synthesize_annexes_for_report
from app.reports.taxonomy import OTHER_PART, unsided_part

logger = logging.getLogger(__name__)

FITTING = "fitting"
NECESSARY, SERVICEABLE = "Necessary", "Serviceable"
CONDITIONS = (NECESSARY, SERVICEABLE)
# Lines offered under one part, past ones first.
MAX_PER_PART = 10
# Kit lines remembered as unticked (data["dismissed_lines"]), newest kept.
MAX_DISMISSED = 300
# Fittings one part may carry (ticked during intake, or sent for it).
MAX_PICKS = 30
# Paste lines (P-S2): non-blank lines per paste, and characters in all.
MAX_PASTE_LINES = 50
MAX_PASTE_CHARS = 6000
MAX_QTY = 999

# Small generic starting points per part family (history.family_of's
# names), for a part no past case covers -- and every account, as nothing
# here comes from the price book. Plain trade words, qty as usually fitted;
# a sided part's lines get its LH / RH (_sided). Boot lid wording follows
# the car's body (tail gate on a hatchback).
GENERIC: dict[str, tuple[tuple[str, float], ...]] = {
    "Rear Bumper": (("Rear bumper clips", 10), ("Rear bumper side retainer", 2), ("Rear bumper upper retainer", 1)),
    "Front Bumper": (("Front bumper clips", 10), ("Front bumper side retainer", 2), ("Front bumper lower clips", 4)),
    "Boot Lid": (("Boot lid emblem", 1), ("Boot lid trim clips", 6)),
    "Rear Windscreen": (("Rear windscreen sealant", 1), ("Rear windscreen moulding", 1), ("Rear windscreen clips", 4)),
    "Front Windscreen": (("Front windscreen sealant", 1), ("Front windscreen moulding", 1), ("Front windscreen clips", 4)),
    "Front Door": (("Front door trim board clips", 10), ("Front door moulding clips", 4)),
    "Rear Door": (("Rear door trim board clips", 10), ("Rear door moulding clips", 4)),
    "Tail Lamp": (("Tail lamp gasket", 1), ("Tail lamp retaining nuts", 3)),
    "Headlamp": (("Headlamp mounting clips", 2),),
    "Front Fender": (("Front fender clips", 6), ("Front fender mounting bolts", 4)),
    "Front Grille": (("Front grille clips", 6), ("Front grille emblem", 1)),
    "Bonnet": (("Bonnet insulator clips", 8), ("Bonnet emblem", 1)),
    "Rear Quarter Panel": (("Rear quarter panel sealer", 1), ("Rear quarter panel moulding clips", 4)),
    "Front Wheel Arch Liner": (("Front wheel arch liner clips", 8),),
    "Rear Wheel Arch Liner": (("Rear wheel arch liner clips", 8),),
    "Wing Mirror": (("Wing mirror cover clips", 2),),
    "Fog Lamp": (("Fog lamp cover clips", 2),),
}

_QTY_TAIL = re.compile(r"(?:(?:^|(?<=\s))[xX]|×)\s*(\d{1,4}(?:\.\d+)?)\s*$")
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u00b7]+|\(?\d{1,2}[.)])\s+")


# ------------------------------------------------------------ the scrub


def guards(report, user, data: dict | None = None) -> tuple[list[str], set[str]]:
    """(identifiers, name words) a line is checked against: the case's own
    and the person's (components.guards_for) -- and on a save, those of the
    data being saved too (review-4a L7): a plate or a driver's name typed in
    the same save as a tick counts at once, not from the next save."""
    secrets_, names = components.guards_for(report, user)
    if isinstance(data, dict) and data is not getattr(report, "data", None):
        more, more_names = components.guards_for(SimpleNamespace(id=report.id, data=data), user)
        secrets_ = secrets_ + [s for s in more if s not in secrets_]
        names = set(names) | set(more_names)
    return secrets_, names


def name_problem(name: str | None, secrets_, name_words) -> str | None:
    """Why a fitting's or a pasted line's name may not go on Annex A, in a
    sentence; None when it may. components.problem without the make /
    model rule, worded for a line."""
    text = " ".join(str(name or "").split())
    if len(text) > FITTING_NAME_MAX:
        return f"Keep a line to {FITTING_NAME_MAX} characters or fewer: it is a part's name, not a note."
    why = components.problem(text, secrets_, name_words, models=False)
    if why is None:
        return None
    # The scrub speaks of a component's name; here it is an Annex A line,
    # which a signed-off case's history also shows on later cases.
    return why.replace("A component name", "A line").replace("a component name", "a line")


def tidy_name(name: str) -> str:
    """The name as saved: the scrub's normalised text (plain dashes and
    quotes, one space)."""
    return components.normalise(name)[0].strip()


# ------------------------------------------------------------ paste (P-S2)


def parse_paste(text: str) -> list[dict]:
    """Each non-blank line of a paste: {"line": its number (1-based, blank
    lines counted), "name", "qty", "error"?}. A trailing "x6", "x 6",
    "×6" is the qty (default 1); a leading bullet or "1." numbering goes.
    error: "qty" (0, over MAX_QTY, or more than 2 decimals), "over_limit"
    (past MAX_PASTE_LINES non-blank lines), "empty" (a qty with no name),
    "short" (a name of fewer than 2 letters: a lone "x" is no part --
    review-4a L9)."""
    out: list[dict] = []
    for number, raw in enumerate(str(text or "").splitlines(), start=1):
        line = " ".join(raw.split())
        if not line:
            continue
        entry: dict = {"line": number}
        if len(out) >= MAX_PASTE_LINES:
            out.append({**entry, "name": "", "qty": 1.0, "error": "over_limit"})
            continue
        line = _BULLET.sub("", line, count=1).strip() or line
        qty, decimals = 1.0, 0
        m = _QTY_TAIL.search(line)
        if m:
            qty = float(m.group(1))
            decimals = len(m.group(1).partition(".")[2])
            line = line[: m.start()].strip()
        entry.update(name=line, qty=qty)
        if not line:
            entry["error"] = "empty"
        elif sum(ch.isalpha() for ch in line) < 2:
            entry["error"] = "short"
        elif not 0 < qty <= MAX_QTY or decimals > 2:
            # "x 2.555": a qty with too many decimals, said so -- never read
            # as part of the name (review-4a L9).
            entry["error"] = "qty"
        out.append(entry)
    return out


_PASTE_REASONS = {
    "over_limit": f"Only the first {MAX_PASTE_LINES} lines are taken at a time: paste the rest separately.",
    "qty": f"The qty must be more than 0 and at most {MAX_QTY}, with at most 2 decimals.",
    "empty": "There is a qty but no part's name.",
    "short": "A part's name needs at least 2 letters.",
}


def check_paste(text: str, secrets_, name_words) -> dict:
    """{"lines": [{"line", "name", "qty"}] that may go on Annex A,
    "refused": [{"line", "reason"}]} -- a refused line by its number and
    the reason only, never its text (it may be what the scrub caught)."""
    ok, refused = [], []
    for entry in parse_paste(text):
        if entry.get("error"):
            refused.append({"line": entry["line"], "reason": _PASTE_REASONS[entry["error"]]})
            continue
        why = name_problem(entry["name"], secrets_, name_words)
        if why:
            refused.append({"line": entry["line"], "reason": why})
            continue
        ok.append({"line": entry["line"], "name": tidy_name(entry["name"]), "qty": entry["qty"]})
    return {"lines": ok, "refused": refused, "max_lines": MAX_PASTE_LINES}


# ------------------------------------------------------------ suggestions (P-S1)


def _sided(name: str, side: str | None) -> str:
    return f"{name} {'LH' if side == 'Left' else 'RH'}" if side in ("Left", "Right") else name


def generic_lines(family: str | None, side: str | None, body: str | None) -> list[dict]:
    out = []
    for name, qty in GENERIC.get(family or "", ()):
        if body == "hatch":
            name = _swap_word(name, _BOOT_LID, "tail gate")
        out.append({"name": _sided(name, side), "qty": float(qty), "condition": NECESSARY, "nett": True,
                    "source": "generic"})
    return out


def _learned_refs(db) -> set[str]:
    from app.reports.models import PastAnnexLine

    return {ref for (ref,) in db.query(PastAnnexLine.case_ref).distinct() if is_learned(ref)}


def _condition_of(conditions: list[str]) -> str:
    """Serviceable only when every past case wrote it so."""
    seen = {str(c or "").strip().lower() for c in conditions if c}
    return SERVICEABLE if seen == {"serviceable"} else NECESSARY


def suggestions(db, report, user, parts: list[dict]) -> dict:
    """The checklist's lines for each requested part ({"part",
    "other_part_name", "unsided"}), in order: {"parts": [{"lines": [{name,
    qty, condition, nett, source "past" | "generic", cases?, kit?}],
    "scope"}], "past": whether past cases were asked}. Never a price.

    kit (intake only): the line is one the past cases' kit will put on
    Annex A by itself when this person files the case (they see the price
    book, and so does the case's owner, and the same make has the line):
    the checklist shows it as coming anyway. On a filed case a line already
    on Annex A (any part's, any origin) is not offered again, nor one a car
    map part's row waiting for a person holds (prefill.car_map_holds: a
    row with no side of a part placed on one side holds that side's line,
    never the other side's -- review-sb3 N5; a row with a side, the line
    with no side too; a part with no side, never a sided panel's own line
    on a side -- review-sb4 L1, L2)."""
    from app.api.parts import _sees_price_book, price_book_for_case
    from app.parts.learn import case_ref
    from app.reports.taxonomy import body_class, body_type_for

    data = report.data if isinstance(report.data, dict) else {}
    vehicle = data.get("vehicle_info") or {}
    make, model = vehicle.get("make"), vehicle.get("model")
    body = body_class(body_type_for(make, model, vehicle.get("body_type")))
    past_ok = components.seeds_on_case(db, report.id, getattr(user, "id", None))
    exclude = {case_ref(report.id)}
    if past_ok and not _sees_price_book(user):
        # D3 widens the past wordings to staff; a line learned from a signed-
        # off Carlink case stays with the price book's own readers.
        exclude |= _learned_refs(db)
    intake = report.status == "intake"
    kit_ok = intake and past_ok and price_book_for_case(db, report, user)
    secrets_, name_words = guards(report, user)
    have, held = set(), set()
    if not intake:
        rows = [r for r in ((data.get("annex_a") or {}).get("items") or []) if isinstance(r, dict)]
        for row in rows:
            if not row.get("stale") and row.get("part_name"):
                have.add(line_key(row["part_name"]))
        # A car map part's row holds its line even while stale (its part
        # removed, the row waiting for Keep or Remove), as the sync's kit
        # does (prefill.car_map_holds): offered, ticked, it printed the line
        # twice once the part was back (review-sb2 N1).
        held = car_map_holds(rows)

    out = []
    for asked in parts:
        part = str(asked.get("part") or "").strip()
        lines: list[dict] = []
        scope = None
        panel_side = None
        if part and part != OTHER_PART:
            name = canonical_part(part) or part
            family, side = family_and_side(name)
            panel_side = side  # where the part is, confirmed or not: car_map_covers
            if asked.get("unsided"):
                side = None
                name = unsided_part(name) or name
            if past_ok:
                with restricted(exclude_refs=exclude):
                    found = suggest(db, make=make, model=model, damaged_parts=[name], existing_items=[],
                                    unsided=bool(asked.get("unsided")), body_type=vehicle.get("body_type"))
                group = next((g for g in found["groups"] if g["reason"] == "damaged"), None)
                if group:
                    scope = group.get("scope") or found.get("scope")
                    for ln in group["lines"]:
                        if ln.get("kind") != FITTING or name_problem(ln["name"], secrets_, name_words):
                            continue
                        lines.append({
                            "name": tidy_name(ln["name"]),
                            "qty": float(ln.get("qty") or 1),
                            "condition": _condition_of(ln.get("conditions") or []),
                            "nett": bool(ln.get("nett_majority")),
                            "source": "past",
                            "cases": int(ln.get("cases") or 0),
                            **({"kit": True} if kit_ok and scope != "all imported cases" else {}),
                        })
            seen = {normalise_item(ln["name"]) for ln in lines}
            for ln in generic_lines(family, side, body):
                if normalise_item(ln["name"]) not in seen:
                    seen.add(normalise_item(ln["name"]))
                    lines.append(ln)
        lines = [ln for ln in lines
                 if line_key(ln["name"]) not in have and not car_map_covers(ln["name"], held, panel_side)]
        lines = lines[:MAX_PER_PART]
        out.append({"lines": lines, "scope": scope if any(ln["source"] == "past" for ln in lines) else None})
    return {"parts": out, "past": bool(past_ok)}


# ------------------------------------------------------------ intake picks


def clean_picks(db, report, user, data: dict) -> int:
    """In place, on an intake save (autosave, finalize): each damage item's
    ticked fittings as they may be kept -- a name the scrub refuses goes, a
    repeat of one wording (and side) goes, at most MAX_PICKS, a
    component_key this save may not carry goes (components.allowed_keys).
    Returns how many picks went (logged as a count, never a name)."""
    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    if not any(it.get("fittings") for it in items):
        return 0
    secrets_, name_words = guards(report, user, data)
    keys = {p.get("component_key") for it in items for p in it.get("fittings") or [] if isinstance(p, dict)}
    allowed = components.allowed_keys(db, report.id, getattr(user, "id", None), keys - {None},
                                      report.data if isinstance(report.data, dict) else None)
    dropped = 0
    for item in items:
        picks = item.get("fittings") or []
        kept, seen = [], set()
        for pick in picks:
            if not isinstance(pick, dict) or name_problem(pick.get("name"), secrets_, name_words):
                dropped += 1
                continue
            key = line_key(pick["name"])
            if key in seen or len(kept) >= MAX_PICKS:
                dropped += 1
                continue
            seen.add(key)
            pick = {**pick, "name": tidy_name(pick["name"])}
            if pick.get("component_key") and pick["component_key"] not in allowed:
                pick["component_key"] = None
            kept.append(pick)
        if kept:
            item["fittings"] = kept
        else:
            item.pop("fittings", None)
    if dropped:
        logger.info("Fittings: %d ticked line(s) on case %s not kept (name refused, repeat or over the cap)",
                    dropped, report.id)
    return dropped


def take_picks(data: dict) -> list[tuple[str, list[dict]]]:
    """Takes every damage item's ticked fittings off it, in place: [(the
    item's source_part, its picks)] for add_pick_lines. A filed case never
    carries them (file_case_data takes any off too)."""
    taken = []
    for item in data.get("damage_summary") or []:
        if not isinstance(item, dict):
            continue
        picks = item.pop("fittings", None)
        if picks and item.get("part"):
            taken.append((item_source(item), [p for p in picks if isinstance(p, dict)]))
    return taken


# The ticks filing couldn't put on Annex A (review-4a L1): on the case until
# its next Annex A save, which the page shows them for.
NOT_ADDED = "fittings_not_added"
# set_part_lines' count of unticked kit lines ticked again (re-review 2,
# N2): the caller syncs, then calls it again (again=True).
RESTORING = "restoring"


def not_added(taken: list[tuple[str, list[dict]]]) -> list[dict]:
    """[{part, name, qty}] of take_picks' picks (names already scrubbed)."""
    out = []
    for source, picks in taken:
        for pick in picks:
            name = str(pick.get("name") or "").strip()
            if name and len(out) < MAX_PICKS * 4:
                try:
                    qty = float(pick.get("qty") or 1)
                except (TypeError, ValueError):
                    qty = 1.0
                out.append({"part": source, "name": name, "qty": qty})
    return out


# ------------------------------------------------------------ the used mark
# deploy.sh's guard against a rollback past 4A once people have used it
# (review-4a M4): the first save that stores 4A's own data writes this
# app_settings mark. deploy.sh refuses to go back to a release whose code
# doesn't name it (3D and older lose ticks, a line's kind, the unticked
# list: the runbook's "Rolling back from step 4A"); a release that names
# it goes on as before. NEVER rename or remove this line: every later
# release must name the mark too, or deploy.sh refuses to start it.
USED_MARK = "upgrade:4a-fittings-used"


def saves_4a_data(data: dict | None) -> bool:
    """Whether a case's data holds what only 4A writes and older code
    loses: a tick on a damage item, an Annex A line of kind "fitting", a
    kit line unticked (dismissed_lines), ticks filing couldn't place."""
    if not isinstance(data, dict):
        return False
    if any(isinstance(it, dict) and it.get("fittings") for it in data.get("damage_summary") or []):
        return True
    annex = data.get("annex_a")
    rows = annex.get("items") if isinstance(annex, dict) else None
    if any(isinstance(r, dict) and r.get("kind") == FITTING for r in rows or []):
        return True
    return bool(data.get(DISMISSED_LINES) or data.get(NOT_ADDED))


def mark_used() -> None:
    """Writes USED_MARK once, in a session of its own, AFTER the person's
    save is committed: it never fails or holds up that save. Already there
    (a read, no write lock): nothing. Two processes at once: insert-or-
    ignore, one row. A failure (the database busy past busy_timeout, ...)
    is logged; the next save with 4A data tries again."""
    try:
        db = SessionLocal()
        try:
            if db.get(AppSetting, USED_MARK) is not None:
                return
            now = datetime.now(timezone.utc)
            db.execute(sqlite_insert(AppSetting)
                       .values(key=USED_MARK, value=now.isoformat(timespec="seconds"), updated_at=now)
                       .on_conflict_do_nothing(index_elements=["key"]))
            db.commit()
            logger.info("Step 4A in use: %s written (deploy.sh now refuses a rollback past 4A)", USED_MARK)
        finally:
            db.close()
    except Exception:
        logger.exception("Couldn't write %s; the save went on, the next one with a fitting tries again",
                         USED_MARK)


def _is_priced(row: dict) -> bool:
    return float(row.get("workshop_est") or 0) > 0


def fitting_row(name: str, *, qty: float, condition: str, nett: bool, source_part: str | None,
                component_key: str | None = None) -> dict:
    """A small fitting's Annex A line: a person's (origin "typed", so a
    re-sync keeps it), unpriced, S/Nett at no discount or a list item at
    the firm's discount -- as 3B's add-component line."""
    return {
        "part_name": name,
        "condition": condition if condition in CONDITIONS else NECESSARY,
        "action": "",
        "qty": float(qty),
        "qty_text": None,
        "workshop_est": 0.0,
        "discount_pct": 0.0 if nett else DEFAULT_DISCOUNT,
        "adjusted_cost": 0.0,
        "is_net_item": bool(nett),
        "origin": "typed",
        "source_part": source_part,
        "stale": False,
        "main": False,
        "kind": FITTING,
        **({"component_key": component_key} if component_key else {}),
    }


def _apply(row: dict, *, qty: float, condition: str, nett: bool, component_key: str | None) -> bool:
    """A pick's values on a line already there (in place): kind, condition,
    S/Nett; the qty only while the line is unpriced (W/shop Est. is the
    line's total: a new qty under an old total would misprice it). A line
    the machine may rebuild becomes the person's once a value changes.
    True when anything changed."""
    before = dict(row)
    row["kind"] = FITTING
    row["condition"] = condition if condition in CONDITIONS else NECESSARY
    if bool(row.get("is_net_item")) != bool(nett):
        row["is_net_item"] = bool(nett)
        row["discount_pct"] = 0.0 if nett else DEFAULT_DISCOUNT
    if not _is_priced(row):
        row["qty"] = float(qty)
        row["qty_text"] = None if float(before.get("qty") or 1) != float(qty) else row.get("qty_text")
    if component_key:
        row["component_key"] = component_key
    changed = row != before
    if changed and row.get("origin") in ("detection", "history") and not _is_priced(row) and not row.get("catalogue_ref"):
        row["origin"] = "typed"
    return changed


def _unchanged(row: dict, *, qty: float, condition: str, nett: bool, component_key: str | None) -> bool:
    """Whether a pick's values are the line's already (a priced line's qty
    is never the checklist's to change, so it isn't compared)."""
    return (str(row.get("condition") or "") == (condition if condition in CONDITIONS else NECESSARY)
            and bool(row.get("is_net_item")) == bool(nett)
            and (_is_priced(row) or float(row.get("qty") or 1) == float(qty))
            and (not component_key or row.get("component_key") == component_key))


def _insert(items: list[dict], row: dict) -> None:
    """A new line in its section: a list item after the last list item, a
    S/Nett item at the end (the order the sync writes, List then S/Nett)."""
    if row.get("is_net_item"):
        items.append(row)
        return
    last = max((i for i, r in enumerate(items) if not r.get("is_net_item")), default=-1)
    items.insert(last + 1, row)


def _under(row: dict, parent_key: str | None) -> bool:
    return bool(row.get("source_part")) and not row.get("stale") and _part_key(row["source_part"]) == parent_key


def add_pick_lines(data: dict, taken: list[tuple[str, list[dict]]]) -> dict:
    """After filing's sync (file_case_data): each ticked fitting on Annex A
    under its part. A line of that wording already under the part (the
    past cases' kit) takes the pick's values (_apply) instead of a second
    line. Renumbered, the totals worked out again."""
    if not taken:
        return data
    data = dict(data)
    items = [dict(r) for r in ((data.get("annex_a") or {}).get("items") or []) if isinstance(r, dict)]
    for source, picks in taken:
        parent = _part_key(source)
        for pick in picks:
            name = str(pick.get("name") or "").strip()
            if not name:
                continue
            values = {"qty": float(pick.get("qty") or 1), "condition": pick.get("condition") or NECESSARY,
                      "nett": bool(pick.get("nett", True)), "component_key": pick.get("component_key")}
            same = next((r for r in items if _under(r, parent) and not r.get("main")
                         and line_key(r.get("part_name") or "") == line_key(name)), None)
            if same is not None:
                _apply(same, **values)
            else:
                _insert(items, fitting_row(name, source_part=source, **values))
    for i, row in enumerate(items, start=1):
        row["item_no"] = f"{i}.0"
    data["annex_a"] = {**(data.get("annex_a") or {}), "items": items}
    return synthesize_annexes_for_report(data, scaffold_annex_a=False)


# ------------------------------------------------------------ a filed case's part


def managed(row: dict, parent_key: str | None) -> bool:
    """A line the part's checklist shows ticked: under the part (not
    stale) and a fitting (prefill.is_fitting_row: kind "fitting", a 3B
    fitting line, or the firm's fitting condition on a past-case kit line
    -- never the part's own main line)."""
    return _under(row, parent_key) and is_fitting_row(row)


def _same_text(a: str | None, b: str | None) -> bool:
    """The page's own test of a line's part (lib/fittings.ts samePart):
    the same text but for letter case and spaces -- no aliases."""
    ka, kb = (" ".join(str(v or "").lower().split()) for v in (a, b))
    return bool(ka) and ka == kb


class Refused(Exception):
    def __init__(self, message: str, code: str, line: int | None = None):
        super().__init__(message)
        self.message, self.code, self.line = message, code, line


def set_part_lines(data: dict, item_index: int, lines: list[dict], secrets_, name_words, *,
                   again: bool = False) -> tuple[dict, dict]:
    """The fittings under damage item `item_index` of a filed case as the
    checklist sends them -- the whole list (ticked lines): a line it names
    (by line_id, else by wording and side) takes its values (_apply), a
    new one is added as the person's (fitting_row), a fitting line of the
    part it leaves out goes. Returns (data with the new Annex A lines, not
    yet synced; counts {"added", "changed", "removed"}). Refused: a name
    the scrub refuses (bad_name, with the line's place), two lines of one
    wording (duplicate), more than MAX_PICKS (too_many).

    A kit line this part's checklist unticked and now ticks again isn't
    added as the person's unpriced line (re-review 2, N2): its untick is
    forgotten, counts[RESTORING] says how many, and the caller's sync
    brings the kit's line back -- priced from the book where the person
    may see it. `again`: the pass after that sync, with the same lines --
    their values on the lines it brought back, the person's line only for
    one it didn't (exactly one line either way), nothing removed."""
    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    item = items[item_index]
    parent_key = item_key(item)
    source = item_source(item)
    if len(lines) > MAX_PICKS:
        raise Refused(f"At most {MAX_PICKS} fittings under one part.", "too_many")
    seen = set()
    for n, line in enumerate(lines, start=1):
        key = line_key(tidy_name(line["name"]))
        if key in seen:
            raise Refused("The same fitting is ticked twice under this part.", "duplicate", n)
        seen.add(key)

    rows = [dict(r) for r in ((data.get("annex_a") or {}).get("items") or []) if isinstance(r, dict)]
    mine = [r for r in rows if managed(r, parent_key)]
    by_id = {r.get("line_id"): r for r in mine if r.get("line_id")}
    used: set[int] = set()
    counts = {"added": 0, "changed": 0, "removed": 0}
    unticked = set(dismissed_lines_of(data))
    restoring = 0
    for n, line in enumerate(lines, start=1):
        name = tidy_name(line["name"])
        values = {"qty": float(line.get("qty") or 1), "condition": line.get("condition") or NECESSARY,
                  "nett": bool(line.get("nett", True)), "component_key": line.get("component_key")}
        row = by_id.get(line.get("line_id")) if line.get("line_id") else None
        if row is None or id(row) in used:
            row = next((r for r in mine if id(r) not in used and line_key(r.get("part_name") or "") == line_key(name)), None)
        if row is None:
            # A line of the part's own kit that isn't a fitting by its
            # condition yet ("Rear bumper clips" with no condition) is the
            # same line, not a second one.
            row = next((r for r in rows if id(r) not in used and _under(r, parent_key) and not r.get("main")
                        and line_key(r.get("part_name") or "") == line_key(name)), None)
        # Only what a person typed or pasted is scrubbed (review-4a M2): a
        # line already on Annex A under the part, sent back as it stands --
        # a past kit's "Rear bumper clip 90467" -- never blocks the part.
        if row is None or tidy_name(row.get("part_name") or "") != name:
            why = name_problem(line.get("name"), secrets_, name_words)
            if why:
                raise Refused(why, "bad_name", n)
        if row is not None:
            used.add(id(row))
            # Ticked under this part, it shows under it from now on: a line
            # under an older name of the part ("Tail Gate" before "Boot Lid")
            # the page didn't show (re-review R2).
            if not _same_text(row.get("source_part"), source):
                row["source_part"] = source
            # A line the checklist showed ticked and sends back as it was
            # (a past kit's) is left alone: no kind, no new origin -- the
            # machine still rebuilds it (review-4a L10).
            if managed(row, parent_key) and _unchanged(row, **values):
                continue
            if _apply(row, **values):
                counts["changed"] += 1
            continue
        if not again and (parent_key, *line_key(name)) in unticked:
            counts["added"] += 1
            restoring += 1
            continue
        new = fitting_row(name, source_part=source, **values)
        used.add(id(new))
        _insert(rows, new)
        counts["added"] += 1
    kept, gone = [], []
    for r in rows:
        # Only a line the page showed under this part goes (re-review R2): one
        # under another name of it ("Tail Gate", an alias of "Boot Lid") was
        # never on the checklist, so leaving it out unticks nothing.
        if not again and managed(r, parent_key) and id(r) not in used and _same_text(r.get("source_part"), source):
            counts["removed"] += 1
            gone.append((parent_key, *line_key(r.get("part_name") or "")))
            continue
        kept.append(r)
    data = dict(data)
    data["annex_a"] = {**(data.get("annex_a") or {}), "items": kept}
    # An unticked line stays off (review-4a M1): a past kit's line would
    # come straight back with the sync. Ticked again, it is wanted again.
    ticked = {(parent_key, *line_key(tidy_name(line["name"]))) for line in lines}
    after = [e for e in dismissed_lines_of(data) if e not in ticked and e not in gone]
    after += [e for e in dict.fromkeys(gone) if e not in ticked]
    if after or DISMISSED_LINES in data:
        data[DISMISSED_LINES] = [list(e) for e in after[-MAX_DISMISSED:]]
    if not again:
        counts[RESTORING] = restoring
    return data, counts
