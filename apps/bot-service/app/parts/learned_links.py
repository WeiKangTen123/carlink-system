"""Step 4B "Learn in shadow" (K3; plans/2026-11-23-report-and-parts/
K-pricing-knowledge.md B.4 (3), B.7; L-library-cycle.md D.2-D.6, F "4B";
4B-plan.md; review-4b.md). No AI call anywhere here.

From the de-identified part observations of signed-off cases (step 2B,
app/reports/observations.py) it counts, for each car CONTEXT and each
TRIGGER part at a hit band, how often each COMPANION part or fitting was on
the final list beside it -- and, as negative evidence, how often the
companion was an L1 linked part people marked Not damaged. The result is
the derived table learned_links (models.LearnedLink). SHADOW: nothing
reads the table but the admin preview (preview(), GET /admin/learned-
links); no suggestion, AI request or case changes. The switch
LEARNED_LINKS_REBUILD ships OFF (on in staging first, then in production on
the owner's word).

The owner's rules (agreed for 4B):

  sources     only cases still "Signed Off" whose observation rows say a
              person confirmed the make and model (vehicle_confirmed) AND
              the point of impact (impact_confirmed) -- the Review step's
              "you" state, recorded at sign-off (review.person_confirmed).
  exclusions  never a practice case: one whose Our Ref matches (ref_key:
              "CL 10001", "CL10001", "CL/10001", "10001") a reference on
              the LASTING practice list (app_settings PRACTICE_KEY: the CL
              numbers of the imported reports -- the price book's imported
              reports ARE the 4 practice cases -- added at each rebuild,
              never removed, so deleting an import from the price book
              doesn't make its re-entry evidence); nor a case listed in
              settings.learned_links_exclude; nor the ids a caller leaves
              out (exclude_ids, the fair test). A real case whose
              spreadsheet was imported is left out too (accepted).
  counted     per case, the parts on the final list: kept AI finds and
              parts people added unprompted (family level, both sides
              together; a named Other by its library key, else its
              scrubbed name). A trigger is such a part at a hit band
              (HITS: any, or that hit or harder, as a link rule's
              min_hit); a companion is another such part, or a fitting
              renewed with the trigger part itself (its Annex A lines).
  echo guard  a part added BECAUSE it was suggested (the row's prompted)
              neither raises a link nor counts against it: that case is left
              out of that one link (prompted_cases). A trigger must itself
              be unprompted; a family on the list (one side kept) is not
              "prompted" because its other side was added from a
              suggestion. An observation of a SEEDED component
              (components.seed_keys) is no evidence at all. Fittings: a line
              ticked from the "Fittings to renew" checklist is stored as a
              person's typed line, so fitting links are counted but never
              pass ("fitting_unguarded") until the pick is recorded.
  removed     a name or fitting wording 3C removed for privacy
              (component_queue.removed_prints / is_removed_text) is never
              evidence, never stored, and shown as "[removed]".
  decay       a case signed off more than 18 months before the build (or
              its as_of) counts 0.5. Thresholds are on weighted counts.
  thresholds  the link's own cases with the trigger >= 5; with the
              companion >= 3; >= 2 different signers among the cases with
              the companion; Wilson 95% lower bound of the rate >= 0.40.
  stored      (review-4b H1) only what can matter: pairs are counted only
              for a trigger whose context reaches the minimum cases, and a
              link is kept only near the bar (NEAR: its rate already at the
              Wilson minimum with at least min_companion_cases - 1 cases with
              the companion, or as much negative evidence), at most ROW_CAP
              links (passing and chosen first). The facts keep the totals.
  back-off    make + model + body, then make + body, then body + impact
              end, then all cars: the most specific level whose context
              has the minimum weighted cases with the trigger
              (choose_level). A row is "chosen" when the back-off would use
              it for at least one counted case's car; the preview lists and
              counts only those (a link once, not at up to 4 levels).
  fair test   build() can run "as of" a date and "without these cases"
              (exclude_ids). Its fingerprint hashes the builder's VERSION,
              the thresholds and every counted case's evidence and weight
              -- not the request -- so equal evidence gives an equal
              fingerprint, and a rebuild after a delete equals an earlier
              build without that case.
  privacy     rows hold keys, slugs and counts only: no case id, plate,
              VIN, name, note, photo or price; signers as a count. When a
              case leaves (delete, reopen, the retention clean-up) or 3C
              removes a text for privacy, the change writes the DIRTY mark
              in its own transaction (mark_dirty); after its commit
              after_change() purges at once every row whose Other name or
              fitting wording no observation holds any more (purge: a small
              query, not a rebuild) and asks the one worker for a rebuild.
              A lost task, a restart or a failure still leaves the mark: the
              next sweep (also at start-up) purges and rebuilds.

Writing (review-4b H1): build() only reads, streaming the observations;
write() inserts the new build under its own build_id in short batches
(BATCH rows a transaction), purges it, then switches the pointer
(app_settings BUILD_KEY, the build's facts) in one tiny transaction, then
deletes older builds in batches. Readers read the current build only, so
the old one stays readable until the switch and no write holds SQLite's
lock for long. One rebuild at a time (_LOCK, across the build AND the
write; only the api process writes the table, uvicorn runs one process).
"""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import math
import re
import secrets
import threading
import time
import traceback
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import bindparam, func, insert, or_, select, text
from sqlalchemy.orm import Session

from app.config import HIT_LEVELS, case_ids, settings
from app.parts.history import family_and_side, is_learned
from app.reports.models import AppSetting, LearnedLink, PartObservation, PastAnnexLine, PastLabourLine, Report, iso_utc
from app.reports.taxonomy import OTHER_PART

logger = logging.getLogger(__name__)

# Bump when a rule above changes: the next sweep rebuilds at once.
VERSION = 2
# app_settings: the current build's facts -- and the pointer (its build_id).
BUILD_KEY = "learned_links_build"
# app_settings: a change since the last build (a case left, a text removed
# for privacy), written in the change's own transaction.
DIRTY_KEY = "learned_links_dirty"
# app_settings: the lasting practice list (numbers only), only added to.
PRACTICE_KEY = "learned_links_practice_refs"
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
# Rows a write transaction inserts or deletes at most (each well under a
# second: a live save waits behind one batch, never the whole table).
BATCH = 1000
# Seconds the rebuild rests after each write transaction: a save waiting
# for SQLite's write lock (its busy handler polls every 25 ms at first)
# gets it before the next batch, rather than waiting behind several.
PAUSE = 0.03
# Link rows a build keeps at most (passing and chosen first, then by Wilson
# bound): the preview lists 200 at most.
ROW_CAP = 20000
# Trigger keys whose pairs are counted in one pass over a context's cases:
# the pairs held at once stay bounded by the vocabulary, not by the cases.
TRIGGERS_PER_PASS = 100
# Observation rows read at a time.
READ_CHUNK = 2000
_RANK = {level: n for n, level in enumerate(HIT_LEVELS)}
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


# ---------------------------------------------------------------- settings rows


def _get(db: Session, key: str) -> str | None:
    row = db.get(AppSetting, key)
    return row.value if row is not None else None


def _put(db: Session, key: str, value: str) -> None:
    """One app_settings row written in the caller's transaction, as an
    upsert: two changes at once never collide on the key."""
    if db.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        stmt = sqlite_insert(AppSetting).values(key=key, value=value)
        db.execute(stmt.on_conflict_do_update(index_elements=[AppSetting.key],
                                              set_={"value": value, "updated_at": _utc_now()}))
        return
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value


# ---------------------------------------------------------------- inputs


def configured_exclusions() -> frozenset[str]:
    """settings.learned_links_exclude's case ids."""
    return frozenset(case_ids(settings.learned_links_exclude))


_CL_ANY = re.compile(r"\bCL\W{0,3}(\d+)", re.I)


def ref_key(value) -> str:
    """A reference as the practice list compares it: the number of a CL
    reference however typed ("CL 10001", "CL10001", "cl/10001", "CL-10001
    (re-entry)") or a bare number ("10001", " 10 001 "); "" for anything
    else -- the list only ever holds numbers, never a file name's other
    words (a plate)."""
    raw = str(value or "")
    m = _CL_ANY.search(raw)
    digits = m.group(1) if m else re.sub(r"[\s./-]+", "", raw)
    return (digits.lstrip("0") or "0") if digits.isdigit() else ""


def imported_refs(db: Session) -> set[str]:
    """The numbers of the imported reports' CL references now (Annex A and
    labour lines; a case's own learned lines are not imports)."""
    out: set[str] = set()
    for model in (PastAnnexLine, PastLabourLine):
        for case_ref, source in db.query(model.case_ref, model.source_file).distinct():
            if is_learned(case_ref):
                continue
            out.update(ref_key(t) for t in (case_ref, source) if t)
    out.discard("")
    return out


def stored_practice_refs(db: Session) -> set[str]:
    try:
        value = json.loads(_get(db, PRACTICE_KEY) or "[]")
    except ValueError:
        return set()
    return {str(v) for v in value if ref_key(v)} if isinstance(value, list) else set()


def practice_refs(db: Session) -> set[str]:
    """The lasting list and the imports now (reads only)."""
    return stored_practice_refs(db) | imported_refs(db)


def remember_practice_refs(db: Session, *, commit: bool = True) -> set[str]:
    """Adds the imports now to the lasting list (never removes one), CL
    numbers only, whatever the switch; returns the list. commit: in its own
    short transaction; False: in the caller's (DELETE /parts-history/{ref}
    writes it with the delete)."""
    have = stored_practice_refs(db)
    refs = have | imported_refs(db)
    if refs != have:
        try:
            _put(db, PRACTICE_KEY, json.dumps(sorted(refs, key=lambda r: (len(r), r))))
            if commit:
                db.commit()
        except Exception:
            if commit:
                db.rollback()
            raise
    return refs


def record_practice_refs() -> set[str]:
    """The cleanup sweep's (and so the start-up pass's) first 4B step,
    whatever the switch: the imports' CL numbers added to the lasting list,
    so a practice report deleted while learning is off is still known when
    it is turned on (review-4b R1). Own session."""
    from app.reports.db import SessionLocal

    db = SessionLocal()
    try:
        return remember_practice_refs(db)
    finally:
        db.close()


def practice_case_ids(db: Session, refs: set[str] | None = None) -> set[str]:
    """The signed-off cases with observations whose Our Ref is on the
    practice list (ref_key both sides). Only ids; nothing of the reports is
    kept or shown."""
    refs = practice_refs(db) if refs is None else refs
    if not refs:
        return set()
    observed = select(PartObservation.report_id).distinct()
    query = db.query(Report.id, func.json_extract(Report.data, "$.report_id")).filter(
        Report.status == SIGNED_OFF, Report.id.in_(observed))
    return {report_id for report_id, value in query if ref_key(value) in refs}


def _seed_keys(db: Session) -> set[str]:
    from app.parts.components import seed_keys

    return seed_keys(db)


def _removed_prints(db: Session) -> set[str]:
    from app.parts.component_queue import removed_prints

    return removed_prints(db)


def is_removed(text_: str, prints) -> bool:
    """A text 3C removed for privacy (component_queue.is_removed_text)."""
    if not prints:
        return False
    from app.parts.component_queue import is_removed_text

    return is_removed_text(text_, prints)


def part_key(part: str | None, family: str | None, other_name: str | None, component_key: str | None,
             seeds=frozenset(), prints=frozenset()) -> str | None:
    """How a row's part is counted: its canonical family ("Rear Bumper",
    both sides together); a named Other by its library key
    ("component:<key>") or its scrubbed name ("other:<name>"). None: no
    evidence (an unnamed Other, a name removed for privacy, a seeded
    component)."""
    if part == OTHER_PART:
        if component_key:
            return None if component_key in seeds else f"component:{component_key}"
        name = (other_name or "").strip()
        return f"other:{name}" if name and name != REMOVED and not is_removed(name, prints) else None
    if not part:
        return None
    return family or family_and_side(part)[0]


def fitting_key(fitting, prints=frozenset()) -> str | None:
    wording = str(fitting.get("wording") or "").strip() if isinstance(fitting, dict) else ""
    return f"fitting:{wording}" if wording and wording != REMOVED and not is_removed(wording, prints) else None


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


def _case_of(rows: list, seeds, weight: float, prints=frozenset()) -> _Case:
    first = rows[0]
    case = _Case(report_id=first.report_id, signed_off_at=_naive(first.signed_off_at), signer=first.signed_by or None,
                 make=first.make or None, model_key=first.model_key or None, body_type=first.body_type or None,
                 impact_end=first.impact_end or None, weight=weight)
    for row in rows:
        key = part_key(row.part, row.family, row.other_name, row.component_key, seeds, prints)
        if key is None:
            continue
        if row.outcome == "kept" or (row.outcome == "added" and not row.prompted):
            case.present[key] = max(case.present.get(key, -1), _RANK.get(row.hit, -1))
            found = {k for k in (fitting_key(f, prints) for f in row.fittings or []) if k}
            if found:
                case.fittings.setdefault(key, set()).update(found)
        elif row.outcome == "added":
            case.prompted.add(key)
        elif row.outcome == "dismissed" and row.how == LINK_HOW:
            case.dismissed.add(key)
    # A family on the list is on the list: its other side added from a
    # suggestion makes it neither prompted nor dismissed.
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


def near_bar(k_weight: float, n_weight: float, dismissed_weight: float, th: Thresholds) -> bool:
    """A link worth storing: its rate already at the Wilson minimum with at
    least min_companion_cases - 1 cases with the companion (more cases at
    that rate would pass), or that much negative evidence."""
    near = max(1.0, th.min_companion_cases - 1)
    if k_weight >= near and n_weight > 0 and k_weight / n_weight >= th.min_wilson:
        return True
    return dismissed_weight >= near


def _sort_key(r: dict) -> tuple:
    return (LEVELS.index(r["level"]), r["make"] or "", r["model_key"] or "", r["body_type"] or "",
            r["impact_end"] or "", r["trigger"], HITS.index(r["hit"]), r["kind"] != TRIGGER, r["kind"], r["companion"])


def _keep_order(r: dict) -> tuple:
    """Which links the cap keeps: passing and chosen first, then the higher
    Wilson bound and weight; the row's place breaks ties (one order, so the
    same evidence keeps the same links)."""
    return (not r["passes"], not r["chosen"], -r["wilson_low"], -r["companion_weight"], _sort_key(r))


def _trim(links: list[dict]) -> int:
    """The links over ROW_CAP dropped (by _keep_order); how many."""
    over = len(links) - ROW_CAP
    if over <= 0:
        return 0
    links.sort(key=_keep_order)
    del links[ROW_CAP:]
    return over


def _count(cases: list[_Case], th: Thresholds, totals: dict | None = None) -> list[dict]:
    """The rows of a build. Pass 1 counts every trigger at every level,
    context and band (weights only) and keeps those with the minimum cases;
    the back-off marks, per case, the level a car like it would use (chosen).
    Pass 2 counts pairs only for the kept triggers, one context and at most
    TRIGGERS_PER_PASS trigger keys at a time -- so the pairs held at once are
    bounded by the vocabulary, not by the number of cases -- and keeps the
    links near the bar (near_bar), at most ROW_CAP (trimmed as it goes, so
    the links held at once stay under 1.25 x ROW_CAP)."""
    totals = {} if totals is None else totals
    trig: dict[tuple, list] = {}
    ctxs_of: list[list] = []
    for case in cases:
        ctxs = _contexts(case.make, case.model_key, case.body_type, case.impact_end)
        ctxs_of.append(ctxs)
        for level, ctx in ctxs:
            for trigger, rank in case.present.items():
                for band in _bands(rank):
                    t = trig.get((level, ctx, trigger, band))
                    if t is None:
                        trig[(level, ctx, trigger, band)] = [1, case.weight, case.signed_off_at]
                    else:
                        t[0] += 1
                        t[1] += case.weight
                        if case.signed_off_at > t[2]:
                            t[2] = case.signed_off_at
    totals["trigger_contexts"] = len(trig)
    trig = {k: t for k, t in trig.items() if t[1] >= th.min_trigger_cases}
    totals["trigger_contexts_kept"] = len(trig)

    chosen: set[tuple] = set()
    groups: dict[tuple, list[int]] = {}
    for i, case in enumerate(cases):
        in_group: set[tuple] = set()
        for trigger, rank in case.present.items():
            for band in _bands(rank):
                first = True
                for level, ctx in ctxs_of[i]:
                    k = (level, ctx, trigger, band)
                    if k in trig:
                        if first:
                            chosen.add(k)
                            first = False
                        in_group.add((level, ctx))
        for g in in_group:
            groups.setdefault(g, []).append(i)
    keys_of: dict[tuple, list] = {}
    for level, ctx, trigger, band in trig:
        keys_of.setdefault((level, ctx), []).append((trigger, band))

    signer_bit: dict[str, int] = {}
    rows: list[dict] = []
    links: list[dict] = []
    pairs_seen = below = over = 0
    for (level, ctx), members in groups.items():
        make, model_key, body_type, impact_end = ctx
        wanted = sorted(keys_of.get((level, ctx), []))
        for trigger, band in wanted:
            t = trig[(level, ctx, trigger, band)]
            rows.append({"level": level, "make": make, "model_key": model_key, "body_type": body_type,
                         "impact_end": impact_end, "trigger": trigger, "hit": band, "companion": "", "kind": TRIGGER,
                         "context_cases": t[0], "context_weight": t[1], "trigger_cases": t[0], "trigger_weight": t[1],
                         "companion_cases": 0, "companion_weight": 0.0, "prompted_cases": 0, "dismissed_cases": 0,
                         "dismissed_weight": 0.0, "signers": 0, "rate": 0.0, "wilson_low": 0.0, "passes": False,
                         "chosen": (level, ctx, trigger, band) in chosen, "why_not": None, "last_seen": t[2]})
        for start in range(0, len(wanted), TRIGGERS_PER_PASS):
            part_keys = set(wanted[start:start + TRIGGERS_PER_PASS])
            # (trigger, band, companion, kind) -> [present cases, weight, last
            # seen, signer bits, prompted cases, weight, dismissed cases, weight]
            pairs: dict[tuple, list] = {}
            for i in members:
                case = cases[i]
                bit = (1 << signer_bit.setdefault(case.signer, len(signer_bit))) if case.signer else 0
                for trigger, rank in case.present.items():
                    for band in _bands(rank):
                        if (trigger, band) not in part_keys:
                            continue
                        for other in case.present:
                            if other != trigger:
                                rec = pairs.get((trigger, band, other, PART))
                                if rec is None:
                                    pairs[(trigger, band, other, PART)] = [1, case.weight, case.signed_off_at, bit,
                                                                          0, 0.0, 0, 0.0]
                                else:
                                    rec[0] += 1
                                    rec[1] += case.weight
                                    rec[3] |= bit
                                    if rec[2] is None or case.signed_off_at > rec[2]:
                                        rec[2] = case.signed_off_at
                        for other in case.prompted:
                            rec = pairs.setdefault((trigger, band, other, PART), [0, 0.0, None, 0, 0, 0.0, 0, 0.0])
                            rec[4] += 1
                            rec[5] += case.weight
                        for other in case.dismissed:
                            rec = pairs.setdefault((trigger, band, other, PART), [0, 0.0, None, 0, 0, 0.0, 0, 0.0])
                            rec[6] += 1
                            rec[7] += case.weight
                        for fit in case.fittings.get(trigger, ()):
                            rec = pairs.get((trigger, band, fit, FITTING))
                            if rec is None:
                                pairs[(trigger, band, fit, FITTING)] = [1, case.weight, case.signed_off_at, bit,
                                                                       0, 0.0, 0, 0.0]
                            else:
                                rec[0] += 1
                                rec[1] += case.weight
                                rec[3] |= bit
                                if rec[2] is None or case.signed_off_at > rec[2]:
                                    rec[2] = case.signed_off_at
            pairs_seen += len(pairs)
            for (trigger, band, companion, kind), rec in pairs.items():
                t = trig[(level, ctx, trigger, band)]
                n_cases, n_weight = t[0] - rec[4], t[1] - rec[5]
                if not near_bar(rec[1], n_weight, rec[7], th):
                    below += 1
                    continue
                low = wilson_lower(rec[1], n_weight)
                signers = bin(rec[3]).count("1")
                reasons = why_not(kind, n_weight, rec[1], signers, low, th)
                links.append({"level": level, "make": make, "model_key": model_key, "body_type": body_type,
                              "impact_end": impact_end, "trigger": trigger, "hit": band, "companion": companion,
                              "kind": kind, "context_cases": t[0], "context_weight": t[1], "trigger_cases": n_cases,
                              "trigger_weight": n_weight, "companion_cases": rec[0], "companion_weight": rec[1],
                              "prompted_cases": rec[4], "dismissed_cases": rec[6], "dismissed_weight": rec[7],
                              "signers": signers, "rate": (rec[1] / n_weight) if n_weight > 0 else 0.0,
                              "wilson_low": low, "passes": not reasons, "chosen": (level, ctx, trigger, band) in chosen,
                              "why_not": reasons or None, "last_seen": rec[2]})
            del pairs
            if len(links) > ROW_CAP + ROW_CAP // 4:
                over += _trim(links)
    totals["pairs"] = pairs_seen
    totals["links_below_bar"] = below
    totals["links_over_cap"] = over + _trim(links)
    rows.extend(links)
    rows.sort(key=_sort_key)
    return rows


# ---------------------------------------------------------------- the build


@dataclass
class Build:
    """One build: its rows (ready for LearnedLink(**row) with build_id,
    fingerprint and built_at), its fingerprint and date, and what it
    counted."""
    rows: list
    fingerprint: str
    built_at: datetime
    as_of: datetime | None
    thresholds: Thresholds
    cases: dict
    totals: dict = field(default_factory=dict)
    # The dirty mark this build covers (read before the observations).
    dirty: str | None = None

    def passing(self) -> int:
        """Links passing at a level the back-off uses (chosen)."""
        return sum(1 for r in self.rows if r["passes"] and r["chosen"])

    def meta(self) -> dict:
        """The build's facts, as app_settings keeps them: counts only."""
        return {
            "version": VERSION,
            "built_at": iso_utc(self.built_at),
            "fingerprint": self.fingerprint,
            "as_of": iso_utc(self.as_of) if self.as_of else None,
            "thresholds": asdict(self.thresholds),
            "cases": self.cases,
            "totals": self.totals,
            "triggers": sum(1 for r in self.rows if r["kind"] == TRIGGER),
            "links": sum(1 for r in self.rows if r["kind"] != TRIGGER),
            "passing": self.passing(),
            "dirty": self.dirty,
        }


def fingerprint_of(cases: list[_Case], th: Thresholds) -> str:
    """16 hex of the sha256 of the builder's VERSION, the thresholds and
    each counted case's evidence and weight, written one way (one case at a
    time: no big string)."""
    h = hashlib.sha256()
    h.update(json.dumps({"v": VERSION, "thresholds": asdict(th)}, sort_keys=True, separators=(",", ":")).encode())
    for case in sorted(cases, key=lambda c: c.report_id):
        h.update(json.dumps(case.evidence(), separators=(",", ":"), ensure_ascii=True).encode())
        h.update(b"\n")
    return h.hexdigest()[:16]


_COLUMNS = (
    PartObservation.report_id, PartObservation.signed_off_at, PartObservation.signed_by, PartObservation.make,
    PartObservation.model_key, PartObservation.body_type, PartObservation.impact_end,
    PartObservation.vehicle_confirmed, PartObservation.impact_confirmed, PartObservation.part,
    PartObservation.family, PartObservation.other_name, PartObservation.component_key, PartObservation.hit,
    PartObservation.outcome, PartObservation.prompted, PartObservation.how, PartObservation.fittings,
)


def _cases_streamed(db: Session):
    """Each signed-off case's observation rows, one case at a time (read
    READ_CHUNK rows at a time, by report id)."""
    signed = select(Report.id).where(Report.status == SIGNED_OFF)
    rows: list = []
    query = (db.query(*_COLUMNS).filter(PartObservation.report_id.in_(signed))
             .order_by(PartObservation.report_id, PartObservation.id).yield_per(READ_CHUNK))
    for row in query:
        if rows and row.report_id != rows[0].report_id:
            yield rows
            rows = []
        rows.append(row)
    if rows:
        yield rows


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
    dirty = _get(db, DIRTY_KEY)
    practice = practice_case_ids(db) | configured_exclusions()
    seeds = _seed_keys(db)
    prints = frozenset(_removed_prints(db))
    left_out: Counter = Counter()
    signed_off = 0
    cases: list[_Case] = []
    for rows in _cases_streamed(db):
        signed_off += 1
        report_id = rows[0].report_id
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
            cases.append(_case_of(rows, seeds, weight, prints))
    summary = {
        "signed_off": signed_off,
        "counted": len(cases),
        "decayed": sum(1 for c in cases if c.weight < 1.0),
        "left_out": {k: left_out.get(k, 0) for k in ("not_confirmed", "practice", "asked", "after_as_of")},
    }
    totals: dict = {}
    rows = _count(cases, thresholds, totals)
    return Build(rows=rows, fingerprint=fingerprint_of(cases, thresholds), built_at=built_at, as_of=as_of,
                 thresholds=thresholds, cases=summary, totals=totals, dirty=dirty)


def choose_level(rows, *, make: str | None, model_key: str | None, body_type: str | None,
                 impact_end: str | None, trigger: str, hit: str = "any",
                 thresholds: Thresholds = DEFAULTS) -> str | None:
    """The back-off: for a case of this context (fields as the
    observations keep them), the most specific level whose context has at
    least the minimum weighted cases with the trigger at this hit band;
    None when no level has (a build keeps only the triggers with the
    minimum). rows: a build's rows, or the table's (table_rows)."""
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
    return None


def last_build(db: Session) -> dict | None:
    value = _get(db, BUILD_KEY)
    if not value:
        return None
    try:
        meta = json.loads(value)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


def _current_id(db: Session) -> str | None:
    meta = last_build(db)
    return str(meta.get("build_id")) if meta and meta.get("build_id") else None


def table_rows(db: Session) -> list[dict]:
    """The current build's rows, as build() gives them (no id, no
    build_id)."""
    current = _current_id(db)
    if current is None:
        return []
    names = [c.key for c in LearnedLink.__table__.columns if c.key not in ("id", "build_id")]
    return [{n: getattr(r, n) for n in names}
            for r in db.query(LearnedLink).filter(LearnedLink.build_id == current).order_by(LearnedLink.id)]


# ---------------------------------------------------------------- writing


def _save_meta(db: Session, meta: dict) -> None:
    _put(db, BUILD_KEY, json.dumps(meta, sort_keys=True))


def _delete_batches(db: Session, *where) -> int:
    """Deletes the rows matching, BATCH at a time, each its own short
    transaction. Returns how many."""
    removed = 0
    while True:
        ids = [i for (i,) in db.query(LearnedLink.id).filter(*where).limit(BATCH)]
        if not ids:
            db.rollback()
            return removed
        db.query(LearnedLink).filter(LearnedLink.id.in_(ids)).delete(synchronize_session=False)
        db.commit()
        removed += len(ids)
        time.sleep(PAUSE)


def write(db: Session, result: Build) -> dict:
    """Writes this build under a new build_id in short batches, purges it,
    switches the pointer (the build's facts) in one tiny transaction, then
    deletes the older builds in batches. Until the switch the old build is
    the current one; on any error before it, the new rows go again and the
    error is raised -- the old build stays as it was."""
    build_id = secrets.token_hex(8)
    meta = {**result.meta(), "build_id": build_id}
    stamp = {"build_id": build_id, "fingerprint": result.fingerprint, "built_at": result.built_at}
    db.rollback()  # the build's reads end here
    try:
        for start in range(0, len(result.rows), BATCH):
            db.execute(insert(LearnedLink), [{**r, **stamp} for r in result.rows[start:start + BATCH]])
            db.commit()
            time.sleep(PAUSE)
        # A case that left, or a text removed, while this build read: out of
        # its rows before they become current.
        purge(db)
        _save_meta(db, meta)
        db.commit()
    except Exception:
        db.rollback()
        try:
            _delete_batches(db, LearnedLink.build_id == build_id)
        except Exception as exc:
            db.rollback()
            log_failure(exc)
        raise
    try:
        _delete_batches(db, LearnedLink.build_id != build_id)
    except Exception as exc:
        # Left for the next build to delete (purged like every build).
        db.rollback()
        log_failure(exc)
    return meta


def rebuild(db: Session, *, as_of: datetime | None = None, exclude_ids=(), thresholds: Thresholds = DEFAULTS,
            now: datetime | None = None) -> dict:
    """The practice list remembered, build() then write(), under _LOCK (one
    rebuild at a time). Returns the build's facts."""
    with _LOCK:
        return _rebuild(db, as_of=as_of, exclude_ids=exclude_ids, thresholds=thresholds, now=now)


def _rebuild(db: Session, **kw) -> dict:
    remember_practice_refs(db)
    return write(db, build(db, **kw))


def clear(db: Session) -> bool:
    """The switch off: the pointer, then every row, emptied in short
    transactions (the dirty mark too: nothing is due). True when there was
    anything; nothing is written otherwise."""
    had_meta = _get(db, BUILD_KEY) is not None or _get(db, DIRTY_KEY) is not None
    if not had_meta and db.query(LearnedLink.id).first() is None:
        db.rollback()
        return False
    try:
        db.query(AppSetting).filter(AppSetting.key.in_((BUILD_KEY, DIRTY_KEY))).delete(synchronize_session=False)
        db.commit()
    except Exception:
        db.rollback()
        raise
    _delete_batches(db)
    return True


# ---------------------------------------------------------------- the purge


def _live_texts(db: Session, keys: set[str]) -> tuple[set[str], set[str]]:
    """Of the Other names and fitting wordings in these keys, the ones the
    observations still hold (SQLite's json_each for the fittings: no row
    is loaded into Python)."""
    want_names = sorted({k[len("other:"):] for k in keys if k.startswith("other:")})
    want_wordings = sorted({k[len("fitting:"):] for k in keys if k.startswith("fitting:")})
    names: set[str] = set()
    for start in range(0, len(want_names), 500):
        names |= {n for (n,) in db.query(PartObservation.other_name).filter(
            PartObservation.other_name.in_(want_names[start:start + 500])).distinct()}
    wordings: set[str] = set()
    query = text("SELECT DISTINCT json_extract(j.value, '$.wording') FROM part_observations AS o, "
                 "json_each(o.fittings) AS j WHERE json_extract(j.value, '$.wording') IN :w"
                 ).bindparams(bindparam("w", expanding=True))
    for start in range(0, len(want_wordings), 500):
        wordings |= {str(w) for (w,) in db.execute(query, {"w": want_wordings[start:start + 500]}) if w}
    return names, wordings


def purge(db: Session | None = None) -> int:
    """At once, in every build: the rows whose Other name or fitting
    wording no observation holds any more (a case deleted or reopened, a
    text 3C removed for privacy) or that 3C's removed prints match. A small
    query and short delete batches, not a rebuild. Returns the rows
    deleted."""
    if db is None:
        from app.reports.db import SessionLocal

        db = SessionLocal()
        try:
            return purge(db)
        finally:
            db.close()
    texty = or_(LearnedLink.companion.like("other:%"), LearnedLink.companion.like("fitting:%"))
    keys = {k for (k,) in db.query(LearnedLink.companion).filter(texty).distinct()}
    keys |= {k for (k,) in db.query(LearnedLink.trigger).filter(LearnedLink.trigger.like("other:%")).distinct()}
    if not keys:
        db.rollback()
        return 0
    names, wordings = _live_texts(db, keys)
    prints = _removed_prints(db)
    dead = sorted(k for k in keys if not _alive(k, names, wordings, prints))
    db.rollback()
    removed = 0
    for start in range(0, len(dead), 200):
        chunk = dead[start:start + 200]
        removed += _delete_batches(db, or_(LearnedLink.companion.in_(chunk), LearnedLink.trigger.in_(chunk)))
    return removed


def _alive(key: str, names: set[str], wordings: set[str], prints) -> bool:
    if key.startswith("other:"):
        text_ = key[len("other:"):]
        return text_ in names and not is_removed(text_, prints)
    if key.startswith("fitting:"):
        text_ = key[len("fitting:"):]
        return text_ in wordings and not is_removed(text_, prints)
    return True


# ---------------------------------------------------------------- the dirty mark


def has_observations(db: Session, report_id: str) -> bool:
    """Whether the case has part observations: only then can the table
    hold anything of it (it is built from them alone)."""
    return db.query(PartObservation.id).filter(PartObservation.report_id == report_id).first() is not None


def mark_dirty(db: Session) -> None:
    """In the CALLER's transaction (a delete, a reopen, the retention
    clean-up, a 3C removal, the observations sweep): a change the table must
    follow. Durable: a lost background task, a restart or a failure still
    leaves it, and the next sweep purges and rebuilds (_due). The switch
    off: nothing (the table is empty then)."""
    if settings.learned_links_rebuild != "on":
        return
    _put(db, DIRTY_KEY, f"{iso_utc(_utc_now())}#{secrets.token_hex(4)}")


def mark_dirty_if_counted(db: Session, report_id: str) -> bool:
    """mark_dirty when the case has observations (read before they go)."""
    if settings.learned_links_rebuild != "on" or not has_observations(db, report_id):
        return False
    mark_dirty(db)
    return True


def _due(last: dict | None, now: datetime, dirty: str | None = None) -> bool:
    """No build yet, another VERSION or thresholds, an "as of" build (a
    fair test written by hand), a change since it (the dirty mark), or the
    last one a day old (RUN_EVERY)."""
    if not last or last.get("version") != VERSION or last.get("thresholds") != asdict(DEFAULTS) or last.get("as_of"):
        return True
    if dirty is not None and dirty != last.get("dirty"):
        return True
    try:
        at = _naive(datetime.fromisoformat(str(last.get("built_at"))))
    except ValueError:
        return True
    return now - at >= RUN_EVERY


def run_due(now: datetime | None = None, *, force: bool = False) -> dict | None:
    """The cleanup sweep's step (intake/cleanup.py; its first pass runs at
    start-up) and the worker's: with the switch on, purges (cheap), then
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
        try:
            purge(db)
        except Exception as exc:
            db.rollback()
            log_failure(exc)
        with _LOCK:
            # Asked again under the lock: a rebuild that just ran (the
            # sweep's or the worker's) may have covered this one -- read
            # afresh (no snapshot from before the wait).
            db.rollback()
            if not force and not _due(last_build(db), now, _get(db, DIRTY_KEY)):
                db.rollback()
                return None
            meta = _rebuild(db, now=now)
    finally:
        db.close()
    c, t = meta["cases"], meta.get("totals") or {}
    logger.info("Learned links (shadow): %d link(s) kept (%d below the bar, %d over the cap), %d passing, from %d "
                "of %d signed-off case(s) (left out: %d unconfirmed, %d practice); fingerprint %s",
                meta["links"], t.get("links_below_bar", 0), t.get("links_over_cap", 0), meta["passing"], c["counted"],
                c["signed_off"], c["left_out"]["not_confirmed"], c["left_out"]["practice"], meta["fingerprint"])
    return meta


# ---------------------------------------------------------------- the worker

_WORKER_GUARD = threading.Lock()
_WORKER: threading.Thread | None = None
_KICK = threading.Event()


def request_rebuild() -> None:
    """Asks the ONE worker thread for a rebuild: it starts one when none
    runs; one running takes the request in its next round. N requests while
    a build runs make one more build, not N."""
    global _WORKER
    with _WORKER_GUARD:
        _KICK.set()
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_work, name="learned-links", daemon=True)
        _WORKER.start()


def _work() -> None:
    global _WORKER
    while True:
        _KICK.clear()
        try:
            run_due()
        except Exception as exc:
            # The dirty mark stays: the next sweep tries again.
            log_failure(exc)
        with _WORKER_GUARD:
            if not _KICK.is_set():
                _WORKER = None
                return


def wait_idle(timeout: float = 60.0) -> bool:
    """For tests and scripts: waits until the worker has no round left."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with _WORKER_GUARD:
            worker = _WORKER
        if worker is None:
            return True
        worker.join(max(0.0, min(1.0, end - time.monotonic())))
    return False


def after_change() -> None:
    """After a delete, a reopen or a 3C "remove for privacy" commits (its
    dirty mark written in the same transaction): the names it took away
    leave the table at once (purge), and the one worker rebuilds the counts
    (request_rebuild). The switch off: the table emptied. A background task:
    never raises, logs a failure's kind only; the mark stays for the next
    sweep."""
    from app.reports.db import SessionLocal

    db = SessionLocal()
    try:
        if settings.learned_links_rebuild != "on":
            clear(db)
            return
        purge(db)
    except Exception as exc:
        db.rollback()
        log_failure(exc)
    finally:
        db.close()
    if settings.learned_links_rebuild == "on":
        request_rebuild()


def log_failure(exc: BaseException) -> None:
    """A failed step, by its kind and where only: a database error's
    message can carry the statement's values."""
    logger.error("Learned links: the rebuild failed (%s)\n%s", type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)).rstrip())


# ---------------------------------------------------------------- preview


def _component_names(db: Session, keys: set[str]) -> dict[str, str]:
    from app.reports.models import Component

    if not keys:
        return {}
    out = {}
    for key, name, removed_at in db.query(Component.key, Component.name, Component.removed_at).filter(
            Component.key.in_(sorted(keys))):
        out[key] = REMOVED if removed_at is not None or not name or name == REMOVED else name
    return out


def label(key: str, names: set[str], wordings: set[str], components: dict[str, str], prints=frozenset()) -> str:
    """How the preview names a key; a text no current observation holds
    (a case gone, a name removed for privacy) or that 3C's removed prints
    match is "[removed]"."""
    if key.startswith("other:"):
        name = key[len("other:"):]
        return f"{OTHER_PART}: {name if name in names and not is_removed(name, prints) else REMOVED}"
    if key.startswith("component:"):
        return f"{OTHER_PART}: {components.get(key[len('component:'):], REMOVED)}"
    if key.startswith("fitting:"):
        wording = key[len("fitting:"):]
        return wording if wording in wordings and not is_removed(wording, prints) else REMOVED
    return key


def state_of(meta: dict | None, passing: int | None = None) -> str:
    """not_built | not_enough_cases | none_pass | ready. passing: the
    passing links less those switched off (step 4C); None: the build's."""
    if not meta:
        return "not_built"
    needed = (meta.get("thresholds") or {}).get("min_trigger_cases", DEFAULTS.min_trigger_cases)
    if (meta.get("cases") or {}).get("counted", 0) < needed:
        return "not_enough_cases"
    return "ready" if (meta.get("passing") if passing is None else passing) else "none_pass"


def _switched_off(db: Session) -> set[tuple[str, str]]:
    """Step 4C: the (trigger, companion) pairs an admin or the auto-pause
    switched off (app/parts/link_switches.py)."""
    from app.parts.link_switches import off_pairs_safe

    return off_pairs_safe(db)


def _passing_off(db: Session, current: str | None, off: set[tuple[str, str]]) -> int:
    """How many of the build's passing links (at the level the back-off
    uses, as Build.passing counts them) are switched off."""
    if not current or not off:
        return 0
    return sum(1 for t, c in db.query(LearnedLink.trigger, LearnedLink.companion).filter(
        LearnedLink.build_id == current, LearnedLink.kind != TRIGGER, LearnedLink.passes.is_(True),
        LearnedLink.chosen.is_(True)) if (t, c) in off)


def preview(db: Session, top: int = TOP) -> dict:
    """GET /admin/learned-links: the switch, the current build's facts, its
    state, and its top links at the level the back-off uses (chosen) --
    passing first, then by Wilson bound and weight; links with the
    companion on the list at least once. Labels only: no key a removed text
    could hide in, no case, no name. Step 4C: a link whose pair is switched
    off says so (switched_off) and is not counted as passing ("passing":
    the build's passing links less those; "switched_off": how many)."""
    meta = last_build(db)
    current = _current_id(db)
    off = _switched_off(db)
    rows = []
    if current is not None:
        rows = (db.query(LearnedLink)
                .filter(LearnedLink.build_id == current, LearnedLink.kind != TRIGGER, LearnedLink.chosen.is_(True),
                        LearnedLink.companion_cases > 0)
                .order_by(LearnedLink.passes.desc(), LearnedLink.wilson_low.desc(), LearnedLink.companion_weight.desc(),
                          LearnedLink.trigger_cases.desc(), LearnedLink.id).limit(max(1, min(int(top), 200))).all())
    keys = {k for r in rows for k in (r.trigger, r.companion)}
    names, wordings = _live_texts(db, keys)
    prints = _removed_prints(db) if keys else set()
    components = _component_names(db, {k[len("component:"):] for k in keys if k.startswith("component:")})
    needed = ((meta or {}).get("thresholds") or {}).get("min_trigger_cases", DEFAULTS.min_trigger_cases)
    passing_off = _passing_off(db, current, off) if meta else 0
    passing = max(0, int((meta or {}).get("passing") or 0) - passing_off)
    return {
        "switch": settings.learned_links_rebuild,
        "shadow": True,
        "state": state_of(meta, passing if meta else None),
        "needed_cases": needed,
        "passing": passing,
        "switched_off": passing_off,
        "build": meta,
        "top": [{
            "level": r.level,
            "context": {"make": r.make, "model_key": r.model_key, "body_type": r.body_type, "impact_end": r.impact_end},
            "trigger": label(r.trigger, names, wordings, components, prints),
            "hit": r.hit,
            "companion": label(r.companion, names, wordings, components, prints),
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
            "switched_off": (r.trigger, r.companion) in off,
        } for r in rows],
    }
