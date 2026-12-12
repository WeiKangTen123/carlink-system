"""A photo's metadata once it is ours (owner decision D7, "keep the date, no
location"; security review M4, 26 Nov 2026).

Every way a photo comes in calls strip_metadata on the file the moment it
lands, whatever settings.photo_store_compress says: the website's uploads
(api/main._save_temp_photos, api/intake.upload_intake_photo), the staff
Telegram bot's photos and image files (channels/telegram), the public
reporter bot's photos (channels/telegram_public, intake/public._store_photos),
staff Telegram full detection (intake/telegram_bridge.store_photos),
WhatsApp, and save_photo (every filed case). Each of them first checks the
file is a picture Pillow can open (is_readable_image; the public bot's
download by its header, in the formats it takes), so Pillow's and
libheif's own limits come first. What is left of the EXIF is the date taken
(DateTimeOriginal, its offset, DateTimeDigitized) and, where the pixels are
not turned, the Orientation that shows them upright (files.kept_exif); GPS,
camera details, XMP, comments, IPTC and any other metadata go.

The pixels are never touched, so neither the AI's input nor detection
accuracy changes:

  - JPEG: its segments are copied as they are except the metadata ones
    (APP0 other than JFIF and JFXX, APP1 EXIF and XMP, APP2 other than
    the colour profile, APP3-APP13, APP15, comments); one small APP1 with
    the kept EXIF goes in. Nothing is
    re-compressed: the frame, tables and compressed scans are the same
    bytes. Anything after the main picture's end (an MPO's second picture,
    a motion photo's video, a phone's trailer) goes too.
  - PNG: the chunks that draw the picture are kept as they are (IHDR,
    PLTE, IDAT, colour and transparency chunks, APNG's); eXIf, text chunks
    (where XMP and ImageMagick's "Raw profile type exif" live), tIME and
    anything else go, and a new eXIf goes in after IHDR.
  - WebP: VP8X, ICCP, ANIM, ANMF, ALPH, VP8 and VP8L are kept as they are;
    EXIF, "XMP " and anything else go, a new EXIF goes in and VP8X's flags
    say so.
  - HEIC/HEIF: rewritten in place: each EXIF item's bytes become the kept
    EXIF padded with zeros, each XMP item an empty XMP packet padded with
    spaces, other "mime" items and "uri " items zeros; any other
    top-level box (a motion photo's video in "mpvd", "uuid", "free") and
    any part of "mdat" no item uses is zeroed, or dropped when nothing
    the picture needs follows it.
    The picture's coded data and its boxes are the same bytes.

Hostile files (review D2 H1-H3): every parser works in one output buffer
(about the file's size), counts its segments or chunks (MAX_SEGMENTS,
MAX_CHUNKS), inflates PNG text only for the two keywords it reads and at
most MAX_INFLATED in all, and checks HEIF's item locations (field sizes,
MAX_ITEMS, MAX_EXTENTS, no overlap, nothing past the file) before it reads
any item; at most CLEAN_CONCURRENCY files are cleaned at once. EXIF is
read from at most files.MAX_EXIF bytes, here and wherever the photo
module reads it (files.capped_exif, files.upright; review D2-fixes H1). A
HEIF item's data outside "mdat" is never zeroed: such a file is
re-encoded, and a last check makes sure every byte a picture uses is as
it was (D2-fixes M1). A website upload waits at most
REQUEST_WAIT_SECONDS for a slot, then is refused as busy (503).

A file none of those can clean (an unsupported HEIF layout, a TIFF or GIF
under a photo's name, a broken JPEG...) is replaced by a clean re-encode --
a JPEG at REENCODE_QUALITY, turned upright, only the date kept, named .jpg
(over MAX_PHOTO_PIXELS: files.shrink_oversized's copy, the same rules). A
photo is never refused for its metadata. What can't be cleaned at all -- a
file Pillow can't open (the ways in refuse those first), a bomb, no decode
slot in REENCODE_WAIT_SECONDS -- is logged as an ERROR, "metadata NOT
removed", and counted in OUTCOMES, by its kind only: no file name, no
metadata.

Old photos already stored are not touched (the owner deferred that).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import zlib
from collections import Counter
from pathlib import Path

from PIL import Image

from app.storage import files

logger = logging.getLogger(__name__)

# A re-encode (only when the file can't be cleaned as it is): high, since it
# replaces the original.
REENCODE_QUALITY = 95
# How long a re-encode waits for one of the decode slots (files.
# _DECODE_SLOTS) before giving up: long, as giving up stores the location.
REENCODE_WAIT_SECONDS = 600.0
# A website upload waits at most this long for either slot (review D2-fixes
# H1: never an api worker thread held without end); past it the upload is
# refused as busy (PHOTO_CLEAN_BUSY, 503: the browser sends it again), never
# stored with its location.
REQUEST_WAIT_SECONDS = 60.0
PHOTO_CLEAN_BUSY = "The server is busy with other photos. Please send it again in a minute."
# Files cleaned at once in a process (each holds about 2-3 times its size).
CLEAN_CONCURRENCY = 2
_CLEAN_SLOTS = threading.BoundedSemaphore(CLEAN_CONCURRENCY)
# Far above any real photo: a JPEG has a few dozen segments outside its
# scans, a PNG a few thousand IDAT chunks, a WebP one chunk per frame.
MAX_SEGMENTS = 10_000
MAX_CHUNKS = 100_000
# PNG text inflated in all (only the XMP and raw-EXIF keywords are), and per chunk.
MAX_INFLATED = 8 * 1024 * 1024
_MAX_TEXT = 1024 * 1024
# HEIF item locations: items, and extents per item (a phone writes one or a few).
MAX_ITEMS = 4096
MAX_EXTENTS = 64
# EXIF items rewritten in one HEIF (an iPhone's has one; one per image).
MAX_EXIF_ITEMS = 64

# How each strip_metadata call ended, by kind (no names): "clean" (nothing
# to remove), "cleaned", "reencoded", "not-cleaned:<why>".
OUTCOMES: Counter = Counter()

_ORIENTATION = 0x0112
_XMP_ORIENTATION = re.compile(rb'tiff:Orientation(="|>)([0-9])')


class _CantClean(Exception):
    """This file can't be cleaned as it is; args[0] is the kind, for the log."""


def _xmp_turn(xmp: bytes | None) -> int | None:
    """The XMP's tiff:Orientation, as Pillow's getexif reads it when the
    EXIF has none. Searched once per file (review D2-fixes M2)."""
    match = _XMP_ORIENTATION.search(xmp) if xmp else None
    return int(match[2]) if match else None


def _kept(exif: bytes | None, xmp_turn: int | None) -> bytes | None:
    """The kept EXIF (files.kept_exif) from what the file carried: at most
    files.MAX_EXIF bytes of its EXIF (review D2-fixes H1: Pillow decodes a
    tag's values with no limit) for the date and the Orientation, else the
    XMP's turn (_xmp_turn), so the photo shows as before."""
    loaded = Image.Exif()
    if exif:
        try:
            loaded.load(bytes(exif[:files.MAX_EXIF]))
        except Exception:
            loaded = Image.Exif()
    try:
        orientation = loaded.get(_ORIENTATION)
    except Exception:
        orientation = None
    if orientation is None:
        orientation = xmp_turn
    return files.kept_exif(loaded, orientation)


def _tiff(kept: bytes | None) -> bytes | None:
    """The kept EXIF without its b"Exif\\0\\0" (PNG's eXIf, WebP's EXIF)."""
    if kept and kept.startswith(b"Exif\x00\x00"):
        return kept[6:]
    return kept


# ------------------------------------------------------------------- JPEG

_XMP_ID = b"http://ns.adobe.com/xap/1.0/\x00"
# The 0xFF that starts a marker inside a scan's data: not a stuffed 0xFF00,
# not a restart marker, not a fill byte.
_SCAN_MARKER = re.compile(rb"\xff(?=[^\x00\xd0-\xd7\xff])")
_FILL = re.compile(rb"\xff+")


def _scan_end(data: bytes, pos: int) -> int:
    """Where a scan's compressed data, starting at pos, ends: at the next
    marker (or the end of the file, cut off)."""
    match = _SCAN_MARKER.search(data, pos)
    return match.start() if match else len(data)


def _clean_jpeg(data: bytes) -> bytearray:
    n = len(data)
    view = memoryview(data)
    out = bytearray(b"\xff\xd8")
    exif_at = None  # where the kept EXIF goes: after the leading JFIF, as Pillow writes it
    exifs: list[bytes] = []
    exif_bytes = 0
    xmp = None
    pos, segments = 2, 0
    while pos < n:
        segments += 1
        if segments > MAX_SEGMENTS:
            raise _CantClean("jpeg-too-many-segments")
        if data[pos] != 0xFF:
            raise _CantClean("jpeg-stray-bytes")  # a decoder would skip them: re-encoded instead
        pos = _FILL.match(data, pos).end() - 1  # fill bytes before a marker, at C speed (L3)
        if pos + 1 >= n:
            break
        marker = data[pos + 1]
        if exif_at is None and marker != 0xE0:
            exif_at = len(out)
        if marker == 0xD9:  # EOI: the main picture ends here; nothing after it is kept
            out += b"\xff\xd9"
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            out += view[pos:pos + 2]  # no length: kept as it is
            pos += 2
            continue
        if marker in (0x00, 0xD8):
            raise _CantClean("jpeg-bad-marker")
        if pos + 4 > n:
            out += view[pos:]  # cut off inside a marker
            break
        length = int.from_bytes(data[pos + 2:pos + 4], "big")
        if length < 2:
            raise _CantClean("jpeg-bad-length")
        end = pos + 2 + length
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            if end > n:
                break  # metadata cut off: dropped, and nothing follows it
            if marker == 0xE1:
                if data.startswith(b"Exif\x00\x00", pos + 4):
                    if exif_bytes < files.MAX_EXIF:  # no more is read (_kept; L5)
                        exifs.append(data[pos + 4:end])
                        exif_bytes += end - pos - 4
                elif data.startswith(_XMP_ID, pos + 4):
                    xmp = data[pos + 4 + len(_XMP_ID):end]  # the last, as Pillow reads it
            # APP0: only JFIF (pixel density) and JFXX (its thumbnail) are
            # kept. Any other APP0 is a maker's or an app's own block that
            # no viewer needs and that can carry text -- a place, a name --
            # so it goes like the other metadata (review D2-fixes L6).
            elif ((marker == 0xE0 and data.startswith((b"JFIF\x00", b"JFXX\x00"), pos + 4, end))
                  or (marker == 0xE2 and data.startswith(b"ICC_PROFILE\x00", pos + 4))  # the colour profile
                  or (marker == 0xEE and data.startswith(b"Adobe", pos + 4))):  # how the colours are coded
                out += view[pos:end]
            pos = end
            continue
        # The frame, its tables, a scan header...: kept as they are (all of
        # the rest when the file is cut off inside one).
        out += view[pos:end]
        if end >= n:
            break
        pos = end
        if marker == 0xDA:  # a scan: its compressed data follows
            stop = _scan_end(data, pos)
            out += view[pos:stop]
            pos = stop
    # EXIF split over several APP1 segments: joined, as Pillow does.
    exif = exifs[0] + b"".join(e[6:] for e in exifs[1:]) if exifs else None
    new_exif = _kept(exif, _xmp_turn(xmp))
    if new_exif:
        at = len(out) if exif_at is None else exif_at
        out[at:at] = b"\xff\xe1" + (len(new_exif) + 2).to_bytes(2, "big") + new_exif
    return out


# -------------------------------------------------------------------- PNG

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# What draws the picture: its header, palette, data and end; its colour
# space, transparency, background and pixel size; APNG's frames.
_PNG_KEEP = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT", b"sRGB", b"cICP",
    b"mDCV", b"mDCv", b"cLLI", b"cLLi", b"bKGD", b"hIST", b"pHYs", b"acTL", b"fcTL", b"fdAT",
}
_RAW_EXIF, _PNG_XMP = b"Raw profile type exif", b"XML:com.adobe.xmp"


def _inflate(data: bytes, limit: int) -> bytes:
    return zlib.decompressobj().decompress(data, max(limit, 1))


def _png_text(ctype: bytes, body: bytes, limit: int) -> bytes:
    """The text of a tEXt, zTXt or iTXt chunk (its keyword already read),
    at most `limit` bytes inflated."""
    rest = body.partition(b"\x00")[2]
    if ctype == b"tEXt":
        return rest[:limit]
    if ctype == b"zTXt":
        return _inflate(rest[1:], limit)
    compressed = rest[:1] == b"\x01"
    rest = rest[2:]
    _language, _, rest = rest.partition(b"\x00")
    _translated, _, text = rest.partition(b"\x00")
    return _inflate(text, limit) if compressed else text[:limit]


def _png_chunk(ctype: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(ctype + body) & 0xFFFFFFFF
    return len(body).to_bytes(4, "big") + ctype + body + crc.to_bytes(4, "big")


def _clean_png(data: bytes) -> bytearray:
    n = len(data)
    view = memoryview(data)
    out = bytearray(_PNG_SIGNATURE)
    after_header = None
    exif = raw = xmp = None
    inflated = 0
    pos, chunks = 8, 0
    while pos + 8 <= n:
        chunks += 1
        if chunks > MAX_CHUNKS:
            raise _CantClean("png-too-many-chunks")
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if (chunks == 1) != (ctype == b"IHDR"):
            raise _CantClean("png-header")
        if ctype in _PNG_KEEP:
            out += view[pos:end]  # cut off: what there is, as it is
            if ctype == b"IHDR":
                after_header = len(out)
            pos = end
            if ctype == b"IEND":
                break
            continue
        if end > n:
            break  # metadata cut off: dropped, and nothing follows it
        try:
            if ctype == b"eXIf":
                if exif is None:
                    exif = data[pos + 8:pos + 8 + min(length, files.MAX_EXIF)]
            elif ctype in (b"tEXt", b"zTXt", b"iTXt") and inflated < MAX_INFLATED:
                # The keyword first (1-79 bytes): only these two are read.
                stop = data.find(b"\x00", pos + 8, min(pos + 8 + 80, end))
                keyword = data[pos + 8:stop] if stop >= 0 else b""
                if keyword == _RAW_EXIF and raw is None or keyword == _PNG_XMP:
                    text = _png_text(ctype, data[pos + 8:pos + 8 + length], min(_MAX_TEXT, MAX_INFLATED - inflated))
                    inflated += len(text)
                    if keyword == _PNG_XMP:
                        xmp = text  # the last, as Pillow reads it
                    else:  # ImageMagick's; Pillow reads it when there's no eXIf
                        raw = bytes.fromhex("".join(text.decode("latin-1").split("\n")[3:]))
        except (ValueError, zlib.error):
            pass  # unreadable: dropped all the same
        pos = end
    if after_header is None:
        raise _CantClean("png-header")
    tiff = _tiff(_kept(exif or raw, _xmp_turn(xmp)))
    if tiff:
        out[after_header:after_header] = _png_chunk(b"eXIf", tiff)  # before the pixels, where Pillow reads it
    return out


# ------------------------------------------------------------------- WebP

_WEBP_KEEP = {b"VP8X", b"ICCP", b"ANIM", b"ANMF", b"ALPH", b"VP8 ", b"VP8L"}
_VP8X_EXIF, _VP8X_XMP = 0x08, 0x04


def _webp_chunk(fourcc: bytes, payload: bytes) -> bytes:
    return fourcc + len(payload).to_bytes(4, "little") + payload + (b"\x00" if len(payload) % 2 else b"")


def _clean_webp(data: bytes) -> bytearray:
    n = len(data)
    view = memoryview(data)
    riff_end = min(n, 8 + int.from_bytes(data[4:8], "little"))
    out = bytearray(b"RIFF\x00\x00\x00\x00WEBP")
    first = None
    exif = xmp = None
    pos, chunks = 12, 0
    while pos + 8 <= riff_end:
        chunks += 1
        if chunks > MAX_CHUNKS:
            raise _CantClean("webp-too-many-chunks")
        fourcc = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + size + (size & 1)
        if fourcc in _WEBP_KEEP:
            if first is None:
                first = fourcc
                if first not in (b"VP8X", b"VP8 ", b"VP8L"):
                    raise _CantClean("webp-no-image")
            start = len(out)
            out += view[pos:min(end, riff_end)]
            if (len(out) - start) % 2:
                out += b"\x00"  # a last chunk cut off before its pad byte
            if first != b"VP8X":
                break  # the simple format: one picture chunk, no room for metadata
            pos = end
            continue
        if end > riff_end + 1:  # metadata cut off (the last pad byte may be missing)
            break
        if fourcc == b"EXIF" and exif is None:
            exif = data[pos + 8:pos + 8 + min(size, files.MAX_EXIF)]
        elif fourcc == b"XMP ":
            xmp = data[pos + 8:pos + 8 + size]
        pos = end
    if first is None:
        raise _CantClean("webp-no-image")
    if first == b"VP8X":
        if len(out) < 12 + 18:
            raise _CantClean("webp-short-header")
        tiff = _tiff(_kept(exif, _xmp_turn(xmp)))
        out[20] &= ~(_VP8X_EXIF | _VP8X_XMP) & 0xFF
        if tiff:
            out[20] |= _VP8X_EXIF
            out += _webp_chunk(b"EXIF", tiff)
    out[4:8] = (len(out) - 8).to_bytes(4, "little")
    return out


# -------------------------------------------------------------- HEIC/HEIF

_EMPTY_XMP_HEAD = b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?><x:xmpmeta xmlns:x="adobe:ns:meta/"/>'
_EMPTY_XMP_TAIL = b'<?xpacket end="w"?>'


def _boxes(data: bytes, start: int, end: int):
    """(type, start, payload start, end) of each ISOBMFF box in data[start:end]."""
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos:pos + 4], "big")
        btype = data[pos + 4:pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                raise _CantClean("heif-box")
            size = int.from_bytes(data[pos + 8:pos + 16], "big")
            header = 16
        elif size == 0:
            size = end - pos
        if size < header:
            raise _CantClean("heif-box")
        yield btype, pos, pos + header, min(pos + size, end)
        pos += size


def _cstring(data: bytes, pos: int, end: int) -> tuple[bytes, int]:
    stop = data.find(b"\x00", pos, end)
    if stop < 0:
        return data[pos:end], end
    return data[pos:stop], stop + 1


def _is_xml(content_type: bytes) -> bool:
    return b"xml" in content_type.lower() or b"xmp" in content_type.lower()


def _heif_items(data: bytes, start: int, end: int) -> dict[int, tuple[bytes, bytes, bytes]]:
    """iinf: {item id: (item type, content type, content encoding)}. An old
    (version 0/1) entry has no type: "mime" when its content type is XML."""
    version = data[start]
    pos = start + 4 + (2 if version == 0 else 4)
    items = {}
    for count, (btype, _box, body, box_end) in enumerate(_boxes(data, pos, end), start=1):
        if count > MAX_ITEMS:  # every child counts, infe or not (review D2-fixes L4)
            raise _CantClean("heif-items")
        if btype != b"infe":
            continue
        v = data[body]
        p = body + 4
        if v < 2:
            item_id = int.from_bytes(data[p:p + 2], "big")
            p += 4
            _name, p = _cstring(data, p, box_end)
            content_type, p = _cstring(data, p, box_end)
            encoding, p = _cstring(data, p, box_end)
            items[item_id] = (b"mime" if _is_xml(content_type) else b"", content_type, encoding)
            continue
        id_size = 2 if v == 2 else 4
        item_id = int.from_bytes(data[p:p + id_size], "big")
        p += id_size + 2
        item_type = data[p:p + 4]
        p += 4
        _name, p = _cstring(data, p, box_end)
        content_type = encoding = b""
        if item_type == b"mime":
            content_type, p = _cstring(data, p, box_end)
            encoding, p = _cstring(data, p, box_end)
        items[item_id] = (item_type, content_type, encoding)
    return items


def _heif_locations(data: bytes, start: int, end: int) -> dict[int, tuple[int, int, list[tuple[int, int]]]]:
    """iloc: {item id: (construction method, data reference, [(offset, length)...])}.
    Refused (heif-iloc) before anything is built from it: field sizes other
    than 0, 4 or 8, over MAX_ITEMS items or MAX_EXTENTS extents in one, or
    several extents that take no bytes to write (review D2 H1)."""
    version = data[start]
    p = start + 4

    def read(size: int) -> int:
        nonlocal p
        if p + size > end:
            raise _CantClean("heif-iloc")
        value = int.from_bytes(data[p:p + size], "big") if size else 0
        p += size
        return value

    sizes = read(1)
    offset_size, length_size = sizes >> 4, sizes & 0x0F
    sizes = read(1)
    base_offset_size, index_size = sizes >> 4, (sizes & 0x0F if version in (1, 2) else 0)
    if any(size not in (0, 4, 8) for size in (offset_size, length_size, base_offset_size, index_size)):
        raise _CantClean("heif-iloc")
    count = read(2 if version < 2 else 4)
    if count > MAX_ITEMS:
        raise _CantClean("heif-iloc")
    out = {}
    for _ in range(count):
        item_id = read(2 if version < 2 else 4)
        method = read(2) & 0x0F if version in (1, 2) else 0
        reference = read(2)
        base = read(base_offset_size)
        extent_count = read(2)
        if extent_count > MAX_EXTENTS or (extent_count > 1 and offset_size + length_size + index_size == 0):
            raise _CantClean("heif-iloc")
        extents = []
        for _ in range(extent_count):
            read(index_size)
            offset = read(offset_size)
            extents.append((base + offset, read(length_size)))
        out[item_id] = (method, reference, extents)
    return out


def _merged(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return merged


def _clean_heif(data: bytes) -> bytearray:
    n = len(data)
    top = []
    try:
        for box in _boxes(data, 0, n):
            top.append(box)
            if len(top) > MAX_CHUNKS:
                raise _CantClean("heif-too-many-boxes")
    except _CantClean as exc:
        if exc.args[0] != "heif-box":
            raise
        bad_at = top[-1][3] if top else 0  # a box that isn't one: what follows is dropped below, or refused
    else:
        bad_at = None
    meta = next((box for box in top if box[0] == b"meta"), None)
    if meta is None:
        raise _CantClean("heif-no-meta")
    children = {}
    for count, (btype, _start, body, end) in enumerate(_boxes(data, meta[2] + 4, meta[3]), start=1):
        if count > MAX_ITEMS:
            raise _CantClean("heif-meta-boxes")
        children[btype] = (body, end)
    if b"iinf" not in children or b"iloc" not in children:
        raise _CantClean("heif-no-items")
    items = _heif_items(data, *children[b"iinf"])
    where = _heif_locations(data, *children[b"iloc"])
    idat = children.get(b"idat", (None, None))[0]

    def spans(item_id: int) -> list[tuple[int, int]]:
        """Where an item we rewrite is: refused when it is elsewhere, empty
        "to the end" extents, extents that overlap, or more than the file."""
        method, reference, extents = where.get(item_id, (0, 0, []))
        if reference != 0 or method not in (0, 1) or (method == 1 and idat is None):
            raise _CantClean("heif-item-location")
        base = idat if method == 1 else 0
        out_spans = []
        for offset, length in extents:
            if length == 0:
                raise _CantClean("heif-item-location")
            first, last = base + offset, min(base + offset + length, n)  # a cut-off file: what there is
            if first < last:
                out_spans.append((first, last))
        ordered = sorted(out_spans)
        if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])) or sum(b - a for a, b in ordered) > n:
            raise _CantClean("heif-iloc")
        return out_spans

    # What each item is to us: EXIF (rewritten to the kept EXIF), XMP (an
    # empty packet) or other metadata (zeros). Pictures -- the coded image,
    # its tiles, thumbnails, depth and gain maps -- and a "mime" item that
    # is an image are left as they are.
    jobs: dict[int, tuple[str, list[tuple[int, int]]]] = {}
    for item_id, (item_type, content_type, encoding) in items.items():
        if item_type == b"Exif":
            jobs[item_id] = ("exif", spans(item_id))
        elif item_type == b"mime" and not content_type.lower().startswith(b"image/"):
            if encoding:
                raise _CantClean("heif-encoded-mime")  # a reader would try to inflate what is written here
            jobs[item_id] = ("xmp" if _is_xml(content_type) else "other", spans(item_id))
        elif item_type == b"uri ":
            # Metadata in a format named by a URI: never part of the picture,
            # and free to carry location text, so its data is zeroed like
            # other metadata (review D2-fixes L6). The infe's URI string says
            # only what kind of data it is and stays, like every item's name.
            jobs[item_id] = ("other", spans(item_id))
    if sum(b - a for _job, item_spans in jobs.values() for a, b in item_spans) > n:
        raise _CantClean("heif-iloc")
    if sum(job == "exif" for job, _spans in jobs.values()) > MAX_EXIF_ITEMS:
        raise _CantClean("heif-exif-items")
    view = memoryview(data)
    first_xmp = next((item_spans for job, item_spans in jobs.values() if job == "xmp"), None)
    xmp_turn = _xmp_turn(_whole(view, first_xmp)) if first_xmp else None  # once (M2)
    out = bytearray(data)
    for job, item_spans in jobs.values():
        total = sum(b - a for a, b in item_spans)
        if not total:
            continue  # no data in this file: nothing to clean
        if job == "exif":
            # 4 bytes: how far after them the TIFF header is (Pillow-heif's
            # reading: an offset past the end means right after them). At
            # most files.MAX_EXIF of it is read (D2-fixes H1).
            skip = 4 + int.from_bytes(_logical(view, item_spans, 0, 4), "big") if total >= 4 else total
            if skip >= total - 4:
                skip = min(4, total)
            exif = _logical(view, item_spans, skip, skip + files.MAX_EXIF) if skip < total else None
            new = b"\x00\x00\x00\x06" + (_kept(exif, xmp_turn) or Image.Exif().tobytes())  # Apple's layout
            if len(new) > total:
                raise _CantClean("heif-exif-grows")
            _fill(out, item_spans, _ZEROS)
            _place(out, item_spans, 0, new)
        elif job == "xmp":
            _fill(out, item_spans, _SPACES)
            if total >= len(_EMPTY_XMP_HEAD) + len(_EMPTY_XMP_TAIL):
                _place(out, item_spans, 0, _EMPTY_XMP_HEAD)
                _place(out, item_spans, total - len(_EMPTY_XMP_TAIL), _EMPTY_XMP_TAIL)
        else:
            _fill(out, item_spans, _ZEROS)

    # Everything else (review D2 M1): what no item uses is zeroed in "mdat";
    # any other top-level box -- a motion photo's video ("mpvd"), "uuid",
    # "free", "moov" -- is zeroed in place (made "free") when the picture's
    # data comes after it, else dropped with anything after the last box.
    used = []
    for method, _reference, extents in where.values():
        if method == 0:  # whatever its data reference ("this file" by a dref too: review D2-fixes M1)
            used += [(offset, n if length == 0 else min(offset + length, n)) for offset, length in extents]
    used = _merged([(a, b) for a, b in used if a < b])
    needed_until = max([b for _a, b in used] + [meta[3]])
    if bad_at is not None and bad_at < needed_until:
        raise _CantClean("heif-box")
    for btype, start, _body, end in top:
        if btype not in (b"ftyp", b"meta", b"mdat") and any(a < end and b > start for a, b in used):
            raise _CantClean("heif-data-outside-mdat")  # a picture's data in another box: re-encoded
    keep = []
    for btype, start, body, end in top:
        if btype == b"mdat":
            at = body
            for first, last in used:
                if last <= at or first >= end:
                    continue
                if first > at:
                    _fill(out, [(at, first)], _ZEROS)
                at = max(at, last)
            if at < end:
                _fill(out, [(at, end)], _ZEROS)
        elif btype not in (b"ftyp", b"meta"):
            if start >= needed_until:
                continue  # dropped: nothing the picture needs follows it
            out[start + 4:start + 8] = b"free"
            _fill(out, [(body, end)], _ZEROS)
        keep.append((start, end))
    # The last guard: every byte a picture uses, but the items rewritten, is as it was.
    rewritten = _merged([span for _job, item_spans in jobs.values() for span in item_spans])
    if any(memoryview(out)[a:b] != view[a:b] for a, b in _minus(used, rewritten)):
        raise _CantClean("heif-picture-changed")
    if keep and keep[0][0] == 0 and keep[-1][1] == n and all(x[1] == y[0] for x, y in zip(keep, keep[1:])):
        return out  # nothing dropped: no second copy
    result = bytearray()
    for a, b in keep:
        result += memoryview(out)[a:b]
    return result


_ZEROS = bytes(65536)
_SPACES = b" " * 65536


def _logical(view, spans: list[tuple[int, int]], start: int, stop: int) -> bytes:
    """Bytes [start, stop) of an item stored in `spans` (only those are copied)."""
    out = bytearray()
    at = 0
    for a, b in spans:
        lo, hi = max(start - at, 0), min(stop - at, b - a)
        if lo < hi:
            out += view[a + lo:a + hi]
        at += b - a
        if at >= stop:
            break
    return bytes(out)


def _whole(view, spans: list[tuple[int, int]]):
    """An item's bytes: a view when it is in one piece (no copy)."""
    if len(spans) == 1:
        return view[spans[0][0]:spans[0][1]]
    return _logical(view, spans, 0, sum(b - a for a, b in spans))


def _fill(out: bytearray, spans: list[tuple[int, int]], block: bytes) -> None:
    """Every byte in spans set to block's byte, a block at a time (no file-sized temporary)."""
    for a, b in spans:
        for i in range(a, b, len(block)):
            out[i:min(i + len(block), b)] = block[:min(len(block), b - i)]


def _place(out: bytearray, spans: list[tuple[int, int]], start: int, chunk: bytes) -> None:
    """chunk written at logical position `start` of an item stored in spans."""
    at = 0
    for a, b in spans:
        lo, hi = max(start - at, 0), min(start + len(chunk) - at, b - a)
        if lo < hi:
            out[a + lo:a + hi] = chunk[at + lo - start:at + hi - start]
        at += b - a


def _minus(ranges: list[tuple[int, int]], holes: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """ranges without the parts in holes (both merged and sorted)."""
    out = []
    for first, last in ranges:
        at = first
        for a, b in holes:
            if b <= at or a >= last:
                continue
            if a > at:
                out.append((at, a))
            at = max(at, b)
        if at < last:
            out.append((at, last))
    return out


# ------------------------------------------------------------- the switch

_CLEANERS = {"jpeg": _clean_jpeg, "png": _clean_png, "webp": _clean_webp, "heif": _clean_heif}


def container(data: bytes) -> str | None:
    """"jpeg", "png", "webp", "heif" by the file's first bytes, else None."""
    if data[:2] == b"\xff\xd8":
        return "jpeg"
    if data[:8] == _PNG_SIGNATURE:
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[4:8] == b"ftyp":
        return "heif"
    return None


def clean_bytes(data: bytes) -> bytes | bytearray:
    """data without its metadata, the kept EXIF in (see the module's
    docstring); the pixels' bytes as they are. _CantClean for a file this
    can't clean as it is."""
    kind = container(data)
    if kind is None:
        raise _CantClean("unknown-format")
    try:
        return _CLEANERS[kind](data)
    except _CantClean:
        raise
    except Exception as exc:
        raise _CantClean(f"{kind}-{type(exc).__name__}") from exc


def _write(path: Path, data) -> None:
    """Beside it, then moved into place: a failure leaves the file whole."""
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.meta.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _where(path: Path) -> str:
    """Where the file is, for a backfill to find it (review D2-fixes L1):
    its path under storage_dir -- the case or temp folder and the random
    file id, never a name someone gave it."""
    try:
        return path.resolve().relative_to(Path(files.settings.storage_dir).resolve()).as_posix()
    except (ValueError, OSError):
        return path.name


def _not_cleaned(path: Path, why: str) -> Path:
    OUTCOMES[f"not-cleaned:{why}"] += 1
    logger.error("Photo metadata NOT removed (%s): %s is stored as it came", why, _where(path))
    return path


def _busy(path: Path, refuse: bool) -> Path:
    """No slot in time: a website upload is refused as busy (503); anything
    else is stored as it came, logged and counted (_not_cleaned)."""
    if refuse:
        OUTCOMES["busy-refused"] += 1
        raise files.PhotoNotStored(PHOTO_CLEAN_BUSY, 503)
    return _not_cleaned(path, "busy")


def _reencode(path: Path, wait: float = REENCODE_WAIT_SECONDS, refuse_when_busy: bool = False) -> Path:
    """The fallback: a JPEG at REENCODE_QUALITY, turned upright by its EXIF
    (as the thumbnail and preview are), its colour profile kept, of its EXIF
    only the date (files.kept_exif), named .jpg (a .jpeg keeps its name),
    the file as sent removed. Over MAX_PHOTO_PIXELS: shrink_oversized's
    smaller copy, which keeps the same (owner, 29 Nov 2026). The file as it
    is, logged and counted, only when it can't be: a bomb, Pillow can't
    open it, no decode slot within REENCODE_WAIT_SECONDS."""

    if files.too_large_to_process(path):
        try:
            bomb = files.photo_bomb(path)
        except files.PhotoNotStored:
            return _busy(path, refuse_when_busy)
        if bomb:
            return _not_cleaned(path, "bomb")
        try:
            smaller = files.shrink_oversized(path)
        except files.PhotoNotStored as exc:
            return _not_cleaned(path, f"resize-{exc.status}")
        if smaller is None:
            return _not_cleaned(path, "resize")
        OUTCOMES["reencoded"] += 1
        return smaller
    dest = path if path.suffix.lower() in (".jpg", ".jpeg") else path.with_suffix(".jpg")
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.meta.tmp")
    if not files._DECODE_SLOTS.acquire(timeout=wait):
        return _busy(path, refuse_when_busy)
    try:
        with Image.open(path, formats=files.PHOTO_FORMATS) as im:
            # capped_exif loads a PNG first, so an eXIf after its pixels is
            # read capped too (D2-third H3).
            kept = files.kept_exif(files.capped_exif(im))
            icc_profile = im.info.get("icc_profile")
            files.upright(im, in_place=True)  # no second full-size copy
            out = im
            if out.mode not in ("RGB", "L"):
                if out.mode in ("CMYK", "YCbCr", "LAB", "HSV"):
                    icc_profile = None  # it described the old colours
                out = out.convert("RGB")
            out.info = {}
            options = {"quality": REENCODE_QUALITY, "optimize": True}
            if icc_profile:
                options["icc_profile"] = icc_profile
            if kept:
                options["exif"] = kept
            out.save(tmp, "JPEG", **options)
        os.replace(tmp, dest)
        if dest != path:
            path.unlink(missing_ok=True)
        OUTCOMES["reencoded"] += 1
        return dest
    except Exception as exc:
        return _not_cleaned(path, f"unreadable-{type(exc).__name__}")
    finally:
        files._DECODE_SLOTS.release()
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def strip_metadata(path, *, reencode: bool = True, wait: float | None = None) -> Path:
    """Cleans the photo at `path` in place (see the module's docstring):
    of its metadata only the date taken and, where its pixels aren't
    turned, its Orientation. Returns its path -- a new one (.jpg) only when
    it had to be re-encoded. Never raises; a file that is clean already is
    not written. reencode=False: a file that can't be cleaned as it is is
    left alone (the public bot's download: nothing there decodes a
    stranger's file before its format is checked, review H4; the copy kept
    is cleaned by public._store_photos). wait: a website upload's bound
    (REQUEST_WAIT_SECONDS) on waiting for a clean or decode slot; past it,
    files.PhotoNotStored(PHOTO_CLEAN_BUSY, 503) -- the one exception this
    raises. None: the bots' REENCODE_WAIT_SECONDS. Blocking work: never on
    an event loop. The ways in call it only on a file Pillow can open."""
    path = Path(path)
    limit = REENCODE_WAIT_SECONDS if wait is None else wait
    if not _CLEAN_SLOTS.acquire(timeout=limit):
        return _busy(path, wait is not None)
    try:
        try:
            data = path.read_bytes()
        except OSError as exc:
            return _not_cleaned(path, f"read-{type(exc).__name__}")
        try:
            cleaned = clean_bytes(data)
            failed = None
        except _CantClean as exc:
            cleaned, failed = None, exc.args[0]
        if cleaned is not None:
            if cleaned == data:
                OUTCOMES["clean"] += 1
                return path
            del data
            try:
                _write(path, cleaned)
            except OSError as exc:
                return _not_cleaned(path, f"write-{type(exc).__name__}")
            OUTCOMES["cleaned"] += 1
            return path
        del data
    finally:
        _CLEAN_SLOTS.release()
    if not reencode:
        OUTCOMES[f"left:{failed}"] += 1
        logger.info("Photo metadata: a file couldn't be cleaned as it is (%s); left for its later check", failed)
        return path
    logger.warning("Photo metadata: a file couldn't be cleaned as it is (%s); storing a clean re-encode", failed)
    return _reencode(path, limit, wait is not None)
