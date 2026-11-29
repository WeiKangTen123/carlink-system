"""Photos too large to process are refused before anything decodes them
(review H1, 26 Nov 2026: app/storage/files.py MAX_PHOTO_PIXELS,
too_large_to_process, the decode slots) -- offline, no AI call, only
made-up images built here.

Decoding a picture costs width x height x 3-4 bytes whatever its file size,
so a small file declaring a huge picture (an "image bomb") could run the
shared VM out of memory. Checked:

  0. the settings: 60 megapixels at most, Pillow's own limit lowered to the
     same (it refuses outright at twice that), 2 decodes at once, a bounded
     wait; the user's words say "too large to process";
  1. too_large_to_process reads the header only: a JPEG and a header-only
     PNG claiming 13,000 x 13,000, a real all-black 9,000 x 8,000 PNG (a
     ~70 KB file that decodes to 72 MB), the exact limit and one pixel over,
     a normal photo, a text file and a missing file (never raises);
     nothing is decoded to answer;
  2. no thumbnail, preview, PDF image or compressed original is made of one
     (nothing decoded, no file written); a normal photo's thumbnail and
     preview are byte for byte what the code before this change made (the
     preview is what the AI reads);
  3. the decode slots: at most 2 decodes at once across threads; no free
     slot in time -> no copy, quickly; a failed decode gives its slot back;
     an oversized photo is refused without waiting for a slot;
  4. the website's ways in: an intake upload (413 with the words, nothing
     kept), a case's upload-photos (413, no temp file left), the
     analyze-photos save (_save_temp_photos: 413, all or none); a normal
     photo still goes in;
  5. the staff Telegram bot: an image FILE over the limit is dropped with
     the words, its temp file removed, the hourly count given back for an
     unvetted account; a normal one is kept; full detection
     (telegram_bridge.store_photos) skips an oversized one;
  6. HEIC (pillow-heif) under the same rule, when this Pillow can write one;
  7. the PDF (rendering/renderer._to_data_uri): a photo with no PDF copy goes
     in as itself only up to 20 MP by its header, else as a placeholder
     ("Photo too large to include"), never its bytes; a real render with a
     72 MP photo stays small. Section 1 also checks review L2: with
     warnings turned into errors, a 60-120 MP photo is still "too large".

    python scripts/test_upload_limits.py
"""
import asyncio
import contextlib
import io
import os
import struct
import sys
import tempfile
import threading
import time
import traceback
import warnings
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # apps/bot-service
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
_tmp = Path(tempfile.mkdtemp(prefix="upload-limits-test-"))
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ.pop("PHOTO_STORE_COMPRESS", None)
# The staff bot's AI check needs a company key to exist; nothing calls it
# (no draft is made here, and outside traffic is refused by the CI runner).
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456:fake-token-for-tests"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageFile, ImageOps  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402

import app.api.main as main  # noqa: E402
import app.channels.telegram as tg  # noqa: E402
from app.api import limits  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import state  # noqa: E402
from app.intake import telegram_bridge  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, IntakePhoto, Report, User, gen_id  # noqa: E402
from app.reports.schema import SecurityIncidentDraft  # noqa: E402
from app.storage import files  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

SRC = _tmp / "sources"
SRC.mkdir(parents=True, exist_ok=True)
PASSED = [0]
FAILURES: list[tuple[str, str]] = []
_section = {"name": "setup"}


def check(cond, label: str, why="") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append((_section["name"], label))
        print(f"    FAIL {label}" + (f"\n         {str(why)[:800]}" if why != "" else ""))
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


# ------------------------------------------------------------ made-up images


def png_bytes(width: int, height: int, *, body: bool = True) -> bytes:
    """A real 8-bit greyscale PNG of width x height, all black. Its pixels
    compress about a thousand to one, so 9,000 x 8,000 is a ~70 KB file that
    decodes to 72 MB (three times that once turned into RGB). body=False:
    the header only (IHDR, an empty IDAT): a few dozen bytes claiming the
    size."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    if body:
        packer = zlib.compressobj(6)
        row = b"\x00" * (width + 1)  # filter byte + the row's pixels
        idat = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    else:
        idat = zlib.compress(b"")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def jpeg_claiming(width: int, height: int) -> bytes:
    """A 16 x 16 JPEG whose frame header (SOF) is changed to claim width x
    height: a ~600-byte file that says it is a huge picture."""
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
    raise AssertionError("no SOF marker")


def photo_jpeg(size=(1200, 900), seed: int = 0) -> bytes:
    """A camera-like JPEG (gradient over noise), with EXIF Orientation 6 so
    the thumbnail and preview have a turn to make."""
    w, h = size
    image = Image.merge("RGB", (Image.linear_gradient("L").resize((w, h)), Image.effect_noise((w, h), 30 + seed),
                                Image.new("L", (w, h), 90)))
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=92, exif=exif.tobytes())
    return buf.getvalue()


def put(name: str, data: bytes) -> Path:
    path = SRC / name
    path.write_bytes(data)
    return path


@contextlib.contextmanager
def counted_loads():
    """Counts every pixel decode (ImageFile.load, and pillow-heif's own)."""
    loads: list[str] = []
    real = ImageFile.ImageFile.load

    def counting(self, *a, **kw):
        loads.append(type(self).__name__)
        return real(self, *a, **kw)

    patches = [mock.patch.object(ImageFile.ImageFile, "load", counting)]
    heif = _heif_class()
    if heif is not None and "load" in heif.__dict__:
        real_heif = heif.load

        def counting_heif(self, *a, **kw):
            loads.append(type(self).__name__)
            return real_heif(self, *a, **kw)

        patches.append(mock.patch.object(heif, "load", counting_heif))
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield loads


def _heif_class():
    try:
        from pillow_heif.as_plugin import HeifImageFile
        return HeifImageFile
    except Exception:
        return None


def derived(path: Path) -> list[Path]:
    p = str(path)
    return [d for d in (files.thumbnail_path_for(p), files.preview_path_for(p), files.pdf_image_path_for(p)) if d.exists()]


def all_decode_slots_free() -> bool:
    got = 0
    while got < files.PHOTO_DECODE_CONCURRENCY and files._DECODE_SLOTS.acquire(blocking=False):
        got += 1
    for _ in range(got):
        files._DECODE_SLOTS.release()
    return got == files.PHOTO_DECODE_CONCURRENCY


@contextlib.contextmanager
def held_decode_slots(n: int):
    taken = 0
    try:
        for _ in range(n):
            assert files._DECODE_SLOTS.acquire(timeout=5), "a decode slot was still held"
            taken += 1
        yield
    finally:
        for _ in range(taken):
            files._DECODE_SLOTS.release()


BOMB_PNG = png_bytes(9000, 8000)            # 72 MP: over our limit, under Pillow's hard one
HEADER_PNG = png_bytes(13000, 13000, body=False)  # 169 MP: over Pillow's hard limit too
BOMB_JPEG = jpeg_claiming(13000, 13000)
MID_JPEG = jpeg_claiming(9000, 8000)


# ------------------------------------------------------------------ sections


def settings_section() -> None:
    check(files.MAX_PHOTO_PIXELS == 60_000_000, "60 megapixels at most", files.MAX_PHOTO_PIXELS)
    check(Image.MAX_IMAGE_PIXELS == files.MAX_PHOTO_PIXELS,
          "Pillow's own limit lowered to the same for the whole process (it refuses at twice that, 120 MP)",
          Image.MAX_IMAGE_PIXELS)
    check(files.PHOTO_COMPRESS_MAX_PIXELS == files.MAX_PHOTO_PIXELS, "compress_original's cap is the same number")
    check(files.PHOTO_DECODE_CONCURRENCY == 2 and 0 < files.PHOTO_DECODE_WAIT_SECONDS <= 120,
          "2 thumbnail/preview/PDF decodes at once, a bounded wait for a turn")
    check(files.PHOTO_TOO_LARGE.startswith("This photo is too large to process") and "60 megapixels" in files.PHOTO_TOO_LARGE,
          "the user's words", files.PHOTO_TOO_LARGE)
    check(len(BOMB_PNG) < 200_000 and len(HEADER_PNG) < 200 and len(BOMB_JPEG) < 2_000,
          f"the made-up files are small: {len(BOMB_PNG)}, {len(HEADER_PNG)} and {len(BOMB_JPEG)} bytes")


def header_section() -> None:
    cases = {
        "a JPEG claiming 13,000 x 13,000 (Pillow's own limit refuses it at open)": (put("claim13k.jpg", BOMB_JPEG), True),
        "a JPEG claiming 9,000 x 8,000": (put("claim9k.jpg", MID_JPEG), True),
        "a real all-black 9,000 x 8,000 PNG (72 MB to decode)": (put("bomb.png", BOMB_PNG), True),
        "a header-only PNG claiming 13,000 x 13,000": (put("header13k.png", HEADER_PNG), True),
        "exactly 60 MP (7,500 x 8,000): allowed": (put("at-limit.png", png_bytes(7500, 8000, body=False)), False),
        "one row more (7,500 x 8,001): refused": (put("over-limit.png", png_bytes(7500, 8001, body=False)), True),
        "a normal phone-sized photo": (put("normal.jpg", photo_jpeg()), False),
        "a text file under a .jpg name (not this check's to refuse)": (put("text.jpg", b"not a picture"), False),
    }
    with counted_loads() as loads:
        for label, (path, want) in cases.items():
            check(files.too_large_to_process(path) is want, f"{label}: {'refused' if want else 'not refused'}")
        check(files.too_large_to_process(SRC / "missing.jpg") is False, "a missing file: False, never raises")
    check(loads == [], "nothing decoded to answer (the header only)", loads)
    try:
        with Image.open(SRC / "header13k.png"):
            pass
        check(False, "Pillow itself refuses 169 MP at open, anywhere in the process")
    except Image.DecompressionBombError:
        check(True, "Pillow itself refuses 169 MP at open, anywhere in the process")
    # Review L2: with warnings turned into errors (-W error), Pillow's
    # 60-120 MP warning is raised -- still "too large", never "unreadable".
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        check(files.too_large_to_process(SRC / "bomb.png") is True
              and files.too_large_to_process(SRC / "claim9k.jpg") is True,
              "warnings as errors: a 72 MP photo is still refused as too large")
    check(files.too_large_to_process(SRC / "normal.jpg", 1_000_000) is True
          and files.too_large_to_process(SRC / "normal.jpg", 2_000_000) is False,
          "a lower bar can be asked for (max_pixels: the PDF's fallback)")


def _old_preview_and_thumb(src: Path, out: Path) -> tuple[bytes, bytes]:
    """generate_preview / generate_thumbnail's decode as it was before this
    change (master 6caeba7), to compare bytes with."""
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((files.PREVIEW_MAX_EDGE, files.PREVIEW_MAX_EDGE), Image.LANCZOS)
        im.save(out / "old_preview.webp", "WEBP", quality=files.PREVIEW_QUALITY, method=4)
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((files.THUMBNAIL_MAX_EDGE, files.THUMBNAIL_MAX_EDGE), Image.LANCZOS)
        im.save(out / "old_thumb.jpg", "JPEG", quality=files.THUMBNAIL_QUALITY, optimize=True, progressive=True)
    return (out / "old_preview.webp").read_bytes(), (out / "old_thumb.jpg").read_bytes()


def no_copies_section() -> None:
    folder = _tmp / "copies"
    folder.mkdir()
    old = settings.photo_store_compress
    settings.photo_store_compress = "on"
    try:
        for name, data in (("bomb.png", BOMB_PNG), ("claim9k.jpg", MID_JPEG), ("claim13k.jpg", BOMB_JPEG)):
            path = folder / name
            path.write_bytes(data)
            with counted_loads() as loads:
                got = (files.generate_thumbnail(str(path)), files.generate_preview(str(path)),
                       files.generate_pdf_image(str(path)), files.compress_original(str(path)))
            check(got == (None, None, None, None) and loads == [] and derived(path) == [] and path.read_bytes() == data,
                  f"{name}: no thumbnail, preview, PDF image or compressed original; nothing decoded or written",
                  (got, loads, derived(path)))
    finally:
        settings.photo_store_compress = old

    normal = folder / "normal.jpg"
    normal.write_bytes(photo_jpeg(seed=3))
    old_preview, old_thumb = _old_preview_and_thumb(normal, folder)
    thumb, preview = files.generate_thumbnail(str(normal)), files.generate_preview(str(normal))
    check(thumb is not None and Path(thumb).read_bytes() == old_thumb,
          "a normal photo's thumbnail: byte for byte what the code before made")
    check(preview is not None and Path(preview).read_bytes() == old_preview,
          "a normal photo's preview (what the AI reads): byte for byte what the code before made")
    check(files.generate_pdf_image(str(normal)) is not None, "a normal photo still gets its PDF image")
    check(all_decode_slots_free(), "every decode slot free afterwards")


def slots_section() -> None:
    folder = _tmp / "slots"
    folder.mkdir()
    paths = [folder / f"burst-{i}.jpg" for i in range(6)]
    for i, p in enumerate(paths):
        p.write_bytes(photo_jpeg(size=(600, 450), seed=i))

    real_thumbnail = Image.Image.thumbnail
    lock, running, peak = threading.Lock(), [0], [0]

    def slow_thumbnail(self, *a, **kw):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.15)
        try:
            return real_thumbnail(self, *a, **kw)
        finally:
            with lock:
                running[0] -= 1

    results: list = []
    with mock.patch.object(Image.Image, "thumbnail", slow_thumbnail):
        threads = [threading.Thread(target=lambda p=p: results.append(files.generate_preview(str(p)))) for p in paths]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)
    check(peak[0] == files.PHOTO_DECODE_CONCURRENCY and len(results) == 6 and all(results),
          f"6 threads at once: at most {files.PHOTO_DECODE_CONCURRENCY} decodes at a time (peak {peak[0]}), all made",
          (peak[0], results))
    check(all_decode_slots_free(), "every slot given back")

    waiting = folder / "waiting.jpg"
    waiting.write_bytes(photo_jpeg(size=(600, 450), seed=9))
    with mock.patch.object(files, "PHOTO_DECODE_WAIT_SECONDS", 0.2), held_decode_slots(2):
        started = time.monotonic()
        got = files.generate_thumbnail(str(waiting))
        waited = time.monotonic() - started
    check(got is None and not files.thumbnail_path_for(str(waiting)).exists() and waited < 5,
          f"no free slot within the wait ({waited:.1f}s): no thumbnail, no request held forever", got)
    check(files.generate_thumbnail(str(waiting)) is not None, "slots free again: made")

    cut = folder / "cut.jpg"
    cut.write_bytes(photo_jpeg(size=(600, 450))[:2500])
    files.generate_preview(str(cut))
    files.generate_thumbnail(str(cut))
    check(all_decode_slots_free(), "a decode that fails gives its slot back")

    big = folder / "bomb.png"
    big.write_bytes(BOMB_PNG)
    with mock.patch.object(files, "PHOTO_DECODE_WAIT_SECONDS", 10.0), held_decode_slots(2):
        started = time.monotonic()
        got = files.generate_preview(str(big))
        waited = time.monotonic() - started
    check(got is None and waited < 2, f"an oversized photo is refused without waiting for a slot ({waited:.2f}s)")


def _intake_files(report_id: str) -> list[Path]:
    folder = Path(settings.storage_dir) / "intake" / report_id
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _photo_rows(report_id: str) -> int:
    db = SessionLocal()
    try:
        return db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).count()
    finally:
        db.close()


def _new_case(owner_id: str) -> str:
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


def website_section() -> None:
    with TestClient(main.app) as client:
        user_id = sign_in(client)
        rid = client.post("/intake").json()["id"]
        for name, data, mime in (("IMG_0001.png", BOMB_PNG, "image/png"), ("IMG_0002.jpg", BOMB_JPEG, "image/jpeg"),
                                 ("IMG_0003.png", HEADER_PNG, "image/png")):
            with counted_loads() as loads:
                r = client.post(f"/intake/{rid}/photos", files={"file": (name, data, mime)})
            detail = r.json().get("detail", "") if r.headers.get("content-type", "").startswith("application/json") else r.text
            check(r.status_code == 413 and name in detail and "too large to process" in detail and loads == [],
                  f"intake upload of {name}: 413 '{detail[:60]}...', nothing decoded", (r.status_code, detail, loads))
        check(_intake_files(rid) == [] and _photo_rows(rid) == 0, "nothing kept: no file, no photo row",
              _intake_files(rid))
        r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_0004.jpg", photo_jpeg(), "image/jpeg")})
        photo = r.json().get("photo") or {}
        check(r.status_code == 200 and photo.get("thumb_url", "").endswith("_thumb.jpg")
              and photo.get("preview_url", "").endswith("_preview.webp"),
              "a normal photo still goes in, with its thumbnail and preview", r.text[:200])

        case_id = _new_case(user_id)
        prefix = f"u{user_id}-"
        r = client.post(f"/reports/{case_id}/upload-photos",
                        files=[("photos", ("ok.jpg", photo_jpeg(size=(400, 300)), "image/jpeg")),
                               ("photos", ("huge.png", BOMB_PNG, "image/png"))])
        detail = r.json().get("detail", "")
        left = [p for p in files.tmp_dir().iterdir() if p.name.startswith(prefix)]
        check(r.status_code == 413 and "'huge.png'" in detail and "too large to process" in detail and left == [],
              "a case's upload-photos: 413 with the words, all or none (no temp file left)", (r.status_code, detail, left))
        r = client.post(f"/reports/{case_id}/upload-photos",
                        files=[("photos", ("ok.jpg", photo_jpeg(size=(400, 300)), "image/jpeg"))])
        check(r.status_code == 200 and len(r.json().get("temp_photo_paths") or []) == 1, "a normal one still saves", r.text[:200])

    # /reports/analyze-photos saves the same way before its AI call.
    who = SimpleNamespace(id="analyst")
    uploads = [UploadFile(file=io.BytesIO(photo_jpeg(size=(400, 300))), filename="a.jpg"),
               UploadFile(file=io.BytesIO(MID_JPEG), filename="b.jpg")]
    try:
        main._save_temp_photos(uploads, [".jpg", ".jpg"], who)
        check(False, "analyze-photos' save refuses the oversized one")
    except main.HTTPException as exc:
        left = [p for p in files.tmp_dir().iterdir() if p.name.startswith("uanalyst-")]
        check(exc.status_code == 413 and "'b.jpg'" in str(exc.detail) and left == [],
              "analyze-photos' save: 413 with the words, all or none", (exc.status_code, exc.detail, left))


# ------------------------------------------------------------------ Telegram


class _Outbox:
    def __init__(self):
        self.texts: list[str] = []


class _Message:
    def __init__(self, outbox: _Outbox, document):
        self.outbox, self.document = outbox, document
        self.text = self.caption = None
        self.photo = []
        self.forward_origin = None

    async def reply_text(self, text, **_kw):
        self.outbox.texts.append(text)


class _Document:
    def __init__(self, data: bytes, mime: str, name: str):
        self.data, self.mime_type, self.file_name = data, mime, name

    async def get_file(self):
        data = self.data

        class _File:
            async def download_to_drive(self, path):
                Path(path).write_bytes(data)

        return _File()


def _update(tg_id: int, outbox: _Outbox, doc: _Document):
    msg = _Message(outbox, doc)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=tg_id, username=f"tg{tg_id}", full_name=f"Phone {tg_id}", first_name="Phone"),
        effective_chat=SimpleNamespace(id=tg_id, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


def _linked_user(name: str, tg_id: int, **ticks) -> str:
    db = SessionLocal()
    try:
        user = User(email=f"{name}-{gen_id()}@example.com", username=f"{name}{gen_id()[:6]}", name=name.title(),
                    role="user", password_hash="!", **ticks)
        db.add(user)
        db.flush()
        db.add(ChatLink(channel="telegram", external_id=str(tg_id), user_id=user.id, linked_at=utc_now()))
        db.commit()
        return user.id
    finally:
        db.close()


def telegram_section() -> None:
    init_db()
    staff_tg, fresh_tg = 7001, 7002
    _linked_user("ann", staff_tg, ai_company_key_allowed=True)
    fresh_id = _linked_user("uri", fresh_tg)  # no ticks: unvetted, the hourly photo count applies

    def tg_temp_files() -> list[Path]:
        return sorted(p for p in files.tmp_dir().iterdir() if p.name.startswith("tg-"))

    async def scenario() -> None:
        out = _Outbox()
        state.reset_session(str(staff_tg))
        await tg.handle_document(_update(staff_tg, out, _Document(BOMB_PNG, "image/png", "scan.png")), None)
        session = state.get_session(str(staff_tg))
        check(out.texts[-1:] == [files.PHOTO_TOO_LARGE] and session.photo_paths == [] and tg_temp_files() == [],
              "an image file over the limit: the words, not added, its temp file removed", (out.texts, session.photo_paths))
        await tg.handle_document(_update(staff_tg, out, _Document(photo_jpeg(size=(400, 300)), "image/jpeg", "ok.jpg")), None)
        session = state.get_session(str(staff_tg))
        check(len(session.photo_paths) == 1 and "received" in out.texts[-2], "a normal image file is kept", out.texts[-2:])
        state.reset_session(str(staff_tg))

        # Unvetted: counted before the download, given back when refused.
        out = _Outbox()
        state.reset_session(str(fresh_tg))
        limits.photo_uploads.reset()
        await tg.handle_document(_update(fresh_tg, out, _Document(BOMB_JPEG, "image/jpeg", "big.jpg")), None)
        counted = len(limits.photo_uploads._times.get(fresh_id, ()))
        check(out.texts[-1:] == [files.PHOTO_TOO_LARGE] and counted == 0,
              "unvetted: refused, and given back to the hourly photo count", (out.texts, counted))
        await tg.handle_document(_update(fresh_tg, out, _Document(photo_jpeg(size=(400, 300)), "image/jpeg", "ok.jpg")), None)
        counted = len(limits.photo_uploads._times.get(fresh_id, ()))
        check(counted == 1 and len(state.get_session(str(fresh_tg)).photo_paths) == 1,
              "unvetted: a normal one is kept and counted", counted)
        state.reset_session(str(fresh_tg))

    async def ai_ready(*_a, **_kw) -> bool:
        return True

    # No AI is asked for (the unvetted account has no key of its own).
    with mock.patch.object(tg, "_ai_ready", ai_ready), mock.patch.object(tg, "BURST", 10**6), \
            mock.patch.object(tg, "BURST_LINKED", 10**6):
        asyncio.run(scenario())

    # Full detection copies the chat's photos into a draft: oversized skipped.
    big = put("tg-big.png", BOMB_PNG)
    ok = put("tg-ok.jpg", photo_jpeg(size=(400, 300)))
    with counted_loads() as loads:
        kept, skipped = telegram_bridge.store_photos(gen_id(), [str(big), str(ok)])
    check(len(kept) == 1 and skipped == 1 and kept[0]["ext"] == ".jpg" and "PngImageFile" not in loads,
          "full detection: the oversized one skipped (never decoded), the normal one kept", (kept, skipped, loads))


def heic_section() -> None:
    heic = SRC / "small.heic"
    try:
        Image.new("RGB", (64, 48), (200, 10, 10)).save(heic, "HEIF")
    except Exception as exc:  # no HEIF encoder in this pillow-heif build
        print(f"    skip HEIC: this Pillow can't write one here ({type(exc).__name__})")
        return
    check(files.too_large_to_process(heic) is False and files.generate_thumbnail(str(heic)) is not None,
          "a HEIC under the limit: processed as before (thumbnail made)")
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 1000), counted_loads() as loads:
        refused = files.too_large_to_process(heic)
        copies = (files.generate_preview(str(SRC / "small.heic")), files.generate_pdf_image(str(heic)))
    check(refused is True and copies == (None, None) and loads == [],
          "the same rule for HEIC (limit lowered to 1,000 px here): refused from the header, nothing decoded",
          (refused, copies, loads))
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 1000), TestClient(main.app) as client:
        sign_in(client)
        rid = client.post("/intake").json()["id"]
        r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_0005.heic", heic.read_bytes(), "image/heic")})
    check(r.status_code == 413 and "too large to process" in r.json().get("detail", ""),
          "a HEIC intake upload over the limit: 413 with the words", r.text[:200])


def renderer_section() -> None:
    import base64
    import copy

    from app.rendering import renderer
    from render_sample import SAMPLE_CAR_REPORT

    folder = _tmp / "pdf"
    folder.mkdir()
    check(renderer.ORIGINAL_FALLBACK_MAX_PIXELS == 20_000_000, "the original is embedded only up to 20 MP")
    placeholder = renderer.TOO_LARGE_IMAGE_DATA_URI
    svg = base64.b64decode(placeholder.split(",", 1)[1]).decode()
    check(placeholder.startswith("data:image/svg+xml;base64,") and "Photo too large to include" in svg
          and "See the case photos" in svg, "the placeholder says the photo is too large and where it is")

    bomb = folder / "bomb.png"
    bomb.write_bytes(BOMB_PNG)
    with counted_loads() as loads:
        got = renderer._to_data_uri(str(bomb))
    check(got == placeholder and loads == [] and derived(bomb) == [],
          "a 72 MP photo with no PDF copy: the placeholder, not its bytes; nothing decoded", (got[:40], loads))

    normal = folder / "normal.jpg"
    normal.write_bytes(photo_jpeg(seed=5))
    got = renderer._to_data_uri(str(normal))
    pdf_copy = files.pdf_image_path_for(str(normal))
    check(got.startswith("data:image/jpeg;base64,") and pdf_copy.exists()
          and base64.b64decode(got.split(",", 1)[1]) == pdf_copy.read_bytes(),
          "a normal photo: its 1600 px PDF copy, as before")

    # No decode slot in time: a small original still goes in as itself, a
    # 30 MP one (under the upload limit, over the fallback's) does not.
    small = folder / "small-noslot.jpg"
    small.write_bytes(photo_jpeg(size=(800, 600), seed=6))
    mid = folder / "mid-noslot.png"
    mid.write_bytes(png_bytes(6000, 5000, body=False))
    with mock.patch.object(files, "PHOTO_DECODE_WAIT_SECONDS", 0.2), held_decode_slots(2):
        got_small = renderer._to_data_uri(str(small))
        got_mid = renderer._to_data_uri(str(mid))
    check(got_small.startswith("data:image/jpeg;base64,")
          and base64.b64decode(got_small.split(",", 1)[1]) == small.read_bytes(),
          "no slot in time, a small photo: the original itself, as before")
    check(got_mid == placeholder, "no slot in time, a 30 MP photo: the placeholder")

    # A real render: the PDF is made, small, with the placeholder in place.
    out = folder / "report.pdf"
    try:
        renderer.render_pdf(copy.deepcopy(SAMPLE_CAR_REPORT), [str(bomb), str(normal)], str(out), unverified=False)
    except Exception as exc:  # no Chromium on this machine: CI installs it
        if "Executable doesn't exist" in str(exc) or "playwright install" in str(exc):
            print(f"    skip the real render: no Chromium here ({type(exc).__name__})")
            return
        raise
    size = out.stat().st_size if out.exists() else 0
    check(0 < size < 5_000_000, f"a report with the 72 MP photo renders ({size // 1024} KB)", size)


def main_() -> int:
    init_db()
    for name, fn in (
        ("0. settings", settings_section),
        ("1. the header only", header_section),
        ("2. no copies of an oversized photo; a normal one's unchanged", no_copies_section),
        ("3. decode slots", slots_section),
        ("4. the website's ways in", website_section),
        ("5. the staff Telegram bot", telegram_section),
        ("6. HEIC", heic_section),
        ("7. the PDF never embeds an oversized original", renderer_section),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main_())
