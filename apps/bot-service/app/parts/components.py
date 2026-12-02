"""Learned components: "+ Add new component" (plans/2026-11-23-report-and-
parts/L-library-cycle.md B.4, B.5, B.7, C.2; step 3B).

When the part picker (step 3A) finds nothing, a person adds the part as a
new component of the parts library. It is usable on their case at once,
as a PENDING row of the components table (models.Component), and in their
own search marked "pending" (decision G3); nobody else is offered it until
an admin decides (step 3C). Each add is a queue_decisions row, the
library's version log (D.3).

On the case a pending component rides on today's "Other" slot (A.6 step
2): a damage item with part "Other / Not Listed", other_part_name its name
with the side last ("Rear Bumper Side Retainer LH") and component_key. So
every existing guard keeps working, and what the AI is sent is exactly
what it is sent for any named Other -- the AI never reads this module or
the table (the rule: what the AI sees is code). component_key is read only
by new code: Annex A prints the component's wording (prefill), the case
read adds its 3D zone (case_components), the part observations keep it.
A small fitting is an Annex A line under its main part (decision D4),
never a row on the damaged-parts list: on a filed case only, where Annex A
is (api/components.py).

The person places it, not the AI (C.2): suggestions() gives the main part
it belongs to from the price book's wording rules (history.family_of) and
the panel picked, the kind from its words (B.4 rule 4), and how it prints
by the firm's rules (B.4 rule 6). No AI call anywhere here.

The guards (B.4 rule 1, B.7): problem() refuses a name holding the case's
plate, VIN, engine or chassis no., policy or claim no., a person's name on
the case or of an account, a title ("Mr", "Encik"), an e-mail, a number
plate's shape, a make or model name, or a run of 3+ digits -- each with a
sentence saying why and what to do (the owner's "flexible" rule: explain,
don't just block). A name the library already has is refused with the
entry to use instead; the same name twice on one case is the same pending
component; at most DAILY_LIMIT new components a day per person.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, cast

from app.parts import library
from app.parts.history import family_of, normalise_item
from app.reports.taxonomy import OTHER_PART, SIDE_CODES, body_class

# The name as typed, without its side: LH / RH (3 characters) still fits
# after it in the case's 80-character Other name (taxonomy.MAX_OTHER_NAME).
MAX_NAME = 76
# B.7's per-person limit (proposed, for the owner to set).
DAILY_LIMIT = 20
SIDE_RULES = ("sided", "none")
KINDS = library.KINDS
PENDING = "pending"
ADDED = "added"

# B.4 rule 4: the words that make a component a small fitting.
FITTING_WORDS = library.FITTING_WORDS

_LEFT = re.compile(r"^(?:l\.?/?h\.?s?|left|near-?side|n/s)\.?$", re.I)
# Words joining a name that stay lower case in its Title Case.
_SMALL = frozenset({"and", "or", "of", "for", "with", "the", "to", "in", "on", "at", "a", "an", "c/w"})
# A run of 3 or more digits, however spaced or split ("1 2 3", "12-345").
_DIGITS = re.compile(r"\d(?:[\s\-./]?\d){2,}")


class Refused(Exception):
    """A new component the form may not save: `message` says why and what
    to do, `code` names it for the API (400 / 409 / 429)."""

    def __init__(self, message: str, code: str, status: int = 400, existing: dict | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.existing = existing


# ------------------------------------------------------------ the name


def lift_side(text: str | None) -> tuple[str, str | None]:
    """(the words without any naming a side, "left" / "right" / None):
    "Rear bumper side retainer LH" -> ("Rear bumper side retainer",
    "left"); "left hand side mirror cover" -> ("mirror cover", "left").
    Side words as library._SIDE_TOKEN reads them (LH, L/H, L.H.S., left,
    nearside, N/S; the right ones the same)."""
    kept: list[str] = []
    side = None
    expect = None  # "hand" after "left" / "right", then "side"
    for raw in str(text or "").split():
        word = library._EDGE.sub("", raw)
        key = word.lower()
        if expect and key == expect:
            expect = "side" if key == "hand" else None
            continue
        expect = None
        if word and library._SIDE_TOKEN.match(word):
            side = side or ("left" if _LEFT.match(word) else "right")
            expect = "hand" if key in ("left", "right") else None
            continue
        kept.append(raw)
    return " ".join(kept), side


def _title(word: str, first: bool) -> str:
    if len(word) > 1 and word.isupper():
        return word  # an abbreviation: ABS, LED
    if not first and word.lower() in _SMALL:
        return word.lower()
    return word[:1].upper() + word[1:].lower()


def tidy(text: str | None) -> tuple[str, str | None]:
    """(the standard name: Title Case, no side, spaces collapsed; the side
    the words named). "rear bumper side retainer lh" -> ("Rear Bumper Side
    Retainer", "left")."""
    base, side = lift_side(text)
    words = base.split()
    return " ".join(_title(w, i == 0) for i, w in enumerate(words)), side


def wording_of(name: str, kind: str | None = None) -> str:
    """How it prints (B.4 rule 6): sentence case, abbreviations kept, the
    firm's "assy" only on a panel (taxonomy's _FIRM_WORDING: "assy" for a
    whole panel) -- added to a panel's, taken off anything else's. The side
    code goes last when printed (prints_as)."""
    words = str(name or "").split()
    out = [w if (len(w) > 1 and w.isupper()) else w.lower() for w in words]
    while out and out[-1].lower() in ("assy", "assembly"):
        out.pop()
    if kind == "panel" and out:
        out.append("assy")
    text = " ".join(out)
    return text[:1].upper() + text[1:]


def hatch_wording(wording: str | None) -> str | None:
    """The tail-gate variant (taxonomy's _FIRM_WORDING_HATCH): a leading
    "Boot lid" becomes "Tail gate"; None when it reads the same."""
    swapped = re.sub(r"^boot\s*lid\b", "Tail gate", str(wording or ""), flags=re.I)
    return swapped if swapped != (wording or "") else None


def kind_of(name: str) -> str:
    """B.4 rule 4: "fitting" when the words say clip, seal, retainer,
    emblem ...; else "part". (A panel is the person's choice.)"""
    return library.fitting_kind(name)


def with_side(name: str, side: str | None) -> str:
    """The case's Other name: the name, LH / RH last."""
    return f"{name} {SIDE_CODES[side.capitalize()]}" if side in ("left", "right") else name


# ------------------------------------------------------------ the guards


def _banned(make: str | None = None, model: str | None = None) -> set[str]:
    """The make and model words a component name may not hold (B.4 rule 6:
    a badge's lettering stays on the case's line): every make and model
    fragment the code knows (library._banned_words), and the case's own."""
    words = library._banned_words([])
    for text in (make, model):
        words |= {library._key_of(w) for w in str(text or "").split() if len(library._key_of(w)) >= 3}
    return words


def problem(
    text: str | None,
    secrets_: list[str] | tuple = (),
    name_words: set[str] | frozenset = frozenset(),
    make: str | None = None,
    model: str | None = None,
) -> str | None:
    """Why a typed component name (or its wording) may not be kept, in a
    sentence that says what to do instead; None when it may. `secrets_`,
    `name_words`: the case's identifiers and name words, and every
    account's (observations.case_secrets)."""
    from app.parts.catalogue import _scrubbed
    from app.parts.history import _COMMON_WORDS
    from app.reports.observations import _TITLES, _letters

    raw = " ".join(str(text or "").split())
    if not raw:
        return 'Type the component\'s name, for example "Rear bumper side retainer".'
    if len(raw) > MAX_NAME:
        return f"Keep the name to {MAX_NAME} characters or fewer: it is a part's name, not a note."
    if "@" in raw:
        return "An e-mail address can't go in a component name. Type the part's name only."
    if _DIGITS.search(raw):
        return (
            "A component name can't hold a number of 3 or more digits: it could be a plate, VIN, phone or "
            "claim number. Type the part's name only; the case keeps its own numbers."
        )
    if library._PLATE.search(raw) or (raw != raw.upper() and library._PLATE_NO_CHECK.search(raw)):
        return (
            "This looks like a number plate. A component name is shared with other cases, so it can't hold "
            "one: type the part's name only."
        )
    if secrets_ and _scrubbed(raw, list(secrets_)) != raw:
        return (
            "The name holds this case's own details (its plate, VIN, engine or chassis no., policy or claim "
            "no., or a name on it). A component name is shared with other cases: type the part's name only."
        )
    tokens = raw.split()
    words = [_letters(t) for t in tokens]
    for word in words:
        if word in _TITLES:
            return (
                "A person's title or name can't go in a component name (it is shared with other cases). "
                "Type the part's name only."
            )
    pairs = {f"{a} {b}" for a, b in zip(words, words[1:])}
    named = [t for t, w in zip(tokens, words) if w and w in name_words] or [p for p in pairs if p in name_words]
    if named:
        return (
            f"\"{library._EDGE.sub('', named[0])}\" is a person's name on this case or an account's. A "
            "component name is shared with other cases, so it can't hold a name: type the part's name only."
        )
    banned = _banned(make, model)
    for token in tokens:
        word = library._EDGE.sub("", token)
        key = library._key_of(word)
        if key in banned and (key not in _COMMON_WORDS or word.isupper()):
            return (
                f'"{word}" is a make or model name. Name the part only (for example "Boot lid emblem"): '
                "a badge's lettering stays on the case's own line."
            )
    return None


# ------------------------------------------------------------ the library


def _entries(core: dict) -> list[dict]:
    return list(core["components"]) + list(core["twins"])


def existing(name: str, core: dict | None = None) -> dict | None:
    """The library entry that already is this name (B.7): the same wording
    key (history.normalise_item) as a component's or a twin's name, firm
    wording or a true other name -- never one only filed under it.
    {key, name, kind} or None."""
    core = core or library.load_core()
    key = normalise_item(name)
    if not key:
        return None
    for entry in _entries(core):
        texts = [entry["name"], entry.get("firm_wording"), entry.get("firm_wording_hatch")]
        texts += [a["text"] for a in entry.get("aliases") or [] if a.get("kind") != library.FILED_UNDER]
        if any(normalise_item(t) == key for t in texts if t):
            return {"key": entry["key"], "name": entry["name"], "kind": entry.get("kind"), "status": "core"}
    return None


def known_zones(core: dict | None = None) -> set[str]:
    """The 3D zones a component may be put on: every zone the core's
    components are drawn on (lib/vehicleZones.ts ZONE_LABELS' 31)."""
    core = core or library.load_core()
    zones: set[str] = set()
    for entry in core["components"]:
        zones |= set(entry.get("panels") or [])
        zones |= {z for z in (entry.get("zones") or {}).values() if z}
    return zones - {"any_quarter"}


def mirror(zone: str | None) -> str | None:
    """The same zone on the other side ("l_door_front" -> "r_door_front");
    a zone with no side is its own."""
    if not zone:
        return zone
    if zone.startswith("l_"):
        return "r_" + zone[2:]
    if zone.startswith("r_"):
        return "l_" + zone[2:]
    return zone


def zones_for(zone: str | None, side_rule: str) -> dict:
    """The component's zone per side, from the one picked: a sided one on
    a sided panel takes its mirror on the other side ({"left": "l_mirror",
    "right": "r_mirror"}); on a middle panel both sides are that panel; a
    side-less one {"plain": zone}. None: no panel on the map."""
    if side_rule != "sided":
        return {"plain": zone}
    if zone and zone.startswith(("l_", "r_")):
        left = zone if zone.startswith("l_") else mirror(zone)
        return {"left": left, "right": mirror(left)}
    return {"left": zone, "right": zone}


def _zone_area(zone: str | None, core: dict) -> str | None:
    """The library area (A.3) of a zone: the area of the core components
    drawn on it, the most common."""
    if not zone:
        return None
    counts: dict[str, int] = {}
    for entry in core["components"]:
        if zone in (entry.get("panels") or []) and entry.get("area"):
            counts[entry["area"]] = counts.get(entry["area"], 0) + 1
    return max(counts, key=lambda a: counts[a]) if counts else None


def _words(text: str | None) -> set[str]:
    return {library._stem(w) for w in library.norm(lift_side(text)[0]).split() if len(w) >= 3}


_GENERIC = frozenset(
    {"front", "rear", "side", "left", "right", "assy", "part", "panel", "cover", "inner", "outer", "upper", "lower"}
)


def suggestions(
    name: str, zone: str | None = None, from_key: str | None = None, core: dict | None = None
) -> list[dict]:
    """Up to three main parts it may belong to (B.4 rule 3), each with its
    reason, best first, no AI:
      (d) the part the person came from (from_key), certain;
      (a) its price-book family (history.family_of over the words: today's
          rules give 152 of the firm's 153 descriptions a main part);
      (c) the picked panel's own part;
      (b) a part on the picked panel sharing a word with it.
    [{key, name, kind, reason, zones}]."""
    core = core or library.load_core()
    comps = {c["key"]: c for c in core["components"]}
    families = {f["name"]: f for f in core["families"]}
    out: list[dict] = []

    def add(key: str | None, reason: str) -> None:
        if key and key in comps and all(o["key"] != key for o in out) and len(out) < 3:
            c = comps[key]
            out.append(
                {
                    "key": key,
                    "name": c["name"],
                    "kind": c.get("kind"),
                    "reason": reason,
                    "zones": c.get("zones") or {},
                    "side_rule": c.get("side_rule"),
                }
            )

    if from_key:
        add(from_key, "where you started")
    base = lift_side(name)[0]
    family = family_of(base) if base else None
    fam = families.get(family) if family else None
    if fam:
        add(fam.get("component") or None, f'the name says "{family.lower()}"')
    if zone:
        on_zone = [c for c in core["components"] if zone in (c.get("panels") or [])]
        for c in on_zone:
            if c.get("kind") == "panel":
                add(c["key"], "the panel you picked")
        words = _words(base) - _GENERIC
        scored = sorted(
            ((len(words & (_words(c["name"]) - _GENERIC)), c) for c in on_zone), key=lambda sc: (-sc[0], sc[1]["name"])
        )
        for score, c in scored:
            if score:
                add(c["key"], "on the same panel, a word in common")
    return out


def preview(
    name: str | None,
    *,
    zone: str | None = None,
    from_key: str | None = None,
    kind: str | None = None,
    secrets_=(),
    name_words=frozenset(),
    make=None,
    model=None,
    core: dict | None = None,
) -> dict:
    """What the form shows as the person types (B.4): the name tidied and
    its side, why it can't be saved (problem) or the library entry it
    already is (existing), the main parts it may belong to (suggestions),
    the kind its words suggest, and how it prints (sedan and tail gate).
    Pure but for the core file: no database, no AI."""
    core = core or library.load_core()
    tidied, side = tidy(name)
    refusal = problem(name, secrets_, name_words, make, model)
    same = existing(tidied, core) if tidied else None
    suggested_kind = kind_of(tidied) if tidied else "part"
    use_kind = kind if kind in KINDS else suggested_kind
    wording = wording_of(tidied, use_kind) if tidied else ""
    parents = suggestions(tidied, zone, from_key, core) if tidied else []
    return {
        "name": tidied,
        "side": side,
        "problem": refusal,
        "existing": same,
        "kind": suggested_kind,
        "kind_reason": "its words name a small fitting (clip, seal, retainer, emblem...)"
        if suggested_kind == "fitting"
        else None,
        "parents": parents,
        "area": _zone_area(zone, core) if zone else None,
        "prints_as": wording,
        "prints_as_hatch": hatch_wording(wording),
    }


# ------------------------------------------------------------ rows


def info(row) -> dict:
    """A component as the API and the dashboard read it: the library
    entry's own fields (library.get's shape, A.4), with its status."""
    return {
        "key": row.key,
        "name": row.name,
        "kind": row.kind,
        "side_rule": row.side_rule,
        "firm_wording": row.firm_wording,
        "firm_wording_hatch": row.firm_wording_hatch,
        "area": row.area,
        "zones": dict(row.zones or {}),
        "parent_key": row.parent_key,
        "status": row.status,
        "source": row.source,
        "ai_use": "none",
        "created_case_id": row.created_case_id,
        "version_added": row.version_added,
    }


def prints_as(entry: dict | None, side: str | None = None, body_type: str | None = None) -> str | None:
    """How a learned component prints on Annex A for this side and body:
    its wording for the body class, LH / RH last (as library.prints_as for
    the core)."""
    if not entry:
        return None
    hatch = body_class(body_type) == "hatch"
    wording = (entry.get("firm_wording_hatch") if hatch else None) or entry.get("firm_wording")
    if wording and side in ("left", "right") and entry.get("side_rule") == "sided":
        return f"{wording} {SIDE_CODES[side.capitalize()]}"
    return wording


def _key_for(name: str) -> str:
    return f"{library.slug(name)[:48].strip('-') or 'component'}-{secrets.token_hex(3)}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create(db, report, user_id: str, fields: dict, *, secrets_=(), name_words=frozenset()) -> tuple[object, bool]:
    """Saves a pending component made on `report` by `user_id` (B.5), with
    its "added" decision (the next library version), in the caller's
    transaction. (row, reused): the same name already pending on this case
    is that component (B.7: one pending per name per case). Refused (with
    its message) for a name problem() refuses, a name the library has, an
    unknown kind / zone / main part, or the day's limit."""
    from app.reports.models import Component, QueueDecision

    core = library.load_core()
    data = report.data if isinstance(report.data, dict) else {}
    vehicle = data.get("vehicle_info") or {}
    typed = fields.get("name")
    name, typed_side = tidy(typed)
    why = problem(typed, secrets_, name_words, vehicle.get("make"), vehicle.get("model"))
    if why:
        raise Refused(why, "bad_name")
    if not name:
        raise Refused("Type the component's name.", "bad_name")
    same = existing(name, core)
    if same:
        raise Refused(
            f'The library already has "{same["name"]}": use it from the search instead.',
            "component_exists",
            409,
            existing=same,
        )
    kind = fields.get("kind") or kind_of(name)
    if kind not in KINDS:
        raise Refused("Choose what kind of component it is.", "bad_kind")
    side_rule = fields.get("side_rule") or ("sided" if typed_side else "none")
    if side_rule not in SIDE_RULES:
        raise Refused("Say whether it has an LH and an RH.", "bad_side_rule")
    zone = fields.get("zone") or None
    if zone and zone not in known_zones(core):
        raise Refused('That isn\'t a panel on the 3D map: tap one, or tick "no panel on the map".', "bad_zone")
    parent_key = fields.get("parent_key") or None
    comps = {c["key"]: c for c in core["components"]}
    if parent_key and parent_key not in comps:
        raise Refused('Choose the main part it belongs to from the list, or "none".', "bad_parent")
    wording = " ".join(str(fields.get("prints_as") or "").split()) or wording_of(name, kind)
    wording_hatch = " ".join(str(fields.get("prints_as_hatch") or "").split()) or hatch_wording(wording)
    for text in (wording, wording_hatch):
        why = (
            problem(lift_side(text)[0], secrets_, name_words, vehicle.get("make"), vehicle.get("model"))
            if text
            else None
        )
        if why:
            raise Refused("How it prints: " + why[0].lower() + why[1:], "bad_wording")
    wording = lift_side(wording)[0] or wording_of(name, kind)
    wording_hatch = lift_side(wording_hatch)[0] if wording_hatch else None

    wording_key = normalise_item(name)
    again = (
        db.query(Component)
        .filter(
            Component.created_case_id == report.id, Component.status == PENDING, Component.wording_key == wording_key
        )
        .first()
    )
    if again is not None:
        return again, True
    since = _utc_now() - timedelta(days=1)
    made = db.query(Component).filter(Component.created_by == user_id, Component.created_at >= since).count()
    if made >= DAILY_LIMIT:
        raise Refused(
            f'You have added {DAILY_LIMIT} new components today, the most for one day. Use "Other / '
            'Not Listed" for now, or ask an admin.',
            "component_limit",
            429,
        )

    zones = zones_for(zone, side_rule)
    parent = comps.get(parent_key) if parent_key else None
    row = Component(
        key=_key_for(name),
        name=name,
        wording_key=wording_key,
        firm_wording=wording,
        firm_wording_hatch=wording_hatch if wording_hatch and wording_hatch != wording else None,
        side_rule=side_rule,
        kind=kind,
        area=_zone_area(zone, core) or (parent or {}).get("area"),
        zones=zones,
        parent_key=parent_key,
        status=PENDING,
        source="person",
        created_case_id=report.id,
        created_by=user_id,
        created_at=_utc_now(),
    )
    db.add(row)
    decision = QueueDecision(
        component_key=row.key,
        action=ADDED,
        decided_by=user_id,
        report_id=report.id,
        decided_at=_utc_now(),
        detail={"status": PENDING, "kind": kind},
    )
    db.add(decision)
    db.flush()
    row.version_added = decision.version
    return row, False


def pick_for(row, side: str | None) -> dict:
    """What "Add to this case" puts on the damaged-parts list (A.6 step 2):
    a named Other carrying the component's key."""
    return {
        "part": OTHER_PART,
        "other_part_name": with_side(row.name, side if row.side_rule == "sided" else None),
        "component_key": row.key,
    }


# ------------------------------------------------------------ on a case


def keys_on(data: dict | None) -> list[str]:
    """The component keys a case's damage items and Annex A lines carry,
    each once, in order."""
    data = data if isinstance(data, dict) else {}
    keys: list[str] = []
    rows = list(data.get("damage_summary") or []) + list(((data.get("annex_a") or {}).get("items")) or [])
    for item in rows:
        key = item.get("component_key") if isinstance(item, dict) else None
        if isinstance(key, str) and key and key not in keys:
            keys.append(key)
    return keys


def case_components(db, data: dict | None) -> dict[str, dict]:
    """{key: info} for the learned components a case uses: what the case
    read adds (B.5: its 3D zone and wording for the map and "prints as").
    A key whose component has gone (its case deleted) is left out."""
    from app.reports.models import Component

    keys = keys_on(data)
    if not keys:
        return {}
    return {row.key: info(row) for row in db.query(Component).filter(Component.key.in_(keys))}


def allowed_keys(db, report_id: str, user_id: str | None, keys, stored: dict | None = None) -> set[str]:
    """Which of `keys` a save of this case may carry: a component that is
    not pending (3C's approved ones), one made on this case, one its saver
    made (their own search offers it), or one the case carries already
    (someone else keeps editing the case)."""
    from app.reports.models import Component

    keys = {k for k in keys if isinstance(k, str) and k}
    if not keys:
        return set()
    already = set(keys_on(stored))
    out = set()
    for row in db.query(Component).filter(Component.key.in_(keys)):
        if row.status != PENDING or row.created_case_id == report_id or row.created_by == user_id or row.key in already:
            out.add(row.key)
    return out


def check_keys(db, report_id: str, user_id: str | None, data: dict, stored: dict | None = None) -> None:
    """In place: a damage item's or Annex A line's component_key that this
    save may not carry (allowed_keys) is taken off, and so is one on an
    item that is no longer a named Other -- the key goes with its name."""
    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    lines = [it for it in ((data.get("annex_a") or {}).get("items") or []) if isinstance(it, dict)]
    ok = allowed_keys(db, report_id, user_id, keys_on(data), stored)
    for item in items:
        if item.get("component_key") and (
            item["component_key"] not in ok or item.get("part") != OTHER_PART or not item.get("other_part_name")
        ):
            del item["component_key"]
    for line in lines:
        if line.get("component_key") and line["component_key"] not in ok:
            del line["component_key"]


def own_pending(db, user_id: str) -> list[dict]:
    """The pending components this person made (G3: in their own search,
    marked "pending"), newest first."""
    from app.reports.models import Component

    rows = (
        db.query(Component)
        .filter(Component.created_by == user_id, Component.status == PENDING)
        .order_by(Component.created_at.desc(), Component.id.desc())
        .limit(200)
    )
    return [info(row) for row in rows]


def forget_case(db, report_id: str) -> int:
    """A deleted case's pending components go with it (B.5; PDPA, as
    agreed), with their decisions -- unless another case uses one (its
    maker picked it from their own search there): it then moves to that
    case. In the caller's transaction; the number removed."""
    from app.reports.models import Component, QueueDecision, Report

    removed = 0
    for row in db.query(Component).filter(Component.created_case_id == report_id, Component.status == PENDING).all():
        other = (
            db.query(Report.id).filter(Report.id != report_id, cast(Report.data, String).like(f'%"{row.key}"%')).first()
        )
        if other is not None:
            row.created_case_id = other[0]
            continue
        db.query(QueueDecision).filter(QueueDecision.component_key == row.key).delete(synchronize_session=False)
        db.delete(row)
        removed += 1
    return removed
