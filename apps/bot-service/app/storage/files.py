import contextlib
import logging
import mmap
import os
import re
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple, Optional

from PIL import Image

from app.config import settings

logger = logging.getLogger(__name__)

# Photo sizes (review H1, 26 Nov 2026; owner, 29 Nov 2026: big photos are
# accepted and made smaller, never refused for being big). Decoding a picture
# costs width x height x 3-4 bytes whatever its file size, so every way in
# (the website's uploads, the staff Telegram bot's image files, its full
# detection, a filed case's save_photo) reads the size from the file's
# HEADER first -- nothing decoded -- and then:
#
#   - a photo over MAX_PHOTO_PIXELS (a 108/200 MP phone mode, a panorama) is
#     replaced at once by a copy of at most that many pixels, same aspect
#     ratio, a JPEG at PHOTO_STORE_QUALITY keeping only the date taken (no
#     GPS), as compress_original keeps it (shrink_oversized). That copy is
#     the stored "original" from then on: nothing over MAX_PHOTO_PIXELS is
#     ever stored, and the thumbnail and preview are made from it;
#   - only a real bomb is refused, with PHOTO_TOO_LARGE (photo_bomb): over
#     MAX_ACCEPTED_PIXELS, far beyond any camera, or over MAX_PHOTO_PIXELS
#     from a file with fewer than one byte per MAX_PIXELS_PER_BYTE pixels (a
#     600-byte file claiming 13,000 x 13,000; a real photo's file is many
#     times bigger than that).
#
# Nothing here ever decodes a photo over MAX_PHOTO_PIXELS for a thumbnail,
# preview or PDF image (too_large_to_process). HEIC follows the same rules:
# pillow-heif reads the size from the container without decoding.
MAX_PHOTO_PIXELS = 60_000_000
MAX_ACCEPTED_PIXELS = 300_000_000
MAX_PIXELS_PER_BYTE = 500
PHOTO_TOO_LARGE = (
    f"This photo is too large to process: it is over {MAX_ACCEPTED_PIXELS // 1_000_000} megapixels, "
    "or its file is far too small for the size it claims (a damaged or made-up file). "
    "Please send a smaller copy (most phones can share a photo at a reduced size)."
)
PHOTO_BUSY = "The server is busy resizing another large photo. Please send it again in a minute."
PHOTO_UNREADABLE = "This photo couldn't be read to resize it. Please send it again, or a smaller copy."
PHOTO_RESIZED = "Large photo resized to save space"
# Pillow's own guard, for the whole process: a backstop for any code that
# opens an image without asking first. Image.open warns above this many
# pixels and refuses (DecompressionBombError) above twice as many, 600 MP --
# its default was about 89 / 179 MP, which would have refused a 200 MP photo.
Image.MAX_IMAGE_PIXELS = MAX_ACCEPTED_PIXELS
# Making the smaller copy of a photo over MAX_PHOTO_PIXELS: one at a time per
# process, each waiting at most BIG_DECODE_WAIT_SECONDS for its turn (then
# PHOTO_BUSY, 503: the browser sends it again). A JPEG is decoded at a
# reduced scale (Image.draft: 1/2, 1/4 or 1/8, the least reduction that
# brings it to JPEG_DRAFT_MAX_PIXELS or under), so a 200 MP one never
# decodes at full size. HEIC, PNG and WebP have no such mode: decoded whole,
# which this one slot keeps to one at a time -- the largest accepted, 300 MP,
# is ~0.9 GB as RGB (~1.8 GB at the peak of a HEIC's decode), inside the
# api's 4 GB cap (infra/docker-compose.prod.yml).
BIG_DECODE_CONCURRENCY = 1
BIG_DECODE_WAIT_SECONDS = 90.0
JPEG_DRAFT_MAX_PIXELS = 2 * MAX_PHOTO_PIXELS
_BIG_SLOTS = threading.BoundedSemaphore(BIG_DECODE_CONCURRENCY)

# At most this many photos decoded at once in a process for a thumbnail,
# preview or PDF image (an upload, a /files request making a missing one, a
# PDF render), so a burst of uploads can't multiply the memory peak (review
# H1; compress_original has slots of its own, below). A photo that waits
# longer than PHOTO_DECODE_WAIT_SECONDS for a turn gets no copy, as when its
# decode fails: never a request held forever.
PHOTO_DECODE_CONCURRENCY = 2
PHOTO_DECODE_WAIT_SECONDS = 60.0
_DECODE_SLOTS = threading.BoundedSemaphore(PHOTO_DECODE_CONCURRENCY)

# iPhones shoot HEIC. Without this Pillow can't open it, so HEIC uploads got
# no thumbnail or preview and showed as broken images (browsers can't
# display HEIC either), and went to the AI as full-size originals.
try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover -- requirements.txt installs it
    logger.warning("pillow-heif not installed: HEIC photos can't be processed")

# What a photo is opened as, and nothing else (review D2-third H2): the ways
# in take JPEG (MPO: a phone's JPEG with a second picture), PNG, WebP and
# HEIC, and Pillow picks the format by the content, not the name -- a TIFF
# under a .jpg name had its tags decoded at open (~29 s, ~1 GB for 20 MB).
Image.init()
PHOTO_FORMATS = tuple(f for f in ("JPEG", "MPO", "PNG", "WEBP", "HEIF") if f in Image.OPEN)
NOT_A_PHOTO = "isn't a readable photo (JPG, PNG, WebP or HEIC)."
# At most this many photos as sent are opened at once in a process for
# their header checks (photo_bomb, is_readable_image, photo_taken_at): the
# 3-4 opens each upload makes never run without bound side by side.
PHOTO_OPEN_CONCURRENCY = 4
_OPEN_SLOTS = threading.BoundedSemaphore(PHOTO_OPEN_CONCURRENCY)
# ...each waiting at most this long for one (review D2-fourth M1); then
# PhotoNotStored(PHOTO_OPEN_BUSY, 503): the website answers busy, the
# browser sends it again.
PHOTO_OPEN_WAIT_SECONDS = 30.0
PHOTO_OPEN_BUSY = "The server is busy with other photos. Please send it again in a minute."

# Before Pillow opens a photo as sent (review D2-fourth H1): Pillow walks a
# JPEG's segments (skipping junk and fill a byte at a time) and a PNG's
# chunks one at a time in Python, keeping an object for each -- a 19 MB file
# of 5M empty segments cost 13 s and +670 MB per open. structure_ok walks
# the same, bounded and at C speed, and refuses (not a photo) past these.
# A phone writes a few dozen segments, a few bytes of fill, and fewer than
# 20 PNG chunks before the pixels.
MAX_HEADER_SEGMENTS = 10_000
MAX_SKIPPED_BYTES = 64 * 1024
MAX_CHUNKS_BEFORE_IDAT = 1_000
MAX_PNG_CHUNKS = 100_000
_FILL_RUN = re.compile(rb"\xff+")


def structure_ok(path) -> bool:
    """Whether what Pillow walks at open is within bounds: a JPEG's markers
    up to its first scan (at most MAX_HEADER_SEGMENTS, at most
    MAX_SKIPPED_BYTES of fill and stray bytes together), a PNG's chunk
    headers (at most MAX_CHUNKS_BEFORE_IDAT before its first IDAT,
    MAX_PNG_CHUNKS in all). Read through a memory map: only the pages it
    walks. True for anything else (WebP and HEIF: their libraries' own
    limits) and for a file it can't read (Pillow then says so). Never raises."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if head[:2] != b"\xff\xd8" and head != b"\x89PNG\r\n\x1a\n":
                return True
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                return _jpeg_header_ok(data) if head[:2] == b"\xff\xd8" else _png_chunks_ok(data)
    except (OSError, ValueError):
        return True


def _jpeg_header_ok(data) -> bool:
    n, pos, segments, skipped = len(data), 2, 0, 0
    while pos < n:
        segments += 1
        if segments > MAX_HEADER_SEGMENTS:
            return False
        if data[pos] != 0xFF:  # stray bytes: Pillow skips them one at a time
            nxt = data.find(b"\xff", pos)
            skipped += (n if nxt < 0 else nxt) - pos
            if nxt < 0 or skipped > MAX_SKIPPED_BYTES:
                return skipped <= MAX_SKIPPED_BYTES
            pos = nxt
        run = _FILL_RUN.match(data, pos).end() - pos  # the marker's 0xFF and any fill before it
        skipped += run - 1
        if skipped > MAX_SKIPPED_BYTES:
            return False
        pos += run - 1
        if pos + 1 >= n:
            return True
        marker = data[pos + 1]
        if marker in (0xDA, 0xD9):  # the first scan (Pillow reads no further at open), or the end
            return True
        if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            pos += 2  # no length (Pillow steps over these too): counted, bounded
            continue
        if pos + 4 > n:
            return True
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if length < 2:
            return False
        pos += 2 + length
    return True


def _png_chunks_ok(data) -> bool:
    n, pos, chunks, pixels_seen = len(data), 8, 0, False
    while pos + 8 <= n:
        chunks += 1
        if chunks > MAX_PNG_CHUNKS:
            return False
        ctype = data[pos + 4:pos + 8]
        if ctype == b"IDAT":
            pixels_seen = True
        elif not pixels_seen and chunks > MAX_CHUNKS_BEFORE_IDAT:
            return False
        if ctype == b"IEND":
            return True
        pos += 12 + int.from_bytes(data[pos:pos + 4], "big")
    return True


@contextlib.contextmanager
def _open_slot():
    """One of the PHOTO_OPEN_CONCURRENCY slots, while a photo as sent is
    opened; PhotoNotStored(PHOTO_OPEN_BUSY, 503) when none frees up within
    PHOTO_OPEN_WAIT_SECONDS (review D2-fourth M1)."""
    if not _OPEN_SLOTS.acquire(timeout=PHOTO_OPEN_WAIT_SECONDS):
        raise PhotoNotStored(PHOTO_OPEN_BUSY, 503)
    try:
        yield
    finally:
        _OPEN_SLOTS.release()

# Wide enough to stay sharp on a retina display at the ~54px the cases
# table and the ~110px the photo strip actually render, without carrying a
# full-resolution phone photo across the wire.
THUMBNAIL_MAX_EDGE = 400
THUMBNAIL_QUALITY = 78

# Web-optimized high-definition inspection tier (1600px WebP, ~220KB).
# Serves 1-Up HUD, 2x2 presentation matrix, and damage bounding box inspection
# with 100% forensic clarity while reducing payload & decoded VRAM by 90-95%
# compared to raw 12-48MP camera images.
PREVIEW_MAX_EDGE = 1600
PREVIEW_QUALITY = 82

# What the PDF embeds. Not the WebP preview: Chromium can only pass JPEG
# straight into a PDF and re-encodes anything else losslessly, which made a
# 65-photo report 117MB (~1.8MB per photo). JPEG at the same size is ~250KB.
PDF_IMAGE_MAX_EDGE = 1600
PDF_IMAGE_QUALITY = 80

# The stored original's JPEG quality with settings.photo_store_compress "on"
# (compress_original). Owner, 23 Nov 2026: camera originals at ~q95+ came
# out ~77% smaller at 85, same pixel size, with no visible difference.
PHOTO_STORE_QUALITY = 85
# Above this many pixels (read from the header, before anything is
# decoded) the original is stored as sent: a 108-200 MP phone photo, or a
# small file claiming huge dimensions, would take over a gigabyte to
# re-encode (review M1, 24 Nov 2026). Today's phones shoot 12-50 MP. (Since
# 29 Nov such a photo never gets here: every way in makes it smaller first,
# shrink_oversized, so this only guards a path that forgot to.)
PHOTO_COMPRESS_MAX_PIXELS = MAX_PHOTO_PIXELS
# At most this many originals decoded and re-encoded at once in a process
# (the api's thread pool, the bot's threads), so a burst of uploads can't
# multiply the memory peak. A photo that waits longer than
# PHOTO_COMPRESS_WAIT_SECONDS for a turn is stored as sent -- never a failed
# upload, never a request held forever.
PHOTO_COMPRESS_CONCURRENCY = 2
PHOTO_COMPRESS_WAIT_SECONDS = 30.0
_COMPRESS_SLOTS = threading.BoundedSemaphore(PHOTO_COMPRESS_CONCURRENCY)
_COMPRESS_SUFFIXES = (".jpg", ".jpeg")
# MPO: a phone JPEG carrying more than one picture (depth map, a second
# lens) -- Pillow names it apart. Only its main picture is kept.
_COMPRESS_FORMATS = ("JPEG", "MPO")

# When a photo was taken, from its EXIF (photo_taken_at): each date tag with
# the offset tag that belongs to it (EXIF 2.31) and the IFD it is in -- None
# the main one, else the Exif sub-IFD. The first that reads as a date wins.
_EXIF_IFD = 0x8769
_DATE_ORIGINAL, _OFFSET_ORIGINAL, _DATE_DIGITIZED = 0x9003, 0x9011, 0x9004
_TAKEN_TAGS = (
    (0x9003, 0x9011, _EXIF_IFD),  # DateTimeOriginal, OffsetTimeOriginal
    (0x9004, 0x9012, _EXIF_IFD),  # DateTimeDigitized, OffsetTimeDigitized
    (0x0132, 0x9010, None),       # DateTime, OffsetTime
)
_EXIF_DATE = re.compile(r"(\d{4})[:-](\d{2})[:-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_EXIF_OFFSET = re.compile(r"([+-])(\d{2}):(\d{2})")
# A date before this is a camera whose clock was never set.
EARLIEST_TAKEN = datetime(2000, 1, 1)


class UnsafePath(ValueError):
    """A path built from a request value that would leave its folder."""


def confined_path(base, *parts: str) -> Path:
    """base/parts..., refused (UnsafePath) unless it ends up strictly inside
    base once "." and ".." are worked out. For folders named after a value
    from a request (a case id, a chat id): case ids are made by the server
    (models.gen_id) and every route checks one against the database before
    it gets here, so this only makes that rule explicit where the path is
    built. For a plain id the result reads exactly as base / id."""
    root = os.path.normpath(os.fspath(base))
    full = os.path.normpath(os.path.join(root, *parts))
    if not full.startswith(root.rstrip(os.sep) + os.sep):
        raise UnsafePath(f"{parts!r} leaves {root}")
    return Path(full)


def incident_dir(incident_id: str) -> Path:
    """incidents/{year}/{month}/{incident_id}/ -- matches docs/proposal.md section G."""
    now = datetime.now(timezone.utc)
    month = Path(settings.storage_dir) / "incidents" / f"{now.year:04d}" / f"{now.month:02d}"
    d = confined_path(month, incident_id)
    (d / "photos").mkdir(parents=True, exist_ok=True)
    return d


def remove_incident_dirs(incident_id: str) -> None:
    """Deletes every incidents/{year}/{month}/{incident_id}/ folder. A case
    can have several: incident_dir() follows the month a file is written
    in, so a PDF rendered again in a later month starts a new folder, and
    deleting only the PDF's left the photos behind in the first."""
    root = Path(settings.storage_dir) / "incidents"
    if not incident_id or incident_id in (".", "..") or "/" in incident_id or "\\" in incident_id or not root.is_dir():
        return
    for year in root.iterdir():
        if not year.is_dir():
            continue
        for month in year.iterdir():
            folder = month / incident_id
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)


# A case's files written before its row (the Telegram bot's Confirm & save:
# photos and PDF first, so no database lock is held while Chromium renders):
# this empty file in the case's folder says so until the row is saved
# (QA-G2-6). A restart in between leaves it -- the folder's photos with no
# case row, which nothing else would ever remove -- for the clean-up
# (intake/cleanup.sweep_unfinished_saves). A folder without it is never
# that sweep's.
SAVING_MARKER = ".saving"


def linked(path: Path) -> bool:
    """Whether path is a link (a symlink, or a Windows junction): a folder
    that is one is never walked into nor deleted through (review R2-L1 of
    PR #151). Never raises: True when it can't tell."""
    try:
        return path.is_symlink() or path.is_junction()
    except OSError:
        return True


def incident_folders(incident_id: str) -> list[Path]:
    """Every incidents/{year}/{month}/{incident_id}/ folder there is (none
    for an id that isn't a plain name) -- real folders only: a year, month
    or case folder that is a link is skipped (linked)."""
    root = Path(settings.storage_dir) / "incidents"
    if not incident_id or incident_id in (".", "..") or "/" in incident_id or "\\" in incident_id or not root.is_dir():
        return []
    return [month / incident_id for year in root.iterdir() if year.is_dir() and not linked(year)
            for month in year.iterdir() if month.is_dir() and not linked(month)
            if (month / incident_id).is_dir() and not linked(month / incident_id)]


def mark_saving(incident_id: str) -> None:
    """Before a save writes the case's first file, and again once its
    photos are in: its marker (above), made or its clock restarted -- the
    sweep counts a marker's age from the last sign of life."""
    (incident_dir(incident_id) / SAVING_MARKER).touch()


def save_intact(incident_id: str, paths: list[str | None]) -> bool:
    """Right before a save writes the case's row (review M1 of PR #151):
    True when everything the row will name is still there -- the case's
    saving marker and every file in paths (photos, PDF; None skipped; as
    save_photo and report_pdf_path give them, STORAGE_DIR in them already)
    -- with the marker's clock restarted then; False when anything is gone
    (a clean-up took the save for a cut-off one): no row may name files
    that aren't there. Never raises: False when it can't tell."""
    try:
        markers = [f / SAVING_MARKER for f in incident_folders(incident_id) if (f / SAVING_MARKER).is_file()]
        if not markers:
            return False
        for name in paths:
            if name is not None and not Path(name).is_file():
                return False
        for marker in markers:
            os.utime(marker)
        return True
    except OSError as exc:
        logger.warning("The files of save %s couldn't be checked (%s)", incident_id, type(exc).__name__)
        return False


def unmark_saving(incident_id: str) -> None:
    """Once the case's row is saved: its marker gone, from every month's
    folder (remove_incident_dirs). Never raises: a marker left in a saved
    case's folder is only removed by the next sweep (its row is there)."""
    try:
        for folder in incident_folders(incident_id):
            (folder / SAVING_MARKER).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("The saving marker of %s wasn't removed (%s)", incident_id, type(exc).__name__)


def case_id_for_file(rel_path: str) -> str | None:
    """The case a /files path (relative to storage_dir) belongs to, from
    where cases keep their files: incidents/{year}/{month}/{case id}/...
    (incident_dir) and intake/{case id}/... (intake/photos.intake_dir).
    None for anything else, which /files then answers with "not found"."""
    parts = rel_path.replace("\\", "/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    if len(parts) >= 5 and parts[0] == "incidents" and parts[1].isdigit() and parts[2].isdigit():
        return parts[3]
    if len(parts) >= 3 and parts[0] == "intake":
        return parts[1]
    return None


def thumbnail_path_for(photo_path: str) -> Path:
    """Thumbnail lives beside its original as <name>_thumb.jpg.

    Derived from the path rather than stored in the database, so existing
    reports get thumbnails from a backfill without a schema change, and a
    missing thumbnail can always fall back to the original.
    """
    p = Path(photo_path)
    return p.parent / f"{p.stem}_thumb.jpg"


def preview_path_for(photo_path: str) -> Path:
    """Web-optimized preview lives beside its original as <name>_preview.webp."""
    p = Path(photo_path)
    return p.parent / f"{p.stem}_preview.webp"


def pdf_image_path_for(photo_path: str) -> Path:
    """The PDF's copy of a photo lives beside its original as <name>_pdf.jpg."""
    p = Path(photo_path)
    return p.parent / f"{p.stem}_pdf.jpg"


class _Bomb(Exception):
    """Pillow refused the header itself (a decompression bomb)."""


def _header_size(path) -> tuple[int, int] | None:
    """(width, height) its header declares -- Image.open reads only the
    header; nothing is decoded. None: not an image Pillow can open. _Bomb:
    Pillow's own limit refused it (over twice Image.MAX_IMAGE_PIXELS), or
    its warning (over MAX_IMAGE_PIXELS) was raised as an error because
    warnings were turned into errors (-W error; review L2): a bomb either
    way, never "unreadable". None too, unopened, for a file structure_ok
    refuses. PhotoNotStored (busy, 503): no open slot in time."""
    if not structure_ok(path):
        return None
    with _open_slot():
        try:
            with Image.open(path, formats=PHOTO_FORMATS) as im:
                return im.size
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise _Bomb(str(exc)) from exc
        except Exception:
            return None


def too_large_to_process(path, max_pixels: int | None = None) -> bool:
    """Whether the photo at `path` is over MAX_PHOTO_PIXELS (or max_pixels,
    a lower bar: the PDF's fallback, rendering/renderer.py), by the width
    and height its header declares: nothing decoded. What thumbnails,
    previews and PDF images ask before decoding (a stored photo is never
    over MAX_PHOTO_PIXELS: shrink_oversized). True also for a bomb Pillow
    refuses itself. False for a file Pillow can't open at all: refusing that
    is not this check's job (photos.is_readable_image, the extension
    checks). Never raises."""
    limit = MAX_PHOTO_PIXELS if max_pixels is None else max_pixels
    try:
        size = _header_size(path)
    except _Bomb:
        logger.info("%s is too large to process (over Pillow's limit)", Path(str(path)).name)
        return True
    except PhotoNotStored:  # no open slot in time: not decoded now (a thumbnail is made later)
        logger.warning("%s not checked: no free open slot", Path(str(path)).name)
        return True
    if size is None:
        return False
    if size[0] * size[1] > limit:
        logger.info("%s is over %d pixels: %dx%d", Path(str(path)).name, limit, size[0], size[1])
        return True
    return False


def photo_bomb(path) -> bool:
    """Whether a photo that has just arrived is a bomb to refuse (with
    PHOTO_TOO_LARGE) rather than a big photo to make smaller, by its header
    only: over MAX_ACCEPTED_PIXELS (far beyond any camera), refused by
    Pillow's own limit, or over MAX_PHOTO_PIXELS from a file with fewer
    than one byte per MAX_PIXELS_PER_BYTE pixels -- a real photo's file is
    many times bigger (a 200 MP phone JPEG is ~30 MB, ~7 pixels a byte).
    False for a file Pillow can't open (other checks refuse it). Raises
    only PhotoNotStored (busy, 503): no open slot in time."""
    name = Path(str(path)).name
    try:
        size = _header_size(path)
        file_bytes = os.path.getsize(path)
    except _Bomb:
        logger.info("Refused %s: over Pillow's limit", name)
        return True
    except OSError:
        return False
    if size is None:
        return False
    pixels = size[0] * size[1]
    if pixels > MAX_ACCEPTED_PIXELS:
        logger.info("Refused %s: %dx%d is over %d pixels", name, size[0], size[1], MAX_ACCEPTED_PIXELS)
        return True
    if pixels > MAX_PHOTO_PIXELS and pixels > MAX_PIXELS_PER_BYTE * max(file_bytes, 1):
        logger.info("Refused %s: %dx%d from a %d-byte file", name, size[0], size[1], file_bytes)
        return True
    return False


class PhotoNotStored(Exception):
    """A big photo that couldn't be made smaller (shrink_oversized): the
    words for the user, and the HTTP status (503 busy: try again; 400 the
    file can't be decoded)."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


def _fit(width: int, height: int, max_pixels: int) -> tuple[int, int]:
    """The largest size of the same aspect ratio within max_pixels."""
    scale = (max_pixels / (width * height)) ** 0.5
    w, h = max(1, int(width * scale)), max(1, int(height * scale))
    while w * h > max_pixels:  # rounding
        w, h = (w - 1, h) if w >= h else (w, h - 1)
    return w, h


def _draft_reduction(width: int, height: int) -> int:
    """For a JPEG: the least of 1, 2, 4, 8 that decodes it at
    JPEG_DRAFT_MAX_PIXELS or under (8 at most)."""
    for reduction in (1, 2, 4, 8):
        if (width // reduction) * (height // reduction) <= JPEG_DRAFT_MAX_PIXELS:
            return reduction
    return 8


_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# The most EXIF read here (review D2-fixes H1): Pillow decodes a tag's
# values when asked, with no limit -- one 20 MB RATIONAL tag is ~400 MB and
# 10-18 s of CPU. A camera's EXIF is a few KB (one JPEG APP1 holds 64 KB).
MAX_EXIF = 256 * 1024
_XMP_TURN = re.compile(rb'tiff:Orientation(="|>)([0-9])')

# Pillow reads a JPEG's dpi from its EXIF at every open (JpegImageFile.
# _read_dpi_from_exif), decoding the XResolution tag from ALL of it: a
# 20 MB one cost ~25 s and ~1 GB per open (review D2-third H1). Nothing
# here reads the dpi, so over MAX_EXIF it isn't read. Installed once, when
# this module is imported -- before any way in opens a photo.
from PIL import JpegImagePlugin as _JpegPlugin  # noqa: E402

_pillow_read_dpi = getattr(_JpegPlugin.JpegImageFile, "_read_dpi_from_exif", None)
if _pillow_read_dpi is None:  # review D2-fourth L1: say so, rather than run uncapped quietly
    logger.warning("Pillow has no JpegImageFile._read_dpi_from_exif: the dpi read at a JPEG's open is NOT "
                   "capped (review D2-third H1); check this Pillow version")
elif not getattr(_pillow_read_dpi, "_capped", False):
    def _read_dpi_capped(self) -> None:
        exif = self.info.get("exif")
        if exif is not None and len(exif) > MAX_EXIF:
            return
        _pillow_read_dpi(self)

    _read_dpi_capped._capped = True
    _JpegPlugin.JpegImageFile._read_dpi_from_exif = _read_dpi_capped


def capped_exif(im) -> "Image.Exif":
    """im's EXIF as Pillow's getexif reads it -- its EXIF block, else its
    XMP's tiff:Orientation -- but from at most MAX_EXIF bytes of the block.
    No EXIF block of its own (a PNG's raw profile, a TIFF's tags): Pillow's
    own getexif, whose sources its own limits bound. Never raises."""
    raw = im.info.get("exif")
    if raw is None and im.format == "PNG":
        # An eXIf after the pixels is only found by loading them; Pillow's
        # own getexif would then read it uncapped (review D2-third H3).
        try:
            im.load()
        except Exception:
            return Image.Exif()
        raw = im.info.get("exif")
    if raw is None:
        try:
            return im.getexif()
        except Exception:
            return Image.Exif()
    exif = Image.Exif()
    if isinstance(raw, (bytes, bytearray)):
        try:
            exif.load(bytes(raw[:MAX_EXIF]))
        except Exception:
            exif = Image.Exif()
    if 0x0112 not in exif:
        xmp = im.info.get("XML:com.adobe.xmp") or im.info.get("xmp")
        if isinstance(xmp, str):
            xmp = xmp.encode("utf-8", "ignore")
        match = _XMP_TURN.search(xmp) if isinstance(xmp, (bytes, bytearray)) else None
        if match:
            exif[0x0112] = int(match[2])
    return exif


def upright(im, *, in_place: bool = False):
    """ImageOps.exif_transpose, its turn read with capped_exif: the same
    pixels. A new image (a copy when nothing turns), or im turned in place
    (None). Its info is left as it was: nothing here writes it."""
    im.load()
    try:
        orientation = capped_exif(im).get(0x0112, 1)
    except Exception:
        orientation = 1
    method = _TURNS.get(orientation) if isinstance(orientation, int) else None
    if in_place:
        if method is not None:
            im.im = im.im.transpose(method)
            im._size = im.im.size
        return None
    return im.transpose(method) if method is not None else im.copy()


def shrink_oversized(path) -> Path | None:
    """A photo over MAX_PHOTO_PIXELS, just arrived (and not a photo_bomb),
    replaced by a copy of at most MAX_PHOTO_PIXELS (owner, 29 Nov 2026):
    the same aspect ratio, turned upright by its EXIF (as the thumbnail and
    preview are), a JPEG at PHOTO_STORE_QUALITY with its colour profile and
    of its EXIF only the date taken (_date_only_exif, as compress_original:
    no GPS). Written beside it and moved into place under the same name with
    .jpg (a .jpeg keeps its name), the file as sent removed. Returns the new
    path; None, the file untouched, when it isn't over MAX_PHOTO_PIXELS (or
    isn't an image Pillow can open).

    One at a time per process (BIG_DECODE_CONCURRENCY), a JPEG decoded at a
    reduced scale (_draft_reduction). PhotoNotStored, the file as sent left
    in place for the caller to delete: no turn within
    BIG_DECODE_WAIT_SECONDS (PHOTO_BUSY, 503), or it can't be decoded
    (PHOTO_UNREADABLE, 400). Blocking work: never on an event loop."""
    path = Path(path)
    try:
        size = _header_size(path)
    except _Bomb:
        raise PhotoNotStored(PHOTO_TOO_LARGE, 413)
    if size is None or size[0] * size[1] <= MAX_PHOTO_PIXELS:
        return None
    dest = path if path.suffix.lower() in _COMPRESS_SUFFIXES else path.with_suffix(".jpg")
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.shrink.tmp")
    if not _BIG_SLOTS.acquire(timeout=BIG_DECODE_WAIT_SECONDS):
        logger.warning("Couldn't resize %s: no free slot within %ss", path.name, BIG_DECODE_WAIT_SECONDS)
        raise PhotoNotStored(PHOTO_BUSY, 503)
    try:
        with Image.open(path, formats=PHOTO_FORMATS) as im:
            width, height = im.size
            exif = capped_exif(im)
            kept_exif = _date_only_exif(exif) if exif else None
            orientation = exif.get(0x0112) if exif else None
            icc_profile = im.info.get("icc_profile")
            if im.format in _COMPRESS_FORMATS:
                reduction = _draft_reduction(width, height)
                if reduction > 1:
                    im.draft(None, (width // reduction, height // reduction))
            im.load()
            out = im
            if out.mode not in ("RGB", "L", "RGBA", "LA"):
                out = out.convert("RGB")
                icc_profile = None  # it described the old colours (CMYK, say)
            if out.width * out.height > MAX_PHOTO_PIXELS:
                out = out.resize(_fit(out.width, out.height, MAX_PHOTO_PIXELS), Image.LANCZOS)
            if out.mode not in ("RGB", "L"):
                out = out.convert("RGB")
            if orientation in _TURNS:
                out = out.transpose(_TURNS[orientation])
            if out is not im:
                im.close()  # the decoded original freed before encoding the copy
            out.info = {}
            options = {"quality": PHOTO_STORE_QUALITY, "optimize": True, "progressive": True}
            if icc_profile:
                options["icc_profile"] = icc_profile
            if kept_exif:
                options["exif"] = kept_exif
            out.save(tmp, "JPEG", **options)
            del out
        os.replace(tmp, dest)
        if dest != path:
            path.unlink(missing_ok=True)
        logger.info("Resized %s (%dx%d) to at most %d pixels to save space", path.name, width, height,
                    MAX_PHOTO_PIXELS)
        return dest
    except PhotoNotStored:
        raise
    except Exception as exc:
        logger.warning("Couldn't resize %s: %s", path.name, exc)
        raise PhotoNotStored(PHOTO_UNREADABLE, 400) from exc
    finally:
        _BIG_SLOTS.release()
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class _NoDecodeSlot(RuntimeError):
    """No free decode slot within PHOTO_DECODE_WAIT_SECONDS."""


@contextlib.contextmanager
def _decode_slot():
    """One of the PHOTO_DECODE_CONCURRENCY slots, for the length of a decode.
    _NoDecodeSlot when none frees up within PHOTO_DECODE_WAIT_SECONDS."""
    if not _DECODE_SLOTS.acquire(timeout=PHOTO_DECODE_WAIT_SECONDS):
        raise _NoDecodeSlot(f"no free decode slot within {PHOTO_DECODE_WAIT_SECONDS:g}s")
    try:
        yield
    finally:
        _DECODE_SLOTS.release()


def _too_large_to_decode(photo_path: str, what: str) -> bool:
    """generate_*'s own guard: a photo over MAX_PHOTO_PIXELS is never decoded
    here, whichever way it came in (an old one, a path that didn't ask)."""
    if not too_large_to_process(photo_path):
        return False
    logger.warning("No %s for %s: over %d pixels, not decoded", what, Path(photo_path).name, MAX_PHOTO_PIXELS)
    return True


def generate_pdf_image(photo_path: str) -> str | None:
    """Writes the 1600px JPEG the PDF embeds (see PDF_IMAGE_QUALITY). Returns
    its path, or None if one couldn't be produced -- never raises, same as
    generate_preview. None too, with nothing decoded, for a photo over
    MAX_PHOTO_PIXELS, and when no decode slot frees up in time
    (PHOTO_DECODE_CONCURRENCY)."""
    try:
        from PIL import Image

        dest = pdf_image_path_for(photo_path)
        if dest.exists() and dest.stat().st_size > 0:
            return str(dest)
        if _too_large_to_decode(photo_path, "PDF image"):
            return None
        # The slot is held until the decoded original is closed (the with
        # statement closes Image.open's first).
        with _decode_slot(), Image.open(photo_path, formats=PHOTO_FORMATS) as im:
            im = upright(im)
            if im.mode != "RGB":
                im = im.convert("RGB")
            im.thumbnail((PDF_IMAGE_MAX_EDGE, PDF_IMAGE_MAX_EDGE), Image.LANCZOS)
            # comment: Pillow would copy the original's JPEG comment
            # otherwise (EXIF and XMP it writes only when passed).
            im.save(dest, "JPEG", quality=PDF_IMAGE_QUALITY, optimize=True, progressive=True, comment=b"")
        return str(dest)
    except Exception as exc:
        logger.warning("Could not generate PDF image for %s: %s", photo_path, exc)
        return None


def generate_thumbnail(photo_path: str) -> str | None:
    """Writes a downscaled JPEG beside the original. Returns its path, or
    None if one couldn't be produced.

    Never raises: a thumbnail is an optimisation, and failing to make one
    must not stop a report being filed. Callers fall back to the original
    image, which is exactly the behaviour before thumbnails existed.

    None too, with nothing decoded, for a photo over MAX_PHOTO_PIXELS, and
    when no decode slot frees up in time (PHOTO_DECODE_CONCURRENCY).
    """
    try:
        from PIL import Image

        dest = thumbnail_path_for(photo_path)
        if _too_large_to_decode(photo_path, "thumbnail"):
            return None
        with _decode_slot(), Image.open(photo_path, formats=PHOTO_FORMATS) as im:
            # Phone photos carry EXIF rotation; without this the thumbnail
            # can come out sideways relative to the original.
            im = upright(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((THUMBNAIL_MAX_EDGE, THUMBNAIL_MAX_EDGE), Image.LANCZOS)
            # comment: no copy of the original's JPEG comment (as for the PDF image).
            im.save(dest, "JPEG", quality=THUMBNAIL_QUALITY, optimize=True, progressive=True, comment=b"")
        return str(dest)
    except Exception as exc:
        logger.warning("Could not generate thumbnail for %s: %s", photo_path, exc)
        return None


def generate_preview(photo_path: str) -> str | None:
    """Writes a 1600px WebP preview beside the original. Returns its path, or
    None if one couldn't be produced.

    Reduces 15MB+ camera images into ~200KB WebP images, preventing browser tab
    OOM crashes and GPU VRAM exhaustion while retaining full forensic clarity.

    None too, with nothing decoded, for a photo over MAX_PHOTO_PIXELS, and
    when no decode slot frees up in time (PHOTO_DECODE_CONCURRENCY).
    """
    try:
        from PIL import Image

        dest = preview_path_for(photo_path)
        if dest.exists() and dest.stat().st_size > 0:
            return str(dest)
        if _too_large_to_decode(photo_path, "preview"):
            return None

        with _decode_slot(), Image.open(photo_path, formats=PHOTO_FORMATS) as im:
            im = upright(im)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.thumbnail((PREVIEW_MAX_EDGE, PREVIEW_MAX_EDGE), Image.LANCZOS)
            im.save(dest, "WEBP", quality=PREVIEW_QUALITY, method=4)
        return str(dest)
    except Exception as exc:
        logger.warning("Could not generate preview for %s: %s", photo_path, exc)
        return None


class TakenAt(NamedTuple):
    """When a photo was taken, by its EXIF (photo_taken_at).

    local: the camera's own clock as it wrote it -- naive, in whatever zone
    the phone was set to (a phone in Malaysia: UTC+8), NOT UTC. The date a
    surveyor would call the day of the photo.
    utc: the same moment in UTC (naive, like every DateTime column here),
    only when the camera wrote its offset (OffsetTimeOriginal and kin);
    None otherwise -- no zone is guessed."""
    local: datetime
    utc: Optional[datetime]


def _exif_text(value) -> str:
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    return str(value or "").strip().strip("\x00").strip()


def _exif_datetime(value) -> datetime | None:
    """"2026:11:23 14:05:09" (EXIF's form; "-" in the date tolerated), or
    None: blank, "0000:00:00 00:00:00" (unset) or not a date."""
    match = _EXIF_DATE.match(_exif_text(value))
    if not match:
        return None
    try:
        return datetime(*(int(part) for part in match.groups()))
    except ValueError:
        return None


def _exif_offset(value) -> timedelta | None:
    """"+08:00" as a timedelta, or None: absent or not an offset on Earth."""
    match = _EXIF_OFFSET.fullmatch(_exif_text(value))
    if not match:
        return None
    sign, hours, minutes = match.group(1), int(match.group(2)), int(match.group(3))
    if hours > 14 or minutes > 59:
        return None
    offset = timedelta(hours=hours, minutes=minutes)
    return -offset if sign == "-" else offset


def _sensible(when: datetime) -> bool:
    """Not before EARLIEST_TAKEN (a clock never set), at most a day ahead."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return EARLIEST_TAKEN <= when <= now + timedelta(days=1)


def _taken_from(exif) -> tuple[TakenAt, timedelta | None] | None:
    """photo_taken_at's reading of an Image.Exif, with the offset it used."""
    sub = exif.get_ifd(_EXIF_IFD)
    for date_tag, offset_tag, ifd in _TAKEN_TAGS:
        local = _exif_datetime((sub if ifd else exif).get(date_tag))
        if local is None:
            continue
        # The first date found decides: one that makes no sense means the
        # camera's clock is wrong, and the next tag (DateTime is often when
        # an editor last saved it) would not be better.
        if not _sensible(local):
            return None
        offset = _exif_offset(sub.get(offset_tag))
        return TakenAt(local=local, utc=local - offset if offset is not None else None), offset
    return None


def _exif_stamp(when: datetime) -> str:
    return when.strftime("%Y:%m:%d %H:%M:%S")


def _offset_stamp(offset: timedelta) -> str:
    minutes = int(offset.total_seconds()) // 60
    sign = "-" if minutes < 0 else "+"
    return f"{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def kept_exif(exif, orientation: int | None = None) -> bytes | None:
    """The EXIF a stored photo keeps (owner decision D7: the date taken, no
    location), as Image.Exif.tobytes writes it (b"Exif\\0\\0" first): only
    DateTimeOriginal -- the date photo_taken_at reads, wherever it found it
    -- its OffsetTimeOriginal when the camera wrote one, DateTimeDigitized
    when it makes sense, and `orientation` when it is a turn (2-8: how to
    show the pixels upright; passed only where the pixels are NOT turned,
    storage/photo_metadata). No GPS, no make/model/serial, no thumbnail,
    nothing else. None: neither a sensible date nor a turn, so no EXIF at
    all. photo_taken_at reads the same date and offset back from it. Never
    raises: EXIF it can't read gives no date."""
    tags = {}
    try:
        found = _taken_from(exif)
        if found is not None:
            taken, offset = found
            tags[_DATE_ORIGINAL] = _exif_stamp(taken.local)
            if offset is not None:
                tags[_OFFSET_ORIGINAL] = _offset_stamp(offset)
            digitized = _exif_datetime(exif.get_ifd(_EXIF_IFD).get(_DATE_DIGITIZED))
            if digitized is not None and _sensible(digitized):
                tags[_DATE_DIGITIZED] = _exif_stamp(digitized)
    except Exception:
        tags = {}
    kept = Image.Exif()
    if isinstance(orientation, int) and orientation in _TURNS:
        kept[0x0112] = orientation
    if tags:
        kept[_EXIF_IFD] = tags
    return kept.tobytes() if len(kept) else None


def _date_only_exif(exif) -> bytes | None:
    """The EXIF a compressed or resized original keeps: kept_exif with no
    orientation (its pixels are turned already)."""
    return kept_exif(exif)


def photo_taken_at(photo_path) -> TakenAt | None:
    """When the photo was taken (TakenAt), from its EXIF: DateTimeOriginal,
    else DateTimeDigitized, else DateTime -- the first that reads as a
    date, with its own offset tag when the camera wrote one. Only the date
    is read; nothing else of the EXIF (GPS included) goes anywhere.

    Read from the original as uploaded; a compressed original keeps the same
    date and offset (compress_original, _date_only_exif), so reading it
    again gives the same answer. None: no EXIF date (a screenshot, a photo
    sent through an app that strips it, a PNG), a date before
    EARLIEST_TAKEN (a clock never set) or more than a day ahead of now, or
    a file Pillow can't read. HEIC too, through pillow-heif, when it
    carries EXIF. A PNG only from an eXIf chunk before its pixels: Pillow
    looks for a later one by decoding the whole picture, which a metadata
    read must never do (a 60 MP+ PNG is accepted now). Never raises."""
    try:
        from PIL import Image

        with _open_slot(), Image.open(photo_path, formats=PHOTO_FORMATS) as im:
            if im.format == "PNG" and "exif" not in im.info:
                return None
            found = _taken_from(capped_exif(im))
        return found[0] if found else None
    except Exception as exc:
        logger.warning("Could not read when %s was taken: %s", Path(str(photo_path)).name, exc)
        return None


def compress_original(photo_path: str) -> int | None:
    """With settings.photo_store_compress "on", re-saves a JPEG original in
    place at PHOTO_STORE_QUALITY, the same pixel size: its EXIF rotation
    baked into the pixels (ImageOps.exif_transpose, as the thumbnail and
    preview do), its colour profile (ICC) kept, and of its EXIF only the
    date it was taken (_date_only_exif, owner decision D7) -- no GPS, no
    camera details, no XMP or comment. Returns the new size in bytes.

    Call it once per original, AFTER its thumbnail and preview have been
    made from the file as sent, and only when both were made: the preview
    is what the AI reads (intake/photos.ai_input_path), and it must be the
    same whatever this switch says (owner's accuracy gate, 24 Nov 2026).
    What still reads the compressed original: close-ups for the reading
    (intake/crops.py, settings.intake_read_crops -- off in production; an
    accuracy run for it must have this switch on), the PDF's images, and a
    preview made later because one went missing.

    JPEG only: a HEIC, PNG or WebP original is stored at its own quality.
    Its location is gone all the same, switch on or off: every way in
    strips a photo's metadata when it arrives, all but the date taken
    (storage/photo_metadata.strip_metadata, review M4).

    None, and the file left byte for byte as it was: the setting is off; not
    a .jpg/.jpeg name; not a JPEG inside (Pillow's format); over
    PHOTO_COMPRESS_MAX_PIXELS; no free slot within
    PHOTO_COMPRESS_WAIT_SECONDS; a file that can't be opened or decoded;
    or the re-save is no smaller and there was no metadata to drop. Never
    raises (a stored photo matters more than a smaller one): written beside
    the original and moved into place (os.replace), so a failure leaves the
    original whole and no temp file."""
    if getattr(settings, "photo_store_compress", "off") != "on":
        return None
    path = Path(photo_path)
    if path.suffix.lower() not in _COMPRESS_SUFFIXES:
        return None
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        from PIL import Image

        before = path.stat().st_size
        with Image.open(path, formats=PHOTO_FORMATS) as im:
            # Both from the header: nothing is decoded yet.
            if im.format not in _COMPRESS_FORMATS:
                return None
            # A CMYK (or YCCK) JPEG would shift colour when turned into RGB
            # without colour management (review L5): rare from a phone, so it
            # is stored as sent.
            if im.mode in ("CMYK", "YCbCrK"):
                return None
            if im.width * im.height > PHOTO_COMPRESS_MAX_PIXELS:
                logger.info("Stored %s as sent: %dx%d is over the %d-pixel limit for compressing",
                            path.name, im.width, im.height, PHOTO_COMPRESS_MAX_PIXELS)
                return None
            if not _COMPRESS_SLOTS.acquire(timeout=PHOTO_COMPRESS_WAIT_SECONDS):
                logger.warning("Stored %s as sent: no free compression slot within %ss",
                               path.name, PHOTO_COMPRESS_WAIT_SECONDS)
                return None
            try:
                raw_exif = im.info.get("exif") or b""
                kept_exif = _date_only_exif(capped_exif(im)) if raw_exif else None
                # Anything of the original's EXIF beyond the date we keep.
                meta_to_drop = bool(raw_exif) and raw_exif != kept_exif
                icc_profile = im.info.get("icc_profile")
                # In place: no second full-size copy when there is nothing
                # to turn (a turn still needs the turned image once).
                upright(im, in_place=True)
                out = im
                if out.mode not in ("RGB", "L"):
                    out = out.convert("RGB")
                    # The profile described the old colours (CMYK, say).
                    icc_profile = None
                # Nothing of the original's metadata rides along but what
                # is passed below: Pillow writes a JPEG comment from info,
                # and future versions may write more.
                out.info = {}
                options = {"quality": PHOTO_STORE_QUALITY, "optimize": True, "progressive": True}
                if icc_profile:
                    options["icc_profile"] = icc_profile
                if kept_exif:
                    options["exif"] = kept_exif
                out.save(tmp, "JPEG", **options)
            finally:
                _COMPRESS_SLOTS.release()
        after = tmp.stat().st_size
        if after >= before and not meta_to_drop:
            return None
        os.replace(tmp, path)
        return after
    except Exception as exc:
        logger.warning("Could not compress %s: %s", photo_path, exc)
        return None
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not remove %s: %s", tmp, exc)


def save_photo(incident_id: str, source_path: str, index: int) -> str:
    """Copies a photo into the case's photos/ folder as photo_NN, with its
    thumbnail and preview. Blocking work (full-size decodes and, with
    settings.photo_store_compress, a full-size re-encode): never call it
    on an event loop -- asyncio.to_thread, as channels/telegram does."""
    d = incident_dir(incident_id)
    ext = Path(source_path).suffix or ".jpg"
    dest = d / "photos" / f"photo_{index:02d}{ext}"
    shutil.copy(source_path, dest)
    # Every way in has made a photo over MAX_PHOTO_PIXELS smaller already;
    # one that came some other way (WhatsApp) is made smaller here, so no
    # case stores one. One that can't be (a bomb, busy, undecodable) stays as
    # sent: nothing below decodes it.
    shrunk = None
    try:
        bomb = photo_bomb(dest)
    except PhotoNotStored as exc:  # busy: not checked, so nothing below decodes it
        logger.warning("Kept %s as sent: %s", dest.name, exc.message)
        bomb = True
    if not bomb:
        try:
            shrunk = shrink_oversized(dest)
        except PhotoNotStored as exc:
            logger.warning("Kept %s as sent: %s", dest.name, exc.message)
    if shrunk is not None:
        dest = shrunk
    # Its location and other metadata gone, the date kept, whatever the
    # switch below says (owner decision D7, review M4). Every way in has
    # done it already; this is for one that came some other way. The pixels
    # are untouched, so the thumbnail and preview are the same.
    from app.storage.photo_metadata import strip_metadata

    dest = strip_metadata(dest)
    # The thumbnail and preview from the file as sent, then the original
    # compressed (settings.photo_store_compress): the preview -- what the AI
    # reads -- is the same either way. Not compressed when either failed:
    # one made later would come from the compressed file. (A resized one is
    # at PHOTO_STORE_QUALITY already.)
    thumb = generate_thumbnail(str(dest))
    preview = generate_preview(str(dest))
    if thumb is not None and preview is not None and shrunk is None:
        compress_original(str(dest))
    return str(dest)


def report_pdf_path(incident_id: str, version: int = 1) -> str:
    d = incident_dir(incident_id)
    return str(d / f"report_v{version}.pdf")


def tmp_dir() -> Path:
    d = Path(settings.storage_dir) / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def disk_space_low(extra_gb: float = 0.0) -> bool:
    """Whether the storage disk has under settings.min_free_disk_gb free, so
    uploads and new cases should be refused (api/limits.py, the Telegram
    bot). Not being able to read it counts as enough room: this guard must
    never be what stops all work.

    extra_gb raises the bar: public Telegram reports stop extra_gb earlier
    (intake/public.DISK_HEADROOM_GB), so strangers can never be what fills
    the disk staff need."""
    try:
        free = shutil.disk_usage(settings.storage_dir).free
    except OSError as exc:
        logger.warning("Could not read free disk space for %s: %s", settings.storage_dir, exc)
        return False
    return free < (settings.min_free_disk_gb + extra_gb) * 1024**3


def to_thumbnail_url(abs_path: str) -> str:
    """Public URL of a photo's thumbnail, falling back to the full image
    when no thumbnail exists (an older report, or a file Pillow couldn't
    read). Callers always get something displayable."""
    if not abs_path:
        return ""
    if abs_path.startswith("http://") or abs_path.startswith("https://") or abs_path.startswith("/files/"):
        return abs_path
    try:
        thumb = thumbnail_path_for(abs_path)
        return to_public_url(str(thumb)) if thumb.exists() else to_public_url(abs_path)
    except Exception as exc:
        logger.warning("Could not determine thumbnail URL for %s: %s", abs_path, exc)
        return to_public_url(abs_path)


def to_preview_url(abs_path: str) -> str:
    """Public URL of a photo's 1600px WebP preview, generating on-the-fly if
    missing, and falling back to the thumbnail or full image.
    Callers always get a fast, web-optimized asset.
    """
    if not abs_path:
        return ""
    if abs_path.startswith("http://") or abs_path.startswith("https://") or abs_path.startswith("/files/"):
        return abs_path
    try:
        prev = preview_path_for(abs_path)
        if not prev.exists() and Path(abs_path).exists():
            generate_preview(abs_path)
        return to_public_url(str(prev)) if prev.exists() else to_thumbnail_url(abs_path)
    except Exception as exc:
        logger.warning("Could not determine preview URL for %s: %s", abs_path, exc)
        return to_thumbnail_url(abs_path)


def to_public_url(abs_path: str) -> str:
    """Converts an absolute on-disk path into a URL servable via the /files
    static mount in app/api/main.py -- what the dashboard links/images use.
    """
    if not abs_path:
        return ""
    if abs_path.startswith("http://") or abs_path.startswith("https://") or abs_path.startswith("/files/"):
        return abs_path

    try:
        rel = Path(abs_path).resolve().relative_to(Path(settings.storage_dir).resolve())
        return "/files/" + str(rel).replace("\\", "/")
    except ValueError:
        logger.warning(
            "Path %s is not relative to storage_dir %s; falling back to filename",
            abs_path,
            settings.storage_dir,
        )
        return "/files/" + Path(abs_path).name
    except Exception as exc:
        logger.warning("Failed to resolve public URL for %s: %s", abs_path, exc)
        return "/files/" + Path(abs_path).name
