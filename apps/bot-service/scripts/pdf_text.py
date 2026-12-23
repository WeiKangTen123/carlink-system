"""The text of a PDF that Chromium printed (render_pdf), line by line, for
tests. Not a test itself. Standard library only: the api's lock has no PDF
reader (PyMuPDF is optional in test_report_render), and a test that reads
back what the firm receives must also run on CI.

    from pdf_text import pdf_lines
    pages = pdf_lines("report.pdf")   # [[line, ...] per page], top to bottom

What Chromium's PDF writer (Skia) makes, and nothing more: plain objects
(no object streams), FlateDecode content streams, fonts with a ToUnicode
map -- Type0 (two-byte codes, a /W widths array) or simple (one-byte
codes, /Widths). The text runs of a page are put in
reading order -- top to bottom, then left to right. Skia starts a new run at
every kerning pair ("T" "otal", "51" "1.07" -- Arial kerns "11"), so two runs
are joined as one word when the second starts where the first ends (by the
font's glyph widths), and with a space otherwise: a table's cells come out
apart, "511.07" whole. Words are still best compared without their spaces
(squash()).
"""
from __future__ import annotations

import re
import zlib
from pathlib import Path

_OBJECT = re.compile(rb"(?<![0-9])(\d+) 0 obj\b")
_NUMBER = re.compile(rb"[-+]?(?:\d+\.?\d*|\.\d+)")
_TOKEN = re.compile(rb"<[0-9A-Fa-f\s]*>|\[|\]|/[^\s/\[\]<>()]+|[-+]?(?:\d+\.?\d*|\.\d+)|[A-Za-z*'\"]+")
# Runs whose baselines are this close (in points) are one line.
SAME_LINE = 1.5
# A run that starts less than this much of the font size after the last one
# ends is the same word (a kerning pair moves a glyph by a few hundredths of
# the font size; a space is about a quarter of it).
SAME_WORD = 0.12
UNKNOWN = "�"


def _objects(data: bytes) -> dict[int, bytes]:
    out = {}
    for m in _OBJECT.finditer(data):
        end = data.find(b"endobj", m.end())
        out[int(m.group(1))] = data[m.end():end if end >= 0 else len(data)]
    return out


def _head(body: bytes) -> bytes:
    """An object's dictionary, without its stream."""
    at = body.find(b"stream")
    return body if at < 0 else body[:at]


def _stream(body: bytes) -> bytes:
    head = _head(body)
    start = body.find(b"stream") + len(b"stream")
    if body[start:start + 2] == b"\r\n":
        start += 2
    elif body[start:start + 1] in (b"\n", b"\r"):
        start += 1
    length = re.search(rb"/Length (\d+)", head)
    raw = body[start:start + int(length.group(1))] if length else body[start:body.rfind(b"endstream")]
    return zlib.decompress(raw) if b"/FlateDecode" in head else raw


def _utf16(hex_text: bytes) -> str:
    return bytes.fromhex(hex_text.decode()).decode("utf-16-be", errors="replace")


def _to_unicode(cmap: bytes) -> dict[int, str]:
    """A ToUnicode CMap's bfchar and bfrange entries: glyph code -> text."""
    out: dict[int, str] = {}
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", cmap, re.S):
        for code, text in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
            out[int(code, 16)] = _utf16(text)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", cmap, re.S):
        for lo, hi, rest in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])", block):
            codes = range(int(lo, 16), int(hi, 16) + 1)
            if rest.startswith(b"["):
                for code, text in zip(codes, re.findall(rb"<([0-9A-Fa-f]*)>", rest)):
                    out[code] = _utf16(text)
            else:
                first = _utf16(rest[1:-1])
                for k, code in enumerate(codes):
                    out[code] = first[:-1] + chr(ord(first[-1]) + k) if first else ""
    return out


def _widths(cid_font: bytes) -> tuple[dict[int, float], float]:
    """A CIDFont's /W array (c [w ...] or c_first c_last w) and its /DW."""
    widths: dict[int, float] = {}
    default = re.search(rb"/DW ([\d.]+)", cid_font)
    w = re.search(rb"/W \[(.*)\]", cid_font, re.S)
    tokens = re.findall(rb"\[[^\]]*\]|[\d.]+", w.group(1) if w else b"")
    i = 0
    while i < len(tokens):
        first = int(float(tokens[i]))
        if i + 1 < len(tokens) and tokens[i + 1].startswith(b"["):
            for k, value in enumerate(re.findall(rb"[\d.]+", tokens[i + 1])):
                widths[first + k] = float(value)
            i += 2
        elif i + 2 < len(tokens):
            for code in range(first, int(float(tokens[i + 1])) + 1):
                widths[code] = float(tokens[i + 2])
            i += 3
        else:
            break
    return widths, float(default.group(1)) if default else 1000.0


def _simple_widths(font: bytes) -> tuple[dict[int, float], float]:
    """A simple font's /FirstChar and /Widths, in 1/1000 of the font size (a
    Type3 font's by its /FontMatrix)."""
    first = re.search(rb"/FirstChar (\d+)", font)
    listed = re.search(rb"/Widths \[([^\]]*)\]", font)
    matrix = re.search(rb"/FontMatrix \[\s*([-\d.]+)", font)
    scale = float(matrix.group(1)) * 1000 if matrix else 1.0
    values = [float(v) * scale for v in re.findall(rb"[-\d.]+", listed.group(1))] if listed else []
    start = int(first.group(1)) if first else 0
    return {start + k: v for k, v in enumerate(values)}, 0.0


def _times(a: list[float], b: list[float]) -> list[float]:
    """The affine matrix a then b ([a b c d e f], as PDF writes them)."""
    return [a[0] * b[0] + a[1] * b[2], a[0] * b[1] + a[1] * b[3],
            a[2] * b[0] + a[3] * b[2], a[2] * b[1] + a[3] * b[3],
            a[4] * b[0] + a[5] * b[2] + b[4], a[4] * b[1] + a[5] * b[3] + b[5]]


def _runs(content: bytes, fonts: dict) -> list[tuple[float, float, float, float, str]]:
    """(y, x where it starts, x where it ends, font size, text) of every text
    run, in page coordinates (points)."""
    runs = []
    ctm, saved = [1.0, 0, 0, 1.0, 0, 0], []
    tm = line = [1.0, 0, 0, 1.0, 0, 0]
    glyphs, widths, default_width, size, digits_per_code = {}, {}, 1000.0, 1.0, 4
    operands: list[bytes] = []
    for token in _TOKEN.findall(content):
        if token[:1] in b"<[]/" or _NUMBER.fullmatch(token):
            operands.append(token)
            continue
        op = token.decode()
        if op == "q":
            saved.append(ctm)
        elif op == "Q":
            ctm = saved.pop() if saved else ctm
        elif op == "cm" and len(operands) >= 6:
            ctm = _times([float(x) for x in operands[-6:]], ctm)
        elif op == "BT":
            tm = line = [1.0, 0, 0, 1.0, 0, 0]
        elif op == "Tf" and len(operands) >= 2:
            glyphs, widths, default_width, digits_per_code = fonts.get(operands[-2].decode()[1:], ({}, {}, 1000.0, 4))
            size = float(operands[-1])
        elif op == "Tm" and len(operands) >= 6:
            tm = line = [float(x) for x in operands[-6:]]
        elif op in ("Td", "TD") and len(operands) >= 2:
            tm = line = _times([1.0, 0, 0, 1.0, float(operands[-2]), float(operands[-1])], line)
        elif op in ("Tj", "TJ"):
            text, advance = "", 0.0
            for operand in operands:
                if operand.startswith(b"<"):
                    digits = re.sub(rb"\s", b"", operand[1:-1]).decode()
                    for i in range(0, len(digits), digits_per_code):
                        code = int(digits[i:i + digits_per_code], 16)
                        text += glyphs.get(code, UNKNOWN)
                        advance += widths.get(code, default_width)
                elif _NUMBER.fullmatch(operand):
                    advance -= float(operand)  # a TJ adjustment, in 1/1000 of the font size
            where = _times(tm, ctm)
            scale = (where[0] ** 2 + where[1] ** 2) ** 0.5
            runs.append((where[5], where[4], where[4] + advance / 1000 * size * scale, size * scale, text))
        operands = []
    return runs


def _join(runs: list[tuple[float, float, float, str]]) -> str:
    """One line's runs, left to right: a run that starts where the last one
    ended is the same word."""
    out, last_end = "", None
    for start, end, size, text in sorted(runs):
        if last_end is not None and start - last_end > SAME_WORD * size:
            out += " "
        out += text
        last_end = end
    return " ".join(out.split())


def pdf_lines(path) -> list[list[str]]:
    """Each page's text lines, top to bottom."""
    data = Path(path).read_bytes()
    objects = _objects(data)
    root = next(n for n, body in objects.items() if b"/Type /Pages" in _head(body) and b"/Kids" in body)
    kids = re.search(rb"/Kids \[(.*?)\]", objects[root], re.S).group(1)
    pages = []
    for page in (int(n) for n in re.findall(rb"(\d+) 0 R", kids)):
        head = _head(objects[page])
        fonts = {}
        font_dict = re.search(rb"/Font <<(.*?)>>", head, re.S)
        for name, ref in re.findall(rb"/(\w+) (\d+) 0 R", font_dict.group(1) if font_dict else b""):
            font = _head(objects[int(ref)])
            cmap = re.search(rb"/ToUnicode (\d+) 0 R", font)
            glyphs = _to_unicode(_stream(objects[int(cmap.group(1))])) if cmap else {}
            descendant = re.search(rb"/DescendantFonts \[\s*(\d+) 0 R", font)
            if descendant:  # Type0: two-byte codes, widths in the CIDFont
                fonts[name.decode()] = (glyphs, *_widths(_head(objects[int(descendant.group(1))])), 4)
            else:  # a simple font (TrueType, Type3): one-byte codes
                fonts[name.decode()] = (glyphs, *_simple_widths(font), 2)
        contents = re.search(rb"/Contents (?:\[(.*?)\]|(\d+) 0 R)", head, re.S)
        refs = re.findall(rb"(\d+) 0 R", contents.group(1)) if contents.group(1) else [contents.group(2)]
        content = b"\n".join(_stream(objects[int(ref)]) for ref in refs)
        lines: dict[float, list[tuple[float, float, float, str]]] = {}
        for y, start, end, size, text in _runs(content, fonts):
            key = next((k for k in lines if abs(k - y) < SAME_LINE), y)
            lines.setdefault(key, []).append((start, end, size, text))
        # PDF's y grows upwards: the top line has the largest.
        pages.append([_join(lines[y]) for y in sorted(lines, reverse=True)])
    return pages


def squash(text: str) -> str:
    """Text without any whitespace: "Total for Spare Parts" -> "TotalforSpareParts"."""
    return "".join(text.split())
