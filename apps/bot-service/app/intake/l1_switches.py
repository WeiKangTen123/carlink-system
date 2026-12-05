"""The L1 rule switches (plans/2026-11-23-report-and-parts/L1-switch-plan.md;
K-pricing (5) MEASURE, L-library's 4C row and D.3, 4C-plan FLAG 1). No AI
call anywhere here.

A rule is one link of the L1 link table (intake/link_table.json), named as
the suggestions it makes carry it (link_rule): "<the table's version>:<the
link's id>", e.g. "L1:rear-bumper>beam". An admin switches a rule off -- or
back on -- with a reason code (set_switch; Settings > AI accuracy >
Measure). Each change is one l1_rule_switches row (models.L1RuleSwitch),
never updated or deleted: who, when, why. A rule's state is its newest
row's; no row is on.

  the switch  settings.l1_rule_switches. "off" (the default): nothing here
              reads the table -- table_now() is links.TABLE itself, stamp()
              adds nothing -- and an admin can't switch a rule (409), so no
              set waits unseen for the day the switch goes on (plan FLAG 1).
              "on": the rules off now are left out, below.
  respected   table_now(): links.TABLE without the rules off now
              (links.without_rules). Its callers: second_look._stored_links
              (the linked parts of a new reading), suggestions.relinked
              (those of a part a person adds by hand) and link_check._plan
              (the closed list sent to the AI; with off_now() it also drops
              an open item of a rule switched off between the store and the
              check). Saved cases are never touched: only a new reading or a
              re-link sees a switch.
  stamped     stamp(): "l1_off", the rules of today's table off now, sorted,
              on each AI run's knowledge stamp while the switch is on ([]:
              none). The switch's on-state is in the detection profile
              (profile.INCLUDED_WHEN_ON); the set is not (it is data).
  scope       the L1 table's own rules only: the car map's relations ("K1.0:
              ...") and the catalogue's diagram neighbours are never
              matched (plan FLAGs 3, 4). A rule of an older table version
              stays in the history, "not in today's table".
  reasons     per state, as 4C's (review-4c L4): off -- wrong_pair,
              rarely_right, checking, other; on -- checked_fine, other.
  failure     a table that can't be read (locked, or an older database) is
              nothing off -- today's suggestions -- with a log line; a
              reading never fails for it (plan FLAG 5).

Privacy: a row holds the rule, the account id of who switched it (the page
says only "an admin"), when, and a fixed reason code. No case id, plate,
VIN, name or typed text.
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.intake import links
from app.reports.models import L1RuleSwitch

logger = logging.getLogger(__name__)

OFF, ON = "off", "on"
STATES = (OFF, ON)
# Why an admin switched a rule: fixed codes, never free text. The same codes
# and words as the learned links' (app/parts/link_switches.py), kept apart so
# neither module reads the other's table.
REASONS = {
    "wrong_pair": "The parts don't go together",
    "rarely_right": "Rarely right",
    "checking": "Checking it",
    "checked_fine": "Checked: it is fine",
    "other": "Another reason",
}
# The reasons that fit each change: why a rule goes off, why it comes back on.
REASONS_FOR = {
    "off": ("wrong_pair", "rarely_right", "checking", "other"),
    "on": ("checked_fine", "other"),
}
# The stamp's key (app/reports/knowledge.py keeps it only when there).
STAMP_KEY = "l1_off"
# A rule as written: a table version, a colon, a link id.
RULE_RE = re.compile(r"[0-9A-Za-z._-]{1,20}:[0-9A-Za-z>._-]{1,80}")
MAX_RULE = 101
# The day a switch was made, as the firm reads it: Malaysia time (UTC+8).
MYT = timezone(timedelta(hours=8))
HISTORY = 30
# The accuracy rows the page counts (newest first), as Measure's versions.
MAX_CASES = 1000
SIGNED_OFF = "Signed Off"
FINGERPRINT = 8


class Refused(Exception):
    """A switch the admin may not make: `message` says why, `code` names it
    for the API, `status` its HTTP status."""

    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def on() -> bool:
    """settings.l1_rule_switches is "on"."""
    return getattr(settings, "l1_rule_switches", OFF) == ON


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- the table


def table_rules(table: dict | None = None) -> dict[str, dict]:
    """{rule: its link} of a link table (links.TABLE by default), in table
    order; {} with no table."""
    table = links.TABLE if table is None else table
    if not isinstance(table, dict) or not isinstance(table.get("links"), list):
        return {}
    return {links.rule_of(table, link): link for link in table["links"]
            if isinstance(link, dict) and isinstance(link.get("id"), str)}


def side_name(name) -> str:
    """A table name as the page shows it: "{side} Tail Lamp" -> "Tail Lamp
    (left or right)"."""
    text = str(name or "")
    if links.SIDE in text:
        return f"{text.replace(links.SIDE, '').strip()} (left or right)"
    return text


# ---------------------------------------------------------------- reads


def latest(db: Session) -> dict[str, L1RuleSwitch]:
    """Each switched rule's newest row (its state now)."""
    newest = select(func.max(L1RuleSwitch.id)).group_by(L1RuleSwitch.rule)
    return {r.rule: r for r in db.query(L1RuleSwitch).filter(L1RuleSwitch.id.in_(newest))}


def off_rules(db: Session) -> set[str]:
    """Every rule switched off now, of any table version."""
    return {r.rule for r in latest(db).values() if r.state == OFF}


def off_now(table: dict | None = None) -> frozenset[str]:
    """The rules of `table` (links.TABLE) switched off now, read on a short
    session of its own (the caller's transaction is never touched). Empty
    -- and nothing read -- while the switch is off or there is no table;
    empty, logged, when the switches can't be read."""
    if not on():
        return frozenset()
    rules = table_rules(table)
    if not rules:
        return frozenset()
    db = None
    try:
        from app.reports.db import SessionLocal

        db = SessionLocal()
        return frozenset(r for r in off_rules(db) if r in rules)
    except Exception as exc:
        logger.warning("L1 rule switches: couldn't read them (%s); no rule is off this time", type(exc).__name__)
        return frozenset()
    finally:
        if db is not None:
            try:
                db.rollback()
                db.close()
            except Exception:
                pass


def table_now() -> dict | None:
    """The L1 table the linked parts are built from now: links.TABLE itself
    while the switch is off (nothing read) or no rule is off; else a copy
    without the rules off now."""
    if not on():
        return links.TABLE
    return links.without_rules(links.TABLE, off_now())


def drop_off(items: list[dict], data: dict, off=None) -> list[dict]:
    """The open suggestions a check may ask about (the linked check and the
    re-check): a linked part (source "link") whose link_rule is switched
    off now goes -- unless a rule still on links its part from a listed part
    it hangs off (links.linked_by, on the table without the rules off), as
    a fresh build would keep it. Any other suggestion stays, even one a link
    joined (a zone read's find carries the link's link_rule: second_look.
    _join_twin) -- a fresh build keeps it as the read's own find. `off`: the
    rules off now (off_now() when None). The list itself -- nothing read
    while the switch is off -- when no rule is off."""
    off = off_now() if off is None else off
    if not off:
        return items
    kept = links.without_rules(links.TABLE, off)
    listed = [it for it in (data or {}).get("damage_summary") or [] if isinstance(it, dict)]
    return [it for it in items
            if it.get("source") != "link" or str(it.get("link_rule") or "") not in off
            or links.linked_by(it, listed, kept)]


def stamp() -> dict:
    """{STAMP_KEY: the rules of today's table off now, sorted} while the
    switch is on; {} while it is off (the stamp as before)."""
    if not on():
        return {}
    return {STAMP_KEY: sorted(off_now())}


def fingerprint(rules) -> str:
    """8 hex of a set of rules, the same whatever their order."""
    text = "\n".join(sorted({r for r in rules if isinstance(r, str)}))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:FINGERPRINT]


def label(rules) -> str | None:
    """A stamp's l1_off in a few characters, for grouping: "none", or
    "<how many>:<fingerprint>"; None when it isn't a list (no key: the
    switch was off)."""
    if not isinstance(rules, list):
        return None
    kept = sorted({r for r in rules if isinstance(r, str) and r})
    return f"{len(kept)}:{fingerprint(kept)}" if kept else "none"


# ---------------------------------------------------------------- an admin's switch


def _write_lock(db: Session) -> None:
    """SQLite's write lock for the rest of the transaction, with a write
    that changes nothing: the state is read and the row written with no
    other switch in between."""
    db.execute(update(L1RuleSwitch).where(L1RuleSwitch.id == -1).values(state=L1RuleSwitch.state)
               .execution_options(synchronize_session=False))


def set_switch(db: Session, admin, rule, state, reason) -> dict:
    """An admin's switch: `state` "off" or "on" for one rule, with a reason
    code that fits the change (REASONS_FOR). One new row when the state
    changes (nothing when it already is), with an audit entry; commits.
    Off: only a rule of today's table; on: only a rule now off. Returns
    {rule, state, changed}. Refused: 409 switch_off (L1_RULE_SWITCHES off),
    400 bad_state / bad_reason, 404 unknown_rule."""
    from app.auth.core import audit

    if not on():
        raise Refused("The L1 rule switches are off on this server (L1_RULE_SWITCHES), so a rule can't be "
                      "switched.", "switch_off", 409)
    if state not in STATES:
        raise Refused("Say off or on.", "bad_state")
    if reason not in REASONS or reason not in REASONS_FOR[state]:
        raise Refused(f"Pick a reason from the list for switching it {state}.", "bad_reason")
    if not isinstance(rule, str) or len(rule) > MAX_RULE or not RULE_RE.fullmatch(rule):
        raise Refused("That isn't a rule of the link table.", "unknown_rule", 404)
    try:
        _write_lock(db)
        now_row = db.query(L1RuleSwitch).filter(L1RuleSwitch.rule == rule).order_by(L1RuleSwitch.id.desc()).first()
        current = now_row.state if now_row is not None else ON
        if current == state:
            db.rollback()
            return {"rule": rule, "state": state, "changed": False}
        if state == OFF and rule not in table_rules():
            raise Refused("That rule isn't in today's link table.", "unknown_rule", 404)
        db.add(L1RuleSwitch(rule=rule, state=state, changed_by=getattr(admin, "id", None), changed_at=_now(),
                            reason=reason))
        audit(db, admin, f"l1_rule_{state}", None, detail=f"{rule}: {reason}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"rule": rule, "state": state, "changed": True}


# ---------------------------------------------------------------- the Measure page


def _day(value) -> str | None:
    """A stored time (naive UTC) as its day in Malaysia time, YYYY-MM-DD."""
    if not isinstance(value, datetime):
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(MYT).strftime("%Y-%m-%d")


def _rate(n: int, d: int) -> float | None:
    return round(min(n, d) / d, 4) if d > 0 else None


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def rule_counts(db: Session, max_cases: int = MAX_CASES) -> tuple[dict, dict, int]:
    """(per rule: suggested, added, dismissed, left -- the linked parts
    shown; per rule: worked out, on the signed-off list -- in shadow; how
    many signed-off cases were counted): the AI-accuracy rows' per-rule
    counts (accuracy.sum_suggestions), the newest max_cases."""
    from app.reports.accuracy import sum_suggestions
    from app.reports.models import AiAccuracy, Report

    rows = (db.query(AiAccuracy.metrics)
            .join(Report, Report.id == AiAccuracy.report_id)
            .filter(Report.status == SIGNED_OFF)
            .order_by(AiAccuracy.signed_off_at.desc(), AiAccuracy.report_id)
            .limit(max(1, int(max_cases))))
    metrics = [m for (m,) in rows if isinstance(m, dict)]
    total = sum_suggestions(metrics)
    shadow = total.get("shadow") if isinstance(total.get("shadow"), dict) else {}
    return dict(total.get("by_rule") or {}), dict(shadow.get("by_rule") or {}), len(metrics)


def page(db: Session) -> dict:
    """GET /admin/l1-rules: the switch, every rule of today's table with
    its counts (most suggested first) and its switch, the rules off now,
    the latest changes and the reasons. Rules, part names, counts and days
    only: no case, no account, no typed text."""
    rules = table_rules()
    order = {rule: n for n, rule in enumerate(rules)}
    try:
        now_rows = latest(db)
        history = db.query(L1RuleSwitch).order_by(L1RuleSwitch.id.desc()).limit(HISTORY).all()
    except Exception as exc:
        db.rollback()
        logger.warning("L1 rule switches: couldn't read them for the page (%s)", type(exc).__name__)
        now_rows, history = {}, []
    counts, shadow, cases = rule_counts(db)

    def names(rule: str) -> dict:
        link = rules.get(rule)
        if link is None:
            return {"parent": None, "child": None, "in_table": False}
        return {"parent": side_name(link.get("parent")), "child": side_name(link.get("child")), "in_table": True}

    def change(r: L1RuleSwitch) -> dict:
        return {"rule": r.rule, **names(r.rule), "state": r.state, "by": "admin", "on": _day(r.changed_at),
                "reason": r.reason}

    rows = []
    for rule, link in rules.items():
        c = counts.get(rule) if isinstance(counts.get(rule), dict) else {}
        s = shadow.get(rule) if isinstance(shadow.get(rule), dict) else {}
        shown, added = _int(c.get("shown")), _int(c.get("added"))
        worked, on_list = _int(s.get("predicted")), _int(s.get("on_final_list"))
        now_row = now_rows.get(rule)
        off = now_row is not None and now_row.state == OFF
        rows.append({
            "rule": rule,
            "parent": side_name(link.get("parent")),
            "child": side_name(link.get("child")),
            "type": link.get("type"),
            "area": link.get("area"),
            "suggested": shown,
            "added": added,
            "dismissed": _int(c.get("dismissed")),
            "left": _int(c.get("left")),
            "added_rate": _rate(added, shown),
            "shadow_worked_out": worked,
            "shadow_on_list": on_list,
            "shadow_rate": _rate(on_list, worked),
            "switch": OFF if off else ON,
            "by": "admin" if off else None,
            "on": _day(now_row.changed_at) if off else None,
            "reason": now_row.reason if off else None,
        })
    rows.sort(key=lambda r: (-r["suggested"], -r["shadow_worked_out"], order[r["rule"]]))
    off_now_rows = sorted((r for r in now_rows.values() if r.state == OFF), key=lambda r: -r.id)
    off_in_table = sorted(r.rule for r in off_now_rows if r.rule in rules)
    return {
        "switch": ON if on() else OFF,
        "links": getattr(settings, "intake_links", "off"),
        "table": links.TABLE_VERSION,
        "rules_total": len(rules),
        "cases": cases,
        # What a new AI run's stamp says while the switch is on (l1_off).
        "stamp": label(off_in_table) if on() else None,
        "rules": rows,
        "off": [change(r) for r in off_now_rows],
        "history": [change(r) for r in history],
        "reasons": dict(REASONS),
        "reasons_for": {state: list(codes) for state, codes in REASONS_FOR.items()},
    }
