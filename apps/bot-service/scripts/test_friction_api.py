"""The everyday-friction fixes on the API side (owner, 26 Nov 2026):

- H4: a case's PDF is never kept by the browser. report_v1.pdf is rendered
  again in place after every save, so /files sends it with no-store (photos
  keep their year), its address carries ?v=<mtime> that moves with each
  render, and infra/nginx.conf sends the same no-store for *.pdf.
- H5: opening a case (GET /reports/{id}) never renders the PDF; without a
  stored one pdf_url is null and the download renders it then.
- B6b: GET /reports/same-plate, the duplicate-plate warning: plates match
  whatever their case, spaces or hyphens; only cases this person may list;
  drafts and signed-off cases count; the case being edited is left out;
  newest first, at most 5; nothing for fewer than 3 characters.

    python scripts/test_friction_api.py

Offline: no AI, Chromium is a fake that writes a stub PDF; a temporary
database and storage folder.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
_tmp = tempfile.mkdtemp(prefix="friction-api-test-")
os.environ["STORAGE_DIR"] = _tmp
os.environ["SECRETS_DIR"] = tempfile.mkdtemp(prefix="secrets-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp, 'test.db').as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""
os.environ.pop("ENABLE_API_DOCS", None)
os.environ.pop("GEMINI_API_KEY", None)

from auth_helpers import sign_in  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app.api.main as main_api  # noqa: E402
from app.api.main import app  # noqa: E402
from app.rendering import renderer  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import Report, gen_id  # noqa: E402
from app.storage import files as storage_files  # noqa: E402

BASE = "https://carlink.test"
FAILURES: list[str] = []


def _fake_chromium_pdf(_html: str, output_path: str) -> None:
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% test\n%%EOF\n")


renderer._chromium_pdf = _fake_chromium_pdf


def check(cond: bool, label: str, detail: str = "") -> None:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"  -- {detail}" if detail else ""))


def person(role: str = "user", name: str = "Test Person", **ticks):
    c = TestClient(app, base_url=BASE)
    user_id = sign_in(c, role=role, name=name, **ticks)
    return SimpleNamespace(c=c, id=user_id)


def new_case(p, plate: str = "SKA1111A") -> str:
    r = p.c.post("/reports", json={"draft": {"category": ["Vehicle Collision or Damage"], "description": "Rear-ended",
                                             "vehicle_info": {"plate_number": plate}}})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def stored(rid: str) -> Report:
    db = SessionLocal()
    try:
        return db.get(Report, rid)
    finally:
        db.close()


def drop_pdf(rid: str) -> None:
    db = SessionLocal()
    try:
        db.get(Report, rid).pdf_path = None
        db.commit()
    finally:
        db.close()


def add_row(owner_id: str | None, plate, *, status: str = "confirmed", age_days: float = 0.0, ref: str | None = None,
            signed: bool = False) -> str:
    """A case written straight to the database, with its own age (newest
    first is checked) -- a dashboard case, so every list covers it."""
    data = {"category": ["Vehicle Collision or Damage"], "vehicle_info": {"plate_number": plate}}
    if ref:
        data["report_id"] = ref
    if signed:
        data["sign_off"] = {"status": "Signed Off"}
    rid = gen_id()
    db = SessionLocal()
    try:
        db.add(Report(id=rid, status=status, channel="dashboard", reporter_chat_id="test", data=data, photo_paths=[],
                      owner_id=owner_id, created_at=datetime.now(timezone.utc) - timedelta(days=age_days)))
        db.commit()
    finally:
        db.close()
    return rid


def same_plate(p, plate: str, exclude: str | None = None):
    params = {"plate": plate}
    if exclude:
        params["exclude"] = exclude
    return p.c.get("/reports/same-plate", params=params)


def ids(r) -> list[str]:
    return [m["id"] for m in r.json()["matches"]]


def pdf_caching() -> None:
    print("H4 / H5: the case's PDF")
    admin = person("admin", "Ada Admin")
    rid = new_case(admin)
    path = stored(rid).pdf_path
    check(bool(path) and Path(path).exists() and path.endswith("report_v1.pdf"), "filing renders report_v1.pdf", repr(path))

    # Opening a case never renders, with or without a stored PDF.
    calls = []

    def counting(*a, **kw):
        calls.append(a)
        raise RuntimeError("GET /reports/{id} must not render")

    with mock.patch.object(main_api, "render_pdf", counting):
        r = admin.c.get(f"/reports/{rid}")
        url = r.json().get("pdf_url") or ""
        check(r.status_code == 200 and url.startswith("/files/incidents/") and "report_v1.pdf?v=" in url,
              "with a stored PDF: pdf_url is its /files address with ?v=", url)
        check(url.endswith(f"?v={Path(path).stat().st_mtime_ns}"), "...the version is the file's mtime", url)
        drop_pdf(rid)
        r = admin.c.get(f"/reports/{rid}")
        check(r.status_code == 200 and r.json()["pdf_url"] is None, "a save dropped the PDF: pdf_url is null", r.text[:200])
        check(stored(rid).pdf_path is None, "...and nothing was rendered or written")
        Path(path).unlink()
        db = SessionLocal()
        try:
            db.get(Report, rid).pdf_path = path
            db.commit()
        finally:
            db.close()
        r = admin.c.get(f"/reports/{rid}")
        check(r.status_code == 200 and r.json()["pdf_url"] is None, "a pdf_path whose file is gone: pdf_url is null too")
    check(calls == [], "opening the case never called render_pdf", f"{len(calls)} calls")

    # The download renders it, as before; the next render moves ?v=.
    r = admin.c.get(f"/reports/{rid}/download")
    check(r.status_code == 200 and r.headers["cache-control"] == "no-store" and r.content.startswith(b"%PDF"),
          "the download renders it then (no-store)", str(r.status_code))
    first = admin.c.get(f"/reports/{rid}").json()["pdf_url"]
    pdf = Path(stored(rid).pdf_path)
    later = pdf.stat().st_mtime_ns + 5_000_000_000
    r = admin.c.post(f"/reports/{rid}/render-pdf")
    os.utime(pdf, ns=(later, later))  # a coarse clock could give the same mtime
    second = admin.c.get(f"/reports/{rid}").json()["pdf_url"]
    check(r.status_code == 200 and "?v=" in r.json()["pdf_url"], "render-pdf answers the versioned address", r.text[:200])
    check(first and second and first != second and first.split("?")[0] == second.split("?")[0],
          "a re-render in place gives the same file a new address", f"{first} -> {second}")
    r = admin.c.put(f"/reports/{rid}", json={"draft": {"category": ["Other"], "description": "edited"}})
    check(r.status_code == 200 and (r.json()["pdf_url"] is None or "?v=" in r.json()["pdf_url"]),
          "PUT /reports answers the versioned address (or none)", r.text[:200])

    # /files: the PDF is no-store, a photo keeps its year.
    pdf_url = admin.c.get(f"/reports/{rid}").json()["pdf_url"] or admin.c.post(f"/reports/{rid}/render-pdf").json()["pdf_url"]
    r = admin.c.get(pdf_url)
    check(r.status_code == 200 and r.headers["cache-control"] == "no-store" and r.content.startswith(b"%PDF"),
          "/files sends the PDF with Cache-Control: no-store", f"{r.status_code} {r.headers.get('cache-control')}")
    r = admin.c.get(pdf_url.split("?")[0].replace(".pdf", ".PDF"))
    check(r.status_code == 404 or r.headers.get("cache-control") == "no-store", "...whatever the case of .pdf")
    photo = storage_files.incident_dir(rid) / "photos" / "photo_00.jpg"
    buf = BytesIO()
    Image.new("RGB", (32, 24), (90, 120, 200)).save(buf, "JPEG")
    photo.write_bytes(buf.getvalue())
    r = admin.c.get(storage_files.to_public_url(str(photo)))
    check(r.status_code == 200 and r.headers["cache-control"] == "private, max-age=31536000, immutable",
          "a photo keeps private, max-age=31536000, immutable", f"{r.status_code} {r.headers.get('cache-control')}")
    other = person("user", "Olly Other")
    r = other.c.get(pdf_url)
    check(r.status_code == 404, "someone who can't see the case gets 404 for the versioned PDF address", str(r.status_code))

    conf = (REPO / "infra" / "nginx.conf").read_text(encoding="utf-8")
    start = conf.index("location ^~ /files/incidents/ {")
    block = conf[start:conf.index("location ^~ /files/intake/", start)]
    nested = block[block.index("location ~* \\.pdf$ {"):] if "location ~* \\.pdf$ {" in block else ""
    check(bool(nested), "nginx: a .pdf location nested in /files/incidents/", block[:120])
    check('add_header Cache-Control "no-store" always;' in nested and "proxy_hide_header Cache-Control;" in nested
          and "proxy_pass http://api:8000;" in nested,
          "...sending no-store, hiding the API's header, passing the URI unchanged")
    check('add_header Cache-Control "private, max-age=31536000, immutable";' in block[:block.index("location ~*")],
          "...while the photos keep their year")


def plate_check() -> None:
    print("B6b: GET /reports/same-plate")
    admin = person("admin", "Ada Admin")
    seer = person("user", "Sam Seer", sees_all_cases=True)
    alice = person("user", "Alice Plain")
    bob = person("user", "Bob Plain")

    mine = add_row(alice.id, "SLK 3063-Z", ref="CL 10001", age_days=3)
    draft = add_row(alice.id, "slk3063z", status="intake", age_days=1)
    bobs = add_row(bob.id, "SLK3063Z", age_days=2)
    signed = add_row(bob.id, "SLK-3063Z", status="Signed Off", signed=True, age_days=5)
    add_row(alice.id, "SLK3063Y", age_days=0)  # another car
    add_row(alice.id, None, age_days=0)  # no plate recorded

    r = same_plate(alice, "  slk 3063 z ")
    check(r.status_code == 200 and r.json()["plate"] == "SLK3063Z", "the plate is compared upper case, without spaces", r.text[:200])
    check(ids(r) == [draft, mine], "a plain user sees only their own cases, newest first (the draft too)", str(ids(r)))
    match = {m["id"]: m for m in r.json()["matches"]}
    check(match[mine]["report_id"] == "CL 10001" and match[mine]["plate_number"] == "SLK 3063-Z"
          and match[mine]["signed_off"] is False and match[mine]["owner"]["id"] == alice.id
          and datetime.fromisoformat(match[mine]["created_at"]).utcoffset() == timedelta(0),
          "each match: id, Our Ref, the plate as typed, status, signed_off, created_at, owner", str(match[mine]))
    check(match[draft]["status"] == "intake" and match[draft]["report_id"] is None, "...a draft has status intake, no Our Ref")
    r = same_plate(bob, "SLK3063Z")
    check(set(ids(r)) == {bobs, signed} and not ({mine, draft} & set(ids(r))), "Bob never sees Alice's cases", str(ids(r)))
    check({m["id"]: m["signed_off"] for m in r.json()["matches"]}[signed] is True, "...a signed-off case is flagged")

    for who, label in ((admin, "an admin"), (seer, '"see all cases" staff')):
        r = same_plate(who, "slk-3063z")
        check(ids(r) == [draft, bobs, mine, signed], f"{label} sees every case with the plate, newest first", str(ids(r)))
    r = same_plate(admin, "SLK3063Z", exclude=mine)
    check(mine not in ids(r) and len(ids(r)) == 3, "exclude= leaves out the case being edited", str(ids(r)))

    for short in ("", "S1", " - a ", "--"):
        r = same_plate(admin, short)
        check(r.status_code == 200 and r.json()["matches"] == [], f"fewer than 3 characters ({short!r}): no matches", r.text[:120])
    r = admin.c.get("/reports/same-plate")
    check(r.status_code == 200 and r.json()["matches"] == [], "no plate at all: no matches")

    many = [add_row(admin.id, "SMX 1 A", age_days=10 + i) for i in range(7)]
    r = same_plate(admin, "SMX1A")
    check(ids(r) == many[:main_api.SAME_PLATE_LIMIT] and main_api.SAME_PLATE_LIMIT == 5, "at most 5, the newest", str(ids(r)))

    with mock.patch.object(main_api, "render_pdf", side_effect=AssertionError("rendered")):
        before = {rid: (stored(rid).data, stored(rid).status) for rid in (mine, bobs)}
        same_plate(admin, "SLK3063Z")
        check(all((stored(rid).data, stored(rid).status) == before[rid] for rid in before), "read only: nothing written")

    anon = TestClient(app, base_url=BASE)
    r = anon.get("/reports/same-plate", params={"plate": "SLK3063Z"})
    check(r.status_code == 401, "signed out: 401", str(r.status_code))
    r = admin.c.get(f"/reports/{mine}")
    check(r.status_code == 200 and r.json()["id"] == mine, "GET /reports/{id} still opens a case (not swallowed by same-plate)")


if __name__ == "__main__":
    pdf_caching()
    plate_check()
    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED:")
        for f in FAILURES:
            print("  -", f)
        sys.exit(1)
    print("\nall friction API checks passed")
