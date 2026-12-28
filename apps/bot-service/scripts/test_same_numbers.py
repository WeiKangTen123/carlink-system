"""Same numbers everywhere: the API, the Excel workbook and the PDF (QA plan
20 Dec 2026, G4: nothing checked that they agree).

    python scripts/test_same_numbers.py

Made-up cases go in through the API, the way the case page saves them
(POST /reports, then PUT /reports/{id}/annex-a, /annex-b and /annex-c), and
each one is read back three ways:

  API    GET /reports/{id}: each line's W/shop Est. and Adjusted Cost, and
         the totals the API keeps (annex_a / annex_b total_*, annex_c
         workshop_total / adjusted_total, agreed_lump_sum). The case page
         shows these figures, and its letter adds them up the same way
         (dashboard lib/annexRows.sumRows);
  Excel  GET /reports/{id}/download.xlsx, read with openpyxl: every money
         cell (number format #,##0.00) row by row, the letter's figures on
         sheet Annex C, and whether each column adds up to its total;
  PDF    GET /reports/{id}/download, printed by Chromium as in production
         and read back as text (scripts/pdf_text.py): every figure on the
         Annex A and Annex B pages, in reading order, and the letter's.

Each of the three is held against the firm's sums done by hand (Decimal,
half a cent rounds up): every line's estimate as printed, to the cent;
adjusted = printed estimate x (1 - discount), 0% on an S/Nett line; each
total the sum of its lines as printed; and every figure that isn't 0
printed. Money labels (L1): the tables' money columns say "($)", every
figure in the letter has "S$" before it, and "RM", "SGD" or "MYR" appear
nowhere. Every line's name or job is in both files. The PDF's "Summary"
heading shares its page with the Summary table, never alone at a page
foot (cases jobs_38 and jobs_42: 38 and 42 labour jobs, review #149 R2-L2).

Known differences (QA results, plans/2026-12-20-qa/results/Q1.md) print as
KNOWN and don't fail the run; a known one that no longer shows fails it,
so the fix takes its line out of KNOWN.

Offline: a temporary database, storage and secrets folder; Gemini replaced
by a stub that fails the test if called; every outside connection refused.
Without Chromium (playwright install chromium) the PDF third is skipped,
except on CI (CI=true), where that fails. Every plate, name and price here
is made up.
"""
import os
import re
import socket
import sys
import tempfile
import time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from fake_secrets import fake_google_key

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="backslashreplace")
    except (AttributeError, ValueError):
        pass
_tmp = Path(tempfile.mkdtemp(prefix="same-numbers-test-"))
(_tmp / "storage").mkdir()
os.environ["STORAGE_DIR"] = str((_tmp / "storage").resolve())
os.environ["SECRETS_DIR"] = str((_tmp / "secrets").resolve())
os.environ["DATABASE_URL"] = f"sqlite:///{(_tmp / 'test.db').as_posix()}"
os.environ["GEMINI_API_KEY"] = fake_google_key("SyFakeCompanyKeyForSameNumbers000001")
os.environ["RUN_BACKGROUND_CLEANUP"] = "false"
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["MIN_FREE_DISK_GB"] = "0"

_real_connect = socket.socket.connect


def _offline_connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else address
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ConnectionRefusedError(f"test is offline: refused a connection to {address!r}")
    return _real_connect(sock, address)


socket.socket.connect = _offline_connect

import app.ai.structured as structured  # noqa: E402


def _no_gemini(key=None):
    raise AssertionError("Gemini was called")


structured.get_client = _no_gemini

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from app.api.main import app  # noqa: E402
from auth_helpers import sign_in  # noqa: E402
from pdf_text import pdf_lines, squash  # noqa: E402

CENT = Decimal("0.01")
MONEY = re.compile(r"(?<![\d,.])\d{1,3}(?:,\d{3})*\.\d{2}(?!\d)")
MONEY_FORMAT = "#,##0.00"
NOT_ASSESSED = "(not yet assessed)"
TO_BE_AGREED = "(to be agreed)"
# The letter's figures, read from its text with the spaces taken out (the
# PDF cuts words at kerning pairs; the workbook wraps lines at 100).
_FIGURE = r"(S\$\d{1,3}(?:,\d{3})*\.\d{2}|\(notyetassessed\)|\(tobeagreed\))"
LETTER = (
    ("estimate", re.compile(r"estimatedrepaircostis" + _FIGURE)),
    ("adjusted", re.compile(r"adjusteditto" + _FIGURE)),
    ("lump sum", re.compile(r"contractlumpsumof" + _FIGURE)),
    ("days", re.compile(r"periodof(\d+|\(tobeagreed\))workingdays")),
)
BARE_FIGURE = re.compile(r"(?<!S\$)(?<![\d,.])\d{1,3}(?:,\d{3})*\.\d{2}(?!\d)")
OTHER_CURRENCY = re.compile(r"\bRM\s?\d|\d\s?RM\b|\bSGD\b|\bMYR\b")
ON_CI = os.environ.get("CI", "").lower() == "true"

FAILS: list[str] = []
KNOWN_SEEN: list[str] = []


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        print(f"    ok   {label}")
    else:
        FAILS.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def cents(value) -> Decimal:
    """A figure to the cent, half a cent up, from its decimal text (so 1.005
    is 1.01, as a person or Excel works it, not 1.00 as the float 1.005 is)."""
    return Decimal(repr(float(value or 0))).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(value: Decimal) -> str:
    return f"{value:,.2f}"


# ------------------------------------------------------------------ cases

def line(name, est, disc=0.2, *, nett=False, qty=1, qty_text=None, condition="Damaged", action=""):
    return {"part_name": name, "workshop_est": est, "discount_pct": 0.0 if nett else disc, "is_net_item": nett,
            "qty": qty, "qty_text": qty_text, "condition": condition, "action": action}


def job(description, est, adjusted):
    return {"description": description, "workshop_est": est, "adjusted_cost": adjusted}


CASES = [
    {
        "key": "ordinary",
        "why": "List and S/Nett lines mixed in the order sent, 20% / 15% / 100% (Repair), a '1set' qty, "
               "an unpriced line, a labour line disallowed in full",
        "plate": "TST 2101 A",
        "lines": [
            line("Front bumper", 1250.00),
            line("Bumper clips", 45.60, nett=True, qty=10),
            line("Bonnet", 2480.50),
            line("Headlamp LH", 1999.99, 0.15),
            line("Radiator support", 640.00, qty_text="1set"),
            line("Front fender LH", 380.00, 1.0, condition="Repair", action="Repair"),
            line("Sealant", 28.00, nett=True, qty_text="1set"),
            line("Grille emblem", 0.0),
        ],
        "labour": [
            job("To remove and refit front bumper", 450.00, 400.00),
            job("To respray front section", 1800.00, 1500.00),
            job("To repair front fender LH", 120.00, 0.0),
        ],
        "lump": 7800.00, "days": 7,
        "known": {},
    },
    {
        "key": "big",
        "why": "five-figure lines and six-figure totals (thousands separators)",
        "plate": "TST 2102 B",
        "lines": [
            line("Engine assembly", 23456.78),
            line("Gearbox assembly", 18765.43, 0.1),
            line("Front axle", 9999.99, 0.3),
            line("Rear axle", 12345.67),
            line("Bolts and nuts", 1234.56, nett=True),
        ],
        "labour": [job("To overhaul engine and gearbox", 12345.67, 10987.65)],
        "lump": 98765.43, "days": 30,
        "known": {},
    },
    {
        "key": "towing",
        "why": "priced parts, and labour only a line the surveyor allowed that the workshop never quoted "
               "(towing: an adjusted cost, no estimate)",
        "plate": "TST 2103 C",
        "lines": [line("Rear bumper", 800.00)],
        "labour": [job("Towing to workshop", 0.0, 150.00)],
        "lump": 750.00, "days": 3,
        "known": {},
    },
    {
        "key": "towing_only",
        "why": "towing allowed and nothing quoted: every estimate 0, an adjusted total of 150.00",
        "plate": "TST 2104 D",
        "lines": [line("Rear bumper", 0.0)],
        "labour": [job("Towing to workshop", 0.0, 150.00)],
        "lump": 0, "days": 0,
        "known": {},
    },
    {
        "key": "typed_cents",
        "why": "W/shop Est. typed with three decimals (a page from before QA-G4-2 sent 33.333 as typed); "
               "labour and the lump sum on an exact half cent (100.005, 90.005, 150.005)",
        "plate": "TST 2105 E",
        "lines": [line("Door trim clip A", 33.333), line("Door trim clip B", 33.333), line("Door trim clip C", 33.333)],
        "labour": [job("To fit door trim", 100.005, 90.005)],
        "lump": 150.005, "days": 1,
        "known": {},
    },
    {
        "key": "half_cents",
        "why": "10%, 15% and 30% (on the case page's list) on estimates where the adjusted cost is an exact half cent",
        "plate": "TST 2106 F",
        "lines": [
            line("Wing mirror RH", 128.70, 0.15),
            line("Tail lamp RH", 250.10, 0.15),
            line("Side moulding", 18.15, 0.3),
            line("Mud flap", 24.45, 0.1),
            line("Number plate lamp", 2.45, 0.1),
        ],
        "labour": [job("To fit rear parts", 300.00, 250.00)],
        "lump": 600.00, "days": 2,
        "known": {},
    },
    {
        "key": "nothing_priced",
        "why": "unpriced lines, no labour, no lump sum: no figure anywhere, the letter says so",
        "plate": "TST 2107 G",
        "lines": [line("Rear bumper", 0.0), line("Boot lid", 0.0)],
        "labour": [],
        "lump": 0, "days": 0,
        "known": {},
    },
    {
        "key": "many_lines",
        "why": "45 Annex A lines over several PDF pages, 6 labour lines: no line dropped, totals over pages",
        "plate": "TST 2108 H",
        "lines": [line(f"Test part {i:02d}", round(100 + i * 37.37, 2), nett=i % 9 == 0) for i in range(1, 46)],
        "labour": [job(f"To do test job {i}", 100.0 * i, 90.0 * i) for i in range(1, 7)],
        "lump": 40000.00, "days": 21,
        # 41 one-line parts or more and Annex A runs onto a second page;
        # Chromium repeated a table's <tfoot> on every page it spans
        # (QA-G4-6, fixed: the total prints once, under the last line).
        "known": {},
    },
    {
        "key": "page_full_42",
        "why": "42 one-line parts just fill Annex A's second page: its total stays with the last line (review #149 L1)",
        "plate": "TST 2110 K",
        "lines": [line(f"Fill part {i:02d}", 200.0 + i) for i in range(1, 43)],
        "labour": [job("To fit test parts", 400.00, 350.00), job("To respray test panel", 600.00, 500.00)],
        "lump": 9000.00, "days": 7,
        "known": {},
    },
    {
        "key": "page_full_43",
        "why": "43 one-line parts: as page_full_42, one line more",
        "plate": "TST 2111 L",
        "lines": [line(f"Fill part {i:02d}", 200.0 + i) for i in range(1, 44)],
        "labour": [job("To fit test parts", 400.00, 350.00), job("To respray test panel", 600.00, 500.00)],
        "lump": 9000.00, "days": 7,
        "known": {},
    },
    {
        "key": "many_jobs",
        "why": "50 labour lines: Annex B runs onto a second page, its total printed once under the table (QA-G4-6)",
        "plate": "TST 2109 J",
        "lines": [line("Rear bumper", 800.00)],
        "labour": [job(f"To do test job {i:02d}", 10.0 * i, 9.0 * i) for i in range(1, 51)],
        "lump": 9000.00, "days": 10,
        "known": {},
    },
    {
        "key": "jobs_38",
        "why": "38 labour lines: Annex B just fills its page -- the Summary heading moves with its table to the next "
               "(review #149 R2-L2: it sat alone at the page's foot at 38-42 jobs)",
        "plate": "TST 2112 M",
        "lines": [line("Rear bumper", 800.00), line("Boot lid", 1200.00), line("Tail lamp LH", 300.00)],
        "labour": [job(f"To do test job {i:02d}", 10.0 * i, 9.0 * i) for i in range(1, 39)],
        "lump": 9000.00, "days": 10,
        "known": {},
    },
    {
        "key": "jobs_42",
        "why": "42 labour lines: as jobs_38, the other end of the range",
        "plate": "TST 2113 N",
        "lines": [line("Rear bumper", 800.00)],
        "labour": [job(f"To do test job {i:02d}", 10.0 * i, 9.0 * i) for i in range(1, 43)],
        "lump": 9000.00, "days": 10,
        "known": {},
    },
]


# ------------------------------------------------------------ the layout

def layout(a_rows, a_tot, b_rows, b_tot, c_tot, lump, days) -> dict:
    """The figures as the firm's pages print them, in reading order, from
    (estimate, adjusted) pairs of Decimals: a priced Annex A line its
    estimate and adjusted cost; a labour line each figure that isn't 0;
    a total each figure that isn't 0 -- the adjusted total too when the
    estimates add up to 0 (towing only); the letter's estimate, adjusted
    total (or "(not yet assessed)"), lump sum and days (or "(to be agreed)")."""
    annex_a = [fmt(x) for est, adj in a_rows if est for x in (est, adj)]
    if a_tot[0]:
        annex_a += [fmt(a_tot[0]), fmt(a_tot[1])]

    def either(pair):
        return [fmt(x) for x in pair if x]

    annex_b = [x for pair in b_rows for x in either(pair)] + either(b_tot)
    annex_b += [fmt(a_tot[0]), fmt(a_tot[1])] if a_tot[0] else []
    annex_b += either(b_tot)
    if c_tot[0] or c_tot[1]:
        annex_b += ([fmt(c_tot[0])] if c_tot[0] else []) + [fmt(c_tot[1])]
    letter = [
        f"S${fmt(c_tot[0])}" if c_tot[0] else squash(NOT_ASSESSED),
        f"S${fmt(c_tot[1])}" if c_tot[0] or c_tot[1] else squash(NOT_ASSESSED),
        f"S${fmt(lump)}" if lump > 0 else squash(TO_BE_AGREED),
        str(days) if days > 0 else squash(TO_BE_AGREED),
    ]
    return {"annex_a": annex_a, "annex_b": annex_b, "letter": letter}


def printed_order(rows: list[dict]) -> list[dict]:
    """List Items first, then S/Nett Items (the firm's layout)."""
    return [r for r in rows if not r.get("is_net_item")] + [r for r in rows if r.get("is_net_item")]


def by_hand(case: dict) -> dict:
    a_rows = []
    for r in printed_order(case["lines"]):
        est = cents(r["workshop_est"])
        discount = Decimal(0) if r["is_net_item"] else Decimal(repr(r["discount_pct"]))
        a_rows.append((est, (est * (1 - discount)).quantize(CENT, rounding=ROUND_HALF_UP)))
    b_rows = [(cents(j["workshop_est"]), cents(j["adjusted_cost"])) for j in case["labour"]]
    a_tot = (sum((e for e, _ in a_rows), Decimal(0)), sum((a for _, a in a_rows), Decimal(0)))
    b_tot = (sum((e for e, _ in b_rows), Decimal(0)), sum((a for _, a in b_rows), Decimal(0)))
    c_tot = (a_tot[0] + b_tot[0], a_tot[1] + b_tot[1])
    return layout(a_rows, a_tot, b_rows, b_tot, c_tot, cents(case["lump"]), case["days"])


def from_api(data: dict) -> dict:
    """The same layout from what GET /reports/{id} gives: its lines and the
    totals it keeps (the case page's letter sums the lines the same way)."""
    a, b, c = data.get("annex_a") or {}, data.get("annex_b") or {}, data.get("annex_c") or {}
    a_rows = [(cents(r.get("workshop_est")), cents(r.get("adjusted_cost"))) for r in printed_order(a.get("items") or [])]
    b_rows = [(cents(r.get("workshop_est")), cents(r.get("adjusted_cost"))) for r in b.get("items") or []]
    return layout(
        a_rows, (cents(a.get("total_workshop_est")), cents(a.get("total_adjusted_cost"))),
        b_rows, (cents(b.get("total_workshop_est")), cents(b.get("total_adjusted_cost"))),
        (cents(c.get("workshop_total")), cents(c.get("adjusted_total"))),
        cents(c.get("agreed_lump_sum")), int(c.get("repair_days") or 0),
    )


# ------------------------------------------------------------- the files

def sheet_rows(ws) -> list[list]:
    return [[cell for cell in row] for row in ws.iter_rows()]


def money_cells(ws) -> list[str]:
    """Every money cell, row by row, as Excel shows it (#,##0.00)."""
    return [fmt(cents(c.value)) for row in sheet_rows(ws) for c in row
            if isinstance(c.value, (int, float)) and not isinstance(c.value, bool) and c.number_format == MONEY_FORMAT]


def letter_figures(text: str) -> list[str]:
    flat = squash(text)
    return [(m.group(1) if (m := pattern.search(flat)) else f"<no {name}>") for name, pattern in LETTER]


def read_excel(path: Path) -> dict:
    book = load_workbook(path)
    a, b, c = book["Annex A"], book["Annex B"], book["Annex C"]
    letter_text = " ".join(str(cell.value) for row in sheet_rows(c) for cell in row if cell.value is not None)
    all_text = " ".join(str(cell.value) for ws in book.worksheets for row in sheet_rows(ws) for cell in row
                        if cell.value is not None)
    return {
        "annex_a": money_cells(a), "annex_b": money_cells(b), "letter": letter_figures(letter_text),
        "letter_text": letter_text, "all_text": all_text, "book": book,
    }


def pdf_sections(path: Path) -> dict:
    pages = pdf_lines(path)
    lines = [text for page in pages for text in page]
    flat = [squash(text) for text in lines]

    def start(marker: str) -> int:
        return next((i for i, text in enumerate(flat) if text.startswith(marker)), -1)

    a, b, c = start("AnnexA:"), start("AnnexB:"), start("AnnexC:")
    if min(a, b, c) < 0 or not a < b < c:
        return {"error": f"Annex headings not found in order (A {a}, B {b}, C {c})", "lines": lines}
    sec_a, sec_b, sec_c = lines[a:b], lines[b:c], lines[c:]
    return {
        "annex_a": [m for text in sec_a for m in MONEY.findall(text)],
        "annex_b": [m for text in sec_b for m in MONEY.findall(text)],
        "letter": letter_figures(" ".join(sec_c)),
        "letter_text": " ".join(sec_c),
        "sec_a": " ".join(sec_a), "sec_b": " ".join(sec_b),
        "all_text": " ".join(lines), "pages": len(pages),
        "page_texts": [squash(" ".join(page)) for page in pages],
    }


# ---------------------------------------------------------------- checks

def known_check(case: dict, key: str, ok: bool, label: str, detail: str = "") -> None:
    """check(), unless the case lists `key` as a known difference: then the
    difference is printed as KNOWN, and its absence fails (take it out)."""
    finding = case["known"].get(key)
    label = f"{case['key']}: {key}: {label}"
    if not finding:
        check(ok, label, detail)
    elif ok:
        check(False, f"{label} -- known difference {finding} no longer shows: take it out of KNOWN")
    else:
        KNOWN_SEEN.append(f"{case['key']} {key} {finding}")
        print(f"    KNOWN {label}: {finding}: {detail.splitlines()[0] if detail else ''}")


def same(case: dict, key: str, got: list, want: list) -> None:
    diffs = [f"#{i}: {g} vs {w}" for i, (g, w) in enumerate(zip(got, want)) if g != w]
    if len(got) != len(want):
        diffs.append(f"{len(got)} figure(s) vs {len(want)} by hand")
    detail = "; ".join(diffs[:6]) + (" ..." if len(diffs) > 6 else "")
    known_check(case, key, got == want, f"the same figures as by hand ({len(want)})",
                f"{detail}\n         got  {got}\n         want {want}")


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def excel_adds_up(case: dict, book) -> None:
    """A person adding up a column in Excel gets the total printed under it,
    and the Summary's spare parts and labour lines add up to its Total
    Repair Costs."""
    problems = []

    def column_adds_up(ws, sheet: str, col: str, first: int, total_row: int) -> None:
        lines = sum((cents(ws[f"{col}{n}"].value) for n in range(first, total_row) if _number(ws[f"{col}{n}"].value)), Decimal(0))
        total = cents(ws[f"{col}{total_row}"].value)
        if lines != total:
            problems.append(f"{sheet} column {col}: the lines add up to {lines}, the total says {total}")

    a = book["Annex A"]
    a_total = next((c.row for row in a.iter_rows() for c in row if c.value == "Total for Spare Parts :"), None)
    for col in ("G", "I"):
        if a_total:
            column_adds_up(a, "Annex A", col, 5, a_total)
    b = book["Annex B"]
    labels_c = {n: b[f"C{n}"].value for n in range(1, b.max_row + 1)}
    labour = [n for n, v in labels_c.items() if v == "TOTAL FOR LABOUR & SPRAY PAINTING :"]
    parts = next((n for n, v in labels_c.items() if v == "TOTAL FOR SPARE PARTS :"), None)
    repair = next((n for n, v in labels_c.items() if v == "TOTAL REPAIR COSTS :"), None)
    for col in ("D", "E"):
        if labour:
            column_adds_up(b, "Annex B", col, 5, labour[0])
        if parts and repair and len(labour) > 1:
            both = cents(b[f"{col}{parts}"].value) + cents(b[f"{col}{labour[1]}"].value)
            total = cents(b[f"{col}{repair}"].value)
            if both != total:
                problems.append(f"Summary column {col}: spare parts + labour = {both}, Total Repair Costs says {total}")
    known_check(case, "excel:sums", not problems,
                "every Excel column adds up to its total, the Summary to Total Repair Costs", "; ".join(problems))


def totals_once(case: dict, pdf: dict) -> None:
    """Each total is printed once (Annex B's labour total twice: under its
    table and in the Summary): a total at the foot of a page that holds
    only some of the lines reads as a page total that doesn't add up."""
    a = squash(pdf["sec_a"]).count(squash("Total for Spare Parts :"))
    b = squash(pdf["sec_b"]).count(squash("TOTAL FOR LABOUR & SPRAY PAINTING :"))
    known_check(case, "pdf:totals_once", a == 1 and b == 2,
                f"Total for Spare Parts printed once, the labour total twice (table, Summary): {a}, {b}",
                f"Total for Spare Parts {a} time(s) over {pdf['pages']} page(s); labour total {b} time(s)")


def total_not_alone(case: dict, pdf: dict) -> None:
    """A table's total sits on a page with at least one of its lines: a
    total alone under a repeated header reads as a page of nothing (review
    #149 L1: 42-43 one-line parts left page 3 holding only the total)."""
    problems = []
    for marker, names in ((squash("Total for Spare Parts :"), [r["part_name"] for r in case["lines"]]),
                          (squash("TOTAL FOR LABOUR & SPRAY PAINTING :"), [j["description"] for j in case["labour"]])):
        page = next((n for n, text in enumerate(pdf["page_texts"]) if marker in text), None)
        if page is None or not names:
            continue
        if not any(squash(name) in pdf["page_texts"][page] for name in names):
            problems.append(f"{marker} alone on page {page + 1}")
    known_check(case, "pdf:total_not_alone", not problems, "each table's total shares its page with one of its lines",
                "; ".join(problems))


def summary_with_its_table(case: dict, pdf: dict) -> None:
    """The "Summary" heading is on the page of the Summary table (its first
    line, in capitals: Annex A's own total is "Total for Spare Parts"), never
    alone at the foot of the page before (review #149 R2-L2: 38-42 labour
    jobs)."""
    texts = pdf["page_texts"]
    table = next((n for n, text in enumerate(texts) if squash("TOTAL FOR SPARE PARTS :") in text), None)
    alone = [n + 1 for n, text in enumerate(texts) if text.endswith("Summary") and n != table]
    ok = table is not None and "Summary" in texts[table] and not alone
    known_check(case, "pdf:summary_with_table", ok, "the Summary heading shares its page with the Summary table",
                f"Summary table on page {table + 1 if table is not None else '?'}; a page ending in 'Summary': {alone}")


def labels(case: dict, excel: dict, pdf: dict | None) -> None:
    """L1: one money label per place, in both files."""
    book = excel["book"]
    heads = {sheet: [str(c.value) for row in sheet_rows(book[sheet]) for c in row
                     if isinstance(c.value, str) and re.search(r"Est\.|Cost \(", c.value)]
             for sheet in ("Annex A", "Annex B")}
    check(len(heads["Annex A"]) == 2 and len(heads["Annex B"]) == 4
          and all(h.endswith("($)") for h in heads["Annex A"] + heads["Annex B"]),
          f"{case['key']}: Excel money columns say ($): {heads}")
    check(not BARE_FIGURE.search(squash(excel["letter_text"])),
          f"{case['key']}: Excel letter: every figure has S$ before it", str(BARE_FIGURE.findall(squash(excel["letter_text"]))))
    check(not OTHER_CURRENCY.search(excel["all_text"]), f"{case['key']}: Excel: no RM, SGD or MYR",
          str(OTHER_CURRENCY.findall(excel["all_text"])))
    if pdf is None:
        return
    sec_a, sec_b = squash(pdf["sec_a"]), squash(pdf["sec_b"])
    # Annex B's two tables (labour, Summary) each say it; the labour table's
    # head again on each further page it spans (many_jobs).
    check("Est.($)" in sec_a and "Cost($)" in sec_a and sec_b.count("WorkshopEst.($)") >= 2 and sec_b.count("AdjustedCost($)") >= 2
          and sec_b.count("WorkshopEst.($)") == sec_b.count("AdjustedCost($)"),
          f"{case['key']}: PDF money columns say ($), as the workbook's")
    check(not BARE_FIGURE.search(squash(pdf["letter_text"])), f"{case['key']}: PDF letter: every figure has S$ before it",
          str(BARE_FIGURE.findall(squash(pdf["letter_text"]))))
    check(not OTHER_CURRENCY.search(pdf["all_text"]), f"{case['key']}: PDF: no RM, SGD or MYR",
          str(OTHER_CURRENCY.findall(pdf["all_text"])))


def no_line_dropped(case: dict, excel: dict, pdf: dict | None) -> None:
    book = excel["book"]
    names_a = {str(c.value) for row in sheet_rows(book["Annex A"]) for c in row if c.column == 3 and c.value}
    names_b = {str(c.value) for row in sheet_rows(book["Annex B"]) for c in row if c.column == 3 and c.value}
    missing = [r["part_name"] for r in case["lines"] if r["part_name"] not in names_a]
    missing += [j["description"] for j in case["labour"] if j["description"] not in names_b]
    check(not missing, f"{case['key']}: Excel lists every line ({len(case['lines'])} part(s), {len(case['labour'])} job(s))",
          str(missing))
    if pdf is None:
        return
    sec_a, sec_b = squash(pdf["sec_a"]), squash(pdf["sec_b"])
    missing = [r["part_name"] for r in case["lines"] if squash(r["part_name"]) not in sec_a]
    missing += [j["description"] for j in case["labour"] if squash(j["description"]) not in sec_b]
    check(not missing, f"{case['key']}: PDF lists every line", str(missing))


# ------------------------------------------------------------------- run

def chromium_missing(exc_text: str) -> bool:
    return "Executable doesn't exist" in exc_text or "playwright install" in exc_text


def main() -> int:
    client = TestClient(app)
    sign_in(client, role="admin", name="Test Surveyor")
    pdf_skipped = False
    timings = []
    for case in CASES:
        print(f"\n== {case['key']}: {case['why']}")
        r = client.post("/reports", json={"draft": {
            "category": ["Vehicle Collision or Damage"], "description": "Made-up case for the same-numbers test",
            "vehicle_info": {"plate_number": case["plate"], "make": "Testmake", "model": "Leakville"},
            "insurance_details": {"workshop_assigned": "Leakville Test Motors"},
        }})
        if not check(r.status_code == 200, f"{case['key']}: case created", r.text[:300]):
            continue
        rid = r.json()["id"]
        r = client.put(f"/reports/{rid}/annex-a", json={"items": case["lines"]})
        check(r.status_code == 200, f"{case['key']}: PUT annex-a", r.text[:300])
        r = client.put(f"/reports/{rid}/annex-b", json={"items": case["labour"]})
        check(r.status_code == 200, f"{case['key']}: PUT annex-b", r.text[:300])
        body = {"agreed_lump_sum": case["lump"] or None, "repair_days": case["days"] or None}
        r = client.put(f"/reports/{rid}/annex-c", json=body)
        check(r.status_code == 200, f"{case['key']}: PUT annex-c", r.text[:300])

        want = by_hand(case)
        data = client.get(f"/reports/{rid}").json()["data"]
        api = from_api(data)
        for part in ("annex_a", "annex_b", "letter"):
            same(case, f"api:{part}", api[part], want[part])

        xlsx = _tmp / f"{case['key']}.xlsx"
        r = client.get(f"/reports/{rid}/download.xlsx")
        if not check(r.status_code == 200, f"{case['key']}: Excel downloaded", r.text[:300]):
            continue
        xlsx.write_bytes(r.content)
        excel = read_excel(xlsx)
        for part in ("annex_a", "annex_b", "letter"):
            same(case, f"excel:{part}", excel[part], want[part])
        excel_adds_up(case, excel["book"])

        pdf = None
        if not pdf_skipped:
            started = time.monotonic()
            r = client.get(f"/reports/{rid}/download")
            seconds = time.monotonic() - started
            if r.status_code == 503:
                # The route answers 503 when Chromium fails; tell a missing
                # browser apart (only that may skip, and never on CI).
                from app.rendering import renderer
                try:
                    renderer.html_to_pdf("<html><body>probe</body></html>", str(_tmp / "probe.pdf"))
                    probe = ""
                except Exception as exc:  # any failure: its words say whether Chromium is there
                    probe = str(exc)
                if chromium_missing(probe) and not ON_CI:
                    print("    skip Chromium isn't installed (playwright install chromium): PDF third skipped")
                    pdf_skipped = True
                else:
                    check(False, f"{case['key']}: PDF downloaded", f"503; Chromium: {probe[:200]}")
            elif check(r.status_code == 200 and r.content.startswith(b"%PDF"), f"{case['key']}: PDF downloaded",
                       f"{r.status_code} {r.text[:200]}"):
                path = _tmp / f"{case['key']}.pdf"
                path.write_bytes(r.content)
                timings.append((case["key"], seconds, len(r.content)))
                pdf = pdf_sections(path)
                if check("error" not in pdf, f"{case['key']}: PDF read back ({pdf.get('pages')} page(s), {seconds:.1f} s)",
                         pdf.get("error", "")):
                    for part in ("annex_a", "annex_b", "letter"):
                        same(case, f"pdf:{part}", pdf[part], want[part])
                    totals_once(case, pdf)
                    total_not_alone(case, pdf)
                    summary_with_its_table(case, pdf)
                else:
                    pdf = None
        labels(case, excel, pdf)
        no_line_dropped(case, excel, pdf)

    if timings:
        print("\nPDF downloads (render included, no photos): " + ", ".join(
            f"{key} {s:.1f} s / {size // 1024} KB" for key, s, size in timings))
    if KNOWN_SEEN:
        print(f"\n{len(KNOWN_SEEN)} known difference(s), not failed (see plans/2026-12-20-qa/results/Q1.md):")
        for entry in KNOWN_SEEN:
            print(f"    {entry}")
    if FAILS:
        print(f"\nFAILED: {len(FAILS)} check(s)")
        for label in FAILS:
            print(f"    {label}")
        return 1
    print("\nsame numbers everywhere: all checks passed" + (" (PDF skipped: no Chromium)" if pdf_skipped else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
