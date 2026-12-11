"""Annex B and the Annex C figures, still to fill in (owner, 10 Dec 2026).

    python scripts/test_annex_b_reminder.py

Annex B (labour and spray painting) and Annex C's figures are only ever
filled in on the case page. Checked here: review.labour_missing (no line
with a description and not marked "No labour"), review.still_to_fill
("annex_b", "annex_c" in tab order; an N/A or a value settles a figure, a
plain confirm of an empty one doesn't) and review_state's labour_missing;
sign-off refused while Annex B is empty -- 409 labour_missing, for an admin
and a "May sign off" account alike, open_items_ack no way past it -- and in
ONE answer with the must-have facts and the unconfirmed prices (code the
first that applies, every message in detail, labour_missing always there);
"No labour", or one described line, lets it through, a line with a blank
description doesn't; GET /reports' annex_b_empty (a filed case still open:
by labour_missing; a signed-off case and a draft: false); and the PDF's
empty Annex B row: "Not filled in yet" or, marked No labour, "No labour on
this case". The Telegram side is scripts/test_telegram_ready.py's.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, the PDF render replaced by a stub (the PDF wording is read from
the HTML Chromium would print), Gemini by a fake that fails the test if
anything calls it, and every outside connection refused. No real plate,
name or report value: every value below is made up.
"""
import html as html_lib
import os
import re
import socket
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from fake_secrets import fake_google_key

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="annex-b-reminder-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = fake_google_key("SyFakeCompanyKeyForAnnexBReminder01")
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

import app.ai.structured as structured  # noqa: E402

GEMINI: list[str] = []


def _no_gemini(key=None):
    GEMINI.append("get_client")
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from fastapi.testclient import TestClient  # noqa: E402

import app.api.main as main  # noqa: E402
import app.rendering.renderer as renderer  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.reports import review  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import AuditEntry, Report, User, gen_id  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402


def _fake_render(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% test\n%%EOF\n")


main.render_pdf = _fake_render
app = main.app

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"
W = SimpleNamespace()
SIGN = {"terms_accepted": True, "open_items_ack": True}


def check(cond, label: str, why: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {why}" if why else ""))
    return bool(cond)


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n{name}")
    try:
        fn()
    except Exception as exc:
        FAILURES.append((name, f"crashed: {type(exc).__name__}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


def brief(r) -> str:
    return f"{r.status_code} {r.text[:400]}"


def new_user(name: str, *, role: str = "user", **profile) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{name.lower()}-{gen_id()}@example.com", username=f"{name.lower()}{gen_id()[:6]}",
                    name=name, role=role, password_hash="!", **profile)
        db.add(user)
        db.commit()
        return user.id
    finally:
        db.close()


def signed_in(user_id: str) -> TestClient:
    c = TestClient(app, base_url=BASE)
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user_id))
        db.commit()
    finally:
        db.close()
    c.cookies.set(SESSION_COOKIE, token)
    return c


def blank() -> dict:
    return SecurityIncidentDraft(description="Made-up test case.", category=["Vehicle Collision or Damage"]).model_dump()


# The sign-off's must-have facts (review.MUST_HAVE), made up.
MUST_HAVE_FILLED = {
    "report_id": "TEST REF 0002", "cover_page.date_of_request": "1st January 2026",
    "cover_page.requested_by": "Requester Two", "insurance_details.claim_type": "Third party",
    "insurance_details.workshop_assigned": "Workshop Two", "cover_page.date_of_survey": "2nd January 2026",
    "vehicle_info.plate_number": "TEST 0002", "vehicle_info.make": "Maketwo", "vehicle_info.model": "Modeltwo",
    "vehicle_info.point_of_impact": "Front centre",
}
LINE = {"item_no": "1.0", "description": "Made-up repair and respray of the front panel", "workshop_est": 300.0,
        "adjusted_cost": 250.0}
# An Annex A line whose price the machine filled in and nobody confirmed
# (Stage 1): sign-off's prices_unconfirmed block.
UNCONFIRMED = {"part_name": "Made-up Bumper Clip", "condition": "Replace", "qty": 1, "workshop_est": 12.0,
               "price_source": "book", "price_confirmed": False, "origin": "typed"}


def filled(**extra) -> dict:
    data = blank()
    for key, value in MUST_HAVE_FILLED.items():
        data = review.with_value(data, key, value)
    data.update(extra)
    return data


def mark(na: bool = True) -> dict:
    out = {"by": "Una", "by_id": "u1", "at": "2026-12-10T00:00:00+00:00"}
    if na:
        out["na"] = True
    return out


def new_case(owner_id: str | None, data: dict, status: str = "confirmed") -> str:
    db = SessionLocal()
    try:
        r = Report(channel="manual", reporter_chat_id="dashboard", status=status, owner_id=owner_id,
                   data=data, photo_paths=[], ai_draft={})
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def stored(report_id: str) -> Report:
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        db.expunge(r)
        return r
    finally:
        db.close()


def give_pdf(report_id: str) -> None:
    """Stands in for a PDF made earlier (only the stored path matters here)."""
    db = SessionLocal()
    try:
        db.get(Report, report_id).pdf_path = "storage/pdfs/earlier.pdf"
        db.commit()
    finally:
        db.close()


def signed_off_history(report_id: str) -> bool:
    db = SessionLocal()
    try:
        return db.query(AuditEntry).filter(AuditEntry.report_id == report_id, AuditEntry.action == "signed_off").count() > 0
    finally:
        db.close()


# ---------------------------------------------------------------- sections
def setup() -> None:
    init_db()
    W.admin = new_user("Admin", role="admin")
    # Sees every case, as staff who sign others' cases off do.
    W.signer = new_user("Sam", may_sign_off=True, sees_all_cases=True)
    W.owner = new_user("Una")
    W.a = signed_in(W.admin)
    W.s = signed_in(W.signer)
    W.o = signed_in(W.owner)
    check(W.a.get("/auth/me").status_code == 200, "signed in")


def helpers() -> None:
    empty = blank()
    check(review.labour_missing(empty) is True and review.still_to_fill(empty) == ["annex_b", "annex_c"],
          "a new case: Annex B and Annex C both still to fill in, in tab order", repr(review.still_to_fill(empty)))
    check(review.labour_missing(None) is True and review.still_to_fill(None) == ["annex_b", "annex_c"]
          and review.labour_missing({"annex_b": "junk", "checked": "junk"}) is True
          and review.labour_missing({"annex_b": {"items": 5}}) is True,
          "no data, or odd stored data: still to fill, never a crash")

    blank_line = {**blank(), "annex_b": {"items": [{"description": "   ", "workshop_est": 50.0}, "not a line"]}}
    check(review.labour_missing(blank_line) is True, "a line with a blank description (or not a line) doesn't count")
    one = {**blank(), "annex_b": {"items": [dict(LINE)]}}
    check(review.labour_missing(one) is False and review.still_to_fill(one) == ["annex_c"],
          "one described line: Annex B done, Annex C still to fill", repr(review.still_to_fill(one)))
    na = {**blank(), "checked": {"annex_b": mark()}}
    check(review.labour_missing(na) is False and review.no_labour(na) is True, "\"No labour\" (annex_b N/A): not missing")
    plain = {**blank(), "checked": {"annex_b": mark(na=False)}}
    check(review.labour_missing(plain) is True and review.no_labour(plain) is False,
          "a plain confirm of annex_b (no N/A) settles nothing")

    both = {**blank(), "annex_b": {"items": [dict(LINE)]}, "annex_c": {"agreed_lump_sum": 800.0, "repair_days": 5}}
    check(review.still_to_fill(both) == [], "Annex B with a line and both Annex C figures: nothing to fill")
    zero = {**both, "annex_c": {"agreed_lump_sum": 0, "repair_days": 0}}
    check(review.still_to_fill(zero) == ["annex_c"],
          "a figure of 0 is still to fill: the PDF's letter prints it \"(to be agreed)\" (review L2)")
    days_only = {**both, "annex_c": {"agreed_lump_sum": None, "repair_days": 5}}
    check(review.still_to_fill(days_only) == ["annex_c"], "the lump sum missing: annex_c")
    lump_na = {**days_only, "checked": {"annex_c.agreed_lump_sum": mark()}}
    check(review.still_to_fill(lump_na) == [], "...marked N/A: settled")
    lump_plain = {**days_only, "checked": {"annex_c.agreed_lump_sum": mark(na=False)}}
    check(review.still_to_fill(lump_plain) == ["annex_c"], "...a plain confirm of the empty figure: still to fill")
    blank_text = {**both, "annex_c": {"agreed_lump_sum": "  ", "repair_days": 5}}
    check(review.still_to_fill(blank_text) == ["annex_c"], "a blank text figure is empty")

    words = review.labour_message()
    check("Annex B" in words and "No labour" in words and "admins too" in words,
          "the refusal's words: Annex B, the No labour button, admins too", words)

    rv = review.review_state(blank(), {}, None, signed_off=False)
    check(rv["labour_missing"] is True, "review_state: labour_missing true while Annex B is empty")
    check(review.review_state(one, {}, None, signed_off=False)["labour_missing"] is False
          and review.review_state(na, {}, None, signed_off=False)["labour_missing"] is False,
          "review_state: false with a line, false with No labour")
    check(review.review_state(blank(), {}, None, signed_off=True)["labour_missing"] is False,
          "review_state: false once signed off (nothing more is asked)")
    check(rv["before_sign_off"] == review.missing_before_sign_off(blank()) and len(rv["must_have"]) == len(review.MUST_HAVE),
          "before_sign_off and must_have unchanged")


def sign_off_block() -> None:
    # Everything else ready: only Annex B blocks.
    case = new_case(W.owner, filled())
    rv = W.a.get(f"/reports/{case}").json()["review"]
    check(rv["labour_missing"] is True and rv["before_sign_off"] == [], "GET /reports/{id}: review.labour_missing true",
          repr({k: rv.get(k) for k in ("labour_missing", "before_sign_off")}))
    r = W.a.post(f"/reports/{case}/sign-off", json=SIGN)
    body = r.json()
    check(r.status_code == 409 and body.get("code") == "labour_missing" and body.get("labour_missing") is True,
          "admin, Annex B empty: 409 labour_missing, open_items_ack no way past it", brief(r))
    check(body.get("missing") == [] and body.get("lines") == [] and body.get("detail") == review.labour_message(),
          "...missing and lines there (empty), the detail its message", brief(r))
    check(stored(case).status == "confirmed" and not signed_off_history(case), "...and nothing is signed")
    r = W.s.post(f"/reports/{case}/sign-off", json=SIGN)
    check(r.status_code == 409 and r.json().get("code") == "labour_missing",
          "a \"May sign off\" account: refused the same", brief(r))

    # Blank-description line stored directly: no line.
    blank_line = new_case(W.owner, filled(annex_b={"items": [{"item_no": "1.0", "description": "  ",
                                                             "workshop_est": 80.0, "adjusted_cost": 80.0}]}))
    r = W.a.post(f"/reports/{blank_line}/sign-off", json=SIGN)
    check(r.status_code == 409 and r.json().get("labour_missing") is True,
          "a stored line with a blank description: still refused", brief(r))

    # Together with the must-have facts and the prices: ONE answer.
    bare = new_case(W.owner, blank())
    r = W.a.post(f"/reports/{bare}/sign-off", json=SIGN)
    body = r.json()
    check(r.status_code == 409 and body.get("code") == "must_have" and body.get("labour_missing") is True
          and body.get("missing") and body.get("lines") == [],
          "must-have facts missing and Annex B empty: one 409, code must_have, labour_missing true", brief(r))
    check(body.get("detail") == f"{review.must_have_message(body['missing'])} {review.labour_message()}",
          "...its detail both messages", body.get("detail", ""))
    priced = new_case(W.owner, filled(annex_a={"items": [dict(UNCONFIRMED)]}))
    r = W.a.post(f"/reports/{priced}/sign-off", json=SIGN)
    body = r.json()
    check(r.status_code == 409 and body.get("code") == "prices_unconfirmed" and body.get("labour_missing") is True
          and len(body.get("lines") or []) == 1 and body.get("missing") == [],
          "a price unconfirmed and Annex B empty: one 409, code prices_unconfirmed, labour_missing true", brief(r))
    check(body.get("detail") == f"{review.prices_message(body['lines'])} {review.labour_message()}",
          "...its detail both messages", body.get("detail", ""))
    all_three = new_case(W.owner, {**blank(), "annex_a": {"items": [dict(UNCONFIRMED)]}})
    body = W.a.post(f"/reports/{all_three}/sign-off", json=SIGN).json()
    check(body.get("code") == "must_have" and body.get("missing") and body.get("lines") and body.get("labour_missing") is True
          and body.get("detail", "").endswith(review.labour_message()),
          "all three: code must_have, every list, every message", repr(body)[:300])
    with_line = new_case(W.owner, {**blank(), "annex_b": {"items": [dict(LINE)]}})
    body = W.a.post(f"/reports/{with_line}/sign-off", json=SIGN).json()
    check(body.get("code") == "must_have" and body.get("labour_missing") is False and "Annex B" not in body.get("detail", ""),
          "must-have facts only (Annex B has a line): labour_missing false, no Annex B words", repr(body)[:300])

    # "No labour" on the Annex B tab lets it through.
    give_pdf(case)
    r = W.o.put(f"/reports/{case}/checked", json={"set": {"annex_b": {"na": True}}})
    check(r.status_code == 200 and r.json()["review"]["labour_missing"] is False,
          "the owner presses No labour: review.labour_missing false", brief(r))
    check(stored(case).pdf_path is None,
          "...and the stored PDF is cleared: its Annex B row said \"Not filled in yet\" (review M1)")
    undo = new_case(W.owner, filled(checked={"annex_b": mark()}))
    give_pdf(undo)
    r = W.o.put(f"/reports/{undo}/checked", json={"clear": ["annex_b"]})
    check(r.status_code == 200 and stored(undo).pdf_path is None,
          "Undo of No labour clears the stored PDF too (it said \"No labour on this case.\")", brief(r))
    other = new_case(W.owner, filled())
    give_pdf(other)
    r = W.o.put(f"/reports/{other}/checked", json={"set": {"vehicle_info.color": {}}})
    check(r.status_code == 200 and stored(other).pdf_path == "storage/pdfs/earlier.pdf",
          "a confirm of another field leaves the stored PDF alone, as before", brief(r))
    rows = {row["id"]: row for row in W.a.get("/reports").json()}
    check(rows[case]["annex_b_empty"] is False, "...GET /reports: annex_b_empty false")
    r = W.a.post(f"/reports/{case}/sign-off", json=SIGN)
    check(r.status_code == 200 and stored(case).status == "Signed Off", "...and the admin signs it off", brief(r))

    # One described line, saved on the Annex B tab, lets it through.
    r = W.o.put(f"/reports/{blank_line}/annex-b", json={"items": [{"description": "Made-up respray", "workshop_est": 120}]})
    check(r.status_code == 200, "a line saved on the Annex B tab", brief(r))
    r = W.s.post(f"/reports/{blank_line}/sign-off", json=SIGN)
    check(r.status_code == 200 and stored(blank_line).status == "Signed Off",
          "...and the \"May sign off\" account signs it off", brief(r))

    # Annex C is a reminder only: both figures empty never block.
    no_c = new_case(W.owner, filled(annex_b={"items": [dict(LINE)]}))
    check(review.still_to_fill(stored(no_c).data) == ["annex_c"], "a case with Annex C still empty")
    r = W.a.post(f"/reports/{no_c}/sign-off", json=SIGN)
    check(r.status_code == 200, "...signs off: Annex C never blocks", brief(r))


def list_field() -> None:
    open_case = new_case(W.owner, filled())
    lined = new_case(W.owner, filled(annex_b={"items": [dict(LINE)]}))
    marked = new_case(W.owner, filled(checked={"annex_b": mark()}))
    signed = new_case(W.owner, {**blank(), "sign_off": {"status": "Signed Off"}}, status="Signed Off")
    signed_data = new_case(W.owner, {**blank(), "sign_off": {"status": "Signed Off"}}, status="confirmed")
    # The admin's own draft: Una's day of made-up cases is over the
    # daily case cap for accounts without staff ticks.
    r = W.a.post("/intake")
    check(r.status_code == 200, "a new draft", brief(r))
    draft = r.json()["id"]
    rows = {row["id"]: row for row in W.a.get("/reports").json()}
    check(all("annex_b_empty" in row for row in rows.values()), "every row carries annex_b_empty")
    check(rows[open_case]["annex_b_empty"] is True, "a filed case, Annex B empty: true")
    check(rows[lined]["annex_b_empty"] is False and rows[marked]["annex_b_empty"] is False,
          "a line, or No labour: false")
    check(rows[signed]["annex_b_empty"] is False and rows[signed_data]["annex_b_empty"] is False,
          "a signed-off case (by status or by its sign-off record): false")
    check(rows[draft]["annex_b_empty"] is False, "a draft: false (the wizard shows its own)")
    odd = new_case(W.owner, {**blank(), "annex_b": ["not", "a", "table"], "checked": "junk"})
    rows = {row["id"]: row for row in W.a.get("/reports").json()}
    check(rows[odd]["annex_b_empty"] is True, "odd stored data: the list still answers (true)")


def text_of(html: str) -> str:
    body = re.sub(r"<style.*?</style>", " ", html, flags=re.S)
    return " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def render_html(report: dict) -> str:
    """The HTML handed to Chromium, without launching it."""
    captured: list[str] = []
    real = renderer.html_to_pdf
    renderer.html_to_pdf = lambda html, path, slot_wait=None: captured.append(html)
    try:
        renderer.render_pdf(report, [], str(_tmp / "captured.pdf"), report_id="unsaved", unverified=False,
                            include_photos=False)
    finally:
        renderer.html_to_pdf = real
    return text_of(captured[0])


def annex_b_page(text: str) -> str:
    start = text.index("Annex B : Adjustment on Labour and Spray Painting")
    return text[start:text.index("TOTAL FOR LABOUR", start)]


def pdf_wording() -> None:
    empty = annex_b_page(render_html(filled()))
    check("Not filled in yet – to be added by the surveyor." in empty and "No labour" not in empty,
          "the PDF's empty Annex B: \"Not filled in yet – to be added by the surveyor.\"", empty)
    na = annex_b_page(render_html(filled(checked={"annex_b": mark()})))
    check("No labour on this case." in na and "Not filled in yet" not in na,
          "marked No labour: \"No labour on this case.\"", na)
    plain = annex_b_page(render_html(filled(checked={"annex_b": mark(na=False)})))
    check("Not filled in yet" in plain, "a plain confirm of annex_b: still \"Not filled in yet\"", plain)
    blank_row = annex_b_page(render_html(filled(annex_b={"items": [{"description": "  ", "workshop_est": 50.0}]})))
    check("Not filled in yet – to be added by the surveyor." in blank_row and "50.00" not in blank_row,
          "a stored line with a blank description isn't printed: the table says it's empty (review L3)", blank_row)
    lined = annex_b_page(render_html(filled(annex_b={"items": [dict(LINE)]})))
    check(LINE["description"] in lined and "Not filled in yet" not in lined and "No labour" not in lined,
          "with a line: the line, no empty-table words", lined)
    signed = annex_b_page(render_html(filled(sign_off={"status": "Signed Off"})))
    check("No labour recorded." in signed and "Not filled in yet" not in signed,
          "signed off (before the Annex B block) with an empty Annex B: \"No labour recorded.\"", signed)
    check(renderer.report_view(filled())["labour_na"] is False
          and renderer.report_view(filled(checked={"annex_b": mark()}))["labour_na"] is True,
          "report_view's labour_na follows the No labour mark")


def no_ai() -> None:
    check(not GEMINI, "no Gemini call anywhere in this test", repr(GEMINI))


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("labour_missing, still_to_fill, review_state", helpers),
        ("sign-off: Annex B empty is a block, in one answer with the others", sign_off_block),
        ("GET /reports: annex_b_empty", list_field),
        ("the PDF's empty Annex B", pdf_wording),
        ("no AI", no_ai),
    ):
        run_section(name, fn)
    print(f"\ntest_annex_b_reminder: {PASSED[0]} checks passed, {len(FAILURES)} failed")
    if FAILURES:
        for section, label in FAILURES:
            print(f"  FAIL [{section}] {label}")
        return 1
    print("\nALL ANNEX B REMINDER CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_())
