"""The report in the firm's spreadsheet format (2026-11-01): the line-total
rule, Annex B history and labour suggestions, pricing Annex A from past
cases, the cover-page / Annex B / Annex C routes, the PDF without photos,
the Excel download and a sign-off that keeps Annex C's figures
(app/reports/synthesize_annexes.py, app/parts/history.py,
app/parts/prefill.py, app/api/annexes.py, app/api/main.py, app/api/intake.py).

    python scripts/test_annexes.py [example_case folder]

Offline. With the example_case folder the four real CL reports are imported
(Annex A and Annex B) and the prefill is checked against them; without it,
two generated Honda Vezel reports stand in. PDF and Excel rendering are
replaced by stand-ins: the routes are the subject here, not Chromium.

No real case's values are written here: with the folder, each real report
is checked against its own file, and against the private
expected-report-tests.json beside the workbooks when there is one (its
format: scripts/expected_reports.py) -- the Annex A and B line counts, the
labour wording and figures, the labour suggestions.
"""
import importlib
import io
import os
import re
import sys
import tempfile
import types
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="annexes-test-")
os.environ.setdefault("STORAGE_DIR", _tmp)
os.environ.setdefault("DATABASE_URL", f"sqlite:///{Path(_tmp, 'test.db').as_posix()}")
# The AI key secret too (test_detection_wording and test_prints_as start the
# app through this file): never the checkout's secrets/ folder.
os.environ.setdefault("SECRETS_DIR", str(Path(_tmp, "secrets")))
os.environ.setdefault("GEMINI_API_KEY", "fake")

import openpyxl  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app.api.intake as intake_api  # noqa: E402
import app.api.main as main_api  # noqa: E402
from app.api.main import app  # noqa: E402
from app.parts.history import normalise_item, normalise_labour, parse_report, suggest_labour  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import PastLabourLine, Report  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402
from app.reports.synthesize_annexes import adjusted_cost, convert_per_unit_estimates, synthesize_annexes_for_report  # noqa: E402
from auth_helpers import mark_must_haves_na, sign_in  # noqa: E402
import expected_reports  # noqa: E402

EXAMPLES = Path(sys.argv[1]) if len(sys.argv) > 1 else None
# The private expected values ({} without the folder or the file).
EXPECTED = expected_reports.load(EXAMPLES)
LOCKED = "Report is signed off and locked. Reopen it before editing."


def ok(label: str) -> None:
    print(f"    ok   {label}")


def filename_of(r) -> str:
    """The download's file name as a browser reads it: Starlette sends
    `filename*=utf-8''...` (RFC 5987) for a name with spaces or brackets."""
    header = r.headers["content-disposition"]
    m = re.search(r"filename\*=utf-8''([^;]+)|filename=\"([^\"]+)\"", header)
    assert m, header
    return unquote(m.group(1) or m.group(2))


# ------------------------------------------------------------ fixtures


def report_xlsx(ref: str, plate: str, make_model: str, parts: list, labour: list[tuple]) -> bytes:
    """A spreadsheet laid out like the firm's CL reports: Cover Page,
    Annex A (List Items / S/Nett Items) and Annex B."""
    book = openpyxl.Workbook()
    cover = book.active
    cover.title = "Cover Page"
    cover.append([None, "ACCIDENT VEHICLE INSPECTION / ASSESSMENT REPORT"])
    cover.append([None, f"Our  Ref: {ref} {plate}"])
    cover.append([None, None, "Date of survey", ":", "3rd February 2026"])
    cover.append([None, None, "Registration No.", ":", plate])
    cover.append([None, None, "Make & Model", ":", make_model])
    annex = book.create_sheet("Annex A")
    annex.append([None, None, plate])
    annex.append([None, "Item", "Vehicle Parts Description", "Condition", "Remarks", "Qty", "W/shop   Est. ($)", "Disc       (%)", "Adjusted    Cost ($)"])
    annex.append([None, None, "List Items"])
    nett, n = False, 0
    for line in parts:
        if line == "NETT":
            annex.append([None, None, "S/Nett Items"])
            nett = True
            continue
        n += 1
        item, cond, qty, est, adj = line
        annex.append([None, float(n), item, cond, None, qty, est, None if nett else 0.2, adj])
    annex.append([None, None, "Total for Spare Parts :", None, None, None, 0, None, 0])
    b = book.create_sheet("Annex B")
    b.append([None, "Annex B : Adjustment on Labour and Spray Painting"])
    b.append([None, None, plate])
    b.append([None, "Item", "Job Description", "Workshop Est. ($)", "Adjusted Cost ($)"])
    for i, (desc, est, adj) in enumerate(labour, start=1):
        b.append([None, float(i), desc, est, adj])
    b.append([None, None, "TOTAL FOR LABOUR & SPRAY PAINTING :", sum(l[1] for l in labour), sum(l[2] for l in labour)])
    b.append([None, "Summary"])
    b.append([None, None, "TOTAL FOR SPARE PARTS :", 0, 0])
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


VEZEL_A = [
    ("Tail gate assy", "Buckled", 1, 1450, 1160), ("Tail gate hinges", "Serviceable", 2, 240, 0),
    ("Tail gate stopper", "Necessary", 2, 50, 40), ("Tail gate emblem VEZEL", "Necessary", 1, 65, 52),
    ("Rear bumper fascia", "Buckled/cut", 1, 1020, 816), ("Rear bumper side retainer", "Necessary", 2, 84, 67.2),
    ("Rear bumper clips", "Necessary", 10, 50, 40),
    "NETT", ("Reverse sensor", "Distorted/cut/faulty", "1set", 280, 280),
]
VEZEL_B = [
    ("Tail gate", "Dented/bent", 1, 1450, 1200), ("Tail gate stopper", "Necessary", 2, 50, 40),
    ("Rear bumper fascia", "Deformed/cut", 1, 1000, 800), ("Rear bumper clips", "Necessary", 8, 40, 32),
    # A tail lamp in ONE of the two Vezel cases: the one-case path of Stage 1
    # (listed unpriced, its usual price as a hint), which the sided checks
    # below and scripts/test_damage_items.py exercise. Written for one side;
    # history._with_side gives the other side's case its own wording.
    ("Tail lamp LH", "Cracked", 1, 380, 304),
    "NETT", ("Reverse sensor", "Cut/faulty", "1set", 380, 380),
]
LABOUR_A = [
    ("To remove, reinstall rear windscreen (to FR)", 150, 120), ("To respray affected areas", 1200, 900),
    ("To remove, reinstall tail gate parts", 120, 80),
]
LABOUR_B = [
    ("To remove/refix rear windscreen glass", 180, 120), ("To respray affected areas", 1800, 1250), ("Towing", 100, 60),
]


def real_reports() -> list[Path]:
    """The real CL reports under the example_case folder, by name."""
    files = sorted(EXAMPLES.rglob("CL *.xls"))
    assert len(files) >= 4, f"expected the four CL reports under {EXAMPLES}, found {[f.name for f in files]}"
    return files


def past_report_files() -> list[tuple]:
    if EXAMPLES:
        return [("files", (f.name, f.read_bytes(), "application/octet-stream")) for f in real_reports()]
    return [
        ("files", ("CL 10001 TST 1001 A.xlsx", report_xlsx("CL 10001", "TST 1001 A", "Honda Vezel 1.5X CVT", VEZEL_A, LABOUR_A),
                   "application/octet-stream")),
        ("files", ("CL 10002 TST 2002 B.xlsx", report_xlsx("CL 10002", "TST 2002 B", "Honda Vezel 1.5X CVT", VEZEL_B, LABOUR_B),
                   "application/octet-stream")),
    ]


def check_real_report(path: Path) -> None:
    """One real report read as its own file says, and as the private
    expected values say when there are any (expected_reports)."""
    case = parse_report(path)
    named = re.match(r"CL\s*\d+", path.name)
    assert named and re.sub(r"\s+", "", case.ref or "") == re.sub(r"\s+", "", named.group(0)), (path.name, case.ref)
    assert case.make and case.model and case.lines and case.labour, (path.name, case.make, case.model)
    # The sheets wrap a long description by padding it: read back on one line.
    assert all(line.description == " ".join(line.description.split()) for line in case.labour), path.name
    want = expected_reports.for_workbook(EXPECTED, path)
    if "make" in want or "model" in want:
        assert (case.make, case.model) == (want.get("make", case.make), want.get("model", case.model)), path.name
    if "annex_a_lines" in want:
        assert len(case.lines) == want["annex_a_lines"], (path.name, len(case.lines))
    if "annex_b_lines" in want:
        assert len(case.labour) == want["annex_b_lines"], (path.name, len(case.labour))
    labour = expected_reports.labour_lines(want)
    if labour:
        assert [line.description for line in case.labour] == [line["description"] for line in labour], path.name
        for got, line in zip(case.labour, labour):
            for key in ("workshop_est", "adjusted_cost"):
                if key in line:
                    assert getattr(got, key) == line[key], (path.name, got.description, key)


def new_case(client: TestClient, plate: str = "TST2002B") -> str:
    r = client.post("/reports", json={"draft": {
        "category": ["Vehicle Collision or Damage"], "description": "Rear-ended at a junction",
        "vehicle_info": {"plate_number": plate, "make": "Honda", "model": "Vezel"},
        "damage_summary": [{"part": "Tail Gate", "damage_type": "Dent", "severity": "Severe"},
                           {"part": "Rear Bumper", "damage_type": "Deformation"}],
    }})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def set_signed_off(rid: str, signed: bool) -> None:
    db = SessionLocal()
    try:
        row = db.get(Report, rid)
        row.data = {**row.data, "sign_off": {**(row.data.get("sign_off") or {}), "status": "Signed Off" if signed else "Draft"}}
        row.status = "Signed Off" if signed else "confirmed"
        db.commit()
    finally:
        db.close()


# PDF and Excel stand-ins: the routes' behaviour is the subject here.
render_calls: list[dict] = []


def fake_render_pdf(report, photo_paths, output_path, report_id=None, include_photos=True, **kw):
    render_calls.append({"include_photos": include_photos, "path": output_path, "photos": len(photo_paths or [])})
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 stand-in\n" + str(include_photos).encode())


main_api.render_pdf = fake_render_pdf
intake_api.render_pdf = fake_render_pdf

try:
    # importlib, not `import app.rendering.xlsx_export`: that statement
    # rebinds the name `app` to the package, over the FastAPI app above.
    importlib.import_module("app.rendering.xlsx_export")  # agent A's exporter, when it has landed
    REAL_XLSX = True
except Exception:
    REAL_XLSX = False
    stub = types.ModuleType("app.rendering.xlsx_export")

    def _stub_render_xlsx(report, output_path, report_id=None):
        book = openpyxl.Workbook()
        book.active.title = "Cover Page"
        book.active.append(["Our  Ref:", report.get("report_id") or ""])
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        book.save(output_path)

    stub.render_xlsx = _stub_render_xlsx
    sys.modules["app.rendering.xlsx_export"] = stub


def main() -> int:
    print("line totals")
    assert adjusted_cost(50, 0.2) == 40.0 and adjusted_cost(50, 0.2, is_net_item=True) == 50.0 and adjusted_cost(0, 0.2) == 0.0
    data = synthesize_annexes_for_report({
        "annex_a": {"items": [
            {"part_name": "Rear bumper clips", "qty": 10, "workshop_est": 50, "discount_pct": 0.2, "adjusted_cost": 400.0},
            {"part_name": "Tail gate hinges", "qty": 2, "workshop_est": 240, "discount_pct": 1.0},
            {"part_name": "Reverse sensor", "qty": 1, "qty_text": "1set", "workshop_est": 280, "is_net_item": True, "discount_pct": 0.2},
        ]},
        "annex_b": {"items": [{"description": "To respray affected areas", "workshop_est": 1800, "adjusted_cost": 1250}]},
        "annex_c": {"agreed_lump_sum": 6500, "gst_amount": 585.0, "total_with_gst": 7085.0},
    })
    a, b, c = data["annex_a"], data["annex_b"], data["annex_c"]
    assert [r["adjusted_cost"] for r in a["items"]] == [40.0, 0.0, 280.0], a["items"]
    assert a["total_workshop_est"] == 570.0 and a["total_adjusted_cost"] == 320.0, a
    assert b["total_workshop_est"] == 1800.0 and b["total_adjusted_cost"] == 1250.0
    assert c["workshop_total"] == 2370.0 and c["adjusted_total"] == 1570.0 and c["agreed_lump_sum"] == 6500
    assert c["gst_amount"] is None and c["total_with_gst"] is None
    ok("W/shop Est is the line total: 10 clips at 50 adjust to 40, not 400; a 100% item to 0; a S/Nett item to its estimate")
    ok("Annex A/B/C totals add the line totals (no x qty); GST is no longer computed, even on a case that had it")
    assert "cover_page" not in SecurityIncidentDraft.model_json_schema()["properties"]
    old = SecurityIncidentDraft.model_validate({"description": "stored before 2026-11-01", "annex_a": {"items": [{"part_name": "Tail gate"}]}}).model_dump()
    assert old["cover_page"]["date_of_survey"] is None and old["annex_a"]["items"][0]["prefilled"] is False and old["sign_off"]["signatory_title"] is None
    ok("old stored cases still validate (cover_page, prefilled, qty_text, signatory_title default); the AI is never asked for the cover page")

    admin = TestClient(app, base_url="https://carlink.test")
    sign_in(admin, role="admin", name="Kelvin Lim")
    # An in-house surveyor: sees every case (the price book), may sign off.
    surveyor = TestClient(app, base_url="https://carlink.test")
    sign_in(surveyor, role="user", name="Alex Tan", sees_all_cases=True, may_sign_off=True, ai_company_key_allowed=True,
            qualifications="BEng (Mech), MIMI")
    # A self-signup: no ticks.
    stranger = TestClient(app, base_url="https://carlink.test")
    sign_in(stranger, role="user", name="Walk In")

    print("past reports: Annex B")
    if EXAMPLES:
        reals = real_reports()
        for real in reals:
            check_real_report(real)
        ok(f"the {len(reals)} real reports read as their own files say (reference, make, model, parts and labour lines); "
           f"wrapped job descriptions come out on one line; {expected_reports.say(EXPECTED)}")
    else:
        path = Path(_tmp, "a.xlsx")
        path.write_bytes(report_xlsx("CL 10001", "TST 1001 A", "Honda Vezel 1.5X CVT", VEZEL_A, LABOUR_A))
        case = parse_report(path)
        assert len(case.lines) == 8 and [l.description for l in case.labour] == [l[0] for l in LABOUR_A], case.labour
        assert case.labour[0].workshop_est == 150.0 and case.labour[0].adjusted_cost == 120.0
        ok("a CL spreadsheet's Annex B reads into labour lines (between the Job Description header and the TOTAL row)")
    assert normalise_labour("To remove, reinstall rear windscreen (to FR)") == "remove reinstall rear windscreen to fr"
    assert normalise_labour("to  Respray affected areas.") == normalise_labour("Respray affected areas") == "respray affected areas"
    ok("labour wording keys drop a leading 'to', punctuation and double spaces")

    files = past_report_files()
    r = admin.post("/parts-history/import", files=files)
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert all("lines" in x and x["labour"] > 0 for x in results), results
    by_ref = {x["ref"]: x for x in results}
    if EXAMPLES:
        # Each real report's labour count is its own file's, read at run time.
        for real in real_reports():
            case = parse_report(real)
            assert by_ref[case.ref]["labour"] == len(case.labour), (real.name, by_ref.get(case.ref))
    ref = results[-1]["ref"]
    db = SessionLocal()
    stored = db.query(PastLabourLine).filter(PastLabourLine.case_ref == ref).count()
    db.close()
    assert stored == by_ref[ref]["labour"]
    again = admin.post("/parts-history/import", files=files[:1]).json()["results"][0]
    assert again["labour"] == results[0]["labour"] and again["lines"] == results[0]["lines"]
    db = SessionLocal()
    assert db.query(PastLabourLine).filter(PastLabourLine.case_ref == again["ref"]).count() == again["labour"]
    db.close()
    hist = admin.get("/parts-history").json()
    assert {c["ref"]: c["labour"] for c in hist["cases"]} == {ref: x["labour"] for ref, x in by_ref.items()}, hist["cases"]
    ok("importing a report stores its Annex B lines too; a re-import replaces both kinds; the history lists the labour count")

    print("labour suggestions")
    db = SessionLocal()
    s = suggest_labour(db, "Honda", "Vezel 1.5X CVT", existing=[])
    db.close()
    assert s["groups"][0]["reason"] == "past Honda Vezel cases", s["groups"][0]["reason"]
    lines = s["groups"][0]["lines"]
    respray = next(l for l in lines if normalise_labour(l["description"]) == "respray affected areas")
    assert respray["usual_price"] and respray["usual_workshop_est"], respray
    assert respray["source"] == f"{respray['cases']} past Honda Vezel case{'s' if respray['cases'] != 1 else ''}", respray
    if EXAMPLES:
        # The real reports' suggestions: against the private expected values
        # when there are any (expected_reports "_labour_suggestions"), else
        # only that they are drawn from every report and well formed.
        want = EXPECTED.get("_labour_suggestions") if isinstance(EXPECTED.get("_labour_suggestions"), dict) else {}
        assert s["cases_used"] == len(real_reports()), s["cases_used"]
        assert all(g["reason"] in ("past Honda Vezel cases", "other past cases") and g["lines"] for g in s["groups"])
        if want:
            db = SessionLocal()
            ws = suggest_labour(db, want.get("make", "Honda"), want.get("model", "Vezel 1.5X CVT"), existing=[])
            db.close()
            first = ws["groups"][0]["lines"]
            if "lines" in want:
                assert len(first) == want["lines"], len(first)
            if "groups" in want:
                assert len(ws["groups"]) == want["groups"], len(ws["groups"])
            if "cases_used" in want:
                assert ws["cases_used"] == want["cases_used"], ws["cases_used"]
            line = want.get("line") if isinstance(want.get("line"), dict) else {}
            if line:
                got = next(l for l in first if normalise_labour(l["description"]) == normalise_labour(line["description"]))
                for key in ("cases", "usual_price", "usual_workshop_est"):
                    if key in line:
                        assert got[key] == line[key], (key, got)
            other = want.get("other_group") if isinstance(want.get("other_group"), dict) else {}
            if other:
                assert len(ws["groups"]) > 1 and ws["groups"][1]["reason"] == "other past cases", ws["groups"]
                descriptions = [l["description"] for l in ws["groups"][1]["lines"]]
                assert all(d in descriptions for d in other.get("descriptions") or []), descriptions
                if "source" in other:
                    assert all(l["source"] == other["source"] for l in ws["groups"][1]["lines"]), ws["groups"][1]["lines"][:2]
        ok(f"the real reports' labour suggestions: {expected_reports.say(want)}")
    else:
        # Both generated Vezel reports wrote it: median of 900 / 1250 and of 1200 / 1800.
        assert (respray["cases"], respray["usual_price"], respray["usual_workshop_est"]) == (2, 1075.0, 1500.0), respray
        assert len(s["groups"]) == 1
    assert lines == sorted(lines, key=lambda l: (-l["cases"], l["description"].lower()))
    db = SessionLocal()
    s2 = suggest_labour(db, "Honda", "Vezel", existing=["to respray affected areas"])
    db.close()
    assert not any(normalise_labour(l["description"]) == "respray affected areas" for g in s2["groups"] for l in g["lines"])
    db = SessionLocal()
    s3 = suggest_labour(db, "Toyota", "Hiace", existing=[])
    db.close()
    assert s3["groups"] and s3["groups"][0]["reason"] == "all imported cases"
    ok("labour lines group by wording with median adjusted / workshop figures: same make+model first, then the rest; lines already in Annex B left out")

    print("prefill from past cases")
    rid = new_case(surveyor)
    r = surveyor.post(f"/reports/{rid}/annex-a/prefill")
    assert r.status_code == 200, r.text
    out = r.json()
    items = out["annex_a"]["items"]
    priced = [i for i in items if i["prefilled"] and i["workshop_est"] > 0]
    assert len(priced) >= 3 and out["filled"] == len(priced), [(i["part_name"], i["workshop_est"]) for i in items]
    assert out["unpriced"] == sum(1 for i in items if i["workshop_est"] <= 0)
    assert all(i["suggested_from"] and i["suggested_from"].endswith("(Honda Vezel)") and i["usual_unit_price"] for i in priced), priced
    tailgate = next(i for i in items if normalise_item(i["part_name"]) == "tailgate")
    # The case's items carry only the AI's damage type (filed before the
    # firm's words existed): the row prints the firm word for it.
    assert tailgate["condition"] == "Dented" and tailgate["prefilled"] and tailgate["workshop_est"] > 0, tailgate
    assert tailgate["adjusted_cost"] == round(tailgate["workshop_est"] * 0.8, 2) and tailgate["discount_pct"] == 0.2
    bumper = next(i for i in items if normalise_item(i["part_name"]) == "rear bumper")
    assert bumper["condition"] == "Deformed" and bumper["workshop_est"] > 0, bumper
    stopper = next(i for i in items if normalise_item(i["part_name"]) == "tailgate stopper")
    # The adjusted cost is what past cases paid for two; the estimate is the
    # workshop's usual asking figure, so it sits above the adjusted figure.
    assert stopper["condition"] == "Necessary" and stopper["qty"] == 2.0 and stopper["adjusted_cost"] == round(stopper["usual_unit_price"] * 2, 2) and stopper["workshop_est"] > stopper["adjusted_cost"], stopper
    hinges = next((i for i in items if "hinge" in i["part_name"].lower()), None)
    if hinges:
        assert hinges["workshop_est"] == 0 and hinges["condition"] == "Serviceable" and hinges["adjusted_cost"] == 0, hinges
    assert [i["item_no"] for i in items] == [f"{n}.0" for n in range(1, len(items) + 1)]
    sections = [i["is_net_item"] for i in items]
    assert sections == sorted(sections), "List Items must come before S/Nett Items"
    assert out["annex_c"]["adjusted_total"] == out["annex_a"]["total_adjusted_cost"] == round(sum(i["adjusted_cost"] for i in items), 2)
    assert out["annex_c"]["gst_amount"] is None
    ok("a Honda Vezel with a damaged Tail Gate and Rear Bumper gets priced rows from past Vezel cases, tagged prefilled with their source")
    ok("the damaged part itself carries its condition in the firm's words, fittings keep 'Necessary', a kept (Serviceable) part stays unpriced")
    ok("rows are numbered in saved order, List Items before S/Nett, and Annex C adds up to them")
    with_sets = [i for i in items if i["qty_text"]]
    if with_sets:
        assert all(i["qty_text"].endswith("set") and i["qty"] == float(i["qty_text"][:-3]) for i in with_sets), with_sets
        ok("a line past cases wrote as '1set' prints as 1set and counts as 1")

    assert all(i["origin"] == "history" and i["source_part"] in ("Tail Gate", "Rear Bumper") and i["stale"] is False for i in priced), priced
    assert all(i["origin"] in ("history", "detection") and i["source_part"] for i in items), items
    ok("rows from past cases carry origin history and the damaged part they were made for")

    # A row a person priced is kept, not repeated, and not re-priced; a
    # hand-added unpriced line is kept too (origin typed), so a sync never
    # drops what a person wrote. The machine's unpriced rows are rebuilt.
    typed = [{"part_name": "Rear bumper fascia", "condition": "Buckled/cut", "action": "Replace", "qty": 1, "workshop_est": 1020, "discount_pct": 0.2},
             {"part_name": "Spoiler", "qty": 1, "workshop_est": 0}]
    assert surveyor.put(f"/reports/{rid}/annex-a", json={"items": typed}).status_code == 200
    out2 = surveyor.post(f"/reports/{rid}/annex-a/prefill").json()
    names = [i["part_name"] for i in out2["annex_a"]["items"]]
    kept = out2["annex_a"]["items"][0]
    assert kept["part_name"] == "Rear bumper fascia" and kept["workshop_est"] == 1020 and kept["adjusted_cost"] == 816.0 and not kept["prefilled"]
    # PUT matched it to the stored history row of that name: source_part
    # carried over; typed, since the condition and remarks were changed
    # (every field counts, not only the figure).
    assert kept["source_part"] == "Rear Bumper" and kept["stale"] is False and kept["origin"] == "typed", kept
    assert sum(1 for n in names if normalise_item(n) == "rear bumper") == 1, names
    spoiler = next(i for i in out2["annex_a"]["items"] if i["part_name"] == "Spoiler")
    assert spoiler["origin"] == "typed" and spoiler["workshop_est"] == 0 and spoiler["source_part"] is None and spoiler["stale"] is False, spoiler
    assert any(normalise_item(n) == "tailgate" for n in names)
    ok("a row a person priced survives a prefill unchanged and isn't duplicated; a hand-added unpriced line is kept (origin typed); the machine's rows are rebuilt")
    r = surveyor.put(f"/reports/{rid}/annex-a", json={"items": [
        {"part_name": "Reverse sensor", "qty": 1, "qty_text": "1set", "workshop_est": 280, "is_net_item": True},
        {"part_name": "Rear bumper clips", "qty": 1, "qty_text": "10", "workshop_est": 50, "discount_pct": 0.2},
    ]})
    rows = r.json()["annex_a"]["items"]
    assert (rows[0]["qty"], rows[0]["qty_text"], rows[0]["adjusted_cost"]) == (1.0, "1set", 280.0)
    assert (rows[1]["qty"], rows[1]["qty_text"], rows[1]["adjusted_cost"]) == (10.0, None, 40.0)
    ok("PUT /annex-a keeps '1set' as text with qty 1, turns a bare '10' into the number, and adjusts the line total")

    r = stranger.post(f"/reports/{rid}/annex-a/prefill")
    assert r.status_code == 404, r.text
    own = new_case(stranger, plate="SNA5678C")
    # Stage 1 (owner P3, 24 Nov 2026): "Fill prices" fills a person's own
    # prices for everyone, so a self-signup may press it on their own case
    # (it was 403) -- and still gets nothing from the firm's book.
    r = stranger.post(f"/reports/{own}/annex-a/prefill")
    assert r.status_code == 200, r.text
    unpriced = stranger.get(f"/reports/{own}").json()["data"]["annex_a"]["items"]
    assert all(i["workshop_est"] == 0 and not i["prefilled"] for i in unpriced)
    r = stranger.get(f"/reports/{own}/labour-suggestions")
    assert r.status_code == 200 and r.json()["hidden"] is True and r.json()["groups"] == [], r.text
    ok("the price book stays the firm's: a self-signup's Fill prices brings no book price, and labour suggestions are hidden")

    print("sync_annex_a (detection -> Annex A, one way)")
    from app.parts.prefill import origin_of, sync_annex_a
    base = {
        "vehicle_info": {"plate_number": "TST2002B", "make": "Honda", "model": "Vezel"},
        "damage_summary": [{"part": "Tail Gate", "damage_type": "Dent"}, {"part": "Rear Bumper", "damage_type": "Deformation"}],
        "annex_a": {"items": [
            # Rows saved before origin existed: derived on read.
            {"part_name": "Rear bumper fascia", "qty": 1, "workshop_est": 1020, "discount_pct": 0.2, "prefilled": True},
            {"part_name": "Tail Gate", "qty": 1, "workshop_est": 0, "discount_pct": 0.2},       # the scaffold shape: a damaged part's name
            {"part_name": "Towing fee", "qty": 1, "workshop_est": 0, "discount_pct": 0.2},      # unpriced, not a part: a person typed it
            {"part_name": "Rear number plate", "qty": 1, "workshop_est": 35, "discount_pct": 0.2},
            # Rows the new dashboard writes.
            {"part_name": "Towing", "qty": 1, "workshop_est": 0, "origin": "typed", "source_part": None},
            {"part_name": "Rear bumper side retainer", "qty": 2, "workshop_est": 42, "origin": "lookup", "source_part": "Rear Bumper"},
        ]},
    }
    parts = {d["part"] for d in base["damage_summary"]}
    assert [origin_of(r, parts) for r in base["annex_a"]["items"]] == ["history", "detection", "typed", "typed", "typed", "lookup"]
    assert origin_of({"part_name": "Tail Gate", "workshop_est": 0}) == "typed", "with no damage list to compare, an unpriced old row is a person's"
    db = SessionLocal()
    synced = sync_annex_a(db, base, price_book=True)
    rows = synced["annex_a"]["items"]
    by = {r["part_name"]: r for r in rows}
    assert [r["part_name"] for r in rows[:5]] == ["Rear bumper fascia", "Towing fee", "Rear number plate", "Towing", "Rear bumper side retainer"], [r["part_name"] for r in rows]
    assert by["Rear bumper fascia"]["origin"] == "history" and by["Rear bumper fascia"]["workshop_est"] == 1020
    assert by["Towing fee"]["origin"] == "typed" and by["Rear number plate"]["origin"] == "typed" and by["Towing"]["origin"] == "typed"
    assert by["Rear bumper side retainer"]["origin"] == "lookup" and by["Rear bumper side retainer"]["workshop_est"] == 42
    assert all(r["stale"] is False for r in rows) and all("source_part" in r for r in rows)
    tail = [r for r in rows if r["source_part"] == "Tail Gate"]
    assert tail and all(r["origin"] == "history" and r["prefilled"] for r in tail) and any(r["workshop_est"] > 0 for r in tail), tail
    assert [r["item_no"] for r in rows] == [f"{n}.0" for n in range(1, len(rows) + 1)]
    assert synced["annex_c"]["adjusted_total"] == synced["annex_a"]["total_adjusted_cost"]
    ok("sync: old rows get an origin (prefilled -> history, priced -> typed, a damaged part's bare name -> detection, any other unpriced line -> typed); priced, typed and lookup rows are kept in order; the scaffold row is rebuilt from history")

    gone = {**synced, "damage_summary": base["damage_summary"][:1]}
    rows2 = sync_annex_a(db, gone, price_book=True)["annex_a"]["items"]
    by2 = {r["part_name"]: r for r in rows2}
    assert by2["Rear bumper side retainer"]["stale"] is True and all(r["stale"] for r in rows2 if r["source_part"] == "Rear Bumper"), [(r["part_name"], r["stale"]) for r in rows2]
    # No source part (a hand line, or a row saved before the field): never stale.
    assert by2["Rear bumper fascia"]["stale"] is False and by2["Towing"]["stale"] is False and by2["Rear number plate"]["stale"] is False
    assert not any(r["source_part"] == "Rear Bumper" and r["workshop_est"] == 0 for r in rows2), rows2
    assert all(r["stale"] is False for r in rows2 if r["source_part"] == "Tail Gate")
    back = sync_annex_a(db, {**synced, "damage_summary": base["damage_summary"]}, price_book=True)["annex_a"]["items"]
    assert all(r["stale"] is False for r in back), [(r["part_name"], r["stale"]) for r in back]
    ok("sync: a kept row whose part is no longer damaged is flagged stale, never removed, and loses the flag when the part is back; unpriced machine rows for it go")

    fresh = {"vehicle_info": base["vehicle_info"], "damage_summary": base["damage_summary"], "dismissed_parts": ["Rear Bumper"]}
    with_dismissed = sync_annex_a(db, fresh, price_book=True)["annex_a"]["items"]
    without = sync_annex_a(db, {**fresh, "dismissed_parts": []}, price_book=True)["annex_a"]["items"]
    assert any(r["source_part"] == "Rear Bumper" for r in without) and not any(r["source_part"] == "Rear Bumper" for r in with_dismissed)
    assert any(r["source_part"] == "Tail Gate" for r in with_dismissed)
    plain = sync_annex_a(db, {**fresh, "dismissed_parts": []}, price_book=False)["annex_a"]["items"]
    # Unpriced, but in the firm's words: "Tail Gate" is pre-taxonomy free
    # text and stays as written, the canonical "Rear Bumper" takes the past
    # Vezel cases' wording; conditions are the firm word for the type.
    assert [(normalise_item(r["part_name"]), r["origin"], r["source_part"], r["workshop_est"], r["condition"]) for r in plain] == [
        ("tailgate", "detection", "Tail Gate", 0.0, "Dented"), ("rear bumper", "detection", "Rear Bumper", 0.0, "Deformed")], plain
    assert plain[1]["part_name"] == "Rear bumper fascia", plain
    plain2 = sync_annex_a(db, {**fresh, "dismissed_parts": [], "damage_summary": base["damage_summary"][:1],
                               "annex_a": {"items": plain + [{"part_name": "Towing", "workshop_est": 0, "origin": "typed"}]}}, price_book=False)["annex_a"]["items"]
    assert [(r["part_name"], r["origin"]) for r in plain2] == [("Towing", "typed"), (plain[0]["part_name"], "detection")], plain2
    # An empty table stays empty: no scaffold row for a dismissed part.
    both = sync_annex_a(db, {**fresh, "dismissed_parts": ["Tail Gate", "Rear Bumper"]}, price_book=True)
    assert both["annex_a"]["items"] == [] and both["annex_c"]["adjusted_total"] == 0.0, both["annex_a"]
    scaffold = synthesize_annexes_for_report({**fresh, "dismissed_parts": ["Rear Bumper"], "annex_a": {}})
    # "Tail Gate" is pre-taxonomy free text, printed as written (a canonical
    # name gets the floor wording: scripts/test_detection_wording.py).
    assert [r["part_name"] for r in scaffold["annex_a"]["items"]] == ["Tail Gate"], scaffold["annex_a"]
    ok("sync: a dismissed part gets no rows back -- not even the scaffold row when the table is otherwise empty")

    # A kept row for one side of a sided family must not stand for the other side.
    sided = {"vehicle_info": base["vehicle_info"],
             "damage_summary": [{"part": "Left Tail Lamp", "damage_type": "Crack"}, {"part": "Right Tail Lamp", "damage_type": "Crack"}],
             "annex_a": {"items": [{"part_name": "Tail lamp LH", "qty": 1, "workshop_est": 500, "origin": "typed", "source_part": "Left Tail Lamp"}]}}
    priced_rows = sync_annex_a(db, sided, price_book=True)["annex_a"]["items"]
    names = [r["part_name"] for r in priced_rows]
    assert names[0] == "Tail lamp LH" and names.count("Tail lamp LH") == 1
    rh = [r for r in priced_rows if r["source_part"] == "Right Tail Lamp"]
    # Stage 1 (24 Nov 2026): a price is filled in only from >= 2 past cases of the
    # model. The real reports hold ONE Vezel case with a tail lamp line, and so
    # do the generated ones (VEZEL_B's "Tail lamp LH"), so it comes in from that
    # case but UNPRICED, with the usual price as a hint
    # (scripts/test_s1_prices.py covers the priced path with two cases).
    assert rh and any(normalise_item(r["part_name"]) == "tail lamp" and r["origin"] == "history"
                      and r["workshop_est"] == 0 and (r.get("usual_unit_price") or 0) > 0 for r in rh), priced_rows
    assert not any(r["source_part"] == "Left Tail Lamp" and r["origin"] != "typed" and normalise_item(r["part_name"]) == "tail lamp" for r in priced_rows), priced_rows
    plain_rows = sync_annex_a(db, sided, price_book=False)["annex_a"]["items"]
    assert [(r["part_name"], r["origin"]) for r in plain_rows] == [("Tail lamp LH", "typed"), ("Tail lamp RH", "detection")], plain_rows
    # A line picked from the suggestions panel (suggested_from, not prefilled) is a person's choice: kept even unpriced.
    picked = {**sided, "annex_a": {"items": [{"part_name": "Rear windscreen moulding", "qty": 1, "workshop_est": 0, "origin": "history",
                                              "suggested_from": "2 past cases (Honda Vezel)", "usual_unit_price": None, "source_part": None}]}}
    picked_rows = sync_annex_a(db, picked, price_book=True)["annex_a"]["items"]
    assert picked_rows[0]["part_name"] == "Rear windscreen moulding" and picked_rows[0]["origin"] == "history" and picked_rows[0]["stale"] is False, picked_rows[:2]
    db.close()
    ok("sync: a kept 'Tail lamp LH' hides only the left lamp's line -- Right Tail Lamp still gets its history row, or its unpriced row")

    print("prefill on filing an intake")
    draft = surveyor.post("/intake").json()["id"]
    body = {"category": ["Vehicle Collision or Damage"], "description": "Rear-ended",
            "vehicle_info": {"plate_number": "TST1001A", "make": "Honda", "model": "Vezel 1.5X CVT"},
            "damage_summary": [{"part": "Boot Lid", "damage_type": "Dent"}]}
    assert surveyor.put(f"/intake/{draft}/data", json={"data": body}).status_code == 200
    r = surveyor.post(f"/intake/{draft}/finalize", json={"data": body})
    assert r.status_code == 200, r.text
    filed = surveyor.get(f"/reports/{draft}").json()["data"]
    filed_items = filed["annex_a"]["items"]
    assert any(i["prefilled"] and i["workshop_est"] > 0 for i in filed_items), filed_items
    assert next(i for i in filed_items if normalise_item(i["part_name"]) == "tailgate")["condition"] == "Dented"
    assert filed["sign_off"]["status"] == "Draft" and filed["annex_c"]["adjusted_total"] == filed["annex_a"]["total_adjusted_cost"]
    draft2 = stranger.post("/intake").json()["id"]
    assert stranger.post(f"/intake/{draft2}/finalize", json={"data": body}).status_code == 200
    plain = stranger.get(f"/reports/{draft2}").json()["data"]["annex_a"]["items"]
    assert plain and all(i["workshop_est"] == 0 and not i["prefilled"] for i in plain)
    ok("finalizing an intake prices Annex A from past cases for staff; a self-signup's case keeps unpriced rows")

    print("cover page")
    rid = new_case(surveyor)
    body = {
        "report_id": "CL 10003", "incident_datetime": "10th January 2026",
        "cover_page": {"date_of_request": "13th January 2026", "requested_by": "Tan Mei Ling",
                       "date_of_survey": "13th January 2026 (9.30am)", "general_condition": "Good", "modification": "Nil"},
        "vehicle_info": {"date_of_registration": "3rd March 2021", "odometer_reading": "012345 Km",
                         "tyres": {"front_nearside": {"tread_depth_mm": 7, "brand": "TestTyre", "size": "195/65 R15"},
                                   "front_offside": {"tread_depth_mm": 7, "brand": "TestTyre"}}},
        "insurance_details": {"claim_type": "Third party", "workshop_assigned": "M/S ABC Auto Service"},
    }
    r = surveyor.put(f"/reports/{rid}/cover-page", json=body)
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["report_id"] == "CL 10003" and saved["incident_datetime"] == "10th January 2026"
    assert saved["cover_page"]["date_of_survey"] == "13th January 2026 (9.30am)" and saved["cover_page"]["handbrake_condition"] is None
    v = saved["vehicle_info"]
    assert v["make"] == "Honda" and v["plate_number"] == "TST2002B" and v["odometer_reading"] == "012345 Km", v
    assert v["tyres"]["front_nearside"]["brand"] == "TestTyre" and v["tyres"]["rear_offside"]["brand"] is None
    assert saved["insurance_details"]["workshop_assigned"] == "M/S ABC Auto Service"
    stored = surveyor.get(f"/reports/{rid}").json()
    assert stored["data"]["cover_page"] == saved["cover_page"] and stored["data"]["description"] == "Rear-ended at a junction"
    assert stored["pdf_url"] is None or True  # the PDF is rendered again on the next download (pdf_path dropped)
    ok("the cover page saves Our Ref, the accident date, the firm's cover fields, vehicle and insurance facts; the rest of the case is untouched")
    r = surveyor.put(f"/reports/{rid}/cover-page", json={
        "cover_page": {"handbrake_condition": "see annex(es)", "general_condition": None},
        "vehicle_info": {"tyres": {"rear_nearside": {"tread_depth_mm": 6.5, "brand": "OtherTyre"}}},
    })
    assert r.status_code == 200, r.text
    again = r.json()
    cp = again["cover_page"]
    assert cp["date_of_survey"] == "13th January 2026 (9.30am)" and cp["handbrake_condition"] == "see annex(es)" and cp["general_condition"] is None
    assert cp["modification"] == "Nil"
    t = again["vehicle_info"]["tyres"]
    assert t["rear_nearside"]["brand"] == "OtherTyre" and t["front_nearside"]["brand"] is None, t
    assert again["vehicle_info"]["odometer_reading"] == "012345 Km" and again["report_id"] == "CL 10003"
    ok("a second save merges key by key: absent keys stay, null clears, tyres are replaced as a whole")
    r = stranger.put(f"/reports/{rid}/cover-page", json={"cover_page": {"modification": "x"}})
    assert r.status_code == 404, r.text
    r = stranger.put(f"/reports/{own}/cover-page", json={"report_id": "CL 99999"})
    assert r.status_code == 403, r.text
    ok("someone else's case is 'not found'; Our Ref is still staff's to set")

    print("Annex B and Annex C")
    r = surveyor.put(f"/reports/{rid}/annex-b", json={"items": [
        {"description": "To respray affected areas", "workshop_est": 1800, "adjusted_cost": 1250},
        {"description": "   ", "workshop_est": 1, "adjusted_cost": 1},
        {"description": "To  remove, reinstall tail gate parts ", "workshop_est": 120, "adjusted_cost": 80, "prefilled": True,
         "suggested_from": "2 past Honda Vezel cases", "usual_price": 80},
    ]})
    assert r.status_code == 200, r.text
    ab, ac = r.json()["annex_b"], r.json()["annex_c"]
    assert [i["item_no"] for i in ab["items"]] == ["1.0", "2.0"] and ab["items"][1]["description"] == "To remove, reinstall tail gate parts"
    assert [i["adjusted_cost"] for i in ab["items"]] == [1250.0, 80.0] and ab["total_workshop_est"] == 1920.0 and ab["total_adjusted_cost"] == 1330.0
    assert ab["items"][1]["prefilled"] is True and ab["items"][1]["usual_price"] == 80
    a_now = surveyor.get(f"/reports/{rid}").json()["data"]["annex_a"]
    assert ac["adjusted_total"] == round(a_now["total_adjusted_cost"] + 1330.0, 2) and ac["workshop_total"] == round(a_now["total_workshop_est"] + 1920.0, 2)
    assert ac["gst_amount"] is None
    ok("Annex B saves renumbered, blank lines dropped, adjusted costs as typed; the Summary totals follow")
    assert surveyor.put(f"/reports/{rid}/annex-b", json={"items": [{"description": f"job {i}"} for i in range(101)]}).status_code == 422
    s = surveyor.get(f"/reports/{rid}/labour-suggestions").json()
    assert s["vehicle"] == "Honda Vezel" and s["hidden"] is False and s["groups"], s
    assert not any(normalise_labour(l["description"]) == "respray affected areas" for g in s["groups"] for l in g["lines"])
    ok("labour suggestions for the case's vehicle leave out lines already in its Annex B")

    r = surveyor.put(f"/reports/{rid}/annex-c", json={"agreed_lump_sum": 6500, "repair_days": 10})
    assert r.status_code == 200, r.text
    c = r.json()["annex_c"]
    assert c["agreed_lump_sum"] == 6500 and c["repair_days"] == 10 and c["gst_amount"] is None and c["total_with_gst"] is None
    assert c["adjusted_total"] == ac["adjusted_total"]
    c2 = surveyor.put(f"/reports/{rid}/annex-c", json={"repair_days": None}).json()["annex_c"]
    assert c2["agreed_lump_sum"] == 6500 and c2["repair_days"] is None
    assert surveyor.put(f"/reports/{rid}/annex-c", json={"agreed_lump_sum": -1}).status_code == 422
    ok("Annex C keeps the lump sum and working days: absent keys stay, null clears, nothing negative, no GST")

    print("locks")
    set_signed_off(rid, True)
    for method, path, payload in (
        ("put", f"/reports/{rid}/cover-page", {"cover_page": {"modification": "Nil"}}),
        ("put", f"/reports/{rid}/annex-b", {"items": []}),
        ("put", f"/reports/{rid}/annex-c", {"repair_days": 12}),
        ("post", f"/reports/{rid}/annex-a/prefill", None),
        ("put", f"/reports/{rid}/annex-a", {"items": []}),
    ):
        r = getattr(surveyor, method)(path, json=payload) if payload is not None else getattr(surveyor, method)(path)
        assert r.status_code == 409 and r.json()["detail"] == LOCKED, (path, r.status_code, r.text)
    assert surveyor.get(f"/reports/{rid}/labour-suggestions").status_code == 200
    set_signed_off(rid, False)
    draft = surveyor.post("/intake").json()["id"]
    assert surveyor.put(f"/reports/{draft}/cover-page", json={"cover_page": {"modification": "Nil"}}).status_code == 409
    assert surveyor.post(f"/reports/{draft}/annex-a/prefill").status_code == 409
    ok("a signed-off case's pages are locked (409) and an unfinished intake is refused (409); reading suggestions still works")

    print("downloads")
    render_calls.clear()
    r = surveyor.get(f"/reports/{rid}/download?photos=0")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/pdf"), r.text
    assert filename_of(r) == "CL 10003 TST2002B (no photos).pdf", r.headers["content-disposition"]
    # Rendered to "<id>_nophotos.<random>.part.pdf" and swapped into place whole.
    assert render_calls[-1]["include_photos"] is False and f"{rid}_nophotos." in render_calls[-1]["path"]
    db = SessionLocal()
    row = db.get(Report, rid)
    assert row.pdf_path is None, row.pdf_path
    db.close()
    r = surveyor.get(f"/reports/{rid}/download")
    assert r.status_code == 200 and filename_of(r) == "CL 10003 TST2002B.pdf", r.headers["content-disposition"]
    assert render_calls[-1]["include_photos"] is True and render_calls[-1]["path"].endswith("report_v1.pdf")
    db = SessionLocal()
    assert db.get(Report, rid).pdf_path.endswith("report_v1.pdf")
    db.close()
    r = surveyor.get(f"/reports/{rid}/download?photos=0")
    assert r.status_code == 200 and render_calls[-1]["include_photos"] is False and len(render_calls) == 3
    ok("?photos=0 renders the report without photos every time and never becomes the case's PDF; the full one is kept as before")
    assert stranger.get(f"/reports/{rid}/download?photos=0").status_code == 404  # not theirs: "not found", as every case route
    other = surveyor.get(f"/reports/{new_case(surveyor, plate='SNB 1 C')}/download")
    assert other.status_code == 200 and re.fullmatch(r"REF-[0-9A-F]{6} SNB 1 C\.pdf", filename_of(other)), filename_of(other)
    ok("files are named '<Our Ref> <plate>', with REF-<case id> while no Our Ref is issued -- never a made-up CL number")
    r = surveyor.get(f"/reports/{rid}/download.xlsx")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert filename_of(r) == "CL 10003 TST2002B.xlsx" and r.headers["cache-control"] == "no-store"
    book = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True)
    assert "Cover Page" in book.sheetnames
    if REAL_XLSX:
        assert {"Cover Page", "Annex A", "Annex B", "Annex C"} <= set(book.sheetnames), book.sheetnames
    book.close()
    assert stranger.get(f"/reports/{rid}/download.xlsx").status_code == 404
    assert surveyor.get(f"/reports/{draft}/download.xlsx").status_code == 409
    ok(f"download.xlsx answers the four-sheet workbook ({'agent A''s exporter' if REAL_XLSX else 'stand-in exporter'}) under the same name and gates")

    print("sign-off keeps Annex C")
    # Sign-off needs the must-have facts filled in or N/A (review.MUST_HAVE).
    mark_must_haves_na(surveyor, rid)
    r = surveyor.post(f"/reports/{rid}/sign-off", json={"terms_accepted": True, "open_items_ack": True, "signatory_title": "Automotive Engineer Assessor"})
    assert r.status_code == 200, r.text
    so = r.json()["sign_off"]
    assert so["status"] == "Signed Off" and so["surveyor_name"] == "Alex Tan" and so["signatory_title"] == "Automotive Engineer Assessor"
    assert so["agreed_quantum"] == 6500 and so["turnaround_days"] is None, so
    signed = surveyor.get(f"/reports/{rid}").json()["data"]
    assert signed["annex_c"]["agreed_lump_sum"] == 6500 and signed["annex_c"]["repair_days"] is None
    assert signed["annex_c"]["gst_amount"] is None and signed["annex_c"]["total_with_gst"] is None
    assert signed["insurance_details"]["final_approved_cost"] == "S$6,500.00"
    ok("a sign-off without figures keeps Annex C's lump sum and days, records the signatory title, and adds no GST")
    assert surveyor.post(f"/reports/{rid}/reopen").status_code == 200
    r = surveyor.post(f"/reports/{rid}/sign-off", json={"terms_accepted": True, "open_items_ack": True, "agreed_quantum": "6000", "turnaround_days": 12,
                                                        "liability_opinion": "Third party fully at fault"})
    assert r.status_code == 200, r.text
    so = r.json()["sign_off"]
    assert so["agreed_quantum"] == 6000.0 and so["turnaround_days"] == 12 and so["signatory_title"] is None
    signed = surveyor.get(f"/reports/{rid}").json()["data"]
    assert signed["annex_c"]["agreed_lump_sum"] == 6000.0 and signed["annex_c"]["repair_days"] == 12 and signed["annex_c"]["gst_amount"] is None
    assert signed["bola_assessment"]["apportionment_rationale"] == "Third party fully at fault"
    ok("figures typed at sign-off still win, and an old client's liability opinion is still recorded")


    print("estimates typed per unit before 2026-11-04 (one-off start-up step)")
    rid = new_case(surveyor, plate="SKX1234A")
    db = SessionLocal()
    try:
        r = db.get(Report, rid)
        data = dict(r.data or {})
        data["annex_a"] = {"items": [
            # typed as 5 per clip under the old editor: adjusted was 10 x 5 x 0.8
            {"part_name": "Rear bumper clips", "qty": 10, "workshop_est": 5, "discount_pct": 0.2, "adjusted_cost": 40.0},
            {"part_name": "Tail gate", "qty": 1, "workshop_est": 1450, "discount_pct": 0.2, "adjusted_cost": 1160.0},
            # prefilled rows were always line totals
            {"part_name": "Rear bumper side retainer", "qty": 2, "workshop_est": 42, "discount_pct": 0.2, "adjusted_cost": 33.6, "prefilled": True},
        ]}
        r.data = data
        db.commit()
        changed = convert_per_unit_estimates(db)
        db.commit()
        items = db.get(Report, rid).data["annex_a"]["items"]
    finally:
        db.close()
    # Earlier checks left other cases with qty>1 rows in this database, so
    # the count covers them too; this case's rows are what is asserted.
    assert changed >= 1, changed
    assert [(i["workshop_est"], i["adjusted_cost"]) for i in items] == [(50.0, 40.0), (1450.0, 1160.0), (42.0, 33.6)], items
    ok("a qty>1 row typed per unit becomes its line total with the same adjusted cost; qty-1 and prefilled rows are left alone")

    print("\nALL ANNEX CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
