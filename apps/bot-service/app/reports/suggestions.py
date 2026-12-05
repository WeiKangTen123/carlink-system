"""What people decide about the AI's suggestions (contract 9, sections 4.3-4.5).

A suggestion is a part the AI thinks may be damaged but did not put on the
damage list: one only a zone read found (option B, intake/zones.py) or one
the second look named (ai/second_look.py). They live in
data["second_look"]["items"] and are never a finding until a person adds
one. The server owns data["second_look"]: a whole-draft save never changes
it (api/intake.save_intake_data, PUT /reports/{id}), only the decide
endpoints do, which stamp who and when:

    POST /intake/{id}/suggestions    a draft (api/intake.py)
    POST /reports/{id}/suggestions   a filed case (api/main.py)

    body {"key", "action": "add" | "dismiss" | "undo", "looked"}

  add      the suggestion becomes a damage item (item_from_suggestion),
           human_verified, added_from "suggestion"; a part already listed
           is not added twice (item null);
  dismiss  its key goes into second_look.dismissed: never suggested again on
           this case, through re-reads and filing;
  undo     takes back the key's latest decision still standing: a dismissal
           leaves dismissed, an added item leaves the list (and never goes
           into data.dismissed_parts -- that is "a listed part removed", a
           different thing).

Each decision is a SuggestionDecision in second_look.decisions, and a
history entry (suggestion_added / _dismissed / _undone) naming the part
only. The suggestion itself stays in second_look.items: the panel hides the
listed and dismissed ones, and "Show decided" and undo keep their evidence.

Also here: the "@<photo id>" -> "P07" relabel at filing (relabel_item,
relabel_second_look) and the decisions still standing (standing), which the
AI-accuracy record reads at sign-off (reports/accuracy.py).

Contract 10 (linked parts, settings.intake_links "on"): an added part's own
linked parts join the suggestions (intake/links.for_parent: an added Rear
End Panel hit hard brings what sits on and behind it), and an undo of that
add takes back those still undecided; a linked part added keeps where it
hangs off and, when the table flags a strip-down or it is in that bucket,
needs_strip_down ("Confirm at strip-down").

Pure: no database, no request; the endpoints hold the transaction.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.intake.photos import photo_label
from app.parts.prefill import item_key, item_source, row_name
from app.reports.schema import MAX_DECISIONS, DamageSummaryItem, SecondLook, SecondLookItem, SuggestionDecision
from app.reports.taxonomy import OTHER_PART, damage_type_from_tokens, firm_condition

ACTIONS = ("add", "dismiss", "undo")
# SuggestionDecision.action -> its history entry.
HISTORY = {"added": "suggestion_added", "dismissed": "suggestion_dismissed", "undone": "suggestion_undone"}
# A key is a part name (prefill.item_key); anything longer is no key of ours.
MAX_KEY = 200

logger = logging.getLogger(__name__)


class UnknownSuggestion(Exception):
    """No suggestion (or decision to take back) with that key on this case."""


def key_of(item: dict) -> str:
    """A suggestion's key: its own, or -- an item stored before keys -- its
    part, which is the key of a canonical part."""
    return str(item.get("key") or item.get("part") or "")


def _find(items: list, key: str) -> dict | None:
    return next((it for it in items if isinstance(it, dict) and key_of(it) == key), None)


def standing(decisions: list) -> dict[str, list[dict]]:
    """key -> its decisions still standing, oldest first: each "undone"
    takes back the latest standing one of its key, so add, undo, dismiss
    leaves the dismissal."""
    out: dict[str, list[dict]] = {}
    for d in decisions or []:
        if not isinstance(d, dict) or not d.get("key"):
            continue
        mine = out.setdefault(str(d["key"]), [])
        if d.get("action") == "undone":
            if mine:
                mine.pop()
        elif d.get("action") in ("added", "dismissed"):
            mine.append(d)
    return out


def _listed(sug: dict, data: dict) -> bool:
    """Whether the suggestion's part is on the damage list already: a named
    "Other / Not Listed" by its name (two unlisted parts are two), any other
    part by its covers -- its own name and the names that stand for it, as
    the panel hides it (second_look.covers_of)."""
    from app.ai.second_look import covers_of, listed_parts

    items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    if key_of(sug) in {item_key(it) for it in items}:
        return True
    part = str(sug.get("part") or "")
    if part == OTHER_PART:
        return False
    covers = [c for c in sug.get("covers") or [] if isinstance(c, str)] or covers_of(part)
    return bool(set(covers) & listed_parts(data))


def item_from_suggestion(sug: dict) -> dict:
    """The damage item a person adds from a suggestion: what the AI said
    about the part (its words, reason, evidence, the reads and photos that
    found it, the re-check's answer) on the photo of its best evidence, with
    that photo's box when the AI drew it -- so the table draws it as it
    drew the suggestion -- and the AI's confidence. Checked by the person
    who added it (human_verified), and marked as come from a suggestion
    (added_from).
    One builder for both pages (conflict #10).

    Contract 10: a linked part's evidence by "link" is its listed part's
    photo -- why it is suggested, not a photo of it -- so it is never the
    item's own photo (review L2): its photo is its best other evidence (a
    sorter's tag, the linked check's box), else none; the "link" entry
    stays in its evidence as the reason."""
    evidence = [e for e in sug.get("evidence") or [] if isinstance(e, dict) and e.get("photo")]
    own = [e for e in evidence if e.get("by") != "link"]
    best = own[0] if own else None
    photo = best["photo"] if best else (sug.get("photo_reference") or None)
    # bbox_2d is the AI's box (the table and the evidence viewer label it
    # "AI box"): a sorter's box stays on its evidence entry, as "Sorter's
    # box", and the item gets none.
    box = (best.get("box") or None) if best and best.get("box_kind") == "ai" else None
    tokens = list(sug.get("condition_tokens") or [])
    condition = sug.get("condition") or None
    damage_type = sug.get("damage_type") or None
    # As drafting does (extraction._firm_condition) and POST /damage-items:
    # the condition is the firm's words, or the word for the damage type;
    # words with no type give the type they imply.
    if not condition:
        tokens, condition = firm_condition(tokens, damage_type)
    if not damage_type and tokens:
        damage_type = damage_type_from_tokens(tokens)
    # Contract 10: a linked part keeps where it hangs off. One the table
    # flags for a strip-down, or in the "Confirm at strip-down" bucket, is
    # to be confirmed at strip-down until a person edits its condition.
    # Hidden alone is not that (review L1): a boot lid's lock or hinge is
    # seen once the lid is opened, a door's trim from inside.
    strip_down = bool(sug.get("needs_strip_down")) or sug.get("bucket") == "strip_down"
    links = {"linked_from": [str(k) for k in sug.get("linked_from") or [] if k], "link_type": sug.get("link_type"),
             "hidden": bool(sug.get("hidden")), "needs_strip_down": strip_down}
    return DamageSummaryItem(
        part=str(sug.get("part") or ""), other_part_name=sug.get("other_part_name"),
        damage_type=damage_type, condition_tokens=tokens, condition=condition,
        severity=sug.get("severity"), remarks=sug.get("remarks"),
        photo_reference=photo, bbox_2d=box, ai_confidence=sug.get("confidence"), human_verified=True,
        seen_in=list(sug.get("seen_in") or []), found_by=list(sug.get("found_by") or []),
        reason=sug.get("reason"), evidence=evidence, check=sug.get("check"), added_from="suggestion", **links,
    ).model_dump()


def relinked(item: dict, data: dict, look: dict, ai_draft: dict | None = None, cut: list | None = None) -> list[dict]:
    """Contract 10: the new linked suggestions of a part just put on the
    list (links.for_parent), named as second_look._store names them --
    only while settings.intake_links is "on" and the table loaded; [] on
    any failure (an add never fails for them). ai_draft: the case's AI
    draft (IntakeSession.ai_draft, or Report.ai_draft once filed): with
    the assembly walk on, its stored walk (ai_draft["assembly_walk"]) acts
    on the re-link as on the read's (assembly_walk.from_settings); None,
    or the walk off: as before. cut (F2/F5): when a list is given, what
    for_parent's caps cut is added to it, named the same way. The L1 rule
    switches (settings.l1_rule_switches "on"): built from the L1 table
    without the rules an admin switched off now (l1_switches.table_now);
    off, the table as loaded."""
    from app.config import settings
    from app.intake import links

    try:
        opts = links.options()
        if opts.mode != "on" or links.TABLE is None:
            return []
        from app.ai.second_look import other_side_listed
        from app.intake import l1_switches

        # links.TABLE itself while the switches are off: nothing read.
        l1 = l1_switches.table_now()

        vehicle = data.get("vehicle_info") if isinstance(data.get("vehicle_info"), dict) else {}
        case = {**data, "second_look": look}
        walk = None
        if ai_draft is not None and getattr(settings, "intake_assembly_walk", "off") == "on":
            from app.intake import assembly_walk

            walk = assembly_walk.from_settings(ai_draft, settings)
        extra = {"walk": walk} if walk is not None else {}
        mine: list[dict] | None = [] if cut is not None else None
        if getattr(settings, "intake_car_map", "off") == "on":
            # The car map (K4): the shown table is the map's, with its
            # group fields; "shadow" relinks from L1 as when off.
            from app.intake import car_map

            tables = car_map.link_tables(l1, vehicle, mode="on")
            found = links.for_parent(item, case, [], tables.shown, opts, info=tables.shown_info, **extra,
                                     **({"cut": mine} if mine is not None else {}))
            if tables.shown_info is not None:
                listed_items = [it for it in data.get("damage_summary") or [] if isinstance(it, dict)]
                car_map.add_also_check(found, tables.car_map, links.levels_of(listed_items, [], opts, **extra),
                                       body_type=tables.body_type)
        else:
            found = links.for_parent(item, case, [], l1, opts, **extra,
                                     **({"cut": mine} if mine is not None else {}))
        listed = {str(it.get("part")) for it in data.get("damage_summary") or [] if isinstance(it, dict)}
        out = []
        for it in found:
            it["name"] = row_name(None, it["part"], vehicle)
            it["other_side_listed"] = other_side_listed(it["part"], listed)
            out.append(SecondLookItem.model_validate(it).model_dump())
        if mine:
            for it in mine:
                it["name"] = row_name(None, it["part"], vehicle)
                it["other_side_listed"] = other_side_listed(it["part"], listed)
                cut.append(SecondLookItem.model_validate(it).model_dump())
        return out
    except Exception:
        logger.exception("Linked parts of an added %s: none this time", item.get("part"))
        return []


def _keep_cut() -> bool:
    from app.ai.second_look import keep_cut_on

    return keep_cut_on()


def _set_cut(look: dict, cut: list[dict]) -> None:
    """In place: look's cut list (at most second_look.MAX_CUT) and its
    counts, both left out when empty (as SecondLook dumps them). The counts
    are the stored ones changed by what left or joined the list (by key),
    so the cut ones past MAX_CUT stay counted (the review's L7)."""
    from app.ai.second_look import MAX_CUT, cut_counts

    before = [it for it in look.get("cut") or [] if isinstance(it, dict)]
    counts = dict(look.get("cut_counts") or cut_counts(before))
    had, now = {key_of(it) for it in before}, {key_of(it) for it in cut}
    for it in before:
        if key_of(it) not in now:
            reason = str(it.get("cut_reason") or "limit")
            counts[reason] = counts.get(reason, 0) - 1
    for reason, n in cut_counts([it for it in cut if key_of(it) not in had]).items():
        counts[reason] = counts.get(reason, 0) + n
    counts = {reason: n for reason, n in sorted(counts.items()) if n > 0}
    if cut or counts:
        look["cut"], look["cut_counts"] = cut[:MAX_CUT], counts
    else:
        look.pop("cut", None)
        look.pop("cut_counts", None)


def with_cut(look: dict, more: list[dict]) -> None:
    """F2/F5, in place: `more` (a re-link's cut linked parts) joined to
    look's cut list -- none that items already has (open or decided), each
    part once (second_look.tidy_cut); and any cut one items now has, out."""
    from app.ai.second_look import tidy_cut

    items = [it for it in look.get("items") or [] if isinstance(it, dict)]
    _set_cut(look, tidy_cut([dict(it) for it in list(look.get("cut") or []) + list(more or [])], items))


def _uncut(look: dict, held: dict) -> dict:
    """F2/F5, in place: a cut suggestion a person decides on moves into
    items (where "Decided" and undo find it), keeping its cut_reason; the
    rest of cut stays. Returns it as it is in items."""
    item = dict(held)
    look["items"] = list(look.get("items") or []) + [item]
    _set_cut(look, [it for it in look.get("cut") or [] if it is not held])
    return item


def without_orphans(items: list, data: dict, look: dict) -> list:
    """The suggestions without the linked parts nobody decided on that hang
    off no listed part any more (contract 10: an undone add takes back the
    links it brought)."""
    listed = {item_key(it) for it in data.get("damage_summary") or [] if isinstance(it, dict)}
    decided = set(look.get("dismissed") or []) | {k for k, still in standing(look.get("decisions") or []).items() if still}
    return [it for it in items if not (
        isinstance(it, dict) and it.get("source") == "link" and it.get("linked_from")
        and key_of(it) not in decided and not set(it["linked_from"]) & listed)]


def with_relinks(data: dict, new_items: list, ai_draft: dict | None = None) -> dict | None:
    """Contract 10: data["second_look"] with the linked parts of new_items --
    parts a person just put on the list by hand (the wizard's autosave, the
    case page's POST /damage-items) -- joined to the suggestions, each by
    relinked() against the list as it is now, in turn (ai_draft: the
    case's AI draft, for the assembly walk). None when nothing joined:
    intake_links not "on", no second look yet (the next read links the
    whole list), nothing new. A copy; data is left as it is."""
    from app.config import settings

    look = data.get("second_look") if isinstance(data, dict) else None
    items = [it for it in new_items or [] if isinstance(it, dict) and it.get("part")]
    # Off and shadow: not even the table is loaded for it.
    if getattr(settings, "intake_links", "off") != "on" or not isinstance(look, dict) or not items:
        return None
    look = dict(look)
    joined = False
    for item in items:
        # F2/F5 (settings.intake_keep_cut "on"): what the re-link's caps
        # cut joins look's cut list. Off: relinked as before.
        cut: list[dict] | None = [] if _keep_cut() else None
        found = relinked(item, data, look, ai_draft, **({"cut": cut} if cut is not None else {}))
        if found:
            look["items"] = list(look.get("items") or []) + found
            joined = True
        if cut or (found and look.get("cut")):
            with_cut(look, cut or [])
            joined = True
    return look if joined else None


def relinks_of(before: dict | None, after: dict) -> list[dict]:
    """The suggestions with_relinks joined: those of `after` (its answer)
    whose key `before` (the second_look it was given) hasn't got. An
    autosave answers these as "linked" -- new items only, no decision -- so
    the wizard can add them to its own copy: an autosave answer landing
    after a decision's would otherwise put the older decisions back
    (contract 10 review L7)."""
    had = {key_of(it) for it in (before or {}).get("items") or [] if isinstance(it, dict)}
    return [it for it in after.get("items") or [] if isinstance(it, dict) and key_of(it) not in had]


def by_hand(before: list, after: list) -> list[dict]:
    """The items of `after` a person put on the list by hand since `before`
    (the wizard's autosave): a key `before` doesn't have -- a part added or
    renamed -- and not from a suggestion (decide() lists those and links
    their parts itself)."""
    had = {item_key(it) for it in before or [] if isinstance(it, dict)}
    return [it for it in after or [] if isinstance(it, dict) and it.get("part")
            and it.get("added_from") != "suggestion" and item_key(it) not in had]


def _same_condition(a: dict, b: dict) -> bool:
    return (a.get("condition") or None) == (b.get("condition") or None) and \
        list(a.get("condition_tokens") or []) == list(b.get("condition_tokens") or [])


def clear_strip_down(item: dict, before: dict | None) -> None:
    """In place, contract 10 (owner default 2): an item added from a hidden
    linked part keeps needs_strip_down ("Confirm at strip-down") until a
    person edits its condition. Cleared when it differs from `before` (the
    item as stored), and when there is no stored item of its key: the flag
    is the server's alone (item_from_suggestion), never the browser's. Left
    out rather than false, as the model dumps it (schema LINK_ITEM_DEFAULTS),
    so a list that never had one is unchanged byte for byte."""
    if not item.get("needs_strip_down"):
        return
    if before is None or not before.get("needs_strip_down") or not _same_condition(item, before):
        item.pop("needs_strip_down", None)


def kept_strip_down(items: list, stored: list) -> None:
    """clear_strip_down on each item of a whole-list save (the wizard's
    autosave) against the stored list, matched by key."""
    by_key: dict[str, dict] = {}
    for it in stored or []:
        if isinstance(it, dict):
            by_key.setdefault(item_key(it), it)
    for it in items or []:
        if isinstance(it, dict):
            clear_strip_down(it, by_key.get(item_key(it)))


@dataclass
class Decided:
    """What decide() did. data: the case data with second_look (and the
    damage list) as they are now. action: the decision recorded, None when
    nothing changed (a repeated click). item / item_index: the item added,
    or the one an undo took off the list, and its place there. listed:
    "added" | "removed" when the damage list changed (the case page then
    syncs Annex A), else None. part: the part's name for the history."""
    data: dict
    action: str | None = None
    item: dict | None = None
    item_index: int | None = None
    listed: str | None = None
    part: str = ""
    second_look: dict = field(default_factory=dict)

    def answer(self) -> dict:
        return {"second_look": self.second_look, "item": self.item, "item_index": self.item_index}


def _now() -> str:
    # As the field review stamps its marks (review._now).
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _with_list(data: dict, damage_summary: list[dict]) -> dict:
    return {**data, "damage_summary": damage_summary,
            "damaged_parts": [it.get("part") for it in damage_summary if it.get("part")]}


def decide(data: dict, key: str, action: str, looked: bool, user, where: str,
           ai_draft: dict | None = None) -> Decided:
    """One person's add / dismiss / undo on the suggestion `key` (see the
    module's docstring), on a copy of `data`. Raises UnknownSuggestion when
    the case has no such suggestion -- nor, for an undo, a decision on it;
    ValueError for an action that isn't one of ACTIONS. A repeated click
    changes nothing (action None). ai_draft: the case's AI draft, for the
    assembly walk on an add's re-link (relinked)."""
    from app.auth.core import display_name

    if action not in ACTIONS:
        raise ValueError(action)
    data = dict(data or {})
    look = SecondLook.model_validate(data.get("second_look") or {}).model_dump()
    sug = _find(look["items"], key)
    damage_summary = [dict(it) for it in data.get("damage_summary") or [] if isinstance(it, dict)]
    if sug is None and action in ("add", "dismiss") and look.get("cut"):
        # F2/F5: a suggestion from the folded "More" block (second_look.cut)
        # moves into items when a person decides on it -- unless an add
        # would change nothing (on the list already).
        held = _find(look["cut"], key)
        if held is not None and not (action == "add" and _listed(held, data)) and key not in look["dismissed"]:
            sug = _uncut(look, held)
    dismissed = list(look["dismissed"])
    # The decision an undo takes back. A decided suggestion stays in items
    # over a re-read (second_look._store), but an old draft's re-read
    # dropped it, so its part may come from that decision.
    latest = (standing(look["decisions"]).get(key) or [None])[-1] if action == "undo" else None
    part = str((sug or latest or {}).get("part") or key)
    done = Decided(data=data, second_look=look, part=item_source(sug) if sug else key)

    if action == "add":
        if sug is None and key not in {item_key(it) for it in damage_summary}:
            raise UnknownSuggestion(key)
        if sug is None or _listed(sug, data):
            return done  # listed already: nothing added twice
        item = item_from_suggestion(sug)
        damage_summary.append(item)
        done.item, done.item_index, done.listed = item, len(damage_summary) - 1, "added"
        done.action = "added"
        # F2/F5 (settings.intake_keep_cut "on"): the re-link's cut parts
        # join the cut list. Off: relinked as before.
        cut: list[dict] | None = [] if _keep_cut() else None
        look["items"] = list(look["items"]) + relinked(item, _with_list(data, damage_summary), look, ai_draft,
                                                       **({"cut": cut} if cut is not None else {}))
        if cut or look.get("cut"):
            with_cut(look, cut or [])
    elif action == "dismiss":
        if key in dismissed:
            return done
        if sug is None:
            raise UnknownSuggestion(key)
        dismissed.append(key)
        done.action = "dismissed"
    else:
        if latest is not None and latest.get("action") == "added":
            # The item that add put on the list, if a person hasn't removed
            # or renamed it since; never into dismissed_parts.
            at = next((i for i in range(len(damage_summary) - 1, -1, -1)
                       if damage_summary[i].get("added_from") == "suggestion" and item_key(damage_summary[i]) == key), None)
            if at is not None:
                done.item, done.item_index, done.listed = damage_summary.pop(at), at, "removed"
        elif latest is not None or key in dismissed:
            # A dismissal -- also one from before decisions were recorded
            # (an old draft's dismissed list holds part names, the keys of
            # canonical parts).
            dismissed = [k for k in dismissed if k != key]
        elif sug is None:
            raise UnknownSuggestion(key)
        else:
            return done  # nothing to take back
        done.action = "undone"

    decision = SuggestionDecision(
        key=key, part=part, action=done.action, by_id=user.id, by_name=display_name(user) or None, at=_now(),
        looked=bool(looked), where=where,
    ).model_dump()
    look["dismissed"] = dismissed
    look["decisions"] = (list(look["decisions"]) + [decision])[-MAX_DECISIONS:]
    if done.listed == "removed":
        look["items"] = without_orphans(look["items"], _with_list(data, damage_summary), look)
        if look.get("cut"):
            # F2/F5: the undone add's re-link cut parts go with it.
            _set_cut(look, without_orphans(look["cut"], _with_list(data, damage_summary), look))
    done.second_look = look
    done.data = {**(_with_list(data, damage_summary) if done.listed else data), "second_look": look}
    return done


# ------------------------------------------------------------ filing (4.3)


def final_label(ref, index_of: dict) -> str | None:
    """A draft's "@<photo id>" as the case's P-number, now the order is
    fixed; None for a photo deleted since. Any other reference as it is."""
    ref = str(ref or "")
    if not ref.startswith("@"):
        return ref or None
    index = index_of.get(ref[1:])
    return photo_label(index) if index is not None else None


def final_refs(refs, index_of: dict) -> list[str]:
    """A list of photo references (seen_in) as P-numbers, a photo deleted
    since dropped, each once."""
    out: list[str] = []
    for ref in refs or []:
        label = final_label(ref, index_of)
        if label and label not in out:
            out.append(label)
    return out


def relabel_item(item: dict, index_of: dict) -> dict:
    """A damage item or a suggestion with its photos as the case's
    P-numbers: photo_reference (a deleted photo's gone, and the box drawn
    on it), seen_in, and each evidence entry's photo (a deleted photo's
    entry dropped; a suggestion left with none is still kept)."""
    out = dict(item)
    if out.get("photo_reference"):
        out["photo_reference"] = final_label(out["photo_reference"], index_of)
        if out["photo_reference"] is None and "bbox_2d" in out:
            out["bbox_2d"] = None
    if out.get("seen_in"):
        out["seen_in"] = final_refs(out["seen_in"], index_of)
    if out.get("intact_in"):
        # Contract 10: a zone read's name ("zone:rear") stays as it is.
        out["intact_in"] = final_refs(out["intact_in"], index_of)
    if out.get("signs_yes"):
        # The car map (K4): each yes sign's photo as the case's P-number; a
        # deleted photo's gone, the sign kept.
        out["signs_yes"] = [{**sign, "photo": final_label(sign.get("photo"), index_of)}
                            for sign in out["signs_yes"] if isinstance(sign, dict)]
    if out.get("evidence"):
        evidence = []
        for entry in out["evidence"]:
            if not isinstance(entry, dict):
                continue
            photo = final_label(entry.get("photo"), index_of)
            if photo:
                evidence.append({**entry, "photo": photo})
        out["evidence"] = evidence
    return out


def relabel_second_look(look: dict | None, index_of: dict) -> dict | None:
    """data["second_look"] as filed: kept (the surveyor may still decide on
    the case page), its suggestions' photos as P-numbers. The decisions
    name no photo."""
    if not isinstance(look, dict):
        return look
    out = {**look, "items": [relabel_item(it, index_of) for it in look.get("items") or [] if isinstance(it, dict)]}
    if look.get("cut"):
        # F2/F5: the cut suggestions' photos too.
        out["cut"] = [relabel_item(it, index_of) for it in look["cut"] if isinstance(it, dict)]
    return out
