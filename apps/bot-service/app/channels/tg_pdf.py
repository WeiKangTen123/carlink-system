"""The report PDF in the Telegram chat (owner, 4 Dec 2026, which replaces
decision D8): settings.telegram_pdf_in_chat ("off" | "on", default off).

Off, nothing here runs: the chat gets the case's link only, as before. On,
a report that is ready says so with [📄 Get PDF here] [🔗 Open in Carlink],
and /myreports lists the account's last few cases. The PDF comes into the
chat only when the person taps, and only after every check below passes AT
TAP TIME -- a button is never trusted alone (its callback_data is just
"pdf:<case id>", which anyone can forge):

  1. a private chat (channels/telegram._private_only: a group gets nothing);
  2. the tapping Telegram user is linked to an active Carlink account, read
     again from the database here (chat_links.linked_user: a disabled
     account or an ended link is no link), and that account's temporary
     password has been changed (the website lets it do nothing else first);
  3. that account may see the case under the website's own rule
     (permissions.can_view_case: admin, "see all cases", or the owner) -- a
     case it may not see is answered exactly as one that doesn't exist;
  4. the case is filed (an unfinished draft has no PDF: "open in Carlink",
     as GET /reports/{id}/download refuses drafts);
  5. the case has a PDF: Report.pdf_path is set and the file is there --
     the file the website's download serves too. Every change to a case
     clears pdf_path or renders it again (api/main.py); only a re-render
     that fails with an error keeps the older file, on the website as here
     (review L4). None set: "not ready yet" (no PDF made since the last
     change); set but gone: "changed since its PDF was made". Neither is
     rendered here: the chat links to Carlink, which renders it on download
     (the safe, simple choice: no Chromium start from a tap, no second
     writer of pdf_path);
  6. at most PDFS_PER_HOUR PDFs per account an hour (sends), and the same
     case once per REPEAT_SECONDS for the same account (a double tap sends
     one PDF: recent);
  7. at most MAX_PDF_BYTES (Telegram bots may send 50 MB); bigger, or an
     error while sending, gets the link instead. A send whose answer timed
     out probably arrived: it is recorded and counted, and the chat says
     where to find it if not (review M2).

A PDF sent is a history entry on the case ("exported", as a website
download is), naming the account only: no chat id, phone or plate. Its file
name is the case's reference, never the plate; its caption says what is
still to fill in on Carlink -- Annex B, the Annex C figures -- while
anything is (owner, 10 Dec 2026; Found.to_fill). The public reporter (not
linked) never reaches any of this: channels/telegram sends a tap from them
to the public flow, and /myreports tells them how to link.

The bot container reads the PDF from the storage volume it shares with the
api (infra/docker-compose.prod.yml: bot_data on /app/storage for both).
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from pathlib import Path

from sqlalchemy.exc import OperationalError

from app.api.limits import _RenderBudget
from app.auth.chat_links import linked_user
from app.auth.core import as_utc, audit
from app.auth.permissions import can_view_case, is_draft, is_signed_off
from app.config import settings
from app.reports.db import SessionLocal
from app.reports.models import Report
from app.reports.review import still_to_fill

logger = logging.getLogger("app.channels.telegram")

# The tap's callback_data: "pdf:" and a case id, at most 64 bytes in all
# (Telegram's limit). Case ids are 12 hex (models.gen_id); older ones may be
# longer, so any id of these characters that fits is read -- and then looked
# up like any other, never trusted.
PDF_TAP = "pdf:"
_TAP = re.compile(r"pdf:([A-Za-z0-9_-]{1,60})")
# Telegram bots may send files up to 50 MB; a little room under it.
MAX_PDF_BYTES = 45 * 1024 * 1024
PDFS_PER_HOUR = 10
MY_REPORTS = 5
# Dates in the /myreports list: Singapore / Malaysia time, as the rest of
# the app shows them (intake/public.SG_TIME).
SG_TIME = timezone(timedelta(hours=8))
# The history entry of a PDF sent here (api/main._audit_export writes
# "pdf" for a website download); a send whose answer timed out (review M2).
SENT_DETAIL = "pdf, sent to Telegram"
UNCONFIRMED_DETAIL = "pdf, sent to Telegram (no confirmation)"
# A second tap on the same case by the same account within this many
# seconds sends nothing more (review L2).
REPEAT_SECONDS = 30

# PDFs sent per Carlink account over the last hour, in this process (the
# bot is one process). Counted before a send, given back when it fails.
sends = _RenderBudget(PDFS_PER_HOUR, 60 * 60)
# (account id, case id) -> when its PDF was last sent (time.monotonic()).
_recent: dict[tuple[str, str], float] = {}


def claim_send(user_id: str, report_id: str) -> bool:
    """Whether this account may send this case's PDF now: not if it did in
    the last REPEAT_SECONDS. Claimed now (the chat lock keeps a chat's taps
    one at a time); release_send gives it back when the send failed."""
    now = time.monotonic()
    for key, at in list(_recent.items()):
        if now - at >= REPEAT_SECONDS:
            del _recent[key]
    if (user_id, report_id) in _recent:
        return False
    _recent[(user_id, report_id)] = now
    return True


def release_send(user_id: str, report_id: str) -> None:
    _recent.pop((user_id, report_id), None)


def on() -> bool:
    return settings.telegram_pdf_in_chat == "on"


def tap_data(report_id: str) -> str:
    data = f"{PDF_TAP}{report_id}"
    if len(data.encode("utf-8")) > 64:
        raise ValueError("a case id too long for a button")
    return data


def case_from_tap(data: str) -> str | None:
    """The case id a "pdf:" tap names, or None when it isn't one."""
    found = _TAP.fullmatch(data or "")
    return found.group(1) if found else None


def _squash(text: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text or "").upper()


def case_ref(report_id: str, data: dict | None) -> str:
    """How the chat names a case: its Our Ref (data.report_id), else
    REF-<first 6 of the id> -- as the website names its files
    (api/main._report_filename), without the plate. An Our Ref with the
    plate in it is not used either."""
    data = data or {}
    plate = _squash(((data.get("vehicle_info") or {}).get("plate_number")))
    ref = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", str(data.get("report_id") or "")).strip(" .-")[:40]
    if not ref or (plate and plate in _squash(ref)):
        ref = f"REF-{report_id[:6].upper()}"
    return ref


def file_name(ref: str) -> str:
    return f"{ref}.pdf"


def case_link(report_id: str) -> str:
    return f"{settings.public_base_url.rstrip('/')}/reports/{report_id}"


def _commit_quietly(db) -> None:
    """linked_user's only write is a last-used stamp: on a busy database it
    is skipped, never the answer."""
    try:
        db.commit()
    except OperationalError:
        db.rollback()


def _stored_pdf(pdf_path: str | None) -> Path | None:
    """The case's stored PDF, if it is there: a file under storage."""
    if not pdf_path:
        return None
    try:
        path = Path(pdf_path).resolve()
        root = Path(settings.storage_dir).resolve()
    except OSError:
        return None
    if root not in path.parents or path.suffix.lower() != ".pdf" or not path.is_file():
        return None
    return path


@dataclass
class Found:
    """What a tap may have. outcome: "send" (path and size set), "draft",
    "missing" (no such case, or not one this account may see: one answer),
    "not_ready" (no PDF made since the case last changed), "stale" (its PDF
    file is gone), "too_big", "unlinked", "password". to_fill: with "send",
    what the case still needs on the website (review.still_to_fill: "annex_b",
    "annex_c"), for the PDF's caption; () once it is signed off."""
    outcome: str
    ref: str = ""
    path: str | None = None
    size: int = 0
    to_fill: tuple[str, ...] = ()


def find_pdf(external_id: str, user_id: str, report_id: str | None) -> Found:
    """Checks 2-5 and 7's size, in one database session, at tap time.
    Blocking: run in a thread."""
    db = SessionLocal()
    try:
        account = linked_user(db, external_id)
        _commit_quietly(db)
        if account is None or account.id != user_id:
            return Found("unlinked")
        if account.must_change_password:
            return Found("password")
        report = db.get(Report, report_id) if report_id else None
        if report is None or not can_view_case(account, report):
            return Found("missing")
        ref = case_ref(report.id, report.data)
        if is_draft(report):
            return Found("draft", ref)
        if not report.pdf_path:
            return Found("not_ready", ref)
        path = _stored_pdf(report.pdf_path)
        if path is None:
            return Found("stale", ref)
        size = path.stat().st_size
        if size > MAX_PDF_BYTES:
            return Found("too_big", ref)
        # Owner, 10 Dec 2026: the PDF says what is still the surveyor's to
        # fill in on Carlink -- nothing more is asked of a signed-off case.
        to_fill = () if is_signed_off(report) else tuple(still_to_fill(report.data))
        return Found("send", ref, str(path), size, to_fill)
    finally:
        db.close()


def read_pdf(path: str) -> bytes | None:
    """The file's bytes, read whole before sending (the api may render the
    case again in place meanwhile: a send then has the old copy or the new,
    never half). None when it is over the size limit by now, or isn't a PDF
    (a render cut off)."""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_PDF_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_PDF_BYTES or not data.startswith(b"%PDF-"):
        return None
    return data


def record_sent(user_id: str, report_id: str, detail: str = SENT_DETAIL) -> None:
    """The case history's entry for a PDF sent here: the account and the
    case only. Best effort, as the website's export entry: a busy database
    must not take back a PDF already sent."""
    from app.reports.models import User

    db = SessionLocal()
    try:
        audit(db, db.get(User, user_id), "exported", report_id, detail=detail)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Couldn't record a Telegram PDF of report %s: %s", report_id, type(exc).__name__)
    finally:
        db.close()


@dataclass
class Listed:
    report_id: str
    label: str
    draft: bool


@dataclass
class MyReports:
    linked: bool
    items: list = field(default_factory=list)
    # The account's temporary password isn't changed yet: nothing listed
    # (as a tap is refused: review L1).
    password: bool = False


def _label(report: Report, now_year: int) -> str:
    """"REF-1A2B3C · 4 Dec · Honda Zentra", "· draft" after a draft's. No
    plate: a make or model with the plate in it is left out."""
    data = report.data or {}
    vehicle = data.get("vehicle_info") or {}
    plate = _squash(vehicle.get("plate_number"))
    car = " ".join(str(v).strip() for v in (vehicle.get("make"), vehicle.get("model")) if v and str(v).strip())
    if plate and plate in _squash(car):
        car = ""
    parts = [case_ref(report.id, data)]
    created = as_utc(report.created_at)
    if created is not None:
        local = created.astimezone(SG_TIME)
        parts.append(f"{local.day} {local:%b}" + (f" {local.year}" if local.year != now_year else ""))
    if car:
        parts.append(car[:30])
    label = " · ".join(parts)
    if is_draft(report):
        label += " · draft"
    return label


def my_reports(external_id: str, user_id: str) -> MyReports:
    """The account's own last MY_REPORTS cases, newest first, drafts
    included (tapping one says "still in progress"). Blocking."""
    from app.auth.core import utc_now

    db = SessionLocal()
    try:
        account = linked_user(db, external_id)
        _commit_quietly(db)
        if account is None or account.id != user_id:
            return MyReports(linked=False)
        if account.must_change_password:
            return MyReports(linked=True, password=True)
        rows = (
            db.query(Report)
            .filter(Report.owner_id == account.id)
            .order_by(Report.created_at.desc(), Report.id.desc())
            .limit(MY_REPORTS)
            .all()
        )
        year = utc_now().astimezone(SG_TIME).year
        return MyReports(linked=True, items=[Listed(r.id, _label(r, year), is_draft(r)) for r in rows])
    finally:
        db.close()
