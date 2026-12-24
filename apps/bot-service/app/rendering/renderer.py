"""HTML/Jinja2 -> PDF rendering via Playwright (headless Chromium).

Chosen over docx-based generation and over WeasyPrint specifically because
it's the most reliable option to get running on Windows without extra
system dependencies -- `playwright install chromium` is the only setup
step. See docs/proposal.md section E for the fuller tradeoff.
"""
import base64
import logging
import mimetypes
import os
import shutil
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.sync_api import sync_playwright

from app.config import settings
from app.reports.synthesize_annexes import cents

logger = logging.getLogger(__name__)

# Chromium takes 200-500 MB per render on a small VM shared with another app,
# and nothing limited how many ran at once (about 40 could: one per API
# worker thread). Per process: the api and the Telegram bot each have their
# own. A render waits for a free slot and then gives up with RenderBusy.
#
# How long it waits is the caller's. The api's renders run on Starlette's
# pool of 40 threads, which also signs every request in, so 20 renders each
# waiting two minutes for a slot held the whole site up: they wait
# RENDER_SLOT_WAIT_SECONDS, then 429 (or leave the PDF to later). The
# Telegram bot renders rarely, on its own threads, and its PDF has to be
# made, so it waits BOT_RENDER_SLOT_WAIT_SECONDS -- two big reports ahead of
# it take about a minute. A parameter, not a setting per process: `python -m
# app.main` without flags runs both in one. The per-person limits are
# api/limits.py's.
MAX_CONCURRENT_RENDERS = 2
RENDER_SLOT_WAIT_SECONDS = 3
BOT_RENDER_SLOT_WAIT_SECONDS = 120
_render_slots = threading.BoundedSemaphore(MAX_CONCURRENT_RENDERS)


class RenderBusy(RuntimeError):
    """Every Chromium slot stayed busy for as long as the caller would wait.
    A RuntimeError like every other render failure, so callers that already
    carry on without the PDF still do."""


class RenderTimeout(RenderBusy):
    """A render ran past settings.pdf_render_timeout_seconds and its Chromium
    was stopped (system check R-L8). A kind of RenderBusy on purpose: every
    caller already handles that one as "no PDF now, try again" -- the api's
    429 render_busy ("Try again in a minute"), a save leaving the PDF to
    the next download, the Telegram bot sending the case's link instead."""


TEMPLATES_DIR = Path(__file__).parent / "templates"
# Autoescape is a security requirement, not a style choice: report fields are
# typed by users and by anyone messaging the Telegram bot, so they must print
# as text. Unescaped, a name like <iframe src=http://internal-host/> made
# Chromium fetch that page into the PDF.
_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html"]),
)

BLANK_IMAGE_DATA_URI = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"

# A photo with no PDF copy (storage/files.generate_pdf_image: over
# MAX_PHOTO_PIXELS, or no decode slot in time) goes into the PDF as itself
# only up to this many pixels, by its header -- an ordinary phone photo.
# Anything bigger gets TOO_LARGE_IMAGE_DATA_URI: Chromium would otherwise
# decode the full picture inside the api's memory cap (hardening review M1).
ORIGINAL_FALLBACK_MAX_PIXELS = 20_000_000
_TOO_LARGE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="600" viewBox="0 0 800 600">'
    '<rect width="800" height="600" fill="#f2f2f2" stroke="#bbbbbb" stroke-width="4"/>'
    '<text x="400" y="290" font-family="Arial, sans-serif" font-size="30" fill="#555555" '
    'text-anchor="middle">Photo too large to include</text>'
    '<text x="400" y="340" font-family="Arial, sans-serif" font-size="24" fill="#777777" '
    'text-anchor="middle">See the case photos</text>'
    "</svg>"
)
TOO_LARGE_IMAGE_DATA_URI = "data:image/svg+xml;base64," + base64.standard_b64encode(_TOO_LARGE_SVG.encode()).decode()

# What the letter says in place of a figure the surveyor hasn't agreed yet.
TO_BE_AGREED = "(to be agreed)"
# ... and in place of a total nothing priced adds up to yet.
NOT_ASSESSED = "(not yet assessed)"

# TELEGRAM_PLATE_CHECK (M4, owner decision 20 Dec 2026): the one neutral line
# under the registration number when the staff chat found the plate given
# different from the plate the AI read off the photos (data.plate_check,
# conversation/flow.check_plate), and what a reporter's "Yes, it's right"
# adds. Never the plate read: it is not on the case to print.
PLATE_CHECK_LINE = "Plate check: the plate seen in the photos may differ from the plate given. Please verify."
PLATE_CHECK_CONFIRMED = " (reporter confirmed the plate given)"


def _plate_key(value) -> str:
    """A plate's letters and digits, lower case, O as 0 and I as 1
    (conversation/flow._check_key's rule): "TST 1214", "tst-1214" and
    "TST 12I4" are one plate."""
    key = "".join(ch for ch in str(value or "").lower() if ch.isascii() and ch.isalnum())
    return key.replace("o", "0").replace("i", "1")


def plate_check_line(report: dict) -> str:
    """The plate check's line for the PDF, or "": only while the case's plate
    is still the plate the check was about (a person who changed it on the
    case page has looked at it), with the reporter's confirmation when they
    gave one."""
    check = (report or {}).get("plate_check")
    if not isinstance(check, dict):
        return ""
    plate = ((report or {}).get("vehicle_info") or {}).get("plate_number")
    if not _plate_key(plate) or _plate_key(plate) != _plate_key(check.get("plate")):
        return ""
    return PLATE_CHECK_LINE + (PLATE_CHECK_CONFIRMED if check.get("confirmed") is True else "")


def _num(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def money(value) -> str:
    """7475.04 -> "7,475.04": how the firm's tables print money. The letter
    (Annex C) puts "S$" in front."""
    return f"{_num(value):,.2f}"


_env.filters["money"] = money


def _qty_text(row: dict) -> str:
    """"1set" when the surveyor typed it, else the number without a
    pointless ".0"."""
    text = str(row.get("qty_text") or "").strip()
    if text:
        return text
    qty = _num(row.get("qty")) or 1.0
    return str(int(qty)) if qty == int(qty) else f"{qty:g}"


def _tyre_text(tyre: dict | None) -> str:
    """"7mm/Dunlop", as the firm writes one tyre; whatever part is recorded
    when only the depth or only the make is; "" when neither is."""
    tyre = tyre or {}
    depth = tyre.get("tread_depth_mm")
    parts = []
    if isinstance(depth, (int, float)) and not isinstance(depth, bool):
        parts.append(f"{depth:g}mm")
    if tyre.get("brand"):
        parts.append(str(tyre["brand"]).strip())
    return "/".join(parts)


def report_view(report: dict) -> dict:
    """The rows, totals and letter figures that both the PDF template and
    the workbook (xlsx_export.py) print, worked out once so the two can't
    disagree.

    Totals are summed from the rows printed, never read from
    annex_a.total_* / annex_c.*: a table whose total doesn't add up is worse
    than a stale stored figure, and the backend works those out the same
    way. Annex A prints List Items first, then S/Nett Items, numbered in
    that order (the firm's layout); W/shop Est is the line total as quoted.
    Nothing here invents a value: a figure nobody recorded comes out as 0 /
    "" and the template decides how to say so.
    """
    report = report or {}
    vehicle = report.get("vehicle_info") or {}
    insurance = report.get("insurance_details") or {}
    annex_c = report.get("annex_c") or {}
    sign = report.get("sign_off") or {}

    rows = []
    for item in (report.get("annex_a") or {}).get("items") or []:
        item = item or {}
        nett = bool(item.get("is_net_item"))
        discount = item.get("discount_pct")
        rows.append({
            "name": str(item.get("part_name") or "").strip(),
            "condition": str(item.get("condition") or "").strip(),
            "remarks": str(item.get("action") or "").strip(),
            "qty": _num(item.get("qty")) or 1.0,
            "qty_text": _qty_text(item),
            # To the cent, half a cent up (synthesize_annexes.cents), as the
            # save stores it (QA-G4-2). The adjusted cost as stored, never
            # worked out again here: a signed-off case prints what was signed.
            "est": float(cents(item.get("workshop_est"))),
            # Blank for nett items (no discount applies) and for a row that
            # never had one recorded; 0.2 prints as 20%.
            "disc": None if nett or discount is None else _num(discount),
            "adjusted": float(cents(item.get("adjusted_cost"))),
            "nett": nett,
        })
    list_rows = [r for r in rows if not r["nett"]]
    nett_rows = [r for r in rows if r["nett"]]
    for number, row in enumerate(list_rows + nett_rows, start=1):
        row["no"] = number

    labour = []
    for item in (report.get("annex_b") or {}).get("items") or []:
        item = item if isinstance(item, dict) else {}
        # A line without a description is no line (review L3, 10 Dec 2026):
        # PUT /annex-b drops it and review.labour_missing doesn't count it,
        # so the table says it is empty rather than print a blank row.
        if not str(item.get("description") or "").strip():
            continue
        labour.append({
            "no": len(labour) + 1,
            "description": str(item.get("description") or "").strip(),
            "est": float(cents(item.get("workshop_est"))),
            "adjusted": float(cents(item.get("adjusted_cost"))),
        })

    a_est = cents(sum(r["est"] for r in rows))
    a_adjusted = cents(sum(r["adjusted"] for r in rows))
    b_est = cents(sum(r["est"] for r in labour))
    b_adjusted = cents(sum(r["adjusted"] for r in labour))
    c_est = cents(a_est + b_est)
    c_adjusted = cents(a_adjusted + b_adjusted)

    tyres = vehicle.get("tyres") or {}

    def axle(prefix: str) -> dict:
        nearside = tyres.get(f"{prefix}_nearside") or {}
        offside = tyres.get(f"{prefix}_offside") or {}
        return {
            "nearside": _tyre_text(nearside),
            "offside": _tyre_text(offside),
            "size": str(nearside.get("size") or offside.get("size") or "").strip(),
        }

    lump_sum = annex_c.get("agreed_lump_sum")
    repair_days = annex_c.get("repair_days")
    signed = sign.get("status") == "Signed Off"
    # Imported here, as _org_name's lookups are: rendering stays importable
    # on its own.
    from app.reports.review import na_must_haves, no_labour

    return {
        "our_ref": str(report.get("report_id") or "").strip() or None,
        # The must-have facts (review.MUST_HAVE) a person marked N/A and
        # left blank, by key ("cover_page.requested_by"): printed "N/A",
        # not "Not recorded" / "(to be issued)" (review M5).
        "na": na_must_haves(report),
        "plate": str(vehicle.get("plate_number") or "").strip(),
        # The chat's plate check (TELEGRAM_PLATE_CHECK): "" when there is
        # none, as on every case before it (plate_check_line).
        "plate_check": plate_check_line(report),
        "make_model": " ".join(str(x).strip() for x in (vehicle.get("make"), vehicle.get("model")) if x and str(x).strip()),
        "workshop": str(insurance.get("workshop_assigned") or "").strip(),
        "list_rows": list_rows,
        "nett_rows": nett_rows,
        "labour": labour,
        # A person pressed "No labour" on the Annex B tab: an empty table
        # then says the case has none, not that it is still to be filled
        # in (owner, 10 Dec 2026).
        "labour_na": no_labour(report),
        "a_est": a_est,
        "a_adjusted": a_adjusted,
        "b_est": b_est,
        "b_adjusted": b_adjusted,
        "c_est": c_est,
        "c_adjusted": c_adjusted,
        # The letter's figures. Nothing priced yet: said so, not "S$0.00".
        # The adjusted total whenever either total isn't 0: a case whose only
        # figure is an allowed towing line (adjusted, never quoted) has an
        # adjusted total and no estimate (QA-G4-4). The case page's letter
        # says the same (dashboard lib/annexRows.ts summaryFigures).
        "c_est_text": f"S${money(c_est)}" if c_est else NOT_ASSESSED,
        "c_adjusted_text": f"S${money(c_adjusted)}" if c_est or c_adjusted else NOT_ASSESSED,
        "lump_sum_text": f"S${money(cents(lump_sum))}" if _num(lump_sum) > 0 else TO_BE_AGREED,
        "repair_days_text": str(int(_num(repair_days))) if _num(repair_days) > 0 else TO_BE_AGREED,
        "tyres": {"front": axle("front"), "rear": axle("rear")},
        "signed": signed,
        "signer": str(sign.get("surveyor_name") or sign.get("approved_by") or sign.get("reviewed_by") or "").strip(),
        # Only the title recorded at sign-off (the sign-off form offers the
        # firm's usual one); a case signed before titles existed prints none.
        "signatory_title": str(sign.get("signatory_title") or "").strip(),
        "qualifications": str(sign.get("qualifications") or "").strip(),
        "signature_data_url": sign.get("signature_data_url") if signed else None,
    }


def _to_data_uri(path: str) -> str:
    if not path or not Path(path).exists():
        return BLANK_IMAGE_DATA_URI
    try:
        from app.storage.files import generate_pdf_image, too_large_to_process
        # A 1600px JPEG made for the PDF (or generated now), falling back to
        # the original. Downscaled because 15MB+ camera images made the
        # Playwright HTML payload ~300MB; JPEG rather than the WebP preview
        # because Chromium re-encodes WebP losslessly into the PDF, which
        # made a 65-photo report 117MB.
        pdf_image = generate_pdf_image(path)
        if pdf_image is None and too_large_to_process(path, ORIGINAL_FALLBACK_MAX_PIXELS):
            # No PDF copy (over storage/files.MAX_PHOTO_PIXELS, or no decode
            # slot in time): the original only when it is small, by its
            # header -- else Chromium would decode the very picture the
            # guard refused to (hardening review M1). A placeholder says
            # where the photo is.
            logger.warning("PDF: %s shown as a placeholder (no PDF copy, over %d pixels)",
                           Path(path).name, ORIGINAL_FALLBACK_MAX_PIXELS)
            return TOO_LARGE_IMAGE_DATA_URI
        target_path = Path(pdf_image) if pdf_image else Path(path)
        media_type, _ = mimetypes.guess_type(str(target_path))
        media_type = media_type or "image/jpeg"
        data = base64.standard_b64encode(target_path.read_bytes()).decode("utf-8")
        return f"data:{media_type};base64,{data}"
    except Exception as exc:
        logger.warning("Could not convert %s to data URI: %s", path, exc)
        return BLANK_IMAGE_DATA_URI


def _org_name() -> str:
    """The operator's company name from Settings, used on the PDF header.

    Looked up here rather than passed in by callers because render_pdf is
    invoked from six places (both channel adapters plus create/update/
    sign-off/reopen), and threading an extra argument through all of them
    would be easy to miss on the next one added.

    Imported lazily and wrapped: a rendering failure must never be caused
    by a settings lookup, so any DB problem falls back to the default
    rather than propagating.
    """
    try:
        from app.reports.db import SessionLocal
        from app.reports.models import AppSetting

        db = SessionLocal()
        try:
            row = db.get(AppSetting, "company_name")
            if row and row.value.strip():
                return row.value.strip()
        finally:
            db.close()
    except Exception:
        pass
    return "Carlink Consultancy"


def _owner_unverified(case_id) -> bool:
    """Whether the case belongs to an account outside the firm: not an admin
    and not ticked "May sign off" (permissions.is_staff). Its PDF then says
    so on every page, since the template prints the firm's letterhead on
    everyone's reports. Unassigned cases (the Telegram bot's) and cases not
    saved yet have no owner, so no banner.

    Looked up here for the same reason as _org_name. Unlike that, a failed
    lookup prints the banner: it is what keeps a stranger's PDF from passing
    as the firm's."""
    if not case_id:
        return False
    try:
        from app.auth.permissions import is_staff
        from app.reports.db import SessionLocal
        from app.reports.models import Report, User

        db = SessionLocal()
        try:
            owner_id = db.query(Report.owner_id).filter(Report.id == case_id).scalar()
            if owner_id is None:
                return False
            owner = db.query(User.role, User.may_sign_off).filter(User.id == owner_id).first()
            return owner is None or not is_staff(owner)
        finally:
            db.close()
    except Exception:
        logger.warning("Could not read the owner of case %s; printing the unverified banner", case_id, exc_info=True)
        return True


def _signed_off_by_staff(report: dict) -> bool:
    """Whether staff (permissions.is_staff, read now) signed the case off:
    then the firm has vetted it, and its PDF needs no unverified banner
    whoever owns it. Read from the data being rendered, not the stored row,
    since sign-off renders before it commits. Only /sign-off writes
    signed_by_user_id -- every other save keeps the stored sign_off -- and
    reopening sets the status back to Draft.

    Fails closed: a signer who can't be looked up keeps the banner."""
    sign_off = (report or {}).get("sign_off") or {}
    signer_id = sign_off.get("signed_by_user_id")
    if sign_off.get("status") != "Signed Off" or not signer_id:
        return False
    try:
        from app.auth.permissions import is_staff
        from app.reports.db import SessionLocal
        from app.reports.models import User

        db = SessionLocal()
        try:
            signer = db.query(User.role, User.may_sign_off).filter(User.id == signer_id).first()
            return signer is not None and is_staff(signer)
        finally:
            db.close()
    except Exception:
        logger.warning("Could not read signer %s; keeping the unverified banner", signer_id, exc_info=True)
        return False


def render_pdf(
    report: dict,
    photo_paths: list[str],
    output_path: str,
    report_id=None,
    unverified: bool | None = None,
    slot_wait: float | None = None,
    include_photos: bool = True,
) -> None:
    """unverified: whether to print the unverified-owner banner. Left None,
    it comes from the case's owner (_owner_unverified), unless staff signed
    it off (_signed_off_by_staff); pass it only when the case isn't saved
    yet but has an owner (POST /reports).

    slot_wait: how long to wait for a Chromium slot (html_to_pdf).

    include_photos: False leaves out the Photographs appendix (the firm's
    report proper is the four pages) and skips reading the photos at all --
    they are what makes a render slow and the PDF big."""
    if unverified is None:
        unverified = _owner_unverified(report_id) and not _signed_off_by_staff(report)
    try:
        template = _env.get_template("security_incident.html")
        html = template.render(
            report=report,
            report_id=report_id or report.get("report_id") or "—",
            view=report_view(report),
            # The company name from Settings; the template prints it in
            # the letterhead and signs the letter with it.
            org_name=_org_name(),
            photo_data_uris=[_to_data_uri(p) for p in (photo_paths or [])] if include_photos else [],
            include_photos=include_photos,
            # No longer printed (the firm's report carries no generation
            # stamp); kept for templates that still look for it.
            generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            unverified_owner=unverified,
        )
    except Exception as exc:
        logger.error("Template rendering failed for %s: %s", output_path, exc, exc_info=True)
        raise RuntimeError(f"Template rendering failed: {exc}") from exc

    try:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        logger.error("Failed to create directory for %s: %s", output_path, exc, exc_info=True)
        raise RuntimeError(f"Failed to create output directory: {exc}") from exc

    html_to_pdf(html, output_path, slot_wait=slot_wait)


def _offline_only(route) -> None:
    # Photos arrive inlined as data: URIs and the template links nothing
    # external, so a real report never needs the network. Anything else is
    # markup that got past escaping trying to reach a host from inside the
    # container -- refuse it.
    if route.request.url.startswith("data:"):
        route.continue_()
    else:
        logger.warning("Blocked a network request while rendering a PDF: %.200s", route.request.url)
        route.abort()


def html_to_pdf(html: str, output_path: str, slot_wait: float | None = None) -> None:
    """Print a fully self-contained HTML page to an A4 PDF, offline.

    Scripts are off and every request except data: URIs is refused, so the
    page can't fetch anything even if a field slipped markup through. At
    most MAX_CONCURRENT_RENDERS run at once; RenderBusy if no slot frees up
    within slot_wait seconds (None: RENDER_SLOT_WAIT_SECONDS; 0: no wait).
    Once it has a slot, the render itself may take at most
    settings.pdf_render_timeout_seconds (RenderTimeout): the wait for the
    slot doesn't count against it.
    """
    wait = RENDER_SLOT_WAIT_SECONDS if slot_wait is None else slot_wait
    if not (_render_slots.acquire(timeout=wait) if wait > 0 else _render_slots.acquire(blocking=False)):
        logger.warning("No PDF render slot free after %ss for %s", wait, output_path)
        raise RenderBusy("Every PDF render slot stayed busy.")
    try:
        _chromium_pdf(html, output_path)
    finally:
        _render_slots.release()


# Stops a process: SIGKILL where there is one; on Windows os.kill with
# SIGTERM ends the process outright (TerminateProcess).
_STOP_SIGNAL = getattr(signal, "SIGKILL", signal.SIGTERM)


def _kill_process(pid: int) -> None:
    """Stops one of a render's Chromium processes. Never pid 0 or 1, nor
    this process (os.kill(0) would signal the api's own process group)."""
    if pid <= 1 or pid == os.getpid():
        return
    try:
        os.kill(pid, _STOP_SIGNAL)
    except OSError:
        pass  # already gone


def _chromium_pids(browser) -> list[int]:
    """This render's Chromium processes (the browser, and once the page is
    up its renderer and helpers), as Chromium itself lists them (DevTools'
    SystemInfo.getProcessInfo). Playwright's Python API doesn't give them;
    stopping them is what ends a page.pdf that hangs, which no Playwright
    timeout covers. [] when Chromium can't say: that render then has no
    time limit, as before (logged)."""
    try:
        session = browser.new_browser_cdp_session()
        try:
            info = session.send("SystemInfo.getProcessInfo")
        finally:
            session.detach()
        return [p["id"] for p in info["processInfo"] if isinstance(p.get("id"), int) and p["id"] > 1]
    except Exception as exc:
        logger.warning("Couldn't list the PDF render's Chromium processes (%s): no time limit on this render",
                       type(exc).__name__)
        return []


# The folder Playwright makes for each launch's Chromium profile, in the
# temp folder (its --user-data-dir). Playwright deletes it once the browser
# has gone -- but not after a render the time limit stopped: one folder
# (about 124 KB) was left in /tmp per stopped render (staging, 13 Dec 2026).
# So each render removes its own if it is still there at the end, whatever
# the outcome (a stop, a failure, a close that failed after a good PDF).
_PROFILE_PREFIX = "playwright_chromiumdev_profile-"
_USER_DATA_ARG = b"--user-data-dir="
# Where a running process's command line is read (Linux; a test points it
# elsewhere). Without one (Windows) nothing is read, and nothing removed.
_PROC = Path("/proc")


def _profile_dirs(pids: list[int]) -> list[str]:
    """The profile folders of THIS render's Chromium: the --user-data-dir on
    its processes' command lines, read while they run, so another render's
    folder is never among them. Only Playwright's own temporary profiles
    (an absolute path named _PROFILE_PREFIX...) count. [] where no command
    line can be read (no /proc, a process already gone)."""
    found: list[str] = []
    for pid in pids:
        try:
            args = (_PROC / str(pid) / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        for arg in args:
            if not arg.startswith(_USER_DATA_ARG):
                continue
            path = os.fsdecode(arg[len(_USER_DATA_ARG):])
            if os.path.isabs(path) and Path(path).name.startswith(_PROFILE_PREFIX) and path not in found:
                found.append(path)
    return found


def _remove_profiles(paths: list[str]) -> None:
    """A render's profile folders, if Playwright left them: only a real
    folder (not a link) by Playwright's name. Never raises -- it runs while
    the render's own answer (a PDF, RenderTimeout, a failure) is on its way
    out, and must not replace it: a folder that can't be checked or removed
    is logged (the error's type only), and left."""
    for path in paths:
        folder = Path(path)
        if not folder.name.startswith(_PROFILE_PREFIX):
            continue
        try:
            # Python 3.13's is_symlink/is_dir/exists answer False for a
            # missing path, but raise other errors (EACCES, EIO).
            if folder.is_symlink() or not folder.is_dir():
                continue
            shutil.rmtree(folder, ignore_errors=True)
            left = folder.exists()
        except OSError as exc:
            logger.warning("Couldn't check or remove the Chromium profile folder %s a PDF render left (%s)",
                           folder.name, type(exc).__name__)
            continue
        if left:
            logger.warning("Couldn't remove the Chromium profile folder %s a PDF render left", folder.name)
        else:
            logger.info("Removed the Chromium profile folder %s a PDF render left", folder.name)


class _Deadline:
    """Stops one render's Chromium once the render has run `seconds`.

    A timer, started with the render. When it fires, the Chromium processes
    it was told about (watch) are stopped; the call the render is blocked
    in -- page.pdf, say -- then fails at once, the render's own clean-up
    runs, and its slot is freed. Told about them after it fired, it stops
    them then. Once finish() is called (the render's Chromium work is over,
    before the browser is closed) it stops nothing more, so it can never
    reach a process id the system has since given to something else."""

    def __init__(self, seconds: float):
        self._lock = threading.Lock()
        self._pids: list[int] = []
        self._done = False
        self.expired = False
        self._timer = threading.Timer(seconds, self._expire)
        self._timer.daemon = True
        self._timer.name = "pdf-render-deadline"
        self._timer.start()

    def watch(self, pids: list[int]) -> None:
        # Added to, never replaced: a second listing that comes back empty
        # (a failed look-up) must not leave the render without a limit
        # (fresh-eyes review L3).
        with self._lock:
            self._pids = list(dict.fromkeys([*self._pids, *pids]))
            if self.expired and not self._done:
                for pid in self._pids:
                    _kill_process(pid)

    def _expire(self) -> None:
        with self._lock:
            if self._done:
                return
            self.expired = True
            for pid in self._pids:
                _kill_process(pid)

    def finish(self) -> None:
        with self._lock:
            self._done = True
        self._timer.cancel()


def _chromium_pdf(html: str, output_path: str) -> None:
    limit = float(settings.pdf_render_timeout_seconds)
    deadline = _Deadline(limit)
    profiles: list[str] = []
    try:
        with sync_playwright() as p:
            browser = None
            try:
                # The launch has its own timeout too: the processes aren't
                # known until it returns.
                browser = p.chromium.launch(timeout=limit * 1000)
                pids = _chromium_pids(browser)
                # Its profile folder, read while Chromium runs (before any
                # stop): removed at the end if Playwright left it.
                profiles = _profile_dirs(pids)
                deadline.watch(pids)
                context = browser.new_context(java_script_enabled=False)
                context.route("**/*", _offline_only)
                page = context.new_page()
                page.emulate_media(media="print")
                page.set_content(html, wait_until="load")
                # Again, now the page's own renderer runs: stopping the
                # browser alone left it printing on for seconds.
                if pids:
                    deadline.watch(_chromium_pids(browser))
                page.pdf(
                    path=output_path,
                    format="A4",
                    print_background=True,
                    prefer_css_page_size=True,
                    margin={"top": "10mm", "bottom": "12mm", "left": "12mm", "right": "12mm"},
                )
            finally:
                deadline.finish()
                if browser is not None:
                    try:
                        browser.close()
                    except Exception as close_err:
                        logger.warning("Error closing Playwright browser: %s", close_err)
    except Exception as exc:
        if deadline.expired:
            # Not a failure of this case's data: Chromium hung or the server
            # was overloaded. The caller says "try again" (RenderBusy).
            logger.error("PDF render for %s stopped: it took longer than %ss", output_path, f"{limit:g}")
            raise RenderTimeout(f"The PDF took longer than {limit:g} seconds to make.") from None
        logger.error("Playwright PDF generation failed for %s: %s", output_path, exc, exc_info=True)
        raise RuntimeError(f"Playwright PDF generation failed: {exc}") from exc
    finally:
        deadline.finish()
        # Playwright's driver has ended here (the with block is left): a
        # profile folder of this render's that it didn't get to remove goes
        # now -- after a stop or a failure, and after a good PDF whose
        # browser.close() failed or whose limit fired just as page.pdf
        # returned. After a clean render it is gone already: one stat.
        _remove_profiles(profiles)
