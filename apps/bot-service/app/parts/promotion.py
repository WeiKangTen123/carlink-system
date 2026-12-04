"""Step 4D "Promotion candidates" (plans/2026-11-23-report-and-parts/
L-library-cycle.md C.4, D.5, D.6, F "4D"; K-pricing-knowledge.md B.4 (3)).
READ ONLY and no AI call: an owner / admin list of which learned links and
learned components already have the evidence for the next rung of the
promotion ladder, and, for each one, what is still missing.

    P1  approved: in the library (search, printing, 3D, kits); not the AI
    P2  learned suggestions ("seen with Rear Bumper in 7 of 10 cases")
    P3  the link table (a code release)
    P4  the AI's checklists (a code release)

A part climbs one rung at a time, each behind a switch, a gate and the
owner's "on" (C.4). This report only says who has the evidence; it changes
nothing -- no table, no switch, no suggestion, link, detection or Annex A.
It writes nothing at all: it reads the part observations (2B), the
components (3B / 3C) and 4B's current learned-links build.

The bars:

  P2 (agreed)    4B's thresholds, read from 4B (learned_links.DEFAULTS):
                 a link with >= 5 cases with the trigger, >= 3 with the
                 companion, >= 2 different signers, a Wilson 95% lower
                 bound >= 40%, a case older than 18 months counting half --
                 4B's own counts and pass / why-not, never counted again
                 here -- and, before any learned suggestion, about
                 MIN_SIGN_OFFS (30) real sign-offs overall. With 4B's
                 switch (LEARNED_LINKS_REBUILD) off there are no counts:
                 "not built yet", never a failure.
  P3 (proposed)  >= 10 signed-off cases where people added it, unprompted,
                 next to its main part (the component's parent_key); >= 3
                 different signers; in shadow, dismissed less than half the
                 time -- which nothing can measure until learned
                 suggestions run in shadow (step 5A), so the best a
                 component gets today is "waiting".
  P4 (proposed)  main visible parts only (kind panel or part: a lamp or a
                 glass is a "part"); never a fitting, never a hidden part
                 (its main part is one the car map marks hidden); >= 15
                 signed-off cases where people added it, unprompted, AND the
                 AI read a photo of its area (it had a chance and missed
                 it); >= 3 signers; >= 2 makes; at most about 5 new names
                 per release (the first 5, by evidence, are marked).

"Signed-off cases" are 4B's sources, by 4B's own rules and helpers: cases
still signed off whose observations say a person confirmed the car and the
point of impact; never a practice case or one on LEARNED_LINKS_EXCLUDE;
never a seeded component's pick (the C.4 fair-test trap); a case older
than 18 months counts half (so the P3 / P4 bars are on weighted cases,
like P2's). The echo guard: a part added because it was suggested is not
evidence. A component an admin merged into another counts for the one it
was merged into (P3 / P4; 4B's P2 counts keep it apart).

"The AI read a photo of its area" is what the observations can tell: the
case had an AI draft, and an AI read found a part in that area (kept or
taken off), or a zone read of that area ran (found_by "zone:rear"). A case
the AI read without finding anything there is not counted: stricter, never
looser.

Fittings: a fitting ticked from 4A's checklist is stored as a person's
typed line (4B's FLAG), so the echo guard can't tell them apart. A fitting
component is "not counted" for P2 and P3 until the pick is recorded, and
never goes into the AI's lists (P4; C.5).

Privacy: counts, keys and the library's own names only. A component's key
is random ("c-<hex>", never made from its name). No case id, Our Ref,
plate, VIN, person, note, photo or price; signers and makes as counts. A
component removed for privacy is left out; a typed name 4B shows is
labelled by 4B's own rules ("[removed]" when no observation holds it any
more, or 3C removed it).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime

from sqlalchemy import Integer, cast, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.parts import components as C
from app.parts import learned_links as LL
from app.parts import library
from app.parts.history import family_and_side
from app.reports.models import Component, LearnedLink, PartObservation, Report

# "After about 30 real sign-offs" (C.4 P1 -> P2; G "test learning after
# about 30 cases", agreed).
MIN_SIGN_OFFS = 30
# Kinds that may go into the AI's lists (C.4 P4: "panel / part / lamp /
# glass"; the library files a lamp or a glass under "part").
MAIN_KINDS = ("panel", "part")
# The most cases "needs N more" looks ahead.
MAX_NEED = 500
# Rows in each list at most.
TOP_LINKS = 50
TOP_COMPONENTS = 200
SIGNED_OFF = LL.SIGNED_OFF
# The library's areas (library.AREAS) as the observations name them
# (observations.AREAS).
_AREA = {"front": "front", "rear": "rear", "side": "side", "roof": "roof", "under": "underbody",
         "wheels": "wheel", "inside": "cabin"}
# A zone read's name ("zone:rear", "zone:left") -> the observations' area.
_ZONE_AREA = {"front": "front", "rear": "rear", "left": "side", "right": "side"}

# Statuses of a rung, for a link or a component:
QUALIFIES = "qualifies"      # every bar met
WAITING = "waiting"          # every bar that can be counted met; one can't be measured yet
NOT_YET = "not_yet"          # a bar is missing (the "missing" list says which and by how much)
NEVER = "never"              # this rung is not for this kind of part
NOT_COUNTED = "not_counted"  # nothing to count with yet (4B not built, a fitting)
STATUSES = (QUALIFIES, WAITING, NOT_YET, NEVER, NOT_COUNTED)


@dataclass(frozen=True)
class P3Bar:
    """P2 -> P3 (proposed; the owner sets them)."""
    min_cases: float = 10
    min_signers: int = 3
    max_dismiss_rate: float = 0.5


@dataclass(frozen=True)
class P4Bar:
    """P3 -> P4 (proposed; the owner sets them)."""
    min_cases: float = 15
    min_signers: int = 3
    min_makes: int = 2
    per_release: int = 5


@dataclass(frozen=True)
class Bars:
    p2: LL.Thresholds = LL.DEFAULTS
    min_sign_offs: int = MIN_SIGN_OFFS
    p3: P3Bar = P3Bar()
    p4: P4Bar = P4Bar()


BARS = Bars()


# ---------------------------------------------------------------- the maths


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def need(have: float, bar: float) -> int:
    """Full-weight cases (or people) still needed to reach a bar: 0 at or
    over it ("4.5 of 5" needs 1)."""
    return 0 if have >= bar else max(1, math.ceil(bar - have))


def more_cases_with_both(companion_weight: float, trigger_weight: float, th: LL.Thresholds = LL.DEFAULTS,
                         cap: int = MAX_NEED) -> int | None:
    """The fewest more full-weight cases, each with both parts, that make a
    link meet 4B's count bars -- cases with the trigger, cases with the
    companion and the Wilson lower bound -- by 4B's own comparisons
    (learned_links.why_not). 0 when it meets them now; None past `cap`. A
    lower bound: a case with the trigger alone helps the first bar only."""
    for m in range(cap + 1):
        n, k = trigger_weight + m, companion_weight + m
        if n >= th.min_trigger_cases and k >= th.min_companion_cases and LL.wilson_lower(k, n) >= th.min_wilson:
            return m
    return None


def _miss(code: str, n: int | None, text: str) -> dict:
    return {"code": code, "need": n, "text": text}


def _sign_offs_missing(sign_offs: int, bars: Bars) -> list[dict]:
    n = need(sign_offs, bars.min_sign_offs)
    if not n:
        return []
    return [_miss("sign_offs", n, f"needs {plural(n, 'more real sign-off')} overall (about {bars.min_sign_offs} "
                                  "before any learned suggestion)")]


def p2_link(row: dict, *, sign_offs: int, bars: Bars = BARS) -> dict:
    """A learned link (4B's counts: trigger_weight, companion_weight,
    signers, kind, passes) against P2: {status, missing}. 4B's own pass /
    why-not decides; this only says by how much."""
    missing: list[dict] = []
    if row.get("kind") == LL.FITTING:
        missing.append(_miss("fitting_unguarded", None, "a fitting ticked from the checklist isn't recorded apart "
                                                        "from a typed one yet, so a fitting link can't pass"))
    m = more_cases_with_both(float(row.get("companion_weight") or 0), float(row.get("trigger_weight") or 0), bars.p2)
    if m is None:
        missing.append(_miss("cases", None, f"needs more than {MAX_NEED} more signed-off cases with both parts"))
    elif m:
        missing.append(_miss("cases", m, f"needs at least {plural(m, 'more signed-off case')} with both parts"))
    s = need(int(row.get("signers") or 0), bars.p2.min_signers)
    if s:
        missing.append(_miss("signers", s, f"needs {plural(s, 'more person', 'more people')} signing off cases "
                                           "with both"))
    passes = bool(row.get("passes")) and not missing
    if not row.get("passes") and not missing:
        # 4B said no for a reason the counts above don't show: its word wins.
        missing.append(_miss("rules", None, "doesn't meet the learned-link rules yet ("
                                            + ", ".join(str(r) for r in row.get("why_not") or ["not passing"]) + ")"))
    missing += _sign_offs_missing(sign_offs, bars)
    return {"status": QUALIFIES if passes and not missing else NOT_YET, "missing": missing}


def p3_check(weight: float, signers: int, *, kind: str, parent: str | None, bar: P3Bar = BARS.p3) -> dict:
    """A component's P3 evidence -- weighted cases where people added it
    unprompted next to its main part, and their different signers -- against
    the proposed bar: {status, missing, waiting}. The dismiss rate can't be
    measured before learned suggestions run in shadow (5A): at best
    "waiting"."""
    if kind == "fitting":
        return {"status": NOT_COUNTED, "missing": [], "waiting": [_miss(
            "fitting_unguarded", None, "fittings aren't counted yet: one ticked from the checklist isn't recorded "
                                       "apart from a typed one")]}
    missing: list[dict] = []
    if not parent:
        # Nothing to count until it has one: no case or signer numbers.
        missing.append(_miss("no_parent", None, "it has no main part: an admin sets one in the queue (Edit), "
                                                "then its cases next to that part count"))
    else:
        n = need(weight, bar.min_cases)
        if n:
            missing.append(_miss("cases", n, f"needs {plural(n, 'more signed-off case')} where people added it next "
                                             f"to {parent}"))
        s = need(signers, bar.min_signers)
        if s:
            missing.append(_miss("signers", s, f"needs {plural(s, 'more person', 'more people')} signing off those "
                                               "cases"))
    waiting =[_miss("dismiss_rate", None, f"how often people dismiss it when suggested (under "
                                           f"{round(bar.max_dismiss_rate * 100)}%) can only be measured once "
                                           "learned suggestions run in shadow (step 5A)")]
    return {"status": NOT_YET if missing else WAITING, "missing": missing, "waiting": waiting}


def p4_check(weight: float, signers: int, makes: int, *, kind: str, hidden: bool, area: str | None,
             bar: P4Bar = BARS.p4) -> dict:
    """A component's P4 evidence -- weighted cases where people added it
    unprompted and the AI read a photo of its area, their signers and makes
    -- against the proposed bar: {status, missing}."""
    if kind == "fitting":
        return {"status": NEVER, "missing": [_miss("kind", None, "fittings never go into the AI's lists")]}
    if kind not in MAIN_KINDS:
        return {"status": NEVER, "missing": [_miss("kind", None, f"only main visible parts (a panel or a part) go "
                                                                 f"into the AI's lists; this is {kind}")]}
    if hidden:
        return {"status": NEVER, "missing": [_miss("hidden", None, "its main part is hidden (seen only with a "
                                                                   "panel off): hidden parts never go into the AI's "
                                                                   "lists")]}
    missing: list[dict] = []
    if not area:
        missing.append(_miss("area", None, "its area isn't known: an admin gives it a 3D panel or a main part in "
                                           "the queue (Edit)"))
    else:
        n = need(weight, bar.min_cases)
        if n:
            missing.append(_miss("cases", n, f"needs {plural(n, 'more signed-off case')} where people added it and "
                                             "the AI read a photo of its area"))
    s = need(signers, bar.min_signers)
    if s:
        missing.append(_miss("signers", s, f"needs {plural(s, 'more person', 'more people')} signing off those "
                                           "cases"))
    k = need(makes, bar.min_makes)
    if k:
        missing.append(_miss("makes", k, f"needs {plural(k, 'more make')} of car among those cases"))
    return {"status": NOT_YET if missing else QUALIFIES, "missing": missing}


# ---------------------------------------------------------------- the sources


def _excluded(db: Session) -> set[str]:
    """The cases 4B never counts: the practice cases and
    LEARNED_LINKS_EXCLUDE's (reads only)."""
    return LL.practice_case_ids(db) | LL.configured_exclusions()


def sign_offs(db: Session, excluded: set[str] | None = None) -> dict:
    """The real sign-offs, as 4B counts its sources: cases still signed off
    with observations, confirmed by a person (car and point of impact on
    every row), not practice, not excluded. Counts only."""
    excluded = _excluded(db) if excluded is None else excluded
    signed = select(Report.id).where(Report.status == SIGNED_OFF)
    query = (db.query(PartObservation.report_id,
                      func.min(cast(PartObservation.vehicle_confirmed, Integer)),
                      func.min(cast(PartObservation.impact_confirmed, Integer)))
             .filter(PartObservation.report_id.in_(signed)).group_by(PartObservation.report_id))
    total = counted = practice = unconfirmed = 0
    for report_id, vehicle, impact in query:
        total += 1
        if report_id in excluded:
            practice += 1
        elif not (vehicle and impact):
            unconfirmed += 1
        else:
            counted += 1
    return {"signed_off": total, "counted": counted, "left_out": {"not_confirmed": unconfirmed, "practice": practice}}


@dataclass
class _Tally:
    cases: int = 0
    weight: float = 0.0
    signers: set = field(default_factory=set)
    makes: set = field(default_factory=set)

    def add(self, weight: float, signer: str | None, make: str | None) -> None:
        self.cases += 1
        self.weight += weight
        if signer:
            self.signers.add(signer)
        if make:
            self.makes.add(make)

    def out(self, *, makes: bool = False) -> dict:
        d = {"cases": self.cases, "weight": round(self.weight, 2), "signers": len(self.signers)}
        if makes:
            d["makes"] = len(self.makes)
        return d


_COLUMNS = (
    PartObservation.report_id, PartObservation.signed_off_at, PartObservation.signed_by, PartObservation.make,
    PartObservation.vehicle_confirmed, PartObservation.impact_confirmed, PartObservation.ai_drafted,
    PartObservation.part, PartObservation.family, PartObservation.other_name, PartObservation.component_key,
    PartObservation.outcome, PartObservation.prompted, PartObservation.area, PartObservation.found_by,
)


def _cases_with(db: Session, keys: list[str]):
    """Each signed-off case holding one of these component keys: its rows,
    one case at a time."""
    signed = select(Report.id).where(Report.status == SIGNED_OFF)
    holding = select(PartObservation.report_id).where(PartObservation.component_key.in_(keys)).distinct()
    rows: list = []
    query = (db.query(*_COLUMNS)
             .filter(PartObservation.report_id.in_(signed), PartObservation.report_id.in_(holding))
             .order_by(PartObservation.report_id, PartObservation.id).yield_per(LL.READ_CHUNK))
    for row in query:
        if rows and row.report_id != rows[0].report_id:
            yield rows
            rows = []
        rows.append(row)
    if rows:
        yield rows


def areas_read(rows) -> set[str]:
    """The areas the AI read a photo of, as far as the case's rows tell:
    none without an AI draft; else the areas of what its reads found (kept
    or taken off) and of the zone reads named in found_by."""
    if not rows or not all(r.ai_drafted for r in rows):
        return set()
    out = {r.area for r in rows if r.outcome in ("kept", "removed") and r.area}
    for r in rows:
        for read in r.found_by or []:
            if isinstance(read, str) and read.startswith("zone:"):
                name = read[len("zone:"):].split("_")[0]
                if name in _ZONE_AREA:
                    out.add(_ZONE_AREA[name])
    return out


def _parent_label(key: str | None, core: dict) -> tuple[str | None, bool]:
    """(the main part as the observations name its family -- "Tail Lamp",
    both sides together --, hidden) of a core key; (None, False) for none
    or one the core doesn't hold."""
    entry = library.get(key, core) if key else None
    if not entry or "names" not in entry:
        return None, False
    name = next(iter(entry["names"].values()), None) or entry.get("name")
    return (family_and_side(name)[0] if name else None), bool(entry.get("hidden"))


def evidence(db: Session, comps: dict[str, dict], fold: dict[str, str], *, excluded: set[str], now: datetime,
             bars: Bars = BARS) -> dict[str, dict[str, _Tally]]:
    """For each component key: its tallies -- "all" (cases where people
    added it unprompted), "p3" (of those, next to its main part), "p4" (of
    those, the AI read a photo of its area). By 4B's source rules (see the
    module's docstring). fold: a merged component's key -> the key it was
    merged into. comps: key -> {parent, area} (parent as a family label,
    area as the observations name it)."""
    th = bars.p2
    cutoff = LL.months_before(now, th.decay_after_months)
    seeds = LL._seed_keys(db)
    prints = frozenset(LL._removed_prints(db))
    out = {key: {"all": _Tally(), "p3": _Tally(), "p4": _Tally()} for key in comps}
    keys = sorted(set(comps) | set(fold))
    if not keys:
        return out
    for rows in _cases_with(db, keys):
        first = rows[0]
        if first.report_id in excluded or not all(r.vehicle_confirmed and r.impact_confirmed for r in rows):
            continue
        signed_at = LL._naive(first.signed_off_at)
        weight = th.decay_weight if signed_at < cutoff else 1.0
        present: set[str] = set()
        added: set[str] = set()
        for r in rows:
            if not (r.outcome == "kept" or (r.outcome == "added" and not r.prompted)):
                continue
            key = LL.part_key(r.part, r.family, r.other_name, r.component_key, seeds, prints)
            if key is not None:
                present.add(key)
            if r.outcome == "added" and r.component_key and r.component_key not in seeds:
                target = fold.get(r.component_key, r.component_key)
                if target in comps:
                    added.add(target)
        if not added:
            continue
        read = areas_read(rows)
        for key in added:
            tallies, comp = out[key], comps[key]
            tallies["all"].add(weight, first.signed_by, first.make)
            if comp["parent"] and comp["parent"] in present:
                tallies["p3"].add(weight, first.signed_by, first.make)
            if comp["area"] and comp["area"] in read:
                tallies["p4"].add(weight, first.signed_by, first.make)
    return out


# ---------------------------------------------------------------- 4B's links


def learned_state(db: Session) -> dict:
    """4B's build as this report uses it: off (the switch) / not_built /
    built, with its date and fingerprint. Off: its counts are not used,
    whatever is left in the table."""
    if settings.learned_links_rebuild != "on":
        return {"switch": "off", "state": "off", "built_at": None, "fingerprint": None, "counted": None}
    meta = LL.last_build(db)
    if not meta or not meta.get("build_id"):
        return {"switch": "on", "state": "not_built", "built_at": None, "fingerprint": None, "counted": None}
    return {"switch": "on", "state": "built", "built_at": meta.get("built_at"), "fingerprint": meta.get("fingerprint"),
            "counted": (meta.get("cases") or {}).get("counted")}


def _not_built_text(state: dict) -> str:
    if state["state"] == "off":
        return "learned-link counts aren't built yet: LEARNED_LINKS_REBUILD is off on this server"
    return "learned-link counts aren't built yet: they are built at start-up, then once a day"


def p2_links(db: Session, state: dict, *, sign_offs_counted: int, bars: Bars = BARS, top: int = TOP_LINKS) -> list:
    """4B's own preview (labels, "[removed]", the level the back-off uses,
    passing first), each with its P2 status and what is missing."""
    if state["state"] != "built":
        return []
    out = []
    for row in LL.preview(db, top=top)["top"]:
        out.append({**row, **p2_link(row, sign_offs=sign_offs_counted, bars=bars)})
    return out


def component_links(db: Session, state: dict, keys) -> dict[str, dict]:
    """For each component key: its best learned link as the companion (4B's
    current build, at the level the back-off uses; passing first, then the
    Wilson bound), the trigger labelled by 4B's own rules."""
    if state["state"] != "built" or not keys:
        return {}
    build_id = LL.last_build(db)["build_id"]
    by_key = {f"component:{k}": k for k in keys}
    rows = (db.query(LearnedLink)
            .filter(LearnedLink.build_id == build_id, LearnedLink.kind == LL.PART, LearnedLink.chosen.is_(True),
                    LearnedLink.companion_cases > 0, LearnedLink.companion.in_(sorted(by_key)))
            .order_by(LearnedLink.passes.desc(), LearnedLink.wilson_low.desc(), LearnedLink.companion_weight.desc(),
                      LearnedLink.trigger_cases.desc(), LearnedLink.id))
    best: dict[str, LearnedLink] = {}
    for r in rows:
        best.setdefault(by_key[r.companion], r)
    triggers = {r.trigger for r in best.values()}
    names, wordings = LL._live_texts(db, triggers)
    prints = LL._removed_prints(db) if triggers else set()
    comps = LL._component_names(db, {t[len("component:"):] for t in triggers if t.startswith("component:")})
    return {key: {
        "level": r.level,
        "context": {"make": r.make, "model_key": r.model_key, "body_type": r.body_type, "impact_end": r.impact_end},
        "trigger": LL.label(r.trigger, names, wordings, comps, prints),
        "hit": r.hit,
        "trigger_cases": r.trigger_cases,
        "companion_cases": r.companion_cases,
        "trigger_weight": round(r.trigger_weight, 2),
        "companion_weight": round(r.companion_weight, 2),
        "signers": r.signers,
        "rate": round(r.rate, 4),
        "wilson_low": round(r.wilson_low, 4),
        "passes": bool(r.passes),
        "kind": r.kind,
    } for key, r in best.items()}


def p2_component(kind: str, state: dict, link: dict | None, *, sign_offs_counted: int, bars: Bars = BARS) -> dict:
    """A component against P2: its best learned link's status."""
    if kind == "fitting":
        return {"status": NOT_COUNTED, "missing": [_miss(
            "fitting_unguarded", None, "fittings aren't counted yet: one ticked from the checklist isn't recorded "
                                       "apart from a typed one")], "link": None}
    if state["state"] != "built":
        return {"status": NOT_COUNTED, "missing": [_miss("not_built", None, _not_built_text(state))], "link": None}
    if link is None:
        return {"status": NOT_YET, "missing": [_miss(
            "no_link", None, "no learned link near the bar yet: it needs more signed-off cases on the list with the "
                             "same part")] + _sign_offs_missing(sign_offs_counted, bars), "link": None}
    return {**p2_link(link, sign_offs=sign_offs_counted, bars=bars), "link": link}


# ---------------------------------------------------------------- the report


def _candidates_rows(db: Session):
    """The learned components that may climb: approved (P1), added by a
    person (a seed is never evidence), not removed for privacy."""
    return (db.query(Component)
            .filter(Component.status == C.APPROVED, Component.source != C.SEED, Component.removed_at.is_(None),
                    Component.name != C.REDACTED)
            .order_by(Component.name, Component.key).all())


def _folds(db: Session, keys: set[str]) -> dict[str, str]:
    """A merged component's key -> the approved learned one it was merged
    into, while the merge stands (its active "merged" other name)."""
    from app.reports.models import ComponentAlias

    out = {}
    for source, target in (db.query(ComponentAlias.source_key, ComponentAlias.target_key)
                           .filter(ComponentAlias.kind == "merged", ComponentAlias.active.is_(True),
                                   ComponentAlias.target_key.in_(sorted(keys)), ComponentAlias.source_key.isnot(None))):
        merged = db.query(Component.status).filter(Component.key == source).scalar()
        if merged == C.MERGED and source not in keys:
            out[source] = target
    return out


_RANK = {QUALIFIES: 0, WAITING: 1, NOT_YET: 2, NOT_COUNTED: 3, NEVER: 4}


def candidates(db: Session, *, now: datetime | None = None, bars: Bars = BARS, top_links: int = TOP_LINKS,
               top_components: int = TOP_COMPONENTS) -> dict:
    """GET /admin/promotion-candidates (see the module's docstring). Reads
    only; no AI call."""
    now = LL._naive(now) or LL._utc_now()
    excluded = _excluded(db)
    counts = sign_offs(db, excluded)
    state = learned_state(db)
    core = library.load_core()

    rows = _candidates_rows(db)
    comps: dict[str, dict] = {}
    info: dict[str, dict] = {}
    for row in rows:
        parent, hidden = _parent_label(row.parent_key, core)
        comps[row.key] = {"parent": parent, "area": _AREA.get(row.area or "")}
        info[row.key] = {"name": row.name, "kind": row.kind, "parent": parent, "hidden": hidden, "area": row.area}
    fold = _folds(db, set(comps))
    tallies = evidence(db, comps, fold, excluded=excluded, now=now, bars=bars)
    used = [k for k in comps if tallies[k]["all"].cases]
    links_of = component_links(db, state, used)

    components = []
    for key in used:
        meta, t = info[key], tallies[key]
        p2 = p2_component(meta["kind"], state, links_of.get(key), sign_offs_counted=counts["counted"], bars=bars)
        p3 = p3_check(t["p3"].weight, len(t["p3"].signers), kind=meta["kind"], parent=meta["parent"], bar=bars.p3)
        p4 = p4_check(t["p4"].weight, len(t["p4"].signers), len(t["p4"].makes), kind=meta["kind"],
                      hidden=meta["hidden"], area=comps[key]["area"], bar=bars.p4)
        components.append({
            "key": key,
            "name": meta["name"],
            "kind": meta["kind"],
            "parent": meta["parent"],
            "area": meta["area"],
            "now": "P1",
            "merged_in": sum(1 for target in fold.values() if target == key),
            "added": t["all"].out(),
            "P2": p2,
            "P3": {**p3, **t["p3"].out()},
            "P4": {**p4, **t["p4"].out(makes=True), "first_release": False},
        })
    # At most about per_release new names per release: the first by
    # evidence are marked.
    ready = sorted((c for c in components if c["P4"]["status"] == QUALIFIES),
                   key=lambda c: (-c["P4"]["weight"], -c["P4"]["signers"], -c["P4"]["makes"], c["name"], c["key"]))
    for c in ready[:bars.p4.per_release]:
        c["P4"]["first_release"] = True
    components.sort(key=lambda c: (min(_RANK[c[level]["status"]] for level in ("P2", "P3", "P4")),
                                   -c["added"]["weight"], c["name"], c["key"]))
    links = p2_links(db, state, sign_offs_counted=counts["counted"], bars=bars, top=top_links)

    summary = {
        "P2": {"links": sum(1 for r in links if r["status"] == QUALIFIES),
               "components": sum(1 for c in components if c["P2"]["status"] == QUALIFIES)},
        "P3": {"qualify": sum(1 for c in components if c["P3"]["status"] == QUALIFIES),
               "waiting": sum(1 for c in components if c["P3"]["status"] == WAITING)},
        "P4": {"qualify": len(ready), "first_release": min(len(ready), bars.p4.per_release)},
    }
    anything = summary["P2"]["links"] or summary["P2"]["components"] or summary["P3"]["qualify"] or len(ready)
    if counts["counted"] < bars.min_sign_offs:
        overall = "not_enough_cases"
    else:
        overall = "ready" if anything else "none_qualify"
    th = asdict(bars.p2)
    return {
        "read_only": True,
        "state": overall,
        "sign_offs": {**counts, "needed": bars.min_sign_offs},
        "learned_links": state,
        "thresholds": {
            "P2": {**th, "min_sign_offs": bars.min_sign_offs, "proposed": False},
            "P3": {**asdict(bars.p3), "decay_after_months": th["decay_after_months"],
                   "decay_weight": th["decay_weight"], "proposed": True},
            "P4": {**asdict(bars.p4), "kinds": list(MAIN_KINDS), "decay_after_months": th["decay_after_months"],
                   "decay_weight": th["decay_weight"], "proposed": True},
        },
        "summary": summary,
        "approved_unused": len(comps) - len(used),
        "components": components[:max(1, int(top_components))],
        "components_total": len(components),
        "links": links,
    }
