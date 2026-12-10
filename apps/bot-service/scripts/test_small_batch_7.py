"""Small fixes batch 7 -- offline: TestClient, a scratch database and
storage, no AI call, no Chromium (the PDF render is a stand-in).

Fix 1: the Knowledge page said "Lines with a usual price 0 of 8" after a
case was signed off, although all 8 of its Annex A lines were priced. Not a
loss: the learning keeps every price (app/parts/learn.py), and by the
owner's rule (24 Nov 2026) a line learned from a case signed off in Carlink
is history only -- it never prices a case nor counts in a usual price
(history.price_usable). So the counting is deliberate and stays; what
changes is the wording. GET /parts-history now says which is which:

  1. the learned case keeps all 8 prices (origin "carlink"): the learning
     loses nothing;
  2. GET /parts-history: the case signed off here is "learned", the
     imported one isn't; a line only it has: no usual price and
     "history_only"; a line an imported report has too: priced from the
     import alone, not history only; an imported line with no price: no
     usual price, not history only (the page says "no price" there);
  3. learning switched off: the learned case and its lines aren't listed;
     someone without the price book still gets the hidden answer.

Fix 5: a PDF preview, then Download. The full report's PDF is kept
(Report.pdf_path) and every save drops it or makes it again, so a Download
right after the preview is served from that file. Checked (render_pdf a
stand-in that writes what it was given):

  4. preview, then Download: ONE render, the same bytes; and a HEAD
     renders nothing more;
  5. never stale: after an edit (PUT, which renders again) and after a save
     that drops the PDF (the cover page's, as the Annex A save does), the
     next Download has the edit.

    python scripts/test_small_batch_7.py

Makes, models, references, plates and names are made up.
"""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="small-batch-7-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["SECRETS_DIR"] = str(Path(_tmp, "secrets"))
os.environ.setdefault("GEMINI_API_KEY", "fake")

from fastapi.testclient import TestClient  # noqa: E402

import app.api.main as main_api  # noqa: E402
from app.api.main import app  # noqa: E402
from app.config import settings  # noqa: E402
from app.parts import learn  # noqa: E402
from app.parts.history import PastCase, PastLine, import_case  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import PastAnnexLine, Report  # noqa: E402
from app.reports.synthesize_annexes import adjusted_cost  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

BASE = "https://carlink.test"
FAILS: list[str] = []
MAKE, MODEL = "Zentoro", "Alto"
LEARNED_ID = "sb7signed0001"
# The signed-off case's 8 priced Annex A lines (part, workshop estimate);
# the first is on the imported report too.
SIGNED_LINES = [
    ("Rear bumper fascia", 320.0), ("Rear bumper absorber", 90.0), ("Rear bumper bracket RH", 40.0),
    ("Tail lamp RH", 210.0), ("Boot lid", 650.0), ("Rear panel", 380.0), ("Boot lid emblem", 25.0),
    ("Rear bumper clip", 12.0),
]


def check(cond: bool, label: str, detail=None) -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail!r}" if detail is not None else ""))


# ---- fix 1 ----------------------------------------------------------------------

def seed_history() -> None:
    db = SessionLocal()
    try:
        import_case(db, PastCase(
            ref="CL 97001", plate="", make=MAKE, model=MODEL, make_model_raw=f"{MAKE} {MODEL}",
            registered=None, surveyed="2026-10-01",
            lines=[
                PastLine(line_no=1, section="list", item="Rear bumper fascia", condition="Damaged", remarks="Replace",
                         qty=1, qty_raw="1", workshop_est=300.0, discount=0.1,
                         adjusted_cost=adjusted_cost(300.0, 0.1, False)),
                PastLine(line_no=2, section="list", item="Wheel arch liner RH", condition="Damaged", remarks="Replace",
                         qty=1, qty_raw="1", workshop_est=0.0, discount=None, adjusted_cost=0.0),
            ],
        ), "CL 97001")
        db.add(Report(
            id=LEARNED_ID, status="Signed Off", channel="dashboard", reporter_chat_id="dashboard",
            data={
                "vehicle_info": {"make": MAKE, "model": MODEL, "plate_number": "TST 7007 A"},
                "cover_page": {"date_of_survey": "2026-12-01"},
                "annex_a": {"items": [
                    {"part_name": name, "qty": 1, "workshop_est": est, "discount_pct": 0.1, "condition": "Damaged",
                     "action": "Replace", "price_source": "mine", "price_confirmed": True}
                    for name, est in SIGNED_LINES
                ]},
                "sign_off": {"status": "Signed Off", "signature_date": "2026-12-01"},
            },
        ))
        db.commit()
        stored = learn.learn_case(db, LEARNED_ID)
        check(stored == 8, "the signed-off case is learned: 8 lines", stored)
    finally:
        db.close()


def check_learning_keeps_prices() -> None:
    print("1. the learning keeps every price")
    db = SessionLocal()
    try:
        lines = db.query(PastAnnexLine).filter(PastAnnexLine.case_ref == learn.case_ref(LEARNED_ID)).all()
        check(len(lines) == 8 and all(ln.adjusted_cost and ln.adjusted_cost > 0 for ln in lines),
              "all 8 learned lines keep their adjusted cost", [(ln.item, ln.adjusted_cost) for ln in lines])
        check(all(ln.origin == "carlink" for ln in lines), "...as origin carlink: history, never a price")
    finally:
        db.close()


def check_parts_history(admin: TestClient, plain: TestClient) -> None:
    print("2. GET /parts-history says which lines are history only")
    r = admin.get(f"/parts-history?make={MAKE}")
    body = r.json()
    check(r.status_code == 200 and body["hidden"] is False, "an admin sees the price book", r.text[:200])
    cases = {c["ref"]: c for c in body["cases"]}
    check(cases.get(learn.case_ref(LEARNED_ID), {}).get("learned") is True,
          "the case signed off here: learned", cases.get(learn.case_ref(LEARNED_ID)))
    imported = [c for ref, c in cases.items() if not ref.startswith("carlink:")]
    check(len(imported) == 1 and imported[0]["learned"] is False, "the imported report: not learned", imported)
    lines = {ln["item"]: ln for ln in body["lines"]}
    check(len(lines) == 9, "9 line wordings (8 signed off, 1 more imported)", sorted(lines))
    only_signed = [lines[name] for name, _ in SIGNED_LINES[1:] if name in lines]
    check(len(only_signed) == 7 and all(ln["usual_unit_price"] is None and ln["history_only"] is True
                                        for ln in only_signed),
          "the 7 lines only the signed-off case has: no usual price, history_only", only_signed)
    both = lines.get("Rear bumper fascia", {})
    check(both.get("usual_unit_price") == 270.0 and both.get("history_only") is False and both.get("cases") == 2,
          "a line the imported report has too: priced from the import alone (270.00), not history only", both)
    unpriced = lines.get("Wheel arch liner RH", {})
    check(unpriced.get("usual_unit_price") is None and unpriced.get("history_only") is False,
          "an imported line with no price: no usual price, not history only ('no price')", unpriced)
    priced = sum(1 for ln in body["lines"] if ln["usual_unit_price"] is not None)
    check(priced == 1, "the card's count: 1 of 9 lines with a usual price, 7 of them history only", priced)

    print("3. learning off, and someone without the price book")
    with mock.patch.object(settings, "learn_from_signed_off", False):
        body = admin.get(f"/parts-history?make={MAKE}").json()
    check(all(not c["ref"].startswith("carlink:") for c in body["cases"]) and len(body["lines"]) == 2
          and all(ln["history_only"] is False for ln in body["lines"]),
          "learning off: the signed-off case and its lines aren't listed", body["lines"])
    r = plain.get("/parts-history")
    check(r.status_code == 200 and r.json() == {"cases": [], "lines": [], "hidden": True},
          "a plain account: the hidden answer, as before", r.text[:200])


# ---- fix 5 ----------------------------------------------------------------------

RENDERS: list[str] = []


def fake_render(data, photo_paths, output_path, report_id=None, **_kw) -> None:
    """Writes a "PDF" that carries a digest of what it was made from."""
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
    RENDERS.append(digest)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4 " + digest.encode())


def drop_pdf(rid: str) -> None:
    """What a save that doesn't render does (the Annex A save, a price
    confirm, a fitting): the stored PDF forgotten."""
    db = SessionLocal()
    try:
        db.get(Report, rid).pdf_path = None
        db.commit()
    finally:
        db.close()


def stored_digest(rid: str) -> str:
    db = SessionLocal()
    try:
        data = db.get(Report, rid).data
    finally:
        db.close()
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def check_preview_then_download(staff: TestClient) -> None:
    print("4. a PDF preview, then Download: one render")
    with mock.patch.object(main_api, "render_pdf", fake_render):
        r = staff.post("/reports", json={"draft": {
            "category": ["Vehicle Collision or Damage"], "description": "Rear-ended at a junction",
            "vehicle_info": {"plate_number": "TST 7008 B", "make": MAKE, "model": MODEL},
        }})
        check(r.status_code == 200, "a case made", r.text[:200])
        rid = r.json()["id"]
        drop_pdf(rid)  # as after an Annex A save: no PDF until asked
        RENDERS.clear()
        preview = staff.get(f"/reports/{rid}/download")  # what the preview fetches
        download = staff.get(f"/reports/{rid}/download")  # then Download PDF
        head = staff.head(f"/reports/{rid}/download")
        check(preview.status_code == download.status_code == head.status_code == 200,
              "preview, Download and a HEAD answer 200", (preview.status_code, download.status_code, head.status_code))
        check(len(RENDERS) == 1 and preview.content == download.content,
              "ONE render: Download is served the preview's file", (len(RENDERS), preview.content[:20], download.content[:20]))

        print("5. never a stale PDF after an edit")
        r = staff.put(f"/reports/{rid}", json={"draft": {"description": "Rear-ended at a junction, boot lid too"}})
        check(r.status_code == 200, "an edit saved", r.text[:200])
        after_edit = staff.get(f"/reports/{rid}/download")
        check(after_edit.content != download.content and after_edit.content.endswith(stored_digest(rid).encode()),
              "the edit's own render: the next Download has the edit", after_edit.content[:30])
        before = len(RENDERS)
        r = staff.put(f"/reports/{rid}/cover-page", json={"cover_page": {"general_condition": "Fair, minor scratches"}})
        check(r.status_code == 200 and len(RENDERS) == before, "a cover page save: saved, nothing rendered",
              (r.status_code, r.text[:200]))
        fresh = staff.get(f"/reports/{rid}/download")
        again = staff.get(f"/reports/{rid}/download")
        check(len(RENDERS) == before + 1 and fresh.content.endswith(stored_digest(rid).encode())
              and fresh.content != after_edit.content and again.content == fresh.content,
              "...it dropped the PDF: the next Download is made again from the case as saved, then reused",
              (len(RENDERS) - before, fresh.content[:30]))


def main() -> int:
    init_db()
    admin = TestClient(app, base_url=BASE)
    sign_in(admin, role="admin", name="Ada Admin")
    plain = TestClient(app, base_url=BASE)
    sign_in(plain, role="user", name="Pat Plain")
    staff = TestClient(app, base_url=BASE)
    sign_in(staff, role="user", name="Sam Staff", sees_all_cases=True, may_sign_off=True, ai_company_key_allowed=True)

    seed_history()
    check_learning_keeps_prices()
    check_parts_history(admin, plain)
    check_preview_then_download(staff)
    if FAILS:
        print(f"\n{len(FAILS)} CHECK(S) FAILED")
        return 1
    print("\nALL SMALL BATCH 7 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
