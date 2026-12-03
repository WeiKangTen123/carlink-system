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
  - Staff only (review-3d H1): a seed and its other names are the price
    book's wordings, so they reach the people 2A's price-book wordings do
    (components.sees_price_book_words): GET /library's "learned" and
    "aliases" leave them out for a plain account or a self-signup, a
    self-signup's case never gets one (components.seeds_on_case) nor a
    merge note pointing at one, and no case read says "seed".
  - One part, one item (review-3d M4, L1): wordings that differ only by a
    plural or tidy alike (fold_key) are one item, the others its other
    names -- never two approved twins 3C can't merge.
  - A "front or rear" family (more than one main part) is not placed
    (review-3d L4): the admin places it later.
  - A text removed for privacy stays removed (review-3d M2): the view and
    staff's GET /library leave out every wording and other spelling an
    admin removed (component_queue.removed_prints, fingerprints only), and
    no seed or other name is made of one. A removal keeps a print only for
    a wording the price book holds (book_keys, review-3d N2): no hash of a
    person's own text is kept.
  - Removing a seed for privacy clears nothing by itself, in its cases or
    prices: it is the price book's own wording, so every copy is listed
    for the admin to tick (review-3d M3, component_queue._candidates).
"""

from __future__ import annotations

import hashlib
import re
import uuid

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
# Review-3d M2: a wording with a text an admin removed for privacy: shown
# with no text, never offered.
GONE = "removed"
STATES = (NEW, DONE, IN_LIBRARY, GONE)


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


def book_keys(db, lines=None, core=None) -> set[str]:
    """Review-3d N1 / N2: every wording the imported price book holds -- its
    lines as written and tidied, and the seed fittings' names and other
    spellings the seed view and staff's GET /library read -- as a removal's
    print compares texts (component_queue._book_key). A removal keeps a
    print only for one of these."""
    lines = imported_lines(db) if lines is None else lines
    texts = []
    for ln in lines:
        texts += [ln.item, C.name_texts(ln.item)[2]]
    for fit in library.seed_fittings(lines, core or library.load_core()):
        texts += [fit["name"], C.name_texts(fit["name"])[2]] + [a.get("text") for a in fit.get("aliases") or []]
    return {key for key in (Q._book_key(t) for t in texts if t) if key}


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


def _same(text: str) -> str:
    """Two texts that save as the same other name (an accent, case,
    punctuation): one is offered."""
    return library.norm(C.normalise(text)[0])


def _candidates(item: dict, name: str) -> list[dict]:
    """The other names an item may take (step 3D's aliases): the price
    book's other spellings of it (and the wordings folded into it,
    review-3d M4) and, when the admin renamed it, the proposed name -- each
    once (_same), never the name itself. [{text, why}]."""
    seen = {_same(name)}
    out = []
    texts = [(item["name"], "the price book's wording")] if _same(item["name"]) != _same(name) else []
    texts += [(v["text"], v["why"]) for v in item["_variants"]]
    for text, why in texts:
        flat = _same(text)
        if flat and flat not in seen:
            seen.add(flat)
            out.append({"text": text, "why": why})
    return out


def _alias_problem(db, text: str, facts: dict) -> str | None:
    """Why an other name may not be kept, or None: a check refuses it (the
    scrub, a model name), it was removed for privacy, or the library has
    it already. What the page shows unticked, and what the API's default
    leaves out."""
    why = _problem([text, C.normalise(text)[0]], facts["guards"], facts["banned"])
    if why:
        return why
    if Q.is_removed_text(text, facts["gone"]) or Q.is_removed_text(C.normalise(text)[0], facts["gone"]):
        return "An admin removed this text for privacy."
    same = Q._duplicate(db, C.normalise(text)[0])
    return f'The library already has "{same["name"]}" by that name.' if same else None


def fold_key(name: str) -> str:
    """Review-3d M4 / L1: what makes two price-book wordings one item -- the
    wording key with each word's plural stem (library._stem, as the
    dashboard's search stems): "Rear bumper clip" and "Rear bumper clips",
    or two spellings that tidy alike (an accent), are one part, the other
    wording its other name."""
    return " ".join(library._stem(w) for w in normalise_item(name).split())


SAME_PART = "the price book's other wording of the same part (one or many)"


def _items(db, admin, core: dict) -> tuple[list[dict], dict]:
    """Every item of the seed view, in the library's order, with its state
    -- and the facts the checks need ({"banned", "guards", "gone",
    "reports", "core"}).

    Wordings of one part (fold_key: plural and singular, or tidied alike)
    are one item (review-3d M4, L1): seeded or in the library if any of
    them is, else new under the one most reports wrote, the others its
    other names. A wording with a text an admin removed for privacy
    (review-3d M2: component_queue.removed_prints) is shown with no text
    and never offered ("removed"), its other wordings with it; a removed
    other spelling is left out."""
    from app.reports.models import Component

    lines = imported_lines(db)
    banned = library._banned_words(lines)
    guard_sets = Q._guards(db, admin)
    gone = Q.removed_prints(db)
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

    members: list[dict] = []
    for fit in library.seed_fittings(lines, core):
        texts, _, name, _, _ = C.name_texts(fit["name"])
        if not name:
            continue
        wording_key = normalise_item(name)
        parents = [k for k in fit.get("parent_keys") or [] if k]
        # One main part only (review-3d L4): a "front or rear" family (a
        # twin's parts) is not placed -- the admin places it later.
        parent_key = parents[0] if len(parents) == 1 and parents[0] in comps else None
        members.append({
            "fit": fit,
            "texts": texts,
            "name": name,
            "wording_key": wording_key,
            "id": seed_id(wording_key),
            "parent_key": parent_key,
            "fold": fold_key(name),
            "gone": Q.is_removed_text(fit["name"], gone) or Q.is_removed_text(name, gone),
            "variants": [a["text"] for a in fit.get("aliases") or [] if not Q.is_removed_text(a["text"], gone)],
        })
    clusters: dict[str, list[dict]] = {}
    for m in members:
        clusters.setdefault(m["fold"], []).append(m)

    out = []
    for fold, cluster in clusters.items():
        done = [m for m in cluster if m["id"] in seeded]
        same = None
        if done:
            primary, state = done[0], DONE
        elif any(m["gone"] for m in cluster):
            primary, state = cluster[0], GONE
        else:
            found = [(m, C.existing(m["name"], core) or C.existing_learned(db, m["name"])) for m in cluster]
            hit = next(((m, f) for m, f in found if f), None)
            if hit:
                (primary, same), state = hit, IN_LIBRARY
            else:
                primary = sorted(cluster, key=lambda m: -int(m["fit"].get("uses") or 0))[0]
                state = NEW
        fit, name = primary["fit"], primary["name"]
        kind = fit["kind"] if fit["kind"] in C.KINDS else "part"
        side_rule = "sided" if any(m["fit"].get("sided") for m in cluster) else "none"
        wording = C.wording_of(name, kind)
        hatch = C.hatch_wording(wording)
        variants, seen = [], {_same(name)}
        for m in [primary] + [m for m in cluster if m is not primary]:
            texts = ([] if m is primary else [(m["name"], SAME_PART)]) + [
                (v, "another spelling in the price book") for v in m["variants"]]
            for text, why in texts:
                if _same(text) not in seen and not Q.is_removed_text(text, gone):
                    seen.add(_same(text))
                    variants.append({"text": text, "why": why})
        item = {
            "id": primary["id"],
            "group": primary["parent_key"] or UNPLACED,
            "name": name,
            "prints_as": wording,
            "prints_as_hatch": hatch,
            "kind": kind,
            "side_rule": side_rule,
            "parent_key": primary["parent_key"],
            "area": (comps.get(primary["parent_key"]) or {}).get("area"),
            # How many imported reports wrote it: shown to the admin, and kept
            # on the decision -- never evidence (counts_as_evidence).
            "reports": int(fit.get("uses") or 0),
            "conditions": [list(c) for c in fit.get("conditions") or []],
            "state": state,
            "component": None,
            "existing": None,
            "waiting": sum(waiting.get(m["wording_key"], 0) for m in cluster),
            "retired": None,
            "problem": None,
            "_variants": variants,
        }
        blank = state == GONE or any(m["gone"] for m in cluster)
        if state == DONE:
            key = seeded[primary["id"]]
            row = rows.get(key)
            if row is not None and C.is_removed(row):
                blank = True
                item["component"] = {"key": key, "name": C.REDACTED, "status": row.status, "removed": True}
            elif row is not None:
                item["component"] = {"key": key, "name": row.name, "status": row.status, "removed": False}
            else:
                item["component"] = {"key": key, "name": None, "status": None, "removed": False}
        elif state == IN_LIBRARY:
            item["existing"] = {"key": same["key"], "name": same["name"], "status": same.get("status")}
        elif state == NEW:
            item["problem"] = _problem(
                primary["texts"] + [C.with_side(name, "left") if side_rule == "sided" else None], guard_sets, banned
            ) or _problem([wording, hatch], guard_sets, banned)
            item["retired"] = next((retired[m["wording_key"]] for m in cluster if m["wording_key"] in retired), None)
        if blank:
            # Removed for privacy: none of its texts here any more.
            item.update(name=C.REDACTED, prints_as=C.REDACTED, prints_as_hatch=None, conditions=[], _variants=[])
        out.append(item)
    facts = {"banned": banned, "guards": guard_sets, "gone": gone, "core": core,
             "reports": len({ln.case_ref for ln in lines})}
    return out, facts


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
    name or a retired part has it), seeded (and what became of it), in
    the library already (as what), or removed for privacy earlier (no
    text) -- and the other spellings a new one may take."""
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
                "counts": {state: 0 for state in STATES},
            }
        public = _public(item)
        if item["state"] == NEW:
            public["aliases"] = [
                {**c, "problem": _alias_problem(db, c["text"], facts)} for c in _candidates(item, item["name"])
            ]
        g["items"].append(public)
        g["counts"][item["state"]] += 1
    totals = {state: 0 for state in STATES}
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
    # One click is one line of the versions list (review-3d N4): its
    # decisions share an id (random, no text).
    batch = uuid.uuid4().hex[:12]
    for pick in sorted(picks, key=lambda p: order[p["id"]]):
        item = mine[pick["id"]]
        if item["state"] != NEW:
            skipped += 1
            continue
        row, version = _create(db, admin, item, pick, facts, batch)
        added += 1
        versions.append(version)
        keys.append(row.key)
    return {"added": added, "skipped": skipped, "versions": versions, "keys": keys}


def _create(db, admin, item: dict, pick: dict, facts: dict, batch: str):
    """One seeded component and its other names, and its decision."""
    from app.reports.models import Component, ComponentAlias

    guards, banned, core, gone = facts["guards"], facts["banned"], facts["core"], facts["gone"]

    def removed(texts) -> str | None:
        # Review-3d M2: a text an admin removed for privacy never comes back.
        return "An admin removed this text for privacy." if any(Q.is_removed_text(t, gone) for t in texts if t) else None

    label = item["name"]
    typed = pick.get("name") if isinstance(pick.get("name"), str) and pick["name"].strip() else item["name"]
    texts, _, name, _, _ = C.name_texts(typed)
    side_rule = pick.get("side_rule") or item["side_rule"]
    if side_rule not in C.SIDE_RULES:
        raise Refused(f'"{label}": say whether it has an LH and an RH.', "bad_side_rule", 400)
    why = _problem(texts + [C.with_side(name, "left") if side_rule == "sided" else None], guards, banned) or removed(
        texts)
    if why or not name:
        raise Refused(f'"{label}": {why or "type the component name."}', "bad_name", 400)
    kind = pick.get("kind") or item["kind"]
    if kind not in C.KINDS:
        raise Refused(f'"{label}": choose what kind of component it is.', "bad_kind", 400)
    w_texts, wording, hatch, _ = C.wording_texts(pick.get("prints_as"), pick.get("prints_as_hatch"), name, kind,
                                                 "left" if side_rule == "sided" else None)
    why = _problem(w_texts, guards, banned) or removed(w_texts)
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
        why = _problem([text, normalised], guards, banned) or removed([text, normalised])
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
        extra={"seed": item["id"], "from": "price_book", "reports": item["reports"], "batch": batch},
        note=" (seeded from the price book)",
    )
    row.version_added = version
    for alias in made:
        alias.version_added = version
    return row, version


# ------------------------------------------------------------ GET /library


def mark_fittings(db, fittings: list[dict]) -> list[dict]:
    """GET /library's seed fittings (2A, made from the price book at request
    time, staff only) with what step 3D made of each, read fresh: one
    seeded -- or a wording of the same part folded into it (fold_key,
    review-3d M4) -- carries its component's key and status (the picker
    offers the component, not the bare wording); one whose part was
    removed for privacy is left out. A wording an admin removed for privacy
    (review-3d M2) is left out with the other wordings of its part, and a
    removed other spelling off a fitting's list -- as the seed view does."""
    from app.reports.models import Component

    gone = Q.removed_prints(db)
    seeded = seeded_map(db)
    if not fittings or (not seeded and not gone):
        return fittings
    rows = {r.key: r for r in db.query(Component).filter(Component.key.in_(set(seeded.values())))} if seeded else {}
    named = []
    for fit in fittings:
        name = C.name_texts(fit["name"])[2] or fit["name"]
        named.append((fit, name, fold_key(name)))
    parts, dropped = {}, set()
    for fit, name, fold in named:
        row = rows.get(seeded.get(seed_id(normalise_item(name)), ""))
        if row is not None:
            parts.setdefault(fold, row)
        if Q.is_removed_text(fit["name"], gone) or Q.is_removed_text(name, gone):
            dropped.add(fold)
    out = []
    for fit, name, fold in named:
        row = parts.get(fold)
        if fold in dropped or (row is not None and C.is_removed(row)):
            continue
        fit = {**fit, "aliases": [a for a in fit.get("aliases") or [] if not Q.is_removed_text(a.get("text"), gone)]}
        if row is not None:
            fit.update(component_key=row.key, component_status=row.status)
        out.append(fit)
    return out
