"""Small fixes batch 11 -- offline: TestClient, a scratch database and
storage, no AI call, no Chromium (the PDF render is a stand-in that keeps
the HTML), no Telegram.

c3. A FRONT parking sensor prints "Front parking sensor"; a rear one, and
one with no end, keep "Reverse sensor" (the firm's word):

  1. a past line's family by its wording (history.family_of): "front" (or
     "frt", "fr", "fr.", "fore") right before "parking sensor" is the car
     map's Front Parking Sensor; "Reverse sensor", "Parking sensor", "Rear
     parking sensor", "Front & rear parking sensors" and "Parking sensor
     front" stay the Parking Sensor's; "Front bumper parking sensor" stays
     the Front Bumper's (the earlier rule); a long near-miss is checked
     in under a second;
  2. the names as printed: Parking Sensor and Rear Parking Sensor
     "Reverse sensor", Front Parking Sensor "Front parking sensor"
     (taxonomy, prefill.row_name);
  3. Annex A from a made-up price book with both lines: the end-less
     Parking Sensor gets only "Reverse sensor" (before: a "Front parking
     sensor" row beside it, a second sensor charged); the Front Parking
     Sensor gets "Front parking sensor" at its past price (before: an
     unpriced row); both listed: one row each; the Rear Parking Sensor
     "Reverse sensor";
  4. a case synced before this change (its Parking Sensor holding the
     "Front parking sensor" row the old rules gave it): synced again it is
     unchanged; listed with the Front Parking Sensor, that row stands for
     the front sensor -- no second copy (prefill._split_line_kept);
  5. the PDF and the Excel copy print the Annex A wording; the chat
     summary and the dashboard name the part "Front Parking Sensor".

c9. "Reported to police" is Yes / No / Not known, Not known the default.
Stored in the case's JSON (no schema change): true is Yes, the string "No"
is No, false (and anything else) is Not known -- so an old case's true
still reads Yes and its false (an unticked box, never printed) Not known:

  6. schema.police_answer / police_value read old and new values
     tolerantly; PoliceReportDetails takes each and stores true / "No" /
     false; the default is false (Not known);
  7. the AI is asked exactly as before (the drafting schema's node is a
     plain boolean, default false); its true is Yes, its false or no
     answer Not known -- the AI never says No (a person's answer only);
  8. the API: POST, PUT and GET /reports and the case list give each
     state back as stored; an old case (true / false) reads as before;
  9. the Review step: No is a person's answer ("you"), Not known blank;
 10. the PDF, the Excel copy and the chat summary are the same for all
     three (none of them prints it, as before).

R5-L1 (the corrections cap note) is test_telegram_redraft_photos.py
section 33; the plural "parties'" is test_redraft_keeps_vehicle.py
section 3.

c1 (documented, not changed):

 11. the README's "Known limits" names it, and the code still does what it
     says: a bumper on Replace with its absorber on Repair -- filed
     together, the absorber charged on the bumper kit's line at 72.00; its
     own row priced first, 0.00.

    python scripts/test_small_batch_11.py

Makes, models, references, plates and names are made up.
"""
import hashlib
import json
import os
import re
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

import app.api.main as main_api  # noqa: E402
from app.api.main import app  # noqa: E402
from app.conversation import flow  # noqa: E402
from app.parts import history, prefill  # noqa: E402
from app.parts.history import canonical_part, family_of, normalise_item  # noqa: E402
from app.rendering import renderer, xlsx_export  # noqa: E402
from app.reports import review  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import PastAnnexLine, Report  # noqa: E402
from app.reports.schema import (  # noqa: E402
    POLICE_NO,
    POLICE_NOT_KNOWN,
    POLICE_YES,
    PoliceReportDetails,
    SecurityIncidentDraft,
    police_answer,
    police_value,
)
from app.reports.taxonomy import firm_part_name  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

FAILS: list[str] = []
MAKE = "Zentoro"
SENSA, FRONTA, TARSA = "Sensa", "Fronta", "Tarsa"


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# ---- c3 -------------------------------------------------------------------------

def add_book(model: str, lines: tuple, refs: tuple) -> None:
    db = SessionLocal()
    try:
        for ref in refs:
            for itm, cond, qty, est in lines:
                db.add(PastAnnexLine(case_ref=ref, source_file="", plate="", make=MAKE, model=model,
                                     make_model_raw=f"{MAKE} {model}", item=itm, item_key=normalise_item(itm),
                                     family=family_of(itm), condition=cond, qty=qty, section="list",
                                     workshop_est=est * qty, adjusted_cost=round(est * qty * 0.8, 2),
                                     origin="import", confirmed=True))
        db.commit()
    finally:
        db.close()


def item(part: str, condition: str = "Cracked", remarks: str = "") -> dict:
    return {"part": part, "condition": condition, "condition_tokens": [condition], "human_verified": True,
            **({"remarks": remarks} if remarks else {})}


def sync(model: str, parts: list, rows: list | None = None) -> list[dict]:
    """Annex A as the case page syncs it, from `rows` already on the case."""
    db = SessionLocal()
    try:
        out = prefill.sync_annex_a(db, {"vehicle_info": {"make": MAKE, "model": model},
                                        "damage_summary": [item(p) if isinstance(p, str) else dict(p) for p in parts],
                                        "annex_a": {"items": [dict(r) for r in rows or []]}}, price_book=True)
    finally:
        db.close()
    return [dict(r) for r in out["annex_a"]["items"]]


def lines(rows: list[dict]) -> list[tuple]:
    """(wording, part, estimate) of each live row, in order."""
    return [(r["part_name"], r.get("source_part"), float(r.get("workshop_est") or 0)) for r in rows
            if not r.get("stale")]


def check_sensor_families() -> None:
    print("1. a past line's family by its wording")
    for wording, family in (
        ("Front parking sensor", "Front Parking Sensor"), ("FRONT PARKING SENSOR", "Front Parking Sensor"),
        ("Frt parking sensor", "Front Parking Sensor"), ("Fr parking sensor", "Front Parking Sensor"),
        ("Fr. parking sensor", "Front Parking Sensor"), ("Front-parking sensor", "Front Parking Sensor"),
        ("Fore parking sensor", "Front Parking Sensor"), ("Front parking sensor (centre)", "Front Parking Sensor"),
        ("Reverse sensor", "Parking Sensor"), ("Parking sensor", "Parking Sensor"),
        ("Rear parking sensor", "Parking Sensor"), ("Front & rear parking sensors", "Parking Sensor"),
        ("Parking sensor front", "Parking Sensor"), ("Frontier parking sensor", "Parking Sensor"),
        ("Front bumper parking sensor", "Front Bumper"),
    ):
        check(family_of(wording) == family, f"{wording!r}: {family}", family_of(wording))
    check(canonical_part("Front parking sensor") == "Front Parking Sensor"
          and canonical_part("Parking Sensor") == "Parking Sensor"
          and canonical_part("Front Parking Sensor") == "Front Parking Sensor",
          "as a damaged part's free text: 'Front parking sensor' is the Front Parking Sensor",
          canonical_part("Front parking sensor"))
    # The new rule on its own (other rules' "front\b.*" scans are older,
    # and slow on such text; a past line's wording is short).
    rule = re.compile(next(p for p, f in history._FAMILY_RULES if f == "Front Parking Sensor"))
    for words in ("front " * 60_000 + "parking", "front" + "-" * 200_000 + "parking sensr",
                  "fr." * 60_000 + " parking", "fore " * 40_000 + "parking  sensr",
                  "front parking " * 30_000 + "sensr"):
        started = time.perf_counter()
        found = rule.search(words)
        took = time.perf_counter() - started
        check(found is None and took < 1.0, f"the new rule, {len(words):,} characters ({words[:10]!r}...): "
              "no match, under a second", f"{took:.3f}s")


def check_sensor_names() -> None:
    print("2. the names as printed")
    for part, wording in (("Parking Sensor", "Reverse sensor"), ("Rear Parking Sensor", "Reverse sensor"),
                          ("Front Parking Sensor", "Front parking sensor")):
        check(firm_part_name(part) == wording and prefill.row_name(None, part, {}) == wording,
              f"{part}: {wording!r}", (firm_part_name(part), prefill.row_name(None, part, {})))


SENSOR_BOOK = (("Front bumper", "Torn", 1, 420.0), ("Front parking sensor", "Cracked", 1, 240.0),
               ("Reverse sensor", "Cut/faulty", 1, 250.0))


def check_sensor_rows() -> None:
    print("3. Annex A from a price book with a front and a rear sensor line")
    add_book(FRONTA, SENSOR_BOOK, ("CL 98101", "CL 98102"))
    add_book(SENSA, (("Rear bumper", "Torn", 1, 400.0), ("Reverse sensor", "Cut/faulty", 1, 250.0)),
             ("CL 98201", "CL 98202"))
    got = lines(sync(FRONTA, ["Parking Sensor"]))
    check(got == [("Reverse sensor", "Parking Sensor", 250.0)],
          "a Parking Sensor (no end): only 'Reverse sensor' -- no front sensor line beside it", got)
    got = lines(sync(FRONTA, ["Front Parking Sensor"]))
    check(got == [("Front parking sensor", "Front Parking Sensor", 240.0)],
          "a Front Parking Sensor: 'Front parking sensor' at its past price", got)
    for order in (["Parking Sensor", "Front Parking Sensor"], ["Front Parking Sensor", "Parking Sensor"]):
        got = lines(sync(FRONTA, order))
        check(sorted(got) == [("Front parking sensor", "Front Parking Sensor", 240.0),
                              ("Reverse sensor", "Parking Sensor", 250.0)],
              f"both listed ({order[0]} first): one row each", got)
    got = lines(sync(FRONTA, ["Front Bumper", "Front Parking Sensor"]))
    check(got == [("Front bumper", "Front Bumper", 420.0), ("Front parking sensor", "Front Parking Sensor", 240.0)],
          "with the front bumper: the bumper's line and the sensor's", got)
    got = lines(sync(SENSA, ["Parking Sensor"]))
    check(got == [("Reverse sensor", "Parking Sensor", 250.0)], "a book with only rear sensors: as before", got)
    got = [w for w, _, _ in lines(sync(SENSA, ["Rear Parking Sensor"]))]
    check(got == ["Reverse sensor"], "a Rear Parking Sensor: 'Reverse sensor'", got)


def saved_rows() -> list[dict]:
    """The Parking Sensor's rows as the rules before 20 Dec 2026 made them:
    the front line was its family's too."""
    rows = sync(FRONTA, ["Parking Sensor"])
    front = dict(rows[0])
    front.update(part_name="Front parking sensor", workshop_est=240.0, line_id="sb11-front-old", main=False)
    return [front] + rows


def check_saved_cases() -> None:
    print("4. a case synced before this change")
    saved = saved_rows()
    before = lines(saved)
    check(before == [("Front parking sensor", "Parking Sensor", 240.0), ("Reverse sensor", "Parking Sensor", 250.0)],
          "(the case as the old rules left it)", before)
    got = lines(sync(FRONTA, ["Parking Sensor"], saved))
    check(got == before, "synced again: unchanged (a kept row is never touched)", got)
    got = lines(sync(FRONTA, ["Parking Sensor", "Front Parking Sensor"], saved))
    check(got == before, "the Front Parking Sensor added: the kept front line stands for it -- not printed twice", got)
    got = lines(sync(FRONTA, ["Front Parking Sensor", "Parking Sensor"], saved))
    check(got == before, "...listed first: the same", got)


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


def case_data(parts: list[str], rows: list[dict], police=None) -> dict:
    draft = SecurityIncidentDraft(description="Reversed into a post at the car park.",
                                  vehicle_info={"make": MAKE, "model": FRONTA, "plate_number": "TST 1234"},
                                  damage_summary=[item(p) for p in parts])
    data = draft.model_dump()
    data["annex_a"] = {"items": rows}
    if police is not None:
        data["police_report"] = {**(data.get("police_report") or {}), "reported_to_police": police}
    return data


def check_sensor_printed() -> None:
    print("5. the PDF, the Excel copy and the chat summary")
    rows = sync(FRONTA, ["Front Parking Sensor"])
    data = case_data(["Front Parking Sensor"], rows)
    html = fake_pdf_html(data)
    check("Front parking sensor" in html and "Reverse sensor" not in html,
          "the PDF's Annex A: 'Front parking sensor', no 'Reverse sensor'", html.count("Front parking sensor"))
    cells = [v for _, _, v in xlsx_cells(data)]
    check("Front parking sensor" in cells and "Reverse sensor" not in cells,
          "the Excel copy's Annex A: 'Front parking sensor'", [v for v in cells if "sensor" in str(v).lower()])
    rows = sync(FRONTA, ["Parking Sensor"])
    data = case_data(["Parking Sensor"], rows)
    html = fake_pdf_html(data)
    check("Reverse sensor" in html and "Front parking sensor" not in html,
          "a Parking Sensor's PDF: 'Reverse sensor' only", html.count("Reverse sensor"))
    summary = flow.summarize(SecurityIncidentDraft(description="Hit a pole.",
                                                   damage_summary=[item("Front Parking Sensor")]))
    check("Front Parking Sensor" in summary, "the chat summary names the Front Parking Sensor", summary)


# ---- c9 -------------------------------------------------------------------------

def check_police_reading() -> None:
    print("6. 'Reported to police': old and new values read tolerantly")
    for value, answer, stored in (
        (True, POLICE_YES, True), (False, POLICE_NOT_KNOWN, False), (None, POLICE_NOT_KNOWN, False),
        ("Yes", POLICE_YES, True), ("yes", POLICE_YES, True), (" YES ", POLICE_YES, True), ("ya", POLICE_YES, True),
        ("true", POLICE_YES, True), ("No", POLICE_NO, "No"), ("no", POLICE_NO, "No"), (" NO ", POLICE_NO, "No"),
        ("tidak", POLICE_NO, "No"), ("Not known", POLICE_NOT_KNOWN, False), ("", POLICE_NOT_KNOWN, False),
        ("maybe", POLICE_NOT_KNOWN, False), (1, POLICE_YES, True), ("on", POLICE_YES, True), ("1", POLICE_YES, True),
        (0, POLICE_NOT_KNOWN, False), (2, POLICE_NOT_KNOWN, False), ("off", POLICE_NOT_KNOWN, False),
        ([], POLICE_NOT_KNOWN, False), ({}, POLICE_NOT_KNOWN, False),
    ):
        got = (police_answer(value), police_value(value), PoliceReportDetails(reported_to_police=value)
               .reported_to_police)
        check(got == (answer, stored, stored), f"{value!r}: {answer}, stored {stored!r}", got)
    check(PoliceReportDetails().reported_to_police is False and police_answer(PoliceReportDetails()
          .reported_to_police) == POLICE_NOT_KNOWN, "the default: false, Not known")
    check(police_answer(PoliceReportDetails(reported_to_police="No").model_dump()["reported_to_police"]) == POLICE_NO
          and PoliceReportDetails.model_validate_json('{"reported_to_police": "No"}').reported_to_police == "No",
          "No survives a dump and a JSON read")


def check_police_ai() -> None:
    print("7. the AI is asked as before; its answer read as Yes or Not known")
    node = PoliceReportDetails.model_json_schema()["properties"]["reported_to_police"]
    check(node == {"default": False, "title": "Reported To Police", "type": "boolean"},
          "the schema's node: a plain boolean, default false (as before)", node)
    draft_schema = json.dumps(SecurityIncidentDraft.model_json_schema(), sort_keys=True)
    check('"No"' not in draft_schema and "Not known" not in draft_schema,
          "the drafting schema offers the AI no 'No' and no 'Not known'")
    for said, answer in (({"reported_to_police": True, "police_station": "Test Station"}, POLICE_YES),
                         ({"reported_to_police": False}, POLICE_NOT_KNOWN), ({}, POLICE_NOT_KNOWN), (None, None)):
        raw = {"description": "Hit a pole."}
        if said is not None:
            raw["police_report"] = said
        draft = SecurityIncidentDraft.model_validate_json(json.dumps(raw))
        value = draft.police_report.reported_to_police if draft.police_report else None
        want = answer if answer is not None else POLICE_NOT_KNOWN
        check(police_answer(value) == want, f"the AI's {said!r}: {want}", value)


def put_report(client: TestClient, rid: str, police) -> dict:
    r = client.put(f"/reports/{rid}", json={"draft": {"description": "Hit a pole.",
                                                      "police_report": {"reported_to_police": police}}})
    return r


def check_police_api(staff: TestClient) -> None:
    print("8. the API keeps each state as stored")
    with mock.patch.object(main_api, "render_pdf", lambda *a, **k: None):
        made = staff.post("/reports", json={"draft": {"description": "Hit a pole while parking.",
                                                      "vehicle_info": {"plate_number": "TST 1234"}}})
        check(made.status_code == 200, "POST /reports: saved", made.text[:200])
        rid = made.json().get("id")
        got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]["reported_to_police"]
        check(got is False and police_answer(got) == POLICE_NOT_KNOWN, "a new case: false, Not known", got)
        for sent, stored in (("No", "No"), (True, True), (False, False), ("Yes", True), ("Not known", False)):
            r = put_report(staff, rid, sent)
            got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]["reported_to_police"]
            listed = next((x for x in staff.get("/reports").json() if x["id"] == rid), {}).get("reported_to_police")
            check(r.status_code == 200 and got == stored and listed == stored,
                  f"PUT {sent!r}: stored {stored!r}, GET and the case list give it back", (r.status_code, got, listed))
    # Cases saved before: their true and false, as stored, read as before.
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
        got = staff.get(f"/reports/{rid}").json()["data"]["police_report"]["reported_to_police"]
        check(got is value and police_answer(got) == answer, f"an old case's {value!r}: as stored, {answer}", got)


def check_police_review() -> None:
    print("9. the Review step")
    key = "police_report.reported_to_police"
    for value, ai, state in (("No", {}, "you"), (True, {}, "you"), (False, {}, None),
                             (True, {"police_report": {"reported_to_police": True}}, "check")):
        data = {"description": "x", "police_report": {"reported_to_police": value}}
        got = review.review_state(data, ai, None, False)["fields"][key]["state"]
        blank = review.review_state({"description": "x", "police_report": {"reported_to_police": None}}, ai, None,
                                    False)["fields"][key]["state"]
        want = state if state is not None else blank
        check(got == want, f"{value!r} (AI draft {ai or '{}'}): {want}", got)
    check(review.is_blank(False) and not review.is_blank("No") and not review.is_blank(True),
          "Not known is blank; No and Yes are answers")


def check_police_printed() -> None:
    print("10. the PDF, the Excel copy and the chat summary: the same for all three")
    rows = sync(TARSA, ["Front Bumper"])
    htmls = {value: fake_pdf_html(case_data(["Front Bumper"], rows, police=value)) for value in (True, "No", False)}
    check(len(set(htmls.values())) == 1, "the PDF's HTML: identical (it never prints the answer)",
          {k: hashlib.sha256(v.encode()).hexdigest()[:12] for k, v in htmls.items()})
    cells = {value: xlsx_cells(case_data(["Front Bumper"], rows, police=value)) for value in (True, "No", False)}
    check(cells[True] == cells["No"] == cells[False], "the Excel copy's cells: identical")
    summaries = set()
    for value in (True, "No", False):
        draft = SecurityIncidentDraft(description="Hit a pole.", damage_summary=[item("Front Bumper")],
                                      police_report={"reported_to_police": value})
        summaries.add(flow.summarize(draft))
    check(len(summaries) == 1, "the chat summary: identical", summaries)


# ---- c1 (documented) --------------------------------------------------------------

def check_c1_documented() -> None:
    print("11. c1: documented in the README, and the code still does what it says")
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
    check_sensor_families()
    check_sensor_names()
    check_sensor_rows()
    check_saved_cases()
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
