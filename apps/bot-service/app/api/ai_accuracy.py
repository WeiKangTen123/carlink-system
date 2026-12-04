"""Settings > AI accuracy (contract 8 L, 2026-11-12): what surveyors kept,
removed, added or changed of the AI's drafts before signing off -- the
AiAccuracy rows app/reports/accuracy.py records at sign-off -- for admins.

    GET /admin/ai-accuracy?since=YYYY-MM-DD   a Singapore date; default every case
    GET /admin/ai-accuracy?profile=<id>        C1: only the cases read under that
                                               detection profile ("none": those
                                               with no profile, from before C1)

Answer: totals and the same per month (Singapore time, with that month's
most missed and removed parts), each with the rates the page shows; the
cases, newest first (id, Our Ref, make and model, when signed off, the
models that read it, its detection profile, its metrics); and the parts the
AI missed or people removed most often, by family (both sides together),
with the Annex A lines people add or remove most often. Only
cases signed off now: a row left by a reopen that couldn't remove it is
not counted. Plus whether signed-off cases teach the parts history
(settings.learn_from_signed_off) and how many are in it.

C1 (plans/2026-11-26-system-check A1): "profiles", the same sums per
detection profile (app/ai/profile.py: the switches that change what the AI
finds), newest first, with when its first and last case were signed off,
the models that read its cases (each with how many cases: one profile can
read with other models, e.g. on the staging lane), its lanes and its
releases -- over the newest MAX_CASES cases since `since`, whichever
profile is picked, so the page can always list them. "profile" is the one
picked (None: all); its cases are picked in the database, before the
MAX_CASES cap. A case from before C1 has the profile None (and no lane or
release). "profile_now" is the running settings' id, so the page can mark
it. Each case also says its lane and release (None before C1).

The rates (null when there is nothing to divide by):
  parts_kept / parts_removed / parts_added  of every part on either list
                                            (kept + removed + added)
  wrong_side, remarks_changed,              of the parts kept
  condition_changed
  lines_kept / lines_removed                of the Annex A lines the machine
                                            writes from the AI's damage list
  lines_added                               of the signed-off lines
  price_changed                             of the kept lines the machine priced
  fields_kept / fields_changed /            of the fields the AI filled
  fields_emptied

Plus (contract 9) the suggestions' counts summed: shown, added, dismissed,
left, looked_first, and the same by source, read and re-check verdict
(accuracy.sum_suggestions) -- counts only, and 0 from rows before them.

Admin only, like AI usage: it lists every case. Never a plate: Our Ref and
the make and model as the case data has them.
"""
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import defer

from app.auth.core import CurrentUser
from app.auth.deps import require_admin
from app.config import settings
from app.parts.history import family_and_side, normalise_item
from app.parts.learn import learned_cases
from app.reports.accuracy import ANNEX_COUNTS, DAMAGE_COUNTS, FIELD_COUNTS, sum_regroups, sum_suggestions
from app.reports.db import SessionLocal
from app.reports.models import AiAccuracy, Report, iso_utc
from app.reports.taxonomy import OTHER_PART

router = APIRouter(tags=["ai-accuracy"])

# The firm works in Singapore time: a month is a Singapore month.
SG_TIME = timezone(timedelta(hours=8))
MAX_CASES = 1000
TOP = 10


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def _month(at: datetime) -> str:
    aware = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return aware.astimezone(SG_TIME).strftime("%Y-%m")


def _summed(metrics: list[dict]) -> dict:
    """Totals over cases' metrics, with the rates. Annex A only over the
    cases it was compared on (an Annex A rebuilt from the AI's draft)."""
    damage, annex, fields = Counter(), Counter(), Counter()
    compared = 0
    # Step 4A (D5): the small fittings people added, kept out of the misses;
    # only once some case has them (a case without stores none).
    fittings: int | None = None
    for m in metrics:
        d = m.get("damage") if isinstance(m.get("damage"), dict) else {}
        a = m.get("annex_a") if isinstance(m.get("annex_a"), dict) else {}
        f = m.get("fields") if isinstance(m.get("fields"), dict) else {}
        for key in DAMAGE_COUNTS:
            damage[key] += _int(d.get(key))
        if "fittings" in d:
            fittings = (fittings or 0) + _int(d.get("fittings"))
        for key in ("final", "final_machine", "final_typed"):
            annex[key] += _int(a.get(key))
        if a.get("machine") is not None:
            compared += 1
            for key in ANNEX_COUNTS:
                annex[key] += _int(a.get(key))
        for key in FIELD_COUNTS:
            fields[key] += _int(f.get(key))
    parts = damage["kept"] + damage["removed"] + damage["added"]
    rates = {
        "parts_kept": _ratio(damage["kept"], parts),
        "parts_removed": _ratio(damage["removed"], parts),
        "parts_added": _ratio(damage["added"], parts),
        "wrong_side": _ratio(damage["side_changed"], damage["kept"]),
        "remarks_changed": _ratio(damage["remarks_changed"], damage["kept"]),
        "condition_changed": _ratio(damage["condition_changed"], damage["kept"]),
        "lines_kept": _ratio(annex["kept"], annex["machine"]),
        "lines_removed": _ratio(annex["removed"], annex["machine"]),
        "lines_added": _ratio(annex["added"], annex["kept"] + annex["added"]),
        "price_changed": _ratio(annex["price_changed"], annex["priced_kept"]),
        "fields_kept": _ratio(fields["kept"], fields["ai_filled"]),
        "fields_changed": _ratio(fields["changed"], fields["ai_filled"]),
        "fields_emptied": _ratio(fields["emptied"], fields["ai_filled"]),
    }
    return {
        "cases": len(metrics),
        "damage": {**{key: damage[key] for key in DAMAGE_COUNTS},
                   **({"fittings": fittings} if fittings is not None else {})},
        "annex_a": {"cases_compared": compared, **{key: annex[key] for key in ANNEX_COUNTS + ("final", "final_machine", "final_typed")}},
        "fields": {key: fields[key] for key in FIELD_COUNTS},
        "rates": rates,
        "suggestions": sum_suggestions(metrics),
        # B5: only once some case counts regroups (the setting off: absent).
        **({"regroups": regroups} if (regroups := sum_regroups(metrics)) is not None else {}),
    }


def _family(label: str) -> str:
    """A part as the most-missed list counts it: its family, both sides
    and "(side undetermined)" together; a named unlisted part by its name."""
    if label.startswith(OTHER_PART + ":"):
        return label[len(OTHER_PART) + 1:].strip() or OTHER_PART
    return family_and_side(label)[0]


def _top_parts(metrics: list[dict], key: str) -> list[dict]:
    """The families in damage[key] of most cases (each case counts once)."""
    counts: Counter = Counter()
    for m in metrics:
        names = (m.get("damage") or {}).get(key) if isinstance(m.get("damage"), dict) else None
        counts.update({_family(str(n)) for n in names or [] if str(n).strip()})
    return [{"part": part, "cases": n} for part, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]]


def _top_lines(metrics: list[dict], key: str) -> list[dict]:
    """The Annex A wordings in annex_a[key] of most cases, by wording
    (history.normalise_item), shown as most often written."""
    counts: Counter = Counter()
    wordings: dict[str, Counter] = {}
    for m in metrics:
        names = (m.get("annex_a") or {}).get(key) if isinstance(m.get("annex_a"), dict) else None
        seen = set()
        for name in names or []:
            text = str(name).strip()
            norm = normalise_item(text)
            if not norm:
                continue
            wordings.setdefault(norm, Counter())[text] += 1
            seen.add(norm)
        counts.update(seen)
    out = []
    for norm, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP]:
        common = wordings[norm].most_common()
        top = max(c for _, c in common)
        out.append({"line": sorted(w for w, c in common if c == top)[0], "cases": n})
    return out


def _since(value: Optional[str]) -> datetime | None:
    if not value:
        return None
    try:
        day = date.fromisoformat(value.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="since must be a date: YYYY-MM-DD.")
    # Naive UTC, as SQLite hands DateTime columns back.
    return datetime.combine(day, time(), SG_TIME).astimezone(timezone.utc).replace(tzinfo=None)


def _vehicle(data: dict) -> str | None:
    vehicle = data.get("vehicle_info") if isinstance(data.get("vehicle_info"), dict) else {}
    name = " ".join(str(v).strip() for v in (vehicle.get("make"), vehicle.get("model")) if v and str(v).strip())
    return name or None


# C1: ?profile= for the cases with no profile (signed off before C1).
NO_PROFILE = "none"
_PROFILE_ID = re.compile(r"[0-9a-f]{6,40}")


# A lane or release in a stamp: a short word ("prod", "unknown", 12 hex, a tag).
_STAMP_WORD = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,39}")
MAX_GROUP_MODELS = 6
MAX_GROUP_RELEASES = 6


def _profile_of(row: AiAccuracy) -> str | None:
    """The case's detection profile id, from its row's knowledge stamp (C1);
    None for a row from before, or a stamp without one."""
    stamp = row.knowledge if isinstance(row.knowledge, dict) else {}
    value = stamp.get("profile")
    return value.strip()[:40] if isinstance(value, str) and _PROFILE_ID.fullmatch(value.strip()) else None


def _stamp_word(row: AiAccuracy, key: str) -> str | None:
    """The row's stamped lane or release (C1); None when it has none."""
    stamp = row.knowledge if isinstance(row.knowledge, dict) else {}
    value = stamp.get(key)
    return value.strip() if isinstance(value, str) and _STAMP_WORD.fullmatch(value.strip()) else None


def _measured(row: AiAccuracy) -> dict:
    """What the sums and the profile groups need of a row."""
    return {
        "signed_off_at": iso_utc(row.signed_off_at),
        "month": _month(row.signed_off_at),
        "models": row.models if isinstance(row.models, list) else [],
        "version": row.version,
        "profile": _profile_of(row),
        "lane": _stamp_word(row, "lane"),
        "release": _stamp_word(row, "release"),
        "metrics": row.metrics if isinstance(row.metrics, dict) else {},
    }


def _profile_filter(picked: str):
    """The database's side of ?profile= (C1), so the MAX_CASES cap counts
    that profile's cases only: the stamp's profile, or none at all (a row
    from before C1, or no stamp). The exact rule (_profile_of) still runs
    on the rows it returns."""
    value = func.json_extract(AiAccuracy.knowledge, "$.profile")
    return value.is_(None) if picked == NO_PROFILE else value == picked


def _picked(value: Optional[str]) -> str | None:
    """?profile= checked: an id (hex), "none", or nothing (every case)."""
    text = (value or "").strip().lower()
    if not text:
        return None
    if text != NO_PROFILE and not _PROFILE_ID.fullmatch(text):
        raise HTTPException(status_code=400, detail="profile must be a detection profile id (hex) or \"none\".")
    return text


def _group_models(group: list[dict]) -> list[dict]:
    """The models that read a profile's cases, each with how many cases, the
    most first: the same switches can read with other models (M1)."""
    counts: Counter = Counter()
    for case in group:
        counts.update({m.strip()[:60] for m in case["models"] if isinstance(m, str) and m.strip()})
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"model": model, "cases": n} for model, n in ranked[:MAX_GROUP_MODELS]]


def _profiles(cases: list[dict]) -> list[dict]:
    """The sums per detection profile, the profile used most recently first
    (cases are newest first); a None profile is the cases from before C1.
    Each with its reading models, its lanes and its releases (newest
    first)."""
    groups: dict[str | None, list[dict]] = {}
    for case in cases:
        groups.setdefault(case["profile"], []).append(case)
    return [
        {"profile": profile, "first_signed_off_at": group[-1]["signed_off_at"],
         "last_signed_off_at": group[0]["signed_off_at"], "models": _group_models(group),
         "lanes": sorted({c["lane"] for c in group if c["lane"]}),
         "releases": list(dict.fromkeys(c["release"] for c in group if c["release"]))[:MAX_GROUP_RELEASES],
         **_summed([c["metrics"] for c in group])}
        for profile, group in groups.items()
    ]


def _profile_now() -> str | None:
    try:
        from app.ai.profile import profile_id

        return profile_id()
    except Exception:
        return None


@router.get("/admin/ai-accuracy")
def ai_accuracy(since: Optional[str] = None, profile: Optional[str] = None,
                admin: CurrentUser = Depends(require_admin)) -> dict:
    start = _since(since)
    picked = _picked(profile)
    db = SessionLocal()

    def newest(query):
        """Signed-off cases only (since `start`), the newest MAX_CASES."""
        query = query.join(Report, Report.id == AiAccuracy.report_id).filter(Report.status == "Signed Off")
        if start is not None:
            query = query.filter(AiAccuracy.signed_off_at >= start)
        return query.order_by(AiAccuracy.signed_off_at.desc(), AiAccuracy.report_id).limit(MAX_CASES).all()

    try:
        query = db.query(AiAccuracy, Report).options(defer(Report.ai_draft))
        if picked is not None:
            query = query.filter(_profile_filter(picked))
        cases = []
        for row, report in newest(query):
            data = report.data if isinstance(report.data, dict) else {}
            cases.append({
                "report_id": row.report_id,
                "our_ref": str(data.get("report_id") or "").strip() or None,
                "vehicle": _vehicle(data),
                **_measured(row),
            })
        cases = [c for c in cases if picked is None or (c["profile"] or NO_PROFILE) == picked]
        # The profile list covers every profile, whichever is picked: with
        # one picked, the rows again without the case data (L6).
        every = cases if picked is None else [_measured(row) for row in newest(db.query(AiAccuracy))]
        by_month: dict[str, list[dict]] = {}
        for case in cases:
            by_month.setdefault(case["month"], []).append(case["metrics"])
        all_metrics = [c["metrics"] for c in cases]
        return {
            "since": start and since.strip(),
            "profile": picked,
            "profile_now": _profile_now(),
            "profiles": _profiles(every),
            "totals": _summed(all_metrics),
            "months": [
                {"month": month, **_summed(metrics), "most_missed": _top_parts(metrics, "added_parts"),
                 "most_removed": _top_parts(metrics, "removed_parts")}
                for month, metrics in sorted(by_month.items(), reverse=True)
            ],
            "cases": cases,
            "most_missed": _top_parts(all_metrics, "added_parts"),
            "most_removed": _top_parts(all_metrics, "removed_parts"),
            "lines_added_most": _top_lines(all_metrics, "added_lines"),
            "lines_removed_most": _top_lines(all_metrics, "removed_lines"),
            "learning": {"on": settings.learn_from_signed_off, "cases": len(learned_cases(db))},
        }
    finally:
        db.close()
