"""The zone-only suggestions' scope (settings.intake_zone_suggest_scope;
detection map 13 Dec 2026, 1.5; plans/2026-12-13-detection/baseline-nov.md).

Option B (intake/zones.split_suggestions) makes every part that only zone
reads found a suggestion (source "zone"). Replayed offline on November's
stored benchmark runs (0 AI calls), those suggestions split by area:

  - one whose zone read ALSO found a part on the list in the same reading
    -- the impact area -- was right half the time (precision 0.50);
  - the others, about one in six (0.17).

"impact" offers only the first kind; "all" (the default) offers every one,
as before -- nothing here runs. The rule:

  impact zones   every "zone:<zone>" in found_by over the reading's list
                 as drafted (impact_zones): option B's list
                 (zones.split_suggestions), BEFORE the side resolver -- a
                 "(side undetermined)" duplicate it drops, or one it moves
                 to an "other side?" suggestion, was drafted all the same,
                 and its zone reads count;
  in the area    a zone suggestion whose own "zone:<zone>" found_by
                 entries meet the impact zones (scope_verdict).

Only a zone-only find (source "zone") is judged. A link, sorter,
other-side or kit suggestion is never touched; nor is an E11 "wrong end"
note (wrong_end_note: its read misjudged which end of the car it saw, so
its zone says nothing about where the part is), nor one that names no
zone read (nothing to place it by).

No impact area -- no zone read found a part on the list: the list is
empty, or the zone reads agreed with the overall reading on nothing (no
zone read answered at all: then there is no zone suggestion either) --
every zone suggestion is kept (NO_IMPACT), as with "all". The rule narrows
the zone reads to the area the confident list points at; when it points
at none there is nothing to narrow to, and dropping them all would take
the zone reads' every find away exactly where they and the overall reading
disagree most, which is where they may be the only pointer to a missed
part. The record and the replay count these apart, so a benchmark arm can
show whether dropping them too would be better.

A re-read ("redraft"): the impact area is that reading's own list (its
reads' found_by), never the form's rows -- a person's own rows carry no
zone read of this run. second_look._store rebuilds the open suggestions
from each reading, so a suggestion this reading drops is gone from the
open ones; one a person already decided on (dismissed, or added and still
listed) stays among the decided ones, as always.

Plain code, no state: the pipeline (pipeline._read_into, after option
B's split and the evidence, before the side resolver) and the offline
replay (scripts/bench/replay_zone_scope.py) both decide with impact_zones
and scope_verdict, so the two cannot drift; the benchmark keeps each run's
impact zones from that same list (benchmark_intake.py "zone_impact").
Imports app.config only: no Gemini client, no database.

What it does not see (limits; the benchmark records the linked parts'
shown and real, link_shown / link_real, for a staging arm to compare):
  - a dropped zone suggestion frees one of second_look.MAX_SUGGESTIONS'
    places: one the cap cut under "all" may show;
  - the sorter's finds (intake_sorter_hints) leave out only the parts a
    read suggested, so a dropped part the sorter saw comes back as a
    sorter suggestion;
  - a linked part second_look._store would have joined to a dropped zone
    suggestion is shown as its own linked part, and counts against the
    linked parts' caps (links._cap): it can push another linked part off;
  - with intake_zone_wrong_end "keep", an E11 "wrong end" twin _store hid
    behind a dropped zone suggestion shows.
"""
from app.config import ZONE_SUGGEST_SCOPES, settings

SCOPE_ALL = "all"
SCOPE_IMPACT = "impact"
ZONE_SOURCE = "zone"
ZONE_READ = "zone:"
# scope_verdict's answers for a suggestion it judges.
INSIDE = "inside"  # kept: a read that found it found a listed part too
NO_IMPACT = "no_impact"  # kept: the reading has no impact area
OUTSIDE = "outside"  # not offered
VERDICTS = (INSIDE, NO_IMPACT, OUTSIDE)


def scope(source=None) -> str:
    """settings.intake_zone_suggest_scope (or `source`'s): "all" or
    "impact"; anything else is "all"."""
    value = getattr(settings if source is None else source, "intake_zone_suggest_scope", SCOPE_ALL)
    return value if value in ZONE_SUGGEST_SCOPES else SCOPE_ALL


def zone_reads_of(item) -> set[str]:
    """The zone reads ("zone:<zone>" in found_by) that found an item."""
    if not isinstance(item, dict):
        return set()
    return {read for read in item.get("found_by") or [] if isinstance(read, str) and read.startswith(ZONE_READ)}


def impact_zones(listed) -> set[str]:
    """The reading's impact area: every zone read that found a part on its
    list (the drafted items; anything that isn't an item is skipped)."""
    out: set[str] = set()
    for item in listed or []:
        out |= zone_reads_of(item)
    return out


def scope_verdict(suggestion, impact: set[str]) -> str | None:
    """What "impact" does with one suggestion, against the reading's
    impact zones: None when it isn't judged (not source "zone", an E11
    wrong-end note, or no zone read in found_by), else INSIDE, NO_IMPACT
    (both kept) or OUTSIDE (not offered)."""
    if not isinstance(suggestion, dict) or suggestion.get("source") != ZONE_SOURCE:
        return None
    if suggestion.get("wrong_end_note"):
        return None
    reads = zone_reads_of(suggestion)
    if not reads:
        return None
    if not impact:
        return NO_IMPACT
    return INSIDE if reads & impact else OUTSIDE


def dropped_note(suggestion: dict) -> dict:
    """A suggestion "impact" did not offer, as the record keeps it: the
    part, its key, the model's confidence and its zone reads -- no photo,
    no reason text."""
    return {"part": suggestion.get("part"), "key": suggestion.get("key"),
            "confidence": suggestion.get("confidence"), "found_by": sorted(zone_reads_of(suggestion)),
            "verdict": OUTSIDE}


def scope_suggestions(suggestions: list[dict], listed: list[dict]) -> tuple[list[dict], dict]:
    """"impact" on a reading's suggestions: (the ones offered, in their
    order, the same objects; the record kept as ai_draft["zone_scope"]).
    listed: the reading's list as drafted. The record: the scope, the
    impact zones (sorted), how many zone suggestions were judged INSIDE,
    NO_IMPACT and OUTSIDE, and each one dropped (dropped_note). Pure: the
    inputs are not changed."""
    impact = impact_zones(listed)
    kept: list[dict] = []
    dropped: list[dict] = []
    counts = dict.fromkeys(VERDICTS, 0)
    for suggestion in suggestions:
        verdict = scope_verdict(suggestion, impact)
        if verdict is not None:
            counts[verdict] += 1
        (dropped if verdict == OUTSIDE else kept).append(suggestion)
    record = {"scope": SCOPE_IMPACT, "impact": sorted(impact), **counts,
              "dropped": [dropped_note(s) for s in dropped]}
    return kept, record
