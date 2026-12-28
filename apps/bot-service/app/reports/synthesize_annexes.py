"""Annex scaffolding and arithmetic for a case.

Builds only what follows from recorded facts:
  - Annex A: when it has no rows yet, one UNPRICED row per damaged part
    (the firm's wording for it, and its condition in the firm's words --
    taxonomy.firm_part_name / annex_condition) for the surveyor to
    price from the workshop's quotation (app/parts/prefill.py then prices
    what past cases can). Rows with an estimate get their adjusted cost
    worked out from estimate x (1 - discount): the estimate is the LINE
    TOTAL as quoted (10 clips, est 50, adjusted 40), as in the firm's own
    sheets -- until 2026-11-01 it was multiplied by qty here and in
    PUT /annex-a, so 10 clips at "50" came to 400.
  - Annex B: exactly as recorded -- no labour lines are proposed, and the
    adjusted cost stays as typed.
  - Annex C: totals summed from the Annex A/B rows. No GST: the firm's
    letter has none (gst_amount / total_with_gst are left None).
The liability (BOLA) assessment, the sign-off and the insurance details are
never touched.

Until 2026-10-21 this "synthesized" complete priced dossiers: a real
case's annexes whenever its plate appeared, keyword-priced
parts with OEM-001 style part numbers for everything else, standard towing /
tuff-coat / LTA-reseal labour lines on every case, an 85% lump sum, a BOLA
liability finding, a reviewer name, and it overwrote the recorded estimated
and approved repair costs. All of that read as findings nobody had made.
"""
import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List

from app.reports.annex_lines import ensure_line_ids

DEFAULT_DISCOUNT = 0.20  # the firm's standard trade discount on parts
# Condition "Repair": the firm's "repair it, don't renew it". The part's
# line stays (the workshop priced it) and is disallowed at 100% -- the three
# such lines in the imported reports all carry 100%.
REPAIR_CONDITION = "Repair"
REPAIR_DISCOUNT = 1.0

_CENT = Decimal("0.01")
# A discount is worked to the millionth, as the case page does
# (dashboard lib/annexRows.ts annexAdjustedCost): every rate it offers has 2.
_MILLIONTH = Decimal("0.000001")
# Beyond this a figure keeps float rounding: Decimal's 28 digits would not
# hold it to the cent (no real estimate comes near).
_DECIMAL_LIMIT = 1e13


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _decimal(value) -> Decimal | None:
    """value as its own decimal text ("1.005", not the float 1.00499...),
    None when it isn't a finite number."""
    try:
        x = float(value or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return Decimal(repr(x))


def cents(value) -> float:
    """A money figure to the cent, half a cent up, worked from its decimal
    text as a person or Excel works it: 33.333 -> 33.33, 1.005 -> 1.01
    (round() gives 1.0: the float 1.005 is 1.00499...). 0 for nothing or
    something that isn't a number (QA-G4-2: a W/shop Est. typed with three
    decimals was stored and summed as typed, while the PDF printed it to
    the cent). A whole number comes back as it is, as round() gave it."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    d = _decimal(value)
    if d is None:
        return 0.0
    if abs(d) >= _DECIMAL_LIMIT:
        return round(float(d), 2)
    return float(d.quantize(_CENT, rounding=ROUND_HALF_UP))


def adjusted_cost(workshop_est, discount_pct, is_net_item: bool = False) -> float:
    """The one place the Annex A line arithmetic lives: est x (1 - disc),
    no qty, discount 0 on a S/Nett item. 0 for an unpriced row. The
    estimate to the cent first (as printed), then the product to the cent,
    half a cent up, in decimals (QA-G4-5: float round() made 128.70 at 15%
    109.39, not 109.40)."""
    est = cents(workshop_est)
    if not est:
        return 0.0
    discount = Decimal(0) if is_net_item else (_decimal(discount_pct) or Decimal(0))
    try:
        keep = 1 - discount.quantize(_MILLIONTH, rounding=ROUND_HALF_UP)
        if abs(est) < _DECIMAL_LIMIT:
            return float((Decimal(repr(float(est))) * keep).quantize(_CENT, rounding=ROUND_HALF_UP))
    except InvalidOperation:
        # A discount too far out for Decimal's 28 digits: no real one is.
        pass
    return round(float(est) * (1.0 - float(discount)), 2)


def labour_lines(items) -> List[Dict[str, Any]]:
    """Annex B's lines as a save keeps them (PUT /reports/{id}/annex-b, and
    POST / PUT /reports when they carry annex_b): the job's words with their
    spaces tidied, a line with none dropped -- the PDF never prints one, so
    it never counts in a total (review of #164, L1) -- the rest numbered
    1.0, 2.0, ... in order, and each figure to the cent, half a cent up."""
    kept: List[Dict[str, Any]] = []
    for item in items:
        row = dict(item)
        row["description"] = " ".join(str(row.get("description") or "").split())
        if not row["description"]:
            continue
        row["item_no"] = f"{len(kept) + 1}.0"
        row["workshop_est"] = cents(row.get("workshop_est"))
        row["adjusted_cost"] = cents(row.get("adjusted_cost"))
        kept.append(row)
    return kept


def _annex_a_rows(data: Dict[str, Any], scaffold: bool = True) -> List[Dict[str, Any]]:
    items = [dict(it) for it in ((data.get("annex_a") or {}).get("items") or [])]
    if items or not scaffold:
        return items
    # Here: prefill imports this module.
    from app.parts.prefill import item_key, item_row_name, item_source, side_unconfirmed
    from app.reports.taxonomy import annex_condition

    # A part the surveyor dismissed (DELETE /damage-items) gets no row back,
    # even when the table is otherwise empty. Keyed as prefill keys them: a
    # named "Other / Not Listed" part by its name ("Other / Not Listed: Rear
    # air vent" read as a part name is the Rear Bumper).
    dismissed = {item_key({"part": p}) for p in (data.get("dismissed_parts") or []) if p}
    damage = [it for it in (data.get("damage_summary") or []) if it.get("part")]
    if not damage:
        damage = [{"part": p} for p in (data.get("damaged_parts") or []) if p]
    damage = [it for it in damage if item_key(it) not in dismissed]
    vehicle = data.get("vehicle_info") or {}
    # The firm's words, as prefill.sync_annex_a writes them: the floor
    # wording, not the canonical name (no database here for past wording),
    # without LH / RH while an inferred side is unconfirmed, and a named
    # unlisted part by its name; the condition in the firm's words, the
    # remarks, "Repair" disallowed.
    return [
        {
            "item_no": f"{i}.0",
            "part_name": item_row_name(it, vehicle, unsided=side_unconfirmed(it)),
            "condition": annex_condition(it),
            "action": (it.get("remarks") or "").strip(),
            "qty": 1.0,
            "qty_text": None,
            "workshop_est": 0.0,
            "discount_pct": REPAIR_DISCOUNT if annex_condition(it) == REPAIR_CONDITION else DEFAULT_DISCOUNT,
            "adjusted_cost": 0.0,
            "is_net_item": False,
            "oem_part_number": it.get("oem_part_number"),
            "suggested_from": None,
            "usual_unit_price": None,
            "prefilled": False,
            # So a later sync (prefill.sync_annex_a) knows the row is the
            # machine's and which damaged part it stands for.
            "origin": "detection",
            "source_part": item_source(it),
            "stale": False,
            "main": True,  # the part's own row (schema.AnnexAPartItem.main)
        }
        for i, it in enumerate(damage, start=1)
    ]


def synthesize_annexes_for_report(data: Dict[str, Any], *, scaffold_annex_a: bool = True) -> Dict[str, Any]:
    """scaffold_annex_a=False: the caller (prefill.sync_annex_a) has already
    decided the rows, so an empty table stays empty."""
    data = dict(data)

    items_a = _annex_a_rows(data, scaffold=scaffold_annex_a)
    for row in items_a:
        # Money is kept to the cent (QA-G4-2), so the totals here, the case
        # page and the PDF all add up the figures as printed.
        if _is_number(row.get("workshop_est")):
            row["workshop_est"] = cents(row["workshop_est"])
        # Always from the estimate, so a row saved under the old qty rule
        # comes right the next time its case is touched.
        row["adjusted_cost"] = adjusted_cost(row.get("workshop_est"), row.get("discount_pct"), bool(row.get("is_net_item")))
    # Every line its own id from its first write (Stage 1 review H2): what
    # a save matches the lines a page sends back by.
    ensure_line_ids(items_a)
    total_est_a = cents(sum(float(cents(r.get("workshop_est"))) for r in items_a))
    total_adj_a = cents(sum(float(cents(r.get("adjusted_cost"))) for r in items_a))
    data["annex_a"] = {"items": items_a, "total_workshop_est": total_est_a, "total_adjusted_cost": total_adj_a}

    items_b = [dict(it) for it in ((data.get("annex_b") or {}).get("items") or [])]
    for row in items_b:
        for key in ("workshop_est", "adjusted_cost"):
            if _is_number(row.get(key)):
                row[key] = cents(row[key])
    total_est_b = cents(sum(float(cents(r.get("workshop_est"))) for r in items_b))
    total_adj_b = cents(sum(float(cents(r.get("adjusted_cost"))) for r in items_b))
    data["annex_b"] = {"items": items_b, "total_workshop_est": total_est_b, "total_adjusted_cost": total_adj_b}

    annex_c = dict(data.get("annex_c") or {})
    annex_c["workshop_total"] = cents(total_est_a + total_est_b)
    annex_c["adjusted_total"] = cents(total_adj_a + total_adj_b)
    # The lump sum as typed, to the cent like every other figure.
    if _is_number(annex_c.get("agreed_lump_sum")):
        annex_c["agreed_lump_sum"] = cents(annex_c["agreed_lump_sum"])
    # Never computed again: a case signed off with GST figures loses them
    # the next time its annexes are touched, as the letter never prints them.
    annex_c["gst_amount"] = None
    annex_c["total_with_gst"] = None
    data["annex_c"] = annex_c
    return data


def convert_per_unit_estimates(db) -> int:
    """One-off start-up step (db.init_db, "annex_a_line_totals_v1").

    Until 2026-11-04 the Annex A editor asked for the estimate PER UNIT and
    worked the adjusted cost out as qty x est x (1 - disc). The firm's
    W/shop Est is the line total (10 clips, 50, adjusted 40), which is what
    the save and the report use now. A row with qty > 1 that a person typed
    the old way keeps its adjusted cost by becoming est x qty; qty-1 rows
    and prefilled rows need no change. Returns how many rows changed; the
    caller commits.
    """
    from app.reports.models import Report

    changed = 0
    for r in db.query(Report).all():
        data = dict(r.data or {})
        items = [dict(it) for it in ((data.get("annex_a") or {}).get("items") or [])]
        touched = False
        for row in items:
            qty = float(row.get("qty") or 1.0)
            est = float(row.get("workshop_est") or 0.0)
            if qty > 1 and est > 0 and not row.get("prefilled"):
                row["workshop_est"] = round(est * qty, 2)
                touched = True
                changed += 1
        if touched:
            data["annex_a"] = {"items": items}
            r.data = synthesize_annexes_for_report(data)
            r.pdf_path = None  # rendered again on the next download
    return changed
