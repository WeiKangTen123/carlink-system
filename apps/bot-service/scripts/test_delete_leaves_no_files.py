"""QA: every way a case or a draft is deleted leaves none of its photos,
PDFs or Excel files on disk (QA plan 2026-12-20, group G9, card Q6).

    python scripts/test_delete_leaves_no_files.py

Each way, on a case or draft that has its files where Carlink keeps them:

    a filed case      incidents/<year>/<month>/<id>/ in two months (photos,
                      thumbnails, previews, the PDF's copies, the PDF, the
                      no-photos PDF, the Excel, a half-written part file)
                      and a stray intake/<id>/ folder
    a draft           intake/<id>/ (photo, thumbnail, preview)

    1  DELETE /reports/{id}, a filed case (an admin)
    2  DELETE /reports/{id}, the owner's own unfinished draft
    3  DELETE /reports/{id}, a public report staff had taken
    4  POST /inbox/{id}/discard (an untaken public report)
    5  /withdraw in the public bot (telegram_public._withdraw_one)
    6  the sweep: an untaken public report after 30 days
    7  the sweep: a staff draft idle for 7 days
    8  the sweep: a taken public report idle for 7 days
    9  the retention clean-up ("on"): a case signed off 7+ years ago
    10 the Telegram chat letting go of its draft (telegram_bridge.let_go)

After each: no file or folder anywhere under STORAGE_DIR whose path names
the case, and no row of it left in the case tables.

Known gaps, checked as such (QA results Q6; flip known_gap() to check()
when fixed):
  QA-G9-2  an Excel download that overlaps an admin's DELETE writes the
           file back after the delete, and no sweep ever removes it (the
           leftover sweep covers only the retention clean-up's deletes;
           the orphan-folder sweep only intake/)
  QA-G9-3  the reading's close-ups of a case's photos (ai_derived/crops/,
           settings.intake_read_crops, OFF in production on 23 Dec 2026)
           outlive the delete until the 7-day ai_derived sweep

Offline: a temporary STORAGE_DIR and database, made-up data and synthetic
images only, the PDF render a stub, no AI, no network.
"""
import io
import os
import shutil
import socket
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass

_tmp = Path(tempfile.mkdtemp(prefix="delete-files-test-"))
STORAGE = (_tmp / "storage").resolve()
STORAGE.mkdir()
# Forced, not setdefault: this test deletes case folders.
os.environ["STORAGE_DIR"] = str(STORAGE)
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ.pop("RETENTION_CLEANUP", None)
os.environ["LEARNED_LINKS_REBUILD"] = "off"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app.api.main as main  # noqa: E402
from app.auth.core import SESSION_COOKIE, audit, create_session  # noqa: E402
from app.auth.passwords import hash_password  # noqa: E402
from app.channels import telegram_public  # noqa: E402
from app.config import settings  # noqa: E402
from app.intake import cleanup, crops, public, telegram_bridge  # noqa: E402
from app.reports import retention  # noqa: E402
from app.reports.case_delete import delete_case_parts  # noqa: E402
from app.reports.db import SessionLocal, engine, init_db  # noqa: E402
from app.reports.models import (  # noqa: E402
    AiRun,
    AuditEntry,
    IntakePhoto,
    IntakeSession,
    PublicSubmission,
    Report,
    User,
    gen_id,
)
from app.storage.files import generate_preview, generate_thumbnail  # noqa: E402


def _fake_render(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% made-up test PDF\n%%EOF\n")


main.render_pdf = _fake_render

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[str] = []
GAPS: list[str] = []
BASE = "https://carlink.test"


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {str(why)[:800]}" if why else ""))
    return bool(cond)


def known_gap(gap_present, gap_id: str, label: str, why="") -> None:
    """A finding written down by QA, not fixed here: passes while the gap is
    as found, FAILS once it is gone -- then turn this into a check()."""
    if gap_present:
        PASSED[0] += 1
        GAPS.append(f"{gap_id}: {label}")
        print(f"    gap  {gap_id}: {label} (known; see the QA results)")
    else:
        FAILURES.append(f"{gap_id} looks fixed: {label}")
        print(f"    FAIL {gap_id} looks fixed: {label} -- make this a check()" + (f"\n         {why}" if why else ""))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def naive(at: datetime) -> datetime:
    return at.astimezone(timezone.utc).replace(tzinfo=None)


_n = [0]


def _next() -> int:
    _n[0] += 1
    return _n[0]


def jpeg(seed: int) -> bytes:
    """A synthetic photo (a flat colour with a block): no real picture."""
    img = Image.new("RGB", (640, 480), ((seed * 37) % 256, (seed * 91) % 256, 120))
    for x in range(200, 360):
        for y in range(150, 300):
            img.putpixel((x, y), (250, 250, 250))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80)
    return out.getvalue()


def left_of(rid: str) -> list[str]:
    """Every file or folder under STORAGE_DIR whose path names the case."""
    return sorted(p.relative_to(STORAGE).as_posix() for p in STORAGE.rglob("*") if rid in p.relative_to(STORAGE).as_posix())


def rows_of(rid: str) -> list[str]:
    """The case tables that still have a row of it. (Not ai_runs nor the
    history: DELETE /reports/{id} keeps those on purpose, for AI usage and
    who-did-what; the retention clean-up removes them.)"""
    db = SessionLocal()
    try:
        out = []
        for model in (Report, IntakeSession, IntakePhoto, PublicSubmission):
            column = model.id if model is Report else model.report_id
            if db.query(model).filter(column == rid).first() is not None:
                out.append(model.__tablename__)
        return out
    finally:
        db.close()


PASSWORD_HASH = hash_password("Leakville-Delete-Test-Password-9")


def add_user(role: str = "user", **ticks) -> User:
    n = _next()
    db = SessionLocal()
    try:
        u = User(email=f"leakville.staff{n}@example.com", username=f"leakvillestaff{n}", name=f"Leakville Staff {n}",
                 role=role, password_hash=PASSWORD_HASH, active=True, **ticks)
        db.add(u)
        db.commit()
        db.refresh(u)
        db.expunge(u)
        return u
    finally:
        db.close()


def client_for(user: User, *, raise_server_exceptions: bool = True) -> TestClient:
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user.id))
        db.commit()
    finally:
        db.close()
    c = TestClient(main.app, base_url=BASE, raise_server_exceptions=raise_server_exceptions)
    c.cookies.set(SESSION_COOKIE, token)
    return c


def filed_case(*, owner: User | None, signed_at: datetime | None = None, files: bool = True) -> str:
    """A filed case with files in two month folders, and a stray intake/
    folder (a draft turned into a case another way)."""
    n = _next()
    rid = gen_id()
    at = signed_at or naive(now_utc()) - timedelta(days=60)
    sign_off = ({"status": "Signed Off", "signature_date": signed_at.replace(tzinfo=timezone.utc).isoformat(),
                 "surveyor_name": "Leakville Surveyor"} if signed_at else {"status": "Draft"})
    db = SessionLocal()
    try:
        db.add(Report(id=rid, status="Signed Off" if signed_at else "Draft", channel="dashboard", reporter_chat_id="1",
                      data={"vehicle_info": {"plate_number": f"TST {n:04d} F"}, "sign_off": sign_off},
                      photo_paths=[], owner_id=owner.id if owner else None, created_at=at - timedelta(days=3)))
        db.flush()
        db.add(AiRun(report_id=rid, kind="read", channel="dashboard", status="ok", started_at=at))
        db.add(AuditEntry(report_id=rid, user_id=owner.id if owner else None, user_name="Leakville", action="created",
                          detail="", created_at=at - timedelta(days=3)))
        if signed_at:
            db.add(AuditEntry(report_id=rid, user_id=None, user_name="Leakville", action="signed_off", detail="",
                              created_at=signed_at))
        db.commit()
    finally:
        db.close()
    if files:
        first, second = at - timedelta(days=3), at + timedelta(days=35)
        photos = STORAGE / "incidents" / f"{first.year:04d}" / f"{first.month:02d}" / rid / "photos"
        photos.mkdir(parents=True, exist_ok=True)
        photo = photos / "photo_00.jpg"
        photo.write_bytes(jpeg(n))
        generate_thumbnail(str(photo))
        generate_preview(str(photo))
        (photos / "photo_00_pdf.jpg").write_bytes(jpeg(n))
        later = STORAGE / "incidents" / f"{second.year:04d}" / f"{second.month:02d}" / rid
        later.mkdir(parents=True, exist_ok=True)
        for name in ("report_v1.pdf", f"{rid}_nophotos.pdf", f"{rid}.xlsx", f"{rid}.ab12cd34.part.pdf"):
            (later / name).write_bytes(b"made-up " + name.encode())
        stray = STORAGE / "intake" / rid
        stray.mkdir(parents=True, exist_ok=True)
        (stray / "left-from-a-draft.jpg").write_bytes(jpeg(n + 1))
    return rid


def staff_draft(*, owner: User, idle_days: float = 0, channel: str = "dashboard", chat_seen: str | None = None) -> str:
    """An unfinished draft with one photo (and its thumbnail and preview)
    in intake/{id}/."""
    n = _next()
    rid = gen_id()
    at = naive(now_utc()) - timedelta(days=idle_days)
    folder = STORAGE / "intake" / rid
    folder.mkdir(parents=True)
    pid = gen_id()
    photo = folder / f"{pid}.jpg"
    body = jpeg(n)
    photo.write_bytes(body)
    generate_thumbnail(str(photo))
    generate_preview(str(photo))
    db = SessionLocal()
    try:
        db.add(Report(id=rid, status="intake", channel=channel, reporter_chat_id="1",
                      data={"vehicle_info": {"plate_number": f"TST {n:04d} D"}}, photo_paths=[], owner_id=owner.id,
                      created_at=at))
        db.flush()
        db.add(IntakeSession(report_id=rid, stage="review", updated_at=at, chat_seen=chat_seen))
        db.add(IntakePhoto(id=pid, report_id=rid, position=0, original_name="photo.jpg", path=str(photo),
                           sha256="0" * 64, size_bytes=len(body), created_at=at))
        db.commit()
    finally:
        db.close()
    return rid


def public_report(*, sent_days_ago: float = 0, tg: str | None = None) -> tuple[str, str]:
    """A public report saved the bot's own way (public.save_submission),
    with one synthetic photo. Returns (id, the sender's Telegram id)."""
    n = _next()
    tg = tg or f"7700{n:06d}"
    src = _tmp / f"sent-{n}.jpg"
    src.write_bytes(jpeg(n))
    form = public.Form(telegram_user_id=tg, name=f"Leakville Sender {n}", role="driver", phone=f"+6580{n:06d}",
                       statement="A made-up report for the delete test.", consent_at=now_utc(),
                       plate=f"TST {n:04d} P", when_where="Jalan Leakville", photo_count_sent=1)
    rid, _ref = public.save_submission(form, [str(src)], now=now_utc() - timedelta(days=sent_days_ago))
    return rid, tg


def take(rid: str, user: User, days_ago: float = 0) -> None:
    db = SessionLocal()
    try:
        public.take(db, rid, db.get(User, user.id), now=now_utc() - timedelta(days=days_ago))
        db.commit()
    finally:
        db.close()


def has_files(rid: str) -> bool:
    return bool([p for p in STORAGE.rglob("*") if p.is_file() and rid in p.relative_to(STORAGE).as_posix()])


def gone(rid: str, label: str, had: bool) -> None:
    check(had, f"{label}: the case had files to begin with")
    check(not left_of(rid), f"{label}: no file or folder of it left on disk", left_of(rid))
    check(not rows_of(rid), f"{label}: no row of it left", rows_of(rid))


# ---------------------------------------------------------------- the ways


def run() -> None:
    init_db()
    admin = add_user("admin")
    staff = add_user("user", sees_all_cases=True, may_sign_off=True)
    ac, sc = client_for(admin), client_for(staff)

    print("\n1-3. DELETE /reports/{id}")
    rid = filed_case(owner=staff)
    had = has_files(rid)
    r = ac.delete(f"/reports/{rid}")
    check(r.status_code == 200, "an admin deletes a filed case: 200", r.text[:200])
    gone(rid, "1 filed case", had)

    rid = staff_draft(owner=staff)
    had = has_files(rid)
    r = sc.delete(f"/reports/{rid}")
    check(r.status_code == 200, "the owner deletes their own draft: 200", r.text[:200])
    gone(rid, "2 own draft", had)

    rid, _tg = public_report()
    take(rid, staff)
    had = has_files(rid)
    r = sc.delete(f"/reports/{rid}")
    check(r.status_code == 200, "staff delete a public report they took: 200", r.text[:200])
    gone(rid, "3 taken public report", had)

    print("\n4-5. the Public Inbox and the reporter")
    rid, _tg = public_report()
    had = has_files(rid)
    r = ac.post(f"/inbox/{rid}/discard", json={"reason": "test"})
    check(r.status_code == 200, "an admin discards an untaken report: 200", r.text[:200])
    gone(rid, "4 discarded", had)

    rid, tg = public_report()
    had = has_files(rid)
    outcome = telegram_public._withdraw_one(rid, tg)
    check(outcome == "deleted", "/withdraw of a report still in the inbox: deleted", outcome)
    gone(rid, "5 withdrawn", had)

    print("\n6-8. the 6-hourly sweep")
    expired, _tg = public_report(sent_days_ago=31)
    idle = staff_draft(owner=staff, idle_days=8)
    taken_idle, _tg = public_report(sent_days_ago=9)
    take(taken_idle, staff, days_ago=9)
    had = {r_: has_files(r_) for r_ in (expired, idle, taken_idle)}
    result = cleanup.sweep()
    check(expired in result["public_expired"] and {idle, taken_idle} <= set(result["drafts"]),
          "the sweep took the three", {k: result[k] for k in ("public_expired", "drafts")})
    gone(expired, "6 untaken after 30 days", had[expired])
    gone(idle, "7 staff draft idle 7 days", had[idle])
    gone(taken_idle, "8 taken public report idle 7 days", had[taken_idle])

    print("\n9. the retention clean-up")
    old = filed_case(owner=staff, signed_at=naive(now_utc()).replace(year=now_utc().year - 8))
    had = has_files(old)
    settings.retention_cleanup = "on"
    try:
        report = retention.run(force=True)
    finally:
        settings.retention_cleanup = "off"
    check(report and report["cases"]["this_run"] == 1 and report["failed"] == 0, "it deleted the case", report)
    gone(old, "9 retention", had)

    print("\n10. the Telegram chat lets go of its draft")
    rid = staff_draft(owner=staff, channel=telegram_bridge.CHANNEL, chat_seen="x" * 16)
    had = has_files(rid)
    outcome = telegram_bridge.let_go(rid, force=True)
    check(outcome == "dropped", "let_go(force) drops the chat's draft", outcome)
    gone(rid, "10 Telegram let go", had)

    print("\nQA-G9-2. an Excel download overlapping an admin's DELETE")
    from app.rendering import xlsx_export

    rid = filed_case(owner=staff)
    real_render = xlsx_export.render_xlsx

    def render_while_deleted(data, out, report_id=None, **kw):
        # The admin's DELETE lands while the workbook is being made: the
        # route's own steps (api/main.delete_report), committed.
        db = SessionLocal()
        try:
            delete_case_parts(db, report_id)
            audit(db, None, "deleted", report_id, detail="")
            db.delete(db.get(Report, report_id))
            db.commit()
        finally:
            db.close()
        return real_render(data, out, report_id=report_id, **kw)

    xlsx_export.render_xlsx = render_while_deleted
    try:
        # A 500 is the route's answer here (its case row is gone under it).
        r = client_for(staff, raise_server_exceptions=False).get(f"/reports/{rid}/download.xlsx")
    finally:
        xlsx_export.render_xlsx = real_render
    check(not rows_of(rid), "the case is deleted", rows_of(rid))
    print(f"    (the download answered {r.status_code})")
    after_delete = left_of(rid)
    # The sweeps that could remove it: the next 6-hourly sweep, a week on,
    # with the retention clean-up on (its leftover sweep runs then).
    settings.retention_cleanup = "on"
    try:
        cleanup.sweep(now_utc() + timedelta(days=8))
    finally:
        settings.retention_cleanup = "off"
    after_sweeps = left_of(rid)
    known_gap(any(p.endswith(f"{rid}.xlsx") for p in after_sweeps), "QA-G9-2",
              f"the Excel written after the delete stays for good (download answered {r.status_code}; left: "
              f"{len(after_delete)} path(s) after the delete, {len(after_sweeps)} after a week of sweeps)",
              after_sweeps)

    print("\nQA-G9-3. the reading's close-ups of a deleted draft's photos")
    rid = staff_draft(owner=staff)
    db = SessionLocal()
    try:
        photo_path = db.query(IntakePhoto.path).filter(IntakePhoto.report_id == rid).scalar()
    finally:
        db.close()
    crop = crops.make_crop([photo_path], [250, 250, 650, 650])
    check(crop and Path(crop).is_file(), "a close-up was cut from the draft's photo (intake_read_crops' step)")
    # A new sign-in: the week-on sweep above ended the earlier sessions.
    r = client_for(staff).delete(f"/reports/{rid}")
    check(r.status_code == 200 and not left_of(rid), "the draft deleted, its intake folder gone", r.text[:200])
    cleanup.sweep()
    known_gap(bool(crop) and Path(crop).is_file(), "QA-G9-3",
              "its close-up (a piece of the photo) is still in ai_derived/crops/ after the delete and the next "
              "sweep: it goes only once 7 days unchanged")
    if crop:
        cleanup.sweep(now_utc() + timedelta(days=8))
        check(not Path(crop).exists(), "the ai_derived sweep removes it after 7 days")


def main_() -> int:
    try:
        run()
    except Exception:
        traceback.print_exc()
        FAILURES.append("crashed")
    finally:
        settings.retention_cleanup = "off"
        engine.dispose()
        shutil.rmtree(_tmp, ignore_errors=True)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed, {len(GAPS)} known gap(s)")
    for g in GAPS:
        print(f"  GAP  {g}")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main_())
