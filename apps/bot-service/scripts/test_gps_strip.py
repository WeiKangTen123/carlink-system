"""No stored photo, and nothing sent to Gemini, carries a location (owner
decision D7: "keep the date, no location"; security review M4, 26 Nov 2026:
app/storage/photo_metadata.strip_metadata) -- offline, no AI call, only
synthetic photos made here (no real photo, nothing from example_case).

Every photo below carries a made-up GPS position (EXIF GPS IFD, XMP), camera
details, a serial number and a place name ("Leakville") wherever its format
can hold them, plus a date taken and an EXIF turn (Orientation 6).

  1. each format -- JPEG (baseline, with XMP, IPTC, a comment, an MPO's
     index, a second picture and a trailer after its end; a phone's MPO,
     two pictures; progressive, with XMP between its scans), PNG (eXIf,
     XMP, text, ImageMagick's raw EXIF, a
     private chunk), PNG turned by XMP only, WebP (lossy with a colour
     profile; lossless with alpha), HEIC: no GPS or other EXIF left and
     none of the made-up strings anywhere in the file; the date kept
     (photo_taken_at reads the same); the turn kept (shown the same way
     up); the colour profile kept; the pixels identical; JPEG's frame,
     tables and compressed scans byte for byte (nothing re-compressed),
     PNG's IDAT and WebP's picture chunks byte for byte, HEIC the same
     length with the coded picture and every box byte for byte; the
     thumbnail and preview (the AI's input at intake) byte for byte what
     the original makes; a second clean changes nothing;
  2. awkward files: cut off after or inside the EXIF, stray bytes between
     segments (re-encoded), not a picture (recorded as NOT cleaned), an EXIF
     split over two segments, an APP of length 0 or 1, a HEIC motion
     photo's video box; a TIFF under a .jpg or .png name and a HEIF layout this
     can't clean in place: a clean re-encode (a .jpg, upright, the date
     kept), the log naming the kind of failure only; with reencode=False
     (the public bot's download) left alone; not an image, a missing
     file: left, no exception;
  3. every way in, switch off (the default): a website intake upload
     (each format; the row's date kept), the case form's upload-photos
     save (_save_temp_photos) and POST /reports
     (save_photo), save_photo itself, a public Telegram report (the bot's
     download and _store_photos), the staff Telegram bot's photo and image
     files, staff Telegram full detection (telegram_bridge.store_photos),
     WhatsApp's download;
  4. what goes to Gemini: draft_report's input (the staff bot's photos and
     image files) is the cleaned file -- no GPS,
     the date, the same pixels;
  5. with settings.photo_store_compress on: still no location anywhere;
  6. old photos already stored are not touched (the owner deferred that):
     starting the api and making a preview leave one byte for byte;
  7. hostile files (review D2 H1-H3, L2, L6): the review's HEIF iloc bomb
     (~600 bytes), overlapping HEIF extents, a PNG text bomb, JPEGs of
     tiny markers or empty tables, a stuffed-byte scan, WebP and PNG chunk
     spam, an APP of length 0 -- each under 3 s and a memory peak under 3x
     the file + 16 MB, refused or cleaned; the website's photo save, the
     staff bot (image file and photo) and WhatsApp refuse a file that isn't
     a picture before cleaning it;
  8-10. the later reviews (D2-fixes, D2-third, D2-fourth), as named below;
  11. review D2-fixes L6: a JPEG APP0 that is not JFIF or JFXX (made-up
     text in it) is removed, JFIF and JFXX kept byte for byte, the pixels
     the same; a HEIF "uri " item's data zeroed in place, the picture
     item's data byte for byte.

    python scripts/test_gps_strip.py
"""
import asyncio
import base64
import contextlib
import io
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback
import tracemalloc
import zlib
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # apps/bot-service
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
_tmp = Path(tempfile.mkdtemp(prefix="gps-strip-test-"))
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["MIN_FREE_DISK_GB"] = "0"
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ.pop("PHOTO_STORE_COMPRESS", None)
# The staff bot's AI check needs a company key to exist; nothing calls
# Gemini (call_structured is replaced below, and the CI runner refuses
# outside traffic).
os.environ["GEMINI_API_KEY"] = "fake-company-key"
os.environ["TELEGRAM_BOT_TOKEN"] = "123456:fake-token-for-tests"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageChops, ImageOps, ImageStat, PngImagePlugin  # noqa: E402
from starlette.datastructures import UploadFile  # noqa: E402

import app.api.main as main  # noqa: E402
from app.ai import extraction  # noqa: E402
from app.api import limits  # noqa: E402
from app.auth.core import utc_now  # noqa: E402
from app.channels import telegram as tg  # noqa: E402
from app.channels import telegram_public as tp  # noqa: E402
from app.channels import whatsapp  # noqa: E402
from app.config import settings  # noqa: E402
from app.conversation import state  # noqa: E402
from app.conversation.state import PublicForm, PublicStep  # noqa: E402
from app.intake import public, telegram_bridge  # noqa: E402
from app.reports.db import SessionLocal, init_db  # noqa: E402
from app.reports.models import ChatLink, IntakePhoto, Report, User, gen_id  # noqa: E402
from app.storage import files, photo_metadata  # noqa: E402
from app.intake.photos import is_readable_image  # noqa: E402
from auth_helpers import sign_in  # noqa: E402

ORIENTATION, GPS_IFD, EXIF_IFD = 0x0112, 0x8825, 0x8769
DATE_ORIGINAL, OFFSET_ORIGINAL, DATE_DIGITIZED = 0x9003, 0x9011, 0x9004
KEPT_TOP, KEPT_SUB = {ORIENTATION, EXIF_IFD}, {DATE_ORIGINAL, OFFSET_ORIGINAL, DATE_DIGITIZED}
TAKEN_TEXT = "2026:11:20 09:15:30"
TAKEN = datetime(2026, 11, 20, 9, 15, 30)
# Strings that must not survive anywhere in a cleaned file.
LEAKS = (b"SyntheticCam", b"LeakModel", b"SER-LEAK-42", b"Leakville", b"GPSLatitude", b"GPSLongitude")
XMP = (
    b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/">'
    b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description '
    b'xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" '
    b'exif:GPSLatitude="3,8.5N" exif:GPSLongitude="101,41.17E" photoshop:City="Leakville"/>'
    b'</rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
)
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
        print(f"    FAIL {label}" + (f"\n         {str(why)[:1500]}" if why != "" else ""))
    return bool(cond)


def need(cond, label: str, why="") -> None:
    """A check the rest of the section stands on."""
    if not check(cond, label, why):
        raise AssertionError(label)


def run_section(name: str, fn) -> None:
    _section["name"] = name
    print(f"\n{name}")
    try:
        fn()
    except Exception as exc:
        FAILURES.append((name, f"crashed: {type(exc).__name__}"))
        print(f"    FAIL crashed: {type(exc).__name__}: {exc}")
        traceback.print_exc()


@contextlib.contextmanager
def compress(value: str):
    old = settings.photo_store_compress
    settings.photo_store_compress = value
    try:
        yield
    finally:
        settings.photo_store_compress = old


# ------------------------------------------------------------- synthetic photos


def _srgb() -> bytes | None:
    try:
        from PIL import ImageCms

        return ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    except Exception:  # Pillow without littlecms: the profile checks are skipped
        return None


SRGB = _srgb()


def _can_write_heic() -> bool:
    try:
        Image.new("RGB", (16, 16)).save(io.BytesIO(), "HEIF")
        return True
    except Exception:
        return False


HEIC = _can_write_heic()


def picture(size=(480, 320), alpha=False) -> Image.Image:
    """A left-to-right gradient with a bright band along the top over noise:
    a wrong turn shows, and it compresses like a photo."""
    w, h = size
    grad = Image.linear_gradient("L").rotate(90, expand=True).resize((w, h))
    noise = Image.effect_noise((w, h), 40)
    band = Image.new("L", (w, h), 0)
    band.paste(255, (0, 0, w, h // 6))
    image = Image.merge("RGB", (grad, noise, band))
    if alpha:
        image.putalpha(Image.linear_gradient("L").resize((w, h)))
    return image


def full_exif(orientation: int | None = 6, date: str | None = TAKEN_TEXT) -> Image.Exif:
    exif = Image.Exif()
    exif[0x010F] = "SyntheticCam"  # Make
    exif[0x0110] = "LeakModel"  # Model
    exif[0x010E] = "Parked at Leakville depot"  # ImageDescription
    if orientation:
        exif[ORIENTATION] = orientation
    exif[GPS_IFD] = {1: "N", 2: (3.0, 8.0, 30.0), 3: "E", 4: (101.0, 41.0, 10.0), 6: 12.5}
    sub = {0xA431: "SER-LEAK-42"}  # BodySerialNumber
    if date:
        sub.update({DATE_ORIGINAL: date, OFFSET_ORIGINAL: "+08:00", DATE_DIGITIZED: date})
    exif[EXIF_IFD] = sub
    return exif


def _segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def _after_app0(data: bytes, extra: bytes) -> bytes:
    """extra put in after SOI and the JFIF APP0 (if any)."""
    at = 2
    if data[2:4] == b"\xff\xe0":
        at = 4 + int.from_bytes(data[4:6], "big")
    return data[:at] + extra + data[at:]


def jpeg_with_everything() -> bytes:
    """A camera JPEG with EXIF (GPS, turn 6, date), a colour profile, XMP,
    IPTC, a comment, an MPO's index, and after its end a second picture
    with GPS of its own and a phone's trailer."""
    buf = io.BytesIO()
    options = {"quality": 92, "exif": full_exif().tobytes()}
    if SRGB:
        options["icc_profile"] = SRGB
    picture().save(buf, "JPEG", **options)
    data = buf.getvalue()
    extra = (_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + XMP)
             + _segment(0xED, b"Photoshop 3.0\x008BIM\x04\x04\x00\x00\x00\x00\x00\x0c\x1c\x02\x5a\x00\x09Leakville")
             + _segment(0xE2, b"MPF\x00" + b"\x00" * 16)
             + _segment(0xEB, b"JP\x00\x00jumbf c2pa Leakville")
             + _segment(0xFE, b"taken near Leakville"))
    data = _after_app0(data, extra)
    second = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 10, 10)).save(second, "JPEG", exif=full_exif().tobytes())
    return data + second.getvalue() + b"SEFHmotion-photo Leakville GPSLatitude"


def progressive_with_xmp_between_scans() -> tuple[bytes, bytes]:
    """(the plain progressive JPEG, the same with an XMP block between its
    first and second scans)."""
    buf = io.BytesIO()
    picture().save(buf, "JPEG", quality=90, progressive=True, exif=full_exif().tobytes())
    plain = buf.getvalue()
    first = plain.index(b"\xff\xda")
    second = plain.index(b"\xff\xda", first + 2)
    # Before the tables (DHT) that lead into the second scan, if any.
    at = plain.rfind(b"\xff\xc4", first, second)
    at = second if at < 0 else at
    with_xmp = plain[:at] + _segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00" + XMP) + plain[at:]
    return plain, with_xmp


def _png_chunk(ctype: bytes, body: bytes) -> bytes:
    return len(body).to_bytes(4, "big") + ctype + body + (zlib.crc32(ctype + body) & 0xFFFFFFFF).to_bytes(4, "big")


def png_with_everything(alpha=False) -> bytes:
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", XMP.decode(), zip=True)
    info.add_text("Comment", "Parked at Leakville")
    raw = full_exif(orientation=None).tobytes()
    info.add_text("Raw profile type exif", f"\nexif\n{len(raw):8d}\n{raw.hex()}\n", zip=True)
    buf = io.BytesIO()
    options = {"exif": full_exif().tobytes(), "pnginfo": info}
    if SRGB:
        options["icc_profile"] = SRGB
    picture(alpha=alpha).save(buf, "PNG", **options)
    data = buf.getvalue()
    iend = data.rindex(b"IEND") - 4
    return data[:iend] + _png_chunk(b"caBX", b"c2pa Leakville GPSLatitude") + data[iend:] + b"trailing Leakville"


def png_turned_by_xmp_only() -> bytes:
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp",
                  '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
                  '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                  '<rdf:Description xmlns:tiff="http://ns.adobe.com/tiff/1.0/" tiff:Orientation="6" '
                  'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" photoshop:City="Leakville"/>'
                  '</rdf:RDF></x:xmpmeta>')
    buf = io.BytesIO()
    picture((300, 200)).save(buf, "PNG", pnginfo=info)
    return buf.getvalue()


def webp_with_everything(lossless=False) -> bytes:
    buf = io.BytesIO()
    options = {"exif": full_exif().tobytes(), "xmp": XMP}
    if lossless:
        options["lossless"] = True
    else:
        options["quality"] = 90
    if SRGB:
        options["icc_profile"] = SRGB
    picture(alpha=lossless).save(buf, "WEBP", **options)
    return buf.getvalue()


def heic_with_everything() -> bytes:
    buf = io.BytesIO()
    picture().save(buf, "HEIF", quality=90, exif=full_exif().tobytes(), xmp=XMP)
    return buf.getvalue()


def tiff_with_gps() -> bytes:
    buf = io.BytesIO()
    picture((300, 200)).save(buf, "TIFF", exif=full_exif().tobytes())
    return buf.getvalue()


def plain_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    picture((320, 240)).save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _box(btype: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + btype + payload


def _full(btype: bytes, version: int, payload: bytes) -> bytes:
    return _box(btype, bytes([version]) + b"\x00\x00\x00" + payload)


def _infe(item_id: int, item_type: bytes, content_type: bytes = b"") -> bytes:
    payload = item_id.to_bytes(2, "big") + b"\x00\x00" + item_type + b"\x00"
    if item_type == b"mime":
        payload += content_type + b"\x00"
    return _full(b"infe", 2, payload)


def _heif(entries: list[bytes], iloc: bytes, mdat: bytes = b"") -> bytes:
    """A HEIF skeleton: ftyp, meta (hdlr, iinf, iloc), mdat."""
    meta = _full(b"meta", 0, _full(b"hdlr", 0, b"\x00" * 4 + b"pict" + b"\x00" * 13)
                 + _full(b"iinf", 0, len(entries).to_bytes(2, "big") + b"".join(entries)) + iloc)
    return _box(b"ftyp", b"heic\x00\x00\x00\x00mif1heic") + meta + _box(b"mdat", mdat)


def heif_iloc_bomb(items: int = 60) -> bytes:
    """Review D2 H1: iloc with every field size 0, each 8-byte item claiming
    65,535 extents that take no bytes (~600 bytes in all)."""
    entry = (1).to_bytes(2, "big") + b"\x00\x00" + b"\x00\x00" + b"\xff\xff"  # id, method, data ref, extents
    return _heif([_infe(1, b"Exif")], _full(b"iloc", 1, b"\x00\x00" + items.to_bytes(2, "big") + entry * items))


def heif_overlapping_extents(extents: int = 60, mdat_size: int = 100_000) -> bytes:
    """Review D2 H1, second variant: one XMP item whose extents each cover the whole file."""
    def build(length: int) -> bytes:
        item = (1).to_bytes(2, "big") + b"\x00\x00" + extents.to_bytes(2, "big")
        item += ((0).to_bytes(4, "big") + length.to_bytes(4, "big")) * extents
        iloc = _full(b"iloc", 0, b"\x44\x00" + (1).to_bytes(2, "big") + item)
        return _heif([_infe(1, b"mime", b"application/rdf+xml")], iloc, b"x" * mdat_size)
    return build(len(build(0)))


def png_text_bomb(chunks: int = 300) -> bytes:
    """Review D2 H2: zTXt chunks of ~1 KB that each inflate to 1 MB (XMP,
    raw EXIF and other keywords)."""
    ihdr = photo_metadata._png_chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0]))
    spaces = zlib.compress(b" " * 2**20, 9)
    zeros = zlib.compress(b"0" * 2**20, 9)
    texts = []
    for i in range(chunks):
        keyword = (b"XML:com.adobe.xmp", b"Raw profile type exif", b"Comment")[i % 3]
        texts.append(photo_metadata._png_chunk(b"zTXt", keyword + b"\x00\x00" + (zeros if i % 3 == 1 else spaces)))
    idat = photo_metadata._png_chunk(b"IDAT", zlib.compress(b"\x00" * 4))
    return (b"\x89PNG\r\n\x1a\n" + ihdr + b"".join(texts) + idat + photo_metadata._png_chunk(b"IEND", b""))


def put(name: str, data: bytes) -> Path:
    path = SRC / name
    path.write_bytes(data)
    return path


# ------------------------------------------------------------- what a file holds


def facts(path_or_bytes) -> dict:
    """What Pillow sees: pixels, turn, date, colour profile, EXIF tags."""
    data = path_or_bytes if isinstance(path_or_bytes, bytes) else Path(path_or_bytes).read_bytes()
    with Image.open(io.BytesIO(data)) as im:
        exif = im.getexif()
        info = dict(im.info)
        out = {
            "format": im.format,
            "top": set(exif),
            "gps": dict(exif.get_ifd(GPS_IFD)),
            "sub": dict(exif.get_ifd(EXIF_IFD)),
            "orientation": exif.get(ORIENTATION),
            "xmp": info.get("xmp") or info.get("XML:com.adobe.xmp") or b"",
            "icc": info.get("icc_profile"),
            "heif_orientation": info.get("original_orientation"),
        }
        im.load()
        out["mode"], out["size"], out["pixels"] = im.mode, im.size, im.tobytes()
        upright = ImageOps.exif_transpose(im)
        out["upright"] = (upright.size, upright.tobytes())
    return out


def leaks(data: bytes) -> list[bytes]:
    return [s for s in LEAKS if s in data]


def clean_facts(f: dict) -> bool:
    """No GPS, nothing but the turn and the date (owner decision D7)."""
    xmp = f["xmp"] if isinstance(f["xmp"], bytes) else f["xmp"].encode()
    return (not f["gps"] and f["top"] <= KEPT_TOP and set(f["sub"]) <= KEPT_SUB
            and b"GPS" not in xmp and b"Leakville" not in xmp)


def is_clean(path) -> tuple[bool, object]:
    data = Path(path).read_bytes()
    f = facts(data)
    ok = clean_facts(f) and not leaks(data)
    return ok, {"leaks": leaks(data), "top": f["top"], "sub": f["sub"], "gps": f["gps"]}


def taken_kept(path) -> bool:
    taken = files.photo_taken_at(path)
    return taken is not None and taken.local == TAKEN


def jpeg_parts(data: bytes) -> tuple[list[bytes], bytes, list[int]]:
    """(the non-metadata segments before the first scan, the bytes from the
    first scan to the main picture's end, the APPn/COM markers seen before
    the first scan) -- read here independently of photo_metadata."""
    pos, tables, apps = 2, [], []
    while data[pos + 1] != 0xDA:
        marker = data[pos + 1]
        end = pos + 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            apps.append(marker)
        else:
            tables.append(data[pos:end])
        pos = end
    return tables, data[pos:data.index(b"\xff\xd9", pos) + 2], apps


def png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    pos, out = 8, []
    while pos + 8 <= len(data):
        length = int.from_bytes(data[pos:pos + 4], "big")
        out.append((data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]))
        pos += 12 + length
        if out[-1][0] == b"IEND":
            break
    return out


def webp_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    pos, out = 12, []
    while pos + 8 <= len(data):
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        out.append((data[pos:pos + 4], data[pos + 8:pos + 8 + size]))
        pos += 8 + size + (size & 1)
    return out


def derived(path) -> tuple[bytes, bytes]:
    """(thumbnail, preview) bytes made from a copy of path in a folder of its own."""
    folder = Path(tempfile.mkdtemp(dir=_tmp))
    copy = folder / f"p{Path(path).suffix}"
    shutil.copy(path, copy)
    thumb, preview = files.generate_thumbnail(str(copy)), files.generate_preview(str(copy))
    return (Path(thumb).read_bytes() if thumb else b""), (Path(preview).read_bytes() if preview else b"")


def cleaned_copy(name: str, data: bytes, **kw) -> tuple[Path, Path]:
    """(the original, a cleaned copy of it: strip_metadata's result)."""
    original = put(name, data)
    folder = Path(tempfile.mkdtemp(dir=_tmp))
    work = folder / name
    work.write_bytes(data)
    return original, photo_metadata.strip_metadata(work, **kw)


@contextlib.contextmanager
def captured_logs():
    records: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Grab(level=logging.DEBUG)
    log = logging.getLogger("app.storage.photo_metadata")
    old = log.level
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        log.removeHandler(handler)
        log.setLevel(old)


# ------------------------------------------------------------- 1. each format


def _same_picture(name: str, original: Path, cleaned: Path) -> None:
    before, after = facts(original), facts(cleaned)
    check(after["pixels"] == before["pixels"] and after["mode"] == before["mode"] and after["size"] == before["size"],
          f"{name}: the pixels are identical ({after['mode']} {after['size'][0]}x{after['size'][1]})")
    check(after["upright"] == before["upright"], f"{name}: shown the same way up (its turn kept)")
    if before["icc"]:
        check(after["icc"] == before["icc"], f"{name}: its colour profile kept")
    thumb_before, preview_before = derived(original)
    thumb_after, preview_after = derived(cleaned)
    check(preview_before and preview_after == preview_before and thumb_after == thumb_before,
          f"{name}: the thumbnail and the preview (the AI's input at intake) byte for byte the same")


def _clean_and_dated(name: str, cleaned: Path) -> None:
    ok, why = is_clean(cleaned)
    check(ok, f"{name}: no GPS, no camera details, no XMP, none of the made-up strings left", why)
    check(taken_kept(cleaned), f"{name}: the date taken kept (photo_taken_at reads {TAKEN_TEXT})",
          files.photo_taken_at(cleaned))
    again = cleaned.read_bytes()
    check(photo_metadata.strip_metadata(cleaned) == cleaned and cleaned.read_bytes() == again,
          f"{name}: cleaning it again changes nothing")


def formats_section() -> None:
    # JPEG, baseline, with everything.
    data = jpeg_with_everything()
    need(leaks(data) and facts(data)["gps"], "the synthetic JPEG carries GPS and the made-up strings")
    original, cleaned = cleaned_copy("camera.jpg", data)
    need(cleaned.name == "camera.jpg", "JPEG: cleaned in place, same name", cleaned)
    _clean_and_dated("JPEG", cleaned)
    new = cleaned.read_bytes()
    tables_before, scans_before, _ = jpeg_parts(data)
    tables_after, scans_after, apps_after = jpeg_parts(new)
    check(scans_after == scans_before and tables_after == tables_before,
          "JPEG: frame, tables and compressed scan data byte for byte (nothing re-compressed)")
    check(facts(cleaned)["orientation"] == 6, "JPEG: the EXIF turn (6) kept, as the pixels aren't turned")
    check(apps_after.count(0xE1) == 1 and set(apps_after) <= {0xE0, 0xE1, 0xE2} and new.endswith(b"\xff\xd9"),
          "JPEG: only JFIF, one small EXIF block and the colour profile left; nothing after the picture's end",
          [hex(m) for m in apps_after])
    check(len(new) < len(data), f"JPEG: smaller ({len(data)} -> {len(new)} bytes)")
    _same_picture("JPEG", original, cleaned)
    thumb, _ = derived(original)
    pdf_image = files.generate_pdf_image(str(original))
    check(thumb and not leaks(thumb) and pdf_image and not leaks(Path(pdf_image).read_bytes()),
          "even from an old, uncleaned JPEG the thumbnail and PDF image no longer copy its comment")

    # MPO: a phone's JPEG with a second picture (depth, a second lens), each with its own EXIF.
    buf = io.BytesIO()
    picture().save(buf, "MPO", save_all=True, append_images=[picture((240, 160))], exif=full_exif().tobytes())
    data = buf.getvalue()
    need(facts(data)["format"] == "MPO" and data.count(b"SyntheticCam") == 2, "an MPO: two pictures, two EXIFs")
    original, cleaned = cleaned_copy("portrait.jpg", data)
    _clean_and_dated("MPO", cleaned)
    with Image.open(cleaned) as im:
        check(im.format == "JPEG" and getattr(im, "n_frames", 1) == 1,
              "MPO: only its main picture kept (the second, and its EXIF, gone)",
              (im.format, getattr(im, "n_frames", 1)))
    check(jpeg_parts(cleaned.read_bytes())[1] == jpeg_parts(data)[1],
          "MPO: the main picture's compressed data byte for byte")
    _same_picture("MPO", original, cleaned)

    # JPEG, progressive, metadata between scans.
    plain, with_xmp = progressive_with_xmp_between_scans()
    need(b"Leakville" in with_xmp, "the progressive JPEG carries XMP between its scans")
    original, cleaned = cleaned_copy("progressive.jpg", with_xmp)
    _clean_and_dated("progressive JPEG", cleaned)
    check(jpeg_parts(cleaned.read_bytes())[1] == jpeg_parts(plain)[1],
          "progressive JPEG: every scan byte for byte, the XMP between them gone")
    _same_picture("progressive JPEG", original, cleaned)

    # PNG.
    data = png_with_everything()
    need(facts(data)["gps"] and b"Leakville" in data, "the synthetic PNG carries GPS and the made-up strings")
    original, cleaned = cleaned_copy("shot.png", data)
    _clean_and_dated("PNG", cleaned)
    before, after = png_chunks(data), png_chunks(cleaned.read_bytes())
    check([b for t, b in after if t == b"IDAT"] == [b for t, b in before if t == b"IDAT"]
          and after[0] == before[0], "PNG: header and IDAT byte for byte (nothing re-compressed)")
    kinds = [t for t, _ in after]
    check(kinds.count(b"eXIf") == 1 and not {b"tEXt", b"zTXt", b"iTXt", b"caBX"} & set(kinds)
          and kinds.index(b"eXIf") < kinds.index(b"IDAT"),
          "PNG: one eXIf before the pixels; no text, XMP or private chunk", kinds)
    _same_picture("PNG", original, cleaned)

    data = png_with_everything(alpha=True)
    original, cleaned = cleaned_copy("alpha.png", data)
    _clean_and_dated("PNG with alpha", cleaned)
    _same_picture("PNG with alpha", original, cleaned)

    # PNG turned by XMP alone: the turn becomes EXIF's, so it shows the same.
    data = png_turned_by_xmp_only()
    need(facts(data)["orientation"] == 6, "a PNG turned only by its XMP (tiff:Orientation 6)")
    original, cleaned = cleaned_copy("xmp-turn.png", data)
    ok, why = is_clean(cleaned)
    check(ok and facts(cleaned)["orientation"] == 6 and not facts(cleaned)["sub"],
          "PNG turned by XMP: the XMP gone, its turn kept as EXIF Orientation 6 (no date: it had none)", why)
    _same_picture("PNG turned by XMP", original, cleaned)

    # WebP.
    for lossless in (False, True):
        name = "WebP lossless with alpha" if lossless else "WebP lossy"
        data = webp_with_everything(lossless)
        need(facts(data)["gps"] and b"Leakville" in data, f"the synthetic {name} carries GPS and XMP")
        original, cleaned = cleaned_copy("lossless.webp" if lossless else "lossy.webp", data)
        _clean_and_dated(name, cleaned)
        before, after = webp_chunks(data), webp_chunks(cleaned.read_bytes())
        picture_chunks = {b"VP8 ", b"VP8L", b"ALPH", b"ICCP"}
        check([c for c in after if c[0] in picture_chunks] == [c for c in before if c[0] in picture_chunks],
              f"{name}: picture (and colour profile) chunks byte for byte (nothing re-compressed)")
        kinds = [t for t, _ in after]
        flags = after[0][1][0]
        check(kinds.count(b"EXIF") == 1 and b"XMP " not in kinds and flags & 0x08 and not flags & 0x04,
              f"{name}: one EXIF chunk, no XMP, the header's flags say so", (kinds, hex(flags)))
        _same_picture(name, original, cleaned)

    # HEIC.
    if not HEIC:
        print("    skip HEIC: this Pillow can't write one")
        return
    data = heic_with_everything()
    need(b"SyntheticCam" in data and b"Leakville" in data, "the synthetic HEIC carries EXIF (GPS) and XMP")
    original, cleaned = cleaned_copy("iphone.heic", data)
    _clean_and_dated("HEIC", cleaned)
    new = cleaned.read_bytes()
    first_meta = min(data.find(b"Exif\x00\x00") - 4, data.find(XMP[:20]))
    check(len(new) == len(data) and new[:first_meta] == data[:first_meta],
          "HEIC: rewritten in place, the same length; every box and the coded picture byte for byte")
    check(facts(cleaned)["heif_orientation"] == facts(original)["heif_orientation"] == 6,
          "HEIC: its EXIF turn kept (pillow-heif reports 6, as before)")
    _same_picture("HEIC", original, cleaned)


# ------------------------------------------------------------- 2. awkward files


def awkward_section() -> None:
    whole = jpeg_with_everything()
    exif_end = whole.index(b"\xff\xdb")  # the first table: every metadata block is before it
    cut = whole[: exif_end + (len(whole) - exif_end) // 2]
    original, cleaned = cleaned_copy("cut-off.jpg", cut)
    new = cleaned.read_bytes()
    check(not leaks(new) and new.endswith(cut[-2000:]) and taken_kept(cleaned),
          "a JPEG cut off in its picture: metadata gone, the date kept, the rest as it was", leaks(new))

    inside = whole[:whole.index(b"SyntheticCam") + 4]
    _, cleaned = cleaned_copy("cut-in-exif.jpg", inside)
    check(not leaks(cleaned.read_bytes()) and b"\xff\xe1" not in cleaned.read_bytes()[2:],
          "a JPEG cut off inside its EXIF: the part-block dropped, nothing left to leak")

    plain = io.BytesIO()
    picture().save(plain, "JPEG", quality=90, exif=full_exif().tobytes())
    plain = plain.getvalue()
    at = plain.index(b"\xff\xdb")
    stray = plain[:at] + b"\x00junk\x00" + plain[at:]
    original, cleaned = cleaned_copy("stray.jpg", stray)
    ok, why = is_clean(cleaned)
    check(ok and b"junk" not in cleaned.read_bytes() and taken_kept(cleaned) and _upright_diff(cleaned, original) < 4,
          "stray bytes between segments: not kept (nothing this doesn't understand is); a clean re-encode, "
          "the date kept, upright", why)
    fake = b"\xff\xd8" + b"0" * 2048
    before = sum(v for k, v in photo_metadata.OUTCOMES.items() if k.startswith("not-cleaned:"))
    with captured_logs() as logs:
        _, left = cleaned_copy("fake.jpg", fake)
    after = sum(v for k, v in photo_metadata.OUTCOMES.items() if k.startswith("not-cleaned:"))
    check(left.read_bytes() == fake and after == before + 1
          and any("NOT removed" in m and "fake.jpg" in m for m in logs),
          "not a picture at all (a JPEG start, then nothing): left, and logged as NOT cleaned with where it is "
          "(its storage path: a random id), so a backfill can find it (the ways in refuse such a file first)", logs)

    # L1: an EXIF split over two APP1 segments (Pillow joins them): the date is kept.
    tiff = full_exif().tobytes()[6:]
    cut_at = len(tiff) - 24
    split = _after_app0(plain_jpeg_bytes(), _segment(0xE1, b"Exif\x00\x00" + tiff[:cut_at])
                        + _segment(0xE1, b"Exif\x00\x00" + tiff[cut_at:]))
    need(files.photo_taken_at(put("split.jpg", split)) is not None, "a JPEG whose EXIF is split over two segments")
    _, cleaned = cleaned_copy("split.jpg", split)
    ok, why = is_clean(cleaned)
    check(ok and taken_kept(cleaned), "EXIF split over two segments: joined as Pillow does, the date kept", why)

    # L2: an APP segment whose length is 0 or 1 (it can't be): refused, nothing of it kept.
    for length in (b"\x00\x00", b"\x00\x01"):
        bad = b"\xff\xd8\xff\xe1" + length + b"Exif\x00\x00Leakville GPSLatitude" + plain[2:]
        try:
            photo_metadata.clean_bytes(bad)
            refused = None
        except photo_metadata._CantClean as exc:
            refused = exc.args[0]
        check(refused == "jpeg-bad-length", f"an APP segment of length {int.from_bytes(length, 'big')}: "
                                            "refused as it is (re-encoded or refused, never kept)", refused)

    # M1: a HEIC motion photo's video (and its location) after the picture.
    if HEIC:
        video = _box(b"mpvd", _box(b"ftyp", b"mp42\x00\x00\x00\x00") + "©xyz+03.1415+101.6869/".encode()
                     + b" Leakville GPSLatitude")
        data = heic_with_everything() + video + b"trailer Leakville"
        original, cleaned = cleaned_copy("motion.heic", data)
        ok, why = is_clean(cleaned)
        new = cleaned.read_bytes()
        check(ok and b"xyz" not in new and len(new) < len(data) and taken_kept(cleaned),
              "a HEIC motion photo: the video box and trailer after the picture dropped, the date kept", why)
        _same_picture("HEIC motion photo", original, cleaned)

    # A TIFF under a photo's name isn't a phone photo, and Pillow decodes its
    # tags at open (review D2-third H2): refused at the ways in, never opened
    # as a TIFF; strip_metadata alone leaves it, logged as NOT removed.
    tiff = tiff_with_gps()
    for name in ("tiff-inside.jpg", "tiff-inside.png"):
        check(not is_readable_image(put(name, tiff)), f"a TIFF under a {Path(name).suffix} name: not a readable photo")
        with captured_logs() as logs:
            _, left = cleaned_copy(name, tiff)
        check(left.read_bytes() == tiff and any("unknown-format" in m for m in logs)
              and any("NOT removed" in m for m in logs) and not any("Leakville" in m for m in logs),
              "...strip_metadata alone: left as it is, logged as NOT removed, by kind and where only", logs)
    try:
        main._save_temp_photos([UploadFile(file=io.BytesIO(tiff), filename="t.jpg")], [".jpg"],
                               SimpleNamespace(id="tiff"))
        refusal = None
    except main.HTTPException as exc:
        refusal = (exc.status_code, exc.detail)
    check(refusal is not None and refusal[0] == 400 and "JPG, PNG, WebP or HEIC" in refusal[1],
          "the website refuses it: 400, 'isn't a readable photo (JPG, PNG, WebP or HEIC)'", refusal)

    if HEIC:
        def cannot(_data):
            raise photo_metadata._CantClean("heif-test-layout")

        with mock.patch.dict(photo_metadata._CLEANERS, {"heif": cannot}), captured_logs() as logs:
            original, cleaned = cleaned_copy("odd-layout.heic", heic_with_everything())
        ok, why = is_clean(cleaned)
        check(ok and cleaned.suffix == ".jpg" and not original.with_name("x").exists() and taken_kept(cleaned)
              and not (cleaned.parent / "odd-layout.heic").exists(),
              "a HEIC layout that can't be cleaned in place: a clean .jpg re-encode instead, the date kept", why)
        check(_upright_diff(cleaned, original) < 6, "...the right way up")
        check(any("heif-test-layout" in m for m in logs) and not any("odd-layout" in m for m in logs),
              "...logged by its kind only", logs)

    tiff = tiff_with_gps()
    _, left = cleaned_copy("public-tiff.jpg", tiff, reencode=False)
    check(left.read_bytes() == tiff, "reencode=False (the public bot's download): a file it can't clean is left alone")

    _, left = cleaned_copy("notes.jpg", b"not a picture at all " * 50)
    check(left.read_bytes() == b"not a picture at all " * 50, "not an image: left as it is, no exception")
    missing = _tmp / "nowhere" / "missing.jpg"
    check(photo_metadata.strip_metadata(missing) == missing, "a missing file: no exception")


def _upright_diff(stored, original) -> float:
    with Image.open(original) as o, Image.open(stored) as s:
        want = ImageOps.exif_transpose(o).convert("RGB")
        got = s.convert("RGB")
        if want.size != got.size:
            return 255.0
        small = (max(1, want.width // 10), max(1, want.height // 10))
        return sum(ImageStat.Stat(ImageChops.difference(want.resize(small), got.resize(small))).mean) / 3


# ------------------------------------------------------------- 3 and 4. every way in, and Gemini


def _samples() -> dict[str, tuple[str, bytes]]:
    """{kind: (file name, bytes)} for the formats every way in takes."""
    out = {
        "JPEG": ("IMG_0001.jpg", jpeg_with_everything()),
        "PNG": ("Screenshot.png", png_with_everything()),
        "WebP": ("photo.webp", webp_with_everything()),
    }
    if HEIC:
        out["HEIC"] = ("IMG_0002.heic", heic_with_everything())
    return out


def _gemini_input(paths: list[str]) -> list[dict]:
    """The input parts draft_report hands to Gemini for these photos
    (call_structured replaced: nothing is sent)."""
    got: dict = {}

    def capture(**kw):
        got.update(kw)
        raise RuntimeError("no AI in this test")

    with mock.patch.object(extraction, "call_structured", capture):
        try:
            extraction.draft_report("What happened", paths, actor=None)
        except RuntimeError:
            pass
    return [p for p in got.get("input_parts", []) if p.get("type") == "image"]


def _check_gemini(label: str, paths: list[str], originals: list[bytes]) -> None:
    images = _gemini_input(paths)
    need(len(images) == len(originals), f"{label}: draft_report sends {len(originals)} image(s)", len(images))
    for part, original in zip(images, originals):
        sent = base64.b64decode(part["data"])
        f = facts(sent)
        check(clean_facts(f) and not leaks(sent), f"{label}: what Gemini gets ({part['mime_type']}) has no GPS or "
                                                  "camera details", leaks(sent))
        check(f["sub"].get(DATE_ORIGINAL) == TAKEN_TEXT, f"{label}: ...and has the date taken")
        check(f["pixels"] == facts(original)["pixels"] and f["upright"] == facts(original)["upright"],
              f"{label}: ...and exactly the pixels (and turn) of the photo as sent")


def website_section() -> None:
    samples = _samples()
    with TestClient(app_client()) as client:
        sign_in(client)
        rid = client.post("/intake").json()["id"]
        for kind, (name, data) in samples.items():
            r = client.post(f"/intake/{rid}/photos", files={"file": (name, data, "application/octet-stream")},
                            data={"position": "0"})
            need(r.status_code == 200 and "photo" in r.json(), f"intake upload of a {kind}: accepted", r.text)
            row = _row(r.json()["photo"]["id"])
            ok, why = is_clean(row.path)
            check(ok, f"intake upload ({kind}): the stored photo has no GPS or other metadata", why)
            check(taken_kept(row.path) and row.taken_at_local == TAKEN,
                  f"intake upload ({kind}): the date kept, in the file and on the row", row.taken_at_local)
            check(row.size_bytes == Path(row.path).stat().st_size,
                  f"intake upload ({kind}): size_bytes is the stored size")
            check(facts(row.path)["pixels"] == facts(data)["pixels"], f"intake upload ({kind}): the same pixels")
            check(files.preview_path_for(row.path).read_bytes() == derived(put(f"ref-{name}", data))[1],
                  f"intake upload ({kind}): the AI's preview byte for byte what the photo as sent makes")


def app_client():
    return main.app


def _row(photo_id: str) -> IntakePhoto:
    db = SessionLocal()
    try:
        return db.get(IntakePhoto, photo_id)
    finally:
        db.close()


def case_form_section() -> None:
    """The case form's photos: /reports/{id}/upload-photos saves through
    _save_temp_photos, and POST /reports files them with save_photo."""
    samples = _samples()
    with TestClient(main.app) as client:
        user_id = sign_in(client)
        who = SimpleNamespace(id=user_id)
        uploads = [UploadFile(file=io.BytesIO(data), filename=name) for name, data in samples.values()]
        saved = main._save_temp_photos(uploads, [Path(n).suffix for n, _ in samples.values()], who)
        need(len(saved) == len(samples), "upload-photos: every format saved", saved)
        for kind, path in zip(samples, saved):
            ok, why = is_clean(path)
            check(ok and taken_kept(path), f"upload-photos ({kind}): the temp file is clean, "
                                           "the date kept", why)

        with mock.patch.object(main, "render_pdf", lambda *a, **k: None):
            r = client.post("/reports", json={"draft": {"description": "Rear bumper dented",
                                                         "category": ["Vehicle Collision or Damage"]},
                                              "temp_photo_paths": saved})
        need(r.status_code == 200, "POST /reports with them", r.text)
        db = SessionLocal()
        try:
            stored = db.get(Report, r.json()["id"]).photo_paths
        finally:
            db.close()
        need(len(stored) == len(samples), "POST /reports: every photo filed", stored)
        for kind, path in zip(samples, stored):
            ok, why = is_clean(path)
            check(ok and taken_kept(path), f"POST /reports ({kind}): the case's photo is clean, the date kept", why)

    for kind, (name, data) in samples.items():
        stored = files.save_photo(gen_id(), str(put(f"save-{name}", data)), 1)
        ok, why = is_clean(stored)
        check(ok and taken_kept(stored) and facts(stored)["pixels"] == facts(data)["pixels"],
              f"save_photo ({kind}; filed cases, case edits, WhatsApp, the staff bot's filing): clean, dated, "
              "same pixels", why)


# --- the bots


class _Outbox:
    def __init__(self):
        self.texts: list[str] = []


class _File:
    def __init__(self, data: bytes):
        self.data = data

    async def download_to_drive(self, path):
        Path(path).write_bytes(self.data)


class _Download:
    """A Telegram Document or PhotoSize: what its download gives."""

    def __init__(self, data: bytes, mime: str = "image/jpeg", name: str = "photo.jpg"):
        self.data, self.mime_type, self.file_name = data, mime, name
        self.file_unique_id = f"u{gen_id()}"
        self.file_size = len(data)
        self.width, self.height = 480, 320

    async def get_file(self):
        return _File(self.data)


class _Message:
    def __init__(self, outbox: _Outbox, document=None, photo=None):
        self.outbox, self.document = outbox, document
        self.photo = photo or []
        self.text = self.caption = None
        self.forward_origin = None

    async def reply_text(self, text, **_kw):
        self.outbox.texts.append(text)


def _update(tg_id: int, outbox: _Outbox, *, document=None, photo=None):
    msg = _Message(outbox, document, photo)
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=tg_id, username=f"tg{tg_id}", full_name=f"Phone {tg_id}", first_name="Phone"),
        effective_chat=SimpleNamespace(id=tg_id, type="private"),
        effective_message=msg, message=msg, callback_query=None,
    )


def _linked_user(name: str, tg_id: int, **ticks) -> str:
    init_db()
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


_MIMES = {"JPEG": "image/jpeg", "PNG": "image/png", "WebP": "image/webp", "HEIC": "image/heic"}


def staff_telegram_section() -> None:
    samples = _samples()
    staff_tg = 8801
    _linked_user("gina", staff_tg, ai_company_key_allowed=True)

    async def ai_ready(*_a, **_kw) -> bool:
        return True

    # A photo (Telegram strips a "photo"'s EXIF itself; this one has it
    # anyway), not the same picture as the JPEG file below.
    photo = progressive_with_xmp_between_scans()[1]

    async def scenario() -> list[str]:
        out = _Outbox()
        state.reset_session(str(staff_tg))
        await tg.handle_photo(_update(staff_tg, out, photo=[_Download(photo)]), None)
        for kind, (name, data) in samples.items():
            await tg.handle_document(_update(staff_tg, out, document=_Download(data, _MIMES[kind], name)), None)
        return list(state.get_session(str(staff_tg)).photo_paths)

    with mock.patch.object(tg, "_ai_ready", ai_ready), mock.patch.object(tg, "BURST", 10**6), \
            mock.patch.object(tg, "BURST_LINKED", 10**6):
        paths = asyncio.run(scenario())
    need(len(paths) == 1 + len(samples), "the staff bot kept the photo and every image file", paths)
    labels = ["photo"] + [f"image file ({k})" for k in samples]
    for label, path in zip(labels, paths):
        ok, why = is_clean(path)
        check(ok and taken_kept(path), f"staff Telegram {label}: the file it keeps is clean, the date kept", why)
    originals = [photo] + [d for _, d in samples.values()]
    _check_gemini("staff Telegram -> Gemini", paths, originals)

    kept, skipped = telegram_bridge.store_photos(gen_id(), paths)
    need(len(kept) == len(paths) and skipped == 0, "full detection (telegram_bridge.store_photos): all kept",
         (len(kept), skipped))
    for label, row in zip(labels, kept):
        ok, why = is_clean(row["path"])
        check(ok and row["taken_at_local"] == TAKEN and row["size"] == Path(row["path"]).stat().st_size,
              f"full detection, {label}: clean, the date on the row, size the stored size", why)
    raw = [put(f"bridge-{n}", d) for n, d in samples.values()]
    kept, _ = telegram_bridge.store_photos(gen_id(), [str(p) for p in raw])
    check(len(kept) == len(raw) and all(is_clean(r["path"])[0] for r in kept),
          "full detection cleans a file that came uncleaned too (each format)")
    state.reset_session(str(staff_tg))


def public_section() -> None:
    samples = {k: v for k, v in _samples().items() if k != "HEIC"}  # the public bot takes no HEIC (review H4)
    chat = 8802
    session = state.get_session(str(chat))
    session.public = PublicForm(nonce="c0ffee00", consent_at=utc_now(), step=PublicStep.PHOTOS, name="Pat",
                                role="driver", phone="+6590000001", statement="hit while parked")

    async def take() -> list:
        notes = []
        for _kind, (_name, data) in samples.items():
            notes.append(await tp._take_photo(_update(chat, _Outbox(), photo=[_Download(data)]), str(chat),
                                              str(chat), session))
        return notes

    notes = asyncio.run(take())
    need(notes == [None] * len(samples) and len(session.photo_paths) == len(samples),
         "the public bot downloads every photo", notes)
    for kind, path in zip(samples, session.photo_paths):
        ok, why = is_clean(path)
        check(ok and taken_kept(path), f"public bot download ({kind}): its temp file is clean, the date kept", why)

    raw = [put(f"public-{n}", d) for n, d in samples.values()]
    kept = public._store_photos(gen_id(), [str(p) for p in raw])
    need(len(kept) == len(raw), "public report (_store_photos): every photo kept", kept)
    for kind, row, (_, data) in zip(samples, kept, samples.values()):
        ok, why = is_clean(row["path"])
        check(ok and taken_kept(row["path"]) and facts(row["path"])["pixels"] == facts(data)["pixels"],
              f"public report ({kind}): stored clean, dated, the same pixels", why)
        check(row["size"] == Path(row["path"]).stat().st_size and row["sha256"] == _sha(data),
              f"public report ({kind}): size is the stored size, sha256 the sent bytes'")
    tp._drop(str(chat))


def _sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def whatsapp_section() -> None:
    data = jpeg_with_everything()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=data)

    real_async = httpx.AsyncClient

    class MockAsync(real_async):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            super().__init__(*args, **kwargs)

    url = ("https://api.twilio.com/2010-04-01/Accounts/AC" + "1" * 32 + "/Messages/MM" + "2" * 32
           + "/Media/ME" + "3" * 32)
    need(whatsapp._media_url(url) is not None, "a Twilio media URL")
    with mock.patch.object(whatsapp.httpx, "AsyncClient", MockAsync):
        path = asyncio.run(whatsapp._download_media("whatsapp:+6512345678", url, 0))
    ok, why = is_clean(path)
    check(ok and taken_kept(path) and facts(path)["pixels"] == facts(data)["pixels"],
          "WhatsApp download: the file kept (and sent to Gemini) is clean, dated, the same pixels", why)


# ------------------------------------------------------------- 5. the switch on


def switch_on_section() -> None:
    samples = _samples()
    with compress("on"):
        with TestClient(main.app) as client:
            sign_in(client)
            rid = client.post("/intake").json()["id"]
            for kind, (name, data) in samples.items():
                r = client.post(f"/intake/{rid}/photos", files={"file": (name, data, "application/octet-stream")})
                need(r.status_code == 200 and "photo" in r.json(), f"switch on, intake upload of a {kind}", r.text)
                path = _row(r.json()["photo"]["id"]).path
                ok, why = is_clean(path)
                check(ok and taken_kept(path), f"switch on, intake upload ({kind}): clean, the date kept", why)
        for kind, (name, data) in samples.items():
            stored = files.save_photo(gen_id(), str(put(f"on-{name}", data)), 1)
            ok, why = is_clean(stored)
            check(ok and taken_kept(stored), f"switch on, save_photo ({kind}): clean, the date kept", why)


# ------------------------------------------------------------- 7. hostile files


def _bounded(label: str, data: bytes, *, refused: bool, seconds: float = 3.0) -> None:
    """clean_bytes on a crafted file: under `seconds`, and its memory peak
    (tracemalloc, a second run) under 3 times the file plus 16 MB."""
    t0 = time.perf_counter()
    try:
        photo_metadata.clean_bytes(data)
        why = None
    except photo_metadata._CantClean as exc:
        why = exc.args[0]
    took = time.perf_counter() - t0
    tracemalloc.start()
    try:
        photo_metadata.clean_bytes(data)
    except photo_metadata._CantClean:
        pass
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    limit = 3 * len(data) + 16 * 2**20
    check(took < seconds and peak < limit and (why is not None) == refused,
          f"{label} ({len(data):,} bytes): {took:.2f}s, peak {peak / 2**20:.1f} MB (limit {limit / 2**20:.0f} MB), "
          + (f"refused as it is ({why})" if why else "cleaned"), (took, peak, why))


def hostile_section() -> None:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = photo_metadata._png_chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0]))
    iend = photo_metadata._png_chunk(b"IEND", b"")
    plain = plain_jpeg_bytes()
    sos = plain.index(b"\xff\xda")
    head = plain[:sos + 2 + int.from_bytes(plain[sos + 2:sos + 4], "big")]
    vp8x = b"VP8X" + (10).to_bytes(4, "little") + bytes(10)
    anim_spam = vp8x + b"ANIM\x00\x00\x00\x00" * 500_000
    iloc_bomb = heif_iloc_bomb()
    check(len(iloc_bomb) < 700, f"the review's iloc file is tiny ({len(iloc_bomb)} bytes)")
    for label, data, refused in (
        ("HEIF iloc of zero-width fields, 65,535 extents an item (H1)", iloc_bomb, True),
        ("HEIF XMP item of 60 extents each the whole file (H1)", heif_overlapping_extents(), True),
        ("PNG of 300 zTXt chunks each inflating to 1 MB (H2)", png_text_bomb(), False),
        ("JPEG of 2,000,000 tiny markers (H3)", b"\xff\xd8" + b"\xff\x01" * 2_000_000, True),
        ("JPEG of 1,000,000 empty tables (H3)", b"\xff\xd8" + b"\xff\xc4\x00\x02" * 1_000_000, True),
        ("JPEG whose scan is 2,000,000 stuffed bytes", head + b"\xff\x00" * 2_000_000 + b"\xff\xd9", False),
        ("WebP of 500,000 empty ANIM chunks (H3)",
         b"RIFF" + (len(anim_spam) + 4).to_bytes(4, "little") + b"WEBP" + anim_spam, True),
        ("PNG of 300,000 empty tRNS chunks (H3)",
         sig + ihdr + photo_metadata._png_chunk(b"tRNS", b"") * 300_000 + iend, True),
        ("JPEG APP1 of length 0 (L2)", b"\xff\xd8\xff\xe1\x00\x00Exif\x00\x00Leakville" + plain[2:], True),
    ):
        _bounded(label, data, refused=refused)
    cleaned = photo_metadata.clean_bytes(png_text_bomb(30))
    check(b"zTXt" not in cleaned and b"eXIf" not in cleaned, "...the text bomb's chunks are all gone from the PNG")

    # The ways in that used to clean before any check now ask Pillow first.
    who = SimpleNamespace(id="hostile")
    tiny_markers = b"\xff\xd8" + b"\xff\x01" * 50_000
    for name, data in (("x.heic", iloc_bomb), ("x.png", png_text_bomb()), ("x.jpg", tiny_markers)):
        t0 = time.perf_counter()
        try:
            main._save_temp_photos([UploadFile(file=io.BytesIO(data), filename=name)], [Path(name).suffix], who)
            status = 200
        except main.HTTPException as exc:
            status = exc.status_code
        left = [p for p in files.tmp_dir().iterdir() if p.name.startswith("uhostile-")]
        check(status == 400 and not left and time.perf_counter() - t0 < 5,
              f"upload-photos, a crafted {name}: 400 'isn't a readable photo', nothing kept, fast",
              (status, left))

    staff_tg = 8803
    _linked_user("hana", staff_tg, ai_company_key_allowed=True)

    async def ai_ready(*_a, **_kw) -> bool:
        return True

    async def scenario() -> tuple[list[str], list[str]]:
        out = _Outbox()
        state.reset_session(str(staff_tg))
        await tg.handle_document(_update(staff_tg, out, document=_Download(iloc_bomb, "image/heic", "x.heic")), None)
        await tg.handle_photo(_update(staff_tg, out, photo=[_Download(b"\xff\xd8not a photo")]), None)
        return out.texts, list(state.get_session(str(staff_tg)).photo_paths)

    with mock.patch.object(tg, "_ai_ready", ai_ready), mock.patch.object(tg, "BURST", 10**6), \
            mock.patch.object(tg, "BURST_LINKED", 10**6):
        texts, paths = asyncio.run(scenario())
    check(texts.count(tg.NOT_A_PHOTO) == 2 and paths == [],
          "the staff bot: a crafted image file and a non-picture 'photo' are refused with the words, not kept",
          (texts, paths))
    state.reset_session(str(staff_tg))

    def junk(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=iloc_bomb)

    real_async = httpx.AsyncClient

    class MockAsync(real_async):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(junk)
            super().__init__(*args, **kwargs)

    url = ("https://api.twilio.com/2010-04-01/Accounts/AC" + "1" * 32 + "/Messages/MM" + "2" * 32
           + "/Media/ME" + "4" * 32)
    with mock.patch.object(whatsapp.httpx, "AsyncClient", MockAsync):
        try:
            asyncio.run(whatsapp._download_media("whatsapp:+6512345679", url, 0))
            refused = False
        except ValueError:
            refused = True
    check(refused and not list(files.tmp_dir().glob("whatsapp_+6512345679_*")),
          "WhatsApp: a download that isn't a picture is refused and removed")


# ------------------------------------------------------------- 8. EXIF bombs, HEIF layouts, busy


def exif_bomb(size: int, *, in_orientation: bool = False) -> bytes:
    """EXIF (Exif header first) of about `size` bytes, one tag holding it all
    (review D2-fixes H1): a RATIONAL ExposureTime in the Exif IFD (decoded
    by any date read), or a SHORT Orientation in IFD0 (decoded by any turn)."""
    n = size // 8
    if in_orientation:
        ifd0 = (1).to_bytes(2, "little") + (0x0112).to_bytes(2, "little") + (3).to_bytes(2, "little")
        ifd0 += (n * 4).to_bytes(4, "little") + (26).to_bytes(4, "little") + bytes(4)
        return b"Exif\x00\x00II*\x00" + (8).to_bytes(4, "little") + ifd0 + b"\x06\x00" * (n * 4)
    ifd0 = (1).to_bytes(2, "little") + (0x8769).to_bytes(2, "little") + (4).to_bytes(2, "little")
    ifd0 += (1).to_bytes(4, "little") + (26).to_bytes(4, "little") + bytes(4)
    sub = (1).to_bytes(2, "little") + (0x829A).to_bytes(2, "little") + (5).to_bytes(2, "little")
    sub += n.to_bytes(4, "little") + (44).to_bytes(4, "little") + bytes(4)
    return b"Exif\x00\x00II*\x00" + (8).to_bytes(4, "little") + ifd0 + sub + (b"\x01\x00\x00\x00" * 2) * n


def _app1s(exif: bytes) -> bytes:
    """exif as consecutive APP1 "Exif" segments (Pillow joins them)."""
    tiff, step, out = exif[6:], 65000, b""
    for at in range(0, len(tiff), step):
        out += _segment(0xE1, b"Exif\x00\x00" + tiff[at:at + step])
    return out


def _heif_items_file(exifs: list[bytes], xmp: bytes | None = None, extra: list[tuple[int, bytes, int]] = ()) -> bytes:
    """A HEIF skeleton whose mdat holds the given Exif items (a zero offset, then the TIFF), an XMP
    item, and `extra` (item type, data, data reference) items; iloc v1 with 4-byte offsets and lengths."""
    payloads = [(b"Exif", b"\x00\x00\x00\x00" + e[6:], 0) for e in exifs]
    if xmp is not None:
        payloads.append((b"mime", xmp, 0))
    payloads += list(extra)

    def build(mdat_at: int) -> bytes:
        entries, items, at = [], b"", mdat_at + 8
        for i, (kind, data, ref) in enumerate(payloads, start=1):
            entries.append(_infe(i, kind, b"application/rdf+xml" if kind == b"mime" else b""))
            items += i.to_bytes(2, "big") + b"\x00\x00" + ref.to_bytes(2, "big") + (1).to_bytes(2, "big")
            items += at.to_bytes(4, "big") + len(data).to_bytes(4, "big")
            at += len(data)
        iloc = _full(b"iloc", 1, b"\x44\x00" + len(payloads).to_bytes(2, "big") + items)
        return _heif(entries, iloc, b"".join(d for _k, d, _r in payloads))

    skeleton = build(0)
    return build(len(skeleton) - 8 - sum(len(d) for _k, d, _r in payloads))


def bombs_section() -> None:
    size = 8 * 2**20
    bomb, turn_bomb = exif_bomb(size), exif_bomb(size, in_orientation=True)
    plain = plain_jpeg_bytes()
    eoi = plain.rindex(b"\xff\xd9")
    chunk = photo_metadata._png_chunk
    png_bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + bytes([8, 2, 0, 0, 0]))
                + chunk(b"IDAT", zlib.compress(b"\x00" * 4)) + chunk(b"eXIf", bomb[6:]) + chunk(b"IEND", b""))
    webp = io.BytesIO()
    picture((64, 48)).save(webp, "WEBP", exif=bomb)
    for label, data in (
        ("JPEG, an 8 MB EXIF tag after the first scan", plain[:eoi] + _app1s(bomb) + plain[eoi:]),
        ("JPEG, an 8 MB EXIF tag before the scan", _after_app0(plain, _app1s(bomb))),
        ("JPEG, an 8 MB Orientation tag", _after_app0(plain, _app1s(turn_bomb))),
        ("PNG, an 8 MB eXIf after IDAT", png_bomb),
        ("WebP, an 8 MB EXIF chunk", webp.getvalue()),
        ("HEIC, an 8 MB EXIF in an item that isn't the first", _heif_items_file([full_exif().tobytes(), bomb])),
        ("JPEG, 9,000 EXIF segments of 1 KB after the scan (D2-fixes L5)",
         plain[:eoi] + _segment(0xE1, b"Exif\x00\x00" + b"\x00" * 1024) * 9000 + plain[eoi:]),
    ):
        _bounded(f"{label} (D2-fixes H1)", data, refused=False)

    # What Pillow itself reads before the clean, capped too: the date (photo_taken_at) and the turn (thumbnail).
    path = put("bomb-before-scan.jpg", _after_app0(plain, _app1s(bomb)))
    t0 = time.perf_counter()
    files.photo_taken_at(path)
    thumb = files.generate_thumbnail(str(path))
    took = time.perf_counter() - t0
    check(took < 3 and thumb, f"photo_taken_at and the thumbnail of a JPEG with an 8 MB EXIF tag: {took:.2f}s")
    path = put("bomb-turn.jpg", _after_app0(plain_jpeg_bytes(), _app1s(turn_bomb)))
    t0 = time.perf_counter()
    preview = files.generate_preview(str(path))
    took = time.perf_counter() - t0
    check(took < 3 and preview, f"the preview of a JPEG with an 8 MB Orientation tag: {took:.2f}s")

    # M2: many EXIF items and a big XMP: the XMP searched once.
    small = full_exif().tobytes()
    big_xmp = b"<x:xmpmeta>" + b" " * (8 * 2**20) + b'tiff:Orientation="6"</x:xmpmeta>'
    _bounded("HEIC, 60 EXIF items and an 8 MB XMP (D2-fixes M2)", _heif_items_file([small] * 60, big_xmp),
             refused=False)
    _bounded("HEIC, 900 EXIF items and an 8 MB XMP (D2-fixes M2)", _heif_items_file([small] * 900, big_xmp),
             refused=True)

    # M1: a picture's data outside mdat, or behind a data reference, is never zeroed.
    picture_data = b"PICTURE-DATA-" * 100
    data = _heif_items_file([small], extra=[(b"hvc1", picture_data, 1)])
    cleaned = bytes(photo_metadata.clean_bytes(data))
    at = data.index(picture_data)
    check(cleaned[at:at + len(picture_data)] == picture_data and b"SyntheticCam" not in cleaned,
          "HEIC: an item's data behind a data reference (dref 1, 'this file') is kept byte for byte; the EXIF cleaned")
    if HEIC:
        whole = heic_with_everything()
        mdat = whole.index(b"mdat") - 4
        for kind in (b"free", b"uuid"):
            moved = whole[:mdat + 4] + kind + whole[mdat + 8:]
            try:
                photo_metadata.clean_bytes(moved)
                why = None
            except photo_metadata._CantClean as exc:
                why = exc.args[0]
            original, stored = cleaned_copy(f"in-{kind.decode()}.heic", moved)
            ok, detail = is_clean(stored) if stored.suffix == ".jpg" else (stored.read_bytes() == moved, "left")
            check(why == "heif-data-outside-mdat" and ok,
                  f"HEIC with its picture in a top-level '{kind.decode()}' box: not zeroed; re-encoded clean "
                  "(or left whole if it can't be decoded)", (why, stored.name, detail))

    # The busy bound on a website upload: a 503, nothing kept, never a dirty photo.
    who = SimpleNamespace(id="busy")
    held = [photo_metadata._CLEAN_SLOTS.acquire(timeout=5) for _ in range(photo_metadata.CLEAN_CONCURRENCY)]
    try:
        with mock.patch.object(main, "REQUEST_WAIT_SECONDS", 0.2):
            try:
                main._save_temp_photos([UploadFile(file=io.BytesIO(jpeg_with_everything()), filename="b.jpg")],
                                       [".jpg"], who)
                status = 200
            except main.HTTPException as exc:
                status = exc.status_code
    finally:
        for got in held:
            if got:
                photo_metadata._CLEAN_SLOTS.release()
    left = [p for p in files.tmp_dir().iterdir() if p.name.startswith("ubusy-")]
    check(status == 503 and not left, "a website upload with every clean slot busy past its bound: 503, nothing kept",
          (status, left))


# ------------------------------------------------------------- 9. Pillow's own reads at open


def dpi_bomb(size: int) -> bytes:
    """EXIF whose IFD0 XResolution holds `size` bytes of RATIONALs, with a
    ResolutionUnit: what Pillow reads at every JPEG open (review D2-third H1)."""
    n = size // 8
    ifd = (2).to_bytes(2, "little")
    ifd += (0x011A).to_bytes(2, "little") + (5).to_bytes(2, "little")
    ifd += n.to_bytes(4, "little") + (38).to_bytes(4, "little")
    ifd += (0x0128).to_bytes(2, "little") + (3).to_bytes(2, "little") + (1).to_bytes(4, "little") + b"\x02\x00\x00\x00"
    ifd += bytes(4)
    return b"Exif\x00\x00II*\x00" + (8).to_bytes(4, "little") + ifd + b"\x48\x00\x00\x00\x01\x00\x00\x00" * n


def tiff_dpi_bomb(size: int) -> bytes:
    """A real 64x48 grey TIFF whose XResolution holds `size` bytes (review D2-third H2)."""
    n, w, h = size // 8, 64, 48
    y_at, x_at = 8 + 2 + 12 * 12 + 4, 8 + 2 + 12 * 12 + 4 + 8
    strip_at = x_at + 8 * n
    entries = [(256, 3, 1, w), (257, 3, 1, h), (258, 3, 1, 8), (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 1, strip_at),
               (277, 3, 1, 1), (278, 3, 1, h), (279, 4, 1, w * h), (282, 5, n, x_at), (283, 5, 1, y_at), (296, 3, 1, 2)]
    ifd = len(entries).to_bytes(2, "little") + b"".join(
        tag.to_bytes(2, "little") + kind.to_bytes(2, "little")
        + count.to_bytes(4, "little") + value.to_bytes(4, "little")
        for tag, kind, count, value in entries) + bytes(4)
    rational = b"\x48\x00\x00\x00\x01\x00\x00\x00"
    return b"II*\x00" + (8).to_bytes(4, "little") + ifd + rational + rational * n + bytes(w * h)


def _bounded_call(label: str, make, fn, *, size: int, seconds: float) -> None:
    """fn(make()) under `seconds` (one run) and a memory peak under 3 times
    `size` plus 16 MB (tracemalloc, a second run on a fresh file)."""
    t0 = time.perf_counter()
    fn(make())
    took = time.perf_counter() - t0
    target = make()
    tracemalloc.start()
    try:
        fn(target)
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    limit = 3 * size + 16 * 2**20
    check(took < seconds and peak < limit,
          f"{label} ({size:,} bytes): {took:.2f}s (limit {seconds:g}s), peak {peak / 2**20:.1f} MB "
          f"(limit {limit / 2**20:.0f} MB)", (took, peak))


def _fresh(name: str, data: bytes):
    def make() -> Path:
        path = Path(tempfile.mkdtemp(dir=_tmp)) / name
        path.write_bytes(data)
        return path
    return make


def opening_section() -> None:
    size = 8 * 2**20
    # A: a JPEG whose XResolution is 8 MB, through every open an upload makes.
    a = _after_app0(plain_jpeg_bytes(), _app1s(dpi_bomb(size)))
    make_a = _fresh("dpi.jpg", a)
    for label, fn in (("photo_bomb", files.photo_bomb), ("is_readable_image", is_readable_image),
                      ("photo_taken_at", files.photo_taken_at), ("shrink_oversized", files.shrink_oversized),
                      ("strip_metadata", photo_metadata.strip_metadata)):
        _bounded_call(f"JPEG with an 8 MB XResolution, {label} (D2-third H1)", make_a, fn, size=len(a), seconds=5)

    def website(path: Path) -> None:
        main._save_temp_photos([UploadFile(file=io.BytesIO(path.read_bytes()), filename="dpi.jpg")], [".jpg"],
                               SimpleNamespace(id="dpi"))

    # The upload itself is held twice here (the request body, the file).
    _bounded_call("...the whole website upload (_save_temp_photos)", make_a, website, size=2 * len(a), seconds=10)

    # E: a TIFF under a .jpg name: refused, never opened as a TIFF.
    e = tiff_dpi_bomb(size)
    make_e = _fresh("tiff.jpg", e)
    _bounded_call("TIFF with an 8 MB XResolution under a .jpg name, is_readable_image (D2-third H2)", make_e,
                  is_readable_image, size=len(e), seconds=2)

    def refused(path: Path) -> None:
        try:
            main._save_temp_photos([UploadFile(file=io.BytesIO(path.read_bytes()), filename="t.jpg")], [".jpg"],
                                   SimpleNamespace(id="tiffdpi"))
        except main.HTTPException as exc:
            assert exc.status_code == 400
            return
        raise AssertionError("accepted")

    _bounded_call("...the website refuses it (400)", make_e, refused, size=len(e), seconds=3)

    # B: a small PNG with 100,001 chunks (the cleaner gives up: a re-encode)
    # and an 8 MB eXIf after its pixels.
    chunk = photo_metadata._png_chunk
    ihdr = chunk(b"IHDR", (64).to_bytes(4, "big") + (48).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0]))
    idat = chunk(b"IDAT", zlib.compress(b"\x00" * (65 * 48)))
    b = (b"\x89PNG\r\n\x1a\n" + ihdr + idat + chunk(b"prVt", b"") * 100_001 + chunk(b"eXIf", exif_bomb(size)[6:])
         + chunk(b"IEND", b""))
    check(_cant(b) == "png-too-many-chunks",
          "a PNG of 100,001 chunks: the cleaner gives up (png-too-many-chunks), so it is re-encoded")
    _bounded_call("PNG of 100,001 chunks + an 8 MB eXIf after IDAT, strip_metadata's re-encode (D2-third H3)",
                  _fresh("chunks.png", b), photo_metadata.strip_metadata, size=len(b), seconds=15)
    out = photo_metadata.strip_metadata(_fresh("chunks.png", b)())
    check(out.suffix == ".jpg" and is_clean(out)[0], "...and it is stored as a clean JPEG", out)

    # C: a 61 MP PNG with the same eXIf after its pixels, made smaller.
    big = io.BytesIO()
    Image.new("L", (7810, 7811), 90).save(big, "PNG")
    data = big.getvalue()
    iend = data.rindex(b"IEND") - 4
    c = data[:iend] + chunk(b"eXIf", exif_bomb(size)[6:]) + data[iend:]
    check(not files.photo_bomb(_fresh("big.png", c)()), "a 61 MP PNG with an 8 MB eXIf after IDAT: not a bomb")
    _bounded_call("...shrink_oversized makes it smaller (D2-third H3)", _fresh("big.png", c), files.shrink_oversized,
                  size=len(c), seconds=20)


def _cant(data: bytes) -> str | None:
    try:
        photo_metadata.clean_bytes(data)
        return None
    except photo_metadata._CantClean as exc:
        return exc.args[0]


# ------------------------------------------------------------- 10. what Pillow walks at open


def _website_refuses(name: str):
    def run(path: Path) -> None:
        try:
            main._save_temp_photos([UploadFile(file=io.BytesIO(path.read_bytes()), filename=name)],
                                   [Path(name).suffix], SimpleNamespace(id="walk"))
        except main.HTTPException as exc:
            assert exc.status_code == 400, exc.status_code
            return
        raise AssertionError("accepted")
    return run


def structure_section() -> None:
    from PIL import JpegImagePlugin

    check(getattr(JpegImagePlugin.JpegImageFile._read_dpi_from_exif, "_capped", False),
          "Pillow's JPEG dpi read at open is wrapped (capped) in this process (D2-fourth L1)")

    size = 8 * 2**20
    plain = plain_jpeg_bytes()
    chunk = photo_metadata._png_chunk
    ihdr = chunk(b"IHDR", (64).to_bytes(4, "big") + (48).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0]))
    idat = chunk(b"IDAT", zlib.compress(b"\x00" * (65 * 48)))
    hostile = {
        "J2: a JPEG with 8 MB of FF fill after its start": ("fill.jpg", b"\xff\xd8" + b"\xff" * size + plain[2:]),
        "J3: a JPEG of 2M empty APP0 segments": (
            "app0.jpg", b"\xff\xd8" + b"\xff\xe0\x00\x02" * (size // 4) + plain[2:]),
        "P1: a PNG of 700k empty chunks before its pixels": (
            "chunks.png",
            b"\x89PNG\r\n\x1a\n" + ihdr + chunk(b"prVt", b"") * (size // 12) + idat + chunk(b"IEND", b"")),
    }
    for label, (name, data) in hostile.items():
        check(not files.structure_ok(put(name, data)), f"{label}: refused by the bounded walk")
        make = _fresh(name, data)
        _bounded_call(f"{label}, photo_bomb (D2-fourth H1)", make, files.photo_bomb, size=len(data), seconds=2)
        _bounded_call(f"{label}, is_readable_image", make, is_readable_image, size=len(data), seconds=2)
        _bounded_call(f"{label}, the website refuses it (400)", make, _website_refuses(name), size=2 * len(data),
                      seconds=3)

    # Ordinary photos still pass, with the odd fill byte or padding a writer leaves.
    legit = {}
    buf = io.BytesIO()
    try:
        picture().save(buf, "JPEG", quality=90, progressive=True, restart_marker_blocks=4)
        legit["progressive JPEG with restart markers"] = buf.getvalue()
    except TypeError:
        print("    skip restart markers: this Pillow can't write them")
    buf = io.BytesIO()
    picture().save(buf, "MPO", save_all=True, append_images=[picture((240, 160))])
    legit["MPO (two pictures)"] = buf.getvalue()
    legit["Ultra HDR-like JPEG (MPF index, XMP, a picture and video after the end)"] = jpeg_with_everything()
    buf = io.BytesIO()
    Image.effect_noise((300, 200), 40).convert("CMYK").save(buf, "JPEG", quality=90)
    legit["CMYK JPEG"] = buf.getvalue()
    at = plain.index(b"\xff\xdb")
    legit["JPEG with 1 KB of fill and 100 zero bytes of padding between segments"] = (
        plain[:at] + b"\x00" * 100 + b"\xff" * 1024 + plain[at:])
    buf = io.BytesIO()
    Image.linear_gradient("L").resize((300, 200)).convert("I;16").save(buf, "PNG")
    legit["16-bit PNG"] = buf.getvalue()
    buf = io.BytesIO()
    picture((120, 80)).save(buf, "PNG", save_all=True, append_images=[picture((120, 80)).rotate(180)])
    legit["animated PNG (APNG)"] = buf.getvalue()
    info = PngImagePlugin.PngInfo()
    for i in range(900):
        info.add_text(f"k{i}", "v")
    buf = io.BytesIO()
    picture((64, 48)).save(buf, "PNG", pnginfo=info)
    legit["PNG with 900 text chunks before its pixels"] = buf.getvalue()
    for label, data in legit.items():
        path = put("legit" + (".png" if data[:4] == b"\x89PNG" else ".jpg"), data)
        check(files.structure_ok(path) and is_readable_image(path) and not files.photo_bomb(path),
              f"{label}: still accepted")

    # M1: no open slot in time: busy (503), not "not a photo".
    held = [files._OPEN_SLOTS.acquire(timeout=5) for _ in range(files.PHOTO_OPEN_CONCURRENCY)]
    try:
        with mock.patch.object(files, "PHOTO_OPEN_WAIT_SECONDS", 0.2):
            try:
                is_readable_image(put("busy.jpg", plain))
                busy = None
            except files.PhotoNotStored as exc:
                busy = exc.status
            try:
                main._save_temp_photos([UploadFile(file=io.BytesIO(plain), filename="b.jpg")], [".jpg"],
                                       SimpleNamespace(id="openbusy"))
                status = 200
            except main.HTTPException as exc:
                status = exc.status_code
    finally:
        for got in held:
            if got:
                files._OPEN_SLOTS.release()
    left = [q for q in files.tmp_dir().iterdir() if q.name.startswith("uopenbusy-")]
    check(busy == 503 and status == 503 and not left,
          "every open slot busy past its bound (D2-fourth M1): is_readable_image says busy (503, not "
          "'not a photo'); the website answers 503 and keeps nothing", (busy, status, left))


# ------------------------------------------------------------- 6. old photos


def old_photos_section() -> None:
    folder = files.incident_dir(gen_id()) / "photos"
    old = folder / "photo_01.jpg"
    data = jpeg_with_everything()
    old.write_bytes(data)
    with TestClient(main.app):
        pass  # the api's start-up
    files.to_preview_url(str(old))
    files.generate_thumbnail(str(old))
    check(old.read_bytes() == data and files.preview_path_for(str(old)).exists(),
          "an old photo already stored: left byte for byte (starting the api, making its preview and thumbnail)")


def app0_and_uri_section() -> None:
    """Review D2-fixes L6: an APP0 that isn't JFIF or JFXX could carry text
    (a place, a name) and was kept; so was a HEIF "uri " item's data. Both
    made up here: no real place, person or photo."""
    plain = plain_jpeg_bytes()
    need(plain[2:4] == b"\xff\xe0" and plain[6:11] == b"JFIF\x00", "(Pillow's JPEG starts with a JFIF APP0)")
    jfif = plain[2:4 + int.from_bytes(plain[4:6], "big")]
    note = _segment(0xE0, b"NOTE\x00Made-up place: Leakville, 1 Jalan Contoh")
    jfxx = _segment(0xE0, b"JFXX\x00\x13\x01\x01\x80\x80\x80")  # a 1x1 RGB thumbnail (made up)
    short = _segment(0xE0, b"JF")  # too short to be a JFIF: not read past its own end
    data = _after_app0(plain, note + jfxx + short)
    cleaned = bytes(photo_metadata.clean_bytes(data))
    check(b"Leakville" not in cleaned and b"NOTE\x00" not in cleaned,
          "JPEG: an APP0 carrying text (not JFIF) is removed")
    check(cleaned[2:2 + len(jfif)] == jfif, "...the JFIF APP0 is kept byte for byte, still first")
    check(jfxx in cleaned, "...a JFXX APP0 (JFIF's thumbnail extension) is kept byte for byte")
    check(short not in cleaned, "...an APP0 too short to say JFIF is removed")
    with Image.open(io.BytesIO(plain)) as a, Image.open(io.BytesIO(cleaned)) as b:
        same = a.size == b.size and a.tobytes() == b.tobytes()
    check(same, "...the pixels are the same")
    check(cleaned.replace(jfxx, b"", 1) == plain, "...and nothing else changed: the rest is Pillow's file as it was")

    picture_data = b"MADE-UP-PICTURE-DATA-" * 50
    uri_data = b"Made-up location: Leakville 1.2345 N 103.4567 E " * 4
    data = _heif_items_file([], extra=[(b"hvc1", picture_data, 0), (b"uri ", uri_data, 0)])
    cleaned = bytes(photo_metadata.clean_bytes(data))
    at = data.index(uri_data)
    check(b"Leakville" not in cleaned and cleaned[at:at + len(uri_data)] == bytes(len(uri_data)),
          "HEIF: a 'uri ' item's data is zeroed")
    pic = data.index(picture_data)
    check(cleaned[pic:pic + len(picture_data)] == picture_data, "...the picture item's data is kept byte for byte")
    rest_same = cleaned[:at] == data[:at] and cleaned[at + len(uri_data):] == data[at + len(uri_data):]
    check(len(cleaned) == len(data) and rest_same, "...and nothing else changed (in place, the same size)")


def main_() -> int:
    init_db()
    for name, fn in (
        ("1. each format: no location, the date and pixels kept", formats_section),
        ("2. awkward files", awkward_section),
        ("3. the website: intake upload (each format)", website_section),
        ("3. the case form: upload-photos, POST /reports, save_photo",
         case_form_section),
        ("3. the staff Telegram bot: photo and image files, full detection; Gemini's input", staff_telegram_section),
        ("3. the public reporter bot: download and _store_photos", public_section),
        ("3. WhatsApp's download", whatsapp_section),
        ("5. the compression switch on", switch_on_section),
        ("6. old photos are not touched", old_photos_section),
        ("7. hostile files: bounded time and memory, refused at the ways in", hostile_section),
        ("8. EXIF bombs, HEIF layouts, the busy bound (review D2-fixes)", bombs_section),
        ("9. Pillow's own reads at open: dpi, TIFF, PNG eXIf after IDAT (review D2-third)", opening_section),
        ("10. what Pillow walks at open: segments, fill, chunks; the open slots (review D2-fourth)",
         structure_section),
        ("11. JPEG APP0 other than JFIF/JFXX, HEIF 'uri ' items (review D2-fixes L6)", app0_and_uri_section),
    ):
        run_section(name, fn)
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for section, label in FAILURES:
        print(f"  FAIL [{section}] {label}")
    shutil.rmtree(_tmp, ignore_errors=True)
    return 1 if FAILURES else 0


if __name__ == "__main__":
    limits.photo_uploads.reset()
    sys.exit(main_())
