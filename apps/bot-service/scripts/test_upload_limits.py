"""Big photos are accepted and made smaller; only image bombs are refused,
and nothing decodes one (review H1, 26 Nov 2026; owner, 29 Nov 2026:
app/storage/files.py photo_bomb, shrink_oversized, too_large_to_process, the
decode slots) -- offline, no AI call, only made-up images built here.

Decoding a picture costs width x height x 3-4 bytes whatever its file size.
A photo over 60 MP (a 108/200 MP phone mode, a panorama) is replaced at
upload by a copy of at most 60 MP, which is what is stored; a small file
declaring a huge picture (an "image bomb") is refused before anything
decodes it. Checked:

  0. the settings: 60 MP stored at most, 300 MP accepted at most, 500
     pixels a byte at most over 60 MP, Pillow's own limit at 300 MP (it
     refuses outright at twice that), 2 thumbnail/preview decodes at once,
     1 big-photo resize at once, bounded waits; the user's words;
  1. photo_bomb reads the header only: a 600-byte JPEG and a 65-byte PNG
     claiming 13,000 x 13,000, a real all-black 9,000 x 8,000 PNG (a ~70 KB
     file that decodes to 72 MB), over 300 MP from a file big enough not
     to be a ratio bomb, exactly 300 MP, over Pillow's own 600 MP: refused;
     a big photo with a real file size, a normal photo, a text file, a
     missing file: not (never raises). With warnings turned into errors
     (review L2), still a bomb. Nothing decoded to answer;
  2. shrink_oversized: a 63 MP JPEG (EXIF turn, GPS, date), a 61 MP PNG and
     a HEIC (limit lowered) are replaced by a JPEG of at most the limit,
     same aspect ratio, upright, quality 85, the date kept and no GPS (a
     PNG/HEIC becomes .jpg, the file as sent removed); a JPEG over the
     draft budget is decoded at a reduced scale (never at full size);
     under the limit nothing changes; one that can't be decoded: 400;
  3. the decode slots: at most 2 thumbnail/preview decodes at once; no slot
     in time -> no copy, quickly; a failed decode gives its slot back; an
     oversized photo is refused without waiting. The big-photo slot: one
     resize at a time; none in time -> 503, the file untouched;
  4. no thumbnail, preview, PDF image or compressed original of a photo over
     60 MP (an old one), nothing decoded; a normal photo's thumbnail and
     preview byte for byte what the code before made (the AI's input);
  5. the website's ways in: an intake upload of a bomb (413, nothing kept),
     of a 63 MP JPEG and a 61 MP PNG (200, a note, stored as a <= 60 MP
     .jpg with the date and no GPS, thumbnail and preview made), while
     busy (503, nothing kept); a case's upload-photos and the analyze-
     photos save (_save_temp_photos): a big one resized, a bomb 413 with
     all or none; save_photo (filed cases, WhatsApp) resizes too;
  6. the staff Telegram bot: a bomb FILE dropped with the words, its temp
     file removed and the hourly count given back; a big one kept resized
     with a note; while busy, the words and the count back; full detection
     (telegram_bridge.store_photos) skips a bomb and resizes a big one;
  7. HEIC (pillow-heif) under the same rules, when this Pillow can write one;
  8. the PDF (rendering/renderer._to_data_uri): a photo with no PDF copy goes
     in as itself only up to 20 MP by its header, else as a placeholder
     ("Photo too large to include"), never its bytes; a real render with a
     72 MP photo stays small.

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
from datetime import datetime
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
from PIL import Image, ImageFile, ImageOps, ImageStat  # noqa: E402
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
GPS_IFD, EXIF_IFD, ORIENTATION = 0x8825, 0x8769, 0x0112
TAKEN = datetime(2026, 11, 20, 10, 15, 30)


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


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_bytes(width: int, height: int, *, body: bool = True, pad: int = 0) -> bytes:
    """A real 8-bit greyscale PNG of width x height, all black. Its pixels
    compress about a thousand to one, so 9,000 x 8,000 is a ~70 KB file that
    decodes to 72 MB. body=False: the header only (IHDR, an empty IDAT): a
    few dozen bytes claiming the size. pad: an ancillary chunk of that many
    bytes (Pillow skips it), to make the file as big as a real photo's."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    if body:
        packer = zlib.compressobj(6)
        row = b"\x00" * (width + 1)  # filter byte + the row's pixels
        idat = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    else:
        idat = zlib.compress(b"")
    extra = _chunk(b"paDd", b"\x00" * pad) if pad else b""
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + extra + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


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


def camera_exif(orientation: int | None = 6) -> Image.Exif:
    """A phone's EXIF: the turn, a made-up GPS position, the date taken
    with its offset (Malaysia, UTC+8)."""
    exif = Image.Exif()
    if orientation:
        exif[ORIENTATION] = orientation
    exif[GPS_IFD] = {1: "N", 2: (3.0, 8.0, 30.0), 3: "E", 4: (101.0, 41.0, 10.0)}
    exif[EXIF_IFD] = {0x9003: TAKEN.strftime("%Y:%m:%d %H:%M:%S"), 0x9011: "+08:00"}
    return exif


def photo_jpeg(size=(1200, 900), seed: int = 0) -> bytes:
    """A camera-like JPEG (gradient over noise), with EXIF Orientation 6 so
    the thumbnail and preview have a turn to make."""
    w, h = size
    image = Image.merge("RGB", (Image.linear_gradient("L").resize((w, h)), Image.effect_noise((w, h), 30 + seed),
                                Image.new("L", (w, h), 90)))
    exif = Image.Exif()
    exif[ORIENTATION] = 6
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=92, exif=exif.tobytes())
    return buf.getvalue()


def _banded(size, mode="RGB") -> Image.Image:
    """A dark left-to-right gradient with a bright band along the TOP edge:
    after an Orientation-6 turn the band is on the right."""
    w, h = size
    base = Image.linear_gradient("L").rotate(90, expand=True).resize((w, h)).point(lambda v: v // 2)
    base.paste(255, (0, 0, w, h // 6))
    return Image.merge("RGB", (base, base, base)) if mode == "RGB" else base


def big_jpeg() -> bytes:
    """A real 9,600 x 6,600 (63.4 MP) phone-style JPEG: EXIF turn, GPS,
    date. A few MB: a normal pixels-per-byte ratio, not a bomb."""
    buf = io.BytesIO()
    _banded((9600, 6600)).save(buf, "JPEG", quality=90, exif=camera_exif(6).tobytes())
    return buf.getvalue()


def big_png() -> bytes:
    """A real 8,200 x 7,400 (60.7 MP) greyscale PNG with GPS and the date in
    its eXIf chunk; blocky texture, so its file is a few MB."""
    small = Image.effect_noise((1025, 925), 40).resize((8200, 7400), Image.NEAREST)
    buf = io.BytesIO()
    small.save(buf, "PNG", compress_level=1, exif=camera_exif(None).tobytes())
    return buf.getvalue()


def put(name: str, data: bytes) -> Path:
    path = SRC / name
    path.write_bytes(data)
    return path


def _heif_class():
    try:
        from pillow_heif.as_plugin import HeifImageFile
        return HeifImageFile
    except Exception:
        return None


@contextlib.contextmanager
def counted_loads():
    """Every pixel decode (ImageFile.load, and pillow-heif's own), with the
    size it decoded at."""
    loads: list[tuple[str, tuple[int, int]]] = []
    real = ImageFile.ImageFile.load

    def counting(self, *a, **kw):
        loads.append((type(self).__name__, self.size))
        return real(self, *a, **kw)

    patches = [mock.patch.object(ImageFile.ImageFile, "load", counting)]
    heif = _heif_class()
    if heif is not None and "load" in heif.__dict__:
        real_heif = heif.load

        def counting_heif(self, *a, **kw):
            loads.append((type(self).__name__, self.size))
            return real_heif(self, *a, **kw)

        patches.append(mock.patch.object(heif, "load", counting_heif))
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield loads


def derived(path: Path) -> list[Path]:
    p = str(path)
    return [d for d in (files.thumbnail_path_for(p), files.preview_path_for(p), files.pdf_image_path_for(p)) if d.exists()]


def _slots_free(sem, n: int) -> bool:
    got = 0
    while got < n and sem.acquire(blocking=False):
        got += 1
    for _ in range(got):
        sem.release()
    return got == n


def all_decode_slots_free() -> bool:
    return _slots_free(files._DECODE_SLOTS, files.PHOTO_DECODE_CONCURRENCY) and \
        _slots_free(files._BIG_SLOTS, files.BIG_DECODE_CONCURRENCY)


@contextlib.contextmanager
def held(sem, n: int):
    taken = 0
    try:
        for _ in range(n):
            assert sem.acquire(timeout=5), "a slot was still held"
            taken += 1
        yield
    finally:
        for _ in range(taken):
            sem.release()


def held_decode_slots(n: int):
    return held(files._DECODE_SLOTS, n)


def stored_facts(path) -> dict:
    """What a stored photo is: format, size, pixels, GPS, turn, the quality
    table, the date taken."""
    with Image.open(path) as im:
        exif = im.getexif()
        facts = {"format": im.format, "size": im.size, "pixels": im.width * im.height,
                 "gps": dict(exif.get_ifd(GPS_IFD)), "orientation": exif.get(ORIENTATION),
                 "quant0": (getattr(im, "quantization", None) or {}).get(0), "mode": im.mode}
    taken = files.photo_taken_at(path)
    facts["taken"] = taken.local if taken else None
    facts["taken_utc"] = taken.utc if taken else None
    return facts


def _q85_table(mode: str):
    buf = io.BytesIO()
    Image.new(mode, (64, 64), 128).save(buf, "JPEG", quality=files.PHOTO_STORE_QUALITY)
    with Image.open(buf) as im:
        return im.quantization[0]


def band_on_right(path) -> bool:
    with Image.open(path) as im:
        w, h = im.size
        right = ImageStat.Stat(im.convert("L").crop((w - w // 12, 0, w, h))).mean[0]
        left = ImageStat.Stat(im.convert("L").crop((0, 0, w // 12, h))).mean[0]
    return right > left + 60


BOMB_PNG = png_bytes(9000, 8000)                   # 72 MP from ~70 KB: a ratio bomb
HEADER_PNG = png_bytes(13000, 13000, body=False)   # 169 MP from 65 bytes
BOMB_JPEG = jpeg_claiming(13000, 13000)            # 169 MP from ~600 bytes
MID_JPEG = jpeg_claiming(9000, 8000)               # 72 MP from ~600 bytes
BIG_JPEG = big_jpeg()
BIG_PNG = big_png()


# ------------------------------------------------------------------ sections


def settings_section() -> None:
    check(files.MAX_PHOTO_PIXELS == 60_000_000 and files.MAX_ACCEPTED_PIXELS == 300_000_000
          and files.MAX_PIXELS_PER_BYTE == 500,
          "stored at most 60 MP, accepted up to 300 MP, at most 500 pixels a byte over 60 MP")
    check(Image.MAX_IMAGE_PIXELS == files.MAX_ACCEPTED_PIXELS,
          "Pillow's own limit at 300 MP for the whole process (it refuses at twice that)", Image.MAX_IMAGE_PIXELS)
    check(files.PHOTO_COMPRESS_MAX_PIXELS == files.MAX_PHOTO_PIXELS, "compress_original's cap is the same number")
    check(files.PHOTO_DECODE_CONCURRENCY == 2 and 0 < files.PHOTO_DECODE_WAIT_SECONDS <= 120,
          "2 thumbnail/preview/PDF decodes at once, a bounded wait")
    check(files.BIG_DECODE_CONCURRENCY == 1 and 0 < files.BIG_DECODE_WAIT_SECONDS <= 120
          and files.JPEG_DRAFT_MAX_PIXELS == 2 * files.MAX_PHOTO_PIXELS,
          "1 big-photo resize at once, a bounded wait; a JPEG decoded at most at 120 MP")
    check(files.PHOTO_TOO_LARGE.startswith("This photo is too large to process") and "300 megapixels" in
          files.PHOTO_TOO_LARGE and files.PHOTO_RESIZED == "Large photo resized to save space",
          "the user's words", files.PHOTO_TOO_LARGE)
    check(len(BOMB_PNG) < 200_000 and len(HEADER_PNG) < 200 and len(BOMB_JPEG) < 2_000
          and len(BIG_JPEG) < 25 * 1024 * 1024 and len(BIG_PNG) < 25 * 1024 * 1024,
          f"made-up files: bombs of {len(BOMB_PNG)}, {len(HEADER_PNG)}, {len(BOMB_JPEG)} bytes; "
          f"big photos of {len(BIG_JPEG) // 1024} KB and {len(BIG_PNG) // 1024} KB (under the 25 MB upload cap)")


def header_section() -> None:
    cases = {
        "a 600-byte JPEG claiming 13,000 x 13,000": (put("claim13k.jpg", BOMB_JPEG), True),
        "a 600-byte JPEG claiming 9,000 x 8,000": (put("claim9k.jpg", MID_JPEG), True),
        "a real all-black 9,000 x 8,000 PNG of 70 KB": (put("bomb.png", BOMB_PNG), True),
        "a 65-byte PNG claiming 13,000 x 13,000": (put("header13k.png", HEADER_PNG), True),
        "306 MP (18,000 x 17,000) from a 700 KB file: over the ceiling": (
            put("over300.png", png_bytes(18000, 17000, body=False, pad=700_000)), True),
        "exactly 300 MP (15,000 x 20,000) from a 700 KB file: allowed": (
            put("at300.png", png_bytes(15000, 20000, body=False, pad=700_000)), False),
        "72 MP from a 200 KB file (360 pixels a byte): allowed": (
            put("ratio-ok.png", png_bytes(9000, 8000, body=False, pad=200_000)), False),
        "72 MP from a 140 KB file (514 pixels a byte): refused": (
            put("ratio-bad.png", png_bytes(9000, 8000, body=False, pad=140_000)), True),
        "a real 63 MP phone JPEG": (put("big.jpg", BIG_JPEG), False),
        "a real 61 MP PNG": (put("big.png", BIG_PNG), False),
        "a normal phone-sized photo": (put("normal.jpg", photo_jpeg()), False),
        "a text file under a .jpg name (not this check's to refuse)": (put("text.jpg", b"not a picture"), False),
    }
    with counted_loads() as loads:
        for label, (path, want) in cases.items():
            check(files.photo_bomb(path) is want, f"{label}: {'refused' if want else 'not refused'}")
        check(files.photo_bomb(SRC / "missing.jpg") is False, "a missing file: False, never raises")
    check(loads == [], "nothing decoded to answer (the header only)", loads)
    over600 = put("over600.png", png_bytes(25000, 25000, body=False))
    try:
        with Image.open(over600):
            pass
        check(False, "Pillow itself refuses 625 MP at open, anywhere in the process")
    except Image.DecompressionBombError:
        check(True, "Pillow itself refuses 625 MP at open, anywhere in the process")
    check(files.photo_bomb(over600) and files.too_large_to_process(over600), "and photo_bomb says so too")
    # Review L2: with warnings turned into errors (-W error), Pillow's
    # warning over 300 MP is raised -- still a bomb, never "unreadable".
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        over = SRC / "over300.png"
        check(files.photo_bomb(over) is True and files.too_large_to_process(over) is True,
              "warnings as errors: a 306 MP header is still a bomb")
    check(files.too_large_to_process(SRC / "normal.jpg", 1_000_000) is True
          and files.too_large_to_process(SRC / "normal.jpg", 2_000_000) is False
          and files.too_large_to_process(SRC / "big.jpg") is True,
          "too_large_to_process: over 60 MP, or a lower bar asked for (the PDF's fallback)")


def shrink_section() -> None:
    folder = _tmp / "shrink"
    folder.mkdir()
    q85 = _q85_table("RGB")

    jpeg = folder / "IMG_200MP.jpg"
    jpeg.write_bytes(BIG_JPEG)
    before = stored_facts(jpeg)
    check(before["pixels"] > files.MAX_PHOTO_PIXELS and before["gps"] and before["taken"] == TAKEN,
          "the 63 MP JPEG as sent: over the limit, with GPS and the date", before)
    with counted_loads() as loads:
        got = files.shrink_oversized(jpeg)
    after = stored_facts(got) if got else {}
    w, h = after.get("size", (0, 0))
    check(got == jpeg and after["format"] == "JPEG" and after["pixels"] <= files.MAX_PHOTO_PIXELS
          and after["pixels"] > 0.99 * files.MAX_PHOTO_PIXELS,
          f"63 MP JPEG -> {w} x {h} ({after.get('pixels', 0) / 1e6:.1f} MP), same name", after)
    check(abs(w / h - 6600 / 9600) < 0.001 and band_on_right(got),
          "same aspect ratio, turned upright by its EXIF (the band now on the right)")
    check(after["taken"] == TAKEN and after["taken_utc"] == datetime(2026, 11, 20, 2, 15, 30)
          and after["gps"] == {} and after["orientation"] is None,
          "the date taken kept (with its offset); no GPS, no turn left in the EXIF", after)
    check(after["quant0"] == q85, "saved at quality 85, as compress_original")
    check(loads and {size for _, size in loads} == {(9600, 6600)},
          "under the draft budget (120 MP): decoded at its own size, once (later load() calls are no-ops)", loads)

    png = folder / "pano.png"
    png.write_bytes(BIG_PNG)
    got = files.shrink_oversized(png)
    after = stored_facts(got) if got else {}
    check(got is not None and got.name == "pano.jpg" and not png.exists() and after["format"] == "JPEG"
          and after["pixels"] <= files.MAX_PHOTO_PIXELS and after["mode"] == "L",
          f"61 MP PNG -> {after.get('size')} pano.jpg, the PNG removed", after)
    check(after["taken"] == TAKEN and after["gps"] == {} and abs(after["size"][0] / after["size"][1] - 8200 / 7400) < 0.001,
          "the PNG's date kept, its GPS gone, same aspect ratio", after)

    # A JPEG over the draft budget never decodes at full size: at 1/2 here.
    draft = folder / "draft.jpg"
    draft.write_bytes(BIG_JPEG)
    with mock.patch.object(files, "JPEG_DRAFT_MAX_PIXELS", 20_000_000), counted_loads() as loads:
        got = files.shrink_oversized(draft)
    check(loads and all(size == (4800, 3300) for _, size in loads) and stored_facts(got)["size"] == (3300, 4800),
          "over the draft budget: decoded at 1/2 scale (4,800 x 3,300), never at full size", loads)

    normal = folder / "normal.jpg"
    normal.write_bytes(photo_jpeg())
    before_bytes = normal.read_bytes()
    check(files.shrink_oversized(normal) is None and normal.read_bytes() == before_bytes,
          "under the limit: nothing done, the file byte for byte")
    broken = folder / "broken.png"
    broken.write_bytes(png_bytes(9000, 8000, body=False, pad=200_000))
    try:
        files.shrink_oversized(broken)
        check(False, "over the limit but can't be decoded: PhotoNotStored 400")
    except files.PhotoNotStored as exc:
        check(exc.status == 400 and exc.message == files.PHOTO_UNREADABLE and broken.exists()
              and not [p for p in folder.iterdir() if p.name.endswith(".tmp")],
              "over the limit but can't be decoded: 400, the file left for the caller, no temp file")
    check(all_decode_slots_free(), "every slot given back")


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
    check(peak[0] <= files.PHOTO_DECODE_CONCURRENCY and len(results) == 6 and all(results),
          f"6 threads at once: at most {files.PHOTO_DECODE_CONCURRENCY} decodes at a time (peak {peak[0]}), all made",
          (peak[0], results))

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
    check(got is None and waited < 2, f"a photo over 60 MP gets no preview, without waiting for a slot ({waited:.2f}s)")

    # The big-photo slot (limit lowered so small photos count as big).
    smalls = [folder / f"big-{i}.jpg" for i in range(4)]
    for i, p in enumerate(smalls):
        p.write_bytes(photo_jpeg(size=(300, 200), seed=i))
    real_resize = Image.Image.resize
    running, peak = [0], [0]

    def slow_resize(self, *a, **kw):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.15)
        try:
            return real_resize(self, *a, **kw)
        finally:
            with lock:
                running[0] -= 1

    results = []
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 20_000), mock.patch.object(Image.Image, "resize", slow_resize):
        threads = [threading.Thread(target=lambda p=p: results.append(files.shrink_oversized(p))) for p in smalls]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)
    check(peak[0] == 1 and len(results) == 4 and all(results),
          f"4 big photos at once: resized one at a time (peak {peak[0]}), all done", (peak[0], results))
    lone = folder / "lone.jpg"
    lone.write_bytes(photo_jpeg(size=(300, 200)))
    before = lone.read_bytes()
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 20_000), mock.patch.object(files, "BIG_DECODE_WAIT_SECONDS", 0.2), \
            held(files._BIG_SLOTS, 1):
        started = time.monotonic()
        try:
            files.shrink_oversized(lone)
            status = None
        except files.PhotoNotStored as exc:
            status = exc.status
        waited = time.monotonic() - started
    check(status == 503 and lone.read_bytes() == before and waited < 5,
          f"the big-photo slot busy past the wait ({waited:.1f}s): 503, the file untouched")
    check(all_decode_slots_free(), "every slot given back")


def _old_preview_and_thumb(src: Path, out: Path) -> tuple[bytes, bytes]:
    """generate_preview / generate_thumbnail's decode as it was before this
    change (master 94532da), to compare bytes with."""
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
        for name, data in (("bomb.png", BOMB_PNG), ("claim9k.jpg", MID_JPEG), ("old-big.jpg", BIG_JPEG)):
            path = folder / name
            path.write_bytes(data)
            with counted_loads() as loads:
                got = (files.generate_thumbnail(str(path)), files.generate_preview(str(path)),
                       files.generate_pdf_image(str(path)), files.compress_original(str(path)))
            check(got == (None, None, None, None) and loads == [] and derived(path) == [] and path.read_bytes() == data,
                  f"{name} (over 60 MP, an old one): no thumbnail, preview, PDF image or compressed original; "
                  "nothing decoded or written", (got, loads, derived(path)))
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


def _intake_files(report_id: str) -> list[Path]:
    folder = Path(settings.storage_dir) / "intake" / report_id
    return sorted(p for p in folder.iterdir() if not p.name.endswith((".webp", "_thumb.jpg"))) if folder.is_dir() else []


def _photo_rows(report_id: str) -> list[IntakePhoto]:
    db = SessionLocal()
    try:
        return db.query(IntakePhoto).filter(IntakePhoto.report_id == report_id).all()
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


def _detail(r) -> str:
    return r.json().get("detail", "") if r.headers.get("content-type", "").startswith("application/json") else r.text


def website_section() -> None:
    with TestClient(main.app) as client:
        user_id = sign_in(client)
        rid = client.post("/intake").json()["id"]
        bombs = (("IMG_0001.png", BOMB_PNG, "image/png"), ("IMG_0002.jpg", BOMB_JPEG, "image/jpeg"),
                 ("IMG_0003.png", HEADER_PNG, "image/png"),
                 ("IMG_0009.png", png_bytes(18000, 17000, body=False, pad=700_000), "image/png"))
        for name, data, mime in bombs:
            with counted_loads() as loads:
                r = client.post(f"/intake/{rid}/photos", files={"file": (name, data, mime)})
            detail = _detail(r)
            check(r.status_code == 413 and name in detail and "too large to process" in detail and loads == [],
                  f"intake upload of the bomb {name}: 413, nothing decoded", (r.status_code, detail, loads))
        check(_intake_files(rid) == [] and _photo_rows(rid) == [], "nothing kept: no file, no photo row",
              _intake_files(rid))

        r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_200MP.jpg", BIG_JPEG, "image/jpeg")})
        body = r.json()
        rows = _photo_rows(rid)
        row = rows[0] if rows else None
        facts = stored_facts(row.path) if row else {}
        check(r.status_code == 200 and body.get("note") == files.PHOTO_RESIZED and row is not None
              and facts["pixels"] <= files.MAX_PHOTO_PIXELS and facts["gps"] == {}
              and row.size_bytes == Path(row.path).stat().st_size and row.taken_at_local == TAKEN,
              f"a 63 MP JPEG: accepted ({body.get('note')}), stored at {facts.get('size')}, the date on the row, "
              "no GPS, size_bytes the stored size", (r.status_code, body, facts))
        check(row is not None and files.thumbnail_path_for(row.path).exists() and files.preview_path_for(row.path).exists()
              and (body.get("photo") or {}).get("preview_url", "").endswith("_preview.webp"),
              "its thumbnail and preview made from the stored copy")

        r = client.post(f"/intake/{rid}/photos", files={"file": ("PANO.png", BIG_PNG, "image/png")})
        rows = _photo_rows(rid)
        png_row = next((x for x in rows if x.original_name == "PANO.png"), None)
        check(r.status_code == 200 and r.json().get("note") == files.PHOTO_RESIZED and png_row is not None
              and png_row.path.endswith(".jpg") and stored_facts(png_row.path)["pixels"] <= files.MAX_PHOTO_PIXELS
              and not any(p.suffix == ".png" for p in _intake_files(rid)),
              "a 61 MP PNG: accepted, stored as a <= 60 MP .jpg, no PNG left", (r.status_code, r.text[:200]))

        r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_0004.jpg", photo_jpeg(), "image/jpeg")})
        photo = r.json().get("photo") or {}
        check(r.status_code == 200 and "note" not in r.json() and photo.get("thumb_url", "").endswith("_thumb.jpg"),
              "a normal photo goes in as before (no note)", r.text[:200])

        count = len(_intake_files(rid))
        with mock.patch.object(files, "BIG_DECODE_WAIT_SECONDS", 0.2), held(files._BIG_SLOTS, 1):
            r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_BUSY.jpg", BIG_JPEG[:-10] + b"busy-bytes", "image/jpeg")})
        check(r.status_code == 503 and files.PHOTO_BUSY in _detail(r) and len(_intake_files(rid)) == count,
              "a big one while the resize slot is busy: 503 (the browser sends it again), nothing kept",
              (r.status_code, _detail(r)))

        case_id = _new_case(user_id)
        prefix = f"u{user_id}-"
        r = client.post(f"/reports/{case_id}/upload-photos",
                        files=[("photos", ("ok.jpg", photo_jpeg(size=(400, 300)), "image/jpeg")),
                               ("photos", ("huge.png", BOMB_PNG, "image/png"))])
        detail = _detail(r)
        left = [p for p in files.tmp_dir().iterdir() if p.name.startswith(prefix)]
        check(r.status_code == 413 and "'huge.png'" in detail and "too large to process" in detail and left == [],
              "a case's upload-photos with a bomb: 413 with the words, all or none (no temp file left)",
              (r.status_code, detail, left))
        r = client.post(f"/reports/{case_id}/upload-photos",
                        files=[("photos", ("ok.jpg", photo_jpeg(size=(400, 300)), "image/jpeg")),
                               ("photos", ("pano.png", BIG_PNG, "image/png"))])
        temps = r.json().get("temp_photo_paths") or []
        check(r.status_code == 200 and len(temps) == 2 and temps[1].endswith(".jpg")
              and stored_facts(temps[1])["pixels"] <= files.MAX_PHOTO_PIXELS and Path(temps[1]).name.startswith(prefix),
              "a case's upload-photos with a 61 MP PNG: saved as a <= 60 MP u<id>-....jpg", (r.status_code, temps))

        saved = files.save_photo(case_id, temps[1], 1) if len(temps) == 2 else ""
        check(saved.endswith("photo_01.jpg") and files.preview_path_for(saved).exists(),
              "save_photo of the resized one: photo_01.jpg, with its preview")
        raw = put("whatsapp.png", BIG_PNG)
        saved = files.save_photo(case_id, str(raw), 2)
        check(saved.endswith("photo_02.jpg") and stored_facts(saved)["pixels"] <= files.MAX_PHOTO_PIXELS
              and not Path(saved).with_suffix(".png").exists() and files.preview_path_for(saved).exists(),
              "save_photo of a 61 MP PNG that came another way (WhatsApp): stored as a <= 60 MP photo_02.jpg")

    # /reports/analyze-photos saves the same way before its AI call.
    who = SimpleNamespace(id="analyst")
    uploads = [UploadFile(file=io.BytesIO(photo_jpeg(size=(400, 300))), filename="a.jpg"),
               UploadFile(file=io.BytesIO(MID_JPEG), filename="b.jpg")]
    try:
        main._save_temp_photos(uploads, [".jpg", ".jpg"], who)
        check(False, "analyze-photos' save refuses the bomb")
    except main.HTTPException as exc:
        left = [p for p in files.tmp_dir().iterdir() if p.name.startswith("uanalyst-")]
        check(exc.status_code == 413 and "'b.jpg'" in str(exc.detail) and left == [],
              "analyze-photos' save: a bomb 413 with the words, all or none", (exc.status_code, exc.detail, left))
    uploads = [UploadFile(file=io.BytesIO(BIG_JPEG), filename="big.jpg")]
    saved = main._save_temp_photos(uploads, [".jpg"], who)
    check(len(saved) == 1 and stored_facts(saved[0])["pixels"] <= files.MAX_PHOTO_PIXELS,
          "analyze-photos' save: a 63 MP JPEG saved resized (what Gemini then gets)")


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
              "a bomb image file: the words, not added, its temp file removed", (out.texts, session.photo_paths))
        await tg.handle_document(_update(staff_tg, out, _Document(BIG_JPEG, "image/jpeg", "IMG_200MP.jpg")), None)
        session = state.get_session(str(staff_tg))
        kept = session.photo_paths[-1] if session.photo_paths else ""
        check(len(session.photo_paths) == 1 and stored_facts(kept)["pixels"] <= files.MAX_PHOTO_PIXELS
              and out.texts[-2].startswith("📄 Got IMG_200MP.jpg: added to this report as a photo.")
              and "resized to save space" in out.texts[-2],
              "a 63 MP image file: kept, resized, and the reply says so", out.texts[-2:])
        await tg.handle_document(_update(staff_tg, out, _Document(photo_jpeg(size=(400, 300)), "image/jpeg", "ok.jpg")), None)
        check(len(state.get_session(str(staff_tg)).photo_paths) == 2 and "resized" not in out.texts[-2],
              "a normal image file: kept as before", out.texts[-2:])
        state.reset_session(str(staff_tg))

        # Unvetted: counted before the download, given back when refused.
        out = _Outbox()
        state.reset_session(str(fresh_tg))
        limits.photo_uploads.reset()
        await tg.handle_document(_update(fresh_tg, out, _Document(BOMB_JPEG, "image/jpeg", "big.jpg")), None)
        counted = len(limits.photo_uploads._times.get(fresh_id, ()))
        check(out.texts[-1:] == [files.PHOTO_TOO_LARGE] and counted == 0,
              "unvetted, a bomb: refused, and given back to the hourly photo count", (out.texts, counted))
        temps_before = tg_temp_files()
        with mock.patch.object(files, "BIG_DECODE_WAIT_SECONDS", 0.2), held(files._BIG_SLOTS, 1):
            await tg.handle_document(_update(fresh_tg, out, _Document(BIG_JPEG, "image/jpeg", "big2.jpg")), None)
        counted = len(limits.photo_uploads._times.get(fresh_id, ()))
        check(out.texts[-1:] == [files.PHOTO_BUSY] and counted == 0 and tg_temp_files() == temps_before
              and state.get_session(str(fresh_tg)).photo_paths == [],
              "unvetted, a big one while the resize slot is busy: the words, the count given back, no temp file left",
              (out.texts, counted))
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

    # Full detection copies the chat's photos into a draft.
    bomb = put("tg-bomb.png", BOMB_PNG)
    big = put("tg-big.png", BIG_PNG)
    ok = put("tg-ok.jpg", photo_jpeg(size=(400, 300)))
    kept, skipped = telegram_bridge.store_photos(gen_id(), [str(bomb), str(big), str(ok)])
    check(len(kept) == 2 and skipped == 1 and kept[0]["ext"] == ".jpg" and kept[0]["path"].endswith(".jpg")
          and stored_facts(kept[0]["path"])["pixels"] <= files.MAX_PHOTO_PIXELS
          and kept[0]["size"] == Path(kept[0]["path"]).stat().st_size and kept[0]["taken_at_local"] == TAKEN,
          "full detection: the bomb skipped, the 61 MP PNG kept as a <= 60 MP .jpg (date kept), the normal one kept",
          (kept, skipped))


def heic_section() -> None:
    heic = SRC / "small.heic"
    try:
        Image.new("RGB", (64, 48), (200, 10, 10)).save(heic, "HEIF", exif=camera_exif(None).tobytes())
    except Exception as exc:  # no HEIF encoder in this pillow-heif build
        print(f"    skip HEIC: this Pillow can't write one here ({type(exc).__name__})")
        return
    check(files.photo_bomb(heic) is False and files.shrink_oversized(heic) is None
          and files.generate_thumbnail(str(heic)) is not None,
          "a HEIC under the limit: processed as before (thumbnail made, nothing resized)")
    # The same code path a 108 MP HEIC takes, with the limit lowered to
    # 2,000 px (a real one would take minutes to encode here).
    copy = SRC / "big.heic"
    copy.write_bytes(heic.read_bytes())
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 2000):
        got = files.shrink_oversized(copy)
    facts = stored_facts(got) if got else {}
    check(got is not None and got.name == "big.jpg" and not copy.exists() and facts["format"] == "JPEG"
          and facts["pixels"] <= 2000 and facts["taken"] == TAKEN and facts["gps"] == {},
          f"a HEIC over the limit: a {facts.get('size')} .jpg, the HEIC removed, the date kept, no GPS", facts)
    with mock.patch.object(files, "MAX_PHOTO_PIXELS", 2000), TestClient(main.app) as client:
        sign_in(client)
        rid = client.post("/intake").json()["id"]
        r = client.post(f"/intake/{rid}/photos", files={"file": ("IMG_0005.heic", heic.read_bytes(), "image/heic")})
        rows = _photo_rows(rid)
    check(r.status_code == 200 and r.json().get("note") == files.PHOTO_RESIZED and rows and rows[0].path.endswith(".jpg")
          and rows[0].taken_at_local == TAKEN,
          "a HEIC intake upload over the limit: accepted, stored as .jpg with its date", r.text[:200])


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
          "a 72 MP photo with no PDF copy (an old one): the placeholder, not its bytes; nothing decoded",
          (got[:40], loads))

    normal = folder / "normal.jpg"
    normal.write_bytes(photo_jpeg(seed=5))
    got = renderer._to_data_uri(str(normal))
    pdf_copy = files.pdf_image_path_for(str(normal))
    check(got.startswith("data:image/jpeg;base64,") and pdf_copy.exists()
          and base64.b64decode(got.split(",", 1)[1]) == pdf_copy.read_bytes(),
          "a normal photo: its 1600 px PDF copy, as before")

    # No decode slot in time: a small original still goes in as itself, a
    # 30 MP one (under the stored limit, over the fallback's) does not.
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
        ("1. bombs, by the header only", header_section),
        ("2. big photos made smaller", shrink_section),
        ("3. decode slots", slots_section),
        ("4. no copies decoded from a photo over 60 MP; a normal one's unchanged", no_copies_section),
        ("5. the website's ways in", website_section),
        ("6. the staff Telegram bot", telegram_section),
        ("7. HEIC", heic_section),
        ("8. the PDF never embeds an oversized original", renderer_section),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main_())
