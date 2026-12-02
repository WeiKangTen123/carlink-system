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

# Review-3c-collateral-2 (the coordinator's design, 3 Dec 2026): a removal
# for privacy clears by itself only the EXACT removed wordings, and only in
# the part's own cases; an exact copy anywhere else is listed for the admin
# to clear or keep (component_copies). No guess at which words are a name.
COPY_KINDS = ("line", "price", "shared_price", "observation", "history")


def _flat(text) -> str:
    """A wording compared as the admin reads it: any case, spacing or
    punctuation ("Aminah-Mudflap" is "aminah mudflap")."""
    import re

    return " ".join(re.findall(r"[^\W_]+", str(text or "").casefold()))


def _fingerprint(value) -> str:
    """A short hash of a copy's field, to clear it only if unchanged."""
    import hashlib

    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:16]


class _Matcher:
    """The removed texts as whole phrases, any case, spacing or punctuation
    (components.phrase_pattern) -- never one inside a kept text ("Spoiler
    lip" removed, "Rear spoiler lip" kept: the kept one stays whole)."""

    def __init__(self, removed, kept=()):
        kept = [t for t in kept if t and t != C.REDACTED]
        kept_flat = {_flat(t) for t in kept}
        self.removed = sorted(
            {t for t in removed if t and t != C.REDACTED and _flat(t) and _flat(t) not in kept_flat}, key=len
        )
        self.removed_flat = {_flat(t) for t in self.removed}
        self.pattern = C.phrase_pattern(self.removed + kept) if self.removed else None

    def spans(self, value) -> list[list[int]]:
        if self.pattern is None or not value:
            return []
        return [[m.start(), m.end()] for m in self.pattern.finditer(value) if _flat(m.group(0)) in self.removed_flat]

    @staticmethod
    def cut(value: str, spans) -> str:
        for start, end in sorted(spans, reverse=True):
            value = value[:start] + C.REDACTED + value[end:]
        return value

    def sub(self, value):
        """A string, or a JSON value's strings, with the removed phrases cut."""
        if isinstance(value, str):
            spans = self.spans(value)
            return self.cut(value, spans) if spans else value
        if isinstance(value, list):
            return [self.sub(v) for v in value]
        if isinstance(value, dict):
            return {k: self.sub(v) for k, v in value.items()}
        return value


def _purge(db, row, *, everything: bool, seen: set | None = None, also=()) -> tuple[list, list, list, set]:
    """Review-3c M5, review-3c-privacy M1, review-3c-collateral(-2) L1,
    review-3c-copies H1: the texts a component had replaced by "[removed]"
    for good -- every earlier one (or every one, `everything`) in its
    text_history -- with its other names, so no rollback can put any back:
      - everything (remove for privacy): every other name of it (pointing
        at it, admin-added or a merge's, and its own merge name), and the
        components merged into it, whole;
      - an edit: an other name the admin ticked (`also`), and an admin's
        synonym or typo worded as one of the old NAMES; a merge's other
        name only when ticked. Nothing else.
    Returns (other-name switches for the decision, the texts the admin
    chose -- the part's own removed texts and the other names taken with
    them; their exact wording is cleared in the part's own cases --, the
    texts only pulled in -- its other names on a removal, the merged
    components' texts: listed, never cleared by themselves --, the
    component keys touched)."""
    from sqlalchemy import or_

    from app.reports.models import Component, ComponentAlias

    seen = seen if seen is not None else set()
    seen.add(row.key)
    current = _texts(row)
    history = list(row.text_history or [])
    revisions = [t for t in history + ([current] if everything else []) if everything or t != current]
    chosen = [t.get(f) for t in revisions for f in _FIELDS]
    pulled: list[str] = []
    row.text_history = [dict(_REDACTED_TEXTS) if everything or texts != current else texts for texts in history]
    if everything:
        for f, value in _REDACTED_TEXTS.items():
            setattr(row, f, value)
    kept = {normalise_item(current.get("name") or "")}
    old_names = {normalise_item(t.get("name") or "") for t in revisions} - kept - {""}
    switched, keys = [], {row.key}
    aliases = db.query(ComponentAlias).filter(
        or_(ComponentAlias.source_key == row.key, ComponentAlias.target_key == row.key)
    )
    for alias in aliases.all():
        if alias.text == C.REDACTED:
            continue
        if everything:
            # Its own merge name (it was merged into another) is its name.
            (chosen if alias.source_key == row.key else pulled).append(alias.text)
        elif alias.id in also or (alias.kind != "merged" and normalise_item(alias.text) in old_names):
            chosen.append(alias.text)
        else:
            continue
        switched.append((alias.id, alias.active, False))
        alias.text, alias.wording_key, alias.active = C.REDACTED, "", False
        if alias.target_key == row.key and alias.source_key and alias.source_key not in seen:
            source = db.query(Component).filter(Component.key == alias.source_key).first()
            if source is not None:
                more, more_chosen, more_pulled, more_keys = _purge(db, source, everything=True, seen=seen)
                switched += [m for m in more if m[0] not in {x[0] for x in switched}]
                pulled += more_chosen + more_pulled
                keys |= more_keys

    def clean(texts):
        return [t for t in texts if t and t != C.REDACTED]

    return switched, clean(chosen), clean(pulled), keys


def _family(db, row, seen: set | None = None) -> tuple[set[str], set[str]]:
    """Every text a component and its other names have, and the components
    merged into it (read only): what a removal may take, searched for
    before the write lock is taken."""
    from sqlalchemy import or_

    from app.reports.models import Component, ComponentAlias

    seen = seen if seen is not None else set()
    seen.add(row.key)
    texts = {t.get(f) for t in list(row.text_history or []) + [_texts(row)] for f in _FIELDS}
    keys = {row.key}
    for alias in db.query(ComponentAlias).filter(
        or_(ComponentAlias.source_key == row.key, ComponentAlias.target_key == row.key)
    ):
        texts.add(alias.text)
        if alias.target_key == row.key and alias.source_key and alias.source_key not in seen:
            source = db.query(Component).filter(Component.key == alias.source_key).first()
            if source is not None:
                more, more_keys = _family(db, source, seen)
                texts |= more
                keys |= more_keys
    return {t for t in texts if t and t != C.REDACTED}, keys


def _like(column, text: str):
    """SQL: the column holds the text's words in order, anything between
    (a whole-phrase LIKE: never single words -- review-3c-collateral-2 L1);
    the exact match is made after, in Python. Words are letters and digits
    only, so nothing needs escaping."""
    import re

    return column.ilike("%" + "%".join(re.findall(r"[^\W_]+", str(text))) + "%")


def _candidates(db, texts, own_keys) -> dict:
    """The rows that may hold one of these texts, read before the write
    lock: {"own": the removed part's OWN cases -- carrying its key now, or
    observed with it (review-3c-copies H1: never a merged part's or a
    merge target's) --, kind: row ids}."""
    from sqlalchemy import or_

    from app.parts.learn import LEARNED_PREFIX
    from app.reports.models import AuditEntry, BookPrice, PartObservation, PastAnnexLine, UserPrice

    texts = sorted({t for t in texts if t and t != C.REDACTED and _flat(t)})
    forms = sorted({normalise_item(t) for t in texts} - {""})
    own_keys = list(own_keys)
    own = {c["id"] for cases in _uses(db, own_keys).values() for c in cases}
    own |= {r for (r,) in db.query(PartObservation.report_id).filter(PartObservation.component_key.in_(own_keys))}
    out = {"own": own, **{kind: set() for kind in COPY_KINDS}}
    if not texts:
        return out
    raw, norm = _Matcher(texts), _Matcher(forms)

    def ids(model, column, values, matcher, *more):
        """The rows whose field holds one of them as a whole phrase: the
        LIKE narrows, the exact match is made here -- before the lock."""
        query = db.query(model.id, column).filter(or_(*(_like(column, v) for v in values)), *more)
        return {i for i, value in query.yield_per(1000) if matcher.spans(value)}

    out["line"] = ids(PastAnnexLine, PastAnnexLine.item, texts, raw, PastAnnexLine.case_ref.startswith(LEARNED_PREFIX))
    out["price"] = ids(UserPrice, UserPrice.wording, texts, raw)
    out["shared_price"] = ids(BookPrice, BookPrice.wording, texts, raw)
    out["observation"] = ids(PartObservation, PartObservation.other_name, forms, norm) if forms else set()
    out["observation"] |= {
        i for (i,) in db.query(PartObservation.id).filter(PartObservation.component_key.in_(own_keys))
    }
    out["history"] = ids(AuditEntry, AuditEntry.detail, texts, raw)
    return out


def _search_first(db, texts, own_keys) -> tuple[dict, set[str], set[str]]:
    """The search, outside the write lock (review-3c-collateral-2 L1): its
    read transaction ends here, so the decision takes the lock afresh."""
    cands = _candidates(db, texts, own_keys)
    db.rollback()
    return cands, set(texts), set(own_keys)


def _cut_history(db, entry, spans, *, skip_id: int | None = None) -> None:
    """Cuts these spans of a history entry to "[removed]", and moves the
    other open lists' spans in it to the new text, so a second removal's
    list still clears its own phrase (review-3c-copies L3)."""
    from app.reports.models import ComponentCopy

    old = entry.detail or ""
    new = _Matcher.cut(old, spans)
    entry.detail = new
    cuts = sorted(spans)
    others = db.query(ComponentCopy).filter(
        ComponentCopy.kind == "history",
        ComponentCopy.ref == str(entry.id),
        ComponentCopy.status == "open",
        ComponentCopy.fingerprint == _fingerprint(old),
    )
    for other in others:
        if other.id == skip_id:
            continue
        moved = []
        for start, end in other.spans or []:
            if any(start < ce and cs < end for cs, ce in cuts):
                continue  # already cut
            shift = sum(len(C.REDACTED) - (ce - cs) for cs, ce in cuts if ce <= start)
            moved.append([start + shift, end + shift])
        if moved:
            other.spans, other.fingerprint = moved, _fingerprint(new)
        else:
            other.status, other.spans, other.fingerprint, other.decided_at = "changed", None, None, _now()


def _clear_own_and_list(db, searched, version: int, key: str, chosen, pulled, kept, own_keys, everything: bool):
    """After a removal, under the write lock, row by row of what the search
    found (review-3c-collateral-2, review-3c-copies):
      - in the removed part's OWN cases (carrying its own key, or observed
        with it -- never a merged part's or a merge target's), only what IS
        exactly a text the admin chose (`chosen`; any case, spacing or
        punctuation) is cleared by itself: a learned line or a remembered
        price last set there worded exactly so (deleted), an observation
        named exactly so (the part's own rows: all on a removal), and the
        phrase in their history entries and AI accuracy rows;
      - everything else that holds a removed text as a whole phrase -- in
        any case, its own included (a line "Wind deflector clip"), and the
        texts only pulled in from merged parts or other names (`pulled`) --
        is listed for the admin (component_copies), to clear or keep.
    Nothing that only shares a word with a removed text is touched."""
    from app.parts.learn import case_ref
    from app.reports.models import (
        AiAccuracy,
        AuditEntry,
        BookPrice,
        ComponentCopy,
        PartObservation,
        PastAnnexLine,
        UserPrice,
    )
    from app.reports.observations import scrub_words

    cands, texts0, own0 = searched
    removed = [t for t in list(chosen) + list(pulled) if t and t != C.REDACTED]
    if set(removed) - texts0 or set(own_keys) - own0:
        # Something changed between the search and the lock: search again
        # (rare; under the lock).
        more = _candidates(db, set(removed) | texts0, set(own_keys))
        cands = {k: set(cands.get(k, set())) | set(v) for k, v in more.items()}
        cands["own"] = more["own"]
    raw = _Matcher(removed, kept)
    if not raw.removed:
        return
    mine = _Matcher(chosen, kept)
    norm = _Matcher({normalise_item(t) for t in raw.removed}, {normalise_item(t) for t in kept})
    kept_forms = {normalise_item(t) for t in kept if t}
    chosen_forms = {normalise_item(t) for t in mine.removed} - kept_forms - {""}
    # The part's own observation rows keep its typed name normalised and
    # scrubbed (observations.scrub_words): those forms, on its own rows only.
    own_names = chosen_forms | ({scrub_words(t) for t in mine.removed} - kept_forms - {None, ""})
    own = cands["own"]
    own_refs = {case_ref(i) for i in own}
    copies: list[tuple[str, int, str, list | None]] = []

    def rows(model, kind):
        ids = sorted(cands.get(kind) or [])
        for start in range(0, len(ids), 500):
            yield from db.query(model).filter(model.id.in_(ids[start:start + 500]))

    for line in rows(PastAnnexLine, "line"):
        if not raw.spans(line.item):
            continue
        if line.case_ref in own_refs and _flat(line.item) in mine.removed_flat:
            db.delete(line)
        else:
            copies.append(("line", line.id, line.item, None))
    for price in rows(UserPrice, "price"):
        if not raw.spans(price.wording):
            continue
        if price.last_case_id in own and _flat(price.wording) in mine.removed_flat:
            db.delete(price)
        else:
            copies.append(("price", price.id, price.wording, None))
    for book in rows(BookPrice, "shared_price"):
        if book.wording != C.REDACTED and raw.spans(book.wording):
            copies.append(("shared_price", book.id, book.wording, None))
    for obs in rows(PartObservation, "observation"):
        if obs.other_name in (None, C.REDACTED):
            continue
        in_own = obs.report_id in own
        if in_own and obs.component_key in own_keys and (everything or obs.other_name in own_names):
            obs.other_name = C.REDACTED
        elif not norm.spans(obs.other_name):
            continue
        elif in_own and obs.other_name in chosen_forms:
            obs.other_name = C.REDACTED
        else:
            copies.append(("observation", obs.id, obs.other_name, None))
    for entry in rows(AuditEntry, "history"):
        if entry.report_id in own:
            spans = mine.spans(entry.detail)
            if spans:
                _cut_history(db, entry, spans)
        spans = raw.spans(entry.detail)
        if spans:
            copies.append(("history", entry.id, entry.detail, spans))
    for row in db.query(AiAccuracy).filter(AiAccuracy.report_id.in_(sorted(own))) if own else []:
        cleaned = mine.sub(row.metrics)
        if cleaned != row.metrics:
            row.metrics = cleaned
    for kind, ref, value, spans in copies:
        db.add(ComponentCopy(
            version=version, component_key=key, kind=kind, ref=str(ref), fingerprint=_fingerprint(value),
            spans=spans, status="open",
        ))


def _copy_record(db, found):
    """(the row a listed copy is in, its text field's name), or (None, None)."""
    from app.reports.models import AuditEntry, BookPrice, PartObservation, PastAnnexLine, UserPrice

    model, field = {
        "line": (PastAnnexLine, "item"),
        "price": (UserPrice, "wording"),
        "shared_price": (BookPrice, "wording"),
        "observation": (PartObservation, "other_name"),
        "history": (AuditEntry, "detail"),
    }.get(found.kind, (None, None))
    if model is None or not str(found.ref).isdigit():
        return None, None
    record = db.get(model, int(found.ref))
    if record is None or _fingerprint(getattr(record, field)) != found.fingerprint:
        return None, None
    return record, field


def _open_copies(db, users: dict) -> list[dict]:
    """The "Copies found elsewhere" lists, one per removal: each exact copy
    still as it was found, with where it is."""
    from app.parts.learn import LEARNED_PREFIX
    from app.reports.models import ComponentCopy, Report

    groups: dict[int, dict] = {}
    copies = db.query(ComponentCopy).filter(ComponentCopy.status == "open").order_by(
        ComponentCopy.version.asc(), ComponentCopy.id.asc()
    )
    for found in copies:
        record, field = _copy_record(db, found)
        group = groups.setdefault(found.version, {"version": found.version, "component_key": found.component_key,
                                                 "items": [], "gone": 0})
        if record is None:
            group["gone"] += 1  # changed or deleted since: it will not be touched
            continue
        case_id = None
        if found.kind == "line":
            case_id = record.case_ref[len(LEARNED_PREFIX):] if record.case_ref.startswith(LEARNED_PREFIX) else None
            where = f"learned line · {record.make} {record.model}"
        elif found.kind == "price":
            who = users.get(record.user_id)
            case_id = record.last_case_id
            where = f"{who.name if who else 'someone'}'s remembered price · {record.make} {record.model_key}"
        elif found.kind == "shared_price":
            where = f"shared price · {record.make} {record.model_key}" + ("" if record.active else " (off)")
        elif found.kind == "observation":
            case_id = record.report_id
            where = "part observation"
        else:
            case_id = record.report_id
            where = "history entry" if case_id else "history entry (not tied to a case)"
        report = db.get(Report, case_id) if case_id else None
        group["items"].append({
            "id": found.id,
            "kind": found.kind,
            "text": getattr(record, field),
            "where": where,
            "case_id": case_id if report is not None else None,
            "our_ref": ((report.data or {}).get("report_id") if report is not None else None),
            "draft": bool(report is not None and report.status == "intake"),
        })
    return list(groups.values())


def clear_copies(db, admin, version: int, ids) -> int:
    """Review-3c-collateral-2: "Clear selected" on a removal's "Copies found
    elsewhere" list. The ticked copies are cleared for good (a line or a
    remembered price deleted; a shared price "[removed]" and switched off;
    an observation's name or the phrase in a history entry "[removed]"),
    each only if unchanged since it was found; the rest are kept as they
    are, and the list closes. A version-log entry and a history entry with
    counts only."""
    from app.reports.models import ComponentCopy

    _lock(db)
    copies = (
        db.query(ComponentCopy)
        .filter(ComponentCopy.version == version, ComponentCopy.status == "open")
        .order_by(ComponentCopy.id.asc())
        .all()
    )
    if not copies:
        raise Refused("No copies from that removal are waiting.", "no_copies", 404)
    wanted = {int(i) for i in ids}
    if wanted - {c.id for c in copies}:
        raise Refused("Choose copies from the list.", "unknown_copy", 400)
    cleared = kept = skipped = 0
    for found in copies:
        if found.id in wanted:
            record, field = _copy_record(db, found)
            if record is None:
                found.status = "changed"
                skipped += 1
            else:
                if found.kind in ("line", "price"):
                    db.delete(record)
                elif found.kind == "shared_price":
                    record.item_key, record.wording, record.active = C.REDACTED, C.REDACTED, False
                elif found.kind == "observation":
                    record.other_name = C.REDACTED
                else:
                    _cut_history(db, record, found.spans or [], skip_id=found.id)
                found.status = "cleared"
                cleared += 1
        else:
            found.status = "kept"
            kept += 1
        found.fingerprint, found.spans, found.decided_at = None, None, _now()
    return _decide(
        db,
        admin,
        copies[0].component_key,
        "copies_cleared",
        extra={"of_version": version, "cleared": cleared, "kept": kept, "skipped": skipped},
        note=f" ({cleared} copies cleared, {kept} kept, {skipped} changed since)",
    )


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
    sides and main part as on Add.

    With the privacy tick (redact_old) the earlier texts go for good, with
    the other names worded as one of them and those ticked
    (redact_aliases); their exact wording is cleared in the part's own
    cases and its copies elsewhere listed (_clear_own_and_list)."""
    searched = None
    if fields.get("redact_old"):
        texts, _ = _family(db, _component(db, key))
        searched = _search_first(db, texts, {key})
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
    switched, chosen, pulled = [], [], []
    if redact:
        from app.reports.models import ComponentAlias

        also = {int(i) for i in fields.get("redact_aliases") or []}
        mine = {a.id for a in db.query(ComponentAlias).filter(ComponentAlias.target_key == key)}
        if also - mine:
            raise Refused("Tick other names of this part only.", "unknown_alias", 400)
        switched, chosen, pulled, _ = _purge(db, row, everything=False, also=also)
    version = _decide(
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
    if redact:
        _clear_own_and_list(db, searched, version, key, chosen, pulled, _kept_texts(db, [key]), {key}, everything=False)
    return version


def redact(db, admin, key: str) -> int:
    """Review-3c M5, "remove for privacy" on any component: every text it
    ever had becomes "[removed]" for good, it leaves search (pending ->
    rejected, approved -> retired, its other names off), and a case using it
    prints its own name. The history says only that it was done."""
    texts, _ = _family(db, _component(db, key))
    searched = _search_first(db, texts, {key})
    _lock(db)
    row = _component(db, key)
    before = snapshot(row)
    row.status = {C.PENDING: C.REJECTED, C.APPROVED: C.RETIRED}.get(row.status, row.status)
    # Every text and other name of it, for good (review-3c-fixes M2); their
    # exact wording out of its own cases, copies elsewhere listed
    # (review-3c-collateral-2).
    switched, chosen, pulled, _ = _purge(db, row, everything=True)
    version = _decide(
        db,
        admin,
        key,
        "redacted",
        before=before,
        after=snapshot(row),
        aliases=switched,
        note=" (removed for privacy)",
    )
    _clear_own_and_list(db, searched, version, key, chosen, pulled, [], {key}, everything=True)
    return version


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

    alias = db.get(ComponentAlias, alias_id)
    if alias is None or alias.text == C.REDACTED:
        raise Refused("That other name isn't in the library (or was removed already).", "unknown_alias", 404)
    # Its own cases (review-3c-copies H1): a merge's other name is the
    # merged part being removed -- its cases, never the target's.
    texts, own = {alias.text}, {alias.source_key or alias.target_key}
    source = db.query(Component).filter(Component.key == alias.source_key).first() if alias.source_key else None
    if source is not None:
        texts |= _family(db, source)[0]
    searched = _search_first(db, texts, own)
    _lock(db)
    alias = db.get(ComponentAlias, alias_id)
    if alias is None or alias.text == C.REDACTED:
        raise Refused("That other name isn't in the library (or was removed already).", "unknown_alias", 404)
    chosen, pulled, own = [alias.text], [], {alias.source_key or alias.target_key}
    switched = [(alias.id, alias.active, False)]
    alias.text, alias.wording_key, alias.active = C.REDACTED, "", False
    source = db.query(Component).filter(Component.key == alias.source_key).first() if alias.source_key else None
    if source is not None:
        # The merged part goes whole; only the other name's own text is
        # cleared by itself, the rest of its texts are listed.
        more, more_chosen, more_pulled, _ = _purge(db, source, everything=True)
        switched += [m for m in more if m[0] not in {x[0] for x in switched}]
        pulled += [t for t in more_chosen + more_pulled if _flat(t) != _flat(chosen[0])]
    version = _decide(
        db, admin, alias.target_key, "alias_redacted", aliases=switched, note=" (an other name removed for privacy)"
    )
    _clear_own_and_list(
        db, searched, version, alias.target_key, chosen, pulled, _kept_texts(db, [alias.target_key]), own,
        everything=False,
    )
    return version


def _kept_texts(db, keys) -> list[str]:
    """What stays of these components after an edit or an other name's
    removal: their current texts and active other names."""
    from app.reports.models import Component, ComponentAlias

    out = [getattr(r, f) for r in db.query(Component).filter(Component.key.in_(list(keys))) for f in _FIELDS]
    aliases = db.query(ComponentAlias).filter(ComponentAlias.target_key.in_(list(keys)), ComponentAlias.active)
    out += [a.text for a in aliases]
    return [t for t in out if t and t != C.REDACTED]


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
        # Review-3c-collateral-2: each removal's exact copies outside the
        # part's own cases, for the admin to clear or keep.
        "copies": _open_copies(db, users),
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
