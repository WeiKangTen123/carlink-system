"""The suggestions an intake reading leaves for a person to tick, kept on
the draft as data["second_look"] (reports/schema.SecondLook) and listed on
the Review step (dashboard components/intake/SecondLookPanel.tsx): the
parts only the zone reads found, the linked parts (contract 10) and the
sorter's finds (Detection Round 1). They reach damage_summary, and from
there Annex A, only through a person's tick. Parts already listed are left
out of the open ones; parts a person dismissed are never suggested again on
that draft. Also the "already listed" rules (covers_of, is_listed) and the
car's zones (ZONES) that the zone reads use.

The module's name is its first job's: ONE more Gemini call after the
reading that suggested parts near the damage. It measured no gain, was
switched off on 9 Nov 2026 (its strong models' 20 a day don't fit the free
tier) and is retired: data["second_look"]["status"] is "skipped" with
NOTE_OFF, as it always was while it was off. Old drafts' items it found,
and old run log rows of kind "second_look", still read.
"""
import logging
import threading
from typing import Callable, TypeVar

from app.ai import evidence, runs
from app.ai.keys import AiActor
from app.config import settings
from app.reports.taxonomy import (
    KNOWN_PARTS,
    UNDETERMINED_SUFFIX,
    known_part,
    split_side,
    unsided_part,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# What the Review step lists: past this, more ticks to read than parts found.
# Contract 9 (conflict #22): 16, the zone reads giving about 13 a case.
MAX_SUGGESTIONS = 16
# F2/F5 (the review's L7): at most this many cut suggestions are stored
# (surest first) -- the list rides on every GET and poll of the draft;
# cut_counts still counts every one cut.
MAX_CUT = 30
# The photos a suggestion says it was seen in (SecondLookItem.seen_in).
MAX_SEEN_IN = 12
CONFIDENCES = ["High", "Medium", "Low"]

NOTE_OFF = "The second look is switched off."

# ------------------------------------------------------------ the car's zones
#
# Which parts sit together (the zone reads' parts, ai/zone_read.py and
# intake/zones.py; the retired call took its candidates from them). The
# sides hold only what is on the side itself -- a rear lamp is "rear".
ZONES: dict[str, list[str]] = {
    "rear": [
        "Rear Bumper", "Rear Bumper Beam", "Left Rear Bumper Reflector", "Right Rear Bumper Reflector",
        "Boot Lid", "Boot Lid Lock", "Boot Lid Hinge", "Boot Lid Weatherstrip", "Boot Lid Inner Trim",
        "Left Boot Lid Lamp", "Right Boot Lid Lamp", "Left Tail Lamp", "Right Tail Lamp", "Rear End Panel",
        "Rear Windscreen", "Rear Number Plate", "Boot Floor Board", "Left Boot Side Trim", "Right Boot Side Trim",
        "Left Rear Quarter Panel", "Right Rear Quarter Panel", "Left Rear Wheel Arch Liner",
        "Right Rear Wheel Arch Liner", "Left Rear Wheel Arch Trim", "Right Rear Wheel Arch Trim", "Rear Floor Panel",
        "Parking Sensor", "Reversing Camera", "Exhaust System",
    ],
    "front": [
        "Front Bumper", "Front Bumper Beam", "Front Grille", "Bonnet", "Left Headlamp", "Right Headlamp",
        "Left Fog Lamp", "Right Fog Lamp", "Front Number Plate", "Left Front Fender", "Right Front Fender",
        "Left Front Wheel Arch Liner", "Right Front Wheel Arch Liner", "Left Front Wheel Arch Trim",
        "Right Front Wheel Arch Trim", "Front Windscreen", "Engine Undercover", "Radiator",
        "Air Conditioning Condenser", "Front Subframe", "Parking Sensor",
    ],
    # The window regulators are inside the doors, the tyres on the wheels,
    # the arch trims around them (the regulator, tyre and arch trim are
    # priced apart).
    "left": [
        "Left Front Fender", "Left Front Door", "Left Rear Door", "Left Front Door Glass", "Left Rear Door Glass",
        "Left Front Window Regulator", "Left Rear Window Regulator", "Left Wing Mirror", "Left Sill / Rocker Panel",
        "Left Rear Quarter Panel", "Left Front Wheel", "Left Rear Wheel", "Left Front Tyre", "Left Rear Tyre",
        "Left Front Wheel Arch Liner", "Left Rear Wheel Arch Liner", "Left Front Wheel Arch Trim",
        "Left Rear Wheel Arch Trim",
    ],
    "right": [
        "Right Front Fender", "Right Front Door", "Right Rear Door", "Right Front Door Glass", "Right Rear Door Glass",
        "Right Front Window Regulator", "Right Rear Window Regulator", "Right Wing Mirror",
        "Right Sill / Rocker Panel", "Right Rear Quarter Panel", "Right Front Wheel", "Right Rear Wheel",
        "Right Front Tyre", "Right Rear Tyre", "Right Front Wheel Arch Liner", "Right Rear Wheel Arch Liner",
        "Right Front Wheel Arch Trim", "Right Rear Wheel Arch Trim",
    ],
}
_NOT_A_PART = "Other / Not Listed"


# ------------------------------------------------------------ already listed


def covers_of(part: str) -> list[str]:
    """The damage-list names that mean `part` is listed already: the part
    itself, and its family's "(side undetermined)" name -- or, for a
    side-undetermined part, every sided name of its family. "Left Tail
    Lamp" is listed by "Tail Lamp (side undetermined)" (the reading saw a
    tail lamp it couldn't place) but not by "Right Tail Lamp". A car map
    part's family the same way (taxonomy.KNOWN_PARTS)."""
    family = unsided_part(part) or part
    if part.endswith(UNDETERMINED_SUFFIX):
        return [p for p in KNOWN_PARTS if (unsided_part(p) or p) == family]
    return [part] if family == part else [part, family]


def listed_parts(data: dict) -> set[str]:
    """The draft's damaged parts as canonical names: damage_summary, else
    the older damaged_parts list. Free text from a case filed before the
    taxonomy is read with the past-report rules (history.canonical_part)."""
    from app.parts.history import canonical_part

    items = [it.get("part") for it in (data.get("damage_summary") or []) if isinstance(it, dict)]
    names = [p for p in items if p] or [p for p in (data.get("damaged_parts") or []) if p]
    return {canonical_part(str(p)) or str(p) for p in names}


def is_listed(part: str, listed: set[str]) -> bool:
    return bool(set(covers_of(part)) & listed)


def other_side_listed(part: str, listed: set[str]) -> str | None:
    """The listed part of the same family on the other side ("Right Tail
    Lamp" for a suggested "Left Tail Lamp"), or None. A suggestion whose
    twin is listed may be the same damage read on the wrong side: the
    Review step says so beside it. A side-undetermined part has no other
    side (its sided names list it: covers_of)."""
    base, side = split_side(part)
    if side not in ("Left", "Right"):
        return None
    other = f"{'Right' if side == 'Left' else 'Left'} {base}"
    return other if known_part(other) and other in listed else None


def covers_for(item: dict) -> list[str]:
    """A suggestion's covers: covers_of its part -- but for an "Other
    side?" one (F3, other_side_of) without the listed name it was placed
    on, so that listed part doesn't count it as listed (and the Review step
    doesn't hide it); the other side's name still does."""
    names = covers_of(str(item.get("part") or ""))
    other = item.get("other_side_of")
    return [n for n in names if n != other] if other else names


def other_side_note(item: dict, listed: set[str]) -> str | None:
    """A suggestion's other_side_listed: other_side_listed of its part; for
    an "Other side?" one (F3) the listed part it was placed on, while it is
    listed -- the Review step's "The list already has Left Tail Lamp. Check
    this isn't the same damage on the other side."."""
    other = item.get("other_side_of")
    if other:
        return other if other in listed else None
    return other_side_listed(str(item.get("part") or ""), listed)


# ------------------------------------------------------------ time-boxed calls
# (the linked check's and the zone reads': ai/link_check.py, intake/zones.py)


class _ChainUntil:
    """The model chain, cut short once `stop` is set. call_structured walks
    it once per key; a call the time box gave up on must not go on to spend
    another model's allowance in the background."""

    def __init__(self, models: list[str], stop: threading.Event):
        self._models = list(models)
        self._stop = stop

    def __iter__(self):
        for model in self._models:
            if self._stop.is_set():
                return
            yield model


def _within(seconds: float, work: Callable[[threading.Event], T], attempts: runs.Attempts) -> T:
    """work(stop) on a thread of its own, given up after `seconds` (raises
    TimeoutError and sets stop). A thread can't be killed: one given up on
    finishes its current try, unrecorded, and stops (_ChainUntil). The run
    log's collector goes with it -- thread-locals don't."""
    stop = threading.Event()
    done = threading.Event()
    box: dict = {}

    def run() -> None:
        try:
            with runs.collecting(attempts):
                box["result"] = work(stop)
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc
        finally:
            done.set()

    threading.Thread(target=run, name="second-look", daemon=True).start()
    if not done.wait(seconds):
        stop.set()
        raise TimeoutError(f"no answer within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box["result"]


# ------------------------------------------------------------ the intake step


def _result(status: str, note: str | None = None, **fields) -> dict:
    return {"status": status, "note": note, "items": [], **fields}


_RANK = {c: i for i, c in enumerate(CONFIDENCES)}


def _listed_as(item: dict, listed: set[str], listed_keys: set) -> bool:
    """Whether a suggestion is on the damage list already (or on `listed`):
    a named "Other / Not Listed" by its name -- two unlisted parts are two
    -- anything else by covers_of."""
    if item["part"] == _NOT_A_PART:
        return item.get("key") in listed_keys
    if item.get("other_side_of"):
        return bool(set(covers_for(item)) & set(listed))
    return is_listed(item["part"], listed)


def _own_evidence(item: dict) -> dict:
    """A second-look find as the zone reads' are: its photo is its evidence
    (by "second_look", no box: it isn't asked for one) and seen_in; its
    note -- the model's few words on where and what -- its reason."""
    ref = item.get("photo_reference")
    if not item.get("reason"):
        item["reason"] = evidence.clean_reason(item.get("note"))
    if ref and not item.get("evidence"):
        item["evidence"] = [evidence.entry(ref, "second_look", reason=item["reason"], confidence=item.get("confidence"))]
    if ref and not item.get("seen_in"):
        item["seen_in"] = [ref]
    return item


def _join_twin(kept: dict, other: dict) -> None:
    """In place: `other` is the same part as `kept`, the surer of the two
    (_store sorts surest first). kept keeps its details; the reads that
    found other, its photos and its evidence join (one entry per photo,
    kept's photo first); its reason fills in only where kept has none."""
    kept["found_by"] = list(dict.fromkeys(list(kept.get("found_by") or []) + list(other.get("found_by") or [])))
    kept["seen_in"] = list(dict.fromkeys(list(kept.get("seen_in") or []) + list(other.get("seen_in") or [])))[
        :MAX_SEEN_IN]
    evidence.join(kept, other.get("evidence") or [])
    if not kept.get("reason") and other.get("reason"):
        kept["reason"] = other["reason"]
    if other.get("linked_from"):
        # Contract 10: the listed parts a linked twin hangs off.
        kept["linked_from"] = list(dict.fromkeys(list(kept.get("linked_from") or []) + list(other["linked_from"])))
        for name in ("link_type", "link_rule", "hit"):
            kept[name] = kept.get(name) or other.get(name)


def _links_mode() -> str:
    """settings.intake_links, "off" when the link table didn't load. Off:
    the links module isn't even imported -- with every new setting off,
    nothing of contract 10 can change what _store does."""
    mode = getattr(settings, "intake_links", "off")
    if mode not in ("shadow", "on"):
        return "off"
    from app.intake import links

    return mode if links.TABLE is not None else "off"


def _car_map_mode() -> str:
    """settings.intake_car_map: "off" (anything else too), "shadow" or "on".
    Off: the car map module isn't even imported."""
    mode = getattr(settings, "intake_car_map", "off")
    return mode if mode in ("shadow", "on") else "off"


def _with_links(db, report_id: str, data: dict, ai_draft: dict, kept: list[dict], dismissed: list[str],
                tables=None, *, shadow: bool = False, cut: list | None = None,
                l1: dict | None = None) -> tuple[list[dict], dict[str, dict]]:
    """Contract 10: the linked parts of this read (intake/links.build_all)
    against the list as it is now, beside the open suggestions `kept` --
    a part one of them is joins it instead (the joins, by key). tables:
    car_map.link_tables' answer (None: L1 as before); shadow: build from
    its shadow table instead of the shown one. The case's photos and, with
    settings.intake_links_catalogue, the catalogue's diagram neighbours
    from the database; the rest is build_links. cut (F2/F5): when a list is
    given, build_all adds what its caps cut to it. l1: the L1 table to
    build from without the car map (None: links.TABLE)."""
    from app.intake import links
    from app.intake.photos import ordered_photos

    vehicle = data.get("vehicle_info") if isinstance(data.get("vehicle_info"), dict) else {}
    listed = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    opts = links.options()
    neighbours = _catalogue_neighbours(report_id, vehicle, listed) if opts.catalogue else None
    return build_links(listed, kept, ordered_photos(db, report_id), ai_draft, dismissed, tables, shadow=shadow,
                       neighbours=neighbours, cut=cut, opts=opts, l1=l1)


def build_links(listed: list[dict], kept: list[dict], photos: list, ai_draft: dict, dismissed, tables=None, *,
                shadow: bool = False, neighbours: dict | None = None, cut: list | None = None, opts=None,
                strict: bool | None = None, l1: dict | None = None) -> tuple[list[dict], dict[str, dict]]:
    """_with_links without the database, for it and for the offline replay
    (scripts/bench/replay_sorter_hints.py): links.build_all on the listed
    items, the open suggestions `kept`, the case's photos (IntakePhoto rows
    or dicts) and ai_draft's zone_intact. With the assembly walk on
    (settings.intake_assembly_walk) and a stored walk, its signs too
    (intake/assembly_walk.from_settings), on whichever table is built; off,
    build_all is called as before. With the car map's facts (tables'
    info), each group also gets its "also check" words
    (car_map.add_also_check). opts: links.Options (None: the settings').
    strict (Detection Round 1, A2; None: settings.intake_intact_rule): a
    zone read's "intact" never demotes or drops a part the sorter saw
    damaged on a photo of it (sorter_hints.strict_intact); off, the lists
    as the reads left them. l1: the L1 table to build from when tables is
    None (None: links.TABLE; the L1 rule switches' table_now)."""
    from app.intake import assembly_walk, links, zones

    opts = opts if opts is not None else links.options()
    walk = assembly_walk.from_settings(ai_draft, settings)
    extra = {"walk": walk} if walk else {}
    if cut is not None:
        extra["cut"] = cut
    intact = zones.intact_of(ai_draft)
    if _strict_intact() if strict is None else strict:
        # The review's L4: never the reason the linked parts are lost -- on
        # any error, the intact lists as the reads left them.
        try:
            from app.intake import sorter_hints

            intact = sorter_hints.strict_intact(intact, photos)
        except Exception:
            logger.exception("Linked parts: couldn't apply the strict intact rule; the zone reads' lists stand")
    if tables is None:
        return links.build_all(listed, kept, photos, intact, links.TABLE if l1 is None else l1, opts,
                               dismissed=dismissed, neighbours=neighbours, **extra)
    table, info = (tables.shadow, tables.shadow_info) if shadow else (tables.shown, tables.shown_info)
    linked, joins = links.build_all(listed, kept, photos, intact, table, opts, dismissed=dismissed,
                                    neighbours=neighbours, info=info, **extra)
    if info is not None:
        from app.intake import car_map

        levels = links.levels_of(listed, photos, opts, **({"walk": extra["walk"]} if "walk" in extra else {}))
        car_map.add_also_check(linked, tables.car_map, levels, body_type=tables.body_type)
    return linked, joins


def open_links(linked: list[dict], listed: set[str], listed_keys: set[str], dismissed) -> list[dict]:
    """The linked parts _store shows (or keeps as cut): none on the list
    (_listed_as) or dismissed (by key, or an old draft's part name)."""
    return [it for it in linked if not _listed_as(it, listed, listed_keys)
            and it["key"] not in dismissed and it["part"] not in dismissed]


def _stored_links(db, report_id: str, session, data: dict, ai_draft: dict, kept: list[dict], dismissed: list[str],
                  listed: set[str], listed_keys: set[str], cut: list | None = None) -> list[dict]:
    """Contract 10, for _store (which calls it inside its protection): the
    linked parts to show after the open suggestions `kept`, [] unless
    intake_links is "on". "on": those a zone read (or the second look)
    found too join that suggestion in `kept`, in place; the listed and
    dismissed ones go. "shadow": they go on the AI draft only
    (session.ai_draft["link_suggestions"]; [] when they couldn't be worked
    out). "off": nothing at all, not even an import.

    The car map (settings.intake_car_map, K1-design.md 3, S1): "off"
    changes nothing here; "on" builds from the map's table (L1 when the
    map can't be used) with its group fields; "shadow" builds from L1 as
    when off and from the map's table beside it, kept on the AI draft only
    (session.ai_draft["car_map_suggestions"], for the replay and the log;
    [] when it couldn't be worked out).

    cut (F2/F5): when a list is given and the mode is "on", the linked
    parts the caps cut -- not listed, not dismissed -- are added to it.

    The L1 rule switches (settings.l1_rule_switches, intake/l1_switches.py):
    "off" changes nothing here (the L1 table as loaded); "on" builds from
    the L1 table without the rules an admin switched off now -- the car
    map's tables too, where they fall back to L1."""
    from app.reports.schema import SecondLookItem

    mode = _links_mode()
    if mode == "off":
        return []
    from app.intake import l1_switches

    # links.TABLE itself while the switches are off: nothing read.
    l1 = l1_switches.table_now()
    tables = None
    if _car_map_mode() != "off":
        from app.intake import car_map

        vehicle = data.get("vehicle_info") if isinstance(data.get("vehicle_info"), dict) else {}
        tables = car_map.link_tables(l1, vehicle)
    link_cut: list[dict] | None = [] if cut is not None and mode == "on" else None
    try:
        linked, joins = _with_links(db, report_id, data, ai_draft, kept, dismissed, tables, l1=l1,
                                    **({"cut": link_cut} if link_cut is not None else {}))
    except Exception:
        logger.exception("Second look for %s: couldn't work out the linked parts", report_id)
        linked, joins = [], {}
        link_cut = None
    extra: dict = {}
    if tables is not None and tables.shadow is not None:
        try:
            mapped, _ = _with_links(db, report_id, data, ai_draft, kept, dismissed, tables, shadow=True, l1=l1)
            mapped = open_links(mapped, listed, listed_keys, dismissed)
            extra["car_map_suggestions"] = [SecondLookItem.model_validate(it).model_dump() for it in mapped]
        except Exception:
            logger.exception("Second look for %s: couldn't work out the car map's linked parts", report_id)
            extra["car_map_suggestions"] = []
    if mode == "shadow":
        session.ai_draft = {**ai_draft, "link_suggestions": [
            SecondLookItem.model_validate(it).model_dump() for it in linked], **extra}
        return []
    if extra:
        session.ai_draft = {**ai_draft, **extra}
    for it in kept:
        if it["key"] in joins:
            _join_twin(it, joins[it["key"]])
    if link_cut:
        cut.extend(open_links(link_cut, listed, listed_keys, dismissed))
    return open_links(linked, listed, listed_keys, dismissed)


def _catalogue_neighbours(report_id: str, vehicle: dict, listed: list[dict]) -> dict | None:
    """settings.intake_links_catalogue: the parts catalogue's diagram
    neighbours of the listed parts (parts/catalogue.diagram_neighbours), for
    the read's make, model and year. Cache only -- the stored catalogue
    rows, never a web request -- so it neither slows nor fails the reading:
    a cold cache answers {}, and any error is logged and leaves the linked
    parts to the table alone (None). Imported only when on."""
    try:
        from app.parts import catalogue

        parts = [str(it.get("part")) for it in listed if it.get("part")]
        return catalogue.diagram_neighbours(vehicle.get("make"), vehicle.get("model"), catalogue.case_year(vehicle),
                                            parts)
    except Exception:
        logger.exception("Second look for %s: no catalogue neighbours this time", report_id)
        return None


def keep_cut_on() -> bool:
    """F2/F5: settings.intake_keep_cut is "on"."""
    return getattr(settings, "intake_keep_cut", "off") == "on"


def _strict_intact() -> bool:
    """Detection Round 1, A2: settings.intake_intact_rule is "strict"."""
    return getattr(settings, "intake_intact_rule", "old") == "strict"


def _round1_active() -> bool:
    """Detection Round 1: A1 (settings.intake_sorter_hints) not "off", or A2
    (settings.intake_intact_rule) not "old" -- else nothing of it runs, not
    even an import."""
    return (getattr(settings, "intake_sorter_hints", "off") in ("shadow", "on")
            or getattr(settings, "intake_intact_rule", "old") in ("shadow", "strict"))


def _sorter_items(db, report_id: str, session, ai_draft: dict, shown: list[dict], dismissed: list[str],
                  listed: set[str], vehicle: dict) -> list[dict]:
    """Detection Round 1 (intake/sorter_hints.py), for _store: the
    suggestions to show after the linked parts -- A2's (intake_intact_rule
    "strict": a part the sorter saw damaged that a zone read called intact)
    and A1's (intake_sorter_hints "on": a part only the sorter saw). In
    "shadow" each rule's go on the AI draft only (session.ai_draft[
    "sorter_suggestions"], counted at sign-off: accuracy), worked out as
    that rule alone would show them. shown: every suggestion a read made --
    shown, cut by the limit, or decided; those, the list's parts and the
    dismissed are never suggested again (compared without their side). The
    sorter's boxes go through evidence.finish with each photo's facts
    (pipeline.photo_facts), as every other finding's."""
    from app.intake import sorter_hints, zones
    from app.intake.photos import ordered_photos
    from app.intake.pipeline import photo_facts

    hints, rule = sorter_hints.hints_mode(), sorter_hints.intact_rule()
    photos = ordered_photos(db, report_id)
    common = dict(listed=listed, shown=shown, dismissed=dismissed, zone_intact=zones.intact_of(ai_draft),
                  facts={p.id: photo_facts(p) for p in photos})
    out: list[dict] = []
    shadow: list[dict] = []
    if rule == "strict":
        found = sorter_hints.find(photos, hints=hints != "off", strict_rule=True, **common)
        out, seen = list(found.intact), list(found.hints)
    else:
        if rule == "shadow":
            # A2's trial as if A1 were off (the second review's N6): the
            # sorter's own cards -- shown, or decided on a re-read -- are not
            # "suggestions" it must leave out, so the same part may be an A1
            # card and an A2 shadow item; at sign-off a part a person put on
            # the list from a card is counted as prompted, never as A2's hit
            # (accuracy._shadow).
            trial = dict(common, shown=[it for it in shown if it.get("source") != sorter_hints.SOURCE])
            shadow += sorter_hints.find(photos, hints=False, strict_rule=True, **trial).intact
        seen = sorter_hints.find(photos, hints=True, strict_rule=False, **common).hints if hints != "off" else []
    if hints == "on":
        out += seen
    elif hints == "shadow":
        shadow += seen
    if "shadow" in (hints, rule):
        from app.parts.prefill import row_name

        for it in shadow:
            it["name"] = row_name(db, it["part"], vehicle)
        session.ai_draft = {**(session.ai_draft or {}), "sorter_suggestions": shadow}
    return out


# F2/F5: what the Review step's folded "More (N)" block may say of a cut
# item, by its cut_reason (the dashboard words its own; these are the
# plan's).
CUT_NOTES = {"limit": "Not shown (limit).", "intact": "A zone read called it not damaged."}


def tidy_cut(cut: list[dict], shown: list[dict]) -> list[dict]:
    """F2/F5: the cut suggestions to keep, in order: each with its key, once
    per part, and none that a shown item (open or decided) already is --
    twins as _store joins them (a sided name and its "(side undetermined)"
    one are one part)."""
    from app.parts.prefill import item_key

    out: list[dict] = []
    for it in cut:
        if not isinstance(it, dict) or not it.get("part"):
            continue
        it["key"] = it.get("key") or item_key(it) or it["part"]
        if any(_listed_as(it, {str(k.get("part") or "")}, {str(k.get("key") or "")}) for k in shown + out
               if isinstance(k, dict)):
            continue
        out.append(it)
    return out


def cut_counts(cut: list[dict]) -> dict[str, int]:
    """F2/F5: {cut_reason: how many} of the cut suggestions."""
    counts: dict[str, int] = {}
    for it in cut:
        reason = str(it.get("cut_reason") or "limit")
        counts[reason] = counts.get(reason, 0) + 1
    return dict(sorted(counts.items()))


def split_settled(items: list[dict], data: dict) -> tuple[list[dict], list[dict]]:
    """(the suggestions still open, those a person settled): settled is
    dismissed -- its key, or on an old draft its part, in
    second_look.dismissed -- or on the damage list already (_listed_as).
    The Review step lists the open ones; the settled ones stay in items
    for "Show decided" and undo (_store)."""
    from app.parts.prefill import item_key

    look = data.get("second_look") if isinstance(data.get("second_look"), dict) else {}
    dismissed = set(look.get("dismissed") or [])
    listed = listed_parts(data)
    listed_keys = {item_key(it) for it in data.get("damage_summary") or [] if isinstance(it, dict)}
    open_items, settled = [], []
    for it in items:
        key = str(it.get("key") or it.get("part") or "")
        gone = key in dismissed or it.get("part") in dismissed or _listed_as(it, listed, listed_keys)
        (settled if gone else open_items).append(it)
    return open_items, settled


def _store(report_id: str, result: dict) -> None:
    """Writes the suggestions onto the draft as data["second_look"], against
    the form as it is now.

    Contract 9 (conflict #13): rebuilt on every read from the parts only
    the zone reads found (IntakeSession.ai_draft["zone_suggestions"],
    pipeline's option B split) and this second look's own items -- so the
    zone suggestions show whether the second look ran, failed or is
    switched off. Each gets its key (prefill.item_key). Those listed or
    dismissed by then are left out of the open ones, the rest named in the
    firm's words, surest first, one per part (a sided name and its "(side
    undetermined)" twin are one: the surer kept, the other's reads, photos
    and evidence joined to it), at most MAX_SUGGESTIONS; other_side_listed
    against the form. What a person decided -- dismissed, decisions -- is
    kept (pipeline.merge_redraft carries second_look over a re-read), and
    so are the suggestions they decided on, after the open ones (outside
    MAX_SUGGESTIONS): a dismissed one, and one on the list by an add still
    standing -- as the previous read stored it (what the person decided
    on), else as this read found it; one per key, never joined to a twin.
    The panel hides them from its list; "Show decided" and undo use them
    -- on the case page too, where no read comes again. A part a person
    listed by hand stays out. reads are this reading's
    (ai_draft["zone_reads"]); the re-check's answer, about the open items
    this replaces, goes.

    Contract 10 (settings.intake_links): "off" changes nothing here, byte
    for byte. "shadow": the linked parts go on the AI draft only
    (ai_draft["link_suggestions"], counted at sign-off), second_look as
    when off. "on": they follow the open suggestions in items (their own
    cap, intake_links_max, outside MAX_SUGGESTIONS), skipped when listed or
    dismissed like any; one that a zone read (or the second look) found
    too is that suggestion, with the listed part it hangs off joined."""
    from app.parts.prefill import item_key, row_name
    from app.reports.db import SessionLocal
    from app.reports.models import IntakeSession, Report
    from app.reports.schema import SecondLook
    from app.reports.suggestions import standing

    db = SessionLocal()
    try:
        report = db.get(Report, report_id)
        session = db.get(IntakeSession, report_id)
        if report is None or session is None or report.status != "intake":
            return
        data = dict(report.data or {})
        previous = data.get("second_look") or {}
        dismissed = list(previous.get("dismissed") or [])
        decisions = list(previous.get("decisions") or [])
        ai_draft = session.ai_draft or {}
        zone_items = [dict(it) for it in ai_draft.get("zone_suggestions") or [] if isinstance(it, dict) and it.get("part")]
        reads = [r for r in ai_draft.get("zone_reads") or [] if isinstance(r, str)]
        listed = listed_parts(data)
        listed_keys = {item_key(it) for it in data.get("damage_summary") or [] if isinstance(it, dict)}
        vehicle = data.get("vehicle_info") or {}
        added = {key for key, still in standing(decisions).items() if any(d.get("action") == "added" for d in still)}
        items: list[dict] = []
        decided: dict[str, dict] = {}
        previous_items = [dict(it) for it in previous.get("items") or [] if isinstance(it, dict) and it.get("part")]
        found = zone_items + [_own_evidence(dict(it)) for it in result.get("items") or []]
        # The previous read's first: an open one of those is left for this
        # read to suggest again (or not); a decided one is kept as the
        # person saw it.
        for n, it in enumerate(previous_items + found):
            it["key"] = it.get("key") or item_key(it) or it["part"]
            # An old dismissed list holds part names: the keys of canonical parts.
            gone = it["key"] in dismissed or it["part"] in dismissed
            if gone or _listed_as(it, listed, listed_keys):
                if gone or it["key"] in added:
                    decided.setdefault(it["key"], it)
                continue
            if n >= len(previous_items):
                items.append(it)
        # Wave 2 E11 (the review's M5): a "wrong end" zone read's find
        # (wrong_end_note) after every other suggestion; none has one unless
        # settings.intake_zone_wrong_end is "keep", and then the order of the
        # rest is as before.
        items.sort(key=lambda it: (bool(it.get("wrong_end_note")), _RANK.get(it.get("confidence"), len(CONFIDENCES)),
                                   it.get("source") != "kit"))
        kept: list[dict] = []
        for it in items:
            # "Left Tail Lamp" and "Tail Lamp (side undetermined)" both: one
            # lamp seen twice, the surer kept -- ticking both would list it
            # twice. A zone read and the second look naming the same part:
            # the surer too. What the other saw joins it.
            twin = next((k for k in kept if _listed_as(it, {k["part"]}, {k["key"]})), None)
            if twin is not None:
                if it.get("wrong_end_note") and not twin.get("wrong_end_note"):
                    continue  # E11: a part a read genuinely found stands as it was found
                _join_twin(twin, it)
                continue
            kept.append(it)
        settled = list(decided.values())
        # F2/F5 (settings.intake_keep_cut "on"): what the caps cut is kept
        # apart (SecondLook.cut). None while off: nothing of it runs.
        cut: list[dict] | None = [] if keep_cut_on() else None
        if cut is not None:
            cut.extend({**it, "cut_reason": "limit"} for it in kept[MAX_SUGGESTIONS:])
        kept = kept[:MAX_SUGGESTIONS]
        # Never the reason the suggestions are lost: on any failure -- the
        # mode itself too (the links module, or a link table it can't load,
        # failing to import: review M2) -- the read's other suggestions are
        # stored as they are.
        try:
            linked = _stored_links(db, report_id, session, data, ai_draft, kept, dismissed, listed, listed_keys,
                                   **({"cut": cut} if cut is not None else {}))
        except Exception:
            logger.exception("Second look for %s: couldn't work out the linked parts", report_id)
            linked = []
        # Detection Round 1 (settings.intake_sorter_hints, intake_intact_rule;
        # intake/sorter_hints.py): the parts the sorter saw damaged that no
        # read listed or suggested, after the open suggestions and the
        # linked parts. Both at their defaults: none, nothing of it runs.
        # Never the reason the other suggestions are lost.
        sorter: list[dict] = []
        if _round1_active():
            try:
                # Every suggestion a read made: the open ones before the cut
                # to MAX_SUGGESTIONS too (the review's L2), the linked parts,
                # the decided ones.
                sorter = _sorter_items(db, report_id, session, ai_draft, items + linked + settled, dismissed, listed,
                                       vehicle)
            except Exception:
                logger.exception("Second look for %s: couldn't work out the sorter's finds", report_id)
                sorter = []
        cut = tidy_cut(cut, kept + linked + sorter + settled) if cut else []
        for it in kept + linked + sorter + settled + cut:
            it["name"] = row_name(db, it["part"], vehicle)
            it["covers"] = covers_for(it)
            it["other_side_listed"] = other_side_note(it, listed)
        items = [evidence.settle(it) for it in kept + linked + sorter + settled]
        extra = {"cut": [evidence.settle(it) for it in cut[:MAX_CUT]], "cut_counts": cut_counts(cut)} if cut else {}
        stored = SecondLook(
            status=result["status"], model=result.get("model"), note=result.get("note"),
            scope=result.get("scope"), seconds=result.get("seconds"),
            photos_sent=result.get("photos_sent") or 0, candidates=result.get("candidates") or 0,
            items=items, dismissed=dismissed, reads=reads, decisions=decisions, **extra,
        )
        report.data = {**data, "second_look": stored.model_dump()}
        db.commit()
    finally:
        db.close()


def run_for_intake(report_id: str, actor: AiActor) -> None:
    """data["second_look"] for a draft the reading has just saved
    (intake/pipeline._read): the read's suggestions (_store), status
    "skipped" with NOTE_OFF -- the retired call asks nothing. Never raises:
    whatever happens, the draft keeps the reading."""
    result = _result("skipped", NOTE_OFF, seconds=0.0)
    try:
        _store(report_id, result)
    except Exception:
        logger.exception("Second look for %s: couldn't save its answer", report_id)
