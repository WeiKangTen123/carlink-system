import asyncio
import copy
import json
import logging
import math
import os
import re
import shutil
import uuid
from typing import Literal, Optional
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, UploadFile, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import update
from sqlalchemy.orm import defer
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger(__name__)

# The api container runs `uvicorn app.api.main:app`, which gives a handler
# only to its own loggers ("uvicorn", "uvicorn.access"; neither passes lines
# on to the root), so the app's INFO lines went nowhere and its errors came
# out bare. One root handler for everything else: uvicorn's lines aren't
# printed twice. Does nothing if app/main.py has set logging up already.
logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
# httpx logs every request URL at INFO, and a Telegram Bot API URL carries
# the bot token (POST /setup/test/telegram): see app/main.py.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

from app.ai import company_seal

class _QuietHealthProbes(logging.Filter):
    """Drops uvicorn's access line for a passing health probe: the
    containers' healthchecks ask every half minute (infra/
    docker-compose.prod.yml), which would bury the real requests in the log.
    A failing probe (any status but 200) is still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            path, status = str(args[2]).split("?", 1)[0], args[4]
            if path in ("/health", "/health/deep") and status == 200:
                return False
        return True


logging.getLogger("uvicorn.access").addFilter(_QuietHealthProbes())

from app.ai import keys as own_keys
from app.ai import quota_guard
from app.ai import runs as run_log
from app.ai import secretbox
from app.ai.keys import AiUnavailable
from app.api import limits
from app.api.ai_accuracy import router as ai_accuracy_router
from app.api.ai_allowance import router as ai_allowance_router
from app.api.ai_keys import router as ai_keys_router
from app.api.ai_runs import router as ai_usage_router
from app.api.annexes import router as annexes_router
from app.api.catalogue import router as catalogue_router
from app.api.component_queue import router as component_queue_router
from app.api.components import router as components_router
from app.api.fittings import router as fittings_router  # noqa: E402  (after the logging set-up, as every import here)
from app.api.csp_report import router as csp_report_router
from app.api.library import router as library_router
from app.api.auth import case_recipient, recipient_still_active, router as auth_router
from app.api.inbox import clear_stale_run, router as inbox_router
from app.api.l1_rules import router as l1_rules_router  # noqa: E402  (after the logging set-up, as every import here)
from app.api.learned_links import router as learned_links_router  # noqa: E402  (after the logging set-up, as every import here)
from app.api.measure import router as measure_router  # noqa: E402  (after the logging set-up, as every import here)
from app.api.observations import router as observations_router
from app.api.parts import own_prices_for_case, price_book_for_case, router as parts_router, settle_sent_lines
from app.api.prices import router as prices_router
from app.api.promotion import router as promotion_router  # noqa: E402  (after the logging set-up, as every import here)
from app.api.retention import router as retention_router
from app.api.signup import router as signup_router
from app.api.telegram_link import router as telegram_link_router
from app.api.intake import (
    MAX_PHOTOS_PER_CASE,
    UNKNOWN_SUGGESTION,
    SuggestionDecideRequest,
    bad_action,
    hold_write_lock,
    router as intake_router,
)
from app.auth import chat_links
from app.auth.core import CurrentUser, audit, reopened_cases, report_history
from app.auth.deps import (
    CASE_NOT_FOUND,
    ApiError,
    can_view_file,
    current_user,
    editable_case,
    not_allowed,
    require_admin,
    visible_case,
)
from app.auth.middleware import LOCAL_DEV_ORIGIN, AuthMiddleware
from app.auth.passwords import HashingBusy
from app.auth.permissions import (
    PUBLIC_CHANNEL,
    can_assign,
    can_delete_case,
    can_reopen,
    can_sign_off,
    can_view_all_cases,
    in_inbox,
    is_public,
    is_staff,
    list_scope,
)
from app.channels.whatsapp import router as whatsapp_router
from app.config import settings
from app.intake import pipeline, public
from app.intake.cleanup import draft_deletes_at, last_photo_at
from app.intake.photos import first_photo_paths, is_readable_image, remove_intake_dir
from app.reports import accuracy, annex_lines, knowledge, observations, owners, retention, suggestions, synthesize_annexes
from app.parts import catalogue
from app.parts import components as learned_components
from app.parts import learn, learned_links
from app.parts.prefill import item_key, item_source, sync_annex_a, unpriced_rows
from app.ops import health as ops_health
from app.ops import stack as ops_stack
from app.reports.case_delete import delete_case_parts, forget_sign_off
from app.reports.db import SessionLocal, db_url, init_db
from app.reports.filing import PHOTO_INDEX_KEYS, ai_read_for
from app.reports.review import (
    labour_message,
    labour_missing,
    list_counts,
    missing_before_sign_off,
    must_have_message,
    open_summary,
    prices_message,
    review_state,
    unconfirmed_prices,
)
from app.intake.photos import photo_label
from app.ai.client import get_client, reset_client_cache
from app.reports.models import ApiKey, AppSetting, IntakeSession, Report, User, gen_id, iso_utc
from app.reports.taxonomy import (
    BODY_TYPES,
    CANONICAL_DAMAGE_TYPES,
    CANONICAL_PARTS,
    CANONICAL_SEVERITIES,
    CAR_MAP_PARTS,
    FIRM_CONDITION_COMMON,
    FIRM_CONDITION_TOKENS,
    FIRM_PART_NAMES,
    FIRM_PART_NAMES_HATCH,
    FIRM_REMARKS,
    FIRM_WHOLE_CONDITIONS,
    MODEL_BODY_TYPES,
    OTHER_PART,
    body_type_for,
    clean_part_name,
    damage_type_from_tokens,
    firm_condition,
    known_part,
    parse_condition,
)
from app.reports.schema import DamageSummaryItem, SecurityIncidentDraft, SignOffInfo
from app.rendering.renderer import RenderBusy, render_pdf
from app.storage.files import (
    NOT_A_PHOTO,
    PHOTO_TOO_LARGE,
    PhotoNotStored,
    generate_preview,
    generate_thumbnail,
    photo_bomb,
    remove_incident_dirs,
    report_pdf_path,
    save_photo,
    shrink_oversized,
    tmp_dir,
    to_preview_url,
    to_public_url,
    to_thumbnail_url,
)
from app.storage.photo_metadata import REQUEST_WAIT_SECONDS, strip_metadata


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # The stack this database belongs to (app/ops/stack.py): what
    # infra/restore.sh reads to keep production's copies out of staging.
    ops_stack.record_stack()
    # Own AI keys: this process is the one that makes the secret if there
    # isn't one, and seals the canary the bot checks (ai/secretbox.py).
    secretbox.startup(create=True)
    # Company AI keys saved plain before they were sealed: sealed now only
    # with SEAL_COMPANY_KEYS=on (ai/company_seal.py). Never stops the start.
    company_seal.startup()
    Path(settings.storage_dir).mkdir(parents=True, exist_ok=True)
    # C1: which switches this process reads with, once (ai/profile.py; each
    # AI run's stamp carries the id too). A failure is one warning line, no
    # traceback: the stamp is not critical, and staging's log check fails on
    # tracebacks.
    try:
        from app.ai.profile import lane, profile_id, release

        logger.info("Detection profile: %s, lane %s, release %s (python -m app.ai.profile --json lists its "
                    "settings)", profile_id(), lane(), release())
    except Exception as exc:
        logger.warning("Couldn't make the detection profile (%s)", type(exc).__name__)
    if settings.run_background_cleanup:
        from app.intake.cleanup import start_background_cleanup

        start_background_cleanup()
    yield


# The API docs list every route to anyone signed in, which with open signup
# is anyone. Off unless ENABLE_API_DOCS=true; app.openapi() works either way.
_docs = settings.enable_api_docs
app = FastAPI(
    title="Carlink Bot Service API",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)
# Every request needs a signed-in user (app/auth/middleware.py), except
# /health and signing in itself. Added before CORS so CORS wraps it: a 401
# still carries CORS headers in local dev instead of looking like a network
# error.
app.add_middleware(AuthMiddleware)
# CORS is only needed in local development, where the dashboard (:3000) and
# this API (:8000) are different origins. In production the browser reaches
# the API same-origin through nginx (/api/), so no other origin is allowed:
# the previous pattern matched any host merely containing "carlink" or
# "sslip.io", which with credentials allowed would let such a site read the
# API as the signed-in user.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=LOCAL_DEV_ORIGIN.pattern,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# The WhatsApp webhook is unauthenticated (no Twilio signature check) and
# fetches a caller-supplied media URL server-side, so it is only exposed on
# a deployment that actually uses WhatsApp. (Behind AuthMiddleware it would
# now refuse Twilio anyway; it needs a signature check before it can be
# made public again.)
if settings.twilio_account_sid and settings.twilio_auth_token:
    app.include_router(whatsapp_router)
app.include_router(auth_router)
app.include_router(signup_router)
app.include_router(parts_router)
app.include_router(annexes_router)
app.include_router(library_router)
app.include_router(components_router)
app.include_router(fittings_router)
app.include_router(component_queue_router)
app.include_router(intake_router)
app.include_router(ai_keys_router)
app.include_router(telegram_link_router)
app.include_router(inbox_router)
app.include_router(ai_usage_router)
app.include_router(ai_allowance_router)
app.include_router(catalogue_router)
app.include_router(ai_accuracy_router)
app.include_router(observations_router)
# Step 4B: the learned links' admin preview (shadow).
app.include_router(learned_links_router)
# Step 4D: the promotion candidates (read only).
app.include_router(promotion_router)
# Step 4C: Settings > AI accuracy > Measure, and the learned-link switches.
app.include_router(measure_router)
# The L1 rule switches (L1-switch-plan.md): Measure's L1 rules and their switches.
app.include_router(l1_rules_router)
app.include_router(prices_router)
# Browsers' CSP Report-Only reports (infra/nginx.conf): public, log-only.
app.include_router(csp_report_router)
app.include_router(retention_router)


@app.exception_handler(HashingBusy)
async def _hashing_busy(request: Request, exc: HashingBusy):
    return JSONResponse({"detail": "The server is busy. Try again in a moment."}, status_code=503)


@app.exception_handler(ApiError)
async def _api_error(request: Request, exc: ApiError):
    return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(AiUnavailable)
async def _ai_unavailable(request: Request, exc: AiUnavailable):
    """The person's AI isn't available (ai/keys.py): no key of theirs works
    and they may not use the company's. Same shape as ApiError."""
    return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=409)


def blank_sign_off() -> dict:
    """data["sign_off"] for a case nobody has signed. Only /sign-off and
    /reopen write sign_off: every other save keeps the stored one (or this),
    whatever the request carries -- otherwise a case could be saved as
    "Signed Off" by anyone, under any name."""
    return SignOffInfo().model_dump()

# The only parts of storage_dir that are meant to be downloadable: case
# photos/PDFs and in-progress intake photos. storage_dir also holds the
# SQLite database (carlink.db, -wal, -shm), tmp uploads and any backups, and
# the mount used to publish all of it -- the live database was downloadable
# at /files/carlink.db until 2026-10-21. nginx enforces the same allowlist.
_PUBLIC_FILE_PREFIXES = ("incidents/", "intake/")


class _ImmutableStaticFiles(StaticFiles):
    """Serves /files with long-lived caching and on-the-fly preview/thumbnail generation.

    Stored photos are write-once at a given path -- a report's photo_00.jpg
    is never rewritten in place -- so they can be cached hard. A case's PDF
    is not: report_v1.pdf is rendered again in place after every save, so
    it is sent with no-store (a cached copy showed old figures after an
    edit, and outlived signing out); its address also carries ?v= (_pdf_url).
    Missing preview/thumbnail files are dynamically generated on first
    request so existing cases get high-speed previews automatically.
    """

    async def get_response(self, path: str, scope):
        # get_path() has already normalized the path, so ".." segments are
        # resolved before this check rather than slipping past it.
        if not path.replace("\\", "/").startswith(_PUBLIC_FILE_PREFIXES):
            raise HTTPException(status_code=404)
        # Only people who may see the case get its files, and anyone else
        # the same "not found" as for a file that doesn't exist. Checked
        # before super(), whose lookup_path would otherwise make a missing
        # thumbnail or preview for whoever asked. (Here rather than in a
        # middleware: only this sees the path after ".." is resolved.)
        user = scope.get("state", {}).get("user")
        if user is None or not await run_in_threadpool(can_view_file, user, path):
            raise HTTPException(status_code=404)
        resp = await super().get_response(path, scope)
        if path.lower().endswith(".pdf"):
            # Rewritten in place after every save (report_v1.pdf): never
            # kept by the browser (nginx sends the same).
            resp.headers["Cache-Control"] = "no-store"
        elif path.replace("\\", "/").startswith("intake/"):
            # A draft's photos (a public report's among them) go when it is
            # discarded, withdrawn or swept: a browser keeps them an hour at
            # most, not a year (review L4).
            resp.headers["Cache-Control"] = "private, max-age=3600"
        return resp

    def lookup_path(self, path: str):
        full_path, stat_result = super().lookup_path(path)
        if stat_result is None and self.directory:
            p = Path(self.directory) / path
            if p.name.endswith("_preview.webp"):
                stem = p.stem.replace("_preview", "")
                for ext in (".jpg", ".jpeg", ".png", ".webp", ".JPG", ".JPEG", ".PNG"):
                    orig = p.parent / f"{stem}{ext}"
                    if orig.exists():
                        generate_preview(str(orig))
                        return super().lookup_path(path)
            elif p.name.endswith("_thumb.jpg"):
                stem = p.stem.replace("_thumb", "")
                for ext in (".jpg", ".jpeg", ".png", ".webp", ".JPG", ".JPEG", ".PNG"):
                    orig = p.parent / f"{stem}{ext}"
                    if orig.exists():
                        generate_thumbnail(str(orig))
                        return super().lookup_path(path)
        return full_path, stat_result

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        # "private": case photos need a sign-in, so shared caches must not
        # keep copies (nginx sets the same on /files/; /api/files/ gets this).
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        return resp


Path(settings.storage_dir).mkdir(parents=True, exist_ok=True)
app.mount("/files", _ImmutableStaticFiles(directory=settings.storage_dir), name="files")


def _pdf_url(pdf_path: str | None) -> str | None:
    """The /files address of a case's stored PDF, with ?v=<the file's
    mtime>: report_v1.pdf is rendered again in place after a save, so the
    address changes with it and a preview never shows the copy from before
    the edit. None while there is no PDF on disk (the dashboard then asks
    GET /reports/{id}/download, which renders it)."""
    if not pdf_path:
        return None
    try:
        version = Path(pdf_path).stat().st_mtime_ns
    except OSError:
        return None
    return f"{to_public_url(pdf_path)}?v={version}"


def _refuse_intake_draft(r: Report) -> None:
    """Unfinished intakes (status "intake") are only handled through
    /intake. Run through these older endpoints, a draft got signed off or
    reopened with its photos still in storage/intake/ (never attached, and
    leaked on delete), got a PDF showing raw "@<photo id>" references, or
    had invented quantum written into it by AI Auto-Map."""
    if r.status == "intake":
        raise HTTPException(
            status_code=409,
            detail="This is an unfinished intake -- finish it in New Intake first.",
        )


Scope = Optional[Literal["mine", "all", "unassigned"]]


def _scoped(query, user: CurrentUser, requested: str | None):
    """Narrows a Report query to the cases a list covers for this user
    (permissions.list_scope): their own, every case, or the Unassigned
    ones. Lists, counts and charts all go through this. Never public
    reports nobody has taken: those are the Public Inbox's (api/inbox.py),
    and a NULL channel on an older row still lists (review H2)."""
    scope = list_scope(user, requested)
    if scope is None:
        raise ApiError(403, "You can only list your own cases.", "scope_not_allowed")
    query = query.filter(public.not_untaken_clause())
    if scope == "mine":
        return query.filter(Report.owner_id == user.id)
    if scope == "unassigned":
        return query.filter(Report.owner_id.is_(None))
    return query


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/health/deep")
def health_deep(request: Request) -> JSONResponse:
    """The database answers and storage is writable (app/ops/health.py):
    the api container's own healthcheck. Only from inside the container --
    through nginx it doesn't exist -- and cached for a few seconds, so it
    can't be used to load the server. 503 when a check fails."""
    if not ops_health.is_local(request.client.host if request.client else None, request.headers):
        raise HTTPException(status_code=404)
    result = ops_health.deep_status(ops_health.sqlite_path(db_url), settings.storage_dir)
    if result["status"] != "ok":
        logger.warning("Deep health check failed: %s", result["checks"])
    # The answer says only which check failed; the why (an error's own text)
    # stays in the log line above (CodeQL #55).
    checks = {name: "ok" if str(v).startswith("ok") else "fail" for name, v in result["checks"].items()}
    return JSONResponse({"status": result["status"], "checks": checks},
                        status_code=200 if result["status"] == "ok" else 503)


def _attention_fields(
    r: Report, data: dict, session: IntakeSession | None, last_photo: datetime | None, reopened: bool, now: datetime
) -> dict:
    """What GET /reports adds for the Overview's "Needs attention" list.
    Never the run's free-text error or whose run it was (both may name a
    person or quote Google), and nothing from a public sender's details.

    intake_stage: a draft's stage as the wizard shows it -- a run or a
    filing a restart cut off is "failed", the filing one with error code
    filing_interrupted (pipeline.shown_state); None for a filed case, or a
    draft with no progress row. intake_error_code: that code (ai/keys'
    AiUnavailable codes, filing_interrupted) when the stage is failed.
    draft_deletes_at: when the idle sweep would delete the draft if
    nobody works on it (cleanup.draft_deletes_at, the sweep's own rule);
    None while a run or filing is under way, and for a filed case.
    unpriced_rows: a filed case's Annex A lines with no estimate yet, stale
    ones left out (prefill.unpriced_rows). annex_b_empty: a filed case not
    signed off whose Annex B has no line and isn't marked "No labour"
    (review.labour_missing, which blocks its sign-off; owner, 10 Dec
    2026); False for a draft and a signed-off case. reopened: signed off once,
    reopened since, not signed off again (core.reopened_cases).
    needs_you / to_check: a filed case's field review (app/reports/
    review.py) -- the items only a person can fill in that are still
    empty (unpriced Annex A lines among them), and the AI guesses, usual
    wordings and past-case prices nobody has confirmed; 0 for a draft
    (the wizard shows its own) and for a signed-off case. From the row
    as loaded (data and ai_draft): no query of its own."""
    if r.status != "intake":
        return {
            "intake_stage": None,
            "intake_error_code": None,
            "draft_deletes_at": None,
            "unpriced_rows": unpriced_rows(data),
            "annex_b_empty": not _is_signed_off(r) and labour_missing(data),
            "reopened": reopened,
            **_review_totals(r, data),
        }
    stage = error_code = deletes_at = None
    if session is not None:
        stage, _error, error_code, _error_by = pipeline.shown_state(session, now)
        deletes_at = draft_deletes_at(session, r, last_photo, now)
    return {
        "intake_stage": stage,
        "intake_error_code": error_code if stage == "failed" else None,
        "draft_deletes_at": iso_utc(deletes_at) if deletes_at else None,
        "unpriced_rows": 0,
        "annex_b_empty": False,
        "reopened": False,
        "needs_you": 0,
        "to_check": 0,
    }


def _case_review(r: Report) -> dict:
    """review.review_state for a filed case, from its own row."""
    data = r.data or {}
    return review_state(data, r.ai_draft, data.get("photo_index"), signed_off=_is_signed_off(r))


def _safe_review(r: Report) -> dict | None:
    """GET /reports/{id}'s review, or None (the page shows no marks) when the
    case's data can't be read as one -- never a failed page."""
    try:
        return _case_review(r)
    except Exception:
        logger.exception("Could not work out the field review of case %s", r.id)
        return None


def _review_totals(r: Report, data: dict) -> dict:
    """GET /reports' needs_you / to_check. A case whose data can't be read
    as a review counts 0 rather than failing the whole list."""
    try:
        needs, check = list_counts(_case_review(r))
    except Exception:
        logger.exception("Could not work out the field review of case %s for the list", r.id)
        needs = check = 0
    return {"needs_you": needs, "to_check": check}


@app.get("/reports")
def list_reports(scope: Scope = None, user: CurrentUser = Depends(current_user)) -> list[dict]:
    """?scope=mine|all|unassigned. Plain users only ever get their own
    cases; "see all" staff default to their own, admins to all."""
    db = SessionLocal()
    try:
        reports = _scoped(db.query(Report), user, scope).order_by(Report.created_at.desc()).all()
        owner_rows = owners.owners_by_id(db, {r.owner_id for r in reports})
        # TG-... of the reports the public sent, in one query.
        references = public.references_for(db, [r.id for r in reports if r.channel == PUBLIC_CHANNEL])
        # What the Overview's "Needs attention" reads, a query each for the
        # whole list, never one per case: drafts' first photos and progress
        # (the AI draft left unloaded: nothing here reads it), when the idle
        # sweep would delete them, and which filed cases were reopened.
        draft_ids = [r.id for r in reports if r.status == "intake"]
        first_photos = first_photo_paths(db, draft_ids)
        sessions = {}
        if draft_ids:
            query = db.query(IntakeSession).options(defer(IntakeSession.ai_draft))
            sessions = {s.report_id: s for s in query.filter(IntakeSession.report_id.in_(draft_ids))}
        last_photos = last_photo_at(db, draft_ids)
        reopened = reopened_cases(db, [r.id for r in reports if r.status != "intake"])
        now = datetime.now(timezone.utc)
        result = []
        for r in reports:
            data = r.data or {}
            # Same make+model-else-vehicle_details fallback StudioApp.tsx
            # already uses for its own header -- added because the
            # dashboard's list views only had `category` to show per case,
            # and every real report here has the same category ("Vehicle
            # Collision or Damage"), making every row look identical.
            vehicle_info = data.get("vehicle_info") or {}
            raw_vname = " ".join(filter(None, [vehicle_info.get("make"), vehicle_info.get("model")])) or data.get("vehicle_details")
            thumbnail_url = to_thumbnail_url(r.photo_paths[0]) if r.photo_paths else None
            if r.status == "intake":
                # An unfinished intake: photos are still in storage/intake/
                # (see api/intake.py), and the guesses below would label a
                # draft nobody has described yet as some specific car.
                raw_vname = raw_vname or "New intake (in progress)"
                thumbnail_url = to_thumbnail_url(first_photos[r.id]) if r.id in first_photos else None
            elif not raw_vname or raw_vname.strip() in ("", "None", "None None"):
                # Unrecorded stays unrecorded (the dashboard shows "Vehicle
                # not recorded"). This used to guess from description words
                # and plate prefixes ("SLJ..." -> Honda Civic 1.6), falling
                # back to "Passenger Sedan".
                raw_vname = None
            vehicle_name = raw_vname

            # Same damage_summary-else-damaged_parts fallback used in the
            # dashboard and get_analytics_summary -- lets the Overview
            # page's priority queue rank and label cases without having to
            # fetch every full report just to read two fields.
            damage_items = data.get("damage_summary") or data.get("damaged_parts") or []
            insurance = data.get("insurance_details") or {}
            recommendations = data.get("recommendations") or {}
            police_report = data.get("police_report") or {}
            result.append({
                "id": r.id,
                "type": r.type,
                "status": r.status,
                "channel": r.channel,
                "created_at": iso_utc(r.created_at),
                "location": data.get("location"),
                "category": data.get("category"),
                "thumbnail_url": thumbnail_url,
                "plate_number": vehicle_info.get("plate_number"),
                "vehicle_name": vehicle_name,
                "severity_level": data.get("severity_level"),
                "damage_count": len(damage_items),
                "accident_type": data.get("accident_type"),
                "incident_datetime": data.get("incident_datetime"),
                "estimated_repair_cost": insurance.get("estimated_repair_cost"),
                "final_approved_cost": insurance.get("final_approved_cost"),
                "insurer_name": insurance.get("insurer_name"),
                "workshop_assigned": insurance.get("workshop_assigned"),
                "claim_type": insurance.get("claim_type"),
                "disassembly_required": recommendations.get("disassembly_required"),
                "reported_to_police": police_report.get("reported_to_police"),
                "owner": owners.owner_dict(owner_rows.get(r.owner_id)),
                "public_reference": references.get(r.id),
                # Our Ref (None until staff issue one) and who asked for the
                # report, as the cover page records them -- from the case
                # data only, never from a public sender's details.
                "report_id": data.get("report_id") or None,
                "requested_by": (data.get("cover_page") or {}).get("requested_by") or None,
                **_attention_fields(r, data, sessions.get(r.id), last_photos.get(r.id), r.id in reopened, now),
            })
        return result
    finally:
        db.close()


# The duplicate-plate warning (GET /reports/same-plate) lists this many.
SAME_PLATE_LIMIT = 5


def _plate_key(plate: str | None) -> str:
    """A plate as it is compared: its letters and digits only, upper case
    ("tst 1001-a", "TST.1001A", "TST\u00a01001\u2013A" and "TST1001A" are
    the same car). The one rule, here only (review L1): GET /reports/same-
    plate compares in Python, not SQL; the dashboard's lib/samePlate.ts
    plateKey keeps the same characters before it asks."""
    return "".join(ch for ch in (plate or "").upper() if ch.isalnum())


@app.get("/reports/same-plate")
def same_plate_cases(plate: str = "", exclude: str | None = None, user: CurrentUser = Depends(current_user)) -> dict:
    """The cases this person may list (GET /reports' rule: plain users their
    own, "see all" staff and admins every case) whose plate is `plate`,
    newest first, at most SAME_PLATE_LIMIT: the New case wizard and the
    Cover page warn "there's already a case for this plate" -- a warning,
    never a block. Drafts count, signed-off cases too (flagged); `exclude`
    is the case being edited. Fewer than 3 characters: no matches, nothing
    asked. Read only."""
    key = _plate_key(plate)
    if len(key) < 3:
        return {"plate": key, "matches": []}
    plate_col = Report.data["vehicle_info"]["plate_number"].as_string()
    db = SessionLocal()
    try:
        scope = "all" if list_scope(user, "all") == "all" else "mine"
        query = db.query(
            Report.id,
            Report.status,
            Report.created_at,
            Report.owner_id,
            plate_col.label("plate_number"),
            Report.data["report_id"].as_string().label("our_ref"),
            Report.data["sign_off"]["status"].as_string().label("sign_off_status"),
        )
        query = _scoped(query, user, scope).filter(plate_col.isnot(None))
        if exclude:
            query = query.filter(Report.id != exclude)
        # Compared here with _plate_key, the one rule: only the plate, the
        # ref and the dates are read, never the whole case data.
        rows = [row for row in query.order_by(Report.created_at.desc()) if _plate_key(row.plate_number) == key]
        rows = rows[:SAME_PLATE_LIMIT]
        owner_rows = owners.owners_by_id(db, {row.owner_id for row in rows})
        return {
            "plate": key,
            "matches": [
                {
                    "id": row.id,
                    "report_id": (row.our_ref or "").strip() or None,
                    "plate_number": row.plate_number,
                    "status": row.status,
                    "signed_off": row.status == "Signed Off" or row.sign_off_status == "Signed Off",
                    "created_at": iso_utc(row.created_at),
                    "owner": owners.owner_dict(owner_rows.get(row.owner_id)),
                }
                for row in rows
            ],
        }
    finally:
        db.close()


@app.get("/reports/{report_id}")
def get_report(report_id: str, user: CurrentUser = Depends(visible_case)) -> dict:
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        # Owner, what this user may do (the buttons follow it), and for an
        # admin on an Unassigned case, who it should probably go to. On a
        # report from the public, who sent it (else None).
        access = {**owners.access_fields(db, r, user), "public_submission": public.submission_info(db, r)}

        if r.status == "intake":
            # Unfinished intake -- the dashboard sends these to the intake
            # wizard (GET /intake/{id}) instead. Returned bare: synthesizing
            # annexes and rendering a PDF for a draft with no confirmed facts
            # yet would be wasted work and persist made-up quantum on it.
            return {
                "id": r.id,
                "type": r.type,
                "status": r.status,
                "channel": r.channel,
                "data": r.data,
                "photo_urls": [],
                "photo_thumb_urls": [],
                "photo_preview_urls": [],
                "pdf_url": None,
                "created_at": iso_utc(r.created_at),
                "ai_read": None,  # the wizard reads the draft's AI values from GET /intake/{id}
                "ai_read_photos": {},
                "review": None,  # and its review
                **access,
                **_learned_components(db, r),
            }

        # Opening a case used to "ensure" annexes by synthesizing and saving
        # them -- a plain GET wrote invented quantum into the case. Annexes
        # now only change through the surveyor's own edits or the explicit
        # "fill derived fields" action (POST /reports/{id}/ai-enrich).

        # Opening a case never renders the PDF (it used to, when a save had
        # dropped it: seconds of Chromium inside the page load, past the
        # dashboard's 8 s limit on a big case). pdf_url is the stored PDF,
        # or None; the preview and the downloads ask GET .../download, which
        # renders it then ("Preparing PDF..."), with its own 429 / 503.

        existing_photos = [p for p in (r.photo_paths or []) if Path(p).exists()]
        photo_urls = [to_public_url(p) for p in existing_photos]
        photo_thumb_urls = [to_thumbnail_url(p) for p in existing_photos]
        photo_preview_urls = [to_preview_url(p) for p in existing_photos]
        # What the AI read for the cover fields, and from which photo, so
        # the Cover tab can tag a field whose value is still the AI's. From
        # Report.ai_draft alone; never printed, never in data.
        ai_read, ai_read_photos = ai_read_for(r.ai_draft, (r.data or {}).get("photo_index"))

        return {
            "id": r.id,
            "type": r.type,
            "status": r.status,
            "channel": r.channel,
            # Each Annex A line with its line_id -- a line stored before ids
            # with the one its case's next write gives it (Stage 1 review H2,
            # annex_lines.with_line_ids); nothing written here.
            "data": annex_lines.with_line_ids(r.data),
            "photo_urls": photo_urls,
            "photo_thumb_urls": photo_thumb_urls,
            "photo_preview_urls": photo_preview_urls,
            "pdf_url": _pdf_url(r.pdf_path),
            "created_at": iso_utc(r.created_at),
            # Who created, edited, signed off, reopened and assigned it.
            "history": report_history(db, r),
            "ai_read": ai_read,
            "ai_read_photos": ai_read_photos,
            # Field review (app/reports/review.py): per field, damage item
            # and Annex row whether the AI read it, it is to check, it needs
            # a person, or a person confirmed it; with counts per section.
            "review": _safe_review(r),
            # What the AI did on this case and its draft (app/ai/runs.py),
            # newest first: the Case record drawer's list, and tab 1's "AI
            # read 14 of 41 photos" line (null when the AI never read it).
            "ai_runs": run_log.summaries(db, r.id, viewer=user),
            "ai_last_read": run_log.last_read(db, r.id, len(r.photo_paths or [])),
            **access,
            # Step 3B: the learned components the case uses (key -> its
            # wording, 3D zone, status), for "prints as" and the 3D marker;
            # absent when it uses none, as before.
            **_learned_components(db, r),
            # For admins while RETENTION_CLEANUP isn't off: the case's hold
            # and when it (and a public reporter's details) is due
            # (reports/retention.case_fields); absent otherwise, as before.
            **retention.case_fields(r, user),
        }
    finally:
        db.close()


def _learned_components(db, r) -> dict:
    """{"components": {key: component}} for a case using learned
    components (step 3B, parts/components.case_components); {} for one
    using none -- its answer is as before -- or when they can't be read.
    A self-signup's case gets no merge note pointing at a seed (review-3d
    H1: owner_sees_seeds)."""
    try:
        found = learned_components.case_components(
            db, r.data, seeds=learned_components.owner_sees_seeds(db, r)
        )
    except Exception:
        logger.exception("Could not read the learned components of a case")
        return {}
    return {"components": found} if found else {}


def _audit_export(db, user: CurrentUser, r: Report, detail: str) -> None:
    """History entry "exported" (pdf | pdf-no-photos | xlsx): the case left
    the server as a file. Best effort: a busy database must not stop the
    download the person asked for."""
    try:
        audit(db, user, "exported", r.id, detail=detail)
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Couldn't record the %s export of report %s: %s", detail, r.id, type(exc).__name__)


def _report_filename(r: Report, ext: str, suffix: str = "") -> str:
    """"<Our Ref or REF-xxxxxx> <plate>.<ext>": the firm names its report
    files by reference and plate ("CL 10001 TST 2002 B.xls"). REF- and the
    case id stand in while no Our Ref is issued -- never a made-up CL
    number. Characters a file name can't carry become "-"."""
    data = r.data or {}
    ref = (data.get("report_id") or "").strip() or f"REF-{r.id[:6].upper()}"
    plate = ((data.get("vehicle_info") or {}).get("plate_number") or "").strip()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", " ".join(p for p in (ref, plate) if p) + suffix).strip(" .")
    return f"{name}.{ext}"


_NO_STORE = {"Cache-Control": "no-store"}


@app.get("/reports/{report_id}/download")
@app.head("/reports/{report_id}/download")
def download_report_pdf(request: Request, report_id: str, photos: int = 1, user: CurrentUser = Depends(visible_case)):
    """The report PDF. ?photos=0: the same pages without the photo
    appendix, rendered now into "<id>_nophotos.pdf" and never kept on
    r.pdf_path -- that is the full report, the one every save invalidates.
    A GET is an export in the case history (HEAD only asks)."""
    from fastapi.responses import FileResponse
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)

        if photos == 0:
            with limits.render_turn(user):
                out = Path(report_pdf_path(r.id)).with_name(f"{r.id}_nophotos.pdf")
                # Rendered beside the final name and swapped in whole: two
                # people asking at once must not read each other's half file.
                tmp = out.with_name(f"{out.stem}.{uuid.uuid4().hex[:8]}.part.pdf")
                nophotos_path = str(out)
                try:
                    render_pdf(r.data or {}, r.photo_paths or [], str(tmp), report_id=r.id, include_photos=False)
                    tmp.replace(out)
                except RenderBusy as exc:
                    raise limits.render_busy() from exc
                except Exception as exc:
                    logger.error("Failed to render the no-photos PDF for report %s: %s", r.id, exc)
                    raise HTTPException(status_code=503, detail="PDF generation currently unavailable.") from exc
            if request.method == "GET":
                _audit_export(db, user, r, "pdf-no-photos")
            return FileResponse(
                path=nophotos_path, filename=_report_filename(r, "pdf", " (no photos)"), media_type="application/pdf", headers=_NO_STORE
            )

        pdf_path = r.pdf_path
        if not pdf_path or not Path(pdf_path).exists():
            # 429 render_busy / render_limit if this person may not render now.
            with limits.render_turn(user):
                target_pdf_path = report_pdf_path(r.id)
                try:
                    render_pdf(r.data or {}, r.photo_paths or [], target_pdf_path, report_id=r.id)
                except RenderBusy as exc:
                    raise limits.render_busy() from exc
                except Exception as exc:
                    logger.error("Failed to render PDF for report %s download: %s", r.id, exc)
                    raise HTTPException(status_code=503, detail="PDF generation currently unavailable.") from exc
            r.pdf_path = target_pdf_path
            db.commit()

        if not r.pdf_path or not Path(r.pdf_path).exists():
            raise HTTPException(status_code=503, detail="PDF generation currently unavailable.")

        if request.method == "GET":
            _audit_export(db, user, r, "pdf")
        return FileResponse(
            path=r.pdf_path,
            filename=_report_filename(r, "pdf"),
            media_type="application/pdf",
            # Not kept by the browser: a cached copy outlives signing out and
            # losing access to the case (reassigned, account unticked).
            headers=_NO_STORE,
        )
    finally:
        db.close()


@app.get("/reports/{report_id}/download.xlsx")
def download_report_xlsx(report_id: str, user: CurrentUser = Depends(visible_case)):
    """The report as the firm's four-sheet workbook (Cover Page, Annex A,
    Annex B, Annex C -- rendering/xlsx_export.py), made now from the case
    data. openpyxl only, no Chromium: cheap enough that nothing is kept."""
    from fastapi.responses import FileResponse

    # Imported here so the API still starts, and every other route works,
    # if the workbook exporter can't be imported on a deployment.
    from app.rendering.xlsx_export import render_xlsx

    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        out = Path(report_pdf_path(r.id)).with_name(f"{r.id}.xlsx")
        # Written beside the final name and swapped in whole (see ?photos=0).
        tmp = out.with_name(f"{out.stem}.{uuid.uuid4().hex[:8]}.part.xlsx")
        try:
            render_xlsx(r.data or {}, str(tmp), report_id=r.id)
            tmp.replace(out)
        except Exception as exc:
            logger.error("Failed to make the Excel report for %s: %s", r.id, exc)
            raise HTTPException(status_code=503, detail="Excel export currently unavailable.") from exc
        _audit_export(db, user, r, "xlsx")
        return FileResponse(
            path=str(out),
            filename=_report_filename(r, "xlsx"),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=_NO_STORE,
        )
    finally:
        db.close()


@app.post("/reports/{report_id}/render-pdf")
def render_report_pdf_endpoint(report_id: str, user: CurrentUser = Depends(editable_case)) -> dict:
    """Explicitly triggers on-demand re-rendering of the official incident report PDF."""
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)

        # 429 render_busy / render_limit if this person may not render now.
        with limits.render_turn(user):
            target_pdf_path = report_pdf_path(r.id)
            try:
                render_pdf(r.data or {}, r.photo_paths or [], target_pdf_path, report_id=r.id)
            except RenderBusy as exc:
                raise limits.render_busy() from exc
            except Exception as exc:
                logger.error("Failed to render PDF for report %s on-demand: %s", r.id, exc)
                raise HTTPException(status_code=500, detail=f"PDF generation failed: {exc}") from exc
        r.pdf_path = target_pdf_path
        db.commit()
        return {
            "id": r.id,
            "status": "rendered",
            "pdf_url": _pdf_url(r.pdf_path),
        }
    finally:
        db.close()


ALLOWED_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
MAX_PHOTO_SIZE_BYTES = 25 * 1024 * 1024  # 25 MB


def _temp_prefix(user: CurrentUser) -> str:
    """Dashboard uploads in storage/tmp are named u{user id}-{random}, so
    only the person who uploaded one can attach it to a case
    (_checked_temp_paths). The Telegram bot's are tg-{random}."""
    return f"u{user.id}-"


# POST /reports/analyze-photos (the old edit form's Analyze: photos and a
# description drafted by the AI in one request) went on 12 Dec 2026
# (system check R-L5): the dashboard stopped calling it on 4 Nov, when
# the AI moved to the intake wizard (api/intake.py). Photos reach a
# case's edit form through upload-photos below, with no AI.


def _photo_exts(photos: list[UploadFile]) -> list[str]:
    """Each photo's extension, all checked before any is saved: these
    extensions, none meaning .jpg (400 otherwise)."""
    exts: list[str] = []
    for photo in photos:
        raw_ext = Path(photo.filename or "").suffix.lower()
        if raw_ext and raw_ext not in ALLOWED_PHOTO_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file format '{raw_ext}'. Allowed formats: {', '.join(sorted(ALLOWED_PHOTO_EXTENSIONS))}",
            )
        exts.append(raw_ext or ".jpg")
    return exts


def _save_temp_photos(photos: list[UploadFile], exts: list[str], user: CurrentUser) -> list[str]:
    """Saves them to storage/tmp as u{user id}-{random}{ext} (_temp_prefix),
    25MB each at most (413), no bomb (storage/files.photo_bomb, by the
    header: 413), and one over MAX_PHOTO_PIXELS replaced by its smaller copy
    (shrink_oversized, owner 29 Nov: named .jpg; busy 503, undecodable 400)
    -- all or none. Each one's location and other metadata removed, the
    date kept (storage/photo_metadata.strip_metadata, owner decision D7):
    these become the case's own photos, which reports and AI asks read."""
    saved_paths: list[str] = []
    try:
        td = tmp_dir()
        for photo, ext in zip(photos, exts):
            dest = td / f"{_temp_prefix(user)}{uuid.uuid4().hex}{ext}"
            with open(dest, "wb") as f:
                shutil.copyfileobj(photo.file, f)
            saved_paths.append(str(dest))
            if dest.stat().st_size > MAX_PHOTO_SIZE_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"File '{photo.filename}' exceeds maximum allowed size of 25MB.",
                )
            try:
                if photo_bomb(dest):
                    raise HTTPException(status_code=413, detail=f"'{photo.filename}': {PHOTO_TOO_LARGE}")
                # A picture Pillow can open (Pillow's own limits first) before
                # anything else reads it: not a picture, not kept (review D2).
                if not is_readable_image(dest):
                    raise HTTPException(status_code=400, detail=f"'{photo.filename}' {NOT_A_PHOTO}")
                shrunk = shrink_oversized(dest)
                if shrunk is not None:
                    saved_paths[-1] = str(shrunk)
                saved_paths[-1] = str(strip_metadata(saved_paths[-1], wait=REQUEST_WAIT_SECONDS))
            except PhotoNotStored as exc:
                raise HTTPException(status_code=exc.status, detail=f"'{photo.filename}': {exc.message}")
    except BaseException:
        for p in saved_paths:
            Path(p).unlink(missing_ok=True)
        raise
    return saved_paths


def _too_many_photos(already: int, adding: int) -> None:
    """A case holds at most MAX_PHOTOS_PER_CASE, as an intake does: 409.
    Only when photos are being added: a case from before the limit with
    more still saves its other edits."""
    if adding > 0 and already + adding > MAX_PHOTOS_PER_CASE:
        raise HTTPException(
            status_code=409,
            detail=f"A case can hold at most {MAX_PHOTOS_PER_CASE} photos, and this one has {already}. "
            f"Add at most {max(0, MAX_PHOTOS_PER_CASE - already)} more.",
        )


@app.post("/reports/{report_id}/upload-photos")
def upload_report_photos(
    report_id: str,
    photos: list[UploadFile] = File(default=[]),
    user: CurrentUser = Depends(editable_case),
) -> dict:
    """Photos for a case's edit form, with no AI at all: saved to
    storage/tmp (_save_temp_photos) and attached when the form is saved
    (PUT /reports/{id}, temp_photo_paths). Added in P4 so someone with AI
    off can still add a photo to their own case; since the old AI route
    (analyze-photos) went in Dec 2026 it is the only way in.

    Plain `def`: FastAPI runs it in its threadpool, off the event loop."""
    limits.require_disk_space()
    if not photos:
        raise HTTPException(status_code=400, detail="Choose at least one photo.")
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        # What PUT /reports/{id} would refuse to attach them to, refused
        # before anything is saved for it.
        _refuse_intake_draft(r)
        if _is_signed_off(r):
            raise HTTPException(status_code=409, detail="Report is signed off and locked. Reopen it before editing.")
        _too_many_photos(len(r.photo_paths or []), len(photos))
    finally:
        db.close()

    # The photo rules: these extensions (none means .jpg), 25MB each.
    exts = _photo_exts(photos)
    counted = limits.charge_photo_uploads(user, len(photos))
    try:
        saved_paths = _save_temp_photos(photos, exts, user)
    except BaseException:
        # All or nothing, and the photos given back to the hourly count.
        if counted:
            limits.photo_uploads.refund(user.id, len(photos))
        raise
    return {"temp_photo_paths": saved_paths}


class CreateReportRequest(BaseModel):
    draft: SecurityIncidentDraft
    temp_photo_paths: list[str] = []


# The annexes a draft carries. POST /reports and PUT /reports/{id} take them
# too (the dashboard saves them with PUT .../annex-a, -b and -c), and work
# them out as those saves do (synthesize_annexes).
ANNEX_KEYS = frozenset({"annex_a", "annex_b", "annex_c"})


def _annexes_worked_out(data: dict) -> dict:
    """A draft's annexes worked out as the annex saves work them: Annex B's
    lines kept as PUT .../annex-b keeps them (labour_lines: a line with no
    job dropped, as the PDF never prints one, the rest numbered again --
    review of #164, L1), then each figure to the cent and every total from
    the lines (synthesize_annexes)."""
    data = dict(data)
    annex_b = data.get("annex_b")
    if isinstance(annex_b, dict):
        data["annex_b"] = {**annex_b, "items": synthesize_annexes.labour_lines(annex_b.get("items") or [])}
    return synthesize_annexes.synthesize_annexes_for_report(data, scaffold_annex_a=False)


def _checked_temp_paths(paths: list[str], user: CurrentUser) -> list[str]:
    """temp_photo_paths arrive from the browser, which only ever got them
    from /reports/{id}/upload-photos -- so
    anything not directly inside storage/tmp is refused. Each path is
    copied into the public case folder and then deleted, so before this
    check one request could publish and
    delete any file the API can read: the SQLite database, the source code.
    Only the caller's own uploads (_temp_prefix) pass, or anyone could move
    someone else's photos -- a Telegram draft's, say -- into their case.
    """
    root = os.path.realpath(tmp_dir())
    prefix = _temp_prefix(user)
    checked: list[str] = []
    for raw in paths:
        # Symlinks and ".." worked out first, then checked: inside tmp...
        try:
            if "\x00" in raw:
                raise ValueError("NUL in a path")
            resolved = os.path.realpath(raw)
        except (TypeError, ValueError, OSError):
            raise HTTPException(status_code=400, detail="Invalid temporary photo reference.")
        if not resolved.startswith(root + os.sep):
            raise HTTPException(status_code=400, detail="Invalid temporary photo reference.")
        # ...directly, not in a folder below it, and one of this person's.
        if os.path.dirname(resolved) != root or not os.path.basename(resolved).startswith(prefix):
            raise HTTPException(status_code=400, detail="Invalid temporary photo reference.")
        checked.append(resolved)
    return checked


@app.post("/reports")
def create_report(body: CreateReportRequest, user: CurrentUser = Depends(current_user)) -> dict:
    """Manual entry from the dashboard -- optionally with photos already
    sitting in the temp dir (temp_photo_paths, checked below), which get
    moved into the report's permanent storage here once the reporter
    actually confirms and saves. The case is the caller's.
    """
    temp_paths = _checked_temp_paths(body.temp_photo_paths, user)
    if body.draft.vehicle_info:
        v = body.draft.vehicle_info
        v.body_type = body_type_for(v.make, v.model, v.body_type)
    data = body.draft.model_dump()
    data["sign_off"] = blank_sign_off()
    # The AI's suggestions and the decisions on them are the server's
    # (contract 9; PUT /reports drops them too): a case typed in by hand
    # has none, whatever the body says -- made-up ones would show on the
    # case page and count in the AI-accuracy record.
    data["second_look"] = None
    # The staff chat's plate check (TELEGRAM_PLATE_CHECK) is the bot's own,
    # never a browser's: a case typed in by hand has none.
    data.pop("plate_check", None)
    data["report_id"] = limits.checked_our_ref(user, data.get("report_id"), None)
    limits.require_disk_space()
    report_id = gen_id()
    db = SessionLocal()
    try:
        limits.check_new_cases_today(db, user)
        # A new case has no catalogue look-up, so no line can carry one of
        # its rows: any catalogue_ref sent is taken off (never refused).
        data = catalogue.without_bad_refs(db, report_id, data)
        # Step 3B (review M1): only a learned component this new case may
        # carry -- its maker's own pending one, or one not pending -- stays
        # on a damage item or an Annex A line, as on every other save path.
        if learned_components.keys_on(data):
            learned_components.check_keys(db, report_id, user.id, data, None)
        # Annex A lines sent with the case: new lines, their price fields
        # the server's (a typed price is "typed"; nothing arrives confirmed
        # as some other source), each with its own id (Stage 1 review Low 1).
        annex = data.get("annex_a") if isinstance(data.get("annex_a"), dict) else None
        if annex and isinstance(annex.get("items"), list):
            settle_sent_lines(None, [it for it in annex["items"] if isinstance(it, dict)])
    finally:
        db.close()
    if body.draft.model_fields_set & ANNEX_KEYS:
        # Annexes sent with the case (an API client: the dashboard's cases
        # come from New Intake) worked out as every annex save works them --
        # each figure to the cent, the adjusted costs and totals from the
        # lines -- never stored as sent (review R2-L1 of #149).
        data = _annexes_worked_out(data)

    # Photos and PDF first, the database row last, so no SQLite write lock
    # is held while Chromium renders (it used to flush the row first and
    # hold the lock for the whole render, failing other writers -- the
    # Telegram bot included -- with "database is locked").
    photo_paths = [
        save_photo(report_id, temp_path, i)
        for i, temp_path in enumerate(temp_paths)
        if Path(temp_path).exists()
    ]
    # When this person may not render now (limits.render_turn) or every
    # Chromium slot stays busy, the first download renders it instead.
    pdf_path: str | None = None
    try:
        with limits.render_turn(user):
            pdf_path = report_pdf_path(report_id)
            # Not saved yet, so the renderer can't look its owner up.
            render_pdf(data, photo_paths, pdf_path, report_id=report_id, unverified=not is_staff(user))
    except (limits.RenderRefused, RenderBusy):
        pdf_path = None
    except Exception as exc:
        logger.error("Failed to render PDF for created report %s: %s", report_id, exc)
        pdf_path = None

    db = SessionLocal()
    try:
        db.add(Report(
            id=report_id,
            channel="manual",
            reporter_chat_id="dashboard",
            data=data,
            status="confirmed",
            photo_paths=photo_paths,
            pdf_path=pdf_path,
            owner_id=user.id,
        ))
        audit(db, user, "created", report_id)
        db.commit()
    finally:
        db.close()
    for temp_path in temp_paths:
        Path(temp_path).unlink(missing_ok=True)
    return {"id": report_id}


def _merge_into(base: dict, patch: dict) -> dict:
    """Recursively applies `patch` onto `base`: nested objects merge field
    by field, anything else (values, lists) is replaced."""
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = _merge_into(dict(base[key]), value)
        else:
            base[key] = value
    return base


def _render_after_change(user: CurrentUser, r: Report, what: str) -> Optional[str]:
    """Renders case r's PDF again after a change (an edit, signing off,
    reopening) and returns the path to keep on it. None -- the next download
    renders it -- when this person may not render now (limits.render_turn)
    or every Chromium slot stayed busy: the old file shows the case from
    before the change. A render that fails keeps the old path, as before."""
    try:
        with limits.render_turn(user):
            pdf_path = r.pdf_path or report_pdf_path(r.id)
            render_pdf(r.data, r.photo_paths or [], pdf_path, report_id=r.id)
        return pdf_path
    except (limits.RenderRefused, RenderBusy):
        return None
    except Exception as exc:
        logger.error("Failed to render PDF for %s report %s: %s", what, r.id, exc)
        return r.pdf_path


@app.put("/reports/{report_id}")
def update_report(report_id: str, body: CreateReportRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    temp_paths = _checked_temp_paths(body.temp_photo_paths, user)
    if temp_paths:
        limits.require_disk_space()
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        if _is_signed_off(r):
            raise HTTPException(
                status_code=409,
                detail="Report is signed off and locked. Reopen it before editing.",
            )
        _too_many_photos(len(r.photo_paths or []), len([p for p in temp_paths if Path(p).exists()]))
        # The case as read, to tell after the render what others committed
        # meanwhile (_onto_stored_row).
        read = copy.deepcopy(r.data or {})

        if body.draft.vehicle_info:
            v = body.draft.vehicle_info
            v.body_type = body_type_for(v.make, v.model, v.body_type)

        # Only what the client actually sent replaces what's stored. The
        # dashboard's Edit form sends a partial draft (no annexes, liability
        # assessment, vehicle year...), and replacing the whole case with
        # it -- defaults filling every gap -- silently erased those.
        sent = body.draft.model_dump(exclude_unset=True)
        # The field review's marks change only through PUT .../checked, and
        # template_fields is the server's (app/reports/review.py); the AI's
        # suggestions and the decisions on them only through POST
        # .../suggestions (contract 9).
        sent.pop("checked", None)
        sent.pop("template_fields", None)
        sent.pop("second_look", None)
        # The staff chat's plate check (TELEGRAM_PLATE_CHECK): the bot's,
        # kept as filed; its PDF line goes by itself once the plate is
        # changed (renderer.plate_check_line).
        sent.pop("plate_check", None)
        # Step 4A: ticks ride on a draft's items until filing; a filed
        # case's fittings are Annex A lines (PUT .../fittings, scrubbed
        # there) -- never stored on its items unchecked (review-4a L3).
        for item in sent.get("damage_summary") or []:
            if isinstance(item, dict):
                item.pop("fittings", None)
        # Contract 10: "Confirm at strip-down" is the server's, kept until a
        # person edits the item's condition (as PATCH .../damage-items).
        if isinstance(sent.get("damage_summary"), list):
            suggestions.kept_strip_down(sent["damage_summary"], (r.data or {}).get("damage_summary"))
        if "report_id" in sent:
            sent["report_id"] = limits.checked_our_ref(user, sent["report_id"], (r.data or {}).get("report_id"))
        data = _merge_into(dict(r.data or {}), sent)
        # c9: a "Reported to police" answer sent is the whole answer. A dump
        # leaves said_no out unless it is a No, so a Yes or a Not known sent
        # clears a stored No here (a save of the station alone keeps it).
        sent_police = sent.get("police_report")
        if (isinstance(sent_police, dict) and "reported_to_police" in sent_police and "said_no" not in sent_police
                and isinstance(data.get("police_report"), dict)):
            data["police_report"] = {k: v for k, v in data["police_report"].items() if k != "said_no"}
        data["sign_off"] = (r.data or {}).get("sign_off") or blank_sign_off()
        # Step 3B: only a learned component this save may carry stays on an
        # item or a line (parts/components.check_keys).
        if learned_components.keys_on(data):
            learned_components.check_keys(db, r.id, user.id, data, r.data)
        if "annex_a" in sent:
            # Annex A sent whole (the dashboard saves it with PUT .../annex-a,
            # but this route takes it too): a line's parts-catalogue row must
            # be the case's own, as there -- refused now, before any photo is
            # kept or the PDF rendered; checked again under the write lock
            # below, where the rows' statuses follow.
            items = [dict(it) for it in ((data.get("annex_a") or {}).get("items") or []) if isinstance(it, dict)]
            # The price fields are the server's, never as sent (Stage 1
            # review Low 1): each line paired with its stored line by its
            # line_id, its source and confirm the stored line's -- or
            # "typed" when its estimate changed -- and no confirm here (only
            # the Annex A save's per-line Confirm and Confirm all prices).
            settle_sent_lines(r.data, items)
            try:
                catalogue.checked_refs(db, r.id, items)
            except catalogue.BadCatalogueRef:
                raise ApiError(422, "A catalogue part on Annex A is no longer on this case.", "catalogue_ref")
            data["annex_a"] = {**(data.get("annex_a") or {}), "items": items}
        annexes_sent = bool(ANNEX_KEYS & set(sent))
        if annexes_sent:
            # An annex sent here (an API client: the dashboard's Edit form
            # sends none) is worked out as every annex save works it -- each
            # figure to the cent, adjusted costs and totals from the lines --
            # before the PDF prints it, never stored as sent (review R2-L1
            # of #149). A table sent empty stays empty.
            data = _annexes_worked_out(data)
            if "annex_a" in sent:
                items = [dict(it) for it in data["annex_a"]["items"]]
        r.data = data

        # New photos from this edit get appended after whatever's already
        # attached -- indexed starting from the current count, never from 0,
        # so a report that already has photo_00.jpg/photo_01.jpg doesn't get
        # a freshly-added photo overwriting one of them.
        existing_photos = r.photo_paths or []
        new_photos = [
            save_photo(r.id, temp_path, len(existing_photos) + i)
            for i, temp_path in enumerate(temp_paths)
            if Path(temp_path).exists()
        ]
        if new_photos:
            r.photo_paths = existing_photos + new_photos
            # photo_index is positional (P-number = position): the new photos
            # get entries with kind None, never sorted, so the labels keep
            # lining up with photo_paths.
            index = data.get("photo_index")
            if isinstance(index, list):
                r.data = {**data, "photo_index": index + [
                    {"label": photo_label(len(existing_photos) + i), **{key: None for key in PHOTO_INDEX_KEYS}}
                    for i in range(len(new_photos))
                ]}

        r.pdf_path = _render_after_change(user, r, "updated")
        # The render held no write lock (seconds): what was committed
        # meanwhile -- a decision on a suggestion, and the item it put on
        # the list or took off -- is kept, or this save refused (409).
        try:
            taken = _onto_stored_row(db, r, read, set(sent) | ({"photo_index"} if new_photos else set()))
        except HTTPException:
            _forget_render(db, r.id)
            raise
        if taken - {"second_look"}:
            # The PDF just rendered shows the case without them (the PDF
            # prints no suggestions): the next download renders it again.
            r.pdf_path = None

        audit(db, user, "edited", r.id)
        if "annex_a" in sent:
            # The render ran without the write lock; flushing takes it (to
            # the commit), so the refs are checked again where no worker
            # result (catalogue.store_result) can land before the commit.
            # One that landed meanwhile and replaced a row only this save
            # put on a line takes that ref off the line rather than failing
            # the save (the photos are kept by now). Copies: the stored
            # data is compared with these to see what changed.
            db.flush()
            items = [dict(it) for it in items]
            catalogue.checked_refs(db, r.id, items, drop_invalid=True)
            r.data = {**r.data, "annex_a": {**(r.data.get("annex_a") or {}), "items": items}}
            catalogue.sync_accepted(db, r.id, items, user)
        if annexes_sent:
            # Again on the case as it is now: an annex another save committed
            # during the render, taken from the stored row above, sums with
            # this one (the same figures stay the same).
            r.data = _annexes_worked_out(r.data)
        db.commit()
        # Only now: a save refused after the render (409) leaves the
        # uploads where they were, for the same form to send again.
        for temp_path in temp_paths:
            Path(temp_path).unlink(missing_ok=True)
        pdf_url = _pdf_url(r.pdf_path)
        return {"id": r.id, "status": r.status, "pdf_url": pdf_url}
    finally:
        db.close()


# What a decision on a suggestion changes on a case besides second_look
# (decide_case_suggestion: the item on the list, Annex A and its totals
# following it, dismissed_parts).
_DECIDED_WITH_LIST = frozenset({"damage_summary", "damaged_parts", "dismissed_parts", "annex_a", "annex_c"})
CHANGED_MEANWHILE = ("This case changed while it was being saved (someone else saved it or decided on a suggestion). "
                     "Reload it and try again.")


def _stored_row(db, report_id: str):
    """(data, status) of the case as the database holds it now, under
    SQLite's write lock taken here and held to the commit (the session
    has written nothing yet: it never autoflushes). 404 when it was
    deleted meanwhile."""
    hold_write_lock(db, report_id)
    row = db.query(Report.data, Report.status).filter(Report.id == report_id).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
    return (row[0] if isinstance(row[0], dict) else {}), row[1]


def _onto_stored_row(db, r: Report, read: dict, sent: set[str]) -> set[str]:
    """PUT /reports after its render, which held no write lock: r.data put
    onto the case as stored now, so nothing committed during the render is
    lost. A key someone changed meanwhile that this save didn't send is
    taken as stored -- second_look always (a save never sends it): a
    decision on a suggestion, a damage item ticked. One both changed keeps
    this save's (as before), except the list and Annex A, which a decision
    changes together with second_look: keeping either side's would leave a
    decision whose item isn't on the list (or is still on it), so 409
    changed_meanwhile. 409 signed_off when signed off meanwhile. Returns
    the keys taken from the stored row."""
    stored, status = _stored_row(db, r.id)
    if status == "Signed Off" or (stored.get("sign_off") or {}).get("status") == "Signed Off":
        raise ApiError(409, "Report was signed off meanwhile. Reopen it before editing.", "signed_off")
    data = dict(r.data or {})
    taken: set[str] = set()
    for key in set(stored) | set(read):
        if stored.get(key) == read.get(key):
            continue
        if key in sent:
            if key in _DECIDED_WITH_LIST:
                raise ApiError(409, CHANGED_MEANWHILE, "changed_meanwhile")
            continue
        taken.add(key)
        if key in stored:
            data[key] = stored[key]
        else:
            data.pop(key, None)
    r.data = data
    return taken


def _forget_render(db, report_id: str) -> None:
    """A save refused after its render: the PDF was rendered over in place
    (r.pdf_path) with what wasn't saved -- a signature, an edit -- so the
    case's next download renders it again. Nothing else of the save is
    kept."""
    db.rollback()
    db.execute(update(Report).where(Report.id == report_id).values(pdf_path=None)
               .execution_options(synchronize_session=False))
    db.commit()


class DamageItemReviewRequest(BaseModel):
    """What a surveyor changes on one detected part in tab 1 (Damage
    detection): the part, how it is damaged (type, and the condition and
    remarks Annex A prints), how badly, which photo shows it, the verified
    tick and the OEM part number. Everything optional, so
    a caller can tick the box without touching the rest; a key left out
    is left alone (exclude_unset), and photo_reference sent as null clears
    the photo."""
    part: Optional[str] = None
    # What an "Other / Not Listed" part is (schema.DamageSummaryItem.
    # other_part_name), its own Annex A row; null or "" clears it, and so
    # does any other part.
    other_part_name: Optional[str] = None
    damage_type: Optional[str] = None
    # The Annex A Condition in the firm's words ("Grazed/cut", or Necessary
    # / Serviceable / Repair) and the Remarks (Replace / Repair); null or ""
    # clears either. See _damage_item_fields.
    condition: Optional[str] = None
    remarks: Optional[str] = None
    severity: Optional[str] = None
    photo_reference: Optional[str] = None
    human_verified: Optional[bool] = None
    oem_part_number: Optional[str] = None
    # Step 3C, the note on an admin's merge (B.6): "Use X" sends X's key (a
    # learned X; checked as every save is, components.check_keys) with its
    # name, "Keep mine" component_kept true. Null clears the key.
    component_key: Optional[str] = Field(default=None, max_length=80)
    component_kept: Optional[bool] = None
    # review-3c H1: the note on an admin's rename / new wording -- "Use new"
    # sends the new revision (with the new name), "Keep mine" the one seen.
    component_rev: Optional[int] = Field(default=None, ge=0, le=10_000)
    component_seen: Optional[int] = Field(default=None, ge=0, le=10_000)


class DamageItemAddRequest(BaseModel):
    """A part the surveyor adds by hand (tab 1 "+ Add a part")."""
    part: str
    other_part_name: Optional[str] = None
    # Step 3B: the learned component a named Other is ("+ Add new
    # component", or one's own pending one from the search); dropped when
    # the case may not carry it (parts/components.check_keys).
    component_key: Optional[str] = Field(default=None, max_length=80)
    damage_type: Optional[str] = None
    condition: Optional[str] = None
    remarks: Optional[str] = None
    photo_reference: Optional[str] = None


_PHOTO_REF = re.compile(r"P(\d{2,3})")


def _damage_item_fields(sent: dict, r: Report) -> dict:
    """The sent fields checked against the taxonomy, so a damage item never
    carries a part or condition the Annex A, the 3D model and the
    analytics don't know. 400 says which value was refused. A part is a
    canonical or a car map one (taxonomy.known_part) whatever
    settings.intake_car_map_names says: the setting decides what the
    pickers offer, and a case holding a car map part stays editable."""
    out: dict = {}
    if "part" in sent:
        part = (sent["part"] or "").strip()
        if not known_part(part):
            raise HTTPException(status_code=400, detail=f"'{part}' isn't a part on the list.")
        out["part"] = part
    if "other_part_name" in sent:
        # As the reader's is cleaned (schema.DamageSummaryItem): one line,
        # at most taxonomy.MAX_OTHER_NAME characters, blank -> None.
        out["other_part_name"] = clean_part_name(sent["other_part_name"])
    if "damage_type" in sent:
        damage_type = (sent["damage_type"] or "").strip() or None
        if damage_type is not None and damage_type not in CANONICAL_DAMAGE_TYPES:
            raise HTTPException(status_code=400, detail=f"'{damage_type}' isn't a damage type on the list.")
        out["damage_type"] = damage_type
    if "condition" in sent:
        # Only the firm's words, so the printed Condition column and the
        # condition statistics stay in one vocabulary. condition_tokens
        # follows: the words of the condition, [] for a whole word.
        try:
            tokens, condition = parse_condition(sent["condition"])
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"'{exc}' isn't one of the firm's condition words ({', '.join(FIRM_CONDITION_TOKENS)}); "
                       f"or write {', '.join(FIRM_WHOLE_CONDITIONS[:-1])} or {FIRM_WHOLE_CONDITIONS[-1]} on its own.",
            )
        out["condition"], out["condition_tokens"] = condition, tokens
    if "remarks" in sent:
        remarks = (sent["remarks"] or "").strip() or None
        match = next((r for r in FIRM_REMARKS if remarks and r.lower() == remarks.lower()), None)
        if remarks is not None and match is None:
            raise HTTPException(status_code=400, detail=f"'{remarks}' isn't a remark on the list ({' or '.join(FIRM_REMARKS)}).")
        out["remarks"] = match
    if "severity" in sent:
        severity = (sent["severity"] or "").strip() or None
        if severity is not None and severity not in CANONICAL_SEVERITIES:
            raise HTTPException(status_code=400, detail=f"'{severity}' isn't a severity on the list.")
        out["severity"] = severity
    if "photo_reference" in sent:
        ref = (sent["photo_reference"] or "").strip().upper() or None
        if ref is not None:
            m = _PHOTO_REF.fullmatch(ref)
            n = len(r.photo_paths or [])
            if not m or not 1 <= int(m.group(1)) <= n:
                raise HTTPException(status_code=400, detail=f"'{ref}' isn't one of this case's {n} photo(s).")
        out["photo_reference"] = ref
    if sent.get("human_verified") is not None:
        out["human_verified"] = bool(sent["human_verified"])
    if sent.get("oem_part_number") is not None:
        # Empty string clears the field rather than storing "" -- keeps
        # "not entered" as a single honest null everywhere downstream.
        out["oem_part_number"] = sent["oem_part_number"].strip() or None
    return out


def _damage_case(db, report_id: str) -> Report:
    """The case a damage item is edited on: as PUT /annex-a, an unfinished
    intake (409: the wizard owns its damage list) and a signed-off case
    (409: reopen it first) are refused.

    SQLite's write lock is taken first, before the case is read, and held
    to the route's commit: each route writes all of Report.data back, so
    a decision on a suggestion (POST .../suggestions) committing between
    its read and its write would otherwise be lost -- the item an add put
    on the list with it."""
    hold_write_lock(db, report_id)
    r = db.get(Report, report_id)
    if not r:
        raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
    _refuse_intake_draft(r)
    if _is_signed_off(r):
        raise HTTPException(status_code=409, detail="Report is signed off and locked. Reopen it before editing.")
    return r


def _undismiss(data: dict, item: dict) -> None:
    """A part the surveyor names again is theirs again: it leaves
    dismissed_parts, so its Annex A rows come back on this sync. Keyed as
    sync_annex_a keys parts (prefill.item_key): a named "Other / Not
    Listed" part by its name."""
    key = item_key(item)
    data["dismissed_parts"] = [p for p in (data.get("dismissed_parts") or []) if item_key({"part": p}) != key]


def _save_damage_items(db, user: CurrentUser, r: Report, data: dict, damage_summary: list[dict], action: str, detail: str) -> dict:
    """Writes the damage list back and lets Annex A follow it
    (parts/prefill.sync_annex_a): rows a person priced or typed are kept,
    the machine's unpriced rows are rebuilt, a kept row for a part no
    longer damaged is flagged stale. Priced from past cases only when
    this person AND the case's owner may see the price book
    (parts.price_book_for_case); this person's own prices first (Stage 1,
    parts.own_prices_for_case). Its own history action (not "edited",
    which audit() folds into the previous edit within 30 minutes, losing
    the detail). The PDF is rendered again on the next download, as after
    PUT /annex-a."""
    data["damage_summary"] = damage_summary
    data["damaged_parts"] = [it.get("part") for it in damage_summary if it.get("part")]
    data = sync_annex_a(db, data, price_book=price_book_for_case(db, r, user),
                        user_id=user.id if own_prices_for_case(db, r, user) else None)
    # Reassigned rather than mutated in place: `data` is a plain JSON
    # column, so SQLAlchemy only detects the change on assignment (same
    # reason sign_off_report/reopen_report rebuild the dict).
    r.data = data
    r.pdf_path = None
    audit(db, user, action, r.id, detail=detail)
    db.commit()
    return {"id": r.id, "damage_summary": data["damage_summary"], "damaged_parts": data["damaged_parts"],
            "annex_a": data["annex_a"], "annex_c": data["annex_c"]}


@app.patch("/reports/{report_id}/damage-items/{item_index}")
def review_damage_item(
    report_id: str, item_index: int, body: DamageItemReviewRequest, user: CurrentUser = Depends(editable_case)
) -> dict:
    """Changes one damage item: the part (and an Other's name), damage
    type, condition (the firm's words), remarks, severity, photo, the
    verified tick, the OEM part number. Ticking Verified or renaming the
    part clears side_inferred. The box the AI drew is dropped when the
    photo changes (it was drawn on the old one). Answers the
    whole damage list and the Annex A/C that now follow it.

    Deliberately NOT routed through PUT /reports/{id}: that replaces the
    entire data blob and re-renders the PDF through Chromium on every
    call, which is far too heavy for ticking a checkbox (and this project
    has already hit Chromium crashes rendering photo-heavy reports). The
    PDF does show verification state, but sign_off_report/reopen_report
    both re-render it, so the authoritative document still picks these up
    at the moment it actually matters.
    """
    db = SessionLocal()
    try:
        r = _damage_case(db, report_id)
        data = dict(r.data or {})
        damage_summary = list(data.get("damage_summary") or [])
        if not 0 <= item_index < len(damage_summary):
            raise HTTPException(
                status_code=404,
                detail=f"Damage item {item_index} not found (report has {len(damage_summary)})",
            )
        item = dict(damage_summary[item_index])
        sent = body.model_dump(exclude_unset=True)
        changes = _damage_item_fields(sent, r)
        if "photo_reference" in changes and changes["photo_reference"] != item.get("photo_reference"):
            item["bbox_2d"] = None
        before = item_key(item)
        part_changed = "part" in changes and changes["part"] != item.get("part")
        item.update(changes)
        # The name is an Other's alone (schema.DamageSummaryItem): a part
        # renamed off "Other / Not Listed" drops it.
        if item.get("other_part_name") and str(item.get("part") or "").strip() != OTHER_PART:
            item["other_part_name"] = None
        # A new name for an Other is another part too (item_key).
        renamed = part_changed or item_key(item) != before
        if renamed:
            _undismiss(data, item)  # renamed to a part dismissed earlier: as POST
        # Step 3C: "Use X" (a learned X's key) and "Keep mine" on a merge note.
        if "component_key" in sent:
            item["component_key"] = sent["component_key"] or None
            item.pop("component_kept", None)
        if sent.get("component_kept") is not None:
            item["component_kept"] = bool(sent["component_kept"])
        for field in ("component_rev", "component_seen"):
            if field in sent:
                item[field] = sent[field]
        if not item.get("component_key"):
            for field in ("component_key", "component_kept", "component_rev", "component_seen"):
                item.pop(field, None)
        elif not item.get("component_kept"):
            item.pop("component_kept", None)
        # A learned component's key goes with its name, as on every save path
        # (components.check_keys; review L4): retyped the same it stays,
        # renamed or no longer an Other it goes.
        if item.get("component_key"):
            learned_components.check_keys(db, r.id, user.id, {"damage_summary": [item]}, r.data)
        # A side the pipeline inferred (resolve_sides) is confirmed only by
        # a person saying so: ticking Verified, or naming the part (and so
        # its side) themselves. A new photo, OEM number, condition or remark
        # says nothing about the side, and must not make Annex A print LH /
        # RH (prefill.side_unconfirmed; review, 2026-11-08).
        if changes.get("human_verified") is True or renamed:
            item["side_inferred"] = False
        # Firm words with no AI type: the type they imply, as at drafting
        # (the 3D colours and analytics read damage_type). A condition is
        # never rewritten from a damage type here: once set it changes only
        # when a person sends one.
        if changes.get("condition_tokens") and not item.get("damage_type"):
            item["damage_type"] = damage_type_from_tokens(changes["condition_tokens"])
        # Contract 10: "Confirm at strip-down" (an item added from a hidden
        # linked part) holds until a person edits its condition.
        suggestions.clear_strip_down(item, damage_summary[item_index])
        damage_summary[item_index] = item
        out = _save_damage_items(db, user, r, data, damage_summary, "damage_item_edited",
                                 f"item {item_index + 1}: {item_source(item)}")
        return {"item_index": item_index, "item": item, **out}
    finally:
        db.close()


@app.post("/reports/{report_id}/damage-items")
def add_damage_item(report_id: str, body: DamageItemAddRequest, user: CurrentUser = Depends(editable_case)) -> dict:
    """Appends a part the surveyor names: verified by them, so
    human_verified is true from the start. A part they had dismissed
    earlier (DELETE below) is theirs again: it leaves dismissed_parts, so
    its Annex A rows come back."""
    db = SessionLocal()
    try:
        r = _damage_case(db, report_id)
        data = dict(r.data or {})
        damage_summary = list(data.get("damage_summary") or [])
        fields = _damage_item_fields(body.model_dump(exclude={"component_key"}), r)
        # As the drafting step does (extraction._firm_condition): a type with
        # no words gets the firm word for it; words with no type (the
        # dashboard's add row sends words only) get the type they imply --
        # none for Necessary / Serviceable / Repair.
        if not fields.get("condition") and fields.get("damage_type"):
            fields["condition_tokens"], fields["condition"] = firm_condition([], fields["damage_type"])
        if not fields.get("damage_type") and fields.get("condition_tokens"):
            fields["damage_type"] = damage_type_from_tokens(fields["condition_tokens"])
        item = DamageSummaryItem(**fields, human_verified=True, component_key=body.component_key or None).model_dump()
        if item.get("component_key"):
            learned_components.check_keys(db, r.id, user.id, {"damage_summary": [item]}, r.data)
        damage_summary.append(item)
        _undismiss(data, item)
        # Contract 10 (intake_links "on"): the part's own linked parts join
        # the suggestions, as an add from a suggestion's do; answered with
        # second_look then, so the page shows them at once -- and "linked",
        # those new ones alone, as the wizard's autosave answers them
        # (review L7: no decision in it to put back).
        before_look = data.get("second_look")
        relinked = suggestions.with_relinks({**data, "damage_summary": damage_summary}, [item], r.ai_draft)
        if relinked is not None:
            data["second_look"] = relinked
        out = _save_damage_items(db, user, r, data, damage_summary, "damage_item_added", item_source(item))
        return {"item_index": len(damage_summary) - 1, "item": item, **out,
                **({"second_look": relinked, "linked": suggestions.relinks_of(before_look, relinked)}
                   if relinked is not None else {})}
    finally:
        db.close()


@app.delete("/reports/{report_id}/damage-items/{item_index}")
def remove_damage_item(report_id: str, item_index: int, user: CurrentUser = Depends(editable_case)) -> dict:
    """Removes one damage item. The part goes into dismissed_parts (its
    canonical name, or a named Other's name: prefill.item_key) when no
    other item names it, so a later sync -- or a re-detection (Phase 2) --
    doesn't bring its rows back; Annex A rows a person priced for it stay,
    flagged stale."""
    db = SessionLocal()
    try:
        r = _damage_case(db, report_id)
        data = dict(r.data or {})
        damage_summary = list(data.get("damage_summary") or [])
        if not 0 <= item_index < len(damage_summary):
            raise HTTPException(
                status_code=404,
                detail=f"Damage item {item_index} not found (report has {len(damage_summary)})",
            )
        removed = damage_summary.pop(item_index)
        # Keyed as sync_annex_a keys parts (prefill.item_key): a named
        # "Other / Not Listed" part is dismissed by its name, so another
        # Other on the list neither keeps its rows nor loses its own.
        key = item_key(removed)
        dismissed = list(data.get("dismissed_parts") or [])
        still_listed = any(item_key(it) == key for it in damage_summary)
        if key and key not in dismissed and not still_listed:
            dismissed.append(key)
        data["dismissed_parts"] = dismissed
        out = _save_damage_items(db, user, r, data, damage_summary, "damage_item_removed", item_source(removed))
        return {"item_index": item_index, "item": removed, **out}
    finally:
        db.close()


@app.post("/reports/{report_id}/suggestions")
def decide_case_suggestion(
    report_id: str, body: SuggestionDecideRequest, user: CurrentUser = Depends(editable_case)
) -> dict:
    """Adds, dismisses or undoes one of the AI's suggestions on a filed case
    (contract 9; app/reports/suggestions.py), as POST /intake/{id}/
    suggestions does on a draft: server-stamped, PUT /reports never
    changes data.second_look. An add goes the way POST /damage-items does
    -- the part leaves dismissed_parts, Annex A follows the list, history
    "damage_item_added" -- and so does the item an undo takes off
    ("damage_item_removed"), except that it never goes into
    dismissed_parts: taking back a suggestion isn't removing a part the AI
    listed. A repeated click changes nothing (item null).

    {second_look, item, item_index} with what POST /damage-items answers
    (id, damage_summary, damaged_parts, annex_a, annex_c). 409 signed_off
    (reopen it first), 404 unknown_suggestion, 400 bad_action."""
    refused = bad_action(body.action)
    if refused:
        raise refused
    db = SessionLocal()
    try:
        hold_write_lock(db, report_id)
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        if _is_signed_off(r):
            raise ApiError(409, "Report is signed off and locked. Reopen it before editing.", "signed_off")
        try:
            done = suggestions.decide(r.data or {}, body.key, body.action, body.looked, user, where="case",
                                      ai_draft=r.ai_draft)
        except suggestions.UnknownSuggestion:
            raise ApiError(404, UNKNOWN_SUGGESTION, "unknown_suggestion")
        data = done.data
        if done.action:
            audit(db, user, suggestions.HISTORY[done.action], r.id, detail=done.part)
        if done.listed:
            if done.listed == "added":
                _undismiss(data, done.item)
            out = _save_damage_items(db, user, r, data, data["damage_summary"],
                                     f"damage_item_{done.listed}", item_source(done.item))
        else:
            if done.action:
                r.data = data
                db.commit()
            out = {"id": r.id, **{key: data.get(key) for key in ("damage_summary", "damaged_parts", "annex_a", "annex_c")}}
        return {**out, **done.answer()}
    finally:
        db.close()


_MAX_SIGNATURE_CHARS = 700_000  # a drawn PNG is ~10-60 KB as base64


def _number(value, cast, fallback):
    """value as cast (float / int), or fallback when it is missing or isn't
    a number -- a sign-off body is read as loose JSON, not a model."""
    if value is None:
        return fallback
    try:
        return cast(value)
    except (ValueError, TypeError, OverflowError):  # OverflowError: int(Infinity)
        return fallback


def _drawn_signature(value) -> str | None:
    """Only the PNG the sign-off pad produces. The value is placed in an
    <img src> in the PDF template, so anything else -- a URL -- would make
    the PDF renderer fetch it from the server's own network."""
    if isinstance(value, str) and value.startswith("data:image/png;base64,") and len(value) <= _MAX_SIGNATURE_CHARS:
        return value
    return None


def _with_sign_off(report_data: dict, **updates) -> dict:
    """Returns a NEW report-data dict with sign_off fields applied.

    Copies at every level on purpose. `dict(r.data)` is a shallow copy, so
    `data["sign_off"]` is the *same object* SQLAlchemy loaded -- mutating
    it in place also mutates the "old" value it compares against, the JSON
    column looks unchanged, and the UPDATE is silently skipped. That is
    exactly what happened here: sign-off appeared to work because
    Report.status (a plain string) did persist, while reviewed_by and
    signature_date never saved at all -- which is why avg_resolution_time
    in /analytics/summary was permanently null.
    """
    data = dict(report_data or {})
    sign_off = dict(data.get("sign_off") or {})
    sign_off.update(updates)
    data["sign_off"] = sign_off
    return data


def _after_sign_off(report_id: str, signature_date: str) -> None:
    """What a sign-off records once its response is sent (a background
    task): the AI accuracy record (app/reports/accuracy.py), the case's
    final Annex A in the parts history (app/parts/learn.py, when
    settings.learn_from_signed_off) and its part decisions, de-identified
    (app/reports/observations.py, step 2B). None may fail or slow a
    sign-off: each runs on its own session, any error is logged and left --
    the backfill scripts (scripts/backfill_ai_accuracy.py, backfill_
    learned_cases.py, backfill_part_observations.py) redo what was missed.
    Each writes only while the case is still signed off by this sign-off
    (signature_date)."""
    for what, step in (("AI accuracy", accuracy.record), ("parts history lines", learn.learn_case),
                       ("part observations", observations.capture)):
        db = SessionLocal()
        try:
            step(db, report_id, signature_date)
        except Exception:
            db.rollback()
            logger.exception("Could not record the %s of case %s after its sign-off", what, report_id)
        finally:
            db.close()


# A case reopened or deleted is no longer a signed-off answer
# (reports/case_delete.forget_sign_off).
_forget_sign_off = forget_sign_off


@app.post("/reports/{report_id}/reopen")
def reopen_report(report_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(visible_case)) -> dict:
    """Explicitly unlocks a Signed Off report for editing -- a deliberate
    action rather than update_report silently allowing edits underneath an
    already-signed-off record.

    Reopening withdraws someone's signature, so only the surveyor who signed
    it or an admin may (permissions.can_reopen)."""
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        if _is_signed_off(r) and not can_reopen(user, r):
            raise not_allowed("Only the surveyor who signed this report, or an admin, can reopen it.")

        r.status = "confirmed"
        # The sign-off's knowledge stamp goes with it (step 2B review L6):
        # the next sign-off makes it again from the case's runs, so nobody
        # trusts one an open case's re-detection may have outdated.
        reopened = _with_sign_off(r.data, status="Draft")
        reopened.pop("knowledge", None)
        r.data = reopened

        pdf_path = _render_after_change(user, r, "reopened")

        # After the render, SQLite's write lock -- taken here, not before:
        # every other write in both containers would wait on it while
        # Chromium works -- and the case as committed now. The retention
        # clean-up (reports/retention.py) may have blanked a public
        # reporter's details, or deleted the case, during the render: the
        # copy read above must not put them back. (The PDF never prints the
        # reporter's details, so the render from that copy stands.)
        hold_write_lock(db, report_id)
        stored = db.query(Report.data).filter(Report.id == report_id).first()
        if stored is None:
            db.rollback()
            # The render has just written this month's folder for a case
            # that is gone (report_id: r is expired by the rollback).
            remove_incident_dirs(report_id)
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        reopened = _with_sign_off(stored.data, status="Draft")
        reopened.pop("knowledge", None)
        r.data = reopened
        r.pdf_path = pdf_path

        # A sign-off record committed meanwhile is still caught here.
        counted = learned_links.has_observations(db, r.id)
        _forget_sign_off(db, r.id)
        audit(db, user, "reopened", r.id)
        db.commit()
        if counted:
            # Step 4B: its typed names leave the learned links now (a purge),
            # its counts at the worker's rebuild (the dirty mark went with
            # the commit). Never fails the reopen; logs its kind only.
            background_tasks.add_task(learned_links.after_change)
        return {"id": r.id, "status": r.status}
    finally:
        db.close()


@app.post("/reports/{report_id}/sign-off")
async def sign_off_report(
    report_id: str, request: Request, background_tasks: BackgroundTasks, user: CurrentUser = Depends(editable_case)
) -> dict:
    """Signs the case as the signed-in user, with their own profile
    (Account page). The name, qualifications, licence and firm used to come
    from the request -- defaulting to one fixed surveyor -- so anyone could
    sign as anyone; any such fields in the body are now ignored.

    Signing puts the firm's stamp on the report, so only staff may: admins
    and "May sign off" accounts (permissions.can_sign_off).

    The body must carry the declaration the sign-off box asks for
    (terms_accepted: true; 400 declaration_required). Every fact on the
    must-have list (review.MUST_HAVE: Our Ref, Requested by, the dates of
    request and survey, Type of claim, Workshop, Registration No., Make &
    Model, Point of impact) must be filled in or marked N/A, else 409
    {detail, code: "must_have", missing: [{label, keys}]} -- a block, for
    admins too. So must every Annex A price the machine filled in (price_
    source mine / approved / book) be confirmed (Stage 1), else 409
    {detail, code: "prices_unconfirmed", lines: [{index, wording,
    price_source, unit_price}]}. So must Annex B have a line, or be marked
    "No labour" on its tab (review.labour_missing; owner, 10 Dec 2026),
    else 409 {detail, code: "labour_missing"} -- for admins too; Annex C's
    figures are never a block. All in ONE 409: its code the first of
    "must_have", "prices_unconfirmed", "labour_missing" that applies, its
    detail every message, and always missing, lines and labour_missing
    (true / false), whichever code it has. While the field
    review (app/reports/review.py) has items open -- empty fields only a
    person can fill, guesses, usual wordings and past-case prices nobody
    confirmed -- it also needs open_items_ack: true ("Sign off with N items
    open"), else 409 {detail, code: "open_items", open, counts}: a
    warning, never a block. The history entry records what was open."""
    import hashlib
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        if not can_sign_off(user, r):
            raise not_allowed("Only an admin, or an account an admin has allowed to sign off, can sign off a report.")
        if _is_signed_off(r):
            raise HTTPException(status_code=409, detail="This report is already signed off.")
        # What is signed: checked again after the render (below).
        read, read_status = copy.deepcopy(r.data or {}), r.status

        try:
            body_data = await request.json()
        except Exception:
            body_data = {}
        if not isinstance(body_data, dict):
            body_data = {}
        if body_data.get("terms_accepted") is not True:
            raise ApiError(400, "Tick the declaration before signing off.", "declaration_required")
        # The facts every report must state (review.MUST_HAVE, owner
        # 23 Nov 2026): a block, for every account, admins too -- no tick
        # gets past it, unlike the open items below. Filing never asks.
        # And every price the machine filled in (a person's own, an
        # approved or a book price) confirmed by a person (Stage 1, owner
        # P5): the same kind of block. Both at once: one 409 with both
        # lists, code must_have (what a Phase 1 page already shows).
        # And Annex B (owner, 10 Dec 2026): at least one line, or "No
        # labour" pressed on its tab -- in the same answer, so a page shows
        # everything still blocking at once. Annex C is never a block.
        missing = missing_before_sign_off(r.data or {})
        unconfirmed = unconfirmed_prices(r.data or {})
        labour = labour_missing(r.data or {})
        if missing or unconfirmed or labour:
            words = [must_have_message(missing)] if missing else []
            if unconfirmed:
                words.append(prices_message(unconfirmed))
            if labour:
                words.append(labour_message())
            return JSONResponse({
                "detail": " ".join(words),
                "code": "must_have" if missing else "prices_unconfirmed" if unconfirmed else "labour_missing",
                "missing": missing,
                "lines": unconfirmed,
                "labour_missing": labour,
            }, status_code=409)

        # The figures Annex C prints: typed at sign-off when the body has
        # them, else what is saved on Annex C (PUT /reports/{id}/annex-c) --
        # the dashboard saves them there now and sends nothing here.
        annex_c_now = (r.data or {}).get("annex_c") or {}
        quantum = _number(body_data.get("agreed_quantum"), float, annex_c_now.get("agreed_lump_sum"))
        # NaN or Infinity (a bare JSON literal, or the string "nan") is no
        # figure to sign: cents() would make it 0.0, signed off at S$0.00
        # with nobody told (review of #164, L2).
        if isinstance(quantum, float) and not math.isfinite(quantum):
            raise ApiError(422, "The agreed quantum must be a number, such as 1500.00.", "bad_quantum")
        # To the cent, half a cent up, as the letter prints it (renderer:
        # cents), so the sign-off, Annex C and final_approved_cost say the
        # same figure: 150.005 is 150.01 everywhere (review R2-L1 of #149).
        if quantum is not None:
            quantum = synthesize_annexes.cents(quantum)
        days = _number(body_data.get("turnaround_days"), int, annex_c_now.get("repair_days"))
        title = body_data.get("signatory_title")
        title = title.strip()[:120] if isinstance(title, str) and title.strip() else None

        # What is still open, with the Annex C figures this sign-off sets.
        as_signed = {**(r.data or {}), "annex_c": {**annex_c_now, "agreed_lump_sum": quantum, "repair_days": days}}
        try:
            review = review_state(as_signed, r.ai_draft, as_signed.get("photo_index"), signed_off=False)
        except Exception:
            logger.exception("Could not work out the field review of case %s at sign-off", r.id)
            review = None
        if review and review["open"] > 0 and body_data.get("open_items_ack") is not True:
            n = review["open"]
            return JSONResponse({
                "detail": f"{n} item{'s are' if n != 1 else ' is'} still open (to fill in or check). "
                          f"Tick \"Sign off with {n} item{'s' if n != 1 else ''} open\" to sign anyway.",
                "code": "open_items",
                "open": n,
                "counts": review["counts"],
            }, status_code=409)

        signed_at = datetime.now(timezone.utc).isoformat()
        # Always computed here, never taken from the request.
        canonical_str = f"{r.id}:{user.id}:{user.name}:{signed_at}"
        sig_hash = hashlib.sha256(canonical_str.encode()).hexdigest().upper()[:32]

        updates = {
            "status": "Signed Off",
            "reviewed_by": user.name,
            "approved_by": user.name,
            "surveyor_name": user.name,
            "qualifications": user.qualifications or None,
            "license_number": user.license_number or None,
            "firm_name": user.firm_name or None,
            "signed_by_user_id": user.id,
            "signed_by_username": user.username,
            "signed_by_email": user.email,
            "signature_hash": sig_hash,
            "signature_data_url": _drawn_signature(body_data.get("signature_data_url")),
            "signatory_title": title,
            "agreed_quantum": quantum,
            "turnaround_days": days,
            "liability_opinion": body_data.get("liability_opinion"),
            "remarks": body_data.get("remarks"),
            # Only what the surveyor actually ticked (required above) -- this
            # defaulted to True, recording declarations nobody had accepted.
            "terms_accepted": True,
            "signature_date": signed_at,
        }

        r.status = "Signed Off"
        new_data = _with_sign_off(r.data, **updates)
        # The knowledge stamp (L-library D.3, step 2B): the versions of the
        # link table, car map and reading prompt its AI draft was made with,
        # from the case's own AI runs (never what is live now), and the
        # models that read it. Never in a sign-off's way: none when it
        # can't be made.
        try:
            new_data["knowledge"] = knowledge.case_stamp(db, r.id)
        except Exception:
            logger.exception("Could not stamp the knowledge versions of case %s at sign-off", r.id)

        # Annex C carries the settled figures; the approved cost on the
        # insurance details follows the lump sum. No GST: the firm's letter
        # has none, so the figures a signature used to add are left None.
        ac = dict(new_data.get("annex_c") or {})
        if quantum is not None:
            ac["agreed_lump_sum"] = quantum
            ins = dict(new_data.get("insurance_details") or {})
            ins["final_approved_cost"] = f"S${quantum:,.2f}"
            new_data["insurance_details"] = ins
        if days is not None:
            ac["repair_days"] = days
        ac["gst_amount"] = None
        ac["total_with_gst"] = None
        new_data["annex_c"] = ac

        if body_data.get("liability_opinion"):
            ba = dict(new_data.get("bola_assessment") or {})
            ba["apportionment_rationale"] = str(body_data["liability_opinion"])
            new_data["bola_assessment"] = ba

        r.data = new_data

        # On a worker thread: this endpoint is async (it reads the JSON body
        # itself), and Playwright's sync API refuses to run on the event
        # loop -- the signed PDF used to keep the unsigned copy.
        r.pdf_path = await asyncio.to_thread(_render_after_change, user, r, "signed off")
        # The render held no write lock (seconds). A signature is given to
        # the case as it was read -- the signed PDF and the review above
        # are of that -- so a change committed meanwhile (a decision on a
        # suggestion, a damage item ticked, another sign-off) is never
        # signed over nor overwritten: 409 changed_meanwhile, nothing
        # signed, and the person signs the case as it is now. Held from
        # here to the commit, so nothing can land after this check.
        try:
            stored, status = _stored_row(db, r.id)
            if stored != read or status != read_status:
                raise ApiError(409, "This case changed while it was being signed off (someone saved it or decided on "
                                    "a suggestion). Reload it, check it and sign again.", "changed_meanwhile")
        except HTTPException:
            _forget_render(db, r.id)
            raise

        # The account's email too: the name on a profile can be edited. And
        # what the field review still had open ("no items open", or "3 items
        # open: cover 2, Annex A 1"), acknowledged or not.
        audit(db, user, "signed_off", r.id, detail=f"{user.email}; {open_summary(review)}")
        db.commit()
        # After the response, never in its way (_after_sign_off).
        background_tasks.add_task(_after_sign_off, r.id, signed_at)
        pdf_url = _pdf_url(r.pdf_path)
        return {"id": r.id, "status": r.status, "pdf_url": pdf_url, "sign_off": r.data.get("sign_off")}
    finally:
        db.close()


@app.get("/analytics/summary")
def get_analytics_summary(scope: Scope = None, user: CurrentUser = Depends(current_user)) -> dict:
    """Over the same cases GET /reports lists for this ?scope=."""
    db = SessionLocal()
    try:
        # Unfinished intakes aren't incidents yet: counting them would add
        # empty "Moderate, Vehicle Collision" rows to every chart.
        reports = (
            _scoped(db.query(Report), user, scope)
            .filter(Report.status != "intake")
            .order_by(Report.created_at.desc())
            .all()
        )
        total_incidents = len(reports)
        pending_review = sum(1 for r in reports if r.status in ("confirmed", "draft", "pending", "Under Review"))
        signed_off = sum(1 for r in reports if r.status in ("Signed Off", "signed_off"))
        high_severity = sum(1 for r in reports if (r.data or {}).get("severity_level") == "Severe")
        
        category_counts: dict[str, int] = {}
        # "Unrated" is its own bucket: counting an unassessed case as
        # Moderate (as this did) inflated the severity chart.
        severity_counts: dict[str, int] = {"Minor": 0, "Moderate": 0, "Severe": 0, "Unrated": 0}
        damaged_parts_frequency: dict[str, int] = {}
        confidence_counts: dict[str, int] = {}
        resolution_hours: list[float] = []

        for r in reports:
            data = r.data or {}
            cats = data.get("category") or ["Vehicle Collision or Damage"]
            for c in cats:
                category_counts[c] = category_counts.get(c, 0) + 1

            sev = data.get("severity_level") or "Unrated"
            severity_counts[sev] = severity_counts.get(sev, 0) + 1

            # Same damage_summary-else-damaged_parts fallback used everywhere
            # else in this codebase (see the dashboard's report detail page).
            damage_items = data.get("damage_summary") or [{"part": p} for p in (data.get("damaged_parts") or [])]
            for item in damage_items:
                part = item.get("part")
                if part:
                    damaged_parts_frequency[part] = damaged_parts_frequency.get(part, 0) + 1
                conf = item.get("ai_confidence")
                if conf:
                    confidence_counts[conf] = confidence_counts.get(conf, 0) + 1

            sign_off = data.get("sign_off") or {}
            sig_date = sign_off.get("signature_date")
            if sign_off.get("status") == "Signed Off" and sig_date:
                try:
                    signed_at = datetime.fromisoformat(sig_date)
                    created_at = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)
                    resolution_hours.append((signed_at - created_at).total_seconds() / 3600)
                except (ValueError, TypeError):
                    pass

        total_rated = sum(confidence_counts.values())
        # Real, computed ratio rather than an invented percentage -- the
        # model only ever gives a qualitative High/Medium/Low self-rating
        # (see extraction.py's SYSTEM_PROMPT), so this is "what share of
        # rated detections were High confidence," not a fabricated score.
        ai_confidence_avg = (
            f"{round(100 * confidence_counts.get('High', 0) / total_rated)}% High confidence"
            if total_rated > 0
            else None
        )
        avg_resolution_time = (
            f"{round(sum(resolution_hours) / len(resolution_hours), 1)}h"
            if resolution_hours
            else None
        )

        recent_activity = [
            {
                "id": r.id,
                "created_at": iso_utc(r.created_at),
                "channel": r.channel,
                "status": r.status,
                "location": (r.data or {}).get("location"),
                "reporter": (r.data or {}).get("reporter_name"),
                "category": (r.data or {}).get("category") or ["Vehicle Collision or Damage"],
            }
            for r in reports[:5]
        ]
        
        return {
            "total_incidents": total_incidents,
            "pending_review": pending_review,
            "signed_off": signed_off,
            "high_severity": high_severity,
            "category_counts": category_counts,
            "severity_counts": severity_counts,
            "damaged_parts_frequency": damaged_parts_frequency,
            "recent_activity": recent_activity,
            "avg_resolution_time": avg_resolution_time,
            "ai_confidence_avg": ai_confidence_avg,
        }
    finally:
        db.close()


@app.delete("/reports/{report_id}")
def delete_report(report_id: str, background_tasks: BackgroundTasks, user: CurrentUser = Depends(visible_case)) -> dict:
    """Admins only, except an unfinished intake draft (status "intake"),
    which the person filing it may throw away (permissions.can_delete_case).
    A public report in the inbox is refused (Discard it, with a reason:
    POST /inbox/{id}/discard); a taken one goes with its submission row,
    and its history entry carries the reference (never a name or phone).

    A refusal says which rule refused. The filed-case one used to read
    "Only an admin can delete a case.", which on a case its owner still
    took for their draft looked like drafts being admin-only too
    (scripts/test_delete_draft.py)."""
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        if not can_delete_case(user, r):
            if in_inbox(r):
                raise not_allowed("This report is in the Public Inbox: use Discard, with a reason.")
            raise not_allowed(
                "This case has been filed: only an admin can delete it." if r.status != "intake"
                else "Only the person filing this draft, or an admin, can throw it away."
            )

        if is_public(r):
            # A taken public draft: only while it is still this owner's and
            # neither the AI nor finalize holds it (public.delete_submission).
            seen_owner = r.owner_id
            clear_stale_run(db, report_id)
            if not public.delete_submission(
                db, report_id, seen_owner=seen_owner, actor=user, action="deleted", detail="Unfinished intake",
            ):
                raise public.refusal(db, report_id)
            db.commit()
            remove_intake_dir(report_id)
            remove_incident_dirs(report_id)
            return {"deleted": report_id}

        # Its intake rows and folder, every month folder it has files in,
        # its parts-catalogue look-ups and its sign-off records: the one
        # path the retention clean-up takes too (reports/case_delete.py).
        counted = learned_links.has_observations(db, r.id)
        reference = delete_case_parts(db, r.id)

        plate = ((r.data or {}).get("vehicle_info") or {}).get("plate_number")
        detail = "Unfinished intake" if r.status == "intake" else (plate or "")
        audit(db, user, "deleted", report_id, detail=" · ".join(p for p in (reference, detail) if p))
        db.delete(r)
        db.commit()
        if counted:
            # Step 4B: any Other name or fitting wording typed in it leaves
            # the learned links now (a purge), its counts at the worker's
            # rebuild (the dirty mark went with the commit) -- knowledge rows
            # go with the case. A background task: never fails the delete.
            background_tasks.add_task(learned_links.after_change)
        return {"deleted": report_id}
    finally:
        db.close()


def _enrich_single_report_data(raw_data: dict) -> dict:
    """"Fill derived fields" (the dashboard's former "AI Auto-Map"): only
    what follows from facts already recorded on the case --
      - the vehicle summary string from plate + make + model,
      - the body type from the vehicle catalogue, when make/model are known,
      - Annex A rows listed (unpriced) from the damage found, and the annex
        arithmetic (synthesize_annexes).

    Until 2026-10-21 this guessed make and model from the plate prefix,
    invented an estimated repair cost, insurer, claim type, workshop, claim
    number (reusing a real case's Our Ref), odometer, transmission, tyres,
    steering/brake checks and a police report with a named officer, and
    saved them all as case data. It is not, and never was, a Gemini call.
    """
    import copy

    data = copy.deepcopy(raw_data or {})
    vinfo = dict(data.get("vehicle_info") or {})
    if vinfo.get("make") or vinfo.get("model"):
        if not vinfo.get("body_type"):
            vinfo["body_type"] = body_type_for(vinfo.get("make"), vinfo.get("model"), None)
        if not data.get("vehicle_details"):
            name = " ".join(filter(None, [vinfo.get("make"), vinfo.get("model")]))
            data["vehicle_details"] = " - ".join(filter(None, [vinfo.get("plate_number"), name]))
    data["vehicle_info"] = vinfo
    return synthesize_annexes.synthesize_annexes_for_report(data)


def _is_signed_off(r: Report) -> bool:
    return r.status == "Signed Off" or ((r.data or {}).get("sign_off") or {}).get("status") == "Signed Off"


@app.post("/reports/{report_id}/ai-enrich")
def ai_enrich_report(report_id: str, user: CurrentUser = Depends(editable_case)) -> dict:
    """Fill derived fields on one report (see _enrich_single_report_data)."""
    db = SessionLocal()
    try:
        # Before the read: all of Report.data is written back (as
        # _damage_case).
        hold_write_lock(db, report_id)
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        _refuse_intake_draft(r)
        if _is_signed_off(r):
            raise HTTPException(status_code=409, detail="Report is signed off and locked. Reopen it before editing.")
        r.data = _enrich_single_report_data(r.data or {})
        audit(db, user, "edited", r.id)
        db.commit()
        return {"id": r.id, "status": "enriched", "data": r.data}
    finally:
        db.close()


class OwnerUpdate(BaseModel):
    # Required, so a body missing it can't unassign a case by accident;
    # null means Unassigned.
    owner_id: Optional[str]


@app.patch("/reports/{report_id}/owner")
def set_report_owner(report_id: str, body: OwnerUpdate, user: CurrentUser = Depends(visible_case)) -> dict:
    """Admins hand a case to an active account, or make it Unassigned (only
    admins and "see all" staff see those). Noted in the case history. A
    draft stays with the person filing it."""
    if not can_assign(user):
        raise not_allowed("Only an admin can assign cases.")
    db = SessionLocal()
    try:
        r = db.get(Report, report_id)
        if not r:
            raise HTTPException(status_code=404, detail=CASE_NOT_FOUND)
        if r.status == "intake":
            raise ApiError(409, "This is an unfinished intake; it stays with the person filing it.", "owner_draft")
        target_id = body.owner_id or None
        if target_id == r.owner_id:
            current = owners.owners_by_id(db, [target_id]).get(target_id)
            return {"owner": owners.owner_dict(current)}
        new_owner = db.get(User, target_id) if target_id else None
        if target_id and new_owner is None:
            raise HTTPException(status_code=404, detail="User not found.")
        if new_owner is not None and not new_owner.active:
            raise ApiError(409, "That account is disabled. Enable it first, or choose someone else.", "owner_inactive")
        if owners.set_owner(db, r, new_owner, user):
            # Holding the write lock now: refuse if they were disabled since
            # the check above, so a case never lands on a disabled account.
            db.flush()
            recipient_still_active(db, new_owner)
        db.commit()
        return {"owner": owners.owner_dict(new_owner)}
    finally:
        db.close()


class Reassign(BaseModel):
    from_user_id: str
    # Required, as OwnerUpdate.owner_id; null means Unassigned.
    to_user_id: Optional[str]
    include_signed: bool = False


@app.post("/reports/reassign")
def reassign_cases(body: Reassign, admin: CurrentUser = Depends(require_admin)) -> dict:
    """Admins move all of someone's open cases at once ("Move their cases"
    on the Users screen), and with include_signed their signed-off ones
    too, to an active account or Unassigned. Each case gets an "assigned"
    history entry, as PATCH /reports/{id}/owner writes; drafts stay."""
    db = SessionLocal()
    try:
        source = db.get(User, body.from_user_id)
        if source is None:
            raise HTTPException(status_code=404, detail="User not found.")
        target = case_recipient(db, body.to_user_id, source.id) if body.to_user_id else None
        # Its UPDATE takes the write lock; then the target, who may have
        # been disabled since the check above, is checked again.
        moved = owners.reassign_open_cases(db, source.id, target, admin, include_signed=body.include_signed)
        recipient_still_active(db, target)
        db.commit()
        return {"moved": moved}
    finally:
        db.close()


@app.post("/reports/ai-enrich-all")
def ai_enrich_all_reports(admin: CurrentUser = Depends(require_admin)) -> dict:
    """Fill derived fields on every open report. Signed-off reports are
    skipped -- this used to rewrite them too, past the sign-off lock."""
    db = SessionLocal()
    try:
        count = 0
        for r in db.query(Report).filter(Report.status != "intake").all():
            if _is_signed_off(r):
                continue
            r.data = _enrich_single_report_data(r.data or {})
            audit(db, admin, "edited", r.id)
            count += 1
        db.commit()
        return {"status": "success", "enriched_count": count}
    finally:
        db.close()


# =============================================================================
# Settings & system info
#
# Split deliberately into two halves, because conflating them is exactly
# what made the old Settings page dishonest -- it showed a hardcoded model
# chain (which didn't even match the real one) next to a Save button that
# persisted nothing, implying all of it was editable.
#
#   /settings     -> the few genuinely user-owned values, really persisted
#   /system/info  -> live, read-only facts about how this deployment is
#                    actually configured and what's in it
# =============================================================================

# Only keys listed here can be written, so a typo'd or hostile key can't
# quietly fill the table with junk. The public report settings (P6:
# public_contact_phone, dpo_contact, company_key_billed) are intake/
# public.py's SETTING_KEYS, which stores and reads them; admins only.
ALLOWED_SETTING_KEYS = {"company_name"}


class SettingsUpdateRequest(BaseModel):
    company_name: Optional[str] = None
    # P6, admins only (as all of PUT /settings): the public line the bot
    # gives, and the data-protection contact /privacy shows.
    public_contact_phone: Optional[str] = Field(None, max_length=public.MAX_SETTING_TEXT)
    dpo_contact: Optional[str] = Field(None, max_length=public.MAX_SETTING_TEXT)
    # A JSON true/false, or "true"/"false".
    company_key_billed: Optional[bool] = None

    @field_validator("company_key_billed", mode="before")
    @classmethod
    def _true_or_false(cls, value):
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in ("true", "false"):
            return value.strip().lower() == "true"
        raise ValueError("company_key_billed is true or false")


def _settings(db, user: CurrentUser) -> dict:
    """company_name for everyone signed in; the public report settings only
    for admins (p6_decisions §1)."""
    stored = {r.key: r.value for r in db.query(AppSetting).filter(AppSetting.key.in_(ALLOWED_SETTING_KEYS)).all()}
    result = {key: stored.get(key, "") for key in sorted(ALLOWED_SETTING_KEYS)}
    if user.is_admin:
        result.update(public.settings_dict(db))
    return result


@app.get("/settings")
def get_settings(user: CurrentUser = Depends(current_user)) -> dict:
    db = SessionLocal()
    try:
        return _settings(db, user)
    finally:
        db.close()


@app.put("/settings")
def update_settings(body: SettingsUpdateRequest, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        billed_before = public.company_key_billed(db)
        for key, value in body.model_dump(exclude_none=True).items():
            if key in public.SETTING_KEYS:
                public.save_setting(db, key, value)
                continue
            if key not in ALLOWED_SETTING_KEYS:
                continue
            row = db.get(AppSetting, key)
            if row:
                row.value = value.strip()
            else:
                db.add(AppSetting(key=key, value=value.strip()))
        db.flush()
        billed = public.company_key_billed(db)
        if billed != billed_before:
            # Who said the company key's project is billed: from then on
            # public reports may use it (ai/keys.resolve_keys).
            audit(db, admin, "company_key_billed_on" if billed else "company_key_billed_off")
        db.commit()
        return _settings(db, admin)
    finally:
        db.close()


@app.get("/privacy/contact")
def privacy_contact() -> dict:
    """For the public privacy notice (/privacy#public-reports), read without
    signing in (middleware PUBLIC_PATHS): these two settings, nothing else.
    Empty strings when not set. While the retention clean-up is on
    (public.retention_stated), also "retention": the periods the notice
    states (reports/retention.periods); absent otherwise, as before."""
    db = SessionLocal()
    try:
        return {
            "dpo_contact": public.dpo_contact(db),
            "public_contact_phone": public.public_contact_phone(db),
            **({"retention": retention.periods()} if public.retention_stated() else {}),
        }
    finally:
        db.close()


@app.get("/system/info")
def get_system_info(admin: CurrentUser = Depends(require_admin)) -> dict:
    """Live read-only facts about this deployment. Everything here is
    measured or read from real config at request time -- nothing is a
    hardcoded display value."""
    db = SessionLocal()
    try:
        reports = db.query(Report).all()
        channel_counts: dict[str, int] = {}
        photo_count = 0
        pdf_count = 0
        for r in reports:
            channel_counts[r.channel] = channel_counts.get(r.channel, 0) + 1
            photo_count += len(r.photo_paths or [])
            if r.pdf_path:
                pdf_count += 1

        storage_root = Path(settings.storage_dir)
        storage_bytes = 0
        if storage_root.exists():
            storage_bytes = sum(f.stat().st_size for f in storage_root.rglob("*") if f.is_file())

        return {
            "ai": {
                # The real chain this deployment will actually try, in order.
                "model_chain": [m.strip() for m in settings.gemini_model_chain.split(",") if m.strip()],
                "min_call_interval_seconds": settings.gemini_min_call_interval_seconds,
                "request_timeout_seconds": 45.0,
                # Never the key itself -- only whether one is present.
                "api_key_configured": bool(settings.gemini_api_key),
            },
            "channels": {
                "telegram_configured": bool(settings.telegram_bot_token),
                "whatsapp_configured": bool(settings.twilio_account_sid and settings.twilio_auth_token),
                "reports_by_channel": channel_counts,
            },
            "storage": {
                "reports": len(reports),
                "photos": photo_count,
                "pdfs": pdf_count,
                "bytes_used": storage_bytes,
                "storage_dir": settings.storage_dir,
            },
            "database": {
                # Scheme only -- the URL can contain credentials on a
                # non-sqlite deployment.
                "engine": settings.database_url.split("://", 1)[0],
            },
            "auth": {
                # Every request needs a signed-in user (app/auth).
                "configured": True,
            },
            # People's own AI keys: whether this server can open them, and
            # if not, why and what fixes it (ai/secretbox.py).
            "ai_key_storage": secretbox.describe(),
            # The bot's @username (the bot writes it when it starts; None
            # until then) and how many accounts have connected a Telegram.
            "telegram": {
                "bot_username": chat_links.bot_username(db),
                "accounts_connected": chat_links.accounts_connected(db),
            },
            # What infra/backup.sh last recorded, or None when no backup
            # has been recorded here (Settings > Company shows it in red).
            "last_backup": _last_backup(),
            # The shared quota guard (production and staging on one key,
            # ai/quota_guard.py): this stack's lane, and today's requests per
            # model and lane on each key, by label; None if unreadable.
            "ai_quota": _ai_quota(),
            # C1: the detection profile -- the switches that change what
            # the AI finds or suggests, by name, and their id (ai/
            # profile.py), with this stack's lane and release beside it.
            # Names and values only: no key, token, URL or folder is ever in
            # it (a value shaped like one is masked). None if it can't be
            # made.
            "detection_profile": _detection_profile(),
        }
    finally:
        db.close()


def _detection_profile() -> dict | None:
    """System info's detection_profile: {id, values, lane, release}. Never
    fails system info; a failure is one warning line, no traceback (each
    Company page view asks, and staging's log check fails on tracebacks)."""
    try:
        from app.ai.profile import profile

        return profile()
    except Exception as exc:
        logger.warning("System info: couldn't make the detection profile (%s)", type(exc).__name__)
        return None


def _ai_quota() -> dict | None:
    """System info's ai_quota: quota_guard.summary with the company keys
    named by their labels ("company #1", never a key), and production's
    extras tier. Never fails system info."""
    try:
        labels = {quota_guard.key_tag(key.rate_limit_id): key.label for key in own_keys.company_keys()}
        state = quota_guard.summary(labels)
        state["extras"] = quota_guard.extras_state()
        return state
    except Exception:
        logger.exception("System info: couldn't read the shared AI quota")
        return None


# Written by infra/backup.sh into the data volume, which is STORAGE_DIR in
# the container: {at, reports, local_path, uploaded, bucket}. Outside
# _PUBLIC_FILE_PREFIXES, so never served under /files.
LAST_BACKUP_FILE = ".last_backup"


def _last_backup() -> dict | None:
    """System info's last_backup: {at, reports, uploaded, bucket}, or None
    when there is no record or it can't be read -- never a guess. The
    backup's path on the server (local_path) isn't sent."""
    try:
        raw = json.loads((Path(settings.storage_dir) / LAST_BACKUP_FILE).read_text(encoding="utf-8"))
        # backup.sh writes UTC with a "Z" (2026-11-05T06:17:00Z).
        at = datetime.fromisoformat(raw["at"].replace("Z", "+00:00"))
        reports, uploaded, bucket = raw["reports"], raw["uploaded"], raw.get("bucket")
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if not isinstance(reports, int) or isinstance(reports, bool) or not isinstance(uploaded, bool):
        return None
    return {
        "at": iso_utc(at),
        "reports": reports,
        "uploaded": uploaded,
        "bucket": bucket if isinstance(bucket, str) and bucket else None,
    }


# =============================================================================
# Setup: operator-supplied API keys and connection tests
#
# The Settings page is a SETUP surface, not an internals dashboard -- the
# operator supplies credentials and gets told whether they work. Model
# chain, rate limits and timeouts are deliberately not exposed: they're
# implementation detail the operator can't act on, and the fallback
# behaviour is the system's job to handle silently.
#
# SECURITY: no endpoint here ever returns key material. /setup/llm-keys
# returns only an id, label, created_at and the last 4 characters -- enough
# to tell two keys apart in a list, useless to steal. Note this does NOT
# protect against tampering on its own; only admins can add or delete keys
# (require_admin on each endpoint).
# =============================================================================


class AddApiKeyRequest(BaseModel):
    apiKey: str
    label: Optional[str] = None


def _mask(key: str) -> str:
    return key[-4:] if len(key) >= 4 else "****"


@app.get("/setup/llm-keys")
def list_llm_keys(admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        rows = db.query(ApiKey).filter(ApiKey.provider == "gemini").order_by(ApiKey.created_at).all()
        return {
            # sealed: stored sealed (ai/company_seal.py); readable: this
            # server can open it -- if not, problem says it needs re-entering.
            "keys": [
                {"id": r.id, "label": r.label or "", "created_at": iso_utc(r.created_at),
                 **company_seal.describe(r.key)}
                for r in rows
            ],
            # Surfaces that drafting still works off the deploy-time env var
            # even with no keys added here, so an empty list doesn't look
            # like a broken install.
            "env_key_configured": bool(settings.gemini_api_key),
        }
    finally:
        db.close()


@app.post("/setup/llm-keys")
def add_llm_key(body: AddApiKeyRequest, admin: CurrentUser = Depends(require_admin)) -> dict:
    key = body.apiKey.strip()
    if not key:
        raise HTTPException(status_code=400, detail="API key cannot be empty")
    if company_seal.looks_sealed(key):
        # Stored plain (the secret off), it would read as a sealed row.
        raise HTTPException(status_code=400, detail="That isn't an API key")

    # Someone's own key can't become everyone's: compared by fingerprint
    # (worked out first; it may read the secret).
    fingerprint = own_keys.fingerprint_if_readable(key)
    db = SessionLocal()
    try:
        # Rows are sealed (ai/company_seal.py), so compared opened, not in SQL.
        rows = db.query(ApiKey).filter(ApiKey.provider == "gemini").all()
        existing = company_seal.matching_row(rows, key)
        if existing:
            if company_seal.is_sealed(existing.key):
                raise HTTPException(status_code=409, detail="That API key has already been added")
            # The same key again, on a row saved plain before sealing (or
            # while the secret couldn't be used): re-saving seals that row,
            # with one snapshot of the secret for the seal and the check.
            try:
                snap = secretbox.snapshot()
                existing.key = company_seal.seal(key, snap)
            except secretbox.Unreadable:
                raise HTTPException(status_code=409, detail="That API key has already been added")
            if (body.label or "").strip():
                existing.label = body.label.strip()
            # The plain key's old bytes are zeroed in the page, not left in
            # the file's free space (which the backup copies).
            with company_seal.zeroing(db):
                db.flush()
            if not snap.still_current(db):
                # A reset or a restore since the secret was read: left plain.
                db.rollback()
                raise HTTPException(status_code=409, detail="That API key has already been added")
            audit(db, admin, "company_key_sealed", detail=f"company key ...{_mask(key)} sealed (added again)")
            db.commit()
            return {"id": existing.id, "label": existing.label, "last4": _mask(key), "sealed": True, "resealed": True}
        stored, snap = company_seal.for_storage(key)
        row = ApiKey(provider="gemini", key=stored, label=(body.label or "").strip())
        db.add(row)
        # Checked once flushed, holding SQLite's write lock: an own key being
        # saved meanwhile waits, then finds this one (api/ai_keys.py).
        db.flush()
        owner = own_keys.own_key_owner(db, fingerprint)
        if owner:
            db.rollback()
            audit(db, admin, "ai_key_refused", detail=f"company key ...{_mask(key)} is {owner}'s own key")
            db.commit()
            raise ApiError(409, own_keys.IN_USE, "ai_key_in_use")
        if snap is not None and not snap.still_current(db):
            # Sealed with a secret a reset or a restore has just replaced: kept
            # plain instead, as while the secret can't be used (sealed later).
            row.key = key
            db.flush()
            logger.warning("A company AI key was saved unsealed: the AI key secret changed while it was saved")
        db.commit()
        reset_client_cache()
        return {"id": row.id, "label": row.label, "last4": _mask(key), "sealed": company_seal.is_sealed(row.key)}
    finally:
        db.close()


@app.delete("/setup/llm-keys/{key_id}")
def delete_llm_key(key_id: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    db = SessionLocal()
    try:
        row = db.get(ApiKey, key_id)
        if not row:
            raise HTTPException(status_code=404, detail="API key not found")
        db.delete(row)
        db.commit()
        reset_client_cache()
        return {"deleted": key_id}
    finally:
        db.close()


@app.post("/setup/test/{service}")
async def test_service(service: str, admin: CurrentUser = Depends(require_admin)) -> dict:
    """Proves a credential actually works, rather than only checking that
    a non-empty string is present. Returns ok/false plus a short message
    for display -- never raises for a failed credential, since 'your key
    is wrong' is a normal result here, not a server error."""
    if service == "llm":
        # The company keys, as always: own keys are tested on My AI key.
        keys = own_keys.company_keys()
        # Sealed ones this server can't open are left out of keys (ai/company_seal.py).
        try:
            stuck = company_seal.counts()["unreadable"]
        except Exception:
            stuck = 0
        stuck_note = f"{stuck} company key(s) need re-entering (this server can't open them)" if stuck else ""
        if not keys:
            return {"ok": False, "message": stuck_note or "No API key configured"}

        def _probe(key: own_keys.AiKey) -> tuple[bool, str]:
            try:
                client = get_client(key)
                # Cheapest real call that still proves the key is accepted:
                # list models. Avoids spending generation quota just to
                # answer "does this key work".
                next(iter(client.models.list()), None)
                return True, "Key accepted"
            except Exception as exc:
                return False, own_keys.scrub(str(exc), key.value)[:160]

        working = 0
        first_error = ""
        for k in keys:
            ok, msg = await asyncio.to_thread(_probe, k)
            if ok:
                working += 1
            elif not first_error:
                first_error = msg
        if working:
            message = f"{working} of {len(keys)} key(s) working"
            return {"ok": True, "message": f"{message}; {stuck_note}" if stuck_note else message}
        failed = first_error or "No key accepted"
        return {"ok": False, "message": f"{failed}; {stuck_note}" if stuck_note else failed}

    if service == "telegram":
        if not settings.telegram_bot_token:
            return {"ok": False, "message": "No bot token configured"}

        def _probe_tg() -> tuple[bool, str]:
            try:
                import httpx

                r = httpx.get(
                    f"https://api.telegram.org/bot{settings.telegram_bot_token}/getMe",
                    timeout=10.0,
                )
                data = r.json()
                if r.status_code == 200 and data.get("ok"):
                    return True, f"Connected as @{data['result'].get('username', 'unknown')}"
                return False, str(data.get("description", "Token rejected"))[:160]
            except Exception as exc:
                return False, str(exc)[:160]

        ok, msg = await asyncio.to_thread(_probe_tg)
        return {"ok": ok, "message": msg}

    if service == "whatsapp":
        if not (settings.twilio_account_sid and settings.twilio_auth_token):
            return {"ok": False, "message": "Twilio credentials not configured"}

        def _probe_twilio() -> tuple[bool, str]:
            try:
                import httpx

                r = httpx.get(
                    f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}.json",
                    auth=(settings.twilio_account_sid, settings.twilio_auth_token),
                    timeout=10.0,
                )
                if r.status_code == 200:
                    return True, "Credentials accepted"
                return False, f"Twilio rejected the credentials ({r.status_code})"
            except Exception as exc:
                return False, str(exc)[:160]

        ok, msg = await asyncio.to_thread(_probe_twilio)
        return {"ok": ok, "message": msg}

    raise HTTPException(status_code=404, detail=f"Unknown service {service!r}")


@app.get("/taxonomy")
def get_taxonomy(scope: Scope = None, user: CurrentUser = Depends(current_user)) -> dict:
    """The controlled vocabulary, plus how much of it real cases actually use.

    Usage counts are what make this more than a list: they show which parts
    are genuinely being seen, and -- via `legacy_terms` -- which free-text
    names from before the vocabulary existed are still in the data, so it's
    visible that older reports read differently rather than that being a
    silent inconsistency.

    Counted over the cases GET /reports lists for this ?scope=, drafts left
    out (like analytics).
    """
    db = SessionLocal()
    try:
        reports = _scoped(db.query(Report), user, scope).filter(Report.status != "intake").all()
        # The car map's names count as parts, not legacy terms, whatever the
        # setting (a case may hold one added while it was on).
        canonical = set(CANONICAL_PARTS) | set(CAR_MAP_PARTS)
        part_usage: dict[str, int] = {}
        legacy_usage: dict[str, int] = {}
        type_usage: dict[str, int] = {}

        for r in reports:
            for item in ((r.data or {}).get("damage_summary") or []):
                name = item.get("part")
                if name:
                    bucket = part_usage if name in canonical else legacy_usage
                    bucket[name] = bucket.get(name, 0) + 1
                dtype = item.get("damage_type")
                if dtype:
                    type_usage[dtype] = type_usage.get(dtype, 0) + 1

        return {
            "parts": CANONICAL_PARTS,
            # The car map's own part names (taxonomy.CAR_MAP_PARTS) and
            # whether to offer them (settings.intake_car_map_names "on"):
            # the dashboard's part pickers add them only then, and always
            # show a case's own part, one of these included.
            "car_map_parts": CAR_MAP_PARTS,
            "car_map_names": settings.intake_car_map_names == "on",
            "damage_types": CANONICAL_DAMAGE_TYPES,
            "severities": CANONICAL_SEVERITIES,
            # The firm's Annex A wording (taxonomy.py): the words a
            # condition is made of, in print order; the compounds the
            # firm's reports use most; the whole-word conditions (fittings,
            # kept parts, repair-not-renew); the Remarks values.
            "condition_tokens": FIRM_CONDITION_TOKENS,
            "condition_common": FIRM_CONDITION_COMMON,
            "condition_whole": FIRM_WHOLE_CONDITIONS,
            "remarks": FIRM_REMARKS,
            # Each part's Annex A wording when no past case words it (the
            # floor, taxonomy.firm_part_name): the plain one and the one for
            # a tail-gate body (hatch, SUV, MPV...). The Review step shows a
            # row's "prints as" from them (dashboard lib/reviewChecks.ts).
            "firm_part_names": FIRM_PART_NAMES,
            "firm_part_names_hatch": FIRM_PART_NAMES_HATCH,
            "body_types": BODY_TYPES,
            "model_body_types": MODEL_BODY_TYPES,
            "usage": {
                "parts": part_usage,
                "damage_types": type_usage,
                # Free-text names predating the vocabulary. Shown rather
                # than hidden so the gap between old and new reports is
                # explicit.
                "legacy_terms": legacy_usage,
                "reports_counted": len(reports),
            },
        }
    finally:
        db.close()
