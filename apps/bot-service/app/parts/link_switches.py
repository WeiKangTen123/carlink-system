"""Step 4C "Measure" (K5): the learned-link switches and the auto-pause
(plans/2026-11-23-report-and-parts/L-library-cycle.md D.2-D.6, 4C-plan.md).
No AI call anywhere here.

A learned link is a trigger -> companion pair of step 4B's counts
(app/parts/learned_links.py, models.LearnedLink). An admin switches a pair
off -- or back on -- with a reason (set_switch); the auto-pause (run_due,
settings.learned_links_auto_pause, default OFF) switches the weak ones off.
Each change is one link_switches row (models.LinkSwitch), never updated or
deleted: who, when, why. A pair's state is its newest row's; no row is on.

  pair        "<trigger>><companion>" (pair_key): one switch for the pair in
              every car context and hit band -- over-switching only removes
              suggestions (4C-plan FLAG 2).
  switchable  a canonical part family or a library component
              ("component:<key>"), on both sides; never a typed Other name
              ("other:...") or a fitting's wording ("fitting:..."): free
              text must not outlive its case in a lasting table (FLAG 3).
  respected   off_pairs() is the one read. The 4B preview marks an off link
              and leaves it out of "passing"; the 4D report never says an
              off link qualifies for P2; the Measure page shows it. Learned
              links reach no suggestion yet (4B is shadow), so intake/
              links.build -- the L1 link table's builder -- has nothing to
              drop (FLAG 1); 5A must call off_pairs where it builds them.
              An off switch for an L1 link-table rule is NOT here: it
              changes live suggestions and the linked check's input, so it
              is its own step, with its own switch and the AI gate.
  showing     in shadow (FLAG 4): a counted signed-off case with the trigger
              on the list at the row's hit band -- the link would have been
              shown -- is a showing (LearnedLink.trigger_cases: the echo
              guard's prompted cases are out); a hit, the companion on the
              list too (companion_cases). Whole cases, no decay. These are
              the learning counts themselves, not people's answers to a
              real suggestion: that comes with 5A.
  auto-pause  a pair is weak when a row the back-off uses (chosen) has at
              least MIN_SHOWINGS showings and a hit rate under MAX_RATE
              ("under 20% after 10 showings", D.5) -- and NO row of the
              pair in the build passes as 4B counts passing (chosen): a
              pair that passes at another level or hit band the cars use
              (rare on any hit, common on a heavy one) is left on, counted
              as passing_elsewhere (review-4c L1); a passing row at a level
              no counted car uses doesn't save it (R-L1). After each
              new learned-links build -- once per build -- every weak,
              switchable pair that is on and that no admin ever switched is
              switched off, recorded as an admin's off is (source
              auto_pause, reason AUTO_REASON, the numbers in detail). It
              never switches a pair back on: only an admin does (FLAG 5).
  reasons     per state (review-4c L4): off -- wrong_pair, rarely_right,
              checking, other; on -- checked_fine, other.

Privacy: a row holds the pair's keys, the account id of who switched it
(the page says only "an admin"), when, a fixed reason code (never free
text, FLAG 6) and the auto-pause's counts. No case id, plate, VIN or name.
"""
from __future__ import annotations

import json
import logging
import re
import traceback
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.parts import learned_links as LL
from app.reports.models import LearnedLink, LinkSwitch, iso_utc
from app.reports.taxonomy import OTHER_PART

logger = logging.getLogger(__name__)

# The auto-pause's rule (L-library D.5: "under 20% after 10 showings").
MIN_SHOWINGS = 10
MAX_RATE = 0.20
OFF, ON = "off", "on"
STATES = (OFF, ON)
ADMIN, AUTO = "admin", "auto_pause"
AUTO_REASON = "auto_pause"
# Why an admin switched a pair: fixed codes, never free text (FLAG 6).
REASONS = {
    "wrong_pair": "The parts don't go together",
    "rarely_right": "Rarely right",
    "checking": "Checking it",
    "checked_fine": "Checked: it is fine",
    "other": "Another reason",
}
# The reasons that fit each change (review-4c L4): why a link goes off, why
# it comes back on; "other" for either.
REASONS_FOR = {
    "off": ("wrong_pair", "rarely_right", "checking", "other"),
    "on": ("checked_fine", "other"),
}
# The day a switch was made, as the firm reads it: Malaysia time (UTC+8).
MYT = timezone(timedelta(hours=8))
# app_settings: the last auto-pause run's facts (counts only).
RUN_KEY = "link_switches_auto_pause"
SEP = ">"
MAX_KEY = 120
FREE_TEXT = ("other:", "fitting:")
_COMPONENT = re.compile(r"component:[A-Za-z0-9_-]{1,64}")
# Rows written per transaction by the auto-pause.
BATCH = 200
TOP = 50
HISTORY = 30


class Refused(Exception):
    """A switch the admin may not make: `message` says why, `code` names
    it for the API, `status` its HTTP status."""

    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- the rule


def hit_rate(showings: int, hits: int) -> float | None:
    """hits / showings; None with no showing."""
    return (min(max(hits, 0), showings) / showings) if showings > 0 else None


def weak(showings: int, hits: int) -> bool:
    """The auto-pause's rule: at least MIN_SHOWINGS showings and a hit rate
    under MAX_RATE (exactly 20% is not under it)."""
    rate = hit_rate(showings, hits)
    return showings >= MIN_SHOWINGS and rate is not None and rate < MAX_RATE


def rate_shown(showings: int, hits: int) -> float | None:
    """The hit rate as the page shows it (4 decimals), never rounded up to
    the bar: a rate under MAX_RATE stays under it (review-4c N3)."""
    rate = hit_rate(showings, hits)
    if rate is None:
        return None
    shown = round(rate, 4)
    return round(MAX_RATE - 0.0001, 4) if rate < MAX_RATE <= shown else shown


# ---------------------------------------------------------------- keys


def switchable(key) -> bool:
    """A key a switch may hold: a canonical part family or a library
    component's key -- never free text (a typed Other name, a fitting's
    wording), never the separator."""
    if not isinstance(key, str) or not key or key != key.strip() or len(key) > MAX_KEY or SEP in key:
        return False
    if key.startswith(FREE_TEXT):
        return False
    if key.startswith("component:"):
        return bool(_COMPONENT.fullmatch(key))
    return ":" not in key


def pair_key(trigger: str, companion: str) -> str:
    return f"{trigger}{SEP}{companion}"


# ---------------------------------------------------------------- reads


def latest(db: Session) -> dict[str, LinkSwitch]:
    """Each switched pair's newest row (its state now)."""
    newest = select(func.max(LinkSwitch.id)).group_by(LinkSwitch.pair)
    return {r.pair: r for r in db.query(LinkSwitch).filter(LinkSwitch.id.in_(newest))}


def off_pairs(db: Session) -> set[tuple[str, str]]:
    """The pairs switched off now, as (trigger, companion): what every
    place that shows or counts learned links leaves out of what it would
    suggest. Empty when nothing was ever switched."""
    return {(r.trigger, r.companion) for r in latest(db).values() if r.state == OFF}


def off_pairs_safe(db: Session) -> set[tuple[str, str]]:
    """off_pairs, or none when the table can't be read (an older database
    before init_db made it): a page never fails for it."""
    try:
        return off_pairs(db)
    except Exception as exc:
        db.rollback()
        logger.warning("Learned-link switches: couldn't read them (%s)", type(exc).__name__)
        return set()


def admin_pairs(db: Session) -> set[str]:
    """The pairs an admin ever switched (the auto-pause leaves them be)."""
    return {p for (p,) in db.query(LinkSwitch.pair).filter(LinkSwitch.source == ADMIN).distinct()}


def _in_build(db: Session, build_id: str | None, trigger: str, companion: str) -> bool:
    if not build_id:
        return False
    return db.query(LearnedLink.id).filter(
        LearnedLink.build_id == build_id, LearnedLink.kind != LL.TRIGGER, LearnedLink.trigger == trigger,
        LearnedLink.companion == companion).first() is not None


# ---------------------------------------------------------------- an admin's switch


def _write_lock(db: Session) -> None:
    """SQLite's write lock for the rest of the transaction, with a write
    that changes nothing: the state is read and the row written with no
    other switch in between."""
    db.execute(update(LinkSwitch).where(LinkSwitch.id == -1).values(state=LinkSwitch.state)
               .execution_options(synchronize_session=False))


def set_switch(db: Session, admin, trigger, companion, state, reason) -> dict:
    """An admin's switch: `state` "off" or "on" for the pair, with a reason
    code (REASONS). One new row when the state changes (nothing when it
    already is), with an audit entry; commits. Off: only a pair of the
    current 4B build (so its keys are real); on: only a pair now off.
    Returns {pair, state, changed}. Refused (400 / 404 / 409) otherwise."""
    from app.auth.core import audit

    if state not in STATES:
        raise Refused("Say off or on.", "bad_state")
    if reason not in REASONS or reason not in REASONS_FOR[state]:
        raise Refused(f"Pick a reason from the list for switching it {state}.", "bad_reason")
    if not (switchable(trigger) and switchable(companion)) or trigger == companion:
        raise Refused("Only links between library parts can be switched: a typed name or a fitting's wording "
                      "can't be.", "not_switchable")
    pair = pair_key(trigger, companion)
    try:
        _write_lock(db)
        now_row = (db.query(LinkSwitch).filter(LinkSwitch.pair == pair).order_by(LinkSwitch.id.desc()).first())
        current = now_row.state if now_row is not None else ON
        if current == state:
            db.rollback()
            return {"pair": pair, "state": state, "changed": False}
        if state == OFF and not _in_build(db, LL._current_id(db), trigger, companion):
            raise Refused("That learned link isn't in the current counts.", "unknown_link", 404)
        db.add(LinkSwitch(pair=pair, trigger=trigger, companion=companion, state=state, source=ADMIN,
                          changed_by=getattr(admin, "id", None), changed_at=_now(), reason=reason, detail=None))
        audit(db, admin, f"learned_link_{state}", None, detail=f"{pair}: {reason}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"pair": pair, "state": state, "changed": True}


# ---------------------------------------------------------------- the auto-pause


def _chosen_rows(db: Session, build_id: str):
    """The build's links at the level the back-off uses, counts only."""
    return (db.query(LearnedLink.id, LearnedLink.trigger, LearnedLink.companion, LearnedLink.kind,
                     LearnedLink.level, LearnedLink.hit, LearnedLink.trigger_cases, LearnedLink.companion_cases,
                     LearnedLink.dismissed_cases, LearnedLink.passes)
            .filter(LearnedLink.build_id == build_id, LearnedLink.kind != LL.TRIGGER, LearnedLink.chosen.is_(True))
            .order_by(LearnedLink.id))


def _passing_pairs(db: Session, build_id: str) -> set[str]:
    """The pairs passing in the build as 4B and 4D count passing
    (Build.passing, the preview, the P2 report): a passing row at a level
    the back-off uses (chosen), at any level or hit band. A passing row at
    a level no counted car uses is not counted (review-4c R-L1); nor is a
    row of another build (one an interrupted clean-up left)."""
    return {pair_key(t, c) for t, c in db.query(LearnedLink.trigger, LearnedLink.companion).filter(
        LearnedLink.build_id == build_id, LearnedLink.kind != LL.TRIGGER, LearnedLink.passes.is_(True),
        LearnedLink.chosen.is_(True)).distinct()}


def weak_pairs(db: Session, build_id: str | None) -> tuple[dict[str, dict], int, int]:
    """({pair: its weakest-looking row's numbers} of the switchable weak
    pairs of this build, how many weak rows could not be switched -- a
    typed name or a fitting --, how many weak pairs are left on because
    another row of the pair passes). A pair's numbers: its weak row with
    the most showings. One switch stops a pair at every level and hit band
    (FLAG 2), so a pair that passes at a level the cars use is never
    paused (review-4c L1): a weak any-hit row must not stop its passing
    heavy-hit row. Passing is 4B's (_passing_pairs, R-L1)."""
    out: dict[str, dict] = {}
    not_switchable = 0
    if not build_id:
        return out, 0, 0
    passing = _passing_pairs(db, build_id)
    passing_elsewhere: set[str] = set()
    for r in _chosen_rows(db, build_id):
        if not weak(r.trigger_cases, r.companion_cases):
            continue
        if not (switchable(r.trigger) and switchable(r.companion)):
            not_switchable += 1
            continue
        pair = pair_key(r.trigger, r.companion)
        if pair in passing:
            passing_elsewhere.add(pair)
            continue
        have = out.get(pair)
        if have is None or r.trigger_cases > have["showings"]:
            out[pair] = {"trigger": r.trigger, "companion": r.companion, "showings": r.trigger_cases,
                         "hits": r.companion_cases, "rate": rate_shown(r.trigger_cases, r.companion_cases),
                         "level": r.level, "hit": r.hit}
    return out, not_switchable, len(passing_elsewhere)


def last_run(db: Session) -> dict | None:
    value = LL._get(db, RUN_KEY)
    try:
        found = json.loads(value) if value else None
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def pause_weak(db: Session, meta: dict, now: datetime | None = None) -> dict:
    """Switches off the build's weak pairs (see the module's docstring), in
    batches of BATCH, each its own transaction under the write lock (the
    state read inside it), then records the run's facts. Returns them."""
    now = LL._naive(now) or _now()
    build_id = str(meta.get("build_id") or "")
    found, not_switchable, passing_elsewhere = weak_pairs(db, build_id)
    db.rollback()
    facts = {"at": iso_utc(now), "build_id": build_id, "fingerprint": meta.get("fingerprint"),
             "rule": {"min_showings": MIN_SHOWINGS, "max_rate": MAX_RATE},
             "weak": len(found) + not_switchable + passing_elsewhere, "paused": 0, "already_off": 0, "admin_set": 0,
             "not_switchable": not_switchable, "passing_elsewhere": passing_elsewhere}
    items = sorted(found.items())
    for start in range(0, len(items), BATCH):
        chunk = items[start:start + BATCH]
        try:
            _write_lock(db)
            pairs = [p for p, _ in chunk]
            newest = select(func.max(LinkSwitch.id)).where(LinkSwitch.pair.in_(pairs)).group_by(LinkSwitch.pair)
            now_rows = {r.pair: r for r in db.query(LinkSwitch).filter(LinkSwitch.id.in_(newest))}
            by_admin = {p for (p,) in db.query(LinkSwitch.pair).filter(
                LinkSwitch.pair.in_(pairs), LinkSwitch.source == ADMIN).distinct()}
            for pair, numbers in chunk:
                if pair in by_admin:
                    facts["admin_set"] += 1
                    continue
                if pair in now_rows and now_rows[pair].state == OFF:
                    facts["already_off"] += 1
                    continue
                detail = {k: numbers[k] for k in ("showings", "hits", "rate", "level", "hit")}
                detail.update({"min_showings": MIN_SHOWINGS, "max_rate": MAX_RATE,
                               "fingerprint": meta.get("fingerprint")})
                db.add(LinkSwitch(pair=pair, trigger=numbers["trigger"], companion=numbers["companion"], state=OFF,
                                  source=AUTO, changed_by=None, changed_at=now, reason=AUTO_REASON, detail=detail))
                facts["paused"] += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
    LL._put(db, RUN_KEY, json.dumps(facts, sort_keys=True))
    db.commit()
    return facts


def run_due(now: datetime | None = None, *, force: bool = False) -> dict | None:
    """The cleanup sweep's step, after 4B's (intake/cleanup.py; its first
    pass at start-up): with LEARNED_LINKS_AUTO_PAUSE and the 4B rebuild on
    and a build there, pauses the weak pairs once per build (force: again);
    returns the run's facts, else None. Off: nothing at all. Logs counts
    only."""
    if settings.learned_links_auto_pause != ON or settings.learned_links_rebuild != ON:
        return None
    from app.reports.db import SessionLocal

    db = SessionLocal()
    try:
        meta = LL.last_build(db)
        if not meta or not meta.get("build_id"):
            db.rollback()
            return None
        last = last_run(db)
        if not force and last and last.get("build_id") == meta.get("build_id"):
            db.rollback()
            return None
        facts = pause_weak(db, meta, now)
    finally:
        db.close()
    logger.info("Learned-link auto-pause: %d weak link(s) in build %s; %d paused, %d already off, %d left to the "
                "admin's switch, %d passing elsewhere, %d not switchable", facts["weak"], facts["fingerprint"],
                facts["paused"], facts["already_off"], facts["admin_set"], facts["passing_elsewhere"],
                facts["not_switchable"])
    return facts


def log_failure(exc: BaseException) -> None:
    """A failed run, by its kind and where only."""
    logger.error("Learned-link auto-pause failed (%s)\n%s", type(exc).__name__,
                 "".join(traceback.format_tb(exc.__traceback__)).rstrip())


# ---------------------------------------------------------------- the Measure page


def key_label(key: str, components: dict[str, str]) -> str:
    """A key as the Measure page names it: a part family as it is, a
    library component by its name ("[removed]" when 3C removed it), and
    never a typed name or a fitting's wording."""
    if key.startswith("component:"):
        return f"{OTHER_PART}: {components.get(key[len('component:'):], LL.REMOVED)}"
    if key.startswith("other:"):
        return f"{OTHER_PART} (a typed name)"
    if key.startswith("fitting:"):
        return "A fitting (typed wording)"
    return key


def _labels(db: Session, keys) -> dict[str, str]:
    comps = LL._component_names(db, {k[len("component:"):] for k in keys if k.startswith("component:")})
    return {k: key_label(k, comps) for k in keys}


def _by(row: LinkSwitch) -> str:
    return AUTO if row.source == AUTO else ADMIN


def _day(value) -> str | None:
    """A stored time (naive UTC, or an ISO string) as its day in Malaysia
    time, YYYY-MM-DD (review-4c N4); None when there is none."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(MYT).strftime("%Y-%m-%d")


def measure(db: Session, top: int = TOP) -> dict:
    """The Measure page's learned links (GET /admin/ai-accuracy/measure):
    the switches, the current 4B build's links at the level the back-off
    uses with their showings, hits and hit rate (weak ones first, then the
    most shown), every pair switched off now, the latest changes, and the
    auto-pause's switch, rule, last run and what it would pause now. Counts,
    part names and library names only: no case, no account, no typed text."""
    switch = settings.learned_links_rebuild
    now_rows = latest(db)
    by_admin = admin_pairs(db)
    meta = LL.last_build(db) if switch == ON else None
    build_id = str(meta["build_id"]) if meta and meta.get("build_id") else None
    rows = []
    if build_id:
        rows = [r for r in _chosen_rows(db, build_id) if r.trigger_cases > 0]
    rows.sort(key=lambda r: (not weak(r.trigger_cases, r.companion_cases), -r.trigger_cases, -r.companion_cases, r.id))
    found, not_switchable, passing_elsewhere = weak_pairs(db, build_id)
    passing = _passing_pairs(db, build_id) if build_id else set()
    would = sum(1 for p in found if p not in by_admin and not (p in now_rows and now_rows[p].state == OFF))
    shown = rows[:max(1, min(int(top), 200))]
    off_now = [r for r in now_rows.values() if r.state == OFF]
    history = db.query(LinkSwitch).order_by(LinkSwitch.id.desc()).limit(HISTORY).all()
    keys = {k for r in shown for k in (r.trigger, r.companion)}
    keys |= {k for r in (*off_now, *history) for k in (r.trigger, r.companion)}
    labels = _labels(db, keys)
    if switch != ON:
        state = "off"
    elif not build_id:
        state = "not_built"
    elif not rows:
        state = "no_showings"
    else:
        state = "ready"

    def link(r) -> dict:
        pair = pair_key(r.trigger, r.companion)
        can = switchable(r.trigger) and switchable(r.companion)
        now_row = now_rows.get(pair)
        return {
            "pair": pair if can else None,
            "trigger_key": r.trigger if can else None,
            "companion_key": r.companion if can else None,
            "trigger": labels[r.trigger],
            "companion": labels[r.companion],
            "kind": r.kind,
            "level": r.level,
            "hit": r.hit,
            "showings": r.trigger_cases,
            "hits": r.companion_cases,
            "hit_rate": rate_shown(r.trigger_cases, r.companion_cases),
            "dismissed": r.dismissed_cases,
            "passes": bool(r.passes),
            "weak": weak(r.trigger_cases, r.companion_cases),
            # The pair passes at another level or hit band the cars use
            # (as 4B counts passing): the auto-pause leaves it on
            # (review-4c L1, R-L1).
            "passing_elsewhere": pair in passing,
            "switchable": can,
            "switch": now_row.state if now_row is not None else ON,
            "switched_by": _by(now_row) if now_row is not None else None,
        }

    def change(r: LinkSwitch) -> dict:
        return {"pair": r.pair, "trigger_key": r.trigger, "companion_key": r.companion,
                "trigger": labels[r.trigger], "companion": labels[r.companion], "state": r.state, "by": _by(r),
                "on": _day(r.changed_at), "reason": r.reason}

    return {
        "switch": switch,
        "shadow": True,
        "state": state,
        "built_at": meta.get("built_at") if build_id else None,
        "fingerprint": meta.get("fingerprint") if build_id else None,
        "counted_cases": ((meta.get("cases") or {}).get("counted") if build_id else None),
        "measured": len(rows),
        "weak": sum(1 for r in rows if weak(r.trigger_cases, r.companion_cases)),
        "links": [link(r) for r in shown],
        "off": [{**change(r), "in_build": _in_build(db, build_id, r.trigger, r.companion)}
                for r in sorted(off_now, key=lambda r: -r.id)],
        "history": [change(r) for r in history],
        "reasons": dict(REASONS),
        "reasons_for": {state_: list(codes) for state_, codes in REASONS_FOR.items()},
        "auto_pause": {
            "switch": settings.learned_links_auto_pause,
            "rule": {"min_showings": MIN_SHOWINGS, "max_rate": MAX_RATE},
            "last_run": _public_run(last_run(db)),
            "would_pause": would,
            "passing_elsewhere": passing_elsewhere,
            "not_switchable": not_switchable,
        },
    }


def _public_run(run: dict | None) -> dict | None:
    """The last run's facts as the page shows them: no build id; "on" its
    day in Malaysia time."""
    if not run:
        return None
    keep = ("at", "fingerprint", "weak", "paused", "already_off", "admin_set", "passing_elsewhere", "not_switchable")
    return {**{k: run.get(k) for k in keep}, "on": _day(run.get("at"))}
