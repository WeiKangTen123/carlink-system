"""Settings > AI usage: the AI run log (models.AiRun, app/ai/runs.py)
summed over the last days, for admins.

    GET /ai-usage?days=30     7, 30 or 90 (default 30)

What the AI did across every case: how many runs, how many failed and why
(the codes), how often Google said 429 and how long the calls waited,
tokens when the SDK reported them, per key (own or company, last 4 only),
per kind of work, per person, and the newest failures with the case to
open. Admin only, like System info: it shows every case and every account.

A6 (plans/2026-11-26-system-check): where the free tier's requests and
the time go -- the requests sent (model tries, not the ones skipped for a
used-up day), Google's "busy" (503) share of them, per case (average,
most, and the cases that sent the most, by id only) and per stage (each
kind of run: requests, busy, seconds from start to end). Worked out in the
same pass over the same rows: no extra query, a bounded answer.

C3: "fallbacks", the readings that ended ok with their list from the zone
reads alone because the main read failed busy (F1; the row's error_code
runs.MAIN_READ_FALLBACK_CODE) -- not failures, but not normal reads either.
Only in the answer when there was one: with F1 off (the default) the
answer is as before.

Nothing here comes from what a member of the public sent: plate_or_ref is
the case's own plate or Our Ref -- and for a report from the public only
Our Ref, as its plate in the case data is the one the sender typed.
"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException

from app.ai.runs import (
    CHECK_KIND,
    FAILED_STATUSES,
    LINK_CHECK_KIND,
    MAIN_READ_FALLBACK_CODE,
    ZONES_KIND,
    actor_names,
    effective_error_code,
    effective_status,
)
from app.auth.core import CurrentUser
from app.auth.deps import require_admin
from app.auth.permissions import PUBLIC_CHANNEL
from app.reports.db import SessionLocal
from app.reports.models import AiRun, Report, iso_utc

router = APIRouter(tags=["ai-usage"])

USAGE_DAYS = (7, 30, 90)
MAX_FAILURES = 50
# A6: the cases that sent the most requests, listed by id (no plate).
MAX_TOP_CASES = 10
# A6: the stages in the order a reading runs them; any other kind after.
STAGE_ORDER = ("sort", "read", "redraft", ZONES_KIND, LINK_CHECK_KIND, CHECK_KIND, "second_look")


def _seconds(row: AiRun) -> float | None:
    """A run's seconds from start to end; None while it has no end. Both
    are UTC, naive as SQLite hands them back or not."""
    if row.finished_at is None or row.started_at is None:
        return None
    return max(0.0, (row.finished_at.replace(tzinfo=None) - row.started_at.replace(tzinfo=None)).total_seconds())


def _share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _stage_rows(by_stage: dict[str, dict]) -> list[dict]:
    """by_stage's rows, in STAGE_ORDER, each with its busy share and its
    average and longest seconds (None when no run of it ended)."""
    order = {kind: n for n, kind in enumerate(STAGE_ORDER)}
    out = []
    for kind, s in sorted(by_stage.items(), key=lambda kv: (order.get(kv[0], len(order)), kv[0])):
        timed = s["timed"]
        out.append({
            "kind": kind,
            "runs": s["runs"],
            "requests": s["requests"],
            "busy": s["busy"],
            "busy_share": _share(s["busy"], s["requests"]),
            "seconds_avg": round(s["seconds"] / timed, 1) if timed else None,
            "seconds_max": round(s["seconds_max"], 1) if timed else None,
        })
    return out


def _case_rows(by_case: dict[str, dict]) -> dict:
    """A6's per-case figures: how many cases, their requests (average and
    most), their seconds on average (each run's start to end, summed), and
    the MAX_TOP_CASES that sent the most requests -- by id only."""
    cases = list(by_case.items())
    timed = [c["seconds"] for _, c in cases if c["timed"]]
    top = sorted(cases, key=lambda kv: (-kv[1]["requests"], kv[0]))[:MAX_TOP_CASES]
    return {
        "cases": len(cases),
        "requests_avg": round(sum(c["requests"] for _, c in cases) / len(cases), 1) if cases else None,
        "requests_max": max((c["requests"] for _, c in cases), default=None),
        "seconds_avg": round(sum(timed) / len(timed), 1) if timed else None,
        "top": [
            {"report_id": rid, "runs": c["runs"], "requests": c["requests"], "busy": c["busy"],
             "busy_share": _share(c["busy"], c["requests"]),
             "seconds": round(c["seconds"], 1) if c["timed"] else None}
            for rid, c in top
        ],
    }


def _plate_or_ref(report: Report | None) -> str | None:
    if report is None:
        return None  # deleted since
    data = report.data or {}
    ref = (data.get("report_id") or "").strip() or None
    # Filed or not: its plate came from the sender.
    if report.channel == PUBLIC_CHANNEL:
        return ref
    plate = ((data.get("vehicle_info") or {}).get("plate_number") or "").strip()
    return plate or ref


@router.get("/ai-usage")
def ai_usage(days: int = 30, admin: CurrentUser = Depends(require_admin)) -> dict:
    if days not in USAGE_DAYS:
        raise HTTPException(status_code=400, detail="days must be 7, 30 or 90.")
    now = datetime.now(timezone.utc)
    # Naive UTC, as SQLite hands DateTime columns back.
    since = (now - timedelta(days=days)).replace(tzinfo=None)
    db = SessionLocal()
    try:
        rows = db.query(AiRun).filter(AiRun.started_at >= since).order_by(AiRun.started_at.desc(), AiRun.id).all()
        names = actor_names(db, {r.actor_user_id for r in rows})

        failed_by_code: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        by_key: dict[tuple, dict] = {}
        by_user: dict[str | None, dict] = {}
        failures: list[tuple[AiRun, str, str | None]] = []
        waits_429 = 0
        waited = 0.0
        tried = False
        tokens_in: int | None = None
        tokens_out: int | None = None
        failed = 0
        # C3: ok readings whose list came from the zone reads alone (F1).
        fallbacks = 0
        # A6: requests sent and busy (503) tries, in all, per stage, per case.
        requests = busy = 0
        by_stage: dict[str, dict] = {}
        by_case: dict[str, dict] = {}
        for row in rows:
            status = effective_status(row, now)
            code = effective_error_code(row, status)
            is_failed = status in FAILED_STATUSES
            if is_failed:
                failed += 1
                key = code or "error"
                failed_by_code[key] = failed_by_code.get(key, 0) + 1
                if len(failures) < MAX_FAILURES:
                    failures.append((row, status, code))
            elif status == "ok" and code == MAIN_READ_FALLBACK_CODE:
                fallbacks += 1
            by_kind[row.kind] = by_kind.get(row.kind, 0) + 1
            key_row = by_key.setdefault(
                (row.key_source, row.key_last4),
                {"key_source": row.key_source, "key_last4": row.key_last4, "runs": 0, "failed": 0},
            )
            key_row["runs"] += 1
            key_row["failed"] += int(is_failed)
            user_row = by_user.setdefault(
                row.actor_user_id, {"name": names.get(row.actor_user_id) if row.actor_user_id else None, "runs": 0, "failed": 0}
            )
            user_row["runs"] += 1
            user_row["failed"] += int(is_failed)
            row_requests = row_busy = 0
            for attempt in row.attempts or []:
                tried = True
                if attempt.get("outcome") == "429":
                    waits_429 += 1
                value = attempt.get("waited_s")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    waited += value
                # A try skipped for a used-up day (or the staging lane's
                # share) was never sent: not a request.
                if attempt.get("outcome") != "day_spent":
                    row_requests += 1
                    row_busy += int(bool(attempt.get("busy")))
            requests += row_requests
            busy += row_busy
            seconds = _seconds(row)
            stage = by_stage.setdefault(row.kind, {"runs": 0, "requests": 0, "busy": 0, "seconds": 0.0,
                                                   "seconds_max": 0.0, "timed": 0})
            stage["runs"] += 1
            stage["requests"] += row_requests
            stage["busy"] += row_busy
            if seconds is not None:
                stage["timed"] += 1
                stage["seconds"] += seconds
                stage["seconds_max"] = max(stage["seconds_max"], seconds)
            if row.report_id:
                case = by_case.setdefault(row.report_id, {"runs": 0, "requests": 0, "busy": 0, "seconds": 0.0,
                                                          "timed": 0})
                case["runs"] += 1
                case["requests"] += row_requests
                case["busy"] += row_busy
                if seconds is not None:
                    case["timed"] += 1
                    case["seconds"] += seconds
            if row.prompt_tokens is not None:
                tokens_in = (tokens_in or 0) + row.prompt_tokens
            if row.output_tokens is not None:
                tokens_out = (tokens_out or 0) + row.output_tokens

        reports = {}
        wanted = {row.report_id for row, _, _ in failures if row.report_id}
        if wanted:
            reports = {r.id: r for r in db.query(Report).filter(Report.id.in_(wanted)).all()}
        out = {
            "days": days,
            "runs": len(rows),
            "failed": failed,
            "failed_by_code": failed_by_code,
            # Model tries Google answered 429, and every second the calls
            # waited (rate-limit slots and the delays 429s asked for); None
            # when no call was made at all.
            "waits_429": waits_429,
            "waited_s": round(waited, 1) if tried else None,
            # Only what the SDK reported; None when it reported nothing.
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            # A6: the requests sent (tries a used-up day skipped left out),
            # how many Google answered "busy" (503) and their share (None
            # when none was sent); per case and per stage.
            "requests": requests,
            "busy": busy,
            "busy_share": _share(busy, requests),
            "per_case": _case_rows(by_case),
            "by_stage": _stage_rows(by_stage),
            "by_key": sorted(by_key.values(), key=lambda k: (-k["runs"], k["key_source"] or "", k["key_last4"] or "")),
            "by_kind": by_kind,
            "by_user": sorted(by_user.values(), key=lambda u: (-u["runs"], u["name"] or "")),
            "failures": [
                {
                    "at": iso_utc(row.started_at),
                    "report_id": row.report_id,
                    "plate_or_ref": _plate_or_ref(reports.get(row.report_id)),
                    "kind": row.kind,
                    "status": status,
                    "error_code": code,
                    "actor_name": names.get(row.actor_user_id) if row.actor_user_id else None,
                }
                for row, status, code in failures
            ],
        }
        if fallbacks:
            # C3: only when there was one (the answer as before otherwise).
            out["fallbacks"] = fallbacks
        return out
    finally:
        db.close()
