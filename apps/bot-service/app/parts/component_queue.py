"""The admin queue of new components and the library's versions
(plans/2026-11-23-report-and-parts/L-library-cycle.md A.5, B.6, D.3; step
3C). Admins only (app/api/component_queue.py). No AI call, and nothing here
reaches the AI: approved components are data people see, the AI's lists
are code (the rule; promotion is a code release, C.4).

Decisions (each one queue_decisions row, the next library version, and a
history entry -- never a name or a wording in either):

    approve   pending -> approved: in everyone's search, prints in its own
              wording on every case that picks it
    merge     pending -> merged into X (a core or approved component): its
              name becomes an other name of X (component_aliases); an open
              case using it gets a note "An admin merged this into X. [Use
              X] [Keep mine]" (components.case_components); signed-off
              cases never change
    edit      a pending or approved component's name, wording, kind,
              sides, 3D zone or main part; the texts it had are kept on its
              row (Component.text_history), the decision holds their index
    reject    pending -> rejected: stays on its case only, never offered
    retire    approved -> retired: offered no more; cases keep it
    alias     an other name added to a core or approved entry, or removed
    rollback  "roll back to version N": every component and other name an
              admin decision changed after N is put back as it was at N, by
              new decisions ("rolled_back") -- nothing is deleted, and the
              search set (approved components and active other names) is
              exactly version N's again

A case's printed text never changes here: a signed-off case is locked and
keeps its stored Annex A lines; an open one prints from its own rows until a
person changes them.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import String, cast, func

from app.parts import components as C
from app.parts import library
from app.parts.history import normalise_item

Refused = C.Refused

# What a decision's snapshot holds of a component: its state, and the index
# of its texts in text_history -- never a text itself.
STATE_FIELDS = ("status", "kind", "side_rule", "zones", "parent_key", "area")
TEXT_FIELDS = ("name", "firm_wording", "firm_wording_hatch", "wording_key")
ACTIONS = (
    "approved",
    "merged",
    "edited",
    "rejected",
    "retired",
    "alias_added",
    "alias_removed",
    "rolled_back",
    "redacted",
    "alias_redacted",
)
ALIAS_KINDS = ("synonym", "typo", "merged")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _lock(db) -> None:
    """SQLite's write lock for the decision (a no-op write): versions are
    given and states read with no other decision in between."""
    C._write_lock(db, "-")


# ------------------------------------------------------------ snapshots


def _texts(row) -> dict:
    return {f: getattr(row, f) for f in TEXT_FIELDS}


def _text_rev(row) -> int:
    """The index of the row's texts in its text_history, added when new."""
    history = list(row.text_history or [])
    current = _texts(row)
    for i, texts in enumerate(history):
        if texts == current:
            return i
    history.append(current)
    row.text_history = history
    return len(history) - 1


def snapshot(row) -> dict:
    """A component's state as a decision records it (no text)."""
    snap = {f: copy.deepcopy(getattr(row, f)) for f in STATE_FIELDS}
    snap["zones"] = dict(row.zones or {})
    snap["text_rev"] = _text_rev(row)
    return snap


def _restore(row, snap: dict) -> None:
    for f in STATE_FIELDS:
        setattr(row, f, copy.deepcopy(snap[f]))
    texts = (row.text_history or [])[snap["text_rev"]]
    for f in TEXT_FIELDS:
        setattr(row, f, texts[f])


def _decide(db, admin, key: str, action: str, *, before=None, after=None, aliases=(), extra=None, note="") -> int:
    """One decision: the next library version, and its history entry (the
    key, the version and a fixed note only)."""
    from app.auth.core import audit
    from app.reports.models import QueueDecision

    detail = {"before": before, "after": after}
    if aliases:
        detail["aliases"] = [list(a) for a in aliases]
    detail.update(extra or {})
    row = QueueDecision(
        component_key=key, action=action, decided_by=admin.id, report_id=None, decided_at=_now(), detail=detail
    )
    db.add(row)
    db.flush()
    audit(db, admin, f"component_{action}", None, detail=f"{key}: library version {row.version}{note}")
    return row.version


# ------------------------------------------------------------ look-ups


def _component(db, key: str):
    from app.reports.models import Component

    row = db.query(Component).filter(Component.key == key).first()
    if row is None:
        raise Refused("That component isn't in the library or the queue (any more).", "unknown_component", 404)
    return row


def target_info(db, key: str) -> dict | None:
    """A core component or an approved learned one, as a merge target or
    an other name's: what the note and the queue show."""
    from app.reports.models import Component

    entry = library.get(key)
    if entry and "names" in entry:
        return {
            "key": key,
            "name": entry["name"],
            "kind": entry.get("kind"),
            "status": "core",
            "side_rule": entry.get("side_rule"),
            "names": entry.get("names"),
            "twin": entry.get("twin"),
            "firm_wording": entry.get("firm_wording"),
            "firm_wording_hatch": entry.get("firm_wording_hatch"),
        }
    row = (
        db.query(Component)
        .filter(Component.key == key, Component.status == C.APPROVED, Component.name != C.REDACTED)
        .first()
    )
    if row is None:
        return None
    return {**C.info(row, on_case=True), "names": None, "twin": None}


def merged_targets(db, keys) -> dict[str, dict]:
    """{merged component key: what it was merged into}, by its active
    "merged" other name."""
    from app.reports.models import ComponentAlias

    out = {}
    rows = db.query(ComponentAlias).filter(
        ComponentAlias.source_key.in_(list(keys)), ComponentAlias.kind == "merged", ComponentAlias.active.is_(True)
    )
    for alias in rows:
        target = target_info(db, alias.target_key)
        if target:
            out[alias.source_key] = target
    return out


def _duplicate(db, name: str, except_key: str | None = None) -> dict | None:
    """The library entry (core, approved, or an active other name) that
    already is this name, but not the component itself."""
    from app.reports.models import Component, ComponentAlias

    same = C.existing(name)
    if same:
        return same
    key = normalise_item(name)
    row = (
        db.query(Component)
        .filter(
            Component.status == C.APPROVED,
            Component.wording_key == key,
            Component.key != (except_key or ""),
            Component.name != C.REDACTED,
        )
        .first()
    )
    if row is not None:
        return {"key": row.key, "name": row.name}
    alias = (
        C.live_alias_query(db)
        .filter(ComponentAlias.wording_key == key, ComponentAlias.target_key != (except_key or ""))
        .first()
    )
    if alias is not None:
        return {"key": alias.target_key, "name": (target_info(db, alias.target_key) or {}).get("name", alias.text)}
    return None


def _guards(db, admin, *, keys=(), case_ids=(), makers=()) -> list[dict]:
    """The checks an admin's text gets (review-3c M3): EXACTLY 3B's for
    every case the component was made on or is used on -- that case's
    plate, numbers, people and make / model (components.guards_for) -- with
    the names of the admin, the component's maker and each case's owner, as
    3B checks its own maker's (review-3c-fixes L2). With no case (an other
    name for a core part): the general rules and the admin's own name."""
    from app.reports.models import Report, User

    ids = {i for i in case_ids if i}
    for cases in _uses(db, keys).values():
        ids |= {c["id"] for c in cases}
    people = [admin] + [u for u in (db.get(User, m) for m in makers if m) if u is not None]
    sets = []
    for rid in sorted(ids):
        report = db.get(Report, rid)
        if report is None:
            continue
        owner = db.get(User, report.owner_id) if report.owner_id else None
        secrets_, names = [], set()
        for person in people + ([owner] if owner else []):
            more, words = C.guards_for(report, person)
            secrets_ += [s for s in more if s not in secrets_]
            names |= words
        vehicle = (report.data or {}).get("vehicle_info") or {}
        sets.append(dict(secrets_=secrets_, name_words=names, make=vehicle.get("make"), model=vehicle.get("model")))
    if not sets:
        secrets_, names = C.guards_for(SimpleNamespace(id="", data={}), admin)
        sets.append(dict(secrets_=secrets_, name_words=names, make=None, model=None))
    return sets


def _check(texts, guard_sets) -> str | None:
    for guard in guard_sets:
        why = C.first_problem(texts, **guard)
        if why:
            return why
    return None


_REDACTED_TEXTS = {"name": C.REDACTED, "firm_wording": C.REDACTED, "firm_wording_hatch": None, "wording_key": ""}


_FIELDS = ("name", "firm_wording", "firm_wording_hatch")


def _plain_words(revisions) -> set[str]:
    """The words of a firm wording an admin set apart from the part's name
    (prints_as): the trade wording, no one's name -- "Wind deflector" for
    "Siti Wind Deflector" (review-3c-collateral H1)."""
    out: set[str] = set()
    for texts in revisions:
        name = normalise_item(texts.get("name") or "")
        for f in ("firm_wording", "firm_wording_hatch"):
            wording = normalise_item(texts.get(f) or "") if texts.get(f) != C.REDACTED else ""
            if wording and wording != name:
                out |= set(wording.split())
    return out


def _trade_words(db, exclude: set[str]) -> set[str]:
    """Words that are nobody's name (review-3c-collateral H1): the live
    library's -- the core's names, wordings and other names, the approved
    components' texts and the active other names, all but `exclude`'s --
    and the imported price book's wordings."""
    from app.parts.learn import LEARNED_PREFIX
    from app.reports.models import Component, ComponentAlias, PastAnnexLine

    words: set[str] = set()

    def add(text) -> None:
        if isinstance(text, str) and text and text != C.REDACTED:
            words.update(normalise_item(text).split())

    core = library.load_core()
    for entry in core["components"] + core["twins"]:
        for f in ("name", "firm_wording", "firm_wording_hatch"):
            add(entry.get(f))
        for name in (entry.get("names") or {}).values():
            add(name)
        for alias in entry.get("aliases") or []:
            add(alias.get("text"))
    exclude = list(exclude)
    for row in db.query(Component).filter(Component.status == C.APPROVED, ~Component.key.in_(exclude)):
        for f in _FIELDS:
            add(getattr(row, f))
    for alias in db.query(ComponentAlias).filter(ComponentAlias.active, ~ComponentAlias.target_key.in_(exclude)):
        add(alias.text)
    lines = db.query(PastAnnexLine.item_key).filter(~PastAnnexLine.case_ref.startswith(LEARNED_PREFIX)).distinct()
    for (item_key,) in lines:
        words.update((item_key or "").split())
    return words


def _private_words(forms, trade: set[str]) -> set[str]:
    """The words of these wordings that may be someone's name: not a part
    word (observations._part_word) and none of `trade`."""
    from app.reports.observations import _part_word

    return {w for f in forms for w in f.split() if w not in trade and not _part_word(w)}


def _purge(db, row, *, everything: bool, seen: set | None = None) -> tuple[list[tuple], list[str], set[str], set[str]]:
    """Review-3c M5, review-3c-privacy M1, review-3c-collateral L1: the texts
    a component had replaced by "[removed]" for good -- every earlier one
    (or every one, `everything`) in its text_history -- with its other
    names, so no rollback can put any back:
      - everything (remove for privacy): every other name of it (pointing
        at it, admin-added or a merge's, and its own merge name), and the
        components merged into it, whole (their names are its names);
      - an edit: only the other names (and merged components) worded as a
        removed text or holding one of its private words; a synonym stays.
    (other-name switches for the decision, the texts removed, the
    component keys whose cases may print them, the trade words of wordings
    set apart from a name)."""
    from sqlalchemy import or_

    from app.reports.models import Component, ComponentAlias

    seen = seen if seen is not None else set()
    seen.add(row.key)
    current = _texts(row)
    history = list(row.text_history or [])
    revisions = [t for t in history + ([current] if everything else []) if everything or t != current]
    plain = _plain_words(history + [current])
    removed = [t.get(f) for t in revisions for f in _FIELDS]
    row.text_history = [dict(_REDACTED_TEXTS) if everything or texts != current else texts for texts in history]
    if everything:
        for f, value in _REDACTED_TEXTS.items():
            setattr(row, f, value)

        def goes(_alias) -> bool:
            return True
    else:
        kept_forms = {normalise_item(v) for v in (current.get(f) for f in _FIELDS) if v and v != C.REDACTED}
        forms = {normalise_item(t) for t in removed if t and t != C.REDACTED} - kept_forms - {""}
        kept_words = {w for f in kept_forms for w in f.split()}
        private = _private_words(forms, _trade_words(db, {row.key}) | plain | kept_words)

        def goes(alias) -> bool:
            words = set((alias.wording_key or "").split())
            return (alias.wording_key or "") in forms or bool(words & private)

    switched, keys = [], {row.key}
    aliases = db.query(ComponentAlias).filter(
        or_(ComponentAlias.source_key == row.key, ComponentAlias.target_key == row.key)
    )
    for alias in aliases.all():
        if alias.text == C.REDACTED or not goes(alias):
            continue
        removed.append(alias.text)
        switched.append((alias.id, alias.active, False))
        alias.text, alias.wording_key, alias.active = C.REDACTED, "", False
        if alias.target_key == row.key and alias.source_key and alias.source_key not in seen:
            source = db.query(Component).filter(Component.key == alias.source_key).first()
            if source is not None:
                more, texts, more_keys, more_plain = _purge(db, source, everything=True, seen=seen)
                switched += [m for m in more if m[0] not in {x[0] for x in switched}]
                removed += texts
                keys |= more_keys
                plain |= more_plain
    return switched, [t for t in removed if t and t != C.REDACTED], keys, plain


def _scrub_derived(db, keys: set[str], texts: list[str], plain: set[str], everything: bool) -> None:
    """Review-3c-privacy M2 with review-3c-collateral H1, M1, L2: a removed
    text out of what was worked out from the cases, never anything else.

    Within the cases carrying these components (their own data): every
    removed wording goes -- their learned price-book lines worded so,
    remembered prices they last set worded so, their part observations
    (the component's own rows; others worded so), the text in their AI
    accuracy rows and history entries (whole words or phrases only).

    Across the firm only a wording holding a private word -- one that is
    no part word, not in the live library, not in the imported price book
    and no admin's trade wording (_trade_words, _plain_words) -- and only
    that exact wording: learned lines, everyone's remembered prices,
    admin-promoted shared prices ("[removed]" and switched off),
    observations; in history entries and accuracy rows that phrase, as
    whole words. A plain trade wording ("Bumper cap", "Wind deflector")
    is never touched outside the component's own cases.

    The cases' own stored reports are not changed (one signed off keeps
    printing what it saved; the queue lists them)."""
    from sqlalchemy import String as SqlString
    from sqlalchemy import cast as sql_cast
    from sqlalchemy import or_

    from app.parts.learn import LEARNED_PREFIX, case_ref
    from app.reports.models import (
        AiAccuracy,
        AuditEntry,
        BookPrice,
        Component,
        ComponentAlias,
        PartObservation,
        PastAnnexLine,
        UserPrice,
    )
    from app.reports.observations import scrub_words

    keys = list(keys)
    # What an edit leaves -- the current texts, the other names still on --
    # is no secret: neither those texts nor their words are cleared.
    kept_forms: set[str] = set()
    if not everything:
        for row in db.query(Component).filter(Component.key.in_(keys)):
            kept_forms |= {
                normalise_item(getattr(row, f)) for f in _FIELDS if getattr(row, f) not in (None, C.REDACTED)
            }
        for alias in db.query(ComponentAlias).filter(ComponentAlias.target_key.in_(keys), ComponentAlias.active):
            kept_forms.add(alias.wording_key or "")
    texts = sorted(
        {t for t in texts if t and t != C.REDACTED and normalise_item(t) not in kept_forms}, key=len, reverse=True
    )
    if not texts:
        return
    forms = {normalise_item(t) for t in texts} - kept_forms - {""}
    kept_words = {w for f in kept_forms for w in f.split()}
    private = _private_words(forms, _trade_words(db, set(keys)) | plain | kept_words)

    def holds(value: str | None) -> bool:
        return bool(value) and value != C.REDACTED and bool(set(value.split()) & private)

    firm_forms = [f for f in forms if holds(f)]
    # An observation keeps a typed name scrubbed (observations.scrub_words):
    # its scrubbed form too, only where it still holds a private word.
    firm_names = firm_forms + [s for s in (scrub_words(t) for t in texts) if s and holds(s)]
    case_ids = sorted({c["id"] for cases in _uses(db, keys).values() for c in cases})
    refs = [case_ref(i) for i in case_ids]
    own_pattern = C.phrase_pattern(texts)
    firm_texts = [t for t in texts if holds(normalise_item(t))]
    firm_pattern = C.phrase_pattern(firm_texts)

    # The component's own cases.
    if case_ids:
        db.query(PastAnnexLine).filter(
            PastAnnexLine.case_ref.in_(refs),
            or_(PastAnnexLine.item_key.in_(forms), *_holding(PastAnnexLine.item_key, private)),
        ).delete(synchronize_session=False)
        for price in db.query(UserPrice).filter(UserPrice.last_case_id.in_(case_ids)):
            if price.item_key in forms or holds(price.item_key):
                db.delete(price)
        for obs in db.query(PartObservation).filter(PartObservation.report_id.in_(case_ids)):
            own = obs.component_key in keys and (everything or obs.other_name in forms or holds(obs.other_name))
            if own or obs.other_name in forms or holds(obs.other_name):
                obs.other_name = C.REDACTED
        for row in db.query(AiAccuracy).filter(AiAccuracy.report_id.in_(case_ids)):
            cleaned = C.redact_in(row.metrics, own_pattern)
            if cleaned != row.metrics:
                row.metrics = cleaned
        for entry in db.query(AuditEntry).filter(AuditEntry.report_id.in_(case_ids)):
            cleaned = own_pattern.sub(C.REDACTED, entry.detail or "")
            if cleaned != (entry.detail or ""):
                entry.detail = cleaned
    if not firm_forms:
        return
    # Across the firm: only the exact wordings holding a private word.
    db.query(PastAnnexLine).filter(
        PastAnnexLine.case_ref.startswith(LEARNED_PREFIX), PastAnnexLine.item_key.in_(firm_forms)
    ).delete(synchronize_session=False)
    db.query(UserPrice).filter(UserPrice.item_key.in_(firm_forms)).delete(synchronize_session=False)
    db.query(BookPrice).filter(BookPrice.item_key.in_(firm_forms)).update(
        {BookPrice.item_key: C.REDACTED, BookPrice.wording: C.REDACTED, BookPrice.active: False},
        synchronize_session=False,
    )
    db.query(PartObservation).filter(PartObservation.other_name.in_(firm_names)).update(
        {PartObservation.other_name: C.REDACTED}, synchronize_session=False
    )
    if firm_pattern is None:
        return
    words = sorted(private)
    entries = db.query(AuditEntry).filter(or_(*(AuditEntry.detail.ilike(f"%{w}%") for w in words)))
    for entry in entries:
        cleaned = firm_pattern.sub(C.REDACTED, entry.detail or "")
        if cleaned != (entry.detail or ""):
            entry.detail = cleaned
    rows = db.query(AiAccuracy).filter(or_(*(sql_cast(AiAccuracy.metrics, SqlString).ilike(f"%{w}%") for w in words)))
    for row in rows:
        cleaned = C.redact_in(row.metrics, firm_pattern)
        if cleaned != row.metrics:
            row.metrics = cleaned


def _holding(column, words: set[str]) -> list:
    """SQL: the wording key holds one of these words (keys are words
    joined by single spaces)."""
    from sqlalchemy import or_

    out = []
    for w in sorted(words):
        out.append(or_(column == w, column.like(f"{w} %"), column.like(f"% {w}"), column.like(f"% {w} %")))
    return out


# ------------------------------------------------------------ decisions


def _not_removed(row) -> None:
    if row.name == C.REDACTED:
        raise Refused("It was removed for privacy: it can't come back into the library.", "removed", 409)


def approve(db, admin, key: str) -> int:
    _lock(db)
    row = _component(db, key)
    _not_removed(row)
    if row.status != C.PENDING:
        raise Refused("Only a component waiting in the queue can be approved.", "bad_status", 409)
    same = _duplicate(db, row.name, except_key=key)
    if same:
        raise Refused(f'The library already has "{same["name"]}": merge this into it instead.', "component_exists", 409)
    before = snapshot(row)
    row.status = C.APPROVED
    return _decide(db, admin, key, "approved", before=before, after=snapshot(row))


def merge(db, admin, key: str, into: str) -> int:
    from app.reports.models import ComponentAlias

    _lock(db)
    row = _component(db, key)
    _not_removed(row)
    if row.status != C.PENDING:
        raise Refused("Only a component waiting in the queue can be merged.", "bad_status", 409)
    target = target_info(db, into) if into != key else None
    if target is None:
        raise Refused("Merge it into a library part (a built-in one or an approved one).", "bad_target", 400)
    same = C.live_alias_query(db).filter(ComponentAlias.wording_key == row.wording_key).first()
    if same is not None and same.target_key != into:
        name = (target_info(db, same.target_key) or {}).get("name", same.target_key)
        raise Refused(
            f'"{row.name}" is already an other name of "{name}": merge it into that.', "component_exists", 409
        )
    if same is not None:
        # Already an other name of this target: it is merged, no second one.
        before = snapshot(row)
        row.status = C.MERGED
        return _decide(db, admin, key, "merged", before=before, after=snapshot(row), extra={"into": into})
    alias = ComponentAlias(
        text=row.name,
        wording_key=row.wording_key,
        target_key=into,
        kind="merged",
        source_key=key,
        active=True,
        created_by=admin.id,
        created_at=_now(),
    )
    db.add(alias)
    db.flush()
    before = snapshot(row)
    row.status = C.MERGED
    version = _decide(
        db,
        admin,
        key,
        "merged",
        before=before,
        after=snapshot(row),
        aliases=[(alias.id, False, True)],
        extra={"into": into},
    )
    alias.version_added = version
    return version


def edit(db, admin, key: str, fields: dict) -> int:
    """A pending or approved component's fields (B.6 "Edit fields"): the
    texts checked as a new name is (components.problem), the zone, kind,
    sides and main part as on Add."""
    _lock(db)
    row = _component(db, key)
    if row.status not in (C.PENDING, C.APPROVED):
        raise Refused("Only a waiting or an approved component can be edited.", "bad_status", 409)
    core = library.load_core()
    if row.name == C.REDACTED:
        raise Refused("It was removed for privacy: it can't be edited back.", "removed", 409)
    guard_sets = _guards(db, admin, keys=[key], case_ids=[row.created_case_id], makers=[row.created_by])
    before = snapshot(row)
    changed = []
    if fields.get("name") is not None:
        texts, _, name, _, _ = C.name_texts(fields["name"])
        why = _check(texts, guard_sets)
        if why or not name:
            raise Refused(why or "Type the component's name.", "bad_name", 400)
        if name != row.name:
            same = _duplicate(db, name, except_key=key)
            if same:
                raise Refused(f'The library already has "{same["name"]}".', "component_exists", 409)
            row.name, row.wording_key = name, normalise_item(name)
            changed.append("name")
    for field in ("kind", "side_rule"):
        value = fields.get(field)
        if value is not None and value != getattr(row, field):
            allowed = C.KINDS if field == "kind" else C.SIDE_RULES
            if value not in allowed:
                raise Refused(f"Not a {field.replace('_', ' ')} the library knows.", f"bad_{field}", 400)
            setattr(row, field, value)
            changed.append(field)
    if fields.get("prints_as") is not None or fields.get("prints_as_hatch") is not None:
        w_texts, wording, hatch, _ = C.wording_texts(
            fields.get("prints_as") or row.firm_wording, fields.get("prints_as_hatch"), row.name, row.kind, None
        )
        why = _check(w_texts, guard_sets)
        if why:
            raise Refused("How it prints: " + why[0].lower() + why[1:], "bad_wording", 400)
        hatch = hatch if hatch and hatch != wording else None
        if (wording, hatch) != (row.firm_wording, row.firm_wording_hatch):
            row.firm_wording, row.firm_wording_hatch = wording, hatch
            changed.append("prints_as")
    if "zone" in fields:
        zone = fields.get("zone") or None
        if zone and zone not in C.known_zones(core):
            raise Refused("That isn't a panel on the 3D map.", "bad_zone", 400)
        zones = C.zones_for(zone, row.side_rule)
        if zones != (row.zones or {}):
            row.zones = zones
            changed.append("zone")
    elif "side_rule" in changed:
        first = next((z for z in (row.zones or {}).values() if z), None)
        row.zones = C.zones_for(first, row.side_rule)
    if "parent_key" in fields:
        parent_key = fields.get("parent_key") or None
        if parent_key and not (library.get(parent_key) and "names" in library.get(parent_key)):
            raise Refused('Choose the main part from the list, or "none".', "bad_parent", 400)
        if parent_key != row.parent_key:
            row.parent_key = parent_key
            changed.append("parent")
    redact = bool(fields.get("redact_old"))
    if not changed and not redact:
        raise Refused("Nothing changed.", "no_change", 400)
    zone = next((z for z in (row.zones or {}).values() if z), None)
    row.area = C._zone_area(zone, core) or ((library.get(row.parent_key) or {}).get("area") if row.parent_key else None)
    after = snapshot(row)
    switched = []
    if redact:
        switched, texts, keys, plain = _purge(db, row, everything=False)
        _scrub_derived(db, keys, texts, plain, everything=False)
    return _decide(
        db,
        admin,
        key,
        "edited",
        before=before,
        after=after,
        aliases=switched,
        extra={"fields": changed, "redacted": redact},
        note=" (old text removed for privacy)" if redact else "",
    )


def redact(db, admin, key: str) -> int:
    """Review-3c M5, "remove for privacy" on any component: every text it
    ever had becomes "[removed]" for good, it leaves search (pending ->
    rejected, approved -> retired, its other names off), and a case using it
    prints its own name. The history says only that it was done."""
    _lock(db)
    row = _component(db, key)
    before = snapshot(row)
    row.status = {C.PENDING: C.REJECTED, C.APPROVED: C.RETIRED}.get(row.status, row.status)
    # Every text and other name of it, for good (review-3c-fixes M2), and
    # what was worked out from the cases that saved it (review-3c-privacy M2).
    switched, texts, keys, plain = _purge(db, row, everything=True)
    _scrub_derived(db, keys, texts, plain, everything=True)
    return _decide(
        db,
        admin,
        key,
        "redacted",
        before=before,
        after=snapshot(row),
        aliases=switched,
        note=" (removed for privacy)",
    )


def reject(db, admin, key: str) -> int:
    _lock(db)
    row = _component(db, key)
    if row.status != C.PENDING:
        raise Refused("Only a component waiting in the queue can be rejected.", "bad_status", 409)
    before = snapshot(row)
    row.status = C.REJECTED
    return _decide(db, admin, key, "rejected", before=before, after=snapshot(row))


def retire(db, admin, key: str) -> int:
    _lock(db)
    row = _component(db, key)
    if row.status != C.APPROVED:
        raise Refused("Only an approved component can be retired.", "bad_status", 409)
    from app.reports.models import ComponentAlias

    before = snapshot(row)
    row.status = C.RETIRED
    # Its other names lead nowhere now: off, in the same decision, so a
    # rollback puts them back with it (review-3c M4).
    switched = []
    for alias in db.query(ComponentAlias).filter(ComponentAlias.target_key == key, ComponentAlias.active.is_(True)):
        switched.append((alias.id, True, False))
        alias.active = False
    return _decide(db, admin, key, "retired", before=before, after=snapshot(row), aliases=switched)


def add_alias(db, admin, target_key: str, text: str, kind: str = "synonym") -> int:
    """An other name for a core or an approved component (G11: the core
    takes other names only)."""
    from app.reports.models import ComponentAlias

    _lock(db)
    if target_info(db, target_key) is None:
        raise Refused("Add other names to a library part (a built-in one or an approved one).", "bad_target", 400)
    if kind not in ("synonym", "typo"):
        raise Refused("An other name is a synonym or a typo.", "bad_kind", 400)
    normalised, _ = C.normalise(text)
    from app.reports.models import Component

    learned = db.query(Component).filter(Component.key == target_key).first()
    guard_sets = _guards(
        db,
        admin,
        keys=[target_key] if learned else [],
        case_ids=[learned.created_case_id] if learned else [],
        makers=[learned.created_by] if learned else [],
    )
    why = _check([text, normalised], guard_sets)
    if why:
        raise Refused(why, "bad_name", 400)
    same = _duplicate(db, normalised)
    if same:
        raise Refused(f'The library already has "{same["name"]}" by that name.', "component_exists", 409)
    alias = ComponentAlias(
        text=normalised,
        wording_key=normalise_item(normalised),
        target_key=target_key,
        kind=kind,
        active=True,
        created_by=admin.id,
        created_at=_now(),
    )
    db.add(alias)
    db.flush()
    version = _decide(db, admin, target_key, "alias_added", aliases=[(alias.id, False, True)])
    alias.version_added = version
    return version


def redact_alias(db, admin, alias_id: int) -> int:
    """Review-3c-privacy M1: one other name removed for privacy -- its text
    "[removed]" for good (no rollback switches it back on), and, for a
    merge's other name, the merged component's own texts too; out of what
    was worked out from the cases that printed it."""
    from app.reports.models import Component, ComponentAlias

    _lock(db)
    alias = db.get(ComponentAlias, alias_id)
    if alias is None or alias.text == C.REDACTED:
        raise Refused("That other name isn't in the library (or was removed already).", "unknown_alias", 404)
    texts, keys, plain = [alias.text], {alias.target_key}, set()
    switched = [(alias.id, alias.active, False)]
    alias.text, alias.wording_key, alias.active = C.REDACTED, "", False
    source = db.query(Component).filter(Component.key == alias.source_key).first() if alias.source_key else None
    if source is not None:
        more, source_texts, more_keys, plain = _purge(db, source, everything=True)
        switched += [m for m in more if m[0] not in {x[0] for x in switched}]
        texts += source_texts
        keys |= more_keys
    _scrub_derived(db, keys, texts, plain, everything=False)
    return _decide(
        db, admin, alias.target_key, "alias_redacted", aliases=switched, note=" (an other name removed for privacy)"
    )


def remove_alias(db, admin, alias_id: int) -> int:
    from app.reports.models import ComponentAlias

    _lock(db)
    alias = db.get(ComponentAlias, alias_id)
    if alias is None or not alias.active:
        raise Refused("That other name isn't in the library.", "unknown_alias", 404)
    alias.active = False
    return _decide(db, admin, alias.target_key, "alias_removed", aliases=[(alias.id, True, False)])


def current_version(db) -> int:
    from app.reports.models import QueueDecision

    return int(db.query(func.max(QueueDecision.version)).scalar() or 0)


def admin_version(db) -> int:
    """The latest ADMIN decision's version (a person's Add or a case's move
    changes nothing a rollback undoes): what the stale-page guard compares
    (review-3c-fixes L3)."""
    from app.reports.models import QueueDecision

    return int(db.query(func.max(QueueDecision.version)).filter(QueueDecision.action.in_(ACTIONS)).scalar() or 0)


def rollback(db, admin, version: int, expected_latest: int | None = None) -> dict:
    """Puts every component and other name an admin decision changed after
    `version` back as it was then (D.3), each change a "rolled_back"
    decision. {"version": the new latest, "changed": how many}.

    Refused when the library moved since the page was loaded
    (`expected_latest`, review-3c L6). A text removed for privacy stays
    removed (M5); a component or other name that went with a deleted case
    stays gone (M1); one put back to waiting or rejected whose case is gone
    moves to a case using it, or goes (L2)."""
    from app.reports.models import ComponentAlias, QueueDecision, Report

    _lock(db)
    latest = current_version(db)
    if expected_latest is not None and expected_latest != admin_version(db):
        raise Refused(
            f"An admin changed the library since this page was loaded (now version {admin_version(db)}). "
            "Reload, then roll back.",
            "stale_page",
            409,
        )
    if not 0 <= version < latest:
        raise Refused(f"Roll back to a version between 0 and {latest - 1}.", "bad_version", 400)
    later = db.query(QueueDecision).filter(QueueDecision.version > version).order_by(QueueDecision.version.asc()).all()
    comp_target: dict[str, dict] = {}
    alias_target: dict[int, bool] = {}
    for d in later:
        detail = d.detail or {}
        if d.action in ACTIONS and detail.get("before") and d.component_key not in comp_target:
            comp_target[d.component_key] = detail["before"]
        for alias_id, was, _ in detail.get("aliases") or []:
            alias_target.setdefault(int(alias_id), bool(was))
    changed = skipped = 0
    for key, target in comp_target.items():
        try:
            row = _component(db, key)
        except Refused:
            skipped += 1  # it went with its deleted case (PDPA): never back
            continue
        current = snapshot(row)
        if current != target:
            _restore(row, target)
            _decide(db, admin, key, "rolled_back", before=current, after=snapshot(row), extra={"to_version": version})
            changed += 1
            gone = row.created_case_id and db.get(Report, row.created_case_id) is None
            if row.status in (C.PENDING, C.REJECTED) and gone:
                C.settle(db, row, row.created_case_id)
    for alias_id, active in alias_target.items():
        alias = db.get(ComponentAlias, alias_id)
        if alias is None:
            skipped += 1
            continue
        if alias.text == C.REDACTED:
            continue
        if alias is not None and alias.active != active:
            alias.active = active
            _decide(
                db,
                admin,
                alias.target_key,
                "rolled_back",
                aliases=[(alias.id, not active, active)],
                extra={"to_version": version},
            )
            changed += 1
    return {"version": current_version(db), "changed": changed, "skipped": skipped}


# ------------------------------------------------------------ the queue page


def _uses(db, keys) -> dict[str, list[dict]]:
    """{key: the cases carrying it} -- id, Our Ref, filed or a draft,
    signed off, make, owner -- from one read of the cases that hold any."""
    from app.reports.models import Report

    keys = set(keys)
    out: dict[str, list[dict]] = {k: [] for k in keys}
    if not keys:
        return out
    rows = db.query(Report.id, Report.status, Report.owner_id, Report.data).filter(
        cast(Report.data, String).like('%"component_key"%')
    )
    for case_id, status, owner_id, data in rows:
        data = data if isinstance(data, dict) else {}
        for key in set(C.keys_on(data)) & keys:
            out[key].append(
                {
                    "id": case_id,
                    "our_ref": data.get("report_id"),
                    "draft": status == "intake",
                    "signed_off": status == "Signed Off" or (data.get("sign_off") or {}).get("status") == "Signed Off",
                    "make": (data.get("vehicle_info") or {}).get("make"),
                    "owner_id": owner_id,
                    "revs": sorted(
                        {
                            C.row_rev(it)
                            for it in data.get("damage_summary") or []
                            if isinstance(it, dict) and it.get("component_key") == key
                        }
                    ),
                }
            )
    return out


def overview(db) -> dict:
    """GET /admin/components: the queue grouped by wording, with each
    component's uses and what it is close to; the library's approved ones
    and the rest; the other names; the versions (newest first); the core
    parts to merge into."""
    from app.reports.models import Component, ComponentAlias, QueueDecision, User

    rows = db.query(Component).order_by(Component.created_at.asc(), Component.id.asc()).all()
    uses = _uses(db, [r.key for r in rows])
    users = {u.id: u for u in db.query(User)}

    def staff(user) -> bool:
        return bool(user and (user.role == "admin" or user.sees_all_cases or user.may_sign_off))

    def entry(row) -> dict:
        cases = uses.get(row.key, [])
        maker = users.get(row.created_by)
        return {
            **C.info(row),
            "maker": maker.name if maker else None,
            "maker_staff": staff(maker),
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "cases": [{k: v for k, v in c.items() if k not in ("owner_id", "revs")} for c in cases],
            "uses": len(cases),
            "people": len({c["owner_id"] for c in cases if c["owner_id"]}),
            "makes": sorted({c["make"] for c in cases if c["make"]}),
            "close": C.existing(row.name) or None,
        }

    pending = [entry(r) for r in rows if r.status == C.PENDING]
    groups: dict[str, list[str]] = {}
    for item in pending:
        groups.setdefault(normalise_item(item["name"]), []).append(item["key"])
    merged = merged_targets(db, [r.key for r in rows if r.status == C.MERGED])
    aliases = db.query(ComponentAlias).order_by(ComponentAlias.id.desc()).all()
    decisions = db.query(QueueDecision).order_by(QueueDecision.version.desc()).limit(200).all()
    names = {r.key: r.name for r in rows}
    core = library.load_core()
    names.update({c["key"]: c["name"] for c in core["components"]})
    return {
        "version": current_version(db),
        "admin_version": admin_version(db),
        "pending": pending,
        "groups": [keys for keys in groups.values()],
        "approved": [entry(r) for r in rows if r.status == C.APPROVED and r.name != C.REDACTED],
        # Review-3c-fixes M3: removed for privacy (wholly, or an old text of
        # it) but still printed on cases that saved it -- each to fix by hand.
        "removed": [item for item in (_removed_entry(r, entry(r), uses.get(r.key, [])) for r in rows) if item],
        "others": [
            {**entry(r), "merged_into": merged.get(r.key)}
            for r in rows
            if r.status in (C.MERGED, C.REJECTED, C.RETIRED)
        ],
        "aliases": [
            {
                "id": a.id,
                "text": a.text,
                "target_key": a.target_key,
                "target": names.get(a.target_key),
                "kind": a.kind,
                "active": a.active,
                "version": a.version_added,
            }
            for a in aliases
        ],
        "decisions": [
            {
                "version": d.version,
                "action": d.action,
                "component_key": d.component_key,
                "component": names.get(d.component_key),
                "by": (users.get(d.decided_by).name if users.get(d.decided_by) else None),
                "at": d.decided_at.isoformat() if d.decided_at else None,
                "to_version": (d.detail or {}).get("to_version"),
                "reversible": d.action in ACTIONS,
            }
            for d in decisions
        ],
        "core": [
            {"key": c["key"], "name": c["name"], "kind": c.get("kind"), "area": c.get("area")}
            for c in core["components"]
        ],
    }


def _removed_entry(row, item: dict, cases: list[dict]) -> dict | None:
    """The queue's "Removed for privacy" line for a component: wholly removed
    (whatever its status, even with no case -- review-3c-privacy L2), or with
    old texts removed and cases whose rows still print one of those (only
    those cases, L1). None otherwise."""
    texts, _ = C.texts_of(row)
    gone = {i for i, t in enumerate(texts) if t.get("name") == C.REDACTED}
    if row.name == C.REDACTED:
        return item
    printing = [c for c in cases if gone & set(c.get("revs") or [])]
    if not printing:
        return None
    ids = {c["id"] for c in printing}
    return {**item, "cases": [c for c in item["cases"] if c["id"] in ids], "uses": len(ids)}


def search_set(db) -> dict:
    """The library as everyone's search sees it (approved components and
    active other names), for comparing versions."""
    lib = C.library_learned(db)
    return {
        "learned": sorted((c["key"], c["name"], c["firm_wording"], c["status"]) for c in lib["learned"]),
        "aliases": sorted((a["text"], a["target_key"]) for a in lib["aliases"]),
    }
