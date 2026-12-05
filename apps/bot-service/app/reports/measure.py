"""Step 4C "Measure" (K5; plans/2026-11-23-report-and-parts/L-library-cycle.md
D.1 "7 MEASURE", D.3, 4C-plan.md): for Settings > AI accuracy > Measure
(GET /admin/ai-accuracy/measure), beside the learned links and their
switches (app/parts/link_switches.py). Reads only; no AI call.

  components  per component, from the part observations (step 2B) of the
              cases signed off now that the AI drafted: how often the AI
              was right when it listed it (kept of kept + removed), how
              much of the final list it had found (kept of kept + added),
              and how often a suggestion of it was taken (added from a
              suggestion of those + dismissed + left undecided). A
              component is its canonical family (both sides together) or
              its library component ("component:<key>", named as the
              library names it); every typed "Other" name with no library
              key is one row, never shown (4C-plan FLAG 9).
  versions    the AI-accuracy rows (accuracy.record, one per signed-off
              case) grouped by their knowledge stamp's AI-facing keys
              (VERSION_KEYS: the detection profile, the link table, the car
              map, the reading prompt's label, what the read step sent --
              read_hash, 8 hex of C1's prompt and schema hashes, so a
              prompt or schema change in code under the same label splits
              (review-4c L3) --, the learned links, the kits) -- the
              "before" and "after" of a change side by side. The library
              never reaches the AI: shown as the lowest and highest version
              in a group, not split on (FLAG 8); the releases the group's
              cases were read on are listed, not split on. A row with no
              stamp (from before step 2B) is its own group. The L1 rule
              switches' set (the stamp's l1_off, only while they are on)
              splits too, as "none" or "<how many>:<8 hex>" -- in the
              version only when there, so a group without it is as before.

Counts, part family names, library names and version strings only: no case
id, Our Ref, plate, VIN, anyone's name, typed text or photo.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.intake.l1_switches import label as l1_off_label
from app.parts.history import family_and_side
from app.reports.knowledge import PROMPTS_KEY, READ_KINDS, RELEASE_KEY, clean
from app.reports.models import AiAccuracy, PartObservation, Report
from app.reports.taxonomy import OTHER_PART

SIGNED_OFF = "Signed Off"
VERSION_KEYS = ("profile", "links", "car_map", "prompt", "read_hash", "learned_links", "kits")
# The L1 rule switches' set (knowledge.L1_OFF_KEY): split on, and in a
# group's version only when its stamps have it.
L1_OFF_KEY = "l1_off"
# The releases listed per group (newest first).
MAX_RELEASES = 5
TOP_COMPONENTS = 50
MAX_GROUPS = 20
MAX_CASES = 1000
OTHER_KEY = "other"
OTHER_LABEL = f"{OTHER_PART} (typed names)"
REMOVED = "[removed]"
# The firm works in Singapore time: a month is a Singapore month.
SG_TIME = timezone(timedelta(hours=8))
COMPONENT_COUNTS = ("kept", "removed", "missed", "from_suggestion", "dismissed", "left")


def ratio(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def component_of(part: str | None, family: str | None, component_key: str | None) -> str | None:
    """A row's component: its library key, its family, or OTHER_KEY for a
    typed Other name with no library key; None for no part."""
    if part == OTHER_PART:
        return f"component:{component_key}" if component_key else OTHER_KEY
    if not part:
        return None
    return family or family_and_side(part)[0]


def component_rates(db: Session, top: int = TOP_COMPONENTS) -> dict:
    """{cases, total, rows}: the per-component counts and rates (see the
    module's docstring), the most decided first, at most `top`."""
    signed = select(Report.id).where(Report.status == SIGNED_OFF)
    query = db.query(
        PartObservation.report_id, PartObservation.part, PartObservation.family, PartObservation.component_key,
        PartObservation.outcome, PartObservation.prompted, PartObservation.ai_drafted,
    ).filter(PartObservation.report_id.in_(signed))
    groups: dict[str, dict] = {}
    seen: dict[str, set] = {}
    cases: set[str] = set()
    for report_id, part, family, comp_key, outcome, prompted, ai_drafted in query:
        if not ai_drafted:
            continue
        key = component_of(part, family, comp_key)
        if key is None:
            continue
        if outcome == "added":
            field = "from_suggestion" if prompted else "missed"
        elif outcome in ("kept", "removed", "dismissed", "left"):
            field = outcome
        else:
            continue
        g = groups.setdefault(key, {k: 0 for k in COMPONENT_COUNTS})
        g[field] += 1
        seen.setdefault(key, set()).add(report_id)
        cases.add(report_id)
    names = _component_names(db, {k[len("component:"):] for k in groups if k.startswith("component:")})
    rows = []
    for key, g in groups.items():
        found = g["kept"] + g["removed"]
        final = g["kept"] + g["missed"] + g["from_suggestion"]
        suggested = g["from_suggestion"] + g["dismissed"] + g["left"]
        rows.append({
            "key": key,
            "component": label(key, names),
            **g,
            "cases": len(seen[key]),
            "ai_found": found,
            "hit_rate": ratio(g["kept"], found),
            "found_rate": ratio(g["kept"], final),
            "suggested": suggested,
            "suggestion_rate": ratio(g["from_suggestion"], suggested),
        })
    rows.sort(key=lambda r: (-(r["ai_found"] + r["missed"] + r["suggested"]), -r["cases"], r["component"]))
    return {"cases": len(cases), "total": len(rows), "rows": rows[:max(1, int(top))]}


def _component_names(db: Session, keys: set[str]) -> dict[str, str]:
    """{key: the library's name}; "[removed]" for one 3C removed for
    privacy (as the 4B preview names them)."""
    from app.reports.models import Component

    out: dict[str, str] = {}
    for start in range(0, len(keys), 500):
        chunk = sorted(keys)[start:start + 500]
        for key, name, removed_at in db.query(Component.key, Component.name, Component.removed_at).filter(
                Component.key.in_(chunk)):
            out[key] = REMOVED if removed_at is not None or not name or name == REMOVED else name
    return out


def label(key: str, names: dict[str, str]) -> str:
    if key == OTHER_KEY:
        return OTHER_LABEL
    if key.startswith("component:"):
        return f"{OTHER_PART}: {names.get(key[len('component:'):], REMOVED)}"
    return key


def _month(at: datetime) -> str:
    aware = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return aware.astimezone(SG_TIME).strftime("%Y-%m")


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def read_hash(st: dict) -> str | None:
    """What the read step sent, in 8 hex: a sha256 of the reading runs'
    C1 "<prompt_sha>/<schema_sha>" entries (prompts.read, .redraft,
    .redetect), sorted, once each. None for a stamp from before C1."""
    prompts = st.get(PROMPTS_KEY) if isinstance(st.get(PROMPTS_KEY), dict) else {}
    entries = sorted({e for kind in READ_KINDS for e in (prompts.get(kind) or []) if isinstance(e, str)})
    if not entries:
        return None
    return hashlib.sha256("|".join(entries).encode("utf-8")).hexdigest()[:8]


def version_of(stamp) -> tuple | None:
    """A stamp's AI-facing version (VERSION_KEYS' values, short strings,
    then the L1 rule switches' label), or None for a row with no stamp."""
    st = clean(stamp)
    if st is None:
        return None
    values = {**st, "read_hash": read_hash(st)}
    keys = tuple((v if isinstance(v, str) else None) for v in (values.get(k) for k in VERSION_KEYS))
    return keys + (l1_off_label(st.get(L1_OFF_KEY)),)


def _version_dict(key: tuple | None) -> dict | None:
    """A group's version as the page reads it: VERSION_KEYS' values, and
    l1_off only when the group has it."""
    if key is None:
        return None
    out = dict(zip(VERSION_KEYS, key))
    if len(key) > len(VERSION_KEYS) and key[len(VERSION_KEYS)] is not None:
        out[L1_OFF_KEY] = key[len(VERSION_KEYS)]
    return out


def versions(db: Session, max_cases: int = MAX_CASES, max_groups: int = MAX_GROUPS) -> dict:
    """{cases, groups}: the newest `max_cases` AI-accuracy rows of cases
    signed off now, grouped by version_of (see the module's docstring),
    the group used most recently first, at most `max_groups`."""
    rows = (db.query(AiAccuracy.signed_off_at, AiAccuracy.metrics, AiAccuracy.knowledge)
            .join(Report, Report.id == AiAccuracy.report_id)
            .filter(Report.status == SIGNED_OFF)
            .order_by(AiAccuracy.signed_off_at.desc(), AiAccuracy.report_id)
            .limit(max(1, int(max_cases))))
    groups: dict = {}
    order: list = []
    total = 0
    for at, metrics, stamp in rows:
        total += 1
        key = version_of(stamp)
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"cases": 0, "first": at, "last": at, "libraries": [], "releases": [],
                               "damage": {"kept": 0, "removed": 0, "added": 0},
                               "suggestions": {"shown": 0, "added": 0, "dismissed": 0}}
            order.append(key)
        g["cases"] += 1
        g["first"] = min(g["first"], at)
        g["last"] = max(g["last"], at)
        st = clean(stamp) or {}
        library = st.get("library")
        if isinstance(library, int) and not isinstance(library, bool):
            g["libraries"].append(library)
        release = st.get(RELEASE_KEY)
        if isinstance(release, str) and release not in g["releases"] and len(g["releases"]) < MAX_RELEASES:
            # The rows come newest first: so do the releases.
            g["releases"].append(release)
        m = metrics if isinstance(metrics, dict) else {}
        damage = m.get("damage") if isinstance(m.get("damage"), dict) else {}
        for k in g["damage"]:
            g["damage"][k] += _int(damage.get(k))
        sugg = m.get("suggestions") if isinstance(m.get("suggestions"), dict) else {}
        for k in g["suggestions"]:
            g["suggestions"][k] += _int(sugg.get(k))
    out = []
    for key in order[:max(1, int(max_groups))]:
        g = groups[key]
        d, s = g["damage"], g["suggestions"]
        parts = d["kept"] + d["removed"] + d["added"]
        out.append({
            "stamped": key is not None,
            "version": _version_dict(key),
            "library": {"from": min(g["libraries"]), "to": max(g["libraries"])} if g["libraries"] else None,
            "releases": g["releases"],
            "first_month": _month(g["first"]),
            "last_month": _month(g["last"]),
            "cases": g["cases"],
            "damage": d,
            "rates": {"parts_kept": ratio(d["kept"], parts), "parts_removed": ratio(d["removed"], parts),
                      "parts_added": ratio(d["added"], parts)},
            "suggestions": {**s, "hit_rate": ratio(s["added"], s["shown"])},
        })
    return {"cases": total, "groups_total": len(order), "groups": out}
