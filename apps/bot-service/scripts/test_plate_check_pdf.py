"""The staff chat's plate check in the PDF (TELEGRAM_PLATE_CHECK, M4: owner
decision 20 Dec 2026), and on the website's case.

When the plate the reporter gave in the staff Telegram chat differs from the
plate the AI read off the photos, the bot files the case with a plate check
(data.plate_check: {"plate": the plate given, "confirmed": ...}; conversation/
flow.check_plate; the chat itself: scripts/test_telegram_redraft_photos.py
section 32). Checked here:

  1. the PDF's line (rendering/renderer.plate_check_line): one neutral line,
     "Plate check: the plate seen in the photos may differ from the plate
     given. Please verify.", plus "(reporter confirmed the plate given)"
     only for a confirmed True; only while the case's plate is still the
     plate the check was about (spacing and case aside); nothing for a case
     without one, or a malformed one;
  2. the template: the line under the registration number, escaped, once;
     a case without a plate check renders byte for byte as the template
     with the plate check's block taken out (every case before M4, and
     every case with the switch off);
  3. the website (api/main.py, api/intake.py): the plate check is the bot's
     -- a case typed in by hand (POST /reports) never takes one from the
     browser, nor does the wizard's autosave or filing (PUT /intake/{id}/data,
     POST /intake/{id}/finalize); an edit (PUT /reports/{id}) keeps the filed
     one whatever the browser sends; the PDF rendered after an edit carries
     the line, with the confirmation; once a person changes the plate on the
     case, the line goes (the check stays on the case, as filed);
  4. the AI's draft never carries one: it is out of the schema the model is
     given (the schema is as before), and a parse drops one an answer had;
  5. the Excel copy (rendering/xlsx_export): the same line under the
     registration number; a case without one exports as before.

A temporary database and storage folder; Chromium's part of a render
replaced (the HTML kept). Made-up plates only.

    python scripts/test_plate_check_pdf.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="plate-check-pdf-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ.setdefault("GEMINI_API_KEY", "fake")
os.environ.pop("TELEGRAM_PLATE_CHECK", None)

from fastapi.testclient import TestClient  # noqa: E402
from jinja2 import Environment  # noqa: E402

from app.ai import extraction  # noqa: E402
from app.api.main import app  # noqa: E402
from app.rendering import renderer  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import Report  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

FAILS: list = []
LINE = renderer.PLATE_CHECK_LINE
CONFIRMED = LINE + renderer.PLATE_CHECK_CONFIRMED


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


def html_of(report: dict, template=None) -> str:
    """The PDF's HTML for this case, as render_pdf makes it (no photos)."""
    template = template or renderer._env.get_template("security_incident.html")
    return template.render(report=report, report_id="r-test", view=renderer.report_view(report),
                           org_name="Test Firm", photo_data_uris=[], include_photos=True, generated_at="x",
                           unverified_owner=False)


def case(plate="TST 4321", check_=None) -> dict:
    data = {"description": "Hit a pole while parking", "vehicle_info": {"plate_number": plate, "make": "Test"}}
    if check_ is not None:
        data["plate_check"] = check_
    return data


def the_line() -> None:
    print("1. the PDF's line (renderer.plate_check_line)")
    for label, data, want in (
        ("no plate check", case(), ""),
        ("a plate check on the plate shown", case(check_={"plate": "TST 4321", "confirmed": False}), LINE),
        ("...confirmed", case(check_={"plate": "TST 4321", "confirmed": True}), CONFIRMED),
        ("...its plate written another way", case("tst4321", {"plate": "TST 4321", "confirmed": True}), CONFIRMED),
        ("...with a hyphen", case("TST-4321", {"plate": "TST 4321", "confirmed": True}), CONFIRMED),
        ("...O as 0, I as 1 (review L5)", case("WXY 1O34", {"plate": "WXY 1034", "confirmed": False}), LINE),
        ("...I as 1", case("TST 432I", {"plate": "TST 4321", "confirmed": False}), LINE),
        ("...'confirmed' not True", case(check_={"plate": "TST 4321", "confirmed": "yes"}), LINE),
        ("...no 'confirmed'", case(check_={"plate": "TST 4321"}), LINE),
        ("the plate changed since (a person edited it)", case("WXY 1234", {"plate": "TST 4321", "confirmed": True}),
         ""),
        ("no plate on the case", case(None, {"plate": "TST 4321", "confirmed": False}), ""),
        ("a check with no plate", case(check_={"plate": None, "confirmed": True}), ""),
        ("a malformed check (a list)", case(check_=["TST 4321"]), ""),
        ("a malformed check (text)", case(check_="TST 4321"), ""),
        ("no vehicle at all", {"plate_check": {"plate": "TST 4321"}}, ""),
        ("an empty case", {}, ""),
    ):
        got = renderer.plate_check_line(data)
        check(got == want and renderer.report_view(data)["plate_check"] == want, f"{label}: {want!r}", got)
    check("photos" in LINE and "Please verify" in LINE and not any(w in LINE.lower() for w in ("fraud", "wrong")),
          "the line is neutral: it asks to verify, it says nothing is wrong", LINE)


def the_template() -> None:
    print("2. the template")
    source = Path(renderer.TEMPLATES_DIR, "security_incident.html").read_text(encoding="utf-8")
    start = source.index("    {#- The staff chat's plate check")
    end = source.index("{%- endif %}\n", start) + len("{%- endif %}\n")
    env = Environment(autoescape=True)
    env.filters.update(renderer._env.filters)
    without = env.from_string(source[:start] + source[end:])
    same = env.from_string(source)
    for label, data in (("no plate check", case()), ("a check on another plate", case("WXY 1234", {"plate": "TST 4321"})),
                        ("no plate", case(None)), ("an empty case", {})):
        check(html_of(data, same) == html_of(data, without),
              f"{label}: byte for byte as the template without the plate check's block", label)
    html = html_of(case(check_={"plate": "TST 4321", "confirmed": True}))
    at = html.index("Registration No.")
    check(html.count("Plate check:") == 1 and html.index(CONFIRMED) > at and html.index(CONFIRMED) < html.index("Make &amp; Model"),
          "a plate check: one line, under the registration number", html[at:at + 400])
    html = html_of(case("<b>TST</b> 4321", {"plate": "<b>TST</b> 4321", "confirmed": False}))
    check("<b>TST</b>" not in html and "&lt;b&gt;TST&lt;/b&gt; 4321" in html and LINE in html,
          "the plate as typed is escaped; the line prints", html.count("<b>"))


def the_website() -> None:
    print("3. the website: the plate check is the bot's")
    client = TestClient(app, base_url="https://carlink.test")
    user_id = sign_in(client, role="admin")
    htmls: list = []

    def keep(html, path, slot_wait=None):
        htmls.append(html)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"%PDF-1.4 fake\n%%EOF\n")

    with mock.patch.object(renderer, "html_to_pdf", keep):
        r = client.post("/reports", json={"draft": {**case(), "plate_check": {"plate": "TST 4321", "confirmed": True}}})
        check(r.status_code == 200, "a case typed in by hand, a plate check in the browser's copy: saved", r.text)
        rid = r.json()["id"]
        data = client.get(f"/reports/{rid}").json()["data"]
        check("plate_check" not in data and htmls and "Plate check" not in htmls[-1],
              "...without it (and its PDF has no line)", data.get("plate_check"))

        # A case the bot filed with a plate check (the chat's Confirm & save).
        db = SessionLocal()
        try:
            filed = SecurityIncidentDraft.model_validate(case(check_={"plate": "TST 4321", "confirmed": True})).model_dump()
            db.add(Report(id="platecheck01", channel="telegram", reporter_chat_id="6702", data=filed,
                          status="confirmed", photo_paths=[], owner_id=user_id))
            db.commit()
        finally:
            db.close()
        check(filed.get("plate_check") == {"plate": "TST 4321", "confirmed": True},
              "the bot's case: its plate check through the draft model, as filed", filed.get("plate_check"))
        htmls.clear()
        r = client.put("/reports/platecheck01", json={"draft": {"description": "Hit a pole while parking; edited"}})
        data = client.get("/reports/platecheck01").json()["data"]
        check(r.status_code == 200 and data.get("plate_check") == {"plate": "TST 4321", "confirmed": True}
              and htmls and CONFIRMED in htmls[-1] and htmls[-1].count("Plate check:") == 1,
              "an edit on the website: the plate check kept, the PDF rendered after it carries the line", r.text)
        htmls.clear()
        r = client.put("/reports/platecheck01", json={"draft": {"description": "Hit a pole while parking; edited",
                                                                "plate_check": {"plate": "TST 4321", "confirmed": False}}})
        data = client.get("/reports/platecheck01").json()["data"]
        check(r.status_code == 200 and data.get("plate_check") == {"plate": "TST 4321", "confirmed": True}
              and htmls and CONFIRMED in htmls[-1],
              "an edit sending its own plate check: the filed one kept", data.get("plate_check"))
        htmls.clear()
        r = client.put("/reports/platecheck01", json={"draft": {"description": "Hit a pole while parking; edited",
                                                                "vehicle_info": {"plate_number": "WXY 1234"}}})
        data = client.get("/reports/platecheck01").json()["data"]
        check(r.status_code == 200 and data["vehicle_info"]["plate_number"] == "WXY 1234"
              and data.get("plate_check") == {"plate": "TST 4321", "confirmed": True}
              and htmls and "Plate check" not in htmls[-1],
              "a person changes the plate: the PDF has no line (the check stays on the case, as filed)",
              data.get("plate_check"))

        # The website's wizard (api/intake.py): a draft's autosave and its
        # filing never take one from the browser either (the chat's plate
        # check is the light chat's; the wizard's drafts never have one).
        forged = {"plate": "TST 4321", "confirmed": True}
        rid = client.post("/intake").json()["id"]
        data = {**client.get(f"/intake/{rid}").json()["data"], **case(), "plate_check": forged}
        r = client.put(f"/intake/{rid}/data", json={"data": data})
        stored = client.get(f"/intake/{rid}").json()["data"]
        check(r.status_code == 200 and "plate_check" not in stored and stored["vehicle_info"]["plate_number"] == "TST 4321",
              "the wizard's autosave, a plate check in the browser's copy: saved without it", r.text)
        htmls.clear()
        r = client.post(f"/intake/{rid}/finalize", json={"data": {**stored, "plate_check": forged}})
        data = client.get(f"/reports/{rid}").json()["data"]
        check(r.status_code == 200 and "plate_check" not in data and htmls and "Plate check" not in htmls[-1],
              "the wizard's filing, a plate check in the browser's copy: filed without it (no line)", r.text)


def the_ai() -> None:
    print("4. the AI never carries one")
    schema = json.dumps(extraction._response_schema())
    check("plate_check" not in schema and "plate_check" not in json.dumps(SecurityIncidentDraft.model_json_schema()),
          "not in the schema the model is given (nor the model's own)")
    answer = json.dumps({"description": "x", "plate_check": {"plate": "TST 4321", "confirmed": True}})
    draft = extraction._parse_draft(answer)
    check(draft.plate_check is None and "plate_check" not in draft.model_dump(),
          "an answer that had one: dropped at the parse", draft.plate_check)
    check("plate_check" not in SecurityIncidentDraft(description="x").model_dump(),
          "a draft without one: not in its dump (as before M4)")


def cover_sheet(report: dict):
    """The Excel copy's cover sheet."""
    import openpyxl

    from app.rendering.xlsx_export import render_xlsx

    path = Path(_tmp, "plate-check.xlsx")
    render_xlsx(report, str(path), report_id="unsaved", unverified=False)
    return openpyxl.load_workbook(path).worksheets[0]


def cover_rows(report: dict) -> list:
    """The Excel copy's cover sheet, row by row (values only)."""
    return [[cell for cell in row if cell is not None] for row in cover_sheet(report).iter_rows(values_only=True)]


def the_excel() -> None:
    print("5. the Excel copy")
    plain = cover_rows(case())
    stale = cover_rows(case("WXY 1234", {"plate": "TST 4321", "confirmed": True}))
    check(stale == cover_rows(case("WXY 1234")) and not any("Plate check" in str(c) for row in plain for c in row),
          "no plate check (or one about a plate since changed): no line, the sheet as without one")
    rows = cover_rows(case(check_={"plate": "TST 4321", "confirmed": True}))
    at = next(i for i, row in enumerate(rows) if "Registration No." in row)
    check(rows[at + 1] == [CONFIRMED] and rows[:at + 1] + rows[at + 2:] == plain,
          "a plate check: the line right under the registration number, nothing else changed", rows[at:at + 2])
    from app.rendering.xlsx_export import PLATE_CHECK_ROW_HEIGHT

    ws = cover_sheet(case(check_={"plate": "TST 4321", "confirmed": True}))
    cell = next(c for row in ws.iter_rows() for c in row if c.value == CONFIRMED)
    merged = [str(r) for r in ws.merged_cells.ranges if cell.coordinate in r]
    lines_fit = PLATE_CHECK_ROW_HEIGHT / 13  # a 10 pt line is ~13 pt tall
    check(cell.alignment.wrap_text is True and ws.row_dimensions[cell.row].height == PLATE_CHECK_ROW_HEIGHT
          and merged == [f"E{cell.row}:H{cell.row}"] and lines_fit * 61 >= len(CONFIRMED),
          "...wrapped in a row tall enough for all of it (review R2-L5: a merged cell never lets text run on)",
          (cell.alignment.wrap_text, ws.row_dimensions[cell.row].height, merged, len(CONFIRMED)))


def main() -> int:
    the_line()
    the_template()
    the_website()
    the_ai()
    the_excel()
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL PLATE-CHECK PDF CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
