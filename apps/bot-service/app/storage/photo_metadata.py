"""A photo's metadata once it is ours (owner decision D7, "keep the date, no
location"; security review M4, 26 Nov 2026).

Every way a photo comes in calls strip_metadata on the file the moment it
lands, whatever settings.photo_store_compress says: the website's uploads
(api/main._save_temp_photos, api/intake.upload_intake_photo), the staff
Telegram bot's photos and image files (channels/telegram), the public
reporter bot's photos (channels/telegram_public, intake/public._store_photos),
staff Telegram full detection (intake/telegram_bridge.store_photos),
WhatsApp, and save_photo (every filed case). What is left of the EXIF is the
date taken (DateTimeOriginal, its offset, DateTimeDigitized) and, where the
pixels are not turned, the Orientation that shows them upright
(files.kept_exif); GPS, camera details, XMP, comments, IPTC and any other
metadata go.

The pixels are never touched, so neither the AI's input nor detection
accuracy changes:

  - JPEG: its segments are copied as they are except the metadata ones
    (APP1 EXIF and XMP, APP2 other than the colour profile, APP3-APP13,
    APP15, comments); one small APP1 with the kept EXIF goes in. Nothing is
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
  - HEIC/HEIF: rewritten in place, the same length: each EXIF item's bytes
    become the kept EXIF padded with zeros, each XMP item an empty XMP
    packet padded with spaces, other "mime" items zeros. The picture's
    coded data and every box are the same bytes.

A file none of those can clean (an unsupported HEIF layout, a TIFF or GIF
under a photo's name...) is replaced by a clean re-encode -- a JPEG at
REENCODE_QUALITY, turned upright, only the date kept, named .jpg -- never
kept with its metadata. Only a file Pillow can't open at all (not a picture
any part of this system can show), one over MAX_PHOTO_PIXELS (never decoded
here), or one that waited too long for a decode slot is left as it is. A
photo is never refused for its metadata. Failures are logged by their kind
only: no file name, no metadata.

Old photos already stored are not touched (the owner deferred that).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import zlib
from pathlib import Path

from PIL import Image

from app.storage import files

logger = logging.getLogger(__name__)

# A re-encode (only when the file can't be cleaned as it is): high, since it
# replaces the original.
REENCODE_QUALITY = 95

_ORIENTATION = 0x0112
_XMP_ORIENTATION = re.compile(rb'tiff:Orientation(="|>)([0-9])')
# The most text a PNG text chunk may inflate to here (Pillow's own limit
# for one chunk is 1 MB): a zip bomb in a zTXt is read no further.
_MAX_TEXT = 1024 * 1024


class _CantClean(Exception):
    """This file can't be cleaned as it is; args[0] is the kind, for the log."""


def _kept(exif_payloads: list[bytes], xmps: list[bytes]) -> bytes | None:
    """The kept EXIF (files.kept_exif) from what the file carried: its first
    EXIF block for the date and the Orientation, and -- as Pillow's getexif
    does when the EXIF has no Orientation -- its (last) XMP's
    tiff:Orientation, so the photo shows as before."""
    exif = Image.Exif()
    if exif_payloads:
        try:
            exif.load(exif_payloads[0])
        except Exception:
            exif = Image.Exif()
    try:
        orientation = exif.get(_ORIENTATION)
    except Exception:
        orientation = None
    if orientation is None:
        for xmp in xmps[-1:]:
            match = _XMP_ORIENTATION.search(xmp)
            if match:
                orientation = int(match[2])
    return files.kept_exif(exif, orientation)


def _tiff(kept: bytes | None) -> bytes | None:
    """The kept EXIF without its b"Exif\\0\\0" (PNG's eXIf, WebP's EXIF)."""
    if kept and kept.startswith(b"Exif\x00\x00"):
        return kept[6:]
    return kept


# ------------------------------------------------------------------- JPEG

_XMP_ID = b"http://ns.adobe.com/xap/1.0/\x00"


def _scan_end(data: bytes, pos: int) -> int:
    """Where a scan's compressed data, starting at pos, ends: at the next
    marker that isn't a stuffed 0xFF00 or a restart marker (or the end of
    the file, cut off)."""
    n = len(data)
    while True:
        j = data.find(b"\xff", pos)
        if j < 0 or j + 1 >= n:
            return n
        following = data[j + 1]
        if following == 0x00 or 0xD0 <= following <= 0xD7:
            pos = j + 2
        elif following == 0xFF:
            pos = j + 1  # a fill byte: the marker follows
        else:
            return j


def _clean_jpeg(data: bytes) -> bytes:
    n = len(data)
    kept: list[tuple[int, bytes]] = []  # (marker, bytes), in order
    exifs: list[bytes] = []
    xmps: list[bytes] = []
    pos = 2
    while pos < n:
        if data[pos] != 0xFF:
            # Stray bytes between segments: kept as they are (a decoder
            # skips them to the next marker, as this does).
            nxt = data.find(b"\xff", pos)
            kept.append((-2, data[pos:] if nxt < 0 else data[pos:nxt]))
            if nxt < 0:
                break
            pos = nxt
            continue
        while pos + 1 < n and data[pos + 1] == 0xFF:
            pos += 1  # fill bytes before a marker
        if pos + 1 >= n:
            break
        marker = data[pos + 1]
        if marker == 0xD9:  # EOI: the main picture ends here; nothing after it is kept
            kept.append((marker, b"\xff\xd9"))
            break
        if marker in (0x00, 0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            kept.append((marker, data[pos:pos + 2]))  # no length: kept as it is
            pos += 2
            continue
        end = pos + 2 + int.from_bytes(data[pos + 2:pos + 4], "big")
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            if end > n:
                break  # metadata cut off: dropped, and nothing follows it
            payload = data[pos + 4:end]
            if marker == 0xE1:
                if payload.startswith(b"Exif\x00\x00"):
                    exifs.append(payload)
                elif payload.startswith(_XMP_ID):
                    xmps.append(payload[len(_XMP_ID):])
            elif (marker == 0xE0  # JFIF
                  or (marker == 0xE2 and payload.startswith(b"ICC_PROFILE\x00"))  # the colour profile
                  or (marker == 0xEE and payload.startswith(b"Adobe"))):  # how the colours are coded
                kept.append((marker, data[pos:end]))
            pos = end
            continue
        # The frame, its tables, a scan header...: kept as they are (all of
        # the rest when the file is cut off inside one).
        kept.append((marker, data[pos:end]))
        if end >= n:
            break
        pos = end
        if marker == 0xDA:  # a scan: its compressed data follows
            stop = _scan_end(data, pos)
            kept.append((-1, data[pos:stop]))
            pos = stop
    new_exif = _kept(exifs, xmps)
    at = 0
    while at < len(kept) and kept[at][0] == 0xE0:
        at += 1  # after JFIF, as Pillow writes it
    if new_exif:
        kept.insert(at, (0xE1, b"\xff\xe1" + (len(new_exif) + 2).to_bytes(2, "big") + new_exif))
    return b"\xff\xd8" + b"".join(part for _, part in kept)


# -------------------------------------------------------------------- PNG

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# What draws the picture: its header, palette, data and end; its colour
# space, transparency, background and pixel size; APNG's frames.
_PNG_KEEP = {
    b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"cHRM", b"gAMA", b"iCCP", b"sBIT", b"sRGB", b"cICP",
    b"mDCV", b"mDCv", b"cLLI", b"cLLi", b"bKGD", b"hIST", b"pHYs", b"acTL", b"fcTL", b"fdAT",
}


def _inflate(data: bytes) -> bytes:
    return zlib.decompressobj().decompress(data, _MAX_TEXT)


def _png_text(ctype: bytes, body: bytes) -> tuple[bytes, bytes]:
    """(keyword, text) of a tEXt, zTXt or iTXt chunk; text as bytes."""
    keyword, _, rest = body.partition(b"\x00")
    if ctype == b"tEXt":
        return keyword, rest
    if ctype == b"zTXt":
        return keyword, _inflate(rest[1:])
    compressed = rest[:1] == b"\x01"
    rest = rest[2:]
    _language, _, rest = rest.partition(b"\x00")
    _translated, _, text = rest.partition(b"\x00")
    return keyword, _inflate(text) if compressed else text


def _png_chunk(ctype: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(ctype + body) & 0xFFFFFFFF
    return len(body).to_bytes(4, "big") + ctype + body + crc.to_bytes(4, "big")


def _clean_png(data: bytes) -> bytes:
    n = len(data)
    kept: list[bytes] = []
    exifs: list[bytes] = []
    raw_profiles: list[bytes] = []
    xmps: list[bytes] = []
    pos = 8
    while pos + 8 <= n:
        length = int.from_bytes(data[pos:pos + 4], "big")
        ctype = data[pos + 4:pos + 8]
        end = pos + 12 + length
        if ctype in _PNG_KEEP:
            kept.append(data[pos:end])  # cut off: what there is, as it is
            pos = end
            if ctype == b"IEND":
                break
            continue
        if end > n:
            break  # metadata cut off: dropped, and nothing follows it
        body = data[pos + 8:pos + 8 + length]
        try:
            if ctype == b"eXIf":
                exifs.append(body)
            elif ctype in (b"tEXt", b"zTXt", b"iTXt"):
                keyword, text = _png_text(ctype, body)
                if keyword == b"Raw profile type exif":  # ImageMagick's; Pillow reads it when there's no eXIf
                    raw_profiles.append(bytes.fromhex("".join(text.decode("latin-1").split("\n")[3:])))
                elif keyword == b"XML:com.adobe.xmp":
                    xmps.append(text)
        except (ValueError, zlib.error):
            pass  # unreadable: dropped all the same
        pos = end
    if not kept or not kept[0][4:8] == b"IHDR":
        raise _CantClean("png-no-header")
    tiff = _tiff(_kept(exifs + raw_profiles, xmps))
    if tiff:
        kept.insert(1, _png_chunk(b"eXIf", tiff))  # before the pixels, where Pillow reads it
    return _PNG_SIGNATURE + b"".join(kept)


# ------------------------------------------------------------------- WebP

_WEBP_KEEP = {b"VP8X", b"ICCP", b"ANIM", b"ANMF", b"ALPH", b"VP8 ", b"VP8L"}
_VP8X_EXIF, _VP8X_XMP = 0x08, 0x04


def _webp_chunk(fourcc: bytes, payload: bytes) -> bytes:
    return fourcc + len(payload).to_bytes(4, "little") + payload + (b"\x00" if len(payload) % 2 else b"")


def _clean_webp(data: bytes) -> bytes:
    n = len(data)
    riff_end = min(n, 8 + int.from_bytes(data[4:8], "little"))
    chunks: list[tuple[bytes, bytes]] = []  # (fourcc, the whole chunk)
    exifs: list[bytes] = []
    xmps: list[bytes] = []
    pos = 12
    while pos + 8 <= riff_end:
        fourcc = data[pos:pos + 4]
        size = int.from_bytes(data[pos + 4:pos + 8], "little")
        end = pos + 8 + size + (size & 1)
        if fourcc in _WEBP_KEEP:
            chunks.append((fourcc, data[pos:min(end, riff_end)]))
            pos = end
            continue
        if end > riff_end + 1:  # metadata cut off (the last pad byte may be missing)
            break
        if fourcc == b"EXIF":
            exifs.append(data[pos + 8:pos + 8 + size])
        elif fourcc == b"XMP ":
            xmps.append(data[pos + 8:pos + 8 + size])
        pos = end
    if not chunks or chunks[0][0] not in (b"VP8X", b"VP8 ", b"VP8L"):
        raise _CantClean("webp-no-image")
    if chunks[0][0] != b"VP8X":
        # The simple format: one picture chunk, no room for metadata.
        body = chunks[0][1]
    else:
        vp8x = bytearray(chunks[0][1])
        if len(vp8x) < 18:
            raise _CantClean("webp-short-header")
        tiff = _tiff(_kept(exifs, xmps))
        vp8x[8] &= ~(_VP8X_EXIF | _VP8X_XMP) & 0xFF
        if tiff:
            vp8x[8] |= _VP8X_EXIF
        body = bytes(vp8x) + b"".join(chunk for _, chunk in chunks[1:])
        if tiff:
            body += _webp_chunk(b"EXIF", tiff)
    return b"RIFF" + (len(body) + 4).to_bytes(4, "little") + b"WEBP" + body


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


def _heif_items(data: bytes, start: int, end: int) -> dict[int, tuple[bytes, bytes, bytes]]:
    """iinf: {item id: (item type, content type, content encoding)}. An old
    (version 0/1) entry has no type: "mime" when its content type is XML."""
    version = data[start]
    pos = start + 4 + (2 if version == 0 else 4)
    items = {}
    for btype, _box, body, box_end in _boxes(data, pos, end):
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
    """iloc: {item id: (construction method, data reference, [(offset, length)...])}."""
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
    count = read(2 if version < 2 else 4)
    out = {}
    for _ in range(count):
        item_id = read(2 if version < 2 else 4)
        method = read(2) & 0x0F if version in (1, 2) else 0
        reference = read(2)
        base = read(base_offset_size)
        extents = []
        for _ in range(read(2)):
            read(index_size)
            offset = read(offset_size)
            extents.append((base + offset, read(length_size)))
        out[item_id] = (method, reference, extents)
    return out


def _clean_heif(data: bytes) -> bytes:
    n = len(data)
    meta = next((box for box in _boxes(data, 0, n) if box[0] == b"meta"), None)
    if meta is None:
        raise _CantClean("heif-no-meta")
    children = {btype: (body, end) for btype, _start, body, end in _boxes(data, meta[2] + 4, meta[3])}
    if b"iinf" not in children or b"iloc" not in children:
        raise _CantClean("heif-no-items")
    items = _heif_items(data, *children[b"iinf"])
    where = _heif_locations(data, *children[b"iloc"])
    idat = children.get(b"idat", (None, None))[0]

    def spans(item_id: int) -> list[tuple[int, int]]:
        method, reference, extents = where.get(item_id, (0, 0, []))
        if reference != 0 or method not in (0, 1) or (method == 1 and idat is None):
            raise _CantClean("heif-item-location")
        base = idat if method == 1 else 0
        out = []
        for offset, length in extents:
            if length == 0:
                raise _CantClean("heif-item-location")
            first, last = base + offset, min(base + offset + length, n)  # a cut-off file: what there is
            if first < last:
                out.append((first, last))
        return out

    out = bytearray(data)

    def put(item_id: int, new: bytes) -> None:
        at = 0
        for first, last in spans(item_id):
            out[first:last] = new[at:at + last - first]
            at += last - first

    # What each item is to us: EXIF (rewritten to the kept EXIF), XMP (an
    # empty packet) or other metadata (zeros). Pictures -- the coded image,
    # its tiles, thumbnails, depth and gain maps -- and a "mime" item that
    # is an image are left as they are.
    jobs: dict[int, str] = {}
    for item_id, (item_type, content_type, encoding) in items.items():
        if item_type == b"Exif":
            jobs[item_id] = "exif"
        elif item_type == b"mime" and not content_type.lower().startswith(b"image/"):
            if encoding:
                raise _CantClean("heif-encoded-mime")  # a reader would try to inflate what is written here
            jobs[item_id] = "xmp" if _is_xml(content_type) else "other"
    xmps = [b"".join(data[a:b] for a, b in spans(i)) for i, job in jobs.items() if job == "xmp"]
    for item_id, job in jobs.items():
        old = b"".join(data[a:b] for a, b in spans(item_id))
        if not old:
            continue  # no data in this file: nothing to clean
        if job == "exif":
            # 4 bytes: how far after them the TIFF header is (Pillow-heif's
            # reading: an offset past the end means right after them).
            skip = 4 + int.from_bytes(old[:4], "big") if len(old) >= 4 else len(old)
            if skip >= len(old) - 4:
                skip = min(4, len(old))
            kept = _kept([old[skip:]] if skip < len(old) else [], xmps) or Image.Exif().tobytes()
            new = b"\x00\x00\x00\x06" + kept  # Apple's layout: b"Exif\0\0", then the TIFF data
        elif job == "xmp":
            room = len(old) - len(_EMPTY_XMP_HEAD) - len(_EMPTY_XMP_TAIL)
            new = _EMPTY_XMP_HEAD + b" " * room + _EMPTY_XMP_TAIL if room >= 0 else b" " * len(old)
        else:
            new = b""
        if len(new) > len(old):
            raise _CantClean("heif-exif-grows")
        put(item_id, new + b"\x00" * (len(old) - len(new)))
    return bytes(out)


def _is_xml(content_type: bytes) -> bool:
    return b"xml" in content_type.lower() or b"xmp" in content_type.lower()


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


def clean_bytes(data: bytes) -> bytes:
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


def _write(path: Path, data: bytes) -> None:
    """Beside it, then moved into place: a failure leaves the file whole."""
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.meta.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _reencode(path: Path) -> Path:
    """The fallback: a JPEG at REENCODE_QUALITY, turned upright by its EXIF
    (as the thumbnail and preview are), its colour profile kept, of its EXIF
    only the date (files.kept_exif), named .jpg (a .jpeg keeps its name),
    the file as sent removed. The file as it is (with a warning) when it
    can't be: Pillow can't open it, over MAX_PHOTO_PIXELS (never decoded
    here), or no decode slot in time."""
    from PIL import ImageOps

    if files.too_large_to_process(path):
        logger.warning("Photo metadata: a photo too large to re-encode was left as it is")
        return path
    dest = path if path.suffix.lower() in (".jpg", ".jpeg") else path.with_suffix(".jpg")
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.{threading.get_ident()}.meta.tmp")
    try:
        with files._decode_slot(), Image.open(path) as im:
            kept = files.kept_exif(im.getexif())
            icc_profile = im.info.get("icc_profile")
            out = ImageOps.exif_transpose(im)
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
        return dest
    except Exception as exc:
        logger.warning("Photo metadata: a photo couldn't be re-encoded either (%s); left as it is",
                       type(exc).__name__)
        return path
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def strip_metadata(path, *, reencode: bool = True) -> Path:
    """Cleans the photo at `path` in place (see the module's docstring):
    of its metadata only the date taken and, where its pixels aren't
    turned, its Orientation. Returns its path -- a new one (.jpg) only when
    it had to be re-encoded. Never raises; a file that is clean already is
    not written. reencode=False: a file that can't be cleaned as it is is
    left alone (the public bot's download, before its format is checked:
    nothing there decodes a stranger's file in a format it doesn't take,
    review H4). Blocking work: never on an event loop."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        logger.warning("Photo metadata: the file couldn't be read (%s)", type(exc).__name__)
        return path
    try:
        cleaned = clean_bytes(data)
    except _CantClean as exc:
        if not reencode:
            logger.info("Photo metadata: a file couldn't be cleaned as it is (%s); left for later", exc.args[0])
            return path
        logger.warning("Photo metadata: a file couldn't be cleaned as it is (%s); storing a clean re-encode",
                       exc.args[0])
        return _reencode(path)
    if cleaned != data:
        try:
            _write(path, cleaned)
        except OSError as exc:
            logger.warning("Photo metadata: the cleaned photo couldn't be written (%s)", type(exc).__name__)
    return path
