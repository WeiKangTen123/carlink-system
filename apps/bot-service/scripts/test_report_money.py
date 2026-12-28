"""Report money, the units under the QA report batch (plans/2026-12-20-qa/
findings.md #3-#5, #11; the end-to-end side, API = Excel = PDF = by hand, is
scripts/test_same_numbers.py; the case page's is apps/dashboard/scripts/
check-report-money.mjs).

    python scripts/test_report_money.py

  QA-G4-2  money is kept to the cent, half a cent up, worked from the
           figure's decimal text (synthesize_annexes.cents): a W/shop Est.
           typed as 33.333 is stored and printed as 33.33, and the line's
           adjusted cost is worked from 33.33; Annex B's figures and the
           lump sum too; the PDF and the workbook round the same way
           (renderer.report_view);
  QA-G4-5  a line's adjusted cost rounds a half cent up: 128.70 at 15% is
           109.40, not 109.39 -- over every estimate 0.01-999.99 at every
           rate the case page offers, the same as by hand in whole numbers;
           a signed-off case still prints the adjusted costs it was signed
           with (report_view never works them out again);
  QA-G4-4  a case whose only figure is an allowed towing line: the letter
           says "(not yet assessed)" for the estimate and S$150.00 for the
           adjusted total, and Total Repair Costs prints its adjusted cost
           in the PDF and the workbook;
  QA-G4-3  the workbook's Summary prints the labour's adjusted cost when the
           labour has no estimate, so it adds up to Total Repair Costs;
  QA-G4-6  the PDF's tables print their total once: no repeated <tfoot>,
           and the total row never starts a page alone (review #149 L1);
  #149 M1  an Annex A save of a draft from before QA-G4-2, its 2.675 line
           sent back untouched, remembers no price and keeps the line's
           price fields (the save and its comparison round the same way).

Offline: a scratch database and storage, no Chromium; Gemini replaced by a
stub that fails the test if called. Every plate, name and figure is made up.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = Path(tempfile.mkdtemp(prefix="report-money-test-"))
os.environ["STORAGE_DIR"] = str(_tmp)
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["SECRETS_DIR"] = str(_tmp / "secrets")
os.environ.setdefault("GEMINI_API_KEY", "fake")

from openpyxl import load_workbook  # noqa: E402

import app.ai.structured as structured  # noqa: E402


def _no_gemini(key=None):
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from fastapi.testclient import TestClient  # noqa: E402

from app.api.main import app  # noqa: E402
from app.rendering import renderer  # noqa: E402
from app.rendering.xlsx_export import render_xlsx  # noqa: E402
from app.reports import synthesize_annexes as sa  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import Report  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

FAILS: list[str] = []
RATES = (0.0, 0.1, 0.15, 0.2, 0.3, 1.0)  # the case page's (lib/annexRows.ts DISCOUNT_OPTIONS)


def check(cond, label: str, detail="") -> bool:
    if cond:
        print(f"  ok   {label}")
    else:
        FAILS.append(label)
        print(f"  FAIL {label}" + (f"\n       {detail}" if detail else ""))
    return bool(cond)


def by_hand(cents: int, pct: int) -> float:
    """`cents` at `pct`% off, to the cent, half a cent up, in whole numbers."""
    return ((2 * cents * (100 - pct) + 100) // 200) / 100


def line(name, est, disc=0.2, nett=False, adjusted=None):
    row = {"part_name": name, "workshop_est": est, "discount_pct": 0.0 if nett else disc, "is_net_item": nett, "qty": 1.0}
    if adjusted is not None:
        row["adjusted_cost"] = adjusted
    return row


def job(description, est, adjusted):
    return {"description": description, "workshop_est": est, "adjusted_cost": adjusted}


def case(lines, labour, lump=None) -> dict:
    return {
        "report_id": "TST-MONEY-1", "vehicle_info": {"plate_number": "TST 3101 A", "make": "Testmake", "model": "Leakville"},
        "insurance_details": {"workshop_assigned": "Leakville Test Motors"},
        "annex_a": {"items": lines}, "annex_b": {"items": labour}, "annex_c": {"agreed_lump_sum": lump},
    }


def untouched_old_line() -> None:
    """A draft saved before QA-G4-2 holds W/shop Est. 2.675 as typed (the
    x.xx5 values are where half up and round() part: 2.68 against 2.67).
    The page sends that line back as it is while another line is renamed:
    nothing is remembered as the person's price, and the line keeps its
    price fields (review #149 M1: it was marked typed, confirmed, and saved
    to My prices)."""
    client = TestClient(app)
    sign_in(client, role="admin", name="Test Surveyor")
    r = client.post("/reports", json={"draft": {
        "category": ["Vehicle Collision or Damage"], "description": "Made-up case for the report money test",
        "vehicle_info": {"plate_number": "TST 3102 B", "make": "Testmake", "model": "Leakville"},
    }})
    if not check(r.status_code == 200, "case created", r.text[:300]):
        return
    rid = r.json()["id"]
    db = SessionLocal()
    try:
        report = db.get(Report, rid)
        data = dict(report.data or {})
        data["annex_a"] = {"items": [
            {**line("Test clip", 2.675, nett=True), "adjusted_cost": 2.68, "line_id": "tstline0001", "origin": "history",
             "price_source": "book", "price_confirmed": True},
            {**line("Test bracket", 40.0), "adjusted_cost": 32.0, "line_id": "tstline0002", "origin": "typed",
             "price_source": "typed", "price_confirmed": True},
        ]}
        report.data = data
        db.commit()
    finally:
        db.close()
    items = client.get(f"/reports/{rid}").json()["data"]["annex_a"]["items"]
    sent = [dict(it) for it in items]
    sent[1]["part_name"] = "Test bracket LH"  # another line renamed; the clip untouched
    r = client.put(f"/reports/{rid}/annex-a", json={"items": sent})
    if not check(r.status_code == 200, "PUT annex-a with the old line sent back as it was", r.text[:300]):
        return
    body = r.json()
    check(body.get("remembered") == [], "nothing remembered as the person's price", body.get("remembered"))
    clip = next((it for it in body["annex_a"]["items"] if it["part_name"] == "Test clip"), {})
    check((clip.get("price_source"), clip.get("price_confirmed"), clip.get("origin")) == ("book", True, "history"),
          "the untouched line keeps its price source, its confirm and its origin",
          (clip.get("price_source"), clip.get("price_confirmed"), clip.get("origin")))
    check(clip.get("workshop_est") == 2.68, "and is stored to the cent now (2.675 -> 2.68)", clip.get("workshop_est"))


def generic_routes() -> None:
    """Review #149 R2-L1: POST /reports and PUT /reports/{id} took annexes
    from an API client as sent -- 33.333, an adjusted cost and totals of the
    client's own -- and a sign-off's agreed_quantum of 150.005 was stored as
    sent (final_approved_cost "S$150.00", the letter S$150.01). Now worked
    out as every annex save works them, and the quantum to the cent. The
    dashboard's Edit form sends no annex: its save leaves them as stored."""
    from unittest import mock

    from auth_helpers import mark_must_haves_na

    def fake_pdf(html, output_path, slot_wait=None, *a, **kw):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"%PDF-1.4 fake")

    client = TestClient(app)
    sign_in(client, role="admin", name="Test Surveyor", may_sign_off=True)
    head = {"category": ["Vehicle Collision or Damage"], "description": "Made-up case for the report money test",
            "vehicle_info": {"plate_number": "TST 3103 C", "make": "Testmake", "model": "Leakville"}}
    wrong_totals = {"total_workshop_est": 1.0, "total_adjusted_cost": 2.0}
    with mock.patch.object(renderer, "html_to_pdf", fake_pdf):
        r = client.post("/reports", json={"draft": {
            **head,
            "annex_a": {"items": [line("Door trim clip A", 33.333, adjusted=99.0), line("Door trim clip B", 33.333),
                                  line("Door trim clip C", 33.333)], **wrong_totals},
            "annex_b": {"items": [job("To fit door trim", 100.005, 90.005)], **wrong_totals},
            "annex_c": {"agreed_lump_sum": 150.005, "workshop_total": 5.0, "adjusted_total": 6.0},
        }})
        if not check(r.status_code == 200, "POST /reports with annexes (an API client)", r.text[:300]):
            return
        rid = r.json()["id"]
        data = client.get(f"/reports/{rid}").json()["data"]
        a, b, c = data["annex_a"], data["annex_b"], data["annex_c"]
        check([it["workshop_est"] for it in a["items"]] == [33.33] * 3
              and [it["adjusted_cost"] for it in a["items"]] == [26.66] * 3
              and (a["total_workshop_est"], a["total_adjusted_cost"]) == (99.99, 79.98),
              "POST: Annex A's lines to the cent, adjusted costs worked from them (not the 99.00 sent), its own totals "
              "(not the 1.00 / 2.00 sent)", a)
        check((b["items"][0]["workshop_est"], b["items"][0]["adjusted_cost"], b["total_workshop_est"],
               b["total_adjusted_cost"]) == (100.01, 90.01, 100.01, 90.01),
              "POST: Annex B to the cent, its totals from its lines", b)
        check((c["workshop_total"], c["adjusted_total"], c["agreed_lump_sum"]) == (200.0, 169.99, 150.01),
              "POST: Annex C's totals from the annexes (not the 5.00 / 6.00 sent), the lump sum 150.005 -> 150.01", c)

        r = client.put(f"/reports/{rid}", json={"draft": {
            "description": head["description"],
            "annex_a": {"items": [{**it, "workshop_est": 10.005, "adjusted_cost": 1.0} for it in a["items"][:2]],
                        **wrong_totals},
        }})
        check(r.status_code == 200, "PUT /reports/{id} with Annex A (an API client)", r.text[:300])
        data = client.get(f"/reports/{rid}").json()["data"]
        a, c = data["annex_a"], data["annex_c"]
        check([(it["workshop_est"], it["adjusted_cost"]) for it in a["items"]] == [(10.01, 8.01)] * 2
              and (a["total_workshop_est"], a["total_adjusted_cost"]) == (20.02, 16.02)
              and (c["workshop_total"], c["adjusted_total"]) == (120.03, 106.03),
              "PUT: the lines to the cent, adjusted costs and every total worked out again (Annex C's too)", (a, c))
        r = client.put(f"/reports/{rid}", json={"draft": {"description": head["description"],
                                                        "annex_c": {"agreed_lump_sum": 99.995, "adjusted_total": 1.0}}})
        c = client.get(f"/reports/{rid}").json()["data"]["annex_c"]
        check(r.status_code == 200 and (c["agreed_lump_sum"], c["workshop_total"], c["adjusted_total"]) == (100.0, 120.03, 106.03),
              "PUT with Annex C alone: the lump sum 99.995 -> 100.00, the totals from the lines (not the 1.00 sent)", c)

        # Review of #164, L1: a labour line with no job is never printed, so
        # it never counts -- dropped as PUT .../annex-b drops it, the rest
        # numbered again (it counted: Annex C 600 / 490 stored, 100 / 90 in
        # the PDF).
        r = client.put(f"/reports/{rid}", json={"draft": {"description": head["description"], "annex_b": {"items": [
            {**job("   ", 500.0, 400.0), "item_no": "1.0"}, {**job("  To  fit door trim ", 100.0, 90.0), "item_no": "2.0"},
        ]}}})
        data = client.get(f"/reports/{rid}").json()["data"]
        b, c = data["annex_b"], data["annex_c"]
        view = renderer.report_view(data)
        check(r.status_code == 200
              and [(it["item_no"], it["description"], it["workshop_est"]) for it in b["items"]] == [("1.0", "To fit door trim", 100.0)]
              and (b["total_workshop_est"], b["total_adjusted_cost"]) == (100.0, 90.0)
              and (c["workshop_total"], c["adjusted_total"]) == (120.02, 106.02)
              and len(view["labour"]) == 1 and (view["c_est"], view["c_adjusted"]) == (120.02, 106.02),
              "PUT with an Annex B line with no job (S$500 / 400): dropped as PUT .../annex-b drops it, the rest "
              "numbered again, totals and Annex C without it -- as the PDF prints them (review of #164, L1)",
              (r.status_code, b, c))

        # The dashboard's Edit form (form-payload.ts): no annex key -- the
        # annexes stay exactly as stored.
        before = client.get(f"/reports/{rid}").json()["data"]
        r = client.put(f"/reports/{rid}", json={"draft": {
            "description": "Edited on the case form", "location": "Leakville", "people_involved": [], "witnesses": [],
            "reported_to_authorities": False, "authority_reference": None,
            "police_report": {"reported_to_police": False, "police_station": None, "officer_name": None,
                              "report_number": None},
            "insurance_details": {"insurer_name": "Test Insurer", "claim_number": None},
            "third_party_info": {"plate_number": None, "make_model": None, "insurer_name": None},
        }})
        after = client.get(f"/reports/{rid}").json()["data"]
        check(r.status_code == 200 and all(after[k] == before[k] for k in ("annex_a", "annex_b", "annex_c"))
              and after["description"] == "Edited on the case form",
              "the dashboard's Edit form save (no annex sent): the annexes as stored, the edit kept", r.text[:200])

        # The sign-off's agreed_quantum, to the cent as the letter prints it.
        r = client.post("/reports", json={"draft": {**head, "vehicle_info": {**head["vehicle_info"],
                                                                             "plate_number": "TST 3104 D"}}})
        sid = r.json()["id"]
        mark_must_haves_na(client, sid)
        r = client.post(f"/reports/{sid}/sign-off", json={"terms_accepted": True, "open_items_ack": True,
                                                          "agreed_quantum": 150.005})
    if not check(r.status_code == 200, "a sign-off with agreed_quantum 150.005", r.text[:300]):
        return
    signed = client.get(f"/reports/{sid}").json()["data"]
    check((signed["sign_off"]["agreed_quantum"], signed["annex_c"]["agreed_lump_sum"],
           signed["insurance_details"].get("final_approved_cost")) == (150.01, 150.01, "S$150.01")
          and renderer.report_view(signed)["lump_sum_text"] == "S$150.01",
          "the quantum to the cent everywhere: sign-off 150.01, Annex C 150.01, final_approved_cost S$150.01 -- as "
          "the letter prints it (was 150.005, 150.005 and S$150.00)",
          (signed["sign_off"]["agreed_quantum"], signed["annex_c"]["agreed_lump_sum"],
           signed["insurance_details"].get("final_approved_cost")))

    # Review of #164, L2: NaN or Infinity -- a bare JSON literal, or the
    # string "nan" -- went through cents() as 0.0: signed off at S$0.00.
    with mock.patch.object(renderer, "html_to_pdf", fake_pdf):
        r = client.post("/reports", json={"draft": {**head, "vehicle_info": {**head["vehicle_info"],
                                                                             "plate_number": "TST 3105 E"}}})
        nid = r.json()["id"]
        mark_must_haves_na(client, nid)
        sent = {"terms_accepted": True, "open_items_ack": True}
        for label, body in (("the string \"nan\"", json.dumps({**sent, "agreed_quantum": "nan"})),
                            ("a bare NaN", json.dumps({**sent, "agreed_quantum": float("nan")})),
                            ("a bare Infinity", json.dumps({**sent, "agreed_quantum": float("inf")})),
                            ("\"-inf\"", json.dumps({**sent, "agreed_quantum": "-inf"}))):
            r = client.post(f"/reports/{nid}/sign-off", content=body, headers={"Content-Type": "application/json"})
            still = client.get(f"/reports/{nid}").json()["data"]
            check(r.status_code == 422 and r.json().get("code") == "bad_quantum"
                  and (still.get("sign_off") or {}).get("status") != "Signed Off",
                  f"a sign-off with agreed_quantum {label}: refused (422, a plain message), not signed at S$0.00",
                  (r.status_code, r.text[:200]))
        # Infinity days: int() of it raised OverflowError (a 500); now as any
        # number that isn't one -- the days saved on Annex C (none here).
        r = client.post(f"/reports/{nid}/sign-off", content=json.dumps({**sent, "agreed_quantum": 120, "turnaround_days":
                                                                        float("inf")}),
                        headers={"Content-Type": "application/json"})
    check(r.status_code == 200, "... turnaround_days Infinity: no 500, the days as saved on Annex C", r.text[:200])


def main() -> int:
    print("QA-G4-2: to the cent, half a cent up")
    cases = [(33.333, 33.33), (1.005, 1.01), (2.675, 2.68), (99.999, 100.0), (0.005, 0.01), (0.004, 0.0),
             (-1.005, -1.01), (None, 0.0), ("", 0.0), ("abc", 0.0), (float("inf"), 0.0), (float("nan"), 0.0),
             ("12.345", 12.35), (1e20, 1e20), (150, 150)]
    cents = getattr(sa, "cents", None)
    bad = [(v, cents(v), want) for v, want in cases if cents(v) != want] if cents else "no synthesize_annexes.cents"
    check(not bad, "cents(): 33.333 -> 33.33, 1.005 -> 1.01, a whole number as it is, nothing / not a number -> 0", bad)

    data = sa.synthesize_annexes_for_report(case(
        [line("Door trim clip A", 33.333), line("Door trim clip B", 33.333), line("Door trim clip C", 33.333)],
        [job("To fit door trim", 100.004, 90.005)], lump=150.005))
    a, b, c = data["annex_a"], data["annex_b"], data["annex_c"]
    check([r["workshop_est"] for r in a["items"]] == [33.33] * 3, "a 3-decimal W/shop Est. is stored to the cent",
          [r["workshop_est"] for r in a["items"]])
    check([r["adjusted_cost"] for r in a["items"]] == [26.66] * 3,
          "its adjusted cost is worked from the estimate as stored (33.33 x 0.8 = 26.66, not 26.67)",
          [r["adjusted_cost"] for r in a["items"]])
    check((a["total_workshop_est"], a["total_adjusted_cost"]) == (99.99, 79.98),
          "Annex A's totals add up the lines as stored: 99.99 / 79.98 (were 100.00 / 80.01)",
          (a["total_workshop_est"], a["total_adjusted_cost"]))
    check((b["items"][0]["workshop_est"], b["items"][0]["adjusted_cost"]) == (100.0, 90.01),
          "Annex B's figures to the cent too (100.004 -> 100.00, 90.005 -> 90.01)", b["items"][0])
    check((c["workshop_total"], c["adjusted_total"], c["agreed_lump_sum"]) == (199.99, 169.99, 150.01),
          "Annex C: totals 199.99 / 169.99, the lump sum 150.005 -> 150.01", c)
    odd = sa.synthesize_annexes_for_report(case([line("Bonnet", "120.505")], [job("To fit bonnet", None, 50)], lump="n/a"))
    check(odd["annex_a"]["items"][0]["workshop_est"] == "120.505" and odd["annex_a"]["items"][0]["adjusted_cost"] == 96.41
          and odd["annex_b"]["items"][0]["workshop_est"] is None and odd["annex_c"]["agreed_lump_sum"] == "n/a",
          "a value that isn't a number is left as stored (its sums still read it to the cent)",
          (odd["annex_a"]["items"][0], odd["annex_b"]["items"][0], odd["annex_c"]["agreed_lump_sum"]))

    view = renderer.report_view(case([line("Wing mirror RH", 33.333, adjusted=26.67)], [job("To fit mirror", 2.675, 1.005)], lump=150.005))
    check((view["list_rows"][0]["est"], view["list_rows"][0]["adjusted"]) == (33.33, 26.67),
          "the PDF and the workbook print a stored 3-decimal estimate to the cent, the adjusted cost as stored",
          view["list_rows"][0])
    check((view["labour"][0]["est"], view["labour"][0]["adjusted"]) == (2.68, 1.01),
          "labour figures half a cent up (2.675 -> 2.68, 1.005 -> 1.01; round() gave 2.67 and 1.0)", view["labour"][0])
    check(view["lump_sum_text"] == "S$150.01", "the letter's lump sum half a cent up: S$150.01", view["lump_sum_text"])

    print("\nQA-G4-5: half a cent up, as by hand")
    halves = [(128.70, 0.15, 109.40), (250.10, 0.15, 212.59), (18.15, 0.3, 12.71), (24.45, 0.1, 22.01), (2.45, 0.1, 2.21)]
    bad = [(est, disc, sa.adjusted_cost(est, disc), want) for est, disc, want in halves if sa.adjusted_cost(est, disc) != want]
    check(not bad, "128.70 / 250.10 at 15%, 18.15 at 30%, 24.45 / 2.45 at 10%: 109.40, 212.59, 12.71, 22.01, 2.21", bad)
    misses = []
    for disc in RATES:
        pct = round(disc * 100)
        for c_ in range(1, 100_000):
            got, want = sa.adjusted_cost(c_ / 100, disc), by_hand(c_, pct)
            if got != want and len(misses) < 5:
                misses.append(f"{c_ / 100} at {pct}%: {got} vs {want}")
    check(not misses, "every estimate 0.01-999.99 at 0/10/15/20/30/100%: the same as by hand", misses)
    check(sa.adjusted_cost(45.6, 0.2, True) == 45.6 and sa.adjusted_cost(0, 0.2) == 0.0 and sa.adjusted_cost(380, 1.0) == 0.0,
          "a S/Nett line has no discount; unpriced 0; disallowed in full 0")
    signed = renderer.report_view(case([line("Tail lamp RH", 128.70, 0.15, adjusted=109.39)], []))
    check(signed["list_rows"][0]["adjusted"] == 109.39,
          "the PDF and the workbook print the stored adjusted cost, never working it out again",
          signed["list_rows"][0])

    print("\nQA-G4-4 / QA-G4-3: towing only, and towing beside priced parts")
    only = renderer.report_view(case([line("Rear bumper", 0.0)], [job("Towing to workshop", 0.0, 150.0)]))
    check((only["c_est_text"], only["c_adjusted_text"]) == ("(not yet assessed)", "S$150.00"),
          'towing only: the letter says "(not yet assessed)" ... adjusted it to S$150.00',
          (only["c_est_text"], only["c_adjusted_text"]))
    none = renderer.report_view(case([line("Rear bumper", 0.0)], []))
    check((none["c_est_text"], none["c_adjusted_text"]) == ("(not yet assessed)", "(not yet assessed)"),
          "nothing priced: both still say so", (none["c_est_text"], none["c_adjusted_text"]))

    def summary(report: dict, name: str) -> dict:
        path = _tmp / f"{name}.xlsx"
        # As a stored case is: through the save's arithmetic first.
        render_xlsx(sa.synthesize_annexes_for_report(report), str(path), report_id=name, unverified=False)
        ws = load_workbook(path)["Annex B"]
        labels = {ws[f"C{n}"].value: n for n in range(1, ws.max_row + 1) if ws[f"C{n}"].value}
        # The Summary's rows: the last of each label (the labour total is
        # also under the table).
        rows = {label: max(n for n in range(1, ws.max_row + 1) if ws[f"C{n}"].value == label) for label in labels}
        return {label: (ws[f"D{n}"].value, ws[f"E{n}"].value) for label, n in rows.items() if label.isupper()}

    s = summary(case([line("Rear bumper", 0.0)], [job("Towing to workshop", 0.0, 150.0)]), "towing-only")
    check(s.get("TOTAL REPAIR COSTS :") == (None, 150.0) and s.get("TOTAL FOR LABOUR & SPRAY PAINTING :") == (None, 150.0),
          "workbook, towing only: Total Repair Costs and the labour line print the adjusted 150.00 on its own", s)
    s = summary(case([line("Rear bumper", 800.0)], [job("Towing to workshop", 0.0, 150.0)]), "towing")
    check(s.get("TOTAL FOR SPARE PARTS :") == (800.0, 640.0) and s.get("TOTAL FOR LABOUR & SPRAY PAINTING :") == (None, 150.0)
          and s.get("TOTAL REPAIR COSTS :") == (800.0, 790.0),
          "workbook, towing beside parts: 800.00 / 640.00 + labour adjusted 150.00 = 800.00 / 790.00 (QA-G4-3)", s)
    s = summary(case([line("Front fender LH", 380.0, 1.0)], [job("To repair front fender LH", 120.0, 0.0)]), "disallowed")
    check(s.get("TOTAL FOR SPARE PARTS :") == (380.0, 0.0) and s.get("TOTAL FOR LABOUR & SPRAY PAINTING :") == (120.0, None)
          and s.get("TOTAL REPAIR COSTS :") == (500.0, 0.0),
          "workbook, all disallowed: the adjusted 0.00 beside each estimate, the labour's left blank (as the PDF)", s)

    print("\nreview #149 M1: an untouched line from before QA-G4-2 is no price change")
    untouched_old_line()

    print("\nreview #149 R2-L1: POST and PUT /reports work out annexes sent; the sign-off's quantum to the cent")
    generic_routes()

    html = (ROOT / "app" / "rendering" / "templates" / "security_incident.html").read_text(encoding="utf-8")
    check("table.grid tfoot { display: table-row-group; }" in html,
          "QA-G4-6: the tables' <tfoot> is an ordinary row group (Chromium no longer repeats it on every page)")
    check("table.grid tfoot tr { break-before: avoid; page-break-before: avoid; }" in html,
          "review #149 L1: the total row stays with the line above it (never alone on a page)")
    check("(view.c_adjusted | money) if view.c_est or view.c_adjusted else ''" in html,
          "QA-G4-4: the PDF's Total Repair Costs prints its adjusted cost on its own too")
    block = html.split('<div class="summary-block">', 1)[-1].split("</table>", 1)[0] if "summary-block\">" in html else ""
    check(".summary-block { page-break-inside: avoid; break-inside: avoid; }" in html
          and '<div class="summary-title avoid-break">Summary</div>' in block and 'class="grid summary' in block,
          "review #149 R2-L2: the Summary heading and its table in one block that never breaks "
          "(test_same_numbers' jobs_38 / jobs_42 print it with Chromium)")

    if FAILS:
        print(f"\nFAILED: {len(FAILS)} check(s)")
        for label in FAILS:
            print(f"  {label}")
        return 1
    print("\nreport money: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
