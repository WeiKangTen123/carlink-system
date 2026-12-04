"""Step 4B "Learn in shadow" (K3; plans/2026-11-23-report-and-parts/
K-pricing-knowledge.md B.4 (3), B.7; L-library-cycle.md D.2-D.6, F "4B";
4B-plan.md). No AI call anywhere here.

From the de-identified part observations of signed-off cases (step 2B,
app/reports/observations.py) it counts, for each car CONTEXT and each
TRIGGER part at a hit band, how often each COMPANION part or fitting was on
the final list beside it -- and, as negative evidence, how often the
companion was an L1 linked part people marked Not damaged. The result is
the derived table learned_links (models.LearnedLink), rebuilt whole once a
day by the cleanup sweep (intake/cleanup.py, run_due). SHADOW: nothing
reads the table but the admin preview (preview(), GET /admin/learned-
links); no suggestion, AI request or case changes.

The owner's rules (agreed for 4B):

  sources     only cases still "Signed Off" whose observation rows say a
              person confirmed the make and model (vehicle_confirmed) AND
              the point of impact (impact_confirmed) -- the Review step's
              "you" state, recorded at sign-off (review.person_confirmed).
  exclusions  never a practice case: one whose Our Ref is the CL number of
              an imported report (the price book's imported reports ARE
              the 4 practice cases: seed.py, components.counts_as_evidence),
              as history.past_lines matches a case "imported as well";
              nor a case listed in settings.learned_links_exclude; nor the
              ids a caller leaves out (exclude_ids, the fair test).
  counted     per case, the parts on the final list: kept AI finds and
              parts people added unprompted (family level, both sides
              together; a named Other by its library key, else its
              scrubbed name). A trigger is such a part at a hit band
              (HITS: any, or that hit or harder, as a link rule's
              min_hit); a companion is another such part, or a fitting
              renewed with the trigger part itself (its Annex A lines).
  echo guard  a part added BECAUSE it was suggested (the row's prompted:
              added_from "suggestion" -- the only value there is; linked
              and parts-catalogue parts are suggestions too -- or a
              standing "added" decision) neither raises a link nor counts
              against it: that case is left out of that one link
              (prompted_cases). A trigger must itself be unprompted. An
              observation of a SEEDED component (components.seed_keys: the
              price book's wordings, i.e. the practice cases') is no
              evidence at all; nothing here reads the components table or
              a seeded decision's report count. Fittings: a line ticked
              from the "Fittings to renew" checklist is stored as a
              person's typed line, so no echo guard can tell them apart --
              fitting links are counted and shown but never pass
              ("fitting_unguarded") until the pick is recorded.
  decay       a case signed off more than 18 months before the build (or
              its as_of) counts 0.5. Thresholds are on weighted counts.
  thresholds  the link's own cases with the trigger >= 5; with the
              companion >= 3; >= 2 different signers among the cases with
              the companion; Wilson 95% lower bound of the rate >= 0.40.
              Below them a row is still stored, passes false, why_not
              naming each one missed.
  back-off    make + model + body, then make + body, then body + impact
              end, then all cars: the most specific level whose context
              has the minimum weighted cases with the trigger
              (choose_level). The model key is history.model_key's (the
              first word, twins merged), as the observations keep it.
  fair test   build() can run "as of" a date (only cases signed off before
              it; the decay counted from it) and "without these cases"
              (exclude_ids). Its fingerprint hashes the builder's VERSION,
              the thresholds and every counted case's evidence and weight
              -- not the request -- so equal evidence gives an equal
              fingerprint, and a rebuild after a delete equals an earlier
              build without that case.
  privacy     rows hold keys, slugs and counts only: no case id, plate,
              VIN, name, note, photo or price; signers as a count. The
              table is rebuilt whole, and at once when a case leaves the
              counts (after_case_left: DELETE /reports/{id} and its reopen,
              as a background task after their commit; the retention
              clean-up's deletes, in the sweep) -- knowledge rows go with
              the case, a scrubbed Other name typed in it included. The
              preview shows a name no current observation holds (a text
              removed for privacy) as "[removed]".

build() only reads; rebuild() writes the table and the build's facts
(app_settings "learned_links_build") in ONE transaction -- on any error
nothing changes and the old table stays. One rebuild at a time (_LOCK, held
across the build AND the write): a rebuild asked for after a case left
always reads after it and writes last, so one already running when the case
left can't put it back.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import math
import threading
import traceback
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.config import HIT_LEVELS, case_ids, settings
from app.parts.history import cl_ref, family_and_side, is_learned
from app.reports.models import AppSetting, LearnedLink, PartObservation, PastAnnexLine, Report, iso_utc
from app.reports.taxonomy import OTHER_PART

logger = logging.getLogger(__name__)

# Bump when a rule above changes: the next sweep rebuilds at once.
VERSION = 1
# app_settings: the last build's facts (JSON).
BUILD_KEY = "learned_links_build"
RUN_EVERY = timedelta(days=1)
SIGNED_OFF = "Signed Off"
# The context levels, most specific first: the back-off's order.
LEVELS = ("make_model_body", "make_body", "body_end", "all")
# Hit bands: any hit (or none said), then that hit or harder -- the link
# table's min_hit values (intake/link_table.json: medium, heavy, crush).
HITS = ("any", "medium", "heavy", "crush")
TRIGGER, PART, FITTING = "trigger", "part", "fitting"
# The reasons a link does not pass, in this order.
REASONS = ("trigger_cases", "companion_cases", "signers", "wilson", "fitting_unguarded")
# How suggestions reach the list as linked parts (observations.HOWS): the L1
# link table's, not a parts-catalogue diagram's ("catalogue").
LINK_HOW = "link"
# The 95% two-sided normal quantile (statistics.NormalDist().inv_cdf(0.975)).
Z95 = 1.959963984540054
TOP = 50
REMOVED = "[removed]"
_RANK = {level: n for n, level in enumerate(HIT_LEVELS)}
# One rebuild or clear at a time. Only the api process writes the table (the
# cleanup sweep's thread, and a delete's or reopen's background task; uvicorn
# runs one process): held across the build AND the write, so a rebuild that
# began before a case left -- its reads taken before the delete -- writes
# first, and the one asked for after it rebuilds from the case gone. Each
# write is also one SQLite transaction, under its write lock.
_LOCK = threading.Lock()


@dataclass(frozen=True)
class Thresholds:
    """The owner's minimum evidence and decay (agreed for 4B)."""
    min_trigger_cases: float = 5
    min_companion_cases: float = 3
    min_signers: int = 2
    min_wilson: float = 0.40
    decay_after_months: int = 18
    decay_weight: float = 0.5


DEFAULTS = Thresholds()


# ---------------------------------------------------------------- maths


def wilson_lower(k: float, n: float, z: float = Z95) -> float:
    """The Wilson score interval's lower bound of k successes in n (both
    may be weighted, so not whole), at z (95%: Z95). 0 when n is 0. "1 of
    1" is about 0.21, never 100%."""
    if n <= 0:
        return 0.0
    k = min(max(float(k), 0.0), float(n))
    p = k / n
    z2 = z * z
    centre = p + z2 / (2 * n)
    spread = z * math.sqrt(max(p * (1 - p) / n + z2 / (4 * n * n), 0.0))
    return max(0.0, (centre - spread) / (1 + z2 / n))


def months_before(when: datetime, months: int) -> datetime:
    """The same day `months` calendar months earlier (the month's last day
    when it is shorter: 31 August - 18 months = 28/29 February)."""
    years, month0 = divmod(when.month - 1 - months, 12)
    year, month = when.year + years, month0 + 1
    return when.replace(year=year, month=month, day=min(when.day, calendar.monthrange(year, month)[1]))


def _naive(value: datetime | None) -> datetime | None:
    """Naive UTC, as SQLite hands DateTime columns back."""
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- inputs


def configured_exclusions() -> frozenset[str]:
    """settings.learned_links_exclude's case ids."""
    return frozenset(case_ids(settings.learned_links_exclude))


def practice_case_ids(db: Session) -> set[str]:
    """The signed-off cases that are a practice case: whose Our Ref is the
    CL reference of an imported report. The rule history.past_lines uses
    for a case "imported as well" (cl_ref on both sides), and the imported
    reports are the 4 practice cases. Only ids; nothing of the reports is
    kept or shown."""
    from app.parts.learn import our_ref

    imported: set[str] = set()
    for case_ref, source in db.query(PastAnnexLine.case_ref, PastAnnexLine.source_file).distinct():
        if is_learned(case_ref):
            continue
        imported.update(cl_ref(text) for text in (case_ref, source) if text)
    imported.discard("")
    if not imported:
        return set()
    observed = select(PartObservation.report_id).distinct()
    refs = db.query(Report.id, func.json_extract(Report.data, "$.report_id")).filter(
        Report.status == SIGNED_OFF, Report.id.in_(observed))
    out = set()
    for report_id, value in refs:
        ref = our_ref({"report_id": value}) if isinstance(value, (str, int)) else ""
        if ref and ref in imported:
            out.add(report_id)
    return out


def _seed_keys(db: Session) -> set[str]:
    from app.parts.components import seed_keys

    return seed_keys(db)


def part_key(part: str | None, family: str | None, other_name: str | None, component_key: str | None,
             seeds=frozenset()) -> str | None:
    """How a row's part is counted: its canonical family ("Rear Bumper",
    both sides together); a named Other by its library key
    ("component:<key>") or its scrubbed name ("other:<name>"). None: no
    evidence (an unnamed Other, a name removed for privacy, a seeded
    component)."""
    if part == OTHER_PART:
        if component_key:
            return None if component_key in seeds else f"component:{component_key}"
        name = (other_name or "").strip()
        return f"other:{name}" if name and name != REMOVED else None
    if not part:
        return None
    return family or family_and_side(part)[0]


def fitting_key(fitting) -> str | None:
    wording = str(fitting.get("wording") or "").strip() if isinstance(fitting, dict) else ""
    return f"fitting:{wording}" if wording and wording != REMOVED else None


@dataclass
class _Case:
    report_id: str
    signed_off_at: datetime
    signer: str | None
    make: str | None
    model_key: str | None
    body_type: str | None
    impact_end: str | None
    weight: float
    # Evidence parts: key -> the hardest hit's rank (-1: none said).
    present: dict = field(default_factory=dict)
    # Added from a suggestion only (left out both ways).
    prompted: set = field(default_factory=set)
    # An L1 linked part marked Not damaged, not on the list.
    dismissed: set = field(default_factory=set)
    # Evidence part key -> its fittings' keys.
    fittings: dict = field(default_factory=dict)

    def evidence(self) -> list:
        """What the fingerprint hashes of the case."""
        return [
            self.report_id, self.weight, iso_utc(self.signed_off_at), self.signer or "",
            self.make or "", self.model_key or "", self.body_type or "", self.impact_end or "",
            sorted([k, r] for k, r in self.present.items()), sorted(self.prompted), sorted(self.dismissed),
            sorted([k, sorted(v)] for k, v in self.fittings.items() if v),
        ]


def _case_of(rows: list, seeds, weight: float) -> _Case:
    first = rows[0]
    case = _Case(report_id=first.report_id, signed_off_at=_naive(first.signed_off_at), signer=first.signed_by or None,
                 make=first.make or None, model_key=first.model_key or None, body_type=first.body_type or None,
                 impact_end=first.impact_end or None, weight=weight)
    for row in rows:
        key = part_key(row.part, row.family, row.other_name, row.component_key, seeds)
        if key is None:
            continue
        if row.outcome == "kept" or (row.outcome == "added" and not row.prompted):
            case.present[key] = max(case.present.get(key, -1), _RANK.get(row.hit, -1))
            found = {k for k in (fitting_key(f) for f in row.fittings or []) if k}
            if found:
                case.fittings.setdefault(key, set()).update(found)
        elif row.outcome == "added":
            case.prompted.add(key)
        elif row.outcome == "dismissed" and row.how == LINK_HOW:
            case.dismissed.add(key)
    case.prompted -= set(case.present)
    case.dismissed -= set(case.present)
    return case


def _contexts(make, model_key, body_type, impact_end) -> list[tuple[str, tuple]]:
    """(level, context) of a case, most specific first: a level only when
    its fields are known; "all" always."""
    out = []
    if make and model_key and body_type:
        out.append(("make_model_body", (make, model_key, body_type, None)))
    if make and body_type:
        out.append(("make_body", (make, None, body_type, None)))
    if body_type and impact_end:
        out.append(("body_end", (None, None, body_type, impact_end)))
    out.append(("all", (None, None, None, None)))
    return out


def _bands(rank: int) -> list[str]:
    return ["any"] + [band for band in HITS[1:] if rank >= _RANK[band]]


# ---------------------------------------------------------------- counting


@dataclass
class _Tally:
    cases: int = 0
    weight: float = 0.0
    last_seen: datetime | None = None
    signers: set = field(default_factory=set)

    def add(self, case: _Case) -> None:
        self.cases += 1
        self.weight += case.weight
        if self.last_seen is None or case.signed_off_at > self.last_seen:
            self.last_seen = case.signed_off_at
        if case.signer:
            self.signers.add(case.signer)


@dataclass
class _Pair:
    present: _Tally = field(default_factory=_Tally)
    prompted: _Tally = field(default_factory=_Tally)
    dismissed: _Tally = field(default_factory=_Tally)


def why_not(kind: str, n_weight: float, k_weight: float, signers: int, low: float, th: Thresholds) -> list[str]:
    """The thresholds a companion row misses (REASONS' order); [] passes."""
    out = []
    if n_weight < th.min_trigger_cases:
        out.append("trigger_cases")
    if k_weight < th.min_companion_cases:
        out.append("companion_cases")
    if signers < th.min_signers:
        out.append("signers")
    if low < th.min_wilson:
        out.append("wilson")
    if kind == FITTING:
        out.append("fitting_unguarded")
    return out


def _count(cases: list[_Case], th: Thresholds) -> list[dict]:
    triggers: dict[tuple, _Tally] = {}
    pairs: dict[tuple, dict[tuple, _Pair]] = {}
    for case in cases:
        for level, ctx in _contexts(case.make, case.model_key, case.body_type, case.impact_end):
            for trigger, rank in case.present.items():
                for band in _bands(rank):
                    tk = (level, ctx, trigger, band)
                    triggers.setdefault(tk, _Tally()).add(case)
                    mine = pairs.setdefault(tk, {})
                    for other in case.present:
                        if other != trigger:
                            mine.setdefault((other, PART), _Pair()).present.add(case)
                    for other in case.prompted:
                        mine.setdefault((other, PART), _Pair()).prompted.add(case)
                    for other in case.dismissed:
                        mine.setdefault((other, PART), _Pair()).dismissed.add(case)
                    for fit in case.fittings.get(trigger, ()):
                        mine.setdefault((fit, FITTING), _Pair()).present.add(case)
    rows = []
    for (level, ctx, trigger, band), base in triggers.items():
        make, model_key, body_type, impact_end = ctx
        common = {"level": level, "make": make, "model_key": model_key, "body_type": body_type,
                  "impact_end": impact_end, "trigger": trigger, "hit": band,
                  "context_cases": base.cases, "context_weight": base.weight}
        rows.append({**common, "companion": "", "kind": TRIGGER, "trigger_cases": base.cases,
                     "trigger_weight": base.weight, "companion_cases": 0, "companion_weight": 0.0,
                     "prompted_cases": 0, "dismissed_cases": 0, "dismissed_weight": 0.0, "signers": 0,
                     "rate": 0.0, "wilson_low": 0.0, "passes": False, "why_not": None, "last_seen": base.last_seen})
        for (companion, kind), pair in pairs.get((level, ctx, trigger, band), {}).items():
            n_cases = base.cases - pair.prompted.cases
            n_weight = base.weight - pair.prompted.weight
            k = pair.present
            low = wilson_lower(k.weight, n_weight)
            reasons = why_not(kind, n_weight, k.weight, len(k.signers), low, th)
            rows.append({**common, "companion": companion, "kind": kind, "trigger_cases": n_cases,
                         "trigger_weight": n_weight, "companion_cases": k.cases, "companion_weight": k.weight,
                         "prompted_cases": pair.prompted.cases, "dismissed_cases": pair.dismissed.cases,
                         "dismissed_weight": pair.dismissed.weight, "signers": len(k.signers),
                         "rate": (k.weight / n_weight) if n_weight > 0 else 0.0, "wilson_low": low,
                         "passes": not reasons, "why_not": reasons or None, "last_seen": k.last_seen})
    rows.sort(key=lambda r: (LEVELS.index(r["level"]), r["make"] or "", r["model_key"] or "", r["body_type"] or "",
                             r["impact_end"] or "", r["trigger"], HITS.index(r["hit"]), r["kind"] != TRIGGER,
                             r["kind"], r["companion"]))
    return rows


# ---------------------------------------------------------------- the build


@dataclass
class Build:
    """One build: its rows (ready for LearnedLink(**row) with fingerprint
    and built_at), its fingerprint and date, and what it counted."""
    rows: list
    fingerprint: str
    built_at: datetime
    as_of: datetime | None
    thresholds: Thresholds
    cases: dict

    def passing(self) -> int:
        return sum(1 for r in self.rows if r["passes"])

    def meta(self) -> dict:
        """The build's facts, as app_settings keeps them: counts only."""
        return {
            "version": VERSION,
            "built_at": iso_utc(self.built_at),
            "fingerprint": self.fingerprint,
            "as_of": iso_utc(self.as_of) if self.as_of else None,
            "thresholds": asdict(self.thresholds),
            "cases": self.cases,
            "triggers": sum(1 for r in self.rows if r["kind"] == TRIGGER),
            "links": sum(1 for r in self.rows if r["kind"] != TRIGGER),
            "passing": self.passing(),
        }


def fingerprint_of(cases: list[_Case], th: Thresholds) -> str:
    """16 hex of the sha256 of the builder's VERSION, the thresholds and
    each counted case's evidence and weight, written one way."""
    payload = {"v": VERSION, "thresholds": asdict(th), "cases": [c.evidence() for c in sorted(cases, key=lambda c: c.report_id)]}
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


_COLUMNS = (
    PartObservation.report_id, PartObservation.signed_off_at, PartObservation.signed_by, PartObservation.make,
    PartObservation.model_key, PartObservation.body_type, PartObservation.impact_end,
    PartObservation.vehicle_confirmed, PartObservation.impact_confirmed, PartObservation.part,
    PartObservation.family, PartObservation.other_name, PartObservation.component_key, PartObservation.hit,
    PartObservation.outcome, PartObservation.prompted, PartObservation.how, PartObservation.fittings,
)


def build(db: Session, *, as_of: datetime | None = None, exclude_ids=(), thresholds: Thresholds = DEFAULTS,
          now: datetime | None = None) -> Build:
    """The learned links from the observations now (see the module's
    docstring). Reads only. as_of: only cases signed off before it, the
    decay counted from it (else from now). exclude_ids: cases left out
    besides the practice ones."""
    built_at = _naive(now) or _utc_now()
    as_of = _naive(as_of)
    cutoff = months_before(as_of or built_at, thresholds.decay_after_months)
    asked = {str(i) for i in exclude_ids or () if i}
    practice = practice_case_ids(db) | configured_exclusions()
    seeds = _seed_keys(db)
    signed = select(Report.id).where(Report.status == SIGNED_OFF)
    by_case: dict[str, list] = {}
    for row in db.query(*_COLUMNS).filter(PartObservation.report_id.in_(signed)):
        by_case.setdefault(row.report_id, []).append(row)
    left_out: Counter = Counter()
    cases: list[_Case] = []
    for report_id in sorted(by_case):
        rows = by_case[report_id]
        signed_at = _naive(rows[0].signed_off_at)
        if report_id in practice:
            left_out["practice"] += 1
        elif report_id in asked:
            left_out["asked"] += 1
        elif as_of is not None and signed_at >= as_of:
            left_out["after_as_of"] += 1
        elif not all(r.vehicle_confirmed and r.impact_confirmed for r in rows):
            left_out["not_confirmed"] += 1
        else:
            weight = thresholds.decay_weight if signed_at < cutoff else 1.0
            cases.append(_case_of(rows, seeds, weight))
    summary = {
        "signed_off": len(by_case),
        "counted": len(cases),
        "decayed": sum(1 for c in cases if c.weight < 1.0),
        "left_out": {k: left_out.get(k, 0) for k in ("not_confirmed", "practice", "asked", "after_as_of")},
    }
    return Build(rows=_count(cases, thresholds), fingerprint=fingerprint_of(cases, thresholds), built_at=built_at,
                 as_of=as_of, thresholds=thresholds, cases=summary)


def choose_level(rows, *, make: str | None, model_key: str | None, body_type: str | None,
                 impact_end: str | None, trigger: str, hit: str = "any",
                 thresholds: Thresholds = DEFAULTS) -> str | None:
    """The back-off: for a case of this context (fields as the
    observations keep them), the most specific level whose context has at
    least the minimum weighted cases with the trigger at this hit band;
    "all" when none has (if the trigger is there at all); None when the
    trigger is nowhere. rows: a build's rows, or the table's (table_rows)."""
    wanted = dict(_contexts(make, model_key, body_type, impact_end))
    have: dict[str, float] = {}
    for r in rows:
        if r["kind"] != TRIGGER or r["trigger"] != trigger or r["hit"] != hit:
            continue
        if wanted.get(r["level"]) == (r["make"], r["model_key"], r["body_type"], r["impact_end"]):
            have[r["level"]] = r["context_weight"]
    for level in LEVELS:
        if have.get(level, 0.0) >= thresholds.min_trigger_cases:
            return level
    return "all" if "all" in have else None


def table_rows(db: Session) -> list[dict]:
    """The table now, as build() gives its rows (without the id)."""
    names = [c.key for c in LearnedLink.__table__.columns if c.key != "id"]
    return [{n: getattr(r, n) for n in names} for r in db.query(LearnedLink).order_by(LearnedLink.id)]


# ---------------------------------------------------------------- writing


def last_build(db: Session) -> dict | None:
    row = db.get(AppSetting, BUILD_KEY)
    if row is None or not row.value:
        return None
    try:
        meta = json.loads(row.value)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


def _save_meta(db: Session, meta: dict) -> None:
    text = json.dumps(meta, sort_keys=True)
    row = db.get(AppSetting, BUILD_KEY)
    if row is None:
        db.add(AppSetting(key=BUILD_KEY, value=text))
    else:
        row.value = text


def write(db: Session, result: Build) -> dict:
    """Replaces the table with this build, and its facts, in ONE
    transaction; commits. On any error it rolls back -- the old rows and
    facts stay -- and raises."""
    meta = result.meta()
    db.rollback()  # the build's reads end here: the delete opens the write
    try:
        db.query(LearnedLink).delete(synchronize_session=False)
        if result.rows:
            stamp = {"fingerprint": result.fingerprint, "built_at": result.built_at}
            db.execute(insert(LearnedLink), [{**r, **stamp} for r in result.rows])
        _save_meta(db, meta)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return meta


def rebuild(db: Session, *, as_of: datetime | None = None, exclude_ids=(), thresholds: Thresholds = DEFAULTS,
            now: datetime | None = None) -> dict:
    """build() then write(): the table and its facts replaced at once.
    Returns the build's facts. The work is done before the write, outside
    SQLite's write lock, but under _LOCK: a case that leaves meanwhile asks
    for the next rebuild (after_case_left), which waits for this one."""
    with _LOCK:
        return write(db, build(db, as_of=as_of, exclude_ids=exclude_ids, thresholds=thresholds, now=now))


def clear(db: Session) -> bool:
    """The switch off: the table and its facts emptied, so no stale counts
    stay. True when there was anything; nothing is written otherwise."""
    with _LOCK:
        if db.query(LearnedLink.id).first() is None and db.get(AppSetting, BUILD_KEY) is None:
            return False
        try:
            db.query(LearnedLink).delete(synchronize_session=False)
            row = db.get(AppSetting, BUILD_KEY)
            if row is not None:
                db.delete(row)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return True


def _due(last: dict | None, now: datetime) -> bool:
    """No build yet, another VERSION or thresholds, an "as of" build (a
    fair test written by hand), or the last one a day old (RUN_EVERY)."""
    if not last or last.get("version") != VERSION or last.get("thresholds") != asdict(DEFAULTS) or last.get("as_of"):
        return True
    try:
        at = _naive(datetime.fromisoformat(str(last.get("built_at"))))
    except ValueError:
        return True
    return now - at >= RUN_EVERY


def run_due(now: datetime | None = None, *, force: bool = False) -> dict | None:
    """The cleanup sweep's step (intake/cleanup.py): with the switch on,
    rebuilds when due (_due; force: anyway) and returns the build's facts,
    else None. Off: empties a table built before (clear) and returns None.
    Logs counts only."""
    from app.reports.db import SessionLocal

    now = _naive(now) or _utc_now()
    db = SessionLocal()
    try:
        if settings.learned_links_rebuild != "on":
            if clear(db):
                logger.info("Learned links: the switch is off; the table built before was emptied")
            return None
        if not force and not _due(last_build(db), now):
            return None
        meta = rebuild(db, now=now)
    finally:
        db.close()
    c = meta["cases"]
    logger.info("Learned links (shadow): %d link(s), %d passing, from %d of %d signed-off case(s) "
                "(left out: %d unconfirmed, %d practice); fingerprint %s",
                meta["links"], meta["passing"], c["counted"], c["signed_off"], c["left_out"]["not_confirmed"],
                c["left_out"]["practice"], meta["fingerprint"])
    return meta


def has_observations(db: Session, report_id: str) -> bool:
    """Whether the case has part observations: only then can the table
    hold anything of it (it is built from them alone)."""
    return db.query(PartObservation.id).filter(PartObservation.report_id == report_id).first() is not None


def after_case_left(now: datetime | None = None) -> dict | None:
    """A case left the counts -- deleted, reopened, or deleted by the
    retention clean-up: rebuild now, so nothing of it stays in the table
    until the next daily build -- the owner's rule: knowledge rows are
    deleted with the case, a scrubbed Other name typed in it included.
    DELETE /reports/{id} and its reopen add it as a background task after
    their commit; the cleanup sweep calls it after the retention clean-up's
    deletes. See rebuild_now."""
    return rebuild_now(now)


def after_knowledge_redacted() -> dict | None:
    """Step 3C's "remove for privacy" (a part's texts, one other name, an
    edit with the privacy tick, the copies cleared: api/component_queue.py)
    turned Other names in the observations into "[removed]": rebuild now, so
    the old "other:<name>" key leaves the raw table at once, not at the next
    daily build. Added as a background task after the decision's commit,
    when it changed an observation. See rebuild_now."""
    return rebuild_now()


def rebuild_now(now: datetime | None = None) -> dict | None:
    """A rebuild now (run_due(force=True), under _LOCK; the switch off, the
    table emptied instead). Returns the build's facts, or None.

    Never raises, so it never fails the request that asked for it: a
    failure is logged by its kind only, and the table is then emptied rather
    than left holding what should have gone -- with no build facts the next
    sweep rebuilds it."""
    try:
        return run_due(now, force=True)
    except Exception as exc:
        log_failure(exc)
    from app.reports.db import SessionLocal

    try:
        db = SessionLocal()
        try:
            clear(db)
        finally:
            db.close()
    except Exception as exc:
        log_failure(exc)
    return None


def log_failure(exc: BaseException) -> None:
    """A failed rebuild, by its kind and where only: a database error's
    message can carry the statement's values."""
    logger.error("Learned links: the rebuild failed (%s)\n%s", type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)).rstrip())


# ---------------------------------------------------------------- preview


def _live_texts(db: Session, keys: set[str]) -> tuple[set[str], set[str]]:
    """Of the Other names and fitting wordings in these keys, the ones the
    observations still hold."""
    want_names = {k[len("other:"):] for k in keys if k.startswith("other:")}
    want_wordings = {k[len("fitting:"):] for k in keys if k.startswith("fitting:")}
    names: set[str] = set()
    if want_names:
        names = {n for (n,) in db.query(PartObservation.other_name).filter(
            PartObservation.other_name.in_(sorted(want_names))).distinct()}
    wordings: set[str] = set()
    if want_wordings:
        for (fittings,) in db.query(PartObservation.fittings):
            for f in fittings or []:
                if isinstance(f, dict) and f.get("wording") in want_wordings:
                    wordings.add(str(f["wording"]))
    return names, wordings


def _component_names(db: Session, keys: set[str]) -> dict[str, str]:
    from app.reports.models import Component

    if not keys:
        return {}
    out = {}
    for key, name, removed_at in db.query(Component.key, Component.name, Component.removed_at).filter(
            Component.key.in_(sorted(keys))):
        out[key] = REMOVED if removed_at is not None or not name or name == REMOVED else name
    return out


def label(key: str, names: set[str], wordings: set[str], components: dict[str, str]) -> str:
    """How the preview names a key; a text no current observation holds
    (a case gone, a name removed for privacy) is "[removed]"."""
    if key.startswith("other:"):
        name = key[len("other:"):]
        return f"{OTHER_PART}: {name if name in names else REMOVED}"
    if key.startswith("component:"):
        return f"{OTHER_PART}: {components.get(key[len('component:'):], REMOVED)}"
    if key.startswith("fitting:"):
        wording = key[len("fitting:"):]
        return wording if wording in wordings else REMOVED
    return key


def state_of(meta: dict | None) -> str:
    """not_built | not_enough_cases | none_pass | ready."""
    if not meta:
        return "not_built"
    needed = (meta.get("thresholds") or {}).get("min_trigger_cases", DEFAULTS.min_trigger_cases)
    if (meta.get("cases") or {}).get("counted", 0) < needed:
        return "not_enough_cases"
    return "ready" if meta.get("passing") else "none_pass"


def preview(db: Session, top: int = TOP) -> dict:
    """GET /admin/learned-links: the switch, the last build's facts, its
    state, and its top links -- passing first, then by Wilson bound and
    weight; links with the companion on the list at least once. Labels
    only: no key a removed text could hide in, no case, no name."""
    meta = last_build(db)
    rows = (db.query(LearnedLink).filter(LearnedLink.kind != TRIGGER, LearnedLink.companion_cases > 0)
            .order_by(LearnedLink.passes.desc(), LearnedLink.wilson_low.desc(), LearnedLink.companion_weight.desc(),
                      LearnedLink.trigger_cases.desc(), LearnedLink.id).limit(max(1, min(int(top), 200))).all())
    keys = {k for r in rows for k in (r.trigger, r.companion)}
    names, wordings = _live_texts(db, keys)
    components = _component_names(db, {k[len("component:"):] for k in keys if k.startswith("component:")})
    needed = ((meta or {}).get("thresholds") or {}).get("min_trigger_cases", DEFAULTS.min_trigger_cases)
    return {
        "switch": settings.learned_links_rebuild,
        "shadow": True,
        "state": state_of(meta),
        "needed_cases": needed,
        "build": meta,
        "top": [{
            "level": r.level,
            "context": {"make": r.make, "model_key": r.model_key, "body_type": r.body_type, "impact_end": r.impact_end},
            "trigger": label(r.trigger, names, wordings, components),
            "hit": r.hit,
            "companion": label(r.companion, names, wordings, components),
            "kind": r.kind,
            "trigger_cases": r.trigger_cases,
            "companion_cases": r.companion_cases,
            "trigger_weight": round(r.trigger_weight, 2),
            "companion_weight": round(r.companion_weight, 2),
            "prompted_cases": r.prompted_cases,
            "dismissed_cases": r.dismissed_cases,
            "signers": r.signers,
            "rate": round(r.rate, 4),
            "wilson_low": round(r.wilson_low, 4),
            "passes": bool(r.passes),
            "why_not": list(r.why_not or []),
            "last_seen": iso_utc(r.last_seen)[:10] if r.last_seen else None,
        } for r in rows],
    }
