"""New Intake photo uploads and the hourly photo budget (system check S-M2,
QA-G13-9; app/api/intake.upload_intake_photo, app/api/limits.
charge_photo_uploads).

    python scripts/test_intake_photo_budget.py

Before: an account without staff access (a fresh self-signup: no admin
role, none of the three ticks) could add any number of photos an hour to
its New Intake drafts -- 61 of 61 went in -- while the case form refused
the 61st (429 rate_limited). With open sign-ups, that was up to 5 drafts x
1.5 GB of the shared disk per account. Checked:

  1. an unvetted account: 60 New Intake photos in an hour, the 61st 429
     rate_limited with the plain words, nothing written or counted for it;
     per account (another draft of hers is refused too);
  2. one count per account for the case form and New Intake: 58 on the
     form + 2 in a draft = 60, the next one refused on either;
  3. a photo not kept is not counted: a duplicate, a non-image, a bomb,
     a server error (all given back); an unsupported type, a full draft,
     a low disk (refused before counting). Filing the draft as a case
     doesn't count its photos again;
  4. admins and ticked staff (company AI key, see all cases, may sign off)
     are never counted or refused, also past 60; an admin adding photos to
     a plain user's draft whose budget is used up is not refused;
  4b. at the same time (review L3 of PR #148): 63 at once from 0 -> 60
     kept, 3 refused, no stray file; 57 used + 6 at once -> 3 and 3; the
     same photo 4 times at once -> 1 kept, 1 counted; a twin caught only by
     the unique index, and a 503 busy, given back. A photo the draft
     already has needs no slot, even at the limit (review L1);
  4c. over 25 MB (review R2-L3 of PR #148): 413 with nothing written and
     nothing counted, also when the hour is used up (413, not 429);
     exactly 25 MB is not "over" (a junk one: 400, given back);
  5. no Gemini call anywhere; and (so already before this fix) a fresh
     signup with no key of its own can't start an AI run on the company's
     key: Start answers 409 ai_key_missing.

Offline and self-contained: a temporary STORAGE_DIR, SECRETS_DIR and
database, the PDF render replaced by a stub, Gemini by a fake that fails the
test if anything calls it, every outside connection refused. Made-up people
and synthetic images only.
"""
import io
import os
import socket
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="intake-photo-budget-test-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = "fake"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TWILIO_ACCOUNT_SID"] = ""
os.environ["TWILIO_AUTH_TOKEN"] = ""

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

import google.genai as _genai  # noqa: E402

GEMINI: list[str] = []


class _NoGoogle:
    def __init__(self, *args, **kwargs):
        GEMINI.append("client built")
        raise AssertionError("a Gemini client was built")


_genai.Client = _NoGoogle

import app.ai.structured as structured  # noqa: E402


def _no_gemini(key=None):
    GEMINI.append("get_client")
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app.api.intake as intake_api  # noqa: E402
import app.api.main as main  # noqa: E402
from app.api import limits  # noqa: E402
from app.auth.core import SESSION_COOKIE, create_session  # noqa: E402
from app.intake.photos import intake_dir  # noqa: E402
from app.reports.db import SessionLocal  # noqa: E402
from app.reports.models import IntakePhoto, IntakeSession, Report, User, gen_id  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402


def _fake_render(data, photo_paths, output_path, report_id=None, **_kw):
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(b"%PDF-1.4\n% test\n%%EOF\n")


main.render_pdf = _fake_render
intake_api.render_pdf = _fake_render
app = main.app

# ---------------------------------------------------------------- harness
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}
BASE = "https://carlink.test"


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
    return f"{r.status_code} {r.text[:200]}"


_colour = iter(range(1, 10**6))


def jpeg() -> bytes:
    """A small made-up photo, a different colour each time (never a
    duplicate of another)."""
    n = next(_colour)
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), ((n * 53) % 256, (n * 97) % 256, (n * 31 + n // 256) % 256)).save(buf, "JPEG")
    return buf.getvalue()


def jpeg_claiming(width: int, height: int) -> bytes:
    """A 16 x 16 JPEG whose frame header claims width x height (a bomb)."""
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (120, 60, 30)).save(buf, "JPEG")
    data = bytearray(buf.getvalue())
    i = 2
    while i + 4 <= len(data):
        marker, length = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            data[i + 5:i + 7] = height.to_bytes(2, "big")
            data[i + 7:i + 9] = width.to_bytes(2, "big")
            return bytes(data)
        i += 2 + length
    raise AssertionError("no frame header")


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


def signed_in(user_id: str, **kw) -> TestClient:
    c = TestClient(app, base_url=BASE, **kw)
    db = SessionLocal()
    try:
        token = create_session(db, db.get(User, user_id))
        db.commit()
    finally:
        db.close()
    c.cookies.set(SESSION_COOKIE, token)
    return c


def new_case(owner_id: str) -> str:
    """A filed case of owner_id's, for the case form's upload."""
    db = SessionLocal()
    try:
        data = SecurityIncidentDraft(description="Rear-ended.", category=["Vehicle Collision or Damage"]).model_dump()
        r = Report(channel="manual", reporter_chat_id="dashboard", status="confirmed", owner_id=owner_id,
                   data=data, photo_paths=[])
        db.add(r)
        db.commit()
        return r.id
    finally:
        db.close()


def new_draft(c: TestClient) -> str:
    r = c.post("/intake")
    assert r.status_code == 200, brief(r)
    return r.json()["id"]


def upload(c: TestClient, draft: str, data: bytes | None = None, name: str = "IMG.jpg", mime: str = "image/jpeg"):
    return c.post(f"/intake/{draft}/photos", files={"file": (name, data if data is not None else jpeg(), mime)},
                  data={"position": "0"})


def form_upload(c: TestClient, case: str, n: int):
    return c.post(f"/reports/{case}/upload-photos",
                  files=[("photos", (f"form{i:02d}.jpg", jpeg(), "image/jpeg")) for i in range(n)])


def counted(user_id: str) -> int:
    return len(limits.photo_uploads._times.get(user_id, ()))


def rows(draft: str) -> int:
    db = SessionLocal()
    try:
        return db.query(IntakePhoto).filter(IntakePhoto.report_id == draft).count()
    finally:
        db.close()


def files_of(draft: str) -> set[str]:
    folder = intake_dir(draft)
    return {p.name for p in folder.rglob("*") if p.is_file()} if folder.exists() else set()


def delete_draft(c: TestClient, draft: str) -> None:
    r = c.delete(f"/reports/{draft}")
    assert r.status_code == 200, brief(r)


W = SimpleNamespace()


# ================================================================= sections
def setup() -> None:
    W.boot = TestClient(app, base_url=BASE)
    W.boot.__enter__()  # the api's start-up
    W.P = new_user("Pia")  # plain: no ticks (a fresh self-signup)
    W.admin = new_user("Ada", role="admin")
    W.T = new_user("Tia", ai_company_key_allowed=True)
    W.S = new_user("Sam", sees_all_cases=True)
    W.M = new_user("Max", may_sign_off=True)
    W.p = signed_in(W.P)
    W.a, W.t, W.s, W.m = (signed_in(u) for u in (W.admin, W.T, W.S, W.M))
    W.case = new_case(W.P)
    check(limits.PHOTOS_PER_HOUR == 60 and intake_api.MAX_PHOTOS_PER_CASE == 150,
          "the budget is the case form's 60 an hour; a draft still holds up to 150",
          repr((limits.PHOTOS_PER_HOUR, intake_api.MAX_PHOTOS_PER_CASE)))
    limits.photo_uploads.reset()


def unvetted_cap() -> None:
    limits.photo_uploads.reset()
    W.d1 = new_draft(W.p)
    codes = [upload(W.p, W.d1, name=f"IMG_{i:04d}.jpg").status_code for i in range(60)]
    check(codes == [200] * 60 and rows(W.d1) == 60, "Pia (unvetted) adds 60 photos to a New Intake draft in an hour",
          repr(sorted(set(codes))))
    check(counted(W.P) == 60, "...each counted once", repr(counted(W.P)))
    before = files_of(W.d1)
    r = upload(W.p, W.d1, name="IMG_0061.jpg")
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    check(r.status_code == 429 and body.get("code") == "rate_limited" and body.get("detail") == limits.PHOTO_LIMIT,
          "the 61st -> 429 rate_limited, with the case form's plain words", brief(r))
    check(files_of(W.d1) == before and rows(W.d1) == 60 and counted(W.P) == 60,
          "...nothing written, kept or counted for it", repr((len(files_of(W.d1)), rows(W.d1), counted(W.P))))
    d2 = new_draft(W.p)
    r = upload(W.p, d2)
    check(r.status_code == 429 and rows(d2) == 0 and not files_of(d2),
          "per account, not per draft: her other draft is refused too", brief(r))
    r = form_upload(W.p, W.case, 1)
    check(r.status_code == 429 and r.json().get("code") == "rate_limited",
          "and so is the case form: one count for both ways in", brief(r))
    delete_draft(W.p, d2)


def shared_count() -> None:
    limits.photo_uploads.reset()
    r = form_upload(W.p, W.case, 58)
    check(r.status_code == 200 and counted(W.P) == 58, "58 photos on the case form", brief(r))
    W.d2 = new_draft(W.p)
    codes = [upload(W.p, W.d2).status_code for _ in range(2)]
    check(codes == [200, 200] and counted(W.P) == 60, "+ 2 on New Intake = 60", repr((codes, counted(W.P))))
    r = upload(W.p, W.d2)
    check(r.status_code == 429 and counted(W.P) == 60, "the next one on New Intake -> 429", brief(r))
    r = form_upload(W.p, W.case, 1)
    check(r.status_code == 429 and counted(W.P) == 60, "...and on the case form", brief(r))
    delete_draft(W.p, W.d2)


def not_kept_not_counted() -> None:
    limits.photo_uploads.reset()
    d = new_draft(W.p)
    photo = jpeg()
    r = upload(W.p, d, photo, "a.jpg")
    check(r.status_code == 200 and r.json().get("photo") and counted(W.P) == 1, "a photo kept: counted 1", brief(r))
    r = upload(W.p, d, photo, "a-again.jpg")
    check(r.status_code == 200 and r.json().get("duplicate_of") and counted(W.P) == 1,
          "the same file again (shown as skipped): given back, still 1", brief(r))
    r = upload(W.p, d, b"this is not a picture", "notes.jpg")
    check(r.status_code == 400 and counted(W.P) == 1, "a text file named .jpg: 400, given back", brief(r))
    r = upload(W.p, d, jpeg_claiming(13000, 13000), "bomb.jpg")
    check(r.status_code == 413 and counted(W.P) == 1, "a bomb: 413, given back", brief(r))
    r = upload(W.p, d, jpeg(), "clip.gif", "image/gif")
    check(r.status_code == 400 and counted(W.P) == 1, "an unsupported type: 400, never counted", brief(r))
    with mock.patch.object(limits, "disk_space_low", lambda: True):
        r = upload(W.p, d)
    check(r.status_code == 507 and counted(W.P) == 1, "a low disk: 507 disk_full, never counted", brief(r))
    with mock.patch.object(intake_api, "MAX_PHOTOS_PER_CASE", 1):
        r = upload(W.p, d)
    check(r.status_code == 409 and counted(W.P) == 1, "a full draft: 409, never counted", brief(r))
    crashing = signed_in(W.P, raise_server_exceptions=False)
    kept_files = files_of(d)

    def broken(_path):
        raise RuntimeError("thumbnail failed (test)")

    with mock.patch.object(intake_api, "generate_thumbnail", broken):
        r = upload(crashing, d)
    check(r.status_code == 500 and counted(W.P) == 1 and rows(d) == 1, "a server error: 500, given back", brief(r))
    # Review of #148 (its note): the photo written before the 500 stayed in
    # the draft folder with no row -- now every file of it goes.
    check(files_of(d) == kept_files, "...and no file left behind: the photo written before the error is removed",
          repr(sorted(files_of(d) - kept_files)))

    # The same after its thumbnail and preview were made: a database error
    # at the commit that isn't the duplicate's IntegrityError.
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import Session

    real_commit = Session.commit

    def commit_fails(self):
        if any(isinstance(obj, IntakePhoto) for obj in self.new):
            raise OperationalError("INSERT INTO intake_photos", {}, Exception("disk I/O error (test)"))
        return real_commit(self)

    with mock.patch.object(Session, "commit", commit_fails):
        r = upload(crashing, d)
    check(r.status_code == 500 and counted(W.P) == 1 and rows(d) == 1 and files_of(d) == kept_files,
          "a database error at the commit (not a duplicate): 500, given back, the photo, its thumbnail and its "
          "preview all removed", repr((brief(r), counted(W.P), rows(d), sorted(files_of(d) - kept_files))))

    # An OSError part-way through writing the photo (a full disk).
    real_open = open

    def half_written(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if "w" not in mode or Path(path).parent != intake_dir(d):
            return handle

        class Half:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                handle.close()
                return False

            def write(self, data):
                handle.write(data[:100])
                raise OSError(28, "No space left on device (test)")
        return Half()

    with mock.patch.object(intake_api, "open", half_written, create=True):
        r = upload(crashing, d)
    check(r.status_code == 500 and counted(W.P) == 1 and rows(d) == 1 and files_of(d) == kept_files,
          "an OSError part-way through writing the photo: 500, given back, the half-written file removed",
          repr((brief(r), counted(W.P), rows(d), sorted(files_of(d) - kept_files))))
    check(counted(W.P) == 1 and rows(d) == 1, "after all that: 1 photo kept, 1 counted",
          repr((counted(W.P), rows(d))))

    # Filing copies the draft's photos into the case: not counted again.
    limits.photo_uploads.reset()
    W.filed_draft = new_draft(W.p)
    codes = [upload(W.p, W.filed_draft).status_code for _ in range(3)]
    data = SecurityIncidentDraft(description="Rear-ended at a junction.",
                                 category=["Vehicle Collision or Damage"]).model_dump()
    r = W.p.post(f"/intake/{W.filed_draft}/finalize", json={"data": data})
    check(codes == [200] * 3 and r.status_code == 200, "Pia files a draft with 3 photos", brief(r))
    check(counted(W.P) == 3, "...still 3 counted: filing doesn't count them again", repr(counted(W.P)))
    db = SessionLocal()
    try:
        filed = db.get(Report, W.filed_draft)
        check(filed is not None and filed.status != "intake" and len(filed.photo_paths or []) == 3
              and db.get(IntakeSession, W.filed_draft) is None, "...and the case has its 3 photos",
              repr(filed and (filed.status, len(filed.photo_paths or []))))
    finally:
        db.close()
    delete_draft(W.p, d)


def staff_not_counted() -> None:
    limits.photo_uploads.reset()
    limits.photo_uploads.take(W.P, limits.PHOTOS_PER_HOUR)  # Pia's hour is used up
    for who, c in (("an admin", W.a), ("a ticked user (company AI key)", W.t), ("'see all' staff", W.s),
                   ("'may sign off' staff", W.m)):
        d = new_draft(c)
        codes = [upload(c, d).status_code for _ in range(limits.PHOTOS_PER_HOUR + 5)]
        check(codes == [200] * (limits.PHOTOS_PER_HOUR + 5) and rows(d) == limits.PHOTOS_PER_HOUR + 5,
              f"{who}: {limits.PHOTOS_PER_HOUR + 5} New Intake photos in an hour -> all 200", repr(sorted(set(codes))))
    d = new_draft(W.p)
    r = upload(W.p, d)
    check(r.status_code == 429, "Pia, her hour used up: 429", brief(r))
    r = upload(W.a, d)
    check(r.status_code == 200 and rows(d) == 1, "the admin adds a photo to Pia's draft meanwhile: 200 (the uploader "
          "is charged, and an admin never)", brief(r))
    check(set(limits.photo_uploads._times) == {W.P} and counted(W.P) == limits.PHOTOS_PER_HOUR,
          "only Pia was ever counted, and not for the admin's photo", repr((set(limits.photo_uploads._times), counted(W.P))))
    limits.photo_uploads.reset()


def parallel(draft: str, payloads: list[bytes]) -> list[int]:
    """Each photo sent at the same time from its own browser tab (its own
    client and session), as the wizard sends a few at once. Status codes,
    in order."""
    clients = [signed_in(W.P) for _ in payloads]

    def send(i: int) -> int:
        return upload(clients[i], draft, payloads[i], f"PAR_{i:03d}.jpg").status_code

    with ThreadPoolExecutor(max_workers=min(16, len(payloads))) as pool:
        return list(pool.map(send, range(len(payloads))))


def parallel_and_refunds() -> None:
    # How many files one kept photo makes in its draft folder (the photo,
    # its thumbnail and preview), to tell that a refused one left none.
    limits.photo_uploads.reset()
    one = new_draft(W.p)
    upload(W.p, one)
    per_photo = len(files_of(one))
    delete_draft(W.p, one)
    check(per_photo >= 1, f"(one kept photo makes {per_photo} files in its draft folder)")

    limits.photo_uploads.reset()
    d = new_draft(W.p)
    codes = parallel(d, [jpeg() for _ in range(63)])
    check(codes.count(200) == 60 and codes.count(429) == 3 and len(codes) == 63,
          "63 photos at once from 0: 60 kept, 3 x 429", repr(sorted(set(codes))))
    check(counted(W.P) == 60 and rows(d) == 60 and len(files_of(d)) == 60 * per_photo,
          "...60 counted, 60 kept, no file left by a refused one", repr((counted(W.P), rows(d), len(files_of(d)))))
    delete_draft(W.p, d)

    limits.photo_uploads.reset()
    limits.photo_uploads.take(W.P, 57)
    d = new_draft(W.p)
    codes = parallel(d, [jpeg() for _ in range(6)])
    check(codes.count(200) == 3 and codes.count(429) == 3 and counted(W.P) == 60 and rows(d) == 3,
          "57 used + 6 at once: 3 kept, 3 x 429, 60 counted", repr((codes, counted(W.P), rows(d))))
    delete_draft(W.p, d)

    limits.photo_uploads.reset()
    d = new_draft(W.p)
    same = jpeg()
    codes = parallel(d, [same] * 4)
    check(codes == [200] * 4 and rows(d) == 1 and counted(W.P) == 1 and len(files_of(d)) == per_photo,
          "the same photo 4 times at once: 1 kept, 3 duplicates given back, 1 counted, no stray file",
          repr((codes, rows(d), counted(W.P), len(files_of(d)))))

    # The IntegrityError path (a twin committed between the checks and the
    # commit), forced: both look-ups miss it, the unique index catches it.
    with mock.patch.object(intake_api, "_same_photo", lambda *_a: None):
        r = upload(W.p, d, same, "twin.jpg")
    check(r.status_code == 200 and r.json().get("duplicate_of") and counted(W.P) == 1 and rows(d) == 1
          and len(files_of(d)) == per_photo,
          "a twin caught only by the database's unique index: duplicate, given back, its files removed",
          repr((brief(r), counted(W.P), len(files_of(d)))))

    # 503 busy (no decode slot in time): the browser sends it again later.
    def busy(_path):
        raise intake_api.PhotoNotStored("The server is busy. Try again in a moment.", 503)

    with mock.patch.object(intake_api, "photo_bomb", busy):
        r = upload(W.p, d)
    check(r.status_code == 503 and counted(W.P) == 1 and rows(d) == 1 and len(files_of(d)) == per_photo,
          "503 busy: given back, nothing left", brief(r))

    # Review L1: a photo the draft already has never needs a slot -- also
    # with the hour used up (a retry of a try that landed, a folder dropped
    # again near the limit).
    limits.photo_uploads.take(W.P, limits.PHOTOS_PER_HOUR - 1)
    check(counted(W.P) == limits.PHOTOS_PER_HOUR, "(Pia's hour now used up)", repr(counted(W.P)))
    r = upload(W.p, d, same, "again.jpg")
    check(r.status_code == 200 and r.json().get("duplicate_of") and counted(W.P) == limits.PHOTOS_PER_HOUR,
          "at the limit, a photo the draft already has: 200 duplicate, not 429, nothing counted", brief(r))
    limits.photo_uploads.refund(W.P)  # 59 used
    codes = parallel(d, [same, same, jpeg()])
    check(codes == [200, 200, 200] and rows(d) == 2 and counted(W.P) == limits.PHOTOS_PER_HOUR,
          "59 used + 2 copies of a kept photo + 1 new, at once: the new one is kept (copies hold no slot)",
          repr((codes, rows(d), counted(W.P))))
    delete_draft(W.p, d)
    limits.photo_uploads.reset()


def over_25mb() -> None:
    # The size and hash are read first from FastAPI's copy (review L1), so
    # an upload over the limit is refused before it is counted or written.
    limit = intake_api.MAX_PHOTO_SIZE_BYTES
    limits.photo_uploads.reset()
    d = new_draft(W.p)
    r = upload(W.p, d, jpeg(), "kept.jpg")
    check(r.status_code == 200 and counted(W.P) == 1, "a photo kept first: counted 1", brief(r))
    before = files_of(d)
    big = b"\xff\xd8\xff" + b"\0" * (limit + 1 - 3)
    r = upload(W.p, d, big, "huge.jpg")
    check(r.status_code == 413 and "over the 25MB limit" in str(r.json().get("detail")),
          "a photo of 25 MB + 1 byte: 413 'over the 25MB limit'", brief(r))
    check(counted(W.P) == 1 and rows(d) == 1 and files_of(d) == before,
          "...nothing counted, no row, no file written", repr((counted(W.P), rows(d), files_of(d) - before)))
    limits.photo_uploads.take(W.P, limits.PHOTOS_PER_HOUR - 1)  # the hour used up
    r = upload(W.p, d, big, "huge-again.jpg")
    check(r.status_code == 413 and counted(W.P) == limits.PHOTOS_PER_HOUR and files_of(d) == before,
          "...also with the hour used up: 413 (the real reason), not 429; nothing counted or written",
          repr((r.status_code, counted(W.P), files_of(d) - before)))
    limits.photo_uploads.reset()
    r = upload(W.p, d, b"\0" * limit, "junk.jpg")
    check(r.status_code == 400 and counted(W.P) == 0 and rows(d) == 1 and files_of(d) == before,
          "exactly 25 MB of junk: not over the limit; 400 not a picture, given back, no file",
          repr((r.status_code, counted(W.P), rows(d), files_of(d) - before)))
    delete_draft(W.p, d)
    limits.photo_uploads.reset()


def no_ai() -> None:
    # Already so before this fix (app/ai/keys.resolve_keys): an account
    # without the company-key tick reads its drafts with its own key only,
    # so a fresh signup with none can't start a run on the company's.
    d = new_draft(W.p)
    upload(W.p, d)
    r = W.p.post(f"/intake/{d}/process", json={"mode": "all"})
    check(r.status_code == 409 and r.json().get("code") == "ai_key_missing",
          "Pia (no key of her own) presses Start: 409 ai_key_missing, the company key never used", brief(r))
    delete_draft(W.p, d)
    check(not GEMINI, "no Gemini call or client anywhere in this test", repr(GEMINI))


def main_() -> int:
    for name, fn in (
        ("setup", setup),
        ("an unvetted account: 60 New Intake photos an hour (S-M2)", unvetted_cap),
        ("one count for the case form and New Intake", shared_count),
        ("a photo not kept is not counted", not_kept_not_counted),
        ("admins and ticked staff: never counted", staff_not_counted),
        ("at the same time, and every refund", parallel_and_refunds),
        ("over 25 MB", over_25mb),
        ("no AI", no_ai),
    ):
        run_section(name, fn)
    print(f"\ntest_intake_photo_budget: {PASSED[0]} checks passed, {len(FAILURES)} failed")
    if FAILURES:
        for section, label in FAILURES:
            print(f"  FAIL [{section}] {label}")
        return 1
    print("\nALL INTAKE PHOTO BUDGET CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_())
