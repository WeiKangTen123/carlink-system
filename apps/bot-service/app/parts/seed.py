"""Step 3D, "Seed from the price book" (plans/2026-11-23-report-and-parts/
L-library-cycle.md F 3D, decision G8, C.4, D.6, H "Admin load"). Admins
only (app/api/component_queue.py). No AI call, and nothing here reaches the
AI: a seeded component is data people see, exactly as an approved one
(the rule: what the AI sees is code).

The seed view shows the price book's wording keys (history.normalise_item;
about 146 on the firm's own list) grouped by the main part they belong to,
as library.seed_fittings already makes them from the imported reports: a
generic name (no side, quantity, number, make or model), small fitting or
part, LH / RH, and the other spellings the reports used. The admin unticks
or edits items, then approves a group with one click. Each item approved is
one new APPROVED component, source "seed", with the other spellings the
admin ticked as its other names (kind "wording") -- through the 3C
machinery: one queue_decisions row "seeded" (the next library version) and
a history entry each, no text in either; a rollback past it takes it and
its other names out of search (its "before" is retired), and after it the
admin edits, retires, removes for privacy, merges pending parts into it and
adds other names to it as to any approved component.

The rules:
  - Idempotent: an item is known by a fingerprint of its wording key
    (seed_id: a hash, never the text, kept in its "seeded" decision), so
    seeding a group twice adds nothing, and an item seeded once is never
    offered again, whatever became of it (an admin's later rename, retire,
    rollback or removal for privacy); one the library already has (a core
    part, an approved component, a live other name) is not offered either.
  - Never evidence: source "seed" (components.counts_as_evidence): the
    imported reports are the 4 practice cases (C.4's fair-test trap, D.6
    "Leakage"), so a seed never counts toward any learning or promotion
    threshold, nor does the number of reports it came from.
  - Names pass 3B's checks (components.problem: no plate, VIN, e-mail,
    title or person's name, no 3-digit run) with the admin's own guard set,
    and no make or model name -- the code's and every make and model the
    price book holds (library._banned_words) -- in the name, how it prints
    or an other name.
  - Only the imported reports' lines: never a Carlink case's learned lines
    (a real case's new wording comes in by 3B and the queue).
  - Prices and the price book are never touched: past_annex_lines,
    user_prices and book_prices (and their stored keys) are only read.
  - A seed belongs to no case: deleting a case never touches one
    (components.forget_case takes pending and rejected ones of that case).
"""

from __future__ import annotations

import hashlib
import re

from app.parts import component_queue as Q
from app.parts import components as C
from app.parts import library
from app.parts.history import _COMMON_WORDS, is_learned, normalise_item

Refused = C.Refused

SEEDED = "seeded"
# Items no family rule places: a group of their own.
UNPLACED = "unplaced"
UNPLACED_NAME = "Not placed yet"
NEW, DONE, IN_LIBRARY = "new", "seeded", "in_library"


def seed_id(wording_key: str) -> str:
    """An item's id: a short fingerprint of its wording key, never the text
    (the seeded decision keeps it, as component_copies keep a hash)."""
    return hashlib.sha256(f"seed:{wording_key}".encode("utf-8")).hexdigest()[:16]


def imported_lines(db) -> list:
    """The price book's lines from the firm's imported reports only -- never
    a Carlink case's learned lines (history.is_learned, origin "carlink")."""
    from app.reports.models import PastAnnexLine

    return [
        ln
        for ln in db.query(PastAnnexLine).order_by(PastAnnexLine.id.asc())
        if not is_learned(ln.case_ref) and getattr(ln, "origin", None) != "carlink"
    ]


def seeded_map(db) -> dict[str, str]:
    """{seed id: the component key its "seeded" decision made}."""
    from app.reports.models import QueueDecision

    out: dict[str, str] = {}
    rows = db.query(QueueDecision.component_key, QueueDecision.detail).filter(QueueDecision.action == SEEDED)
    for key, detail in rows.order_by(QueueDecision.version.asc()):
        sid = (detail or {}).get("seed")
        if isinstance(sid, str) and sid:
            out.setdefault(sid, key)
    return out


# ------------------------------------------------------------ checks


_WORDS = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_PIECES = re.compile(r"[A-Za-z0-9]+")


def model_problem(texts, banned: set[str]) -> str | None:
    """A make or model name in any of the texts, as 3B's check reads one
    (components._privacy_problem): every make and model the price book
    holds and the code knows. None when there is none."""
    for text in texts:
        if not text:
            continue
        raw = C.checked_form(text)
        for word in _WORDS.findall(raw) + _PIECES.findall(raw):
            key = library._key_of(word)
            if key in banned and (key not in _COMMON_WORDS or word.isupper()):
                return (
                    f'"{word}" is a make or model name. Name the part only (for example "Boot lid emblem"): '
                    "a badge's lettering stays on the case's own line."
                )
    return None


def _problem(texts, guard_sets, banned) -> str | None:
    """3B's checks (component_queue._check: components.first_problem with
    the admin's guard set), then the price book's makes and models."""
    return Q._check(texts, guard_sets) or model_problem(texts, banned)


# ------------------------------------------------------------ the items


def _zones(parent: dict | None, side_rule: str, known: set[str]) -> dict:
    """A seed's 3D zone per side, from its main part's (the 3B form's "else
    the parent's zone"): a sided one takes the part's left and right (or
    its one panel on both sides); a side-less one the part's panel when it
    has one, else no panel."""
    zones = {s: (z if z in known else None) for s, z in ((parent or {}).get("zones") or {}).items()}
    if side_rule == "sided":
        if "left" in zones or "right" in zones:
            return {"left": zones.get("left"), "right": zones.get("right")}
        return C.zones_for(zones.get("plain"), "sided")
    return {"plain": zones.get("plain")}


def _candidates(item: dict, name: str) -> list[dict]:
    """The other names an item may take (step 3D's aliases): the price
    book's other spellings of it and, when the admin renamed it, the
    proposed name -- each once (library.norm), never the name itself.
    [{text, why}]."""
    seen = {library.norm(name)}
    out = []
    texts = [(item["name"], "the price book's wording")] if library.norm(item["name"]) != library.norm(name) else []
    texts += [(t, "another spelling in the price book") for t in item["_variants"]]
    for text, why in texts:
        flat = library.norm(text)
        if flat and flat not in seen:
            seen.add(flat)
            out.append({"text": text, "why": why})
    return out


def _alias_problem(db, text: str, facts: dict) -> str | None:
    """Why an other name may not be kept, or None: a check refuses it (the
    scrub, a model name), or the library has it already. What the page
    shows unticked, and what the API's default leaves out."""
    why = _problem([text, C.normalise(text)[0]], facts["guards"], facts["banned"])
    if why:
        return why
    same = Q._duplicate(db, C.normalise(text)[0])
    return f'The library already has "{same["name"]}" by that name.' if same else None


def _items(db, admin, core: dict) -> tuple[list[dict], dict]:
    """Every item of the seed view, in the library's order, with its state
    -- and the facts the checks need ({"banned", "guards", "reports"})."""
    from app.reports.models import Component

    lines = imported_lines(db)
    banned = library._banned_words(lines)
    guard_sets = Q._guards(db, admin)
    comps = {c["key"]: c for c in core["components"]}
    seeded = seeded_map(db)
    rows = {r.key: r for r in db.query(Component).filter(Component.key.in_(set(seeded.values())))} if seeded else {}
    waiting: dict[str, int] = {}
    retired: dict[str, str] = {}
    for row in db.query(Component).filter(Component.status.in_((C.PENDING, C.RETIRED))):
        if row.status == C.PENDING:
            waiting[row.wording_key] = waiting.get(row.wording_key, 0) + 1
        elif not C.is_removed(row) and row.wording_key:
            retired.setdefault(row.wording_key, row.name)
    out = []
    for fit in library.seed_fittings(lines, core):
        texts, _, name, _, _ = C.name_texts(fit["name"])
        if not name:
            continue
        wording_key = normalise_item(name)
        sid = seed_id(wording_key)
        kind = fit["kind"] if fit["kind"] in C.KINDS else "part"
        side_rule = "sided" if fit.get("sided") else "none"
        wording = C.wording_of(name, kind)
        hatch = C.hatch_wording(wording)
        parent_key = fit.get("parent_key")
        group = parent_key if parent_key in comps else UNPLACED
        item = {
            "id": sid,
            "group": group,
            "name": name,
            "prints_as": wording,
            "prints_as_hatch": hatch,
            "kind": kind,
            "side_rule": side_rule,
            "parent_key": parent_key if parent_key in comps else None,
            "area": (comps.get(parent_key) or {}).get("area"),
            # How many imported reports wrote it: shown to the admin, and kept
            # on the decision -- never evidence (counts_as_evidence).
            "reports": int(fit.get("uses") or 0),
            "conditions": [list(c) for c in fit.get("conditions") or []],
            "state": NEW,
            "component": None,
            "existing": None,
            "waiting": waiting.get(wording_key, 0),
            "retired": None,
            "problem": None,
            "_variants": [a["text"] for a in fit.get("aliases") or []],
        }
        key = seeded.get(sid)
        if key is not None:
            row = rows.get(key)
            item["state"] = DONE
            if row is not None and C.is_removed(row):
                # Removed for privacy: none of its texts here any more.
                item.update(name=C.REDACTED, prints_as=C.REDACTED, prints_as_hatch=None, conditions=[], _variants=[])
                item["component"] = {"key": key, "name": C.REDACTED, "status": row.status, "removed": True}
            elif row is not None:
                item["component"] = {"key": key, "name": row.name, "status": row.status, "removed": False}
            else:
                item["component"] = {"key": key, "name": None, "status": None, "removed": False}
        else:
            same = C.existing(name, core) or C.existing_learned(db, name)
            if same:
                item["state"] = IN_LIBRARY
                item["existing"] = {"key": same["key"], "name": same["name"], "status": same.get("status")}
            else:
                item["problem"] = _problem(texts + [C.with_side(name, "left") if side_rule == "sided" else None],
                                           guard_sets, banned) or _problem(
                    [wording, hatch], guard_sets, banned)
                item["retired"] = retired.get(wording_key)
        out.append(item)
    return out, {"banned": banned, "guards": guard_sets, "reports": len({ln.case_ref for ln in lines}), "core": core}


def _public(item: dict) -> dict:
    """An item as the page reads it: its other names to tick, each with
    whether it may be kept (a refusal's reason), none for a done one."""
    out = {k: v for k, v in item.items() if not k.startswith("_")}
    out["aliases"] = []
    out["ticked"] = item["state"] == NEW and not item["problem"] and not item["retired"]
    return out


def view(db, admin) -> dict:
    """GET /admin/components/seed: the price book's items grouped by main
    part, each with its state -- new (ticked unless a check refuses its
    name or a retired part has it), seeded (and what became of it), or in
    the library already (as what) -- and the other spellings it may take."""
    core = library.load_core()
    items, facts = _items(db, admin, core)
    comps = {c["key"]: c for c in core["components"]}
    groups: dict[str, dict] = {}
    for item in items:
        g = groups.get(item["group"])
        if g is None:
            entry = comps.get(item["group"]) or {}
            g = groups[item["group"]] = {
                "key": item["group"],
                "name": entry.get("name") or UNPLACED_NAME,
                "area": entry.get("area"),
                "items": [],
                "counts": {NEW: 0, DONE: 0, IN_LIBRARY: 0},
            }
        public = _public(item)
        if item["state"] == NEW:
            public["aliases"] = [
                {**c, "problem": _alias_problem(db, c["text"], facts)} for c in _candidates(item, item["name"])
            ]
        g["items"].append(public)
        g["counts"][item["state"]] += 1
    totals = {NEW: 0, DONE: 0, IN_LIBRARY: 0}
    for g in groups.values():
        for state, n in g["counts"].items():
            totals[state] += n
    return {
        "version": Q.current_version(db),
        "admin_version": Q.admin_version(db),
        "reports": facts["reports"],
        "counts": totals,
        "groups": list(groups.values()),
    }


# ------------------------------------------------------------ the click


def seed(db, admin, group: str, picks: list[dict]) -> dict:
    """POST /admin/components/seed: the ticked items of one group approved
    in one click, in the caller's transaction (all or nothing): each one a
    new APPROVED component, source "seed", with the other names ticked for
    it, and its "seeded" decision. `picks`: [{id, name?, prints_as?,
    prints_as_hatch?, kind?, side_rule?, aliases?}] -- an item not listed
    is unticked; one seeded or in the library already is skipped
    (idempotent). Refused, with nothing saved, when an item isn't this
    group's, or a name, wording or other name fails a check or is one the
    library has. {"added", "skipped", "versions", "keys"}."""
    if not picks:
        raise Refused("Tick at least one item to approve.", "choose_items", 400)
    ids = [p.get("id") for p in picks]
    if len(set(ids)) != len(ids):
        raise Refused("List each item once.", "bad_items", 400)
    Q._lock(db)
    core = library.load_core()
    items, facts = _items(db, admin, core)
    mine = {i["id"]: i for i in items if i["group"] == group}
    if not mine:
        raise Refused("That group isn't in the price book's seed list (any more): reload the page.", "unknown_group", 404)
    if any(i not in mine for i in ids):
        raise Refused("Tick items of this group only (reload the page).", "unknown_item", 400)
    order = {sid: n for n, sid in enumerate(mine)}
    added, skipped, versions, keys = 0, 0, [], []
    for pick in sorted(picks, key=lambda p: order[p["id"]]):
        item = mine[pick["id"]]
        if item["state"] != NEW:
            skipped += 1
            continue
        row, version = _create(db, admin, item, pick, facts)
        added += 1
        versions.append(version)
        keys.append(row.key)
    return {"added": added, "skipped": skipped, "versions": versions, "keys": keys}


def _create(db, admin, item: dict, pick: dict, facts: dict):
    """One seeded component and its other names, and its decision."""
    from app.reports.models import Component, ComponentAlias

    guards, banned, core = facts["guards"], facts["banned"], facts["core"]
    label = item["name"]
    typed = pick.get("name") if isinstance(pick.get("name"), str) and pick["name"].strip() else item["name"]
    texts, _, name, _, _ = C.name_texts(typed)
    side_rule = pick.get("side_rule") or item["side_rule"]
    if side_rule not in C.SIDE_RULES:
        raise Refused(f'"{label}": say whether it has an LH and an RH.', "bad_side_rule", 400)
    why = _problem(texts + [C.with_side(name, "left") if side_rule == "sided" else None], guards, banned)
    if why or not name:
        raise Refused(f'"{label}": {why or "type the component name."}', "bad_name", 400)
    kind = pick.get("kind") or item["kind"]
    if kind not in C.KINDS:
        raise Refused(f'"{label}": choose what kind of component it is.', "bad_kind", 400)
    w_texts, wording, hatch, _ = C.wording_texts(pick.get("prints_as"), pick.get("prints_as_hatch"), name, kind,
                                                 "left" if side_rule == "sided" else None)
    why = _problem(w_texts, guards, banned)
    if why:
        raise Refused(f'"{label}", how it prints: ' + why[0].lower() + why[1:], "bad_wording", 400)
    same = Q._duplicate(db, name)
    if same:
        raise Refused(
            f'"{name}": the library already has "{same["name"]}". Untick it, or give it another name.',
            "component_exists",
            409,
        )
    renamed = library.norm(name) != library.norm(item["name"])
    candidates = _candidates(item, name)
    offered = {library.norm(c["text"]): c["text"] for c in candidates}
    wanted = pick.get("aliases")
    if wanted is None:
        # Not said: the other spellings that pass the checks -- none when the
        # admin renamed it (a rename may be for what the wording held).
        wanted = [] if renamed else [c["text"] for c in candidates if not _alias_problem(db, c["text"], facts)]
    texts_to_add = []
    for text in wanted:
        if not isinstance(text, str) or library.norm(text) not in offered:
            raise Refused(f'"{label}": tick other names from its list only.', "unknown_alias", 400)
        text = offered[library.norm(text)]
        if text not in texts_to_add:
            texts_to_add.append(text)

    parent = next((c for c in core["components"] if c["key"] == item["parent_key"]), None)
    row = Component(
        key=C._key_for(),
        name=name,
        wording_key=normalise_item(name),
        firm_wording=wording,
        firm_wording_hatch=hatch if hatch and hatch != wording else None,
        side_rule=side_rule,
        kind=kind,
        area=(parent or {}).get("area"),
        zones=_zones(parent, side_rule, C.known_zones(core)),
        parent_key=item["parent_key"],
        status=C.APPROVED,
        source=C.SEED,
        created_case_id=None,
        created_by=admin.id,
        created_at=C._utc_now(),
    )
    db.add(row)
    db.flush()
    made = []
    for text in texts_to_add:
        normalised = C.normalise(text)[0]
        why = _problem([text, normalised], guards, banned)
        if why:
            raise Refused(f'"{label}", the other name "{text}": ' + why[0].lower() + why[1:], "bad_name", 400)
        clash = Q._duplicate(db, normalised, except_key=row.key)
        if clash:
            raise Refused(
                f'"{label}": the library already has "{clash["name"]}" by the other name "{text}". Untick it.',
                "component_exists",
                409,
            )
        alias = ComponentAlias(
            text=normalised,
            wording_key=normalise_item(normalised),
            target_key=row.key,
            kind="wording",
            source_key=None,
            active=True,
            created_by=admin.id,
            created_at=C._utc_now(),
        )
        db.add(alias)
        db.flush()
        made.append(alias)
    after = Q.snapshot(row)
    # Before it: not in the library. Retired is exactly that (offered to
    # nobody, cases keep it), so a rollback past this decision takes it out
    # of search -- nothing is deleted.
    before = {**after, "status": C.RETIRED}
    version = Q._decide(
        db,
        admin,
        row.key,
        SEEDED,
        before=before,
        after=after,
        aliases=[(a.id, False, True) for a in made],
        extra={"seed": item["id"], "from": "price_book", "reports": item["reports"]},
        note=" (seeded from the price book)",
    )
    row.version_added = version
    for alias in made:
        alias.version_added = version
    return row, version


# ------------------------------------------------------------ GET /library


def mark_fittings(db, fittings: list[dict]) -> list[dict]:
    """GET /library's seed fittings (2A, made from the price book at request
    time) with what step 3D made of each: one seeded carries its
    component's key and status (the picker offers the component, not the
    bare wording); one removed for privacy is left out."""
    from app.reports.models import Component

    seeded = seeded_map(db)
    if not seeded or not fittings:
        return fittings
    rows = {r.key: r for r in db.query(Component).filter(Component.key.in_(set(seeded.values())))}
    out = []
    for fit in fittings:
        row = rows.get(seeded.get(seed_id(normalise_item(C.name_texts(fit["name"])[2] or fit["name"])), ""))
        if row is None:
            out.append(fit)
        elif not C.is_removed(row):
            out.append({**fit, "component_key": row.key, "component_status": row.status})
    return out
