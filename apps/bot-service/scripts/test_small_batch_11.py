"""Small fixes batch 11 -- offline: TestClient, a scratch database and
storage, no AI call, no Chromium (the PDF render is a stand-in that keeps
the HTML), no Telegram.

c3. A parking sensor at the FRONT prints "Front parking sensor". The AI
names it only "Parking Sensor" (from the front too), and the firm's word
for that is "Reverse sensor". Behind settings.annex_sensor_end (off by
default; prefill.sensor_end), Annex A only -- the damage item, detection
and the price book's families are as before:

  1. a past line's end by its wording (prefill.sensor_line_end): a front
     word ("front", "frt", "fr", "fore") anywhere and no rear word, or the
     other way round; both or neither: no one end (review L1, R2-L2:
     "Parking sensor (front)" and "Front bumper parking sensor" are
     front); a sub-part naming no end ("Parking sensor bracket") is kept
     for both ends, the plain sensor naming none for the rear; the
     families (history.family_of) and the sorter's note hints are master's
     (M1); long near-misses in well under a second;
  2. the switch off: Annex A exactly as before -- a plain Parking Sensor on
     a front case still gets its model's "Front parking sensor" at its
     past price (review H1);
  3. the switch on, the end from the case's other listed parts: front
     only -> "Front parking sensor" at the front lines' price (the make's
     when the model has none; unpriced when no case has one); rear only ->
     "Reverse sensor" without the front line; both ends, or none -> as
     before; doors and dismissed parts don't count;
  4. the tie-breaker when the parts don't say: a point of impact a person
     ticked, naming one end; an AI guess, an N/A or both ends don't count;
  5. a case synced before (review H2, the review's own setup; switch off
     and on): its kept "Front parking sensor" -- priced, or unpriced and
     rebuilt -- stays the one sensor row, never a "Reverse sensor" beside
     it, also when the case shows no end; when the case's parts are at
     the rear (the bumper corrected), the kept front row is flagged stale
     -- Keep or Remove, "check" in the review -- and "Reverse sensor" is
     offered (review R2-L1; a person's "Reverse sensor" on a front case
     the same way); renamed to the car map's Front Parking Sensor (names
     on), the old row moves under it -- one row, not two (review L2); past
     front cases' "Parking sensor bracket" and odd front wordings price a
     front case, never a rear one (review R2-L2); a model whose past
     cases kept only a sub-part for the case's end (a rear kit's bracket
     on a front case) never prints the sub-part alone: the sensor's own
     row -- the make's front line, else unpriced -- with it, on every
     sync (review R3-M1); a kept row of the sensor's that is no sub-part
     ("Parking sensor", a person's "PDC sensor") stands for it, and a
     sensor row a person unticked stays out (review R4-L1); work on the
     sensor ("Parking sensor calibration", "Paint parking sensor") never
     does (review R5-L1);
  6. the PDF and the Excel copy print the Annex A wording; the damage item
     and the chat summary keep "Parking Sensor".

c9. "Reported to police" is Yes / No / Not known, Not known the default.
reported_to_police stays the bool it always was, meaning Yes (false is Not
known); a person's No is false plus said_no: true, code only (review M2):

  7. schema.police_answer / police_answer_of / police_fields and
     PoliceReportDetails read old and new values tolerantly; said_no is in
     a dump only for a No; code from before it (a rollback) reads a No as
     Not known, never Yes;
  8. the AI is asked exactly as before (no said_no in any schema it sees;
     reported_to_police a plain boolean, default false);
  9. the API: POST, PUT and GET /reports and the case list; a save of the
     station alone keeps a No; old cases read as before and an answer
     other than No stores no said_no;
 10. the Review step: No is a person's answer ("you"), Not known blank;
     the accuracy counts never take a No as an AI field filled (review
     L3); the chat's light corrections never turn a person's No into the
     AI's Yes;
 11. the PDF, the Excel copy and the chat summary are the same for all
     three (none of them prints it, as before).

R5-L1 (the corrections cap note) is test_telegram_redraft_photos.py
section 33; the plural "parties'" is test_redraft_keeps_vehicle.py
section 3; item 6 (the family rules in one pass) is
test_family_rules_linear.py.

c1 (documented, not changed):

 12. the README's "Known limits" names it, and the code still does what it
     says: a bumper on Replace with its absorber on Repair -- filed
     together, the absorber charged on the bumper kit's line at 72.00; its
     own row priced first, 0.00.

    python scripts/test_small_batch_11.py

Makes, models, references, plates and names are made up.
"""
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="small-batch-11-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ.setdefault("GEMINI_API_KEY", "fake")

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import app.api.main as main_api  # noqa: E402
from app.ai.extraction import _response_schema  # noqa: E402
from app.api.main import app  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import flow  # noqa: E402
from app.intake import sorter_hints, telegram_bridge  # noqa: E402
from app.parts import prefill  # noqa: E402
from app.parts.history import family_of, normalise_item  # noqa: E402
from app.rendering import renderer, xlsx_export  # noqa: E402
from app.reports import accuracy, review  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import PastAnnexLine, Report  # noqa: E402
from app.reports.schema import (  # noqa: E402
    POLICE_NO,
    POLICE_NOT_KNOWN,
    POLICE_YES,
    PoliceReportDetails,
    SecurityIncidentDraft,
    police_answer,
    police_answer_of,
    police_fields,
)
from auth_helpers import sign_in  # noqa: E402

FAILS: list[str] = []
MAKE, OTHER_MAKE = "Zentoro", "Solano"
SENSA, FRONTA, FRONTB, FRONTC, TARSA, PLAIN = "Sensa", "Fronta", "Frontb", "Frontc", "Tarsa", "Plano"
BRACKA, ODDA = "Bracka", "Odda"
KESTRA, KREAR, KFRONT = "Kestra", "Krear", "Kfront"
VEXOR, VREAR, VPLAIN, WYVRA, WCLIP = "Vexor", "Vrear", "Vplain", "Wyvra", "Wclip"
FB, RB, PS = "Front Bumper", "Rear Bumper", "Parking Sensor"
IMPACT = "vehicle_info.point_of_impact"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def switch(value: str):
    return mock.patch.object(settings, "annex_sensor_end", value)


# ---- c3 -------------------------------------------------------------------------

def add_book(model: str, lines: tuple, refs: tuple, make: str = MAKE) -> None:
    db = SessionLocal()
    try:
        for ref in refs:
            for itm, cond, qty, est in lines:
                db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=make, model=model,
                                     make_model_raw=f"{make} {model}", item=itm, item_key=normalise_item(itm),
                                     family=family_of(itm), condition=cond, qty=qty, section="list",
                                     workshop_est=est * qty, adjusted_cost=round(est * qty * 0.8, 2),
                                     origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def item(part: str, condition: str = "Cracked", remarks: str = "") -> dict:
    return {"part": part, "condition": condition, "condition_tokens": [condition], "human_verified": True,
            **({"remarks": remarks} if remarks else {})}


def sync(model: str, parts: list, rows: list | None = None, extra: dict | None = None, make: str = MAKE) -> list[dict]:
    """Annex A as the case page syncs it (every sync: a damage edit, Fill
    prices, filing, fittings), from `rows` already on the case."""
    data = {"vehicle_info": {"make": make, "model": model},
            "damage_summary": [item(p) if isinstance(p, str) else dict(p) for p in parts],
            "annex_a": {"items": [dict(r) for r in rows or []]}}
    for key, value in (extra or {}).items():
        data[key] = {**data[key], **value} if isinstance(data.get(key), dict) else value
    db = SessionLocal()
    try:
        out = prefill.sync_annex_a(db, data, price_book=True)
    finally:
        db.close()
    return [dict(r) for r in out["annex_a"]["items"]]


def lines(rows: list[dict]) -> list[tuple]:
    """(wording, part, estimate) of each live row, in order."""
    return [(r["part_name"], r.get("source_part"), float(r.get("workshop_est") or 0)) for r in rows
            if not r.get("stale")]


def both(model: str, parts: list, rows: list | None = None, extra: dict | None = None, make: str = MAKE):
    """lines() with the switch off, then on."""
    with switch("off"):
        off = lines(sync(model, parts, rows, extra, make))
    with switch("on"):
        on = lines(sync(model, parts, rows, extra, make))
    return off, on


def timed(fn, *args) -> tuple[object, float]:
    started = time.perf_counter()
    out = fn(*args)
    return out, time.perf_counter() - started


def check_sensor_lines() -> None:
    print("1. a past line's end by its wording; families and sorter hints as before")
    for wording in ("Front parking sensor", "FRONT PARKING SENSOR", "Frt parking sensor", "Fr parking sensor",
                    "Fr. parking sensor", "Front-parking sensor", "Fore parking sensor", "  Front parking sensor (centre)",
                    "Front parking sensor bracket", "front   parking  sensors"):
        check(prefill.front_sensor_line(wording), f"{wording!r}: a front sensor line")
    # Odd front wordings (review R2-L2): front, not rear.
    for wording in ("Parking sensor (front)", "Parking sensor front", "Front bumper parking sensor",
                    "Parking sensor - FR", "Parking sensor bracket (frt)"):
        check(prefill.sensor_line_end(wording) == "front", f"{wording!r}: front (review R2-L2)",
              prefill.sensor_line_end(wording))
    for wording in ("Reverse sensor", "Parking sensor", "Rear parking sensor", "Front & rear parking sensors",
                    "Rear & front parking sensors", "RR/FR parking sensor", "Front parking sensor & rear parking sensor",
                    "Front parking sensor (rr)", "Frontier parking sensor", "Infra parking sensor",
                    "Parking sensor bracket", "", None):
        check(not prefill.front_sensor_line(wording), f"{wording!r}: not a front sensor line (no one end, or rear)")
    for wording, end in (("Front parking sensor", "front"), ("Reverse sensor", "rear"), ("Rear parking sensor", "rear"),
                         ("Parking sensor (rear)", "rear"), ("Reversing sensor bracket", "rear"),
                         ("Parking sensor holder", None), ("Parking sensor bracket", None),
                         ("Rear & front parking sensors", None), ("Parking sensor", None), ("", None), (None, None)):
        check(prefill.sensor_line_end(wording) == end, f"sensor_line_end({wording!r}): {end}",
              prefill.sensor_line_end(wording))
    # Which past sensor lines price a sensor at each end (keep_line): a
    # sub-part naming no end for both (review R2-L2), the sensor itself
    # naming none for the rear, as every sensor printed before c3.
    front_keeps, rear_keeps = prefill._sensor_lines("front"), prefill._sensor_lines("rear")
    for wording, front, rear in (
        ("Front parking sensor", True, False), ("Parking sensor (front)", True, False),
        ("Reverse sensor", False, True), ("Rear parking sensor", False, True),
        ("Parking sensor bracket", True, True), ("Parking sensor holder", True, True),
        ("Parking sensor clips", True, True), ("Parking sensor wiring harness", True, True),
        ("Front parking sensor bracket", True, False), ("Reverse sensor bracket", False, True),
        ("Parking sensor", False, True), ("Parking sensors", False, True),
        ("Front & rear parking sensors", False, True),
        ("Front bumper", True, True), ("Rear bumper", True, True), ("Front bumper parking sensor", True, True),
    ):
        got = (front_keeps(wording), rear_keeps(wording))
        check(got == (front, rear), f"{wording!r}: kept for a front sensor {front}, a rear one {rear}", got)
    for wording, family in (("Front parking sensor", "Parking Sensor"), ("Reverse sensor", "Parking Sensor"),
                            ("Front & rear parking sensors", "Parking Sensor"),
                            ("Front bumper parking sensor", "Front Bumper")):
        check(family_of(wording) == family, f"family_of({wording!r}): {family}, as before (no family split)",
              family_of(wording))
    # The sorter's hints from a note (review M1): what master gave.
    for note, area, want in (
        ("Front parking sensor pushed in", None, [("Parking Sensor", "Parking Sensor")]),
        ("Front parking sensor pushed in", "front_left", [("Parking Sensor", "Parking Sensor")]),
        ("Fr parking sensor missing", "", [("Parking Sensor", "Parking Sensor")]),
        ("Front bumper cracked, front parking sensor pushed in", "left",
         [("Front Bumper", "Front Bumper"), ("Parking Sensor", "Parking Sensor")]),
        ("Reverse sensor hanging", "rear", [("Parking Sensor", "Parking Sensor")]),
    ):
        got = sorter_hints.note_parts(note, area)
        check(got == want, f"sorter hint for {note!r} ({area!r}): {want}, as before", got)
    for words in ("front " * 60_000 + "parking", "front" + "-" * 200_000 + "parking sensr",
                  "fr." * 60_000 + " parking", " " * 200_000 + "fore parking sensr",
                  "front parking sensor" + " sensor" * 40_000 + " rearx"):
        _, took = timed(prefill.front_sensor_line, words)
        check(took < 1.0, f"{len(words):,} characters ({words[:10]!r}...): read in under a second", f"{took:.3f}s")
    found, took = timed(prefill.front_sensor_line, "front parking sensor" + " sensor" * 40_000 + " rear")
    check(found is False and took < 1.0, "...and a rear word at the very end still counts", (found, f"{took:.3f}s"))
    # The new word searches (review R2-L2): long near-misses, linear.
    for words in ("parking " * 60_000 + "sensr", "parking" + " " * 200_000 + "sensr", "brac" * 60_000,
                  "parking sensor " + "bracke " * 40_000 + "x", "fronts " * 60_000 + "rearx",
                  "parking sensor" + "-" * 200_000 + "front"):
        took = max(timed(fn, words)[1] for fn in (prefill.sensor_line_end, prefill._sensor_line, front_keeps, rear_keeps))
        check(took < 1.0, f"{len(words):,} characters ({words[:10]!r}...): every sensor rule in under a second",
              f"{took:.3f}s")


BOOK_A = (("Front bumper", "Torn", 1, 420.0), ("Rear bumper", "Torn", 1, 400.0),
          ("Front parking sensor", "Cracked", 1, 240.0), ("Reverse sensor", "Cut/faulty", 1, 250.0))
BOOK_FRONT = (("Front bumper", "Torn", 1, 420.0), ("Front parking sensor", "Cracked", 1, 240.0))


def books() -> None:
    add_book(FRONTA, BOOK_A, ("CL 98101", "CL 98102"))
    add_book(SENSA, (("Rear bumper", "Torn", 1, 400.0), ("Reverse sensor", "Cut/faulty", 1, 250.0)),
             ("CL 98201", "CL 98202"))
    add_book(FRONTB, BOOK_FRONT, ("CL 98111", "CL 98112"))  # the review's H2 model: front lines only
    add_book(FRONTC, BOOK_FRONT, ("CL 98121",))  # one past case: unpriced lines
    add_book(PLAIN, (("Front bumper", "Torn", 1, 420.0), ("Rear bumper", "Torn", 1, 400.0)),
             ("CL 98131", "CL 98132"), make=OTHER_MAKE)  # a make no case had a sensor for


def check_switch_off() -> None:
    print("2. the switch off: Annex A as before")
    check(settings.annex_sensor_end == "off", "the default is off")
    with switch("off"):
        got = lines(sync(FRONTB, [FB, PS]))
        check(got == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)],
              "a front case, its model's front line only: 'Front parking sensor' at 240.00, as before (review H1)",
              got)
        got = lines(sync(FRONTA, [FB, PS]))
        check(got == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0), ("Reverse sensor", PS, 250.0)],
              "a model with both lines: both, as before", got)
        got = lines(sync(PLAIN, [FB, PS], make=OTHER_MAKE))
        check(got == [("Front bumper", FB, 420.0), ("Reverse sensor", PS, 0.0)],
              "no sensor history: an unpriced 'Reverse sensor', as before", got)


def check_switch_on() -> None:
    print("3. the switch on: the end from the case's other listed parts")
    front = [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)]
    off, on = both(FRONTA, [FB, PS])
    check(on == front, "front only: 'Front parking sensor' at the front line's price, no 'Reverse sensor'", on)
    off, on = both(FRONTA, [RB, PS])
    check(on == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)],
          "rear only: 'Reverse sensor', no front line beside it", on)
    off, on = both(FRONTA, [FB, RB, PS])
    check(on == off and ("Reverse sensor", PS, 250.0) in on, "both ends: as before", (off, on))
    off, on = both(FRONTA, [PS])
    check(on == off, "no other part: as before", (off, on))
    off, on = both(FRONTA, ["Left Front Door", PS])
    check(on == off, "a door is at neither end: as before", (off, on))
    off, on = both(FRONTA, [FB, "Left Front Door", PS])
    check([x for x in on if x[1] == PS] == [("Front parking sensor", PS, 240.0)], "a front bumper and a door: front", on)
    off, on = both(FRONTA, [FB, RB, PS], extra={"dismissed_parts": [RB]})
    check(on == front, "a dismissed part doesn't count: front", on)
    off, on = both(SENSA, [FB, PS])
    check(on == front, "front, the model's sensor line a rear one: priced from the make's front line", on)
    off, on = both(PLAIN, [FB, PS], make=OTHER_MAKE)
    check(on == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 0.0)],
          "front, no front sensor line in any case: an unpriced 'Front parking sensor'", on)
    off, on = both(PLAIN, [RB, PS], make=OTHER_MAKE)
    check(on == off == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 0.0)], "rear, none: 'Reverse sensor'", on)
    check(prefill.sensor_end({"damage_summary": [item(FB), item(PS)]}) == "front"
          and prefill.sensor_end({"damage_summary": [item(RB), item(PS)]}) == "rear"
          and prefill.sensor_end({"damage_summary": [item(PS)]}) is None, "prefill.sensor_end: front / rear / None")


def check_tie_breakers() -> None:
    print("4. the tie-breaker: a point of impact a person ticked")
    mark = {"by": "Sam Staff", "at": "2026-12-20T09:00:00Z"}
    front = [("Front bumper", FB, 420.0), ("Rear bumper", RB, 400.0), ("Front parking sensor", PS, 240.0)]
    rear = [("Front bumper", FB, 420.0), ("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)]
    for impact, marked, want, label in (
        ("Front LH quarter", mark, front, "ticked, 'Front LH quarter': front"),
        ("Rear centre", mark, rear, "ticked, 'Rear centre': rear"),
        ("Front LH quarter", None, None, "the AI's guess, not ticked: as before"),
        ("Front LH quarter", {**mark, "na": True}, None, "marked N/A: as before"),
        ("Front and rear", mark, None, "naming both ends: as before"),
        ("Left side", mark, None, "naming no end: as before"),
    ):
        extra = {"vehicle_info": {"point_of_impact": impact}, **({"checked": {IMPACT: marked}} if marked else {})}
        off, on = both(FRONTA, [FB, RB, PS], extra=extra)
        check(on == (want if want is not None else off), f"both ends listed, {label}", on)
    extra = {"vehicle_info": {"point_of_impact": "Rear centre"}, "checked": {IMPACT: mark}}
    off, on = both(FRONTA, [FB, PS], extra=extra)
    check(on == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)],
          "only when the parts don't say: a front case stays front", on)


def check_saved_cases() -> None:
    print("5. a case synced before (review H2), switch off and on")
    with switch("off"):
        saved = sync(FRONTB, [FB, PS])
    before = lines(saved)
    check(before == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)],
          "(the review's case: synced on master, its model with front lines only)", before)
    off, on = both(FRONTB, [FB, PS], saved)
    check(off == before and on == before, "synced again: unchanged, no 'Reverse sensor' beside it", (off, on))
    off, on = both(FRONTA, [FB, RB, PS], saved)
    check(on == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0), ("Rear bumper", RB, 400.0)]
          and ("Reverse sensor", PS, 250.0) in off,
          "the case shows no end (both listed): the kept front row's end, no 'Reverse sensor' beside it (on)",
          (off, on))
    check_other_end(saved)
    typed = [{"part_name": "Reverse sensor", "source_part": PS, "qty": 1.0, "workshop_est": 260.0,
              "discount_pct": 20.0, "is_net_item": False, "condition": "Cracked", "origin": "typed",
              "price_source": "typed", "prefilled": False, "line_id": "sb11-typed-rear"}]
    off, on = both(FRONTA, [FB, PS], typed)
    with switch("on"):
        flagged = stale_rows(sync(FRONTA, [FB, PS], typed))
    check(off == [("Reverse sensor", PS, 260.0), ("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)]
          and on == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)]
          and flagged == [("Reverse sensor", PS, 260.0)],
          "a person's own 'Reverse sensor' on a front case: flagged (on), 'Front parking sensor' offered; "
          "off as before", (off, on, flagged))
    with switch("on"):
        flagged = stale_rows(sync(FRONTA, [RB, PS], [{**typed[0], "part_name": "Front bumper parking sensor"}]))
    check(flagged == [("Front bumper parking sensor", PS, 260.0)],
          "a row 'Front bumper parking sensor' under the sensor on a rear case: front, flagged (review R2-L2)", flagged)
    with switch("on"):
        kept = sync(FRONTA, [RB, PS], [{**typed[0], "part_name": "Parking sensor holder"}])
    check(not stale_rows(kept) and ("Parking sensor holder", PS, 260.0) in lines(kept),
          "a row naming no end ('Parking sensor holder') is never flagged", lines(kept))
    with switch("off"):
        unpriced = sync(FRONTC, [FB, PS])
    before = lines(unpriced)
    check(before == [("Front bumper", FB, 0.0), ("Front parking sensor", PS, 0.0)],
          "(one past case: unpriced rows, rebuilt on every sync)", before)
    off, on = both(FRONTC, [FB, PS], unpriced)
    check(off == before and on == before, "rebuilt: the same wording, off and on", (off, on))
    # The car map's Front Parking Sensor in its place (names on, staging):
    # the old row moves under it -- one row (review L2).
    with mock.patch.object(settings, "intake_car_map_names", True):
        for value in ("off", "on"):
            with switch(value):
                rows = sync(FRONTB, [FB, "Front Parking Sensor"], saved)
            sensor = [r for r in rows if r["part_name"] == "Front parking sensor"]
            check(lines(rows) == [("Front bumper", FB, 420.0), ("Front parking sensor", "Front Parking Sensor", 240.0)]
                  and len(sensor) == 1, f"switch {value}: renamed to the Front Parking Sensor, the old row moves "
                  "under it -- one row, no stale copy",
                  [(r["part_name"], r.get("source_part"), r.get("stale")) for r in rows])


def stale_rows(rows: list[dict]) -> list[tuple]:
    """(wording, part, estimate) of each stale row (Keep or Remove)."""
    return [(r["part_name"], r.get("source_part"), float(r.get("workshop_est") or 0)) for r in rows if r.get("stale")]


def check_other_end(saved: list[dict]) -> None:
    """Review R2-L1: filed as a front case ("Front parking sensor 240"
    priced), then the surveyor corrects the bumper to the Rear Bumper."""
    with switch("off"):
        rows = sync(FRONTB, [RB, PS], saved)
    check(lines(rows) == [("Front parking sensor", PS, 240.0), ("Rear bumper", RB, 400.0)]
          and stale_rows(rows) == [("Front bumper", FB, 420.0)],
          "corrected to the rear, switch off: as before (the front row kept, no 'Reverse sensor')",
          (lines(rows), stale_rows(rows)))
    with switch("on"):
        rows = sync(FRONTB, [RB, PS], saved)
    check(lines(rows) == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)]
          and stale_rows(rows) == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0)],
          "corrected to the rear, switch on: the kept 'Front parking sensor' flagged stale, 'Reverse sensor' "
          "offered (review R2-L1)", (lines(rows), stale_rows(rows)))
    flagged = next(r for r in rows if r["part_name"] == "Front parking sensor")
    check(review.annex_a_state(flagged, {RB, PS}, False) == ("check", False),
          "the flagged row is 'check' in the review: Keep or Remove", review.annex_a_state(flagged, {RB, PS}, False))
    check(prefill.unpriced_rows({"annex_a": {"items": rows}}) == 0, "...and never counted as a line to price")
    with switch("on"):
        again = sync(FRONTB, [RB, PS], rows)
    check(lines(again) == lines(rows) and stale_rows(again) == stale_rows(rows),
          "synced again: still flagged, one 'Reverse sensor'", (lines(again), stale_rows(again)))
    # Keep (the dashboard's handleKeepStale): the person's own line; the
    # case's end's line beside it, as master's two rows.
    keep = [({**r, "stale": False, "source_part": None, "origin": "typed"} if r is flagged else r) for r in rows]
    keep = [r for r in keep if r["part_name"] != "Front bumper"]
    with switch("on"):
        after = sync(FRONTB, [RB, PS], keep)
    check(lines(after) == [("Front parking sensor", None, 240.0), ("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)]
          and not stale_rows(after), "Keep: the person's own line, 'Reverse sensor' beside it, nothing flagged",
          (lines(after), stale_rows(after)))
    removed = [r for r in rows if r is not flagged and r["part_name"] != "Front bumper"]
    with switch("on"):
        after = sync(FRONTB, [RB, PS], removed)
    check(lines(after) == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)] and not stale_rows(after),
          "Remove: 'Reverse sensor' only", (lines(after), stale_rows(after)))
    # Corrected back to the front: the front row is the sensor's again, the
    # priced 'Reverse sensor' now the other end's -- flagged.
    with switch("on"):
        back = sync(FRONTB, [FB, PS], rows)
    check(("Front parking sensor", PS, 240.0) in lines(back)
          and stale_rows(back) == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)],
          "corrected back to the front: the front row live again, 'Reverse sensor' flagged",
          (lines(back), stale_rows(back)))
    with switch("off"):
        back = sync(FRONTB, [FB, PS], rows)
    check(not any(r[1] == PS for r in stale_rows(back)), "...switch off: no sensor row flagged", stale_rows(back))


def check_sensor_sub_parts() -> None:
    """Review R2-L2: past cases' sensor lines that name no end."""
    print("5b. past sensor lines that name no end, and odd front wordings (review R2-L2)")
    front_case = (("Front bumper", "Torn", 1, 420.0), ("Front parking sensor", "Cracked", 1, 240.0),
                  ("Parking sensor bracket", "Broken", 1, 30.0))
    rear_case = (("Rear bumper", "Torn", 1, 400.0), ("Reverse sensor", "Cut/faulty", 1, 250.0),
                 ("Parking sensor bracket", "Broken", 1, 30.0))
    add_book(BRACKA, front_case, ("CL 98141", "CL 98142"))
    add_book(BRACKA, rear_case, ("CL 98143", "CL 98144"))
    off, on = both(BRACKA, [FB, PS])
    check(sorted(on) == [("Front bumper", FB, 420.0), ("Front parking sensor", PS, 240.0),
                         ("Parking sensor bracket", PS, 30.0)],
          "a front case: 'Front parking sensor' and the bracket past front cases used", on)
    check(("Reverse sensor", PS, 250.0) in off and ("Parking sensor bracket", PS, 30.0) in off,
          "...switch off: as before", off)
    off, on = both(BRACKA, [RB, PS])
    check(sorted(on) == [("Parking sensor bracket", PS, 30.0), ("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 250.0)],
          "a rear case: 'Reverse sensor' and the bracket, no front line", on)
    odd_front = (("Front bumper", "Torn", 1, 420.0), ("Parking sensor (front)", "Cracked", 1, 245.0))
    add_book(ODDA, odd_front, ("CL 98151", "CL 98152"))
    add_book(ODDA, (("Rear bumper", "Torn", 1, 400.0), ("Reverse sensor", "Cut/faulty", 1, 255.0)),
             ("CL 98153", "CL 98154"))
    off, on = both(ODDA, [FB, PS])
    sensors = [x for x in on if x[1] == PS]
    check(sensors == [("Parking sensor (front)", PS, 245.0)],
          "'Parking sensor (front)' prices a front case, no 'Reverse sensor'", on)
    off, on = both(ODDA, [RB, PS])
    check(on == [("Rear bumper", RB, 400.0), ("Reverse sensor", PS, 255.0)],
          "...never a rear one", on)


def check_sub_parts_alone() -> None:
    """Review R3-M1: the model's past sensor lines for the case's end are
    sub-parts only -- the sensor's own row is never left out."""
    print("5c. a sub-part alone never stands for the sensor (review R3-M1)")
    rear_kit = (("Rear bumper", "Torn", 1, 400.0), ("Reverse sensor", "Cut/faulty", 1, 250.0),
                ("Parking sensor bracket", "Broken", 1, 15.0))
    # A make with a front sensor line on another model: the make's price.
    add_book(KREAR, rear_kit, ("CL 98161", "CL 98162"), make=KESTRA)
    add_book(KFRONT, (("Front bumper", "Torn", 1, 410.0), ("Front parking sensor", "Cracked", 1, 235.0)),
             ("CL 98163", "CL 98164"), make=KESTRA)
    off, on = both(KREAR, [FB, PS], make=KESTRA)
    check(sorted(off) == [("Front bumper", FB, 410.0), ("Parking sensor bracket", PS, 15.0), ("Reverse sensor", PS, 250.0)],
          "a front case on a rear kit, switch off: as master ('Reverse sensor' and the bracket)", off)
    check(on == [("Front bumper", FB, 410.0), ("Front parking sensor", PS, 235.0), ("Parking sensor bracket", PS, 15.0)],
          "...switch on: the make's 'Front parking sensor' at 235.00 and the bracket, no 'Reverse sensor'", on)
    # A make with no front sensor line anywhere: unpriced, needs a price.
    add_book(VREAR, rear_kit, ("CL 98171", "CL 98172"), make=VEXOR)
    add_book(VPLAIN, (("Rear bumper", "Torn", 1, 400.0), ("Parking sensor", "Cut/faulty", 1, 230.0),
                      ("Parking sensor holder", "Broken", 1, 12.0)), ("CL 98173", "CL 98174"), make=VEXOR)
    add_book(WCLIP, (("Rear bumper", "Torn", 1, 400.0), ("Front & rear parking sensors", "Cut/faulty", 1, 300.0),
                     ("Front parking sensor clip", "Broken", 1, 8.0)), ("CL 98181", "CL 98182"), make=WYVRA)
    for model, make, sub_line, master_sensor in (
        (VREAR, VEXOR, ("Parking sensor bracket", PS, 15.0), ("Reverse sensor", PS, 250.0)),
        (VPLAIN, VEXOR, ("Parking sensor holder", PS, 12.0), ("Parking sensor", PS, 230.0)),
        (WCLIP, WYVRA, ("Front parking sensor clip", PS, 8.0), ("Front & rear parking sensors", PS, 300.0)),
    ):
        off, on = both(model, [FB, PS], make=make)
        sensors_on = [x for x in on if x[1] == PS]
        check(sensors_on == [("Front parking sensor", PS, 0.0), sub_line],
              f"{model} ({sub_line[0]!r} the only front line): an unpriced 'Front parking sensor' first, "
              f"then the {sub_line[0]!r}", on)
        check(master_sensor in off and sub_line in off, f"...switch off: as master ({master_sensor[0]!r})", off)
        with switch("on"):
            rows = sync(model, [FB, PS], make=make)
            again = sync(model, [FB, PS], rows, make=make)
        main = [r for r in rows if r.get("source_part") == PS and r.get("main")]
        check([r["part_name"] for r in main] == ["Front parking sensor"]
              and next(r for r in rows if r["part_name"] == sub_line[0]).get("condition") == "",
              "...the sensor's own row carries the item's condition, the sub-part none",
              [(r["part_name"], r.get("main"), r.get("condition")) for r in rows])
        check(sorted(lines(again)) == sorted(lines(rows)) and not stale_rows(again),
              "...synced again (its sub-part now a kept priced row): the same rows", (lines(rows), lines(again)))
    off, on = both(KREAR, [RB, PS], make=KESTRA)
    check(on == off and sorted(on) == [("Parking sensor bracket", PS, 15.0), ("Rear bumper", RB, 400.0),
                                       ("Reverse sensor", PS, 250.0)],
          "a rear case on the rear kit: unchanged, off and on", (off, on))
    off, on = both(VPLAIN, [RB, PS], make=VEXOR)
    check(on == off and sorted(on) == [("Parking sensor", PS, 230.0), ("Parking sensor holder", PS, 12.0),
                                       ("Rear bumper", RB, 400.0)],
          "a rear case on the plain sensor's kit: unchanged", (off, on))
    # A kept priced sub-part alone on a case synced before: the sensor's own
    # row is made beside it, never left out.
    held = [{"part_name": "Parking sensor bracket", "source_part": PS, "qty": 1.0, "workshop_est": 15.0,
             "discount_pct": 20.0, "is_net_item": False, "condition": "", "origin": "history", "prefilled": True,
             "suggested_from": "2 past cases (Vexor Vrear)", "line_id": "sb11-kept-bracket"}]
    off, on = both(VREAR, [FB, PS], held, make=VEXOR)
    on_sensor, off_sensor = [x for x in on if x[1] == PS], [x for x in off if x[1] == PS]
    check(on_sensor == [("Parking sensor bracket", PS, 15.0), ("Front parking sensor", PS, 0.0)],
          "a kept priced bracket alone (front case): the sensor's own row beside it (on)", on)
    check(off_sensor == [("Parking sensor bracket", PS, 15.0), ("Reverse sensor", PS, 250.0)],
          "...switch off: as master", off)


def check_kept_sensor_rows() -> None:
    """Review R4-L1: on a front case whose lines are sub-parts only, a kept
    sensor row the end rules don't read as front still stands for the
    sensor -- no extra unpriced "Front parking sensor" beside it."""
    print("5d. a kept sensor row stands for the sensor; an unticked one stays out (review R4-L1)")

    def typed(wording: str, est: float, line_id: str) -> dict:
        return {"part_name": wording, "source_part": PS, "qty": 1.0, "workshop_est": est, "discount_pct": 20.0,
                "is_net_item": False, "condition": "Cracked", "origin": "typed", "price_source": "typed",
                "prefilled": False, "line_id": line_id}

    for row, label in ((typed("Parking sensor", 0.0, "sb11-plain"), "a typed plain 'Parking sensor'"),
                       (typed("Parking sensor", 230.0, "sb11-plain-priced"), "a kept priced 'Parking sensor 230'"),
                       (typed("PDC sensor", 230.0, "sb11-pdc"), "a person's 'PDC sensor 230'")):
        with switch("on"):
            first = sync(VREAR, [FB, PS], [row], make=VEXOR)
            second = sync(VREAR, [FB, PS], first, make=VEXOR)
            third = sync(VREAR, [FB, PS], second, make=VEXOR)
        want = sorted([(row["part_name"], PS, row["workshop_est"]), ("Parking sensor bracket", PS, 15.0)])
        got = [sorted(x for x in lines(rows) if x[1] == PS) for rows in (first, second, third)]
        check(got == [want] * 3 and not any(stale_rows(rows) for rows in (first, second, third)),
              f"{label} on a front case, the model's lines a rear kit: no 'Front parking sensor' beside it, "
              "syncs 1, 2 and 3 (on)", got)
        with switch("off"):
            off = sorted(x for x in lines(sync(VREAR, [FB, PS], [row], make=VEXOR)) if x[1] == PS)
        check(off == sorted([(row["part_name"], PS, row["workshop_est"]), ("Parking sensor bracket", PS, 15.0),
                             ("Reverse sensor", PS, 250.0)]), "...switch off: as master ('Reverse sensor' beside it)",
              off)
    # The sensor's own row unticked (the step-4A checklist, dismissed_lines):
    # it stays out, also once the bracket is a kept row (the next sync takes
    # the path with no past line left to add).
    unticked = {"dismissed_lines": [[PS, *prefill.line_key("Front parking sensor")]]}
    with switch("on"):
        first = sync(VREAR, [FB, PS], extra=unticked, make=VEXOR)
        second = sync(VREAR, [FB, PS], first, extra=unticked, make=VEXOR)
    got = [[x for x in lines(rows) if x[1] == PS] for rows in (first, second)]
    check(got == [[("Parking sensor bracket", PS, 15.0)]] * 2,
          "the unpriced 'Front parking sensor' unticked: it stays out, syncs 1 and 2 (on)", got)
    with switch("on"):
        first = sync(VREAR, [FB, PS], make=VEXOR)
        second = sync(VREAR, [FB, PS], first, make=VEXOR)
    got = [sorted(x for x in lines(rows) if x[1] == PS) for rows in (first, second)]
    check(got == [[("Front parking sensor", PS, 0.0), ("Parking sensor bracket", PS, 15.0)]] * 2,
          "...not unticked: there, syncs 1 and 2 (review R3-M1, unchanged)", got)
    check_sensor_work_rows()


def check_sensor_work_rows() -> None:
    """Review R5-L1: work on the sensor kept under it never stands for the
    sensor itself."""
    for wording, own in (("Parking sensor", True), ("PDC sensor", True), ("Front parking sensor", True),
                         ("Reverse sensor", True), ("Parking sensor calibration", False),
                         ("Paint parking sensor", False), ("Parking sensor - painting", False),
                         ("Labour: fit parking sensor", False), ("Parking sensor coding", False),
                         ("Parking sensor bracket", False)):
        row = {"part_name": wording, "source_part": PS, "workshop_est": 80.0, "condition": ""}
        check(prefill._sensor_own_row(row) is own, f"a kept {wording!r} under the sensor: the sensor's own row {own}")
    check(not prefill._sensor_own_row({"part_name": "Parking sensor", "source_part": FB})
          and not prefill._sensor_own_row({"part_name": "Parking sensor", "source_part": None})
          and not prefill._sensor_own_row({"part_name": "Parking sensor", "source_part": PS, "kind": "fitting"}),
          "...only a row of the sensor's, never a fitting or a hand line")
    for words in ("calibrat " * 60_000, "paint" + " " * 200_000 + "x", "re-" * 80_000 + "spra"):
        _, took = timed(prefill._sensor_own_row, {"part_name": words, "source_part": PS})
        check(took < 1.0, f"{len(words):,} characters ({words[:10]!r}...): read in under a second", f"{took:.3f}s")

    def kept(wording: str, est: float, line_id: str, main: bool = False) -> dict:
        return {"part_name": wording, "source_part": PS, "qty": 1.0, "workshop_est": est, "discount_pct": 20.0,
                "is_net_item": False, "condition": "Cut/faulty" if main else "", "origin": "history",
                "prefilled": True, "suggested_from": "2 past cases (Vexor Vrear)", "line_id": line_id,
                **({"main": True} if main else {})}

    for work in (kept("Parking sensor calibration", 80.0, "sb11-cal"), kept("Paint parking sensor", 60.0, "sb11-paint")):
        # Priced while the case was a rear one: "Reverse sensor 250" (its
        # main row) and the work on it; now a front case, and no front
        # sensor line in the make's cases.
        rows = [kept("Reverse sensor", 250.0, "sb11-rev", main=True), work]
        work_line = (work["part_name"], PS, work["workshop_est"])
        with switch("on"):
            first = sync(VREAR, [FB, PS], rows, make=VEXOR)
            second = sync(VREAR, [FB, PS], first, make=VEXOR)
            third = sync(VREAR, [FB, PS], second, make=VEXOR)
        want = sorted([work_line, ("Front parking sensor", PS, 0.0), ("Parking sensor bracket", PS, 15.0)])
        got = [sorted(x for x in lines(r) if x[1] == PS) for r in (first, second, third)]
        check(got == [want] * 3 and all(stale_rows(r) == [("Reverse sensor", PS, 250.0)] for r in (first, second, third)),
              f"a kept {work['part_name']!r} on a front case: 'Reverse sensor' flagged, 'Front parking sensor' offered, "
              "syncs 1, 2 and 3 (on)", (got, [stale_rows(r) for r in (first, second, third)]))
        removed = [r for r in first if r["part_name"] != "Reverse sensor"]
        with switch("on"):
            after = sync(VREAR, [FB, PS], removed, make=VEXOR)
        check(sorted(x for x in lines(after) if x[1] == PS) == want and not stale_rows(after),
              "...the flagged 'Reverse sensor' removed: the sensor still has its row", lines(after))
        with switch("off"):
            off = sorted(x for x in lines(sync(VREAR, [FB, PS], rows, make=VEXOR)) if x[1] == PS)
        check(off == sorted([("Reverse sensor", PS, 250.0), work_line, ("Parking sensor bracket", PS, 15.0)]),
              "...switch off: as master", off)


def case_data(parts: list[str], rows: list[dict], police=None) -> dict:
    draft = SecurityIncidentDraft(description="Reversed into a post at the car park.",
                                  vehicle_info={"make": MAKE, "model": FRONTA, "plate_number": "TST 1234"},
                                  damage_summary=[item(p) for p in parts])
    data = draft.model_dump()
    data["annex_a"] = {"items": rows}
    if police is not None:
        data["police_report"] = {**(data.get("police_report") or {}), **police_fields(police)}
    return data


def fake_pdf_html(data: dict) -> str:
    kept: list[str] = []

    def keep(html, path, slot_wait=None):
        kept.append(html)

    with mock.patch.object(renderer, "html_to_pdf", keep):
        renderer.render_pdf(data, [], str(Path(_tmp, "probe.pdf")), report_id="SB11-TEST", unverified=False)
    return kept[0]


def xlsx_cells(data: dict) -> list[tuple]:
    path = Path(_tmp, "probe.xlsx")
    xlsx_export.render_xlsx(data, str(path), report_id="SB11-TEST", unverified=False)
    book = load_workbook(path)
    return [(ws.title, cell.coordinate, cell.value) for ws in book.worksheets for row in ws.iter_rows()
            for cell in row if cell.value is not None]


def check_sensor_printed() -> None:
    print("6. the PDF, the Excel copy and the chat summary")
    with switch("on"):
        rows = sync(FRONTA, [FB, PS])
    data = case_data([FB, PS], rows)
    html = fake_pdf_html(data)
    check("Front parking sensor" in html and "Reverse sensor" not in html,
          "the PDF's Annex A: 'Front parking sensor', no 'Reverse sensor'", html.count("Front parking sensor"))
    cells = [v for _, _, v in xlsx_cells(data)]
    check("Front parking sensor" in cells and "Reverse sensor" not in cells,
          "the Excel copy's Annex A: 'Front parking sensor'", [v for v in cells if "sensor" in str(v).lower()])
    check([it["part"] for it in data["damage_summary"]] == [FB, PS], "the damage item keeps its name, Parking Sensor")
    summary = flow.summarize(SecurityIncidentDraft(description="Hit a pole.", damage_summary=[item(FB), item(PS)]))
    check("Parking Sensor" in summary and "Front Parking Sensor" not in summary,
          "the chat summary names the Parking Sensor, as before", summary)


# ---- c9 -------------------------------------------------------------------------

def check_police_reading() -> None:
    print("7. 'Reported to police': old and new values read tolerantly")
    for value, answer in (
        (True, POLICE_YES), (False, POLICE_NOT_KNOWN), (None, POLICE_NOT_KNOWN), ("Yes", POLICE_YES),
        (" YES ", POLICE_YES), ("ya", POLICE_YES), ("true", POLICE_YES), ("on", POLICE_YES), ("1", POLICE_YES),
        (1, POLICE_YES), ("No", POLICE_NO), (" no ", POLICE_NO), ("tidak", POLICE_NO), ("Not known", POLICE_NOT_KNOWN),
        ("", POLICE_NOT_KNOWN), ("maybe", POLICE_NOT_KNOWN), (0, POLICE_NOT_KNOWN), (2, POLICE_NOT_KNOWN),
        ([], POLICE_NOT_KNOWN), ({}, POLICE_NOT_KNOWN),
    ):
        check(police_answer(value) == answer, f"police_answer({value!r}): {answer}", police_answer(value))
    for police, answer, stored in (
        ({"reported_to_police": True}, POLICE_YES, {"reported_to_police": True}),
        ({"reported_to_police": False}, POLICE_NOT_KNOWN, {"reported_to_police": False}),
        ({"reported_to_police": False, "said_no": True}, POLICE_NO, {"reported_to_police": False, "said_no": True}),
        ({"said_no": True}, POLICE_NO, {"reported_to_police": False, "said_no": True}),
        ({"reported_to_police": True, "said_no": True}, POLICE_YES, {"reported_to_police": True}),
        ({"reported_to_police": False, "said_no": False}, POLICE_NOT_KNOWN, {"reported_to_police": False}),
        ({"reported_to_police": "No"}, POLICE_NO, {"reported_to_police": False, "said_no": True}),
        ({"reported_to_police": "Yes", "said_no": True}, POLICE_YES, {"reported_to_police": True}),
        ({"reported_to_police": "Not known", "said_no": True}, POLICE_NOT_KNOWN, {"reported_to_police": False}),
        ({"reported_to_police": None}, POLICE_NOT_KNOWN, {"reported_to_police": False}),
    ):
        model = PoliceReportDetails.model_validate(police)
        dumped = {k: v for k, v in model.model_dump().items() if k in ("reported_to_police", "said_no")}
        check(police_answer_of(police) == answer and police_answer_of(model) == answer and dumped == stored,
              f"{police!r}: {answer}, stored {stored!r}", (police_answer_of(police), dumped))
    for answer, fields in ((POLICE_YES, {"reported_to_police": True}),
                           (POLICE_NO, {"reported_to_police": False, "said_no": True}),
                           (POLICE_NOT_KNOWN, {"reported_to_police": False}),
                           ("no", {"reported_to_police": False, "said_no": True})):
        check(police_fields(answer) == fields, f"police_fields({answer!r}): {fields}", police_fields(answer))
    check("said_no" not in PoliceReportDetails().model_dump()
          and PoliceReportDetails().model_dump() == PoliceReportDetails.model_validate({"police_station": None}).model_dump(),
          "the default: false, Not known, no said_no")
    check(PoliceReportDetails.model_validate_json('{"reported_to_police": false, "said_no": true}').said_no is True
          and police_answer_of(json.loads(PoliceReportDetails(said_no=True).model_dump_json())) == POLICE_NO,
          "a No survives a dump and a JSON read")

    class PoliceBefore(BaseModel):
        """PoliceReportDetails as it was before c9 (a rollback)."""
        reported_to_police: bool = False
        police_station: str | None = None

    stored = PoliceReportDetails.model_validate({"reported_to_police": "No"}).model_dump()
    check(PoliceBefore.model_validate(stored).reported_to_police is False and bool(stored["reported_to_police"]) is False,
          "rolled back: the code before reads a stored No as false (Not known), never Yes (review M2)", stored)


def check_police_ai() -> None:
    print("8. the AI is asked as before")
    node = PoliceReportDetails.model_json_schema()["properties"]["reported_to_police"]
    check(node == {"default": False, "title": "Reported To Police", "type": "boolean"},
          "the schema's node: a plain boolean, default false (as before)", node)
    schemas = [SecurityIncidentDraft.model_json_schema(), PoliceReportDetails.model_json_schema(),
               _response_schema(True), _response_schema(False), _response_schema(None)]
    check(not any("said_no" in json.dumps(x) for x in schemas) and not any('"No"' in json.dumps(x) for x in schemas),
          "no said_no, no 'No' in any schema the AI sees")
    for said, answer in (({"reported_to_police": True, "police_station": "Test Station"}, POLICE_YES),
                         ({"reported_to_police": False}, POLICE_NOT_KNOWN), ({}, POLICE_NOT_KNOWN), (None, None)):
        raw = {"description": "Hit a pole."}
        if said is not None:
            raw["police_report"] = said
        draft = SecurityIncidentDraft.model_validate_json(json.dumps(raw))
        want = answer if answer is not None else POLICE_NOT_KNOWN
        police = draft.model_dump().get("police_report") or {}
        check(police_answer_of(police) == want and "said_no" not in police,
              f"the AI's {said!r}: {want}, no said_no", police)


def put_report(client: TestClient, rid: str, police: dict):
    return client.put(f"/reports/{rid}", json={"draft": {"description": "Hit a pole.", "police_report": police}})


def stored_police(rid: str) -> dict:
    db = SessionLocal()
    try:
        return dict((db.get(Report, rid).data or {}).get("police_report") or {})
    finally:
        db.close()


def check_police_api(staff: TestClient) -> None:
    print("9. the API keeps each answer")
    with mock.patch.object(main_api, "render_pdf", lambda *a, **k: None):
        made = staff.post("/reports", json={"draft": {"description": "Hit a pole while parking.",
                                                      "vehicle_info": {"plate_number": "TST 1234"}}})
        check(made.status_code == 200, "POST /reports: saved", made.text[:200])
        rid = made.json().get("id")
        got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]
        check(police_answer_of(got) == POLICE_NOT_KNOWN and "said_no" not in got, "a new case: Not known, no said_no",
              got)
        for sent, answer in (
            ({"reported_to_police": "No"}, POLICE_NO), ({"reported_to_police": True, "said_no": False}, POLICE_YES),
            ({"reported_to_police": False, "said_no": True}, POLICE_NO), ({"police_station": "Test Station"}, POLICE_NO),
            ({"reported_to_police": False, "said_no": False}, POLICE_NOT_KNOWN),
            ({"reported_to_police": False, "said_no": True}, POLICE_NO), ({"reported_to_police": True}, POLICE_YES),
            ({"reported_to_police": False}, POLICE_NOT_KNOWN),
        ):
            r = put_report(staff, rid, sent)
            got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]
            listed = next((x for x in staff.get("/reports").json() if x["id"] == rid), {}).get("reported_to_police")
            raw = stored_police(rid)
            check(r.status_code == 200 and police_answer_of(got) == answer and police_answer_of(raw) == answer
                  and listed is (answer == POLICE_YES) and (("said_no" in raw) == (answer == POLICE_NO)),
                  f"PUT {sent!r}: {answer} (GET, stored, the list's bool; said_no only for a No)",
                  (r.status_code, got, raw, listed))
    db = SessionLocal()
    try:
        for rid, value in (("sb11oldyes0001", True), ("sb11oldno00001", False)):
            db.add(Report(id=rid, status="Pending Review", channel="dashboard", reporter_chat_id="dashboard",
                          data={"description": "Old case.", "police_report": {"reported_to_police": value,
                                                                              "police_station": None}}))
        db.commit()
    finally:
        db.close()
    for rid, value, answer in (("sb11oldyes0001", True, POLICE_YES), ("sb11oldno00001", False, POLICE_NOT_KNOWN)):
        got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]
        check(got.get("reported_to_police") is value and police_answer_of(got) == answer and "said_no" not in got,
              f"an old case's {value!r}: as stored, {answer}", got)


def check_police_review() -> None:
    print("10. the Review step, the accuracy counts and the chat's corrections")
    key = "police_report.reported_to_police"
    blank = review.review_state({"description": "x", "police_report": {"reported_to_police": False}}, {}, None,
                                False)["fields"][key]["state"]
    for police, ai, state in (({"reported_to_police": False, "said_no": True}, {}, "you"),
                              ({"reported_to_police": True}, {}, "you"),
                              ({"reported_to_police": False}, {}, blank),
                              ({"reported_to_police": True}, {"police_report": {"reported_to_police": True}}, "check")):
        got = review.review_state({"description": "x", "police_report": police}, ai, None, False)["fields"][key]["state"]
        check(got == state, f"{police!r} (AI draft {ai or '{}'}): {state}", got)
    check(blank != "you", "Not known is blank", blank)
    no = {"description": "x", "police_report": {"reported_to_police": False, "said_no": True}}
    fields = accuracy._fields({"description": "x", "police_report": {"reported_to_police": False}}, no)
    check(key not in fields["by_key"], "the accuracy counts: a person's No is no AI field filled (review L3)",
          fields["by_key"].get(key))
    fields = accuracy._fields({"description": "x", "police_report": {"reported_to_police": False}},
                              {"description": "x", "police_report": {"reported_to_police": True}})
    check(fields["by_key"].get(key) == "filled", "...a person's Yes is, as before", fields["by_key"].get(key))
    ai_yes = {"police_report": {"reported_to_police": True}, "damage_summary": []}
    base = {"police_report": {"reported_to_police": False}, "damage_summary": []}
    person_no = {"police_report": {"reported_to_police": False, "said_no": True}, "damage_summary": []}
    words = "it was reported to the police"
    out, _ = telegram_bridge.corrected(person_no, base, ai_yes, {}, words=words)
    check(police_answer_of(out["police_report"]) == POLICE_NO,
          "the chat's correction: the AI's Yes never replaces a person's No made since", out["police_report"])
    out, _ = telegram_bridge.corrected(base, base, ai_yes, {}, words=words)
    check(police_answer_of(out["police_report"]) == POLICE_YES, "...nobody's answer: the AI's Yes, as before",
          out["police_report"])
    out, _ = telegram_bridge.corrected(person_no, person_no, ai_yes, {}, words=words)
    check(out["police_report"] == {"reported_to_police": True},
          "...a No from before the chat's draft: the reporter's words make it Yes, said_no gone", out["police_report"])


def check_police_printed() -> None:
    print("11. the PDF, the Excel copy and the chat summary: the same for all three")
    rows = sync(TARSA, [FB])
    answers = (POLICE_YES, POLICE_NO, POLICE_NOT_KNOWN)
    htmls = {a: fake_pdf_html(case_data([FB], rows, police=a)) for a in answers}
    check(len(set(htmls.values())) == 1, "the PDF's HTML: identical (it never prints the answer)",
          {k: hashlib.sha256(v.encode()).hexdigest()[:12] for k, v in htmls.items()})
    cells = {a: xlsx_cells(case_data([FB], rows, police=a)) for a in answers}
    check(cells[POLICE_YES] == cells[POLICE_NO] == cells[POLICE_NOT_KNOWN], "the Excel copy's cells: identical")
    summaries = {flow.summarize(SecurityIncidentDraft(description="Hit a pole.", damage_summary=[item(FB)],
                                                      police_report=police_fields(a))) for a in answers}
    check(len(summaries) == 1, "the chat summary: identical", summaries)


# ---- c1 (documented) --------------------------------------------------------------

def check_c1_documented() -> None:
    print("12. c1: documented in the README, and the code still does what it says")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    check("## Known limits" in readme and "72.00" in readme and "0.00" in readme,
          "the README's 'Known limits' names the order-dependent charge")
    source = (ROOT / "app" / "parts" / "prefill.py").read_text(encoding="utf-8")
    check("Known limit (c1" in source, "...and the code comment is where the kit line stands for the part")
    add_book(TARSA, (("Front bumper", "Torn", 1, 400.0), ("Front bumper absorber", "Cracked", 1, 90.0)),
             ("CL 98301", "CL 98302"))
    bumper, absorber = item("Front Bumper", "Torn", "Replace"), item("Front Bumper Absorber", "Repair")
    rows = sync(TARSA, [bumper, absorber])
    got = [(r.get("source_part"), r.get("adjusted_cost")) for r in rows if r["part_name"] == "Front bumper absorber"]
    check(got == [("Front Bumper", 72.0)], "filed together: the absorber charged on the bumper kit's line, 72.00", got)
    rows = sync(TARSA, [absorber])
    for row in rows:
        if row["part_name"] == "Front bumper absorber":
            row.update(workshop_est=90.0, origin="typed", price_source="typed", prefilled=False)
    rows = sync(TARSA, [absorber], rows)
    rows = sync(TARSA, [absorber, bumper], rows)
    got = [(r.get("source_part"), r.get("adjusted_cost")) for r in rows
           if r["part_name"] == "Front bumper absorber" and not r.get("stale")]
    check(got == [("Front Bumper Absorber", 0.0)], "its own row priced first, then the bumper: 0.00 (Repair)", got)


def main() -> int:
    init_db()
    books()
    check_sensor_lines()
    check_switch_off()
    check_switch_on()
    check_tie_breakers()
    check_saved_cases()
    check_sensor_sub_parts()
    check_sub_parts_alone()
    check_kept_sensor_rows()
    check_sensor_printed()
    check_police_reading()
    check_police_ai()
    staff = TestClient(app, base_url="https://carlink.test")
    sign_in(staff, role="user", name="Sam Staff", sees_all_cases=True, may_sign_off=True)
    check_police_api(staff)
    check_police_review()
    check_police_printed()
    check_c1_documented()
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL SMALL BATCH 11 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
